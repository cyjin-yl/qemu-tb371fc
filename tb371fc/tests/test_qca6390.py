#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Enumerate the RC0 QCA6390 via QTest on a guarded, idle TCG board."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time

from test_pcie_sm8250 import (CONF, DBI, GCC, IATU, PARF, PHY, VOTE, PcieRig,
                              connect, parf_setup, power_and_clocks)

BOARD = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BOARD / "scripts"))
from model_only import validate_command  # noqa: E402

ECAM, WLAN, MEM = 0x68000000, 0x68100000, 0x60400000
ABSENT = 0xffffffff


class WlanRig(PcieRig):
    def __init__(self, qemu, directory, enabled, *, pcie=True):
        self.irq, self.events, self.connections = {}, [], []
        self.runtime = tempfile.TemporaryDirectory(prefix="qca6390-")
        run = Path(self.runtime.name)
        self.log = (directory / "qemu.stderr").open("wb")
        try:
            idle = run / "idle.bin"
            idle.write_bytes(struct.pack("<II", 0xd503207f, 0x17ffffff))  # WFI, B -4
            machine = "tb371fc,ufs-enabled=off,gcc-boot-configured=off"
            machine += ",pcie-reference=on" if pcie else ",pcie-reference=off"
            if enabled:
                machine += ",qca6390=on"
            cmd = [str(qemu), "-M", machine, "-accel", "tcg,thread=single",
                   "-m", "128M", "-smp", "8", "-display", "none", "-serial", "none",
                   "-monitor", "none", "-S", "-d", "unimp,guest_errors",
                   "-global", "qcom-adreno-a650.sp-backend=cpu",
                   "-device", f"loader,file={idle},addr=0x80200000,cpu-num=0,force-raw=on",
                   "-qtest", f"unix:{run}/qtest,server=on,wait=off", "-qtest-log", "/dev/null",
                   "-qmp", f"unix:{run}/qmp,server=on,wait=off"]
            validate_command(cmd)
            self.p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                                      stdout=subprocess.DEVNULL, stderr=self.log)
            for channel in ("qtest", "qmp"):
                self.connections.append(connect(run / channel, self.p))
            self.q, self.m = (c.makefile("rwb", buffering=0) for c in self.connections)
            assert "QMP" in json.loads(self.m.readline())
            self.monitor("qmp_capabilities")
            self.monitor("cont")
        except BaseException:
            self.close()
            raise

    def step(self, ns=20_000):
        # TCG owns the virtual clock. Poll the actual status after each delay.
        time.sleep(ns / 1e9)
        assert self.monitor("query-status")["running"]

    def window(self, index, kind, base, limit, target):
        addr = IATU + index * 0x200
        self.w(addr + 4, 0)
        for i, value in enumerate((kind, 0, base, 0, limit, target, 0)):
            self.w(addr + 4 * i, value)
        self.w(addr + 4, 1 << 31)
        assert self.r(addr + 4) == 1 << 31


def enumerate_rc0(r, enabled):
    power_and_clocks(r)
    parf_setup(r)
    for item in json.loads((BOARD / "data/pcie-sm8250-phy.json").read_text())["sequence"]:
        r.w(PHY + item["offset"], item["value"])
    r.w(GCC + VOTE, 0x3f)
    r.wait(lambda: r.r(PHY + 0x814) == 0, "PCS ready")
    r.w(DBI + 0x18, 0x10100)
    r.w(PARF + 0x1b0, 0x100)
    r.window(0, 4, CONF, CONF + 0xfff, 1 << 24)
    assert r.r(CONF) == ABSENT
    r.perst(True)
    if not enabled:
        assert r.r(CONF) == ABSENT and r.r(PARF + 0x1b0) & 0x3f == 0
        return

    assert r.r(PARF + 0x1b0) & 0x3f == 0x11
    assert r.r(ECAM) == 0x010817cb and r.r(ECAM + 8) >> 8 == 0x060400
    assert r.r(ECAM + 0x18) == 0x10100
    assert r.r(ECAM + 0x1000) == ABSENT and r.r(ECAM + 0x72c) == 0
    assert r.r(WLAN) == r.r(CONF) == 0x110117cb
    assert r.r(WLAN + 8) == 0x02800000 and r.r(WLAN + 0x2c) == 0x010817cb
    assert r.r(WLAN + 0x34) & 0xff == 0x70 and r.r(WLAN + 0x70) & 0xff == 0x10
    assert r.r(WLAN + 0x1000) == r.r(WLAN + 0x8000) == ABSENT
    r.w(IATU + 4, 0)
    assert r.r(WLAN) == ABSENT
    r.window(0, 4, CONF, CONF + 0xfff, 1 << 24)
    r.w(ECAM + 0x18, 0)
    assert r.r(WLAN) == ABSENT
    r.w(ECAM + 0x18, 0x10100)

    r.w(WLAN + 0x10, ABSENT)
    r.w(WLAN + 0x14, ABSENT)
    assert r.r(WLAN + 0x10) == 0xffe00004 and r.r(WLAN + 0x14) == ABSENT
    r.w(WLAN + 0x14, 0)
    r.w(WLAN + 0x10, MEM)
    r.w(ECAM + 0x20, 0x60506040)
    r.command(f"writew {ECAM + 4:#x} 2")
    r.command(f"writew {WLAN + 4:#x} 2")
    assert r.r(MEM + 0x10) != 128
    r.window(1, 0, MEM, MEM + 0x1fffff, MEM)
    assert r.r(MEM + 0x10) == 128

    for reg in (ECAM + 4, WLAN + 4, ECAM + 0x20):
        old = r.r(reg)
        r.w(reg, 0)
        assert r.r(MEM + 0x10) != 128
        r.w(reg, old)
        assert r.r(MEM + 0x10) == 128

    bhi = MEM + r.r(MEM + 0x28)
    assert bhi == MEM + 0x1000 and r.r(MEM + 0x48) == r.r(bhi + 0x2c) == 0
    r.w(MEM + 0x58, 0x80400000)
    r.w(bhi + 8, 0x80500000)
    assert r.r(MEM + 0x58) == 0x80400000 and r.r(bhi + 8) == 0x80500000
    r.w(bhi + 0x18, 1)
    r.w(MEM + r.r(MEM + 0x18) + 20 * 8, 1)
    assert r.r(MEM + 0x48) == r.r(bhi + 0x2c) == 0
    r.w(MEM + 0x38, 2)
    assert r.r(MEM + 0x58) == r.r(bhi + 8) == 0
    r.w(bhi + 8, 0x80500000)
    r.perst(False)
    assert r.r(WLAN) == ABSENT and r.r(MEM + 0x10) != 128
    r.perst(True)
    assert r.r(WLAN + 0x10) == 4 and r.r(WLAN + 4) & 2 == 0
    r.w(WLAN + 0x10, MEM)
    r.w(WLAN + 4, 2)
    assert r.r(MEM + 0x10) == 128 and r.r(bhi + 8) == 0

    # WinPE masks INTx, but this endpoint has no INTx pin or map_irq. Windows
    # may change the Command bit while all pins are low.
    assert (r.r(WLAN + 0x3c) >> 8) & 0xff == 0
    for command in (0x402, 0x002, 0x400, 0, 0x002):
        r.command(f"writew {WLAN + 4:#x} {command:#x}")
        config = r.r(WLAN + 4)
        assert config == r.r(CONF + 4)
        assert config & 0xffff == command and not config & (1 << 19)
        assert (r.r(MEM + 0x10) == 128) == bool(command & 2)
    r.perst(False)
    assert r.r(WLAN) == ABSENT and r.r(MEM + 0x10) != 128


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    args = parser.parse_args()
    for pcie, enabled in ((False, False), (True, False), (True, True)):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            try:
                with closing(WlanRig(args.qemu.resolve(), root, enabled, pcie=pcie)) as rig:
                    assert rig.monitor("query-status")["running"]
                    children = rig.monitor("qom-list", {"path": "/machine"})
                    assert any(c["name"] == "pcie0" for c in children) == pcie
                    if pcie:
                        enumerate_rc0(rig, enabled)
                assert rig.p.returncode == 0
                if enabled:
                    log = (root / "qemu.stderr").read_text()
                    for off in (0x1018, 0x4a0):
                        assert f"qcom-qca6390: unsupported write at {off:#x}" in log
            except BaseException:
                print((root / "qemu.stderr").read_text(), file=sys.stderr)
                raise
    print("PASS: PCIe off, empty RC0, QCA6390 ECAM/CFG0, INTx masking, BAR0, reset and unsupported doorbells")
