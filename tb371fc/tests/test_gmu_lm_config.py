#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check real GMU MMIO configuration storage without assuming silicon reset values."""
import argparse
import hashlib
import json
from pathlib import Path
import socket
import subprocess
import time
import traceback

from test_gmu_core_fw_start import QMP, child_limits, digest, sha256_argument

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--qemu", required=True)
    ap.add_argument("--qemu-sha256", required=True, type=sha256_argument)
    ap.add_argument("--firmware", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    qemu = Path(args.qemu).resolve(strict=True)
    firmware = Path(args.firmware).resolve(strict=True)
    if digest(qemu) != args.qemu_sha256:
        ap.error("QEMU SHA256 mismatch")
    if digest(firmware) != "df79fa8482fcc7587bb239b9c9e2b24bce4729893b990fe3f82b30da8175b01c":
        ap.error("unexpected original GMU firmware input")
    out = Path(args.out).resolve()
    if len(str(out / "qmp.sock").encode()) >= 104:
        ap.error("output path too long for Unix socket")
    out.mkdir(parents=True, exist_ok=False)
    result = {"passed": False, "checks": [], "scope": "disabled LM configuration state only",
              "silicon_reset_values_observed": False, "qemu_sha256": args.qemu_sha256}
    proc = qmp = qtest = qsock = qsfile = None
    def check(name, value, detail=None):
        result["checks"].append({"name": name, "passed": bool(value), "detail": detail})
        assert value, (name, detail)
    try:
        command = [str(qemu), "-M", "tb371fc-gmu-harness", "-m", "64M",
                   "-kernel", str(firmware), "-display", "none", "-serial", "none",
                   "-monitor", "none", "-S",
                   "-qtest", f"unix:{out}/qtest.sock,server=on,wait=off",
                   "-qmp", f"unix:{out}/qmp.sock,server=on,wait=off",
                   "-d", "unimp,guest_errors", "-D", str(out / "trace.log")]
        result["command"] = command
        with (out / "stderr.log").open("wb") as stderr:
            proc = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=stderr,
                                    preexec_fn=child_limits)
            def connect(path):
                sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                sock.settimeout(3)
                end = time.monotonic() + 5
                while True:
                    try:
                        sock.connect(str(path))
                        return sock
                    except (FileNotFoundError, ConnectionRefusedError):
                        if proc.poll() is not None or time.monotonic() >= end:
                            sock.close()
                            raise RuntimeError("QEMU socket unavailable")
                        time.sleep(0.02)
            qtest = connect(out / "qtest.sock")
            qsfile = qtest.makefile("r")
            qsock = connect(out / "qmp.sock")
            qmp = QMP(qsock)
            qmp.receive(2)
            qmp.call("qmp_capabilities")
            def query(cmd):
                qtest.sendall(cmd.encode() + b"\n")
                line = qsfile.readline().strip()
                assert line.startswith("OK"), line
                return line.split()[1:]
            def rd(reg):
                return int(query(f"readl {0x18000000 + reg * 4:#x}")[0], 0)
            def wr(reg, value):
                query(f"writel {0x18000000 + reg * 4:#x} {value:#x}")
            def trace():
                return (out / "trace.log").read_text()
            first = 0x1f966
            start = len(trace())
            for reg in range(first, first + 6):
                rd(reg)
            log = trace()[start:]
            check("all-reset-reads-are-explicitly-unsupported",
                  all(f"unsupported host read reg={reg:#x}" in log for reg in range(first, first + 6)))
            patterns = [0x2468ace0, 0x10293846, 0, 0xdeadbeef, 0x01234567, 0x89abcdef]
            for i, value in enumerate(patterns):
                wr(first + i, value)
            check("all-six-written-values-retained",
                  [rd(first + i) for i in range(6)] == patterns)
            start = len(trace())
            for i in range(2):
                wr(first + i, patterns[i] | 1)
            wr(first + 2, 1)
            log = trace()[start:]
            check("unsupported-enable-and-third-word-writes-fault",
                  all(f"unsupported host write reg={first+i:#x}" in log for i in range(3)))
            check("rejected-writes-do-not-modify-state",
                  [rd(first + i) for i in range(6)] == patterns)
            # IRQ routing setup is unrelated to validity of stored LM words.
            wr(0x1f80f, 0)
            check("irq-disable-preserves-configurations",
                  [rd(first + i) for i in range(6)] == patterns)
            start = len(trace())
            for reg in [first - 1, first + 6]:
                rd(reg)
                wr(reg, 0)
            log = trace()[start:]
            check("adjacent-controls-and-unknown-registers-still-fault",
                  all(f"unsupported host {op} reg={reg:#x}" in log
                      for reg in [first - 1, first + 6] for op in ["read", "write"]))
            qmp.call("system_reset")
            start = len(trace())
            for reg in range(first, first + 6):
                rd(reg)
            log = trace()[start:]
            check("reset-invalidates-all-six-words",
                  all(f"unsupported host read reg={reg:#x}" in log for reg in range(first, first + 6)))
            qmp.call("quit")
            proc.wait(timeout=5)
            check("qemu-clean-exit", proc.returncode == 0, proc.returncode)
            result["passed"] = True
    except Exception as error:
        result["error"] = repr(error)
        traceback.print_exc()
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2)
        if qsfile:
            qsfile.close()
        for sock in [qtest, qsock]:
            if sock:
                sock.close()
        if qmp:
            (out / "qmp.json").write_text(json.dumps(qmp.commands, indent=2) + "\n")
        (out / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))
    return 0 if result["passed"] else 1

if __name__ == "__main__":
    raise SystemExit(main())
