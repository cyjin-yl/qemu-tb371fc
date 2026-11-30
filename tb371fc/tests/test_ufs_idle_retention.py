#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Real GCC/UFS idle retention, reset boundaries and diagnostic reads.

All transfers use a new synthetic block device and real QTest DMA. Power,
retention and resets are driven through board MMIO. No forced PHY readiness,
firmware success, physical calibration or Android boot is claimed.
"""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import struct
import tempfile
import time
import traceback

from test_geni_migration import wait_migration
from test_gpucc_sm8250 import file_channels
from test_ufs_migration import section_body
from test_ufs_sm8250 import Rig, ROOT, HCI, PHY, GCC, UTRL, sha

if not __debug__:
    raise SystemExit("Acceptance requires Python assertions; do not use -O.")

TYPE = "qcom-sm8250-ufs"
DEVICE = "/machine/ufs"
SUBSECTION = TYPE + "/gdsc-retention"
GDSC, BCR = GCC + 0x77004, GCC + 0x77000
UFS_IO = 0x0f000000 + 0x5b8004  # Board's mapped TLMM aperture + dedicated pad.
RAM = 0x80010000
RETAIN_FF, COLLAPSE, POWERED = 1 << 11, 1, 1 << 31
PHY_POWER, PHY_RESET, PHY_START, PHY_READY = 0xc04, 0xc08, 0xc00, 0xd80
UCCS, UHXS, UHES, UCRDY = 1 << 10, 1 << 5, 1 << 6, 1 << 3
HOST_BRANCHES = (0x77018, 0x77010, 0x770cc, 0x7705c, 0x7709c, 0x8c000)
SYMBOL_BRANCHES = (0x7701c, 0x77020, 0x770b8)
CLOCKS = ("core-clk", "iface-clk", "unipro-clk", "aggre-clk",
          "phy-aux-clk", "qref-clk", "tx-lane0", "rx-lane0", "rx-lane1")
CONFIG = (0x24, 0x34, 0x50, 0x54, 0x60, 0x70, 0x74, 0x80, 0xdc, 0xe0)
DUMP_WINDOWS = (
    ("COM", 0x000, 0x1c0), ("PCS", 0xc00, 0xe00),
    ("RX0", 0x600, 0x800), ("RX1", 0xa00, 0xc00),
    ("TX0", 0x400, 0x56c), ("TX1", 0x800, 0x96c),
)
CONTRACT = ROOT / "tb371fc/docs/ufs-qmp-registers.json"
ROWS = json.loads(CONTRACT.read_text())["registers"]
KNOWN = {entry["offset"]: entry for entry in ROWS}
SAMPLE = next(entry["offset"] for entry in ROWS if entry["required"] and
              entry["documented_driver_values"] and entry["documented_driver_values"][0])
PIN = "9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1"

# Fixed Linux v6.12.114 phy-qcom-qmp-ufs.c (blob ca943ce4c8a9ea46725680c41b9217c0d51e00d8).
# Exact sm8250 G4/HS-B table order; offsets use this board's QMP v4 layout.
# Values are driver programming, not measured analog calibration or POR state.
UPSTREAM_QMP = {
    "version": "v6.12.114",
    "blob": "ca943ce4c8a9ea46725680c41b9217c0d51e00d8",
    "path": "drivers/phy/qualcomm/phy-qcom-qmp-ufs.c",
}
UPSTREAM_TABLES = {
    "sm8150_ufsphy_serdes": (
        (0x94, 0xd9), (0x158, 0x11), (0x15c, 0x00), (0xa4, 0x01),
        (0x10c, 0x02), (0x58, 0x0f), (0x124, 0x00), (0x1bc, 0x11),
        (0xbc, 0x82), (0x74, 0x06), (0x7c, 0x16), (0x84, 0x36),
        (0xac, 0xff), (0xb0, 0x0c), (0x1ac, 0xac), (0x1b0, 0x1e),
        (0xc4, 0x98), (0x78, 0x06), (0x80, 0x16), (0x88, 0x36),
        (0xb4, 0x32), (0xb8, 0x0f), (0x1b4, 0xdd), (0x1b8, 0x23),
    ),
    "sm8150_ufsphy_tx": (
        (0x4d8, 0x06), (0x4dc, 0x03), (0x4e0, 0x01), (0x4e4, 0x00),
        (0x484, 0x05), (0x4b8, 0x0c),
    ),
    "sm8150_ufsphy_rx": (
        (0x720, 0x24), (0x71c, 0x0f), (0x724, 0x1e), (0x728, 0x18),
        (0x630, 0x0a), (0x634, 0x4b), (0x644, 0xf1), (0x63c, 0x80),
        (0x648, 0x80), (0x608, 0x0c), (0x614, 0x04), (0x680, 0x1b),
        (0x6ec, 0x06), (0x6f0, 0x04), (0x6f4, 0x1d), (0x714, 0x00),
        (0x700, 0x10), (0x6f8, 0xc0), (0x6fc, 0x00), (0x770, 0x36),
        (0x774, 0x36), (0x778, 0xf6), (0x77c, 0x3b), (0x780, 0x3d),
        (0x784, 0xe0), (0x788, 0xc8), (0x78c, 0xc8), (0x790, 0x3b),
        (0x794, 0xb1), (0x798, 0xe0), (0x79c, 0xc8), (0x7a0, 0xc8),
        (0x7a4, 0x3b), (0x7a8, 0xb1),
    ),
    "sm8150_ufsphy_pcs": (
        (0xd58, 0x6d), (0xc30, 0x0a), (0xc38, 0x02), (0xdd8, 0x43),
        (0xd24, 0x1f), (0xd50, 0xff), (0xde0, 0x02),
    ),
    "sm8250_ufsphy_hs_g4_tx": (
        (0x484, 0xe5),
    ),
    "sm8250_ufsphy_hs_g4_rx": (
        (0x634, 0x5a), (0x648, 0x81), (0x608, 0x0e), (0x680, 0x6f),
        (0x6e8, 0x04), (0x6ec, 0x00), (0x6f0, 0x09), (0x6f4, 0x07),
        (0x710, 0x17), (0x700, 0x20), (0x6f8, 0x80), (0x6fc, 0x01),
        (0x770, 0x3f), (0x774, 0xff), (0x778, 0xff), (0x77c, 0x7f),
        (0x780, 0x2c), (0x784, 0x6d), (0x788, 0x6d), (0x78c, 0xed),
        (0x794, 0x3c),
    ),
    "sm8150_ufsphy_hs_g4_pcs": (
        (0xc30, 0x10), (0xc60, 0x0a),
    ),
    "sm8150_ufsphy_hs_b_serdes": (
        (0x10c, 0x06),
    ),
}



def write_json(path, obj):
    Path(path).write_text(json.dumps(obj, indent=2) + "\n")


class IdleRig(Rig):
    """Reuse the UFS engine; use short sockets and retain full wire logs."""

    def __init__(self, qemu, directory, *, disk, incoming=False):
        self.artifacts = directory
        self.clock_ns = 0
        self.qtlog = (directory / "qtest.jsonl").open("w")
        self.qmplog = (directory / "qmp.jsonl").open("w")
        self.runtime = tempfile.TemporaryDirectory(prefix="ufsidle-")
        self.closed = False
        super().__init__(qemu, Path(self.runtime.name), disk=disk,
                         incoming=incoming, autostart=False,
                         extra_args=("-machine", "ufs-qref-handoff=off"))
        if not incoming:
            self.monitor("cont")

    def command(self, line):
        self.qtlog.write(json.dumps({"send": line, "virtual_ns": self.clock_ns}) + "\n")
        self.qtlog.flush()
        result = super().command(line)
        self.qtlog.write(json.dumps({"reply": result, "irq": self.irq}) + "\n")
        self.qtlog.flush()
        return result

    def monitor(self, name, args=None):
        self.qmplog.write(json.dumps({"execute": name, "arguments": args}) + "\n")
        self.qmplog.flush()
        result = super().monitor(name, args)
        self.qmplog.write(json.dumps({"return": result}) + "\n")
        self.qmplog.flush()
        return result

    def step(self, ns=20000):
        self.clock_ns = super().step(ns)
        return self.clock_ns

    def set_clock(self, ns):
        self.clock_ns = int(self.command(f"clock_set {ns}")[0], 0)
        assert self.clock_ns == ns

    def link(self):
        return self.monitor("qom-get", {"path": DEVICE, "property": "link-state"})

    def periods(self):
        return {name: self.monitor("qom-get", {
            "path": DEVICE + "/" + name, "property": "qtest-clock-period"})
            for name in CLOCKS}

    def config(self):
        return {hex(off): self.r(HCI + off) for off in CONFIG}

    def snapshot(self):
        return {"configuration": self.config(), "hcs": self.r(HCI + 0x30),
                "is": self.r(HCI + 0x20), "link": self.link(),
                "hci_version": self.r(HCI + 8), "phy_ready": self.r(PHY + PHY_READY),
                "phy_reset": self.r(PHY + PHY_RESET), "phy_sample": self.r(PHY + SAMPLE),
                "gdsc": self.r(GDSC), "periods": self.periods()}

    def wire(self, expected):
        self.r(RAM)  # Drain real IRQ notifications without device-side updates.
        assert self.irq.get(0, False) is expected, self.irq

    def begin_uic(self, command, attr=0, value=0, selector=0):
        self.w(HCI + 0x20, 0xffffffff)
        self.w(HCI + 0x94, (attr << 16) | selector)
        self.w(HCI + 0x98, 0)
        self.w(HCI + 0x9c, value)
        self.w(HCI + 0x90, command)

    def nop(self):
        status, response, _ = self.transfer(bytes(32))
        assert status == 0 and response[0] == 0x20, (status, response[:12].hex())
        return {"ocs": status, "response": response[:12].hex()}

    def close(self):
        if self.closed:
            return
        try:
            super().close()
        finally:
            self.closed = True
            self.qtlog.close()
            self.qmplog.close()
            log = Path(self.runtime.name) / "qemu.stderr"
            if log.exists():
                shutil.copy2(log, self.artifacts / "qemu.stderr")
            self.runtime.cleanup()


class Suite:
    def __init__(self, args, report):
        self.args, self.report = args, report
        self.rigs = []

    def new(self, name, *, incoming=False, disk=None):
        directory = self.args.out / name
        directory.mkdir()
        if disk is None:
            disk = directory / "disk.raw"
            with disk.open("xb") as stream:
                stream.truncate(64 * 1024 * 1024)
        rig = IdleRig(self.args.qemu, directory, disk=disk, incoming=incoming)
        self.rigs.append(rig)
        return rig

    def good(self, condition, name, detail=None):
        row = {"name": name, "passed": bool(condition)}
        if detail is not None:
            row["detail"] = detail
        self.report["checks"].append(row)
        assert condition, row
        print("PASS", len(self.report["checks"]), name, flush=True)

    def finish(self, rig, expected=0):
        if getattr(rig, "recorded", False):
            return
        rig.close()
        rig.recorded = True
        code = rig.p.returncode
        self.report["processes"].append({
            "name": rig.artifacts.name, "returncode": code, "expected_returncode": expected,
            "stderr_sha256": sha(rig.artifacts / "qemu.stderr"),
        })
        assert code == expected, (rig.artifacts.name, code, expected)

    def cleanup(self):
        for rig in self.rigs:
            if not rig.closed:
                rig.close()


def initialize(r, *, retention=True):
    r.w(GDSC, RETAIN_FF if retention else 0)
    r.step(30000)
    assert r.r(GDSC) & POWERED
    for offset in HOST_BRANCHES:
        r.w(GCC + offset, 1)
    r.step()
    r.w(HCI + 0x34, 1)
    r.w(HCI + 0x24, 0x71fff)
    assert sum(entry["required"] for entry in ROWS) == 111
    for entry in ROWS:
        if entry["documented_driver_values"]:
            r.w(PHY + entry["offset"], entry["documented_driver_values"][0])
    r.w(PHY + PHY_POWER, 1)
    r.w(PHY + PHY_RESET, 0)
    r.w(PHY + PHY_START, 1)
    r.step(50000)
    assert r.r(PHY + PHY_READY) == 1
    for offset in SYMBOL_BRANCHES:
        r.w(GCC + offset, 1)
    r.step()
    assert r.uic(0x16)[0] == 0
    r.w(HCI + 0x50, UTRL)
    r.w(HCI + 0x54, 0)
    r.w(HCI + 0x60, 1)
    r.w(HCI + 0x70, 0x80018000)
    r.w(HCI + 0x74, 0)
    r.w(HCI + 0x80, 1)
    # Legal writable register witnesses, not measured hardware reset values.
    r.w(HCI + 0xdc, 0x100)
    r.w(HCI + 0xe0, 0x81)
    assert r.uic(2, 0x9007, 12)[0] == 0
    assert r.nop()["ocs"] == 0
    assert r.link() == "active" and r.r(HCI + 0x30) & 0xf == 0xf


def enter(r, *, pending_irq=False):
    if pending_irq:
        r.w(HCI + 0x24, UCCS | UHES)
        r.begin_uic(0x17)
        r.step(1000)
        assert r.r(HCI + 0x20) & (UCCS | UHES) == UCCS | UHES
        r.wire(True)
    else:
        assert r.uic(0x17)[0] == 0
    assert r.link() == "hibern8"


def gate(r):
    for off in (0x734, 0xb34):
        r.w(PHY + off, r.r(PHY + off) | 0x20)
    r.w(PHY + PHY_POWER, 0)
    for off in SYMBOL_BRANCHES + HOST_BRANCHES:
        r.w(GCC + off, 0)
    r.step(20000)
    assert all(value == 0 for value in r.periods().values())


def collapse(r, *, retention=True):
    r.w(GDSC, COLLAPSE | (RETAIN_FF if retention else 0))
    r.step(3000)
    assert not r.r(GDSC) & POWERED
    r.wire(False)


def restore_power_clocks(r, *, retention=True, qref=True, phy_power=True):
    r.w(GDSC, RETAIN_FF if retention else 0)
    r.step(3000)
    assert r.r(GDSC) & POWERED
    for off in HOST_BRANCHES + SYMBOL_BRANCHES:
        r.w(GCC + off, 0 if (off == 0x8c000 and not qref) else 1)
    for off in (0x734, 0xb34):
        r.w(PHY + off, r.r(PHY + off) & ~0x20)
    if phy_power:
        r.w(PHY + PHY_POWER, 1)


def clock_only_and_retained_cycle(s, *, expect_loss=False):
    for power_cycle in (False, True):
        name = "retained-cycle" if power_cycle else "clock-only"
        r = s.new(name)
        initialize(r)
        enter(r, pending_irq=power_cycle)
        before = r.snapshot()
        assert before["configuration"]["0x34"] == 1 and before["phy_sample"] != 0
        gate(r)
        s.good(r.link() == "hibern8" and all(x == 0 for x in r.periods().values()),
               name + "_stopped_real_clocks_preserve_hibern8")
        if power_cycle:
            collapse(r)
            # MMIO is still inaccessible during retention. These writes must
            # neither clear the stored interrupt nor alter the preserved lists.
            for off, value in ((0x20, 0xffffffff), (0x24, 0), (0x34, 0), (0x50, 0)):
                r.w(HCI + off, value)
            r.w(PHY + SAMPLE, 0)
            r.wire(False)
        restore_power_clocks(r)
        r.step(50000)
        after = r.snapshot()
        s.report["cycles"].append({"name": name, "before": before, "after": after,
                                  "HCE_lists_or_calibration_rewritten_on_resume": False})
        s.good(after["hci_version"] == 0x300 and after["periods"]["iface-clk"] > 0,
               name + "_resume_observation_has_accessible_live_HCI")
        if power_cycle and expect_loss:
            s.good(all(value == 0 for value in after["configuration"].values()) and
                   after["hcs"] == 0 and after["link"] == "down" and
                   after["phy_sample"] == 0 and after["phy_reset"] == 1,
                   "old_binary_retained_GDSC_collapse_reproduces_full_controller_loss")
            r.begin_uic(0x18)
            r.step(20000)
            s.good(r.r(HCI + 0x20) & UCCS == 0 and r.r(HCI + 0x34) == 0,
                   "old_binary_exit_request_cannot_complete_without_HCE")
            s.finish(r)
            continue
        s.good(after["configuration"] == before["configuration"] and
               after["hcs"] == before["hcs"] and after["link"] == "hibern8" and
               after["phy_sample"] == before["phy_sample"],
               name + "_configuration_and_protocol_state_survive_without_reinit")
        if power_cycle:
            r.wire(True)
            s.good(after["is"] == before["is"], "retained_pending_IRQ_restores_after_power_on")
            r.w(HCI + 0x20, 0xffffffff)
            r.wire(False)
            s.good(r.r(HCI + 0x20) == 0, "restored_pending_IRQ_remains_W1C")
        s.good(r.uic(0x18)[0] == 0 and r.link() == "active",
               name + "_hibern8_exit_uses_retained_controller")
        s.good(r.uic(1, 0x9007) == (0, 12),
               name + "_DME_programming_survives")
        s.good(r.nop()["ocs"] == 0, name + "_real_NOP_DMA_uses_retained_request_list")
        s.finish(r)


def early_exit_and_missing_clock(s):
    r = s.new("early-exit")
    initialize(r)
    enter(r)
    before = r.config()
    gate(r)
    collapse(r)
    restore_power_clocks(r)
    zero = r.clock_ns
    assert r.r(PHY + PHY_READY) == 0 and r.r(HCI + 0x30) & UCRDY
    r.begin_uic(0x18)
    r.step(999)
    s.good(r.r(HCI + 0x20) & UCCS == 0 and not r.r(HCI + 0x30) & UCRDY,
           "early_exit_does_not_fake_immediate_UIC_completion")
    r.step(9001)
    s.good(r.r(PHY + PHY_READY) == 1 and r.r(HCI + 0x20) & UCCS == 0 and
           r.link() == "hibern8", "qualified_PHY_ready_precedes_deferred_exit")
    r.step(999)
    s.good(r.r(HCI + 0x20) & UCCS == 0, "deferred_UIC_waits_its_final_1000_ns")
    r.step(1)
    s.good(r.clock_ns - zero == 11000 and r.r(HCI + 0x98) & 0xff == 0 and
           r.r(HCI + 0x20) & (UCCS | UHXS) == UCCS | UHXS and
           r.r(HCI + 0x30) & UCRDY and r.link() == "active",
           "early_exit_completes_at_real_10us_PHY_plus_1us_UIC_deadline")
    s.good(r.config() == before and r.nop()["ocs"] == 0,
           "early_exit_keeps_request_lists_and_real_DMA")
    enter(r)
    gate(r)
    collapse(r)
    restore_power_clocks(r, qref=False)
    r.w(GCC + 0x7709c, 0)  # Real AUX loss cancels the PCS timer.
    r.begin_uic(0x18)
    r.step(1000)
    s.good(r.r(HCI + 0x20) & UCCS and r.r(HCI + 0x98) & 0xff != 0 and
           r.periods()["phy-aux-clk"] == 0 and r.link() == "hibern8",
           "missing_AUX_fails_finitely_without_fictitious_PHY_event")
    r.step(100000)
    s.good(r.periods()["phy-aux-clk"] == 0 and r.link() == "hibern8",
           "missing_clock_cannot_self_heal_by_elapsed_time")
    r.w(GCC + 0x7709c, 1)
    r.step(10000)
    s.good(r.uic(0x18)[0] == 0 and r.nop()["ocs"] == 0,
           "actual_clock_restoration_allows_new_exit_and_DMA")
    s.finish(r)


def cold_loss_and_reset_boundaries(s):
    for reason in ("no-retain-ff", "active-link", "HCE-zero", "BCR-held",
                   "device-reset", "clear-ff-while-off"):
        r = s.new(reason)
        keep = reason != "no-retain-ff"
        initialize(r, retention=keep)
        if reason != "active-link":
            enter(r)
        if reason == "HCE-zero":
            r.w(HCI + 0x34, 0)
        gate(r)
        collapse(r, retention=keep)
        if reason == "BCR-held":
            r.w(BCR, 1)
        elif reason == "device-reset":
            assert r.r(UFS_IO) & 1
            r.w(UFS_IO, 0)
            assert r.r(UFS_IO) & 1 == 0 and r.link() == "down"
        elif reason == "clear-ff-while-off":
            r.w(GDSC, COLLAPSE)
            keep = False
        if reason == "BCR-held":
            r.w(BCR, 0)
        elif reason == "device-reset":
            r.w(UFS_IO, 1)
            assert r.r(UFS_IO) & 1
        restore_power_clocks(r, retention=keep)
        r.step(20000)
        current = r.snapshot()
        s.good(current["configuration"]["0x34"] == 0 and current["hcs"] == 0 and
               current["configuration"]["0x50"] == 0 and
               current["configuration"]["0x60"] == 0 and current["link"] == "down",
               reason + "_does_not_restore_an_enabled_controller")
        # Peripheral device-reset clears protocol/HCI state; it need not reset
        # the host's independent PHY calibration bytes. BCR/cold power does.
        if reason != "device-reset":
            s.good(current["phy_ready"] == 0 and current["phy_reset"] == 1 and
                   current["phy_sample"] == 0, reason + "_requires_real_PHY_reinitialization")
        r.begin_uic(0x18)
        r.step(20000)
        s.good(r.r(HCI + 0x20) & UCCS == 0 and r.link() == "down",
               reason + "_cannot_resume_by_only_issuing_hibern8_exit")
        s.finish(r)

    r = s.new("collapse-during-UIC")
    initialize(r)
    enter(r)
    r.w(GDSC, RETAIN_FF | COLLAPSE)
    r.step(2500)
    assert r.r(GDSC) & POWERED
    r.begin_uic(1, attr=0x9007)
    assert not r.r(HCI + 0x30) & UCRDY
    r.step(500)
    assert not r.r(GDSC) & POWERED
    restore_power_clocks(r)
    r.step(20000)
    s.good(r.r(HCI + 0x34) == 0 and r.link() == "down" and
           r.r(HCI + 0x20) & UCCS == 0,
           "actual_UIC_busy_at_power_fall_cold_resets_and_cancels_old_timer")
    s.finish(r)

    for kind in ("PHY-software-reset", "CFG1-PHY-reset"):
        r = s.new(kind)
        initialize(r)
        # Mainline QMP uses PCS reset during ordinary H8 analog power-off.
        # A reset from ACTIVE remains destructive. CFG1 is the distinct
        # protocol reset and is not used by sm8250's PCS-based gating path.
        if kind == "CFG1-PHY-reset":
            enter(r)
        before = r.config()
        address, bit = ((PHY + PHY_RESET, 1) if kind == "PHY-software-reset"
                        else (HCI + 0xdc, 2))
        original = r.r(address)
        r.w(address, original | bit)
        s.good(r.link() == "down" and r.r(PHY + PHY_READY) == 0 and
               r.r(HCI + 0x34) == 1 and r.r(HCI + 0x50) == before["0x50"],
               kind + "_drops_protocol_without_fabricating_HCI_reset")
        r.w(address, original & ~bit)
        r.step(10000)
        s.good(r.uic(0x18)[0] != 0 and r.link() == "down",
               kind + "_cannot_resume_by_only_issuing_hibern8_exit")
        s.good(r.uic(0x16)[0] == 0 and r.nop()["ocs"] == 0,
               kind + "_normal_link_startup_recovers_existing_request_list")
        s.finish(r)


def upstream_program_phy(r):
    """qmp_ufs_init_registers: base, G4 overlay, then optional HS-B."""
    stages = (
        ("sm8150_ufsphy_serdes", 0),
        ("sm8150_ufsphy_tx", 0), ("sm8150_ufsphy_rx", 0),
        ("sm8150_ufsphy_tx", 0x400), ("sm8150_ufsphy_rx", 0x400),
        ("sm8150_ufsphy_pcs", 0),
        ("sm8250_ufsphy_hs_g4_tx", 0), ("sm8250_ufsphy_hs_g4_rx", 0),
        ("sm8250_ufsphy_hs_g4_tx", 0x400), ("sm8250_ufsphy_hs_g4_rx", 0x400),
        ("sm8150_ufsphy_hs_g4_pcs", 0),
        ("sm8150_ufsphy_hs_b_serdes", 0),
    )
    final, count = {}, 0
    for table, lane_offset in stages:
        for offset, value in UPSTREAM_TABLES[table]:
            offset += lane_offset
            row = KNOWN[offset]
            assert table in row["tables"] and value in row["documented_driver_values"]
            r.w(PHY + offset, value)
            final[offset] = value
            count += 1
    assert count == 158 and len(final) == 116
    assert all(row["offset"] in final for row in ROWS if row["required"])
    assert all(r.r(PHY + offset) == value for offset, value in final.items())
    return {"table_order": [{"table": table, "lane_offset": off} for table, off in stages],
            "write_count": count, "unique_words": len(final),
            "required_words": sum(row["required"] for row in ROWS),
            "readback_matches_final_programming": True}


def upstream_power_cycles(s):
    """Reproduce the real PCS-based QMP disable/enable sequence."""
    for scenario in ("clock-only", "retained-collapse", "reset-migration"):
        name = "upstream-" + scenario
        r = s.new(name)
        initialize(r)
        enter(r)
        before = r.snapshot()
        r.w(PHY + PHY_RESET, 1)
        at_reset = r.snapshot()
        s.good(at_reset["link"] == "hibern8" and at_reset["phy_ready"] == 0 and
               at_reset["phy_reset"] == 1 and
               at_reset["configuration"] == before["configuration"] and
               all(at_reset["periods"][key] == 0 for key in
                   ("tx-lane0", "rx-lane0", "rx-lane1")),
               name + "_PCS_reset_withdraws_PHY_ready_and_symbols_but_keeps_H8",
               {"before": before, "PCS_reset_asserted": at_reset})
        if scenario == "reset-migration":
            # This is a real powered state with PCS reset asserted, not an
            # injected retention identity or a fabricated migration payload.
            path, disk, record = save(s, r, "upstream-PCS-reset", retained=False)
            s.good(record["gdsc_retain_ff"] is True and
                   record["retained_power_off"] is False and
                   record["sections"]["subsection"]["payload_bytes"] == 1 and
                   record["sections"]["subsection"]["gdsc_retain_ff"] is True,
                   "upstream_PCS_reset_stream_preserves_powered_GDSCR_retention_request")
            r = restore(s, path, disk, record, "upstream-reset-migration-target")
            s.good(r.r(PHY + PHY_RESET) == 1 and r.r(PHY + PHY_READY) == 0 and
                   r.link() == "hibern8" and r.config() == before["configuration"],
                   "upstream_PCS_reset_actual_migration_retains_H8_without_PHY_ready")

        # qmp_ufs_power_off: PCS RESET first, START second, POWER third.
        # sm8250 has no no_pcs_sw_reset flag: its optional external ufs_reset
        # handle is NULL, so com_exit does not assert CFG1 or a GCC BCR.
        r.w(PHY + PHY_START, 0)
        r.w(PHY + PHY_POWER, 0)
        for off in SYMBOL_BRANCHES + HOST_BRANCHES:
            r.w(GCC + off, 0)
        r.step(20000)
        s.good(r.link() == "hibern8" and all(x == 0 for x in r.periods().values()),
               name + "_ordered_power_off_and_real_clock_gates_preserve_H8")
        if scenario == "retained-collapse":
            collapse(r)
            s.good(r.link() == "hibern8", "upstream_PCS_reset_H8_can_enter_FF_retention")
            r.w(GDSC, RETAIN_FF)
            r.step(3000)
            assert r.r(GDSC) & POWERED

        # qmp_ufs_com_init powers the PHY before init_registers. There is
        # deliberately no HCE, request-list or protocol reinitialization.
        for off in HOST_BRANCHES:
            r.w(GCC + off, 1)
        r.w(PHY + PHY_POWER, 1)
        assert r.r(PHY + PHY_RESET) == 1 and r.r(PHY + PHY_START) == 0
        programming = upstream_program_phy(r)
        s.good(r.r(PHY + PHY_READY) == 0 and r.link() == "hibern8" and
               r.config() == before["configuration"],
               name + "_source_tables_rewritten_while_PCS_reset_prevents_ready",
               programming)
        r.w(PHY + PHY_RESET, 0)
        assert r.r(PHY + PHY_READY) == 0
        r.w(PHY + PHY_START, 1)
        ready_start = r.clock_ns
        r.step(9999)
        s.good(r.r(PHY + PHY_READY) == 0 and r.link() == "hibern8",
               name + "_restart_does_not_fabricate_early_PHY_ready")
        r.step(1)
        s.good(r.clock_ns - ready_start == 10000 and
               r.r(PHY + PHY_READY) == 1 and r.link() == "hibern8",
               name + "_restart_obeys_real_10us_PHY_readiness")
        for off in SYMBOL_BRANCHES:
            r.w(GCC + off, 1)
        s.good(all(r.periods()[key] > 0 for key in
                   ("tx-lane0", "rx-lane0", "rx-lane1")) and
               r.uic(0x18)[0] == 0 and r.link() == "active",
               name + "_normal_H8_exit_succeeds_after_clock_and_PHY_requalification")
        s.good(r.config() == before["configuration"] and
               r.uic(1, 0x9007) == (0, 12) and r.nop()["ocs"] == 0,
               name + "_retained_HCE_lists_DME_and_real_NOP_DMA_remain_usable")
        s.report["upstream_cycles"].append({
            "name": name, "source": UPSTREAM_QMP, "programming": programming,
            "PCS_reset_asserted": at_reset, "after_exit": r.snapshot(),
            "HCE_or_request_lists_rewritten_on_resume": False,
            "analog_calibration_claimed": False,
        })
        s.finish(r)


def diagnostic_windows(s):
    r = s.new("PHY-diagnostic-windows")
    initialize(r)
    before = r.snapshot()
    expected = {off: r.r(PHY + off) for off in KNOWN}
    words, modeled, inactive = 0, 0, []
    for name, first, end in DUMP_WINDOWS:
        for off in range(first, end, 4):
            value = r.r(PHY + off)
            words += 1
            if off in expected:
                assert value == expected[off], (name, hex(off), value, expected[off])
                modeled += 1
            else:
                assert value == 0, (name, hex(off), value)
                inactive.append(off)
    log = (Path(r.runtime.name) / "qemu.stderr").read_text(errors="replace")
    s.good(words == 678 and modeled > 0 and inactive and
           "inactive PHY diagnostic read" in log,
           "all_six_vendor_dump_windows_read_678_words_without_invented_state",
           {"word_count": words, "modeled_words": modeled, "inactive_words": len(inactive),
            "windows": [{"name": n, "first": a, "end_exclusive": b} for n, a, b in DUMP_WINDOWS]})
    # Use leaves with an explicitly inactive read, so a generic data latch
    # accepting every unknown write cannot satisfy this check.
    for off in (inactive[0], inactive[-1]):
        r.w(PHY + off, 0x5a)
        assert r.r(PHY + off) == 0
    s.good(r.config() == before["configuration"] and r.link() == before["link"] and
           r.r(PHY + SAMPLE) == before["phy_sample"],
           "diagnostic_only_words_do_not_become_writable_registers")
    outside = [off for off in (0x1c0, 0x3fc, 0x56c, 0x5fc, 0x96c, 0x9fc, 0xe00)
               if off not in KNOWN and not any(first <= off < end for _, first, end in DUMP_WINDOWS)]
    assert outside
    for off in outside:
        r.r(PHY + off)
        r.w(PHY + off, 0x5a)
    log = (Path(r.runtime.name) / "qemu.stderr").read_text(errors="replace")
    s.good(all(("unknown PHY read 0x%x" % off) in log for off in outside),
           "addresses_outside_dump_windows_remain_unknown", {"offsets": outside})
    s.good(r.config() == before["configuration"] and r.nop()["ocs"] == 0,
           "diagnostic_and_rejected_accesses_do_not_change_live_controller")
    s.report["memtx_status_observed"] = False
    s.finish(r)


def inspect_stream(path, *, retain_requested, field_bytes=None):
    data = path.read_bytes()
    body = section_body(data, TYPE)
    name = SUBSECTION.encode()
    header = bytes([5, len(name)]) + name + struct.pack(">I", 1)
    hits, cursor = [], 0
    while (cursor := data.find(header, cursor)) >= 0:
        hits.append(cursor)
        cursor += 1
    if retain_requested:
        assert len(hits) == 1
        start = hits[0]
        payload = start + len(header)
        assert data[payload:payload + 1] == b"\x01"
        footer = payload + 1
        field_bytes = start - body
        subsection = {"header_offset": start, "payload_offset": payload,
                      "payload_bytes": 1, "gdsc_retain_ff": True}
    else:
        assert hits == []
        subsection = None
        if field_bytes is None:
            return {"body_offset": body, "subsection": None, "sha256": sha(path)}
        footer = body + field_bytes
    assert data[footer:footer + 1] == b"\x7e", (footer, data[footer:footer + 8].hex())
    result = {"body_offset": body, "legacy_fields_bytes": field_bytes,
              "subsection": subsection, "footer_offset": footer,
              "sha256": sha(path), "bytes": len(data)}
    write_json(path.with_name(path.name + ".sections.json"), result)
    return result


def save(s, r, label, *, retained, expected=None, field_bytes=None):
    r.monitor("stop")
    assert not r.monitor("query-status")["running"]
    before = {"link": r.link(), "periods": r.periods(), "clock_ns": r.clock_ns}
    retain_requested = bool(r.r(GDSC) & RETAIN_FF)
    if retained:
        assert retain_requested and not r.r(GDSC) & POWERED and r.link() == "hibern8"
    path = s.args.out / (label + ".migration")
    r.monitor("migrate", file_channels(path))
    state = wait_migration(r)
    assert state["status"] == "completed"
    wire = inspect_stream(path, retain_requested=retain_requested, field_bytes=field_bytes)
    record = {"name": label, "stream_sha256": sha(path), "source_status": "completed",
              "clock_ns": r.clock_ns, "before": before, "sections": wire,
              "retained_power_off": retained, "gdsc_retain_ff": retain_requested,
              "expected_after_powerup": expected, "disk_sha256": sha(r.disk)}
    disk = r.disk
    s.report["source_streams"].append(record)
    s.finish(r)
    return path, disk, record


def restore(s, path, disk, record, name):
    r = s.new(name, incoming=True, disk=disk)
    r.set_clock(record["clock_ns"])
    r.monitor("migrate-incoming", file_channels(path))
    state = wait_migration(r)
    assert state["status"] == "completed"
    assert not r.monitor("query-status")["running"]
    actual = {"link": r.link(), "periods": r.periods(), "clock_ns": r.clock_ns}
    assert actual == record["before"], (actual, record["before"])
    s.report["migrations"].append({
        "name": name, "stream_sha256": sha(path), "target_status": "completed",
        "source_clock_ns": record["clock_ns"], "target_clock_ns": r.clock_ns,
        "observed_before_MMIO_or_cont": actual, "stream_modified": False,
    })
    r.monitor("cont")
    return r


def migration_checks(s):
    r = s.new("retained-migration-source")
    initialize(r)
    enter(r, pending_irq=True)
    before = r.snapshot()
    gate(r)
    collapse(r)
    assert r.link() == "hibern8"
    path, disk, record = save(s, r, "retained-off", retained=True, expected=before)
    s.good(record["sections"]["subsection"]["payload_bytes"] == 1,
           "retained_off_actual_stream_emits_canonical_1_byte_GDSC_subsection")
    target = restore(s, path, disk, record, "retained-migration-target")
    target.wire(False)
    s.good(target.link() == "hibern8" and all(x == 0 for x in target.periods().values()),
           "retained_off_stream_restores_powerless_H8_before_any_HCI_access")
    restore_power_clocks(target)
    target.step(10000)
    target.wire(True)
    s.good(target.config() == before["configuration"] and
           target.r(HCI + 0x20) == before["is"] and
           target.r(PHY + SAMPLE) == before["phy_sample"],
           "retained_off_migration_recovers_configuration_PHY_and_pending_IRQ")
    s.good(target.uic(0x18)[0] == 0 and target.uic(1, 0x9007) == (0, 12) and
           target.nop()["ocs"] == 0, "retained_off_migration_continues_real_UIC_and_DMA")
    s.finish(target)
    s.good(sha(disk) == record["disk_sha256"], "retained_migration_leaves_synthetic_media_unchanged")

    r = s.new("deferred-migration-source")
    initialize(r)
    enter(r)
    before = r.config()
    gate(r)
    collapse(r)
    restore_power_clocks(r)
    r.begin_uic(0x18)
    r.step(1000)
    assert r.r(PHY + PHY_READY) == 0 and r.r(HCI + 0x20) & UCCS == 0
    pending, pending_disk, pending_record = save(s, r, "deferred-exit", retained=False)
    s.good(pending_record["sections"]["subsection"]["gdsc_retain_ff"] is True,
           "powered_pending_exit_keeps_GDSCR_selection_in_canonical_stream")
    target = restore(s, pending, pending_disk, pending_record, "deferred-migration-target")
    target.step(8999)
    s.good(target.r(PHY + PHY_READY) == 0 and target.r(HCI + 0x20) & UCCS == 0,
           "deferred_exit_migration_preserves_remaining_PHY_delay")
    target.step(1)
    s.good(target.r(PHY + PHY_READY) == 1 and target.r(HCI + 0x20) & UCCS == 0,
           "deferred_exit_migration_restores_real_PHY_timer_before_UIC")
    target.step(999)
    s.good(target.r(HCI + 0x20) & UCCS == 0,
           "deferred_exit_migration_does_not_complete_UIC_early")
    target.step(1)
    s.good(target.r(HCI + 0x98) & 0xff == 0 and target.link() == "active" and
           target.config() == before and target.nop()["ocs"] == 0,
           "deferred_exit_migration_completes_original_11us_deadline_and_DMA")
    s.finish(target)

    cold = s.new("cold-migration-source")
    # Keep the real source's GDSCR retention request clear. Injecting a request
    # into UFS alone must disagree with the independently restored GCC GPIO.
    cold.w(GDSC, 0)
    cold.step(30000)
    cold_path, cold_disk, cold_record = save(
        s, cold, "cold-source", retained=False,
        field_bytes=record["sections"]["legacy_fields_bytes"])
    original = path.read_bytes()
    sub = record["sections"]["subsection"]
    start, payload = sub["header_offset"], sub["payload_offset"]
    end = payload + 1
    assert end == record["sections"]["footer_offset"]
    original_sha = sha(path)
    mutations = []
    mutations.append(("missing-subsection", original[:start] + original[end:],
                      "inconsistent GDSC retention state", path, disk))
    mutations.append(("duplicate-subsection",
                      original[:end] + original[start:end] + original[end:],
                      "invalid GDSC retention subsection", path, disk))
    changed = bytearray(original)
    changed[payload] = 0
    mutations.append(("false-request", changed, "invalid GDSC retention subsection", path, disk))
    changed = bytearray(original)
    changed[payload] = 2
    mutations.append(("nonboolean-request", changed, "invalid GDSC retention subsection", path, disk))
    raw_cold = cold_path.read_bytes()
    cold_footer = cold_record["sections"]["footer_offset"]
    mutations.append(("injected-into-cold-enabled-power",
                      raw_cold[:cold_footer] + original[start:end] + raw_cold[cold_footer:],
                      "inconsistent GDSC retention state", cold_path, cold_disk))
    for label, data, expected, source_path, image in mutations:
        dest = s.args.out / (label + ".migration")
        dest.write_bytes(data)
        rejected_load(s, label, dest, image, expected, source_path)
    s.good(sha(path) == original_sha, "original_retained_stream_remains_unchanged_after_mutations")


def rejected_load(s, label, path, disk, expected, original):
    r = s.new("reject-" + label, disk=disk, incoming=True)
    error = None
    try:
        r.monitor("migrate-incoming", file_channels(path))
    except (ValueError, OSError, RuntimeError, AssertionError) as exc:
        error = str(exc)
    code = r.p.wait(timeout=20)
    for _ in range(256):
        line = r.m.readline()
        if not line:
            break
        response = json.loads(line)
        if "event" in response:
            r.events.append(response)
    else:
        raise AssertionError("incoming QMP stream did not reach EOF")
    stderr = (Path(r.runtime.name) / "qemu.stderr").read_text(errors="replace")
    assert code == 1 and TYPE in stderr and "error while loading state" in stderr, stderr
    if expected is None:
        assert "!=" in stderr, stderr  # Actual uint32 equality-loader diagnostic.
    else:
        assert expected in stderr, (expected, stderr)
    assert not any(event.get("event") == "RESUME" for event in r.events)
    s.good(True, "migration_rejects_" + label,
           {"exit_code": code, "expected_diagnostic": expected or "uint32 equality mismatch",
            "stream_sha256": sha(path), "original_sha256": sha(original)})
    s.report["rejected_migrations"].append({
        "name": label, "stream_sha256": sha(path), "original_sha256": sha(original),
        "expected_diagnostic": expected or "uint32 equality mismatch",
        "destination_exit": code, "resumed": False, "qmp_error": error,
    })
    s.finish(r, expected=1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--negative-control", action="store_true",
                        help="Expect the old binary's idle GDSC state loss, using the same real sequence")
    selection.add_argument("--upstream-only", action="store_true",
                           help="Run only the source-backed PCS power-off/on and migration sequence")
    args = parser.parse_args()
    args.qemu, args.out = args.qemu.resolve(), args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    report = {
        "schema_version": 1, "suite": "UFS idle retention and reset boundaries",
        "scope": __doc__, "qemu_sha256": sha(args.qemu), "test_sha256": sha(__file__),
        "helper_sha256": {name: sha(Path(__file__).with_name(name)) for name in
                          ("test_ufs_sm8250.py", "test_ufs_migration.py",
                           "test_geni_migration.py", "test_gpucc_sm8250.py")},
        "phy_contract_sha256": sha(CONTRACT), "vendor_commit": PIN,
        "negative_control": args.negative_control,
        "upstream_only": args.upstream_only, "upstream_source": UPSTREAM_QMP,
        "private_media_used": False, "forced_ready_used": False,
        "checks": [], "cycles": [], "upstream_cycles": [], "source_streams": [], "migrations": [],
        "rejected_migrations": [], "processes": [], "passed": False,
    }
    started = time.monotonic()
    s = Suite(args, report)
    try:
        if args.upstream_only:
            upstream_power_cycles(s)
        else:
            clock_only_and_retained_cycle(s, expect_loss=args.negative_control)
        if not args.negative_control and not args.upstream_only:
            early_exit_and_missing_clock(s)
            cold_loss_and_reset_boundaries(s)
            upstream_power_cycles(s)
            diagnostic_windows(s)
            migration_checks(s)
        report["qemu_unchanged"] = sha(args.qemu) == report["qemu_sha256"]
        report["test_unchanged"] = sha(__file__) == report["test_sha256"]
        assert report["qemu_unchanged"] and report["test_unchanged"]
        report["passed"] = True
    except BaseException:
        report["error"] = traceback.format_exc()
    finally:
        s.cleanup()
        report["check_count"] = len(report["checks"])
        report["elapsed_seconds"] = time.monotonic() - started
        write_json(args.out / "result.json", report)
        print(json.dumps({key: report.get(key) for key in
                          ("passed", "check_count", "elapsed_seconds", "qemu_sha256",
                           "test_sha256", "error")}, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
