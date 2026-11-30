#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Build diagnostic native VFD/VPC/SQE fixtures from the actual joint capture."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import struct
import zlib

ROOT = Path(__file__).resolve().parent
def digest(data):
    return hashlib.sha256(data).hexdigest()
def word(value):
    return struct.unpack("<I", struct.pack("<f", value))[0]

def generate(out, template):
    captures = ROOT / "fixtures"
    meta = json.loads((captures / "adreno-a650-joint-capture.json").read_text())
    header = (captures / "adreno-a650-joint-capture.h").read_text()
    program = (captures / "adreno-a650-joint-program.bin").read_bytes()
    assert digest(program) == meta["program_sha256"]
    expanded = zlib.decompress(program[4:])
    assert len(expanded) == struct.unpack_from("<I", program)[0]
    shaders = {}
    for stage in ("vs", "fs"):
        m = meta["native_code_extraction"][stage]
        raw = expanded[m["offset"]:m["offset"]+m["bytes"]]
        assert digest(raw) == m["sha256"]
        shaders[stage] = raw + bytes((-len(raw)) % 128)
    out.mkdir(parents=True, exist_ok=False)
    entries = []
    for merged in (False, True):
        for case in meta["cases"]:
            inp = case["inputs"]
            name = case["id"] + ("-merged" if merged else "-separate")
            fixture = json.loads(template.read_text())
            registers = dict(fixture["registers_dword"])
            registers.update({
                0xa000:0x401,0xa001:0xfcfcfcfc,0xa012:84,0xa013:28,
                0xa090:0xc6700000,0xa091:1,0xa0d0:0x003,
                0xa092:0xc7400100,0xa093:1,0xa0d1:0x027,
                0xa094:0xc4a00300,0xa095:1,0xa0d2:0x051,
                0xa096:0xc4a00280,0xa097:1,0xa0d3:0x061,
                0xa800:(4<<7) | (0x100000 if merged else 0),
                0xa980:(3<<7) | (0x80000000 if merged else 0),
                0xa802:3,0xa803:0x0f070f0b,0xa804:0x0f00,
                0xa813:0x00080400,0x9301:0xff080c,0x9b01:12,
                0x9304:0xff01ff08,0x9212:0xffffff0f,
                0x8005:1,0x8809:0x401,0xb984:0xfcfcfc00,
                0xb980:0,0xa824:4,0xab05:2,
                0xb800:0x102,0xbb10:0x102,0xa98e:0,
            })
            for reg in range(0x9200,0x9210):
                registers[reg] = 0
            fixture["registers_dword"] = sorted(registers.items())
            constants = [[0]*20 for _ in range(2)]
            for k in range(2):
                constants[0][k] = word(inp["scale"][k])
                constants[0][4+k] = word(inp["offset"][k])
            for k in range(3):
                constants[0][8+k] = word(inp["vertex_gain"][k])
                constants[0][12+k] = word(inp["vertex_bias"][k])
                constants[1][k] = word(inp["fragment_gain"][k])
            constants[1][4] = word(inp["fragment_bias"])
            constants[1][8] = word(inp["threshold"])
            constants[1][16:19] = [word(x) for x in (.5,.125,.25)]
            fixture["cp_prefix_packets"] = [
                {"opcode":0x32 if stage == 0 else 0x34,
                 "payload":[(5<<22)|((8 if stage == 0 else 12)<<18)|(1<<14),0,0,*values],
                 "semantic":"original LOAD_STATE6 direct constants; five vec4 units"}
                for stage,values in enumerate(constants)]
            vertices = b"".join(struct.pack("<7f",*xy,*inp["colors"][i],
                                             inp["gates"][i],inp["clip_w"][i])
                                for i,xy in enumerate(((-1,-1),(1,-1),(-1,1))))
            assert digest(vertices) == case["capture_sha256"]["vertices"]
            match = re.search(r'\.name="'+re.escape(case["id"])+r'".*?\.rgba8=\{([^}]+)\}',
                              header,re.S)
            assert match
            rgba = bytes(int(x) for x in match[1].split(","))
            assert len(rgba) == 256 and digest(rgba) == case["capture_sha256"]["rgba8"]
            image = b"".join(rgba[y*32:y*32+32]+bytes([0xa5])*32 for y in range(8))
            fragments = sum(rgba[i:i+4] != bytes([0xa5])*4 for i in range(0,256,4))
            addresses = {"vs":0x600010000,"fs":0x600011000,
                         "vertices":0x600020000,"render_target":0x600040000}
            region_data = {**shaders,"vertices":vertices,"render_target":bytes([0xa5])*512}
            fixture["regions"] = [
                {"name":n,"gpu_va_hex":hex(addresses[n]),"size":len(data),
                 "initial_hex":data.hex(),"initial_sha256":digest(data),
                 "required_permissions":"W" if n == "render_target" else "R"}
                for n,data in region_data.items()]
            fixture["case_id"] = name
            fixture["expected"] = {
                "full_render_target_hex":image.hex(),"fragments_completed":fragments,
                "ir3_instructions":33+20*fragments,"color_bytes_written":4*fragments}
            fixture["capture_provenance"] = {
                "program_sha256":meta["program_sha256"],
                "physical_rgba8_sha256":digest(rgba),
                "physical_8x8_image_captured":True,
                "shader_bytes_rewritten":False,"merged_registers":merged,
                "register_binding_provenance":"host QTest authored VFD/VPC/HLSQ from Mesa 25.1.9, not stock MMIO capture",
                "execution":"original SQE LOAD_STATE6 and DRAW handlers under diagnostic bootstrap; secure startup omitted",
                "target":"MRT0 RGBA8 only; physical MRT1/2 are scalar-core evidence, not multi-target DMA"}
            path = out/(name+".json")
            path.write_text(json.dumps(fixture,indent=2)+"\n")
            entries.append({"id":name,"path":path.name,"sha256":digest(path.read_bytes()),
                            "fragments":fragments})
    (out/"manifest.json").write_text(json.dumps({"cases":entries},indent=2)+"\n")
    return entries

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--template",type=Path,default=ROOT/"fixtures/adreno-a650-triangle.json")
    args = parser.parse_args()
    entries = generate(args.out,args.template)
    print(json.dumps({"fixtures":len(entries),"out":str(args.out)}))
if __name__ == "__main__":
    main()
