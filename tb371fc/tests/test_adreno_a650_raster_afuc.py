#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Authored native AFUC program -> A650 VS/FS -> SMMU color writes.

This exercises the actual SQE instruction interpreter, ordinary GPU register
queue writes, ordered EVENT/HLSQ/PC submission, native IR3, and render-target
DMA. It contains no original firmware and does not test CP_DRAW_INDX_OFFSET
or secure firmware startup. The original-handler regression remains separate.
This is a CPU instruction model, not Android display or host GPU acceleration.
"""
import argparse
from pathlib import Path
import json
import struct
import sys

from test_adreno_a650_raster import run_case

# Assembled by upstream Mesa 25.1.9 afuc-asm, then checked by afuc-disasm.
# The first word is an A650 version-bearing NOP, not an authentication token.
PROGRAM = (
    0x016dc093,  # [016dc093]
    0x881d9e0b,  # mov $addr, 0x9e0b
    0x881f4084,  # mov $data, 0x4084
    0x881f0001,  # mov $data, 0x1
    0x881f0003,  # mov $data, 0x3
    0x8b1d00e7,  # mov $addr, 0xe7 << 24
    0x881f0002,  # mov $data, 0x2
    0x881dd600,  # mov $addr, 0xd600
    0x881f0000,  # mov $data, 0x0
    0x881d9880,  # mov $addr, 0x9880
    0x881f0080,  # mov $data, 0x80
    0x881dbb00,  # mov $addr, 0xbb00
    0x881f0000,  # mov $data, 0x0
    0x881d9840,  # mov $addr, 0x9840
    0x881f0000,  # mov $data, 0x0
    0x881dbb02,  # mov $addr, 0xbb02
    0x881f0005,  # mov $data, 0x5
    0x881d9842,  # mov $addr, 0x9842
    0x881f0005,  # mov $data, 0x5
    0x881d9880,  # mov $addr, 0x9880
    0x881f0a00,  # mov $data, 0xa00
    0x881dd601,  # mov $addr, 0xd601
    0x881f0000,  # mov $data, 0x0
    0xd8000000,  # waitin
    0x981f0806,  # mov $01, $data
)


def band_fixture(mode):
    fixture = json.loads((Path(__file__).parent / "fixtures" /
                          "adreno-a650-triangle.json").read_text())
    regions = {region["name"]: region for region in fixture["regions"]}
    # Move the page boundary to row 20. Rows 36..63 remain mapped.
    target = regions["render_target"]
    va = int(target["gpu_va_hex"], 16) + 0xc00
    image = bytearray([0xa5]) * (64 * 256)
    target.update(gpu_va_hex=hex(va), size=len(image), initial_hex=image.hex())
    regs = dict(fixture["registers_dword"])
    for reg in (0x80b1, 0x80d1, 0x80f1):
        regs[reg] = 0x003f003f
    for reg in range(0x8010, 0x8014):
        regs[reg] = 0x42000000  # 32.0
    regs.update({0x8823: 4, 0x8824: 256, 0x8825: va & 0xffffffff})
    fixture["registers_dword"] = list(regs.items())
    regions["vertices"]["initial_hex"] = struct.pack(
        "<12f", -1, -1, 0, 1, 1, -1, 0, 1, -1, 1, 0, 1).hex()
    pixels = 0
    for y in range(20 if mode == "hole" else 64):
        for x in range(63 - y):
            offset = y * 256 + x * 4
            if mode != "mmio-write" or y >= 4:
                image[offset:offset + 4] = (bytes(4) if mode == "mmio-read"
                                            else bytes((255, 64, 0, 255)))
            pixels += 1
    if mode != "hole":
        if mode == "mmio-read":
            fixture["mmio_page"] = int(regions["palette"]["gpu_va_hex"], 16)
        elif mode == "mmio-write":
            fixture["mmio_page"] = va & ~0xfff
        fixture["expected"].update(full_render_target_hex=image.hex(),
                                   fragments_completed=pixels,
                                   ir3_instructions=6 + pixels * 6,
                                   color_bytes_written=pixels * 4)
    else:
        assert pixels == 1070
        fixture["unmapped_page"] = va + 20 * 256
        fixture["fault_prefix"] = {"image": image, "pixels": pixels}
    return fixture


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--fixture", type=Path,
                        default=Path(__file__).parent / "fixtures" /
                        "adreno-a650-triangle.json")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--mode", choices=("both", "readwrite", "readonly"),
                        default="both")
    args = parser.parse_args()
    qemu = args.qemu.resolve(strict=True)
    fixture = json.loads(args.fixture.read_text())
    args.out.mkdir(parents=True, exist_ok=False)
    code = struct.pack("<%dI" % len(PROGRAM), *PROGRAM)
    modes = ("readwrite", "readonly") if args.mode == "both" else (args.mode,)
    for mode in modes:
        if not run_case(qemu, None, fixture, args.out / mode,
                        mode == "readonly", native_program=code):
            return 1
    if args.mode == "both":
        for mode in ("ram", "hole", "mmio-read", "mmio-write"):
            if not run_case(qemu, None, band_fixture(mode), args.out / ("band-" + mode),
                            False, native_program=code):
                return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
