#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Bounded decoder for the captured A650 Qualcomm GLES program-binary format.

Inner shader_info, 20-byte descriptor and 40-byte constant layouts follow
Mesa 25.1.9 src/freedreno/decode/pgmdump2.c. The 32-byte top-level descriptor
table is a capture-validated extension for format 0x8000000b; it is not a
claim to decode arbitrary Qualcomm binary versions. Unknown IO words are
preserved, not silently labeled as register assignments.
"""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import zlib

MAX_BYTES = 1024 * 1024
SOURCE = "Mesa 25.1.9 src/freedreno/decode/pgmdump2.c"
TYPES = {0: "entry_point", 1: "config", 2: "input", 3: "output",
         6: "constant", 8: "internal_input", 10: "shader"}

def sha(data):
    return hashlib.sha256(data).hexdigest()

def checked_words(data, offset, count):
    if offset < 0 or count < 0 or offset + count * 4 > len(data):
        raise ValueError("word range outside input")
    return struct.unpack_from("<" + str(count) + "I", data, offset)

def decode(raw):
    if len(raw) < 8 or len(raw) > MAX_BYTES:
        raise ValueError("unexpected compressed input size")
    length = checked_words(raw, 0, 1)[0]
    if not 0 < length <= MAX_BYTES:
        raise ValueError("uncompressed size outside limit")
    stream = zlib.decompressobj()
    data = stream.decompress(raw[4:], length + 1)
    if len(data) != length or not stream.eof or stream.unused_data or stream.unconsumed_tail:
        raise ValueError("invalid or non-exact zlib envelope")
    magic, version, count, table = checked_words(data, 0, 4)
    if magic != 0xb10bcace or version != 0x8000000b:
        raise ValueError("unrecognized capture format")
    if checked_words(data, 0x18, 2) != (length, length):
        raise ValueError("header lengths disagree")
    if count > 128 or table < 0x20 or table & 3 or table + count * 32 > length:
        raise ValueError("invalid top-level descriptor table")
    result = {"compressed_sha256": sha(raw), "inflated_sha256": sha(data),
              "compressed_bytes": len(raw), "inflated_bytes": len(data),
              "magic": hex(magic), "format": hex(version), "source": SOURCE,
              "top_table": {"offset": table, "count": count, "stride": 32,
                            "provenance": "validated capture-format extension"},
              "top_descriptors": [], "stages": []}
    numbers = {"vs": 0, "fs": 0}
    for index in range(count):
        fields = checked_words(data, table + index * 32, 8)
        typ, offset, size, records = fields[:4]
        if offset + size > length:
            raise ValueError("top-level block exceeds input")
        result["top_descriptors"].append({"index": index, "type": typ,
            "offset": offset, "size": size, "count": records,
            "unknown": list(fields[4:])})
        if typ != 2:
            continue
        if records != 1 or size < 28:
            raise ValueError("unexpected shader section count/size")
        header = checked_words(data, offset, 7)
        desc_offset, desc_count = header[5:7]
        if desc_offset < 28 or desc_offset & 3 or desc_count > 256 or desc_offset + desc_count * 20 > size:
            raise ValueError("invalid shader descriptor table")
        # Capture section kind agrees with named IO, instruction streams, and
        # the older pgmdump2 FS/VS ordering. Preserve raw header for review.
        kind = {0: "vs", 1: "fs"}.get(header[2])
        if kind is None:
            raise ValueError("unsupported shader kind")
        n = numbers[kind]
        numbers[kind] += 1
        name = kind if not n else kind + "-secondary-" + str(n)
        stage = {"name": name, "kind": kind, "offset": offset, "size": size,
                 "raw_header": list(header), "descriptor_offset": desc_offset,
                 "descriptor_count": desc_count, "blocks": [], "constants": [],
                 "inputs": [], "outputs": [], "internal_inputs": [],
                 "register_binding_caveat":
                 "IO descriptors retain unknown fields; no MMIO register binding was captured"}
        result["stages"].append(stage)
        for j in range(desc_count):
            bt, rel, bs, bc, unknown = checked_words(data, offset + desc_offset + j * 20, 5)
            if rel + bs > size or (not bc and bs) or (bc and bs % bc):
                raise ValueError("invalid inner block bounds/count")
            block = {"index": j, "type": bt, "type_name": TYPES.get(bt, "unknown"),
                     "relative_offset": rel, "absolute_offset": offset + rel,
                     "size": bs, "count": bc, "unknown": unknown}
            stage["blocks"].append(block)
            if not bs:
                continue
            if rel < desc_offset + desc_count * 20:
                raise ValueError("block overlaps descriptor table")
            payload = data[offset + rel:offset + rel + bs]
            block["sha256"] = sha(payload)
            stride = bs // bc
            if bt == 10:
                if stride != 8 or "code" in stage:
                    raise ValueError("unexpected shader instruction geometry")
                stage["code"] = {"offset": offset + rel, "bytes": bs,
                                 "instruction_slots": bc, "sha256": sha(payload),
                                 "hex": payload.hex()}
                continue
            if bt == 1:
                if bc != 1 or bs < 20:
                    raise ValueError("unexpected config structure")
                raw_config = list(checked_words(payload, 0, bs // 4))
                stage["config"] = {"full_vec4_registers": raw_config[3],
                                   "half_vec4_registers": raw_config[4],
                                   "raw_words": raw_config,
                                   "source": SOURCE + ": shader_config"}
            if bt == 6 and stride != 40:
                raise ValueError("unexpected constant record size")
            for k in range(bc):
                entry = payload[k * stride:(k + 1) * stride]
                absolute = offset + rel + k * stride
                if bt == 6:
                    words = checked_words(entry, 0, 10)
                    stage["constants"].append({"offset": absolute,
                        "scalar_regid": words[4], "value": words[0],
                        "value_hex": f"0x{words[0]:08x}", "raw_words": list(words)})
                elif bt in (2, 3, 8):
                    if stride < 20 or stride % 4:
                        raise ValueError("unexpected IO record size")
                    name_bytes = entry[:20].split(b"\0", 1)[0]
                    io = {"name": name_bytes.decode("ascii", errors="strict"),
                          "offset": absolute, "bytes": stride,
                          "raw_words": list(checked_words(entry, 0, stride // 4)),
                          "binding_decoded": False}
                    stage[{2: "inputs", 3: "outputs", 8: "internal_inputs"}[bt]].append(io)
        if "code" not in stage or "config" not in stage:
            raise ValueError("shader code or config missing")
    if not result["stages"]:
        raise ValueError("no shader stages")
    return data, result

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--input", required=True)
    ap.add_argument("--sha256", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    source = Path(args.input).resolve(strict=True)
    raw = source.read_bytes()
    if sha(raw) != args.sha256.lower():
        ap.error("input SHA256 mismatch")
    data, result = decode(raw)
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=False)
    result["input"] = str(source)
    result["artifacts"] = {}
    def save(name, value):
        (out / name).write_bytes(value)
        result["artifacts"][name] = {"bytes": len(value), "sha256": sha(value)}
    for stage in result["stages"]:
        name = stage["name"]
        code = bytes.fromhex(stage["code"].pop("hex"))
        save(name + "-code.bin", code)
        stage["code"]["file"] = name + "-code.bin"
        padded = code + bytes((-len(code)) % 128)
        if padded != code:
            save(name + "-fetch-padded.bin", padded)
            stage["code"]["padded_file"] = name + "-fetch-padded.bin"
            stage["code"]["padding_provenance"] = "added zero tail for 128-byte QEMU fetch blocks; original code prefix unchanged"
        values = {}
        for c in stage["constants"]:
            regid = c["scalar_regid"]
            if regid >= 2048 or regid in values:
                raise ValueError("invalid or duplicate constant register")
            values[regid] = c["value"]
        if values:
            maximum = max(values)
            constants = struct.pack("<" + str(maximum + 1) + "I",
                                    *(values.get(i, 0) for i in range(maximum + 1)))
            valid = bytes(int(i in values) for i in range(maximum + 1))
            save(name + "-constants.bin", constants)
            save(name + "-constants-valid.bin", valid)
            stage["constant_image"] = {"file": name + "-constants.bin",
                "valid_file": name + "-constants-valid.bin",
                "scalar_count": maximum + 1,
                "missing_words_are_unknown": True}
    # Two captured VS variants are not labeled as identical merely by location.
    vs = [s for s in result["stages"] if s["kind"] == "vs"]
    if len(vs) == 2:
        result["vertex_variants_identical"] = {
            "code": vs[0]["code"]["sha256"] == vs[1]["code"]["sha256"],
            "constants": [(c["scalar_regid"], c["value"]) for c in vs[0]["constants"]] ==
                         [(c["scalar_regid"], c["value"]) for c in vs[1]["constants"]]}
    (out / "metadata.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({"stages": [
        {"name": s["name"], "code": s["code"], "config": s["config"],
         "inputs": [x["name"] for x in s["inputs"]],
         "outputs": [x["name"] for x in s["outputs"]],
         "constant_count": len(s["constants"])} for s in result["stages"]],
         "vertex_variants_identical": result.get("vertex_variants_identical")}, indent=2))

if __name__ == "__main__":
    main()
