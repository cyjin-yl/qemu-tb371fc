#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""SCM memory assignment: a real guest loses pages, touches them and aborts.

Usage: python3 test_scm_mem_assign.py --qemu .../qemu-system-aarch64 --out DIR
"""
import argparse
import json
from pathlib import Path
import socket
import struct
import subprocess
import sys
import time
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'scripts'))
from model_only import validate_command  # noqa: E402

RESULT = 0x80200000
HEAP = 0x84000000
PATTERN = 0x1122334455667788
NOT_SUPPORTED = 2**64 - 1       # PSCI/SMCCC -1: nobody answers the call
EINVAL_ARG = 2**64 - 2
QEMU = OUT = None


def build(mode):
    elf = OUT / f'probe{mode}.elf'
    subprocess.run([
        'aarch64-linux-gnu-gcc', '-O2', '-march=armv8-a', '-mgeneral-regs-only',
        '-mstrict-align', '-ffreestanding', '-fno-stack-protector', '-fno-pic',
        '-no-pie', '-nostdlib', '-static', '-Wall', '-Wextra', '-Werror',
        f'-DMODE={mode}', '-Wl,--build-id=none', '-Wl,-Ttext=0x80080000',
        str(HERE / 'scm_mem_assign/start.S'), str(HERE / 'scm_mem_assign/probe.c'),
        '-o', str(elf)], check=True)
    return elf


class Guest:
    def __init__(self, name, elf, *, reference=True, incoming=False,
                 options=''):
        self.dump = OUT / f'{name}.bin'
        self.log = OUT / f'{name}.log'
        path = OUT / f'{name}.sock'
        command = [
            str(QEMU), '-machine', 'tb371fc,ufs-enabled=off' +
            (',scm-mem-assign-reference=on' if reference else '') + options,
            '-accel', 'tcg', '-m', '128M', '-smp', '8', '-display', 'none',
            '-monitor', 'none', '-serial', 'none', '-no-shutdown',
            '-qmp', f'unix:{path},server=on,wait=off',
            '-d', 'guest_errors', '-D', str(self.log), '-kernel', str(elf)]
        if incoming:
            command += ['-incoming', 'defer']
        validate_command(command)
        self.process = subprocess.Popen(command)
        self.peer = socket.socket(socket.AF_UNIX)
        self.peer.settimeout(30)
        for _ in range(200):
            try:
                self.peer.connect(str(path))
                break
            except OSError:
                time.sleep(0.05)
        self.lines = self.peer.makefile('r')
        self.lines.readline()
        self.qmp('qmp_capabilities')

    def __enter__(self):
        return self

    def __exit__(self, *unused):
        self.process.kill()
        self.process.wait()
        self.lines.close()
        self.peer.close()

    def qmp(self, command, **arguments):
        self.peer.sendall(json.dumps(
            {'execute': command, 'arguments': arguments}).encode())
        while True:
            reply = json.loads(self.lines.readline())
            if 'error' in reply:
                raise AssertionError(reply['error'])
            if 'return' in reply:
                return reply['return']

    def wait(self, command, field, value):
        end = time.monotonic() + 30
        while self.qmp(command).get(field) != value:
            if time.monotonic() > end:
                raise AssertionError(f'{command}: {field} never became {value}')
            time.sleep(0.05)

    def results(self):
        self.qmp('pmemsave', val=RESULT, size=44 * 8, filename=str(self.dump))
        return struct.unpack('<44Q', self.dump.read_bytes())

    def finished(self):
        self.wait('query-status', 'status', 'shutdown')
        r = self.results()
        assert r[0] == 0x600d, 'the guest stopped before the end of the probe'
        return r


class ScmMemAssign(unittest.TestCase):
    def aborted(self, esr, far, address, write):
        """A synchronous external abort (DFSC 0x10) taken at the same EL."""
        self.assertEqual((esr >> 26, esr & 0x3f), (0x25, 0x10), hex(esr))
        self.assertEqual(bool(esr & 0x40), write)
        self.assertEqual(far, address)

    def test_lost_pages_abort_until_returned(self):
        with Guest('main', build(0)) as guest:
            r = guest.finished()
        self.assertEqual(r[1:4], (0, 1, 0))         # available; assigned
        self.assertEqual(r[32:35], (0, 0, PATTERN))  # CPU1 before
        self.aborted(r[36], r[37], HEAP + 0x5000, False)    # CPU1 after
        self.aborted(r[4], r[5], HEAP, False)
        self.aborted(r[7], r[8], HEAP + 0x7ffff8, True)
        self.aborted(r[9], r[10], HEAP + 0x1000, True)      # dc zva
        self.assertEqual(r[11] >> 26, 0x25)                 # ldaddal
        self.assertEqual(r[12], HEAP + 0x2000)
        self.assertEqual(r[13:16], (0, 0, PATTERN))  # page below
        self.assertEqual(r[16:19], (0, 0, PATTERN))  # page above
        self.assertEqual(r[19], EINVAL_ARG)         # given away twice
        self.assertEqual(r[20:24], (0, 0, 0, PATTERN))      # taken back
        self.aborted(r[24], r[25], HEAP + 0x1000, False)    # still lost
        self.assertEqual(r[27:31], (0, 0, 0, PATTERN))      # read-only share
        self.aborted(r[40], r[41], HEAP, True)
        log = guest.log.read_text()
        self.assertIn('scm-mem-assign: CPU1 read of 8 bytes at 0x84005000 '
                      'denied: 0x84000000+0x800000 was assigned to VMID mask '
                      '0x2000400000 (HLOS is not an owner)', log)
        self.assertIn('is not the current owner', log)

    def test_default_board_has_no_such_service(self):
        with Guest('off', build(0), reference=False) as guest:
            r = guest.finished()
        self.assertEqual((r[1], r[3]), (NOT_SUPPORTED, NOT_SUPPORTED))
        self.assertEqual(r[4:7], (0, 0, PATTERN))
        self.assertNotIn('scm-mem-assign', guest.log.read_text())

    def test_reset_returns_the_pages(self):
        with Guest('reset', build(1)) as guest:
            r = guest.finished()
        self.assertEqual(r[1:3], (0, 0))
        self.aborted(r[4], r[5], HEAP, False)       # first boot
        self.assertEqual(r[8:11], (0, 0, PATTERN))  # second boot

    def test_migration_keeps_the_owners(self):
        elf = build(2)
        uri = f'file:{OUT / "state"}'
        with Guest('source', elf) as guest:
            while guest.results()[0] != 1:
                time.sleep(0.02)
            guest.qmp('stop')
            self.assertEqual(guest.results()[4], 0)     # not touched yet
            guest.qmp('migrate', uri=uri)
            guest.wait('query-migrate', 'status', 'completed')
        with Guest('target', elf, incoming=True) as guest:
            guest.qmp('migrate-incoming', uri=uri)
            guest.wait('query-migrate', 'status', 'completed')
            guest.qmp('cont')
            r = guest.finished()
        self.aborted(r[4], r[5], HEAP, False)
        self.assertEqual(r[2], 0)
        self.assertEqual(r[8:11], (0, 0, PATTERN))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    options, rest = parser.parse_known_args()
    QEMU = options.qemu.resolve(strict=True)
    OUT = options.out.resolve()
    OUT.mkdir(parents=True, exist_ok=False)
    unittest.main(argv=[sys.argv[0], '-v', *rest])
