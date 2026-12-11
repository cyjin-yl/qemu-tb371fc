#!/usr/bin/env python3
"""Read the retained first TSENS CI failure; never launch or qualify a guest."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
import zipfile

REPOSITORY = "cyjin-yl/qemu-tb371fc"
SOURCE_RUN = 48723260607
SOURCE_SHA = "118ca9c16d9d63b58073c53e738178032f1e2a3f"
ARTIFACT = 16491960889
ARTIFACT_NAME = "tb371fc-tsens-runtime-" + SOURCE_SHA + "-1"
ZIP_BYTES = 2434607
ZIP_SHA = "e6ef2af56f0bf9a14eab128fc6e66e0aa5cedeac83e9891d93f50ddb45cd9338"
INSPECTION_REF = "refs/heads/codex/tsens-first-run-inspection-20261211-847964cc"
MARKER = "TB371FC_ADC5_MULTI_EVENTS_V1 "
PREFIX = "TB371FC_ADC5_MULTI_EVENTS_V1"
SELECTED = (
    "tsens-runtime/prepare.json",
    "tsens-runtime/result.json",
    "tsens-runtime/qemu-artifact-contract.json",
    "tsens-runtime/inputs/build.json",
    "tsens-runtime/guest/launch.json",
    "tsens-runtime/guest/run.json",
    "tsens-runtime/guest/serial.log",
    "tsens-runtime/guest/pdc-mmio.log",
)
SNAPSHOT = re.compile(r"record=snapshot id=(\d+) phase=(baseline|baseline-quiet|conversion-after|final-quiet) sample=(\d+) start_ns=(\d+) end_ns=(\d+) cpus=(\d+) endpoints=3")
IRQ = re.compile(r"record=irq snapshot=(\d+) sid=(\d+) virq=(\d+) hwirq=(\d+) periph=(\d+) irq=(\d+) apid=(\d+) total=(\d+)")
CPU = re.compile(r"record=irq-cpu snapshot=(\d+) sid=(\d+) cpu=(\d+) count=(\d+)")

def require(value, message):
    if not value:
        raise ValueError(message)

def identity(data):
    return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}

def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))

def bounded(text, limit=2048):
    data = text.encode("utf-8")
    return {"text": text[:limit], "truncated": len(text) > limit, **identity(data)}

def locate_vector(text):
    records = []
    physical = 1
    for source_line in text.splitlines(keepends=True):
        if PREFIX in source_line:
            # Match the production splitlines selection without modifying bytes.
            stripped = source_line.splitlines()[0] if source_line.splitlines() else ""
            payload = stripped.split(MARKER, 1)[1] if MARKER in stripped else None
            records.append({"physical_line": physical, "raw": stripped, "payload": payload})
        physical += source_line.count("\n")
    def failure(stage, index, expected, snapshot):
        selected = records[index] if index < len(records) else None
        center = selected["physical_line"] if selected else physical
        physical_lines = text.split("\n")
        return {
            "stage": stage, "record_index": index, "expected": expected,
            "snapshot": snapshot,
            "actual": None if selected is None else {
                "physical_line": selected["physical_line"],
                "raw": bounded(selected["raw"]),
                "payload": None if selected["payload"] is None else bounded(selected["payload"]),
            },
            "selected_context": [
                {"record_index": n, "physical_line": records[n]["physical_line"],
                 "raw": bounded(records[n]["raw"])}
                for n in range(max(0, index-4), min(len(records), index+5))
            ],
            "physical_context": [
                {"physical_line": n+1, **bounded(physical_lines[n])}
                for n in range(max(0, center-5), min(len(physical_lines), center+4))
            ],
            "complete_snapshot_context": [
                {"physical_line": n+1, **bounded(physical_lines[n])}
                for n in range(max(0, snapshot["physical_line"]-1 if snapshot else center-33),
                               min(len(physical_lines), center+12))
            ],
        }
    for start, entry in enumerate(records):
        if entry["payload"] is None:
            return len(records), failure("marker", start, PREFIX + " followed by one space", None)
        match = SNAPSHOT.fullmatch(entry["payload"])
        if match is None:
            continue
        snapshot_id, phase, sample, begin, end, cpus = match.groups()
        cpus = int(cpus)
        require(1 <= cpus <= 8, "Retained snapshot CPU count outside the fixed consumer bound")
        snapshot = {"id": int(snapshot_id), "phase": phase, "sample": int(sample),
                    "start_ns": int(begin), "end_ns": int(end), "cpus": cpus,
                    "physical_line": entry["physical_line"], "record_index": start}
        cursor = start + 1
        for sid in (0, 2, 4):
            if cursor >= len(records) or records[cursor]["payload"] is None or IRQ.fullmatch(records[cursor]["payload"]) is None:
                return len(records), failure("child-irq", cursor, {"sid": sid}, snapshot)
            cursor += 1
            for ordinal in range(cpus):
                if cursor >= len(records) or records[cursor]["payload"] is None or CPU.fullmatch(records[cursor]["payload"]) is None:
                    return len(records), failure("irq-cpu", cursor, {"sid": sid, "ordinal": ordinal}, snapshot)
                cursor += 1
    return len(records), None

def inspect(args, report):
    require(os.environ.get("GITHUB_REPOSITORY") == REPOSITORY
            and os.environ.get("GITHUB_EVENT_NAME") == "push"
            and os.environ.get("GITHUB_RUN_ATTEMPT") == "1"
            and os.environ.get("GITHUB_REF") == INSPECTION_REF,
            "Only the dedicated first-attempt inspection push is admitted")
    archive = args.archive.read_bytes()
    require(identity(archive) == {"bytes": ZIP_BYTES, "sha256": ZIP_SHA}, "Pinned failure ZIP differs")
    metadata, source_run = read_json(args.metadata), read_json(args.run_metadata)
    require(metadata.get("id") == ARTIFACT and metadata.get("name") == ARTIFACT_NAME
            and metadata.get("size_in_bytes") == ZIP_BYTES
            and metadata.get("digest") == "sha256:" + ZIP_SHA and metadata.get("expired") is False,
            "Pinned failure artifact metadata differs")
    association = metadata.get("workflow_run", {})
    require(association.get("id") == SOURCE_RUN and association.get("head_sha") == SOURCE_SHA
            and association.get("repository_id") == 1468024382
            and association.get("head_repository_id") == 1468024382,
            "Failure artifact source association differs")
    require(source_run.get("id") == SOURCE_RUN and source_run.get("head_sha") == SOURCE_SHA
            and source_run.get("run_attempt") == 1 and source_run.get("event") == "push"
            and source_run.get("status") == "completed" and source_run.get("conclusion") == "failure"
            and source_run.get("repository", {}).get("full_name") == REPOSITORY,
            "Retained source run is not the pinned completed failure")
    selected = {}
    with zipfile.ZipFile(args.archive) as z:
        entries = z.infolist()
        require(len(entries) <= 256, "Failure ZIP member budget exceeded")
        names = [entry.filename for entry in entries]
        require(len(names) == len(set(names)), "Duplicate failure ZIP members")
        for entry in entries:
            p = PurePosixPath(entry.filename)
            require(not p.is_absolute() and ".." not in p.parts and "\\" not in entry.filename,
                    "Unexpected failure ZIP path")
        report["archive_members"] = [
            {"path": e.filename, "bytes": e.file_size, "compressed_bytes": e.compress_size}
            for e in entries if not e.is_dir()
        ]
        total = 0
        for name in SELECTED:
            require(name in names, "Retained original missing: " + name)
            info = z.getinfo(name)
            mode = info.external_attr >> 16
            require(not info.is_dir() and stat.S_IFMT(mode) in (0, stat.S_IFREG), "Unexpected retained member type")
            require(0 <= info.file_size <= 64 * 1024 * 1024, "Retained member too large")
            total += info.file_size
            require(total <= 128 * 1024 * 1024, "Retained selection budget exceeded")
            selected[name] = z.read(info)
            require(len(selected[name]) == info.file_size, "Retained member size differs")
    report["archive_verified"] = True
    report["selected_originals"] = {name: identity(data) for name, data in selected.items()}
    prepare, finish, build, launch, run = (
        json.loads(selected["tsens-runtime/" + name])
        for name in ("prepare.json", "result.json", "inputs/build.json", "guest/launch.json", "guest/run.json")
    )
    require(prepare.get("passed") is True and prepare.get("workflow_commit") == SOURCE_SHA
            and prepare.get("workflow_run_id") == str(SOURCE_RUN)
            and prepare.get("component_verification", {}).get("check_count") == 42,
            "Retained source preparation differs")
    require(finish.get("passed") is False and finish.get("workflow_commit") == SOURCE_SHA
            and finish.get("workflow_run_id") == str(SOURCE_RUN), "Retained finish failure differs")
    require(run.get("guest_checks_completed") is False
            and run.get("error") == "multi ADC5 CPU vector contains another record type"
            and run.get("qemu_exit_code") == 0,
            "Retained run is not the expected first consumer rejection")
    report["prepare_component_verification"] = prepare["component_verification"]
    report["original_finish_error"] = finish.get("error")
    fields = ("guest_checks_completed", "guest_kernel_boot_observed", "guest_pid1_observed",
              "qemu_launch_attempted", "qemu_exit_code", "qemu_binary_unchanged",
              "observation_artifacts_verified_unchanged", "profile", "qemu", "qemu_source_commit",
              "qemu_source_tree", "error", "elapsed_seconds", "duration_seconds", "serial",
              "pdc_trace_artifact", "tsens_reference_configuration", "host_hardware_forwarding",
              "physical_hardware_tested")
    report["original_run_fields"] = {key: run[key] for key in fields if key in run}
    report["build_completed"] = build.get("build_completed")
    report["new_build_artifacts"] = build.get("artifacts")
    report["launch_run_argv_equal"] = launch.get("argv") == run.get("argv")
    report["launch_run_guard_equal"] = launch.get("guard_validated_argv") == run.get("guard_validated_argv")
    for name, field in (("serial.log", "serial"), ("pdc-mmio.log", "pdc_trace_artifact")):
        declared = run.get(field)
        require(isinstance(declared, dict), "Run lacks retained observation identity: " + field)
        require(identity(selected["tsens-runtime/guest/" + name])
                == {key: declared[key] for key in ("bytes", "sha256")},
                "Retained observation identity differs: " + field)
    report["retained_observation_hashes_match"] = True
    text = selected["tsens-runtime/guest/serial.log"].decode("utf-8")
    count, rejected = locate_vector(text)
    report["adc5_selected_records"] = count
    report["first_vector_shape_mismatch"] = rejected
    report["tsens_marker_occurrences"] = text.count("TB371FC_TSENS_REFERENCE_V1")
    report["serial_lf_count"] = text.count("\n")
    report["inspection_completed"] = True

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--metadata", type=Path, required=True)
    parser.add_argument("--run-metadata", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = {"schema": "tb371fc-tsens-first-failure-inspection-v1",
              "inspection_completed": False, "guest_executed": False, "guest_qualified": False,
              "source_run": SOURCE_RUN, "source_commit": SOURCE_SHA, "artifact": ARTIFACT,
              "archive": {"bytes": ZIP_BYTES, "sha256": ZIP_SHA},
              "inspector": identity(Path(__file__).read_bytes()),
              "workflow_commit": os.environ.get("GITHUB_SHA"),
              "workflow_run": os.environ.get("GITHUB_RUN_ID"),
              "started_utc": datetime.now(timezone.utc).isoformat()}
    result = 0
    try:
        inspect(args, report)
    except Exception as error:
        report["inspection_error"] = {"type": type(error).__name__, "message": str(error)}
        result = 1
    finally:
        report["completed_utc"] = datetime.now(timezone.utc).isoformat()
        data = json.dumps(report, indent=2, sort_keys=True) + "\n"
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as output:
            output.write(data)
        print("TB371FC_TSENS_FIRST_FAILURE_INSPECTION_BEGIN")
        print(data, end="")
        print("TB371FC_TSENS_FIRST_FAILURE_INSPECTION_END")
    return result

if __name__ == "__main__":
    sys.exit(main())
