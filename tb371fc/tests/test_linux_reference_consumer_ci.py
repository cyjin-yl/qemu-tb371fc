#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Cross-repository handoff regressions; synthetic receipts, never a guest run."""
import copy
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/run_linux_mm8013_ktz_consumer.py"
SPEC = importlib.util.spec_from_file_location("linux_reference_ci", SCRIPT)
CI = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CI)


class ConsumerHandoffTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.work = Path(self.directory.name)
        (self.work / "guest").mkdir()
        (self.work / "guest/serial.log").write_text("synthetic serial receipt\n")
        (self.work / "guest/pdc-mmio.log").write_text(
            "synthetic component evidence\nqemu_system_shutdown_request reason=6\n")
        self.before = {"sha256": "a" * 64, "bytes": 64}
        self.record = {"qemu_before": self.before, "qemu_source_commit": "b" * 40,
                       "qemu_source_tree": "c" * 40,
                       "qemu_board_source": {"sha256": "d" * 64, "bytes": 128},
                       "model_only_guard": {"sha256": CI.MODEL_ONLY_SHA, "bytes": 9906}}
        self.contract_path, self.contract = CI.qemu_contract(self.record, self.work)
        self.build = {"profile": CI.LINUX_PROFILE,
                      "artifacts": {"Image": {"sha256": "e" * 64, "bytes": 256}}}
        trace = CI.observation(self.work / "guest/pdc-mmio.log")[1]
        self.run = {
            "guest_checks_completed": True, "guest_kernel_boot_observed": True,
            "guest_pid1_observed": True, "qemu_binary_unchanged": True,
            "qemu_launch_attempted": True, "checks": 184, "observations": 159,
            "metadata_request_checks": 25, "qemu_exit_code": 0,
            "qemu": self.before, "artifacts": copy.deepcopy(self.build["artifacts"]),
            "profile": CI.LINUX_PROFILE, "qemu_artifact_contract": copy.deepcopy(self.contract),
            "qemu_source_commit": self.record["qemu_source_commit"],
            "qemu_source_tree": self.record["qemu_source_tree"],
            "serial": CI.observation(self.work / "guest/serial.log")[1],
            "dt_contract": {"hyp_timer_ppi": 12, "fsa4480_probe_isolated": False,
                            "typec_qualified": False, "default_board_profile_qualified": False,
                            "pdc_ram_shim_retained": False},
            "pdc_ram_shim_retained": False, "pdc_link_checks": 4, "pdc_metadata_checks": 1,
            "llcc_metadata_observations": 4, "llcc_completion_markers": 1,
            "llcc_edac_driver_bound": False,
            "pdc_mmio": {"trace": copy.deepcopy(trace), "pdc_mmio_events": 281,
                         "pdc_initial_disable_pins": 138, "pdc_reference_version": 0x20000,
                         "pdc_model_initialization_observed": True,
                         "spmi_pdc_configuration_observed": True, "guest_shutdown_trace_line": 2},
            "llcc_mmio": {"trace": copy.deepcopy(trace), "llcc_mmio_events": 87,
                          "configured_sids": [1, 2, 6, 10, 11, 12, 13, 15, 16, 17, 22, 23, 24, 28, 30, 31],
                          "activations": [{"sid": sid, "status_reads": 1,
                                           "final_observed_status": 1} for sid in (1, 13, 31)],
                          "final_programmed_cad": 0, "final_programmed_pcb": 0x51c39806,
                          "reference_bank_count": 4, "reference_hw_info": 0,
                          "later_llcc_mmio_events": 0, "guest_shutdown_trace_line": 2},
            "pdc_trace_artifact": copy.deepcopy(trace),
            "adc5_events": {"checks": 10, "metadata": {str(n): "fixture" for n in range(10)},
                            "driver": "qcom-spmi-adc5", "irq_chip": "pmic_arb", "irq_action": "pm-adc5",
                            "linux_virq": 121, "hwirq": 0x03100012, "reference_apid": 18,
                            "irq_snapshots": [{} for _ in range(23)], "quiet_snapshot_count_each": 10,
                            "quiet_minimum_interval_ns": 100000000,
                            "conversions": [{"sequence": n, "channel": n, "value": value, "irq_delta": 1}
                                            for n, value in enumerate((0, 1250021))],
                            "spmi_irq_delivery_requires_same_run_trace": True,
                            "physical_samples_obtained": False, "permanent_quiescence_proven": False},
            "adc5_event_trace": {"trace": copy.deepcopy(trace), "guest_shutdown_trace_line": 2,
                                 "reference_apid": 18, "reference_ppid": 0x31,
                                 "conversions": [{"sequence": n, "channel": n, "reference_code": code,
                                                  "processed_integer": value, "status1_poll_transactions": 0}
                                                 for n, (code, value) in enumerate(((0, 0), (0x4b43, 1250021)))],
                                 "spmi_pdc_gic_reference_delivery_observed": True,
                                 "polling_fallback_accepted": False, "physical_adc_accuracy_or_latency_verified": False,
                                 "permanent_irq_quiescence_proven": False},
            "observation_artifacts_verified_unchanged": True,
        }
        self.run["observation_snapshot_identities"] = {"serial": copy.deepcopy(self.run["serial"]),
                                                       "trace": copy.deepcopy(trace)}
        for name in ("mm8013_samples_injected", "mm8013_power_supply_bound", "physical_hardware_tested",
                     "gpio54_settle_time_measured", "reset_or_suspend_verified", "panel_optical_output_verified",
                     "host_hardware_forwarding"):
            self.run[name] = False
        for name in ("hardware_version_known", "physical_bank_count_measured", "shutdown_state_readback_performed",
                     "cache_data_or_coherency_verified", "edac_irq_or_perf_verified", "wrsc_access_observed"):
            self.run["llcc_mmio"][name] = False

    def accept(self):
        CI.accept_run(self.run, self.build, self.before, self.work, self.contract)

    def test_complete_same_artifact_handoff(self):
        self.accept()
        self.assertEqual(json.loads(self.contract_path.read_text()), self.contract["contract"])
        self.assertEqual(set(self.contract["contract"]), {
            "schema", "repository", "source_commit", "source_tree", "qemu_sha256",
            "qemu_bytes", "board_sha256", "model_only_sha256"})

    def test_old_184_result_cannot_stand_in_for_composite(self):
        self.run["profile"] = "mm8013-ktz-v1"
        with self.assertRaises(ValueError):
            self.accept()

    def test_original_count_classification_is_required(self):
        self.run["observations"] = 184
        with self.assertRaises(ValueError):
            self.accept()

    def test_different_qemu_contract_or_source_is_rejected(self):
        for name in ("qemu_artifact_contract", "qemu_source_commit", "qemu_source_tree"):
            with self.subTest(field=name):
                old = self.run[name]
                self.run[name] = "different"
                with self.assertRaises(ValueError):
                    self.accept()
                self.run[name] = old

    def test_boolean_exit_is_not_integer_success(self):
        self.run["qemu_exit_code"] = False
        with self.assertRaises(ValueError):
            self.accept()

    def test_boolean_numeric_substitutions_are_rejected(self):
        mutations = (
            ("pdc_metadata_checks", lambda: self.run.__setitem__("pdc_metadata_checks", True)),
            ("activation_sid", lambda: self.run["llcc_mmio"]["activations"][0].__setitem__("sid", True)),
            ("activation_status", lambda: self.run["llcc_mmio"]["activations"][0].__setitem__(
                "final_observed_status", True)),
            ("irq_delta", lambda: self.run["adc5_events"]["conversions"][0].__setitem__(
                "irq_delta", True)),
        )
        for name, mutate in mutations:
            with self.subTest(field=name):
                original = copy.deepcopy(self.run)
                mutate()
                with self.assertRaises(ValueError):
                    self.accept()
                self.run = original

    def test_nested_identity_integer_fields_reject_boolean_and_float_substitutions(self):
        paths = [("serial", "bytes"), ("serial", "line_count")]
        paths += [(name, "trace", field)
                  for name in ("pdc_mmio", "llcc_mmio", "adc5_event_trace")
                  for field in ("bytes", "line_count")]
        paths += [("pdc_trace_artifact", field) for field in ("bytes", "line_count")]
        paths += [(name, "guest_shutdown_trace_line")
                  for name in ("pdc_mmio", "llcc_mmio", "adc5_event_trace")]
        paths += [("observation_snapshot_identities", name, field)
                  for name in ("serial", "trace") for field in ("bytes", "line_count")]
        for path in paths:
            for replacement in (bool, float):
                with self.subTest(path=".".join(path), replacement=replacement.__name__):
                    original = copy.deepcopy(self.run)
                    record = self.run
                    for key in path[:-1]:
                        record = record[key]
                    record[path[-1]] = replacement(record[path[-1]])
                    with self.assertRaises(ValueError):
                        self.accept()
                    self.run = original

    def test_main_rejects_equal_float_identity_substitutions(self):
        for path in (("serial", "bytes"), ("serial", "line_count"),
                     ("pdc_mmio", "trace", "bytes"), ("pdc_trace_artifact", "line_count"),
                     ("pdc_mmio", "guest_shutdown_trace_line"),
                     ("observation_snapshot_identities", "serial", "bytes"),
                     ("observation_snapshot_identities", "trace", "line_count")):
            record = self.run
            for key in path[:-1]:
                record = record[key]
            record[path[-1]] = float(record[path[-1]])
        code, saved = self.successful_main_summary()
        self.assertEqual(code, 1)
        self.assertFalse(saved["passed"])
        self.assertEqual(saved["phase"], "run-composite-consumer-checks")
        self.assertIn("serial receipt differs", saved["error"])

    def test_pdc_ram_shim_or_missing_initialization_is_rejected(self):
        self.run["pdc_ram_shim_retained"] = True
        with self.assertRaises(ValueError):
            self.accept()
        self.run["pdc_ram_shim_retained"] = False
        self.run["pdc_mmio"]["pdc_initial_disable_pins"] = 137
        with self.assertRaises(ValueError):
            self.accept()

    def test_zero_llcc_status_is_not_active(self):
        self.run["llcc_mmio"]["activations"][0]["final_observed_status"] = 0
        with self.assertRaises(ValueError):
            self.accept()

    def test_more_status_reads_are_counted_without_inventing_latency(self):
        self.run["llcc_mmio"]["activations"][1]["status_reads"] = 3
        self.run["llcc_mmio"]["llcc_mmio_events"] = 89
        self.accept()
        self.run["llcc_mmio"]["llcc_mmio_events"] = 90
        with self.assertRaises(ValueError):
            self.accept()

    def test_distinct_domain_trace_receipts_are_rejected(self):
        self.run["llcc_mmio"]["trace"]["sha256"] = "f" * 64
        with self.assertRaises(ValueError):
            self.accept()

    def test_retained_trace_change_or_removal_is_rejected(self):
        path = self.work / "guest/pdc-mmio.log"
        path.write_text(path.read_text() + "changed\n")
        with self.assertRaises(ValueError):
            self.accept()
        path.unlink()
        with self.assertRaises(OSError):
            self.accept()

    def test_post_shutdown_content_is_not_a_terminal_receipt(self):
        path = self.work / "guest/pdc-mmio.log"
        path.write_text(path.read_text() + "unrelated guest MMIO\n")
        trace = {**CI.identity(path), "line_count": 3, "ends_with_newline": True,
                 "max_bytes": 64 * 1024 * 1024}
        for name in ("pdc_mmio", "llcc_mmio", "adc5_event_trace"):
            self.run[name]["trace"] = copy.deepcopy(trace)
        self.run["pdc_trace_artifact"] = trace
        self.run["observation_snapshot_identities"]["trace"] = copy.deepcopy(trace)
        with self.assertRaises(ValueError):
            self.accept()

    def test_serial_changes_are_rejected(self):
        (self.work / "guest/serial.log").write_text("replacement\n")
        with self.assertRaises(ValueError):
            self.accept()

    def test_physical_or_cache_claim_cannot_be_promoted(self):
        self.run["llcc_mmio"]["hardware_version_known"] = True
        with self.assertRaises(ValueError):
            self.accept()

    def test_contract_cannot_replace_guard_or_existing_file(self):
        with self.assertRaises(FileExistsError):
            CI.qemu_contract(self.record, self.work)
        self.record["model_only_guard"]["sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            CI.qemu_contract(self.record, self.work)

    def test_adc5_dynamic_virq_is_not_hard_coded(self):
        self.run["adc5_events"]["linux_virq"] = 202
        self.accept()
        self.run["adc5_events"]["hwirq"] = 202
        with self.assertRaises(ValueError):
            self.accept()

    def test_adc5_polling_success_is_rejected(self):
        self.run["adc5_event_trace"]["conversions"][0]["status1_poll_transactions"] = 1
        with self.assertRaises(ValueError):
            self.accept()

    def test_adc5_total_two_irqs_cannot_replace_each_conversion(self):
        self.run["adc5_events"]["conversions"][0]["irq_delta"] = 0
        self.run["adc5_events"]["conversions"][1]["irq_delta"] = 2
        with self.assertRaises(ValueError):
            self.accept()

    def test_adc5_separate_trace_or_unqualified_failure_is_rejected(self):
        old = copy.deepcopy(self.run["adc5_event_trace"]["trace"])
        self.run["adc5_event_trace"]["trace"]["sha256"] = "f" * 64
        with self.assertRaises(ValueError):
            self.accept()
        self.run["adc5_event_trace"]["trace"] = old
        self.run["failure_observation_artifacts"] = {"trace": {"qualified": False}}
        with self.assertRaises(ValueError):
            self.accept()

    def test_shared_snapshot_receipt_is_required(self):
        self.run["observation_artifacts_verified_unchanged"] = False
        with self.assertRaises(ValueError):
            self.accept()
        self.run["observation_artifacts_verified_unchanged"] = True
        self.run["observation_snapshot_identities"]["serial"]["sha256"] = "f" * 64
        with self.assertRaises(ValueError):
            self.accept()

    def test_retained_symlink_is_not_regular_snapshot_evidence(self):
        path = self.work / "guest/serial.log"
        target = self.work / "serial-target.log"
        path.rename(target)
        path.symlink_to(target)
        with self.assertRaises(OSError):
            self.accept()

    def test_forged_terminal_line_number_does_not_hide_raw_tail(self):
        path = self.work / "guest/pdc-mmio.log"
        path.write_text(path.read_text() + "unrelated guest MMIO\n")
        trace = CI.observation(path)[1]
        for name in ("pdc_mmio", "llcc_mmio", "adc5_event_trace"):
            self.run[name]["trace"] = copy.deepcopy(trace)
            self.run[name]["guest_shutdown_trace_line"] = 3
        self.run["pdc_trace_artifact"] = copy.deepcopy(trace)
        self.run["observation_snapshot_identities"]["trace"] = copy.deepcopy(trace)
        with self.assertRaises(ValueError):
            self.accept()

    def successful_main_summary(self, mutation=None):
        """Accept a synthetic handoff, then mutate it before finalization."""
        work = self.work / "raw"
        summary = self.work / "public/summary.json"
        summary.parent.mkdir()
        qemu = self.work / "qemu"
        qemu.write_bytes(b"synthetic executable identity, never executed")
        (summary.parent / "qemu.sha256").write_text(CI.identity(qemu)["sha256"] + "\n")
        (summary.parent / "source-commit.txt").write_text(self.record["qemu_source_commit"] + "\n")
        clean = self.work / "clean"
        source = clean / "source" / ("linux-" + CI.VERSION)
        source.mkdir(parents=True)
        (source / "Makefile").write_text("VERSION = 6\nPATCHLEVEL = 12\nSUBLEVEL = 114\n")
        tarball = clean / "downloads/linux.tar.xz"
        tarball.parent.mkdir()
        tarball.write_bytes(b"synthetic tar identity")
        repo = work / "linux-consumer"

        def build_consumer(_repo, _source, raw_work):
            _repo.mkdir()
            artifacts = raw_work / "inputs"
            artifacts.mkdir()
            image = artifacts / "Image"
            image.write_bytes(b"synthetic sealed image")
            build = {"profile": CI.LINUX_PROFILE,
                     "artifacts": {"Image": CI.identity(image)},
                     "inputs": {"modules_preserved": 15}}
            (artifacts / "build.json").write_text(json.dumps(build) + "\n")
            for name in ("mm8013_ktz_consumer.py", "mm8013_ktz_consumer_init.c", "consumer.dts"):
                (_repo / name).write_text("synthetic consumer source\n")
            build["inputs"]["init_source"] = CI.identity(_repo / "mm8013_ktz_consumer_init.c")
            build["inputs"]["dts_source"] = CI.identity(_repo / "consumer.dts")
            (raw_work / "guest").mkdir()
            (raw_work / "guest/serial.log").write_text("synthetic serial receipt\n")
            (raw_work / "guest/pdc-mmio.log").write_text(
                "synthetic component evidence\nqemu_system_shutdown_request reason=6\n")
            (raw_work / "guest/run.json").write_text(json.dumps(self.run) + "\n")
            return _repo / "mm8013_ktz_consumer.py", artifacts, build, {}

        real_accept = CI.accept_run

        def accept_then_mutate(run, build, before, raw_work, contract):
            run["qemu"] = before
            run["artifacts"] = build["artifacts"]
            run["qemu_artifact_contract"] = contract
            run["qemu_source_commit"] = contract["contract"]["source_commit"]
            run["qemu_source_tree"] = contract["contract"]["source_tree"]
            run["model_only_guard"] = CI.identity(CI.ROOT / "tb371fc/scripts/model_only.py")
            run["qemu_board_source"] = CI.identity(CI.ROOT / "hw/arm/lenovo-tb371fc.c")
            real_accept(run, build, before, raw_work, contract)
            if mutation is not None:
                mutation(raw_work)

        argv = ["consumer-ci", "--qemu", str(qemu), "--clean-linux", str(clean),
                "--work", str(work), "--summary", str(summary)]
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": str(self.work)}), \
                mock.patch.object(CI.sys, "argv", argv), \
                mock.patch.object(CI, "git_head", return_value=self.record["qemu_source_commit"]), \
                mock.patch.object(CI, "upstream_source", return_value=(source, CI.identity(tarball))), \
                mock.patch.object(CI, "fetch_linux", return_value=repo), \
                mock.patch.object(CI, "build_consumer", side_effect=build_consumer), \
                mock.patch.object(CI, "command"), \
                mock.patch.object(CI, "accept_run", side_effect=accept_then_mutate), \
                contextlib.redirect_stdout(io.StringIO()):
            code = CI.main()
        return code, json.loads(summary.read_text())

    def test_main_unchanged_accepted_receipts_stay_qualified(self):
        code, saved = self.successful_main_summary()
        self.assertEqual(code, 0)
        self.assertTrue(saved["passed"])
        self.assertTrue(saved["qemu_launch_attempted"])
        self.assertTrue(saved["guest_kernel_boot_observed"])
        self.assertTrue(saved["guest_pid1_observed"])
        self.assertEqual(set(saved["private_receipt_hashes"]), {
            "inputs/build.json", "guest/run.json", "guest/serial.log", "guest/pdc-mmio.log",
            "qemu-artifact-contract.json"})

    def test_main_deleted_trace_after_acceptance_fails(self):
        code, saved = self.successful_main_summary(
            lambda work: (work / "guest/pdc-mmio.log").unlink())
        self.assertEqual(code, 1)
        self.assertFalse(saved["passed"])
        self.assertEqual(saved["phase"], "final-receipt-identity")
        self.assertIn("guest/pdc-mmio.log", saved["private_receipt_errors"])

    def test_main_changed_trace_after_acceptance_fails(self):
        def mutate(work):
            (work / "guest/pdc-mmio.log").write_text("changed after acceptance\n")
        code, saved = self.successful_main_summary(mutate)
        self.assertEqual(code, 1)
        self.assertFalse(saved["passed"])
        self.assertIn("guest/pdc-mmio.log", saved["private_receipt_errors"])

    def test_main_changed_run_after_acceptance_cannot_clear_guest_flags(self):
        def mutate(work):
            path = work / "guest/run.json"
            run = json.loads(path.read_text())
            for name in ("qemu_launch_attempted", "guest_kernel_boot_observed", "guest_pid1_observed"):
                run[name] = False
            path.write_text(json.dumps(run) + "\n")
        code, saved = self.successful_main_summary(mutate)
        self.assertEqual(code, 1)
        self.assertFalse(saved["passed"])
        self.assertTrue(saved["qemu_launch_attempted"])
        self.assertTrue(saved["guest_kernel_boot_observed"])
        self.assertTrue(saved["guest_pid1_observed"])
        self.assertIn("guest/run.json", saved["private_receipt_errors"])

    def test_main_deleted_run_after_acceptance_fails(self):
        code, saved = self.successful_main_summary(
            lambda work: (work / "guest/run.json").unlink())
        self.assertEqual(code, 1)
        self.assertFalse(saved["passed"])
        self.assertIn("guest/run.json", saved["private_receipt_errors"])

    def failed_main_summary(self, unreadable=None, diagnostic=None):
        """Inject a read failure after an early preflight stop; never launch tools."""
        default_diagnostic = diagnostic is None
        if default_diagnostic:
            diagnostic = {"error": "x" * 300, "qemu_exit_code": 1, "checks": 0}
        work = self.work / "raw"
        summary = self.work / "public/summary.json"
        qemu = self.work / "qemu"
        qemu.write_bytes(b"synthetic executable identity, never executed")
        real_identity = CI.identity

        def stop_before_fetch(_root):
            (work / "guest").mkdir()
            (work / "guest/serial.log").write_text("unqualified diagnostic\n")
            (work / "guest/run.json").write_text(json.dumps(diagnostic) + "\n")
            raise ValueError("synthetic source preflight failure before fetch or execution")

        def failing_identity(path):
            if unreadable is not None and path == (qemu if unreadable == "qemu" else work / unreadable):
                raise OSError("injected retained-file read failure")
            return real_identity(path)

        argv = ["consumer-ci", "--qemu", str(qemu), "--clean-linux", str(self.work / "clean"),
                "--work", str(work), "--summary", str(summary)]
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": str(self.work)}), \
                mock.patch.object(CI.sys, "argv", argv), \
                mock.patch.object(CI, "git_head", side_effect=stop_before_fetch), \
                mock.patch.object(CI, "identity", side_effect=failing_identity), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(CI.main(), 1)
        saved = json.loads(summary.read_text())
        self.assertFalse(saved["passed"])
        self.assertFalse(saved["qemu_launch_attempted"])
        if unreadable is not None:
            self.assertIn(unreadable, saved["private_receipt_errors"])
            self.assertLessEqual(len(saved["private_receipt_errors"][unreadable]), 240)
        if default_diagnostic:
            self.assertEqual(saved["consumer_failure"], {
                "error": "x" * 240, "qemu_exit_code": 1, "checks": 0})
        return saved

    def test_main_retained_log_hash_failure_still_writes_failed_summary(self):
        self.failed_main_summary("guest/serial.log")

    def test_main_final_qemu_hash_failure_still_writes_failed_summary(self):
        self.failed_main_summary("qemu")


    def test_main_failed_inner_consumer_keeps_bounded_error_and_outer_failure(self):
        saved = self.failed_main_summary(diagnostic={"error": "ADC5 target conversions missing",
                                                    "qemu_exit_code": 0})
        self.assertEqual(saved["consumer_diagnostic"]["consumer_error"], "ADC5 target conversions missing")
        self.assertFalse(saved["consumer_diagnostic"]["qualified"])
        self.assertIn("synthetic source preflight failure", saved["error"])
        self.assertIn("serial_identity", saved["consumer_diagnostic"])

    def test_main_nonobject_diagnostic_still_writes_failed_summary(self):
        self.failed_main_summary("guest/run.json", diagnostic=[])

    def test_failure_diagnostic_excludes_raw_metadata_and_unbounded_fields(self):
        observed = {"error": "inner\nerror " + "x" * 500, "qemu_exit_code": False,
                    "checks": 999999, "secret_raw": "never copy this", "passed": True}
        raw = (b"TB371FC_ADC5_EVENTS_V1 record=metadata private=not-public\n"
               b"TB371FC_ADC5_EVENTS_V1 record=error step=iio-discovery code=-22\n"
               b"TB371FC_ADC5_EVENTS_V1 FAIL\n"
               b"TB371FC_MM8013_KTZ_V1 step=pid1 actual=1 expected=1\n")
        result = CI.consumer_diagnostic(observed, raw)
        self.assertEqual(len(result["consumer_error"]), 240)
        self.assertNotIn("\n", result["consumer_error"])
        self.assertNotIn("qemu_exit_code", result)
        self.assertNotIn("checks", result)
        self.assertNotIn("passed", result)
        self.assertNotIn("private", json.dumps(result))
        self.assertEqual(result["failed_domains"], ["adc5"])
        self.assertEqual(result["adc5_errors"], [{"domain": "adc5", "step": "iio-discovery", "code": -22}])
        self.assertEqual(result["last_checks"]["mm8013_ktz"], {"step": "pid1", "actual": 1, "expected": 1})

    def test_failure_diagnostic_caps_error_records_and_rejects_nonobject(self):
        raw = b"TB371FC_ADC5_EVENTS_V1 record=error step=synthetic code=-22\n" * 100
        self.assertEqual(len(CI.consumer_diagnostic({}, raw)["adc5_errors"]), 8)
        with self.assertRaises(ValueError):
            CI.consumer_diagnostic([])



if __name__ == "__main__":
    unittest.main(verbosity=2)
