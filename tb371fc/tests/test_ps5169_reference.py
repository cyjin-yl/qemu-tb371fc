#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise actual GENI SE9 transactions against an explicit PS5169 fixture.

All handoff bytes, including revision 0xbeef, are synthetic input. They are
not a register capture or a silicon reset specification. No guest CPU or
USB/DP electrical link is exercised by this component test.
"""
import argparse
import datetime
import json
from pathlib import Path
import time
import traceback
from types import SimpleNamespace

from geni_i2c_test_contract import *
from geni_i2c_test_transport import file_channels, put_json, sha, verify_i2c_cleanup
from test_geni_i2c_sm8250 import set_vote, run_operations, reject_stream
from test_mm8013_normal import NormalRig
from test_ktz8866_reference import configure, mode, clear, finish, smmu

if not __debug__:
    raise SystemExit('Assertions are required; do not use Python -O.')

SE, ADDRESS = 9, 0x28
GP0 = 1 << 9
MACHINE = 'tb371fc,ufs-enabled=off,gcc-boot-configured=off,ps5169-reference=on'
TUNING = (0x50, 0x51, 0x52, 0x54, 0x5c, 0x5d, 0x5e, 0x77, 0x78, 0x8d, 0x90)
TX_IOVA, RX_IOVA = 0x10000, 0x20000
TX_PA, RX_PA = 0x80010000, 0x80020000


def ep(r, name):
    return r.monitor('qom-get', {'path': '/machine/ps5169', 'property': name})


def initialize(r):
    r.start_qtest()
    # Public GCC vote: wrapper-1 M/S AHB and SE9.
    set_vote(r, 0x52008, 0x100000 | 0x200000 | 0x800000, True)
    configure(r, SE)


def write(r, payload, *, address=ADDRESS, stretch=False, failure=0):
    clear(r, SE)
    mode(r, SE)
    r.write(SE, TX_LEN, len(payload))
    r.write(SE, M_CMD, command_value(1, address, stretch))
    if r.qom(SE, 'command-active'):
        r.write(SE, TX_WM, 1)
        r.write(SE, TX_FIFO, int.from_bytes(payload, 'little'))
    finish(r, SE, failure=failure)
    clear(r, SE)


def read(r, register, length=1, *, combined=False, failure=0):
    clear(r, SE)
    mode(r, SE)
    if combined:
        r.write(SE, TX_LEN, 1)
        r.write(SE, RX_LEN, length)
        r.write(SE, M_CMD, command_value(3, ADDRESS))
        r.write(SE, TX_FIFO, register)
    else:
        write(r, bytes([register]), stretch=True)
        assert r.qom(SE, 'bus-held')
        r.write(SE, RX_LEN, length)
        r.write(SE, M_CMD, command_value(2, ADDRESS))
    finish(r, SE, failure=failure)
    value = None
    if r.read(SE, RX_STATUS) & 0xffff:
        if not failure:
            assert r.read(SE, RX_STATUS) == 0x80000001 | (length << 28)
        value = r.read(SE, RX_FIFO)
    assert r.read(SE, RX_STATUS) & 0xffff == 0
    clear(r, SE)
    assert not r.qom(SE, 'bus-held')
    return value


def dma(r, receive, pointer, length):
    clear(r, SE)
    mode(r, SE, True)
    r.write(SE, RX_LEN if receive else TX_LEN, length)
    r.write(SE, M_CMD, command_value(2 if receive else 1, ADDRESS))
    assert not r.read(SE, DMA_RX_STATUS if receive else DMA_TX_STATUS) & DMA_DONE
    run_operations(r, SE, dma_preparation_operations(receive, pointer, length))
    finish(r, SE, dma='rx' if receive else 'tx')
    clear(r, SE)


def run(args, out, report):
    seed = bytearray((i * 37 + 11) & 255 for i in range(256))
    seed[0xac:0xb0] = b'\x87\x69\xef\xbe'
    image = out / 'synthetic-handoff.bin'
    image.write_bytes(seed)
    report['fixture'] = {'path': str(image), 'sha256': sha(image),
                         'source': 'synthetic explicit input', 'revision': 0xbeef}
    globals_ = ['ps5169-reference.handoff-file=' + str(image),
                'ps5169-reference.firmware-powered=on']
    fixtures = {}

    def check(name, **details):
        report['checks'].append({'name': name, 'passed': True, **details})

    def rig(name, *, props=(), incoming=False, machine=MACHINE, enabled=None,
            expected_cont=1):
        fixtures[name] = expected_cont
        return NormalRig(SimpleNamespace(qemu=args.qemu, machine=machine),
                         out / name, incoming=incoming, extra_globals=props,
                         enabled=enabled)

    for name, props in [('unpowered-without-fixture', ()),
                        ('unpowered-with-fixture', globals_[:1])]:
        r = rig(name, props=props)
        try:
            initialize(r)
            assert not ep(r, 'powered') and not ep(r, 'i2c-ready')
            assert ep(r, 'handoff-loaded') == bool(props)
            write(r, b'\xac', failure=NACK)
            assert ep(r, 'tx-bytes') == ep(r, 'rx-bytes') == 0
            check(name + '-address-nack')
        finally:
            r.close()

    r = rig('default-off', machine='tb371fc,ufs-enabled=off,gcc-boot-configured=off',
            enabled=True)
    try:
        initialize(r)
        assert r.qom(SE, 'reference-identity') == PROFILE_ID
        assert r.qom(SE, 'attached-slaves') == 0
        write(r, b'\xac', failure=NACK)
        check('default-machine-preserves-empty-bus')
    finally:
        r.close()

    r = rig('powered', props=globals_)
    saved = out / 'ps5169-idle.mig'
    try:
        initialize(r)
        assert r.qom(SE, 'reference-identity') == 0x47493236
        assert r.qom(SE, 'attached-slaves') == 1
        assert ep(r, 'powered') and ep(r, 'i2c-ready')
        assert not ep(r, 'analog-output-modeled')
        assert read(r, 0xac, 2) == 0x6987
        assert read(r, 0xae, 2, combined=True) == 0xbeef
        check('actual-repeated-start-and-combined-id-revision-reads')

        for route in (0x80, 0xc0, 0xd0, 0xa0, 0xb0, 0xe0, 0xf0, 0x80):
            write(r, bytes([0x40, route]))
            assert read(r, 0x40) == route
            dp = bool(route & 0x20)
            aux = read(r, 0xa0)
            hpd = read(r, 0xa1)
            write(r, bytes([0xa0, (aux & ~2) | (0 if dp else 2)]))
            write(r, bytes([0xa1, (hpd & ~4) | (4 if dp else 0)]))
            assert ep(r, 'aux-monitor') & 2 == (0 if dp else 2)
            assert ep(r, 'hpd-register') & 4 == (4 if dp else 0)
        assert all(read(r, reg) == seed[reg] for reg in TUNING)
        check('route-aux-hpd-writes-preserve-eq-gain-lfps-fixture')

        before = ep(r, 'register-writes')
        write(r, b'\x40\xff', address=0x29, failure=NACK)
        write(r, b'\x41', failure=NACK)
        write(r, b'\xac\x00', failure=NACK)
        assert read(r, 0xac, 2) == 0x6987
        assert ep(r, 'register-writes') == before
        check('unknown-address-register-and-readonly-write-nack')

        write(r, b'\x40\xc0\xdd', failure=NACK)
        assert read(r, 0x40) == 0xc0
        check('overlong-write-nacks-after-only-the-accepted-register-byte')
        rx_before = ep(r, 'rx-bytes')
        # A terminal error exposes the accepted byte; no synthetic second byte.
        assert read(r, 0xa1, 2, failure=FAILURE | GP0) == ep(r, 'hpd-register')
        assert ep(r, 'rx-bytes') == rx_before + 1
        check('unsupported-read-span-aborts-without-fabricated-byte-or-done')

        write(r, b'\xac', stretch=True)
        r.qt('set_irq_in /machine/ps5169 reference-power 0 0')
        assert not ep(r, 'i2c-ready')
        clear(r, SE)
        r.write(SE, RX_LEN, 2)
        r.write(SE, M_CMD, command_value(2, ADDRESS))
        finish(r, SE, failure=NACK)
        clear(r, SE)
        assert r.read(SE, RX_STATUS) == 0
        r.qt('set_irq_in /machine/ps5169 reference-power 0 1')
        assert read(r, 0xae, 2) == 0xbeef
        check('explicit-power-loss-rejects-address-and-rehandoff-restores-input')

        smmu(r)
        r.qt(f'write {TX_PA:#x} 0x2 0x40e0')
        dma(r, False, TX_IOVA, 2)
        assert read(r, 0x40) == 0xe0
        write(r, b'\xac')
        r.qt(f'write {RX_PA:#x} 0x4 0xa5a5a5a5')
        dma(r, True, RX_IOVA, 2)
        assert r.qt(f'read {RX_PA:#x} 0x4') == ['0x8769a5a5']
        assert r.qom(SE, 'dma-read-bytes') == 2
        assert r.qom(SE, 'dma-write-bytes') == 2
        check('real-se-dma-uses-wrapper1-sid43-and-exact-guest-byte-counts')

        report['registers_before_migration'] = ep(r, 'registers-hex')
        report['clock_ns'] = r.clock_ns
        r.monitor('stop')
        r.monitor('migrate', file_channels(saved))
        r.migrate_wait()
        report['migration_sha256'] = sha(saved)
    finally:
        r.close()

    r = rig('migration-target', props=globals_, incoming=True)
    try:
        r.qt(f'clock_set {report["clock_ns"]}')
        r.monitor('migrate-incoming', file_channels(saved))
        r.migrate_wait()
        assert ep(r, 'registers-hex') == report['registers_before_migration']
        r.start_qtest()
        assert read(r, 0xac, 2) == 0x6987
        assert read(r, 0x40) == 0xe0
        check('matching-fixture-migration-preserves-registers-and-continues-i2c')
    finally:
        r.close()
    # Both targets consume the exact QEMU-produced stream. Changing one
    # writable seed byte isolates fixture identity from read-only register
    # validation; changing initial power isolates that immutable property
    # from the runtime powered state carried by the stream.
    different_seed = bytearray(seed)
    different_seed[0x50] ^= 1
    assert [i for i in range(256) if different_seed[i] != seed[i]] == [0x50]
    assert different_seed[0xac:0xb0] == seed[0xac:0xb0]
    different_image = out / 'synthetic-handoff-different-seed.bin'
    different_image.write_bytes(different_seed)
    diagnostic = 'ps5169-reference: incompatible fixture or invalid state'
    report['rejected_migrations'] = []
    for name, target_image, initial_power in (
            ('migration-different-seed', different_image, True),
            ('migration-different-initial-power', image, False)):
        assert sha(saved) == report['migration_sha256']
        props = ['ps5169-reference.handoff-file=' + str(target_image),
                 'ps5169-reference.firmware-powered=' +
                 ('on' if initial_power else 'off')]
        r = rig(name, props=props, incoming=True, expected_cont=0)
        try:
            pre = {'reference_identity': r.qom(SE, 'reference-identity'),
                   'handoff_loaded': ep(r, 'handoff-loaded'),
                   'powered': ep(r, 'powered'),
                   'i2c_ready': ep(r, 'i2c-ready'),
                   'handoff_sha256': sha(target_image),
                   'initial_firmware_powered': initial_power}
            assert pre['reference_identity'] == 0x47493236
            assert pre['handoff_loaded']
            assert pre['powered'] == pre['i2c_ready'] == initial_power
            receipt = reject_stream(r, saved, diagnostic, pre=pre, instance=SE)
            assert sha(saved) == report['migration_sha256']
            report['rejected_migrations'].append({
                'fixture': name, 'migration_sha256': sha(saved),
                'contents_modified': False, **receipt})
            check(name + '-postload-rejected')
        finally:
            r.close()
    report['cleanup'] = verify_i2c_cleanup(out, fixtures)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', required=True)
    parser.add_argument('--out', required=True)
    args = parser.parse_args()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    report = dict(schema='tb371fc-ps5169-reference-v1', passed=False, checks=[],
                  qemu_sha256=sha(args.qemu), guest_cpu_executed=False,
                  physical_capture_used=False, electrical_link_claimed=False,
                  started_utc=datetime.datetime.now(datetime.timezone.utc).isoformat())
    try:
        run(args, out, report)
        report['passed'] = True
    except BaseException:
        report['failure'] = traceback.format_exc()
    report['elapsed_seconds'] = round(time.monotonic() - started, 6)
    report['check_count'] = len(report['checks'])
    put_json(out / 'result.json', report)
    print(json.dumps({key: report.get(key) for key in
                      ('passed', 'check_count', 'elapsed_seconds', 'failure')}), flush=True)
    raise SystemExit(0 if report['passed'] else 1)


if __name__ == '__main__':
    main()
