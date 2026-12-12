#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Finite data-only triage of the fixed #194 600-second QEMU timeout.

Authenticate the original whole ZIP before opening exactly six members.
Unknown member identities are derived from those authenticated bytes and the
original failure-time aliases, not invented from a previous run. Import only
one exact public #193 reader as a data library; the Linux consumer is text/AST
only. No artifact code, strict runtime/L3 validator, guest, ELF, CMS or depmod
is executed. An independent 184-record comparison is not original progress.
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
SOURCE_RUN = 48956510047
SOURCE_JOB = 150575670229
SOURCE_HEAD = "c089f9b86c1d64a2de7e0278b3ffb60fda205061"
SOURCE_TREE = "b59f517539300c34b1ecd8eb084cf459fb4e903d"
SOURCE_BRANCH = "codex/native-mdss-l3-diag-runtime-20261212-847964cc"
READER_BRANCH = "refs/heads/codex/native-timeout-data-review-20261212-847964cc"
ARTIFACT_ID = 16610090600
ARTIFACT_NAME = "tb371fc-cpufreq-runtime-" + SOURCE_HEAD + "-1"
ZIP_PIN = {"bytes": 17508517,
           "sha256": "f85de39dbb818da8f51b56ae19b3e26f5b2cd53a6d6b44abc6696d7a5c533bd5"}
PREFIX = "cpufreq-runtime/"
MIB = 1024 * 1024
TRACE_LIMIT = 64 * MIB
REPORT_LIMIT = 128 * 1024
JSON_NAMES = ("prepare.json", "guest/launch.json", "guest/run.json",
              "inputs/icc-bundle/bundle.json")
SERIAL_NAME = "guest/serial.log"
TRACE_NAME = "guest/pdc-mmio.log"
# These are budgets, not pre-observed member lengths or digests.
MEMBER_CAPS = {**{name: 2 * MIB for name in JSON_NAMES[:3]},
               JSON_NAMES[3]: MIB, SERIAL_NAME: TRACE_LIMIT, TRACE_NAME: TRACE_LIMIT}
PREPARE_SHA256 = "e6030992aa5f10aea97d9905da76aefedc2b4de2fdaa2f152340ef5518be46eb"
MANIFEST_PIN = {"bytes": 84348,
                "sha256": "624fe39f96f87e7de0cef806882d183a44bf4cd9ea73d221d44ae65cbab6db6f"}
PARSER_COMMIT = "178a0f7dab5f99ba0993b78da4ef4cce28a71c85"
PARSER_TREE = "9fb7d244444738e6cea2471add7d982235f6d349"
PARSER_PATH = "tb371fc/scripts/native_mdss_marker_artifact_review.py"
PARSER_PIN = {"bytes": 65197,
              "sha256": "e6643a443c585de9f520ae63df2a92b312d1b65d5acd1b48ce15a6a5342880cb"}
LINUX_REPOSITORY = "cyjin-yl/TB371FC-6.12"
LINUX_COMMIT = "98f336e61974178b51409e2a2293366c8302c6ad"
LINUX_TREE = "33a16314fd75eefc2c834b618a9f5c24b5a56598"
CONSUMER_PATH = "scripts/research/system-kernel/research7-rpmh-clock/mm8013_ktz_consumer.py"
CONSUMER_PIN = {"bytes": 431919,
                "sha256": "9c15cfa9604ae4085dbd5c630767219881b0cfd3b25fe975605a239f72b30400"}
ORCHESTRATOR_PIN = {"bytes": 200763,
                    "sha256": "c8384a1950470661a8f40d5a0d02408f511ff1c1ab8638a31855f3a9590f4f7b"}
QEMU_PIN = {"bytes": 70185896,
            "sha256": "a94897b08a8e0097c85261c895ffac904de67a75ef8d6f57aa338ebef89987fe"}
CONTRACT_PIN = {"bytes": 505,
                "sha256": "337b3ca72955c7ee1737d3280ce3d2ef5aafa508ac1e4a8aca098cfd5963c9bb"}
CONTRACT_SOURCE_PINS = {
    "qemu_board_source": ("hw/arm/lenovo-tb371fc.c", {"bytes": 274032,
        "sha256": "791f3028fd75894d7f959d5f3f7111aebef5211729b144517f467d2394072495"}),
    "model_only_guard": ("tb371fc/scripts/model_only.py", {"bytes": 10194,
        "sha256": "3ebd6f1205add14ea031eb678fbe696249ed52f8606e3cf2801d6e67b435621d"}),
}
SOURCE_PINS = {
    "qemu_source_commit": "4409e9e210450043bd01065cbf1c2e7ce7e553c3",
    "qemu_source_tree": "76e346fc0c97fffb092a4a4701c666de289793f1",
    "linux_source_commit": LINUX_COMMIT, "linux_source_tree": LINUX_TREE,
    "source_run_id": 48920499052, "source_artifact_id": 16593444802,
    "bundle_source_run_id": 48932025463, "bundle_source_artifact_id": 16601260101,
    "bundle_pr_head_commit": "69fa0bae3fe1440a32c9e9bf9f7811e836de5517",
    "bundle_actual_producer_commit": "ae832973454a7b7e71fcf7a9eaf46ed44c5ee6c3",
    "bundle_actual_producer_tree": "a782719f49266592a62506183420a9afcc396392",
    "bundle_kernel_source_commit": "920e1db2525283d98831803c4be2ee217c396aa6",
}
PROFILE = "mm8013-ktz-pdc-llcc-adc5-28-tsens-cpufreq-reference-v1"
MODULE_PROFILE = "usb-qce-hash-bwmon-msm28-v1"
DIAGNOSTIC_PROFILE = "icc-l3-floor-observation-v1"
TIMEOUT_ERROR = "QEMU deadline exceeded after 600 seconds; no completion accepted"
SCHEMA = "tb371fc-native-timeout-artifact-review-v1"
BOOL_FIELDS = (
    "passed", "build_completed", "guest_started", "qemu_launch_attempted",
    "qemu_binary_unchanged", "guest_kernel_boot_observed", "guest_pid1_observed",
    "guest_checks_completed", "source_and_artifacts_unchanged",
    "observation_artifacts_verified_unchanged", "physical_hardware_tested",
    "host_hardware_forwarding", "verification_completed", "checks_passed",
    "complete_board_qualified", "icc_sync_state_qualified", "retained_inputs_verified",
    "retained_serial_verified", "retained_bundle_verified", "boot_and_pid1_observed",
    "mmcx_hardware_state_observed", "ubwc_configuration_observed",
    "icc_convergence_observed", "native_display_qualified", "native_gpu_qualified",
)
FALSE_SCOPE = (
    "original_runtime_requalified", "runtime_result_modified", "guest_pass_granted",
    "qualified", "complete_board_qualified", "physical_hardware_tested",
    "cpu_l3_qualified", "sync_floor_cause_proven", "global_icc_convergence_proven",
    "effective_l3_clock_verified", "original_validator_progress_proven",
    "strict_runtime_or_l3_validator_executed", "consumer_imported_or_executed",
    "artifact_code_or_payload_executed", "guest_rerun_performed",
    "cms_or_depmod_reverified", "producer_operations_reverified",
    "qemu_elf_or_bundle_payloads_read", "original_elf_mutation_proven",
    "original_qemu_exit_observed", "memtx_result_observed", "qom_counters_observed",
    "physical_word_observed", "calibration_observed", "native_gpu_qualified",
    "same_round_migration_qualified", "raw_serial_mmio_or_argv_emitted",
)
TRACE_TAIL_LINES = 128
TRACE_LINE_LIMIT = 512
TRACE_SAMPLE_LIMIT = 16
LEGACY_SAMPLE_EDGE = 8
UART_CONTROL_MAX_LINES = 1000000
UART_CONTROL_LINE_LIMIT = 512
UART_CONTROL_ISSUE_SAMPLE_LIMIT = 8
UART_CONTROL_ORDERED_LIMIT = 64
UART_CONTROL_REGION = "qcom-sm8250-gcc"
UART_CONTROL_ADDRESSES = {
    0x152008: "wrap1-shared-vote",
    0x118000: "wrap1-reset",
    0x118004: "wrap1-m-ahb-cbcr",
    0x118008: "wrap1-s-ahb-cbcr",
    0x1184cc: "wrap1-s4-cbcr",
}
# A bounded hint only selects malformed lines for reporting. It never admits
# an event: every admitted event must pass the unchanged full MMIO_LINE format.
UART_CONTROL_ADDRESS_HINT = re.compile(rb"addr 0x([0-9a-f]{1,16})(?= |$)")
UART_CONTROL_SOURCE_REFERENCES = {
    "hw/arm/lenovo-tb371fc.c": {"bytes": 274032,
        "sha256": "791f3028fd75894d7f959d5f3f7111aebef5211729b144517f467d2394072495"},
    "hw/char/qcom-geni-uart.c": {"bytes": 50414,
        "sha256": "c1fe1af46ec3383f9a080d1ba10f60073dfd59696fccfa363a9567551ebb3e10"},
    "hw/misc/qcom-sm8250-gcc.c": {"bytes": 36304,
        "sha256": "2df91eb9c822475005b3520fdd48c29db3bfe692132764041d6ca1385c32d17b"},
    "hw/misc/qcom-sm8250-gcc-data.inc": {"bytes": 68294,
        "sha256": "2bb0b1acd5801aeb4e4bda93db92420e15640e8ec9e2da77127de1a5c2482946"},
    "include/hw/misc/qcom-sm8250-gcc.h": {"bytes": 1763,
        "sha256": "4b68c077a080cab636cdba0822ebcc0c5e365a7c2555cfc1033db207aafd924a"},
}
I2C9_PROBE_MAX_LINES = 1000000
I2C9_PROBE_LINE_LIMIT = 512
I2C9_PROBE_EVENT_LIMIT = 16
I2C9_PROBE_ISSUE_SAMPLE_LIMIT = 8
I2C9_PROBE_REGION = "qcom-sm8250-geni-i2c"
I2C9_PROBE_ADDRESSES = {
    0xa84068: "GENI_FW_REVISION_RO",
    0xa84064: "GENI_IF_DISABLE_RO",
    0xa84e24: "SE_HW_PARAM_0",
    0xa84254: "SE_GENI_BYTE_GRAN",
}
# Hints identify related rejected lines only; MMIO_LINE remains the admission format.
I2C9_PROBE_ADDRESS_HINT = re.compile(rb"addr 0x([0-9a-f]{1,16})(?= |$)")
I2C9_PROBE_SOURCE_REFERENCES = {
    "qemu": {"repository": REPOSITORY, "commit": SOURCE_PINS["qemu_source_commit"],
             "files": {"hw/misc/qcom-sm8250-geni-i2c.c": {"bytes": 65728,
                 "sha256": "69eb1de0887a3c1cdde1f4c7e9c376b6020f132835363b442bafe2229d2f2c22"}}},
    "linux": {"repository": "gregkh/linux",
              "commit": "85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e", "files": {
        "drivers/i2c/busses/i2c-qcom-geni.c": {"bytes": 28358,
            "sha256": "5725e0024085b484c2a7201c451be4dc63f9514de5cb9f9aa107a4007e624df1"},
        "drivers/soc/qcom/qcom-geni-se.c": {"bytes": 29343,
            "sha256": "c017ff62f386aa20e4289cd55649b7230ba5b8de68ad7d1f3c8002db52137c51"},
        "include/linux/soc/qcom/geni-se.h": {"bytes": 15789,
            "sha256": "950a3f400e72ba257575c4ad168fec09c33be9f6c14664dc5ca713b2b5f14cb1"}}},
    "source_bytes_read_by_this_reader": False,
}
UART_REFUSAL_GIC2_MAX_LINES = 1000000
UART_REFUSAL_GIC2_LINE_LIMIT = 512
UART_REFUSAL_GIC2_SAMPLE_LIMIT = 16
UART_REFUSAL_GIC2_BAD_SAMPLE_LIMIT = 4
UART_REFUSAL_LITERALS = {
    "uart_read_refusal": b"qcom-geni-uart: MMIO read while AHB is gated or reset is asserted\n",
    "uart_write_refusal": b"qcom-geni-uart: MMIO write while AHB is gated or reset is asserted\n",
}
UART_REFUSAL_GIC2_KINDS = (
    "uart_read_refusal", "uart_write_refusal", "iar1_value2",
    "eoir0_value2", "eoir1_value2", "dir_value2",
)
UART_REFUSAL_SOURCE_REFERENCES = {
    "hw/char/qcom-geni-uart.c": {"bytes": 50414,
        "sha256": "c1fe1af46ec3383f9a080d1ba10f60073dfd59696fccfa363a9567551ebb3e10"},
    "include/hw/char/qcom-geni-uart.h": {"bytes": 2135,
        "sha256": "f2efb7233b29ae2ece90de924b7d64e1f33a9f1fd04ed3da37298e0f6efd83bf"},
}
UART_REFUSAL_CONTEXT_RADIUS = 4
UART_REFUSAL_CONTEXT_REPORT_LIMIT = 8 * 1024
DIAGNOSTIC_MARKER = b"TB371FC_L3_ICC_DIAGNOSTIC_V1 "
DIAGNOSTIC_RECORD_LIMIT = 257
DIAGNOSTIC_CALL_LIMIT = 128
DIAGNOSTIC_LINE_LIMIT = 1024
DIAGNOSTIC_BAD_SAMPLE_LIMIT = 8
TRACE_FORMAT_SOURCES = {
    "system/memory.c": {"bytes": 118660,
        "sha256": "09a3c9c186629f082f63b50b3ee7c54366c37a62584f6d9f897980cd276aca13"},
    "system/trace-events": {"bytes": 4503,
        "sha256": "76981e7ec02d80502473d44aaac37be7501d9b25064ea57f09197fb0b50d852c"},
    "scripts/tracetool/backend/log.py": {"bytes": 1691,
        "sha256": "9fe110b96a385766a34deb584239ff4a4e603de97f9d5dc14fe3a54667746965"},
    "hw/intc/trace-events": {"bytes": 33058,
        "sha256": "cb256390d48293793eeccaf5c1287734b7a647a4f0f0f20df0e15515e4b15d21"},
    "hw/intc/arm_gicv3_cpuif.c": {"bytes": 102390,
        "sha256": "f03eb9faa69e40be3a2aaa080f15104b265f75206c2c85aa4e9ad35a48bec6f1"},
    "hw/intc/gicv3_internal.h": {"bytes": 29144,
        "sha256": "bcfcfe95e8d58defeccb359b7cc3a434dc6c31bfbb6606356fef637c05d11f58"},
}
DIAGNOSTIC_PATCH_SOURCE = {
    "repository": LINUX_REPOSITORY, "commit": "69fa0bae3fe1440a32c9e9bf9f7811e836de5517",
    "path": "mainline-port/backports/linux-6.12/icc-bundle/0007-interconnect-observe-l3-init-floor.patch",
    "bytes": 2992, "sha256": "82cf7d35fb4b10159b2a9f08a1555d00c0ebeb663fe168fd5bd4dcfe9b3b125c",
    "source_bytes_read_by_this_reader": False,
}
MMIO_LINE = re.compile(
    rb"memory_region_ops_(read|write) cpu (-?[0-9]{1,10}) mr 0x[0-9a-f]{1,16} "
    rb"addr 0x([0-9a-f]{1,16}) value 0x([0-9a-f]{1,16}) size ([0-9]{1,10}) "
    rb"name '([^'\x00-\x20\x7f-\xff]{1,160})'")
# Exact fixed 4409 formats selected by the consumer's ADC5_GIC_TRACE.
# The cpu argument is gicv3_redist_affid(cs), not the generic MMIO vCPU index.
GIC_TRACE_LINES = (
    ("gicv3_icc_ctlr_write", "write", re.compile(
        rb"gicv3_icc_ctlr_write GICv3 ICC_CTLR write cpu 0x(?P<affinity>[0-9a-f]{1,8}) "
        rb"value 0x(?P<value>[0-9a-f]{1,16})")),
    ("gicv3_icc_iar1_read", "read", re.compile(
        rb"gicv3_icc_iar1_read GICv3 ICC_IAR1 read cpu 0x(?P<affinity>[0-9a-f]{1,8}) "
        rb"value 0x(?P<value>[0-9a-f]{1,16})")),
    ("gicv3_icc_eoir_write", "write", re.compile(
        rb"gicv3_icc_eoir_write GICv3 ICC_EOIR(?P<eoir>[01]) write "
        rb"cpu 0x(?P<affinity>[0-9a-f]{1,8}) value 0x(?P<value>[0-9a-f]{1,16})")),
    ("gicv3_icc_dir_write", "write", re.compile(
        rb"gicv3_icc_dir_write GICv3 ICC_DIR write cpu 0x(?P<affinity>[0-9a-f]{1,8}) "
        rb"value 0x(?P<value>[0-9a-f]{1,16})")),
)
PRINTK_PREFIX = rb"(?:<[0-7]>)?(?:\[[ ]{0,12}[0-9]{1,10}\.[0-9]{1,9}\] )?"
BEFORE_LINE = re.compile(
    rb"phase=before units=kBps call=([0-9]{1,10}) src=(-?[0-9]{1,10}) dst=(-?[0-9]{1,10}) "
    rb"request_dev=([-A-Za-z0-9_.:]{1,24}) request_tag=([0-9]{1,10}) "
    rb"request_enabled=([01]) request_peak=([0-9]{1,10}) raw_peak=([0-9]{1,10}) "
    rb"maximum_dev=([-A-Za-z0-9_.:]{1,24}) maximum_tag=([0-9]{1,10}) "
    rb"scanned=([0-9]{1,10}) enabled=([0-9]{1,10}) scan_complete=([01]) "
    rb"init_peak=([0-9]{1,10}) synced=([01]) aggregate_peak=([0-9]{1,10})")
AFTER_LINE = re.compile(
    rb"phase=after call=([0-9]{1,10}) src=(-?[0-9]{1,10}) dst=(-?[0-9]{1,10}) "
    rb"set_rc=(-?[0-9]{1,10}) aggregate_peak=([0-9]{1,10})")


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
                for name in MEMBER_CAPS), "selected-members-missing")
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

def error_detail(error):
    """Keep a fixed label, never an arbitrary path, message or response body."""
    result = {"type": type(error).__name__}
    if type(error) is ValueError and re.fullmatch(r"[a-z0-9-]{1,96}", str(error)):
        result["label"] = str(error)
    return result


def load_serial_library(parser_raw, consumer_raw, parser_path):
    # Both source identities are checked before any imported byte is compiled.
    require(identity(parser_raw) == PARSER_PIN, "serial-library-source-identity")
    require(identity(consumer_raw) == CONSUMER_PIN, "consumer-text-source-identity")
    module = ModuleType("tb371fc_fixed_timeout_serial_library")
    module.__file__ = str(parser_path)
    exec(compile(parser_raw, str(parser_path), "exec"), module.__dict__)
    require(module.TRACE_LIMIT == TRACE_LIMIT and module.REPORT_LIMIT == REPORT_LIMIT
            and module.TERMINAL_TAIL_LINES == 128 and module.TERMINAL_LINE_BYTES == 512
            and module.EXCEPTION_DETAIL_LIMIT == 64 and module.EXCEPTION_FRAME_LIMIT == 32
            and module.EXCEPTION_GROUP_LIMIT == 2, "serial-library-budgets")
    binding = module.consumer_source_binding(consumer_raw, parser_raw)
    require(len(module.expected_steps()) == 184, "legacy184-source-count")
    return module, {
        "serial_library": {"repository": REPOSITORY, "commit": PARSER_COMMIT,
                           "tree": PARSER_TREE, "path": PARSER_PATH, **PARSER_PIN,
                           "imported_from_authenticated_source": True},
        "consumer_text": binding,
        "calls": ["consumer_source_binding", "analyze_serial",
                  "terminal_serial_tail", "exception_serial_tail"],
        "old_review_members_or_original_l3_rejection_called": False,
        "old_run_artifact_or_member_pins_used": False,
    }


def observation_identity(raw):
    return {**identity(raw),
            "line_count": raw.count(b"\n") + int(bool(raw) and not raw.endswith(b"\n")),
            "ends_with_newline": raw.endswith(b"\n"), "max_bytes": TRACE_LIMIT}


def timeout_observations(run, serial, trace):
    require(type(run.get("observation_snapshot_identities")) is dict
            and run["observation_snapshot_identities"] == {}, "timeout-snapshots-must-be-empty")
    failures = run.get("failure_observation_artifacts")
    require(type(failures) is dict and set(failures) == {"serial", "trace"},
            "timeout-failure-observation-roles")
    result = {}
    for name, alias, raw in (("serial", "serial", serial), ("trace", "pdc_trace_artifact", trace)):
        require(type(raw) is bytes and len(raw) <= TRACE_LIMIT, "observation-byte-budget")
        observed = observation_identity(raw)
        expected = {**observed, "qualified": False}
        require(same_json(failures[name], expected)
                and same_json(run.get(alias), expected), "timeout-observation-alias-conflict")
        result[name] = {
            "identity": observed, "member_read": True,
            "identity_preknown_from_main_log": False,
            "identity_authenticated_by_whole_zip": True,
            "failure_observation_matches_actual_bytes": True, "run_alias_matches": True,
            "original_qualified": False, "at_input_size_cap": len(raw) == TRACE_LIMIT,
        }
    return {"attempted_validator_snapshots": {}, "failure_time_observations": result,
            "snapshot_empty_is_before_finally_read": True,
            "original_validator_progress_proven": False,
            "same_run_serial_trace_transaction_order_proven": False}


def original_timeout_argv(launch, run):
    """Check the seven declared fds and the source's six exact argv substitutions."""
    binding = original_fd_binding(launch, run)
    roles = launch["launch_fds"]
    fds = [launch["qemu_fd"], *roles.values(), launch["ufs_fixture_fd"],
           launch["usb_model_input_fd"]]
    require(all(type(fd) is int and 3 <= fd < 2**31 for fd in fds),
            "original-owned-descriptor-range")
    for field in ("argv", "guard_validated_argv"):
        value = launch.get(field)
        require(type(value) is list and 0 < len(value) <= 512
                and all(type(word) is str and 0 < len(word) <= 16384
                        and all(32 <= ord(char) < 127 for char in word) for word in value)
                and sum(len(word) for word in value) <= 128 * 1024
                and same_json(run.get(field), value), "launch-run-argv-association")
    guarded = launch["guard_validated_argv"]
    expected = list(guarded)

    def unique_value(argv, flag):
        require(argv.count(flag) == 1, "original-argv-unique-option")
        at = argv.index(flag) + 1
        require(at < len(argv), "original-argv-option-value")
        return at

    require(guarded[0].startswith("/") and not guarded[0].startswith("/proc/self/fd/"),
            "original-guarded-executable-path")
    expected[0] = "/proc/self/fd/" + str(launch["qemu_fd"])
    for flag, name in (("-kernel", "Image"), ("-dtb", "consumer.dtb"),
                       ("-initrd", "initramfs.cpio.gz")):
        at = unique_value(guarded, flag)
        require(guarded[at].startswith("/") and guarded[at].endswith("/" + name)
                and not guarded[at].startswith("/proc/self/fd/"),
                "original-guarded-payload-path")
        expected[at] = "/proc/self/fd/" + str(roles[name])
    file_nodes = []
    handoff = []
    for at, flag in enumerate(guarded):
        if flag in ("-blockdev", "-global"):
            require(at + 1 < len(guarded), "original-argv-trailing-option")
        if flag == "-blockdev" and guarded[at + 1].startswith("{"):
            node = object_json(guarded[at + 1].encode("ascii"))
            if node.get("node-name") == "ufs-reference-file":
                require(set(node) == {"driver", "node-name", "filename"}
                        and node["driver"] == "file" and type(node["filename"]) is str
                        and node["filename"].startswith("/")
                        and not node["filename"].startswith("/proc/self/fd/"),
                        "original-ufs-file-node")
                file_nodes.append(at + 1)
                node["filename"] = "/proc/self/fd/" + str(launch["ufs_fixture_fd"])
                expected[at + 1] = json.dumps(node)
        if flag == "-global" and guarded[at + 1].startswith("ps5169-reference.handoff-file="):
            path = guarded[at + 1].split("=", 1)[1]
            require(path.startswith("/") and not path.startswith("/proc/self/fd/"),
                    "original-usb-input-path")
            handoff.append(at + 1)
            expected[at + 1] = "ps5169-reference.handoff-file=/proc/self/fd/" + str(
                launch["usb_model_input_fd"])
    require(len(file_nodes) == len(handoff) == 1, "original-file-backend-count")
    require(expected == run["argv"], "original-complete-bound-argv")
    require(sum(a != b for a, b in zip(guarded, expected)) == 6,
            "original-six-argv-substitutions")
    require(sum(word == "/proc/self/fd/" + str(roles["round17-baseline.dtb"])
                for word in expected) == 0, "baseline-descriptor-not-argv-payload")
    machine = guarded[unique_value(guarded, "-machine")].split(",")
    require(machine[0] == "tb371fc" and len(machine) == len({item.split("=", 1)[0] for item in machine})
            and all(machine.count(value) == 1 for value in (
                "qce-native-hash-reference=on", "bwmon-control-plane=on",
                "qfprom-gpu-enabled=on", "qfprom-gpu-speed-bin-word=0x40000000")),
            "original-native-machine-selection")
    require(guarded[unique_value(guarded, "-accel")] == "tcg,thread=single"
            and guarded[unique_value(guarded, "-monitor")] == "none"
            and guarded[unique_value(guarded, "-serial")] == "stdio"
            and "-qmp" not in guarded and "-qmp-pretty" not in guarded,
            "original-native-launch-channel")
    logging = guarded[unique_value(guarded, "-d")].split(",")
    require(all(logging.count(flag) == 1 for flag in (
                "unimp", "guest_errors", "trace:memory_region_ops_read",
                "trace:memory_region_ops_write", "trace:qemu_system_shutdown_request")),
            "original-retained-trace-events")
    require(guarded[unique_value(guarded, "-D")].endswith("/pdc-mmio.log"),
            "original-trace-output-leaf")
    return {**binding, "owned_fd_minimum": 3, "argv_path_substitutions": 6,
            "baseline_fd_declared_but_not_an_argv_payload": True,
            "complete_argv_reconstructed_from_guarded_declaration": True,
            "argv_identity": identity(json.dumps(run["argv"], separators=(",", ":")).encode("ascii")),
            "guarded_argv_identity": identity(json.dumps(guarded, separators=(",", ":")).encode("ascii")),
            "guard_reexecuted": False, "original_argv_or_private_paths_emitted": False}


def diagnostic_manifest(prepare, launch, run, manifest, raw):
    require(identity(raw) == MANIFEST_PIN, "diagnostic-manifest-external-identity")
    require(manifest.get("schema") == "tb371fc-icc-kernel-bundle-v1"
            and manifest.get("module_profile") == MODULE_PROFILE
            and manifest.get("diagnostic_profile") == DIAGNOSTIC_PROFILE
            and manifest.get("qualified_bundle") is True
            and manifest.get("physical_or_guest_qualification") is False
            and manifest.get("source_commit") == SOURCE_PINS["bundle_kernel_source_commit"]
            and manifest.get("kernel_release") == "6.12.114-tb371fc-icc1",
            "diagnostic-manifest-declaration")
    producer = manifest.get("producer")
    require(type(producer) is dict
            and producer.get("commit") == SOURCE_PINS["bundle_actual_producer_commit"]
            and producer.get("tree") == SOURCE_PINS["bundle_actual_producer_tree"],
            "diagnostic-manifest-producer")
    leaves = prepare.get("bundle_leaves")
    require(type(leaves) is dict and same_json(leaves.get("bundle.json"), MANIFEST_PIN),
            "prepare-manifest-retention")
    declarations = []
    for record in (prepare, launch, run):
        bundle = record.get("icc_kernel_bundle")
        require(type(bundle) is dict and same_json(bundle.get("manifest"), MANIFEST_PIN)
                and bundle.get("module_profile") == MODULE_PROFILE
                and type(bundle.get("new_signed_module_count")) is int
                and bundle["new_signed_module_count"] == 28
                and bundle.get("producer_commit") == SOURCE_PINS["bundle_actual_producer_commit"]
                and bundle.get("producer_tree") == SOURCE_PINS["bundle_actual_producer_tree"],
                "record-manifest-association")
        declaration = bundle.get("l3_icc_diagnostic_inputs")
        require(type(declaration) is dict
                and declaration.get("schema") == "tb371fc-l3-icc-diagnostic-inputs-v1"
                and declaration.get("diagnostic_profile") == DIAGNOSTIC_PROFILE
                and declaration.get("module_profile") == MODULE_PROFILE,
                "diagnostic-input-marker")
        for key, expected in (("producer_contract_base_operations", 43),
                              ("producer_contract_total_operations", 44),
                              ("producer_contract_appended_sequence", 44)):
            require(type(declaration.get(key)) is int and declaration[key] == expected,
                    "diagnostic-operation-declaration")
        for key in ("consumer_producer_source_bytes_read", "consumer_preflight_receipt_read",
                    "consumer_operation_receipts_reverified", "consumer_kernel_source_reverified",
                    "native_l3_diagnostic_observed", "physical_or_guest_qualification"):
            require(declaration.get(key) is False, "diagnostic-declaration-scope")
        declarations.append(declaration)
    require(all(same_json(value, declarations[0]) for value in declarations[1:]),
            "diagnostic-declaration-association")
    return {"identity": MANIFEST_PIN, "module_profile": MODULE_PROFILE,
            "diagnostic_profile": DIAGNOSTIC_PROFILE,
            "declared_signed_module_count": 28, "declaration_identity": identity(
                json.dumps(declarations[0], sort_keys=True, separators=(",", ":")).encode("ascii")),
            "same_declared_manifest_and_diagnostic_input": True,
            "public_module_bytes_read": False, "cms_or_depmod_reverified": False,
            "producer_source_preflight_or_operations_reread": False}


def artifact_contract_binding(prepare, launch, run):
    """Bind only retained declarations; no seventh member or guard execution."""
    require(same_json(prepare.get("contract"), CONTRACT_PIN), "prepare-contract-identity")
    expected = {
        "schema": "tb371fc-qemu-artifact-contract-v1", "repository": REPOSITORY,
        "source_commit": SOURCE_PINS["qemu_source_commit"],
        "source_tree": SOURCE_PINS["qemu_source_tree"],
        "qemu_bytes": QEMU_PIN["bytes"], "qemu_sha256": QEMU_PIN["sha256"],
        "board_sha256": CONTRACT_SOURCE_PINS["qemu_board_source"][1]["sha256"],
        "model_only_sha256": CONTRACT_SOURCE_PINS["model_only_guard"][1]["sha256"],
    }
    declared = {**CONTRACT_PIN, "contract": expected}
    for record in (launch, run):
        require(same_json(record.get("qemu_artifact_contract"), declared),
                "launch-run-artifact-contract")
        for field, (path, pin) in CONTRACT_SOURCE_PINS.items():
            require(pair(record.get(field)) == pin
                    and pair(prepare["sources"]["qemu"]["files"].get(path)) == pin,
                    "contract-source-declaration")
    # Match c089 write_json's exact ASCII serialization as well as its retained
    # identity declaration. This does not read the original contract file.
    canonical = (json.dumps(expected, indent=2, sort_keys=True) + "\n").encode("ascii")
    require(identity(canonical) == CONTRACT_PIN, "contract-fixed-canonical-identity")
    return {"identity": CONTRACT_PIN, "selected_contract": expected,
            "prepare_launch_run_declarations_agree": True,
            "board_and_guard_declarations_agree": True,
            "fixed_writer_serialization_matches": True,
            "contract_file_or_qemu_elf_read": False, "guard_reexecuted": False,
            "original_post_run_binary_retention_inferred": False}


def original_records(prepare, launch, run, manifest, manifest_raw):
    require(prepare.get("schema") == "tb371fc-cpufreq-artifact-runtime-ci-v1"
            and prepare.get("workflow_commit") == SOURCE_HEAD
            and prepare.get("workflow_run_id") == str(SOURCE_RUN)
            and prepare.get("workflow_run_attempt") == "1"
            and prepare.get("workflow_event") == "push"
            and prepare.get("workflow_ref") == "refs/heads/" + SOURCE_BRANCH
            and prepare.get("workflow_repository") == REPOSITORY
            and prepare.get("phase") == "prepare" and prepare.get("passed") is True,
            "retained-prepare-run-association")
    require(pair(prepare.get("orchestrator")) == ORCHESTRATOR_PIN,
            "original-orchestrator-declaration")
    for name, expected in SOURCE_PINS.items():
        require(same_json(prepare.get(name), expected), "prepare-source-cohort")
    sources = prepare.get("sources")
    require(type(sources) is dict, "prepare-sources-object")
    for side in ("linux", "qemu"):
        source = sources.get(side)
        require(type(source) is dict and type(source.get("files")) is dict
                and source.get("commit") == SOURCE_PINS[side + "_source_commit"]
                and source.get("tree") == SOURCE_PINS[side + "_source_tree"],
                "prepare-source-snapshot")
    require(pair(sources["linux"]["files"].get(CONSUMER_PATH)) == CONSUMER_PIN,
            "original-consumer-source-declaration")
    require(run.get("error") == TIMEOUT_ERROR and run.get("qemu_launch_attempted") is True,
            "original-actual-qemu-timeout")
    require("qemu_launch_attempted" not in launch and "qemu_exit_code" not in run
            and "qemu_binary_unchanged" not in run, "timeout-return-fields-must-remain-missing")
    for record in (launch, run):
        require(record.get("profile") == PROFILE and record.get("guest_checks_completed") is False
                and record.get("host_hardware_forwarding") is False
                and record.get("qemu_source_commit") == SOURCE_PINS["qemu_source_commit"]
                and record.get("qemu_source_tree") == SOURCE_PINS["qemu_source_tree"]
                and pair(record.get("qemu")) == QEMU_PIN
                and type(record.get("pdc_trace_file_limit_bytes")) is int
                and record["pdc_trace_file_limit_bytes"] == TRACE_LIMIT,
                "original-runtime-profile-or-source")
    require(launch.get("guest_kernel_boot_observed") is False
            and launch.get("guest_pid1_observed") is False, "prelaunch-observation-flags")
    for field, schema in (("native_qce_bwmon_configuration", "tb371fc-native-qce-bwmon-v1"),
                          ("native_mdss_configuration", "tb371fc-native-mdss-v1")):
        config = run.get(field)
        require(type(config) is dict and config.get("schema") == schema
                and config.get("module_profile") == MODULE_PROFILE
                and type(config.get("module_count")) is int and config["module_count"] == 28
                and type(config.get("outer_qemu_timeout_seconds")) is int
                and config["outer_qemu_timeout_seconds"] == 600
                and all(same_json(value.get(field), config) for value in (prepare, launch)),
                "original-native-configuration")
    children = {}
    for name in ("ufs_reference", "usb_reference", "qce_native_hash", "bwmon_native", "mdss_native"):
        if name not in run:
            children[name] = {"present": False}
            continue
        child = run[name]
        require(type(child) is dict, "original-child-type")
        children[name] = {"present": True, "flags": finite_flags(child)}
        if "error" in child:
            require(type(child["error"]) is str and len(child["error"].encode("utf-8")) <= 65536,
                    "original-child-error-budget")
            children[name]["error_identity"] = identity(child["error"].encode("utf-8"))
    return {
        "original_error": {"message": TIMEOUT_ERROR, **identity(TIMEOUT_ERROR.encode("ascii")),
                           "actual_launch_attempted": True,
                           "original_validator_execution_claimed": False},
        "source_cohort_from_prepare": {name: prepare[name] for name in SOURCE_PINS},
        "original_orchestrator_declared_identity": ORCHESTRATOR_PIN,
        "artifact_contract_binding": artifact_contract_binding(prepare, launch, run),
        "original_flags": {name: finite_flags(value) for name, value in
                           (("prepare", prepare), ("launch", launch), ("run", run))},
        "original_independent_child_flags": children,
        "original_limits": {"outer_qemu_timeout_seconds": 600,
                            "trace_file_limit_bytes": TRACE_LIMIT,
                            "descriptors": original_timeout_argv(launch, run)},
        "manifest_binding": diagnostic_manifest(prepare, launch, run, manifest, manifest_raw),
        "missing_exit_or_binary_flag_implies_mutation": False,
        "source_original_error_replaced": False,
    }


def edge_samples(rows, edge=8):
    if len(rows) <= 2 * edge:
        return list(rows)
    return list(rows[:edge]) + list(rows[-edge:])


def legacy_projection(legacy):
    """Project only after all three original library functions used full data."""
    rows = legacy["observed"]
    samples = edge_samples(rows, LEGACY_SAMPLE_EDGE)
    expected_raw = json.dumps(legacy["expected"], separators=(",", ":")).encode("ascii")
    return {
        "schema": "tb371fc-timeout-independent-legacy184-v1",
        "expected_count": legacy["expected_count"], "expected_list_identity": identity(expected_raw),
        "expected_list_encoding": "ASCII JSON compact array in original source order",
        "counts": legacy["counts"], "prefix_counts": legacy["prefix_counts"],
        "comparison_by_record_index": legacy["comparison_by_record_index"],
        "comparison_complete": True,
        "comparison_policy": legacy["comparison_policy"],
        "first_positional_difference": legacy["first_positional_difference"],
        "first_difference_lf_context": legacy["first_difference_lf_context"],
        "offline_source_first_rejection": legacy["source_first_rejection"],
        "offline_source_path": {key: legacy[key] for key in (
            "parsed_equal_prefix_before_immediate_rejection", "source_parse_loop_reached",
            "sequence_check_reached", "kernel_fault_check_reached", "sequence_equal")},
        "path_scope": "this offline source-equivalent data comparison, not original validator progress",
        "other_marker_spans": legacy["other_marker_spans"],
        "other_marker_span_unit": legacy["other_marker_span_unit"],
        "observed_samples": samples, "sample_policy": "first eight and last eight, overlap once",
        "observed_sample_count": len(samples), "omitted_observed_records": len(rows) - len(samples),
        "all_selected_records_reported": len(samples) == len(rows),
        "last_observed_record": rows[-1] if rows else None,
        "original_serial_identity": legacy["original_serial_identity"],
        "physical_lines_include_terminators": True,
        "parser_segments_exclude_terminators_and_use_utf8_strict": True,
        "valid_utf8": legacy["valid_utf8"], "original_validator_progress_proven": False,
        "guest_or_runtime_requalified": False, "loss_or_hardware_cause_proven": False,
    }


def physical_lines(raw):
    start, number = 0, 0
    while start < len(raw):
        end = raw.find(b"\n", start)
        end = len(raw) if end < 0 else end + 1
        number += 1
        yield number, raw[start:end]
        start = end


def last_physical_lines(raw, limit):
    """Reverse-select LF-delimited lines without splitting the whole trace."""
    end, lines = len(raw), []
    while end and len(lines) < limit:
        before_terminator = end - 1 if raw[end - 1:end] == b"\n" else end
        start = raw.rfind(b"\n", 0, before_terminator) + 1
        lines.append(raw[start:end])
        end = start
    lines.reverse()
    total = raw.count(b"\n") + int(bool(raw) and not raw.endswith(b"\n"))
    return total, list(enumerate(lines, total - len(lines) + 1))


def trace_tail(raw):
    require(type(raw) is bytes and len(raw) <= TRACE_LIMIT, "trace-observation-budget")
    total, selected = last_physical_lines(raw, TRACE_TAIL_LINES)
    gic_names = tuple(name for name, _operation, _pattern in GIC_TRACE_LINES)
    counts = dict.fromkeys(("mmio_read", "mmio_write", "unknown", "oversized",
                           "unterminated_fragment", "non_ascii_or_control",
                           "malformed_mmio", "tail_cr", "malformed_gic", *gic_names), 0)
    samples, unknown = [], []
    for number, wire in selected:
        row = {"lf_line": number, **identity(wire)}
        kind = None
        if len(wire) > TRACE_LINE_LIMIT:
            kind = "oversized"
        elif not wire.endswith(b"\n"):
            kind = "unterminated_fragment"
        else:
            body = wire[:-1]
            if body.endswith(b"\r"):
                body = body[:-1]
                counts["tail_cr"] += 1
            if any(byte < 32 or byte >= 127 for byte in body):
                kind = "non_ascii_or_control"
            else:
                match = MMIO_LINE.fullmatch(body)
                if match is not None:
                    cpu, size = int(match[2]), int(match[5])
                    if -(2**31) <= cpu < 2**31 and 0 <= size < 2**32:
                        operation = match[1].decode("ascii")
                        counts["mmio_" + operation] += 1
                        samples.append(("mmio", {
                            **row, "operation": operation, "cpu": cpu,
                            "address_hex": hex(int(match[3], 16)),
                            "value_hex": hex(int(match[4], 16)), "size": size,
                            "region": match[6].decode("ascii")}))
                        continue
                for event, operation, pattern in GIC_TRACE_LINES:
                    match = pattern.fullmatch(body)
                    if match is not None:
                        sample = {
                            **row, "event": event, "operation": operation,
                            "redist_affinity_hex": hex(int(match["affinity"], 16)),
                            "value_hex": hex(int(match["value"], 16)),
                        }
                        if event == "gicv3_icc_eoir_write":
                            sample["eoir_register"] = int(match["eoir"])
                        counts[event] += 1
                        samples.append(("gic", sample))
                        break
                else:
                    kind = ("malformed_mmio" if b"memory_region_ops_" in body else
                            "malformed_gic" if any(name.encode("ascii") in body for name in gic_names)
                            else "unknown")
                if kind is None:
                    continue
        counts[kind] += 1
        unknown.append({**row, "status": kind})
    # One shared budget, selected before separating the two output families.
    emitted = edge_samples(samples, TRACE_SAMPLE_LIMIT // 2)
    mmio_emitted = [row for family, row in emitted if family == "mmio"]
    gic_emitted = [row for family, row in emitted if family == "gic"]
    mmio_count = counts["mmio_read"] + counts["mmio_write"]
    gic_count = sum(counts[name] for name in gic_names)
    return {
        "schema": "tb371fc-timeout-mmio-tail-v1", "trace_identity": observation_identity(raw),
        "line_numbering": "physical LF; original line hashes include terminators",
        "retained_physical_line_count": total, "tail_line_limit": TRACE_TAIL_LINES,
        "tail_first_lf_line": selected[0][0] if selected else None,
        "tail_last_lf_line": selected[-1][0] if selected else None,
        "selected_line_count": len(selected), "omitted_earlier_physical_lines": total - len(selected),
        "line_bytes_limit": TRACE_LINE_LIMIT, "counts": counts,
        "mmio_sample_limit": TRACE_SAMPLE_LIMIT,
        "sample_limit_shared_by_mmio_and_gic": True,
        "sample_policy": "first eight and last eight classified tail events, overlap once",
        "classified_event_samples_emitted": len(emitted),
        "classified_event_samples_omitted": len(samples) - len(emitted),
        "mmio_samples": mmio_emitted, "mmio_samples_omitted": mmio_count - len(mmio_emitted),
        "all_matched_tail_mmio_emitted": mmio_count == len(mmio_emitted),
        "gic_samples": gic_emitted, "gic_samples_omitted": gic_count - len(gic_emitted),
        "all_matched_tail_gic_emitted": gic_count == len(gic_emitted),
        "non_mmio_samples": edge_samples(unknown, 4),
        "non_mmio_samples_omitted": len(unknown) - min(len(unknown), 8),
        "non_mmio_samples_scope": "unclassified or malformed lines; classified GIC events excluded",
        "gic_cpu_field_meaning": "32-bit redistributor affinity: GICR_TYPER high word",
        "gic_affinity_is_generic_mmio_vcpu_index": False,
        "gic_eoir_register_meaning": "EOIR0 or EOIR1 register selector, not security group",
        "gic_write_trace_precedes_acceptance_or_commit": True,
        "gic_write_acceptance_or_completion_proven": False,
        "gic_iar1_special_or_spurious_value_possible": True,
        "gic_virtualized_accesses_fully_observed": False,
        "interrupt_transaction_completion_proven": False,
        "tail_cr_removed_only_for_format_matching": True,
        "trace_at_original_size_cap": len(raw) == TRACE_LIMIT,
        "trace_has_final_lf": raw.endswith(b"\n"),
        "full_trace_semantically_scanned": False, "transaction_completeness_proven": False,
        "read_event_after_callback": True, "write_event_before_callback": True,
        "read_write_callback_order_scope": "generic memory_region_ops_read/write events only",
        "memtx_result_observed": False, "qom_counters_observed": False,
        "mr_pointer_or_raw_line_emitted": False, "absence_excludes_issue": False,
        "hardware_or_hang_cause_proven": False,
    }


def uart_clock_controls(raw):
    """Observe only five GCC addresses; this is separate from the tail window."""
    require(type(raw) is bytes and len(raw) <= TRACE_LIMIT, "uart-control-input-budget")
    total = raw.count(b"\n") + int(bool(raw) and not raw.endswith(b"\n"))
    addresses = {
        address: {"address_hex": hex(address), "name": name,
                  "format_valid_read_count": 0, "format_valid_write_count": 0,
                  "last_format_valid_read": None, "last_format_valid_write": None,
                  "related_rejected_line_count": 0}
        for address, name in UART_CONTROL_ADDRESSES.items()
    }
    counts = dict.fromkeys(("scanned_physical_lines", "format_valid_reads", "format_valid_writes",
                           "related_rejected", "unattributed_format_issues", "oversized",
                           "unterminated_fragment", "non_ascii_or_control", "malformed_mmio",
                           "wrong_region", "wrong_size", "value_out_of_range",
                           "cpu_out_of_range", "tail_cr"), 0)
    issue_first, issue_last = [], []
    ordered_events = []
    for number, wire in physical_lines(raw):
        if number > UART_CONTROL_MAX_LINES:
            break
        counts["scanned_physical_lines"] += 1
        # Hints inspect only the first 512 bytes, including on oversized lines.
        # An unclassified format gap never establishes absence at our addresses.
        prefix = wire[:UART_CONTROL_LINE_LIMIT]
        hint = UART_CONTROL_ADDRESS_HINT.search(prefix)
        address = int(hint[1], 16) if hint and b"memory_region_ops_" in prefix else None
        address = address if address in addresses else None
        reason = None
        if len(wire) > UART_CONTROL_LINE_LIMIT:
            reason = "oversized"
        elif not wire.endswith(b"\n"):
            reason = "unterminated_fragment"
        else:
            body = wire[:-1]
            if body.endswith(b"\r"):
                body = body[:-1]
                counts["tail_cr"] += 1
            if any(byte < 32 or byte >= 127 for byte in body):
                reason = "non_ascii_or_control"
            else:
                match = MMIO_LINE.fullmatch(body)
                if match is None:
                    if b"memory_region_ops_" not in body:
                        continue
                    reason = "malformed_mmio"
                else:
                    address = int(match[3], 16)
                    if address not in addresses:
                        continue
                    operation = match[1].decode("ascii")
                    cpu, size, value = int(match[2]), int(match[5]), int(match[4], 16)
                    region = match[6].decode("ascii")
                    if region != UART_CONTROL_REGION:
                        reason = "wrong_region"
                    elif size != 4:
                        reason = "wrong_size"
                    elif value > 0xffffffff:
                        reason = "value_out_of_range"
                    elif not -(2**31) <= cpu < 2**31:
                        reason = "cpu_out_of_range"
                    else:
                        event = {
                            "lf_line": number, **identity(wire), "operation": operation,
                            "address_hex": hex(address), "cpu": cpu, "value_hex": hex(value),
                            "size": size, "region": region,
                        }
                        record = addresses[address]
                        record["format_valid_" + operation + "_count"] += 1
                        record["last_format_valid_" + operation] = event
                        counts["format_valid_" + operation + "s"] += 1
                        ordered_events.append(event)
                        if len(ordered_events) > UART_CONTROL_ORDERED_LIMIT:
                            ordered_events.pop(0)
                        continue
        counts[reason] += 1
        if address is None:
            counts["unattributed_format_issues"] += 1
            continue
        counts["related_rejected"] += 1
        addresses[address]["related_rejected_line_count"] += 1
        issue = {"lf_line": number, **identity(wire),
                 "address_hint_hex": hex(address), "reason": reason}
        if len(issue_first) < UART_CONTROL_ISSUE_SAMPLE_LIMIT // 2:
            issue_first.append(issue)
        else:
            issue_last.append(issue)
            if len(issue_last) > UART_CONTROL_ISSUE_SAMPLE_LIMIT // 2:
                issue_last.pop(0)
    issues = issue_first + issue_last
    matched_events = counts["format_valid_reads"] + counts["format_valid_writes"]
    events = sum(record["last_format_valid_" + operation] is not None
                 for record in addresses.values() for operation in ("read", "write"))
    scan_completed = counts["scanned_physical_lines"] == total
    format_coverage = not (counts["related_rejected"] or counts["unattributed_format_issues"])
    return {
        "schema": "tb371fc-timeout-uart-clock-controls-v1",
        "trace_identity": observation_identity(raw), "region": UART_CONTROL_REGION,
        "source_references": {"commit": SOURCE_PINS["qemu_source_commit"],
                              "files": UART_CONTROL_SOURCE_REFERENCES,
                              "source_bytes_read_by_this_reader": False},
        "input_limit_bytes": TRACE_LIMIT, "physical_line_scan_limit": UART_CONTROL_MAX_LINES,
        "line_bytes_limit": UART_CONTROL_LINE_LIMIT,
        "line_numbering": "physical LF; line identities include original terminators",
        "retained_physical_line_count": total,
        "scan_completed": scan_completed, "format_coverage_complete": format_coverage,
        "observation_insufficient": not scan_completed or not format_coverage,
        "unscanned_physical_lines": total - counts["scanned_physical_lines"],
        "counts": counts, "addresses": [addresses[address] for address in UART_CONTROL_ADDRESSES],
        "last_event_scope": "last format-valid event within the scanned physical prefix",
        "event_sample_limit": 10, "event_samples_emitted": events,
        "ordered_recent_events": {
            "scope": "format-valid events in the scanned physical prefix",
            "sample_policy": "last 64 in ascending physical LF order; duplicate lines retained",
            "limit": UART_CONTROL_ORDERED_LIMIT, "total": matched_events,
            "emitted": len(ordered_events), "omitted": matched_events - len(ordered_events),
            "first_emitted_lf": ordered_events[0]["lf_line"] if ordered_events else None,
            "last_emitted_lf": ordered_events[-1]["lf_line"] if ordered_events else None,
            "all_scanned_format_valid_events_emitted": len(ordered_events) == matched_events,
            "physical_trace_order_only": True, "cross_vcpu_causal_order_proven": False,
            "complete_capture_proven": False, "events": ordered_events,
        },
        "related_issue_samples": issues, "related_issue_sample_limit": UART_CONTROL_ISSUE_SAMPLE_LIMIT,
        "related_issue_samples_omitted": counts["related_rejected"] - len(issues),
        "issue_sample_policy": "first four and last four related rejected lines, overlap once",
        "separate_from_existing_tail_window": True, "existing_tail_window_expanded": False,
        "raw_value_preserved_without_masking_or_gate_replay": True,
        "tail_cr_removed_only_for_format_matching": True,
        "trace_at_original_size_cap": len(raw) == TRACE_LIMIT,
        "full_trace_semantically_scanned": False, "complete_control_history_proven": False,
        "final_clock_or_reset_state_proven": False, "absence_excludes_issue": False,
        "write_event_precedes_callback": True, "read_event_follows_callback": True,
        "write_acceptance_or_completion_proven": False, "memtx_result_observed": False,
        "qom_counters_observed": False, "uart_refusal_or_timeout_cause_proven": False,
        "raw_lines_or_mr_pointers_emitted": False, "runtime_requalified": False,
    }


def i2c9_probe_activity(raw):
    """Observe four I2C9 addresses without inferring a caller or probe result."""
    require(type(raw) is bytes and len(raw) <= TRACE_LIMIT, "i2c9-probe-input-budget")
    total = raw.count(b"\n") + int(bool(raw) and not raw.endswith(b"\n"))
    addresses = {
        address: {"address_hex": hex(address), "name": name,
                  "format_valid_read_count": 0, "format_valid_write_count": 0,
                  "related_rejected_line_count": 0}
        for address, name in I2C9_PROBE_ADDRESSES.items()
    }
    counts = dict.fromkeys(("scanned_physical_lines", "format_valid_reads", "format_valid_writes",
                           "related_rejected", "unattributed_format_issues", "oversized",
                           "unterminated_fragment", "non_ascii_or_control", "malformed_mmio",
                           "wrong_region", "wrong_size", "value_out_of_range",
                           "cpu_out_of_range", "tail_cr"), 0)
    issue_first, issue_last, recent_events = [], [], []
    for number, wire in physical_lines(raw):
        if number > I2C9_PROBE_MAX_LINES:
            break
        counts["scanned_physical_lines"] += 1
        prefix = wire[:I2C9_PROBE_LINE_LIMIT]
        hint = I2C9_PROBE_ADDRESS_HINT.search(prefix)
        address = int(hint[1], 16) if hint and b"memory_region_ops_" in prefix else None
        address = address if address in addresses else None
        reason = None
        if len(wire) > I2C9_PROBE_LINE_LIMIT:
            reason = "oversized"
        elif not wire.endswith(b"\n"):
            reason = "unterminated_fragment"
        else:
            body = wire[:-1]
            if body.endswith(b"\r"):
                body = body[:-1]
                counts["tail_cr"] += 1
            if any(byte < 32 or byte >= 127 for byte in body):
                reason = "non_ascii_or_control"
            else:
                match = MMIO_LINE.fullmatch(body)
                if match is None:
                    if b"memory_region_ops_" not in body:
                        continue
                    reason = "malformed_mmio"
                else:
                    address = int(match[3], 16)
                    if address not in addresses:
                        continue
                    operation = match[1].decode("ascii")
                    cpu, size, value = int(match[2]), int(match[5]), int(match[4], 16)
                    region = match[6].decode("ascii")
                    if region != I2C9_PROBE_REGION:
                        reason = "wrong_region"
                    elif size != 4:
                        reason = "wrong_size"
                    elif value > 0xffffffff:
                        reason = "value_out_of_range"
                    elif not -(2**31) <= cpu < 2**31:
                        reason = "cpu_out_of_range"
                    else:
                        event = {
                            "lf_line": number, **identity(wire), "operation": operation,
                            "address_hex": hex(address), "cpu": cpu, "value_hex": hex(value),
                            "size": size, "region": region,
                        }
                        addresses[address]["format_valid_" + operation + "_count"] += 1
                        counts["format_valid_" + operation + "s"] += 1
                        recent_events.append(event)
                        if len(recent_events) > I2C9_PROBE_EVENT_LIMIT:
                            recent_events.pop(0)
                        continue
        counts[reason] += 1
        if address is None:
            counts["unattributed_format_issues"] += 1
            continue
        counts["related_rejected"] += 1
        addresses[address]["related_rejected_line_count"] += 1
        issue = {"lf_line": number, **identity(wire),
                 "address_hint_hex": hex(address), "reason": reason}
        if len(issue_first) < I2C9_PROBE_ISSUE_SAMPLE_LIMIT // 2:
            issue_first.append(issue)
        else:
            issue_last.append(issue)
            if len(issue_last) > I2C9_PROBE_ISSUE_SAMPLE_LIMIT // 2:
                issue_last.pop(0)
    issues = issue_first + issue_last
    matched_events = counts["format_valid_reads"] + counts["format_valid_writes"]
    scan_completed = counts["scanned_physical_lines"] == total
    format_coverage = not (counts["related_rejected"] or counts["unattributed_format_issues"])
    return {
        "schema": "tb371fc-timeout-i2c9-probe-activity-v1",
        "trace_identity": observation_identity(raw), "region": I2C9_PROBE_REGION,
        "source_references": I2C9_PROBE_SOURCE_REFERENCES,
        "input_limit_bytes": TRACE_LIMIT, "physical_line_scan_limit": I2C9_PROBE_MAX_LINES,
        "line_bytes_limit": I2C9_PROBE_LINE_LIMIT,
        "line_numbering": "physical LF; line identities include original terminators",
        "retained_physical_line_count": total, "scan_completed": scan_completed,
        "format_coverage_complete": format_coverage,
        "observation_insufficient": not scan_completed or not format_coverage,
        "unscanned_physical_lines": total - counts["scanned_physical_lines"],
        "counts": counts, "addresses": [addresses[address] for address in I2C9_PROBE_ADDRESSES],
        "recent_events": {
            "scope": "format-valid events in the scanned physical prefix",
            "sample_policy": "last 16 in ascending physical LF order; duplicate lines retained",
            "limit": I2C9_PROBE_EVENT_LIMIT, "total": matched_events,
            "emitted": len(recent_events), "omitted": matched_events - len(recent_events),
            "first_emitted_lf": recent_events[0]["lf_line"] if recent_events else None,
            "last_emitted_lf": recent_events[-1]["lf_line"] if recent_events else None,
            "all_scanned_format_valid_events_emitted": len(recent_events) == matched_events,
            "physical_trace_order_only": True, "cross_vcpu_causal_order_proven": False,
            "complete_capture_proven": False, "events": recent_events,
        },
        "related_issue_samples": issues, "related_issue_sample_limit": I2C9_PROBE_ISSUE_SAMPLE_LIMIT,
        "related_issue_samples_omitted": counts["related_rejected"] - len(issues),
        "issue_sample_policy": "first four and last four related rejected lines, overlap once",
        "separate_from_existing_tail_and_uart_controls": True,
        "existing_tail_or_uart_control_window_expanded": False,
        "raw_value_preserved_without_masking_or_gate_replay": True,
        "tail_cr_removed_only_for_format_matching": True,
        "trace_at_original_size_cap": len(raw) == TRACE_LIMIT,
        "full_trace_semantically_scanned": False, "complete_control_history_proven": False,
        "absence_excludes_issue": False, "write_event_precedes_callback": True,
        "read_event_follows_callback": True, "write_acceptance_or_completion_proven": False,
        "memtx_result_observed": False, "qom_counters_observed": False,
        "caller_or_probe_return_proven": False, "i2c_adapter_registered_proven": False,
        "clock_or_reset_state_proven": False, "timeout_cause_proven": False,
        "raw_lines_or_mr_pointers_emitted": False, "runtime_requalified": False,
    }


def uart_refusal_gic2_order(raw):
    """Observe exact UART refusals and selected GIC raw value 2 in LF order."""
    require(type(raw) is bytes and len(raw) <= TRACE_LIMIT, "uart-refusal-gic2-input-budget")
    total = raw.count(b"\n") + int(bool(raw) and not raw.endswith(b"\n"))
    rows = {kind: {"count": 0, "first_lf": None, "last_lf": None}
            for kind in UART_REFUSAL_GIC2_KINDS}
    boundaries = {kind: [None, None] for kind in rows}
    before = dict.fromkeys(UART_REFUSAL_LITERALS, 0)
    after = dict.fromkeys(UART_REFUSAL_LITERALS, 0)
    selected_gic = tuple((event, pattern) for event, _operation, pattern in GIC_TRACE_LINES
                         if event in ("gicv3_icc_iar1_read", "gicv3_icc_eoir_write",
                                      "gicv3_icc_dir_write"))
    gic_hints = tuple(event.encode("ascii") for event, _pattern in selected_gic)
    counts = dict.fromkeys(("scanned_physical_lines", "matched_events", "other_gic_values",
                           "related_rejected", "unattributed_format_issues", "oversized",
                           "unterminated_fragment", "non_ascii_or_control",
                           "non_exact_uart_literal", "malformed_selected_gic", "tail_cr"), 0)
    bad_first, bad_last = [], []
    anchor = first_refusal = last_refusal = None
    for number, wire in physical_lines(raw):
        if number > UART_REFUSAL_GIC2_MAX_LINES:
            break
        counts["scanned_physical_lines"] += 1
        prefix = wire[:UART_REFUSAL_GIC2_LINE_LIMIT]
        uart_hint = b"qcom-geni-uart: MMIO" in prefix
        gic_hint = any(name in prefix for name in gic_hints)
        kind = reason = event = None
        if len(wire) > UART_REFUSAL_GIC2_LINE_LIMIT:
            reason = "oversized"
        elif not wire.endswith(b"\n"):
            reason = "unterminated_fragment"
        else:
            body = wire[:-1]
            if body.endswith(b"\r"):
                body = body[:-1]
                counts["tail_cr"] += 1
            if any(byte < 32 or byte >= 127 for byte in body):
                reason = "non_ascii_or_control"
            else:
                for candidate, literal in UART_REFUSAL_LITERALS.items():
                    if wire == literal:
                        kind = candidate
                        break
                if kind is None and uart_hint:
                    reason = "non_exact_uart_literal"
                elif kind is None:
                    for name, pattern in selected_gic:
                        matched = pattern.fullmatch(body)
                        if matched is None:
                            continue
                        if int(matched["value"], 16) != 2:
                            counts["other_gic_values"] += 1
                            break
                        kind = ("iar1_value2" if name == "gicv3_icc_iar1_read" else
                                "dir_value2" if name == "gicv3_icc_dir_write" else
                                "eoir" + matched["eoir"].decode("ascii") + "_value2")
                        event = {"redist_affinity_hex": hex(int(matched["affinity"], 16)),
                                 "value_hex": hex(int(matched["value"], 16))}
                        if name == "gicv3_icc_eoir_write":
                            event["eoir_register"] = int(matched["eoir"])
                        break
                    else:
                        if gic_hint:
                            reason = "malformed_selected_gic"
        if reason is not None:
            counts[reason] += 1
            if not uart_hint and not gic_hint:
                counts["unattributed_format_issues"] += 1
                continue
            counts["related_rejected"] += 1
            issue = {"lf_line": number, **identity(wire), "reason": reason}
            if len(bad_first) < UART_REFUSAL_GIC2_BAD_SAMPLE_LIMIT // 2:
                bad_first.append(issue)
            else:
                bad_last.append(issue)
                if len(bad_last) > UART_REFUSAL_GIC2_BAD_SAMPLE_LIMIT // 2:
                    bad_last.pop(0)
            continue
        if kind is None:
            continue
        event = {"lf_line": number, **identity(wire), "kind": kind, **(event or {})}
        row = rows[kind]
        row["count"] += 1
        counts["matched_events"] += 1
        if row["first_lf"] is None:
            row["first_lf"] = number
            boundaries[kind][0] = event
        row["last_lf"] = number
        boundaries[kind][1] = event
        if kind == "iar1_value2" and anchor is None:
            anchor = number
        if kind in UART_REFUSAL_LITERALS:
            if first_refusal is None:
                first_refusal = number
            last_refusal = number
            (before if anchor is None else after)[kind] += 1
    # A line belongs to one class. Reuse its first/last sample, never deduplicate
    # separate lines merely because they have the same bytes or SHA-256.
    unique = {event["lf_line"]: event for pair in boundaries.values()
              for event in pair if event is not None}
    samples = [unique[number] for number in sorted(unique)]
    require(len(samples) <= UART_REFUSAL_GIC2_SAMPLE_LIMIT, "uart-refusal-gic2-sample-budget")
    issues = bad_first + bad_last
    scan_completed = counts["scanned_physical_lines"] == total
    coverage = not (counts["related_rejected"] or counts["unattributed_format_issues"])
    return {
        "schema": "tb371fc-timeout-uart-refusal-gic2-order-v1",
        "trace_identity": observation_identity(raw),
        "source_references": {"commit": SOURCE_PINS["qemu_source_commit"],
                              "uart_files": UART_REFUSAL_SOURCE_REFERENCES,
                              "gic_format_reference_field": "trace_format_source_references",
                              "source_bytes_read_by_this_reader": False},
        "exact_uart_literal_identities": {kind: identity(wire)
                                         for kind, wire in UART_REFUSAL_LITERALS.items()},
        "input_limit_bytes": TRACE_LIMIT, "physical_line_scan_limit": UART_REFUSAL_GIC2_MAX_LINES,
        "line_bytes_limit": UART_REFUSAL_GIC2_LINE_LIMIT,
        "line_numbering": "physical LF; identities include original terminators",
        "retained_physical_line_count": total, "scan_completed": scan_completed,
        "unscanned_physical_lines": total - counts["scanned_physical_lines"],
        "format_coverage_complete": coverage,
        "observation_insufficient": not scan_completed or not coverage,
        "counts": counts, "classes": rows,
        "first_observed_iar1_value2_lf": anchor,
        "first_observed_uart_refusal_lf": first_refusal,
        "last_observed_uart_refusal_lf": last_refusal,
        "first_refusal_relation": ("unknown" if anchor is None or first_refusal is None else
                                   "before" if first_refusal < anchor else "after"),
        "last_refusal_relation": ("unknown" if anchor is None or last_refusal is None else
                                  "before" if last_refusal < anchor else "after"),
        "refusals_relative_to_observed_anchor": {
            kind: {"before_count": before[kind] if anchor is not None else None,
                   "after_count": after[kind] if anchor is not None else None}
            for kind in UART_REFUSAL_LITERALS},
        "order_scope": "format-valid observed events in the scanned physical prefix only",
        "sample_policy": "first and last per class, shared line once; duplicate lines counted",
        "event_sample_limit": UART_REFUSAL_GIC2_SAMPLE_LIMIT,
        "event_samples_emitted": len(samples),
        "event_samples_omitted": counts["matched_events"] - len(samples),
        "event_samples": samples,
        "related_issue_sample_limit": UART_REFUSAL_GIC2_BAD_SAMPLE_LIMIT,
        "related_issue_samples": issues,
        "related_issue_samples_omitted": counts["related_rejected"] - len(issues),
        "issue_sample_policy": "first two and last two related rejected lines, overlap once",
        "uart_literals_require_exact_lf_bytes": True,
        "gic_single_tail_cr_removed_only_for_format_matching": True,
        "gic_cpu_field_meaning": "32-bit redistributor affinity, not generic MMIO vCPU index",
        "gic_eoir_register_meaning": "EOIR0 or EOIR1 register selector, not security group",
        "gic_raw_value_compared_without_masking": True,
        "physical_trace_order_only": True, "cross_vcpu_causal_order_proven": False,
        "first_observed_anchor_is_first_actual_sgi2_proven": False,
        "complete_capture_or_refusal_history_proven": False,
        "absence_excludes_issue": False, "gic_write_acceptance_or_completion_proven": False,
        "interrupt_transaction_completion_proven": False, "memtx_result_observed": False,
        "uart_literal_has_cpu_or_address": False, "caller_or_panic_proven": False,
        "clock_or_reset_cause_proven": False, "timeout_cause_proven": False,
        "raw_lines_or_mr_pointers_emitted": False, "runtime_requalified": False,
    }


def first_uart_refusal_context(raw, anchor):
    """Observe at most four LF lines on either side of an exact refusal.

    Reuse trace_tail's fixed formats on this small byte window. Its sample
    ordinals are local to the window, never original global trace line numbers.
    """
    require(type(raw) is bytes and len(raw) <= TRACE_LIMIT,
            "uart-refusal-context-trace-budget")
    trace_id = observation_identity(raw)
    result = {
        "schema": "tb371fc-first-uart-refusal-context-v1",
        "available": False, "reason": "no-observed-exact-refusal",
        "trace_identity": trace_id, "anchor_lf": anchor,
        "anchor_kind": None, "anchor_identity": None,
        "requested_before": UART_REFUSAL_CONTEXT_RADIUS,
        "requested_after": UART_REFUSAL_CONTEXT_RADIUS,
        "window_first_lf": None, "window_last_lf": None,
        "anchor_local_lf": None, "before_available": None, "after_available": None,
        "leading_boundary_clipped": None, "trailing_boundary_clipped": None,
        "window_identity": None, "window_complete": False,
        "format_sufficient": None, "observation_insufficient": True,
        "line_bytes_limit": TRACE_LINE_LIMIT,
        "line_numbering": "samples use local physical LF; global LF = window_first_lf + local LF - 1",
        "projection": None,
        "physical_trace_order_only": True, "cross_vcpu_causal_order_proven": False,
        "mmio_transaction_attribution_proven": False, "caller_or_timeout_cause_proven": False,
        "memtx_result_observed": False, "write_acceptance_or_completion_proven": False,
        "complete_capture_proven": False, "raw_lines_or_mr_pointers_emitted": False,
        "runtime_requalified": False,
    }
    if anchor is not None:
        require(type(anchor) is int, "uart-refusal-context-anchor-type")
        require(1 <= anchor <= trace_id["line_count"], "uart-refusal-context-anchor-range")
        first = max(1, anchor - UART_REFUSAL_CONTEXT_RADIUS)
        last = min(trace_id["line_count"], anchor + UART_REFUSAL_CONTEXT_RADIUS)
        selected = []
        for number, wire in physical_lines(raw):
            if number >= first:
                selected.append(wire)
            if number == last:
                break
        anchor_wire = selected[anchor - first]
        kind = next((name for name, literal in UART_REFUSAL_LITERALS.items()
                     if anchor_wire == literal), None)
        require(kind is not None, "uart-refusal-context-anchor-exact-wire")
        window = b"".join(selected)
        parsed = trace_tail(window)
        format_sufficient = not any(parsed["counts"][key] for key in (
            "oversized", "unterminated_fragment", "non_ascii_or_control",
            "malformed_mmio", "malformed_gic"))
        complete = (anchor - first == UART_REFUSAL_CONTEXT_RADIUS
                    and last - anchor == UART_REFUSAL_CONTEXT_RADIUS
                    and window.endswith(b"\n"))
        result.update({
            "available": True, "reason": "observed-exact-refusal",
            "anchor_kind": kind, "anchor_identity": identity(anchor_wire),
            "window_first_lf": first, "window_last_lf": last,
            "anchor_local_lf": anchor - first + 1,
            "before_available": anchor - first, "after_available": last - anchor,
            "leading_boundary_clipped": anchor - first < UART_REFUSAL_CONTEXT_RADIUS,
            "trailing_boundary_clipped": last - anchor < UART_REFUSAL_CONTEXT_RADIUS,
            "window_identity": observation_identity(window), "window_complete": complete,
            "format_sufficient": format_sufficient,
            "observation_insufficient": not complete or not format_sufficient,
            "projection": {
                "counts": parsed["counts"],
                "mmio_samples": parsed["mmio_samples"], "gic_samples": parsed["gic_samples"],
                "other_samples": parsed["non_mmio_samples"],
                "classified_samples_omitted": parsed["classified_event_samples_omitted"],
                "other_samples_omitted": parsed["non_mmio_samples_omitted"],
            },
        })
    # Include the field name and its outer report indentation in this budget.
    encoded = (json.dumps({"first_uart_refusal_context": result}, sort_keys=True, indent=2,
                          ensure_ascii=True, allow_nan=False) + "\n").encode("ascii")
    require(len(encoded) <= UART_REFUSAL_CONTEXT_REPORT_LIMIT, "uart-refusal-context-report-budget")
    return result


def diagnostic_markers(raw):
    """Observe only fixed-format phases/call pairing, never L3 causality."""
    require(type(raw) is bytes and len(raw) <= TRACE_LIMIT, "diagnostic-serial-budget")
    before, after, invalid_calls = {}, {}, set()
    counts = dict.fromkeys(("selected_physical_lines", "marker_occurrences", "before", "after",
                           "budget_exhausted", "malformed", "out_of_range", "oversized",
                           "unterminated_fragment", "non_ascii_or_control", "over_record_budget",
                           "duplicate_before", "duplicate_after", "after_before",
                           "unexpected_order", "scan_incomplete"), 0)
    bad_first, bad_last = [], []
    last_candidate = last_valid = None
    pending, next_call, order_valid = None, 1, True
    seen_budget = False
    for number, wire in physical_lines(raw):
        occurrences = wire.count(DIAGNOSTIC_MARKER)
        if not occurrences:
            continue
        counts["selected_physical_lines"] += 1
        counts["marker_occurrences"] += occurrences
        row = {"lf_line": number, **identity(wire)}
        last_candidate = row
        issue, phase, call, values = None, None, None, None
        if counts["selected_physical_lines"] > DIAGNOSTIC_RECORD_LIMIT:
            issue = "over_record_budget"
        elif len(wire) > DIAGNOSTIC_LINE_LIMIT:
            issue = "oversized"
        elif not wire.endswith(b"\n"):
            issue = "unterminated_fragment"
        else:
            body = wire[:-1]
            if body.endswith(b"\r"):
                body = body[:-1]
            if any(byte < 32 or byte >= 127 for byte in body):
                issue = "non_ascii_or_control"
            else:
                matched = re.fullmatch(PRINTK_PREFIX + re.escape(DIAGNOSTIC_MARKER) + rb"(.+)", body)
                if matched is None or occurrences != 1:
                    issue = "malformed"
                else:
                    payload = matched[1]
                    if payload == b"phase=budget_exhausted limit=128 complete=0":
                        phase = "budget_exhausted"
                        counts[phase] += 1
                        if seen_budget or pending is not None or next_call != 129 or not order_valid:
                            counts["unexpected_order"] += 1
                            order_valid = False
                        seen_budget = True
                    else:
                        bmatch, amatch = BEFORE_LINE.fullmatch(payload), AFTER_LINE.fullmatch(payload)
                        if bmatch is not None:
                            phase, call = "before", int(bmatch[1])
                            numeric = (1, 2, 3, 5, 6, 7, 8, 10, 11, 12, 13, 14, 15, 16)
                            values = {index: int(bmatch[index]) for index in numeric}
                            valid = (1 <= call <= DIAGNOSTIC_CALL_LIMIT
                                     and values[2] == 10000 and values[3] == 10001
                                     and all(0 <= values[i] < 2**32 for i in (5, 7, 8, 10, 14, 16))
                                     and 0 <= values[12] <= values[11] <= 64)
                            if not valid:
                                issue = "out_of_range"
                            else:
                                counts["scan_incomplete"] += values[13] == 0
                        elif amatch is not None:
                            phase, call = "after", int(amatch[1])
                            values = {index: int(amatch[index]) for index in range(1, 6)}
                            if not (1 <= call <= DIAGNOSTIC_CALL_LIMIT and values[2] == 10000
                                    and values[3] == 10001 and -(2**31) <= values[4] < 2**31
                                    and 0 <= values[5] < 2**32):
                                issue = "out_of_range"
                        else:
                            issue = "malformed"
        if issue is not None:
            counts[issue] += 1
            # Never silently bridge an unparsed candidate when pairing later records.
            order_valid = False
            if pending is not None:
                invalid_calls.add(pending)
                pending = None
            row["status"] = issue
            if len(bad_first) < 4:
                bad_first.append(row)
            else:
                bad_last.append(row)
                bad_last[:] = bad_last[-4:]
            last_candidate = row
            continue
        row.update(status="fixed-format-observed", phase=phase)
        if call is not None:
            row["call"] = call
            counts[phase] += 1
            table = before if phase == "before" else after
            table.setdefault(call, []).append(number)
            if len(table[call]) != 1:
                counts["duplicate_" + phase] += 1
                invalid_calls.add(call)
            if seen_budget:
                counts["unexpected_order"] += 1
                invalid_calls.add(call)
            if phase == "before":
                if pending is not None or call != next_call or not order_valid:
                    counts["unexpected_order"] += 1
                    invalid_calls.add(call)
                    if pending is not None:
                        invalid_calls.add(pending)
                pending = call
            else:
                if call not in before:
                    counts["after_before"] += 1
                if pending != call or call != next_call or not order_valid:
                    counts["unexpected_order"] += 1
                    invalid_calls.add(call)
                if pending == call:
                    pending = None
                    next_call = call + 1
        last_candidate = last_valid = row
    paired = [call for call in sorted(set(before) & set(after))
              if len(before[call]) == len(after[call]) == 1
              and before[call][0] < after[call][0] and call not in invalid_calls]
    bad = bad_first + bad_last
    insufficient = any(counts[key] for key in (
        "malformed", "out_of_range", "oversized", "unterminated_fragment",
        "non_ascii_or_control", "over_record_budget", "duplicate_before",
        "duplicate_after", "after_before", "unexpected_order"))
    return {
        "schema": "tb371fc-timeout-kernel-marker-pair-observation-v1",
        "source_patch": DIAGNOSTIC_PATCH_SOURCE, "serial_identity": observation_identity(raw),
        "marker_physical_line_limit": DIAGNOSTIC_RECORD_LIMIT,
        "call_limit": DIAGNOSTIC_CALL_LIMIT, "line_bytes_limit": DIAGNOSTIC_LINE_LIMIT,
        "request_scan_limit_from_source": 64, "counts": counts,
        "paired_calls": paired, "paired_call_count": len(paired),
        "before_without_after_calls": sorted(set(before) - set(after)),
        "after_without_before_calls": sorted(set(after) - set(before)),
        "ambiguous_or_out_of_order_calls": sorted(invalid_calls),
        "observed_format_and_pairing_sufficient": not insufficient,
        "observed_pairs_complete": (not insufficient and bool(before)
                                    and set(before) == set(after) == set(paired)),
        "budget_exhausted_observed": counts["budget_exhausted"] != 0,
        "last_physical_candidate": last_candidate, "last_valid_candidate": last_valid,
        "bad_candidate_samples": bad,
        "bad_candidate_samples_omitted": sum(counts[key] for key in (
            "malformed", "out_of_range", "oversized", "unterminated_fragment",
            "non_ascii_or_control", "over_record_budget")) - len(bad),
        "observed_device_names_or_raw_marker_fields_emitted": False,
        "marker_absence_excludes_instrumentation": False,
        "last_marker_is_execution_endpoint": False, "before_proves_printk_returned": False,
        "after_proves_icc_set_bw_returned_or_unlocked": False,
        "strict_l3_analyzer_called": False, "seq0_window_associated": False,
        "init_floor_cause_proven": False, "why_not_synced_proven": False,
    }


def review_members(archive, report, library):
    raw_members = {name: member(archive, name, cap) for name, cap in MEMBER_CAPS.items()}
    report["members_read"] = {
        PREFIX + name: {**identity(raw), "budget_bytes": MEMBER_CAPS[name],
                        "identity_origin": ("external-whole-zip-and-manifest-pin"
                            if name == JSON_NAMES[3] else "external-whole-zip-and-prepare-sha"
                            if name == "prepare.json" else "authenticated-whole-zip-exact-member"),
                        "individual_bytes_and_sha_preknown": name == JSON_NAMES[3]}
        for name, raw in raw_members.items()}
    report["selected_member_count"] = len(raw_members)
    require(identity(raw_members["prepare.json"])["sha256"] == PREPARE_SHA256,
            "original-prepare-sha")
    require(identity(raw_members[JSON_NAMES[3]]) == MANIFEST_PIN,
            "original-diagnostic-manifest-identity")
    docs = {name: object_json(raw_members[name]) for name in JSON_NAMES}
    prepare, launch, run, manifest = (docs[name] for name in JSON_NAMES)
    # Preserve the known timeout even if a later source/data check rejects.
    error = run.get("error")
    require(type(error) is str and len(error.encode("utf-8")) <= 65536,
            "original-error-field")
    report["original_error"] = {**identity(error.encode("utf-8")),
                                "matches_fixed_timeout": error == TIMEOUT_ERROR}
    if error == TIMEOUT_ERROR:
        report["original_error"]["message"] = TIMEOUT_ERROR
    report["stage"] = "original-timeout-and-launch-binding"
    report.update(original_records(prepare, launch, run, manifest, raw_members[JSON_NAMES[3]]))
    serial, trace = raw_members[SERIAL_NAME], raw_members[TRACE_NAME]
    report["observations"] = timeout_observations(run, serial, trace)
    report["stage"] = "independent-serial-data-observation"
    legacy = library.analyze_serial(serial)
    # Keep the full library result until its tail parsers have used the true last marker.
    terminal = library.terminal_serial_tail(serial, legacy)
    exception = library.exception_serial_tail(serial, terminal)
    report["legacy184"] = legacy_projection(legacy)
    report["terminal_serial"] = terminal
    report["exception_details"] = exception
    report["stage"] = "bounded-timeout-marker-and-trace-observation"
    report["kernel_diagnostic_markers"] = diagnostic_markers(serial)
    report["trace_tail"] = trace_tail(trace)
    report["uart_clock_controls"] = uart_clock_controls(trace)
    report["i2c9_probe_activity"] = i2c9_probe_activity(trace)
    report["uart_refusal_gic2_order"] = uart_refusal_gic2_order(trace)
    report["first_uart_refusal_context"] = first_uart_refusal_context(
        trace, report["uart_refusal_gic2_order"]["first_observed_uart_refusal_lf"])
    report["trace_format_source_references"] = {
        "commit": SOURCE_PINS["qemu_source_commit"], "files": TRACE_FORMAT_SOURCES,
        "source_bytes_read_by_this_reader": False}
    report["incomplete_observations_are_not_runtime_passes"] = True
    require(report["kernel_diagnostic_markers"]["observed_format_and_pairing_sufficient"],
            "diagnostic-marker-format-or-order-insufficient")


def write_report(output, report, status):
    raw = (json.dumps(report, indent=2, sort_keys=True, ensure_ascii=True,
                      allow_nan=False) + "\n").encode("ascii")
    if len(raw) > REPORT_LIMIT:
        report = {
            "schema": SCHEMA, "diagnostic_completed": False,
            **{name: False for name in FALSE_SCOPE},
            "error": {"label": "finite-report-budget"},
            "unemitted_report_identity": identity(raw),
            "original_error": report.get("original_error"),
            "original_flags": report.get("original_flags"),
            "original_independent_child_flags": report.get("original_independent_child_flags"),
            "members_read": report.get("members_read"),
            "observations": report.get("observations"),
            "source": report.get("source"),
            "archive": report.get("archive"),
            "retention": report.get("retention"),
        }
        raw = (json.dumps(report, indent=2, sort_keys=True, ensure_ascii=True,
                          allow_nan=False) + "\n").encode("ascii")
        status = 1
    require(len(raw) <= REPORT_LIMIT, "finite-fallback-budget")
    output.mkdir(parents=True, exist_ok=False)
    with (output / "review.json").open("xb") as stream:
        stream.write(raw)
    print(raw.decode("ascii"), end="")
    return status


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("archive", "run-metadata", "job-metadata", "artifact-metadata",
                 "parser-source", "consumer-source", "output"):
        parser.add_argument("--" + flag, type=Path, required=True)
    args = parser.parse_args(argv)
    report = {
        "schema": SCHEMA, "diagnostic_completed": False, **{name: False for name in FALSE_SCOPE},
        "reader_workflow_commit": os.environ.get("GITHUB_SHA"),
        "reader_workflow_run": os.environ.get("GITHUB_RUN_ID"),
        "stage": "reader-environment", "started_utc": datetime.now(timezone.utc).isoformat(),
    }
    status, retained, completed = 1, {}, False
    try:
        require(os.environ.get("GITHUB_REPOSITORY") == REPOSITORY
                and os.environ.get("GITHUB_EVENT_NAME") == "push"
                and os.environ.get("GITHUB_RUN_ATTEMPT") == "1"
                and os.environ.get("GITHUB_REF") == READER_BRANCH
                and re.fullmatch(r"[0-9a-f]{40}", os.environ.get("GITHUB_SHA", ""))
                and re.fullmatch(r"[1-9][0-9]{0,19}", os.environ.get("GITHUB_RUN_ID", "")),
                "reader-normal-data-workflow")
        for name, path, maximum in (
                ("reader_source", Path(__file__), 2 * MIB),
                ("run_api", args.run_metadata, 2 * MIB),
                ("job_api", args.job_metadata, 2 * MIB),
                ("artifact_api", args.artifact_metadata, 2 * MIB),
                ("serial_library_source", args.parser_source, 2 * MIB),
                ("consumer_text_source", args.consumer_source, 2 * MIB)):
            retained[name] = (path, snapshot(path, maximum), maximum)
        report["stage"] = "official-source-metadata"
        run, job, artifact = (object_json(retained[name][1])
                              for name in ("run_api", "job_api", "artifact_api"))
        report["source"] = api_binding(run, artifact, job)
        report["stage"] = "fixed-archive"
        zip_raw = snapshot(args.archive, ZIP_PIN["bytes"])
        retained["original_archive"] = (args.archive, zip_raw, ZIP_PIN["bytes"])
        archive, inventory = open_archive(zip_raw)
        with archive:
            report["archive"] = {**ZIP_PIN, **inventory}
            report["stage"] = "verified-public-source-data-library"
            library, binding = load_serial_library(
                retained["serial_library_source"][1], retained["consumer_text_source"][1],
                args.parser_source)
            report["source_library_binding"] = binding
            review_members(archive, report, library)
        completed = True
    except Exception as error:
        report["error"] = error_detail(error)
    finally:
        # Every successfully captured source/API/archive is rechecked even after
        # parsing or binding fails. A second read can reject, never replace, bytes.
        checks, failures = {}, []
        for name, (path, raw, maximum) in retained.items():
            checks[name] = {"identity": identity(raw), "unchanged": False}
            try:
                require(snapshot(path, maximum) == raw, "retained-bytes-changed")
                checks[name]["unchanged"] = True
            except Exception as error:
                failures.append({"input": name, **error_detail(error)})
        report["retention"] = {
            "inputs": checks, "failures": failures,
            "all_captured_inputs_unchanged": bool(retained) and not failures,
            "scope": "initial/final bytes agree; each read stable; no cross-open inode claim",
        }
        if failures:
            report.setdefault("error", {"label": "final-retention-failed"})
        if completed and not failures:
            report["diagnostic_completed"] = True
            report["stage"] = "complete-finite-timeout-data-review"
            status = 0
        report["completed_utc"] = datetime.now(timezone.utc).isoformat()
    return write_report(args.output, report, status)


if __name__ == "__main__":
    raise SystemExit(main())
