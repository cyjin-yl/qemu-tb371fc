#!/usr/bin/env python3
"""Actual UFS RPMB UPIU/PRDT/SMMU, durable restart and snapshot rejection tests.

Only new private media are used. No original LUN, tablet or TEE is accessed.
Keys are generated at runtime and never included in logs or JSON receipts.
"""
# SPDX-License-Identifier: GPL-2.0-or-later
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import struct
import subprocess
import time
import traceback

from test_ufs_migration import UFSRig, setup, APPS, CB, TABLE, PTE_RW
from test_ufs_sm8250 import connect, HCI, DATA, UTRL, CMD
from test_ufs_rpmb_core import frame, signed, decode, authenticated


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class RpmbRig(UFSRig):
    def __init__(self, qemu, directory, disk, backend=None, incoming=False):
        self.d, self.disk = directory, disk
        self.irq, self.events, self.connections = {}, [], []
        self.cleanup = {"quit_acknowledged": False, "reaped": False,
                        "terminate_used": False, "kill_used": False}
        self.data_iova = None
        self.log = (directory / "qemu.stderr").open("wb")
        self.cmd = [str(qemu), "-M", "tb371fc", "-accel", "qtest", "-m", "128M",
                    "-display", "none", "-serial", "null", "-monitor", "none", "-S",
                    "-qtest", f"unix:{directory}/qt,server=on,wait=off",
                    "-qtest-log", "/dev/null",
                    "-qmp", f"unix:{directory}/qm,server=on,wait=off",
                    "-blockdev", f"driver=file,node-name=file0,filename={disk}",
                    "-blockdev", "driver=qcow2,node-name=disk0,file=file0",
                    "-device", "ufs-lu,bus=ufs0,drive=disk0,lun=0",
                    "-d", "guest_errors,unimp"]
        if backend is not None:
            self.cmd += ["-global", "qcom-sm8250-ufs.rpmb-file=" + str(backend)]
        if incoming:
            self.cmd += ["-incoming", "defer"]
        self.p = subprocess.Popen(self.cmd, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=self.log)
        try:
            q = connect(directory / "qt", self.p)
            self.connections.append(q)
            self.q = q.makefile("rwb", buffering=0)
            m = connect(directory / "qm", self.p)
            self.connections.append(m)
            self.m = m.makefile("rwb", buffering=0)
            assert "QMP" in json.loads(self.m.readline())
            self.monitor("qmp_capabilities")
            self.command("irq_intercept_out /machine/ufs sysbus-irq")
        except BaseException:
            self.close()
            raise

    def command(self, line):
        # Never include a write payload (which can contain a key) in errors.
        self.q.write((line + "\n").encode())
        while True:
            value = self.q.readline().decode().strip()
            if not value:
                raise RuntimeError("QTest connection closed")
            if value.startswith("IRQ "):
                _, state, number = value.split()
                self.irq[int(number)] = state == "raise"
                continue
            if not value.startswith("OK"):
                raise RuntimeError("QTest rejected " + line.split()[0])
            return value.split()[1:]

    def raw_monitor(self, name, args=None):
        msg = {"execute": name}
        if args is not None:
            msg["arguments"] = args
        self.m.write((json.dumps(msg) + "\n").encode())
        while True:
            line = self.m.readline()
            if not line:
                raise RuntimeError("QMP connection closed")
            reply = json.loads(line)
            if "event" in reply:
                self.events.append(reply)
                continue
            return reply

    def monitor(self, name, args=None):
        reply = self.raw_monitor(name, args)
        if "error" in reply:
            raise RuntimeError(reply["error"].get("desc", "QMP error"))
        return reply["return"]

    def dma_address(self, physical):
        if physical == DATA and self.data_iova is not None:
            return self.data_iova
        return physical - 0x80000000

    def close(self):
        if getattr(self, "p", None) is not None and self.p.poll() is None:
            try:
                self.monitor("quit")
                self.cleanup["quit_acknowledged"] = True
            except (OSError, ValueError, RuntimeError):
                pass
            try:
                self.p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.cleanup["terminate_used"] = True
                self.p.terminate()
                try:
                    self.p.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.cleanup["kill_used"] = True
                    self.p.kill()
                    self.p.wait(timeout=3)
        if getattr(self, "p", None) is not None:
            self.p.wait(timeout=3)
            self.cleanup.update(reaped=True, exit_code=self.p.returncode)
        for name in ("q", "m"):
            stream = getattr(self, name, None)
            if stream is not None:
                stream.close()
                setattr(self, name, None)
        for connection in self.connections:
            connection.close()
        self.connections.clear()
        self.log.close()


def cdb(write, length, region=0):
    return bytes([0xb5 if write else 0xa2, 0xec, region, 1, 0, 0]) + \
        struct.pack(">I", length) + bytes(2)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--qemu", type=Path, required=True)
    ap.add_argument("--qemu-img", default=shutil.which("qemu-img"))
    ap.add_argument("--expected-qemu-sha256")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    if not args.qemu_img:
        raise SystemExit("qemu-img is required for real savevm/loadvm coverage")
    args.qemu = args.qemu.resolve()
    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False, mode=0o700)
    binary_sha = sha(args.qemu)
    if args.expected_qemu_sha256 and binary_sha != args.expected_qemu_sha256:
        raise SystemExit("QEMU SHA256 does not match the frozen candidate")
    result = {"schema": "tb371fc-ufs-rpmb-qemu-v1", "passed": False,
              "qemu_sha256": binary_sha, "test_sha256": sha(__file__),
              "checks": [], "processes": [], "physical_inputs_used": False,
              "tee_executed": False, "android_boot_claimed": False,
              "scope": "Optional fresh RPMB over actual QTest UTP/PRDT/SMMU; no TEE"}
    live = None
    disk, backend = args.out / "ordinary.qcow2", args.out / "rpmb.bin"
    subprocess.run([args.qemu_img, "create", "-f", "qcow2", str(disk), "64M"],
                   check=True, stdout=subprocess.DEVNULL)

    def check(name, value, detail=None):
        row = {"name": name, "passed": bool(value)}
        if detail is not None:
            row["detail"] = detail
        result["checks"].append(row)
        if not value:
            raise AssertionError(name)

    def start(name, enabled=True, incoming=False):
        nonlocal live
        assert live is None
        directory = args.out / name
        directory.mkdir(mode=0o700)
        live = RpmbRig(args.qemu, directory, disk,
                       backend if enabled else None, incoming)
        result["processes"].append({"name": name, "command": live.cmd})
        return live

    def close(expected=0):
        nonlocal live
        if live is not None:
            current, live = live, None
            current.close()
            result["processes"][-1]["cleanup"] = current.cleanup
            result["processes"][-1]["stderr_sha256"] = sha(current.d / "qemu.stderr")
            check("cleanup-" + current.d.name,
                  current.cleanup["reaped"] and current.cleanup["exit_code"] == expected
                  and not current.cleanup["terminate_used"]
                  and not current.cleanup["kill_used"]
                  and (expected != 0 or current.cleanup["quit_acknowledged"]))

    def initialize(r):
        setup(r)
        # HUPCF permits valid response/UTRD DMA while a context fault is
        # pending. It does not bypass translation or the faulting data page.
        # Without it, the deliberately bad PRDT also blocks completion DMA.
        r.w(CB, r.r(CB) | (1 << 8))
        for pa in range(DATA, DATA + 0x9000, 4096):
            r.qwrite(TABLE + 0x2000 + ((pa - 0x80000000) >> 12) * 8, pa | PTE_RW)

    def out(r, frames):
        payload = b"".join(frames)
        return r.scsi(cdb(True, len(payload)), write=payload, lun=0xc4)

    def read(r, count=1):
        return r.scsi(cdb(False, 512 * count), buffer_size=512 * count, lun=0xc4)

    def transact(r, frames, count=1):
        ocs, response, _ = out(r, frames)
        assert ocs == 0 and response[7] == 0, "RPMB OUT transport failure"
        if decode(frames[0])[4] in (1, 3):
            ocs, response, _ = out(r, [frame(5)])
            assert ocs == 0 and response[7] == 0, "RPMB result selection failure"
        ocs, response, data = read(r, count)
        assert ocs == 0 and response[7] == 0, "RPMB IN transport failure"
        return [data[i * 512:(i + 1) * 512] for i in range(count)]

    def descriptor(r, idn, index=0):
        req = bytes([0x16, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0]) + \
            struct.pack(">BBBBHHI2I", 1, idn, index, 0, 0, 255, 0, 0, 0)
        ocs, response, _ = r.transfer(req)
        assert ocs == 0 and response[6] == 0, "descriptor query failed"
        return response[32:32 + response[32]]

    def authenticated_counter(r, key):
        nonce = secrets.token_bytes(16)
        response = transact(r, [frame(2, nonce=nonce)])[0]
        assert response[484:500] == nonce and authenticated([response], key), \
            "counter nonce/MAC failure"
        return decode(response)[0]

    try:
        r = start("disabled", enabled=False)
        initialize(r)
        desc = descriptor(r, 2, 0xc4)
        check("default-rpmb-descriptor-disabled", desc[3] == 0 and descriptor(r, 0)[13] == 0)
        ocs, response, data = read(r)
        check("default-security-command-unchanged", ocs == 0 and response[7] == 2
              and response[36] == 5 and response[46] == 0x20
              and data == b"\xcc" * 512 and not backend.exists())
        r.monitor("stop")
        snapshot_reply = r.monitor("human-monitor-command", {"command-line": "savevm before-rpmb"})
        snapshots = r.monitor("human-monitor-command", {"command-line": "info snapshots"})
        check("real-disabled-snapshot-created", not snapshot_reply.strip() and "before-rpmb" in snapshots)
        stream = args.out / "disabled.migration"
        r.monitor("migrate", {"uri": "file:" + str(stream)})
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            migration = r.monitor("query-migrate")
            if migration.get("status") in ("completed", "failed", "cancelled"):
                break
            time.sleep(.02)
        check("real-disabled-migration-created", migration.get("status") == "completed"
              and stream.stat().st_size > 0, migration)
        close()

        r = start("enabled")
        initialize(r)
        desc = descriptor(r, 2, 0xc4)
        check("enabled-region0-geometry", len(desc) == 35 and desc[3] == 1
              and desc[8:11] == bytes([15, 1, 8])
              and struct.unpack_from(">Q", desc, 11)[0] == 512
              and desc[19:23] == bytes([1, 0, 0, 0])
              and descriptor(r, 0)[13] == 1)
        nonce = secrets.token_bytes(16)
        response = transact(r, [frame(2, nonce=nonce)])[0]
        check("unprogrammed-status-over-real-dma", decode(response)[3:] == (7, 0x200)
              and response[484:500] == nonce and response[196:228] == bytes(32))
        check("utrd-completion-raises-real-irq", bool(r.r(HCI + 0x20) & 1) and r.irq.get(0, False))
        r.w(HCI + 0x20, 0xffffffff)
        r.r(HCI + 0x20)
        check("interrupt-status-w1c-lowers-irq", not r.irq.get(0, False))
        key = secrets.token_bytes(32)
        # A request payload fault must not partially program the key.
        media_before_fault = backend.read_bytes()
        r.data_iova = 0x50000
        ocs, _, _ = out(r, [frame(1, key=key)])
        check("unmapped-input-dma-fails-before-key-program", ocs == 1
              and bool(r.r(CB + 0x58) & (1 << 1))
              and r.qread(CB + 0x60) == 0x50000
              and backend.read_bytes() == media_before_fault)
        r.data_iova = None
        r.w(CB + 0x58, 0xffffffff)
        response = transact(r, [frame(2, nonce=nonce)])[0]
        check("failed-input-dma-left-unprogrammed", decode(response)[3] == 7)
        response = transact(r, [frame(1, key=key)])[0]
        check("guest-key-program-success", decode(response)[3:] == (0, 0x100)
              and response[196:228] == bytes(32))
        response = transact(r, [frame(1, key=secrets.token_bytes(32))])[0]
        check("guest-key-reprogram-denied", decode(response)[3] == 1)
        check("counter-authenticated-after-key-program", authenticated_counter(r, key) == 0)
        blocks = [bytes((i * 5 + b * 17 + 3) & 255 for i in range(256)) for b in range(64)]
        request = signed([frame(3, data=b, counter=0, address=64, count=64) for b in blocks], key)
        response = transact(r, request)[0]
        check("maximum-multiframe-write-increments-once", decode(response) == (1, 64, 0, 0, 0x300)
              and authenticated([response], key))
        nonce = secrets.token_bytes(16)
        response = transact(r, [frame(4, nonce=nonce, address=64, count=64)], 64)
        check("maximum-read-crosses-eight-translated-pages", authenticated(response, key)
              and [f[228:484] for f in response] == blocks
              and all(f[484:500] == nonce and decode(f) == (0, 64, 64, 0, 0x400) for f in response)
              and all(f[196:228] == bytes(32) for f in response[:-1]))
        response = transact(r, request)[0]
        check("actual-dma-replay-rejected", decode(response)[3] == 3
              and authenticated_counter(r, key) == 1)
        tampered = bytearray(signed([frame(3, data=blocks[0], counter=1,
                                           address=64, count=1)], key)[0])
        tampered[300] ^= 0x40
        response = transact(r, [bytes(tampered)])[0]
        check("actual-dma-bad-mac-rejected", decode(response)[3] == 2)
        before = backend.read_bytes()
        wrong = bytearray(cdb(True, 512)); wrong[4] = 0x80
        ocs, response, _ = r.scsi(wrong, write=frame(1, key=key), lun=0xc4)
        check("inc512-cdb-rejected-before-state-change", ocs == 0 and response[7] == 2
              and response[46] == 0x24 and backend.read_bytes() == before)
        ocs, response, _ = r.scsi(cdb(True, 512, region=1), write=frame(2), lun=0xc4)
        check("unimplemented-region-rejected", ocs == 0 and response[7] == 2 and response[46] == 0x24)
        ocs, _, _ = r.scsi(cdb(True, 512), write=frame(1, key=key)[:256], expected=512, lun=0xc4)
        check("short-prdt-rejected-without-partial-state", ocs == 3 and backend.read_bytes() == before)
        # Read-only SMMU leaf: IN must fault, retain the pending response and guards.
        r.qwrite(TABLE + 0x2000 + (0x60000 >> 12) * 8, DATA | 0x4c3)
        nonce = secrets.token_bytes(16)
        ocs, response, _ = out(r, [frame(2, nonce=nonce)])
        assert ocs == 0 and response[7] == 0
        media_before_fault = backend.read_bytes()
        r.data_iova = 0x60000
        ocs, _, data = read(r)
        check("read-only-output-dma-fails", ocs == 1 and data == b"\xcc" * 512
              and bool(r.r(CB + 0x58) & (1 << 3))
              and r.qread(CB + 0x60) == 0x60000
              and backend.read_bytes() == media_before_fault)
        r.data_iova = None
        r.w(CB + 0x58, 0xffffffff)
        ocs, response, data = read(r)
        check("failed-output-dma-retains-authenticated-response", ocs == 0 and response[7] == 0
              and data[484:500] == nonce and decode(data)[0] == 1 and authenticated([data], key))
        # Oversized PRDT is permitted; bytes outside the CDB length stay untouched.
        out(r, [frame(2, nonce=nonce)])
        r.write(DATA - 16, bytes([0x5a]) * 16)
        ocs, response, data = r.scsi(cdb(False, 512), buffer_size=544, expected=512, lun=0xc4)
        check("response-does-not-overrun-prdt-allocation", ocs == 0 and response[7] == 0
              and data[512:] == b"\xcc" * 32 and r.read(DATA - 16, 16) == bytes([0x5a]) * 16
              and authenticated([data[:512]], key))
        # HCE reset clears volatile result, while media stays programmed.
        r.w(HCI + 0x34, 0)
        initialize(r)
        ocs, response, _ = read(r)
        check("hce-reset-clears-result", ocs == 0 and response[7] == 2)
        check("hce-reset-retains-authentication-state", authenticated_counter(r, key) == 1)
        close()

        r = start("reopen")
        initialize(r)
        check("full-process-restart-retains-counter", authenticated_counter(r, key) == 1)
        response = transact(r, [frame(4, address=64, count=64)], 64)
        check("full-process-restart-retains-data-and-key", authenticated(response, key)
              and [f[228:484] for f in response] == blocks)
        r.monitor("stop")
        before = backend.read_bytes()
        blocked_stream = args.out / "blocked.migration"
        reply = r.raw_monitor("migrate", {"uri": "file:" + str(blocked_stream)})
        check("outgoing-migration-blocked-before-stream", "UFS RPMB" in json.dumps(reply)
              and "error" in reply and (not blocked_stream.exists() or blocked_stream.stat().st_size == 0), reply)
        reply = r.monitor("human-monitor-command", {"command-line": "savevm enabled-rpmb"})
        check("savevm-rejected", "UFS RPMB" in reply, reply)
        snapshots = r.monitor("human-monitor-command", {"command-line": "info snapshots"})
        check("savevm-created-no-enabled-snapshot", "enabled-rpmb" not in snapshots)
        reply = r.monitor("human-monitor-command", {"command-line": "loadvm before-rpmb"})
        check("loadvm-existing-disabled-snapshot-rejected", "UFS RPMB" in reply, reply)
        check("snapshot-attempts-left-media-identical", backend.read_bytes() == before)
        close()

        r = start("incoming", incoming=True)
        try:
            r.monitor("migrate-incoming", {"uri": "file:" + str(stream)})
        except (RuntimeError, OSError, ValueError):
            pass
        r.p.wait(timeout=15)
        diagnostic = (r.d / "qemu.stderr").read_text(errors="replace")
        check("incoming-disabled-stream-rejected-at-rpmb-guard",
              r.p.returncode == 1 and "UFS RPMB" in diagnostic
              and not any(event.get("event") == "RESUME" for event in r.events))
        check("incoming-left-media-identical", backend.read_bytes() == before)
        close(expected=1)

        r = start("after-rejections")
        initialize(r)
        check("rejected-restore-did-not-roll-back-counter", authenticated_counter(r, key) == 1)
        response = transact(r, [frame(4, address=64, count=64)], 64)
        check("rejected-restore-did-not-alter-data-or-key", authenticated(response, key)
              and [f[228:484] for f in response] == blocks)
        close()
        check("binary-unchanged", sha(args.qemu) == binary_sha)
        result["passed"] = True
    except BaseException:
        # Assertion messages deliberately contain no frame or key bytes.
        result["error"] = traceback.format_exc()
        raise
    finally:
        try:
            if live is not None:
                close(expected=live.p.returncode if live.p.poll() is not None else 0)
        except BaseException:
            result["passed"] = False
            result["cleanup_error"] = traceback.format_exc()
        result["check_count"] = len(result["checks"])
        (args.out / "result.json").write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps({"passed": result["passed"], "checks": result["check_count"]}))


if __name__ == "__main__":
    main()
