#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Enumerate the RC0 QCA6390 and start its firmware via QTest on a guarded, idle TCG board."""
import argparse
import base64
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
    assert r.r(WLAN + 0x10) == 0xfff00004 and r.r(WLAN + 0x14) == ABSENT
    r.w(WLAN + 0x14, 0)
    r.w(WLAN + 0x10, MEM)
    r.w(ECAM + 0x20, 0x60506040)
    r.command(f"writew {ECAM + 4:#x} 2")
    r.command(f"writew {WLAN + 4:#x} 2")
    assert r.r(MEM + 0x10) != 128
    r.window(1, 0, MEM, MEM + 0xfffff, MEM)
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
    r.w(bhi + 0x18, 1)      # no image: the transfer fails; no ring: the doorbell does nothing
    r.w(MEM + r.r(MEM + 0x18) + 20 * 8, 1)
    assert r.r(MEM + 0x48) == 0 and r.r(bhi + 0x2c) == 3 << 30 | 1 and r.r(bhi + 0x28) == 0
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


RAM, MSI = 0x81000000, 0x81fff000
SBL, IMAGE, VECTORS, CHANNELS, EVENTS, COMMANDS = (RAM + i * 0x100000 for i in range(6))
EVENT_RINGS, COMMAND_RING, OUT_RING, IN_RING = (RAM + 0x600000 + i * 0x10000 for i in range(4))
BUFFERS, FIRMWARE = RAM + 0x700000, RAM + 0x800000


class Driver:
    """What a host driver does, on the registers and rings only."""
    def __init__(self, r):
        self.r, self.commands, self.sent, self.received, self.transaction = r, 0, 0, 0, 0
        self.read_events = [0, 0]
        self.bhi, self.bhie = (MEM + r.r(MEM + off) for off in (0x28, 0x2c))
        self.doorbells = MEM + r.r(MEM + 0x18)

    def put(self, address, data):
        for i in range(0, len(data), 0x8000):
            part = data[i:i + 0x8000]
            self.r.command(f"b64write {address + i:#x} {len(part):#x} {base64.b64encode(part).decode()}")

    def get(self, address, size):
        return base64.b64decode(self.r.command(f"b64read {address:#x} {size:#x}")[-1])

    def vectors(self):
        value = self.r.r(DBI + 0x830)
        self.r.w(DBI + 0x830, value)
        return value

    def wait_vector(self, vector):
        seen = 0

        def check():
            nonlocal seen
            seen |= self.vectors()
            return seen >> vector & 1
        self.r.wait(check, f"MSI {vector}")

    def setup(self):
        r = self.r
        cap = WLAN + (r.r(WLAN + 0x70) >> 8 & 0xff)
        assert r.r(cap) & 0xff == 5 and r.r(cap) >> 17 & 7 == 5      # 32 vectors
        r.w(cap + 4, MSI)
        r.w(cap + 8, 0)
        r.w(cap + 12, 0)
        r.command(f"writew {cap + 2:#x} {1 | 5 << 4:#x}")
        for off, value in ((0x820, MSI), (0x824, 0), (0x82c, 0xffffffff), (0x828, 0xffffffff)):
            r.w(DBI + off, value)
        self.put(SBL, b"\x7fELF" + bytes(0x7fffc))
        self.put(IMAGE, b"\x7fELF" + bytes(0x90000 - 4))
        self.put(VECTORS, struct.pack("<4Q", IMAGE, 0x80000, IMAGE + 0x80000, 0x10000))
        self.put(CHANNELS, bytes(128 * 44))
        for number, direction, ring in ((20, 1, OUT_RING), (21, 2, IN_RING)):
            self.put(CHANNELS + 44 * number, struct.pack("<3I4Q", 1 | 2 << 8, direction, 1, ring, 0x400, ring, ring))
        for i in range(2):
            ring = EVENT_RINGS + i * 0x1000
            self.put(EVENTS + 44 * i, struct.pack("<3I4Q", 0, 1, i + 1, ring, 0x1000, ring, ring + 0xff0))
        self.put(COMMANDS, struct.pack("<3I4Q", 0, 0, 0, COMMAND_RING, 0x800, COMMAND_RING, COMMAND_RING))

    def soc(self, address, value=None):
        self.r.w(MEM + 0x310c, 1 << 30 | address >> 19)
        at = MEM + 0x80000 + (address & 0x7ffff)
        return self.r.r(at) if value is None else self.r.w(at, value)

    def load(self):
        r, bhi, bhie = self.r, self.bhi, self.bhie
        r.w(bhi + 8, SBL)
        r.w(bhi + 0xc, 0)
        r.w(bhi + 0x10, 0x80000)
        r.w(bhi + 0x18, 7)
        assert r.r(bhi + 0x2c) == 2 << 30 | 7
        self.wait_vector(0)
        assert r.r(bhi + 0x28) == 1 and r.r(MEM + 0x48) == 0x101       # SBL, READY
        for off, value in ((0x58, CHANNELS), (0x60, EVENTS), (0x68, COMMANDS)):
            r.w(MEM + off, value)
        r.w(MEM + 0x10, 128 | 2 << 16)
        r.w(MEM + 0x38, 0x200)
        assert self.events(0) == [(0, 0x20, 2, 0, 0), (0, 0x40, 1, 0, 0)]
        self.wait_vector(1)
        for off, value in ((0x2c, VECTORS), (0x30, 0), (0x34, 32), (0x3c, 9)):
            r.w(bhie + off, value)
        assert r.r(bhie + 0x44) == 2 << 30 | 9
        self.wait_vector(1)
        assert r.r(bhi + 0x28) == 2 and self.events(0) == [(0, 0x40, 2, 0, 0)]

    def events(self, ring):
        found = []
        context = EVENTS + 44 * ring
        base = EVENT_RINGS + ring * 0x1000
        end = struct.unpack("<Q", self.get(context + 28, 8))[0]
        while base + self.read_events[ring] != end:
            pointer, a, b = struct.unpack("<QII", self.get(base + self.read_events[ring], 16))
            found.append((pointer, b >> 16 & 0xff, a >> 24, b >> 24, a & 0xffff))
            self.read_events[ring] = (self.read_events[ring] + 16) % 0x1000
        return found

    def command(self, kind, channel):
        at = COMMAND_RING + 16 * self.commands
        self.commands += 1
        self.put(at, struct.pack("<QII", 0, 0, kind << 16 | channel << 24))
        self.r.w(MEM + 0x74, 0)
        self.r.w(MEM + 0x70, at + 16)
        [event] = self.events(0)
        assert event[0] == at and event[1] == 0x21 and event[3] == channel
        return event[2]

    def offer(self, count):
        for i in range(self.received, self.received + count):
            self.put(IN_RING + 16 * (i % 64), struct.pack("<QII", BUFFERS + 0x1000 * (i % 64), 0x1000, 2 << 16 | 1 << 9))
        self.offered = self.received + count
        self.r.w(self.doorbells + 21 * 8 + 4, 0)
        self.r.w(self.doorbells + 21 * 8, IN_RING + 16 * (self.offered % 64))

    def send(self, kind, body, port):
        packet = struct.pack("<8I", 1, kind, 1, 0x4000, 0, len(body), 7, port) + body + bytes(-len(body) & 3)
        at = OUT_RING + 16 * (self.sent % 64)
        self.sent += 1
        self.put(BUFFERS + 0x80000, packet)
        self.put(at, struct.pack("<QII", BUFFERS + 0x80000, len(packet), 2 << 16 | 1 << 9))
        self.r.w(self.doorbells + 20 * 8 + 4, 0)
        self.r.w(self.doorbells + 20 * 8, OUT_RING + 16 * (self.sent % 64))
        return at, len(packet)

    def packets(self):
        out = []
        for pointer, kind, code, channel, size in self.events(1):
            assert kind == 0x22 and code == 2
            if channel == 21:
                assert pointer == IN_RING + 16 * (self.received % 64)
                data = self.get(BUFFERS + 0x1000 * (self.received % 64), size)
                self.received += 1
                head = struct.unpack("<8I", data[:32])
                assert head[0] == 1 and head[2] == 7 and head[4] == 0
                out.append((head[1], data[32:32 + head[5]]))
        return out

    def qmi(self, message, *tlvs):
        self.transaction += 1
        body = b"".join(struct.pack("<BH", kind, len(v)) + v for kind, v in tlvs)
        self.send(1, struct.pack("<BHHH", 0, self.transaction, message, len(body)) + body, 1)
        out = []
        for kind, data in self.packets():
            assert kind == 1
            what, transaction, name, size = struct.unpack("<BHHH", data[:7])
            assert size == len(data) - 7
            values, rest = {}, data[7:]
            while rest:
                n = struct.unpack("<H", rest[1:3])[0]
                values[rest[0]] = rest[3:3 + n]
                rest = rest[3 + n:]
            out.append((what, transaction, name, values))
        assert out[0][:3] == (2, self.transaction, message)
        return struct.unpack("<HH", out[0][3][2]), out[0][3], out[1:]


def start_firmware(r):
    """From the reset card to the firmware's last modelled answer."""
    r.perst(True)
    r.w(WLAN + 0x10, MEM)
    r.w(WLAN + 0x14, 0)
    r.w(WLAN + 4, 2)
    r.window(0, 4, CONF, CONF + 0xfff, 1 << 24)
    r.window(1, 0, MEM, MEM + 0xfffff, MEM)
    d = Driver(r)
    d.setup()

    assert r.r(MEM + 0x224) >> 8 & 0xf == 2                        # hardware 2.0
    assert d.soc(0x1e081b0) == 0x111
    d.soc(0x1f80504, 5)
    assert d.soc(0x1f80504) == 5
    r.w(MEM + 0x3008, 1)
    r.w(MEM + 0x3008, 0)
    assert d.soc(0x1f80504) == 0 and r.r(MEM + 0x48) & 4
    r.w(MEM + 0x38, 2)
    assert r.r(MEM + 0x48) == 0 and r.r(MEM + 0x38) & 2 == 0

    # Without bus mastering the card cannot fetch anything, nor send an MSI.
    r.w(d.bhi + 8, SBL)
    r.w(d.bhi + 0x10, 0x80000)
    r.w(d.bhi + 0x18, 5)
    assert r.r(d.bhi + 0x2c) >> 30 == 3 and r.r(d.bhi + 0x28) == 0 and not d.vectors()
    r.w(WLAN + 4, 6)
    d.load()
    r.w(DBI + 0x82c, 0)
    assert not d.vectors() & ~7

    assert d.command(18, 22) == 0x11                                # a channel that is not there
    assert d.command(18, 20) == d.command(18, 21) == 1
    assert struct.unpack("<I", d.get(CHANNELS + 44 * 20, 4))[0] == 2 | 2 << 8
    d.offer(40)
    [(kind, body)] = d.packets()
    assert kind == 2 and body == struct.pack("<5I", 2, 0, 0, 0, 0)  # HELLO
    d.send(2, struct.pack("<5I", 2, 0, 0, 0, 0), 0xfffffffe)
    [(kind, body)] = d.packets()
    assert kind == 4 and body == struct.pack("<5I", 4, 0x45, 0x101, 7, 1)

    assert d.qmi(0x20, (0x10, b"\1")) == ((0, 0), {2: bytes(4)}, [])
    status, _, [(what, _, name, values)] = d.qmi(0x34, (0x10, bytes(4)))
    assert status == (0, 0) and what == 4 and name == 0x35 and values[1][0] == 2
    wanted = [struct.unpack("<IIB", values[1][1 + 9 * i:10 + 9 * i]) for i in range(2)]
    assert wanted == [(7 << 20, 1, 0), (512 << 10, 4, 0)]
    given = b"\2" + b"".join(struct.pack("<QIIB", FIRMWARE + (i << 23), *wanted[i]) for i in range(2))
    assert d.qmi(0x36, (1, given[:-17]))[0] == (1, 1)
    status, _, [(what, _, name, _)] = d.qmi(0x36, (1, given.replace(struct.pack("<Q", FIRMWARE + (1 << 23)),
                                                                   struct.pack("<Q", 0x80200000))))
    assert status == (0, 0) and what == 4 and name == 0x37
    status, values, _ = d.qmi(0x24)
    assert status == (0, 0) and values[0x11] == struct.pack("<I", 255)
    assert d.qmi(0x25, (1, b"\1"), (0x13, struct.pack("<H", 8) + bytes(8)), (0x14, b"\1"))[0] == (0, 0)
    assert d.qmi(0x25, (1, b"\1"), (0x13, struct.pack("<H", 9) + bytes(8)))[0] == (1, 1)
    status, _, [(what, _, name, _)] = d.qmi(0x3c, (1, struct.pack("<Q", FIRMWARE)), (2, struct.pack("<I", 4096)))
    assert status == (0, 0) and what == 4 and name == 0x38
    assert d.qmi(0x23)[0] == d.qmi(0x2f)[0] == (0, 0)
    assert d.qmi(0x22, (1, bytes(4)))[0] == (1, 94)                 # no radio: not supported

    assert d.command(17, 20) == 1
    d.send(2, bytes(20), 0xfffffffe)
    assert r.r(MEM + 0x48) == 0xff04                                # a stopped channel is an error
    r.perst(False)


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
                    if enabled:
                        start_firmware(rig)
                assert rig.p.returncode == 0
                if enabled:
                    log = (root / "qemu.stderr").read_text()
                    for text in ("no boot image by BHI", "channel doorbell before M0",
                                 "WLFW request 0x22 is not modelled"):
                        assert f"qcom-qca6390: {text}" in log
            except BaseException:
                print((root / "qemu.stderr").read_text(), file=sys.stderr)
                raise
    print("PASS: PCIe off, empty RC0, QCA6390 ECAM/CFG0, INTx masking, BAR0, reset, MSI, firmware start and QMI")
