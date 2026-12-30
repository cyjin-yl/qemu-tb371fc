#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Run fixed NativeMetal IR3 through the actual A650 SQE/SP/SMMU device.

An authored AFUC stream configures the device, loads the unchanged 128-byte
shader, and submits two single-wave workgroups through EVENT/HLSQ/PC. QTest
supplies input bytes and reads guest backing RAM only after execution; it does
not calculate output for a DMA callback. The oracle is the authored AIR formula
out[gid.x] = 3 * gid.x + 7. Both FDL XYZ1 R32_UINT and R16_UINT buffer views are
covered, along with descriptor-read and output-write SMMU faults.

This is not OEM SQE/GMU/ZAP startup, PM4 handler coverage, NativeAdreno/Metal
submission, a rendering/fence test, or physical GPU evidence. Only base slot 0
is used by the fixed shader; slots 1..4 get register/readback coverage. Reset
checks preserve the existing model contract, not a physical reset-value claim.
All receipts must be written outside the source repository. Requires the
dedicated TB371FC QEMU build and AArch64 binutils; launches use model_only.py.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
import time
import traceback

from test_eud_reference import EudRig
from test_ufs_scm_reference import prepare

if not __debug__:
    raise SystemExit("Acceptance checks require assertions; do not use -O.")

REPO = Path(__file__).resolve().parents[2]
SHADER = REPO / "tb371fc/tests/fixtures/nativemetal-a650-compute/a650_compute.ir3.bin"
IR3_SHA256 = "dafa26fa0ef52004950b17c41312c60cfdb77bb15a34de4817d330fa29f05707"
GPU, SMMU, TABLES, MEMORY = 0x03d00000, 0x03da0000, 0x81000000, 0x82000000
CODEVA, RINGVA = 0x1000, 0x2000
SHADERVA, DESCRIPTORVA, OUTPUTVA = 0x123450000, 0x234560000, 0x345670000
HLSQ_BASE0 = 0xb9c0  # The A6xx HLSQ copy of BASE0; both must match.
BASE0, SLOTS, PAGE, GUARD, ELEMENTS = 0xa9e8, 5, 4096, 32, 128
POISON = bytes([0xa5]) * PAGE
CASES = ("registers", "r32-two-workgroups", "r16-two-workgroups",
         "descriptor-unmapped", "output-readonly",
         "sqe-neighbour-before", "sqe-neighbour-after")


def identity(path):
    data = Path(path).read_bytes()
    return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def control(reg, value):
    """Existing A650 native mov(high), or(low), cwrite sequence."""
    return [0x8a020000 | (value >> 16),
            0x30420000 | (value & 0xffff), 0xa8020000 | reg]


def configuration():
    # Fixed compiler reflection and Gen3 indices: see the fixture README and
    # test_adreno_sp_nativemetal.c. Preserve high VA words as well as low words.
    regs = {
        0xa9b0: 0x80000080, 0xa9b1: 0, 0xa9b3: 0,
        0xa9b4: SHADERVA & 0xffffffff, 0xa9b5: SHADERVA >> 32,
        0xa9bb: 0x00400104, 0xa9bc: 1, 0xb987: 0x100,
        0xb990: 1 | (63 << 2), 0xb991: ELEMENTS, 0xb992: 0,
        0xb993: 1, 0xb994: 0, 0xb995: 1, 0xb996: 0,
        0xb997: 0x00fcfcc0, 0xb998: 0xfc,
        0xb999: 2, 0xb99a: 1, 0xb99b: 1,
    }
    for slot in range(SLOTS):
        # Only slot 0 is dereferenced; other slots test independent storage.
        address = DESCRIPTORVA + slot * PAGE
        for base in (BASE0, HLSQ_BASE0):
            regs[base + 2 * slot] = (address & 0xffffffff) | 3
            regs[base + 2 * slot + 1] = address >> 32
    return regs


def descriptor(element_bytes):
    # Independent encoding from pinned Mesa a6xx_descriptors.xml / fd6_view.cc,
    # also documented by the fixed fixture. FDL's XYZ1 swizzle is 0xa880.
    words = [0] * 16
    words[0] = ((0x4b if element_bytes == 4 else 0x18) << 22) | 0xa880
    words[1] = ELEMENTS * 4 // element_bytes
    words[2] = (4 << 29) | ((GUARD // element_bytes) << 16) | (1 << 4)
    words[4], words[5] = OUTPUTVA & 0xffffffff, OUTPUTVA >> 32
    return struct.pack("<16I", *words)


def program(neighbour=None):
    words = [0x016dc093]  # Authored A650 version-bearing NOP.
    for reg, value in configuration().items():
        words += control(0x24, reg) + control(0x25, value)
    if neighbour is not None:
        words += control(0x24, neighbour) + control(0x25, 0xdecafbad)
    # LOAD_STATE6_FRAG: CS_SHADER, ST6_SHADER, SS6_INDIRECT, one 128B block.
    for reg, value in ((0xb9a1, SHADERVA & 0xffffffff),
                       (0xb9a2, SHADERVA >> 32), (0xb9a0, 0x760000)):
        words += control(0x24, reg) + control(0x25, value)
    # Same native encodings/order as test_adreno_a650_raster_afuc.py, with a
    # compute event and DISPATCH instead of DRAW. This is not CP_EXEC_CS PM4.
    words += [0x8b1d00e7, 0x881f0003,   # EVENT_CMD compute
              0x881dd600, 0x881f0000,   # CP_EVENT_START
              0x881dbb01, 0x881f0000,   # HLSQ_DISPATCH_CMD
              0x881d9841, 0x881f0000,   # PC_DISPATCH_CMD -> real SP
              0x881dbb02, 0x881f0005,   # HLSQ_EVENT_CMD completion stage
              0x881d9842, 0x881f0005,   # PC_EVENT_CMD completion stage
              0x881dd601, 0x881f0000,   # CP_EVENT_END
              0xd8000000, 0x981f0806]   # WAITIN, blocked mov $01,$data
    return words


def guarded_launcher(qemu, out):
    # EudRig accepts an executable path. Keep its shared transport unchanged
    # while requiring the normal model-only validation before every launch.
    wrapper = out / "model-only-qemu"
    guard = REPO / "tb371fc/scripts/model_only.py"
    wrapper.write_text(
        f"#!{sys.executable}\nimport os, sys\n"
        f"os.execv({sys.executable!r}, [{sys.executable!r}, '-B', "
        f"{str(guard)!r}, {str(qemu)!r}, *sys.argv[1:]])\n")
    wrapper.chmod(0o700)
    return wrapper


def setup_memory(r, shader, desc, *, descriptor_mapped, output_readonly):
    # Three-level, 4KiB AArch64 tables. Non-identity >4GiB IOVAs ensure shader,
    # descriptor and output traffic cannot pass by using guest-physical DMA.
    pages = {va: MEMORY + i * PAGE for i, va in enumerate(
        (CODEVA, RINGVA, SHADERVA, DESCRIPTORVA, OUTPUTVA))}
    tables = {(): (TABLES, bytearray(PAGE))}
    for va, pa in pages.items():
        r.write(pa, POISON if va == OUTPUTVA else bytes(PAGE))
        if va == DESCRIPTORVA and not descriptor_mapped:
            continue
        indices = ((va >> 30) & 511, (va >> 21) & 511, (va >> 12) & 511)
        for depth in range(2):
            key = indices[:depth + 1]
            if key not in tables:
                child = TABLES + len(tables) * PAGE
                tables[key] = (child, bytearray(PAGE))
                struct.pack_into("<Q", tables[indices[:depth]][1],
                                 indices[depth] * 8, child | 3)
        readonly = va in (SHADERVA, DESCRIPTORVA) or (
            va == OUTPUTVA and output_readonly)
        struct.pack_into("<Q", tables[indices[:2]][1], indices[2] * 8,
                         pa | (0x7c3 if readonly else 0x743))
    for pa, data in tables.values():
        r.write(pa, data)
    r.write(pages[SHADERVA], shader)
    r.write(pages[DESCRIPTORVA], desc)
    cb = SMMU + 0xa000
    for address, value in (
        (SMMU + 0x1008, 1 << 16), (SMMU + 0x1808, 1),
        (cb + 0x10, 5 | (7 << 15)),
        (cb + 0x30, 25 | (1 << 8) | (1 << 10) | (3 << 12))):
        r.w(address, value)
    r.write(cb + 0x20, struct.pack("<Q", TABLES))
    for address, value in (
        (cb + 0x38, 0xff), (cb, 1 | 2 | (1 << 5) | (1 << 6)),
        (SMMU + 0x800, 0x80000000), (SMMU + 0xc00, 2),
        (SMMU, 0x200436)):
        r.w(address, value)
    return pages


def run_case(launcher, shader, name, out):
    out.mkdir()
    result = {"name": name, "passed": False, "checks": [],
              "qemu_device_execution": False}
    r = None

    def check(label, condition, detail=None):
        row = {"name": label, "passed": bool(condition), "detail": detail}
        result["checks"].append(row)
        assert condition, row

    def prop(key):
        return r.monitor("qom-get", {"path": "/machine/adreno-a650",
                                     "property": key})

    def regw(reg, value):
        r.w(GPU + reg * 4, value)

    def regr(reg):
        return r.r(GPU + reg * 4)

    try:
        payload, result["mailbox_build"] = prepare(out)
        vm = out / "vm"
        vm.mkdir()
        r = EudRig(launcher, vm, payload, enabled=False,
                   extra_args=("-global", "qcom-adreno-a650.sp-backend=cpu"))
        result["command"] = r.cmd
        result["qemu_version"] = r.monitor("query-version")
        result["device_properties"] = {"sp-backend": prop("sp-backend")}
        check("actual-device-uses-CPU-SP", result["device_properties"] ==
              {"sp-backend": "cpu"})
        r.command("irq_intercept_out /machine/adreno-a650 sysbus-irq")
        result["qemu_device_execution"] = True
        if name == "registers":
            expected = {BASE0 + i: 0x10203040 + i * 0x01010101
                        for i in range(2 * SLOTS)}
            expected |= {HLSQ_BASE0 + i: 0x50607080 + i * 0x01010101
                         for i in range(2 * SLOTS)}
            # Every bit of the a6xx.xml fields of the per-job compute state.
            expected |= {0xa9b2: 0, 0xa9b6: 0xff0000ff, 0xa9b7: 0xffffffe0,
                         0xa9b8: 0x1ffff, 0xa9b9: 0x8003ffff, 0xa9ba: 0xff,
                         0xa9bd: 0x7ffff, 0xaa00: 0x7f, 0xab00: 0xf,
                         0xbb11: 1}
            for reg, value in expected.items():
                regw(reg, value)
            check("all-five-pairs-have-independent-readback",
                  {reg: regr(reg) for reg in expected} == expected)
            check("all-five-pairs-are-known", prop("unknown-reads") == 0 and
                  prop("unknown-writes") == 0)
            # A bit outside those fields is refused and changes nothing.
            refused = {0xa9b2: 1, 0xa9b6: 0x100, 0xa9b7: 0x10,
                       0xa9b9: 0x40000, 0xa9ba: 0x100, 0xa9bd: 0x80000,
                       0xaa00: 0x80, 0xab00: 0x10, 0xbb11: 2,
                       0xbb08: 0x100000}
            before = prop("unknown-writes")
            for reg, value in refused.items():
                regw(reg, value)
            check("bits-outside-the-fields-are-refused",
                  prop("unknown-writes") == before + len(refused))
            for reg in (BASE0 - 1, BASE0 + 2 * SLOTS):
                before = [prop("unknown-reads"), prop("unknown-writes")]
                regw(reg, 0xdecafbad)
                regr(reg)  # QTest may not expose MEMTX_ERROR: use counters.
                after = [prop("unknown-reads"), prop("unknown-writes")]
                check(f"unknown-neighbour-{reg:x}-rejected",
                      after == [value + 1 for value in before], [before, after])
            check("neighbours-cannot-alias-known-slots",
                  {reg: regr(reg) for reg in expected} == expected)
            regw(0x43, 1)
            regw(0x43, 0)
            check("existing-model-reset-clears-register-array",
                  all(regr(reg) == 0 for reg in expected))
            check("register-writes-do-not-dispatch-or-interrupt",
                  prop("sp-dispatches") == 0 and regr(0x823) == 0 and
                  regr(0x201) == 0 and regr(0x210) == 0 and
                  not r.irq.get(0, False))
        else:
            values = r.smc([0x42000c1b, 4, 0xffff0002, 0xffffffff,
                            0xffffffff, 0xffffffff, 0, 0])
            check("real-TCG-SMC-selects-CB2", values[0] == 0)
            desc = descriptor(2 if name == "r16-two-workgroups" else 4)
            result["descriptor_hex"] = desc.hex()
            pages = setup_memory(r, shader, desc,
                descriptor_mapped=name != "descriptor-unmapped",
                output_readonly=name == "output-readonly")
            neighbour = {"sqe-neighbour-before": BASE0 - 1,
                         "sqe-neighbour-after": BASE0 + 2 * SLOTS}.get(name)
            words = program(neighbour)
            code = struct.pack(f"<{len(words)}I", *words)
            check("authored-program-fits-mapped-page", len(code) <= PAGE)
            r.write(pages[CODEVA], code)
            result["authored_afuc"] = {
                "bytes": len(code), "sha256": hashlib.sha256(code).hexdigest(),
                "waitin_pc": len(words) - 1,
            }
            for reg, value in ((0x800, RINGVA), (0x801, 0), (0x802, 0x20c),
                               (0x844, 0x6e), (0x830, CODEVA), (0x831, 0),
                               (0x38, 1 << 9), (0x807, 0), (0x808, 1)):
                regw(reg, value)
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                r.step(1000000)
                if regr(0x823) or prop("firmware-pc") == len(words) - 1:
                    break
            else:
                raise TimeoutError("authored compute did not reach WAITIN/fault")
            counters = {key: prop(key) for key in (
                "firmware-pc", "firmware-steps", "unknown-reads",
                "unknown-writes", "sp-dispatches", "sp-invocations",
                "sp-instructions", "sp-faults", "sp-global-bytes-written",
                "dma-faults", "raster-draws", "cache-events")}
            result["counters"] = counters
            result["cp_interrupt"] = regr(0x823)
            result["rbbm_interrupt"] = regr(0x201)
            result["rbbm_busy"] = regr(0x210)
            result["smmu_fault"] = {
                "fsr": r.r(SMMU + 0xa058),
                "far": r.r(SMMU + 0xa060) | (r.r(SMMU + 0xa064) << 32),
                "fsynr0": r.r(SMMU + 0xa068),
            }
            actual = r.read(pages[OUTPUTVA], PAGE)
            (out / "output-page.bin").write_bytes(actual)
            result["output_sha256"] = hashlib.sha256(actual).hexdigest()
            known = configuration()
            check("SQE-programs-all-five-base-pairs",
                  all(regr(reg) == known[reg]
                      for reg in range(BASE0, BASE0 + 2 * SLOTS)))
            check("no-unknown-register-reads", counters["unknown-reads"] == 0)
            check("no-raster-or-cache-completion",
                  counters["raster-draws"] == 0 and counters["cache-events"] == 0)
            if name in ("r32-two-workgroups", "r16-two-workgroups"):
                expected = bytearray(POISON)
                for i in range(ELEMENTS):
                    struct.pack_into("<I", expected, GUARD + i * 4, 3 * i + 7)
                check("all-128-source-formula-words-and-full-page-guards",
                      actual == expected)
                check("two-workgroups-complete-native-compute",
                      counters["sp-dispatches"] == 1 and
                      counters["sp-invocations"] == ELEMENTS and
                      counters["sp-instructions"] > 0 and
                      counters["sp-global-bytes-written"] == ELEMENTS * 4)
                check("no-fault-or-unknown-register-write",
                      all(counters[key] == 0 for key in
                          ("sp-faults", "dma-faults", "unknown-writes")))
                check("full-event-sequence-returns-to-WAITIN-idle",
                      counters["firmware-pc"] == len(words) - 1 and
                      result["rbbm_busy"] == 0 and regr(0x806) == 0)
                check("compute-does-not-invent-fence-or-IRQ",
                      result["cp_interrupt"] == 0 and
                      result["rbbm_interrupt"] == 0 and not r.irq.get(0, False))
            else:
                check("failed-work-preserves-entire-output-page", actual == POISON)
                check("failed-work-never-completes-compute",
                      counters["sp-dispatches"] == 0 and
                      counters["sp-invocations"] == 0 and
                      counters["sp-global-bytes-written"] == 0)
                if neighbour is not None:
                    check("SQE-neighbour-rejection-is-explicit-ucode-fault",
                          result["cp_interrupt"] == 2 and
                          counters["unknown-writes"] == 1 and
                          counters["sp-faults"] == 0 and counters["dma-faults"] == 0)
                else:
                    check("actual-SMMU-callback-fault-stops-SP",
                          result["cp_interrupt"] == 1 << 5 and
                          counters["sp-faults"] == 1 and
                          counters["dma-faults"] >= 1 and
                          counters["unknown-writes"] == 0)
                    fault = result["smmu_fault"]
                    if name == "descriptor-unmapped":
                        check("SMMU-fault-is-descriptor-translation-read",
                              fault["far"] == DESCRIPTORVA and
                              bool(fault["fsr"] & (1 << 1)) and
                              not fault["fsynr0"] & (1 << 4), fault)
                    else:
                        check("SMMU-fault-is-first-output-permission-write",
                              fault["far"] == OUTPUTVA + GUARD and
                              bool(fault["fsr"] & (1 << 3)) and
                              bool(fault["fsynr0"] & (1 << 4)), fault)
                check("only-the-error-interrupt-is-present-and-engine-not-idle",
                      result["rbbm_interrupt"] == 1 << 9 and
                      result["rbbm_busy"] != 0 and r.irq.get(0, False))
        result["passed"] = True
    except Exception:
        result["error"] = traceback.format_exc()
    finally:
        if r is not None:
            r.close()
            result["qemu_exit_code"] = r.p.returncode
            if r.p.returncode != 0:
                result["passed"] = False
                result["error"] = result.get("error", "") + (
                    f"QEMU exited with {r.p.returncode}\n")
        (out / "result.json").write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps({"case": name, "passed": result["passed"],
                          "error": result.get("error")}), flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--qemu-sha256", help="Require this dedicated QEMU ELF digest")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    qemu, out = args.qemu.resolve(strict=True), args.out.resolve()
    if out == REPO or REPO in out.parents:
        parser.error("--out must be outside the source repository")
    with qemu.open("rb") as binary:
        if binary.read(4) != b"\x7fELF":
            parser.error("--qemu must name the actual dedicated QEMU ELF")
    qemu_id = identity(qemu)
    if args.qemu_sha256 and qemu_id["sha256"] != args.qemu_sha256:
        parser.error("QEMU ELF SHA256 mismatch")
    if identity(SHADER) != {"bytes": 128, "sha256": IR3_SHA256}:
        parser.error("fixed NativeMetal shader bytes do not match")
    out.mkdir(parents=True, exist_ok=False)
    launcher = guarded_launcher(qemu, out)
    report = {
        "schema": "adreno-nativemetal-device/v1", "passed": False,
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "scope": "authored-SQE-through-A650-device-SP-IR3-and-real-SMMU",
        "qemu": {"path": str(qemu), "before": qemu_id},
        "shader": identity(SHADER), "launcher": identity(launcher),
        "qemu_device_execution": False, "oem_firmware_boot_tested": False,
        "pm4_handler_tested": False, "physical_gpu_tested": False,
        "active_SP_migration_tested": False,
        "sources": {str(path.relative_to(REPO)): identity(path) for path in (
            Path(__file__).resolve(), REPO / "tb371fc/scripts/model_only.py",
            REPO / "hw/arm/qcom-adreno-a650.c",
            REPO / "hw/arm/qcom-adreno-sqe.c",
            REPO / "hw/arm/arm-smmuv2.c",
            REPO / "hw/display/qcom-adreno-sp.c",
            REPO / "hw/display/qcom-adreno-ir3.c",
            REPO / "tb371fc/tests/test_eud_reference.py",
            REPO / "tb371fc/tests/test_ufs_scm_reference.py",
            REPO / "tb371fc/tests/test_ufs_sm8250.py",
            REPO / "tb371fc/tests/test_ufs_migration.py",
        )},
    }
    state = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO,
                           capture_output=True, text=True, check=False)
    report["source_head"] = state.stdout.strip() if state.returncode == 0 else None
    report["cases"] = [run_case(launcher, SHADER.read_bytes(), name, out / name)
                       for name in CASES]
    report["qemu_device_execution"] = any(
        case["qemu_device_execution"] for case in report["cases"])
    report["qemu"]["after"] = identity(qemu)
    report["qemu"]["unchanged"] = report["qemu"]["after"] == qemu_id
    report["passed"] = report["qemu"]["unchanged"] and all(
        case["passed"] for case in report["cases"])
    report["finished_utc"] = datetime.now(timezone.utc).isoformat()
    (out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({"passed": report["passed"], "cases": [
        {"name": case["name"], "passed": case["passed"]}
        for case in report["cases"]]}, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
