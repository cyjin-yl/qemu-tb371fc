#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the BWMON control-plane mode without traffic injection.

QTest observes the compiled device's actual MMIO, timers and migration. A
separate paused TCG process has no QTest server and proves admission only.
No guest CPU, kernel, measured traffic, physical bandwidth or ICC closure is
qualified. The unchanged BR01 suite remains a separate gate.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
import time
import traceback

from test_bwmon_reference import (
    BASES, GIC_DIST, INTIDS, LAYOUTS, OBSERVATIONS, OFFSETS, PATHS,
    PERIOD_NS, RAM_WITNESS, SOURCE_SHA256, TYPE, BwmonRig,
    configure, disable, expect_qom_refusal, sha,
)
from test_geni_uart import connect_unix
from test_geni_migration import wait_migration
from test_gpucc_sm8250 import file_channels

if not __debug__:
    raise SystemExit("BWMON fixtures require assertions; do not use Python -O.")

EXPECTED_NAMES = (
    "normal_tcg_paused_admission",
    "mutually_exclusive_modes",
    "real_register_programming",
    "unaccounted_windows_do_not_publish_samples",
    "reference_input_is_refused",
    "reset_cancels_control_windows",
    "migrate_active_control_plane",
    "migration_control_to_reference",
    "migration_reference_to_control",
    "migration_control_to_off",
    "migration_off_to_control",
)
SOURCE_PATHS = (
    "hw/misc/qcom-sm8250-bwmon.c",
    "hw/arm/lenovo-tb371fc.c",
    "tb371fc/tests/test_bwmon_control_plane.py",
    "tb371fc/tests/test_bwmon_reference.py",
    "tb371fc/tests/test_geni_uart.py",
    "tb371fc/tests/test_geni_migration.py",
    "tb371fc/tests/test_gpucc_sm8250.py",
)
MIGRATION_DIRECTIONS = {
    "migration_control_to_reference": (2, 1),
    "migration_reference_to_control": (1, 2),
    "migration_control_to_off": (2, 0),
    "migration_off_to_control": (0, 2),
}


def require(condition, reason):
    if not condition:
        raise AssertionError(reason)


def command(args, mode, accel="qtest"):
    require(type(mode) is int and mode in (0, 1, 2), "unknown fixture mode")
    return [
        str(args.qemu), "-machine",
        "tb371fc,ufs-enabled=off,bwmon-reference=" + ("on" if mode == 1 else "off") +
        ",bwmon-control-plane=" + ("on" if mode == 2 else "off"),
        "-accel", accel, "-smp", "8", "-m", "128M", "-display", "none",
        "-monitor", "none", "-serial", "null", "-S",
        "-d", "unimp,guest_errors,invalid_mem",
    ]


class ControlRig(BwmonRig):
    """Only process setup differs; reuse the existing bounded QMP/QTest IO."""

    def __init__(self, args, directory, *, mode=2, incoming=False, accel="qtest"):
        require(accel in ("qtest", "tcg") and not (incoming and accel != "qtest"),
                "unsupported fixture transport")
        self.args, self.index, self.reference = args, 0, mode == 1
        self.mode = mode
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=False)
        self.log_path = self.directory / "qemu.stderr"
        self.log = self.log_path.open("wb")
        self.qtest_transcript = (self.directory / "qtest.log").open("w", buffering=1)
        self.qmp_transcript = (self.directory / "qmp.log").open("w", buffering=1)
        self.socket_dir = Path(tempfile.mkdtemp(prefix="qbwmoncp-"))
        self.connections, self.events = [], []
        self.irq, self.last_clock, self.process = {0: False}, 0, None
        argv = command(args, mode, accel) + [
            "-qmp", f"unix:{self.socket_dir}/m,server=on,wait=off"]
        if accel == "qtest":
            argv += ["-qtest", f"unix:{self.socket_dir}/t,server=on,wait=off",
                     "-qtest-log", "/dev/null"]
        if incoming:
            argv += ["-incoming", "defer"]
        (self.directory / "command.json").write_text(json.dumps(argv, indent=2) + "\n")
        try:
            self.process = subprocess.Popen(argv, stdin=subprocess.DEVNULL,
                                            stdout=subprocess.DEVNULL, stderr=self.log)
            self.qmp = connect_unix(self.socket_dir / "m", self.process)
            self.connections.append(self.qmp)
            self.qmpfile = self.qmp.makefile("rwb", buffering=0)
            require("QMP" in json.loads(self.qmpfile.readline()), "missing QMP greeting")
            self.monitor("qmp_capabilities")
            if accel == "qtest":
                self.qtest = connect_unix(self.socket_dir / "t", self.process)
                self.connections.append(self.qtest)
                self.qfile = self.qtest.makefile("rwb", buffering=0)
                # No IRQ interception: the existing GIC wiring remains intact.
                if not incoming:
                    self.monitor("cont")
        except BaseException:
            self.close()
            raise


def snapshot(rig):
    result = []
    for index in range(2):
        entry = {key: rig.get(key, index) for key in OBSERVATIONS + ("control-plane",)}
        if rig.mode != 0:
            entry["registers"] = {
                key: rig.read(key, index) for key in OFFSETS[index]
                if key not in ("global_clear", "irq_clear", "clear")
            }
        result.append(entry)
    return result


def no_samples(rig):
    for index in range(2):
        require(rig.get("input-events", index) == 0 and
                rig.get("sample-windows", index) == 0 and
                rig.get("window-raw-count", index) == 0 and
                rig.get("last-sample-ns", index) == -1 and
                rig.get("reference-fault", index) == 0,
                "control plane published traffic or a reference sample")
        require(rig.get("irq-level", index) == 0 and
                rig.get("global-pending", index) == 0 and
                rig.read("status", index) == 0,
                "control plane published an interrupt")
        for zone in range(4):
            require(rig.read(f"max{zone}", index) == 0 and
                    rig.get(f"zone{zone}-count", index) == 0,
                    "control plane changed a measured zone")
        pending = int(rig.command(
            f"readl {GIC_DIST + 0x200 + (INTIDS[index] // 32) * 4:#x}")[0], 0)
        require(not pending & (1 << (INTIDS[index] % 32)),
                "BWMON GIC pending bit was fabricated")


def real_register_programming(rig):
    for index in range(2):
        require(rig.get("control-plane", index) is True and
                rig.get("enabled-reference", index) is False and
                rig.get("layout", index) == LAYOUTS[index],
                "mode or layout differs")
        configure(rig, index=index)
        expected = {
            "enable": 1, "window": 0x12c00, "high": 50, "medium": 50, "low": 0,
            "actions": 0x95250901, "count_threshold": 0x01ff10ff,
            "irq_enable": 0xa0 if index == 0 else 0xa,
        }
        if index == 0:
            expected["global_enable"] = 1
        for field, value in expected.items():
            require(rig.read(field, index) == value, f"programmed {index}/{field} differs")
        require(rig.get("window-pending", index) == 1 and
                rig.get("deadline-ns", index) == PERIOD_NS and
                rig.get("counter-clear-held", index) == 0 and
                rig.get("irq-clear-held", index) == 0,
                "programmed window or clear pulse is incomplete")
    no_samples(rig)


def unaccounted_windows_do_not_publish_samples(rig):
    real_register_programming(rig)
    for count in range(1, 4):
        rig.step(PERIOD_NS)
        for index in range(2):
            require(rig.get("unaccounted-windows", index) == count and
                    rig.get("sample-windows", index) == 0 and
                    rig.get("deadline-ns", index) == (count + 1) * PERIOD_NS,
                    "missing traffic was treated as an observed idle sample")
        no_samples(rig)


def reference_input_is_refused(rig):
    real_register_programming(rig)
    before = snapshot(rig)
    for index in range(2):
        expect_qom_refusal(lambda index=index: rig.add(1, index),
                           "reference-add-count requires an active QTest BR01 window")
    expect_qom_refusal(
        lambda: rig.monitor("qom-set", {
            "path": "/machine", "property": "bwmon-control-plane", "value": False}),
        "bwmon-control-plane is fixed after machine creation")
    require(snapshot(rig) == before, "rejected reference input changed control state")


def reset_cancels_control_windows(rig):
    real_register_programming(rig)
    rig.step(PERIOD_NS)
    rig.monitor("system_reset")
    rig.wait_for(lambda: all(rig.read("enable", i) == 0 and
                            rig.read("window", i) == 0 for i in range(2)),
                 "both control-plane reset completions")
    for index in range(2):
        require(rig.get("control-plane", index) is True and
                rig.get("enabled-reference", index) is False and
                rig.get("window-pending", index) == 0 and
                rig.get("deadline-ns", index) == 0 and
                rig.get("unaccounted-windows", index) == 0,
                "reset lost mode identity or retained an active window")
    rig.step(PERIOD_NS * 2)
    no_samples(rig)
    require(all(rig.get("unaccounted-windows", i) == 0 for i in range(2)),
            "a cancelled timer committed an unaccounted window")


def run_qtest(args, directory, test):
    rig = ControlRig(args, directory)
    try:
        test(rig)
    finally:
        rig.close()
    require(rig.process.returncode == 0, "QTest control-plane process did not exit normally")
    return {"qemu_returncode": 0, "guest_cpu_executed": False,
            "authored_traffic_input": False}


def normal_tcg_paused_admission(args, directory):
    rig = ControlRig(args, directory, accel="tcg")
    try:
        require(rig.monitor("query-status")["running"] is False,
                "admission fixture must not execute guest CPUs")
        for index in range(2):
            require(rig.get("control-plane", index) is True and
                    rig.get("enabled-reference", index) is False and
                    rig.get("window-pending", index) == 0 and
                    rig.get("input-events", index) == 0 and
                    rig.get("sample-windows", index) == 0 and
                    rig.get("irq-level", index) == 0,
                    "TCG admission changed the passive mode")
            expect_qom_refusal(lambda index=index: rig.add(1, index),
                               "reference-add-count requires an active QTest BR01 window")
        argv = json.loads((directory / "command.json").read_text())
        require("-qtest" not in argv and argv[argv.index("-accel") + 1] == "tcg" and
                "-S" in argv, "normal TCG check accidentally used QTest or ran a CPU")
    finally:
        rig.close()
    require(rig.process.returncode == 0, "paused TCG admission did not exit normally")
    return {"qemu_returncode": 0, "guest_cpu_executed": False,
            "authored_traffic_input": False, "qtest_enabled": False, "paused": True}


def mutually_exclusive_modes(args, directory):
    directory.mkdir(parents=True, exist_ok=False)
    argv = command(args, 2)
    index = argv.index("-machine") + 1
    argv[index] = argv[index].replace("bwmon-reference=off", "bwmon-reference=on")
    (directory / "command.json").write_text(json.dumps(argv, indent=2) + "\n")
    completed = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, timeout=20, check=False)
    (directory / "qemu.stdout").write_bytes(completed.stdout)
    (directory / "qemu.stderr").write_bytes(completed.stderr)
    require(completed.returncode == 1 and
            b"bwmon-reference and bwmon-control-plane are mutually exclusive" in completed.stderr,
            "reference and control-plane modes were not rejected together")
    return {"qemu_returncode": 1, "guest_cpu_executed": False,
            "authored_traffic_input": False, "mutual_exclusion_rejected": True}


def save(rig, directory):
    rig.command(f"writel {RAM_WITNESS:#x} 0x43504c32")
    rig.monitor("stop")
    before = snapshot(rig)
    image = directory / "bwmon-control.migration"
    rig.monitor("migrate", file_channels(image))
    require(wait_migration(rig)["status"] == "completed", "source migration failed")
    require(snapshot(rig) == before, "saving changed control-plane state")
    return image, {"bytes": image.stat().st_size, "sha256": sha(image)}, before


def retained_stream(image, identity):
    return image.stat().st_size == identity["bytes"] and sha(image) == identity["sha256"]


def migrate_active_control_plane(args, directory):
    source = ControlRig(args, directory / "source")
    target = None
    try:
        configure(source, index=0)
        configure(source, index=1, ticks=96000)
        source.step(2_000_000)
        image, identity, before = save(source, directory)
        target = ControlRig(args, directory / "target", incoming=True)
        target.set_clock(source.last_clock)
        target.monitor("migrate-incoming", file_channels(image))
        require(wait_migration(target)["status"] == "completed" and
                target.monitor("query-status")["running"] is False,
                "control-plane restore did not finish paused")
        require(int(target.command(f"readl {RAM_WITNESS:#x}")[0], 0) == 0x43504c32 and
                snapshot(target) == before,
                "native migration did not preserve RAM and both register states")
        target.monitor("cont")
        target.step(2_000_000)
        require(target.get("unaccounted-windows", 0) == 1 and
                target.get("unaccounted-windows", 1) == 0,
                "restored 4 ms deadline was not preserved")
        target.step(1_000_000)
        require(target.get("unaccounted-windows", 0) == 1 and
                target.get("unaccounted-windows", 1) == 1,
                "restored 5 ms deadline was not preserved")
        no_samples(target)
        require(retained_stream(image, identity), "restore changed the original migration stream")
    finally:
        if target is not None:
            target.close()
        source.close()
    require(source.process.returncode == target.process.returncode == 0,
            "same-mode migration process did not exit normally")
    return {"source_exit": 0, "destination_exit": 0, "migration": identity,
            "source_mode": 2, "destination_mode": 2, "original_stream_unchanged": True,
            "both_saved_deadlines_verified": True, "guest_cpu_executed": False,
            "authored_traffic_input": False}


def migration_profile_rejected(args, directory, source_mode, destination_mode):
    source = ControlRig(args, directory / "source", mode=source_mode)
    target = None
    try:
        if source_mode == 2:
            configure(source, index=0)
            configure(source, index=1)
            source.step(PERIOD_NS)
        image, identity, _ = save(source, directory)
        target = ControlRig(args, directory / "target", mode=destination_mode, incoming=True)
        target.set_clock(source.last_clock)
        try:
            target.monitor("migrate-incoming", file_channels(image))
        except (AssertionError, RuntimeError, BrokenPipeError, ConnectionResetError):
            pass
        code = target.process.wait(timeout=20)
        log = target.log_path.read_text(errors="replace")
        pattern = re.compile(
            r"error while loading state for instance 0x([0-9a-f]+) of "
            r"device '((?:[^'\r\n]+/)?" + re.escape(TYPE) + r")': "
            rf"{destination_mode:x} != {source_mode:x}$")
        matches = [match for line in log.splitlines()
                   if (match := pattern.search(line)) is not None]
        require(code == 1 and matches, "native VMState did not reject the exact mode mismatch")
        require(retained_stream(image, identity), "rejected restore changed the original stream")
        instance, section = int(matches[0].group(1), 16), matches[0].group(2)
    finally:
        if target is not None:
            target.close()
        source.close()
    require(source.process.returncode == 0, "migration source did not exit normally")
    return {"source_exit": 0, "destination_exit": code, "migration": identity,
            "source_mode": source_mode, "destination_mode": destination_mode,
            "rejected_vmstate_instance": instance, "rejected_vmstate_section": section,
            "original_stream_unchanged": True, "mode_identity_rejected": True,
            "guest_cpu_executed": False, "authored_traffic_input": False}


def file_identity(path):
    return {"bytes": path.stat().st_size, "sha256": sha(path)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.qemu = args.qemu.resolve(strict=True)
    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    repo = Path(__file__).resolve().parents[2]
    qemu_before = file_identity(args.qemu)
    sources = {name: file_identity(repo / name) for name in SOURCE_PATHS}
    started = time.monotonic()
    checks = []

    def check(name, function):
        item = {"name": name, "passed": False}
        try:
            item.update(function())
            item["passed"] = True
        except Exception:
            item["error"] = traceback.format_exc()
        checks.append(item)
        print(json.dumps(item), flush=True)

    check(EXPECTED_NAMES[0],
          lambda: normal_tcg_paused_admission(args, args.out / EXPECTED_NAMES[0]))
    check(EXPECTED_NAMES[1],
          lambda: mutually_exclusive_modes(args, args.out / EXPECTED_NAMES[1]))
    for test in (real_register_programming, unaccounted_windows_do_not_publish_samples,
                 reference_input_is_refused, reset_cancels_control_windows):
        check(test.__name__, lambda test=test: run_qtest(args, args.out / test.__name__, test))
    check("migrate_active_control_plane",
          lambda: migrate_active_control_plane(args, args.out / "migrate_active_control_plane"))
    for name, (source_mode, destination_mode) in MIGRATION_DIRECTIONS.items():
        check(name, lambda name=name, source_mode=source_mode, destination_mode=destination_mode:
              migration_profile_rejected(args, args.out / name, source_mode, destination_mode))

    qemu_after = file_identity(args.qemu)
    unchanged = sources == {name: file_identity(repo / name) for name in SOURCE_PATHS}
    passed = ([item["name"] for item in checks] == list(EXPECTED_NAMES) and
              all(item["passed"] is True for item in checks) and
              qemu_before == qemu_after and unchanged)
    report = {
        "schema": "tb371fc-bwmon-control-plane-v1",
        "profile_marker": 2, "expected_checks": len(EXPECTED_NAMES), "checks": checks,
        "qemu_before": qemu_before, "qemu_after": qemu_after,
        "binary_unchanged": qemu_before == qemu_after,
        "source_files": sources, "source_files_unchanged": unchanged,
        "primary_source_sha256": SOURCE_SHA256,
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "guest_cpu_executed": False, "linux_probe_qualified": False,
        "cpu_llcc_traffic_accounted": False, "physical_bandwidth_qualified": False,
        "icc_sync_or_l3_floor_qualified": False, "authored_traffic_input": False,
        "passed": passed,
    }
    (args.out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report), flush=True)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
