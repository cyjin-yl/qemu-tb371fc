#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Compiled SE19/DIO4480 bytes, precise Linux probe replay and state transfer.

No guest CPU, analog switch, cable/partner, protection or DP link is modeled
by this fixture. GPIO inputs are explicit component stimuli, not board capture.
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
from test_geni_i2c_sm8250 import set_vote, run_operations
from test_mm8013_normal import NormalRig

if not __debug__:
    raise SystemExit('Assertions are required; do not use Python -O.')

MACHINE = 'tb371fc,ufs-enabled=off,gcc-boot-configured=off,dio4480-reference=on'
SE, ADDRESS, GP0 = 19, 0x42, 1 << 9
ERRORS = FAILURE | ILLEGAL | NACK_GP | OVERRUN
APPS, CB, TABLE = 0x15000000, 0x15080000, 0x82000000
TX_IOVA, RX_IOVA = 0x10000, 0x20000
TX_PA, RX_PA = 0x80010000, 0x80020000
PROBE_WRITES = [(reg, 0) for reg in range(8, 16)] + [(16, 9), (5, 0x18), (4, 0x98)]


def endpoint(r, prop):
    return r.monitor('qom-get', {'path': '/machine/dio4480', 'property': prop})


def state(r):
    return {prop: endpoint(r, prop) for prop in (
        'device-id', 'switch-enable-register', 'switch-select-register',
        'timing-registers-hex', 'register-pointer', 'pointer-valid',
        'vcc-present', 'enn-high', 'i2c-powered', 'transfer-power-aborted',
        'tx-bytes', 'rx-bytes', 'register-writes', 'address-nacks',
        'rejected-writes', 'rx-aborts', 'power-resets', 'analog-output-modeled')}


def bank(r):
    return {prop: endpoint(r, prop) for prop in (
        'device-id', 'switch-enable-register', 'switch-select-register',
        'timing-registers-hex')}


def input_level(r, name, level):
    r.qt(f'set_irq_in /machine/dio4480 {name} 0 {int(level)}')


def absolute(r, address, value):
    r.qt(f'writel {address:#x} {value:#x}')


def mode(r, dma=False):
    run_operations(r, SE, select_mode_operations(
        dma, main=r.read(SE, M_EN), secondary=r.read(SE, S_EN),
        prior_dma=r.read(SE, DMA_MODE)))


def configure(r):
    run_operations(r, SE, cold_operations())
    r.write(SE, M_CLK, 0x21)
    r.write(SE, SCL, 0x702818)
    mode(r)


def initialize(r):
    r.start_qtest()
    set_vote(r, 0x52010, 0x206, True)  # wrapper2 M/S AHB plus SE19.
    configure(r)


def byte_ns(r):
    hz = (1000000000 << 32) // r.qom(SE, 'se-clock-period')
    clocks = 9000000000 * 2 * 24
    return (clocks + hz - 1) // hz


def clear(r):
    r.write(SE, M_CLEAR, CLEAR_ALL)
    r.write(SE, DMA_TX_CLEAR, CLEAR_ALL)
    r.write(SE, DMA_RX_CLEAR, CLEAR_ALL)


def start_write(r, payload, *, address=ADDRESS, stretch=False, pad=0):
    assert 1 <= len(payload) <= 64
    clear(r)
    mode(r)
    r.write(SE, TX_LEN, len(payload))
    r.write(SE, M_CMD, command_value(1, address, stretch))
    if r.qom(SE, 'command-active'):
        r.write(SE, TX_WM, 1)
        for offset in range(0, len(payload), 4):
            part = payload[offset:offset + 4]
            extra = pad if offset + 4 >= len(payload) else 0
            assert not extra & ((1 << (8 * len(part))) - 1)
            r.write(SE, TX_FIFO, int.from_bytes(part, 'little') | extra)


def finish(r, *, failure=0, dma=None):
    for _ in range(128):
        main = r.read(SE, M_STATUS)
        status = r.read(SE, DMA_RX_STATUS if dma == 'rx' else DMA_TX_STATUS) \
            if dma else main
        if main & ERRORS or status & (DMA_DONE if dma else DONE):
            break
        r.qt(f'clock_step {byte_ns(r)}')
    else:
        raise AssertionError('Transfer did not settle')
    if failure:
        assert main & failure == failure, hex(main)
        assert not main & DONE, hex(main)
        assert not r.read(SE, DMA_TX_STATUS) & DMA_DONE
        assert not r.read(SE, DMA_RX_STATUS) & DMA_DONE
    else:
        assert not main & ERRORS, hex(main)
        assert status & (DMA_DONE if dma else DONE), hex(status)
        if dma:
            assert not main & DONE
    assert not r.qom(SE, 'command-active')
    return main


def write(r, payload, **kwargs):
    start_write(r, payload, **kwargs)
    finish(r)
    clear(r)


def drain(r, count, *, complete=True):
    status = r.read(SE, RX_STATUS)
    words = (count + 3) // 4 if complete else count // 4
    assert status & 0xffffff == words, hex(status)
    assert bool(status & (1 << 31)) is (complete and count != 0), hex(status)
    data = b''.join(r.read(SE, RX_FIFO).to_bytes(4, 'little')
                    for _ in range(words))
    if complete:
        assert data[count:] == bytes(len(data) - count)
    assert r.read(SE, RX_STATUS) == 0
    if complete:
        clear(r)
    # Without successful RX_LAST, a short pending tail is not FIFO-visible.
    # Leave failure status and any hidden tail for the caller's real cleanup.
    return data[:count]


def read(r, register=None, length=1, *, combined=False, pointer_stop=False,
         failure=0, accepted=None):
    clear(r)
    mode(r)
    if combined:
        assert register is not None
        r.write(SE, TX_LEN, 1)
        r.write(SE, RX_LEN, length)
        r.write(SE, M_CMD, command_value(3, ADDRESS))
        r.write(SE, TX_FIFO, register)
    else:
        if register is not None:
            write(r, bytes([register]), stretch=not pointer_stop)
            assert r.qom(SE, 'bus-held') is (not pointer_stop)
        r.write(SE, RX_LEN, length)
        r.write(SE, M_CMD, command_value(2, ADDRESS))
    assert not r.read(SE, M_STATUS) & DONE
    main = finish(r, failure=failure)
    if failure & GP0:
        assert not main & NACK_GP, hex(main)
    count = length if accepted is None else accepted
    assert r.qom(SE, 'rx-progress') == count
    data = drain(r, count, complete=not failure)
    assert not r.qom(SE, 'bus-held')
    return data


def smmu(r):
    def q(address, value):
        r.qt(f'writeq {address:#x} {value:#x}')
    q(TABLE, (TABLE + 0x1000) | 3)
    q(TABLE + 0x1000, (TABLE + 0x2000) | 3)
    for iova, physical in ((TX_IOVA, TX_PA), (RX_IOVA, RX_PA)):
        q(TABLE + 0x2000 + (iova >> 12) * 8, physical | 0x443)
    absolute(r, APPS + 0x1000, 1 << 16)
    absolute(r, APPS + 0x1800, 1)
    absolute(r, CB + 0x10, 5 | (7 << 15))
    absolute(r, CB + 0x30, 25 | (1 << 23))
    q(CB + 0x20, TABLE | (0x42 << 48))
    absolute(r, CB + 0x38, 0xff)
    absolute(r, CB, 0x1067)
    absolute(r, APPS + 0x800, 0x80000063)  # Actual wrapper2 SE-DMA SID.
    absolute(r, APPS + 0xc00, 0)
    absolute(r, APPS, 0x200436)


def fault_ack(r, address):
    fsr = int(r.qt(f'readl {CB + 0x58:#x}')[0], 0)
    far = int(r.qt(f'readq {CB + 0x60:#x}')[0], 0)
    faults = 0x800001fe
    assert fsr & faults and far == address, (fsr, far)
    absolute(r, CB + 0x58, fsr & faults)
    after = int(r.qt(f'readl {CB + 0x58:#x}')[0], 0)
    assert not after & faults and after & (1 << 10), hex(after)
    return dict(fsr=fsr, far=far, after_w1c=after)


def dma(r, *, receive=False, pointer=TX_IOVA, length=2, failure=0):
    clear(r)
    mode(r, True)
    r.write(SE, RX_LEN if receive else TX_LEN, length)
    r.write(SE, M_CMD, command_value(2 if receive else 1, ADDRESS))
    assert not r.read(SE, M_STATUS) & DONE
    assert not r.read(SE, DMA_RX_STATUS if receive else DMA_TX_STATUS) & DMA_DONE
    run_operations(r, SE, dma_preparation_operations(receive, pointer, length))
    finish(r, failure=failure, dma='rx' if receive else 'tx')
    if failure:
        assert r.read(SE, DMA_RX_STATUS if receive else DMA_TX_STATUS) & DMA_SBE
    clear(r)


def run(args, out, report):
    fixtures = {}

    def check(name, **details):
        report['checks'].append(dict(name=name, passed=True, **details))

    def fixture(name, incoming=False):
        fixtures[name] = 1
        return NormalRig(args, out / name, incoming=incoming)

    def save(r, name):
        path = out / (name + '.mig')
        record = dict(path=str(path), clock_ns=r.clock_ns, endpoint=state(r),
                      tx_progress=r.qom(SE, 'tx-progress'),
                      rx_progress=r.qom(SE, 'rx-progress'),
                      main_status=r.read(SE, M_STATUS),
                      rx_fifo_status=r.read(SE, RX_STATUS))
        r.monitor('stop')
        r.monitor('migrate', file_channels(path))
        record['migration'] = r.migrate_wait()
        record['sha256'] = sha(path)
        report.setdefault('migrations', {})[name] = record
        return record

    def load(r, record):
        r.qt(f'clock_set {record["clock_ns"]}')
        r.monitor('migrate-incoming', file_channels(record['path']))
        r.migrate_wait()
        assert sha(record['path']) == record['sha256']
        assert state(r) == record['endpoint']
        assert r.qom(SE, 'tx-progress') == record['tx_progress']
        assert r.qom(SE, 'rx-progress') == record['rx_progress']
        assert r.read(SE, M_STATUS) == record['main_status']
        assert r.read(SE, RX_STATUS) == record['rx_fifo_status']
        r.start_qtest()

    r = fixture('source')
    try:
        initialize(r)
        r.intercept(SE)
        assert r.qom(SE, 'reference-identity') == 0x47493236
        assert r.qom(SE, 'attached-slaves') == 1
        assert endpoint(r, 'vcc-present') and not endpoint(r, 'enn-high')
        assert not endpoint(r, 'pointer-valid')
        assert bank(r) == {'device-id': 0xf1, 'switch-enable-register': 0x98,
                           'switch-select-register': 0x18,
                           'timing-registers-hex': '010101010100000000'}
        assert endpoint(r, 'tx-bytes') == endpoint(r, 'rx-bytes') == 0
        assert not endpoint(r, 'analog-output-modeled')
        check('explicit-gi26-se19-profile-reference-vcc-enn-and-digital-por')

        assert read(r, 0) == b'\xf1'
        for reg, value in PROBE_WRITES:
            write(r, bytes([reg, value]))
        assert endpoint(r, 'tx-bytes') == r.qom(SE, 'tx-payload-bytes') == 23
        assert endpoint(r, 'rx-bytes') == r.qom(SE, 'rx-payload-bytes') == 1
        assert endpoint(r, 'register-writes') == 11
        assert endpoint(r, 'timing-registers-hex') == '000000000000000009'
        assert endpoint(r, 'rejected-writes') == endpoint(r, 'rx-aborts') == 0
        report['linux_probe_replay'] = dict(messages=13, tx_bytes=23, rx_bytes=1,
            committed_register_writes=11, state=state(r), writes=PROBE_WRITES)
        check('exact-linux-probe-id-read-and-eleven-committed-writes')

        assert read(r, 8, 9) == bytes(8) + b'\x09'
        assert endpoint(r, 'register-pointer') == 0x10
        assert read(r) == b'\x09'  # Current pointer, not a hardcoded ID response.
        assert read(r, 4, 2, pointer_stop=True) == b'\x98\x18'
        assert read(r) == b'\x18'
        assert read(r, 8, 9, combined=True) == bytes(8) + b'\x09'
        check('sequential-read-current-pointer-stop-and-repeated-start')

        write(r, b'\x04\xe0\x60')
        assert endpoint(r, 'register-pointer') == 6
        assert read(r, 4, 2) == b'\xe0\x60'
        before = endpoint(r, 'rx-bytes')
        payload_before = r.qom(SE, 'rx-payload-bytes')
        assert read(r, 5, 2, failure=FAILURE | GP0, accepted=1) == b''
        assert endpoint(r, 'rx-bytes') == before + 1
        assert r.qom(SE, 'rx-payload-bytes') == payload_before + 1
        assert endpoint(r, 'rx-aborts') == 1
        original_main = r.read(SE, M_STATUS)
        assert original_main & (FAILURE | GP0) == FAILURE | GP0
        assert not original_main & (DONE | NACK_GP | ILLEGAL | (1 << 27))
        assert r.read(SE, RX_STATUS) == 0
        r.check_irq(True)
        error_state = save(r, 'aborted-hidden-rx-tail')
        r.close()
        r = fixture('error-target', incoming=True)
        load(r, error_state)
        r.intercept(SE)
        assert r.qom(SE, 'irq-level')
        assert r.qom(SE, 'rx-progress') == 1
        assert endpoint(r, 'rx-bytes') == before + 1
        assert r.qom(SE, 'rx-payload-bytes') == payload_before + 1
        assert r.read(SE, M_STATUS) == original_main
        assert r.read(SE, RX_STATUS) == 0
        clear(r)  # W1C does not discard the incomplete FIFO word.
        r.check_irq(False)
        r.write(SE, M_CMD, command_value(2, ADDRESS))
        blocked = r.read(SE, M_STATUS)
        assert blocked & (FAILURE | ILLEGAL) == FAILURE | ILLEGAL
        assert not blocked & (DONE | GP0 | NACK_GP)
        assert not r.qom(SE, 'command-active')
        assert endpoint(r, 'rx-bytes') == before + 1
        assert r.qom(SE, 'rx-payload-bytes') == payload_before + 1
        r.check_irq(True)
        r.write(SE, M_CTRL, 4)  # Real sequencer CANCEL discards the pending tail.
        canceled = r.read(SE, M_STATUS)
        assert canceled & CANCEL and not canceled & DONE
        assert r.qom(SE, 'rx-progress') == 1
        assert endpoint(r, 'rx-bytes') == before + 1
        assert r.qom(SE, 'rx-payload-bytes') == payload_before + 1
        assert r.read(SE, RX_STATUS) == 0
        clear(r)
        r.check_irq(False)
        assert read(r, 5) == b'\x60'
        check('rx-hole-hidden-tail-migration-and-real-cancel-recovery',
              original_main=original_main, blocked_main=blocked,
              canceled_main=canceled, accepted_bytes=1, visible_fifo_words=0)

        values = bytes(range(0x20, 0x29))
        write(r, b'\x08' + values)
        assert endpoint(r, 'register-pointer') == 0x11
        assert read(r, 8, 9) == values
        before = endpoint(r, 'register-writes')
        start_write(r, b'\x04\xf8\x7f\xaa')
        finish(r, failure=NACK)
        assert r.qom(SE, 'tx-progress') == 3
        assert endpoint(r, 'register-writes') == before + 2
        clear(r)
        assert read(r, 4, 2) == b'\xf8\x7f'
        check('sequential-writes-commit-legal-prefix-and-allow-one-past-pointer')

        for payload in (b'\x00\x00', b'\x05\x80', b'\x06', b'\x07', b'\x1e'):
            before = bank(r)
            start_write(r, payload)
            finish(r, failure=NACK)
            assert bank(r) == before
            clear(r)
        before = endpoint(r, 'tx-bytes')
        start_write(r, b'\x00', address=0x43)
        finish(r, failure=NACK)
        assert endpoint(r, 'tx-bytes') == before
        clear(r)
        check('readonly-reserved-and-unmodeled-register-policies-and-unknown-address')

        before = state(r)
        mode(r)
        r.write(SE, TX_LEN, 2)
        r.write(SE, M_CMD, command_value(1, ADDRESS))
        r.write(SE, TX_WM, 1)
        r.qt('clock_step 1000000')
        assert r.qom(SE, 'command-active') and not r.read(SE, M_STATUS) & DONE
        assert endpoint(r, 'register-writes') == before['register-writes']
        r.write(SE, M_CLEAR, CLEAR_ALL)
        assert r.read(SE, M_STATUS) & (1 << 30)
        r.check_irq(True)
        r.write(SE, TX_FIFO, 0xa5a50908)
        r.qt(f'clock_step {byte_ns(r)}')
        assert r.qom(SE, 'tx-progress') == 1
        assert endpoint(r, 'register-writes') == before['register-writes']
        assert not r.read(SE, M_STATUS) & DONE
        finish(r)
        assert endpoint(r, 'tx-bytes') == before['tx-bytes'] + 2
        assert bytes.fromhex(endpoint(r, 'timing-registers-hex'))[:2] == b'\x09\x21'
        assert r.read(SE, TX_STATUS) == 0
        clear(r)
        r.check_irq(False)
        check('starved-command-level-watermark-byte-timing-and-unused-fifo-padding')

        before = bank(r)
        input_level(r, 'enn', True)
        assert bank(r) == before and endpoint(r, 'i2c-powered')
        assert read(r, 0) == b'\xf1'
        write(r, b'\x05\x60')
        assert read(r, 5) == b'\x60'
        input_level(r, 'enn', False)
        assert endpoint(r, 'switch-select-register') == 0x60
        check('enn-does-not-reset-bank-or-gate-reference-i2c')

        input_level(r, 'vcc', False)
        start_write(r, b'\x04\x00')
        finish(r, failure=NACK)
        clear(r)
        assert endpoint(r, 'switch-enable-register') == 0x98
        assert not endpoint(r, 'i2c-powered')
        input_level(r, 'vcc', True)
        assert read(r, 0) == b'\xf1'
        assert endpoint(r, 'timing-registers-hex') == '010101010100000000'
        check('reference-vcc-off-address-nack-por-and-immediate-restored-access')

        start_write(r, b'\x04\x00')
        r.qt(f'clock_step {byte_ns(r)}')
        before = endpoint(r, 'register-writes')
        input_level(r, 'vcc', False)
        finish(r, failure=NACK)
        r.qt('clock_step 1000000')
        assert endpoint(r, 'register-writes') == before
        assert endpoint(r, 'switch-enable-register') == 0x98
        assert not r.read(SE, M_STATUS) & DONE
        clear(r)
        input_level(r, 'vcc', True)
        write(r, b'\x00', stretch=True)
        r.write(SE, RX_LEN, 1)
        r.write(SE, M_CMD, command_value(2, ADDRESS))
        before = endpoint(r, 'rx-bytes')
        input_level(r, 'vcc', False)
        finish(r, failure=FAILURE | GP0)
        assert not r.read(SE, M_STATUS) & NACK_GP
        assert endpoint(r, 'rx-bytes') == before
        assert r.qom(SE, 'rx-progress') == 0 and r.read(SE, RX_STATUS) == 0
        clear(r)
        input_level(r, 'vcc', True)
        check('mid-transfer-vcc-loss-aborts-tx-and-rx-without-late-success')

        write(r, b'\x00', stretch=True)
        input_level(r, 'vcc', False)
        input_level(r, 'vcc', True)
        assert endpoint(r, 'transfer-power-aborted')
        write(r, b'\x04\xe0')
        assert not endpoint(r, 'transfer-power-aborted')
        assert endpoint(r, 'switch-enable-register') == 0xe0
        check('fresh-start-write-after-restored-vcc-establishes-new-boundary')

        write(r, b'\x04\xe0\x60')
        start_write(r, b'\x05\x18')
        r.qt(f'clock_step {byte_ns(r)}')
        before = state(r)
        absolute(r, GCC_BASE + 0x1e000, 1)
        absolute(r, GCC_BASE + 0x1e000, 0)
        r.qt('clock_step 1000000')
        assert state(r) == before
        assert not r.read(SE, M_STATUS) & DONE
        configure(r)
        check('flag-only-wrapper2-reset-cancels-master-without-external-por')

        before = bank(r)
        writes = endpoint(r, 'register-writes')
        r.monitor('system_reset')
        r.qt('clock_step 1')
        assert bank(r) == before and endpoint(r, 'register-writes') == writes
        assert not endpoint(r, 'pointer-valid')
        set_vote(r, 0x52010, 0x206, True)
        configure(r)
        assert read(r, 4, 2) == b'\xe0\x60'
        check('system-reset-preserves-external-powered-bank')

        smmu(r)
        r.write_ram(TX_PA, b'\x08\x33\x44\x55\xa5\xa5')
        dma(r, length=4)
        assert bytes.fromhex(endpoint(r, 'timing-registers-hex'))[:3] == b'\x33\x44\x55'
        assert r.qom(SE, 'dma-read-bytes') == 4
        write(r, b'\x08', stretch=True)
        r.write_ram(RX_PA, b'\xa5' * 8)
        dma(r, receive=True, pointer=RX_IOVA, length=3)
        assert r.read_ram(RX_PA, 8) == b'\x33\x44\x55' + b'\xa5' * 5
        assert r.qom(SE, 'dma-write-bytes') == 3
        check('sid63-nonidentity-dma-tx-and-sequential-rx-with-canaries')

        before = state(r)
        dma(r, pointer=0x30000, failure=FAILURE | GP0)
        assert endpoint(r, 'tx-bytes') == before['tx-bytes']
        assert endpoint(r, 'register-writes') == before['register-writes']
        check('tx-dma-fault-before-any-endpoint-byte', fault=fault_ack(r, 0x30000))

        write(r, b'\x00', stretch=True)
        before = endpoint(r, 'rx-bytes')
        memory_before = r.qom(SE, 'dma-write-bytes')
        payload_before = r.qom(SE, 'rx-payload-bytes')
        dma(r, receive=True, pointer=0x30000, length=1, failure=FAILURE | GP0)
        assert endpoint(r, 'rx-bytes') == before + 1
        assert r.qom(SE, 'rx-progress') == 0
        assert r.qom(SE, 'rx-payload-bytes') == payload_before
        assert r.qom(SE, 'dma-write-bytes') == memory_before
        check('rx-dma-fault-separates-wire-byte-from-guest-memory-delivery',
              fault=fault_ack(r, 0x30000))

        r.write_ram(TX_PA + 0xffe, b'\x08\x77')
        before = endpoint(r, 'register-writes')
        dma(r, pointer=TX_IOVA + 0xffe, length=3, failure=FAILURE | GP0)
        assert r.qom(SE, 'tx-progress') == 2
        assert endpoint(r, 'register-writes') == before + 1
        assert bytes.fromhex(endpoint(r, 'timing-registers-hex'))[0] == 0x77
        check('partial-dma-fault-retains-only-accepted-prefix',
              fault=fault_ack(r, 0x11000))
        write(r, b'\x10\x35')
        assert endpoint(r, 'register-pointer') == 0x11
        idle = save(r, 'idle-one-past')
        check('save-idle-with-reachable-one-past-pointer')
    finally:
        r.close()

    r = fixture('idle-target', incoming=True)
    try:
        load(r, idle)
        assert read(r, 0x10) == b'\x35'
        assert read(r, 8, 3) == b'\x77\x44\x55'
        check('restore-idle-bank-counter-and-fresh-transactions')
        write(r, b'\x04', stretch=True)
        assert r.qom(SE, 'bus-held') and not r.qom(SE, 'command-active')
        held = save(r, 'held-pointer')
    finally:
        r.close()

    r = fixture('held-target', incoming=True)
    try:
        load(r, held)
        assert r.qom(SE, 'bus-held')
        assert read(r, length=2) == b'\xe0\x60'
        check('restore-held-pointer-and-repeated-start-read')
        start_write(r, b'\x08\x66')
        r.qt(f'clock_step {byte_ns(r)}')
        assert r.qom(SE, 'tx-progress') == 1
        active_tx = save(r, 'active-tx-after-pointer')
    finally:
        r.close()

    r = fixture('tx-target', incoming=True)
    try:
        load(r, active_tx)
        before = active_tx['endpoint']
        finish(r)
        assert endpoint(r, 'tx-bytes') == before['tx-bytes'] + 1
        assert endpoint(r, 'register-writes') == before['register-writes'] + 1
        assert bytes.fromhex(endpoint(r, 'timing-registers-hex'))[0] == 0x66
        clear(r)
        check('restore-active-tx-without-duplicate-pointer-or-data')
        write(r, b'\x08', stretch=True)
        r.write(SE, RX_LEN, 3)
        r.write(SE, M_CMD, command_value(2, ADDRESS))
        r.qt(f'clock_step {byte_ns(r)}')
        assert r.qom(SE, 'rx-progress') == 1
        active_rx = save(r, 'active-rx-after-byte')
    finally:
        r.close()

    r = fixture('rx-target', incoming=True)
    try:
        load(r, active_rx)
        before = active_rx['endpoint']['rx-bytes']
        finish(r)
        assert drain(r, 3) == b'\x66\x44\x55'
        assert endpoint(r, 'rx-bytes') == before + 2
        check('restore-active-rx-fifo-cursor-and-no-duplicate-byte')
        mode(r)
        r.write(SE, TX_LEN, 2)
        r.write(SE, M_CMD, command_value(1, ADDRESS))
        assert r.qom(SE, 'command-active') and r.qom(SE, 'bus-held')
        input_level(r, 'vcc', False)
        input_level(r, 'vcc', True)
        assert endpoint(r, 'transfer-power-aborted')
        assert not endpoint(r, 'pointer-valid')
        power_interrupted = save(r, 'power-interrupted-unfed-tx')
    finally:
        r.close()

    r = fixture('power-target', incoming=True)
    try:
        load(r, power_interrupted)
        before = endpoint(r, 'register-writes')
        r.write(SE, TX_FIFO, 0x7708)
        finish(r, failure=NACK)
        assert r.qom(SE, 'tx-progress') == 0
        assert endpoint(r, 'register-writes') == before
        assert endpoint(r, 'timing-registers-hex') == '010101010100000000'
        assert not endpoint(r, 'transfer-power-aborted')
        clear(r)
        assert read(r, 0) == b'\xf1'
        check('restore-power-interrupted-held-state-aborts-old-transfer')
    finally:
        r.close()

    off_args = SimpleNamespace(qemu=args.qemu,
        machine='tb371fc,ufs-enabled=off,gcc-boot-configured=off')
    fixtures['off'] = 1
    r = NormalRig(off_args, out / 'off', enabled=True)
    try:
        initialize(r)
        assert r.qom(SE, 'reference-identity') == PROFILE_ID
        assert r.qom(SE, 'attached-slaves') == 0
        start_write(r, b'\x00')
        finish(r, failure=NACK)
        check('default-off-retains-gi21-empty-bus-nack')
    finally:
        r.close()

    fixtures['profile-mismatch'] = 0
    r = NormalRig(off_args, out / 'profile-mismatch', enabled=True, incoming=True)
    try:
        r.expected_failure = True
        r.expected_exit = 1
        r.qt(f'clock_set {idle["clock_ns"]}')
        r.monitor('migrate-incoming', file_channels(idle['path']))
        assert r.wait_exit(20) == 1
        assert 'invalid migration profile' in (out / 'profile-mismatch/qemu.stderr').read_text()
        check('gi26-stream-rejected-by-default-gi21-target')
    finally:
        r.close()
    report['cleanup'] = verify_i2c_cleanup(out, fixtures)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', required=True)
    parser.add_argument('--out', required=True)
    args = parser.parse_args()
    args.machine = MACHINE
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    report = dict(schema='tb371fc-dio4480-reference-v1', passed=False,
        started_utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),
        machine=MACHINE, qemu_sha256=sha(args.qemu), checks=[],
        guest_cpu_executed=False, analog_output_claimed=False,
        physical_bom_identity_claimed=False)
    try:
        run(args, out, report)
        report['passed'] = True
    except BaseException:
        report['failure'] = traceback.format_exc()
    report['elapsed_seconds'] = round(time.monotonic() - started, 6)
    report['check_count'] = len(report['checks'])
    put_json(out / 'result.json', report)
    print(json.dumps({k: report.get(k) for k in
        ('passed', 'check_count', 'elapsed_seconds', 'failure')}), flush=True)
    raise SystemExit(0 if report['passed'] else 1)


if __name__ == '__main__':
    main()
