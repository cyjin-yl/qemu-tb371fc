#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Actual SDCC2 QTest: v5 probe, absent-card power IRQ, clocks and migration.

Reuses generic SDHCI through the MSM wrapper. No SD card, Android kernel,
physical capture, firmware service, analog lock or calibration is supplied.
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
HC, GCC, GPIO14 = 0x08804000, 0x00100000, 0x0F90E000
IFACE, CORE, CMD, CFG, RESET = 0x14008, 0x14004, 0x1400C, 0x14010, 0x14000
CAPS, CAPS_PATCHED = 0x116834B4, 0x176834B4
STATUS, MASK, CLEAR, ACK = 0x240, 0x244, 0x248, 0x24C
RAM = 0x80008000
HSR = {0x200: 0x7642C, 0x254: 0xA800, 0x258: 0x10,
       0x388: 0x2C010800, 0x25C: 0x80040868}


class SdccRig(Rig):
    def __init__(self, qemu, directory, *, enabled=True, incoming=False,
                 extra_args=()):
        self.d = directory
        self.irq, self.events, self.connections = {}, [], []
        self.clock_ns = 0
        self.runtime = tempfile.TemporaryDirectory(prefix="sdcc-")
        run = Path(self.runtime.name)
        self.log = (directory / "qemu.stderr").open("wb")
        machine = "tb371fc,ufs-enabled=off,gcc-boot-configured=off"
        if enabled:
            machine += ",sdcc2-reference=on"
        self.cmd = [str(qemu), "-M", machine, "-accel", "qtest", "-m", "128M",
                    "-display", "none", "-serial", "null", "-monitor", "none",
                    "-qtest", f"unix:{run}/qtest,server=on,wait=off",
                    "-qtest-log", "/dev/null", "-qmp",
                    f"unix:{run}/qmp,server=on,wait=off", "-S",
                    "-d", "unimp,guest_errors"]
        if not enabled:
            # Isolate SDCC2 profile mismatch from GCC's separate identity.
            self.cmd += ["-global", "qcom-sm8250-gcc.parentless-gate-reference=on"]
        if incoming:
            self.cmd += ["-incoming", "defer"]
        self.cmd.extend(extra_args)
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
                self.command("irq_intercept_out /machine/sdcc2 sysbus-irq")
        except BaseException:
            self.close()
            raise

    def rb(self, offset):
        return int(self.command(f"readb {HC + offset:#x}")[0], 0)

    def rh(self, offset):
        return int(self.command(f"readw {HC + offset:#x}")[0], 0)

    def wb(self, offset, value):
        self.command(f"writeb {HC + offset:#x} {value:#x}")

    def wh(self, offset, value):
        self.command(f"writew {HC + offset:#x} {value:#x}")

    def h(self, offset):
        return self.r(HC + offset)

    def put(self, offset, value):
        self.w(HC + offset, value)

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

    def period(self, name):
        return self.monitor("qom-get", {"path": "/machine/sdcc2/" + name,
                                        "property": "qtest-clock-period"})

    def levels(self):
        self.h(STATUS)  # Flush QTest async IRQ notifications.
        return bool(self.irq.get(0)), bool(self.irq.get(1))

    def close(self):
        try:
            super().close()
        finally:
            self.runtime.cleanup()


def clocks_on(r):
    r.w(GCC + CFG, 1)  # Explicit XO-derived reference input, HID=1.
    r.w(GCC + CMD, 1)
    r.w(GCC + IFACE, 1)
    r.w(GCC + CORE, 1)
    r.step()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--legacy-qemu", type=Path)
    parser.add_argument("--legacy-qemu-sha256")
    args = parser.parse_args()
    args.qemu, args.out = args.qemu.resolve(), args.out.resolve()
    assert bool(args.legacy_qemu) == bool(args.legacy_qemu_sha256)
    if args.legacy_qemu:
        args.legacy_qemu = args.legacy_qemu.resolve()
        assert sha(args.legacy_qemu) == args.legacy_qemu_sha256
    args.out.mkdir(parents=True, exist_ok=False)
    sources = ("hw/sd/qcom-sm8250-sdhci.c",
               "include/hw/sd/qcom-sm8250-sdhci.h",
               "hw/arm/lenovo-tb371fc.c", "hw/misc/qcom-sm8250-gcc.c",
               "include/hw/misc/qcom-sm8250-gcc.h", "hw/sd/sdhci.c")
    report = {
        "schema_version": 1, "scope": __doc__,
        "vendor_commit": "9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1",
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "qemu_sha256": sha(args.qemu), "test_sha256": sha(__file__),
        "source_sha256": {n: sha(ROOT / n) for n in sources},
        "helper_sha256": {n: sha(Path(__file__).with_name(n)) for n in (
            "test_ufs_sm8250.py", "test_ufs_migration.py", "test_geni_migration.py")},
        "sd_card_attached": False, "private_inputs_used": False,
        "physical_silicon_revision_claimed": False,
        "dll_lock_or_analog_calibration_claimed": False,
        "checks": [], "processes": [], "migrations": [], "passed": False,
        "legacy_qemu_sha256": args.legacy_qemu_sha256,
        "legacy_missing_section_verified": False,
        "missing_profile_section_verified": False,
        "legacy_whole_machine_compatibility_verified": False,
    }
    started = time.monotonic()
    live = None

    def check(name, condition, detail=None):
        row = {"name": name, "passed": bool(condition)}
        if detail is not None:
            row["detail"] = detail
        report["checks"].append(row)
        assert condition, row

    def start(name, *, binary=None, **options):
        nonlocal live
        assert live is None
        d = args.out / name
        d.mkdir()
        live = SdccRig(binary or args.qemu, d, **options)
        report["processes"].append({"name": name, "pid": live.p.pid,
                                    "command": live.cmd})
        return live

    def close(expected=0):
        nonlocal live
        if live is not None:
            old, live = live, None
            old.close()
            report["processes"][-1].update({
                "exit_code": old.p.returncode,
                "reaped": old.p.poll() is not None,
                "stderr_sha256": sha(old.d / "qemu.stderr"),
            })
            check(old.d.name + "-expected-exit", old.p.returncode == expected,
                  old.p.returncode)

    def save_load(name, r):
        p = args.out / (name + ".migration")
        r.monitor("migrate", {"uri": "file:" + str(p)})
        outgoing = wait_migration(r)
        close()
        r = start(name + "-receiver", incoming=True)
        r.monitor("migrate-incoming", {"uri": "file:" + str(p)})
        incoming = wait_migration(r)
        check(name + "-both-migrations-complete-paused",
              outgoing["status"] == incoming["status"] == "completed" and
              not r.monitor("query-status")["running"])
        report["migrations"].append({"name": name, "source": outgoing,
            "receiver": incoming, "stream_sha256": sha(p),
            "stream_bytes": p.stat().st_size})
        return r, p

    def reject(name, path, expected, *, enabled=True):
        assert isinstance(path, Path) and path.is_file(), ("missing migration fixture", path)
        r = start(name, enabled=enabled, incoming=True)
        try:
            r.monitor("migrate-incoming", {"uri": "file:" + str(path)})
        except (ValueError, OSError, AssertionError) as exc:
            report["processes"][-1]["qmp_error"] = str(exc)
        code = r.p.wait(timeout=15)
        text = (r.d / "qemu.stderr").read_text(errors="replace")
        for _ in range(1024):
            line = r.m.readline(1024 * 1024)
            if not line:
                break
            event = json.loads(line)
            if "event" in event:
                r.events.append(event)
        else:
            raise AssertionError("QMP stream did not reach EOF")
        check(name + "-rejected-before-resume", code == 1 and expected in text
              and not any(e.get("event") == "RESUME" for e in r.events),
              {"exit_code": code, "expected_diagnostic": expected})
        close(expected=1)

    try:
        if args.legacy_qemu:
            r = start("legacy-off-source", enabled=False, binary=args.legacy_qemu)
            old = args.out / "legacy-default-off.migration"
            r.monitor("migrate", {"uri": "file:" + str(old)})
            outgoing = wait_migration(r)
            check("real-legacy-off-save-completed", outgoing["status"] == "completed")
            close()
            guard = "tb371fc/sdcc2-reference-config"
            try:
                section_body(old.read_bytes(), guard)
            except AssertionError as exc:
                assert exc.args == ((guard, []),), exc
            else:
                raise AssertionError("legacy fixture already has SDCC2 profile")
            check("real-legacy-stream-lacks-sdcc2-section",
                  b"qcom-sm8250-gcc/sdcc2-reference-profile" not in old.read_bytes())
            r = start("legacy-off-receiver", enabled=False, incoming=True)
            r.monitor("migrate-incoming", {"uri": "file:" + str(old)})
            incoming = wait_migration(r)
            check("legacy-missing-section-loads-into-default-off",
                  incoming["status"] == "completed" and
                  not r.monitor("query-status")["running"] and
                  not any(x["name"] == "sdcc2" for x in
                          r.monitor("qom-list", {"path": "/machine"})))
            close()
            reject("legacy-on-receiver", old, "SDCC2 reference profile mismatch")
            report["legacy_missing_section_verified"] = True
            report["legacy_whole_machine_compatibility_verified"] = True
            report["legacy_stream_sha256"] = sha(old)

        r = start("default-off", enabled=False)
        check("default-off-has-no-sdcc2-device", not any(
            x["name"] == "sdcc2" for x in r.monitor("qom-list", {"path": "/machine"})))
        off_stream = args.out / "default-off.migration"
        r.monitor("migrate", {"uri": "file:" + str(off_stream)})
        check("default-off-stream-completes", wait_migration(r)["status"] == "completed")
        close()
        check("default-off-stream-omits-new-profile",
              b"tb371fc/sdcc2-reference-config" not in off_stream.read_bytes() and
              b"qcom-sm8250-gcc/sdcc2-reference-profile" not in off_stream.read_bytes())
        # This is a real missing-SDCC2-section stream. Its positive reload
        # isolates this guard from unrelated historical whole-board ABI.
        r = start("default-off-receiver", enabled=False, incoming=True)
        r.monitor("migrate-incoming", {"uri": "file:" + str(off_stream)})
        incoming = wait_migration(r)
        check("missing-sdcc2-sections-load-into-default-off",
              incoming["status"] == "completed" and
              not r.monitor("query-status")["running"] and
              not any(x["name"] == "sdcc2" for x in
                      r.monitor("qom-list", {"path": "/machine"})) and
              not any(e.get("event") == "RESUME" for e in r.events))
        close()


        r = start("vendor-probe")
        r.put(0x20C, 0)  # No AHB gate yet: must not mutate POR.
        clocks_on(r)
        check("parentless-iface-gate-and-real-core-rate-are-distinct",
              r.period("iface-clk") == 0 and r.period("core-clk") > 0)
        check("gated-write-preserved-vendor-por", r.h(0x20C) == 0xA1C)
        check("no-card-in-standard-state-and-active-high-tlmm",
              not r.h(0x24) & 0x10000 and not r.r(GPIO14 + 4) & 1)
        check("explicit-reference-revision-and-standard-v3",
              r.h(0x318) == 0x10000071 and r.rh(0xFE) == 0x2402)
        check("standard-inherited-capabilities", r.h(0x40) == CAPS and r.h(0x44) == 0)

        # Full source-defined probe sequence following the original fault.
        r.put(0x20C, 0xA1C)
        r.put(0x20C, r.h(0x20C) | 0x80)
        r.put(0x250, r.h(0x250) & ~(1 << 10))
        r.put(0x21C, r.h(0x40) | (3 << 25))
        r.put(0x20C, r.h(0x20C) | (1 << 15))
        r.put(CLEAR, r.h(STATUS))
        r.put(ACK, r.h(ACK))
        r.put(MASK, 0xF)
        check("vendor-probe-programs-adma-pad-and-fifo-fields",
              r.h(0x20C) == 0x8A9C and r.h(0x250) == 0x4000)
        check("capabilities-override-updates-standard-register",
              r.h(0x21C) == r.h(0x40) == CAPS_PATCHED)
        check("probe-clears-old-pending-without-fabricating-power-success",
              r.h(STATUS) == r.h(ACK) == 0 and r.levels() == (False, False))
        r.wb(0x2F, 1)
        check("standard-reset-preserves-msm-probe-configuration",
              r.rb(0x2F) == 0 and r.h(0x20C) == 0x8A9C and
              r.h(0x40) == CAPS_PATCHED and r.h(MASK) == 0xF)

        r.wh(0x2C, 7)
        check("internal-clock-stable-requires-running-gcc-core", r.rh(0x2C) == 7)
        sentinel = bytes(range(256)) * 2
        r.write(RAM, sentinel)
        r.put(4, (1 << 16) | 512)
        r.put(0, RAM)
        r.put(0x34, 0xFFFFFFFF)
        r.put(0x38, 0xFFFFFFFF)
        r.wh(0xC, 0x13)  # DMA/read/block count, but there is no responding card.
        r.wh(0xE, 0x1122)  # CMD17 with response and data-present.
        check("real-generic-command-reports-no-card-response-timeout",
              r.rh(0x32) & 1 and r.rh(0x30) & 0x8000 and r.levels()[0])
        check("no-card-command-cannot-return-data-or-start-dma",
              r.read(RAM, 512) == sentinel and r.h(0x10) == 0 and
              not r.h(0x24) & 0x603)
        r.put(0x30, 0xFFFFFFFF)
        check("standard-w1c-clears-hc-irq", r.levels() == (False, False))
        # A no-response DATA_PRESENT command must never start PIO, SDMA or
        # ADMA with an empty slot. Cover all three command-trigger widths.
        descriptor = RAM + 0x1000
        for mode, hostctl, transfer, width in (
                ("pio-halfword", 0, 0x12, 2),
                ("sdma-word", 0, 0x13, 4),
                ("adma64-byte", 0x18, 0x13, 1)):
            r.wb(0x2F, 6)  # Reset CMD and DATA without resetting configuration.
            r.put(0x30, 0xFFFFFFFF)
            r.write(RAM, sentinel)
            desc = struct.pack("<HHQI", 0x23, 512, RAM, 0)
            r.write(descriptor, desc)
            r.wb(0x28, hostctl)
            r.put(4, (1 << 16) | 512)
            r.put(0, RAM)
            r.put(0x58, descriptor)
            r.put(0x5C, 0)
            r.wh(0xC, transfer)
            if width == 4:
                r.put(0xC, (0x1120 << 16) | transfer)
            elif width == 2:
                r.wh(0xE, 0x1120)
            else:
                r.wb(0xE, 0x20)
                check(mode + "-low-command-byte-does-not-trigger", r.h(0x30) == 0)
                r.wb(0xF, 0x11)
            r.step(1_000_000)
            check(mode + "-absent-data-reports-timeout-not-transfer-complete",
                  r.rh(0x32) == 0x10 and (r.rh(0x30) & 0x8002) == 0x8000 and
                  r.levels()[0])
            check(mode + "-no-card-engine-or-dma-progress",
                  r.read(RAM, 512) == sentinel and r.read(descriptor, 16) == desc and
                  r.h(0) == RAM and r.h(4) == (1 << 16) | 512 and
                  r.h(0x58) == descriptor and not r.h(0x24) & 0xF07,
                  {"command_width": width, "card_attached": False})
        r.wb(0x2F, 6)
        r.put(0x30, 0xFFFFFFFF)
        r.w(GCC + CORE, 0)
        r.wh(0xE, 0x1120)
        check("no-response-data-command-with-core-off-does-not-timeout-or-transfer",
              r.h(0x30) == 0 and r.read(RAM, 512) == sentinel and
              not r.h(0x24) & 0xF07)
        r.w(GCC + CORE, 1)
        check("clock-restore-does-not-reissue-stored-data-command", r.h(0x30) == 0)
        r.wb(0x28, 0)


        r.wb(0x29, 0xF)
        check("bus-on-is-a-pending-request-not-an-ack",
              r.h(STATUS) == 2 and r.h(ACK) == 0 and r.rb(0x29) == 0xF and
              r.levels() == (False, True))
        r.wb(MASK, 0)
        check("power-mask-hides-irq-without-dropping-request", r.h(STATUS) == 2 and not r.levels()[1])
        r.wb(MASK, 0xF)
        check("power-unmask-redrives-latched-request", r.levels()[1])
        r.wb(CLEAR, 2)
        check("byte-w1c-clears-power-irq", r.h(STATUS) == 0 and not r.levels()[1])
        r.wb(ACK, 2)  # Exact absent-card branch in sdhci_msm_pwr_irq().
        check("guest-bus-fail-does-not-insert-media", r.h(ACK) == 2 and
              not r.h(0x24) & 0x10000 and not r.r(GPIO14 + 4) & 1)
        r.wb(0x29, 0)
        check("failed-bus-on-followed-by-bus-off-generates-new-irq",
              r.h(STATUS) == 1 and r.h(ACK) == 0 and r.levels()[1])
        r.wb(CLEAR, 1)
        r.wb(ACK, 1)
        check("guest-off-ack-completes-with-no-card", r.h(ACK) == 1 and
              r.rb(0x29) == 0 and not r.levels()[1])

        r.wh(0x3E, 8)
        check("hostctl2-voltage-low-change-requests-power-irq",
              r.h(STATUS) == 4 and r.levels()[1])
        r.wh(CLEAR, 4)
        r.wb(ACK, 4)
        r.wh(0x3E, 0)
        check("hostctl2-voltage-high-change-requests-power-irq", r.h(STATUS) == 8 and r.levels()[1])
        r.put(CLEAR, 8)
        r.wb(ACK, 8)
        check("io-failure-ack-is-guest-state-not-hardware-success", r.h(ACK) == 8 and not r.levels()[1])
        r.wh(0x3E, 0)
        check("unchanged-io-high-does-not-generate-an-irq", r.h(STATUS) == 0)
        r.wh(0x3E, 0xC0)
        check("tuning-selection-cannot-manufacture-a-tuned-clock", r.rh(0x3E) == 0x40)
        r.wh(0x3E, 0)

        for off, value in HSR.items():
            r.put(off, value)
        check("all-five-public-hsr-words-retain-digital-configuration",
              {a: r.h(a) for a in HSR} == HSR)
        r.step(1_000_000)
        check("elapsed-time-does-not-manufacture-dll-or-ddr-lock", r.h(0x208) == 0)
        for off in (0x308, 0x324, 0x328, 0x358, 0x35C):
            check(f"absent-activity-or-debug-word-{off:x}", r.h(off) == 0)
        check("v5-switchable-io-feature-is-explicit", r.h(0x320) == 1 << 29)

        before = {a: r.h(a) for a in (*HSR, 0x20C, 0x21C, MASK, ACK)}
        for command in (f"writel {HC + 0x204:#x} 1",
                        f"writel {HC + 0x208:#x} 0x880",
                        f"writel {HC + 0x20C:#x} 0x80008a9c",
                        f"writel {HC + 0x21C:#x} 0xffffffff",
                        f"writeb {HC + MASK + 1:#x} 1",
                        f"writel {HC + 0x201:#x} 0",
                        f"writel {HC + 0x900:#x} 1",
                        f"writel {HC + 0x80:#x} 1"):
            r.command(command)
        check("unknown-reserved-ro-and-unaligned-writes-preserve-state",
              {a: r.h(a) for a in before} == before and r.h(0x208) == 0)
        errors = (r.d / "qemu.stderr").read_text(errors="replace")
        for off in (0x204, 0x208, 0x20C, 0x21C, 0x245, 0x201, 0x900, 0x80):
            check(f"strict-write-error-{off:x}",
                  f"qcom-sm8250-sdhci: invalid write @0x{off:x}" in errors)

        r.w(GCC + CORE, 0)
        check("core-gate-loss-clears-clock-stable", not r.rh(0x2C) & 2)
        r.put(0x30, 0xFFFFFFFF)
        r.wh(0xE, 0x802)
        check("core-off-command-cannot-run", r.h(0x30) == 0 and not r.levels()[0])
        check("vendor-configuration-retained-with-core-stopped", r.h(0x200) == HSR[0x200])
        r.w(GCC + CORE, 1)
        r.w(GCC + CFG, 0x101)  # Requested branch remains on; GPLL0 is off.
        r.w(GCC + CMD, 1)
        r.step()
        check("connected-but-stopped-core-source-cannot-assert-stable",
              r.r(GCC + CORE) & 1 and r.period("core-clk") == 0 and not r.rh(0x2C) & 2)
        clocks_on(r)
        check("real-core-source-restoration-restores-requested-clock", r.rh(0x2C) == 7)
        r.w(GCC + IFACE, 0)
        r.put(0x20C, 0)
        r.w(GCC + IFACE, 1)
        check("ahb-gate-denies-write-and-preserves-register", r.h(0x20C) == 0x8A9C)

        r.wb(0x29, 0xF)
        r.wb(CLEAR, 2)
        r.wb(ACK, 2)
        r.wb(0x2F, 1)
        check("standard-reset-all-generates-requested-bus-off",
              r.rb(0x29) == 0 and r.h(STATUS) == 1 and r.levels()[1])
        check("standard-reset-all-preserves-vendor-hsr", {a: r.h(a) for a in HSR} == HSR)
        r.w(GCC + RESET, 1)
        r.put(0x20C, 0)
        r.w(GCC + RESET, 0)
        check("gcc-reset-restores-vendor-por-and-clears-power-state",
              r.h(0x20C) == 0xA1C and r.h(0x40) == CAPS and
              r.h(STATUS) == r.h(MASK) == r.h(ACK) == 0 and not any(r.levels()))
        check("gcc-reset-clears-dll-configuration", r.h(0x200) == r.h(0x254) == 0 and
              r.h(0x25C) == 0x80040873 and r.h(0x388) == 0x10800)

        # Migrate actual pending power + HC IRQ and vendor tuning configuration.
        for off, value in HSR.items():
            r.put(off, value)
        r.put(MASK, 0xF)
        r.wh(0x2C, 7)
        r.put(0x34, 0xFFFFFFFF)
        r.put(0x38, 0xFFFFFFFF)
        r.wh(0xE, 0x802)
        r.wb(0x29, 0xF)
        r.wh(0x3E, 8)
        check("migration-source-has-two-real-latched-irqs", r.levels() == (True, True) and r.h(STATUS) == 6)
        pending_core = (r.h(0), r.rh(4), r.rh(6), r.h(8), r.rh(0xC), r.rh(0xE))
        r, pending = save_load("pending-power-and-hc", r)
        check("migration-preserves-guest-request-and-hostctl2", r.rb(0x29) == 0xF and
              r.rh(0x3E) == 8 and r.h(STATUS) == 6 and r.h(ACK) == 0)
        check("migration-redrives-hc-and-power-irqs", r.levels() == (True, True))
        check("migration-preserves-all-hsr-without-analog-lock",
              {a: r.h(a) for a in HSR} == HSR and r.h(0x208) == 0)
        r.put(0x30, 0xFFFFFFFF)
        r.wb(CLEAR, 6)
        r.wb(ACK, 2)
        check("migrated-irqs-remain-independently-clearable", r.levels() == (False, False))
        r.w(GCC + CORE, 0)
        r, stopped = save_load("retained-core-off", r)
        check("migration-retains-configuration-with-clock-stopped",
              r.period("core-clk") == 0 and not r.rh(0x2C) & 2 and
              {a: r.h(a) for a in HSR} == HSR)
        r.w(GCC + CORE, 1)
        check("migrated-clock-can-restart-without-inserting-a-card",
              r.rh(0x2C) == 7 and not r.h(0x24) & 0x10000 and
              not r.r(GPIO14 + 4) & 1)
        close()

        r = start("held-reset-source")
        clocks_on(r)
        r.put(0, RAM)
        r.put(4, (1 << 16) | 512)
        r.w(GCC + RESET, 1)
        r, held = save_load("held-reset", r)
        r.w(GCC + RESET, 0)
        check("held-reset-roundtrip-retains-clean-standard-state",
              r.h(0) == r.h(4) == r.h(0xC) == r.h(0x34) == r.h(0x38) == 0 and
              r.h(0x20C) == 0xA1C)
        close()

        reject("off-receiver", pending, "SDCC2 reference profile mismatch", enabled=False)
        reject("on-receiver", off_stream, "SDCC2 reference profile mismatch")
        report["missing_profile_section_verified"] = True
        raw = bytearray(pending.read_bytes())
        body = section_body(raw, "qcom-sm8250-sdhci")
        assert struct.unpack_from(">I", raw, body)[0] == 0x82500201
        # v1: profile u32, 25 vendor u32s, gates u8, reset u8, then clocks/core.
        assert struct.unpack_from(">I", raw, body + 8)[0] == 0
        struct.pack_into(">I", raw, body + 8, 0x80)
        bad = args.out / "forged-dll-lock.migration"
        bad.write_bytes(raw)
        reject("forged-dll-lock", bad, "qcom-sm8250-sdhci")
        raw = bytearray(pending.read_bytes())
        assert raw[body + 4 + 25 * 4 + 1] == 0
        raw[body + 4 + 25 * 4 + 1] = 1
        bad = args.out / "stale-held-reset.migration"
        bad.write_bytes(raw)
        reject("stale-held-reset", bad, "qcom-sm8250-sdhci")
        # Clock v0 contributes one uint64 period per input; multipliers and
        # divisors are their default 1 so there are no clock subsections.
        # Check the complete initial generic field tuple before using offsets.
        raw = pending.read_bytes()
        body = section_body(raw, "qcom-sm8250-sdhci")
        core = body + 4 + 25 * 4 + 2 + 2 * 8
        assert struct.unpack_from(">IHHIHH", raw, core) == pending_core
        for name, offset, fmt, value in (
                ("no-card-fifo-position", 58, ">H", 1),
                ("no-card-gap-state", 68, ">B", 1)):
            bad_raw = bytearray(raw)
            assert struct.unpack_from(fmt, bad_raw, core + offset)[0] == 0
            struct.pack_into(fmt, bad_raw, core + offset, value)
            path = args.out / (name + ".migration")
            path.write_bytes(bad_raw)
            reject(name, path, "qcom-sm8250-sdhci")
        raw = held.read_bytes()
        body = section_body(raw, "qcom-sm8250-sdhci")
        assert raw[body + 4 + 25 * 4 + 1] == 1
        core = body + 4 + 25 * 4 + 2 + 2 * 8
        assert struct.unpack_from(">IHHIHH", raw, core) == (0, 0, 0, 0, 0, 0)
        for name, offset, fmt, value in (
                ("held-reset-block-count", 6, ">H", 1),
                ("held-reset-command", 14, ">H", 0x802),
                ("held-reset-interrupt-enable", 52, ">H", 1)):
            bad_raw = bytearray(raw)
            assert struct.unpack_from(fmt, bad_raw, core + offset)[0] == 0
            struct.pack_into(fmt, bad_raw, core + offset, value)
            path = args.out / (name + ".migration")
            path.write_bytes(bad_raw)
            reject(name, path, "qcom-sm8250-sdhci")
        assert all(p["reaped"] for p in report["processes"])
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
        report["legacy_qemu_unchanged"] = not args.legacy_qemu or (
            sha(args.legacy_qemu) == args.legacy_qemu_sha256)
        report["test_unchanged"] = sha(__file__) == report["test_sha256"]
        report["sources_unchanged"] = all(sha(ROOT / n) == v for n, v in report["source_sha256"].items())
        report["passed"] &= (report["qemu_unchanged"] and report["test_unchanged"] and
                             report["sources_unchanged"] and report["legacy_qemu_unchanged"])
        report["elapsed_seconds"] = time.monotonic() - started
        (args.out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps({"passed": report["passed"], "checks": len(report["checks"]),
                          "elapsed_seconds": report["elapsed_seconds"],
                          "error": report.get("error")}, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
