#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Registers that Linux 7.3 reads and the board only answers on request.

The values are derived from the drivers and the device tree. None was
measured on the tablet.
"""
import argparse
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest

QEMU = None
MACHINE = ('tb371fc,ufs-enabled=off,rpmh-profile=reference,'
           'mm8013-reference=on,geni-i2c-enabled=on')
OPTIONS = ('qcom-pdc.reference-irq-param=on',
           'qcom-sm8250-rpmh.reference-vote-read=on',
           'qcom-sm8250-geni-i2c.nack-length-reference=on',
           'mm8013-reference.raw-samples=00=0101',
           'qcom-sm8250-gpucc.lucid-status-reference=on')
PDC_IRQ_PARAM = 0x0b22100c
NACK_LENGTH = 0x0098c910            # M_GP_LENGTH of SE3
QUP_CLOCK_VOTES = 0x00152008        # wrapper 0 AHB clocks and SE3
TCS = 0x18220000 + 0xd00            # DRV2, TCS0
GPU_PLL = 0x03d90100                # its STATUS is at +0x30
PCAL_DONE = 1 << 27
LDOA12_ENABLE = 0x4e1a4


class Board:
    def __init__(self, options=(), incoming=None, same=False):
        self.dir = tempfile.TemporaryDirectory()
        base = Path(self.dir.name)
        self.log = base / 'log'
        self.peers = []
        command = [QEMU, '-machine', MACHINE, '-accel', 'qtest', '-S',
                   '-m', '128M', '-display', 'none', '-monitor', 'none',
                   '-serial', 'null', '-serial', 'null',
                   '-d', 'unimp,guest_errors', '-D', str(self.log),
                   '-qmp', f'unix:{base}/m,server=on,wait=off',
                   '-qtest', f'unix:{base}/t,server=on,wait=off',
                   '-qtest-log', '/dev/null',
                   '-global', 'qcom-pdc.reference-version=0x20000',
                   '-global', 'qcom-sm8250-gpucc.enabled-reference=on']
        for option in options:
            command += ['-global', option]
        if incoming:
            command += ['-incoming', f'file:{incoming}']
        self.process = subprocess.Popen(command, stderr=subprocess.PIPE,
                                        text=True)
        if incoming and not same:
            return
        self.qmp = self.connect(base / 'm')
        self.qmp.readline()
        self.monitor('qmp_capabilities')
        self.monitor('cont')  # timers only run in a running machine
        self.qtest = self.connect(base / 't')
        if incoming:
            return
        votes = self.qt(f'readl {QUP_CLOCK_VOTES:#x}')
        self.qt(f'writel {QUP_CLOCK_VOTES:#x} {votes | 0x20c0:#x}')

    def connect(self, path):
        for _ in range(200):
            try:
                peer = socket.socket(socket.AF_UNIX)
                peer.settimeout(20)
                peer.connect(str(path))
                stream = peer.makefile('rw')
                self.peers += [stream, peer]
                return stream
            except OSError:
                peer.close()
                time.sleep(0.05)
        raise RuntimeError('QEMU did not start')

    def monitor(self, command, **arguments):
        self.qmp.write(json.dumps({'execute': command,
                                   'arguments': arguments}) + '\n')
        self.qmp.flush()
        while True:
            reply = json.loads(self.qmp.readline())
            if 'return' in reply:
                return reply['return']
            if 'error' in reply:
                raise AssertionError(reply)

    def qt(self, command):
        self.qtest.write(command + '\n')
        self.qtest.flush()
        while True:
            fields = self.qtest.readline().split()
            if fields and fields[0] != 'IRQ':
                assert fields[0] == 'OK', fields
                return int(fields[1], 0) if len(fields) > 1 else None

    def rpmh(self, message, address, data=0):
        for offset, value in ((0x14, 0), (0x30, message), (0x34, address),
                              (0x38, data), (0x1c, 1), (0x14, 0x10000),
                              (0x14, 0x1010000)):
            self.qt(f'writel {TCS + offset:#x} {value:#x}')
        self.qt('clock_step 1000')
        done = self.qt(f'readl {TCS + 4:#x}') & 1
        response = self.qt(f'readl {TCS + 0x40:#x}')
        self.qt(f'writel {TCS + 0x14:#x} 0')
        self.qt(f'writel {TCS + 8:#x} 1')
        return done, response

    def start_gpu_pll(self):
        # The configuration in Linux gpucc-sm8250.c, then RUN and RESET_N.
        for offset, value in ((0x04, 0x1a), (0x08, 0x44), (0x40, 0xaaa),
                              (0x18, 0x20485699), (0x1c, 0x2261),
                              (0x20, 0x029a699c), (0x10, 0x805),
                              (0x38, 1), (0x00, 4)):
            self.qt(f'writel {GPU_PLL + offset:#x} {value:#x}')
        self.qt('clock_step 5000')

    def close(self):
        for peer in self.peers:
            peer.close()
        self.process.kill()
        self.process.communicate()
        self.dir.cleanup()


class Linux73Reads(unittest.TestCase):
    def test_default_still_refuses(self):
        board = Board()
        self.addCleanup(board.close)
        self.assertEqual(board.rpmh(0x10108, LDOA12_ENABLE, 1)[0], 1)
        self.assertEqual(board.rpmh(0x108, LDOA12_ENABLE)[0], 0)
        board.qt(f'readl {PDC_IRQ_PARAM:#x}')
        board.qt(f'readl {NACK_LENGTH:#x}')
        board.start_gpu_pll()
        board.qt(f'readl {GPU_PLL + 0x30:#x}')
        log = board.log.read_text()
        self.assertIn('unmodeled read at 0x130', log)
        self.assertIn('no completion', log)
        self.assertIn('unsupported read offset 0x100c', log)
        self.assertIn('offset=0x910 size=4 reason=unknown-register', log)

    def test_options_answer_and_migrate_only_to_the_same_options(self):
        board = Board(OPTIONS)
        self.addCleanup(board.close)
        self.assertEqual(board.rpmh(0x108, LDOA12_ENABLE), (1, 0))
        self.assertEqual(board.rpmh(0x10108, LDOA12_ENABLE, 1)[0], 1)
        self.assertEqual(board.rpmh(0x108, LDOA12_ENABLE), (1, 1))
        self.assertEqual(board.qt(f'readl {PDC_IRQ_PARAM:#x}'), 138)
        self.assertEqual(board.qt(f'readl {NACK_LENGTH:#x}'), 0)
        self.assertEqual(board.qt(f'readl {GPU_PLL + 0x30:#x}'), 0)
        board.start_gpu_pll()
        self.assertEqual(board.qt(f'readl {GPU_PLL + 0x30:#x}'), PCAL_DONE)
        self.assertNotIn('offset=0x910', board.log.read_text())

        stream = Path(board.dir.name) / 'stream'
        board.monitor('migrate', uri=f'file:{stream}')
        for _ in range(200):
            status = board.monitor('query-migrate')['status']
            if status in ('completed', 'failed'):
                break
            time.sleep(0.05)
        self.assertEqual(status, 'completed')
        same = Board(OPTIONS, stream, same=True)
        self.addCleanup(same.close)
        self.assertEqual(same.rpmh(0x108, LDOA12_ENABLE), (1, 1))
        self.assertEqual(same.qt(f'readl {GPU_PLL + 0x30:#x}'), PCAL_DONE)
        for missing in OPTIONS:
            with self.subTest(missing=missing):
                target = Board([o for o in OPTIONS if o != missing], stream)
                self.addCleanup(target.close)
                _, error = target.process.communicate(timeout=60)
                self.assertNotEqual(target.process.returncode, 0)
                name = missing.split('.')[1].split('=')[0]
                self.assertIn(name, error)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', required=True)
    args, rest = parser.parse_known_args()
    QEMU = args.qemu
    unittest.main(argv=[sys.argv[0], *rest])
