#!/usr/bin/env python3
"""Authored finite-parser fixtures; no original artifact, consumer import or guest.

The pinned consumer is read only as text for the exact expected_steps/source
binding. These tests do not establish the original run's observation contents.
"""
import argparse
import copy
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/native_mdss_marker_artifact_review.py"
SPEC = importlib.util.spec_from_file_location("native_mdss_marker_artifact_review", SCRIPT)
READER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(READER)
CONSUMER_RAW = None


def line(name, value, *, declared=None, prefix=""):
    return (prefix + READER.MARKER + "step=" + name + " actual=" + str(value)
            + " expected=" + str(value if declared is None else declared))


def fixture(rows=None, *, banner=True):
    rows = READER.expected_steps() if rows is None else rows
    lines = [line(name, value) for name, value in rows]
    return (("\n".join(([READER.BOOT_BANNER] if banner else []) + lines)) + "\n").encode("utf-8")


def exception_fixture(messages, *, crlf=False):
    """Authored messages through both real bounded data parsers, without a guest."""
    raw = fixture(READER.expected_steps()[:37]) + ("\n".join(messages) + "\n").encode("ascii")
    if crlf:
        raw = raw.replace(b"\n", b"\r\n")
    legacy = READER.analyze_serial(raw)
    terminal = READER.terminal_serial_tail(raw, legacy)
    before = copy.deepcopy(terminal)
    result = READER.exception_serial_tail(raw, terminal)
    if terminal != before:
        raise AssertionError("exception parser mutated the original terminal result")
    return raw, legacy, terminal, result


def authored_l3_records(serial):
    """Synthetic records only; no trace or original artifact is accessed."""
    observed = READER.observation_identity(serial)
    trace = {"bytes": 500, "sha256": "1" * 64, "line_count": 120,
             "ends_with_newline": True, "max_bytes": READER.TRACE_LIMIT}
    diagnostic = {
        "schema": READER.L3_FAILURE_SCHEMA, "reason": "unexpected_l3_index",
        "seq": 0, "cpu_request": {"line": 20, "domain": 0, "index": 1, "cpu": 7,
                                 "before": [0, 0, 0], "after": [1, 0, 0]},
        "end_exclusive": 40, "aggregate_peak_kBps": 19660800,
        "derived_request_hz": 614400000, "expected_l3_index": 1,
        "l3_write_count": 1, "l3_index_counts": [0, 0, 0, 1],
        "l3_mismatching_write_count": 1, "l3_sample_limit": 16,
        "l3_writes_sample": [{"line": 25, "index": 3, "cpu": 7}],
        "l3_samples_complete": True, "l3_omitted_write_count": 0,
        "l3_first_unexpected": {"line": 25, "index": 3, "cpu": 7},
        "trace": trace, "trace_file_limit_bytes": READER.TRACE_LIMIT,
        "target_events": 80, "line_numbering": "one-based validator splitlines ordinal",
        "diagnostic_message_max_bytes": 4096,
        "generic_writes_precede_callback_return": True,
        "sync_floor_cause_proven": False, "effective_l3_clock_verified": False,
        "qualified": False}
    shared = {
        "profile": READER.PROFILE, "guest_checks_completed": False,
        "host_hardware_forwarding": False, "qemu_source_commit": READER.QEMU_COMMIT,
        "qemu_source_tree": READER.QEMU_TREE, "qemu": dict(READER.QEMU_PIN),
        "pdc_trace_file_limit_bytes": READER.TRACE_LIMIT,
        "native_mdss_configuration": {"schema": "tb371fc-native-mdss-v1",
            "module_profile": "usb-qce-hash-bwmon-msm28-v1", "module_count": 28,
            "outer_qemu_timeout_seconds": 600},
        "qemu_fd": 3, "launch_fds": {"Image": 4, "initramfs.cpio.gz": 5,
            "consumer.dtb": 6, "round17-baseline.dtb": 7},
        "ufs_fixture_fd": 8, "usb_model_input_fd": 9}
    launch, run = copy.deepcopy(shared), copy.deepcopy(shared)
    run.update(
        error=READER.L3_FAILURE_PREFIX + json.dumps(diagnostic, sort_keys=True, separators=(",", ":")),
        guest_kernel_boot_observed=True, guest_pid1_observed=True, qemu_exit_code=0,
        observation_snapshot_identities={"serial": observed, "trace": trace},
        failure_observation_artifacts={"serial": {**observed, "qualified": False},
                                       "trace": {**trace, "qualified": False}},
        serial={**observed, "qualified": False},
        pdc_trace_artifact={**trace, "qualified": False})
    for name in ("ufs_reference", "usb_reference", "qce_native_hash", "bwmon_native", "mdss_native"):
        run[name] = {"passed": False}
    return run, launch, diagnostic


def review_authored_members(serial, run, launch, *, corrupt_serial=False):
    """Exercise actual ZIP/member/data functions with explicitly authored pins."""
    members = {"guest/serial.log": serial,
               "guest/run.json": json.dumps(run, sort_keys=True).encode("ascii"),
               "guest/launch.json": json.dumps(launch, sort_keys=True).encode("ascii")}
    pins = {name: READER.identity(raw) for name, raw in members.items()}
    if corrupt_serial:
        members["guest/serial.log"] = serial.replace(b"actual=1", b"actual=2", 1)
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, raw in members.items():
            archive.writestr(READER.PREFIX + name, raw)
    raw = output.getvalue()
    report = {"original_source_passed": False, "original_runtime_requalified": False,
              "cpu_l3_qualified": False, "physical_hardware_tested": False}
    with patch.dict(READER.MEMBER_PINS, pins, clear=True), \
            patch.dict(READER.ZIP_PIN, READER.identity(raw), clear=True):
        archive, _summary = READER.open_archive(raw)
        with archive:
            READER.review_members(archive, report)
    return report


class MarkerReviewTests(unittest.TestCase):
    def test_fixed_expected_source_copy_and_independent_landmarks(self):
        bound = READER.consumer_source_binding(CONSUMER_RAW, SCRIPT.read_bytes())
        self.assertTrue(bound["expected_function_exact_copy"])
        self.assertFalse(bound["consumer_imported_or_executed"])
        rows = READER.expected_steps()
        self.assertEqual(len(rows), 184)
        self.assertEqual(rows[:15], [
            ("pid1", 1), ("uname", 0), ("kernel-release", 1), ("aarch64", 1),
            ("qemu-profile", 1), ("qemu-model", 1), ("mm-node-name", 1),
            ("mm-compatible", 1), ("ktz-module-open", 1), ("ktz-module-load", 0),
            ("ktz5-bound", 1), ("ktz11-bound", 1), ("i2c-open", 1),
            ("mm-driver-unbound", 0), ("mm-power-supply-absent", 0)])
        self.assertEqual(rows[63:75], [
            ("ktz-register-read", 2), ("ktz-register-value", 0),
            ("ktz-register-read", 2), ("ktz-register-value", 150),
            ("ktz-register-read", 2), ("ktz-register-value", 127)] * 2)
        self.assertEqual([rows[index] for index in (75, 90, 105, 120, 135, 150)],
                         [("ktz-request", value) for value in (0, 1, 512, 1027, 2047, 128)])
        self.assertEqual(rows[-5:], [("mm-still-unknown", -6), ("mm-batid-command", 1),
                                    ("mm-batid-read", 2), ("mm-batid-unknown", 0), ("complete", 0)])
        with self.assertRaisesRegex(ValueError, "^consumer-source-identity$"):
            READER.consumer_source_binding(CONSUMER_RAW + b"\n", SCRIPT.read_bytes())
        changed = SCRIPT.read_bytes().replace(b'("ktz-max", 2047)', b'("ktz-max", 2046)', 1)
        self.assertNotEqual(changed, SCRIPT.read_bytes())
        with self.assertRaisesRegex(ValueError, "^expected-steps-exact-source-copy$"):
            READER.consumer_source_binding(CONSUMER_RAW, changed)

    def test_timestamp_crlf_arbitrary_prefix_and_original_integer_semantics(self):
        lines = []
        prefixes = ("", "[   12.345678] ", "<6>[12.345678] ", "fixture-private-prefix ")
        for index, (name, value) in enumerate(READER.expected_steps()):
            item = line(name, value, prefix=prefixes[index % len(prefixes)])
            if index == 0:
                item = item.replace("actual=1 expected=1", "actual=\u0661 expected=0001")
            elif index == 1:
                item = item.replace("actual=0 expected=0", "actual=-0 expected=000")
            lines.append(item)
            if index == 5:
                lines += ["[12.400000] TB371FC_NATIVE_MDSS_V1 arbitrary-fixture",
                          "[12.400001] TB371FC_NATIVE_QCE_BWMON_V1 not-qualified"]
        raw = ("\r\n".join([READER.BOOT_BANNER, *lines]) + "\r\n").encode("utf-8")
        result = READER.analyze_serial(raw)
        self.assertIsNone(result["source_first_rejection"])
        self.assertTrue(result["sequence_equal"])
        self.assertEqual(result["comparison_by_record_index"], ["equal"] * 184)
        self.assertEqual(result["counts"]["fullmatch"], 184)
        self.assertEqual(result["counts"]["noncanonical_integer_literals"], 2)
        self.assertEqual(result["counts"]["complete_name"], 1)
        self.assertGreater(result["prefix_counts"]["bare"], 0)
        self.assertGreater(result["prefix_counts"]["printk_timestamp"], 0)
        self.assertGreater(result["prefix_counts"]["other_prefix"], 0)
        self.assertEqual(result["other_marker_spans"]["TB371FC_NATIVE_MDSS_V1 "]["count"], 1)
        self.assertFalse(result["guest_or_runtime_requalified"])
        self.assertNotIn("fixture-private-prefix", json.dumps(result))
        self.assertNotIn("arbitrary-fixture", json.dumps(result))
        self.assertEqual(result["original_serial_identity"], READER.observation_identity(raw))

    def test_missing_duplicate_reordered_and_equal_but_wrong_value(self):
        original = READER.expected_steps()
        variants = []
        missing = original[:6] + original[7:]
        variants.append(("missing", missing, 6, 183))
        duplicate = original[:7] + [original[6]] + original[7:]
        variants.append(("duplicate", duplicate, 7, 185))
        reordered = list(original)
        reordered[6:8] = list(reversed(reordered[6:8]))
        variants.append(("reordered", reordered, 6, 184))
        different = list(original)
        different[166] = (different[166][0], 999)
        variants.append(("equal-values-wrong-sequence-value", different, 166, 184))
        for label, rows, first, count in variants:
            with self.subTest(label=label):
                result = READER.analyze_serial(fixture(rows))
                self.assertEqual(result["source_first_rejection"]["kind"], "sequence-mismatch")
                self.assertEqual(result["first_positional_difference"], first)
                self.assertEqual(result["counts"]["selected"], count)
                self.assertEqual(len(result["observed"]), count)
                self.assertTrue(result["sequence_check_reached"])
                self.assertFalse(result["kernel_fault_check_reached"])
                self.assertFalse(result["sequence_equal"])
                self.assertEqual(result["source_first_rejection"]["message_identity"],
                                 READER.identity(READER.SEQUENCE_ERROR.encode("ascii")))
                context = result["first_difference_lf_context"]
                self.assertLessEqual(len(context), 5)
                self.assertTrue(context)
                for row in context:
                    self.assertNotIn("text", row)
                    self.assertEqual(len(row["sha256"]), 64)

    def test_first_rejection_precedence_and_fullmatch_boundaries(self):
        lines = fixture().decode("utf-8").splitlines()
        lines[1] = line("wrong-name", 1)
        lines[11] = line("ktz5-bound", 0, declared=1)
        lines[12] = READER.MARKER + "FAIL"
        result = READER.analyze_serial(("\n".join(lines) + "\n").encode())
        self.assertEqual(result["first_positional_difference"], 0)
        self.assertEqual(result["source_first_rejection"]["kind"], "actual-expected-mismatch")
        self.assertEqual(result["source_first_rejection"]["record_index"], 10)
        self.assertEqual(result["counts"]["fail_literal"], 1)
        self.assertEqual(result["parsed_equal_prefix_before_immediate_rejection"], 10)
        self.assertFalse(result["sequence_check_reached"])
        for tail in ("FAIL", "step=pid1 actual=1 expected=1 ",
                     "step=pid1 actual=1 expected=1 " + READER.MARKER + "FAIL"):
            with self.subTest(tail=tail):
                raw = (READER.BOOT_BANNER + "\n" + READER.MARKER + tail + "\n").encode()
                got = READER.analyze_serial(raw)
                self.assertEqual(got["source_first_rejection"]["kind"], "malformed")
                self.assertEqual(got["source_first_rejection"]["record_index"], 0)
                if READER.MARKER in tail:
                    self.assertEqual(got["counts"]["multiple_marker_segments"], 1)
        without_banner = READER.analyze_serial((READER.MARKER + "FAIL\n").encode())
        self.assertEqual(without_banner["source_first_rejection"]["kind"], "boot-banner-missing")
        self.assertFalse(without_banner["sequence_check_reached"])
        self.assertEqual(READER.analyze_serial(fixture() + b"Kernel panic\n")[
            "source_first_rejection"]["kind"], "kernel-fault")
        self.assertEqual(READER.analyze_serial(fixture(READER.expected_steps()[:-1]) + b"Kernel panic\n")[
            "source_first_rejection"]["kind"], "sequence-mismatch")

    def test_splitlines_separators_strict_utf8_and_original_physical_bytes(self):
        rows = READER.expected_steps()
        raw_first = (line(*rows[0]) + "\v" + line(*rows[1]) + "\u2028"
                     + line(*rows[2]) + "\r" + line(*rows[3]) + "\n").encode()
        raw = (READER.BOOT_BANNER.encode() + b"\n" + raw_first
               + b"authored-prefix " + ("\n".join(line(*row) for row in rows[4:]) + "\n").encode())
        result = READER.analyze_serial(raw)
        self.assertIsNone(result["source_first_rejection"])
        self.assertTrue(result["valid_utf8"])
        self.assertEqual([row["lf_line"] for row in result["observed"][:4]], [2] * 4)
        self.assertEqual([row["splitlines_line"] for row in result["observed"][:4]], [2, 3, 4, 5])
        self.assertTrue(all(row["physical_line"] == READER.identity(raw_first)
                            for row in result["observed"][:4]))
        first_segment = line(*rows[0]).encode()
        self.assertEqual(result["observed"][0]["parser_segment"], READER.identity(first_segment))
        self.assertEqual(result["observed"][4]["prefix_kind"], "other_prefix")
        for invalid in (b"\xff" + raw, raw.replace(b"step=qemu-profile", b"\xffstep=qemu-profile", 1),
                        raw + b"\xff"):
            with self.subTest(position=invalid.find(b"\xff")):
                with self.assertRaises(UnicodeDecodeError):
                    READER.analyze_serial(invalid)

    def test_review_budgets_do_not_mislabel_source_grammar_or_emit_raw(self):
        cases = (
            (READER.MARKER + "step=" + "a" * 97 + " actual=1 expected=1", "legacy-marker-scalar-budget"),
            (READER.MARKER + "step=x actual=" + "1" * 129 + " expected=1", "legacy-marker-scalar-budget"),
            ("x" * READER.SELECTED_LINE_LIMIT + line("pid1", 1), "legacy-marker-line-budget"),
        )
        for item, label in cases:
            with self.subTest(label=label):
                with self.assertRaisesRegex(ValueError, "^" + label + "$"):
                    READER.analyze_serial((READER.BOOT_BANNER + "\n" + item + "\n").encode())
        with self.assertRaisesRegex(ValueError, "^legacy-marker-record-budget$"):
            READER.analyze_serial(fixture([("pid1", 1)] * (READER.SELECTED_RECORD_LIMIT + 1)))
        report = {"schema": READER.SCHEMA, "diagnostic_completed": True,
                  "legacy184": READER.analyze_serial(fixture())}
        encoded, reduced = READER.bounded_report(report)
        self.assertFalse(reduced)
        self.assertLessEqual(len(encoded), READER.REPORT_LIMIT)
        private_token = "fixture-unemitted-token"
        report["authored_excess"] = private_token * READER.REPORT_LIMIT
        encoded, reduced = READER.bounded_report(report)
        self.assertTrue(reduced)
        value = json.loads(encoded)
        self.assertIs(value["diagnostic_completed"], False)
        self.assertEqual(value["error"]["label"], "finite-report-budget")
        self.assertNotIn(private_token, encoded.decode())
        self.assertLessEqual(len(encoded), READER.REPORT_LIMIT)

    def test_original_retention_bindings_and_read_only_trace_declarations(self):
        serial = fixture()
        observed = READER.observation_identity(serial)
        trace = {"bytes": 123, "sha256": "0" * 64, "line_count": 2,
                 "ends_with_newline": True, "max_bytes": READER.TRACE_LIMIT}
        record = {"observation_snapshot_identities": {"serial": observed, "trace": trace},
                  "failure_observation_artifacts": {
                      "serial": {**observed, "qualified": False}, "trace": {**trace, "qualified": False}},
                  "serial": {**observed, "qualified": False},
                  "pdc_trace_artifact": {**trace, "qualified": False}}
        result = READER.original_observations(record, serial)
        self.assertTrue(result["serial"]["attempted_snapshot_matches"])
        self.assertFalse(result["trace"]["member_read"])
        self.assertFalse(result["trace"]["bytes_independently_verified"])
        for mutation in ("serial-alias", "snapshot", "qualified"):
            changed = copy.deepcopy(record)
            if mutation == "serial-alias":
                changed["serial"]["sha256"] = "1" * 64
            elif mutation == "snapshot":
                changed["observation_snapshot_identities"]["serial"]["bytes"] += 1
            else:
                changed["failure_observation_artifacts"]["serial"]["qualified"] = True
            with self.subTest(mutation=mutation):
                with self.assertRaises(ValueError):
                    READER.original_observations(changed, serial)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "owned.txt"
            path.write_bytes(b"first\n")
            captured = READER.file_snapshot(path, 64)
            self.assertEqual(READER.file_snapshot(path, 64), captured)
            replacement = Path(directory) / "replacement.txt"
            replacement.write_bytes(b"first\n")
            replacement.replace(path)
            self.assertNotEqual(READER.file_snapshot(path, 64), captured)
            path.write_bytes(b"second\n")
            self.assertNotEqual(READER.file_snapshot(path, 64), captured)

    def test_metadata_and_boolean_types_bind_the_fixed_failed_source(self):
        run = {"id": READER.SOURCE_RUN, "head_sha": READER.SOURCE_HEAD,
               "head_branch": READER.SOURCE_BRANCH, "run_attempt": 1, "event": "push",
               "status": "completed", "conclusion": "failure",
               "path": ".github/workflows/cpufreq-artifact-runtime.yml",
               "repository": {"full_name": READER.REPOSITORY, "id": READER.REPOSITORY_ID},
               "head_commit": {"id": READER.SOURCE_HEAD, "tree_id": READER.SOURCE_TREE}}
        artifact = {"id": READER.ARTIFACT_ID, "name": READER.ARTIFACT_NAME, "expired": False,
                    "size_in_bytes": READER.ZIP_PIN["bytes"], "digest": "sha256:" + READER.ZIP_PIN["sha256"],
                    "workflow_run": {"id": READER.SOURCE_RUN, "head_sha": READER.SOURCE_HEAD,
                                     "head_branch": READER.SOURCE_BRANCH,
                                     "repository_id": READER.REPOSITORY_ID,
                                     "head_repository_id": READER.REPOSITORY_ID}}
        job = {"id": READER.SOURCE_JOB, "run_id": READER.SOURCE_RUN,
               "head_sha": READER.SOURCE_HEAD, "status": "completed",
               "conclusion": "failure", "name": "pinned-cpufreq-runtime"}
        self.assertEqual(READER.api_binding(run, artifact, job)["original_conclusion"], "failure")
        for field, wrong in (("run_attempt", True), ("head_sha", "0" * 40),
                             ("conclusion", "success"), ("event", "workflow_dispatch")):
            with self.subTest(field=field):
                changed = copy.deepcopy(run)
                changed[field] = wrong
                with self.assertRaises(ValueError):
                    READER.api_binding(changed, artifact, job)
        wrong_artifact = copy.deepcopy(artifact)
        wrong_artifact["workflow_run"]["repository_id"] += 1
        with self.assertRaises(ValueError):
            READER.api_binding(run, wrong_artifact, job)
        self.assertEqual(READER.finite_flags({"passed": False})["passed"],
                         {"present": True, "value": False})
        self.assertEqual(READER.finite_flags({})["passed"], {"present": False})
        with self.assertRaisesRegex(ValueError, "^original-flag-type$"):
            READER.finite_flags({"passed": 0})
        self.assertEqual(READER.object_json(b'{"passed":false}'), {"passed": False})
        for invalid in (b'{"passed":true,"passed":false}', b'{"number":NaN}'):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    READER.object_json(invalid)


    def test_terminal_tail_preserves_the_37_of_184_rejection_and_typed_exit(self):
        # Authored LF geometry matches the boundary of interest, not original bytes.
        prefix = b"authored background\n" * 1751 + fixture(READER.expected_steps()[:37])
        tail = b"unclassified authored tail\n" * 69 + b"[ 123.456789] reboot: Power down\r\n"
        raw = prefix + tail
        legacy = READER.analyze_serial(raw)
        before = copy.deepcopy(legacy)
        result = READER.terminal_serial_tail(raw, legacy)
        self.assertEqual(legacy, before)
        self.assertEqual(legacy["counts"]["selected"], 37)
        self.assertEqual(legacy["comparison_by_record_index"], ["equal"] * 37 + ["missing-observed"] * 147)
        self.assertEqual(legacy["source_first_rejection"]["kind"], "sequence-mismatch")
        self.assertEqual(legacy["observed"][-1]["record_index"], 36)
        self.assertEqual(legacy["observed"][-1]["step"], "mm-unknown-register")
        self.assertEqual(legacy["observed"][-1]["actual"], 30)
        self.assertEqual(result["last_legacy_marker_lf_line"], 1789)
        self.assertEqual((result["window_first_lf_line"], result["window_last_lf_line"]), (1790, 1859))
        self.assertEqual(result["selected_line_count"], 70)
        self.assertEqual(result["omitted_earlier_lines_after_anchor"], 0)
        self.assertTrue(result["all_post_anchor_lines_in_window"])
        self.assertEqual(result["counts"]["power_down_message"], 1)
        self.assertEqual(result["counts"]["unknown"], 69)
        self.assertEqual(result["serial_identity"], READER.observation_identity(raw))
        final = result["lines"][-1]
        self.assertEqual(final["lf_line"], 1859)
        self.assertEqual({key: final[key] for key in ("bytes", "sha256")},
                         READER.identity(b"[ 123.456789] reboot: Power down\r\n"))
        self.assertFalse(result["qemu_exit_implies_guest_success"])
        self.assertFalse(result["flush_completion_proven"])
        self.assertFalse(result["uart_delivery_complete_proven"])
        self.assertEqual(READER.finite_flags({"qemu_exit_code": 0})["qemu_exit_code"],
                         {"present": True, "value": 0})
        self.assertEqual(READER.finite_flags({})["qemu_exit_code"], {"present": False})
        for wrong in (False, None, "0", 2**31, -(2**31) - 1):
            with self.subTest(exit_code=wrong):
                with self.assertRaisesRegex(ValueError, "^original-exit-type$"):
                    READER.finite_flags({"qemu_exit_code": wrong})

    def test_terminal_exact_primary_formats_have_no_raw_names_addresses_or_causes(self):
        cases = [
            ("reboot: Power down", "power_down_message"),
            ("reboot: System halted", "system_halted_message"),
            ("reboot: Power off not available: System halted instead", "poweroff_fallback_halt_message"),
            ("reboot: Restarting system", "restart_message"),
            ("reboot: Restarting system with command 'PRIVATE-COMMAND'", "restart_command_message"),
            ("Kernel panic - not syncing: PRIVATE-CAUSE", "kernel_panic_message"),
            ("---[ end Kernel panic - not syncing: PRIVATE-CAUSE ]---", "kernel_panic_end_message"),
            ("kernel BUG at /private/fixture.c:123!", "kernel_bug_message"),
            ("Kernel BUG at private_symbol+0x4/0x8 [verbose debug info unavailable]", "kernel_bug_symbol_message"),
            ("Internal error: Oops: 0000000086000004 [#1] PREEMPT SMP", "internal_error_message"),
            ("private-worker invoked oom-killer: gfp_mask=0x100cca(GFP_HIGHUSER_MOVABLE), order=0, oom_score_adj=-1000",
             "oom_invoked_message"),
            ("Out of memory: Killed process 7 (private-worker) total-vm:16kB, anon-rss:4kB, file-rss:0kB, shmem-rss:0kB, UID:0 pgtables:4kB oom_score_adj:0",
             "oom_killed_message"),
            ("Out of memory and no killable processes...", "oom_no_killable_message"),
            ("printk: legacy console [ttyMSM0] enabled", "console_enabled_message"),
            ("printk: legacy bootconsole [qcom_geni0] disabled", "console_disabled_message"),
            ("printk: Suspending console(s) (use no_console_suspend to debug)", "console_suspend_message"),
            ("** 4294967296 printk messages dropped **", "printk_dropped_message"),
            ("geni_i2c a84000.i2c: NACK: slv unresponsive, check its power/reset-ln", "geni_nack_message"),
            ("geni_i2c a84000.i2c: I2C TXN timed out", "geni_timeout_message"),
            ("geni_i2c a84000.i2c: Unknown I2C err GP_IRQ0", "geni_gp0_message"),
            ("geni_i2c a84000.i2c: Bus proto err, noisy/unexpected start/stop", "geni_bus_protocol_message"),
            ("geni_i2c a84000.i2c: Bus arbitration lost, clock line undriveable", "geni_arbitration_lost_message"),
            ("geni_i2c a84000.i2c: Cmd overrun, check GENI cmd-state machine", "geni_command_overrun_message"),
            ("geni_i2c a84000.i2c: Illegal cmd, check GENI cmd-state machine", "geni_illegal_command_message"),
            ("geni_i2c a84000.i2c: Timeout abort_m_cmd", "geni_abort_timeout_message"),
            ("geni_i2c a84000.i2c: Timeout resetting RX_FSM", "geni_rx_reset_timeout_message"),
            ("geni_i2c a84000.i2c: Timeout resetting TX_FSM", "geni_tx_reset_timeout_message"),
            ("geni_i2c a84000.i2c: DMA txn failed:1", "geni_dma_failed_message"),
            ("geni_i2c a84000.i2c: GPI transfer failed: -5", "geni_gpi_failed_message"),
            ("geni_i2c a84000.i2c: error turning SE resources:-12", "geni_resource_error_message"),
        ]
        prefixes = ("", "[   12.345678] ", "<3>[12.345679] ")
        tail = b"".join((prefixes[index % 3] + message + "\r\n").encode("ascii")
                        for index, (message, _) in enumerate(cases))
        raw = fixture(READER.expected_steps()[:37]) + tail
        result = READER.terminal_serial_tail(raw, READER.analyze_serial(raw))
        self.assertTrue(result["bounded_window_processed"])
        self.assertEqual([row["event"] for row in result["lines"]], [event for _, event in cases])
        self.assertEqual(result["counts"]["unknown"], 0)
        self.assertTrue(all(result["counts"][event] == 1 for _, event in cases))
        drop = next(row for row in result["lines"] if row["event"] == "printk_dropped_message")
        self.assertEqual(drop["numeric"], {"count": 4294967296})
        resource = result["lines"][-1]
        self.assertEqual(resource["numeric"], {"code": -12})
        encoded = json.dumps(result)
        for private in ("PRIVATE-CAUSE", "PRIVATE-COMMAND", "/private/fixture.c", "private_symbol",
                        "private-worker", "geni_i2c a84000.i2c", "ttyMSM0", "qcom_geni0"):
            self.assertNotIn(private, encoded)
        for field in ("raw_lines_emitted", "message_origin_authenticated", "formats_exhaustive",
                      "absence_excludes_issue", "hardware_or_transport_cause_proven",
                      "guest_or_runtime_requalified", "ioctl_return_observed",
                      "protocol_write_return_observed"):
            self.assertIs(result[field], False)
        original_lines = tail.splitlines(keepends=True)
        for row, source in zip(result["lines"], original_lines):
            self.assertEqual({key: row[key] for key in ("bytes", "sha256")}, READER.identity(source))

    def test_terminal_near_matches_controls_and_incomplete_fragment_remain_unknown(self):
        lines = [
            b"ordinary text mentions reboot: Power down\n",
            b"Power down\n", b"reboot: Power down extra\n", b"Kernel panic\n",
            b"a message mentions Kernel panic - not syncing: PRIVATE-CAUSE\n",
            b"geni_i2c PRIVATE.i2c: Timeout abort_m_cmd\n",
            b"geni_i2c a84000.i2c: Timeout abort_m_cmd extra\n",
            b"** 18446744073709551616 printk messages dropped **\n",
            b"geni_i2c a84000.i2c: error turning SE resources:2147483648\n",
            b"reboot: Power\r down\n", b"reboot: Power down\r\r\n",
            b"reboot: Power down\x00\n", "private Unicode \u2603\n".encode("utf-8"),
            b"[12.345678] reboot: Power down",
        ]
        raw = fixture(READER.expected_steps()[:37]) + b"".join(lines)
        legacy = READER.analyze_serial(raw)
        result = READER.terminal_serial_tail(raw, legacy)
        self.assertEqual(result["counts"]["unknown"], len(lines))
        self.assertEqual(sum(result["counts"].values()), len(lines))
        self.assertEqual(result["non_ascii_or_control_line_count"], 4)
        self.assertEqual(result["unterminated_fragment_count"], 1)
        self.assertFalse(result["bounded_window_processed"])
        self.assertEqual(result["lines"][-1]["status"], "unterminated-final-fragment")
        self.assertEqual({key: result["lines"][-1][key] for key in ("bytes", "sha256")},
                         READER.identity(lines[-1]))
        self.assertEqual(legacy["source_first_rejection"]["kind"], "sequence-mismatch")
        self.assertFalse(result["absence_excludes_issue"])
        self.assertNotIn("PRIVATE-CAUSE", json.dumps(result))

    def test_terminal_window_and_line_budgets_preserve_unknown_and_old_report(self):
        base = fixture(READER.expected_steps()[:37])
        raw = base + b"reboot: Power down\n" + b"ordinary unclassified tail\n" * READER.TERMINAL_TAIL_LINES
        legacy = READER.analyze_serial(raw)
        result = READER.terminal_serial_tail(raw, legacy)
        self.assertEqual(result["selected_line_count"], 128)
        self.assertEqual(result["available_lines_after_anchor"], 129)
        self.assertEqual(result["omitted_earlier_lines_after_anchor"], 1)
        self.assertFalse(result["all_post_anchor_lines_in_window"])
        self.assertEqual(result["counts"]["power_down_message"], 0)
        self.assertEqual(result["counts"]["unknown"], 128)
        self.assertFalse(result["absence_excludes_issue"])
        long_line = b"Kernel panic - not syncing: " + b"private" * 80 + b"\n"
        self.assertGreater(len(long_line), READER.TERMINAL_LINE_BYTES)
        long_raw = base + long_line
        oversized = READER.terminal_serial_tail(long_raw, READER.analyze_serial(long_raw))
        self.assertEqual(oversized["oversized_line_count"], 1)
        self.assertEqual(oversized["counts"]["kernel_panic_message"], 0)
        self.assertEqual(oversized["counts"]["unknown"], 1)
        self.assertEqual(oversized["lines"][0]["status"], "line-byte-budget")
        self.assertFalse(oversized["bounded_window_processed"])
        empty = READER.terminal_serial_tail(base, READER.analyze_serial(base))
        self.assertEqual(empty["selected_line_count"], 0)
        self.assertIsNone(empty["window_first_lf_line"])
        self.assertFalse(empty["absence_excludes_issue"])
        self.assertFalse(empty["guest_or_runtime_requalified"])
        with self.assertRaisesRegex(ValueError, "^terminal-serial-identity$"):
            READER.terminal_serial_tail(raw + b"\n", legacy)
        with self.assertRaisesRegex(ValueError, "^terminal-serial-budget$"):
            READER.terminal_serial_tail(b"x" * (READER.SERIAL_REVIEW_LIMIT + 1), legacy)
        report = {"schema": READER.SCHEMA, "diagnostic_completed": True,
                  "legacy184": legacy, "terminal_serial": result,
                  "original_flags": {"run": READER.finite_flags({"qemu_exit_code": 0, "passed": False})}}
        encoded, reduced = READER.bounded_report(report)
        self.assertFalse(reduced)
        self.assertLessEqual(len(encoded), READER.REPORT_LIMIT)
        emitted = json.loads(encoded)
        self.assertEqual(emitted["legacy184"]["source_first_rejection"], legacy["source_first_rejection"])
        self.assertEqual(emitted["legacy184"]["counts"]["selected"], 37)
        self.assertIs(emitted["original_flags"]["run"]["passed"]["value"], False)
        self.assertNotIn("ordinary unclassified tail", encoded.decode("ascii"))


    def test_exception_fixed_fields_symbolic_locations_and_panic_preserve_original_failure(self):
        messages = [
            "Internal error: Oops: 0000000096000005 [#1] PREEMPT SMP",
            "Mem abort info:", "  ESR = 0x0000000096000005",
            "  EC = 0x25: DABT (current EL), IL = 32 bits",
            "  SET = 0, FnV = 0", "  EA = 0, S1PTW = 0",
            "  FSC = 0x05: level 1 translation fault", "Data abort info:",
            "  ISV = 0, ISS = 0x00000005, ISS2 = 0x00000000",
            "  CM = 0, WnR = 0, TnD = 0, TagAccess = 0",
            "  GCS = 0, Overlay = 0, DirtyBit = 0, Xs = 0",
            "pc : authored_probe.isra.0+0x0/0x40",
            "lr : __authored_return+0x8/0x20 [private_fixture_module " + "a" * 40 + "]",
            "Call trace:", " authored_probe.isra.0+0x4/0x40",
            " __authored_return+0x20/0x20 [private_fixture_module " + "b" * 40 + "]",
            "Kernel panic - not syncing: Attempted to kill init! exitcode=0x0000000b",
        ]
        raw, legacy, terminal, result = exception_fixture(
            ["<1>[   42.123456] " + item for item in messages], crlf=True)
        self.assertEqual(legacy["counts"]["selected"], 37)
        self.assertEqual(legacy["comparison_by_record_index"].count("missing-observed"), 147)
        self.assertEqual(legacy["source_first_rejection"]["kind"], "sequence-mismatch")
        self.assertEqual(terminal["counts"]["internal_error_message"], 1)
        self.assertEqual(terminal["counts"]["kernel_panic_message"], 1)
        self.assertEqual(result["serial_identity"], READER.observation_identity(raw))
        self.assertEqual(result["window_first_lf_line"], 39)
        self.assertEqual(result["window_last_lf_line"], 38 + len(messages))
        self.assertEqual(result["counts"]["unknown_lines"], 0)
        memory = result["mem_abort_sections"][0]
        self.assertEqual(memory["status"], "fixed-fields-consistent")
        self.assertEqual(memory["observed_ec_enum"], "data-abort-current-el")
        self.assertEqual(memory["observed_fields"]["esr_hex"], "0x0000000096000005")
        self.assertEqual(memory["esr_derived_fields"],
                         {"ec": 37, "il_bits": 32, "set": 0, "fnv": 0, "ea": 0,
                          "s1ptw": 0, "fsc": 5, "cm": 0, "wnr": 0})
        self.assertEqual(memory["missing_fields"], [])
        self.assertEqual(memory["esr_field_mismatches"], [])
        self.assertFalse(memory["independently_authenticated"])
        internal = next(item["fields"] for item in result["details"] if item["kind"] == "internal-error")
        self.assertEqual(internal, {"reason_enum": "oops", "error_code_hex": "0x0000000096000005",
                                    "oops_number": 1, "error_code_interpreted_as_esr": False})
        symbols = [item["fields"] for item in result["details"]
                   if item["kind"] in ("symbolic-location", "call-trace-frame")]
        self.assertEqual([item["symbol"] for item in symbols],
                         ["authored_probe.isra.0", "__authored_return",
                          "authored_probe.isra.0", "__authored_return"])
        self.assertTrue(all(item["source_unverified"] for item in symbols))
        self.assertEqual(symbols[0]["relative_offset_hex"], "0x0")
        self.assertEqual(symbols[-1]["relative_offset_hex"], symbols[-1]["symbol_size_hex"])
        panic = result["details"][-1]["fields"]
        self.assertEqual(panic, {"phase": "begin", "cause_enum": "attempted-to-kill-init", "exitcode": 11})
        physical = raw.splitlines(keepends=True)
        for item in result["details"]:
            with self.subTest(lf_line=item["lf_line"]):
                self.assertEqual(READER.pair(item), READER.identity(physical[item["lf_line"] - 1]))
        report = {"legacy184": legacy, "terminal_serial": terminal, "exception_details": result}
        encoded, reduced = READER.bounded_report(report)
        self.assertFalse(reduced)
        self.assertLessEqual(len(encoded), READER.REPORT_LIMIT)
        self.assertNotIn("private_fixture_module", encoded.decode())
        self.assertNotIn("a" * 40, encoded.decode())
        self.assertNotIn("b" * 40, encoded.decode())
        self.assertFalse(result["internal_error_code_is_esr"])
        self.assertFalse(result["symbols_source_verified"])
        self.assertFalse(result["guest_or_runtime_requalified"])

    def test_exception_unknown_contexts_privacy_and_near_matches_never_become_addresses(self):
        private = "fixture-private-name"
        address = "ffffffc012345678"
        messages = [
            "  ESR = 0x0000000096000005",
            "pc : " + address, "lr : 0x" + address,
            "sp : " + address, "x0 : " + address, "CPU: 7 PID: 1 Comm: " + private,
            "pc : /private/" + private + "+0x1/0x2",
            "pc : deadbeef+0x1/0x2", "lr : invalid_size+0x3/0x2",
            "pc : invalid_zero+0x0/0x0",
            "ordinary text Internal error: Oops: 0000000096000005 [#1] SMP",
            "Call trace:", " " + address + "+0x1/0x2",
            " unframed_symbol+0x1/0x2",
            "Internal error: /private/" + private + ": 0000000000000042 [#2] SMP",
            "Kernel panic - not syncing: " + private + " at 0x" + address,
            "Kernel panic - not syncing: Attempted to kill init! exitcode=0x123456789",
            "Kernel panic - not syncing: Oops: Fatal exception in interrupt",
            "---[ end Kernel panic - not syncing: Asynchronous SError Interrupt ]---",
            "Mem abort info:", "unrelated " + private,
            "  ESR = 0x0000000096000005",
            "Call trace:", " __valid_symbol+0x1/0x2 [" + private + " " + "c" * 40 + "]",
        ]
        raw, legacy, terminal, result = exception_fixture(messages)
        symbols = [item for item in result["details"]
                   if item["kind"] in ("symbolic-location", "call-trace-frame")]
        self.assertEqual(len(symbols), 1)
        self.assertEqual(symbols[0]["fields"]["symbol"], "__valid_symbol")
        self.assertEqual(result["mem_abort_sections"][0]["observed_fields"], {})
        self.assertEqual(result["mem_abort_sections"][0]["status"], "unknown")
        internal = next(item["fields"] for item in result["details"] if item["kind"] == "internal-error")
        self.assertEqual(internal["reason_enum"], "unknown")
        self.assertEqual(internal["error_code_hex"], "0x0000000000000042")
        self.assertFalse(internal["error_code_interpreted_as_esr"])
        panics = [item["fields"] for item in result["details"] if item["kind"] == "panic-message"]
        self.assertEqual([item["cause_enum"] for item in panics],
                         ["unknown", "unknown", "fatal-exception-in-interrupt", "asynchronous-serror"])
        self.assertNotIn("exitcode", panics[1])
        self.assertEqual(panics[2]["reason_enum"], "oops")
        self.assertEqual(panics[-1]["phase"], "end")
        encoded = json.dumps(result, sort_keys=True)
        for forbidden in (private, address, "/private/", "unframed_symbol", "deadbeef", "c" * 40,
                          "Comm:", "x0 :", "sp :", "DABT"):
            self.assertNotIn(forbidden, encoded)
        self.assertFalse(result["absence_excludes_issue"])
        self.assertFalse(result["call_stack_complete_proven"])
        self.assertFalse(result["hardware_or_transport_cause_proven"])
        self.assertFalse(result["absolute_addresses_registers_comm_paths_or_raw_text_emitted"])
        changed = copy.deepcopy(terminal)
        changed["lines"][0]["sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "^exception-tail-line-identity$"):
            READER.exception_serial_tail(raw, changed)
        with self.assertRaisesRegex(ValueError, "^exception-serial-identity$"):
            READER.exception_serial_tail(raw + b"\n", terminal)
        changed = copy.deepcopy(terminal)
        changed["window_first_lf_line"] += 1
        with self.assertRaisesRegex(ValueError, "^exception-same-tail-window$"):
            READER.exception_serial_tail(raw, changed)

    def test_exception_mem_abort_missing_duplicate_or_conflicting_fields_remain_unknown(self):
        complete = [
            "Mem abort info:", "  ESR = 0x0000000096000005",
            "  EC = 0x25: DABT (current EL), IL = 32 bits",
            "  SET = 0, FnV = 0", "  EA = 0, S1PTW = 0",
            "  FSC = 0x05: level 1 translation fault", "Data abort info:",
            "  ISV = 0, ISS = 0x00000005, ISS2 = 0x00000000",
            "  CM = 0, WnR = 0, TnD = 0, TagAccess = 0",
        ]
        cases = {
            "missing-esr": complete[:1] + complete[2:],
            "duplicate-esr": complete[:2] + complete[1:],
            "conflicting-esr": complete[:2] + ["  ESR = 0x0000000096000045"] + complete[2:],
            "conflicting-ec": [item.replace("0x25:", "0x21:") for item in complete],
            "conflicting-il": [item.replace("IL = 32", "IL = 16") for item in complete],
            "conflicting-fsc": [item.replace("FSC = 0x05", "FSC = 0x04") for item in complete],
            "conflicting-wnr": [item.replace("WnR = 0", "WnR = 1") for item in complete],
            "duplicate-data-header": complete[:7] + ["Data abort info:"] + complete[7:],
            "interrupted": complete[:2] + ["ordinary unrelated line"] + complete[2:],
            "out-of-range-ec": [item.replace("0x25:", "0x40:") for item in complete],
        }
        for label, messages in cases.items():
            with self.subTest(label=label):
                _, legacy, _, result = exception_fixture(messages)
                section = result["mem_abort_sections"][0]
                self.assertEqual(section["status"], "unknown")
                self.assertFalse(section["independently_authenticated"])
                self.assertFalse(result["guest_or_runtime_requalified"])
                self.assertEqual(legacy["counts"]["selected"], 37)
                if label in ("duplicate-esr", "conflicting-esr"):
                    self.assertEqual(section["duplicate_fields"], ["esr_hex"])
                    self.assertEqual(section["observed_fields"]["esr_hex"], "0x0000000096000005")
                if label == "conflicting-ec":
                    self.assertIn("ec", section["esr_field_mismatches"])
                if label == "conflicting-wnr":
                    self.assertIn("wnr", section["esr_field_mismatches"])
                if label in ("missing-esr", "interrupted", "out-of-range-ec"):
                    self.assertTrue(section["missing_fields"])
        _, _, _, without_header = exception_fixture(complete[1:])
        self.assertEqual(without_header["mem_abort_sections"], [])
        self.assertEqual(without_header["details"], [])
        # A later complete section never fills the earlier section's missing fields.
        _, _, _, separate = exception_fixture(["Mem abort info:", "  ESR = 0x0000000096000005"]
                                               + complete)
        self.assertEqual([group["status"] for group in separate["mem_abort_sections"]],
                         ["unknown", "fixed-fields-consistent"])
        self.assertNotIn("ec", separate["mem_abort_sections"][0]["observed_fields"])

    def test_exception_group_frame_detail_and_same_tail_limits_are_explicit(self):
        frames = ["Call trace:"] + [" authored_frame_%d+0x4/0x40" % i for i in range(40)]
        _, _, _, result = exception_fixture(frames)
        self.assertEqual(result["counts"]["frame_candidates"], 40)
        self.assertEqual(result["counts"]["omitted_frames"], 8)
        self.assertEqual(sum(item["kind"] == "call-trace-frame" for item in result["details"]), 32)
        self.assertTrue(result["limits_exceeded"])
        self.assertFalse(result["bounded_window_processed"])
        _, _, _, groups = exception_fixture(
            ["Call trace:", " authored_frame+0x4/0x40", "separator"] * 3)
        self.assertEqual(len(groups["call_trace_groups"]), 2)
        self.assertEqual(groups["counts"]["omitted_call_trace_groups"], 1)
        self.assertTrue(groups["limits_exceeded"])
        _, _, _, memory = exception_fixture(
            ["Mem abort info:", "  ESR = 0x0000000096000005", "separator"] * 3)
        self.assertEqual(len(memory["mem_abort_sections"]), 2)
        self.assertEqual(memory["counts"]["omitted_mem_abort_groups"], 1)
        self.assertTrue(all(item["status"] == "unknown" for item in memory["mem_abort_sections"]))
        raw, legacy, terminal, details = exception_fixture(
            ["pc : authored_location+0x1/0x20"] * 65)
        self.assertEqual(len(details["details"]), 64)
        self.assertEqual(details["counts"]["omitted_details"], 1)
        self.assertTrue(details["limits_exceeded"])
        self.assertFalse(details["bounded_window_processed"])
        _, _, _, window = exception_fixture(
            ["Internal error: Oops: 0000000096000005 [#1] SMP"] + ["ordinary line"] * 128)
        self.assertEqual(window["omitted_earlier_lines_after_anchor"], 1)
        self.assertFalse(window["all_post_anchor_lines_in_window"])
        self.assertEqual(window["counts"]["unknown_lines"], 128)
        self.assertEqual(window["details"], [])
        self.assertFalse(window["absence_excludes_issue"])
        base = fixture(READER.expected_steps()[:37])
        bad_raw = (base + b"x" * 511 + b"\n" + b"x" * 512 + b"\n"
                   + b"pc : control_name+0x1/0x2\t\n"
                   + b"pc : doubled_cr+0x1/0x2\r\r\n"
                   + b"pc : incomplete_symbol+0x1/0x2")
        bad_terminal = READER.terminal_serial_tail(bad_raw, READER.analyze_serial(bad_raw))
        bad = READER.exception_serial_tail(bad_raw, bad_terminal)
        self.assertEqual(bad_terminal["selected_line_count"], 5)
        self.assertEqual(bad_terminal["oversized_line_count"], 1)
        self.assertEqual(bad_terminal["non_ascii_or_control_line_count"], 2)
        self.assertEqual(bad_terminal["unterminated_fragment_count"], 1)
        self.assertEqual(bad["counts"]["unknown_lines"], 5)
        self.assertEqual(bad["details"], [])
        self.assertFalse(bad["bounded_window_processed"])
        self.assertFalse(bad["absence_excludes_issue"])
        report = {"legacy184": legacy, "terminal_serial": terminal,
                  "exception_details": details, "original_runtime_requalified": False}
        bounded, reduced = READER.bounded_report(report)
        self.assertFalse(reduced)
        emitted = json.loads(bounded)
        self.assertEqual(emitted["legacy184"]["source_first_rejection"], legacy["source_first_rejection"])
        self.assertEqual(emitted["legacy184"]["comparison_by_record_index"].count("missing-observed"), 147)
        report["authored_excess"] = "private-never-emitted" * READER.REPORT_LIMIT
        bounded, reduced = READER.bounded_report(report)
        self.assertTrue(reduced)
        self.assertLessEqual(len(bounded), READER.REPORT_LIMIT)
        self.assertFalse(json.loads(bounded)["diagnostic_completed"])
        self.assertNotIn("private-never-emitted", bounded.decode("ascii"))


    def test_complete_184_preserves_later_l3_rejection_without_exception_or_promotion(self):
        for crlf in (False, True):
            with self.subTest(crlf=crlf):
                serial = fixture() + b"[12.000000] reboot: Power down\n"
                if crlf:
                    serial = serial.replace(b"\n", b"\r\n")
                run, launch, _diagnostic = authored_l3_records(serial)
                original_error = run["error"]
                report = review_authored_members(serial, run, launch)
                self.assertEqual(run["error"], original_error)
                self.assertTrue(report["legacy184_independently_compared_complete"])
                self.assertTrue(report["original_later_failure_preserved"])
                self.assertEqual(report["legacy184"]["counts"]["selected"], 184)
                self.assertEqual(report["legacy184"]["comparison_by_record_index"], ["equal"] * 184)
                self.assertIsNone(report["legacy184"]["source_first_rejection"])
                saved = report["original_error"]
                self.assertEqual(saved["identity"], READER.identity(original_error.encode("ascii")))
                self.assertEqual(saved["prefix"], READER.L3_FAILURE_PREFIX)
                self.assertEqual(saved["declared_fields"]["seq"], 0)
                self.assertEqual(saved["declared_fields"]["expected_l3_index"], 1)
                self.assertEqual(saved["declared_fields"]["l3_index_counts"], [0, 0, 0, 1])
                self.assertFalse(saved["full_message_emitted"])
                self.assertFalse(saved["trace_member_read"])
                self.assertFalse(saved["l3_rejection_recomputed_from_trace"])
                self.assertFalse(saved["intervening_profile_acceptance_recomputed"])
                self.assertFalse(report["original_flags"]["run"]["guest_checks_completed"]["value"])
                self.assertEqual(report["original_flags"]["run"]["qemu_exit_code"]["value"], 0)
                self.assertEqual(report["exception_details"]["details"], [])
                self.assertFalse(report["exception_details"]["absence_excludes_issue"])
                self.assertFalse(report["later_profile_or_l3_validators_called"])
                for name in ("original_source_passed", "original_runtime_requalified",
                             "cpu_l3_qualified", "physical_hardware_tested"):
                    self.assertIs(report[name], False)
                self.assertTrue(all(not row["flags"]["passed"]["value"] for row in
                                    report["original_independent_child_flags"].values()))
                raw, reduced = READER.bounded_report(report)
                self.assertFalse(reduced)
                self.assertLessEqual(len(raw), READER.REPORT_LIMIT)

    def test_l3_handoff_never_bypasses_missing_reordered_malformed_or_kernel_fault_rows(self):
        rows = READER.expected_steps()
        variants = {
            "missing": fixture(rows[:-1]),
            "duplicate": fixture(rows + [rows[-1]]),
            "reordered": fixture([rows[1], rows[0], *rows[2:]]),
            "equal-wrong-value": fixture([(rows[0][0], 2), *rows[1:]]),
            "malformed": fixture() + (READER.MARKER + "FAIL\n").encode("ascii"),
            "kernel-fault": fixture() + b"Internal error: authored fixture\n",
            "boot-banner-missing": fixture(banner=False)}
        for name, serial in variants.items():
            with self.subTest(name=name):
                run, launch, _diagnostic = authored_l3_records(serial)
                before = run["error"]
                with self.assertRaisesRegex(ValueError, "^original-legacy184-not-complete$"):
                    review_authored_members(serial, run, launch)
                self.assertEqual(run["error"], before)

    def test_l3_declaration_is_bounded_typed_and_never_accepts_a_different_failure(self):
        serial = fixture()
        run, launch, diagnostic = authored_l3_records(serial)
        for message in (None, READER.SEQUENCE_ERROR, "kernel fault present",
                        READER.L3_FAILURE_PREFIX[:-1] + "{}",
                        READER.L3_FAILURE_PREFIX + "{}" + " " * 4096,
                        READER.L3_FAILURE_PREFIX + "\u00e9"):
            with self.subTest(message_type=type(message).__name__, message_size=len(message or "")):
                changed = copy.deepcopy(run)
                changed["error"] = message
                with self.assertRaises(ValueError):
                    review_authored_members(serial, changed, launch)
        for key, wrong in (
                ("schema", "other-v1"), ("qualified", True), ("qualified", 0),
                ("sync_floor_cause_proven", True), ("sync_floor_cause_proven", 0),
                ("effective_l3_clock_verified", True), ("effective_l3_clock_verified", None),
                ("seq", True), ("seq", 6), ("expected_l3_index", "1"),
                ("l3_write_count", True), ("l3_index_counts", [0, False, 0, 1]),
                ("l3_index_counts", [0, 0, 0, 2]), ("l3_mismatching_write_count", 0),
                ("reason", "accepted"), ("trace_file_limit_bytes", True),
                ("diagnostic_message_max_bytes", 4097),
                ("trace", {**diagnostic["trace"], "sha256": "2" * 64})):
            with self.subTest(key=key, wrong=wrong):
                changed = copy.deepcopy(run)
                declaration = copy.deepcopy(diagnostic)
                declaration[key] = wrong
                changed["error"] = READER.L3_FAILURE_PREFIX + json.dumps(declaration)
                with self.assertRaises(ValueError):
                    review_authored_members(serial, changed, launch)
        for key in ("schema", "qualified", "sync_floor_cause_proven", "effective_l3_clock_verified"):
            changed = copy.deepcopy(run)
            declaration = copy.deepcopy(diagnostic)
            del declaration[key]
            changed["error"] = READER.L3_FAILURE_PREFIX + json.dumps(declaration)
            with self.subTest(missing=key), self.assertRaises(ValueError):
                review_authored_members(serial, changed, launch)
        changed = copy.deepcopy(run)
        body = json.dumps(diagnostic)
        changed["error"] = READER.L3_FAILURE_PREFIX + '{"schema":"other-v1",' + body[1:]
        with self.assertRaisesRegex(ValueError, "^duplicate-json-key$"):
            review_authored_members(serial, changed, launch)
        # The data declaration is not hard-coded to the notified seq/index or a write.
        declaration = copy.deepcopy(diagnostic)
        declaration.update(seq=4, expected_l3_index=2, reason="no_l3_write",
                           l3_write_count=0, l3_index_counts=[0, 0, 0, 0],
                           l3_mismatching_write_count=0, l3_writes_sample=[],
                           l3_first_unexpected=None)
        changed["error"] = READER.L3_FAILURE_PREFIX + json.dumps(declaration)
        report = review_authored_members(serial, changed, launch)
        self.assertEqual(report["original_error"]["declared_fields"]["seq"], 4)
        self.assertEqual(report["original_error"]["declared_fields"]["reason"], "no_l3_write")
        self.assertFalse(report["cpu_l3_qualified"])

    def test_complete_184_does_not_bypass_member_identity_failure_retention_or_flags(self):
        serial = fixture()
        run, launch, _diagnostic = authored_l3_records(serial)
        with self.assertRaisesRegex(ValueError, "^fixed-original-member-identity$"):
            review_authored_members(serial, run, launch, corrupt_serial=True)
        for label in ("serial-alias", "trace-qualified", "run-checks", "launch-host",
                      "duplicate-descriptor"):
            changed_run, changed_launch = copy.deepcopy(run), copy.deepcopy(launch)
            if label == "serial-alias":
                changed_run["serial"]["sha256"] = "2" * 64
            elif label == "trace-qualified":
                changed_run["failure_observation_artifacts"]["trace"]["qualified"] = True
            elif label == "run-checks":
                changed_run["guest_checks_completed"] = True
            elif label == "launch-host":
                changed_launch["host_hardware_forwarding"] = 0
            else:
                changed_run["usb_model_input_fd"] = changed_run["qemu_fd"]
                changed_launch["usb_model_input_fd"] = changed_launch["qemu_fd"]
            with self.subTest(label=label), self.assertRaises(ValueError):
                review_authored_members(serial, changed_run, changed_launch)


def main():
    global CONSUMER_RAW
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--consumer-source", type=Path, required=True)
    args = parser.parse_args()
    CONSUMER_RAW = READER.file_snapshot(args.consumer_source, 2 * READER.MIB)[0]
    READER.consumer_source_binding(CONSUMER_RAW, SCRIPT.read_bytes())
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(MarkerReviewTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
