#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Derive the bounded A650 triangle fixture with Mesa scheduler constraints."""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import struct

OLD = [0x204cc00200030000, 0x204cc00300000006,
       0x204cc01100000000, 0xc002001104c08023, 0x0300000000000000]
NEW = OLD[:3] + [0x0000050000000000, OLD[3], 0x1300000000000000]

def digest(data):
    return hashlib.sha256(data).hexdigest()

def derive(path):
    raw = path.read_bytes()
    fixture = json.loads(raw)
    original = copy.deepcopy(fixture)
    if fixture["schema"] != "a650-native-raster-fixture-v1":
        raise ValueError("unexpected fixture schema")
    fs = next(region for region in fixture["regions"] if region["name"] == "fs")
    if [int(word, 16) for word in fs["native_ir3_words_hex"]] != OLD:
        raise ValueError("FS is not the original five-instruction program")
    previous = struct.pack("<5Q", *OLD) + bytes(fs["size"] - 40)
    if bytes.fromhex(fs["initial_hex"]) != previous or digest(previous) != fs["initial_sha256"]:
        raise ValueError("FS original bytes/hash disagree")
    data = struct.pack("<6Q", *NEW) + bytes(fs["size"] - 48)
    fs["initial_hex"] = data.hex()
    fs["initial_sha256"] = digest(data)
    fs["native_ir3_words_hex"] = [f"0x{word:016x}" for word in NEW]
    found = False
    for entry in fixture["registers_dword"]:
        if entry[0] == 0xa980:
            if entry[1] not in (0x81000280, 0x81000300):
                raise ValueError("unexpected FS allocation")
            entry[1] = 0x81000300
            found = True
    if not found:
        raise ValueError("missing SP_FS_CTRL_REG0")
    expected = fixture["expected"]
    count = expected["fragments_completed"]
    if expected["ir3_instructions"] != 3 * 2 + count * 5:
        raise ValueError("original instruction counter disagrees")
    expected["ir3_instructions"] = 3 * 2 + count * 6
    fixture["native_schedule_correction"] = {
        "input_fixture_sha256": digest(raw),
        "origin_provenance_fields_retained": True,
        "full_vec4_registers": 6,
        "delay_nop": "0x0000050000000000: (rpt5)nop; six ALU-to-memory slots",
        "end": "0x1300000000000000: (sy)end; wait for loaded output",
        "sources": [
            "Mesa 25.1.9 src/freedreno/ir3/ir3_compiler.c:163-165",
            "Mesa 25.1.9 src/freedreno/ir3/ir3_delay.c:103-106",
            "Mesa 25.1.9 src/freedreno/ir3/ir3_legalize.c:521-523,656-660",
            "Mesa 25.1.9 src/freedreno/ir3/ir3_compiler_nir.c:5718-5722",
            "Mesa 25.1.9 src/freedreno/isa/ir3-cat0.xml:39-44"
        ],
        "scope": "Conforms to these Mesa A650 scheduling/allocation constraints; no new physical execution claim."
    }
    for key in expected:
        if key != "ir3_instructions" and expected[key] != original["expected"][key]:
            raise AssertionError("physical output expectation changed")
    for new_region, old_region in zip(fixture["regions"], original["regions"]):
        if new_region["name"] != "fs" and new_region != old_region:
            raise AssertionError("non-FS input changed")
    return fixture

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--input", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    args = ap.parse_args()
    output = derive(args.input)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("x") as stream:
        stream.write(json.dumps(output, indent=2) + "\n")
    print(json.dumps({"output": str(args.out),
                      "sha256": digest(args.out.read_bytes()),
                      "fs_sha256": next(x["initial_sha256"] for x in output["regions"] if x["name"] == "fs"),
                      "ir3_instructions": output["expected"]["ir3_instructions"],
                      "render_target_sha256": output["expected"]["render_target_sha256"]}, indent=2))
if __name__ == "__main__":
    main()
