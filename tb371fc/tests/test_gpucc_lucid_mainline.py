#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise opt-in GPUCC Lucid STATUS on the actual QEMU ELF.

Reuse the existing GPUCC QTest/QMP transport, Clock observations and migration
helpers. This is a component contract plus stopped TCG admission, not a Linux
probe, GMU startup, GPU execution or physical PLL measurement.
"""
import argparse
import copy
import json
from pathlib import Path
import re
import subprocess
import time
import traceback

from test_gpucc_sm8250 import (
    GpuRig, BASE, PATH, MODE, L, CAL_L, USER, USER_U, USER_U1,
    CONFIG, CONFIG_U, CONFIG_U1, STATUS, OPMODE, ALPHA,
    OUTCTRL, RESET_N, UPDATE, UPDATE_BYPASS, PCAL, ACK, LOCK, PLL_HZ,
    REGISTERS, STATE_PROPERTIES, INPUTS, DIAGNOSTIC, ORDINARY_TESTS,
    EXPECTED_CHECKS as LEGACY_CHECKS, vendor_configure, vendor_enable,
    take_snapshot, restore_snapshot, file_channels, digest, wait_migration,
)

if not __debug__:
    raise SystemExit("Acceptance requires assertions; do not use Python -O.")

TYPE = "qcom-sm8250-gpucc"
DEFAULT_MACHINE = ("tb371fc,gcc-boot-configured=off,ufs-enabled=off,"
                   "rpmh-profile=off,rpmh-boot-configured=off")
HELPER_SHA256 = "b7b63098088e3de2d32c923a343f1d5e5af9da88dc753744848676e204b1cdf6"
PRIMARY_COMMIT = "85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e"
PRIMARY_SOURCES = {
    "drivers/clk/qcom/gpucc-sm8250.c":
        "d51151ae5ac359a24e809fe4aea17b1d7fce55f809e813af52afe6f582a305ee",
    "drivers/clk/qcom/clk-alpha-pll.c":
        "d6936e6e7b6d316ecadd893eb0647465a36dbfa1f978829fc822b0adf33ae85c",
    "drivers/clk/qcom/clk-alpha-pll.h":
        "573fd082007cacc8008b6a8a11d41441a61d5fb66a98afff8e80d15dc9f285c0",
}
CHILDREN = []


def file_identity(path):
    path = Path(path)
    return {"bytes": path.stat().st_size, "sha256": digest(path)}


class MainlineRig(GpuRig):
    """Keep the original transport; additionally verify each owned process exit."""
    def __init__(self, args, directory, *, lucid_status=True, reference=True,
                 incoming=False, accel="qtest", rpmh=False):
        self._closed = False
        self.child = None
        self.expected_exit = 0
        selected = copy.copy(args)
        if rpmh:
            selected.machine = selected.machine.replace(
                "rpmh-profile=off", "rpmh-profile=reference")
        super().__init__(selected, directory, reference=reference, incoming=incoming,
                         accel=accel, lucid_status=lucid_status)
        self._record_child()

    def _record_child(self):
        if self.child is None and getattr(self, "process", None) is not None:
            self.child = {"directory": self.directory.name, "expected_exit": self.expected_exit,
                          "actual_exit": None, "exit_verified": False}
            CHILDREN.append(self.child)

    def close(self):
        if self._closed:
            return
        self._closed = True
        self._record_child()
        process = getattr(self, "process", None)
        try:
            if process is not None and process.poll() is None:
                if hasattr(self, "qmpfile"):
                    try:
                        self.monitor("quit")
                    except (AssertionError, OSError, RuntimeError):
                        pass
                process.wait(timeout=5)
        finally:
            super().close()
            if self.child is not None:
                self.child["expected_exit"] = self.expected_exit
                self.child["actual_exit"] = process.poll()
                self.child["exit_verified"] = (
                    self.child["actual_exit"] == self.expected_exit)
        assert self.child is None or self.child["exit_verified"], self.child


def configure_mainline(r):
    """Literal v6.12.114 Lucid configure, including its warm early return."""
    if r.read(OPMODE) == 1 and r.read(MODE) & OUTCTRL:
        return
    for offset, value in ((L, 0x1a), (CAL_L, 0x44), (ALPHA, 0xaaa),
                          (CONFIG, 0x20485699), (CONFIG_U, 0x2261),
                          (CONFIG_U1, 0x029a699c), (USER_U, 0x805)):
        r.write(offset, value)
    r.write(MODE, r.read(MODE) | UPDATE_BYPASS)
    r.write(MODE, r.read(MODE) & ~OUTCTRL)
    r.write(OPMODE, 0)
    r.write(MODE, r.read(MODE) | RESET_N)


def disable_pll(r):
    r.write(MODE, r.read(MODE) & ~OUTCTRL)
    r.write(USER, r.read(USER) & ~7)
    r.write(OPMODE, 0)
    r.write(MODE, r.read(MODE) | RESET_N)


def enable_pll(r):
    r.write(OPMODE, 1)
    r.step(5000)
    assert r.read(MODE) & LOCK
    r.write(USER, r.read(USER) | 7)
    r.write(MODE, r.read(MODE) | OUTCTRL)


def prepare_mainline(r):
    """The caller's STATUS decision and enable/disable calibration sequence."""
    if r.read(STATUS) & PCAL:
        return False
    enable_pll(r)
    disable_pll(r)
    return True


def cold_status_and_immutable_capability(r):
    assert r.get("enabled-reference") is True
    assert r.get("lucid-status-reference") is True
    assert len(REGISTERS) == 36
    assert r.read(STATUS) == r.read(MODE) == 0
    before = r.snapshot()
    try:
        r.monitor("qom-set", {"path": PATH, "property": "lucid-status-reference",
                              "value": False})
    except AssertionError as error:
        assert "error" in str(error)
    else:
        raise AssertionError("realized Lucid capability was mutable")
    assert r.get("lucid-status-reference") is True
    r.step(100_000)
    assert r.read(STATUS) == 0 and r.snapshot() == before


def cold_prepare_reads_status_then_obeys_lock_deadline(r):
    configure_mainline(r)
    assert r.read(CONFIG_U1) == 0x029a699c
    r.step(100_000)
    assert r.read(STATUS) == 0 and r.read(OPMODE) == 0
    r.write(OPMODE, 1)
    r.step(4999)
    assert r.read(STATUS) == 0 and not r.read(MODE) & LOCK
    assert r.get("pll-lock-pending") is True
    r.step(1)
    assert r.read(STATUS) == PCAL and r.read(MODE) & LOCK
    r.write(USER, 7)
    r.write(MODE, r.read(MODE) | OUTCTRL)
    r.expect_hz("gpu_cc_pll1", PLL_HZ)
    disable_pll(r)
    assert r.read(STATUS) == PCAL and not r.read(MODE) & LOCK
    r.expect_hz("gpu_cc_pll1", 0)


def warm_configure_and_prepare_do_not_restart(r):
    configure_mainline(r)
    enable_pll(r)
    before = r.snapshot()
    configure_mainline(r)
    assert r.snapshot() == before
    assert prepare_mainline(r) is False
    assert r.snapshot() == before
    disable_pll(r)
    before = r.snapshot()
    assert prepare_mainline(r) is False and r.snapshot() == before
    assert r.read(STATUS) == PCAL and not r.get("pll-lock-pending")


def status_readonly_and_neighbor_holes(r):
    configure_mainline(r)
    enable_pll(r)
    before = r.snapshot()
    for value in (0, PCAL, 0xffffffff):
        count = r.diagnostic_count(DIAGNOSTIC)
        r.write(STATUS, value)
        assert r.diagnostic_count(DIAGNOSTIC) == count + 1
        assert r.read(STATUS) == PCAL and r.snapshot() == before
    for offset in (0x134, 0x13c, 0x1060):
        count = r.diagnostic_count(DIAGNOSTIC)
        r.read(offset)
        r.write(offset, 0)
        assert r.diagnostic_count(DIAGNOSTIC) == count + 2
        assert r.snapshot() == before
    # Preserve the original MemoryRegionOps width/alignment contract. QTest
    # unaligned requests are decomposed by the existing physical-memory core.
    operations = (
        (f"readb {BASE + STATUS:#x}", [("read", 0x30, 1)]),
        (f"readw {BASE + STATUS:#x}", [("read", 0x30, 2)]),
        (f"writeb {BASE + STATUS:#x} 0", [("write", 0x30, 1)]),
        (f"writel {BASE + STATUS + 1:#x} 0",
         [("write", 0x31, 1), ("write", 0x32, 2), ("write", 0x34, 1)]),
    )
    for command, chunks in operations:
        old = r.log_path.read_text(errors="replace")
        r.command(command)
        assert r.snapshot() == before and r.read(STATUS) == PCAL
        tail = r.log_path.read_text(errors="replace")[len(old):]
        matches = re.findall(
            r"Invalid (read|write) at addr 0x([0-9a-fA-F]+), size ([0-9]+), "
            r"region '([^']+)', reason: ([^\n]+)", tail)
        actual = [(kind, int(address, 16), int(size), region, reason)
                  for kind, address, size, region, reason in matches]
        assert actual == [(kind, address, size, "gpucc-100",
                           "invalid size (min:4 max:4)")
                          for kind, address, size in chunks], (command, actual)


def wrong_recipe_or_multiplier_cannot_calibrate(r):
    for high1, multiplier in ((0x329a699c, 0x1a), (0x029a699d, 0x1a),
                              (0x029a699c, 0), (0x029a699c, 1)):
        r.reset()
        configure_mainline(r)
        r.write(CONFIG_U1, high1)
        r.write(L, multiplier)
        r.write(OPMODE, 1)
        r.step(100_000)
        assert r.read(STATUS) == 0
        assert not r.read(MODE) & (LOCK | PCAL | ACK)
        r.expect_hz("gpu_cc_pll1", 0)


def cold_missing_xo_cannot_calibrate(r):
    # Board RPMh reference has no boot vote. Observe its real connected Clock;
    # do not override the protected GPUCC input with a QTest scalar setter.
    r.expect_hz("xo", 0)
    configure_mainline(r)
    r.write(OPMODE, 1)
    r.step(100_000)
    assert r.read(STATUS) == 0 and not r.read(MODE) & (LOCK | PCAL)
    assert r.get("pll-lock-pending") is False
    r.expect_hz("gpu_cc_pll1", 0)


def reset_n_and_system_reset_clear_status(r):
    configure_mainline(r)
    assert prepare_mainline(r) is True
    assert r.read(STATUS) == PCAL
    r.write(MODE, r.read(MODE) & ~RESET_N)
    assert r.read(STATUS) == 0 and not r.get("pll-calibrated")
    # Leave standby explicit before a new configure; never reuse a running
    # PLL and accidentally take the driver's warm early return.
    disable_pll(r)
    configure_mainline(r)
    r.write(OPMODE, 1)
    r.step(2000)
    assert r.get("pll-lock-pending") is True and r.read(STATUS) == 0
    r.reset()
    r.step(100_000)
    assert r.read(STATUS) == r.read(MODE) == 0
    assert r.get("pll-lock-pending") is False


def update_retains_calibration_but_not_early_lock(r):
    configure_mainline(r)
    enable_pll(r)
    r.write(L, 31)
    r.write(ALPHA, 0x4000)
    r.write(MODE, r.read(MODE) | UPDATE)
    r.step(999)
    assert r.read(STATUS) == PCAL and not r.read(MODE) & ACK
    r.step(1)
    assert r.read(STATUS) == PCAL and r.read(MODE) & ACK
    assert not r.read(MODE) & LOCK
    r.write(MODE, r.read(MODE) & ~UPDATE)
    r.step(4999)
    assert not r.read(MODE) & LOCK and r.read(STATUS) == PCAL
    r.step(1)
    assert r.read(MODE) & LOCK and r.read(STATUS) == PCAL
    r.expect_hz("gpu_cc_pll1", 600_000_000)


def legacy_vendor_profile_keeps_status_hole(r):
    assert r.get("lucid-status-reference") is False
    vendor_configure(r)
    vendor_enable(r)
    before = r.snapshot()
    count = r.diagnostic_count(DIAGNOSTIC)
    r.read(STATUS)
    r.write(STATUS, PCAL)
    assert r.diagnostic_count(DIAGNOSTIC) == count + 2
    assert r.snapshot() == before and r.read(MODE) & PCAL


def default_profile_keeps_status_hole(r):
    assert r.get("enabled-reference") is False
    assert r.get("lucid-status-reference") is False
    before = {name: r.get(name) for name in STATE_PROPERTIES}
    count = r.diagnostic_count(DIAGNOSTIC)
    r.read(STATUS)
    r.write(STATUS, PCAL)
    assert r.diagnostic_count(DIAGNOSTIC) == count + 2
    assert {name: r.get(name) for name in STATE_PROPERTIES} == before
    assert not any(before.values())


def stopped_tcg_has_no_fixture_injection(r):
    assert r.monitor("query-status")["running"] is False
    assert r.get("lucid-status-reference") is True
    assert r.get("enabled-reference") is True
    names = {item["name"] for item in r.monitor("qom-list", {"path": PATH})}
    assert not any(name.startswith("qtest-") for name in names)
    assert {name: r.get(name) for name in STATE_PROPERTIES} == {
        name: (False if name in STATE_PROPERTIES[:6] else 0)
        for name in STATE_PROPERTIES}
    assert r.monitor("query-status")["running"] is False


ORDINARY = [(test, {}) for test in (
    cold_status_and_immutable_capability,
    cold_prepare_reads_status_then_obeys_lock_deadline,
    warm_configure_and_prepare_do_not_restart,
    status_readonly_and_neighbor_holes,
    wrong_recipe_or_multiplier_cannot_calibrate,
    reset_n_and_system_reset_clear_status,
    update_retains_calibration_but_not_early_lock,
)] + [
    (cold_missing_xo_cannot_calibrate, {"rpmh": True}),
    (legacy_vendor_profile_keeps_status_hole, {"lucid_status": False}),
    (default_profile_keeps_status_hole, {"lucid_status": False, "reference": None}),
    (stopped_tcg_has_no_fixture_injection, {"accel": "tcg"}),
]


def invalid_realize_requires_reference(args, out):
    directory = out / "invalid-capability"
    directory.mkdir()
    command = [args.qemu, "-machine", args.machine, "-accel", "qtest",
               "-m", "128M", "-display", "none", "-monitor", "none",
               "-serial", "null", "-S", "-global", TYPE + ".lucid-status-reference=on"]
    (directory / "command.json").write_text(json.dumps(command, indent=2) + "\n")
    result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True,
                            timeout=15, check=False)
    (directory / "qemu.stderr").write_bytes(result.stderr)
    child = {"directory": directory.name, "expected_exit": 1,
             "actual_exit": result.returncode, "exit_verified": result.returncode == 1}
    CHILDREN.append(child)
    assert child["exit_verified"]
    assert b"lucid-status-reference requires enabled-reference" in result.stderr


def migration_checks(args, out, report):
    rigs = []
    streams = {}

    def new(name, **options):
        rig = MainlineRig(args, out / name, **options)
        rigs.append(rig)
        return rig

    def save(name, source, profile, witness):
        status = source.read(STATUS) if profile == 2 else None
        if profile:
            before, sent = take_snapshot(source, out / (name + ".migration"), witness)
        else:
            source.raw_write(0x80010000, witness)
            source.monitor("stop")
            assert source.monitor("query-status")["running"] is False
            before = None
            source.monitor("migrate", file_channels(out / (name + ".migration")))
            sent = wait_migration(source)
            assert sent["status"] == "completed"
            assert source.monitor("query-status")["status"] == "postmigrate"
        path = out / (name + ".migration")
        item = {"name": name, "path": path.name, "profile": profile,
                "source_status": sent["status"], "source_virtual_ns": source.last_clock,
                "status_word": status, "identity": file_identity(path)}
        assert item["identity"]["bytes"] > 0
        report["actual_stream_files"].append(item)
        streams[name] = (path, before, sent, source.last_clock, witness, status)
        return streams[name]

    def restore(name, source_record, target):
        path, before, sent, clock, witness, status = source_record
        got = restore_snapshot(target, path, clock, before, witness)
        assert target.get("lucid-status-reference") is True
        assert target.read(STATUS) == status
        report["migrations"].append({"name": name, "source_status": sent["status"],
                                      "target_status": got["status"],
                                      "stream": path.name, "profile": 2,
                                      "status_word_after_restore": status,
                                      "source_virtual_ns": clock,
                                      "destination_clock_set_ns": clock,
                                      "pure_state_and_outputs_matched_before_mmio": True})

    def check(name):
        report["checks"].append({"name": name, "passed": True})

    def reject(name, source_record, source_profile, target_profile):
        path, _before, sent, clock, _witness, _status = source_record
        target = new(name, incoming=True, reference=target_profile != 0,
                     lucid_status=target_profile == 2)
        try:
            target.command(f"clock_set {clock}")
            assert target.get("enabled-reference") is (target_profile != 0)
            assert target.get("lucid-status-reference") is (target_profile == 2)
            assert target.process.poll() is None
            target.expected_exit = 1
            command_error = None
            try:
                target.monitor("migrate-incoming", file_channels(path))
            except (AssertionError, OSError, RuntimeError) as error:
                command_error = str(error)[:1024]
            code = target.process.wait(timeout=20)
            stderr = target.log_path.read_text(errors="replace")
            mismatch = f"{target_profile:x} != {source_profile:x}"
            assert code == 1 and TYPE in stderr and mismatch in stderr
            assert "load of migration failed" in stderr
            assert "error while loading state" in stderr
            report["rejected_migrations"].append({
                "name": name, "source_profile": source_profile,
                "target_profile": target_profile, "source_status": sent["status"],
                "destination_exit": code, "profile_mismatch": mismatch,
                "specific_load_failure_observed": True, "stream": path.name,
                "actual_source_stream": True, "stream_relabelled": False,
                "command_error": command_error})
        finally:
            target.close()
        check(name)

    try:
        cold = new("cold-source")
        cold.step(20_000)
        cold_saved = save("cold", cold, 2, 0x47504c30)
        target = new("cold-target", incoming=True)
        # An incoming target with deliberately warm state must really be
        # overwritten by the cold source, not merely start with matching zeros.
        configure_mainline(target)
        enable_pll(target)
        disable_pll(target)
        assert target.read(STATUS) == PCAL
        target.write(L, 0x27)
        restore("cold_restores_over_warm_destination", cold_saved, target)
        assert target.read(STATUS) == 0 and not target.get("pll-lock-pending")
        target.monitor("cont")
        target.step(20_000)
        assert target.read(STATUS) == 0
        target.close()
        cold.close()
        check("cold_migration_restores_calibration_and_remains_cold")

        warm = new("warm-source")
        configure_mainline(warm)
        assert prepare_mainline(warm) is True
        warm.step(15_000)
        warm_saved = save("warm", warm, 2, 0x47504c31)
        target = new("warm-target", incoming=True)
        restore("warm_standby_calibration_restores", warm_saved, target)
        before = target.snapshot()
        assert prepare_mainline(target) is False and target.snapshot() == before
        target.monitor("cont")
        target.step(20_000)
        assert target.read(STATUS) == PCAL and not target.get("pll-lock-pending")
        target.close()
        warm.close()
        check("warm_migration_preserves_prepare_early_return")

        pending = new("pending-lock-source")
        configure_mainline(pending)
        enable_pll(pending)
        # Leave RUN/OUTCTRL before clearing RESET_N and configuring again.
        disable_pll(pending)
        pending.write(MODE, pending.read(MODE) & ~RESET_N)
        configure_mainline(pending)
        pending.write(OPMODE, 1)
        pending.step(2000)
        assert pending.read(STATUS) == 0 and pending.get("pll-lock-pending")
        pending_saved = save("pending-lock", pending, 2, 0x47504c32)
        target = new("pending-lock-target", incoming=True)
        restore("pending_lock_restores_absolute_deadline", pending_saved, target)
        assert target.get("pll-lock-pending") is True
        target.monitor("cont")
        target.step(2999)
        assert target.read(STATUS) == 0 and not target.read(MODE) & LOCK
        target.step(1)
        assert target.read(STATUS) == PCAL and target.read(MODE) & LOCK
        target.close()
        pending.close()
        check("pending_lock_migration_keeps_remaining_3000ns")

        latch = new("pending-latch-source")
        configure_mainline(latch)
        enable_pll(latch)
        latch.write(L, 31)
        latch.write(ALPHA, 0x4000)
        latch.write(MODE, latch.read(MODE) | UPDATE)
        latch.step(400)
        assert latch.read(STATUS) == PCAL and latch.get("pll-latch-pending")
        assert not latch.read(MODE) & ACK
        latch_saved = save("pending-latch", latch, 2, 0x47504c33)
        target = new("pending-latch-target", incoming=True)
        restore("pending_latch_keeps_existing_calibration", latch_saved, target)
        assert target.get("pll-latch-pending") is True
        target.monitor("cont")
        target.step(599)
        assert target.read(STATUS) == PCAL and not target.read(MODE) & ACK
        target.step(1)
        assert target.read(STATUS) == PCAL and target.read(MODE) & ACK
        assert not target.read(MODE) & LOCK
        target.write(MODE, target.read(MODE) & ~UPDATE)
        target.step(4999)
        assert not target.read(MODE) & LOCK
        target.step(1)
        assert target.read(STATUS) == PCAL and target.read(MODE) & LOCK
        target.expect_hz("gpu_cc_pll1", 600_000_000)
        target.close()
        latch.close()
        check("pending_latch_migration_keeps_600ns_then_5000ns")

        reject("profile2_to_profile1_rejected", cold_saved, 2, 1)
        reject("profile2_to_profile0_rejected", cold_saved, 2, 0)
        legacy = new("legacy-source", lucid_status=False)
        vendor_configure(legacy)
        vendor_enable(legacy)
        legacy_saved = save("legacy", legacy, 1, 0x47504c34)
        legacy.close()
        reject("profile1_to_profile2_rejected", legacy_saved, 1, 2)
        disabled = new("disabled-source", reference=False, lucid_status=False)
        assert not any(disabled.get(name) for name in STATE_PROPERTIES)
        disabled_saved = save("disabled", disabled, 0, 0x47504c35)
        disabled.close()
        reject("profile0_to_profile2_rejected", disabled_saved, 0, 2)

        for item in report["actual_stream_files"]:
            assert file_identity(out / item["path"]) == item["identity"]
            item["retained_unchanged"] = True
    finally:
        errors = []
        for rig in reversed(rigs):
            try:
                rig.close()
            except BaseException as error:
                errors.append(str(error))
        if errors:
            raise AssertionError({"owned_child_cleanup_errors": errors})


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
    helper = Path(__file__).with_name("test_gpucc_sm8250.py")
    assert digest(helper) == HELPER_SHA256
    assert LEGACY_CHECKS == 30 and len(ORDINARY_TESTS) == 21
    start = time.monotonic()
    report = {
        "schema": "tb371fc-gpucc-lucid-status-v1",
        "suite": "gpucc-mainline-lucid-status",
        "qemu_elf_before": file_identity(qemu), "qemu_elf_after": None,
        "binary_unchanged": False, "script_sha256": digest(__file__),
        "gpucc_helper_sha256": digest(helper),
        "primary_source_commit": PRIMARY_COMMIT, "primary_sources_sha256": PRIMARY_SOURCES,
        "primary_sources_downloaded_by_test": False,
        "expected_checks": 20, "expected_owned_children": 26,
        "expected_exit_zero": 21, "expected_exit_one": 5,
        "expected_completed_migrations": 4, "expected_rejected_migrations": 4,
        "expected_unmodified_streams": 6, "vmstate_version": 1,
        "stored_register_count": 36, "sparse_window_count": 7,
        "mainline_status_word_count": 1, "mainline_profile": 2,
        "mainline_enabled_by_default": False,
        "guest_cpu_executed": False, "native_kernel_probe_observed": False,
        "physical_hardware_tested": False, "analog_pll_behavior_modeled": False,
        "gpu_execution_observed": False, "gmu_firmware_executed": False,
        "android_boot_passed": False, "clock_parent_closure_qualified": False,
        "scope": "Actual QTest MMIO/Clock/migration and stopped TCG admission only; "
                 "the existing virtual delays are not measured silicon timing",
        "checks": [], "migrations": [], "rejected_migrations": [],
        "actual_stream_files": [], "owned_children": CHILDREN, "passed": False,
    }
    try:
        assert len(ORDINARY) == 11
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
            len(report["checks"]) == len({r["name"] for r in report["checks"]}) == 20 and
            all(r["passed"] is True for r in report["checks"]) and
            len(report["migrations"]) == 4 and
            all(r["source_status"] == r["target_status"] == "completed" and
                r["pure_state_and_outputs_matched_before_mmio"] is True
                for r in report["migrations"]) and
            len(report["rejected_migrations"]) == 4 and
            all(r["destination_exit"] == 1 and r["specific_load_failure_observed"] is True
                for r in report["rejected_migrations"]) and
            len(report["actual_stream_files"]) == 6 and
            all(r["retained_unchanged"] is True for r in report["actual_stream_files"]) and
            len(CHILDREN) == 26 and all(c["exit_verified"] is True for c in CHILDREN) and
            sum(c["actual_exit"] == 0 for c in CHILDREN) == 21 and
            sum(c["actual_exit"] == 1 for c in CHILDREN) == 5 and
            report["binary_unchanged"] and digest(helper) == HELPER_SHA256)
    except BaseException as error:
        report["error"], report["traceback"] = str(error), traceback.format_exc()
        report["qemu_elf_after"] = file_identity(qemu)
        report["binary_unchanged"] = report["qemu_elf_after"] == report["qemu_elf_before"]
    report["duration_seconds"] = round(time.monotonic() - start, 6)
    (out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
