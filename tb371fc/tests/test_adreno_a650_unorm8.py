#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Verify preserved physical A650 F32->RGBA8 evidence and conversion thresholds.

Physical outputs are loaded literally from vendor GLES captures.  The threshold
proof compares monotone candidate models over every nonnegative binary32 input
in [0,1]; it does not claim a billion physical samples or silicon internals.
"""
import argparse
from fractions import Fraction
import hashlib
import json
import math
from pathlib import Path
import re
import struct
import zlib

HERE = Path(__file__).resolve().parent
EVIDENCE = HERE / 'results/adreno-a650-unorm8-20261130'
STEP = Fraction(0x010101, 1 << 24)
ONE = 0x3f800000

def sha(data):
    return hashlib.sha256(data).hexdigest()

def f32(bits):
    return struct.unpack('<f', struct.pack('<I', bits))[0]

def first_word(predicate):
    lo, hi = 0, ONE
    assert not predicate(lo) and predicate(hi)
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if predicate(mid):
            hi = mid
        else:
            lo = mid
    return hi

def quantize(bits, method):
    x = f32(bits)
    if x <= 0:
        return 0
    if x >= 1:
        return 255
    if method == 'replicated_step_division_binary64':
        scaled = x / float(STEP)
    elif method == 'next_scale_binary64':
        scaled = x * f32(0x437f0001)
    elif method == 'next_input_binary64':
        scaled = f32(bits + 1) * 255
    else:
        raise AssertionError(method)
    return math.floor(scaled + .5)

def load_capture(name):
    path = EVIDENCE / name
    capture = json.loads((path / 'result.json').read_text())
    assert capture['success']
    assert all(c['passed'] for c in capture['checks'])
    assert all(c['float_exact'] and c['bits_exact'] for c in capture['cases'])
    count = len(capture['cases'])
    for attachment, size in [('rgba8', 4), ('rgba32f', 16), ('rgba32ui', 16)]:
        data = (path / (attachment + '.bin')).read_bytes()
        recorded = capture['attachments'][attachment]
        assert len(data) == count * size == recorded['bytes']
        assert sha(data) == recorded['sha256']
        assert data.hex() == recorded['hex']
        for i, case in enumerate(capture['cases']):
            actual = data[i * size:(i + 1) * size]
            expected = (bytes(case['rgba8']) if attachment == 'rgba8' else
                        struct.pack('<4I', *(int(w, 16) for w in case['input_words'])))
            assert actual == expected, (name, attachment, case['id'])
    binary = (path / 'program.bin').read_bytes()
    assert len(binary) == capture['program_binary']['bytes']
    assert sha(binary) == capture['program_binary']['sha256']
    return capture, binary

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--out', type=Path)
    args = ap.parse_args()
    captures = {}
    for name in ['mrt-001', 'boundaries-001', 'clamp-001']:
        captures[name], binary = load_capture(name)
        probe = {'mrt-001':'gles_precision_probe.py',
                 'boundaries-001':'gles_precision_boundaries.py',
                 'clamp-001':'gles_precision_clamp.py'}[name]
        assert sha((EVIDENCE / probe).read_bytes()) == captures[name]['probe_sha256']
        if name == 'mrt-001':
            first_binary = binary
        else:
            assert binary == first_binary

    # Verify the checked-in C regression contains literal measured input/output.
    literal = (HERE / 'fixtures/adreno-a650-unorm8-captures.inc').read_text()
    table = re.findall(r'\{ \{ (.*?) \}, \{ (.*?) \} \}', literal)
    measured = captures['boundaries-001']['cases'] + captures['clamp-001']['cases']
    assert len(table) == len(measured) == 328
    for (words, output), case in zip(table, measured):
        assert [int(w,16) for w in re.findall(r'UINT32_C\(0x([0-9a-f]+)\)', words)] == [
            int(w,16) for w in case['input_words']]
        assert [int(x) for x in output.split(',')] == case['rgba8']

    boundary = captures['boundaries-001']
    scalars = boundary['boundary_scalars'][:-1]  # final packing pad is zero
    values = [v for c in boundary['cases'][5:] for v in c['rgba8']][:-1]
    assert len(scalars) == len(values) == 1275
    methods = ['replicated_step_division_binary64', 'next_scale_binary64',
               'next_input_binary64']
    thresholds = []
    for k in range(255):
        samples = list(zip(scalars[k*5:k*5+5], values[k*5:k*5+5]))
        assert all(s['boundary'] == k for s, _ in samples)
        assert [s['ulp_delta'] for s, _ in samples] == [-2,-1,0,1,2]
        high = min(s['word'] for s,y in samples if y == k + 1)
        low = max(s['word'] for s,y in samples if y == k)
        assert low + 1 == high
        # Exact rational midpoint. The comparison has no floating point roundoff.
        midpoint = Fraction(2*k + 1, 2) * STEP
        exact = first_word(lambda w: Fraction.from_float(f32(w)) >= midpoint)
        models = {m:first_word(lambda w: quantize(w,m) >= k+1) for m in methods}
        assert high == exact and all(v == high for v in models.values()), (k, high, exact, models)
        assert all(quantize(s['word'],m) == y for s,y in samples for m in methods)
        thresholds.append({'low_code':k, 'last_low_word':f'{low:08x}',
                           'first_high_word':f'{high:08x}',
                           'midpoint_numerator':midpoint.numerator,
                           'midpoint_denominator':midpoint.denominator,
                           'pattern':''.join('L' if y==k else 'H' for _,y in samples)})
    for case in measured:
        for word, output in zip(case['input_words'], case['rgba8']):
            assert quantize(int(word,16), methods[0]) == output, case['id']

    # Original 26-case data remain untouched; the five color outputs are now
    # independently reproduced with highp ES3 plus bit-preserving MRT exports.
    legacy = {}
    for name in ['adreno-a650-physical-cases.json',
                 'adreno-a650-physical-edges.json',
                 'adreno-a650-physical-quantization.json']:
        legacy.update((c['id'],c) for c in json.loads((HERE/'fixtures'/name).read_text())['cases'])
    for case in captures['mrt-001']['cases']:
        old = legacy[case['id']]
        input_bytes = struct.pack('<4I', *(int(w,16) for w in case['input_words']))
        assert input_bytes.hex() == old['qemu_region_overrides']['palette']['initial_hex']
        assert all(p['rgba'] == case['rgba8'] for p in old['physical_reference']['changed_pixels'])

    # The vendor binary format here is a little-endian inflated length followed
    # by zlib. These four embedded instructions are the identified fragment
    # program. Decode their type/operand fields using Mesa's ir3-cat1.xml.
    inflated = zlib.decompress(first_binary[4:])
    assert len(inflated) == struct.unpack('<I', first_binary[:4])[0] == 10716
    words = list(struct.unpack_from('<4Q', inflated, 0x960))
    assert words == [0x20244b0000000000,0x20044b0400000000,
                     0x20044b0800000000,0x0300000000000000]
    decoded = []
    for i, word in enumerate(words[:-1]):
        dst_type, src_type = (word >> 46) & 7, (word >> 50) & 7
        assert dst_type == src_type == 1  # F32, not F16 or numeric conversion.
        assert ((word >> 40) & 3) == 3 and ((word >> 43) & 1)
        dst = (word >> 32) & 255
        source_kind = (word >> 53) & 3
        assert dst == 4*i and (word & 0xffffffff) == 0
        assert source_kind == (1 if i == 0 else 0)
        decoded.append(f'(rpt3)mov.f32f32 r{i}.x, (r)'+('c0.x' if i == 0 else 'r0.x'))
    decoded.append('end')
    report = {
        'passed':True,
        'physical_boundary_scalars':1275,
        'physical_original_color_scalars':20,
        'physical_clamp_and_interior_scalars':16,
        'physical_padding_scalars':1,
        'physical_vector_count':328,
        'all_float_and_integer_exports_exact':True,
        'legacy_color_cases_reproduced':5,
        'step':{'rational':'0x010101 / 2^24','binary32_word':'3b808080',
                'hexadecimal_literal':'0x1.0101p-8'},
        'candidate_models_with_identical_thresholds':methods,
        'model_domain_nonnegative_binary32_words_inclusive':['00000000','3f800000'],
        'model_domain_word_count':ONE+1,
        'proof_scope':'Monotone candidate models partition the complete binary32 domain at the same 255 first-high words; hardware was sampled at 1275 boundary neighbors, not exhaustively over that domain.',
        'hardware_scope':'Observed A650 RGBA8 mapping with dithering/blending/MSAA disabled, full-width shader exports; no claim about actual internal arithmetic or other formats.',
        'program_binary_sha256':sha(first_binary),
        'program_inflated_sha256':sha(inflated),
        'fragment_offset_in_inflated_binary':'0x960',
        'fragment_words':[f'{w:016x}' for w in words],
        'fragment_decoded':decoded,
        'thresholds':thresholds,
    }
    if args.out:
        args.out.write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({k:v for k,v in report.items() if k!='thresholds'},indent=2))
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
