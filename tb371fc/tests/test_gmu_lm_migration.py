#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Actual LM migration: legacy compatibility, optional state, stale-state clearing."""
import argparse
import json
from pathlib import Path
import socket
import subprocess
import time
import traceback

from test_gmu_core_fw_start import QMP, child_limits, digest, sha256_argument

FIRST = 0x1f966
PATTERNS = [0x2468ace0, 0x10293846, 0, 0xdeadbeef, 0x01234567, 0x89abcdef]
MACHINE = "tb371fc,rpmh-profile=reference,rpmh-boot-configured=off,ufs-enabled=off"


class Rig:
    def __init__(self, binary, directory, incoming=False):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=False)
        self.sockets = []
        self.qmp = self.qfile = self.proc = None
        self.stderr = (self.directory / "stderr.log").open("wb")
        self.trace_path = self.directory / "trace.log"
        self.command = [str(binary), "-M", MACHINE, "-accel", "qtest", "-m", "128M",
                        "-display", "none", "-serial", "none", "-monitor", "none", "-S",
                        "-qtest", f"unix:{self.directory}/qtest.sock,server=on,wait=off",
                        "-qtest-log", "/dev/null",
                        "-qmp", f"unix:{self.directory}/qmp.sock,server=on,wait=off",
                        "-d", "unimp,guest_errors", "-D", str(self.trace_path)]
        if incoming:
            self.command += ["-incoming", "defer"]
        try:
            self.proc = subprocess.Popen(self.command, stdin=subprocess.DEVNULL,
                                         stdout=subprocess.DEVNULL, stderr=self.stderr,
                                         preexec_fn=child_limits)
            self.qtest = self.connect("qtest.sock")
            self.qfile = self.qtest.makefile("r")
            self.qmp = QMP(self.connect("qmp.sock"))
            assert "QMP" in self.qmp.receive(3)
            self.qmp.call("qmp_capabilities")
        except BaseException:
            self.close()
            raise

    def connect(self, name):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(3)
        self.sockets.append(sock)
        end = time.monotonic() + 10
        while True:
            try:
                sock.connect(str(self.directory / name))
                return sock
            except (FileNotFoundError, ConnectionRefusedError):
                if self.proc.poll() is not None or time.monotonic() >= end:
                    raise RuntimeError("QEMU socket unavailable: " + str(self.directory))
                time.sleep(0.02)

    def query(self, command):
        self.qtest.sendall(command.encode() + b"\n")
        line = self.qfile.readline().strip()
        assert line.startswith("OK"), line
        return line.split()[1:]

    def write(self, index, value):
        self.query(f"writel {0x03d00000 + (FIRST + index) * 4:#x} {value:#x}")

    def read(self, index):
        return int(self.query(f"readl {0x03d00000 + (FIRST + index) * 4:#x}")[0], 0)

    def trace(self):
        return self.trace_path.read_text()

    def assert_state(self, expected):
        before = len(self.trace())
        actual = [self.read(i) for i in range(6)]
        log = self.trace()[before:]
        for i in range(6):
            fault = f"unsupported host read reg={FIRST + i:#x}" in log
            if i in expected:
                assert not fault and actual[i] == expected[i], (i, actual, log)
            else:
                assert fault, (i, actual, log)
        return {"valid_values": {hex(FIRST + i): v for i, v in expected.items()},
                "unknown_reads_faulted": [hex(FIRST + i) for i in range(6) if i not in expected]}

    def close(self):
        if self.proc and self.proc.poll() is None:
            try:
                if self.qmp:
                    self.qmp.call("quit")
                    self.proc.wait(timeout=5)
            except (EOFError, RuntimeError, TimeoutError, OSError, subprocess.TimeoutExpired):
                pass
            if self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=3)
        if self.qmp:
            (self.directory / "qmp.json").write_text(json.dumps(self.qmp.commands, indent=2) + "\n")
        if self.qfile:
            self.qfile.close()
        for sock in self.sockets:
            sock.close()
        self.stderr.close()


def transfer(source, target, directory):
    uri = "unix:" + str(directory / "migrate.sock")
    target.qmp.call("migrate-incoming", {"uri": uri})
    source.qmp.call("migrate", {"uri": uri})
    end = time.monotonic() + 30
    while time.monotonic() < end:
        state = source.qmp.call("query-migrate")
        if state.get("status") in ("completed", "failed"):
            break
        time.sleep(0.02)
    assert state.get("status") == "completed", state
    while time.monotonic() < end:
        target_state = target.qmp.call("query-status")
        if target_state["status"] != "inmigrate":
            break
        time.sleep(0.02)
    assert target_state["status"] != "inmigrate" and not target_state["running"], target_state
    return state


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--qemu", required=True)
    ap.add_argument("--qemu-sha256", required=True, type=sha256_argument)
    ap.add_argument("--legacy-qemu", required=True)
    ap.add_argument("--legacy-qemu-sha256", required=True, type=sha256_argument)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    binary = Path(args.qemu).resolve(strict=True)
    legacy = Path(args.legacy_qemu).resolve(strict=True)
    for path, sha in [(binary, args.qemu_sha256), (legacy, args.legacy_qemu_sha256)]:
        if digest(path) != sha:
            ap.error("binary SHA256 mismatch: " + str(path))
    out = Path(args.out).resolve()
    if len(str(out / "old-to-new/target/qtest.sock").encode()) >= 104:
        ap.error("output path too long for Unix socket")
    out.mkdir(parents=True, exist_ok=False)
    result = {"passed": False, "cases": [], "qemu_sha256": args.qemu_sha256,
              "legacy_qemu_sha256": args.legacy_qemu_sha256,
              "scope": "actual component migration with ufs-enabled=off; no firmware startup"}
    try:
        for name, src_binary, dst_binary, written, prime_target in [
            ("new-to-old", binary, legacy, {}, False),
            ("old-to-new", legacy, binary, {}, True),
            ("sparse-valid", binary, binary, {0: PATTERNS[0], 3: PATTERNS[3]}, True),
            ("all-valid", binary, binary, dict(enumerate(PATTERNS)), False),
        ]:
            source = target = None
            directory = out / name
            directory.mkdir()
            try:
                source = Rig(src_binary, directory / "source")
                target = Rig(dst_binary, directory / "target", incoming=True)
                if prime_target:
                    for i, value in enumerate(PATTERNS):
                        target.write(i, value)
                    target.assert_state(dict(enumerate(PATTERNS)))
                for i, value in written.items():
                    source.write(i, value)
                source.assert_state(written)
                migration = transfer(source, target, directory)
                state = target.assert_state(written)
                result["cases"].append({"name": name, "passed": True,
                                        "target_primed_before_load": prime_target,
                                        "migration": migration, "state": state,
                                        "source_command": source.command,
                                        "target_command": target.command})
            finally:
                if source:
                    source.close()
                if target:
                    target.close()
        result["passed"] = True
    except Exception as error:
        result["error"] = repr(error)
        traceback.print_exc()
    finally:
        (out / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
