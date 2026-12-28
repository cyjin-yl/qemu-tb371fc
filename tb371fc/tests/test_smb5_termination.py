#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise explicit charge termination over the TB371FC SPMI v5 path."""
import argparse
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from test_usb_reference import (CHGR, CORE, DCDC, MISC, PMIC, USBIN, USBRig,
                                file_channels, wait_migration)


def event(r, active=True):
    r.command(f"set_irq_in {PMIC} charge-terminated 0 {int(active)}")


def exercise(r, args, directory):
    def check_change_irq(rig):
        rig.irq_level(True)
        assert rig.rb(CHGR, 0x10) == 0  # pulse, not a sustained level
        assert rig.rb(CHGR, 0x18) == 2
        rig.ack(mask=2, apid=CHGR)
        rig.irq_level(False)
        assert rig.rb(CHGR, 0x18) == 0

    r.pin(0, True)
    r.pin(4, True)
    event(r)
    assert r.rb(CHGR, 6) == 7
    r.wb(CHGR, 0x42, 1)
    assert r.rb(CHGR, 6) == 0
    r.configure_irq(irq_type=2, high=2, mask=2, apid=CHGR)
    r.irq_level(False)
    event(r)
    assert r.rb(CHGR, 6) == 5
    check_change_irq(r)
    event(r)
    r.irq_level(False)
    assert r.rb(CHGR, 0x18) == 0
    event(r, False)
    assert r.rb(CHGR, 6) == 0
    check_change_irq(r)

    for apid, reg, stop, resume, state in (
            (CHGR, 0x43, 1, 0, 6), (CHGR, 0x42, 0, 1, 7),
            (USBIN, 0x40, 1, 0, 0)):
        event(r)
        assert r.rb(CHGR, 6) == 5
        check_change_irq(r)
        r.wb(apid, reg, stop)
        assert r.rb(CHGR, 6) == state
        check_change_irq(r)
        event(r)
        assert r.rb(CHGR, 6) == state
        r.irq_level(False)
        if apid == USBIN:
            assert r.rb(DCDC, 0x0b) == 0x40
        r.wb(apid, reg, resume)
        assert r.rb(CHGR, 6) == 0
        if state != 0:
            check_change_irq(r)

    for pin in (0, 4):
        event(r)
        assert r.rb(CHGR, 6) == 5
        check_change_irq(r)
        r.pin(pin, False)
        assert r.rb(CHGR, 6) == 0
        check_change_irq(r)
        event(r)
        r.pin(pin, True)
        assert r.rb(CHGR, 6) == 0

    event(r)
    check_change_irq(r)
    r.wb(CHGR, 0x61, 60)
    assert r.rb(CHGR, 6) == 5
    r.irq_level(False)
    image = directory / "terminated.migration"
    r.monitor("stop")
    r.monitor("migrate", file_channels(image))
    assert wait_migration(r)["status"] == "completed"
    with closing(USBRig(args, directory / "dst", incoming=True)) as dst:
        dst.command(f"clock_set {r.last_clock}")
        dst.monitor("migrate-incoming", file_channels(image))
        assert wait_migration(dst)["status"] == "completed"
        dst.monitor("cont")
        assert dst.rb(CHGR, 6) == 5
        assert dst.rb(CHGR, 0x18) == 0
        dst.irq_level(False)
        dst.wb(MISC, 0x53, 0x80)
        dst.wb(MISC, 0x51, 0x42)
        for ns in (62_500_000, 16_000_000_000, 1_000_000_000):
            dst.step(ns)
        assert dst.rb(CHGR, 0x42) == 0 and dst.rb(CHGR, 6) == 7
        check_change_irq(dst)
        dst.wb(CHGR, 0x42, 1)
        assert dst.rb(CHGR, 6) == 0
        event(dst)
        assert dst.rb(CHGR, 6) == 5
        dst.reset_board()
        assert dst.rb(CHGR, 6) == 7
        dst.wb(CHGR, 0x42, 1)
        assert dst.rb(CHGR, 6) == 0


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", required=True, type=Path)
    options = parser.parse_args()
    options.qemu = str(options.qemu.resolve())
    options.machine = "tb371fc,ufs-enabled=off,spmi-profile=reference,usb-reference=on"
    options.base, options.qom_path, options.ee = CORE, "/machine/spmi", 0
    options.extra_qemu_args = ["-global", "qcom-pm8150-usb.test-pins=on"]
    with TemporaryDirectory() as tmp:
        with closing(USBRig(options, Path(tmp) / "src")) as source:
            exercise(source, options, Path(tmp))
    print("SMB5 termination, interlocks, migration, watchdog and reset passed")
