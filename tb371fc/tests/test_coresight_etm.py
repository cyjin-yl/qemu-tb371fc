#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""QTest the eight fixed-authentication ETMv4.2 programming interfaces.

Uses real MMIO, ordinary QEMU migration and the existing child-owner transport.
It does not execute Linux, authenticate debugging or generate instruction trace.
"""
import argparse
import json
from pathlib import Path
import re
import traceback

from qce_bam_test_transport import (Rig, file_channels, put_json, sha,
                                    verify_cleanup)

BASES = tuple(0x07040000 + i * 0x100000 for i in range(8))
PRG, STATUS, CONFIG, EVENT0, EVENT1 = 0x004, 0x00c, 0x010, 0x020, 0x024
SYNC, TRACEID, VIEW, IDR = 0x034, 0x040, 0x080, 0x1e0
OSLAR, OSLSR, PDCR, PDSR = 0x300, 0x304, 0x310, 0x314
CLAIMSET, CLAIMCLR, AFF0, AFF1 = 0xfa0, 0xfa4, 0xfa8, 0xfac
LAR, LSR, AUTH, ARCH, TYPE = 0xfb0, 0xfb4, 0xfb8, 0xfbc, 0xfcc
UNLOCK = 0xc5acce55
IDRS = [1, 0x4100f420, 0x20001088, 0x02700000, 0, 0x70000, 0, 0]
STATE = (PRG, STATUS, CONFIG, EVENT0, EVENT1, TRACEID, VIEW,
         OSLSR, PDCR, CLAIMCLR, LSR, AUTH, AFF0, AFF1)
CONFIG_MASK, VIEW_MASK = 0x80c0, 0x7004ff
VIEW_RES1 = 0x200
ABSENT = (0, 0x008, 0x018, 0x028, 0x02c, 0x030, 0x038, 0x03c, 0x044,
          0x084, 0x088, 0x08c, 0x100, 0x118, 0x11c, 0x120,
          0x140, 0x150, 0x160, 0x180, 0x194, 0x1c0, 0x1dc,
          0x200, 0x204, 0x208, 0x27c, 0x280, 0x2a0, 0x2c0,
          0x308, 0x318, 0x380, 0x400, 0x480, 0x500, 0x580, 0x600,
          0x640, 0x680, 0x684, 0x688, 0x68c, 0x700, 0xe80, 0xefc,
          0xf00, 0xf04, 0xf9c, 0xfc0, 0xfc4, 0xfc8)

if not __debug__:
    raise SystemExit('Acceptance requires assertions; do not use -O.')


class ETMRig(Rig):
    def r(self, offset, i=0, width='l'):
        self.count['device_mmio'] += 1
        return int(self.qt(f'read{width} {BASES[i] + offset:#x}')[0], 0)

    def w(self, offset, value, i=0, width='l'):
        self.count['device_mmio'] += 1
        self.qt(f'write{width} {BASES[i] + offset:#x} {value:#x}')

    def state(self):
        # Excludes the read-sensitive PDSR.
        return [[self.r(offset, i) for offset in STATE] for i in range(8)]


def reject(rig, offset, width, write):
    saved, before = rig.state(), rig.stderr()
    if write:
        rig.w(offset, UNLOCK, width=width)
    else:
        rig.r(offset, width=width)
    size = dict(b=1, w=2, l=4, q=8)[width]
    expected = (f"arm-coresight-etm: rejected {'write' if write else 'read'} "
                f"offset={offset:#x} size={size}")
    added = rig.stderr()[len(before):]
    assert added.strip() == expected, added
    assert rig.state() == saved


def continuation(rig):
    power = [rig.r(PDSR, i) for i in range(8)]
    for i in range(8):
        rig.w(LAR, UNLOCK, i)
        rig.w(PRG, 0, i)
        rig.w(OSLAR, 0, i)
        rig.w(CLAIMSET, 8, i)
        rig.w(CLAIMCLR, 1 << (i % 3), i)
        rig.w(TRACEID, 0x20 + i, i)
        rig.w(PRG, 1, i)
        assert rig.r(STATUS, i) == 0
        assert rig.r(AUTH, i) == 8
        rig.w(OSLAR, 1, i)
        assert rig.r(STATUS, i) == 3
        rig.w(LAR, 0, i)
    return dict(first_power_reads=power, state=rig.state())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', required=True, type=Path)
    parser.add_argument('--out', required=True, type=Path)
    args = parser.parse_args()
    args.machine = 'tb371fc,ufs-enabled=off'
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    (out / 'streams').mkdir()
    report = dict(passed=False, qemu_sha256=sha(args.qemu),
                  test_sha256=sha(__file__), checks=[],
                  guest_cpu_executed=False, linux_probe_executed=False,
                  physical_etm_identity_measured=False,
                  trace_generation_implemented=False, authentication_status=8,
                  migration_payload_modified=False)

    def check(name):
        report['checks'].append(name)

    try:
        source = ETMRig(args, out / 'source')
        try:
            r, w = source.r, source.w
            flat = source.monitor('human-monitor-command',
                                  {'command-line': 'info mtree -f'})
            rows = []
            for line in flat.splitlines():
                if line.rstrip().endswith(': arm-coresight-etm'):
                    match = re.search(r'([0-9a-fA-F]+)-([0-9a-fA-F]+)', line)
                    assert match, line
                    rows.append((int(match[1], 16), int(match[2], 16)))
            assert len(rows) == 8
            assert set(rows) == {(base, base + 0xfff) for base in BASES}
            reset = source.state()
            before = source.stderr()
            for i in range(8):
                cpu_affinity = source.monitor('qom-get', {
                    'path': f'/machine/cpu{i}', 'property': 'mp-affinity'})
                assert r(AFF0, i) == (cpu_affinity | 0x80000000) & 0xffffffff
                assert r(AFF1, i) == cpu_affinity >> 32
                cid = sum(r(0xff0 + j * 4, i) << (j * 8) for j in range(4))
                pid = sum(r(0xfe0 + j * 4, i) << (j * 8) for j in range(4))
                assert cid == 0xb105900d and pid == 0xbb000
                assert r(ARCH, i) == 0x47724a13 and r(TYPE, i) == 0x13
                assert [r(IDR + j * 4, i) for j in range(8)] == IDRS
                # v4.2 zero encodings retain one event and the FALSE/TRUE pair.
                assert ((r(IDR, i) >> 10) & 3) + 1 == 1
                assert ((r(IDR + 16, i) >> 16) & 15) + 1 == 1
                assert r(OSLSR, i) == 10 and r(LSR, i) == 3
                assert r(PRG, i) == 0 and r(STATUS, i) == 3
                assert r(CONFIG, i) == 1 and r(SYNC, i) == 12
                assert r(VIEW, i) == VIEW_RES1
                assert r(PDSR, i) == r(PDSR, i) == 0x23
                assert r(AUTH, i) == 8
                assert r(LAR, i) == r(OSLAR, i) == 0
            assert source.stderr() == before
            check('eight-apertures-valid-v42-identification-and-cpu-affinity')

            # MMIO access is independent of OS Lock and authentication.
            for i in range(8):
                locked_before = source.state()
                for offset in (OSLAR, PRG, PDCR, CONFIG, EVENT0,
                               EVENT1, TRACEID, VIEW, CLAIMSET):
                    w(offset, 0xffffffff, i)
                assert source.state() == locked_before
                assert r(PDSR, i) == 0x23  # Locked reads retain STICKYPD.
                w(LAR, UNLOCK, i)
                assert r(LSR, i) == 1
                assert r(PDSR, i) == 0x23 and r(PDSR, i) == 0x21
                w(CONFIG, 0xffffffff, i)  # Legal even with OS Lock set.
                w(EVENT0, 0xffffffff, i)
                w(EVENT1, 0xffffffff, i)
                w(TRACEID, 0xffffffff, i)
                w(VIEW, 0, i)
                assert r(VIEW, i) == VIEW_RES1
                w(VIEW, 0xffffffff, i)
                w(PDCR, 0xffffffff, i)
                assert r(CONFIG, i) == 1 | CONFIG_MASK
                assert r(EVENT0, i) == 0xff and r(EVENT1, i) == 1
                assert r(TRACEID, i) == 0x7f
                assert r(VIEW, i) == VIEW_RES1 | VIEW_MASK
                assert r(PDCR, i) == 8
                w(PRG, 1, i)
                assert r(STATUS, i) == 3  # OS Lock disables tracing, not MMIO.
                w(OSLAR, 0, i)
                assert r(STATUS, i) == 0  # Auth off must not fake stuck IDLE.
                w(CONFIG, 0, i)
                assert r(CONFIG, i) == 1 | CONFIG_MASK
                w(LAR, 0, i)
                w(OSLAR, 1, i)
                w(PRG, 0, i)
                assert r(OSLSR, i) == 8 and r(PRG, i) == 1
                assert r(STATUS, i) == 0  # Software Lock does not disable.
                w(LAR, UNLOCK, i)
                w(OSLAR, 1, i)
                assert r(PRG, i) == 1 and r(STATUS, i) == 3
                w(PRG, 0, i)
                w(OSLAR, 0, i)
                w(PDCR, 0, i)
                assert r(PDSR, i) == 1
            check('software-os-locks-power-and-finite-idle')

            before = source.stderr()
            for i in range(8):
                saved = source.state()
                for offset in ABSENT:
                    assert r(offset, i) == 0
                    w(offset, 0xffffffff, i)
                    assert r(offset, i) == 0
                for offset in (AUTH, ARCH, TYPE, SYNC, IDR, AFF0, AFF1,
                               0xfe0, 0xfe4, 0xfe8, 0xffc):
                    old = r(offset, i)
                    w(offset, 0xffffffff, i)
                    assert r(offset, i) == old
                assert source.state() == saved
            # Zero on a bus error is not a pass.
            assert source.stderr() == before
            check('reserved-resources-and-immutable-identities')

            # Required writes in actual Linux 6.12.114 etm4_enable_hw() for
            # these IDR counts. This MMIO sequence does not execute Linux.
            for i in range(8):
                w(LAR, UNLOCK, i)
                w(OSLAR, 0, i)
                w(CLAIMSET, 2, i)
                assert r(CLAIMCLR, i) == 2
                w(PRG, 0, i)
                assert r(STATUS, i) & 1
                for offset, value in ((CONFIG, 1), (0x018, 0), (EVENT0, 0),
                                      (EVENT1, 0), (0x030, 0), (SYNC, 12),
                                      (0x038, 0), (0x03c, 0), (TRACEID, 0x10+i),
                                      (VIEW, 1), (0x084, 0), (0x088, 0),
                                      (0x680, 0), (0x688, 0), (PDCR, 8)):
                    w(offset, value, i)
                w(PRG, 1, i)
                assert r(STATUS, i) & 1 == 0
                assert r(AUTH, i) == 8
                w(LAR, 0, i)
            assert source.stderr() == before
            check('linux-v6-12-114-register-sequence-with-auth-still-disabled')

            for width in ('b', 'w', 'q'):
                for write in (False, True):
                    reject(source, LAR, width, write)
            for offset in (LAR + 1, CONFIG + 2):
                for write in (False, True):
                    reject(source, offset, 'l', write)
            reject(source, 0xffc, 'q', True)
            check('malformed-transactions-rejected-without-partial-mutation')

            source.monitor('system_reset')
            assert source.state() == reset
            for i in range(8):
                assert r(PDSR, i) == 0x23
                w(LAR, UNLOCK, i)
                w(CLAIMSET, i + 1, i)
                w(CONFIG, (i & 3) << 6, i)
                w(EVENT0, i & 1, i)
                w(EVENT1, i & 1, i)
                w(TRACEID, 0x10 + i, i)
                w(VIEW, (i << 20) | 1, i)
                w(PDCR, (i & 1) << 3, i)
                w(OSLAR, i & 1, i)
                w(PRG, (i >> 1) & 1, i)
                if i % 3 == 0:
                    r(PDSR, i)  # Preserve both sticky and cleared instances.
                if i % 2 == 0:
                    w(LAR, 0, i)
            saved = source.state()
            assert [row[9] for row in saved] == list(range(1, 9))
            stream = out / 'streams/etm.mig'
            source.monitor('stop')
            source.monitor('migrate', file_channels(stream))
            assert source.migrate_wait()['status'] == 'completed'
            migration_sha = sha(stream)
            expected = continuation(source)
            check('reset-and-independent-eight-instance-migratable-state')
        finally:
            source.close()

        target = ETMRig(args, out / 'target', incoming=True)
        try:
            target.monitor('migrate-incoming', file_channels(stream))
            assert target.migrate_wait()['status'] == 'completed'
            assert target.state() == saved
            assert continuation(target) == expected
            assert sha(stream) == migration_sha
            check('ordinary-checkpoint-and-continuation')
        finally:
            target.close()

        report['processes'] = verify_cleanup(out)
        assert len(report['processes']) == 2
        assert all(p['counters']['qom_set'] == 0 for p in report['processes'])
        assert sha(args.qemu) == report['qemu_sha256']
        assert sha(__file__) == report['test_sha256']
        report['migration_sha256'] = migration_sha
        report['passed'] = True
    except BaseException as error:
        report['error'] = f'{type(error).__name__}: {error}'
        report['traceback'] = traceback.format_exc()
    finally:
        put_json(out / 'result.json', report)
    if not report['passed']:
        print(report.get('traceback', report.get('error', 'Unknown failure')))
    print(json.dumps(dict(passed=report['passed'], checks=len(report['checks']),
                          report=str(out / 'result.json'))))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
