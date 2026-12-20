#!/usr/bin/env python3
"""Read fixed #181 data and explain its first strict CPU-to-L3 rejection.

No artifact code is imported. Only the separately pinned Linux data validator
is loaded, from its verified immutable source bytes. The original run remains
failed; this reader neither runs a guest nor requalifies that runtime.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
from types import ModuleType
import zipfile

REPOSITORY = "cyjin-yl/qemu-tb371fc"
REPOSITORY_ID = 1468024382
SOURCE_RUN = 48921865163
SOURCE_JOB = 150462770220
SOURCE_HEAD = "a2e6135409d36630d2e81a084343f95b46274bd2"
SOURCE_TREE = "aec6f2a82f19b9ddfabc3209ea20c856d261832a"
SOURCE_BRANCH = "codex/native-qce-bwmon-full-dt-runtime-20261212-847964cc"
READER_BRANCH = "refs/heads/codex/native-l3-window-data-review-20261212-847964cc"
ARTIFACT_ID = 16593681753
ARTIFACT_NAME = "tb371fc-cpufreq-runtime-" + SOURCE_HEAD + "-1"
ZIP_PIN = {"bytes": 16892395,
           "sha256": "ef00cf475e8ee9b0868dd9264acd227110560bf22aa0003b89cea85b94f0e48b"}
MEMBER_PINS = {
    "prepare.json": {"bytes": 71717,
        "sha256": "ac638a03e647cc10e7f9c0c2794a635ca96c40c0ad43555a32fd3ead6536ba91"},
    "guest/launch.json": {"bytes": 75556,
        "sha256": "4076d3aeaab30fe44aec799b7fd304a2b93e25cc6410ae1243a1b180297c8df6"},
    "guest/run.json": {"bytes": 166682,
        "sha256": "9aea7f5487f4a16dbc0c69bc5675bd552632d4defbe77f4a3e4392ecdddd5af4"},
    "guest/serial.log": {"bytes": 198156,
        "sha256": "75be3768ac4f3500d50d85ff20fa4fc4a59feb2f4abef6f93118987ceb6f5bf5"},
    "inputs/build.json": {"bytes": 65470,
        "sha256": "b2b931f3d94877665c21133161e32e36de7f066ca859c2e232e0ce086bc3486e"},
}
SERIAL_LF_COUNT = 1958
TRACE_MEMBER = "guest/pdc-mmio.log"
SOURCE_PINS = {
    "qemu_source_commit": "172eb8ed72c7a7fe4fb3de34c00e8ee944b0f1f9",
    "qemu_source_tree": "3934992f192b8b244935a4491e5e50595571ce27",
    "linux_source_commit": "149c17be27a04e73b46bea106e8d7ccf26897da3",
    "linux_source_tree": "8e4af712013b21e385477d09d89872aa0a2e13af",
    "source_run_id": 48907512976, "source_artifact_id": 16589910275,
    "bundle_source_run_id": 48916138037, "bundle_source_artifact_id": 16592758874,
    "bundle_pr_head_commit": "009f553456c79abd81524c43cae162ee8552c95e",
    "bundle_actual_producer_commit": "f2ce7ad8566c83d2cd8be6d6d42b5386205a0f7b",
    "bundle_actual_producer_tree": "6b9ba4c98742104659958a17fc93c1cc7e3b7bf8",
    "bundle_kernel_source_commit": "920e1db2525283d98831803c4be2ee217c396aa6",
}
VALIDATOR_REPOSITORY = "cyjin-yl/TB371FC-6.12"
VALIDATOR_COMMIT = "fbae02f1cf4a905c78fa4dfba11da29d7ede83a7"
VALIDATOR_TREE = "187f67f8bb4ce7d8e3e6674838bf2734f02007ae"
VALIDATOR_PATH = "scripts/research/system-kernel/research7-rpmh-clock/mm8013_ktz_consumer.py"
VALIDATOR_PIN = {"bytes": 367296,
                 "sha256": "e49d85c8087c919a5a4a9015a446789fd50c5e789858bc8d6eb335746b8819dd"}
ORIGINAL_HELPER_PIN = {"bytes": 365261,
                       "sha256": "2769dda2a839500c3703897f1a3bee77101c58b700ba8cd6fdedca58ee2836d4"}
PROFILE = "mm8013-ktz-pdc-llcc-adc5-28-tsens-cpufreq-reference-v1"
L3_ERROR = ("selected CPU transition lacks the derived L3 request; "
            "unresolved ICC sync floor is not a pass")
DIAGNOSTIC_PREFIX = L3_ERROR + "; diagnostic="
DIAGNOSTIC_SCHEMA = "tb371fc-cpufreq-l3-failed-window-v1"
DIAGNOSTIC_KEYS = {
    "schema", "reason", "seq", "cpu_request", "end_exclusive",
    "aggregate_peak_kBps", "derived_request_hz", "expected_l3_index",
    "l3_write_count", "l3_index_counts", "l3_mismatching_write_count",
    "l3_sample_limit", "l3_writes_sample", "l3_samples_complete",
    "l3_omitted_write_count", "l3_first_unexpected", "trace",
    "trace_file_limit_bytes", "target_events", "line_numbering",
    "diagnostic_message_max_bytes", "generic_writes_precede_callback_return",
    "sync_floor_cause_proven", "effective_l3_clock_verified", "qualified",
}
BOOL_FIELDS = (
    "passed", "build_completed", "guest_started", "qemu_launch_attempted",
    "qemu_binary_unchanged", "guest_kernel_boot_observed", "guest_pid1_observed",
    "guest_checks_completed", "source_and_artifacts_unchanged",
    "observation_artifacts_verified_unchanged", "physical_hardware_tested",
    "host_hardware_forwarding", "verification_completed", "checks_passed",
    "complete_board_qualified", "icc_sync_state_qualified",
)
PREFIX = "cpufreq-runtime/"
MIB = 1024 * 1024
TRACE_LIMIT = 64 * MIB
REPORT_LIMIT = 128 * 1024
JSON_NAMES = ("prepare.json", "guest/launch.json", "guest/run.json", "inputs/build.json")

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

def same_json(left, right):
    return json.dumps(left, sort_keys=True, separators=(",", ":"), allow_nan=False) == \
        json.dumps(right, sort_keys=True, separators=(",", ":"), allow_nan=False)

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


def original_observation(run, name, raw, validator):
    """Bind bytes to both the attempted validation and failure-time retention."""
    observed = validator.observation_identity(raw, TRACE_LIMIT)
    snapshots, failures = (run.get(key) for key in (
        "observation_snapshot_identities", "failure_observation_artifacts"))
    require(type(snapshots) is dict and type(failures) is dict, "original-observation-objects")
    require(same_json(snapshots.get(name), observed), "attempted-observation-identity")
    failure = failures.get(name)
    require(type(failure) is dict and set(failure) == set(observed) | {"qualified"}
            and failure.get("qualified") is False
            and same_json({key: failure[key] for key in observed}, observed),
            "failure-observation-identity")
    alias = "serial" if name == "serial" else "pdc_trace_artifact"
    require(same_json(run.get(alias), failure), "retained-observation-alias")
    return {"identity": observed, "original_qualified": False,
            "attempted_snapshot_matches": True, "failure_retention_matches": True,
            "run_alias_matches": True}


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


def load_validator(path, raw):
    require(identity(raw) == VALIDATOR_PIN, "diagnostic-validator-source-identity")
    # Load these exact reviewed bytes, rather than re-opening a path after hashing.
    # __name__ is deliberately not __main__; build/run/CLI entry points are not called.
    module = ModuleType("tb371fc_fixed_l3_data_validator")
    module.__file__ = str(path)
    exec(compile(raw, str(path), "exec"), module.__dict__)
    require(module.PDC_TRACE_MAX_BYTES == TRACE_LIMIT and module.CPUFREQ_PROFILE == PROFILE
            and all(callable(getattr(module, name, None)) for name in (
                "observation_identity", "validate_cpufreq_log", "validate_cpufreq_trace")),
            "diagnostic-validator-interface")
    return module


def bounded_diagnostic(message, trace_identity, file_limit):
    """Check only the fixed validator's public output shape, not a second MMIO parser."""
    require(type(message) is str and message.startswith(DIAGNOSTIC_PREFIX),
            "different-validator-rejection")
    raw = message.encode("ascii")
    require(len(raw) <= 4096, "diagnostic-message-budget")
    value = object_json(raw[len(DIAGNOSTIC_PREFIX):])
    require(set(value) == DIAGNOSTIC_KEYS and value.get("schema") == DIAGNOSTIC_SCHEMA,
            "diagnostic-schema")
    require(value.get("qualified") is False and value.get("sync_floor_cause_proven") is False
            and value.get("effective_l3_clock_verified") is False
            and value.get("generic_writes_precede_callback_return") is True
            and value.get("line_numbering") == "one-based validator splitlines ordinal"
            and type(value.get("diagnostic_message_max_bytes")) is int
            and value["diagnostic_message_max_bytes"] == 4096
            and same_json(value.get("trace"), trace_identity)
            and type(value.get("trace_file_limit_bytes")) is int
            and value["trace_file_limit_bytes"] == file_limit,
            "diagnostic-scope-and-identity")
    for name in ("seq", "end_exclusive", "aggregate_peak_kBps", "derived_request_hz",
                 "expected_l3_index", "l3_write_count", "l3_mismatching_write_count",
                 "l3_sample_limit", "l3_omitted_write_count", "target_events"):
        require(type(value.get(name)) is int and 0 <= value[name] < 2**64,
                "diagnostic-number-type")
    require(value["seq"] < 6 and value["expected_l3_index"] < 4
            and value["l3_sample_limit"] == 16 and value["target_events"] <= 65536,
            "diagnostic-number-range")
    request = value.get("cpu_request")
    require(type(request) is dict and set(request) ==
            {"line", "domain", "index", "cpu", "before", "after"}, "diagnostic-request-shape")
    require(all(type(request.get(key)) is int for key in ("line", "domain", "index", "cpu"))
            and 0 <= request["domain"] < 3 and 0 <= request["index"] < 4
            and 0 <= request["cpu"] < 8
            and 1 <= request["line"] < value["end_exclusive"] <= trace_identity["line_count"],
            "diagnostic-request-bounds")
    require(all(type(request.get(key)) is list and len(request[key]) == 3
                and all(type(index) is int and 0 <= index < 4 for index in request[key])
                for key in ("before", "after")), "diagnostic-request-state")
    counts, samples, total = (value.get("l3_index_counts"), value.get("l3_writes_sample"),
                              value["l3_write_count"])
    require(type(counts) is list and len(counts) == 4
            and all(type(count) is int and 0 <= count <= 65536 for count in counts)
            and sum(counts) == total <= value["target_events"], "diagnostic-write-counts")
    require(type(samples) is list and len(samples) == min(total, 16)
            and value["l3_samples_complete"] is (total <= 16)
            and value["l3_omitted_write_count"] == total - len(samples)
            and value["l3_mismatching_write_count"] == total - counts[value["expected_l3_index"]],
            "diagnostic-sample-counts")
    for row in samples + ([value["l3_first_unexpected"]] if value["l3_first_unexpected"] is not None else []):
        require(type(row) is dict and set(row) == {"line", "index", "cpu"}
                and all(type(row[key]) is int for key in row)
                and request["line"] < row["line"] < value["end_exclusive"]
                and 0 <= row["index"] < 4 and 0 <= row["cpu"] < 8,
                "diagnostic-sample-row")
    lines = [row["line"] for row in samples]
    require(lines == sorted(set(lines)), "diagnostic-sample-order")
    if total == 0:
        require(value["reason"] == "no_l3_write" and value["l3_first_unexpected"] is None
                and value["l3_mismatching_write_count"] == 0, "diagnostic-zero-write")
    else:
        require(value["reason"] == "unexpected_l3_index"
                and value["l3_mismatching_write_count"] > 0
                and type(value["l3_first_unexpected"]) is dict
                and value["l3_first_unexpected"]["index"] != value["expected_l3_index"],
                "diagnostic-unexpected-index")
    return value, identity(raw)


def review_members(archive, validator, report):
    raw_members = {name: member(archive, name, pin["bytes"])
                   for name, pin in MEMBER_PINS.items()}
    for name, raw in raw_members.items():
        require(identity(raw) == MEMBER_PINS[name], "fixed-original-member-identity")
    raw_serial = raw_members["guest/serial.log"]
    require(raw_serial.count(b"\n") == SERIAL_LF_COUNT and raw_serial.endswith(b"\n"),
            "fixed-original-serial-lf")
    docs = {name: object_json(raw_members[name]) for name in JSON_NAMES}
    prepare, launch, run, build = (docs[name] for name in JSON_NAMES)
    report["members_read"] = {PREFIX + name: identity(raw) for name, raw in raw_members.items()}
    report["stage"] = "original-record-bindings"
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
    original_sources = prepare.get("sources")
    require(type(original_sources) is dict and type(original_sources.get("linux")) is dict,
            "original-linux-source-record")
    original_linux = original_sources["linux"]
    require(original_linux.get("commit") == SOURCE_PINS["linux_source_commit"]
            and original_linux.get("tree") == SOURCE_PINS["linux_source_tree"]
            and type(original_linux.get("files")) is dict
            and pair(original_linux["files"].get(VALIDATOR_PATH)) == ORIGINAL_HELPER_PIN,
            "original-helper-source-identity")
    require(all(record.get("profile") == PROFILE for record in (build, launch, run))
            and build.get("build_completed") is True
            and launch.get("guest_checks_completed") is False
            and run.get("guest_checks_completed") is False
            and run.get("error") == L3_ERROR, "original-strict-rejection")
    require(type(run.get("pdc_trace_file_limit_bytes")) is int
            and run["pdc_trace_file_limit_bytes"] == TRACE_LIMIT
            and same_json(launch.get("pdc_trace_file_limit_bytes"), TRACE_LIMIT),
            "original-trace-budget")
    native = run.get("native_qce_bwmon_configuration")
    require(type(native) is dict
            and native.get("schema") == "tb371fc-native-qce-bwmon-v1"
            and native.get("module_profile") == "usb-qce-hash-bwmon23-v1"
            and type(native.get("module_count")) is int and native["module_count"] == 23
            and type(native.get("outer_qemu_timeout_seconds")) is int
            and native["outer_qemu_timeout_seconds"] == 600
            and same_json(launch.get("native_qce_bwmon_configuration"), native)
            and same_json(build.get("native_qce_bwmon_configuration"), native),
            "original-native-configuration")
    dt = run.get("dt_contract")
    require(type(dt) is dict and type(dt.get("cpufreq_reference")) is dict,
            "original-cpufreq-dt-contract")
    cpufreq_dt = dt["cpufreq_reference"]
    for record in (launch, build):
        require(type(record.get("dt_contract")) is dict
                and same_json(record["dt_contract"].get("cpufreq_reference"), cpufreq_dt),
                "original-cpufreq-dt-association")
    report["source_cohort_from_prepare"] = {name: prepare[name] for name in SOURCE_PINS}
    report["original_helper_declared_identity"] = ORIGINAL_HELPER_PIN
    report["original_flags"] = {
        "prepare": finite_flags(prepare), "build": finite_flags(build),
        "launch": finite_flags(launch), "run": finite_flags(run),
    }
    report["original_independent_child_flags"] = {
        name: ({"present": True, "flags": finite_flags(run[name])}
               if type(run.get(name)) is dict else {"present": False})
        for name in ("ufs_reference", "usb_reference", "qce_native_hash", "bwmon_native")}
    report["original_limits"] = {
        "outer_qemu_timeout_seconds": native["outer_qemu_timeout_seconds"],
        "trace_file_limit_bytes": run["pdc_trace_file_limit_bytes"],
        "descriptor_binding": original_fd_binding(launch, run),
    }
    report["original_error"] = {"matches_fixed_l3_prefix_exactly": True, "prefix": L3_ERROR,
                                "identity": identity(run["error"].encode("utf-8"))}
    report["dt_contract"] = {
        "source": "guest/run.json.dt_contract.cpufreq_reference",
        "launch_and_build_agree": True,
        "canonical_json_identity": identity(json.dumps(
            cpufreq_dt, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")),
        "dtb_decoded_by_reader": False,
    }
    report["stage"] = "observation-identities"
    report["serial_observation"] = original_observation(run, "serial", raw_serial, validator)
    declared = run.get("observation_snapshot_identities", {}).get("trace")
    declared_pair = pair(declared)
    require(0 < declared_pair["bytes"] <= TRACE_LIMIT, "declared-trace-size")
    trace_raw = member(archive, TRACE_MEMBER, declared_pair["bytes"])
    report["members_read"][PREFIX + TRACE_MEMBER] = identity(trace_raw)
    report["trace_observation"] = original_observation(run, "trace", trace_raw, validator)
    report["trace_identity_source"] = {
        "member": "guest/run.json",
        "attempted": "observation_snapshot_identities.trace",
        "failure_retention": "failure_observation_artifacts.trace",
        "alias": "pdc_trace_artifact",
        "run_member_identity": MEMBER_PINS["guest/run.json"],
        "trace_hash_guessed_or_inherited_from_another_run": False,
    }
    report["stage"] = "cpufreq-serial-validator"
    cpu = validator.validate_cpufreq_log(raw_serial.decode("utf-8", errors="strict"), cpufreq_dt)
    require(type(cpu) is dict and type(cpu.get("records")) is int and cpu["records"] == 55
            and type(cpu.get("transition_count")) is int and cpu["transition_count"] == 6
            and type(cpu.get("feedback_count")) is int and cpu["feedback_count"] == 18,
            "cpufreq-serial-validator-output")
    report["cpufreq_serial_data"] = {
        "records": cpu["records"], "transition_count": cpu["transition_count"],
        "feedback_count": cpu["feedback_count"], "complete_line": cpu["complete_line"],
        "scope": "fixed original serial and retained DT; not a CPU/L3 runtime qualification",
    }
    report["stage"] = "strict-l3-validator"
    try:
        validator.validate_cpufreq_trace(
            None, cpu, file_limit=TRACE_LIMIT, snapshot=trace_raw)
    except ValueError as error:
        message = str(error)
        if not message.startswith(DIAGNOSTIC_PREFIX):
            report["other_validator_rejection"] = {
                "type": type(error).__name__, "message_identity": identity(message.encode("utf-8")),
                "accepted_as_expected_l3_rejection": False,
            }
            raise ValueError("different-validator-rejection") from None
        diagnostic, message_id = bounded_diagnostic(
            message, report["trace_observation"]["identity"], TRACE_LIMIT)
    else:
        raise ValueError("original-failure-not-reproduced-as-data")
    report["l3_failed_window"] = diagnostic
    report["validator_rejection_message_identity"] = message_id
    report["same_strict_failure_prefix_observed"] = True
    report["trace_terminal_contract_accepted_before_l3_rejection"] = True
    report["all_retained_trace_bytes_consumed_by_data_validator"] = True
    report["original_runtime_requalified"] = False
    report["cpu_l3_qualified"] = False
    report["sync_floor_cause_proven"] = False
    report["effective_l3_clock_verified"] = False
    report["raw_log_emitted"] = False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("archive", "run-metadata", "job-metadata", "artifact-metadata",
                 "validator-root", "output"):
        parser.add_argument("--" + flag, type=Path, required=True)
    args = parser.parse_args()
    report = {
        "schema": "tb371fc-native-l3-window-artifact-data-review-v1",
        "diagnostic_completed": False, "original_source_passed": False,
        "original_runtime_requalified": False, "cpu_l3_qualified": False,
        "complete_board_qualified": False, "sync_floor_cause_proven": False,
        "effective_l3_clock_verified": False, "physical_hardware_tested": False,
        "reader_workflow_commit": os.environ.get("GITHUB_SHA"),
        "reader_workflow_run": os.environ.get("GITHUB_RUN_ID"),
        "payload_execution_performed": False, "guest_rerun_performed": False,
        "cms_or_depmod_reverification_performed": False,
        "bundle_payloads_or_qemu_elf_read": False,
        "raw_log_emitted": False, "stage": "reader-environment",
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
        validator_path = args.validator_root / VALIDATOR_PATH
        for name, path in (("reader_source", Path(__file__)), ("validator_source", validator_path),
                           ("run_api", args.run_metadata), ("job_api", args.job_metadata),
                           ("artifact_api", args.artifact_metadata)):
            retained[name] = (path, snapshot(path, 2 * MIB))
        report["stage"] = "official-source-metadata"
        run, job, artifact = (object_json(retained[name][1])
                              for name in ("run_api", "job_api", "artifact_api"))
        report["source"] = api_binding(run, artifact, job)
        report["stage"] = "fixed-validator-source"
        validator_raw = retained["validator_source"][1]
        validator = load_validator(validator_path, validator_raw)
        report["diagnostic_validator"] = {
            "repository": VALIDATOR_REPOSITORY, "commit": VALIDATOR_COMMIT, "tree": VALIDATOR_TREE,
            "path": VALIDATOR_PATH, "identity": VALIDATOR_PIN,
            "source_loaded_from_verified_snapshot": True,
            "entry_points": ["observation_identity", "validate_cpufreq_log", "validate_cpufreq_trace"],
            "cli_build_run_or_subprocess_called": False,
            "original_runtime_consumer_commit": SOURCE_PINS["linux_source_commit"],
            "original_runtime_consumer_replaced": False,
        }
        report["stage"] = "fixed-archive"
        zip_raw = snapshot(args.archive, ZIP_PIN["bytes"])
        archive, zip_summary = open_archive(zip_raw)
        with archive:
            report["archive"] = {**ZIP_PIN, **zip_summary}
            review_members(archive, validator, report)
        report["stage"] = "retention"
        for name, (path, raw) in retained.items():
            require(snapshot(path, 2 * MIB) == raw, "retained-reader-validator-or-metadata-changed")
        require(snapshot(args.archive, ZIP_PIN["bytes"]) == zip_raw, "retained-archive-changed")
        report["retained_inputs"] = {name: identity(raw) for name, (_, raw) in retained.items()}
        report["original_archive_verified_unchanged"] = True
        report["diagnostic_completed"] = True
        report["stage"] = "complete-data-review"
        status = 0
    except Exception as error:
        report["diagnostic_completed"] = False
        report["error"] = {"type": type(error).__name__}
        # Do not expose arbitrary exception strings, original serial, MMIO or paths.
        if type(error) is ValueError and re.fullmatch(r"[a-z0-9-]{1,96}", str(error)):
            report["error"]["label"] = str(error)
    report["completed_utc"] = datetime.now(timezone.utc).isoformat()
    raw = (json.dumps(report, indent=2, sort_keys=True, ensure_ascii=True, allow_nan=False) + "\n").encode("utf-8")
    if len(raw) > REPORT_LIMIT:
        report = {
            "schema": report["schema"], "diagnostic_completed": False,
            "original_source_passed": False, "original_runtime_requalified": False,
            "cpu_l3_qualified": False, "raw_log_emitted": False,
            "payload_execution_performed": False, "guest_rerun_performed": False,
            "error": {"label": "finite-report-budget"}, "unemitted_report_identity": identity(raw),
        }
        raw = (json.dumps(report, indent=2, sort_keys=True) + "\n").encode("ascii")
        status = 1
    args.output.mkdir(parents=True, exist_ok=False)
    with (args.output / "review.json").open("xb") as stream:
        stream.write(raw)
    print(raw.decode("utf-8"), end="")
    return status


if __name__ == "__main__":
    raise SystemExit(main())
