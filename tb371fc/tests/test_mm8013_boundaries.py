#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""MM8013 reference protocol through compiled GENI FIFO MMIO and IRQs.

The driver order is pinned to TB371FC 9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1.
Every write starts M_CMD before TX_WM and fills TX_FIFO only after observing
the watermark interrupt. Read Word uses a one-byte command with STOP_STRETCH,
then a repeated START/read, and checks the last-word byte count. No guest CPU,
kernel, hardware battery, electrochemical behavior, or DMA is exercised.
"""
import argparse
from copy import copy
from pathlib import Path
import struct
import sys
import time
import traceback

from geni_i2c_test_contract import (
    CANCEL, CLEAR_ALL, DMA_MODE, DMA_RX_STATUS, DMA_TX_STATUS, DONE, FAILURE,
    GCC_BASE, M_CLEAR, M_CTRL, M_EN, M_STATUS, NACK, RX_FIFO, RX_STATUS,
    S_EN, TX_FIFO, TX_WM, WRAPPER_CLOCKS, cold_operations, instance_row,
    transfer_setup_operations,
)
from geni_i2c_test_transport import I2CRig, file_channels, put_json, sha, verify_i2c_cleanup

if not __debug__:
    raise SystemExit('Run with assertions enabled; Python -O is unsupported.')

INSTANCE, ADDRESS = 3, 0x55
TX_WATERMARK, RX_WATERMARK, RX_LAST_IRQ = 1 << 30, 1 << 26, 1 << 27
RX_LAST, RX_VALID_SHIFT, RX_WORD_MASK = 1 << 31, 28, 0x01ffffff
DEFAULT_MACHINE = 'tb371fc,ufs-enabled=off,gcc-boot-configured=off'
SOURCE_BASE = ('https://raw.githubusercontent.com/tem423/android_kernel_lenovo_tb371fc/'
               '9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/')
SOURCE_PINS = {
    'geni_driver': {
        'url': SOURCE_BASE + 'drivers/i2c/busses/i2c-qcom-geni.c',
        'sha256': '3b9561a5ce7420da2102ce11f2a2e68eed16df3347d2b9fbe91770ef3f29b4a8',
        'evidence': 'IRQ lines 238-345; FIFO transfer setup lines 785-876.',
    },
    'geni_header': {
        'url': SOURCE_BASE + 'include/linux/qcom-geni-se.h',
        'sha256': 'ff0313eaa597c87be8dc83fc7f9befc89ec0bdf26889f98aa1a5652ce980dff7',
        'evidence': 'RX_LAST bit 31, valid bytes bits 30:28, word count bits 24:0.',
    },
    'linux_mm8013': {
        'url': ('https://raw.githubusercontent.com/torvalds/linux/'
                '865730eec5435ce40a5dc3c615077d04c8f95098/drivers/power/supply/mm8013.c'),
        'sha256': 'f9eac483c633b0dc130f1b0a6b7cc0e31b4c7b253740a911f35cb72fd4a2ecdd',
        'evidence': 'BATID_101=0x0101; control write 0x0008; 8-bit commands/LE16 values.',
    },
    'smbus_protocol': {'url': 'https://docs.kernel.org/i2c/smbus-protocol.html',
                       'evidence': 'Read Word/Write Word: DataLow followed by DataHigh.'},
}

# Declared reference-101 policy, not measurements from a physical battery.
REFERENCE_WORDS = {
    0x06: 2981, 0x08: 3800, 0x0c: 2000, 0x12: 4000, 0x14: 0,
    0x16: 0xffff, 0x2a: 0, 0x2c: 50, 0x2e: 100, 0x30: 4200, 0x3c: 4000,
}


class Protocol:
    def __init__(self, rig):
        self.r = rig
        self.transfers = []

    def operations(self, operations):
        base = instance_row(INSTANCE)[1]
        for op in operations:
            reply = self.r.qt(op.command(base))
            if op.direction == 'read':
                assert len(reply) == 1 and int(reply[0], 0) == op.value, (op, reply)

    def initialize(self):
        _, _, _, wrapper, _, vote, mask = instance_row(INSTANCE)
        wo, master, slave, _, _ = WRAPPER_CLOCKS[wrapper]
        masks = {vote: mask}
        masks[wo] = masks.get(wo, 0) | master | slave
        for offset, bits in masks.items():
            addr = GCC_BASE + offset
            old = int(self.r.qt(f'readl {addr:#x}')[0], 0)
            self.r.qt(f'writel {addr:#x} {old | bits:#x}')
            assert int(self.r.qt(f'readl {addr:#x}')[0], 0) == old | bits
        self.operations(cold_operations())
        self.r.intercept(INSTANCE)
        self.r.check_irq(False)

    def setup(self, receive, length, address, stretch):
        ops = transfer_setup_operations(
            receive, length, address, stretch=stretch,
            main=self.r.read(INSTANCE, M_EN),
            secondary=self.r.read(INSTANCE, S_EN),
            prior_dma=self.r.read(INSTANCE, DMA_MODE))
        self.operations(ops)

    def irq_snapshot(self):
        # Same register-read order as geni_i2c_irq(), before any FIFO action.
        row = {name: self.r.read(INSTANCE, offset) for name, offset in (
            ('main', M_STATUS), ('rx', RX_STATUS), ('dma_tx', DMA_TX_STATUS),
            ('dma_rx', DMA_RX_STATUS), ('dma_mode', DMA_MODE))}
        assert row['dma_tx'] == row['dma_rx'] == row['dma_mode'] == 0, row
        return row

    def finish_irq(self, snapshot):
        if snapshot['main'] & FAILURE:
            self.r.write(INSTANCE, TX_WM, 0)
        self.r.write(INSTANCE, M_CLEAR, snapshot['main'])
        if snapshot['main'] & FAILURE:
            # The driver services the error IRQ, then cancels and waits again.
            self.r.write(INSTANCE, M_CTRL, 4)
            cancel = self.irq_snapshot()
            assert cancel['main'] & CANCEL, cancel
            self.r.write(INSTANCE, TX_WM, 0)
            self.r.write(INSTANCE, M_CLEAR, cancel['main'])
        assert self.r.read(INSTANCE, M_STATUS) == 0
        self.r.check_irq(False)

    def send(self, payload, *, stretch=False, address=ADDRESS, expected=DONE):
        payload = bytes(payload)
        assert 0 < len(payload) <= 4
        self.setup(False, len(payload), address, stretch)
        first = self.irq_snapshot()
        self.r.check_irq(True)
        row = {'direction': 'write', 'address': address, 'bytes': payload.hex(),
               'stop_stretch': stretch, 'initial_irq': first, 'fifo_words': []}
        if first['main'] & FAILURE:
            assert expected == NACK and first['main'] == NACK, first
            terminal = first
        else:
            assert first['main'] == TX_WATERMARK, first
            assert first['rx'] == 0
            # This is deliberately after M_CMD and the observed IRQ, never preload.
            word = int.from_bytes(payload.ljust(4, b'\0'), 'little')
            self.r.write(INSTANCE, TX_FIFO, word)
            row['fifo_words'].append(word)
            self.r.write(INSTANCE, TX_WM, 0)
            self.r.write(INSTANCE, M_CLEAR, first['main'])
            terminal = self.irq_snapshot()
            assert terminal['main'] == expected, (row, terminal, expected)
            self.r.check_irq(True)
        row['terminal_irq'] = terminal
        self.finish_irq(terminal)
        self.transfers.append(row)
        return row

    def receive(self, length=2, *, expected=DONE):
        assert length in (1, 2)
        self.setup(True, length, ADDRESS, False)
        snapshot = self.irq_snapshot()
        self.r.check_irq(True)
        row = {'direction': 'read', 'address': ADDRESS, 'length': length,
               'initial_irq': snapshot, 'fifo_words': []}
        if expected == NACK:
            assert snapshot['main'] == NACK and snapshot['rx'] == 0, snapshot
            data = b''
        else:
            assert snapshot['main'] & DONE and snapshot['main'] & RX_LAST_IRQ, snapshot
            assert not snapshot['main'] & ~(DONE | RX_LAST_IRQ | RX_WATERMARK), snapshot
            assert snapshot['rx'] & RX_WORD_MASK == 1, snapshot
            assert snapshot['rx'] & RX_LAST, snapshot
            assert (snapshot['rx'] >> RX_VALID_SHIFT) & 7 == length, snapshot
            word = self.r.read(INSTANCE, RX_FIFO)
            row['fifo_words'].append(word)
            data = word.to_bytes(4, 'little')[:length]
            assert self.r.read(INSTANCE, RX_STATUS) & RX_WORD_MASK == 0
        row['bytes'] = data.hex()
        self.finish_irq(snapshot)
        self.transfers.append(row)
        return data

    def read_word(self, command):
        self.send([command], stretch=True)
        raw = self.receive(2)
        assert len(raw) == 2
        return int.from_bytes(raw, 'little')

    def write_word(self, command, value, *, expected=DONE):
        assert 0 <= value <= 0xffff
        return self.send(bytes([command]) + struct.pack('<H', value), expected=expected)


def case_reference(protocol):
    p = protocol
    checks = []
    assert p.read_word(0x00) == 0
    p.send([0x00, 0x08])
    assert p.read_word(0x00) == 0
    p.send([0x00, 0x08, 0x00, 0x99], expected=NACK)
    assert p.read_word(0x00) == 0
    checks.append('control-response-only-after-complete-valid-word-stop')
    p.write_word(0x00, 0x0008)
    p.r.qt('clock_step 4000000')
    assert p.read_word(0x00) == 0x0101
    checks.append('probe-control-0008-stop-4ms-repeated-start-read-0101')

    # The bounded register contract comes from the actual original Image helpers.
    values = {reg: p.read_word(reg) for reg in
              (0x06, 0x08, 0x0c, 0x12, 0x14, 0x16, 0x2a, 0x2c, 0x2e, 0x30, 0x3c)}
    assert values == REFERENCE_WORDS, values
    checks.append('all-original-image-consumer-registers-readable')

    for value in (0x0000, 0x1234, 0x8001, 0xffff):
        p.write_word(0x30, value)
        assert p.read_word(0x30) == value
    checks.append('voltage-full-le16-boundaries-and-nonsymmetric-byte-order')

    baseline = 0x3456
    p.write_word(0x30, baseline)
    p.send([0x30, 0xab])  # STOP after half a word: ACKed bytes, no commit.
    assert p.read_word(0x30) == baseline
    checks.append('partial-word-stop-discards-write')

    p.send([0x30, 0x34, 0x12, 0x99], expected=NACK)
    assert p.read_word(0x30) == baseline
    checks.append('fourth-byte-nack-does-not-commit-complete-prefix')

    p.send([0x30, 0x77], stretch=True)
    p.receive(2, expected=NACK)
    assert p.read_word(0x30) == baseline
    checks.append('partial-word-repeated-start-rejected-and-discarded')

    p.send([0x30, 0x34, 0x12], stretch=True)
    p.receive(2, expected=NACK)
    assert p.read_word(0x30) == baseline
    checks.append('complete-staged-word-process-call-rejected-without-commit')

    p.send([0x30, 0x34, 0x12], stretch=True)
    p.r.write(INSTANCE, M_CTRL, 4)
    cancel = p.irq_snapshot()
    assert cancel['main'] == CANCEL, cancel
    p.r.check_irq(True)
    p.finish_irq(cancel)
    assert p.read_word(0x30) == baseline
    checks.append('cancel-discards-complete-staged-word-before-stop')

    p.send([0x30])  # A STOP cannot substitute for the command's repeated START.
    p.receive(2, expected=NACK)
    assert p.read_word(0x30) == baseline
    checks.append('stop-clears-command-selection')

    p.receive(2, expected=NACK)
    assert p.read_word(0x00) == 0x0101
    checks.append('normal-master-nack-stop-clears-read-state')

    for wrong_control in (0x0009, 0x0800):
        p.write_word(0x00, wrong_control, expected=NACK)
        assert p.read_word(0x00) == 0x0101
    checks.append('unsupported-and-byte-swapped-control-nack-preserves-response')

    p.write_word(0x08, 0x2211, expected=NACK)
    assert p.read_word(0x08) == values[0x08]
    checks.append('write-to-readonly-register-nack-no-mutation')

    p.send([0xff], stretch=True, expected=NACK)
    assert p.read_word(0x30) == baseline
    checks.append('unknown-register-nack-and-next-transfer-recovers')

    p.send([0x00, 0x08, 0x00], address=0x54, expected=NACK)
    assert p.read_word(0x00) == 0x0101
    checks.append('unattached-address-nack-no-alias')

    p.send([0x30], stretch=True)
    p.send([0x00, 0x08, 0x00], address=0x54, expected=NACK)
    assert p.read_word(0x30) == baseline
    checks.append('held-bus-address-change-nack-no-alias')

    p.write_word(0x30, values[0x30])
    assert p.read_word(0x30) == values[0x30]
    return {'checks': checks, 'initial_reference_words':
            {f'{k:#04x}': v for k, v in values.items()}, 'transfers': p.transfers}


def wait_migration(rig, expected):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        state = rig.monitor('query-migrate')
        if state.get('status') in ('completed', 'failed', 'cancelled'):
            assert state['status'] == expected, state
            return state
        time.sleep(0.02)
    raise AssertionError('Migration did not reach its bounded terminal state')


def migration_source(protocol, out):
    """Only two declared busy refusals and one idle stream; no mutation matrix."""
    p, rows = protocol, []
    baseline = p.read_word(0x30)
    for mode in ('active-tx', 'stop-stretch-held'):
        if mode == 'active-tx':
            p.setup(False, 3, ADDRESS, False)
            assert p.irq_snapshot()['main'] == TX_WATERMARK
        else:
            p.send([0x30], stretch=True)
        p.r.monitor('stop')
        path = out / (mode + '-rejected.mig')
        p.r.monitor('migrate', file_channels(path))
        failed = wait_migration(p.r, 'failed')
        p.r.write(INSTANCE, M_CTRL, 4)
        cancel = p.irq_snapshot()
        assert cancel['main'] == CANCEL, cancel
        p.finish_irq(cancel)
        assert p.read_word(0x30) == baseline
        rows.append({'mode': mode, 'query_migrate': failed,
                     'after_cancel_value': baseline, 'file': path.name})
    p.write_word(0x30, 0x5678)
    assert p.read_word(0x00) == 0x0101 and p.read_word(0x30) == 0x5678
    p.r.monitor('stop')
    path = out / 'idle-reference.mig'
    p.r.monitor('migrate', file_channels(path))
    completed = wait_migration(p.r, 'completed')
    return {'busy_rejections': rows,
            'idle': {'file': str(path), 'bytes': path.stat().st_size,
                     'sha256': sha(path), 'query_migrate': completed,
                     'expected_control_response': 0x0101,
                     'expected_charge_voltage': 0x5678}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', required=True)
    parser.add_argument('--machine', default=DEFAULT_MACHINE)
    parser.add_argument('--out', required=True)
    args = parser.parse_args()
    assert 'mm8013-reference=' not in args.machine
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=False)
    binary = Path(args.qemu).resolve()
    binary_hash = sha(binary)
    report = {'schema': 'tb371fc-mm8013-fifo-boundaries-v1', 'passed': False,
              'source_pins': SOURCE_PINS, 'binary': {'path': str(binary),
              'sha256': binary_hash}, 'fixtures': [],
              'guest_cpu_executed': False, 'guest_driver_executed': False,
              'dma_exercised': False, 'physical_battery_values_claimed': False,
              'test_oracle_reads_model_implementation': False}
    expected_cleanup = {}
    status = 1
    try:
        for name, enabled in (('default-absent', False), ('reference-101', True)):
            fixture_args = copy(args)
            if enabled:
                fixture_args.machine += ',mm8013-reference=on'
            expected_cleanup[name] = 0
            rig = I2CRig(fixture_args, out / name, enabled=True)
            try:
                continuation = rig.start_qtest()
                expected_cleanup[name] = rig.expected_cont
                protocol = Protocol(rig)
                protocol.initialize()
                if enabled:
                    details = case_reference(protocol)
                    report['migration'] = migration_source(protocol, out)
                else:
                    protocol.send([0x00, 0x08, 0x00], expected=NACK)
                    details = {'checks': ['default-off-address-nack'],
                               'transfers': protocol.transfers}
                report['fixtures'].append({'name': name, 'passed': True,
                                           'continuation': continuation, 'details': details})
            finally:
                rig.close()
        fixture_args = copy(args)
        fixture_args.machine += ',mm8013-reference=on'
        name = 'idle-migration-target'
        expected_cleanup[name] = 0
        rig = I2CRig(fixture_args, out / name, enabled=True, incoming=True)
        try:
            rig.intercept(INSTANCE)
            rig.check_irq(False)
            rig.monitor('migrate-incoming', file_channels(Path(report['migration']['idle']['file'])))
            loaded = wait_migration(rig, 'completed')
            continuation = rig.start_qtest()
            expected_cleanup[name] = rig.expected_cont
            protocol = Protocol(rig)
            assert protocol.read_word(0x00) == 0x0101
            assert protocol.read_word(0x30) == 0x5678
            report['fixtures'].append({'name': name, 'passed': True,
                                       'query_migrate': loaded, 'continuation': continuation,
                                       'details': {'checks': ['idle-controller-and-slave-state-restored'],
                                                   'transfers': protocol.transfers}})
        finally:
            rig.close()
        report['processes'] = verify_i2c_cleanup(out, expected_cleanup)
        report['binary_sha256_after'] = sha(binary)
        assert report['binary_sha256_after'] == binary_hash
        report['passed'] = True
        status = 0
    except BaseException as error:
        report['error'] = repr(error)
        report['traceback'] = traceback.format_exc()
        raise
    finally:
        put_json(out / 'result.json', report)
    return status


if __name__ == '__main__':
    sys.exit(main())
