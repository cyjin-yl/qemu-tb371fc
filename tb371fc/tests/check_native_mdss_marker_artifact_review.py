#!/usr/bin/env python3
"""Authored finite-parser fixtures; no original artifact, consumer import or guest.

The pinned consumer is read only as text for the exact expected_steps/source
binding. These tests do not establish the original run's observation contents.
"""
import argparse
import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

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
