#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Owned AArch64 accesses to GMU host configuration, without firmware inputs.

The inherited mailbox executes every device load/store and recovers an external
abort. QTest only transports owned request RAM. Range storage in ALLOW mode is
not validation of a hardware fence range or execution of a fencing transition.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_venus_hfi_board import (
    Rig as MmioRig, CODE, MAILBOX, MAILBOX_BYTES, prepare, clean_close,
    checked, connect, file_limit, identity, require, snapshot,
)

FILE_LIMIT, REPORT_LIMIT = 65536, 128 * 1024
GMU = "/machine/gmu"
GPU_BASE = 0x03D00000
FAL, FALNEXT = GPU_BASE + 4 * 0x1F8F0, GPU_BASE + 4 * 0x1F8F1
CTRL, RANGE0, RANGE1, STATUS = (GPU_BASE + 4 * x for x in
                               (0x23B10, 0x23B11, 0x23B12, 0x23B13))
HOLE = GPU_BASE + 4 * 0x1F8F2
COUNTERS = ("reset-releases", "firmware-status-writes", "cache-commands",
            "unknown-reads", "unknown-writes")
MAINLINE, DOWNSTREAM = 0x802800A0, 0x80A008A0
# Independent whole-word storage vectors, not asserted silicon-valid ranges.
WORDS = (0, 0xFFFFFFFF, 0x80000000, 0x7FFFFFFF, 0x0003FFFF,
         0x7FFC0000, 0x00040000, 0x00000001, 0xA55A5AA5)
MACHINE = ("tb371fc,ufs-enabled=off,gcc-boot-configured=off,"
           "rpmh-profile=off,rpmh-boot-configured=off,qfprom-gpu-enabled=off")
BLOCKED = ("tb371fc-gmu: gmu-rpmh-config-reference has no migration "
           "or snapshot contract")
CHECKS = (
    "cold-configuration-does-not-start-gmu",
    "mainline-falnext-and-fence-word",
    "downstream-fence-word-preserved",
    "complete-range-word-storage",
    "non-allow-writes-rejected-without-mutation",
    "range1-and-hole-remain-unsupported",
    "configuration-does-not-publish-startup-or-irq",
    "reset-clears-configuration",
    "allowed-profile-migration-restores-configuration",
    "selected-rpmh-profile-keeps-host-configuration",
    "selected-rpmh-profile-still-rejects-migration",
    "owned-processes-and-inputs-retained",
)
SOURCE_PATHS = (
    "hw/arm/tb371fc-gmu.c", "include/hw/arm/tb371fc-gmu.h",
    "hw/arm/tb371fc-gmu-harness.c", "hw/arm/lenovo-tb371fc.c",
    "hw/arm/arm-smmuv2.c", "include/hw/arm/arm-smmuv2.h",
    "hw/arm/armv7m.c", "hw/intc/armv7m_nvic.c",
    "hw/core/generic-loader.c", "target/arm/tcg/tlb_helper.c",
    "hw/intc/arm_gicv3_dist.c",
    "hw/misc/qcom-sm8250-gmu-rpmh-config.c",
    "include/hw/misc/qcom-sm8250-gmu-rpmh-config.h",
    "migration/vmstate.c", "migration/migration.c", "migration/savevm.c",
    "hw/arm/meson.build", "hw/misc/meson.build", "meson.build",
    "configs/devices/aarch64-softmmu/tb371fc.mak", "tb371fc/scripts/build.sh",
    "tb371fc/tests/test_venus_hfi_board.py", "tb371fc/tests/test_venus_scm_board.py",
    "tb371fc/tests/test_gmu_rpmh_config.py", "tb371fc/tests/qce_bam_test_transport.py",
    "tb371fc/tests/test_gmu_host_config.py", "tb371fc/docs/gmu-host-config.md",
    ".github/workflows/tb371fc-gmu-host-config.yml",
)
PINS = {
    "tb371fc/tests/test_venus_hfi_board.py": (
        36763, "746b1ef13fec1c0a28744875b19b026c2a1de4a9205e481e89bd083070639edf"),
    "tb371fc/tests/test_venus_scm_board.py": (
        26304, "d89975613c9f23e59403db386953390a49cfa3fdb75a8a40b4dff39ff153649c"),
    "tb371fc/tests/test_gmu_rpmh_config.py": (
        39762, "1471e3e84bbdf81ccda1c8b45e1edca62b0329e377851bba4cddde87ac1eb181"),
    "tb371fc/tests/qce_bam_test_transport.py": (
        16600, "a53f97b52fde52558943fd61f61ffff36c78fafa54815dfc7eb91b44a3555f3c"),
    "hw/arm/tb371fc-gmu-harness.c": (
        25111, "1b39a26af4a9222d42fbc1d1f8625a65afd076f34195099770f74be5008a4746"),
}


def source_snapshot(repo):
    def git(*args):
        done = subprocess.run(["git", "-C", str(repo), *args], check=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
        require(len(done.stdout) <= FILE_LIMIT and not done.stderr, "source metadata bound differs")
        return done.stdout.decode("ascii").strip()
    head, tree = git("rev-parse", "HEAD"), git("rev-parse", "HEAD^{tree}")
    require(re.fullmatch("[0-9a-f]{40}", head) and re.fullmatch("[0-9a-f]{40}", tree)
            and not git("status", "--porcelain", "--untracked-files=no"),
            "source identity or tracked cleanliness differs")
    require(len(SOURCE_PATHS) == len(set(SOURCE_PATHS)) == 28, "source set differs")
    files = {name: snapshot(repo / name, 4 * 1024 * 1024)[1] for name in SOURCE_PATHS}
    for name, (size, digest) in PINS.items():
        require(files[name]["identity"] == {"bytes": size, "sha256": digest},
                "unchanged inherited source differs: " + name)
    return {"head": head, "tree": tree, "files": files}


class Rig(MmioRig):
    """Use the reviewed AArch64 MMIO payload and transport with a GMU-only CLI."""
    def __init__(self, qemu, directory, payload, report, *, profile=None, incoming=False):
        require(profile is None or type(profile) is bool, "profile has the wrong type")
        self.d, self.report = directory, report
        self.streams, self.channels, self.call_count = [], [], 0
        self.process = None
        self.deadline = time.monotonic() + 90
        self.sockets = tempfile.TemporaryDirectory(prefix="gmu-host-", dir="/tmp")
        self.info = {"mode": "default" if profile is None else "on" if profile else "off",
                     "incoming": incoming, "launch_attempted": False,
                     "synthetic_mailbox_started": False, "exit_code": None}
        report["processes"].append(self.info)
        directory.mkdir()
        self.out = (directory / "qemu.stdout").open("xb")
        self.err = (directory / "qemu.stderr").open("xb")
        machine = MACHINE
        if profile is not None:
            machine += ",gmu-rpmh-config-reference=" + ("on" if profile else "off")
        command = [
            str(qemu), "-M", machine, "-accel", "tcg,thread=single",
            "-m", "128M", "-smp", "8", "-S", "-display", "none",
            "-serial", "null", "-monitor", "none",
            "-qtest", "unix:" + self.sockets.name + "/qtest,server=on,wait=off",
            "-qtest-log", "/dev/null",
            "-qmp", "unix:" + self.sockets.name + "/qmp,server=on,wait=off",
            "-device", f"loader,file={payload},addr={CODE:#x},cpu-num=0,force-raw=on",
        ]
        if incoming:
            command += ["-incoming", "defer"]
        self.info["command"] = command
        try:
            self.info["launch_attempted"] = True
            self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                            stdout=self.out, stderr=self.err, preexec_fn=file_limit)
            for name in ("qtest", "qmp"):
                channel = connect(Path(self.sockets.name) / name, self.process)
                self.channels.append(channel)
                self.streams.append(channel.makefile("rwb", buffering=0))
            self.q, self.m = self.streams
            require("QMP" in self.qmp_line(), "missing QMP greeting")
            self.monitor("qmp_capabilities")
            require(self.qom("rpmh-config-reference") is (profile is True),
                    "GMU profile differs from the selected machine")
            require(self.monitor("query-status")["running"] is False, "initial VM must be paused")
            if not incoming:
                self.ram_write(MAILBOX, bytes(MAILBOX_BYTES))
        except BaseException:
            self.close()
            raise

    def qom(self, name):
        return self.monitor("qom-get", {"path": GMU, "property": name})

    def counters(self):
        result = {key: self.qom(key) for key in COUNTERS}
        require(all(type(value) is int and value >= 0 for value in result.values()),
                "GMU counter types differ")
        return result


def close_owned(rig, report):
    preserving = sys.exc_info()[0] is not None
    try:
        clean_close(rig)
        for name in ("qemu.stdout", "qemu.stderr"):
            path = rig.d / name
            report["output_files"][str(path.relative_to(rig.d.parent))] = snapshot(path, FILE_LIMIT)[1]
    except Exception as exc:
        if not preserving:
            raise
        report.setdefault("cleanup_error", type(exc).__name__ + ": " + str(exc)[:512])


def quiet(rig, fence_status=0):
    # These are actual guest reads. No ready/status value is written by this test.
    for register, expected in (
        (0x1F800, 1), (0x1F81C, 0), (0x1F980, 0), (0x1F992, 0),
        (0x1F996, 0), (0x23B05, 0), (0x23B10, 0), (0x23B13, fence_status),
    ):
        rig.read32(GPU_BASE + 4 * register, expected=expected, name="quiet-register")
    counters = rig.counters()
    require(all(counters[key] == 0 for key in COUNTERS[:3]),
            "configuration started CM3, wrote firmware status or performed cache commands")
    # GMU SPI 304/305 map to architectural INTID 336/337.
    pending = [rig.pending(intid) for intid in (336, 337)]
    require(pending == [False, False], "GMU interrupt became pending")
    return {"counters": counters, "gic_pending_336_337": pending}


def stored(rig, fal, falnext, word, status=0):
    for address, expected in ((FAL, fal), (FALNEXT, falnext), (RANGE0, word),
                              (CTRL, 0), (STATUS, status)):
        rig.read32(address, expected=expected, name="stored-configuration")


def configuration(rig, report):
    cold = quiet(rig)
    require(all(value == 0 for value in cold["counters"].values()), "cold counters differ")
    stored(rig, 0, 0, 0)
    checked(report, CHECKS[0], observation=cold)

    rig.write32(FALNEXT, 1, name="mainline-falnext")
    rig.write32(FAL, 1, name="mainline-fal")
    rig.write32(RANGE0, MAINLINE, name="mainline-range")
    stored(rig, 1, 1, MAINLINE)
    require(rig.counters() == cold["counters"], "accepted mainline writes were rejected")
    checked(report, CHECKS[1], range_word=MAINLINE, falnext=1, fal=1)

    rig.write32(RANGE0, DOWNSTREAM, name="downstream-range")
    stored(rig, 1, 1, DOWNSTREAM)
    require(rig.counters() == cold["counters"], "existing downstream configuration was rejected")
    checked(report, CHECKS[2], range_word=DOWNSTREAM)

    for word in WORDS:
        rig.write32(RANGE0, word, name="whole-word-storage")
        stored(rig, 1, 1, word)
        rig.write32(RANGE0, word, name="repeat-whole-word-storage")
        rig.read32(RANGE0, expected=word, name="repeat-readback")
    require(rig.counters() == cold["counters"], "field storage wrote an unsupported recipe")
    checked(report, CHECKS[3], words=list(WORDS), hardware_range_validity_claimed=False)

    final = WORDS[-1]
    # This uses the existing ALLOW operation, whose existing status bit is unchanged.
    rig.write32(CTRL, 0, name="existing-allow-operation")
    stored(rig, 1, 1, final, 16)
    for value in (1, 2, 0xFFFFFFFF):
        before = rig.counters()
        rig.write32(CTRL, value, fault=True, name="non-allow-rejected")
        after = rig.counters()
        require(after == {**before, "unknown-writes": before["unknown-writes"] + 1},
                "non-ALLOW write did not take exactly one existing rejection")
        stored(rig, 1, 1, final, 16)
    checked(report, CHECKS[4], rejected_modes=[1, 2, 0xFFFFFFFF],
            actual_guest_external_aborts=True)

    for address in (RANGE1, HOLE):
        before = rig.counters()
        rig.write32(address, 0x12345678, fault=True, name="unsupported-write")
        rig.read32(address, fault=True, name="unsupported-read")
        require(rig.counters() == {
            **before, "unknown-writes": before["unknown-writes"] + 1,
            "unknown-reads": before["unknown-reads"] + 1,
        }, "unsupported accesses did not preserve the existing rejection counters")
        stored(rig, 1, 1, final, 16)
    checked(report, CHECKS[5], range1_and_adjacent_hole_rejected=True)
    checked(report, CHECKS[6], observation=quiet(rig, 16),
            irq_output_intercepted=False, qtest_ok_is_memtx_result=False)

    before_reset = rig.counters()
    rig.monitor("system_reset")
    require(rig.monitor("query-status")["running"] is False, "system reset resumed the VM")
    # The actual generic-loader reset returns CPU0 to the owned entry point.
    rig.call_count = 0
    rig.ram_write(MAILBOX, bytes(MAILBOX_BYTES))
    stored(rig, 0, 0, 0)
    reset = quiet(rig)
    require(reset["counters"] == before_reset,
            "reset changed cumulative diagnostic counters or started firmware")
    checked(report, CHECKS[7], observation=reset, cumulative_counters_preserved=True)


def migration_roundtrip(source, qemu, out, payload, report):
    # Re-seed through real CPU MMIO after reset. No migration payload is edited.
    source.write32(FAL, 0x13579BDF, name="migration-fal-input")
    source.write32(FALNEXT, 1, name="migration-falnext-input")
    source.write32(RANGE0, DOWNSTREAM, name="migration-range-input")
    stored(source, 0x13579BDF, 1, DOWNSTREAM)
    before = source.counters()
    mailbox = source.ram_read(MAILBOX, MAILBOX_BYTES)
    target = Rig(qemu, out / "off-receiver", payload, report, profile=False, incoming=True)
    try:
        uri = "unix:" + str(Path(target.sockets.name) / "migration")
        target.monitor("migrate-incoming", {"uri": uri})
        source.monitor("migrate", {"uri": uri})
        deadline = min(source.deadline, target.deadline, time.monotonic() + 30)
        while True:
            result = source.monitor("query-migrate")
            if result.get("status") in ("completed", "failed", "cancelled"):
                break
            require(time.monotonic() < deadline, "source migration deadline exceeded")
            time.sleep(0.01)
        require(result.get("status") == "completed", "source migration did not complete")
        while target.monitor("query-status")["status"] == "inmigrate":
            require(time.monotonic() < deadline, "incoming migration deadline exceeded")
            time.sleep(0.01)
        require(source.monitor("query-status")["status"] == "postmigrate"
                and target.monitor("query-status")["running"] is False,
                "migration must leave both owned VMs stopped")
        require(target.ram_read(MAILBOX, MAILBOX_BYTES) == mailbox,
                "actual migration did not retain the stopped mailbox")
        require(target.counters() == before, "GMU diagnostics changed during migration")
        # Mirror only the already-observed request count in the host transport.
        # The CPU's x24 and all register values came from the real migration.
        target.call_count = source.call_count
        target.info["restored_mailbox_count"] = source.call_count
        stored(target, 0x13579BDF, 1, DOWNSTREAM)
        observation = quiet(target)
        require(observation["counters"] == before, "post-load observation changed GMU counters")
        checked(report, CHECKS[8], source_status="completed", mailbox=identity(mailbox),
                range_word=DOWNSTREAM, observation=observation,
                selected_profile=False, migration_stream_edited=False)
    finally:
        close_owned(target, report)


def selected_profile(qemu, out, payload, report):
    rig = Rig(qemu, out / "selected-rpmh-profile", payload, report, profile=True)
    try:
        rig.write32(FALNEXT, 1, name="selected-mainline-falnext")
        rig.write32(FAL, 1, name="selected-mainline-fal")
        for word in (MAINLINE, DOWNSTREAM):
            rig.write32(RANGE0, word, name="selected-range")
            stored(rig, 1, 1, word)
        observation = quiet(rig)
        require(all(value == 0 for value in observation["counters"].values()),
                "selected profile rejected a supported configuration")
        checked(report, CHECKS[9], words=[MAINLINE, DOWNSTREAM], observation=observation)
        before = rig.counters()
        error = rig.monitor("migrate", {"uri": "unix:" + str(Path(rig.sockets.name) / "blocked")},
                            error=True)
        require(BLOCKED in error.get("desc", "")
                and rig.monitor("query-migrate").get("status") != "completed",
                "selected RPMh profile no longer rejects migration")
        stored(rig, 1, 1, DOWNSTREAM)
        require(rig.counters() == before, "migration refusal changed configuration diagnostics")
        checked(report, CHECKS[10], diagnostic=BLOCKED, observation=quiet(rig))
    finally:
        close_owned(rig, report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--qemu", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    repo, qemu, out = args.repo.resolve(), args.qemu.resolve(), args.out.resolve()
    require(not out.is_relative_to(repo) and not repo.is_relative_to(out),
            "owned output must be outside the fixed source checkout")
    require(all(len(os.fsencode(path)) <= 1024 and "," not in str(path)
                and "\n" not in str(path) for path in (repo, qemu, out)), "path bound differs")
    out.mkdir(parents=True, exist_ok=False)
    report = {
        "schema": "tb371fc-gmu-host-config-v1", "passed": False,
        "owned_aarch64_mmio_only": True, "firmware_input_used": False,
        "firmware_executed": False, "linux_guest_executed": False,
        "native_gpu_initialization_qualified": False, "hardware_fence_ranges_qualified": False,
        "non_allow_fencing_implemented": False, "clock_parent_wiring_qualified": False,
        "firmware_ready_or_hfi_success_injected": False, "dma_completion_injected": False,
        "physical_gpu_result_qualified": False, "irq_output_intercepted": False,
        "qtest_ok_is_memtx_result": False, "migration_stream_edited": False,
        "source_qemu_payload_outputs_retained": False, "access_count": 0,
        "first_accesses": [], "last_accesses": [], "last_access": None,
        "checks": [], "processes": [], "output_files": {},
    }
    source_before = qemu_before = payload_record = None
    try:
        source_before = source_snapshot(repo)
        raw, qemu_before = snapshot(qemu, 256 * 1024 * 1024)
        require(raw[:6] == b"\x7fELF\x02\x01", "QEMU is not a real ELF64 little-endian executable")
        report["sources"], report["qemu"] = source_before, qemu_before
        payload, payload_record = prepare(out)
        report["payload"] = payload_record
        rig = Rig(qemu, out / "default-source", payload, report)
        try:
            configuration(rig, report)
            migration_roundtrip(rig, qemu, out, payload, report)
        finally:
            close_owned(rig, report)
        selected_profile(qemu, out, payload, report)
        require([row["name"] for row in report["checks"]] == list(CHECKS[:-1]),
                "finite behavior check inventory differs")
        report["passed"] = True
    except Exception as exc:
        report["error"] = type(exc).__name__ + ": " + str(exc)[:1024]
    finally:
        try:
            require(source_before is not None and qemu_before is not None
                    and payload_record is not None and source_snapshot(repo) == source_before
                    and snapshot(qemu, 256 * 1024 * 1024)[1] == qemu_before
                    and all(snapshot(out / name, FILE_LIMIT)[1] == before
                            for name, before in payload_record["files"].items())
                    and len(report["output_files"]) == 6
                    and all(snapshot(out / name, FILE_LIMIT)[1] == before
                            for name, before in report["output_files"].items()),
                    "final source, ELF, payload or owned output retention failed")
            require(len(report["processes"]) == 3
                    and [row["mode"] for row in report["processes"]] == ["default", "off", "on"]
                    and all(row["exit_code"] == 0 and not row.get("forced_cleanup")
                            and not row.get("cleanup_error")
                            and row["stdout"]["bytes"] == row["stderr"]["bytes"] == 0
                            for row in report["processes"])
                    and "cleanup_error" not in report,
                    "owned QEMU process inventory or cleanup differs")
            report["source_qemu_payload_outputs_retained"] = True
            if report["passed"]:
                checked(report, CHECKS[-1], qemu_processes=3)
                require([row["name"] for row in report["checks"]] == list(CHECKS),
                        "final finite check inventory differs")
        except Exception as exc:
            report["passed"] = False
            report["retention_error"] = type(exc).__name__ + ": " + str(exc)[:1024]
        emitted = len(report["first_accesses"]) + len(report["last_accesses"])
        report["access_samples"] = {"limit": 16, "emitted": emitted,
                                    "omitted": report["access_count"] - emitted,
                                    "ordering": "owned issue order only"}
        encoded = (json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()
        require(len(encoded) <= REPORT_LIMIT, "128 KiB final pretty report budget exceeded")
        (out / "report.json").write_bytes(encoded)
    summary = {key: report[key] for key in (
        "passed", "access_count", "source_qemu_payload_outputs_retained", "last_access")}
    summary["checks"], summary["qemu_processes"] = len(report["checks"]), len(report["processes"])
    summary.update({key: report[key][:512] for key in
                    ("error", "retention_error", "cleanup_error") if key in report})
    print(json.dumps(summary, sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
