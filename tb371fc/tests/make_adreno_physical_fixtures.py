#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Materialize native A650 raster inputs using physical GLES pixel references.

Only the VFD vertex buffer and palette buffer are changed. The native VS/FS,
SQE command, SMMU mapping and all register values come from the existing base
fixture. A pinned historical template may receive the explicitly verified
FS allocation/scheduling correction below. No reference bytes are supplied
to the emulator's implementation.
"""
import argparse
import copy
import hashlib
import json
import math
from pathlib import Path
import re
import struct


def digest(data):
    return hashlib.sha256(data).hexdigest()


HISTORICAL_TRIANGLE_SHA256 = 'ec0a5fafa7f479bbfe358a07d1ca804171308829323b3dc0960e30c071370f12'
UPGRADED_TRIANGLE_SHA256 = '4e09ed146aebcb59ac3c7a315410dc06e5b6975e17eb89cb50bd87e6de73701c'
HISTORICAL_TRIANGLE = Path(__file__).parent / 'fixtures' / 'adreno-a650-triangle-167c7be.json'
TRIANGLE_UPGRADE_ID = 'a650-triangle-fs-allocation-schedule-v1'


def verified_triangle_upgrade(base_bytes, recorded_hash):
    """Recognize one reviewed byte-exact upgrade, without changing the oracle.

    The historical bytes are authenticated first. The only runtime changes
    allowed are FS vec4 allocation 5 -> 6, a six-slot NOP before LDG.A, SY on
    END, and their derived byte/hash/instruction-count fields. A fixed source
    annotation describes that change; every other JSON value is retained.
    """
    if recorded_hash != HISTORICAL_TRIANGLE_SHA256:
        raise ValueError('base fixture changed; no verified triangle template upgrade for this source')
    try:
        historical_bytes = HISTORICAL_TRIANGLE.read_bytes()
    except OSError as error:
        raise ValueError('historical triangle fixture is unavailable') from error
    if digest(historical_bytes) != HISTORICAL_TRIANGLE_SHA256:
        raise ValueError('historical triangle fixture SHA256 mismatch')
    expected = json.loads(historical_bytes)
    registers = [entry for entry in expected['registers_dword'] if entry[0] == 0xa980]
    if len(registers) != 1 or registers[0][1] != 0x81000280:
        raise ValueError('historical triangle FS allocation differs')
    registers[0][1] = 0x81000300
    regions = [region for region in expected['regions'] if region['name'] == 'fs']
    if len(regions) != 1:
        raise ValueError('historical triangle FS region differs')
    fs = regions[0]
    old = [0x204cc00200030000, 0x204cc00300000006,
           0x204cc01100000000, 0xc002001104c08023, 0x0300000000000000]
    old_bytes = struct.pack('<5Q', *old) + bytes(fs['size'] - 40)
    if ([int(word, 16) for word in fs['native_ir3_words_hex']] != old or
            bytes.fromhex(fs['initial_hex']) != old_bytes or
            fs['initial_sha256'] != digest(old_bytes)):
        raise ValueError('historical triangle FS instructions differ')
    new = old[:3] + [0x0000050000000000, old[3], 0x1300000000000000]
    new_bytes = struct.pack('<6Q', *new) + bytes(fs['size'] - 48)
    fs['native_ir3_words_hex'] = [f'0x{word:016x}' for word in new]
    fs['initial_hex'] = new_bytes.hex()
    fs['initial_sha256'] = digest(new_bytes)
    fragments = expected['expected']['fragments_completed']
    if expected['expected']['ir3_instructions'] != 3 * 2 + fragments * 5:
        raise ValueError('historical triangle instruction count differs')
    expected['expected']['ir3_instructions'] = 3 * 2 + fragments * 6
    expected['native_schedule_correction'] = {
        'input_fixture_sha256': HISTORICAL_TRIANGLE_SHA256,
        'origin_provenance_fields_retained': True,
        'full_vec4_registers': 6,
        'delay_nop': '0x0000050000000000: (rpt5)nop; six ALU-to-memory slots',
        'end': '0x1300000000000000: (sy)end; wait for loaded output',
        'sources': [
            'Mesa 25.1.9 src/freedreno/ir3/ir3_compiler.c:163-165',
            'Mesa 25.1.9 src/freedreno/ir3/ir3_delay.c:103-106',
            'Mesa 25.1.9 src/freedreno/ir3/ir3_legalize.c:521-523,656-660',
            'Mesa 25.1.9 src/freedreno/ir3/ir3_compiler_nir.c:5718-5722',
            'Mesa 25.1.9 src/freedreno/isa/ir3-cat0.xml:39-44'
        ],
        'scope': 'Conforms to these Mesa A650 scheduling/allocation constraints; no new physical execution claim.'
    }
    expected_bytes = (json.dumps(expected, indent=2) + '\n').encode()
    if digest(expected_bytes) != UPGRADED_TRIANGLE_SHA256:
        raise ValueError('verified triangle template derivation SHA256 mismatch')
    if base_bytes != expected_bytes:
        raise ValueError('base differs from the verified triangle template upgrade')
    return {
        'id': TRIANGLE_UPGRADE_ID,
        'historical_fixture': HISTORICAL_TRIANGLE.name,
        'historical_commit': '167c7be88f28438ddd0c270bd2b5ac6c1c581cdb',
        'original_sha256': HISTORICAL_TRIANGLE_SHA256,
        'current_sha256': UPGRADED_TRIANGLE_SHA256,
        'validation': 'historical SHA256 plus byte-exact constrained derivation',
        'physical_oracle_unchanged': True,
    }


def load_inputs(base_path, cases_path):
    base_bytes, cases_bytes = base_path.read_bytes(), cases_path.read_bytes()
    base, manifest = json.loads(base_bytes), json.loads(cases_bytes)
    current_hash = digest(base_bytes)
    original_hash = manifest['qemu_fixture_sha256']
    upgrade = None
    if current_hash != original_hash:
        upgrade = verified_triangle_upgrade(base_bytes, original_hash)
    viewport = manifest['viewport']
    if (viewport['width'], viewport['height'], viewport['origin'],
            viewport['format'], viewport['initial_byte']) != (
            8, 8, 'lower-left', 'RGBA8_UNORM', 0xa5):
        raise ValueError('these physical references require lower-left 8x8 RGBA8 with the recorded initial bytes')
    if (base['expected']['visible_width'], base['expected']['height']) != (8, 8):
        raise ValueError('these physical references require the 8x8 viewport')
    return base, manifest, {'base_fixture_sha256': current_hash,
                            'original_base_fixture_sha256': original_hash,
                            'base_template_upgrade': upgrade,
                            'cases_sha256': digest(cases_bytes)}


def case_id(case):
    name = case['id']
    if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', name):
        raise ValueError('case id must be a safe file name')
    return name


def materialize_case(base, case, cases_sha256):
    """Validate one captured case and derive its native input and oracle checks."""
    name = case_id(case)
    vertices, color = case['vertices'], case['color']
    if len(vertices) != 3 or any(len(v) != 4 for v in vertices) or len(color) != 4:
        raise ValueError(f'{name}: exactly three vec4 vertices and one vec4 color are required')
    flat_vertices = [x for vertex in vertices for x in vertex]
    if not all(isinstance(x, (int, float)) and math.isfinite(x)
               for x in flat_vertices + color):
        raise ValueError(f'{name}: non-finite or non-numeric physical input')
    packed = {'vertices': struct.pack('<12f', *flat_vertices),
              'palette': struct.pack('<4f', *color)}
    if 'color_f32_u32_hex' in case:
        bits = tuple(int(x, 16) for x in case['color_f32_u32_hex'])
        if bits != struct.unpack('<4I', packed['palette']):
            raise ValueError(f'{name}: recorded float32 color bits do not match the input')

    fixture = copy.deepcopy(base)
    fixture['physical_case_id'] = name
    fixture['physical_reference'] = copy.deepcopy(case['physical_reference'])
    fixture['physical_cases_sha256'] = cases_sha256
    by_name = {region['name']: region for region in fixture['regions']}
    if len(by_name) != len(fixture['regions']):
        raise ValueError('base fixture has duplicate memory regions')
    if set(case['qemu_region_overrides']) != {'vertices', 'palette'}:
        raise ValueError('only vertex and palette input buffers may differ')
    for region_name, override in case['qemu_region_overrides'].items():
        if set(override) != {'initial_hex', 'initial_sha256'}:
            raise ValueError(f'{name}: input override may change bytes and their hash only')
        region = by_name[region_name]
        data = bytes.fromhex(override['initial_hex'])
        if len(data) != region['size'] or digest(data) != override['initial_sha256']:
            raise ValueError(f'{name}: {region_name} byte size/hash mismatch')
        if data != packed[region_name]:
            raise ValueError(f'{name}: {region_name} bytes differ from the recorded physical float32 inputs')
        region.update(override)

    reference = case['physical_reference']
    visible = bytes.fromhex(reference['rgba8_hex'])
    if len(visible) != 256 or digest(visible) != reference['rgba8_sha256']:
        raise ValueError(f'{name}: physical output size/hash mismatch')
    changed = [{'x': x, 'y': y, 'rgba': list(visible[(y * 8 + x) * 4:(y * 8 + x + 1) * 4])}
               for y in range(8) for x in range(8)
               if visible[(y * 8 + x) * 4:(y * 8 + x + 1) * 4] != bytes([0xa5] * 4)]
    if reference['changed_pixels'] != changed:
        raise ValueError(f'{name}: changed-pixel list disagrees with the captured raw bytes')

    pitch = base['expected']['pitch_bytes']
    expected = bytearray.fromhex(by_name['render_target']['initial_hex'])
    if pitch < 32 or len(expected) != by_name['render_target']['size'] or 8 * pitch > len(expected):
        raise ValueError('base render target size/pitch cannot hold the captured pixels')
    pixels = []
    for y in range(8):
        for x in range(8):
            pixel = visible[(y * 8 + x) * 4:(y * 8 + x + 1) * 4]
            offset = y * pitch + x * 4
            if expected[offset:offset + 4] != pixel:
                pixels.append({'x': x, 'y': y, 'byte_offset': offset, 'rgba': list(pixel)})
            expected[offset:offset + 4] = pixel
    fragments = len(pixels)
    # Both fixed shaders are straight-line programs ending in END. These
    # counters are model checks derived from the input, not physical counters.
    vs_count = len(by_name['vs']['native_ir3_words_hex'])
    fs_count = len(by_name['fs']['native_ir3_words_hex'])
    fixture['expected'].update({
        'fragments_completed': fragments,
        'ir3_instructions': 3 * vs_count + fragments * fs_count,
        'color_bytes_written': fragments * 4,
        'shader_global_bytes_read': fragments * by_name['palette']['size'],
        'pixels': pixels,
        'full_render_target_hex': expected.hex(),
        'render_target_sha256': digest(expected),
    })
    # Candidate-sample count is not measured by glReadPixels.
    fixture['expected'].pop('samples_tested', None)
    return fixture


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', type=Path, required=True)
    parser.add_argument('--cases', type=Path,
                        default=Path(__file__).parent / 'fixtures' / 'adreno-a650-physical-cases.json')
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    base, manifest, hashes = load_inputs(args.base, args.cases)
    args.out.mkdir(parents=True, exist_ok=False)
    outputs, names = [], set()
    for case in manifest['cases']:
        name = case_id(case)
        if name in names:
            raise ValueError(f'duplicate case id: {name}')
        names.add(name)
        fixture = materialize_case(base, case, hashes['cases_sha256'])
        filename = name + '.json'
        raw = (json.dumps(fixture, indent=2) + '\n').encode()
        (args.out / filename).write_bytes(raw)
        outputs.append({'case_id': name, 'fixture': filename,
                        'fixture_sha256': digest(raw),
                        'fragments': fixture['expected']['fragments_completed'],
                        'visible_sha256': case['physical_reference']['rgba8_sha256']})
    index = {'schema': 'adreno-a650-native-physical-fixtures-v1',
             **hashes, 'cases': outputs}
    (args.out / 'index.json').write_text(json.dumps(index, indent=2) + '\n')
    print(json.dumps(index, indent=2))


if __name__ == '__main__':
    main()
