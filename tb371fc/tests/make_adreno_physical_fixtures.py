#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Materialize native A650 raster inputs using physical GLES pixel references.

Only the VFD vertex buffer and palette buffer are changed. The native VS/FS,
SQE command, SMMU mapping and all register values come from the existing base
fixture. No reference bytes are supplied to the emulator's implementation.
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


def load_inputs(base_path, cases_path):
    base_bytes, cases_bytes = base_path.read_bytes(), cases_path.read_bytes()
    base, manifest = json.loads(base_bytes), json.loads(cases_bytes)
    if digest(base_bytes) != manifest['qemu_fixture_sha256']:
        raise ValueError('base fixture changed; inspect its actual register/shader semantics before reusing these inputs')
    viewport = manifest['viewport']
    if (viewport['width'], viewport['height'], viewport['origin'],
            viewport['format'], viewport['initial_byte']) != (
            8, 8, 'lower-left', 'RGBA8_UNORM', 0xa5):
        raise ValueError('these physical references require lower-left 8x8 RGBA8 with the recorded initial bytes')
    if (base['expected']['visible_width'], base['expected']['height']) != (8, 8):
        raise ValueError('these physical references require the 8x8 viewport')
    return base, manifest, {'base_fixture_sha256': digest(base_bytes),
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
