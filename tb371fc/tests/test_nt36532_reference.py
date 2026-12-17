#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise host input -> NT36532 SPI -> GENI DMA -> TLMM interrupt."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import tempfile
import traceback

from test_geni_migration import wait_migration
from test_geni_spi_sm8250 import (SpiRig, clocks_on, configure, clear, begin,
                                feed, drain, smmu, dma_descriptor,
                                TX_IOVA, RX_IOVA, TX_PA, RX_PA)
from test_ufs_sm8250 import connect, sha

if not __debug__:
    raise SystemExit("Run without -O: assertions are acceptance checks")

DEVICE = "/machine/nt36532"
EVENT = 0x125800
TLMM = 0x0F000000
# Filled from the source-bound SM8250 TLMM pin table, not a linear GPIO guess.
RESET = TLMM + 0x538000
IRQ = TLMM + 0x944000
SRAM_DATA = b"actual SPI data"
NO_PEN = b"\xff" + bytes(12) + b"\x01"
RELEASE = bytes(65) + NO_PEN + bytes(29)


class TouchRig(SpiRig):
    def __init__(self, qemu, directory, *, enabled=True, incoming=False):
        self.d = directory
        self.irq, self.events, self.connections = {}, [], []
        self.clock_ns = 0
        self.runtime = tempfile.TemporaryDirectory(prefix="nvt-")
        run = Path(self.runtime.name)
        self.log = (directory / "qemu.stderr").open("wb")
        machine = "tb371fc,ufs-enabled=off,gcc-boot-configured=off,geni-spi-reference=on"
        if enabled:
            machine += ",nt36532-reference=on"
        self.cmd = [str(qemu), "-M", machine, "-accel", "qtest", "-m", "128M",
                    "-display", "none", "-serial", "null", "-monitor", "none",
                    "-qtest", f"unix:{run}/qtest,server=on,wait=off",
                    "-qtest-log", "/dev/null", "-qmp",
                    f"unix:{run}/qmp,server=on,wait=off", "-S",
                    "-d", "unimp,guest_errors"]
        if incoming:
            self.cmd += ["-incoming", "defer"]
        self.p = subprocess.Popen(self.cmd, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=self.log)
        try:
            q = connect(run / "qtest", self.p)
            self.connections.append(q)
            self.q = q.makefile("rwb", buffering=0)
            m = connect(run / "qmp", self.p)
            self.connections.append(m)
            self.m = m.makefile("rwb", buffering=0)
            assert "QMP" in json.loads(self.m.readline())
            self.monitor("qmp_capabilities")
            self.command("irq_intercept_out /machine/tlmm sysbus-irq")
        except BaseException:
            self.close()
            raise

    def touch_prop(self, name):
        return self.monitor("qom-get", {"path": DEVICE, "property": name})

    def pointer(self, x, y, down):
        self.monitor("cont")
        try:
            self.monitor("input-send-event", {"events": [
                {"type": "abs", "data": {"axis": "x", "value": x}},
                {"type": "abs", "data": {"axis": "y", "value": y}},
                {"type": "btn", "data": {"button": "left", "down": down}},
            ]})
        finally:
            self.monitor("stop")

    def spi(self, data):
        configure(self)
        begin(self, 3, len(data))
        feed(self, data)
        self.step(1_000_000)
        out = drain(self)
        assert self.reg(0x610) & 1, "GENI transaction did not finish"
        clear(self)
        return out

    def page(self, address):
        self.spi(bytes((0xff, (address >> 15) & 255, (address >> 7) & 255)))

    def nread(self, address, length):
        self.page(address)
        assert length <= 62
        return self.spi(bytes((address & 0x7f, 0)) + bytes(length))[2:]

    def nwrite(self, address, data):
        self.page(address)
        self.spi(bytes(((address & 0x7f) | 0x80,)) + data)

    def start_report(self):
        self.page(EVENT)
        configure(self, dma=True)
        data = bytes(110)
        self.write(TX_PA, data)
        self.write(RX_PA, b"\xcc" * len(data))
        begin(self, 3, len(data))
        dma_descriptor(self, True, TX_IOVA, len(data))
        dma_descriptor(self, False, RX_IOVA, len(data))

    def finish_report(self):
        self.step(1_000_000)
        assert self.reg(0x610) & 1 and self.reg(0xc40) & 1 and self.reg(0xd40) & 1
        data = self.read(RX_PA, 110)[2:]
        clear(self)
        return data

    def report(self):
        self.start_report()
        return self.finish_report()


def decode(data):
    assert len(data) == 108
    assert sum(data[:65]) & 255 == 0, "vendor checksum rejected"
    assert data[65:79] == NO_PEN, "expected an explicit no-pen report"
    assert sum(data[65:79]) & 255 == 0, "pen checksum rejected"
    return {"id": data[0] >> 3, "state": data[0] & 7,
            "x": int.from_bytes(data[1:3], "big"),
            "y": int.from_bytes(data[3:5], "big"),
            "width": data[5], "pressure": data[98]}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--qemu", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    args.qemu, args.out = args.qemu.resolve(), args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    result = {"qemu_sha256": sha(args.qemu), "test_sha256": sha(__file__),
              "checks": [], "passed": False,
              "firmware_execution_claimed": False}
    r = None

    def check(name, value, detail=None):
        result["checks"].append({"name": name, "passed": bool(value), "detail": detail})
        assert value, name

    def start(name, **kwargs):
        nonlocal r
        d = args.out / name
        d.mkdir()
        r = TouchRig(args.qemu, d, **kwargs)
        return r

    def close():
        nonlocal r
        if r:
            old, r = r, None
            old.close()
            check(old.d.name + "-clean-exit", old.p.returncode == 0)

    try:
        start("default-off", enabled=False)
        check("opt-in-only", not any(x["name"] == "nt36532"
              for x in r.monitor("qom-list", {"path": "/machine"})))
        close()
        start("input-spi-dma-tlmm")
        clocks_on(r)
        smmu(r)
        check("reset-floating-does-not-hold", not r.touch_prop("reset-held"))
        check("driver-identification", r.nread(0x1fb104, 6) ==
              bytes.fromhex("ffffff326503"))
        r.nwrite(0x1fb104, bytes(6))
        check("driver-zero-write-cannot-overwrite-rom", r.nread(0x1fb104, 6) ==
              bytes.fromhex("ffffff326503"))
        check("single-chip-selector", r.nread(0x1fb12c, 1) == b"\x01")
        r.nwrite(0x100080, SRAM_DATA)
        check("sram-write-readback", r.nread(0x100080, len(SRAM_DATA)) == SRAM_DATA)
        r.nwrite(0x1fb50d, b"\x01")
        check("boot-request-retained", r.nread(0x1fb50d, 1) == b"\x01")
        check("boot-request-does-not-fake-fw-ready", r.nread(EVENT + 0x60, 6) == bytes(6)
              and not r.touch_prop("firmware-executed"))
        check("no-fabricated-crc-done", r.nread(0x1fb533, 1) == b"\0")
        check("unimplemented-xdata-is-open-bus", r.nread(0x600000, 4) == b"\xff" * 4)
        # Configure the real TLMM GPIO68 as rising edge routed to KPSS.
        r.w(IRQ + 8, 0x75)
        r.w(IRQ + 12, 0)
        r.pointer(0x7fff, 0x7fff, True)
        check("host-input-raises-real-gpio-and-tlmm-irq",
              r.touch_prop("report-pending") and r.r(IRQ + 4) & 1
              and r.r(IRQ + 12) == 1)
        # A short read must not consume an entire touch packet.
        prefix = r.nread(EVENT, 6)
        check("short-read-retains-pending-report", prefix[0] == 10
              and r.touch_prop("report-pending"))
        data = r.report()
        point = decode(data)
        check("vendor-parser-decodes-full-dma-report", point == {
            "id": 1, "state": 2, "x": 18400, "y": 29440,
            "width": 1, "pressure": 1}, point)
        check("complete-packet-retires-irq", not r.touch_prop("report-pending")
              and not r.r(IRQ + 4) & 1)
        check("pen-format-only-in-event-stream", r.nread(EVENT + 65, 1) == b"\0")
        r.w(IRQ + 12, 0)
        check("tlmm-acknowledges-edge", r.r(IRQ + 12) == 0)
        r.pointer(0, 0, False)
        check("release-publishes-next-edge", r.r(IRQ + 12) == 1)
        release = r.report()
        check("release-clears-contact", decode(release)["id"] == 0 and release == RELEASE)
        r.w(IRQ + 12, 0)
        # A tap may finish before the guest even starts its first SPI read.
        r.pointer(0x7fff, 0, False)
        check("hover-does-not-occupy-input", not r.touch_prop("report-pending")
              and r.r(IRQ + 12) == 0)
        r.pointer(0x7fff, 0x7fff, True)
        r.pointer(0, 0, False)
        check("tap-short-read-keeps-press", r.nread(EVENT, 6) == data[:6]
              and r.touch_prop("report-pending") and r.r(IRQ + 12) == 1)
        r.w(IRQ + 12, 0)
        check("tap-first-edge-acknowledged", r.r(IRQ + 12) == 0)
        check("tap-delivers-press-before-release", r.report() == data)
        check("tap-release-has-fresh-edge", r.touch_prop("report-pending")
              and r.r(IRQ + 4) & 1 and r.r(IRQ + 12) == 1)
        r.w(IRQ + 12, 0)
        check("tap-release-retires-once", r.report() == RELEASE
              and not r.touch_prop("report-pending") and not r.r(IRQ + 4) & 1
              and r.r(IRQ + 12) == 0)
        r.pointer(0, 0, True)
        r.start_report()
        r.step(10_000)
        check("partial-dma-remains-active", r.prop("command-active"))
        r.pointer(0x7fff, 0x7fff, True)
        r.w(IRQ + 12, 0)
        old_packet = r.finish_report()
        old = decode(old_packet)
        check("report-snapshot-is-not-torn", old == dict(point, x=0, y=0))
        check("new-frame-during-read-retained-and-reasserted",
              r.touch_prop("report-pending") and r.r(IRQ + 12) == 1)
        check("next-read-delivers-new-frame", decode(r.report())["x"] == 18400)
        # A fresh press must not overwrite an unread release either.
        r.pointer(0x7fff, 0x7fff, False)
        r.pointer(0, 0, True)
        check("release-before-next-press", r.report() == RELEASE
              and r.touch_prop("report-pending"))
        # Migrate an unread press, its deferred release and SRAM together.
        r.pointer(0x7fff, 0x7fff, False)
        migration = args.out / "pending.migration"
        clock = r.clock_ns
        r.monitor("migrate", {"uri": "file:" + str(migration)})
        check("pending-migration-sent", wait_migration(r)["status"] == "completed")
        close()
        start("migration-receiver", incoming=True)
        r.monitor("migrate-incoming", {"uri": "file:" + str(migration)})
        check("pending-migration-received", wait_migration(r)["status"] == "completed")
        r.monitor("cont")
        r.clock_ns = int(r.command(f"clock_set {clock}")[0], 0)
        r.monitor("stop")
        r.w(IRQ + 12, 0)
        check("migration-clears-previous-edge", r.r(IRQ + 12) == 0)
        check("migration-preserves-pending-input", r.touch_prop("report-pending")
              and r.report() == old_packet)
        check("migration-preserves-deferred-release", r.r(IRQ + 12) == 1
              and r.touch_prop("report-pending") and r.report() == RELEASE
              and not r.touch_prop("report-pending") and not r.r(IRQ + 4) & 1)
        check("migration-preserves-sram", r.nread(0x100080, len(SRAM_DATA)) == SRAM_DATA)
        # The source says reset GPIO56 is active-low. Drive through TLMM.
        r.w(RESET, 1 << 9)
        r.w(RESET + 4, 0)
        check("tlmm-reset-holds-real-endpoint", r.touch_prop("reset-held"))
        r.pointer(0x7fff, 0x7fff, True)
        check("reset-suppresses-input", not r.touch_prop("report-pending"))
        r.w(RESET + 4, 2)
        check("reset-release-restores-identity", not r.touch_prop("reset-held")
              and r.nread(0x1fb104, 6) == bytes.fromhex("ffffff326503"))
        check("reset-clears-the-entire-report", r.report() == bytes(108))
        check("hardware-reset-clears-sram", r.nread(0x100080, len(SRAM_DATA)) == bytes(len(SRAM_DATA)))
        for command in (0x11, 0x13):
            r.pointer(0x7fff, 0x7fff, True)
            if command == 0x13:
                r.pointer(0, 0, False)
            check(f"contact-before-{command:02x}", r.touch_prop("report-pending"))
            r.nwrite(EVENT + 0x50, bytes([command]))
            r.w(IRQ + 12, 0)
            r.pointer(0x7fff, 0x7fff, True)
            check(f"sleep-{command:02x}-clears-and-suppresses-contact",
                  not r.touch_prop("report-pending") and r.report() == bytes(108)
                  and not r.r(IRQ + 4) & 1 and r.r(IRQ + 12) == 0)
            r.nwrite(0x1fb43e, b"\x69")
            r.pointer(0, 0, True)
            check(f"reset-after-{command:02x}-restores-input",
                  r.report() == old_packet and not r.touch_prop("report-pending"))
        check("no-firmware-execution-claim-after-reset", not r.touch_prop("firmware-executed"))
        close()
        result["passed"] = True
    except BaseException:
        result["error"] = traceback.format_exc()
    finally:
        if r:
            r.close()
        (args.out / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({"passed": result["passed"], "checks": len(result["checks"]),
                      "result": str(args.out / "result.json")}))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
