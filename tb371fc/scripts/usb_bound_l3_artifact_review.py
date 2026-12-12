#!/usr/bin/env python3
"""Inspect one fixed full-DT artifact: USB bindings and observed sync-state waits."""
import argparse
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
SOURCE_RUN = 48906394370
SOURCE_JOB = 150410280737
SOURCE_HEAD = "dea90e10549511e78ba35fbc6a84ab637b95f55d"
SOURCE_TREE = "81e107c2d89fd225ce1d5ed29b735595080ed31e"
SOURCE_BRANCH = "codex/cpufreq-usb-full-dt-runtime-20261212-847964cc"
READER_BRANCH = "refs/heads/codex/usb-bound-l3-data-review-20261212-847964cc"
ARTIFACT_ID = 16585818356
ARTIFACT_NAME = "tb371fc-cpufreq-runtime-" + SOURCE_HEAD + "-1"
ZIP_PIN = {"bytes": 16704419,
           "sha256": "fd162ebd7801d531073b47313155af3a0163db849c148d0539dc01deb78d136c"}
# These original member identities were retained by the same completed runtime.
# This reader rehashes their actual archive bytes; it does not execute a validator.
MEMBER_PINS = {
    "prepare.json": {"bytes": 50845,
        "sha256": "91331e1f031af6076f4363d6bcbc996d8a9dfe86a842b1d107806ce8c5713c09"},
    "guest/launch.json": {"bytes": 54200,
        "sha256": "21e747334256d78f2c1cba290efb86a73b132062144e8ad84ba348938c12400c"},
    "guest/run.json": {"bytes": 67406,
        "sha256": "1e1f64b98641703aba37d392251a551fd00cd31dad4f7b83bc315197a6e4caca"},
    "guest/serial.log": {"bytes": 187444,
        "sha256": "fe99b6d594b64491489f277e17f4bbf23270a847f7331afa7b7928999ad98612"},
}
SERIAL_LF_COUNT = 1870
SOURCE_PINS = {
    "qemu_source_commit": "20ea7a128e0fbc6262a37d15494800ec8c5ca3f4",
    "qemu_source_tree": "014ef193226a1754542a15327f32254d7c60aee5",
    "linux_source_commit": "1405dc794b0546c39f6074a263abacafb15d252c",
    "linux_source_tree": "5408268135e798db9eb87ab25e8a2b68b7592396",
    "source_run_id": 48899085714, "source_artifact_id": 16586470469,
    "bundle_source_run_id": 48854673445, "bundle_source_artifact_id": 16560659519,
    "bundle_actual_producer_commit": "02a94b4b7c4e90e7d121fe8412db1b5c04f4184f",
    "bundle_actual_producer_tree": "f9fa597cae4db161b8e4961e38f29549936db304",
}
# Syntax sources only. No Kconfig default or old run census is a current fact.
PENDING_SOURCE = {
    "repository": "gregkh/linux",
    "commit": "85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e",
    "driver_core": "drivers/base/core.c",
    "board_dtsi": "arch/arm64/boot/dts/qcom/sm8250.dtsi",
}
PENDING_MARKER = b"sync_state() pending due to "
PENDING_LIMIT = 128
PROVIDER_ROLES = ("wrapper", "core", "hs_phy", "ss_phy", "vbus", "typec", "retimer", "sbu_mux")
INVESTIGATED_ROLES = ("typec", "retimer", "sbu_mux")
QUALIFICATION_FLAGS = ("guest_kernel_boot_observed", "guest_pid1_observed", "guest_checks_completed")
L3_ERROR = ("selected CPU transition lacks the derived L3 request; "
            "unresolved ICC sync floor is not a pass")

PREFIX = "cpufreq-runtime/"
MIB = 1024 * 1024
REPORT_LIMIT = 128 * 1024
JSON_NAMES = ("prepare.json", "guest/launch.json", "guest/run.json")
USB_MARKER = b"TB371FC_USB_REFERENCE_V1 "
MODULE_FILES = (
    "aux-bridge.ko", "ctn730-wlc.ko", "drm.ko", "drm_display_helper.ko",
    "drm_kms_helper.ko", "drm_panel_orientation_quirks.ko", "gt9772.ko", "hi1339.ko",
    "nt36523_ts.ko", "panel-novatek-nt36523.ko", "ps5169.ko", "s5k4h7.ko",
    "snd-soc-tfa98xx.ko", "tb371fc-ktz8866.ko", "v4l2-cci.ko",
    "aux-hpd-bridge.ko", "phy-qcom-qmp-combo.ko", "phy-qcom-snps-femto-v2.ko",
    "qcom_pmic_tcpm.ko", "qcom_usb_vbus-regulator.ko", "tcpm.ko",
)
MODULE_NAMES = {name[:-3].replace("-", "_") for name in MODULE_FILES}
ROLES = {"wrapper", "core", "hs_phy", "ss_phy", "vbus", "typec", "retimer",
         "sbu_mux", "role_switch", "typec_port"}
NAMES = {"connector", "usb_role_switch", "data_role", "power_role", "orientation"}
RECORD_FIELDS = {
    "configuration": ("module_profile", "manifest_sha256", "plan_sha256", "module_count", "provider_count"),
    "module": ("index", "name", "filename", "sha256", "open_rc", "load_rc", "close_rc"),
    "provider": ("index", "role", "rc"),
    "identity": ("role", "key", "value"),
    "class": ("role", "rc"),
    "link": ("name", "rc", "value"),
    "attribute": ("name", "rc", "value_hex"),
    "unattached": ("scan_rc", "partner_count", "cable_count"),
    "window": ("started_ns", "completed_ns", "attempts"),
    "result": ("module_count", "providers", "classes", "failures"),
}
NUMBER_KEYS = {"index", "rc", "open_rc", "load_rc", "close_rc", "module_count",
               "provider_count", "scan_rc", "partner_count", "cable_count",
               "started_ns", "completed_ns", "attempts", "providers", "classes", "failures",
               "line", "read_rc", "failure_count", "record_count", "complete_line"}
BOOL_KEYS = (
    "passed", "verification_completed", "checks_passed", "launch_inputs_verified",
    "retained_serial_verified", "retained_bundle_verified", "boot_and_pid1_observed",
    "source_and_artifacts_unchanged", "launch_binding_verified", "retained_module_header_verified",
    "complete_board_qualified", "cpu_frequency_qualified_by_this_child",
    "ufs_data_qualified_by_this_child", "phy_ready_mmio_qualified",
    "host_or_gadget_enumeration_qualified", "usb_transfers_qualified",
    "pd_exchange_or_physical_port_qualified", "icc_sync_state_qualified",
    "hidden_role_attribute_read", "class_device_of_node_assumed", "no_peer_observed",
    "atomic_or_persistent_state", "qemu_launch_attempted", "qemu_binary_unchanged",
    "guest_checks_completed", "guest_kernel_boot_observed", "guest_pid1_observed",
    "observation_artifacts_verified_unchanged", "build_completed", "guest_started",
    "kernel_rebuilt", "modules_rebuilt", "physical_hardware_tested", "host_hardware_forwarding",
)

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

def safe_field(key, value):
    """Select finite public ABI fields; omit arbitrary tokens and environment paths."""
    if key in NUMBER_KEYS or key == "qemu_exit_code":
        return value if type(value) is int and -4095 <= value <= 2**64 - 1 else None
    if key in BOOL_KEYS:
        return value if type(value) is bool else None
    if type(value) is not str:
        return None
    if key.endswith("sha256") or key == "sha256":
        return value if re.fullmatch(r"[0-9a-f]{64}", value) else None
    if key == "filename":
        return value if value in MODULE_FILES else None
    if key == "name":
        return value if value in MODULE_NAMES | NAMES else None
    if key == "role":
        return value if value in ROLES else None
    if key == "key":
        return value if value in {"path", "node", "driver", "parent", "entry"} else None
    if key == "module_profile":
        return value if value == "usb21-v1" else None
    if key in {"raw_hex", "value_hex"}:
        return value if value == "-" or re.fullmatch(r"(?:[0-9a-f]{2}){1,63}", value) else None
    if key in {"value", "path", "node", "driver", "parent", "target", "entry"}:
        if value == "unavailable":
            return value
        if (len(value) <= 768 and value.startswith("/sys/") and
                re.fullmatch(r"/sys/[A-Za-z0-9_@,.:+/-]+", value) and
                not {".", ".."}.intersection(value.split("/"))):
            return value
        if re.fullmatch(r"port[0-9]{1,4}|[A-Za-z0-9_@,.:+-]{1,160}-role-switch", value):
            return value
        return None
    if key in {"schema", "phase", "stage", "profile"}:
        return value if re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", value) else None
    return None

def selected_fields(record, keys):
    require(type(record) is dict, "diagnostic-record-object")
    result, absent, omitted = {}, [], []
    for key in keys:
        if key not in record:
            absent.append(key)
            continue
        value = safe_field(key, record[key])
        if value is None:
            omitted.append(key)
        else:
            result[key] = value
    if absent:
        result["absent_fields"] = absent
    if omitted:
        result["omitted_invalid_fields"] = omitted
    return result

def record_summary(record):
    result = selected_fields(record, ("schema", "phase", "stage", "profile",
                                     "qemu_exit_code", *BOOL_KEYS))
    result["error"] = error_summary(record.get("error"))
    return result

def usb_summary(record):
    result = record_summary(record)
    result.update(selected_fields(record, ("failure_count", "record_count", "complete_line")))
    # These are the consumer's retained declarations, not rerun qualification.
    rows = record.get("modules")
    if type(rows) is list:
        require(len(rows) <= 21, "usb-module-summary-count")
        result["modules"] = [selected_fields(row, ("line", "name", "filename", "sha256",
                                                   "open_rc", "load_rc", "close_rc", "passed"))
                             for row in rows]
    for group, allowed, keys in (
            ("providers", ROLES, ("line", "rc", "path", "node", "driver")),
            ("classes", ROLES, ("line", "rc", "path", "parent", "entry")),
            ("component_links", NAMES, ("line", "rc", "target")),
            ("typec_attributes", NAMES, ("line", "read_rc", "raw_hex", "passed"))):
        values = record.get(group)
        if type(values) is dict:
            require(len(values) <= 10, "usb-group-summary-count")
            result[group] = {name: selected_fields(row, keys) for name, row in values.items()
                             if name in allowed}
            result[group + "_omitted_names"] = sum(name not in allowed for name in values)
    for name, keys in (
            ("unattached", ("line", "scan_rc", "partner_count", "cable_count", "no_peer_observed")),
            ("observation_window", ("started_ns", "completed_ns", "attempts", "atomic_or_persistent_state"))):
        if type(record.get(name)) is dict:
            result[name] = selected_fields(record[name], keys)
    return result

def plan_summary(value):
    require(type(value) is dict and type(value.get("modules")) is list
            and len(value["modules"]) <= 21, "declared-usb-plan-shape")
    result = selected_fields(value, ("schema", "module_profile", "sha256"))
    result["modules"] = []
    for row in value["modules"]:
        item = selected_fields(row, ("name", "filename"))
        deps = row.get("depends")
        require(type(deps) is list and len(deps) <= 21, "declared-usb-dependency-count")
        item["depends"] = [name for name in deps if type(name) is str and name in MODULE_NAMES]
        item["omitted_dependencies"] = len(deps) - len(item["depends"])
        result["modules"].append(item)
    result["recomputed_or_loaded"] = False
    return result

def serial_records(raw):
    """Read LF-delimited marker fields only; do not re-run the native USB validator."""
    records, count = [], 0
    for number, line in enumerate(raw.split(b"\n"), 1):
        if USB_MARKER not in line:
            continue
        count += 1
        require(count <= 70, "usb-marker-count")
        item = {"physical_line": number, "selected_index": count - 1,
                "line_identity_excluding_lf": identity(line)}
        if line.count(USB_MARKER) != 1:
            item["shape_error"] = "duplicate-marker"
            records.append(item)
            continue
        payload = line.split(USB_MARKER, 1)[1]
        # UART CR immediately before LF is a line terminator for the consumer.
        if payload.endswith(b"\r"):
            payload = payload[:-1]
            item["trailing_cr_removed_for_fields"] = True
        item["payload_identity"] = identity(payload)
        if not 0 < len(payload) <= 960:
            item["shape_error"] = "payload-size"
            records.append(item)
            continue
        try:
            text = payload.decode("ascii")
        except UnicodeError:
            item["shape_error"] = "non-ascii-payload"
            records.append(item)
            continue
        pairs = [part.split("=") for part in text.split(" ")]
        if (not re.fullmatch(r"[!-~]+(?: [!-~]+)*", text) or
                not all(len(pair) == 2 and pair[0] and pair[1] for pair in pairs) or
                len({pair[0] for pair in pairs}) != len(pairs)):
            item["shape_error"] = "ambiguous-fields"
            records.append(item)
            continue
        values = dict(pairs)
        kind = values.get("record")
        if kind not in RECORD_FIELDS:
            item["shape_error"] = "unknown-record-kind"
            records.append(item)
            continue
        keys = RECORD_FIELDS[kind]
        item["record"] = kind
        item["field_set_matches_public_shape"] = set(values) == {"record", *keys}
        item["unknown_field_count"] = len(set(values) - {"record", *keys})
        for key in keys:
            value = values.get(key)
            if key in NUMBER_KEYS and type(value) is str and re.fullmatch(r"-?(?:0|[1-9][0-9]{0,19})", value):
                values[key] = int(value)
        item["fields"] = selected_fields(values, keys)
        records.append(item)
    return {"marker_count": count, "records": records,
            "semantic_validation_executed": False, "raw_lines_emitted": False}

def error_summary(value):
    """Expose a fixed diagnostic label and identity, never arbitrary error text."""
    if value is None:
        return {"present": False}
    message, kind = (value.get("message"), value.get("type")) if type(value) is dict else (value, None)
    result = {"present": True, "message_emitted": False}
    if type(kind) is str and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", kind):
        result["type"] = kind
    if type(message) is str:
        result["message_identity"] = identity(message.encode("utf-8"))
        result["known_code"] = ("selected_cpu_missing_derived_l3_request"
                                if message == L3_ERROR else "unclassified")
        result["exact_known_message_match"] = message == L3_ERROR
    else:
        result["message_type"] = type(message).__name__
    return result


def pending_census(raw, usb_complete_line):
    """Observe literal warnings, not the final state of device links."""
    rows, unparsed, counts = [], [], {"icc": 0, "rpmh": 0, "other": 0}
    links = {"icc": set(), "rpmh": set(), "other": set()}
    expression = re.compile(
        rb"(?<!\S)([A-Za-z0-9_@,.:+-]{1,160}): sync_state\(\) pending due to "
        rb"([A-Za-z0-9_@,.:+-]{1,160})\r?$")
    timestamp = re.compile(rb"^(?:<[0-9]{1,2}>)?\[\s*([0-9]{1,12})\.([0-9]{1,9})\]\s")
    selected = 0
    for number, line in enumerate(raw.split(b"\n"), 1):
        if PENDING_MARKER not in line:
            continue
        selected += 1
        require(selected <= PENDING_LIMIT, "pending-observation-count")
        item = {"physical_line": number, "line_identity_excluding_lf": identity(line)}
        if type(usb_complete_line) is int and 1 <= usb_complete_line <= SERIAL_LF_COUNT:
            item["serial_order_relative_to_usb_complete"] = (
                "before" if number < usb_complete_line else
                "after" if number > usb_complete_line else "same")
        found = expression.search(line) if len(line) <= 16384 else None
        if line.count(PENDING_MARKER) != 1 or found is None:
            unparsed.append(item)
            continue
        supplier, consumer = (value.decode("ascii") for value in found.groups())
        category = ("icc" if supplier.endswith(".interconnect") else
                    "rpmh" if supplier in ("18200000.rsc:power-controller",
                                            "18200000.rsc:clock-controller") else "other")
        item.update(supplier=supplier, consumer=consumer, category=category)
        stamp = timestamp.match(line)
        if stamp:
            seconds, fraction = stamp.groups()
            item["kernel_timestamp_ns_literal"] = int(seconds) * 10**9 + int(fraction.ljust(9, b"0"))
        rows.append(item)
        counts[category] += 1
        links[category].add((supplier, consumer))
    return {
        "scope": "literal_wait_observations_in_this_serial",
        "source_syntax": PENDING_SOURCE, "selected_line_count": selected,
        "all_selected_lines_parsed": not unparsed,
        "event_counts": counts,
        "unique_link_counts": {key: len(value) for key, value in links.items()},
        "unique_links": {key: [{"supplier": supplier, "consumer": consumer}
                               for supplier, consumer in sorted(value)]
                         for key, value in links.items()},
        "observations": rows, "unparsed_line_identities": unparsed,
        "forcing_sync_state_literal_count": sum(
            b"Timed out. Forcing sync_state()" in line for line in raw.split(b"\n")),
        "final_pending_state_proven": False,
        "later_driver_binding_does_not_rewrite_earlier_warnings": True,
        "historical_census_reused": False, "raw_lines_emitted": False,
    }


def usb_binding_comparison(child, serial):
    """Compare current retained declarations with current selected marker fields."""
    providers = child.get("providers")
    modules = child.get("modules")
    require(type(providers) is dict and type(modules) is list, "usb-comparison-shape")
    rows = []
    for role in PROVIDER_ROLES:
        declared = providers.get(role)
        observed = [row for row in serial["records"]
                    if row.get("record") == "provider" and row.get("fields", {}).get("role") == role]
        item = {"role": role, "retained_declaration_present": type(declared) is dict,
                "serial_record_count": len(observed)}
        if type(declared) is dict:
            item["declared"] = selected_fields(declared, ("line", "rc", "path", "node", "driver"))
        if len(observed) == 1:
            item["observed"] = selected_fields(observed[0]["fields"], ("index", "role", "rc"))
            item["physical_line"] = observed[0]["physical_line"]
        item["rc_and_line_agree"] = (
            type(declared) is dict and len(observed) == 1
            and type(declared.get("rc")) is int and type(declared.get("line")) is int
            and declared["rc"] == observed[0].get("fields", {}).get("rc")
            and declared["line"] == observed[0]["physical_line"])
        rows.append(item)
    module_rows = []
    for declared in modules:
        require(type(declared) is dict, "usb-comparison-module")
        name = declared.get("name")
        observed = [row for row in serial["records"] if row.get("record") == "module"
                    and row.get("fields", {}).get("name") == name]
        item = selected_fields(declared, ("name", "filename", "line", "open_rc", "load_rc", "close_rc"))
        item["serial_record_count"] = len(observed)
        item["rc_and_line_agree"] = (
            len(observed) == 1 and type(declared.get("line")) is int
            and declared["line"] == observed[0]["physical_line"]
            and all(type(declared.get(key)) is int
                    and declared[key] == observed[0].get("fields", {}).get(key)
                    for key in ("open_rc", "load_rc", "close_rc")))
        module_rows.append(item)
    return {
        "providers": rows, "modules": module_rows,
        "declared_provider_rc_one_count": sum(
            type(providers.get(role)) is dict and type(providers[role].get("rc")) is int
            and providers[role]["rc"] == 1 for role in PROVIDER_ROLES),
        "declared_modules_all_three_rc_zero_count": sum(
            all(type(row.get(key)) is int and row[key] == 0
                for key in ("open_rc", "load_rc", "close_rc")) for row in modules),
        "previously_investigated_roles_current": [row for row in rows if row["role"] in INVESTIGATED_ROLES],
        "comparison_scope": "same_original_serial_and_consumer_declarations",
        "prior_artifact_read": False, "historical_failure_values_inherited": False,
        "native_qualification_recomputed": False,
    }


def review_members(archive):
    raw_json = {name: member(archive, name, MEMBER_PINS[name]["bytes"]) for name in JSON_NAMES}
    raw_serial = member(archive, "guest/serial.log", MEMBER_PINS["guest/serial.log"]["bytes"])
    raw_members = {**raw_json, "guest/serial.log": raw_serial}
    for name, raw in raw_members.items():
        require(identity(raw) == MEMBER_PINS[name], "fixed-original-member-identity")
    require(raw_serial.count(b"\n") == SERIAL_LF_COUNT and raw_serial.endswith(b"\n"),
            "fixed-original-serial-lf")
    docs = {name: object_json(raw) for name, raw in raw_json.items()}
    prepare, launch, run = (docs[name] for name in JSON_NAMES)
    require(prepare.get("workflow_commit") == SOURCE_HEAD
            and prepare.get("workflow_run_id") == str(SOURCE_RUN)
            and prepare.get("workflow_run_attempt") == "1"
            and prepare.get("workflow_event") == "push"
            and prepare.get("workflow_ref") == "refs/heads/" + SOURCE_BRANCH
            and prepare.get("workflow_repository") == REPOSITORY
            and prepare.get("phase") == "prepare" and prepare.get("passed") is True,
            "retained-prepare-run-association")
    for name, expected in SOURCE_PINS.items():
        require(same_json(prepare.get(name), expected), "prepare-source-cohort")
    serial_id = identity(raw_serial)
    snapshots = run.get("observation_snapshot_identities")
    require(type(snapshots) is dict and pair(snapshots.get("serial")) == serial_id,
            "original-consumer-serial-snapshot")
    child = run.get("usb_reference")
    require(type(child) is dict, "retained-consumer-usb-child")
    if "serial" in child:
        require(pair(child["serial"]) == serial_id, "usb-child-serial-snapshot")
    plan = prepare.get("usb_module_plan")
    require(type(plan) is dict, "prepared-usb-plan")
    serial = serial_records(raw_serial)
    flags = {name: {
        "launch": selected_fields(launch, (name,)),
        "run": selected_fields(run, (name,)),
        "existing_finish_expectation_observed": (
            launch.get(name) is False and run.get(name) is True),
    } for name in QUALIFICATION_FLAGS}
    return {
        "members_read": {PREFIX + name: identity(raw) for name, raw in raw_members.items()},
        "member_identities_match_same_runtime_retention": True,
        "source_cohort_from_prepare": {key: prepare[key] for key in SOURCE_PINS},
        "original_prepare": record_summary(prepare),
        "original_launch": record_summary(launch),
        "original_consumer": record_summary(run),
        "original_consumer_usb": usb_summary(child),
        "original_consumer_ufs": record_summary(run["ufs_reference"]) if
            type(run.get("ufs_reference")) is dict else {"present": False},
        "declared_usb_module_plan": plan_summary(plan),
        "declared_associations": {
            "launch_plan_matches_prepare": same_json(launch.get("usb_module_plan"), plan),
            "run_plan_matches_prepare": same_json(run.get("usb_module_plan"), plan),
            "launch_and_run_artifact_identities_match": same_json(
                launch.get("artifacts"), run.get("artifacts")),
        },
        "original_qualification_flags": flags,
        "all_existing_finish_flag_expectations_observed": all(
            value["existing_finish_expectation_observed"] for value in flags.values()),
        "serial_observation": {
            **serial_id, "lf_count": SERIAL_LF_COUNT, "physical_line_count": SERIAL_LF_COUNT,
            "declared_snapshot_identity_matches": True,
            "consumer_child_has_serial_identity": "serial" in child,
            **serial,
            "cpufreq_marker_line_count": sum(b"TB371FC_CPUFREQ_REFERENCE_V1 " in line
                                            for line in raw_serial.split(b"\n")),
        },
        "sync_state_wait_census": pending_census(raw_serial, child.get("complete_line")),
        "usb_binding_comparison": usb_binding_comparison(child, serial),
        "historical_crypto_or_native_inventory_reused": False,
        "bundle_payloads_rehashed": False, "qemu_elf_rehashed": False,
        "trace_or_disk_read": False, "disk_content_comparison_executed": False,
        "separate_orchestrator_child_receipts_read": False,
        "domain_validator_imported_or_executed": False,
        "original_runtime_requalified": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("archive", "run-metadata", "job-metadata", "artifact-metadata", "output"):
        parser.add_argument("--" + flag, type=Path, required=True)
    args = parser.parse_args()
    report = {"schema": "tb371fc-usb-bound-l3-artifact-data-review-v1",
              "diagnostic_completed": False, "original_source_passed": False,
              "reader_workflow_commit": os.environ.get("GITHUB_SHA"),
              "reader_workflow_run": os.environ.get("GITHUB_RUN_ID"),
              "payload_execution_performed": False, "guest_rerun_performed": False,
              "raw_log_emitted": False, "started_utc": datetime.now(timezone.utc).isoformat()}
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
        run, job, artifact = (object_json(retained[name][1]) for name in ("run_api", "job_api", "artifact_api"))
        report["source"] = api_binding(run, artifact, job)
        zip_raw = snapshot(args.archive, ZIP_PIN["bytes"])
        archive, zip_summary = open_archive(zip_raw)
        with archive:
            report["archive"] = {**ZIP_PIN, **zip_summary}
            report.update(review_members(archive))
        for name, (path, raw) in retained.items():
            require(snapshot(path, 2 * MIB) == raw, "retained-reader-or-metadata-changed")
        require(snapshot(args.archive, ZIP_PIN["bytes"]) == zip_raw, "retained-archive-changed")
        report["retained_inputs"] = {name: identity(raw) for name, (_, raw) in retained.items()}
        report["original_archive_verified_unchanged"] = True
        report["diagnostic_completed"] = True
        status = 0
    except Exception as error:
        report["diagnostic_completed"] = False
        report["error"] = {"type": type(error).__name__}
        # Only our fixed validation labels are emitted; arbitrary exception data is not.
        if type(error) is ValueError and re.fullmatch(r"[a-z0-9-]{1,96}", str(error)):
            report["error"]["label"] = str(error)
    report["completed_utc"] = datetime.now(timezone.utc).isoformat()
    raw = (json.dumps(report, indent=2, sort_keys=True, ensure_ascii=True, allow_nan=False) + "\n").encode("utf-8")
    if len(raw) > REPORT_LIMIT:
        report = {"schema": report["schema"], "diagnostic_completed": False,
                  "original_source_passed": False, "raw_log_emitted": False,
                  "error": {"label": "finite-report-budget"}, "unemitted_report_identity": identity(raw)}
        raw = (json.dumps(report, indent=2, sort_keys=True) + "\n").encode("ascii")
        status = 1
    args.output.mkdir(parents=True, exist_ok=False)
    with (args.output / "review.json").open("xb") as stream:
        stream.write(raw)
    print(raw.decode("utf-8"), end="")
    return status


if __name__ == "__main__":
    raise SystemExit(main())
