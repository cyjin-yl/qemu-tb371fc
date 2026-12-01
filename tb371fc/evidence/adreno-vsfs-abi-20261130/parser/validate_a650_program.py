#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Validate capture extraction and reject representative malformed boundaries."""
import argparse
import importlib.util
import hashlib
import json
from pathlib import Path
import struct
import sys
import zlib

ap = argparse.ArgumentParser(description=__doc__)
ap.add_argument("--decoder", required=True, type=Path)
ap.add_argument("--capture", required=True, type=Path)
ap.add_argument("--payload-dir", required=True, type=Path)
args = ap.parse_args()
spec = importlib.util.spec_from_file_location("a650_decoder", args.decoder)
decoder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(decoder)
source = args.capture
raw = source.read_bytes()
data, parsed = decoder.decode(raw)
cases = []
def reject(name, candidate):
    try:
        decoder.decode(candidate)
    except (ValueError, zlib.error) as error:
        cases.append({"name": name, "rejected": True, "error": str(error),
                      "input_sha256": hashlib.sha256(candidate).hexdigest()})
        return
    raise AssertionError(name + " was accepted")
def envelope(data):
    return struct.pack("<I", len(data)) + zlib.compress(data)
def change_word(offset, value):
    candidate = bytearray(data)
    struct.pack_into("<I", candidate, offset, value)
    return envelope(candidate)
reject("truncated_zlib", raw[:-1])
reject("trailing_zlib_stream", raw + zlib.compress(b"extra"))
reject("declared_size_over_limit", struct.pack("<I", decoder.MAX_BYTES + 1) + raw[4:])
reject("unsupported_program_version", change_word(4, 0x8000000c))
reject("top_table_out_of_bounds", change_word(12, len(data) - 4))
fs = next(s for s in parsed["stages"] if s["kind"] == "fs")
reject("shader_table_out_of_bounds", change_word(fs["offset"] + 0x14, fs["size"] - 4))
code = next(b for b in fs["blocks"] if b["type"] == 10)
record = fs["offset"] + fs["descriptor_offset"] + code["index"] * 20
reject("code_payload_out_of_bounds", change_word(record + 4, fs["size"]))
reject("code_count_stride_mismatch", change_word(record + 12, 3))
for stage in parsed["stages"]:
    code_path = args.payload_dir / (stage["name"] + "-code.bin")
    assert bytes.fromhex(stage["code"]["hex"]) == code_path.read_bytes()
assert [(s["kind"], s["config"]["full_vec4_registers"], s["config"]["half_vec4_registers"]) for s in parsed["stages"]] == [("fs", 3, 0), ("vs", 1, 1), ("vs", 1, 1)]
result = {"input_sha256": hashlib.sha256(raw).hexdigest(), "parser_sha256": hashlib.sha256(args.decoder.read_bytes()).hexdigest(),
          "test_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
          "positive_exact_stage_payloads": 3, "negative_cases": cases,
          "passed": True}
print(json.dumps(result, indent=2))
