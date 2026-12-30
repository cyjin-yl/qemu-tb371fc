#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""End-to-end QEMU test for opt-in Adreno 650 3D Pipeline Slice G5.

Drives real qemu-system-aarch64 with real GPU SMMU CB2 3-level page tables
and an authored AFUC SQE program (zero OEM firmware), verifying:
  Gate 1: Default profile with G1..G4 enabled reaches fragment instruction 2
          and rejects cat0 KILL with the exact fault PC/opcode, without
          modifying color or depth.
  Gate 2: Opt-in adreno-3d-g5=on executes an integrated G5 fragment shader
          combining IR3 cat0 KILL (discarding u < 0.5 without touching color or
          Z32F depth), A6xx SP_BINDLESS_BASE[2] CAT5_BINDLESS_UNIFORM SAML with
          trilinear 3-level 2D mipmaps (lod=0.5 blending Mip0 RED + Mip1 GREEN),
          and SP_FS_OUTPUT_CNTL0.DEPTH_REGID (gl_FragDepth=0.25f overriding
          vertex Z=0.9f against Z32F=0.5f), verifying pixel-exact RGBA8/Z32F
          SMMU memory and QOM telemetry (raster-fragments-killed,
          raster-bindless-samples, raster-depth-exports).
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
from test_eud_reference import EudRig
from test_geni_migration import wait_migration
from test_ufs_scm_reference import CODE, MAILBOX, prepare
from test_ufs_sm8250 import connect, sha

if not __debug__:
    raise SystemExit("Assertions are required; do not use Python -O.")

SCHEMA = "tb371fc-adreno-a650-3d-g5-v1"
EXPECTED_CHECKS = 12

BINDLESS_VA = 0x600030000
MIP_DATA_VA = 0x600038000
DEPTH_VA = 0x600050000


def depth_image(value: float) -> bytes:
    """Four Z32F texels per 64B row, with zeroed row padding."""
    data = bytearray(512)
    for y in range(4):
        for x in range(4):
            struct.pack_into("<f", data, y * 64 + x * 4, value)
    return bytes(data)


def mov_f32_imm(dst: int, val: float) -> int:
    return 0x2044400000000000 | ((dst & 0xFF) << 32) | f32_u32(val)


def mov_u32_imm(dst: int, val: int) -> int:
    return (1 << 61) | (2 << 53) | (3 << 50) | (3 << 46) | ((dst & 0xFF) << 32) | (val & 0xFFFFFFFF)


def enc_cat0_kill(comp: int, inv: bool) -> int:
    return (5 << 55) | ((comp & 3) << 53) | ((1 if inv else 0) << 52)


def enc_cat5_bindless(op: int, typ: int, wrmask: int, dst: int,
                      desc_mode: int, base_slot: int, src3: int,
                      src1: int, src2: int, full: bool) -> int:
    return (
        (5 << 61)
        | ((op & 0x1F) << 54)
        | (1 << 51)
        | ((base_slot & 1) << 47)
        | ((typ & 7) << 44)
        | ((wrmask & 0xF) << 40)
        | ((dst & 0xFF) << 32)
        | ((desc_mode & 7) << 29)
        | ((src3 & 0xFF) << 21)
        | (((base_slot >> 1) & 3) << 19)
        | ((src2 & 0xFF) << 9)
        | ((src1 & 0xFF) << 1)
        | (1 if full else 0)
    )


class AdrenoG5Rig(EudRig):
    """EudRig variant supporting machine-level adreno-3d-g5=on|off."""

    def __init__(self, qemu: Path, directory: Path, payload: Path, *, g5: bool,
                 incoming: bool = False, lower_slices: bool = False,
                 g2: bool = False, g3: bool = False):
        self.d = directory
        self.irq, self.events, self.connections = {}, [], []
        self.crypto_slot, self.dun, self.call_count = None, 0, 0
        self.log = (directory / "qemu.stderr").open("wb")
        machine = "tb371fc,eud-reference=off"
        if lower_slices:
            machine += ",adreno-3d-g1=on,adreno-3d-g2=on,adreno-3d-g3=on,adreno-3d-g4=on"
        else:
            if g2:
                machine += ",adreno-3d-g2=on"
            if g3:
                machine += ",adreno-3d-g3=on"
        if g5:
            machine += ",adreno-3d-g5=on"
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


def run_g5_case(qemu: Path, out: Path, *, g5: bool,
                skip_hlsq: bool = False) -> dict:
    out.mkdir(parents=True, exist_ok=False)
    payload, _ = prepare(out)
    vm = out / "vm"
    vm.mkdir()
    r = AdrenoG5Rig(qemu, vm, payload, g5=g5, lower_slices=not g5)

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
        cmps_u_lt_half = (
            (2 << 61) | (5 << 53) | (1 << 52) | (248 << 32) | (0x2801 << 16) | 4
        )
        fs_words = [
            bary_uv,
            cmps_u_lt_half,
            enc_cat0_kill(0, False),          # default-off must reach and reject this
        ]
        if g5:
            fs_words.extend([
                mov_f32_imm(6, 0.5),              # r1.z = lod 0.5
                mov_u32_imm(12, (1 << 16) | 2),   # r3.x = bindless tex=1, samp=2
                enc_cat5_bindless(5, 1, 0xF, 8, 5, 2, 12, 4, 6, True),
                mov_f32_imm(7, 0.25),             # r1.w = gl_FragDepth 0.25f
            ])
        fs_words.append(END)
        fs_bytes = pack_ir3(fs_words)
        # Full-screen 4x4 quad with vertex Z=0.9f (fails < 0.5 unless gl_FragDepth overrides!)
        vtx_bytes = struct.pack(
            "<24f",
            -1.0, -1.0, 0.9, 1.0, 0.0, 0.0,
             1.0, -1.0, 0.9, 1.0, 1.0, 0.0,
            -1.0,  1.0, 0.9, 1.0, 0.0, 1.0,
             1.0,  1.0, 0.9, 1.0, 1.0, 1.0,
        )
        # 3-level mipmap: Mip0(4x4)=RED, Mip1(2x2)=GREEN, Mip2(1x1)=BLUE
        mip_data = bytearray(512)
        for y in range(4):
            for x in range(4):
                mip_data[y * 64 + x * 4:y * 64 + x * 4 + 4] = bytes((255, 0, 0, 255))
        for y in range(2):
            for x in range(2):
                mip_data[256 + y * 64 + x * 4:256 + y * 64 + x * 4 + 4] = bytes((0, 255, 0, 255))
        mip_data[384:388] = bytes((0, 0, 255, 255))

        # Bindless descriptor set 2 (64B stride): slot1=TEX_CONST, slot2=trilinear TEX_SAMP
        bindless = bytearray(256)
        struct.pack_into("<I", bindless, 64 + 0, (0x688 << 4) | (2 << 16) | (0x30 << 22))
        struct.pack_into("<I", bindless, 64 + 4, 4 | (4 << 15))
        struct.pack_into("<I", bindless, 64 + 8, (64 << 7) | (1 << 29))
        struct.pack_into("<I", bindless, 64 + 16, MIP_DATA_VA & 0xFFFFFFE0)
        struct.pack_into("<I", bindless, 64 + 20, ((MIP_DATA_VA >> 32) & 0x1FFFF) | (1 << 17))
        struct.pack_into("<I", bindless, 128 + 0, 1 | (1 << 1) | (1 << 3) | (1 << 5) | (1 << 8))
        struct.pack_into("<I", bindless, 128 + 4, 512 << 8)  # MAX_LOD raw 512 => 2.0

        init_depth = depth_image(0.5)

        map_range(CODEVA, 0x8000, 0x743)
        map_range(RINGVA, 0x8000, 0x743)
        map_range(SHADOWVA, 0x1000, 0x743)
        map_range(VS_VA, 0x1000, 0x7C3)
        map_range(FS_VA, 0x1000, 0x7C3)
        map_range(VERTEX_VA, 0x1000, 0x7C3)
        map_range(BINDLESS_VA, 0x1000, 0x7C3)
        map_range(MIP_DATA_VA, 0x1000, 0x7C3)
        map_range(COLOR_VA, 0x1000, 0x743)
        map_range(DEPTH_VA, 0x1000, 0x743)

        write_va(VS_VA, vs_bytes)
        write_va(FS_VA, fs_bytes)
        write_va(VERTEX_VA, vtx_bytes)
        write_va(BINDLESS_VA, bytes(bindless))
        write_va(MIP_DATA_VA, bytes(mip_data))
        write_va(COLOR_VA, bytes([0x22]) * 512)
        write_va(DEPTH_VA, bytes(init_depth))
        program = afuc_draw_program(0x4086 if g5 else 0x4084, 1, 4 if g5 else 3)
        if skip_hlsq:
            # Remove the HLSQ_DRAW_CMD write, leaving PC_DRAW_CMD in STARTED.
            hlsq = struct.pack("<II", 0x881DBB00, 0x881F0000)
            assert program.count(hlsq) == 1
            program = program.replace(hlsq, b"")
        write_va(CODEVA, program)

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
            (0x8825, COLOR_VA & 0xFFFFFFFF), (0x8826, COLOR_VA >> 32),
            (0x8865, 0xFFFF0000),
            (0x8114, 1), (0x8871, 0x1D if not g5 else 0x07),
            (0x8872, 4), (0x8873, 1), (0x8874, 8),
            (0x8875, DEPTH_VA & 0xFFFFFFFF), (0x8876, DEPTH_VA >> 32),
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
            (0xA989, 0x100), (0xA98B, 15),
            (0xA98C, 0xFCFC0700),  # DEPTH_REGID = 7 (r1.w)
            (0xA98D, 1), (0xA98E, 8), (0xA996, 0x30),
            (0xAB04, 0x103), (0xAB05, 1),  # ENABLED | BINDLESS_TEX | BINDLESS_SAMP
            (0xAB14, (BINDLESS_VA | 3) & 0xFFFFFFFF),
            (0xAB15, BINDLESS_VA >> 32),
            (0xB800, 0x100), (0xBB10, 0x100), (0xB980, 1),
            (0xB983, 0xFCFCFCFC), (0xB984, 0xFCFCFC00),
            (0xB985, 0xFCFCFCFC), (0xB986, 0xFCFC),
            (0x80B1, 0x00030003), (0x80D1, 0x00030003), (0x80F1, 0x00030003),
        ]
        if not g5:
            # Keep configuration G4-compatible so the draw reaches fragment
            # execution and the default profile rejects the cat0 KILL opcode.
            regs = [(reg, 0xFCFCFC00 if reg == 0xA98C else
                     0x100 if reg == 0xAB04 else val)
                    for reg, val in regs if reg not in (0xAB14, 0xAB15)]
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
            raise TimeoutError("SQE G5 draw did not finish")
        r.step(1_000_000)

        return {
            "cp_interrupt": regr(0x823),
            "color": read_va(COLOR_VA, 512),
            "depth": read_va(DEPTH_VA, 512),
            "counters": {
                k: prop(k) for k in (
                    "raster-draws", "raster-fragments", "raster-fragments-attempted",
                    "raster-instructions", "raster-faults", "raster-fault-pc",
                    "raster-fault-instruction", "dma-faults",
                    "raster-fragments-killed", "raster-depth-failed",
                    "raster-stencil-failed",
                    "raster-bindless-samples", "raster-depth-exports",
                    "unknown-writes",
                )
            },
        }
    finally:
        r.close()


def run_migration(qemu: Path, out: Path, *, profile: str,
                  source_enabled: bool, target_enabled: bool) -> dict:
    assert profile in ("g2", "g3", "g5")
    out.mkdir(parents=True, exist_ok=False)
    payload, _ = prepare(out)
    source_dir, target_dir = out / "source", out / "target"
    source_dir.mkdir()
    target_dir.mkdir()

    def make_rig(directory: Path, enabled: bool, incoming: bool) -> AdrenoG5Rig:
        options = {}
        if profile == "g5":
            options["lower_slices"] = True
        else:
            options[profile] = enabled
        return AdrenoG5Rig(qemu, directory, payload,
                           g5=profile == "g5" and enabled,
                           incoming=incoming, **options)

    expect_success = source_enabled == target_enabled
    source = make_rig(source_dir, source_enabled, False)
    target = None
    try:
        stream = out / "migration.state"
        target = make_rig(target_dir, target_enabled, True)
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
                raise AssertionError(f"destination QEMU did not reject the {profile} profile mismatch")
            assert target.p.returncode == 1, (
                "destination QEMU exit status", target.p.returncode,
                target_dir / "qemu.stderr")
            stderr = (target_dir / "qemu.stderr").read_text(errors="replace")
            assert f"adreno-a650: extended-3d-{profile} profile mismatch on migration" in stderr, stderr
            assert "error while loading state" in stderr, stderr
        return {"profile": profile, "source_enabled": source_enabled,
                "target_enabled": target_enabled, "expected_success": expect_success,
                "destination_returncode": target.p.returncode}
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

    # Gate 1: Default profile reaches fragment execution and rejects cat0 KILL.
    res_off = run_g5_case(args.qemu, out / "default-off", g5=False)
    c1 = res_off["counters"]
    # A raster fault reached PC_DRAW_CMD in order. A missing HLSQ write
    # instead faults in the SQE, without starting rasterization.
    assert res_off["cp_interrupt"] == 1 << 2, res_off["cp_interrupt"]
    early = run_g5_case(args.qemu, out / "early-pc", g5=True, skip_hlsq=True)
    assert early["cp_interrupt"] == 1 << 1, early["cp_interrupt"]
    assert early["counters"]["unknown-writes"] == 1, early["counters"]
    assert not any(early["counters"][k] for k in ("raster-faults", "raster-draws", "raster-instructions"))
    assert early["color"] == bytes([0x22]) * 512
    assert c1["unknown-writes"] == 0 and c1["raster-draws"] == 0, c1
    # Three vertex END instructions plus BARY.F and CMPS prove execution reached
    # the third fragment instruction, where default-off rejects cat0 KILL.
    assert c1["raster-instructions"] == 5, c1
    assert c1["raster-faults"] == 1 and c1["raster-fragments-killed"] == 0, c1
    assert c1["raster-fault-pc"] == 2, c1
    assert c1["raster-fault-instruction"] == enc_cat0_kill(0, False), c1
    assert c1["raster-fragments-attempted"] >= 1 and c1["raster-fragments"] == 0, c1
    assert c1["raster-bindless-samples"] == 0 and c1["raster-depth-exports"] == 0, c1
    assert res_off["color"] == bytes([0x22]) * 512, res_off["color"]
    assert res_off["depth"] == depth_image(0.5), res_off["depth"]
    checks.append({
        "name": "default-profile-executes-and-rejects-cat0-kill",
        "passed": True,
        "counters": c1,
    })

    # Gate 2: Opt-in adreno-3d-g5=on runs KILL + bindless trilinear mipmap + gl_FragDepth
    res_on = run_g5_case(args.qemu, out / "g5-kill-bindless-mip-fragdepth", g5=True)
    c2 = res_on["counters"]
    assert c2["unknown-writes"] == 0 and c2["raster-faults"] == 0 and c2["dma-faults"] == 0, c2
    assert c2["raster-draws"] == 1 and c2["raster-fragments"] == 8, c2
    # Sixteen candidates were invoked: eight killed and eight completed. This
    # matches the standalone all-fragment accounting test, not output count.
    assert c2["raster-fragments-attempted"] == 16, c2
    assert c2["raster-fragments-attempted"] == (
        c2["raster-fragments"] + c2["raster-fragments-killed"] +
        c2["raster-depth-failed"] + c2["raster-stencil-failed"]), c2
    assert c2["raster-fragments-killed"] == 8, c2
    assert c2["raster-bindless-samples"] == 8, c2
    assert c2["raster-depth-exports"] == 8, c2

    col = res_on["color"]
    dep = res_on["depth"]
    for y in range(4):
        for x in range(4):
            px = list(col[y * 64 + x * 4:y * 64 + x * 4 + 4])
            zv = struct.unpack_from("<f", dep, y * 64 + x * 4)[0]
            if x < 2:
                assert px == [0x22, 0x22, 0x22, 0x22], (x, y, px)
                assert abs(zv - 0.5) < 1e-6, (x, y, zv)
            else:
                assert abs(px[0] - 128) <= 1 and abs(px[1] - 128) <= 1 and px[2] == 0 and px[3] == 255, (x, y, px)
                assert abs(zv - 0.25) < 1e-6, (x, y, zv)
    checks.append({
        "name": "adreno-3d-g5-kill-bindless-trilinear-mipmap-and-fragdepth-smmu",
        "passed": True,
        "counters": c2,
        "color_sha256": hashlib.sha256(col).hexdigest(),
        "depth_sha256": hashlib.sha256(dep).hexdigest(),
    })

    checks.append({
        "name": "migration-g5-off-to-on-rejected",
        "passed": True,
        **run_migration(args.qemu, out / "migration-g5-off-to-on",
                        profile="g5", source_enabled=False, target_enabled=True),
    })
    checks.append({
        "name": "migration-g5-on-to-off-rejected",
        "passed": True,
        **run_migration(args.qemu, out / "migration-g5-on-to-off",
                        profile="g5", source_enabled=True, target_enabled=False),
    })
    for profile in ("g2", "g3"):
        for source_enabled, target_enabled in (
                (False, False), (True, True), (False, True), (True, False)):
            direction = (("on" if source_enabled else "off") + "-to-" +
                         ("on" if target_enabled else "off"))
            outcome = "accepted" if source_enabled == target_enabled else "rejected"
            checks.append({
                "name": f"migration-{profile}-{direction}-{outcome}",
                "passed": True,
                **run_migration(args.qemu,
                                out / f"migration-{profile}-{direction}",
                                profile=profile, source_enabled=source_enabled,
                                target_enabled=target_enabled),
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
