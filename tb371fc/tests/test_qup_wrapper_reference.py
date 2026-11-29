#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Compiled checks for the narrow, opt-in 0x008c0004 QUP version reference.

Reuse the owned QMP/QTest transport. The value is an existing virtual GENI
compatibility identity, not a measurement of the physical tablet. QTest's OK
is not a MemTxResult; negative checks require the actual rejection log, the
exact active mapping, and unchanged register state.
"""
import argparse
import json
from pathlib import Path
import traceback

from geni_i2c_test_transport import I2CRig, put_json, sha, verify_i2c_cleanup
from test_geni_i2c_sm8250 import core_diagnostics, legacy_world, strict_leaves, world

if not __debug__:
    raise SystemExit('Acceptance requires assertions; do not use Python -O.')

ADDRESS = 0x008c0004
VERSION = 0x20050000
NAME = 'tb371fc.synthetic-qup-i2c-version'
LEGACY_BASE = 0x00ac0000
LEGACY_NAME = 'tb371fc.synthetic-qup-version'


def mapping(r, enabled):
    tree = r.monitor('human-monitor-command', {'command-line': 'info mtree -f'})
    (r.directory / 'memory-map.txt').write_text(tree)
    leaves = strict_leaves(tree)
    wanted = [(ADDRESS, ADDRESS + 3, NAME)] if enabled else []
    nearby = [x for x in leaves if x[0] < 0x008c6000 and x[1] >= 0x008c0000]
    assert nearby == wanted, (nearby, wanted)
    assert [x for x in leaves if x[2] == NAME] == wanted
    assert [x for x in leaves if x[2] == LEGACY_NAME] == [
        (LEGACY_BASE, LEGACY_BASE + 0x5fff, LEGACY_NAME)]
    assert not [x for x in leaves if x[0] <= 0x009c0007 and x[1] >= 0x009c0004]
    return {'new_window': wanted, 'legacy_window_unchanged': True,
            'hs_reference_disabled_and_unmapped': True}


def read32(r, address):
    return int(r.qt(f'readl {address:#x}')[0], 0)


def rejected_unmapped(r, address, write=False):
    old = core_diagnostics(r.stderr())
    command = ('writel' if write else 'readl') + f' {address:#x}'
    if write:
        command += ' 0xdeadbeef'
    r.qt(command)
    added = core_diagnostics(r.stderr())[len(old):]
    expected = [('write' if write else 'read', address, 4, '(null)', 'rejected')]
    assert added == expected, (command, added, expected)
    return {'command': command, 'rejection': added}


def check_enabled(r):
    observations = []
    for _ in range(3):
        assert read32(r, ADDRESS) == VERSION
    for value in (0, 0xdeadbeef, 0xffffffff):
        old = r.stderr()
        command = f'writel {ADDRESS:#x} {value:#x}'
        r.qt(command)
        added = r.stderr()[len(old):].splitlines()
        expected = ('tb371fc: rejected reference QUP version write at '
                    f'{ADDRESS:#x} size=4 (read-only)')
        assert added == [expected], (command, added)
        assert read32(r, ADDRESS) == VERSION
        observations.append({'command': command, 'rejection': added})
    for width, size in (('b', 1), ('w', 2)):
        for write in (False, True):
            old = core_diagnostics(r.stderr())
            direction = 'write' if write else 'read'
            command = f'{direction}{width} {ADDRESS:#x}'
            if write:
                command += ' 0xff'
            r.qt(command)
            added = core_diagnostics(r.stderr())[len(old):]
            assert added == [(direction, 0, size, NAME, 'invalid size (min:4 max:4)')], (command, added)
            assert read32(r, ADDRESS) == VERSION
            observations.append({'command': command, 'rejection': added})
    # QTest's address_space buffer dispatcher splits across a 4-byte mapping.
    # Check every resulting invalid fragment, without claiming CPU atomicity.
    for width, address, fragments in (
        ('l', ADDRESS + 1, [(1, 1, NAME), (2, 2, NAME), (ADDRESS + 4, 1, '(null)')]),
        ('q', ADDRESS, [(ADDRESS + 4, 4, '(null)')]),
    ):
        for write in (False, True):
            old_text = r.stderr()
            old = core_diagnostics(old_text)
            direction = 'write' if write else 'read'
            command = f'{direction}{width} {address:#x}'
            if write:
                command += ' 0x12345678'
            r.qt(command)
            added = core_diagnostics(r.stderr())[len(old):]
            expected = [(direction, offset, size, region,
                         'rejected' if region == '(null)' else 'invalid size (min:4 max:4)')
                        for offset, size, region in fragments]
            assert added == expected, (command, added, expected)
            assert read32(r, ADDRESS) == VERSION
            observations.append({'command': command, 'rejection': added,
                                 'buffer_fragments_not_cpu_atomicity': True})
    for address in (0x008bfffc, 0x008c0000, 0x008c0008, 0x008c5ffc, 0x008c6000):
        for write in (False, True):
            observations.append(rejected_unmapped(r, address, write))
    r.monitor('system_reset')
    assert read32(r, ADDRESS) == VERSION
    assert read32(r, LEGACY_BASE + 4) == VERSION
    return observations


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', required=True)
    parser.add_argument('--machine', default='tb371fc,ufs-enabled=off,gcc-boot-configured=off')
    parser.add_argument('--out', required=True)
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=False)
    qemu = Path(args.qemu).resolve()
    report = {'schema': 'tb371fc-qup-wrapper-reference-v1', 'passed': False,
              'binary': {'path': str(qemu), 'bytes': qemu.stat().st_size, 'sha256': sha(qemu)},
              'reference_version': VERSION, 'physical_version_claimed': False,
              'qtest_ok_is_memtx_result': False, 'guest_cpu_executed': False,
              'checks': [], 'rejections': [], 'processes': []}
    expected_cleanup = {}
    try:
        for label, enabled in (('default', None), ('disabled', False), ('enabled', True)):
            r = I2CRig(args, out / label, enabled=enabled)
            try:
                before = {'i2c': world(r), 'uart': legacy_world(r)}
                mapped = mapping(r, enabled is True)
                assert read32(r, LEGACY_BASE + 4) == VERSION
                if enabled:
                    report['rejections'].extend(check_enabled(r))
                else:
                    for write in (False, True):
                        report['rejections'].append(rejected_unmapped(r, ADDRESS, write))
                assert {'i2c': world(r), 'uart': legacy_world(r)} == before
                report['checks'].append({'case': label, 'mapping': mapped,
                                         'i2c_and_uart_state_unchanged': True})
            finally:
                r.close()
            expected_cleanup[label] = 0
        report['processes'] = verify_i2c_cleanup(out, expected_cleanup)
        assert len(report['checks']) == 3 and len(report['rejections']) == 25
        assert sha(qemu) == report['binary']['sha256']
        report['passed'] = True
    except BaseException as exc:
        report['error'] = f'{type(exc).__name__}: {exc}'
        report['traceback'] = traceback.format_exc()
    put_json(out / 'result.json', report)
    print(json.dumps({key: report[key] for key in ('passed', 'checks', 'error') if key in report}))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
