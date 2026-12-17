#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Owned signed low-byte COV through real software A650/SP execution.

The host supplies high-byte garbage, descriptors and output guards. A real
halfword load, signed COV chain and DWORD store produce each result in both
register banks. The unsigned pair remains denied. No host GPU or OEM input.
The added canonical-immediate case has no source-half footprint and no
payload load; the prior descriptor and input pages remain guarded.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import struct
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_adreno_a650_ldib_u16 import (
    source_snapshot as ldib_u16_source_snapshot,
    mapped_inputs as ldib_u16_mapped_inputs,
)
from test_adreno_a650_ldib import (
    Afuc, EudRig, prepare, identity, require, snapshot,
    configuration as ldib_configuration,
    GPU, SMMU, CODEVA, RINGVA, SHADOWVA, SHADERVA, OUTPUTVA,
    PAGE, GUARD, DESCRIPTORVA, DESCRIPTOR_INDEX, INPUTVA,
)

REPORT_CAP = 128 * 1024
INPUT_HALVES = (0xA500, 0xFF7F, 0x0080, 0xFFFF, 0xAB01, 0xCDFE, 0x0180, 0x8001)
CASES = ("merged-signed", "unmerged-signed", "unsigned-pair-denied",
         "canonical-immediate-split")
EXTRA_SOURCES = (
    "tb371fc/tests/test_adreno_a650_cov_u8_signed.py",
    "tb371fc/docs/adreno-a650-cov-u8-signed.md",
)


def source_snapshot(repo):
    base = ldib_u16_source_snapshot(repo)
    require(len(base["files"]) == 45, "prior U16 LDIB source closure differs")
    extra = {name: snapshot(repo / name, 4 * 1024 * 1024)[1]
             for name in EXTRA_SOURCES}
    require(not set(extra).intersection(base["files"]), "duplicate source capture")
    return {**base, "files": {**base["files"], **extra}}


def configuration(mode):
    require(mode in CASES, "unknown owned case")
    result = ldib_configuration()
    require(result[0xA9B0] == 0x80001000, "prior merged register control differs")
    # The real SP decodes full_vec4 at bits 7..12 and half_vec4 at 1..6.
    # 0x1020 therefore supplies 128 full and 64 separate half GPRs.
    if mode == "unmerged-signed":
        result[0xA9B0] = 0x1020
    elif mode == "canonical-immediate-split":
        result[0xA9B0] = 0x1000  # 128 full GPRs and no source-half footprint
    return result


def program(mode):
    # Keep the established literal SQE register stream. Select the bank
    # through its actual SP register before LOAD_STATE and dispatch.
    a = Afuc()
    a.emit(0x016DC093)

    def register(reg, value):
        a.imm(2, reg)
        a.control(0x24, 2)
        a.imm(2, value)
        a.control(0x25, 2)

    for reg, value in configuration(mode).items():
        register(reg, value)
    for reg, value in ((0xB9A1, SHADERVA & 0xFFFFFFFF),
                       (0xB9A2, SHADERVA >> 32), (0xB9A0, 0x760000)):
        register(reg, value)
    for word in (
            0x8B1D00E7, 0x881F0003,
            0x881DD600, 0x881F0000,
            0x881DBB01, 0x881F0000,
            0x881D9841, 0x881F0000,
            0x881DBB02, 0x881F0005,
            0x881D9842, 0x881F0005,
            0x881DD601, 0x881F0000):
        a.emit(word)
    a.wait()
    words = a.finish()
    raw = struct.pack("<%dI" % len(words), *words)
    require(0 < len(raw) <= PAGE, "owned AFUC exceeds its mapped page")
    return raw, len(words) - 1


def shader(output, mode):
    # XML-derived literals, not claimed upstream disassembly. Half32..35
    # occupy full16/17 when merged; scratch half48/49 occupy full24.
    # Full4 coordinate, full8..11 results and full12/13 output do not alias.
    require(mode in CASES, "unknown owned case")
    if mode == "canonical-immediate-split":
        # No LDIB or source GPR: all four values are instruction literals.
        words = (
            0x2059400800000000,  # cov.u8s32 full8,0
            0x205940090000007F,  # cov.u8s32 full9,127
            0x2059400A00000080,  # cov.u8s32 full10,128 -> -128
            0x2059400B000000FF,  # cov.u8s32 full11,255 -> -1
            0x204CC00C00000000 | (output & 0xFFFFFFFF),
            0x204CC00D00000000 | (output >> 32),
            0x200CC00E000000D4,  # group x
            0x5610000E2010000E,  # group * 16 bytes
            0x4210000C000E000C,
            0xC0C6190004800010,  # existing stg.u32.4
            0x0300000000000000,
        )
        require(0 <= output <= (1 << 39) - 32, "owned output VA exceeds its table")
        require(len(words) == 11, "canonical immediate control-flow length changed")
        return struct.pack("<16Q", *(words + (0,) * 5))
    words = [
        0x200CC004000000D4,  # group x -> full4
        0x5610000420040004,  # halfword coordinate = group * 4
        0xC02406200461B100,  # ldib.u16.4 half32,full4,descriptor3
        0x2019003000000020,  # cov.u8s16 half48,half32
        0x2011400800000030,  # old cov.s16s32 full8,half48
        0x2019003100000021,  # cov.u8s16 half49,half33
        0x2011400900000031,  # old cov.s16s32 full9,half49
        0x2019400A00000022,  # cov.u8s32 full10,half34
        0x2019400B00000023,  # cov.u8s32 full11,half35
        0x204CC00C00000000 | (output & 0xFFFFFFFF),
        0x204CC00D00000000 | (output >> 32),
        0x200CC00E000000D4,
        0x5610000E2010000E,  # output byte displacement = group * 16
        0x4210000C000E000C,
        0xC0C6190004800010,  # stg.u32.4 through full12/13
        0x0300000000000000,
    ]
    if mode == "unsigned-pair-denied":
        words[3] = (words[3] & ~(7 << 46)) | (2 << 46)  # U8 -> U16
        require(words[3] == 0x2018803000000020, "unsigned denial literal differs")
    require(0 <= output <= (1 << 39) - 32, "owned output VA exceeds its table")
    require(len(words) == 16, "authored control-flow length changed")
    return struct.pack("<16Q", *words)


def mapped_inputs(rig):
    pages, tables, cb = ldib_u16_mapped_inputs(rig, "readonly-inputs")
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
        pages, tables, cb = mapped_inputs(rig)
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
        ir3, (afuc, wait_pc) = shader(output, mode), program(mode)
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
                                   "descriptor_page_mapped": True,
                                   "data_iova": INPUTVA + PAGE - 12,
                                   "input_descriptor_element_bytes": 4,
                                   "input_descriptor_start_texels": 13,
                                   "input_view_bytes": 16,
                                   "data_page_pa": pages[INPUTVA],
                                   "data_next_page_pa": pages[INPUTVA + PAGE],
                                   "data_next_page_mapped": True,
                                   "data_first_page_user_readable": True,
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
        result["sp_register_control"] = read(0xA9B0)
        check("real-sqe-programs-the-compute-registers-and-selected-bank",
              all(read(reg) == value for reg, value in configuration(mode).items()),
              full_register_count_expected=128,
              half_register_count_expected=(0 if mode == "canonical-immediate-split" else
                                            64 if mode == "unmerged-signed" else 192),
              sp_register_control=result["sp_register_control"])
        check("inputs-tables-and-shadow-remain-byte-exact",
              all(rig.read(pa, PAGE) == data for pa, data in watched.items()))
        check("no-unknown-register-or-raster-cache-shortcut",
              all(counters[key] == 0 for key in
                  ("unknown-reads", "unknown-writes", "raster-draws", "cache-events")))
        expected = bytearray([0xA5] * (2 * PAGE))
        # Independent signed-low-byte values. High bits of each loaded
        # halfword are intentionally inconsistent with bit 7 in several inputs.
        wanted = bytes.fromhex(
            "000000007f00000080ffffffffffffff01000000feffffff80ffffff01000000")
        denied = mode == "unsigned-pair-denied"
        result["committed_output_bytes"] = 0 if denied else 32
        if mode == "canonical-immediate-split":
            # These literal results cannot depend on the retained LDIB input.
            immediate_wanted = bytes.fromhex(
                "000000007f00000080ffffffffffffff000000007f00000080ffffffffffffff")
            expected[offset:offset + 32] = immediate_wanted
            check("canonical-immediates-produce-signed-dwords-with-all-guards",
                  actual == expected)
            check("zero-half-footprint-completes-literal-only-work-with-no-payload-read",
                  counters["sp-dispatches"] == 1 and counters["sp-invocations"] == 2 and
                  counters["sp-instructions"] == 22 and counters["sp-global-bytes-read"] == 0 and
                  counters["sp-global-bytes-written"] == 32 and
                  result["sp_register_control"] == 0x1000)
            check("immediate-success-has-no-dma-or-sp-fault",
                  counters["sp-faults"] == 0 and counters["dma-faults"] == 0 and
                  fault["fsr"] == 0x400)
            check("literal-event-sequence-finishes-at-empty-waitin",
                  counters["firmware-pc"] == wait_pc and result["rbbm_busy"] == 0 and
                  read(0x806) == 0 and prop("ring-words") == 0)
            check("literal-compute-does-not-invent-an-interrupt",
                  result["cp_interrupt"] == 0 and result["rbbm_interrupt"] == 0)
        elif not denied:
            expected[offset:offset + 32] = wanted
            check("signed-low-byte-conversions-ignore-high-byte-and-keep-all-guards",
                  actual == expected)
            check("two-real-workgroups-execute-the-six-cov-chain-and-stores",
                  counters["sp-dispatches"] == 1 and counters["sp-invocations"] == 2 and
                  counters["sp-instructions"] == 32 and counters["sp-global-bytes-read"] == 16 and
                  counters["sp-global-bytes-written"] == 32)
            check("success-has-no-dma-or-sp-fault", counters["sp-faults"] == 0 and
                  counters["dma-faults"] == 0 and fault["fsr"] == 0x400)
            check("real-event-sequence-finishes-at-empty-waitin",
                  counters["firmware-pc"] == wait_pc and result["rbbm_busy"] == 0 and
                  read(0x806) == 0 and prop("ring-words") == 0)
            check("compute-does-not-invent-an-interrupt",
                  result["cp_interrupt"] == 0 and result["rbbm_interrupt"] == 0)
        else:
            check("unsigned-pair-is-still-denied-before-any-output",
                  actual == expected)
            check("unsupported-cov-keeps-only-three-prior-instructions-and-one-load",
                  counters["sp-dispatches"] == 0 and counters["sp-invocations"] == 0 and
                  counters["sp-instructions"] == 3 and counters["sp-global-bytes-read"] == 8 and
                  counters["sp-global-bytes-written"] == 0)
            check("encoding-denial-has-sp-fault-with-no-dma-fault",
                  counters["sp-faults"] == 1 and counters["dma-faults"] == 0 and
                  fault == {"fsr": 0x400, "far": 0, "fsynr0": 0})
            check("denied-dispatch-raises-only-error-status-and-no-success-event",
                  result["cp_interrupt"] == ((1 << 2) | (1 << 1)) and
                  result["rbbm_interrupt"] == (1 << 9) and result["rbbm_busy"] != 0 and
                  counters["firmware-pc"] != wait_pc)
            before = (counters, fault, actual)
            rig.step(1000000)
            after_counters = {name: prop(name) for name in counters}
            after_fault = {"fsr": rig.r(cb + 0x58),
                           "far": struct.unpack("<Q", rig.read(cb + 0x60, 8))[0],
                           "fsynr0": rig.r(cb + 0x68)}
            after_output = rig.read(pages[OUTPUTVA], PAGE) + rig.read(pages[OUTPUTVA + PAGE], PAGE)
            check("stopped-encoding-denial-does-not-replay-or-create-output",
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
    report = {"schema": "tb371fc-adreno-cov-u8-signed-owned-v1", "passed": False, "cases": [],
              "source_and_elf_retained": False, "oem_firmware_used": False,
              "host_gpu_used": False, "physical_gpu_qualified": False,
              "linux_gpu_boot_qualified": False, "pm4_compute_handler_qualified": False,
              "cpu_irq_delivery_observed": False, "qtest_write_bus_return_observed": False,
              "physical_signed_conversion_qualified": False,
              "unsigned_u8_conversion_qualified": False,
              "byte_global_load_qualified": False,
              "exact_read_prefix_observed": False}
    sources = executable = payload_receipt = payload = None
    try:
        sources = source_snapshot(repo)
        require(len(sources["files"]) == 47, "selected source closure differs")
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
                                        "sp_register_control": row.get("sp_register_control"),
                                        "cp_interrupt": row.get("cp_interrupt"),
                                        "rbbm_interrupt": row.get("rbbm_interrupt"),
                                        "rbbm_busy": row.get("rbbm_busy"),
                                        "output_view_hex": row.get("output_view_hex"),
                                        "counters": row.get("counters"), "smmu_fault": row.get("smmu_fault")}
                                       for row in report["cases"]]}, sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
