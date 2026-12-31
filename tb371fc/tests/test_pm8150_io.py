#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""PMIC digital I/O through the real SPMI v5 MMIO and migration paths."""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import traceback

from test_geni_migration import wait_migration
from test_spmi_pmic_arb import (
    SpmiRig, CORE, CNFG, INTR, ACC, IRQ_STATUS, IRQ_CLEAR, STATUS,
    DONE, FAILURE, DENIED,
)

IO_FIRST = 21
GPIO_PPIDS = [*(0x0c0 + i for i in range(10)),
              *(0x2c0 + i for i in range(12)),
              *(0x4c0 + i for i in range(12)),
              *(0xac0 + i for i in range(4))]
PPIDS = [*GPIO_PPIDS, 0x008, 0xa08, 0x024, 0x224, 0x424]
PON, TEMP = IO_FIRST + 38, IO_FIRST + 40

if not __debug__:
    raise SystemExit("Acceptance requires assertions; do not use -O.")


class GpioOutputRig(SpmiRig):
    def command(self, command):
        # QTest permits only one intercepted device. This direction group
        # observes GPIO enables; the IRQ groups retain the arbiter sink.
        if command == f"irq_intercept_out {self.args.qom_path} sysbus-irq":
            command = "irq_intercept_out /machine/spmi/io gpio-oe"
        return super().command(command)


def pin(r, name, index, level):
    r.command(f"set_irq_in /machine/spmi/io {name} {index} {int(level)}")


def get(r, apid, reg):
    return r.transfer(apid, reg, 1)[0]


def put(r, apid, reg, value):
    r.write_bytes(reg, bytes([value]), apid=apid)


def linux_gpio_discovery_and_existing_apids(r):
    # Actual Linux scans APID mapping, then reads each pad at base + i * 0x100.
    for n, ppid in enumerate(PPIDS):
        apid = IO_FIRST + n
        assert r.get(CORE + 0x900 + 4 * apid) == (ppid << 8) | (1 << 24)
        assert r.get(CNFG + 0x700 + 4 * apid) == 0
    for apid in range(IO_FIRST, IO_FIRST + 38):
        actual = {reg: get(r, apid, reg)
                  for reg in (4, 5, 0x44, 0x40, 0x41, 0x42, 0x43, 0x45, 0x4a)}
        assert actual == {4: 0x10, 5: 0x11, 0x44: 0, 0x40: 0, 0x41: 0,
                          0x42: 5, 0x43: 0, 0x45: 1, 0x4a: 0}
    # New I/O does not require USB or move its reserved APID range.
    for apid in (6, 20, 64, 511):
        assert r.get(CORE + 0x900 + 4 * apid) == 0
    for apid, ppid in enumerate((0x001, 0x201, 0x401, 0xa01)):
        assert r.get(CORE + 0x900 + 4 * apid) == ppid << 8
        assert get(r, apid, 4) == 0x51


def gpio_direction_pull_and_open_drain(r):
    for apid in (IO_FIRST, IO_FIRST + 10, IO_FIRST + 22, IO_FIRST + 34):
        put(r, apid, 0x46, 0x80)
        assert get(r, apid, 0x10) == 0  # Floating reference, no invented input.
        put(r, apid, 0x42, 0)
        assert get(r, apid, 0x10) == 1  # Unconnected digital pull-up.
        pin(r, "gpio-in", apid - IO_FIRST, 0)
        assert get(r, apid, 0x10) == 0  # External input overrides passive pull.
        put(r, apid, 0x40, 2)
        put(r, apid, 0x44, 0x80)
        assert get(r, apid, 0x10) == 1  # Enabled push-pull bidirectional drive.
        put(r, apid, 0x45, 0x11)
        assert get(r, apid, 0x10) == 0  # Open drain high releases the pad.
        pin(r, "gpio-in", apid - IO_FIRST, 1)
        put(r, apid, 0x44, 0)
        assert get(r, apid, 0x10) == 0  # Open drain low drives low.
        put(r, apid, 0x46, 0)
        assert get(r, apid, 0x10) == 0  # Disabled input buffer.

    # An unused GPIO also proves the actual named output-enable wire releases,
    # independently of the RT-status result seen through SPMI.
    apid, line = IO_FIRST + 1, 1
    put(r, apid, 0x40, 2)
    put(r, apid, 0x46, 0x80)
    for buffer, value in ((0x00, 1), (0x10, 0), (0x20, 1)):
        external = 1 - value
        put(r, apid, 0x45, buffer | 1)
        put(r, apid, 0x44, value << 7)
        pin(r, "gpio-in", line, external)
        assert get(r, apid, 0x10) == value and r.irq[line]
        put(r, apid, 0x45, buffer)  # PMIC_GPIO_STRENGTH_NO, all buffer types.
        assert get(r, apid, 0x45) == buffer
        assert get(r, apid, 0x10) == external and not r.irq[line]
        pin(r, "gpio-in", line, value)
        assert get(r, apid, 0x10) == value and not r.irq[line]
        pin(r, "gpio-in", line, external)
        assert get(r, apid, 0x10) == external and not r.irq[line]
        put(r, apid, 0x45, buffer | 1)
        assert get(r, apid, 0x10) == value and r.irq[line]
    return {"no_drive_releases_actual_gpio_oe": True,
            "no_drive_external_input_and_drive_restore": True,
            "no_drive_buffer_subcases": ["push-pull", "open-drain", "open-source"]}


def gpio_irq_masks_edge_level_and_second_owner_word(r):
    apid = IO_FIRST + 34  # APID 55, exercises the second owner status word.
    put(r, apid, 0x46, 0x80)
    r.configure_irq(apid=apid)
    pin(r, "gpio-in", 34, 1)
    assert r.get(INTR) == 0 and r.get(INTR + 4) == 1 << (apid - 32)
    r.irq_level(True)
    r.ack(apid=apid)
    r.irq_level(False)  # Held high is not a second rising edge.
    r.configure_irq(irq_type=0, high=1, apid=apid)
    r.irq_level(True)
    r.ack(apid=apid)
    r.irq_level(True)  # Level relatches while the external pin remains high.
    put(r, apid, 0x16, 1)
    r.irq_level(False)
    assert get(r, apid, 0x18) == 1
    put(r, apid, 0x15, 1)
    r.irq_level(True)
    r.put(r.bank(apid, False) + ACC, 0)
    r.irq_level(False)
    pin(r, "gpio-in", 34, 0)
    r.ack(apid=apid)
    r.put(r.bank(apid, False) + ACC, 1)
    r.irq_level(False)


def sparse_and_invalid_configuration_is_atomic(r):
    apid = IO_FIRST
    before = r.transfer(apid, 0x40, 7)
    for reg, payload in ((4, b"\x10"), (0x40, b"\x01\x02"),
                         (0x40, b"\x03"), (0x42, b"\x06"),
                         (0x43, b"\x80"), (0x44, b"\x01"),
                         (0x45, b"\x31"), (0x46, b"\x80\x00"),
                         (0x4a, b"\x01"), (0x11, b"\x01\x02\x00")):
        r.write_bytes(reg, payload, apid=apid, expected=FAILURE)
        assert r.transfer(apid, 0x40, 7) == before
        assert r.transfer(apid, 0x11, 3) == bytes(3)
    for reg, length in ((0, 1), (3, 3), (0x46, 2), (0xff, 2)):
        r.transfer(apid, reg, length, expected=FAILURE)
    r.transfer(64, 4, 1, expected=FAILURE)


def linux_pon_configuration_and_real_debounce(r):
    for apid, subtype in ((PON, 4), (PON + 1, 5)):
        assert get(r, apid, 1) == 1 and get(r, apid, 5) == subtype
        put(r, apid, 0x71, 4)  # 16 / 16384 seconds, rounded up to nanoseconds.
        put(r, apid, 0x70, 3)
        assert get(r, apid, 0x70) == 3 and get(r, apid, 0x71) == 4
    r.configure_irq(irq_type=3, high=3, low=3, mask=3, apid=PON)
    pin(r, "pon-in", 0, 1)
    r.step(500000)
    assert get(r, PON, 0x10) == 0
    r.irq_level(False)
    pin(r, "pon-in", 0, 0)  # Bounce cancels, it must never create a key event.
    r.step(1000000)
    assert get(r, PON, 0x10) == 0
    r.irq_level(False)
    pin(r, "pon-in", 0, 1)
    pin(r, "pon-in", 1, 1)
    r.step(976563)
    assert get(r, PON, 0x10) == 3
    assert r.get(r.bank(PON, False) + IRQ_STATUS) == 3
    r.ack(mask=1, apid=PON)
    assert r.get(r.bank(PON, False) + IRQ_STATUS) == 2
    r.ack(mask=2, apid=PON)
    r.irq_level(False)
    pin(r, "pon-in", 0, 0)
    r.step(976563)
    assert get(r, PON, 0x10) == 2
    r.irq_level(True)


def keys_are_properties_with_the_same_debounce(r):
    keys = (("power-key", PON, 1, True), ("volume-down-key", PON, 2, True),
            ("volume-up-key", IO_FIRST + 5, 1, False))
    put(r, IO_FIRST + 5, 0x46, 0x80)
    put(r, IO_FIRST + 5, 0x42, 0)
    for name, apid, bit, high in keys:
        key = {"path": "/machine/spmi/io", "property": name}
        for down in (True, False):
            r.monitor("qom-set", {**key, "value": down})
            assert r.monitor("qom-get", key) is down
            r.step(20000000)
            assert bool(get(r, apid, 0x10) & bit) == (down == high)


def thermal_alarm_has_external_state_and_no_adc_fabrication(r):
    for apid in range(TEMP, TEMP + 3):
        assert [get(r, apid, reg) for reg in (4, 5, 1, 0)] == [9, 9, 1, 0]
        assert get(r, apid, 8) == 0
        put(r, apid, 0x40, 0x0b)
        put(r, apid, 0x46, 0x80)
        r.configure_irq(apid=apid)
    r.irq_level(False)
    pin(r, "thermal-state", 3, 1)  # Only PM8150B status changes.
    assert [get(r, apid, 8) for apid in range(TEMP, TEMP + 3)] == [0, 0x10, 0]
    r.irq_level(False)  # Status alone must not fabricate an alarm event.
    pin(r, "thermal-alarm-in", 1, 1)
    assert get(r, TEMP + 1, 0x10) == 1
    r.irq_level(True)
    r.ack(apid=TEMP + 1)
    r.irq_level(False)
    pin(r, "thermal-alarm-in", 1, 0)
    pin(r, "thermal-alarm-in", 1, 1)
    r.irq_level(True)
    r.ack(apid=TEMP + 1)
    r.irq_level(False)
    r.transfer(TEMP + 1, 0x50, 2, expected=FAILURE)  # No temperature/ADC port.
    r.write_bytes(0x40, b"\x80", apid=TEMP + 1, expected=FAILURE)
    assert get(r, TEMP + 1, 0x40) == 0x0b


def reset_cancels_debounce_and_reapplies_io_gates(r):
    apid = IO_FIRST
    pin(r, "gpio-in", 0, 1)
    put(r, apid, 0x46, 0x80)
    r.configure_irq(apid=apid)
    put(r, PON, 0x71, 10)
    pin(r, "pon-in", 0, 1)
    r.monitor("system_reset")
    r.wait_for(lambda: r.get(r.bank(apid, False) + ACC) == 0,
               "PMIC I/O reset")
    r.step(100000000)
    assert get(r, apid, 0x46) == 0
    assert get(r, apid, 0x15) == get(r, apid, 0x18) == 0
    assert get(r, PON, 0x71) == 0 and get(r, PON, 0x10) == 1
    r.irq_level(False)
    put(r, apid, 0x46, 0x80)
    assert get(r, apid, 0x10) == 1  # Held external GPIO survived reset.


def profile_off_and_foreign_owner(args, directory):
    for name, suffix in (("off", []), ("ee1", ["-global",
                         "qcom-spmi-pmic-arb.io-reference=on", "-global",
                         "qcom-spmi-pmic-arb.execution-environment=1"])):
        a = copy.copy(args)
        a.extra_qemu_args = suffix
        a.ee = int(name == "ee1")
        d = directory / name
        d.mkdir()
        r = None
        try:
            r = SpmiRig(a, d)
            if name == "off":
                for apid in range(IO_FIRST, 64):
                    assert r.get(CORE + 0x900 + apid * 4) == 0
                r.transfer(IO_FIRST, 4, 2, expected=FAILURE)
            else:
                assert r.transfer(IO_FIRST, 4, 2) == b"\x10\x11"
                r.transfer(IO_FIRST, 0x46, 1, b"\x80", expected=DENIED)
                assert get(r, IO_FIRST, 0x46) == 0
        finally:
            if r:
                r.close()


def usb_and_io_profiles_have_disjoint_stable_apids(args, directory):
    a = copy.copy(args)
    # Board creation sets the SPMI USB property from this machine option.
    # A child -global is overwritten by the machine's default false value.
    a.machine += ",usb-reference=on"
    r = None
    try:
        r = SpmiRig(a, directory)
        for prop in ("usb-reference", "io-reference"):
            assert r.monitor("qom-get", {"path": "/machine/spmi",
                                         "property": prop}) is True
        usb_ppids = [0x060, 0x061, 0x210, 0x211, 0x212, 0x213, 0x214,
                     0x215, 0x216, 0x217, 0x231, 0x237, 0x031, 0x431, 0x275]
        for apid, ppid in enumerate(usb_ppids, 6):
            assert (r.get(CORE + 0x900 + 4 * apid) >> 8) & 0xfff == ppid
        for apid, ppid in enumerate(PPIDS, IO_FIRST):
            assert r.get(CORE + 0x900 + 4 * apid) == (1 << 24) | (ppid << 8)
        maps = [r.get(CORE + 0x900 + 4 * i) for i in range(64)]
        present = [(word >> 8) & 0xfff for word in maps if word]
        assert len(present) == len(set(present)) == 62
        assert r.get(CORE + 0x900 + 64 * 4) == 0
        assert r.transfer(IO_FIRST, 4, 2) == b"\x10\x11"
        assert r.transfer(0, 4, 2) == b"\x51\x1e"
    finally:
        if r:
            r.close()


def migration_preserves_pending_debounce_and_gpio(args, directory):
    source = target = None
    for name in ("s", "d"):
        (directory / name).mkdir()
    try:
        source = SpmiRig(args, directory / "s")
        target = SpmiRig(args, directory / "d", incoming=True)
        put(source, IO_FIRST, 0x40, 2)
        put(source, IO_FIRST, 0x44, 0x80)
        put(source, IO_FIRST, 0x46, 0x80)
        put(source, PON, 0x71, 4)
        source.configure_irq(irq_type=3, high=3, low=3, mask=3, apid=PON)
        pin(source, "pon-in", 0, 1)
        now = source.step(400000)
        assert get(source, PON, 0x10) == 0
        # The extra SPMI read advances virtual time by 1000 ns.
        now += 1000
        source.monitor("stop")
        target.step(now)
        uri = "unix:" + str(directory / "migrate")
        target.monitor("migrate-incoming", {"uri": uri})
        source.monitor("migrate", {"uri": uri})
        assert wait_migration(source)["status"] == "completed"
        assert wait_migration(target)["status"] == "completed"
        assert not target.monitor("query-status")["running"]
        target.monitor("cont")
        assert get(target, IO_FIRST, 0x40) == 2
        assert get(target, IO_FIRST, 0x44) == 0x80
        assert get(target, IO_FIRST, 0x10) == 1
        assert get(target, PON, 0x10) == 0
        target.irq_level(False)
        target.step(600000)
        assert get(target, PON, 0x10) == 1
        target.irq_level(True)
        target.ack(apid=PON)
        target.irq_level(False)
    finally:
        if source:
            source.close()
        if target:
            target.close()


def reject_io_profile_migration(args, directory, source_enabled):
    source = target = None
    for name in ("s", "d"):
        (directory / name).mkdir()
    sa, ta = copy.copy(args), copy.copy(args)
    disabled = ta if source_enabled else sa
    disabled.extra_qemu_args = ["-d", "unimp,guest_errors"]
    try:
        source = SpmiRig(sa, directory / "s")
        target = SpmiRig(ta, directory / "d", incoming=True)
        for rig, enabled in ((source, source_enabled), (target, not source_enabled)):
            assert rig.process.poll() is None
            assert rig.monitor("qom-get", {"path": "/machine/spmi",
                                           "property": "io-reference"}) is enabled
        source.monitor("stop")
        uri = "unix:" + str(directory / "migrate")
        target.monitor("migrate-incoming", {"uri": uri})
        source.monitor("migrate", {"uri": uri})
        target.wait_for(lambda: target.process.poll() is not None,
                        "destination rejects mismatched PMIC I/O model", timeout=15)
        assert target.process.returncode not in (None, 0)
        log = target.log_path.read_text(errors="replace")
        assert "load of migration failed: Invalid argument:" in log, log
        if source_enabled:
            # savevm.c rejects the actual child section absent at the target.
            marker = "Unknown section or instance 'qcom-pm8150-io-reference' 0."
        else:
            # An extra destination child cannot bypass parent mode equality.
            marker = "device 'qcom-spmi-pmic-arb': 50010400 != 50010000"
            assert "error while loading state" in log, log
        assert marker in log, log
        outgoing = {}

        def source_terminal():
            outgoing.clear()
            outgoing.update(source.monitor("query-migrate"))
            return outgoing.get("status") in ("failed", "completed")

        # The destination's strict load failure is decisive. A source can
        # finish writing its stream before seeing the destination close it.
        source.wait_for(source_terminal, "outgoing migration terminates", timeout=15)
        return {"source_io_reference": source_enabled,
                "destination_io_reference": not source_enabled,
                "destination_exit": target.process.returncode,
                "destination_stderr": log, "expected_rejection": marker,
                "incoming_migration_rejected": True,
                "source_migration": dict(outgoing)}
    finally:
        if source:
            source.close()
        if target:
            target.close()


def missing_io_profile_rejects_migration(args, directory):
    results = []
    for name, enabled in (("on-off", True), ("off-on", False)):
        case = directory / name
        case.mkdir()
        results.append(reject_io_profile_migration(args, case, enabled))
    return {"rejected_migration_directions": results}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--qemu", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    a.qemu = str(a.qemu.resolve())
    a.base, a.qom_path, a.ee = CORE, "/machine/spmi", 0
    a.machine = "tb371fc,ufs-enabled=off,spmi-profile=reference"
    a.extra_qemu_args = ["-global", "qcom-spmi-pmic-arb.io-reference=on",
                         "-d", "unimp,guest_errors"]
    a.out.mkdir(parents=True, exist_ok=False)
    tests = [linux_gpio_discovery_and_existing_apids,
             gpio_direction_pull_and_open_drain,
             gpio_irq_masks_edge_level_and_second_owner_word,
             sparse_and_invalid_configuration_is_atomic,
             linux_pon_configuration_and_real_debounce,
             keys_are_properties_with_the_same_debounce,
             thermal_alarm_has_external_state_and_no_adc_fabrication,
             reset_cancels_debounce_and_reapplies_io_gates,
             profile_off_and_foreign_owner,
             usb_and_io_profiles_have_disjoint_stable_apids,
             migration_preserves_pending_debounce_and_gpio,
             missing_io_profile_rejects_migration]
    checks = []
    for number, test in enumerate(tests):
        directory = a.out / str(number)
        directory.mkdir()
        r = None
        try:
            if test in (profile_off_and_foreign_owner,
                        usb_and_io_profiles_have_disjoint_stable_apids,
                        migration_preserves_pending_debounce_and_gpio,
                        missing_io_profile_rejects_migration):
                details = test(a, directory) or {}
            else:
                rig = (GpioOutputRig if test is gpio_direction_pull_and_open_drain
                       else SpmiRig)
                r = rig(a, directory)
                details = test(r) or {}
            checks.append({"name": test.__name__, "passed": True, **details})
        except Exception:
            checks.append({"name": test.__name__, "passed": False,
                           "error": traceback.format_exc()})
        finally:
            if r:
                r.close()
    report = {"schema_version": 1, "suite": "PM8150 digital I/O reference",
              "qemu_sha256": hashlib.sha256(Path(a.qemu).read_bytes()).hexdigest(),
              "test_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              "checks": checks,
              "passed": len(checks) == len(tests) and all(c["passed"] for c in checks),
              "scope": "SPMI transactions, external digital inputs, GPIO/IRQ, debounce and migration; no physical PMIC, analog temperature or DSP execution claim"}
    (a.out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
