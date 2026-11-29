#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the real SPSS GLINK MMIO registers without a remote SP peer."""
import argparse
import json
from pathlib import Path
import tempfile

from test_gcc_sm8250 import GccRig

ADDR, SIZE, TX = 0x01885008, 0x01885010, 0x0188501c


class GlinkRig(GccRig):
    def command(self, line):
        if line.startswith('irq_intercept_out '):
            return []
        return super().command(line)

    def read(self, address, width='l'):
        return int(self.command(f'read{width} {address:#x}')[0], 0)

    def write(self, address, value, width='l'):
        self.command(f'write{width} {address:#x} {value:#x}')

    def pending(self):
        return self.monitor('qom-get', {'path': '/machine/spss-glink',
                                       'property': 'tx-pending'})

    def state(self):
        return self.read(ADDR, 'q'), self.read(SIZE), self.pending()


def check(condition, detail):
    if not condition:
        raise AssertionError(detail)


def exercise(r):
    checks = []
    check(r.state() == (0, 0, 0), 'nonzero reset state')
    # Exact store widths and values from stock Android native-full030.
    r.write(ADDR, 0x80903468, 'q')
    r.write(SIZE, 0x1018)
    check(r.state() == (0x80903468, 0x1018, 0), 'stock descriptor changed')
    checks.append('stock_64bit_address_and_32bit_length')

    # Exercise upper bits: a 32-bit implementation must not pass this check.
    r.write(ADDR, 0xfedcba9876543210, 'q')
    r.write(SIZE, 0xa5a51018)
    check(r.state() == (0xfedcba9876543210, 0xa5a51018, 0),
          'descriptor upper bits truncated or registers aliased')
    checks.append('full_width_storage_and_independent_registers')

    before = r.state()
    for width in ('b', 'w', 'l'):
        r.write(ADDR, 0, width)
    r.write(SIZE, 0, 'b')
    r.write(SIZE, 0, 'w')
    check(r.state() == before, 'invalid width modified descriptor')
    checks.append('invalid_widths_do_not_modify_descriptor')

    # Enable both inbound QSEE banks; APSS TX must not become SP RX.
    for bank in (0x01886000, 0x01888000):
        r.write(bank + 0x1c, 0)
    r.write(TX, 1)
    r.write(TX, 8)
    r.write(TX, 0)
    r.step(1_000_000)
    check(r.pending() == 9, 'outbound notifications not retained')
    check(all(r.read(bank) == 0 for bank in (0x01886000, 0x01888000)),
          'outbound notification fabricated a QSEE response')
    check(r.state()[:2] == before[:2], 'doorbell changed descriptor')
    checks.append('outbound_bits_retained_without_peer_response')

    r.monitor('system_reset')
    r.wait_for(lambda: r.state() == (0, 0, 0), 'SPSS GLINK reset')
    checks.append('reset_clears_descriptor_and_outbound_state')
    return checks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', required=True)
    parser.add_argument('--work-dir', type=Path)
    args = parser.parse_args()
    args.machine = 'tb371fc,ufs-enabled=off,spcom-reference=on'
    args.qom_path = '/machine/spss-glink'
    args.qemu = str(Path(args.qemu).resolve())
    directory = args.work_dir or Path(tempfile.mkdtemp(prefix='spss-glink-'))
    directory.mkdir(parents=True, exist_ok=True)
    rig = GlinkRig(args, directory)
    try:
        checks = exercise(rig)
    finally:
        rig.close()
    result = {'passed': True, 'qemu': args.qemu, 'checks': checks,
              'scope': 'Actual QTest MMIO, no SP firmware or GLINK peer'}
    with (directory / 'result.json').open('x') as stream:
        json.dump(result, stream, indent=2)
        stream.write('\n')
    print(json.dumps(result))


if __name__ == '__main__':
    main()
