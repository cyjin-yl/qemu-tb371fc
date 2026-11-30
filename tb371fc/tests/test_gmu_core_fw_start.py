#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (c) 2026 qemu-tb371fc contributors
"""Run the real A650 GMU startup inputs; retain actual ACKs and fault state.

Run in an environment with the requested QEMU binary and input files.  This runner never writes guest
memory: the harness submits the captured/derived host HFI requests.  QMP only
starts/stops the CPU, reads diagnostic state, and exits this runner's QEMU.
"""

import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import select
import signal
import socket
import struct
import subprocess
import time


HASHES = {
    "firmware": "df79fa8482fcc7587bb239b9c9e2b24bce4729893b990fe3f82b30da8175b01c",
    "hfi": "6e30089f8ad228a5f67fe21687644c1d30914dd82b6af08df879d2a445e3a6ae",
    "cmd_db": "636e1a3fb11c28cec128241f128aabf196bb78c6de60f1ad18501e1ad7da180a",
}
NAMES = {1: "FW_VER", 3: "BW_VOTE_TBL", 4: "PERF_TBL", 7: "ACD_TBL",
         11: "FEATURE_CTRL", 13: "LM_CS0", 14: "CORE_FW_START"}
FAULT = re.compile(r"Taking exception \d+ \[(?:Data Abort|Prefetch Abort)\]|"
                   r"with CFSR\.(?:PRECISERR|IMPRECISERR|IACCVIOL|DACCVIOL)")


def digest(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def request_headers(raw):
    headers, pos = [0x00100201], 0
    while pos < len(raw):
        header = struct.unpack_from("<I", raw, pos)[0]
        words = (header >> 8) & 255
        if not words or header >> 16 or pos + 4 * words > len(raw):
            raise ValueError("invalid unsequenced HFI input")
        headers.append(header | ((len(headers) + 1) << 20))
        pos += words * 4
    return headers


def summarize(stderr, trace, expected):
    requests = [int(x, 16) for x in re.findall(
        r"host HFI request header=([0-9a-fA-F]{8})", stderr)]
    acks = [{"header": int(h, 16), "request": int(q, 16), "result": int(r, 16)}
            for h, q, r in re.findall(
                r"firmware HFI ACK header=([0-9a-fA-F]{8}) "
                r"request=([0-9a-fA-F]{8}) result=([0-9a-fA-F]{8})", stderr)]
    valid = [a["request"] for a in acks if a["result"] == 0
             and ((a["header"] >> 16) & 15) == 1
             and (a["header"] & 255) == (a["request"] & 255)
             and ((a["header"] >> 8) & 255) >= 3]
    ack_records = [{"header": f"0x{a['header']:08x}",
                    "request": f"0x{a['request']:08x}",
                    "command": NAMES.get(a["request"] & 255, "UNKNOWN"),
                    "result": f"0x{a['result']:08x}"} for a in acks]
    full_marker = f"actual Cortex-M3 HFI input sequence passed commands={len(expected)-1}"
    fault_addresses = re.findall(r"at fault address (0x[0-9a-fA-F]+)", trace)
    return {
        "requests": [f"0x{x:08x}" for x in requests], "acks": ack_records,
        "ack_count": len(acks), "all_expected_requests": requests == expected,
        "all_matching_success_acks": len(acks) == len(expected) and valid == expected,
        "firmware_version_passed": "actual Cortex-M3 boot and HFI FW_VER passed" in stderr,
        "startup_sequence_passed": full_marker in stderr,
        "core_fw_start_acked": any((x & 255) == 14 for x in valid),
        "firmware_version_reply": re.findall(r"firmware HFI reply \[([^\]]+)\]", stderr),
        "fault_detected": bool(FAULT.search(trace)),
        "fault_addresses": fault_addresses,
        "unsupported_cm3_accesses": [
            {"direction": direction, "register": register, "host_address": host,
             "logged_value": value, "instruction_pc": pc}
            for direction, register, host, value, pc in re.findall(
                r"unsupported CM3 (read|write) reg=(0x[0-9a-f]+) "
                r"host=(0x[0-9a-f]+) value=(0x[0-9a-f]+) pc=(0x[0-9a-f]+)", trace)
        ],
        "lm_configuration_writes": [
            {"register": reg, "value": value, "instruction_pc": pc}
            for reg, value, pc in re.findall(
                r"disabled LM configuration reg=(0x[0-9a-f]+) "
                r"value=(0x[0-9a-f]+) pc=(0x[0-9a-f]+)", trace)
        ],
        "old_fault_address_recurred": "0x440e0d30" in fault_addresses,
        "harness_timeout": "timeout phase=" in stderr,
        "last_harness_lines": stderr.splitlines()[-16:],
    }


class QMP:
    def __init__(self, sock):
        self.sock, self.buf, self.serial = sock, b"", 0
        self.events, self.commands = [], []

    def receive(self, wait=0):
        end = time.monotonic() + wait
        while b"\n" not in self.buf:
            if not select.select([self.sock], [], [], max(0, end-time.monotonic()))[0]:
                return None
            data = self.sock.recv(65536)
            if not data:
                raise EOFError("QMP closed")
            self.buf += data
        line, self.buf = self.buf.split(b"\n", 1)
        message = json.loads(line)
        if "event" in message:
            self.events.append(message)
        return message

    def call(self, command, arguments=None):
        self.serial += 1
        request = {"execute": command, "id": self.serial}
        if arguments:
            request["arguments"] = arguments
        self.sock.sendall(json.dumps(request).encode() + b"\n")
        end = time.monotonic() + 2
        while time.monotonic() < end:
            reply = self.receive(max(0, end-time.monotonic()))
            if reply and reply.get("id") == self.serial:
                self.commands.append({"request": request, "reply": reply})
                if "error" in reply:
                    raise RuntimeError(reply["error"])
                return reply.get("return")
        raise TimeoutError(f"QMP command timed out: {command}")


def child_limits():
    resource.setrlimit(resource.RLIMIT_AS, (3 * 1024**3, 3 * 1024**3))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (32 * 1024**2, 32 * 1024**2))


def snapshot(qmp, capture_lm_state=False):
    qmp.call("stop")
    result = {}
    for name, command in [
        ("registers", "info registers"),
        ("scb_fault_status", "xp /5wx 0xe000ed28"),
        ("hfi_queue_headers", "xp /54wx 0x60001000"),
        ("hfi_message_queue", "xp /64wx 0x600020e0"),
    ]:
        result[name] = qmp.call("human-monitor-command", {"command-line": command})
    if capture_lm_state:
        result["lm_configuration"] = qmp.call(
            "human-monitor-command", {"command-line": "xp /6wx 0x1807e598"})
    pc = re.search(r"R15=([0-9a-fA-F]+)", result["registers"])
    result["current_pc"] = f"0x{int(pc[1],16):08x}" if pc else None
    values = []
    for line in result["scb_fault_status"].splitlines():
        if ":" in line:
            values += re.findall(r"0x([0-9a-fA-F]+)", line.split(":", 1)[1])
    result["cfsr"] = f"0x{int(values[0],16):08x}" if values else None
    result["bfar"] = f"0x{int(values[4],16):08x}" if len(values) > 4 else None
    result["bfar_valid"] = bool(values and int(values[0],16) & (1 << 15))
    return result


def sha256_argument(value):
    if not re.fullmatch(r"[0-9a-fA-F]{64}", value):
        raise argparse.ArgumentTypeError("expected exactly 64 hexadecimal SHA256 digits")
    return value.lower()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", required=True)
    parser.add_argument("--qemu-sha256", required=True, type=sha256_argument,
                        help="required completed-build receipt hash")
    parser.add_argument("--out", required=True, help="new result directory; never overwritten")
    parser.add_argument("--timeout", type=float, default=45, help="1..60 wall seconds, plus bounded diagnostics")
    parser.add_argument("--firmware", required=True)
    parser.add_argument("--hfi", required=True)
    parser.add_argument("--cmd-db", required=True)
    parser.add_argument("--lm-config-initial-state",
                        help="explicit six-word LE disabled LM diagnostic input")
    parser.add_argument("--lm-config-initial-state-sha256", type=sha256_argument,
                        help="required hash when an LM diagnostic input is supplied")
    for key in ("firmware", "hfi", "cmd_db"):
        parser.add_argument("--" + key.replace("_", "-") + "-sha256",
                            default=HASHES[key], type=sha256_argument,
                            help="required expected hash; defaults to the recorded A650 input")
    args = parser.parse_args()
    if not 1 <= args.timeout <= 60:
        parser.error("timeout must be 1..60 seconds")
    inputs = {}
    for key in ("firmware", "hfi", "cmd_db", "qemu"):
        path = Path(getattr(args, key)).resolve(strict=True)
        if "," in str(path):
            parser.error("input paths must not contain QEMU option separators")
        actual = digest(path)
        expected = getattr(args, key + "_sha256")
        if actual != expected:
            parser.error(f"{key} SHA256 mismatch: {actual}")
        inputs[key] = {"path": str(path), "sha256": actual,
                       "expected_sha256": expected, "bytes": path.stat().st_size}
    if bool(args.lm_config_initial_state) != bool(args.lm_config_initial_state_sha256):
        parser.error("LM diagnostic input and its SHA256 must be supplied together")
    if args.lm_config_initial_state:
        path = Path(args.lm_config_initial_state).resolve(strict=True)
        if "," in str(path):
            parser.error("LM diagnostic input path contains a QEMU option separator")
        actual = digest(path)
        if actual != args.lm_config_initial_state_sha256:
            parser.error(f"LM diagnostic input SHA256 mismatch: {actual}")
        raw = path.read_bytes()
        if len(raw) != 24:
            parser.error("LM diagnostic input must contain six LE words")
        words = struct.unpack("<6I", raw)
        if words[0] & 1 or words[1] & 1 or words[2]:
            parser.error("LM diagnostic input must describe disabled configuration")
        inputs["lm_config_initial_state"] = {
            "path": str(path), "sha256": actual, "bytes": len(raw),
            "words": [f"0x{x:08x}" for x in words],
            "provenance": "caller-supplied conditional diagnostic initial state",
            "silicon_reset_values_observed": False,
        }
    expected = request_headers(Path(inputs["hfi"]["path"]).read_bytes())
    out = Path(args.out).resolve()
    if len(str(out / "qmp.sock").encode()) >= 104:
        parser.error("output path is too long for the QMP Unix socket")
    out.mkdir(parents=True, exist_ok=False)
    machine = ("tb371fc-gmu-harness,hfi-commands=" + inputs["hfi"]["path"] +
               ",rpmh-cmd-db=" + inputs["cmd_db"]["path"])
    if "lm_config_initial_state" in inputs:
        machine += ",lm-config-initial-state=" + inputs["lm_config_initial_state"]["path"]
    command = [inputs["qemu"]["path"], "-M", machine, "-accel", "tcg,thread=single",
               "-m", "64M", "-kernel", inputs["firmware"]["path"], "-display", "none",
               "-serial", "none", "-monitor", "none", "-no-reboot", "-no-shutdown",
               "-S", "-qmp", f"unix:{out}/qmp.sock,server=on,wait=off",
               "-d", "guest_errors,unimp,int", "-D", str(out / "trace.log")]
    known_cmd_db = inputs["cmd_db"]["sha256"] == HASHES["cmd_db"]
    result = {
        "started_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "command": command, "inputs": inputs, "timeout_seconds": args.timeout,
        "cmd_db_provenance": {
            "source": ("original-AOP allocator/encoder/insertion conditional reconstruction"
                       if known_cmd_db else "caller-supplied input; provenance not verified"),
            "live_command_db_captured": False if known_cmd_db else None,
            "reconstructed_table_complete": False if known_cmd_db else None,
            "known_reconstruction_evidence": "stable-replay.json" if known_cmd_db else None,
        },
        "baseline": {"run": "firmware-run-012-exception",
                     "fault_address": "0x440e0d30", "cfsr": "0x00008200",
                     "current_handler_pc": "0x00000506", "core_fw_start_acked": False},
        "diagnostics": "-no-shutdown preserves state after harness shutdown; QMP never writes",
        "conditional_initial_state": "lm_config_initial_state" in inputs,
        "success": False,
    }
    (out / "manifest.json").write_text(json.dumps(result, indent=2) + "\n")
    proc = qmp = sock = None
    started = time.monotonic()
    try:
        with (out / "stdout.log").open("wb") as stdout, (out / "stderr.log").open("wb") as stderr:
            proc = subprocess.Popen(command, stdout=stdout, stderr=stderr,
                                    start_new_session=True, preexec_fn=child_limits)
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            connect_end = time.monotonic() + min(5, args.timeout)
            while True:
                try:
                    sock.connect(str(out / "qmp.sock"))
                    break
                except (FileNotFoundError, ConnectionRefusedError):
                    if proc.poll() is not None or time.monotonic() >= connect_end:
                        raise RuntimeError("QEMU exited or QMP did not become ready")
                    time.sleep(0.02)
            qmp = QMP(sock)
            result["qmp_greeting"] = qmp.receive(2)
            qmp.call("qmp_capabilities")
            qmp.call("cont")
            trace_position, trace_tail = 0, ""
            while True:
                if proc.poll() is not None:
                    result["termination_reason"] = "process_exit"
                    break
                # Read only new trace bytes; avoid repeated I/O on a growing log.
                with (out / "trace.log").open("rb") as trace_file:
                    trace_file.seek(trace_position)
                    chunk = trace_file.read(1024 * 1024).decode(errors="replace")
                    trace_position = trace_file.tell()
                trace_new = trace_tail + chunk
                trace_tail = trace_new[-512:]
                if FAULT.search(trace_new):
                    result["termination_reason"] = "guest_fault"
                    break
                while qmp.receive(0) is not None:
                    pass
                if any(x.get("event") == "SHUTDOWN" for x in qmp.events):
                    result["termination_reason"] = "harness_shutdown"
                    break
                if time.monotonic() - started >= args.timeout:
                    result["termination_reason"] = "wall_timeout"
                    break
                time.sleep(0.03)
            if proc.poll() is None:
                result["snapshot"] = snapshot(qmp, "lm_config_initial_state" in inputs)
                qmp.call("quit")
                proc.wait(timeout=2)
    except Exception as error:
        result["runner_error"] = f"{type(error).__name__}: {error}"
    finally:
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=2)
        if sock:
            sock.close()
        result["qemu_returncode"] = proc.returncode if proc else None
        result["wall_seconds"] = round(time.monotonic() - started, 6)
        if qmp:
            (out / "qmp.json").write_text(json.dumps(
                {"events": qmp.events, "commands": qmp.commands}, indent=2) + "\n")
        stderr = (out / "stderr.log").read_text(errors="replace") if (out / "stderr.log").exists() else ""
        trace = (out / "trace.log").read_text(errors="replace") if (out / "trace.log").exists() else ""
        result.update(summarize(stderr, trace, expected))
        result["success"] = (result["all_expected_requests"] and result["all_matching_success_acks"]
                             and result["firmware_version_passed"] and result["startup_sequence_passed"]
                             and result["core_fw_start_acked"] and not result["fault_detected"]
                             and not result["harness_timeout"] and "runner_error" not in result
                             and result.get("termination_reason") in ("harness_shutdown", "process_exit"))
        result["exit_code_alone_is_not_success"] = True
        (out / "result.json").write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps({"out": str(out), "success": result["success"],
                          "reason": result.get("termination_reason"), "acks": result["ack_count"],
                          "fault_addresses": result["fault_addresses"],
                          "snapshot": {k: result.get("snapshot", {}).get(k)
                                       for k in ("current_pc", "cfsr", "bfar", "bfar_valid")},
                          "runner_error": result.get("runner_error")}, indent=2))
    return 0 if result["success"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
