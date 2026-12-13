#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Owned input fixtures for the bounded L3 memory artifact data reader.

These fixtures author their ZIP, JSON, serial and snapshot bytes. They execute
no guest or artifact code. The fixed reviewed transport decoder is loaded from
the selected Linux source checkout; no decoder/parser predicate is replaced.
"""
import argparse
import copy
from contextlib import ExitStack, redirect_stdout
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import struct
import tempfile
import unittest
import zipfile
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
DECODER_RELATIVE = "scripts/research/system-kernel/research7-rpmh-clock/l3_icc_memory_transport.py"
DECODER_ID = {
    "bytes": 10107,
    "sha256": "edde08bf67f7d979ae93e2c576a80444cb77e535d6bec133848287142de3e158",
}
MARKER = b"TB371FC_L3_ICC_DIAGNOSTIC_V1 "
SNAPSHOT_MARKER = b"TB371FC_L3_ICC_MEMORY_SNAPSHOT_V1 "
TRANSPORT_MARKER = b"TB371FC_L3_ICC_MEMORY_HEX_V1 "


def identity(raw):
    return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def before(call=1, *, request_dev="cpu0", request_tag=0, request_enabled=1,
           request_peak=19660800, raw_peak=19660800, maximum_dev="cpu0",
           maximum_tag=0, scanned=3, enabled=3, scan_complete=1,
           init_peak=2147483647, synced=0, aggregate_peak=2147483647):
    # Exact field order and spellings from fixed producer 337fd's 0008 patch.
    return (MARKER + (
        f"phase=before units=kBps call={call} src=10000 dst=10001 "
        f"request_dev={request_dev} request_tag={request_tag} "
        f"request_enabled={request_enabled} request_peak={request_peak} raw_peak={raw_peak} "
        f"maximum_dev={maximum_dev} maximum_tag={maximum_tag} scanned={scanned} enabled={enabled} "
        f"scan_complete={scan_complete} init_peak={init_peak} synced={synced} "
        f"aggregate_peak={aggregate_peak}\n").encode("ascii"))


def after(call=1, *, set_rc=0, aggregate_peak=2147483647):
    return MARKER + (
        f"phase=after call={call} src=10000 dst=10001 set_rc={set_rc} "
        f"aggregate_peak={aggregate_peak}\n").encode("ascii")


def budget():
    return MARKER + b"phase=budget_exhausted limit=128 complete=0\n"


def snapshot(payload, *, capture_failed=False):
    # The header describes the exact committed prefix, not live capture timing.
    return SNAPSHOT_MARKER + (
        f"committed_records={payload.count(bytes([10]))} committed_bytes={len(payload)} "
        f"capture_failed={int(capture_failed)}\n").encode("ascii") + payload


def envelope(raw):
    count = (len(raw) + 383) // 384
    rows = [TRANSPORT_MARKER + (
        f"record=begin bytes={len(raw)} chunks={count} chunk_bytes=384\n").encode("ascii")]
    for index, offset in enumerate(range(0, len(raw), 384)):
        part = raw[offset:offset + 384]
        rows.append(TRANSPORT_MARKER + (
            f"record=chunk seq={index} offset={offset} bytes={len(part)} "
            f"data={part.hex()}\n").encode("ascii"))
    rows.append(TRANSPORT_MARKER + (
        f"record=end bytes={len(raw)} chunks={count}\n").encode("ascii"))
    return b"".join(rows)


def load_source(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


REVIEWER = None
DECODER = None
DECODER_BYTES = None
DECODER_FILE = None
CENSUS_DECODER = None
CENSUS_BYTES = None
CENSUS_FILE = None
CENSUS_RELATIVE = "scripts/research/system-kernel/research7-rpmh-clock/l3_icc_provider_census.py"
CENSUS_ID = {"bytes": 21990,
             "sha256": "07d5b1dffd667a11322a839c7cd993dc8926f1cfd9f02d002a56276d82274aa7"}


def make_archive(entries, *, mode=stat.S_IFREG | 0o644):
    """Author a small in-memory ZIP; this never opens a retained artifact."""
    target = io.BytesIO()
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, raw in entries:
            item = zipfile.ZipInfo(name)
            item.create_system = 3
            item.external_attr = mode << 16
            archive.writestr(item, raw, compress_type=zipfile.ZIP_DEFLATED)
    return target.getvalue()


def api_fixture(zip_pin):
    repository = {"id": REVIEWER.REPOSITORY_ID, "full_name": REVIEWER.REPOSITORY,
                  "private": False, "visibility": "public"}
    run = {
        "id": REVIEWER.SOURCE_RUN, "head_sha": REVIEWER.SOURCE_HEAD,
        "head_branch": REVIEWER.SOURCE_BRANCH, "run_attempt": 1,
        "event": "push", "status": "completed", "conclusion": "failure",
        "path": ".github/workflows/cpufreq-artifact-runtime.yml",
        "repository": {"id": REVIEWER.REPOSITORY_ID, "full_name": REVIEWER.REPOSITORY},
        "head_commit": {"id": REVIEWER.SOURCE_HEAD, "tree_id": REVIEWER.SOURCE_TREE},
    }
    artifact = {
        "id": REVIEWER.ARTIFACT_ID, "name": REVIEWER.ARTIFACT_NAME, "expired": False,
        "size_in_bytes": zip_pin["bytes"], "digest": "sha256:" + zip_pin["sha256"],
        "workflow_run": {
            "id": REVIEWER.SOURCE_RUN, "head_sha": REVIEWER.SOURCE_HEAD,
            "head_branch": REVIEWER.SOURCE_BRANCH,
            "repository_id": REVIEWER.REPOSITORY_ID,
            "head_repository_id": REVIEWER.REPOSITORY_ID,
        },
    }
    return run, artifact, repository


class PayloadAndInputContracts(unittest.TestCase):
    def decoded(self, raw):
        transport, recovered = DECODER.decode_transport(envelope(raw))
        self.assertEqual(recovered, raw)
        self.assertIs(transport["transport_complete"], True)
        self.assertIs(transport["qualified"], False)
        return transport

    def observe(self, payload, *, capture_failed=False):
        raw = snapshot(payload, capture_failed=capture_failed)
        transport = self.decoded(raw)
        return REVIEWER.observe_snapshot_payload(raw, transport["snapshot"])

    def assert_unqualified(self, value):
        for key in (
                "raw_peak_is_full_request_set", "snapshot_timestamp_available",
                "serial_emission_time_is_capture_time", "live_seq0_associated",
                "complete_capture_proven", "icc_causality_proven",
                "synchronous_console_cause_proven", "qualified", "runtime_qualified",
                "physical_qualified"):
            self.assertIs(value[key], False, key)
        self.assertNotIn(MARKER.decode("ascii"), json.dumps(value, sort_keys=True))

    def assert_payload_rejected(self, payload, code):
        raw = snapshot(payload)
        transport = self.decoded(raw)
        with self.assertRaisesRegex(REVIEWER.PayloadError, "^" + code + "$") as caught:
            REVIEWER.observe_snapshot_payload(raw, transport["snapshot"])
        details = caught.exception.details
        self.assertGreaterEqual(details["snapshot_physical_lf"], 2)
        self.assertEqual(set(details), {"code", "snapshot_physical_lf", "record_identity"})
        self.assertEqual(set(details["record_identity"]), {"bytes", "sha256"})
        return details

    def test_actual_codec_and_exact_patch_pair_keep_fields_and_lf_identities(self):
        first, second = before(), after()
        value = self.observe(first + second)
        self.assertEqual((value["record_count"], value["before_count"], value["after_count"],
                          value["paired_count"]), (2, 1, 1, 1))
        pair = value["pair_samples"][0]
        self.assertEqual(pair["before"], {
            "call": 1, "src": 10000, "dst": 10001,
            "request_dev": {"kind": "cpu-device-name", "name": "cpu0"},
            "request_tag": 0, "request_enabled": 1, "request_peak": 19660800,
            "raw_peak": 19660800,
            "maximum_dev": {"kind": "cpu-device-name", "name": "cpu0"}, "maximum_tag": 0,
            "scanned": 3, "enabled": 3, "scan_complete": 1,
            "init_peak": 2147483647, "synced": 0, "aggregate_peak": 2147483647,
        })
        self.assertEqual(pair["after"], {"call": 1, "src": 10000, "dst": 10001,
                                         "set_rc": 0, "aggregate_peak": 2147483647})
        self.assertEqual(pair["before_record"], {"snapshot_physical_lf": 2, **identity(first)})
        self.assertEqual(pair["after_record"], {"snapshot_physical_lf": 3, **identity(second)})
        self.assertIs(pair["aggregate_unchanged_between_records"], True)
        self.assertIsNone(value["unpaired_before"])
        self.assertIs(value["all_observed_before_records_paired"], True)
        self.assert_unqualified(value)
        # A changed after field remains an observation; it is not silently
        # replaced with the before value or turned into a causal judgement.
        changed = self.observe(first + after(aggregate_peak=19660800, set_rc=-22))
        self.assertIs(changed["pair_samples"][0]["aggregate_unchanged_between_records"], False)
        self.assertEqual(changed["provider_nonzero_return_count"], 1)
        self.assertEqual(changed["pair_samples"][0]["after"]["aggregate_peak"], 19660800)
        self.assert_unqualified(changed)

    def test_maximum_128_pairs_and_budget_record_remain_scope_unqualified(self):
        payload = b"".join(before(i) + after(i) for i in range(1, 129)) + budget()
        value = self.observe(payload)
        self.assertEqual((value["record_count"], value["paired_count"]), (257, 128))
        self.assertEqual([row["call"] for row in value["pair_samples"]],
                         list(range(1, 9)) + list(range(121, 129)))
        self.assertEqual((value["pair_sample_limit"], value["omitted_pair_count"]), (16, 112))
        self.assertIs(value["pair_samples_complete"], False)
        self.assertIs(value["event_budget_notice_observed"], True)
        self.assertEqual(value["budget_exhausted_record"],
                         {"snapshot_physical_lf": 258, **identity(budget())})
        self.assertIs(value["all_observed_before_records_paired"], True)
        self.assertIs(value["capture_failed"], False)
        self.assertEqual(value["payload_identity"], identity(payload))
        self.assert_unqualified(value)
        with self.assertRaisesRegex(DECODER.TransportError, "snapshot-header-bounds"):
            self.decoded(snapshot(payload + budget()))
        self.assert_payload_rejected(
            b"".join(before(i) + after(i) for i in range(1, 129)) + before(129),
            "payload-before-call-or-endpoints")

    def test_empty_failed_prefix_partial_scan_and_pending_before_are_not_causes(self):
        cases = [
            (b"", False, 0, 0, None),
            (b"", True, 0, 0, None),
            (before(scan_complete=0, scanned=64) + after(), False, 1, 1, None),
            (before(request_enabled=0, request_peak=0, raw_peak=0, maximum_dev="-",
                    maximum_tag=0, enabled=0, scanned=64, scan_complete=0), True, 0, 1, 1),
            (before(), False, 0, 0, 1),
        ]
        for payload, failed, pairs, partial, pending in cases:
            with self.subTest(failed=failed, pairs=pairs, partial=partial, pending=pending):
                value = self.observe(payload, capture_failed=failed)
                self.assertIs(value["capture_failed"], failed)
                self.assertEqual(value["paired_count"], pairs)
                self.assertEqual(value["partial_request_scan_count"], partial)
                self.assertEqual(None if value["unpaired_before"] is None else
                                 value["unpaired_before"]["fields"]["call"], pending)
                self.assertIs(value["all_observed_before_records_paired"], pending is None)
                self.assert_unqualified(value)

    def test_phase_order_duplicates_endpoints_and_unknown_fields_are_rejected(self):
        cases = [
            (after(), "payload-after-pair"),
            (before() + before(2), "payload-before-without-after"),
            (before() + after(2), "payload-after-pair"),
            (before(2) + after(2), "payload-before-call-or-endpoints"),
            (before() + after() + before(3), "payload-before-call-or-endpoints"),
            (before() + after() + after(), "payload-after-pair"),
            (budget(), "payload-budget-order"),
            (before() + budget(), "payload-budget-order"),
            (before().replace(b"src=10000", b"src=10001"), "payload-before-call-or-endpoints"),
            (before() + after().replace(b"dst=10001", b"dst=10002"), "payload-after-pair"),
            (before().replace(b"phase=before", b"phase=unknown"), "payload-unknown-or-malformed-format"),
            (before().replace(b"call=1 ", b"call=1 call=1 "), "payload-unknown-or-malformed-format"),
            (before().replace(b"units=kBps", b"units=Bps"), "payload-unknown-or-malformed-format"),
            (before()[:-1] + b" unknown=0\n", "payload-unknown-or-malformed-format"),
        ]
        for raw, code in cases:
            with self.subTest(code=code, sample=identity(raw)):
                self.assert_payload_rejected(raw, code)

    def test_integer_text_scan_and_maximum_initial_state_boundaries(self):
        cases = [
            (before(request_tag=4294967296), "payload-before-integer-range"),
            (before(request_tag=-1), "payload-unknown-or-malformed-format"),
            (before().replace(b"call=1 ", b"call=01 "), "payload-unknown-or-malformed-format"),
            (before().replace(b"request_enabled=1", b"request_enabled=2"),
             "payload-unknown-or-malformed-format"),
            (before(request_dev="x" * 25), "payload-unknown-or-malformed-format"),
            (before(scanned=65), "payload-request-scan-bounds"),
            (before(scanned=2, enabled=3), "payload-request-scan-bounds"),
            (before(scanned=63, scan_complete=0), "payload-request-scan-bounds"),
            (before(raw_peak=0), "payload-maximum-initial-state"),
            (before(raw_peak=0, maximum_dev="-", maximum_tag=1), "payload-maximum-initial-state"),
            (before(enabled=0), "payload-maximum-initial-state"),
            (before() + after(set_rc=2147483648), "payload-after-integer-range"),
            (before() + after(set_rc=-2147483649), "payload-after-integer-range"),
            (before() + after(aggregate_peak=4294967296), "payload-after-integer-range"),
        ]
        for raw, code in cases:
            with self.subTest(code=code, sample=identity(raw)):
                self.assert_payload_rejected(raw, code)
        value = self.observe(before(request_dev="x" * 24, request_tag=4294967295,
                                    maximum_dev="y" * 24, maximum_tag=4294967295) + after())
        self.assertEqual(value["pair_samples"][0]["before"]["request_tag"], 4294967295)
        self.assertEqual(value["pair_samples"][0]["before"]["request_dev"],
                         {"kind": "other-device-token", "identity": identity(b"x" * 24)})
        self.assertEqual(value["pair_samples"][0]["before"]["maximum_dev"],
                         {"kind": "other-device-token", "identity": identity(b"y" * 24)})
        self.assertNotIn("x" * 24, json.dumps(value, sort_keys=True))
        self.assert_unqualified(value)

    def test_decoder_contract_header_identity_and_transport_layers_are_distinct(self):
        raw = snapshot(before() + after())
        transport = self.decoded(raw)
        for field, replacement in (
                ("committed_records", True), ("committed_bytes", True),
                ("capture_failed", 0), ("record_limit", True),
                ("payload_fields_interpreted", 0), ("request_pairing_checked", 0)):
            with self.subTest(field=field):
                altered = copy.deepcopy(transport["snapshot"])
                altered[field] = replacement
                with self.assertRaisesRegex(ValueError, "^payload-decoder-contract$"):
                    REVIEWER.observe_snapshot_payload(raw, altered)
        altered = copy.deepcopy(transport["snapshot"])
        altered["header_identity"]["bytes"] = True
        with self.assertRaisesRegex(ValueError, "^identity-schema$"):
            REVIEWER.observe_snapshot_payload(raw, altered)
        changed = raw.replace(b"request_peak=19660800", b"request_peak=19660801", 1)
        with self.assertRaisesRegex(ValueError, "^payload-decoded-identity$"):
            REVIEWER.observe_snapshot_payload(changed, transport["snapshot"])
        # This is the actual codec boundary missed by a previous unrelated
        # fixture: snapshot_fixture alone never makes arbitrary payload valid.
        with self.assertRaisesRegex(DECODER.TransportError, "^snapshot-record-format$"):
            self.decoded(snapshot(b"authored record without the required marker\n"))
        with self.assertRaisesRegex(DECODER.TransportError, "^transport-missing-envelope-or-end$"):
            DECODER.decode_transport(envelope(raw).rsplit(TRANSPORT_MARKER, 1)[0])
        self.assert_payload_rejected(before().replace(b"cpu0", b"cpu\t", 1),
                                     "payload-record-bytes")

    def test_duplicate_json_nonfinite_numbers_and_typed_identity_are_rejected(self):
        for raw in (b'{"a":1,"a":2}', b'{"outer":{"x":0,"x":0}}'):
            with self.subTest(raw=raw), self.assertRaisesRegex(ValueError, "^duplicate-json-key$"):
                REVIEWER.object_json(raw)
        for raw in (b'{"x":NaN}', b'{"x":Infinity}', b'{"x":-Infinity}'):
            with self.subTest(raw=raw), self.assertRaisesRegex(ValueError, "^nonfinite-json-number$"):
                REVIEWER.object_json(raw)
        with self.assertRaisesRegex(ValueError, "^json-object-required$"):
            REVIEWER.object_json(b"[]")
        self.assertFalse(REVIEWER.same_json(False, 0))
        self.assertFalse(REVIEWER.same_json(True, 1))
        self.assertEqual(REVIEWER.pair(identity(b"owned")), identity(b"owned"))
        for value in ({"bytes": True, "sha256": "a" * 64},
                      {"bytes": -1, "sha256": "a" * 64},
                      {"bytes": 1, "sha256": "A" * 64}):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "^identity-schema$"):
                REVIEWER.pair(value)

    def test_public_metadata_types_and_failed_producer_association(self):
        pin = identity(b"owned archive identity, not an artifact")
        run, artifact, repository = api_fixture(pin)
        with patch.object(REVIEWER, "ZIP_PIN", pin):
            value = REVIEWER.api_binding(run, artifact, repository)
            self.assertEqual(value["original_conclusion"], "failure")
            self.assertIs(value["completed_main_log_read"], False)
            self.assertIs(value["public_repository"], True)
            mutations = [
                ("repository", ("private",), 0, "public-repository-api"),
                ("repository", ("visibility",), "private", "public-repository-api"),
                ("run", ("run_attempt",), True, "source-run-api"),
                ("run", ("conclusion",), "success", "source-run-api"),
                ("run", ("head_commit", "tree_id"), "0" * 40, "source-run-api"),
                ("artifact", ("expired",), 0, "artifact-api"),
                ("artifact", ("size_in_bytes",), True, "artifact-api"),
                ("artifact", ("workflow_run", "repository_id"), True, "artifact-run-association"),
                ("artifact", ("workflow_run", "head_sha"), "0" * 40, "artifact-run-association"),
            ]
            for which, keys, replacement, code in mutations:
                with self.subTest(which=which, keys=keys):
                    values = dict(zip(("run", "artifact", "repository"),
                                      copy.deepcopy((run, artifact, repository))))
                    selected = values[which]
                    for key in keys[:-1]:
                        selected = selected[key]
                    selected[keys[-1]] = replacement
                    with self.assertRaisesRegex(ValueError, "^" + code + "$"):
                        REVIEWER.api_binding(values["run"], values["artifact"], values["repository"])

    def test_zip_directory_paths_types_counts_and_selected_member_cap(self):
        good = make_archive([("cpufreq-runtime/selected", b"owned")])
        with patch.object(REVIEWER, "ZIP_PIN", identity(good)):
            archive, inventory = REVIEWER.open_archive(good)
            with archive:
                self.assertEqual(inventory["entries"], 1)
                self.assertIs(inventory["extraction_performed"], False)
                self.assertEqual(REVIEWER.member(archive, "selected", 5), b"owned")
                with self.assertRaisesRegex(ValueError, "^selected-member-size$"):
                    REVIEWER.member(archive, "selected", 4)
        with self.assertRaisesRegex(ValueError, "^zip-identity$"):
            REVIEWER.open_archive(good)
        cases = [
            (make_archive([("cpufreq-runtime/../escape", b"x")]), "zip-entry-name"),
            (make_archive([("/cpufreq-runtime/absolute", b"x")]), "zip-entry-name"),
            (make_archive([("cpufreq-runtime/back\\slash", b"x")]), "zip-entry-name"),
            (make_archive([("other-prefix/file", b"x")]), "zip-entry-name"),
            (make_archive([("cpufreq-runtime/link", b"target")], mode=stat.S_IFLNK | 0o777),
             "zip-entry-type"),
            (make_archive([("cpufreq-runtime/f" + str(i), b"x") for i in range(129)]),
             "zip-entry-count"),
        ]
        for raw, code in cases:
            with self.subTest(code=code):
                with patch.object(REVIEWER, "ZIP_PIN", identity(raw)):
                    with self.assertRaisesRegex(ValueError, "^" + code + "$"):
                        REVIEWER.open_archive(raw)
        # Change only central-directory declarations in tiny owned archives.
        # No large payload is allocated, decompressed or extracted.
        def declared_archive(count, size, encrypted=False):
            raw = bytearray(make_archive(
                [("cpufreq-runtime/owned" + str(i), b"x") for i in range(count)]))
            offset = 0
            for _ in range(count):
                offset = raw.index(b"PK\x01\x02", offset)
                struct.pack_into("<I", raw, offset + 24, size)
                if encrypted:
                    flags = struct.unpack_from("<H", raw, offset + 8)[0]
                    struct.pack_into("<H", raw, offset + 8, flags | 1)
                offset += 46
            return bytes(raw)
        for raw, code in (
                (declared_archive(1, 128 * 1024 * 1024 + 1), "zip-entry-size"),
                (declared_archive(5, 128 * 1024 * 1024), "zip-expanded-budget"),
                (declared_archive(1, 1, encrypted=True), "zip-entry-name")):
            with self.subTest(declaration=code), patch.object(REVIEWER, "ZIP_PIN", identity(raw)):
                with patch.object(zipfile.ZipFile, "open",
                                  side_effect=AssertionError("directory rejection must precede body reads")):
                    with self.assertRaisesRegex(ValueError, "^" + code + "$"):
                        REVIEWER.open_archive(raw)

    def test_fixed_decoder_source_and_owned_file_boundaries_are_real(self):
        self.assertEqual(identity(DECODER_BYTES), DECODER_ID)
        self.assertEqual(REVIEWER.DECODER_PIN, DECODER_ID)
        with self.assertRaisesRegex(ValueError, "^fixed-decoder-source$"):
            REVIEWER.load_decoder(DECODER_BYTES + b"\n", DECODER_FILE)
        with tempfile.TemporaryDirectory(prefix="l3-memory-file-contract-") as temporary:
            root = Path(temporary)
            source = root / "source"
            source.write_bytes(b"owned bytes")
            data, observed = REVIEWER.file_snapshot(source, 32)
            self.assertEqual(data, b"owned bytes")
            self.assertEqual(len(observed), 5)
            with self.assertRaisesRegex(ValueError, "^snapshot-file$"):
                REVIEWER.file_snapshot(source, 2)
            empty = root / "empty"
            empty.write_bytes(b"")
            with self.assertRaisesRegex(ValueError, "^snapshot-file$"):
                REVIEWER.file_snapshot(empty, 32)
            alias = root / "alias"
            alias.symlink_to(source)
            with self.assertRaises(OSError):
                REVIEWER.file_snapshot(alias, 32)


def json_bytes(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode("ascii")


def extract_configuration():
    # An independent authored declaration of the reviewed configuration schema.
    # No consumer helper, fixture builder, C source or kernel code is imported.
    return {
        "schema": "tb371fc-l3-icc-memory-extract-configuration-v1",
        "profile": REVIEWER.PROFILE, "diagnostic_profile": "icc-l3-floor-memory-snapshot-v1",
        "compile_definition": "CONSUMER_L3_ICC_MEMORY_EXTRACT=1",
        "transport_schema": "tb371fc-l3-memory-hex-transport-v1",
        "transport_marker": "TB371FC_L3_ICC_MEMORY_HEX_V1",
        "source_identities": {
            "mm8013_ktz_consumer_init.c": dict(REVIEWER.C_PIN),
            "l3_icc_memory_transport.py": dict(DECODER_ID),
        },
        "snapshot_name": "l3-icc-memory-snapshot.bin", "snapshot_bytes_limit": 73823,
        "post_complete_transport_only": True, "live_seq0_associated": False,
        "complete_capture_proven": False, "icc_causality_proven": False,
        "physical_or_guest_qualification": False,
    }


def authored_members(payload=None, *, capture_failed=False):
    """Eight owned leaves, with real transport bytes and declarative external pins.

    The unselected Image, config, modules, source files and trace are not supplied
    or executed. Their public identity claims are intentionally declarations:
    the production reader must retain its independent-reread flags as false.
    Only ZIP/member trust anchors are rebound when these owned bytes are tested.
    """
    if payload is None:
        payload = before() + after()
    snap = snapshot(payload, capture_failed=capture_failed)
    serial = b"Owned serial fixture; no guest executed.\n" + envelope(snap)
    transport, recovered = DECODER.decode_transport(serial)
    if recovered != snap:
        raise ValueError("owned transport did not recover its authored bytes")
    serial_id = {
        **identity(serial), "line_count": serial.count(b"\n"),
        "ends_with_newline": True, "max_bytes": 64 * 1024 * 1024,
    }
    # A retained ELF-shaped input, never an executable used by the fixture.
    init = bytearray(64)
    init[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<HH", init, 16, 2, 183)
    struct.pack_into("<Q", init, 24, 0x400000)
    init = bytes(init)
    init_id = identity(init)
    config = extract_configuration()
    public = {
        name: {**identity(("unopened declaration: " + name).encode("ascii")), "mode": "0644"}
        for name in sorted(REVIEWER.PUBLIC_FILES)
    }
    public["Image"] = {**REVIEWER.IMAGE_PIN, "mode": "0644"}
    public["config"] = {**REVIEWER.CONFIG_PIN, "mode": "0644"}
    debugfs = {name: {**pin, "mode": "0644"} for name, pin in REVIEWER.DEBUGFS_PINS.items()}
    claim = {
        "schema": "tb371fc-l3-memory-snapshot-inputs-v1",
        "diagnostic_profile": "icc-l3-floor-memory-snapshot-v1",
        "transport": "debugfs-readonly-per-open-committed-prefix", "configuration_phase": "effective",
        "config": dict(REVIEWER.CONFIG_PIN),
        "configuration": {
            "CONFIG_DEBUG_FS": {"present": True, "value": "y"},
            "CONFIG_DEBUG_FS_ALLOW_ALL": {"present": True, "value": "y"},
            "CONFIG_DEBUG_FS_DISALLOW_MOUNT": {"present": True, "value": "n"},
            "CONFIG_DEBUG_FS_ALLOW_NONE": {"present": True, "value": "n"},
        },
        "requested_config_change": False, "source_identities": debugfs,
        "relative_debugfs_path": "interconnect/tb371fc_l3_memory_snapshot", "file_mode": "0400",
        "limits": {"callback_pairs": 128, "records": 257, "request_scan": 64,
                   "payload_bytes": 73728, "record_buffer_bytes": 512,
                   "max_record_payload_bytes": 511, "snapshot_header_bytes": 256},
        "snapshot_semantics": "fixed committed prefix per open; no reset or replay timestamp",
        "consumer_checks_pending": [
            "actual command line permits debugfs API and filesystem registration",
            "debugfs mount and selected regular read endpoint are available",
            "snapshot header, bounds, capture failure and retained input identity"],
        "runtime_cmdline_checked": False, "debugfs_mount_checked": False,
        "snapshot_capture_observed": False, "consumer_extraction_qualified": False,
        "synchronous_console_cause_proven": False, "physical_or_guest_qualification": False,
    }
    preflight = {**identity(b"unopened private preflight declaration"), "mode": "0400"}
    manifest = {
        "schema": "tb371fc-icc-kernel-bundle-v1", "qualified_bundle": True,
        "module_profile": REVIEWER.MODULE_PROFILE, "diagnostic_profile": REVIEWER.MEMORY_PROFILE,
        "source_commit": REVIEWER.BUNDLE_SOURCE, "kernel_release": REVIEWER.BUNDLE_RELEASE,
        "private_key_removed": True, "physical_or_guest_qualification": False,
        "producer": {"commit": REVIEWER.PRODUCER_COMMIT, "tree": REVIEWER.PRODUCER_TREE,
                     "tracked_status": "", "files": copy.deepcopy(REVIEWER.PRODUCER_SOURCE_PINS)},
        "source_only_inventory_sha256": REVIEWER.SOURCE_INVENTORY,
        "public_files": public, "l3_memory_snapshot": claim, "config_delta": {},
        "config_dependency_sources": {"fixed_sources": {"lib/Kconfig.debug": debugfs["lib/Kconfig.debug"]}},
        "source_only_preflight": preflight,
    }
    manifest_raw = json_bytes(manifest)
    manifest_id = identity(manifest_raw)
    memory_input = {
        "schema": "tb371fc-l3-icc-memory-snapshot-inputs-v1",
        "diagnostic_profile": REVIEWER.MEMORY_PROFILE, "module_profile": REVIEWER.MODULE_PROFILE,
        "producer_memory_snapshot": copy.deepcopy(claim),
        "producer_source_declarations": copy.deepcopy(REVIEWER.PRODUCER_SOURCE_PINS),
        "producer_source_only_preflight": preflight,
        "producer_source_only_inventory_sha256": REVIEWER.SOURCE_INVENTORY,
        "producer_contract_base_operations": 43, "producer_contract_total_operations": 44,
        "producer_contract_appended_sequence": 44,
        "consumer_effective_config_reverified": True, "consumer_image_ikconfig_reverified": True,
        "consumer_producer_source_bytes_read": False, "consumer_debugfs_source_bytes_read": False,
        "consumer_private_baseline_read": False, "consumer_preflight_receipt_read": False,
        "consumer_operation_receipts_reverified": False, "consumer_kernel_source_reverified": False,
        "runtime_cmdline_checked": False, "debugfs_mount_checked": False,
        "snapshot_capture_observed": False, "consumer_extraction_qualified": False,
        "native_l3_diagnostic_observed": False, "live_seq0_window_associated": False,
        "synchronous_console_cause_proven": False, "physical_or_guest_qualification": False,
    }
    bundle = {
        "manifest": manifest_id, "module_profile": REVIEWER.MODULE_PROFILE,
        "new_signed_module_count": 28, "producer_commit": REVIEWER.PRODUCER_COMMIT,
        "producer_tree": REVIEWER.PRODUCER_TREE, "source_commit": REVIEWER.BUNDLE_SOURCE,
        "kernel_release": REVIEWER.BUNDLE_RELEASE,
        "consumer_cryptographic_reverification": False, "consumer_dependency_graph_reverification": False,
        "physical_or_guest_qualification": False, "l3_icc_memory_snapshot_inputs": memory_input,
        "msm_module_plan": {
            "sha256": REVIEWER.MSM_PLAN_SHA256, "selected_module_count": 9,
            "modules": [{"name": name, "filename": name.replace("gpu_sched", "gpu-sched") + ".ko"}
                        for name in REVIEWER.MSM_LOAD_ORDER],
            "load_order": list(REVIEWER.MSM_LOAD_ORDER),
        },
    }
    contract = copy.deepcopy(REVIEWER.CONTRACT)
    contract_raw = (json.dumps(contract, indent=2, sort_keys=True) + "\n").encode("ascii")
    contract_id = identity(contract_raw)
    # These are identity declarations, not files opened by this data reader.
    board = {"bytes": 1, "sha256": contract["board_sha256"]}
    guard = {"bytes": 1, "sha256": contract["model_only_sha256"]}
    prepared = {
        "schema": "tb371fc-cpufreq-artifact-runtime-ci-v1", "phase": "prepare", "passed": True,
        "workflow_commit": REVIEWER.SOURCE_HEAD, "workflow_run_id": str(REVIEWER.SOURCE_RUN),
        "workflow_run_attempt": "1", "workflow_event": "push",
        "workflow_ref": "refs/heads/" + REVIEWER.SOURCE_BRANCH,
        "workflow_repository": REVIEWER.REPOSITORY,
        "linux_source_commit": REVIEWER.LINUX_COMMIT, "linux_source_tree": REVIEWER.LINUX_TREE,
        "qemu_source_commit": REVIEWER.QEMU_COMMIT, "qemu_source_tree": REVIEWER.QEMU_TREE,
        "qemu": dict(REVIEWER.QEMU_PIN), "contract": contract_id,
        "host_hardware_forwarding": False, "physical_hardware_tested": False,
        "sources": {
            "linux": {"commit": REVIEWER.LINUX_COMMIT, "tree": REVIEWER.LINUX_TREE,
                      "files": {
                          REVIEWER.LINUX_PREFIX + "mm8013_ktz_consumer_init.c": dict(REVIEWER.C_PIN),
                          DECODER_RELATIVE: dict(DECODER_ID),
                          REVIEWER.LINUX_PREFIX + "mm8013_ktz_consumer.py": dict(REVIEWER.CONSUMER_PIN)}},
            "qemu": {"commit": REVIEWER.QEMU_COMMIT, "tree": REVIEWER.QEMU_TREE,
                     "files": {"hw/arm/lenovo-tb371fc.c": board,
                               "tb371fc/scripts/model_only.py": guard}},
        },
        "bundle_leaves": {"bundle.json": manifest_id,
                          **{name: {key: item[key] for key in ("bytes", "sha256")}
                             for name, item in public.items()}},
        "icc_kernel_bundle": copy.deepcopy(bundle), REVIEWER.FIELDS[0]: copy.deepcopy(config),
    }
    artifacts = {
        "Image": dict(REVIEWER.IMAGE_PIN), "init": init_id,
        "initramfs.cpio.gz": identity(b"unopened initramfs"),
        "consumer.dtb": identity(b"unopened final DTB"),
        "round17-baseline.dtb": identity(b"unopened full-DT baseline"),
    }
    c_path = "/owned/fixed-linux/" + REVIEWER.LINUX_PREFIX + "mm8013_ktz_consumer_init.c"
    init_path = "/owned/runtime/inputs/init"
    built = {
        "profile": REVIEWER.PROFILE, "build_completed": True, "guest_started": False,
        "kernel_rebuilt": False, "modules_rebuilt": False,
        "inputs": {"init_source": dict(REVIEWER.C_PIN)}, "artifacts": copy.deepcopy(artifacts),
        "icc_kernel_bundle": copy.deepcopy(bundle), REVIEWER.FIELDS[0]: copy.deepcopy(config),
        REVIEWER.FIELDS[1]: init_id,
        "commands": [{"name": "compile-init", "exit_code": 0,
                      "argv": ["aarch64-linux-gnu-gcc", "-static",
                               "-DCONSUMER_L3_ICC_MEMORY_EXTRACT=1", c_path, "-o", init_path]}],
    }
    built_raw = json_bytes(built)
    capture = {}
    for index, (path, pin) in enumerate((
            (c_path, REVIEWER.C_PIN), (str(Path(c_path).parent / "l3_icc_memory_transport.py"), DECODER_ID),
            (init_path, init_id), ("/owned/runtime/inputs/build.json", identity(built_raw))), 1):
        capture[path] = {"identity": dict(pin),
                         "stat": {"st_dev": 1, "st_ino": index, "st_mode": stat.S_IFREG | 0o644,
                                  "st_size": pin["bytes"], "st_mtime_ns": 1, "st_ctime_ns": 1}}
    launched = {
        "profile": REVIEWER.PROFILE, "qemu": dict(REVIEWER.QEMU_PIN),
        "qemu_source_commit": REVIEWER.QEMU_COMMIT, "qemu_source_tree": REVIEWER.QEMU_TREE,
        "qemu_artifact_contract": {**contract_id, "contract": contract},
        "qemu_board_source": board, "model_only_guard": guard,
        "host_hardware_forwarding": False, "physical_hardware_tested": False,
        "guest_checks_completed": False, "guest_kernel_boot_observed": False, "guest_pid1_observed": False,
        "icc_kernel_bundle": copy.deepcopy(bundle), "artifacts": copy.deepcopy(artifacts),
        REVIEWER.FIELDS[0]: copy.deepcopy(config), REVIEWER.FIELDS[1]: init_id,
        REVIEWER.FIELDS[2]: capture, "qemu_fd": 3,
        "launch_fds": {"Image": 4, "initramfs.cpio.gz": 5, "consumer.dtb": 6, "round17-baseline.dtb": 7},
        "ufs_fixture_fd": 8, "usb_model_input_fd": 9,
    }
    ran = copy.deepcopy(launched)
    trace_id = {**identity(b"unopened trace identity only"), "line_count": 1,
                "ends_with_newline": True, "max_bytes": 64 * 1024 * 1024}
    declaration = {
        "schema": "tb371fc-cpufreq-l3-failed-window-v1", "qualified": False,
        "sync_floor_cause_proven": False, "effective_l3_clock_verified": False, "trace": trace_id,
    }
    ran.update({
        "qemu_launch_attempted": True, "qemu_exit_code": 0, "qemu_binary_unchanged": True,
        "guest_checks_completed": False, "guest_kernel_boot_observed": True, "guest_pid1_observed": True,
        "error": REVIEWER.L3_FAILURE_PREFIX + json.dumps(declaration, sort_keys=True, separators=(",", ":")),
        "observation_snapshot_identities": {"serial": serial_id, "trace": trace_id},
        "failure_observation_artifacts": {"serial": {"qualified": False, **serial_id}},
        "serial": {"qualified": False, **serial_id},
        "launch_artifacts": {name: item for name, item in artifacts.items() if name != "init"},
        REVIEWER.FIELDS[3]: {
            "schema": "tb371fc-l3-icc-memory-extract-result-v1", "diagnostic_available": True,
            "retained_inputs_verified": True, "retained_serial_verified": True,
            "retained_snapshot_verified": True,
            "qualified": False, "runtime_qualified": False, "physical_qualified": False,
            "live_seq0_associated": False, "complete_capture_proven": False, "icc_causality_proven": False,
            "synchronous_console_cause_proven": False, "serial_identity": serial_id, "transport": transport,
            "snapshot": {"name": "l3-icc-memory-snapshot.bin", **identity(snap)},
        },
    })
    return {
        "prepare.json": json_bytes(prepared), "inputs/build.json": built_raw,
        "guest/launch.json": json_bytes(launched), "guest/run.json": json_bytes(ran),
        "guest/serial.log": serial, "guest/l3-icc-memory-snapshot.bin": snap,
        "inputs/icc-bundle/bundle.json": manifest_raw, "inputs/init": init,
    }


def edit_json(members, name, edit):
    value = json.loads(members[name])
    edit(value)
    members[name] = json_bytes(value)


def refresh_build_capture(members):
    pin = identity(members["inputs/build.json"])
    for name in ("guest/launch.json", "guest/run.json"):
        def change(value):
            item = value[REVIEWER.FIELDS[2]]["/owned/runtime/inputs/build.json"]
            item["identity"] = pin
            item["stat"]["st_size"] = pin["bytes"]
        edit_json(members, name, change)


def refresh_manifest_links(members):
    pin = identity(members["inputs/icc-bundle/bundle.json"])
    for name in ("prepare.json", "inputs/build.json", "guest/launch.json", "guest/run.json"):
        def change(value):
            value["icc_kernel_bundle"]["manifest"] = pin
            if name == "prepare.json":
                value["bundle_leaves"]["bundle.json"] = pin
        edit_json(members, name, change)
    refresh_build_capture(members)


def change_bundle(members, edit):
    for name in ("prepare.json", "inputs/build.json", "guest/launch.json", "guest/run.json"):
        edit_json(members, name, lambda value: edit(value["icc_kernel_bundle"]))
    refresh_build_capture(members)


def owned_archive(members):
    # Extra names are intentionally safe ZIP entries, never selected payloads.
    entries = [(REVIEWER.PREFIX + name, raw) for name, raw in members.items()]
    entries.extend([
        (REVIEWER.PREFIX + "guest/trace.log", b"UNSELECTED TRACE MUST NOT BE OPENED"),
        ("cpufreq-fetch/artifact-code.py", b"raise RuntimeError('MUST NOT EXECUTE')"),
    ])
    return make_archive(entries)


def owned_pins(members, archive):
    stack = ExitStack()
    stack.enter_context(patch.object(REVIEWER, "MEMBER_PINS",
                                    {name: identity(raw) for name, raw in members.items()}))
    stack.enter_context(patch.object(REVIEWER, "ZIP_PIN", identity(archive)))
    return stack


class EightMemberContracts(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="owned-l3-reader-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.last_report = {}
        self.last_reads = []

    def assert_payload_scope(self, value):
        PayloadAndInputContracts.assert_unqualified(self, value)
        self.assertIs(value["unknown_device_tokens_emitted"], False)

    def assert_main_scope(self, report):
        for key in (
                "qualified", "original_runtime_requalified", "guest_rerun_performed",
                "payload_execution_performed", "consumer_imported_or_executed", "kernel_patch_executed",
                "strict_l3_recomputed", "legacy184_recomputed", "live_seq0_associated",
                "complete_capture_proven", "icc_causality_proven",
                "synchronous_console_cause_proven", "effective_l3_clock_verified",
                "physical_qualified", "runtime_qualified", "gpu_qualified",
                "raw_serial_or_snapshot_emitted", "trace_member_read",
                "config_or_image_bytes_read", "cms_or_depmod_reverification_performed",
                "original_runtime_fd_reopened", "original_capture_inode_reobserved",
                "original_runtime_source_files_reobserved", "producer_source_bytes_read",
                "private_preflight_or_operation_receipts_read"):
            self.assertIs(report[key], False, key)

    def review(self, members, *, changed_second_read=None):
        raw = owned_archive(members)
        self.last_report, self.last_reads = {}, []
        with owned_pins(members, raw):
            archive, inventory = REVIEWER.open_archive(raw)
            with archive:
                original_open = archive.open
                counts = {}
                allowed = {REVIEWER.PREFIX + name for name in members}

                def observed_open(item, *args, **kwargs):
                    name = item.filename if isinstance(item, zipfile.ZipInfo) else item
                    self.assertIn(name, allowed, "reader opened an unselected payload")
                    self.last_reads.append(name)
                    counts[name] = counts.get(name, 0) + 1
                    stream = original_open(item, *args, **kwargs)
                    if name == REVIEWER.PREFIX + str(changed_second_read) and counts[name] == 2:
                        # Model a changed second archive view, after an actual
                        # decompression. Do not replace member()/retention.
                        with stream:
                            value = stream.read()
                        self.assertTrue(value)
                        return io.BytesIO(bytes([value[0] ^ 1]) + value[1:])
                    return stream

                with patch.object(archive, "open", side_effect=observed_open):
                    REVIEWER.review_members(archive, DECODER, self.last_report)
        return self.last_report, inventory

    def main_review(self, members, *, after_review=None):
        directory = Path(tempfile.mkdtemp(dir=self.root))
        linux = directory / "fixed-linux"
        decoder = linux / DECODER_RELATIVE
        decoder.parent.mkdir(parents=True)
        decoder.write_bytes(DECODER_BYTES)
        reader = directory / "reader.py"
        reader.write_bytes(Path(REVIEWER.__file__).read_bytes())
        raw = owned_archive(members)
        archive = directory / "owned.zip"
        archive.write_bytes(raw)
        run, artifact, repository = api_fixture(identity(raw))
        paths = {"archive": archive, "decoder_source": decoder, "reader_source": reader}
        for role, value in (("run_api", run), ("artifact_api", artifact), ("repository_api", repository)):
            path = directory / (role + ".json")
            path.write_bytes(json_bytes(value))
            paths[role] = path
        output = directory / "out"
        argv = [
            "l3_memory_artifact_review.py", "--archive", str(archive),
            "--artifact-metadata", str(paths["artifact_api"]),
            "--run-metadata", str(paths["run_api"]),
            "--repository-metadata", str(paths["repository_api"]),
            "--linux-repo", str(linux), "--output", str(output),
        ]
        environment = {
            "GITHUB_REPOSITORY": REVIEWER.REPOSITORY, "GITHUB_EVENT_NAME": "push",
            "GITHUB_RUN_ATTEMPT": "1", "GITHUB_REF": REVIEWER.READER_BRANCH,
            "GITHUB_SHA": "a" * 40, "GITHUB_RUN_ID": "987654321",
        }
        original_review = REVIEWER.review_members
        invoked = []

        def observed_review(*args):
            invoked.append(True)
            try:
                return original_review(*args)
            finally:
                if after_review is not None:
                    after_review(paths)

        captured = io.StringIO()
        with owned_pins(members, raw), patch.object(REVIEWER, "__file__", str(reader)), \
                patch.dict(os.environ, environment, clear=True), patch("sys.argv", argv), \
                patch.object(REVIEWER, "review_members", side_effect=observed_review), \
                redirect_stdout(captured):
            rc = REVIEWER.main()
        emitted = (output / "review.json").read_bytes()
        self.assertEqual(captured.getvalue().encode("ascii"), emitted)
        self.assertLessEqual(len(emitted), 128 * 1024)
        self.assertEqual(invoked, [True])
        report = json.loads(emitted)
        self.assert_main_scope(report)
        return rc, report, emitted, paths

    def test_eight_member_review_reads_only_selection_and_preserves_original_failure(self):
        members = authored_members()
        report, inventory = self.review(members)
        self.assertEqual(inventory["entries"], 10)
        self.assertIs(inventory["extraction_performed"], False)
        self.assertEqual(set(report["selected_members"]), set(members))
        self.assertEqual(report["selected_payload_member_count"], 8)
        self.assertEqual(len(self.last_reads), 16)
        for name in members:
            self.assertEqual(self.last_reads.count(REVIEWER.PREFIX + name), 2)
            self.assertEqual(report["selected_members"][name], identity(members[name]))
        self.assertIs(report["selected_member_payloads_reread"], True)
        self.assertIs(report["unselected_archive_payloads_read"], False)
        self.assertIs(report["serial_decodes_to_exact_retained_snapshot"], True)
        self.assertIs(report["producer_transport_result_matches_independent_decode"], True)
        self.assertEqual(report["original_runtime_fields"]["guest_checks_completed"],
                         {"present": True, "type": "bool", "value": False})
        error = json.loads(members["guest/run.json"])["error"]
        self.assertEqual(report["original_runtime_fields"]["error"]["value"], error)
        self.assertIs(report["original_error_declaration"]["strict_l3_recomputed"], False)
        binding = report["record_bindings"]
        self.assertIs(binding["original_post_exit_serial"]["ends_with_newline"], True)
        self.assertEqual(binding["fd_declarations"]["declared_count"], 7)
        self.assertIs(binding["init"]["binary_executed"], False)
        self.assertEqual(binding["capture_declarations"]["declared_input_count"], 4)
        self.assertIs(binding["bundle"]["config_and_image_independently_reread"], False)
        self.assertIs(binding["bundle"]["declared_module_dag_recomputed"], False)
        self.assertIs(binding["capture_declarations"]["original_capture_inode_reobserved"], False)
        self.assert_payload_scope(report["payload_observation"])

    def test_maximum_real_257_record_main_is_bounded_and_validates_unsampled_middle(self):
        # Unknown 24-byte tokens exercise the actual identity-only projection.
        # Every source-format line is checked before first/last output selection.
        token = "opaque\\quoted\"name" + "x" * 6
        self.assertEqual(len(token), 24)
        rows = [before(index, request_dev=token, maximum_dev=token, scanned=64,
                       enabled=64, scan_complete=0) +
                after(index, set_rc=-22) for index in range(1, 129)]
        payload = b"".join(rows) + budget()
        members = authored_members(payload)
        rc, report, emitted, _ = self.main_review(members)
        self.assertEqual(rc, 0)
        self.assertIs(report["diagnostic_completed"], True)
        self.assertIs(report["reader_current_inputs_unchanged"], True)
        self.assertNotIn("error", report)
        observed = report["payload_observation"]
        self.assertEqual((observed["record_count"], observed["paired_count"]), (257, 128))
        self.assertEqual([item["call"] for item in observed["pair_samples"]],
                         list(range(1, 9)) + list(range(121, 129)))
        self.assertEqual((observed["pair_sample_limit"], observed["omitted_pair_count"]), (16, 112))
        self.assertIs(observed["pair_samples_complete"], False)
        self.assertEqual((observed["issue_count"], len(observed["issues"]),
                          observed["omitted_issue_count"]), (257, 8, 249))
        self.assertIs(observed["issues_complete"], False)
        self.assertEqual(observed["partial_request_scan_count"], 128)
        self.assertEqual(observed["provider_nonzero_return_count"], 128)
        self.assertIs(observed["event_budget_notice_observed"], True)
        self.assertNotIn("pairs", observed)
        self.assertNotIn(token.encode("ascii"), emitted)
        self.assertNotIn("opaque", emitted.decode("ascii"))
        self.assert_payload_scope(observed)
        self.assertEqual(report["source"]["original_conclusion"], "failure")
        self.assertEqual(report["original_runtime_fields"]["guest_checks_completed"]["value"], False)
        # The bad line is not one of the emitted pair samples. Codec validation
        # still succeeds; only the new exact payload parser rejects this unit.
        bad_rows = list(rows)
        bad_rows[79] = bad_rows[79].replace(b"units=kBps", b"units=Mbps", 1)
        bad_members = authored_members(b"".join(bad_rows) + budget())
        bad_rc, bad_report, _, _ = self.main_review(bad_members)
        self.assertEqual(bad_rc, 1)
        self.assertIs(bad_report["diagnostic_completed"], False)
        self.assertIs(bad_report["reader_current_inputs_unchanged"], True)
        self.assertEqual(bad_report["error"]["label"], "payload-unknown-or-malformed-format")
        self.assertEqual(bad_report["error"]["details"]["snapshot_physical_lf"], 160)
        self.assertNotIn("payload_observation", bad_report)
        self.assertIs(bad_report["serial_decodes_to_exact_retained_snapshot"], True)

    def test_phase_typed_fd_and_manifest_contracts_reject_at_real_checksites(self):
        def both(members, edit):
            for name in ("guest/launch.json", "guest/run.json"):
                edit_json(members, name, edit)

        def bad_manifest(members, edit):
            edit_json(members, "inputs/icc-bundle/bundle.json", edit)
            refresh_manifest_links(members)

        cases = [
            ("early-init", lambda m: edit_json(m, "prepare.json", lambda r:
             r.update({REVIEWER.FIELDS[1]: identity(m["inputs/init"])})), "extraction-phase-order"),
            ("build-capture", lambda m: edit_json(m, "inputs/build.json", lambda r:
             r.update({REVIEWER.FIELDS[2]: {}})), "extraction-phase-order"),
            ("launch-result", lambda m: edit_json(m, "guest/launch.json", lambda r:
             r.update({REVIEWER.FIELDS[3]: {}})), "extraction-phase-order"),
            ("configuration-typed", lambda m: edit_json(m, "prepare.json", lambda r:
             r[REVIEWER.FIELDS[0]].update({"post_complete_transport_only": 1})),
             "four-phase-extraction-selection"),
            ("launch-false-not-zero", lambda m: edit_json(m, "guest/launch.json", lambda r:
             r.update({"guest_pid1_observed": 0})), "original-launch-flags"),
            ("exit-false-not-zero", lambda m: edit_json(m, "guest/run.json", lambda r:
             r.update({"qemu_exit_code": False})), "original-run-binding"),
            ("fd-boolean", lambda m: both(m, lambda r: r.update({"qemu_fd": True})),
             "original-seven-fd-declarations"),
            ("fd-duplicate", lambda m: both(m, lambda r: r.update({"qemu_fd": 4})),
             "original-seven-fd-declarations"),
            ("bad-elf", lambda m: m.__setitem__("inputs/init", b"\x00" * 64),
             "retained-init-elf-format"),
            ("compile-macro", lambda m: edit_json(m, "inputs/build.json", lambda r:
             r["commands"][0]["argv"].__setitem__(2, "-DCONSUMER_L3_ICC_MEMORY_EXTRACT=0")),
             "declared-compile-macro-output"),
            ("capture-boolean-stat", lambda m: both(m, lambda r:
             r[REVIEWER.FIELDS[2]]["/owned/runtime/inputs/init"]["stat"].update({"st_ino": True})),
             "original-capture-declaration"),
            ("source-identity", lambda m: edit_json(m, "prepare.json", lambda r:
             r["sources"]["linux"]["files"][DECODER_RELATIVE].update({"bytes": 1})),
             "original-linux-source-identities"),
            ("duplicate-kconfig", lambda m: bad_manifest(m, lambda r:
             r["config_dependency_sources"]["fixed_sources"]["lib/Kconfig.debug"].update({"mode": "0400"})),
             "manifest-duplicate-kconfig-source"),
            ("claim-typed", lambda m: bad_manifest(m, lambda r:
             r["l3_memory_snapshot"].update({"runtime_cmdline_checked": 0})), "manifest-memory-claim"),
            ("input-typed", lambda m: change_bundle(m, lambda b:
             b["l3_icc_memory_snapshot_inputs"].update({"consumer_private_baseline_read": 0})),
             "consumer-memory-input-declaration"),
            ("mixed-selector", lambda m: change_bundle(m, lambda b:
             b.update({"l3_icc_diagnostic_inputs": {}})), "orphan-or-mixed-input-selector"),
            ("duplicate-json", lambda m: m.__setitem__("prepare.json",
             m["prepare.json"][:-2] + b',"passed":true}\n'), "duplicate-json-key"),
        ]
        # First exercise the exact positive through every later binding. An
        # early unrelated setup failure cannot count as a negative's success.
        self.review(authored_members())
        for name, edit, label in cases:
            with self.subTest(name=name):
                members = authored_members()
                edit(members)
                with self.assertRaisesRegex(ValueError, "^" + label + "$"):
                    self.review(members)

    def test_original_normal_serial_and_real_transport_result_cannot_be_substituted(self):
        members = authored_members()
        self.review(members)
        # Keep the failure-only serial alias exact; delete only the mandatory
        # normal post-exit observation. A timeout-shaped alias cannot replace it.
        missing = copy.deepcopy(members)
        edit_json(missing, "guest/run.json", lambda r: r["observation_snapshot_identities"].pop("serial"))
        with self.assertRaisesRegex(ValueError, "^original-post-exit-serial-required$"):
            self.review(missing)
        wrong = copy.deepcopy(members)
        original = wrong["guest/l3-icc-memory-snapshot.bin"]
        wrong["guest/l3-icc-memory-snapshot.bin"] = original.replace(b"request_peak=19660800",
                                                                   b"request_peak=19660801", 1)
        self.assertNotEqual(wrong["guest/l3-icc-memory-snapshot.bin"], original)
        with self.assertRaisesRegex(ValueError, "^serial-snapshot-byte-equivalence$"):
            self.review(wrong)
        for key, value in (("qualified", True), ("retained_snapshot_verified", 1)):
            with self.subTest(result_field=key):
                changed = copy.deepcopy(members)
                edit_json(changed, "guest/run.json",
                          lambda r: r[REVIEWER.FIELDS[3]].update({key: value}))
                with self.assertRaisesRegex(ValueError, "^original-extraction-result$"):
                    self.review(changed)
        mismatched = copy.deepcopy(members)
        edit_json(mismatched, "guest/run.json", lambda r:
                  r["observation_snapshot_identities"]["trace"].update({"bytes": 1}))
        with self.assertRaisesRegex(ValueError, "^original-l3-error-trace-alias$"):
            self.review(mismatched)
        promoted = copy.deepcopy(members)
        edit_json(promoted, "guest/run.json", lambda r: r.update({"guest_checks_completed": True}))
        with self.assertRaisesRegex(ValueError, "^original-run-binding$"):
            self.review(promoted)

    def test_partial_failed_and_unpaired_prefixes_are_data_observations_only(self):
        cases = [
            (b"", True, 0, 0, None),
            (before() + after() + before(2), True, 1, 0, 2),
            (before(scanned=64, enabled=1, scan_complete=0) + after(), False, 1, 1, None),
        ]
        for payload, failed, pairs, partial, pending in cases:
            with self.subTest(capture_failed=failed, pairs=pairs, partial=partial, pending=pending):
                rc, report, _, _ = self.main_review(authored_members(payload, capture_failed=failed))
                self.assertEqual(rc, 0)
                self.assertIs(report["diagnostic_completed"], True)
                value = report["payload_observation"]
                self.assertEqual(value["paired_count"], pairs)
                self.assertEqual(value["partial_request_scan_count"], partial)
                self.assertIs(value["capture_failed"], failed)
                self.assertEqual(None if value["unpaired_before"] is None else
                                 value["unpaired_before"]["fields"]["call"], pending)
                self.assertIs(value["all_observed_before_records_paired"], pending is None)
                self.assert_payload_scope(value)
                self.assertEqual(report["original_runtime_fields"]["guest_checks_completed"]["value"], False)

    def test_selected_member_second_read_is_checked_after_actual_parsers(self):
        members = authored_members()
        self.review(members)
        with self.assertRaisesRegex(ValueError, "^selected-member-changed$"):
            self.review(members, changed_second_read="guest/l3-icc-memory-snapshot.bin")
        self.assertEqual(self.last_report["stage"], "selected-member-retention")
        self.assertEqual(self.last_report["payload_observation"]["paired_count"], 1)
        self.assertIs(self.last_report["serial_decodes_to_exact_retained_snapshot"], True)
        self.assertIs(self.last_report["producer_transport_result_matches_independent_decode"], True)
        self.assertNotIn("selected_member_payloads_reread", self.last_report)
        target = REVIEWER.PREFIX + "guest/l3-icc-memory-snapshot.bin"
        self.assertEqual(self.last_reads.count(target), 2)

    def test_main_final_file_bytes_and_inodes_are_reobserved_after_actual_review(self):
        cases = [
            ("archive", "inode"), ("decoder_source", "bytes"), ("reader_source", "bytes"),
            ("run_api", "inode"), ("artifact_api", "bytes"), ("repository_api", "inode"),
        ]
        for role, kind in cases:
            with self.subTest(role=role, change=kind):
                def mutate(paths):
                    path = paths[role]
                    original = path.read_bytes()
                    if kind == "inode":
                        replacement = path.with_name(path.name + ".replacement")
                        replacement.write_bytes(original)
                        os.replace(replacement, path)
                    else:
                        path.write_bytes(original + b"\n")

                rc, report, _, _ = self.main_review(authored_members(), after_review=mutate)
                self.assertEqual(rc, 1)
                self.assertIs(report["diagnostic_completed"], False)
                self.assertIs(report["reader_current_inputs_unchanged"], False)
                self.assertEqual(report["retention_error_roles"], [role])
                self.assertEqual(report["error"]["label"], "retained-input-changed")
                self.assertIs(report["selected_member_payloads_reread"], True)
                self.assertEqual(report["payload_observation"]["paired_count"], 1)
                self.assertEqual(report["original_runtime_fields"]["guest_checks_completed"]["value"], False)
                self.assertEqual(report["source"]["original_conclusion"], "failure")

    def test_main_payload_failure_stays_primary_when_final_source_retention_also_fails(self):
        payload = before().replace(b"units=kBps", b"units=Mbps", 1) + after()
        members = authored_members(payload)
        expected_message = json.loads(members["guest/run.json"])["error"]

        def mutate(paths):
            path = paths["decoder_source"]
            path.write_bytes(path.read_bytes() + b"\n")

        rc, report, _, _ = self.main_review(members, after_review=mutate)
        self.assertEqual(rc, 1)
        self.assertIs(report["diagnostic_completed"], False)
        self.assertIs(report["reader_current_inputs_unchanged"], False)
        self.assertEqual(report["retention_error_roles"], ["decoder_source"])
        self.assertEqual(report["error"]["label"], "payload-unknown-or-malformed-format")
        self.assertEqual(report["error"]["details"]["snapshot_physical_lf"], 2)
        self.assertEqual(report["stage"], "snapshot-local-record-observation")
        self.assertIs(report["serial_decodes_to_exact_retained_snapshot"], True)
        self.assertNotIn("selected_member_payloads_reread", report)
        self.assertEqual(report["original_runtime_fields"]["error"]["value"], expected_message)



CENSUS_MARKER = b"TB371FC_L3_ICC_CENSUS_V1 "
CENSUS_NODES = (
    "/interconnect-qup-virt", "/soc@0/interconnect@1500000",
    "/soc@0/interconnect@1620000", "/soc@0/interconnect@163d000",
    "/soc@0/interconnect@16e0000", "/soc@0/interconnect@1700000",
    "/soc@0/interconnect@1733000", "/soc@0/interconnect@1740000",
    "/soc@0/interconnect@90c0000", "/soc@0/interconnect@9100000",
    "/soc@0/interconnect@9990000", "/soc@0/interconnect@18590000",
    "/soc@0/video-codec@aa00000", "/soc@0/clock-controller@abf0000",
)
CENSUS_SCOPE = (
    "atomic_snapshot", "managed_flag_observed", "state_callback_proven",
    "icc_global_synced_observed", "pending_set_complete", "snapshot_time_associated",
    "seq0_associated", "icc_cause_proven", "runtime_qualified", "physical_qualified",
)


def census_fixture(unique=0):
    """Independent exact 7079 C schema, with authored sysfs values, never a guest."""
    if type(unique) is not int or not 0 <= unique <= 128:
        raise ValueError("owned census count")
    rows = []
    def row(record_type, **fields):
        text = "record=" + record_type + " " + " ".join(f"{key}={value}" for key, value in fields.items())
        rows.append(CENSUS_MARKER + text.encode("ascii") + b"\n")
    row("begin", targets=14, link_limit=128, sample_limit=16, record_limit=165,
        byte_limit=131072, post_extract_call=1, platform_open_rc=0, platform_read_rc=0,
        platform_close_rc=0, platform_eof=1, platform_entries=14, platform_errors=0)
    drivers = ("qnoc-sm8250",) * 11 + ("osm-l3", "qcom-venus", "sm8250-videocc")
    for index, (node, driver) in enumerate(zip(CENSUS_NODES, drivers)):
        of = "/sys/firmware/devicetree/base" + node
        dev = "/sys/devices/platform/owned-census-" + str(index)
        row("node", index=index, matches=1, expected_of=of, expected_driver=driver,
            of_before_matches=1, of_after_matches=1, of_link_equal=1,
            driver_before_matches=1, driver_after_matches=1, driver_link_equal=1,
            link_open_rc=0, link_read_rc=0, link_close_rc=0, link_eof=1,
            link_entries=4 + (unique if index == 0 else 0),
            link_references=unique if index == 0 else 0, link_errors=0)
        rc, value = (2, 0) if index < 12 else (-2, -1)
        row("node_attributes", index=index, state_before_rc=rc, state_before=value,
            state_after_rc=rc, state_after=value, waiting_before_rc=-2, waiting_before=-1,
            waiting_after_rc=-2, waiting_after=-1)
        for kind, path in (("first_match", dev), ("of_before", of), ("of_after", of),
                           ("driver_before", "/sys/bus/platform/drivers/" + driver),
                           ("driver_after", "/sys/bus/platform/drivers/" + driver)):
            row("node_path", index=index, kind=kind, rc=1, path=path)
    indices = list(range(unique)) if unique <= 16 else list(range(8)) + list(range(unique - 8, unique))
    row("links", unique=unique, limit_hit=0, status_not_tracked=0, status_dormant=unique,
        status_available=0, status_probing=0, status_active=0, status_unbinding=0,
        status_unknown=0, status_unparsed=0, attribute_errors=0, endpoint_errors=0,
        relation_errors=0, nonactive=unique, samples=len(indices), omitted=unique - len(indices))
    for index in indices:
        row("link_sample", index=index, origin_supplier_mask=1, origin_consumer_mask=0,
            relation_errors=0, status_rc=8, status=1, sync_only_rc=2, sync_only=1,
            runtime_pm_rc=2, runtime_pm=0, auto_remove_rc=6, auto_remove=0)
        for kind, path in (
                ("devlink", "/sys/devices/virtual/devlink/platform:owned-census-0--platform:owned-client-" + str(index)),
                ("supplier", "/sys/devices/platform/owned-census-0"),
                ("consumer", "/sys/devices/platform/owned-client-" + str(index))):
            row("link_path", index=index, kind=kind, rc=1, path=path)
    row("end", records=len(rows) + 1, collection_finished=1, **{key: 0 for key in CENSUS_SCOPE})
    return b"".join(rows)


def authored_census_cohort():
    """Rebind only external identity declarations for wholly owned inputs."""
    stack = ExitStack()
    values = {
        "SOURCE_RUN": 90000000001, "SOURCE_HEAD": "c" * 40, "SOURCE_TREE": "d" * 40,
        "SOURCE_BRANCH": "owned-census-runtime", "ARTIFACT_ID": 90000000002,
        "ARTIFACT_NAME": "owned-census-public-artifact",
        "LINUX_COMMIT": "e" * 40, "LINUX_TREE": "f" * 40,
        "C_PIN": {"bytes": 154686,
                  "sha256": "d5e8ff4633837b499376ecd179ccba22c8b18d20646742884b7c1ca8244b7342"},
        "CONSUMER_PIN": identity(b"unopened authored census consumer declaration"),
        "CENSUS_DECODER_CHECKOUT": {"commit": "1" * 40, "tree": "2" * 40},
    }
    for name, value in values.items():
        stack.enter_context(patch.object(REVIEWER, name, value))
    return stack


def owned_census_pins(members, archive, *, transport_mode="snapshot"):
    stack = owned_pins(members, archive)
    with zipfile.ZipFile(io.BytesIO(archive)) as owned:
        regular = sum(not item.is_dir() for item in owned.infolist())
    declared = {
        "transport_mode": transport_mode, "archive_regular_files": regular,
        "run": REVIEWER.SOURCE_RUN, "head": REVIEWER.SOURCE_HEAD,
        "tree": REVIEWER.SOURCE_TREE, "branch": REVIEWER.SOURCE_BRANCH,
        "artifact_id": REVIEWER.ARTIFACT_ID, "artifact_name": REVIEWER.ARTIFACT_NAME,
        "zip": identity(archive), "members": {name: identity(raw) for name, raw in members.items()},
        "runtime_linux": {"commit": REVIEWER.LINUX_COMMIT, "tree": REVIEWER.LINUX_TREE,
                          "c_source": dict(REVIEWER.C_PIN), "consumer_source": dict(REVIEWER.CONSUMER_PIN)},
    }
    stack.enter_context(patch.object(REVIEWER, "CENSUS_COHORT_PIN", declared))
    return stack


def census_members(payload=None, *, census_bytes=None, census_first=False):
    members = authored_members(payload)
    census_bytes = census_fixture() if census_bytes is None else census_bytes
    original = members["guest/serial.log"]
    serial = census_bytes + original if census_first else original + census_bytes
    members["guest/serial.log"] = serial
    transport, recovered = DECODER.decode_transport(serial)
    if recovered != members["guest/l3-icc-memory-snapshot.bin"]:
        raise ValueError("owned snapshot changed while adding independent census")
    serial_id = {**identity(serial),
                 "line_count": serial.count(b"\n") + int(bool(serial) and not serial.endswith(b"\n")),
                 "ends_with_newline": serial.endswith(b"\n"), "max_bytes": 64 * 1024 * 1024}
    def update(record):
        record["observation_snapshot_identities"]["serial"] = serial_id
        record["failure_observation_artifacts"]["serial"] = {"qualified": False, **serial_id}
        record["serial"] = {"qualified": False, **serial_id}
        record[REVIEWER.FIELDS[3]]["serial_identity"] = serial_id
        record[REVIEWER.FIELDS[3]]["transport"] = transport
    edit_json(members, "guest/run.json", update)
    return members


def failure_census_members(*, stage="read_all", rc=-5, census_bytes=None,
                           error_wire=None, census_first=False, tail=b""):
    """A seven-leaf owned failed extraction, with independently authored error fields."""
    members = authored_members()
    del members["guest/l3-icc-memory-snapshot.bin"]
    census_bytes = census_fixture() if census_bytes is None else census_bytes
    if error_wire is None:
        error_wire = (b"TB371FC_L3_ICC_MEMORY_HEX_V1 record=error stage=" +
                      stage.encode("ascii") + b" rc=" + str(rc).encode("ascii") + b"\n")
    prefix = b"Owned error-path fixture; no guest executed.\n"
    serial = prefix + (census_bytes + error_wire if census_first else error_wire + census_bytes) + tail
    members["guest/serial.log"] = serial
    position = serial.find(error_wire)
    if position < 0:
        raise ValueError("authored error record absent from fixture")
    error = {"code": "extractor-reported-error",
             "physical_lf": serial[:position].count(b"\n") + 1,
             "record_identity": identity(error_wire), "stage": stage, "rc": rc}
    serial_id = {
        **identity(serial), "line_count": serial.count(b"\n") + int(bool(serial) and not serial.endswith(b"\n")),
        "ends_with_newline": serial.endswith(b"\n"), "max_bytes": 64 * 1024 * 1024,
    }
    def update(record):
        record["observation_snapshot_identities"]["serial"] = serial_id
        record["failure_observation_artifacts"]["serial"] = {"qualified": False, **serial_id}
        record["serial"] = {"qualified": False, **serial_id}
        record[REVIEWER.FIELDS[3]] = {
            "schema": "tb371fc-l3-icc-memory-extract-result-v1",
            "diagnostic_available": False, "retained_inputs_verified": False,
            "retained_serial_verified": False, "retained_snapshot_verified": False,
            "qualified": False, "runtime_qualified": False, "physical_qualified": False,
            "live_seq0_associated": False, "complete_capture_proven": False,
            "icc_causality_proven": False, "synchronous_console_cause_proven": False,
            "error": error,
        }
    edit_json(members, "guest/run.json", update)
    return members


class CensusExtensionContracts(unittest.TestCase):
    def setUp(self):
        EightMemberContracts.setUp(self)

    def assert_main_scope(self, report):
        EightMemberContracts.assert_main_scope(self, report)

    def main_census(self, members, *, after_review=None, changed_second_read=None, ready=True,
                    transport_mode="snapshot"):
        directory = Path(tempfile.mkdtemp(dir=self.root))
        linux = directory / "fixed-decoders"
        decoder, census = linux / DECODER_RELATIVE, linux / CENSUS_RELATIVE
        decoder.parent.mkdir(parents=True)
        decoder.write_bytes(DECODER_BYTES)
        census.write_bytes(CENSUS_BYTES)
        reader = directory / "reader.py"
        reader.write_bytes(Path(REVIEWER.__file__).read_bytes())
        raw = owned_archive(members)
        archive_path = directory / "owned.zip"; archive_path.write_bytes(raw)
        run, artifact, repository = api_fixture(identity(raw))
        paths = {"archive": archive_path, "decoder_source": decoder,
                 "census_decoder_source": census, "reader_source": reader}
        for role, value in (("run_api", run), ("artifact_api", artifact), ("repository_api", repository)):
            path = directory / (role + ".json"); path.write_bytes(json_bytes(value)); paths[role] = path
        output = directory / "out"
        argv = ["l3_memory_artifact_review.py", "--census", "--archive", str(archive_path),
                "--artifact-metadata", str(paths["artifact_api"]),
                "--run-metadata", str(paths["run_api"]),
                "--repository-metadata", str(paths["repository_api"]),
                "--linux-repo", str(linux), "--output", str(output)]
        environment = {"GITHUB_REPOSITORY": REVIEWER.REPOSITORY, "GITHUB_EVENT_NAME": "push",
                       "GITHUB_RUN_ATTEMPT": "1", "GITHUB_REF": REVIEWER.CENSUS_READER_BRANCH,
                       "GITHUB_SHA": "a" * 40, "GITHUB_RUN_ID": "987654321"}
        original_review, original_member = REVIEWER.review_members, REVIEWER.member
        invoked, read_names, counts = [], [], {}
        def observed_member(archive, name, cap):
            self.assertIn(name, members)
            value = original_member(archive, name, cap)
            read_names.append(name); counts[name] = counts.get(name, 0) + 1
            if name == changed_second_read and counts[name] == 2:
                return bytes([value[0] ^ 1]) + value[1:]
            return value
        def observed_review(*args, **kwargs):
            invoked.append(True)
            try:
                return original_review(*args, **kwargs)
            finally:
                if after_review is not None:
                    after_review(paths)
        stream = io.StringIO()
        with owned_census_pins(members, raw, transport_mode=transport_mode), \
                patch.object(REVIEWER, "__file__", str(reader)), \
                patch.dict(os.environ, environment, clear=True), patch("sys.argv", argv), \
                patch.object(REVIEWER, "member", side_effect=observed_member), \
                patch.object(REVIEWER, "review_members", side_effect=observed_review), \
                ExitStack() as state, redirect_stdout(stream):
            if not ready:
                state.enter_context(patch.object(REVIEWER, "CENSUS_COHORT_PIN", None))
                state.enter_context(patch.object(REVIEWER, "file_snapshot",
                                                side_effect=AssertionError("unready census opened input")))
            rc = REVIEWER.main()
        emitted = (output / "review.json").read_bytes()
        self.assertEqual(stream.getvalue().encode("ascii"), emitted)
        self.assertLessEqual(len(emitted), 128 * 1024)
        report = json.loads(emitted); self.assert_main_scope(report)
        self.assertEqual(invoked, [True] if ready else [])
        return rc, report, emitted, paths, read_names

    def test_default_stays_independent_and_census_rejects_unpinned_or_historical_cohort(self):
        with patch.object(REVIEWER, "load_census_decoder",
                          side_effect=AssertionError("default mode loaded census")):
            rc, report, _, _ = EightMemberContracts.main_review(self, authored_members())
        self.assertEqual(rc, 0)
        self.assertNotIn("census_observation", report)
        self.assertNotIn("census_input_binding", report)
        self.assertNotIn("census_decoder_source", report["retained_inputs"])
        with authored_census_cohort():
            rc, report, _, _, reads = self.main_census(census_members(), ready=False)
        self.assertEqual(rc, 1); self.assertEqual(reads, [])
        self.assertEqual(report["error"]["label"], "census-cohort-not-pinned")
        self.assertEqual(report["retained_inputs"], {})
        # Even a copied matching dictionary cannot relabel the old #197 anchors.
        members = authored_members(); raw = owned_archive(members)
        with owned_census_pins(members, raw), \
                patch.object(REVIEWER, "CENSUS_DECODER_CHECKOUT", {"commit": "1" * 40, "tree": "2" * 40}):
            with self.assertRaisesRegex(ValueError, "^historical-cohort-is-not-census$"):
                REVIEWER.census_cohort_binding()
        for raw in (b"", CENSUS_BYTES + b"\n", CENSUS_BYTES[:-1], b"raise RuntimeError('not loaded')"):
            with self.subTest(identity=identity(raw)), \
                    self.assertRaisesRegex(ValueError, "^fixed-census-decoder-source$"):
                REVIEWER.load_census_decoder(raw, Path("/not-opened.py"))
        self.assertTrue(callable(REVIEWER.load_census_decoder(CENSUS_BYTES, CENSUS_FILE).decode_census))

    def test_complete_maximum_census_and_257_snapshot_share_original_serial_and_eight_members(self):
        payload = b"".join(before(call) + after(call) for call in range(1, 129)) + budget()
        with authored_census_cohort():
            members = census_members(payload, census_bytes=census_fixture(128))
            original_error = json.loads(members["guest/run.json"])["error"]
            rc, report, emitted, _, reads = self.main_census(members)
        self.assertEqual(rc, 0)
        self.assertIs(report["diagnostic_completed"], True)
        self.assertEqual(report["payload_observation"]["paired_count"], 128)
        self.assertTrue(report["payload_observation"]["event_budget_notice_observed"])
        census = report["census_observation"]
        self.assertEqual(census["records"], 165); self.assertEqual(len(census["nodes"]), 14)
        self.assertEqual(census["producer_link_summary"]["unique"], 128)
        self.assertEqual(len(census["output_link_samples"]), 16)
        self.assertEqual(census["sample_verification"]["omitted_nonactive_count"], 112)
        self.assertIs(census["sample_verification"]["hidden_link_fields_independently_verified"], False)
        for value in census["scope"].values():
            self.assertIs(value, False)
        self.assertIs(census["qualified"], False)
        self.assertEqual(census["serial_identity"], report["transport"]["serial_identity"])
        self.assertGreater(census["begin"]["physical_lf"], report["transport"]["end"]["physical_lf"])
        self.assertIs(report["census_uses_original_retained_serial"], True)
        self.assertIs(report["census_report_projected"], False)
        self.assertIs(report["census_emission_is_snapshot_capture_time"], False)
        self.assertEqual(report["original_runtime_fields"]["error"]["value"], original_error)
        self.assertEqual(len(reads), 16)
        for name in members:
            self.assertEqual(reads.count(name), 2)
        self.assertEqual(report["selected_payload_member_count"], 8)
        self.assertIs(report["unselected_archive_payloads_read"], False)
        self.assertEqual(report["reviewed_decoder"]["commit"], "ff50a90aaf03abe122d885289ce47e42a01c8c3d")
        self.assertEqual(report["reviewed_census_decoder"]["commit"], "975e1a0096b46e8769ab3ff2b6699c906341b289")
        self.assertEqual(report["census_input_binding"]["runtime_linux_commit"], "e" * 40)
        self.assertEqual(report["census_input_binding"]["decoder_source_checkout_declaration"]["commit"], "1" * 40)
        self.assertIs(report["census_input_binding"]["decoder_checkout_git_metadata_reobserved"], False)
        self.assertLessEqual(len(emitted), 128 * 1024)
        self.assertEqual(report["retained_inputs"]["census_decoder_source"], CENSUS_ID)

    def test_actual_codec_rejects_missing_truncated_duplicate_reordered_and_scope_escalation(self):
        good = census_fixture(1)
        cases = (
            (b"", False, "census-missing-envelope-or-end"),
            (good[:-1], False, "census-physical-record"),
            (good + good.splitlines(keepends=True)[-1], False, "census-record-after-end"),
            (good, True, "census-must-follow-memory-transport"),
            (good.replace(b"seq0_associated=0", b"seq0_associated=1", 1), False, "census-scope-escalation"),
        )
        for serial, first, label in cases:
            with self.subTest(label=label), authored_census_cohort():
                members = census_members(census_bytes=serial, census_first=first)
                original_error = json.loads(members["guest/run.json"])["error"]
                rc, report, _, _, reads = self.main_census(members)
            self.assertEqual(rc, 1); self.assertIs(report["diagnostic_completed"], False)
            self.assertEqual(report["error"]["label"], label)
            self.assertEqual(report["stage"], "independent-reviewed-census")
            self.assertEqual(report["original_runtime_fields"]["error"]["value"], original_error)
            self.assertIs(report["serial_decodes_to_exact_retained_snapshot"], True)
            self.assertEqual(report["payload_observation"]["paired_count"], 1)
            self.assertIs(report["selected_member_payloads_reread"], True)
            self.assertEqual(len(reads), 16)
            self.assertIs(report["reader_current_inputs_unchanged"], True)
        with authored_census_cohort():
            members = census_members(census_bytes=good + CENSUS_MARKER + b"record=end\n")
            del_normal = json.loads(members["guest/run.json"])
            del del_normal["observation_snapshot_identities"]["serial"]
            members["guest/run.json"] = json_bytes(del_normal)
            rc, report, _, _, reads = self.main_census(members)
        self.assertEqual(rc, 1)
        self.assertEqual(report["error"]["label"], "original-post-exit-serial-required")
        self.assertNotIn("census_observation", report)
        self.assertEqual(len(reads), 8)

    def test_added_source_and_member_final_rechecks_preserve_original_error(self):
        for mutation in ("content", "inode", "symlink"):
            def change(paths):
                path = paths["census_decoder_source"]
                if mutation == "content":
                    path.write_bytes(path.read_bytes() + b"\n")
                else:
                    target = path.with_name("owned-replacement.py")
                    target.write_bytes(path.read_bytes())
                    self.assertNotEqual(target.stat().st_ino, path.stat().st_ino)
                    if mutation == "inode":
                        os.replace(target, path)
                    else:
                        path.unlink(); path.symlink_to(target)
            with self.subTest(mutation=mutation), authored_census_cohort():
                members = census_members()
                error = json.loads(members["guest/run.json"])["error"]
                rc, report, _, _, _ = self.main_census(members, after_review=change)
            self.assertEqual(rc, 1)
            self.assertIs(report["census_observation"]["protocol_complete"], True)
            self.assertIs(report["diagnostic_completed"], False)
            self.assertIs(report["reader_current_inputs_unchanged"], False)
            self.assertEqual(report["retention_error_roles"], ["census_decoder_source"])
            self.assertEqual(report["original_runtime_fields"]["error"]["value"], error)
        with authored_census_cohort():
            members = census_members(census_bytes=census_fixture()[:-1])
            rc, report, _, _, reads = self.main_census(members, changed_second_read="guest/serial.log")
        self.assertEqual(rc, 1)
        self.assertEqual(report["error"]["label"], "census-physical-record")
        self.assertEqual(report["selected_member_retention_error"]["label"], "selected-member-changed")
        self.assertEqual(reads.count("guest/serial.log"), 2)
        self.assertIs(report["reader_current_inputs_unchanged"], True)
        self.assertNotIn("selected_member_payloads_reread", report)
        with authored_census_cohort():
            members = census_members()
            rc, report, _, _, _ = self.main_census(members, changed_second_read="inputs/init")
        self.assertEqual(rc, 1)
        self.assertEqual(report["error"]["label"], "selected-member-changed")
        self.assertIs(report["census_observation"]["protocol_complete"], True)

    def test_overall_report_limit_rejects_instead_of_omitting_census_fields(self):
        payload = b"".join(before(call) + after(call) for call in range(1, 129)) + budget()
        with authored_census_cohort():
            members = census_members(payload, census_bytes=census_fixture(128))
            rc, report, emitted, _, _ = self.main_census(members)
            self.assertEqual(rc, 0)
            self.assertEqual(len(report["census_observation"]["output_link_samples"]), 16)
            # A narrower authored limit exercises the unchanged final budget
            # path after both genuine decoders and all eight member rechecks.
            # The actual production ceiling remains 128 KiB.
            with patch.object(REVIEWER, "REPORT_LIMIT", len(emitted) - 1024):
                rc, reduced, _, _, reads = self.main_census(members)
        self.assertEqual(rc, 1); self.assertIs(reduced["diagnostic_completed"], False)
        self.assertEqual(reduced["error"]["label"], "finite-report-budget")
        self.assertEqual(len(reads), 16)
        self.assertEqual(reduced["original_runtime_fields"], report["original_runtime_fields"])
        self.assertGreater(reduced["unemitted_report_identity"]["bytes"], 0)
        self.assertNotIn("census_observation", reduced)


    def test_seven_member_three_real_c_error_branches_preserve_failure_and_full_census(self):
        cases = (("mount", -16), ("read_all", -5), ("empty", 0))
        for stage, error_rc in cases:
            with self.subTest(stage=stage), authored_census_cohort():
                error_wire = (b"<6>[   17.123] TB371FC_L3_ICC_MEMORY_HEX_V1 record=error stage=" +
                              stage.encode("ascii") + b" rc=" + str(error_rc).encode("ascii") + b"\r\n")
                members = failure_census_members(
                    stage=stage, rc=error_rc, error_wire=error_wire, census_bytes=census_fixture(128))
                original = json.loads(members["guest/run.json"])
                rc, report, emitted, _, reads = self.main_census(
                    members, transport_mode="extractor-error")
            self.assertEqual(rc, 0)
            self.assertIs(report["diagnostic_completed"], True)
            self.assertEqual(report["census_input_binding"]["transport_mode"], "extractor-error")
            self.assertEqual(report["selected_payload_member_count"], 7)
            self.assertEqual(len(reads), 14)
            self.assertNotIn("guest/l3-icc-memory-snapshot.bin", reads)
            for name in members:
                self.assertEqual(reads.count(name), 2)
            failure = report["transport_failure"]
            self.assertEqual(failure["error"], original[REVIEWER.FIELDS[3]]["error"])
            self.assertEqual(failure["error"]["record_identity"], identity(error_wire))
            self.assertEqual(failure["error"]["physical_lf"], 2)
            self.assertEqual(failure["selected_record_count"], 1)
            self.assertEqual(failure["selected_trailing_cr_count"], 1)
            self.assertIs(failure["full_serial_scanned"], True)
            self.assertIs(failure["fixed_decoder_exception_matches"], True)
            self.assertIs(failure["stage_return_matches_fixed_c_branch"], True)
            for key in ("transport_complete", "diagnostic_available", "snapshot_available",
                        "snapshot_member_selected", "snapshot_existence_in_archive_inferred"):
                self.assertIs(failure[key], False)
            self.assertIs(report["memory_diagnostic_available"], False)
            self.assertIs(report["retained_snapshot_available"], False)
            self.assertIs(report["snapshot_payload_observation_available"], False)
            self.assertIs(report["serial_decodes_to_exact_retained_snapshot"], False)
            self.assertNotIn("transport", report)
            self.assertNotIn("payload_observation", report)
            census = report["census_observation"]
            self.assertEqual(census["records"], 165)
            self.assertEqual(len(census["nodes"]), 14)
            self.assertEqual(len(census["output_link_samples"]), 16)
            self.assertEqual(census["serial_identity"], failure["serial_identity"])
            self.assertGreater(census["begin"]["physical_lf"], failure["error"]["physical_lf"])
            self.assertIs(report["census_after_memory_error_record_order"], True)
            self.assertIs(report["census_emission_is_snapshot_capture_time"], False)
            self.assertEqual(report["original_runtime_fields"]["error"]["value"], original["error"])
            self.assertEqual(report["source"]["original_conclusion"], "failure")
            self.assertIs(report["reader_current_inputs_unchanged"], True)
            self.assertLessEqual(len(emitted), 128 * 1024)

    def test_failure_mode_checks_to_eof_beyond_first_decoder_error(self):
        error = b"TB371FC_L3_ICC_MEMORY_HEX_V1 record=error stage=read_all rc=-5\n"
        extra_records = (
            error,
            envelope(snapshot(before() + after())),
            b"TB371FC_L3_ICC_MEMORY_HEX_V1 malformed\n",
            b"TB371FC_L3_ICC_MEMORY_HEX_V1",
        )
        for extra in extra_records:
            serial = error + b"unselected middle\n" + census_fixture() + extra
            # The existing decoder alone exits at the first error. The new EOF
            # observer must reject the later selected record, not accept that exit.
            with self.subTest(extra=identity(extra)):
                with self.assertRaises(DECODER.TransportError) as caught:
                    DECODER.decode_transport(serial)
                self.assertEqual(caught.exception.details["code"], "extractor-reported-error")
                with self.assertRaisesRegex(ValueError, "^extractor-error-single-record$"):
                    REVIEWER.observe_extractor_error(serial, DECODER)
        with authored_census_cohort():
            members = failure_census_members(tail=extra_records[1])
            original = json.loads(members["guest/run.json"])["error"]
            rc, report, _, _, reads = self.main_census(members, transport_mode="extractor-error")
        self.assertEqual(rc, 1)
        self.assertEqual(report["error"]["label"], "extractor-error-single-record")
        self.assertIs(report["diagnostic_completed"], False)
        self.assertNotIn("census_observation", report)
        self.assertEqual(report["original_runtime_fields"]["error"]["value"], original)
        self.assertEqual(len(reads), 14)
        self.assertIs(report["selected_member_payloads_reread"], True)
        for unrelated in (b"unselected tail\n", b"unselected final fragment"):
            value = REVIEWER.observe_extractor_error(error + unrelated, DECODER)
            self.assertEqual(value["serial_identity"]["physical_lines"], 2)
            self.assertIs(value["full_serial_scanned"], True)

    def test_error_grammar_stage_returns_and_typed_producer_result_remain_strict(self):
        marker = b"TB371FC_L3_ICC_MEMORY_HEX_V1 "
        good = marker + b"record=error stage=read_all rc=-5\n"
        cases = (
            (good[:-1], "extractor-error-physical-record"),
            (good[:-1] + b"\r\r\n", "extractor-error-record-ascii"),
            (good.replace(b" rc=", b"\x00rc="), "extractor-error-record-ascii"),
            (good.replace(b" rc=", b"\xc2\xa0rc="), "extractor-error-record-ascii"),
            (b"unrecognized-prefix " + good, "extractor-error-record-prefix"),
            (marker + b"x" * 1024 + b"\n", "extractor-error-physical-record"),
            (good.replace(b"read_all", b"open"), "extractor-error-record-format"),
            (good.replace(b"-5", b"-05"), "extractor-error-record-format"),
            (good.replace(b"-5", b"-0"), "extractor-error-record-format"),
            (good.replace(b"-5", b"-9223372036854775809"), "extractor-error-return-range"),
            (good.replace(b"-5", b"9223372036854775808"), "extractor-error-return-range"),
            (good.replace(b"-5", b"0"), "extractor-error-c-stage-return"),
            (marker + b"record=error stage=mount rc=0\n", "extractor-error-c-stage-return"),
            (marker + b"record=error stage=empty rc=-1\n", "extractor-error-c-stage-return"),
            (b"unselected only\n", "extractor-error-single-record"),
        )
        for serial, label in cases:
            with self.subTest(identity=identity(serial), label=label), \
                    self.assertRaisesRegex(ValueError, "^" + label + "$"):
                REVIEWER.observe_extractor_error(serial, DECODER)
        for value in (-9223372036854775808, 9223372036854775807):
            serial = marker + b"record=error stage=mount rc=" + str(value).encode("ascii") + b"\n"
            observed = REVIEWER.observe_extractor_error(serial, DECODER)
            self.assertEqual(observed["error"]["rc"], value)
        mutations = (
            lambda result: result.update(diagnostic_available=True),
            lambda result: result.update(retained_inputs_verified=0),
            lambda result: result["error"].update(rc=-6),
            lambda result: result["error"].update(physical_lf=3),
            lambda result: result["error"].update(stage="mount"),
            lambda result: result.update(snapshot={"name": "l3-icc-memory-snapshot.bin",
                                                 **identity(b"no retained snapshot exists")}),
        )
        for index, mutate in enumerate(mutations):
            with self.subTest(producer_mutation=index), authored_census_cohort():
                members = failure_census_members()
                edit_json(members, "guest/run.json", lambda record: mutate(record[REVIEWER.FIELDS[3]]))
                rc, report, _, _, reads = self.main_census(members, transport_mode="extractor-error")
            self.assertEqual(rc, 1)
            self.assertEqual(report["error"]["label"], "original-extraction-error-result")
            self.assertNotIn("census_observation", report)
            self.assertEqual(len(reads), 14)
            self.assertIs(report["selected_member_payloads_reread"], True)

    def test_failure_census_order_and_original_serial_are_separate_from_snapshot_success(self):
        cases = (
            (census_fixture(), True, "census-must-follow-memory-transport"),
            (census_fixture()[:-1], False, "census-physical-record"),
            (b"", False, "census-missing-envelope-or-end"),
        )
        for census, first, label in cases:
            with self.subTest(label=label), authored_census_cohort():
                members = failure_census_members(census_bytes=census, census_first=first)
                rc, report, _, _, reads = self.main_census(members, transport_mode="extractor-error")
            self.assertEqual(rc, 1)
            self.assertEqual(report["error"]["label"], label)
            self.assertIs(report["transport_failure"]["diagnostic_available"], False)
            self.assertIs(report["producer_transport_failure_matches_independent_decode"], True)
            self.assertEqual(len(reads), 14)
        with authored_census_cohort():
            members = failure_census_members()
            rc, report, _, _ = EightMemberContracts.main_review(self, members)
        self.assertEqual(rc, 1)
        self.assertEqual(report["error"]["label"], "reader-member-contract")
        self.assertNotIn("transport_failure", report)
        self.assertNotIn("census_input_binding", report)
        with authored_census_cohort():
            members = failure_census_members()
            edit_json(members, "guest/run.json",
                      lambda record: record["observation_snapshot_identities"].pop("serial"))
            rc, report, _, _, reads = self.main_census(members, transport_mode="extractor-error")
        self.assertEqual(rc, 1)
        self.assertEqual(report["error"]["label"], "original-post-exit-serial-required")
        self.assertNotIn("census_observation", report)
        self.assertEqual(len(reads), 7)
        # Selection is explicit; a seven-member pin cannot be called snapshot
        # success, and the archive count cannot prove anything about missing data.
        with authored_census_cohort():
            members = failure_census_members(); raw = owned_archive(members)
            with owned_census_pins(members, raw, transport_mode="snapshot"), \
                    self.assertRaisesRegex(ValueError, "^census-selected-member-inventory$"):
                REVIEWER.census_cohort_binding()
            with owned_census_pins(members, raw, transport_mode="extractor-error"):
                selected = copy.deepcopy(REVIEWER.CENSUS_COHORT_PIN)
                selected["archive_regular_files"] += 1
                with self.assertRaisesRegex(ValueError, "^fixed-archive-regular-file-count$"):
                    REVIEWER.open_archive(raw, cohort=selected)
        self.assertEqual(REVIEWER.SOURCE_RUN, 48984465641)
        self.assertEqual(REVIEWER.CENSUS_COHORT_PIN["run"], 48997179278)
        self.assertEqual(len(REVIEWER.MEMBER_PINS), 8)
        self.assertEqual(len(REVIEWER.CENSUS_COHORT_PIN["members"]), 7)

    def test_failure_mode_final_sources_members_and_report_budget_are_real_gates(self):
        for role, kind in (("census_decoder_source", "bytes"), ("decoder_source", "inode"),
                           ("archive", "inode")):
            def mutate(paths):
                path = paths[role]
                if kind == "bytes":
                    path.write_bytes(path.read_bytes() + b"\n")
                else:
                    replacement = path.with_name(path.name + ".replacement")
                    replacement.write_bytes(path.read_bytes())
                    self.assertNotEqual(path.stat().st_ino, replacement.stat().st_ino)
                    os.replace(replacement, path)
            with self.subTest(role=role, kind=kind), authored_census_cohort():
                members = failure_census_members()
                original = json.loads(members["guest/run.json"])["error"]
                rc, report, _, _, reads = self.main_census(
                    members, transport_mode="extractor-error", after_review=mutate)
            self.assertEqual(rc, 1)
            self.assertIs(report["census_observation"]["protocol_complete"], True)
            self.assertIs(report["memory_diagnostic_available"], False)
            self.assertIs(report["diagnostic_completed"], False)
            self.assertEqual(report["retention_error_roles"], [role])
            self.assertEqual(report["original_runtime_fields"]["error"]["value"], original)
            self.assertEqual(len(reads), 14)
        with authored_census_cohort():
            members = failure_census_members(census_bytes=census_fixture()[:-1])
            rc, report, _, _, reads = self.main_census(
                members, transport_mode="extractor-error", changed_second_read="guest/serial.log")
        self.assertEqual(rc, 1)
        self.assertEqual(report["error"]["label"], "census-physical-record")
        self.assertEqual(report["selected_member_retention_error"]["label"], "selected-member-changed")
        self.assertEqual(reads.count("guest/serial.log"), 2)
        with authored_census_cohort():
            members = failure_census_members(census_bytes=census_fixture(128))
            rc, full, emitted, _, reads = self.main_census(members, transport_mode="extractor-error")
            self.assertEqual(rc, 0)
            self.assertEqual(len(reads), 14)
            self.assertEqual(len(full["census_observation"]["output_link_samples"]), 16)
            self.assertLessEqual(len(emitted), 128 * 1024)
            with patch.object(REVIEWER, "REPORT_LIMIT", len(emitted) - 1024):
                rc, reduced, _, _, reads = self.main_census(members, transport_mode="extractor-error")
        self.assertEqual(rc, 1)
        self.assertIs(reduced["diagnostic_completed"], False)
        self.assertEqual(reduced["error"]["label"], "finite-report-budget")
        self.assertEqual(reduced["original_runtime_fields"], full["original_runtime_fields"])
        self.assertEqual(len(reads), 14)
        self.assertNotIn("census_observation", reduced)


def native_videocc_members(payload=None, *, census_bytes=None):
    """Owned phase documents for #202's declared source contract, never a guest."""
    selected = REVIEWER.NATIVE_VIDEOCC_COHORT_PIN
    linux, qemu = selected["runtime_linux"], REVIEWER.NATIVE_VIDEOCC_QEMU
    declarations = {
        "SOURCE_RUN": selected["run"], "SOURCE_HEAD": selected["head"],
        "SOURCE_TREE": selected["tree"], "SOURCE_BRANCH": selected["branch"],
        "ARTIFACT_ID": selected["artifact_id"], "ARTIFACT_NAME": selected["artifact_name"],
        "LINUX_COMMIT": linux["commit"], "LINUX_TREE": linux["tree"],
        "C_PIN": copy.deepcopy(linux["c_source"]), "CONSUMER_PIN": copy.deepcopy(linux["consumer_source"]),
        "QEMU_COMMIT": qemu["commit"], "QEMU_TREE": qemu["tree"], "QEMU_PIN": copy.deepcopy(qemu["elf"]),
        "CONTRACT": copy.deepcopy(REVIEWER.NATIVE_VIDEOCC_CONTRACT),
    }
    # Only construction uses these aliases. The real reader runs after every
    # historical default constant has been restored, so selecting the wrong
    # cohort cannot accidentally use a fixture's rewritten default contract.
    with ExitStack() as state:
        for name, value in declarations.items():
            state.enter_context(patch.object(REVIEWER, name, value))
        members = census_members(payload, census_bytes=census_bytes)
    sources = copy.deepcopy(REVIEWER.NATIVE_VIDEOCC_SOURCE_IDS)
    cfg = {
        "schema": "tb371fc-native-videocc-v1",
        "software_globals": [
            "qcom-sm8250-videocc.enabled-reference=on",
            "qcom-sm8250-videocc.mainline-lucid=on",
            "qcom-video-gdsc.enabled-reference=on"],
        "removed_blacklist_entry": "video_cc_sm8250_driver_init",
        "source_commit": "39d9bd999c5f126e6cd4b30dad0ec7a556c32c69",
        "source_tree": "c3938c3b73080e52f644af818f2959f4a8b1da5a",
        "source_identities": sources,
        "source_identity_scope": (
            "fixed reference source declarations; runtime must read and retain these six sources; "
            "the executable and selected checkout still require their explicit artifact contract"),
        "controller_node": "/soc@0/clock-controller@abf0000",
        "required_configuration": {"CONFIG_SM_VIDEOCC_8250": "y"},
        "builtin_path": "drivers/clk/qcom/videocc-sm8250.ko",
        "full_dt_required": True, "outer_qemu_timeout_seconds": 600,
        "native_probe_completed": False, "native_binding_qualified": False,
        "driver_symlink_proves_probe_completion": False, "icc_sync_qualified": False,
        "pll_rate_verified": False, "venus_module_loaded": False, "venus_firmware_executed": False,
        "pas_authentication_observed": False, "hfi_completion_observed": False,
        "video_decode_observed": False, "physical_hardware_tested": False,
    }
    manifest = json.loads(members["inputs/icc-bundle/bundle.json"])
    kernel = {
        "required": {"CONFIG_SM_VIDEOCC_8250": "y"},
        "builtin_path": "drivers/clk/qcom/videocc-sm8250.ko",
        "config": {key: manifest["public_files"]["config"][key] for key in ("bytes", "sha256")},
        "modules_builtin": {key: manifest["public_files"]["modules.builtin"][key]
                            for key in ("bytes", "sha256")},
        "native_probe_completed": False, "native_binding_qualified": False,
    }
    gcc, rpmh = "/soc@0/clock-controller@100000", "/soc@0/rsc@18200000"
    dt = {
        "node": "/soc@0/clock-controller@abf0000", "compatible": "qcom,sm8250-videocc",
        "reg": [0, 0xabf0000, 0, 0x10000],
        "clock_names": ["iface", "bi_tcxo", "bi_tcxo_ao"],
        "clock_parents": [gcc, rpmh + "/clock-controller", rpmh + "/clock-controller"],
        "clock_ids": [196, 0, 1], "power_domain": {"node": rpmh + "/power-controller", "id": 6},
        "required_opp": rpmh + "/power-controller/opp-table/opp3",
        "clock_cells": [101, 196, 102, 0, 102, 1],
        "power_domain_cells": [103, 6], "required_opp_phandle": 104,
        "native_probe_completed": False, "native_binding_qualified": False,
        "full_dt_qualified": False, "icc_sync_qualified": False,
    }
    # This finite selection fixture is a declaration. It is not passed to QEMU
    # or to the guard and does not stand in for a complete boot command.
    argv = ["/owned/qemu", "-machine", "tb371fc", "-append",
            "console=ttyMSM0,115200 initcall_blacklist=gpu_cc_sm8250_driver_init,"
            "qpnp_tm_driver_init,sdhci_msm_driver_init,genpd_power_off_unused,"
            "alsa_sound_last_init,clk_disable_unused"]
    for value in cfg["software_globals"]:
        argv.extend(("-global", value))
    for name in ("prepare.json", "inputs/build.json", "guest/launch.json", "guest/run.json"):
        def update(record):
            record["native_videocc_configuration"] = copy.deepcopy(cfg)
            record["native_videocc_kernel"] = copy.deepcopy(kernel)
            if name != "prepare.json":
                record["native_videocc_dt"] = copy.deepcopy(dt)
            if name != "inputs/build.json":
                record["native_videocc_sources"] = copy.deepcopy(sources)
            if name in ("prepare.json", "guest/run.json"):
                record["native_videocc_retention"] = {"verified": True, "source_count": 6}
            if name == "prepare.json":
                record["sources"]["qemu"]["files"].update(copy.deepcopy(sources))
            if name in ("guest/launch.json", "guest/run.json"):
                record["qemu_board_source"] = copy.deepcopy(sources["hw/arm/lenovo-tb371fc.c"])
                record["guard_validated_argv"] = copy.deepcopy(argv)
                record["argv"] = ["/proc/self/fd/3", *argv[1:]]
        edit_json(members, name, update)
    refresh_build_capture(members)
    return members


def native_videocc_api_fixture(zip_pin):
    run, artifact, repository = api_fixture(zip_pin)
    pin = REVIEWER.NATIVE_VIDEOCC_COHORT_PIN
    run.update(id=pin["run"], head_sha=pin["head"], head_branch=pin["branch"],
               head_commit={"id": pin["head"], "tree_id": pin["tree"]})
    artifact.update(id=pin["artifact_id"], name=pin["artifact_name"])
    artifact["workflow_run"].update(id=pin["run"], head_sha=pin["head"], head_branch=pin["branch"])
    return run, artifact, repository


def owned_native_videocc_pins(members, archive):
    stack = ExitStack()
    pin = copy.deepcopy(REVIEWER.NATIVE_VIDEOCC_COHORT_PIN)
    pin["zip"] = identity(archive)
    pin["members"] = {name: identity(raw) for name, raw in members.items()}
    with zipfile.ZipFile(io.BytesIO(archive)) as owned:
        pin["archive_regular_files"] = sum(not item.is_dir() for item in owned.infolist())
    stack.enter_context(patch.object(REVIEWER, "NATIVE_VIDEOCC_COHORT_PIN", pin))
    return stack


class NativeVideoccCensusContracts(unittest.TestCase):
    def setUp(self):
        EightMemberContracts.setUp(self)

    def assert_main_scope(self, report):
        EightMemberContracts.assert_main_scope(self, report)

    def main_native(self, members, *, after_review=None, changed_second_read=None, ready=True):
        directory = Path(tempfile.mkdtemp(dir=self.root))
        linux = directory / "fixed-decoders"
        decoder, census = linux / DECODER_RELATIVE, linux / CENSUS_RELATIVE
        decoder.parent.mkdir(parents=True)
        decoder.write_bytes(DECODER_BYTES); census.write_bytes(CENSUS_BYTES)
        reader = directory / "reader.py"
        reader.write_bytes(Path(REVIEWER.__file__).read_bytes())
        raw = owned_archive(members)
        archive_path = directory / "owned.zip"; archive_path.write_bytes(raw)
        run, artifact, repository = native_videocc_api_fixture(identity(raw))
        paths = {"archive": archive_path, "decoder_source": decoder,
                 "census_decoder_source": census, "reader_source": reader}
        for role, value in (("run_api", run), ("artifact_api", artifact), ("repository_api", repository)):
            path = directory / (role + ".json"); path.write_bytes(json_bytes(value)); paths[role] = path
        output = directory / "out"
        argv = ["l3_memory_artifact_review.py", "--native-videocc-census",
                "--archive", str(archive_path), "--artifact-metadata", str(paths["artifact_api"]),
                "--run-metadata", str(paths["run_api"]), "--repository-metadata", str(paths["repository_api"]),
                "--linux-repo", str(linux), "--output", str(output)]
        environment = {"GITHUB_REPOSITORY": REVIEWER.REPOSITORY, "GITHUB_EVENT_NAME": "push",
                       "GITHUB_RUN_ATTEMPT": "1", "GITHUB_REF": REVIEWER.NATIVE_VIDEOCC_READER_BRANCH,
                       "GITHUB_SHA": "a" * 40, "GITHUB_RUN_ID": "987654321"}
        original_review, original_member = REVIEWER.review_members, REVIEWER.member
        invoked, reads, counts = [], [], {}
        def observed_member(archive, name, cap):
            self.assertIn(name, members)
            value = original_member(archive, name, cap)
            reads.append(name); counts[name] = counts.get(name, 0) + 1
            if name == changed_second_read and counts[name] == 2:
                return bytes([value[0] ^ 1]) + value[1:]
            return value
        def observed_review(*args, **kwargs):
            invoked.append(True)
            try:
                return original_review(*args, **kwargs)
            finally:
                if after_review is not None:
                    after_review(paths)
        stream = io.StringIO()
        with owned_native_videocc_pins(members, raw), patch.object(REVIEWER, "__file__", str(reader)), \
                patch.dict(os.environ, environment, clear=True), patch("sys.argv", argv), \
                patch.object(REVIEWER, "member", side_effect=observed_member), \
                patch.object(REVIEWER, "review_members", side_effect=observed_review), \
                ExitStack() as state, redirect_stdout(stream):
            if not ready:
                state.enter_context(patch.object(REVIEWER, "NATIVE_VIDEOCC_COHORT_PIN", None))
                state.enter_context(patch.object(REVIEWER, "file_snapshot",
                                                side_effect=AssertionError("unpinned native cohort opened input")))
            rc = REVIEWER.main()
        emitted = (output / "review.json").read_bytes()
        self.assertEqual(stream.getvalue().encode("ascii"), emitted)
        self.assertLessEqual(len(emitted), 128 * 1024)
        report = json.loads(emitted); self.assert_main_scope(report)
        self.assertEqual(invoked, [True] if ready else [])
        return rc, report, emitted, paths, reads

    def assert_native_rejected(self, members, label):
        rc, report, _, _, _ = self.main_native(members)
        self.assertEqual(rc, 1)
        self.assertIs(report["diagnostic_completed"], False)
        self.assertEqual(report["error"]["label"], label)
        return report

    def test_native_videocc_maximum_real_decoders_and_main_keep_complete_bounded_observations(self):
        payload = b"".join(before(call) + after(call) for call in range(1, 129)) + budget()
        members = native_videocc_members(payload, census_bytes=census_fixture(128))
        original = json.loads(members["guest/run.json"])["error"]
        rc, report, emitted, _, reads = self.main_native(members)
        self.assertEqual(rc, 0)
        self.assertIs(report["diagnostic_completed"], True)
        self.assertEqual(report["source"]["original_conclusion"], "failure")
        self.assertEqual(report["source"]["head"], "190bd3dd4fae8099f4404c1034b653da5da1fc3a")
        self.assertEqual(report["payload_observation"]["paired_count"], 128)
        self.assertEqual(len(report["payload_observation"]["pair_samples"]), 16)
        self.assertEqual(report["payload_observation"]["omitted_pair_count"], 112)
        self.assertIs(report["payload_observation"]["event_budget_notice_observed"], True)
        self.assertEqual(report["transport"]["snapshot"]["committed_records"], 257)
        census = report["census_observation"]
        self.assertEqual((census["records"], len(census["nodes"]), len(census["output_link_samples"])),
                         (165, 14, 16))
        self.assertEqual(census["sample_verification"]["omitted_nonactive_count"], 112)
        self.assertIs(census["sample_verification"]["hidden_link_fields_independently_verified"], False)
        self.assertEqual(census["serial_identity"], report["transport"]["serial_identity"])
        self.assertGreater(census["begin"]["physical_lf"], report["transport"]["end"]["physical_lf"])
        self.assertIs(report["census_report_projected"], False)
        self.assertEqual(report["original_runtime_fields"]["error"]["value"], original)
        declared = report["native_videocc_declarations"]
        self.assertEqual(declared["producer_retention"], {"verified": True, "source_count": 6})
        self.assertEqual(declared["dt_declaration"]["clock_cells"], [101, 196, 102, 0, 102, 1])
        for key in ("source_files_reread", "source_inode_retention_reobserved",
                    "config_or_builtin_bytes_read", "dt_bytes_decoded",
                    "native_probe_completed", "icc_sync_qualified", "venus_firmware_executed"):
            self.assertIs(declared[key], False)
        self.assertEqual(report["record_bindings"]["qemu_contract_declared_identity"],
                         {"bytes": 505, "sha256": "be375cb3352d7754febe55cd0e29dbc8ac07dde12f05720eb960ed0a26d0fd93"})
        self.assertEqual(report["census_input_binding"]["runtime_linux_commit"],
                         "46aabe64cbd578a1aa8a732433649073ad255bce")
        self.assertEqual(report["census_input_binding"]["runtime_qemu_source_commit"],
                         "39d9bd999c5f126e6cd4b30dad0ec7a556c32c69")
        self.assertEqual(report["selected_payload_member_count"], 8)
        self.assertEqual(len(reads), 16)
        self.assertTrue(all(reads.count(name) == 2 for name in members))
        self.assertIs(report["unselected_archive_payloads_read"], False)
        self.assertLessEqual(len(emitted), 128 * 1024)

    def test_native_cohort_selector_metadata_and_old_qemu_identity_cannot_be_substituted(self):
        members = native_videocc_members()
        rc, report, _, _, reads = self.main_native(members, ready=False)
        self.assertEqual((rc, reads), (1, []))
        self.assertEqual(report["error"]["label"], "native-videocc-cohort-not-pinned")
        self.assertEqual(report["retained_inputs"], {})
        flags = ["--" + name for name in ("archive", "artifact-metadata", "run-metadata",
                                          "repository-metadata", "linux-repo", "output")]
        argv = ["reader", "--census", "--native-videocc-census"]
        for flag in flags:
            argv.extend((flag, "/not-opened"))
        with patch("sys.argv", argv), patch("sys.stderr", io.StringIO()), \
                patch.object(REVIEWER, "file_snapshot", side_effect=AssertionError("selector opened input")), \
                self.assertRaises(SystemExit) as caught:
            REVIEWER.main()
        self.assertEqual(caught.exception.code, 2)
        for value in (1, None, "true"):
            with self.subTest(selector=value), self.assertRaisesRegex(
                    ValueError, "^native-videocc-census-selector$"):
                REVIEWER.review_members(None, DECODER, {}, census_decoder=CENSUS_DECODER,
                                        native_videocc_census=value)
        with self.assertRaisesRegex(ValueError, "^native-videocc-census-requires-decoder$"):
            REVIEWER.review_members(None, DECODER, {}, native_videocc_census=True)
        wrong = copy.deepcopy(REVIEWER.NATIVE_VIDEOCC_COHORT_PIN)
        wrong["transport_mode"] = "extractor-error"
        del wrong["members"]["guest/l3-icc-memory-snapshot.bin"]
        with patch.object(REVIEWER, "NATIVE_VIDEOCC_COHORT_PIN", wrong), \
                self.assertRaisesRegex(ValueError, "^native-videocc-cohort-selection$"):
            REVIEWER.native_videocc_census_binding()
        pin = REVIEWER.NATIVE_VIDEOCC_COHORT_PIN
        run, artifact, repository = native_videocc_api_fixture(pin["zip"])
        for field, value in (("head_sha", REVIEWER.SOURCE_HEAD),
                             ("id", REVIEWER.CENSUS_COHORT_PIN["run"])):
            changed = copy.deepcopy(run); changed[field] = value
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "^source-run-api$"):
                REVIEWER.api_binding(changed, artifact, repository, cohort=pin)
        members = native_videocc_members()
        edit_json(members, "prepare.json",
                  lambda record: record.update(qemu_source_commit=REVIEWER.QEMU_COMMIT,
                                               qemu_source_tree=REVIEWER.QEMU_TREE,
                                               qemu=copy.deepcopy(REVIEWER.QEMU_PIN)))
        self.assert_native_rejected(members, "original-prepare-binding")
        # No fixture has rebound the historical defaults during reader execution.
        self.assertEqual(REVIEWER.SOURCE_RUN, 48984465641)
        self.assertEqual(REVIEWER.CENSUS_COHORT_PIN["run"], 48997179278)
        self.assertEqual(REVIEWER.QEMU_COMMIT, "4409e9e210450043bd01065cbf1c2e7ce7e553c3")

    def test_native_phase_kernel_dt_and_typed_claims_reject_at_their_actual_checksites(self):
        cases = ("prepare-dt", "build-sources", "launch-retention", "kernel",
                 "typed-phandle", "mmcx-parent", "typed-scope")
        for case in cases:
            members = native_videocc_members()
            docs = {name: json.loads(members[name]) for name in
                    ("prepare.json", "inputs/build.json", "guest/launch.json", "guest/run.json")}
            prepared, built, launch, ran = docs.values()
            if case == "prepare-dt":
                prepared["native_videocc_dt"] = copy.deepcopy(built["native_videocc_dt"])
                label = "native-videocc-phase-order"
            elif case == "build-sources":
                built["native_videocc_sources"] = {}
                label = "native-videocc-phase-order"
            elif case == "launch-retention":
                launch["native_videocc_retention"] = copy.deepcopy(ran["native_videocc_retention"])
                label = "native-videocc-phase-order"
            elif case == "kernel":
                built["native_videocc_kernel"]["config"]["sha256"] = "0" * 64
                label = "native-videocc-four-phase-kernel"
            elif case == "typed-phandle":
                for doc in (built, launch, ran):
                    doc["native_videocc_dt"]["clock_cells"][0] = True
                label = "native-videocc-dt-parent-cells"
            elif case == "mmcx-parent":
                for doc in (built, launch, ran):
                    doc["native_videocc_dt"]["power_domain"]["id"] = 7
                label = "native-videocc-three-phase-dt"
            else:
                for doc in docs.values():
                    doc["native_videocc_configuration"]["native_probe_completed"] = 0
                label = "native-videocc-four-phase-configuration"
            for name, value in docs.items():
                members[name] = json_bytes(value)
            refresh_build_capture(members)
            with self.subTest(case=case):
                self.assert_native_rejected(members, label)

    def test_native_command_source_and_retention_declarations_cannot_be_made_generic(self):
        for case in ("duplicate-global", "off-global", "video-blacklisted", "gpu-unblacklisted",
                     "prepared-source", "source-claim", "typed-retention"):
            members = native_videocc_members()
            if case in ("duplicate-global", "off-global", "video-blacklisted", "gpu-unblacklisted"):
                for name in ("guest/launch.json", "guest/run.json"):
                    def change(record):
                        for key in ("guard_validated_argv", "argv"):
                            argv = record[key]
                            if case == "duplicate-global":
                                argv.extend(("-global", "qcom-sm8250-videocc.mainline-lucid=on"))
                            elif case == "off-global":
                                at = argv.index("qcom-sm8250-videocc.mainline-lucid=on")
                                argv[at] = "qcom-sm8250-videocc.mainline-lucid=off"
                            else:
                                at = argv.index("-append") + 1
                                if case == "video-blacklisted":
                                    argv[at] = argv[at].replace("initcall_blacklist=",
                                        "initcall_blacklist=video_cc_sm8250_driver_init,", 1)
                                else:
                                    argv[at] = argv[at].replace("gpu_cc_sm8250_driver_init,", "", 1)
                    edit_json(members, name, change)
                label = ("native-videocc-three-globals" if case in ("duplicate-global", "off-global")
                         else "native-videocc-single-blacklist-removal")
            elif case == "prepared-source":
                edit_json(members, "prepare.json", lambda record:
                          record["sources"]["qemu"]["files"]["hw/misc/qcom-sm8250-videocc.c"].update(sha256="0"*64))
                label = "native-videocc-prepared-source-identities"
            elif case == "source-claim":
                for name in ("prepare.json", "guest/launch.json", "guest/run.json"):
                    edit_json(members, name, lambda record:
                              record["native_videocc_sources"]["hw/misc/qcom-sm8250-videocc.c"].update(sha256="0"*64))
                label = "native-videocc-six-source-declarations"
            else:
                edit_json(members, "guest/run.json", lambda record:
                          record["native_videocc_retention"].update(verified=1))
                label = "native-videocc-retention-declarations"
            with self.subTest(case=case):
                self.assert_native_rejected(members, label)

    def test_native_eof_member_source_retention_and_report_budget_stay_real(self):
        for role, kind in (("decoder_source", "inode"), ("census_decoder_source", "bytes"),
                           ("archive", "inode")):
            members = native_videocc_members()
            original = json.loads(members["guest/run.json"])["error"]
            def mutate(paths):
                path = paths[role]
                if kind == "bytes":
                    path.write_bytes(path.read_bytes() + b"\n")
                else:
                    replacement = path.with_name(path.name + ".replacement")
                    replacement.write_bytes(path.read_bytes())
                    self.assertNotEqual(path.stat().st_ino, replacement.stat().st_ino)
                    os.replace(replacement, path)
            with self.subTest(role=role):
                rc, report, _, _, reads = self.main_native(members, after_review=mutate)
            self.assertEqual(rc, 1)
            self.assertIs(report["census_observation"]["protocol_complete"], True)
            self.assertIs(report["serial_decodes_to_exact_retained_snapshot"], True)
            self.assertEqual(report["retention_error_roles"], [role])
            self.assertEqual(report["original_runtime_fields"]["error"]["value"], original)
            self.assertEqual(len(reads), 16)
        members = native_videocc_members()
        rc, report, _, _, reads = self.main_native(members, changed_second_read="guest/l3-icc-memory-snapshot.bin")
        self.assertEqual(rc, 1)
        self.assertEqual(report["error"]["label"], "selected-member-changed")
        self.assertEqual(reads.count("guest/l3-icc-memory-snapshot.bin"), 2)
        self.assertIs(report["census_observation"]["protocol_complete"], True)
        members = native_videocc_members(census_bytes=census_fixture()[:-1])
        rc, report, _, _, reads = self.main_native(members, changed_second_read="guest/serial.log")
        self.assertEqual(rc, 1)
        self.assertEqual(report["error"]["label"], "census-physical-record")
        self.assertEqual(report["selected_member_retention_error"]["label"], "selected-member-changed")
        self.assertEqual(reads.count("guest/serial.log"), 2)
        members = native_videocc_members(census_bytes=census_fixture(128))
        rc, full, emitted, _, _ = self.main_native(members)
        self.assertEqual(rc, 0)
        self.assertEqual(len(full["census_observation"]["output_link_samples"]), 16)
        with patch.object(REVIEWER, "REPORT_LIMIT", len(emitted) - 1024):
            rc, reduced, _, _, reads = self.main_native(members)
        self.assertEqual(rc, 1)
        self.assertEqual(reduced["error"]["label"], "finite-report-budget")
        self.assertIs(reduced["diagnostic_completed"], False)
        self.assertEqual(reduced["original_runtime_fields"], full["original_runtime_fields"])
        self.assertEqual(len(reads), 16)
        self.assertNotIn("census_observation", reduced)


# The fourth mode uses a second source checkout. Historical fixtures above keep
# their original V1 decoder and every prior test method unchanged.
V2_DECODER_ID = {"bytes": 10873,
                 "sha256": "9c24cec59aae8e0c9e02550ef59ae50f937f3602e390c924e3e217b01f83a702"}
V2_DECODER = V2_DECODER_BYTES = V2_DECODER_FILE = V2_CENSUS_FILE = None
V2_PHASES = ("prepare.json", "inputs/build.json", "guest/launch.json", "guest/run.json")
V2_FALSE = ("probe_result_available", "native_probe_qualified", "firmware_loading_qualified",
            "pas9_qualified", "hfi_initialization_qualified", "physical_or_guest_qualification")


def v2_snapshot(payload, *, synced=False, capture_failed=False):
    if type(synced) is not bool or type(capture_failed) is not bool:
        raise ValueError("owned V2 flags must be bool")
    return (b"TB371FC_L3_ICC_MEMORY_SNAPSHOT_V2 " +
            (f"records={payload.count(bytes([10]))} bytes={len(payload)} "
             f"capture_failed={int(capture_failed)} synced_at_open={int(synced)}\n").encode("ascii") + payload)


def canonical_sha(value):
    return identity(json.dumps(value, sort_keys=True, separators=(",", ":"),
                               allow_nan=False).encode("ascii"))["sha256"]


def sealed(value):
    return {**value, "sha256": canonical_sha(value)}


def refresh_v2_build_capture(members):
    refresh_build_capture(members)
    pin = identity(members["inputs/build.json"])
    for name in ("guest/launch.json", "guest/run.json"):
        def update(value):
            item = value["native_venus_input_capture"]["/owned/runtime/inputs/build.json"]
            item["identity"] = pin
            item["stat"]["st_size"] = pin["bytes"]
        edit_json(members, name, update)


def venus_v2_members(payload=None, *, synced=False, capture_failed=False, census_bytes=None):
    """Own eight leaves and sealed declarations; never execute a consumer graph.

    The generated plans are format fixtures, not a qualified module selection.
    Only their declared canonical trust anchors and ZIP/member pins are rebound;
    the actual record binders, both reviewed decoders and every final gate run.
    """
    payload = before() + after() if payload is None else payload
    with patch.object(REVIEWER, "NATIVE_VIDEOCC_COHORT_PIN",
                      copy.deepcopy(REVIEWER.NATIVE_VENUS_V2_COHORT_PIN)):
        members = native_videocc_members(payload, census_bytes=census_bytes)
    manifest = json.loads(members["inputs/icc-bundle/bundle.json"])
    names = list(REVIEWER.VENUS_V2_MODULES)
    public = manifest["public_files"]
    public["Image"] = {**REVIEWER.VENUS_V2_IMAGE_PIN, "mode": "0644"}
    for name in names[28:]:
        public["modules/" + name] = {**identity(("unopened: " + name).encode("ascii")), "mode": "0644"}
    profile = "usb-qce-hash-bwmon-msm-venus-core-v1"
    paths = [REVIEWER.VENUS_V2_ROOT if name == "venus-core.ko" else "kernel/owned/" + name for name in names]
    load_names = names[:28] + ["videobuf2-common.ko", "videobuf2-v4l2.ko", "v4l2-mem2mem.ko", "venus-core.ko"]
    load_paths = [paths[names.index(name)] for name in load_names]
    module_rows = [{"name": name[:-3].replace("-", "_"), "filename": name,
                    "identity": {key: public["modules/" + name][key] for key in ("bytes", "sha256")},
                    "installed_path": path}
                   for name, path in zip(names, paths)]
    selection = {
        "schema": "tb371fc-venus-core-module-selection-v1", "module_profile": profile,
        "resolved_module_count": 32, "requested_root": REVIEWER.VENUS_V2_ROOT,
        "resolved_modules": names, "selected_paths": paths, "load_order": load_paths,
        "modinfo_graph": {path: [] for path in paths},
        "depmod_graph": {path: [] for path in paths},
        "root_modinfo_reachable": load_paths[-4:], "root_depmod_reachable": load_paths[-4:],
        "direct_edges_required_equal": False, "discovery_inputs_retained": True,
    }
    manifest.update(module_profile=profile, modules=module_rows,
                    source_only_inventory_sha256=REVIEWER.VENUS_V2_SOURCE_INVENTORY,
                    producer={"commit": REVIEWER.VENUS_V2_PRODUCER_COMMIT,
                              "tree": REVIEWER.VENUS_V2_PRODUCER_TREE, "tracked_status": "",
                              "files": copy.deepcopy(REVIEWER.VENUS_V2_PRODUCER_SOURCE_PINS)})
    for name in ("qce_hash_inputs", "bwmon_inputs", "msm_inputs", "venus_core_inputs"):
        manifest[name] = {"module_profile": profile, "requested_module_count": 32,
                          "requested_modules": names}
    manifest["venus_core_inputs"]["selection"] = selection
    members["inputs/icc-bundle/bundle.json"] = json_bytes(manifest)
    manifest_id = identity(members["inputs/icc-bundle/bundle.json"])
    selection_sha = canonical_sha(selection)
    declared = sealed({
        "schema": "tb371fc-venus-core-declared-module-plan-v1", "module_profile": profile,
        "manifest_sha256": manifest_id["sha256"], "requested_root": REVIEWER.VENUS_V2_ROOT,
        "base_modules": names[:28], "selected_module_count": 32,
        "modules": [{key: row[key] for key in ("name", "filename", "identity")} for row in module_rows],
        "load_order": load_names, "consumer_modinfo_or_depmod_executed": False,
        "modules_loaded": False, "native_probe_qualified": False, "physical_or_guest_qualification": False,
    })
    previous = [{**row, "slot": index, "depends": [], "dependency_mask": 0}
                for index, row in enumerate(module_rows[:19])]
    roots = [{**previous[-1], "previous_index": 18},
             *[{**row, "previous_index": -1, "slot": 19 + index,
                "depends": [], "dependency_mask": 0} for index, row in enumerate([module_rows[names.index(name)] for name in load_names[-4:]])]]
    segments = {"usb": previous[:8], "qbw": previous[8:10], "mdss": previous[10:]}
    root = sealed({
        "schema": "tb371fc-native-venus-root-plan-v1", "module_profile": profile,
        "manifest_sha256": manifest_id["sha256"], "selected_module_count": 32,
        "selection_sha256": selection_sha, "requested_root": REVIEWER.VENUS_V2_ROOT,
        "base_segments": segments, "previous_modules": previous, "root_modules": roots,
        "root_module_count": 5, "new_module_count": 4, "required_mask": 7995392,
        "runtime_wired": False, "modules_loaded": False, **{key: False for key in V2_FALSE},
    })
    common = {"module_profile": profile, "manifest_sha256": manifest_id["sha256"],
              "selected_module_count": 32, "selection_sha256": selection_sha,
              "native_venus_plan_sha256": root["sha256"]}
    msm = sealed({"schema": "tb371fc-native-venus-msm-root-view-v1", **common,
                  "requested_root": "kernel/drivers/gpu/drm/msm/msm.ko", "modules": []})
    views, previous_views = {}, {}
    for segment in ("usb", "qbw", "mdss"):
        view = {"schema": "tb371fc-native-venus-base-segment-v1", **common,
                "segment": segment, "preceding_plan_sha256": dict(previous_views),
                "modules": copy.deepcopy(segments[segment])}
        if segment == "mdss":
            view["msm_root_plan_sha256"] = msm["sha256"]
        views[segment] = sealed(view)
        previous_views[segment] = views[segment]["sha256"]
    headers = {name: identity(("unopened owned header: " + name).encode("ascii")) for name in (
        "usb-module-plan.h", "native-qce-bwmon-plan.h", "native-mdss-plan.h", "native-venus-plan.h")}
    probe = identity(b"owned unopened ELF-shaped probe declaration".ljust(64, b"\0"))
    binding = {
        "schema": "tb371fc-native-venus-compile-headers-v1", **common,
        "probe_identity": probe, "base_plans": views, "msm_root_plan": msm,
        "header_identities": headers, "consumer_payload_bytes_read": False,
        "probe_bytes_read": False, "compiler_executed": False, "modules_loaded": False,
        "runtime_wired": False, **{key: False for key in V2_FALSE if key != "probe_result_available"},
    }
    configuration = {
        "schema": "tb371fc-native-venus-runtime-v1", "module_profile": profile,
        "compile_definition": "CONSUMER_NATIVE_VENUS=1", "qce_smmu_sid": 0x592,
        "module_count_source": "the complete retained Venus manifest selection",
        "observation_source": "the original normal post-exit serial snapshot only",
        "outer_qemu_timeout_seconds": 600, "additional_launch_fds": 0,
        "external_firmware_input_added": False, **{key: False for key in V2_FALSE},
    }
    for name in V2_PHASES:
        value = json.loads(members[name])
        bundle = value["icc_kernel_bundle"]
        bundle.pop("msm_module_plan")
        bundle.update(manifest=manifest_id, module_profile=profile, new_signed_module_count=32,
                      producer_commit=REVIEWER.VENUS_V2_PRODUCER_COMMIT,
                      producer_tree=REVIEWER.VENUS_V2_PRODUCER_TREE,
                      venus_core_declared_module_plan=copy.deepcopy(declared))
        bundle["l3_icc_memory_snapshot_inputs"].update(
            module_profile=profile,
            producer_source_declarations=copy.deepcopy(REVIEWER.VENUS_V2_PRODUCER_SOURCE_PINS),
            producer_source_only_inventory_sha256=REVIEWER.VENUS_V2_SOURCE_INVENTORY)
        value[REVIEWER.FIELDS[0]]["source_identities"]["l3_icc_memory_transport.py"] = dict(V2_DECODER_ID)
        value.update(native_venus_configuration=copy.deepcopy(configuration),
                     native_venus_plan=copy.deepcopy(root))
        if name == "prepare.json":
            value["sources"]["linux"]["files"][DECODER_RELATIVE] = dict(V2_DECODER_ID)
            value["bundle_leaves"] = {"bundle.json": manifest_id, **{
                key: {field: row[field] for field in ("bytes", "sha256")} for key, row in public.items()}}
        else:
            value["artifacts"]["Image"] = dict(REVIEWER.VENUS_V2_IMAGE_PIN)
            value.update(native_venus_compile_headers=copy.deepcopy(binding),
                         native_venus_sources={"mm8013_ktz_consumer_init.c": dict(REVIEWER.V2_C_PIN)},
                         native_venus_header=headers["native-venus-plan.h"],
                         native_venus_init=identity(members["inputs/init"]),
                         native_qce_bwmon_header=headers["native-qce-bwmon-plan.h"],
                         native_mdss_header=headers["native-mdss-plan.h"],
                         native_qce_bwmon_probe=probe)
            for segment, plan_key, config_key, suffix, count_key in (
                    ("usb", "usb_module_plan", "usb_reference_configuration", "usb-reference", "module_cohort_count"),
                    ("qbw", "native_qce_bwmon_plan", "native_qce_bwmon_configuration", "qce-bwmon", "module_count"),
                    ("mdss", "native_mdss_plan", "native_mdss_configuration", "mdss", "module_count")):
                value[plan_key] = copy.deepcopy(views[segment])
                value[config_key] = {"schema": "tb371fc-native-venus-" + suffix + "-v1",
                                     "module_profile": profile, count_key: 32,
                                     "native_venus_plan_sha256": root["sha256"],
                                     "base_view_sha256": views[segment]["sha256"]}
            if name == "inputs/build.json":
                value["usb_module_header"] = headers["usb-module-plan.h"]
                value["commands"][0]["argv"].insert(2, "-DCONSUMER_NATIVE_VENUS=1")
            else:
                value[REVIEWER.FIELDS[2]]["/owned/fixed-linux/" + DECODER_RELATIVE]["identity"] = dict(V2_DECODER_ID)
                value[REVIEWER.FIELDS[2]]["/owned/fixed-linux/" + DECODER_RELATIVE]["stat"]["st_size"] = V2_DECODER_ID["bytes"]
            if name == "guest/run.json":
                value["launch_artifacts"]["Image"] = dict(REVIEWER.VENUS_V2_IMAGE_PIN)
        members[name] = json_bytes(value)
    capture = {}
    for index, (path, pin) in enumerate((
            ("/owned/fixed-linux/" + REVIEWER.LINUX_PREFIX + "mm8013_ktz_consumer_init.c", REVIEWER.V2_C_PIN),
            ("/owned/runtime/inputs/native-venus-plan.h", headers["native-venus-plan.h"]),
            ("/owned/runtime/inputs/init", identity(members["inputs/init"])),
            ("/owned/runtime/inputs/build.json", identity(members["inputs/build.json"]))), 51):
        capture[path] = {"identity": dict(pin), "stat": {
            "st_dev": 1, "st_ino": index, "st_mode": stat.S_IFREG | 0o644, "st_size": pin["bytes"],
            "st_mtime_ns": 1, "st_ctime_ns": 1}}
    for name in ("guest/launch.json", "guest/run.json"):
        edit_json(members, name, lambda value: value.update(native_venus_input_capture=copy.deepcopy(capture)))
    snap = v2_snapshot(payload, synced=synced, capture_failed=capture_failed)
    census_bytes = census_fixture() if census_bytes is None else census_bytes
    serial = b"Owned V2 serial; no guest executed.\n" + envelope(snap) + census_bytes
    transport, recovered = V2_DECODER.decode_transport(serial)
    if recovered != snap:
        raise ValueError("owned V2 snapshot byte mismatch")
    serial_id = {**identity(serial), "line_count": serial.count(b"\n"),
                 "ends_with_newline": True, "max_bytes": 64 * 1024 * 1024}
    members["guest/serial.log"], members["guest/l3-icc-memory-snapshot.bin"] = serial, snap
    def update_run(value):
        value["observation_snapshot_identities"]["serial"] = serial_id
        value["failure_observation_artifacts"]["serial"] = {"qualified": False, **serial_id}
        value["serial"] = {"qualified": False, **serial_id}
        value[REVIEWER.FIELDS[3]].update(serial_identity=serial_id, transport=transport,
                                       snapshot={"name": REVIEWER.SNAPSHOT_NAME, **identity(snap)})
        observed = {"schema": "tb371fc-native-venus-observation-v1", "manifest_sha256": manifest_id["sha256"],
                    "plan_sha256": root["sha256"], "serial": identity(serial), "probe_errno": None,
                    "driver_probe_succeeded_inferred": False, "video_session_qualified": False,
                    "runtime_wired": False, "sysfs_observations_atomic": False,
                    "managed_flags_observed": False, "seq0_associated": False,
                    **{key: False for key in V2_FALSE}, "protocol_complete": True,
                    "required_module_receipts_zero": True, "all_module_records_returned": True,
                    "records": 41, "protocol_bytes": 4268, "ready_mask": 8388607,
                    "pending_module": None, "previous_modules": [], "root_modules": [],
                    "identity_observations": {"before": {"expected_driver_observed": False},
                                              "after": {"expected_driver_observed": False}}}
        value["native_venus_observation"] = {
            "schema": "tb371fc-native-venus-runtime-observation-v1",
            "diagnostic_available": True, "verification_completed": True,
            "retained_inputs_verified": True, "retained_serial_verified": True,
            "passed": False, "qualified": False, "runtime_qualified": False,
            "probe_errno": None, "live_seq0_associated": False,
            **{key: False for key in V2_FALSE}, "serial_identity": serial_id, "observation": observed}
    edit_json(members, "guest/run.json", update_run)
    refresh_v2_build_capture(members)
    anchors = {"declared_plan_sha256": declared["sha256"],
               "root_plan_sha256": root["sha256"], "selection_sha256": selection_sha,
               "base_view_sha256": previous_views, "header_identities": headers, "probe_identity": probe}
    return members, anchors


def owned_venus_v2_pins(members, raw, anchors):
    stack = ExitStack()
    pin = copy.deepcopy(REVIEWER.NATIVE_VENUS_V2_COHORT_PIN)
    pin.update(zip=identity(raw), members={name: identity(value) for name, value in members.items()})
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        pin["archive_regular_files"] = sum(not item.is_dir() for item in archive.infolist())
    stack.enter_context(patch.object(REVIEWER, "NATIVE_VENUS_V2_COHORT_PIN", pin))
    stack.enter_context(patch.object(REVIEWER, "VENUS_V2_DECLARED_INPUTS", copy.deepcopy(anchors)))
    return stack


class NativeVenusV2Contracts(unittest.TestCase):
    def setUp(self):
        EightMemberContracts.setUp(self)

    def main_v2(self, members, anchors, *, after_review=None, changed_second_read=None,
                metadata_edit=None, decoder_bytes=None, fail_binding=False, report_padding=False,
                discovery=False):
        directory = Path(tempfile.mkdtemp(dir=self.root))
        linux = directory / "fixed-v2"
        decoder, census = linux / DECODER_RELATIVE, linux / CENSUS_RELATIVE
        decoder.parent.mkdir(parents=True)
        decoder.write_bytes(V2_DECODER_BYTES if decoder_bytes is None else decoder_bytes)
        census.write_bytes(CENSUS_BYTES)
        reader = directory / "reader.py"
        reader.write_bytes(Path(REVIEWER.__file__).read_bytes())
        raw = owned_archive(members)
        archive_path = directory / "owned.zip"; archive_path.write_bytes(raw)
        run, artifact, repository = api_fixture(identity(raw))
        pin_name = "NATIVE_VENUS_DISCOVERY_COHORT_PIN" if discovery else "NATIVE_VENUS_V2_COHORT_PIN"
        pin = getattr(REVIEWER, pin_name)
        run.update(id=pin["run"], head_sha=pin["head"], head_branch=pin["branch"],
                   head_commit={"id": pin["head"], "tree_id": pin["tree"]})
        artifact.update(id=pin["artifact_id"], name=pin["artifact_name"])
        artifact["workflow_run"].update(id=pin["run"], head_sha=pin["head"], head_branch=pin["branch"])
        if metadata_edit is not None:
            metadata_edit(run, artifact, repository)
        paths = {"archive": archive_path, "decoder_source": decoder,
                 "census_decoder_source": census, "reader_source": reader}
        for role, value in (("run_api", run), ("artifact_api", artifact), ("repository_api", repository)):
            path = directory / (role + ".json"); path.write_bytes(json_bytes(value)); paths[role] = path
        output = directory / "out"
        mode = "--native-venus-discovery-runtime" if discovery else "--native-venus-v2-runtime"
        argv = ["l3_memory_artifact_review.py", mode,
                "--archive", str(archive_path), "--artifact-metadata", str(paths["artifact_api"]),
                "--run-metadata", str(paths["run_api"]), "--repository-metadata", str(paths["repository_api"]),
                "--linux-repo", str(linux), "--output", str(output)]
        environment = {"GITHUB_REPOSITORY": REVIEWER.REPOSITORY, "GITHUB_EVENT_NAME": "push",
                       "GITHUB_RUN_ATTEMPT": "1",
                       "GITHUB_REF": (REVIEWER.NATIVE_VENUS_DISCOVERY_READER_BRANCH if discovery
                                      else REVIEWER.NATIVE_VENUS_V2_READER_BRANCH),
                       "GITHUB_SHA": "a" * 40, "GITHUB_RUN_ID": "987654321"}
        original_review, original_member = REVIEWER.review_members, REVIEWER.member
        reads, counts = [], {}
        def observed_member(archive, name, cap):
            self.assertIn(name, members, "selected reader opened an extra member")
            value = original_member(archive, name, cap)
            reads.append(name); counts[name] = counts.get(name, 0) + 1
            if name == changed_second_read and counts[name] == 2:
                return bytes([value[0] ^ 1]) + value[1:]
            return value
        def observed_review(*args, **kwargs):
            try:
                result = original_review(*args, **kwargs)
                if report_padding:
                    args[2]["owned_over_budget"] = "x" * (128 * 1024)
                return result
            finally:
                if after_review is not None:
                    after_review(paths)
        stream = io.StringIO()
        pinned = owned_venus_discovery_pins if discovery else owned_venus_v2_pins
        with pinned(members, raw, anchors), patch.object(REVIEWER, "__file__", str(reader)), \
                patch.dict(os.environ, environment, clear=True), patch("sys.argv", argv), \
                patch.object(REVIEWER, "member", side_effect=observed_member), \
                patch.object(REVIEWER, "review_members", side_effect=observed_review), \
                ExitStack() as state, redirect_stdout(stream):
            if fail_binding:
                state.enter_context(patch.object(REVIEWER, pin_name, None))
                state.enter_context(patch.object(REVIEWER, "file_snapshot",
                                                side_effect=AssertionError("unpinned input opened")))
            rc = REVIEWER.main()
        emitted = (output / "review.json").read_bytes()
        self.assertEqual(stream.getvalue().encode("ascii"), emitted)
        self.assertLessEqual(len(emitted), 128 * 1024)
        report = json.loads(emitted)
        EightMemberContracts.assert_main_scope(self, report)
        return rc, report, emitted, paths, reads

    def rejected(self, members, anchors, label):
        rc, report, _, _, _ = self.main_v2(members, anchors)
        self.assertEqual(rc, 1)
        self.assertFalse(report["diagnostic_completed"])
        self.assertEqual(report["error"]["label"], label)
        return report

    def test_v2_header_truth_values_empty_failed_prefix_and_legacy_separation(self):
        for synced in (False, True):
            for payload, failed in ((b"", False), (before(), True), (before() + after(), False)):
                with self.subTest(synced=synced, failed=failed, empty=not payload):
                    raw = v2_snapshot(payload, synced=synced, capture_failed=failed)
                    transport, recovered = V2_DECODER.decode_transport(envelope(raw))
                    self.assertEqual(recovered, raw)
                    value = REVIEWER.observe_snapshot_payload(raw, transport["snapshot"], native_venus_v2=True)
                    self.assertIs(value["global_synced_at_open"], synced)
                    self.assertIs(value["capture_failed"], failed)
                    self.assertFalse(value["global_sync_at_seq0_inferred"])
                    PayloadAndInputContracts.assert_unqualified(self, value)
                    bad = copy.deepcopy(transport["snapshot"]); bad["global_synced_at_open"] = int(synced)
                    with self.assertRaisesRegex(ValueError, "^payload-global-synced-at-open-type$"):
                        REVIEWER.observe_snapshot_payload(raw, bad, native_venus_v2=True)
                    with self.assertRaisesRegex(ValueError, "^payload-decoder-contract$"):
                        REVIEWER.observe_snapshot_payload(raw, transport["snapshot"])
        old = snapshot(before() + after())
        legacy, _ = DECODER.decode_transport(envelope(old))
        compatible, _ = V2_DECODER.decode_transport(envelope(old))
        self.assertEqual(legacy, compatible)
        self.assertNotIn("global_synced_at_open", compatible["snapshot"])
        with self.assertRaisesRegex(ValueError, "^payload-global-synced-at-open-type$"):
            REVIEWER.observe_snapshot_payload(old, compatible["snapshot"], native_venus_v2=True)

    def test_v2_maximum_real_main_and_both_decoders_keep_original_failure_and_limits(self):
        payload = b"".join(before(call) + after(call) for call in range(1, 129)) + budget()
        members, anchors = venus_v2_members(payload, census_bytes=census_fixture(128))
        original = json.loads(members["guest/run.json"])["error"]
        manifest = json.loads(members["inputs/icc-bundle/bundle.json"])
        self.assertEqual(manifest["venus_core_inputs"]["selection"]["resolved_modules"][-2:],
                         ["venus-core.ko", "v4l2-mem2mem.ko"])
        self.assertEqual(json.loads(members["prepare.json"])["icc_kernel_bundle"]
                         ["venus_core_declared_module_plan"]["load_order"][-2:],
                         ["v4l2-mem2mem.ko", "venus-core.ko"])
        rc, report, emitted, _, reads = self.main_v2(members, anchors)
        self.assertEqual(rc, 0)
        self.assertTrue(report["diagnostic_completed"])
        self.assertEqual(report["original_runtime_fields"]["error"]["value"], original)
        self.assertEqual(report["source"]["head"], "a97c698472575a89b624540dfe6bfb2d1f98242e")
        self.assertEqual(report["reviewed_decoder"]["commit"], "43b449e43433ccdbd7dc69241b78a33ebf0d388c")
        self.assertEqual(report["reviewed_decoder"]["sha256"], V2_DECODER_ID["sha256"])
        self.assertEqual((report["payload_observation"]["paired_count"],
                          len(report["payload_observation"]["pair_samples"]),
                          report["payload_observation"]["omitted_pair_count"]), (128, 16, 112))
        self.assertEqual(report["transport"]["snapshot"]["committed_records"], 257)
        self.assertIs(report["payload_observation"]["global_synced_at_open"], False)
        self.assertEqual(report["census_observation"]["records"], 165)
        self.assertEqual(len(report["census_observation"]["nodes"]), 14)
        self.assertEqual(report["census_observation"]["sample_verification"]["omitted_nonactive_count"], 112)
        self.assertFalse(report["census_observation"]["scope"]["icc_global_synced_observed"])
        declared = report["native_venus_declarations"]
        self.assertEqual(declared["selected_module_count"], 32)
        self.assertEqual(declared["original_parser_declaration"]["record_count"], 41)
        self.assertTrue(declared["original_parser_declaration"]["required_module_receipts_zero"])
        for key in ("native_venus_serial_reparsed", "native_module_loads_reexecuted",
                    "headers_probe_or_newc_bytes_read", "native_venus_root_plan_regenerated"):
            self.assertFalse(declared[key])
        self.assertTrue(report["serial_decodes_to_exact_retained_snapshot"])
        self.assertEqual(len(reads), 16)
        self.assertTrue(all(reads.count(name) == 2 for name in members))
        self.assertFalse(report["unselected_archive_payloads_read"])
        self.assertEqual(len(report["retained_inputs"]), 7)
        self.assertLessEqual(len(emitted), 128 * 1024)

    def test_v2_selectors_metadata_and_source_bytes_never_fall_back(self):
        members, anchors = venus_v2_members()
        rc, report, _, _, reads = self.main_v2(members, anchors, fail_binding=True)
        self.assertEqual(rc, 1); self.assertEqual(reads, [])
        self.assertEqual(report["error"]["label"], "venus-v2-cohort-not-pinned")
        rc, report, _, _, reads = self.main_v2(members, anchors, decoder_bytes=DECODER_BYTES)
        self.assertEqual(rc, 1); self.assertEqual(reads, [])
        self.assertEqual(report["error"]["label"], "fixed-decoder-source")
        for edit in (lambda run, artifact, repo: run.update(run_attempt=True),
                     lambda run, artifact, repo: repo.update(private=True),
                     lambda run, artifact, repo: artifact.update(digest="sha256:" + "0" * 64)):
            with self.subTest(edit=edit):
                rc, report, _, _, reads = self.main_v2(members, anchors, metadata_edit=edit)
                self.assertEqual(rc, 1); self.assertEqual(reads, [])
        with self.assertRaisesRegex(ValueError, "^venus-v2-decoder-selector$"):
            REVIEWER.load_decoder(V2_DECODER_BYTES, V2_DECODER_FILE, native_venus_v2=1)
        with self.assertRaisesRegex(ValueError, "^native-videocc-census-selector$"):
            REVIEWER.review_members(None, V2_DECODER, {}, census_decoder=CENSUS_DECODER,
                                    native_videocc_census=True, native_venus_v2=True)

    def test_v2_phase_plan_capture_and_probe_declarations_reject_conflicts(self):
        members, anchors = venus_v2_members()
        cases = [
            ("prepare.json", lambda v: v.update(native_venus_header=anchors["header_identities"]["native-venus-plan.h"]),
             "venus-v2-phase-field-inventory"),
            ("inputs/build.json", lambda v: v.update(native_venus_input_capture={}), "venus-v2-phase-field-inventory"),
            ("inputs/build.json", lambda v: v["native_venus_compile_headers"]["probe_identity"].update(bytes=65),
             "venus-v2-compiled-binding-phases"),
            ("inputs/build.json", lambda v: v["native_venus_plan"].update(selected_module_count=True),
             "venus-v2-four-phase-root-plan"),
            ("inputs/build.json", lambda v: v["commands"][0]["argv"].remove("-DCONSUMER_NATIVE_VENUS=1"),
             "venus-v2-compile-macro"),
            ("inputs/build.json", lambda v: v.pop("usb_module_header"), "venus-v2-usb-header-phase"),
            ("guest/run.json", lambda v: v["native_venus_observation"].update(probe_errno=0),
             "venus-v2-retained-observation-declaration"),
            ("guest/run.json", lambda v: v["native_venus_observation"]["observation"].update(seq0_associated=True),
             "venus-v2-original-parser-scope"),
        ]
        for name, change, label in cases:
            with self.subTest(label=label):
                changed = copy.deepcopy(members); edit_json(changed, name, change)
                refresh_v2_build_capture(changed)
                self.rejected(changed, anchors, label)
        for key in ("qce_hash_inputs", "bwmon_inputs", "msm_inputs", "venus_core_inputs"):
            with self.subTest(receipt=key):
                changed = copy.deepcopy(members)
                edit_json(changed, "inputs/icc-bundle/bundle.json",
                          lambda v: v[key].update(requested_module_count=True))
                refresh_manifest_links(changed); refresh_v2_build_capture(changed)
                self.rejected(changed, anchors, "venus-v2-subreceipt-count")
        changed = copy.deepcopy(members)
        change_bundle(changed, lambda v: v.update(new_signed_module_count=True))
        refresh_v2_build_capture(changed)
        self.rejected(changed, anchors, "consumer-bundle-declaration")
        changed = copy.deepcopy(members)
        for name in V2_PHASES:
            edit_json(changed, name, lambda v: v["native_venus_plan"].update(required_mask=0))
        refresh_v2_build_capture(changed)
        self.rejected(changed, anchors, "venus-v2-root-plan-digest")
        changed = copy.deepcopy(members)
        for name in ("guest/launch.json", "guest/run.json"):
            edit_json(changed, name, lambda v: v["native_venus_input_capture"]
                      ["/owned/runtime/inputs/native-venus-plan.h"]["stat"].update(st_ino=True))
        self.rejected(changed, anchors, "venus-v2-capture-declaration")

    def test_v2_unsampled_middle_payload_and_normal_serial_aliases_are_still_verified(self):
        payload = b"".join(before(call) + after(call) for call in range(1, 129)) + budget()
        payload = payload.replace(b"phase=after call=80 ", b"phase=after call=79 ", 1)
        members, anchors = venus_v2_members(payload)
        report = self.rejected(members, anchors, "payload-after-pair")
        self.assertEqual(report["error"]["details"]["snapshot_physical_lf"], 161)
        self.assertTrue(report["reader_current_inputs_unchanged"])
        members, anchors = venus_v2_members()
        changed = copy.deepcopy(members)
        edit_json(changed, "guest/run.json", lambda v: v["observation_snapshot_identities"].pop("serial"))
        self.rejected(changed, anchors, "original-post-exit-serial-required")
        changed = copy.deepcopy(members)
        changed["guest/l3-icc-memory-snapshot.bin"] = v2_snapshot(before() + after(), synced=True)
        self.rejected(changed, anchors, "serial-snapshot-byte-equivalence")
        changed = copy.deepcopy(members)
        edit_json(changed, "guest/run.json", lambda v: v[REVIEWER.FIELDS[3]]["transport"]["snapshot"]
                  .update(global_synced_at_open=True))
        self.rejected(changed, anchors, "original-extraction-result")

    def test_v2_reader_retains_all_inputs_and_rechecks_each_of_eight_member_bytes(self):
        members, anchors = venus_v2_members()
        for name in members:
            with self.subTest(member=name):
                rc, report, _, _, _ = self.main_v2(members, anchors, changed_second_read=name)
                self.assertEqual(rc, 1)
                self.assertEqual(report["error"]["label"], "selected-member-changed")
                self.assertTrue(report["reader_current_inputs_unchanged"])
        for role in ("archive", "decoder_source", "census_decoder_source", "reader_source",
                     "run_api", "artifact_api", "repository_api"):
            for inode_only in (False, True):
                with self.subTest(role=role, inode_only=inode_only):
                    def change(paths):
                        path = paths[role]
                        if inode_only:
                            replacement = path.with_name(path.name + ".replacement")
                            replacement.write_bytes(path.read_bytes()); replacement.replace(path)
                        else:
                            path.write_bytes(path.read_bytes() + b"\n")
                    rc, report, _, _, _ = self.main_v2(members, anchors, after_review=change)
                    self.assertEqual(rc, 1)
                    self.assertEqual(report["error"]["label"], "retained-input-changed")
                    self.assertIn(role, report["retention_error_roles"])
                    self.assertFalse(report["reader_current_inputs_unchanged"])

    def test_v2_negative_receipt_claims_and_report_failure_never_grant_runtime(self):
        members, anchors = venus_v2_members(synced=True, capture_failed=True)
        edit_json(members, "guest/run.json", lambda v: v["native_venus_observation"]["observation"]
                  .update(required_module_receipts_zero=False, all_module_records_returned=True))
        rc, report, _, _, _ = self.main_v2(members, anchors)
        self.assertEqual(rc, 0)
        self.assertIs(report["payload_observation"]["global_synced_at_open"], True)
        self.assertTrue(report["payload_observation"]["capture_failed"])
        self.assertFalse(report["native_venus_declarations"]["original_parser_declaration"]
                         ["required_module_receipts_zero"])
        original_error = report["original_runtime_fields"]
        changed = copy.deepcopy(members)
        edit_json(changed, "guest/run.json", lambda v: v["observation_snapshot_identities"].pop("serial"))
        def change_file(paths):
            paths["reader_source"].write_bytes(paths["reader_source"].read_bytes() + b"\n")
        rc, failed, _, _, _ = self.main_v2(changed, anchors, after_review=change_file)
        self.assertEqual(rc, 1)
        self.assertEqual(failed["error"]["label"], "original-post-exit-serial-required")
        self.assertIn("reader_source", failed["retention_error_roles"])
        self.assertEqual(failed["original_runtime_fields"], original_error)
        rc, reduced, encoded, _, reads = self.main_v2(members, anchors, report_padding=True)
        self.assertEqual(rc, 1)
        self.assertEqual(len(reads), 16)
        self.assertLessEqual(len(encoded), 128 * 1024)
        self.assertEqual(reduced["original_runtime_fields"], original_error)
        self.assertFalse(reduced["diagnostic_completed"])
        self.assertEqual(reduced["error"]["label"], "finite-report-budget")



    def test_venus_source_messages_fixed_formats_target_and_no_disclosure(self):
        bodies = [
            ("probe-error", b"probe with driver qcom-venus failed with error 0"),
            ("probe-defer", b"Driver qcom-venus requests probe deferral"),
            ("probe-reject", b"probe with driver qcom-venus rejects match -19"),
            ("nonlegacy-binding", b"non legacy binding"),
            ("opp-table-error", b"invalid OPP table in device tree"),
            ("firmware-load-error", b"fail to load video firmware"),
            ("firmware-direct-error", b"Direct firmware load for /do-not-emit/a.mbn failed with error -2"),
            ("firmware-memory-region-missing", b"no memory-region specified"),
            ("firmware-memory-region-lookup-error", b"failed to lookup reserved memory-region"),
            ("mdt-metadata-error", b"error -22 reading firmware /do-not-emit/a.mbn metadata"),
            ("mdt-init-error", b"error -5 initializing firmware /do-not-emit/a.mbn"),
            ("mdt-setup-error", b"error -22 setting up firmware /do-not-emit/a.mbn"),
            ("mdt-segment-load-error", b"error -2 loading /do-not-emit/a.b01"),
            ("mdt-segment-range-error", b"segment outside memory range"),
            ("hfi-uc-region-error", b"invalid setting for UC_REGION"),
            ("hfi-core-reset-error", b"failed to reset venus core"),
            ("hfi-command-queue-error", b"write to iface cmd queue failed (-2147483648)"),
        ]
        rows = [b"<3>[    1.234567] qcom-venus aa00000.video-codec: " + body
                + (b"\r\n" if index == 0 else b"\n") for index, (_, body) in enumerate(bodies)]
        raw = b"".join(rows) + (
            b"qcom-venus other-secret-device: non legacy binding\n"
            b"other-secret-driver aa00000.video-codec: non legacy binding\n"
            b"non legacy binding\n")
        report = REVIEWER.observe_venus_source_messages(raw)
        self.assertEqual(report["serial_identity"], identity(raw))
        self.assertTrue(report["scan_reached_end"])
        self.assertTrue(report["format_coverage_complete"])
        self.assertEqual(report["physical_lf_lines_scanned"], 20)
        self.assertEqual(report["target_message_count"], 17)
        self.assertEqual(report["known_message_other_device_count"], 2)
        self.assertEqual(report["known_message_without_device_prefix_count"], 1)
        self.assertEqual(set(report["categories"]), {name for name, _ in bodies})
        for line, (name, _) in enumerate(bodies, 1):
            self.assertEqual(report["categories"][name],
                             {"count": 1, "first_physical_lf": line, "last_physical_lf": line})
        self.assertEqual([row["physical_lf"] for row in report["samples"]],
                         list(range(1, 9)) + list(range(10, 18)))
        self.assertEqual(report["omitted_target_message_count"], 1)
        self.assertEqual(report["samples"][0]["message_errno"], 0)
        self.assertEqual(report["samples"][-1]["message_errno"], -(2**31))
        self.assertEqual(report["samples"][0]["line_identity"], identity(rows[0]))
        self.assertNotEqual(report["samples"][0]["line_identity"], identity(rows[0][:-2] + b"\n"))
        self.assertTrue(all(row["target_driver_matched"] and row["target_device_token_matched"]
                            for row in report["samples"]))
        encoded = json.dumps(report, sort_keys=True)
        for forbidden in ("/do-not-emit", "other-secret-device", "other-secret-driver",
                          "failed with error", "non legacy binding"):
            self.assertNotIn(forbidden, encoded)
        self.assertFalse(report["scope"]["message_errno_is_probe_errno"])
        self.assertFalse(report["scope"]["probe_callback_entry_proven"])
        self.assertFalse(report["scope"]["probe_success_proven"])
        self.assertFalse(report["scope"]["failure_cause_inferred"])
        self.assertFalse(report["scope"]["seq0_associated"])
        self.assertEqual(report["source_format_references"]["commit"],
                         "85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e")

    def test_venus_source_messages_repetition_order_and_incomplete_bounds(self):
        wire = b"qcom-venus aa00000.video-codec: non legacy binding\n"
        for raw in (b"", b"unrelated console line\n"):
            report = REVIEWER.observe_venus_source_messages(raw)
            self.assertEqual(report["observation_status"], "not-observed")
            self.assertEqual(report["target_message_count"], 0)
            self.assertEqual(report["samples"], [])
            self.assertEqual(report["categories"], {})
            self.assertTrue(report["scan_reached_end"])
            self.assertTrue(report["format_coverage_complete"])
            self.assertFalse(report["scope"]["probe_callback_entry_proven"])
        rows = [wire] * 24
        rows[8] = b"qcom-venus another-device: non legacy binding\n"
        rows[9] = b"unrelated line\n"
        report = REVIEWER.observe_venus_source_messages(b"".join(rows))
        self.assertEqual(report["target_message_count"], 22)
        self.assertEqual(report["emitted_sample_count"], 16)
        self.assertEqual(report["omitted_target_message_count"], 6)
        self.assertEqual([row["physical_lf"] for row in report["samples"]],
                         list(range(1, 9)) + list(range(17, 25)))
        self.assertEqual(report["categories"]["nonlegacy-binding"],
                         {"count": 22, "first_physical_lf": 1, "last_physical_lf": 24})
        self.assertTrue(all(row["line_identity"] == identity(wire) for row in report["samples"]))
        base = b"[1.000] " + wire
        exact = b"[" + b" " * (512 - len(base)) + base[1:]
        self.assertEqual(len(exact), 512)
        report = REVIEWER.observe_venus_source_messages(exact + b" " + exact)
        self.assertEqual(report["target_message_count"], 1)
        self.assertEqual(report["overlong_line_count"], 1)
        self.assertFalse(report["format_coverage_complete"])
        fragment = b"qcom-venus aa00000.video-codec: fail to load video firmware\r"
        malformed = (wire + b"\xe2\x80\xa8not-an-LF\n" + b"interior\rcarriage\n"
                     + b"qcom-venus aa00000.video-codec: probe with driver qcom-venus failed with error 1\n"
                     + b"qcom-venus aa00000.video-codec: probe with driver qcom-venus failed with error -2147483649\n"
                     + b"qcom-venus aa00000.video-codec: probe with driver qcom-venus failed with error -0\n"
                     + fragment)
        report = REVIEWER.observe_venus_source_messages(malformed)
        self.assertEqual(report["physical_lf_lines_scanned"], 6)
        self.assertEqual(report["target_message_count"], 1)
        self.assertEqual(report["control_or_nonascii_line_count"], 2)
        self.assertEqual(report["out_of_range_errno_line_count"], 2)
        self.assertEqual(report["unterminated_fragment"],
                         {"physical_lf": 7, "identity": identity(fragment)})
        self.assertTrue(report["scan_reached_end"])
        self.assertFalse(report["format_coverage_complete"])
        with patch.object(REVIEWER, "VENUS_MESSAGE_SCAN_LIMIT", 2):
            report = REVIEWER.observe_venus_source_messages(wire * 3)
        self.assertEqual(report["physical_lf_lines_scanned"], 2)
        self.assertEqual(report["target_message_count"], 2)
        self.assertFalse(report["scan_reached_end"])
        self.assertFalse(report["format_coverage_complete"])
        self.assertIsNone(report["unterminated_fragment"])
        self.assertEqual(report["physical_lf_limit"], 2)

    def test_venus_source_messages_real_main_keeps_failure_and_retention(self):
        members, anchors = venus_v2_members()
        original_error = json.loads(members["guest/run.json"])["error"]
        wire = b"[ 12.345] qcom-venus aa00000.video-codec: fail to load video firmware\r\n"
        serial = members["guest/serial.log"] + wire + b"unrelated: " + b"x" * 512 + b"\n"
        transport, recovered = V2_DECODER.decode_transport(serial)
        self.assertEqual(recovered, members["guest/l3-icc-memory-snapshot.bin"])
        serial_id = {**identity(serial), "line_count": serial.count(b"\n"),
                     "ends_with_newline": True, "max_bytes": 64 * 1024 * 1024}
        members["guest/serial.log"] = serial
        def retain_serial(value):
            value["observation_snapshot_identities"]["serial"] = copy.deepcopy(serial_id)
            value["failure_observation_artifacts"]["serial"] = {"qualified": False, **serial_id}
            value["serial"] = {"qualified": False, **serial_id}
            value[REVIEWER.FIELDS[3]].update(serial_identity=copy.deepcopy(serial_id), transport=transport)
            value["native_venus_observation"]["serial_identity"] = copy.deepcopy(serial_id)
            value["native_venus_observation"]["observation"]["serial"] = identity(serial)
        edit_json(members, "guest/run.json", retain_serial)
        rc, report, emitted, _, reads = self.main_v2(members, anchors)
        self.assertEqual(rc, 0)
        self.assertTrue(report["diagnostic_completed"])
        observed = report["venus_source_messages"]
        self.assertEqual(observed["target_message_count"], 1)
        self.assertEqual(observed["samples"][0]["line_identity"], identity(wire))
        self.assertEqual(observed["samples"][0]["physical_lf"], serial.count(b"\n") - 1)
        # The owned serial already contains a long protocol record.
        # Count complete physical-LF wire sizes independently of the observer.
        expected_overlong = sum(len(line) + 1 > 512 for line in serial.split(b"\n")[:-1])
        self.assertGreater(expected_overlong, 0)
        self.assertEqual(observed["overlong_line_count"], expected_overlong)
        self.assertFalse(observed["format_coverage_complete"])
        self.assertEqual(report["original_runtime_fields"]["error"]["value"], original_error)
        self.assertEqual(report["transport"], transport)
        self.assertEqual(report["native_venus_declarations"]["original_parser_declaration"]["record_count"], 41)
        self.assertEqual(len(report["census_observation"]["nodes"]), 14)
        self.assertEqual(report["selected_members"]["guest/serial.log"], identity(serial))
        self.assertTrue(report["serial_decodes_to_exact_retained_snapshot"])
        self.assertTrue(report["selected_member_payloads_reread"])
        self.assertEqual(len(reads), 16)
        self.assertTrue(all(reads.count(name) == 2 for name in members))
        self.assertEqual(len(report["retained_inputs"]), 7)
        self.assertLessEqual(len(emitted), 128 * 1024)
        self.assertFalse(report["runtime_qualified"])
        self.assertFalse(report["strict_l3_recomputed"])
        self.assertNotIn(b"fail to load video firmware", emitted)
        rc, failed, _, _, reads = self.main_v2(members, anchors, changed_second_read="guest/serial.log")
        self.assertEqual(rc, 1)
        self.assertEqual(failed["error"]["label"], "selected-member-changed")
        self.assertEqual(failed["original_runtime_fields"]["error"]["value"], original_error)
        self.assertNotIn("venus_source_messages", failed)
        self.assertFalse(failed["diagnostic_completed"])





def venus_discovery_members(payload=None, *, synced=False, census_bytes=None):
    """Construct later source declarations, restoring all historical anchors first.

    The old builder remains a format-only fixture. Its temporary aliases are
    construction inputs; the real reader runs after those aliases return.
    """
    with patch.object(REVIEWER, "NATIVE_VENUS_V2_COHORT_PIN",
                      copy.deepcopy(REVIEWER.NATIVE_VENUS_DISCOVERY_COHORT_PIN)), \
            patch.object(REVIEWER, "V2_C_PIN", copy.deepcopy(REVIEWER.DISCOVERY_C_PIN)):
        return venus_v2_members(payload, synced=synced, census_bytes=census_bytes)


def owned_venus_discovery_pins(members, raw, anchors):
    stack = ExitStack()
    pin = copy.deepcopy(REVIEWER.NATIVE_VENUS_DISCOVERY_COHORT_PIN)
    pin.update(zip=identity(raw), members={name: identity(value) for name, value in members.items()})
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        pin["archive_regular_files"] = sum(not item.is_dir() for item in archive.infolist())
    stack.enter_context(patch.object(REVIEWER, "NATIVE_VENUS_DISCOVERY_COHORT_PIN", pin))
    stack.enter_context(patch.object(REVIEWER, "VENUS_V2_DECLARED_INPUTS", copy.deepcopy(anchors)))
    return stack


def discovery_serial_suffix(members, suffix):
    """Keep all original serial aliases and the real transport result aligned."""
    serial = members["guest/serial.log"] + suffix
    transport, recovered = V2_DECODER.decode_transport(serial)
    if recovered != members["guest/l3-icc-memory-snapshot.bin"]:
        raise ValueError("owned discovery snapshot byte mismatch")
    serial_id = {**identity(serial), "line_count": serial.count(b"\n"),
                 "ends_with_newline": serial.endswith(b"\n"), "max_bytes": 64 * 1024 * 1024}
    members["guest/serial.log"] = serial
    def update(value):
        value["observation_snapshot_identities"]["serial"] = copy.deepcopy(serial_id)
        value["failure_observation_artifacts"]["serial"] = {"qualified": False, **serial_id}
        value["serial"] = {"qualified": False, **serial_id}
        value[REVIEWER.FIELDS[3]].update(serial_identity=copy.deepcopy(serial_id), transport=transport)
        value["native_venus_observation"]["serial_identity"] = copy.deepcopy(serial_id)
        value["native_venus_observation"]["observation"]["serial"] = identity(serial)
    edit_json(members, "guest/run.json", update)


class NativeVenusDiscoveryContracts(unittest.TestCase):
    def setUp(self):
        EightMemberContracts.setUp(self)

    def main_discovery(self, members, anchors, **options):
        return NativeVenusV2Contracts.main_v2(self, members, anchors, discovery=True, **options)

    def rejected(self, members, anchors, label):
        rc, report, _, _, _ = self.main_discovery(members, anchors)
        self.assertEqual(rc, 1)
        self.assertFalse(report["diagnostic_completed"])
        self.assertEqual(report["error"]["label"], label)
        return report

    def test_discovery_real_main_uses_own_serial_new_sources_and_both_global_values(self):
        historical = (REVIEWER.snapshot_cohort(), copy.deepcopy(REVIEWER.CENSUS_COHORT_PIN),
                      copy.deepcopy(REVIEWER.NATIVE_VIDEOCC_COHORT_PIN),
                      copy.deepcopy(REVIEWER.NATIVE_VENUS_V2_COHORT_PIN))
        wire = b"qcom-venus aa00000.video-codec: write to iface cmd queue failed (-5)\n"
        for synced in (False, True):
            with self.subTest(synced=synced):
                payload = (b"".join(before(call) + after(call) for call in range(1, 129)) + budget()
                           if not synced else before())
                members, anchors = venus_discovery_members(
                    payload, synced=synced, census_bytes=census_fixture(128 if not synced else 0))
                if not synced:
                    discovery_serial_suffix(members, wire * 2)
                original = json.loads(members["guest/run.json"])["error"]
                rc, report, emitted, _, reads = self.main_discovery(members, anchors)
                self.assertEqual(rc, 0)
                self.assertTrue(report["diagnostic_completed"])
                self.assertEqual(report["source"]["head"], "bb28a0c2a25ce0b3f8d21ec7461d389a6e2644de")
                bound = report["census_input_binding"]
                self.assertTrue(bound["native_venus_discovery_selected"])
                self.assertNotIn("native_venus_v2_selected", bound)
                self.assertEqual(bound["runtime_linux_commit"], REVIEWER.DISCOVERY_LINUX_CHECKOUT["commit"])
                self.assertEqual(bound["runtime_c_source_declaration"], REVIEWER.DISCOVERY_C_PIN)
                self.assertEqual(bound["runtime_consumer_source_declaration"],
                                 REVIEWER.NATIVE_VENUS_DISCOVERY_COHORT_PIN["runtime_linux"]["consumer_source"])
                self.assertEqual(bound["decoder_source_checkout_declaration"], REVIEWER.V2_DECODER_CHECKOUT)
                self.assertEqual(report["reviewed_decoder"]["commit"], REVIEWER.V2_DECODER_CHECKOUT["commit"])
                self.assertIs(report["payload_observation"]["global_synced_at_open"], synced)
                self.assertFalse(report["payload_observation"]["global_sync_at_seq0_inferred"])
                self.assertEqual(report["transport"]["snapshot"]["committed_records"], 1 if synced else 257)
                self.assertEqual(report["payload_observation"]["paired_count"], 0 if synced else 128)
                self.assertEqual(len(report["census_observation"]["nodes"]), 14)
                self.assertEqual(report["original_runtime_fields"]["error"]["value"], original)
                messages = report["venus_source_messages"]
                self.assertEqual(messages["target_message_count"], 0 if synced else 2)
                self.assertEqual(messages["serial_identity"], identity(members["guest/serial.log"]))
                if synced:
                    self.assertEqual(messages["observation_status"], "not-observed")
                else:
                    self.assertEqual(messages["categories"]["hfi-command-queue-error"]["count"], 2)
                    self.assertEqual([row["line_identity"] for row in messages["samples"]],
                                     [identity(wire), identity(wire)])
                self.assertFalse(messages["scope"]["probe_success_proven"])
                self.assertFalse(messages["scope"]["seq0_associated"])
                self.assertEqual(report["selected_members"], {name: identity(raw) for name, raw in members.items()})
                self.assertEqual(len(reads), 16)
                self.assertTrue(all(reads.count(name) == 2 for name in members))
                self.assertEqual(len(report["retained_inputs"]), 7)
                self.assertTrue(report["reader_current_inputs_unchanged"])
                self.assertLessEqual(len(emitted), 128 * 1024)
                self.assertNotIn(wire[:-1], emitted)
        self.assertEqual(historical, (REVIEWER.snapshot_cohort(), REVIEWER.CENSUS_COHORT_PIN,
                                     REVIEWER.NATIVE_VIDEOCC_COHORT_PIN, REVIEWER.NATIVE_VENUS_V2_COHORT_PIN))

    def test_discovery_selector_metadata_and_stale_runtime_c_never_relabel_old_run(self):
        members, anchors = venus_discovery_members()
        for options, label in (({"fail_binding": True}, "venus-v2-cohort-not-pinned"),
                               ({"decoder_bytes": DECODER_BYTES}, "fixed-decoder-source")):
            with self.subTest(label=label):
                rc, report, _, _, reads = self.main_discovery(members, anchors, **options)
                self.assertEqual(rc, 1); self.assertEqual(reads, [])
                self.assertEqual(report["error"]["label"], label)
        def old_metadata(run, artifact, repository):
            old = REVIEWER.NATIVE_VENUS_V2_COHORT_PIN
            run.update(id=old["run"], head_sha=old["head"], head_branch=old["branch"],
                       head_commit={"id": old["head"], "tree_id": old["tree"]})
            artifact.update(id=old["artifact_id"], name=old["artifact_name"])
            artifact["workflow_run"].update(id=old["run"], head_sha=old["head"], head_branch=old["branch"])
        rc, report, _, _, reads = self.main_discovery(members, anchors, metadata_edit=old_metadata)
        self.assertEqual(rc, 1); self.assertEqual(reads, [])
        self.assertFalse(report["diagnostic_completed"])
        for name, change, label in (
                ("prepare.json", lambda v: v["sources"]["linux"]["files"].update(
                    {REVIEWER.LINUX_PREFIX + "mm8013_ktz_consumer_init.c": dict(REVIEWER.V2_C_PIN)}),
                 "original-linux-source-identities"),
                ("inputs/build.json", lambda v: v["inputs"].update(init_source=dict(REVIEWER.V2_C_PIN)),
                 "original-build-c-source"),
                ("inputs/build.json", lambda v: v["native_venus_sources"].update(
                    {"mm8013_ktz_consumer_init.c": dict(REVIEWER.V2_C_PIN)}),
                 "venus-v2-three-phase-compiled-identities")):
            with self.subTest(label=label):
                changed = copy.deepcopy(members); edit_json(changed, name, change)
                refresh_v2_build_capture(changed)
                self.rejected(changed, anchors, label)
        changed = copy.deepcopy(members)
        for name in ("guest/launch.json", "guest/run.json"):
            edit_json(changed, name, lambda v: v["native_venus_input_capture"]
                      ["/owned/fixed-linux/" + REVIEWER.LINUX_PREFIX + "mm8013_ktz_consumer_init.c"]
                      .update(identity=dict(REVIEWER.V2_C_PIN)))
        self.rejected(changed, anchors, "venus-v2-capture-declaration")
        for options in ({"native_venus_discovery": 1},
                        {"native_venus_discovery": True, "native_venus_v2": True},
                        {"native_venus_discovery": True, "native_videocc_census": True}):
            with self.subTest(options=options), self.assertRaisesRegex(
                    ValueError, "^native-videocc-census-selector$"):
                REVIEWER.review_members(None, V2_DECODER, {}, census_decoder=CENSUS_DECODER, **options)
        with self.assertRaisesRegex(ValueError, "^venus-discovery-cohort-selector$"):
            REVIEWER.native_venus_v2_binding(discovery=1)
        altered = copy.deepcopy(REVIEWER.NATIVE_VENUS_DISCOVERY_COHORT_PIN)
        altered["head"] = "b" * 40
        with self.assertRaisesRegex(ValueError, "^venus-v2-record-cohort$"):
            REVIEWER.original_records({}, {}, cohort=altered, native_venus_v2=True)

    def test_discovery_full_parser_and_final_retention_keep_original_failure_and_budget(self):
        payload = b"".join(before(call) + after(call) for call in range(1, 129)) + budget()
        broken = payload.replace(b"phase=after call=80 ", b"phase=after call=79 ", 1)
        members, anchors = venus_discovery_members(broken)
        failed = self.rejected(members, anchors, "payload-after-pair")
        self.assertEqual(failed["error"]["details"]["snapshot_physical_lf"], 161)
        self.assertTrue(failed["reader_current_inputs_unchanged"])
        members, anchors = venus_discovery_members()
        original = json.loads(members["guest/run.json"])["error"]
        for member_name in ("guest/serial.log", "guest/l3-icc-memory-snapshot.bin"):
            with self.subTest(member=member_name):
                rc, report, _, _, reads = self.main_discovery(
                    members, anchors, changed_second_read=member_name)
                self.assertEqual(rc, 1)
                self.assertEqual(report["error"]["label"], "selected-member-changed")
                self.assertEqual(report["original_runtime_fields"]["error"]["value"], original)
                self.assertNotIn("venus_source_messages", report)
                self.assertEqual(reads.count(member_name), 2)
        for role, inode_only in (("reader_source", False), ("archive", True), ("decoder_source", True)):
            with self.subTest(role=role):
                def change(paths):
                    path = paths[role]
                    if inode_only:
                        replacement = path.with_name(path.name + ".replacement")
                        replacement.write_bytes(path.read_bytes()); replacement.replace(path)
                    else:
                        path.write_bytes(path.read_bytes() + b"\n")
                rc, report, _, _, _ = self.main_discovery(members, anchors, after_review=change)
                self.assertEqual(rc, 1)
                self.assertEqual(report["error"]["label"], "retained-input-changed")
                self.assertIn(role, report["retention_error_roles"])
                self.assertFalse(report["reader_current_inputs_unchanged"])
                self.assertEqual(report["original_runtime_fields"]["error"]["value"], original)
        rc, report, encoded, _, reads = self.main_discovery(members, anchors, report_padding=True)
        self.assertEqual(rc, 1)
        self.assertEqual(report["error"]["label"], "finite-report-budget")
        self.assertEqual(report["original_runtime_fields"]["error"]["value"], original)
        self.assertEqual(len(reads), 16)
        self.assertLessEqual(len(encoded), 128 * 1024)

def main(argv=None):
    global REVIEWER, DECODER, DECODER_BYTES, DECODER_FILE, CENSUS_DECODER, CENSUS_BYTES, CENSUS_FILE
    global V2_DECODER, V2_DECODER_BYTES, V2_DECODER_FILE, V2_CENSUS_FILE
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--linux-repo", type=Path, required=True)
    parser.add_argument("--v2-linux-repo", type=Path, required=True)
    args = parser.parse_args(argv)
    REVIEWER = load_source("owned_l3_memory_review", HERE.parent / "scripts" /
                           "l3_memory_artifact_review.py")
    DECODER_FILE = args.linux_repo / DECODER_RELATIVE
    DECODER_BYTES = DECODER_FILE.read_bytes()
    if identity(DECODER_BYTES) != DECODER_ID:
        raise ValueError("fixed reviewed Linux decoder source is required")
    DECODER = REVIEWER.load_decoder(DECODER_BYTES, DECODER_FILE)
    CENSUS_FILE = args.linux_repo / CENSUS_RELATIVE
    CENSUS_BYTES = CENSUS_FILE.read_bytes()
    if identity(CENSUS_BYTES) != CENSUS_ID:
        raise ValueError("fixed reviewed census decoder source is required")
    CENSUS_DECODER = REVIEWER.load_census_decoder(CENSUS_BYTES, CENSUS_FILE)
    V2_DECODER_FILE = args.v2_linux_repo / DECODER_RELATIVE
    V2_DECODER_BYTES = V2_DECODER_FILE.read_bytes()
    V2_CENSUS_FILE = args.v2_linux_repo / CENSUS_RELATIVE
    if identity(V2_DECODER_BYTES) != V2_DECODER_ID or V2_CENSUS_FILE.read_bytes() != CENSUS_BYTES:
        raise ValueError("the fixed V2 source checkout and unchanged census decoder are required")
    V2_DECODER = REVIEWER.load_decoder(V2_DECODER_BYTES, V2_DECODER_FILE, native_venus_v2=True)
    suite = unittest.TestSuite([
        unittest.defaultTestLoader.loadTestsFromTestCase(PayloadAndInputContracts),
        unittest.defaultTestLoader.loadTestsFromTestCase(EightMemberContracts),
        unittest.defaultTestLoader.loadTestsFromTestCase(CensusExtensionContracts),
        unittest.defaultTestLoader.loadTestsFromTestCase(NativeVideoccCensusContracts),
        unittest.defaultTestLoader.loadTestsFromTestCase(NativeVenusV2Contracts),
        unittest.defaultTestLoader.loadTestsFromTestCase(NativeVenusDiscoveryContracts),
    ])
    if suite.countTestCases() != 46:
        raise ValueError("owned data fixture inventory changed")
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if (DECODER_FILE.read_bytes() != DECODER_BYTES or CENSUS_FILE.read_bytes() != CENSUS_BYTES or
            V2_DECODER_FILE.read_bytes() != V2_DECODER_BYTES or V2_CENSUS_FILE.read_bytes() != CENSUS_BYTES):
        raise ValueError("fixture changed a reviewed decoder source")
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
