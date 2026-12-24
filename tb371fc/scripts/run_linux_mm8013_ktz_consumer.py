#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Run the pinned Linux consumer against this job's already-built QEMU.

The Linux repository owns build, guarded launch and device acceptance.
Only a bounded summary is public; raw outputs stay outside artifact roots.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
# Bumped to TB371FC-6.12 main merge 5d2f805b3626 (PR #176), whose
# mm8013_ktz_consumer.py MODEL_ONLY_SHA matches the re-pinned model_only.py
# content hash dfe2e10471321617973ddd72a8cca11263a7b317918a53f410dfaecf89d334aa.
LINUX_COMMIT = "5d2f805b3626a087134653933cccaa15a1803833"
SINGLE_ADC5_PROFILE = "mm8013-ktz-pdc-llcc-adc5-events-v1"
MULTI_ADC5_PROFILE = "mm8013-ktz-pdc-llcc-adc5-multi-events-v1"
LINUX_PROFILE = MULTI_ADC5_PROFILE
BUILD_SELECTOR = "--adc5-multi-events"
MODEL_ONLY_SHA = "dfe2e10471321617973ddd72a8cca11263a7b317918a53f410dfaecf89d334aa"
LINUX_REPOSITORY = "https://github.com/cyjin-yl/TB371FC-6.12.git"
VERSION = "6.12.114"
TAR_SHA = "7a8589912bd7a8adb07fed074283652cf482a35facef8954554654f0154b4af3"
CONSUMER_DIR = "scripts/research/system-kernel/research7-rpmh-clock"
EVIDENCE_DIR = "docs/research/2026-12-09/evidence"
PAYLOADS = {
    "round17-Image.xz": "4d1281dacf3b56cbe27083d65422bf4a42bd13548733e5d6014f7b7bca3a8ede",
    "round17-initramfs.cpio.gz": "5c4bafc9819e858aa0df468dc5aef65c425247f0ba78774e9bd4f5c54d7ca270",
    "round17-modules.tsv": "1f0fc946ea73b01561607a1efdf9adf324f1c28594585797e1ec3c2c092f6c96",
}
# The pinned consumer passes earlycon=qcom_geni. That console writes to SE4 of
# QUP wrapper 1 without holding the wrapper's AHB clocks. I2C on the same
# wrapper turns those clocks off when it goes idle, until the real console
# takes its own reference. A message printed in between is an access to a
# gated bus: the model aborts it and the kernel panics without any output.
# The real console prints the whole kernel log when it registers.
EARLY_CONSOLE = '"console=ttyMSM0,115200 earlycon=qcom_geni,0xa90000 keep_bootcon rdinit=/init '
REAL_CONSOLE = '"console=ttyMSM0,115200 keep_bootcon rdinit=/init '
SPARSE_PATHS = [
    f"/{CONSUMER_DIR}/mm8013_ktz_consumer.py",
    f"/{CONSUMER_DIR}/mm8013_ktz_consumer_init.c",
    f"/{CONSUMER_DIR}/round17-build-dtb.sh",
    "/scripts/research/build/qualify_dt_profiles.py",
    "/mainline-port/arch/arm64/boot/dts/qcom/sm8250-lenovo-tb371fc*.dts",
    *[f"/{EVIDENCE_DIR}/{name}" for name in PAYLOADS],
]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def integer_tuple(record, fields):
    """Read numeric receipt fields without Python's bool/int equality aliasing."""
    receipt_object(record, "numeric receipt")
    require(all(type(record.get(field)) is int for field in fields),
            "numeric receipt fields must be integers: " + ", ".join(fields))
    return tuple(record[field] for field in fields)


def receipt_object(value, name):
    require(isinstance(value, dict), name + " must be a JSON object")
    return value


def receipt_objects(value, name):
    require(isinstance(value, list) and all(isinstance(item, dict) for item in value),
            name + " must be a JSON array of objects")
    return value


def same_json(left, right):
    """Compare retained JSON without treating bool, int and float as aliases."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(same_json(left[key], right[key]) for key in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(same_json(a, b) for a, b in zip(left, right))
    return left == right


def identity(path):
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return {"sha256": digest, "bytes": path.stat().st_size}


def observation(path):
    """Recheck the retained bounded receipt, without trusting a path's metadata."""
    maximum = 64 * 1024 * 1024
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        require(stat.S_ISREG(before.st_mode) and 0 < before.st_size < maximum,
                "retained observation must be a bounded, nonempty regular file")
        raw = stream.read(maximum + 1)
        after = os.fstat(stream.fileno())
    fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
    require(all(getattr(before, k) == getattr(after, k) for k in fields)
            and len(raw) == after.st_size and len(raw) < maximum,
            "retained observation changed while being read")
    return raw, {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw),
                 "line_count": raw.count(b"\n") + int(not raw.endswith(b"\n")),
                 "ends_with_newline": raw.endswith(b"\n"), "max_bytes": maximum}


DIAGNOSTIC_WINDOW_BYTES = 1024 * 1024
DIAGNOSTIC_LINE_BYTES = 1024


def diagnostic_tail_lines(raw):
    """Select complete lines from a bounded tail; positions refer to the whole file."""
    require(type(raw) is bytes and len(raw) < 64 * 1024 * 1024,
            "diagnostic input must be bounded bytes")
    start = max(0, len(raw) - DIAGNOSTIC_WINDOW_BYTES)
    if start and raw[start - 1:start] != b"\n":
        end = raw.find(b"\n", start)
        start = len(raw) if end < 0 else end + 1
    first = raw.count(b"\n", 0, start) + 1
    lines = raw[start:].split(b"\n")[:-1]
    info = {"diagnostic_only": True, "raw_text_published": False,
            "tail_max_bytes": DIAGNOSTIC_WINDOW_BYTES, "start_byte": start,
            "first_complete_line": first if lines else None,
            "complete_lines": len(lines),
            "partial_final_line": bool(raw) and not raw.endswith(b"\n"),
            "overlong_lines_ignored": sum(len(line) > DIAGNOSTIC_LINE_BYTES for line in lines)}
    return info, ((number, line.rstrip(b"\r"))
                  for number, line in enumerate(lines, first)
                  if len(line) <= DIAGNOSTIC_LINE_BYTES)


def boot_message_diagnostic(raw):
    """Report fixed message labels, not boot acceptance or a timeout cause."""
    result, lines = diagnostic_tail_lines(raw)
    prefixes = (
        ("linux_banner", b"Linux version "),
        ("physical_cpu_entry", b"Booting Linux on physical CPU "),
        ("memory_summary", b"Memory: "),
        ("secondary_cpus_start", b"smp: Bringing up secondary CPUs "),
        ("secondary_cpus_message", b"smp: Brought up "),
        ("devtmpfs_message", b"devtmpfs: initialized"),
        ("root_mount_message", b"VFS: Mounted root "),
        ("init_memory_release", b"Freeing unused kernel memory:"),
        ("unused_clocks_message", b"clk: Disabling unused clocks"),
        ("crng_message", b"random: crng init done"),
        ("initcall_entry", b"calling  "),
        ("initcall_message", b"initcall "),
        ("kernel_panic_message", b"Kernel panic - not syncing:"),
        ("internal_error_message", b"Internal error:"),
        ("kernel_fault_message", b"Unable to handle kernel "),
        ("soft_lockup_message", b"watchdog: BUG: soft lockup"),
        ("rcu_info_message", b"rcu: INFO:"),
    )
    messages = {}
    result.update(messages=messages, last_recognized=None)
    for number, line in lines:
        body = re.sub(rb"^\[[ \t]*[0-9]{1,10}(?:\.[0-9]{1,9})?\][ \t]*", b"", line)
        label = next((name for name, prefix in prefixes if body.startswith(prefix)), None)
        if re.fullmatch(rb"Run /(?:init|sbin/init|etc/init|bin/init|bin/sh) as init process", body):
            label = "init_process_attempt"
        if label is not None:
            row = messages.setdefault(label, {"count": 0, "first_line": number, "last_line": number})
            row["count"] += 1
            row["last_line"] = number
            result["last_recognized"] = {"label": label, "line": number}
    return result


def mmio_progress_diagnostic(raw):
    """Summarize existing SoC trace positions; omit access values and host pointers.

    memory_region_ops_* logs absolute guest addresses. Writes are traced before
    the callback, so these records do not establish completion or success.
    Region names are hashed, never copied as arbitrary text.
    """
    result, lines = diagnostic_tail_lines(raw)
    pattern = re.compile(
        rb"memory_region_ops_(read|write) cpu (-?[0-9]{1,2}) "
        rb"mr (?:0x[0-9a-f]{1,16}|\(nil\)) addr 0x([0-9a-f]{1,16}) "
        rb"value 0x[0-9a-f]{1,16} size ([0-9]{1,2}) name '([^'\r\n]{0,128})'")
    result.update(format_records=0, soc_records=0, omitted_numeric_records=0, tail=[])
    for number, line in lines:
        match = pattern.fullmatch(line)
        if match is None:
            continue
        operation, cpu, address, size, name = match.groups()
        cpu, address, size = int(cpu), int(address, 16), int(size)
        result["format_records"] += 1
        if not (-1 <= cpu <= 7 and 0 <= address < 0x40000000 and size in (1, 2, 4, 8)):
            result["omitted_numeric_records"] += 1
            continue
        result["soc_records"] += 1
        result["tail"].append({"line": number, "operation": operation.decode("ascii"),
                               "cpu": cpu, "guest_address": "0x%08x" % address, "size": size,
                               "region_sha256": hashlib.sha256(name).hexdigest()})
        del result["tail"][:-8]
    return result


def rejected_snapshot_diagnostic(observed, serial_raw):
    """Describe only the pinned parser's rejected snapshot schema, never its text.

    Positions and payload hashing follow Linux 919c5b67 adc5_multi_record_error:
    str.splitlines selects marker records; only LF advances physical_line.
    The original parser snapshot must match before a later retained read is used.
    This is a diagnostic, not a second parser or an acceptance result.
    """
    unavailable = {"diagnostic_only": True, "raw_text_published": False,
                   "status": "unavailable"}
    error = observed.get("error")
    match = re.fullmatch(
        r"malformed or failing multi ADC5 record; stage=top-level "
        r"physical_line=([1-9][0-9]{0,7}) record_index=([0-9]{1,4}) "
        r"bytes=([0-9]{1,4}) sha256=([0-9a-f]{64}) kind=snapshot",
        error if isinstance(error, str) and len(error) <= 240 else "")
    snapshots = observed.get("observation_snapshot_identities")
    serial = snapshots.get("serial") if isinstance(snapshots, dict) else None
    if (match is None or type(serial_raw) is not bytes
            or not 0 < len(serial_raw) < 64 * 1024 * 1024
            or not isinstance(serial, dict) or type(serial.get("bytes")) is not int
            or serial["bytes"] != len(serial_raw)
            or serial.get("sha256") != hashlib.sha256(serial_raw).hexdigest()):
        return unavailable
    physical_line, record_index, size = map(int, match.groups()[:3])
    if record_index >= 1024 or not 0 < size <= 4096:
        return unavailable
    try:
        text = serial_raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return unavailable
    marker = "TB371FC_ADC5_MULTI_EVENTS_V1 "
    line_number, selected, payload = 1, 0, None
    for source_line in text.splitlines(keepends=True):
        if marker.rstrip() in source_line:
            if selected == record_index:
                line = source_line.splitlines()[0]
                if line_number != physical_line or marker not in line:
                    return unavailable
                payload = line.split(marker, 1)[1]
                break
            selected += 1
        line_number += source_line.count("\n")
    if (payload is None or len(payload) > 1024
            or not (payload == "record=snapshot" or payload.startswith("record=snapshot "))):
        return unavailable
    raw_payload = payload.encode("utf-8")
    if len(raw_payload) != size or hashlib.sha256(raw_payload).hexdigest() != match[4]:
        return unavailable
    tokens = payload.split()
    if not tokens or len(tokens) > 32:
        return unavailable
    names = ("id", "phase", "sample", "start_ns", "end_ns", "cpus", "endpoints")
    values = {name: [] for name in names}
    order, unknown = [], 0
    for token in tokens[1:]:
        name, separator, value = token.partition("=")
        if separator and name in values:
            values[name].append(value)
            order.append(name)
        else:
            unknown += 1
    fields = {}
    limits = {"id": 1023, "sample": 1023, "start_ns": 0x7fffffffffffffff,
              "end_ns": 0x7fffffffffffffff, "cpus": 8, "endpoints": 3}
    phases = ("baseline", "baseline-quiet", "conversion-after", "final-quiet")
    for name in names:
        items = values[name]
        row = {"present": bool(items), "count": len(items),
               "type": "missing" if not items else "duplicate" if len(items) > 1 else "other"}
        if len(items) == 1:
            value = items[0]
            if name == "phase" and value in phases:
                row.update(type="enum", value=value)
            elif name != "phase" and re.fullmatch(r"[0-9]{1,19}", value):
                number = int(value)
                row["type"] = "uint" if number <= limits[name] else "out_of_range"
                if number <= limits[name]:
                    row["value"] = number
        fields[name] = row
    return {**unavailable, "status": "available", "serial_snapshot_verified": True,
            "physical_line": physical_line, "record_index": record_index,
            "payload_identity": {"bytes": size, "sha256": match[4]},
            "canonical_spacing": payload == " ".join(tokens),
            "ascii_only": payload.isascii(), "unknown_tokens": unknown,
            "field_order": order, "field_order_expected": order == list(names),
            "fields": fields}


def consumer_diagnostic(observed, serial_raw=None):
    """Publish bounded failure labels, never raw output or an acceptance result."""
    require(isinstance(observed, dict), "guest run diagnostic must be a JSON object")
    diagnostic = {"qualified": False,
                  "guest_checks_completed_observed": observed.get("guest_checks_completed") is True}
    error = observed.get("error")
    if isinstance(error, str):
        diagnostic["consumer_error"] = consumer_error_label(error)
    if (isinstance(error, str)
            and error.startswith("malformed or failing multi ADC5 record;")
            and error.endswith(" kind=snapshot")):
        diagnostic["rejected_record"] = rejected_snapshot_diagnostic(observed, serial_raw)
    for name in ("qemu_exit_code", "checks"):
        value = observed.get(name)
        if type(value) is int and -1024 <= value <= 4096:
            diagnostic[name] = value
    if serial_raw is not None:
        diagnostic["boot_progress"] = boot_message_diagnostic(serial_raw)
        diagnostic["failed_domains"] = []
        diagnostic["last_checks"] = {}
        diagnostic["adc5_errors"] = []
        prefixes = {"TB371FC_MM8013_KTZ_V1": "mm8013_ktz",
                    "TB371FC_PDC_LEGACY_V1": "pdc",
                    "TB371FC_LLCC_REFERENCE_V1": "llcc",
                    "TB371FC_ADC5_EVENTS_V1": "adc5",
                    "TB371FC_ADC5_MULTI_EVENTS_V1": "adc5_multi"}
        for line in serial_raw.decode("utf-8", errors="replace").splitlines():
            prefix, _, tail = line.partition(" ")
            domain = prefixes.get(prefix)
            if domain is None:
                continue
            if tail == "FAIL" and domain not in diagnostic["failed_domains"]:
                diagnostic["failed_domains"].append(domain)
            check = re.fullmatch(r"step=([a-z0-9-]{1,64}) actual=(-?\d{1,19}) expected=(-?\d{1,19})", tail)
            if check:
                step, actual, expected = check.groups()
                diagnostic["last_checks"][domain] = {
                    "step": step, "actual": int(actual), "expected": int(expected)}
            error_row = re.fullmatch(r"record=error step=([a-z0-9-]{1,64}) code=(-?\d{1,19})", tail)
            if domain in ("adc5", "adc5_multi") and error_row and len(diagnostic["adc5_errors"]) < 8:
                step, code = error_row.groups()
                diagnostic["adc5_errors"].append({"domain": domain, "step": step, "code": int(code)})
    return diagnostic


QUALIFIED_RECEIPTS = (
    "inputs/build.json", "guest/launch.json", "guest/run.json",
    "guest/serial.log", "guest/pdc-mmio.log", "qemu-artifact-contract.json",
)
DIAGNOSTIC_LOGS = ("git-fetch.log", "git-checkout.log", "consumer-build.log", "consumer-run.log")

# The only inner-failure categories that may be named publicly. A run.json
# error can carry private paths, pointers or command lines, so anything that
# is not one of these exact builtin exception names keeps the generic label.
KNOWN_EXCEPTION_CATEGORIES = frozenset((
    "OSError", "IOError", "FileNotFoundError", "PermissionError",
    "FileExistsError", "IsADirectoryError", "NotADirectoryError",
    "ValueError", "TypeError", "KeyError", "IndexError", "AttributeError",
    "RuntimeError", "NotImplementedError", "ArithmeticError", "LookupError",
    "MemoryError", "RecursionError", "SubprocessError", "UnicodeError",
))


def consumer_error_label(error):
    """Map an inner failure to a fixed public label, never the raw text.

    The inner run.json error can carry private paths, pointers or command
    lines, so only its category is published.
    """
    if not isinstance(error, str) or not error.strip():
        return "inner consumer failure reported"
    # Only a recognized builtin exception category name is published; any
    # other leading word, path or sentence keeps the fixed generic label.
    category = error.split(":", 1)[0].strip() if ":" in error else ""
    if category in KNOWN_EXCEPTION_CATEGORIES:
        return "inner consumer " + category
    return "inner consumer failure reported"


def receipt_error_label(exc, label):
    """Publish a fixed category label, never the exception message.

    OSError text names a private path and ValueError can quote file
    contents; only the exception category plus the receipt role is published.
    """
    category = "OSError" if isinstance(exc, OSError) else "ValueError"
    return f"{category}: {label} diagnostic unavailable"


def final_receipts(work, qualified, passed):
    """Close a successful handoff against its actually retained raw evidence."""
    hashes, errors = {}, {}
    if passed and set(qualified) != set(QUALIFIED_RECEIPTS):
        errors["qualification"] = "the successful handoff lacks its complete named receipt snapshots"
    for name in (*QUALIFIED_RECEIPTS, *DIAGNOSTIC_LOGS):
        try:
            if name in qualified:
                _, actual = observation(work / name)
                # Verify the qualified identity before publishing any hash, so
                # a failed check cannot release an unqualified digest.
                require(same_json(actual, qualified[name]),
                        "retained receipt changed after its qualified snapshot")
                hashes[name] = {key: actual[key] for key in ("sha256", "bytes")}
            elif (work / name).is_file():
                # Unqualified diagnostics can exist after an earlier failure.
                hashes[name] = identity(work / name)
        except (OSError, ValueError) as exc:
            role = name.replace("/", "-")
            for suffix in (".json", ".log"):
                role = role.removesuffix(suffix)
            errors[name] = receipt_error_label(exc, role)
    return hashes, errors, passed and not errors



def command(argv, log, *, timeout=180):
    with log.open("x") as stream:
        process = subprocess.Popen([str(x) for x in argv], stdout=stream,
                                   stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                   env=dict(os.environ, GIT_TERMINAL_PROMPT="0"),
                                   start_new_session=True)
        try:
            code = process.wait(timeout=timeout)
        except BaseException:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            finally:
                # The leader may exit while same-group descendants ignore TERM.
                # Always signal the original group before considering it reaped.
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=5)
            raise
    require(code == 0, f"{log.stem} exited {code}")


def git_head(repo):
    return subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"],
                                   text=True, stderr=subprocess.DEVNULL, timeout=30).strip()


def qemu_contract(record, work):
    """Bind this CI executable to the fixed guard selected by this wrapper."""
    require(record["model_only_guard"]["sha256"] == MODEL_ONLY_SHA,
            "pinned Linux consumer requires the selected canonical guard")
    contract = {
        "schema": "tb371fc-qemu-artifact-contract-v1",
        "repository": "cyjin-yl/qemu-tb371fc",
        "source_commit": record["qemu_source_commit"],
        "source_tree": record["qemu_source_tree"],
        "qemu_sha256": record["qemu_before"]["sha256"],
        "qemu_bytes": record["qemu_before"]["bytes"],
        "board_sha256": record["qemu_board_source"]["sha256"],
        "model_only_sha256": MODEL_ONLY_SHA,
    }
    path = work / "qemu-artifact-contract.json"
    with path.open("x") as stream:
        stream.write(json.dumps(contract, indent=2) + "\n")
    return path, {**identity(path), "contract": contract}


def fetch_linux(work):
    repo = work / "linux-consumer"
    command(["git", "init", "--quiet", repo], work / "git-init.log")
    command(["git", "-C", repo, "config", "core.sparseCheckout", "true"],
            work / "git-sparse.log")
    (repo / ".git/info/sparse-checkout").write_text("\n".join(SPARSE_PATHS) + "\n")
    command(["git", "-C", repo, "remote", "add", "origin", LINUX_REPOSITORY],
            work / "git-origin.log")
    command(["git", "-C", repo, "fetch", "--depth=1", "--filter=blob:none",
             "--no-tags", "origin", LINUX_COMMIT], work / "git-fetch.log")
    command(["git", "-C", repo, "checkout", "--detach", "FETCH_HEAD"],
            work / "git-checkout.log")
    require(git_head(repo) == LINUX_COMMIT, "Linux checkout is not the pinned commit")
    drop_early_console(repo / CONSUMER_DIR / "mm8013_ktz_consumer.py")
    return repo


def drop_early_console(consumer):
    """Remove only the clock-unsafe early console from the pinned launcher."""
    text = consumer.read_text()
    require(text.count("earlycon=") == 1 and text.count(EARLY_CONSOLE) == 1,
            "pinned consumer early console argument differs")
    consumer.write_text(text.replace(EARLY_CONSOLE, REAL_CONSOLE))


def upstream_source(clean_linux):
    """Reuse the exact source/tar already qualified by build_smoke_kernel.sh."""
    source = clean_linux / "source" / f"linux-{VERSION}"
    tarball = clean_linux / "downloads" / f"linux-{VERSION}.tar.xz"
    tar_id = identity(tarball)
    require(tar_id["sha256"] == TAR_SHA, "clean-linux tarball version/hash differs")
    require((source / ".tb371fc-source-tar-sha256").read_text().strip() == TAR_SHA,
            "clean-linux extraction receipt differs")
    build = json.loads((clean_linux / "artifacts/build.json").read_text())
    require(build.get("build_completed") is True and build.get("source_version") == VERSION
            and build.get("source_tar_sha256") == TAR_SHA
            and build.get("patches_applied_by_script") == [],
            "completed unpatched 6.12.114 clean-linux prerequisite required")
    fields = dict(re.findall(r"^(VERSION|PATCHLEVEL|SUBLEVEL)\s*=\s*(\d+)\s*$",
                             (source / "Makefile").read_text(), re.MULTILINE))
    require(".".join(fields.get(k, "") for k in ("VERSION", "PATCHLEVEL", "SUBLEVEL")) == VERSION,
            "clean-linux source Makefile version differs")
    return source, tar_id


def build_consumer(repo, source, work):
    payloads = {name: identity(repo / EVIDENCE_DIR / name) for name in PAYLOADS}
    require(all(payloads[name]["sha256"] == expected for name, expected in PAYLOADS.items()),
            "sealed R17 payload or module manifest differs")
    dtc = shutil.which("dtc")
    require(dtc is not None and shutil.which("aarch64-linux-gnu-gcc") is not None,
            "board job compiler/dtc dependencies missing")
    consumer = repo / CONSUMER_DIR / "mm8013_ktz_consumer.py"
    artifacts = work / "inputs"
    # The pinned builder verifies all 15 module bytes, retains every non-init
    # cpio entry and verifies the exact explicit reference DT profile.
    command([sys.executable, "-B", consumer, "build", "--linux-source", source,
             "--dtc", dtc, "--output", artifacts, BUILD_SELECTOR],
            work / "consumer-build.log", timeout=300)
    build = json.loads((artifacts / "build.json").read_text())
    require(build.get("build_completed") is True and build.get("profile") == LINUX_PROFILE
            and build.get("kernel_rebuilt") is False and build.get("modules_rebuilt") is False
            and build.get("inputs", {}).get("modules_preserved") == 15,
            "sealed-kernel/module consumer build contract differs")
    return consumer, artifacts, build, payloads


def accept_single_adc5(run):
    adc = receipt_object(run["adc5_events"], "single ADC5 observations")
    event = receipt_object(run["adc5_event_trace"], "single ADC5 trace")
    require(integer_tuple(adc, ("checks", "hwirq", "reference_apid"))
            == (10, 0x03100012, 18)
            and type(adc.get("linux_virq")) is int and 0 < adc["linux_virq"] <= 0x7fffffff
            and len(adc.get("metadata", {})) == 10
            and adc.get("driver") == "qcom-spmi-adc5" and adc.get("irq_chip") == "pmic_arb"
            and adc.get("irq_action") == "pm-adc5",
            "ADC5 dynamic IIO/IRQ identity observations differ")
    require(len(adc.get("irq_snapshots", [])) == 23
            and integer_tuple(adc, ("quiet_snapshot_count_each", "quiet_minimum_interval_ns"))
            == (10, 100000000),
            "ADC5 bounded baseline/final quiet observations missing")
    conversions = adc.get("conversions", [])
    delivery = event.get("conversions", [])
    require([integer_tuple(c, ("sequence", "channel", "value", "irq_delta"))
             for c in conversions] == [(0, 0, 0, 1), (1, 1, 1250021, 1)]
            and [integer_tuple(c, ("sequence", "channel", "reference_code",
                                   "processed_integer", "status1_poll_transactions"))
                 for c in delivery] == [(0, 0, 0, 0, 0), (1, 1, 0x4b43, 1250021, 0)],
            "ADC5 requires two distinct reference conversions with one child IRQ each and no STATUS1 poll")
    require(integer_tuple(event, ("reference_apid", "reference_ppid")) == (18, 0x31)
            and event.get("spmi_pdc_gic_reference_delivery_observed") is True
            and event.get("polling_fallback_accepted") is False
            and adc.get("spmi_irq_delivery_requires_same_run_trace") is True,
            "ADC5 SPMI/PDC/GIC delivery evidence missing")
    for record, names in ((adc, ("physical_samples_obtained", "permanent_quiescence_proven")),
                          (event, ("physical_adc_accuracy_or_latency_verified", "permanent_irq_quiescence_proven"))):
        require(all(record.get(k) is False for k in names), "ADC5 reference scope changed")
    return event


def accept_multi_adc5(run):
    """Check the independent cross-repository three-endpoint receipt contract.

    The pinned Linux validator owns raw event parsing. This handoff additionally
    requires each endpoint and its six separate child/peer/GIC associations;
    equal values and aggregate shared-parent counts are insufficient.
    """
    require("adc5_events" not in run and "adc5_event_trace" not in run,
            "multi ADC5 receipt must not also qualify the old two-conversion run")
    adc = receipt_object(run["adc5_multi_events"], "multi ADC5 observations")
    event = receipt_object(run["adc5_multi_event_trace"], "multi ADC5 trace")
    expected = ((0, 18, 0x03100012), (2, 16, 0x23100010), (4, 19, 0x43100013))
    endpoints = receipt_objects(adc.get("endpoints"), "multi ADC5 endpoints")
    require(integer_tuple(adc, ("checks", "metadata_records")) == (30, 30)
            and [integer_tuple(e, ("sid", "reference_apid", "hwirq"))
                 for e in endpoints] == list(expected),
            "three distinct ADC5 endpoint identities are required")
    virqs, devices, parents = [], [], []
    for endpoint, (sid, apid, hwirq) in zip(endpoints, expected):
        virq = endpoint.get("linux_virq")
        metadata = receipt_object(endpoint.get("metadata"), "multi ADC5 endpoint metadata")
        require(type(virq) is int and 0 < virq <= 0x7fffffff
                and endpoint.get("driver") == "qcom-spmi-adc5"
                and endpoint.get("irq_chip") == "pmic_arb" and endpoint.get("irq_action") == "pm-adc5"
                and endpoint.get("of_node") == f"/soc@0/spmi@c440000/pmic@{sid}/adc@3100"
                and len(metadata) == 10
                and integer_tuple(endpoint, ("total_irq_delta",)) == (2,),
                "multi ADC5 dynamic identity or per-endpoint IRQ total differs")
        device, parent = endpoint.get("iio_device_path"), endpoint.get("parent_device_path")
        require(isinstance(device, str) and isinstance(parent, str)
                and device.startswith("/sys/devices/") and parent.startswith("/sys/devices/")
                and device.startswith(parent + "/")
                and re.fullmatch(r"iio:device[0-9]+", device.rsplit("/", 1)[-1]) is not None,
                "multi ADC5 discovered device/parent paths differ")
        virqs.append(virq)
        devices.append(device)
        parents.append(parent)
    require(len(set(virqs)) == len(set(devices)) == len(set(parents)) == 3,
            "multi ADC5 endpoints must not alias one IIO device, parent or child IRQ")
    cpus = adc.get("cpu_ids")
    require(isinstance(cpus, list) and 1 <= len(cpus) <= 8
            and all(type(cpu) is int and 0 <= cpu < 8 for cpu in cpus)
            and cpus == sorted(set(cpus)), "multi ADC5 CPU identity set differs")
    cpu_keys = {str(cpu) for cpu in cpus}
    require(len(receipt_objects(adc.get("irq_snapshots"), "multi ADC5 IRQ snapshots")) == 27
            and integer_tuple(adc, ("quiet_snapshot_count_each", "quiet_minimum_interval_ns"))
            == (10, 100000000),
            "multi ADC5 requires its 27 shared three-child snapshots and quiet windows")
    conversions = receipt_objects(adc.get("conversions"), "multi ADC5 conversions")
    delivery = receipt_objects(event.get("conversions"), "multi ADC5 trace conversions")
    sequence = [(2 * index + channel, sid, channel, apid, 0 if channel == 0 else 1250021)
                for index, (sid, apid, _) in enumerate(expected) for channel in (0, 1)]
    require([integer_tuple(c, ("sequence", "sid", "channel", "reference_apid", "value"))
             for c in conversions] == sequence,
            "multi ADC5 must report exactly the six selected endpoint/channel requests")
    require([integer_tuple(c, ("sequence", "sid", "channel", "reference_apid", "processed_integer"))
             for c in delivery] == sequence,
            "multi ADC5 trace requests must match the six serial endpoint/channel observations")
    cycles, last_cycle_end = set(), 0
    trace_lines = receipt_object(event.get("trace"), "multi ADC5 trace identity").get("line_count")
    require(type(trace_lines) is int and trace_lines > 0,
            "multi ADC5 trace must declare a finite positive line count")
    for observed, trace, (_, sid, channel, apid, _) in zip(conversions, delivery, sequence):
        delta, peers = observed.get("irq_delta_by_cpu"), observed.get("peer_irq_delta_by_sid")
        require(integer_tuple(observed, ("irq_delta",)) == (1,) and isinstance(delta, dict)
                and set(delta) == cpu_keys and all(type(n) is int and n >= 0 for n in delta.values())
                and sum(delta.values()) == 1, "each multi ADC5 request needs its own child IRQ delta")
        require(isinstance(peers, dict) and set(peers) == {str(s) for s, _, _ in expected if s != sid}
                and all(isinstance(vector, dict) and set(vector) == cpu_keys
                        and all(type(n) is int and n == 0 for n in vector.values())
                        for vector in peers.values()), "multi ADC5 peer IRQ vectors must remain unchanged")
        require(integer_tuple(trace, ("reference_ppid", "reference_code", "status1_poll_transactions"))
                == ((sid << 8) | 0x31, 0 if channel == 0 else 0x4b43, 0),
                "multi ADC5 APID/PPID data and no-polling contract differs")
        gic = receipt_object(trace.get("gic"), "selected ADC5 GIC lifecycle")
        cpu, cycle_id = gic.get("cpu"), gic.get("id")
        iar, eoir, end = gic.get("iar_line"), gic.get("eoir_line"), gic.get("end_line")
        require(type(cycle_id) is int and cycle_id >= 0 and cycle_id not in cycles
                and type(cpu) is int and cpu in cpus and delta[str(cpu)] == 1
                and type(gic.get("mode")) is int and gic["mode"] == 1
                and all(type(n) is int for n in (iar, eoir, end))
                and last_cycle_end < iar < eoir < end < trace_lines
                and integer_tuple(gic, ("dir_line",)) == (end,),
                "multi ADC5 requires six distinct ordered mode1 cycles on each actual IRQ CPU")
        cycles.add(cycle_id)
        last_cycle_end = end
    total, other = event.get("gic513_lifecycles_total"), event.get("other_gic513_lifecycles")
    require(integer_tuple(event, ("selected_gic513_lifecycles", "selected_eoimode",
                                  "selected_status1_poll_transactions")) == (6, 1, 0)
            and event.get("polling_contract_scope") == "six selected reference conversions"
            and type(total) is int and type(other) is int and other >= 0 and total == 6 + other,
            "shared-parent totals must account for, not replace, the six selected cycles")
    accept_multi_cycle_classes(event, delivery, trace_lines)
    require([integer_tuple(e, ("sid", "reference_apid"))
             for e in receipt_objects(event.get("endpoints"), "multi ADC5 trace endpoints")]
            == [(sid, apid) for sid, apid, _ in expected],
            "multi ADC5 trace endpoint inventory differs")
    require(event.get("spmi_pdc_gic_reference_delivery_observed") is True
            and event.get("polling_fallback_accepted") is False
            and adc.get("spmi_irq_delivery_requires_same_run_trace") is True,
            "multi ADC5 same-run SPMI/PDC/GIC delivery evidence missing")
    for record, names in ((adc, ("physical_samples_obtained", "permanent_quiescence_proven")),
                          (event, ("physical_adc_accuracy_or_latency_verified", "permanent_irq_quiescence_proven"))):
        require(all(record.get(k) is False for k in names), "multi ADC5 reference scope changed")
    return event


def accept_multi_cycle_classes(event, delivery, trace_lines):
    """Reconcile every parent lifecycle with its producer-owned classification."""
    total, other, non_selected, unrelated = integer_tuple(event, (
        "gic513_lifecycles_total", "other_gic513_lifecycles",
        "non_selected_adc5_gic513_lifecycles", "unrelated_gic513_lifecycles"))
    require(total <= 4096 and all(0 <= count < trace_lines for count in (total, other, non_selected, unrelated))
            and total == 6 + non_selected + unrelated and other == non_selected + unrelated,
            "shared-parent lifecycle partitions do not reconcile")
    classes = receipt_objects(event.get("gic513_cycle_classification"), "GIC lifecycle classifications")
    require(len(classes) == total, "GIC lifecycle classification inventory differs")
    owners = {item["gic"]["id"]: (
        "selected-reference", {"sid": item["sid"], "reference_apid": item["reference_apid"],
                               "channel": item["channel"], "selected": True}, item["gic"])
        for item in delivery}
    observations = receipt_objects(event.get("non_selected_adc5_conversions"), "non-selected ADC5 observations")
    polled, owned_other = 0, 0
    for item in observations:
        sid, apid, channel, polls = integer_tuple(item, (
            "sid", "reference_apid", "channel", "status1_poll_transactions"))
        require({0: 18, 2: 16, 4: 19}.get(sid) == apid and 2 <= channel <= 255
                and 0 <= polls < trace_lines and item.get("qualified_as_selected_reference") is False
                and "gic" in item, "non-selected ADC5 observation identity or scope differs")
        polled += polls
        if item["gic"] is None:
            require(polls > 0, "non-selected completion needs an IRQ lifecycle or observed polling")
            continue
        gic = receipt_object(item["gic"], "non-selected ADC5 GIC lifecycle")
        cycle_id, = integer_tuple(gic, ("id",))
        require(cycle_id not in owners, "two ADC5 observations claim one parent lifecycle")
        owners[cycle_id] = ("non-selected-adc5", {"sid": sid, "reference_apid": apid,
                                               "channel": channel, "selected": False}, gic)
        owned_other += 1
    # Every single observation already stays below the trace budget; the
    # aggregate must stay below it too, and still reconcile with the
    # non-selected count and the declared transaction total.
    require(owned_other == non_selected and polled < trace_lines
            and integer_tuple(event, ("non_selected_status1_poll_transactions",))
            == (polled,), "non-selected ADC5 lifecycle/poll accounting differs")
    fields = ("id", "cpu", "affinity", "mode", "iar_line", "eoir_line", "dir_line", "end_line")
    counts = {"selected-reference": 0, "non-selected-adc5": 0, "other-parent-cycle": 0}
    # The producer's active set is per CPU: only lifecycles sharing one CPU must
    # be ordered against each other. Unrelated cycles on another CPU may overlap
    # a selected cycle, while each CPU still keeps its own identity/order proof.
    last_ends = {}
    for index, item in enumerate(classes):
        require(set(item) == set(fields) | {"classification", "adc5_owner"},
                "GIC lifecycle classification fields differ")
        cycle_id, cpu, affinity, mode, iar, eoir, end = integer_tuple(item, (
            "id", "cpu", "affinity", "mode", "iar_line", "eoir_line", "end_line"))
        require(cycle_id == index and 0 <= cpu < 8 and affinity == (cpu << 8) and mode in (0, 1)
                and last_ends.get(cpu, 0) < iar < eoir <= end < trace_lines,
                "classified parent lifecycle identity, CPU or ordering differs")
        require((mode == 0 and item["dir_line"] is None and end == eoir)
                or (mode == 1 and type(item["dir_line"]) is int and item["dir_line"] == end and eoir < end),
                "classified parent lifecycle completion differs")
        kind = item["classification"]
        require(isinstance(kind, str) and kind in counts, "unknown parent lifecycle classification")
        if cycle_id in owners:
            expected_kind, owner, gic = owners[cycle_id]
            require(mode == 1 and kind == expected_kind and same_json(item["adc5_owner"], owner)
                    and same_json({field: item[field] for field in fields}, gic),
                    "classified ADC5 owner/cycle differs from its conversion")
        else:
            require(kind == "other-parent-cycle" and item["adc5_owner"] is None,
                    "unclaimed lifecycle must be explicitly unrelated to ADC5")
        counts[kind] += 1
        last_ends[cpu] = end
    require(set(owners) <= set(range(total)) and counts == {
        "selected-reference": 6, "non-selected-adc5": non_selected, "other-parent-cycle": unrelated},
        "detailed parent lifecycle counts or ADC5 ownership differ")


def adc5_summary(run):
    multi = LINUX_PROFILE == MULTI_ADC5_PROFILE
    record = {
        "adc5_checks": 30 if multi else 10,
        "adc5_metadata_observations": 30 if multi else 10,
        "adc5_reference_conversions": 6 if multi else 2,
        "adc5_child_irq_deltas": [1] * (6 if multi else 2),
        "adc5_baseline_and_final_quiet_snapshots_each": 10,
        "adc5_baseline_and_final_quiet_minimum_ns": 100000000,
        "adc5_physical_samples_obtained": False,
        "adc5_permanent_quiescence_proven": False,
    }
    if multi:
        adc, event = run["adc5_multi_events"], run["adc5_multi_event_trace"]
        record.update(adc5_endpoint_sids=[0, 2, 4], adc5_reference_apids=[18, 16, 19],
                      adc5_selected_status1_poll_transactions=0,
                      adc5_endpoint_total_irq_deltas=[e["total_irq_delta"] for e in adc["endpoints"]],
                      adc5_shared_vector_snapshots=27, adc5_peer_irq_vectors_unchanged=True,
                      adc5_selected_mode1_cycles=6,
                      adc5_shared_gic513_lifecycles_total=event["gic513_lifecycles_total"],
                      adc5_other_gic513_lifecycles=event["other_gic513_lifecycles"])
    else:
        record["adc5_status1_poll_transactions"] = 0
    return record


LAUNCH_SHARED_FIELDS = (
    "profile", "host_hardware_forwarding", "qemu", "qemu_source_commit", "qemu_source_tree",
    "qemu_artifact_contract", "qemu_board_source", "model_only_guard", "argv", "guard_validated_argv",
    "artifacts", "launch_artifacts", "launch_fds", "qemu_fd", "launch_binding", "dt_contract",
    "pdc_trace_file_limit_bytes", "pdc_model_source", "llcc_model_source", "llcc_window_source",
    "adc5_event_sources",
    # Sealed-memfd execution identity added by the pinned Linux merge: descriptor
    # paths, retained memfd seals, the inherited descriptor list and the guard
    # path role. run.json repeats every one of them unchanged after execution.
    "launch_descriptors", "launch_seals", "qemu_descriptor", "qemu_seals", "pass_fds",
    "guard_path_role", "build_inputs",
)
LAUNCH_INITIAL_FLAGS = ("guest_checks_completed", "guest_kernel_boot_observed", "guest_pid1_observed")


def accept_launch(launch, run, build):
    """Bind the fixed producer's prelaunch document to the accepted run.

    launch.json precedes subprocess execution: its three guest flags are false,
    and qemu_launch_attempted is not yet present. FD argv and retained-path argv
    intentionally differ; each must match the same-named field in run.json.
    Sealed-memfd descriptor and seal identities are shared fields as well: the
    post-execution record repeats them verbatim.
    """
    receipt_object(launch, "consumer launch receipt")
    require(set(launch) == set(LAUNCH_SHARED_FIELDS) | set(LAUNCH_INITIAL_FLAGS)
            and all(launch.get(name) is False for name in LAUNCH_INITIAL_FLAGS),
            "consumer launch is not the fixed pre-execution receipt")
    require(all(name in run and same_json(launch[name], run[name]) for name in LAUNCH_SHARED_FIELDS),
            "consumer launch/run immutable identities differ")
    for name in ("qemu", "qemu_artifact_contract", "qemu_board_source", "model_only_guard", "artifacts",
                 "launch_artifacts", "launch_fds", "launch_descriptors", "launch_seals",
                 "build_inputs", "dt_contract", "pdc_model_source", "llcc_model_source",
                 "llcc_window_source", "adc5_event_sources"):
        receipt_object(launch[name], "launch " + name)
    for name in ("profile", "qemu_source_commit", "qemu_source_tree", "launch_binding",
                 "guard_path_role", "qemu_descriptor"):
        require(isinstance(launch[name], str) and launch[name], "launch string identity differs: " + name)
    for name in ("argv", "guard_validated_argv"):
        require(isinstance(launch[name], list) and launch[name]
                and all(isinstance(value, str) and value for value in launch[name]),
                "launch command must be a nonempty array of strings")
        require(not any("earlycon" in value for value in launch[name]),
                "the early console must not run on clocks that another driver gates")
    require(launch["host_hardware_forwarding"] is False
            and type(launch["qemu_fd"]) is int and launch["qemu_fd"] >= 0
            and type(launch["pdc_trace_file_limit_bytes"]) is int and launch["pdc_trace_file_limit_bytes"] > 0,
            "launch execution/trace boundary differs")
    names = {"Image", "initramfs.cpio.gz", "consumer.dtb", "round17-baseline.dtb"}
    require(set(launch["launch_artifacts"]) == set(launch["launch_fds"]) == names
            and all(name in build["artifacts"] and same_json(value, build["artifacts"][name])
                    for name, value in launch["launch_artifacts"].items()),
            "launch artifacts differ from the qualified build")
    fds = list(launch["launch_fds"].values())
    require(all(type(fd) is int and fd >= 0 for fd in fds)
            and len(set(fds)) == len(names) and launch["qemu_fd"] not in fds,
            "launch descriptors must name distinct retained inputs and executable")
    require(set(launch["launch_descriptors"]) == names
            and len(set(launch["launch_descriptors"].values())) == len(names)
            and launch["qemu_descriptor"] not in launch["launch_descriptors"].values(),
            "launch descriptor paths must name distinct retained inputs and executable")
    # The pinned Round 17 consumer inherits the retained pdc-mmio.log trace
    # descriptor for every PDC profile in addition to the executable and the
    # four artifact descriptors, so pass_fds carries exactly one descriptor
    # beyond the retained execution set: the retained trace descriptor.
    retained = {launch["qemu_fd"], *fds}
    extra_trace = set(launch["pass_fds"]) - retained
    require(type(launch["pass_fds"]) is list
            and all(type(fd) is int and fd >= 0 for fd in launch["pass_fds"])
            and len(extra_trace) == 1,
            "pass_fds must carry exactly the retained execution descriptors plus the retained trace descriptor")
    seals = [*launch["launch_seals"].values(), launch["qemu_seals"]]
    require(all(type(values) is list and values
                and all(type(value) is str and value for value in values)
                and values == seals[0] for values in seals),
            "retained execution seals differ across descriptors")
    require(same_json(launch["build_inputs"], build["inputs"]),
            "launch build inputs differ from the qualified build")


def accept_run(run, build, before, work, contract, *, launch):
    require(isinstance(run, dict), "consumer run receipt must be a JSON object")
    receipt_object(build, "consumer input-build receipt")
    receipt_object(build.get("artifacts"), "consumer input-build artifacts")
    required_true = ("guest_checks_completed", "guest_kernel_boot_observed",
                     "guest_pid1_observed", "qemu_binary_unchanged", "qemu_launch_attempted")
    require(all(run.get(k) is True for k in required_true)
            and integer_tuple(run, ("checks", "observations", "metadata_request_checks",
                                    "qemu_exit_code")) == (184, 159, 25, 0)
            and same_json(run.get("qemu"), before)
            and same_json(run.get("artifacts"), build["artifacts"]),
            "pinned consumer did not complete 184 checks with this QEMU/input set")
    require(run.get("profile") == build.get("profile") == LINUX_PROFILE,
            "the completed guest is not the selected composite profile")
    require(same_json(run.get("qemu_artifact_contract"), contract)
            and run.get("qemu_source_commit") == contract["contract"]["source_commit"]
            and run.get("qemu_source_tree") == contract["contract"]["source_tree"],
            "consumer did not use this exact CI artifact contract")
    accept_launch(launch, run, build)
    _, serial_identity = observation(work / "guest/serial.log")
    require(same_json(run.get("serial"), serial_identity), "serial receipt differs")
    dt = run["dt_contract"]
    require(integer_tuple(dt, ("hyp_timer_ppi",)) == (12,)
            and dt.get("fsa4480_probe_isolated") is False,
            "FSA-enabled stock-declared PPI12 consumer required")
    for name in ("mm8013_samples_injected", "mm8013_power_supply_bound", "physical_hardware_tested",
                 "gpio54_settle_time_measured", "reset_or_suspend_verified", "panel_optical_output_verified",
                 "host_hardware_forwarding"):
        require(run.get(name) is False, "consumer scope changed: " + name)
    require(dt.get("typec_qualified") is False and dt.get("default_board_profile_qualified") is False,
            "consumer scope must not become full-board/Type-C acceptance")
    require(run.get("pdc_ram_shim_retained") is False and dt.get("pdc_ram_shim_retained") is False,
            "composite consumer must use the PDC device instead of its former RAM shim")
    require(integer_tuple(run, ("pdc_link_checks", "pdc_metadata_checks",
                                "llcc_metadata_observations", "llcc_completion_markers"))
            == (4, 1, 4, 1),
            "PDC/LLCC observations must be separate from the original 184 checks")
    pdc = receipt_object(run["pdc_mmio"], "PDC observations")
    llcc = receipt_object(run["llcc_mmio"], "LLCC observations")
    require(integer_tuple(pdc, ("pdc_mmio_events", "pdc_initial_disable_pins",
                                "pdc_reference_version")) == (281, 138, 0x20000)
            and pdc.get("pdc_model_initialization_observed") is True
            and pdc.get("spmi_pdc_configuration_observed") is True,
            "PDC mainline initialization/configuration evidence missing")
    configured_sids = llcc.get("configured_sids")
    require(isinstance(configured_sids, list)
            and all(type(sid) is int for sid in configured_sids)
            and configured_sids == [1, 2, 6, 10, 11, 12, 13, 15, 16, 17, 22, 23, 24, 28, 30, 31]
            and integer_tuple(llcc, ("final_programmed_cad", "final_programmed_pcb"))
            == (0, 0x51c39806),
            "LLCC mainline configuration evidence differs")
    activations = receipt_objects(llcc.get("activations"), "LLCC activations")
    require([integer_tuple(a, ("sid", "final_observed_status")) for a in activations]
            == [(1, 1), (13, 1), (31, 1)]
            and all(type(a.get("status_reads")) is int and a["status_reads"] >= 1
                    for a in activations), "LLCC actual active-status reads missing")
    require(type(llcc.get("llcc_mmio_events")) is int
            and llcc["llcc_mmio_events"] == 84 + sum(a["status_reads"] for a in activations),
            "LLCC complete event accounting differs")
    for name in ("hardware_version_known", "physical_bank_count_measured",
                 "shutdown_state_readback_performed", "cache_data_or_coherency_verified",
                 "edac_irq_or_perf_verified", "wrsc_access_observed"):
        require(llcc.get(name) is False, "LLCC scope changed: " + name)
    require(run.get("llcc_edac_driver_bound") is False
            and integer_tuple(llcc, ("reference_bank_count", "reference_hw_info",
                                     "later_llcc_mmio_events")) == (4, 0, 0),
            "LLCC reference/unknown-state boundary changed")
    require(LINUX_PROFILE in (SINGLE_ADC5_PROFILE, MULTI_ADC5_PROFILE),
            "unsupported pinned ADC5 consumer profile")
    event = (accept_multi_adc5(run) if LINUX_PROFILE == MULTI_ADC5_PROFILE
             else accept_single_adc5(run))
    trace = run["pdc_trace_artifact"]
    require(all(same_json(domain.get("trace"), trace) for domain in (pdc, llcc, event)),
            "component checks did not consume the same full trace identity")
    raw_trace, trace_identity = observation(work / "guest/pdc-mmio.log")
    require(same_json(trace, trace_identity),
            "qualified MMIO trace differs from its retained raw artifact")
    require(run.get("observation_artifacts_verified_unchanged") is True
            and same_json(run.get("observation_snapshot_identities"),
                          {"serial": serial_identity, "trace": trace_identity})
            and "failure_observation_artifacts" not in run,
            "qualified domains must share the verified immutable observation snapshots")
    lines = raw_trace.decode("utf-8", errors="strict").splitlines()
    shutdown = "qemu_system_shutdown_request reason=6"
    require(trace.get("ends_with_newline") is True
            and all(integer_tuple(domain, ("guest_shutdown_trace_line",)) == (trace["line_count"],)
                    for domain in (pdc, llcc, event))
            and [line for line in lines if "qemu_system_shutdown_request" in line] == [shutdown]
            and lines[-1] == shutdown,
            "composite trace must end at the same normal guest shutdown")
    return {"guest/serial.log": serial_identity, "guest/pdc-mmio.log": trace_identity}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--clean-linux", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--summary", type=Path, required=True)
    args = parser.parse_args()
    runtime = Path(os.environ["RUNNER_TEMP"]).resolve()
    work, summary, qemu = args.work.resolve(), args.summary.resolve(), args.qemu.resolve()
    require(work.is_relative_to(runtime) and summary.is_relative_to(runtime)
            and not work.is_relative_to(ROOT) and not summary.is_relative_to(ROOT),
            "outputs must stay in RUNNER_TEMP outside the source repository")
    require(not work.exists() and not summary.exists(), "new work/summary paths required")
    require(not work.is_relative_to(summary.parent)
            and not work.is_relative_to((args.clean_linux / "artifacts").resolve())
            and not summary.is_relative_to(work), "raw work must be outside uploaded artifact roots")
    work.mkdir(mode=0o700, parents=True)
    summary.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    record = {"schema": "tb371fc-linux-reference-consumer-ci-v2", "passed": False,
              "linux_repository": LINUX_REPOSITORY, "linux_commit": LINUX_COMMIT,
              "expected_profile": LINUX_PROFILE,
              "expected_checks": 184, "checks": 0,
              "qemu_launch_attempted": False, "guest_kernel_boot_observed": False,
              "guest_pid1_observed": False, "raw_logs_published": False,
              "kernel_rebuilt": False, "modules_rebuilt": False}
    phase = "qemu-build-identity"
    accepted_snapshots = None
    qualified_receipts = {}
    try:
        record["qemu_source_commit"] = git_head(ROOT)
        record["qemu_source_tree"] = subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD^{tree}"], text=True, timeout=30).strip()
        record["qemu_before"] = identity(qemu)
        expected = (summary.parent / "qemu.sha256").read_text().split()[0]
        require(record["qemu_before"]["sha256"] == expected, "QEMU differs from board build receipt")
        require((summary.parent / "source-commit.txt").read_text().strip() == record["qemu_source_commit"],
                "QEMU source differs from board build receipt")
        record["model_only_guard"] = identity(ROOT / "tb371fc/scripts/model_only.py")
        record["qemu_board_source"] = identity(ROOT / "hw/arm/lenovo-tb371fc.c")
        contract_path, record["qemu_artifact_contract"] = qemu_contract(record, work)
        _, contract_receipt = observation(contract_path)
        require(all(contract_receipt[key] == record["qemu_artifact_contract"][key]
                    for key in ("sha256", "bytes")), "artifact contract changed before consumption")
        qualified_receipts["qemu-artifact-contract.json"] = contract_receipt
        phase = "reuse-clean-linux-6.12.114"
        source, record["upstream_tar"] = upstream_source(args.clean_linux.resolve())
        phase = "fetch-pinned-linux-consumer"
        repo = fetch_linux(work)
        record["removed_kernel_argument"] = "earlycon=qcom_geni,0xa90000"
        phase = "build-consumer-inputs"
        consumer, artifacts, build, record["sealed_inputs"] = build_consumer(repo, source, work)
        build_raw, build_receipt = observation(artifacts / "build.json")
        require(same_json(json.loads(build_raw), build),
                "input-build receipt changed before consumption")
        qualified_receipts["inputs/build.json"] = build_receipt
        record["consumer_sources"] = {"script": identity(consumer),
                                      "init": build["inputs"]["init_source"],
                                      "dts": build["inputs"]["dts_source"]}
        record["inputs"] = build["artifacts"]
        record["signed_modules_preserved"] = build["inputs"]["modules_preserved"]
        phase = "run-composite-consumer-checks"
        command([sys.executable, "-B", consumer, "run", "--qemu", qemu,
                 "--qemu-source", ROOT, "--qemu-contract", contract_path,
                 "--qemu-contract-sha256", record["qemu_artifact_contract"]["sha256"],
                 "--artifacts", artifacts,
                 "--output", work / "guest", "--timeout", "600"],
                work / "consumer-run.log", timeout=630)
        run_raw, run_identity = observation(work / "guest/run.json")
        run = json.loads(run_raw)
        launch_raw, launch_identity = observation(work / "guest/launch.json")
        launch = json.loads(launch_raw)
        accepted_observations = accept_run(
            run, build, record["qemu_before"], work, record["qemu_artifact_contract"], launch=launch)
        require(same_json(run["model_only_guard"], record["model_only_guard"])
                and same_json(run["qemu_board_source"], record["qemu_board_source"]),
                "canonical guard or board source changed during consumption")
        accepted_snapshots = {
            **qualified_receipts,
            "guest/launch.json": launch_identity,
            "guest/run.json": run_identity,
            **accepted_observations,
        }
        record.update(passed=True, checks=184,
                      qemu_launch_attempted=True,
                      guest_kernel_boot_observed=True, guest_pid1_observed=True,
                      qemu_exit_code=run["qemu_exit_code"],
                      profile=run["profile"], hyp_timer_ppi=12,
                      mm8013_samples_injected=False,
                      mm8013_power_supply_bound=False, typec_qualified=False,
                      physical_hardware_tested=False, default_board_profile_qualified=False,
                      pdc_ram_shim_retained=False, unrelated_initcall_blacklist_retained=True,
                      removed_initcall_blacklist_entries=["qcom_llcc_driver_init"],
                      observations=159, metadata_request_checks=25,
                      pdc_link_checks=4, pdc_completion_markers=1,
                      pdc_mmio_events=run["pdc_mmio"]["pdc_mmio_events"],
                      llcc_metadata_observations=4, llcc_completion_markers=1,
                      llcc_mmio_events=run["llcc_mmio"]["llcc_mmio_events"],
                      llcc_active_sids=[a["sid"] for a in run["llcc_mmio"]["activations"]],
                      observation_artifacts_verified_unchanged=True)
        record.update(adc5_summary(run))
        phase = "complete"
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as exc:
        record["passed"] = False
        record["error"] = f"{type(exc).__name__}: {exc}"[:240]
    finally:
        receipt_errors = {}
        if accepted_snapshots is None:
            # command() has already reaped its owned process group on timeout.
            # Missing or invalid final JSON must not hide retained progress.
            observed = {}
            run_status = "missing"
            try:
                candidate = json.loads(observation(work / "guest/run.json")[0])
                require(isinstance(candidate, dict),
                        "guest run diagnostic must be a JSON object")
                observed = candidate
                run_status = "readable"
            except FileNotFoundError:
                pass
            except OSError:
                run_status = "unreadable"
                receipt_errors["guest/run.json"] = "OSError: run diagnostic unavailable"
            except ValueError:
                run_status = "invalid"
                receipt_errors["guest/run.json"] = "ValueError: run diagnostic unavailable"
            if run_status == "readable":
                for name in ("qemu_launch_attempted", "guest_kernel_boot_observed", "guest_pid1_observed"):
                    record[name] = observed.get(name) is True
            diagnostic = consumer_diagnostic(observed)
            diagnostic["run_receipt_status"] = run_status
            record["consumer_diagnostic"] = diagnostic
            # Preserve finite receipt fields only when the receipt supplies them.
            # Progress labels never set launch, boot, PID1 or acceptance flags.
            failure = {name: diagnostic[name] for name in ("qemu_exit_code", "checks")
                       if name in diagnostic}
            if "consumer_error" in diagnostic:
                failure["error"] = diagnostic["consumer_error"]
            if observed.get("profile") == LINUX_PROFILE:
                failure["profile"] = LINUX_PROFILE
            if failure:
                record["consumer_failure"] = failure
            serial_path = work / "guest/serial.log"
            try:
                if serial_path.is_file():
                    raw, serial_identity = observation(serial_path)
                    diagnostic.update(consumer_diagnostic(observed, raw))
                    diagnostic["serial_identity"] = serial_identity
            except (OSError, ValueError) as exc:
                label = "OSError" if isinstance(exc, OSError) else "ValueError"
                receipt_errors["guest/serial.log"] = label + ": serial diagnostic unavailable"
            trace_path = work / "guest/pdc-mmio.log"
            try:
                if trace_path.is_file():
                    raw, trace_identity = observation(trace_path)
                    diagnostic["mmio_progress"] = mmio_progress_diagnostic(raw)
                    diagnostic["trace_identity"] = trace_identity
            except (OSError, ValueError) as exc:
                label = "OSError" if isinstance(exc, OSError) else "ValueError"
                receipt_errors["guest/pdc-mmio.log"] = label + ": trace diagnostic unavailable"
        try:
            if qemu.is_file():
                record["qemu_after"] = identity(qemu)
        except OSError as exc:
            receipt_errors["qemu"] = receipt_error_label(exc, "qemu")
        record["qemu_binary_unchanged"] = (record.get("qemu_before") is not None
                                            and record.get("qemu_after") == record.get("qemu_before"))
        record["passed"] = record["passed"] and record["qemu_binary_unchanged"]
        if record.get("qemu_before") is not None and not record["qemu_binary_unchanged"]:
            record["error"] = "QEMU executable changed after the initial identity check"
            phase = "final-qemu-identity"
        record["phase"] = phase
        record["elapsed_seconds"] = round(time.monotonic() - started, 3)
        snapshots = accepted_snapshots if accepted_snapshots is not None else qualified_receipts
        hashes, final_errors, retained = final_receipts(work, snapshots, record["passed"])
        record["private_receipt_hashes"] = hashes
        record["qualified_receipt_snapshot_identities"] = snapshots
        record["retained_receipts_verified_unchanged"] = retained and not receipt_errors
        # Keep fixed diagnostic errors when final hashing fails on the same file.
        for name, error in final_errors.items():
            receipt_errors.setdefault(name, error)
        if receipt_errors:
            if record["passed"]:
                phase = "final-receipt-identity"
                record["error"] = "Required evidence could not be retained with its qualified identity"
            record["passed"] = False
            record["private_receipt_errors"] = receipt_errors
        record["phase"] = phase
        summary.write_text(json.dumps(record, indent=2) + "\n")
    print(json.dumps(record, sort_keys=True))
    return 0 if record["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
