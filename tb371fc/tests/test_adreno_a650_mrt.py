#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Authored native SQE/IR3 -> three MRTs through actual SMMUv2 mappings.

The existing triangle's shaders and input palette are unchanged. Its fragment
export is routed to independent RGBA8, RGBA32F and RGBA32UI targets. This covers
device integration and access faults without requiring redistributed firmware.
The separate C joint-capture test runs the real driver's three export vectors.
"""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import struct

from test_adreno_a650_raster import run_case
from test_adreno_a650_raster_afuc import PROGRAM

ROOT = Path(__file__).resolve().parent
CANARY = 0xa5


def make_fixture(template, mode):
    fixture = copy.deepcopy(template)
    registers = dict(fixture["registers_dword"])
    registers.update({0x880c: 3, 0xa98d: 3, 0x880d: 0xfff, 0xa98b: 0xfff})
    regions = {r["name"]: r for r in fixture["regions"]}
    palette = bytes.fromhex(regions["palette"]["initial_hex"])
    assert len(palette) == 16
    pixels = fixture["expected"]["pixels"]
    first = pixels[0]
    first_offset = first["y"] * 192 + first["x"] * 16
    expected = {}
    bases = [0x600050000, 0x600060000]
    if mode == "cross-page":
        bases[0] += 0xff8 - first_offset
    for index, name in enumerate(("mrt_float", "mrt_uint"), 1):
        va = bases[index-1]
        rb = 0x8820 + index*8
        registers.update({
            rb: 0x7e0, rb+2: 0x82 if index == 1 else 0x83,
            rb+3: 3, rb+4: 24, rb+5: va & 0xffffffff, rb+6: va >> 32,
            0xa98e+index: registers[0xa98e],
            0xa996+index: 0x82 if index == 1 else 0x283,
        })
        initial = bytes([CANARY])*2048
        fixture["regions"].append({
            "name": name, "gpu_va_hex": hex(va), "size": len(initial),
            "required_permissions": "W", "initial_hex": initial.hex(),
            "initial_sha256": hashlib.sha256(initial).hexdigest(),
        })
        output = bytearray(initial)
        if mode == "readwrite":
            for pixel in pixels:
                at = pixel["y"]*192+pixel["x"]*16
                output[at:at+16] = palette
        elif index == 1:
            prefix = 16 if mode == "uint-readonly" else 8 if mode == "cross-page" else 0
            output[first_offset:first_offset+prefix] = palette[:prefix]
        expected[name] = output.hex()
    fixture["registers_dword"] = sorted(registers.items())
    fixture["extra_render_targets"] = expected
    fixture["expected"]["color_bytes_written"] *= 9
    if mode != "readwrite":
        target = 1 if mode == "uint-readonly" else 0
        prefix = 8 if mode == "cross-page" else 0
        address = bases[target]+first_offset+prefix
        fixture["page_permissions"] = {hex(address & ~0xfff): 0x7c3}
        primary = bytearray.fromhex(regions["render_target"]["initial_hex"])
        at = first["byte_offset"]
        primary[at:at+4] = bytes(first["rgba"])
        fixture["expected_mrt_fault"] = {
            "primary_hex": primary.hex(), "address": hex(address),
            "color_bytes": 20 if target else 4+prefix,
        }
    return fixture


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    qemu = args.qemu.resolve(strict=True)
    args.out.mkdir(parents=True, exist_ok=False)
    template = json.loads((ROOT/"fixtures/adreno-a650-triangle.json").read_text())
    program = struct.pack("<%dI" % len(PROGRAM), *PROGRAM)
    checks = []
    for mode in ("readwrite", "float-readonly", "uint-readonly", "cross-page"):
        fixture = make_fixture(template, mode)
        (args.out/(mode+"-fixture.json")).write_text(json.dumps(fixture,indent=2)+"\n")
        passed = run_case(qemu,None,fixture,args.out/mode,False,native_program=program)
        checks.append({"mode":mode,"passed":passed})
        if not passed:
            break
    report = {"passed":len(checks)==4 and all(c["passed"] for c in checks),
              "checks":checks,"qemu_sha256":hashlib.sha256(qemu.read_bytes()).hexdigest(),
              "scope":"authored native SQE/IR3, actual GPU MMIO/SMMU; no Android/secure-startup claim"}
    (args.out/"result.json").write_text(json.dumps(report,indent=2)+"\n")
    print(json.dumps(report),flush=True)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
