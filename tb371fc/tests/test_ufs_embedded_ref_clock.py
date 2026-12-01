#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Explicit embedded-UFS profile identity, real PCS/HS clocks and migrations.

Both profiles require actual XO/AUX for PCS readiness; high-speed links also
need real qref or CFG1[26] device-reference output. The legacy profile selector
changes immutable migration identity, never clock availability or readiness.
All media are synthetic; readiness is earned by register writes and timers.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import struct
import tempfile
import time
import traceback

from test_geni_migration import wait_migration
from test_gpucc_sm8250 import file_channels
from test_ufs_idle_retention import (
    IdleRig, Suite as IdleSuite, BCR, GDSC, RETAIN_FF, COLLAPSE, POWERED,
    PHY_POWER, PHY_RESET, PHY_START, PHY_READY, UCCS, UHXS, UCRDY,
    HOST_BRANCHES, SYMBOL_BRANCHES, SAMPLE, enter, collapse,
    restore_power_clocks, write_json,
)
from test_ufs_migration import section_body
from test_ufs_sm8250 import Rig, ROOT, GCC, HCI, PHY, UTRL, CMD, sha

if not __debug__:
    raise SystemExit("Acceptance requires Python assertions; do not use -O.")

TYPE = "qcom-sm8250-ufs"
DEVICE = "/machine/ufs"
QREF, AUX = GCC + 0x8c000, GCC + 0x7709c
MISSING = 0x94  # QSERDES_COM_SYSCLK_EN_SEL, required in both vendor base tables.
RSC_DRV2, TCS = 0x18220000, 0xd00
TABLE_FILE = ROOT / "tb371fc/docs/ufs-vendor-phy-calibration.json"
CALIBRATION = json.loads(TABLE_FILE.read_text())
TABLE_NAMES = ("phy_cal_table_rate_A", "phy_cal_table_2nd_lane", "phy_cal_table_rate_B")
PROGRAMMING = [row for name in TABLE_NAMES for row in CALIBRATION["tables"][name]]
PIN = "9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1"
PHY_BLOB = "4d4fd5ce5c0c6936aebbe2b0239fa5efd9cf5a17"
REMOVE_COMMIT = "6060f288b05327288647ee5436a202bbc98dba63"
UPSTREAM_COMMIT = "55ee02b10bdd9577b6eabe98ebb383ec4e0674a7"
DME_FAILURE = 0x0a  # UIC command-result encoding, not the ARG2 register name.
PERIOD_NAMES = ("ref-clk", "core-clk", "iface-clk", "unipro-clk", "aggre-clk",
                "phy-aux-clk", "qref-clk", "tx-lane0", "rx-lane0", "rx-lane1")


class EmbeddedRig(IdleRig):
    """Retain the shared QTest/QMP logs, with an explicit topology identity."""

    def __init__(self, qemu, directory, *, disk, profile, incoming=False):
        self.artifacts = directory
        self.clock_ns = 0
        self.qtlog = (directory / "qtest.jsonl").open("w")
        self.qmplog = (directory / "qmp.jsonl").open("w")
        self.runtime = tempfile.TemporaryDirectory(prefix="ufsemb-")
        self.closed = False
        self.profile = profile
        options = "ufs-qref-handoff=off,rpmh-profile=reference,rpmh-boot-configured=on"
        if profile is not None:
            options += ",ufs-embedded-ref-clock=" + ("on" if profile else "off")
        Rig.__init__(self, qemu, Path(self.runtime.name), disk=disk,
                     incoming=incoming, autostart=False,
                     extra_args=("-machine", options))
        if not incoming:
            self.monitor("cont")

    def periods(self):
        return {name: self.monitor("qom-get", {
            "path": DEVICE + "/" + name, "property": "qtest-clock-period"})
            for name in PERIOD_NAMES}

    def resource(self, field):
        return self.monitor("qom-get", {
            "path": "/machine/rpmh", "property": "res.xo.lvl." + field})

    def xo_vote(self, value):
        """A real DRV2 TCS write, not a forced clock/QOM state update."""
        base = RSC_DRV2 + TCS
        self.w(base + 0x14, 0)
        self.w(base + 0x1c, 0)
        self.w(base + 8, 1)
        self.w(base + 0x30, 0x10108)
        self.w(base + 0x34, self.resource("address"))
        self.w(base + 0x38, value)
        self.w(base + 0x10, 0)
        self.w(base + 0x1c, 1)
        self.w(base + 0x14, 0x10000)
        self.w(base + 0x14, 0x1010000)
        self.step(1000)
        assert self.r(base + 0x3c) & 0x10000
        assert self.r(base + 4) & 1
        assert self.resource("value") == value
        self.w(base + 0x14, 0)
        self.w(base + 0x1c, 0)
        self.w(base + 8, 1)


class Suite(IdleSuite):
    def new(self, name, *, profile=None, incoming=False, disk=None, qemu=None):
        directory = self.args.out / name
        directory.mkdir()
        if disk is None:
            disk = directory / "disk.raw"
            with disk.open("xb") as stream:
                stream.truncate(64 * 1024 * 1024)
        rig = EmbeddedRig(qemu or self.args.qemu, directory, disk=disk,
                          profile=profile, incoming=incoming)
        self.rigs.append(rig)
        return rig


def prepare(r, *, qref=False, omit=None):
    r.w(GDSC, RETAIN_FF)
    r.step(30000)
    assert r.r(GDSC) & POWERED
    for offset in HOST_BRANCHES:
        r.w(GCC + offset, int(qref) if offset == 0x8c000 else 1)
    r.step(20000)
    assert r.periods()["ref-clk"] > 0 and r.periods()["phy-aux-clk"] > 0
    r.w(HCI + 0x34, 1)
    r.w(HCI + 0x24, 0x71fff)
    r.w(PHY + PHY_RESET, 1)
    for row in PROGRAMMING:
        if row["offset"] != omit:
            r.w(PHY + row["offset"], row["value"])
    r.w(PHY + PHY_POWER, 1)
    r.w(PHY + PHY_RESET, 0)
    r.w(PHY + PHY_START, 1)
    for offset in SYMBOL_BRANCHES:
        r.w(GCC + offset, 1)


def finite_ready(s, r, name):
    start = r.clock_ns
    assert r.r(PHY + PHY_READY) == 0
    r.step(9999)
    s.good(r.r(PHY + PHY_READY) == 0 and
           all(r.periods()[n] == 0 for n in ("tx-lane0", "rx-lane0", "rx-lane1")),
           name + "_does_not_complete_before_10us")
    r.step(1)
    s.good(r.clock_ns - start == 10000 and r.r(PHY + PHY_READY) == 1 and
           all(r.periods()[n] > 0 for n in ("tx-lane0", "rx-lane0", "rx-lane1")),
           name + "_completes_real_PHY_timer_at_10us")


def activate(r):
    assert r.uic(0x16)[0] == 0
    r.w(HCI + 0x50, UTRL)
    r.w(HCI + 0x54, 0)
    r.w(HCI + 0x60, 1)
    r.w(HCI + 0x70, 0x80018000)
    r.w(HCI + 0x74, 0)
    r.w(HCI + 0x80, 1)
    r.w(HCI + 0xdc, 0x100)
    r.w(HCI + 0xe0, 0x81)
    assert r.uic(2, 0x9007, 12)[0] == 0
    assert r.nop()["ocs"] == 0
    assert r.link() == "active" and r.r(HCI + 0x30) & 0xf == 0xf


def gate(r):
    # The RPMh XO input is separately voted and deliberately remains running.
    for off in (0x734, 0xb34):
        r.w(PHY + off, r.r(PHY + off) | 0x20)
    r.w(PHY + PHY_POWER, 0)
    for off in SYMBOL_BRANCHES + HOST_BRANCHES:
        r.w(GCC + off, 0)
    r.step(20000)
    assert all(value == 0 for name, value in r.periods().items() if name != "ref-clk")


def stream_prefix(path):
    raw = path.read_bytes()
    body = section_body(raw, TYPE)
    assert len(raw) >= body + 44
    return {"body_offset": body, "version": 1,
            "identity_u32": list(struct.unpack_from(">III", raw, body)),
            "configuration_digest": raw[body + 12:body + 44].hex()}


def save(s, r, name, kind):
    r.monitor("stop")
    assert not r.monitor("query-status")["running"]
    observed = {"link": r.link(), "periods": r.periods(), "clock_ns": r.clock_ns}
    stream = s.args.out / (name + ".migration")
    r.monitor("migrate", file_channels(stream))
    assert wait_migration(r)["status"] == "completed"
    record = {"name": name, "kind": kind, "profile": bool(r.profile),
              "clock_semantics": ("historical-three-input" if s.args.negative_control
                                  else "pcs-and-hs-separate"),
              "stream": str(stream), "disk": str(r.disk),
              "qemu_sha256": sha(Path(r.cmd[0])), "stream_sha256": sha(stream),
              "disk_sha256": sha(r.disk), "before": observed,
              "prefix": stream_prefix(stream)}
    s.report["source_streams"].append(record)
    s.finish(r)
    write_json(s.args.out / (name + ".source.json"), record)
    return record


def restore(s, record, name, *, profile, qemu=None):
    stream, disk = Path(record["stream"]), Path(record["disk"])
    assert sha(stream) == record["stream_sha256"]
    assert sha(disk) == record["disk_sha256"]
    r = s.new(name, profile=profile, incoming=True, disk=disk, qemu=qemu)
    r.set_clock(record["before"]["clock_ns"])
    r.monitor("migrate-incoming", file_channels(stream))
    assert wait_migration(r)["status"] == "completed"
    assert not r.monitor("query-status")["running"]
    observed = {"link": r.link(), "periods": r.periods(), "clock_ns": r.clock_ns}
    s.good(observed == record["before"], name + "_restores_before_MMIO_or_resume",
           {"expected": record["before"], "actual": observed})
    s.report["migrations"].append({
        "name": name, "source_sha256": record["qemu_sha256"],
        "destination_sha256": sha(Path(r.cmd[0])), "profile": profile,
        "stream_sha256": sha(stream), "stream_modified": False,
        "actual_before_MMIO_or_resume": observed})
    r.monitor("cont")
    return r


def continue_pending(s, r, name):
    r.step(8999)
    s.good(r.r(PHY + PHY_READY) == 0 and r.r(HCI + 0x20) & UCCS == 0,
           name + "_preserves_remaining_8999ns_of_PHY_delay")
    r.step(1)
    s.good(r.r(PHY + PHY_READY) == 1 and r.r(HCI + 0x20) & UCCS == 0,
           name + "_PHY_completes_before_UIC")
    r.step(999)
    s.good(r.r(HCI + 0x20) & UCCS == 0, name + "_UIC_does_not_complete_early")
    r.step(1)
    s.good(r.r(HCI + 0x98) & 0xff == 0 and
           r.r(HCI + 0x20) & (UCCS | UHXS) == UCCS | UHXS and
           r.link() == "active" and r.uic(1, 0x9007) == (0, 12) and
           r.nop()["ocs"] == 0, name + "_original_11us_exit_and_DMA_complete")


def reject(s, record, name, *, profile, qemu=None):
    stream, disk = Path(record["stream"]), Path(record["disk"])
    before = sha(disk)
    r = s.new(name, profile=profile, incoming=True, disk=disk, qemu=qemu)
    error = None
    try:
        r.monitor("migrate-incoming", file_channels(stream))
    except (ValueError, OSError, RuntimeError, AssertionError) as exc:
        error = str(exc)
    code = r.p.wait(timeout=20)
    for _ in range(256):
        line = r.m.readline()
        if not line:
            break
        item = json.loads(line)
        if "event" in item:
            r.events.append(item)
    else:
        raise AssertionError("incoming QMP stream did not reach EOF")
    log = (Path(r.runtime.name) / "qemu.stderr").read_text(errors="replace")
    s.good(code == 1 and "SM8250 UFS migration: configuration mismatch" in log and
           "error while loading state" in log and
           not any(e.get("event") == "RESUME" for e in r.events) and
           sha(disk) == before and sha(stream) == record["stream_sha256"],
           name + "_rejects_exact_configuration_before_resume",
           {"returncode": code, "qmp_error": error, "events": r.events})
    s.report["rejected_migrations"].append({
        "name": name, "destination_profile": profile,
        "destination_sha256": sha(Path(r.cmd[0])), "exit_code": code,
        "diagnostic": "SM8250 UFS migration: configuration mismatch",
        "stream_sha256": sha(stream), "media_unchanged": True, "resumed": False})
    s.finish(r, expected=1)


def historical_three_clock_control(s):
    # Explicit --negative-control only: reproduce the historical full13 contract.
    # These assertions are never used as the current default acceptance model.
    r = s.new("default-three-clock-control")
    prepare(r)
    r.step(50000)
    periods = r.periods()
    s.good(r.r(QREF) & 1 == 0 and periods["qref-clk"] == 0 and
           periods["ref-clk"] > 0 and periods["phy-aux-clk"] > 0 and
           r.r(PHY + PHY_READY) == 0 and r.link() == "down",
           "default_three_clock_profile_requires_real_QREF", r.snapshot())
    s.good(r.uic(0x16)[0] == DME_FAILURE and r.link() == "down",
           "default_profile_does_not_fabricate_link_startup_without_QREF")
    r.w(QREF, 1)
    finite_ready(s, r, "default_QREF_enable")
    activate(r)
    enter(r)
    before = r.config()
    r.w(QREF, 0)  # The effective write performed by unused-clock cleanup.
    r.begin_uic(0x18)
    r.step(1000)
    s.good(r.r(QREF) & 1 == 0 and r.periods()["qref-clk"] == 0 and
           r.r(PHY + PHY_READY) == 0 and r.r(HCI + 0x98) & 0xff == DME_FAILURE and
           r.r(HCI + 0x20) & UCCS and not r.r(HCI + 0x20) & UHXS and
           r.link() == "hibern8" and r.config() == before,
           "default_late_QREF_gate_close_reproduces_failed_H8_exit", r.snapshot())
    r.w(QREF, 1)
    finite_ready(s, r, "default_QREF_recovery")
    s.good(r.uic(0x18)[0] == 0 and r.nop()["ocs"] == 0,
           "default_real_QREF_reenable_recovers_same_controller")
    enter(r)
    r.w(PHY + PHY_POWER, 0)
    r.w(PHY + PHY_POWER, 1)
    r.begin_uic(0x18)
    r.step(1000)
    record = save(s, r, "strict-pending", "pending-exit-at-1000ns")
    target = restore(s, record, "strict-same-profile-target", profile=None)
    continue_pending(s, target, "strict_migration")
    s.finish(target)
    write_json(s.args.out / "legacy-source.json", record)
    return record


def strict_control(s):
    r = s.new("default-PCS-HS-control")
    prepare(r)
    finite_ready(s, r, "default_XO_AUX_start")
    periods = r.periods()
    s.good(r.r(QREF) & 1 == 0 and periods["qref-clk"] == 0 and
           periods["ref-clk"] > 0 and periods["phy-aux-clk"] > 0 and
           r.r(PHY + PHY_READY) == 1 and r.link() == "down",
           "default_PCS_uses_real_XO_AUX_without_external_QREF", r.snapshot())
    activate(r)
    s.good(r.link() == "active" and r.nop()["ocs"] == 0,
           "default_PWM_link_and_DMA_work_with_real_QREF_gate_off")
    r.w(QREF, 1)
    s.good(r.periods()["qref-clk"] > 0 and r.r(PHY + PHY_READY) == 1,
           "default_QREF_enable_does_not_restart_independent_PCS_timer")
    enter(r)
    before = r.config()
    r.w(QREF, 0)
    r.begin_uic(0x18)
    r.step(1000)
    s.good(r.periods()["qref-clk"] == 0 and r.r(PHY + PHY_READY) == 1 and
           r.r(HCI + 0x98) & 0xff == 0 and
           r.r(HCI + 0x20) & (UCCS | UHXS) == UCCS | UHXS and
           r.link() == "active" and r.config() == before and r.nop()["ocs"] == 0,
           "default_PWM_H8_exit_does_not_require_external_HS_reference", r.snapshot())
    enter(r)
    r.w(PHY + PHY_POWER, 0)
    r.w(PHY + PHY_POWER, 1)
    r.begin_uic(0x18)
    r.step(1000)
    record = save(s, r, "strict-pending", "pending-exit-at-1000ns")
    target = restore(s, record, "strict-same-profile-target", profile=None)
    continue_pending(s, target, "strict_migration")
    s.finish(target)
    write_json(s.args.out / "legacy-source.json", record)
    return record


def external_hs_reference(s, *, profile):
    name = "embedded" if profile else "default"
    r = s.new(name + "-HS-reference", profile=profile)
    prepare(r)
    r.step(10000)
    activate(r)
    s.good(r.uic(2, 0x1571, 0x11)[0] == DME_FAILURE and
           r.r(PHY + PHY_READY) == 1 and r.link() == "active",
           name + "_HS_entry_requires_real_device_reference_while_PWM_PCS_remain_ready")
    r.w(QREF, 1)
    s.good(r.periods()["qref-clk"] > 0 and
           r.uic(2, 0x1571, 0x11)[0] == 0 and r.nop()["ocs"] == 0,
           name + "_real_QREF_gate_admits_HS_and_DMA")
    enter(r)
    before = r.config()
    r.w(QREF, 0)
    r.begin_uic(0x18)
    r.step(1000)
    s.good(r.periods()["qref-clk"] == 0 and r.r(PHY + PHY_READY) == 1 and
           r.r(HCI + 0x98) & 0xff == DME_FAILURE and
           r.r(HCI + 0x20) & UCCS and not r.r(HCI + 0x20) & UHXS and
           r.link() == "hibern8" and r.config() == before,
           name + "_missing_external_HS_reference_blocks_H8_exit_without_dropping_PCS")
    r.w(HCI + 0xdc, before["0xdc"] | (1 << 26))
    s.good(r.periods()["qref-clk"] == 0 and r.uic(0x18)[0] == 0 and
           r.nop()["ocs"] == 0,
           name + "_real_CFG1_device_reference_recovers_HS_with_QREF_still_off")
    r.w(HCI + 0xdc, before["0xdc"])
    s.good(r.link() == "down" and r.r(PHY + PHY_READY) == 1,
           name + "_removing_last_external_reference_drops_active_HS_only")
    r.w(QREF, 1)
    s.good(r.uic(0x16)[0] == 0 and r.nop()["ocs"] == 0,
           name + "_real_QREF_restoration_allows_new_HS_link_startup")
    r.w(QREF, 0)
    s.good(r.link() == "down" and r.r(PHY + PHY_READY) == 1,
           name + "_live_QREF_loss_drops_HS_without_fabricating_PCS_clock_loss")
    s.finish(r)


def explicit_profile(s):
    r = s.new("embedded-cold-start", profile=True)
    s.good(r.monitor("qom-get", {"path": "/machine",
                                "property": "ufs-embedded-ref-clock"}) is True and
           r.monitor("qom-get", {"path": DEVICE,
                                "property": "embedded-ref-clock"}) is True,
           "explicit_machine_profile_reaches_UFS_device")
    errors = []
    for path, prop in (("/machine", "ufs-embedded-ref-clock"),
                       (DEVICE, "embedded-ref-clock")):
        try:
            r.monitor("qom-set", {"path": path, "property": prop, "value": False})
        except AssertionError as exc:
            errors.append(str(exc))
        else:
            raise AssertionError("realized topology property was mutable: " + path)
        assert r.monitor("qom-get", {"path": path, "property": prop}) is True
    s.good(len(errors) == 2, "topology_is_immutable_after_realize", errors)
    prepare(r)
    finite_ready(s, r, "embedded_two_clock_start")
    activate(r)
    s.good(r.r(QREF) & 1 == 0 and r.periods()["qref-clk"] == 0 and
           r.link() == "active" and r.nop()["ocs"] == 0,
           "embedded_topology_runs_DMA_without_inventing_a_QREF_vote", r.snapshot())
    # QREF remains an independently observable gate; the profile does not latch
    # it on or synthesize a clock when software closes it again.
    r.w(QREF, 1)
    assert r.periods()["qref-clk"] > 0
    r.w(QREF, 0)
    s.good(r.r(QREF) & 1 == 0 and r.periods()["qref-clk"] == 0 and
           r.r(PHY + PHY_READY) == 1 and r.link() == "active",
           "embedded_profile_keeps_real_QREF_gate_state_separate_from_PHY_topology")
    enter(r)
    r.w(PHY + PHY_POWER, 0)
    r.w(PHY + PHY_POWER, 1)
    r.begin_uic(0x18)
    r.step(1000)
    return save(s, r, "embedded-pending", "pending-exit-at-1000ns")


def qualified_cycles(s):
    for retained in (False, True):
        name = "embedded-retained" if retained else "embedded-clock-only"
        r = s.new(name, profile=True)
        prepare(r)
        r.step(10000)
        activate(r)
        enter(r)
        before = r.config()
        gate(r)
        if retained:
            collapse(r)
        restore_power_clocks(r, qref=False)
        r.begin_uic(0x18)
        r.step(1000)
        continue_pending(s, r, name)
        s.good(r.config() == before and r.r(QREF) & 1 == 0 and
               r.periods()["qref-clk"] == 0,
               name + "_preserves_HCE_lists_and_real_closed_QREF_gate")
        s.report["cycles"].append({"name": name, "before": before,
                                  "after": r.snapshot(),
                                  "HCE_lists_or_calibration_rewritten": False})
        s.finish(r)


def strict_prerequisites(s):
    for reason in ("XO", "AUX", "PHY-power", "PCS-reset", "CFG1-reset",
                   "START", "missing-calibration"):
        r = s.new("requires-" + reason, profile=True)
        prepare(r, omit=MISSING if reason == "missing-calibration" else None)
        if reason == "XO":
            r.xo_vote(0)
        elif reason == "AUX":
            r.w(AUX, 0)
        elif reason == "PHY-power":
            r.w(PHY + PHY_POWER, 0)
        elif reason == "PCS-reset":
            r.w(PHY + PHY_RESET, 1)
        elif reason == "CFG1-reset":
            r.w(HCI + 0xdc, 2)
        elif reason == "START":
            r.w(PHY + PHY_START, 0)
        r.step(20000)
        periods = r.periods()
        readable = periods["ref-clk"] > 0 and periods["phy-aux-clk"] > 0
        # A zero from clock-inaccessible MMIO is not evidence of PHY status.
        ready = r.r(PHY + PHY_READY) if readable else None
        s.good(r.link() == "down" and
               all(periods[n] == 0 for n in ("tx-lane0", "rx-lane0", "rx-lane1")) and
               (ready == 0 if readable else True),
               "embedded_profile_still_requires_" + reason,
               {"periods": periods, "PHY_READY_readable": readable, "PHY_READY": ready})
        if reason == "XO":
            assert periods["ref-clk"] == 0 and r.resource("value") == 0
            r.xo_vote(3)
        elif reason == "AUX":
            assert periods["phy-aux-clk"] == 0 and r.r(AUX) & 1 == 0
            r.w(AUX, 1)
        elif reason == "PHY-power":
            r.w(PHY + PHY_POWER, 1)
        elif reason == "PCS-reset":
            r.w(PHY + PHY_RESET, 0)
        elif reason == "CFG1-reset":
            r.w(HCI + 0xdc, 0)
        elif reason == "START":
            r.w(PHY + PHY_START, 1)
        else:
            rows = [row for row in PROGRAMMING if row["offset"] == MISSING]
            assert len(rows) == 1
            r.w(PHY + MISSING, rows[0]["value"])
        finite_ready(s, r, "restored_" + reason)
        activate(r)
        s.good(r.r(QREF) & 1 == 0 and r.periods()["qref-clk"] == 0 and
               r.nop()["ocs"] == 0,
               "restored_" + reason + "_recovers_without_QREF_or_forced_state")
        s.finish(r)


def destructive_boundaries(s):
    for reason in ("BCR", "nonretained-power", "CFG1-H8-reset"):
        r = s.new("destructive-" + reason, profile=True)
        prepare(r)
        r.step(10000)
        activate(r)
        before = r.config()
        if reason == "CFG1-H8-reset":
            enter(r)
            r.w(HCI + 0xdc, before["0xdc"] | 2)
            s.good(r.link() == "down" and r.r(PHY + PHY_READY) == 0,
                   "embedded_CFG1_reset_remains_destructive_to_H8")
            r.w(HCI + 0xdc, before["0xdc"] & ~2)
            r.step(10000)
            s.good(r.uic(0x18)[0] == DME_FAILURE and r.link() == "down" and
                   r.uic(0x16)[0] == 0 and r.nop()["ocs"] == 0,
                   "embedded_CFG1_requires_new_link_startup")
        else:
            if reason == "BCR":
                r.w(BCR, 1)
                r.w(BCR, 0)
            else:
                r.w(GDSC, COLLAPSE)
                r.step(3000)
                assert not r.r(GDSC) & POWERED
                r.w(GDSC, 0)
                r.step(3000)
                assert r.r(GDSC) & POWERED
            r.step(20000)
            s.good(r.link() == "down" and r.r(HCI + 0x34) == 0 and
                   r.r(HCI + 0x50) == 0 and r.r(PHY + PHY_RESET) == 1 and
                   r.r(PHY + SAMPLE) == 0,
                   "embedded_" + reason + "_clears_real_controller_and_calibration")
            r.w(PHY + PHY_POWER, 1)
            r.w(PHY + PHY_RESET, 0)
            r.w(PHY + PHY_START, 1)
            r.step(20000)
            s.good(r.r(PHY + PHY_READY) == 0 and r.link() == "down",
                   "embedded_" + reason + "_cannot_bypass_lost_calibration")
        s.finish(r)


def blocked_transfer(s):
    r = s.new("embedded-transfer-guard", profile=True)
    prepare(r)
    r.step(10000)
    activate(r)
    enter(r)
    sentinel = bytes((i * 19 + 7) & 255 for i in range(64))
    r.write(UTRL, sentinel)
    r.write(CMD, bytes([0xa7]) * 64)
    r.w(PHY + PHY_POWER, 0)
    r.w(HCI + 0x20, 0xffffffff)
    r.w(HCI + 0x58, 1)
    r.step(20000)
    s.good(r.r(HCI + 0x58) == 0 and r.read(UTRL, 64) == sentinel and
           r.read(CMD, 64) == bytes([0xa7]) * 64 and r.r(HCI + 0x20) & 1 == 0 and
           r.link() == "hibern8",
           "embedded_profile_does_not_admit_DMA_without_active_ready_link")
    r.w(PHY + PHY_POWER, 1)
    r.step(10000)
    s.good(r.uic(0x18)[0] == 0 and r.nop()["ocs"] == 0,
           "real_PHY_requalification_restores_normal_DMA_admission")
    s.finish(r)


def migrations(s, strict, embedded):
    s.good(strict["prefix"]["identity_u32"] == embedded["prefix"]["identity_u32"] and
           strict["prefix"]["configuration_digest"] != embedded["prefix"]["configuration_digest"],
           "explicit_topology_has_distinct_configuration_identity",
           {"strict": strict["prefix"], "embedded": embedded["prefix"]})
    reject(s, strict, "reject-strict-into-embedded", profile=True)
    reject(s, embedded, "reject-embedded-into-explicit-off", profile=False)
    reject(s, embedded, "reject-embedded-into-default", profile=None)
    target = restore(s, embedded, "embedded-same-profile-target", profile=True)
    continue_pending(s, target, "embedded_pending_migration")
    s.good(target.r(QREF) & 1 == 0 and target.periods()["qref-clk"] == 0,
           "embedded_migration_keeps_QREF_really_off")
    s.finish(target)

    r = s.new("embedded-retained-source", profile=True)
    prepare(r)
    r.step(10000)
    activate(r)
    enter(r)
    before = r.config()
    gate(r)
    collapse(r)
    record = save(s, r, "embedded-retained-off", "retained-power-off")
    target = restore(s, record, "embedded-retained-target", profile=True)
    s.good(target.link() == "hibern8" and target.periods()["qref-clk"] == 0 and
           target.periods()["phy-aux-clk"] == 0,
           "embedded_retained_off_migration_does_not_make_clocks_live")
    restore_power_clocks(target, qref=False)
    target.begin_uic(0x18)
    target.step(1000)
    continue_pending(s, target, "embedded_retained_migration")
    s.good(target.config() == before and target.periods()["qref-clk"] == 0,
           "embedded_retained_migration_preserves_original_HCI_and_gate_state")
    s.finish(target)

    if s.args.legacy_source:
        old = json.loads(s.args.legacy_source.read_text())
        assert old["profile"] is False and old["kind"] == "pending-exit-at-1000ns"
        assert old.get("clock_semantics") == "pcs-and-hs-separate", (
            "Legacy input must use the canonical PCS/HS and gdsc-retention contract")
        s.good(all(old["prefix"][key] == strict["prefix"][key] for key in
                   ("version", "identity_u32", "configuration_digest")),
               "default_v1_prefix_and_digest_match_actual_old_binary_stream",
               {"old_qemu_sha256": old["qemu_sha256"], "prefix": old["prefix"]})
        target = restore(s, old, "actual-old-stream-into-default", profile=None)
        continue_pending(s, target, "old_stream_migration")
        s.finish(target)
        reject(s, old, "reject-actual-old-stream-into-embedded", profile=True)
    if s.args.legacy_qemu:
        target = restore(s, strict, "new-default-into-old-binary", profile=None,
                         qemu=s.args.legacy_qemu)
        continue_pending(s, target, "reverse_old_compatibility")
        s.finish(target)
        reject(s, embedded, "reject-embedded-into-old-binary", profile=None,
               qemu=s.args.legacy_qemu)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--negative-control", action="store_true",
                        help="Reproduce historical three-input full13 behavior only; not current acceptance")
    parser.add_argument("--legacy-source", type=Path,
                        help="legacy-source.json from a compatible canonical PCS/HS binary")
    parser.add_argument("--legacy-qemu", type=Path,
                        help="Compatible canonical binary for reverse default-profile wire comparison")
    args = parser.parse_args()
    args.qemu, args.out = args.qemu.resolve(), args.out.resolve()
    for field in ("legacy_source", "legacy_qemu"):
        if getattr(args, field):
            setattr(args, field, getattr(args, field).resolve())
    args.out.mkdir(parents=True, exist_ok=False)
    report = {
        "schema_version": 1, "suite": "Explicit Kona embedded UFS reference clock",
        "scope": __doc__, "started_utc": datetime.now(timezone.utc).isoformat(),
        "qemu_sha256": sha(args.qemu), "test_sha256": sha(__file__),
        "helper_sha256": {n: sha(Path(__file__).with_name(n)) for n in (
            "test_ufs_idle_retention.py", "test_ufs_sm8250.py", "test_ufs_migration.py",
            "test_gpucc_sm8250.py", "test_geni_migration.py")},
        "table_sha256": sha(TABLE_FILE), "vendor_commit": PIN,
        "vendor_clock_removal_commit": REMOVE_COMMIT,
        "upstream_three_clock_description_commit": UPSTREAM_COMMIT,
        "current_clock_contract": "PCS: XO+AUX; HS: XO+(QREF or CFG1[26])",
        "negative_control": args.negative_control,
        "private_media_used": False, "forced_ready_used": False,
        "firmware_vote_invented": False, "physical_clock_topology_measured": False,
        "android_userspace_claimed": False,
        "checks": [], "cycles": [], "source_streams": [], "migrations": [],
        "rejected_migrations": [], "processes": [], "passed": False,
    }
    started = time.monotonic()
    s = Suite(args, report)
    try:
        assert CALIBRATION["source"]["commit"] == PIN
        assert CALIBRATION["source"]["blob_sha1"] == PHY_BLOB
        assert len(PROGRAMMING) == 122
        strict = (historical_three_clock_control(s) if args.negative_control
                  else strict_control(s))
        if not args.negative_control:
            embedded = explicit_profile(s)
            external_hs_reference(s, profile=False)
            external_hs_reference(s, profile=True)
            qualified_cycles(s)
            strict_prerequisites(s)
            destructive_boundaries(s)
            blocked_transfer(s)
            migrations(s, strict, embedded)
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
        print(json.dumps({k: report.get(k) for k in (
            "passed", "check_count", "elapsed_seconds", "qemu_sha256",
            "test_sha256", "error")}, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
