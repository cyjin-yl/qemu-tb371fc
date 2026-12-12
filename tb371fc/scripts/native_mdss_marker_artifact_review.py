#!/usr/bin/env python3
"""Finite data-only review of fixed #192 legacy184 and retained L3 rejection.

Only three retained members are opened. The original consumer is read as
pinned text and parsed with ast; it is never imported or executed. Its exact
expected_steps function is copied below. Reader completion is not a guest,
CPU/L3, MDSS, whole-board, physical-hardware or other runtime qualification.
"""
import argparse
import ast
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
READER_BRANCH = "refs/heads/codex/native-mdss-qfprom-word-data-20261212-847964cc"
ARTIFACT_ID = 16607965752
ARTIFACT_NAME = "tb371fc-cpufreq-runtime-" + SOURCE_HEAD + "-1"
ZIP_PIN = {"bytes": 17921856,
           "sha256": "d3c46ed7ab0005dc717fc6eef815493b099dd788aa80f6f3ec6e8bef2ae55786"}
MEMBER_PINS = {
    "guest/serial.log": {"bytes": 221332,
        "sha256": "c0288762ecaf86450e03a14256ecd2f6ef33c2dd766c6d9adda492bf6ead6933"},
    "guest/run.json": {"bytes": 198386,
        "sha256": "7f69ecf7b584760218f3d9e0f167c381c74b123e7225d66b49ebc9d99ee0d8b5"},
    "guest/launch.json": {"bytes": 100959,
        "sha256": "7a6497136b21a82d8f89241f50becea2969bd55769d8fc0a308f1881219b36d6"},
}
CONSUMER_REPOSITORY = "cyjin-yl/TB371FC-6.12"
CONSUMER_COMMIT = "98f336e61974178b51409e2a2293366c8302c6ad"
CONSUMER_TREE = "33a16314fd75eefc2c834b618a9f5c24b5a56598"
CONSUMER_PATH = "scripts/research/system-kernel/research7-rpmh-clock/mm8013_ktz_consumer.py"
CONSUMER_PIN = {"bytes": 431919,
                "sha256": "9c15cfa9604ae4085dbd5c630767219881b0cfd3b25fe975605a239f72b30400"}
EXPECTED_BLOCK_PIN = {"bytes": 1499,
                      "sha256": "7312245ef4f75a68edd791e3c50af73bc871c9259258cd6ac8e6d39fe5269ac8"}
QEMU_COMMIT = "4409e9e210450043bd01065cbf1c2e7ce7e553c3"
QEMU_TREE = "76e346fc0c97fffb092a4a4701c666de289793f1"
QEMU_PIN = {"bytes": 70185896,
            "sha256": "a94897b08a8e0097c85261c895ffac904de67a75ef8d6f57aa338ebef89987fe"}
PROFILE = "mm8013-ktz-pdc-llcc-adc5-28-tsens-cpufreq-reference-v1"
MARKER = "TB371FC_MM8013_KTZ_V1 "
BOOT_BANNER = "Booting Linux on physical CPU"
SEQUENCE_ERROR = "missing, reordered, duplicated or incorrect guest observations"
L3_FAILURE_PREFIX = ("selected CPU transition lacks the derived L3 request; "
                     "unresolved ICC sync floor is not a pass; diagnostic=")
L3_FAILURE_SCHEMA = "tb371fc-cpufreq-l3-failed-window-v1"
OTHER_MARKERS = (
    "TB371FC_USB_REFERENCE_V1 ", "TB371FC_UFS_REFERENCE_V1 ",
    "TB371FC_NATIVE_QCE_BWMON_V1 ", "TB371FC_NATIVE_MDSS_V1 ",
    "TB371FC_PDC_LEGACY_V1 ", "TB371FC_LLCC_REFERENCE_V1 ",
    "TB371FC_ADC5_EVENTS_V1 ", "TB371FC_ADC5_MULTI_EVENTS_V1 ",
    "TB371FC_ADC5_28_INVENTORY_V1 ", "TB371FC_TSENS_REFERENCE_V1 ",
    "TB371FC_CPUFREQ_REFERENCE_V1 ",
)
OTHER_MARKER_NAMES = (
    "USB_MARKER", "UFS_MARKER", "NATIVE_QBW_MARKER", "NATIVE_MDSS_MARKER",
    "PDC_MARKER", "LLCC_MARKER", "ADC5_MARKER", "ADC5_MULTI_MARKER",
    "ADC5_28_MARKER", "TSENS_MARKER", "CPUFREQ_MARKER",
)
BOOL_FIELDS = (
    "passed", "build_completed", "guest_started", "qemu_launch_attempted",
    "qemu_binary_unchanged", "guest_kernel_boot_observed", "guest_pid1_observed",
    "guest_checks_completed", "source_and_artifacts_unchanged",
    "observation_artifacts_verified_unchanged", "physical_hardware_tested",
    "host_hardware_forwarding", "verification_completed", "checks_passed",
    "complete_board_qualified", "icc_sync_state_qualified",
    "retained_serial_verified", "retained_bundle_verified", "retained_inputs_verified",
    "boot_and_pid1_observed", "mmcx_hardware_state_observed",
    "ubwc_configuration_observed", "icc_convergence_observed",
    "native_display_qualified", "native_gpu_qualified",
)
PREFIX = "cpufreq-runtime/"
MIB = 1024 * 1024
TRACE_LIMIT = 64 * MIB
REPORT_LIMIT = 128 * 1024
SERIAL_REVIEW_LIMIT = MIB
SELECTED_RECORD_LIMIT = 512
SELECTED_LINE_LIMIT = 8192
INTEGER_TEXT_LIMIT = 128
STEP_NAME_LIMIT = 96
SEGMENT_LIMIT = 32768
SCHEMA = "tb371fc-native-mdss-legacy184-data-review-v1"

# Fixed Linux 85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e formats only:
# kernel/reboot.c:8,283-312,700 (f8211fb3eeee5f6f2739040e9eefb3b42d6839f87cdcbced27d4ba446f84ddde)
# kernel/panic.c:401,510 (13acf82c7710df80dfc8c0a97f2ef0c47b116e9eb558fd73ac6b068103f6ba19)
# lib/bug.c:205-208 and arch/arm64/kernel/traps.c:175-191;
# mm/oom_kill.c:462,955,1169-1180; kernel/printk/printk.c:2710,2895;
# kernel/printk/internal.h:18-22; drivers/i2c/busses/i2c-qcom-geni.c:120-130,
# 234-253,374,389,404,517,675,716,1081; drivers/base/core.c:5061-5066.
# These are message-format observations, not proof of their emitting caller,
# a completed flush, syscall return, hardware response or shutdown cause.
TERMINAL_TAIL_LINES = 128
TERMINAL_LINE_BYTES = 512
TERMINAL_EXACT_MESSAGES = {
    "reboot: Power down": "power_down_message",
    "reboot: System halted": "system_halted_message",
    "reboot: Power off not available: System halted instead": "poweroff_fallback_halt_message",
    "reboot: Restarting system": "restart_message",
    "Out of memory and no killable processes...": "oom_no_killable_message",
    "printk: Suspending console(s) (use no_console_suspend to debug)": "console_suspend_message",
}
TERMINAL_MESSAGE_FORMATS = (
    ("restart_command_message", r"reboot: Restarting system with command '[ -~]{0,256}'"),
    ("kernel_panic_message", r"Kernel panic - not syncing: [ -~]{1,400}"),
    ("kernel_panic_end_message", r"---\[ end Kernel panic - not syncing: [ -~]{1,400} \]---"),
    ("kernel_bug_message", r"kernel BUG at [ -~]{1,384}:[0-9]{1,10}!"),
    ("kernel_bug_symbol_message", r"Kernel BUG at [ -~]{1,384} \[verbose debug info unavailable\]"),
    ("internal_error_message", r"Internal error: [ -~]{1,384}: [0-9a-f]{16} \[#[0-9]{1,10}\](?: PREEMPT| PREEMPT_RT)? SMP"),
    ("oom_invoked_message", r"[ -~]{1,16} invoked oom-killer: gfp_mask=(?:0|0x[0-9a-f]{1,8})\([ -~]{0,160}\), order=-?[0-9]{1,10}, oom_score_adj=-?[0-9]{1,6}"),
    ("oom_killed_message", r"(?:Out of memory(?: \(oom_kill_allocating_task\))?|Memory cgroup out of memory): Killed process [0-9]{1,10} \([ -~]{1,16}\) total-vm:[0-9]{1,20}kB, anon-rss:[0-9]{1,20}kB, file-rss:[0-9]{1,20}kB, shmem-rss:[0-9]{1,20}kB, UID:[0-9]{1,10} pgtables:[0-9]{1,20}kB oom_score_adj:-?[0-9]{1,6}"),
    ("console_enabled_message", r"printk: (?:legacy )?(?:boot)?console \[[A-Za-z0-9_-]{1,32}[0-9]{1,10}\] enabled"),
    ("console_disabled_message", r"printk: (?:legacy )?(?:boot)?console \[[A-Za-z0-9_-]{1,32}[0-9]{1,10}\] disabled"),
)
TERMINAL_GENI_MESSAGES = {
    "NACK: slv unresponsive, check its power/reset-ln": "geni_nack_message",
    "I2C TXN timed out": "geni_timeout_message",
    "Unknown I2C err GP_IRQ0": "geni_gp0_message",
    "Bus proto err, noisy/unexpected start/stop": "geni_bus_protocol_message",
    "Bus arbitration lost, clock line undriveable": "geni_arbitration_lost_message",
    "Cmd overrun, check GENI cmd-state machine": "geni_command_overrun_message",
    "Illegal cmd, check GENI cmd-state machine": "geni_illegal_command_message",
    "Timeout abort_m_cmd": "geni_abort_timeout_message",
    "Timeout resetting RX_FSM": "geni_rx_reset_timeout_message",
    "Timeout resetting TX_FSM": "geni_tx_reset_timeout_message",
}
TERMINAL_GENI_NUMERIC_FORMATS = (
    ("geni_dma_failed_message", r"DMA txn failed:(-?[0-9]{1,10})"),
    ("geni_gpi_failed_message", r"GPI transfer failed: (-?[0-9]{1,10})"),
    ("geni_resource_error_message", r"error turning SE resources:(-?[0-9]{1,10})"),
)

# Additional fixed Linux 85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e formats:
# arch/arm64/kernel/traps.c:190,232-234 (1037911833d7f5b7bc70cba5d0f1f0d652e84bff4f6751eb3d31c33c4178ea1f)
# arch/arm64/mm/fault.c:63-115 (f414778c13096587e0a5ae73c57fb8001dd9e4f720ccd5edfbdd09830fffe7ba)
# arch/arm64/kernel/process.c:218-224 (ab29f75a9a66957b71553531c3d356ebe1da65670970eacfc812bd9531c1d83c)
# arch/arm64/kernel/stacktrace.c:299-321 (e03abf1b67bae697dc84c9ab5a69b0cf3570b140a3c99bb652ee83854e3fcb4f)
# kernel/kallsyms.c:438-468 (5778a736c4ea840bde420a2aa8b63566500b8b15d650d518ef56657488ef5529)
# kernel/exit.c:914,1015-1043,1980 (540a565afcc467ad1d148018170724937164805773b0621f8fb0efef62ee97b0)
# arch/arm64/include/asm/esr.h:43-55,71-111,145 (f781c12f33e8cbc0b57ad41e74a1700861b90f78a81ab89b33c4a93ddc558bcd)
# Only fixed numeric fields and bounded, unverified symbolic locations leave
# this parser. Message matching cannot authenticate a kernel caller or cause.
EXCEPTION_DETAIL_LIMIT = 64
EXCEPTION_GROUP_LIMIT = 2
EXCEPTION_FRAME_LIMIT = 32
EXCEPTION_REASONS = {
    "Oops": "oops", "Oops - Undefined instruction": "undefined-instruction",
    "Oops - BTI": "bti", "Oops - FPAC": "fpac", "Oops - BUG": "bug",
    "Oops - CFI": "cfi", "Oops - KASAN": "kasan",
}
EXCEPTION_EC = {
    0x20: "instruction-abort-lower-el", 0x21: "instruction-abort-current-el",
    0x22: "pc-alignment", 0x24: "data-abort-lower-el",
    0x25: "data-abort-current-el", 0x26: "sp-alignment", 0x2f: "serror",
}
EXCEPTION_PANICS = {
    "Aiee, killing interrupt handler!": "killing-interrupt-handler",
    "Attempted to kill the idle task!": "killing-idle-task",
    "Oops failed to kill thread": "oops-failed-to-kill-thread",
    "kernel stack overflow": "kernel-stack-overflow",
    "Asynchronous SError Interrupt": "asynchronous-serror",
}
EXCEPTION_MEM_FORMATS = (
    (False, "mem-abort-esr", r"  ESR = 0x([0-9a-f]{16})", ("esr_hex",), 16, (2**64 - 1,)),
    (False, "mem-abort-ec-il", r"  EC = 0x([0-9a-f]{2}): [ -~]{1,96}, IL = (16|32) bits",
     ("ec", "il_bits"), (16, 10), (63, 32)),
    (False, "mem-abort-set-fnv", r"  SET = ([0-3]), FnV = ([01])", ("set", "fnv"), 10, (3, 1)),
    (False, "mem-abort-ea-s1ptw", r"  EA = ([01]), S1PTW = ([01])", ("ea", "s1ptw"), 10, (1, 1)),
    (False, "mem-abort-fsc", r"  FSC = 0x([0-9a-f]{2}): [ -~]{1,96}", ("fsc",), 16, (63,)),
    (True, "data-abort-cm-wnr", r"  CM = ([01]), WnR = ([01]), TnD = [01], TagAccess = [01]",
     ("cm", "wnr"), 10, (1, 1)),
)
# These fixed data-abort lines keep the surrounding section contiguous.
# Their unneeded numeric fields are neither retained nor emitted.
EXCEPTION_DATA_IGNORED = (
    r"  Access size = (?:1|2|4|8) byte\(s\)",
    r"  SSE = [01], SRT = (?:[0-9]|[12][0-9]|3[01])",
    r"  SF = [01], AR = [01]",
    r"  ISV = 0, ISS = 0x[0-9a-f]{8}, ISS2 = 0x[0-9a-f]{8}",
    r"  GCS = [01], Overlay = [01], DirtyBit = [01], Xs = (?:[0-9]|[12][0-9]|3[01])",
)

def require(condition, label):
    if not condition:
        raise ValueError(label)


def identity(raw):
    return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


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


def expected_steps():
    rows = [("pid1", 1), ("uname", 0), ("kernel-release", 1), ("aarch64", 1),
            ("qemu-profile", 1), ("qemu-model", 1), ("mm-node-name", 1), ("mm-compatible", 1),
            ("ktz-module-open", 1), ("ktz-module-load", 0), ("ktz5-bound", 1), ("ktz11-bound", 1),
            ("i2c-open", 1), ("mm-driver-unbound", 0), ("mm-power-supply-absent", 0)]
    batid = [("mm-batid-command", 1), ("mm-batid-read", 2), ("mm-batid-unknown", 0)]
    rows += batid
    for reg in (0x06, 0x08, 0x0a, 0x0c, 0x0e, 0x12, 0x14, 0x16, 0x18, 0x1e,
                0x2a, 0x2c, 0x30, 0x3c, 0x72, 0x74, 0x76, 0x78):
        rows += [("mm-unknown-register", reg), ("mm-unknown-nack", -6)]
    rows += [("mm-invalid-control", -6)] + batid
    rows += [("mm-charge-latch-write", 1), ("mm-charge-latch-read", 2), ("mm-charge-latch-value", 0x1162),
             ("ktz-max", 2047), ("ktz-initial-brightness", 1200)]
    def readback(value):
        one = []
        for v in (value & 7, value >> 3, 0x7f if value else 0):
            one += [("ktz-register-read", 2), ("ktz-register-value", v)]
        return one * 2
    rows += readback(1200)
    for value in (0, 1, 512, 1027, 2047, 128):
        rows += [("ktz-request", value), ("ktz-sysfs-write", len(str(value))), ("ktz-sysfs-read", value)]
        rows += readback(value)
    rows += [("ktz-invalid-brightness", -22), ("ktz-invalid-unchanged", 128)] + readback(128)
    return rows + [("mm-still-unknown", -6)] + batid + [("complete", 0)]



def file_snapshot(path, maximum):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        require(stat.S_ISREG(before.st_mode) and 0 < before.st_size <= maximum, "snapshot-file")
        raw = stream.read(maximum + 1)
        after = os.fstat(stream.fileno())
    fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
    before_identity = tuple(getattr(before, key) for key in fields)
    after_identity = tuple(getattr(after, key) for key in fields)
    require(before_identity == after_identity and len(raw) == after.st_size <= maximum,
            "snapshot-changed")
    return raw, after_identity


def function_block(raw, name):
    text = raw.decode("utf-8", errors="strict")
    tree = ast.parse(text)
    nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name]
    require(len(nodes) == 1 and not nodes[0].decorator_list, "source-function-unique")
    node = nodes[0]
    block = ("\n".join(text.split("\n")[node.lineno - 1:node.end_lineno]) + "\n").encode("utf-8")
    return node, block


def consumer_source_binding(raw, reader_raw):
    require(identity(raw) == CONSUMER_PIN, "consumer-source-identity")
    node, block = function_block(raw, "expected_steps")
    copied, local = function_block(reader_raw, "expected_steps")
    require(block == local and identity(block) == EXPECTED_BLOCK_PIN, "expected-steps-exact-source-copy")
    require(not node.args.args and not node.args.kwonlyargs and not node.args.vararg
            and not node.args.kwarg and not copied.args.args, "expected-steps-no-parameters")
    loaded = {item.id for item in ast.walk(node) if isinstance(item, ast.Name)
              and isinstance(item.ctx, ast.Load)}
    local_names = {item.id for item in ast.walk(node) if isinstance(item, ast.Name)
                   and isinstance(item.ctx, ast.Store)}
    local_names.update(item.arg for item in ast.walk(node) if isinstance(item, ast.arg))
    local_names.update(item.name for item in ast.walk(node) if isinstance(item, ast.FunctionDef))
    require(loaded - local_names == {"len", "str"}, "expected-steps-external-dependency")
    tree = ast.parse(raw.decode("utf-8"))
    literals = {}
    expected_literals = {"MARKER": MARKER, "BOOT_BANNER": BOOT_BANNER,
                         **dict(zip(OTHER_MARKER_NAMES, OTHER_MARKERS))}
    for item in tree.body:
        if isinstance(item, ast.Assign):
            for target in item.targets:
                if isinstance(target, ast.Name) and target.id in expected_literals:
                    require(target.id not in literals, "source-literal-duplicate")
                    literals[target.id] = ast.literal_eval(item.value)
    require(literals == expected_literals, "source-marker-literals")
    functions = {}
    for name in ("expected_steps", "validate_log", "validate_run_log", "guest_marker_error",
                 "observation_identity", "run_guest", "validate_profile_run", "validate_cpufreq_trace"):
        item, text = function_block(raw, name)
        functions[name] = {"first_line": item.lineno, "last_line": item.end_lineno, **identity(text)}
    require(len(expected_steps()) == 184, "expected-steps-count")
    return {"repository": CONSUMER_REPOSITORY, "commit": CONSUMER_COMMIT,
            "tree": CONSUMER_TREE, "path": CONSUMER_PATH, "identity": CONSUMER_PIN,
            "functions": functions, "expected_function_exact_copy": True,
            "consumer_imported_or_executed": False,
            "other_marker_constants_verified": list(OTHER_MARKER_NAMES),
            "external_names_in_expected_function": ["len", "str"]}


def observation_identity(raw):
    return {**identity(raw),
            "line_count": raw.count(b"\n") + int(bool(raw) and not raw.endswith(b"\n")),
            "ends_with_newline": raw.endswith(b"\n"), "max_bytes": TRACE_LIMIT}


def original_observations(run, serial_raw):
    snapshots = run.get("observation_snapshot_identities")
    failures = run.get("failure_observation_artifacts")
    require(type(snapshots) is dict and type(failures) is dict, "original-observation-objects")
    serial = observation_identity(serial_raw)
    require(same_json(snapshots.get("serial"), serial), "attempted-serial-identity")
    for name, alias, observed in (("serial", "serial", serial),
                                  ("trace", "pdc_trace_artifact", snapshots.get("trace"))):
        require(type(observed) is dict and set(observed) ==
                {"bytes", "sha256", "line_count", "ends_with_newline", "max_bytes"},
                "original-observation-schema")
        pair(observed)
        require(0 < observed["bytes"] <= TRACE_LIMIT and
                type(observed["line_count"]) is int and observed["line_count"] > 0
                and type(observed["ends_with_newline"]) is bool
                and type(observed["max_bytes"]) is int and observed["max_bytes"] == TRACE_LIMIT,
                "original-observation-fields")
        require(same_json(failures.get(name), {**observed, "qualified": False})
                and same_json(run.get(alias), failures[name]), "original-failure-retention")
    return {"serial": {"identity": serial, "member_read": True,
                       "attempted_snapshot_matches": True, "failure_retention_matches": True,
                       "run_alias_matches": True, "original_qualified": False},
            "trace": {"declared_identity": snapshots["trace"], "member_read": False,
                      "declaration_aliases_agree": True, "bytes_independently_verified": False}}


def serial_segments(raw):
    """Pair Python splitlines segments with original LF-based byte lines.

    The original run_guest decodes the whole snapshot with errors=strict
    before validate_profile_run. Invalid UTF-8 rejects before marker analysis.
    A parser segment's hash covers UTF-8 bytes without its terminator.
    The physical-line hash covers the original bytes, including any LF/CR.
    Unicode separators can make several parser segments share one physical LF
    line; no stripping or prefix restriction is added to the source grammar.
    """
    require(type(raw) is bytes and len(raw) <= SERIAL_REVIEW_LIMIT, "serial-review-budget")
    physical = raw.split(b"\n")
    physical = [part + b"\n" for part in physical[:-1]] + ([physical[-1]] if physical[-1] else [])
    text = raw.decode("utf-8", errors="strict")
    lines, kept = text.splitlines(), text.splitlines(keepends=True)
    require(len(lines) == len(kept) <= SEGMENT_LIMIT, "splitlines-review-budget")
    segments, lf_line = [], 1
    for index, (line, terminated) in enumerate(zip(lines, kept), 1):
        require(1 <= lf_line <= len(physical), "parser-physical-line-map")
        segments.append((index, lf_line, line))
        lf_line += terminated.count("\n")
    return text, physical, segments


def analyze_serial(raw):
    text, physical, segments = serial_segments(raw)
    expected = expected_steps()
    records, source_rows = [], []
    first_immediate = None
    spans = {marker: {"count": 0, "first_lf_line": None, "last_lf_line": None}
             for marker in OTHER_MARKERS}
    counts = {"selected": 0, "fullmatch": 0, "malformed": 0,
              "actual_expected_mismatch": 0, "fail_literal": 0, "complete_name": 0,
              "multiple_marker_segments": 0, "noncanonical_integer_literals": 0}
    prefix_counts = {"bare": 0, "printk_timestamp": 0, "other_prefix": 0}
    for parser_line, lf_line, line in segments:
        for marker in OTHER_MARKERS:
            if marker in line:
                span = spans[marker]
                span["count"] += 1
                if span["first_lf_line"] is None:
                    span["first_lf_line"] = lf_line
                span["last_lf_line"] = lf_line
        if MARKER not in line:
            continue
        require(len(records) < SELECTED_RECORD_LIMIT, "legacy-marker-record-budget")
        require(len(line.encode("utf-8")) <= SELECTED_LINE_LIMIT, "legacy-marker-line-budget")
        prefix, tail = line.split(MARKER, 1)
        category = ("bare" if not prefix else "printk_timestamp" if
                    re.fullmatch(r"(?:<\d+>)?\[\s*\d+\.\d+\]\s*", prefix) else "other_prefix")
        prefix_counts[category] += 1
        row = {"record_index": len(records), "splitlines_line": parser_line, "lf_line": lf_line,
               "parser_segment": identity(line.encode("utf-8")),
               "physical_line": identity(physical[lf_line - 1]), "prefix_kind": category,
               "marker_occurrences": line.count(MARKER)}
        counts["selected"] += 1
        counts["multiple_marker_segments"] += row["marker_occurrences"] > 1
        counts["fail_literal"] += tail == "FAIL"
        match = re.fullmatch(r"step=([a-z0-9-]+) actual=(-?\d+) expected=(-?\d+)", tail)
        if match is None:
            row["status"] = "malformed"
            row["tail_identity"] = identity(tail.encode("utf-8"))
            row["exact_fail_literal"] = tail == "FAIL"
            counts["malformed"] += 1
            if first_immediate is None:
                message = ("malformed or failing guest marker; "
                           f"physical_line={lf_line} record_index={len(source_rows)} "
                           f"line={row['parser_segment']['bytes']}:{row['parser_segment']['sha256']} "
                           f"tail={row['tail_identity']['bytes']}:{row['tail_identity']['sha256']}")
                first_immediate = {"kind": "malformed", "record_index": len(records),
                                   "lf_line": lf_line, "message_identity": identity(message.encode("utf-8"))}
        else:
            name, actual_text, declared_text = match.groups()
            require(len(name) <= STEP_NAME_LIMIT and
                    max(len(actual_text), len(declared_text)) <= INTEGER_TEXT_LIMIT,
                    "legacy-marker-scalar-budget")
            actual, declared = int(actual_text), int(declared_text)
            canonical = actual_text == str(actual) and declared_text == str(declared)
            row.update(step=name, actual=actual, expected=declared,
                       canonical_integer_literals=canonical,
                       status="equal" if actual == declared else "actual-expected-mismatch")
            counts["fullmatch"] += 1
            counts["complete_name"] += name == "complete"
            counts["noncanonical_integer_literals"] += not canonical
            if actual != declared:
                counts["actual_expected_mismatch"] += 1
                if first_immediate is None:
                    message = f"guest failed at {name}: {actual_text} != {declared_text}"
                    first_immediate = {"kind": "actual-expected-mismatch", "record_index": len(records),
                                       "lf_line": lf_line, "message_identity": identity(message.encode("utf-8"))}
            elif first_immediate is None:
                source_rows.append((name, actual))
        records.append(row)

    comparison = []
    for index in range(max(len(expected), len(records))):
        if index >= len(records):
            comparison.append("missing-observed")
        elif index >= len(expected):
            comparison.append("extra-observed")
        elif records[index]["status"] != "equal":
            comparison.append(records[index]["status"])
        else:
            row, (name, value) = records[index], expected[index]
            fields = [field for field, differs in (
                ("name", row["step"] != name), ("value", row["actual"] != value)) if differs]
            comparison.append("+".join(fields) if fields else "equal")
    first_difference = next((index for index, status in enumerate(comparison) if status != "equal"), None)
    if BOOT_BANNER not in text:
        rejection = {"kind": "boot-banner-missing",
                     "message_identity": identity(
                         b"Linux boot banner not observed; marker-only logs are parser fixtures")}
    elif first_immediate is not None:
        rejection = first_immediate
    elif source_rows != expected:
        rejection = {"kind": "sequence-mismatch", "first_positional_difference": first_difference,
                     "message_identity": identity(SEQUENCE_ERROR.encode("ascii"))}
    elif re.search(r"Kernel panic|Oops:|BUG:|Internal error:", text):
        rejection = {"kind": "kernel-fault", "message_identity": identity(b"kernel fault present")}
    else:
        rejection = None

    anchor = None
    if first_difference is not None and records:
        anchor = records[min(first_difference, len(records) - 1)]["lf_line"]
    elif first_immediate is not None:
        anchor = first_immediate["lf_line"]
    context = []
    if anchor is not None:
        for number in range(max(1, anchor - 2), min(len(physical), anchor + 2) + 1):
            line = physical[number - 1].decode("utf-8", errors="strict")
            context.append({"lf_line": number, **identity(physical[number - 1]),
                            "legacy_record_indices": [row["record_index"] for row in records
                                                      if row["lf_line"] == number],
                            "known_marker_occurrences": {
                                marker: line.count(marker) for marker in (MARKER, *OTHER_MARKERS)
                                if marker in line},
                            "boot_banner_present": BOOT_BANNER in line,
                            "kernel_fault_literals": [literal for literal in
                                ("Kernel panic", "Oops:", "BUG:", "Internal error:") if literal in line]})
    return {"expected_count": len(expected), "expected": expected, "observed": records,
            "counts": counts, "prefix_counts": prefix_counts, "other_marker_spans": spans,
            "other_marker_span_unit": "splitlines segments, not transactions or qualifications",
            "comparison_by_record_index": comparison, "first_positional_difference": first_difference,
            "comparison_policy": "positional only; no inferred deletion, duplication or cause alignment",
            "source_first_rejection": rejection,
            "parsed_equal_prefix_before_immediate_rejection": len(source_rows),
            "source_parse_loop_reached": BOOT_BANNER in text,
            "sequence_check_reached": BOOT_BANNER in text and first_immediate is None,
            "sequence_equal": first_immediate is None and source_rows == expected,
            "kernel_fault_check_reached": BOOT_BANNER in text and first_immediate is None
                                         and source_rows == expected,
            "boot_banner_literal_present": BOOT_BANNER in text,
            "first_difference_lf_context": context,
            "original_serial_identity": observation_identity(raw),
            "physical_lines_include_terminators": True,
            "parser_segments_exclude_terminators_and_use_utf8_strict": True,
            "valid_utf8": True, "all_selected_records_reported": True,
            "guest_or_runtime_requalified": False, "loss_or_hardware_cause_proven": False}



def terminal_message(message):
    """Match a whole fixed message after only a bounded printk framing prefix."""
    prefix = re.match(r"(?:<[0-7]>)?(?:\[[ ]{0,12}[0-9]{1,10}\.[0-9]{1,9}\][ ]{0,4})?", message)
    message = message[prefix.end():]
    if message in TERMINAL_EXACT_MESSAGES:
        return TERMINAL_EXACT_MESSAGES[message], {}
    for event, pattern in TERMINAL_MESSAGE_FORMATS:
        if re.fullmatch(pattern, message):
            return event, {}
    dropped = re.fullmatch(r"\*\* ([0-9]{1,20}) printk messages dropped \*\*", message)
    if dropped is not None and int(dropped[1]) <= 2**64 - 1:
        return "printk_dropped_message", {"count": int(dropped[1])}
    geni = re.fullmatch(r"geni_i2c [0-9a-f]{1,16}\.i2c: ([ -~]{1,400})", message)
    if geni is not None:
        payload = geni[1]
        if payload in TERMINAL_GENI_MESSAGES:
            return TERMINAL_GENI_MESSAGES[payload], {}
        for event, pattern in TERMINAL_GENI_NUMERIC_FORMATS:
            matched = re.fullmatch(pattern, payload)
            if matched is not None and -(2**31) <= int(matched[1]) < 2**31:
                return event, {"code": int(matched[1])}
    return "unknown", {}


def terminal_serial_tail(raw, legacy):
    """Observe at most the final 128 physical LF lines after the last old marker.

    A non-LF-terminated final fragment is retained by identity but never matched.
    Unknown/oversized lines and an omitted earlier tail cannot exclude any issue.
    No bytes are read beyond the already authenticated serial member.
    """
    require(type(raw) is bytes and len(raw) <= SERIAL_REVIEW_LIMIT, "terminal-serial-budget")
    require(type(legacy) is dict and same_json(
        legacy.get("original_serial_identity"), observation_identity(raw)), "terminal-serial-identity")
    parts = raw.split(b"\n")
    physical = [part + b"\n" for part in parts[:-1]] + ([parts[-1]] if parts[-1] else [])
    observed = legacy.get("observed")
    require(type(observed) is list, "terminal-legacy-records")
    anchor = observed[-1].get("lf_line") if observed else None
    require(anchor is None or type(anchor) is int and 1 <= anchor <= len(physical),
            "terminal-legacy-anchor")
    after = anchor if anchor is not None else 0
    start = max(after, len(physical) - TERMINAL_TAIL_LINES)
    events = [*TERMINAL_EXACT_MESSAGES.values(),
              *(event for event, _ in TERMINAL_MESSAGE_FORMATS), "printk_dropped_message",
              *TERMINAL_GENI_MESSAGES.values(),
              *(event for event, _ in TERMINAL_GENI_NUMERIC_FORMATS), "unknown"]
    counts = dict.fromkeys(events, 0)
    rows, over_budget, incomplete, control = [], 0, 0, 0
    for number in range(start + 1, len(physical) + 1):
        line = physical[number - 1]
        event, numeric, status = "unknown", {}, "complete-unmatched-format"
        if len(line) > TERMINAL_LINE_BYTES:
            status = "line-byte-budget"
            over_budget += 1
        elif not line.endswith(b"\n"):
            status = "unterminated-final-fragment"
            incomplete += 1
        else:
            body = line[:-1]
            if body.endswith(b"\r"):
                body = body[:-1]
            if any(byte < 32 or byte >= 127 for byte in body):
                status = "non-ascii-or-control"
                control += 1
            else:
                event, numeric = terminal_message(body.decode("ascii"))
                if event != "unknown":
                    status = "matched-fixed-format"
        counts[event] += 1
        row = {"lf_line": number, **identity(line), "event": event, "status": status}
        if numeric:
            row["numeric"] = numeric
        rows.append(row)
    return {
        "schema": "tb371fc-native-mdss-terminal-serial-v1",
        "serial_identity": observation_identity(raw),
        "format_source_linux_commit": "85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e",
        "line_numbering": "physical LF lines; hashes include original CR/LF when present",
        "last_legacy_marker_lf_line": anchor,
        "window_first_lf_line": start + 1 if rows else None,
        "window_last_lf_line": len(physical) if rows else None,
        "available_lines_after_anchor": len(physical) - after,
        "omitted_earlier_lines_after_anchor": start - after,
        "all_post_anchor_lines_in_window": start == after,
        "line_limit": TERMINAL_TAIL_LINES, "line_bytes_limit": TERMINAL_LINE_BYTES,
        "selected_line_count": len(rows), "oversized_line_count": over_budget,
        "unterminated_fragment_count": incomplete, "non_ascii_or_control_line_count": control,
        "bounded_window_processed": over_budget == 0 and incomplete == 0,
        "counts": counts, "lines": rows,
        "raw_lines_emitted": False, "message_origin_authenticated": False,
        "formats_exhaustive": False, "absence_excludes_issue": False,
        "flush_completion_proven": False, "uart_delivery_complete_proven": False,
        "ioctl_return_observed": False, "protocol_write_return_observed": False,
        "qemu_exit_implies_guest_success": False,
        "hardware_or_transport_cause_proven": False, "guest_or_runtime_requalified": False}

def exception_symbol(payload):
    """Accept only a bounded %pS/%pSb symbol with relative offset and size.

    kallsyms' unresolved hexadecimal address form is deliberately excluded.
    Module/build-id suffixes are recognized only to discard them; neither
    symbol identity nor its correspondence to source is independently verified.
    """
    matched = re.fullmatch(
        r"([A-Za-z_][A-Za-z0-9_.$]{0,95})\+(0x[0-9a-f]{1,16})/(0x[0-9a-f]{1,16})"
        r"(?: \[[A-Za-z0-9_-]{1,64}(?: [0-9a-f]{40})?\])?", payload)
    if matched is None or re.fullmatch(r"[0-9A-Fa-f]+", matched[1]):
        return None
    offset, size = int(matched[2], 16), int(matched[3], 16)
    if not 0 <= offset <= size or size == 0:
        return None
    return {"symbol": matched[1], "relative_offset_hex": hex(offset),
            "symbol_size_hex": hex(size), "source_unverified": True}


def exception_serial_tail(raw, terminal):
    """Extract finite exception fields from the identical authenticated tail.

    A mem-abort field is accepted only in its contiguous fixed-header section.
    A stack frame is accepted only after Call trace: and before the first
    non-frame. Internal error's generic error code is never relabelled ESR.
    The old terminal classification and original serial bytes are not mutated.
    """
    require(type(raw) is bytes and len(raw) <= SERIAL_REVIEW_LIMIT, "exception-serial-budget")
    require(type(terminal) is dict and same_json(
        terminal.get("serial_identity"), observation_identity(raw)), "exception-serial-identity")
    parts = raw.split(b"\n")
    physical = [part + b"\n" for part in parts[:-1]] + ([parts[-1]] if parts[-1] else [])
    anchor = terminal.get("last_legacy_marker_lf_line")
    require(anchor is None or type(anchor) is int and 1 <= anchor <= len(physical),
            "exception-tail-anchor")
    start = max(anchor or 0, len(physical) - TERMINAL_TAIL_LINES)
    rows = terminal.get("lines")
    require(type(rows) is list and len(rows) == len(physical) - start
            and terminal.get("window_first_lf_line") == (start + 1 if rows else None)
            and terminal.get("window_last_lf_line") == (len(physical) if rows else None),
            "exception-same-tail-window")
    details, mem_groups, call_groups = [], [], []
    mem, call = None, None
    counts = {"matched_lines": 0, "unknown_lines": 0, "omitted_details": 0,
              "mem_abort_headers": 0, "call_trace_headers": 0,
              "omitted_mem_abort_groups": 0, "omitted_call_trace_groups": 0,
              "frame_candidates": 0, "omitted_frames": 0}

    def emit(row, kind, fields=None, group=None):
        if len(details) == EXCEPTION_DETAIL_LIMIT:
            counts["omitted_details"] += 1
            return False
        item = {"lf_line": row["lf_line"], "bytes": row["bytes"], "sha256": row["sha256"],
                "kind": kind}
        if fields:
            item["fields"] = fields
        if group is not None:
            item["group"] = group
        details.append(item)
        return True

    for number, row in enumerate(rows, start + 1):
        line = physical[number - 1]
        require(type(row) is dict and row.get("lf_line") == number
                and pair(row) == identity(line), "exception-tail-line-identity")
        if (len(line) > TERMINAL_LINE_BYTES or not line.endswith(b"\n")
                or row.get("status") in ("line-byte-budget", "unterminated-final-fragment",
                                         "non-ascii-or-control")):
            mem, call = None, None
            counts["unknown_lines"] += 1
            continue
        body = line[:-1]
        if body.endswith(b"\r"):
            body = body[:-1]
        if any(byte < 32 or byte >= 127 for byte in body):
            mem, call = None, None
            counts["unknown_lines"] += 1
            continue
        message = body.decode("ascii")
        # printk.c:1331-1367 appends exactly one prefix separator. Preserve the
        # additional spaces belonging to fault.c's fields and %pSb frame text.
        prefix = re.match(r"(?:<[0-7]>)?(?:\[[ ]{0,12}[0-9]{1,10}\.[0-9]{1,9}\] )?", message)
        message = message[prefix.end():]
        if message == "Mem abort info:":
            counts["mem_abort_headers"] += 1
            call = None
            if len(mem_groups) == EXCEPTION_GROUP_LIMIT:
                mem = None
                counts["omitted_mem_abort_groups"] += 1
            else:
                mem = {"group": len(mem_groups) + 1, "header_lf_line": number,
                       "observed_fields": {}, "duplicate_fields": [],
                       "data_abort_header_count": 0}
                mem_groups.append(mem)
                emit(row, "mem-abort-header", group=mem["group"])
            counts["matched_lines"] += 1
            continue
        if mem is not None:
            if message == "Data abort info:":
                mem["data_abort_header_count"] += 1
                emit(row, "data-abort-header", group=mem["group"])
                counts["matched_lines"] += 1
                continue
            accepted = False
            data = mem["data_abort_header_count"] != 0
            for is_data, kind, pattern, keys, bases, maxima in EXCEPTION_MEM_FORMATS:
                if data != is_data:
                    continue
                matched = re.fullmatch(pattern, message)
                if matched is None:
                    continue
                base_list = bases if type(bases) is tuple else (bases,) * len(keys)
                values = [int(matched[i + 1], base_list[i]) for i in range(len(keys))]
                if any(value > maximum for value, maximum in zip(values, maxima)):
                    break
                fields = {key: ("0x" + matched[i + 1] if key == "esr_hex" else values[i])
                          for i, key in enumerate(keys)}
                for key, value in fields.items():
                    if key in mem["observed_fields"]:
                        if key not in mem["duplicate_fields"]:
                            mem["duplicate_fields"].append(key)
                    else:
                        mem["observed_fields"][key] = value
                emit(row, kind, fields, mem["group"])
                counts["matched_lines"] += 1
                accepted = True
                break
            if accepted:
                continue
            if data and any(re.fullmatch(pattern, message) for pattern in EXCEPTION_DATA_IGNORED):
                counts["matched_lines"] += 1
                continue
            mem = None
        if message == "Call trace:":
            counts["call_trace_headers"] += 1
            if len(call_groups) == EXCEPTION_GROUP_LIMIT:
                call = None
                counts["omitted_call_trace_groups"] += 1
            else:
                call = {"group": len(call_groups) + 1, "header_lf_line": number,
                        "frames_emitted": 0, "frames_omitted": 0}
                call_groups.append(call)
                emit(row, "call-trace-header", group=call["group"])
            counts["matched_lines"] += 1
            continue
        if call is not None:
            symbol = exception_symbol(message[1:]) if message.startswith(" ") else None
            if symbol is not None:
                counts["frame_candidates"] += 1
                if counts["frame_candidates"] > EXCEPTION_FRAME_LIMIT:
                    counts["omitted_frames"] += 1
                    call["frames_omitted"] += 1
                elif emit(row, "call-trace-frame", symbol, call["group"]):
                    call["frames_emitted"] += 1
                counts["matched_lines"] += 1
                continue
            call = None
        location = re.fullmatch(r"(pc|lr) : (.+)", message)
        if location is not None:
            symbol = exception_symbol(location[2])
            if symbol is not None:
                emit(row, "symbolic-location", {"location": location[1], **symbol})
                counts["matched_lines"] += 1
                continue
        internal = re.fullmatch(
            r"Internal error: ([ -~]{1,384}): ([0-9a-f]{16}) \[#([1-9][0-9]{0,9})\]"
            r"(?: PREEMPT| PREEMPT_RT)? SMP", message)
        if internal is not None and int(internal[3]) <= 2**31 - 1:
            emit(row, "internal-error", {
                "reason_enum": EXCEPTION_REASONS.get(internal[1], "unknown"),
                "error_code_hex": "0x" + internal[2], "oops_number": int(internal[3]),
                "error_code_interpreted_as_esr": False})
            counts["matched_lines"] += 1
            continue
        panic = re.fullmatch(r"Kernel panic - not syncing: ([ -~]{1,400})", message)
        panic_end = re.fullmatch(r"---\[ end Kernel panic - not syncing: ([ -~]{1,400}) \]---", message)
        if panic is not None or panic_end is not None:
            text = (panic if panic is not None else panic_end)[1]
            fields = {"phase": "begin" if panic is not None else "end",
                      "cause_enum": EXCEPTION_PANICS.get(text, "unknown")}
            killed = re.fullmatch(r"Attempted to kill init! exitcode=0x([0-9a-f]{8})", text)
            fatal = re.fullmatch(r"([ -~]{1,128}): Fatal exception( in interrupt)?", text)
            if killed is not None:
                fields.update(cause_enum="attempted-to-kill-init", exitcode=int(killed[1], 16))
            elif fatal is not None:
                fields.update(cause_enum=("fatal-exception-in-interrupt" if fatal[2] else "fatal-exception"),
                              reason_enum=EXCEPTION_REASONS.get(fatal[1], "unknown"))
            else:
                limit = re.fullmatch(r"Oopsed too often \(kernel\.oops_limit is ([1-9][0-9]{0,9})\)", text)
                if limit is not None and int(limit[1]) <= 2**31 - 1:
                    fields["cause_enum"] = "oops-limit"
            emit(row, "panic-message", fields)
            counts["matched_lines"] += 1
            continue
        counts["unknown_lines"] += 1

    for group in mem_groups:
        fields = group["observed_fields"]
        required = ["esr_hex", "ec", "il_bits", "set", "fnv", "ea", "s1ptw", "fsc"]
        derived = {}
        if "esr_hex" in fields:
            esr = int(fields["esr_hex"], 16)
            derived = {"ec": (esr >> 26) & 63, "il_bits": 32 if esr & (1 << 25) else 16,
                       "set": (esr >> 11) & 3, "fnv": (esr >> 10) & 1,
                       "ea": (esr >> 9) & 1, "s1ptw": (esr >> 7) & 1, "fsc": esr & 63}
            if derived["ec"] in (0x24, 0x25):
                derived.update(cm=(esr >> 8) & 1, wnr=(esr >> 6) & 1)
                required += ["cm", "wnr"]
        missing = [key for key in required if key not in fields]
        mismatches = [key for key, value in derived.items() if key in fields and fields[key] != value]
        data_headers = group["data_abort_header_count"]
        header_conflict = (data_headers > 1 or bool(data_headers)
                           != (derived.get("ec") in (0x24, 0x25)))
        known = (not missing and not mismatches and not group["duplicate_fields"]
                 and not header_conflict and not counts["omitted_details"])
        group.update(status="fixed-fields-consistent" if known else "unknown",
                     missing_fields=missing, esr_derived_fields=derived,
                     esr_field_mismatches=mismatches, data_header_conflict=header_conflict,
                     observed_ec_enum=EXCEPTION_EC.get(fields.get("ec"), "unknown"),
                     independently_authenticated=False)
    limited = any(counts[key] for key in (
        "omitted_details", "omitted_frames", "omitted_mem_abort_groups", "omitted_call_trace_groups"))
    return {
        "schema": "tb371fc-native-mdss-exception-details-v1",
        "serial_identity": observation_identity(raw),
        "format_source_linux_commit": terminal["format_source_linux_commit"],
        "line_numbering": terminal["line_numbering"],
        "window_first_lf_line": terminal["window_first_lf_line"],
        "window_last_lf_line": terminal["window_last_lf_line"],
        "all_post_anchor_lines_in_window": terminal["all_post_anchor_lines_in_window"],
        "omitted_earlier_lines_after_anchor": terminal["omitted_earlier_lines_after_anchor"],
        "line_limit": TERMINAL_TAIL_LINES, "line_bytes_limit": TERMINAL_LINE_BYTES,
        "detail_limit": EXCEPTION_DETAIL_LIMIT, "section_group_limit": EXCEPTION_GROUP_LIMIT,
        "stack_frame_limit": EXCEPTION_FRAME_LIMIT,
        "counts": counts, "details": details, "mem_abort_sections": mem_groups,
        "call_trace_groups": call_groups, "limits_exceeded": limited,
        "bounded_window_processed": terminal["bounded_window_processed"] and not limited,
        "internal_error_code_is_esr": False, "symbols_source_verified": False,
        "absolute_addresses_registers_comm_paths_or_raw_text_emitted": False,
        "module_names_or_build_ids_emitted": False, "call_stack_complete_proven": False,
        "message_origin_authenticated": False, "formats_exhaustive": False,
        "absence_excludes_issue": False, "hardware_or_transport_cause_proven": False,
        "guest_or_runtime_requalified": False}

def original_l3_rejection(run, legacy):
    """Preserve the source's later rejection after independently comparing 184 rows.

    This inspects the already retained error declaration, not the trace bytes or
    the intervening profile validators. Only typed finite fields are emitted;
    the complete original message remains bound by its bytes/SHA256.
    """
    require(legacy.get("source_first_rejection") is None
            and legacy.get("sequence_equal") is True
            and legacy.get("kernel_fault_check_reached") is True
            and legacy.get("expected_count") == len(expected_steps())
            and len(legacy.get("observed", [])) == len(expected_steps())
            and legacy.get("comparison_by_record_index") == ["equal"] * len(expected_steps()),
            "original-legacy184-not-complete")
    message = run.get("error")
    require(type(message) is str and message.isascii()
            and 0 < len(message) <= 4096 and message.startswith(L3_FAILURE_PREFIX),
            "original-l3-error-prefix-or-budget")
    raw = message.encode("ascii")
    diagnostic_raw = raw[len(L3_FAILURE_PREFIX):]
    diagnostic = object_json(diagnostic_raw)
    require(diagnostic.get("schema") == L3_FAILURE_SCHEMA
            and all(diagnostic.get(key) is False for key in
                    ("qualified", "sync_floor_cause_proven", "effective_l3_clock_verified")),
            "original-l3-schema-or-scope")
    limits = {"seq": 5, "expected_l3_index": 3, "l3_write_count": 65536,
              "l3_mismatching_write_count": 65536}
    require(all(type(diagnostic.get(key)) is int and 0 <= diagnostic[key] <= limit
                for key, limit in limits.items()), "original-l3-numeric-declaration")
    counts = diagnostic.get("l3_index_counts")
    require(type(counts) is list and len(counts) == 4
            and all(type(value) is int and 0 <= value <= 65536 for value in counts),
            "original-l3-count-declaration")
    writes = diagnostic["l3_write_count"]
    mismatches = diagnostic["l3_mismatching_write_count"]
    require(sum(counts) == writes
            and mismatches == writes - counts[diagnostic["expected_l3_index"]]
            and ((writes == 0 and diagnostic.get("reason") == "no_l3_write")
                 or (writes > 0 and mismatches > 0
                     and diagnostic.get("reason") == "unexpected_l3_index")),
            "original-l3-declaration-consistency")
    snapshots = run.get("observation_snapshot_identities")
    require(type(snapshots) is dict and type(snapshots.get("trace")) is dict
            and same_json(diagnostic.get("trace"), snapshots["trace"])
            and type(diagnostic.get("trace_file_limit_bytes")) is int
            and diagnostic["trace_file_limit_bytes"] == TRACE_LIMIT
            and type(diagnostic.get("diagnostic_message_max_bytes")) is int
            and diagnostic["diagnostic_message_max_bytes"] == 4096,
            "original-l3-trace-declaration")
    return {
        "prefix": L3_FAILURE_PREFIX, "identity": identity(raw),
        "diagnostic_json_identity": identity(diagnostic_raw),
        "declared_fields": {key: diagnostic[key] for key in
                            ("schema", "reason", *limits, "l3_index_counts", "qualified",
                             "sync_floor_cause_proven", "effective_l3_clock_verified")},
        "trace_declared_identity": snapshots["trace"],
        "trace_declaration_matches_original_observation": True,
        "full_message_emitted": False, "trace_member_read": False,
        "l3_rejection_recomputed_from_trace": False,
        "intervening_profile_acceptance_recomputed": False,
        "original_runtime_requalified": False}


def review_members(archive, report):
    raw_members = {name: member(archive, name, pin["bytes"])
                   for name, pin in MEMBER_PINS.items()}
    for name, raw in raw_members.items():
        require(identity(raw) == MEMBER_PINS[name], "fixed-original-member-identity")
    report["members_read"] = {PREFIX + name: identity(raw) for name, raw in raw_members.items()}
    run, launch = (object_json(raw_members[name]) for name in ("guest/run.json", "guest/launch.json"))
    report["stage"] = "original-record-bindings"
    require(all(record.get("profile") == PROFILE and record.get("guest_checks_completed") is False
                and record.get("host_hardware_forwarding") is False for record in (run, launch)),
            "original-incomplete-runtime-records")
    for record in (run, launch):
        require(record.get("qemu_source_commit") == QEMU_COMMIT and record.get("qemu_source_tree") == QEMU_TREE
                and pair(record.get("qemu")) == QEMU_PIN, "original-qemu-cohort")
        require(type(record.get("pdc_trace_file_limit_bytes")) is int
                and record["pdc_trace_file_limit_bytes"] == TRACE_LIMIT, "original-trace-budget")
    native = run.get("native_mdss_configuration")
    require(type(native) is dict and native.get("schema") == "tb371fc-native-mdss-v1"
            and native.get("module_profile") == "usb-qce-hash-bwmon-msm28-v1"
            and type(native.get("module_count")) is int and native["module_count"] == 28
            and type(native.get("outer_qemu_timeout_seconds")) is int
            and native["outer_qemu_timeout_seconds"] == 600
            and same_json(launch.get("native_mdss_configuration"), native),
            "original-mdss-configuration")
    report["original_flags"] = {"launch": finite_flags(launch), "run": finite_flags(run)}
    report["original_independent_child_flags"] = {
        name: ({"present": True, "flags": finite_flags(run[name]),
                "qualification_recomputed_by_reader": False}
               if type(run.get(name)) is dict else {"present": False})
        for name in ("ufs_reference", "usb_reference", "qce_native_hash", "bwmon_native", "mdss_native")}
    report["original_limits"] = {
        "outer_qemu_timeout_seconds": 600, "trace_file_limit_bytes": TRACE_LIMIT,
        "descriptor_binding": original_fd_binding(launch, run)}
    report["original_configuration"] = {
        "module_profile": native["module_profile"], "module_count": 28,
        "launch_and_run_mdss_configuration_agree": True,
        "mdss_configuration_json_identity": identity(json.dumps(
            native, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")),
        "qemu_source_commit": QEMU_COMMIT, "qemu_source_tree": QEMU_TREE,
        "qemu_declared_identity": QEMU_PIN, "qemu_elf_read": False}
    report["stage"] = "observation-identities"
    report["observations"] = original_observations(run, raw_members["guest/serial.log"])
    report["stage"] = "legacy184-strict-utf8-and-data-comparison"
    analysis = analyze_serial(raw_members["guest/serial.log"])
    report["legacy184"] = analysis
    report["stage"] = "complete-legacy184-and-original-later-l3-rejection"
    report["original_error"] = original_l3_rejection(run, analysis)
    report["legacy184_independently_compared_complete"] = True
    report["original_later_failure_preserved"] = True
    report["terminal_serial"] = terminal_serial_tail(raw_members["guest/serial.log"], analysis)
    report["exception_details"] = exception_serial_tail(raw_members["guest/serial.log"], report["terminal_serial"])
    report["later_profile_or_l3_validators_called"] = False


def bounded_report(report):
    raw = (json.dumps(report, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False) + "\n").encode("ascii")
    if len(raw) <= REPORT_LIMIT:
        return raw, False
    reduced = {"schema": SCHEMA, "diagnostic_completed": False,
               "original_runtime_requalified": False, "guest_rerun_performed": False,
               "raw_log_emitted": False, "payload_execution_performed": False,
               "error": {"label": "finite-report-budget"},
               "unemitted_report_identity": identity(raw)}
    return (json.dumps(reduced, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii"), True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("archive", "run-metadata", "job-metadata", "artifact-metadata",
                 "consumer-source", "output"):
        parser.add_argument("--" + flag, type=Path, required=True)
    args = parser.parse_args()
    report = {"schema": SCHEMA, "diagnostic_completed": False, "stage": "reader-environment",
              "original_source_passed": False, "original_runtime_requalified": False,
              "guest_rerun_performed": False, "payload_execution_performed": False,
              "consumer_imported_or_executed": False, "raw_log_emitted": False,
              "cpu_l3_qualified": False, "complete_board_qualified": False,
              "physical_hardware_tested": False, "hardware_or_transport_cause_proven": False,
              "trace_disk_kernel_modules_or_qemu_elf_read": False,
              "cms_or_depmod_reverification_performed": False,
              "reader_workflow_commit": os.environ.get("GITHUB_SHA"),
              "reader_workflow_run": os.environ.get("GITHUB_RUN_ID"),
              "started_utc": datetime.now(timezone.utc).isoformat()}
    retained, status = {}, 1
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
                ("consumer_source", args.consumer_source, 2 * MIB),
                ("run_api", args.run_metadata, 2 * MIB),
                ("job_api", args.job_metadata, 2 * MIB),
                ("artifact_api", args.artifact_metadata, 2 * MIB)):
            retained[name] = (path, maximum, file_snapshot(path, maximum))
        report["stage"] = "official-source-metadata"
        run, job, artifact = (object_json(retained[name][2][0])
                              for name in ("run_api", "job_api", "artifact_api"))
        report["source"] = api_binding(run, artifact, job)
        report["stage"] = "fixed-consumer-text"
        report["consumer_source"] = consumer_source_binding(
            retained["consumer_source"][2][0], retained["reader_source"][2][0])
        report["stage"] = "fixed-archive"
        retained["archive"] = (args.archive, ZIP_PIN["bytes"], file_snapshot(args.archive, ZIP_PIN["bytes"]))
        archive, archive_summary = open_archive(retained["archive"][2][0])
        with archive:
            report["archive"] = {**ZIP_PIN, **archive_summary}
            review_members(archive, report)
        report["stage"] = "retention"
        for path, maximum, captured in retained.values():
            require(file_snapshot(path, maximum) == captured, "retained-input-changed")
        report["retained_inputs"] = {name: identity(captured[0])
                                    for name, (_, _, captured) in retained.items()}
        report["all_read_inputs_original_inode_metadata_and_bytes_unchanged"] = True
        report["diagnostic_completed"] = True
        report["stage"] = "complete-data-review"
        status = 0
    except Exception as error:
        report["diagnostic_completed"] = False
        report["error"] = {"type": type(error).__name__}
        if type(error) is ValueError and re.fullmatch(r"[a-z0-9-]{1,96}", str(error)):
            report["error"]["label"] = str(error)
    report["completed_utc"] = datetime.now(timezone.utc).isoformat()
    raw, over_budget = bounded_report(report)
    if over_budget:
        status = 1
    args.output.mkdir(parents=True, exist_ok=False)
    with (args.output / "review.json").open("xb") as stream:
        stream.write(raw)
    print(raw.decode("ascii"), end="")
    return status


if __name__ == "__main__":
    raise SystemExit(main())
