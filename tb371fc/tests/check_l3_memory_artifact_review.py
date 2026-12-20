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


def main(argv=None):
    global REVIEWER, DECODER, DECODER_BYTES, DECODER_FILE
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--linux-repo", type=Path, required=True)
    args = parser.parse_args(argv)
    REVIEWER = load_source("owned_l3_memory_review", HERE.parent / "scripts" /
                           "l3_memory_artifact_review.py")
    DECODER_FILE = args.linux_repo / DECODER_RELATIVE
    DECODER_BYTES = DECODER_FILE.read_bytes()
    if identity(DECODER_BYTES) != DECODER_ID:
        raise ValueError("fixed reviewed Linux decoder source is required")
    DECODER = REVIEWER.load_decoder(DECODER_BYTES, DECODER_FILE)
    suite = unittest.TestSuite([
        unittest.defaultTestLoader.loadTestsFromTestCase(PayloadAndInputContracts),
        unittest.defaultTestLoader.loadTestsFromTestCase(EightMemberContracts),
    ])
    if suite.countTestCases() != 18:
        raise ValueError("owned data fixture inventory changed")
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if DECODER_FILE.read_bytes() != DECODER_BYTES:
        raise ValueError("fixture changed the reviewed decoder source")
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
