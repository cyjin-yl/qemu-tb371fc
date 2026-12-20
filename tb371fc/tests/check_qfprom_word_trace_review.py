#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Ordinary authored fixtures for the fixed QFPROM data reader.

All ZIP/JSON/trace bytes below are synthetic. No original artifact is downloaded,
no payload is executed, and no test result qualifies a guest or physical fuse.
"""
from contextlib import ExitStack, redirect_stdout
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest import mock
import warnings
import zipfile

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/qfprom_word_trace_artifact_review.py"
SPEC = importlib.util.spec_from_file_location("qfprom_word_trace_reader_under_test", SCRIPT)
reader = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(reader)


def mmio(*, event="read", cpu=7, address=0x784198, value=0x40000000, size=4,
         region="qcom-sm8250-qfprom-gpu.speed-bin-guard", pointer="c001cafe"):
    return (f"memory_region_ops_{event} cpu {cpu} mr 0x{pointer} addr 0x{address:x} "
            f"value 0x{value:x} size {size} name '{region}'\n").encode("ascii")


def json_bytes(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def original_docs(trace):
    """Minimal authored records satisfying the real selected-field contracts."""
    observation = reader.observation_identity(trace)
    selection = reader.expected_selection()
    native = {"schema": "tb371fc-native-qce-bwmon-v1",
              "module_profile": reader.MODULE_PROFILE, "module_count": 28,
              "outer_qemu_timeout_seconds": 600}
    prepare = {
        "schema": "tb371fc-cpufreq-artifact-runtime-ci-v1", "phase": "prepare", "passed": True,
        "workflow_commit": reader.SOURCE_HEAD, "workflow_run_id": str(reader.SOURCE_RUN),
        "workflow_run_attempt": "1", "workflow_event": "push",
        "workflow_ref": "refs/heads/" + reader.SOURCE_BRANCH,
        "workflow_repository": reader.REPOSITORY, **reader.SOURCE_PINS,
        "sources": {
            "linux": {"commit": reader.SOURCE_PINS["linux_source_commit"],
                      "tree": reader.SOURCE_PINS["linux_source_tree"],
                      "files": {reader.HELPER_PATH: dict(reader.HELPER_PIN)}},
            "qemu": {"commit": reader.SOURCE_PINS["qemu_source_commit"],
                     "tree": reader.SOURCE_PINS["qemu_source_tree"],
                     "files": {}}},
    }
    build = {"profile": reader.PROFILE, "build_completed": True}
    argv = ["fixture-qemu", "-machine",
            "tb371fc,qfprom-gpu-enabled=on,qfprom-gpu-speed-bin-word=0x40000000",
            "-monitor", "none", "-d",
            "unimp,guest_errors,trace:memory_region_ops_read,trace:memory_region_ops_write"]
    launch = {
        "profile": reader.PROFILE, "guest_checks_completed": False,
        "pdc_trace_file_limit_bytes": reader.TRACE_LIMIT,
        "argv": list(argv), "guard_validated_argv": list(argv),
        "qemu_fd": 10, "launch_fds": {"Image": 11, "initramfs.cpio.gz": 12,
                                     "consumer.dtb": 13, "round17-baseline.dtb": 14},
        "ufs_fixture_fd": 15, "usb_model_input_fd": 16,
    }
    run = copy.deepcopy(launch)
    run.update({
        "qemu_exit_code": 0, "guest_kernel_boot_observed": True,
        "guest_pid1_observed": True, "physical_hardware_tested": False,
        "observation_snapshot_identities": {"trace": dict(observation)},
        "failure_observation_artifacts": {"trace": {**observation, "qualified": False}},
        "pdc_trace_artifact": {**observation, "qualified": False},
        "error": reader.DIAGNOSTIC_PREFIX + json.dumps({
            "schema": reader.DIAGNOSTIC_SCHEMA, "qualified": False,
            "sync_floor_cause_proven": False, "effective_l3_clock_verified": False,
            "trace": observation, "trace_file_limit_bytes": reader.TRACE_LIMIT}),
        "mdss_native": {"passed": True, "verification_completed": True},
    })
    records = (prepare, build, launch, run)
    for record in records:
        record["native_qce_bwmon_configuration"] = copy.deepcopy(native)
        record["native_qfprom_word_reference"] = copy.deepcopy(selection)
    for record in (prepare, launch, run):
        record["native_qfprom_word_reference_sources"] = copy.deepcopy(reader.WORD_SOURCES)
    for record in (prepare, run):
        record["native_qfprom_word_reference_retention"] = {"verified": True, "source_count": 4}
    return records


def official_metadata():
    run = {
        "id": reader.SOURCE_RUN, "head_sha": reader.SOURCE_HEAD,
        "head_branch": reader.SOURCE_BRANCH, "run_attempt": 1, "event": "push",
        "status": "completed", "conclusion": "failure",
        "path": ".github/workflows/cpufreq-artifact-runtime.yml",
        "repository": {"id": reader.REPOSITORY_ID, "full_name": reader.REPOSITORY},
        "head_commit": {"id": reader.SOURCE_HEAD, "tree_id": reader.SOURCE_TREE},
    }
    job = {"id": reader.SOURCE_JOB, "run_id": reader.SOURCE_RUN,
           "head_sha": reader.SOURCE_HEAD, "name": "pinned-cpufreq-runtime",
           "status": "completed", "conclusion": "failure"}
    artifact = {
        "id": reader.ARTIFACT_ID, "name": reader.ARTIFACT_NAME, "expired": False,
        "size_in_bytes": reader.ZIP_PIN["bytes"],
        "digest": "sha256:" + reader.ZIP_PIN["sha256"],
        "workflow_run": {"id": reader.SOURCE_RUN, "head_sha": reader.SOURCE_HEAD,
                         "head_branch": reader.SOURCE_BRANCH,
                         "repository_id": reader.REPOSITORY_ID,
                         "head_repository_id": reader.REPOSITORY_ID},
    }
    return run, job, artifact


def make_zip(leaves, *, extra=()):
    buffer = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as archive:
            for name, value in leaves.items():
                archive.writestr(reader.PREFIX + name, value)
            for name, value in extra:
                archive.writestr(name, value)
    return buffer.getvalue()


class QfpromWordTraceReviewTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def fixture(self, trace=None):
        if trace is None:
            trace = mmio() + b"unrelated fixture line\n" + mmio()
        docs = original_docs(trace)
        leaves = {name: json_bytes(value) for name, value in zip(reader.JSON_NAMES, docs)}
        leaves[reader.TRACE_NAME] = trace
        return trace, docs, leaves

    def bound_records(self, records, trace):
        return reader.original_records(*records, reader.observation_identity(trace))

    def invoke_main(self, *, mutation=None, bad_member=False, trace=None):
        trace, records, leaves = self.fixture(trace)
        pins = {name: reader.identity(value) for name, value in leaves.items()}
        if bad_member:
            leaves["prepare.json"] += b" "
        raw_zip = make_zip(leaves, extra=(("cpufreq-fetch/unread.bin", b"not an executable"),))
        archive_path = self.root / "authored.zip"
        archive_path.write_bytes(raw_zip)
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(reader, "ZIP_PIN", reader.identity(raw_zip)))
            stack.enter_context(mock.patch.object(reader, "MEMBER_PINS", pins))
            stack.enter_context(mock.patch.object(reader, "TRACE_LF_COUNT", trace.count(b"\n")))
            run, job, artifact = official_metadata()
            metadata_paths = {}
            for name, value in (("run", run), ("job", job), ("artifact", artifact)):
                path = self.root / (name + ".json")
                path.write_bytes(json_bytes(value))
                metadata_paths[name] = path
            stack.enter_context(mock.patch.dict(os.environ, {
                "GITHUB_REPOSITORY": reader.REPOSITORY, "GITHUB_EVENT_NAME": "push",
                "GITHUB_RUN_ATTEMPT": "1", "GITHUB_REF": reader.READER_BRANCH,
                "GITHUB_SHA": "c" * 40, "GITHUB_RUN_ID": "12345",
            }))
            if mutation is not None:
                actual_observe = reader.observe_trace

                def observe_then_mutate(raw):
                    result = actual_observe(raw)
                    mutation(archive_path, metadata_paths)
                    return result

                stack.enter_context(mock.patch.object(reader, "observe_trace",
                                                       side_effect=observe_then_mutate))
            output = self.root / "review"
            argv = ["--archive", str(archive_path), "--run-metadata", str(metadata_paths["run"]),
                    "--job-metadata", str(metadata_paths["job"]),
                    "--artifact-metadata", str(metadata_paths["artifact"]),
                    "--output", str(output)]
            console = io.StringIO()
            with redirect_stdout(console):
                status = reader.main(argv)
        raw_report = (output / "review.json").read_bytes()
        self.assertEqual(console.getvalue().encode("ascii"), raw_report)
        self.assertLessEqual(len(raw_report), reader.REPORT_LIMIT)
        return status, json.loads(raw_report), records

    def test_repeated_lf_reads_keep_each_occurrence_and_bounded_first_last(self):
        line = mmio()
        result = reader.observe_trace(line * 40)
        counts = result["counts"]
        self.assertEqual(counts["word_read_events"], 40)
        self.assertEqual(counts["selected_word_read_events"], 40)
        self.assertEqual([sample["physical_lf_line"] for sample in result["samples"]],
                         list(range(1, 9)) + list(range(33, 41)))
        self.assertEqual({sample["line_identity"]["sha256"] for sample in result["samples"]},
                         {reader.identity(line)["sha256"]})
        self.assertEqual(result["omitted_related_lines"], 24)
        self.assertFalse(result["duplicate_lf_events_deduplicated"])
        self.assertFalse(result["samples_cover_all_related_lines"])
        small = reader.observe_trace(line * 2)
        self.assertEqual([sample["physical_lf_line"] for sample in small["samples"]], [1, 2])
        self.assertEqual(small["omitted_related_lines"], 0)

    def test_region_address_size_direction_and_values_remain_separate(self):
        raw = b"".join((
            mmio(cpu=-1), mmio(value=0), mmio(value=0x40000001),
            mmio(event="write"), mmio(size=1),
            mmio(region="qcom-sm8250-qfprom-gpu.speed-bin-guard.extra"),
            mmio(region="unrelated"), mmio(address=0x78419b),
            mmio(region="qcom-sm8250-qfprom-gpu.isense-slope-guard", address=0x7845c0),
        ))
        result = reader.observe_trace(raw)
        counts = result["counts"]
        self.assertEqual(counts["word_read_events"], 3)
        for key in ("selected_word_read_events", "zero_word_read_events",
                    "other_word_read_events", "target_word_write_events",
                    "target_address_wrong_size", "speed_region_other_address",
                    "slope_region_events"):
            self.assertEqual(counts[key], 1, key)
        self.assertEqual(counts["target_address_other_region"], 2)
        self.assertEqual(counts["write_events"], 1)
        self.assertEqual(result["samples"][0]["cpu_index"], -1)
        for key in ("memory_access_result_in_event", "zero_value_proves_memtx_error",
                    "absence_of_rejection_logs_proves_success",
                    "selected_word_proves_physical_fuse"):
            self.assertIs(result[key], False)
        rendered = json.dumps(result)
        self.assertNotIn("c001cafe", rendered)
        self.assertNotIn("unrelated", rendered)
        self.assertNotIn("memory_region_ops_read cpu", rendered)
        self.assertNotIn("speed-bin-guard.extra", rendered)

    def test_model_rejection_is_unpaired_and_similar_text_does_not_count(self):
        error = b"qcom-sm8250-qfprom-gpu: rejected read cell=speed-bin-word offset=0x8 size=1\n"
        write = error.replace(b"read", b"write")
        raw = error + mmio(value=0) + write + b"ordinary text " + error
        result = reader.observe_trace(raw)
        self.assertEqual(result["counts"]["model_rejection_logs"], 2)
        self.assertEqual(result["counts"]["model_read_rejection_logs"], 1)
        self.assertEqual(result["counts"]["model_write_rejection_logs"], 1)
        self.assertEqual(result["counts"]["format_related_lines"], 1)
        self.assertEqual(result["counts"]["zero_word_read_events"], 1)
        self.assertFalse(result["rejection_logs_paired_to_transactions"])
        self.assertFalse(result["all_related_lines_match_bounded_format"])

    def test_controls_tail_cr_long_lines_incomplete_tail_and_numeric_bounds(self):
        line = mmio()
        cases = (
            ("trailing_cr", line[:-1] + b"\r\n"),
            ("control", line.replace(b" mr ", b"\t mr ")),
            ("control", line.replace(b" mr ", b"\x00 mr ")),
            ("control", line.replace(b" mr ", b"\x7f mr ")),
            ("control", line.replace(b" mr ", b"\xff mr ")),
            ("oversize", line[:-1] + b"x" * 600 + b"\n"),
            ("unterminated", line[:-1]),
            ("numeric", mmio(cpu=8)),
            ("numeric", mmio(cpu=-2)),
            ("numeric", mmio(size=4294967296)),
            ("format", line.replace(b"memory_region_ops_read", b"memory_region_ops_read_suffix")),
        )
        for kind, raw in cases:
            with self.subTest(kind=kind, identity=reader.identity(raw)):
                result = reader.observe_trace(raw)
                self.assertEqual(result["counts"]["word_read_events"], 0)
                self.assertEqual(result["counts"][kind + "_related_lines"], 1)
                self.assertFalse(result["all_related_lines_match_bounded_format"])
                self.assertEqual(result["samples"][0]["line_identity"], reader.identity(raw))
        with mock.patch.object(reader, "TRACE_LIMIT", len(line) - 1):
            with self.assertRaisesRegex(ValueError, "trace-budget"):
                reader.observe_trace(line)
        with self.assertRaisesRegex(ValueError, "trace-budget"):
            reader.observe_trace(b"")

    def test_complete_lf_cap_and_retained_scan_never_prove_full_run_capture(self):
        raw = mmio()
        with mock.patch.object(reader, "TRACE_LIMIT", len(raw)):
            result = reader.observe_trace(raw)
        self.assertTrue(result["retained_size_reaches_original_cap"])
        self.assertTrue(result["all_retained_bytes_scanned"])
        self.assertTrue(result["identity"]["ends_with_newline"])
        self.assertFalse(result["trace_capture_completeness_proven"])
        tail = reader.observe_trace(raw + b"ordinary unterminated tail")
        self.assertEqual(tail["counts"]["complete_lf_lines"], 1)
        self.assertEqual(tail["counts"]["unterminated_lines"], 1)
        self.assertFalse(tail["identity"]["ends_with_newline"])
        self.assertEqual(tail["identity"]["line_count"], 2)

    def test_four_record_selection_sources_retention_and_typed_flags(self):
        trace, records, _ = self.fixture()
        report = self.bound_records(records, trace)
        self.assertEqual(report["original_four_source_observations"], reader.WORD_SOURCES)
        self.assertFalse(any(name in records[0]["sources"]["qemu"]["files"]
                             for name in reader.WORD_SOURCES))
        self.assertFalse(report["original_source_files_reread_by_this_reader"])
        self.assertEqual(report["original_limits"]["descriptor_binding"]["declared_count"], 7)
        mutations = (
            (0, lambda row: row["native_qfprom_word_reference"].update(decoded_named_cell_value=True),
             "qfprom-selection-conflict"),
            (1, lambda row: row.update(native_qfprom_word_reference_sources={}),
             "unearned-build-launch-retention"),
            (2, lambda row: row.update(native_qfprom_word_reference_retention={"verified": True}),
             "unearned-build-launch-retention"),
            (3, lambda row: row["native_qfprom_word_reference_retention"].update(source_count=True),
             "qfprom-producer-retention"),
            (2, lambda row: row["native_qfprom_word_reference_sources"].clear(),
             "qfprom-observed-source-conflict"),
            (0, lambda row: row["native_qfprom_word_reference_sources"][
                next(iter(reader.WORD_SOURCES))].update(sha256="f" * 64),
             "qfprom-observed-source-conflict"),
            (3, lambda row: row.update(qemu_exit_code=False), "original-exit-type"),
            (3, lambda row: row.update(guest_pid1_observed=1), "original-flag-type"),
            (3, lambda row: row.update(mdss_native="missing-object"), "original-child-type"),
            (3, lambda row: row.update(usb_model_input_fd=True), "original-seven-descriptors"),
        )
        for index, mutation, label in mutations:
            changed = copy.deepcopy(records)
            mutation(changed[index])
            with self.subTest(label=label), self.assertRaisesRegex(ValueError, label):
                self.bound_records(changed, trace)

    def test_record_source_and_failure_declarations_are_not_future_runtime_verdicts(self):
        trace, records, _ = self.fixture()
        report = self.bound_records(records, trace)
        self.assertTrue(report["original_independent_child_flags"]["mdss_native"]["flags"]["passed"]["value"])
        self.assertFalse(report["original_flags"]["run"]["guest_checks_completed"]["value"])
        self.assertFalse(report["original_independent_child_flags"]["ufs_reference"]["present"])
        self.assertFalse(report["original_error"]["strict_validator_reexecuted"])
        for mutate, label in (
            (lambda rows: rows[0].update(linux_source_commit="a" * 40), "prepare-source-cohort"),
            (lambda rows: rows[0]["sources"]["linux"]["files"][reader.HELPER_PATH].update(sha256="f" * 64),
             "original-helper-source-identity"),
            (lambda rows: rows[3].update(error="older 184-record rejection"), "original-strict-l3-prefix"),
            (lambda rows: rows[3].update(error=reader.DIAGNOSTIC_PREFIX + json.dumps(
                {"schema": reader.DIAGNOSTIC_SCHEMA, "qualified": True})),
             "original-strict-l3-declaration"),
        ):
            changed = copy.deepcopy(records)
            mutate(changed)
            with self.subTest(label=label), self.assertRaisesRegex(ValueError, label):
                self.bound_records(changed, trace)

    def test_trace_all_three_identity_positions_and_exact_lf_bytes(self):
        trace, records, _ = self.fixture()
        run = records[-1]
        self.assertFalse(reader.original_trace_binding(run, trace)["original_qualified"])
        positions = (
            ("observation_snapshot_identities", "trace"),
            ("failure_observation_artifacts", "trace"),
            ("pdc_trace_artifact",),
        )
        for path in positions:
            changed = copy.deepcopy(run)
            item = changed
            for key in path:
                item = item[key]
            item["sha256"] = "0" * 64
            with self.subTest(path=path), self.assertRaises(ValueError):
                reader.original_trace_binding(changed, trace)
        for changed_trace in (trace + b"\n", trace.replace(b"\n", b"\r\n"), trace[:-1]):
            with self.subTest(identity=reader.identity(changed_trace)), self.assertRaises(ValueError):
                reader.original_trace_binding(run, changed_trace)
        changed = copy.deepcopy(run)
        changed["failure_observation_artifacts"]["trace"]["qualified"] = 0
        with self.assertRaisesRegex(ValueError, "failure-trace-identity"):
            reader.original_trace_binding(changed, trace)

    def test_argv_disallows_mixed_profile_and_mismatched_launch(self):
        _, records, _ = self.fixture()
        launch, run = records[2:]
        self.assertTrue(reader.original_word_argv(launch, run)["two_explicit_machine_properties"])
        for suffix in (",qfprom-gpu-speed-bin-byte=0x02", ",qfprom-gpu-isense-slope-word=0x00000000",
                       ",qfprom-gpu-enabled=on", ",qfprom-gpu-speed-bin-word=0x40000000"):
            changed_launch, changed_run = copy.deepcopy((launch, run))
            for record in (changed_launch, changed_run):
                for field in ("argv", "guard_validated_argv"):
                    record[field][2] += suffix
            with self.subTest(suffix=suffix), self.assertRaisesRegex(ValueError, "original-qfprom-machine-selection"):
                reader.original_word_argv(changed_launch, changed_run)
        changed = copy.deepcopy(run)
        changed["argv"][0] = "different"
        with self.assertRaisesRegex(ValueError, "launch-run-argv-association"):
            reader.original_word_argv(launch, changed)

    def test_official_metadata_refuses_other_attempt_job_artifact_and_success(self):
        base = official_metadata()
        reader.api_binding(base[0], base[2], base[1])
        changes = (
            (0, "run_attempt", 2), (0, "conclusion", "success"),
            (0, "id", True), (0, "head_sha", "a" * 40),
            (1, "id", reader.SOURCE_JOB + 1),
            (2, "expired", True), (2, "size_in_bytes", True),
            (2, "digest", "sha256:" + "f" * 64),
        )
        for index, key, value in changes:
            records = copy.deepcopy(base)
            records[index][key] = value
            with self.subTest(index=index, key=key), self.assertRaises(ValueError):
                reader.api_binding(records[0], records[2], records[1])

    def test_exact_inventory_reads_only_five_logical_members_with_one_prefix(self):
        _, _, leaves = self.fixture()
        raw = make_zip(leaves, extra=(("cpufreq-fetch/unread.bin", b"unread"),
                                     ("cpufreq-runtime/unread-serial.log", b"unread serial")))
        pins = {name: reader.identity(value) for name, value in leaves.items()}
        with mock.patch.object(reader, "ZIP_PIN", reader.identity(raw)), \
                mock.patch.object(reader, "MEMBER_PINS", pins), \
                mock.patch.object(reader, "TRACE_LF_COUNT", leaves[reader.TRACE_NAME].count(b"\n")):
            archive, inventory = reader.open_archive(raw)
            with archive, mock.patch.object(archive, "open", wraps=archive.open) as opened:
                report = {}
                reader.review_members(archive, report)
            names = [call.args[0].filename for call in opened.call_args_list]
        self.assertEqual(set(names), {reader.PREFIX + name for name in leaves})
        self.assertEqual(len(names), 5)
        self.assertEqual(inventory["regular_files"], 7)
        self.assertFalse(inventory["extraction_performed"])
        self.assertNotIn("serial", report["members_read"])
        self.assertEqual(set(report["members_read"]), set(names))

    def test_archive_refuses_wrong_root_duplicates_symlinks_and_missing_member(self):
        _, _, leaves = self.fixture()
        symlink = zipfile.ZipInfo("cpufreq-runtime/link")
        symlink.create_system = 3
        symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
        wrong = (
            make_zip(leaves, extra=(("cpufreq-runtime/../escape", b"x"),)),
            make_zip(leaves, extra=(("other/leaf", b"x"),)),
            make_zip(leaves, extra=((reader.PREFIX + "prepare.json", b"x"),)),
            make_zip(leaves, extra=((symlink, b"target"),)),
            make_zip({name: value for name, value in leaves.items() if name != "prepare.json"}),
            make_zip({"cpufreq-runtime/" + name: value for name, value in leaves.items()}),
        )
        for raw in wrong:
            with self.subTest(identity=reader.identity(raw)), \
                    mock.patch.object(reader, "ZIP_PIN", reader.identity(raw)), \
                    self.assertRaises(ValueError):
                reader.open_archive(raw)
        many = make_zip(leaves, extra=tuple(("cpufreq-fetch/n" + str(i), b"x") for i in range(124)))
        with mock.patch.object(reader, "ZIP_PIN", reader.identity(many)), \
                self.assertRaisesRegex(ValueError, "zip-entry-count"):
            reader.open_archive(many)

    def test_real_main_authored_success_only_finishes_data_review(self):
        status, report, _ = self.invoke_main()
        self.assertEqual(status, 0)
        self.assertTrue(report["diagnostic_completed"])
        self.assertEqual(report["stage"], "complete-data-review")
        self.assertTrue(report["original_archive_verified_unchanged"])
        self.assertEqual(report["qfprom_trace"]["counts"]["selected_word_read_events"], 2)
        self.assertEqual(len(report["members_read"]), 5)
        self.assertEqual(set(report["retained_inputs"]),
                         {"reader_source", "run_api", "job_api", "artifact_api"})
        for field in reader.FALSE_SCOPE:
            self.assertIs(report[field], False, field)
        rendered = json.dumps(report)
        self.assertNotIn("c001cafe", rendered)
        self.assertNotIn("memory_region_ops_read cpu", rendered)

    def test_real_main_keeps_bad_format_counts_but_refuses_completion_after_retention(self):
        cases = (mmio()[:-1] + b"\r\n", mmio()[:-1],
                 mmio().replace(b" mr ", b"\x00 mr "))
        for number, trace in enumerate(cases):
            with self.subTest(number=number):
                self.root = Path(self.directory.name) / str(number)
                self.root.mkdir()
                status, report, _ = self.invoke_main(trace=trace)
                self.assertEqual(status, 1)
                self.assertFalse(report["diagnostic_completed"])
                self.assertEqual(report["error"]["label"], "trace-related-format")
                self.assertTrue(report["original_archive_verified_unchanged"])
                self.assertEqual(report["qfprom_trace"]["counts"]["unparsed_related_lines"], 1)
                self.assertEqual(report["qfprom_trace"]["counts"]["word_read_events"], 0)
                self.assertNotIn("c001cafe", json.dumps(report))

    def test_real_main_member_conflict_fails_before_observation(self):
        status, report, _ = self.invoke_main(bad_member=True)
        self.assertEqual(status, 1)
        self.assertFalse(report["diagnostic_completed"])
        self.assertNotIn("qfprom_trace", report)
        self.assertIn(report["error"]["label"],
                      ("selected-member-size", "fixed-original-member-identity"))

    def test_real_main_final_archive_and_metadata_retention_fail_closed(self):
        def archive_change(path, _metadata):
            raw = path.read_bytes()
            path.write_bytes(raw[:-1] + bytes((raw[-1] ^ 1,)))

        def metadata_change(_path, metadata):
            target = metadata["job"]
            target.write_bytes(target.read_bytes() + b"\n")

        for number, mutation in enumerate((archive_change, metadata_change)):
            with self.subTest(number=number):
                # Separate output/input names for each real main invocation.
                self.root = Path(self.directory.name) / str(number)
                self.root.mkdir()
                status, report, _ = self.invoke_main(mutation=mutation)
                self.assertEqual(status, 1)
                self.assertFalse(report["diagnostic_completed"])
                self.assertNotIn("original_archive_verified_unchanged", report)
                self.assertIn(report["error"]["label"],
                              ("retained-archive-changed", "retained-reader-or-metadata-changed"))
                self.assertEqual(report["qfprom_trace"]["counts"]["word_read_events"], 2)

    def test_json_snapshot_and_finite_report_budget_do_not_publish_completion(self):
        for raw in (b'{"x":1,"x":2}', b'{"x":NaN}', b'{"x":Infinity}', b"[]"):
            with self.subTest(raw_identity=reader.identity(raw)), self.assertRaises(ValueError):
                reader.object_json(raw)
        target = self.root / "target"
        target.write_bytes(b"regular")
        link = self.root / "link"
        link.symlink_to(target)
        self.assertEqual(reader.snapshot(target, 7), b"regular")
        with self.assertRaises(OSError):
            reader.snapshot(link, 7)
        with self.assertRaisesRegex(ValueError, "snapshot-file"):
            reader.snapshot(target, 6)
        report = {"diagnostic_completed": True, "synthetic_padding": "x" * 10000}
        with mock.patch.object(reader, "REPORT_LIMIT", 4096), redirect_stdout(io.StringIO()):
            status = reader.write_report(self.root / "bounded", report, 0)
        saved = json.loads((self.root / "bounded/review.json").read_bytes())
        self.assertEqual(status, 1)
        self.assertFalse(saved["diagnostic_completed"])
        self.assertEqual(saved["error"]["label"], "finite-report-budget")
        self.assertNotIn("synthetic_padding", saved)
        self.assertLessEqual((self.root / "bounded/review.json").stat().st_size, 4096)
        for field in reader.FALSE_SCOPE:
            self.assertIs(saved[field], False, field)


if __name__ == "__main__":
    unittest.main()
