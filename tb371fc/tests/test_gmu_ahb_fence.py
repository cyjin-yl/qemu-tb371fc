#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the two source-backed GMU AHB range words in the existing ALLOW mode.

No firmware input, CPU execution, HFI request, non-ALLOW fence or physical-device
observation is involved.  The existing LM migration runner owns QMP/QTest and
bounded child cleanup; this suite adds real range-register and migration checks.
"""
import argparse
import hashlib
import json
from pathlib import Path
import stat
import subprocess
import time
import traceback

from test_gmu_core_fw_start import sha256_argument
from test_gmu_lm_migration import Rig, transfer


SCHEMA = "tb371fc-gmu-ahb-fence-v1"
CHECKS = (
    "explicit_reset_unconfigured_allow",
    "vendor_range_exact_readback_no_completion",
    "mainline_range_exact_readback_no_completion",
    "allow_commit_and_status_clear_unchanged",
    "unsupported_writes_preserve_functional_state",
    "reset_clears_range_without_firmware_release",
    "mainline_range_migrates_without_replay",
    "mainline_restored_state_rejects_invalid_writes",
    "vendor_range_migrates_without_replay",
    "vendor_restored_state_rejects_invalid_writes",
)
CHILDREN = ("mainline-source", "mainline-target", "vendor-source", "vendor-target")
SCOPE = {
    "firmware_loaded": False,
    "gmu_firmware_executed": False,
    "non_allow_fence_modes_implemented": False,
    "address_range_units_measured": False,
    "native_linux_gmu_started": False,
    "physical_hardware_tested": False,
    "full_board_verified": False,
    "macos_verified": False,
    "legacy_binary_migration_tested": False,
}
HELPERS = {
    "test_gmu_lm_migration.py":
        "d5bc54f89d1ff709f40fefd2762fa2a50f9a5acdb48a9400e4d032d66ed023e0",
    "test_gmu_core_fw_start.py":
        "02ee7505d88b52feead11c42da437c7903caf57324ce32ac88eaf597dfdf15f1",
}
# Independently derived from the fixed driver expressions in the documentation.
VENDOR_RANGE = (1 << 31) | ((0xA << 2) << 18) | 0x8A0
MAINLINE_RANGE = (1 << 31) | (0xA << 18) | 0xA0
A7XX_RANGE = (1 << 31) | (0x32 << 18) | 0x8A0
GPU_BASE = 0x03D00000
CTRL, RANGE0, RANGE1, STATUS, CLEAR = range(0x23B10, 0x23B15)
REGISTERS = {
    "ctrl": CTRL,
    "range0": RANGE0,
    "status": STATUS,
    "cm3_sysreset": 0x1F800,
    "cm3_cfg": 0x1F82D,
    "fw_init_result": 0x1F81C,
    "hfi_ctrl_status": 0x1F980,
    "gmu_to_host_info": 0x1F992,
    "host_to_gmu_raw": 0x1F996,
    "ao_host_irq_status": 0x23B05,
}
ACTIVITY = ("reset-releases", "firmware-status-writes", "cache-commands")
DIAGNOSTICS = ("unknown-reads", "unknown-writes")


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def file_identity(path):
    path = Path(path)
    before = path.stat()
    require(stat.S_ISREG(before.st_mode), "expected a regular file: " + str(path))
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    after = path.stat()
    stable = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
    require(all(getattr(before, key) == getattr(after, key) for key in stable),
            "file changed while reading: " + str(path))
    return {"bytes": after.st_size, "sha256": digest.hexdigest(),
            "device": after.st_dev, "inode": after.st_ino,
            "mtime_ns": after.st_mtime_ns, "ctime_ns": after.st_ctime_ns}


class FenceRig(Rig):
    def read_reg(self, reg):
        return int(self.query(f"readl {GPU_BASE + reg * 4:#x}")[0], 0)

    def write_reg(self, reg, value):
        self.query(f"writel {GPU_BASE + reg * 4:#x} {value:#x}")

    def counter(self, name):
        value = self.qmp.call("qom-get", {"path": "/machine/gmu", "property": name})
        require(type(value) is int and value >= 0, "invalid GMU counter: " + name)
        return value

    def snapshot(self):
        return {
            "functional": {
                "registers": {name: self.read_reg(reg) for name, reg in REGISTERS.items()},
                "activity": {name: self.counter(name) for name in ACTIVITY},
            },
            "diagnostics": {name: self.counter(name) for name in DIAGNOSTICS},
        }


def written_range(rig, value):
    before = rig.snapshot()
    trace_start = len(rig.trace())
    rig.write_reg(RANGE0, value)
    after = rig.snapshot()
    expected = json.loads(json.dumps(before))
    expected["functional"]["registers"]["range0"] = value
    require(after == expected, "range write changed more than the stored configuration")
    require("unsupported host" not in rig.trace()[trace_start:],
            "supported range write was rejected")
    return {"value": value, "before": before, "after": after}


def rejected_writes(rig):
    # Zero remains the explicit unconfigured reset state, not an accepted
    # range-write command.  The A7xx expression is not an A650 configuration.
    commands = (
        (RANGE0, 0), (RANGE0, MAINLINE_RANGE ^ 1),
        (RANGE0, VENDOR_RANGE ^ 1), (RANGE0, A7XX_RANGE),
        (CTRL, 1), (CTRL, 2), (RANGE1, 0), (STATUS, 0), (CLEAR, 0x20),
    )
    observations = []
    for reg, value in commands:
        before = rig.snapshot()
        trace_start = len(rig.trace())
        rig.write_reg(reg, value)
        after = rig.snapshot()
        expected = json.loads(json.dumps(before))
        expected["diagnostics"]["unknown-writes"] += 1
        require(after == expected, "unsupported write changed functional state")
        literal = (f"tb371fc-gmu: unsupported host write reg={reg:#x} "
                   f"host={GPU_BASE + reg * 4:#x} value={value:#x} ")
        require(literal in rig.trace()[trace_start:],
                "missing register-specific rejection diagnostic")
        observations.append({"reg": reg, "value": value, "state_unchanged": True,
                             "unknown_writes": after["diagnostics"]["unknown-writes"]})
    return observations


def record_check(report, name, detail):
    require(len(report["checks"]) < len(CHECKS)
            and name == CHECKS[len(report["checks"])], "check order changed")
    report["checks"].append({"name": name, "passed": True, "detail": detail})


def close_owned(record):
    """Use only this suite's Popen object; always reap before retaining files."""
    if record.get("closed"):
        return
    record["closed"] = True
    rig = record["rig"]
    errors = []
    proc = getattr(rig, "proc", None)
    normal_quit_exit0 = False
    if proc is None or proc.poll() is not None:
        errors.append("owned child absent or exited before its explicit quit")
    else:
        try:
            rig.qmp.call("quit")
            proc.wait(timeout=5)
            normal_quit_exit0 = proc.returncode == 0
        except BaseException as error:
            errors.append(repr(error))
    record["normal_quit_exit0"] = normal_quit_exit0
    try:
        # Reuse the existing bounded cleanup even when explicit quit failed.
        # Its terminate/kill fallback cannot satisfy normal_quit_exit0.
        Rig.close(rig)
    except BaseException as error:
        errors.append(repr(error))
    # A failed inherited cleanup must still leave no live owned process.
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
        except BaseException as error:
            errors.append(repr(error))
    if proc is not None:
        try:
            proc.wait(timeout=1)
        except BaseException as error:
            errors.append(repr(error))
    for name in ("qfile", "stderr"):
        handle = getattr(rig, name, None)
        if handle is not None:
            try:
                handle.close()
            except BaseException as error:
                errors.append(repr(error))
    for sock in getattr(rig, "sockets", []):
        try:
            sock.close()
        except BaseException as error:
            errors.append(repr(error))
    record["qemu_exit"] = None if proc is None else proc.returncode
    record["cleanup_errors"] = errors
    record["command"] = getattr(rig, "command", [])
    record["retained_files"] = {}
    directory = record["directory"]
    for name in ("stderr.log", "trace.log", "qmp.json"):
        path = directory / name
        if path.is_file():
            record["retained_files"][name] = file_identity(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", required=True, help="actual built QEMU ELF, not a launcher")
    parser.add_argument("--qemu-sha256", required=True, type=sha256_argument)
    parser.add_argument("--out", required=True, help="new output directory")
    args = parser.parse_args()
    # Imported legacy transport/migration helpers use assert; never erase them.
    if not __debug__:
        parser.error("this QTest suite requires Python assertions (no -O)")
    binary = Path(args.qemu).resolve(strict=True)
    output = Path(args.out).resolve()
    if len(str(output / "mainline-target" / "qtest.sock").encode()) >= 104:
        parser.error("output path too long for Unix sockets")
    initial_elf = file_identity(binary)
    require(initial_elf["sha256"] == args.qemu_sha256, "QEMU SHA256 mismatch")
    here = Path(__file__).resolve().parent
    source_paths = {name: here / name for name in HELPERS}
    source_paths[Path(__file__).name] = Path(__file__).resolve()
    source_before = {name: file_identity(path) for name, path in source_paths.items()}
    for name, expected in HELPERS.items():
        require(source_before[name]["sha256"] == expected, "helper source identity mismatch: " + name)
    output.mkdir(parents=True, exist_ok=False)
    report = {"schema": SCHEMA, "passed": False, "scope": dict(SCOPE),
              "checks": [], "children": [], "migrations": [],
              "qemu_elf": initial_elf, "source_files": source_before,
              "retained_inputs_verified": False, "retained_files_verified": False}
    owned = []

    def create(name, incoming=False):
        require(name == CHILDREN[len(owned)], "child order changed")
        # Retain ownership even if the inherited constructor fails midway.
        rig = FenceRig.__new__(FenceRig)
        record = {"name": name, "directory": output / name, "rig": rig}
        owned.append(record)
        FenceRig.__init__(rig, binary, record["directory"], incoming=incoming)
        return rig

    try:
        for label, value, alternate in (
                ("mainline", MAINLINE_RANGE, VENDOR_RANGE),
                ("vendor", VENDOR_RANGE, MAINLINE_RANGE)):
            source = create(label + "-source")
            target = create(label + "-target", incoming=True)
            try:
                if label == "mainline":
                    initial = source.snapshot()
                    expected_registers = dict.fromkeys(REGISTERS, 0)
                    expected_registers.update({"cm3_sysreset": 1, "cm3_cfg": 0x4052})
                    require(initial["functional"]["registers"] == expected_registers
                            and all(x == 0 for x in initial["functional"]["activity"].values())
                            and all(x == 0 for x in initial["diagnostics"].values()),
                            "unexpected explicit model initial state")
                    record_check(report, CHECKS[0], initial)
                    record_check(report, CHECKS[1], written_range(source, VENDOR_RANGE))
                    record_check(report, CHECKS[2], written_range(source, MAINLINE_RANGE))
                    before_allow = source.snapshot()
                    source.write_reg(CTRL, 0)
                    committed = source.snapshot()
                    expected = json.loads(json.dumps(before_allow))
                    expected["functional"]["registers"]["status"] |= 0x10
                    require(committed == expected, "ALLOW mode commitment changed")
                    source.write_reg(CLEAR, 0x10)
                    cleared = source.snapshot()
                    require(cleared == before_allow, "existing STATUS clear changed")
                    record_check(report, CHECKS[3],
                                 {"before": before_allow, "committed": committed, "cleared": cleared})
                    record_check(report, CHECKS[4], rejected_writes(source))
                    before_reset = source.snapshot()
                    require(before_reset["functional"]["registers"]["range0"] == MAINLINE_RANGE,
                            "reset precondition is already cleared")
                    source.qmp.call("system_reset")
                    deadline = time.monotonic() + 3
                    while source.read_reg(RANGE0) != 0:
                        require(time.monotonic() < deadline, "reset did not clear the written range")
                        time.sleep(0.01)
                    after_reset = source.snapshot()
                    expected = json.loads(json.dumps(before_reset))
                    expected["functional"]["registers"] = expected_registers
                    require(after_reset == expected, "reset altered the established model contract")
                    record_check(report, CHECKS[5], {"before": before_reset, "after": after_reset})
                written_range(source, value)
                # Mainline transfers an already-committed ALLOW bit; vendor
                # transfers a clear bit. A restore must preserve both, not
                # replay a CTRL write to manufacture status.
                if label == "mainline":
                    source.write_reg(CTRL, 0)
                written_range(target, alternate)
                if label == "vendor":
                    target.write_reg(CTRL, 0)
                before = source.snapshot()
                primed = target.snapshot()
                require(primed["functional"]["registers"]["range0"] != value
                        and primed["functional"]["registers"]["status"]
                        != before["functional"]["registers"]["status"],
                        "migration target was not observably different")
                migration_directory = output / (label + "-migration")
                migration_directory.mkdir()
                migrated = transfer(source, target, migration_directory)
                after = target.snapshot()
                require(after == before, "migration changed range, status or activity/counters")
                require(all(x == 0 for x in after["functional"]["activity"].values()),
                        "migration released firmware or replayed an operation")
                require(source.qmp.call("query-status")["running"] is False
                        and target.qmp.call("query-status")["running"] is False,
                        "component migration unexpectedly ran a CPU")
                migration = {"name": label, "status": migrated.get("status"),
                             "source": label + "-source", "target": label + "-target",
                             "range0": value, "before": before, "target_primed": primed, "after": after}
                require(migration["status"] == "completed", "migration did not complete")
                report["migrations"].append(migration)
                record_check(report, label + "_range_migrates_without_replay", migration)
                record_check(report, label + "_restored_state_rejects_invalid_writes",
                             rejected_writes(target))
            finally:
                # Only the two children just created belong to this pair.
                for record in owned[-2:]:
                    close_owned(record)
        require([x["name"] for x in report["checks"]] == list(CHECKS), "incomplete check inventory")
        require([x["name"] for x in owned] == list(CHILDREN), "incomplete child inventory")
        require(len(report["migrations"]) == 2, "incomplete migration inventory")
    except BaseException as error:
        report["error"] = repr(error)
        traceback.print_exc()
    finally:
        for record in owned:
            try:
                close_owned(record)
            except BaseException as error:
                report.setdefault("cleanup_errors", []).append(repr(error))
        report["children"] = [
            {key: value for key, value in record.items() if key not in ("rig", "directory", "closed")}
            for record in owned
        ]
        report["check_count"] = len(report["checks"])
        report["child_count"] = len(owned)
        report["migration_count"] = len(report["migrations"])
        try:
            report["qemu_elf_after"] = file_identity(binary)
            report["source_files_after"] = {name: file_identity(path) for name, path in source_paths.items()}
            require(report["qemu_elf_after"] == initial_elf
                    and report["source_files_after"] == source_before, "inputs changed during QTest")
            report["retained_inputs_verified"] = True
            for record in owned:
                require(record.get("normal_quit_exit0") is True
                        and record.get("qemu_exit") == 0 and not record.get("cleanup_errors"),
                        "owned child did not complete explicit quit/exit0: " + record["name"])
                files = record.get("retained_files", {})
                require(set(files) == {"stderr.log", "trace.log", "qmp.json"}, "missing child evidence")
                for name, identity in files.items():
                    require(file_identity(record["directory"] / name) == identity,
                            "retained child file changed: " + name)
            require(len(owned) == 4, "not all children were created")
            report["retained_files_verified"] = True
            report["passed"] = ("error" not in report and not report.get("cleanup_errors")
                                and report["check_count"] == len(CHECKS)
                                and report["migration_count"] == 2)
        except BaseException as error:
            report.setdefault("retention_errors", []).append(repr(error))
            report["passed"] = False
        serialized = json.dumps(report, sort_keys=True, indent=2) + "\n"
        require(len(serialized.encode()) <= 256 * 1024, "component report exceeds 256 KiB")
        (output / "result.json").write_text(serialized, encoding="utf-8")
    print(json.dumps({"schema": SCHEMA, "passed": report["passed"],
                      "checks": report["check_count"], "children": report["child_count"],
                      "migrations": report["migration_count"], "scope": dict(SCOPE)}, sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
