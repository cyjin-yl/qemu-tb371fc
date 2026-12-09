#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""End-to-end QEMU test for opt-in Adreno 650 3D Pipeline Slice G1.

Drives real qemu-system-aarch64 with real GPU SMMU CB2 3-level page tables
and an authored AFUC SQE program (zero OEM firmware), verifying:
  Gate 1: Default profile (adreno-3d-g1=off) rejects G1 registers and culling.
  Gate 2: Opt-in adreno-3d-g1=on executes an indexed (u16) 2-instance TRISTRIP
          draw with GRAS_SU_CNTL CULL_BACK and IR3 cat4 SFU (rcp/sqrt/cos) FS,
          verifying pixel-exact RGBA8 output and QOM telemetry.
  Gate 3: Opt-in adreno-3d-g1=on with CULL_FRONT|CULL_BACK culls all 4 triangles
          with zero fragments and untouched render target bytes.
  Gate 4: Migration from the default profile into adreno-3d-g1=on is rejected.
  Gate 5: Migration from adreno-3d-g1=on into the default profile is rejected.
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
from test_eud_reference import EudRig
from test_geni_migration import wait_migration
from test_ufs_scm_reference import CODE, MAILBOX, prepare
from test_ufs_sm8250 import connect, sha

if not __debug__:
    raise SystemExit("Assertions are required; do not use Python -O.")

SCHEMA = "tb371fc-adreno-a650-3d-g1-v1"
EXPECTED_CHECKS = 5

GPU, SMMU, TABLES, MEMORY = 0x03D00000, 0x03DA0000, 0x81000000, 0x82000000
CODEVA, RINGVA, SHADOWVA = 0x1000, 0x10000, 0x20000
VS_VA = 0x600010000
FS_VA = 0x600011000
VERTEX_VA = 0x600020000
INST_VA = 0x600024000
INDEX_VA = 0x600028000
COLOR_VA = 0x600040000

END = 0x0300000000000000


def enc_cat4(op: int, full: bool, dst: int, src: int) -> int:
    return (
        (4 << 61)
        | ((op & 0x3F) << 53)
        | ((1 if full else 0) << 52)
        | ((dst & 0xFF) << 32)
        | (src & 0xFFFF)
    )


def f32_u32(val: float) -> int:
    return struct.unpack("<I", struct.pack("<f", val))[0]


def pack_ir3(words: list[int]) -> bytes:
    assert len(words) * 8 <= 128
    raw = b"".join(struct.pack("<Q", w) for w in words)
    return raw.ljust(128, b"\x00")


def afuc_draw_program(initiator: int, instances: int, indices: int) -> bytes:
    prog = (
        0x016DC093,                         # A650 version-bearing NOP
        0x881D9E0B,                         # mov $addr, 0x9e0b
        0x881F0000 | (initiator & 0xFFFF),  # mov $data, PC_DRAW_INITIATOR
        0x881F0000 | (instances & 0xFFFF),  # mov $data, PC_DRAW_NUM_INSTANCES
        0x881F0000 | (indices & 0xFFFF),    # mov $data, PC_DRAW_NUM_INDICES
        0x8B1D00E7,                         # mov $addr, 0xe7 << 24
        0x881F0002,                         # mov $data, 0x2
        0x881DD600,                         # mov $addr, 0xd600
        0x881F0000,                         # mov $data, 0x0
        0x881D9880,                         # mov $addr, 0x9880
        0x881F0080,                         # mov $data, 0x80
        0x881DBB00,                         # mov $addr, 0xbb00
        0x881F0000,                         # mov $data, 0x0
        0x881D9840,                         # mov $addr, 0x9840
        0x881F0000,                         # mov $data, 0x0
        0x881DBB02,                         # mov $addr, 0xbb02
        0x881F0005,                         # mov $data, 0x5
        0x881D9842,                         # mov $addr, 0x9842
        0x881F0005,                         # mov $data, 0x5
        0x881D9880,                         # mov $addr, 0x9880
        0x881F0A00,                         # mov $data, 0xa00
        0x881DD601,                         # mov $addr, 0xd601
        0x881F0000,                         # mov $data, 0x0
        0xD8000000,                         # waitin
        0x981F0806,                         # mov $01, $data
    )
    return struct.pack(f"<{len(prog)}I", *prog)


class AdrenoG1Rig(EudRig):
    """EudRig variant supporting machine-level adreno-3d-g1=on|off."""

    def __init__(self, qemu: Path, directory: Path, payload: Path, *, g1: bool,
                 incoming: bool = False):
        self.d = directory
        self.irq, self.events, self.connections = {}, [], []
        self.crypto_slot, self.dun, self.call_count = None, 0, 0
        self.log = (directory / "qemu.stderr").open("wb")
        machine = "tb371fc,eud-reference=off" + (",adreno-3d-g1=on" if g1 else "")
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


def run_draw(qemu: Path, out: Path, *, g1: bool, su_cntl: int,
             initiator: int, instances: int, indices: int) -> dict:
    out.mkdir(parents=True, exist_ok=False)
    payload, _ = prepare(out)
    vm = out / "vm"
    vm.mkdir()
    r = AdrenoG1Rig(qemu, vm, payload, g1=g1)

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

        # VS: r1.x = r0.x + r2.x; r1.y = r0.y + r2.y; r1.z = r0.z; r1.w = r0.w
        vs_bytes = pack_ir3([
            (2 << 61) | (1 << 52) | (4 << 32) | (8 << 16) | 0,
            (2 << 61) | (1 << 52) | (5 << 32) | (9 << 16) | 1,
            0x2004400600000002,
            0x2004400700000003,
            END,
        ])
        # FS: cat4 rcp(2.0)=0.5, sqrt(0.0625)=0.25, cos(0.0)=1.0, A=1.0 -> (128,64,255,255)
        fs_bytes = pack_ir3([
            0x2044400040000000,
            0x204440013D800000,
            0x2044400200000000,
            enc_cat4(0, True, 4, 0),
            enc_cat4(6, True, 5, 1),
            enc_cat4(5, True, 6, 2),
            0x204440073F800000,
            END,
        ])
        vtx_bytes = struct.pack(
            "<16f",
            0.0, 0.0, 0.0, 1.0,
            0.5, 0.0, 0.0, 1.0,
            0.0, 0.5, 0.0, 1.0,
            0.5, 0.5, 0.0, 1.0,
        )
        inst_bytes = struct.pack("<4f", -1.0, -1.0, 0.5, 0.5)
        idx_bytes = struct.pack("<4H", 0, 1, 2, 3)
        init_color = bytes([0xA5]) * 512

        map_range(CODEVA, 0x8000, 0x743)
        map_range(RINGVA, 0x8000, 0x743)
        map_range(SHADOWVA, 0x1000, 0x743)
        map_range(VS_VA, 0x1000, 0x7C3)
        map_range(FS_VA, 0x1000, 0x7C3)
        map_range(VERTEX_VA, 0x1000, 0x7C3)
        map_range(INST_VA, 0x1000, 0x7C3)
        map_range(INDEX_VA, 0x1000, 0x7C3)
        map_range(COLOR_VA, 0x1000, 0x743)

        write_va(VS_VA, vs_bytes)
        write_va(FS_VA, fs_bytes)
        write_va(VERTEX_VA, vtx_bytes)
        write_va(INST_VA, inst_bytes)
        write_va(INDEX_VA, idx_bytes)
        write_va(COLOR_VA, init_color)
        write_va(CODEVA, afuc_draw_program(initiator, instances, indices))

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

        # Configure pipeline registers
        regs = [
            (0x8000, 0x80), (0x8090, su_cntl),
            (0x80A1, 0xC00000), (0x8800, 0xC00000),
            (0x80A3, 4), (0x8803, 4), (0xB301, 4),
            (0x880C, 1), (0x880D, 15), (0x8820, 0x7E0),
            (0x8822, 0x30), (0x8823, 1), (0x8824, 8),
            (0x8825, COLOR_VA & 0xFFFFFFFF), (0x8826, COLOR_VA >> 32),
            (0x8865, 0xFFFF0000),
            (0x9101, 0xFFFF00), (0x9311, 0xFFFF00),
            (0x9104, 0xFFFF), (0x9314, 0xFFFF), (0x9108, 3),
            (0x9301, 0xFF0004), (0x9304, 0xFF00FF00), (0x9306, 1),
            (0x9981, 3), (0x9B01, 4),
            (0x9E04, INDEX_VA & 0xFFFFFFFF), (0x9E05, INDEX_VA >> 32),
            (0x9E06, 0), (0x9E07, 4),
            (0xA000, 0x0202), (0xA001, 0xFCFCFCFC), (0xA009, 3),
            (0xA010, VERTEX_VA & 0xFFFFFFFF), (0xA011, VERTEX_VA >> 32),
            (0xA012, 256), (0xA013, 16),
            (0xA014, INST_VA & 0xFFFFFFFF), (0xA015, INST_VA >> 32),
            (0xA016, 64), (0xA017, 8),
            (0xA090, 0xC8200000), (0xA091, 1), (0xA0D0, 15),
            (0xA092, 0xC6720001), (0xA093, 1), (0xA0D1, (8 << 4) | 3),
            (0xA800, 0x100200), (0xA802, 1), (0xA803, 0xF04),
            (0xA81C, VS_VA & 0xFFFFFFFF), (0xA81D, VS_VA >> 32),
            (0xA823, 0x100), (0xA824, 1),
            (0xA980, 0x81000400), (0xA983, FS_VA & 0xFFFFFFFF),
            (0xA984, FS_VA >> 32), (0xA989, 0x100), (0xA98B, 15),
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

        # Start SQE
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

        color = read_va(COLOR_VA, 512)
        return {
            "color": color,
            "cp_interrupt": regr(0x823),
            "counters": {
                k: prop(k) for k in (
                    "raster-draws", "raster-fragments", "raster-instructions",
                    "raster-color-bytes", "raster-faults", "dma-faults",
                    "raster-triangles-culled", "raster-instances",
                    "raster-indices-fetched", "unknown-writes",
                )
            },
        }
    finally:
        r.close()
        assert r.p.returncode == 0, (
            "QEMU did not exit cleanly", r.p.returncode, r.d / "qemu.stderr")


def run_migration_rejection(qemu: Path, out: Path, *, source_g1: bool,
                            target_g1: bool) -> dict:
    out.mkdir(parents=True, exist_ok=False)
    payload, _ = prepare(out)
    source_dir, target_dir = out / "source", out / "target"
    source_dir.mkdir()
    target_dir.mkdir()
    source = AdrenoG1Rig(qemu, source_dir, payload, g1=source_g1)
    target = None
    try:
        stream = out / "migration.state"
        target = AdrenoG1Rig(qemu, target_dir, payload, g1=target_g1,
                             incoming=True)
        # A file: incoming URI opens the stream at once, so the source has to
        # finish writing it first (unlike a unix: socket, which can wait).
        source.monitor("migrate", {"uri": "file:" + str(stream)})
        wait_migration(source)
        try:
            target.monitor("migrate-incoming", {"uri": "file:" + str(stream)})
        except (AssertionError, ValueError, OSError) as error:
            # The destination may reject the stream and exit before it
            # replies; an error from a destination that keeps running is real.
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
        assert "adreno-a650: extended-3d-g1 profile mismatch on migration" in stderr, stderr
        assert "error while loading state" in stderr, stderr
        return {"source_g1": source_g1, "target_g1": target_g1,
                "destination_returncode": target.p.returncode}
    finally:
        source.close()
        assert source.p.returncode == 0, (
            "source QEMU did not exit cleanly", source.p.returncode,
            source_dir / "qemu.stderr")
        if target is not None:
            target.close()


def run_all(args, out: Path) -> dict:
    qemu_sha = sha(args.qemu)
    checks: list[dict] = []

    # Gate 1: Default profile (adreno-3d-g1=off) rejects G1 registers and draw
    res_off = run_draw(args.qemu, out / "default-off", g1=False, su_cntl=2,
                       initiator=0x4406, instances=2, indices=4)
    c = res_off["counters"]
    assert c["unknown-writes"] >= 4, c  # 0x9e04..0x9e07 rejected in default profile
    assert c["raster-draws"] == 0 and c["raster-faults"] == 1, c
    assert res_off["color"] == bytes([0xA5]) * 512
    checks.append({
        "name": "default-profile-rejects-g1-registers-and-draw",
        "passed": True,
        "counters": c,
    })

    # Gate 2: Opt-in adreno-3d-g1=on executes u16 indexed + 2-instance + TRISTRIP + CULL_BACK + cat4 SFU
    res_on = run_draw(args.qemu, out / "g1-indexed-instanced-sfu", g1=True,
                      su_cntl=2, initiator=0x4406, instances=2, indices=4)
    c = res_on["counters"]
    assert c["unknown-writes"] == 0 and c["raster-faults"] == 0 and c["dma-faults"] == 0, c
    assert c["raster-draws"] == 1 and c["raster-instances"] == 2, c
    assert c["raster-indices-fetched"] == 4 and c["raster-triangles-culled"] == 0, c
    assert c["raster-fragments"] == 8 and c["raster-color-bytes"] == 32, c
    col = res_on["color"]
    exp_px = bytes((128, 64, 255, 255))
    for y in range(8):
        for x in range(8):
            actual = col[y * 64 + x * 4:y * 64 + x * 4 + 4]
            covered = (x < 2 and y < 2) or (x >= 6 and y >= 6)
            assert actual == (exp_px if covered else bytes([0xA5]) * 4), (x, y, actual)
    checks.append({
        "name": "opt-in-g1-indexed-instanced-tristrip-cull-back-cat4-sfu-pixel-exact",
        "passed": True,
        "counters": c,
        "color_sha256": hashlib.sha256(col).hexdigest(),
    })

    # Gate 3: Opt-in adreno-3d-g1=on CULL_FRONT|CULL_BACK culls all 4 triangles
    res_cull = run_draw(args.qemu, out / "g1-cull-all", g1=True,
                        su_cntl=3, initiator=0x4406, instances=2, indices=4)
    c = res_cull["counters"]
    assert c["unknown-writes"] == 0 and c["raster-faults"] == 0, c
    assert c["raster-draws"] == 1 and c["raster-instances"] == 2, c
    assert c["raster-indices-fetched"] == 4 and c["raster-triangles-culled"] == 4, c
    assert c["raster-fragments"] == 0 and c["raster-color-bytes"] == 0, c
    assert res_cull["color"] == bytes([0xA5]) * 512
    checks.append({
        "name": "opt-in-g1-cull-front-and-back-skips-all-fragments",
        "passed": True,
        "counters": c,
    })

    checks.append({
        "name": "migration-off-to-on-rejected",
        "passed": True,
        **run_migration_rejection(args.qemu, out / "migration-off-to-on",
                                  source_g1=False, target_g1=True),
    })
    checks.append({
        "name": "migration-on-to-off-rejected",
        "passed": True,
        **run_migration_rejection(args.qemu, out / "migration-on-to-off",
                                  source_g1=True, target_g1=False),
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
