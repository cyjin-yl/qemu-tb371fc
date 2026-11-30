#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Captured driver VS/FS through original SQE, HLSQ constants and real GPU DMA.

The supplied OEM SQE stays external. This diagnostic installs its original
handlers, without authenticating secure firmware startup. Shader bytes and
color oracles come from the preserved physical program; the 8x8 target and
negative command streams are explicit diagnostic constructions. No physical
device is accessed and no new physical acceptance is claimed by this test.
"""
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import signal
import struct
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
SQE_SHA256 = 'b4c27420fd6a5c6b511b254cc0fad8cdd40eea38ceb3418f895a1084f4460487'


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def constant_command(stage, units, offset=0, source=0):
    return offset | (1 << 14) | (source << 16) | (stage << 18) | (units << 22)


def reg(fixture, register, value):
    settings = dict(fixture['registers_dword'])
    settings[register] = value
    fixture['registers_dword'] = sorted(settings.items())


def fault(fixture, mask, raster_faults, *messages):
    fixture['expected_fault'] = {'cp_interrupt_mask': mask,
                                 'raster_faults': raster_faults,
                                 'log_contains': list(messages)}
    return fixture


def indirect(fixture):
    for i, stage in enumerate((8, 12)):
        packet = fixture['cp_prefix_packets'][i]
        words = packet['payload'][3:]
        assert len(words) <= 16
        words += [0] * (16 - len(words))
        address = 0x600050000 + i * 0x1000
        data = struct.pack('<16I', *words)
        fixture['regions'].append({
            'name': 'vs_constants' if i == 0 else 'fs_constants',
            'gpu_va_hex': hex(address), 'size': len(data),
            'required_permissions': 'R', 'initial_hex': data.hex(),
        })
        packet['payload'] = [constant_command(stage, 4, source=2),
                             address & 0xffffffff, address >> 32]
    return fixture


def cases(directory):
    out = []
    for name in ('fractional_color', 'half_color', 'quant_base',
                 'quant_prev_ulp', 'quant_next_ulp'):
        fixture = json.loads((directory / (name + '.json')).read_text())
        out.append((name, fixture, 1, False))
    base = out[0][1]
    f = copy.deepcopy(base)
    reg(f, 0xa091, 0)  # No VFD fetch/decode: unused slot is not a prerequisite.
    out.append(('zero-vfd-step-register', f, 1, False))
    out.append(('two-draws-retain-loaded-constants', copy.deepcopy(base), 2, False))
    out.append(('indirect-stage-constants', indirect(copy.deepcopy(base)), 1, False))
    f = copy.deepcopy(base)
    vs = f['cp_prefix_packets'][0]['payload'][3:]
    f['cp_prefix_packets'][:1] = [
        {'opcode': 0x32, 'payload': [constant_command(8, 1), 0, 0, *vs[:4]]},
        {'opcode': 0x32, 'payload': [constant_command(8, 1, offset=1), 0, 0, *vs[4:]]},
    ]
    out.append(('nonzero-destination-retains-first-vector', f, 1, False))
    f = copy.deepcopy(base)
    reg(f, 0xa980, 0x01000100)  # Only r0-r1; native FS also writes r2.
    out.append(('underdeclared-fs-registers', fault(f, 4, 1,
        'raster ir3-fault: stage=1', 'pc=0x2'), 1, False))
    f = copy.deepcopy(base)
    f['cp_prefix_packets'][0]['payload'] = [constant_command(8, 1), 0, 0,
                                           *f['cp_prefix_packets'][0]['payload'][3:7]]
    out.append(('uninitialized-vs-constant-hole', fault(f, 4, 1,
        'raster ir3-fault: stage=0', 'pc=0x6'), 1, False))
    f = copy.deepcopy(base)
    reg(f, 0xbb10, 0x100)
    out.append(('fs-constant-outside-allocation', fault(f, 4, 1,
        'raster ir3-fault: stage=1', 'pc=0x0'), 1, False))
    f = copy.deepcopy(base)
    f['cp_prefix_packets'][0]['payload'] = f['cp_prefix_packets'][0]['payload'][:7]
    out.append(('partial-direct-load-never-completes-draw', fault(f, 2, 0,
        'GPU register write fault at DWORD 0x9840'), 1, False))
    f = copy.deepcopy(base)
    f['cp_prefix_packets'][0]['payload'][0] = constant_command(8, 1)
    out.append(('direct-load-overrun-stops-at-data-port', fault(f, 2, 0,
        'GPU register write fault at DWORD 0xb823'), 1, False))
    f = copy.deepcopy(base)
    f['cp_prefix_packets'][0]['payload'][0] = constant_command(12, 2)
    out.append(('wrong-stage-rejected-at-geom-port', fault(f, 2, 0,
        'GPU register write fault at DWORD 0xb820'), 1, False))
    f = indirect(copy.deepcopy(base))
    f['regions'] = [r for r in f['regions'] if r['name'] != 'vs_constants']
    out.append(('indirect-unmapped-source-fault', fault(f, 32, 0,
        'GPU register write fault at DWORD 0xb820'), 1, False))
    f = indirect(copy.deepcopy(base))
    source = next(r for r in f['regions'] if r['name'] == 'vs_constants')
    source.update(gpu_va_hex='0x60005fff0', size=16,
                  initial_hex=source['initial_hex'][:32])
    f['cp_prefix_packets'][0]['payload'][1:] = [0x5fff0, 6]
    out.append(('indirect-page-fault-after-four-words', fault(f, 32, 0,
        'GPU register write fault at DWORD 0xb820'), 1, False))
    f = indirect(copy.deepcopy(base))
    f['cp_prefix_packets'][0]['payload'][0] = constant_command(8, 1, source=2)
    out.append(('unsupported-indirect-granularity', fault(f, 2, 0,
        'GPU register write fault at DWORD 0xb820'), 1, False))
    out.append(('render-target-write-permission', copy.deepcopy(base), 1, True))
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', type=Path, required=True)
    parser.add_argument('--sqe', type=Path, required=True)
    parser.add_argument('--fixtures', type=Path,
                        default=HERE / 'fixtures/adreno-a650-driver-vsfs')
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--timeout', type=float, default=120)
    args = parser.parse_args()
    args.qemu = args.qemu.resolve(strict=True)
    args.sqe = args.sqe.resolve(strict=True)
    assert digest(args.sqe) == SQE_SHA256
    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    summary = {'passed': False, 'physical_execution': False,
               'qemu_sha256': digest(args.qemu), 'sqe_sha256': SQE_SHA256,
               'scope': __doc__, 'cases': []}
    for index, (name, fixture, draws, readonly) in enumerate(cases(args.fixtures)):
        directory = args.out / f'{index:02d}-{name}'
        directory.mkdir()
        fixture_path = directory / 'fixture.json'
        fixture_path.write_text(json.dumps(fixture, indent=2) + '\n')
        mode = 'readonly' if readonly else 'readwrite'
        command = [sys.executable, str(HERE / 'test_adreno_a650_raster.py'),
                   '--qemu', str(args.qemu), '--sqe', str(args.sqe),
                   '--fixture', str(fixture_path), '--mode', mode,
                   '--draws', str(draws), '--out', 'native']
        entry = {'name': name, 'command': command,
                 'fixture_sha256': digest(fixture_path), 'passed': False}
        started = time.monotonic()
        with (directory / 'runner.log').open('w') as log:
            proc = subprocess.Popen(command, cwd=directory, stdout=log,
                                    stderr=subprocess.STDOUT, start_new_session=True)
            try:
                proc.wait(timeout=args.timeout)
            except subprocess.TimeoutExpired:
                entry['timed_out'] = True
            finally:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait()
        entry.update(returncode=proc.returncode,
                     seconds=round(time.monotonic() - started, 3))
        result_path = directory / 'native' / mode / 'result.json'
        if result_path.exists():
            native = json.loads(result_path.read_text())
            entry['observed'] = native.get('observed')
            entry['checks'] = native.get('checks')
            entry['error'] = native.get('error')
            entry['passed'] = (proc.returncode == 0 and native.get('passed') is True
                               and native.get('sqe_sha256') == SQE_SHA256)
        summary['cases'].append(entry)
        (args.out / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
        print(name, 'PASS' if entry['passed'] else 'FAIL', flush=True)
    summary['passed'] = all(c['passed'] for c in summary['cases'])
    summary['passed_count'] = sum(c['passed'] for c in summary['cases'])
    summary['case_count'] = len(summary['cases'])
    (args.out / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
    return 0 if summary['passed'] else 1


if __name__ == '__main__':
    sys.exit(main())
