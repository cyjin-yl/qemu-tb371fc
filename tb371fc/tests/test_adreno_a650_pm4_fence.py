#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Real A6xx PM4 -> authored native AFUC -> EVENT_TS -> SMMU -> RBBM bit 20.

The public test firmware implements only PKT4, one-DWORD CP_MEM_WRITE, and
one/four-DWORD CP_EVENT_WRITE. It is not OEM SQE firmware or secure/GMU boot.
No host GPU, Vulkan server, injected completion IRQ, or direct fence store is
used. The submitted fence is the seven-DWORD NativeAdrenoRing gen6 sequence.
See ../docs/adreno-a650-event-ts.md for sources and the supported boundary.
"""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys
import time
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_eud_reference import EudRig
from test_ufs_scm_reference import prepare

GPU, SMMU, TABLES, MEMORY = 0x03d00000, 0x03da0000, 0x81000000, 0x82000000
CODEVA, RINGVA, MEMPTRS, OUTPUTVA = 0x1000, 0x10000, 0x20000, 0x40000
FENCE_IRQ, ERROR_IRQ = 1 << 20, 1 << 9
GUARD, SEQNO = 0x5a650a5a, 0x1234abcd


def parity(value):
    return (value.bit_count() & 1) ^ 1


def packet7(opcode, payload):
    count = len(payload)
    return [0x70000000 | opcode << 16 | parity(opcode) << 23 |
            count | parity(count) << 15, *payload]


def fence_packet(address, seqno, event=0x80000004):
    # NativeAdrenoRing::emitFence: SCRATCH_REG(2), then CP_EVENT_WRITE.
    reg = 0x883 + 2
    scratch = 0x40000000 | reg << 8 | parity(reg) << 27 | 1
    return [scratch, seqno] + packet7(0x46, [event, address & 0xffffffff,
                                           address >> 32, seqno])


class Afuc:
    """Small encoder for the documented native instructions used by this test.

    Branch offsets include the native delay slot. No opcode is interpreted
    on the host at runtime; all words below are fetched/executed by the SQE.
    """
    def __init__(self):
        self.words, self.labels, self.fixups = [], {}, []

    def label(self, name):
        self.labels[name] = len(self.words)

    def emit(self, word):
        self.words.append(word)

    def imm(self, dst, value):
        if value <= 0xffff:
            self.emit(0x88000000 | dst << 16 | value)
        else:
            for shift in range(1, 32):
                if value & ((1 << shift) - 1) == 0 and value >> shift <= 0xffff:
                    self.emit(0x88000000 | shift << 21 | dst << 16 | value >> shift)
                    return
            # Reading $addr/$usraddr/$data consumes a hardware FIFO. Never
            # use a read-modify-write immediate expansion on those ports.
            assert dst < 29
            self.emit(0x8a000000 | dst << 16 | value >> 16)
            self.alu(6, dst, dst, value & 0xffff)  # or

    def mov(self, dst, src, repeat=False):
        self.emit(0x98000006 | int(repeat) << 26 | src << 16 | dst << 11)

    def alu(self, op, dst, src, immediate):
        self.emit(op << 27 | src << 21 | dst << 16 | immediate)

    def branch(self, op, src, value, label):
        self.fixups.append((len(self.words), label, "branch"))
        self.emit(op << 26 | src << 21 | value << 16)
        self.emit(0x01000000)  # nop: real branch delay instruction

    def control(self, reg, src=0):
        self.emit(0xa8000000 | src << 16 | reg)

    def write(self, reg, src):
        self.imm(29, reg)
        self.mov(31, src)

    def wait(self):
        self.emit(0xd8000000)
        self.emit(0x981f0806)

    def finish(self):
        for at, label, kind in self.fixups:
            value = self.labels[label] - at if kind == "branch" else self.labels[label]
            assert -32768 <= value <= 0xffff
            self.words[at] |= value & 0xffff
        return self.words


def firmware(variant="normal"):
    a = Afuc()
    for opcode, label in ((4, "pkt4"), (0x3d, "memory"), (0x46, "event")):
        a.imm(2, opcode)
        a.control(0x60, 2)
        a.fixups.append((len(a.words), label, "absolute"))
        a.imm(2, 0)
        a.control(0x61, 2)
    if variant == "pending-draw":
        a.imm(2, 0x309e0b)
        a.control(0x24, 2)
        for value in (0x4084, 1, 3):
            a.imm(2, value)
            a.control(0x25, 2)
        a.imm(2, 0x30)
        a.control(0x5c, 2)
    a.wait()

    a.label("pkt4")
    a.alu(10, 30, 1, 8)       # ushr $usraddr, $01, 8
    a.mov(31, 31, repeat=True)
    a.wait()

    a.label("memory")
    a.branch(48, 28, 3, "invalid")
    a.imm(29, 0xa0000000)    # NRT_ADDR lo/hi
    a.mov(31, 31)
    a.mov(31, 31)
    a.mov(31, 31)            # NRT_DATA: the payload is actually DMA-written
    a.wait()

    a.label("event")
    a.branch(49, 28, 1, "single")
    a.branch(48, 28, 4, "invalid")
    for dst in (3, 5, 6, 7):
        a.mov(dst, 31)        # event flags, address lo/hi, supplied seqno
    a.alu(5, 9, 3, 0xffff)
    a.branch(48, 9, 4, "invalid")
    a.alu(10, 10, 3, 16)
    a.alu(5, 10, 10, 0x3fff)
    a.branch(48, 10, 0, "invalid")  # Only IRQ/TIMESTAMP flags + event 4.
    a.alu(10, 4, 3, 29)
    a.alu(5, 4, 4, 6)        # PM4 bits 31/30 -> pipe bits 2/1
    a.alu(6, 4, 4, 0x100)    # EVENT_TS_CTRL.EVENT = CACHE_FLUSH
    if variant == "invalid-control":
        a.alu(6, 4, 4, 8)    # An unsupported control bit must fault.
    if variant != "counter-underflow":
        a.control(0x32)      # CACHE_FLUSH_PEND_INCR
    a.imm(2, 13)             # EVENT | TS_WRITE | CACHE_FLUSH_PEND_DECR
    a.write(0xe7000000, 2)
    a.imm(29, 0xe8000000)    # EVENT_TS_ADDR lo/hi, CTRL, DATA
    for src in (5, 6, 4):
        a.mov(31, src)
    if variant == "stale-data":
        a.branch(49, 12, 1, "after_data")
    if variant != "missing-data":
        a.mov(31, 7)
    if variant == "stale-data":
        a.imm(12, 1)
        a.label("after_data")
    a.branch(49, 0, 0, "pipeline")

    a.label("single")
    a.mov(9, 31)
    a.imm(2, 1)              # EVENT without TS_WRITE
    a.write(0xe7000000, 2)

    a.label("pipeline")
    a.write(0xd600, 0)       # CP_EVENT_START, context 0
    a.write(0xbb02, 9)       # HLSQ_EVENT_CMD, actual event code
    a.write(0x9842, 9)       # PC_EVENT_CMD: device does real work here
    a.imm(2, 5)              # CONTEXT_DONE
    a.write(0xbb02, 2)
    a.write(0x9842, 2)
    a.write(0xd601, 0)       # CP_EVENT_END
    a.emit(0xb802003a)       # cread $02, CACHE_FLUSH_PEND_COUNT
    a.write(0x886, 2)        # Diagnostic scratch: firmware-observed count.
    a.wait()

    a.label("invalid")
    a.emit(0)                # Unsupported native instruction, never success.
    return a.finish()


def cases():
    for name, options in (
        ("native-ring-low-iova", {"repeat": True, "masked": True}),
        ("native-ring-high-iova", {"high": True}),
        ("write-without-interrupt", {"event": 4}),
        ("no-event-no-completion", {"no_event": True}),
        ("readonly-fence", {"permission": 0x7c3, "dma_fault": True}),
        ("unmapped-fence", {"permission": None, "dma_fault": True}),
        ("unaligned-fence", {"unaligned": True}),
        ("timestamp-counter-unsupported", {"event": 0xc0000004}),
        ("invalid-control", {"variant": "invalid-control"}),
        ("missing-data", {"variant": "missing-data"}),
        ("stale-data-rejected", {"variant": "stale-data", "repeat_fault": True}),
        ("counter-underflow", {"variant": "counter-underflow"}),
        ("pending-draw", {"variant": "pending-draw"}),
        ("bad-pm4-parity", {"bad_parity": True}),
    ):
        yield dict(name=name, fault=name not in (
            "native-ring-low-iova", "native-ring-high-iova",
            "write-without-interrupt", "no-event-no-completion"), **options)


def run_case(qemu, test, out):
    out.mkdir(parents=True, exist_ok=False)
    r = None
    result = {"name": test["name"], "passed": False, "checks": [],
              "scope": "authored AFUC, real PM4/SMMU/IRQ; not OEM firmware boot"}

    def check(name, condition, detail=None):
        result["checks"].append({"name": name, "passed": bool(condition),
                                 "detail": detail})
        assert condition, (name, detail)

    def regw(reg, value):
        r.w(GPU + 4 * reg, value)

    def regr(reg):
        return r.r(GPU + 4 * reg)

    def prop(name):
        return r.monitor("qom-get", {"path": "/machine/adreno-a650",
                                     "property": name})

    try:
        payload, _ = prepare(out)
        vm = out / "vm"
        vm.mkdir()
        r = EudRig(qemu, vm, payload, enabled=False,
                   extra_args=("-global", "qcom-adreno-a650.sp-backend=cpu"))
        result["command"] = r.cmd
        r.command("irq_intercept_out /machine/adreno-a650 sysbus-irq")
        values = r.smc([0x42000c1b, 4, 0xffff0002, 0xffffffff,
                        0xffffffff, 0xffffffff, 0, 0])
        check("real-SMC-binds-CB2", values[0] == 0)
        memptrs = MEMPTRS | (0x100000000 if test.get("high") else 0)
        fence = memptrs + 4 + (1 if test.get("unaligned") else 0)
        # Isolate fence faults from RPTR writeback on the same logical page.
        shadow = 0x30000 if test.get("dma_fault") else memptrs
        pages, permissions = {}, {}
        for va, permission in ((CODEVA, 0x743), (RINGVA, 0x743),
                               (memptrs, test.get("permission", 0x743)),
                               (shadow, 0x743), (OUTPUTVA, 0x743)):
            if va not in pages:
                pages[va] = MEMORY + len(pages) * 0x1000
                permissions[va] = permission
                r.write(pages[va], bytes(0x1000))

        def write_va(va, data):
            assert (va & 0xfff) + len(data) <= 0x1000
            r.write(pages[va & ~0xfff] + (va & 0xfff), data)

        def read_va(va, size):
            assert (va & 0xfff) + size <= 0x1000
            return r.read(pages[va & ~0xfff] + (va & 0xfff), size)

        tables = {(): (TABLES, bytearray(0x1000))}
        for page, pa in sorted(pages.items()):
            if permissions[page] is None:
                continue
            indices = ((page >> 30) & 511, (page >> 21) & 511,
                       (page >> 12) & 511)
            for depth in range(2):
                key = indices[:depth + 1]
                if key not in tables:
                    child = TABLES + len(tables) * 0x1000
                    tables[key] = (child, bytearray(0x1000))
                    struct.pack_into("<Q", tables[indices[:depth]][1],
                                     indices[depth] * 8, child | 3)
            struct.pack_into("<Q", tables[indices[:2]][1], indices[2] * 8,
                             pa | permissions[page])
        for pa, data in tables.values():
            r.write(pa, data)
        cb = SMMU + 0xa000
        for address, value in (
            (SMMU + 0x1008, 1 << 16), (SMMU + 0x1808, 1),
            (cb + 0x10, 5 | (7 << 15)),
            (cb + 0x30, 25 | (1 << 8) | (1 << 10) | (3 << 12))):
            r.w(address, value)
        r.write(cb + 0x20, struct.pack("<Q", TABLES))
        for address, value in (
            (cb + 0x38, 0xff), (cb, 1 | 2 | (1 << 5) | (1 << 6)),
            (SMMU + 0x800, 0x80000000), (SMMU + 0xc00, 2),
            (SMMU, 0x200436)):
            r.w(address, value)

        code = firmware(test.get("variant", "normal"))
        program = struct.pack("<%dI" % len(code), *code)
        check("public-firmware-fits-mapped-page", len(program) <= 0x1000)
        result["authored_afuc_sha256"] = hashlib.sha256(program).hexdigest()
        write_va(CODEVA, program)
        write_va(memptrs, struct.pack("<4I", GUARD, GUARD, GUARD, GUARD))
        write_va(OUTPUTVA, struct.pack("<I", GUARD))
        regw(0x886, GUARD)
        for reg, value in ((0x800, RINGVA), (0x801, 0), (0x802, 0x20c),
                           (0x804, shadow & 0xffffffff), (0x805, shadow >> 32),
                           (0x844, 0x6e), (0x830, CODEVA), (0x831, 0),
                           (0x38, ERROR_IRQ | (0 if test.get("masked") else FENCE_IRQ))):
            regw(reg, value)

        write_pointer = 0
        rounds = 2 if test.get("repeat") or test.get("repeat_fault") else 1
        previous_fence = GUARD
        for iteration in range(rounds):
            expected_fault = test["fault"] and (not test.get("repeat_fault") or
                                                iteration != 0)
            seqno = SEQNO ^ (iteration * 0x55aa55aa)
            previous_store = 0xcafe6500 | iteration
            flush_counter_before = prop("cache-flush-pending")
            # Same single-word prologue events as NativeAdrenoRing gen6.
            words = sum((packet7(0x46, [e]) for e in (0x31, 0x18, 0x19)), [])
            words += packet7(0x3d, [OUTPUTVA, 0, previous_store])
            native_fence = fence_packet(fence, seqno, test.get("event", 0x80000004))
            if test.get("no_event"):
                native_fence = native_fence[:2]
            if test.get("bad_parity"):
                native_fence[2] ^= 1 << 15
            words += native_fence
            result.setdefault("submissions", []).append({
                "ring_dwords": [hex(x) for x in words],
                "native_fence_dwords": [hex(x) for x in native_fence],
                "seqno": seqno, "fence_iova": hex(fence)})
            write_va(RINGVA + write_pointer * 4,
                     struct.pack("<%dI" % len(words), *words))
            write_pointer += len(words)
            regw(0x807, write_pointer)
            if iteration == 0:
                regw(0x808, 1)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                r.step(1000000)
                if regr(0x823) or (regr(0x806) == write_pointer and
                                   regr(0x210) == 0):
                    break
            else:
                raise TimeoutError("native PM4 fence neither completed nor faulted")

            status, fault = regr(0x201), regr(0x823)
            data = struct.unpack("<4I", read_va(memptrs, 16))
            expect_fence = not expected_fault and not test.get("no_event")
            expect_irq = expect_fence and bool(test.get("event", 0x80000004) >> 31)
            check("SQE-fault-status", bool(fault) == expected_fault, hex(fault))
            check("fence-only-after-successful-event",
                  data[1] == (seqno if expect_fence else previous_fence), list(data))
            check("neighbour-DWORDs-unchanged", data[2:] == (GUARD, GUARD))
            check("scratch-before-fence-preserved", regr(0x885) == seqno)
            check("preceding-real-PM4-store-preserved",
                  read_va(OUTPUTVA, 4) == struct.pack("<I", previous_store))
            check("correct-RBBM-interrupt-bit", status ==
                  (ERROR_IRQ if expected_fault else FENCE_IRQ if expect_irq else 0), hex(status))
            check("SMMU-fault-only-for-denied-write",
                  bool(prop("dma-faults")) == bool(test.get("dma_fault")))
            if test.get("dma_fault"):
                fsr = r.r(cb + 0x58)
                far = struct.unpack("<Q", r.read(cb + 0x60, 8))[0]
                check("real-CB2-fault-address", fsr != 0 and far == fence,
                      {"fsr": hex(fsr), "far": hex(far)})
                check("SQE-flush-counter-retained-after-DMA-fault",
                      prop("cache-flush-pending") == flush_counter_before + 1,
                      {"before": flush_counter_before,
                       "after": prop("cache-flush-pending")})
            if not expected_fault:
                check("RPTR-and-shadow-are-not-fence",
                      regr(0x806) == write_pointer and data[0] == write_pointer)
                check("SQE-flush-counter-retired",
                      prop("cache-flush-pending") == 0)
                check("no-busy-work-remains", regr(0x210) == 0)
            check("masked-IRQ-line", bool(r.irq.get(0, False)) ==
                  (expected_fault or (expect_irq and
                                      not test.get("masked"))))
            if test.get("masked"):
                regw(0x38, ERROR_IRQ | FENCE_IRQ)
                check("unmask-pending-real-event-IRQ", bool(r.irq.get(0, False)))
            if expect_irq:
                regw(0x37, FENCE_IRQ)
                check("W1C-deasserts-IRQ", regr(0x201) == 0 and
                      not r.irq.get(0, False))
            if test.get("masked"):
                regw(0x38, ERROR_IRQ)
            if expect_fence:
                previous_fence = seqno
        result["passed"] = True
    except Exception as exc:
        result["error"] = repr(exc)
        result["traceback"] = traceback.format_exc()
    finally:
        if r is not None:
            r.close()
            result["qemu_exit_status"] = r.p.returncode
            if r.p.returncode != 0:
                result["passed"] = False
                result.setdefault("error", "QEMU did not exit cleanly")
        (out / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({"case": test["name"], "passed": result["passed"],
                      "error": result.get("error")}), flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--case", choices=[c["name"] for c in cases()])
    args = parser.parse_args()
    qemu = args.qemu.resolve(strict=True)
    args.out.mkdir(parents=True, exist_ok=False)
    results = []
    for test in cases():
        if args.case is None or args.case == test["name"]:
            results.append(run_case(qemu, test, args.out / test["name"]))
    summary = {"passed": all(r["passed"] for r in results),
               "cases": [{"name": r["name"], "passed": r["passed"]}
                         for r in results]}
    (args.out / "result.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
