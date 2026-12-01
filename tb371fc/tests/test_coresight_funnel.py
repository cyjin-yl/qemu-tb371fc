#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the twenty TB371FC CSTF reference control banks through real QTest.

The MMIO sequences include Linux's claim/enable/disable protocol and an ordinary
process checkpoint. No guest driver, ATB trace traffic or physical hardware runs.
"""
import argparse
import json
from pathlib import Path
import re
import traceback

from qce_bam_test_transport import Rig, file_channels, put_json, sha, verify_cleanup

BASES = (
    0x06005000, 0x06041000, 0x06042000, 0x06045000,
    0x06832000, 0x06846000, 0x06902000, 0x06983000,
    0x069c2000, 0x06ac2000, 0x06b04000, 0x06c0b000,
    0x06c2d000, 0x06c39000, 0x06c44000, 0x06e04000,
    0x06e12000, 0x06e22000, 0x07800000, 0x07810000,
)
CTRL, PRIORITY, ITCTRL = 0, 4, 0xf00
CLAIMSET, CLAIMCLR, LAR, LSR = 0xfa0, 0xfa4, 0xfb0, 0xfb4
AUTH, DEVARCH, DEVID, DEVTYPE = 0xfb8, 0xfbc, 0xfc8, 0xfcc
UNLOCK = 0xc5acce55
RESET = [0x300, 0xfac688, 0, 3]
REQUIRED = [
    'twenty-independent-4k-apertures-and-amba-enumeration',
    'documented-reference-reset-and-software-lock',
    'independent-control-priority-and-claim-masks',
    'linux-first-enable-last-disable-claim-protocol',
    'external-claim-prevents-first-enable-without-mutation',
    'management-raz-wi-and-no-integration-mode',
    'invalid-apb-accesses-and-reserved-hold-time-do-not-mutate',
    'system-reset-restores-all-twenty-instances',
    'ordinary-checkpoint-preserves-state-and-control-continuation',
    'every-created-child-is-actually-waited-and-reaped',
]

if not __debug__:
    raise SystemExit('Acceptance requires assertions; do not use -O.')


class FunnelRig(Rig):
    def read_funnel(self, offset, *, base=BASES[0], width='l'):
        self.count['device_mmio'] += 1
        return int(self.qt(f'read{width} {base + offset:#x}')[0], 0)

    def write_funnel(self, offset, value, *, base=BASES[0], width='l'):
        self.count['device_mmio'] += 1
        self.qt(f'write{width} {base + offset:#x} {value:#x}')

    def unlock(self, base):
        self.write_funnel(LAR, UNLOCK, base=base)
        assert self.read_funnel(LSR, base=base) == 1

    def lock(self, base):
        self.write_funnel(LAR, 0, base=base)
        assert self.read_funnel(LSR, base=base) == 3

    def claim(self, base):
        if self.read_funnel(CLAIMCLR, base=base):
            return False
        self.write_funnel(CLAIMSET, 2, base=base)
        if self.read_funnel(CLAIMCLR, base=base) == 2:
            return True
        self.write_funnel(CLAIMCLR, 2, base=base)
        return False

    def enable_port(self, base, port, priority):
        # Linux v6.12: claim only the first input, replace hold time with 7,
        # set the input bit, write priority, and restore the software lock.
        assert 0 <= port < 8
        self.unlock(base)
        control = self.read_funnel(CTRL, base=base)
        owned = self.claim(base) if not control & 0xff else True
        if owned:
            self.write_funnel(CTRL, (control & ~0xf00) | 0x700 | (1 << port),
                              base=base)
            self.write_funnel(PRIORITY, priority, base=base)
        self.lock(base)
        return owned

    def disable_port(self, base, port):
        self.unlock(base)
        control = self.read_funnel(CTRL, base=base) & ~(1 << port)
        self.write_funnel(CTRL, control, base=base)
        if not control & 0xff:
            assert self.read_funnel(CLAIMCLR, base=base) == 2
            self.write_funnel(CLAIMCLR, 2, base=base)
        self.lock(base)

    def bank(self, base):
        return [self.read_funnel(offset, base=base)
                for offset in (CTRL, PRIORITY, CLAIMCLR, LSR)]

    def state(self):
        return [self.bank(base) for base in BASES]


def reject(rig, offset, *, write=False, width='l', value=0x12345678):
    saved = rig.state()
    before = rig.stderr()
    count = before.count('arm-coresight-funnel: rejected')
    if write:
        rig.write_funnel(offset, value, width=width)
    else:
        rig.read_funnel(offset, width=width)
    after = rig.stderr()
    assert after.count('arm-coresight-funnel: rejected') == count + 1
    last = [line for line in after.splitlines()
            if 'arm-coresight-funnel: rejected' in line][-1]
    assert f"rejected {'write' if write else 'read'} offset={offset:#x} size=" in last
    assert rig.state() == saved
    return dict(offset=hex(offset), write=write, width=width,
                diagnostic=after[len(before):].strip())


def continuation(rig):
    for i, base in enumerate(BASES):
        rig.unlock(base)
        rig.write_funnel(CTRL, rig.read_funnel(CTRL, base=base) ^
                         (1 << ((i + 1) % 8)), base=base)
        rig.write_funnel(PRIORITY, rig.read_funnel(PRIORITY, base=base) ^
                         0xffffff, base=base)
        rig.write_funnel(CLAIMSET, (i + 4) & 0xf, base=base)
        rig.write_funnel(CLAIMCLR, i % 4, base=base)
        rig.lock(base)
    return rig.state()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', required=True)
    parser.add_argument('--out', required=True, type=Path)
    args = parser.parse_args()
    args.machine = 'tb371fc,ufs-enabled=off'
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    (out / 'streams').mkdir()
    report = dict(schema='tb371fc-coresight-funnel-v1', passed=False,
                  qemu_sha256=sha(args.qemu), test_sha256=sha(__file__),
                  checks=[], processes=[], migrations=[], access_rejections=[],
                  original_android_executed=False, guest_cpu_executed=False,
                  reference_port_count=8, geometry_is_model_configuration=True,
                  physical_register_values_measured=False,
                  atb_producer_present=False, atb_routing_implemented=False,
                  integration_implemented=False, migration_payloads_modified=False)

    def check(name, **evidence):
        assert name == REQUIRED[len(report['checks'])], name
        report['checks'].append(dict(name=name, passed=True, **evidence))

    try:
        source = FunnelRig(args, out / 'source')
        try:
            r, w = source.read_funnel, source.write_funnel
            flat = source.monitor('human-monitor-command',
                                  {'command-line': 'info mtree -f'})
            (out / 'memory-map.txt').write_text(flat)
            regions = []
            for line in flat.splitlines():
                if line.rstrip().endswith(': arm-coresight-funnel'):
                    match = re.search(r'([0-9a-fA-F]+)-([0-9a-fA-F]+)', line)
                    assert match, line
                    regions.append((int(match[1], 16), int(match[2], 16)))
            assert len(regions) == len(BASES)
            assert set(regions) == {(base, base + 0xfff) for base in BASES}
            before_identity = source.stderr()
            for base in BASES:
                # amba_read_periphid starts at resource end minus 0x20.
                pid = sum(r(0xfe0 + 4 * i, base=base) << (8 * i)
                          for i in range(4))
                cid = sum(r(0xff0 + 4 * i, base=base) << (8 * i)
                          for i in range(4))
                assert pid == 0x1bb908 and cid == 0xb105900d
                assert pid & 0xfffff == 0xbb908
                assert r(0xfd0, base=base) == 4
                assert r(DEVARCH, base=base) == 0
                assert r(DEVTYPE, base=base) == 0x12
                assert r(DEVID, base=base) == 0x28
                assert r(AUTH, base=base) == 0
            assert source.stderr() == before_identity
            check(REQUIRED[0], addresses=[hex(x) for x in BASES],
                  reference_periphid=hex(0x1bb908), dt_override=hex(0xbb908),
                  actual_r7_fault_register=hex(BASES[0] + 0xfe0))

            assert source.state() == [RESET] * len(BASES)
            before_locked = source.stderr()
            for base in BASES:
                assert r(CLAIMSET, base=base) == 0xf
                for offset in (CTRL, PRIORITY, CLAIMSET, CLAIMCLR, ITCTRL,
                               0xeec, 0xef0, 0xef4, 0xef8):
                    w(offset, 0xffffffff, base=base)
                w(LAR, UNLOCK ^ 1, base=base)
            assert source.state() == [RESET] * len(BASES)
            assert source.stderr() == before_locked
            check(REQUIRED[1])

            expected = []
            for i, base in enumerate(BASES):
                source.unlock(base)
                control = ((i % 15) << 8) | (1 << (i % 8)) | 0x80
                priority = (0x010203 * (i + 1)) & 0xffffff
                w(CTRL, 0xdead0000 | control, base=base)
                w(PRIORITY, 0xff000000 | priority, base=base)
                w(CLAIMSET, 0xffff0000 | (i & 0xf), base=base)
                w(CLAIMSET, 2, base=base)
                w(CLAIMCLR, 0xffff0002, base=base)
                source.lock(base)
                expected.append([control, priority, (i & 0xf) & ~2, 3])
            assert source.state() == expected
            check(REQUIRED[2], independent_banks=len(BASES))
            source.monitor('system_reset')

            for base in (BASES[0], BASES[1], BASES[10], BASES[-1]):
                assert source.enable_port(base, 6, 0xabcdef)
                assert source.bank(base) == [0x740, 0xabcdef, 2, 3]
                assert source.enable_port(base, 7, 0xabcdef)
                assert source.bank(base) == [0x7c0, 0xabcdef, 2, 3]
                source.disable_port(base, 6)
                assert source.bank(base) == [0x780, 0xabcdef, 2, 3]
                source.disable_port(base, 7)
                assert source.bank(base) == [0x700, 0xabcdef, 0, 3]
            check(REQUIRED[3], linux_driver_executed=False,
                  trace_delivery_claimed=False)

            source.unlock(BASES[0])
            w(CLAIMSET, 1)
            source.lock(BASES[0])
            saved = source.state()
            assert not source.enable_port(BASES[0], 0, 0x123456)
            assert source.state() == saved
            source.unlock(BASES[0])
            w(CLAIMCLR, 1)
            check(REQUIRED[4])

            for base in (BASES[0], BASES[-1]):
                source.unlock(base)
                saved = source.state()
                before = source.stderr()
                words = {offset: r(offset, base=base)
                         for offset in range(0xf00, 0x1000, 4)}
                for offset in words:
                    if offset not in (CLAIMSET, CLAIMCLR, LAR):
                        w(offset, 0xffffffff, base=base)
                assert {offset: r(offset, base=base)
                        for offset in words} == words
                for offset in (ITCTRL, LAR, DEVARCH, 0xf04, 0xf9c,
                               0xfc0, 0xfc4, 0xfd4, 0xfd8, 0xfdc, 0xfec):
                    assert r(offset, base=base) == 0
                assert source.stderr() == before
                assert source.state() == saved
            check(REQUIRED[5], management_words_per_instance=64,
                  all_ones_integration_write_enabled=False)

            for offset, write, width in (
                    (CTRL, True, 'b'), (CTRL, True, 'w'), (CTRL, True, 'q'),
                    (CTRL + 1, True, 'l'), (PRIORITY, False, 'b'),
                    (PRIORITY, False, 'w'), (PRIORITY, False, 'q'),
                    (PRIORITY + 1, False, 'l'), (LAR, True, 'b'),
                    (LAR, True, 'w'), (LAR, True, 'q'), (LAR + 1, True, 'l'),
                    (LSR, False, 'b'), (LSR, False, 'w'), (LSR, False, 'q'),
                    (LSR + 1, False, 'l'), (0x008, False, 'l'),
                    (0x008, True, 'l'), (0xeec, False, 'l'),
                    (0xeec, True, 'l'), (0xef0, False, 'l'),
                    (0xef0, True, 'l'), (0xef4, False, 'l'),
                    (0xef4, True, 'l'), (0xef8, False, 'l'),
                    (0xef8, True, 'l')):
                report['access_rejections'].append(
                    reject(source, offset, write=write, width=width))
            report['access_rejections'].append(
                reject(source, CTRL, write=True, value=0xf00))
            check(REQUIRED[6], rejected_accesses=len(report['access_rejections']))

            source.monitor('system_reset')
            assert source.state() == [RESET] * len(BASES)
            check(REQUIRED[7])
            saved = []
            for i, base in enumerate(BASES):
                source.unlock(base)
                control = ((i % 15) << 8) | (1 << (i % 8))
                priority = (0x010101 * (i + 1)) & 0xffffff
                claim = (3 * i + 1) & 0xf
                w(CTRL, control, base=base)
                w(PRIORITY, priority, base=base)
                w(CLAIMSET, claim, base=base)
                if not i % 2:
                    source.lock(base)
                saved.append([control, priority, claim, 3 if not i % 2 else 1])
            assert source.state() == saved
            stream = out / 'streams/funnel.mig'
            source.monitor('stop')
            assert source.monitor('query-status')['running'] is False
            source.monitor('migrate', file_channels(stream))
            assert source.migrate_wait()['status'] == 'completed'
            migration = dict(path=str(stream), bytes=stream.stat().st_size,
                             sha256=sha(stream), payload_modified=False)
            report['migrations'].append(migration)
            expected = [[control ^ (1 << ((i + 1) % 8)), priority ^ 0xffffff,
                         (claim | ((i + 4) & 0xf)) & ~(i % 4), 3]
                        for i, (control, priority, claim, lock) in enumerate(saved)]
            assert continuation(source) == expected
        finally:
            source.close()

        target = FunnelRig(args, out / 'target', incoming=True)
        try:
            target.monitor('migrate-incoming', file_channels(stream))
            assert target.migrate_wait()['status'] == 'completed'
            assert target.state() == saved
            assert continuation(target) == expected
            target.monitor('system_reset')
            assert target.state() == [RESET] * len(BASES)
            assert sha(stream) == migration['sha256']
            check(REQUIRED[8], saved_state=saved, continued_state=expected,
                  ordinary_migration=True, destination_reset_checked=True)
        finally:
            target.close()

        report['processes'] = verify_cleanup(out)
        assert len(report['processes']) == 2
        assert all(p['counters']['qom_set'] == 0 for p in report['processes'])
        assert sha(args.qemu) == report['qemu_sha256']
        assert sha(__file__) == report['test_sha256']
        check(REQUIRED[9], processes=2, forced_cleanup=False)
        assert [x['name'] for x in report['checks']] == REQUIRED
        report['passed'] = True
    except BaseException as error:
        report['error'] = f'{type(error).__name__}: {error}'
        report['traceback'] = traceback.format_exc()
    finally:
        put_json(out / 'result.json', report)
    if not report['passed']:
        print(report.get('traceback', report.get('error', 'Unknown failure')))
    print(json.dumps(dict(passed=report['passed'], checks=len(report['checks']),
                          error=report.get('error'), report=str(out / 'result.json'))))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
