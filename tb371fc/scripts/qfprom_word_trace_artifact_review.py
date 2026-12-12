#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Read five pinned #192 members and describe retained QFPROM trace events.

This imports no artifact code and executes no guest, ELF, module or validator.
The original runtime stays failed. Generic MMIO trace events have no MemTxResult;
this report is a bounded data observation, not a fuse, GPU or migration verdict.
The snapshot/API/ZIP boundary follows native_l3_window_artifact_review.py at
90c5cd822ae6c3b5972ed18b9c5004d7105de424, without its Linux validator import.
"""
import argparse
from collections import deque
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import zipfile

REPOSITORY = "cyjin-yl/qemu-tb371fc"
REPOSITORY_ID = 1468024382
SOURCE_RUN = 48952532845
SOURCE_JOB = 150562912260
SOURCE_HEAD = "b48dcc513dddf9cdc033c0c1fe39f230d0807e97"
SOURCE_TREE = "d7e00c213f91c0a513f4b87fa656293fe4e90f86"
SOURCE_BRANCH = "codex/native-mdss-qfprom-word-runtime-20261212-847964cc"
READER_BRANCH = "refs/heads/codex/qfprom-word-trace-review-20261212-847964cc"
ARTIFACT_ID = 16607965752
ARTIFACT_NAME = "tb371fc-cpufreq-runtime-" + SOURCE_HEAD + "-1"
ZIP_PIN = {"bytes": 17921856,
           "sha256": "d3c46ed7ab0005dc717fc6eef815493b099dd788aa80f6f3ec6e8bef2ae55786"}
# Logical names never contain PREFIX. The central directory must contain each
# exact PREFIX + name once; no basename/suffix search or alternate-root fallback.
PREFIX = "cpufreq-runtime/"
MEMBER_PINS = {
    "prepare.json": {"bytes": 96519,
        "sha256": "97a3736349a9714c5c755b3dacb7227b4727de7cde41d4b2651d04567381fecb"},
    "inputs/build.json": {"bytes": 87595,
        "sha256": "51bcba208d390abbe9b73c0a91719c48b3be4fdde554d42bc2fab5f557f0e3f3"},
    "guest/launch.json": {"bytes": 100959,
        "sha256": "7a6497136b21a82d8f89241f50becea2969bd55769d8fc0a308f1881219b36d6"},
    "guest/run.json": {"bytes": 198386,
        "sha256": "7f69ecf7b584760218f3d9e0f167c381c74b123e7225d66b49ebc9d99ee0d8b5"},
    "guest/pdc-mmio.log": {"bytes": 25123024,
        "sha256": "774fd89491f84d0f450a6d386ea3487199dd94f697d4d9a269b2540478e59b6f"},
}
JSON_NAMES = ("prepare.json", "inputs/build.json", "guest/launch.json", "guest/run.json")
TRACE_NAME = "guest/pdc-mmio.log"
TRACE_LF_COUNT = 257530
MIB = 1024 * 1024
TRACE_LIMIT = 64 * MIB
REPORT_LIMIT = 128 * 1024
LINE_LIMIT = 512
FIRST_SAMPLES = 8
LAST_SAMPLES = 8
PROFILE = "mm8013-ktz-pdc-llcc-adc5-28-tsens-cpufreq-reference-v1"
MODULE_PROFILE = "usb-qce-hash-bwmon-msm28-v1"
L3_ERROR = ("selected CPU transition lacks the derived L3 request; "
            "unresolved ICC sync floor is not a pass")
DIAGNOSTIC_PREFIX = L3_ERROR + "; diagnostic="
DIAGNOSTIC_SCHEMA = "tb371fc-cpufreq-l3-failed-window-v1"
HELPER_PATH = "scripts/research/system-kernel/research7-rpmh-clock/mm8013_ktz_consumer.py"
HELPER_PIN = {"bytes": 431919,
              "sha256": "9c15cfa9604ae4085dbd5c630767219881b0cfd3b25fe975605a239f72b30400"}
SOURCE_PINS = {
    "qemu_source_commit": "4409e9e210450043bd01065cbf1c2e7ce7e553c3",
    "qemu_source_tree": "76e346fc0c97fffb092a4a4701c666de289793f1",
    "linux_source_commit": "98f336e61974178b51409e2a2293366c8302c6ad",
    "linux_source_tree": "33a16314fd75eefc2c834b618a9f5c24b5a56598",
    "source_run_id": 48920499052, "source_artifact_id": 16593444802,
    "bundle_source_run_id": 48927474934, "bundle_source_artifact_id": 16597867130,
    "bundle_pr_head_commit": "eb23375ba8ec70c25f2c88070dbb4bc3ffa6511d",
    "bundle_actual_producer_commit": "3e2016f2803e297b1160a1d6e00bd78d82e13c30",
    "bundle_actual_producer_tree": "23845970ad07946e13fb40bfb435d80b6c91d2f3",
    "bundle_kernel_source_commit": "920e1db2525283d98831803c4be2ee217c396aa6",
}
WORD_SOURCES = {
    "hw/misc/qcom-sm8250-qfprom-gpu.c": {"bytes": 14206,
        "sha256": "b8f73818274494fb5cd095494cbcc62ec69019fdfb5480f8d5565b7415985bfc"},
    "include/hw/misc/qcom-sm8250-qfprom-gpu.h": {"bytes": 667,
        "sha256": "e504ecec5d8bfec64baa2985e68a7e65947f6547795a6e22376b053906767620"},
    "tb371fc/docs/qfprom-gpu-physical-observation-20261129.json": {"bytes": 2049,
        "sha256": "fd6a36c4777cfd04da04ac01c279134854b20a2ddc9d5921690a3dad2054648a"},
    "tb371fc/docs/qfprom-gpu-mainline-word-reference-policy.json": {"bytes": 2989,
        "sha256": "7aede0d7ee51979955c975313d8ab6c677b9a81cd727b4e0a006ecd06cd97367"},
}
# These are fixed public source references, not files read from this artifact.
TRACE_SOURCE_CONTRACT = {
    "system/memory.c": {"bytes": 118660,
        "sha256": "09a3c9c186629f082f63b50b3ee7c54366c37a62584f6d9f897980cd276aca13"},
    "system/trace-events": {"bytes": 4503,
        "sha256": "76981e7ec02d80502473d44aaac37be7501d9b25064ea57f09197fb0b50d852c"},
    "scripts/tracetool/backend/log.py": {"bytes": 1691,
        "sha256": "9fe110b96a385766a34deb584239ff4a4e603de97f9d5dc14fe3a54667746965"},
}
BOOL_FIELDS = (
    "passed", "build_completed", "guest_started", "qemu_launch_attempted",
    "qemu_binary_unchanged", "guest_kernel_boot_observed", "guest_pid1_observed",
    "guest_checks_completed", "source_and_artifacts_unchanged",
    "observation_artifacts_verified_unchanged", "physical_hardware_tested",
    "host_hardware_forwarding", "verification_completed", "checks_passed",
    "complete_board_qualified", "icc_sync_state_qualified",
)
FALSE_SCOPE = (
    "original_source_passed", "original_runtime_requalified",
    "legacy184_independently_revalidated", "cpu_l3_qualified",
    "complete_board_qualified", "sync_floor_cause_proven",
    "memtx_result_observed", "qom_counters_observed",
    "physical_word_observed", "calibration_observed",
    "native_gpu_qualified", "physical_hardware_tested",
    "word_mode_migration_or_snapshots_supported",
    "actual_pre_word_compatibility_qualified", "same_round_migration_qualified",
    "payload_execution_performed", "guest_rerun_performed",
    "cms_or_depmod_reverification_performed", "bundle_payloads_or_qemu_elf_read",
    "serial_or_other_trace_read", "raw_log_emitted",
)
SPEED_REGION = b"qcom-sm8250-qfprom-gpu.speed-bin-guard"
SLOPE_REGION = b"qcom-sm8250-qfprom-gpu.isense-slope-guard"
TARGET_PA = 0x784198
SELECTED_WORD = 0x40000000
MMIO_LINE = re.compile(
    rb"memory_region_ops_(read|write) cpu (-?[0-9]{1,10}) mr 0x[0-9a-f]{1,16} "
    rb"addr 0x([0-9a-f]{1,16}) value 0x([0-9a-f]{1,16}) size ([0-9]{1,10}) "
    rb"name '([^'\x00-\x20\x7f-\xff]{1,160})'")
REJECTION_LINE = re.compile(
    rb"qcom-sm8250-qfprom-gpu: rejected (read|write) "
    rb"cell=(speed-bin-word|speed-bin|isense-slope) "
    rb"offset=0x([0-9a-f]{1,16}) size=([0-9]{1,10})")


def require(condition, label):
    if not condition:
        raise ValueError(label)


def identity(raw):
    return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def snapshot(path, maximum):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        require(stat.S_ISREG(before.st_mode) and 0 < before.st_size <= maximum, "snapshot-file")
        raw = stream.read(maximum + 1)
        after = os.fstat(stream.fileno())
    fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
    require(all(getattr(before, key) == getattr(after, key) for key in fields)
            and len(raw) == after.st_size <= maximum, "snapshot-changed")
    return raw


def object_json(raw):
    def pairs(items):
        value = {}
        for key, item in items:
            require(key not in value, "duplicate-json-key")
            value[key] = item
        return value
    def constant(_value):
        raise ValueError("nonfinite-json-number")
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=constant)
    require(type(value) is dict, "json-object-required")
    return value


def pair(value):
    require(type(value) is dict and type(value.get("bytes")) is int and value["bytes"] >= 0
            and type(value.get("sha256")) is str
            and re.fullmatch(r"[0-9a-f]{64}", value["sha256"]), "identity-schema")
    return {"bytes": value["bytes"], "sha256": value["sha256"]}


def same_json(left, right):
    return json.dumps(left, sort_keys=True, separators=(",", ":"), allow_nan=False) == \
        json.dumps(right, sort_keys=True, separators=(",", ":"), allow_nan=False)


def api_binding(run, artifact, job):
    require(type(run.get("id")) is int and run["id"] == SOURCE_RUN
            and run.get("head_sha") == SOURCE_HEAD and run.get("head_branch") == SOURCE_BRANCH
            and type(run.get("run_attempt")) is int and run["run_attempt"] == 1
            and run.get("event") == "push" and run.get("status") == "completed"
            and run.get("conclusion") == "failure"
            and run.get("path") == ".github/workflows/cpufreq-artifact-runtime.yml"
            and type(run.get("repository")) is dict
            and run["repository"].get("full_name") == REPOSITORY
            and type(run["repository"].get("id")) is int
            and run["repository"]["id"] == REPOSITORY_ID
            and type(run.get("head_commit")) is dict
            and run["head_commit"].get("id") == SOURCE_HEAD
            and run["head_commit"].get("tree_id") == SOURCE_TREE, "source-run-api")
    require(type(artifact.get("id")) is int and artifact["id"] == ARTIFACT_ID
            and artifact.get("name") == ARTIFACT_NAME and artifact.get("expired") is False
            and type(artifact.get("size_in_bytes")) is int
            and artifact["size_in_bytes"] == ZIP_PIN["bytes"]
            and artifact.get("digest") == "sha256:" + ZIP_PIN["sha256"], "artifact-api")
    association = artifact.get("workflow_run")
    require(type(association) is dict and type(association.get("id")) is int
            and association["id"] == SOURCE_RUN and association.get("head_sha") == SOURCE_HEAD
            and association.get("head_branch") == SOURCE_BRANCH
            and type(association.get("repository_id")) is int
            and association["repository_id"] == REPOSITORY_ID
            and type(association.get("head_repository_id")) is int
            and association["head_repository_id"] == REPOSITORY_ID, "artifact-run-association")
    require(type(job.get("id")) is int and job["id"] == SOURCE_JOB
            and type(job.get("run_id")) is int and job["run_id"] == SOURCE_RUN
            and job.get("head_sha") == SOURCE_HEAD and job.get("status") == "completed"
            and job.get("name") == "pinned-cpufreq-runtime"
            and job.get("conclusion") == "failure", "source-job-api")
    return {"run_id": SOURCE_RUN, "job_id": SOURCE_JOB, "head": SOURCE_HEAD,
            "tree_from_run_api": SOURCE_TREE, "attempt": 1, "event": "push",
            "original_conclusion": "failure", "artifact_id": ARTIFACT_ID,
            "artifact_name": ARTIFACT_NAME}


def open_archive(raw):
    require(identity(raw) == ZIP_PIN, "zip-identity")
    archive = zipfile.ZipFile(io.BytesIO(raw), "r")
    names, expanded, regular = set(), 0, 0
    infos = archive.infolist()
    require(0 < len(infos) <= 128, "zip-entry-count")
    for item in infos:
        name = item.filename
        clean = name[:-1] if item.is_dir() else name
        parts = clean.split("/")
        require(clean and not name.startswith("/") and "\\" not in name
                and all(part not in ("", ".", "..") for part in parts)
                and all(32 <= ord(char) < 127 for char in name)
                and parts[0] in ("cpufreq-runtime", "cpufreq-fetch")
                and name not in names and not item.flag_bits & 1, "zip-entry-name")
        names.add(name)
        mode = stat.S_IFMT(item.external_attr >> 16)
        require(mode in ((0, stat.S_IFDIR) if item.is_dir() else (0, stat.S_IFREG)),
                "zip-entry-type")
        require(0 <= item.file_size <= 128 * MIB, "zip-entry-size")
        expanded += item.file_size
        regular += not item.is_dir()
        require(expanded <= 512 * MIB, "zip-expanded-budget")
    require(all(PREFIX + name in names and not archive.getinfo(PREFIX + name).is_dir()
                for name in MEMBER_PINS), "selected-members-missing")
    return archive, {"regular_files": regular, "entries": len(infos),
                     "expanded_bytes_declared": expanded, "extraction_performed": False}


def member(archive, name, cap):
    item = archive.getinfo(PREFIX + name)
    require(not item.is_dir() and 0 <= item.file_size <= cap, "selected-member-size")
    with archive.open(item, "r") as stream:
        raw = stream.read(cap + 1)
        require(stream.read(1) == b"", "selected-member-tail")
    require(len(raw) == item.file_size <= cap, "selected-member-length")
    return raw


def finite_flags(value):
    require(type(value) is dict, "flags-object")
    result = {}
    for name in BOOL_FIELDS:
        if name not in value:
            result[name] = {"present": False}
        else:
            require(type(value[name]) is bool, "original-flag-type")
            result[name] = {"present": True, "value": value[name]}
    if "qemu_exit_code" in value:
        require(type(value["qemu_exit_code"]) is int
                and -(2**31) <= value["qemu_exit_code"] < 2**31, "original-exit-type")
        result["qemu_exit_code"] = {"present": True, "value": value["qemu_exit_code"]}
    else:
        result["qemu_exit_code"] = {"present": False}
    return result


def original_fd_binding(launch, run):
    """Report existing declarations; do not reopen any original guest descriptor."""
    def descriptors(record):
        leaves = record.get("launch_fds")
        require(type(leaves) is dict and set(leaves) ==
                {"Image", "initramfs.cpio.gz", "consumer.dtb", "round17-baseline.dtb"},
                "original-launch-descriptor-roles")
        values = [record.get("qemu_fd"), *leaves.values(),
                  record.get("ufs_fixture_fd"), record.get("usb_model_input_fd")]
        require(all(type(value) is int and value >= 0 for value in values)
                and len(values) == len(set(values)) == 7, "original-seven-descriptors")
        return {"qemu_fd": values[0], "launch_fds": leaves,
                "ufs_fixture_fd": values[-2], "usb_model_input_fd": values[-1]}
    before, after = descriptors(launch), descriptors(run)
    require(same_json(before, after), "original-launch-run-descriptors")
    return {"declared_count": 7, "launch_and_run_agree": True,
            "descriptors_reopened_by_reader": False}


def expected_selection():
    return {
        "schema": "tb371fc-native-qfprom-word-reference-v1",
        "selection_kind": "explicit-synthetic-reference-word",
        "word_literal": "0x40000000",
        "model_parameters": {"qfprom-gpu-enabled": "on",
                             "qfprom-gpu-speed-bin-word": "0x40000000"},
        "known_field_mask": "0xe0000000", "known_field_value": "0x40000000",
        "unknown_physical_mask": "0x1fffffff", "synthetic_zero_mask": "0x1fffffff",
        "decoded_named_cell_value": 2, "automatic_word_generation_or_padding": False,
        "source_commit": SOURCE_PINS["qemu_source_commit"],
        "source_identities": {name: dict(value) for name, value in WORD_SOURCES.items()},
        "source_identity_scope": "fixed declarations; runtime must read and retain these four sources",
        "historical_policy_status": "draft_for_review_not_a_native_run_selection",
        "historical_policy_native_value_selected": False,
        "legacy_byte_or_slope_selected": False,
        "physical_word_observed": False, "calibration_observed": False,
        "native_gpu_qualified": False, "physical_hardware_tested": False,
        "word_mode_migration_or_snapshots_supported": False,
        "actual_pre_word_compatibility_qualified": False,
    }


def observation_identity(raw):
    require(type(raw) is bytes, "trace-bytes-required")
    return {**identity(raw), "line_count": raw.count(b"\n") +
            int(bool(raw) and not raw.endswith(b"\n")),
            "ends_with_newline": raw.endswith(b"\n"), "max_bytes": TRACE_LIMIT}


def original_trace_binding(run, raw):
    observed = observation_identity(raw)
    snapshots = run.get("observation_snapshot_identities")
    failures = run.get("failure_observation_artifacts")
    require(type(snapshots) is dict and type(failures) is dict,
            "original-observation-objects")
    require(same_json(snapshots.get("trace"), observed), "attempted-trace-identity")
    retained = failures.get("trace")
    require(type(retained) is dict and set(retained) == set(observed) | {"qualified"}
            and retained.get("qualified") is False
            and same_json({key: retained[key] for key in observed}, observed),
            "failure-trace-identity")
    require(same_json(run.get("pdc_trace_artifact"), retained), "retained-trace-alias")
    return {"identity": observed, "original_qualified": False,
            "attempted_snapshot_matches": True, "failure_retention_matches": True,
            "run_alias_matches": True}


def original_word_argv(launch, run):
    """Inspect selected declarations only; do not execute or re-run the guard."""
    for field in ("argv", "guard_validated_argv"):
        argv = launch.get(field)
        require(type(argv) is list and 0 < len(argv) <= 512
                and all(type(word) is str and 0 < len(word) <= 16384 for word in argv)
                and same_json(run.get(field), argv), "launch-run-argv-association")
        require(argv.count("-machine") == 1, "original-machine-argument")
        index = argv.index("-machine")
        require(index + 1 < len(argv), "original-machine-value")
        machine = argv[index + 1].split(",")
        require(machine[0] == "tb371fc", "original-machine-type")
        word_fields = [item for item in machine[1:] if item.startswith("qfprom-")]
        require(sorted(word_fields) == [
            "qfprom-gpu-enabled=on", "qfprom-gpu-speed-bin-word=0x40000000"],
            "original-qfprom-machine-selection")
        require(not any("qcom-sm8250-qfprom-gpu." in item for item in argv),
                "unexpected-qfprom-global-override")
        require("-qmp" not in argv and "-qmp-pretty" not in argv
                and argv.count("-monitor") == 1
                and argv.index("-monitor") + 1 < len(argv)
                and argv[argv.index("-monitor") + 1] == "none",
                "original-no-qom-control-channel")
        require(argv.count("-d") == 1 and argv.index("-d") + 1 < len(argv),
                "original-trace-log-options")
        logging = argv[argv.index("-d") + 1].split(",")
        require(all(logging.count(flag) == 1 for flag in (
            "unimp", "guest_errors", "trace:memory_region_ops_read",
            "trace:memory_region_ops_write")), "original-trace-events")
    return {"launch_and_run_agree": True, "two_explicit_machine_properties": True,
            "read_and_write_trace_declared": True, "guest_error_log_declared": True,
            "qom_control_channel_declared": False,
            "original_argv_emitted": False, "guard_reexecuted": False}


def original_records(prepare, build, launch, run, trace_identity):
    require(prepare.get("schema") == "tb371fc-cpufreq-artifact-runtime-ci-v1"
            and prepare.get("workflow_commit") == SOURCE_HEAD
            and prepare.get("workflow_run_id") == str(SOURCE_RUN)
            and prepare.get("workflow_run_attempt") == "1"
            and prepare.get("workflow_event") == "push"
            and prepare.get("workflow_ref") == "refs/heads/" + SOURCE_BRANCH
            and prepare.get("workflow_repository") == REPOSITORY
            and prepare.get("phase") == "prepare" and prepare.get("passed") is True,
            "retained-prepare-run-association")
    for name, expected in SOURCE_PINS.items():
        require(same_json(prepare.get(name), expected), "prepare-source-cohort")
    sources = prepare.get("sources")
    require(type(sources) is dict, "prepare-sources-object")
    for side in ("linux", "qemu"):
        source = sources.get(side)
        require(type(source) is dict
                and source.get("commit") == SOURCE_PINS[side + "_source_commit"]
                and source.get("tree") == SOURCE_PINS[side + "_source_tree"]
                and type(source.get("files")) is dict, "prepare-source-snapshot")
    require(pair(sources["linux"]["files"].get(HELPER_PATH)) == HELPER_PIN,
            "original-helper-source-identity")
    require(all(record.get("profile") == PROFILE for record in (build, launch, run))
            and build.get("build_completed") is True
            and launch.get("guest_checks_completed") is False
            and run.get("guest_checks_completed") is False, "original-runtime-profile-flags")
    native = run.get("native_qce_bwmon_configuration")
    require(type(native) is dict and native.get("schema") == "tb371fc-native-qce-bwmon-v1"
            and native.get("module_profile") == MODULE_PROFILE
            and type(native.get("module_count")) is int and native["module_count"] == 28
            and type(native.get("outer_qemu_timeout_seconds")) is int
            and native["outer_qemu_timeout_seconds"] == 600
            and all(same_json(record.get("native_qce_bwmon_configuration"), native)
                    for record in (prepare, build, launch)), "original-native-configuration")
    require(all(same_json(record.get("pdc_trace_file_limit_bytes"), TRACE_LIMIT)
                for record in (launch, run)), "original-trace-budget")
    selection = expected_selection()
    for record in (prepare, build, launch, run):
        require(same_json(record.get("native_qfprom_word_reference"), selection),
                "qfprom-selection-conflict")
    require("native_qfprom_word_reference_sources" not in build
            and "native_qfprom_word_reference_retention" not in build
            and "native_qfprom_word_reference_retention" not in launch,
            "unearned-build-launch-retention")
    for record in (prepare, launch, run):
        require(same_json(record.get("native_qfprom_word_reference_sources"), WORD_SOURCES),
                "qfprom-observed-source-conflict")
    retention = {"verified": True, "source_count": 4}
    for record in (prepare, run):
        require(same_json(record.get("native_qfprom_word_reference_retention"), retention),
                "qfprom-producer-retention")
    error = run.get("error")
    require(type(error) is str and error.isascii() and len(error) <= 4096
            and error.startswith(DIAGNOSTIC_PREFIX), "original-strict-l3-prefix")
    diagnostic = object_json(error[len(DIAGNOSTIC_PREFIX):].encode("ascii"))
    require(diagnostic.get("schema") == DIAGNOSTIC_SCHEMA
            and all(diagnostic.get(name) is False for name in (
                "qualified", "sync_floor_cause_proven", "effective_l3_clock_verified"))
            and same_json(diagnostic.get("trace"), trace_identity)
            and same_json(diagnostic.get("trace_file_limit_bytes"), TRACE_LIMIT),
            "original-strict-l3-declaration")
    children = {}
    for name in ("ufs_reference", "usb_reference", "qce_native_hash", "bwmon_native", "mdss_native"):
        if name not in run:
            children[name] = {"present": False}
        else:
            require(type(run[name]) is dict, "original-child-type")
            children[name] = {"present": True, "flags": finite_flags(run[name])}
    return {
        "source_cohort_from_prepare": {name: prepare[name] for name in SOURCE_PINS},
        "original_helper_declared_identity": HELPER_PIN,
        "qfprom_selection": selection,
        "original_four_source_observations": WORD_SOURCES,
        "original_source_retention_declaration": retention,
        "original_source_files_reread_by_this_reader": False,
        "original_flags": {name: finite_flags(value) for name, value in
                           (("prepare", prepare), ("build", build), ("launch", launch), ("run", run))},
        "original_independent_child_flags": children,
        "original_limits": {"outer_qemu_timeout_seconds": 600,
                            "trace_file_limit_bytes": TRACE_LIMIT,
                            "descriptor_binding": original_fd_binding(launch, run)},
        "original_argv_binding": original_word_argv(launch, run),
        "original_error": {"fixed_prefix": L3_ERROR, "identity": identity(error.encode("ascii")),
                           "schema": DIAGNOSTIC_SCHEMA,
                           "declaration_bound_to_trace": True,
                           "strict_validator_reexecuted": False},
    }


def observe_trace(raw):
    """One physical-LF scan; only complete, bounded, exact-format lines count."""
    require(type(raw) is bytes and 0 < len(raw) <= TRACE_LIMIT, "trace-budget")
    counts = {name: 0 for name in (
        "physical_lines", "complete_lf_lines", "unterminated_lines",
        "related_lines", "unparsed_related_lines", "oversize_related_lines",
        "trailing_cr_related_lines", "control_related_lines", "format_related_lines",
        "numeric_related_lines", "unterminated_related_lines",
        "matched_mmio_events", "read_events", "write_events",
        "word_read_events", "selected_word_read_events", "zero_word_read_events",
        "other_word_read_events", "target_word_write_events",
        "target_address_wrong_size", "target_address_other_region",
        "speed_region_other_address", "slope_region_events", "other_qfprom_region_events",
        "model_rejection_logs", "model_read_rejection_logs", "model_write_rejection_logs")}
    first, last = [], deque(maxlen=LAST_SAMPLES)
    sample_total = 0

    def remember(item):
        nonlocal sample_total
        sample_total += 1
        if len(first) < FIRST_SAMPLES:
            first.append(item)
        last.append(item)

    def related_hint(start, end):
        return (raw.find(b"qcom-sm8250-qfprom-gpu", start, end) >= 0
                or raw.find(b"addr 0x784198 ", start, end) >= 0)

    def invalid(kind, start, end, line):
        counts["related_lines"] += 1
        counts["unparsed_related_lines"] += 1
        counts[kind + "_related_lines"] += 1
        remember({"kind": "unparsed-related", "reason": kind,
                  "physical_lf_line": line, "line_identity": identity(memoryview(raw)[start:end])})

    start = 0
    while start < len(raw):
        newline = raw.find(b"\n", start)
        complete = newline >= 0
        end = newline + 1 if complete else len(raw)
        counts["physical_lines"] += 1
        line = counts["physical_lines"]
        counts["complete_lf_lines" if complete else "unterminated_lines"] += 1
        hint = related_hint(start, end)
        if not complete:
            if hint:
                invalid("unterminated", start, end, line)
            break
        if end - start > LINE_LIMIT:
            if hint:
                invalid("oversize", start, end, line)
            start = end
            continue
        body = raw[start:newline]
        match = MMIO_LINE.fullmatch(body)
        reject = REJECTION_LINE.fullmatch(body) if match is None else None
        if match is not None:
            direction, cpu_raw, addr_raw, value_raw, size_raw, region = match.groups()
            address, value, size, cpu = (int(addr_raw, 16), int(value_raw, 16),
                                         int(size_raw), int(cpu_raw))
            related = region.startswith(b"qcom-sm8250-qfprom-gpu") or address == TARGET_PA
            if not related:
                start = end
                continue
            if not -1 <= cpu <= 7 or size > 0xffffffff:
                invalid("numeric", start, end, line)
                start = end
                continue
            counts["related_lines"] += 1
            counts["matched_mmio_events"] += 1
            direction = direction.decode("ascii")
            counts[direction + "_events"] += 1
            region_kind = ("speed-bin-guard" if region == SPEED_REGION else
                           "isense-slope-guard" if region == SLOPE_REGION else
                           "other-qfprom-region" if region.startswith(b"qcom-sm8250-qfprom-gpu")
                           else "other-region-at-target")
            kind = "other-qfprom-mmio"
            if region == SPEED_REGION and address == TARGET_PA and size == 4:
                if direction == "read":
                    counts["word_read_events"] += 1
                    value_kind = ("selected-word" if value == SELECTED_WORD else
                                  "zero-word" if value == 0 else "other-word")
                    counts[value_kind.replace("-", "_") + "_read_events"] += 1
                    kind = value_kind + "-read"
                else:
                    counts["target_word_write_events"] += 1
                    kind = "target-word-write"
            elif address == TARGET_PA and region != SPEED_REGION:
                counts["target_address_other_region"] += 1
                kind = "other-region-at-target"
            elif region == SPEED_REGION and address == TARGET_PA:
                counts["target_address_wrong_size"] += 1
                kind = "wrong-size-at-target"
            elif region == SPEED_REGION:
                counts["speed_region_other_address"] += 1
                kind = "other-speed-region-address"
            elif region == SLOPE_REGION:
                counts["slope_region_events"] += 1
            else:
                counts["other_qfprom_region_events"] += 1
            remember({"kind": kind, "event": direction, "region_kind": region_kind,
                      "cpu_index": cpu, "address": address, "size": size, "value": value,
                      "physical_lf_line": line, "line_identity": identity(raw[start:end])})
        elif reject is not None:
            direction, cell, offset, size_raw = reject.groups()
            size = int(size_raw)
            if size > 0xffffffff:
                invalid("numeric", start, end, line)
                start = end
                continue
            direction = direction.decode("ascii")
            counts["related_lines"] += 1
            counts["model_rejection_logs"] += 1
            counts["model_" + direction + "_rejection_logs"] += 1
            remember({"kind": "model-rejection-log", "event": direction,
                      "cell": cell.decode("ascii"), "offset": int(offset, 16), "size": size,
                      "physical_lf_line": line, "line_identity": identity(raw[start:end])})
        elif hint:
            kind = ("trailing_cr" if body.endswith(b"\r") else
                    "control" if any(byte < 32 or byte >= 127 for byte in body) else "format")
            invalid(kind, start, end, line)
        start = end
    # Remove only first/last overlap by physical line. Identical events on
    # different LF lines remain distinct, even when their line SHA is equal.
    selected = {item["physical_lf_line"]: item for item in first}
    selected.update((item["physical_lf_line"], item) for item in last)
    samples = [selected[line] for line in sorted(selected)]
    return {
        "identity": observation_identity(raw), "counts": counts, "samples": samples,
        "sample_limit": FIRST_SAMPLES + LAST_SAMPLES,
        "sample_policy": "first8-and-last8-related-physical-lines",
        "sampled_related_lines": len(samples),
        "omitted_related_lines": sample_total - len(samples),
        "samples_cover_all_related_lines": sample_total == len(samples),
        "duplicate_lf_events_deduplicated": False,
        "line_identity_includes_original_lf": True,
        "all_retained_bytes_scanned": True,
        "all_related_lines_match_bounded_format": counts["unparsed_related_lines"] == 0,
        "retained_size_reaches_original_cap": len(raw) == TRACE_LIMIT,
        "trace_capture_completeness_proven": False,
        "read_trace_follows_callback_return": True,
        "write_trace_precedes_callback": True,
        "memory_access_result_in_event": False,
        "rejection_logs_paired_to_transactions": False,
        "cpu_index_is_caller_pc_or_cpufreq_domain": False,
        "zero_value_proves_memtx_error": False,
        "absence_of_rejection_logs_proves_success": False,
        "selected_word_proves_physical_fuse": False,
    }


def review_members(archive, report):
    raw_members = {name: member(archive, name, pin["bytes"])
                   for name, pin in MEMBER_PINS.items()}
    for name, raw in raw_members.items():
        require(identity(raw) == MEMBER_PINS[name], "fixed-original-member-identity")
    trace = raw_members[TRACE_NAME]
    report["fixed_original_trace_lf_matches"] = (
        trace.count(b"\n") == TRACE_LF_COUNT and trace.endswith(b"\n"))
    docs = {name: object_json(raw_members[name]) for name in JSON_NAMES}
    prepare, build, launch, run = (docs[name] for name in JSON_NAMES)
    report["members_read"] = {PREFIX + name: identity(raw)
                              for name, raw in raw_members.items()}
    report["stage"] = "original-record-bindings"
    bound = original_trace_binding(run, trace)
    report.update(original_records(prepare, build, launch, run, bound["identity"]))
    report["trace_observation_binding"] = bound
    report["trace_identity_fields"] = [
        "guest/run.json.observation_snapshot_identities.trace",
        "guest/run.json.failure_observation_artifacts.trace",
        "guest/run.json.pdc_trace_artifact",
    ]
    report["stage"] = "bounded-qfprom-trace-observation"
    report["qfprom_trace"] = observe_trace(trace)
    report["fixed_trace_source_references"] = {
        "commit": SOURCE_PINS["qemu_source_commit"], "files": TRACE_SOURCE_CONTRACT,
        "source_files_or_artifact_executables_loaded_by_reader": False,
    }


def write_report(output, report, status):
    raw = (json.dumps(report, indent=2, sort_keys=True, ensure_ascii=True,
                      allow_nan=False) + "\n").encode("ascii")
    if len(raw) > REPORT_LIMIT:
        report = {
            "schema": "tb371fc-qfprom-word-trace-artifact-review-v1",
            "diagnostic_completed": False, **{name: False for name in FALSE_SCOPE},
            "error": {"label": "finite-report-budget"},
            "unemitted_report_identity": identity(raw),
        }
        raw = (json.dumps(report, indent=2, sort_keys=True) + "\n").encode("ascii")
        status = 1
    require(len(raw) <= REPORT_LIMIT, "finite-fallback-budget")
    output.mkdir(parents=True, exist_ok=False)
    with (output / "review.json").open("xb") as stream:
        stream.write(raw)
    print(raw.decode("ascii"), end="")
    return status


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("archive", "run-metadata", "job-metadata", "artifact-metadata", "output"):
        parser.add_argument("--" + flag, type=Path, required=True)
    args = parser.parse_args(argv)
    report = {
        "schema": "tb371fc-qfprom-word-trace-artifact-review-v1",
        "diagnostic_completed": False, **{name: False for name in FALSE_SCOPE},
        "reader_workflow_commit": os.environ.get("GITHUB_SHA"),
        "reader_workflow_run": os.environ.get("GITHUB_RUN_ID"),
        "stage": "reader-environment",
        "started_utc": datetime.now(timezone.utc).isoformat(),
    }
    status, retained = 1, {}
    try:
        require(os.environ.get("GITHUB_REPOSITORY") == REPOSITORY
                and os.environ.get("GITHUB_EVENT_NAME") == "push"
                and os.environ.get("GITHUB_RUN_ATTEMPT") == "1"
                and os.environ.get("GITHUB_REF") == READER_BRANCH
                and re.fullmatch(r"[0-9a-f]{40}", os.environ.get("GITHUB_SHA", ""))
                and re.fullmatch(r"[1-9][0-9]{0,19}", os.environ.get("GITHUB_RUN_ID", "")),
                "reader-normal-data-workflow")
        for name, path in (("reader_source", Path(__file__)), ("run_api", args.run_metadata),
                           ("job_api", args.job_metadata), ("artifact_api", args.artifact_metadata)):
            retained[name] = (path, snapshot(path, 2 * MIB))
        report["stage"] = "official-source-metadata"
        run, job, artifact = (object_json(retained[name][1])
                              for name in ("run_api", "job_api", "artifact_api"))
        report["source"] = api_binding(run, artifact, job)
        report["stage"] = "fixed-archive"
        zip_raw = snapshot(args.archive, ZIP_PIN["bytes"])
        archive, zip_summary = open_archive(zip_raw)
        with archive:
            report["archive"] = {**ZIP_PIN, **zip_summary}
            review_members(archive, report)
        report["stage"] = "retention"
        for name, (path, raw) in retained.items():
            require(snapshot(path, 2 * MIB) == raw, "retained-reader-or-metadata-changed")
        require(snapshot(args.archive, ZIP_PIN["bytes"]) == zip_raw, "retained-archive-changed")
        report["retained_inputs"] = {name: identity(raw) for name, (_, raw) in retained.items()}
        report["original_archive_verified_unchanged"] = True
        report["archive_retention_scope"] = (
            "initial/final bytes agree; each read stable; no cross-open inode claim")
        require(report["qfprom_trace"]["all_related_lines_match_bounded_format"],
                "trace-related-format")
        require(report["fixed_original_trace_lf_matches"], "fixed-original-trace-lf")
        report["diagnostic_completed"] = True
        report["stage"] = "complete-data-review"
        status = 0
    except Exception as error:
        report["diagnostic_completed"] = False
        report["error"] = {"type": type(error).__name__}
        # Never expose arbitrary exceptions, paths, response bodies or raw trace.
        if type(error) is ValueError and re.fullmatch(r"[a-z0-9-]{1,96}", str(error)):
            report["error"]["label"] = str(error)
    report["completed_utc"] = datetime.now(timezone.utc).isoformat()
    return write_report(args.output, report, status)


if __name__ == "__main__":
    raise SystemExit(main())
