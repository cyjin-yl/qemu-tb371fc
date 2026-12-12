#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the opt-in mainline Lucid register contract on the actual QEMU ELF.

Reuse the vendor suite's socket, Clock and complete VMState inspection helpers.
This is a QTest component test, plus stopped TCG admission, not a guest probe.
The primary-source hashes describe the authored oracle; this test does not
download Linux, execute firmware, or measure physical PLL behavior.
"""
import argparse
import copy
import json
from pathlib import Path
import re
import subprocess
import tempfile
import time
import traceback

from test_videocc_sm8250 import (
    VideoCCRig, CC, DEVICE, TYPE, DEFAULT_MACHINE, RPMH, RPMH_BASE,
    PLLS, REGISTERS, WINDOWS, GLOBAL_FIELDS, INPUTS, OUTPUTS,
    OUTCTRL, RESET_N, UPDATE, UPDATE_BYPASS, PCAL, ACK, LOCK,
    LOCK_NS, LATCH_NS, XO, PERIOD_UNIT, VMSTATE_BYTES,
    configure_all, enable_all, output_on, pll_rate, save_source,
    receive_source, load_failure, digest, write_json, core_diagnostics,
    connect_unix,
)

if not __debug__:
    raise SystemExit("Acceptance requires assertions; do not use Python -O.")

STATUS = (0x45c, 0x800)
OLD_SUITE_SHA256 = "bd62eeb39964815a8b1bc921857992ea0a537eefb57ae536bb6d598dbcbff620"
PRIMARY_COMMIT = "85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e"
PRIMARY_SOURCES = {
    "drivers/clk/qcom/videocc-sm8250.c":
        "be219bb1952dab33ab6d0a419a15c7b4794f30127dd6908851a8035a86646918",
    "drivers/clk/qcom/clk-alpha-pll.c":
        "d6936e6e7b6d316ecadd893eb0647465a36dbfa1f978829fc822b0adf33ae85c",
    "drivers/clk/qcom/clk-alpha-pll.h":
        "573fd082007cacc8008b6a8a11d41441a61d5fb66a98afff8e80d15dc9f285c0",
}
CHILDREN = []


class MainlineRig(VideoCCRig):
    """Only launch construction differs; all MMIO/Clock/QMP helpers are reused."""
    def __init__(self, args, directory, *, mainline=True, reference=True,
                 incoming=False, accel="qtest", rpmh=False, video=False):
        self._closed = False
        self.args = copy.copy(args)
        self.args.qom_path, self.args.base = RPMH, RPMH_BASE
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=False)
        self.reference, self.has_rpmh = bool(reference), bool(rpmh)
        self.last_clock = self.device_mmio_operations = self.cont_commands = 0
        self.camera_mmio_operations = self.videocc_mmio_operations = 0
        self.connections, self.events, self.irq, self.seen_irq = [], [], {}, set()
        self._request_id = 0
        self.socket_directory = Path(tempfile.mkdtemp(prefix="videocc-ml-"))
        self.log_path = self.directory / "qemu.stderr"
        self.log = self.log_path.open("wb")
        self.qtlog = (self.directory / "qtest.jsonl").open("w")
        self.qmplog = (self.directory / "qmp.jsonl").open("w")
        fields = [f for f in args.machine.split(",") if not f.startswith(
            ("rpmh-profile=", "rpmh-boot-configured=", "rpmh-cmd-db="))]
        fields += [f"rpmh-profile={'reference' if rpmh else 'off'}",
                   "rpmh-boot-configured=off"]
        command = [args.qemu, "-machine", ",".join(fields), "-accel", accel,
                   "-m", "128M", "-smp", "8", "-display", "none", "-monitor", "none",
                   "-serial", "null", "-S", "-d", "unimp,guest_errors,invalid_mem",
                   "-qmp", f"unix:{self.socket_directory}/m,server=on,wait=off",
                   "-global", f"qcom-video-gdsc.enabled-reference={'on' if video else 'off'}"]
        if reference is not None:
            command += ["-global", f"{TYPE}.enabled-reference={'on' if reference else 'off'}"]
        if mainline is not None:
            command += ["-global", f"{TYPE}.mainline-lucid={'on' if mainline else 'off'}"]
        if accel == "qtest":
            command += ["-qtest", f"unix:{self.socket_directory}/t,server=on,wait=off",
                        "-qtest-log", "/dev/null"]
        if incoming:
            command += ["-incoming", "defer"]
        write_json(self.directory / "command.json", command)
        self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                        stdout=subprocess.DEVNULL, stderr=self.log)
        self.child = {"directory": self.directory.name, "expected_exit": 0,
                      "actual_exit": None, "exit_verified": False}
        CHILDREN.append(self.child)
        try:
            self.qmp = connect_unix(self.socket_directory / "m", self.process)
            self.connections.append(self.qmp)
            self.qmpfile = self.qmp.makefile("rwb", buffering=0)
            greeting = json.loads(self.qmpfile.readline())
            self._log(self.qmplog, {"receive": greeting})
            assert "QMP" in greeting
            self.monitor("qmp_capabilities")
            if accel == "qtest":
                self.qtest = connect_unix(self.socket_directory / "t", self.process)
                self.connections.append(self.qtest)
                self.qfile = self.qtest.makefile("rwb", buffering=0)
                self.command(f"irq_intercept_out {DEVICE} reset")
                if not incoming:
                    self.monitor("cont")
        except BaseException:
            self.close()
            raise

    def close(self):
        if self._closed:
            return
        self._closed = True
        process = getattr(self, "process", None)
        try:
            if process is not None and process.poll() is None:
                if hasattr(self, "qmpfile"):
                    try:
                        self.monitor("quit")
                    except (OSError, AssertionError):
                        # A closed QMP stream is not a process-exit observation.
                        pass
                process.wait(timeout=5)
        finally:
            super().close()
            if hasattr(self, "child"):
                self.child["actual_exit"] = process.poll()
                self.child["exit_verified"] = (
                    self.child["actual_exit"] == self.child["expected_exit"])
        assert not hasattr(self, "child") or self.child["exit_verified"], self.child


def configure_mainline(r, index, *, high1=0x329a699c):
    """Literal v6.12.114 configure order; zero-valued configuration is skipped."""
    base, _name, l, alpha = PLLS[index]
    if r.read(base + 0x38) == 1 and r.read(base) & OUTCTRL:
        return
    for delta, value in ((0x04, l), (0x08, 0x44), (0x40, alpha),
                         (0x18, 0x20485699), (0x1c, 0x2261),
                         (0x20, high1), (0x10, 0x805)):
        r.write(base + delta, value)
    r.write(base, r.read(base) | UPDATE_BYPASS)
    r.write(base, r.read(base) & ~OUTCTRL)
    r.write(base + 0x38, 0)
    r.write(base, r.read(base) | RESET_N)


def configure_pair(r):
    for index in range(2):
        configure_mainline(r, index)


def run_pair(r):
    configure_pair(r)
    for base, *_rest in PLLS:
        r.write(base + 0x38, 1)
    r.step(LOCK_NS)
    for index, (_base, name, *_rest) in enumerate(PLLS):
        assert r.read(STATUS[index]) == PCAL and r.pll(index, "locked")
        output_on(r, index)
        r.expect_hz(name, pll_rate(index))


def disable_pll(r, index):
    base = PLLS[index][0]
    r.write(base, r.read(base) & ~OUTCTRL)
    r.write(base + 0x0c, r.read(base + 0x0c) & ~7)
    r.write(base + 0x38, 0)
    r.write(base, r.read(base) | RESET_N)


def cold_geometry_and_immutable_capability(r):
    assert r.qom("mainline-lucid") is True
    assert tuple(r.qom(n) for n in GLOBAL_FIELDS) == (
        2, 0x56494332, 57, 19, 4, 2, 5, 8, 4, 7, 4, 28, 228, CC)
    assert len(REGISTERS) == 55 and all(r.reg(o) == 0 for o in REGISTERS)
    assert [r.read(o) for o in STATUS] == [0, 0]
    tree = r.monitor("human-monitor-command", {"command-line": "info mtree -f"})
    matches = re.findall(r"([0-9a-fA-F]+)-([0-9a-fA-F]+) .*: ([^\s]+)", tree)
    actual = {(int(a, 16)-CC, int(b, 16)-int(a, 16)+1)
              for a, b, name in matches if name.startswith(TYPE + ".")}
    assert actual == set(WINDOWS) | {(offset, 4) for offset in STATUS}
    assert sum(size for _offset, size in actual) == 228
    response = r.raw_monitor("qom-set", {
        "path": DEVICE, "property": "mainline-lucid", "value": False})
    assert "error" in response and r.qom("mainline-lucid") is True
    before = r.pure_snapshot()
    r.step(20_000)
    assert r.pure_snapshot() == before and [r.read(o) for o in STATUS] == [0, 0]


def cold_calibration_requires_run_and_deadline(r):
    configure_pair(r)
    assert [r.reg(base + 0x20) for base, *_rest in PLLS] == [0x329a699c] * 2
    r.step(20_000)
    assert [r.read(o) for o in STATUS] == [0, 0]
    for base, *_rest in PLLS:
        r.write(base + 0x38, 1)
    pending = r.pure_snapshot()
    assert all(p["lock-pending"] and not p["calibrated"] for p in pending["plls"])
    assert all(p["lock-deadline"] == r.last_clock + LOCK_NS for p in pending["plls"])
    assert r.pure_snapshot() == pending
    r.step(LOCK_NS - 1)
    assert [r.read(o) for o in STATUS] == [0, 0]
    assert not any(r.pll(i, "locked") for i in range(2))
    r.step(1)
    for index, (base, name, *_rest) in enumerate(PLLS):
        assert r.read(STATUS[index]) == PCAL and r.read(base) & LOCK
        output_on(r, index)
        r.expect_hz(name, pll_rate(index))


def warm_prepare_preserves_calibration_until_reset(r):
    run_pair(r)
    for index in range(2):
        disable_pll(r, index)
    before = r.pure_snapshot()
    assert not any(p["locked"] or p["lock-pending"] for p in before["plls"])
    assert all(p["calibrated"] for p in before["plls"])
    # The fixed warm prepare returns after this STATUS read, without writes.
    assert [r.read(o) for o in STATUS] == [PCAL, PCAL]
    assert r.pure_snapshot() == before
    for index, (base, *_rest) in enumerate(PLLS):
        r.write(base, r.read(base) & ~RESET_N)
        assert r.read(STATUS[index]) == 0
        assert not any(r.pll(index, name) for name in ("locked", "ack", "calibrated"))
    run_pair(r)
    r.reset_device()
    assert [r.read(o) for o in STATUS] == [0, 0]
    assert r.qom("reference-profile") == 2 and r.qom("mapped-bytes") == 228


def rate_update_uses_captured_input_and_original_deadlines(r):
    run_pair(r)
    base = PLLS[0][0]
    r.write(base + 0x04, 0x26)
    r.write(base + 0x40, 0x4000)
    r.write(base, r.read(base) | UPDATE)
    assert (r.pll(0, "pending-l"), r.pll(0, "pending-alpha")) == (0x26, 0x4000)
    r.write(base + 0x04, 0x30)
    r.write(base + 0x40, 0x1234)
    r.step(LATCH_NS - 1)
    assert not r.pll(0, "ack")
    r.step(1)
    assert r.pll(0, "ack") and not r.pll(0, "locked")
    assert (r.pll(0, "active-l"), r.pll(0, "active-alpha")) == (0x26, 0x4000)
    assert r.read(STATUS[0]) == PCAL  # Calibration is not an alias for LOCK.
    r.write(base, r.read(base) & ~UPDATE)
    assert not r.pll(0, "ack")
    r.step(LOCK_NS - 1)
    assert not r.pll(0, "locked")
    r.step(1)
    assert r.pll(0, "locked")
    r.expect_hz("video_pll0", 734_400_000)
    r.expect_hz("video_pll1", 840_000_000)


def incorrect_recipe_never_creates_feedback(r):
    configure_mainline(r, 0, high1=0x029a699c)
    configure_mainline(r, 1)
    for base, *_rest in PLLS:
        r.write(base + 0x38, 1)
    r.step(2 * LOCK_NS)
    assert r.read(STATUS[0]) == 0 and not r.pll(0, "locked")
    assert r.read(STATUS[1]) == PCAL and r.pll(1, "locked")
    base = PLLS[0][0]
    r.write(base, r.read(base) | UPDATE)
    r.step(2 * LOCK_NS)
    assert not any(r.pll(0, n) for n in ("ack", "locked", "latch-pending", "lock-pending"))
    r.write(base, r.read(base) & ~UPDATE)
    r.write(base + 0x20, 0x329a699d)
    r.write(base + 0x38, 0)
    r.write(base + 0x38, 1)
    r.step(2 * LOCK_NS)
    assert r.read(STATUS[0]) == 0 and not r.pll(0, "locked")
    r.write(base + 0x20, 0x329a699c)
    r.write(base + 0x38, 0)
    r.write(base + 0x38, 1)
    r.step(LOCK_NS)
    assert r.read(STATUS[0]) == PCAL and r.pll(0, "locked")


def status_readonly_width_and_neighbor_boundaries(r):
    run_pair(r)
    before, video = r.pure_snapshot(), r.video_snapshot()
    for index, offset in enumerate(STATUS):
        message = TYPE + f": read-only mainline STATUS pll{index}"
        for value in (0, PCAL, 0xffffffff):
            count = r.log_path.read_text(errors="replace").count(message)
            r.write(offset, value)
            assert r.log_path.read_text(errors="replace").count(message) == count + 1
            assert r.read(offset) == PCAL and r.pure_snapshot() == before
        message = TYPE + f": unsupported mainline STATUS read pll{index}"
        for command, address in (("readb", offset), ("readw", offset),
                                 ("readb", offset + 1)):
            count = r.log_path.read_text(errors="replace").count(message)
            r.command(f"{command} {CC + address:#x}")
            assert r.log_path.read_text(errors="replace").count(message) == count + 1
    for offset in (0x460, 0x804):
        count = len(core_diagnostics(r.log_path.read_text(errors="replace")))
        r.read(offset)
        r.write(offset, 0)
        assert core_diagnostics(r.log_path.read_text(errors="replace"))[count:] == [
            (op, CC + offset, 4, "(null)", "rejected") for op in ("read", "write")]
    assert r.pure_snapshot() == before and r.video_snapshot() == video


def real_rpmh_xo_is_required_and_loss_revokes_lock(r):
    assert r.has_rpmh and all(r.period(name) == 0 for name in INPUTS)
    configure_pair(r)
    for base, *_rest in PLLS:
        r.write(base + 0x38, 1)
    r.step(20_000)
    assert [r.read(o) for o in STATUS] == [0, 0]
    r.run_one("xo.lvl", 1)
    assert all(r.period(name) == PERIOD_UNIT // XO for name in INPUTS[:2])
    # Reissue RUN after a real provider appeared; no guessed absent frequency.
    for base, *_rest in PLLS:
        r.write(base + 0x38, 0)
        r.write(base + 0x38, 1)
    r.step(LOCK_NS)
    for index in range(2):
        assert r.read(STATUS[index]) == PCAL
        output_on(r, index)
    r.run_one("xo.lvl", 0)
    assert all(r.period(name) == 0 for name in INPUTS)
    assert not any(r.pll(index, "locked") for index in range(2))
    assert all(r.hz(name) == 0 for name in OUTPUTS)
    assert [r.read(o) for o in STATUS] == [PCAL, PCAL]
    for base, *_rest in PLLS:
        r.write(base, r.read(base) & ~RESET_N)
    assert [r.read(o) for o in STATUS] == [0, 0]


def old_vendor_profile_and_status_holes_are_unchanged(r):
    assert r.qom("mainline-lucid") is False and r.qom("reference-profile") == 1
    assert (r.qom("register-count"), r.qom("window-count"), r.qom("mapped-bytes")) == (
        55, 26, 220)
    configure_all(r)
    enable_all(r)
    before = r.pure_snapshot()
    for offset in STATUS:
        count = len(core_diagnostics(r.log_path.read_text(errors="replace")))
        r.read(offset)
        r.write(offset, PCAL)
        assert core_diagnostics(r.log_path.read_text(errors="replace"))[count:] == [
            (op, CC + offset, 4, "(null)", "rejected") for op in ("read", "write")]
    assert r.pure_snapshot() == before
    r.reset_device()
    configure_mainline(r, 0)
    r.write(PLLS[0][0] + 0x38, 1)
    r.step(2 * LOCK_NS)
    assert not r.pll(0, "locked") and not r.pll(0, "calibrated")


def default_capability_off_has_no_status_leaf(r):
    assert r.qom("mainline-lucid") is False and r.qom("reference-profile") == 0
    before = r.pure_snapshot()
    for offset in STATUS:
        count = len(core_diagnostics(r.log_path.read_text(errors="replace")))
        r.read(offset)
        r.write(offset, PCAL)
        assert core_diagnostics(r.log_path.read_text(errors="replace"))[count:] == [
            (op, CC + offset, 4, "(null)", "rejected") for op in ("read", "write")]
    assert r.pure_snapshot() == before


def paused_tcg_admits_only_readable_state(r):
    assert r.monitor("query-status")["running"] is False
    assert r.qom("mainline-lucid") is True and r.qom("reference-profile") == 2
    before = r.pure_snapshot(include_clock_periods=False)
    names = {p["name"] for p in r.monitor("qom-list", {"path": DEVICE})}
    assert not any(name.startswith("qtest-") for name in names)
    assert r.pure_snapshot(include_clock_periods=False) == before
    assert r.cont_commands == r.device_mmio_operations == 0
    assert r.monitor("query-status")["running"] is False


ORDINARY = [(test, {}) for test in (
    cold_geometry_and_immutable_capability,
    cold_calibration_requires_run_and_deadline,
    warm_prepare_preserves_calibration_until_reset,
    rate_update_uses_captured_input_and_original_deadlines,
    incorrect_recipe_never_creates_feedback,
)] + [
    (status_readonly_width_and_neighbor_boundaries, {"video": True}),
    (real_rpmh_xo_is_required_and_loss_revokes_lock, {"rpmh": True}),
    (old_vendor_profile_and_status_holes_are_unchanged, {"mainline": None}),
    (default_capability_off_has_no_status_leaf, {"mainline": None, "reference": None}),
    (paused_tcg_admits_only_readable_state, {"accel": "tcg"}),
]


def invalid_realize_requires_reference(args, out):
    directory = out / "invalid-capability-without-reference"
    directory.mkdir()
    command = [args.qemu, "-machine", DEFAULT_MACHINE, "-accel", "qtest",
               "-m", "128M", "-smp", "8", "-display", "none", "-monitor", "none",
               "-serial", "null", "-S", "-global", TYPE + ".mainline-lucid=on"]
    write_json(directory / "command.json", command)
    result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True,
                            timeout=15, check=False)
    (directory / "qemu.stderr").write_bytes(result.stderr)
    child = {"directory": directory.name, "expected_exit": 1,
             "actual_exit": result.returncode, "exit_verified": result.returncode == 1}
    CHILDREN.append(child)
    assert child["exit_verified"]
    assert (TYPE + ": mainline-lucid requires enabled-reference=on").encode() in result.stderr


def prewarm_mainline_target(r, saved):
    # Incoming VM is stopped: explicit MMIO is allowed only before the
    # migrate-incoming no-MMIO observation boundary below.
    at = saved["source_virtual_ns"]
    assert at >= 10_000
    r.set_clock(at - 10_000)
    run_pair(r)
    r.step(LOCK_NS)
    assert r.last_clock == at
    r.write(PLLS[0][0] + 0x04, 0x2a)
    r.write(PLLS[0][0], r.read(PLLS[0][0]) | UPDATE)
    r.write(0xc34, 5)
    r.write(0xbf8, 0x7801)
    assert r.pure_snapshot() != saved["snapshot"]
    assert r.video_snapshot() != saved["video_gdsc"]


def migration_checks(args, out, report):
    rigs, sources = [], {}

    def new(name, **options):
        rig = MainlineRig(args, out / name, video=True, **options)
        rigs.append(rig)
        return rig

    def save(name, rig, witness):
        path = out / (name + ".migration")
        saved = save_source(rig, path, witness)
        assert saved["sections"]["videocc"]["payload_bytes"] == VMSTATE_BYTES == 474
        assert saved["sections"]["videocc"]["all_bytes_match_stopped_source_qom"] is True
        assert saved["sections"]["video_gdsc"]["payload_bytes"] == 142
        sources[name] = (path, saved)
        report["migration_sources"].append(saved)
        return path, saved

    try:
        for number, kind in enumerate(("cold", "pending", "warm")):
            source = new("mainline-" + kind + "-source")
            source.step(100_000)
            if kind != "cold":
                run_pair(source)
            if kind == "pending":
                base = PLLS[0][0]
                source.write(base + 0x04, 0x26)
                source.write(base + 0x40, 0x4000)
                source.write(base, source.read(base) | UPDATE)
                base = PLLS[1][0]
                # Leave RUN/OUTCTRL before configure can take its warm early return.
                disable_pll(source, 1)
                source.write(base, source.read(base) & ~RESET_N)
                configure_mainline(source, 1)
                source.write(base + 0x38, 1)
                source.step(400)
                assert source.pll(0, "latch-pending")
                assert source.pll(1, "lock-pending") and not source.pll(1, "calibrated")
            elif kind == "warm":
                for index in range(2):
                    disable_pll(source, index)
            path, saved = save("mainline-" + kind, source, 0x4c554300 + number)
            target = new("mainline-" + kind + "-target", incoming=True)
            prewarm_mainline_target(target, saved)
            first = receive_source(target, path, saved)
            assert first["device_mmio_since_incoming"] is False
            assert first["qmp_cont_since_incoming"] is False
            mmio = target.device_mmio_operations
            target.monitor("cont")
            if kind == "pending":
                # Preserve the original remaining 600/4600 ns, then the
                # captured update's additional 5000 ns lock interval.
                target.step(599)
                assert not target.pll(0, "ack") and target.pll(0, "latch-pending")
                assert not target.pll(1, "calibrated")
                target.step(1)
                assert target.pll(0, "ack") and not target.pll(0, "locked")
                assert (target.pll(0, "active-l"), target.pll(0, "active-alpha")) == (
                    0x26, 0x4000)
                target.step(3999)
                assert not target.pll(1, "calibrated")
                target.step(1)
                assert target.pll(1, "calibrated") and target.pll(1, "locked")
                assert not target.pll(0, "locked")
                target.step(999)
                assert not target.pll(0, "locked")
                target.step(1)
                assert target.pll(0, "locked")
            else:
                target.step(20_000)
                assert target.pure_snapshot() == saved["snapshot"]
            assert target.device_mmio_operations == mmio
            assert [target.read(o) for o in STATUS] == (
                [0, 0] if kind == "cold" else [PCAL, PCAL])
            details = {
                "name": "same_capability_" + kind, "passed": True,
                "snapshot_file": path.name, "snapshot_sha256": digest(path),
                "stream_modified": False, "source_status": "completed",
                "target_status": "completed", "first_target_observation": first,
                "all_474_payload_bytes_verified": True,
                "video_gdsc_142_bytes_verified": True,
                "deadline_checks_without_device_mmio": True,
            }
            report["migrations"].append(details)
            report["checks"].append({"name": details["name"], "passed": True})

        for name, reference in (("vendor", True), ("disabled", None)):
            source = new(name + "-source", mainline=None, reference=reference)
            source.step(100_000)
            if reference:
                configure_all(source)
                enable_all(source)
            save(name, source, 0x4c554310 + int(bool(reference)))

        for name, source_name, mainline, reference, diagnostic in (
                ("mainline_to_vendor", "mainline-warm", None, True, "1 != 2"),
                ("vendor_to_mainline", "vendor", True, True, "2 != 1"),
                ("mainline_to_disabled", "mainline-cold", None, None, "0 != 2"),
                ("disabled_to_mainline", "disabled", True, True, "2 != 0")):
            path, saved = sources[source_name]
            target = new("reject-" + name, mainline=mainline, reference=reference,
                         incoming=True)
            target.child["expected_exit"] = 1
            target.set_clock(saved["source_virtual_ns"])
            details = load_failure(target, path, diagnostic)
            report["rejected_migrations"].append({
                "name": name, "passed": True, "snapshot_file": path.name,
                "snapshot_sha256": digest(path), "stream_modified": False, **details})
            report["checks"].append({"name": name, "passed": True})
        report["actual_stream_files"] = [
            {"name": path.name, "bytes": path.stat().st_size, "sha256": digest(path)}
            for path, _saved in sources.values()]
        assert len(sources) == 5
        for path, saved in sources.values():
            assert (path.stat().st_size, digest(path)) == (saved["bytes"], saved["sha256"])
    finally:
        errors = []
        for rig in reversed(rigs):
            try:
                rig.close()
            except BaseException as error:
                errors.append({"directory": rig.directory.name, "error": str(error)})
        if errors:
            raise AssertionError({"owned_child_cleanup_errors": errors})


def file_identity(path):
    return {"bytes": path.stat().st_size, "sha256": digest(path)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True, help="Actual QEMU ELF, not a launcher")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    qemu = args.qemu.resolve()
    assert qemu.is_file()
    with qemu.open("rb") as stream:
        assert stream.read(4) == b"\x7fELF"
    args.qemu, args.machine = str(qemu), DEFAULT_MACHINE
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    old_suite = Path(__file__).with_name("test_videocc_sm8250.py")
    assert digest(old_suite) == OLD_SUITE_SHA256
    started = time.monotonic()
    report = {
        "schema": "tb371fc-videocc-mainline-lucid-v1",
        "suite": "videocc-mainline-lucid-reference",
        "qemu_elf_before": file_identity(qemu), "qemu_elf_after": None,
        "binary_unchanged": False,
        "test_script_sha256": digest(Path(__file__)),
        "unchanged_vendor_suite_sha256": digest(old_suite),
        "primary_source_commit": PRIMARY_COMMIT, "primary_sources_sha256": PRIMARY_SOURCES,
        "primary_sources_downloaded_by_test": False,
        "expected_checks": 18, "expected_owned_children": 23,
        "expected_exit_zero": 18, "expected_exit_one": 5,
        "expected_completed_migrations": 3, "expected_rejected_migrations": 4,
        "expected_unmodified_streams": 5, "vmstate_version": 1,
        "vmstate_payload_bytes": 474, "stored_register_count": 55,
        "mainline_status_word_count": 2, "mainline_profile": 2,
        "mainline_mapped_bytes": 228, "mainline_enabled_by_default": False,
        "guest_cpu_executed": False, "native_kernel_probe_observed": False,
        "physical_hardware_tested": False, "analog_pll_behavior_modeled": False,
        "venus_firmware_executed": False, "pas_authentication_observed": False,
        "hfi_completion_observed": False, "video_decode_observed": False,
        "scope": "Actual QTest MMIO/Clock/migration and stopped TCG admission only; "
                 "existing virtual delays are reference ordering, not physical measurements",
        "checks": [], "migrations": [], "rejected_migrations": [],
        "migration_sources": [], "actual_stream_files": [], "owned_children": CHILDREN,
        "passed": False,
    }
    try:
        assert len(ORDINARY) == 10
        for index, (test, options) in enumerate(ORDINARY):
            rig = None
            try:
                rig = MainlineRig(args, out / f"{index:02d}-{test.__name__}", **options)
                test(rig)
            finally:
                if rig is not None:
                    rig.close()
            report["checks"].append({"name": test.__name__, "passed": True})
        invalid_realize_requires_reference(args, out)
        report["checks"].append({"name": "capability_requires_reference", "passed": True})
        migration_checks(args, out, report)
        report["qemu_elf_after"] = file_identity(qemu)
        report["binary_unchanged"] = report["qemu_elf_after"] == report["qemu_elf_before"]
        report["passed"] = (
            len(report["checks"]) == len({r["name"] for r in report["checks"]}) == 18 and
            all(r["passed"] is True for r in report["checks"]) and
            len(report["migrations"]) == 3 and
            len(report["rejected_migrations"]) == 4 and
            all(r["destination_exit"] == 1 and r["specific_load_failure_observed"]
                for r in report["rejected_migrations"]) and
            len(report["migration_sources"]) == len(report["actual_stream_files"]) == 5 and
            len(CHILDREN) == 23 and all(c["exit_verified"] is True for c in CHILDREN) and
            sum(c["actual_exit"] == 0 for c in CHILDREN) == 18 and
            sum(c["actual_exit"] == 1 for c in CHILDREN) == 5 and
            report["binary_unchanged"] and digest(old_suite) == OLD_SUITE_SHA256)
    except BaseException as error:
        report["error"], report["traceback"] = str(error), traceback.format_exc()
        report["qemu_elf_after"] = file_identity(qemu)
        report["binary_unchanged"] = report["qemu_elf_after"] == report["qemu_elf_before"]
    report["duration_seconds"] = round(time.monotonic() - started, 6)
    write_json(out / "result.json", report)
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
