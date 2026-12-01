#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Realize a two-CPU Cortex-A77 virt machine under TCG and check it via QMP.

This is a machine-admission and lifecycle regression. The CPUs remain stopped;
no guest kernel, firmware boot, or tablet behavior is qualified by this test.
"""

import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import time


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


class QMP:
    def __init__(self, process, raw, requests):
        self.process = process
        self.raw = raw
        self.requests = requests
        self.buffer = b""
        self.sequence = 0

    def receive(self, deadline):
        while b"\n" not in self.buffer:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("QMP response deadline expired")
            if not select.select([self.process.stdout], [], [], remaining)[0]:
                raise TimeoutError("QMP response deadline expired")
            chunk = os.read(self.process.stdout.fileno(), 65536)
            if not chunk:
                raise EOFError("QEMU closed QMP before the expected response")
            self.raw.write(chunk)
            self.raw.flush()
            self.buffer += chunk
        line, self.buffer = self.buffer.split(b"\n", 1)
        return json.loads(line)

    def command(self, name, deadline, arguments=None):
        self.sequence += 1
        request = {"execute": name, "id": self.sequence}
        if arguments is not None:
            request["arguments"] = arguments
        encoded = (json.dumps(request, sort_keys=True) + "\n").encode()
        self.requests.write(encoded)
        self.requests.flush()
        self.process.stdin.write(encoded)
        self.process.stdin.flush()
        while True:
            reply = self.receive(deadline)
            if "event" in reply:
                continue
            if reply.get("id") != self.sequence:
                raise RuntimeError(f"unexpected QMP response: {reply!r}")
            if "error" in reply:
                raise RuntimeError(f"{name}: {reply['error']!r}")
            if "return" not in reply:
                raise RuntimeError(f"{name}: missing QMP return")
            return reply["return"]

    def drain_after_exit(self):
        # The process has been reaped, so this reads retained output, not a
        # second protocol conversation with an unbounded live producer.
        while select.select([self.process.stdout], [], [], 0)[0]:
            chunk = os.read(self.process.stdout.fileno(), 65536)
            if not chunk:
                break
            self.raw.write(chunk)
        self.raw.flush()


def clean_up(process, qmp, negotiated, normal_quit):
    cleanup = {"normal_qmp_quit": normal_quit, "forced_signals": []}
    if process.poll() is None and negotiated and not normal_quit:
        try:
            qmp.command("quit", time.monotonic() + 3)
            cleanup["cleanup_qmp_quit"] = True
        except Exception as error:
            cleanup["cleanup_qmp_quit_error"] = str(error)
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            if process.poll() is not None:
                break
            cleanup["forced_signals"].append(sig.name)
            os.killpg(process.pid, sig)
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                continue
    cleanup["exit_code"] = process.poll()
    cleanup["reaped"] = cleanup["exit_code"] is not None
    try:
        waited = os.waitpid(process.pid, os.WNOHANG)
        cleanup["waitpid_echild"] = False
        cleanup["unexpected_waitpid"] = list(waited)
    except ChildProcessError:
        cleanup["waitpid_echild"] = True
    try:
        os.killpg(process.pid, 0)
        cleanup["process_group_empty"] = False
    except ProcessLookupError:
        cleanup["process_group_empty"] = True
    if cleanup["reaped"]:
        qmp.drain_after_exit()
    return cleanup


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--loader", type=Path,
                        help="optional explicit ELF loader for an archived binary")
    parser.add_argument("--library-path", type=Path,
                        help="ordinary-file runtime closure used with --loader")
    parser.add_argument("--timeout-seconds", type=float, default=30)
    args = parser.parse_args()
    if bool(args.loader) != bool(args.library_path):
        parser.error("--loader and --library-path must be given together")
    if not 0 < args.timeout_seconds <= 60:
        parser.error("--timeout-seconds must be greater than zero and at most 60")
    args.qemu = args.qemu.resolve(strict=True)
    args.output = args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=False)
    prefix = []
    inputs = [args.qemu, Path(__file__).resolve()]
    if args.loader:
        args.loader = args.loader.resolve(strict=True)
        args.library_path = args.library_path.resolve(strict=True)
        prefix = [str(args.loader), "--inhibit-cache", "--library-path",
                  str(args.library_path)]
        inputs += [args.loader]
        for path in sorted(args.library_path.iterdir()):
            if path.is_symlink() or not path.is_file():
                parser.error("the supplied runtime closure must contain regular files")
            inputs.append(path)
    command = prefix + [
        str(args.qemu), "-M", "virt,gic-version=3",
        "-cpu", "cortex-a77", "-accel", "tcg,thread=single",
        "-smp", "2", "-m", "128M", "-nodefaults",
        "-display", "none", "-serial", "none", "-monitor", "none",
        "-S", "-qmp", "stdio",
    ]
    receipt = {
        "schema": "tb371fc-a77-virt-realization-v1",
        "scope": "TCG AArch64 virt/GICv3; two stopped Cortex-A77 CPU objects",
        "guest_executed": False,
        "started_utc": utc_now(),
        "command": command,
        "qemu": str(args.qemu),
        "qemu_sha256": sha256(args.qemu),
        "inputs_before": {str(p): sha256(p) for p in sorted(set(inputs))},
        "passed": False,
    }
    (args.output / "command.json").write_text(
        json.dumps(command, indent=2) + "\n")
    process = None
    qmp = None
    pidfd = None
    negotiated = False
    normal_quit = False
    checks_completed = False
    start = time.monotonic()
    with (args.output / "qemu.stderr").open("wb") as stderr, \
         (args.output / "qmp.stdout").open("wb") as raw, \
         (args.output / "qmp-requests.jsonl").open("wb") as requests:
        try:
            process = subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=stderr, start_new_session=True, bufsize=0)
            receipt["pid"] = process.pid
            qmp = QMP(process, raw, requests)
            try:
                pidfd = os.pidfd_open(process.pid)
            except (AttributeError, OSError) as error:
                receipt["pidfd_open_error"] = str(error)
            deadline = time.monotonic() + args.timeout_seconds
            receipt["greeting"] = qmp.receive(deadline)
            if "QMP" not in receipt["greeting"]:
                raise RuntimeError("QMP greeting missing")
            qmp.command("qmp_capabilities", deadline)
            negotiated = True
            cpus = qmp.command("query-cpus-fast", deadline)
            receipt["cpus"] = cpus
            if len(cpus) != 2 or {c.get("cpu-index") for c in cpus} != {0, 1}:
                raise RuntimeError("virt did not realize exactly CPU indices 0 and 1")
            paths = [c.get("qom-path") for c in cpus]
            if any(not isinstance(p, str) or not p for p in paths) or len(set(paths)) != 2:
                raise RuntimeError("the two CPUs do not have distinct QOM objects")
            if any(c.get("target") != "aarch64" for c in cpus):
                raise RuntimeError("a realized CPU is not AArch64")
            receipt["cpu_types"] = {
                path: qmp.command("qom-get", deadline,
                                  {"path": path, "property": "type"})
                for path in paths
            }
            if set(receipt["cpu_types"].values()) != {"cortex-a77-arm-cpu"}:
                raise RuntimeError("a realized CPU is not Cortex-A77")
            status = qmp.command("query-status", deadline)
            receipt["status"] = status
            if status.get("running") is not False or status.get("status") not in {
                    "prelaunch", "paused"}:
                raise RuntimeError("the machine is not stopped before guest execution")
            checks_completed = True
            qmp.command("quit", deadline)
            normal_quit = True
        except Exception as error:
            receipt["error"] = f"{type(error).__name__}: {error}"
        finally:
            if process is not None:
                try:
                    receipt["cleanup"] = clean_up(
                        process, qmp, negotiated, normal_quit)
                except Exception as error:
                    receipt["cleanup_error"] = f"{type(error).__name__}: {error}"
                if pidfd is not None:
                    receipt["pidfd_exited"] = bool(
                        select.select([pidfd], [], [], 0)[0])
                    os.close(pidfd)
                process.stdin.close()
                process.stdout.close()
    receipt["inputs_after"] = {str(p): sha256(p) for p in sorted(set(inputs))}
    receipt["inputs_unchanged"] = receipt["inputs_before"] == receipt["inputs_after"]
    cleanup = receipt.get("cleanup", {})
    receipt["passed"] = (
        checks_completed and receipt["inputs_unchanged"] and
        cleanup.get("normal_qmp_quit") is True and
        cleanup.get("exit_code") == 0 and cleanup.get("reaped") is True and
        cleanup.get("waitpid_echild") is True and
        cleanup.get("process_group_empty") is True and
        not cleanup.get("forced_signals") and "cleanup_error" not in receipt and
        (pidfd is None or receipt.get("pidfd_exited") is True)
    )
    receipt["raw_files"] = {
        name: {"bytes": (args.output / name).stat().st_size,
               "sha256": sha256(args.output / name)}
        for name in ("qemu.stderr", "qmp.stdout", "qmp-requests.jsonl",
                     "command.json")
    }
    receipt["elapsed_seconds"] = round(time.monotonic() - start, 6)
    receipt["finished_utc"] = utc_now()
    (args.output / "result.json").write_text(
        json.dumps(receipt, indent=2, sort_keys=True) + "\n")
    if receipt["passed"]:
        print("PASS virt/GICv3: two stopped Cortex-A77 CPUs; QMP quit and reap")
    else:
        print(json.dumps({"passed": False, "error": receipt.get("error"),
                          "cleanup": cleanup}), file=sys.stderr)
    return 0 if receipt["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
