#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Owned AFUC -> A650/SP -> STL/BAR.G/LDL/STG with real SMMUv2 DMA.

Only instruction/data inputs and page tables are written by the host. The
shader writes each observed result. This is the software CPU SP backend, not
host graphics forwarding, an OEM shader/firmware boot, or a CP_EXEC_CS handler.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import struct
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_adreno_a650_pm4_fence import Afuc
from test_adreno_a650_roq import (
    identity, require, snapshot, source_snapshot as roq_source_snapshot,
)
from test_eud_reference import EudRig
from test_ufs_scm_reference import prepare

GPU, SMMU, TABLES, MEMORY = 0x03D00000, 0x03DA0000, 0x81000000, 0x82000000
CODEVA, RINGVA, SHADOWVA = 0x1000, 0x10000, 0x20000
SHADERVA, OUTPUTVA = 0x456780000, 0x567890000
PAGE, REPORT_CAP = 4096, 128 * 1024
GUARD = 0x5A650A5A
CASES = ("shared-exchange", "output-readonly", "output-unmapped-prefix")
EXTRA_SOURCES = (
    "hw/display/qcom-adreno-ir3.c", "include/hw/display/qcom-adreno-ir3.h",
    "hw/display/qcom-adreno-sp.c", "include/hw/display/qcom-adreno-sp.h",
    "hw/display/meson.build", "tb371fc/tests/test_adreno_ir3.c",
    "tb371fc/tests/test_adreno_sp.c", "tb371fc/tests/test_adreno_a650_ldl.py",
    "tb371fc/docs/adreno-a650-ldl.md", ".github/workflows/tb371fc-adreno-ldl.yml",
)


def source_snapshot(repo):
    # The established ROQ closure remains independently comparable in CI.
    base = roq_source_snapshot(repo)
    extra = {name: snapshot(repo / name, 4 * 1024 * 1024)[1]
             for name in EXTRA_SOURCES}
    require(not set(extra).intersection(base["files"]), "duplicate source capture")
    return {**base, "files": {**base["files"], **extra}}


def shader(output):
    # Independently written Mesa-25.1.9 native words. Only the owned output
    # address changes; no host interpreter computes or installs shader results.
    words = (
        0x5610000320040000,  # mul.u24 r0.w,r0.x,4
        0x200CC004000000D4,  # mov.u32 r1.x,r53.x (group x)
        0x4210000400000004,  # add.u r1.x,r1.x,r0.x
        0x4210000420010004,  # add.u r1.x,r1.x,1
        0xC106070001800008,  # stl.u32 l[r0.w],r1.x,1
        0xF042000000000000,  # bar.g
        0x43F0000520040003,  # xor.b r1.y,r0.w,4: another invocation's slot
        0xC046000601814001,  # ldl.u32 r1.z,l[r1.y],1
        0x204CC00800000000 | (output & 0xFFFFFFFF),
        0x204CC00900000000 | (output >> 32),
        0x200CC00A000000D4,  # mov.u32 r2.z,r53.x
        0x5610000A2010000A,  # mul.u24 r2.z,r2.z,16
        0x42100008000A0008,  # add.u r2.x,r2.x,r2.z
        0x4210000800030008,  # add.u r2.x,r2.x,r0.w
        0xC0C611000180000C,  # stg.u32 g[r2.x:r2.y],r1.z,1
        0x0300000000000000,  # end
    )
    require(0 <= output <= (1 << 39) - 32, "owned output VA exceeds its table")
    raw = struct.pack("<16Q", *words)
    require(len(raw) == 128, "shader is not one native LOAD_STATE unit")
    return raw


def configuration():
    return {
        0xA9B0: 0x80001000,  # merged, 32 full vec4 registers
        0xA9B1: 1,           # Linux85d82 SP_CS_UNKNOWN_A9B1: 2 KiB local limit
        0xA9B3: 0, 0xA9B4: SHADERVA & 0xFFFFFFFF, 0xA9B5: SHADERVA >> 32,
        0xA9BB: 0x100, 0xA9BC: 1, 0xB987: 0x100,
        0xB990: 1 | (3 << 2), 0xB991: 8, 0xB992: 0,
        0xB993: 1, 0xB994: 0, 0xB995: 1, 0xB996: 0,
        0xB997: 0x00DCD8D4, 0xB998: 0xFC,  # local r0, group r212
        0xB999: 2, 0xB99A: 1, 0xB99B: 1,
    }


def program():
    a = Afuc()
    a.emit(0x016DC093)  # A650 version-bearing NOP.

    def register(reg, value):
        a.imm(2, reg)
        a.control(0x24, 2)
        a.imm(2, value)
        a.control(0x25, 2)

    for reg, value in configuration().items():
        register(reg, value)
    for reg, value in ((0xB9A1, SHADERVA & 0xFFFFFFFF),
                       (0xB9A2, SHADERVA >> 32), (0xB9A0, 0x760000)):
        register(reg, value)  # CS_SHADER, indirect, one 128-byte block.
    for word in (
            0x8B1D00E7, 0x881F0003,  # PIPE_EVENT_CMD compute
            0x881DD600, 0x881F0000,  # CP_EVENT_START
            0x881DBB01, 0x881F0000,  # HLSQ_DISPATCH_CMD
            0x881D9841, 0x881F0000,  # PC_DISPATCH_CMD: actual SP execution
            0x881DBB02, 0x881F0005,  # HLSQ_EVENT_CMD, only after successful SP
            0x881D9842, 0x881F0005,  # PC_EVENT_CMD
            0x881DD601, 0x881F0000): # CP_EVENT_END
        a.emit(word)
    a.wait()
    words = a.finish()
    raw = struct.pack("<%dI" % len(words), *words)
    require(0 < len(raw) <= PAGE, "owned AFUC exceeds its mapped page")
    return raw, len(words) - 1


def page_tables(rig, mode):
    virtual = (CODEVA, RINGVA, SHADOWVA, SHADERVA, OUTPUTVA, OUTPUTVA + PAGE)
    pages = {va: MEMORY + index * PAGE for index, va in enumerate(virtual)}
    tables = {(): (TABLES, bytearray(PAGE))}
    for va, pa in pages.items():
        rig.write(pa, bytes([0xA5]) * PAGE if va >= OUTPUTVA else bytes(PAGE))
        if mode == "output-unmapped-prefix" and va == OUTPUTVA + PAGE:
            continue
        indices = ((va >> 30) & 511, (va >> 21) & 511, (va >> 12) & 511)
        for depth in range(2):
            key = indices[:depth + 1]
            if key not in tables:
                tables[key] = (TABLES + len(tables) * PAGE, bytearray(PAGE))
                struct.pack_into("<Q", tables[indices[:depth]][1],
                                 indices[depth] * 8, tables[key][0] | 3)
        readonly = va == SHADERVA or (mode == "output-readonly" and va == OUTPUTVA)
        struct.pack_into("<Q", tables[indices[:2]][1], indices[2] * 8,
                         pa | (0x7C3 if readonly else 0x743))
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
    return pages, tables, cb


def run_case(qemu, out, payload, mode):
    out.mkdir()
    result = {"name": mode, "passed": False, "checks": [], "poll_count": 0,
              "qtest_write_bus_return_observed": False,
              "cpu_irq_delivery_observed": False}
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
            require(time.monotonic() < deadline, "case exceeded its 60-second boundary")
            return rig.r(GPU + reg * 4)

        def write(reg, value):
            require(time.monotonic() < deadline, "case exceeded its 60-second boundary")
            rig.w(GPU + reg * 4, value)

        def prop(name):
            return rig.monitor("qom-get", {"path": "/machine/adreno-a650", "property": name})

        check("actual-device-uses-software-sp", prop("sp-backend") == "cpu")
        values = rig.smc([0x42000C1B, 4, 0xFFFF0002, 0xFFFFFFFF,
                          0xFFFFFFFF, 0xFFFFFFFF, 0, 0])
        check("actual-smc-binds-context-2", values[0] == 0 and values[5] == 1,
              current_el=values[4] >> 2)
        pages, tables, cb = page_tables(rig, mode)
        offset = 0xFFA if mode == "output-unmapped-prefix" else 64
        output = OUTPUTVA + offset
        ir3, (afuc, wait_pc) = shader(output), program()
        rig.write(pages[SHADERVA], ir3)
        rig.write(pages[CODEVA], afuc)
        rig.write(pages[SHADOWVA], struct.pack("<4I", GUARD, GUARD, GUARD, GUARD))
        watched = {pa: rig.read(pa, PAGE) for va, pa in pages.items() if va < OUTPUTVA}
        watched.update({pa: rig.read(pa, PAGE) for pa, _ in tables.values()})
        result.update(authored_ir3=identity(ir3), authored_afuc=identity(afuc),
                      translation={"context_bank": 2, "address_bits": 39,
                                   "shader_iova": SHADERVA, "shader_pa": pages[SHADERVA],
                                   "output_iova": output, "output_page_pa": pages[OUTPUTVA],
                                   "next_page_mapped": mode != "output-unmapped-prefix",
                                   "first_output_page_writable": mode != "output-readonly"})
        check("cold-device-has-no-work-or-output",
              read(0x823) == read(0x201) == 0 and
              prop("sp-dispatches") == prop("sp-invocations") == prop("sp-faults") == 0 and
              rig.read(pages[OUTPUTVA], PAGE) == bytes([0xA5]) * PAGE and
              rig.read(pages[OUTPUTVA + PAGE], PAGE) == bytes([0xA5]) * PAGE)
        for reg, value in ((0x800, RINGVA), (0x801, 0), (0x802, 0x20C),
                           (0x804, SHADOWVA), (0x805, 0), (0x844, 0x6E),
                           (0x830, CODEVA), (0x831, 0),
                           (0x38, (1 << 9) | (1 << 20)), (0x807, 0), (0x808, 1)):
            write(reg, value)
        for _ in range(32):
            require(time.monotonic() < deadline, "bounded SQE poll timed out")
            result["poll_count"] += 1
            rig.step(1000000)
            if read(0x823) or prop("firmware-pc") == wait_pc:
                break
        else:
            raise TimeoutError("SQE did not reach the owned stop/fault boundary in 32 polls")
        counters = {name: prop(name) for name in (
            "firmware-pc", "firmware-steps", "unknown-reads", "unknown-writes",
            "sp-dispatches", "sp-invocations", "sp-instructions", "sp-faults",
            "sp-global-bytes-read", "sp-global-bytes-written", "dma-faults",
            "raster-draws", "cache-events")}
        fault = {"fsr": rig.r(cb + 0x58),
                 "far": struct.unpack("<Q", rig.read(cb + 0x60, 8))[0],
                 "fsynr0": rig.r(cb + 0x68)}
        result.update(counters=counters, smmu_fault=fault,
                      cp_interrupt=read(0x823), rbbm_interrupt=read(0x201),
                      rbbm_busy=read(0x210))
        actual = rig.read(pages[OUTPUTVA], PAGE) + rig.read(pages[OUTPUTVA + PAGE], PAGE)
        result["output"] = identity(actual)
        check("real-sqe-programs-the-compute-registers",
              all(read(reg) == value for reg, value in configuration().items()))
        check("inputs-tables-and-shadow-remain-byte-exact",
              all(rig.read(pa, PAGE) == data for pa, data in watched.items()))
        check("no-unknown-register-or-raster-cache-shortcut",
              all(counters[key] == 0 for key in
                  ("unknown-reads", "unknown-writes", "raster-draws", "cache-events")))
        check("ldl-uses-local-memory-not-global-reads", counters["sp-global-bytes-read"] == 0)
        expected = bytearray([0xA5] * (2 * PAGE))
        if mode == "shared-exchange":
            for group in range(2):
                for lane in range(4):
                    struct.pack_into("<I", expected, offset + group * 16 + lane * 4,
                                     group + (lane ^ 1) + 1)
            check("two-groups-load-other-invocations-with-full-output-guards", actual == expected)
            check("actual-barrier-shader-completes-eight-invocations",
                  counters["sp-dispatches"] == 1 and counters["sp-invocations"] == 8 and
                  counters["sp-instructions"] == 128 and counters["sp-global-bytes-written"] == 32)
            check("success-has-no-dma-or-sp-fault", counters["sp-faults"] == 0 and
                  counters["dma-faults"] == 0 and fault["fsr"] == 0x400)
            check("real-event-sequence-finishes-at-empty-waitin",
                  counters["firmware-pc"] == wait_pc and result["rbbm_busy"] == 0 and
                  read(0x806) == 0 and prop("ring-words") == 0)
            check("compute-does-not-invent-an-interrupt",
                  result["cp_interrupt"] == 0 and result["rbbm_interrupt"] == 0)
        else:
            prefix = 6 if mode == "output-unmapped-prefix" else 0
            if prefix:
                expected[offset:offset + prefix] = b"\x02\x00\x00\x00\x01\x00"
            check("fault-retains-exact-store-prefix-and-all-other-bytes", actual == expected,
                  committed_bytes=prefix)
            check("failed-dispatch-is-not-completed",
                  counters["sp-dispatches"] == 0 and counters["sp-invocations"] == 0 and
                  counters["sp-instructions"] == (42 if prefix else 32) and
                  counters["sp-global-bytes-written"] == prefix)
            check("real-smmu-stg-write-fault",
                  fault["fsr"] == (0x402 if prefix else 0x408) and
                  fault["far"] == (OUTPUTVA + PAGE if prefix else output) and
                  bool(fault["fsynr0"] & (1 << 4)) and
                  counters["sp-faults"] == 1 and counters["dma-faults"] == 1, **fault)
            check("only-error-interrupt-status-and-no-success-event",
                  result["cp_interrupt"] == (1 << 5) and
                  result["rbbm_interrupt"] == (1 << 9) and result["rbbm_busy"] != 0 and
                  counters["firmware-pc"] != wait_pc)
            before = (counters, fault, actual)
            rig.step(1000000)
            after_counters = {name: prop(name) for name in counters}
            after_fault = {"fsr": rig.r(cb + 0x58),
                           "far": struct.unpack("<Q", rig.read(cb + 0x60, 8))[0],
                           "fsynr0": rig.r(cb + 0x68)}
            after_output = rig.read(pages[OUTPUTVA], PAGE) + rig.read(pages[OUTPUTVA + PAGE], PAGE)
            check("stopped-fault-does-not-replay-prefix",
                  (after_counters, after_fault, after_output) == before)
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
    require(out != repo and repo not in out.parents, "output must be outside the source tree")
    out.mkdir(parents=True, exist_ok=False)
    report = {"schema": "tb371fc-adreno-ldl-owned-v1", "passed": False, "cases": [],
              "source_and_elf_retained": False, "oem_firmware_used": False,
              "host_gpu_used": False, "physical_gpu_qualified": False,
              "linux_gpu_boot_qualified": False, "pm4_compute_handler_qualified": False,
              "cpu_irq_delivery_observed": False, "qtest_write_bus_return_observed": False,
              "local_memory_security_wipe_qualified": False}
    sources = executable = payload_receipt = payload = None
    try:
        sources = source_snapshot(repo)
        raw, executable = snapshot(qemu, 256 * 1024 * 1024)
        require(raw[:6] == b"\x7fELF\x02\x01", "QEMU is not the complete host ELF")
        payload, compile_receipt = prepare(out)
        _, payload_receipt = snapshot(payload, 8192)
        report.update(sources=sources, qemu=executable, owned_mailbox=payload_receipt,
                      compile=compile_receipt)
        for mode in CASES:
            report["cases"].append(run_case(qemu, out / mode, payload, mode))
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
                      "error": report.get("error"), "retention_error": report.get("retention_error"),
                      "last_case": last_case.get("name"), "last_case_error": last_case.get("error"),
                      "last_failed_check": last_failure}, sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
