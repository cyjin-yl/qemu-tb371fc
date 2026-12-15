#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Owned AFUC -> real SQE/SMMU -> read-only IB ROQ occupancy.

No OEM SQE/GMU image, host graphics forwarding, injected completion, or physical
ROQ timing claim. QTest transports owned input and observes MMIO; it does not
write expected occupancy or result registers. Rejected QTest writes are proved
by the device's unknown-write counter and unchanged state, not a bus return.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import struct
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_adreno_a650_pm4_fence import Afuc
from test_eud_reference import EudRig
from test_ufs_scm_reference import prepare

GPU, SMMU, TABLES, MEMORY = 0x03D00000, 0x03DA0000, 0x81000000, 0x82000000
CODEVA, RINGVA, SHADOWVA = 0x1000, 0x10000, 0x20000
IB1VA, IB2VA = 0x50000, 0x60000
GUARD, WORD1, WORD2 = 0x5A650A5A, 0x13579BDF, 0x2468ACE0
CASES = ("ownership", "first-dma-fault", "partial-dma-fault", "sqe-write-refused")
MRB_CASES = ("mrb-ownership", "mrb-first-dma-fault",
             "mrb-later-dma-fault", "mrb-sqe-write-refused")
MRB_LOW, MRB_HIGH, MRB_BEGIN = 0xFFFFF000, 0x100000000, 0xFFFFFFFC
REPORT_CAP = 128 * 1024
SOURCE_FILES = (
    "hw/arm/qcom-adreno-a650.c", "include/hw/arm/qcom-adreno-a650.h",
    "hw/arm/qcom-adreno-sqe.c", "include/hw/arm/qcom-adreno-sqe.h",
    "hw/arm/qcom-adreno-smmu.c", "include/hw/arm/qcom-adreno-smmu.h",
    "hw/arm/arm-smmuv2.c", "include/hw/arm/arm-smmuv2.h",
    "hw/arm/lenovo-tb371fc.c", "hw/arm/meson.build", "meson.build",
    "configs/devices/aarch64-softmmu/tb371fc.mak", "tb371fc/scripts/build.sh",
    "tb371fc/tests/test_adreno_sqe_roq.c",
    "tb371fc/tests/test_adreno_sqe_register_stream.c",
    "tb371fc/tests/test_adreno_a650_roq.py",
    "tb371fc/tests/test_adreno_a650_pm4_fence.py",
    "tb371fc/tests/test_eud_reference.py",
    "tb371fc/tests/test_ufs_scm_reference.py",
    "tb371fc/tests/test_ufs_sm8250.py", "tb371fc/tests/test_ufs_migration.py",
    "tb371fc/tests/test_geni_migration.py", "tb371fc/tests/test_geni_uart.py",
    "tb371fc/docs/adreno-a650-roq.md",
    ".github/workflows/tb371fc-adreno-roq.yml",
)


def require(condition, label):
    if not condition:
        raise ValueError(label)


def identity(raw):
    return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def stat_record(value):
    return {key: getattr(value, "st_" + key)
            for key in ("dev", "ino", "mode", "size", "mtime_ns", "ctime_ns")}


def snapshot(path, cap):
    before = os.stat(path, follow_symlinks=False)
    require(stat.S_ISREG(before.st_mode) and 0 <= before.st_size <= cap,
            "input is not a bounded regular file")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        opened = os.fstat(fd)
        require(stat_record(opened) == stat_record(before), "named input changed before open")
        data = bytearray()
        while len(data) <= cap:
            chunk = os.read(fd, min(1024 * 1024, cap + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
        require(len(data) == opened.st_size and len(data) <= cap and
                stat_record(os.fstat(fd)) == stat_record(opened),
                "open input changed during full read")
    finally:
        os.close(fd)
    require(stat_record(os.stat(path, follow_symlinks=False)) == stat_record(opened),
            "named input changed after read")
    raw = bytes(data)
    return raw, {"identity": identity(raw), "stat": stat_record(opened)}


def source_snapshot(repo):
    def git(*args):
        result = subprocess.run(["git", "-C", str(repo), *args], check=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                timeout=15)
        require(len(result.stdout) <= 65536 and not result.stderr,
                "git source receipt is not finite and clean")
        return result.stdout.decode("ascii", errors="strict").strip()
    head, tree = git("rev-parse", "HEAD"), git("rev-parse", "HEAD^{tree}")
    require(len(head) == len(tree) == 40 and
            all(c in "0123456789abcdef" for c in head + tree),
            "source commit/tree identity differs")
    require(not git("status", "--porcelain", "--untracked-files=no"),
            "tracked source differs from its commit")
    return {"head": head, "tree": tree,
            "files": {name: snapshot(repo / name, 4 * 1024 * 1024)[1]
                      for name in SOURCE_FILES}}


def program(mode):
    a = Afuc()

    def control(reg, value):
        a.imm(2, value)
        a.control(reg, 2)

    def indirect(reg, address, count):
        control(reg, address & 0xFFFFFFFF)
        control(reg + 1, address >> 32)
        control(reg + 2, count)

    def read_data(dst, peek=False):
        a.emit(0x981F0006 | dst << 11 | (0x100 if peek else 0))

    if mode in ("first-dma-fault", "partial-dma-fault"):
        indirect(0x10, IB1VA + 0xFF0, 5)
        control(0x54, 1)
        a.imm(28, 5)
        # Five actual preflight words: two operands and XMOV3.
        a.emit(0x98000006 | 31 << 21 | 31 << 16 | 3 << 11 | 3 << 9)
        a.emit(0)  # Unreachable if the expected real SMMU denial occurred.
    else:
        indirect(0x10, IB1VA, 3)
        indirect(0x14, IB2VA, 2)
        control(0x54, 1)
        read_data(6, True)
        control(0x54, 2)
        read_data(7, True)
        control(0x54, 0)
        # Read the new registers through the real SQE register stream too.
        control(0x27, 0x949)
        control(0x26, 2)
        a.mov(11, 30)
        a.mov(12, 30)
        for reg, src in ((0x884, 6), (0x885, 7), (0x886, 11), (0x887, 12)):
            a.write(reg, src)
        a.imm(4, 1)
        a.write(0x883, 4)
        if mode == "sqe-write-refused":
            a.imm(4, 0xFFFFFFFF)
            a.write(0x949, 4)
            a.emit(0)
        else:
            read_data(10)  # Empty RB stops real execution here, retaining both IBs.
            control(0x54, 1)
            read_data(8)
            control(0x54, 2)
            read_data(9)
            a.write(0x888, 8)
            a.write(0x889, 9)
            control(0x54, 0)
            a.imm(4, 2)
            a.write(0x883, 4)
            read_data(10)  # Stop again on the genuinely empty RB.
    words = a.finish()
    raw = struct.pack("<%dI" % len(words), *words)
    require(0 < len(raw) <= 4096, "owned AFUC exceeds its mapped page")
    return raw


def page_tables(rig, mode):
    virtual = (CODEVA, RINGVA, SHADOWVA, IB1VA, IB2VA)
    if mode in MRB_CASES:
        virtual += (MRB_LOW, MRB_HIGH)
    pages = {va: MEMORY + index * 4096 for index, va in enumerate(virtual)}
    for pa in pages.values():
        rig.write(pa, bytes(4096))
    tables = {(): (TABLES, bytearray(4096))}
    for va, pa in pages.items():
        if mode == "first-dma-fault" and va == IB1VA:
            continue
        if ((mode == "mrb-first-dma-fault" and va == MRB_LOW) or
                (mode == "mrb-later-dma-fault" and va == MRB_HIGH)):
            continue
        indices = ((va >> 30) & 511, (va >> 21) & 511, (va >> 12) & 511)
        for depth in range(2):
            key = indices[:depth + 1]
            if key not in tables:
                tables[key] = (TABLES + len(tables) * 4096, bytearray(4096))
                struct.pack_into("<Q", tables[indices[:depth]][1],
                                 indices[depth] * 8, tables[key][0] | 3)
        struct.pack_into("<Q", tables[indices[:2]][1], indices[2] * 8, pa | 0x743)
    for pa, data in tables.values():
        rig.write(pa, data)
    cb = SMMU + 0xA000
    for address, value in (
            (SMMU + 0x1008, 1 << 16), (SMMU + 0x1808, 1),
            (cb + 0x10, 5 | (7 << 15)),
            (cb + 0x30, 25 | (1 << 8) | (1 << 10) | (3 << 12))):
        rig.w(address, value)
    rig.write(cb + 0x20, struct.pack("<Q", TABLES))
    for address, value in ((cb + 0x38, 0xFF), (cb, 1 | 2 | (1 << 5) | (1 << 6)),
                           (SMMU + 0x800, 0x80000000), (SMMU + 0xC00, 2),
                           (SMMU, 0x200436)):
        rig.w(address, value)
    return pages, cb


def run_case(qemu, out, payload, mode):
    out.mkdir()
    result = {"name": mode, "passed": False, "checks": [], "poll_count": 0,
              "qtest_write_bus_return_observed": False}
    rig = None

    def check(name, condition, **details):
        row = {"name": name, "passed": bool(condition), **details}
        result["checks"].append(row)
        require(condition, mode + ": " + name)

    try:
        rig = EudRig(qemu, out, payload, enabled=False,
                     extra_args=("-global", "qcom-adreno-a650.sp-backend=cpu"))
        result["command"] = rig.cmd
        deadline = time.monotonic() + 60

        def read(reg):
            require(time.monotonic() < deadline, "case exceeded its 60-second boundary")
            return rig.r(GPU + reg * 4)

        def write(reg, value):
            require(time.monotonic() < deadline, "case exceeded its 60-second boundary")
            rig.w(GPU + reg * 4, value)

        def prop(name):
            return rig.monitor("qom-get", {"path": "/machine/adreno-a650", "property": name})

        def poll(predicate):
            for _ in range(32):
                require(time.monotonic() < deadline, "bounded SQE poll timed out")
                result["poll_count"] += 1
                rig.step(1000000)
                if predicate():
                    return
            raise TimeoutError("SQE did not reach the owned stop/fault boundary in 32 polls")

        values = rig.smc([0x42000C1B, 4, 0xFFFF0002, 0xFFFFFFFF,
                          0xFFFFFFFF, 0xFFFFFFFF, 0, 0])
        check("actual-smc-binds-gpu-context", values[0] == 0 and values[5] == 1,
              current_el=values[4] >> 2)
        pages, cb = page_tables(rig, mode)
        raw_program = program(mode)
        rig.write(pages[CODEVA], raw_program)
        rig.write(pages[IB1VA], struct.pack("<3I", WORD1, WORD1 + 1, WORD1 + 2))
        rig.write(pages[IB2VA], struct.pack("<2I", WORD2, WORD2 + 1))
        rig.write(pages[IB1VA] + 0xFF0, struct.pack("<4I", 0x65000100, 0x65000101,
                                                  0x65000102, 0x65000103))
        rig.write(pages[SHADOWVA], struct.pack("<4I", GUARD, GUARD, GUARD, GUARD))
        result["authored_afuc"] = identity(raw_program)
        result["translation"] = {"ib1_iova": IB1VA, "ib1_pa": pages[IB1VA],
                                 "page_after_ib1_present": False, "context_bank": 2}
        watched = {pa: rig.read(pa, 4096) for pa in pages.values()}
        check("cold-empty-readonly-status", read(0x949) == read(0x94A) == 0 and
              prop("unknown-reads") == 0)
        for reg, value in ((0x800, RINGVA), (0x801, 0), (0x802, 0x20C),
                           (0x804, SHADOWVA), (0x805, 0),
                           (0x844, 0x6E), (0x830, CODEVA), (0x831, 0),
                           (0x38, (1 << 9) | (1 << 20))):
            write(reg, value)
        write(0x808, 1)
        fault_case = mode != "ownership"
        poll(lambda: read(0x823) != 0 if fault_case else
             read(0x883) == 1 and read(0x210) == 0)

        if mode in ("first-dma-fault", "partial-dma-fault"):
            prefix = 0 if mode == "first-dma-fault" else 4
            address = IB1VA + 0xFF0 + prefix * 4
            check("real-smmu-fault-retains-only-fetched-prefix",
                  read(0x949) == prefix << 16 and read(0x94A) == 0 and
                  read(0x928) == address and read(0x92A) == 5 - prefix and
                  read(0x823) == (1 << 5) and read(0x201) == (1 << 9) and
                  prop("dma-faults") == 1,
                  buffered_words=prefix, remaining=5 - prefix)
            fsr = rig.r(cb + 0x58)
            far = struct.unpack("<Q", rig.read(cb + 0x60, 8))[0]
            check("actual-context-translation-fault", fsr == 0x402 and far == address,
                  fsr=fsr, far=far)
        else:
            check("actual-owned-sqe-peek-and-register-read",
                  read(0x949) == read(0x94A) == 1 << 16 and
                  read(0x884) == WORD1 and read(0x885) == WORD2 and
                  read(0x886) == read(0x887) == 1 << 16 and
                  read(0x928) == IB1VA + 4 and read(0x92B) == IB2VA + 4 and
                  read(0x92A) == 2 and read(0x92D) == 1)
            check("modeled-linux-progress-adjustment",
                  read(0x92A) + (read(0x949) >> 16) == 3 and
                  read(0x92D) + (read(0x94A) >> 16) == 2,
                  silicon_prefetch_timing_qualified=False)
            if mode == "sqe-write-refused":
                check("sqe-cannot-write-readonly-roq", prop("unknown-writes") == 1 and
                      read(0x823) == (1 << 1) and read(0x201) == (1 << 9) and
                      prop("dma-faults") == 0)

        state_regs = (0x949, 0x94A, 0x928, 0x929, 0x92A, 0x92B, 0x92C,
                      0x92D, 0x806, 0x201, 0x823)
        def state():
            return {"registers": [read(reg) for reg in state_regs],
                    "steps": prop("firmware-steps"), "pc": prop("firmware-pc"),
                    "dma_faults": prop("dma-faults"), "ring_words": prop("ring-words"),
                    "unknown_reads": prop("unknown-reads")}
        before = state()
        for _ in range(8):
            read(0x949)
            read(0x94A)
        check("queries-do-not-advance-or-consume", state() == before and
              all(rig.read(pa, 4096) == data for pa, data in watched.items()))
        writes = prop("unknown-writes")
        write(0x949, 0xFFFFFFFF)
        write(0x94A, 0x12345678)
        check("host-write-dispatch-rejected-without-state-change",
              prop("unknown-writes") == writes + 2 and state() == before,
              bus_return_claimed=False)
        check("no-invented-fence-or-completion", read(0x201) & (1 << 20) == 0 and
              rig.read(pages[SHADOWVA] + 4, 12) == struct.pack("<3I", GUARD, GUARD, GUARD))

        if mode == "ownership":
            write(0x808, 3)
            stopped = state()
            rig.step(1000000)
            check("halt-retains-buffered-words", state() == stopped and
                  read(0x949) == read(0x94A) == 1 << 16)
            # This is the only new RB input. Actual SQE consumes it and then
            # consumes the two retained IB words without fetching them again.
            rig.write(pages[RINGVA], struct.pack("<I", 0x6500BEEF))
            write(0x807, 1)
            write(0x808, 1)
            poll(lambda: read(0x883) == 2 and read(0x210) == 0)
            check("actual-consumption-removes-buffered-words",
                  read(0x949) == read(0x94A) == 0 and
                  read(0x888) == WORD1 and read(0x889) == WORD2 and
                  read(0x92A) == 2 and read(0x92D) == 1 and
                  read(0x928) == IB1VA + 4 and read(0x92B) == IB2VA + 4 and
                  read(0x806) == 1 and prop("ring-words") == 1 and
                  read(0x201) == 0 and prop("dma-faults") == 0)
            check("actual-rptr-is-not-completion",
                  rig.read(pages[SHADOWVA], 16) == struct.pack("<4I", 1, GUARD, GUARD, GUARD))

        ram_before_reset = {pa: rig.read(pa, 4096) for pa in pages.values()}
        write(0x43, 1)
        check("reset-clears-occupancy-not-guest-ram",
              read(0x949) == read(0x94A) == 0 and
              all(rig.read(pa, 4096) == data for pa, data in ram_before_reset.items()))
        result["passed"] = True
    except Exception as exc:
        result["error"] = type(exc).__name__ + ": " + str(exc)[:512]
    finally:
        if rig is not None:
            try:
                rig.close()
                result["qemu_exit"] = rig.p.returncode
                require(rig.p.returncode == 0, "QEMU did not exit cleanly")
            except Exception as exc:
                result["passed"] = False
                result.setdefault("error", type(exc).__name__ + ": " + str(exc)[:512])
    return result


def mrb_program(mode):
    a = Afuc()

    def control(reg, value):
        a.imm(2, value)
        a.control(reg, 2)

    def memory_read(dst, peek=False):
        a.emit(0x981D0006 | dst << 11 | (0x100 if peek else 0))

    def cursor_to_scratch():
        control(0x27, 0x931)
        control(0x26, 3)
        for dst, scratch in ((11, 0x885), (12, 0x886), (13, 0x887)):
            a.mov(dst, 30)
            a.write(scratch, dst)

    control(0x18, MRB_BEGIN & 0xFFFFFFFF)
    control(0x19, MRB_BEGIN >> 32)
    control(0x1A, 2)
    memory_read(6, True)  # Actual DMA even though the cursor is retained.
    a.write(0x884, 6)
    cursor_to_scratch()
    a.imm(4, 1)
    a.write(0x883, 4)
    if mode == "mrb-sqe-write-refused":
        a.imm(4, 0xFFFFFFFF)
        a.write(0x931, 4)
        a.emit(0)
    else:
        a.emit(0x981F0006 | 10 << 11)  # Stop on empty RB, without fake input.
        memory_read(8)
        a.write(0x888, 8)
        cursor_to_scratch()  # Must show the real carry before the second read.
        memory_read(9)
        a.write(0x889, 9)
        a.imm(4, 2)
        a.write(0x883, 4)
        a.emit(0x981F0006 | 10 << 11)
    words = a.finish()
    raw = struct.pack("<%dI" % len(words), *words)
    require(0 < len(raw) <= 4096, "owned MRB AFUC exceeds its mapped page")
    return raw


def run_mrb_case(qemu, out, payload, mode):
    out.mkdir()
    result = {"name": mode, "passed": False, "checks": [], "poll_count": 0,
              "qtest_write_bus_return_observed": False}
    rig = None

    def check(name, condition, **details):
        result["checks"].append({"name": name, "passed": bool(condition), **details})
        require(condition, mode + ": " + name)

    try:
        rig = EudRig(qemu, out, payload, enabled=False,
                     extra_args=("-global", "qcom-adreno-a650.sp-backend=cpu"))
        result["command"] = rig.cmd
        deadline = time.monotonic() + 60

        def read(reg):
            require(time.monotonic() < deadline, "MRB case exceeded its 60-second boundary")
            return rig.r(GPU + reg * 4)

        def write(reg, value):
            require(time.monotonic() < deadline, "MRB case exceeded its 60-second boundary")
            rig.w(GPU + reg * 4, value)

        def prop(name):
            return rig.monitor("qom-get", {"path": "/machine/adreno-a650", "property": name})

        def poll(predicate):
            for _ in range(32):
                require(time.monotonic() < deadline, "bounded MRB poll timed out")
                result["poll_count"] += 1
                rig.step(1000000)
                if predicate():
                    return
            raise TimeoutError("MRB did not reach its real stop/fault boundary in 32 polls")

        values = rig.smc([0x42000C1B, 4, 0xFFFF0002, 0xFFFFFFFF,
                          0xFFFFFFFF, 0xFFFFFFFF, 0, 0])
        check("actual-smc-binds-gpu-context", values[0] == 0 and values[5] == 1,
              current_el=values[4] >> 2)
        pages, cb = page_tables(rig, mode)
        raw_program = mrb_program(mode)
        rig.write(pages[CODEVA], raw_program)
        rig.write(pages[MRB_LOW] + 0xFFC, struct.pack("<I", WORD1))
        rig.write(pages[MRB_HIGH], struct.pack("<I", WORD2))
        rig.write(pages[SHADOWVA], struct.pack("<4I", GUARD, GUARD, GUARD, GUARD))
        result["authored_afuc"] = identity(raw_program)
        result["translation"] = {
            "mrb_begin_iova": MRB_BEGIN, "first_pa": pages[MRB_LOW] + 0xFFC,
            "second_iova": MRB_HIGH, "second_pa": pages[MRB_HIGH],
            "first_page_present": mode != "mrb-first-dma-fault",
            "second_page_present": mode != "mrb-later-dma-fault",
            "context_bank": 2, "va_bits": 39,
        }
        watched = {pa: rig.read(pa, 4096) for pa in pages.values()}
        check("cold-empty-mrb-cursor", read(0x931) == read(0x932) == read(0x933) == 0 and
              prop("unknown-reads") == 0)
        for reg, value in ((0x800, RINGVA), (0x801, 0), (0x802, 0x20C),
                           (0x804, SHADOWVA), (0x805, 0),
                           (0x844, 0x6E), (0x830, CODEVA), (0x831, 0),
                           (0x38, (1 << 9) | (1 << 20))):
            write(reg, value)
        write(0x808, 1)
        early_fault = mode in ("mrb-first-dma-fault", "mrb-sqe-write-refused")
        poll(lambda: read(0x823) != 0 if early_fault else
             read(0x883) == 1 and read(0x210) == 0)

        def cursor():
            # The guest is stopped: this is not an atomic live 64-bit read claim.
            return read(0x931) | read(0x932) << 32, read(0x933)

        def fault_state():
            return {"fsr": rig.r(cb + 0x58),
                    "far": struct.unpack("<Q", rig.read(cb + 0x60, 8))[0]}

        def state():
            return {"cursor": cursor(),
                    "registers": [read(reg) for reg in (0x949, 0x94A, 0x806, 0x201, 0x823)],
                    "steps": prop("firmware-steps"), "pc": prop("firmware-pc"),
                    "dma_faults": prop("dma-faults"), "ring_words": prop("ring-words"),
                    "unknown_reads": prop("unknown-reads"), "smmu": fault_state()}

        if mode == "mrb-first-dma-fault":
            check("peek-really-dmas-and-fails-without-cursor-advance",
                  cursor() == (MRB_BEGIN, 2) and read(0x883) == read(0x884) == 0 and
                  read(0x823) == (1 << 5) and read(0x201) == (1 << 9) and
                  prop("dma-faults") == 1)
            fault = fault_state()
            check("peek-translation-fault-address", fault == {"fsr": 0x402, "far": MRB_BEGIN},
                  **fault)
        else:
            check("actual-mrb-peek-retains-cursor",
                  cursor() == (MRB_BEGIN, 2) and read(0x884) == WORD1 and
                  prop("dma-faults") == 0)
            check("sqe-reads-the-same-readonly-cursor",
                  read(0x885) == 0xFFFFFFFC and read(0x886) == 0 and read(0x887) == 2)
            if mode == "mrb-sqe-write-refused":
                check("sqe-cannot-write-readonly-mrb", prop("unknown-writes") == 1 and
                      read(0x823) == (1 << 1) and read(0x201) == (1 << 9))

        before = state()
        for _ in range(8):
            cursor()
        check("mrb-queries-preserve-cursor-fault-and-execution",
              state() == before and all(rig.read(pa, 4096) == data for pa, data in watched.items()))
        writes = prop("unknown-writes")
        for reg in (0x931, 0x932, 0x933):
            write(reg, 0xFFFFFFFF)
        check("host-mrb-writes-dispatch-rejected", prop("unknown-writes") == writes + 3 and
              state() == before, bus_return_claimed=False)

        if mode in ("mrb-ownership", "mrb-later-dma-fault"):
            if mode == "mrb-ownership":
                write(0x808, 3)
                stopped = state()
                rig.step(1000000)
                check("halt-retains-mrb-cursor", state() == stopped and cursor() == (MRB_BEGIN, 2))
            rig.write(pages[RINGVA], struct.pack("<I", 0x6500BEEF))
            write(0x807, 1)
            write(0x808, 1)
            poll(lambda: read(0x823) != 0 if mode == "mrb-later-dma-fault" else
                 read(0x883) == 2 and read(0x210) == 0)
            check("actual-consumption-carries-into-high-dword",
                  read(0x885) == 0 and read(0x886) == 1 and read(0x887) == 1 and
                  read(0x888) == WORD1)
            if mode == "mrb-later-dma-fault":
                check("later-mrb-fault-retains-committed-prefix",
                      cursor() == (MRB_HIGH, 1) and read(0x889) == 0 and
                      read(0x823) == (1 << 5) and read(0x201) == (1 << 9) and
                      prop("dma-faults") == 1)
                fault = fault_state()
                check("later-translation-fault-address", fault == {"fsr": 0x402, "far": MRB_HIGH},
                      **fault)
            else:
                check("successful-mrb-consumption-uses-both-translated-pages",
                      cursor() == (MRB_HIGH + 4, 0) and read(0x889) == WORD2 and
                      read(0x806) == 1 and prop("ring-words") == 1 and
                      read(0x201) == 0 and prop("dma-faults") == 0 and
                      fault_state()["fsr"] == 0x400)
                check("mrb-rptr-write-is-not-completion",
                      rig.read(pages[SHADOWVA], 16) == struct.pack("<4I", 1, GUARD, GUARD, GUARD))
            before = state()
            for _ in range(8):
                cursor()
            check("post-outcome-mrb-query-is-pure", state() == before)

        check("mrb-does-not-invent-fence-or-completion", read(0x201) & (1 << 20) == 0 and
              rig.read(pages[SHADOWVA] + 4, 12) == struct.pack("<3I", GUARD, GUARD, GUARD))
        ram_before_reset = {pa: rig.read(pa, 4096) for pa in pages.values()}
        write(0x43, 1)
        check("reset-clears-mrb-not-guest-ram",
              cursor() == (0, 0) and all(rig.read(pa, 4096) == data
                                        for pa, data in ram_before_reset.items()))
        result["passed"] = True
    except Exception as exc:
        result["error"] = type(exc).__name__ + ": " + str(exc)[:512]
    finally:
        if rig is not None:
            try:
                rig.close()
                result["qemu_exit"] = rig.p.returncode
                require(rig.p.returncode == 0, "QEMU did not exit cleanly")
            except Exception as exc:
                result["passed"] = False
                result.setdefault("error", type(exc).__name__ + ": " + str(exc)[:512])
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--qemu", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    repo, qemu = args.repo.resolve(strict=True), args.qemu.resolve(strict=True)
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    report = {"schema": "tb371fc-adreno-roq-owned-v1", "passed": False,
              "source_and_elf_retained": False, "cases": [],
              "oem_firmware_used": False, "host_gpu_used": False,
              "physical_roq_capacity_qualified": False, "prefetch_timing_qualified": False,
              "gpu_driver_boot_qualified": False, "rendering_qualified": False,
              "mrb_prefetch_qualified": False, "mrb_roq_capacity_qualified": False,
              "cpu_irq_delivery_observed": False, "qtest_write_bus_return_observed": False}
    sources = executable = payload_receipt = None
    payload = None
    try:
        sources = source_snapshot(repo)
        raw, executable = snapshot(qemu, 256 * 1024 * 1024)
        require(raw[:6] == b"\x7fELF\x02\x01", "QEMU is not the complete host ELF")
        payload, compile_receipt = prepare(out)
        _, payload_receipt = snapshot(payload, 8192)
        report.update(sources=sources, qemu=executable, owned_mailbox=payload_receipt,
                      compile=compile_receipt)
        for mode in CASES + MRB_CASES:
            runner = run_mrb_case if mode in MRB_CASES else run_case
            report["cases"].append(runner(qemu, out / mode, payload, mode))
            require(report["cases"][-1]["passed"], "owned case failed: " + mode)
        report["passed"] = True
    except Exception as exc:
        report["error"] = type(exc).__name__ + ": " + str(exc)[:512]
    finally:
        try:
            require(sources is not None and executable is not None and payload_receipt is not None,
                    "initial identities were not all captured")
            require(source_snapshot(repo) == sources, "selected sources changed")
            require(snapshot(qemu, 256 * 1024 * 1024)[1] == executable, "QEMU changed")
            require(snapshot(payload, 8192)[1] == payload_receipt, "owned mailbox changed")
            report["source_and_elf_retained"] = True
        except Exception as exc:
            report["passed"] = False
            report["retention_error"] = type(exc).__name__ + ": " + str(exc)[:512]
    encoded = (json.dumps(report, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()
    require(len(encoded) <= REPORT_CAP, "complete owned report exceeds 128 KiB")
    (out / "report.json").write_bytes(encoded)
    last_case = report["cases"][-1] if report["cases"] else {}
    last_failure = next((row["name"] for row in reversed(last_case.get("checks", []))
                         if row.get("passed") is False), None)
    print(json.dumps({"schema": report["schema"], "passed": report["passed"],
                      "case_count": len(report["cases"]),
                      "source_and_elf_retained": report["source_and_elf_retained"],
                      "error": report.get("error"),
                      "retention_error": report.get("retention_error"),
                      "last_case": last_case.get("name"),
                      "last_case_error": last_case.get("error"),
                      "last_failed_check": last_failure},
                     sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
