#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Owned AFUC -> software A650/SP local ATOMIC.ADD with real SMMUv2 output.

Only shader/code inputs, page tables and output guards are host-written. Lane
zero initializes each counter through STL; the shader emits old tickets and
the post-barrier count. No OEM input, host GPU or PM4 compute shortcut is used.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import struct
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_adreno_a650_ldl import (
    Afuc, EudRig, prepare, identity, require, snapshot,
    source_snapshot as ldl_source_snapshot, roq_source_snapshot,
    configuration as ldl_configuration,
    page_tables, GPU, CODEVA, RINGVA, SHADOWVA, SHADERVA, OUTPUTVA, PAGE, GUARD,
)

REPORT_CAP = 128 * 1024
CASES = ("local-atomic-tickets", "output-readonly", "output-unmapped-prefix")
EXTRA_SOURCES = (
    "tb371fc/tests/test_adreno_a650_local_atomic.py",
    "tb371fc/docs/adreno-a650-local-atomic.md",
    ".github/workflows/tb371fc-adreno-local-atomic.yml",
)


def source_snapshot(repo):
    # Keep the existing 35-file LDL and 25-file ROQ closures comparable.
    base = ldl_source_snapshot(repo)
    extra = {name: snapshot(repo / name, 4 * 1024 * 1024)[1]
             for name in EXTRA_SOURCES}
    require(not set(extra).intersection(base["files"]), "duplicate source capture")
    return {**base, "files": {**base["files"], **extra}}


def shader(output):
    # Fixed native words, independently encoded from Mesa 25.1.9 XML. The
    # address is the only substituted operand; expected output is never input.
    words = (
        0x200CC003000000D4,  # mov.u32 r0.w,r53.x (group x)
        0x5610000320100003,  # mul.u24 r0.w,r0.w,16
        0x4210000320070003,  # add.u r0.w,r0.w,7
        0x204CC00500000000,  # mov.u32 r1.y,0
        0x42B400F820000000,  # cmps.s.eq p0.x,r0.x,0
        0x0090000000000002,  # br !p0.x,+2 (only lane 0 reaches STL)
        0xC1060B0001800006,  # stl.u32 l[r1.y],r0.w,1
        0xF042000000000000,  # bar.g
        0x204CC00600000001,  # mov.u32 r1.z,1
        0xC406000706014001,  # atomic.add.untyped.1d.u32.1.l r1.w,l[r1.y],r1.z
        0xF042000000000000,  # bar.g
        0xC046000801814001,  # ldl.u32 r2.x,l[r1.y],1
        0x204CC00A00000000 | (output & 0xFFFFFFFF),  # mov.u32 r2.z, low(output)
        0x204CC00B00000000 | (output >> 32),  # mov.u32 r2.w, high(output)
        0x200CC00C000000D4,  # mov.u32 r3.x,r53.x
        0x5610000C2020000C,  # mul.u24 r3.x,r3.x,32
        0x4210000A000C000A,  # add.u r2.z,r2.z,r3.x
        0x5610000C20080000,  # mul.u24 r3.x,r0.x,8
        0x4210000A000C000A,  # add.u r2.z,r2.z,r3.x
        0xC0C615000280000E,  # stg.u32 g[r2.z],r1.w,2 (old, final)
        0x0300000000000000,  # end
    )
    require(0 <= output <= (1 << 39) - 64, "owned output VA exceeds its table")
    require(len(words) == 21, "authored control-flow length changed")
    raw = struct.pack("<32Q", *(words + (0,) * 11))
    require(len(raw) == 256, "shader is not two native LOAD_STATE units")
    return raw


def configuration():
    result = ldl_configuration()
    result[0xA9BC] = 2
    return result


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
                       (0xB9A2, SHADERVA >> 32), (0xB9A0, 0xB60000)):
        register(reg, value)  # CS_SHADER, indirect, two 128-byte blocks.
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
        offset = 0xFF4 if mode == "output-unmapped-prefix" else 64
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
        check("local-rmw-and-ldl-do-not-use-global-reads", counters["sp-global-bytes-read"] == 0)
        expected = bytearray([0xA5] * (2 * PAGE))
        if mode == "local-atomic-tickets":
            groups, valid = [], True
            for group, initial in enumerate((7, 23)):
                pairs = [struct.unpack_from("<II", actual, offset + group * 32 + lane * 8)
                         for lane in range(4)]
                groups.append({"initial": initial, "tickets": [pair[0] for pair in pairs],
                               "final_counts": [pair[1] for pair in pairs]})
                valid = (valid and sorted(pair[0] for pair in pairs) ==
                         list(range(initial, initial + 4)) and
                         all(pair[1] == initial + 4 for pair in pairs))
                for lane, pair in enumerate(pairs):
                    struct.pack_into("<II", expected, offset + group * 32 + lane * 8,
                                     pair[0], initial + 4)
            result["ticket_groups"] = groups
            check("two-groups-return-old-tickets-and-final-counts-with-full-output-guards",
                  valid and actual == expected, groups=groups)
            check("lane-zero-initialized-barrier-program-completes-eight-invocations",
                  counters["sp-dispatches"] == 1 and counters["sp-invocations"] == 8 and
                  counters["sp-instructions"] == 162 and counters["sp-global-bytes-written"] == 64)
            check("success-has-no-dma-or-sp-fault", counters["sp-faults"] == 0 and
                  counters["dma-faults"] == 0 and fault["fsr"] == 0x400)
            check("real-event-sequence-finishes-at-empty-waitin",
                  counters["firmware-pc"] == wait_pc and result["rbbm_busy"] == 0 and
                  read(0x806) == 0 and prop("ring-words") == 0)
            check("compute-does-not-invent-an-interrupt",
                  result["cp_interrupt"] == 0 and result["rbbm_interrupt"] == 0)
        else:
            prefix = 12 if mode == "output-unmapped-prefix" else 0
            if prefix:
                # The unchanged scheduler visits lane 0 then lane 1: old 7,
                # final 11, then old 8 before the next page rejects final 11.
                expected[offset:offset + prefix] = struct.pack("<3I", 7, 11, 8)
            check("fault-retains-exact-store-prefix-and-all-other-bytes", actual == expected,
                  committed_bytes=prefix)
            check("failed-dispatch-is-not-completed",
                  counters["sp-dispatches"] == 0 and counters["sp-invocations"] == 0 and
                  counters["sp-instructions"] == (59 if prefix else 49) and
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
    report = {"schema": "tb371fc-adreno-local-atomic-owned-v1", "passed": False, "cases": [],
              "source_and_elf_retained": False, "oem_firmware_used": False,
              "host_gpu_used": False, "physical_gpu_qualified": False,
              "linux_gpu_boot_qualified": False, "pm4_compute_handler_qualified": False,
              "cpu_irq_delivery_observed": False, "qtest_write_bus_return_observed": False,
              "local_memory_security_wipe_qualified": False,
              "global_atomics_qualified": False, "physical_atomic_order_qualified": False,
              "parallel_host_atomicity_qualified": False}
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
