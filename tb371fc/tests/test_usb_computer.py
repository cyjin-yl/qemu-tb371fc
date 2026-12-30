#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""The modeled computer at the other end of the USB cable, against a small gadget driver.

The driver below is the guest: it owns the event ring, the endpoints and the
transfers, all through the controller's registers. The computer must enumerate
it and then move bytes of its serial port and frames of its network card.
"""
import argparse
import json
from pathlib import Path
import socket
import struct
import tempfile
import traceback

from test_spmi_pmic_arb import CORE
from test_usb_reference import (ACTIVE, DALEPENA, DCFG, DCTL, DEVTEN, GCTL, RAM_DATA, RAM_EVENT, RAM_TRB, RUN, USBRig)

if not __debug__:
    raise SystemExit("Acceptance requires assertions; do not use -O.")

SETUP, DATA, STATUS2, STATUS3, NORMAL = 2, 5, 3, 4, 1
DEVICE = bytes([18, 1, 0, 2, 0xef, 2, 1, 64, 9, 0x12, 0x1f, 0x37, 1, 1, 0, 0, 0, 1])
FUNCTIONS = bytes([
    8, 11, 0, 2, 2, 2, 1, 0, 9, 4, 0, 0, 0, 2, 2, 1, 0, 9, 4, 1, 0, 2, 10, 0, 0, 0,
    7, 5, 1, 2, 0, 2, 0, 7, 5, 0x81, 2, 0, 2, 0,
    8, 11, 2, 2, 2, 6, 0, 0, 9, 4, 2, 0, 0, 2, 6, 0, 0, 9, 4, 3, 0, 0, 10, 0, 0, 0,
    9, 4, 3, 1, 2, 10, 0, 0, 0, 7, 5, 3, 2, 0, 2, 0, 7, 5, 0x83, 2, 0, 2, 0])
CONFIG = struct.pack("<BBHBBBBB", 9, 2, 9 + len(FUNCTIONS), 4, 1, 0, 0xc0, 50) + FUNCTIONS
SERIAL_OUT, SERIAL_IN, NET_OUT, NET_IN = 2, 3, 6, 7


class Gadget(USBRig):
    """One transfer at a time on each endpoint, as xnu's console driver does."""

    def begin(self, deny=()):
        self.deny, self.requests, self.position, self.ended = deny, [], 0, {}
        self.enable_port()
        self.uw(GCTL, 2 << 12)
        self.ring(size=4096)
        self.uw(DCFG, 0)
        self.uw(DEVTEN, 7)
        for ep in (0, 1):
            self.endpoint(ep)
        self.arm_setup()
        self.uw(DCTL, RUN)

    def endpoint(self, ep, maxpacket=64):
        self.epcmd(ep, 1, p0=maxpacket << 3 | (4 if ep > 1 else 0), p1=(5 << 8) | (ep << 25))
        self.epcmd(ep, 2, p0=1)
        self.uw(DALEPENA, self.ur(DALEPENA) | (1 << ep))

    def epcmd(self, ep, cmd, p0=0, p1=0, p2=0, **unused):
        reg = 0xc800 + ep * 16
        for off, value in ((0, p2), (4, p1), (8, p0)):
            self.uw(reg + off, value)
        self.uw(reg + 12, cmd | ACTIVE)
        self.step(1000)
        value = self.ur(reg + 12)
        assert not value & (ACTIVE | 0xf000), (ep, cmd, hex(value))

    def transfer(self, ep, kind, data=b"", size=None):
        trb, buffer = RAM_TRB + ep * 0x100, RAM_DATA + ep * 0x1000
        if data:
            self.memwrite(buffer, data)
        self.memwrite(trb, struct.pack("<QII", buffer, len(data) if size is None else size, 1 | 2 | kind << 4 | 1 << 11))
        self.epcmd(ep, 6, p0=trb >> 32, p1=trb & 0xffffffff)

    def received(self, ep, size):
        left = struct.unpack("<I", self.memread(RAM_TRB + ep * 0x100 + 8, 4))[0] & 0xffffff
        return self.memread(RAM_DATA + ep * 0x1000, size - left) if size - left else b""

    def arm_setup(self):
        self.phase = "setup"
        self.transfer(0, SETUP, size=8)

    def run(self, until, rounds=400):
        """Handle events until the condition holds."""
        for _ in range(rounds):
            count = self.ur(0xc40c)
            while count:
                event = struct.unpack("<I", self.memread(RAM_EVENT + self.position, 4))[0]
                self.position = (self.position + 4) % 4096
                self.uw(0xc40c, 4)
                count -= 4
                self.event(event)
            if until():
                return
            self.step(1_000_000)
        raise AssertionError(("no progress", self.phase, self.requests, self.ended))

    def event(self, event):
        if event & 1:
            if event >> 8 & 31 == 1:
                self.requests.append("reset")
                if self.phase != "setup":   # as in Linux and xnu: a waiting SETUP transfer survives
                    self.arm_setup()
            return
        ep, kind = event >> 1 & 31, event >> 6 & 15
        if ep > 1:
            assert kind == 1
            self.ended[ep] = self.ended.get(ep, 0) + 1
        elif kind == 3 and self.phase == "setup":
            pass    # the host asked for the status of a request that was refused meanwhile
        elif kind == 3:
            assert event >> 12 & 15 == 2 and (self.phase, ep) in (("status2", 1), ("status3-in", 1), ("status3-out", 0))
            self.transfer(ep, STATUS2 if self.phase == "status2" else STATUS3, size=0)
            self.phase = "status"
        elif self.phase == "setup":
            self.request(self.received(0, 8))
        elif self.phase == "data-in":
            self.phase = "status3-out"
        elif self.phase == "data-out":
            self.requests.append(self.received(0, 7))
            self.phase = "status3-in"
        else:
            assert self.phase == "status", self.phase
            self.arm_setup()

    def request(self, setup):
        kind, code, value, index, size = struct.unpack("<BBHHH", setup)
        self.requests.append((kind, code, value, index, size))
        if code in self.deny:
            self.epcmd(0, 4)
            self.arm_setup()
        elif code == 6:
            self.phase = "data-in"
            self.transfer(1, DATA, {1: DEVICE, 2: CONFIG}[value >> 8][:size])
        elif code == 0x20:
            self.phase = "data-out"
            self.transfer(0, DATA, size=7)
        else:
            if code == 9:
                for ep in (SERIAL_OUT, SERIAL_IN, NET_OUT, NET_IN):
                    self.endpoint(ep, 512)
            self.phase = "status2"


def ready(r):
    r.run(lambda: r.requests and r.requests[-1][1:2] == (0x43,) and r.phase == "setup")


def enumerates_like_linux(r):
    r.begin()
    ready(r)
    assert r.requests == ["reset", (0x80, 6, 0x100, 0, 18), (0, 5, 5, 0, 0), (0x80, 6, 0x200, 0, 9),
                          (0x80, 6, 0x200, 0, len(CONFIG)), (0, 9, 1, 0, 0), (0x21, 0x20, 0, 0, 7),
                          bytes([0, 0xc2, 1, 0, 0, 0, 8]), (0x21, 0x22, 3, 0, 0), (1, 11, 1, 3, 0),
                          (0x21, 0x43, 0xe, 2, 0)], r.requests


def serial_port_both_ways(r):
    r.begin()
    ready(r)
    r.transfer(SERIAL_IN, NORMAL, b"boot log\n" * 50)
    r.run(lambda: r.ended.get(SERIAL_IN))
    assert r.serial.recv(4096) == b"boot log\n" * 50
    r.serial.sendall(b"ps\n")
    r.transfer(SERIAL_OUT, NORMAL, size=512)
    r.run(lambda: r.ended.get(SERIAL_OUT))
    assert r.received(SERIAL_OUT, 512) == b"ps\n"


def network_frames_both_ways(r):
    r.begin()
    ready(r)
    frame = bytes(n * 7 & 255 for n in range(1514))
    r.transfer(NET_IN, NORMAL, frame)
    r.run(lambda: r.ended.get(NET_IN))
    assert r.wire.recv(4096) == frame
    # Two frames wait for the driver; the second one is a whole number of packets.
    r.wire.sendto(frame, r.wire_peer)
    r.wire.sendto(frame[:1024], r.wire_peer)
    for size in (1514, 1024):
        r.ended.clear()
        r.transfer(NET_OUT, NORMAL, size=2048)
        r.run(lambda: r.ended.get(NET_OUT))
        assert r.received(NET_OUT, 2048) == frame[:size]


def nothing_moves_without_a_transfer(r):
    r.begin()
    ready(r)
    r.serial.sendall(b"x")
    r.wire.sendto(bytes(60), r.wire_peer)
    for _ in range(50):
        r.step(1_000_000)
    assert r.ur(0xc40c) == 0 and not r.ended


def stalled_functions_stay_unused(r):
    r.begin(deny=(11, 0x43))
    ready(r)
    r.transfer(NET_IN, NORMAL, bytes(60))
    r.transfer(SERIAL_IN, NORMAL, b"still here")
    r.run(lambda: r.ended.get(SERIAL_IN))
    assert r.serial.recv(100) == b"still here" and not r.ended.get(NET_IN)


TESTS = (enumerates_like_linux, serial_port_both_ways, network_frames_both_ways, nothing_moves_without_a_transfer,
         stalled_functions_stay_unused)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.qemu = str(args.qemu.resolve())
    args.base, args.qom_path, args.ee = CORE, "/machine/usb0", 0
    args.machine = "tb371fc,ufs-enabled=off,gcc-boot-configured=off,spmi-profile=reference,usb-reference=on"
    args.out.mkdir(parents=True, exist_ok=False)
    checks = []
    for index, test in enumerate(TESTS):
        item, rig = {"name": test.__name__, "passed": False}, None
        with tempfile.TemporaryDirectory() as place, socket.socket(socket.AF_UNIX) as listener, \
                socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as wire:
            listener.bind(place + "/serial")
            listener.listen(1)
            wire.bind(place + "/computer")
            wire.settimeout(10)
            args.extra_qemu_args = [
                "-global", "qcom-pm8150-usb.test-pins=on", "-d", "unimp,guest_errors",
                "-chardev", f"socket,id=serial,path={place}/serial",
                "-netdev", f"dgram,id=wire,local.type=unix,local.path={place}/tablet,"
                           f"remote.type=unix,remote.path={place}/computer",
                "-device", "qcom-sm8250-usb-computer,chardev=serial,netdev=wire"]
            try:
                rig = Gadget(args, args.out / f"{index:02d}")
                rig.serial, rig.wire, rig.wire_peer = listener.accept()[0], wire, place + "/tablet"
                rig.serial.settimeout(10)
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
    (args.out / "report.json").write_text(json.dumps({"schema": "tb371fc-usb-computer-v1", "checks": checks}, indent=1))
    raise SystemExit(0 if all(c["passed"] for c in checks) else 1)


if __name__ == "__main__":
    main()
