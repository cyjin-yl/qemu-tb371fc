#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Real SE5/SE11 I2C bytes, shared GPIO54 HWEN and KTZ8866 digital state.

Uses the existing owned-process QTest transport. No guest CPU, LED current,
LCD bias voltage, display pixels or physical tablet capture is claimed.
"""
import argparse
import datetime
import json
from pathlib import Path
import time
import traceback
from types import SimpleNamespace

from geni_i2c_test_contract import *
from geni_i2c_test_transport import I2CRig, file_channels, put_json, sha, verify_i2c_cleanup
from test_geni_i2c_sm8250 import set_vote, run_operations
from test_mm8013_normal import NormalRig

if not __debug__:
    raise SystemExit('Assertions are required; do not use Python -O.')

MACHINE = 'tb371fc,ufs-enabled=off,gcc-boot-configured=off,ktz8866-reference=on'
GPIO54 = 0x0f536000  # SM8250 south tile + 54 * 0x1000; public pinctrl table.
SE_IDS = (5, 11)
GP0 = 1 << 9
ERRORS = FAILURE | ILLEGAL | NACK_GP | OVERRUN
APPS, CB, TABLE = 0x15000000, 0x15080000, 0x82000000
TX_IOVA, RX_IOVA = 0x10000, 0x20000
TX_PA, RX_PA = 0x80010000, 0x80020000


def endpoint(r, se, name):
    return r.monitor('qom-get', {'path': f'/machine/ktz8866-se{se}',
                                'property': name})


def state(r, se):
    return {name: endpoint(r, se, name) for name in (
        'brightness-lsb', 'brightness-msb', 'enable-register',
        'latched-brightness-code', 'backlight-enable-bit', 'sink-enable-mask',
        'hwen-high', 'vin-present', 'i2c-ready', 'tx-bytes', 'rx-bytes',
        'register-writes', 'software-resets', 'analog-output-modeled')}


def absolute(r, address, value):
    r.qt(f'writel {address:#x} {value:#x}')


def gpio(r, *, high=True, output=True, mux=0):
    absolute(r, GPIO54 + 4, 2 if high else 0)
    absolute(r, GPIO54, (0x200 if output else 0) | (mux << 2))


def mode(r, se, dma=False):
    run_operations(r, se, select_mode_operations(
        dma, main=r.read(se, M_EN), secondary=r.read(se, S_EN),
        prior_dma=r.read(se, DMA_MODE)))


def configure(r, se):
    run_operations(r, se, cold_operations())
    r.write(se, M_CLK, 0x21)
    r.write(se, SCL, 0x702818)
    mode(r, se)


def initialize(r):
    r.start_qtest()
    set_vote(r, 0x52008, 0x40 | 0x80 | 0x8000 |
             0x100000 | 0x200000 | 0x2000000, True)
    for se in SE_IDS:
        configure(r, se)


def byte_ns(r, se):
    period = r.qom(se, 'se-clock-period')
    hz = (1000000000 << 32) // period
    clocks = 9000000000 * 2 * 24
    return (clocks + hz - 1) // hz


def clear(r, se):
    r.write(se, M_CLEAR, CLEAR_ALL)
    r.write(se, DMA_TX_CLEAR, CLEAR_ALL)
    r.write(se, DMA_RX_CLEAR, CLEAR_ALL)


def start_write(r, se, payload, *, address=0x11, stretch=False, pad=0):
    assert 1 <= len(payload) <= 4
    clear(r, se)
    mode(r, se)
    r.write(se, TX_LEN, len(payload))
    r.write(se, M_CMD, command_value(1, address, stretch))
    if r.qom(se, 'command-active'):
        r.write(se, TX_WM, 1)
        r.write(se, TX_FIFO, int.from_bytes(payload, 'little') | pad)


def finish(r, se, *, failure=0, dma=None):
    for _ in range(12):
        main = r.read(se, M_STATUS)
        status = r.read(se, DMA_RX_STATUS if dma == 'rx' else DMA_TX_STATUS) \
            if dma else main
        if main & ERRORS or status & (DMA_DONE if dma else DONE):
            break
        r.qt(f'clock_step {byte_ns(r, se)}')
    else:
        raise AssertionError('Transfer did not settle')
    if failure:
        assert main & failure == failure, hex(main)
        assert not main & DONE, hex(main)
        assert not r.read(se, DMA_TX_STATUS) & DMA_DONE
        assert not r.read(se, DMA_RX_STATUS) & DMA_DONE
    else:
        assert not main & ERRORS, hex(main)
        assert status & (DMA_DONE if dma else DONE), hex(status)
        if dma:
            assert not main & DONE
    assert not r.qom(se, 'command-active')
    return main


def write(r, se, payload, **kwargs):
    start_write(r, se, payload, **kwargs)
    finish(r, se)
    clear(r, se)


def read(r, se, register, *, combined=False, pointer_stop=False):
    clear(r, se)
    mode(r, se)
    if combined:
        r.write(se, TX_LEN, 1)
        r.write(se, RX_LEN, 1)
        r.write(se, M_CMD, command_value(3, 0x11))
        r.write(se, TX_FIFO, register)
    else:
        write(r, se, bytes([register]), stretch=not pointer_stop)
        assert r.qom(se, 'bus-held') is (not pointer_stop)
        r.write(se, RX_LEN, 1)
        r.write(se, M_CMD, command_value(2, 0x11))
    assert not r.read(se, M_STATUS) & DONE
    finish(r, se)
    assert r.read(se, RX_STATUS) == 0x90000001  # LAST, one valid byte, one word.
    value = r.read(se, RX_FIFO)
    assert r.read(se, RX_STATUS) == 0
    clear(r, se)
    assert not r.qom(se, 'bus-held')
    return value


def smmu(r):
    def q(a, v):
        r.qt(f'writeq {a:#x} {v:#x}')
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
    for index, sid in enumerate((0x5a3, 0x43)):
        absolute(r, APPS + 0x800 + index * 4, 0x80000000 | sid)
        absolute(r, APPS + 0xc00 + index * 4, 0)
    absolute(r, APPS, 0x200436)


def dma(r, se, *, receive=False, pointer=TX_IOVA, length=2, failure=0):
    clear(r, se)
    mode(r, se, True)
    r.write(se, RX_LEN if receive else TX_LEN, length)
    r.write(se, M_CMD, command_value(2 if receive else 1, 0x11))
    assert not r.read(se, M_STATUS) & DONE
    assert not r.read(se, DMA_RX_STATUS if receive else DMA_TX_STATUS) & DMA_DONE
    run_operations(r, se, dma_preparation_operations(receive, pointer, length))
    finish(r, se, failure=failure, dma='rx' if receive else 'tx')
    if failure:
        assert r.read(se, DMA_RX_STATUS if receive else DMA_TX_STATUS) & DMA_SBE
    clear(r, se)


def run(args, out, report):
    fixtures = {}

    def check(name, **details):
        report['checks'].append(dict(name=name, passed=True, **details))

    def fixture(name, incoming=False):
        fixtures[name] = 1
        return NormalRig(args, out / name, incoming=incoming)

    r = fixture('source')
    saved = out / 'ktz-idle.mig'
    try:
        initialize(r)
        r.intercept(5)
        for se in SE_IDS:
            assert r.qom(se, 'reference-identity') == 0x47493235
            assert r.qom(se, 'attached-slaves') == 1
            assert not endpoint(r, se, 'hwen-high')
            start_write(r, se, b'\x04\x00')
            finish(r, se, failure=NACK)
            assert endpoint(r, se, 'tx-bytes') == 0
            clear(r, se)
        check('cold-hwen-low-address-nack-on-both-buses')

        gpio(r, high=True, output=False)
        assert all(not endpoint(r, s, 'hwen-high') for s in SE_IDS)
        start_write(r, 5, b'\x04\x00')
        finish(r, 5, failure=NACK)
        clear(r, 5)
        gpio(r, high=True)
        r.qt('clock_step 149999')
        for se in SE_IDS:
            start_write(r, se, b'\x04\x00')
            finish(r, se, failure=NACK)
            clear(r, se)
        r.qt('clock_step 1')
        assert all(endpoint(r, s, 'i2c-ready') for s in SE_IDS)
        check('out-and-oe-and-exact-150us-gate')

        mode(r, 5)
        r.write(5, TX_LEN, 2)
        r.write(5, M_CMD, command_value(1, 0x11))
        r.write(5, TX_WM, 1)
        assert r.qom(5, 'command-active')
        r.qt('clock_step 1000000')
        assert endpoint(r, 5, 'register-writes') == 0
        assert not r.read(5, M_STATUS) & DONE
        r.write(5, M_CLEAR, CLEAR_ALL)
        assert r.read(5, M_STATUS) & (1 << 30)  # Empty TX watermark is level.
        r.check_irq(True)
        r.write(5, TX_FIFO, 0xa55a0004)  # Only low 04,00 belong to this transfer.
        step = byte_ns(r, 5)
        r.qt(f'clock_step {step}')
        assert endpoint(r, 5, 'register-writes') == 0
        assert not r.read(5, M_STATUS) & DONE
        r.qt(f'clock_step {step}')
        finish(r, 5)
        assert endpoint(r, 5, 'brightness-lsb') == 0
        assert endpoint(r, 5, 'latched-brightness-code') == 2047
        assert endpoint(r, 5, 'tx-bytes') == 2
        assert r.read(5, TX_STATUS) == 0
        clear(r, 5)
        r.check_irq(False)
        check('address-ack-and-starvation-do-not-complete-byte-accurate-fifo')

        write(r, 5, b'\x05\x10')
        write(r, 5, b'\x08\x7f')
        assert endpoint(r, 5, 'latched-brightness-code') == 128
        assert endpoint(r, 5, 'backlight-enable-bit')
        assert endpoint(r, 11, 'latched-brightness-code') == 2047
        assert not endpoint(r, 11, 'backlight-enable-bit')
        for payload in (b'\x04\x00', b'\x05\x10', b'\x08\x7f'):
            write(r, 11, payload)
        assert all(endpoint(r, s, 'latched-brightness-code') == 128 for s in SE_IDS)
        assert all(endpoint(r, s, 'backlight-enable-bit') for s in SE_IDS)
        check('actual-linux-three-write-sequence-and-independent-halves')

        for se in SE_IDS:
            assert read(r, se, 4) == 0
            assert read(r, se, 5, combined=True) == 0x10
            assert read(r, se, 8, pointer_stop=True) == 0x7f
        check('single-byte-read-repeated-start-combined-and-pointer-across-stop')

        write(r, 5, b'\x04\xf8')
        assert endpoint(r, 5, 'brightness-lsb') == 0
        assert endpoint(r, 5, 'latched-brightness-code') == 128
        write(r, 5, b'\x04\x03\x21')
        assert endpoint(r, 5, 'latched-brightness-code') == 267
        start_write(r, 5, b'\x04\x02\x22\x99')
        finish(r, 5, failure=NACK)
        assert r.qom(5, 'tx-progress') == 3
        assert endpoint(r, 5, 'latched-brightness-code') == 274
        clear(r, 5)
        check('lsb-shadow-reserved-mask-auto-increment-and-partial-ack-retention')

        before = state(r, 11)
        write(r, 5, b'\x08\xff')
        assert read(r, 5, 4) == 7
        assert read(r, 5, 5) == 0xff
        assert read(r, 5, 8) == 0x3f
        assert endpoint(r, 5, 'latched-brightness-code') == 2047
        assert not endpoint(r, 5, 'backlight-enable-bit')
        assert state(r, 11) == before
        check('software-reset-priority-defaults-and-other-chip-isolation')

        for se in SE_IDS:
            start_write(r, se, b'\x04\x00', address=0x12)
            finish(r, se, failure=NACK)
            clear(r, se)
            start_write(r, se, b'\x0f')
            finish(r, se, failure=NACK)
            clear(r, se)
        check('unknown-slave-and-unimplemented-register-stay-nack')

        write(r, 5, b'\x05\x01')
        write(r, 5, b'\x08\x7f')
        start_write(r, 5, b'\x04\x03\x04')
        r.qt(f'clock_step {byte_ns(r, 5)}')
        gpio(r, high=False)
        finish(r, 5, failure=NACK)
        r.qt('clock_step 1000000')
        assert all(endpoint(r, s, 'latched-brightness-code') == 2047 for s in SE_IDS)
        assert all(not endpoint(r, s, 'backlight-enable-bit') for s in SE_IDS)
        clear(r, 5)
        gpio(r)
        r.qt('clock_step 150000')
        check('shared-hwen-fall-resets-both-and-no-late-write-success')

        write(r, 5, b'\x04', stretch=True)
        r.write(5, RX_LEN, 1)
        r.write(5, M_CMD, command_value(2, 0x11))
        gpio(r, mux=1)
        finish(r, 5, failure=FAILURE | GP0)
        assert not r.read(5, M_STATUS) & NACK_GP
        assert r.qom(5, 'rx-progress') == 0
        assert r.read(5, RX_STATUS) == 0
        clear(r, 5)
        gpio(r)
        r.qt('clock_step 150000')
        check('mux-loss-before-rx-byte-is-reference-abort-not-data-nack')

        r.qt('set_irq_in /machine/ktz8866-se5 vin 0 0')
        start_write(r, 5, b'\x04\x00')
        finish(r, 5, failure=NACK)
        clear(r, 5)
        assert endpoint(r, 11, 'i2c-ready')
        r.qt('set_irq_in /machine/ktz8866-se5 vin 0 1')
        r.qt('clock_step 150000')
        check('vin-loss-is-per-chip-and-restoration-requires-startup-delay')

        smmu(r)
        for se, sid in ((5, 0x5a3), (11, 0x43)):
            r.write_ram(TX_PA, b'\x05\x12\xa5\xa5')
            dma(r, se)
            assert endpoint(r, se, 'latched-brightness-code') == 151
            write(r, se, b'\x05', stretch=True)
            r.write_ram(RX_PA, b'\xa5' * 4)
            dma(r, se, receive=True, pointer=RX_IOVA, length=1)
            assert r.read_ram(RX_PA, 4) == b'\x12\xa5\xa5\xa5'
            before = endpoint(r, se, 'register-writes')
            dma(r, se, pointer=0x30000, failure=FAILURE | GP0)
            assert endpoint(r, se, 'register-writes') == before
            # Both SIDs use CB0. A fault blocks subsequent accesses while
            # SCTLR.HUPCF is clear, so acknowledge it before the next SID.
            fsr = int(r.qt(f'readl {CB + 0x58:#x}')[0], 0)
            far = int(r.qt(f'readq {CB + 0x60:#x}')[0], 0)
            fault_mask = 0x800001fe
            assert fsr & fault_mask and far == 0x30000, (fsr, far)
            absolute(r, CB + 0x58, fsr & fault_mask)
            cleared = int(r.qt(f'readl {CB + 0x58:#x}')[0], 0)
            # FSR.FORMAT (bit 10) is read-only and remains set for AArch64.
            assert not cleared & fault_mask, hex(cleared)
            assert cleared & (1 << 10), hex(cleared)
            check('translated-dma-and-unmapped-iova-rejection', se=se, sid=sid,
                  fault_status=fsr, fault_address=far,
                  after_fault_w1c=cleared, fault_w1c_verified=True)

        # Actual master block reset is distinct from external KTZ power reset.
        for se, bcr in ((5, 0x17000), (11, 0x18000)):
            write(r, se, b'\x04\x05')
            start_write(r, se, b'\x05\x22')
            before = state(r, se)
            absolute(r, GCC_BASE + bcr, 1)
            absolute(r, GCC_BASE + bcr, 0)
            r.qt('clock_step 1000000')
            assert state(r, se) == before
            assert not r.read(se, M_STATUS) & DONE
            configure(r, se)
            check('qup-reset-cancels-pending-transfer-without-resetting-external-chip',
                  se=se, geni_i2c_enabled=False)

        for se in SE_IDS:
            write(r, se, b'\x04\x00')
            write(r, se, b'\x05\x10')
            write(r, se, b'\x08\x7f')
        report['final_source_state'] = {str(s): state(r, s) for s in SE_IDS}
        report['clock_ns'] = r.clock_ns
        r.monitor('stop')
        r.monitor('migrate', file_channels(saved))
        report['migration'] = r.migrate_wait()
        report['stream_sha256'] = sha(saved)
        check('save-normal-idle-state')
    finally:
        r.close()

    r = fixture('target', incoming=True)
    try:
        r.qt(f'clock_set {report["clock_ns"]}')
        r.monitor('migrate-incoming', file_channels(saved))
        r.migrate_wait()
        assert sha(saved) == report['stream_sha256']
        assert {str(s): state(r, s) for s in SE_IDS} == report['final_source_state']
        r.start_qtest()
        assert read(r, 5, 5) == 0x10
        assert read(r, 11, 8) == 0x7f
        check('restore-idle-state-provider-pins-and-fresh-i2c-transactions')
        start_write(r, 5, b'\x04\x06')
        r.qt(f'clock_step {byte_ns(r, 5)}')
        assert r.qom(5, 'tx-progress') == 1  # Pointer ACKed, value still queued.
        active_before = state(r, 5)
        assert r.qom(5, 'bus-held')
        active_clock = r.clock_ns
        active_stream = out / 'ktz-active.mig'
        r.monitor('stop')
        r.monitor('migrate', file_channels(active_stream))
        r.migrate_wait()
        active_sha = sha(active_stream)
    finally:
        r.close()

    r = fixture('active-target', incoming=True)
    try:
        r.qt(f'clock_set {active_clock}')
        r.monitor('migrate-incoming', file_channels(active_stream))
        r.migrate_wait()
        assert sha(active_stream) == active_sha
        assert state(r, 5) == active_before
        assert r.qom(5, 'tx-progress') == 1
        r.start_qtest()
        finish(r, 5)
        assert endpoint(r, 5, 'tx-bytes') == active_before['tx-bytes'] + 1
        assert endpoint(r, 5, 'register-writes') == active_before['register-writes'] + 1
        assert endpoint(r, 5, 'brightness-lsb') == 6
        assert endpoint(r, 5, 'latched-brightness-code') == 128
        clear(r, 5)
        check('restore-held-active-write-without-duplicate-byte')
    finally:
        r.close()

    off_args = SimpleNamespace(qemu=args.qemu,
        machine='tb371fc,ufs-enabled=off,gcc-boot-configured=off')
    fixtures['off'] = 1
    r = NormalRig(off_args, out / 'off', enabled=True)
    try:
        initialize(r)
        for se in SE_IDS:
            assert r.qom(se, 'reference-identity') == PROFILE_ID
            assert r.qom(se, 'attached-slaves') == 0
            start_write(r, se, b'\x04\x00')
            finish(r, se, failure=NACK)
        check('default-off-keeps-existing-empty-bus-profile')
    finally:
        r.close()
    r = fixture('time-boundary')
    try:
        initialize(r)
        r.qt(f'clock_set {(1 << 63) - 100001}')
        gpio(r)
        for se in SE_IDS:
            assert endpoint(r, se, 'hwen-high')
            assert endpoint(r, se, 'ready-at-ns') == -1
            assert not endpoint(r, se, 'i2c-ready')
            start_write(r, se, b'\x04\x00')
            finish(r, se, failure=NACK)
            clear(r, se)
        check('unrepresentable-startup-interval-fails-closed-without-overflow')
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
    started = time.monotonic()
    report = dict(schema='tb371fc-ktz8866-reference-v1', passed=False,
                  started_utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                  machine=MACHINE, qemu_sha256=sha(args.qemu), checks=[],
                  guest_cpu_executed=False, analog_display_output_claimed=False)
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
