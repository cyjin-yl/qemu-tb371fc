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
