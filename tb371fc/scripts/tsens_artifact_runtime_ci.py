#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Bind a qualified public QEMU artifact to the explicit Linux TSENS consumer.

Read the prior component receipts with their pinned existing judge. Do not rerun
QTests, build QEMU, access a device or change a model. The workflow invokes the
unchanged Linux build/run entry points once.
"""
import argparse
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
import re
from pathlib import Path, PurePosixPath
import stat
import struct
import subprocess
import sys
from types import SimpleNamespace
import zipfile

QEMU_COMMIT = "9f8539a394892f920ddaf5543a29d8ff4ac9163a"
QEMU_TREE = "fd9a87841f2de42a82c7baff3c56ee5ffdf84f8a"
LINUX_COMMIT = "920e1db2525283d98831803c4be2ee217c396aa6"
LINUX_TREE = "2711b69e50d8fdf7a2670fc61d8018f6554241af"
RUN_ID = 48711105747
ARTIFACT_ID = 16488168003
ZIP_ID = {"bytes": 178631420, "sha256": "5c8ce2f01d002c755848fdae7c4870e8653ac0e8a27913362479e001192a15d1"}
ELF_ID = {"bytes": 69900936, "sha256": "4a783781af80ddfd719f79b4d17050c4f12ddd94daf0dc068db9476521a83605"}
PROFILE = "mm8013-ktz-pdc-llcc-adc5-28-tsens-reference-v1"
CONFIGURATION = {"provenance": "synthetic", "version_word": 0x20030000,
                 "temperature_millicelsius": 25000, "boot_enable_mask": 0xffff}
LINUX_PREFIX = "scripts/research/system-kernel/research7-rpmh-clock/"
QEMU_FILES = {
    "hw/arm/lenovo-tb371fc.c": "d0bbc8a289a9484d9ad317cef16c335557d4c640f8b7553bfbe9d0f4bdf49152",
    "hw/misc/qcom-tsens24xx.c": "024206f26d5e49c17742e67086081d66b3054a71b3fea46d6655d9a9520b58f6",
    "tb371fc/scripts/model_only.py": "6f8523d95702bf13307f6a8d01427dda7a7556c2bfaf4eef4c0a9d4e488e81ad",
    "tb371fc/scripts/ci_device_tests.py": "4635239730cece7c39b53b6701b2aa7c20abd31c8b465289a5a4a4ffd8db804e",
    "tb371fc/tests/test_tsens24xx.py": "5f008ed381c7cf308e5c3fb3c27ef53514037eec4f14e21e05ba6329ad9ef895",
}
LINUX_FILES = {
    LINUX_PREFIX + "mm8013_ktz_consumer.py": "f89e3d24ae4419cb02f330697b30f3282158f08527a71042ba8437f65cd93693",
    LINUX_PREFIX + "mm8013_ktz_consumer_init.c": "c5d2a76a2ba5e04442870a31de93875886935e96f153db0f3fd15428f2226a08",
    LINUX_PREFIX + "test_tsens_consumer.py": "51f82d5481f0699e79e3bb18f83f70598ec224018a79b3a19c9a8a237b3ec5cd",
    LINUX_PREFIX + "README-mm8013-ktz-pdc-llcc-adc5-28-tsens-consumer.md": "61215cc0316dee10a6138b8bb1c43bf1e73d35f7da094e11fd218824072ef629",
    "mainline-port/arch/arm64/boot/dts/qcom/sm8250-lenovo-tb371fc-mm8013-ktz-pdc-llcc-adc5-28-tsens-qemu-6.12.dts": "0bd6d91099ba27b22481a5500192f492496f1ca5fb365ab64e732d6e60c57340",
    ".github/workflows/mm8013-ktz-consumer.yml": "1d9ad078eb66da863bb95432ff28b487f2aec56ccea1363cee09b274a8c81fe5",
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def raw_identity(raw):
    return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def identity(path):
    path = Path(path)
    require(path.is_file() and not path.is_symlink(), "Expected direct regular file: " + str(path))
    with path.open("rb") as stream:
        return {"bytes": os.fstat(stream.fileno()).st_size,
                "sha256": hashlib.file_digest(stream, "sha256").hexdigest()}


def read_json(path):
    path = Path(path)
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 64 * 1024 * 1024,
            "Missing or oversized JSON receipt: " + str(path))
    def unique(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, "Duplicate JSON field")
            result[key] = value
        return result
    return json.loads(path.read_bytes(), object_pairs_hook=unique)


def write_json(path, value):
    with Path(path).open("x", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, sort_keys=True)
        stream.write("\n")


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args],
                                   text=True, timeout=20).strip()


def source_snapshot(args):
    result = {}
    for label, root, commit, tree, files in (
            ("qemu", args.qemu_source, QEMU_COMMIT, QEMU_TREE, QEMU_FILES),
            ("linux", args.linux_repo, LINUX_COMMIT, LINUX_TREE, LINUX_FILES)):
        require(git(root, "rev-parse", "HEAD") == commit, label + " commit differs")
        require(git(root, "rev-parse", "HEAD^{tree}") == tree, label + " tree differs")
        require(not git(root, "status", "--porcelain", "--untracked-files=no"),
                label + " tracked source is dirty")
        result[label] = {"commit": commit, "tree": tree, "files": {}}
        for name, expected in files.items():
            got = identity(root / name)
            require(got["sha256"] == expected, "Pinned source differs: " + name)
            result[label]["files"][name] = got
    return result


def selected_member(archive, name, cap):
    matches = [item for item in archive.infolist() if item.filename == name]
    require(len(matches) == 1, "Missing or duplicate selected ZIP member: " + name)
    item = matches[0]
    path = PurePosixPath(name)
    mode = item.external_attr >> 16
    require(not path.is_absolute() and ".." not in path.parts and not item.is_dir()
            and stat.S_IFMT(mode) in (0, stat.S_IFREG)
            and item.file_size <= cap, "Unexpected selected ZIP member")
    raw = archive.read(item)
    require(len(raw) == item.file_size, "ZIP member length differs")
    return raw


def prepare(args, report):
    out = args.output
    out.mkdir(parents=True, exist_ok=False)
    (out / "component").mkdir()
    report["sources"] = source_snapshot(args)
    report["archive"] = {"path": str(args.archive), **identity(args.archive)}
    require({key: report["archive"][key] for key in ZIP_ID} == ZIP_ID, "Artifact ZIP identity differs")
    metadata, run = read_json(args.metadata), read_json(args.run_metadata)
    require(type(metadata.get("id")) is int and metadata["id"] == ARTIFACT_ID
            and metadata.get("name") == "tb371fc-public-gates-" + QEMU_COMMIT
            and type(metadata.get("size_in_bytes")) is int
            and metadata["size_in_bytes"] == ZIP_ID["bytes"]
            and metadata.get("digest") == "sha256:" + ZIP_ID["sha256"]
            and metadata.get("expired") is False, "Artifact metadata differs")
    association = metadata.get("workflow_run", {})
    require(type(association.get("id")) is int and association["id"] == RUN_ID
            and association.get("head_sha") == QEMU_COMMIT, "Artifact run/source association differs")
    require(type(run.get("id")) is int and run["id"] == RUN_ID
            and run.get("head_sha") == QEMU_COMMIT
            and type(run.get("run_attempt")) is int and run["run_attempt"] == 1
            and run.get("event") == "push" and run.get("status") == "completed"
            and run.get("conclusion") == "success"
            and run.get("repository", {}).get("full_name") == "cyjin-yl/qemu-tb371fc",
            "Selected source workflow did not complete successfully")
    write_json(out / "artifact-metadata.json", metadata)
    write_json(out / "source-workflow-run.json", run)

    # plan() constructs descriptions only. Never call run_case() or main().
    scripts = args.qemu_source / "tb371fc/scripts"
    sys.path.insert(0, str(scripts))
    spec = importlib.util.spec_from_file_location("tsens_prior_ci_judge", scripts / "ci_device_tests.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    cases = module.plan(SimpleNamespace(qemu=out / "qemu-system-aarch64",
                                      build_dir=out / "unused-build", suite="components", kernel=None),
                        out / "unused-plan")
    require(len(cases) == 112, "Pinned public component plan differs")
    selected = [(index, case) for index, case in enumerate(cases)
                if case.name == "tsens24xx-reference"]
    require(len(selected) == 1 and selected[0][0] == 74, "Pinned TSENS case position differs")
    index, case = selected[0]
    prefix = f"tb371fc-results/components/{index:02d}-{case.name}/"
    extraction = {
        "qemu-build/qemu-system-aarch64": ("qemu-system-aarch64", ELF_ID["bytes"]),
        "tb371fc-results/components/result.json": ("component/all-components.json", 4 * 1024 * 1024),
        prefix + "case.json": ("component/case.json", 1024 * 1024),
        prefix + "stdout.log": ("component/stdout.log", 4 * 1024 * 1024),
        prefix + "stderr.log": ("component/stderr.log", 1024 * 1024),
        prefix + "fixtures/data/result.json": ("component/result.json", 4 * 1024 * 1024),
    }
    report["selected_members"] = []
    with zipfile.ZipFile(args.archive) as archive:
        for member, (relative, cap) in extraction.items():
            raw = selected_member(archive, member, cap)
            with (out / relative).open("xb") as stream:
                stream.write(raw)
            report["selected_members"].append({"member": member, "output": relative, **raw_identity(raw)})
    elf = out / "qemu-system-aarch64"
    require(identity(elf) == ELF_ID, "Selected tested ELF differs")
    with elf.open("rb") as stream:
        header = stream.read(20)
    require(header[:6] == b"\x7fELF\x02\x01" and struct.unpack_from("<H", header, 18)[0] == 62,
            "Selected QEMU is not an x86_64 ELF")
    elf.chmod(0o500)
    global_result = read_json(out / "component/all-components.json")
    require(global_result.get("suite") == "components"
            and global_result.get("source_commit") == QEMU_COMMIT
            and global_result.get("source_dirty") is False
            and global_result.get("runner_sha256") == QEMU_FILES["tb371fc/scripts/ci_device_tests.py"]
            and global_result.get("qemu_sha256") == ELF_ID["sha256"]
            and global_result.get("qemu_unchanged") is True
            and global_result.get("passed") is True
            and type(global_result.get("expected_gates")) is int and global_result["expected_gates"] == 112
            and type(global_result.get("passed_gates")) is int and global_result["passed_gates"] == 112,
            "Prior component aggregate binding differs")
    gates = global_result.get("gates")
    require(isinstance(gates, list) and len(gates) == 112
            and [row.get("name") for row in gates] == [entry.name for entry in cases]
            and all(row.get("passed") is True and type(row.get("exit_code")) is int
                    and row["exit_code"] == 0 and row.get("timed_out", False) is False
                    for row in gates), "Prior gate completion differs")
    original_case = read_json(out / "component/case.json")
    require(original_case == gates[index], "Selected case differs from original aggregate")
    result_path = out / "component/result.json"
    result = read_json(result_path)
    require(result == read_json(out / "component/stdout.log")
            and result.get("qemu_sha256") == ELF_ID["sha256"]
            and result.get("script_sha256") == QEMU_FILES["tb371fc/tests/test_tsens24xx.py"],
            "TSENS result/output/script/ELF binding differs")
    judged = module.judge(replace(case, result=str(result_path)), out / "component/stdout.log")
    require(judged == original_case.get("verified") and judged.get("check_count") == 42,
            "Pinned prior42 judge differs from the actual successful CI case")
    report["component_verification"] = judged
    report["component_execution_repeated"] = False
    report["guest_executed"] = False
    report["prior_component_checks"] = result["checks"]
    report["prior_migration_lengths"] = {key: len(result[key]) for key in case.expected_lengths}
    contract = {
        "schema": "tb371fc-qemu-artifact-contract-v1", "repository": "cyjin-yl/qemu-tb371fc",
        "source_commit": QEMU_COMMIT, "source_tree": QEMU_TREE,
        "qemu_bytes": ELF_ID["bytes"], "qemu_sha256": ELF_ID["sha256"],
        "board_sha256": QEMU_FILES["hw/arm/lenovo-tb371fc.c"],
        "model_only_sha256": QEMU_FILES["tb371fc/scripts/model_only.py"],
    }
    write_json(out / "qemu-artifact-contract.json", contract)
    report["contract"] = identity(out / "qemu-artifact-contract.json")
    report["qemu"] = ELF_ID
    report["passed"] = True


def finish(args, report):
    out = args.output
    before = read_json(out / "prepare.json")
    require(before.get("schema") == report["schema"] and before.get("phase") == "prepare"
            and before.get("passed") is True
            and before.get("component_verification", {}).get("check_count") == 42,
            "Artifact preparation did not pass")
    for field in ("orchestrator", "workflow_commit", "workflow_run_id", "workflow_run_attempt",
                  "workflow_event", "workflow_ref", "workflow_repository"):
        require(before.get(field) == report[field], "Orchestration identity changed: " + field)
    report["sources"] = source_snapshot(args)
    require(report["sources"] == before["sources"], "Pinned source changed during the workflow")
    require(identity(before["archive"]["path"]) == ZIP_ID, "Original ZIP changed")
    require(identity(out / "qemu-system-aarch64") == ELF_ID, "Extracted ELF changed")
    require(identity(out / "qemu-artifact-contract.json") == before["contract"], "Contract changed")
    for item in before["selected_members"]:
        require(identity(out / item["output"]) == {key: item[key] for key in ("bytes", "sha256")},
                "Retained prior component original changed")
    build, launch, run = (read_json(out / name) for name in
                          ("inputs/build.json", "guest/launch.json", "guest/run.json"))
    require(build.get("profile") == PROFILE and build.get("build_completed") is True
            and build.get("guest_started") is False and build.get("kernel_rebuilt") is False
            and build.get("modules_rebuilt") is False
            and build.get("tsens_reference_configuration") == CONFIGURATION,
            "Independent explicit TSENS input build differs")
    for name, expected in build["artifacts"].items():
        require(identity(out / "inputs" / name) == expected, "New CI input changed: " + name)
    for name in ("guest_checks_completed", "guest_kernel_boot_observed", "guest_pid1_observed",
                 "qemu_launch_attempted", "qemu_binary_unchanged", "observation_artifacts_verified_unchanged"):
        require(run.get(name) is True, "Actual consumer did not complete: " + name)
    require(type(run.get("qemu_exit_code")) is int and run["qemu_exit_code"] == 0
            and run.get("profile") == PROFILE and run.get("qemu") == ELF_ID
            and run.get("qemu_source_commit") == QEMU_COMMIT and run.get("qemu_source_tree") == QEMU_TREE
            and run.get("host_hardware_forwarding") is False and run.get("physical_hardware_tested") is False
            and run.get("tsens_reference_configuration") == CONFIGURATION
            and type(run.get("checks")) is int and run["checks"] == 184,
            "Actual run identity or inherited completion differs")
    require(launch.get("qemu") == ELF_ID and launch.get("qemu_source_commit") == QEMU_COMMIT
            and launch.get("qemu_source_tree") == QEMU_TREE
            and launch.get("guard_validated_argv") == run.get("guard_validated_argv")
            and launch.get("argv") == run.get("argv")
            and launch.get("launch_artifacts") == run.get("launch_artifacts"), "Retained launch differs")
    require(identity(out / "guest/executable/qemu") == ELF_ID, "Executed retained ELF changed")
    names = {"Image", "initramfs.cpio.gz", "consumer.dtb", "round17-baseline.dtb"}
    require(set(run["launch_artifacts"]) == names, "Retained launch names differ")
    for name in names:
        require(identity(out / "guest/launch-artifacts" / name) == build["artifacts"][name],
                "Actual launch input differs from the new CI build")
    for name, observed in (("guest/serial.log", run["serial"]),
                           ("guest/pdc-mmio.log", run["pdc_trace_artifact"])):
        require(identity(out / name) == {key: observed[key] for key in ("bytes", "sha256")},
                "Retained whole-run observation differs")
    observed, traced = run["tsens_reference"], run["tsens_reference_trace"]
    require(observed["zone_count"] == 25 and observed["explicit_sysfs_read_operations"] == 25
            and observed["records"] == 58 and observed["checks"] == 5
            and traced["all_observed_status_valid"] is True and traced["channel_coverage"] == 25
            and traced["invalid_status_reads"] == 0 and traced["initialization_observed"] is True,
            "TSENS full-profile result differs")
    report.update(
        passed=True, guest_executed=True, component_execution_repeated=False,
        profile=PROFILE, configuration=CONFIGURATION, qemu=ELF_ID,
        inherited_checks=run["checks"], inherited_observations=run["observations"],
        inherited_metadata_checks=run["metadata_request_checks"],
        tsens=observed, tsens_trace=traced,
        pdc=run["pdc_mmio"], llcc=run["llcc_mmio"],
        adc5_inventory=run["adc5_28_inventory"], adc5_probe=run["adc5_28_probe_trace"],
        adc5_events=run["adc5_multi_events"], adc5_trace=run["adc5_multi_event_trace"],
        new_build_artifacts=build["artifacts"], kernel_rebuilt=False, modules_rebuilt=False,
        identical_to_prior_private_build_claimed=False, source_and_artifacts_unchanged=True,
    )
    report["retained_receipts"] = {
        name: identity(out / name) for name in
        ("prepare.json", "inputs/build.json", "guest/launch.json", "guest/run.json",
         "guest/serial.log", "guest/pdc-mmio.log", "qemu-artifact-contract.json")
    }
    serial = (out / "guest/serial.log").read_text(encoding="utf-8")
    report["tsens_serial_records"] = [
        line for line in serial.splitlines() if "TB371FC_TSENS_REFERENCE_V1" in line]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("prepare", "finish"))
    parser.add_argument("--qemu-source", type=Path, required=True)
    parser.add_argument("--linux-repo", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--metadata", type=Path)
    parser.add_argument("--run-metadata", type=Path)
    args = parser.parse_args()
    if not __debug__ or sys.version_info < (3, 11):
        parser.error("Use Python3.11+ without optimization")
    args.qemu_source = args.qemu_source.resolve()
    args.linux_repo = args.linux_repo.resolve()
    args.output = args.output.resolve()
    if args.phase == "prepare" and any(getattr(args, name) is None
                                       for name in ("archive", "metadata", "run_metadata")):
        parser.error("prepare requires archive, metadata and run-metadata")
    report = {
        "schema": "tb371fc-tsens-artifact-runtime-ci-v1", "phase": args.phase, "passed": False,
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "qemu_source_commit": QEMU_COMMIT, "qemu_source_tree": QEMU_TREE,
        "linux_source_commit": LINUX_COMMIT, "linux_source_tree": LINUX_TREE,
        "source_run_id": RUN_ID, "source_artifact_id": ARTIFACT_ID,
        "orchestrator": identity(Path(__file__)),
        "workflow_commit": os.environ.get("GITHUB_SHA"),
        "workflow_run_id": os.environ.get("GITHUB_RUN_ID"),
        "workflow_run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
        "workflow_event": os.environ.get("GITHUB_EVENT_NAME"),
        "workflow_ref": os.environ.get("GITHUB_REF"),
        "workflow_repository": os.environ.get("GITHUB_REPOSITORY"),
        "physical_hardware_tested": False, "physical_temperature_accuracy_qualified": False,
        "sample_freshness_qualified": False, "thermal_irq_delivery_qualified": False,
        "watchdog_events_qualified": False, "macos_boot_qualified": False,
        "complete_board_qualified": False, "host_hardware_forwarding": False,
    }
    status = 1
    try:
        require(report["workflow_repository"] == "cyjin-yl/qemu-tb371fc"
                and report["workflow_event"] == "push" and report["workflow_run_attempt"] == "1"
                and report["workflow_ref"] == "refs/heads/codex/tsens-runtime-ci-20261211-847964cc"
                and isinstance(report["workflow_run_id"], str)
                and re.fullmatch(r"[1-9][0-9]*", report["workflow_run_id"])
                and isinstance(report["workflow_commit"], str)
                and re.fullmatch(r"[0-9a-f]{40}", report["workflow_commit"]),
                "This receipt requires the selected first normal-push run")
        orchestration = Path(__file__).resolve().parents[2]
        require(git(orchestration, "rev-parse", "HEAD") == report["workflow_commit"]
                and not git(orchestration, "status", "--porcelain", "--untracked-files=no"),
                "Orchestration checkout differs from the actual workflow commit")
        (prepare if args.phase == "prepare" else finish)(args, report)
        status = 0
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, zipfile.BadZipFile) as error:
        report["passed"] = False
        report["error"] = {"type": type(error).__name__, "message": str(error)}
    finally:
        report["completed_utc"] = datetime.now(timezone.utc).isoformat()
        if args.output.is_dir():
            write_json(args.output / ("prepare.json" if args.phase == "prepare" else "result.json"), report)
        print(json.dumps(report, sort_keys=True))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
