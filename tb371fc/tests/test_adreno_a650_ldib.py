#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Owned AFUC -> A650/SP LDIB.B through real R32 descriptors and SMMUv2.

The host supplies shader/data inputs, page tables and output guards. Actual
LDIB -> integer ADD -> STG produces results. No OEM input, host graphics or
new PM4 compute handler is used. Read prefixes have no fabricated byte count.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import struct
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_adreno_a650_local_atomic import source_snapshot as atomic_source_snapshot
from test_adreno_a650_ldl import (
    Afuc, EudRig, prepare, identity, require, snapshot,
    configuration as ldl_configuration, page_tables as ldl_page_tables,
    GPU, SMMU, TABLES, MEMORY, CODEVA, RINGVA, SHADOWVA, SHADERVA, OUTPUTVA,
    PAGE, GUARD,
)

REPORT_CAP = 128 * 1024
DESCRIPTORVA, INPUTVA, DESCRIPTOR_INDEX = 0x6789A0000, 0x789AB0000, 3
INPUT_WORDS = tuple(0x11223340 + i * 0x11 for i in range(8))
CASES = ("readonly-inputs", "descriptor-unmapped", "payload-user-denied",
         "payload-unmapped-prefix")
ALT_CAT3_CASES = ("alt-cat3-merged", "alt-cat3-split", "alt-cat3-half-denied")
ALT_CAT3_INPUT_WORDS = (0x89ABCDEF, 4, 0x005500AA, 0x13579BDF,
                       0x80000001, 31, 0x7FFFFFFE, 0x2468ACE0)
IMUL_CASES = ("imul-merged", "imul-split", "imul-sat-denied")
IMUL_INPUT_WORDS = (0x00010001, 0x00010001, 0x13579BDF, 0x2468ACE0,
                    0xFFFFFFFF, 0xFFFFFFFF, 0x89ABCDEF, 0x76543210)
SEL_B16_CASES = ("sel-b16-merged", "sel-b16-split", "sel-b16-sat-denied")
SEL_B16_INPUT_HALVES = (0x8000, 0x0001, 0x8001, 0x00AB,
                       0x7FFF, 0xFFFF, 0x1234, 0xFFFF)
EXTRA_SOURCES = (
    "tb371fc/tests/test_adreno_a650_ldib.py",
    "tb371fc/docs/adreno-a650-ldib.md",
    ".github/workflows/tb371fc-adreno-ldib.yml",
)


def source_snapshot(repo):
    # Retain the prior 38-source atomic closure, including its 35/25 subsets.
    base = atomic_source_snapshot(repo)
    extra = {name: snapshot(repo / name, 4 * 1024 * 1024)[1]
             for name in EXTRA_SOURCES}
    require(not set(extra).intersection(base["files"]), "duplicate source capture")
    return {**base, "files": {**base["files"], **extra}}


def shader(output):
    # Independent literal fields from Mesa 25.1.9 ir3-cat6.xml. Descriptor
    # index 3 is encoded in the instruction, not resolved by a test callback.
    words = (
        0x200CC004000000D4,  # mov.u32 r1.x,r53.x (group x)
        0x5610000420040004,  # mul.u24 r1.x,r1.x,4: DWORD coordinate
        0xC02606080461B100,  # ldib.b.untyped.1d.u32.4.imm r2.x,r1.x,3
        0x4210000820010008,  # add.u r2.x,r2.x,1
        0x204CC00C00000000 | (output & 0xFFFFFFFF),
        0x204CC00D00000000 | (output >> 32),
        0x200CC00E000000D4,  # mov.u32 r3.z,r53.x
        0x5610000E2010000E,  # mul.u24 r3.z,r3.z,16
        0x4210000C000E000C,  # add.u r3.x,r3.x,r3.z
        0xC0C6190004800010,  # stg.u32 g[r3.x],r2.x,4
        0x0300000000000000,  # end
    )
    require(0 <= output <= (1 << 39) - 32, "owned output VA exceeds its table")
    require(len(words) == 11, "authored control-flow length changed")
    return struct.pack("<16Q", *(words + (0,) * 5))


def alternate_cat3_shader(output, denied=False):
    # Independently authored fixed-ISA fields, not captured Mesa machine code.
    # LDIB supplies value/shift/other in full8/9/10; full16..20 hold the five
    # results. The pointer in full12/13 advances by five DWORDs per group.
    words = [
        0x200CC004000000D4,  # group x -> full4
        0x5610000420040004,  # full4 = group x * 4 DWORDs
        0xC02606080461B100,  # descriptor3 LDIB.u32.4 -> full8..11
        0x64040410000A2009,  # SHRM full16,full9,full8,full10
        0x64840411000A2009,  # SHLM full17,full9,full8,full10
        0x65040412000A2009,  # SHRG full18,full9,full8,full10
        0x65840413000A2009,  # SHLG full19,full9,full8,full10
        0x66040414000A2009,  # ANDG full20,full9,full8,full10
        0x204CC00C00000000 | (output & 0xFFFFFFFF),
        0x204CC00D00000000 | (output >> 32),
        0x200CC00E000000D4,  # group x -> full14
        0x5610000E2014000E,  # full14 = group x * 20 bytes
        0x4210000C000E000C,  # add group byte offset to full12
        0xC0C6190004800020,  # STG.u32.4 full16..19 at pointer + 0 bytes
        0xC0C6191001800028,  # STG.u32.1 full20 at pointer + 16 bytes
        0x0300000000000000,  # end
    ]
    if denied:
        words[3] ^= 0x0000040000000000  # FULL42=0: outside this family slice.
        require(words[3] == 0x64040010000A2009, "authored denial changed")
    require(0 <= output <= (1 << 39) - 40 and
            (output & 0xFFFFFFFF) <= 0xFFFFFFFF - 39,
            "owned alternate output VA exceeds its table or low address word")
    require(len(words) == 16, "authored alternate control-flow length changed")
    return struct.pack("<16Q", *words)


def integer_multiply_shader(output, denied=False):
    # Fixed-ISA words authored from the ordinary-GPR Mesa imul lowering.
    # Relocate the native 14-word SP fixture to descriptor3 and this output VA.
    words = [
        0x200CC004000000D4,  # group x -> full4
        0x5610000420040004,  # full4 = group x * 4 DWORDs
        0xC02606080461B100,  # descriptor3 LDIB.u32.4 -> full8..11
        0x4650001000090008,  # MULL.U full16,full8,full9
        0x6184801100100008,  # MADSH.M16 full17,full8,full9,full16
        0x6184001200110009,  # MADSH.M16 full18,full9,full8,full17
        0x200CC0130000000B,  # input full11 -> stored guard full19
        0x204CC00C00000000 | (output & 0xFFFFFFFF),
        0x204CC00D00000000 | (output >> 32),
        0x200CC00E000000D4,  # group x -> full14
        0x5610000E2010000E,  # full14 = group x * 16 bytes
        0x4210000C000E000C,
        0xC0C6190004800020,  # STG.u32.4 full16..19 through full12/13
        0x0300000000000000,  # end
    ]
    if denied:
        words[4] ^= 0x0000040000000000  # Normal cat3 SAT42, not alternate FULL.
        require(words[4] == 0x6184841100100008, "authored MADSH denial changed")
    require(0 <= output <= (1 << 39) - 32 and
            (output & 0xFFFFFFFF) <= 0xFFFFFFFF - 31,
            "owned multiply output VA exceeds its table or low address word")
    require(len(words) == 14, "authored multiply control-flow length changed")
    return struct.pack("<16Q", *(words + [0, 0]))


def half_select_shader(output, denied=False):
    # Independent fixed-ISA words, relocated from the native half-select fixture.
    # half32..37 are separate from full8..11 outputs and full12..14 pointer math.
    words = [
        0x200CC004000000D4,
        0x5610000420040004,  # group x * 4 halfword coordinates
        0xC02406200461B100,  # descriptor3 LDIB.U16.4 -> half32..35
        0x42A0002400210020,  # CMPS.S.lt half36,half32,half33
        0x6412002500230022,  # SEL.B16 half37,half34,half36,half35
        0x2008C00800000025,  # COV.U16U32 selected value -> full8
        0x2008C00900000024,  # condition -> full9, after writing adjacent half37
        0x2008C00A00000022,  # true arm -> full10
        0x2008C00B00000023,  # false arm -> full11
        0x204CC00C00000000 | (output & 0xFFFFFFFF),
        0x204CC00D00000000 | (output >> 32),
        0x200CC00E000000D4,
        0x5610000E2010000E,  # group x * 16 output bytes
        0x4210000C000E000C,
        0xC0C6190004800010,  # STG.U32 full8..11 through full12/13
        0x0300000000000000,
    ]
    if denied:
        words[4] ^= 0x0000040000000000  # Normal SEL.B16 SAT42.
        require(words[4] == 0x6412042500230022, "authored half-select denial changed")
    require(0 <= output <= (1 << 39) - 32 and
            (output & 0xFFFFFFFF) <= 0xFFFFFFFF - 31,
            "owned half-select output VA exceeds its table or low address word")
    require(len(words) == 16, "authored half-select control-flow length changed")
    return struct.pack("<16Q", *words)


def configuration(merged=True, half_allocation=False):
    result = ldl_configuration()
    result.update({0xA9BB: 0x104, 0xB990: 1, 0xB991: 2,
                   0xA9E8: DESCRIPTORVA & 0xFFFFFFFF | 3,
                   0xA9E9: DESCRIPTORVA >> 32})
    if not merged:
        result[0xA9B0] = 0x1020 if half_allocation else 0x1000
    return result


def program(merged=True, half_allocation=False):
    a = Afuc()
    a.emit(0x016DC093)

    def register(reg, value):
        a.imm(2, reg)
        a.control(0x24, 2)
        a.imm(2, value)
        a.control(0x25, 2)

    for reg, value in configuration(merged, half_allocation=half_allocation).items():
        register(reg, value)
    for reg, value in ((0xB9A1, SHADERVA & 0xFFFFFFFF),
                       (0xB9A2, SHADERVA >> 32), (0xB9A0, 0x760000)):
        register(reg, value)  # Actual indirect one-unit LOAD_STATE.
    for word in (
            0x8B1D00E7, 0x881F0003,  # PIPE_EVENT_CMD compute
            0x881DD600, 0x881F0000,  # CP_EVENT_START
            0x881DBB01, 0x881F0000,  # HLSQ_DISPATCH_CMD
            0x881D9841, 0x881F0000,  # PC_DISPATCH_CMD
            0x881DBB02, 0x881F0005,  # Only reached after successful dispatch
            0x881D9842, 0x881F0005,
            0x881DD601, 0x881F0000):
        a.emit(word)
    a.wait()
    words = a.finish()
    raw = struct.pack("<%dI" % len(words), *words)
    require(0 < len(raw) <= PAGE, "owned AFUC exceeds its mapped page")
    return raw, len(words) - 1


def mapped_inputs(rig, mode, input_words=INPUT_WORDS):
    # Reuse the real old 39-bit/4 KiB context and existing code/output mappings.
    # Only three additional pages and their required page-table leaves are added.
    pages, tables, cb = ldl_page_tables(rig, "success")
    added = (DESCRIPTORVA, INPUTVA, INPUTVA + PAGE)
    for va in added:
        pa = MEMORY + len(pages) * PAGE
        pages[va] = pa
        rig.write(pa, bytes([0xA6]) * PAGE)
        if ((mode == "descriptor-unmapped" and va == DESCRIPTORVA) or
                (mode == "payload-unmapped-prefix" and va == INPUTVA + PAGE)):
            continue
        indices = ((va >> 30) & 511, (va >> 21) & 511, (va >> 12) & 511)
        for depth in range(2):
            key = indices[:depth + 1]
            if key not in tables:
                tables[key] = (TABLES + len(tables) * PAGE, bytearray(PAGE))
                struct.pack_into("<Q", tables[indices[:depth]][1],
                                 indices[depth] * 8, tables[key][0] | 3)
        # 0x703 is present/AF=1/AP=0: privileged RW, user read denied.
        # It is not a write-only PTE. S2CR.PRIVCFG remains 0 and A650 DMA user=true.
        pte = 0x703 if mode == "payload-user-denied" and va == INPUTVA else 0x7C3
        struct.pack_into("<Q", tables[indices[:2]][1], indices[2] * 8, pa | pte)
    for pa, data in tables.values():
        rig.write(pa, data)

    base = INPUTVA + PAGE - 64
    descriptor = struct.pack("<16I", (0x4B << 22) | 0xA880, 8,
                             0x800A0010, 0, base & 0xFFFFFFFF, base >> 32,
                             *([0] * 10))
    # The view starts 40 bytes into its aligned base and spans the page boundary.
    rig.write(pages[DESCRIPTORVA] + DESCRIPTOR_INDEX * 64, descriptor)
    data = struct.pack("<8I", *input_words)
    rig.write(pages[INPUTVA] + PAGE - 24, data[:24])
    rig.write(pages[INPUTVA + PAGE], data[24:])
    return pages, tables, cb


def half_select_inputs(rig):
    # Reuse the established RO mappings and the U16 runner's finite view layout.
    # Complete all descriptor/payload writes before run_case captures watched.
    pages, tables, cb = mapped_inputs(rig, "readonly-inputs")
    base = INPUTVA + PAGE - 64
    descriptor = struct.pack("<16I", (0x4B << 22) | 0xA880, 4,
                             0x800D0010, 0, base & 0xFFFFFFFF, base >> 32,
                             *([0] * 10))
    rig.write(pages[DESCRIPTORVA] + DESCRIPTOR_INDEX * 64, descriptor)
    data = struct.pack("<8H", *SEL_B16_INPUT_HALVES)
    rig.write(pages[INPUTVA] + PAGE - 12, data[:12])
    rig.write(pages[INPUTVA + PAGE], data[12:])
    return pages, tables, cb


def run_case(qemu, out, payload, mode):
    alt = mode in ALT_CAT3_CASES
    imul = mode in IMUL_CASES
    sel_b16 = mode in SEL_B16_CASES
    merged = mode not in ("alt-cat3-split", "alt-cat3-half-denied",
                          "imul-split", "imul-sat-denied",
                          "sel-b16-split", "sel-b16-sat-denied")
    denied = mode in ("alt-cat3-half-denied", "imul-sat-denied", "sel-b16-sat-denied")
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
        # Keep the original four 60-second windows; new cases have 10 seconds.
        # The existing outer 300-second command includes preparation, launch,
        # close and retention too. Local checks do not interrupt blocking calls.
        deadline = time.monotonic() + (10 if alt or imul or sel_b16 else 60)

        def read(reg):
            require(time.monotonic() < deadline,
                    "case exceeded its 10-second boundary" if alt or imul or sel_b16
                    else "case exceeded its 60-second boundary")
            return rig.r(GPU + reg * 4)

        def write(reg, value):
            require(time.monotonic() < deadline,
                    "case exceeded its 10-second boundary" if alt or imul or sel_b16
                    else "case exceeded its 60-second boundary")
            rig.w(GPU + reg * 4, value)

        def prop(name):
            return rig.monitor("qom-get", {"path": "/machine/adreno-a650", "property": name})

        check("actual-device-uses-software-sp", prop("sp-backend") == "cpu")
        values = rig.smc([0x42000C1B, 4, 0xFFFF0002, 0xFFFFFFFF,
                          0xFFFFFFFF, 0xFFFFFFFF, 0, 0])
        check("actual-smc-binds-context-2", values[0] == 0 and values[5] == 1,
              current_el=values[4] >> 2)
        if sel_b16:
            pages, tables, cb = half_select_inputs(rig)
        elif imul:
            pages, tables, cb = mapped_inputs(rig, "readonly-inputs", IMUL_INPUT_WORDS)
        elif alt:
            pages, tables, cb = mapped_inputs(rig, "readonly-inputs", ALT_CAT3_INPUT_WORDS)
        else:
            pages, tables, cb = mapped_inputs(rig, mode)
        check("real-context-keeps-user-permissions-and-translation",
              rig.r(SMMU + 0xC00) == 2 and rig.r(SMMU + 0x800) == 0x80000000 and
              bool(rig.r(cb) & 1) and not (rig.r(SMMU) & 1) and
              rig.r(cb + 0x58) == 0x400)
        output, offset = OUTPUTVA + 64, 64
        if sel_b16:
            ir3, (afuc, wait_pc) = half_select_shader(output, denied), program(merged, half_allocation=True)
        elif imul:
            ir3, (afuc, wait_pc) = integer_multiply_shader(output, denied), program(merged)
        elif alt:
            ir3, (afuc, wait_pc) = alternate_cat3_shader(output, denied), program(merged)
        else:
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
                                   "data_iova": INPUTVA + PAGE - (12 if sel_b16 else 24),
                                   "data_page_pa": pages[INPUTVA],
                                   "data_next_page_pa": pages[INPUTVA + PAGE],
                                   "data_next_page_mapped": mode != "payload-unmapped-prefix",
                                   "data_first_page_user_readable": mode != "payload-user-denied",
                                   "output_iova": output, "output_page_pa": pages[OUTPUTVA]})
        if sel_b16:
            result["translation"].update(input_descriptor_element_bytes=4,
                                         input_component_bytes=2,
                                         input_descriptor_start_texels=13,
                                         input_view_bytes=16)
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
        if alt:
            result["output_view_hex"] = actual[offset:offset + 40].hex()
            result["sp_register_control"] = read(0xA9B0)
        elif imul or sel_b16:
            result.update(output_view_hex=actual[offset:offset + 32].hex(),
                          sp_register_control=read(0xA9B0),
                          authored_wait_pc=wait_pc,
                          ring_read_pointer=read(0x806), ring_words=prop("ring-words"))
        check("real-sqe-programs-the-compute-registers",
              all(read(reg) == value for reg, value in
                   configuration(merged, half_allocation=sel_b16).items()))
        check("inputs-tables-and-shadow-remain-byte-exact",
              all(rig.read(pa, PAGE) == data for pa, data in watched.items()))
        check("no-unknown-register-or-raster-cache-shortcut",
              all(counters[key] == 0 for key in
                  ("unknown-reads", "unknown-writes", "raster-draws", "cache-events")))
        expected = bytearray([0xA5] * (2 * PAGE))
        values = (0x11223341, 0x11223351, 0x11223362, 0x11223373,
                  0x11223385, 0x11223395, 0x112233A6, 0x112233B7)
        if alt:
            if not denied:
                # Independent little-endian reference, in SHRM/SHLM/SHRG/SHLG/ANDG
                # order for each group. Check the complete two-page output too.
                expected[offset:offset + 40] = bytes.fromhex(
                    "8a001000a0001400febcdf08fadefd9aae005500"
                    "0000000000000000ffffff7ffeffffffffffff7f")
                check("all-five-bitwise-results-and-both-output-page-guards",
                      actual == expected)
                check("two-real-workgroups-execute-five-triops-and-two-stores",
                      counters["sp-dispatches"] == 1 and counters["sp-invocations"] == 2 and
                      counters["sp-instructions"] == 32 and
                      counters["sp-global-bytes-read"] == 32 and
                      counters["sp-global-bytes-written"] == 40)
                check("alternate-success-has-no-dma-or-sp-fault",
                      counters["sp-faults"] == 0 and counters["dma-faults"] == 0 and
                      fault == {"fsr": 0x400, "far": 0, "fsynr0": 0})
                check("alternate-event-sequence-finishes-at-empty-waitin",
                      counters["firmware-pc"] == wait_pc and result["rbbm_busy"] == 0 and
                      read(0x806) == 0 and prop("ring-words") == 0)
                check("alternate-compute-does-not-invent-an-interrupt",
                      result["cp_interrupt"] == 0 and result["rbbm_interrupt"] == 0)
            else:
                check("half-triop-denial-preserves-both-output-page-guards",
                      actual == expected)
                check("denial-keeps-three-prior-instructions-and-one-complete-load",
                      counters["sp-dispatches"] == 0 and counters["sp-invocations"] == 0 and
                      counters["sp-instructions"] == 3 and
                      counters["sp-global-bytes-read"] == 16 and
                      counters["sp-global-bytes-written"] == 0)
                check("alternate-denial-has-sp-fault-with-no-dma-fault",
                      counters["sp-faults"] == 1 and counters["dma-faults"] == 0 and
                      fault == {"fsr": 0x400, "far": 0, "fsynr0": 0})
                check("alternate-denial-raises-only-error-status-and-no-success-event",
                      result["cp_interrupt"] == 0x6 and result["rbbm_interrupt"] == (1 << 9) and
                      result["rbbm_busy"] != 0 and counters["firmware-pc"] != wait_pc)
                before = (counters, fault, actual)
                rig.step(1000000)
                after_counters = {name: prop(name) for name in counters}
                after_fault = {"fsr": rig.r(cb + 0x58),
                               "far": struct.unpack("<Q", rig.read(cb + 0x60, 8))[0],
                               "fsynr0": rig.r(cb + 0x68)}
                after_output = rig.read(pages[OUTPUTVA], PAGE) + rig.read(pages[OUTPUTVA + PAGE], PAGE)
                check("stopped-alternate-denial-does-not-replay-or-create-output",
                      (after_counters, after_fault, after_output) == before)
            require(time.monotonic() < deadline, "alternate case exceeded its 10-second window")
        elif imul:
            if not denied:
                # Independent little-endian L(a,b), H(a,b,L), product and guard
                # for each group.
                expected[offset:offset + 32] = bytes.fromhex(
                    "010000000100010001000200e0ac6824"
                    "0100feff0100ffff0100000010325476")
                check("all-multiply-intermediates-products-and-output-page-guards",
                      actual == expected)
                check("two-real-workgroups-execute-multiply-lowering-and-stores",
                      counters["sp-dispatches"] == 1 and counters["sp-invocations"] == 2 and
                      counters["sp-instructions"] == 28 and
                      counters["sp-global-bytes-read"] == 32 and
                      counters["sp-global-bytes-written"] == 32)
                check("multiply-success-has-no-dma-or-sp-fault",
                      counters["sp-faults"] == 0 and counters["dma-faults"] == 0 and
                      fault == {"fsr": 0x400, "far": 0, "fsynr0": 0})
                check("multiply-event-sequence-finishes-at-empty-waitin",
                      counters["firmware-pc"] == wait_pc and result["rbbm_busy"] == 0 and
                      result["ring_read_pointer"] == 0 and result["ring_words"] == 0)
                check("multiply-compute-does-not-invent-an-interrupt",
                      result["cp_interrupt"] == 0 and result["rbbm_interrupt"] == 0)
            else:
                check("saturated-madsh-denial-preserves-both-output-page-guards",
                      actual == expected)
                check("denial-keeps-four-prior-instructions-and-one-complete-load",
                      counters["sp-dispatches"] == 0 and counters["sp-invocations"] == 0 and
                      counters["sp-instructions"] == 4 and
                      counters["sp-global-bytes-read"] == 16 and
                      counters["sp-global-bytes-written"] == 0)
                check("multiply-denial-has-sp-fault-with-no-dma-fault",
                      counters["sp-faults"] == 1 and counters["dma-faults"] == 0 and
                      fault == {"fsr": 0x400, "far": 0, "fsynr0": 0})
                check("multiply-denial-raises-only-error-status-and-no-success-event",
                      result["cp_interrupt"] == 0x6 and result["rbbm_interrupt"] == (1 << 9) and
                      result["rbbm_busy"] != 0 and counters["firmware-pc"] != wait_pc)
                before = (counters, fault, actual)
                rig.step(1000000)
                after_counters = {name: prop(name) for name in counters}
                after_fault = {"fsr": rig.r(cb + 0x58),
                               "far": struct.unpack("<Q", rig.read(cb + 0x60, 8))[0],
                               "fsynr0": rig.r(cb + 0x68)}
                after_output = rig.read(pages[OUTPUTVA], PAGE) + rig.read(pages[OUTPUTVA + PAGE], PAGE)
                result["no_replay"] = {"counters": after_counters, "smmu_fault": after_fault,
                                       "output": identity(after_output)}
                check("stopped-multiply-denial-does-not-replay-or-create-output",
                      (after_counters, after_fault, after_output) == before)
            require(time.monotonic() < deadline, "multiply case exceeded its 10-second window")
        elif sel_b16:
            if not denied:
                # Independent selected/condition/true-arm/false-arm U32 output.
                expected[offset:offset + 32] = bytes.fromhex(
                    "018000000100000001800000ab000000"
                    "ffff00000000000034120000ffff0000")
                check("all-half-select-results-and-output-page-guards",
                      actual == expected)
                check("two-real-workgroups-execute-half-compare-select-and-stores",
                      counters["sp-dispatches"] == 1 and counters["sp-invocations"] == 2 and
                      counters["sp-instructions"] == 32 and
                      counters["sp-global-bytes-read"] == 16 and
                      counters["sp-global-bytes-written"] == 32)
                check("half-select-success-has-no-dma-or-sp-fault",
                      counters["sp-faults"] == 0 and counters["dma-faults"] == 0 and
                      fault == {"fsr": 0x400, "far": 0, "fsynr0": 0})
                check("half-select-event-sequence-finishes-at-empty-waitin",
                      counters["firmware-pc"] == wait_pc and result["rbbm_busy"] == 0 and
                      result["ring_read_pointer"] == 0 and result["ring_words"] == 0)
                check("half-select-compute-does-not-invent-an-interrupt",
                      result["cp_interrupt"] == 0 and result["rbbm_interrupt"] == 0)
            else:
                check("saturated-half-select-denial-preserves-output-page-guards",
                      actual == expected)
                check("denial-keeps-four-prior-instructions-and-one-halfword-load",
                      counters["sp-dispatches"] == 0 and counters["sp-invocations"] == 0 and
                      counters["sp-instructions"] == 4 and
                      counters["sp-global-bytes-read"] == 8 and
                      counters["sp-global-bytes-written"] == 0)
                check("half-select-denial-has-sp-fault-with-no-dma-fault",
                      counters["sp-faults"] == 1 and counters["dma-faults"] == 0 and
                      fault == {"fsr": 0x400, "far": 0, "fsynr0": 0})
                check("half-select-denial-raises-only-error-status-and-no-success-event",
                      result["cp_interrupt"] == 0x6 and result["rbbm_interrupt"] == (1 << 9) and
                      result["rbbm_busy"] != 0 and counters["firmware-pc"] != wait_pc)
                before = (counters, fault, actual)
                rig.step(1000000)
                after_counters = {name: prop(name) for name in counters}
                after_fault = {"fsr": rig.r(cb + 0x58),
                               "far": struct.unpack("<Q", rig.read(cb + 0x60, 8))[0],
                               "fsynr0": rig.r(cb + 0x68)}
                after_output = rig.read(pages[OUTPUTVA], PAGE) + rig.read(pages[OUTPUTVA + PAGE], PAGE)
                result["no_replay"] = {"counters": after_counters, "smmu_fault": after_fault,
                                       "output": identity(after_output)}
                check("stopped-half-select-denial-does-not-replay-or-create-output",
                      (after_counters, after_fault, after_output) == before)
            require(time.monotonic() < deadline, "half-select case exceeded its 10-second window")
        elif mode == "readonly-inputs":
            struct.pack_into("<8I", expected, offset, *values)
            check("readonly-r32-inputs-are-loaded-transformed-and-stored", actual == expected)
            check("two-real-workgroups-complete-with-only-successful-payload-read-counts",
                  counters["sp-dispatches"] == 1 and counters["sp-invocations"] == 2 and
                  counters["sp-instructions"] == 22 and counters["sp-global-bytes-read"] == 32 and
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
                struct.pack_into("<4I", expected, offset, *values[:4])
            check("read-fault-preserves-earlier-workgroup-output-and-all-other-bytes",
                  actual == expected, earlier_committed_output_bytes=prior)
            check("failed-read-does-not-complete-or-count-a-partial-load",
                  counters["sp-dispatches"] == 0 and counters["sp-invocations"] == 0 and
                  counters["sp-instructions"] == (13 if prior else 2) and
                  counters["sp-global-bytes-read"] == prior and
                  counters["sp-global-bytes-written"] == prior)
            far = (DESCRIPTORVA + DESCRIPTOR_INDEX * 64 if mode == "descriptor-unmapped"
                   else INPUTVA + PAGE if prior else INPUTVA + PAGE - 24)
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
    report = {"schema": "tb371fc-adreno-ldib-owned-v1", "passed": False, "cases": [],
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
        raw, executable = snapshot(qemu, 256 * 1024 * 1024)
        require(raw[:6] == b"\x7fELF\x02\x01", "QEMU is not the complete host ELF")
        payload, compile_receipt = prepare(out)
        _, payload_receipt = snapshot(payload, 8192)
        report.update(sources=sources, qemu=executable, owned_mailbox=payload_receipt,
                      compile=compile_receipt)
        for mode in CASES + ALT_CAT3_CASES + IMUL_CASES + SEL_B16_CASES:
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
