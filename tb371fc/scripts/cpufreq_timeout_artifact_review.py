#!/usr/bin/env python3
"""Read one completed CPUFreq failed-run artifact as data; never execute its payloads."""
import argparse
from collections import Counter, deque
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
SOURCE_RUN = 48842439928
SOURCE_JOB = 150185783013
SOURCE_HEAD = "7d6b9429801924f39c06b3d6da35e7e4713480b3"
SOURCE_TREE = "c7900869e8d2840bccfe516173b5f6431438742a"
ARTIFACT_ID = 16554407715
ARTIFACT_NAME = "tb371fc-cpufreq-runtime-" + SOURCE_HEAD + "-1"
ZIP_PIN = {"bytes": 16437354, "sha256": "a9cc6193ee8813754c22d7471e866aaa640cfdba1bbdef13594b6f1a17a9076b"}
PREPARE_SHA = "5e21f846cf17ccc5eff3e9d1db25b91c6c879d856321e5491beaab3db402bbbd"
MANIFEST_PIN = {"bytes": 53050, "sha256": "67f8d63f9ab1ec8095a7e6b26efdc63ccc9069c9db9369bd567ae2bf685749a2"}
CONTRACT_PIN = {"bytes": 505, "sha256": "7eb24ea196711fbdc95807908eb4d8f648d0b5b86bb1c1a019bd76ccd9fbf5c5"}
# Pinned against the fixed failed run 48820988121 artifact 16542111662,
# member cpufreq-runtime/guest/pdc-mmio.log: the retained trace of the
# same second CPUFreq timeout profile on the merged base. Independent
# entry points may rebind this pin to their own trace identity.
TRACE_PIN = {"bytes": 18744675,
             "sha256": "8920f407e93808e755f37bbbd55484ee8bb665316ead81cb4df826a4e1c9e348",
             "lf_count": 189190, "line_count": 189190, "ends_with_lf": True}
# The fixed failed-run artifact publishes exactly this many regular files.
ZIP_REGULAR_FILE_COUNT = 69
PREFIX = "cpufreq-runtime/"
MIB = 1024 * 1024
REPORT_LIMIT = 256 * 1024
# Bounded trace-context sizing. The merged baseline retains a 189,190-line
# pdc-mmio trace; the caps below bound only the *sample coverage* of the
# bounded lexical context (GENI/cpufreq bus samples and the selected line
# records) so the whole report stays inside the fixed REPORT_LIMIT. Every
# matching-line count, read/write count and byte/sha identity is retained in
# full regardless of these caps; they never drop a finding or a trace identity.
KTZ_FIRST_SAMPLE_LIMIT = 5
KTZ_LAST_SAMPLE_LIMIT = 10
TRACE_OTHER_CENTER_LIMIT = 4
TRACE_OTHER_WINDOW_LINES = 6
TRACE_FIRST_IAR_BACK_LINES = 48
TRACE_FIRST_IAR_FWD_LINES = 24
TRACE_TAIL_LINE_LIMIT = 96
JSON_NAMES = ("prepare.json", "result.json", "inputs/build.json", "guest/launch.json",
              "guest/run.json", "qemu-artifact-contract.json", "inputs/icc-bundle/bundle.json",
              "ufs-result.json")
BOOT = b"Booting Linux on physical CPU"
PID1 = b"TB371FC_MM8013_KTZ_V1 step=pid1 actual=1 expected=1"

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
            and run.get("head_sha") == SOURCE_HEAD and type(run.get("run_attempt")) is int
            and run["run_attempt"] == 1 and run.get("event") == "push"
            and run.get("status") == "completed" and run.get("conclusion") == "failure"
            and type(run.get("repository")) is dict
            and run["repository"].get("full_name") == REPOSITORY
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
            and association["id"] == SOURCE_RUN
            and association.get("head_sha") == SOURCE_HEAD, "artifact-run-association")
    require(type(job.get("id")) is int and job["id"] == SOURCE_JOB
            and type(job.get("run_id")) is int and job["run_id"] == SOURCE_RUN
            and job.get("head_sha") == SOURCE_HEAD and job.get("status") == "completed"
            and job.get("conclusion") == "failure", "source-job-api")
    steps = job.get("steps")
    require(type(steps) is list and len(steps) <= 100 and all(type(row) is dict for row in steps),
            "job-step-schema")
    return {"run_id": SOURCE_RUN, "job_id": SOURCE_JOB, "head": SOURCE_HEAD,
            "tree_from_run_api": SOURCE_TREE, "attempt": 1, "event": "push",
            "source_conclusion": "failure", "artifact_id": ARTIFACT_ID,
            "artifact_name": ARTIFACT_NAME, "expires_at": artifact.get("expires_at"),
            "job_started_at": job.get("started_at"), "job_completed_at": job.get("completed_at"),
            "steps": [{key: row.get(key) for key in
                       ("number", "name", "status", "conclusion", "started_at", "completed_at")}
                      for row in steps]}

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
    require(regular == ZIP_REGULAR_FILE_COUNT, "zip-public-file-count")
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

def lines(raw):
    # Physical lines are delimited only by LF; CR and Unicode separators are data.
    start, number = 0, 1
    while start < len(raw):
        end = raw.find(b"\n", start)
        if end < 0:
            yield number, raw[start:], False
            break
        yield number, raw[start:end], True
        start, number = end + 1, number + 1

def excerpt(number, raw, terminated, cap=160):
    text = raw[:cap].decode("utf-8", errors="replace")
    return {"physical_line": number, "text": text, "line_bytes_without_lf": len(raw),
            "lf_terminated": terminated, "truncated": len(raw) > cap,
            "line_sha256": hashlib.sha256(raw).hexdigest()}

def observation(raw, trace=False):
    first, tail, selected = [], deque(maxlen=32), deque(maxlen=40)
    counts, matches, line_count = Counter(), {"boot_banner": [], "pid1_marker": []}, 0
    markers = Counter()
    event_rx = re.compile(rb"\b(memory_region_ops_(?:read|write)|gicv3_[a-zA-Z0-9_]+|qemu_system_shutdown_request)\b")
    marker_rx = re.compile(rb"\b(TB371FC_[A-Z0-9_]+)\b")
    relevant = re.compile(rb"cpufreq|devfreq|epss|osm.l3|llcc|tsens|pdc|spmi|shutdown|qemu_system", re.I)
    serial_interest = re.compile(rb"TB371FC_|Linux version |panic|Call trace|BUG:|Oops:|error|failed|timeout|defer|initcall|cpufreq|interconnect|regulator|sync_state", re.I)
    # Fixed ad2753c6ad799f1f5d6016d0e8b71ac3726a1afa model/source mapping:
    # GENI instance windows use the exact TYPE name; TLMM's GPIO54 map is
    # relative 0x536000 in the board's 0x0f000000 window. Trace addresses are
    # absolute (system/memory.c); no target register value is prescribed here.
    ktz_windows = (
        ("geni_se5", b"qcom-sm8250-geni-i2c", 0x00994000, 0x4000, None),
        ("geni_se11", b"qcom-sm8250-geni-i2c", 0x00a8c000, 0x4000, None),
        ("geni_se5_fifo", b"qcom-sm8250-geni-i2c", 0x00994000, 0x4000, (0x700, 0x780)),
        ("geni_se11_fifo", b"qcom-sm8250-geni-i2c", 0x00a8c000, 0x4000, (0x700, 0x780)),
        ("gpio54", b"qcom-tb371fc-tlmm", 0x0f536000, 8, (0, 4)),
        # Fixed ad2753 CPU PERF: 0x18591320, 0x18592320, 0x18593320;
        # L3 PERF: 0x18590320. Lexical samples do not qualify an ICC floor.
        ("cpufreq_cpu_perf", b"qcom-cpufreq-hw-epss-performance-state", 0x18591000, 0x3000, (0x320, 0x1320, 0x2320)),
        ("cpufreq_l3_perf", b"qcom-devfreq-fw-performance", 0x18590320, 4, (0,)),
    )
    ktz_rows = {key: {"matches": 0, "read": 0, "write": 0,
                      "name_mismatches": 0, "first": [],
                      "last": deque(maxlen=KTZ_LAST_SAMPLE_LIMIT)}
                for key, _name, _base, _size, _offsets in ktz_windows}
    mmio_rx = re.compile(
        rb"memory_region_ops_(read|write) cpu -?[0-9]+ "
        rb"mr (?:0x[0-9a-fA-F]+|\(nil\)) addr 0x([0-9a-fA-F]+) "
        rb"value 0x[0-9a-fA-F]+ size [0-9]+ name '([^']+)'")
    mmio_format_failures = 0
    for number, row, terminated in lines(raw):
        line_count = number
        entry = excerpt(number, row, terminated)
        if len(first) < 12:
            first.append(entry)
        tail.append(entry)
        if trace:
            found = event_rx.search(row)
            counts[found.group(1).decode("ascii") if found else "other_or_unrecognized"] += 1
            if relevant.search(row):
                selected.append(entry)
            if found and found.group(1) in (b"memory_region_ops_read",
                                            b"memory_region_ops_write"):
                mmio = mmio_rx.fullmatch(row)
                if mmio is None:
                    mmio_format_failures += 1
                else:
                    address = int(mmio.group(2), 16)
                    for key, name, base, size, offsets in ktz_windows:
                        if not (base <= address < base + size
                                and (offsets is None or address - base in offsets)):
                            continue
                        group = ktz_rows[key]
                        if mmio.group(3) != name:
                            group["name_mismatches"] += 1
                            continue
                        group["matches"] += 1
                        group[mmio.group(1).decode("ascii")] += 1
                        sample = excerpt(number, row, terminated, cap=512)
                        if len(group["first"]) < KTZ_FIRST_SAMPLE_LIMIT:
                            group["first"].append(sample)
                        group["last"].append(sample)
        else:
            for key, marker in (("boot_banner", BOOT), ("pid1_marker", PID1)):
                if marker in row:
                    matches[key].append(number)
                    require(len(matches[key]) <= 256, "serial-marker-count-budget")
            for found in marker_rx.finditer(row):
                name = found.group(1).decode("ascii")
                require(name in markers or len(markers) < 128, "serial-marker-family-budget")
                markers[name] += 1
            if serial_interest.search(row):
                selected.append(entry)
    result = {**identity(raw), "line_count": line_count, "lf_count": raw.count(b"\n"),
              "ends_with_lf": raw.endswith(b"\n"), "head": first, "tail": list(tail),
              "selected_tail": list(selected), "excerpt_line_byte_limit": 160,
              "excerpt_only": True}
    if trace:
        result["event_name_counts"] = dict(sorted(counts.items()))
        result["event_count_scope"] = "lexical trace names; no event lifecycle or hardware qualification"
        groups = {}
        for key, name, base, size, offsets in ktz_windows:
            group = ktz_rows[key]
            # Overlapping first/last samples identify one original physical line.
            unique = {item["physical_line"]: item
                      for item in group["first"] + list(group["last"])}
            samples = [unique[number] for number in sorted(unique)]
            groups[key] = {
                "region_name": name.decode("ascii"),
                "absolute_base": base, "window_bytes": size,
                "allowed_offsets": list(offsets) if offsets is not None else None,
                "matching_line_count": group["matches"],
                "read_line_count": group["read"], "write_line_count": group["write"],
                "target_address_region_name_mismatch_count": group["name_mismatches"],
                "first_sample_line_numbers": [item["physical_line"] for item in group["first"]],
                "last_sample_line_numbers": [item["physical_line"] for item in group["last"]],
                "samples_include_every_matching_line": len(samples) == group["matches"],
                "sample_lines": samples,
            }
        result["ktz_bus_context"] = {
            "schema": "tb371fc-ktz-bus-lexical-context-v1",
            "full_trace_scanned": True,
            "trace_identity_scope": "same immutable bytes and LF pass as enclosing trace observation",
            "matching_rule": "full generic MMIO format, numeric absolute address and exact region name",
            "mmio_format_failure_count": mmio_format_failures,
            "first_sample_limit": KTZ_FIRST_SAMPLE_LIMIT,
            "last_sample_limit": KTZ_LAST_SAMPLE_LIMIT,
            "sample_line_byte_limit": 512, "sample_text_decoding": "UTF-8 with replacement",
            "line_identity_scope": "complete original line bytes excluding LF; LF presence is separate",
            "samples_are_complete_transactions": False,
            "event_timing": "write is before callback; read is after callback without MemTxResult",
            "hardware_qualification": False,
            "groups": groups,
        }
    else:
        result["raw_marker_line_numbers"] = matches
        result["marker_family_occurrences"] = dict(sorted(markers.items()))
        result["full_serial_text_retained"] = len(raw) <= MIB
        result["full_serial_console_printed"] = len(raw) <= MIB
        result["full_serial_limit_bytes"] = MIB
    return result

def trace_context(raw):
    """Bounded lexical context only; a trace write is not callback success."""
    expected = TRACE_PIN
    observed = {**identity(raw), "lf_count": raw.count(b"\n"),
                "line_count": sum(1 for _ in lines(raw)),
                "ends_with_lf": raw.endswith(b"\n")}
    result = {
        "schema": "tb371fc-cpufreq-timeout-trace-context-v1",
        "complete": False, "expected_trace": expected, "observed_trace": observed,
        "identity_matched": observed == expected,
        "scope": "raw trace records and ordering, not callback success or a root-cause verdict",
        "cpu_identifier": "GIC trace affinity, retained without conversion to a Linux CPU number",
        "sgi_sender_pc_or_caller": "not recorded; SGI1R and guest-PC trace were not enabled",
        "line_byte_limit": 2048, "line_record_limit": 1024,
        "line_reference_limit_per_group": 1024,
        "text_decoding": "UTF-8 with replacement; line hashes cover original bytes without LF",
        "incomplete_reasons": [],
    }
    if not result["identity_matched"]:
        result["incomplete_reasons"].append("pinned-trace-identity-mismatch")
        return result
    # Fixed ad2753c6ad799f1f5d6016d0e8b71ac3726a1afa:
    # hw/misc/qcom-sm8250-gcc-data.inc, SE113, M133, S134 and reset25.
    # The values below are annotations of logged bits, not inferred gate state.
    fields = {
        0x152008: {"name": "GCC_HLOS1_VOTE", "bits": {
            "20": "QUPV3_WRAP_1_M_AHB", "21": "QUPV3_WRAP_1_S_AHB",
            "26": "QUPV3_WRAP1_S4"}},
        0x118000: {"name": "QUPV3_WRAPPER_1_BCR", "bits": {"0": "reset25"}},
        0x118004: {"name": "QUPV3_WRAP_1_M_AHB_CBCR", "bits": {"31": "read_CBCR_OFF"}},
        0x118008: {"name": "QUPV3_WRAP_1_S_AHB_CBCR", "bits": {
            "1": "HWCG", "31": "read_CBCR_OFF"}},
    }
    gcc = {hex(address): {**annotation, "read_count": 0, "write_count": 0,
                         "first_read_line": None, "last_read_line": None,
                         "write_line_numbers": [], "writes_complete": True}
           for address, annotation in fields.items()}
    cpus = {hex(index << 8): {kind: [] for kind in ("iar", "eoir", "dir")}
            for index in range(8)}
    event_rx = re.compile(rb"\b(memory_region_ops_(?:read|write)|gicv3_[a-zA-Z0-9_]+|qemu_system_shutdown_request)\b")
    mmio_rx = re.compile(
        rb"memory_region_ops_(read|write) cpu -?[0-9]+ mr (?:0x[0-9a-fA-F]+|\(nil\))"
        rb" addr (0x[0-9a-fA-F]+) value 0x[0-9a-fA-F]+ size [1248] name '[^']*'")
    gic_rx = re.compile(
        rb"gicv3_icc_(iar1_read|eoir_write|dir_write) GICv3"
        rb" ICC_(IAR1 read|EOIR[01] write|DIR write)"
        rb" cpu (0x[0-9a-fA-F]+) value (0x[0-9a-fA-F]+)")
    other, other_rows, first_iar, malformed = [], [], None, 0
    selected = set()
    for number, row, _terminated in lines(raw):
        found = event_rx.search(row)
        if found is None:
            other.append(number)
            other_rows.append(row)
        name = found.group(1) if found else None
        if name in (b"memory_region_ops_read", b"memory_region_ops_write"):
            access = mmio_rx.fullmatch(row)
            if access is None:
                malformed += 1
                continue
            address = int(access.group(2), 16)
            if address in fields:
                item = gcc[hex(address)]
                if access.group(1) == b"write":
                    item["write_count"] += 1
                    item["write_line_numbers"].append(number)
                    selected.add(number)
                else:
                    item["read_count"] += 1
                    if item["first_read_line"] is None:
                        item["first_read_line"] = number
                    item["last_read_line"] = number
        elif name in (b"gicv3_icc_iar1_read", b"gicv3_icc_eoir_write",
                      b"gicv3_icc_dir_write"):
            access = gic_rx.fullmatch(row)
            valid_labels = {b"iar1_read": (b"IAR1 read",),
                            b"eoir_write": (b"EOIR0 write", b"EOIR1 write"),
                            b"dir_write": (b"DIR write",)}
            if access is None or access.group(2) not in valid_labels[access.group(1)]:
                malformed += 1
                continue
            if int(access.group(4), 16) == 2:
                cpu = hex(int(access.group(3), 16))
                if cpu not in cpus:
                    malformed += 1
                    continue
                kind = {b"iar1_read": "iar", b"eoir_write": "eoir",
                        b"dir_write": "dir"}[access.group(1)]
                cpus[cpu][kind].append(number)
                selected.add(number)
                if kind == "iar" and first_iar is None:
                    first_iar = number
    reasons = result["incomplete_reasons"]
    # Expected lexical families outside the known trace events in the pinned
    # trace: the GCC routing notices and the mm8013 UFS NACK notices. Anything
    # else reported here is not a qualified classification of those messages.
    expected_other_families = {"qcom-sm8250-gcc": 2, "mm8013-reference": 19}
    observed_other_families = Counter(
        row.split(b":")[0].decode("ascii", errors="replace") for row in other_rows)
    if dict(observed_other_families) != expected_other_families:
        reasons.append("other-or-unrecognized-families-differ")
        result["other_or_unrecognized_families"] = {
            "expected": expected_other_families,
            "observed": dict(observed_other_families)}
    if malformed:
        reasons.append("known-event-format-not-fully-parsed")
    if first_iar is None:
        reasons.append("no-exact-iar1-value-two-record")
    total_lines = observed["line_count"]
    requested = [
        {"reason": "other-or-unrecognized", "center_line": number,
         "first_line": max(1, number - TRACE_OTHER_WINDOW_LINES),
         "last_line": min(total_lines, number + TRACE_OTHER_WINDOW_LINES)}
        for number in other[:TRACE_OTHER_CENTER_LIMIT]]
    if first_iar is not None:
        requested.append({"reason": "first-iar1-value-two", "center_line": first_iar,
                          "first_line": max(1, first_iar - TRACE_FIRST_IAR_BACK_LINES),
                          "last_line": min(total_lines, first_iar + TRACE_FIRST_IAR_FWD_LINES)})
    requested.append({"reason": "final-%d-lines" % TRACE_TAIL_LINE_LIMIT,
                      "first_line": total_lines - (TRACE_TAIL_LINE_LIMIT - 1),
                      "last_line": total_lines})
    merged = []
    for item in sorted(requested, key=lambda value: value["first_line"]):
        first, last = item["first_line"], item["last_line"]
        if merged and first <= merged[-1]["last_line"] + 1:
            merged[-1]["last_line"] = max(last, merged[-1]["last_line"])
        else:
            merged.append({"first_line": first, "last_line": last})
    for item in merged:
        selected.update(range(item["first_line"], item["last_line"] + 1))
    for item in gcc.values():
        for key in ("first_read_line", "last_read_line"):
            if item[key] is not None:
                selected.add(item[key])
        if len(item["write_line_numbers"]) > 1024:
            item["write_line_numbers"] = item["write_line_numbers"][:1024]
            item["writes_complete"] = False
            reasons.append("gcc-write-reference-limit")
    gic = {}
    for cpu, kinds in cpus.items():
        gic[cpu] = {}
        for kind, numbers in kinds.items():
            complete = len(numbers) <= 1024
            gic[cpu][kind] = {"count": len(numbers), "line_numbers": numbers[:1024],
                              "complete": complete}
            if not complete:
                reasons.append("sgi-two-reference-limit")
    selected_count = len(selected)
    if selected_count > 1024:
        reasons.append("selected-line-record-limit")
    selected = set(sorted(selected)[:1024])
    records, truncated_lines = [], set()
    for number, row, terminated in lines(raw):
        if number not in selected:
            continue
        if len(row) > 2048:
            reasons.append("selected-line-byte-limit")
            truncated_lines.add(number)
        records.append({"physical_line": number, "bytes_without_lf": len(row),
                        "sha256_without_lf": hashlib.sha256(row).hexdigest(),
                        "lf_terminated": terminated, "text": row[:2048].decode(
                            "utf-8", errors="replace"), "truncated": len(row) > 2048})
    for item in gcc.values():
        item["writes_complete"] = (item["writes_complete"] and all(
            number in selected and number not in truncated_lines
            for number in item["write_line_numbers"]))
        item["read_endpoints_complete"] = all(
            item[key] is None or (item[key] in selected and item[key] not in truncated_lines)
            for key in ("first_read_line", "last_read_line"))
    result.update({
        "gcc_source": {
            "commit": "ad2753c6ad799f1f5d6016d0e8b71ac3726a1afa",
            "path": "hw/misc/qcom-sm8250-gcc-data.inc",
            "blob": "79b82bda17d0b97fc2a9fa71c56992ab2ff04d7b",
            "sha256": "2bb0b1acd5801aeb4e4bda93db92420e15640e8ec9e2da77127de1a5c2482946",
            "interpretation": "UART admission uses M/S AHB and reset; SE4 is recorded separately"},
        "gcc": gcc,
        "gic_value_two": {"match": "exact logged IAR1/EOIR/DIR register value 2",
                          "first_iar_line": first_iar, "by_cpu_affinity": gic},
        "other_or_unrecognized": {"count": len(other), "expected_count": 4,
                                  "line_numbers": other[:1024],
                                  "complete": len(other) <= 1024 and all(
                                      number in selected and number not in truncated_lines
                                      for number in other)},
        "known_event_parse_failure_count": malformed,
        "requested_windows": requested, "merged_windows": merged,
        "selected_line_count": selected_count, "returned_line_count": len(records),
        "line_records": records,
    })
    result["incomplete_reasons"] = sorted(set(reasons))
    result["complete"] = not result["incomplete_reasons"]
    return result

def bounded_trace_context_summary(context):
    """Keep original findings and bounded counts if only the new context overflows."""
    gcc = {address: {key: item[key] for key in ("read_count", "write_count")}
           for address, item in context.get("gcc", {}).items()}
    gic = {cpu: {kind: item["count"] for kind, item in kinds.items()}
           for cpu, kinds in context.get("gic_value_two", {}).get(
               "by_cpu_affinity", {}).items()}
    return {
        "schema": context["schema"], "complete": False,
        "expected_trace": context["expected_trace"],
        "observed_trace": context["observed_trace"],
        "identity_matched": context["identity_matched"],
        "incomplete_reasons": sorted(set(context["incomplete_reasons"]
                                         + ["finite-report-budget"])),
        "full_context_identity": identity(json.dumps(
            context, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("utf-8")),
        "omitted_context_line_record_count": len(context.get("line_records", [])),
        "gcc_access_counts": gcc, "gic_value_two_counts": gic,
        "other_or_unrecognized_count": context.get("other_or_unrecognized", {}).get("count"),
        "original_diagnostic_findings_retained": True,
        "summary_only": True,
    }

# Fields a record summary retains verbatim; absent keys are listed instead.
RECORD_SUMMARY_FIELDS = ("schema", "phase", "profile", "passed", "error", "started_utc", "completed_utc",
                         "qemu_launch_attempted", "qemu_exit_code", "guest_checks_completed",
                         "guest_kernel_boot_observed", "guest_pid1_observed", "guest_executed",
                         "qemu_binary_unchanged", "observation_artifacts_verified_unchanged",
                         "build_completed", "guest_started", "kernel_rebuilt", "modules_rebuilt",
                         "workflow_commit", "workflow_run_id", "workflow_run_attempt",
                         "qemu_source_commit", "qemu_source_tree", "linux_source_commit", "linux_source_tree",
                         "pdc_trace_file_limit_bytes", "physical_hardware_tested", "host_hardware_forwarding")

def compact_record(record):
    result = {key: record[key] for key in RECORD_SUMMARY_FIELDS if key in record}
    result["absent_fields"] = [key for key in RECORD_SUMMARY_FIELDS if key not in record]
    require(len(json.dumps(result, ensure_ascii=True).encode("utf-8")) <= 16 * 1024,
            "record-summary-budget")
    return result

# Fixed driver symbols distinguish actual built-in/module/absent inputs;
# retain literal lines only and keep the original sync-state field intact.
# Independent entry points may extend this tuple with their own symbols.
CONFIG_SYMBOLS = (
    "CONFIG_FW_DEVLINK_SYNC_STATE_TIMEOUT",
    "CONFIG_QCOM_ICC_BWMON",
    "CONFIG_CRYPTO_DEV_QCE",
    "CONFIG_QCOM_BAM_DMA",
    "CONFIG_VIDEO_QCOM_VENUS",
    "CONFIG_SM_VIDEOCC_8250",
    "CONFIG_SM_DISPCC_8250",
    "CONFIG_DRM",
    "CONFIG_DRM_MSM",
    "CONFIG_DRM_MSM_MDSS",
    "CONFIG_DRM_MSM_DPU",
    "CONFIG_SCSI_UFSHCD",
    "CONFIG_SCSI_UFS_QCOM",
    "CONFIG_USB",
    "CONFIG_USB_DWC3",
    "CONFIG_USB_DWC3_QCOM",
    "CONFIG_SCSI",
    "CONFIG_BLK_DEV_SD",
    "CONFIG_PHY_QCOM_QMP_UFS",
    "CONFIG_ARM_SMMU",
    "CONFIG_SCSI_UFSHCD_PLATFORM",
    "CONFIG_PHY_QCOM_QMP",
    "CONFIG_IOMMU_DEFAULT_DMA_STRICT",
    "CONFIG_PHY_QCOM_QMP_COMBO",
    "CONFIG_PHY_QCOM_USB_SNPS_FEMTO_V2",
    "CONFIG_USB_DWC3_HOST",
    "CONFIG_USB_DWC3_GADGET",
    "CONFIG_USB_DWC3_DUAL_ROLE",
    "CONFIG_USB_GADGET",
    "CONFIG_USB_XHCI_HCD",
    "CONFIG_USB_XHCI_PLATFORM",
    "CONFIG_USB_ROLE_SWITCH",
    "CONFIG_TYPEC",
    "CONFIG_TYPEC_TCPM",
    "CONFIG_TYPEC_QCOM_PMIC",
    "CONFIG_DRM_BRIDGE",
    "CONFIG_DRM_AUX_BRIDGE",
    "CONFIG_DRM_AUX_HPD_BRIDGE",
    "CONFIG_REGULATOR_QCOM_USB_VBUS",
    "CONFIG_TYPEC_MUX_FSA4480",
)

def ufs_data_observation(archive, docs, serial):
    """Observe original JSON, literal lines and complete disk bytes as data only."""
    run, launch, finish = (docs[name] for name in
                          ("guest/run.json", "guest/launch.json", "result.json"))
    standalone = docs["ufs-result.json"]
    require(type(finish.get("ufs_reference")) is dict
            and standalone == finish["ufs_reference"], "ufs-finish-child-association")
    native = []
    for number, row, terminated in lines(serial):
        if b"TB371FC_UFS_REFERENCE_V1 " in row:
            require(len(native) < 64, "ufs-literal-count-budget")
            native.append(excerpt(number, row, terminated, cap=1024))
    disk = member(archive, "guest/ufs-reference-lun0.raw", 64 * MIB)
    require(len(disk) == 64 * MIB, "ufs-owned-disk-size")
    offset, length = 4 * MIB, 32768
    payload = disk[offset:offset + length]
    expected = bytes((index * 37 + 0x61) & 255 for index in range(length))
    final_disk = {**identity(disk), "payload_bytes": len(payload),
                  "payload_sha256": hashlib.sha256(payload).hexdigest(),
                  "payload_matches_expected": payload == expected,
                  "outside_payload_zero": not any(disk[:offset]) and not any(disk[offset + length:]),
                  "entire_disk_zero": not any(disk)}
    child = run.get("ufs_reference")
    return {
        "schema": "tb371fc-ufs-failed-run-data-observation-v1",
        "source_run": SOURCE_RUN, "source_head": SOURCE_HEAD,
        "source_guest_passed": False, "domain_acceptance_parsers_executed": False,
        "independent_runtime_child_qualification_recomputed": False,
        "record_field_names": {name: sorted(docs[name]) for name in
                               ("guest/run.json", "guest/launch.json", "ufs-result.json")},
        "physical_hardware_tested_declarations": {
            name: {"present": "physical_hardware_tested" in record,
                   **({"value": record["physical_hardware_tested"]}
                      if "physical_hardware_tested" in record else {})}
            for name, record in (("run", run), ("launch", launch))},
        "host_hardware_forwarding_declarations": {
            name: {"present": "host_hardware_forwarding" in record,
                   **({"value": record["host_hardware_forwarding"]}
                      if "host_hardware_forwarding" in record else {})}
            for name, record in (("run", run), ("launch", launch))},
        "original_consumer_child": child,
        "original_finish_child": standalone,
        "native_literal_lines": native, "native_literal_count": len(native),
        "native_lines_are_acceptance_result": False,
        "serial": identity(serial),
        "original_serial_snapshot_matches": (
            pair(run["observation_snapshot_identities"]["serial"]) == identity(serial)
            if type(run.get("observation_snapshot_identities")) is dict
            and type(run["observation_snapshot_identities"].get("serial")) is dict else None),
        "disk_member": PREFIX + "guest/ufs-reference-lun0.raw", "whole_disk_observation": final_disk,
        "consumer_final_disk_equals_observation": (
            child["final_disk"] == final_disk
            if type(child) is dict and type(child.get("final_disk")) is dict else None),
        "initial_disk_bytes_independently_reread": False,
        "physical_hardware_qualification": False,
    }

def review_members(archive):
    raw_json = {name: member(archive, name, 4 * MIB) for name in JSON_NAMES}
    docs = {name: object_json(raw) for name, raw in raw_json.items()}
    require(identity(raw_json["prepare.json"])["sha256"] == PREPARE_SHA, "prepare-external-sha")
    require(identity(raw_json["qemu-artifact-contract.json"]) == CONTRACT_PIN, "contract-pin")
    require(identity(raw_json["inputs/icc-bundle/bundle.json"]) == MANIFEST_PIN, "bundle-manifest-pin")
    prepare, finish, build, launch, run = (docs[name] for name in JSON_NAMES[:5])
    require(prepare.get("workflow_commit") == SOURCE_HEAD
            and prepare.get("workflow_run_id") == str(SOURCE_RUN)
            and prepare.get("workflow_run_attempt") == "1"
            and prepare.get("phase") == "prepare" and prepare.get("passed") is True,
            "prepare-source-association")
    require(finish.get("workflow_commit") == SOURCE_HEAD
            and finish.get("workflow_run_id") == str(SOURCE_RUN)
            and finish.get("phase") == "finish" and finish.get("passed") is False,
            "finish-source-association")
    require(build.get("build_completed") is True and build.get("guest_started") is False,
            "existing-build-declaration")
    require(run.get("profile") == build.get("profile") == launch.get("profile")
            and type(run.get("profile")) is str, "profile-association")
    # These are identity comparisons, not a repeat of the original validators.
    require(run.get("artifacts") == launch.get("artifacts") == build.get("artifacts")
            and type(build.get("artifacts")) is dict, "input-inventory-association")
    input_ids = {}
    for name in ("Image", "init", "initramfs.cpio.gz", "consumer.dtb", "round17-baseline.dtb"):
        relative = "inputs/icc-bundle/Image" if name == "Image" else "inputs/" + name
        observed = identity(member(archive, relative, 128 * MIB))
        require(observed == pair(build["artifacts"].get(name)), "input-member-identity")
        input_ids[name] = {"member": PREFIX + relative, **observed}
    for name, expected in launch.get("launch_artifacts", {}).items():
        require(name in input_ids and pair(expected) == pair(input_ids[name]),
                "declared-launch-input-identity")
    # Read only the existing config leaf; do not parse Kconfig or infer defaults.
    config_raw = member(archive, "inputs/icc-bundle/config", MIB)
    config_identity = identity(config_raw)
    require(config_identity == pair(prepare.get("bundle_leaves", {}).get("config")),
            "config-prepare-identity")
    require(config_identity == pair(docs["inputs/icc-bundle/bundle.json"].get(
                "public_files", {}).get("config")), "config-manifest-identity")
    config_fields = {}
    for symbol in CONFIG_SYMBOLS:
        encoded_symbol = symbol.encode("ascii")
        config_count, config_lines = 0, []
        for number, row, terminated in lines(config_raw):
            if (row.startswith(encoded_symbol + b"=")
                    or row == b"# " + encoded_symbol + b" is not set"):
                config_count += 1
                if len(config_lines) < 16:
                    config_lines.append(excerpt(number, row, terminated, cap=512))
        config_fields[symbol] = {
            **config_identity, "member": PREFIX + "inputs/icc-bundle/config",
            "symbol": symbol,
            "matching_rule": "literal assignment prefix or exact disabled line",
            "matching_line_count": config_count, "symbol_missing": config_count == 0,
            "matching_lines": config_lines, "match_sample_limit": 16,
            "sample_line_byte_limit": 512, "physical_line_delimiter": "LF",
            "all_matching_lines_reported": len(config_lines) == config_count,
            "all_returned_line_text_complete": all(not item["truncated"] for item in config_lines),
            "prepare_identity_matched": True, "manifest_identity_matched": True,
            "value_or_default_inferred": False,
        }
    serial = member(archive, "guest/serial.log", 64 * MIB)
    trace = member(archive, "guest/pdc-mmio.log", 128 * MIB)
    observations = {"serial": observation(serial), "trace": observation(trace, trace=True)}
    diagnostics = run.get("failure_observation_artifacts")
    require(type(diagnostics) is dict, "failure-diagnostic-object")
    comparisons = {}
    for name, field in (("serial", "serial"), ("trace", "pdc_trace_artifact")):
        declared = diagnostics.get(name)
        require(type(declared) is dict and declared.get("qualified") is False,
                "failure-diagnostic-qualified-flag")
        require(run.get(field) == declared, "failure-diagnostic-record-association")
        if "bytes" in declared or "sha256" in declared:
            require(pair(declared) == pair(observations[name]), "failure-diagnostic-byte-identity")
            if "line_count" in declared:
                require(type(declared["line_count"]) is int
                        and declared["line_count"] == observations[name]["line_count"],
                        "failure-diagnostic-line-count")
            comparisons[name] = {"identity_matched": True, "declared": declared}
        else:
            require(type(declared.get("error")) is str, "failure-diagnostic-error-schema")
            comparisons[name] = {"identity_matched": False, "declared": declared,
                                 "reason": "original diagnostic read did not produce a usable identity"}
    result = {
        "json_members": {name: identity(raw) for name, raw in raw_json.items()},
        "records": {name: compact_record(docs[name]) for name in JSON_NAMES[:5]},
        "original_observation_snapshot_identities": run.get("observation_snapshot_identities"),
        "failure_diagnostic_identity_comparison": comparisons,
        "bundle_config_sync_state_timeout": config_fields["CONFIG_FW_DEVLINK_SYNC_STATE_TIMEOUT"],
        "bundle_config_driver_symbols": {
            symbol: value for symbol, value in config_fields.items()
            if symbol != "CONFIG_FW_DEVLINK_SYNC_STATE_TIMEOUT"
        },
        "input_member_identities": input_ids, "serial": observations["serial"],
        "trace": observations["trace"],
        "boot_and_pid1": {
            "declared": {name: run.get(name) for name in
                         ("guest_kernel_boot_observed", "guest_pid1_observed")},
            "raw_marker_line_numbers": observations["serial"]["raw_marker_line_numbers"],
            "interpretation": "JSON flags and literal raw matches are separate observations"},
        "declared_qemu_identity": run.get("qemu"),
        "qemu_artifact_contract_member": docs["qemu-artifact-contract.json"],
        "runtime_declared_qemu_artifact_contract": run.get("qemu_artifact_contract"),
        "source_guest_result": "failed; original failed run is not rerun or reversed",
        "finish_error_is_root_cause_claimed": False,
        "elf_bytes_independently_rehashed": False,
        "private_launch_copies_independently_rehashed": False,
        "input_image_member_independently_rehashed": True,
        "bundle_signature_or_dependency_graph_reverified": False,
        "domain_acceptance_parsers_executed": False,
        "physical_hardware_qualification": False,
        "ufs_data_observation": ufs_data_observation(archive, docs, serial),
        "complete_json_exports": {name: raw_json[name].decode("utf-8", errors="strict") for name in
                                  ("guest/run.json", "guest/launch.json", "ufs-result.json")},
    }
    result["trace_context"] = trace_context(trace)
    return result, serial

def write_reports(out, report, serial):
    # Keep the original 256 KiB CPU/trace summary bound. UFS data and complete
    # JSON originals have separate explicit budgets and identities, never code.
    finite = {key: value for key, value in report.items()
              if key not in ("ufs_data_observation", "complete_json_exports")}
    extra = []
    if "ufs_data_observation" in report:
        data = json.dumps(report["ufs_data_observation"], sort_keys=True, ensure_ascii=True,
                          separators=(",", ":"))
        require(len(data.encode("utf-8")) <= 64 * 1024, "ufs-data-report-budget")
        extra.append(("ufs-data-review.json", (data + "\n").encode("utf-8"),
                      "TB371FC_UFS_DATA_REVIEW_JSON " + data))
    if "complete_json_exports" in report:
        exports = report["complete_json_exports"]
        names = {"guest/run.json": "guest-run-complete.json",
                 "guest/launch.json": "guest-launch-complete.json",
                 "ufs-result.json": "ufs-result-complete.json"}
        require(type(exports) is dict and set(exports) == set(names), "complete-json-inventory")
        for name, filename in names.items():
            require(type(exports[name]) is str, "complete-json-text")
            raw = exports[name].encode("utf-8")
            require(0 < len(raw) <= MIB, "complete-json-original-budget")
            envelope = json.dumps({"member": PREFIX + name, "identity": identity(raw),
                                   "text_decoding": "strict UTF-8; original bytes retained",
                                   "text": exports[name]}, ensure_ascii=True, separators=(",", ":"))
            require(len(envelope.encode("utf-8")) <= 8 * MIB, "complete-json-console-budget")
            extra.append((filename, raw, "TB371FC_JSON_MEMBER_COMPLETE_JSON " + envelope))
    if extra:
        finite["data_export_identities"] = {name: identity(raw) for name, raw, _line in extra}

    def encoded():
        compact = json.dumps(finite, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
        return ("TB371FC_CPUFREQ_FAILED_RUN_ARTIFACT_REVIEW_JSON " + compact + "\n",
                json.dumps(finite, indent=2, sort_keys=True, ensure_ascii=True) + "\n")
    printable, pretty = encoded()
    if max(len(pretty.encode("utf-8")), len(printable.encode("utf-8"))) > REPORT_LIMIT:
        if "trace_context" in report:
            report["trace_context"] = bounded_trace_context_summary(report["trace_context"])
            finite["trace_context"] = report["trace_context"]
            report["diagnostic_completed"] = False
            finite["diagnostic_completed"] = False
            printable, pretty = encoded()
    require(max(len(pretty.encode("utf-8")), len(printable.encode("utf-8"))) <= REPORT_LIMIT,
            "finite-report-budget")
    out.mkdir(parents=True, exist_ok=False)
    (out / "review.json").write_text(pretty, encoding="utf-8")
    body = ["# CPUFreq failed-run artifact data review", "",
            "Reader completion is separate from the original failed guest.",
            "No payload, validator, kernel, build, QEMU or guest was executed.", "",
            "Source run: https://github.com/" + REPOSITORY + "/actions/runs/" + str(SOURCE_RUN),
            "Source head: " + SOURCE_HEAD,
            "Artifact SHA256: " + ZIP_PIN["sha256"], "",
            "Original artifact data read completed: "
            + str(report.get("original_diagnostic_completed", False)), "",
            "Trace-context completed: " + str(report["diagnostic_completed"]), "",
            "The original artifact read and the bounded trace context are separate:",
            "a report budget limit downgrades only the trace-context completion state,",
            "never the already-read original findings or the complete serial text.", "",
            "Trace-context completeness is separate from retained original diagnostics.",
            "A context budget limit is reported as incomplete, without dropping the original findings.", "",
            "JSON flags are preserved; raw marker line numbers are reported separately.",
            "Missing exit code or timing fields remain absent.",
            "Trace counts are lexical observations, not hardware acceptance.", ""]
    (out / "review.md").write_text("\n".join(body), encoding="utf-8")
    print(printable, end="")
    if serial is not None and len(serial) <= MIB:
        (out / "serial-complete.txt").write_bytes(serial)
        full = json.dumps({"identity": identity(serial), "physical_line_delimiter": "LF",
                           "text_decoding": "UTF-8 with replacement; text file retains exact raw bytes",
                           "text": serial.decode("utf-8", errors="replace")},
                          ensure_ascii=True, separators=(",", ":"))
        require(len(full.encode("utf-8")) <= 8 * MIB, "complete-serial-console-budget")
        print("TB371FC_SERIAL_COMPLETE_JSON " + full)
    for name, raw, printable in extra:
        (out / name).write_bytes(raw)
        print(printable)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("archive", "run-metadata", "artifact-metadata", "job-metadata", "output"):
        parser.add_argument("--" + flag, type=Path, required=True)
    args = parser.parse_args()
    report = {"schema": "tb371fc-cpufreq-failed-run-artifact-data-review-v1",
              "diagnostic_completed": False, "source_guest_passed": False,
              "started_utc": datetime.now(timezone.utc).isoformat(),
              "reader_workflow_commit": os.environ.get("GITHUB_SHA"),
              "reader_workflow_run": os.environ.get("GITHUB_RUN_ID"),
              "payload_execution_performed": False, "guest_rerun_performed": False}
    serial, status = None, 1
    retained = {}
    try:
        for name, path in (("reader_source", Path(__file__)), ("run_api", args.run_metadata),
                           ("artifact_api", args.artifact_metadata), ("job_api", args.job_metadata)):
            retained[name] = (path, snapshot(path, 4 * MIB))
        run, artifact, job = (object_json(retained[name][1])
                              for name in ("run_api", "artifact_api", "job_api"))
        report["source"] = api_binding(run, artifact, job)
        zip_raw = snapshot(args.archive, ZIP_PIN["bytes"])
        require(identity(zip_raw) == ZIP_PIN, "zip-identity")
        archive, zip_summary = open_archive(zip_raw)
        with archive:
            report["archive"] = {**ZIP_PIN, **zip_summary}
            findings, serial = review_members(archive)
        for name, (path, raw) in retained.items():
            require(snapshot(path, 4 * MIB) == raw, "retained-source-or-metadata-changed")
        require(snapshot(args.archive, ZIP_PIN["bytes"]) == zip_raw, "retained-archive-changed")
        report["retained_inputs"] = {name: identity(raw) for name, (_, raw) in retained.items()}
        report.update(findings)
        report["original_archive_verified_unchanged"] = True
        report["original_diagnostic_completed"] = True
        report["diagnostic_completed"] = findings["trace_context"]["complete"]
        status = 0 if report["diagnostic_completed"] else 1
    except Exception as error:
        serial = None
        report["diagnostic_completed"] = False
        report["error"] = {"type": type(error).__name__, "message": str(error)[:240]}
    report["completed_utc"] = datetime.now(timezone.utc).isoformat()
    write_reports(args.output, report, serial)
    return status if report["diagnostic_completed"] else 1

if __name__ == "__main__":
    raise SystemExit(main())
