#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Exercise source-bounded ICE diagnostics through actual QEMU MMIO.

Only the fixed vendor dump words and legal test-bus selectors are accepted.
Inactive analog/debug observations are explicit zero; functional IRQ mask,
advanced control and the finite software BIST retain their real model state.
No device key, physical debug producer or Android boot success is claimed.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import struct
import tempfile
import time
import traceback

from test_geni_migration import wait_migration
from test_gpucc_sm8250 import file_channels
from test_ufs_idle_retention import (
    IdleRig, Suite, initialize, enter, gate, collapse, restore_power_clocks,
    TYPE, GDSC, BCR, RETAIN_FF, COLLAPSE,
)
from test_ufs_migration import section_body
from test_ufs_sm8250 import Rig, HCI, GCC, sha

if not __debug__:
    raise SystemExit("Acceptance requires assertions; do not use -O.")

ICE, ICE_CLOCK = 0x1d90000, GCC + 0x77064
CONTROL, DATA, ADV, BUSY = 0x1010, 0x1014, 0x0d807100, 0xf0000000
SELECT = 0xd00f0001
SUBSECTION = TYPE + "/ice-debug"
PIN = "9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1"
SOURCES = [
    {"path": "drivers/soc/qcom/crypto-qti-common.c",
     "blob": "51a4a9beb10c1c1e8e9ab7b8d0fe87cef098b49b",
     "functions": ["crypto_qti_debug", "ice_dump_test_bus"]},
    {"path": "drivers/soc/qcom/crypto-qti-ice-regs.h",
     "blob": "38e5c3543c016aad6f8554b0ede02fd8669990f9"},
]
DUMP_REGISTERS = (
    ("ICE_REGS_CONTROL", 0x0),
    ("ICE_REGS_RESET", 0x4),
    ("ICE_REGS_VERSION", 0x8),
    ("ICE_REGS_FUSE_SETTING", 0x10),
    ("ICE_REGS_PARAMETERS_1", 0x14),
    ("ICE_REGS_PARAMETERS_2", 0x18),
    ("ICE_REGS_PARAMETERS_3", 0x1c),
    ("ICE_REGS_PARAMETERS_4", 0x20),
    ("ICE_REGS_PARAMETERS_5", 0x24),
    ("ICE_REGS_NON_SEC_IRQ_STTS", 0x40),
    ("ICE_REGS_NON_SEC_IRQ_MASK", 0x44),
    ("ICE_REGS_NON_SEC_IRQ_CLR", 0x48),
    ("ICE_INVALID_CCFG_ERR_STTS", 0x30),
    ("ICE_REGS_BIST_STATUS", 0x70),
    ("ICE_REGS_BYPASS_STATUS", 0x74),
    ("ICE_REGS_ADVANCED_CONTROL", 0x1000),
    ("ICE_REGS_ENDIAN_SWAP", 0x1004),
    ("ICE_REGS_STREAM1_ERROR_SYNDROME1", 0x50),
    ("ICE_REGS_STREAM1_ERROR_SYNDROME2", 0x54),
    ("ICE_REGS_STREAM2_ERROR_SYNDROME1", 0x58),
    ("ICE_REGS_STREAM2_ERROR_SYNDROME2", 0x5c),
    ("ICE_REGS_STREAM1_COUNTERS1", 0x1100),
    ("ICE_REGS_STREAM1_COUNTERS2", 0x1104),
    ("ICE_REGS_STREAM1_COUNTERS3", 0x1108),
    ("ICE_REGS_STREAM1_COUNTERS4", 0x110c),
    ("ICE_REGS_STREAM2_COUNTERS1", 0x1200),
    ("ICE_REGS_STREAM2_COUNTERS2", 0x1204),
    ("ICE_REGS_STREAM2_COUNTERS3", 0x1208),
    ("ICE_REGS_STREAM2_COUNTERS4", 0x120c),
    ("ICE_REGS_STREAM1_COUNTERS5_MSB", 0x1110),
    ("ICE_REGS_STREAM1_COUNTERS5_LSB", 0x1114),
    ("ICE_REGS_STREAM1_COUNTERS6_MSB", 0x1118),
    ("ICE_REGS_STREAM1_COUNTERS6_LSB", 0x111c),
    ("ICE_REGS_STREAM1_COUNTERS7_MSB", 0x1120),
    ("ICE_REGS_STREAM1_COUNTERS7_LSB", 0x1124),
    ("ICE_REGS_STREAM1_COUNTERS8_MSB", 0x1128),
    ("ICE_REGS_STREAM1_COUNTERS8_LSB", 0x112c),
    ("ICE_REGS_STREAM1_COUNTERS9_MSB", 0x1130),
    ("ICE_REGS_STREAM1_COUNTERS9_LSB", 0x1134),
    ("ICE_REGS_STREAM2_COUNTERS5_MSB", 0x1210),
    ("ICE_REGS_STREAM2_COUNTERS5_LSB", 0x1214),
    ("ICE_REGS_STREAM2_COUNTERS6_MSB", 0x1218),
    ("ICE_REGS_STREAM2_COUNTERS6_LSB", 0x121c),
    ("ICE_REGS_STREAM2_COUNTERS7_MSB", 0x1220),
    ("ICE_REGS_STREAM2_COUNTERS7_LSB", 0x1224),
    ("ICE_REGS_STREAM2_COUNTERS8_MSB", 0x1228),
    ("ICE_REGS_STREAM2_COUNTERS8_LSB", 0x122c),
    ("ICE_REGS_STREAM2_COUNTERS9_MSB", 0x1230),
    ("ICE_REGS_STREAM2_COUNTERS9_LSB", 0x1234),
)

SELECTORS = tuple((bus << 28) | 1 for bus in range(16) if bus != 0xd) + tuple(
    0xd0000001 | (stream << 16) for stream in range(16))
assert len(DUMP_REGISTERS) == 49 and len(set(SELECTORS)) == 31


def write_json(path, value):
    Path(path).write_text(json.dumps(value, indent=2) + "\n")


class DebugRig(IdleRig):
    def __init__(self, qemu, directory, *, disk, incoming=False, crypto=True):
        self.artifacts = directory
        self.clock_ns = 0
        self.qtlog = (directory / "qtest.jsonl").open("w")
        self.qmplog = (directory / "qmp.jsonl").open("w")
        self.runtime = tempfile.TemporaryDirectory(prefix="icedbg-")
        self.closed = False
        self.crypto = crypto
        Rig.__init__(self, qemu, Path(self.runtime.name), disk=disk,
                     incoming=incoming, autostart=False,
                     extra_args=("-machine", "ufs-qref-handoff=off",
                                 "-machine", "ufs-crypto-reference=" + ("on" if crypto else "off")))
        if not incoming:
            self.monitor("cont")

    def log_text(self):
        return (Path(self.runtime.name) / "qemu.stderr").read_text(errors="replace")


class DebugSuite(Suite):
    def new(self, name, *, incoming=False, disk=None, crypto=True):
        directory = self.args.out / name
        directory.mkdir()
        if disk is None:
            disk = directory / "disk.raw"
            with disk.open("xb") as f:
                f.truncate(64 * 1024 * 1024)
        r = DebugRig(self.args.qemu, directory, disk=disk, incoming=incoming, crypto=crypto)
        self.rigs.append(r)
        return r


def functional(r):
    return {hex(off): r.r(ICE + off) for off in (8, 0x10, 0x40, 0x44, 0x70, 0x1000)}


def dump(r):
    return {name: {"offset": off, "value": r.r(ICE + off)} for name, off in DUMP_REGISTERS}


def dump_matches(values, *, mask=0x44, adv=0, bist=BUSY):
    live = {8: 0x03020000, 0x10: 0, 0x40: 0, 0x44: mask, 0x70: bist, 0x1000: adv}
    return all(row["value"] == live.get(row["offset"], 0) for row in values.values())


def diagnostics_and_lifecycle(s):
    r = s.new("diagnostics")
    initialize(r)
    log_start = len(r.log_text())
    values = dump(r)
    delta = r.log_text()[log_start:]
    s.good(dump_matches(values) and "sm8250-ufs-ice: unsupported read" not in delta,
           "all_49_source_dump_words_are_supported_with_explicit_reference_values",
           values)
    r.w(ICE + 0x44, 0x40)
    r.w(ICE + 0x1000, ADV)
    r.step(100000)
    s.good(dump_matches(dump(r), mask=0x40, adv=ADV) and r.r(ICE + 0x70) == BUSY,
           "diagnostic_reads_preserve_real_IRQ_mask_ADV_and_unqualified_BIST")
    expected = functional(r)
    observed = []
    for selector in SELECTORS:
        r.w(ICE + CONTROL, selector)
        actual, data = r.r(ICE + CONTROL), r.r(ICE + DATA)
        observed.append({"selector": selector, "readback": actual, "data": data})
        assert actual == selector and data == 0 and functional(r) == expected
    s.good(len(observed) == 31, "all_31_vendor_bus_and_stream_selectors_keep_real_state",
           observed)
    r.w(ICE + CONTROL, 0)
    s.good(r.r(ICE + CONTROL) == 0 and r.r(ICE + DATA) == 0,
           "zero_selector_disables_the_debug_mux_without_fabricated_data")
    r.w(ICE + CONTROL, SELECT)
    invalid = (2, 0x10000000, 0xd0000000, 0x10010001, 0xd0100001,
               0x01000001, 0xf0010001, 0xffffffff)
    for value in invalid:
        r.w(ICE + CONTROL, value)
        assert r.r(ICE + CONTROL) == SELECT
    log = r.log_text()
    s.good(all(("unsupported test bus control 0x%x" % x) in log for x in invalid) and
           functional(r) == expected,
           "reserved_bits_disabled_nonzero_and_wrong_stream_selectors_are_rejected",
           {"values": list(invalid)})
    readonly = [off for _, off in DUMP_REGISTERS if off not in (0x44, 0x1000)] + [DATA]
    for off in readonly:
        r.w(ICE + off, 0xffffffff)
    s.good(dump_matches(dump(r), mask=0x40, adv=ADV) and
           r.r(ICE + CONTROL) == SELECT and r.r(ICE + DATA) == 0,
           "all_read_only_dump_words_and_test_data_resist_writes")
    unknown = (0xc, 0x28, 0x34, 0x3c, 0x4c, 0x60, 0x1008,
               0x100c, 0x1018, 0x10fc, 0x1138, 0x11fc, 0x1238)
    for off in unknown:
        r.r(ICE + off)
        r.w(ICE + off, 0x5a)
    log = r.log_text()
    s.good(all(("unsupported read 0x%x" % x) in log and
               ("unsupported write 0x%x" % x) in log for x in unknown) and
           functional(r) == expected and r.r(ICE + CONTROL) == SELECT,
           "neighbouring_unknown_words_remain_sparse_and_do_not_mutate_state",
           {"offsets": list(unknown)})
    widths = []
    for suffix, address in (("b", ICE + CONTROL), ("w", ICE + CONTROL),
                            ("l", ICE + CONTROL + 1)):
        r.command(f"write{suffix} {address:#x} 0")
        observed_read = int(r.command(f"read{suffix} {address:#x}")[0], 0)
        widths.append({"operation": suffix, "offset": address - ICE,
                       "read_value": observed_read})
        assert r.r(ICE + CONTROL) == SELECT
    s.good(functional(r) == expected,
           "byte_halfword_and_unaligned_word_requests_preserve_selector_and_live_state",
           widths)
    # QTest uses address_space_{read,write} buffers and discards MemTxResult.
    # An 8-byte buffer may split into legal 4-byte bus operations; no whole-
    # buffer rejection claim is made from that interface.
    s.report["memtx_result_observed"] = False
    s.report["whole_8_byte_request_rejection_claimed"] = False
    r.w(ICE_CLOCK, 1)
    r.step(49999)
    s.good(r.r(ICE + 0x70) == BUSY, "diagnostics_do_not_complete_BIST_before_its_deadline")
    r.step(1)
    s.good(r.r(ICE + 0x70) == 0 and
           dump_matches(dump(r), mask=0x40, adv=ADV, bist=0),
           "completed_real_software_BIST_is_visible_in_the_full_dump")
    r.w(HCI + 0x34, 0)
    s.good(r.r(ICE + CONTROL) == SELECT and r.r(ICE + 0x1000) == ADV,
           "HCE_zero_preserves_the_separate_ICE_debug_and_ADV_domain")
    r.w(BCR, 1)
    r.w(BCR, 0)
    initialize(r)
    s.good(r.r(ICE + CONTROL) == 0 and r.r(ICE + 0x1000) == 0,
           "GCC_BCR_clears_ICE_debug_selector")
    r.w(ICE + CONTROL, SELECT)
    r.w(GDSC, COLLAPSE)
    r.step(3000)
    initialize(r)
    s.good(r.r(ICE + CONTROL) == 0, "cold_power_loss_clears_ICE_debug_selector")
    r.w(ICE + CONTROL, SELECT)
    r.monitor("system_reset")
    initialize(r)
    s.good(r.r(ICE + CONTROL) == 0 and r.r(ICE + DATA) == 0,
           "machine_reset_clears_selector_and_keeps_uninstrumented_data_zero")
    s.finish(r)


def stream_info(path, *, selector=None):
    data = path.read_bytes()
    body = section_body(data, TYPE)
    # The known full-section header has a 1-byte name length, name, instance
    # and version. Identify its actual section id, then its unique footer.
    end = body - 8
    starts = []
    for length in range(len(TYPE), min(end, 255) + 1):
        begin = end - length
        name = data[begin:end]
        if begin >= 6 and data[begin - 1] == length and data[begin - 6] in (1, 4) and (
                name == TYPE.encode() or name.endswith(b"/" + TYPE.encode())) and all(
                32 <= b < 127 for b in name):
            starts.append(begin - 6)
    assert len(starts) == 1
    section_id = data[starts[0] + 1:starts[0] + 5]
    footer_bytes = b"\x7e" + section_id
    footers, cursor = [], body
    while (cursor := data.find(footer_bytes, cursor)) >= 0:
        footers.append(cursor)
        cursor += len(footer_bytes)
    assert len(footers) == 1, footers
    footer = footers[0]
    name = SUBSECTION.encode()
    header = bytes([5, len(name)]) + name + struct.pack(">I", 1)
    locations, cursor = [], body
    while (cursor := data.find(header, cursor, footer)) >= 0:
        locations.append(cursor)
        cursor += len(header)
    if selector is None:
        assert locations == []
        subsection = None
    else:
        assert len(locations) == 1
        offset = locations[0]
        payload = offset + len(header)
        assert payload + 4 == footer
        assert struct.unpack_from(">I", data, payload)[0] == selector
        subsection = {"header_offset": offset, "payload_offset": payload,
                      "payload_bytes": 4, "selector": selector}
    return {"body_offset": body, "footer_offset": footer, "subsection": subsection,
            "sha256": sha(path), "bytes": len(data)}


def save(s, r, name, *, selector=None):
    r.monitor("stop")
    path = s.args.out / (name + ".migration")
    r.monitor("migrate", file_channels(path))
    state = wait_migration(r)
    assert state["status"] == "completed"
    info = stream_info(path, selector=selector)
    record = {"name": name, "source_status": "completed", "stream_sha256": sha(path),
              "clock_ns": r.clock_ns, "link": r.link(), "periods": r.periods(),
              "wire": info, "disk_sha256": sha(r.disk), "crypto": r.crypto}
    s.report["streams"].append(record)
    disk = r.disk
    s.finish(r)
    return path, disk, record


def load(s, path, disk, record, name):
    r = s.new(name, disk=disk, incoming=True, crypto=record["crypto"])
    r.set_clock(record["clock_ns"])
    r.monitor("migrate-incoming", file_channels(path))
    state = wait_migration(r)
    assert state["status"] == "completed" and not r.monitor("query-status")["running"]
    assert r.link() == record["link"] and r.periods() == record["periods"]
    s.report["migrations"].append({"name": name, "target_status": "completed",
                                  "stream_sha256": sha(path), "stream_modified": False})
    r.monitor("cont")
    return r


def reject(s, name, path, disk, *, crypto=True):
    r = s.new("reject-" + name, disk=disk, incoming=True, crypto=crypto)
    try:
        r.monitor("migrate-incoming", file_channels(path))
    except (ValueError, OSError, RuntimeError, AssertionError):
        pass
    code = r.p.wait(timeout=20)
    for _ in range(256):
        line = r.m.readline()
        if not line:
            break
        message = json.loads(line)
        if "event" in message:
            r.events.append(message)
    else:
        raise AssertionError("incoming QMP did not reach EOF")
    log = r.log_text()
    s.good(code == 1 and "invalid ICE debug subsection" in log and
           "error while loading state" in log and
           not any(event.get("event") == "RESUME" for event in r.events),
           "migration_rejects_" + name,
           {"destination_exit": code, "stream_sha256": sha(path)})
    s.report["rejections"].append({"name": name, "stream_sha256": sha(path),
                                  "destination_exit": code, "resumed": False})
    s.finish(r, expected=1)


def migration(s):
    r = s.new("retained-source")
    initialize(r)
    r.w(ICE + CONTROL, SELECT)
    r.w(ICE + 0x44, 0x40)
    r.w(ICE + 0x1000, ADV)
    r.w(ICE_CLOCK, 1)
    r.step(50000)
    assert r.r(ICE + 0x70) == 0
    enter(r)
    gate(r)
    collapse(r)
    assert r.link() == "hibern8"
    path, disk, record = save(s, r, "retained-debug", selector=SELECT)
    sub = record["wire"]["subsection"]
    s.good(sub["payload_bytes"] == 4,
           "nonzero_selector_uses_exact_optional_four_byte_subsection")
    target = load(s, path, disk, record, "retained-target")
    restore_power_clocks(target)
    target.step(10000)
    s.good(target.r(ICE + CONTROL) == SELECT and target.r(ICE + DATA) == 0 and
           target.r(ICE + 0x1000) == ADV and target.r(ICE + 0x44) == 0x40 and
           target.r(ICE + 0x70) == 0,
           "retained_off_migration_restores_selector_and_real_ICE_state")
    s.good(target.uic(0x18)[0] == 0 and target.nop()["ocs"] == 0,
           "restored_debug_selector_does_not_block_real_H8_exit_and_NOP_DMA")
    target.w(ICE + CONTROL, 0)
    zero_path, zero_disk, zero_record = save(s, target, "zero-selector")
    s.good(zero_record["wire"]["subsection"] is None,
           "zero_selector_keeps_the_existing_wire_without_debug_subsection")
    target = load(s, zero_path, zero_disk, zero_record, "zero-target")
    s.good(target.r(ICE + CONTROL) == 0 and target.r(ICE + DATA) == 0,
           "ordinary_stream_restores_the_zero_debug_selector")
    s.finish(target)
    s.good(sha(disk) == record["disk_sha256"],
           "diagnostic_migration_does_not_modify_synthetic_media")

    off = s.new("crypto-off-source", crypto=False)
    initialize(off)
    off.w(ICE + CONTROL, SELECT)
    unavailable = {"selector": off.r(ICE + CONTROL), "version": off.r(ICE + 8),
                   "fuse": off.r(ICE + 0x10), "bist": off.r(ICE + 0x70),
                   "HCI_CAP_CS": bool(off.r(HCI) & (1 << 28))}
    # The board's existing off profile reports unsupported major 255,
    # unavailable fuse and busy BIST; it is not a zero-filled aperture.
    s.good(unavailable == {"selector": 0, "version": 0xff000000, "fuse": 1,
                           "bist": BUSY, "HCI_CAP_CS": False} and
           "tb371fc-ice: read-only unsupported crypto profile, write offset=0x1010"
           in off.log_text(),
           "default_crypto_off_keeps_explicit_unavailable_identity_and_no_debug_mux",
           unavailable)
    off_path, off_disk, off_record = save(s, off, "crypto-off")
    original = path.read_bytes()
    start, payload = sub["header_offset"], sub["payload_offset"]
    end = payload + 4
    assert end == record["wire"]["footer_offset"]
    extensions = []
    for name, bad_value in (("zero-debug-payload", 0), ("reserved-selector-bit", 3),
                            ("stream-on-wrong-bus", 0x10010001)):
        changed = bytearray(original)
        struct.pack_into(">I", changed, payload, bad_value)
        extensions.append((name, changed, disk, True))
    extensions.append(("duplicate-debug", original[:end] + original[start:end] +
                       original[end:], disk, True))
    raw_off = off_path.read_bytes()
    off_footer = off_record["wire"]["footer_offset"]
    extensions.append(("debug-on-crypto-off", raw_off[:off_footer] + original[start:end] +
                       raw_off[off_footer:], off_disk, False))
    for name, data, image, crypto in extensions:
        changed = s.args.out / (name + ".migration")
        assert not changed.exists()
        changed.write_bytes(data)
        reject(s, name, changed, image, crypto=crypto)
    s.good(sha(path) == record["stream_sha256"],
           "original_selected_stream_remains_unchanged_after_rejection_tests")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    args.qemu, args.out = args.qemu.resolve(), args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    report = {"schema_version": 1, "suite": "ICE bounded diagnostic MMIO and migration",
              "scope": __doc__, "qemu_sha256": sha(args.qemu), "test_sha256": sha(__file__),
              "helper_sha256": {name: sha(Path(__file__).with_name(name)) for name in
                               ("test_ufs_idle_retention.py", "test_ufs_sm8250.py",
                                "test_ufs_migration.py", "test_geni_migration.py",
                                "test_gpucc_sm8250.py")},
              "vendor_commit": PIN, "sources": SOURCES, "private_inputs_used": False,
              "device_keys_used": False, "forced_ready_used": False,
              "checks": [], "processes": [], "streams": [], "migrations": [],
              "rejections": [], "passed": False}
    suite = DebugSuite(args, report)
    started = time.monotonic()
    try:
        diagnostics_and_lifecycle(suite)
        migration(suite)
        report["qemu_unchanged"] = sha(args.qemu) == report["qemu_sha256"]
        report["test_unchanged"] = sha(__file__) == report["test_sha256"]
        assert report["qemu_unchanged"] and report["test_unchanged"]
        report["passed"] = True
    except BaseException:
        report["error"] = traceback.format_exc()
    finally:
        suite.cleanup()
        report["check_count"] = len(report["checks"])
        report["elapsed_seconds"] = time.monotonic() - started
        write_json(args.out / "result.json", report)
        print(json.dumps({k: report.get(k) for k in
                          ("passed", "check_count", "elapsed_seconds", "error")}, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

