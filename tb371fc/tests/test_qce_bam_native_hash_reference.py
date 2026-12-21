#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""QN01 bounded SHA/HMAC requests through real QTest/SMMUv2/RAM/BAM/GIC.

Normal TCG is checked only at -S machine admission. No CPU, Linux driver,
AF_ALG request, physical device, or interconnect qualification is performed.
The unchanged QS01/QH01 helpers provide register setup and owned transport.
"""
import argparse
from copy import copy
from datetime import datetime, timezone
import hashlib
import hmac
import json
from pathlib import Path
import re
import struct
import traceback

import test_qce_bam_sha256_reference as qs
import test_qce_bam_hmac_sha256_reference as qh
from qce_bam_test_transport import file_channels, put_json, sha, verify_cleanup

if not __debug__:
    raise SystemExit("The reused transport requires assertions; do not use -O.")

TYPE, PATH, ABI, SID = qs.TYPE, qs.PATH, qs.ABI, qs.SID
PROFILE, HMAC_PROFILE = 0x514e3031, qh.PROFILE
QCE, KEY, MASK_INDEX, KEY_INDEX = qs.QCE, qh.KEY, qh.MASK_INDEX, qh.KEY_INDEX
PROFILES = {"off": 0, "qs": ABI, "qh": HMAC_PROFILE, "qn": PROFILE}
SUBSECTION = (TYPE + "/hmac-key").encode("ascii")
MESSAGE = b"QN01 authored nonempty data"
KEY_BYTES = bytes(range(64))
require = qs.require


class NativeRig(qs.ShaRig):
    def state(self):
        value = self.qom("reference-state")
        require(isinstance(value, str) and re.fullmatch(
            r"(?:(?:[0-9a-f]{8}:){43}|(?:[0-9a-f]{8}:){60})[0-9a-f]{16}",
            value), "malformed complete reference snapshot")
        result = tuple(int(word, 16) for word in value.split(":"))
        require(result[1] in PROFILES.values() and
                ((result[1] in (PROFILE, HMAC_PROFILE)) == (len(result) == 61)),
                "profile/key snapshot shape differs")
        return result


def program(r, length, normalized=None, *, indices=range(16), little=True):
    require(normalized is None or
            (type(normalized) is bytes and len(normalized) == 64),
            "fixture requires a complete already-normalized 64-byte key")
    r.write(QCE + 0x100, 0)
    r.write(QCE + 0x400, qs.CFG_BE)
    for i, value in enumerate(qs.IV):
        r.write(QCE + 0x310 + i * 4, value)
    for i in range(4):
        r.write(QCE + 0x390 + i * 4, 0)
    if normalized is not None:
        words = struct.unpack(">16I", normalized)
        for i in indices:
            r.write(QCE + KEY + i * 4, words[i])
    auth = qs.AUTH if normalized is None else qh.AUTH
    for reg, value in ((0x300, auth), (0x304, length), (0x308, 0),
                       (0x200, 0), (0x110, length)):
        r.write(QCE + reg, value)
    if little:
        r.write(QCE + 0x400, qs.CFG_LE)


def prepare(r, message=MESSAGE, normalized=None, *, indices=range(16), **kwargs):
    qs.configure_smmu(r)
    qs.configure_gic(r)
    qs.configure_pipes(r)
    published = qs.publish(r, message, **kwargs)
    program(r, len(message), normalized, indices=indices)
    require(r.state()[-1] == 0 and not r.pending() and
            qs.output_bytes(r, published[2]) == qs.SENTINEL,
            "request completed before GO")
    return published


def expected_dump(message, raw_key=None):
    digest = (hashlib.sha256(message).digest() if raw_key is None else
              hmac.new(raw_key, message, hashlib.sha256).digest())
    result = bytearray(128)
    result[:32] = digest
    result[64:68] = struct.pack(">I", len(message))
    result[96:100] = struct.pack(">I", 2)
    return bytes(result)


def complete(r, message, raw_key, tails, pieces, count, *, normalized=None):
    r.write(QCE + 0x120, 5)
    observed = qs.output_bytes(r, pieces)
    require(observed == expected_dump(message, raw_key),
            "actual 128-byte DMA result differs from independent hash/layout")
    require(r.read(QCE + 0x100) == 2 and r.state()[-1] == count and
            r.state()[13] == 0, "missing DONE/count or execution fault")
    require(tuple(r.read(qs.preg(i, qs.P_HEAD)) for i in range(2)) == tails,
            "both FIFO heads did not reach the published tails")
    require(all(r.read(qs.preg(i, qs.P_ST)) == 0x20 for i in range(2)),
            "both EOT causes must follow real final descriptors")
    if raw_key is None:
        require(r.state()[9] == qs.AUTH and r.state()[MASK_INDEX] == 0,
                "SHA request reused HMAC selection/key-written mask")
    else:
        require(normalized is not None and r.state()[9] == qh.AUTH and
                r.state()[MASK_INDEX] == 0xffff and
                r.state()[KEY_INDEX:KEY_INDEX + 16] ==
                struct.unpack(">16I", normalized),
                "HMAC selection/key differs from this programming phase")
    require(r.pending(), "completed request did not reach real GIC304 input")
    return observed


def ack(r):
    heads = tuple(r.read(qs.preg(i, qs.P_HEAD)) for i in range(2))
    for i in range(2):
        r.write(qs.preg(i, qs.P_CLR), 0x21)
    r.clear_gic()
    require(not r.pending() and
            all(r.read(qs.preg(i, qs.P_ST)) == 0 for i in range(2)),
            "acknowledged pipe causes still drive GIC304")
    return heads


def next_request(r, heads, message, normalized=None, *, indices=range(16)):
    published = qs.publish(r, message, heads=heads)
    count = r.state()[-1]
    program(r, len(message), normalized, indices=indices)
    require(r.state()[-1] == count and r.read(QCE + 0x100) == 0 and
            not r.pending() and qs.output_bytes(r, published[2]) == qs.SENTINEL,
            "new programming phase or tail publication executed DMA")
    return published


def same_device_algorithms(r):
    tails, _, pieces = prepare(r, b"abc")
    complete(r, b"abc", None, tails, pieces, 1)
    raw_key, message = b"Jefe", b"what do ya want for nothing?"
    normalized = raw_key.ljust(64, b"\0")
    tails, _, pieces = next_request(r, ack(r), message, normalized)
    complete(r, message, raw_key, tails, pieces, 2, normalized=normalized)
    require(qs.output_bytes(r, pieces)[:32].hex() ==
            "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843",
            "same-device HMAC differs from public RFC 4231 case 2")
    message = b"SHA after HMAC uses a fresh per-request algorithm"
    tails, _, pieces = next_request(r, ack(r), message)
    complete(r, message, None, tails, pieces, 3)
    return {"completed_requests": r.state()[-1], "algorithm_order": ["SHA", "HMAC", "SHA"],
            "system_reset_between_requests": False}


def long_key_through_dma(r):
    raw_key = b"\xaa" * 131
    message = b"Test Using Larger Than Block-Size Key - Hash Key First"
    tails, _, pieces = prepare(r, raw_key)
    digest_dump = complete(r, raw_key, None, tails, pieces, 1)
    # Use bytes read from the actual SHA DMA output, not host normalization.
    normalized = digest_dump[:32] + bytes(32)
    tails, _, pieces = next_request(r, ack(r), message, normalized)
    result = complete(r, message, raw_key, tails, pieces, 2, normalized=normalized)
    require(result[:32].hex() ==
            "60e431591ee0b67f0d8a26aacbf5b77f8e0bc6213728c5140546040f0ee37f54",
            "actual SHA-normalized HMAC differs from RFC 4231 case 6")
    return {"raw_key_bytes": len(raw_key), "programmed_key_bytes": len(normalized),
            "normalization_source": "same-device SHA result DMA bytes",
            "normalization_digest_sha256": hashlib.sha256(digest_dump[:32]).hexdigest(),
            "completed_requests": r.state()[-1], "native_setkey_executed": False}


def maximum_scatter(r):
    message = bytes((i * 17 + 3) & 255 for i in range(65536))
    inputs = [(qs.INPUT, 32760), (qs.INPUT + 32760, 32760),
              (qs.INPUT + 65520, 16)]
    outputs = [(qs.OUTPUT, 64), (qs.OUTPUT + 0x1000, 64)]
    tails, _, pieces = prepare(r, message, KEY_BYTES,
                               input_pieces=inputs, output_pieces=outputs)
    complete(r, message, KEY_BYTES, tails, pieces, 1, normalized=KEY_BYTES)
    return {"input_bytes": len(message), "input_descriptors": len(inputs),
            "output_descriptors": len(outputs), "iova_equals_pa": False}


def stale_mask_rejected(r):
    tails, _, pieces = prepare(r, normalized=KEY_BYTES)
    complete(r, MESSAGE, KEY_BYTES, tails, pieces, 1, normalized=KEY_BYTES)
    tails, _, pieces = next_request(r, ack(r), MESSAGE, KEY_BYTES,
                                    indices=range(15))
    before = r.state()
    require(before[MASK_INDEX] == 0x7fff and before[-1] == 1,
            "new HMAC phase reused previous complete key mask")
    r.write(QCE + 0x120, 5)
    qs.no_progress(r, before, pieces)


def rejected_programming(r):
    _, _, pieces = prepare(r)
    program(r, len(MESSAGE), little=False)
    for reg, value, width in (
            (0x300, 0x10201, "l"), (0x300, 0x20241, "l"),
            (0x110, 0, "l"), (0x304, 65537, "l"),
            (0x390, 1, "l"), (KEY, 0x1122334455667788, "q"),
            (KEY + 1, 0x12345678, "l")):
        before = r.state()
        r.write(QCE + reg, value, width)
        qs.no_progress(r, before, pieces)
    r.write(QCE + 0x400, qs.CFG_LE)
    before = r.state()
    r.write(QCE + 0x120, 5, "q")
    qs.no_progress(r, before, pieces)


def immutable_inputs(r):
    before = r.state()
    for path, prop, value in (
            ("/machine", "qce-native-hash-reference", False),
            ("/machine", "qce-sha256-reference-sid", 0x598),
            (PATH, "native-hash-reference", False),
            (PATH, "reference-sid", 0x598)):
        reply = r.raw_monitor("qom-set", {"path": path, "property": prop, "value": value})
        require("error" in reply and r.state() == before,
                "realized QN01 profile/SID was mutable")


def bypass_rejected(r):
    _, _, pieces = prepare(r, normalized=KEY_BYTES)
    r.put(qs.APPS + 0xc00, 1 << 16)  # Actual S2CR BYPASS, never an identity route.
    before = r.state()
    r.write(QCE + 0x120, 5)
    qs.no_progress(r, before, pieces, fault=1)


def dma_fault(r, role):
    hmac_mode = role in ("output-descriptor", "output-payload")
    _, _, pieces = prepare(r, normalized=KEY_BYTES if hmac_mode else None)
    address = {"input-descriptor": qs.IN_FIFO, "output-descriptor": qs.OUT_FIFO,
               "input-payload": qs.INPUT, "output-payload": qs.OUTPUT}[role]
    r.put(qs.TABLE + 0x2000 + (address >> 12) * 8, 0, "q")
    before = r.state()
    r.write(QCE + 0x120, 5)
    qs.no_progress(r, before, pieces, fault=1)
    after = r.state()
    r.write(QCE + 0x120, 5)
    qs.no_progress(r, after, pieces)
    return {"unmapped_role": role, "fault": r.state()[13],
            "completed_requests": r.state()[-1]}


def migration_case(spawn, out, kind):
    label = "migration-" + kind
    source = spawn(label + "-source")
    stream = out / (label + ".migration")
    normalized = None if kind == "prepared-sha" else KEY_BYTES
    try:
        tails, _, pieces = prepare(source, normalized=normalized)
        if kind == "partial-hmac-key":
            program(source, len(MESSAGE), KEY_BYTES, indices=range(9), little=False)
            require(source.state()[MASK_INDEX] == 0x1ff, "wrong partial key fixture")
        elif kind == "completed-hmac":
            complete(source, MESSAGE, KEY_BYTES, tails, pieces, 1, normalized=KEY_BYTES)
        elif kind == "fault":
            source.put(qs.TABLE + 0x2000 + (qs.INPUT >> 12) * 8, 0, "q")
            source.write(QCE + 0x120, 5)
            require(source.state()[13] == 1, "missing source DMA fault")
        before, output = source.state(), qs.output_bytes(source, pieces)
        evidence = qs.save(source, stream)
    finally:
        source.close()
    dest = spawn(label + "-destination", incoming=True)
    try:
        evidence["incoming"] = qs.load(dest, stream)
        require(dest.state() == before and qs.output_bytes(dest, pieces) == output,
                "load changed complete state/key/RAM or replayed DMA")
        if kind == "prepared-sha":
            complete(dest, MESSAGE, None, tails, pieces, 1)
        elif kind == "partial-hmac-key":
            words = struct.unpack(">16I", KEY_BYTES)
            for i in range(9, 16):
                dest.write(QCE + KEY + i * 4, words[i])
            dest.write(QCE + 0x400, qs.CFG_LE)
            complete(dest, MESSAGE, KEY_BYTES, tails, pieces, 1, normalized=KEY_BYTES)
        elif kind == "completed-hmac":
            require(dest.pending(), "migration lost the real pending GIC304 cause")
            dest.write(QCE + 0x120, 5)
            require(dest.state() == before and qs.output_bytes(dest, pieces) == output,
                    "completed request replayed after migration")
            ack(dest)
            require(dest.state()[-1] == 1, "W1C replayed computation")
        else:
            qs.no_progress(dest, before, pieces)
            dest.write(QCE + 0x120, 5)
            qs.no_progress(dest, before, pieces)
        return evidence
    finally:
        dest.close()


def migration_identity(spawn, out, name, source_profile, dest_profile, dest_sid):
    source = spawn(name + "-source", profile=source_profile,
                   sid=None if source_profile == "off" else SID)
    stream = out / (name + ".migration")
    try:
        evidence = qs.save(source, stream)
    finally:
        source.close()
    source_value, dest_value = PROFILES[source_profile], PROFILES[dest_profile]
    if source_profile == dest_profile:
        source_value, dest_value = SID, dest_sid
    diagnostic = re.compile(
        r"error while loading state for instance 0x([0-9a-f]+) of "
        r"device '((?:[^'\r\n]+/)?" + re.escape(TYPE) + r")': "
        rf"{dest_value:x} != {source_value:x}$", re.MULTILINE)
    dest = spawn(name + "-destination", profile=dest_profile,
                 sid=dest_sid, incoming=True)
    try:
        evidence.update(qh.rejected_incoming(dest, stream, diagnostic))
        evidence.update({"expected_destination_value": dest_value,
                         "stream_value": source_value})
        return evidence
    finally:
        dest.close()


def derive_key_subsection(original, state, change):
    """Change only the complete identified QN01 key block in a captured stream."""
    raw = original.read_bytes()
    require(raw[:8] == struct.pack(">II", 0x5145564d, 3) and
            len(state) == 61 and state[1] == PROFILE,
            "not a captured QEMU v3 / QN01 source")
    prefix = bytes((5, len(SUBSECTION))) + SUBSECTION + struct.pack(">I", 1)
    payload = struct.pack(">18I", PROFILE, state[MASK_INDEX],
                          *state[KEY_INDEX:KEY_INDEX + 16])
    child = prefix + payload
    parent = qh.parent_wire(state)
    require(len(parent) == 176 and len(child) == 113 and
            raw.count(parent + child) == 1, "QN01 parent/key payload not unique")
    start = raw.index(parent + child)
    candidates = []
    for size in range(len(TYPE), 256):
        header = start - (14 + size)
        if header < 0 or raw[header] != 4 or raw[header + 5] != size:
            continue
        try:
            name = raw[header + 6:header + 6 + size].decode("ascii")
        except UnicodeDecodeError:
            continue
        if name != TYPE and not name.endswith("/" + TYPE):
            continue
        instance, version = struct.unpack(">II", raw[start - 8:start])
        section_id = struct.unpack(">I", raw[header + 1:header + 5])[0]
        footer_at = start + len(parent) + len(child)
        if version == 1 and raw[footer_at:footer_at + 5] == (
                b"\x7e" + struct.pack(">I", section_id)):
            candidates.append((name, instance, section_id, footer_at))
    require(len(candidates) == 1, "missing exact device FULL/footer framing")
    name, instance, section_id, footer_at = candidates[0]
    if change == "missing":
        replacement = b""
    elif change == "duplicate":
        replacement = child + child
    elif change == "invalid-mask":
        replacement = prefix + struct.pack(">18I", PROFILE, 0x10000,
                                             *state[KEY_INDEX:KEY_INDEX + 16])
    else:
        raise AssertionError("unknown key-subsection fixture")
    position = start + len(parent)
    derived = raw[:position] + replacement + raw[footer_at:]
    require(derived[:position] == raw[:position] and
            derived[position + len(replacement):] == raw[footer_at:],
            "fixture changed unrelated captured bytes")
    return derived, {"change": change, "section": name, "instance": instance,
                     "section_id": section_id, "parent_payload_bytes": 176,
                     "subsection_payload_bytes": 72, "subsection_total_bytes": 113,
                     "diagnostic_fixture_only": True,
                     "original_sha256": hashlib.sha256(raw).hexdigest(),
                     "derived_sha256": hashlib.sha256(derived).hexdigest(),
                     "unchanged_prefix_bytes": position,
                     "unchanged_suffix_bytes": len(raw) - footer_at}


def migration_key(spawn, out, change):
    name = "migration-key-" + change
    source = spawn(name + "-source")
    original, altered = out / (name + "-original.migration"), out / (name + ".migration")
    try:
        # A SHA request also needs QN01's key subsection, with an explicit zero mask.
        prepare(source)
        before = source.state()
        evidence = qs.save(source, original)
    finally:
        source.close()
    data, derivation = derive_key_subsection(original, before, change)
    altered.write_bytes(data)
    require(sha(original) == derivation["original_sha256"], "original stream changed")
    message = (TYPE + ": missing or unexpected migrated QN01 key subsection"
               if change == "missing" else
               TYPE + ": unexpected or invalid QN01 key subsection")
    dest = spawn(name + "-destination", incoming=True)
    try:
        evidence["authored_derivation"] = derivation
        evidence.update(qh.rejected_incoming(dest, altered, re.compile(re.escape(message))))
        return evidence
    finally:
        dest.close()


ADMISSION_CASES = (
    ("missing-shared-sid-rejected", {"sid": None}, "explicit reference-sid"),
    ("outside-dt-shared-sid-rejected", {"sid": 0x42}, "explicit reference-sid"),
    ("sid-while-off-rejected", {"profile": "off", "sid": SID}, "requires enabled-reference"),
    ("qn-with-qs-rejected", {"profile": "qn+qs"}, "mutually exclusive"),
    ("qn-with-qh-rejected", {"profile": "qn+qh"}, "mutually exclusive"),
    ("qn-with-cold-rejected", {"cold": True}, "mutually exclusive"),
    ("qs01-normal-tcg-still-rejected", {"profile": "qs", "accel": "tcg"}, "QTest-only"),
    ("qh01-normal-tcg-still-rejected", {"profile": "qh", "accel": "tcg"}, "QTest-only"),
)
ORDINARY_CASES = (
    ("same-device-sha-hmac-sha-real-dma", same_device_algorithms),
    ("long-key-normalized-by-same-device-sha-dma", long_key_through_dma),
    ("bounded-65536-byte-hmac-scatter-dma", maximum_scatter),
    ("fresh-hmac-mask-required-after-completion", stale_mask_rejected),
    ("unsupported-programming-is-atomic", rejected_programming),
    ("profile-and-shared-sid-immutable", immutable_inputs),
    ("smmu-bypass-does-not-admit-dma", bypass_rejected),
    ("input-descriptor-fault-no-completion", lambda r: dma_fault(r, "input-descriptor")),
    ("output-descriptor-fault-no-completion", lambda r: dma_fault(r, "output-descriptor")),
    ("input-payload-fault-no-completion", lambda r: dma_fault(r, "input-payload")),
    ("output-payload-fault-no-completion", lambda r: dma_fault(r, "output-payload")),
    ("late-output-fault-no-fabricated-completion", qh.late_write_fault),
    ("real-gic304-masks-w1c-peer-retention", qh.irq_masks),
    ("reset-cancels-prepared-and-retains-completed-ram", qh.reset_cancel),
)
MIGRATION_KINDS = ("prepared-sha", "partial-hmac-key", "completed-hmac", "fault")
IDENTITY_CASES = (
    ("migration-off-to-qn", "off", "qn", SID),
    ("migration-qn-to-off", "qn", "off", None),
    ("migration-qs-to-qn", "qs", "qn", SID),
    ("migration-qn-to-qs", "qn", "qs", SID),
    ("migration-qh-to-qn", "qh", "qn", SID),
    ("migration-qn-to-qh", "qn", "qh", SID),
    ("migration-qn-different-sid", "qn", "qn", 0x598),
)
KEY_CASES = ("missing", "duplicate", "invalid-mask")
CHECK_NAMES = (
    ("default-off-no-dma-or-aperture", "normal-tcg-paused-admission-only",
     "qs01-still-rejects-hmac", "qh01-still-rejects-plain-sha") +
    tuple(row[0] for row in ADMISSION_CASES) +
    tuple(row[0] for row in ORDINARY_CASES) +
    tuple("migration-" + kind + "-without-replay" for kind in MIGRATION_KINDS) +
    tuple(row[0] + "-exact-section-rejected" for row in IDENTITY_CASES) +
    tuple("migration-key-" + change + "-rejected" for change in KEY_CASES)
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.qemu, args.out = args.qemu.resolve(), args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    sources = {"test": Path(__file__), "qs01_helpers": Path(qs.__file__),
               "qh01_helpers": Path(qh.__file__),
               "transport": Path(__file__).with_name("qce_bam_test_transport.py")}
    report = {
        "schema": "tb371fc-qce-bam-native-hash-reference-v1",
        "policy": "QN01", "started_utc": datetime.now(timezone.utc).isoformat(),
        "all_passed": False, "expected_checks": len(CHECK_NAMES),
        "checks": [], "migrations": [], "cleanup": None,
        "physical_hardware_tested": False, "normal_guest_tested": False,
        "qcrypto_probe_claimed": False, "icc_dependency_closed": False,
        "cpu_execution_tested": False, "normal_tcg_paused_admission_tested": False,
        "dma_policy": "explicit shared DT-set SID for descriptors and payload; not measured routing",
        "source_identity": {key: sha(path) for key, path in sources.items()},
        "launcher_before": {"bytes": args.qemu.stat().st_size, "sha256": sha(args.qemu)},
        "limits": [
            "Only QTest drives actual MMIO/DMA; normal TCG is admitted at -S only.",
            "QN01 is bounded nonempty first+last, not complete native driver capability.",
            "Long-key preprocessing uses actual SHA DMA output; not a Linux setkey execution.",
            "Real GIC distributor pending; not CPU/EL1 interrupt delivery.",
            "Message-only HMAC count and unused result zeros are reference policies.",
            "Partial output writes are not rolled back after a later DMA failure.",
            "Launcher identity is not automatically the underlying ELF identity."],
    }

    def passed(name, observed=None):
        require(name == CHECK_NAMES[len(report["checks"])], "ordered inventory differs")
        row = {"name": name, "passed": True}
        if observed is not None:
            row["observed"] = observed
        report["checks"].append(row)

    def spawn(name, profile="qn", sid=SID, incoming=False, expect_failure=False,
              accel="qtest", cold=None):
        require(re.fullmatch(r"[a-z0-9-]+", name), "unsafe fixture directory")
        require(profile in (*PROFILES, "qn+qs", "qn+qh"), "unknown fixture profile")
        config = copy(args)
        config.machine = qs.DEFAULT_MACHINE
        if profile in ("qn", "qn+qs", "qn+qh"):
            config.machine += ",qce-native-hash-reference=on"
        if profile in ("qs", "qn+qs"):
            config.machine += ",qce-sha256-reference=on"
        if profile in ("qh", "qn+qh"):
            config.machine += ",qce-hmac-sha256-reference=on"
        if sid is not None:
            config.machine += f",qce-sha256-reference-sid={sid:#x}"
        return NativeRig(config, args.out / name, reference=cold, incoming=incoming,
                         expect_realize_failure=expect_failure, accel=accel)

    try:
        require(len(CHECK_NAMES) == len(set(CHECK_NAMES)), "duplicate check names")
        off = spawn("default-off", profile="off", sid=None)
        try:
            before = off.state()
            require(before[:4] == (ABI, 0, 0xffffffff, 0x05030001) and
                    not any(before[4:]), "default-off state changed")
            off.write_ram(qs.PA, qs.SENTINEL)
            off.write(QCE + KEY, 1)
            off.write(QCE + 0x120, 5)
            require(off.state() == before and off.read_ram(qs.PA, 128) == qs.SENTINEL
                    and not off.pending(), "off state performed work")
            require(TYPE not in off.monitor("human-monitor-command",
                    {"command-line": "info mtree"}), "off aperture enabled")
            passed(CHECK_NAMES[0])
        finally:
            off.close()
        tcg = spawn("tcg-paused", accel="tcg")
        try:
            status = tcg.monitor("query-status")
            state = tcg.state()
            require(status["running"] is False and
                    state[:4] == (ABI, PROFILE, SID, 0x05030001) and
                    not any(state[4:]) and
                    tcg.count["cont"] == tcg.count["memory"] == tcg.count["qtest"] == 0,
                    "normal TCG admission ran CPU or accessed guest memory")
            report["normal_tcg_paused_admission_tested"] = True
            passed(CHECK_NAMES[1], {"running": False, "cpu_execution_tested": False})
        finally:
            tcg.close()
        old = spawn("qs01-kept", profile="qs")
        try:
            tails, _, pieces = qs.request(old)
            old.write(QCE + 0x400, qs.CFG_BE)
            for reg, value in ((KEY, 1), (0x300, qh.AUTH)):
                before = old.state()
                old.write(QCE + reg, value)
                qs.no_progress(old, before, pieces)
            qs.program(old, len(qs.MESSAGE))
            qs.successful(old, qs.MESSAGE, tails, pieces, 1)
            require(old.pending(), "old QS01 lost GIC304")
            passed(CHECK_NAMES[2])
        finally:
            old.close()
        old = spawn("qh01-kept", profile="qh")
        try:
            tails, _, pieces = qh.request(old)
            qh.program(old, len(qh.MESSAGE), little=False)
            before = old.state()
            old.write(QCE + 0x300, qs.AUTH)
            qs.no_progress(old, before, pieces)
            old.write(QCE + 0x400, qs.CFG_LE)
            qh.successful(old, qh.MESSAGE, qh.KEY_BYTES, tails, pieces)
            require(old.pending(), "old QH01 lost GIC304")
            passed(CHECK_NAMES[3])
        finally:
            old.close()
        for name, options, diagnostic in ADMISSION_CASES:
            rig = spawn(name, expect_failure=True, **options)
            try:
                require(diagnostic in rig.stderr(), "unrelated realization failure")
                passed(name)
            finally:
                rig.close()
        for name, function in ORDINARY_CASES:
            rig = spawn(name)
            try:
                passed(name, function(rig))
            finally:
                rig.close()
        for kind in MIGRATION_KINDS:
            name = "migration-" + kind + "-without-replay"
            evidence = migration_case(spawn, args.out, kind)
            report["migrations"].append({"name": name, **evidence})
            passed(name)
        for name, source_profile, dest_profile, sid in IDENTITY_CASES:
            evidence = migration_identity(spawn, args.out, name,
                                          source_profile, dest_profile, sid)
            report["migrations"].append({"name": name, **evidence})
            passed(name + "-exact-section-rejected")
        for change in KEY_CASES:
            evidence = migration_key(spawn, args.out, change)
            name = "migration-key-" + change + "-rejected"
            report["migrations"].append({"name": name, **evidence})
            passed(name)
        report["cleanup"] = verify_cleanup(args.out)
        report["launcher_after"] = {"bytes": args.qemu.stat().st_size,
                                    "sha256": sha(args.qemu)}
        report["source_identity_after"] = {key: sha(path) for key, path in sources.items()}
        require(report["launcher_after"] == report["launcher_before"] and
                report["source_identity_after"] == report["source_identity"],
                "launcher/test sources changed")
        require([row["name"] for row in report["checks"]] == list(CHECK_NAMES) and
                all(row["passed"] is True for row in report["checks"]),
                "incomplete check inventory")
        expected_children = (4 + len(ADMISSION_CASES) + len(ORDINARY_CASES) +
                             2 * (len(MIGRATION_KINDS) + len(IDENTITY_CASES) +
                                  len(KEY_CASES)))
        expected_failures = len(ADMISSION_CASES) + len(IDENTITY_CASES) + len(KEY_CASES)
        require(len(report["cleanup"]) == expected_children and
                sum(row["exit_code"] == 1 for row in report["cleanup"]) == expected_failures,
                "owned process inventory differs")
        report["all_passed"] = True
    except BaseException as exc:
        report["error"] = {"type": type(exc).__name__, "message": str(exc)}
        traceback.print_exc()
        try:
            report["cleanup"] = verify_cleanup(args.out)
        except BaseException as cleanup_error:
            report["cleanup_error"] = {"type": type(cleanup_error).__name__,
                                       "message": str(cleanup_error)}
    finally:
        report["finished_utc"] = datetime.now(timezone.utc).isoformat()
        put_json(args.out / "qce-bam-native-hash.json", report)
    print(json.dumps({"schema": report["schema"], "policy": "QN01",
                      "all_passed": report["all_passed"], "checks": len(report["checks"]),
                      "physical_hardware_tested": False, "normal_guest_tested": False,
                      "qcrypto_probe_claimed": False, "icc_dependency_closed": False,
                      "report_sha256": sha(args.out / "qce-bam-native-hash.json")},
                     sort_keys=True))
    return 0 if report["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
