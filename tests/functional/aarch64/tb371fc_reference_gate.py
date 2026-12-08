#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Shared TCG/VMState scaffolding for the TB371FC GENI reference gates.

The nb7vpq904m (SE15), tfa9894 (SE15), kbd-hid (SE13), ctn730 (SE1), smb1396
(SE2) and ps5169 stock-seq (SE9) gates differ only in the firmware that runs
inside the guest and in the properties each gate snapshots.  The flat-binary assembler, the short-path QMP wrapper, the mailbox
polling, the rejected-incoming helper and the TAP/JSON report plumbing were
byte-identical copies, and a fix to one did not reach the others.

Gates are expected to run from this directory (``python3 test_<name>.py``),
which puts the module on sys.path.  They need aarch64-linux-gnu binutils on
PATH and a QEMU built with --with-devices-aarch64=tb371fc.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import tempfile
import time
import traceback

if not __debug__:
    raise SystemExit("Acceptance requires assertions; do not use Python -O.")

# Both the SE15 and SE13 gates hand the guest a single 4 KiB-ish mailbox page
# and load the flat binary at the start of RAM.
MAILBOX_ADDR = 0x81000000
ENTRY_ADDR = 0x80200000


def sha256_file(path: Path | str) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def file_uri_args(path: Path) -> dict:
    return {
        "channels": [{
            "channel-type": "main",
            "addr": {"transport": "file", "filename": str(path), "offset": 0},
        }]
    }


def assemble_flat_binary(asm_source: str, out_dir: Path, stem: str) -> Path:
    asm_path = out_dir / f"{stem}.S"
    obj_path = out_dir / f"{stem}.o"
    bin_path = out_dir / f"{stem}.bin"
    asm_path.write_text(asm_source)
    subprocess.run(
        ["aarch64-linux-gnu-as", "-march=armv8-a",
         "-o", str(obj_path), str(asm_path)],
        check=True,
    )
    subprocess.run(
        ["aarch64-linux-gnu-objcopy", "-O", "binary", "-j", ".text",
         str(obj_path), str(bin_path)],
        check=True,
    )
    relocs = subprocess.check_output(
        ["aarch64-linux-gnu-readelf", "-r", str(obj_path)],
        text=True,
        env={**os.environ, "LC_ALL": "C"},
    )
    assert "There are no relocations" in relocs, relocs
    return bin_path


class ShortQmpVm:
    """QEMU wrapper using a short /tmp/<prefix>_* AF_UNIX socket (< 40 bytes)."""

    def __init__(
        self,
        qemu: str,
        machine: str,
        log_dir: Path,
        label: str,
        *,
        globals_: tuple[str, ...] = (),
        bin_path: Path | None = None,
        incoming_defer: bool = False,
        enable_gdb: bool = False,
        sock_prefix: str = "ref",
    ):
        self.label = label
        self.log_dir = log_dir
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.stderr_path = self.log_dir / "qemu.stderr"
        self.sock_dir = tempfile.TemporaryDirectory(dir="/tmp",
                                                    prefix=f"{sock_prefix}_")
        self.sock_path = Path(self.sock_dir.name) / "q.s"
        self.gdb_path = Path(self.sock_dir.name) / "g.s"
        assert len(str(self.sock_path)) < 64, str(self.sock_path)

        cmd = [
            qemu,
            "-M", machine,
            "-accel", "tcg",
            "-m", "128M",
            "-smp", "8",
            "-S",
            "-display", "none",
            "-serial", "null",
            "-monitor", "none",
            "-qmp", f"unix:{self.sock_path},server=on,wait=off",
            "-d", "unimp,guest_errors",
        ]
        for g in globals_:
            cmd.extend(["-global", g])
        if bin_path is not None:
            cmd.extend([
                "-device",
                f"loader,file={bin_path},addr={ENTRY_ADDR:#x},"
                "cpu-num=0,force-raw=on",
            ])
        if incoming_defer:
            cmd.extend(["-incoming", "defer"])
        if incoming_defer or enable_gdb:
            cmd.extend(["-gdb", f"unix:{self.gdb_path},server=on,wait=off"])

        self.stderr_fh = self.stderr_path.open("wb")
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=self.stderr_fh,
        )
        self.events: list[dict] = []
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(20.0)
        deadline = time.monotonic() + 20.0
        while True:
            try:
                self.sock.connect(str(self.sock_path))
                break
            except (FileNotFoundError, ConnectionRefusedError):
                if self.proc.poll() is not None:
                    raise RuntimeError(
                        f"{label} exited early ({self.proc.returncode}): "
                        f"{self.stderr_text()}"
                    )
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Timed out connecting QMP for {label}")
                time.sleep(0.02)
        self.stream = self.sock.makefile("rb")
        greeting = json.loads(self.stream.readline())
        assert "QMP" in greeting, greeting
        self.cmd("qmp_capabilities")

    def stderr_text(self) -> str:
        if not self.stderr_fh.closed:
            self.stderr_fh.flush()
        return self.stderr_path.read_text(errors="replace")

    def cmd(self, execute: str, arguments: dict | None = None):
        payload: dict = {"execute": execute}
        if arguments is not None:
            payload["arguments"] = arguments
        self.sock.sendall((json.dumps(payload) + "\n").encode())
        while True:
            line = self.stream.readline()
            if not line:
                raise RuntimeError(
                    f"QMP EOF on {self.label} ({execute}): {self.stderr_text()}"
                )
            msg = json.loads(line)
            if "event" in msg:
                self.events.append(msg)
                continue
            if "error" in msg:
                raise RuntimeError(f"QMP {execute} error: {msg['error']}")
            return msg["return"]

    def qom_get(self, path: str, prop: str):
        return self.cmd("qom-get", {"path": path, "property": prop})

    def qom_set(self, path: str, prop: str, value):
        return self.cmd("qom-set", {"path": path, "property": prop, "value": value})

    def read_ram_bytes(self, addr: int, size: int) -> bytes:
        dump = self.log_dir / "ram_dump.bin"
        self.cmd("pmemsave", {"val": addr, "size": size, "filename": str(dump)})
        raw = dump.read_bytes()
        assert len(raw) == size, len(raw)
        return raw

    def read_ram_words(self, addr: int, count: int) -> tuple[int, ...]:
        raw = self.read_ram_bytes(addr, count * 4)
        return struct.unpack(f"<{count}I", raw)

    def wait_mailbox_magic(self, expected_magic: int, timeout: float = 20.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            magic = self.read_ram_words(MAILBOX_ADDR, 1)[0]
            if magic == expected_magic:
                return
            time.sleep(0.01)
        got = self.read_ram_words(MAILBOX_ADDR, 8)
        raise TimeoutError(
            f"{self.label}: timed out waiting for {expected_magic:#x}, "
            f"got {[hex(x) for x in got]}, stderr={self.stderr_text()}"
        )

    def wait_incoming_done(self, timeout: float = 20.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            st = self.cmd("query-status").get("status")
            if st != "inmigrate":
                assert st == "paused", st
                return
            time.sleep(0.02)
        raise TimeoutError(f"Incoming timed out on {self.label}")

    def write_ram_u32_gdb(self, addr: int, val: int) -> None:
        le_hex = struct.pack("<I", val).hex()
        body = f"M{addr:x},4:{le_hex}"
        csum = sum(body.encode()) & 0xFF
        pkt = f"+${body}#{csum:02x}".encode()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as gs:
            gs.settimeout(5.0)
            gs.connect(str(self.gdb_path))
            gs.sendall(pkt)
            resp = b""
            while b"#" not in resp:
                resp += gs.recv(64)
            assert b"$OK#9a" in resp, resp
            gs.sendall(b"+$D#44")
            resp = b""
            while b"#" not in resp:
                resp += gs.recv(64)
            gs.sendall(b"+")

    def wait_migration_done(self, timeout: float = 20.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            info = self.cmd("query-migrate")
            status = info.get("status")
            if status == "completed":
                return info
            if status in ("failed", "cancelled"):
                raise RuntimeError(f"Migration failed on {self.label}: {info}")
            time.sleep(0.02)
        raise TimeoutError(f"Migration timed out on {self.label}")

    def close(self, cleanup: list[dict], expected_exit: int = 0) -> None:
        if self.proc.poll() is None and expected_exit == 0:
            try:
                self.cmd("quit")
            except Exception:
                pass
        try:
            self.stream.close()
        except Exception:
            pass
        try:
            self.sock.close()
        except Exception:
            pass
        forced = False
        try:
            self.proc.wait(timeout=10.0)
        except subprocess.TimeoutExpired:
            forced = True
            self.proc.kill()
            self.proc.wait()
        self.stderr_fh.close()
        self.sock_dir.cleanup()
        rec = {
            "fixture": self.label,
            "exit_code": self.proc.returncode,
            "expected_exit_code": expected_exit,
            "forced": forced,
        }
        cleanup.append(rec)
        assert not forced, rec
        assert self.proc.returncode == expected_exit, (rec, self.stderr_text())


def assert_geni_done(status: int, label: str) -> None:
    """Verify M_DONE with zero GENI error bits and clean post-drain RX FIFO."""
    assert (status & 0x000007FE) == 0, (label, hex(status))
    assert (status & 1) == 1, (label, hex(status))
    assert (status & ~0x0C000001) == 0, (label, hex(status))
    assert status == 1, (label, hex(status))


def expect_rejected_incoming(
    qemu: str,
    machine: str,
    mig_file: Path,
    log_dir: Path,
    label: str,
    expected_err_substr: str,
    cleanup: list[dict],
    *,
    globals_: tuple[str, ...] = (),
    verify_stream_unchanged: bool = False,
) -> dict:
    """Load a stream that must be refused, and require the diagnostic why.

    Diagnostic text reaches stderr from the device, from the migration code
    or from QMP, so all three are searched.  With ``verify_stream_unchanged``
    the file must also be untouched afterwards -- a rejected stream is read,
    not rewritten.
    """
    before_sha = sha256_file(mig_file)
    vm = ShortQmpVm(qemu, machine, log_dir, label, globals_=globals_,
                    incoming_defer=True)
    err_seen = ""
    try:
        try:
            vm.cmd("migrate-incoming", file_uri_args(mig_file))
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline and vm.proc.poll() is None:
                time.sleep(0.02)
        except Exception as exc:
            err_seen = str(exc)
    finally:
        vm.close(cleanup, expected_exit=1)
    combined = vm.stderr_text() + "\n" + err_seen
    assert expected_err_substr in combined, (label, expected_err_substr, combined)
    stream_unchanged = None
    if verify_stream_unchanged:
        stream_unchanged = sha256_file(mig_file) == before_sha
        assert stream_unchanged, label
    return {
        "case": label,
        "machine": machine,
        "globals": list(globals_),
        "expected_substring": expected_err_substr,
        "stream_unchanged": stream_unchanged,
        "exit_code": 1,
    }


def assert_gates(checks: list[dict], gates: tuple[str, ...]) -> None:
    """Check what a hand-maintained count cannot: which gates actually ran.

    A gate that silently stops recording is a failure, and so is one added
    without being named in the caller's ``GATES``.
    """
    names = tuple(chk["name"] for chk in checks)
    assert names == gates, (names, gates)


def run_main(
    run_all_checks,
    *,
    schema: str,
    description: str,
    report_flags: dict,
    tmp_prefix: str,
) -> int:
    """TAP on stdout with no --out, JSON report under --out otherwise."""
    precache = os.environ.get("QEMU_TEST_PRECACHE")
    if precache:
        Path(precache).parent.mkdir(parents=True, exist_ok=True)
        Path(precache).touch()
        return 0

    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--qemu", default=os.environ.get("QEMU_TEST_QEMU_BINARY"))
    parser.add_argument("--out", default=None)
    args, _ = parser.parse_known_args()
    if not args.qemu:
        raise SystemExit("Specify --qemu or set QEMU_TEST_QEMU_BINARY")

    tap_mode = args.out is None
    started = time.monotonic()

    if tap_mode:
        with tempfile.TemporaryDirectory(dir="/tmp",
                                         prefix=f"{tmp_prefix}_out_") as tmp_out:
            report = run_all_checks(args.qemu, Path(tmp_out))
            print("TAP version 13")
            print(f"1..{report['check_count']}")
            for idx, chk in enumerate(report["checks"], start=1):
                print(f"ok {idx} - {chk['name']}")
        return 0

    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    report: dict = {
        "schema": schema,
        "passed": False,
        "started_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "checks": [],
        "guest_cpu_executed": True,
        "synthetic_reference_only": True,
        **report_flags,
    }
    try:
        report.update(run_all_checks(args.qemu, out))
    except BaseException:
        report["passed"] = False
        report["failure"] = traceback.format_exc()
    report["elapsed_seconds"] = round(time.monotonic() - started, 6)
    report["check_count"] = len(report["checks"])
    (out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    print(
        json.dumps({
            k: report.get(k)
            for k in ("passed", "check_count", "elapsed_seconds", "failure")
        }),
        flush=True,
    )
    return 0 if report["passed"] else 1
