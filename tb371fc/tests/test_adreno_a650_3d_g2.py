#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""End-to-end QEMU test for opt-in Adreno 650 3D Pipeline Slice G2.

Drives real qemu-system-aarch64 with real GPU SMMU CB2 3-level page tables
and an authored AFUC SQE program (zero OEM firmware), verifying:
  Gate 1: Default profile (adreno-3d-g2=off) rejects G2 depth/stencil registers.
  Gate 2: Opt-in adreno-3d-g2=on executes a Z24_UNORM_S8_UINT depth+stencil +
          Porter-Duff SRC_ALPHA/ONE_MINUS_SRC_ALPHA alpha-blended draw with
          partial center occlusion and verifies pixel-exact RGBA8 + Z24S8 RAM
          and QOM telemetry (raster-depth-failed, raster-depth-bytes).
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

SCHEMA = "tb371fc-adreno-a650-3d-g2-v1"
EXPECTED_CHECKS = 2

DEPTH_VA = 0x600050000


class AdrenoG2Rig(EudRig):
    """EudRig variant supporting machine-level adreno-3d-g2=on|off."""

    def __init__(self, qemu: Path, directory: Path, payload: Path, *, g2: bool):
        self.d = directory
        self.irq, self.events, self.connections = {}, [], []
        self.crypto_slot, self.dun, self.call_count = None, 0, 0
        self.log = (directory / "qemu.stderr").open("wb")
        machine = "tb371fc,eud-reference=off" + (",adreno-3d-g2=on" if g2 else "")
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


def run_g2_case(qemu: Path, out: Path, *, g2: bool) -> dict:
    out.mkdir(parents=True, exist_ok=False)
    payload, _ = prepare(out)
    vm = out / "vm"
    vm.mkdir()
    r = AdrenoG2Rig(qemu, vm, payload, g2=g2)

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

        # Pass-through VS: r1.xyzw = r0.xyzw
        vs_bytes = pack_ir3([0x20044B0400000000, END])
        # Semi-transparent red FS: (1.0, 0.0, 0.0, 0.5)
        fs_bytes = pack_ir3([
            0x2044400400000000 | f32_u32(1.0),
            0x2044400500000000 | f32_u32(0.0),
            0x2044400600000000 | f32_u32(0.0),
            0x2044400700000000 | f32_u32(0.5),
            END,
        ])
        # Full-screen quad at z=0.5 (TRISTRIP 4 vertices)
        vtx_bytes = struct.pack(
            "<16f",
            -1.0, -1.0, 0.5, 1.0,
             1.0, -1.0, 0.5, 1.0,
            -1.0,  1.0, 0.5, 1.0,
             1.0,  1.0, 0.5, 1.0,
        )
        # Pre-filled blue color buffer (0, 0, 255, 255)
        init_color = bytearray(512)
        # Pre-filled Z24S8 buffer: center [2..6)x[2..6) has z=0.25 (closer -> occludes!),
        # outer 48 pixels have z=1.0 (farther -> passes & updates Z=0.5, S=0x42!)
        init_depth = bytearray(512)
        for y in range(8):
            for x in range(8):
                off = y * 64 + x * 4
                init_color[off:off + 4] = bytes((0, 0, 255, 255))
                in_center = 2 <= x < 6 and 2 <= y < 6
                z24 = 0x400000 if in_center else 0xFFFFFF
                struct.pack_into("<I", init_depth, off, z24)

        map_range(CODEVA, 0x8000, 0x743)
        map_range(RINGVA, 0x8000, 0x743)
        map_range(SHADOWVA, 0x1000, 0x743)
        map_range(VS_VA, 0x1000, 0x7C3)
        map_range(FS_VA, 0x1000, 0x7C3)
        map_range(VERTEX_VA, 0x1000, 0x7C3)
        map_range(COLOR_VA, 0x1000, 0x743)
        map_range(DEPTH_VA, 0x1000, 0x743)

        write_va(VS_VA, vs_bytes)
        write_va(FS_VA, fs_bytes)
        write_va(VERTEX_VA, vtx_bytes)
        write_va(COLOR_VA, bytes(init_color))
        write_va(DEPTH_VA, bytes(init_depth))
        write_va(CODEVA, afuc_draw_program(0x4086, 1, 4))

        # 3-level AArch64 4 KiB SMMU CB2 page tables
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

        # Configure pipeline: Z24S8 LESS + write + stencil ALWAYS ZPASS=REPLACE(0x42) + blend
        blend_ctl = (6 << 0) | (0 << 5) | (7 << 8) | (1 << 16) | (0 << 21) | (0 << 24)
        regs = [
            (0x8000, 0xC0), (0x80A1, 0xC00000), (0x8800, 0xC00000),
            (0x80A3, 4), (0x8803, 4), (0xB301, 4),
            (0x880C, 1), (0x880D, 15),
            (0x8820, 0x783), (0x8821, blend_ctl),
            (0x8822, 0x30), (0x8823, 1), (0x8824, 8),
            (0x8825, COLOR_VA & 0xFFFFFFFF), (0x8826, COLOR_VA >> 32),
            (0x8865, 0xFFFF0001),
            (0x8114, 1),
            (0x8871, 1 | 2 | (1 << 2) | (1 << 6)),  # Z_TEST|Z_WRITE|LESS|Z_READ
            (0x8872, 2), (0x8873, 1), (0x8874, 8),
            (0x8875, DEPTH_VA & 0xFFFFFFFF), (0x8876, DEPTH_VA >> 32),
            (0x8880, 1 | (7 << 8) | (2 << 14)),     # STENCIL ALWAYS ZPASS=REPLACE
            (0x8881, 0), (0x8887, 0x42), (0x8888, 0xFF), (0x8889, 0xFF),
            (0x9101, 0xFFFF00), (0x9311, 0xFFFF00),
            (0x9104, 0xFFFF), (0x9314, 0xFFFF), (0x9108, 3),
            (0x9301, 0xFF0004), (0x9304, 0xFF00FF00), (0x9306, 1),
            (0x9981, 3), (0x9B01, 4),
            (0xA000, 0x0101), (0xA001, 0xFCFCFCFC), (0xA009, 3),
            (0xA010, VERTEX_VA & 0xFFFFFFFF), (0xA011, VERTEX_VA >> 32),
            (0xA012, 256), (0xA013, 16),
            (0xA090, 0xC8200000), (0xA091, 1), (0xA0D0, 15),
            (0xA800, 0x100200), (0xA802, 1), (0xA803, 0xF04),
            (0xA81C, VS_VA & 0xFFFFFFFF), (0xA81D, VS_VA >> 32),
            (0xA823, 0x100), (0xA824, 1),
            (0xA980, 0x81000400), (0xA983, FS_VA & 0xFFFFFFFF),
            (0xA984, FS_VA >> 32), (0xA989, 0x101), (0xA98B, 15),
            (0xA98C, 0xFCFCFC00), (0xA98D, 1), (0xA98E, 4),
            (0xA996, 0x30), (0xAB04, 0x100), (0xAB05, 1),
            (0xB800, 0x100), (0xBB10, 0x100),
            (0xB983, 0xFCFCFCFC), (0xB984, 0xFCFCFCFC),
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
            "depth": read_va(DEPTH_VA, 512),
            "counters": {
                k: prop(k) for k in (
                    "raster-draws", "raster-fragments", "raster-color-bytes",
                    "raster-faults", "dma-faults", "raster-depth-failed",
                    "raster-stencil-failed", "raster-depth-bytes",
                    "raster-stencil-bytes", "unknown-writes",
                )
            },
        }
    finally:
        r.close()


def run_all(args, out: Path) -> dict:
    qemu_sha = sha(args.qemu)
    checks: list[dict] = []

    # Gate 1: Default profile rejects G2 depth/stencil registers and draw
    res_off = run_g2_case(args.qemu, out / "default-off", g2=False)
    c = res_off["counters"]
    assert c["unknown-writes"] >= 5 and c["raster-draws"] == 0 and c["raster-faults"] == 1, c
    checks.append({
        "name": "default-profile-rejects-g2-depth-stencil-blend",
        "passed": True,
        "counters": c,
    })

    # Gate 2: Opt-in adreno-3d-g2=on executes Z24S8 depth+stencil + alpha blend
    res_on = run_g2_case(args.qemu, out / "g2-depth-stencil-blend", g2=True)
    c = res_on["counters"]
    assert c["unknown-writes"] == 0 and c["raster-faults"] == 0 and c["dma-faults"] == 0, c
    assert c["raster-draws"] == 1 and c["raster-fragments"] == 48, c
    assert c["raster-depth-failed"] == 16 and c["raster-stencil-failed"] == 0, c
    assert c["raster-color-bytes"] == 48 * 4 and c["raster-depth-bytes"] == 64 * 4, c

    col = res_on["color"]
    dep = res_on["depth"]
    for y in range(8):
        for x in range(8):
            off = y * 64 + x * 4
            px_val = col[off:off + 4]
            zword = struct.unpack_from("<I", dep, off)[0]
            in_center = 2 <= x < 6 and 2 <= y < 6
            if in_center:
                assert px_val == bytes((0, 0, 255, 255)), (x, y, px_val)
                assert (zword & 0xFFFFFF) == 0x400000 and (zword >> 24) == 0x00, (x, y, hex(zword))
            else:
                assert px_val == bytes((128, 0, 128, 128)), (x, y, px_val)
                assert (zword & 0xFFFFFF) == 0x800000 and (zword >> 24) == 0x42, (x, y, hex(zword))
    checks.append({
        "name": "opt-in-g2-z24s8-occlusion-stencil-replace-and-alpha-blend-pixel-exact",
        "passed": True,
        "counters": c,
        "color_sha256": hashlib.sha256(col).hexdigest(),
        "depth_sha256": hashlib.sha256(dep).hexdigest(),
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
