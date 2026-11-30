#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Normal MM8013 word transactions and unchanged process checkpoints.

The sample words below are synthetic test inputs, never tablet measurements.
Only valid word requests and QEMU-produced, unmodified streams are used.
No guest CPU, electrical battery behavior, or malformed-state coverage is
claimed by this component test. Original Android execution is separate.
"""
import argparse
import datetime
import json
from pathlib import Path
import time
import traceback

from geni_i2c_test_contract import *
from geni_i2c_test_transport import I2CRig, file_channels, put_json, sha, verify_i2c_cleanup
from test_geni_i2c_sm8250 import set_vote, run_operations

if not __debug__:
    raise SystemExit('Assertions are required; do not run with Python -O.')

MACHINE = 'tb371fc,ufs-enabled=off,gcc-boot-configured=off,mm8013-reference=on'
SAMPLES = '06=0bb8;08=0fa0;14=fff6;2c=0050;30=114e'
SE = 3
STEP_NS = 100000
APPS, CB, TABLE = 0x15000000, 0x15080000, 0x82000000
TX_IOVA, RX_IOVA = 0x10000, 0x20000
TX_PA, RX_PA = 0x80010000, 0x80020000


class NormalRig(I2CRig):
    """Retain QTest's actual returned clock without a zero-length advance."""
    def __init__(self, *args, **kwargs):
        self.clock_ns = 0
        super().__init__(*args, **kwargs)

    def qt(self, command):
        result = super().qt(command)
        if command.split()[0] in ('clock_step', 'clock_set'):
            self.clock_ns = int(result[0], 0)
        return result


def normal_smmu_mapping(r):
    # Existing public SPI test's normal, nonidentity RW mappings, with this
    # wrapper's actual SID 0x5a3. Source: test_geni_spi_sm8250.py at
    # 2d8f7a9d99ec46221bbaaf0325243a434d5366fb, blob addf5e50ce542724c37214d6c9dec66253353665.
    def w(address, value):
        r.qt(f'writel {address:#x} {value:#x}')
    def q(address, value):
        r.qt(f'writeq {address:#x} {value:#x}')
    q(TABLE, (TABLE + 0x1000) | 3)
    q(TABLE + 0x1000, (TABLE + 0x2000) | 3)
    for iova, physical in ((TX_IOVA, TX_PA), (RX_IOVA, RX_PA)):
        q(TABLE + 0x2000 + (iova >> 12) * 8, physical | 0x443)
    w(APPS + 0x1000, 1 << 16)
    w(APPS + 0x1800, 1)
    w(CB + 0x10, 5 | (7 << 15))
    w(CB + 0x30, 25 | (1 << 23))
    q(CB + 0x20, TABLE | (0x42 << 48))
    w(CB + 0x38, 0xff)
    w(CB, 0x1067)
    w(APPS + 0x800, 0x800005a3)
    w(APPS + 0xc00, 0)
    w(APPS, 0x200436)


def normal_dma(r, receive, pointer, length):
    mode(r, dma=True)
    r.write(SE, RX_LEN if receive else TX_LEN, length)
    r.write(SE, M_CMD, command_value(2 if receive else 1, 0x55))
    # Follow the real SE helper order: descriptor arrives after M_CMD.
    assert not r.read(SE, M_STATUS) & DONE
    run_operations(r, SE, dma_preparation_operations(receive, pointer, length))
    # SE DMA reports completion in its direction-specific DMA status; unlike
    # FIFO mode, successful DMA does not assert M_CMD_DONE.
    for _ in range(12):
        main = r.read(SE, M_STATUS)
        status = r.read(SE, DMA_RX_STATUS if receive else DMA_TX_STATUS)
        assert not main & (FAILURE | ILLEGAL | NACK_GP | OVERRUN), hex(main)
        assert not status & DMA_SBE, hex(status)
        if status & DMA_DONE:
            break
        r.qt(f'clock_step {STEP_NS}')
    else:
        raise AssertionError('Valid DMA word did not finish within 12 byte steps')
    r.check_irq(True)
    r.write(SE, DMA_RX_CLEAR if receive else DMA_TX_CLEAR, CLEAR_ALL)
    r.write(SE, M_CLEAR, CLEAR_ALL)
    r.check_irq(False)


def mode(r, dma=False):
    run_operations(r, SE, select_mode_operations(
        dma, main=r.read(SE, M_EN), secondary=r.read(SE, S_EN),
        prior_dma=r.read(SE, DMA_MODE)))


def initialize(r):
    r.start_qtest()
    r.intercept(SE)
    set_vote(r, 0x52008, 0x20c0, True)
    run_operations(r, SE, cold_operations())
    # Pinned consumer uses divisor 2 with these 400 kHz SCL counters.
    r.write(SE, M_CLK, 0x21)
    r.write(SE, SCL, 0x702818)
    mode(r)


def wait_done(r):
    for _ in range(12):
        status = r.read(SE, M_STATUS)
        assert not status & (FAILURE | ILLEGAL | NACK_GP | OVERRUN), hex(status)
        if status & DONE:
            return status
        r.qt(f'clock_step {STEP_NS}')
    raise AssertionError('Valid word transaction did not finish within 12 byte steps')


def fifo_write(r, payload, *, stretch=False):
    assert 1 <= len(payload) <= 3
    mode(r)
    r.write(SE, TX_LEN, len(payload))
    r.write(SE, M_CMD, command_value(1, 0x55, stretch))
    r.write(SE, TX_WM, 1)
    r.write(SE, TX_FIFO, int.from_bytes(payload, 'little'))
    assert not r.read(SE, M_STATUS) & DONE
    wait_done(r)
    r.check_irq(True)
    r.write(SE, M_CLEAR, CLEAR_ALL)
    r.check_irq(False)


def fifo_read(r, register, *, combined=False, pointer_stop=False):
    if combined:
        mode(r)
        r.write(SE, TX_LEN, 1)
        r.write(SE, RX_LEN, 2)
        r.write(SE, M_CMD, command_value(3, 0x55))
        r.write(SE, TX_FIFO, register)
    else:
        fifo_write(r, bytes([register]), stretch=not pointer_stop)
        assert r.qom(SE, 'bus-held') is (not pointer_stop)
        mode(r)
        r.write(SE, RX_LEN, 2)
        r.write(SE, M_CMD, command_value(2, 0x55))
    assert not r.read(SE, M_STATUS) & DONE
    return finish_read(r)


def finish_read(r):
    wait_done(r)
    r.check_irq(True)
    assert r.read(SE, RX_STATUS) & 0xffff == 1
    value = r.read(SE, RX_FIFO)
    assert r.read(SE, RX_STATUS) & 0xffff == 0
    r.write(SE, M_CLEAR, CLEAR_ALL)
    r.check_irq(False)
    assert r.qom(SE, 'bus-held') is False
    return value


def save_unchanged(r, path):
    now = r.clock_ns
    r.monitor('stop')
    assert r.monitor('query-status')['running'] is False
    r.monitor('migrate', file_channels(path))
    info = r.migrate_wait()
    assert r.monitor('query-status')['status'] == 'postmigrate'
    return {'file': path.name, 'bytes': path.stat().st_size,
            'sha256': sha(path), 'clock_ns': now, 'migration': info,
            'stream_modified': False}


def load_unchanged(r, path, saved):
    assert sha(path) == saved['sha256']
    r.qt(f"clock_set {saved['clock_ns']}")
    r.intercept(SE)
    r.monitor('migrate-incoming', file_channels(path))
    info = r.migrate_wait()
    assert r.monitor('query-status')['running'] is False
    assert sha(path) == saved['sha256']
    r.start_qtest()
    return info


def run(args, out, report):
    fixtures = {}
    globals_ = ('mm8013-reference.raw-samples=' + SAMPLES,)

    def check(name, **details):
        report['checks'].append({'name': name, 'passed': True, **details})

    def fixture(name, incoming=False):
        fixtures[name] = 1
        return NormalRig(args, out / name, enabled=None, incoming=incoming,
                         extra_globals=globals_)

    first = out / 'active-read.mig'
    second = out / 'idle.mig'
    r = fixture('source')
    try:
        initialize(r)
        assert r.qom(SE, 'data-reference') is True
        check('explicit-data-profile')
        fifo_write(r, b'\x00\x08\x00')
        assert fifo_read(r, 0) == 0
        check('control-0008-returns-unknown-0000')
        for register, expected in ((0x06, 0x0bb8), (0x08, 0x0fa0),
                                   (0x14, 0xfff6), (0x2c, 0x0050),
                                   (0x30, 0x114e)):
            actual = fifo_read(r, register)
            assert actual == expected, (register, actual, expected)
            check('configured-word-%02x' % register, word=actual)
        assert fifo_read(r, 0x08, pointer_stop=True) == 0x0fa0
        check('pointer-survives-stop')
        assert fifo_read(r, 0x14, combined=True) == 0xfff6
        check('combined-write-read-little-endian')
        fifo_write(r, b'\x30\x20\x12')
        assert fifo_read(r, 0x30) == 0x1220
        check('charge-voltage-complete-word-commit', word=0x1220)

        normal_smmu_mapping(r)
        tx = b'\x30\x34\x12' + b'\x5a' * 5
        r.write_ram(TX_PA, tx)
        normal_dma(r, False, TX_IOVA, 3)
        assert r.read_ram(TX_PA, len(tx)) == tx
        assert fifo_read(r, 0x30) == 0x1234
        check('translated-dma-tx-complete-word', sid=0x5a3,
              iova=TX_IOVA, physical=TX_PA)
        fifo_write(r, b'\x30', stretch=True)
        r.write_ram(RX_PA, b'\xa5' * 8)
        normal_dma(r, True, RX_IOVA, 2)
        assert r.read_ram(RX_PA, 8) == b'\x34\x12' + b'\xa5' * 6
        check('translated-dma-rx-word-and-unchanged-tail', sid=0x5a3,
              iova=RX_IOVA, physical=RX_PA)

        # Active, ordinary read: migrate with a queued pointer before the
        # first byte deadline. No wire parser or stream editing is involved.
        mode(r)
        r.write(SE, TX_LEN, 1)
        r.write(SE, RX_LEN, 2)
        r.write(SE, M_CMD, command_value(3, 0x55))
        r.write(SE, TX_FIFO, 0x08)
        assert r.qom(SE, 'tx-progress') == 0
        assert r.qom(SE, 'rx-progress') == 0
        assert r.qom(SE, 'bus-held') is True
        active = save_unchanged(r, first)
        report['streams'].append(active)
        check('save-normal-active-read')
    finally:
        r.close()

    r = fixture('active-target', incoming=True)
    try:
        load_unchanged(r, first, active)
        assert r.qom(SE, 'tx-progress') == 0
        assert r.qom(SE, 'rx-progress') == 0
        assert finish_read(r) == 0x0fa0
        check('resume-normal-active-read-without-duplicate-byte')
        assert fifo_read(r, 0x30) == 0x1234
        check('mutable-charge-word-survives-checkpoint')
        assert fifo_read(r, 0) == 0
        check('selected-control-survives-checkpoint')
        idle = save_unchanged(r, second)
        report['streams'].append(idle)
        check('save-normal-idle-state')
    finally:
        r.close()

    r = fixture('idle-target', incoming=True)
    try:
        load_unchanged(r, second, idle)
        assert fifo_read(r, 0x30, combined=True) == 0x1234
        assert fifo_read(r, 0x06, pointer_stop=True) == 0x0bb8
        check('resume-idle-state-and-perform-fresh-words')
        assert sha(first) == active['sha256'] and sha(second) == idle['sha256']
        check('both-streams-unchanged-through-loads')
    finally:
        r.close()
    report['cleanup'] = verify_i2c_cleanup(out, fixtures)
    check('all-owned-processes-quit-and-reaped', processes=len(fixtures))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--qemu', required=True)
    p.add_argument('--out', required=True)
    args = p.parse_args()
    args.machine = MACHINE
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=False)
    sources = [Path(__file__), Path(__file__).with_name('geni_i2c_test_transport.py'),
               Path(__file__).with_name('geni_i2c_test_contract.py'),
               Path(__file__).with_name('qce_bam_test_transport.py'),
               Path(__file__).with_name('test_geni_i2c_sm8250.py')]
    before = {p.name: sha(p) for p in sources}
    started = time.monotonic()
    report = {'schema': 'tb371fc-mm8013-normal-transactions-v1', 'passed': False,
              'started_utc': datetime.datetime.now(datetime.timezone.utc).isoformat(),
              'qemu_sha256': sha(args.qemu), 'sources_sha256': before,
              'machine': MACHINE, 'synthetic_test_samples': SAMPLES,
              'checks': [], 'streams': [], 'guest_cpu_executed': False,
              'physical_samples_claimed': False, 'malformed_streams_tested': False}
    try:
        run(args, out, report)
        assert sha(args.qemu) == report['qemu_sha256']
        assert {p.name: sha(p) for p in sources} == before
        report['input_hashes_unchanged'] = True
        report['passed'] = True
    except BaseException:
        report['failure'] = traceback.format_exc()
    report['check_count'] = len(report['checks'])
    report['elapsed_seconds'] = round(time.monotonic() - started, 6)
    report['finished_utc'] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    put_json(out / 'result.json', report)
    print(json.dumps({k: report.get(k) for k in
                      ('passed', 'check_count', 'elapsed_seconds', 'failure')}), flush=True)
    raise SystemExit(0 if report['passed'] else 1)


if __name__ == '__main__':
    main()
