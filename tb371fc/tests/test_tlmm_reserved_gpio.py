#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Reserved TLMM GPIO 28-31: a real guest touches them and aborts.

Usage: python3 test_tlmm_reserved_gpio.py --qemu .../qemu-system-aarch64 --out DIR
"""
import argparse
from pathlib import Path
import struct
import subprocess
import sys
import unittest

import test_scm_mem_assign as scm

OPTION = ',tlmm-reserved-gpio-reference=on'
# In the order of tlmm_reserved_gpio/probe.c.
PROBED = ((27, 0x0f51b000), (28, 0x0f91c000), (29, 0x0f91d000),
          (30, 0x0f91e000), (31, 0x0f91f000), (32, 0x0f520000),
          (28, 0x0f91c004), (28, 0x0f91c008), (28, 0x0f91c00c),
          (31, 0x0f91f00c))


def build():
    elf = scm.OUT / 'probe.elf'
    subprocess.run([
        'aarch64-linux-gnu-gcc', '-O2', '-march=armv8-a', '-mgeneral-regs-only',
        '-mstrict-align', '-ffreestanding', '-fno-stack-protector', '-fno-pic',
        '-no-pie', '-nostdlib', '-static', '-Wall', '-Wextra', '-Werror',
        '-Wl,--build-id=none', '-Wl,-Ttext=0x80080000',
        str(scm.HERE / 'scm_mem_assign/start.S'),
        str(scm.HERE / 'tlmm_reserved_gpio/probe.c'), '-o', str(elf)],
        check=True)
    return elf


class Guest(scm.Guest):
    def finished(self):
        """The probe stores more words than the SCM one."""
        self.wait('query-status', 'status', 'shutdown')
        self.qmp('pmemsave', val=scm.RESULT, size=61 * 8,
                 filename=str(self.dump))
        r = struct.unpack('<61Q', self.dump.read_bytes())
        assert r[0] == 0x600d, 'the guest stopped before the end of the probe'
        return r


class ReservedGpio(unittest.TestCase):
    def accesses(self, guest):
        """Yield (pin, address, is_write, esr, far) for every access."""
        r = guest.finished()
        for i, (pin, address) in enumerate(PROBED):
            for write in (0, 1):
                esr, far = r[1 + 6 * i + 3 * write:][:2]
                yield pin, address, write, esr, far

    def test_only_reserved_pins_abort_and_the_option_must_match(self):
        elf = build()
        state = scm.OUT / 'state'
        with Guest('on', elf, reference=False, options=OPTION) as guest:
            for pin, address, write, esr, far in self.accesses(guest):
                with self.subTest(pin=pin, address=hex(address), write=write):
                    if 28 <= pin <= 31:
                        # Synchronous external abort at the same EL.
                        self.assertEqual((esr >> 26, esr & 0x3f), (0x25, 0x10))
                        self.assertEqual(bool(esr & 0x40), bool(write))
                        self.assertEqual(far, address)
                    else:
                        self.assertEqual((esr, far), (0, 0))
            guest.qmp('migrate', uri=f'file:{state}')
            guest.wait('query-migrate', 'status', 'completed')
        log = guest.log.read_text()
        self.assertEqual(log.count('of reserved GPIO'), 16)
        self.assertIn('non-secure read of reserved GPIO 28 at offset 0x91c000 '
                      'denied', log)
        # A board without the option refuses that state.
        with Guest('target', elf, reference=False, incoming=True) as guest:
            guest.qmp('migrate-incoming', uri=f'file:{state}')
            self.assertNotEqual(guest.process.wait(30), 0)

    def test_default_board_treats_them_as_normal_pins(self):
        with Guest('off', build(), reference=False) as guest:
            for *_, esr, far in self.accesses(guest):
                self.assertEqual((esr, far), (0, 0))
        self.assertNotIn('reserved GPIO', guest.log.read_text())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    options, rest = parser.parse_known_args()
    scm.QEMU = options.qemu.resolve(strict=True)
    scm.OUT = options.out.resolve()
    scm.OUT.mkdir(parents=True, exist_ok=False)
    unittest.main(argv=[sys.argv[0], '-v', *rest])
