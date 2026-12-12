#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""QN01 observations through actual owned QEMU trace, DMA, RAM, and GIC304.

The unchanged transport launches a guarded QTest child with a real stderr log
sink. QMP enables exact trace events; it does not create a sink. These tests do
not run a CPU, Linux, AF_ALG, firmware, or physical hardware.
"""
import argparse
from copy import copy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import struct
import traceback

import test_qce_bam_native_hash_reference as qn
import test_qce_bam_sha256_reference as qs
import test_qce_bam_hmac_sha256_reference as qh
from qce_bam_test_transport import put_json, sha, verify_cleanup

if not __debug__:
    raise SystemExit("The reused transport requires assertions; do not use -O.")

require = qs.require
DMA_EVENT = "qcom_sm8250_qce_native_dma"
TERMINAL_EVENT = "qcom_sm8250_qce_native_terminal"
EVENT_NAMES = (DMA_EVENT, TERMINAL_EVENT)
PREFIX = b"qcom_sm8250_qce_native_"
MAX_STDERR_BYTES = 4 * 1024 * 1024
MAX_EVENT_LINE_BYTES = 512
MAX_CASE_EVENTS = 257
DMA_RX = re.compile(
    re.escape(DMA_EVENT) +
    r" sid=0x([0-9a-f]{1,8}) completed_before=([0-9]{1,20}) "
    r"phase=(descriptor_input|descriptor_output|input|output) "
    r"ordinal=([0-9]{1,2}) bytes=([0-9]{1,5}) memtx_ok=1")
TERMINAL_RX = re.compile(
    re.escape(TERMINAL_EVENT) +
    r" sid=0x([0-9a-f]{1,8}) completed_before=([0-9]{1,20}) "
    r"completed_after=([0-9]{1,20}) "
    r"phase=(descriptor_input|descriptor_output|input|output|hash|commit) "
    r"fault=([0-3]) completed=([01])")


def identity(path):
    path = Path(path)
    return {"bytes": path.stat().st_size, "sha256": sha(path)}


def enable_events(r):
    observed = {}
    for name in EVENT_NAMES:
        r.monitor("trace-event-set-state",
                  {"name": name, "enable": True, "ignore-unavailable": False})
        state = r.monitor("trace-event-get-state", {"name": name})
        require(state == [{"name": name, "state": "enabled"}],
                "the exact trace event is unavailable or not enabled")
        observed[name] = state
    return observed


def capture_events(directory, observation):
    """Retain every bounded event before any expected-order/pass comparison."""
    path = Path(directory) / "qemu.stderr"
    observation["complete_after_actual_wait"] = False
    observation["stderr"] = identity(path)
    require(observation["stderr"]["bytes"] <= MAX_STDERR_BYTES,
            "child stderr exceeds the declared observation budget")
    raw = path.read_bytes()
    require(len(raw) == observation["stderr"]["bytes"] and
            hashlib.sha256(raw).hexdigest() == observation["stderr"]["sha256"],
            "stderr changed after the actual child wait")
    require(not raw or raw.endswith(b"\n"), "incomplete final stderr line")
    observation["physical_lf_lines"] = raw.count(b"\n")
    observation["events"] = []
    for number, line in enumerate(raw.split(b"\n")[:-1], 1):
        if not line.startswith(PREFIX):
            continue
        physical = line + b"\n"
        entry = {"physical_line": number, "bytes": len(physical),
                 "sha256": hashlib.sha256(physical).hexdigest()}
        # Keep an offending line identity too; never call a truncated scan pass.
        observation["events"].append(entry)
        require(len(observation["events"]) <= MAX_CASE_EVENTS and
                len(physical) <= MAX_EVENT_LINE_BYTES,
                "QN01 event stream exceeds the declared per-case budget")
        text = line.decode("ascii", errors="strict")
        dma_match, terminal_match = DMA_RX.fullmatch(text), TERMINAL_RX.fullmatch(text)
        if dma_match:
            sid, before, phase, ordinal, size = dma_match.groups()
            fields = {"event": DMA_EVENT, "sid": int(sid, 16),
                      "completed_before": int(before), "phase": phase,
                      "ordinal": int(ordinal), "bytes": int(size), "memtx_ok": True}
            require(0 <= fields["completed_before"] < 1 << 64 and
                    1 <= fields["ordinal"] <= 64 and
                    1 <= fields["bytes"] <= 65536,
                    "DMA event fields are out of the bounded model range")
        else:
            require(terminal_match is not None, "malformed or unknown QN01 trace event")
            sid, before, after, phase, fault, completed = terminal_match.groups()
            fields = {"event": TERMINAL_EVENT, "sid": int(sid, 16),
                      "completed_before": int(before), "completed_after": int(after),
                      "phase": phase, "fault": int(fault), "completed": completed == "1"}
            require(0 <= fields["completed_before"] < 1 << 64 and
                    0 <= fields["completed_after"] < 1 << 64,
                    "terminal completion counts exceed uint64")
        entry["fields"] = fields
    observation["selected_event_count"] = len(observation["events"])


def dma(before, phase, ordinal, size):
    return {"event": DMA_EVENT, "sid": qs.SID, "completed_before": before,
            "phase": phase, "ordinal": ordinal, "bytes": size, "memtx_ok": True}


def terminal(before, phase="commit", fault=0):
    done = phase == "commit"
    return {"event": TERMINAL_EVENT, "sid": qs.SID, "completed_before": before,
            "completed_after": before + int(done), "phase": phase,
            "fault": fault, "completed": done}


def successful_events(before, inputs, outputs):
    # Expected order comes from the authored scatter, not from model log text.
    return (
        [dma(before, "descriptor_input", i + 1, 8) for i in range(len(inputs))] +
        [dma(before, "descriptor_output", i + 1, 8) for i in range(len(outputs))] +
        [dma(before, "input", i + 1, size) for i, (_, size) in enumerate(inputs)] +
        [dma(before, "output", i + 1, size) for i, (_, size) in enumerate(outputs)] +
        [terminal(before)]
    )


def sequence_and_reset(r):
    expected = []
    message = b"abc"
    tails, inputs, pieces = qn.prepare(r, message)
    qn.complete(r, message, None, tails, pieces, 1)
    expected += successful_events(0, inputs, pieces)
    key, message = b"Jefe", b"what do ya want for nothing?"
    normalized = key.ljust(64, b"\0")
    tails, inputs, pieces = qn.next_request(r, qn.ack(r), message, normalized)
    qn.complete(r, message, key, tails, pieces, 2, normalized=normalized)
    expected += successful_events(1, inputs, pieces)
    message = b"SHA after HMAC has its own actual DMA"
    tails, inputs, pieces = qn.next_request(r, qn.ack(r), message)
    qn.complete(r, message, None, tails, pieces, 3)
    expected += successful_events(2, inputs, pieces)
    # A rejected repeated GO must not emit another commit or success DMA event.
    before = r.state()
    r.write(qn.QCE + 0x120, 5)
    require(r.state() == before and
            qs.output_bytes(r, pieces) == qn.expected_dump(message) and r.pending(),
            "a repeated completed GO changed state, output, or pending IRQ")
    r.reset()
    message = b"reset reuses completed_before zero"
    tails, inputs, pieces = qn.prepare(r, message)
    qn.complete(r, message, None, tails, pieces, 1)
    expected += successful_events(0, inputs, pieces)
    return expected, {
        "algorithm_order": ["SHA", "HMAC", "SHA", "SHA"],
        "completion_counts_after_each_request": [1, 2, 3, 1],
        "system_resets": 1, "counter_is_unique_transaction_id": False,
        "repeated_completed_go_unchanged": True,
        "full_result_and_real_gic304_checked": True,
    }


def maximum_events(r):
    message = bytes(range(64))
    inputs = [(qs.INPUT + i, 1) for i in range(64)]
    outputs = [(qs.OUTPUT + i * 2, 2) for i in range(64)]
    tails, actual_inputs, pieces = qn.prepare(
        r, message, input_pieces=inputs, output_pieces=outputs)
    qn.complete(r, message, None, tails, pieces, 1)
    expected = successful_events(0, actual_inputs, pieces)
    require(len(expected) == 257, "maximum-scatter fixture is not 257 events")
    return expected, {"input_descriptors": 64, "output_descriptors": 64,
                      "input_bytes": 64, "output_bytes": 128,
                      "expected_terminal_count": 1,
                      "full_result_and_real_gic304_checked": True}


def descriptor_memory_fault(r):
    _, _, pieces = qn.prepare(r, b"descriptor fault")
    r.put(qs.TABLE + 0x2000 + (qs.IN_FIFO >> 12) * 8, 0, "q")
    before = r.state()
    r.write(qn.QCE + 0x120, 5)
    qs.no_progress(r, before, pieces, fault=1)
    failed = r.state()
    r.write(qn.QCE + 0x120, 5)
    qs.no_progress(r, failed, pieces)
    return [terminal(0, "descriptor_input", 1)], {
        "unmapped_role": "input-descriptor",
        "successful_dma_events": 0, "repeated_faulted_go_unchanged": True,
        "result_unchanged": True, "head_done_irq_unchanged": True,
    }


def invalid_descriptor(r):
    _, _, pieces = qn.prepare(r, b"invalid descriptor")
    # The table/FIFO is mapped; the actual descriptor read succeeds but length 0
    # violates the existing request contract. It must not become payload DMA.
    r.write_ram(qs.physical(qs.IN_FIFO),
                struct.pack("<IHH", qs.INPUT, 0, 0x4000))
    before = r.state()
    r.write(qn.QCE + 0x120, 5)
    qs.no_progress(r, before, pieces, fault=2)
    return [dma(0, "descriptor_input", 1, 8),
            terminal(0, "descriptor_input", 2)], {
        "descriptor_memory_read_succeeded": True,
        "descriptor_accepted": False, "payload_dma_events": 0,
        "result_unchanged": True, "head_done_irq_unchanged": True,
    }


def input_memory_fault(r):
    _, _, pieces = qn.prepare(r, b"input fault")
    r.put(qs.TABLE + 0x2000 + (qs.INPUT >> 12) * 8, 0, "q")
    before = r.state()
    r.write(qn.QCE + 0x120, 5)
    qs.no_progress(r, before, pieces, fault=1)
    return [dma(0, "descriptor_input", 1, 8),
            dma(0, "descriptor_output", 1, 8),
            terminal(0, "input", 1)], {
        "unmapped_role": "input-payload", "successful_input_bytes": 0,
        "result_unchanged": True, "head_done_irq_unchanged": True,
    }


def late_output_fault(r):
    message = b"retain the successful output prefix"
    outputs = [(qs.OUTPUT, 64), (qs.OUTPUT + 0x1000, 64)]
    _, _, pieces = qn.prepare(r, message, output_pieces=outputs)
    r.put(qs.TABLE + 0x2000 + ((qs.OUTPUT + 0x1000) >> 12) * 8, 0, "q")
    before = r.state()
    r.write(qn.QCE + 0x120, 5)
    partial = qn.expected_dump(message)[:64] + b"\xa5" * 64
    qs.no_progress(r, before, pieces, fault=1, expected=partial)
    require(qs.output_bytes(r, pieces)[:64] != b"\xa5" * 64,
            "the successful prefix was not actually written")
    failed = r.state()
    r.write(qn.QCE + 0x120, 5)
    qs.no_progress(r, failed, pieces, expected=partial)
    return [dma(0, "descriptor_input", 1, 8),
            dma(0, "descriptor_output", 1, 8),
            dma(0, "descriptor_output", 2, 8),
            dma(0, "input", 1, len(message)), dma(0, "output", 1, 64),
            terminal(0, "output", 1)], {
        "unmapped_role": "second-output-payload",
        "successful_output_prefix_bytes": 64,
        "remaining_output_sentinel_bytes": 64,
        "partial_dma_preserved": True, "repeated_faulted_go_unchanged": True,
        "head_done_irq_unchanged": True,
        "intra_call_partial_bytes_quantified": False,
    }


def qs_silent(r):
    tails, _, pieces = qs.request(r, b"QS01 trace isolation")
    qs.successful(r, b"QS01 trace isolation", tails, pieces, 1)
    require(r.pending(), "QS01 did not reach actual GIC304")
    return [], {"profile": "QS01", "completed_requests": 1,
                "full_result_and_real_gic304_checked": True}


def qh_silent(r):
    message, key = b"QH01 trace isolation", b"Jefe"
    tails, _, pieces = qh.request(r, message, key)
    qh.successful(r, message, key, tails, pieces)
    require(r.pending(), "QH01 did not reach actual GIC304")
    return [], {"profile": "QH01", "completed_requests": 1,
                "full_result_and_real_gic304_checked": True}


CASES = (
    ("same-device-order-and-reset-counter-reuse", "qn", sequence_and_reset),
    ("maximum-257-events-single-terminal", "qn", maximum_events),
    ("descriptor-input-fault-no-success", "qn", descriptor_memory_fault),
    ("descriptor-read-success-before-validation-fault", "qn", invalid_descriptor),
    ("input-payload-fault-no-completion", "qn", input_memory_fault),
    ("late-output-fault-retains-successful-prefix", "qn", late_output_fault),
    ("qs01-events-silent", "qs", qs_silent),
    ("qh01-events-silent", "qh", qh_silent),
)
CHECK_NAMES = tuple(row[0] for row in CASES)


def run_case(args, name, profile, operation, report):
    require(re.fullmatch(r"[a-z0-9-]+", name), "unsafe fixture directory")
    config = copy(args)
    switch = {"qn": "qce-native-hash-reference", "qs": "qce-sha256-reference",
              "qh": "qce-hmac-sha256-reference"}[profile]
    config.machine = (qs.DEFAULT_MACHINE + "," + switch + "=on" +
                      f",qce-sha256-reference-sid={qs.SID:#x}")
    row = {"name": name, "passed": False, "profile": profile, "observation": {}}
    report["checks"].append(row)
    directory = args.out / name
    rig, error, expected = None, None, None
    try:
        rig = qn.NativeRig(config, directory)
        row["enabled_events"] = enable_events(rig)
        expected, observed = operation(rig)
        row["expected_event_count"] = len(expected)
        row["observed"] = observed
        require(rig.count["cont"] == 0 and rig.count["qtest"] > 0 and
                rig.intercepted is False,
                "fixture executed a CPU or intercepted the real IRQ line")
    except Exception as exc:
        error = exc
        row["operation_error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if rig is not None:
            try:
                rig.close()
            except Exception as exc:
                row["cleanup_error"] = f"{type(exc).__name__}: {exc}"
                if error is None:
                    error = exc
        try:
            capture_events(directory, row["observation"])
        except Exception as exc:
            row["trace_error"] = f"{type(exc).__name__}: {exc}"
            if error is None:
                error = exc
    if error is not None:
        raise RuntimeError(f"{name}: {type(error).__name__}: {error}") from error
    # Ordered partial-failure events stay in the report even if this comparison
    # fails. Never discard a successful output prefix because completed=False.
    actual = [event["fields"] for event in row["observation"]["events"]]
    require(actual == expected, "actual trace event order/fields differ")
    row["terminal_events"] = sum(event["event"] == TERMINAL_EVENT for event in actual)
    row["completed_events"] = sum(event["event"] == TERMINAL_EVENT and event["completed"]
                                  for event in actual)
    row["failed_events"] = row["terminal_events"] - row["completed_events"]
    row["passed"] = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.qemu, args.out = args.qemu.resolve(), args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    sources = {"test": Path(__file__), "qn01_helpers": Path(qn.__file__),
               "qs01_helpers": Path(qs.__file__), "qh01_helpers": Path(qh.__file__),
               "transport": Path(__file__).with_name("qce_bam_test_transport.py")}
    report = {
        "schema": "tb371fc-qce-bam-native-observation-v1", "policy": "QN01",
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "all_passed": False, "expected_checks": len(CHECK_NAMES),
        "checks": [], "cleanup": None, "sources_unchanged": False,
        "launcher_unchanged": False, "physical_hardware_tested": False,
        "normal_guest_tested": False, "qcrypto_probe_claimed": False,
        "icc_dependency_closed": False, "cpu_execution_tested": False,
        "source_identity": {key: identity(path) for key, path in sources.items()},
        "launcher_before": identity(args.qemu),
        "limits": [
            "Exact trace event names enabled with QMP on an existing log-backend stderr sink.",
            "Existing completed counter is not a unique transaction identifier.",
            "All selected events, including successful partial writes, are retained in order.",
            "Each successful AddressSpace call is observed; an errored call's internal partial bytes are unknown.",
            "Actual QTest RAM/DMA/GIC component checks do not execute Linux or CPU interrupt handlers.",
            "The guarded launcher identity is separate from the underlying QEMU ELF identity.",
        ],
    }
    try:
        require(len(CHECK_NAMES) == 8 and len(set(CHECK_NAMES)) == 8,
                "unexpected or duplicate observation inventory")
        for name, profile, operation in CASES:
            run_case(args, name, profile, operation, report)
        require(tuple(row["name"] for row in report["checks"]) == CHECK_NAMES and
                all(row["passed"] is True for row in report["checks"]),
                "incomplete observation inventory")
        cleanup = verify_cleanup(args.out)
        require(len(cleanup) == 8 and
                {item["fixture"] for item in cleanup} == set(CHECK_NAMES) and
                all(item["exit_code"] == 0 and item["expected_exit_code"] == 0
                    for item in cleanup), "unexpected actual owned-process inventory")
        report["cleanup"] = cleanup
        for row in report["checks"]:
            item = next(item for item in cleanup if item["fixture"] == row["name"])
            stdio = item["stdio"]["qemu.stderr"]
            require(stdio["complete_after_actual_wait"] is True and
                    {key: stdio[key] for key in ("bytes", "sha256")} ==
                    row["observation"]["stderr"],
                    "observations are not bound to the final retained stderr")
            row["observation"]["complete_after_actual_wait"] = True
        after = {key: identity(path) for key, path in sources.items()}
        report["source_identity_after"] = after
        require(after == report["source_identity"], "component source changed")
        report["sources_unchanged"] = True
        report["launcher_after"] = identity(args.qemu)
        require(report["launcher_after"] == report["launcher_before"],
                "guarded launcher changed")
        report["launcher_unchanged"] = True
        report["selected_event_count"] = sum(
            row["observation"]["selected_event_count"] for row in report["checks"])
        report["terminal_event_count"] = sum(row["terminal_events"] for row in report["checks"])
        report["completed_event_count"] = sum(row["completed_events"] for row in report["checks"])
        report["failed_event_count"] = sum(row["failed_events"] for row in report["checks"])
        require((report["selected_event_count"], report["terminal_event_count"],
                 report["completed_event_count"], report["failed_event_count"]) ==
                (289, 9, 5, 4), "unexpected complete ordered event inventory")
        report["all_passed"] = True
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
        traceback.print_exc()
    finally:
        if report["cleanup"] is None:
            try:
                report["cleanup"] = verify_cleanup(args.out)
            except Exception as exc:
                report["cleanup_error"] = f"{type(exc).__name__}: {exc}"
        report["finished_utc"] = datetime.now(timezone.utc).isoformat()
        put_json(args.out / "qce-bam-native-observation.json", report)
    print(json.dumps({"schema": report["schema"], "all_passed": report["all_passed"],
                      "checks": len(report["checks"]),
                      "selected_event_count": report.get("selected_event_count"),
                      "terminal_event_count": report.get("terminal_event_count"),
                      "completed_event_count": report.get("completed_event_count"),
                      "failed_event_count": report.get("failed_event_count")}, sort_keys=True))
    return 0 if report["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
