#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""End-to-end QEMU test for opt-in Adreno 650 3D Pipeline Slice G3.

Drives real qemu-system-aarch64 with real GPU SMMU CB2 3-level page tables
and an authored AFUC SQE program (zero OEM firmware), verifying:
  Gate 1: Default profile (adreno-3d-g3=off) rejects SP_FS_TEX_CONST/SAMP
          registers and textured draws.
  Gate 2: Opt-in adreno-3d-g3=on executes a textured quad draw with VS->VPC
          varying UVs, FS BARY.F + IR3 cat5 SAM reading real 64-byte
          A6XX_TEX_CONST + 16-byte A6XX_TEX_SAMP descriptors and 2x2 RGBA8
          texels through GPU SMMU CB2, verifying pixel-exact 4-quadrant RGBA8
          output and QOM telemetry (raster-texture-samples, raster-texture-bytes-read).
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
from test_ufs_scm_reference import CODE, MAILBOX, prepare
from test_ufs_sm8250 import connect, sha

if not __debug__:
    raise SystemExit("Assertions are required; do not use Python -O.")

SCHEMA = "tb371fc-adreno-a650-3d-g3-v1"
EXPECTED_CHECKS = 2

TEX_CONST_VA = 0x600030000
TEX_SAMP_VA = 0x600031000
TEX_DATA_VA = 0x600032000


def enc_cat5(op: int, typ: int, wrmask: int, dst: int, tex: int, samp: int,
             src1: int, src2: int, full: bool) -> int:
    return (
        (5 << 61)
        | ((op & 0x1F) << 54)
        | ((typ & 7) << 44)
        | ((wrmask & 0xF) << 40)
        | ((dst & 0xFF) << 32)
        | ((tex & 0x7F) << 25)
        | ((samp & 0xF) << 21)
        | ((src2 & 0xFF) << 9)
        | ((src1 & 0xFF) << 1)
        | (1 if full else 0)
    )


class AdrenoG3Rig(EudRig):
    """EudRig variant supporting machine-level adreno-3d-g3=on|off."""

    def __init__(self, qemu: Path, directory: Path, payload: Path, *, g3: bool):
        self.d = directory
        self.irq, self.events, self.connections = {}, [], []
        self.crypto_slot, self.dun, self.call_count = None, 0, 0
        self.log = (directory / "qemu.stderr").open("wb")
        machine = "tb371fc,eud-reference=off" + (",adreno-3d-g3=on" if g3 else "")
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
            self.write(MAILBOX, bytes(160))
        except BaseException:
            self.close()
            raise


def run_g3_case(qemu: Path, out: Path, *, g3: bool) -> dict:
    out.mkdir(parents=True, exist_ok=False)
    payload, _ = prepare(out)
    vm = out / "vm"
    vm.mkdir()
    r = AdrenoG3Rig(qemu, vm, payload, g3=g3)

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

        # VS ends immediately (r0=pos, r1.xy=uv loaded by VFD)
        vs_bytes = pack_ir3([END])
        # FS: bary.f (ei)(rpt1) r1.x, (r)0, r0.x -> sam (f32)(xyzw) r2.x, r1.x, s#0, t#0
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
        # 64-byte A6XX_TEX_CONST: 2x2 RGBA8_UNORM (0x30), pitch=64B, identity swiz 0x688
        tex_const = bytearray(64)
        struct.pack_into("<I", tex_const, 0, (0x688 << 4) | (0x30 << 22))
        struct.pack_into("<I", tex_const, 4, 2 | (2 << 15))
        struct.pack_into("<I", tex_const, 8, (64 << 7) | (1 << 29))
        struct.pack_into("<I", tex_const, 16, TEX_DATA_VA & 0xFFFFFFE0)
        struct.pack_into("<I", tex_const, 20, ((TEX_DATA_VA >> 32) & 0x1FFFF) | (1 << 17))
        # 16-byte A6XX_TEX_SAMP: NEAREST (0), CLAMP_TO_EDGE (1)
        tex_samp = struct.pack("<4I", (1 << 5) | (1 << 8), 0, 0, 0)
        # 2x2 RGBA8 texture (pitch=64B)
        tex_data = bytearray(128)
        tex_data[0:4] = bytes((255, 0, 0, 255))
        tex_data[4:8] = bytes((0, 255, 0, 255))
        tex_data[64:68] = bytes((0, 0, 255, 255))
        tex_data[68:72] = bytes((255, 255, 255, 255))

        map_range(CODEVA, 0x8000, 0x743)
        map_range(RINGVA, 0x8000, 0x743)
        map_range(SHADOWVA, 0x1000, 0x743)
        map_range(VS_VA, 0x1000, 0x7C3)
        map_range(FS_VA, 0x1000, 0x7C3)
        map_range(VERTEX_VA, 0x1000, 0x7C3)
        map_range(TEX_CONST_VA, 0x1000, 0x7C3)
        map_range(TEX_SAMP_VA, 0x1000, 0x7C3)
        map_range(TEX_DATA_VA, 0x1000, 0x7C3)
        map_range(COLOR_VA, 0x1000, 0x743)

        write_va(VS_VA, vs_bytes)
        write_va(FS_VA, fs_bytes)
        write_va(VERTEX_VA, vtx_bytes)
        write_va(TEX_CONST_VA, bytes(tex_const))
        write_va(TEX_SAMP_VA, tex_samp)
        write_va(TEX_DATA_VA, bytes(tex_data))
        write_va(COLOR_VA, bytes([0xA5]) * 512)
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
            (0x8825, COLOR_VA & 0xFFFFFFFF), (0x8826, COLOR_VA >> 32),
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
            (0xA980, 0x81100400), (0xA983, FS_VA & 0xFFFFFFFF),
            (0xA984, FS_VA >> 32), (0xA989, 0x100), (0xA98B, 15),
            (0xA98C, 0xFCFCFC00), (0xA98D, 1), (0xA98E, 8),
            (0xA996, 0x30), (0xA9A7, 1),
            (0xA9E0, TEX_SAMP_VA & 0xFFFFFFFF), (0xA9E1, TEX_SAMP_VA >> 32),
            (0xA9E4, TEX_CONST_VA & 0xFFFFFFFF), (0xA9E5, TEX_CONST_VA >> 32),
            (0xAB04, 0x100 | (1 << 9) | (1 << 17)), (0xAB05, 1),
            (0xB800, 0x100), (0xBB10, 0x100), (0xB980, 1),
            (0xB983, 0xFCFCFCFC), (0xB984, 0xFCFCFC00),
            (0xB985, 0xFCFCFCFC), (0xB986, 0xFCFC),
            (0x80B1, 0x00070007), (0x80D1, 0x00070007), (0x80F1, 0x00070007),
        ]
        for reg, val in regs:
            regw(reg, val)
        for i, v in enumerate((4.0, 4.0, 4.0, 4.0, 0.0, 1.0)):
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
            if regr(0x823) or prop("raster-draws") >= 1:
                break
        else:
            raise TimeoutError("SQE draw did not finish")
        r.step(1_000_000)

        return {
            "color": read_va(COLOR_VA, 512),
            "counters": {
                k: prop(k) for k in (
                    "raster-draws", "raster-fragments", "raster-color-bytes",
                    "raster-faults", "dma-faults", "raster-texture-samples",
                    "raster-texture-bytes-read", "unknown-writes",
                )
            },
        }
    finally:
        r.close()


def run_all(args, out: Path) -> dict:
    qemu_sha = sha(args.qemu)
    checks: list[dict] = []

    # Gate 1: Default profile rejects SP_FS_TEX_* registers and textured draw
    res_off = run_g3_case(args.qemu, out / "default-off", g3=False)
    c = res_off["counters"]
    assert c["unknown-writes"] >= 5 and c["raster-draws"] == 0 and c["raster-faults"] == 1, c
    checks.append({
        "name": "default-profile-rejects-g3-texture-registers-and-cat5",
        "passed": True,
        "counters": c,
    })

    # Gate 2: Opt-in adreno-3d-g3=on samples 2x2 RGBA8 texture via SMMU into 4 quadrants
    res_on = run_g3_case(args.qemu, out / "g3-textured-quad", g3=True)
    c = res_on["counters"]
    assert c["unknown-writes"] == 0 and c["raster-faults"] == 0 and c["dma-faults"] == 0, c
    assert c["raster-draws"] == 1 and c["raster-fragments"] == 64, c
    assert c["raster-texture-samples"] == 64 and c["raster-texture-bytes-read"] == 64 * (64 + 16 + 4), c

    col = res_on["color"]
    quads = (
        bytes((255, 0, 0, 255)),
        bytes((0, 255, 0, 255)),
        bytes((0, 0, 255, 255)),
        bytes((255, 255, 255, 255)),
    )
    for y in range(8):
        for x in range(8):
            exp = quads[(2 if y >= 4 else 0) + (1 if x >= 4 else 0)]
            actual = col[y * 64 + x * 4:y * 64 + x * 4 + 4]
            assert actual == exp, (x, y, actual, exp)
    checks.append({
        "name": "opt-in-g3-bary-uv-cat5-sam-2x2-rgba8-smmu-pixel-exact",
        "passed": True,
        "counters": c,
        "color_sha256": hashlib.sha256(col).hexdigest(),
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
