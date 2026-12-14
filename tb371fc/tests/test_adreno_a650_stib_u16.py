#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Owned LDIB.U32 -> ADD -> COV.U32U16 -> STIB.U16 on software A650.

Only inputs, page tables, descriptors and guards are authored by the host.
The existing SQE/SP path produces output and real SMMUv2 write faults.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import struct
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_adreno_a650_ldib import (
    EudRig, prepare, identity, require, snapshot,
    source_snapshot as ldib_source_snapshot, configuration, program,
    mapped_inputs as ldib_mapped_inputs,
    GPU, SMMU, CODEVA, RINGVA, SHADOWVA, SHADERVA, OUTPUTVA,
    PAGE, GUARD, DESCRIPTORVA, DESCRIPTOR_INDEX, INPUTVA,
)

REPORT_CAP = 128 * 1024
OUTPUT_DESCRIPTOR_INDEX = 4
OUTPUT_OFFSET = PAGE - 12
CASES = ("r16-buffer", "r32-buffer", "output-readonly", "output-unmapped-prefix")
EXTRA_SOURCES = (
    "tb371fc/tests/test_adreno_a650_stib_u16.py",
    "tb371fc/docs/adreno-a650-stib-u16.md",
)


def source_snapshot(repo):
    base = ldib_source_snapshot(repo)
    require(len(base["files"]) == 41, "prior LDIB source closure differs")
    extra = {name: snapshot(repo / name, 4 * 1024 * 1024)[1]
             for name in EXTRA_SOURCES}
    require(not set(extra).intersection(base["files"]), "duplicate source capture")
    return {**base, "files": {**base["files"], **extra}}


def shader():
    # Fixed XML fields, independent of the interpreter. Full4 remains the
    # coordinate; full8..11 remain the loaded values. Half24..27 occupy
    # full12/full13 in the existing merged bank and cannot overwrite either.
    words = (
        0x200CC004000000D4,  # mov.u32 r1.x,r53.x (group x)
        0x5610000420040004,  # mul.u24 r1.x,r1.x,4
        0xC02606080461B100,  # ldib.b.untyped.1d.u32.4 r2.x,r1.x,3
        0x4210000820010008,  # add.u r2.x,r2.x,1: first component only
        0x200C801800000008,  # cov.u32u16 hr6.x,r2.x
        0x200C801900000009,  # cov.u32u16 hr6.y,r2.y
        0x200C801A0000000A,  # cov.u32u16 hr6.z,r2.z
        0x200C801B0000000B,  # cov.u32u16 hr6.w,r2.w
        0xC024081804677100,  # stib.b.untyped.1d.u16.4 hr6.x,r1.x,4
        0x0300000000000000,  # end
    )
    require(len(words) == 10, "authored control-flow length changed")
    return struct.pack("<16Q", *(words + (0,) * 6))


def mapped_inputs(rig, mode):
    require(mode in CASES, "unknown owned case")
    # The old input cohort maps descriptor3 and two read-only input pages.
    # Output PTE changes happen before the first GPU descriptor/shader access.
    pages, tables, cb = ldib_mapped_inputs(rig, "readonly-inputs")
    if mode in ("output-readonly", "output-unmapped-prefix"):
        va = OUTPUTVA if mode == "output-readonly" else OUTPUTVA + PAGE
        indices = ((va >> 30) & 511, (va >> 21) & 511, (va >> 12) & 511)
        table_pa, raw = tables[indices[:2]]
        # AP=3 is user read-only. There is no invented write-only ARM PTE.
        value = pages[va] | 0x7C3 if mode == "output-readonly" else 0
        struct.pack_into("<Q", raw, indices[2] * 8, value)
        rig.write(table_pa, raw)
    base = OUTPUTVA + PAGE - 64
    is_r32 = mode == "r32-buffer"
    descriptor = struct.pack(
        "<16I", ((0x4B if is_r32 else 0x18) << 22) | 0xA880,
        4 if is_r32 else 8, 0x80000010 | ((13 if is_r32 else 26) << 16),
        0, base & 0xFFFFFFFF, base >> 32, *([0] * 10))
    rig.write(pages[DESCRIPTORVA] + OUTPUT_DESCRIPTOR_INDEX * 64, descriptor)
    return pages, tables, cb


def run_case(qemu, out, payload, mode):
    out.mkdir()
    result = {"name": mode, "passed": False, "checks": [], "poll_count": 0,
              "qtest_write_bus_return_observed": False,
              "cpu_irq_delivery_observed": False,
              "physical_halfword_atomicity_qualified": False,
              "write_only_page_table_used": False}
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
              bool(rig.r(cb) & 1) and not (rig.r(SMMU) & 1) and rig.r(cb + 0x58) == 0x400)
        actual_descriptor = struct.unpack(
            "<16I", rig.read(pages[DESCRIPTORVA] + OUTPUT_DESCRIPTOR_INDEX * 64, 64))
        descriptor_bytes = 4 if mode == "r32-buffer" else 2
        descriptor_start = (actual_descriptor[2] >> 16) & 63
        descriptor_base = actual_descriptor[4] | (actual_descriptor[5] << 32)
        check("descriptor-texels-and-instruction-halfwords-have-distinct-units",
              actual_descriptor[0] == (((0x4B if mode == "r32-buffer" else 0x18) << 22) | 0xA880) and
              descriptor_start == (13 if mode == "r32-buffer" else 26) and
              descriptor_base + descriptor_start * descriptor_bytes == OUTPUTVA + OUTPUT_OFFSET and
              actual_descriptor[1] * descriptor_bytes == 16,
              descriptor_element_bytes=descriptor_bytes, instruction_component_bytes=2,
              start_texels=descriptor_start, output_view_bytes=16)
        ir3, (afuc, wait_pc) = shader(), program()
        rig.write(pages[SHADERVA], ir3)
        rig.write(pages[CODEVA], afuc)
        rig.write(pages[SHADOWVA], struct.pack("<4I", GUARD, GUARD, GUARD, GUARD))
        watched = {pa: rig.read(pa, PAGE) for va, pa in pages.items()
                   if va not in (OUTPUTVA, OUTPUTVA + PAGE)}
        watched.update({pa: rig.read(pa, PAGE) for pa, _ in tables.values()})
        result.update(
            authored_ir3=identity(ir3), authored_afuc=identity(afuc),
            translation={"context_bank": 2, "address_bits": 39,
                         "shader_iova": SHADERVA, "shader_pa": pages[SHADERVA],
                         "input_descriptor_iova": DESCRIPTORVA + DESCRIPTOR_INDEX * 64,
                         "output_descriptor_iova": DESCRIPTORVA + OUTPUT_DESCRIPTOR_INDEX * 64,
                         "descriptor_page_pa": pages[DESCRIPTORVA],
                         "input_iova": INPUTVA + PAGE - 24,
                         "output_iova": OUTPUTVA + OUTPUT_OFFSET,
                         "output_page_pa": pages[OUTPUTVA],
                         "output_next_page_pa": pages[OUTPUTVA + PAGE],
                         "output_first_page_writable": mode != "output-readonly",
                         "output_next_page_mapped": mode != "output-unmapped-prefix",
                         "output_descriptor_element_bytes": descriptor_bytes,
                         "output_descriptor_start_texels": descriptor_start})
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
        result["output_view_hex"] = actual[OUTPUT_OFFSET:OUTPUT_OFFSET + 16].hex()
        check("real-sqe-programs-the-compute-registers",
              all(read(reg) == value for reg, value in configuration().items()))
        check("inputs-tables-and-shadow-remain-byte-exact",
              all(rig.read(pa, PAGE) == data for pa, data in watched.items()))
        check("no-unknown-register-or-raster-cache-shortcut",
              all(counters[key] == 0 for key in
                  ("unknown-reads", "unknown-writes", "raster-draws", "cache-events")))
        # Independent expected values: only components 0 and 4 receive ADD.
        # The other six preserve their low halves while COV removes high 0x1122.
        wanted = b"\x41\x33\x51\x33\x62\x33\x73\x33\x85\x33\x95\x33\xa6\x33\xb7\x33"
        expected = bytearray([0xA5] * (2 * PAGE))
        success = mode in ("r16-buffer", "r32-buffer")
        committed = 16 if success else 12 if mode == "output-unmapped-prefix" else 0
        expected[OUTPUT_OFFSET:OUTPUT_OFFSET + committed] = wanted[:committed]
        result["committed_output_bytes"] = committed
        if success:
            check("loaded-values-are-transformed-narrowed-and-stored-with-full-guards",
                  actual == expected)
            check("two-real-workgroups-use-two-byte-store-components",
                  counters["sp-dispatches"] == 1 and counters["sp-invocations"] == 2 and
                  counters["sp-instructions"] == 20 and counters["sp-global-bytes-read"] == 32 and
                  counters["sp-global-bytes-written"] == 16)
            check("success-has-no-dma-or-sp-fault", counters["sp-faults"] == 0 and
                  counters["dma-faults"] == 0 and fault["fsr"] == 0x400)
            check("real-event-sequence-finishes-at-empty-waitin",
                  counters["firmware-pc"] == wait_pc and result["rbbm_busy"] == 0 and
                  read(0x806) == 0 and prop("ring-words") == 0)
            check("compute-does-not-invent-an-interrupt",
                  result["cp_interrupt"] == 0 and result["rbbm_interrupt"] == 0)
        else:
            prefix = mode == "output-unmapped-prefix"
            check("failed-store-keeps-exact-byte-prefix-and-all-other-guards",
                  actual == expected, committed_output_bytes=committed,
                  earlier_store_bytes=8 if prefix else 0,
                  faulting_store_prefix_bytes=4 if prefix else 0)
            check("failed-dispatch-keeps-executed-loads-and-does-not-complete",
                  counters["sp-dispatches"] == 0 and counters["sp-invocations"] == 0 and
                  counters["sp-instructions"] == (18 if prefix else 8) and
                  counters["sp-global-bytes-read"] == (32 if prefix else 16) and
                  counters["sp-global-bytes-written"] == committed)
            check("real-smmu-stib-write-fault",
                  fault["fsr"] == (0x402 if prefix else 0x408) and
                  fault["far"] == (OUTPUTVA + PAGE if prefix else OUTPUTVA + OUTPUT_OFFSET) and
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
            check("stopped-write-fault-does-not-replay-either-store",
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
    report = {"schema": "tb371fc-adreno-stib-u16-owned-v1", "passed": False, "cases": [],
              "source_and_elf_retained": False, "oem_firmware_used": False,
              "host_gpu_used": False, "physical_gpu_qualified": False,
              "linux_gpu_boot_qualified": False, "pm4_compute_handler_qualified": False,
              "cpu_irq_delivery_observed": False, "qtest_write_bus_return_observed": False,
              "physical_halfword_atomicity_qualified": False,
              "robust_out_of_range_behavior_qualified": False,
              "write_only_page_table_used": False}
    sources = executable = payload_receipt = payload = None
    try:
        sources = source_snapshot(repo)
        require(len(sources["files"]) == 43, "selected source closure differs")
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
