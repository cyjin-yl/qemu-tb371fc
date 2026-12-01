#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise PM8150 time, reset and alarm migration through real SPMI MMIO."""
import argparse
import copy
import datetime
import json
from pathlib import Path
import subprocess
import time
import traceback

from test_usb_reference import USBRig, RTC, ALARM, CORE, program_rtc, sha
from test_geni_migration import wait_migration
from test_gcc_cpuss import file_channels

DATE = "2026-11-29T06:47:43"
EPOCH = int(datetime.datetime.fromisoformat(DATE).replace(
    tzinfo=datetime.timezone.utc).timestamp())
SECOND = 1_000_000_000

if not __debug__:
    raise SystemExit("Assertions are required; do not use -O.")


def options(args, clock="vm", date=DATE):
    opt = copy.copy(args)
    opt.base, opt.qom_path, opt.ee = CORE, "/machine/spmi", 0
    opt.machine = ("tb371fc,ufs-enabled=off,gcc-boot-configured=off,"
                   "spmi-profile=reference,usb-reference=on")
    opt.extra_qemu_args = ["-global", "qcom-pm8150-usb.rtc-use-qemu-time=on",
                           "-rtc", f"base={date},clock={clock}"]
    return opt


def fixed_base_and_virtual_counter(r):
    assert r.rb(RTC, 0x46) == 0x80
    assert r.rb(RTC, 0x48, 4) == EPOCH
    r.step(2 * SECOND)
    assert r.rb(RTC, 0x48, 4) == EPOCH + 2


def reset_preserves_guest_time_and_fraction(r):
    program_rtc(r, 123456)
    r.wb(RTC, 0x46, 0x80)
    r.step(SECOND + SECOND // 4)
    r.reset_board()
    assert r.rb(RTC, 0x48, 4) == 123457
    assert r.rb(RTC, 0x46) == 0x80
    r.step(3 * SECOND // 4)
    assert r.rb(RTC, 0x48, 4) == 123458


def stopped_counter_survives_reset(r):
    program_rtc(r, 987654)
    r.step(3 * SECOND)
    r.reset_board()
    assert r.rb(RTC, 0x46) == 0
    assert r.rb(RTC, 0x48, 4) == 987654
    r.step(3 * SECOND)
    assert r.rb(RTC, 0x48, 4) == 987654


def reset_preserves_pending_alarm(r):
    r.configure_irq(irq_type=2, high=2, mask=2, apid=ALARM)
    r.wb(ALARM, 0x40, EPOCH + 2, 4)
    r.wb(ALARM, 0x46, 0x80)
    r.step(SECOND // 2)
    r.reset_board()
    # The arbiter resets independently of the battery-backed RTC domain.
    r.configure_irq(irq_type=2, high=2, mask=2, apid=ALARM)
    r.step(SECOND)
    r.irq_level(False)
    r.step(SECOND // 2)
    r.irq_level(True)
    assert r.rb(ALARM, 0x10) == 2
    r.wb(ALARM, 0x46, 0)
    r.wb(ALARM, 0x48, 1)
    r.ack(mask=2, apid=ALARM)
    r.irq_level(False)


def independent_clock(r):
    before = r.rb(RTC, 0x48, 4)
    r.step(3600 * SECOND)
    assert 0 <= r.rb(RTC, 0x48, 4) - before < 10
    # A non-virtual RTC alarm must still run while guest virtual time is fixed.
    now = r.rb(RTC, 0x48, 4)
    r.configure_irq(irq_type=2, high=2, mask=2, apid=ALARM)
    r.wb(ALARM, 0x40, now + 1, 4)
    r.wb(ALARM, 0x46, 0x80)
    deadline = time.monotonic() + 3
    while r.rb(ALARM, 0x10) != 2 and time.monotonic() < deadline:
        time.sleep(0.02)
    assert r.rb(ALARM, 0x10) == 2
    r.irq_level(True)


def migration(args, directory):
    rigs = []
    try:
        source = USBRig(options(args), directory / "source")
        rigs.append(source)
        program_rtc(source, 123000)
        source.wb(RTC, 0x46, 0x80)
        source.configure_irq(irq_type=2, high=2, mask=2, apid=ALARM)
        source.wb(ALARM, 0x40, 123002, 4)
        source.wb(ALARM, 0x46, 0x80)
        now = source.step(SECOND // 2)
        source.monitor("stop")
        image = directory / "rtc.mig"
        source.monitor("migrate", file_channels(image))
        assert wait_migration(source)["status"] == "completed"
        # Different cold-start dates are allowed; migrated battery state wins.
        target = USBRig(options(args, date="2040-01-01"),
                        directory / "destination", incoming=True)
        rigs.append(target)
        target.command(f"clock_set {now}")
        target.monitor("migrate-incoming", file_channels(image))
        assert wait_migration(target)["status"] == "completed"
        target.monitor("cont")
        assert target.rb(RTC, 0x48, 4) == 123000
        target.reset_board()
        target.configure_irq(irq_type=2, high=2, mask=2, apid=ALARM)
        target.step(SECOND)
        target.irq_level(False)
        target.step(SECOND // 2)
        target.irq_level(True)
        assert target.rb(RTC, 0x48, 4) == 123002

        different = USBRig(options(args, clock="host"),
                           directory / "clock-mismatch", incoming=True)
        rigs.append(different)
        try:
            different.monitor("migrate-incoming", file_channels(image))
        except (OSError, RuntimeError, AssertionError):
            pass
        assert different.process.wait(timeout=10) == 1
        assert "error while loading state" in different.log_path.read_text()
    finally:
        for rig in rigs:
            rig.close()


def invalid_base(args, date, extra=None, diagnostic="unsigned 32-bit seconds"):
    opt = options(args, date=date)
    command = [args.qemu, "-machine", opt.machine, "-display", "none",
               "-nodefaults", "-S", *opt.extra_qemu_args, *(extra or [])]
    result = subprocess.run(command, capture_output=True, text=True, timeout=10)
    assert result.returncode == 1 and diagnostic in result.stderr, result.stderr


def expired_host_alarm_migration(args, directory):
    rigs = []
    try:
        source = USBRig(options(args, clock="host"), directory / "source")
        rigs.append(source)
        now = source.rb(RTC, 0x48, 4)
        source.configure_irq(irq_type=2, high=2, mask=2, apid=ALARM)
        source.wb(ALARM, 0x40, now + 2, 4)
        source.wb(ALARM, 0x46, 0x80)
        assert source.rb(ALARM, 0x10) == 0
        source.monitor("stop")
        image = directory / "pending.mig"
        source.monitor("migrate", file_channels(image))
        assert wait_migration(source)["status"] == "completed"
        # The saved alarm is pending; destination restore happens after it is due.
        assert source.rb(ALARM, 0x10) == 0, "fixture migrated after the alarm"
        time.sleep(2.1)
        target = USBRig(options(args, clock="host"),
                        directory / "destination", incoming=True)
        rigs.append(target)
        target.monitor("migrate-incoming", file_channels(image))
        assert wait_migration(target)["status"] == "completed"
        target.monitor("cont")
        target.wait_for(lambda: target.rb(ALARM, 0x10) == 2,
                        "restored overdue RTC alarm")
        target.irq_level(True)
        target.wb(ALARM, 0x46, 0)
        target.wb(ALARM, 0x48, 1)
        target.ack(mask=2, apid=ALARM)
        target.irq_level(False)
    finally:
        for rig in rigs:
            rig.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.qemu = str(args.qemu.resolve())
    args.out.mkdir(parents=True, exist_ok=False)
    checks = []
    before = sha(args.qemu)
    cases = ((fixed_base_and_virtual_counter, "vm"),
             (reset_preserves_guest_time_and_fraction, "vm"),
             (stopped_counter_survives_reset, "vm"),
             (reset_preserves_pending_alarm, "vm"),
             (independent_clock, "host"), (independent_clock, "rt"))
    for index, (test, clock) in enumerate(cases):
        item = {"name": f"{test.__name__}_{clock}", "passed": False}
        rig = None
        try:
            rig = USBRig(options(args, clock), args.out / f"{index:02d}")
            test(rig)
            item["passed"] = True
        except Exception:
            item["error"] = traceback.format_exc()
        finally:
            if rig is not None:
                rig.close()
                item["passed"] &= rig.process.returncode == 0
        checks.append(item)
        print(json.dumps(item), flush=True)
    for name, run in (
        ("migration_pending_alarm_reset_and_clock_identity", lambda: migration(args, args.out / "migration")),
        ("expired_host_alarm_survives_migration", lambda: expired_host_alarm_migration(args, args.out / "expired-host")),
        ("reject_before_epoch", lambda: invalid_base(args, "1960-01-01")),
        ("reject_after_counter_range", lambda: invalid_base(args, "2107-01-01")),
        ("reject_conflicting_epoch", lambda: invalid_base(args, DATE,
            ["-global", "qcom-pm8150-usb.rtc-epoch=123"], "conflicts")),
    ):
        item = {"name": name, "passed": False}
        try:
            run()
            item["passed"] = True
        except Exception:
            item["error"] = traceback.format_exc()
        checks.append(item)
        print(json.dumps(item), flush=True)
    report = {"checks": checks, "qemu_sha256": before,
              "binary_unchanged": before == sha(args.qemu),
              "guest_cpu_executed": False}
    report["passed"] = report["binary_unchanged"] and all(x["passed"] for x in checks)
    (args.out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
