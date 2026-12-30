#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Actual GENI SPI FIFO, SMMU DMA, clock/reset, IRQ and migration checks.

Synthetic buffers and an empty SSI bus only. Digital internal loopback checks
data movement; no touchscreen identity, firmware or electrical state is supplied.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import struct
import subprocess
import tempfile
import time
import traceback

from test_geni_migration import wait_migration
from test_ufs_migration import section_body
from test_ufs_sm8250 import Rig, connect, sha

if not __debug__:
    raise SystemExit("Acceptance checks require assertions; do not use -O.")

ROOT = Path(__file__).resolve().parents[2]
SE, GCC, APPS, CB = 0x00880000, 0x00100000, 0x15000000, 0x15080000
WRAPPER_VERSION_ADDRESS, WRAPPER_VERSION = 0x008C0004, 0x20050000
VOTE, RCG, CFG, RESET = 0x52010, 0x1E010, 0x1E014, 0x1E000
TABLE, TX_PA, RX_PA = 0x82000000, 0x80010000, 0x80020000
TX_IOVA, RX_IOVA = 0x10000, 0x20000
M_DONE, M_CANCEL, M_ABORT = 1, 16, 32
M_RX_LAST, M_TX_WM = 1 << 27, 1 << 30
PROFILE_NAME = "tb371fc/geni-spi-reference-config"
DEVICE = "/machine/geni-spi-se14"


class SpiRig(Rig):
    def __init__(self, qemu, directory, *, enabled=True, incoming=False):
        self.d = directory
        self.irq, self.events, self.connections = {}, [], []
        self.clock_ns = 0
        self.runtime = tempfile.TemporaryDirectory(prefix="gspi-")
        run = Path(self.runtime.name)
        self.log = (directory / "qemu.stderr").open("wb")
        machine = "tb371fc,ufs-enabled=off,gcc-boot-configured=off"
        if enabled:
            machine += ",geni-spi-reference=on"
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
            if enabled:
                self.command("irq_intercept_out " + DEVICE + " sysbus-irq")
        except BaseException:
            self.close()
            raise

    def reg(self, offset):
        return self.r(SE + offset)

    def put(self, offset, value):
        self.w(SE + offset, value)

    def prop(self, name):
        return self.monitor("qom-get", {"path": DEVICE, "property": name})

    def step(self, ns=20_000):
        running = self.monitor("query-status")["running"]
        if not running:
            self.monitor("cont")
        try:
            self.clock_ns = super().step(ns)
            return self.clock_ns
        finally:
            if not running:
                self.monitor("stop")

    def qwrite(self, address, value):
        self.command(f"writeq {address:#x} {value:#x}")

    def close(self):
        try:
            super().close()
        finally:
            self.runtime.cleanup()


def clocks_on(r):
    r.w(GCC + CFG, 1)  # XO source, HID=1; the provider supplies 19.2 MHz.
    r.w(GCC + RCG, 1)
    r.w(GCC + VOTE, r.r(GCC + VOTE) | 0x16)
    r.step()


def packing(bpw):
    vectors = []
    for word in range(32 // bpw):
        for byte in range(bpw // 8):
            vectors.append(((word * bpw + bpw - 1 - byte * 8) << 5) | 0x1E)
    vectors[-1] |= 1
    return vectors[0] | vectors[1] << 10, vectors[2] | vectors[3] << 10


def configure(r, bpw=8, *, loop=False, dma=False):
    r.put(0x258, int(dma))
    r.put(0x268, bpw - 4)
    a, b = packing(bpw)
    for off, value in ((0x260, a), (0x264, b), (0x284, a), (0x288, b),
                       (0x254, bpw >> 4), (0x22C, int(loop)),
                       (0x250, 0), (0x24C, 0), (0x224, 0), (0x230, 0),
                       (0x25C, 0), (0x278, 0), (0x7C, 0), (0x48, 0x21),
                       (0xE1C, 0xFFFFFFFF), (0x614, 0x7C00003F),
                       (0x644, 0x3F), (0x80C, 1), (0x810, 0)):
        r.put(off, value)
    clear(r)


def clear(r):
    for off in (0x618, 0x648, 0xC44, 0xD44):
        r.put(off, 0xFFFFFFFF)


def feed(r, data):
    for at in range(0, len(data), 4):
        r.put(0x700, int.from_bytes(data[at:at + 4].ljust(4, b"\0"), "little"))


def drain(r):
    status = r.reg(0x804)
    count = status & 0x1FFFFFF
    data = b"".join(struct.pack("<I", r.reg(0x780)) for _ in range(count))
    valid = (status >> 28) & 7
    if status & (1 << 31) and valid in (1, 2, 3):
        data = data[:-(4 - valid)]
    return data


def smmu(r):
    # Independent nonidentity mappings for actual SID 0x63 DMA.
    r.qwrite(TABLE, (TABLE + 0x1000) | 3)
    r.qwrite(TABLE + 0x1000, (TABLE + 0x2000) | 3)
    for iova, physical in ((TX_IOVA, TX_PA), (RX_IOVA, RX_PA)):
        r.qwrite(TABLE + 0x2000 + (iova >> 12) * 8, physical | 0x443)
    r.w(APPS + 0x1000, 1 << 16)
    r.w(APPS + 0x1800, 1)
    r.w(CB + 0x10, 5 | (7 << 15))
    r.w(CB + 0x30, 25 | (1 << 23))
    r.qwrite(CB + 0x20, TABLE | (0x42 << 48))
    r.w(CB + 0x38, 0xFF)
    r.w(CB, 0x1067)
    r.w(APPS + 0x800, 0x80000063)
    r.w(APPS + 0xC00, 0)
    r.w(APPS, 0x200436)


def dma_descriptor(r, tx, address, length):
    base = 0xC00 if tx else 0xD00
    r.put(base + 0x4C, 7)
    r.put(base + 0x30, address & 0xFFFFFFFF)
    r.put(base + 0x34, address >> 32)
    r.put(base + 0x38, int(tx))
    r.put(base + 0x3C, length)  # The fixed helper rings length last.


def begin(r, opcode, words, params=0):
    if opcode in (1, 3):
        r.put(0x26C, words)
    if opcode in (2, 3):
        r.put(0x270, words)
    r.put(0x600, (opcode << 27) | params)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--qemu", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    args.qemu, args.out = args.qemu.resolve(), args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    sources = ("hw/ssi/qcom-sm8250-geni-spi.c",
               "include/hw/ssi/qcom-sm8250-geni-spi.h")
    report = {
        "schema_version": 1, "scope": __doc__,
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "vendor_commit": "9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1",
        "qemu_sha256": sha(args.qemu), "test_sha256": sha(__file__),
        "source_sha256": {n: sha(ROOT / n) for n in sources},
        "helper_sha256": {n: sha(Path(__file__).with_name(n)) for n in (
            "test_ufs_sm8250.py", "test_ufs_migration.py", "test_geni_migration.py")},
        "attached_spi_peers": 0, "private_inputs_used": False,
        "touchscreen_or_firmware_response_claimed": False,
        "checks": [], "migrations": [], "processes": [], "passed": False,
    }
    started = time.monotonic()
    live = None

    def check(name, ok, detail=None):
        row = {"name": name, "passed": bool(ok)}
        if detail is not None:
            row["detail"] = detail
        report["checks"].append(row)
        assert ok, row

    def start(name, **options):
        nonlocal live
        assert live is None
        directory = args.out / name
        directory.mkdir()
        live = SpiRig(args.qemu, directory, **options)
        report["processes"].append({"name": name})
        return live

    def close(expected=0):
        nonlocal live
        if live is not None:
            old, live = live, None
            old.close()
            report["processes"][-1].update({"exit_code": old.p.returncode,
                "stderr_sha256": sha(old.d / "qemu.stderr")})
            check(old.d.name + "-expected-exit", old.p.returncode == expected,
                  old.p.returncode)

    def save_load(name, r):
        stream = args.out / (name + ".migration")
        clock = r.clock_ns
        r.monitor("migrate", {"uri": "file:" + str(stream)})
        outgoing = wait_migration(r)
        close()
        r = start(name + "-receiver", incoming=True)
        r.monitor("migrate-incoming", {"uri": "file:" + str(stream)})
        incoming = wait_migration(r)
        check(name + "-migration-completed-paused",
              outgoing["status"] == incoming["status"] == "completed" and
              not r.monitor("query-status")["running"])
        r.monitor("cont")
        r.clock_ns = int(r.command(f"clock_set {clock}")[0], 0)
        r.monitor("stop")
        check(name + "-qtest-clock-restored", r.clock_ns == clock)
        report["migrations"].append({"name": name, "source": outgoing,
            "receiver": incoming, "stream_sha256": sha(stream),
            "stream_bytes": stream.stat().st_size})
        return r, stream

    def reject(name, stream, diagnostic, *, enabled=True):
        assert isinstance(stream, Path) and stream.is_file()
        r = start(name, incoming=True, enabled=enabled)
        try:
            r.monitor("migrate-incoming", {"uri": "file:" + str(stream)})
        except (ValueError, OSError, AssertionError) as exc:
            report["processes"][-1]["qmp_error"] = str(exc)
        code = r.p.wait(timeout=15)
        text = (r.d / "qemu.stderr").read_text(errors="replace")
        for _ in range(1024):
            line = r.m.readline(1024 * 1024)
            if not line:
                break
            msg = json.loads(line)
            if "event" in msg:
                r.events.append(msg)
        else:
            raise AssertionError("QMP did not close after rejected migration")
        check(name + "-rejects-before-resume", code == 1 and diagnostic in text
              and not any(e.get("event") == "RESUME" for e in r.events))
        close(1)

    try:
        r = start("default-off", enabled=False)
        check("default-off-no-spi-child", not any(x["name"] == "geni-spi-se14"
              for x in r.monitor("qom-list", {"path": "/machine"})))
        off_stream = args.out / "default-off.migration"
        r.monitor("migrate", {"uri": "file:" + str(off_stream)})
        check("off-profile-save", wait_migration(r)["status"] == "completed")
        close()

        r = start("vendor-init-and-fifo")
        clocks_on(r)
        version = r.r(WRAPPER_VERSION_ADDRESS)
        check("wrapper-reference-version-decodes-two-five-zero",
              (version >> 28, (version >> 16) & 0xFFF, version & 0xFFFF)
              == (2, 5, 0))
        tree = r.monitor("human-monitor-command", {"command-line": "info mtree"})
        wrapper_lines = [line.lower() for line in tree.splitlines()
                         if "qcom-sm8250-geni-spi/wrapper-version" in line]
        check("wrapper-is-an-exact-four-byte-view",
              any("00000000008c0004-00000000008c0007" in line
                  for line in wrapper_lines))
        votes = r.r(GCC + VOTE)
        r.w(GCC + VOTE, votes & ~0x10)
        r.step()
        check("wrapper-readable-with-serial-clock-stopped",
              r.r(WRAPPER_VERSION_ADDRESS) == WRAPPER_VERSION and
              r.monitor("qom-get", {"path": DEVICE + "/se-clk",
                        "property": "qtest-clock-period"}) == 0)
        r.w(GCC + VOTE, votes)
        r.step()
        for role, bit in (("m-ahb", 4), ("s-ahb", 2)):
            r.w(GCC + VOTE, votes & ~bit)
            r.step()
            check(role + "-off-rejects-wrapper-read",
                  r.r(WRAPPER_VERSION_ADDRESS) == 0 and
                  r.monitor("qom-get", {"path": DEVICE + "/" + role,
                            "property": "qtest-clock-period"}) == 0)
            r.w(GCC + VOTE, votes)
            r.step()
            check(role + "-return-restores-wrapper-read",
                  r.r(WRAPPER_VERSION_ADDRESS) == WRAPPER_VERSION)
        r.w(WRAPPER_VERSION_ADDRESS, 0xFFFFFFFF)
        r.command(f"writew {WRAPPER_VERSION_ADDRESS:#x} 1")
        short_read = int(r.command(f"readw {WRAPPER_VERSION_ADDRESS:#x}")[0], 0)
        byte_read = int(r.command(f"readb {WRAPPER_VERSION_ADDRESS + 1:#x}")[0], 0)
        check("wrapper-readonly-and-short-accesses-rejected",
              short_read == byte_read == 0 and
              r.r(WRAPPER_VERSION_ADDRESS) == WRAPPER_VERSION)
        check("wrapper-neighbours-remain-unmapped",
              r.r(WRAPPER_VERSION_ADDRESS - 4) ==
              r.r(WRAPPER_VERSION_ADDRESS + 4) == 0)
        wrapper_log = (r.d / "qemu.stderr").read_text(errors="replace")
        check("wrapper-rejections-have-device-diagnostics",
              wrapper_log.count("rejected wrapper read") >= 4 and
              wrapper_log.count("rejected wrapper write") >= 2)
        check("actual-protocol-read-is-spi", r.reg(0x68) == 0x100)
        check("explicit-fifo-personality", r.reg(0x64) == 0 and
              r.reg(0xE24) == r.reg(0xE28) == 0x20100000)
        check("all-provider-clock-inputs-qualified", r.prop("bus-available"))
        # Exact fixed helper initialization, including initial tx_fifo_depth=0.
        for off, value in ((0x28, 0x7F), (0xE30, 0xF), (0x24, 0x7F),
                           (0x20, 1), (0xE1C, 0xF), (0x258, 0),
                           (0xE18, 0), (0x810, 0), (0x814, 0xFFFFFFFE),
                           (0x614, 0x33C0007E), (0x644, 0x03003E3E)):
            r.put(off, value)
        check("initial-minus-two-rfr-is-field-masked", r.reg(0x814) == 62)
        configure(r)
        check("source-packing-and-global-irq-mask", r.reg(0x260) == 0x7F8FE
              and r.reg(0x264) == 0xFFEFE
              and r.reg(0xE1C) == 0xF)
        # Fixed driver's >=2.5 optional sampling and sideband delay paths.
        # These are synthetic configuration inputs, not a silicon calibration.
        cfg108 = (r.reg(0x2B0) & ~2 & ~0x700) | (3 << 8)
        r.put(0x2B0, cfg108)
        r.put(0x2B4, 1)  # CPOL=0 and CPHA=0 branch.
        r.put(0x84, 1)
        check("version-two-five-sampling-config-readback",
              r.reg(0x2B0) == 0x300 and r.reg(0x2B4) == r.reg(0x84) == 1)
        r.put(0x2B0, (r.reg(0x2B0) & ~0x300000) | (2 << 20))
        r.put(0x274, r.reg(0x274) + 2)
        check("source-sideband-and-pre-command-delay-readback",
              r.reg(0x2B0) == 0x200300 and r.reg(0x274) == 2)
        begin(r, 1, 4, 1)
        feed(r, b"dly!")
        r.step(3300)
        check("pre-command-delay-does-not-complete-early",
              r.prop("command-active") and not r.reg(0x610) & M_DONE)
        r.step(500)
        check("pre-command-delay-finishes-after-clocked-data",
              not r.prop("command-active") and bool(r.reg(0x610) & M_DONE))
        clear(r)
        begin(r, 1, 3)
        check("tx-command-waits-for-fifo-with-watermark",
              r.reg(0x40) == 1 and r.reg(0x610) & M_TX_WM and
              not r.reg(0x610) & M_DONE and r.prop("irq-level"))
        r.put(0xE1C, 0)
        check("global-mask-hides-retained-level", not r.prop("irq-level") and
              r.reg(0x610) & M_TX_WM)
        r.put(0xE1C, 0xF)
        feed(r, b"\xFF\x12\x34")
        check("fifo-write-does-not-complete-before-serial-time",
              r.reg(0x800) == 1 and not r.reg(0x610) & M_DONE)
        r.step(50_000)
        check("tx-clock-completion-with-empty-peer", r.reg(0x800) == 0 and
              r.reg(0x610) & M_DONE and r.reg(0x40) == 0)
        clear(r)
        check("idle-has-no-watermark-storm", not r.prop("irq-level") and
              not r.reg(0x610) & M_TX_WM)

        begin(r, 2, 7)
        r.step(50_000)
        rx_status = r.reg(0x804)
        check("partial-last-rx-fifo-status", rx_status == 0xB0000002,
              hex(rx_status))
        check("absent-peer-samples-zero-without-chip-id", drain(r) == bytes(7))
        clear(r)
        r.reg(0x780)
        check("empty-fifo-read-sets-error", bool(r.reg(0x610) & (1 << 24)))
        clear(r)

        for bpw, words in ((8, 7), (16, 5), (32, 3)):
            configure(r, bpw, loop=True)
            pattern = bytes((n * 37 + 11) & 255 for n in range(words * bpw // 8))
            begin(r, 3, words)
            feed(r, pattern)
            r.step(100_000)
            check(f"internal-loopback-{bpw}-bit-known-data", drain(r) == pattern)
            check(f"internal-loopback-{bpw}-bit-terminal-state",
                  r.reg(0x610) & (M_DONE | M_RX_LAST) == M_DONE | M_RX_LAST
                  and not r.prop("command-active"))
            clear(r)

        configure(r)
        begin(r, 1, 4, 4)
        feed(r, b"abcd")
        r.step()
        check("fragmentation-retains-cs", r.prop("cs-active"))
        clear(r)
        r.put(0x600, 9 << 27)
        r.step()
        check("cs-deassert-command-completes", not r.prop("cs-active") and
              bool(r.reg(0x610) & M_DONE))
        clear(r)
        r.put(0x600, 8 << 27)
        r.step()
        check("cs-assert-command-completes", r.prop("cs-active") and
              bool(r.reg(0x610) & M_DONE))
        r.put(0x20, 1)
        check("force-default-returns-cs-idle", not r.prop("cs-active"))
        clear(r)

        begin(r, 1, 8)
        saved_cmd = r.reg(0x600)
        r.put(0x600, 2 << 27)
        check("command-overrun-preserves-running-command",
              r.reg(0x600) == saved_cmd and bool(r.reg(0x610) & 2))
        r.put(0x604, 4)
        check("cancel-flushes-fifo-and-active-without-done",
              not r.prop("command-active") and r.reg(0x800) == 0 and
              r.reg(0x610) & (M_CANCEL | M_DONE) == M_CANCEL)
        clear(r)
        begin(r, 1, 8)
        r.put(0x604, 2)
        check("abort-is-distinct-from-completion",
              r.reg(0x610) & (M_ABORT | M_DONE) == M_ABORT)
        clear(r)
        r.put(0x600, 31 << 27)
        check("unknown-command-is-illegal-not-success", r.reg(0x610) & 4 and
              not r.reg(0x610) & M_DONE)
        clear(r)
        r.put(0x268, 3)  # Seven-bit mode is outside this profile.
        begin(r, 1, 2)
        check("unsupported-format-is-illegal-not-success", r.reg(0x610) & 4 and
              not r.prop("command-active"))
        configure(r)
        begin(r, 1, 256)
        r.put(0x618, M_TX_WM)
        check("watermark-cleared-before-the-fill-is-set-again",
              bool(r.reg(0x610) & M_TX_WM))
        feed(r, bytes(16))
        check("watermark-stays-latched-after-the-fill",
              bool(r.reg(0x610) & M_TX_WM))
        r.put(0x618, M_TX_WM)
        check("watermark-cleared-after-the-fill-is-gone",
              not r.reg(0x610) & M_TX_WM)
        r.put(0x604, 2)
        clear(r)
        configure(r)
        for i in range(17):
            r.put(0x700, i)
        check("fifo-overflow-retains-sixteen-words", r.reg(0x800) == 16 and
              bool(r.reg(0x610) & (1 << 29)))
        r.put(0x604, 1)
        clear(r)

        before = (r.reg(0x68), r.reg(0x230), r.reg(0xE18))
        for off, value in ((0x68, 0x300), (0x230, 1), (0xE18, 1), (0xABC, 7)):
            r.put(off, value)
        r.command(f"writew {SE + 0x230:#x} 4")
        r.command(f"writel {SE + 0x231:#x} 4")
        check("ro-reserved-gsi-width-and-unknown-writes-do-not-mutate",
              (r.reg(0x68), r.reg(0x230), r.reg(0xE18)) == before)
        text = (r.d / "qemu.stderr").read_text(errors="replace")
        check("strict-invalid-access-diagnostics", text.count("rejected write") >= 6)

        begin(r, 1, 4)
        feed(r, b"gate")
        votes = r.r(GCC + VOTE)
        r.w(GCC + VOTE, votes & ~0x10)
        r.step(100_000)
        check("se-clock-off-pauses-command-and-fifo", r.reg(0x40) == 1 and
              r.reg(0x800) == 1 and not r.reg(0x610) & M_DONE)
        r, paused_stream = save_load("clock-paused-fifo", r)
        check("clock-paused-state-restored", r.reg(0x800) == 1 and
              r.prop("command-active") and not r.prop("engine-available"))
        check("wrapper-restored-while-fifo-serial-clock-paused",
              r.r(WRAPPER_VERSION_ADDRESS) == WRAPPER_VERSION)
        r.w(GCC + VOTE, votes)
        r.step(50_000)
        check("restored-clock-finishes-pending-word", r.reg(0x800) == 0 and
              bool(r.reg(0x610) & M_DONE))
        clear(r)
        begin(r, 1, 4)
        feed(r, b"rate")
        r.w(GCC + CFG, (1 << 8) | 1)  # Connected GPLL0 is stopped.
        r.w(GCC + RCG, 1)
        r.step(100_000)
        check("connected-stopped-source-does-not-complete", r.reg(0x40) == 1 and
              not r.prop("engine-available") and not r.reg(0x610) & M_DONE)
        clocks_on(r)
        r.step()
        check("source-return-resumes-transfer", bool(r.reg(0x610) & M_DONE))
        clear(r)
        r.w(GCC + VOTE, votes & ~2)
        r.put(0x224, 1)
        r.w(GCC + VOTE, votes)
        r.step()
        check("s-ahb-gate-denies-write-without-mutation", r.reg(0x224) == 0)

        smmu(r)
        configure(r, loop=True, dma=True)
        pattern = bytes((n * 29 + 7) & 255 for n in range(128))
        r.write(TX_PA, pattern)
        r.write(RX_PA, b"\xCC" * 128)
        begin(r, 3, 128)
        dma_descriptor(r, False, RX_IOVA, 128)
        r.step(20_000)
        check("dma-awaits-both-required-descriptors", r.read(RX_PA, 128) ==
              b"\xCC" * 128 and r.reg(0xD40) == 0 and r.reg(0x40) == 1)
        dma_descriptor(r, True, TX_IOVA, 128)
        r.step(1_000)
        check("dma-not-done-before-first-clocked-word",
              r.reg(0xC40) == r.reg(0xD40) == 0)
        r, dma_stream = save_load("active-smmu-dma", r)
        r.step(1_000_000)
        check("translated-loopback-dma-restores-exact-data", r.read(RX_PA, 128) == pattern)
        check("dma-real-terminal-status-and-residue", r.reg(0xC40) == 3 and
              r.reg(0xD40) == 3 and r.reg(0xC54) == r.reg(0xD54) == 0)
        check("dma-completion-raises-irq", r.prop("irq-level"))
        clear(r)
        check("dma-w1c-lowers-irq", not r.prop("irq-level"))
        configure(r, dma=True)
        r.write(RX_PA, b"\xCC" * 80)
        begin(r, 2, 80)
        dma_descriptor(r, False, RX_IOVA, 80)
        r.step(500_000)
        check("absent-peer-real-rx-dma-is-zero", r.read(RX_PA, 80) == bytes(80)
              and bool(r.reg(0xD40) & 1))
        clear(r)
        r.write(RX_PA, b"\xA5" * 64)
        begin(r, 2, 64)
        dma_descriptor(r, False, 0x90000, 64)  # Unmapped IOVA in the same SID.
        r.step()
        check("smmu-fault-is-bus-error-without-success", r.reg(0xD40) == 4 and
              r.reg(0x610) & 8 and not r.reg(0x610) & 1 and
              r.read(RX_PA, 64) == b"\xA5" * 64)
        clear(r)
        begin(r, 2, 64)
        dma_descriptor(r, False, 0xFFFFFFFFFFFFFFF0, 64)
        check("overflowing-dma-span-fails-before-access", r.reg(0xD40) == 4 and
              not r.prop("command-active") and r.read(RX_PA, 64) == b"\xA5" * 64)
        clear(r)
        begin(r, 2, 64)
        dma_descriptor(r, False, RX_IOVA, 63)
        check("dma-length-mismatch-is-not-completion", r.reg(0xD40) == 4 and
              not r.reg(0x610) & 1)
        clear(r)
        begin(r, 2, 64)
        dma_descriptor(r, False, RX_IOVA, 64)
        r.put(0xD58, 1)
        r.step()
        check("dma-fsm-reset-only-reports-reset-done", r.reg(0xD40) == 8 and
              not r.reg(0x610) & M_DONE and r.read(RX_PA, 64) == b"\xA5" * 64)
        r.put(0x604, 4)
        check("reset-stalled-command-can-be-cancelled", bool(r.reg(0x610) & M_CANCEL)
              and not r.prop("command-active"))
        clear(r)
        # Console SE4 belongs to WRAP1, independently of the SPI WRAP2 reset.
        r.w(GCC + 0x184D4, 1)  # WRAP1 SE4 XO source, HID=1.
        r.w(GCC + 0x184D0, 1)
        r.w(GCC + 0x52008, r.r(GCC + 0x52008) |
            (1 << 26) | (1 << 20) | (1 << 21))  # SE, M-AHB, S-AHB.
        r.step()
        configure(r)
        begin(r, 1, 4)
        feed(r, b"rst!")
        r.w(0x00A90000 + 0x24, 0x55)
        check("wrapper1-console-configured-before-wrapper2-reset",
              r.r(0x00A90000 + 0x24) == 0x55)
        r.w(GCC + RESET, 1)
        r.step()
        check("held-wrapper-reset-rejects-common-version-read",
              r.r(WRAPPER_VERSION_ADDRESS) == 0)
        r.w(GCC + RESET, 0)
        r.step()
        check("released-wrapper-reset-restores-immutable-version",
              r.r(WRAPPER_VERSION_ADDRESS) == WRAPPER_VERSION)
        check("shared-wrapper-reset-clears-fifo-engine-and-configuration",
              r.reg(0x40) == r.reg(0x800) == r.reg(0x804) == r.reg(0x610) == 0
              and r.reg(0x48) == r.reg(0x258) == 0 and r.reg(0x68) == 0x100)
        check("wrapper2-reset-preserves-wrapper1-console",
              r.r(0x00A90000 + 0x24) == 0x55)
        idle = args.out / "idle.migration"
        r.monitor("migrate", {"uri": "file:" + str(idle)})
        check("idle-state-save", wait_migration(r)["status"] == "completed")
        close()

        reject("on-to-off", idle, PROFILE_NAME, enabled=False)
        reject("off-to-on", off_stream, PROFILE_NAME)
        # RX progress is impossible in the paused TX-only source command.
        paused_wire = bytearray(paused_stream.read_bytes())
        paused_body = section_body(paused_wire, "qcom-sm8250-geni-spi")
        assert paused_wire[paused_body + 352] == 1
        assert struct.unpack_from(">I", paused_wire, paused_body + 344)[0] == 0
        struct.pack_into(">I", paused_wire, paused_body + 344, 1)
        path = args.out / "unused-active-direction.migration"
        path.write_bytes(paused_wire)
        reject("unused-active-direction", path,
               "qcom-sm8250-geni-spi: invalid incoming state")
        wire = idle.read_bytes()
        body = section_body(wire, "qcom-sm8250-geni-spi")
        check("known-wire-profile-prefix", struct.unpack_from(">I", wire, body)[0] == 0x47535032)
        old_profile = bytearray(wire)
        struct.pack_into(">I", old_profile, body, 0x47535031)
        path = args.out / "pre-wrapper-profile.migration"
        path.write_bytes(old_profile)
        reject("pre-wrapper-profile", path, "qcom-sm8250-geni-spi")
        for name, offset, replacement in (
            ("fifo-count-outside-capacity", 332, struct.pack(">I", 17)),
            ("reserved-cpol-state", 4 + 9 * 4, struct.pack(">I", 1)),
            ("armed-dma-without-command", 355, b"\x01"),
            ("rx-last-without-data", 354, b"\x01"),
        ):
            bad = bytearray(wire)
            bad[body + offset:body + offset + len(replacement)] = replacement
            path = args.out / (name + ".migration")
            path.write_bytes(bad)
            reject(name, path, "qcom-sm8250-geni-spi: invalid incoming state")
        report["passed"] = True
    except BaseException:
        report["error"] = traceback.format_exc()
    finally:
        if live is not None:
            try:
                close()
            except BaseException:
                report["cleanup_error"] = traceback.format_exc()
                report["passed"] = False
        report["qemu_unchanged"] = sha(args.qemu) == report["qemu_sha256"]
        report["test_unchanged"] = sha(__file__) == report["test_sha256"]
        report["sources_unchanged"] = all(sha(ROOT / n) == h
                                         for n, h in report["source_sha256"].items())
        report["passed"] &= report["qemu_unchanged"] and report["test_unchanged"] and report["sources_unchanged"]
        report["elapsed_seconds"] = time.monotonic() - started
        (args.out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps({"passed": report["passed"], "checks": len(report["checks"]),
            "elapsed_seconds": report["elapsed_seconds"], "error": report.get("error")}, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
