#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Negative and staging tests for native SQE register streams on the A650 device.

Authored AFUC performs real control/register writes through the SQE. These
tests deliberately stop before raster execution or submit incomplete work.
An accepted descriptor must retain the source values and remain busy; errors
must not alias a direct MMIO register or generate shader/color completion.
"""
import argparse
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
CODEVA, RINGVA = 0x1000, 0x2000


def control(reg, value):
    return [0x8a020000 | (value >> 16),
            0x30420000 | (value & 0xffff), 0xa8020000 | reg]


def triplet(count=3):
    code = control(0x24, 0x309e0b)
    for value in (0x4084, 1, 3)[:count]:
        code += control(0x25, value)
    return code


def cases():
    guard = {0x9e0b: 0xe001, 0x9e0c: 0xe002, 0x9e0d: 0xe003}
    draws = {"frontend-draw-words": 0, "frontend-issued-draws": 0,
             "frontend-skipped-draws": 0, "frontend-sequence": 0}

    def case(name, code, fault=False, pending=0, issued=0, skipped=0,
             sequence=0, seeds=None, registers=None):
        expected = dict(draws, **{
            "frontend-draw-words": pending, "frontend-issued-draws": issued,
            "frontend-skipped-draws": skipped, "frontend-sequence": sequence,
        })
        return {"name": name, "code": code, "fault": fault, "expected": expected,
                "seeds": seeds or guard, "registers": registers or seeds or guard,
                "busy": fault or bool(pending)}

    fixed = control(0x24, 0x100883)
    for v in (0x1111, 0x2222, 0x3333):
        fixed += control(0x25, v)
    yield case("fixed-port-preserves-neighbours", fixed,
               seeds={0x883: 0, 0x884: 0xaaaa, 0x885: 0xbbbb},
               registers={0x883: 0x3333, 0x884: 0xaaaa, 0x885: 0xbbbb})
    yield case("published-draw-awaits-execution",
               triplet() + control(0x5c, 0x30),
               pending=3, issued=1, sequence=1)
    yield case("out-of-order-triplet",
               triplet(1) + control(0x24, 0x309e0d) + control(0x25, 3),
               fault=True, pending=1)
    yield case("partial-draw-cannot-publish",
               triplet(1) + control(0x5c, 0x30), fault=True, pending=1)
    draw_commands = [0x8b1d00e7, 0x881f0002,   # EVENT_CMD draw
                     0x881dd600, 0x881f0000,   # CP_EVENT_START state 0
                     0x881dbb00, 0x881f0000,   # HLSQ_DRAW_CMD
                     0x881d9840, 0x881f0000]   # PC_DRAW_CMD
    yield case("unpublished-draw-cannot-execute",
               triplet() + draw_commands, fault=True, pending=3)
    yield case("unknown-mode-does-not-alias",
               control(0x24, 0x200883) + control(0x25, 0x1234),
               fault=True, seeds={0x883: 0x55aa, 0x884: 0xa55a})
    yield case("skipped-sequence-batches",
               control(0x5c, 0x20) + control(0x5c, 0xff20) +
               control(0x5c, 0x220), skipped=258, sequence=258)
    yield case("unsupported-preempt-reset",
               control(0x5c, 0x40), fault=True)


def run_case(qemu, test, out):
    out.mkdir(parents=True, exist_ok=False)
    result = {"name": test["name"], "passed": False,
              "scope": "authored native AFUC front-end ordering/error checks"}
    r = None

    def prop(name):
        return r.monitor("qom-get", {"path": "/machine/adreno-a650",
                                    "property": name})

    def write64(address, value):
        r.write(address, struct.pack("<Q", value))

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
        assert values[0] == 0
        r.write(TABLES, bytes(0x3000))
        write64(TABLES, TABLES + 0x1000 | 3)
        write64(TABLES + 0x1000, TABLES + 0x2000 | 3)
        for va in (CODEVA, RINGVA):
            write64(TABLES + 0x2000 + (va >> 12) * 8, MEMORY + va | 0x743)
            r.write(MEMORY + va, bytes(0x1000))
        cb = SMMU + 0xa000
        for address, value in (
            (SMMU + 0x1008, 1 << 16), (SMMU + 0x1808, 1),
            (cb + 0x10, 5 | (7 << 15)),
            (cb + 0x30, 25 | (1 << 8) | (1 << 10) | (3 << 12))):
            r.w(address, value)
        write64(cb + 0x20, TABLES)
        for address, value in (
            (cb + 0x38, 0xff), (cb, 1 | 2 | (1 << 5) | (1 << 6)),
            (SMMU + 0x800, 0x80000000), (SMMU + 0xc00, 2),
            (SMMU, 0x200436)):
            r.w(address, value)

        words = test["code"] + [0xd8000000, 0x981f0806]
        r.write(MEMORY + CODEVA, struct.pack("<%dI" % len(words), *words))
        for reg, value in test["seeds"].items():
            regw(reg, value)
        for reg, value in ((0x800, RINGVA), (0x801, 0), (0x802, 0x20c),
                           (0x844, 0x6e), (0x830, CODEVA), (0x831, 0),
                           (0x38, 1 << 9), (0x807, 0), (0x808, 1)):
            regw(reg, value)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            r.step(1000000)
            if regr(0x823) or prop("firmware-pc") == len(words) - 1:
                break
        else:
            raise TimeoutError("native front-end test did not stop")
        properties = tuple(test["expected"]) + (
            "firmware-steps", "firmware-pc", "raster-draws",
            "raster-fragments", "raster-instructions", "raster-color-bytes",
            "raster-faults", "dma-faults", "sp-dispatches", "context-rollovers")
        observed = {key: prop(key) for key in properties}
        result["observed"] = observed
        result["registers"] = {hex(reg): regr(reg) for reg in test["registers"]}
        result["cp_interrupt"] = regr(0x823)
        result["rbbm_interrupt"] = regr(0x201)
        result["rbbm_busy"] = regr(0x210)
        assert result["cp_interrupt"] == (2 if test["fault"] else 0)
        assert result["rbbm_interrupt"] == (512 if test["fault"] else 0)
        assert bool(result["rbbm_busy"]) == test["busy"]
        for key, value in test["expected"].items():
            assert observed[key] == value, (key, observed[key], value)
        for reg, value in test["registers"].items():
            assert result["registers"][hex(reg)] == value, hex(reg)
        for key in ("raster-draws", "raster-fragments", "raster-instructions",
                    "raster-color-bytes", "raster-faults", "dma-faults",
                    "sp-dispatches", "context-rollovers"):
            assert observed[key] == test.get("completion_overrides", {}).get(key, 0), (key, observed[key])
        result["passed"] = True
    except Exception:
        result["error"] = traceback.format_exc()
    finally:
        if r is not None:
            r.close()
        (out / "result.json").write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps({"case": test["name"], "passed": result["passed"],
                          "error": result.get("error")}), flush=True)
    return result


BASE_CASES = list(cases())
def cases():
    import copy
    def mk(name, code, *, fault=False, pending=0, issued=0, skipped=0, sequence=0, rolls=0):
        test=copy.deepcopy(BASE_CASES[1])
        test.update(name=name,code=code,fault=fault,busy=fault or bool(pending))
        test["expected"]={"frontend-draw-words":pending,"frontend-issued-draws":issued,
                          "frontend-skipped-draws":skipped,"frontend-sequence":sequence}
        test["completion_overrides"]={"context-rollovers":rolls}
        return test
    # Actual native CREAD must fault, even after a valid write to the control.
    yield mk("draw-control-read-fails-closed",control(0x5c,0x20)+[0xb802005c],
             fault=True,skipped=1,sequence=1)
    test=mk("reserved-descriptor-preserves-prefix",
            control(0x24,0x883)+control(0x25,0xbeef)+
            control(0x24,0x400884)+control(0x25,0x1234),fault=True)
    test["seeds"]={0x883:0x1111,0x884:0xaaaa,0x885:0xbbbb}
    test["registers"]={0x883:0xbeef,0x884:0xaaaa,0x885:0xbbbb}
    yield test
    def reg_write(reg,value):
        return control(0x24,reg)+control(0x25,value)
    label=[0x8b1d00e7,0x881f0001]
    for reg,value in [(0xd600,0),(0xbb02,0x3f),(0x9842,0x3f),
                      (0xbb02,5),(0x9842,5),(0xd601,0)]:
        label+=reg_write(reg,value)
    yield mk("label-keeps-published-draw-pending",
             triplet()+control(0x5c,0x30)+label,pending=3,issued=1,sequence=1,rolls=1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    results = [run_case(args.qemu.resolve(strict=True), case, args.out / case["name"])
               for case in cases()]
    summary = {"passed": all(x["passed"] for x in results),
               "cases": [{"name": x["name"], "passed": x["passed"]} for x in results]}
    import hashlib
    summary["qemu_sha256"]=hashlib.sha256(args.qemu.read_bytes()).hexdigest()
    summary["script_sha256"]=hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    (args.out / "result.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
