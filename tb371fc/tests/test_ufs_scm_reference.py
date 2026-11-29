#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Execute real TCG SMCs against the optional QTI raw-key reference service.

The AArch64 mailbox program executes smc #0. QTest supplies synthetic inputs
and observes RAM/MMIO; it never calls the SMCCC provider directly. Successful
key programming is checked with real UFS DMA and an independent ciphertext
known-answer hash. No original Android image, device key, OEM envelope or
secure-world policy is used.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import struct
import subprocess
import time
import traceback

from test_ufs_sm8250 import HCI, UTRL, sha, connect
from test_ufs_migration import UFSRig, setup, io, flush, host_block, GCC

if not __debug__:
    raise SystemExit("Acceptance checks require assertions; do not use -O.")

ICE = 0x01D90000
MAILBOX, KEY, EXTRA, CODE = 0x80050000, 0x80051000, 0x80052000, 0x80200000
MASK64 = (1 << 64) - 1
KEY_BYTES = bytes((i * 3 + 1) & 255 for i in range(64))
WIRE_KEY = b"".join(KEY_BYTES[i:i + 4][::-1] for i in range(0, 64, 4))
PLAINTEXT = bytes((i * 29 + 7) & 255 for i in range(4096))
# Independently generated ciphertext digest from the fixed upstream UFS KAT:
# chergert/qemu@3c43452d1475250a6b9b4c2c6520cdfdf8bc4835
# tests/unit/test-ufs-crypto.c, 4096 bytes, DUS=4096, DUN=0.
CIPHERTEXT_SHA256 = (
    "75a14617e54dd48e5c5c311c22d0816e4741377746396d9405c859b2d7a437c8"
)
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
    mrs x21, CurrentEL
    str x21, [x19, #128]
    add x22, x22, #1
    str x22, [x19, #136]
    str xzr, [x19]
    add x20, x19, #8
    mov x21, #1
    stlr x21, [x20]
    b 1b
"""


def prepare(directory):
    asm = directory / "smc-mailbox.S"
    obj = directory / "smc-mailbox.o"
    binary = directory / "smc-mailbox.bin"
    asm.write_text(PAYLOAD)
    commands = [
        ["aarch64-linux-gnu-as", "-march=armv8-a", "-o", str(obj), str(asm)],
        ["aarch64-linux-gnu-objcopy", "-O", "binary", "-j", ".text",
         str(obj), str(binary)],
    ]
    for command in commands:
        subprocess.run(command, check=True)
    disassembly = subprocess.check_output(
        ["aarch64-linux-gnu-objdump", "-d", str(obj)], text=True)
    relocations = subprocess.check_output(
        ["aarch64-linux-gnu-readelf", "-r", str(obj)], text=True)
    assert re.search(r"\bsmc\s+#0x?0?\b", disassembly), disassembly
    assert "There are no relocations" in relocations, relocations
    (directory / "smc-mailbox.disassembly").write_text(disassembly)
    return binary, {
        "compile_commands": commands,
        "assembly_sha256": sha(asm),
        "object_sha256": sha(obj),
        "binary_sha256": sha(binary),
        "binary_bytes": binary.stat().st_size,
        "disassembly_sha256": sha(directory / "smc-mailbox.disassembly"),
        "relocations": relocations.strip(),
    }


class TcgRig(UFSRig):
    """Reuse transport helpers while running CPU0 under real TCG."""

    def __init__(self, qemu, directory, payload, machine):
        self.d = directory
        self.irq, self.events, self.connections = {}, [], []
        self.crypto_slot, self.dun, self.call_count = None, 0, 0
        self.log = (directory / "qemu.stderr").open("wb")
        self.disk = directory / "disk.raw"
        with self.disk.open("xb") as stream:
            stream.truncate(64 * 1024 * 1024)
        self.cmd = [
            str(qemu), "-M", machine, "-accel", "tcg,thread=single",
            "-m", "128M", "-smp", "8", "-S",
            "-display", "none", "-serial", "null", "-monitor", "none",
            "-qtest", f"unix:{directory}/qtest,server=on,wait=off",
            "-qtest-log", "/dev/null",
            "-qmp", f"unix:{directory}/qmp,server=on,wait=off",
            "-device", f"loader,file={payload},addr={CODE:#x},"
                       "cpu-num=0,force-raw=on",
            "-blockdev", f"driver=file,node-name=file0,filename={self.disk}",
            "-blockdev", "driver=raw,node-name=disk0,file=file0",
            "-device", "ufs-lu,bus=ufs0,drive=disk0,lun=0",
            "-d", "in_asm,unimp,guest_errors",
            "-D", str(directory / "tcg.log"),
        ]
        self.p = subprocess.Popen(self.cmd, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=self.log)
        try:
            q = connect(directory / "qtest", self.p)
            self.connections.append(q)
            self.q = q.makefile("rwb", buffering=0)
            m = connect(directory / "qmp", self.p)
            self.connections.append(m)
            self.m = m.makefile("rwb", buffering=0)
            assert "QMP" in json.loads(self.m.readline())
            self.monitor("qmp_capabilities")
            self.command("irq_intercept_out /machine/ufs sysbus-irq")
            assert not self.monitor("query-status")["running"]
            self.write(MAILBOX, bytes(160))
        except BaseException:
            self.close()
            raise

    def step(self, ns=20000):
        # No QTest clock warp: the real TCG VM advances virtual time while
        # CPU0 polls the mailbox; the other seven fixed-topology CPUs are off.
        running = self.monitor("query-status")["running"]
        if not running:
            self.monitor("cont")
        try:
            time.sleep(max(ns / 1e9, 0.001))
        finally:
            if not running:
                self.monitor("stop")
        return 0

    def write(self, address, data):
        if self.crypto_slot is not None and address == UTRL and len(data) == 32:
            values = list(struct.unpack("<8I", data))
            values[0] |= 0x00800000 | self.crypto_slot
            values[1] = self.dun & 0xFFFFFFFF
            values[3] = self.dun >> 32
            data = struct.pack("<8I", *values)
        super().write(address, data)

    def smc(self, registers):
        assert len(registers) == 8
        assert not self.monitor("query-status")["running"]
        self.write(MAILBOX + 32, struct.pack("<8Q", *registers))
        self.write(MAILBOX, struct.pack("<2Q", 1, 0))
        self.monitor("cont")
        try:
            deadline = time.monotonic() + 5
            while struct.unpack("<Q", self.read(MAILBOX + 8, 8))[0] != 1:
                if time.monotonic() >= deadline:
                    state = self.monitor("human-monitor-command", {
                        "command-line": "info registers"})
                    raise TimeoutError("SMC mailbox did not complete: " + state)
                time.sleep(0.001)
        finally:
            self.monitor("stop")
        values = struct.unpack("<6Q", self.read(MAILBOX + 96, 48))
        self.call_count += 1
        assert values[4] in (4, 8), ("SMC must execute at EL1 or EL2", values)
        assert values[5] == self.call_count, ("guest receipt counter", values)
        return values

    def program(self, *, slot=2, mask=8, wide=True, key_pa=KEY,
                key_length=64, extra_pa=EXTRA, cipher=3, storage=10,
                arginfo=0x86):
        self.write(EXTRA, struct.pack("<7Q" if wide else "<7I",
                                     cipher, mask, storage, 0, 0, 0, 0))
        return self.smc([0x42001005 if wide else 0x02001005, arginfo,
                         slot, key_pa, key_length, extra_pa,
                         0x11223344, 0x55667788])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--prepare-only", action="store_true")
    args = parser.parse_args()
    if not args.prepare_only and args.qemu is None:
        parser.error("--qemu is required unless --prepare-only is selected")
    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    report = {
        "schema_version": 1,
        "scope": "Real AArch64 TCG SMC instructions and synthetic QTI raw-key "
                 "reference inputs, followed by real encrypted UFS DMA",
        "private_inputs_used": False,
        "original_android_executed": False,
        "oem_wrapped_keys_tested": False,
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "test_sha256": sha(__file__),
        "helpers_sha256": {n: sha(Path(__file__).with_name(n)) for n in
                           ("test_ufs_sm8250.py", "test_ufs_migration.py")},
        "checks": [], "calls": [], "processes": [], "passed": False,
    }
    rig = None

    def check(name, condition, detail=None):
        entry = {"name": name, "passed": bool(condition)}
        if detail is not None:
            entry["detail"] = detail
        report["checks"].append(entry)
        assert condition, entry

    def returned(name, values, status=0, ret1=None):
        actual = values[0]
        correct = (actual == status if status >= 0 else
                   actual & 0xFFFFFFFF == status & 0xFFFFFFFF and
                   actual >> 32 in (0, 0xFFFFFFFF))
        if ret1 is not None:
            correct = correct and values[1] == ret1
        report["calls"].append({
            "name": name, "x0_x3": [f"0x{x:016x}" for x in values[:4]],
            "current_el": values[4] >> 2, "guest_call_count": values[5],
        })
        check(name, correct, report["calls"][-1])

    def close():
        nonlocal rig
        if rig is not None:
            closed = rig
            closed.close()
            rig = None
            info = report["processes"][-1]
            info["exit_code"] = closed.p.returncode
            info["stderr_sha256"] = sha(closed.d / "qemu.stderr")
            trace = (closed.d / "tcg.log").read_text(errors="replace")
            info["tcg_log_sha256"] = sha(closed.d / "tcg.log")
            # Some lean candidates log OBJD-T bytes without an ARM host
            # disassembler. Bind either representation to the exact SMC PC.
            opcode = bytes.fromhex("030000d4")  # smc #0, little-endian A64
            code = payload.read_bytes()
            assert code.count(opcode) == 1
            smc_pc = CODE + code.index(opcode)
            cursor, observed = None, None
            for line in trace.splitlines():
                match = re.match(r"0x([0-9a-fA-F]+):", line)
                if match:
                    cursor = int(match.group(1), 16)
                    if cursor == smc_pc and re.search(r"\bsmc\b", line):
                        observed = "mnemonic"
                elif line.startswith("OBJD-T:") and cursor is not None:
                    raw = bytes.fromhex(line.split(":", 1)[1].strip())
                    for offset in range(0, len(raw) - 3, 4):
                        if cursor + offset == smc_pc and raw[offset:offset + 4] == opcode:
                            observed = "addressed-OBJD-T"
                    cursor += len(raw)
            info["smc_trace"] = {"pc": hex(smc_pc), "representation": observed}
            check(info["name"] + "-actual-smc-in-tcg", observed is not None,
                  info["smc_trace"])
            check(info["name"] + "-clean-exit", closed.p.returncode == 0)

    try:
        payload, report["payload"] = prepare(args.out)
        if args.prepare_only:
            report["status"] = "payload-prepared-not-executed"
            return 0
        qemu = args.qemu.resolve()
        report["qemu_sha256"] = sha(qemu)

        def start(name, options):
            nonlocal rig
            assert rig is None
            directory = args.out / name
            directory.mkdir()
            rig = TcgRig(qemu, directory, payload, "tb371fc" + options)
            report["processes"].append({"name": name, "command": rig.cmd})
            return rig

        r = start("default", "")
        returned("default-psci-version", r.smc(
            [0x84000000, 0, 0, 0, 0, 0, 0, 0]), 0x10001)
        returned("default-scm-unavailable", r.smc(
            [0xC2000601, 1, 0x82000601, 0, 0, 0, 0, 0]), -1)
        close()

        r = start("crypto-only", ",ufs-crypto-reference=on")
        for fid, query in ((0xC2000601, 0x82000601),
                           (0x82000601, 0x82000601),
                           (0x42000601, 0x02000601),
                           (0x02000601, 0x02000601)):
            returned(f"info-bootstrap-{fid:x}", r.smc(
                [fid, 1, query, 0, 0, 0, 0, 0]), 0, 1)
        for fid in (0x02001005, 0x42001005, 0x02001006, 0x42001006):
            returned(f"raw-default-off-info-{fid:x}", r.smc(
                [0x42000601, 1, fid, 0, 0, 0, 0, 0]), 0, 0)
        returned("raw-default-off-program", r.program(), -1, 0)
        returned("raw-default-off-evict", r.smc(
            [0x42001006, 2, 2, 10, 0, 0, 0, 0]), -1, 0)
        returned("crypto-only-psci-version", r.smc(
            [0x84000000, 0, 0, 0, 0, 0, 0, 0]), 0x10001)
        close()

        r = start("raw-reference",
                  ",ufs-crypto-reference=on,ufs-scm-raw-key-reference=on")
        r.write(KEY, WIRE_KEY)
        for fid in (0x02001005, 0x42001005, 0x02001006, 0x42001006):
            returned(f"raw-opt-in-info-{fid:x}", r.smc(
                [0x42000601, 1, fid, 0, 0, 0, 0, 0]), 0, 1)
        for fid in (0x82001005, 0xC2001005, 0x82001006, 0xC2001006,
                    0x02001007, 0x42001007, 0x0200FF01):
            returned(f"unsupported-function-info-{fid:x}", r.smc(
                [0x42000601, 1, fid, 0, 0, 0, 0, 0]), 0, 0)
        returned("atomic-es-call-unavailable", r.smc(
            [0xC2001005, 0x86, 2, KEY, 64, EXTRA, 0, 0]), -1)
        returned("unready-ice-returns-busy-in-x0", r.program(), -12, 0)

        setup(r)
        r.w(GCC + 0x77064, 1)
        r.step()
        check("ice-reference-version", r.r(ICE + 8) == 0x03020000)
        r.w(ICE + 0x1000, 0x0D807100)
        r.wait(lambda: r.r(ICE + 0x70) == 0, "actual ICE cipher self-test")
        r.w(HCI + 0x34, 3)
        check("hce-crypto-enabled", r.r(HCI + 0x34) == 3)
        returned("raw-smc64-six-argument-program", r.program(), 0, 0)

        def cipher_roundtrip(slot, lba):
            r.crypto_slot, r.dun = slot, 0
            io(r, lba, PLAINTEXT)
            r.crypto_slot = None
            flush(r)
            ciphertext = host_block(r.disk, lba)
            digest = hashlib.sha256(ciphertext).hexdigest()
            check(f"slot{slot}-ciphertext-known-answer",
                  digest == CIPHERTEXT_SHA256 and ciphertext != PLAINTEXT,
                  {"sha256": digest, "dus": 4096, "dun": 0})
            r.crypto_slot = slot
            recovered = io(r, lba)
            r.crypto_slot = None
            check(f"slot{slot}-decryption-recovers-synthetic-plaintext",
                  recovered == PLAINTEXT)

        cipher_roundtrip(2, 17)
        invalid = (
            ("invalid-key-mmio-pa", {"key_pa": HCI}),
            ("overflowing-key-pa", {"key_pa": MASK64 - 31}),
            ("invalid-extra-mmio-pa", {"extra_pa": HCI}),
            ("overflowing-extra-pa", {"extra_pa": MASK64 - 7}),
            ("invalid-slot", {"slot": 16}),
            ("unsupported-dus", {"mask": 2}),
            ("invalid-cipher", {"cipher": 0}),
            ("invalid-storage", {"storage": 20}),
            ("invalid-key-length", {"key_length": 63}),
            ("invalid-arginfo", {"arginfo": 6}),
        )
        for name, options in invalid:
            returned(name + "-error-in-x0", r.program(**options), -2, 0)
        r.crypto_slot = 2
        check("rejected-programs-preserve-existing-key", io(r, 17) == PLAINTEXT)
        r.crypto_slot = None
        returned("raw-smc32-extra-argument-program",
                 r.program(slot=3, wide=False), 0, 0)
        cipher_roundtrip(3, 18)
        returned("raw-profile-psci-version", r.smc(
            [0x84000000, 0, 0, 0, 0, 0, 0, 0]), 0x10001)
        returned("psci-features-still-implemented", r.smc(
            [0x8400000A, 0x84000000, 0, 0, 0, 0, 0, 0]), 0)
        for slot, fid in ((2, 0x02001006), (3, 0x42001006)):
            returned(f"evict-slot{slot}", r.smc(
                [fid, 2, slot, 10, 0, 0, 0, 0]), 0, 0)
            r.crypto_slot = slot
            lba = 17 if slot == 2 else 18
            cdb = [0x28, 0] + list(struct.pack(">I", lba)) + [0, 0, 1, 0]
            status, _, data = r.scsi(cdb, buffer_size=4096)
            r.crypto_slot = None
            check(f"evicted-slot{slot}-rejects-encrypted-dma",
                  status == 9 and data == b"\xcc" * 4096,
                  {"ocs": status, "destination_unchanged": data == b"\xcc" * 4096})
        close()
        check("candidate-unchanged", sha(qemu) == report["qemu_sha256"])
        report["passed"] = True
        report["status"] = "passed"
    except Exception:
        report["error"] = traceback.format_exc()
        report["status"] = "failed"
    finally:
        if rig is not None:
            try:
                close()
            except Exception:
                report["cleanup_error"] = traceback.format_exc()
        report["completed_utc"] = datetime.now(timezone.utc).isoformat()
        (args.out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps({"status": report.get("status"), "passed": report["passed"],
                          "checks": len(report["checks"]),
                          "calls": len(report["calls"]),
                          "error": report.get("error")}))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
