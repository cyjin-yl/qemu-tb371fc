#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Build native-driver VS/FS draw fixtures from the preserved A650 MRT capture.

Constants are submitted through original CP_LOAD_STATE6 packet handlers.
RGBA8 values are copied from physical observations; this script never computes
an expected UNORM conversion. Its 8x8 uniform-color target is a diagnostic
expansion of those observed pixels, not a new physical framebuffer capture.
"""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import struct

from decode_adreno_a650_program import decode

HERE = Path(__file__).resolve().parent
CAPTURE = HERE.parent / "evidence/adreno-ir3-vsfs-20261130/captured-program"
PROGRAM_SHA = "e66fd7b261cb4468bd8ed1c4e6ccab038c62acb026118d2d17736428c90c2e1b"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def direct_constants(opcode, state_block, words):
    if not words or len(words) % 4 or len(words) > 1023 * 4:
        raise ValueError("direct constant data must contain complete vec4 units")
    # Mesa 25.1.9 adreno_pm4.xml CP_LOAD_STATE6:
    # ST6_CONSTANTS=1, SS6_DIRECT=0, DST_OFF=0.
    command = (1 << 14) | (state_block << 18) | ((len(words) // 4) << 22)
    return {"opcode": opcode,
            "opcode_name": "CP_LOAD_STATE6_GEOM" if opcode == 0x32 else "CP_LOAD_STATE6_FRAG",
            "payload": [command, 0, 0, *words],
            "semantic": {"state_type": "ST6_CONSTANTS", "state_source": "SS6_DIRECT",
                         "state_block": state_block, "destination_vec4": 0,
                         "vec4_units": len(words) // 4,
                         "constant_scalar_words": len(words)}}


def write_json(path, value):
    data = (json.dumps(value, indent=2) + "\n").encode()
    path.write_bytes(data)
    return {"path": path.name, "sha256": digest(data), "bytes": len(data)}


def make_fixtures(base_path, program_path, capture_path, output):
    base_data, program, capture_data = (p.read_bytes() for p in
                                      (base_path, program_path, capture_path))
    base, capture = json.loads(base_data), json.loads(capture_data)
    if digest(program) != PROGRAM_SHA or capture["program_binary"]["sha256"] != PROGRAM_SHA:
        raise ValueError("unexpected captured program")
    if not capture.get("success") or capture["schema"] != "a650-es3-highp-mrt-v1":
        raise ValueError("capture did not report the recorded successful MRT experiment")
    _, metadata = decode(program)
    stages = {s["name"]: s for s in metadata["stages"]}
    vs, fs = stages["vs"], stages["fs"]
    vs_code, fs_code = (bytes.fromhex(s["code"]["hex"]) for s in (vs, fs))
    if len(vs_code) != 512 or len(fs_code) != 32:
        raise ValueError("unexpected original shader descriptor sizes")
    if (vs["config"]["full_vec4_registers"], vs["config"]["half_vec4_registers"],
        fs["config"]["full_vec4_registers"], fs["config"]["half_vec4_registers"]) != (1, 1, 3, 0):
        raise ValueError("unexpected driver register allocation")
    records = sorted(vs["constants"], key=lambda c: c["scalar_regid"])
    if [c["scalar_regid"] for c in records] != list(range(8)) or fs["constants"]:
        raise ValueError("unexpected static constant layout")
    vs_constants = [c["value"] for c in records]
    fs_fetch = fs_code + bytes(128 - len(fs_code))
    original_regions = {r["name"]: r for r in base["regions"]}
    target = copy.deepcopy(original_regions["render_target"])
    initial = bytes.fromhex(target["initial_hex"])
    if target["size"] != 512 or len(initial) != 512:
        raise ValueError("expected the 8-row, 64-byte-pitch diagnostic target")
    captured_rgba = bytes.fromhex(capture["attachments"]["rgba8"]["hex"])
    if digest(captured_rgba) != capture["attachments"]["rgba8"]["sha256"]:
        raise ValueError("RGBA8 attachment hash mismatch")
    if len(capture["cases"]) != 5 or len(captured_rgba) != 20:
        raise ValueError("expected five preserved physical color cases")
    result = {
        "schema": "a650-driver-vsfs-qemu-fixtures-v1",
        "base_fixture_sha256": digest(base_data),
        "program_sha256": digest(program),
        "physical_capture_sha256": digest(capture_data),
        "generator_sha256": digest(Path(__file__).read_bytes()),
        "native_code_sha256": {"vs": digest(vs_code), "fs": digest(fs_code)},
        "scope": "diagnostic original SQE LOAD_STATE6 and DRAW handlers with captured driver native code",
        "new_hardware_run": False,
        "mmio_binding_capture_available": False,
        "cases": [],
    }
    output.mkdir(parents=True, exist_ok=False)
    for index, case in enumerate(capture["cases"]):
        color = bytes(case["rgba8"])
        words = [int(x, 16) for x in case["input_words"]]
        if len(words) != 4 or len(color) != 4 or color != captured_rgba[index*4:index*4+4]:
            raise ValueError("case disagrees with the physical RGBA8 attachment")
        if not case["float_exact"] or not case["bits_exact"]:
            raise ValueError("physical float/bit oracle was not exact")
        if case["input_words"] != case["float_output_words"] or case["input_words"] != case["bit_output_words"]:
            raise ValueError("physical output no longer confirms the uniform bits")
        regions = []
        for name, data in [("vs", vs_code), ("fs", fs_fetch)]:
            region = copy.deepcopy(original_regions[name])
            region.update({"size": len(data), "initial_hex": data.hex(),
                           "initial_sha256": digest(data),
                           "native_ir3_words_hex": [f"0x{x:016x}" for x in struct.unpack(
                               "<" + str(len(data)//8) + "Q", data)]})
            region["provenance"] = ("original 512-byte driver code descriptor" if name == "vs"
                                    else "original 32-byte driver code plus explicit 96-byte zero fetch tail")
            regions.append(region)
        regions.append(target)
        overrides = {
            0xa000: 0, 0xa001: 0xfcfcfc00,  # no vertex fetch; vertex ID to r0.x
            0xa800: 0x82, 0xa803: 0xf00, 0xa824: 4,  # VS full1/half1, r0 position, 512B
            0xa980: 0x01000180, 0xa98e: 0, 0xab05: 1,  # FS full3, r0 MRT0, 128B fetch
            0xb800: 0x101, 0xbb10: 0x101,  # constant allocation, words uploaded by CP
            0x8010: 0x40800000, 0x8011: 0x40800000,
            0x8012: 0x40800000, 0x8013: 0x40800000,
            0x80b0: 0, 0x80b1: 0x70007, 0x80d0: 0, 0x80d1: 0x70007,
            0x80f0: 0, 0x80f1: 0x70007,
        }
        registers = {reg: value for reg, value in base["registers_dword"]}
        if not set(overrides) <= registers.keys():
            raise ValueError("base register setup lacks required stage controls")
        registers.update(overrides)
        expected = bytearray(initial)
        for y in range(8):
            expected[y*64:y*64+32] = color * 8
        fixture = {
            "schema": "a650-native-raster-fixture-v1",
            "case_id": case["id"],
            "register_address_unit": "DWORD register index; MMIO byte offset = index * 4",
            "source_extraction": "bounded Mesa pgmdump2-based descriptors; original native code retained",
            "capture_provenance": {
                "program_sha256": digest(program), "physical_capture_sha256": digest(capture_data),
                "physical_case_index": index, "physical_case_id": case["id"],
                "captured_uniform_words": case["input_words"], "captured_mrt0_rgba8": case["rgba8"],
                "vs_code_sha256": digest(vs_code), "fs_original_code_sha256": digest(fs_code),
                "vs_constant_scalar_words": [f"0x{x:08x}" for x in vs_constants],
                "shader_bytes_rewritten": False,
                "register_binding_provenance": "explicit diagnostic configuration; original MMIO setup unavailable",
                "merged_registers": False,
                "mrt0_selection": "diagnostic r0.xyzw; all three original FS output vectors are identical",
                "complete_mrt_binding_decoded": False,
                "expected_image_provenance": "exact captured MRT0 pixel repeated across analytically covered 8x8 viewport; padding preserved",
                "physical_8x8_image_captured": False,
                "new_hardware_run": False,
            },
            "registers_dword": [[reg, value] for reg, value in registers.items()],
            "cp_prefix_packets": [direct_constants(0x32, 8, vs_constants),
                                  direct_constants(0x34, 12, words)],
            "cp_packet": copy.deepcopy(base["cp_packet"]),
            "regions": regions,
            "expected": {
                "status": "ADRENO_RASTER_COMPLETE",
                "fragments_completed": 64, "ir3_instructions": 3*8 + 64*4,
                "color_bytes_written": 64*4,
                "pitch_bytes": 64, "height": 8, "visible_width": 8,
                "row_padding_bytes": 32,
                "full_render_target_hex": bytes(expected).hex(),
                "render_target_sha256": digest(expected),
                "counter_expectation_provenance": "3 original VS invocations and 64 original FS invocations; instruction slots count through END",
            },
            "scope": [
                "original SQE LOAD_STATE6 and DRAW handlers, captured driver VS/FS machine instructions",
                "MRT0 RGBA8 comparison uses saved physical bytes without a computed color oracle",
                "explicit diagnostic bindings, not a captured full GPU command stream",
                "no new physical-device run or secure-startup acceptance",
            ],
        }
        entry = write_json(output / (case["id"] + ".json"), fixture)
        result["cases"].append({"case_id": case["id"], **entry,
                                "captured_rgba8": case["rgba8"],
                                "expected_render_target_sha256": digest(expected)})
    write_json(output / "manifest.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, default=HERE / "fixtures/adreno-a650-triangle.json")
    parser.add_argument("--program", type=Path, default=CAPTURE / "program.bin")
    parser.add_argument("--capture", type=Path, default=CAPTURE / "physical-result.json")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    result = make_fixtures(args.base, args.program, args.capture, args.out)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
