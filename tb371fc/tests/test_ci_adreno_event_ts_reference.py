#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Authored finite-result fixtures for the real ET01 judges.

These unit fixtures never execute QEMU, a producer or firmware. They test
rejection of internally inconsistent reports, not GPU qualification.
"""
import copy
import json
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ci_adreno_event_ts_reference as gate


def fixtures():
    return {name: json.loads(spec["fixture"].read_text())
            for name, spec in gate.boundary.PRODUCERS.items()}


def authored_result(inputs, case):
    ring = inputs["driver"]["ring"]
    if case == "rust":
        ring = ring[:9] + inputs["rust"]["words"]
    failed_write = case == "unmapped"
    faults = ["adreno-a650: CP fault: GPU register write fault at DWORD 0x9842"] if failed_write else []
    result = {
        "schema": "tb371fc-public-sqe-et01-case-v1", "passed": True, "case": case,
        "scope": gate.SCOPE, "policy_name": "ET01", "policy_identity": gate.POLICY_ID,
        "event_ts_reference": True, "stat_0x2a_policy": "whole-word-zero-synchronous-model-policy",
        "model_fence_completed": not failed_write,
        "fixture": copy.deepcopy(inputs["driver"]["provenance"]),
        "sqe_bytes": gate.boundary.FIRMWARE_SIZE, "sqe_sha256": gate.boundary.FIRMWARE_SHA256,
        "sqe_version": hex(gate.boundary.FIRMWARE_VERSION),
        # Authored metadata, deliberately not a claimed observed completion PC.
        "firmware_steps": 100, "firmware_pc": "0x1", "firmware_instruction": "0x00000000",
        "rptr": len(ring), "fault_log": faults, "qemu_exit_code": 0,
        "event_ts_writes": 0 if failed_write else 1, "event_ts_pending": int(failed_write),
        "dma_faults": int(failed_write), "cp_interrupt_status": 0x20 if failed_write else 0,
        "rbbm_interrupt_status": 0x200 if failed_write else 0x100000, "irq_asserted": True,
        **{name: False for name in gate.QUALIFICATIONS},
    }
    details = {name: None for name in gate.CHECKS[case]}
    details[gate.PREFIX[0]] = gate.POLICY_ID
    details[gate.TUPLE] = [hex(word) for word in ring[-5:]]
    if failed_write:
        details["the-CP-stopped-at-the-event-whose-timestamp-write-failed"] = faults
        details["a-failed-write-retires-nothing"] = [0, 1]
        details["only-the-DMA-error-interrupt-and-no-fence-interrupt"] = "0x200"
    else:
        page = bytearray([0xa5]) * 4096
        struct.pack_into("<I", page, ring[-3] - 0x20000, ring[-1])
        details.update(zip(gate.SUCCESS, ([], len(ring), page[:16].hex(), [1, 0], "0x100000")))
        if case == "driver":
            details["CP_ME_INIT-and-CP_SCRATCH-ran-before-the-fence"] = 1
            details[gate.ACTIVE] = {"status": "failed", "native_reason_matched": True}
            result.update(active_migration_status="failed", active_migration_refused=True)
        else:
            result["rust_fixture"] = copy.deepcopy(inputs["rust"]["provenance"])
            marker = struct.pack("<%dI" % len(inputs["rust"]["marker"]), *inputs["rust"]["marker"])
            details["the-Rust-CP_MEM_WRITE-wrote-the-marker-and-nothing-else"] = \
                (marker + bytes([0xa5]) * (16 - len(marker))).hex()
    result["checks"] = [{"name": name, "passed": True, "detail": details[name]}
                        for name in gate.CHECKS[case]]
    return result


def authored_profile():
    details = (
        {"default_disabled": True, "immutable": True},
        {"reset_observed": True, "immutable": True},
        {"ram_witness_restored": True, "profile_restored": True},
        {"profile_mismatch_diagnostic": True},
        {"equal_identity_diagnostic": True},
    )
    directions = ((False, None, None), (True, None, None), (True, True, 0),
                  (False, True, 1), (True, False, 1))
    rows = []
    for i, (name, detail, direction) in enumerate(zip(gate.PROFILE_CHECKS, details, directions)):
        if i >= 2:
            detail.update(migration_sha256="a" * 64, migration_bytes=4096)
        rows.append({"name": name, "passed": True, "source_exit": 0,
                     "source_enabled": direction[0], "destination_enabled": direction[1],
                     "destination_exit": direction[2], "detail": detail})
    return {"schema": "tb371fc-adreno-et01-profile-v1", "passed": True,
            "policy_identity": gate.POLICY_ID, "checks": rows, "check_count": len(rows),
            "qemu_sha256": "b" * 64, "qemu_sha256_after": "b" * 64,
            "test_sha256": "c" * 64, "binary_unchanged": True,
            **{name: False for name in gate.QUALIFICATIONS}}


class EventTimestampJudgeTests(unittest.TestCase):
    def setUp(self):
        self.inputs = fixtures()

    def test_three_authored_shapes_and_exact_inventory(self):
        self.assertEqual({case: len(names) for case, names in gate.CHECKS.items()},
                         {"driver": 13, "rust": 13, "unmapped": 10})
        for case in gate.CHECKS:
            with self.subTest(case=case):
                result = authored_result(self.inputs, case)
                gate.validate_result(result, self.inputs, case)
                self.assertEqual(len({row["name"] for row in result["checks"]}),
                                 len(gate.CHECKS[case]))
        gate.validate_profile(authored_profile())

    def test_explicit_policy_boolean_scope_and_source_are_required(self):
        for field, value in (
            ("event_ts_reference", False), ("event_ts_reference", 1),
            ("policy_identity", 0), ("physical_hardware_tested", 0),
            ("full_board_tested", True), ("stock_android_tested", True),
            ("macos_tested", True), ("qemu_exit_code", False),
            ("sqe_sha256", "0" * 64), ("sqe_bytes", 31963),
            ("stat_0x2a_policy", "physical-reset-value"),
        ):
            with self.subTest(field=field, value=value):
                result = authored_result(self.inputs, "driver")
                result[field] = value
                with self.assertRaises(gate.boundary.GateError):
                    gate.validate_result(result, self.inputs, "driver")
        result = authored_result(self.inputs, "rust")
        result["rust_fixture"]["unixnu_commit"] = "0" * 40
        with self.assertRaises(gate.boundary.GateError):
            gate.validate_result(result, self.inputs, "rust")

    def test_passed_flags_cannot_hide_dma_retirement_irq_or_detail_mismatch(self):
        for case, field, value in (
            ("unmapped", "event_ts_pending", 0), ("unmapped", "event_ts_writes", 1),
            ("unmapped", "cp_interrupt_status", 2), ("unmapped", "rbbm_interrupt_status", 0x100000),
            ("unmapped", "model_fence_completed", True), ("unmapped", "dma_faults", 0),
            ("driver", "event_ts_writes", True), ("driver", "event_ts_pending", 1),
            ("driver", "irq_asserted", False), ("driver", "active_migration_refused", False),
            ("driver", "active_migration_status", "completed"),
        ):
            with self.subTest(case=case, field=field, value=value):
                result = authored_result(self.inputs, case)
                result[field] = value
                with self.assertRaises(gate.boundary.GateError):
                    gate.validate_result(result, self.inputs, case)
        for change in ("reorder", "duplicate", "detail"):
            with self.subTest(change=change):
                result = authored_result(self.inputs, "driver")
                if change == "reorder":
                    result["checks"][0], result["checks"][1] = result["checks"][1], result["checks"][0]
                elif change == "duplicate":
                    result["checks"][-1] = copy.deepcopy(result["checks"][-2])
                else:
                    row = next(row for row in result["checks"] if row["name"] == gate.SUCCESS[2])
                    row["detail"] = "a5" * 16
                with self.assertRaises(gate.boundary.GateError):
                    gate.validate_result(result, self.inputs, "driver")

    def test_profile_identity_refusals_need_specific_evidence_and_clean_exits(self):
        for index, field, value in (
            (2, "destination_exit", 1), (3, "destination_exit", 0),
            (4, "destination_exit", 2), (3, "destination_enabled", False),
            (4, "source_exit", False), (0, "source_enabled", 0),
        ):
            with self.subTest(index=index, field=field, value=value):
                result = authored_profile()
                result["checks"][index][field] = value
                with self.assertRaises(gate.boundary.GateError):
                    gate.validate_profile(result)
        for index, field in ((3, "profile_mismatch_diagnostic"), (4, "equal_identity_diagnostic")):
            with self.subTest(index=index):
                result = authored_profile()
                result["checks"][index]["detail"][field] = False
                with self.assertRaises(gate.boundary.GateError):
                    gate.validate_profile(result)
        result = authored_profile()
        del result["checks"][2]["detail"]["migration_sha256"]
        with self.assertRaises(gate.boundary.GateError):
            gate.validate_profile(result)


if __name__ == "__main__":
    unittest.main()
