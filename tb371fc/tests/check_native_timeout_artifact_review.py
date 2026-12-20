#!/usr/bin/env python3
"""Ordinary owned-file timeout-reader fixtures; no original artifact or guest.

The two public source inputs are exact pinned files. Positive cases use the
actual #193 library and its real consumer text/AST binding. Only original ZIP,
prepare and manifest pins are replaced by identities of authored miniature
files. No runtime validator, L3 analyzer or source executable is mocked to pass.
"""
import argparse
import contextlib
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch
import zipfile

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/native_timeout_artifact_review.py"
SPEC = importlib.util.spec_from_file_location("native_timeout_artifact_review", SCRIPT)
READER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(READER)
PARSER_RAW = CONSUMER_RAW = LIBRARY = None


def encoded(value):
    return (json.dumps(value, sort_keys=True, indent=2) + "\n").encode("ascii")


def serial_fixture(rows=None, suffix=b""):
    rows = LIBRARY.expected_steps() if rows is None else rows
    lines = [LIBRARY.BOOT_BANNER]
    lines += [LIBRARY.MARKER + "step=" + name + " actual=" + str(value) + " expected=" + str(value)
              for name, value in rows]
    return ("\n".join(lines) + "\n").encode("ascii") + suffix


def mmio(operation="read", *, value=0, cpu=7, address=0x18590320, region="qcom-devfreq-fw-performance"):
    return ("memory_region_ops_" + operation + " cpu " + str(cpu)
            + " mr 0xabcdef addr " + hex(address) + " value " + hex(value)
            + " size 4 name '" + region + "'\n").encode("ascii")


def diagnostic(call, phase, **changes):
    if phase == "before":
        fields = {
            "phase": "before", "units": "kBps", "call": call, "src": 10000, "dst": 10001,
            "request_dev": "cpu0", "request_tag": 0, "request_enabled": 1,
            "request_peak": 19660800, "raw_peak": 19660800, "maximum_dev": "cpu7",
            "maximum_tag": 0, "scanned": 3, "enabled": 3, "scan_complete": 1,
            "init_peak": 2147483647, "synced": 0, "aggregate_peak": 2147483647,
        }
    else:
        fields = {"phase": "after", "call": call, "src": 10000, "dst": 10001,
                  "set_rc": 0, "aggregate_peak": 2147483647}
    fields.update(changes)
    return READER.DIAGNOSTIC_MARKER + " ".join(
        str(key) + "=" + str(value) for key, value in fields.items()).encode("ascii") + b"\n"


def declaration():
    result = {
        "schema": "tb371fc-l3-icc-diagnostic-inputs-v1",
        "diagnostic_profile": READER.DIAGNOSTIC_PROFILE, "module_profile": READER.MODULE_PROFILE,
        "producer_contract_base_operations": 43, "producer_contract_total_operations": 44,
        "producer_contract_appended_sequence": 44,
    }
    for key in ("consumer_producer_source_bytes_read", "consumer_preflight_receipt_read",
                "consumer_operation_receipts_reverified", "consumer_kernel_source_reverified",
                "native_l3_diagnostic_observed", "physical_or_guest_qualification"):
        result[key] = False
    return result


def records(serial, trace):
    """Authored required declarations, not a real producer-qualified bundle."""
    manifest = {
        "schema": "tb371fc-icc-kernel-bundle-v1", "module_profile": READER.MODULE_PROFILE,
        "diagnostic_profile": READER.DIAGNOSTIC_PROFILE, "qualified_bundle": True,
        "physical_or_guest_qualification": False,
        "source_commit": READER.SOURCE_PINS["bundle_kernel_source_commit"],
        "kernel_release": "6.12.114-tb371fc-icc1",
        "producer": {"commit": READER.SOURCE_PINS["bundle_actual_producer_commit"],
                     "tree": READER.SOURCE_PINS["bundle_actual_producer_tree"]},
    }
    manifest_raw = encoded(manifest)
    manifest_id = READER.identity(manifest_raw)
    bundle = {"manifest": manifest_id, "module_profile": READER.MODULE_PROFILE,
              "new_signed_module_count": 28, "producer_commit": manifest["producer"]["commit"],
              "producer_tree": manifest["producer"]["tree"], "l3_icc_diagnostic_inputs": declaration()}
    native = {"schema": "tb371fc-native-qce-bwmon-v1", "module_profile": READER.MODULE_PROFILE,
              "module_count": 28, "outer_qemu_timeout_seconds": 600}
    mdss = {**native, "schema": "tb371fc-native-mdss-v1"}
    prepare = {
        "schema": "tb371fc-cpufreq-artifact-runtime-ci-v1", "workflow_commit": READER.SOURCE_HEAD,
        "workflow_run_id": str(READER.SOURCE_RUN), "workflow_run_attempt": "1",
        "workflow_event": "push", "workflow_ref": "refs/heads/" + READER.SOURCE_BRANCH,
        "workflow_repository": READER.REPOSITORY, "phase": "prepare", "passed": True,
        **READER.SOURCE_PINS, "orchestrator": copy.deepcopy(READER.ORCHESTRATOR_PIN),
        "sources": {
            "linux": {"commit": READER.LINUX_COMMIT, "tree": READER.LINUX_TREE,
                      "files": {READER.CONSUMER_PATH: dict(READER.CONSUMER_PIN)}},
            "qemu": {"commit": READER.SOURCE_PINS["qemu_source_commit"],
                     "tree": READER.SOURCE_PINS["qemu_source_tree"], "files": {}},
        },
        "contract": dict(READER.CONTRACT_PIN),
        "icc_kernel_bundle": copy.deepcopy(bundle), "bundle_leaves": {"bundle.json": manifest_id},
        "native_qce_bwmon_configuration": copy.deepcopy(native),
        "native_mdss_configuration": copy.deepcopy(mdss),
    }
    guarded = [
        "/authored/executable/qemu", "-no-user-config", "-nodefaults", "-machine",
        "tb371fc,qce-native-hash-reference=on,qce-sha256-reference-sid=1472,"
        "bwmon-control-plane=on,qfprom-gpu-enabled=on,qfprom-gpu-speed-bin-word=0x40000000",
        "-accel", "tcg,thread=single",
        "-kernel", "/authored/launch-artifacts/Image", "-dtb", "/authored/launch-artifacts/consumer.dtb",
        "-initrd", "/authored/launch-artifacts/initramfs.cpio.gz",
        "-monitor", "none", "-serial", "stdio",
        "-d", "unimp,guest_errors,trace:memory_region_ops_read,trace:memory_region_ops_write,"
        "trace:qemu_system_shutdown_request", "-D", "/authored/guest/pdc-mmio.log",
        "-blockdev", json.dumps({"driver": "file", "node-name": "ufs-reference-file",
                                "filename": "/authored/ufs.raw"}),
        "-blockdev", "driver=raw,node-name=ufs-reference-disk,file=ufs-reference-file",
        "-global", "ps5169-reference.handoff-file=/authored/ps5169.bin",
    ]
    bound = list(guarded)
    bound[0] = "/proc/self/fd/3"
    for flag, fd in (("-kernel", 4), ("-dtb", 6), ("-initrd", 5)):
        bound[bound.index(flag) + 1] = "/proc/self/fd/" + str(fd)
    bound[bound.index("-blockdev") + 1] = json.dumps(
        {"driver": "file", "node-name": "ufs-reference-file", "filename": "/proc/self/fd/8"})
    bound[-1] = "ps5169-reference.handoff-file=/proc/self/fd/9"
    launch = {
        "profile": READER.PROFILE, "guest_checks_completed": False,
        "guest_kernel_boot_observed": False, "guest_pid1_observed": False,
        "host_hardware_forwarding": False,
        "qemu_source_commit": READER.SOURCE_PINS["qemu_source_commit"],
        "qemu_source_tree": READER.SOURCE_PINS["qemu_source_tree"],
        "qemu": dict(READER.QEMU_PIN), "pdc_trace_file_limit_bytes": READER.TRACE_LIMIT,
        "icc_kernel_bundle": copy.deepcopy(bundle),
        "native_qce_bwmon_configuration": copy.deepcopy(native),
        "native_mdss_configuration": copy.deepcopy(mdss),
        "qemu_fd": 3, "launch_fds": {"Image": 4, "initramfs.cpio.gz": 5,
                                   "consumer.dtb": 6, "round17-baseline.dtb": 7},
        "ufs_fixture_fd": 8, "usb_model_input_fd": 9,
        "guard_validated_argv": guarded, "argv": bound,
    }
    expected_contract = {
        "schema": "tb371fc-qemu-artifact-contract-v1", "repository": READER.REPOSITORY,
        "source_commit": READER.SOURCE_PINS["qemu_source_commit"],
        "source_tree": READER.SOURCE_PINS["qemu_source_tree"],
        "qemu_bytes": READER.QEMU_PIN["bytes"], "qemu_sha256": READER.QEMU_PIN["sha256"],
        "board_sha256": READER.CONTRACT_SOURCE_PINS["qemu_board_source"][1]["sha256"],
        "model_only_sha256": READER.CONTRACT_SOURCE_PINS["model_only_guard"][1]["sha256"],
    }
    launch["qemu_artifact_contract"] = {**READER.CONTRACT_PIN, "contract": expected_contract}
    for field, (path, pin) in READER.CONTRACT_SOURCE_PINS.items():
        launch[field] = dict(pin)
        prepare["sources"]["qemu"]["files"][path] = dict(pin)
    run = copy.deepcopy(launch)
    run.update(error=READER.TIMEOUT_ERROR, qemu_launch_attempted=True,
               observation_snapshot_identities={},
               guest_kernel_boot_observed=LIBRARY.BOOT_BANNER.encode("ascii") in serial,
               guest_pid1_observed=(LIBRARY.MARKER + "step=pid1 actual=1 expected=1").encode("ascii") in serial)
    run["failure_observation_artifacts"] = {
        "serial": {**READER.observation_identity(serial), "qualified": False},
        "trace": {**READER.observation_identity(trace), "qualified": False}}
    run["serial"] = copy.deepcopy(run["failure_observation_artifacts"]["serial"])
    run["pdc_trace_artifact"] = copy.deepcopy(run["failure_observation_artifacts"]["trace"])
    for name in ("ufs_reference", "usb_reference", "qce_native_hash", "bwmon_native", "mdss_native"):
        run[name] = {"passed": False, "guest_checks_completed": False,
                     "error": "authored shared-input qualification unavailable"}
    return prepare, launch, run, manifest, manifest_raw


def metadata(zip_id):
    run = {
        "id": READER.SOURCE_RUN, "head_sha": READER.SOURCE_HEAD,
        "head_branch": READER.SOURCE_BRANCH, "run_attempt": 1, "event": "push",
        "status": "completed", "conclusion": "failure",
        "path": ".github/workflows/cpufreq-artifact-runtime.yml",
        "repository": {"full_name": READER.REPOSITORY, "id": READER.REPOSITORY_ID},
        "head_commit": {"id": READER.SOURCE_HEAD, "tree_id": READER.SOURCE_TREE},
    }
    artifact = {
        "id": READER.ARTIFACT_ID, "name": READER.ARTIFACT_NAME, "expired": False,
        "size_in_bytes": zip_id["bytes"], "digest": "sha256:" + zip_id["sha256"],
        "workflow_run": {"id": READER.SOURCE_RUN, "head_sha": READER.SOURCE_HEAD,
                         "head_branch": READER.SOURCE_BRANCH, "repository_id": READER.REPOSITORY_ID,
                         "head_repository_id": READER.REPOSITORY_ID},
    }
    job = {"id": READER.SOURCE_JOB, "run_id": READER.SOURCE_RUN, "head_sha": READER.SOURCE_HEAD,
           "status": "completed", "name": "pinned-cpufreq-runtime", "conclusion": "failure"}
    return run, job, artifact


def zip_bytes(members):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, raw in members.items():
            archive.writestr(name, raw)
    return buffer.getvalue()


class TimeoutTriageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.sequence = 0

    def owned(self, *, serial=None, trace=None, change=None):
        self.sequence += 1
        base = self.root / str(self.sequence)
        base.mkdir()
        serial = serial_fixture() if serial is None else serial
        trace = mmio() if trace is None else trace
        prepare, launch, run, manifest, manifest_raw = records(serial, trace)
        if change is not None:
            change(prepare, launch, run, manifest)
            manifest_raw = encoded(manifest)
        members = {
            READER.PREFIX + "prepare.json": encoded(prepare),
            READER.PREFIX + "guest/launch.json": encoded(launch),
            READER.PREFIX + "guest/run.json": encoded(run),
            READER.PREFIX + "guest/serial.log": serial,
            READER.PREFIX + "guest/pdc-mmio.log": trace,
            READER.PREFIX + "inputs/icc-bundle/bundle.json": manifest_raw,
            READER.PREFIX + "inputs/unopened-payload.py": b"raise RuntimeError('must-not-execute')\n",
        }
        archive = zip_bytes(members)
        zip_id = READER.identity(archive)
        source_run, source_job, artifact = metadata(zip_id)
        paths = {key: base / filename for key, filename in (
            ("archive", "original.zip"), ("run-metadata", "run-api.json"),
            ("job-metadata", "job-api.json"), ("artifact-metadata", "artifact-api.json"),
            ("parser-source", "serial-library.py"), ("consumer-source", "consumer-text.py"))}
        raws = {"archive": archive, "run-metadata": encoded(source_run),
                "job-metadata": encoded(source_job), "artifact-metadata": encoded(artifact),
                "parser-source": PARSER_RAW, "consumer-source": CONSUMER_RAW}
        for key, path in paths.items():
            path.write_bytes(raws[key])
        args = [item for key, path in paths.items() for item in ("--" + key, str(path))]
        output = base / "output"
        args += ["--output", str(output)]
        return {"paths": paths, "raws": raws, "members": members, "args": args, "output": output,
                "pins": {"ZIP_PIN": zip_id,
                         "PREPARE_SHA256": READER.identity(members[READER.PREFIX + "prepare.json"])["sha256"],
                         "MANIFEST_PIN": READER.identity(manifest_raw)}}

    def run_owned(self, data):
        environment = {
            "GITHUB_REPOSITORY": READER.REPOSITORY, "GITHUB_EVENT_NAME": "push",
            "GITHUB_RUN_ATTEMPT": "1", "GITHUB_REF": READER.READER_BRANCH,
            "GITHUB_SHA": "a" * 40, "GITHUB_RUN_ID": "12345",
        }
        with patch.multiple(READER, **data["pins"]), patch.dict(os.environ, environment), \
                contextlib.redirect_stdout(io.StringIO()) as captured:
            status = READER.main(data["args"])
        raw = (data["output"] / "review.json").read_bytes()
        self.assertEqual(captured.getvalue().encode("ascii"), raw)
        self.assertLessEqual(len(raw), READER.REPORT_LIMIT)
        report = json.loads(raw)
        self.assertTrue(all(report[name] is False for name in READER.FALSE_SCOPE))
        return status, report, raw

    def test_verified_source_library_and_consumer_text_binding(self):
        library, binding = READER.load_serial_library(PARSER_RAW, CONSUMER_RAW, Path("fixed-parser.py"))
        self.assertEqual(len(library.expected_steps()), 184)
        self.assertTrue(binding["consumer_text"]["expected_function_exact_copy"])
        self.assertFalse(binding["consumer_text"]["consumer_imported_or_executed"])
        for parser_raw, consumer_raw, label in (
                (PARSER_RAW + b"# changed\n", CONSUMER_RAW, "serial-library-source-identity"),
                (PARSER_RAW, CONSUMER_RAW + b"# changed\n", "consumer-text-source-identity")):
            with self.subTest(label=label), patch.object(READER, "ModuleType") as construction:
                with self.assertRaisesRegex(ValueError, label):
                    READER.load_serial_library(parser_raw, consumer_raw, Path("unused"))
                construction.assert_not_called()

    def test_real_owned_main_reads_six_members_and_preserves_timeout(self):
        data = self.owned(serial=serial_fixture(suffix=diagnostic(1, "before") + diagnostic(1, "after")),
                          trace=mmio() + mmio("write", value=3))
        opened = []
        real_open = zipfile.ZipFile.open

        def audited_open(archive, name, *args, **kwargs):
            opened.append(name.filename if isinstance(name, zipfile.ZipInfo) else name)
            return real_open(archive, name, *args, **kwargs)

        with patch.object(zipfile.ZipFile, "open", new=audited_open):
            status, report, _ = self.run_owned(data)
        self.assertEqual(status, 0)
        self.assertTrue(report["diagnostic_completed"])
        self.assertEqual(opened, [READER.PREFIX + name for name in READER.MEMBER_CAPS])
        self.assertEqual(report["selected_member_count"], 6)
        self.assertEqual(report["original_error"]["message"], READER.TIMEOUT_ERROR)
        self.assertEqual(report["legacy184"]["comparison_by_record_index"], ["equal"] * 184)
        self.assertEqual(report["legacy184"]["observed_sample_count"], 16)
        self.assertEqual(report["legacy184"]["omitted_observed_records"], 168)
        self.assertFalse(report["legacy184"]["all_selected_records_reported"])
        self.assertFalse(report["legacy184"]["original_validator_progress_proven"])
        for field in ("qemu_exit_code", "qemu_binary_unchanged"):
            self.assertEqual(report["original_flags"]["run"][field], {"present": False})
        self.assertEqual(report["original_flags"]["launch"]["qemu_launch_attempted"], {"present": False})
        self.assertEqual(report["original_flags"]["run"]["qemu_launch_attempted"],
                         {"present": True, "value": True})
        self.assertEqual(report["original_limits"]["descriptors"]["argv_path_substitutions"], 6)
        self.assertTrue(report["artifact_contract_binding"]["prepare_launch_run_declarations_agree"])
        self.assertFalse(report["artifact_contract_binding"]["contract_file_or_qemu_elf_read"])
        self.assertTrue(report["retention"]["all_captured_inputs_unchanged"])
        self.assertEqual(len(report["retention"]["inputs"]), 7)
        for name in ("guest/serial.log", "guest/pdc-mmio.log", "guest/run.json", "guest/launch.json"):
            self.assertFalse(report["members_read"][READER.PREFIX + name]["individual_bytes_and_sha_preknown"])
        self.assertEqual(report["kernel_diagnostic_markers"]["paired_calls"], [1])

    def test_empty_timeout_members_and_isolated_before_are_observations(self):
        for serial, trace in ((b"", b""), (serial_fixture(suffix=diagnostic(1, "before")), b"fragment")):
            with self.subTest(empty=not serial):
                status, report, _ = self.run_owned(self.owned(serial=serial, trace=trace))
                self.assertEqual(status, 0)
                self.assertEqual(report["original_error"]["message"], READER.TIMEOUT_ERROR)
                self.assertTrue(report["retention"]["all_captured_inputs_unchanged"])
                self.assertFalse(report["kernel_diagnostic_markers"]["observed_pairs_complete"])
                if not serial:
                    self.assertEqual(report["legacy184"]["counts"]["selected"], 0)
                    self.assertEqual(report["legacy184"]["comparison_by_record_index"],
                                     ["missing-observed"] * 184)
                    self.assertIsNone(report["terminal_serial"]["last_legacy_marker_lf_line"])
                    self.assertEqual(report["terminal_serial"]["selected_line_count"], 0)
                    self.assertEqual(report["observations"]["failure_time_observations"]["trace"]["identity"]["bytes"], 0)
                else:
                    self.assertEqual(report["kernel_diagnostic_markers"]["before_without_after_calls"], [1])
                    self.assertEqual(report["trace_tail"]["counts"]["unterminated_fragment"], 1)
                    self.assertEqual(report["trace_tail"]["mmio_samples"], [])

    def test_middle_difference_survives_legacy_projection(self):
        rows = list(LIBRARY.expected_steps())
        name, value = rows[80]
        rows[80] = (name, value + 1)
        raw = serial_fixture(rows)
        full = LIBRARY.analyze_serial(raw)
        terminal = LIBRARY.terminal_serial_tail(raw, full)
        LIBRARY.exception_serial_tail(raw, terminal)
        before = copy.deepcopy(full)
        result = READER.legacy_projection(full)
        self.assertEqual(full, before)
        self.assertEqual(result["first_positional_difference"], 80)
        self.assertEqual(result["comparison_by_record_index"][80], "value")
        self.assertEqual(result["comparison_by_record_index"][:8], ["equal"] * 8)
        self.assertEqual(result["comparison_by_record_index"][-8:], ["equal"] * 8)
        self.assertNotIn(80, [row["record_index"] for row in result["observed_samples"]])
        self.assertEqual(result["offline_source_first_rejection"]["kind"], "sequence-mismatch")
        self.assertFalse(result["all_selected_records_reported"])
        self.assertIn("offline", result["path_scope"])
        self.assertFalse(result["original_validator_progress_proven"])

    def test_real_terminal_exception_use_full_legacy_anchor(self):
        suffix = (b"[ 1.000] Internal error: Oops - synchronous external abort: 0000000096000010 [#1] PREEMPT SMP\n"
                  b"[ 1.001] pc : qfprom_reg_read+0x40/0x7c\n"
                  b"[ 1.002] lr : nvmem_reg_read+0x24/0x4c\n"
                  b"[ 1.003] Call trace:\n"
                  b"[ 1.004]  qfprom_reg_read+0x40/0x7c\n"
                  b"[ 1.005] Kernel panic - not syncing: Fatal exception\n")
        raw = serial_fixture(LIBRARY.expected_steps()[:37], suffix=suffix)
        legacy = LIBRARY.analyze_serial(raw)
        terminal = LIBRARY.terminal_serial_tail(raw, legacy)
        snapshot = copy.deepcopy(terminal)
        exception = LIBRARY.exception_serial_tail(raw, terminal)
        self.assertEqual(terminal, snapshot)
        self.assertEqual(terminal["last_legacy_marker_lf_line"], 38)
        self.assertEqual(terminal["selected_line_count"], 6)
        self.assertEqual(terminal["counts"]["internal_error_message"], 1)
        self.assertEqual(terminal["counts"]["kernel_panic_message"], 1)
        self.assertFalse(exception["internal_error_code_is_esr"])
        locations = [item for item in exception["details"] if item["kind"] == "symbolic-location"]
        self.assertEqual(len(locations), 2)
        self.assertTrue(all(item["fields"]["source_unverified"] for item in locations))
        self.assertEqual(READER.legacy_projection(legacy)["last_observed_record"]["lf_line"], 38)

    def test_mixed_mem_abort_and_call_trace_alternation_keeps_two_groups_each(self):
        def mem_abort_section():
            return [
                b"Mem abort info:",
                b"  ESR = 0x0000000096000404",
                b"  EC = 0x25: DABT (current EL), IL = 32 bits",
                b"  SET = 0, FnV = 1",
                b"  EA = 0, S1PTW = 0",
                b"  FSC = 0x04: Translation fault, level 0",
                b"Data abort info:",
                b"  CM = 0, WnR = 0, TnD = 0, TagAccess = 0",
            ]

        def call_trace_section():
            return [
                b"Call trace:",
                b" qfprom_reg_read+0x40/0x7c",
                b" nvmem_reg_read+0x24/0x4c",
            ]

        bodies = []
        for _ in range(3):
            bodies += mem_abort_section() + call_trace_section()
        suffix = b"".join(("[ %d.%03d] " % (number // 1000, number % 1000)).encode("ascii")
                          + body + b"\n"
                          for number, body in enumerate(bodies, start=1))
        raw = serial_fixture(LIBRARY.expected_steps()[:37], suffix=suffix)
        legacy = LIBRARY.analyze_serial(raw)
        terminal = LIBRARY.terminal_serial_tail(raw, legacy)
        exception = LIBRARY.exception_serial_tail(raw, terminal)
        self.assertEqual(exception["section_group_limit"], 2)
        self.assertEqual(exception["counts"]["mem_abort_headers"], 3)
        self.assertEqual(exception["counts"]["call_trace_headers"], 3)
        self.assertEqual(exception["counts"]["omitted_mem_abort_groups"], 1)
        self.assertEqual(exception["counts"]["omitted_call_trace_groups"], 1)
        self.assertTrue(exception["limits_exceeded"])
        # Each section type owns an independent budget of two groups: the
        # alternating 2+2 serial keeps both categories' first two groups
        # complete and truncates only the third of each category, instead
        # of sharing one two-group total across both section types.
        self.assertEqual([group["group"] for group in exception["mem_abort_sections"]], [1, 2])
        self.assertEqual([group["group"] for group in exception["call_trace_groups"]], [1, 2])
        self.assertEqual([group["frames_emitted"] for group in exception["call_trace_groups"]],
                         [2, 2])
        self.assertTrue(all(group["status"] == "fixed-fields-consistent"
                            for group in exception["mem_abort_sections"]))
        self.assertEqual(exception["counts"]["omitted_details"], 0)
        headers = [(item["kind"], item["group"]) for item in exception["details"]
                   if item["kind"] in ("mem-abort-header", "call-trace-header")]
        self.assertEqual(headers, [("mem-abort-header", 1), ("call-trace-header", 1),
                                   ("mem-abort-header", 2), ("call-trace-header", 2)])
        self.assertEqual(sum(1 for item in exception["details"]
                             if item["kind"] == "call-trace-frame"), 4)
        # The third section of each type keeps its header count but emits no
        # detail; its member lines fall through to unknown_lines.
        self.assertEqual(exception["counts"]["unknown_lines"], 9)

    def test_diagnostic_exact_budget_and_phase_observations(self):
        raw = b"".join(diagnostic(call, "before") + diagnostic(call, "after") for call in range(1, 129))
        raw += READER.DIAGNOSTIC_MARKER + b"phase=budget_exhausted limit=128 complete=0\n"
        result = READER.diagnostic_markers(raw)
        self.assertEqual(result["counts"]["selected_physical_lines"], 257)
        self.assertEqual(result["paired_calls"], list(range(1, 129)))
        self.assertTrue(result["observed_pairs_complete"])
        self.assertTrue(result["budget_exhausted_observed"])
        self.assertTrue(result["observed_format_and_pairing_sufficient"])
        self.assertFalse(result["last_marker_is_execution_endpoint"])
        self.assertFalse(result["before_proves_printk_returned"])
        self.assertFalse(result["after_proves_icc_set_bw_returned_or_unlocked"])
        self.assertFalse(result["init_floor_cause_proven"])
        excessive = READER.diagnostic_markers(raw + diagnostic(128, "after"))
        self.assertEqual(excessive["counts"]["over_record_budget"], 1)
        self.assertFalse(excessive["observed_format_and_pairing_sufficient"])
        self.assertEqual(excessive["last_physical_candidate"]["status"], "over_record_budget")
        self.assertEqual(excessive["last_valid_candidate"]["phase"], "budget_exhausted")

    def test_diagnostic_malformed_duplicate_order_and_source_ranges(self):
        cases = (
            (diagnostic(1, "before") * 2 + diagnostic(1, "after"), "duplicate_before"),
            (diagnostic(1, "before") + diagnostic(1, "after") * 2, "duplicate_after"),
            (diagnostic(1, "after") + diagnostic(1, "before"), "after_before"),
            (diagnostic(1, "before") + diagnostic(2, "after"), "unexpected_order"),
            (diagnostic(129, "before"), "out_of_range"),
            (diagnostic(1, "before", scanned=65), "out_of_range"),
            (diagnostic(1, "before", enabled=4), "out_of_range"),
            (diagnostic(1, "before", request_tag=2**32), "out_of_range"),
            (diagnostic(1, "after", set_rc=2**31), "out_of_range"),
            (diagnostic(1, "before")[:-1] + b"\r\r\n", "non_ascii_or_control"),
            (diagnostic(1, "before")[:-1], "unterminated_fragment"),
            (READER.DIAGNOSTIC_MARKER + b"x" * 1024 + b"\n", "oversized"),
            (READER.DIAGNOSTIC_MARKER + b"phase=before broken\n", "malformed"),
        )
        for raw, key in cases:
            with self.subTest(key=key):
                result = READER.diagnostic_markers(raw)
                self.assertGreater(result["counts"][key], 0)
                self.assertFalse(result["observed_format_and_pairing_sufficient"])
                self.assertEqual(result["paired_calls"], [])
        raw = diagnostic(1, "before") + b"prefix" + READER.DIAGNOSTIC_MARKER + b"bad\n" + diagnostic(1, "after")
        result = READER.diagnostic_markers(raw)
        self.assertEqual(result["counts"]["malformed"], 1)
        self.assertEqual(result["paired_calls"], [])
        self.assertIn(1, result["ambiguous_or_out_of_order_calls"])
        incomplete_scan = READER.diagnostic_markers(diagnostic(1, "before", scan_complete=0))
        self.assertEqual(incomplete_scan["counts"]["scan_incomplete"], 1)
        self.assertFalse(incomplete_scan["observed_pairs_complete"])

    def test_trace_suffix_physical_lf_sample_counts_and_no_pointer(self):
        raw = b"excluded-first-line\n" + b"".join(mmio("read", value=i) for i in range(128))
        result = READER.trace_tail(raw)
        self.assertEqual(result["retained_physical_line_count"], 129)
        self.assertEqual(result["selected_line_count"], 128)
        self.assertEqual(result["tail_first_lf_line"], 2)
        self.assertEqual(result["omitted_earlier_physical_lines"], 1)
        self.assertEqual(result["counts"]["mmio_read"], 128)
        self.assertEqual(len(result["mmio_samples"]), 16)
        self.assertEqual(result["mmio_samples_omitted"], 112)
        self.assertEqual([row["lf_line"] for row in result["mmio_samples"]],
                         list(range(2, 10)) + list(range(122, 130)))
        self.assertEqual(result["mmio_samples"][0]["value_hex"], "0x0")
        self.assertNotIn("0xabcdef", json.dumps(result))
        self.assertFalse(result["full_trace_semantically_scanned"])
        self.assertFalse(result["memtx_result_observed"])
        duplicate = READER.trace_tail(mmio() + mmio())
        self.assertEqual(len(duplicate["mmio_samples"]), 2)
        self.assertEqual([row["lf_line"] for row in duplicate["mmio_samples"]], [1, 2])
        self.assertEqual(duplicate["mmio_samples"][0]["sha256"], duplicate["mmio_samples"][1]["sha256"])

    def test_trace_control_fragment_long_line_and_size_cap_are_explicit(self):
        good = mmio("write", value=3)
        raw = (good.replace(b"\n", b"\r\n") + b"x" * 513 + b"\n"
               + b"unicode\xe2\x80\xa8separator\n" + good[:-1] + b"\r\r\n"
               + b"memory_region_ops_read malformed\n" + good[:-1])
        result = READER.trace_tail(raw)
        self.assertEqual(result["retained_physical_line_count"], 6)
        self.assertEqual(result["counts"]["mmio_write"], 1)
        self.assertEqual(result["counts"]["oversized"], 1)
        self.assertEqual(result["counts"]["non_ascii_or_control"], 2)
        self.assertEqual(result["counts"]["malformed_mmio"], 1)
        self.assertEqual(result["counts"]["unterminated_fragment"], 1)
        self.assertFalse(result["trace_has_final_lf"])
        self.assertEqual(result["mmio_samples"][0]["sha256"],
                         READER.identity(good.replace(b"\n", b"\r\n"))["sha256"])
        cap = b"\n" * READER.TRACE_LIMIT
        limited = READER.trace_tail(cap)
        self.assertTrue(limited["trace_at_original_size_cap"])
        self.assertEqual(limited["selected_line_count"], 128)
        self.assertFalse(limited["transaction_completeness_proven"])
        with self.assertRaisesRegex(ValueError, "trace-observation-budget"):
            READER.trace_tail(cap + b"\n")

    def test_exact_timeout_and_failure_alias_bindings(self):
        changes = (
            lambda p, l, r, m: r.update(error="QEMU deadline exceeded after 60 seconds; no completion accepted"),
            lambda p, l, r, m: r.update(qemu_launch_attempted=False),
            lambda p, l, r, m: l.update(qemu_launch_attempted=True),
            lambda p, l, r, m: r.update(qemu_exit_code=0),
            lambda p, l, r, m: r.update(qemu_binary_unchanged=False),
            lambda p, l, r, m: r.update(observation_snapshot_identities={"serial": r["serial"]}),
            lambda p, l, r, m: r["failure_observation_artifacts"]["trace"].update(sha256="0" * 64),
            lambda p, l, r, m: r["serial"].update(qualified=True),
        )
        for index, change in enumerate(changes):
            with self.subTest(index=index):
                status, report, _ = self.run_owned(self.owned(change=change))
                self.assertEqual(status, 1)
                self.assertFalse(report["diagnostic_completed"])
                self.assertTrue(report["retention"]["all_captured_inputs_unchanged"])

    def test_seven_fds_and_six_complete_argv_substitutions(self):
        _, launch, run, _, _ = records(serial_fixture(), mmio())
        good = READER.original_timeout_argv(launch, run)
        self.assertEqual(good["declared_count"], 7)
        self.assertEqual(good["argv_path_substitutions"], 6)
        self.assertTrue(good["baseline_fd_declared_but_not_an_argv_payload"])
        for field, value in (("qemu_fd", 0), ("qemu_fd", True), ("ufs_fixture_fd", 9)):
            broken_launch, broken_run = copy.deepcopy(launch), copy.deepcopy(run)
            broken_launch[field] = broken_run[field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                READER.original_timeout_argv(broken_launch, broken_run)
        for kind, label in (("bound-path", "original-complete-bound-argv"),
                            ("duplicate-kernel", "original-argv-unique-option"),
                            ("duplicate-handoff", "original-file-backend-count"),
                            ("duplicate-json", "duplicate-json-key")):
            broken_launch, broken_run = copy.deepcopy(launch), copy.deepcopy(run)
            for record in (broken_launch, broken_run):
                if kind == "bound-path":
                    record["argv"][0] = "/proc/self/fd/99"
                elif kind == "duplicate-kernel":
                    record["guard_validated_argv"] += ["-kernel", "/authored/launch-artifacts/Image"]
                    record["argv"] += ["-kernel", "/proc/self/fd/4"]
                elif kind == "duplicate-handoff":
                    record["guard_validated_argv"] += ["-global", "ps5169-reference.handoff-file=/x"]
                    record["argv"] += ["-global", "ps5169-reference.handoff-file=/proc/self/fd/9"]
                else:
                    at = record["guard_validated_argv"].index("-blockdev") + 1
                    record["guard_validated_argv"][at] = (
                        '{"driver":"file","driver":"file","node-name":"ufs-reference-file","filename":"/x"}')
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, label):
                READER.original_timeout_argv(broken_launch, broken_run)

    def test_contract_identity_selected_cohort_and_source_crosslinks(self):
        changes = (
            lambda p, l, r, m: p["contract"].update(sha256="0" * 64),
            lambda p, l, r, m: r["qemu_artifact_contract"]["contract"].update(qemu_bytes=True),
            lambda p, l, r, m: l["qemu_artifact_contract"].update(bytes=504),
            lambda p, l, r, m: r["qemu_artifact_contract"]["contract"].update(model_only_sha256="0" * 64),
            lambda p, l, r, m: r["model_only_guard"].update(sha256="0" * 64),
            lambda p, l, r, m: p["sources"]["qemu"]["files"]["hw/arm/lenovo-tb371fc.c"].update(bytes=1),
        )
        for index, change in enumerate(changes):
            with self.subTest(index=index):
                status, report, _ = self.run_owned(self.owned(change=change))
                self.assertEqual(status, 1)
                self.assertTrue(report["retention"]["all_captured_inputs_unchanged"])
                self.assertEqual(report["original_error"]["message"], READER.TIMEOUT_ERROR)

    def test_metadata_archive_inventory_duplicate_json_and_no_follow(self):
        data = self.owned()
        run, job, artifact = metadata(data["pins"]["ZIP_PIN"])
        with patch.multiple(READER, **data["pins"]):
            READER.api_binding(run, artifact, job)
            for change in (lambda value: value.update(event="workflow_dispatch"),
                           lambda value: value.update(run_attempt=True),
                           lambda value: value["head_commit"].update(tree_id="0" * 40)):
                broken = copy.deepcopy(run)
                change(broken)
                with self.assertRaises(ValueError):
                    READER.api_binding(broken, artifact, job)
        for leaf in ("../escape", "cpufreq-runtime/../escape", "elsewhere/file"):
            members = dict(data["members"])
            members[leaf] = b"x"
            raw = zip_bytes(members)
            with patch.object(READER, "ZIP_PIN", READER.identity(raw)), self.assertRaises(ValueError):
                READER.open_archive(raw)
        for rename in (None, READER.PREFIX + READER.PREFIX + READER.TRACE_NAME):
            members = dict(data["members"])
            raw = members.pop(READER.PREFIX + READER.TRACE_NAME)
            if rename is not None:
                members[rename] = raw
            archive_raw = zip_bytes(members)
            with patch.object(READER, "ZIP_PIN", READER.identity(archive_raw)), \
                    self.assertRaisesRegex(ValueError, "selected-members-missing"):
                READER.open_archive(archive_raw)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for name, raw in data["members"].items():
                archive.writestr(name, raw)
            link = zipfile.ZipInfo(READER.PREFIX + "not-a-regular-leaf")
            link.create_system = 3
            link.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(link, b"elsewhere")
        bad = buffer.getvalue()
        with patch.object(READER, "ZIP_PIN", READER.identity(bad)), self.assertRaises(ValueError):
            READER.open_archive(bad)
        with self.assertRaisesRegex(ValueError, "duplicate-json-key"):
            READER.object_json(b'{"a":1,"a":2}')
        target = self.root / "regular"
        target.write_bytes(b"fixed")
        link = self.root / "link"
        link.symlink_to(target)
        with self.assertRaises(OSError):
            READER.snapshot(link, 32)

    def test_zip_identity_pin_rejects_mutation_and_truncation_before_construction(self):
        data = self.owned()
        archive = data["raws"]["archive"]
        self.assertEqual(READER.identity(archive), data["pins"]["ZIP_PIN"])
        mutated = bytearray(archive)
        mutated[len(archive) // 2] ^= 0x01
        mutated = bytes(mutated)
        self.assertEqual(len(mutated), len(archive))
        self.assertNotEqual(READER.identity(mutated), data["pins"]["ZIP_PIN"])
        truncated = archive[:-64]
        self.assertNotEqual(READER.identity(truncated), data["pins"]["ZIP_PIN"])
        # Both negatives keep the fixture's true ZIP_PIN and never re-pin it to
        # the broken bytes: the identity require must raise before any ZipFile
        # constructor call.
        for label, raw in (("single-byte-mutation", mutated), ("truncated-archive", truncated)):
            with self.subTest(label=label), \
                    patch.multiple(READER, **data["pins"]), \
                    patch.object(READER.zipfile, "ZipFile") as construction:
                with self.assertRaisesRegex(ValueError, "zip-identity"):
                    READER.open_archive(raw)
                construction.assert_not_called()

    def test_real_main_parser_failures_keep_original_error_and_final_retention(self):
        cases = (b"\xffPRIVATE-RAW-MUST-NOT-APPEAR\n",
                 serial_fixture(suffix=READER.DIAGNOSTIC_MARKER + b"phase=before malformed\n"))
        for index, serial in enumerate(cases):
            with self.subTest(index=index):
                status, report, raw = self.run_owned(self.owned(serial=serial))
                self.assertEqual(status, 1)
                self.assertFalse(report["diagnostic_completed"])
                self.assertEqual(report["original_error"]["message"], READER.TIMEOUT_ERROR)
                self.assertTrue(report["retention"]["all_captured_inputs_unchanged"])
                self.assertNotIn(b"PRIVATE-RAW-MUST-NOT-APPEAR", raw)
                if index:
                    self.assertEqual(report["kernel_diagnostic_markers"]["counts"]["malformed"], 1)
                    self.assertIn("trace_tail", report)

    def test_final_retention_runs_after_analysis_success_and_failure(self):
        real_review = READER.review_members
        for key, reject in (("parser-source", False), ("consumer-source", True),
                            ("run-metadata", False), ("archive", False)):
            with self.subTest(key=key, reject=reject):
                data = self.owned()

                def mutate(archive, report, library):
                    real_review(archive, report, library)
                    with data["paths"][key].open("ab") as stream:
                        stream.write(b"\n")
                    if reject:
                        raise ValueError("authored-analysis-rejection")

                with patch.object(READER, "review_members", new=mutate):
                    status, report, _ = self.run_owned(data)
                self.assertEqual(status, 1)
                self.assertFalse(report["diagnostic_completed"])
                self.assertEqual(report["original_error"]["message"], READER.TIMEOUT_ERROR)
                self.assertFalse(report["retention"]["all_captured_inputs_unchanged"])
                self.assertEqual(len(report["retention"]["inputs"]), 7)
                self.assertEqual(len(report["retention"]["failures"]), 1)
                if reject:
                    self.assertEqual(report["error"]["label"], "authored-analysis-rejection")

    def test_finite_report_fallback_keeps_timeout_and_never_completion(self):
        output = self.root / "limited"
        report = {"schema": READER.SCHEMA, "diagnostic_completed": True,
                  **{name: False for name in READER.FALSE_SCOPE},
                  "original_error": {"message": READER.TIMEOUT_ERROR},
                  "retention": {"all_captured_inputs_unchanged": True},
                  "oversized_authored_detail": "never-export-me" * (READER.REPORT_LIMIT // 4)}
        with contextlib.redirect_stdout(io.StringIO()) as captured:
            status = READER.write_report(output, report, 0)
        raw = (output / "review.json").read_bytes()
        self.assertEqual(captured.getvalue().encode("ascii"), raw)
        self.assertLessEqual(len(raw), READER.REPORT_LIMIT)
        value = json.loads(raw)
        self.assertEqual(status, 1)
        self.assertFalse(value["diagnostic_completed"])
        self.assertEqual(value["error"]["label"], "finite-report-budget")
        self.assertEqual(value["original_error"]["message"], READER.TIMEOUT_ERROR)
        self.assertTrue(value["retention"]["all_captured_inputs_unchanged"])
        self.assertNotIn(b"never-export-me", raw)


    def test_gic_four_fixed_event_formats_and_value_semantics(self):
        raw = (
            b"gicv3_icc_ctlr_write GICv3 ICC_CTLR write cpu 0x500 value 0x1\n"
            b"gicv3_icc_iar1_read GICv3 ICC_IAR1 read cpu 0x500 value 0x3ff\r\n"
            b"gicv3_icc_eoir_write GICv3 ICC_EOIR0 write cpu 0xffffffff value 0xffffffffffffffff\n"
            b"gicv3_icc_eoir_write GICv3 ICC_EOIR1 write cpu 0x0 value 0x0\n"
            b"gicv3_icc_dir_write GICv3 ICC_DIR write cpu 0x500 value 0x80\n"
        )
        result = READER.trace_tail(raw)
        self.assertEqual(result["counts"]["gicv3_icc_ctlr_write"], 1)
        self.assertEqual(result["counts"]["gicv3_icc_iar1_read"], 1)
        self.assertEqual(result["counts"]["gicv3_icc_eoir_write"], 2)
        self.assertEqual(result["counts"]["gicv3_icc_dir_write"], 1)
        self.assertEqual(result["counts"]["tail_cr"], 1)
        self.assertEqual(result["classified_event_samples_emitted"], 5)
        self.assertEqual(result["mmio_samples"], [])
        self.assertEqual(result["mmio_samples_omitted"], 0)
        self.assertEqual(result["gic_samples_omitted"], 0)
        rows = result["gic_samples"]
        self.assertEqual(rows[0]["redist_affinity_hex"], "0x500")
        self.assertEqual(rows[1]["value_hex"], "0x3ff")
        self.assertEqual(rows[1]["sha256"], READER.identity(raw.splitlines(keepends=True)[1])["sha256"])
        self.assertEqual(rows[2]["redist_affinity_hex"], "0xffffffff")
        self.assertEqual(rows[2]["value_hex"], "0xffffffffffffffff")
        self.assertEqual([row["eoir_register"] for row in rows if "eoir_register" in row], [0, 1])
        self.assertEqual(rows[3]["value_hex"], "0x0")
        self.assertTrue(all("cpu" not in row and "irq" not in row for row in rows))
        self.assertFalse(result["gic_affinity_is_generic_mmio_vcpu_index"])
        self.assertTrue(result["gic_write_trace_precedes_acceptance_or_commit"])
        self.assertFalse(result["gic_write_acceptance_or_completion_proven"])
        self.assertTrue(result["gic_iar1_special_or_spurious_value_possible"])
        self.assertFalse(result["gic_virtualized_accesses_fully_observed"])
        self.assertFalse(result["interrupt_transaction_completion_proven"])
        self.assertFalse(result["hardware_or_hang_cause_proven"])

    def test_gic_requires_exact_selected_format_and_bounded_numeric_fields(self):
        good = b"gicv3_icc_iar1_read GICv3 ICC_IAR1 read cpu 0x500 value 0x3ff\n"
        eoir = b"gicv3_icc_eoir_write GICv3 ICC_EOIR1 write cpu 0x500 value 0x80\n"
        cases = (
            (good.replace(b"ICC_IAR1", b"ICC_DIR"), "malformed_gic"),
            (good.replace(b" read cpu ", b" write cpu "), "malformed_gic"),
            (good.replace(b"0x500", b"0x100000000"), "malformed_gic"),
            (good.replace(b"0x3ff", b"0x10000000000000000"), "malformed_gic"),
            (good.replace(b"0x500", b"0xABC"), "malformed_gic"),
            (good.replace(b"0x3ff", b"-1"), "malformed_gic"),
            (eoir.replace(b"EOIR1", b"EOIR2"), "malformed_gic"),
            (b"ordinary-prefix " + good, "malformed_gic"),
            (good[:-1] + b" trailing-text\n", "malformed_gic"),
            (good.replace(b"0x500", b"0x5\r00"), "non_ascii_or_control"),
            (good[:-1] + b"\r\r\n", "non_ascii_or_control"),
            (good[:-1], "unterminated_fragment"),
            (good[:-1] + b"x" * 512 + b"\n", "oversized"),
            (good.replace(b"gicv3_icc_iar1_read", b"gicv3_icc_iar0_read")
                 .replace(b"ICC_IAR1", b"ICC_IAR0"), "unknown"),
            (b"GICv3 ICC_IAR1 read cpu 0x500 value 0x3ff\n", "unknown"),
        )
        for raw, kind in cases:
            with self.subTest(kind=kind, line_identity=READER.identity(raw)):
                result = READER.trace_tail(raw)
                self.assertEqual(result["counts"][kind], 1)
                self.assertEqual(result["gic_samples"], [])
                self.assertEqual(result["mmio_samples"], [])
                self.assertEqual(result["classified_event_samples_emitted"], 0)
                self.assertEqual(result["non_mmio_samples"][0]["status"], kind)
                self.assertEqual(result["non_mmio_samples"][0]["sha256"], READER.identity(raw)["sha256"])
                self.assertFalse(result["absence_excludes_issue"])

    def test_trace_line_byte_boundary_fits_at_512_and_oversizes_at_513(self):
        padding = 512 - len(b"boundary-line ") - 1
        exact = b"boundary-line " + b"z" * padding + b"\n"
        over = b"boundary-line " + b"z" * (padding + 1) + b"\n"
        self.assertEqual((len(exact), len(over)), (512, 513))
        result = READER.trace_tail(exact + over)
        self.assertEqual(result["line_bytes_limit"], 512)
        self.assertEqual(result["counts"]["unknown"], 1)
        self.assertEqual(result["counts"]["oversized"], 1)
        rows = {row["bytes"]: row for row in result["non_mmio_samples"]}
        self.assertEqual(sorted(rows), [512, 513])
        # Exactly 512 bytes including the LF passes the size gate and is only
        # unclassified; 513 bytes including the LF is oversized.
        self.assertEqual(rows[512]["status"], "unknown")
        self.assertEqual(rows[513]["status"], "oversized")
        self.assertEqual(rows[512]["sha256"], READER.identity(exact)["sha256"])
        self.assertEqual(rows[513]["sha256"], READER.identity(over)["sha256"])

    def test_mmio_and_gic_share_sample_budget_without_merging_duplicate_lines(self):
        lines = [
            mmio("write", value=index, cpu=5) if index % 2 == 0 else
            ("gicv3_icc_iar1_read GICv3 ICC_IAR1 read cpu 0x500 value "
             + hex(index) + "\n").encode("ascii")
            for index in range(128)
        ]
        raw = b"excluded-earlier-line\n" + b"".join(lines)
        result = READER.trace_tail(raw)
        self.assertEqual(result["retained_physical_line_count"], 129)
        self.assertEqual(result["tail_first_lf_line"], 2)
        self.assertEqual(result["selected_line_count"], 128)
        self.assertEqual(result["counts"]["mmio_write"], 64)
        self.assertEqual(result["counts"]["gicv3_icc_iar1_read"], 64)
        self.assertEqual(result["counts"]["unknown"], 0)
        self.assertTrue(result["sample_limit_shared_by_mmio_and_gic"])
        self.assertEqual(result["classified_event_samples_emitted"], 16)
        self.assertEqual(result["classified_event_samples_omitted"], 112)
        self.assertEqual(len(result["mmio_samples"]), 8)
        self.assertEqual(len(result["gic_samples"]), 8)
        self.assertEqual(result["mmio_samples_omitted"], 56)
        self.assertEqual(result["gic_samples_omitted"], 56)
        self.assertFalse(result["all_matched_tail_mmio_emitted"])
        self.assertFalse(result["all_matched_tail_gic_emitted"])
        combined = result["mmio_samples"] + result["gic_samples"]
        self.assertEqual(sorted(row["lf_line"] for row in combined),
                         list(range(2, 10)) + list(range(122, 130)))
        self.assertEqual(result["mmio_samples"][0]["cpu"], 5)
        self.assertEqual(result["gic_samples"][0]["redist_affinity_hex"], "0x500")
        repeated = READER.trace_tail(lines[1] + lines[1])
        self.assertEqual(repeated["counts"]["gicv3_icc_iar1_read"], 2)
        self.assertEqual([row["lf_line"] for row in repeated["gic_samples"]], [1, 2])
        self.assertEqual(repeated["gic_samples"][0]["sha256"], repeated["gic_samples"][1]["sha256"])
        status, report, _ = self.run_owned(self.owned(trace=raw))
        self.assertEqual(status, 0)
        self.assertEqual(report["original_error"]["message"], READER.TIMEOUT_ERROR)
        self.assertEqual(report["legacy184"]["comparison_by_record_index"], ["equal"] * 184)
        self.assertEqual(report["trace_tail"], result)
        self.assertTrue(report["retention"]["all_captured_inputs_unchanged"])

    def test_shared_budget_non_interleaved_blocks_keep_only_global_edge_samples(self):
        lines = ([mmio("write", value=index + 0x100, cpu=5) for index in range(8)]
                 + [("gicv3_icc_iar1_read GICv3 ICC_IAR1 read cpu 0x500 value "
                     + hex(index) + "\n").encode("ascii") for index in range(16)]
                 + [mmio("write", value=index + 0x200, cpu=5) for index in range(8)])
        raw = b"".join(lines)
        result = READER.trace_tail(raw)
        self.assertEqual(result["counts"]["mmio_write"], 16)
        self.assertEqual(result["counts"]["gicv3_icc_iar1_read"], 16)
        self.assertEqual(result["counts"]["unknown"], 0)
        self.assertTrue(result["sample_limit_shared_by_mmio_and_gic"])
        self.assertEqual(result["classified_event_samples_emitted"], 16)
        self.assertEqual(result["classified_event_samples_omitted"], 16)
        # Non-interleaved blocks: the global first-eight/last-eight union keeps
        # every retained sample as MMIO (both edge blocks are MMIO) and drops
        # all GIC events. A per-category first-four/last-four split would
        # instead retain 8 MMIO plus 8 GIC samples on this fixture.
        self.assertEqual(len(result["mmio_samples"]), 16)
        self.assertEqual(result["gic_samples"], [])
        self.assertEqual(result["mmio_samples_omitted"], 0)
        self.assertEqual(result["gic_samples_omitted"], 16)
        self.assertTrue(result["all_matched_tail_mmio_emitted"])
        self.assertFalse(result["all_matched_tail_gic_emitted"])
        combined = result["mmio_samples"] + result["gic_samples"]
        self.assertEqual(sorted(row["lf_line"] for row in combined),
                         list(range(1, 9)) + list(range(25, 33)))
        status, report, _ = self.run_owned(self.owned(trace=raw))
        self.assertEqual(status, 0)
        self.assertEqual(report["trace_tail"], result)
        self.assertTrue(report["retention"]["all_captured_inputs_unchanged"])

    def test_uart_control_five_addresses_preserve_values_and_keep_last_read_write(self):
        expected = {
            0x152008: (0x00100000, 0x04300000),
            0x118000: (1, 0),
            0x118004: (0x7000, 0x80000000),
            0x118008: (0x7002, 0x80007002),
            0x1184cc: (0x7000, 0x80000000),
        }
        lines = []
        for address, (written, read) in expected.items():
            lines += [mmio("write", address=address, value=0, region=READER.UART_CONTROL_REGION),
                      mmio("read", address=address, value=0, region=READER.UART_CONTROL_REGION),
                      mmio("write", address=address, value=written, cpu=-1,
                           region=READER.UART_CONTROL_REGION),
                      mmio("read", address=address, value=read, cpu=5,
                           region=READER.UART_CONTROL_REGION)]
        lines.append(mmio("write", address=0x1184d0, value=1, region=READER.UART_CONTROL_REGION))
        result = READER.uart_clock_controls(b"".join(lines))
        self.assertTrue(result["scan_completed"])
        self.assertTrue(result["format_coverage_complete"])
        self.assertFalse(result["observation_insufficient"])
        self.assertEqual(result["counts"]["format_valid_reads"], 10)
        self.assertEqual(result["counts"]["format_valid_writes"], 10)
        self.assertEqual(result["event_samples_emitted"], 10)
        self.assertEqual(result["event_sample_limit"], 10)
        for index, row in enumerate(result["addresses"]):
            address = int(row["address_hex"], 16)
            written, read = expected[address]
            self.assertEqual(row["format_valid_read_count"], 2)
            self.assertEqual(row["format_valid_write_count"], 2)
            self.assertEqual(row["last_format_valid_write"]["value_hex"], hex(written))
            self.assertEqual(row["last_format_valid_read"]["value_hex"], hex(read))
            self.assertEqual(row["last_format_valid_write"]["cpu"], -1)
            self.assertEqual(row["last_format_valid_read"]["cpu"], 5)
            self.assertEqual(row["last_format_valid_write"]["lf_line"], 4 * index + 3)
            self.assertEqual(row["last_format_valid_read"]["lf_line"], 4 * index + 4)
            self.assertEqual(row["last_format_valid_read"]["sha256"],
                             READER.identity(lines[4 * index + 3])["sha256"])
        vote = result["addresses"][0]
        self.assertEqual(vote["last_format_valid_write"]["value_hex"], "0x100000")
        self.assertEqual(vote["last_format_valid_read"]["value_hex"], "0x4300000")
        self.assertTrue(result["raw_value_preserved_without_masking_or_gate_replay"])
        self.assertFalse(result["final_clock_or_reset_state_proven"])
        self.assertFalse(result["write_acceptance_or_completion_proven"])
        self.assertFalse(result["memtx_result_observed"])
        self.assertFalse(result["uart_refusal_or_timeout_cause_proven"])
        self.assertNotIn("0xabcdef", json.dumps(result))

    def test_uart_control_bad_events_and_physical_scan_limit_remain_insufficient(self):
        good = mmio("write", address=0x152008, value=0x4300000,
                    region=READER.UART_CONTROL_REGION)
        cases = (
            (good.replace(b"qcom-sm8250-gcc", b"another-region"), "wrong_region"),
            (good.replace(b"size 4", b"size 8"), "wrong_size"),
            (good.replace(b"value 0x4300000", b"value 0x100000000"), "value_out_of_range"),
            (good.replace(b"cpu 7", b"cpu 2147483648"), "cpu_out_of_range"),
            (good.replace(b"value ", b"VALUE "), "malformed_mmio"),
            (good[:-1] + b"x" * 512 + b"\n", "oversized"),
            (good[:-1], "unterminated_fragment"),
            (good[:-1] + b"\r\r\n", "non_ascii_or_control"),
            (good.replace(b"value ", b"value \xff"), "non_ascii_or_control"),
        )
        for raw, reason in cases:
            with self.subTest(reason=reason):
                result = READER.uart_clock_controls(raw)
                self.assertTrue(result["scan_completed"])
                self.assertFalse(result["format_coverage_complete"])
                self.assertTrue(result["observation_insufficient"])
                self.assertEqual(result["counts"][reason], 1)
                self.assertEqual(result["counts"]["related_rejected"], 1)
                self.assertEqual(result["event_samples_emitted"], 0)
                self.assertEqual(result["related_issue_samples"][0]["sha256"],
                                 READER.identity(raw)["sha256"])
                self.assertFalse(result["absence_excludes_issue"])
        repeated = good.replace(b"size 4", b"size 8") * 20
        result = READER.uart_clock_controls(repeated)
        self.assertEqual(result["counts"]["related_rejected"], 20)
        self.assertEqual(len(result["related_issue_samples"]), 8)
        self.assertEqual(result["related_issue_samples_omitted"], 12)
        self.assertEqual([row["lf_line"] for row in result["related_issue_samples"]],
                         [1, 2, 3, 4, 17, 18, 19, 20])
        limited = READER.uart_clock_controls(b"\n" * READER.UART_CONTROL_MAX_LINES + good)
        self.assertFalse(limited["scan_completed"])
        self.assertTrue(limited["observation_insufficient"])
        self.assertEqual(limited["counts"]["scanned_physical_lines"], 1000000)
        self.assertEqual(limited["unscanned_physical_lines"], 1)
        self.assertEqual(limited["event_samples_emitted"], 0)
        self.assertEqual(limited["trace_identity"]["line_count"], 1000001)
        self.assertFalse(limited["complete_control_history_proven"])

    def test_uart_control_real_main_keeps_timeout_legacy_tail_and_retention(self):
        trace = (
            mmio("write", address=0x152008, value=0x100000, region=READER.UART_CONTROL_REGION)
            + mmio("read", address=0x118008, value=0x80000000, region=READER.UART_CONTROL_REGION)
            + b"gicv3_icc_iar1_read GICv3 ICC_IAR1 read cpu 0x500 value 0x2\n"
        )
        serial = (LIBRARY.BOOT_BANNER + "\n").encode("ascii")
        for raw in (trace, trace + b"memory_region_ops_write cpu 5 mr 0xab addr 0x118000 "):
            with self.subTest(fragment=not raw.endswith(b"\n")):
                expected_tail = READER.trace_tail(raw)
                expected_controls = READER.uart_clock_controls(raw)
                status, report, _ = self.run_owned(self.owned(serial=serial, trace=raw))
                self.assertEqual(status, 0)
                self.assertEqual(report["original_error"]["message"], READER.TIMEOUT_ERROR)
                self.assertEqual(report["legacy184"]["counts"]["selected"], 0)
                self.assertEqual(report["legacy184"]["comparison_by_record_index"],
                                 ["missing-observed"] * 184)
                self.assertEqual(report["trace_tail"], expected_tail)
                self.assertEqual(report["uart_clock_controls"], expected_controls)
                self.assertEqual(report["uart_clock_controls"]["observation_insufficient"],
                                 not raw.endswith(b"\n"))
                self.assertTrue(report["retention"]["all_captured_inputs_unchanged"])
                self.assertEqual(len(report["retention"]["inputs"]), 7)
                self.assertEqual(report["selected_member_count"], 6)
                self.assertTrue(report["uart_clock_controls"]["separate_from_existing_tail_window"])
                self.assertFalse(report["uart_clock_controls"]["existing_tail_window_expanded"])
                self.assertFalse(report["uart_clock_controls"]["runtime_requalified"])


    def test_uart_control_ordered_events_boundaries_preserve_duplicates_and_scope(self):
        addresses = (0x152008, 0x118000, 0x118004, 0x118008, 0x1184cc)
        excluded = mmio("read", address=0x1184d0, region=READER.UART_CONTROL_REGION)
        invalid = mmio("write", address=0x152008, value=0x4300000,
                       region=READER.UART_CONTROL_REGION).replace(b"size 4", b"size 8")
        for count in (0, 64, 70):
            with self.subTest(count=count):
                lines, expected = [], []
                for index in range(count):
                    pair = index // 2
                    wire = mmio("read" if pair % 2 else "write",
                                address=addresses[pair % len(addresses)], value=pair,
                                cpu=pair % 8, region=READER.UART_CONTROL_REGION)
                    lines.extend((excluded, wire))
                    expected.append((len(lines), wire))
                raw = b"".join(lines)
                clean = READER.uart_clock_controls(raw)
                rejected = READER.uart_clock_controls(raw + invalid + excluded)
                recent = expected[-64:]
                for result in (clean, rejected):
                    ordered = result["ordered_recent_events"]
                    self.assertEqual(ordered["scope"],
                                     "format-valid events in the scanned physical prefix")
                    self.assertEqual(ordered["limit"], 64)
                    self.assertEqual(ordered["total"], count)
                    self.assertEqual(ordered["emitted"], min(count, 64))
                    self.assertEqual(ordered["omitted"], max(count - 64, 0))
                    self.assertEqual(ordered["first_emitted_lf"], recent[0][0] if recent else None)
                    self.assertEqual(ordered["last_emitted_lf"], recent[-1][0] if recent else None)
                    self.assertEqual([row["lf_line"] for row in ordered["events"]],
                                     [number for number, _ in recent])
                    self.assertEqual([row["sha256"] for row in ordered["events"]],
                                     [READER.identity(wire)["sha256"] for _, wire in recent])
                    self.assertEqual(ordered["all_scanned_format_valid_events_emitted"], count <= 64)
                    self.assertTrue(ordered["physical_trace_order_only"])
                    self.assertFalse(ordered["cross_vcpu_causal_order_proven"])
                    self.assertFalse(ordered["complete_capture_proven"])
                    self.assertTrue(result["scan_completed"])
                    self.assertFalse(result["write_acceptance_or_completion_proven"])
                    if count:
                        self.assertEqual(ordered["events"][-2]["sha256"],
                                         ordered["events"][-1]["sha256"])
                        self.assertNotEqual(ordered["events"][-2]["lf_line"],
                                            ordered["events"][-1]["lf_line"])
                self.assertEqual(clean["ordered_recent_events"], rejected["ordered_recent_events"])
                self.assertTrue(clean["format_coverage_complete"])
                self.assertFalse(clean["observation_insufficient"])
                self.assertFalse(rejected["format_coverage_complete"])
                self.assertTrue(rejected["observation_insufficient"])
                self.assertEqual(rejected["counts"]["wrong_size"], 1)
                self.assertEqual(rejected["counts"]["related_rejected"], 1)
                self.assertEqual(clean["event_samples_emitted"], rejected["event_samples_emitted"])
                self.assertEqual(clean["event_sample_limit"], 10)
                for left, right in zip(clean["addresses"], rejected["addresses"]):
                    for operation in ("read", "write"):
                        self.assertEqual(left["format_valid_" + operation + "_count"],
                                         right["format_valid_" + operation + "_count"])
                        self.assertEqual(left["last_format_valid_" + operation],
                                         right["last_format_valid_" + operation])
                if count == 70:
                    with patch.object(READER, "UART_CONTROL_MAX_LINES", 4):
                        limited = READER.uart_clock_controls(raw)
                    ordered = limited["ordered_recent_events"]
                    self.assertEqual((ordered["total"], ordered["emitted"], ordered["omitted"]),
                                     (2, 2, 0))
                    self.assertEqual([row["lf_line"] for row in ordered["events"]], [2, 4])
                    self.assertFalse(limited["scan_completed"])
                    self.assertTrue(limited["observation_insufficient"])
                    self.assertEqual(limited["unscanned_physical_lines"], 136)
                    self.assertFalse(ordered["complete_capture_proven"])


    def test_i2c9_four_addresses_recent_events_and_duplicate_line_boundaries(self):
        addresses = (0xa84068, 0xa84064, 0xa84e24, 0xa84254)
        self.assertEqual(tuple(READER.I2C9_PROBE_ADDRESSES), addresses)
        self.assertEqual(tuple(READER.I2C9_PROBE_ADDRESSES.values()),
                         ("GENI_FW_REVISION_RO", "GENI_IF_DISABLE_RO",
                          "SE_HW_PARAM_0", "SE_GENI_BYTE_GRAN"))
        excluded = mmio("read", address=0xa84260, region=READER.I2C9_PROBE_REGION)
        values = (0, 0xffffffff, 0x300, 0x20100000)
        for count in (0, 16, 20):
            with self.subTest(count=count):
                lines, expected = [], []
                per_address = {address: {"read": 0, "write": 0} for address in addresses}
                for index in range(count):
                    pair = index // 2
                    address, value = addresses[pair % 4], values[pair % 4]
                    operation = "read" if pair % 2 == 0 else "write"
                    cpu = -(2**31) if pair % 2 == 0 else 2**31 - 1
                    wire = mmio(operation, address=address, value=value, cpu=cpu,
                                region=READER.I2C9_PROBE_REGION)
                    lines.extend((excluded, wire))
                    per_address[address][operation] += 1
                    expected.append({"lf_line": len(lines), **READER.identity(wire),
                                     "operation": operation, "address_hex": hex(address),
                                     "cpu": cpu, "value_hex": hex(value), "size": 4,
                                     "region": READER.I2C9_PROBE_REGION})
                raw = b"".join(lines)
                result = READER.i2c9_probe_activity(raw)
                recent = result["recent_events"]
                self.assertEqual(recent["events"], expected[-16:])
                self.assertEqual((recent["total"], recent["emitted"], recent["omitted"]),
                                 (count, min(count, 16), max(count - 16, 0)))
                self.assertEqual(recent["limit"], 16)
                self.assertEqual(recent["first_emitted_lf"],
                                 expected[-16:][0]["lf_line"] if expected else None)
                self.assertEqual(recent["last_emitted_lf"],
                                 expected[-1]["lf_line"] if expected else None)
                self.assertEqual(recent["all_scanned_format_valid_events_emitted"], count <= 16)
                self.assertTrue(recent["physical_trace_order_only"])
                self.assertFalse(recent["cross_vcpu_causal_order_proven"])
                self.assertFalse(recent["complete_capture_proven"])
                self.assertEqual(result["trace_identity"], READER.observation_identity(raw))
                self.assertTrue(result["scan_completed"])
                self.assertTrue(result["format_coverage_complete"])
                self.assertFalse(result["observation_insufficient"])
                for row in result["addresses"]:
                    address = int(row["address_hex"], 16)
                    for operation in ("read", "write"):
                        self.assertEqual(row["format_valid_" + operation + "_count"],
                                         per_address[address][operation])
                        self.assertNotIn("last_format_valid_" + operation, row)
                if count:
                    self.assertEqual(recent["events"][-2]["sha256"], recent["events"][-1]["sha256"])
                    self.assertNotEqual(recent["events"][-2]["lf_line"], recent["events"][-1]["lf_line"])
                for field in ("memtx_result_observed", "caller_or_probe_return_proven",
                              "i2c_adapter_registered_proven", "clock_or_reset_state_proven",
                              "timeout_cause_proven", "runtime_requalified"):
                    self.assertFalse(result[field])
                self.assertNotIn("0xabcdef", json.dumps(result))

    def test_i2c9_rejected_formats_and_scanned_prefix_are_explicit(self):
        good = mmio("read", address=0xa84068, value=0x300, region=READER.I2C9_PROBE_REGION)
        cases = (
            (good.replace(b"qcom-sm8250-geni-i2c", b"another-region"), "wrong_region"),
            (good.replace(b"size 4", b"size 8"), "wrong_size"),
            (good.replace(b"value 0x300", b"value 0x100000000"), "value_out_of_range"),
            (good.replace(b"cpu 7", b"cpu 2147483648"), "cpu_out_of_range"),
            (good.replace(b"cpu 7", b"cpu -2147483649"), "cpu_out_of_range"),
            (good.replace(b"value ", b"VALUE "), "malformed_mmio"),
            (good[:-1] + b"x" * 512 + b"\n", "oversized"),
            (good[:-1], "unterminated_fragment"),
            (good[:-1] + b"\r\r\n", "non_ascii_or_control"),
            (good.replace(b"value ", b"value \xff"), "non_ascii_or_control"),
        )
        for raw, reason in cases:
            with self.subTest(reason=reason):
                result = READER.i2c9_probe_activity(raw)
                self.assertTrue(result["scan_completed"])
                self.assertFalse(result["format_coverage_complete"])
                self.assertTrue(result["observation_insufficient"])
                self.assertEqual(result["counts"][reason], 1)
                self.assertEqual(result["counts"]["related_rejected"], 1)
                self.assertEqual(result["recent_events"]["total"], 0)
                self.assertEqual(result["recent_events"]["events"], [])
                self.assertEqual(result["related_issue_samples"][0]["sha256"],
                                 READER.identity(raw)["sha256"])
                self.assertFalse(result["absence_excludes_issue"])
        crlf = good[:-1] + b"\r\n"
        accepted = READER.i2c9_probe_activity(crlf)
        self.assertEqual(accepted["counts"]["tail_cr"], 1)
        self.assertEqual(accepted["recent_events"]["events"][0]["sha256"],
                         READER.identity(crlf)["sha256"])
        self.assertFalse(accepted["observation_insufficient"])
        rejected = READER.i2c9_probe_activity(good.replace(b"size 4", b"size 8") * 20)
        self.assertEqual(rejected["counts"]["related_rejected"], 20)
        self.assertEqual(rejected["related_issue_samples_omitted"], 12)
        self.assertEqual([row["lf_line"] for row in rejected["related_issue_samples"]],
                         [1, 2, 3, 4, 17, 18, 19, 20])
        self.assertEqual(READER.I2C9_PROBE_MAX_LINES, 1000000)
        with patch.object(READER, "I2C9_PROBE_MAX_LINES", 4):
            limited = READER.i2c9_probe_activity(good * 5)
        self.assertEqual(limited["counts"]["scanned_physical_lines"], 4)
        self.assertEqual(limited["unscanned_physical_lines"], 1)
        self.assertEqual(limited["recent_events"]["total"], 4)
        self.assertEqual(limited["recent_events"]["last_emitted_lf"], 4)
        self.assertFalse(limited["scan_completed"])
        self.assertTrue(limited["observation_insufficient"])
        self.assertFalse(limited["complete_control_history_proven"])
        with patch.object(READER, "TRACE_LIMIT", len(good) - 1):
            with self.assertRaisesRegex(ValueError, "i2c9-probe-input-budget"):
                READER.i2c9_probe_activity(good)

    def test_i2c9_real_main_preserves_timeout_legacy_other_scans_and_retention(self):
        trace = b"".join((
            mmio("read", address=0xa84068, value=0x300, region=READER.I2C9_PROBE_REGION),
            mmio("read", address=0xa84064, value=0, region=READER.I2C9_PROBE_REGION),
            mmio("read", address=0xa84e24, value=0x20100000, region=READER.I2C9_PROBE_REGION),
            mmio("write", address=0xa84254, value=0, region=READER.I2C9_PROBE_REGION),
            mmio("write", address=0x152008, value=0x4b0a0c0, region=READER.UART_CONTROL_REGION),
            b"gicv3_icc_iar1_read GICv3 ICC_IAR1 read cpu 0x500 value 0x2\n",
        ))
        serial = (LIBRARY.BOOT_BANNER + "\n").encode("ascii") + diagnostic(1, "before") + diagnostic(1, "after")
        for raw in (trace, trace + b"memory_region_ops_read cpu 1 mr 0xab addr 0xa84068 "):
            with self.subTest(fragment=not raw.endswith(b"\n")):
                expected_tail = READER.trace_tail(raw)
                expected_controls = READER.uart_clock_controls(raw)
                expected_i2c = READER.i2c9_probe_activity(raw)
                status, report, _ = self.run_owned(self.owned(serial=serial, trace=raw))
                self.assertEqual(status, 0)
                self.assertTrue(report["diagnostic_completed"])
                self.assertEqual(report["original_error"]["message"], READER.TIMEOUT_ERROR)
                self.assertEqual(report["legacy184"]["counts"]["selected"], 0)
                self.assertEqual(report["legacy184"]["comparison_by_record_index"],
                                 ["missing-observed"] * 184)
                self.assertEqual(report["kernel_diagnostic_markers"], READER.diagnostic_markers(serial))
                self.assertEqual(report["trace_tail"], expected_tail)
                self.assertEqual(report["uart_clock_controls"], expected_controls)
                self.assertEqual(report["i2c9_probe_activity"], expected_i2c)
                self.assertEqual(expected_i2c["recent_events"]["total"], 4)
                self.assertEqual(expected_i2c["observation_insufficient"], not raw.endswith(b"\n"))
                self.assertEqual(report["original_flags"]["run"]["qemu_exit_code"], {"present": False})
                self.assertEqual(report["original_flags"]["run"]["qemu_binary_unchanged"], {"present": False})
                self.assertEqual(report["selected_member_count"], 6)
                self.assertEqual(len(report["retention"]["inputs"]), 7)
                self.assertTrue(report["retention"]["all_captured_inputs_unchanged"])
                self.assertFalse(expected_i2c["runtime_requalified"])


    def test_uart_refusal_gic2_exact_literals_order_and_shared_boundaries(self):
        read = READER.UART_REFUSAL_LITERALS["uart_read_refusal"]
        write = READER.UART_REFUSAL_LITERALS["uart_write_refusal"]
        self.assertEqual(READER.identity(read), {"bytes": 66,
                         "sha256": "48144eb869a7faedadefb8cfe108f9dc2d2c76ec5e6a4dd0d9e95b5f2655c5a7"})
        self.assertEqual(READER.identity(write), {"bytes": 67,
                         "sha256": "59ade3eba0a1ce015d7a30926a7dca3f21b8ff32bf203be6b7d0734b0c65e99a"})
        iar = b"gicv3_icc_iar1_read GICv3 ICC_IAR1 read cpu 0x500 value 0x2\n"
        eoir0 = b"gicv3_icc_eoir_write GICv3 ICC_EOIR0 write cpu 0x500 value 0x2\n"
        eoir1 = b"gicv3_icc_eoir_write GICv3 ICC_EOIR1 write cpu 0xffffffff value 0x2\n"
        direct = b"gicv3_icc_dir_write GICv3 ICC_DIR write cpu 0x200 value 0x2\n"
        lines = [read, read, eoir0, iar, write, write,
                 iar.replace(b"0x500", b"0x200"), direct, direct, eoir1, eoir1,
                 eoir0, read, write]
        raw = b"".join(lines)
        result = READER.uart_refusal_gic2_order(raw)
        expected = {
            "uart_read_refusal": (3, 1, 13), "uart_write_refusal": (3, 5, 14),
            "iar1_value2": (2, 4, 7), "eoir0_value2": (2, 3, 12),
            "eoir1_value2": (2, 10, 11), "dir_value2": (2, 8, 9),
        }
        for kind, (count, first, last) in expected.items():
            self.assertEqual(result["classes"][kind],
                             {"count": count, "first_lf": first, "last_lf": last})
        self.assertEqual(result["first_observed_iar1_value2_lf"], 4)
        self.assertEqual(result["first_observed_uart_refusal_lf"], 1)
        self.assertEqual(result["last_observed_uart_refusal_lf"], 14)
        self.assertEqual((result["first_refusal_relation"], result["last_refusal_relation"]),
                         ("before", "after"))
        self.assertEqual(result["refusals_relative_to_observed_anchor"], {
            "uart_read_refusal": {"before_count": 2, "after_count": 1},
            "uart_write_refusal": {"before_count": 0, "after_count": 3}})
        samples = result["event_samples"]
        self.assertEqual([row["lf_line"] for row in samples], [1, 3, 4, 5, 7, 8, 9, 10, 11, 12, 13, 14])
        self.assertEqual(result["event_sample_limit"], 16)
        self.assertEqual((result["event_samples_emitted"], result["event_samples_omitted"]), (12, 2))
        for row in samples:
            self.assertEqual({key: row[key] for key in ("bytes", "sha256")},
                             READER.identity(lines[row["lf_line"] - 1]))
            if row["kind"].startswith("uart_"):
                self.assertNotIn("cpu", row)
                self.assertNotIn("redist_affinity_hex", row)
                self.assertNotIn("address_hex", row)
            else:
                self.assertEqual(row["value_hex"], "0x2")
        self.assertEqual(samples[2]["redist_affinity_hex"], "0x500")
        self.assertEqual(samples[7]["eoir_register"], 1)
        self.assertEqual(samples[7]["redist_affinity_hex"], "0xffffffff")
        self.assertEqual(samples[5]["sha256"], samples[6]["sha256"])
        self.assertNotEqual(samples[5]["lf_line"], samples[6]["lf_line"])
        many = READER.uart_refusal_gic2_order(raw * 20)
        self.assertEqual(many["counts"]["matched_events"], 280)
        self.assertEqual((many["event_samples_emitted"], many["event_samples_omitted"]), (12, 268))
        rich = READER.uart_refusal_gic2_order(raw * 20 + (read[:-1] + b"\r\n") * 8)
        self.assertEqual(len(rich["related_issue_samples"]), 4)
        self.assertLessEqual(len(encoded({"uart_refusal_gic2_order": rich})), 14 * 1024)
        self.assertTrue(result["scan_completed"])
        self.assertFalse(result["observation_insufficient"])
        for field in ("memtx_result_observed", "caller_or_panic_proven",
                      "clock_or_reset_cause_proven", "timeout_cause_proven",
                      "first_observed_anchor_is_first_actual_sgi2_proven",
                      "cross_vcpu_causal_order_proven", "runtime_requalified"):
            self.assertFalse(result[field])
        self.assertNotIn(b"MMIO read while", encoded(result))

    def test_uart_refusal_gic2_value_filter_missing_anchor_and_incomplete_scan(self):
        read = READER.UART_REFUSAL_LITERALS["uart_read_refusal"]
        write = READER.UART_REFUSAL_LITERALS["uart_write_refusal"]
        iar = b"gicv3_icc_iar1_read GICv3 ICC_IAR1 read cpu 0x500 value 0x2\n"
        eoir = b"gicv3_icc_eoir_write GICv3 ICC_EOIR1 write cpu 0x500 value 0x2\n"
        other = iar.replace(b"value 0x2", b"value 0x100000002") + iar.replace(b"value 0x2", b"value 0x20")
        filtered = READER.uart_refusal_gic2_order(other)
        self.assertEqual(filtered["counts"]["other_gic_values"], 2)
        self.assertEqual(filtered["counts"]["matched_events"], 0)
        self.assertTrue(filtered["format_coverage_complete"])
        for raw in (b"", read + eoir + write, other):
            with self.subTest(no_anchor=READER.identity(raw)):
                result = READER.uart_refusal_gic2_order(raw)
                self.assertIsNone(result["first_observed_iar1_value2_lf"])
                self.assertEqual(result["first_refusal_relation"], "unknown")
                self.assertEqual(result["last_refusal_relation"], "unknown")
                self.assertEqual(result["refusals_relative_to_observed_anchor"], {
                    "uart_read_refusal": {"before_count": None, "after_count": None},
                    "uart_write_refusal": {"before_count": None, "after_count": None}})
        cases = (
            (read[:-1] + b"\r\n", "non_exact_uart_literal"),
            (b"prefix " + read, "non_exact_uart_literal"),
            (read[:-1] + b" suffix\n", "non_exact_uart_literal"),
            (read[:-1], "unterminated_fragment"),
            (write[:-1] + b"x" * 512 + b"\n", "oversized"),
            (read[:-1] + b"\r\r\n", "non_ascii_or_control"),
            (iar.replace(b"0x500", b"0x100000000"), "malformed_selected_gic"),
            (iar.replace(b"value 0x2", b"value 0x10000000000000000"), "malformed_selected_gic"),
            (eoir.replace(b"EOIR1", b"EOIR2"), "malformed_selected_gic"),
            (iar.replace(b"value ", b"value \t"), "non_ascii_or_control"),
        )
        for raw, reason in cases:
            with self.subTest(reason=reason):
                result = READER.uart_refusal_gic2_order(raw)
                self.assertEqual(result["counts"][reason], 1)
                self.assertEqual(result["counts"]["related_rejected"], 1)
                self.assertEqual(result["counts"]["matched_events"], 0)
                self.assertEqual(result["related_issue_samples"][0]["sha256"],
                                 READER.identity(raw)["sha256"])
                self.assertTrue(result["observation_insufficient"])
                self.assertFalse(result["absence_excludes_issue"])
        hs = read.replace(b"qcom-geni-uart:", b"qcom-sm8250-geni-hs:")
        self.assertEqual(READER.uart_refusal_gic2_order(hs)["counts"]["matched_events"], 0)
        normalized_gic = READER.uart_refusal_gic2_order(iar[:-1] + b"\r\n")
        self.assertEqual(normalized_gic["counts"]["matched_events"], 1)
        self.assertEqual(normalized_gic["event_samples"][0]["sha256"],
                         READER.identity(iar[:-1] + b"\r\n")["sha256"])
        malformed = READER.uart_refusal_gic2_order((read[:-1] + b"\r\n") * 10)
        self.assertEqual(malformed["related_issue_samples_omitted"], 6)
        self.assertEqual([row["lf_line"] for row in malformed["related_issue_samples"]], [1, 2, 9, 10])
        self.assertEqual(READER.UART_REFUSAL_GIC2_MAX_LINES, 1000000)
        with patch.object(READER, "UART_REFUSAL_GIC2_MAX_LINES", 2):
            limited = READER.uart_refusal_gic2_order(read + iar + write)
        self.assertEqual(limited["counts"]["scanned_physical_lines"], 2)
        self.assertEqual(limited["unscanned_physical_lines"], 1)
        self.assertEqual(limited["first_observed_iar1_value2_lf"], 2)
        self.assertEqual(limited["last_observed_uart_refusal_lf"], 1)
        self.assertFalse(limited["scan_completed"])
        self.assertTrue(limited["observation_insufficient"])
        self.assertFalse(limited["complete_capture_or_refusal_history_proven"])

    def test_uart_refusal_gic2_real_main_preserves_existing_fields_and_retention(self):
        trace = b"".join((
            READER.UART_REFUSAL_LITERALS["uart_read_refusal"],
            b"gicv3_icc_iar1_read GICv3 ICC_IAR1 read cpu 0x500 value 0x2\n",
            READER.UART_REFUSAL_LITERALS["uart_write_refusal"],
            mmio("write", address=0x152008, value=0x4b0a0c0, region=READER.UART_CONTROL_REGION),
            mmio("read", address=0xa84068, value=0x300, region=READER.I2C9_PROBE_REGION),
        ))
        serial = (LIBRARY.BOOT_BANNER + "\n").encode("ascii") + diagnostic(1, "before") + diagnostic(1, "after")
        fragment = READER.UART_REFUSAL_LITERALS["uart_write_refusal"][:-1]
        for raw in (trace, trace + fragment):
            with self.subTest(fragment=not raw.endswith(b"\n")):
                expected_tail = READER.trace_tail(raw)
                expected_controls = READER.uart_clock_controls(raw)
                expected_i2c = READER.i2c9_probe_activity(raw)
                status, report, _ = self.run_owned(self.owned(serial=serial, trace=raw))
                self.assertEqual(status, 0)
                self.assertTrue(report["diagnostic_completed"])
                self.assertEqual(report["original_error"]["message"], READER.TIMEOUT_ERROR)
                self.assertEqual(report["legacy184"]["comparison_by_record_index"],
                                 ["missing-observed"] * 184)
                self.assertEqual(report["kernel_diagnostic_markers"], READER.diagnostic_markers(serial))
                self.assertEqual(report["trace_tail"], expected_tail)
                self.assertEqual(report["uart_clock_controls"], expected_controls)
                self.assertEqual(report["i2c9_probe_activity"], expected_i2c)
                observed = report["uart_refusal_gic2_order"]
                self.assertEqual(observed["counts"]["matched_events"], 3)
                self.assertEqual(observed["first_observed_iar1_value2_lf"], 2)
                self.assertEqual((observed["first_refusal_relation"], observed["last_refusal_relation"]),
                                 ("before", "after"))
                self.assertEqual(observed["observation_insufficient"], not raw.endswith(b"\n"))
                self.assertEqual(report["original_flags"]["run"]["qemu_exit_code"], {"present": False})
                self.assertEqual(report["original_flags"]["run"]["qemu_binary_unchanged"], {"present": False})
                self.assertEqual(report["selected_member_count"], 6)
                self.assertEqual(len(report["retention"]["inputs"]), 7)
                self.assertTrue(report["retention"]["all_captured_inputs_unchanged"])
                self.assertFalse(observed["runtime_requalified"])


    def test_first_refusal_context_exact_anchor_edges_and_global_mapping(self):
        gic = b"gicv3_icc_iar1_read GICv3 ICC_IAR1 read cpu 0x500 value 0x2\n"
        before = [mmio(value=10), mmio(value=20), mmio(value=20), mmio(value=40)]
        after = [gic, mmio("write", value=50), mmio(value=60), mmio(value=70)]
        for kind, literal in READER.UART_REFUSAL_LITERALS.items():
            with self.subTest(kind=kind):
                lines = [b"outside-before\n"] * 3 + before + [literal] + after + [b"outside-after\n"] * 3
                raw, window = b"".join(lines), b"".join(lines[3:12])
                anchor = READER.uart_refusal_gic2_order(raw)["first_observed_uart_refusal_lf"]
                self.assertEqual(anchor, 8)
                result = READER.first_uart_refusal_context(raw, anchor)
                self.assertTrue(result["available"])
                self.assertEqual(result["anchor_kind"], kind)
                self.assertEqual(result["anchor_identity"], READER.identity(literal))
                self.assertEqual(result["trace_identity"], READER.observation_identity(raw))
                self.assertEqual(result["window_identity"], READER.observation_identity(window))
                self.assertEqual((result["window_first_lf"], result["window_last_lf"],
                                  result["anchor_local_lf"]), (4, 12, 5))
                self.assertEqual((result["before_available"], result["after_available"]), (4, 4))
                self.assertEqual((result["requested_before"], result["requested_after"]), (4, 4))
                self.assertFalse(result["leading_boundary_clipped"])
                self.assertFalse(result["trailing_boundary_clipped"])
                self.assertTrue(result["window_complete"])
                self.assertTrue(result["format_sufficient"])
                self.assertFalse(result["observation_insufficient"])
                projection, parsed = result["projection"], READER.trace_tail(window)
                self.assertEqual(projection["counts"], parsed["counts"])
                self.assertEqual(projection["mmio_samples"], parsed["mmio_samples"])
                self.assertEqual(projection["gic_samples"], parsed["gic_samples"])
                self.assertEqual(projection["other_samples"], parsed["non_mmio_samples"])
                self.assertEqual(projection["classified_samples_omitted"], 0)
                self.assertEqual(projection["other_samples_omitted"], 0)
                samples = projection["mmio_samples"] + projection["gic_samples"] + projection["other_samples"]
                self.assertEqual(sorted(row["lf_line"] for row in samples), list(range(1, 10)))
                for row in samples:
                    global_lf = result["window_first_lf"] + row["lf_line"] - 1
                    self.assertEqual({key: row[key] for key in ("bytes", "sha256")},
                                     READER.identity(lines[global_lf - 1]))
                duplicate = projection["mmio_samples"][1:3]
                self.assertEqual(duplicate[0]["sha256"], duplicate[1]["sha256"])
                self.assertEqual([row["lf_line"] for row in duplicate], [2, 3])
                self.assertEqual(projection["gic_samples"][0]["redist_affinity_hex"], "0x500")
                self.assertNotIn(b"mr 0x", encoded(result))
                self.assertNotIn(b"MMIO read while", encoded(result))
                self.assertNotIn(b"MMIO write while", encoded(result))
                for field in ("cross_vcpu_causal_order_proven", "mmio_transaction_attribution_proven",
                              "caller_or_timeout_cause_proven", "memtx_result_observed",
                              "write_acceptance_or_completion_proven", "complete_capture_proven",
                              "raw_lines_or_mr_pointers_emitted", "runtime_requalified"):
                    self.assertFalse(result[field])
        literal = READER.UART_REFUSAL_LITERALS["uart_write_refusal"]
        for raw, anchor, bounds, available, clipped in (
                (literal + mmio() * 8, 1, (1, 5), (0, 4), (True, False)),
                (mmio() * 8 + literal, 9, (5, 9), (4, 0), (False, True)),
                (literal, 1, (1, 1), (0, 0), (True, True))):
            with self.subTest(anchor=anchor, trace=READER.identity(raw)):
                result = READER.first_uart_refusal_context(raw, anchor)
                self.assertEqual((result["window_first_lf"], result["window_last_lf"]), bounds)
                self.assertEqual((result["before_available"], result["after_available"]), available)
                self.assertEqual((result["leading_boundary_clipped"], result["trailing_boundary_clipped"]), clipped)
                self.assertTrue(result["format_sufficient"])
                self.assertFalse(result["window_complete"])
                self.assertTrue(result["observation_insufficient"])

    def test_first_refusal_context_invalid_missing_and_format_budget_boundaries(self):
        literal = READER.UART_REFUSAL_LITERALS["uart_write_refusal"]
        for anchor in (True, False, 0, -1, 2, 1.0, "1", []):
            with self.subTest(anchor=anchor):
                with self.assertRaisesRegex(ValueError, "uart-refusal-context-anchor-"):
                    READER.first_uart_refusal_context(literal, anchor)
        for raw in (b"", mmio(), literal[:-1], literal[:-1] + b"\r\n",
                    b"prefix " + literal, literal[:-1] + b" suffix\n"):
            with self.subTest(bad_anchor=READER.identity(raw)):
                with self.assertRaisesRegex(ValueError, "uart-refusal-context-anchor-"):
                    READER.first_uart_refusal_context(raw, 1)
        for raw in (b"", mmio(), b"unclassified fragment"):
            result = READER.first_uart_refusal_context(raw, None)
            self.assertFalse(result["available"])
            self.assertEqual(result["reason"], "no-observed-exact-refusal")
            self.assertIsNone(result["anchor_lf"])
            self.assertIsNone(result["window_identity"])
            self.assertIsNone(result["projection"])
            self.assertTrue(result["observation_insufficient"])
            self.assertEqual(result["trace_identity"], READER.observation_identity(raw))
        for bad, counter in (
                (b"x" * 513 + b"\n", "oversized"),
                (b"hidden\x1bcontrol\n", "non_ascii_or_control"),
                ("hidden\u2028separator\n".encode("utf-8"), "non_ascii_or_control"),
                (b"memory_region_ops_read malformed\n", "malformed_mmio"),
                (b"gicv3_icc_iar1_read malformed\n", "malformed_gic"),
                (b"final fragment", "unterminated_fragment")):
            with self.subTest(counter=counter, wire=READER.identity(bad)):
                raw = mmio() * 4 + literal + mmio() * 3 + bad
                result = READER.first_uart_refusal_context(raw, 5)
                self.assertEqual(result["window_identity"], READER.observation_identity(raw))
                self.assertEqual(result["window_identity"]["line_count"], 9)
                self.assertEqual(result["projection"]["counts"][counter], 1)
                self.assertFalse(result["format_sufficient"])
                self.assertTrue(result["observation_insufficient"])
                issue = result["projection"]["other_samples"][-1]
                self.assertEqual(issue["lf_line"], 9)
                self.assertEqual({key: issue[key] for key in ("bytes", "sha256")}, READER.identity(bad))
                if counter == "unterminated_fragment":
                    self.assertFalse(result["window_complete"])
                    self.assertFalse(result["window_identity"]["ends_with_newline"])
        crlf = mmio()[:-1] + b"\r\n"
        result = READER.first_uart_refusal_context(mmio() * 4 + literal + crlf + mmio() * 3, 5)
        self.assertTrue(result["format_sufficient"])
        self.assertEqual(result["projection"]["counts"]["tail_cr"], 1)
        self.assertEqual(result["projection"]["mmio_samples"][4]["sha256"], READER.identity(crlf)["sha256"])
        largest = mmio("write", cpu=-(2**31), address=2**64 - 1, value=2**64 - 1,
                       region="\\" * 160).replace(b"size 4", b"size 4294967295")
        bounded = READER.first_uart_refusal_context(largest * 4 + literal + largest * 4, 5)
        self.assertTrue(bounded["format_sufficient"])
        self.assertEqual(len(bounded["projection"]["mmio_samples"]), 8)
        self.assertEqual(READER.UART_REFUSAL_CONTEXT_REPORT_LIMIT, 8 * 1024)
        self.assertLessEqual(len(encoded({"first_uart_refusal_context": bounded})),
                             READER.UART_REFUSAL_CONTEXT_REPORT_LIMIT)
        with patch.object(READER, "UART_REFUSAL_CONTEXT_REPORT_LIMIT", 512):
            with self.assertRaisesRegex(ValueError, "uart-refusal-context-report-budget"):
                READER.first_uart_refusal_context(literal, 1)

    def test_first_refusal_context_real_main_keeps_prior_observations_and_retention(self):
        literal = READER.UART_REFUSAL_LITERALS["uart_write_refusal"]
        trace = b"".join((
            mmio("read", address=0x152008, value=0x430a0c0, region=READER.UART_CONTROL_REGION),
            mmio("write", address=0x152008, value=0x410a0c0, region=READER.UART_CONTROL_REGION),
            mmio("read", address=0x118008, value=0x80000000, region=READER.UART_CONTROL_REGION),
            mmio("write", address=0xa9080c, value=2, region="qcom-geni-uart"),
            literal,
            mmio("read", address=0xa84068, value=0x300, region=READER.I2C9_PROBE_REGION),
            b"gicv3_icc_iar1_read GICv3 ICC_IAR1 read cpu 0x500 value 0x2\n",
            b"gicv3_icc_eoir_write GICv3 ICC_EOIR1 write cpu 0x500 value 0x2\n",
            b"gicv3_icc_dir_write GICv3 ICC_DIR write cpu 0x500 value 0x2\n",
        ))
        serial = (LIBRARY.BOOT_BANNER + "\n").encode("ascii") + diagnostic(1, "before") + diagnostic(1, "after")
        legacy = LIBRARY.analyze_serial(serial)
        terminal = LIBRARY.terminal_serial_tail(serial, legacy)
        prior = {
            "legacy184": READER.legacy_projection(legacy),
            "terminal_serial": terminal,
            "exception_details": LIBRARY.exception_serial_tail(serial, terminal),
            "kernel_diagnostic_markers": READER.diagnostic_markers(serial),
            "trace_tail": READER.trace_tail(trace),
            "uart_clock_controls": READER.uart_clock_controls(trace),
            "i2c9_probe_activity": READER.i2c9_probe_activity(trace),
            "uart_refusal_gic2_order": READER.uart_refusal_gic2_order(trace),
        }
        real_review = READER.review_members
        for final_change in (False, True):
            with self.subTest(final_change=final_change):
                data = self.owned(serial=serial, trace=trace)

                def review(archive, report, library):
                    real_review(archive, report, library)
                    if final_change:
                        with data["paths"]["archive"].open("ab") as stream:
                            stream.write(b"x")

                with patch.object(READER, "review_members", new=review):
                    status, report, _ = self.run_owned(data)
                self.assertEqual(status, 1 if final_change else 0)
                self.assertEqual(report["diagnostic_completed"], not final_change)
                self.assertEqual(report["original_error"]["message"], READER.TIMEOUT_ERROR)
                for name, expected in prior.items():
                    self.assertEqual(report[name], expected)
                self.assertEqual(report["legacy184"]["comparison_by_record_index"],
                                 ["missing-observed"] * 184)
                context = report["first_uart_refusal_context"]
                self.assertEqual(context, READER.first_uart_refusal_context(trace, 5))
                self.assertEqual(context["anchor_lf"],
                                 report["uart_refusal_gic2_order"]["first_observed_uart_refusal_lf"])
                self.assertTrue(context["window_complete"])
                self.assertEqual(report["original_flags"]["run"]["qemu_exit_code"], {"present": False})
                self.assertEqual(report["original_flags"]["run"]["qemu_binary_unchanged"], {"present": False})
                self.assertEqual(report["selected_member_count"], 6)
                for name in READER.MEMBER_CAPS:
                    observed = report["members_read"][READER.PREFIX + name]
                    self.assertEqual({key: observed[key] for key in ("bytes", "sha256")},
                                     READER.identity(data["members"][READER.PREFIX + name]))
                self.assertEqual(len(report["retention"]["inputs"]), 7)
                self.assertEqual(report["retention"]["all_captured_inputs_unchanged"], not final_change)
                self.assertEqual(len(report["retention"]["failures"]), int(final_change))
                if final_change:
                    self.assertEqual(report["error"]["label"], "final-retention-failed")
                self.assertFalse(context["runtime_requalified"])

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parser-source", type=Path, required=True)
    parser.add_argument("--consumer-source", type=Path, required=True)
    args, unittest_args = parser.parse_known_args()
    PARSER_RAW = READER.snapshot(args.parser_source, 2 * READER.MIB)
    CONSUMER_RAW = READER.snapshot(args.consumer_source, 2 * READER.MIB)
    LIBRARY, _ = READER.load_serial_library(PARSER_RAW, CONSUMER_RAW, args.parser_source)
    unittest.main(argv=[__file__, *unittest_args], verbosity=2)
