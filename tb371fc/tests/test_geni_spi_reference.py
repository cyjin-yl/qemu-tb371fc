#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Independent SPI consumer checks, following pinned Lenovo driver ordering.

Uses compiled device MMIO and actual IRQ output. No guest CPU, physical SPI
peripheral, original disk, GSI DMA or fabricated Novatek identity is involved.
The fixture does not read model implementation files for its expected values.
"""
import argparse
from copy import copy
from pathlib import Path
import json
import sys
import time
import traceback

sys.dont_write_bytecode = True
BASE, GCC, PATH = 0x880000, 0x100000, '/machine/geni-spi-wrap2-s0'
VOTE, VOTE_BITS, CORE_BIT, BCR = 0x52010, 0x16, 0x10, 0x1e000
M_AHB_BIT, S_AHB_BIT = 0x4, 0x2
WRONG_VOTE, WRONG_BITS, WRONG_BCR = 0x52008, 0x700000, 0x18000
FW, FIFO_DISABLE, HW0, HW1 = 0x68, 0x64, 0xe24, 0xe28
M_CMD, M_CTRL, M_STATUS, M_EN, M_CLEAR = 0x600, 0x604, 0x610, 0x614, 0x618
TX_FIFO, RX_FIFO, RX_STATUS, TX_WM, RX_WM = 0x700, 0x780, 0x804, 0x80c, 0x810
TX_LEN, RX_LEN, DMA_MODE, LOOPBACK = 0x26c, 0x270, 0x258, 0x22c
DONE, ILLEGAL, FAILURE, CANCEL, ABORT = 1, 4, 8, 16, 32
TX_WATERMARK, RX_WATERMARK, RX_LAST_IRQ = 1 << 30, 1 << 26, 1 << 27
RX_LAST, RX_WORD_MASK = 1 << 31, 0x1ffffff
IRQ_ENABLE = 0x33c0007e | DONE | TX_WATERMARK | RX_WATERMARK | RX_LAST_IRQ
DMA_TX_STATUS, DMA_RX_STATUS = 0xc40, 0xd40
SOURCE_PREFIX = ('https://raw.githubusercontent.com/tem423/android_kernel_lenovo_tb371fc/'
                 '9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/')
SOURCE_PINS = {
    'vendor_clock_binding': {'url': SOURCE_PREFIX + 'include/dt-bindings/clock/qcom,gcc-kona.h',
                            'sha256': 'ec7b2a775a7f96a543c064c7fc733fb83ffa7e3dae3c4bb517200627ae5f7fed'},
    'vendor_clock_driver': {'url': SOURCE_PREFIX + 'drivers/clk/qcom/gcc-kona.c',
                           'sha256': 'ed208678508c983d0989f1f135fac898c5a9a91c14af1fa42cd7ea2f24cd14cd'},
    'spi_driver': {'url': SOURCE_PREFIX + 'drivers/spi/spi-geni-qcom.c',
                   'sha256': 'ee8afd17d7022c494b7bf7529e9cafd6e080cd6b0575803fd8724e44c7aa2231'},
    'geni_helper': {'url': SOURCE_PREFIX + 'drivers/platform/msm/qcom-geni-se.c',
                    'sha256': '825bc397caabf39af269127ca641e86f1244929fdc9daad613f2cb7d913d1dd3'},
    'geni_header': {'url': SOURCE_PREFIX + 'include/linux/qcom-geni-se.h',
                    'sha256': 'ff0313eaa597c87be8dc83fc7f9befc89ec0bdf26889f98aa1a5652ce980dff7'},
}


class Consumer:
    def __init__(self, rig):
        self.r = rig
        self.transfers = []

    def read(self, off, width='l'):
        return int(self.r.qt(f'read{width} {BASE + off:#x}')[0], 0)

    def write(self, off, value, width='l'):
        self.r.qt(f'write{width} {BASE + off:#x} {value:#x}')

    def qom(self, prop):
        return self.r.monitor('qom-get', {'path': PATH, 'property': prop})

    def gcc_read(self, off):
        return int(self.r.qt(f'readl {GCC + off:#x}')[0], 0)

    def gcc_write(self, off, value):
        self.r.qt(f'writel {GCC + off:#x} {value:#x}')
        self.r.qt('clock_step 100000')

    def irq(self, level):
        assert self.r.qt('endianness') == ['little']
        actual = self.qom('irq-level')
        assert actual is level and self.r.irq[0] is level, (actual, self.r.irq, level)

    def initialize(self):
        # Pinned vendor se_geni_clks_on: master AHB, slave AHB, then SE.
        self.gcc_write(VOTE, self.gcc_read(VOTE) | M_AHB_BIT)
        assert self.qom('m-ahb-clock-period') > 0
        self.gcc_write(VOTE, self.gcc_read(VOTE) | S_AHB_BIT)
        assert self.qom('s-ahb-clock-period') > 0 and self.qom('bus-available')
        self.gcc_write(VOTE, self.gcc_read(VOTE) | CORE_BIT)
        assert self.qom('engine-available')
        assert (self.read(FW) >> 8) & 0xff == 1
        assert self.read(FIFO_DISABLE) & 1 == 0
        assert self.read(HW0) == self.read(HW1) == 0x20100000
        assert self.qom('attached-peripherals') == 0
        assert self.qom('se-clock-period') > 0
        # Actual geni_se_init order and then the SPI FIFO/word setup.
        for off, value in [(0x28, 0x7f), (0xe30, 0xf), (0x24, 0x7f),
                           (0x20, 1), (0xe1c, 0xf), (DMA_MODE, 0), (0xe18, 0),
                           (RX_WM, 0), (0x814, 14), (M_EN, 0x33c0007e),
                           (0x644, 0x03003e3e), (0x7c, 0), (0x48, 0x11),
                           (0x260, 0x7f8fe), (0x264, 0xffefe),
                           (0x284, 0x7f8fe), (0x288, 0xffefe), (0x268, 4),
                           (0x254, 0), (LOOPBACK, 0), (0x250, 0), (0x224, 0),
                           (0x230, 0), (0x24c, 0), (0x278, 0)]:
            self.write(off, value)
        self.fifo_mode()
        self.irq(False)

    def fifo_mode(self):
        # geni_se_select_fifo_mode: preserve actual clear/enable ordering.
        self.write(0xe18, 0)
        for off in (M_CLEAR, 0x648, 0xc44, 0xd44):
            self.write(off, 0xffffffff)
        self.write(0xe1c, 0xffffffff)
        self.write(M_EN, IRQ_ENABLE)
        self.write(0x644, 0x03003e3f)
        self.write(DMA_MODE, 0)

    def start(self, opcode, count, *, fragment=False):
        self.write(TX_WM, 0)
        self.write(M_CLEAR, 0xffffffff)
        if opcode & 1:
            self.write(TX_LEN, count)
        if opcode & 2:
            self.write(RX_LEN, count)
        self.write(0x25c, 0)
        self.write(M_CMD, (opcode << 27) | (4 if fragment else 0))
        # Vendor command is issued before TX watermark is armed.
        if opcode & 1:
            self.write(TX_WM, 1)

    def consume_rx(self, count):
        status = self.read(RX_STATUS)
        words = (count + 3) // 4
        assert status & RX_LAST and status & RX_WORD_MASK == words, (status, count)
        valid = (status >> 28) & 7
        assert valid == count % 4 if count % 4 else valid in (0, 4), (status, count)
        data = b''.join(self.read(RX_FIFO).to_bytes(4, 'little') for _ in range(words))[:count]
        assert self.read(RX_STATUS) & RX_WORD_MASK == 0
        return data

    def transfer(self, payload=None, *, receive=0, loopback=False, fragment=False):
        payload = bytes(payload) if payload is not None else None
        count = len(payload) if payload is not None else receive
        assert 0 < count <= 64 and receive in (0, count)
        opcode = (1 if payload is not None else 0) | (2 if receive else 0)
        self.write(LOOPBACK, int(loopback))
        self.start(opcode, count, fragment=fragment)
        first = self.read(M_STATUS)
        partial_rx = bytearray()
        if payload is not None:
            assert first & TX_WATERMARK and not first & (DONE | FAILURE | RX_LAST_IRQ), first
            assert self.qom('command-active') is True
            self.irq(True)
            # Reproduces the driver's RX-before-TX ISR ordering. No RX yet.
            assert self.read(RX_STATUS) & RX_WORD_MASK == 0
            offset = 0
            while offset < count:
                snapshot = self.read(M_STATUS)
                assert snapshot & TX_WATERMARK and not snapshot & DONE, snapshot
                # geni_spi_irq services pending RX before TX. With 16 FIFO
                # words and TX watermark 1 the vendor writes at most60bytes
                # in one ISR; a64byte transfer necessarily takes two.
                if snapshot & (RX_WATERMARK | RX_LAST_IRQ):
                    receive_status = self.read(RX_STATUS)
                    assert not receive_status & RX_LAST
                    words = receive_status & RX_WORD_MASK
                    for _ in range(words):
                        partial_rx.extend(self.read(RX_FIFO).to_bytes(4, 'little'))
                stop = min(count, offset + 60)
                while offset < stop:
                    word = int.from_bytes(payload[offset:offset + 4].ljust(4, b'\0'), 'little')
                    self.write(TX_FIFO, word)
                    offset += min(4, stop - offset)
                    if offset < count:
                        assert not self.read(M_STATUS) & DONE
                if offset == count:
                    self.write(TX_WM, 0)
                self.write(M_CLEAR, snapshot)  # Acknowledge the captured ISR only.
        status = self.read(M_STATUS)
        assert status & DONE and not status & (ILLEGAL | FAILURE | CANCEL | ABORT), status
        assert self.qom('command-active') is False
        self.irq(True)
        data = b''
        if receive:
            assert status & RX_LAST_IRQ
            # A level watermark cannot be lost while unread FIFO data remains.
            if status & RX_WATERMARK:
                self.write(M_CLEAR, RX_WATERMARK)
                assert self.read(M_STATUS) & RX_WATERMARK
            data = bytes(partial_rx) + self.consume_rx(count - len(partial_rx))
            expected = payload if loopback and payload is not None else b'\xff' * count
            assert data == expected, (data.hex(), expected.hex())
        else:
            assert self.read(RX_STATUS) & RX_WORD_MASK == 0
        if payload is not None:
            assert self.qom('last-tx-hex') == payload.hex()
        self.write(M_CLEAR, 0xffffffff)
        self.irq(False)
        assert self.qom('cs-asserted') is fragment
        self.transfers.append({'opcode': opcode, 'count': count, 'tx': None if payload is None else payload.hex(),
                               'rx': data.hex(), 'loopback': loopback, 'fragment': fragment})
        return data

    def cancel(self, abort=False):
        self.write(M_CTRL, 2 if abort else 4)
        self.write(TX_WM, 0)
        status = self.read(M_STATUS)
        assert status & (ABORT if abort else CANCEL) and not status & DONE, status
        assert not self.qom('command-active') and not self.qom('cs-asserted')
        self.write(M_CLEAR, 0xffffffff)
        self.irq(False)


def wait_migration(rig, expected):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        state = rig.monitor('query-migrate')
        if state.get('status') in ('completed', 'failed', 'cancelled'):
            assert state['status'] == expected, state
            return state
        time.sleep(0.02)
    raise AssertionError('Migration did not terminate within 15 seconds')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', required=True)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--helpers', type=Path, default=Path(__file__).parent)
    parser.add_argument('--machine', default='tb371fc,ufs-enabled=off,gcc-boot-configured=off')
    args = parser.parse_args()
    if not __debug__:
        raise SystemExit('Assertions are required; do not use Python -O.')
    sys.path.insert(0, str(args.helpers.resolve()))
    from geni_i2c_test_transport import I2CRig, put_json, sha, verify_i2c_cleanup, file_channels
    assert 'geni-spi-reference' not in args.machine
    out = args.out.resolve(); out.mkdir(parents=True, exist_ok=False)
    checks, fixtures, cleanup = [], [], {}
    report = {'schema': 'tb371fc-geni-spi-consumer-v2', 'passed': False,
              'qemu_sha256': sha(args.qemu), 'test_sha256': sha(__file__),
              'source_pins': SOURCE_PINS, 'checks': checks, 'fixtures': fixtures,
              'helpers_sha256': {name: sha(args.helpers / name) for name in (
                  'geni_i2c_test_transport.py', 'geni_i2c_test_contract.py', 'qce_bam_test_transport.py')},
              'guest_cpu_executed': False, 'physical_peripherals_attached': False,
              'original_luns_opened': False, 'test_reads_model_source_as_oracle': False,
              'qtest_ok_is_memtx_result': False}
    current = None

    def check(name, detail=None):
        checks.append({'name': name, 'passed': True, 'detail': detail})

    def start(name, enabled=True, incoming=False, i2c_enabled=True):
        nonlocal current
        assert current is None
        a = copy(args)
        if enabled:
            a.machine += ',geni-spi-reference=on'
        current = I2CRig(a, out / name, enabled=i2c_enabled, incoming=incoming)
        cleanup[name] = 0
        if enabled:
            current.qt('irq_intercept_out ' + PATH + ' sysbus-irq')
        if not incoming:
            current.start_qtest(); cleanup[name] = 1
        fixtures.append({'name': name, 'argv': current.command_line})
        return Consumer(current)

    def close():
        nonlocal current
        if current is not None:
            current.close(); current = None

    try:
        p = start('default-off', enabled=False)
        children = p.r.monitor('qom-list', {'path': '/machine'})
        assert not any(row['name'] == 'geni-spi-wrap2-s0' for row in children)
        p.read(FW)
        close()
        stderr = (out / 'default-off/qemu.stderr').read_text(errors='replace')
        assert '0x880068' in stderr and ('Invalid read' in stderr or 'unassigned' in stderr)
        check('default-off-has-no-device-or-mmio-window')

        p = start('spi-alone', i2c_enabled=False)
        children = p.r.monitor('qom-list', {'path': '/machine'})
        assert p.r.monitor('qom-get', {'path': '/machine',
                                      'property': 'geni-i2c-enabled'}) is False
        # Existing inert I2C children remain present when their profile is off.
        for child in children:
            if child['name'].startswith('geni-i2c-se'):
                assert p.r.monitor('qom-get', {'path': '/machine/' + child['name'],
                                               'property': 'enabled-reference'}) is False
        assert not p.qom('bus-available') and not p.qom('engine-available')
        wrong_votes = p.gcc_read(WRONG_VOTE)
        p.gcc_write(WRONG_VOTE, wrong_votes | WRONG_BITS)
        p.gcc_write(WRONG_BCR, 1)
        assert p.qom('reset-held') is False
        assert all(p.qom(prop) == 0 for prop in
                   ('se-clock-period', 'm-ahb-clock-period', 's-ahb-clock-period'))
        rejected = p.qom('rejected-accesses')
        p.read(FW)
        assert p.qom('rejected-accesses') == rejected + 1
        p.gcc_write(WRONG_BCR, 0)
        p.gcc_write(WRONG_VOTE, wrong_votes)
        check('wrong-wrapper-votes-and-reset-cannot-power-spi')
        p.gcc_write(VOTE, p.gcc_read(VOTE) | M_AHB_BIT)
        assert p.qom('m-ahb-clock-period') > 0
        assert p.qom('s-ahb-clock-period') == 0 and not p.qom('bus-available')
        p.gcc_write(VOTE, p.gcc_read(VOTE) | S_AHB_BIT)
        assert p.qom('bus-available') and not p.qom('engine-available')
        assert p.read(FW) == 0x100
        p.gcc_write(VOTE, p.gcc_read(VOTE) | CORE_BIT)
        assert p.qom('engine-available')
        # Existing documented wrapper reference, also required without I2C.
        assert int(p.r.qt('readl 0x8c0004')[0], 0) == 0x20050000
        p.initialize()
        p.transfer(b'\xff\xff\xff'); p.transfer(b'\x80\x5a')
        p.gcc_write(BCR, 1)
        assert p.qom('reset-held') and not p.qom('bus-available')
        p.gcc_write(BCR, 0)
        assert not p.qom('reset-held') and p.qom('bus-available')
        p.initialize(); p.transfer(b'\x07')
        check('native-wrapper2-clock-order-and-spi-alone-probe-reset')
        close()

        p = start('reference')
        p.initialize()
        check('source-pinned-protocol-fifo-and-driver-initialization')
        for payload in (b'\xff\xff\xff', b'\x80\x5a', b'\x00' * 7):
            p.transfer(payload)
        assert p.transfer(bytes(range(8)), receive=8) == b'\xff' * 8
        check('native-probe-3-2-7-byte-writes-and-8-byte-duplex')
        for count in (1, 2, 3, 7, 64):
            data = bytes((i * 37 + count) & 255 for i in range(count))
            assert p.transfer(data, receive=count, loopback=True) == data
        assert p.transfer(receive=3) == b'\xff' * 3
        check('loopback-little-endian-tail-counts-and-64-byte-boundary')

        p.start(1, 3)
        assert p.read(M_STATUS) & TX_WATERMARK
        p.write(M_CLEAR, TX_WATERMARK)
        assert p.read(M_STATUS) & TX_WATERMARK
        p.write(M_EN, 0); p.irq(False)
        p.write(M_EN, IRQ_ENABLE); p.irq(True)
        p.write(0xe1c, 0); p.irq(False)
        p.write(0xe1c, 0xf); p.irq(True)
        p.cancel()
        p.start(1, 2); p.cancel(abort=True)
        p.transfer(b'\x12\x34', fragment=True)
        p.transfer(b'\x56')
        check('level-watermark-mask-unmask-fragment-cancel-and-abort')

        before = (p.qom('tx-payload-bytes'), p.qom('rx-payload-bytes'))
        for opcode, count in ((1, 65), (2, 65), (31, 1)):
            p.start(opcode, count)
            status = p.read(M_STATUS)
            assert status & (ILLEGAL | FAILURE) == ILLEGAL | FAILURE and not status & DONE, status
            assert not p.qom('command-active')
            p.write(TX_WM, 0); p.write(M_CLEAR, 0xffffffff)
        p.write(0x268, 5)  # Unsupported 9-bit words, never silently treated as bytes.
        p.start(1, 1)
        assert p.read(M_STATUS) & FAILURE and not p.read(M_STATUS) & DONE
        p.write(TX_WM, 0); p.write(M_CLEAR, 0xffffffff); p.write(0x268, 4)
        assert before == (p.qom('tx-payload-bytes'), p.qom('rx-payload-bytes'))
        p.transfer(b'\xa6')
        check('unsupported-opcode-length-and-format-never-complete')

        address, sentinel = 0x80010000, bytes(range(64))
        p.r.qt(f'write {address:#x} {len(sentinel):#x} 0x{sentinel.hex()}')
        p.write(DMA_MODE, 1)
        for base in (0xc30, 0xd30):
            p.write(base, address); p.write(base + 4, 0); p.write(base + 8, 0)
        p.start(3, 8)
        assert p.read(M_STATUS) & FAILURE and not p.read(M_STATUS) & DONE
        p.write(0xc3c, 8); p.write(0xd3c, 8)
        assert p.read(DMA_TX_STATUS) & 4 and p.read(DMA_RX_STATUS) & 4
        assert not p.read(DMA_TX_STATUS) & 1 and not p.read(DMA_RX_STATUS) & 1
        assert p.qom('dma-read-bytes') == p.qom('dma-write-bytes') == 0
        assert bytes.fromhex(p.r.qt(f'read {address:#x} {len(sentinel):#x}')[0][2:]) == sentinel
        p.write(TX_WM, 0); p.fifo_mode(); p.transfer(b'\x52')
        check('unsupported-dma-reports-error-without-memory-access-or-done')

        rejected = p.qom('rejected-accesses'); fw = p.read(FW)
        p.write(FW, 0xffffffff); p.read(0x100); p.write(0x100, 0x12345678)
        assert p.qom('rejected-accesses') >= rejected + 3 and p.read(FW) == fw
        stable = p.read(0x268)
        p.write(0x268, 0, width='b')
        assert p.read(0x268) == stable
        p.transfer(b'\xb7')
        check('read-only-holes-and-bad-width-do-not-change-valid-state')

        p.start(1, 3)
        votes = p.gcc_read(VOTE)
        p.gcc_write(VOTE, votes & ~CORE_BIT)
        assert p.qom('se-clock-period') == 0
        assert not p.qom('command-active'); p.irq(False)
        p.gcc_write(VOTE, votes)
        status = p.read(M_STATUS)
        assert status & (ABORT | FAILURE) == ABORT | FAILURE and not status & DONE
        p.write(TX_WM, 0); p.write(M_CLEAR, 0xffffffff)
        p.start(1, 2)
        p.gcc_write(BCR, 1)
        assert not p.qom('command-active') and not p.qom('cs-asserted'); p.irq(False)
        for instance in (15, 16, 19):
            assert p.r.qom(instance, 'reset-held') is True
        for instance in (9, 11, 13):
            assert p.r.qom(instance, 'reset-held') is False
        p.gcc_write(BCR, 0)
        for instance in (15, 16, 19):
            assert p.r.qom(instance, 'reset-held') is False
        assert p.read(M_STATUS) == 0 and p.read(TX_LEN) == 0
        p.initialize(); p.transfer(b'\xc8')
        p.gcc_write(WRONG_BCR, 1)
        assert not p.qom('reset-held') and p.qom('engine-available')
        p.transfer(b'\xf1')
        p.gcc_write(WRONG_BCR, 0)
        check('clock-removal-aborts-and-shared-block-reset-clears-state')

        migrations = []
        for mode in ('active-transfer', 'fragment-held-cs'):
            if mode == 'active-transfer': p.start(1, 3)
            else: p.transfer(b'\x42', fragment=True)
            p.r.monitor('stop')
            path = out / (mode + '.mig')
            p.r.monitor('migrate', file_channels(path))
            failed = wait_migration(p.r, 'failed')
            p.cancel()
            p.transfer(b'\xd9')
            migrations.append({'mode': mode, 'query_migrate': failed})
        check('active-and-held-chipselect-migration-rejected', migrations)
        p.write(0x230, 4); p.write(0x224, 1); p.write(0x250, 2)
        p.start(1, 1)
        p.write(TX_FIFO, 0x66); p.write(TX_WM, 0); p.write(M_CLEAR, TX_WATERMARK)
        assert p.read(M_STATUS) == DONE
        p.irq(True)
        p.r.monitor('stop')
        path = out / 'idle.mig'
        p.r.monitor('migrate', file_channels(path))
        completed = wait_migration(p.r, 'completed')
        report['migration'] = {'path': str(path), 'sha256': sha(path), 'query_migrate': completed}
        report['transfers'] = p.transfers
        close()
        p = start('idle-target', incoming=True)
        p.r.monitor('migrate-incoming', file_channels(path))
        loaded = wait_migration(p.r, 'completed')
        p.r.start_qtest(); cleanup['idle-target'] = 1
        assert (p.read(0x230), p.read(0x224), p.read(0x250)) == (4, 1, 2)
        assert p.read(M_STATUS) == DONE
        p.irq(True)
        p.write(M_CLEAR, DONE); p.irq(False)
        assert p.transfer(b'\x07\x28\x49', receive=3, loopback=True) == b'\x07\x28\x49'
        check('idle-migration-restores-registers-clocks-pending-irq-and-working-transfers', loaded)
        close()
        report['cleanup'] = verify_i2c_cleanup(out, cleanup)
        assert len(report['cleanup']) == 4
        report['binary_unchanged'] = sha(args.qemu) == report['qemu_sha256']
        assert report['binary_unchanged']
        assert len(checks) == 13
        report['passed'] = True
    except BaseException:
        report['error'] = traceback.format_exc()
        raise
    finally:
        close()
        put_json(out / 'result.json', report)
    return 0


if __name__ == '__main__':
    sys.exit(main())
