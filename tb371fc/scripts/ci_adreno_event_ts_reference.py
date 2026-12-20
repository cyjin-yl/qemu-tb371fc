#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Qualify ET01 only against pinned public SQE and real producer fixtures.

Reuse the unchanged default-off helper's producer, source, download,
model-only launcher and cleanup functions. Model DMA/IRQ observations do
not qualify physical hardware, a full board, stock Android or macOS.
"""
import argparse
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile

import ci_adreno_native_ring as boundary

ROOT = boundary.ROOT
TEST = ROOT / "tb371fc/tests/test_adreno_a650_event_ts_reference.py"
PROFILE_TEST = ROOT / "tb371fc/tests/test_adreno_event_ts_profile.py"
POLICY_ID = 0x45543031
SCOPE = "ET01 fixed public SQE model DMA and IRQ reference"
QUALIFICATIONS = ("physical_hardware_tested", "full_board_tested",
                  "stock_android_tested", "macos_tested")
PREFIX = ("explicit-ET01-policy-is-enabled", "actual-SMC-selects-CB2",
          "fixed-public-SQE-identity", "fixture-IOVAs-are-the-mapped-ones")
TUPLE = "the-ring-ends-in-a-CACHE_FLUSH_TS-with-IRQ-to-the-fence-page"
SUCCESS = ("the-CP-did-not-fault", "the-whole-ring-was-consumed",
           "the-fence-value-and-nothing-else-was-written",
           "one-timestamp-write-retired-the-one-counted-tuple",
           "only-the-CP_CACHE_FLUSH_TS-interrupt")
ACTIVE = "active-SQE-migration-is-still-refused"
CHECKS = {
    "driver": PREFIX + ("CP-init-hands-over-the-whole-ring", TUPLE) + SUCCESS +
              ("CP_ME_INIT-and-CP_SCRATCH-ran-before-the-fence", ACTIVE),
    "rust": PREFIX + ("rust-fixture-IOVAs-are-the-mapped-ones",
                      "the-first-driver-packet-is-CP_ME_INIT", TUPLE) + SUCCESS +
            ("the-Rust-CP_MEM_WRITE-wrote-the-marker-and-nothing-else",),
    "unmapped": PREFIX + ("CP-init-hands-over-the-whole-ring", TUPLE,
                         "the-CP-stopped-at-the-event-whose-timestamp-write-failed",
                         "a-failed-write-retires-nothing",
                         "nothing-reached-the-unmapped-page",
                         "only-the-DMA-error-interrupt-and-no-fence-interrupt"),
}
PROFILE_CHECKS = (
    "default-off-and-immutable", "ET01-reset-and-immutable",
    "ET01-quiescent-migration", "migration-off-to-ET01-rejected",
    "migration-ET01-to-off-rejected",
)
require, canonical, sha256 = boundary.require, boundary.canonical, boundary.sha256


def validate_result(result, fixtures, case):
    fields = {
        "schema", "passed", "checks", "fixture", "case", "scope", "policy_name",
        "stat_0x2a_policy", "model_fence_completed", "policy_identity",
        "event_ts_reference", "sqe_bytes", "sqe_sha256", "sqe_version",
        "firmware_steps", "firmware_pc", "firmware_instruction", "rptr", "fault_log",
        "cp_interrupt_status", "rbbm_interrupt_status", "irq_asserted",
        "event_ts_writes", "event_ts_pending", "dma_faults", "qemu_exit_code",
        *QUALIFICATIONS,
    }
    require(case in CHECKS, "unknown ET01 case")
    if case == "rust":
        fields.add("rust_fixture")
    if case == "driver":
        fields.update(("active_migration_status", "active_migration_refused"))
    require(type(result) is dict and set(result) == fields, "ET01 result fields differ")
    require(result["schema"] == "tb371fc-public-sqe-et01-case-v1" and
            result["passed"] is True and result["case"] == case and result["scope"] == SCOPE,
            "ET01 case or scope differs")
    require(result["policy_name"] == "ET01" and
            type(result["policy_identity"]) is int and result["policy_identity"] == POLICY_ID and
            result["event_ts_reference"] is True and
            result["stat_0x2a_policy"] == "whole-word-zero-synchronous-model-policy",
            "ET01 explicit policy identity differs")
    require(all(result[name] is False for name in QUALIFICATIONS), "ET01 qualification scope widened")
    require(type(result["qemu_exit_code"]) is int and result["qemu_exit_code"] == 0,
            "ET01 QEMU did not exit cleanly")
    require(type(result["sqe_bytes"]) is int and result["sqe_bytes"] == boundary.FIRMWARE_SIZE and
            result["sqe_sha256"] == boundary.FIRMWARE_SHA256 and
            result["sqe_version"] == hex(boundary.FIRMWARE_VERSION), "ET01 firmware identity differs")
    require(canonical(result["fixture"]) == canonical(fixtures["driver"]["provenance"]),
            "ET01 driver provenance differs")
    if case == "rust":
        require(canonical(result["rust_fixture"]) == canonical(fixtures["rust"]["provenance"]),
                "ET01 Rust provenance differs")
    checks = result["checks"]
    require(type(checks) is list and all(type(c) is dict and
            set(c) == {"name", "passed", "detail"} for c in checks) and
            tuple(c["name"] for c in checks) == CHECKS[case] and
            all(c["passed"] is True for c in checks), "ET01 checks missing, reordered or failed")
    ring = fixtures["driver"]["ring"]
    if case == "rust":
        ring = ring[:9] + fixtures["rust"]["words"]
    for name in ("firmware_steps", "rptr", "event_ts_writes", "event_ts_pending", "dma_faults",
                 "cp_interrupt_status", "rbbm_interrupt_status"):
        require(type(result[name]) is int and result[name] >= 0, "ET01 counter type differs: " + name)
    require(result["firmware_steps"] > 0 and 0 < result["rptr"] <= len(ring) and
            type(result["firmware_pc"]) is str and
            re.fullmatch(r"0x[0-9a-f]+", result["firmware_pc"]) is not None and
            int(result["firmware_pc"], 16) < (boundary.FIRMWARE_SIZE - 4) // 4 and
            type(result["firmware_instruction"]) is str and
            re.fullmatch(r"0x[0-9a-f]{8}", result["firmware_instruction"]) is not None,
            "ET01 observed instruction metadata differs")
    require(result["irq_asserted"] is True, "ET01 expected IRQ was not observed")
    faults = result["fault_log"]
    require(type(faults) is list and all(type(f) is str for f in faults), "ET01 fault record malformed")
    details = {c["name"]: c["detail"] for c in checks}
    expected = {name: None for name in CHECKS[case]}
    expected[PREFIX[0]] = POLICY_ID
    expected[TUPLE] = [hex(word) for word in ring[-5:]]
    if case == "unmapped":
        require(result["model_fence_completed"] is False and
                result["event_ts_writes"] == 0 and result["event_ts_pending"] == 1 and
                result["dma_faults"] == 1 and result["cp_interrupt_status"] == 0x20 and
                result["rbbm_interrupt_status"] == 0x200 and faults and
                faults[-1].endswith("GPU register write fault at DWORD 0x9842"),
                "ET01 DMA failure retired or signalled a fence")
        expected["the-CP-stopped-at-the-event-whose-timestamp-write-failed"] = faults
        expected["a-failed-write-retires-nothing"] = [0, 1]
        expected["only-the-DMA-error-interrupt-and-no-fence-interrupt"] = "0x200"
    else:
        require(result["model_fence_completed"] is True and
                result["rptr"] == len(ring) and result["event_ts_writes"] == 1 and
                result["event_ts_pending"] == 0 and result["dma_faults"] == 0 and
                result["cp_interrupt_status"] == 0 and
                result["rbbm_interrupt_status"] == 0x100000 and faults == [],
                "ET01 successful DMA/retirement/IRQ observations differ")
        page = bytearray([0xa5]) * 0x1000
        require(ring[-2] == 0 and 0x20000 <= ring[-3] <= 0x20ffc,
                "ET01 fixture fence address outside mapped page")
        struct.pack_into("<I", page, ring[-3] - 0x20000, ring[-1])
        expected[SUCCESS[0]] = []
        expected[SUCCESS[1]] = len(ring)
        expected[SUCCESS[2]] = page[:16].hex()
        expected[SUCCESS[3]] = [1, 0]
        expected[SUCCESS[4]] = "0x100000"
        if case == "driver":
            require(result["active_migration_status"] == "failed" and
                    result["active_migration_refused"] is True,
                    "ET01 active SQE migration refusal absent")
            expected["CP_ME_INIT-and-CP_SCRATCH-ran-before-the-fence"] = 1
            expected[ACTIVE] = {"status": "failed", "native_reason_matched": True}
        else:
            marker = struct.pack("<%dI" % len(fixtures["rust"]["marker"]),
                                 *fixtures["rust"]["marker"])
            expected["the-Rust-CP_MEM_WRITE-wrote-the-marker-and-nothing-else"] = \
                (marker + bytes([0xa5]) * (16 - len(marker))).hex()
    require(canonical(details) == canonical(expected), "ET01 successful check details disagree")


def validate_profile(result):
    require(type(result) is dict and set(result) == {
        "schema", "passed", "policy_identity", "checks", "check_count",
        "qemu_sha256", "qemu_sha256_after", "binary_unchanged", "test_sha256",
        *QUALIFICATIONS}, "ET01 profile report fields differ")
    require(result["schema"] == "tb371fc-adreno-et01-profile-v1" and
            result["passed"] is True and type(result["policy_identity"]) is int and
            result["policy_identity"] == POLICY_ID and result["binary_unchanged"] is True and
            result["qemu_sha256"] == result["qemu_sha256_after"] and
            all(result[name] is False for name in QUALIFICATIONS), "ET01 profile scope differs")
    require(all(type(result[name]) is str and re.fullmatch(r"[0-9a-f]{64}", result[name])
                for name in ("qemu_sha256", "qemu_sha256_after", "test_sha256")),
            "ET01 profile identities malformed")
    checks = result["checks"]
    require(type(checks) is list and type(result["check_count"]) is int and
            result["check_count"] == len(PROFILE_CHECKS) and
            tuple(c.get("name") for c in checks if type(c) is dict) == PROFILE_CHECKS and
            len(checks) == len(PROFILE_CHECKS), "ET01 profile checks differ")
    for index, row in enumerate(checks):
        fields = {"name", "passed", "source_exit", "destination_exit",
                  "source_enabled", "destination_enabled", "detail"}
        require(type(row) is dict and set(row) == fields and row["passed"] is True and
                type(row["source_exit"]) is int and row["source_exit"] == 0,
                "ET01 profile process failed")
        wanted = ((False, None, None), (True, None, None), (True, True, 0),
                  (False, True, 1), (True, False, 1))[index]
        require(row["source_enabled"] is wanted[0] and row["destination_enabled"] is wanted[1] and
                (row["destination_exit"] is None if wanted[2] is None else
                 type(row["destination_exit"]) is int and row["destination_exit"] == wanted[2]),
                "ET01 profile direction or exit differs")
        expected_detail = (
            {"default_disabled": True, "immutable": True},
            {"reset_observed": True, "immutable": True},
            {"ram_witness_restored": True, "profile_restored": True},
            {"profile_mismatch_diagnostic": True},
            {"equal_identity_diagnostic": True},
        )[index]
        detail = row["detail"]
        if index >= 2:
            require(type(detail) is dict and type(detail.get("migration_bytes")) is int and
                    detail["migration_bytes"] > 0 and type(detail.get("migration_sha256")) is str and
                    re.fullmatch(r"[0-9a-f]{64}", detail["migration_sha256"]) is not None,
                    "ET01 migration stream identity missing")
            expected_detail.update(migration_bytes=detail["migration_bytes"],
                                   migration_sha256=detail["migration_sha256"])
        require(canonical(detail) == canonical(expected_detail), "ET01 profile detail differs")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    args = parser.parse_args()
    summary = {
        "schema": "tb371fc-public-sqe-et01-ci-v1", "passed": False, "stage": "inputs",
        "policy_name": "ET01", "policy_identity": POLICY_ID,
        "stat_0x2a_policy": "whole-word-zero-synchronous-model-policy",
        "expected_cases": list(CHECKS), "expected_check_counts": {
            case: len(names) for case, names in CHECKS.items()},
        "profile_check_count_expected": len(PROFILE_CHECKS),
        **{name: False for name in QUALIFICATIONS},
    }
    try:
        runner_temp = Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)
        require(runner_temp.is_dir() and not runner_temp.is_relative_to(ROOT),
                "RUNNER_TEMP must be outside the source checkout")
        qemu = args.qemu.resolve(strict=True)
        require(qemu.is_file(), "dedicated ET01 QEMU binary is missing")
        before = sha256(qemu)
        summary["qemu_sha256"], summary["qemu_bytes"] = before, qemu.stat().st_size
        tracked = (TEST, PROFILE_TEST, boundary.GUARD, Path(__file__), Path(boundary.__file__),
                   *(ROOT / "tb371fc/tests" / name for name in (
                       "test_eud_reference.py", "test_ufs_scm_reference.py",
                       "test_ufs_migration.py", "test_ufs_sm8250.py")))
        identities = {str(path.relative_to(ROOT)): sha256(path) for path in tracked}
        summary["source_sha256"] = identities
        head = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"],
                                       text=True, stderr=subprocess.DEVNULL).strip()
        commits = {"source_checkout_head": head, "github_sha": os.environ.get("GITHUB_SHA") or None,
                   "pull_request_head": os.environ.get("TB371FC_CI_PR_HEAD_SHA") or None}
        require(all(value is None or re.fullmatch(r"[0-9a-f]{40}", value)
                    for value in commits.values()), "ET01 source revision metadata malformed")
        summary.update(commits)
        with tempfile.TemporaryDirectory(prefix="tb371fc-et01-", dir=runner_temp) as temporary:
            work = Path(temporary)
            firmware, fixtures, env = boundary.prepare_inputs(work, summary)
            # A fixed source window, not a stopped-PC claim in ET01.
            summary["firmware"]["source_window"] = summary["firmware"].pop("boundary_window")
            launcher = boundary.guarded_launcher(work, qemu)
            launcher_identity = sha256(launcher)
            summary["launcher_sha256"] = launcher_identity
            output, profiles = work / "et01", work / "profile"
            summary["stage"] = "et01-model-cases"
            try:
                code = boundary.run_logged(
                    [sys.executable, "-B", str(TEST), "--qemu", str(launcher),
                     "--sqe", str(firmware), "--out", str(output)],
                    work / "et01.log", env, timeout=150, check=False)
                summary["test_exit_code"] = code
                results = {case: json.loads((output / case / "result.json").read_text())
                           for case in CHECKS}
                require(code == 0, "ET01 public firmware test exited unsuccessfully")
                for case, result in results.items():
                    validate_result(result, fixtures, case)
                summary["stage"] = "et01-profile-cases"
                code = boundary.run_logged(
                    [sys.executable, "-B", str(PROFILE_TEST), "--qemu", str(launcher),
                     "--out", str(profiles)],
                    work / "profile.log", env, timeout=150, check=False)
                summary["profile_test_exit_code"] = code
                profile = json.loads((profiles / "result.json").read_text())
                require(code == 0, "ET01 profile test exited unsuccessfully")
                validate_profile(profile)
                require(profile["qemu_sha256"] == launcher_identity and
                        profile["test_sha256"] == identities[str(PROFILE_TEST.relative_to(ROOT))],
                        "ET01 profile source/launcher identity differs")
            finally:
                summary["qemu_sha256_after"] = sha256(qemu)
                summary["binary_unchanged"] = summary["qemu_sha256_after"] == before
            require(summary["binary_unchanged"] and sha256(firmware) == boundary.FIRMWARE_SHA256 and
                    sha256(launcher) == launcher_identity, "ET01 executable, launcher or firmware changed")
            for case, producer in boundary.PRODUCERS.items():
                pinned = summary["fixtures"][case]
                require(sha256(producer["fixture"]) == pinned["sha256"] and
                        sha256(producer["generator"]) == pinned["generator_sha256"] and
                        sha256(producer["harness"]) == pinned["harness_sha256"],
                        "ET01 producer input changed: " + case)
            require(all(sha256(path) == identities[str(path.relative_to(ROOT))] for path in tracked),
                    "ET01 source or guard changed")
            summary["cases"] = {
                case: {name: result[name] for name in (
                    "model_fence_completed", "qemu_exit_code", "firmware_pc", "firmware_instruction",
                    "firmware_steps", "rptr", "event_ts_writes", "event_ts_pending", "dma_faults",
                    "cp_interrupt_status", "rbbm_interrupt_status", "irq_asserted")} |
                      {"passed": True, "check_count": len(CHECKS[case]),
                       "result_sha256": sha256(output / case / "result.json")}
                for case, result in results.items()}
            summary["profiles"] = profile["checks"]
            summary["profile_result_sha256"] = sha256(profiles / "result.json")
        # TemporaryDirectory cleanup must also succeed before overall pass.
        summary.update(passed=True, stage="complete", case_count=len(results),
                       check_count=sum(len(names) for names in CHECKS.values()),
                       profile_check_count=len(PROFILE_CHECKS))
    except Exception as error:
        summary["error_type"] = type(error).__name__
        if isinstance(error, boundary.GateError):
            summary["error"] = str(error)
    print(json.dumps(summary, sort_keys=True))
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
