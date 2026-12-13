#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Owned LDIB.U16 -> COV.U16U32 -> ADD -> STG on software A650.

The host authors inputs and guards. Real SP/SMMUv2 execution loads halves
from the established plain R32 buffer view; failed reads publish no GPR
vector or invented read-prefix count. No OEM input or host GPU is used.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import struct
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_adreno_a650_stib_u16 import source_snapshot as stib_source_snapshot
from test_adreno_a650_ldib import (
    EudRig, prepare, identity, require, snapshot, configuration, program,
    mapped_inputs as ldib_mapped_inputs,
    GPU, SMMU, CODEVA, RINGVA, SHADOWVA, SHADERVA, OUTPUTVA,
    PAGE, GUARD, DESCRIPTORVA, DESCRIPTOR_INDEX, INPUTVA,
)

REPORT_CAP = 128 * 1024
INPUT_HALVES = (0x1234, 0x8000, 0xFFFF, 0x00AB, 0xFFFE, 0x0010, 0x7FFF, 0x8001)
CASES = ("readonly-inputs", "descriptor-unmapped", "payload-user-denied",
         "payload-unmapped-prefix")
EXTRA_SOURCES = (
    "tb371fc/tests/test_adreno_a650_ldib_u16.py",
    "tb371fc/docs/adreno-a650-ldib-u16.md",
)


def source_snapshot(repo):
    base = stib_source_snapshot(repo)
    require(len(base["files"]) == 43, "prior U16 STIB source closure differs")
    extra = {name: snapshot(repo / name, 4 * 1024 * 1024)[1]
             for name in EXTRA_SOURCES}
    require(not set(extra).intersection(base["files"]), "duplicate source capture")
    return {**base, "files": {**base["files"], **extra}}


def shader(output):
    # Literal fields from fixed Mesa XML/compiler sources, not a captured
    # upstream U16 LDIB word. Half32..35 occupy full16/17 when merged, away
    # from full4 coordinate, full8..11 COV results and full12/13 output VA.
    words = (
        0x200CC004000000D4,  # mov.u32 full4,shared212: group x
        0x5610000420040004,  # mul.u24 full4,full4,4: halfword coordinate
        0xC02406200461B100,  # ldib.b.untyped.1d.u16.4 half32,full4,descriptor3
        0x2008C00800000020,  # cov.u16u32 full8,half32
        0x2008C00900000021,
        0x2008C00A00000022,
        0x2008C00B00000023,
        0x4210000820010008,  # add.u full8,full8,1: first component only
        0x204CC00C00000000 | (output & 0xFFFFFFFF),
        0x204CC00D00000000 | (output >> 32),
        0x200CC00E000000D4,  # group x -> output byte displacement
        0x5610000E2010000E,  # group * 16
        0x4210000C000E000C,
        0xC0C6190004800010,  # stg.u32 g[full12/13],full8..11
        0x0300000000000000,  # end
    )
    require(0 <= output <= (1 << 39) - 32, "owned output VA exceeds its table")
    require(len(words) == 15, "authored control-flow length changed")
    return struct.pack("<16Q", *(words + (0,)))


def mapped_inputs(rig, mode):
    require(mode in CASES, "unknown owned case")
    # Retain the real prior descriptor/input PTE fault choices. Change only
    # the authored R32 view and its halfword inputs, before the first GPU DMA.
    pages, tables, cb = ldib_mapped_inputs(rig, mode)
    base = INPUTVA + PAGE - 64
    descriptor = struct.pack("<16I", (0x4B << 22) | 0xA880, 4,
                             0x800D0010, 0, base & 0xFFFFFFFF, base >> 32,
                             *([0] * 10))
    rig.write(pages[DESCRIPTORVA] + DESCRIPTOR_INDEX * 64, descriptor)
    data = struct.pack("<8H", *INPUT_HALVES)
    rig.write(pages[INPUTVA] + PAGE - 12, data[:12])
    rig.write(pages[INPUTVA + PAGE], data[12:])
    return pages, tables, cb


def run_case(qemu, out, payload, mode):
    out.mkdir()
    result = {"name": mode, "passed": False, "checks": [], "poll_count": 0,
              "qtest_write_bus_return_observed": False,
              "cpu_irq_delivery_observed": False, "exact_read_prefix_observed": False}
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
        pages, tables, cb = mapped_inputs(rig, mode)
        check("real-context-keeps-user-permissions-and-translation",
              rig.r(SMMU + 0xC00) == 2 and rig.r(SMMU + 0x800) == 0x80000000 and
              bool(rig.r(cb) & 1) and not (rig.r(SMMU) & 1) and
              rig.r(cb + 0x58) == 0x400)
        descriptor = struct.unpack(
            "<16I", rig.read(pages[DESCRIPTORVA] + DESCRIPTOR_INDEX * 64, 64))
        descriptor_base = descriptor[4] | (descriptor[5] << 32)
        check("plain-r32-view-keeps-four-byte-texels-and-two-byte-load-components",
              descriptor[0] == ((0x4B << 22) | 0xA880) and
              descriptor[1] == 4 and descriptor[2] == 0x800D0010 and
              descriptor_base + 13 * 4 == INPUTVA + PAGE - 12,
              descriptor_element_bytes=4, instruction_component_bytes=2,
              start_texels=13, input_view_bytes=16)
        output, offset = OUTPUTVA + 64, 64
        ir3, (afuc, wait_pc) = shader(output), program()
        rig.write(pages[SHADERVA], ir3)
        rig.write(pages[CODEVA], afuc)
        rig.write(pages[SHADOWVA], struct.pack("<4I", GUARD, GUARD, GUARD, GUARD))
        watched = {pa: rig.read(pa, PAGE) for va, pa in pages.items()
                   if va not in (OUTPUTVA, OUTPUTVA + PAGE)}
        watched.update({pa: rig.read(pa, PAGE) for pa, _ in tables.values()})
        result.update(authored_ir3=identity(ir3), authored_afuc=identity(afuc),
                      translation={"context_bank": 2, "address_bits": 39,
                                   "shader_iova": SHADERVA, "shader_pa": pages[SHADERVA],
                                   "descriptor_iova": DESCRIPTORVA + DESCRIPTOR_INDEX * 64,
                                   "descriptor_page_pa": pages[DESCRIPTORVA],
                                   "descriptor_page_mapped": mode != "descriptor-unmapped",
                                   "data_iova": INPUTVA + PAGE - 12,
                                   "input_descriptor_element_bytes": 4,
                                   "input_descriptor_start_texels": 13,
                                   "input_view_bytes": 16,
                                   "data_page_pa": pages[INPUTVA],
                                   "data_next_page_pa": pages[INPUTVA + PAGE],
                                   "data_next_page_mapped": mode != "payload-unmapped-prefix",
                                   "data_first_page_user_readable": mode != "payload-user-denied",
                                   "output_iova": output, "output_page_pa": pages[OUTPUTVA]})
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
        result["output_view_hex"] = actual[offset:offset + 32].hex()
        check("real-sqe-programs-the-compute-registers",
              all(read(reg) == value for reg, value in configuration().items()))
        check("inputs-tables-and-shadow-remain-byte-exact",
              all(rig.read(pa, PAGE) == data for pa, data in watched.items()))
        check("no-unknown-register-or-raster-cache-shortcut",
              all(counters[key] == 0 for key in
                  ("unknown-reads", "unknown-writes", "raster-draws", "cache-events")))
        expected = bytearray([0xA5] * (2 * PAGE))
        # Independent zero-extended results; only each group's first value
        # receives ADD. High-bit halves must remain unsigned after COV.
        wanted = bytes.fromhex(
            "3512000000800000ffff0000ab000000ffff000010000000ff7f000001800000")
        result["committed_output_bytes"] = (32 if mode == "readonly-inputs" else
                                            16 if mode == "payload-unmapped-prefix" else 0)
        if mode == "readonly-inputs":
            expected[offset:offset + 32] = wanted
            check("half-loads-are-zero-extended-transformed-and-stored-with-all-guards",
                  actual == expected)
            check("two-real-workgroups-complete-with-only-successful-payload-read-counts",
                  counters["sp-dispatches"] == 1 and counters["sp-invocations"] == 2 and
                  counters["sp-instructions"] == 30 and counters["sp-global-bytes-read"] == 16 and
                  counters["sp-global-bytes-written"] == 32)
            check("success-has-no-dma-or-sp-fault", counters["sp-faults"] == 0 and
                  counters["dma-faults"] == 0 and fault["fsr"] == 0x400)
            check("real-event-sequence-finishes-at-empty-waitin",
                  counters["firmware-pc"] == wait_pc and result["rbbm_busy"] == 0 and
                  read(0x806) == 0 and prop("ring-words") == 0)
            check("compute-does-not-invent-an-interrupt",
                  result["cp_interrupt"] == 0 and result["rbbm_interrupt"] == 0)
        else:
            prior = 16 if mode == "payload-unmapped-prefix" else 0
            if prior:
                expected[offset:offset + 16] = wanted[:16]
            check("read-fault-preserves-earlier-workgroup-output-and-all-other-bytes",
                  actual == expected, earlier_committed_output_bytes=prior)
            check("failed-read-does-not-complete-or-count-a-partial-load",
                  counters["sp-dispatches"] == 0 and counters["sp-invocations"] == 0 and
                  counters["sp-instructions"] == (17 if prior else 2) and
                  counters["sp-global-bytes-read"] == (8 if prior else 0) and
                  counters["sp-global-bytes-written"] == prior)
            far = (DESCRIPTORVA + DESCRIPTOR_INDEX * 64 if mode == "descriptor-unmapped"
                   else INPUTVA + PAGE if prior else INPUTVA + PAGE - 12)
            check("real-smmu-descriptor-or-payload-read-fault",
                  fault["fsr"] == (0x408 if mode == "payload-user-denied" else 0x402) and
                  fault["far"] == far and not (fault["fsynr0"] & (1 << 4)) and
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
            check("stopped-read-fault-does-not-replay-earlier-output",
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
    report = {"schema": "tb371fc-adreno-ldib-u16-owned-v1", "passed": False, "cases": [],
              "source_and_elf_retained": False, "oem_firmware_used": False,
              "host_gpu_used": False, "physical_gpu_qualified": False,
              "linux_gpu_boot_qualified": False, "pm4_compute_handler_qualified": False,
              "cpu_irq_delivery_observed": False, "qtest_write_bus_return_observed": False,
              "physical_buffer_read_atomicity_qualified": False,
              "robust_out_of_range_behavior_qualified": False,
              "exact_read_prefix_observed": False}
    sources = executable = payload_receipt = payload = None
    try:
        sources = source_snapshot(repo)
        require(len(sources["files"]) == 45, "selected source closure differs")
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
                      "last_failed_check": last_failure,
                      "case_outputs": [{"name": row["name"], "passed": row["passed"],
                                        "committed_output_bytes": row.get("committed_output_bytes"),
                                        "output_view_hex": row.get("output_view_hex"),
                                        "counters": row.get("counters"), "smmu_fault": row.get("smmu_fault")}
                                       for row in report["cases"]]}, sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
