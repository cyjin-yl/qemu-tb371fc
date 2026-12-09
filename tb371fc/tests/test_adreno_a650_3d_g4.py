#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""End-to-end QEMU test for opt-in Adreno 650 3D Pipeline Slice G4.

Drives real qemu-system-aarch64 with real GPU SMMU CB2 3-level page tables
and an authored AFUC SQE program (zero OEM firmware), verifying:
  Gate 1: Default profile (adreno-3d-g4=off) rejects RB_MRT_FLAG_BUFFER[0]
          registers (0x8903..0x8905) and UBWC/TILE6_3 draws.
  Gate 2: Opt-in adreno-3d-g4=on executes Pass 1 rendering into a 64x16
          TILE6_3 + UBWC v3 RGBA8 render target pre-cleared with 0xff/0xfe
          fast-clear blocks, verifying partial-write 256B block materialization,
          exact macrotile pixel offsets, untouched fast-clear preservation, and
          QOM telemetry (raster-ubwc-blocks-written, raster-ubwc-fast-clears).
  Gate 3: Opt-in adreno-3d-g4=on executes Pass 2 binding the exact UBWC
          TILE6_3 surface + flag buffer produced by Gate 2 as an A6XX_TEX_CONST
          texture and sampling it via IR3 cat5 SAM into a linear RGBA8 target,
          verifying materialized 0x00, fast-clear 0xff, and fast-clear 0xfe
          decode plus QOM telemetry (raster-ubwc-blocks-read, raster-ubwc-fast-clears).
  Gate 4: File migration rejects G4 off/on mismatches in both directions and
          accepts matching off/off and on/on profiles.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
import time
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_adreno_a650_3d_g1 import (
    CODEVA, COLOR_VA, END, FS_VA, GPU, MEMORY, RINGVA, SHADOWVA, SMMU, TABLES,
    VERTEX_VA, VS_VA, afuc_draw_program, f32_u32, pack_ir3,
)
from test_adreno_a650_3d_g3 import TEX_CONST_VA, TEX_SAMP_VA, enc_cat5
from test_eud_reference import EudRig
from test_geni_migration import wait_migration
from test_ufs_scm_reference import CODE, MAILBOX, prepare
from test_ufs_sm8250 import connect, sha

if not __debug__:
    raise SystemExit("Assertions are required; do not use Python -O.")

SCHEMA = "tb371fc-adreno-a650-3d-g4-v1"
EXPECTED_CHECKS = 7

UBWC_DATA_VA = COLOR_VA        # 0x600040000 (4096B = 64x16 RGBA8 TILE6_3)
UBWC_FLAG_VA = 0x600050000     # 1024B flag buffer (pitch=64B)
OUT_COLOR_VA = 0x600060000     # 512B linear RGBA8 pass-2 output


def mov_f32_imm(dst: int, val: float) -> int:
    return 0x2044400000000000 | ((dst & 0xFF) << 32) | f32_u32(val)


class AdrenoG4Rig(EudRig):
    """EudRig variant supporting machine-level adreno-3d-g4=on|off."""

    def __init__(self, qemu: Path, directory: Path, payload: Path, *, g4: bool,
                 incoming: bool = False, lower_slices: bool = False):
        self.d = directory
        self.irq, self.events, self.connections = {}, [], []
        self.crypto_slot, self.dun, self.call_count = None, 0, 0
        self.log = (directory / "qemu.stderr").open("wb")
        machine = "tb371fc,eud-reference=off" + (",adreno-3d-g4=on" if g4 else "")
        if lower_slices:
            machine += ",adreno-3d-g1=on,adreno-3d-g2=on,adreno-3d-g3=on"
        self.cmd = [
            str(qemu), "-M", machine, "-accel", "tcg,thread=single",
            "-m", "128M", "-smp", "8", "-S", "-display", "none",
            "-serial", "null", "-monitor", "none",
            "-qtest", f"unix:{directory}/qtest,server=on,wait=off",
            "-qtest-log", "/dev/null",
            "-qmp", f"unix:{directory}/qmp,server=on,wait=off",
            "-device", f"loader,file={payload},addr={CODE:#x},"
                       "cpu-num=0,force-raw=on",
            "-d", "in_asm,unimp,guest_errors", "-D", str(directory / "tcg.log"),
        ]
        if incoming:
            self.cmd += ["-incoming", "defer"]
        self.p = subprocess.Popen(self.cmd, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=self.log)
        try:
            q = connect(directory / "qtest", self.p)
            self.connections.append(q)
            self.q = q.makefile("rwb", buffering=0)
            m = connect(directory / "qmp", self.p)
            self.connections.append(m)
            self.m = m.makefile("rwb", buffering=0)
            assert "QMP" in json.loads(self.m.readline())
            self.monitor("qmp_capabilities")
            assert not self.monitor("query-status")["running"]
            if not incoming:
                self.write(MAILBOX, bytes(160))
        except BaseException:
            self.close()
            raise


def run_pass1_render_ubwc(qemu: Path, out: Path, *, g4: bool) -> dict:
    out.mkdir(parents=True, exist_ok=False)
    payload, _ = prepare(out)
    vm = out / "vm"
    vm.mkdir()
    r = AdrenoG4Rig(qemu, vm, payload, g4=g4)

    def prop(name: str):
        return r.monitor("qom-get", {"path": "/machine/adreno-a650",
                                     "property": name})

    def regw(reg: int, val: int) -> None:
        r.w(GPU + reg * 4, val)

    def regr(reg: int) -> int:
        return r.r(GPU + reg * 4)

    try:
        r.command("irq_intercept_out /machine/adreno-a650 sysbus-irq")
        values = r.smc([0x42000C1B, 4, 0xFFFF0002, 0xFFFFFFFF,
                        0xFFFFFFFF, 0xFFFFFFFF, 0, 0])
        assert values[0] == 0, values

        pages: dict[int, int] = {}
        perms: dict[int, int] = {}

        def map_range(va: int, size: int, perm: int) -> None:
            for page in range(va & ~0xFFF, (va + size + 0xFFF) & ~0xFFF, 0x1000):
                if page in pages:
                    assert perms[page] == perm
                    continue
                pa = MEMORY + len(pages) * 0x1000
                assert pa < 0x88000000
                pages[page] = pa
                perms[page] = perm
                r.write(pa, bytes(0x1000))

        def write_va(va: int, data: bytes) -> None:
            off = 0
            while off < len(data):
                addr = va + off
                within = addr & 0xFFF
                chunk = min(0x1000 - within, len(data) - off)
                r.write(pages[addr & ~0xFFF] + within, data[off:off + chunk])
                off += chunk

        def read_va(va: int, size: int) -> bytes:
            buf = bytearray()
            while len(buf) < size:
                addr = va + len(buf)
                within = addr & 0xFFF
                chunk = min(0x1000 - within, size - len(buf))
                buf.extend(r.read(pages[addr & ~0xFFF] + within, chunk))
            return bytes(buf)

        vs_bytes = pack_ir3([END])
        fs_bytes = pack_ir3([
            mov_f32_imm(0, 240.0 / 255.0),
            mov_f32_imm(1, 32.0 / 255.0),
            mov_f32_imm(2, 16.0 / 255.0),
            mov_f32_imm(3, 1.0),
            END,
        ])
        x0, x1 = (2.0 - 32.0) / 32.0, (20.0 - 32.0) / 32.0
        y0, y1 = (1.0 - 8.0) / 8.0, (3.0 - 8.0) / 8.0
        vtx_bytes = struct.pack(
            "<16f",
            x0, y0, 0.0, 1.0,
            x1, y0, 0.0, 1.0,
            x0, y1, 0.0, 1.0,
            x1, y1, 0.0, 1.0,
        )
        init_flags = bytearray([0xFF] * 1024)
        init_flags[0 * 64 + 1] = 0xFE
        init_flags[3 * 64 + 3] = 0xFE

        map_range(CODEVA, 0x8000, 0x743)
        map_range(RINGVA, 0x8000, 0x743)
        map_range(SHADOWVA, 0x1000, 0x743)
        map_range(VS_VA, 0x1000, 0x7C3)
        map_range(FS_VA, 0x1000, 0x7C3)
        map_range(VERTEX_VA, 0x1000, 0x7C3)
        map_range(UBWC_DATA_VA, 0x1000, 0x743)
        map_range(UBWC_FLAG_VA, 0x1000, 0x743)

        write_va(VS_VA, vs_bytes)
        write_va(FS_VA, fs_bytes)
        write_va(VERTEX_VA, vtx_bytes)
        write_va(UBWC_DATA_VA, bytes([0xAA]) * 4096)
        write_va(UBWC_FLAG_VA, bytes(init_flags))
        write_va(CODEVA, afuc_draw_program(0x4086, 1, 4))

        tables = {(): (TABLES, bytearray(0x1000))}
        for page, pa in sorted(pages.items()):
            idx = ((page >> 30) & 511, (page >> 21) & 511, (page >> 12) & 511)
            for depth in range(2):
                key = idx[:depth + 1]
                if key not in tables:
                    child = TABLES + len(tables) * 0x1000
                    tables[key] = (child, bytearray(0x1000))
                    struct.pack_into("<Q", tables[idx[:depth]][1],
                                     idx[depth] * 8, child | 3)
            struct.pack_into("<Q", tables[idx[:2]][1], idx[2] * 8,
                             pa | perms[page])
        for pa, data in tables.values():
            r.write(pa, data)

        cb = SMMU + 0xA000
        r.w(SMMU + 0x1008, 1 << 16)
        r.w(SMMU + 0x1808, 1)
        r.w(cb + 0x10, 5 | (7 << 15))
        r.w(cb + 0x30, 25 | (1 << 8) | (1 << 10) | (3 << 12))
        r.write(cb + 0x20, struct.pack("<Q", TABLES))
        r.w(cb + 0x38, 0xFF)
        r.w(cb, 1 | 2 | (1 << 5) | (1 << 6))
        r.w(SMMU + 0x800, 0x80000000)
        r.w(SMMU + 0xC00, 2)
        r.w(SMMU, 0x200436)

        regs = [
            (0x8000, 0xC0), (0x8005, 0),
            (0x80A1, 0xC00000), (0x8800, 0xC00000),
            (0x8801, 0x00010000),  # FLAG_MRTS = bit 0
            (0x80A3, 4), (0x8803, 4), (0xB301, 4),
            (0x8809, 0),
            (0x880C, 1), (0x880D, 15), (0x8820, 0x780),
            (0x8822, 0x330), (0x8823, 4), (0x8824, 64),
            (0x8825, UBWC_DATA_VA & 0xFFFFFFFF), (0x8826, UBWC_DATA_VA >> 32),
            (0x8903, UBWC_FLAG_VA & 0xFFFFFFFF), (0x8904, UBWC_FLAG_VA >> 32),
            (0x8905, 1 | (8 << 11)),
            (0x8865, 0xFFFF0000),
            (0x9101, 0xFFFF00), (0x9311, 0xFFFF00),
            (0x9104, 0xFFFF), (0x9314, 0xFFFF), (0x9108, 3),
            (0x9301, 0xFF0004), (0x9304, 0xFF00FF00), (0x9306, 1),
            (0x9981, 3), (0x9B01, 4),
            (0xA000, 0x0101), (0xA001, 0xFCFCFCFC), (0xA009, 3),
            (0xA010, VERTEX_VA & 0xFFFFFFFF), (0xA011, VERTEX_VA >> 32),
            (0xA012, 256), (0xA013, 16),
            (0xA090, 0xC8200000), (0xA091, 1), (0xA0D0, 15),
            (0xA800, 0x100100), (0xA802, 1), (0xA803, 0x0F00), (0xA813, 0),
            (0xA81C, VS_VA & 0xFFFFFFFF), (0xA81D, VS_VA >> 32),
            (0xA823, 0x100), (0xA824, 1),
            (0xA980, 0x81000400),
            (0xA983, FS_VA & 0xFFFFFFFF), (0xA984, FS_VA >> 32),
            (0xA989, 0x100), (0xA98B, 15), (0xA98C, 0xFCFCFC00),
            (0xA98D, 1), (0xA98E, 0), (0xA996, 0x30),
            (0xAB04, 0x100), (0xAB05, 1),
            (0xB800, 0x100), (0xBB10, 0x100), (0xB980, 0),
            (0xB983, 0xFCFCFCFC), (0xB984, 0xFCFCFCFC),
            (0xB985, 0xFCFCFCFC), (0xB986, 0xFCFC),
            (0x80B1, 0x000F003F), (0x80D1, 0x000F003F), (0x80F1, 0x000F003F),
        ]
        for reg, val in regs:
            regw(reg, val)
        for i, v in enumerate((32.0, 32.0, 8.0, 8.0, 0.0, 1.0)):
            regw(0x8010 + i, f32_u32(v))

        for reg, val in (
            (0x800, RINGVA), (0x801, 0), (0x802, 0x20C),
            (0x804, SHADOWVA), (0x805, 0), (0x844, 0x6E),
            (0x830, CODEVA), (0x831, 0), (0x38, 1 << 9),
            (0x807, 0), (0x808, 1),
        ):
            regw(reg, val)

        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            r.step(1_000_000)
            if regr(0x823) or prop("raster-draws") >= 1 or prop("raster-faults") >= 1:
                break
        else:
            raise TimeoutError("SQE Pass 1 draw did not finish")
        r.step(1_000_000)

        return {
            "ubwc_data": read_va(UBWC_DATA_VA, 4096),
            "ubwc_flag": read_va(UBWC_FLAG_VA, 1024),
            "counters": {
                k: prop(k) for k in (
                    "raster-draws", "raster-fragments", "raster-color-bytes",
                    "raster-faults", "dma-faults",
                    "raster-ubwc-blocks-written", "raster-ubwc-blocks-read",
                    "raster-ubwc-fast-clears", "unknown-writes",
                )
            },
        }
    finally:
        r.close()


def run_pass2_sample_ubwc(qemu: Path, out: Path,
                          ubwc_data: bytes, ubwc_flag: bytes) -> dict:
    out.mkdir(parents=True, exist_ok=False)
    payload, _ = prepare(out)
    vm = out / "vm"
    vm.mkdir()
    r = AdrenoG4Rig(qemu, vm, payload, g4=True)

    def prop(name: str):
        return r.monitor("qom-get", {"path": "/machine/adreno-a650",
                                     "property": name})

    def regw(reg: int, val: int) -> None:
        r.w(GPU + reg * 4, val)

    def regr(reg: int) -> int:
        return r.r(GPU + reg * 4)

    try:
        r.command("irq_intercept_out /machine/adreno-a650 sysbus-irq")
        values = r.smc([0x42000C1B, 4, 0xFFFF0002, 0xFFFFFFFF,
                        0xFFFFFFFF, 0xFFFFFFFF, 0, 0])
        assert values[0] == 0, values

        pages: dict[int, int] = {}
        perms: dict[int, int] = {}

        def map_range(va: int, size: int, perm: int) -> None:
            for page in range(va & ~0xFFF, (va + size + 0xFFF) & ~0xFFF, 0x1000):
                if page in pages:
                    assert perms[page] == perm
                    continue
                pa = MEMORY + len(pages) * 0x1000
                assert pa < 0x88000000
                pages[page] = pa
                perms[page] = perm
                r.write(pa, bytes(0x1000))

        def write_va(va: int, data: bytes) -> None:
            off = 0
            while off < len(data):
                addr = va + off
                within = addr & 0xFFF
                chunk = min(0x1000 - within, len(data) - off)
                r.write(pages[addr & ~0xFFF] + within, data[off:off + chunk])
                off += chunk

        def read_va(va: int, size: int) -> bytes:
            buf = bytearray()
            while len(buf) < size:
                addr = va + len(buf)
                within = addr & 0xFFF
                chunk = min(0x1000 - within, size - len(buf))
                buf.extend(r.read(pages[addr & ~0xFFF] + within, chunk))
            return bytes(buf)

        vs_bytes = pack_ir3([END])
        bary_uv = (
            (2 << 61) | (57 << 53) | (1 << 52) | (1 << 47) | (1 << 43) | (1 << 40)
            | (4 << 32) | (0 << 16) | 0x2000
        )
        fs_bytes = pack_ir3([
            bary_uv,
            enc_cat5(3, 1, 0xF, 8, 0, 0, 4, 0, True),
            END,
        ])
        vtx_bytes = struct.pack(
            "<24f",
            -1.0, -1.0, 0.0, 1.0, 0.0, 0.0,
             1.0, -1.0, 0.0, 1.0, 1.0, 0.0,
            -1.0,  1.0, 0.0, 1.0, 0.0, 1.0,
             1.0,  1.0, 0.0, 1.0, 1.0, 1.0,
        )
        # 64B A6XX_TEX_CONST: 64x16 RGBA8 TILE6_3 + TILE_ALL + FLAG
        tex_const = bytearray(64)
        struct.pack_into("<I", tex_const, 0, 3 | (0x688 << 4) | (0x30 << 22))
        struct.pack_into("<I", tex_const, 4, 64 | (16 << 15))
        struct.pack_into("<I", tex_const, 8, (256 << 7) | (1 << 29))
        struct.pack_into("<I", tex_const, 12, (1 << 27) | (1 << 28))
        struct.pack_into("<I", tex_const, 16, UBWC_DATA_VA & 0xFFFFFFE0)
        struct.pack_into("<I", tex_const, 20, ((UBWC_DATA_VA >> 32) & 0x1FFFF) | (1 << 17))
        struct.pack_into("<I", tex_const, 28, UBWC_FLAG_VA & 0xFFFFFFE0)
        struct.pack_into("<I", tex_const, 32, (UBWC_FLAG_VA >> 32) & 0x1FFFF)
        struct.pack_into("<I", tex_const, 40, 1)  # flag_pitch = 64B
        tex_samp = struct.pack("<4I", (1 << 5) | (1 << 8), 0, 0, 0)

        map_range(CODEVA, 0x8000, 0x743)
        map_range(RINGVA, 0x8000, 0x743)
        map_range(SHADOWVA, 0x1000, 0x743)
        map_range(VS_VA, 0x1000, 0x7C3)
        map_range(FS_VA, 0x1000, 0x7C3)
        map_range(VERTEX_VA, 0x1000, 0x7C3)
        map_range(TEX_CONST_VA, 0x1000, 0x7C3)
        map_range(TEX_SAMP_VA, 0x1000, 0x7C3)
        map_range(UBWC_DATA_VA, 0x1000, 0x7C3)
        map_range(UBWC_FLAG_VA, 0x1000, 0x7C3)
        map_range(OUT_COLOR_VA, 0x1000, 0x743)

        write_va(VS_VA, vs_bytes)
        write_va(FS_VA, fs_bytes)
        write_va(VERTEX_VA, vtx_bytes)
        write_va(TEX_CONST_VA, bytes(tex_const))
        write_va(TEX_SAMP_VA, tex_samp)
        write_va(UBWC_DATA_VA, ubwc_data)
        write_va(UBWC_FLAG_VA, ubwc_flag)
        write_va(OUT_COLOR_VA, bytes([0x55]) * 512)
        write_va(CODEVA, afuc_draw_program(0x4086, 1, 4))

        tables = {(): (TABLES, bytearray(0x1000))}
        for page, pa in sorted(pages.items()):
            idx = ((page >> 30) & 511, (page >> 21) & 511, (page >> 12) & 511)
            for depth in range(2):
                key = idx[:depth + 1]
                if key not in tables:
                    child = TABLES + len(tables) * 0x1000
                    tables[key] = (child, bytearray(0x1000))
                    struct.pack_into("<Q", tables[idx[:depth]][1],
                                     idx[depth] * 8, child | 3)
            struct.pack_into("<Q", tables[idx[:2]][1], idx[2] * 8,
                             pa | perms[page])
        for pa, data in tables.values():
            r.write(pa, data)

        cb = SMMU + 0xA000
        r.w(SMMU + 0x1008, 1 << 16)
        r.w(SMMU + 0x1808, 1)
        r.w(cb + 0x10, 5 | (7 << 15))
        r.w(cb + 0x30, 25 | (1 << 8) | (1 << 10) | (3 << 12))
        r.write(cb + 0x20, struct.pack("<Q", TABLES))
        r.w(cb + 0x38, 0xFF)
        r.w(cb, 1 | 2 | (1 << 5) | (1 << 6))
        r.w(SMMU + 0x800, 0x80000000)
        r.w(SMMU + 0xC00, 2)
        r.w(SMMU, 0x200436)

        regs = [
            (0x8000, 0xC0), (0x8005, 1),
            (0x80A1, 0xC00000), (0x8800, 0xC00000),
            (0x80A3, 4), (0x8803, 4), (0xB301, 4),
            (0x8809, 0x401),
            (0x880C, 1), (0x880D, 15), (0x8820, 0x780),
            (0x8822, 0x30), (0x8823, 1), (0x8824, 8),
            (0x8825, OUT_COLOR_VA & 0xFFFFFFFF), (0x8826, OUT_COLOR_VA >> 32),
            (0x8865, 0xFFFF0000),
            (0x9101, 0xFFFF00), (0x9311, 0xFFFF00),
            (0x9104, 0xFFFF), (0x9314, 0xFFFF), (0x9108, 3),
            (0x9301, 0xFF0206), (0x9304, 0xFF01FF02), (0x9306, 1),
            (0x9981, 3), (0x9B01, 6),
            (0xA000, 0x0201), (0xA001, 0xFCFCFCFC), (0xA009, 3),
            (0xA010, VERTEX_VA & 0xFFFFFFFF), (0xA011, VERTEX_VA >> 32),
            (0xA012, 256), (0xA013, 24),
            (0xA090, 0xC8200000), (0xA091, 1), (0xA0D0, 15),
            (0xA092, 0xC6700200), (0xA093, 1), (0xA0D1, (4 << 4) | 3),
            (0xA800, 0x100200), (0xA802, 2),
            (0xA803, (0x0F00 << 16) | 0x0304), (0xA813, (2 << 8) | 0),
            (0xA81C, VS_VA & 0xFFFFFFFF), (0xA81D, VS_VA >> 32),
            (0xA823, 0x100), (0xA824, 1),
            (0xA980, 0x81100400),
            (0xA983, FS_VA & 0xFFFFFFFF), (0xA984, FS_VA >> 32),
            (0xA989, 0x100), (0xA98B, 15), (0xA98C, 0xFCFCFC00),
            (0xA98D, 1), (0xA98E, 8), (0xA996, 0x30), (0xA9A7, 1),
            (0xA9E0, TEX_SAMP_VA & 0xFFFFFFFF), (0xA9E1, TEX_SAMP_VA >> 32),
            (0xA9E4, TEX_CONST_VA & 0xFFFFFFFF), (0xA9E5, TEX_CONST_VA >> 32),
            (0xAB04, 0x100 | (1 << 9) | (1 << 17)), (0xAB05, 1),
            (0xB800, 0x100), (0xBB10, 0x100), (0xB980, 1),
            (0xB983, 0xFCFCFCFC), (0xB984, 0xFCFCFC00),
            (0xB985, 0xFCFCFCFC), (0xB986, 0xFCFC),
            (0x80B1, 0x00030003), (0x80D1, 0x00030003), (0x80F1, 0x00030003),
        ]
        for reg, val in regs:
            regw(reg, val)
        for i, v in enumerate((2.0, 2.0, 2.0, 2.0, 0.0, 1.0)):
            regw(0x8010 + i, f32_u32(v))

        for reg, val in (
            (0x800, RINGVA), (0x801, 0), (0x802, 0x20C),
            (0x804, SHADOWVA), (0x805, 0), (0x844, 0x6E),
            (0x830, CODEVA), (0x831, 0), (0x38, 1 << 9),
            (0x807, 0), (0x808, 1),
        ):
            regw(reg, val)

        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            r.step(1_000_000)
            if regr(0x823) or prop("raster-draws") >= 1 or prop("raster-faults") >= 1:
                break
        else:
            raise TimeoutError("SQE Pass 2 draw did not finish")
        r.step(1_000_000)

        return {
            "color": read_va(OUT_COLOR_VA, 512),
            "counters": {
                k: prop(k) for k in (
                    "raster-draws", "raster-fragments", "raster-color-bytes",
                    "raster-faults", "dma-faults", "raster-texture-samples",
                    "raster-ubwc-blocks-written", "raster-ubwc-blocks-read",
                    "raster-ubwc-fast-clears", "unknown-writes",
                )
            },
        }
    finally:
        r.close()


def run_migration(qemu: Path, out: Path, *, source_g4: bool,
                  target_g4: bool, expect_success: bool) -> dict:
    out.mkdir(parents=True, exist_ok=False)
    payload, _ = prepare(out)
    source_dir, target_dir = out / "source", out / "target"
    source_dir.mkdir()
    target_dir.mkdir()
    source = AdrenoG4Rig(qemu, source_dir, payload, g4=source_g4,
                         lower_slices=True)
    target = None
    try:
        stream = out / "migration.state"
        target = AdrenoG4Rig(qemu, target_dir, payload, g4=target_g4,
                             incoming=True, lower_slices=True)
        source.monitor("migrate", {"uri": "file:" + str(stream)})
        wait_migration(source)
        if expect_success:
            target.monitor("migrate-incoming", {"uri": "file:" + str(stream)})
            wait_migration(target)
            assert target.p.poll() is None
        else:
            try:
                target.monitor("migrate-incoming", {"uri": "file:" + str(stream)})
            except (AssertionError, ValueError, OSError) as error:
                try:
                    target.p.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    raise error from None
            try:
                target.p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                target.p.kill()
                target.p.wait()
                raise AssertionError("destination QEMU did not reject the profile mismatch")
            assert target.p.returncode == 1, (
                "destination QEMU exit status", target.p.returncode,
                target_dir / "qemu.stderr")
            stderr = (target_dir / "qemu.stderr").read_text(errors="replace")
            assert "adreno-a650: extended-3d-g4 profile mismatch on migration" in stderr, stderr
            assert "error while loading state" in stderr, stderr
        return {
            "source_g4": source_g4,
            "target_g4": target_g4,
            "expected_success": expect_success,
            "destination_returncode": target.p.returncode,
        }
    finally:
        source.close()
        assert source.p.returncode == 0, (
            "source QEMU did not exit cleanly", source.p.returncode,
            source_dir / "qemu.stderr")
        if target is not None:
            target.close()
            if expect_success:
                assert target.p.returncode == 0, (
                    "destination QEMU did not exit cleanly", target.p.returncode,
                    target_dir / "qemu.stderr")


def run_all(args, out: Path) -> dict:
    qemu_sha = sha(args.qemu)
    checks: list[dict] = []

    # Gate 1: Default profile rejects RB_MRT_FLAG_BUFFER[0] & UBWC draw
    res_off = run_pass1_render_ubwc(args.qemu, out / "default-off", g4=False)
    c1 = res_off["counters"]
    assert c1["unknown-writes"] >= 3 and c1["raster-draws"] == 0 and c1["raster-faults"] == 1, c1
    checks.append({
        "name": "default-profile-rejects-g4-ubwc-registers-and-tile6-3",
        "passed": True,
        "counters": c1,
    })

    # Gate 2: Opt-in adreno-3d-g4=on renders to 64x16 TILE6_3 + UBWC v3 RT
    res_p1 = run_pass1_render_ubwc(args.qemu, out / "g4-pass1-render-ubwc", g4=True)
    c2 = res_p1["counters"]
    assert c2["unknown-writes"] == 0 and c2["raster-faults"] == 0 and c2["dma-faults"] == 0, c2
    assert c2["raster-draws"] == 1 and c2["raster-fragments"] == 36, c2
    assert c2["raster-ubwc-blocks-written"] == 36 and c2["raster-ubwc-fast-clears"] == 2, c2

    ubwc_data = res_p1["ubwc_data"]
    ubwc_flag = res_p1["ubwc_flag"]
    assert ubwc_flag[0] == 0x00 and ubwc_flag[1] == 0x00
    assert ubwc_flag[2] == 0xFF and ubwc_flag[3 * 64 + 3] == 0xFE
    assert list(ubwc_data[0:4]) == [0, 0, 0, 0]
    # Mesa 25.1.9 TILE6_3: pixel (4,1) is interleaved to index 18;
    # logical block (1,0) is XOR-swizzled to physical block 7.
    assert list(ubwc_data[18 * 4:18 * 4 + 4]) == [240, 32, 16, 255]
    assert list(ubwc_data[7 * 256 + 6 * 4:7 * 256 + 6 * 4 + 4]) == [240, 32, 16, 255]
    assert list(ubwc_data[7 * 256 + 63 * 4:7 * 256 + 63 * 4 + 4]) == [255, 255, 255, 255]
    assert ubwc_data[10 * 256] == 0xAA
    checks.append({
        "name": "adreno-3d-g4-pass1-tile6-3-ubwc-fast-clear-materialization",
        "passed": True,
        "counters": c2,
        "ubwc_data_sha256": hashlib.sha256(ubwc_data).hexdigest(),
    })

    # Gate 3: Opt-in adreno-3d-g4=on samples Gate 2's UBWC TILE6_3 surface via cat5 SAM
    res_p2 = run_pass2_sample_ubwc(args.qemu, out / "g4-pass2-sample-ubwc",
                                   ubwc_data, ubwc_flag)
    c3 = res_p2["counters"]
    assert c3["unknown-writes"] == 0 and c3["raster-faults"] == 0 and c3["dma-faults"] == 0, c3
    assert c3["raster-draws"] == 1 and c3["raster-fragments"] == 16, c3
    assert c3["raster-texture-samples"] == 16 and c3["raster-ubwc-blocks-read"] == 16, c3
    assert c3["raster-ubwc-fast-clears"] == 14, c3

    color = res_p2["color"]
    px = lambda x, y: list(color[y * 64 + x * 4:y * 64 + x * 4 + 4])
    assert px(0, 0) == [240, 32, 16, 255], px(0, 0)
    assert px(1, 0) == [255, 255, 255, 255], px(1, 0)
    assert px(2, 0) == [0, 0, 0, 0], px(2, 0)
    assert px(3, 3) == [255, 255, 255, 255], px(3, 3)
    checks.append({
        "name": "adreno-3d-g4-pass2-sample-tile6-3-ubwc-texture-smmu",
        "passed": True,
        "counters": c3,
        "samples": {"0_0": px(0, 0), "1_0": px(1, 0), "2_0": px(2, 0), "3_3": px(3, 3)},
        "color_sha256": hashlib.sha256(color).hexdigest(),
    })

    checks.append({
        "name": "migration-g4-off-to-on-rejected",
        "passed": True,
        **run_migration(args.qemu, out / "migration-g4-off-to-on",
                        source_g4=False, target_g4=True,
                        expect_success=False),
    })
    checks.append({
        "name": "migration-g4-on-to-off-rejected",
        "passed": True,
        **run_migration(args.qemu, out / "migration-g4-on-to-off",
                        source_g4=True, target_g4=False,
                        expect_success=False),
    })
    checks.append({
        "name": "migration-g4-off-to-off-accepted",
        "passed": True,
        **run_migration(args.qemu, out / "migration-g4-off-to-off",
                        source_g4=False, target_g4=False,
                        expect_success=True),
    })
    checks.append({
        "name": "migration-g4-on-to-on-accepted",
        "passed": True,
        **run_migration(args.qemu, out / "migration-g4-on-to-on",
                        source_g4=True, target_g4=True,
                        expect_success=True),
    })

    assert sha(args.qemu) == qemu_sha
    assert len(checks) == EXPECTED_CHECKS
    return {
        "schema": SCHEMA,
        "passed": True,
        "check_count": len(checks),
        "checks": checks,
        "qemu_sha256": qemu_sha,
        "binary_unchanged": True,
        "oem_firmware_used": False,
        "host_gpu_acceleration_claimed": False,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--qemu", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    args.qemu = args.qemu.resolve(strict=True)
    args.out.mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()
    try:
        res = run_all(args, args.out)
    except BaseException as exc:
        res = {
            "schema": SCHEMA,
            "passed": False,
            "error": f"{type(exc).__name__}: {exc}",
            "traceback": traceback.format_exc(),
        }
        (args.out / "result.json").write_text(json.dumps(res, indent=2) + "\n")
        print(res["traceback"], file=sys.stderr)
        return 1
    res["elapsed_seconds"] = round(time.monotonic() - t0, 3)
    res["timestamp_utc"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    (args.out / "result.json").write_text(json.dumps(res, indent=2) + "\n")
    print(f"PASS {SCHEMA}: {res['check_count']}/{EXPECTED_CHECKS} checks in {res['elapsed_seconds']}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
