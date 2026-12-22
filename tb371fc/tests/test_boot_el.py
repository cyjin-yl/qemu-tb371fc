#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""All CPUs enter at EL2 by default and at EL1 with boot-el=1."""
import argparse
from pathlib import Path
import subprocess
import tempfile
import unittest

ARGS = None


class BootEl(unittest.TestCase):
    def boot(self, el, option):
        with tempfile.TemporaryDirectory(prefix='boot-el-') as name:
            elf, image = Path(name) / 'probe', Path(name) / 'Image'
            subprocess.run([ARGS.cc, '-nostdlib', '-static', '-no-pie',
                            '-Wl,--build-id=none', '-Wl,-Ttext=0',
                            f'-DEXPECT_EL={el}', '-o', elf,
                            Path(__file__).with_name('boot-el.S')], check=True)
            subprocess.run([ARGS.objcopy, '-O', 'binary', elf, image],
                           check=True)
            return subprocess.run(
                [ARGS.qemu, '-M', 'tb371fc,ufs-enabled=off' + option,
                 '-accel', 'tcg', '-m', '128M', '-display', 'none',
                 '-monitor', 'none', '-serial', 'none', '-no-reboot',
                 '-semihosting-config', 'enable=on,target=native',
                 '-kernel', image], timeout=60).returncode

    def test_default_is_el2(self):
        self.assertEqual(self.boot(2, ''), 0)

    def test_boot_el1(self):
        self.assertEqual(self.boot(1, ',boot-el=1'), 0)
        self.assertEqual(self.boot(2, ',boot-el=1'), 1)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', required=True)
    parser.add_argument('--cc', default='aarch64-linux-gnu-gcc')
    parser.add_argument('--objcopy', default='aarch64-linux-gnu-objcopy')
    ARGS, rest = parser.parse_known_args()
    unittest.main(argv=[__file__, *rest])
