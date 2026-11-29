#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Run ten existing provider ordinary cases against one explicit QEMU binary.

This standalone receipt runner is not a repository acceptance suite. It imports
the original source modules, calls their original test functions, and uses each
module's main() constructor options. It never calls a suite main(), migration
helper, or malformed-stream test, and never changes EXPECTED_CHECKS.

The sole Rig subclass override observes the inherited close() operation. Its
normal SIGTERM cleanup is retained, with actual Popen.wait() calls and exit
status recorded. No guest is started by importing this file or using --help.
"""
import argparse
import hashlib
import importlib
import importlib.abc
import importlib.util
import json
from pathlib import Path
import signal
import subprocess
import sys
import time
import traceback


if not __debug__:
    raise SystemExit("Acceptance requires assertions; do not use Python -O.")

PINNED_MODULES = {
    "test_mdss_gdsc": "4b887a03462f666cceb8adbc4bf92edefc9bfaa6239099defd21b2c863292f16",
    "test_dispcc_sm8250": "c626ec6135958a43b81bca435bf8ddb1532dc4323f07dee1c9afb6e682d9217e",
    "test_dsi_pll_7nm": "73c81336b97229657a19958068490102118def404a2afa4d97743ee26ffac36e",
    "test_dp_pll_7nm": "1a04d27e40f81360a23c53dfa075f3baf80573912ba2e68d8aef859d0e482f14",
}
CASES = (
    ("test_mdss_gdsc", "MdssRig", "real_mmcx_fanout_keeps_camera_and_mdss_as_siblings"),
    ("test_mdss_gdsc", "MdssRig", "reset_preserves_external_inputs_and_collapses_only_control"),
    ("test_dispcc_sm8250", "DispRig", "real_rpmh_xo_votes_change_only_the_connected_carrier"),
    ("test_dispcc_sm8250", "DispRig", "two_reset_lines_follow_bindings_without_resetting_mdss_or_plls"),
    ("test_dsi_pll_7nm", "DsiRig", "power_loss_clears_qualification_but_retains_raw_words"),
    ("test_dsi_pll_7nm", "DsiRig", "four_real_dispcc_carriers_and_high_pixel_rate"),
    ("test_dsi_pll_7nm", "DsiRig", "system_reset_cancels_work_and_replays_supplier_collapse"),
    ("test_dp_pll_7nm", "DpRig", "mdss_power_loss_clears_written_but_retains_raw"),
    ("test_dp_pll_7nm", "DpRig", "two_real_dispcc_carriers_use_source_names_and_selectors"),
    ("test_dp_pll_7nm", "DpRig", "system_reset_cancels_transaction_and_replays_mdss_collapse"),
)


def identity(path):
    raw = Path(path).read_bytes()
    return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def put_json(path, value):
    Path(path).write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


class SourceLoader(importlib.abc.Loader):
    """Compile the exact recorded .py bytes; do not read or write bytecode."""

    def __init__(self, path, records):
        self.path, self.records = path, records

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        raw = self.path.read_bytes()
        record = {"path": str(self.path), "bytes": len(raw),
                  "sha256": hashlib.sha256(raw).hexdigest()}
        wanted = PINNED_MODULES.get(module.__name__)
        if wanted is not None:
            assert record["sha256"] == wanted, (module.__name__, record, wanted)
        self.records[module.__name__] = record
        exec(compile(raw, str(self.path), "exec"), module.__dict__)


class SourceFinder(importlib.abc.MetaPathFinder):
    def __init__(self, directory, records):
        self.directory, self.records = directory, records

    def find_spec(self, fullname, path=None, target=None):
        if "." in fullname:
            return None
        candidate = self.directory / (fullname + ".py")
        if candidate.is_file():
            return importlib.util.spec_from_file_location(
                fullname, candidate, loader=SourceLoader(candidate, self.records))
        return None


def observed_rig(base, fixture):
    """Keep original initialization/test behavior and audit original close()."""

    class ObservedRig(base):
        def __init__(self, *args, **kwargs):
            self.regression_cleanup = None
            super().__init__(*args, **kwargs)

        def close(self):
            if self.regression_cleanup is not None:
                return
            process = getattr(self, "process", None)
            record = {"pid": process.pid if process is not None else None,
                      "created_by_this_fixture": process is not None,
                      "original_close": base.close.__module__ + "." + base.close.__qualname__,
                      "normal_cleanup_uses_sigterm": True,
                      "signals_to_preexisting_processes": False,
                      "wait_calls": [], "signals": [], "close_error": None,
                      "actually_waited_and_reaped": False, "passed": False}
            self.regression_cleanup = record
            original = {}
            if process is not None:
                original = {name: getattr(process, name) for name in ("wait", "terminate", "kill")}

                def wait(*args, **kwargs):
                    item = {"timeout": kwargs.get("timeout", args[0] if args else None)}
                    record["wait_calls"].append(item)
                    try:
                        item["exit_code"] = original["wait"](*args, **kwargs)
                        return item["exit_code"]
                    except BaseException as error:
                        item["error"] = f"{type(error).__name__}: {error}"
                        raise

                def terminate():
                    record["signals"].append({"pid": process.pid, "signal": "SIGTERM"})
                    return original["terminate"]()

                def kill():
                    record["signals"].append({"pid": process.pid, "signal": "SIGKILL"})
                    return original["kill"]()

                process.wait, process.terminate, process.kill = wait, terminate, kill
            try:
                super().close()
            except BaseException as error:
                record["close_error"] = f"{type(error).__name__}: {error}"
                raise
            finally:
                try:
                    if process is not None:
                        try:
                            code = process.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            code = process.wait(timeout=5)
                        record["exit_code"] = code
                        record["actually_waited_and_reaped"] = process.returncode == code
                        record["passed"] = (
                            record["close_error"] is None and
                            code in (0, -signal.SIGTERM) and
                            not any(item["signal"] == "SIGKILL" for item in record["signals"]) and
                            all("error" not in item for item in record["wait_calls"]))
                finally:
                    for name, method in original.items():
                        setattr(process, name, method)
                    record["socket_directory_removed"] = not Path(self.socket_directory).exists()
                    record["passed"] &= record["socket_directory_removed"]
                    fixture.mkdir(parents=True, exist_ok=True)
                    put_json(fixture / "cleanup.json", record)

    return ObservedRig


def main_options(module, function):
    if module.__name__ == "test_mdss_gdsc":
        return {"rpmh": dict(module.ORDINARY)[function]}
    if module.__name__ == "test_dispcc_sm8250":
        return dict(dict(module.ORDINARY)[function])
    assert function in module.ORDINARY
    # Both PLL main() loops enable RPMh only for their separate XO-loss case.
    assert function.__name__ not in (
        "real_rpmh_xo_vote_loss_revokes_active_and_pending_banks",
        "real_rpmh_xo_votes_revoke_pending_and_ready_captures")
    return {"rpmh": False}


def run_case(module, class_name, function_name, qemu, fixture):
    function = getattr(module, function_name)
    options = main_options(module, function)
    args = argparse.Namespace(qemu=str(qemu), machine=module.DEFAULT_MACHINE,
                              out=fixture.parent)
    base = getattr(module, class_name)
    audit_class = observed_rig(base, fixture)
    # Retain the object if the original constructor raises after creating a child.
    rig = audit_class.__new__(audit_class)
    record = {"module": module.__name__, "function": function_name,
              "rig": class_name, "constructor_options": options,
              "machine": args.machine, "fixture": fixture.name, "passed": False}
    try:
        audit_class.__init__(rig, args, fixture, **options)
        details = function(rig)
        record["details"] = details if details is not None else {}
        record["function_passed"] = True
    except BaseException:
        record["error"] = traceback.format_exc()
    finally:
        try:
            rig.close()
        except BaseException:
            record["cleanup_error"] = traceback.format_exc()
        record["cleanup"] = rig.regression_cleanup
        record["evidence"] = {
            name: identity(fixture / name)
            for name in ("command.json", "qemu.stderr", "qtest.jsonl", "qmp.jsonl", "cleanup.json")
            if (fixture / name).is_file()}
    if record.get("function_passed") and record["cleanup"]["passed"] and not record.get("cleanup_error"):
        command = json.loads((fixture / "command.json").read_text())
        assert command[command.index("-accel") + 1] == "qtest" and "-S" in command
        assert "-incoming" not in command
        sent = [row["send"]["execute"]
                for row in map(json.loads, (fixture / "qmp.jsonl").read_text().splitlines())
                if isinstance(row.get("send"), dict)]
        record["migration_commands"] = [name for name in sent if name.startswith("migrate")]
        assert record["migration_commands"] == []
        record["passed"] = True
    put_json(fixture / "case-result.json", record)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="Original QEMU repository root")
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    source, qemu, out = (path.resolve() for path in (args.source, args.qemu, args.out))
    tests = source / "tb371fc" / "tests"
    assert tests.is_dir() and qemu.is_file(), (tests, qemu)
    out.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    report = {"schema": "tb371fc-provider-regression001", "scope": "ordinary-subset",
              "source": str(source), "qemu": str(qemu), "out": str(out),
              "expected_cases": len(CASES), "checks": [], "passed": False,
              "original_suite_main_called": False, "original_expected_checks_modified": False,
              "migration_tests_run": False, "malformed_stream_tests_run": False,
              "guest_cpu_executed": False, "qemu_before": identity(qemu),
              "runner_before": identity(__file__), "modules_before": {}, "data_before": {}}
    finder = SourceFinder(tests, report["modules_before"])
    sys.meta_path.insert(0, finder)
    modules = {}
    try:
        for name in PINNED_MODULES:
            assert name not in sys.modules, name
            modules[name] = importlib.import_module(name)
        report["original_expected_checks_before"] = {
            name: module.EXPECTED_CHECKS for name, module in modules.items()}
        # The original RPMh module reads this JSON at import; retain its identity.
        rpmh_fixture = Path(sys.modules["test_rpmh_sm8250"].FIXTURE).resolve()
        report["data_before"][str(rpmh_fixture)] = identity(rpmh_fixture)
        for index, (name, class_name, function_name) in enumerate(CASES):
            fixture = out / f"ordinary-{index:02d}-{function_name}"
            case = run_case(modules[name], class_name, function_name, qemu, fixture)
            report["checks"].append(case)
            put_json(out / "result.json", report)
            if not case["passed"]:
                raise AssertionError(f"ordinary case failed: {name}.{function_name}")
        assert len(report["checks"]) == 10
        report["passed"] = True
    except BaseException:
        report["error"] = traceback.format_exc()
    finally:
        sys.meta_path.remove(finder)
        try:
            report["qemu_after"] = identity(qemu)
            report["runner_after"] = identity(__file__)
            report["modules_after"] = {
                name: {"path": record["path"], **identity(record["path"])}
                for name, record in report["modules_before"].items()}
            report["data_after"] = {path: identity(path) for path in report["data_before"]}
            report["original_expected_checks_after"] = {
                name: module.EXPECTED_CHECKS for name, module in modules.items()}
            report["inputs_unchanged"] = (
                report["qemu_before"] == report["qemu_after"] and
                report["runner_before"] == report["runner_after"] and
                report["modules_before"] == report["modules_after"] and
                report["data_before"] == report["data_after"] and
                report.get("original_expected_checks_before") == report["original_expected_checks_after"])
            report["passed"] &= report["inputs_unchanged"]
        except BaseException:
            report["passed"] = False
            report["identity_error"] = traceback.format_exc()
        report["duration_seconds"] = round(time.monotonic() - started, 6)
        put_json(out / "result.json", report)
    print(json.dumps({"passed": report["passed"], "scope": report["scope"],
                      "cases": len(report["checks"]), "result": str(out / "result.json")},
                     sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
