#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Actual QTest coverage for the native SE4 compatibility alias and GI22.

Reuses the established transport and independent empty-bus register contract.
The extra controller has no attached slave, successful transfer or DMA payload.
"""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import traceback

from geni_i2c_test_contract import (
    INSTANCES, LEGACY_INSTANCES, GETTERS, PROFILE_ID, LEGACY_PROFILE_ID,
    TYPE, WINDOW_BYTES, FW_REVISION,
    FIFO_WORDS, FIFO_WORD_BITS, IOS_IDLE, VMSTATE_BYTES, REGISTER_ORDER,
    REGISTER_MASKS, cold_operations, command_value, register_values,
    M_CMD, M_STATUS, M_CLEAR, TX_LEN, TX_FIFO, DMA_MODE, DMA_TX_PTR_L,
    DMA_TX_LEN, DMA_TX_RESET, DMA_TX_STATUS, DMA_RESET_DONE, NACK, DONE,
    FW_MAIN, CLEAR_ALL,
)
from geni_i2c_test_transport import I2CRig, file_channels, put_json, sha, verify_i2c_cleanup
from test_geni_i2c_sm8250 import strict_leaves, device_diagnostics, core_diagnostics

if not __debug__:
    raise SystemExit("Run this acceptance without Python -O.")

HISTORICAL_GI41 = 0x47493431
LEGACY_IDS = tuple(row[0] for row in LEGACY_INSTANCES)
assert INSTANCES[-1] == (4, 0x990000, 605, 0, 95, 0x52008, 1 << 14)
BASE, VOTE, SE, M_AHB, S_AHB = 0x990000, 0x152008, 1 << 14, 1 << 6, 1 << 7
BCR = 0x117000
PERIOD = 1_000_000_000 << 32
MACHINE = "tb371fc,ufs-enabled=off,gcc-boot-configured=off"


def path(number):
    assert number in LEGACY_IDS + (4,)
    return "/machine/geni-i2c-se" + str(number)


class NativeRig(I2CRig):
    def __init__(self, args, directory, *, native=False, enabled=True,
                 incoming=False, hs=False):
        cloned = copy.copy(args)
        cloned.machine = args.machine + (",geni-i2c-native-se4=on" if native else "")
        self.native = native
        super().__init__(cloned, directory, enabled=enabled, incoming=incoming, hs=hs)

    def qt(self, command):
        fields = command.split()
        if fields[0] in ("readb", "readw", "readl", "readq", "read",
                         "writeb", "writew", "writel", "writeq", "write"):
            address = int(fields[1], 0)
            if BASE <= address < BASE + WINDOW_BYTES:
                self.count["device_mmio"] += 1
        return super().qt(command)

    def qom(self, number, prop):
        return self.monitor("qom-get", {"path": path(number), "property": prop})

    def intercept(self, number):
        assert not self.intercepted
        self.qt("irq_intercept_out " + path(number) + " sysbus-irq")
        self.intercepted = True
        self.intercepted_instance = number

    def read_abs(self, address):
        return int(self.qt(f"readl {address:#x}")[0], 0)

    def write_abs(self, address, value):
        self.qt(f"writel {address:#x} {value:#x}")

    def read_extra(self, offset):
        return self.read_abs(BASE + offset)

    def write_extra(self, offset, value):
        self.write_abs(BASE + offset, value)

    def gate(self, mask, enable):
        old = self.read_abs(VOTE)
        self.write_abs(VOTE, old | mask if enable else old & ~mask)


def rows(r):
    return INSTANCES if r.enabled else LEGACY_INSTANCES


def world(r):
    result = {}
    for number, base, spi, wrapper, *_ in rows(r):
        value = {key: r.qom(number, key) for key in GETTERS}
        assert value["reference-identity"] == (PROFILE_ID if r.enabled else LEGACY_PROFILE_ID)
        profile = "empty-bus-v2"
        assert value["profile"] == (profile if r.enabled else "disabled")
        assert value["instance-id"] == value["instance-id-readonly"] == number
        assert (value["physical-base"], value["window-bytes"],
                value["interrupt-spi"], value["wrapper-index"]) == (base, WINDOW_BYTES, spi, wrapper)
        assert value["main-fw-revision"] == value["secondary-fw-revision"] == FW_REVISION
        assert value["fifo-words"] == FIFO_WORDS and value["fifo-word-bits"] == FIFO_WORD_BITS
        assert value["vmstate-bytes"] == 305 and value["profile-wire-bytes"] == 64
        assert all(value[key] == 0 for key in (
            "attached-slaves", "tx-payload-bytes", "rx-payload-bytes",
            "dma-read-bytes", "dma-write-bytes"))
        assert not value["physical-state-captured"] and not value["firmware-executed"]
        values = register_values(value)
        assert all(not (values[o] & ~mask) for o, mask in zip(REGISTER_ORDER, REGISTER_MASKS))
        result[str(number)] = value
    return result


def mapping(r):
    tree = r.monitor("human-monitor-command", {"command-line": "info mtree -f"})
    (r.directory / "mtree.txt").write_text(tree)
    leaves = strict_leaves(tree)
    actual = [x for x in leaves if x[2] == TYPE]
    expected = [(base, base + WINDOW_BYTES - 1, TYPE) for _, base, *_ in rows(r)] if r.enabled else []
    assert sorted(actual) == sorted(expected), (actual, expected)
    children = r.monitor("qom-list", {"path": "/machine"})
    names = {item["name"] for item in children if item["name"].startswith("geni-i2c-se")}
    assert names == {"geni-i2c-se" + str(row[0]) for row in rows(r)}
    assert [x for x in leaves if x[0] <= BASE <= x[1]] == (
        [(BASE, BASE + WINDOW_BYTES - 1, TYPE)] if r.enabled else [])
    return actual


def initialize_extra(r):
    assert r.enabled
    r.gate(SE | M_AHB | S_AHB, True)
    assert r.qom(4, "se-clock-period") == PERIOD // 19_200_000
    assert r.qom(4, "m-ahb-clock-period") == r.qom(4, "s-ahb-clock-period") == PERIOD // 100_000_000
    before = r.stderr()
    for op in cold_operations():
        answer = r.qt(op.command(BASE))
        if op.direction == "read":
            assert len(answer) == 1 and int(answer[0], 0) == op.value, (op, answer)
    assert r.stderr() == before
    assert r.read_extra(FW_MAIN) == 0x300


def reject_access(r, command, expected_reason):
    before = world(r)
    old = device_diagnostics(r.stderr())
    r.qt(command)
    assert world(r) == before
    added = device_diagnostics(r.stderr())[len(old):]
    assert len(added) == 1 and "instance=4 " in added[0] and expected_reason in added[0], added


def unmapped(r, address):
    before, old = world(r), r.stderr()
    command = f"readl {address:#x}"
    r.qt(command)
    assert world(r) == before
    assert device_diagnostics(r.stderr()) == device_diagnostics(old)
    added = core_diagnostics(r.stderr())[len(core_diagnostics(old)):]
    assert added == [("read", address, 4, "(null)", "rejected")], added
    return {"command": command, "actual_core_rejection": added, "state_unchanged": True}


def original_case(r):
    mapped, observed = mapping(r), world(r)
    assert len(mapped) == 10 and observed["4"]["reference-identity"] == PROFILE_ID
    return {"mapping": mapped, "world": observed,
            "enabled_without_alias_already_includes_se4": True}


def controller_case(r):
    mapped = mapping(r)
    assert len(mapped) == 10
    r.start_qtest()
    initialize_extra(r)
    r.intercept(4)
    r.write_extra(TX_LEN, 4)
    r.write_extra(TX_FIFO, 0x44332211)
    r.write_extra(M_CMD, command_value(1, 0x28))
    assert r.read_extra(M_STATUS) == NACK and not r.read_extra(M_STATUS) & DONE
    r.check_irq(True)
    pending = r.read_extra(M_STATUS)
    r.gate(SE, False)
    r.check_irq(False)
    assert r.read_extra(M_STATUS) == pending
    r.gate(SE, True)
    r.check_irq(True)
    for mask, field in ((M_AHB, "m-ahb-clock-period"), (S_AHB, "s-ahb-clock-period")):
        r.gate(mask, False)
        assert r.qom(4, field) == 0
        r.check_irq(False)
        reject_access(r, f"writel {BASE + TX_LEN:#x} 0x55", "bus-unavailable")
        r.gate(mask, True)
        assert r.read_extra(M_STATUS) == pending
        r.check_irq(True)
    for command, reason in (
        (f"readb {BASE + FW_MAIN:#x}", "access-shape"),
        (f"readq {BASE + FW_MAIN:#x}", "access-shape"),
        (f"readl {BASE + FW_MAIN + 2:#x}", "access-shape"),
        (f"writel {BASE + FW_MAIN:#x} 0x55", "read-only-or-unknown-register"),
        (f"readl {BASE + 0x100:#x}", "unknown-register"),
    ):
        reject_access(r, command, reason)
    # SE5 immediately follows the new window and is an existing controller.
    r.write(5, TX_LEN, 0x66)
    assert r.read(5, TX_LEN) == 0x66 and r.read_extra(TX_LEN) == 4
    assert r.read(5, FW_MAIN) == FW_REVISION
    # The separate, disabled SE2 window remains unmapped.
    neighbor = unmapped(r, 0x988068)
    r.write_extra(M_CLEAR, CLEAR_ALL)
    r.write_extra(DMA_MODE, 1)
    r.write_extra(DMA_TX_PTR_L, 0x81020000)
    r.write_extra(DMA_TX_LEN, 8)
    r.write_extra(M_CMD, command_value(1, 0x29, True))
    assert r.read_extra(M_STATUS) == NACK
    assert r.read_extra(DMA_TX_STATUS) == 0
    r.write_extra(DMA_TX_RESET, 1)
    assert r.read_extra(DMA_TX_STATUS) == DMA_RESET_DONE
    final = world(r)
    error = r.raw_monitor("qom-set", {"path": "/machine", "property": "geni-i2c-native-se4", "value": False})
    assert "error" in error and world(r) == final
    return {"mapped": mapped, "fifo_and_dma_commands_nack": True,
            "actual_irq_gate_restore": True, "dma_reset_only": True,
            "unknown_accesses_unchanged": True, "native_option_immutable": True,
            "adjacent_existing_se5_not_aliased": True,
            "other_se2_window_unmapped": neighbor}


def reset_case(r):
    mapping(r)
    r.start_qtest()
    initialize_extra(r)
    # All wrapper 0 AHB consumers share the actual two provider outputs.
    r.write_extra(TX_LEN, 91)
    r.write_extra(TX_FIFO, 0xdeadbeef)
    uart_before = r.monitor("qom-get", {"path": "/machine/uart", "property": "registers-hex"})
    r.write_abs(BCR, 1)
    held = world(r)
    for number in (1, 3, 5, 4):
        assert held[str(number)]["reset-held"]
        assert not any(register_values(held[str(number)]).values())
    for number in (9, 11, 13, 15, 16, 19):
        assert not held[str(number)]["reset-held"]
    assert r.monitor("qom-get", {"path": "/machine/uart-hs", "property": "reset-held"})
    assert not r.monitor("qom-get", {"path": "/machine/uart", "property": "reset-held"})
    assert r.monitor("qom-get", {"path": "/machine/uart", "property": "registers-hex"}) == uart_before
    r.write_abs(BCR, 0)
    assert not r.qom(4, "reset-held") and r.qom(4, "tx-count") == 0
    r.write_extra(TX_LEN, 57)
    for other in (0x118000, 0x11e000):
        r.write_abs(other, 1)
        assert not r.qom(4, "reset-held") and r.read_extra(TX_LEN) == 57
        r.write_abs(other, 0)
    return {"wrapper0_resets": [1, 3, 5, 4], "hs_reset_shared": True,
            "console_wrapper1_unchanged": True, "wrapper1_and2_do_not_reset_se4": True}


def wire(row, enabled, native, value):
    number, base, spi, wrapper, *_ = row
    profile = struct.pack(">IIIQ11I", int(enabled), PROFILE_ID if enabled else LEGACY_PROFILE_ID,
                          number, base, WINDOW_BYTES, spi, wrapper,
                          FW_REVISION, FW_REVISION, 0, 0, FIFO_WORDS, FIFO_WORD_BITS, IOS_IDLE, 0)
    return (profile + bytes.fromhex(value["registers-hex"]) +
            bytes.fromhex(value["tx-fifo-hex"]) +
            struct.pack(">IB3Q", value["tx-count"], int(value["reset-held"]),
                        value["se-clock-period"], value["m-ahb-clock-period"], value["s-ahb-clock-period"]))


def stream_sections(raw, r, saved):
    marker = bytes((len(TYPE),)) + TYPE.encode()
    locations = []
    start = 0
    while True:
        offset = raw.find(marker, start)
        if offset < 0:
            break
        start = offset + 1
        if offset >= 5 and raw[offset - 5] in (1, 4):
            locations.append((offset - 5, offset + len(marker)))
    assert len(locations) == len(rows(r)), locations
    result = []
    for index, ((header, fields), row) in enumerate(zip(locations, rows(r))):
        assert raw[header] == 4
        instance, version = struct.unpack_from(">II", raw, fields)
        assert (instance, version) == (index, 1)
        payload = fields + 8
        expected = wire(row, r.enabled, r.native, saved[str(row[0])])
        assert len(expected) == VMSTATE_BYTES
        assert raw[payload:payload + VMSTATE_BYTES] == expected, row[0]
        result.append({"instance": row[0], "stream_index": instance, "payload_offset": payload})
    return result


def save(r, filename):
    saved = world(r)
    r.monitor("stop")
    assert not r.monitor("query-status")["running"]
    r.monitor("migrate", file_channels(filename))
    migration = r.migrate_wait()
    assert r.monitor("query-status")["status"] == "postmigrate"
    assert world(r) == saved
    sections = stream_sections(filename.read_bytes(), r, saved)
    return {"path": str(filename), "sha256": sha(filename),
            "snapshot": saved, "sections": sections, "migration": migration}


def reject_stream(r, filename):
    r.intercept(4 if r.enabled else 1)
    r.check_irq(False)
    before = dict(r.count)
    r.expected_exit = 1
    error = None
    try:
        r.monitor("migrate-incoming", file_channels(filename))
    except (AssertionError, OSError, EOFError, TimeoutError) as exc:
        error = str(exc)
    assert r.wait_exit(30) == 1
    message = r.stderr()
    assert message.count(TYPE + ": invalid migration profile") == 1, message
    assert "load of migration failed" in message.lower()
    assert r.count == before and r.count["memory"] == r.count["cont"] == 0
    assert not any(x["action"] == "raise" for x in r.irq_events)
    return {"exit_code": 1, "specific_profile_guard_rejection": True,
            "no_guest_mmio_or_cont": True, "command_error": error}


def load_equivalent(r, filename, expected):
    first = world(r)
    before = dict(r.count)
    r.monitor("migrate-incoming", file_channels(filename))
    migration = r.migrate_wait()
    assert not r.monitor("query-status")["running"]
    assert world(r) == expected
    assert r.count["memory"] == r.count["cont"] == 0
    return {"migration": migration, "identical_loaded_device_state": True,
            "alias_does_not_change_wire_profile": True, "preload": first,
            "counters_before_incoming": before}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--qemu", required=True)
    ap.add_argument("--out", required=True, type=Path)
    args = ap.parse_args()
    args.qemu = str(Path(args.qemu).resolve())
    args.machine = MACHINE
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    report = {"schema": "tb371fc-geni-i2c-native-se4-alias-compiled-v2", "passed": False,
              "binary": {"path": args.qemu, "sha256": sha(Path(args.qemu))},
              "checks": [], "guest_cpu_executed": False, "native_kernel_boot_claimed": False,
              "attached_peripheral_or_successful_payload_claimed": False}
    expected_cleanup = {}
    def fixture(name, callback, **options):
        r = NativeRig(args, out / name, **options)
        try:
            value = callback(r)
            report["checks"].append({"name": name, "passed": True, "details": value})
            return value
        finally:
            expected_cleanup[name] = r.expected_cont
            r.close()
    try:
        fixture("original-disabled", lambda r: {"mapping": mapping(r), "world": world(r)}, enabled=False)
        fixture("enabled-includes-se4", original_case)
        fixture("native-controller", controller_case, native=True)
        fixture("native-shared-reset", reset_case, native=True, hs=True)
        native_path, original_path = out / "native.migration", out / "original.migration"
        def native_source(r):
            r.start_qtest()
            initialize_extra(r)
            r.intercept(4)
            r.write_extra(M_CMD, command_value(1, 0x28))
            r.check_irq(True)
            r.write_extra(TX_FIFO, 0x12345678)
            r.gate(SE, False)
            r.check_irq(False)
            return save(r, native_path)
        native = fixture("native-source", native_source, native=True)
        original = fixture("original-source", lambda r: save(r, original_path))
        assert [x["instance"] for x in native["sections"]] == list(LEGACY_IDS) + [4]
        assert [x["instance"] for x in original["sections"]] == list(LEGACY_IDS) + [4]
        def roundtrip(r):
            before = dict(r.count)
            first = world(r)
            r.intercept(4)
            r.monitor("migrate-incoming", file_channels(native_path))
            migration = r.migrate_wait()
            assert not r.monitor("query-status")["running"]
            assert world(r) == native["snapshot"]
            assert r.count["memory"] == r.count["cont"] == 0
            r.start_qtest()
            r.gate(SE, True)
            r.check_irq(True)
            assert r.read_extra(M_STATUS) == NACK and r.qom(4, "tx-count") == 1
            assert r.qom(4, "tx-payload-bytes") == r.qom(4, "dma-write-bytes") == 0
            return {"migration": migration, "identical_first_state": True,
                    "clock_restore_preserves_nack_and_fifo": True,
                    "no_device_mmio_before_first_state": True, "before": before}
        fixture("native-target", roundtrip, native=True, incoming=True)
        fixture("alias-to-enabled-same-profile",
                lambda r: load_equivalent(r, native_path, native["snapshot"]), incoming=True)
        fixture("enabled-to-alias-same-profile",
                lambda r: load_equivalent(r, original_path, original["snapshot"]),
                native=True, incoming=True)
        old_identity = bytearray(native_path.read_bytes())
        for section in native["sections"]:
            identity_at = section["payload_offset"] + 4
            assert struct.unpack_from(">I", old_identity, identity_at)[0] == PROFILE_ID
            struct.pack_into(">I", old_identity, identity_at, HISTORICAL_GI41)
        old_path = out / "same-version-historical-gi41-identity.migration"
        old_path.write_bytes(old_identity)
        report["gi41_fault_injection"] = {
            "source_sha256": sha(native_path), "mutant_sha256": sha(old_path),
            "identity_only_changed": True, "instances": len(native["sections"]),
            "whole_legacy_machine_compatibility_claimed": False}
        fixture("historical-gi41-identity-rejected",
                lambda r: reject_stream(r, old_path), native=True, incoming=True)
        changed = bytearray(native_path.read_bytes())
        offset = native["sections"][-1]["payload_offset"] + 24
        changed[offset + 3] ^= 1
        bad = out / "native-extra-spi-corrupt.migration"
        bad.write_bytes(changed)
        fixture("native-extra-profile-rejected", lambda r: reject_stream(r, bad), native=True, incoming=True)
        command = [args.qemu, "-machine", MACHINE + ",geni-i2c-native-se4=on",
                   "-accel", "qtest", "-m", "128M", "-display", "none",
                   "-serial", "none", "-monitor", "none", "-S"]
        invalid = subprocess.run(command, capture_output=True, text=True, timeout=10)
        (out / "invalid-option.stderr").write_text(invalid.stderr)
        assert invalid.returncode == 1 and "geni-i2c-native-se4 requires geni-i2c-enabled=on" in invalid.stderr
        report["checks"].append({"name": "native-requires-enabled", "passed": True,
                                 "exit_code": invalid.returncode})
        report["cleanup"] = verify_i2c_cleanup(out, expected_cleanup)
        report["expected_checks"] = 12
        assert len(report["checks"]) == report["expected_checks"]
        assert sha(Path(args.qemu)) == report["binary"]["sha256"]
        report["passed"] = True
    except BaseException as exc:
        report["error"] = str(exc)
        report["traceback"] = traceback.format_exc()
    finally:
        put_json(out / "result.json", report)
    print(json.dumps({"passed": report["passed"], "checks": len(report["checks"]),
                      "error": report.get("error")}, sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
