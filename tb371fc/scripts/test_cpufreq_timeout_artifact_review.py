#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise publication budgets using authored reports, never runtime artifacts.

The real report writer and main return decision are used. The main fixture
replaces only acquisition/API/member inputs with authored bytes and findings;
it is not coverage or qualification of ZIP, hardware or guest acceptance.
No production pin or budget is changed in source.
"""
from contextlib import nullcontext, redirect_stdout
from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

import cpufreq_timeout_artifact_review as reader


REPORT_PREFIX = "TB371FC_CPUFREQ_FAILED_RUN_ARTIFACT_REVIEW_JSON "
SERIAL_PREFIX = "TB371FC_SERIAL_COMPLETE_JSON "
SERIAL = b"authored serial record\r\n"


def authored_identity(raw):
    return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def authored_context(row_count=8):
    rows = [("authored row %04d " % number + "x" * 1024).encode("ascii")
            for number in range(1, row_count + 1)]
    raw = b"\n".join(rows) + b"\n"
    observed = {**authored_identity(raw), "lf_count": row_count,
                "line_count": row_count, "ends_with_lf": True}
    return {
        "schema": "authored-report-context-fixture-v1",
        "scope": "authored report fields only; not a parsed or qualified trace",
        "complete": True,
        "expected_trace": deepcopy(observed),
        "observed_trace": observed,
        "identity_matched": True,
        "incomplete_reasons": [],
        "gcc": {
            "0x152008": {"read_count": 3, "write_count": 2,
                         "write_line_numbers": [2, 4]},
            "0x118000": {"read_count": 1, "write_count": 0,
                         "write_line_numbers": []},
        },
        "gic_value_two": {"by_cpu_affinity": {
            "0x100": {"iar": {"count": 1, "line_numbers": [5]},
                      "eoir": {"count": 1, "line_numbers": [6]},
                      "dir": {"count": 0, "line_numbers": []}},
        }},
        "other_or_unrecognized": {"count": 4},
        "line_records": [
            {"physical_line": number, "bytes_without_lf": len(row),
             "sha256_without_lf": hashlib.sha256(row).hexdigest(),
             "lf_terminated": True, "text": row.decode("ascii"),
             "truncated": False}
            for number, row in enumerate(rows, 1)
        ],
    }


def authored_findings(row_count=8):
    return {
        "fixture_scope": "authored findings; no archive or guest was read",
        "records": {"guest/run.json": {
            "guest_checks_completed": False,
            "error": "authored original guest failure",
            "absent_fields": ["qemu_exit_code"],
        }},
        "input_member_identities": {
            "authored-input": authored_identity(b"authored input bytes"),
        },
        "serial": authored_identity(SERIAL),
        "source_guest_result": "authored original guest remains failed",
        "domain_acceptance_parsers_executed": False,
        "physical_hardware_qualification": False,
        "trace_context": authored_context(row_count),
    }


def authored_report(row_count=8):
    return {
        "schema": "authored-report-publication-fixture-v1",
        "diagnostic_completed": True,
        "original_diagnostic_completed": True,
        "original_archive_verified_unchanged": True,
        "source_guest_passed": False,
        "payload_execution_performed": False,
        "guest_rerun_performed": False,
        **authored_findings(row_count),
    }


class ReportBudgetTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="cpufreq-report-budget-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def read_published(self, out, console):
        report = json.loads((out / "review.json").read_text(encoding="utf-8"))
        markdown = (out / "review.md").read_text(encoding="utf-8")
        records = console.getvalue().splitlines()
        self.assertEqual(len(records), 2)
        self.assertTrue(records[0].startswith(REPORT_PREFIX))
        self.assertTrue(records[1].startswith(SERIAL_PREFIX))
        self.assertEqual(json.loads(records[0][len(REPORT_PREFIX):]), report)
        serial_record = json.loads(records[1][len(SERIAL_PREFIX):])
        self.assertEqual(serial_record["identity"], authored_identity(SERIAL))
        self.assertEqual(serial_record["text"].encode("utf-8"), SERIAL)
        self.assertEqual((out / "serial-complete.txt").read_bytes(), SERIAL)
        self.assertLessEqual(len((out / "review.json").read_bytes()),
                             reader.REPORT_LIMIT)
        self.assertLessEqual(len((records[0] + "\n").encode("utf-8")),
                             reader.REPORT_LIMIT)
        return report, markdown

    def test_complete_report_agrees_in_json_markdown_and_stdout(self):
        report = authored_report()
        original = deepcopy(report)
        out, console = self.root / "complete", io.StringIO()
        with redirect_stdout(console):
            reader.write_reports(out, report, SERIAL)
        published, markdown = self.read_published(out, console)
        self.assertEqual(published, original)
        self.assertEqual(report, original)
        self.assertIs(published["diagnostic_completed"], True)
        self.assertIs(published["source_guest_passed"], False)
        self.assertIn("Original artifact data read completed: True",
                      markdown.splitlines())
        self.assertIn("Trace-context completed: True", markdown.splitlines())
        self.assertNotIn("Original artifact data read completed: False",
                         markdown.splitlines())
        self.assertNotIn("Trace-context completed: False", markdown.splitlines())

    def test_context_budget_downgrade_preserves_findings_and_serial(self):
        self.assertEqual(reader.REPORT_LIMIT, 256 * 1024)
        report = authored_report(row_count=300)
        original = deepcopy(report)
        original_context = report["trace_context"]
        context_raw = json.dumps(
            original_context, sort_keys=True, ensure_ascii=True,
            separators=(",", ":")).encode("utf-8")
        self.assertGreater(len(context_raw), reader.REPORT_LIMIT)
        out, console = self.root / "summary", io.StringIO()
        with redirect_stdout(console):
            reader.write_reports(out, report, SERIAL)
        published, markdown = self.read_published(out, console)
        self.assertIs(published["diagnostic_completed"], False)
        self.assertIs(published["original_diagnostic_completed"], True)
        # The budget downgrade must not be reported as an original data-read
        # failure: the original findings and complete serial were read, only
        # the bounded trace-context completion state is downgraded.
        self.assertIn("Original artifact data read completed: True",
                      markdown.splitlines())
        self.assertIn("Trace-context completed: False", markdown.splitlines())
        self.assertNotIn("Original artifact data read completed: False",
                         markdown.splitlines())
        self.assertNotIn("Trace-context completed: True", markdown.splitlines())
        for key, value in original.items():
            if key not in ("trace_context", "diagnostic_completed"):
                self.assertEqual(published[key], value, key)
        summary = published["trace_context"]
        self.assertIs(summary["complete"], False)
        self.assertIs(summary["summary_only"], True)
        self.assertIs(summary["original_diagnostic_findings_retained"], True)
        self.assertEqual(summary["incomplete_reasons"], ["finite-report-budget"])
        self.assertEqual(summary["full_context_identity"],
                         authored_identity(context_raw))
        self.assertEqual(summary["omitted_context_line_record_count"], 300)
        self.assertNotIn("line_records", summary)
        self.assertEqual(summary["gcc_access_counts"], {
            "0x152008": {"read_count": 3, "write_count": 2},
            "0x118000": {"read_count": 1, "write_count": 0},
        })
        self.assertEqual(summary["gic_value_two_counts"], {
            "0x100": {"iar": 1, "eoir": 1, "dir": 0},
        })
        self.assertEqual(summary["other_or_unrecognized_count"], 4)
        for key in ("schema", "expected_trace", "observed_trace",
                    "identity_matched"):
            self.assertEqual(summary[key], original_context[key], key)
        self.assertEqual(original_context, original["trace_context"])
        self.assertEqual(report, published)

    def test_budget_still_exceeded_refuses_before_publishing_completion(self):
        report = authored_report(row_count=300)
        report["records"]["authored_large_finding"] = "f" * reader.REPORT_LIMIT
        original_records = deepcopy(report["records"])
        out, console = self.root / "refused", io.StringIO()
        with redirect_stdout(console):
            with self.assertRaisesRegex(ValueError, "^finite-report-budget$"):
                reader.write_reports(out, report, SERIAL)
        self.assertIs(report["diagnostic_completed"], False)
        self.assertIs(report["trace_context"]["summary_only"], True)
        self.assertEqual(report["records"], original_records)
        self.assertFalse(out.exists())
        self.assertEqual(console.getvalue(), "")

    def test_main_returns_failure_if_publication_downgrades_completed_read(self):
        # Only the upstream data-acquisition boundary is synthetic. The real
        # writer may change diagnostic_completed after main computed status.
        # The fixture ZIP pin is restored on leaving each patch context.
        production_zip_pin = deepcopy(reader.ZIP_PIN)
        for row_count, expected_status in ((8, 0), (300, 1)):
            with self.subTest(row_count=row_count):
                out = self.root / ("main-%d" % row_count)
                archive_path = self.root / "authored-archive"
                run_path = self.root / "authored-run.json"
                artifact_path = self.root / "authored-artifact.json"
                job_path = self.root / "authored-job.json"
                archive_raw = b"authored placeholder, never opened as a ZIP"
                payloads = {
                    Path(reader.__file__): b"authored source snapshot",
                    run_path: b'{"fixture":"run"}',
                    artifact_path: b'{"fixture":"artifact"}',
                    job_path: b'{"fixture":"job"}',
                    archive_path: archive_raw,
                }

                def fixture_snapshot(path, maximum):
                    raw = payloads[path]
                    self.assertLessEqual(len(raw), maximum)
                    return raw

                argv = [
                    "authored-reader", "--archive", str(archive_path),
                    "--run-metadata", str(run_path),
                    "--artifact-metadata", str(artifact_path),
                    "--job-metadata", str(job_path), "--output", str(out),
                ]
                findings = authored_findings(row_count)
                original_findings = deepcopy(findings)
                archive_fixture, console = nullcontext(), io.StringIO()
                with patch.object(sys, "argv", argv), \
                        patch.object(reader, "snapshot",
                                     side_effect=fixture_snapshot) as snap, \
                        patch.object(reader, "api_binding",
                                     return_value={"fixture": "authored-api"}), \
                        patch.object(reader, "ZIP_PIN",
                                     authored_identity(archive_raw)), \
                        patch.object(reader, "open_archive",
                                     return_value=(archive_fixture,
                                                   {"fixture": "authored-archive"})) as opened, \
                        patch.object(reader, "review_members",
                                     return_value=(findings, SERIAL)) as members, \
                        redirect_stdout(console):
                    status = reader.main()
                self.assertEqual(status, expected_status)
                opened.assert_called_once_with(archive_raw)
                members.assert_called_once_with(archive_fixture)
                self.assertEqual(snap.call_count, 10)
                self.assertEqual(reader.ZIP_PIN, production_zip_pin)
                published, markdown = self.read_published(out, console)
                self.assertIs(published["original_diagnostic_completed"], True)
                self.assertIs(published["original_archive_verified_unchanged"], True)
                self.assertIs(published["diagnostic_completed"], expected_status == 0)
                self.assertIs(published["source_guest_passed"], False)
                self.assertIs(published["payload_execution_performed"], False)
                self.assertIs(published["guest_rerun_performed"], False)
                self.assertNotIn("error", published)
                self.assertEqual(published["records"], findings["records"])
                self.assertEqual(findings, original_findings)
                self.assertIn("Original artifact data read completed: True",
                              markdown.splitlines())
                self.assertIn("Trace-context completed: "
                              + str(expected_status == 0),
                              markdown.splitlines())
                if expected_status:
                    self.assertNotIn("Original artifact data read completed: False",
                                     markdown.splitlines())
                    self.assertNotIn("Trace-context completed: True",
                                     markdown.splitlines())
                    self.assertEqual(published["trace_context"]["incomplete_reasons"],
                                     ["finite-report-budget"])


def read_pinned_workflow():
    """Locate the pinned workflow without assuming the checkout depth.

    Worktrees and sparse checkouts put the reader at varying depths, so the
    repository root is found by searching upwards for .github/workflows.
    """
    start = Path(reader.__file__).resolve().parent
    for candidate in (start, *start.parents):
        workflow = candidate / ".github" / "workflows" / \
            "cpufreq-timeout-artifact-review.yml"
        if workflow.is_file():
            return workflow
    raise AssertionError("pinned workflow not found above " + str(start))


class WorkflowPinDriftTests(unittest.TestCase):
    """The pinned workflow must download exactly the run this reader pins.

    The reader pins SOURCE_RUN, SOURCE_JOB and ARTIFACT_ID and requires the
    returned API records to match them, so a workflow that downloads a
    different run fails at api_binding regardless of any test coverage.
    This reads the workflow in this checkout as text; it does not execute
    or validate the pinned source run itself.
    """

    def setUp(self):
        self.workflow = read_pinned_workflow()
        self.text = self.workflow.read_text(encoding="utf-8")

    def downloaded_ids(self):
        return {
            name: re.search(
                r"actions/%s/(\d+)(?:/zip)?" % path, self.text).group(1)
            for name, path in (("run", "runs"), ("job", "jobs"),
                               ("artifact", "artifacts"))
        }

    def test_workflow_downloads_the_run_the_reader_pins(self):
        self.assertEqual(self.downloaded_ids(), {
            "run": str(reader.SOURCE_RUN),
            "job": str(reader.SOURCE_JOB),
            "artifact": str(reader.ARTIFACT_ID),
        })

    def test_reader_names_the_pinned_run_in_the_workflow(self):
        self.assertNotIn("authored", self.text)

    def test_drift_check_fails_on_the_previous_workflow_ids(self):
        # Replacing the pinned ids with the ones this reader no longer pins
        # must be detected here, so the drift cannot pass silently again.
        drifted = self.text
        for current, stale in ((str(reader.SOURCE_RUN), "48781220333"),
                               (str(reader.SOURCE_JOB), "149969863713"),
                               (str(reader.ARTIFACT_ID), "16522172562")):
            self.assertIn(current, drifted)
            drifted = drifted.replace(current, stale)
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "drifted.yml"
            path.write_text(drifted, encoding="utf-8")
            wrong = re.findall(r"actions/(?:runs|jobs|artifacts)/(\d+)",
                               path.read_text(encoding="utf-8"))
        self.assertEqual(wrong, ["48781220333", "149969863713", "16522172562",
                                 "16522172562"])
        self.assertNotEqual(wrong[0], str(reader.SOURCE_RUN))


# Identity trace_context() pins: the retained trace member of the merged
# failed run 48820988121 artifact 16542111662
# (cpufreq-runtime/guest/pdc-mmio.log), independently hashed.
PINNED_TRACE = {"bytes": 18744675, "lf_count": 189190,
                "sha256": "8920f407e93808e755f37bbbd55484ee8bb665316"
                          "ead81cb4df826a4e1c9e348"}
STALE_TRACE = {"bytes": 6513833, "lf_count": 66590,
               "sha256": "12631bd380bed2daf972f4efd4c543ed7dd582874"
                         "bcd19163d4000892f7c21fe"}


class PinnedTraceIdentityTests(unittest.TestCase):
    """trace_context() must pin the retained trace and reject everything else.

    The pinned identity guards the retained trace of the merged failed run;
    mismatching it is reported as incomplete rather than silently extracted,
    so a changed trace cannot be presented as the retained context.
    """

    def setUp(self):
        # Any bytes mismatch the pin; the reported expected trace is what the
        # reader actually pins, so the assertions below read it back.
        self.context = reader.trace_context(b"authored mismatching trace\n")

    def test_pinned_expected_trace_is_the_retained_trace(self):
        expected = self.context["expected_trace"]
        self.assertEqual(expected["bytes"], PINNED_TRACE["bytes"])
        self.assertEqual(expected["lf_count"], PINNED_TRACE["lf_count"])
        self.assertEqual(expected["line_count"], PINNED_TRACE["lf_count"])
        self.assertEqual(expected["sha256"], PINNED_TRACE["sha256"])
        self.assertIs(expected["ends_with_lf"], True)

    def test_pinned_trace_is_not_the_pre_merge_trace(self):
        # The pre-merge trace must stay rejected; this is the regression that
        # produced pinned-trace-identity-mismatch after the base merge.
        expected = self.context["expected_trace"]
        self.assertNotEqual(expected["bytes"], STALE_TRACE["bytes"])
        self.assertNotEqual(expected["lf_count"], STALE_TRACE["lf_count"])
        self.assertNotEqual(expected["sha256"], STALE_TRACE["sha256"])

    def test_other_trace_bytes_are_reported_as_a_mismatch(self):
        self.assertFalse(self.context["identity_matched"])
        self.assertIn("pinned-trace-identity-mismatch",
                      self.context["incomplete_reasons"])
        self.assertFalse(self.context["complete"])
        self.assertNotEqual(self.context["observed_trace"],
                            self.context["expected_trace"])

    def test_mismatch_extracts_no_trace_records(self):
        # A mismatch must not publish bounded records that look like the
        # retained context, nor a bounded summary of it.
        self.assertNotIn("line_records", self.context)
        self.assertNotIn("gcc", self.context)
        self.assertNotIn("gic_value_two", self.context)

    def test_pinned_trace_identity_must_not_be_relaxed(self):
        # Deleting the pin would make every trace "match"; assert the reader
        # still reports a pin and still rejects a short authored trace.
        self.assertEqual(self.context["expected_trace"]["sha256"],
                         PINNED_TRACE["sha256"])
        self.assertIs(self.context["identity_matched"], False)


if __name__ == "__main__":
    unittest.main()
