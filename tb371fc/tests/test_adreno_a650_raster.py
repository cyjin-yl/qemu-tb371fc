#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Original SQE draw handler -> native VS/FS -> SMMU render target.

Optional diagnostic requiring externally supplied SQE firmware. Its bootstrap
installs the original CP_DRAW_INDX_OFFSET handler without completing secure
firmware startup. This is not Android display or host GPU acceleration
acceptance. The JSON input contains native test data, never OEM firmware.

Consecutive draws exercise the tagged front-end descriptor and publication.
Optional label tracking initializes scratch control 0x16b=1 in the diagnostic
bootstrap to cover the original handler's LABEL branch. The triangle's
opaque color stores are idempotent, so the final image remains identical while
shader, fragment and byte counters increase for every actual draw.
"""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys
import time
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_eud_reference import EudRig
from test_ufs_scm_reference import prepare

GPU, SMMU, TABLES, MEMORY = 0x03d00000, 0x03da0000, 0x81000000, 0x82000000
CODEVA, RINGVA, SHADOWVA = 0x1000, 0x10000, 0x20000


def run_case(qemu, sqe, fixture, out, readonly, native_program=None, draws=1,
             label_tracking=False):
    assert draws > 0 and (native_program is None or (draws == 1 and not label_tracking))
    out.mkdir(parents=True, exist_ok=False)
    scope = ("authored AFUC -> native VS/FS -> SMMU" if native_program is not None
             else "original CP_DRAW -> native VS/FS -> SMMU")
    result = {"passed": False, "readonly": readonly, "checks": [],
              "scope": "diagnostic " + scope, "requested_draws": draws,
              "bootstrap_initialized_control": {"0x16b": "0x00000001"}
              if label_tracking else {}}
    prefix_packets = fixture.get("cp_prefix_packets", [])
    if native_program is not None and prefix_packets:
        raise ValueError("prefix packets require the original SQE handlers")
    for prefix in prefix_packets:
        if not isinstance(prefix.get("opcode"), int) or not 0 <= prefix["opcode"] < 128:
            raise ValueError("invalid prefix packet opcode")
        if not prefix.get("payload") or len(prefix["payload"]) >= 0x4000:
            raise ValueError("invalid prefix packet size")
        if any(not isinstance(v, int) or not 0 <= v <= 0xffffffff
               for v in prefix["payload"]):
            raise ValueError("invalid prefix packet DWORD")
    result["prefix_packets"] = prefix_packets
    r = None

    def check(name, condition, detail=None):
        result["checks"].append({"name": name, "passed": bool(condition),
                                 "detail": detail})
        assert condition, (name, detail)

    def prop(name):
        return r.monitor("qom-get", {"path": "/machine/adreno-a650",
                                     "property": name})

    def regw(reg, value):
        r.w(GPU + reg * 4, value)

    def regr(reg):
        return r.r(GPU + reg * 4)

    try:
        payload, _ = prepare(out)
        vm = out / "vm"
        vm.mkdir()
        r = EudRig(qemu, vm, payload, enabled=False)
        result["command"] = r.cmd
        r.command("irq_intercept_out /machine/adreno-a650 sysbus-irq")
        values = r.smc([0x42000c1b, 4, 0xffff0002, 0xffffffff,
                        0xffffffff, 0xffffffff, 0, 0])
        check("SMC-binds-real-CB2", values[0] == 0)
        regions = fixture["regions"]
        target = next(x for x in regions if x["name"] == "render_target")
        pages, permissions = {}, {}

        def map_range(va, size, permission):
            for page in range(va & ~0xfff, (va + size + 0xfff) & ~0xfff, 0x1000):
                if page in pages:
                    assert permissions[page] == permission
                    continue
                pa = MEMORY + len(pages) * 0x1000
                assert pa < 0x88000000
                pages[page], permissions[page] = pa, permission
                r.write(pa, bytes(0x1000))

        def write_va(va, data):
            offset = 0
            while offset < len(data):
                address = va + offset
                within = address & 0xfff
                count = min(0x1000 - within, len(data) - offset)
                r.write(pages[address & ~0xfff] + within,
                        data[offset:offset + count])
                offset += count

        def read_va(va, size):
            output = bytearray()
            while len(output) < size:
                address = va + len(output)
                within = address & 0xfff
                count = min(0x1000 - within, size - len(output))
                output.extend(r.read(pages[address & ~0xfff] + within, count))
            return bytes(output)

        map_range(CODEVA, 0x8000, 0x743)
        map_range(RINGVA, 0x8000, 0x743)
        map_range(SHADOWVA, 0x1000, 0x743)
        for region in regions:
            va = int(region["gpu_va_hex"], 16)
            writable = "W" in region["required_permissions"] and not readonly
            map_range(va, region["size"], 0x743 if writable else 0x7c3)
            data = bytes.fromhex(region["initial_hex"])
            assert len(data) == region["size"]
            write_va(va, data)

        for page_hex, permission in fixture.get("page_permissions", {}).items():
            page = int(page_hex, 16)
            assert page in pages and page % 0x1000 == 0
            assert permission in (0x743, 0x7c3)
            permissions[page] = permission

        # Actual three-level AArch64 4 KiB page tables, including >4 GiB IOVAs.
        tables = {(): (TABLES, bytearray(0x1000))}
        for page, pa in sorted(pages.items()):
            if page == fixture.get("unmapped_page"):
                continue
            if page == fixture.get("mmio_page"):
                # Reserved, read-as-zero KGSL SMMU MMIO, behind the BQL.
                # Keep the original backing RAM for readback comparison.
                pa = SMMU + 0x7000
            indices = ((page >> 30) & 511, (page >> 21) & 511,
                       (page >> 12) & 511)
            for depth in range(2):
                key = indices[:depth + 1]
                if key not in tables:
                    child = TABLES + len(tables) * 0x1000
                    tables[key] = (child, bytearray(0x1000))
                    struct.pack_into("<Q", tables[indices[:depth]][1],
                                     indices[depth] * 8, child | 3)
            struct.pack_into("<Q", tables[indices[:2]][1], indices[2] * 8,
                             pa | permissions[page])
        for pa, data in tables.values():
            r.write(pa, data)
        cb = SMMU + 0xa000
        r.w(SMMU + 0x1008, 1 << 16)
        r.w(SMMU + 0x1808, 1)
        r.w(cb + 0x10, 5 | (7 << 15))
        r.w(cb + 0x30, 25 | (1 << 8) | (1 << 10) | (3 << 12))
        r.write(cb + 0x20, struct.pack("<Q", TABLES))
        r.w(cb + 0x38, 0xff)
        r.w(cb, 1 | 2 | (1 << 5) | (1 << 6))
        r.w(SMMU + 0x800, 0x80000000)
        r.w(SMMU + 0xc00, 2)
        r.w(SMMU, 0x200436)

        if native_program is None:
            raw = sqe.read_bytes()
            result["sqe_sha256"] = hashlib.sha256(raw).hexdigest()
            assert len(raw) > 32 and len(raw) % 4 == 0
            words = list(struct.unpack("<%dI" % (len(raw) // 4 - 1), raw[4:]))
            value = words[1]
            table = (((value << 8) | (value >> 24)) & 0xffffffff) >> 6
            opcode = fixture["cp_packet"]["opcode"]
            assert table % 4 == 0 and table // 4 + opcode < len(words)
            pc = words[table // 4 + opcode]
            check("original-draw-handler", 0 <= pc < len(words), hex(pc))
            bootstrap = [0x88020000 | opcode, 0xa8020060,
                         0x88020000 | pc, 0xa8020061, 0xd8000000, 0x981f0806]
            prefix_handlers = {}
            for prefix in prefix_packets:
                extra = prefix["opcode"]
                assert table // 4 + extra < len(words)
                entry = words[table // 4 + extra]
                assert 0 <= entry < len(words)
                prefix_handlers[str(extra)] = hex(entry)
            # Install captured handlers; no handler instruction is changed.
            for extra, entry in prefix_handlers.items():
                bootstrap[-2:-2] = [0x88020000 | int(extra), 0xa8020060,
                                     0x88020000 | int(entry, 16), 0xa8020061]
            result["original_prefix_handlers"] = prefix_handlers
            if label_tracking:
                # Native CWRITE initializes the tracked-register condition;
                # no original handler instruction is changed. This is branch
                # coverage, not evidence that stock secure startup configured it.
                bootstrap[-2:-2] = [0x88020001, 0xa802016b]
            words[:len(bootstrap)] = bootstrap
            program = struct.pack("<%dI" % len(words), *words)
            result["diagnostic_bootstrap_dwords"] = [hex(x) for x in bootstrap]
            result["diagnostic_sqe_sha256"] = hashlib.sha256(program).hexdigest()
            write_va(CODEVA, program)
        else:
            assert native_program and len(native_program) % 4 == 0
            assert len(native_program) <= 0x8000
            result["authored_afuc_sha256"] = hashlib.sha256(native_program).hexdigest()
            write_va(CODEVA, native_program)
        skip = set(fixture["cp_packet"]["argument_registers_dword"])
        for reg, value in fixture["registers_dword"]:
            if reg not in skip:
                regw(reg, value)

        def parity(value):
            return (value.bit_count() & 1) ^ 1

        packet = []
        if native_program is None:
            arguments = fixture["cp_packet"]["payload"]
            header = (0x70000000 | (opcode << 16) | (parity(opcode) << 23) |
                      len(arguments) | (parity(len(arguments)) << 15))
            for prefix in prefix_packets:
                op, data = prefix["opcode"], prefix["payload"]
                prefix_header = (0x70000000 | (op << 16) | (parity(op) << 23) |
                                 len(data) | (parity(len(data)) << 15))
                packet.extend([prefix_header, *data])
            packet.extend(([header] + arguments) * draws)
            write_va(RINGVA, struct.pack("<%dI" % len(packet), *packet))
        for reg, value in ((0x800, RINGVA), (0x801, 0), (0x802, 0x20c),
                           (0x804, SHADOWVA), (0x805, 0), (0x844, 0x6e),
                           (0x830, CODEVA), (0x831, 0), (0x38, 1 << 9),
                           (0x807, len(packet)), (0x808, 1)):
            regw(reg, value)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            r.step(1000000)
            if regr(0x823) or prop("raster-draws") >= draws:
                break
        else:
            raise TimeoutError("native draw did not execute")
        r.step(1000000)
        actual = read_va(int(target["gpu_va_hex"], 16), target["size"])
        (out / "render-target.bin").write_bytes(actual)
        result["render_target_sha256"] = hashlib.sha256(actual).hexdigest()
        result["observed"] = {
            "counters": {name: prop(name) for name in (
                "firmware-steps", "firmware-pc", "firmware-instruction",
                "raster-draws", "raster-fragments", "raster-instructions",
                "raster-color-bytes", "raster-faults", "dma-faults",
                "frontend-issued-draws", "frontend-skipped-draws",
                "frontend-sequence", "frontend-draw-words",
                "context-rollovers", "cache-events")},
            "cp_interrupt": regr(0x823), "rbbm_interrupt": regr(0x201),
            "rbbm_busy": regr(0x210), "ring_rptr": regr(0x806),
            "shadow_rptr": struct.unpack("<I", read_va(SHADOWVA, 4))[0],
        }
        extra_actual = {}
        for name, expected_hex in fixture.get("extra_render_targets", {}).items():
            assert name.isidentifier()
            region = next(item for item in regions if item["name"] == name)
            data = read_va(int(region["gpu_va_hex"], 16), region["size"])
            extra_actual[name] = data
            (out / (name + ".bin")).write_bytes(data)
            expected_bytes = bytes.fromhex(expected_hex)
            check("MRT-full-target-and-padding:" + name,
                  data == expected_bytes, hashlib.sha256(data).hexdigest())
        mrt_fault = fixture.get("expected_mrt_fault")
        expected_fault = fixture.get("expected_fault")
        prefix = fixture.get("fault_prefix")
        if prefix:
            far = r.r(cb + 0x60) | (r.r(cb + 0x64) << 32)
            fsr = r.r(cb + 0x58)
            check("ordered-prefix", actual == prefix["image"])
            check("first-translation-fault", far == fixture["unmapped_page"] and
                  fsr & 0x800001fe == 2, [hex(far), hex(fsr)])
            check("fault-stops-later-bands", prop("raster-draws") == 0 and
                  prop("raster-fragments-attempted") == prefix["pixels"] + 1 and
                  prop("raster-color-bytes") == prefix["pixels"] * 4 and
                  prop("dma-faults") == 1 and prop("raster-faults") == 1)
        elif mrt_fault:
            check("MRT-fault-preserves-actual-prefix",
                  actual == bytes.fromhex(mrt_fault["primary_hex"]))
            check("MRT-SMMU-fault-is-precise",
                  (r.r(cb + 0x60) | (r.r(cb + 0x64) << 32)) ==
                  int(mrt_fault["address"], 16))
            check("MRT-fault-does-not-complete-fragment-or-draw",
                  prop("raster-draws") == 0 and prop("raster-fragments") == 0 and
                  prop("raster-faults") == 1 and prop("dma-faults") == 1)
            check("MRT-fault-retains-actual-write-byte-count",
                  prop("raster-color-bytes") == mrt_fault["color_bytes"])
            check("MRT-fault-retains-busy-state",
                  bool(regr(0x823) & (1 << 5)) and regr(0x210) != 0)
        elif expected_fault:
            check("expected-native-fault",
                  regr(0x823) & expected_fault["cp_interrupt_mask"] ==
                  expected_fault["cp_interrupt_mask"], hex(regr(0x823)))
            check("fault-preserves-entire-target",
                  actual == bytes.fromhex(target["initial_hex"]))
            check("fault-never-publishes-draw-completion",
                  prop("raster-draws") == 0 and
                  prop("raster-fragments") == 0 and
                  prop("raster-color-bytes") == 0)
            check("fault-retains-busy-state", regr(0x210) != 0)
            check("expected-raster-fault-count",
                  prop("raster-faults") == expected_fault["raster_faults"])
            log = (vm / "tcg.log").read_text()
            for text in expected_fault.get("log_contains", []):
                check("fault-reason:" + text, text in log)
            result["expected_fault"] = expected_fault
        elif readonly:
            fsr = r.r(cb + 0x58)
            check("one-permission-fault-without-MULTI",
                  fsr & 0x800001fe == 8, hex(fsr))
            check("SMMU-rejects-RB-color-write", bool(regr(0x823) & (1 << 5)),
                  hex(regr(0x823)))
            check("fault-preserves-entire-target",
                  actual == bytes.fromhex(target["initial_hex"]))
            check("failed-draw-never-completes",
                  prop("raster-draws") == 0 and prop("raster-faults") == 1)
            check("failed-first-byte-writes-no-pixels",
                  prop("raster-color-bytes") == 0)
        else:
            expected = fixture["expected"]
            check("native-VS-FS-produce-exact-RGBA-and-padding",
                  actual == bytes.fromhex(expected["full_render_target_hex"]),
                  result["render_target_sha256"])
            check("native-draw-completes-only-after-shaders-and-stores",
                  prop("raster-draws") == draws and
                  prop("raster-fragments") == expected["fragments_completed"] * draws and
                  prop("raster-instructions") == expected["ir3_instructions"] * draws,
                  {name: prop(name) for name in
                   ("raster-draws", "raster-fragments", "raster-instructions")})
            check("real-color-write-byte-count",
                  prop("raster-color-bytes") == expected["color_bytes_written"] * draws)
            check("draw-does-not-invent-fence",
                  regr(0x201) == 0 and not r.irq.get(0, False))
            if native_program is None:
                check("original-front-end-draws-published-and-consumed",
                      prop("frontend-issued-draws") == draws and
                      prop("frontend-draw-words") == 0 and
                      prop("frontend-sequence") == draws)
                check("original-LABEL-rollovers-are-not-cache-flushes",
                      prop("context-rollovers") == (draws - 1 if label_tracking else 0) and
                      prop("cache-events") == 0)
            check("native-program-returns-to-WAITIN" if native_program is not None
                  else "original-handler-returns-to-WAITIN",
                  regr(0x806) == len(packet) and regr(0x823) == 0 and
                  regr(0x210) == 0)
        result["passed"] = True
    except Exception:
        result["error"] = traceback.format_exc()
    finally:
        if r is not None:
            r.close()
        (out / "result.json").write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps(result, indent=2))
    return result["passed"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--sqe", type=Path, required=True)
    parser.add_argument("--fixture", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--mode", choices=("both", "readwrite", "readonly"),
                        default="both")
    parser.add_argument("--draws", type=int, default=1)
    parser.add_argument("--label-tracking", action="store_true")
    args = parser.parse_args()
    assert 1 <= args.draws <= 64
    args.qemu = args.qemu.resolve(strict=True)
    args.sqe = args.sqe.resolve(strict=True)
    fixture = json.loads(args.fixture.read_text())
    args.out.mkdir(parents=True, exist_ok=False)
    modes = ("readwrite", "readonly") if args.mode == "both" else (args.mode,)
    for mode in modes:
        if not run_case(args.qemu, args.sqe, fixture, args.out / mode,
                        mode == "readonly", draws=args.draws,
                        label_tracking=args.label_tracking):
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
