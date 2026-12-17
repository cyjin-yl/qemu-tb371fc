#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""RETIRED historical CP_EXEC_CS -> IR3 -> host Vulkan diagnostic.

Host graphics forwarding is prohibited. This source is retained as history;
its entry points refuse execution. Use the software A650 model tests.

The same guest shader runs with two variable input pages, a read-only output
page, and a store crossing into a read-only page. All output bytes come from
the native program. The test never calls the Vulkan helper protocol directly.

An externally supplied original SQE image provides the CP_EXEC_CS handler.
As in test_adreno_a650_native.py, a diagnostic bootstrap selects that original
handler; this does not exercise secure firmware startup or Android graphics.
No original firmware is distributed with the test. A real non-CPU Vulkan
device must finish both integer blocks; no software fallback is accepted.
"""
from __future__ import annotations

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


G, S, T, P = 0x03D00000, 0x03DA0000, 0x81000000, 0x82000000
CODEVA, RINGVA, SHADOWVA = 0x1000, 0x10000, 0x20000
OUTPAGE, INPUTVA, SHADERVA = 0x21000, 0x23000, 0x30000
OUTVA = OUTPAGE + 0xFFE
PAGE = 0x1000

# Native words checked with Mesa 25.1.9 ir3-disasm (-c 0x06050002).
# Only addresses are immediate; both ADD/XOR operands come from guest LDG.
SHADER_WORDS = (
    0x204CC00200023000,  # mov.u32u32 r0.z, INPUTVA
    0x204CC00300000000,  # mov.u32u32 r0.w, 0
    0x204CC00600021FFE,  # mov.u32u32 r1.z, OUTVA
    0x204CC00700000000,  # mov.u32u32 r1.w, 0
    0xC006002102808001,  # ldg.u32 r8.y, g[r0.z], 2
    0x4210002300220021,  # add.u r8.w, r8.y, r8.z
    0x43F0002200220021,  # xor.b r8.z, r8.y, r8.z
    0x200CC02100000023,  # mov.u32u32 r8.y, r8.w
    0xC0C60D0002800042,  # stg.u32 g[r1.z], r8.y, 2
    0x0300000000000000,  # end
)
SHADER = struct.pack("<10Q", *SHADER_WORDS).ljust(128, b"\0")
GUARD = bytes([0xA5]) * PAGE + bytes([0x5A]) * PAGE

COUNTERS = (
    "sp-dispatches", "sp-invocations", "sp-instructions", "sp-faults",
    "sp-global-bytes-read", "sp-global-bytes-written",
    "sp-vulkan-blocks", "sp-vulkan-instructions",
    "sp-vulkan-memory-instructions", "sp-vulkan-failures",
    "sp-vulkan-vendor", "sp-vulkan-device", "sp-vulkan-device-type",
)


def pkt7(opcode, count):
    def parity(value):
        return (value.bit_count() & 1) ^ 1
    return (0x70000000 | opcode << 16 | parity(opcode) << 23 |
            count | parity(count) << 15)


def run_case(args, out, name, inputs, expected_words, denied_page):
    raise RuntimeError("Retired: host Vulkan forwarding is prohibited on TB371FC")
    out.mkdir(parents=True, exist_ok=False)
    result = {
        "passed": False, "case": name, "checks": [],
        "input_words": [hex(x) for x in inputs],
        "expected_words": [hex(x) for x in expected_words],
        "shader_sha256": hashlib.sha256(SHADER).hexdigest(),
        "denied_page": hex(denied_page) if denied_page is not None else None,
    }
    rig = None

    def check(label, condition, detail=None):
        row = {"name": label, "passed": bool(condition)}
        if detail is not None:
            row["detail"] = detail
        result["checks"].append(row)
        if not condition:
            raise AssertionError(row)

    def q64(address, value):
        rig.write(address, struct.pack("<Q", value))

    def regw(register, value):
        rig.w(G + register * 4, value)

    def regr(register):
        return rig.r(G + register * 4)

    def prop(name):
        return rig.monitor("qom-get", {
            "path": "/machine/adreno-a650", "property": name,
        })

    try:
        payload, _ = prepare(out)
        vm = out / "vm"
        vm.mkdir()
        rig = EudRig(args.qemu, vm, payload, enabled=False, extra_args=(
            "-global", "qcom-adreno-a650.sp-backend=vulkan",
            "-global", "qcom-adreno-a650.vulkan-socket=" + str(args.socket),
        ))
        result["qemu_command"] = rig.cmd
        rig.command("irq_intercept_out /machine/adreno-a650 sysbus-irq")
        check("vulkan-backend-explicitly-selected", prop("sp-backend") == "vulkan")
        values = rig.smc([0x42000C1B, 4, 0xFFFF0002,
                          0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0, 0])
        check("actual-SMC-selects-CB2", values[0] == 0)

        # Actual SID0 page tables. Only the selected output PTE is read-only.
        rig.write(T, bytes(0x3000))
        q64(T, (T + 0x1000) | 3)
        q64(T + 0x1000, (T + 0x2000) | 3)
        pages = (list(range(CODEVA, CODEVA + 0x8000, PAGE)) +
                 list(range(RINGVA, RINGVA + 0x8000, PAGE)) +
                 [SHADOWVA, OUTPAGE, OUTPAGE + PAGE, INPUTVA, SHADERVA])
        for va in pages:
            flags = 0x7C3 if va == denied_page else 0x743
            q64(T + 0x2000 + (va >> 12) * 8, (P + va) | flags)
        cb = S + 0xA000
        rig.w(S + 0x1008, 1 << 16)
        rig.w(S + 0x1808, 1)
        rig.w(cb + 0x10, 5 | 7 << 15)
        rig.w(cb + 0x30, 25 | 1 << 8 | 1 << 10 | 3 << 12)
        q64(cb + 0x20, T)
        rig.w(cb + 0x38, 0xFF)
        rig.w(cb, 1 | 2 | 1 << 5 | 1 << 6)
        rig.w(S + 0x800, 0x80000000)
        rig.w(S + 0xC00, 2)
        rig.w(S, 0x200436)

        data = args.sqe.read_bytes()
        result["sqe_sha256"] = hashlib.sha256(data).hexdigest()
        check("SQE-file-fits-mapped-instruction-pages",
              0x20 < len(data) <= 0x8004 and len(data) % 4 == 0)
        fw = list(struct.unpack("<%dI" % ((len(data) - 4) // 4), data[4:]))
        value = fw[1]
        table = ((value << 8 | value >> 24) & 0xFFFFFFFF) >> 6
        check("SQE-dispatch-table-bounds",
              table % 4 == 0 and table // 4 + 0x33 < len(fw))
        pc = fw[table // 4 + 0x33]
        check("original-CP_EXEC_CS-handler-bounds", 6 <= pc < len(fw), hex(pc))
        result["original_handler_pc"] = hex(pc)
        # Diagnostic entry only. The external firmware file is never modified.
        fw[:6] = [0x88020033, 0xA8020060, 0x88020000 | pc,
                  0xA8020061, 0xD8000000, 0x981F0806]
        rig.write(P + CODEVA, struct.pack("<%dI" % len(fw), *fw))
        rig.write(P + RINGVA, bytes(0x8000))
        rig.write(P + SHADOWVA, bytes(PAGE))
        rig.write(P + OUTPAGE, GUARD)
        input_page = struct.pack("<2I", *inputs) + bytes([0x3C]) * (PAGE - 8)
        rig.write(P + INPUTVA, input_page)
        rig.write(P + SHADERVA, SHADER)

        # One native compute invocation, one 128-byte indirect shader load.
        registers = {
            0xA9B0: 0x00421000, 0xA9B1: 1, 0xA9B3: 0,
            0xA9B4: SHADERVA, 0xA9B5: 0,
            0xA9BB: 0x00200100, 0xA9BC: 1, 0xB987: 0x100,
            0xB990: 1, 0xB991: 1, 0xB992: 0, 0xB993: 1,
            0xB994: 0, 0xB995: 1, 0xB996: 0,
            0xB997: 0xFCFCFCFC, 0xB998: 0xFC,
        }
        for register, value in registers.items():
            regw(register, value)
        regw(0xB9A1, SHADERVA)
        regw(0xB9A2, 0)
        regw(0xB9A0, 1 << 22 | 13 << 18 | 2 << 16)

        packet = [pkt7(0x33, 4), 0, 1, 1, 1]
        rig.write(P + RINGVA, struct.pack("<5I", *packet))
        for register, value in (
            (0x800, RINGVA), (0x801, 0), (0x802, 0x20C),
            (0x804, SHADOWVA), (0x805, 0), (0x844, 0x6E),
            (0x830, CODEVA), (0x831, 0), (0x38, 1 << 9),
            (0x807, len(packet)), (0x808, 1),
        ):
            regw(register, value)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            rig.step(1000000)
            if regr(0x823) or prop("sp-dispatches"):
                break
        else:
            raise TimeoutError("native Vulkan dispatch did not execute")
        rig.step(1000000)

        counters = {name: prop(name) for name in COUNTERS}
        result["counters"] = counters
        check("actual-requested-discrete-Vulkan-device", (
            counters["sp-vulkan-vendor"] == args.expect_vendor and
            counters["sp-vulkan-device"] == args.expect_device and
            counters["sp-vulkan-device-type"] == 2), counters)
        check("both-native-integer-blocks-finished-on-GPU", (
            counters["sp-vulkan-blocks"] == 2 and
            counters["sp-vulkan-instructions"] == 7 and
            counters["sp-vulkan-failures"] == 0), counters)
        check("native-LDG-read-both-runtime-operands",
              counters["sp-global-bytes-read"] == 8)

        actual = rig.read(P + OUTPAGE, len(GUARD))
        (out / "actual-output.bin").write_bytes(actual)
        result["actual_output_bytes"] = actual[0xFFE:0x1006].hex()
        result["actual_output_sha256"] = hashlib.sha256(actual).hexdigest()
        written = 8 if denied_page is None else (0 if denied_page == OUTPAGE else 2)
        expected = bytearray(GUARD)
        expected[0xFFE:0xFFE + written] = struct.pack("<2I", *expected_words)[:written]
        check("only-permitted-native-STG-prefix-changed-memory", actual == expected,
              {"written_bytes": written, "observed": result["actual_output_bytes"]})
        check("native-byte-DMA-count", counters["sp-global-bytes-written"] == written)
        check("guest-input-page-unchanged", rig.read(P + INPUTVA, PAGE) == input_page)
        check("same-native-shader-remains-in-guest-RAM",
              rig.read(P + SHADERVA, len(SHADER)) == SHADER)

        fsr = rig.r(cb + 0x58)
        far = rig.r(cb + 0x60) | rig.r(cb + 0x64) << 32
        fsynr = rig.r(cb + 0x68)
        result["smmu_fault"] = {"fsr": hex(fsr), "far": hex(far),
                                "fsynr0": hex(fsynr)}
        if denied_page is None:
            check("all-native-instructions-END-before-completion", (
                counters["sp-dispatches"] == 1 and counters["sp-invocations"] == 1 and
                counters["sp-instructions"] == 10 and counters["sp-faults"] == 0 and
                counters["sp-vulkan-memory-instructions"] == 2), counters)
            check("SMMU-no-context-fault", fsr & 0x1FE == 0, result["smmu_fault"])
            check("CP-consumed-packet-and-returned-to-WAITIN", (
                regr(0x806) == 5 and rig.r(P + SHADOWVA) == 5 and
                regr(0x823) == 0 and regr(0x210) == 0))
            check("compute-does-not-invent-fence", (
                regr(0x201) == 0 and not rig.irq.get(0, False)))
        else:
            check("SMMU-permission-fault-at-first-denied-byte", (
                fsr & 8 and fsynr & 0x10 and far == OUTVA + written),
                result["smmu_fault"])
            check("native-STG-fault-propagates-to-CP", bool(regr(0x823) & 1 << 5))
            check("failed-STG-never-completes-dispatch", (
                counters["sp-dispatches"] == 0 and counters["sp-invocations"] == 0 and
                counters["sp-instructions"] == 8 and counters["sp-faults"] == 1 and
                counters["sp-vulkan-memory-instructions"] == 1), counters)
        result["passed"] = True
    except Exception:
        result["error"] = traceback.format_exc()
    finally:
        if rig is not None:
            rig.close()
            result["qemu_exit_code"] = rig.p.returncode
            if rig.p.returncode != 0:
                result["passed"] = False
        (out / "result.json").write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps({"case": name, "passed": result["passed"],
                          "counters": result.get("counters"),
                          "error": result.get("error")}), flush=True)
    return result


def main():
    raise SystemExit("Retired: host Vulkan forwarding is prohibited on TB371FC")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", required=True, type=Path)
    parser.add_argument("--sqe", required=True, type=Path)
    parser.add_argument("--socket", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--expect-vendor", type=lambda x: int(x, 0), default=0x8086)
    parser.add_argument("--expect-device", type=lambda x: int(x, 0), default=0x56A5)
    args = parser.parse_args()
    args.qemu = args.qemu.resolve(strict=True)
    args.sqe = args.sqe.resolve(strict=True)
    args.socket = args.socket.resolve(strict=True)
    if not args.socket.is_socket():
        parser.error("--socket must name the existing Vulkan worker Unix socket")
    args.out = args.out.resolve()
    if len(str(args.out / "readwrite-a/vm/qtest").encode()) >= 108:
        parser.error("--out is too long for the QTest Unix socket path")
    args.out.mkdir(parents=True, exist_ok=False)
    cases = (
        ("readwrite-a", (0xFFFFFFF0, 0x30), (0x20, 0xFFFFFFC0), None),
        ("readwrite-b", (0x11223344, 0x55667788), (0x6688AACC, 0x444444CC), None),
        ("readonly", (0xFFFFFFF0, 0x30), (0x20, 0xFFFFFFC0), OUTPAGE),
        ("partial", (0xFFFFFFF0, 0x30), (0x20, 0xFFFFFFC0), OUTPAGE + PAGE),
    )
    summary = {"passed": False, "shader_sha256": hashlib.sha256(SHADER).hexdigest(),
               "scope": "native CP_EXEC_CS handler, real Vulkan integer blocks, SID0 DMA",
               "secure_boot_tested": False, "android_graphics_tested": False,
               "cases": []}
    try:
        for name, inputs, expected, denied in cases:
            result = run_case(args, args.out / name, name, inputs, expected, denied)
            summary["cases"].append({"case": name, "passed": result["passed"],
                                     "result": str(args.out / name / "result.json")})
            if not result["passed"]:
                return 1
        summary["passed"] = True
        return 0
    finally:
        (args.out / "result.json").write_text(json.dumps(summary, indent=2) + "\n")


if __name__ == "__main__":
    sys.exit(main())
