#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Finite real-board TCG smoke for the default-off Venus PAS refusal adapter.

An owned AArch64 program executes SMC #0 and writes all eight return registers
to RAM. QTest only supplies the request and reads that mailbox. This is not a
Linux, firmware, HFI, authentication, DMA or successful PAS implementation.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import socket
import stat
import struct
import subprocess
import tempfile
import time

MAILBOX, CODE, MAILBOX_BYTES = 0x80050000, 0x80200000, 176
MASK64 = (1 << 64) - 1
FILE_LIMIT, REPORT_LIMIT = 64 * 1024, 128 * 1024
VMSTATE = "tb371fc/venus-scm-boundary"
MIGRATION_REASON = "tb371fc venus-scm-boundary is not migratable"
SOURCE_PATHS = (
    "hw/arm/lenovo-tb371fc.c", "hw/arm/meson.build",
    "hw/arm/qcom-venus-scm.c", "include/hw/arm/qcom-venus-scm.h",
    "tests/unit/test-qcom-venus-scm.c", "tests/unit/meson.build",
    "target/arm/tcg/psci.c", "include/migration/blocker.h",
    "include/migration/vmstate.h", "migration/migration.c", "migration/savevm.c",
    "tb371fc/tests/test_venus_scm_board.py",
    "tb371fc/docs/venus-scm-boundary.md",
    ".github/workflows/tb371fc-venus-scm-board.yml",
)
COMPONENT_PINS = {
    "hw/arm/qcom-venus-scm.c": (2790, "dd5acd9528e67e4c9becb060d23e4a51a26969164b6a774f32504b1e9eb7affb"),
    "include/hw/arm/qcom-venus-scm.h": (2044, "320ddd7247b1702433cc8d23c98c2d6594271e15bbfdef06815096eac4fb49cb"),
    "tests/unit/test-qcom-venus-scm.c": (10484, "5f347932225b612e4f65b289237fe34d3a40654693bfd0f8ac112351a6ac20db"),
    "tests/unit/meson.build": (6870, "21c1bef848d175942ba7f45d23eca3a4ecf647d63cf4f182e1ad595617d36db9"),
}
PAYLOAD = """
.section .text
.global _start
_start:
    movz x19, #0x8005, lsl #16
    mov x22, #0
1:
    ldar x20, [x19]
    cbz x20, 1b
    ldp x0, x1, [x19, #32]
    ldp x2, x3, [x19, #48]
    ldp x4, x5, [x19, #64]
    ldp x6, x7, [x19, #80]
    smc #0
    stp x0, x1, [x19, #96]
    stp x2, x3, [x19, #112]
    stp x4, x5, [x19, #128]
    stp x6, x7, [x19, #144]
    mrs x21, CurrentEL
    str x21, [x19, #160]
    add x22, x22, #1
    str x22, [x19, #168]
    str xzr, [x19]
    add x20, x19, #8
    mov x21, #1
    stlr x21, [x20]
    b 1b
"""


def require(condition, message):
    if not condition:
        raise ValueError(message)


def identity(raw):
    return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def snapshot(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        require(stat.S_ISREG(before.st_mode) and 0 <= before.st_size <= limit,
                "snapshot is not a bounded regular file: " + str(path))
        raw = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
    fields = ("st_dev", "st_ino", "st_mode", "st_size", "st_mtime_ns", "st_ctime_ns")
    require(all(getattr(before, key) == getattr(after, key) for key in fields) and
            len(raw) == after.st_size and len(raw) <= limit,
            "snapshot changed during read: " + str(path))
    named = path.stat(follow_symlinks=False)
    require(all(getattr(after, key) == getattr(named, key) for key in fields),
            "snapshot name changed during read: " + str(path))
    return raw, {"identity": identity(raw),
                 "stat": {key: getattr(after, key) for key in fields}}


def source_snapshot(repo):
    def git(*args):
        result = subprocess.run(["git", "-C", str(repo), *args], check=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                timeout=10)
        require(len(result.stdout) <= FILE_LIMIT and not result.stderr,
                "unexpected source metadata output")
        return result.stdout.decode("ascii").strip()
    head, tree = git("rev-parse", "HEAD"), git("rev-parse", "HEAD^{tree}")
    require(re.fullmatch("[0-9a-f]{40}", head) and re.fullmatch("[0-9a-f]{40}", tree)
            and not git("status", "--porcelain", "--untracked-files=no"),
            "source checkout identity or tracked cleanliness differs")
    files = {name: snapshot(repo / name, 1024 * 1024)[1] for name in SOURCE_PATHS}
    for name, (size, digest) in COMPONENT_PINS.items():
        require(files[name]["identity"] == {"bytes": size, "sha256": digest},
                "reviewed SCM component changed: " + name)
    return {"head": head, "tree": tree, "files": files}


def file_limit():
    resource.setrlimit(resource.RLIMIT_FSIZE, (FILE_LIMIT, FILE_LIMIT))


def bounded_tool(command, directory, label):
    stdout, stderr = directory / (label + ".stdout"), directory / (label + ".stderr")
    with stdout.open("xb") as out, stderr.open("xb") as err:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=out,
                                stderr=err, timeout=30, preexec_fn=file_limit)
    output = snapshot(stdout, FILE_LIMIT)[0]
    error = snapshot(stderr, FILE_LIMIT)[0]
    require(result.returncode == 0 and not error,
            label + " failed; retained stdout/stderr contain its finite result")
    return output


def prepare(directory):
    asm, obj, binary = (directory / ("smc-mailbox." + ext) for ext in ("S", "o", "bin"))
    asm.write_text(PAYLOAD, encoding="ascii")
    commands = (
        ["aarch64-linux-gnu-as", "-march=armv8-a", "-o", str(obj), str(asm)],
        ["aarch64-linux-gnu-objcopy", "-O", "binary", "-j", ".text", str(obj), str(binary)],
        ["aarch64-linux-gnu-objdump", "-d", str(obj)],
        ["aarch64-linux-gnu-readelf", "-r", str(obj)],
    )
    outputs = [bounded_tool(command, directory, "payload-" + str(i))
               for i, command in enumerate(commands)]
    raw = snapshot(binary, 4096)[0]
    opcode = bytes.fromhex("030000d4")  # A64 smc #0, little endian.
    require(raw.count(opcode) == 1 and len(raw) % 4 == 0,
            "owned mailbox must have exactly one aligned SMC instruction")
    require(raw.index(opcode) % 4 == 0 and
            re.search(rb"\bsmc\s+#(?:0x)?0\b", outputs[2]) is not None and
            b"There are no relocations in this file." in outputs[3],
            "mailbox instruction or relocation check differs")
    return binary, {"assembly": identity(PAYLOAD.encode("ascii")), "binary": identity(raw),
                    "object": snapshot(obj, FILE_LIMIT)[1]["identity"],
                    "smc_pc": hex(CODE + raw.index(opcode)), "commands": commands}


def connect(path, process):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        require(process.poll() is None, "QEMU exited before its socket was ready")
        channel = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        channel.settimeout(3)
        try:
            channel.connect(str(path))
            return channel
        except (FileNotFoundError, ConnectionRefusedError):
            channel.close()
            time.sleep(0.01)
    raise TimeoutError("QEMU socket was not ready within ten seconds")


class Rig:
    def __init__(self, qemu, directory, payload, mode, report, *, incoming=False):
        self.d, self.report = directory, report
        self.streams, self.channels, self.call_count = [], [], 0
        self.process = None
        self.sockets = tempfile.TemporaryDirectory(prefix="venus-scm-", dir="/tmp")
        self.info = {"mode": mode, "incoming": incoming, "launch_attempted": False,
                     "synthetic_mailbox_started": False, "exit_code": None}
        report["processes"].append(self.info)
        directory.mkdir()
        self.out = (directory / "qemu.stdout").open("xb")
        self.err = (directory / "qemu.stderr").open("xb")
        machine = "tb371fc" + ("" if mode == "absent" else ",venus-scm-boundary=" + mode)
        command = [str(qemu), "-M", machine, "-accel", "tcg,thread=single",
                   "-m", "128M", "-smp", "8", "-S", "-display", "none",
                   "-serial", "null", "-monitor", "none",
                   "-qtest", "unix:" + self.sockets.name + "/qtest,server=on,wait=off",
                   "-qtest-log", "/dev/null",
                   "-qmp", "unix:" + self.sockets.name + "/qmp,server=on,wait=off"]
        if payload is not None:
            command += ["-device", f"loader,file={payload},addr={CODE:#x},cpu-num=0,force-raw=on"]
        if incoming:
            command += ["-incoming", "defer"]
        self.info["command"] = command
        try:
            self.info["launch_attempted"] = True
            self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                            stdout=self.out, stderr=self.err,
                                            preexec_fn=file_limit)
            for name in ("qtest", "qmp"):
                channel = connect(Path(self.sockets.name) / name, self.process)
                self.channels.append(channel)
                stream = channel.makefile("rwb", buffering=0)
                self.streams.append(stream)
            self.q, self.m = self.streams
            require("QMP" in self.qmp_line(), "missing QMP greeting")
            self.monitor("qmp_capabilities")
            require(self.monitor("qom-get", {"path": "/machine", "property": "venus-scm-boundary"})
                    is (mode == "on"), "machine property differs")
            if payload is not None:
                require(self.monitor("query-status")["running"] is False, "mailbox did not start paused")
                self.write(MAILBOX, bytes(MAILBOX_BYTES))
        except BaseException:
            self.close()
            raise

    def qmp_line(self):
        raw = self.m.readline(8193)
        require(raw.endswith(b"\n") and len(raw) <= 8192, "QMP EOF or line bound exceeded")
        value = json.loads(raw)
        require(type(value) is dict, "QMP reply is not an object")
        return value

    def monitor(self, command, arguments=None, *, error=False):
        request = {"execute": command}
        if arguments is not None:
            request["arguments"] = arguments
        self.m.write(json.dumps(request).encode("ascii") + b"\n")
        for _ in range(128):
            result = self.qmp_line()
            if "event" in result:
                continue
            if error:
                require(type(result.get("error")) is dict, command + " unexpectedly succeeded")
                return result["error"]
            require("return" in result and "error" not in result, command + " failed: " + str(result))
            return result["return"]
        raise ValueError("QMP event budget exceeded")

    def command(self, command):
        self.q.write(command.encode("ascii") + b"\n")
        for _ in range(64):
            raw = self.q.readline(8193)
            require(raw.endswith(b"\n") and len(raw) <= 8192, "QTest EOF or line bound exceeded")
            value = raw.decode("ascii").strip()
            if value.startswith("IRQ "):
                continue
            require(value == "OK" or value.startswith("OK "), "QTest command failed: " + value)
            return value.split()[1:]
        raise ValueError("QTest event budget exceeded")

    def write(self, address, raw):
        self.command(f"write {address:#x} {len(raw):#x} 0x{raw.hex()}")

    def read(self, address, size):
        words = self.command(f"read {address:#x} {size:#x}")
        require(len(words) == 1, "QTest read reply differs")
        raw = bytes.fromhex(words[0].removeprefix("0x"))
        require(len(raw) == size, "QTest read length differs")
        return raw

    def smc(self, name, registers, expected):
        require(type(registers) is list and type(expected) is list and
                len(registers) == len(expected) == 8 and
                all(type(value) is int and 0 <= value <= MASK64
                    for words in (registers, expected) for value in words),
                "SMC input and expected registers must be eight uint64 integers: " + name)
        require(self.monitor("query-status")["running"] is False,
                "SMC paused state differs")
        entry = {"mode": self.info["mode"], "name": name,
                 "input_x0_x7": [f"0x{x:016x}" for x in registers], "passed": False}
        self.report["calls"].append(entry)
        self.write(MAILBOX + 32, struct.pack("<8Q", *registers))
        self.write(MAILBOX, struct.pack("<2Q", 1, 0))
        self.monitor("cont")
        self.info["synthetic_mailbox_started"] = True
        try:
            deadline = time.monotonic() + 5
            while struct.unpack("<Q", self.read(MAILBOX + 8, 8))[0] != 1:
                if time.monotonic() >= deadline:
                    entry["partial_mailbox_hex"] = self.read(MAILBOX, MAILBOX_BYTES).hex()
                    raise TimeoutError("SMC mailbox did not complete within five seconds")
                time.sleep(0.001)
        finally:
            self.monitor("stop")
        raw = self.read(MAILBOX, MAILBOX_BYTES)
        entry["mailbox_identity"] = identity(raw)
        values = struct.unpack_from("<10Q", raw, 96)
        self.call_count += 1
        entry.update(output_x0_x7=[f"0x{x:016x}" for x in values[:8]],
                     current_el=values[8] >> 2, guest_call_count=values[9])
        require(values[8] in (4, 8) and values[9] == self.call_count,
                "mailbox EL or guest receipt counter differs")
        require(list(values[:8]) == expected, "SMC register result differs: " + name)
        entry["passed"] = True
        return list(values[:8])

    def close(self):
        primary = None
        try:
            if self.process is not None and self.process.poll() is None and hasattr(self, "m"):
                try:
                    self.monitor("quit")
                    self.process.wait(timeout=5)
                except (OSError, ValueError, TimeoutError, subprocess.TimeoutExpired) as exc:
                    primary = str(exc)[:240]
            if self.process is not None and self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=5)
                self.info["forced_cleanup"] = True
        finally:
            for stream in self.streams:
                stream.close()
            for channel in self.channels:
                channel.close()
            self.out.close()
            self.err.close()
            self.sockets.cleanup()
            if self.process is not None:
                self.info["exit_code"] = self.process.returncode
            for name in ("stdout", "stderr"):
                raw = snapshot(self.d / ("qemu." + name), FILE_LIMIT)[0]
                self.info[name] = identity(raw)
                if raw:
                    self.info[name + "_tail"] = raw[-1024:].decode("utf-8", errors="replace")
            if primary is not None:
                self.info["cleanup_error"] = primary


def requests():
    tail = [0x4444444488888888, 0x5555555599999999,
            0x66666666AAAAAAAA, 0x77777777BBBBBBBB]
    result = []
    for name, command, info in (("init", 1, 0x82), ("mem", 2, 3),
                                ("auth", 5, 1), ("shutdown", 6, 1)):
        registers = [0x42000200 | command, info, 9, 0xFFFF0000DEADBEEF, *tail]
        result.append((name, registers, -4))
        bad = list(registers)
        bad[1] ^= 0x100
        result.append((name + "-bad-arginfo", bad, -2))
        foreign = list(registers)
        foreign[2] = 8
        result.append((name + "-foreign-pas", foreign, None))
        narrow = list(registers)
        narrow[0] &= ~0x40000000
        result.append((name + "-smc32-fid", narrow, None))
        atomic = list(registers)
        atomic[0] |= 0x80000000
        result.append((name + "-atomic-fid", atomic, None))
    result += [
        ("unknown-pil-command", [0x420002FE, 0x82, 9, 7, *tail], None),
        ("unknown-sip-service", [0x42000301, 0x82, 9, 7, *tail], None),
        ("wide-function-id", [(1 << 32) | 0x42000201, 0x82, 9, 7, *tail], None),
        ("remote-state-on-excluded", [0x4200010A, 2, 1, 0, *tail], None),
        ("remote-state-off-excluded", [0x4200010A, 2, 0, 0, *tail], None),
        ("repeat-init-after-foreign", [0x42000201, 0x82, 9, 7, *tail], -4),
    ]
    return result


def board_calls(qemu, out, payload, report):
    answers = {}
    for mode in ("absent", "off", "on"):
        rig = Rig(qemu, out / ("board-" + mode), payload, mode, report)
        try:
            mutation = rig.monitor("qom-set", {"path": "/machine", "property": "venus-scm-boundary",
                                               "value": mode != "on"}, error=True)
            require("fixed after CPU creation" in mutation.get("desc", ""),
                    "post-CPU property mutation did not hit the immutable selector gate")
            require(rig.monitor("qom-get", {"path": "/machine", "property": "venus-scm-boundary"})
                    is (mode == "on"), "rejected property mutation changed the selector")
            report["configuration_checks"].append({"mode": mode, "post_cpu_mutation": mutation})
            answers[mode] = []
            for name, registers, status in requests():
                expected = [(MASK64 if status is None or mode != "on" else status & MASK64),
                            *registers[1:]]
                if status is not None and mode == "on":
                    expected[1:4] = [0, 0, 0]
                answers[mode].append(rig.smc(name, registers, expected))
            for name, fid, arg1, result in (
                    ("psci-version", 0x84000000, 0x1111111122222222, 0x10001),
                    ("psci-features-version", 0x8400000A, 0x84000000, 0)):
                registers = [fid, arg1, 0x2222222233333333, 0x3333333344444444,
                             0x4444444455555555, 0x5555555566666666,
                             0x6666666677777777, 0x7777777788888888]
                rig.smc(name, registers, [result, *registers[1:]])
            load = rig.monitor("human-monitor-command", {"command-line": "loadvm owned-nonexistent"})
            require(type(load) is str and len(load.encode("utf-8")) <= 4096 and
                    ((VMSTATE in load) is (mode == "on")),
                    "loadvm did not observe the selected-only unmigratable VMState")
            report["configuration_checks"].append({"mode": mode, "loadvm_reply": load})
        finally:
            rig.close()
        require(rig.info["exit_code"] == 0 and not rig.info.get("forced_cleanup") and
                rig.info["stdout"]["bytes"] == 0 and rig.info["stderr"]["bytes"] == 0,
                "mailbox QEMU did not shut down cleanly")
    require(answers["absent"] == answers["off"], "absent and explicit-off fallback differ")
    report["default_absent_equals_explicit_off"] = True


def rejected_start(qemu, out, report, name, options, expected):
    directory = out / name
    directory.mkdir()
    command = [str(qemu), "-M", "tb371fc,venus-scm-boundary=on" + options,
               "-accel", "tcg,thread=single", "-m", "128M", "-smp", "8",
               "-S", "-display", "none", "-serial", "null", "-monitor", "none"]
    if name == "only-migratable":
        command.append("-only-migratable")
    info = {"name": name, "command": command, "launch_attempted": True, "exit_code": None}
    report["rejected_configurations"].append(info)
    with (directory / "qemu.stdout").open("xb") as output, (directory / "qemu.stderr").open("xb") as error:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=output, stderr=error,
                                timeout=10, preexec_fn=file_limit)
    info["exit_code"] = result.returncode
    raw_out = snapshot(directory / "qemu.stdout", FILE_LIMIT)[0]
    raw_err = snapshot(directory / "qemu.stderr", FILE_LIMIT)[0]
    info.update(stdout=identity(raw_out), stderr=identity(raw_err),
                stderr_tail=raw_err[-1024:].decode("utf-8", errors="replace"))
    require(result.returncode != 0 and not raw_out and expected.encode("ascii") in raw_err,
            "configuration was not rejected at the expected board gate: " + name)


def incoming_block(qemu, out, report):
    # The selected target must reject before reading even this invalid header.
    # The off control demonstrates the different, ordinary stream-error path.
    stream = out / "owned-invalid-migration.bin"
    stream.write_bytes(b"not-vm!\n")
    for mode in ("off", "on"):
        rig = Rig(qemu, out / ("incoming-" + mode), None, mode, report, incoming=True)
        try:
            rig.monitor("migrate-incoming", {"uri": "file:" + str(stream), "exit-on-error": False})
            deadline = time.monotonic() + 5
            while True:
                value = rig.monitor("query-migrate")
                if value.get("status") == "failed":
                    break
                require(time.monotonic() < deadline, "incoming failure did not reach its bounded terminal state")
                time.sleep(0.01)
            message = value.get("error-desc")
            require(type(message) is str and len(message.encode("utf-8")) <= 4096 and
                    ((VMSTATE in message) is (mode == "on")),
                    "incoming did not hit the selected-only load-state blocker")
            report["incoming_checks"].append({"mode": mode, "status": value["status"],
                                              "error": message, "valid_stream_tested": False})
        finally:
            rig.close()
        require(rig.info["exit_code"] == 0 and not rig.info.get("forced_cleanup"),
                "incoming test QEMU did not close cleanly")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--qemu", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    repo, qemu, out = args.repo.resolve(), args.qemu.resolve(), args.out.resolve()
    require(not out.is_relative_to(repo) and not repo.is_relative_to(out),
            "owned test output must be outside the source checkout")
    require(all(len(os.fsencode(path)) <= 1024 for path in (repo, qemu, out)),
            "test path bound exceeded")
    out.mkdir(parents=True, exist_ok=False)
    report = {
        "schema": "tb371fc-venus-scm-board-smoke-v1", "passed": False,
        "synthetic_mailbox_only": True, "linux_guest_executed": False,
        "firmware_input_used": False, "firmware_executed": False,
        "memory_arguments_validated": False, "pas_backend_present": False,
        "native_probe_qualified": False, "pas9_qualified": False,
        "hfi_qualified": False, "physical_or_guest_runtime_qualified": False,
        "successful_migration_or_restore_qualified": False,
        "source_and_qemu_retained": False, "calls": [], "processes": [],
        "configuration_checks": [], "rejected_configurations": [], "incoming_checks": [],
    }
    source_before = qemu_before = None
    try:
        source_before = source_snapshot(repo)
        raw_qemu, qemu_before = snapshot(qemu, 256 * 1024 * 1024)
        require(raw_qemu[:6] == b"\x7fELF\x02\x01", "QEMU must be a real 64-bit little-endian ELF")
        report["sources"] = source_before
        report["qemu"] = qemu_before
        payload, report["payload"] = prepare(out)
        board_calls(qemu, out, payload, report)
        rejected_start(qemu, out, report, "secure-el3", ",secure-el3=on",
                       "venus-scm-boundary requires secure-el3=off")
        rejected_start(qemu, out, report, "only-migratable", "", MIGRATION_REASON)
        incoming_block(qemu, out, report)
        require(len(report["calls"]) == 84 and all(row["passed"] for row in report["calls"]),
                "fixed board-call inventory differs")
        report["passed"] = True
    except Exception as exc:
        report["error"] = type(exc).__name__ + ": " + str(exc)[:1024]
    finally:
        try:
            require(source_before is not None and qemu_before is not None and
                    source_snapshot(repo) == source_before and
                    snapshot(qemu, 256 * 1024 * 1024)[1] == qemu_before,
                    "source or QEMU final named-file retention failed")
            report["source_and_qemu_retained"] = True
        except Exception as exc:
            report["passed"] = False
            report["retention_error"] = type(exc).__name__ + ": " + str(exc)[:1024]
        call_count = len(report["calls"])
        last_call = report["calls"][-1] if report["calls"] else None
        encoded = (json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
        if len(encoded) > REPORT_LIMIT:
            report["passed"] = False
            report["report_budget_error"] = "128 KiB report budget exceeded"
            omitted = report.pop("calls")
            report["omitted_calls"] = {"count": len(omitted),
                                       **identity(json.dumps(omitted, sort_keys=True).encode("utf-8"))}
            encoded = (json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
        require(len(encoded) <= REPORT_LIMIT, "finite failure report budget exceeded")
        (out / "report.json").write_bytes(encoded)
    summary = {"passed": report["passed"], "report": str(out / "report.json"),
               "calls": call_count,
               "source_and_qemu_retained": report["source_and_qemu_retained"],
               "last_call": None if last_call is None else {
                   key: last_call[key] for key in (
                       "mode", "name", "passed", "input_x0_x7", "output_x0_x7",
                       "current_el", "guest_call_count") if key in last_call}}
    summary.update({key: report[key][:512] for key in (
        "error", "retention_error", "report_budget_error") if key in report})
    print(json.dumps(summary))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
