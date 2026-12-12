#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Cross-repository handoff regressions; synthetic receipts, never a guest run."""
import copy
import contextlib
import importlib.util
import io
import hashlib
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


FIXTURE_LAUNCH_FIELDS = (
    "profile", "host_hardware_forwarding", "qemu", "qemu_source_commit", "qemu_source_tree",
    "qemu_artifact_contract", "qemu_board_source", "model_only_guard", "argv", "guard_validated_argv",
    "artifacts", "launch_artifacts", "launch_fds", "qemu_fd", "launch_binding", "dt_contract",
    "pdc_trace_file_limit_bytes", "pdc_model_source", "llcc_model_source", "llcc_window_source",
    "adc5_event_sources",
)


def fixture_launch(run):
    """The pinned producer's pre-run shape, containing no execution evidence."""
    launch = {name: copy.deepcopy(run[name]) for name in FIXTURE_LAUNCH_FIELDS}
    launch.update(guest_checks_completed=False, guest_kernel_boot_observed=False, guest_pid1_observed=False)
    return launch


class ConsumerHandoffTests(unittest.TestCase):
    def setUp(self):
        profile = mock.patch.object(CI, "LINUX_PROFILE", CI.SINGLE_ADC5_PROFILE)
        profile.start()
        self.addCleanup(profile.stop)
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
                       "model_only_guard": {"sha256": CI.MODEL_ONLY_SHA, "bytes": 10194}}
        self.contract_path, self.contract = CI.qemu_contract(self.record, self.work)
        self.build = {"profile": CI.LINUX_PROFILE,
                      "artifacts": {name: {"sha256": "e" * 64, "bytes": 256}
                                    for name in ("Image", "init", "initramfs.cpio.gz", "consumer.dtb",
                                                 "round17-baseline.dtb")}}
        trace = CI.observation(self.work / "guest/pdc-mmio.log")[1]
        self.run = {
            "guest_checks_completed": True, "guest_kernel_boot_observed": True,
            "guest_pid1_observed": True, "qemu_binary_unchanged": True,
            "qemu_launch_attempted": True, "checks": 184, "observations": 159,
            "metadata_request_checks": 25, "qemu_exit_code": 0,
            "qemu": copy.deepcopy(self.before), "artifacts": copy.deepcopy(self.build["artifacts"]),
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
        launch_names = ("Image", "initramfs.cpio.gz", "consumer.dtb", "round17-baseline.dtb")
        self.run.update(
            model_only_guard=copy.deepcopy(self.record["model_only_guard"]),
            qemu_board_source=copy.deepcopy(self.record["qemu_board_source"]),
            argv=["/proc/self/fd/70", "-kernel", "/proc/self/fd/71", "-initrd", "/proc/self/fd/72",
                  "-dtb", "/proc/self/fd/73"],
            guard_validated_argv=["/synthetic/qemu", "-kernel", "/synthetic/Image",
                                  "-initrd", "/synthetic/initramfs.cpio.gz", "-dtb", "/synthetic/consumer.dtb"],
            launch_artifacts={name: copy.deepcopy(self.build["artifacts"][name]) for name in launch_names},
            launch_fds={name: 71 + index for index, name in enumerate(launch_names)}, qemu_fd=70,
            launch_binding="synthetic descriptor binding shape, never executed", pdc_trace_file_limit_bytes=64 * 1024 * 1024,
            pdc_model_source={"sha256": "1" * 64, "bytes": 100},
            llcc_model_source={"sha256": "2" * 64, "bytes": 100},
            llcc_window_source={"sha256": "3" * 64, "bytes": 100},
            adc5_event_sources={"synthetic-source.c": {"sha256": "4" * 64, "bytes": 100}})
        self.launch = fixture_launch(self.run)

    def accept(self):
        CI.accept_run(self.run, self.build, self.before, self.work, self.contract, launch=self.launch)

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

    def test_observation_receipts_preserve_json_field_types(self):
        original = copy.deepcopy(self.run)
        paths = ((("serial",), "serial receipt differs"),
                 (("observation_snapshot_identities", "serial"), "verified immutable observation snapshots"),
                 (("observation_snapshot_identities", "trace"), "verified immutable observation snapshots"))
        for path, error in paths:
            for field in ("bytes", "line_count", "max_bytes", "ends_with_newline"):
                with self.subTest(path=path, field=field):
                    self.run = copy.deepcopy(original)
                    row = self.run
                    for name in path:
                        row = row[name]
                    row[field] = int(row[field]) if field == "ends_with_newline" else float(row[field])
                    with self.assertRaisesRegex(ValueError, error):
                        self.accept()
        self.run = original
        self.accept()

    def test_component_and_retained_trace_identity_preserve_json_field_types(self):
        original = copy.deepcopy(self.run)
        domains = ("pdc_mmio", "llcc_mmio", "adc5_event_trace")
        for domain in (*domains, "all-trace-receipts"):
            for field in ("bytes", "line_count", "max_bytes", "ends_with_newline"):
                with self.subTest(domain=domain, field=field):
                    self.run = copy.deepcopy(original)
                    if domain == "all-trace-receipts":
                        rows = [self.run[name]["trace"] for name in domains] + [self.run["pdc_trace_artifact"]]
                        error = "qualified MMIO trace differs"
                    else:
                        rows = [self.run[domain]["trace"]]
                        error = "component checks did not consume the same full trace identity"
                    for row in rows:
                        row[field] = int(row[field]) if field == "ends_with_newline" else float(row[field])
                    with self.assertRaisesRegex(ValueError, error):
                        self.accept()
        self.run = original
        self.accept()

    def test_shutdown_trace_line_requires_integer_fields(self):
        original = copy.deepcopy(self.run)
        for domain in ("pdc_mmio", "llcc_mmio", "adc5_event_trace"):
            for value in (2.0, True, "2", None):
                with self.subTest(domain=domain, value=value):
                    self.run = copy.deepcopy(original)
                    self.run[domain]["guest_shutdown_trace_line"] = value
                    with self.assertRaisesRegex(ValueError, "numeric receipt fields must be integers"):
                        self.accept()
        self.run = original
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
        for digest in ("6f8523d95702bf13307f6a8d01427dda7a7556c2bfaf4eef4c0a9d4e488e81ad", "0" * 64):
            self.record["model_only_guard"]["sha256"] = digest
            with self.subTest(digest=digest), self.assertRaises(ValueError):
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

    def successful_main_summary(self, mutation=None, before_accept=None):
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
            names = ("Image", "init", "initramfs.cpio.gz", "consumer.dtb", "round17-baseline.dtb")
            for name in names:
                (artifacts / name).write_text("synthetic input, never executed: " + name + "\n")
            build = {"profile": CI.LINUX_PROFILE,
                     "artifacts": {name: CI.identity(artifacts / name) for name in names},
                     "inputs": {"modules_preserved": 15}}
            for name in ("mm8013_ktz_consumer.py", "mm8013_ktz_consumer_init.c", "consumer.dts"):
                (_repo / name).write_text("synthetic consumer source\n")
            build["inputs"]["init_source"] = CI.identity(_repo / "mm8013_ktz_consumer_init.c")
            build["inputs"]["dts_source"] = CI.identity(_repo / "consumer.dts")
            (artifacts / "build.json").write_text(json.dumps(build) + "\n")
            (raw_work / "guest").mkdir()
            for name in ("serial.log", "pdc-mmio.log"):
                (raw_work / "guest" / name).write_bytes((self.work / "guest" / name).read_bytes())
            contract_path = raw_work / "qemu-artifact-contract.json"
            contract = {**CI.identity(contract_path), "contract": json.loads(contract_path.read_text())}
            run = copy.deepcopy(self.run)
            run.update(qemu=CI.identity(qemu), artifacts=copy.deepcopy(build["artifacts"]),
                       qemu_artifact_contract=contract,
                       qemu_source_commit=contract["contract"]["source_commit"],
                       qemu_source_tree=contract["contract"]["source_tree"],
                       model_only_guard=CI.identity(CI.ROOT / "tb371fc/scripts/model_only.py"),
                       qemu_board_source=CI.identity(CI.ROOT / "hw/arm/lenovo-tb371fc.c"))
            run["launch_artifacts"] = {name: copy.deepcopy(build["artifacts"][name])
                                       for name in run["launch_artifacts"]}
            launch = fixture_launch(run)
            if before_accept is not None:
                before_accept(run, launch)
            (raw_work / "guest/run.json").write_text(json.dumps(run) + "\n")
            (raw_work / "guest/launch.json").write_text(json.dumps(launch) + "\n")
            return _repo / "mm8013_ktz_consumer.py", artifacts, build, {}

        real_accept = CI.accept_run

        def accept_then_mutate(run, build, before, raw_work, contract, *, launch):
            snapshots = real_accept(run, build, before, raw_work, contract, launch=launch)
            if mutation is not None:
                mutation(raw_work)
            return snapshots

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
            "inputs/build.json", "guest/launch.json", "guest/run.json", "guest/serial.log",
            "guest/pdc-mmio.log", "qemu-artifact-contract.json"})
        self.assertTrue(saved["retained_receipts_verified_unchanged"])
        self.assertEqual(set(saved["qualified_receipt_snapshot_identities"]), set(CI.QUALIFIED_RECEIPTS))
        self.assertNotIn("consumer_diagnostic", saved)
        self.assertNotIn("consumer_failure", saved)

    def test_main_observation_type_mismatch_writes_unqualified_summary(self):
        self.run["serial"]["bytes"] = float(self.run["serial"]["bytes"])
        code, saved = self.successful_main_summary()
        self.assertEqual(code, 1)
        self.assertFalse(saved["passed"])
        self.assertEqual(saved["checks"], 0)
        self.assertIn("serial receipt differs", saved["error"])
        self.assertLessEqual(len(saved["error"]), 240)
        self.assertFalse(saved["consumer_diagnostic"]["qualified"])
        self.assertFalse(saved["retained_receipts_verified_unchanged"])
        self.assertNotIn("guest/run.json", saved["qualified_receipt_snapshot_identities"])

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

    def test_main_changed_launch_after_acceptance_fails(self):
        def mutate(work):
            (work / "guest/launch.json").write_text("changed launch snapshot\n")
        code, saved = self.successful_main_summary(mutate)
        self.assertEqual(code, 1)
        self.assertFalse(saved["passed"])
        self.assertFalse(saved["retained_receipts_verified_unchanged"])
        self.assertEqual(saved["phase"], "final-receipt-identity")
        self.assertIn("guest/launch.json", saved["private_receipt_errors"])

    def test_main_deleted_build_after_acceptance_fails(self):
        code, saved = self.successful_main_summary(lambda work: (work / "inputs/build.json").unlink())
        self.assertEqual(code, 1)
        self.assertFalse(saved["passed"])
        self.assertIn("inputs/build.json", saved["private_receipt_errors"])

    def test_main_changed_contract_after_acceptance_fails(self):
        def mutate(work):
            (work / "qemu-artifact-contract.json").write_text("changed contract snapshot\n")
        code, saved = self.successful_main_summary(mutate)
        self.assertEqual(code, 1)
        self.assertFalse(saved["passed"])
        self.assertTrue(saved["qemu_launch_attempted"])
        self.assertIn("qemu-artifact-contract.json", saved["private_receipt_errors"])

    def failed_main_summary(self, unreadable=None, diagnostic=None, serial_raw=None, trace_raw=None,
                            run_raw=None, omit_run=False):
        """Inject a read failure after an early preflight stop; never launch tools."""
        default_diagnostic = diagnostic is None and run_raw is None and not omit_run
        if default_diagnostic:
            diagnostic = {"error": "x" * 300, "qemu_exit_code": 1, "checks": 0}
        work = self.work / "raw"
        summary = self.work / "public/summary.json"
        qemu = self.work / "qemu"
        qemu.write_bytes(b"synthetic executable identity, never executed")
        real_identity = CI.identity

        def stop_before_fetch(_root):
            (work / "guest").mkdir()
            (work / "guest/serial.log").write_bytes(
                b"unqualified diagnostic\n" if serial_raw is None else serial_raw)
            if trace_raw is not None:
                (work / "guest/pdc-mmio.log").write_bytes(trace_raw)
            if not omit_run:
                (work / "guest/run.json").write_bytes(
                    (json.dumps(diagnostic) + "\n").encode() if run_raw is None else run_raw)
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

    def test_main_failed_summary_adds_progress_without_changing_failure_or_qualification(self):
        trace = FailureProgressTests.mmio_line()
        saved = self.failed_main_summary(
            diagnostic={"error": "synthetic pre-PID1 deadline", "guest_kernel_boot_observed": True,
                        "guest_pid1_observed": False},
            serial_raw=b"[    0.000000] Linux version synthetic\n", trace_raw=trace)
        diagnostic = saved["consumer_diagnostic"]
        self.assertEqual(diagnostic["boot_progress"]["messages"]["linux_banner"]["first_line"], 1)
        self.assertEqual(diagnostic["mmio_progress"]["soc_records"], 1)
        self.assertEqual(diagnostic["trace_identity"]["bytes"], len(trace))
        self.assertIn("synthetic source preflight failure", saved["error"])
        self.assertEqual(saved["phase"], "qemu-build-identity")
        self.assertFalse(saved["passed"])
        self.assertFalse(saved["raw_logs_published"])
        self.assertFalse(saved["retained_receipts_verified_unchanged"])
        self.assertFalse(diagnostic["qualified"])
        self.assertEqual(saved["qualified_receipt_snapshot_identities"], {})

    def test_main_prefixed_marker_diagnostic_preserves_the_original_failure(self):
        error = "missing, reordered, duplicated or incorrect guest observations"
        raw = (b"[    1.000000] TB371FC_MM8013_KTZ_V1 step=pid1 actual=1 expected=1\r\n"
               b"[    2.000000] TB371FC_ADC5_MULTI_EVENTS_V1 record=error step=iio-discovery code=-22\r\n"
               b"[    2.000001] TB371FC_ADC5_MULTI_EVENTS_V1 FAIL\r\n")
        saved = self.failed_main_summary(
            diagnostic={"error": error, "qemu_exit_code": 0, "checks": 0,
                        "guest_kernel_boot_observed": True, "guest_pid1_observed": True},
            serial_raw=raw)
        diagnostic = saved["consumer_diagnostic"]
        self.assertEqual(saved["consumer_failure"]["error"], error)
        self.assertEqual(diagnostic["last_checks"]["mm8013_ktz"],
                         {"step": "pid1", "actual": 1, "expected": 1})
        self.assertEqual(diagnostic["adc5_errors"],
                         [{"domain": "adc5_multi", "step": "iio-discovery", "code": -22}])
        self.assertEqual(diagnostic["failed_domains"], ["adc5_multi"])
        self.assertEqual(diagnostic["marker_progress"]["marker_lines"], 3)
        self.assertEqual(diagnostic["marker_progress"]["input"],
                         {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()})
        self.assertEqual(diagnostic["serial_identity"]["sha256"], hashlib.sha256(raw).hexdigest())
        self.assertFalse(diagnostic["summary_omitted"])
        self.assertLessEqual(len(json.dumps(diagnostic, sort_keys=True).encode("ascii")),
                             CI.DIAGNOSTIC_SUMMARY_BYTES)
        for field in ("passed", "raw_logs_published", "retained_receipts_verified_unchanged"):
            self.assertIs(saved[field], False)
        self.assertIs(diagnostic["qualified"], False)
        self.assertEqual(saved["qualified_receipt_snapshot_identities"], {})

    def test_new_trace_diagnostic_error_omits_exception_path_and_text(self):
        original = CI.observation

        def unreadable_trace(path):
            if path.name == "pdc-mmio.log":
                raise PermissionError(13, "PRIVATE_TRACE_DETAIL", "/PRIVATE_TRACE_PATH")
            return original(path)

        with mock.patch.object(CI, "observation", side_effect=unreadable_trace):
            saved = self.failed_main_summary(trace_raw=FailureProgressTests.mmio_line())
        self.assertEqual(saved["private_receipt_errors"]["guest/pdc-mmio.log"],
                         "OSError: trace diagnostic unavailable")
        self.assertNotIn("PRIVATE_TRACE", json.dumps(saved))
        self.assertFalse(saved["passed"])
        self.assertFalse(saved["raw_logs_published"])


    def test_missing_run_receipt_keeps_progress_without_inventing_guest_observations(self):
        saved = self.failed_main_summary(
            omit_run=True, trace_raw=FailureProgressTests.mmio_line(),
            serial_raw=(b"[    0.0] Linux version synthetic\n"
                        b"[    1.0] Run /init as init process\n"
                        b"TB371FC_MM8013_KTZ_V1 step=pid1 actual=1 expected=1\n"))
        diagnostic = saved["consumer_diagnostic"]
        self.assertEqual(diagnostic["run_receipt_status"], "missing")
        self.assertEqual(diagnostic["boot_progress"]["last_recognized"],
                         {"label": "init_process_attempt", "line": 2})
        self.assertEqual(diagnostic["mmio_progress"]["soc_records"], 1)
        self.assertIn("serial_identity", diagnostic)
        self.assertIn("trace_identity", diagnostic)
        self.assertNotIn("consumer_failure", saved)
        self.assertNotIn("qemu_exit_code", diagnostic)
        self.assertNotIn("checks", diagnostic)
        for field in ("qemu_launch_attempted", "guest_kernel_boot_observed",
                      "guest_pid1_observed", "passed", "raw_logs_published",
                      "retained_receipts_verified_unchanged"):
            self.assertIs(saved[field], False)
        self.assertIs(diagnostic["qualified"], False)
        self.assertIs(diagnostic["guest_checks_completed_observed"], False)
        self.assertEqual(saved["qualified_receipt_snapshot_identities"], {})

    def test_invalid_run_json_does_not_suppress_serial_or_trace_progress(self):
        saved = self.failed_main_summary(
            run_raw=b'{"unfinished": "PRIVATE_RUN_BYTES',
            serial_raw=b"[    0.0] Linux version synthetic\n",
            trace_raw=FailureProgressTests.mmio_line())
        diagnostic = saved["consumer_diagnostic"]
        self.assertEqual(diagnostic["run_receipt_status"], "invalid")
        self.assertIn("linux_banner", diagnostic["boot_progress"]["messages"])
        self.assertEqual(diagnostic["mmio_progress"]["soc_records"], 1)
        self.assertEqual(saved["private_receipt_errors"]["guest/run.json"],
                         "ValueError: run diagnostic unavailable")
        self.assertNotIn("PRIVATE_RUN", json.dumps(saved))
        self.assertNotIn("consumer_failure", saved)
        self.assertIs(saved["passed"], False)
        self.assertIs(diagnostic["qualified"], False)

    def test_nonobject_run_json_does_not_suppress_serial_or_trace_progress(self):
        saved = self.failed_main_summary(
            diagnostic=["PRIVATE_RUN_OBJECT"], trace_raw=FailureProgressTests.mmio_line(),
            serial_raw=b"[    0.0] Linux version synthetic\n")
        diagnostic = saved["consumer_diagnostic"]
        self.assertEqual(diagnostic["run_receipt_status"], "invalid")
        self.assertIn("linux_banner", diagnostic["boot_progress"]["messages"])
        self.assertEqual(diagnostic["mmio_progress"]["soc_records"], 1)
        self.assertNotIn("PRIVATE_RUN", json.dumps(saved))
        self.assertNotIn("consumer_failure", saved)
        self.assertIs(saved["guest_kernel_boot_observed"], False)
        self.assertIs(saved["guest_pid1_observed"], False)
        self.assertIs(saved["passed"], False)

    def test_unreadable_run_receipt_keeps_both_progress_readers_and_fixed_error(self):
        original = CI.observation

        def unreadable_run(path):
            if path.name == "run.json":
                raise PermissionError(13, "PRIVATE_RUN_DETAIL", "/PRIVATE_RUN_PATH")
            return original(path)

        with mock.patch.object(CI, "observation", side_effect=unreadable_run):
            saved = self.failed_main_summary(
                diagnostic={}, serial_raw=b"[    0.0] Linux version synthetic\n",
                trace_raw=FailureProgressTests.mmio_line())
        diagnostic = saved["consumer_diagnostic"]
        self.assertEqual(diagnostic["run_receipt_status"], "unreadable")
        self.assertIn("linux_banner", diagnostic["boot_progress"]["messages"])
        self.assertEqual(diagnostic["mmio_progress"]["soc_records"], 1)
        self.assertEqual(saved["private_receipt_errors"]["guest/run.json"],
                         "OSError: run diagnostic unavailable")
        self.assertNotIn("PRIVATE_RUN", json.dumps(saved))
        self.assertIs(saved["passed"], False)
        self.assertIs(saved["guest_pid1_observed"], False)

    def test_unreadable_serial_does_not_suppress_trace_progress(self):
        original = CI.observation

        def unreadable_serial(path):
            if path.name == "serial.log":
                raise ValueError("PRIVATE_SERIAL_DETAIL")
            return original(path)

        with mock.patch.object(CI, "observation", side_effect=unreadable_serial):
            saved = self.failed_main_summary(
                diagnostic={}, trace_raw=FailureProgressTests.mmio_line())
        diagnostic = saved["consumer_diagnostic"]
        self.assertEqual(diagnostic["run_receipt_status"], "readable")
        self.assertNotIn("boot_progress", diagnostic)
        self.assertNotIn("serial_identity", diagnostic)
        self.assertEqual(diagnostic["mmio_progress"]["soc_records"], 1)
        self.assertEqual(saved["private_receipt_errors"]["guest/serial.log"],
                         "ValueError: serial diagnostic unavailable")
        self.assertNotIn("PRIVATE_SERIAL", json.dumps(saved))
        self.assertIs(saved["passed"], False)
        self.assertIs(diagnostic["qualified"], False)

    def test_empty_serial_and_missing_run_still_retain_trace_progress(self):
        saved = self.failed_main_summary(
            omit_run=True, serial_raw=b"", trace_raw=FailureProgressTests.mmio_line())
        diagnostic = saved["consumer_diagnostic"]
        self.assertEqual(diagnostic["run_receipt_status"], "missing")
        self.assertNotIn("boot_progress", diagnostic)
        self.assertNotIn("serial_identity", diagnostic)
        self.assertEqual(diagnostic["mmio_progress"]["soc_records"], 1)
        self.assertIs(saved["guest_kernel_boot_observed"], False)
        self.assertIs(saved["passed"], False)
        self.assertIs(saved["retained_receipts_verified_unchanged"], False)


    def test_overlapping_observation_and_final_hash_failures_keep_fixed_errors(self):
        original_observation = CI.observation
        original_identity = CI.identity
        for filename, label in (("run.json", "run"), ("serial.log", "serial"),
                                ("pdc-mmio.log", "trace")):
            scenario = self.work / label
            scenario.mkdir()

            def unreadable_observation(path):
                if path.name == filename:
                    raise PermissionError(13, "PRIVATE_REPEAT_DETAIL", "/PRIVATE_REPEAT_PATH")
                return original_observation(path)

            def unreadable_identity(path):
                if path.name == filename:
                    raise PermissionError(13, "PRIVATE_REPEAT_DETAIL", "/PRIVATE_REPEAT_PATH")
                return original_identity(path)

            with self.subTest(filename=filename), mock.patch.object(self, "work", scenario), \
                    mock.patch.object(CI, "observation", side_effect=unreadable_observation), \
                    mock.patch.object(CI, "identity", side_effect=unreadable_identity):
                saved = self.failed_main_summary(
                    diagnostic={}, serial_raw=b"[    0.0] Linux version synthetic\n",
                    trace_raw=FailureProgressTests.mmio_line())
            self.assertEqual(saved["private_receipt_errors"]["guest/" + filename],
                             "OSError: " + label + " diagnostic unavailable")
            self.assertNotIn("PRIVATE_REPEAT", json.dumps(saved))
            self.assertIs(saved["passed"], False)
            self.assertIs(saved["retained_receipts_verified_unchanged"], False)
            self.assertIs(saved["consumer_diagnostic"]["qualified"], False)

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

    def test_launch_is_pre_execution_state_with_distinct_guard_argv(self):
        self.assertNotIn("qemu_launch_attempted", self.launch)
        self.assertTrue(all(self.launch[name] is False for name in (
            "guest_checks_completed", "guest_kernel_boot_observed", "guest_pid1_observed")))
        self.assertNotEqual(self.launch["argv"], self.launch["guard_validated_argv"])
        self.accept()

    def test_every_launch_shared_field_is_bound_to_the_run(self):
        for name in FIXTURE_LAUNCH_FIELDS:
            with self.subTest(field=name):
                original = self.launch[name]
                self.launch[name] = None
                with self.assertRaises(ValueError):
                    self.accept()
                self.launch[name] = original

    def test_launch_phase_and_complete_identity_are_required(self):
        original = copy.deepcopy(self.launch)
        for name in ("guest_checks_completed", "guest_kernel_boot_observed", "guest_pid1_observed"):
            with self.subTest(flag=name):
                self.launch[name] = True
                with self.assertRaises(ValueError):
                    self.accept()
                self.launch = copy.deepcopy(original)
        self.launch["qemu_launch_attempted"] = False
        with self.assertRaises(ValueError):
            self.accept()
        self.launch = copy.deepcopy(original)
        del self.launch["qemu_source_tree"]
        with self.assertRaises(ValueError):
            self.accept()

    def test_launch_identity_equality_preserves_json_types(self):
        changes = ((lambda row: row.__setitem__("host_hardware_forwarding", 0)),
                   (lambda row: row["qemu"].__setitem__("bytes", 64.0)),
                   (lambda row: row["launch_artifacts"]["Image"].__setitem__("bytes", 256.0)),
                   (lambda row: row.__setitem__("pdc_trace_file_limit_bytes", float(64 * 1024 * 1024))))
        for change in changes:
            original = copy.deepcopy(self.launch)
            change(self.launch)
            with self.assertRaises(ValueError):
                self.accept()
            self.launch = original

    def test_shared_launch_fields_still_require_valid_build_and_descriptor_shapes(self):
        changes = ((lambda row: row["launch_artifacts"]["Image"].__setitem__("bytes", 257)),
                   (lambda row: row["launch_fds"].__setitem__("Image", row["qemu_fd"])),
                   (lambda row: row.__setitem__("argv", [])),
                   (lambda row: row.__setitem__("guard_validated_argv", "not an argv array")),
                   (lambda row: row["qemu"].__setitem__("bytes", 64.0)))
        for change in changes:
            original = copy.deepcopy(self.run)
            change(self.run)
            self.launch = fixture_launch(self.run)
            with self.assertRaises(ValueError):
                self.accept()
            self.run = original
            self.launch = fixture_launch(self.run)

    def test_main_launch_mismatch_is_bounded_unqualified_failure(self):
        code, saved = self.successful_main_summary(
            before_accept=lambda run, launch: launch["argv"].append("different retained argv"))
        self.assertEqual(code, 1)
        self.assertFalse(saved["passed"])
        self.assertLessEqual(len(saved["error"]), 240)
        self.assertEqual(saved["phase"], "run-composite-consumer-checks")
        self.assertFalse(saved["consumer_diagnostic"]["qualified"])
        self.assertFalse(saved["retained_receipts_verified_unchanged"])
        self.assertNotIn("guest/launch.json", saved["qualified_receipt_snapshot_identities"])
        self.assertNotIn("adc5_checks", saved)



class FinalReceiptTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.work = Path(self.directory.name)
        self.qualified = {}
        for name in CI.QUALIFIED_RECEIPTS:
            path = self.work / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("synthetic retained identity\n")
            self.qualified[name] = CI.observation(path)[1]

    def test_success_requires_all_six_unchanged_retained_snapshots(self):
        hashes, errors, unchanged = CI.final_receipts(self.work, self.qualified, True)
        self.assertTrue(unchanged)
        self.assertEqual(errors, {})
        self.assertEqual(set(hashes), set(CI.QUALIFIED_RECEIPTS))

    def test_removed_required_raw_evidence_is_not_silently_skipped(self):
        for name in CI.QUALIFIED_RECEIPTS:
            with self.subTest(receipt=name):
                path = self.work / name
                original = path.read_bytes()
                path.unlink()
                _, errors, unchanged = CI.final_receipts(self.work, self.qualified, True)
                self.assertFalse(unchanged)
                self.assertIn(name, errors)
                path.write_bytes(original)

    def test_changed_required_evidence_does_not_get_a_new_success_hash(self):
        for name in CI.QUALIFIED_RECEIPTS:
            with self.subTest(receipt=name):
                path = self.work / name
                original = path.read_bytes()
                path.write_text("different retained data\n")
                hashes, errors, unchanged = CI.final_receipts(self.work, self.qualified, True)
                self.assertFalse(unchanged)
                self.assertIn(name, errors)
                self.assertNotEqual(hashes[name]["sha256"], self.qualified[name]["sha256"])
                path.write_bytes(original)

    def test_incomplete_qualified_inventory_cannot_be_marked_unchanged(self):
        del self.qualified["guest/run.json"]
        _, errors, unchanged = CI.final_receipts(self.work, self.qualified, True)
        self.assertFalse(unchanged)
        self.assertIn("qualification", errors)

    def test_existing_diagnostics_after_failure_do_not_qualify_a_run(self):
        _, errors, unchanged = CI.final_receipts(self.work, self.qualified, False)
        self.assertFalse(unchanged)
        self.assertEqual(errors, {})


class MultiConsumerHandoffTests(unittest.TestCase):
    def setUp(self):
        ConsumerHandoffTests.setUp(self)
        profile = mock.patch.object(CI, "LINUX_PROFILE", CI.MULTI_ADC5_PROFILE)
        profile.start()
        self.addCleanup(profile.stop)
        self.run["profile"] = self.build["profile"] = CI.MULTI_ADC5_PROFILE
        self.run.pop("adc5_events")
        self.run.pop("adc5_event_trace")
        (self.work / "guest/pdc-mmio.log").write_text(
            "synthetic component evidence\n" * 199 + "qemu_system_shutdown_request reason=6\n")
        trace = CI.observation(self.work / "guest/pdc-mmio.log")[1]
        for name in ("pdc_mmio", "llcc_mmio"):
            self.run[name]["trace"] = copy.deepcopy(trace)
            self.run[name]["guest_shutdown_trace_line"] = 200
        self.run["pdc_trace_artifact"] = copy.deepcopy(trace)
        self.run["observation_snapshot_identities"]["trace"] = copy.deepcopy(trace)
        endpoints = []
        for index, (sid, apid, hwirq) in enumerate(((0, 18, 0x03100012),
                                                  (2, 16, 0x23100010), (4, 19, 0x43100013))):
            parent = f"/sys/devices/platform/synthetic/pmic@{sid}/adc@3100"
            endpoints.append({"sid": sid, "reference_apid": apid, "hwirq": hwirq,
                              "linux_virq": 121 + index, "driver": "qcom-spmi-adc5",
                              "irq_chip": "pmic_arb", "irq_action": "pm-adc5",
                              "of_node": f"/soc@0/spmi@c440000/pmic@{sid}/adc@3100",
                              "metadata": {str(n): "synthetic" for n in range(10)},
                              "total_irq_delta": 2, "parent_device_path": parent,
                              "iio_device_path": parent + f"/iio:device{index}"})
        conversions, delivery = [], []
        for seq, (sid, channel, apid) in enumerate((sid, ch, apid)
                                                 for sid, apid in ((0, 18), (2, 16), (4, 19))
                                                 for ch in (0, 1)):
            value = 0 if channel == 0 else 1250021
            item = {"sequence": seq, "sid": sid, "channel": channel,
                    "reference_apid": apid, "value": value, "irq_delta": 1,
                    "irq_delta_by_cpu": {"0": 0, "1": 1},
                    "peer_irq_delta_by_sid": {str(peer): {"0": 0, "1": 0}
                                              for peer in (0, 2, 4) if peer != sid}}
            conversions.append(item)
            delivery.append({"sequence": seq, "sid": sid, "channel": channel,
                             "reference_apid": apid, "reference_ppid": (sid << 8) | 0x31,
                             "processed_integer": value, "reference_code": 0 if channel == 0 else 0x4b43,
                             "status1_poll_transactions": 0,
                             "gic": {"id": seq + 1, "cpu": 1, "affinity": 0x100, "mode": 1,
                                     "iar_line": 100 + seq * 10, "eoir_line": 101 + seq * 10,
                                     "dir_line": 106 + seq * 10, "end_line": 106 + seq * 10}})
        self.adc = {"checks": 30, "metadata_records": 30, "endpoints": endpoints,
                    "cpu_ids": [0, 1], "irq_snapshots": [{} for _ in range(27)],
                    "quiet_snapshot_count_each": 10, "quiet_minimum_interval_ns": 100000000,
                    "conversions": conversions, "spmi_irq_delivery_requires_same_run_trace": True,
                    "physical_samples_obtained": False, "permanent_quiescence_proven": False}
        self.event = {"trace": copy.deepcopy(self.run["pdc_trace_artifact"]),
                      "guest_shutdown_trace_line": 200, "conversions": delivery,
                      "endpoints": [{"sid": e["sid"], "reference_apid": e["reference_apid"]}
                                    for e in endpoints],
                      "selected_gic513_lifecycles": 6, "selected_eoimode": 1,
                      "selected_status1_poll_transactions": 0,
                      "non_selected_status1_poll_transactions": 3,
                      "non_selected_adc5_gic513_lifecycles": 0,
                      "unrelated_gic513_lifecycles": 1,
                      "non_selected_adc5_conversions": [
                          {"sid": 4, "reference_apid": 19, "channel": 6, "gic": None,
                           "status1_poll_transactions": 3, "qualified_as_selected_reference": False}],
                      "polling_contract_scope": "six selected reference conversions",
                      "gic513_lifecycles_total": 7, "other_gic513_lifecycles": 1,
                      "spmi_pdc_gic_reference_delivery_observed": True,
                      "polling_fallback_accepted": False,
                      "physical_adc_accuracy_or_latency_verified": False,
                      "permanent_irq_quiescence_proven": False}
        self.run["adc5_multi_events"] = self.adc
        self.run["adc5_multi_event_trace"] = self.event
        self.event["gic513_cycle_classification"] = [
            {"id": 0, "cpu": 0, "affinity": 0, "mode": 1, "iar_line": 10, "eoir_line": 11,
             "dir_line": 16, "end_line": 16, "classification": "other-parent-cycle", "adc5_owner": None},
            *[{**copy.deepcopy(item["gic"]), "classification": "selected-reference", "adc5_owner": {
                "sid": item["sid"], "reference_apid": item["reference_apid"], "channel": item["channel"],
                "selected": True}} for item in delivery]]
        self.launch = fixture_launch(self.run)

    def accept(self):
        ConsumerHandoffTests.accept(self)

    def test_three_endpoints_allow_separately_accounted_other_parent_cycle(self):
        self.accept()
        summary = CI.adc5_summary(self.run)
        self.assertEqual(summary["adc5_reference_conversions"], 6)
        self.assertEqual(summary["adc5_endpoint_total_irq_deltas"], [2, 2, 2])
        self.assertEqual(summary["adc5_other_gic513_lifecycles"], 1)
        self.assertEqual(summary["adc5_selected_status1_poll_transactions"], 0)
        self.assertNotIn("adc5_status1_poll_transactions", summary)
        self.assertFalse(summary["adc5_physical_samples_obtained"])

    def test_old_single_domain_cannot_be_added_to_multi_result(self):
        self.run["adc5_events"] = {"checks": 10}
        with self.assertRaises(ValueError):
            self.accept()

    def test_identical_values_do_not_excuse_aliased_endpoint_identity(self):
        for key in ("linux_virq", "reference_apid", "of_node", "iio_device_path", "parent_device_path"):
            with self.subTest(field=key):
                old = self.adc["endpoints"][1][key]
                self.adc["endpoints"][1][key] = self.adc["endpoints"][0][key]
                with self.assertRaises(ValueError):
                    self.accept()
                self.adc["endpoints"][1][key] = old

    def test_endpoint_total_two_cannot_replace_two_independent_deliveries(self):
        self.adc["conversions"][0]["irq_delta"] = 0
        self.adc["conversions"][1]["irq_delta"] = 2
        with self.assertRaises(ValueError):
            self.accept()

    def test_target_success_cannot_hide_peer_irq_change(self):
        self.adc["conversions"][0]["peer_irq_delta_by_sid"]["2"]["1"] = 1
        with self.assertRaises(ValueError):
            self.accept()

    def test_omitted_peer_cpu_is_not_a_zero_vector(self):
        del self.adc["conversions"][2]["peer_irq_delta_by_sid"]["0"]["0"]
        with self.assertRaises(ValueError):
            self.accept()

    def test_child_irq_cpu_must_match_its_own_gic_cycle(self):
        self.event["conversions"][2]["gic"]["cpu"] = 0
        with self.assertRaises(ValueError):
            self.accept()

    def test_reused_parent_cycle_cannot_complete_two_endpoints(self):
        self.event["conversions"][2]["gic"]["id"] = 1
        with self.assertRaises(ValueError):
            self.accept()

    def test_cycle_outside_retained_trace_is_rejected(self):
        self.event["conversions"][-1]["gic"].update(dir_line=201, end_line=201)
        with self.assertRaises(ValueError):
            self.accept()

    def test_shared_parent_total_cannot_stand_in_for_six_selected_cycles(self):
        self.event["selected_gic513_lifecycles"] = 5
        self.event["other_gic513_lifecycles"] = 2
        with self.assertRaises(ValueError):
            self.accept()

    def test_six_equal_values_cannot_hide_wrong_apid_or_ppid(self):
        for key, bad in (("reference_apid", 18), ("reference_ppid", 0x31)):
            with self.subTest(field=key):
                old = self.event["conversions"][2][key]
                self.event["conversions"][2][key] = bad
                with self.assertRaises(ValueError):
                    self.accept()
                self.event["conversions"][2][key] = old

    def test_multi_mode0_and_polling_are_outside_selected_contract(self):
        self.event["conversions"][0]["gic"]["mode"] = 0
        with self.assertRaises(ValueError):
            self.accept()
        self.event["conversions"][0]["gic"]["mode"] = 1
        self.event["conversions"][4]["status1_poll_transactions"] = 1
        with self.assertRaises(ValueError):
            self.accept()

    def test_multi_trace_must_share_the_same_full_snapshot(self):
        self.event["trace"]["sha256"] = "f" * 64
        with self.assertRaises(ValueError):
            self.accept()

    def test_reference_scope_cannot_be_upgraded_to_physical(self):
        self.event["physical_adc_accuracy_or_latency_verified"] = True
        with self.assertRaises(ValueError):
            self.accept()

    def test_multi_numeric_fields_do_not_accept_bool_or_float_aliases(self):
        fields = [(self.adc, "checks"), (self.adc["endpoints"][0], "sid"),
                  (self.adc["endpoints"][0], "total_irq_delta"),
                  (self.adc, "quiet_minimum_interval_ns"),
                  (self.adc["conversions"][0], "sequence"),
                  (self.adc["conversions"][0], "value"),
                  (self.adc["conversions"][0], "irq_delta"),
                  (self.event["conversions"][0], "reference_code"),
                  (self.event["conversions"][0], "status1_poll_transactions"),
                  (self.event["conversions"][0]["gic"], "dir_line"),
                  (self.event, "selected_gic513_lifecycles"),
                  (self.event, "selected_eoimode"),
                  (self.event, "selected_status1_poll_transactions"),
                  (self.event["endpoints"][0], "sid")]
        for record, name in fields:
            original = record[name]
            bad = bool(original) if original in (0, 1) else float(original)
            with self.subTest(field=name, original=original, substitute=bad):
                record[name] = bad
                with self.assertRaises(ValueError):
                    self.accept()
                record[name] = original

    def test_selected_poll_total_and_scope_must_match_the_six_requests(self):
        for name, bad in (("selected_status1_poll_transactions", 1),
                          ("polling_contract_scope", "all ADC transactions")):
            original = self.event[name]
            with self.subTest(field=name):
                self.event[name] = bad
                with self.assertRaises(ValueError):
                    self.accept()
                self.event[name] = original

    def test_each_endpoint_requires_its_irq_chip_and_action(self):
        for endpoint in self.adc["endpoints"]:
            for name in ("irq_chip", "irq_action"):
                original = endpoint.pop(name)
                with self.subTest(sid=endpoint["sid"], field=name, missing=True):
                    with self.assertRaises(ValueError):
                        self.accept()
                endpoint[name] = "different IRQ identity"
                with self.subTest(sid=endpoint["sid"], field=name, missing=False):
                    with self.assertRaises(ValueError):
                        self.accept()
                endpoint[name] = original

    def test_detailed_classifications_and_partition_counts_are_required(self):
        changes = ((lambda event: event.__setitem__("gic513_cycle_classification", [])),
                   (lambda event: event["gic513_cycle_classification"].pop()),
                   (lambda event: event["gic513_cycle_classification"].__setitem__(
                       1, copy.deepcopy(event["gic513_cycle_classification"][0]))),
                   (lambda event: event.__setitem__("unrelated_gic513_lifecycles", 0)),
                   (lambda event: event.__setitem__("non_selected_adc5_gic513_lifecycles", 1)))
        for change in changes:
            original = copy.deepcopy(self.event)
            change(self.event)
            with self.assertRaises(ValueError):
                self.accept()
            self.event.clear()
            self.event.update(original)

    def test_selected_classification_must_match_owner_and_full_cycle(self):
        changes = ((lambda row: row["adc5_owner"].__setitem__("sid", 2)),
                   (lambda row: row["adc5_owner"].__setitem__("reference_apid", 16)),
                   (lambda row: row["adc5_owner"].__setitem__("selected", 1)),
                   (lambda row: row.__setitem__("classification", "other-parent-cycle")),
                   (lambda row: row.__setitem__("eoir_line", 102)))
        for change in changes:
            row = self.event["gic513_cycle_classification"][1]
            original = copy.deepcopy(row)
            change(row)
            with self.assertRaises(ValueError):
                self.accept()
            row.clear()
            row.update(original)

    def test_other_parent_mode0_on_another_board_cpu_is_allowed(self):
        row = self.event["gic513_cycle_classification"][0]
        row.update(cpu=7, affinity=0x700, mode=0, dir_line=None, end_line=row["eoir_line"])
        self.assertNotIn(7, self.adc["cpu_ids"])
        self.accept()

    def add_non_selected_irq(self, cycle_id, start, polls=0):
        cycle = {"id": cycle_id, "cpu": 0, "affinity": 0, "mode": 1,
                 "iar_line": start, "eoir_line": start + 1, "dir_line": start + 6, "end_line": start + 6}
        self.event["non_selected_adc5_conversions"].append({
            "sid": 4, "reference_apid": 19, "channel": 6, "gic": copy.deepcopy(cycle),
            "status1_poll_transactions": polls, "qualified_as_selected_reference": False})
        self.event["gic513_cycle_classification"].append({
            **cycle, "classification": "non-selected-adc5",
            "adc5_owner": {"sid": 4, "reference_apid": 19, "channel": 6, "selected": False}})
        for name in ("gic513_lifecycles_total", "other_gic513_lifecycles", "non_selected_adc5_gic513_lifecycles"):
            self.event[name] += 1
        self.event["non_selected_status1_poll_transactions"] += polls

    def test_non_selected_irq_repeats_and_poll_only_observations_are_separate(self):
        self.add_non_selected_irq(7, 170)
        self.add_non_selected_irq(8, 180, polls=1)
        self.accept()
        self.assertEqual(self.event["non_selected_adc5_gic513_lifecycles"], 2)
        self.assertEqual(len(self.event["non_selected_adc5_conversions"]), 3)
        self.assertEqual(self.event["non_selected_status1_poll_transactions"], 4)
        self.assertEqual(self.event["unrelated_gic513_lifecycles"], 1)

    def test_non_selected_irq_owner_cannot_alias_a_selected_cycle(self):
        self.add_non_selected_irq(7, 170)
        self.event["non_selected_adc5_conversions"][-1]["gic"] = copy.deepcopy(
            self.event["conversions"][0]["gic"])
        with self.assertRaises(ValueError):
            self.accept()

    def test_non_selected_polling_accounting_cannot_create_an_irq(self):
        item = self.event["non_selected_adc5_conversions"][0]
        item["status1_poll_transactions"] = 0
        self.event["non_selected_status1_poll_transactions"] = 0
        with self.assertRaises(ValueError):
            self.accept()
        item["status1_poll_transactions"] = 3
        with self.assertRaises(ValueError):
            self.accept()

    def test_all_classified_cycles_require_typed_ordered_completion(self):
        changes = ((lambda row: row.__setitem__("id", False)),
                   (lambda row: row.__setitem__("affinity", 0x100)),
                   (lambda row: row.__setitem__("mode", True)),
                   (lambda row: row.__setitem__("dir_line", None)),
                   (lambda row: row.update(mode=0, end_line=row["eoir_line"])),
                   (lambda row: row.update(dir_line=105, end_line=105)),
                   (lambda row: row.__setitem__("classification", "unknown")))
        for change in changes:
            row = self.event["gic513_cycle_classification"][0]
            original = copy.deepcopy(row)
            change(row)
            with self.assertRaises(ValueError):
                self.accept()
            row.clear()
            row.update(original)

    def test_multi_container_shapes_fail_before_field_access(self):
        locations = ((self.run, "adc5_multi_events"), (self.run, "adc5_multi_event_trace"),
                     (self.adc, "endpoints"), (self.adc, "conversions"), (self.adc, "irq_snapshots"),
                     (self.adc["endpoints"][0], "metadata"), (self.event, "trace"),
                     (self.event, "conversions"), (self.event["conversions"][0], "gic"),
                     (self.event, "endpoints"), (self.event, "gic513_cycle_classification"),
                     (self.event, "non_selected_adc5_conversions"))
        for row, name in locations:
            original = row[name]
            for value in (None, "not a receipt container", 3):
                with self.subTest(field=name, value=value):
                    row[name] = value
                    with self.assertRaises(ValueError):
                        self.accept()
            row[name] = original
        for row, name in ((self.adc, "endpoints"), (self.adc, "conversions"),
                          (self.event, "conversions"), (self.event, "gic513_cycle_classification")):
            original = row[name][0]
            row[name][0] = None
            with self.assertRaises(ValueError):
                self.accept()
            row[name][0] = original

    def test_main_malformed_multi_emits_bounded_unqualified_summary(self):
        code, saved = ConsumerHandoffTests.successful_main_summary(
            self, before_accept=lambda run, launch: run.__setitem__("adc5_multi_events", None))
        self.assertEqual(code, 1)
        self.assertFalse(saved["passed"])
        self.assertLessEqual(len(saved["error"]), 240)
        self.assertIn("must be a JSON object", saved["error"])
        self.assertFalse(saved["consumer_diagnostic"]["qualified"])
        self.assertNotIn("guest/run.json", saved["qualified_receipt_snapshot_identities"])
        self.assertNotIn("adc5_checks", saved)

    def test_main_complete_multi_qualifies_the_same_six_retained_snapshots(self):
        code, saved = ConsumerHandoffTests.successful_main_summary(self)
        self.assertEqual(code, 0)
        self.assertTrue(saved["passed"])
        self.assertTrue(saved["retained_receipts_verified_unchanged"])
        self.assertEqual(set(saved["qualified_receipt_snapshot_identities"]), set(CI.QUALIFIED_RECEIPTS))
        self.assertEqual(saved["adc5_reference_conversions"], 6)
        self.assertEqual(saved["adc5_other_gic513_lifecycles"], 1)




class FailureProgressTests(unittest.TestCase):
    def test_boot_labels_keep_positions_and_omit_message_payloads(self):
        raw = (b"[    0.000000] Linux version private-build-host\r\n"
               b"unclassified secret token\n"
               b"[    2.100000] devtmpfs: initialized\n"
               b"[    3.000000] Run /init as init process\n"
               b"[    4.000000] Kernel panic - not syncing: private-detail\n")
        result = CI.boot_message_diagnostic(raw)
        self.assertTrue(result["diagnostic_only"])
        self.assertFalse(result["raw_text_published"])
        self.assertEqual(result["complete_lines"], 5)
        self.assertEqual(result["messages"]["linux_banner"],
                         {"count": 1, "first_line": 1, "last_line": 1})
        self.assertEqual(result["messages"]["init_process_attempt"]["first_line"], 4)
        self.assertEqual(result["last_recognized"],
                         {"label": "kernel_panic_message", "line": 5})
        self.assertNotIn("private", json.dumps(result))
        self.assertNotIn("secret", json.dumps(result))
        self.assertNotIn("passed", result)

    def test_incomplete_embedded_and_overlong_boot_messages_are_not_recognized(self):
        raw = (b"not a prefix Linux version hidden\n"
               + b"Linux version " + b"x" * 1024 + b"\n"
               + b"Kernel panic - not syncing: incomplete")
        result = CI.boot_message_diagnostic(raw)
        self.assertEqual(result["messages"], {})
        self.assertIsNone(result["last_recognized"])
        self.assertTrue(result["partial_final_line"])
        self.assertEqual(result["overlong_lines_ignored"], 1)

    def test_tail_cut_discards_partial_first_record_and_keeps_original_line_numbers(self):
        raw = b"Linux version " + b"x" * 50 + b"\nRun /init as init process\n"
        with mock.patch.object(CI, "DIAGNOSTIC_WINDOW_BYTES", 40):
            result = CI.boot_message_diagnostic(raw)
        self.assertEqual(result["start_byte"], 65)
        self.assertEqual(result["first_complete_line"], 2)
        self.assertNotIn("linux_banner", result["messages"])
        self.assertEqual(result["last_recognized"], {"label": "init_process_attempt", "line": 2})

    def test_repeated_boot_messages_have_constant_output_cardinality(self):
        result = CI.boot_message_diagnostic(b"initcall example returned 0 after 1 usecs\n" * 4096)
        self.assertEqual(result["messages"]["initcall_message"],
                         {"count": 4096, "first_line": 1, "last_line": 4096})
        self.assertLess(len(json.dumps(result)), 2048)
        with self.assertRaises(ValueError):
            CI.boot_message_diagnostic("not bytes")

    @staticmethod
    def mmio_line(operation="read", cpu="0", address="b220020", size="4"):
        return ("memory_region_ops_%s cpu %s mr 0xdeadbeef addr 0x%s "
                "value 0xcafebabe size %s name 'test-registers'\n"
                % (operation, cpu, address, size)).encode()

    def test_mmio_diagnostic_omits_values_pointers_and_arbitrary_names(self):
        raw = (self.mmio_line() + self.mmio_line("write", "1")
               + self.mmio_line(address="80000000") + self.mmio_line(cpu="8")
               + self.mmio_line(size="16") + self.mmio_line()[:-1])
        result = CI.mmio_progress_diagnostic(raw)
        self.assertEqual(result["format_records"], 5)
        self.assertEqual(result["soc_records"], 2)
        self.assertEqual(result["omitted_numeric_records"], 3)
        self.assertTrue(result["partial_final_line"])
        self.assertEqual(result["tail"][0],
                         {"line": 1, "operation": "read", "cpu": 0,
                          "guest_address": "0x0b220020", "size": 4,
                          "region_sha256": "b14e065b6d59f6c0f1b712fdd155b4dd24a0edfa74010a3af51d76a1fc5aea15"})
        self.assertEqual(result["tail"][1]["operation"], "write")
        for private in ("deadbeef", "cafebabe", "test-registers", "80000000"):
            self.assertNotIn(private, json.dumps(result))
        self.assertFalse(result["raw_text_published"])

    def test_mmio_tail_keeps_only_eight_records_without_claiming_device_completion(self):
        result = CI.mmio_progress_diagnostic(self.mmio_line() * 18)
        self.assertEqual(result["soc_records"], 18)
        self.assertEqual([row["line"] for row in result["tail"]], list(range(11, 19)))
        self.assertTrue(result["diagnostic_only"])
        self.assertNotIn("completed", result)
        self.assertNotIn("qualified", result)
        self.assertLess(len(json.dumps(result)), 4096)

    def test_empty_and_unrecognized_bytes_do_not_invent_progress(self):
        for raw in (b"", b"\xff\x00unknown\n", b"Run /private/path as init process\n"):
            self.assertEqual(CI.boot_message_diagnostic(raw)["messages"], {})
            self.assertEqual(CI.mmio_progress_diagnostic(raw)["tail"], [])


class MarkerDiagnosticTests(unittest.TestCase):
    def test_bare_and_timestamp_records_keep_finite_fields_and_original_line_identities(self):
        rows = [
            b"TB371FC_MM8013_KTZ_V1 step=pid1 actual=1 expected=1",
            b"[    1.250000] TB371FC_MM8013_KTZ_V1 step=uname actual=0 expected=0\r",
            b"[2] TB371FC_ADC5_MULTI_EVENTS_V1 record=error step=iio-discovery code=-22",
            b"[2.1] TB371FC_ADC5_MULTI_EVENTS_V1 FAIL",
            b"TB371FC_MM8013_KTZ_V1 step=complete actual=0 expected=0",
        ]
        raw = b"\n".join(rows) + b"\n"
        result = CI.consumer_diagnostic({"guest_checks_completed": True}, raw)
        progress = result["marker_progress"]
        self.assertEqual(result["last_checks"]["mm8013_ktz"],
                         {"step": "complete", "actual": 0, "expected": 0})
        self.assertEqual(result["adc5_errors"],
                         [{"domain": "adc5_multi", "step": "iio-discovery", "code": -22}])
        self.assertEqual(result["failed_domains"], ["adc5_multi"])
        self.assertEqual(progress["marker_lines"], 5)
        self.assertEqual(progress["rejected_lines"], 0)
        generic = progress["domains"]["mm8013_ktz"]
        self.assertEqual([generic[name]["count"] for name in ("marker", "check", "complete")],
                         [3, 3, 1])
        for row, number in ((generic["marker"]["first"], 1), (generic["complete"]["last"], 5)):
            self.assertEqual(row, {"line": number, "bytes": len(rows[number - 1]),
                                   "sha256": hashlib.sha256(rows[number - 1]).hexdigest()})
        self.assertEqual(progress["domains"]["adc5_multi"]["FAIL"]["last"]["line"], 4)
        self.assertIs(progress["full_input_scanned"], True)
        self.assertIs(progress["raw_text_published"], False)
        self.assertIs(result["qualified"], False)
        self.assertIs(result["guest_checks_completed_observed"], True)
        self.assertNotIn("passed", result)

    def test_multiple_bad_prefix_control_and_malformed_records_are_only_counted(self):
        marker = b"TB371FC_MM8013_KTZ_V1 "
        adc = b"TB371FC_ADC5_MULTI_EVENTS_V1 "
        rows = [
            marker + b"step=pid1 actual=1 expected=1 " + marker + b"FAIL",
            b"PRIVATE_PREFIX " + marker + b"step=pid1 actual=1 expected=1",
            marker + b"step=pid1 actual=PRIVATE_VALUE expected=1",
            adc + b"record=error step=bad code=PRIVATE_ERROR",
            marker + b"FAIL PRIVATE_SUFFIX",
            marker + b"step=pid1 actual=1 expected=1\r\r",
            marker + b"step=pid1 actual=1\rexpected=1",
            marker + b"record=metadata value=\xff",
            adc + b"record=metadata key=path value=/PRIVATE_PATH",
        ]
        result = CI.consumer_diagnostic({}, b"\n".join(rows) + b"\n")
        progress = result["marker_progress"]
        self.assertEqual(progress["marker_lines"], 9)
        self.assertEqual(progress["rejected_lines"], 8)
        self.assertEqual(progress["rejected_reasons"],
                         {"incomplete": 0, "overlong": 0, "multiple_markers": 1,
                          "prefix": 1, "controls": 3, "payload": 3})
        self.assertEqual(progress["rejected_first"]["line"], 1)
        self.assertEqual(progress["rejected_last"]["line"], 8)
        self.assertEqual(progress["domains"]["adc5_multi"]["unclassified_payload_count"], 1)
        self.assertEqual(result["last_checks"], {})
        self.assertEqual(result["failed_domains"], [])
        self.assertEqual(result["adc5_errors"], [])
        self.assertNotIn("PRIVATE", json.dumps(result))
        self.assertIs(result["qualified"], False)

    def test_overlong_and_unterminated_records_do_not_supply_check_or_complete_events(self):
        marker = b"TB371FC_MM8013_KTZ_V1 "
        valid = marker + b"step=pid1 actual=1 expected=1\r"
        long_line = marker + b"x" * CI.DIAGNOSTIC_LINE_BYTES
        partial = marker + b"step=complete actual=0 expected=0"
        raw = b"unrelated\n" + valid + b"\n" + long_line + b"\n" + partial
        result = CI.consumer_diagnostic({}, raw)
        progress = result["marker_progress"]
        self.assertEqual(progress["marker_lines"], 3)
        self.assertEqual(progress["rejected_lines"], 2)
        self.assertEqual(progress["rejected_reasons"]["overlong"], 1)
        self.assertEqual(progress["rejected_reasons"]["incomplete"], 1)
        self.assertTrue(progress["partial_final_line"])
        generic = progress["domains"]["mm8013_ktz"]
        self.assertEqual(generic["check"]["count"], 1)
        self.assertNotIn("complete", generic)
        self.assertEqual(generic["marker"]["first"],
                         {"line": 2, "bytes": len(valid), "sha256": hashlib.sha256(valid).hexdigest()})
        self.assertEqual(progress["rejected_last"],
                         {"line": 4, "bytes": len(partial), "sha256": hashlib.sha256(partial).hexdigest()})
        for bad in ("not bytes", None):
            with self.assertRaises(ValueError):
                CI.marker_progress_diagnostic(bad)

    def test_many_records_keep_fixed_cardinality_bounded_output_and_complete_is_literal_only(self):
        prefixes = (b"TB371FC_MM8013_KTZ_V1", b"TB371FC_PDC_LEGACY_V1",
                    b"TB371FC_LLCC_REFERENCE_V1", b"TB371FC_ADC5_EVENTS_V1",
                    b"TB371FC_ADC5_MULTI_EVENTS_V1")
        one = []
        for prefix in prefixes:
            one.extend((prefix + b" step=" + b"x" * 64
                        + b" actual=-9999999999999999999 expected=-9999999999999999999\n",
                        prefix + b" step=complete actual=0 expected=0\n",
                        prefix + b" step=complete actual=1 expected=1\n",
                        prefix + b" FAIL\n",
                        prefix + b" record=metadata private=/PRIVATE_PATH\n"))
            if b"ADC5" in prefix:
                one.append(prefix + b" record=error step=" + b"x" * 64 + b" code=-9999999999999999999\n")
        raw = b"".join(one) * 128
        result = CI.consumer_diagnostic({"error": "fixed error " * 100, "checks": 0}, raw)
        progress = result["marker_progress"]
        self.assertEqual(progress["marker_lines"], len(one) * 128)
        self.assertEqual(progress["rejected_lines"], 0)
        self.assertEqual(len(progress["domains"]), 5)
        for domain, events in progress["domains"].items():
            self.assertEqual(events["marker"]["count"], (6 if domain.startswith("adc5") else 5) * 128)
            self.assertEqual(events["check"]["count"], 3 * 128)
            self.assertEqual(events["complete"]["count"], 128)
            self.assertEqual(events["FAIL"]["count"], 128)
            self.assertEqual(events["unclassified_payload_count"], 128)
            self.assertLessEqual(len(events), 6)
        self.assertEqual(len(result["adc5_errors"]), 8)
        self.assertEqual(len(result["last_checks"]), 5)
        self.assertFalse(result["summary_omitted"])
        self.assertLessEqual(len(json.dumps(result, sort_keys=True).encode("ascii")),
                             CI.DIAGNOSTIC_SUMMARY_BYTES)
        self.assertNotIn("PRIVATE", json.dumps(result))
        self.assertFalse(result["qualified"])

    def test_budget_fallback_is_explicit_bounded_and_keeps_omission_on_a_second_pass(self):
        raw = b"".join(prefix + b" step=complete actual=0 expected=0\n" for prefix in (
            b"TB371FC_MM8013_KTZ_V1", b"TB371FC_PDC_LEGACY_V1",
            b"TB371FC_LLCC_REFERENCE_V1", b"TB371FC_ADC5_EVENTS_V1",
            b"TB371FC_ADC5_MULTI_EVENTS_V1"))
        complete = CI.consumer_diagnostic({}, raw)
        expected = copy.deepcopy(complete)
        expected["summary_limit_bytes"] = 1024
        encoded = json.dumps(expected, sort_keys=True).encode("ascii")
        self.assertGreater(len(encoded), 1024)
        with mock.patch.object(CI, "DIAGNOSTIC_SUMMARY_BYTES", 1024):
            limited = CI.bounded_consumer_diagnostic(copy.deepcopy(complete))
            self.assertTrue(limited["summary_omitted"])
            self.assertFalse(limited["qualified"])
            self.assertFalse(limited["raw_text_published"])
            self.assertEqual(limited["unabridged_summary"],
                             {"bytes": len(encoded), "sha256": hashlib.sha256(encoded).hexdigest()})
            self.assertLessEqual(len(json.dumps(limited, sort_keys=True).encode("ascii")), 1024)
            self.assertEqual(CI.bounded_consumer_diagnostic(copy.deepcopy(limited)), limited)


if __name__ == "__main__":
    unittest.main(verbosity=2)
