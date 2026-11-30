#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise DIO4480 over actual GENI FIFO/DMA, with normal migrations."""
import argparse
import datetime
import json
from pathlib import Path
import time
import traceback
from types import SimpleNamespace

from geni_i2c_test_contract import *
from geni_i2c_test_transport import file_channels, put_json, sha, verify_i2c_cleanup
from test_geni_i2c_sm8250 import set_vote, run_operations
from test_mm8013_normal import NormalRig
from test_ktz8866_reference import (
    configure, mode, clear, byte_ns, start_write, finish, smmu,
    APPS, TX_PA, RX_PA, TX_IOVA, RX_IOVA, absolute,
)

if not __debug__:
    raise SystemExit('Assertions are required; do not use Python -O.')

SE, ADDRESS = 19, 0x42
MACHINE = 'tb371fc,ufs-enabled=off,gcc-boot-configured=off,dio4480-reference=on'
POWER = ('dio4480-reference.firmware-powered=on',)


def endpoint(r, name):
    return r.monitor('qom-get', {'path': '/machine/dio4480', 'property': name})


def state(r):
    return {name: endpoint(r, name) for name in (
        'device-id', 'enable-register', 'select-register', 'switch-status0',
        'switch-status1', 'tx-bytes', 'rx-bytes', 'register-writes', 'software-resets')}


def initialize(r):
    r.start_qtest()
    row = instance_row(SE)
    offset, m, s, *_ = WRAPPER_CLOCKS[row[3]]
    set_vote(r, row[5], row[6], True)
    set_vote(r, offset, m | s, True)
    configure(r, SE)


def write(r, data, *, failure=0, stretch=False):
    start_write(r, SE, bytes(data), address=ADDRESS, stretch=stretch)
    finish(r, SE, failure=failure)
    clear(r, SE)


def read(r, register, *, length=1, combined=False, pointer_stop=False):
    clear(r, SE)
    mode(r, SE)
    if combined:
        r.write(SE, TX_LEN, 1)
        r.write(SE, RX_LEN, length)
        r.write(SE, M_CMD, command_value(3, ADDRESS))
        r.write(SE, TX_FIFO, register)
    else:
        write(r, [register], stretch=not pointer_stop)
        assert r.qom(SE, 'bus-held') is (not pointer_stop)
        r.write(SE, RX_LEN, length)
        r.write(SE, M_CMD, command_value(2, ADDRESS))
    finish(r, SE)
    assert r.read(SE, RX_STATUS) == 0x80000001 | length << 28
    value = r.read(SE, RX_FIFO)
    assert r.read(SE, RX_STATUS) == 0
    clear(r, SE)
    return value


def dma(r, receive, pointer, length):
    clear(r, SE)
    mode(r, SE, True)
    r.write(SE, RX_LEN if receive else TX_LEN, length)
    r.write(SE, M_CMD, command_value(2 if receive else 1, ADDRESS))
    run_operations(r, SE, dma_preparation_operations(receive, pointer, length))
    finish(r, SE, dma='rx' if receive else 'tx')
    clear(r, SE)


def run(args, out, report):
    fixtures = {}

    def check(name):
        report['checks'].append({'name': name, 'passed': True})

    def fixture(name, *, powered=True, incoming=False):
        fixtures[name] = 1
        return NormalRig(args, out / name, incoming=incoming,
                         extra_globals=POWER if powered else ())

    r = fixture('unpowered', powered=False)
    try:
        initialize(r)
        write(r, [0], failure=NACK)
        assert endpoint(r, 'tx-bytes') == 0
        check('absent-explicit-power-handoff-address-nacks')
    finally:
        r.close()

    r = fixture('source')
    stream = out / 'dio-idle.mig'
    try:
        initialize(r)
        assert r.qom(SE, 'reference-identity') == 0x47493237
        assert r.qom(SE, 'attached-slaves') == 1
        assert read(r, 0) == 0xf1
        assert not endpoint(r, 'analog-output-modeled')
        assert not endpoint(r, 'analog-timing-modeled')
        assert not endpoint(r, 'automatic-detection-modeled')
        assert endpoint(r, 'mic-slow-setting-valid')
        check('documented-dio4480-id-through-real-i2c')

        expected = {4: 0x98, 5: 0x18, 6: 5, 7: 0, 0x12: 0, 0x1e: 0}
        expected.update({n: 1 for n in range(8, 13)})
        expected.update({n: 0 for n in range(13, 17)})
        assert {n: read(r, n, pointer_stop=True) for n in expected} == expected
        check('documented-reset-registers-and-pointer-survives-stop')

        # Linux v6.12.114 fsa4480_probe's real write sequence.
        for register in range(8, 0x10):
            write(r, [register, 0])
        write(r, [0x10, 9])
        write(r, [5, 0x18])
        write(r, [4, 0x98])
        assert read(r, 0x10) == 9 and read(r, 6) == 5
        # FSA probe writes zero, but DIO Rev.1.2 labels MIC slow=0 Not Valid.
        # Preserve its raw latch without pretending to model analog timing.
        assert read(r, 0x0a) == 0 and read(r, 0x12) == 0
        assert not endpoint(r, 'mic-slow-setting-valid')
        check('unmodified-linux-probe-register-sequence')

        write(r, [4, 0xf8, 0x18])
        assert read(r, 4, length=2, combined=True) == 0x18f8
        assert read(r, 7) == 0x23 and read(r, 6) == 5
        write(r, [4, 0x80])
        assert read(r, 7) == 0 and read(r, 6) == 0
        write(r, [5, 0x78])
        write(r, [4, 0xe0])
        assert read(r, 7) == 0x1c and read(r, 6) == 0
        check('usb-and-both-dp-orientations-derived-from-route-registers')

        before = state(r)
        for payload in ([0, 9], [3], [0x12, 1], [4, 0x9f]):
            write(r, payload, failure=NACK)
        after = state(r)
        assert after['register-writes'] == before['register-writes']
        assert after['enable-register'] == before['enable-register']
        assert read(r, 0) == 0xf1
        # Changing either register must not activate an unsupported L/R route.
        write(r, [4, 0xf8])
        for select in (0x60, 0x68, 0x70):
            before = state(r)
            write(r, [5, select], failure=NACK)
            assert endpoint(r, 'register-writes') == before['register-writes']
            assert endpoint(r, 'select-register') == 0x78
            assert read(r, 6) == 5
        write(r, [4, 0xe0])
        write(r, [5, 0x60])  # Disabled L/R choices may be retained.
        for enable in (0xf8, 0x98, 0x90, 0x88):
            before = state(r)
            write(r, [4, enable], failure=NACK)
            assert endpoint(r, 'register-writes') == before['register-writes']
            assert endpoint(r, 'enable-register') == 0xe0
        write(r, [4, 0x18])  # Global disable also prevents an L/R route.
        assert read(r, 6) == 0
        write(r, [4, 0x98], failure=NACK)
        write(r, [5, 0x78])
        write(r, [4, 0xe0])
        check('read-only-unknown-and-unimplemented-routes-reject-without-state-change')

        write(r, [0x1e, 1])
        assert read(r, 4, length=2) == 0x1898
        assert read(r, 8) == 1 and read(r, 0x1e) == 0
        assert endpoint(r, 'mic-slow-setting-valid')
        assert endpoint(r, 'software-resets') == 1
        check('software-reset-restores-registers-and-self-clears')

        smmu(r)
        absolute(r, APPS + 0x800 + 2 * 4, 0x80000063)
        absolute(r, APPS + 0xc00 + 2 * 4, 0)
        r.qt(f'writew {TX_PA:#x} 0xf804')
        dma(r, False, TX_IOVA, 2)
        assert endpoint(r, 'enable-register') == 0xf8
        write(r, [4])
        r.qt(f'writew {RX_PA:#x} 0xffff')
        dma(r, True, RX_IOVA, 2)
        assert int(r.qt(f'readw {RX_PA:#x}')[0], 0) == 0x18f8
        check('se19-dma-nonidentity-iova-through-wrapper2-sid63')

        report['saved_state'] = state(r)
        report['clock_ns'] = r.clock_ns
        r.monitor('stop')
        r.monitor('migrate', file_channels(stream))
        r.migrate_wait()
    finally:
        r.close()

    r = fixture('idle-target', incoming=True)
    active = out / 'dio-active.mig'
    try:
        r.qt(f'clock_set {report["clock_ns"]}')
        r.monitor('migrate-incoming', file_channels(stream))
        r.migrate_wait()
        assert state(r) == report['saved_state']
        r.start_qtest()
        assert read(r, 4, length=2) == 0x18f8
        check('idle-migration-restores-digital-state-and-fresh-transfer')
        start_write(r, SE, b'\x05\x78', address=ADDRESS)
        r.qt(f'clock_step {byte_ns(r, SE)}')
        assert r.qom(SE, 'tx-progress') == 1
        report['active_state'] = state(r)
        report['active_clock_ns'] = r.clock_ns
        r.monitor('stop')
        r.monitor('migrate', file_channels(active))
        r.migrate_wait()
    finally:
        r.close()

    r = fixture('active-target', incoming=True)
    try:
        r.qt(f'clock_set {report["active_clock_ns"]}')
        r.monitor('migrate-incoming', file_channels(active))
        r.migrate_wait()
        assert state(r) == report['active_state']
        r.start_qtest()
        finish(r, SE)
        assert endpoint(r, 'tx-bytes') == report['active_state']['tx-bytes'] + 1
        assert endpoint(r, 'select-register') == 0x78
        assert read(r, 7) == 0x1c
        check('active-held-write-migration-commits-data-exactly-once')
    finally:
        r.close()

    off = SimpleNamespace(qemu=args.qemu,
                          machine='tb371fc,ufs-enabled=off,gcc-boot-configured=off')
    r = NormalRig(off, out / 'off', enabled=True)
    fixtures['off'] = 1
    try:
        initialize(r)
        assert r.qom(SE, 'reference-identity') == PROFILE_ID
        assert r.qom(SE, 'attached-slaves') == 0
        write(r, [0], failure=NACK)
        check('default-off-retains-original-empty-bus-contract')
    finally:
        r.close()
    report['cleanup'] = verify_i2c_cleanup(out, fixtures)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--qemu', required=True)
    p.add_argument('--out', required=True)
    args = p.parse_args()
    args.machine = MACHINE
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=False)
    t = time.monotonic()
    report = dict(schema='tb371fc-dio4480-reference-v1', passed=False,
                  started_utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                  machine=MACHINE, qemu_sha256=sha(args.qemu), checks=[],
                  guest_cpu_executed=False, physical_output_verified=False)
    try:
        run(args, out, report)
        report['passed'] = True
    except BaseException:
        report['failure'] = traceback.format_exc()
    report['elapsed_seconds'] = round(time.monotonic() - t, 6)
    report['check_count'] = len(report['checks'])
    put_json(out / 'result.json', report)
    print(json.dumps({k: report.get(k) for k in
                     ('passed', 'check_count', 'elapsed_seconds', 'failure')}), flush=True)
    raise SystemExit(0 if report['passed'] else 1)


if __name__ == '__main__':
    main()
