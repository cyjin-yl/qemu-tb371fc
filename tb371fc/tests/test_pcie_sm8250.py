#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Execute RC0 initialization, absent-endpoint cleanup and real migration.

QTest drives the actual GCC/TLMM wires and the pinned public RC0 PHY sequence.
No Android, private device input, endpoint, Wi-Fi firmware or analog PHY is run.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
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
PARF, PHY, DBI = 0x1C00000, 0x1C06000, 0x60000000
ELBI, IATU, CONF, GCC = 0x60000F20, 0x60001000, 0x60100000, 0x100000
GPIO79 = 0x0F94F000
VOTE, GDSC, CORE_RESET, PHY_RESET = 0x52008, 0x6B004, 0x6B000, 0x6C01C
REF, REFGEN = 0x8C004, 0x6F02C
IRQ_MASK = sum(1 << bit for bit in (1, 9, 12, 14, 15, *range(23, 31)))
PIPE_PERIOD = 8 << 32  # QEMU Clock periods use 2^-32 ns units: 125 MHz.
PHY_DELAY = 1_000_000


class PcieRig(Rig):
    def __init__(self, qemu, directory, *, enabled=True, incoming=False,
                 cfg0_test=False):
        self.d = directory
        self.irq, self.events, self.connections = {}, [], []
        self.clock_ns = 0
        self.runtime = tempfile.TemporaryDirectory(prefix="pcie-")
        run = Path(self.runtime.name)
        self.log = (directory / "qemu.stderr").open("wb")
        machine = "tb371fc,ufs-enabled=off,gcc-boot-configured=off"
        if enabled:
            machine += ",pcie-reference=on"
        self.cmd = [str(qemu), "-M", machine, "-accel", "qtest", "-m", "128M",
                    "-display", "none", "-serial", "null", "-monitor", "none",
                    "-qtest", f"unix:{run}/qtest,server=on,wait=off",
                    "-qtest-log", "/dev/null", "-qmp",
                    f"unix:{run}/qmp,server=on,wait=off", "-S",
                    "-d", "unimp,guest_errors"]
        if cfg0_test:
            assert enabled
            self.cmd += ["-global", "qcom-sm8250-pcie.cfg0-test-endpoint=on"]
        if not enabled:
            # Match GCC's immutable profile only in the off comparison. On
            # machines must get this qualification from the board PCIe option.
            self.cmd += ["-global", "qcom-sm8250-gcc.parentless-gate-reference=on"]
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
                self.command("irq_intercept_out /machine/pcie0 sysbus-irq")
        except Exception as exc:
            self.close()
            stderr = (self.d / "qemu.stderr").read_text(errors="replace")[-4096:]
            raise RuntimeError(f"QEMU startup failed in {self.d.name}: {stderr}") from exc
        except BaseException:
            self.close()
            raise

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
        return self.monitor("qom-get", {
            "path": "/machine/pcie0/" + name,
            "property": "qtest-clock-period",
        })

    def perst(self, high):
        self.w(GPIO79, 1 << 9)  # GPIO function, output enabled.
        self.w(GPIO79 + 4, 2 if high else 0)

    def irq_level(self):
        self.r(PARF + 0x224)
        return self.irq.get(0, False)

    def close(self):
        try:
            super().close()
        finally:
            self.runtime.cleanup()


def power_and_clocks(r):
    r.perst(False)
    r.w(GCC + GDSC, 0)
    r.step(30_000)
    assert r.r(GCC + GDSC) & (1 << 31)
    # Explicit XO-derived reference setup, not a measured silicon rate.
    for cfg, cmd in ((0x6B03C, 0x6B038), (0x6F018, 0x6F014)):
        r.w(GCC + cfg, 1)
        r.w(GCC + cmd, 1)
    r.w(GCC + VOTE, 0x2F)  # All six RC0 votes except PIPE (bit 4).
    r.w(GCC + REF, 1)
    r.w(GCC + REFGEN, 1)
    r.step(30_000)
    for reset in (CORE_RESET, PHY_RESET):
        r.w(GCC + reset, 1)
        r.step(1_000_000)
        r.w(GCC + reset, 0)
        r.step(1_000_000)


def parf_setup(r):
    writes = [(0x1000, 4), (0x20, 0), (0x40, 0), (0x350, 0),
              (0, 0x365E), (0x174, 0x10), (0x22C, 0), (0x22C, IRQ_MASK),
              (0x358, 0x4000000), (0x1A8, 0x80000000)]
    observed = []
    for off, value in writes:
        r.w(PARF + off, value)
        actual = r.r(PARF + off)  # msm_pcie_write_reg's immediate readback.
        assert actual == value, (hex(off), hex(value), hex(actual))
        observed.append({"offset": hex(off), "write": value, "read": actual})
    return observed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.qemu, args.out = args.qemu.resolve(), args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    baseline = ROOT / "tb371fc/data/pcie-sm8250-phy.json"
    sequence = json.loads(baseline.read_text())["sequence"]
    report = {
        "schema_version": 1, "scope": __doc__,
        "vendor_commit": "9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1",
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "qemu_sha256": sha(args.qemu), "test_sha256": sha(__file__),
        "baseline_sha256": sha(baseline),
        "source_sha256": {n: sha(ROOT / n) for n in (
            "hw/pci-host/qcom-sm8250-pcie.c",
            "hw/pci-host/qcom-sm8250-pcie-phy.inc",
            "include/hw/pci-host/qcom-sm8250-pcie.h")},
        "helper_sha256": {n: sha(Path(__file__).with_name(n)) for n in (
            "test_ufs_sm8250.py", "test_ufs_migration.py",
            "test_geni_migration.py")},
        "private_inputs_used": False, "original_android_executed": False,
        "physical_phy_calibration_claimed": False,
        "endpoint_link_or_wifi_firmware_claimed": False,
        "checks": [], "processes": [], "migrations": [],
        "passed": False,
    }
    started = time.monotonic()
    live = None

    def check(name, condition, detail=None):
        row = {"name": name, "passed": bool(condition)}
        if detail is not None:
            row["detail"] = detail
        report["checks"].append(row)
        assert condition, row

    def start(name, **options):
        nonlocal live
        assert live is None
        directory = args.out / name
        directory.mkdir()
        live = PcieRig(args.qemu, directory, **options)
        report["processes"].append({"name": name})
        return live

    def close(expected=0):
        nonlocal live
        if live is not None:
            old, live = live, None
            old.close()
            report["processes"][-1].update({
                "exit_code": old.p.returncode,
                "stderr_sha256": sha(old.d / "qemu.stderr"),
            })
            check(old.d.name + "-expected-exit", old.p.returncode == expected,
                  old.p.returncode)

    def program_phy(r, *, omit=None):
        observed = []
        for item in sequence:
            off, value = item["offset"], item["value"]
            if off == omit:
                continue
            r.w(PHY + off, value)
            actual = r.r(PHY + off)
            assert actual == value, (hex(off), value, actual)
            observed.append({"offset": hex(off), "write": value, "read": actual})
            if item["delay_us"]:
                r.step(item["delay_us"] * 1000)
        return observed

    def save_load(name, r):
        path = args.out / (name + ".migration")
        clock_ns = r.clock_ns
        assert not r.monitor("query-status")["running"]
        r.monitor("migrate", {"uri": "file:" + str(path)})
        outgoing = wait_migration(r)
        close()
        r = start(name + "-receiver", incoming=True)
        r.monitor("migrate-incoming", {"uri": "file:" + str(path)})
        incoming = wait_migration(r)
        assert not r.monitor("query-status")["running"]
        r.monitor("cont")
        restored = int(r.command(f"clock_set {clock_ns}")[0], 0)
        r.monitor("stop")
        r.clock_ns = restored
        check(name + "-external-qtest-clock-aligned", restored == clock_ns)
        report["migrations"].append({
            "name": name, "source": outgoing, "receiver": incoming,
            "stream_sha256": sha(path), "stream_bytes": path.stat().st_size,
            "external_qtest_clock_ns": restored,
        })
        check(name + "-both-qmp-migrations-complete",
              outgoing["status"] == incoming["status"] == "completed")
        return r, path

    def rejected_load(name, path, expected, *, enabled=True):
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
            msg = json.loads(line)
            if "event" in msg:
                r.events.append(msg)
        else:
            raise AssertionError("QMP stream did not reach EOF")
        check(name + "-rejected-before-resume", code == 1 and expected in text
              and not any(e.get("event") == "RESUME" for e in r.events),
              {"exit_code": code, "expected_diagnostic": expected})
        close(expected=1)

    try:
        check("pinned-public-sequence-has-99-distinct-registers",
              len(sequence) == len({x["offset"] for x in sequence}) == 99)
        r = start("default-off", enabled=False)
        children = r.monitor("qom-list", {"path": "/machine"})
        check("default-profile-does-not-create-pcie-device",
              not any(x["name"] == "pcie0" for x in children))
        off_stream = args.out / "default-off.migration"
        r.monitor("migrate", {"uri": "file:" + str(off_stream)})
        check("default-off-state-saved-for-reverse-profile-rejection",
              wait_migration(r)["status"] == "completed")
        close()

        r = start("cold-source")
        check("cold-phy-generates-no-pipe-clock", r.period("phy-pipe-clk") == 0)
        # A powered-off write must not seed configuration for later activation.
        r.w(PARF + 0x1000, 4)
        power_and_clocks(r)
        check("powered-off-write-did-not-seed-device-type", r.r(PARF + 0x1000) == 0)
        check("unknown-parent-rate-is-distinct-from-closed-cfg-gate",
              r.period("cfg-clk") == 0 and not r.r(GCC + 0x6B024) & (1 << 31))
        report["parf_init"] = parf_setup(r)
        check("all-vendor-parf-writes-read-back", len(report["parf_init"]) == 10)

        # Even a required zero-valued write counts: reset zero alone cannot
        # impersonate a programmed tuning register.
        missing = next(x for x in sequence if x["value"] == 0 and
                       x["offset"] not in (0x800, 0x840, 0x844))
        program_phy(r, omit=missing["offset"])
        r.step(PHY_DELAY * 2)
        check("missing-zero-valued-phy-configuration-prevents-ready",
              r.period("phy-pipe-clk") == 0 and r.r(PHY + 0x814) == 0x40)
        r.w(PHY + missing["offset"], missing["value"])
        check("complete-configuration-does-not-complete-synchronously",
              r.period("phy-pipe-clk") == 0 and r.r(PHY + 0x814) == 0x40)
        r.step(PHY_DELAY - 1)
        check("phy-event-stays-pending-before-deadline", r.period("phy-pipe-clk") == 0)
        r.step(1)
        check("phy-parent-exists-before-consumer-pipe-gate",
              r.period("phy-pipe-clk") == PIPE_PERIOD and
              r.period("pipe-clk") == 0 and r.r(PHY + 0x814) == 0x40)
        r.w(GCC + VOTE, 0x3F)
        r.step()
        check("real-gcc-pipe-gate-delivers-125mhz-and-pcs-ready",
              r.period("pipe-clk") == PIPE_PERIOD and r.r(PHY + 0x814) == 0)

        # Replay all 99 fixed DT writes, including immediate readbacks, from
        # actual PHY reset before entering the exact no-endpoint init path.
        r.w(GCC + PHY_RESET, 1)
        r.w(PHY + 0x94, 0x55)
        check("asserted-phy-reset-stops-generated-clock", r.period("phy-pipe-clk") == 0)
        r.w(GCC + PHY_RESET, 0)
        check("writes-during-phy-reset-have-no-effect", r.r(PHY + 0x94) == 0)
        report["phy_init"] = program_phy(r)
        r.step(PHY_DELAY + 20_000)
        check("all-99-vendor-writes-and-readbacks-complete",
              len(report["phy_init"]) == 99 and r.r(PHY + 0x814) == 0)
        check("perst-low-keeps-ltssm-disabled", r.r(ELBI + 8) == 0x19000)
        r.perst(True)

        identity = r.r(DBI)
        r.w(DBI + 0x80C, (r.r(DBI + 0x80C) & ~0x1F00) | 0x100)
        # Exact source call uses (addr, clear, set): its target is DBI+0.
        r.w(DBI, (identity & ~0x8A8) | 0x20)
        check("vendor-gen3-call-to-read-only-id-is-harmless", r.r(DBI) == identity)
        r.w(DBI + 0x890, r.r(DBI + 0x890) & ~1)
        r.w(DBI + 0x154, 0x12345678)
        check("preset-writes-require-dbi-ro-write-enable", r.r(DBI + 0x154) == 0)
        r.w(DBI + 0x8BC, 1)
        r.w(DBI + 0x154, 0x55555555)
        r.w(DBI + 0x8BC, 0)
        r.w(DBI + 0x78, (r.r(DBI + 0x78) & ~0x7000) | 0x5000)
        check("vendor-preset-and-read-request-size-retained",
              r.r(DBI + 0x154) == 0x55555555 and r.r(DBI + 0x78) == 0x5000)
        r.w(PARF + 0x1B0, r.r(PARF + 0x1B0) | 0x100)
        polls = []
        for _ in range(21):
            r.step(5_000_000)
            polls.append({"elbi": r.r(ELBI + 8), "dll": r.r(DBI + 0x80),
                          "ltssm": r.r(PARF + 0x1B0) & 0x3F})
        report["link_poll"] = polls
        check("105ms-of-real-status-polls-never-invents-an-endpoint",
              all(p == {"elbi": 0, "dll": 0, "ltssm": 0} for p in polls))
        check("no-designware-forced-link-up-or-irq", r.r(DBI + 0x72C) == 0 and
              not r.irq_level() and r.r(PARF + 0x224) == 0)
        r.w(GPIO79, 0)
        r.w(GPIO79 + 4, 2)
        check("high-gpio-latch-without-output-enable-cannot-release-perst",
              r.r(ELBI + 8) == 0x19000)
        r.w(GPIO79, 1 << 9)
        check("gpio-output-enable-qualifies-the-perst-wire", r.r(ELBI + 8) == 0)

        check("type1-bus-numbers-reset-to-zero", r.r(DBI + 0x18) == 0)
        r.w(DBI + 0x18, 0xA5070100)
        check("type1-bus-number-dword-masks-pcie-latency-byte",
              r.r(DBI + 0x18) == 0x00070100)
        r.command(f"writeb {DBI + 0x19:#x} 0x02")
        r.command(f"writew {DBI + 0x1A:#x} 0xFF08")
        check("type1-byte-and-word-writes-preserve-neighboring-fields",
              r.r(DBI + 0x18) == 0x00080200 and
              int(r.command(f"readw {DBI + 0x18:#x}")[0], 0) == 0x0200)
        check("type1-bus-number-writes-do-not-invent-link-or-config-function",
              r.r(DBI + 0x72C) == 0 and r.r(CONF) == 0xFFFFFFFF)

        for size, op, expected in ((1, "b", 0xFF), (2, "w", 0xFFFF),
                                   (4, "l", 0xFFFFFFFF)):
            actual = int(r.command(f"read{op} {CONF + 0x12000:#x}")[0], 0)
            r.command(f"write{op} {CONF + 0x12000:#x} 0")
            check(f"absent-config-function-{size}-byte-access", actual == expected and
                  int(r.command(f"read{op} {CONF + 0x12000:#x}")[0], 0) == expected)

        # Program and preserve a real CFG0 window; no MEM/IO routing or DMA.
        window = [4, 0, CONF, 0, CONF + 0xFFF, 0x01000000, 0]
        for i, value in enumerate(window):
            r.w(IATU + 4 * i, value)
        r.w(IATU + 4, 1 << 31)
        window[1] = 1 << 31
        check("bounded-cfg0-translation-registers-retained",
              [r.r(IATU + 4 * i) for i in range(7)] == window)
        r.w(IATU + 8, CONF + 0x1000)
        check("active-iatu-window-cannot-be-partially-reprogrammed", r.r(IATU + 8) == CONF)
        r.w(IATU + 4, 0)
        r.w(IATU, 0)  # Memory type is unsupported when enabling.
        r.w(IATU + 4, 1 << 31)
        check("unsupported-iatu-memory-type-cannot-activate", r.r(IATU + 4) == 0)
        r.w(IATU, 4)
        r.w(IATU + 4, 1 << 31)

        # Linux 7.3 also writes the bases of DBI and iATU and the stream table.
        linux = {0x350: DBI, 0x354: 0, 0x35C: 0x80000000, 0x634: IATU, 0x638: 0,
                 0x2C00: 0, 0x2054: 0x01000100}
        check("stream-table-bypassed-after-reset", r.r(PARF + 0x2C00) == 1)
        for offset, value in linux.items():
            r.w(PARF + offset, value)
        r.w(PARF + 0x634, DBI)
        check("linux-bases-and-stream-table-retained-and-wrong-base-rejected",
              {o: r.r(PARF + o) for o in linux} == linux)

        before = {a: r.r(a) for a in (PARF + 0x1000, PHY + 0x840,
                                      DBI + 0x8BC, IATU + 8)}
        for address, value in ((PARF + 0x1000, 7), (PARF + 0x350, 0x1000),
                               (PHY + 0x840, 0x103), (DBI + 0x8BC, 2),
                               (PHY + 0x814, 0), (ELBI + 8, 0x400),
                               (PARF + 0x1B0, 0x80000000),
                               (PARF + 0x1004, 4), (PHY + 0xF80, 1),
                               (DBI + 0x8C0, 1), (ELBI + 0x0C, 1),
                               (IATU + 0x1C, 1)):
            r.w(address, value)
        for command in (f"writeb {PARF + 0x1000:#x} 0",
                        f"writew {PHY + 0x840:#x} 0",
                        f"writel {PARF + 0x1001:#x} 0"):
            r.command(command)
        check("unknown-reserved-status-and-misaligned-writes-preserve-state",
              {a: r.r(a) for a in before} == before and r.r(ELBI + 8) == 0)
        errors = (r.d / "qemu.stderr").read_text(errors="replace")
        for diagnostic in ("PARF write at 0x1004", "PHY write at 0xf80",
                           "DBI write at 0x8c0", "ELBI write at 0xc",
                           "iATU write at 0x1c"):
            check("strict-diagnostic-" + diagnostic.replace(" ", "-"), diagnostic in errors)

        # Known-open digital gates and known clock rates are different inputs.
        r.w(GCC + REF, 0)
        check("ref-gate-loss-stops-phy-parent-and-consumer",
              r.period("phy-pipe-clk") == r.period("pipe-clk") == 0 and
              r.r(PHY + 0x814) == 0x40)
        r.w(GCC + REF, 1)
        r.step(20_000)
        check("reopening-ref-requires-a-new-finite-init-event", r.period("phy-pipe-clk") == 0)
        r.step(PHY_DELAY + 20_000)
        check("ref-restoration-resumes-ready-but-still-no-link",
              r.r(PHY + 0x814) == 0 and r.r(ELBI + 8) == 0)
        # REFGEN's real RCG can select GPLL0. It is stopped in this explicit
        # cold profile; retain the branch request while changing its source.
        r.w(GCC + 0x6F018, 0x101)
        r.w(GCC + 0x6F014, 1)
        r.step(30_000)
        check("connected-stopped-refgen-source-cannot-sustain-ready",
              r.r(GCC + REFGEN) & 1 and r.period("refgen-clk") == 0 and
              r.period("phy-pipe-clk") == 0 and r.r(PHY + 0x814) == 0x40)
        r.w(GCC + 0x6F018, 1)
        r.w(GCC + 0x6F014, 1)
        r.step(30_000)
        check("refgen-source-restoration-keeps-init-event-finite",
              r.period("refgen-clk") > 0 and r.period("phy-pipe-clk") == 0)
        r.step(PHY_DELAY + 20_000)
        check("refgen-source-restoration-completes-digital-init",
              r.r(PHY + 0x814) == 0)
        for bit, name in ((1, "master"), (0, "slave"), (5, "slave-q2a")):
            r.w(GCC + VOTE, 0x3F & ~(1 << bit))
            check(name + "-gate-blocks-training-but-not-phy-parent",
                  r.r(ELBI + 8) == 0x19000 and r.period("phy-pipe-clk") == PIPE_PERIOD)
            r.w(GCC + VOTE, 0x3F)
            check(name + "-gate-restores-detect-only", r.r(ELBI + 8) == 0)
        r.w(GCC + VOTE, 0x2F)
        check("pipe-consumer-gate-loss-does-not-stop-its-own-parent",
              r.period("phy-pipe-clk") == PIPE_PERIOD and
              r.period("pipe-clk") == 0 and r.r(PHY + 0x814) == 0x40)
        r.w(GCC + VOTE, 0x3F)
        r.w(GCC + VOTE, 0x37)
        check("aux-vote-loss-stops-digital-phy", r.period("phy-pipe-clk") == 0)
        r.w(GCC + VOTE, 0x3F)
        r.step(PHY_DELAY + 20_000)
        check("aux-restoration-resumes-finite-init", r.r(PHY + 0x814) == 0)
        r.w(GCC + VOTE, 0x3B)  # Drop only the cfg gate, retaining other votes.
        r.w(PARF + 0x1000, 0)
        r.w(GCC + VOTE, 0x3F)
        r.step(PHY_DELAY + 20_000)
        check("gated-cfg-write-is-rejected-without-losing-stored-register",
              r.r(PARF + 0x1000) == 4)

        # Exact normal link-failure cleanup order from msm_pcie_enable().
        r.perst(False)
        check("perst-assertion-disables-training-without-claiming-linkdown-irq",
              r.r(ELBI + 8) == 0x19000 and not r.irq_level())
        r.w(PHY + 0x840, 0)
        check("phy-powerdown-immediate-readback-remains-accessible",
              r.r(PHY + 0x840) == 0 and r.period("phy-pipe-clk") == 0)
        r.w(GCC + VOTE, 0x2F)
        r.w(GCC + VOTE, 0)
        r.w(GCC + REF, 0)
        r.w(GCC + REFGEN, 0)
        r.w(GCC + GDSC, 1)
        r.step(30_000)
        check("normal-failure-cleanup-reaches-powered-off-no-clock-state",
              not r.r(GCC + GDSC) & (1 << 31) and r.period("phy-pipe-clk") == 0)

        power_and_clocks(r)
        check("power-cycle-clears-core-phy-and-iatu-configuration",
              r.r(PARF + 0x1000) == 0 and r.r(PHY + 0x840) == 0 and
              r.r(PHY + 0x800) == 1 and r.r(IATU + 4) == 0 and
              r.r(DBI + 0x154) == 0 and r.r(DBI + 0x18) == 0)
        parf_setup(r)
        r.w(GCC + VOTE, 0x3F)
        program_phy(r)
        r.step(PHY_DELAY - 3000)
        r.w(GCC + GDSC, 1)
        r.step(3000)
        # Read Clock properties FIRST. A register read would call update and
        # could conceal stale PIPE output left by a reentrant GCC callback.
        race_periods = {n: r.period(n) for n in ("phy-pipe-clk", "pipe-clk")}
        check("same-deadline-gdsc-collapse-leaves-no-stale-pipe-output",
              race_periods == {"phy-pipe-clk": 0, "pipe-clk": 0}, race_periods)
        check("same-deadline-collapse-really-removes-controller-power",
              not r.r(GCC + GDSC) & (1 << 31))
        power_and_clocks(r)
        parf_setup(r)
        program_phy(r)
        r.step(200_000)
        check("migration-source-has-a-pending-phy-event",
              r.period("phy-pipe-clk") == 0 and r.r(PHY + 0x814) == 0x40)
        r.w(DBI + 0x18, 0x00030100)
        r, pending = save_load("pending-phy", r)
        check("type1-bus-numbers-migrate-without-exposing-endpoint",
              r.r(DBI + 0x18) == 0x00030100 and r.r(CONF) == 0xFFFFFFFF)
        r.w(DBI + 0x18, 0)
        check("migration-preserves-all-99-programmed-values",
              all(r.r(PHY + x["offset"]) == x["value"] for x in sequence))
        r.step(799_999)
        check("migrated-event-does-not-complete-before-remaining-deadline",
              r.period("phy-pipe-clk") == 0)
        r.step(1)
        check("migrated-event-completes-at-original-deadline",
              r.period("phy-pipe-clk") == PIPE_PERIOD)
        r.w(GCC + VOTE, 0x3F)
        r.step()
        r.perst(True)
        r.w(PARF + 0x1B0, r.r(PARF + 0x1B0) | 0x100)
        r, ready = save_load("ready-no-endpoint", r)
        check("ready-clock-and-no-endpoint-training-state-migrate-together",
              r.period("phy-pipe-clk") == PIPE_PERIOD and
              r.period("pipe-clk") == PIPE_PERIOD and r.r(PHY + 0x814) == 0 and
              r.r(ELBI + 8) == 0 and not r.irq_level())
        r.w(GCC + CORE_RESET, 1)
        r.w(PARF + 0x1000, 4)
        r.w(GCC + CORE_RESET, 0)
        check("core-reset-clears-configuration-and-rejects-held-reset-write",
              r.r(PARF + 0x1000) == 0 and r.r(PARF + 0x40) == 1 and
              r.period("phy-pipe-clk") == 0)
        # Leave no pending event before moving this isolated QTest clock close
        # to its signed limit. The final START cannot represent a full delay.
        r.w(PHY + 0x844, 0)
        parf_setup(r)
        near_limit = (1 << 63) - 500_000
        r.monitor("cont")
        r.clock_ns = int(r.command(f"clock_set {near_limit}")[0], 0)
        r.monitor("stop")
        check("large-virtual-clock-fixture-reaches-the-requested-time",
              r.clock_ns == near_limit)
        r.w(PHY + 0x844, 3)
        check("unrepresentable-full-delay-fails-closed-without-overflow",
              r.period("phy-pipe-clk") == 0 and r.r(PHY + 0x814) == 0x40 and
              r.period("phy-pipe-clk") == 0)
        close()

        rejected_load("off-profile-receiver", ready,
                      "tb371fc/pcie-reference-config", enabled=False)
        rejected_load("on-profile-receiver", off_stream,
                      "tb371fc/pcie-reference-config")
        # v1 wire prefix: profile + 15 PARF + 17 DBI + 8*7 iATU u32s,
        # then the 99 PHY bytes. Verify the expected value before mutation.
        raw = bytearray(pending.read_bytes())
        body = section_body(raw, "qcom-sm8250-pcie")
        power_byte = body + 4 * (1 + 15 + 17 + 8 * 7)
        assert raw[power_byte] == 3
        raw[power_byte] = 0x83
        bad = args.out / "reserved-phy-bit.migration"
        bad.write_bytes(raw)
        rejected_load("reserved-phy-receiver", bad, "qcom-sm8250-pcie")
        stale = bytearray(pending.read_bytes())
        # Retain all valid register bytes but forge POWER=0 and cancel the
        # pending event. Mask checks alone cannot reject this impossible state.
        power_wire = body + 4 * (1 + 15 + 17 + 8 * 7) + 2 * 99 + 1
        assert stale[power_wire] == 1 and stale[power_wire + 4] == 0
        stale[power_wire] = 0
        stale[power_wire + 6:power_wire + 14] = b"\xff" * 8
        stale_path = args.out / "stale-powered-off.migration"
        stale_path.write_bytes(stale)
        rejected_load("stale-powered-off-receiver", stale_path, "qcom-sm8250-pcie")
        r = start("native-cfg0-test", cfg0_test=True)
        power_and_clocks(r)
        parf_setup(r)
        r.w(GCC + VOTE, 0x3F)
        program_phy(r)
        r.step(PHY_DELAY + 20_000)
        r.w(DBI + 0x18, 0x00010100)
        r.w(PARF + 0x1B0, r.r(PARF + 0x1B0) | 0x100)

        def cfg_window(kind, bdf):
            r.w(IATU + 4, 0)
            for i, value in enumerate((kind, 0, CONF, 0, CONF + 0xFFF, bdf, 0)):
                r.w(IATU + 4 * i, value)
            r.w(IATU + 4, 1 << 31)

        cfg_window(4, 1 << 24)
        r.perst(False)
        check("cfg0-endpoint-hidden-while-perst-asserted",
              r.r(CONF) == 0xFFFFFFFF and not r.r(DBI + 0x72C))
        r.perst(True)
        check("cfg0-reads-real-inert-endpoint-on-native-config-aperture",
              r.r(CONF) == 0x82501234 and bool(r.r(DBI + 0x72C) & (1 << 4)))
        r.command(f"writeb {CONF + 0x3C:#x} 0x5a")
        check("cfg0-real-pci-config-write-read",
              int(r.command(f"readb {CONF + 0x3C:#x}")[0], 0) == 0x5A)
        for why, kind, target in (
                ("wrong-bus", 4, 2 << 24), ("wrong-device", 4, (1 << 24) | (1 << 19)),
                ("wrong-function", 4, (1 << 24) | (1 << 16)), ("cfg1", 5, 1 << 24)):
            cfg_window(kind, target)
            r.command(f"writeb {CONF + 0x3C:#x} 0xff")
            check("cfg0-" + why + "-does-not-reach-endpoint", r.r(CONF) == 0xFFFFFFFF)
        cfg_window(4, 1 << 24)
        check("cfg0-wrong-target-writes-left-config-intact",
              int(r.command(f"readb {CONF + 0x3C:#x}")[0], 0) == 0x5A)
        check("cfg0-outside-enabled-window", r.r(CONF + 0x1000) == 0xFFFFFFFF)
        r.w(IATU + 4, 0)
        check("cfg0-disabled-window", r.r(CONF) == 0xFFFFFFFF)
        cfg_window(4, 1 << 24)
        r.w(GCC + REF, 0)
        check("cfg0-refclock-loss-masks-endpoint-and-link",
              r.r(CONF) == 0xFFFFFFFF and not r.r(DBI + 0x72C))
        r.w(GCC + REF, 1)
        r.step(PHY_DELAY + 20_000)
        check("cfg0-refclock-restoration-returns-endpoint", r.r(CONF) == 0x82501234)
        close()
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
        report["sources_unchanged"] = all(sha(ROOT / n) == v for n, v in
                                           report["source_sha256"].items())
        report["passed"] &= (report["qemu_unchanged"] and report["test_unchanged"]
                              and report["sources_unchanged"])
        report["elapsed_seconds"] = time.monotonic() - started
        (args.out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps({"passed": report["passed"], "checks": len(report["checks"]),
                          "elapsed_seconds": report["elapsed_seconds"],
                          "error": report.get("error")}, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
