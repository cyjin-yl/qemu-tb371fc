#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise CI verdict handling with local synthetic subprocesses only."""
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import socket
import struct
import sys
import tempfile
from types import SimpleNamespace
import unittest

import ci_device_tests as ci

# Plan fingerprints combine SPMI's 26 checks and camera's six paired
# control/CFG windows with upstream GCC v4 and GI22-on/GI21-off I2C.
# The remaining contract fields and case order are unchanged.


TSENS_V2_PLAN_CONTRACT = {
    "expected_count": 42,
    "expected_values": {
        "schema": "tb371fc-tsens24xx-v2",
        "expected_checks": 42,
        "expected_completed_migrations": 2,
        "expected_rejected_migrations": 2,
        "expected_corrupted_stream_rejections": 2,
        "expected_version_migrations": 2,
        "expected_version_rejected_migrations": 4,
        "vmstate_version": 2,
        "vmstate_payload_bytes_per_controller": 383,
        "vmstate_v1_payload_bytes_per_controller": 375,
        "controller_count": 2, "sensor_count": 32,
        "sensors_per_controller": 16,
        "register_count": 116, "sparse_window_count": 8,
        "mapped_bytes": 464, "irq_count": 4,
        "reference_version_is_measured": False,
        "sampling_period_ns": 1000000,
        "guest_cpu_executed": False,
        "native_kernel_probe_observed": False,
        "android_boot_passed": False,
        "binary_unchanged": True,
    },
    "expected_lengths": {
        "migrations": 2, "rejected_migrations": 2,
        "corrupted_stream_rejections": 2,
        "version_migrations": 2, "version_rejected_migrations": 4,
    },
}


CPUFREQ_V2_PLAN_CONTRACT = {
    "expected_count": 38,
    "expected_values": {
        "schema": "tb371fc-cpufreq-hw-v2", "expected_checks": 38,
        "expected_completed_migrations": 2,
        "expected_rejected_migrations": 2,
        "expected_corrupted_stream_rejections": 2,
        "expected_dcvs_migrations": 2,
        "expected_dcvs_rejected_migrations": 3,
        "domain_count": 3, "cpu_count": 8, "per_cpu_counter_count": 8,
        "register_count": 266, "sparse_window_count": 27, "mapped_bytes": 1064,
        "registers_per_domain": [90, 89, 87], "windows_per_domain": 9,
        "lut_rows_per_domain": 40, "lut_row_bytes": 4,
        "valid_perf_states_per_domain": 4, "irq_count": 3,
        "input_clock_count": 6, "output_clock_count": 3,
        "vmstate_version": 2, "vmstate_minimum_version": 1,
        "vmstate_payload_bytes_per_domain": 92,
        "vmstate_v1_payload_bytes_per_domain": 84,
        "dcvs_control_offset": 0xb0,
        "dcvs_control_unknown_identity": 0xffffffffffffffff,
        "supported_reference_dcvs_control": 0,
        "shared_dcvs_is_default": False, "per_core_dcvs_implemented": False,
        "physical_dcvs_control_observed": False, "old_binary_executed": False,
        "reference_profile_is_default": False,
        "reference_lut_is_synthetic": True, "factory_lut_observed": False,
        "counter_source_is_virtual_time": True,
        "counter_measures_retired_cpu_cycles": False,
        "cpu_execution_speed_controlled": False,
        "analogue_voltage_control_implemented": False,
        "hardware_thermal_throttling_observed": False,
        "reference_lut_lvals": [16, 32, 64, 96],
        "reference_lut_voltage_words": [750, 800, 900, 1000],
        "reference_max_cores": [4, 4, 4], "actual_domain_cpu_counts": [4, 3, 1],
        "guest_cpu_executed": False, "native_kernel_probe_observed": False,
        "android_boot_passed": False, "binary_unchanged": True,
    },
    "expected_lengths": {
        "migrations": 2, "rejected_migrations": 2,
        "corrupted_stream_rejections": 2,
        "dcvs_migrations": 2, "dcvs_rejected_migrations": 3,
    },
}



# The v2 dictionary above remains the complete original 38-check contract.
# Only these explicit fields extend it; the old golden projection remains
# constrained by both full typed contracts before any comparison-only removal.
CPUFREQ_ROM_VALUES = {
    "expected_xo01_and_dcvs_checks": 38,
    "expected_rom_migrations": 2,
    "expected_rom_rejected_migrations": 3,
    "mainline_opp_lut_identity": 0x534f3031,
    "mainline_opp_lvals": [[21, 27, 32, 36], [37, 43, 49, 55], [44, 50, 56, 62]],
    "mainline_opp_nominal_xo_hz": 19200000,
    "mainline_opp_source_dts_sha256":
        "e3d1dedd45c0c84b84ae11e5b46038f148199d2ec218808c676688a95158d3af",
    "mainline_opp_matches_are_source_only": True,
    "sealed_dtb_opp_rows_revalidated": False,
    "mainline_opp_profile_is_default": False,
}
CPUFREQ_V3_PLAN_CONTRACT = copy.deepcopy(CPUFREQ_V2_PLAN_CONTRACT)
CPUFREQ_V3_PLAN_CONTRACT["expected_count"] = 46
CPUFREQ_V3_PLAN_CONTRACT["expected_values"].update(
    schema="tb371fc-cpufreq-hw-v3", expected_checks=46, **CPUFREQ_ROM_VALUES)
CPUFREQ_V3_PLAN_CONTRACT["expected_lengths"].update(
    rom_migrations=2, rom_rejected_migrations=3)


def historical_case_fields(case):
    """Compare old fingerprints without changing the live typed device gates.

    The reviewed TSENS-only change at 90e2f954 extends the 34-check contract
    from fe3a4f15. The CPUFreq shared-DCVS extension retains the 30 checks at
    9f8539a3 and adds eight. The synthetic SO01 extension keeps those 38
    checks as its prefix and adds eight ROM checks. Require its complete
    typed v3 contract before projecting the unchanged v2 contract, then
    restoring only its three changed fields in this comparison copy. Golden
    hashes still constrain every other case field and every order position.
    """
    row = copy.deepcopy(vars(case))
    if case.name == "cpufreq-hw-reference":
        for key, expected in CPUFREQ_V3_PLAN_CONTRACT.items():
            if not ci.expected_json_value(row.get(key), expected):
                raise AssertionError("unexpected CPUFreq v3 plan field: " + key)
        row["expected_count"] = 38
        for key in CPUFREQ_ROM_VALUES:
            del row["expected_values"][key]
        row["expected_values"].update(schema="tb371fc-cpufreq-hw-v2", expected_checks=38)
        for key in ("rom_migrations", "rom_rejected_migrations"):
            del row["expected_lengths"][key]
        for key, expected in CPUFREQ_V2_PLAN_CONTRACT.items():
            if not ci.expected_json_value(row.get(key), expected):
                raise AssertionError("unexpected CPUFreq v2 plan field: " + key)
        row["expected_count"] = 30
        values = row["expected_values"]
        for key in ("expected_dcvs_migrations", "expected_dcvs_rejected_migrations",
                    "vmstate_minimum_version", "vmstate_v1_payload_bytes_per_domain",
                    "dcvs_control_offset", "dcvs_control_unknown_identity",
                    "supported_reference_dcvs_control", "shared_dcvs_is_default",
                    "per_core_dcvs_implemented", "physical_dcvs_control_observed",
                    "old_binary_executed"):
            del values[key]
        values.update(schema="tb371fc-cpufreq-hw-v1", expected_checks=30,
                      vmstate_version=1, vmstate_payload_bytes_per_domain=84,
                      register_count=263, sparse_window_count=24, mapped_bytes=1052,
                      registers_per_domain=[89, 88, 86], windows_per_domain=8)
        row["expected_lengths"] = {
            "migrations": 2, "rejected_migrations": 2,
            "corrupted_stream_rejections": 2,
        }
        return row
    if case.name != "tsens24xx-reference":
        return row
    for key, expected in TSENS_V2_PLAN_CONTRACT.items():
        if not ci.expected_json_value(row.get(key), expected):
            raise AssertionError("unexpected TSENS v2 plan field: " + key)
    row["expected_count"] = 34
    values = row["expected_values"]
    for key in ("schema", "expected_version_migrations",
                "expected_version_rejected_migrations",
                "vmstate_v1_payload_bytes_per_controller",
                "reference_version_is_measured"):
        del values[key]
    values.update(expected_checks=34, vmstate_version=1,
                  vmstate_payload_bytes_per_controller=375,
                  register_count=114, sparse_window_count=6, mapped_bytes=456)
    row["expected_lengths"] = {
        "migrations": 2, "rejected_migrations": 2,
        "corrupted_stream_rejections": 2,
    }
    return row


class TsensPlanTests(unittest.TestCase):
    def setUp(self):
        args = SimpleNamespace(suite="all", qemu=Path("/test/qemu"),
                               build_dir=Path("/test/build"), kernel=None)
        self.plan = ci.plan(args, Path("/test/runtime"))
        self.case = next(case for case in self.plan
                         if case.name == "tsens24xx-reference")

    def test_v2_full_contract_and_execution_arguments(self):
        self.assertEqual(len(self.plan), 117)
        self.assertEqual(sum(c.name == self.case.name for c in self.plan), 1)
        expected = {
            "name": "tsens24xx-reference",
            "command": [sys.executable,
                        str(ci.ROOT / "tb371fc/tests/test_tsens24xx.py"),
                        "--qemu", "/test/qemu", "--out",
                        str(self.case.fixture / "data")],
            "fixture": self.case.fixture,
            "result": str(self.case.fixture / "data/result.json"),
            "verdict": "passed", "count_field": "checks",
            "tap_count": None, "timeout": 180, "guest_errno": False,
            **copy.deepcopy(TSENS_V2_PLAN_CONTRACT),
        }
        self.assertTrue(ci.expected_json_value(vars(self.case), expected))

    def test_historical_copy_preserves_live_plan_and_other_115_cases(self):
        before = [copy.deepcopy(vars(case)) for case in self.plan]
        rows = [historical_case_fields(case) for case in self.plan]
        self.assertEqual(before, [vars(case) for case in self.plan])
        for old, row in zip(before, rows):
            with self.subTest(case=old["name"]):
                changed = {key for key in old if old[key] != row[key]}
                contracts = {"tsens24xx-reference": TSENS_V2_PLAN_CONTRACT,
                             "cpufreq-hw-reference": CPUFREQ_V3_PLAN_CONTRACT}
                self.assertEqual(changed, set(contracts.get(old["name"], {})))
        row = next(row for row in rows if row["name"] == self.case.name)
        row["command"].append("comparison-copy-only")
        row["expected_values"].clear()
        self.assertEqual(before, [vars(case) for case in self.plan])

    def test_historical_copy_rejects_incomplete_or_changed_v2_contract(self):
        for field, expected in TSENS_V2_PLAN_CONTRACT.items():
            if isinstance(expected, dict):
                variants = []
                for key, value in expected.items():
                    missing = copy.deepcopy(expected)
                    del missing[key]
                    wrong = copy.deepcopy(expected)
                    wrong[key] = (int(value) if isinstance(value, bool) else
                                  float(value) if isinstance(value, int) else None)
                    variants.extend((missing, wrong))
                extra = copy.deepcopy(expected)
                extra["unreviewed_field"] = True
                variants.append(extra)
            else:
                variants = [None, 34, float(expected)]
            for value in variants:
                with self.subTest(field=field, value=value):
                    changed = copy.deepcopy(self.case)
                    setattr(changed, field, value)
                    with self.assertRaises(AssertionError):
                        historical_case_fields(changed)

    def test_v2_verdict_requires_all_42_checks_and_version_evidence(self):
        # Synthetic host JSON tests the gate; it is not a TSENS device result.
        with tempfile.TemporaryDirectory(prefix="tbci-tsens-", dir="/tmp") as d:
            path = Path(d) / "result.json"
            case = copy.deepcopy(self.case)
            case.result = str(path)
            valid = {**copy.deepcopy(TSENS_V2_PLAN_CONTRACT["expected_values"]),
                     "passed": True,
                     "checks": [{"name": f"synthetic_{i}", "passed": True}
                                for i in range(42)]}
            for key, count in TSENS_V2_PLAN_CONTRACT["expected_lengths"].items():
                valid[key] = [{} for _ in range(count)]
            path.write_text(json.dumps(valid))
            self.assertEqual(ci.judge(case, path)["check_count"], 42)
            for field in ("checks", *TSENS_V2_PLAN_CONTRACT["expected_values"],
                          *TSENS_V2_PLAN_CONTRACT["expected_lengths"]):
                with self.subTest(missing_field=field):
                    changed = copy.deepcopy(valid)
                    del changed[field]
                    path.write_text(json.dumps(changed))
                    with self.assertRaises(ValueError):
                        ci.judge(case, path)
            for field, wrong in (
                    ("checks", valid["checks"][:34]),
                    ("version_migrations", [{}]),
                    ("version_rejected_migrations", [{}] * 3),
                    ("vmstate_version", 1),
                    ("vmstate_payload_bytes_per_controller", 375),
                    ("reference_version_is_measured", True),
                    ("reference_version_is_measured", 0)):
                with self.subTest(field=field, value=wrong):
                    changed = copy.deepcopy(valid)
                    changed[field] = wrong
                    path.write_text(json.dumps(changed))
                    with self.assertRaises(ValueError):
                        ci.judge(case, path)


class CpuFreqDcvsPlanTests(unittest.TestCase):
    def setUp(self):
        args = SimpleNamespace(suite="all", qemu=Path("/test/qemu"),
                               build_dir=Path("/test/build"), kernel=None)
        self.plan = ci.plan(args, Path("/test/runtime"))
        self.case = next(case for case in self.plan
                         if case.name == "cpufreq-hw-reference")

    def test_v3_full_contract_and_execution_arguments(self):
        self.assertEqual(len(self.plan), 117)
        self.assertEqual(sum(c.name == self.case.name for c in self.plan), 1)
        expected = {
            "name": self.case.name,
            "command": [sys.executable,
                        str(ci.ROOT / "tb371fc/tests/test_cpufreq_hw.py"),
                        "--qemu", "/test/qemu", "--out",
                        str(self.case.fixture / "data")],
            "fixture": self.case.fixture,
            "result": str(self.case.fixture / "data/result.json"),
            "verdict": "passed", "count_field": "checks",
            "tap_count": None, "timeout": 180, "guest_errno": False,
            **copy.deepcopy(CPUFREQ_V3_PLAN_CONTRACT),
        }
        self.assertTrue(ci.expected_json_value(vars(self.case), expected))
        names = [case.name for case in self.plan]
        index = names.index(self.case.name)
        self.assertEqual(names[index - 1:index + 2],
                         ["tsens24xx-reference", self.case.name,
                          "devfreq-qcom-fw-reference"])

    def test_historical_copy_retains_v1_contract_and_live_fields(self):
        before = copy.deepcopy(vars(self.case))
        row = historical_case_fields(self.case)
        self.assertEqual(before, vars(self.case))
        self.assertEqual({key for key in before if before[key] != row[key]},
                         set(CPUFREQ_V3_PLAN_CONTRACT))
        self.assertEqual(row["expected_count"], 30)
        values = row["expected_values"]
        self.assertEqual(values["schema"], "tb371fc-cpufreq-hw-v1")
        self.assertEqual(values["vmstate_payload_bytes_per_domain"], 84)
        self.assertEqual(values["reference_lut_lvals"], [16, 32, 64, 96])
        self.assertEqual(values["reference_lut_voltage_words"], [750, 800, 900, 1000])
        self.assertEqual(values["registers_per_domain"], [89, 88, 86])
        self.assertFalse(any("dcvs" in key for key in values))
        row["command"].append("comparison-copy-only")
        values.clear()
        self.assertEqual(before, vars(self.case))

    def test_historical_copy_refuses_unreviewed_or_incomplete_contracts(self):
        for field, expected in CPUFREQ_V3_PLAN_CONTRACT.items():
            if isinstance(expected, dict):
                variants = []
                for key, value in expected.items():
                    missing = copy.deepcopy(expected)
                    del missing[key]
                    wrong = copy.deepcopy(expected)
                    wrong[key] = (int(value) if isinstance(value, bool) else
                                  float(value) if isinstance(value, int) else None)
                    variants.extend((missing, wrong))
                extra = copy.deepcopy(expected)
                extra["unreviewed_field"] = True
                variants.append(extra)
            else:
                variants = [None, 30, float(expected)]
            for value in variants:
                with self.subTest(field=field, value=value):
                    changed = copy.deepcopy(self.case)
                    setattr(changed, field, value)
                    with self.assertRaises(AssertionError):
                        historical_case_fields(changed)

    @staticmethod
    def _valid_rom_receipt():
        """Synthetic JSON for the fixed ROM contract; no QEMU or stream is run."""
        valid = {**copy.deepcopy(CPUFREQ_V3_PLAN_CONTRACT["expected_values"]),
                 "passed": True,
                 "checks": [{"name": identity, "passed": True}
                            for identity in ci.CPUFREQ_V3_CHECK_IDENTITIES]}
        # Keep the pre-ROM arrays at their existing outer count-only fixture.
        # The new ROM arrays below carry all fields consumed by the detail gate.
        for key, count in CPUFREQ_V3_PLAN_CONTRACT["expected_lengths"].items():
            valid[key] = [{} for _ in range(count)]
        so01, xo01, unknown = 0x534f3031, 0x584f3031, 0xffffffffffffffff
        device = "qcom-cpufreq-hw-epss"
        valid["rom_migrations"] = []
        for version, size, name in (
                (2, 92, "v2_so01_rom_identity_restores_rates_and_fractional_continuation"),
                (1, 84, "derived_v1_so01_rom_identity_preserves_the_existing_identity_field")):
            sections = []
            for domain in range(3):
                decoded = {"domain": domain, "lut_identity": so01}
                if version == 2:
                    decoded["reference_dcvs_control"] = unknown
                sections.append({
                    "domain": domain, "instance_id": domain,
                    "section_name": device, "section_version": version,
                    "payload_bytes": size, "decoded_fields": decoded,
                    "all_serialized_fields_verified": True,
                    "runtime_matches_actual_source_qom": True,
                    "input_clock_periods_match_actual_source_clock_objects": True,
                })
            row = {
                "name": name, "passed": True, "vmstate_version": version,
                "lut_identity": so01, "reference_dcvs_control": unknown,
                "source_status": "completed", "target_status": "completed",
                "domain_sections_verified": 3, "sections": sections,
                "payload_bytes_per_domain": size, "stream_modified": version == 1,
                "old_binary_executed": False, "same_rom_identity_observed": True,
                "continued_after_restore": True,
                "target_epss_mmio_before_first_observation": False,
            }
            if version == 1:
                row.update(
                    derived_from_validated_v2_unknown_stream=True,
                    source_stream_modified=False, section_versions_changed=3,
                    vmdesc_devices_updated=3,
                    other_descriptor_semantics_unchanged=True,
                    other_body_bytes_unchanged=True,
                    unknown_identity_tail_bytes_removed=24)
            valid["rom_migrations"].append(row)
        valid["rom_rejected_migrations"] = []
        for version, source, target, name in (
                (2, so01, xo01, "v2_so01_to_xo01_rom_identity_is_rejected"),
                (2, xo01, so01, "v2_xo01_to_so01_rom_identity_is_rejected"),
                (1, so01, xo01, "derived_v1_so01_to_xo01_rom_identity_is_rejected")):
            valid["rom_rejected_migrations"].append({
                "name": name, "passed": True, "vmstate_version": version,
                "source_lut_identity": source, "target_lut_identity": target,
                "reference_dcvs_control": unknown, "source_status": "completed",
                "derived_compatibility_stream": version == 1,
                "original_stream_unchanged": True, "old_binary_executed": False,
                "destination_exit": 1, "request_sent": True, "device": device,
                "expected_diagnostic": f"{target:x} != {source:x}",
                "specific_load_failure_observed": True,
            })
        valid["dcvs_rejected_migrations"] = []
        for row in ci.DCVS_REJECTED_MIGRATIONS:
            name, version, source_identity, target_identity = row
            valid["dcvs_rejected_migrations"].append({
                "name": name, "passed": True, "vmstate_version": version,
                "source_reference_dcvs_control": source_identity,
                "target_reference_dcvs_control": target_identity,
                "source_status": "completed", "destination_exit": 1,
                "specific_load_failure_observed": True,
                "original_stream_unchanged": True, "old_binary_executed": False,
                "derived_compatibility_stream": version == 1,
            })
        return valid

    def _judge_rom_receipt(self, receipt):
        with tempfile.TemporaryDirectory(prefix="tbci-rom-") as directory:
            path = Path(directory) / "result.json"
            case = copy.deepcopy(self.case)
            case.result = str(path)
            path.write_text(json.dumps(receipt))
            return ci.judge(case, path)

    def test_verdict_requires_46_checks_and_complete_rom_and_dcvs_contract(self):
        # Synthetic host JSON exercises the CI gate, not a QEMU device.
        with tempfile.TemporaryDirectory(prefix="tbci-dcvs-") as directory:
            path = Path(directory) / "result.json"
            case = copy.deepcopy(self.case)
            case.result = str(path)
            valid = self._valid_rom_receipt()
            path.write_text(json.dumps(valid))
            self.assertEqual(ci.judge(case, path)["check_count"], 46)
            for field in ("checks", *CPUFREQ_V3_PLAN_CONTRACT["expected_values"],
                          *CPUFREQ_V3_PLAN_CONTRACT["expected_lengths"]):
                with self.subTest(missing_field=field):
                    changed = copy.deepcopy(valid)
                    del changed[field]
                    path.write_text(json.dumps(changed))
                    with self.assertRaises(ValueError):
                        ci.judge(case, path)
            for field, wrong in (
                    ("checks", valid["checks"][:30]),
                    ("checks", valid["checks"][:38]),
                    ("rom_migrations", [{}]), ("rom_rejected_migrations", [{}, {}]),
                    ("expected_xo01_and_dcvs_checks", 46),
                    ("mainline_opp_lut_identity", 0x584f3031),
                    ("mainline_opp_nominal_xo_hz", 19200000.0),
                    ("mainline_opp_matches_are_source_only", 1),
                    ("sealed_dtb_opp_rows_revalidated", True),
                    ("mainline_opp_profile_is_default", True),
                    ("dcvs_migrations", [{}]), ("dcvs_rejected_migrations", [{}, {}]),
                    ("vmstate_version", 1), ("vmstate_payload_bytes_per_domain", 84),
                    ("supported_reference_dcvs_control", False),
                    ("supported_reference_dcvs_control", 1),
                    ("dcvs_control_unknown_identity", float(0xffffffffffffffff)),
                    ("shared_dcvs_is_default", True),
                    ("physical_dcvs_control_observed", 0),
                    ("per_core_dcvs_implemented", True)):
                with self.subTest(field=field, value=wrong):
                    changed = copy.deepcopy(valid)
                    changed[field] = wrong
                    path.write_text(json.dumps(changed))
                    with self.assertRaises(ValueError):
                        ci.judge(case, path)



    def test_rom_detail_rows_require_objects_not_only_correct_array_lengths(self):
        valid = self._valid_rom_receipt()
        self.assertEqual(self._judge_rom_receipt(valid)["check_count"], 46)
        for collection in ("rom_migrations", "rom_rejected_migrations"):
            for index in range(len(valid[collection])):
                for replacement in ({}, None, [], "incomplete"):
                    with self.subTest(collection=collection, index=index,
                                      replacement=replacement):
                        changed = copy.deepcopy(valid)
                        changed[collection][index] = replacement
                        with self.assertRaises(ValueError):
                            self._judge_rom_receipt(changed)

    def test_rom_migration_identity_and_completion_fields_are_strict(self):
        valid = self._valid_rom_receipt()
        for index in range(2):
            fields = {
                "name": "different_migration",
                "passed": 1, "source_status": "active", "target_status": "setup",
                "lut_identity": 0x584f3031, "reference_dcvs_control": 0,
                "vmstate_version": float(valid["rom_migrations"][index]["vmstate_version"]),
                "payload_bytes_per_domain": float(
                    valid["rom_migrations"][index]["payload_bytes_per_domain"]),
                "domain_sections_verified": 3.0, "old_binary_executed": 0,
                "same_rom_identity_observed": 1, "continued_after_restore": False,
                "target_epss_mmio_before_first_observation": True,
                "stream_modified": int(index == 1),
            }
            for field, replacement in fields.items():
                for missing in (False, True):
                    with self.subTest(index=index, field=field, missing=missing):
                        changed = copy.deepcopy(valid)
                        if missing:
                            del changed["rom_migrations"][index][field]
                        else:
                            changed["rom_migrations"][index][field] = replacement
                        with self.assertRaises(ValueError):
                            self._judge_rom_receipt(changed)

    def test_rom_sections_cover_three_unique_complete_domain_identities(self):
        valid = self._valid_rom_receipt()
        for index in range(2):
            sections = valid["rom_migrations"][index]["sections"]
            for replacement in (
                    None, sections[:2],
                    [sections[0], sections[0], sections[2]],
                    [sections[0], {}, sections[2]],
                    [sections[0], None, sections[2]]):
                with self.subTest(index=index, section_shape=replacement):
                    changed = copy.deepcopy(valid)
                    changed["rom_migrations"][index]["sections"] = copy.deepcopy(replacement)
                    with self.assertRaises(ValueError):
                        self._judge_rom_receipt(changed)
            for field, replacement in (
                    ("domain", True), ("domain", 3), ("domain", 0.0),
                    ("instance_id", False), ("instance_id", 2),
                    ("section_name", "different-device"),
                    ("section_version", 3), ("payload_bytes", 84 if index == 0 else 92),
                    ("all_serialized_fields_verified", 1),
                    ("runtime_matches_actual_source_qom", False),
                    ("input_clock_periods_match_actual_source_clock_objects", None),
                    ("decoded_fields", None)):
                with self.subTest(index=index, field=field, replacement=replacement):
                    changed = copy.deepcopy(valid)
                    changed["rom_migrations"][index]["sections"][0][field] = replacement
                    with self.assertRaises(ValueError):
                        self._judge_rom_receipt(changed)
            for field, replacement in (("domain", False), ("domain", 1),
                                       ("lut_identity", 0x584f3031),
                                       ("lut_identity", float(0x534f3031))):
                with self.subTest(index=index, decoded_field=field, replacement=replacement):
                    changed = copy.deepcopy(valid)
                    changed["rom_migrations"][index]["sections"][0]["decoded_fields"][field] = replacement
                    with self.assertRaises(ValueError):
                        self._judge_rom_receipt(changed)

    def test_rom_v1_tail_removal_and_dcvs_field_presence_are_version_specific(self):
        valid = self._valid_rom_receipt()
        for field, replacement in (
                ("derived_from_validated_v2_unknown_stream", False),
                ("source_stream_modified", True),
                ("section_versions_changed", 2),
                ("vmdesc_devices_updated", True),
                ("other_descriptor_semantics_unchanged", 1),
                ("other_body_bytes_unchanged", False),
                ("unknown_identity_tail_bytes_removed", 8),
                ("unknown_identity_tail_bytes_removed", 24.0)):
            with self.subTest(field=field, replacement=replacement):
                changed = copy.deepcopy(valid)
                changed["rom_migrations"][1][field] = replacement
                with self.assertRaises(ValueError):
                    self._judge_rom_receipt(changed)
        for domain in range(3):
            for replacement in (0xffffffffffffffff, 0, None):
                with self.subTest(v1_domain=domain, dcvs_field=replacement):
                    changed = copy.deepcopy(valid)
                    changed["rom_migrations"][1]["sections"][domain]["decoded_fields"][
                        "reference_dcvs_control"] = replacement
                    with self.assertRaises(ValueError):
                        self._judge_rom_receipt(changed)
            for replacement in (0, False, float(0xffffffffffffffff)):
                with self.subTest(v2_domain=domain, dcvs_identity=replacement):
                    changed = copy.deepcopy(valid)
                    changed["rom_migrations"][0]["sections"][domain]["decoded_fields"][
                        "reference_dcvs_control"] = replacement
                    with self.assertRaises(ValueError):
                        self._judge_rom_receipt(changed)
            changed = copy.deepcopy(valid)
            del changed["rom_migrations"][0]["sections"][domain]["decoded_fields"][
                "reference_dcvs_control"]
            with self.subTest(v2_missing_dcvs_domain=domain), self.assertRaises(ValueError):
                self._judge_rom_receipt(changed)

    def test_rom_rejections_bind_order_identity_and_specific_failed_load(self):
        valid = self._valid_rom_receipt()
        for order in ((1, 0, 2), (0, 1, 1), (2, 1, 0)):
            with self.subTest(order=order):
                changed = copy.deepcopy(valid)
                changed["rom_rejected_migrations"] = [
                    copy.deepcopy(valid["rom_rejected_migrations"][index]) for index in order]
                with self.assertRaises(ValueError):
                    self._judge_rom_receipt(changed)
        for index in range(3):
            for field, replacement in (
                    ("name", "different_rejection"), ("passed", 1),
                    ("vmstate_version", float(valid["rom_rejected_migrations"][index]["vmstate_version"])),
                    ("source_lut_identity", 0), ("target_lut_identity", 0),
                    ("reference_dcvs_control", 0), ("source_status", "active"),
                    ("destination_exit", True), ("destination_exit", 0),
                    ("specific_load_failure_observed", False),
                    ("original_stream_unchanged", 1), ("old_binary_executed", True),
                    ("derived_compatibility_stream", int(index == 2)),
                    ("request_sent", False), ("device", "different-device"),
                    ("expected_diagnostic", "different diagnostic")):
                for missing in (False, True):
                    with self.subTest(index=index, field=field, replacement=replacement,
                                      missing=missing):
                        changed = copy.deepcopy(valid)
                        if missing:
                            del changed["rom_rejected_migrations"][index][field]
                        else:
                            changed["rom_rejected_migrations"][index][field] = replacement
                        with self.assertRaises(ValueError):
                            self._judge_rom_receipt(changed)

    def test_rom_extension_keeps_the_complete_original_38_contract(self):
        self.assertEqual(CPUFREQ_V2_PLAN_CONTRACT["expected_count"], 38)
        self.assertEqual(CPUFREQ_V2_PLAN_CONTRACT["expected_values"]["expected_checks"], 38)
        self.assertEqual(CPUFREQ_V2_PLAN_CONTRACT["expected_values"]["schema"],
                         "tb371fc-cpufreq-hw-v2")
        projected = copy.deepcopy(CPUFREQ_V3_PLAN_CONTRACT)
        projected["expected_count"] = 38
        for key in CPUFREQ_ROM_VALUES:
            del projected["expected_values"][key]
        projected["expected_values"].update(schema="tb371fc-cpufreq-hw-v2",
                                            expected_checks=38)
        for key in ("rom_migrations", "rom_rejected_migrations"):
            del projected["expected_lengths"][key]
        self.assertTrue(ci.expected_json_value(projected, CPUFREQ_V2_PLAN_CONTRACT))
        self.assertEqual(CPUFREQ_ROM_VALUES["mainline_opp_lvals"],
                         [[21, 27, 32, 36], [37, 43, 49, 55], [44, 50, 56, 62]])

    def test_v3_binds_all_46_check_identities_and_their_order(self):
        # A receipt with the right count and unique names but forged identity
        # is not the reviewed receipt, so renaming cannot pass the strict gate.
        self.assertEqual(len(ci.CPUFREQ_V3_CHECK_IDENTITIES), 46)
        self.assertEqual(len(set(ci.CPUFREQ_V3_CHECK_IDENTITIES)), 46)
        self.assertEqual(self.case.expected_count, 46)
        self.assertIn(self.case.name, ci.BOUND_CHECK_IDENTITIES)
        valid = self._valid_rom_receipt()
        # The reviewed fixture itself must carry the real check identities.
        self.assertEqual([check["name"] for check in valid["checks"]],
                         list(ci.CPUFREQ_V3_CHECK_IDENTITIES))
        self.assertEqual(self._judge_rom_receipt(valid)["check_count"], 46)
        forged = [{"name": f"forged_{index}", "passed": True} for index in range(46)]
        with self.subTest(attack="all names forged"):
            changed = copy.deepcopy(valid)
            changed["checks"] = forged
            with self.assertRaises(ValueError):
                self._judge_rom_receipt(changed)
        for label, order in (
                ("reversed", list(range(45, -1, -1))),
                ("first two swapped", [1, 0] + list(range(2, 46))),
                ("names swapped at 40/41", list(range(40)) + [41, 40] +
                 list(range(42, 46))),
                ("last two swapped", list(range(44)) + [45, 44])):
            with self.subTest(attack=label):
                changed = copy.deepcopy(valid)
                changed["checks"] = [copy.deepcopy(valid["checks"][index])
                                     for index in order]
                with self.assertRaises(ValueError):
                    self._judge_rom_receipt(changed)
        for label, rows in (
                ("one check skipped", valid["checks"][3:4] + valid["checks"][5:]),
                ("first check dropped", valid["checks"][1:]),
                ("migration group dropped", valid["checks"][:30] + valid["checks"][37:]),
                ("ROM group dropped", valid["checks"][:41])):
            with self.subTest(attack=label):
                changed = copy.deepcopy(valid)
                changed["checks"] = copy.deepcopy(rows)
                with self.assertRaises(ValueError):
                    self._judge_rom_receipt(changed)

    def test_dcvs_rejections_bind_all_three_required_tuples_and_directions(self):
        valid = self._valid_rom_receipt()
        observed = [(row["name"], row["vmstate_version"],
                     row["source_reference_dcvs_control"],
                     row["target_reference_dcvs_control"])
                    for row in valid["dcvs_rejected_migrations"]]
        self.assertEqual(observed, list(ci.DCVS_REJECTED_MIGRATIONS))
        # Both mismatch directions plus the derived-v1 variant must be distinct.
        self.assertEqual(len({row[1:] for row in observed}), 3)
        self.assertEqual({(row[2], row[3]) for row in observed},
                         {(0, 0xffffffffffffffff), (0xffffffffffffffff, 0)})
        for label, mutate in (
                ("wrong direction", lambda rows: [
                    {**row, "source_reference_dcvs_control": row["target_reference_dcvs_control"],
                     "target_reference_dcvs_control": row["source_reference_dcvs_control"]}
                    for row in rows]),
                ("identical tuples, unique names", lambda rows: [
                    {**row, "name": f"forged_dcvs_{index}"} for index, row in enumerate(rows)]),
                ("wrong wire version", lambda rows: [
                    {**rows[index], "vmstate_version": 1 if index == 0 else row["vmstate_version"]}
                    for index, row in enumerate(rows)]),
                ("source identity zeroed", lambda rows: [
                    {**row, "source_reference_dcvs_control": 0} for row in rows]),
                ("target identity zeroed", lambda rows: [
                    {**row, "target_reference_dcvs_control": 0} for row in rows]),
                ("row replaced by an empty object", lambda rows: [{}] + rows[1:]),
                ("row replaced by a list", lambda rows: [[]] + rows[1:]),
                ("one rejection dropped", lambda rows: rows[:2]),
                ("one rejection duplicated", lambda rows: rows + [rows[0]])):
            with self.subTest(attack=label):
                changed = copy.deepcopy(valid)
                changed["dcvs_rejected_migrations"] = copy.deepcopy(mutate(
                    valid["dcvs_rejected_migrations"]))
                with self.assertRaises(ValueError):
                    self._judge_rom_receipt(changed)


@unittest.skipUnless(__debug__, "Component fixture functions require assertions")
class CpuFreqDcvsFixtureTests(unittest.TestCase):
    """Pure constructed-byte checks; these fixtures are never loaded by QEMU."""
    @classmethod
    def setUpClass(cls):
        test_dir = ci.ROOT / "tb371fc/tests"
        spec = importlib.util.spec_from_file_location(
            "_cpufreq_dcvs_fixture_contract", test_dir / "test_cpufreq_hw.py")
        module = importlib.util.module_from_spec(spec)
        old_path = sys.path[:]
        try:
            sys.path.insert(0, str(test_dir))
            spec.loader.exec_module(module)
        finally:
            sys.path[:] = old_path
        cls.component = module

    @staticmethod
    def source_states(identity=0xffffffffffffffff):
        states = []
        for d, (base, mask, count) in enumerate(zip(
                (0x18591000, 0x18592000, 0x18593000), (15, 112, 128), (4, 3, 1))):
            states.append({
                "geometry": {"enabled-reference": True, "domain-id": d,
                             "memory-base": base, "resource-size": 0x1000,
                             "related-cpu-mask": mask, "max-cores": 4,
                             "core-counter-count": count, "lut-max-entries": 40,
                             "lut-row-size": 4, "reference-boot-perf-index": 0,
                             "reference-dcvs-control": identity},
                "runtime": {"performance-index": d, "frequency-limit-lval": 0,
                            "interrupt-status": 0, "counter": 100 + d,
                            "counter-fraction": 200 + d},
                "clock_periods": {"xo": 223696213333, "alternate": 0}})
        return states

    @staticmethod
    def prefix_oracle(domain):
        # Independent literal 84-byte v1 layout; no component packer call.
        return struct.pack(">IIQ8I5IQQ", 1, domain,
                           (0x18591000, 0x18592000, 0x18593000)[domain],
                           0x1000, (15, 112, 128)[domain], 4, (4, 3, 1)[domain],
                           0, 0x584f3031, 40, 4, domain, 0, 0, 100 + domain,
                           200 + domain, 223696213333, 0)

    def synthetic_stream(self, version, identity=0xffffffffffffffff):
        name = b"qcom-cpufreq-hw-epss"
        body = b"QEVM\x00\x00\x00\x03UNRELATED_BODY_WITNESS"
        devices = [{"name": "other-before", "sentinel": [11, 22]}]
        for d in range(3):
            payload = self.prefix_oracle(d)
            fields = [{"name": "unchanged-prefix-witness", "size": 84}]
            if version == 2:
                payload += struct.pack(">Q", identity)
                fields.append({"name": "reference_dcvs_control", "size": 8})
            body += (b"\x04" + struct.pack(">I", 100 + d) + bytes([len(name)]) + name +
                     struct.pack(">II", d, version) + payload +
                     b"\x7e" + struct.pack(">I", 100 + d))
            devices.append({"name": name.decode(), "instance_id": d,
                            "vmsd_name": name.decode(), "version": version,
                            "fields": fields})
        devices.append({"name": "other-after", "nested": {"preserve": True}})
        description = json.dumps({"page_size": 4096, "devices": devices},
                                 separators=(",", ":")).encode()
        return body + b"\x00\x06" + struct.pack(">I", len(description)) + description

    def test_v2_identity_is_only_an_eight_byte_tail_after_the_v1_prefix(self):
        for identity in (0, 0xffffffffffffffff):
            for d, state in enumerate(self.source_states(identity)):
                with self.subTest(identity=identity, domain=d):
                    got = self.component.packed_domain(d, state, reference=True, boot_index=0)
                    self.assertEqual(got, self.prefix_oracle(d) + struct.pack(">Q", identity))
                    self.assertEqual(len(got), 92)
                    if identity == 0xffffffffffffffff:
                        legacy = self.component.packed_domain(
                            d, state, reference=True, boot_index=0, vmstate_version=1)
                        self.assertEqual(legacy, self.prefix_oracle(d))
                    else:
                        with self.assertRaises(AssertionError):
                            self.component.packed_domain(
                                d, state, reference=True, boot_index=0, vmstate_version=1)

    def test_old_commands_omit_new_identity_but_explicit_zero_is_retained(self):
        args = SimpleNamespace(qemu="/not-executed/qemu", machine="tb371fc")
        for reference in (None, False, True):
            for boot_index in (0, 3):
                expected = [args.qemu, "-machine", args.machine, "-accel", "qtest",
                            "-m", "128M", "-display", "none", "-monitor", "none",
                            "-serial", "null", "-S", "-d",
                            "unimp,guest_errors,invalid_mem"]
                if reference is not None:
                    expected += ["-global", "qcom-cpufreq-hw-epss.enabled-reference=" +
                                 ("on" if reference else "off")]
                if boot_index:
                    expected += ["-global", "qcom-cpufreq-hw-epss.reference-boot-perf-index=3"]
                actual = self.component.base_command(
                    args, reference=reference, boot_index=boot_index)
                self.assertEqual(actual, expected)
                selected = self.component.base_command(
                    args, reference=reference, boot_index=boot_index,
                    reference_dcvs_control=0)
                self.assertEqual(selected, expected + [
                    "-global", "qcom-cpufreq-hw-epss.reference-dcvs-control=0"])

    def test_derived_v1_preserves_all_prefixes_other_body_and_descriptor_semantics(self):
        with tempfile.TemporaryDirectory(prefix="tbci-dcvs-layout-") as directory:
            original = Path(directory) / "synthetic-v2-not-runtime.bin"
            derived = Path(directory) / "synthetic-v1-not-runtime.bin"
            data = self.synthetic_stream(2)
            original.write_bytes(data)
            states = self.source_states()
            sections = self.component.actual_sections(
                original, states, reference=True, boot_index=0)
            result = self.component.derive_v1_unknown_dcvs_stream(
                original, derived, states, sections)
            self.assertEqual(original.read_bytes(), data)
            self.assertEqual(derived.read_bytes(), self.synthetic_stream(1))
            self.assertEqual(result["unknown_identity_tail_bytes_removed"], 24)
            self.assertEqual(result["section_versions_changed"], 3)
            self.assertEqual(result["vmdesc_devices_updated"], 3)
            self.assertIs(result["old_binary_executed"], False)
            self.assertTrue(all(s["section_version"] == 1 and s["payload_bytes"] == 84
                                for s in result["sections"]))

    def test_known_identity_cannot_be_erased_into_a_legacy_fixture(self):
        with tempfile.TemporaryDirectory(prefix="tbci-dcvs-known-") as directory:
            original = Path(directory) / "synthetic-known-not-runtime.bin"
            derived = Path(directory) / "must-not-exist.bin"
            data = self.synthetic_stream(2, identity=0)
            original.write_bytes(data)
            states = self.source_states(0)
            sections = self.component.actual_sections(
                original, states, reference=True, boot_index=0)
            with self.assertRaises(AssertionError):
                self.component.derive_v1_unknown_dcvs_stream(
                    original, derived, states, sections)
            self.assertFalse(derived.exists())
            self.assertEqual(original.read_bytes(), data)

    def test_section_reader_refuses_the_wrong_wire_version_or_mismatched_identity(self):
        with tempfile.TemporaryDirectory(prefix="tbci-dcvs-version-") as directory:
            path = Path(directory) / "synthetic-layout-not-runtime.bin"
            states = self.source_states()
            for data in (self.synthetic_stream(1), self.synthetic_stream(2, identity=0)):
                path.write_bytes(data)
                with self.assertRaises(AssertionError):
                    self.component.actual_sections(path, states, reference=True, boot_index=0)



    def synthetic_rom_stream(self, version):
        # Start with the independent literal legacy layout. SO01 changes only
        # the existing four-byte identity at offset 36 in each domain prefix.
        data = bytearray(self.synthetic_stream(version))
        name = b"qcom-cpufreq-hw-epss"
        for d in range(3):
            needle = bytes([len(name)]) + name + struct.pack(">II", d, version)
            self.assertEqual(data.count(needle), 1)
            payload = data.index(needle) + len(needle)
            self.assertEqual(data[payload + 36:payload + 40], struct.pack(">I", 0x584f3031))
            data[payload + 36:payload + 40] = struct.pack(">I", 0x534f3031)
        return bytes(data)

    def test_so01_rows_use_independent_literal_frequency_words_and_keep_xo01(self):
        self.assertEqual(self.component.REFERENCE_L, (16, 32, 64, 96))
        self.assertEqual(self.component.REFERENCE_MV, (750, 800, 900, 1000))
        self.assertEqual(self.component.MAINLINE_OPP_LUT_IDENTITY, 0x534f3031)
        words = ((0x40040015, 0x4004001b, 0x40040020, 0x40040024),
                 (0x40040025, 0x4004002b, 0x40040031, 0x40040037),
                 (0x4004002c, 0x40040032, 0x40040038, 0x4004003e))
        hz = ((403200000, 518400000, 614400000, 691200000),
              (710400000, 825600000, 940800000, 1056000000),
              (844800000, 960000000, 1075200000, 1190400000))
        for d in range(3):
            for row in range(40):
                word = self.component.mainline_rom_word(d, row)
                self.assertEqual(word, words[d][min(row, 3)])
                self.assertEqual(self.component.vendor_core_count(word), 4)
                self.assertEqual(self.component.vendor_frequency_khz(word, 19200000, 0),
                                 hz[d][min(row, 3)] // 1000)

    def test_so01_identity_uses_the_existing_prefix_for_both_wire_versions(self):
        for version in (1, 2):
            for d, state in enumerate(self.source_states()):
                old = self.prefix_oracle(d)
                expected = old[:36] + struct.pack(">I", 0x534f3031) + old[40:]
                if version == 2:
                    expected += struct.pack(">Q", 0xffffffffffffffff)
                actual = self.component.packed_domain(
                    d, state, reference=True, boot_index=0, vmstate_version=version,
                    lut_identity=0x534f3031)
                self.assertEqual(actual, expected)
                self.assertEqual(len(actual), 84 if version == 1 else 92)
                with self.assertRaises(AssertionError):
                    self.component.packed_domain(
                        d, state, reference=True, boot_index=0, vmstate_version=version,
                        lut_identity=0)

    def test_so01_derived_v1_preserves_rom_identity_and_refuses_xo01_description(self):
        with tempfile.TemporaryDirectory(prefix="tbci-rom-layout-") as directory:
            original = Path(directory) / "synthetic-so01-v2-not-runtime.bin"
            derived = Path(directory) / "synthetic-so01-v1-not-runtime.bin"
            refused = Path(directory) / "wrong-rom-must-not-exist.bin"
            data = self.synthetic_rom_stream(2)
            original.write_bytes(data)
            states = self.source_states()
            sections = self.component.actual_sections(
                original, states, reference=True, boot_index=0, lut_identity=0x534f3031)
            with self.assertRaises(AssertionError):
                self.component.actual_sections(original, states, reference=True, boot_index=0)
            with self.assertRaises(AssertionError):
                self.component.derive_v1_unknown_dcvs_stream(
                    original, refused, states, sections)
            self.assertFalse(refused.exists())
            result = self.component.derive_v1_unknown_dcvs_stream(
                original, derived, states, sections, lut_identity=0x534f3031)
            self.assertEqual(original.read_bytes(), data)
            self.assertEqual(derived.read_bytes(), self.synthetic_rom_stream(1))
            self.assertEqual(result["unknown_identity_tail_bytes_removed"], 24)
            self.assertIs(result["old_binary_executed"], False)
            self.assertTrue(all(s["decoded_fields"]["lut_identity"] == 0x534f3031
                                and s["section_version"] == 1 and s["payload_bytes"] == 84
                                for s in result["sections"]))

    def test_so01_command_selection_keeps_dcvs_an_independent_choice(self):
        args = SimpleNamespace(qemu="/not-executed/qemu", machine="tb371fc")
        original = self.component.base_command(args)
        selected = self.component.base_command(
            args, extra=self.component.mainline_rom_option())
        self.assertEqual(selected, original + [
            "-global", "qcom-cpufreq-hw-epss.reference-lut-identity=1397698609"])
        self.assertFalse(any(".reference-dcvs-control=" in item for item in selected))
        shared = self.component.base_command(
            args, reference_dcvs_control=0, extra=self.component.mainline_rom_option())
        self.assertEqual(shared, original + [
            "-global", "qcom-cpufreq-hw-epss.reference-dcvs-control=0",
            "-global", "qcom-cpufreq-hw-epss.reference-lut-identity=1397698609"])


class VerdictTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="tbci-unit-", dir="/tmp"))
        self.log = self.root / "stdout.log"

    def case(self, **kwargs):
        return ci.Case("fixture", [], self.root / "runtime", **kwargs)

    def test_true_json_and_expected_count(self):
        self.log.write_text(json.dumps({"passed": True, "checks": [
            {"name": "one", "passed": True},
            {"test": "two", "status": "pass"}]}))
        result = ci.judge(self.case(expected_count=2), self.log)
        self.assertEqual(result["check_count"], 2)

    def test_false_missing_and_nonboolean_verdict_rejected(self):
        for report in ({}, {"passed": False}, {"passed": 1}, {"passed": "true"}):
            with self.subTest(report=report):
                self.log.write_text(json.dumps(report))
                with self.assertRaises(ValueError):
                    ci.judge(self.case(), self.log)

    def test_partial_check_list_rejected(self):
        self.log.write_text(json.dumps({"passed": True, "checks": [1]}))
        with self.assertRaises(ValueError):
            ci.judge(self.case(expected_count=2), self.log)

    def test_required_evidence_field_rejected(self):
        self.log.write_text(json.dumps({"passed": True, "disk": False}))
        with self.assertRaises(ValueError):
            ci.judge(self.case(expected_values={"disk": True}), self.log)

    def test_secondary_list_evidence_rejects_missing_wrong_type_and_count(self):
        case = self.case(expected_lengths={"migrations": 1})
        for invalid in (None, 1, "completed", {}, [], [{}, {}]):
            self.log.write_text(json.dumps({"passed": True, "migrations": invalid}))
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                ci.judge(case, self.log)
        self.log.write_text(json.dumps({"passed": True, "migrations": [{}]}))
        self.assertEqual(ci.judge(case, self.log)["verified_lengths"],
                         {"migrations": 1})

    def test_tap_passes(self):
        self.log.write_text("TAP version 13\n1..2\nok 1 /one\nok 2 /two\n")
        result = ci.judge(self.case(result="tap", tap_count=2), self.log)
        self.assertEqual(result["tap_passed"], 2)

    def test_tap_skip_and_failure_rejected(self):
        for ending in ("ok 2 /two # SKIP unavailable", "not ok 2 /two"):
            self.log.write_text("1..2\nok 1 /one\n" + ending + "\n")
            with self.subTest(ending=ending), self.assertRaises(ValueError):
                ci.judge(self.case(result="tap", tap_count=2), self.log)

    def test_tap_invalid_plan_duplicate_and_todo_rejected(self):
        for text in ("1..3\nok 1 /one\nok 2 /two\n",
                     "1..2\nok 1 /one\nok 1 /one\n",
                     "ok 1 /one\nok 2 /two\n",
                     "1..2\nok 1 /one\nok 2 /two # TODO unfinished\n"):
            self.log.write_text(text)
            with self.subTest(text=text), self.assertRaises(ValueError):
                ci.judge(self.case(result="tap", tap_count=2), self.log)

    def test_required_boolean_and_nested_types_are_strict(self):
        for actual, expected in ((1, True), (False, 0),
                                 ({"populated": 0}, {"populated": False}),
                                 ([1], [True])):
            self.log.write_text(json.dumps({"passed": True, "field": actual}))
            with self.subTest(actual=actual), self.assertRaises(ValueError):
                ci.judge(self.case(expected_values={"field": expected}), self.log)

    def test_contradictory_individual_checks_rejected(self):
        for check in ({"passed": False}, {"success": 1}, {"all_passed": False},
                      {"status": "fail"}, {"status": "skip"}):
            self.log.write_text(json.dumps({"passed": True, "checks": [check]}))
            with self.subTest(check=check), self.assertRaises(ValueError):
                ci.judge(self.case(expected_count=1), self.log)

    def test_contradictory_summary_verdicts_rejected(self):
        for field in ("success", "all_passed"):
            for value in (False, 1, "true"):
                self.log.write_text(json.dumps({"passed": True, field: value}))
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    ci.judge(self.case(), self.log)

    def test_placeholder_and_unattested_checks_rejected(self):
        for value in (None, True, 1, [], {}, {"name": "one"},
                      {"passed": True}, "PASS", "TB371FC_CHECK FAIL one"):
            self.log.write_text(json.dumps({"passed": True, "checks": [value]}))
            with self.subTest(value=value), self.assertRaises(ValueError):
                ci.judge(self.case(expected_count=1), self.log)

    def test_duplicate_check_names_rejected(self):
        self.log.write_text(json.dumps({"passed": True, "checks": [
            {"name": "same", "passed": True},
            {"test": "same", "status": "pass"}]}))
        with self.assertRaises(ValueError):
            ci.judge(self.case(expected_count=2), self.log)

    def test_guest_check_receipt_formats(self):
        for checks in (["TB371FC_CHECK PASS one", "TB371FC_CHECK PASS two"],
                       [["PASS", "one"], ["PASS", "two"]]):
            self.log.write_text(json.dumps({"passed": True, "guest_checks": checks}))
            result = ci.judge(self.case(expected_count=2, count_field="guest_checks"),
                              self.log)
            self.assertEqual(result["check_count"], 2)

    def test_failed_or_malformed_guest_checks_rejected(self):
        for check in (["FAIL", "one"], ["PASS"], ["PASS", "one", "extra"],
                      ["PASS", ""], "TB371FC_CHECK FAIL one",
                      "TB371FC_CHECK PASS one trailing", "arbitrary text"):
            self.log.write_text(json.dumps({"passed": True, "guest_checks": [check]}))
            with self.subTest(check=check), self.assertRaises(ValueError):
                ci.judge(self.case(expected_count=1, count_field="guest_checks"),
                         self.log)

    def run_process(self, code, timeout=5):
        case = ci.Case("subprocess", [sys.executable, "-c", code],
                       self.root / "runtime", timeout=timeout)
        return ci.run_case(case, self.root / "artifacts", Path(sys.executable))

    def test_subprocess_logs_and_receipt_retained(self):
        report = self.run_process('print(\'{"passed": true}\')')
        self.assertTrue(report["passed"])
        self.assertTrue((self.root / "artifacts/case.json").is_file())
        self.assertIn("stdout.log", report["log_sha256"])

    def test_nonzero_exit_overrides_true_verdict(self):
        report = self.run_process(
            'import sys; print(\'{"passed": true}\'); sys.exit(7)')
        self.assertFalse(report["passed"])
        self.assertEqual(report["exit_code"], 7)

    def test_timeout_cannot_pass(self):
        report = self.run_process(
            'import time; print(\'{"passed": true}\', flush=True); time.sleep(10)',
            timeout=1)
        self.assertFalse(report["passed"])
        self.assertTrue(report["timed_out"])

    def test_fixture_copy_ignores_sockets_and_symlinks(self):
        source = self.root / "source"
        source.mkdir()
        (source / "regular").write_text("retained")
        (source / "link").symlink_to(self.root / "outside")
        control = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            control.bind(str(source / "socket"))
            ci.preserve_fixture(source, self.root / "copy")
        finally:
            control.close()
        self.assertEqual((self.root / "copy/regular").read_text(), "retained")
        self.assertEqual(sorted(p.name for p in (self.root / "copy").iterdir()),
                         ["regular"])


# Historical plan fingerprints include the reviewed GENI/UFS count refresh
# and four GDSC CBCR write-mask updates. All other case fields and ordering
# remain exact.
class PlanTests(unittest.TestCase):
    def test_integrated_plan_keeps_both_tbu_contracts_and_rpmh_v3(self):
        args = SimpleNamespace(suite="components", qemu=Path("/test/qemu"),
                               build_dir=Path("/test/build"), kernel=None)
        plan = ci.plan(args, Path("/test/runtime"))
        cases = {case.name: case for case in plan}
        self.assertEqual(len(plan), 112)
        self.assertEqual(len(cases), len(plan))
        self.assertEqual(cases["geni-clock-reset"].expected_count, 9)
        self.assertEqual(cases["ufs-register-dma"].expected_count, 65)
        self.assertEqual(cases["tbu-reference-ecats"].expected_count, 17)
        self.assertEqual(cases["smmuv500-reference"].expected_count, 36)
        self.assertEqual(cases["ufs-register-dma"].expected_count, 65)
        self.assertIn("gpu-cx-gdsc", cases)
        self.assertIn("gpu-gx-gdsc", cases)
        self.assertNotIn("gpu-gdsc", cases)
        for name in ("ufs-crypto-rejection", "ufs-auto-hibern8",
                     "power-checkpoint", "camera-gdsc-reference",
                     "mdss-gdsc-reference", "npu-gdsc-reference",
                     "video-gdsc-reference", "camcc-sm8250-reference",
                     "camcc-source-generation", "dispcc-sm8250-reference",
                     "dispcc-source-generation", "videocc-sm8250-reference",
                     "videocc-source-generation", "dsi-pll-source-generation",
                     "dsi-pll-7nm-reference", "dp-pll-source-generation",
                     "dp-pll-7nm-reference", "llcc-source-generation",
                     "llcc-sm8250-reference", "spss-irq-mask-source-generation",
                     "spss-irq-mask-sm8250-reference", "rpm-stats-offset-source-generation",
                     "rpm-stats-offset-sm8250-reference",
                     "ddr-stats-offset-source-generation",
                     "ddr-stats-offset-sm8250-reference", "geni-hs-source-generation-unit",
                     "geni-hs-source-generation", "geni-hs-sm8250-reference"):
            self.assertIn(name, cases)
        npu = cases["npu-gdsc-reference"]
        self.assertEqual(npu.expected_count, 21)
        self.assertEqual(npu.expected_values["parent_resource_index"], 0xffffffff)
        self.assertIs(npu.expected_values["parent_supply_declared"], False)
        self.assertIs(npu.expected_values["parent_power_connected"], False)
        self.assertEqual(npu.expected_values["hardware_mode_domain_mask"], 0)
        self.assertEqual(npu.expected_lengths,
                         {"migrations": 3, "rejected_migrations": 2,
                          "corrupted_stream_rejections": 2,
                          "migration_sources": 4, "actual_stream_files": 6})
        video = cases["video-gdsc-reference"]
        self.assertEqual(video.expected_count, 22)
        self.assertEqual(video.expected_values["vmstate_payload_bytes"], 142)
        self.assertEqual(video.expected_values["domain_dt_flags"], [1, 1, 3, 3])
        self.assertEqual(video.expected_values["hardware_mode_domain_mask"], 12)
        self.assertEqual(video.expected_values["fanout_consumer_count"], 3)
        self.assertIs(video.expected_values["npu_parent_power_connected"], False)
        self.assertEqual(video.expected_values["gcc_video_ahb_write_mask"], 0x7001)
        self.assertEqual(video.expected_lengths, npu.expected_lengths)
        camcc = cases["camcc-sm8250-reference"]
        self.assertEqual(camcc.expected_count, 41)
        self.assertEqual(camcc.expected_values["vmstate_payload_bytes"], 2579)
        self.assertEqual(camcc.expected_values["register_count"], 236)
        self.assertEqual(camcc.expected_values["sparse_window_count"], 74)
        self.assertEqual(camcc.expected_values["lucid_pll_count"], 4)
        self.assertEqual(camcc.expected_values["zonda_pll_count"], 1)
        self.assertEqual(camcc.expected_values["unknown_external_input_count"], 3)
        self.assertIs(camcc.expected_values["reference_enabled_by_default"], False)
        self.assertIs(camcc.expected_values["sbi_divider_rounds_up"], True)
        self.assertEqual(camcc.expected_lengths, npu.expected_lengths)
        self.assertEqual(cases["camcc-source-generation"].expected_lengths,
                         {"inputs": 8})
        dispcc = cases["dispcc-sm8250-reference"]
        self.assertEqual(dispcc.expected_count, 42)
        self.assertEqual(dispcc.expected_values["vmstate_payload_bytes"], 1676)
        self.assertEqual(dispcc.expected_values["register_count"], 130)
        self.assertEqual(dispcc.expected_values["sparse_window_count"], 39)
        self.assertEqual(dispcc.expected_values["lucid_pll_count"], 2)
        self.assertEqual(dispcc.expected_values["mnd_width8_count"], 2)
        self.assertEqual(dispcc.expected_values["mnd_width16_count"], 4)
        self.assertEqual(dispcc.expected_values["unknown_external_input_count"], 16)
        self.assertEqual(dispcc.expected_values["remote_vote_count"], 2)
        self.assertEqual(dispcc.expected_values["writable_divider_count"], 2)
        self.assertEqual(dispcc.expected_values["read_only_divider_count"], 3)
        self.assertIs(dispcc.expected_values["generic_dividers_round_up"], True)
        self.assertIs(dispcc.expected_values["reference_enabled_by_default"], False)
        self.assertEqual(dispcc.expected_lengths,
                         {"migrations": 3, "rejected_migrations": 2,
                          "corrupted_stream_rejections": 3,
                          "migration_sources": 4, "actual_stream_files": 7})
        self.assertEqual(cases["dispcc-source-generation"].expected_lengths,
                         {"inputs": 9})
        videocc = cases["videocc-sm8250-reference"]
        self.assertEqual(videocc.expected_count, 41)
        self.assertEqual(videocc.expected_values["vmstate_payload_bytes"], 474)
        self.assertEqual(videocc.expected_values["register_count"], 55)
        self.assertEqual(videocc.expected_values["sparse_window_count"], 26)
        self.assertEqual(videocc.expected_values["lucid_pll_count"], 2)
        self.assertEqual(videocc.expected_values["unknown_external_input_count"], 2)
        self.assertEqual(videocc.expected_values["writable_divider_count"], 0)
        self.assertEqual(videocc.expected_values["read_only_divider_count"], 4)
        self.assertEqual(videocc.expected_values["shared_branch_ares_word_count"], 2)
        self.assertEqual(videocc.expected_values["reset_count"], 7)
        self.assertEqual(videocc.expected_values["remote_vote_count"], 4)
        self.assertEqual(videocc.expected_values["video_gdsc_vmstate_payload_bytes"], 142)
        self.assertIs(videocc.expected_values["pll1_v2_fixup_replayed"], True)
        self.assertIs(videocc.expected_values["ares_implies_clock_gating_assumed"], False)
        self.assertIs(videocc.expected_values["generic_dividers_round_up"], True)
        self.assertIs(videocc.expected_values["reference_enabled_by_default"], False)
        self.assertEqual(videocc.expected_lengths, npu.expected_lengths)
        self.assertEqual(cases["videocc-source-generation"].expected_lengths,
                         {"inputs": 10})
        dsi = cases["dsi-pll-7nm-reference"]
        self.assertEqual(dsi.expected_count, 36)
        self.assertEqual(dsi.expected_values["vmstate_payload_bytes"], 2926)
        self.assertEqual(dsi.expected_values["reference_identity"], 0x44534934)
        self.assertEqual(dsi.expected_values["register_count"], 308)
        self.assertEqual(dsi.expected_values["bank_count"], 2)
        self.assertEqual(dsi.expected_values["sparse_window_count"], 16)
        self.assertEqual(dsi.expected_values["mapped_bytes"], 1232)
        self.assertEqual(dsi.expected_values["output_clock_count"], 52)
        self.assertEqual(dsi.expected_values["connected_input_clock_count"], 1)
        self.assertEqual(dsi.expected_values["mdss_vmstate_payload_bytes"], 64)
        self.assertIs(dsi.expected_values["reference_enabled_by_default"], False)
        self.assertIs(dsi.expected_values["native_kernel_probe_observed"], False)
        self.assertIs(dsi.expected_values["runtime_xo_change_tested"], True)
        self.assertIs(dsi.expected_values["generic_dividers_round_up"], True)
        self.assertEqual(dsi.expected_lengths,
                         {"migrations": 3, "rejected_migrations": 2,
                          "corrupted_stream_rejections": 4,
                          "migration_sources": 4, "actual_stream_files": 8})
        self.assertEqual(cases["dsi-pll-source-generation"].expected_lengths,
                         {"inputs": 13})
        self.assertEqual(cases["dp-pll-source-generation"].expected_lengths,
                         {"inputs": 17})
        dp = cases["dp-pll-7nm-reference"]
        self.assertEqual(dp.expected_count, 36)
        self.assertEqual(dp.expected_values["vmstate_payload_bytes"], 791)
        self.assertEqual(dp.expected_values["reference_identity"], 0x44503731)
        self.assertEqual(dp.expected_values["register_count"], 73)
        self.assertEqual(dp.expected_values["region_count"], 4)
        self.assertEqual(dp.expected_values["sparse_window_count"], 42)
        self.assertEqual(dp.expected_values["mapped_bytes"], 292)
        self.assertEqual(dp.expected_values["output_clock_count"], 6)
        self.assertEqual(dp.expected_values["connected_input_clock_count"], 1)
        self.assertEqual(dp.expected_values["dispcc_carrier_connection_count"], 2)
        self.assertEqual(dp.expected_values["ccf_rate_scale"], 1000)
        self.assertEqual(dp.expected_values["late_phy_wait_ns"], 2000000)
        self.assertEqual(dp.expected_values["first_observation_qom_get_count"], 304)
        self.assertEqual(dp.expected_values["mdss_vmstate_payload_bytes"], 64)
        self.assertIs(dp.expected_values["reference_enabled_by_default"], False)
        self.assertIs(dp.expected_values["native_kernel_probe_observed"], False)
        self.assertIs(dp.expected_values["runtime_xo_change_tested"], True)
        self.assertIs(dp.expected_values["frequency_checks_use_exact_clock_period"], True)
        self.assertEqual(dp.expected_lengths,
                         {"checks": 36, "migrations": 4, "rejected_migrations": 2,
                          "corrupted_stream_rejections": 4,
                          "migration_sources": 5, "actual_stream_files": 9})
        self.assertEqual(cases["llcc-source-generation"].expected_lengths,
                         {"inputs": 8})
        llcc = cases["llcc-sm8250-reference"]
        self.assertEqual(llcc.expected_count, 32)
        self.assertEqual(llcc.expected_values["reference_identity"], 0x4c4c4332)
        self.assertEqual(llcc.expected_values["vmstate_payload_bytes"], 783)
        self.assertEqual(llcc.expected_values["bank_count"], 4)
        self.assertEqual(llcc.expected_values["slice_count"], 16)
        self.assertEqual(llcc.expected_values["register_count"], 71)
        self.assertEqual(llcc.expected_values["mapped_word_count"], 349)
        self.assertEqual(llcc.expected_values["sparse_window_count"], 139)
        self.assertEqual(llcc.expected_values["mapped_bytes"], 1396)
        self.assertEqual(llcc.expected_values["first_observation_qom_get_count"], 313)
        self.assertEqual(llcc.expected_values["transition_delay_ns"], 1000)
        self.assertEqual(llcc.expected_values["provider_count"], 0)
        self.assertIs(llcc.expected_values["reference_enabled_by_default"], False)
        self.assertIs(llcc.expected_values["physical_bank_count_measured"], False)
        self.assertIs(llcc.expected_values["hardware_version_known"], False)
        self.assertIs(llcc.expected_values["memory_controller_count_known"], False)
        self.assertIs(llcc.expected_values["native_kernel_probe_observed"], False)
        self.assertEqual(llcc.expected_lengths,
                         {"checks": 32, "migrations": 4, "rejected_migrations": 2,
                          "corrupted_stream_rejections": 4,
                          "migration_sources": 5, "actual_stream_files": 9})
        rpmh = cases["rpmh-wait-mask-reference"].expected_values
        self.assertEqual(rpmh["vmstate_version"], 3)
        self.assertEqual(rpmh["vmstate_minimum_version"], 2)
        self.assertEqual(rpmh["main_payload_bytes_with_default_clock"], 19424)
        self.assertEqual(rpmh["subsection_payload_bytes"], 24)

    def test_spmi_pmic_gate_requires_exactly_twenty_six_checks(self):
        args = SimpleNamespace(suite="components", qemu=Path("/test/qemu"),
                               build_dir=Path("/test/build"), kernel=None)
        cases = ci.plan(args, Path("/test/runtime"))
        case = next(item for item in cases if item.name == "spmi-pmic-arb")
        self.assertEqual(case.expected_count, 26)
        self.assertEqual(case.count_field, "checks")
        self.assertIn(str(ci.ROOT / "tb371fc/tests/test_spmi_pmic_arb.py"),
                      case.command)
        with tempfile.TemporaryDirectory(prefix="tbci-spmi-count-") as directory:
            report = Path(directory) / "result.json"
            receipt_case = copy.copy(case)
            receipt_case.result = str(report)
            for count in (25, 26, 27):
                report.write_text(json.dumps({"passed": True, "checks": [
                    {"name": "spmi-check-" + str(index), "passed": True}
                    for index in range(count)]}))
                if count == 26:
                    self.assertEqual(ci.judge(receipt_case, report)["check_count"], 26)
                else:
                    with self.subTest(count=count), self.assertRaises(ValueError):
                        ci.judge(receipt_case, report)

    def test_spmi_route_requires_real_unintercepted_transfer(self):
        args = SimpleNamespace(suite="all", qemu=Path("/test/qemu"),
                               build_dir=Path("/test/build"), kernel=None)
        cases = ci.plan(args, Path("/test/runtime"))
        self.assertEqual(len(cases), 117)
        matches = [case for case in cases if case.name == "spmi-pdc-gic-route"]
        self.assertEqual(len(matches), 1)
        case = matches[0]
        self.assertEqual(case.expected_count, 8)
        self.assertEqual(case.expected_lengths, {"migrations": 1})
        self.assertEqual(case.expected_values,
                         {"all_passed": True, "expected_checks": 8,
                          "output_interception_installed": False})
        self.assertIn(str(ci.ROOT / "tb371fc/tests/test_spmi_pdc_route.py"),
                      case.command)

    def test_aop_reference_gate_requires_actual_migration_outcomes(self):
        args = SimpleNamespace(suite="components", qemu=Path("/test/qemu"),
                               build_dir=Path("/test/build"), kernel=None)
        matches = [case for case in ci.plan(args, Path("/test/runtime"))
                   if case.name == "aop-reference-peer"]
        self.assertEqual(len(matches), 1)
        case = matches[0]
        self.assertEqual(case.expected_count, 30)
        self.assertEqual(case.expected_lengths,
                         {"migrations": 6, "rejected_migrations": 2})
        self.assertEqual(case.expected_values["completed_migrations"], 6)
        self.assertEqual(case.expected_values["rejected_migration_attempts"], 2)
        self.assertIs(case.expected_values["ipcc_output_intercepted"], False)
        self.assertIs(case.expected_values["guest_cpu_executed"], False)

    def test_ipcc_gate_requires_sixteen_real_checks(self):
        args = SimpleNamespace(suite="components", qemu=Path("/test/qemu"),
                               build_dir=Path("/test/build"), kernel=None)
        matches = [case for case in ci.plan(args, Path("/test/runtime"))
                   if case.name == "ipcc-messages"]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].expected_count, 16)
        self.assertEqual(matches[0].verdict, "passed")

    def test_pdc_gates_require_eighteen_tests_and_ten_migration_checks(self):
        args = SimpleNamespace(suite="components", qemu=Path("/test/qemu"),
                               build_dir=Path("/test/build"), kernel=None)
        cases = {case.name: case for case in ci.plan(args, Path("/test/runtime"))}
        self.assertEqual(cases["pdc-c-qtest"].tap_count, 18)
        self.assertEqual(cases["pdc-c-qtest"].result, "tap")
        self.assertEqual(cases["pdc-migration"].expected_count, 10)
        self.assertEqual(cases["pdc-migration"].verdict, "all_passed")

    def test_dcc_gate_requires_all_seventeen_real_checks(self):
        args = SimpleNamespace(suite="components", qemu=Path("/test/qemu"),
                               build_dir=Path("/test/build"), kernel=None)
        matches = [case for case in ci.plan(args, Path("/test/runtime"))
                   if case.name == "dcc-capture"]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].expected_count, 17)
        self.assertEqual(matches[0].verdict, "passed")
        self.assertIn(str(ci.ROOT / "tb371fc/tests/test_dcc.py"),
                      matches[0].command)

    def test_linux_empty_ufs_gate_keeps_controller_and_omits_lun(self):
        args = SimpleNamespace(suite="linux", qemu=Path("/test/qemu"),
                               build_dir=Path("/test/build"), kernel=None)
        matches = [case for case in ci.plan(args, Path("/test/runtime"))
                   if case.name == "linux-console-empty-ufs"]
        self.assertEqual(len(matches), 1)
        case = matches[0]
        self.assertIn("--without-ufs-lu", case.command)
        self.assertNotIn("ufs-enabled=off", " ".join(case.command))
        self.assertEqual(case.expected_count, 8)
        self.assertEqual(case.expected_values["ufs_fixture"],
                         {"populated": False, "kind": "none", "bytes": 0})

    def test_console_gates_require_guest_initiated_shutdown(self):
        args = SimpleNamespace(suite="all", qemu=Path("/test/qemu"),
                               build_dir=Path("/test/build"), kernel=None)
        cases = {case.name: case for case in ci.plan(args, Path("/test/runtime"))}
        self.assertIn("console-boot-verdict-unit", cases)
        for name in ("linux-console-userspace", "linux-console-empty-ufs"):
            self.assertIs(cases[name].expected_values["guest_shutdown_observed"], True)
            self.assertEqual(cases[name].expected_values["validation_errors"], [])

    def test_linux_plans_require_rpmh_driver_and_host_evidence(self):
        for suite in ("linux", "all"):
            with self.subTest(suite=suite):
                args = SimpleNamespace(suite=suite, qemu=Path("/test/qemu"),
                                       build_dir=Path("/test/build"), kernel=None)
                matches = [case for case in ci.plan(args, Path("/test/runtime"))
                           if case.name == "linux-ufs-rpmh"]
                self.assertEqual(len(matches), 1)
                case = matches[0]
                self.assertIn("--require-rpmh", case.command)
                self.assertEqual(case.command[case.command.index("--machine") + 1],
                                 "tb371fc,rpmh-profile=reference")
                self.assertEqual(case.expected_count, 23)
                self.assertEqual(case.count_field, "guest_checks")
                self.assertEqual(case.expected_values,
                                 {"host_verified_disk_payload": True,
                                  "require_rpmh": True, "expected_guest_checks": 23})

    def test_linux_runtime_pm_rejects_incomplete_wake_evidence(self):
        args = SimpleNamespace(suite="linux", qemu=Path("/test/qemu"),
                               build_dir=Path("/test/build"), kernel=None)
        cases = ci.plan(args, Path("/test/runtime"))
        self.assertEqual(len(cases), 5)
        case = next(case for case in cases
                    if case.name == "linux-ufs-runtime-pm")
        self.assertEqual(case.expected_count, 40)
        self.assertEqual(case.count_field, "guest_checks")
        with tempfile.TemporaryDirectory(prefix="tbci-rpm-", dir="/tmp") as d:
            receipt = Path(d) / "result.json"
            case.result = str(receipt)
            valid = {
                "passed": True,
                "guest_checks": [["PASS", f"synthetic_{i}", "0"] for i in range(40)],
                "inputs_unchanged": True, "qemu_exit_code": 0,
                "kernel_failure_lines": [],
                "guest_verdicts": [["PASS", "40", "0"]],
                "host_sleep_checks": {
                    "vm_remains_running": True,
                    "ufs_link_hibern8": True,
                    "core_clock_gated": True,
                    "iface_clock_gated": True,
                    "unipro_clock_gated": True},
                "host_observations": [{}, {}, {}],
                "system_suspend_tested": False,
                "inflight_checkpoint_tested": False,
            }
            receipt.write_text(json.dumps(valid))
            ci.judge(case, receipt)
            for key, invalid in (
                    ("inputs_unchanged", False),
                    ("qemu_exit_code", 1),
                    ("kernel_failure_lines", ["I/O error"]),
                    ("guest_verdicts", [["PASS", "39", "0"]]),
                    ("host_sleep_checks", {}),
                    ("host_sleep_checks",
                     dict(valid["host_sleep_checks"], core_clock_gated=False)),
                    ("host_observations", [{}, {}]),
                    ("guest_checks", valid["guest_checks"][:-1]),
                    ("guest_checks", [["PASS", "duplicate", "0"]] * 40),
                    ("guest_checks", [["PASS", f"synthetic_{i}", "bad"] for i in range(40)]),
                    ("guest_checks", [["PASS", f"synthetic_{i}"] for i in range(40)])):
                with self.subTest(field=key, invalid=invalid):
                    receipt.write_text(json.dumps(dict(valid, **{key: invalid})))
                    with self.assertRaises(ValueError):
                        ci.judge(case, receipt)

    def test_counter_plan_accepts_empty_error_list_and_rejects_errors(self):
        args = SimpleNamespace(suite="components", qemu=Path("/test/qemu"),
                               build_dir=Path("/test/build"), kernel=None)
        case = next(case for case in ci.plan(args, Path("/test/runtime"))
                    if case.name == "counter-arithmetic")
        self.assertEqual(case.expected_values, {"cases": 1848, "errors": []})
        with tempfile.TemporaryDirectory(prefix="tbci-counter-", dir="/tmp") as d:
            receipt = Path(d) / "result.json"
            case.result = str(receipt)
            receipt.write_text(json.dumps({
                "passed": True, "cases": 1848, "errors": []}))
            ci.judge(case, receipt)
            receipt.write_text(json.dumps({
                "passed": True, "cases": 1848, "errors": [{"case": "mismatch"}]}))
            with self.assertRaises(ValueError):
                ci.judge(case, receipt)

    def test_component_plans_require_boot_resources_receipt(self):
        for suite in ("components", "all"):
            with self.subTest(suite=suite):
                args = SimpleNamespace(suite=suite, qemu=Path("/test/qemu"),
                                       build_dir=Path("/test/build"), kernel=None)
                matches = [case for case in ci.plan(args, Path("/test/runtime"))
                           if case.name == "boot-resources"]
                self.assertEqual(len(matches), 1)
                case = matches[0]
                self.assertIn(str(ci.ROOT / "tb371fc/tests/test_boot_resources.py"),
                              case.command)
                self.assertEqual(case.expected_count, 7)
                self.assertEqual(case.count_field, "checks")
                self.assertEqual(case.verdict, "passed")
                output = Path(case.command[case.command.index("--out") + 1])
                self.assertEqual(Path(case.result), output / "result.json")
                qemu = case.command[case.command.index("--qemu") + 1]
                self.assertEqual(qemu, str(args.qemu))


    def test_spss_contract_requires_complete_bounded_receipts(self):
        args = SimpleNamespace(suite="components", qemu=Path("/test/qemu"),
                               build_dir=Path("/test/build"), kernel=None)
        cases = {item.name: item for item in ci.plan(args, Path("/test/runtime"))}
        generation = cases["spss-irq-mask-source-generation"]
        self.assertEqual(generation.expected_count, 2)
        self.assertEqual(generation.expected_lengths, {"inputs": 2})
        self.assertEqual(generation.expected_values,
                         {"schema": "tb371fc-spss-irq-mask-generation-v1",
                          "source_pins_verified": True})
        case = cases["spss-irq-mask-sm8250-reference"]
        self.assertEqual(case.expected_count, 21)
        self.assertEqual(case.expected_values, {'schema': 'tb371fc-spss-irq-mask-sm8250-v1',
                          'suite': 'spss-irq-mask-sm8250-reference',
                          'expected_checks': 21,
                          'expected_completed_migrations': 3,
                          'expected_rejected_migrations': 2,
                          'expected_corrupted_stream_rejections': 6,
                          'expected_unmodified_streams': 4,
                          'expected_stream_files': 10,
                          'vmstate_version': 1,
                          'vmstate_minimum_version': 1,
                          'vmstate_payload_bytes': 25,
                          'reference_identity': 1397771569,
                          'physical_base': 25694248,
                          'register_count': 1,
                          'sparse_window_count': 1,
                          'mapped_bytes': 4,
                          'first_observation_qom_get_count': 18,
                          'irq_output_count': 0,
                          'input_clock_count': 0,
                          'output_clock_count': 0,
                          'timer_count': 0,
                          'reference_enabled_by_default': False,
                          'readback_supported': False,
                          'ready_modeled': False,
                          'firmware_modeled': False,
                          'pas_modeled': False,
                          'hardware_reset_value_known': False,
                          'programmed_zero_distinct_from_unknown': True,
                          'source_probe_mask': 4244635647,
                          'guest_cpu_executed': False,
                          'native_kernel_probe_observed': False,
                          'android_boot_passed': False,
                          'binary_unchanged': True})
        self.assertEqual(case.expected_lengths,
                         {"checks": 21, "migrations": 3, "rejected_migrations": 2,
                          "corrupted_stream_rejections": 6,
                          "migration_sources": 4, "actual_stream_files": 10})
        with tempfile.TemporaryDirectory(prefix="tbci-spss-", dir="/tmp") as directory:
            path = Path(directory)/"result.json"
            case.result = str(path)
            valid = {**case.expected_values, "passed": True,
                     "checks": [{"name": f"synthetic_{i}", "passed": True} for i in range(21)],
                     "migrations": [{} for _ in range(3)],
                     "rejected_migrations": [{} for _ in range(2)],
                     "corrupted_stream_rejections": [{} for _ in range(6)],
                     "migration_sources": [{} for _ in range(4)],
                     "actual_stream_files": [{} for _ in range(10)]}
            path.write_text(json.dumps(valid))
            ci.judge(case, path)
            for key, value in (
                    ("checks", valid["checks"][:-1]),
                    ("checks", [{"name": "duplicate", "passed": True}] * 21),
                    ("migrations", [{}, {}]),
                    ("rejected_migrations", [{}]),
                    ("corrupted_stream_rejections", [{}] * 5),
                    ("migration_sources", [{}] * 3),
                    ("actual_stream_files", [{}] * 9),
                    ("vmstate_payload_bytes", 24),
                    ("reference_identity", 0x53504d30),
                    ("first_observation_qom_get_count", 17),
                    ("first_observation_qom_get_count", True),
                    ("readback_supported", True), ("ready_modeled", True),
                    ("firmware_modeled", True), ("pas_modeled", True),
                    ("hardware_reset_value_known", True),
                    ("programmed_zero_distinct_from_unknown", False),
                    ("native_kernel_probe_observed", True), ("binary_unchanged", False)):
                with self.subTest(field=key, value=value):
                    path.write_text(json.dumps(dict(valid, **{key: value})))
                    with self.assertRaises(ValueError):
                        ci.judge(case, path)

    def test_spss_additions_preserve_all_prior_98_contracts_and_order(self):
        # Exact normalized plan at parent 7372681; omit the SPSS and later offset additions.
        args = SimpleNamespace(suite="all", qemu=Path("/test/qemu"),
                               build_dir=Path("/test/build"), kernel=None)
        retained = []
        cases = ci.plan(args, Path("/test/runtime"))
        for case in cases:
            if case.name in {"spss-irq-mask-source-generation", "spss-irq-mask-sm8250-reference",
                             "rpm-stats-offset-source-generation", "rpm-stats-offset-sm8250-reference",
                             "ddr-stats-offset-source-generation", "ddr-stats-offset-sm8250-reference",
                                   "geni-hs-source-generation-unit", "geni-hs-source-generation",
                                   "geni-hs-sm8250-reference", "qce-bam-source-generation",
                                   "qce-bam-safety", "qce-bam-reference", "spmi-debug-fuse-reference", "geni-i2c-reference", "npu-gdsc-pending-reference", "ras-zero-records-compat", "dsu-pmu-cycle-only", "prng-virtual", "spmi-adc5-reference"}:
                continue
            def normalize(value):
                if isinstance(value, Path):
                    value = str(value)
                if isinstance(value, str):
                    for other in cases:
                        physical, token = str(other.fixture), "@FIXTURE:"+other.name+"@"
                        value = token if value == physical else value.replace(physical+"/", token+"/")
                    return value.replace(str(ci.ROOT), "@ROOT@").replace(sys.executable, "@PYTHON@")
                if isinstance(value, list):
                    return [normalize(item) for item in value]
                if isinstance(value, dict):
                    return {key: normalize(item) for key, item in value.items()}
                return value
            retained.append(normalize(historical_case_fields(case)))
        self.assertEqual(len(retained), 98)
        fingerprint = hashlib.sha256(json.dumps(retained, sort_keys=True,
                                                separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(fingerprint, "236cf17162708a517e96043c3aa82c4ef9347caa202de8011d70c406fdeda431")



    def test_rpm_stats_offset_contract_rejects_missing_or_false_boundaries(self):
        args = SimpleNamespace(suite="components", qemu=Path("/test/qemu"),
                               build_dir=Path("/test/build"), kernel=None)
        cases = {item.name: item for item in ci.plan(args, Path("/test/runtime"))}
        generation = cases["rpm-stats-offset-source-generation"]
        self.assertEqual(generation.expected_count, 2)
        self.assertEqual(generation.expected_lengths, {"inputs": 4})
        self.assertEqual(generation.expected_values,
                         {"schema": "tb371fc-rpm-stats-offset-generation-v1",
                          "source_pins_verified": True})
        case = cases["rpm-stats-offset-sm8250-reference"]
        self.assertEqual(case.expected_count, 20)
        self.assertEqual(case.expected_values, {'schema': 'tb371fc-rpm-stats-offset-sm8250-v1',
                          'suite': 'rpm-stats-offset-sm8250-reference',
                          'expected_checks': 20,
                          'expected_completed_migrations': 2,
                          'expected_rejected_migrations': 2,
                          'expected_corrupted_stream_rejections': 6,
                          'expected_unmodified_streams': 2,
                          'expected_stream_files': 8,
                          'vmstate_version': 1,
                          'vmstate_minimum_version': 1,
                          'vmstate_payload_bytes': 24,
                          'reference_identity': 1381191473,
                          'physical_base': 205455364,
                          'register_count': 1,
                          'sparse_window_count': 1,
                          'mapped_bytes': 4,
                          'source_offset_value': 983112,
                          'first_observation_qom_get_count': 17,
                          'irq_output_count': 0,
                          'input_clock_count': 0,
                          'output_clock_count': 0,
                          'timer_count': 0,
                          'reference_enabled_by_default': False,
                          'readonly_offset_register': True,
                          'mutable_device_state': False,
                          'migration_destination_device_state_dirtied': False,
                          'migration_destination_ram_witness_dirtied': True,
                          'stats_payload_modeled': False,
                          'ddr_offset_modeled': False,
                          'firmware_modeled': False,
                          'ready_modeled': False,
                          'guest_cpu_executed': False,
                          'native_kernel_probe_observed': False,
                          'android_boot_passed': False,
                          'binary_unchanged': True})
        self.assertEqual(case.expected_lengths, {'checks': 20,
                          'migrations': 2,
                          'rejected_migrations': 2,
                          'corrupted_stream_rejections': 6,
                          'migration_sources': 2,
                          'actual_stream_files': 8})
        with tempfile.TemporaryDirectory(prefix="tbci-rpmoff-", dir="/tmp") as directory:
            path = Path(directory) / "result.json"
            case.result = str(path)
            valid = {**case.expected_values, "passed": True,
                     "checks": [{"name": f"synthetic_{i}", "passed": True} for i in range(20)],
                     "migrations": [{} for _ in range(2)],
                     "rejected_migrations": [{} for _ in range(2)],
                     "corrupted_stream_rejections": [{} for _ in range(6)],
                     "migration_sources": [{} for _ in range(2)],
                     "actual_stream_files": [{} for _ in range(8)]}
            path.write_text(json.dumps(valid))
            ci.judge(case, path)
            for key, value in (
                    ("checks", valid["checks"][:-1]),
                    ("checks", [{"name": "duplicate", "passed": True}] * 20),
                    ("migrations", [{}]), ("rejected_migrations", [{}]),
                    ("corrupted_stream_rejections", [{}] * 5),
                    ("migration_sources", [{}]), ("actual_stream_files", [{}] * 7),
                    ("vmstate_payload_bytes", 25), ("reference_identity", 0x52534f30),
                    ("source_offset_value", 0x000f0049), ("mapped_bytes", 0x1000),
                    ("first_observation_qom_get_count", 16),
                    ("first_observation_qom_get_count", True),
                    ("readonly_offset_register", False), ("mutable_device_state", True),
                    ("migration_destination_device_state_dirtied", True),
                    ("migration_destination_ram_witness_dirtied", False),
                    ("stats_payload_modeled", True), ("ddr_offset_modeled", True),
                    ("firmware_modeled", True), ("ready_modeled", True),
                    ("native_kernel_probe_observed", True), ("android_boot_passed", True),
                    ("binary_unchanged", False)):
                with self.subTest(field=key, value=value):
                    path.write_text(json.dumps(dict(valid, **{key: value})))
                    with self.assertRaises(ValueError):
                        ci.judge(case, path)

    def test_rpm_stats_offset_preserves_all_prior_100_contracts_and_order(self):
        # Every field and order position in the exact merged SPSS baseline.
        args = SimpleNamespace(suite="all", qemu=Path("/test/qemu"),
                               build_dir=Path("/test/build"), kernel=None)
        retained = []
        cases = ci.plan(args, Path("/test/runtime"))
        for case in cases:
            if case.name in {"rpm-stats-offset-source-generation", "rpm-stats-offset-sm8250-reference",
                             "ddr-stats-offset-source-generation", "ddr-stats-offset-sm8250-reference",
                                   "geni-hs-source-generation-unit", "geni-hs-source-generation",
                                   "geni-hs-sm8250-reference", "qce-bam-source-generation",
                                   "qce-bam-safety", "qce-bam-reference", "spmi-debug-fuse-reference", "geni-i2c-reference", "npu-gdsc-pending-reference", "ras-zero-records-compat", "dsu-pmu-cycle-only", "prng-virtual", "spmi-adc5-reference"}:
                continue
            def normalize(value):
                if isinstance(value, Path):
                    value = str(value)
                if isinstance(value, str):
                    for other in cases:
                        physical, token = str(other.fixture), "@FIXTURE:" + other.name + "@"
                        value = token if value == physical else value.replace(physical + "/", token + "/")
                    return value.replace(str(ci.ROOT), "@ROOT@").replace(sys.executable, "@PYTHON@")
                if isinstance(value, list):
                    return [normalize(item) for item in value]
                if isinstance(value, dict):
                    return {key: normalize(item) for key, item in value.items()}
                return value
            retained.append(normalize(historical_case_fields(case)))
        self.assertEqual(len(retained), 100)
        fingerprint = hashlib.sha256(json.dumps(retained, sort_keys=True,
                                                separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(fingerprint, "f3e2936eebaebc2c9dff845cea2e426c359d62369c331a32077c84545fdd399d")


    def test_ddr_stats_offset_contract_and_prior_102_contracts(self):
        args = SimpleNamespace(suite="components", qemu=Path("/test/qemu"),
                               build_dir=Path("/test/build"), kernel=None)
        cases = {item.name: item for item in ci.plan(args, Path("/test/runtime"))}
        generation = cases["ddr-stats-offset-source-generation"]
        self.assertEqual(generation.expected_count, 2)
        self.assertEqual(generation.expected_lengths, {"inputs": 4})
        self.assertEqual(generation.expected_values,
                         {"schema": "tb371fc-ddr-stats-offset-generation-v1",
                          "source_pins_verified": True})
        case = cases["ddr-stats-offset-sm8250-reference"]
        self.assertEqual(case.expected_count, 20)
        self.assertEqual(case.expected_values, {'schema': 'tb371fc-ddr-stats-offset-sm8250-v1',
                          'suite': 'ddr-stats-offset-sm8250-reference',
                          'expected_checks': 20,
                          'expected_completed_migrations': 2,
                          'expected_rejected_migrations': 2,
                          'expected_corrupted_stream_rejections': 6,
                          'expected_unmodified_streams': 2,
                          'expected_stream_files': 8,
                          'vmstate_version': 1,
                          'vmstate_minimum_version': 1,
                          'vmstate_payload_bytes': 24,
                          'reference_identity': 1146310449,
                          'physical_base': 205455388,
                          'register_count': 1,
                          'sparse_window_count': 1,
                          'mapped_bytes': 4,
                          'reference_window_mapped_only_when_enabled': True,
                          'default_off_mapped_bytes': 0,
                          'source_offset_value': 983224,
                          'first_observation_qom_get_count': 17,
                          'irq_output_count': 0,
                          'input_clock_count': 0,
                          'output_clock_count': 0,
                          'timer_count': 0,
                          'reference_enabled_by_default': False,
                          'readonly_offset_register': True,
                          'mutable_device_state': False,
                          'migration_destination_device_state_dirtied': False,
                          'migration_destination_ram_witness_dirtied': True,
                          'stats_payload_modeled': False,
                          'rpm_offset_modeled': False,
                          'firmware_modeled': False,
                          'ready_modeled': False,
                          'guest_cpu_executed': False,
                          'native_kernel_probe_observed': False,
                          'android_boot_passed': False,
                          'binary_unchanged': True})
        self.assertEqual(case.expected_lengths, {'checks': 20,
                          'migrations': 2,
                          'rejected_migrations': 2,
                          'corrupted_stream_rejections': 6,
                          'migration_sources': 2,
                          'actual_stream_files': 8})
        with tempfile.TemporaryDirectory(prefix="tbci-ddroff-", dir="/tmp") as directory:
            path = Path(directory) / "result.json"
            case.result = str(path)
            valid = {**case.expected_values, "passed": True,
                     "checks": [{"name": f"synthetic_{i}", "passed": True} for i in range(20)],
                     "migrations": [{} for _ in range(2)],
                     "rejected_migrations": [{} for _ in range(2)],
                     "corrupted_stream_rejections": [{} for _ in range(6)],
                     "migration_sources": [{} for _ in range(2)],
                     "actual_stream_files": [{} for _ in range(8)]}
            path.write_text(json.dumps(valid))
            ci.judge(case, path)
            for key, value in (
                    ("checks", valid["checks"][:-1]),
                    ("checks", [{"name": "duplicate", "passed": True}] * 20),
                    ("migrations", [{}]), ("rejected_migrations", [{}]),
                    ("corrupted_stream_rejections", [{}] * 5),
                    ("migration_sources", [{}]), ("actual_stream_files", [{}] * 7),
                    ("vmstate_payload_bytes", 25), ("reference_identity", 0x44534f30),
                    ("source_offset_value", 0x000f00b9), ("mapped_bytes", 0x1000),
                    ("physical_base", 0x0c3f0004),
                    ("reference_window_mapped_only_when_enabled", False),
                    ("default_off_mapped_bytes", 4),
                    ("first_observation_qom_get_count", 16),
                    ("first_observation_qom_get_count", True),
                    ("readonly_offset_register", False), ("mutable_device_state", True),
                    ("migration_destination_device_state_dirtied", True),
                    ("migration_destination_ram_witness_dirtied", False),
                    ("stats_payload_modeled", True), ("rpm_offset_modeled", True),
                    ("firmware_modeled", True), ("ready_modeled", True),
                    ("native_kernel_probe_observed", True), ("android_boot_passed", True),
                    ("binary_unchanged", False)):
                with self.subTest(field=key, value=value):
                    path.write_text(json.dumps(dict(valid, **{key: value})))
                    with self.assertRaises(ValueError):
                        ci.judge(case, path)
            for key in case.expected_values:
                with self.subTest(missing_required_field=key):
                    incomplete = dict(valid)
                    del incomplete[key]
                    path.write_text(json.dumps(incomplete))
                    with self.assertRaises(ValueError):
                        ci.judge(case, path)

        # Exact 102-case plan at the merged, qualified RPM parent 420819d.
        # Fixture numbering alone may shift after inserting the two DDR cases.
        args.suite = "all"
        all_cases = ci.plan(args, Path("/test/runtime"))
        retained = []
        for prior_case in all_cases:
            if prior_case.name in {"ddr-stats-offset-source-generation",
                                   "ddr-stats-offset-sm8250-reference",
                                   "geni-hs-source-generation-unit", "geni-hs-source-generation",
                                   "geni-hs-sm8250-reference", "qce-bam-source-generation",
                                   "qce-bam-safety", "qce-bam-reference", "spmi-debug-fuse-reference", "geni-i2c-reference", "npu-gdsc-pending-reference", "ras-zero-records-compat", "dsu-pmu-cycle-only", "prng-virtual", "spmi-adc5-reference"}:
                continue
            def normalize(value):
                if isinstance(value, Path):
                    value = str(value)
                if isinstance(value, str):
                    for other in all_cases:
                        physical, token = str(other.fixture), "@FIXTURE:" + other.name + "@"
                        value = token if value == physical else value.replace(physical + "/", token + "/")
                    return value.replace(str(ci.ROOT), "@ROOT@").replace(sys.executable, "@PYTHON@")
                if isinstance(value, list):
                    return [normalize(item) for item in value]
                if isinstance(value, dict):
                    return {key: normalize(item) for key, item in value.items()}
                return value
            retained.append(normalize(historical_case_fields(prior_case)))
        self.assertEqual(len(retained), 102)
        fingerprint = hashlib.sha256(json.dumps(retained, sort_keys=True,
                                                separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(fingerprint, "0a79a2016adabe1fd08f97415f8e55de023316738737d876606a60039ee991f6")


class GeniContractTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="tbci-geni-", dir="/tmp"))
        args = SimpleNamespace(suite="all", qemu=Path("/test/qemu"),
                               build_dir=Path("/test/build"), kernel=None)
        self.plan = ci.plan(args, self.root / "runtime")
        self.cases = {case.name: case for case in self.plan}

    def check(self, case, data, *, reject=False):
        path = Path(case.result)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))
        if reject:
            with self.assertRaises(ValueError):
                ci.judge(case, path)
        else:
            return ci.judge(case, path)

    def baseline(self, case):
        value = copy.deepcopy(case.expected_values)
        value.update(passed=True, checks=[{"name": f"check-{i}", "passed": True}
                                          for i in range(case.expected_count)])
        for key, count in case.expected_lengths.items():
            if key != "checks":
                value[key] = [{} for _ in range(count)]
        return value

    def test_source_contract_rejects_false_missing_and_duplicated_negatives(self):
        case = self.cases["geni-hs-source-generation"]
        unit = self.cases["geni-hs-source-generation-unit"]
        self.assertEqual(unit.result, "exit")
        self.assertTrue(unit.command[-1].endswith("/test_geni_hs_sm8250_generation.py"))
        self.assertEqual(case.expected_count, 2)
        self.assertEqual(case.expected_lengths,
                         {"checks": 2, "inputs": 19, "negative_checks": 51, "reference_inputs": 2})
        self.assertEqual(case.expected_values["generated_contract"]["constants"]["GENI_HS_MAIN_FW_REVISION"], 0x201)
        self.assertEqual(case.expected_values["generated_contract"]["constants"]["GENI_HS_WRAPPER_VERSION"], 0x20050000)
        value = self.baseline(case)
        value["negative_checks"] = [
            {"category": category, "name": f"negative-{i}", "rejected": True,
             "rejection_reason": "Rejected at the intended fixture boundary"}
            for category, count in value["negative_counts"].items() for i in range(count)]
        self.assertEqual(self.check(case, value)["check_count"], 2)
        for key in case.expected_values:
            changed = copy.deepcopy(value)
            del changed[key]
            with self.subTest(missing=key):
                self.check(case, changed, reject=True)
        for key in case.expected_lengths:
            changed = copy.deepcopy(value)
            changed[key].pop()
            with self.subTest(short=key):
                self.check(case, changed, reject=True)
        for wrong in (False, 1, "true", None):
            changed = copy.deepcopy(value)
            changed["negative_checks"][0]["rejected"] = wrong
            with self.subTest(rejected=wrong):
                self.check(case, changed, reject=True)
        for field, wrong in (("category", "unknown"), ("name", ""), ("rejection_reason", "")):
            changed = copy.deepcopy(value)
            changed["negative_checks"][0][field] = wrong
            with self.subTest(field=field):
                self.check(case, changed, reject=True)
        changed = copy.deepcopy(value)
        changed["negative_checks"][1] = copy.deepcopy(changed["negative_checks"][0])
        self.check(case, changed, reject=True)
        for field in ("error", "traceback"):
            changed = copy.deepcopy(value)
            changed[field] = ""
            self.check(case, changed, reject=True)
        changed = copy.deepcopy(value)
        changed["generated_contract"]["constant_count"] = True
        self.check(case, changed, reject=True)
        changed = copy.deepcopy(value)
        changed["private_binary_review_publicly_reproduced"] = True
        self.check(case, changed, reject=True)

    def test_compiled_contract_rejects_early_io_partial_and_repaired_migrations(self):
        case = self.cases["geni-hs-sm8250-reference"]
        self.assertEqual(case.expected_count, 55)
        self.assertEqual(case.timeout, 900)
        self.assertEqual(case.expected_values["vmstate_payload_bytes"], 16608)
        self.assertEqual(case.expected_values["first_observation_qom_get_count"], 49)
        value = self.baseline(case)
        first = {"first_qom_get_count": 49, "repeated_qom_get_count": 49,
                 "device_mmio_delta_before_observations": 0,
                 "any_memory_delta_before_observations": 0, "cont_delta_before_observations": 0,
                 "first_world_includes_both_engines": True,
                 "no_backend_consumption_or_output_observed": True,
                 "ram_loaded_after_two_worlds_before_cont": True}
        value["migrations"] = [{"passed": True, "source_status": "completed", "target_status": "completed",
                                "continued_after_restore": True, "complete_hs_wire_bytes_verified": 16608,
                                "complete_legacy_wire_bytes_verified": 16587,
                                "first_target_observation": copy.deepcopy(first)} for _ in range(2)]
        rejected = {"passed": True, "specific_failure_observed": True,
                    "no_early_backend_output": True, "no_destination_memory_commands": True,
                    "no_cont_command": True, "accepted_after_state_repair": False,
                    "changed_bits": 1, "original_stream_unchanged": True}
        for key in ("rejected_migrations", "corrupted_stream_rejections", "structural_stream_rejections"):
            value[key] = [copy.deepcopy(rejected) for _ in range(case.expected_lengths[key])]
        value["process_cleanup"] = [
            {"fixture": f"fixture-{index}", "expected_exit_code": int(index >= 28),
             "exit_code": int(index >= 28), "forced_terminate": False, "forced_kill": False,
             "quit_acknowledged": index < 28} for index in range(58)]
        self.assertEqual(self.check(case, value)["check_count"], 55)
        for key in case.expected_values:
            changed = copy.deepcopy(value)
            del changed[key]
            with self.subTest(missing=key):
                self.check(case, changed, reject=True)
        for key in case.expected_lengths:
            changed = copy.deepcopy(value)
            changed[key].pop()
            with self.subTest(short=key):
                self.check(case, changed, reject=True)
        for key, expected in first.items():
            changed = copy.deepcopy(value)
            changed["migrations"][0]["first_target_observation"][key] = (
                not expected if type(expected) is bool else expected + 1)
            with self.subTest(first_observation=key):
                self.check(case, changed, reject=True)
        for key in ("rejected_migrations", "corrupted_stream_rejections", "structural_stream_rejections"):
            for field in ("passed", "specific_failure_observed", "no_early_backend_output",
                          "no_destination_memory_commands", "no_cont_command", "accepted_after_state_repair"):
                changed = copy.deepcopy(value)
                changed[key][0][field] = not changed[key][0][field]
                with self.subTest(list=key, boundary=field):
                    self.check(case, changed, reject=True)
        for wrong in (True, 0, 2, "1"):
            changed = copy.deepcopy(value)
            changed["corrupted_stream_rejections"][0]["changed_bits"] = wrong
            with self.subTest(changed_bits=wrong):
                self.check(case, changed, reject=True)
        changed = copy.deepcopy(value)
        changed["migrations"][0]["target_status"] = "active"
        self.check(case, changed, reject=True)
        changed = copy.deepcopy(value)
        changed["migrations"][0]["complete_legacy_wire_bytes_verified"] -= 1
        self.check(case, changed, reject=True)
        for field, wrong in (("forced_terminate", True), ("forced_kill", True),
                             ("exit_code", 1), ("quit_acknowledged", False),
                             ("expected_exit_code", False)):
            changed = copy.deepcopy(value)
            changed["process_cleanup"][0][field] = wrong
            with self.subTest(cleanup=field):
                self.check(case, changed, reject=True)
        changed = copy.deepcopy(value)
        changed["process_cleanup"][1] = copy.deepcopy(changed["process_cleanup"][0])
        self.check(case, changed, reject=True)
        changed = copy.deepcopy(value)
        changed["process_cleanup"][0].update(expected_exit_code=1, exit_code=1, quit_acknowledged=False)
        self.check(case, changed, reject=True)

    def test_geni_additions_preserve_every_prior_104_contract_in_order(self):
        args = SimpleNamespace(suite="all", qemu=Path("/test/qemu"),
                               build_dir=Path("/test/build"), kernel=None)
        cases = ci.plan(args, Path("/test/runtime"))
        additions = {"geni-hs-source-generation-unit", "geni-hs-source-generation", "geni-hs-sm8250-reference",
                     "qce-bam-source-generation", "qce-bam-safety", "qce-bam-reference", "spmi-debug-fuse-reference", "geni-i2c-reference", "npu-gdsc-pending-reference", "ras-zero-records-compat", "dsu-pmu-cycle-only", "prng-virtual", "spmi-adc5-reference"}
        self.assertEqual(len(cases), 117)
        def normalize(value):
            if isinstance(value, Path):
                value = str(value)
            if isinstance(value, str):
                for other in cases:
                    physical, token = str(other.fixture), "@FIXTURE:" + other.name + "@"
                    value = token if value == physical else value.replace(physical + "/", token + "/")
                return value.replace(str(ci.ROOT), "@ROOT@").replace(sys.executable, "@PYTHON@")
            if isinstance(value, list):
                return [normalize(item) for item in value]
            if isinstance(value, dict):
                return {key: normalize(item) for key, item in value.items()}
            return value
        retained = [normalize(historical_case_fields(case)) for case in cases if case.name not in additions]
        self.assertEqual(len(retained), 104)
        fingerprint = hashlib.sha256(json.dumps(retained, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(fingerprint, "091b9389a052c62f2217cd1cb4f412a9f2126c78069e8e4483e18387c65c8f63")

    def test_source_cache_is_scoped_to_the_run_and_recorded(self):
        fixture = self.root / "cache-run" / "01"
        code = ('import os,json; print(json.dumps({"passed":True,'
                '"cache":os.environ["TB371FC_PUBLIC_SOURCE_CACHE"]}))')
        expected = str(fixture.parent / "public-source-cache")
        case = ci.Case("subprocess", [sys.executable, "-c", code], fixture,
                       expected_values={"cache": expected})
        report = ci.run_case(case, self.root / "cache-artifacts", Path(sys.executable))
        self.assertTrue(report["passed"], report)
        self.assertEqual(report["environment"]["TB371FC_PUBLIC_SOURCE_CACHE"], expected)


class QceContractTests(unittest.TestCase):
    """Synthetic receipt-verdict tests, never an emulated-device result."""
    def setUp(self):
        self.args = SimpleNamespace(suite="all", qemu=Path("/test/qemu"),
                                    build_dir=Path("/test/build"), kernel=None)
        self.plan = ci.plan(self.args, Path("/test/runtime"))

    def test_qce_additions_preserve_all_107_prior_contracts_in_order(self):
        additions = {"qce-bam-source-generation", "qce-bam-safety", "qce-bam-reference", "spmi-debug-fuse-reference", "geni-i2c-reference", "npu-gdsc-pending-reference", "ras-zero-records-compat", "dsu-pmu-cycle-only", "prng-virtual", "spmi-adc5-reference"}
        self.assertEqual(len(self.plan), 117)
        self.assertEqual({c.name for c in self.plan[107:110]}, additions - {"spmi-debug-fuse-reference", "geni-i2c-reference", "npu-gdsc-pending-reference", "ras-zero-records-compat", "dsu-pmu-cycle-only", "prng-virtual", "spmi-adc5-reference"})
        def normalize(value):
            if isinstance(value, Path):
                value = str(value)
            if isinstance(value, str):
                for other in self.plan:
                    physical, token = str(other.fixture), "@FIXTURE:" + other.name + "@"
                    value = token if value == physical else value.replace(physical + "/", token + "/")
                return value.replace(str(ci.ROOT), "@ROOT@").replace(sys.executable, "@PYTHON@")
            if isinstance(value, list):
                return [normalize(item) for item in value]
            if isinstance(value, dict):
                return {key: normalize(item) for key, item in value.items()}
            return value
        retained = [normalize(historical_case_fields(case)) for case in self.plan if case.name not in additions]
        self.assertEqual(len(retained), 107)
        fingerprint = hashlib.sha256(json.dumps(retained, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(fingerprint, "a7ff0dc55fd96e647c9d6dbbe2462639efbe756f3e54f4b17258e393e5749891")
        self.args.suite = "linux"
        self.assertEqual(len(ci.plan(self.args, Path("/test/runtime"))), 5)

    def test_qce_gate_counts_and_explicit_scope_are_strict(self):
        cases = {case.name: case for case in self.plan}
        safety, reference = cases['qce-bam-safety'], cases['qce-bam-reference']
        source = cases['qce-bam-source-generation']
        self.assertEqual(source.expected_count, 2)
        self.assertEqual(source.expected_lengths,
                         {'inputs': 12, 'outputs': 2, 'negative_checks': 127,
                          'parser_positive_checks': 2})
        self.assertEqual(source.expected_values['negative_count'], 127)
        self.assertEqual(sum(source.expected_values['negative_category_counts'].values()), 127)
        self.assertIs(source.expected_values['production_pins_modified_by_tests'], False)
        self.assertEqual(safety.expected_count, 4)
        self.assertEqual(reference.expected_count, 74)
        self.assertEqual(reference.expected_lengths,
                         {'migrations': 4, 'rejected_migrations': 2,
                          'corrupted_stream_rejections': 58, 'structural_stream_rejections': 3,
                          'actual_stream_files': 65, 'process_cleanup': 76})
        for gate in (safety, reference):
            self.assertIs(gate.expected_values['profile_bound'], True)
            self.assertEqual(gate.expected_values['reference_profile_sha256'],
                             'f9809a8de0e6b91c57e7baf3d675dfd16c4ce1bc6e2797a0d866ec42bebf1c3b')
            self.assertEqual(gate.expected_values['reference_profile_file_sha256'],
                             '6bb5bff5a445a73fab54261376ef73a820c6b2ac050048e5fca45715755f76be')
            self.assertEqual(gate.expected_values['vmstate_payload_bytes'], 248)
            self.assertEqual(gate.expected_values['pure_observation_getters'], 70)
            self.assertIs(gate.expected_values['qtest_ok_is_memtx_result'], False)
            self.assertIs(gate.expected_values['native_kernel_probe_observed'], False)
            self.assertIs(gate.expected_values['test_oracle_reads_device_implementation'], False)
            self.assertEqual(gate.expected_values['automatic_test_retries'], 0)

    def safety_receipt(self):
        rows = []
        for index, name in enumerate(('default-off', 'explicit-off',
                                     'paused-tcg-pure-observation', 'unbound-enable-fails-closed')):
            code = int(index == 3)
            channel = {'terminal': 'eof', 'error': None}
            drains = {'qmp': dict(channel), 'qtest': dict(channel)}
            if index == 2:
                drains['qtest'] = {'not_opened': True}
            if index == 3:
                drains = {'qmp': {'not_opened': True}, 'qtest': {'not_opened': True}}
            rows.append({'fixture': name, 'expected_exit_code': code, 'exit_code': code,
                         'actually_waited_and_reaped': True,
                         'wait_calls': [{'called': 'Popen.wait', 'returned_exit_code': code}],
                         'forced_terminate': False, 'forced_kill': False,
                         'signals_to_preexisting_processes': False,
                         'quit_sent': not code, 'quit_acknowledged': not code,
                         'quit_not_applicable': 'already-exited' if code else None,
                         'quit_error': None, 'counters': {'cont': 0}, 'irq_events': [],
                         'unexpected_qtest_drain_lines': [], 'drains': drains,
                         'stdio': {name: {'complete_after_actual_wait': True, 'bytes': 0, 'sha256': '0' * 64}
                                   for name in ('qemu.stdout', 'qemu.stderr')}})
        return {'profile': {'bound': False}, 'process_cleanup': rows}

    def test_qce_cleanup_cannot_be_replaced_by_poll_or_aggregate_true(self):
        from qce_bam_ci_contract import judge_qce_details
        case = next(c for c in self.plan if c.name == 'qce-bam-safety')
        valid = self.safety_receipt()
        judge_qce_details(case, valid)
        for field, bad in (('actually_waited_and_reaped', False), ('wait_calls', []),
                           ('forced_terminate', True), ('forced_kill', True),
                           ('signals_to_preexisting_processes', True), ('quit_sent', False),
                           ('quit_acknowledged', False), ('exit_code', True),
                           ('expected_exit_code', False), ('irq_events', [{'action': 'raise', 'number': 0}])):
            changed = copy.deepcopy(valid)
            changed['process_cleanup'][0][field] = bad
            with self.subTest(field=field), self.assertRaises(ValueError):
                judge_qce_details(case, changed)
        for terminal in (None, 'timeout', 'reset'):
            changed = copy.deepcopy(valid)
            changed['process_cleanup'][0]['drains']['qmp']['terminal'] = terminal
            with self.subTest(terminal=terminal), self.assertRaises(ValueError):
                judge_qce_details(case, changed)
        changed = copy.deepcopy(valid)
        changed['process_cleanup'][1] = changed['process_cleanup'][0]
        with self.assertRaises(ValueError):
            judge_qce_details(case, changed)



class SpmiDebugFuseContractTests(unittest.TestCase):
    """Synthetic receipt fixtures test verdicts; they never claim QEMU execution."""
    def setUp(self):
        args = SimpleNamespace(suite="all", qemu=Path("/test/qemu"),
                               build_dir=Path("/test/build"), kernel=None)
        self.plan = ci.plan(args, Path("/test/runtime"))
        self.case = next(case for case in self.plan if case.name == 'spmi-debug-fuse-reference')

    def test_all_110_prior_contracts_remain_the_exact_ordered_prefix(self):
        self.assertEqual(len(self.plan), 117)
        self.assertEqual(self.case.name, 'spmi-debug-fuse-reference')
        def normalize(value):
            if isinstance(value, Path):value = str(value)
            if isinstance(value, str):
                for other in self.plan:
                    physical, token = str(other.fixture), '@FIXTURE:' + other.name + '@'
                    value = token if value == physical else value.replace(physical + '/', token + '/')
                return value.replace(str(ci.ROOT), '@ROOT@').replace(sys.executable, '@PYTHON@')
            if isinstance(value, list):return [normalize(x) for x in value]
            if isinstance(value, dict):return {k:normalize(v) for k,v in value.items()}
            return value
        normalized = [normalize(historical_case_fields(case)) for case in self.plan]
        fingerprint = lambda rows: hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        self.assertEqual(fingerprint(normalized[:110]), 'de4474c56b57e3e2e71be51da6b1c0c7ffabefc2e52509d958dd9334eabcff21')
        self.assertEqual(fingerprint(normalized[:111]), 'f5943d583961e83de60bc571a6dfdeb7de30a4254895fc2fc173d10475455425')
        self.assertEqual(self.case.expected_count, 22)
        self.assertEqual(self.case.expected_lengths, {'admission_rejections':8, 'access_rejections':21,
                         'migrations':3, 'rejected_migrations':4, 'corrupted_stream_rejections':2,
                         'actual_stream_files':5, 'process_cleanup':22})

    def receipt(self):
        import struct
        import spmi_debug_fuse_ci_contract as f
        def state(word):return {'enabled':word is not None, 'bound-word':'UNBOUND' if word is None else f'{word:#010x}'}
        def counts():return dict(qom_get=0,qom_set=0,qtest=0,memory=0,device_mmio=0,ram=0,cont=0)
        def pure(word):return {'first':state(word),'repeated':state(word),'first_getters':2,'repeated_getters':2,
                              'counters_before':counts(),'counters_after':dict(counts(),qom_get=4),'no_memory_or_cont':True}
        def read(word):return {'command':'readl 0x7820a8','value':word}
        def unmapped(address,write):
            op='write' if write else 'read'
            return {'command':f'{op}l {address:#x}'+(' 0' if write else ''),
                    'core_diagnostic':[[op,address,4,'(null)','rejected']],
                    'state_unchanged':True,'qtest_ok_is_memtx_result':False}
        def rejection(name,word,message):
            return {'name':name,'passed':True,'exit_code':1,'specific_diagnostic':message,
                    'specific_diagnostic_observed':True,'preload':pure(word),
                    'counters_before_incoming':dict(counts(),qom_get=4),'counters_after_exit':dict(counts(),qom_get=4),
                    'no_device_or_ram_commands':True,'no_cont':True,'failed_process_postload_qom_claimed':False,
                    'whole_machine_ram_not_loaded_claimed':False,'stderr_sha256':'f'*64}
        report = dict(copy.deepcopy(self.case.expected_values), passed=True, qemu_sha256_before='f'*64,
                      qemu_sha256_after='f'*64, checks=[{'name':n,'passed':True} for n in f.CHECKS])
        for key in self.case.expected_lengths:report[key]=[]
        for row,word in zip(report['checks'][:5], (None,None,f.A,f.B,f.POLICY)):
            row.update(pure=pure(word),reset_preserved_configuration=True,
                       mapping={'active_leaves':[[f.BASE,f.BASE+15,f.TYPE+'.decode-guard']] if word is not None else [],
                                'decode_guard_bytes':16 if word is not None else 0,'readable_bytes':4 if word is not None else 0})
            if word is None:row['unmapped']=[unmapped(f.BASE+o,w) for o in (0,8,12) for w in (False,True)]
            else:row['first_read']=read(word)
        report['checks'][4].update(reset_read=read(f.POLICY),virtual_policy_fixture_only=True)
        report['checks'][2]['immutable_properties']=[{'path':p,'property':k,'error':{'class':'GenericError','desc':k},'state_unchanged':True}
            for p,k in ((f.PATH,'enabled'),(f.PATH,'fuse-word'),(f.PATH,'bound-word'),('/machine','spmi-debug-fuse-enabled'),('/machine','spmi-debug-fuse-word'))]
        report['checks'][2]['unmapped_neighbors_and_debug_core']=[unmapped(a,w) for a,w in
            ((f.BASE-4,False),(f.BASE-4,True),(f.BASE+16,False),(f.BASE+16,True),(0x06b0f000,False))]
        for write,items in ((False,[('b',8),('w',8),('q',8),('l',0),('l',4),('l',12),('l',9),('l',10),('l',11),('q',1)]),
                            (True,[('b',8),('w',8),('l',8),('q',8),('l',0),('l',4),('l',12),('l',9),('l',10),('l',11),('q',1)])):
            for width,offset in items:
                size={'b':1,'w':2,'l':4,'q':8}[width];op='write' if write else 'read';value=0x12345678abcdef90&((1<<(8*size))-1)
                report['access_rejections'].append({'command':f'{op}{width} {f.BASE+offset:#x}'+(f' {value:#x}' if write else ''),
                    'diagnostic':[f'{f.TYPE}: rejected {op} offset={offset:#x} size={size}'],'before':state(f.A),'after':state(f.A),
                    'preserved_read':read(f.A),'state_unchanged':True,'qtest_ok_is_memtx_result':False,'read_error_bytes_used_as_identity':False})
        for name,enabled,word in f.ADMISSION:
            message=(f.TYPE+': enabled profile requires explicit fuse-word=0xhhhhhhhh (eight lowercase hex digits); no word is bound by default') if enabled else f.TYPE+': fuse-word requires enabled=on'
            report['admission_rejections'].append({'name':name,'passed':True,'enabled':enabled,'word':word,'exit_code':1,
                'specific_diagnostic':message,'specific_diagnostic_observed':True})
        for key,word in (('off',None),('a',f.A),('b',f.B)):
            payload=struct.pack('>II',0x53444600|(word is not None),word or 0)
            section={'section_name':f.TYPE,'section_type':4,'instance_id':0,'version':1,'payload_bytes':8,'mutable_bytes':0,
                     'payload_offset':80,'payload_hex':payload.hex(),'payload_sha256':hashlib.sha256(payload).hexdigest(),
                     'all_eight_bytes_verified':True,'whole_machine_payload_oracle_claimed':False}
            source={'file':key+'.mig','bytes':100,'sha256':'a'*64,'snapshot':state(word),'section':section,
                    'query_migrate':{'status':'completed'},'query_status':{'running':False,'status':'postmigrate'}}
            target={'preload':pure(word),'first_postload':pure(word),'query_migrate':{'status':'completed'},'query_status':{'running':False},
                    'reset_preserved_configuration':True,'whole_machine_ram_not_loaded_claimed':False}
            report['migrations'].append({'name':'migration-'+key,'passed':True,'source':source,'observation':target})
            report['actual_stream_files'].append({'file':'streams/'+key+'.mig','bytes':100,'sha256':'a'*64})
        for name,word,file,message in [('off-to-on',f.A,'off.mig','53444601 != 53444600'),('on-to-off',None,'a.mig','53444600 != 53444601'),
                                      ('a-to-b',f.B,'a.mig',f'{f.B:x} != {f.A:x}'),('b-to-a',f.A,'b.mig',f'{f.A:x} != {f.B:x}')]:
            report['rejected_migrations'].append(dict(rejection(name,word,message),source_file=file))
        for field,delta,old in (('profile',0,0x53444601),('word',4,f.A)):
            name='corrupt-'+field
            report['corrupted_stream_rejections'].append(dict(rejection(name,f.A,f'{old:x} != {old^1:x}'),field=field,field_offset=80+delta,
                changed_bits=1,source_unchanged=True,source_sha256='a'*64,mutated_sha256='b'*64))
            report['actual_stream_files'].append({'file':'streams/'+name+'.mig','bytes':100,'sha256':'b'*64})
        for name in sorted(f.CHECKS):
            code=int(name not in f.NORMAL);admission=name in {x[0] for x in f.ADMISSION}
            report['process_cleanup'].append({'fixture':name,'expected_exit_code':code,'exit_code':code,'actually_waited_and_reaped':True,
                'wait_calls':[{'called':'Popen.wait','returned_exit_code':code}],'forced_terminate':False,'forced_kill':False,
                'signals_to_preexisting_processes':False,'quit_sent':not code,'quit_acknowledged':not code,'quit_error':None,
                'quit_not_applicable':'already-exited' if code else None,'counters':counts(),'unexpected_qtest_drain_lines':[],'irq_events':[],
                'drains':{c:({'not_opened':True} if admission else {'terminal':'eof','error':None}) for c in ('qmp','qtest')},
                'stdio':{c:{'complete_after_actual_wait':True,'bytes':0,'sha256':'f'*64} for c in ('qemu.stdout','qemu.stderr')}})
        return report

    def test_complete_synthetic_receipt_and_real_boundary_negatives(self):
        valid=self.receipt()
        with tempfile.TemporaryDirectory(prefix='tbci-fuse-',dir='/tmp') as d:
            path=Path(d)/'result.json';case=copy.copy(self.case);case.result=str(path)
            path.write_text(json.dumps(valid));ci.judge(case,path)
            changes=[(('process_cleanup',0,'actually_waited_and_reaped'),False),
                     (('process_cleanup',0,'wait_calls'),[]),
                     (('process_cleanup',0,'forced_terminate'),True),
                     (('process_cleanup',0,'exit_code'),True),
                     (('checks',0,'pure','counters_before','memory'),1),
                     (('checks',4,'first_read','value'),0),
                     (('access_rejections',0,'diagnostic'),[]),
                     (('access_rejections',0,'after','bound-word'),'0x00000000'),
                     (('migrations',0,'source','section','payload_hex'),'0000000000000000'),
                     (('rejected_migrations',0,'no_cont'),False),
                     (('corrupted_stream_rejections',0,'changed_bits'),2),
                     (('physical_fuse_measured',),True),
                     (('actual_stream_files',),valid['actual_stream_files'][:-1])]
            normal_index=next(i for i,r in enumerate(valid['process_cleanup']) if r['fixture']=='default-off')
            changes.append((('process_cleanup',normal_index,'drains','qmp','terminal'),'reset'))
            for keys,value in changes:
                changed=copy.deepcopy(valid);target=changed
                for key in keys[:-1]:target=target[key]
                target[keys[-1]]=value;path.write_text(json.dumps(changed))
                with self.subTest(path=keys),self.assertRaises((ValueError,KeyError)):
                    ci.judge(case,path)



class GeniI2cContractTests(unittest.TestCase):
    """Bounded synthetic reader fixtures; no QEMU or aggregate success fixture."""
    def setUp(self):
        args = SimpleNamespace(suite="all", qemu=Path("/test/qemu"),
                               build_dir=Path("/test/build"), kernel=None)
        self.plan = ci.plan(args, Path("/test/runtime"))
        self.case = next(case for case in self.plan if case.name == 'geni-i2c-reference')

    def test_all_111_prior_contracts_remain_the_exact_ordered_prefix(self):
        self.assertEqual(len(self.plan), 117)
        self.assertEqual(self.case.name, "geni-i2c-reference")
        self.assertEqual(sum(c.name == self.case.name for c in self.plan), 1)
        def normalize(value):
            if isinstance(value, Path):
                value = str(value)
            if isinstance(value, str):
                for other in self.plan:
                    physical, token = str(other.fixture), "@FIXTURE:" + other.name + "@"
                    value = token if value == physical else value.replace(physical + "/", token + "/")
                return value.replace(str(ci.ROOT), "@ROOT@").replace(sys.executable, "@PYTHON@")
            if isinstance(value, list):
                return [normalize(x) for x in value]
            if isinstance(value, dict):
                return {k: normalize(v) for k, v in value.items()}
            return value
        prefix = [normalize(historical_case_fields(case)) for case in self.plan[:111]]
        fingerprint = hashlib.sha256(json.dumps(prefix, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(fingerprint, "f5943d583961e83de60bc571a6dfdeb7de30a4254895fc2fc173d10475455425")
        for suite, count in (("components", 112), ("linux", 5)):
            args = SimpleNamespace(suite=suite, qemu=Path("/test/qemu"),
                                   build_dir=Path("/test/build"), kernel=None)
            cases = ci.plan(args, Path("/test/runtime"))
            self.assertEqual(len(cases), count)
            self.assertEqual(any(c.name == "geni-i2c-reference" for c in cases), suite == "components")

    def test_i2c_gate_and_bounded_reader_evidence_are_strict(self):
        import struct
        import geni_i2c_ci_contract as f
        self.assertEqual(self.case.name, f.NAME)
        self.assertEqual(self.case.expected_count, 76)
        self.assertEqual(self.case.timeout, 600)
        self.assertEqual(self.case.expected_values, f.EXPECTED_VALUES)
        self.assertEqual(self.case.expected_lengths, {
            "processes": 76, "roundtrips": 2, "migrations": 4,
            "rejected_migrations": 57, "actual_stream_files": 60})
        self.assertEqual(self.case.expected_lengths, f.EXPECTED_LENGTHS)
        self.assertEqual(self.case.command, [
            sys.executable, str(ci.ROOT / "tb371fc/tests/test_geni_i2c_sm8250.py"),
            "--qemu", "/test/qemu", "--out", str(self.case.fixture / "data")])
        self.assertEqual(self.case.result, str(self.case.fixture / "data/result.json"))
        self.assertEqual((len(f.NORMAL), len(f.MIGRATION), len(f.NEGATIVE), len(f.CHECKS)),
                         (12, 7, 57, 76))
        self.assertEqual((len(f.access_cases()), len(f.masked_write_cases())), (69, 17))

        # Independently written literal profile and dynamic state; not read from C.
        state = {
            "reference-identity": 0x47493232, "instance-id-readonly": 1,
            "instance-id": 1, "physical-base": 0x984000, "window-bytes": 0x4000,
            "interrupt-spi": 602, "wrapper-index": 0,
            "main-fw-revision": 0x300, "secondary-fw-revision": 0x300,
            "main-config-revision": 0, "secondary-config-revision": 0,
            "fifo-words": 16, "fifo-word-bits": 32, "ios-idle": 3,
            "tx-count": 0, "se-clock-period": 0, "m-ahb-clock-period": 0,
            "s-ahb-clock-period": 0, "vmstate-bytes": 305, "profile-wire-bytes": 64,
            "attached-slaves": 0, "tx-payload-bytes": 0, "rx-payload-bytes": 0,
            "dma-read-bytes": 0, "dma-write-bytes": 0,
            "enabled-reference": True, "irq-level": False, "reset-held": False,
            "bus-available": False, "engine-available": False, "command-active": False,
            "firmware-executed": False, "physical-state-captured": False,
            "dma-data-modeled": False, "address-phase-modeled": True,
            "profile": "empty-bus-v2", "registers-hex": "00" * 148,
            "tx-fifo-hex": "00" * 64,
        }
        self.assertEqual(len(state), 38)
        self.assertEqual(set(state), set(f.GETTERS))
        cold = f.state(state, 1, True)
        self.assertEqual(len(cold), 37)
        self.assertFalse(any(cold.values()))
        values = [0] * 37
        values[16], values[17], values[35] = 0x408, 8, 4
        state.update({"registers-hex": struct.pack(">37I", *values).hex(),
                      "tx-fifo-hex": "44332211" + "00" * 60, "tx-count": 1,
                      "se-clock-period": 11, "m-ahb-clock-period": 22,
                      "s-ahb-clock-period": 33, "bus-available": True,
                      "engine-available": True, "irq-level": True})
        actual_registers = f.state(state, 1, True)
        self.assertEqual((actual_registers[0x610], actual_registers[0x614],
                          actual_registers[0xe1c]), (0x408, 8, 4))
        profile = bytes.fromhex(
            "00000001 47493232 00000001 0000000000984000 00004000 "
            "0000025a 00000000 00000300 00000300 00000000 00000000 "
            "00000010 00000020 00000003 00000000")
        expected_wire = (profile + bytes.fromhex(state["registers-hex"])
                         + bytes.fromhex(state["tx-fifo-hex"])
                         + bytes.fromhex("00000001 00 000000000000000b "
                                         "0000000000000016 0000000000000021"))
        self.assertEqual(len(profile), 64)
        self.assertEqual(len(expected_wire), 305)
        self.assertEqual(f.wire(1, True, state), expected_wire)
        self.assertEqual([x[0] for x in f.instance_rows(False)],
                         [1, 3, 5, 9, 11, 13, 15, 16, 19])
        self.assertEqual([x[0] for x in f.instance_rows(True)],
                         [1, 3, 5, 9, 11, 13, 15, 16, 19, 4])
        self.assertEqual(f.wire(1, False, state)[:8],
                         bytes.fromhex("00000000 47493231"))
        self.assertEqual(f.mutation_rule("guard-identity"),
                         ("on", 1, 4, 4, "replace", 0x47493231))
        old_profile = copy.deepcopy(state)
        old_profile["reference-identity"] = 0x47493231
        with self.assertRaises(ValueError):
            f.state(old_profile, 1, True)
        for field, bad in (("tx-count", True), ("irq-level", False),
                           ("dma-read-bytes", 1), ("registers-hex", "00" * 147),
                           ("tx-fifo-hex", "44332211" + "00" * 56 + "00000001")):
            changed = copy.deepcopy(state)
            changed[field] = bad
            with self.subTest(field=field), self.assertRaises(ValueError):
                f.state(changed, 1, True)
        changed = copy.deepcopy(state)
        del changed["profile-wire-bytes"]
        with self.assertRaises(ValueError):
            f.state(changed, 1, True)
        for index, bad in ((0, 2), (8, 1)):
            changed = copy.deepcopy(state)
            registers = values.copy()
            registers[index] = bad
            changed["registers-hex"] = struct.pack(">37I", *registers).hex()
            with self.subTest(register_index=index), self.assertRaises(ValueError):
                f.state(changed, 1, True)

        # These are toy cleanup records, not artifact receipts or process evidence.
        empty_sha = hashlib.sha256(b"").hexdigest()
        rows = []
        raised = {"fifo-address-nack", "dma-address-nack", "unsupported-commands",
                  "irq-mask-se-clock", "ahb-clock-gates", "shared-wrapper-reset",
                  "migration-target-on", "migration-return-on"}
        for index, name in enumerate(f.CHECKS):
            code = int(name in f.NEGATIVE)
            counts = {key: 0 for key in f.COUNTERS}
            enabled = name not in ("default-off", "explicit-off", "migration-source-off",
                                   "migration-target-off", "migration-return-off",
                                   "on-to-off", "state-disabled-functional")
            counts.update(qom_get=760 if enabled else 684,
                          cont=int(name in f.RUNNING))
            if name in ("default-off", "explicit-off"):
                counts.update(memory=20, device_mmio=20)
            events = ([{"action": "raise", "number": 0},
                       {"action": "lower", "number": 0}] if name in raised else [])
            row = {"fixture": name, "expected_exit_code": code, "exit_code": code,
                   "pid": 1000 + index, "actually_waited_and_reaped": True,
                   "wait_calls": [{"called": "Popen.wait", "returned_exit_code": code}
                                  for _ in range(2 if code else 1)],
                   "forced_terminate": False, "forced_kill": False,
                   "signals_to_preexisting_processes": False, "quit_sent": code == 0,
                   "quit_acknowledged": code == 0, "quit_error": None,
                   "quit_not_applicable": "already-exited" if code else None,
                   "counters": counts, "unexpected_qtest_drain_lines": [],
                   "irq_events": events,
                   "drains": {key: {"terminal": "eof", "error": None,
                                    "drain_hex": "", "drain_bytes": 0}
                              for key in ("qmp", "qtest")},
                   "stdio": {key: {"complete_after_actual_wait": True,
                                   "bytes": 0, "sha256": empty_sha}
                             for key in ("qemu.stdout", "qemu.stderr")}}
            if name == "paused-tcg-observer":
                row["drains"]["qtest"] = {"not_opened": True}
            rows.append(row)
        f.cleanup(rows)
        for field, bad in (("actually_waited_and_reaped", False), ("wait_calls", []),
                           ("quit_acknowledged", False)):
            changed = copy.deepcopy(rows)
            changed[0][field] = bad
            with self.subTest(cleanup=field), self.assertRaises(ValueError):
                f.cleanup(changed)
        changed = copy.deepcopy(rows)
        changed[0]["drains"]["qmp"]["terminal"] = "reset"
        with self.assertRaises(ValueError):
            f.cleanup(changed)

        # All top-level count and summary gates pass, but missing per-case evidence
        # must still fail through the newly connected independent judge.
        summary = {**copy.deepcopy(self.case.expected_values), "passed": True,
                   "synthetic_contract_fixture": True,
                   "checks": [{"name": name, "passed": True} for name in f.CHECKS]}
        for key, count in self.case.expected_lengths.items():
            summary[key] = [{} for _ in range(count)]
        with tempfile.TemporaryDirectory(prefix="tbci-i2c-unit-", dir="/tmp") as directory:
            path = Path(directory) / "summary-only.json"
            path.write_text(json.dumps(summary))
            case = copy.deepcopy(self.case)
            case.result = str(path)
            with self.assertRaises((KeyError, ValueError)):
                ci.judge(case, path)



class NpuGdscPendingContractTests(unittest.TestCase):
    """Only pure synthetic contracts; no native or QEMU subprocess is started."""
    def setUp(self):
        args = SimpleNamespace(suite="all", qemu=Path("/test/qemu"),
                               build_dir=Path("/test/build"), kernel=None)
        self.plan = ci.plan(args, Path("/test/runtime"))
        self.case = next(case for case in self.plan if case.name == 'npu-gdsc-pending-reference')

    def test_all_112_prior_contracts_remain_the_exact_ordered_prefix(self):
        self.assertEqual(len(self.plan), 117)
        self.assertEqual(self.case.name, "npu-gdsc-pending-reference")
        self.assertEqual(sum(c.name == self.case.name for c in self.plan), 1)
        def normalize(value):
            if isinstance(value, Path):
                value = str(value)
            if isinstance(value, str):
                for other in self.plan:
                    physical, token = str(other.fixture), "@FIXTURE:" + other.name + "@"
                    value = token if value == physical else value.replace(physical + "/", token + "/")
                return value.replace(str(ci.ROOT), "@ROOT@").replace(sys.executable, "@PYTHON@")
            if isinstance(value, list):
                return [normalize(x) for x in value]
            if isinstance(value, dict):
                return {k: normalize(v) for k, v in value.items()}
            return value
        prefix = [normalize(historical_case_fields(case)) for case in self.plan[:112]]
        fingerprint = hashlib.sha256(json.dumps(prefix, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(fingerprint, "5114b4ccb8bed3435df072cb76f7c1fe1e22df706d855ded07debb6aa40ae76b")
        for suite, count in (("components", 112), ("linux", 5)):
            args = SimpleNamespace(suite=suite, qemu=Path("/test/qemu"),
                                   build_dir=Path("/test/build"), kernel=None)
            cases = ci.plan(args, Path("/test/runtime"))
            self.assertEqual(len(cases), count)
            self.assertEqual(any(c.name == self.case.name for c in cases), suite == "components")
        strict = next(c for c in self.plan if c.name == "npu-gdsc-reference")
        self.assertEqual(strict.expected_count, 21)
        self.assertEqual(strict.expected_values["vmstate_payload_bytes"], 64)
        self.assertEqual(strict.expected_values["reference_identity"], 0x4e504731)

    def test_pending_gate_requires_typed_state_wire_wait_and_complete_evidence(self):
        import struct
        import npu_gdsc_pending_ci_contract as f
        self.assertEqual(self.case.name, f.NAME)
        self.assertEqual(self.case.expected_count, 26)
        self.assertEqual(self.case.timeout, 360)
        self.assertEqual(self.case.expected_values, f.EXPECTED_VALUES)
        self.assertEqual(self.case.expected_lengths, {
            "migration_sources": 6, "migrations": 4, "rejected_migrations": 4,
            "corrupted_streams": 3, "corrupted_stream_rejections": 3,
            "actual_stream_files": 9, "process_cleanup": 26})
        self.assertEqual(self.case.expected_lengths, f.EXPECTED_LENGTHS)
        self.assertEqual(self.case.command, [sys.executable,
            str(ci.ROOT / "tb371fc/tests/test_npu_gdsc_pending.py"),
            "--qemu", "/test/qemu", "--out", str(self.case.fixture / "data")])
        self.assertEqual((len(f.NORMAL), len(f.NEGATIVE), len(f.CHECKS)), (19, 7, 26))
        sample = {
            "enabled-reference": True, "unknown-feedback-pending": True,
            "enabled-profile": 2, "reference-identity": 0x4e504731,
            "domain-count": 1, "register-bytes": 4, "mapped-bytes": 4,
            "parent-resource-index": 0xffffffff, "cold-control": 1,
            "control-write-mask": 0xfff803, "power-status-mask": 0x80000000,
            "parent-known": False, "parent-on": True,
            "domain0.name": "npu-core", "domain0.address": 0x09981004,
            "domain0.dt-flags": 1, "domain0.timeout-us": 100,
            "domain0.control": 0x5800, "domain0.request-known": True,
            "domain0.requested": True, "domain0.state-known": False,
            "domain0.powered": False, "domain0.hw-request-known": True,
            "domain0.hw-request": True,
        }
        self.assertEqual(len(sample), 24)
        self.assertEqual(f.state(sample), sample)
        raw = bytes.fromhex(
            "00000002 4e504731 00000001 00000004 00000004 ffffffff "
            "00000001 00fff803 80000000 00 01 "
            "00000000 0000000009981004 00000001 00000064 00005800 01 01")
        self.assertEqual(len(raw), 64)
        self.assertEqual(f.wire(sample), raw)
        wait_fields = copy.deepcopy(sample)
        wait_fields["domain0.control"] = 0x285800
        self.assertEqual(f.state(wait_fields), wait_fields)
        self.assertEqual(f.wire(wait_fields)[58:62], bytes.fromhex("00285800"))
        for key, value in (("enabled-profile", 1), ("domain0.state-known", True),
                           ("domain0.powered", True), ("domain0.control", 0x5802),
                           ("domain0.control", 0x01005800),
                           ("control-write-mask", 0xf803),
                           ("parent-known", 0)):
            changed = copy.deepcopy(sample);changed[key] = value
            with self.subTest(field=key), self.assertRaises(ValueError):
                f.state(changed)
        name = f.TYPE.encode()
        stream = (b"QEVM" + struct.pack(">I", 3) + b"\x04" + struct.pack(">I", 77)
                  + bytes([len(name)]) + name + struct.pack(">II", 0, 1)
                  + raw + b"\x7e" + struct.pack(">I", 77))
        section = f.section(stream)
        self.assertEqual(section["payload_bytes"], 64)
        for changed in (stream[:-1], stream + stream[8:], stream[:8] + b"\x01" + stream[9:]):
            with self.subTest(damage=len(changed)), self.assertRaises(ValueError):
                f.section(changed)
        # A deliberately synthetic cleanup record exercises wait/EOF refusal;
        # it is neither a process receipt nor an aggregate success fixture.
        empty = hashlib.sha256(b"").hexdigest()
        toy = {"fixture": "pending-identity", "pid": 1234,
               "expected_exit_code": 0, "exit_code": 0,
               "actually_waited_and_reaped": True,
               "wait_calls": [{"called": "Popen.wait", "returned_exit_code": 0, "timeout_seconds": 10}],
               "forced_terminate": False, "forced_kill": False,
               "signals_to_preexisting_processes": False, "unexpected_qtest_drain_lines": [],
               "quit_sent": True, "quit_acknowledged": True, "quit_error": None,
               "quit_not_applicable": None, "counters": dict.fromkeys(f.COUNTERS, 0),
               "drains": {k: {"error": None, "terminal": "eof", "drain_hex": "", "drain_bytes": 0}
                          for k in ("qmp", "qtest")},
               "stdio": {k: {"bytes": 0, "sha256": empty, "complete_after_actual_wait": True}
                         for k in ("qemu.stdout", "qemu.stderr")}}
        f.cleanup(toy, "pending-identity")
        for key, value in (("wait_calls", []), ("actually_waited_and_reaped", False),
                           ("quit_acknowledged", False)):
            changed = copy.deepcopy(toy);changed[key] = value
            with self.subTest(cleanup=key), self.assertRaises(ValueError):
                f.cleanup(changed, "pending-identity")
        summary = {**f.EXPECTED_VALUES, "passed": True,
                   "checks": [{"name": name, "passed": True} for name in f.CHECKS],
                   "binary_before_sha256": "0" * 64, "binary_after_sha256": "0" * 64}
        for key, count in f.EXPECTED_LENGTHS.items():
            summary[key] = [{} for _ in range(count)]
        with tempfile.TemporaryDirectory(prefix="tbci-npu-pending-unit-", dir="/tmp") as directory:
            path = Path(directory) / "summary-only.json"
            path.write_text(json.dumps(summary))
            case = copy.deepcopy(self.case);case.result = str(path)
            with self.assertRaises((KeyError, ValueError)):
                ci.judge(case, path)




class RasZeroRecordsContractTests(unittest.TestCase):
    """Pure acceptance-boundary checks; generated guest execution is a CI gate."""
    def setUp(self):
        args = SimpleNamespace(suite="all", qemu=Path("/test/qemu"),
                               build_dir=Path("/test/build"), kernel=None)
        self.plan = ci.plan(args, Path("/test/runtime"))
        self.case = next(case for case in self.plan if case.name == 'ras-zero-records-compat')

    def test_all_113_prior_gate_contracts_remain_the_ordered_prefix(self):
        import ras_zero_records_ci_contract as f
        self.assertEqual(len(self.plan), 117)
        self.assertEqual(self.case.name, "ras-zero-records-compat")
        self.assertEqual(sum(c.name == self.case.name for c in self.plan), 1)
        fields = ("name", "verdict", "expected_count", "count_field", "expected_values",
                  "expected_lengths", "tap_count", "guest_errno")
        prefix = []
        for case in self.plan[:113]:
            values = historical_case_fields(case)
            row = {key: values[key] for key in fields}
            row["kind"] = case.result if case.result in ("exit", "stdout", "tap") else "file"
            prefix.append(row)
        actual = hashlib.sha256(json.dumps(prefix, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(actual, "a699d09aad25a8fd5c21276a0972c106e0667044073453ad50b1d32179180b24")
        for suite, count in (("components", 112), ("linux", 5)):
            args = SimpleNamespace(suite=suite, qemu=Path("/test/qemu"),
                                   build_dir=Path("/test/build"), kernel=None)
            cases = ci.plan(args, Path("/test/runtime"))
            self.assertEqual(len(cases), count)
            self.assertEqual(any(c.name == f.NAME for c in cases), suite == "components")
        self.assertEqual((self.case.expected_count, self.case.timeout), (35, 600))
        self.assertEqual(self.case.expected_values, f.EXPECTED_VALUES)
        self.assertEqual(self.case.expected_lengths, f.EXPECTED_LENGTHS)
        self.assertEqual(self.case.command, [sys.executable,
            str(ci.ROOT / "tb371fc/tests/test_ras_zero_records.py"),
            "--qemu", "/test/qemu", "--out", str(self.case.fixture / "data")])
        self.assertEqual((len(f.ORDER), len(f.NORMAL), len(f.INVALID), len(f.MUTANTS)), (35, 11, 2, 20))
        self.assertEqual(f.SUMMARY["actual_Popen_wait_calls"], 59)
        self.assertEqual(f.SUMMARY["guest_instruction_operations"], 8960)
        self.assertEqual(f.SUMMARY["actual_stream_files"], 24)

    def test_exact_guest_instruction_witness_and_missing_raw_rejection(self):
        import struct
        import ras_zero_records_ci_contract as f
        # One small synthetic ELF, not a QEMU result or compiled guest claim.
        names = ["_start", "secondary_entry", "enter_el1", "enter_el0", "el1_return_hvc",
                 "el0_return_svc", "el2_return", "el1_return"]
        registers = ("erridr", "errselr", "erxfr", "erxctlr", "erxstatus", "erxaddr",
                     "erxmisc0", "erxmisc1", "unknown0", "unknown1")
        encodings = (0xc298, 0xc299, 0xc2a0, 0xc2a1, 0xc2a2, 0xc2a3, 0xc2a8, 0xc2a9, 0xc2a4, 0xc2af)
        names += [prefix + name for name in registers for prefix in ("read_", "write_")]
        strings = bytearray(b"\0"); offsets = {}
        for name in names:
            offsets[name] = len(strings); strings += name.encode() + b"\0"
        code = bytearray(160)
        for reg, encoding in enumerate(encodings):
            for write in (0, 1):
                struct.pack_into("<II", code, (reg * 2 + write) * 8,
                    (0xd5000000 if write else 0xd5200000) | encoding << 5, 0xd65f03c0)
        symbols = bytearray(24)
        for i, name in enumerate(names):
            address = 0x80100000 if i < 8 else 0x80100000 + (i - 8) * 8
            symbols += struct.pack("<IBBHQQ", offsets[name], 0x12, 0, 1, address, 8)
        code_at, sym_at = 0x100, 0x200
        strings_at = sym_at + len(symbols); shoff = (strings_at + len(strings) + 7) & ~7
        raw = bytearray(shoff + 4 * 64)
        ident = b"\x7fELF\x02\x01\x01" + bytes(9)
        struct.pack_into("<16sHHIQQQIHHHHHH", raw, 0, ident, 2, 183, 1,
                         0x80100000, 64, shoff, 0, 64, 56, 1, 64, 4, 0)
        struct.pack_into("<IIQQQQQQ", raw, 64, 1, 5, code_at, 0x80100000,
                         0x80100000, len(code), len(code), 4)
        raw[code_at:code_at + len(code)] = code
        raw[sym_at:sym_at + len(symbols)] = symbols
        raw[strings_at:strings_at + len(strings)] = strings
        for index, kind, flags, address, offset, size, link, align, entry in (
                (1, 1, 6, 0x80100000, code_at, len(code), 0, 4, 0),
                (2, 2, 0, 0, sym_at, len(symbols), 3, 8, 24),
                (3, 3, 0, 0, strings_at, len(strings), 0, 1, 0)):
            struct.pack_into("<IIQQQQIIQQ", raw, shoff + index * 64,
                             0, kind, flags, address, offset, size, link, 0, align, entry)
        witness = f.elf_probe(bytes(raw))
        self.assertEqual(len(witness["instructions"]), 20)
        self.assertEqual(witness["instructions"]["write_errselr"]["instruction_u32"], 0xd5185320)
        damaged = bytearray(raw); damaged[code_at] ^= 1
        for invalid in (bytes(damaged), bytes(raw[:-1])):
            with self.subTest(damage=len(invalid)), self.assertRaises(ValueError):
                f.elf_probe(invalid)
        with self.assertRaises(ValueError):
            f.equal(True, 1, "typed profile")
        # Even all expected aggregate values cannot substitute for missing raw
        # protocol, full guest bytes, actual waits and migration streams.
        summary = {**copy.deepcopy(f.EXPECTED_VALUES), "passed": True,
                   "checks": [{"name": name, "fixture": name, "passed": True} for name in f.ORDER]}
        for key, count in f.EXPECTED_LENGTHS.items():
            if key != "checks": summary[key] = [{} for _ in range(count)]
        with tempfile.TemporaryDirectory(prefix="tbci-ras-unit-", dir="/tmp") as directory:
            path = Path(directory) / "summary-only.json"; path.write_text(json.dumps(summary))
            case = copy.deepcopy(self.case); case.result = str(path)
            with self.assertRaises((KeyError, ValueError)):
                ci.judge(case, path)


class DsuPlanTests(unittest.TestCase):
    def test_cycle_only_gate_appends_to_existing_prefix(self):
        for suite, count in (("all", 117), ("components", 112), ("linux", 5)):
            args = SimpleNamespace(suite=suite, qemu=Path("/test/qemu"),
                                   build_dir=Path("/test/build"), kernel=None)
            cases = ci.plan(args, Path("/test/runtime"))
            self.assertEqual(len(cases), count)
            matches = [case for case in cases if case.name == "dsu-pmu-cycle-only"]
            self.assertEqual(len(matches), int(suite != "linux"))
            if not matches:
                continue
            case = matches[0]
            self.assertIs(case, cases[-3])
            self.assertEqual((case.expected_count, case.timeout), (13, 360))
            self.assertEqual(case.expected_lengths,
                             {"processes": 16, "migrations": 4,
                              "rejected_migrations": 7, "configuration_rejections": 4})
            self.assertEqual(case.expected_values["profile_id"], 0x44535501)
            self.assertEqual(case.expected_values["cpu_cycles_profile_id"], 0x44535502)
            self.assertEqual(case.expected_values["cpu_cycles_event_counters"], 6)
            self.assertEqual(case.expected_values["cpu_count"], 8)
            self.assertFalse(case.expected_values["output_interception_installed"])
            self.assertFalse(case.expected_values["original_android_executed"])
            self.assertEqual(cases[-4].name, "ras-zero-records-compat")


class PrngPlanTests(unittest.TestCase):
    def test_virtual_prng_appends_and_retains_scope_boundaries(self):
        for suite, count in (("all", 117), ("components", 112), ("linux", 5)):
            args = SimpleNamespace(suite=suite, qemu=Path("/test/qemu"),
                                   build_dir=Path("/test/build"), kernel=None)
            cases = ci.plan(args, Path("/test/runtime"))
            self.assertEqual(len(cases), count)
            matches = [case for case in cases if case.name == "prng-virtual"]
            self.assertEqual(len(matches), int(suite != "linux"))
            if not matches:
                continue
            case = matches[0]
            self.assertIs(case, cases[-2])
            self.assertEqual(cases[-3].name, "dsu-pmu-cycle-only")
            self.assertEqual((case.expected_count, case.timeout), (1, 30))
            self.assertEqual(case.expected_lengths,
                             {"processes": 1})
            self.assertFalse(case.expected_values["real_host_backend_observed"])
            for field in ("guest_cpu_executed", "original_android_executed",
                          "physical_rng_verified", "entropy_quality_verified"):
                self.assertFalse(case.expected_values[field])


class SpmiAdc5ReferencePlanTests(unittest.TestCase):
    def test_spmi_adc5_reference_appends_and_enforces_synthetic_scope(self):
        for suite, count in (("all", 117), ("components", 112), ("linux", 5)):
            args = SimpleNamespace(suite=suite, qemu=Path("/test/qemu"),
                                   build_dir=Path("/test/build"), kernel=None)
            cases = ci.plan(args, Path("/test/runtime"))
            self.assertEqual(len(cases), count)
            matches = [case for case in cases if case.name == "spmi-adc5-reference"]
            self.assertEqual(len(matches), int(suite != "linux"))
            if not matches:
                continue
            case = matches[0]
            self.assertIs(case, cases[-1])
            self.assertEqual(cases[-2].name, "prng-virtual")
            self.assertEqual((case.expected_count, case.timeout), (12, 240))
            self.assertEqual(case.expected_values["schema"], "tb371fc-spmi-adc5-reference-v1")
            self.assertEqual(case.expected_values["profile_id"], 0x41444335)
            self.assertEqual(case.expected_values["vmstate_payload_bytes"], 1110)
            self.assertIs(case.expected_values["synthetic_reference_only"], True)
            self.assertIs(case.expected_values["physical_pmic_analog_measured"], False)
            self.assertIs(case.expected_values["native_register_capture_claimed"], False)
            self.assertEqual(case.expected_lengths, {
                "admission_rejections": 3,
                "negative_access_rejections": 24,
                "migrations": 2,
                "rejected_migrations": 4,
                "corrupted_stream_rejections": 6,
                "actual_stream_files": 8,
                "process_cleanup": 22,
            })
            with tempfile.TemporaryDirectory(prefix="tbci-adc5-", dir="/tmp") as d:
                path = Path(d) / "result.json"
                probe = copy.copy(case)
                probe.result = str(path)
                valid = {
                    **copy.deepcopy(case.expected_values),
                    "passed": True,
                    "checks": [{"name": f"c{i}", "passed": True} for i in range(12)],
                }
                for key, ln in case.expected_lengths.items():
                    valid[key] = [{} for _ in range(ln)]
                path.write_text(json.dumps(valid))
                self.assertEqual(ci.judge(probe, path)["check_count"], 12)
                for bad_k, bad_v in (
                    ("physical_pmic_analog_measured", True),
                    ("synthetic_reference_only", False),
                    ("vmstate_payload_bytes", 1111),
                    ("corrupted_stream_rejections", [{}] * 5),
                ):
                    mut = copy.deepcopy(valid)
                    mut[bad_k] = bad_v
                    path.write_text(json.dumps(mut))
                    with self.assertRaises(ValueError):
                        ci.judge(probe, path)


if __name__ == "__main__":
    unittest.main()
