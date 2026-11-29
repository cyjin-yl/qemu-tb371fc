#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Compare native A650 authored-AFUC execution with saved physical GLES pixels.

The default corpus has 26 cases. --geometry-only selects fixed-orange cases
from their actual input bytes (currently 21). Every selected case runs in a
separate QEMU process. Differences, native faults and timeouts fail the suite
but do not suppress subsequent cases. No physical device is accessed here.

Physical driver-compiled GLSL and the hand-authored native IR3 are distinct
programs. Color cases remain diagnostics, not isolated RB conversion proofs;
GLSL ES 1.00 gl_FragColor has mediump precision. Their differences are never
turned into expected passes. See ../docs/adreno-physical-review.md.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import signal
import struct
import subprocess
import sys
import time
import traceback

from make_adreno_physical_fixtures import case_id, digest, load_inputs, materialize_case

HERE = Path(__file__).resolve().parent
DEFAULT_MANIFESTS = tuple(HERE / 'fixtures' / name for name in (
    'adreno-a650-physical-cases.json',
    'adreno-a650-physical-edges.json',
    'adreno-a650-physical-quantization.json',
))
ORANGE = struct.pack('<4f', 1.0, 0.25, 0.0, 1.0)
SCOPE = {
    'native': 'authored AFUC -> hand-authored native VS/FS IR3 -> SMMU color writes',
    'physical': 'saved Adreno 650 driver-compiled GLES glReadPixels, lower-left RGBA8',
    'geometry': 'same exact float32 vertices and fixed orange input; compare all visible bytes and native target padding',
    'color': 'GLSL ES 1.00 gl_FragColor is mediump; native fixture exports f32; compiled physical IR3 was not captured',
    'limits': 'no original CP_DRAW/secure startup, texture, depth, blend, MSAA, UBWC, Android display or acceleration acceptance',
}


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2) + '\n')


def hash_file(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def comparison_class(case):
    palette = bytes.fromhex(case['qemu_region_overrides']['palette']['initial_hex'])
    return 'geometry_fixed_orange' if palette == ORANGE else 'color_precision_diagnostic'


def prepare_cases(base_path, manifest_paths, geometry_only):
    """Reject inconsistent evidence without preventing other cases from running."""
    selected, excluded, sources, errors, names = [], [], [], [], set()
    probe_sha = hash_file(HERE / 'gles_triangle_probe.py')
    for path in manifest_paths:
        try:
            base, manifest, hashes = load_inputs(base_path, path)
            sources.append({'manifest': path.name, **hashes,
                            'case_count': len(manifest['cases'])})
        except Exception:
            errors.append({'manifest': str(path), 'error': traceback.format_exc()})
            continue
        for index, case in enumerate(manifest['cases']):
            entry = {'case_id': case.get('id'), 'manifest': path.name,
                     'cases_sha256': hashes['cases_sha256']}
            try:
                name = case_id(case)
                if name in names:
                    raise ValueError(f'duplicate case id across manifests: {name}')
                names.add(name)
                fixture = materialize_case(base, case, hashes['cases_sha256'])
                if case['physical_reference']['source_sha256'] != probe_sha:
                    raise ValueError('physical capture probe hash differs from the preserved probe source')
                category = comparison_class(case)
                entry['comparison_class'] = category
                if category == 'geometry_fixed_orange':
                    if any(p['rgba'] != [255, 64, 0, 255]
                           for p in case['physical_reference']['changed_pixels']):
                        raise ValueError('fixed-orange geometry reference has an unexpected changed-pixel color')
                elif geometry_only:
                    excluded.append({**entry, 'reason': 'color precision diagnostic excluded by --geometry-only'})
                    continue
                entry['fixture'] = fixture
            except Exception:
                entry['preparation_error'] = traceback.format_exc()
                entry.setdefault('comparison_class', 'invalid_input')
                # Even --geometry-only must not hide malformed evidence.
                entry['source_case_id'] = entry['case_id']
                entry['case_id'] = f'invalid-{len(selected):03d}-{index}'
            selected.append(entry)
    return selected, excluded, sources, errors


def invoke_native(command, directory, timeout):
    """Keep subprocess logs and terminate the whole isolated group on timeout."""
    started = time.monotonic()
    proc = None
    timed_out = False
    with (directory / 'stdout.log').open('wb') as stdout, \
            (directory / 'stderr.log').open('wb') as stderr:
        try:
            proc = subprocess.Popen(command, cwd=directory, stdin=subprocess.DEVNULL,
                                    stdout=stdout, stderr=stderr, start_new_session=True)
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
        finally:
            if proc is not None:
                # QEMU inherits this group. A killed/crashed test must not
                # leave a running child behind before the next case starts.
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait()
    return {'returncode': proc.returncode, 'timed_out': timed_out,
            'elapsed_seconds': time.monotonic() - started}


def compare_target(fixture, actual):
    expected = bytes.fromhex(fixture['expected']['full_render_target_hex'])
    reference = bytes.fromhex(fixture['physical_reference']['rgba8_hex'])
    pitch = fixture['expected']['pitch_bytes']
    result = {'actual_target_bytes': len(actual), 'expected_target_bytes': len(expected),
              'actual_target_sha256': digest(actual), 'expected_target_sha256': digest(expected),
              'full_target_match': actual == expected,
              'physical_visible_sha256': digest(reference),
              'visible_match': False, 'pixel_differences': [], 'padding_differences': []}
    if len(actual) != len(expected):
        result['error'] = 'render-target byte count differs from the native fixture'
        return result
    visible = b''.join(actual[y * pitch:y * pitch + 32] for y in range(8))
    result['actual_visible_sha256'] = digest(visible)
    result['actual_visible_hex'] = visible.hex()
    result['visible_match'] = visible == reference
    for y in range(8):
        for x in range(8):
            offset = (y * 8 + x) * 4
            a, e = visible[offset:offset + 4], reference[offset:offset + 4]
            if a != e:
                result['pixel_differences'].append(
                    {'x': x, 'y': y, 'actual': list(a), 'physical': list(e)})
    for offset, (a, e) in enumerate(zip(actual, expected)):
        if a != e and (offset // pitch >= 8 or offset % pitch >= 32):
            result['padding_differences'].append({'byte_offset': offset,
                                                   'actual': a, 'initial': e})
    return result


def run_entry(entry, qemu, directory, timeout):
    directory.mkdir(parents=True, exist_ok=False)
    result = {k: v for k, v in entry.items() if k != 'fixture'}
    result.update({'passed': False, 'output_directory': str(directory),
                   'scope': SCOPE})
    try:
        if 'preparation_error' in entry:
            raise ValueError(entry['preparation_error'])
        fixture = entry['fixture']
        fixture_path = directory / 'fixture.json'
        write_json(fixture_path, fixture)
        result['fixture_sha256'] = hash_file(fixture_path)
        reference = bytes.fromhex(fixture['physical_reference']['rgba8_hex'])
        (directory / 'physical-reference.rgba8').write_bytes(reference)
        # A relative --out keeps UNIX socket names short even when the user
        # chooses a long output path. Each child has its own working directory.
        command = [sys.executable, str(HERE / 'test_adreno_a650_raster_afuc.py'),
                   '--qemu', str(qemu), '--fixture', str(fixture_path),
                   '--out', 'native', '--mode', 'readwrite']
        result['command'] = command
        result['process'] = invoke_native(command, directory, timeout)
        native_dir = directory / 'native' / 'readwrite'
        native_path = native_dir / 'result.json'
        if native_path.exists():
            native = json.loads(native_path.read_text())
            result['native_passed'] = native.get('passed') is True
            result['native_checks'] = native.get('checks', [])
            result['observed'] = native.get('observed')
            if 'error' in native:
                result['native_error'] = native['error']
        else:
            result['native_passed'] = False
            result['native_error'] = 'native result.json was not produced'
        actual_path = native_dir / 'render-target.bin'
        if actual_path.exists():
            result['comparison'] = compare_target(fixture, actual_path.read_bytes())
            visible_hex = result['comparison'].get('actual_visible_hex')
            if visible_hex is not None:
                (directory / 'native-visible.rgba8').write_bytes(bytes.fromhex(visible_hex))
        else:
            result['comparison'] = {'full_target_match': False, 'visible_match': False,
                                    'error': 'native render-target.bin was not produced'}
        result['passed'] = (result['process']['returncode'] == 0 and
                            not result['process']['timed_out'] and result['native_passed'] and
                            result['comparison']['full_target_match'] and
                            result['comparison']['visible_match'])
    except Exception:
        result['error'] = traceback.format_exc()
    write_json(directory / 'comparison.json', result)
    return result


def update_summary(summary, results, complete):
    summary['cases'] = results
    summary['complete'] = complete
    summary['counts']['completed'] = len(results)
    summary['counts']['passed'] = sum(row['passed'] for row in results)
    summary['counts']['failed'] = sum(not row['passed'] for row in results)
    summary['counts']['timed_out'] = sum(row.get('process', {}).get('timed_out', False)
                                        for row in results)
    summary['passed'] = (complete and len(results) == summary['counts']['selected'] and
                         bool(results) and not summary['manifest_errors'] and
                         all(row['passed'] for row in results))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', type=Path, required=True)
    parser.add_argument('--base', type=Path,
                        default=HERE / 'fixtures' / 'adreno-a650-triangle.json')
    parser.add_argument('--cases-json', type=Path, action='append',
                        help='repeat to override the three default physical manifests')
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--geometry-only', action='store_true')
    parser.add_argument('--timeout-per-case', type=float, default=60.0)
    args = parser.parse_args(argv)
    if not math.isfinite(args.timeout_per_case) or args.timeout_per_case <= 0:
        parser.error('--timeout-per-case must be positive and finite')
    qemu = args.qemu.resolve(strict=True)
    if not qemu.is_file() or not os.access(qemu, os.X_OK):
        parser.error('--qemu must name an executable file')
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    entries, excluded, sources, errors = prepare_cases(
        args.base, args.cases_json or DEFAULT_MANIFESTS, args.geometry_only)
    summary = {
        'schema': 'adreno-a650-native-physical-comparison-v1',
        'started_utc': datetime.now(timezone.utc).isoformat(),
        'scope': SCOPE, 'geometry_only': args.geometry_only,
        'qemu': str(qemu), 'qemu_sha256': hash_file(qemu),
        'runner_sha256': hash_file(Path(__file__)),
        'afuc_harness_sha256': hash_file(HERE / 'test_adreno_a650_raster_afuc.py'),
        'raster_harness_sha256': hash_file(HERE / 'test_adreno_a650_raster.py'),
        'generator_sha256': hash_file(HERE / 'make_adreno_physical_fixtures.py'),
        'capture_probe_sha256': hash_file(HERE / 'gles_triangle_probe.py'),
        'manifests': sources, 'manifest_errors': errors, 'excluded': excluded,
        'counts': {'selected': len(entries), 'excluded': len(excluded),
                   'geometry': sum(x.get('comparison_class') == 'geometry_fixed_orange' for x in entries),
                   'color_diagnostics': sum(x.get('comparison_class') == 'color_precision_diagnostic' for x in entries)},
    }
    results = []
    update_summary(summary, results, False)
    write_json(out / 'summary.json', summary)
    for index, entry in enumerate(entries):
        directory = out / 'cases' / f'{index:03d}-{entry["case_id"]}'
        result = run_entry(entry, qemu, directory, args.timeout_per_case)
        results.append(result)
        update_summary(summary, results, False)
        write_json(out / 'summary.json', summary)
        comparison = result.get('comparison', {})
        differences = len(comparison.get('pixel_differences', [])) if 'pixel_differences' in comparison else 'unavailable'
        label = 'PASS' if result['passed'] else 'FAIL'
        print(f'[{index + 1}/{len(entries)}] {label} {entry["case_id"]}: '
              f'{entry["comparison_class"]}; differing pixels={differences}', flush=True)
    update_summary(summary, results, True)
    write_json(out / 'summary.json', summary)
    print(json.dumps({'passed': summary['passed'], 'counts': summary['counts'],
                      'manifest_errors': len(errors), 'summary': str(out / 'summary.json'),
                      'scope': SCOPE}, indent=2))
    return 0 if summary['passed'] else 1


if __name__ == '__main__':
    sys.exit(main())
