#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Host writes of the driver's A650 hw_init that the model only stores.

Linux's a6xx_hw_init and the UniXNU driver write clock gating, address mode,
secure range, GBIF QoS and halt release before they start the SQE. The model
has no effect for them: this test shows only that each value is kept, that a
halt request is refused because no acknowledge is modelled, and that the
unnamed registers beside them are still refused. It says nothing about the
physical GPU.
"""
import argparse
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ufs_scm_reference import prepare
from test_eud_reference import EudRig

GPU = 0x03d00000
CLOCKS = ([*range(0xb0, 0xf9, 4), 0x100, *range(0x104, 0x10c), *range(0x10f, 0x11e),
           0x120, 0x121, 0x122, 0x533, 0xae])
ADDRESS_MODE = [0x8601, 0x8e05, 0x9e01, 0xbe05, 0xa601, 0x9601, 0xe00, 0xae01, 0xb601, 0xf810]
OTHER = [0x11, *range(0x3c03, 0x3c07), *range(0xf800, 0xf804)]
HALTS = [0x16, 0x3c45]
READS = [0xe12, 0x534]
UNNAMED = [0xaf, 0xb1, 0xfc, 0x10c, 0x11e, 0x3c02, 0x3c07, 0xf804]


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--qemu', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True)
    payload, _ = prepare(args.out)
    (args.out / 'vm').mkdir()
    rig = EudRig(args.qemu.resolve(strict=True), args.out / 'vm', payload, enabled=False)
    read = lambda reg: rig.r(GPU + 4 * reg)
    write = lambda reg, value: rig.w(GPU + 4 * reg, value)

    def refused(kind):
        return rig.monitor('qom-get', {'path': '/machine/adreno-a650', 'property': f'unknown-{kind}'})
    checks = {}
    try:
        stored = CLOCKS + ADDRESS_MODE + OTHER
        for reg in stored:
            write(reg, 0x5a000000 | reg)
        checks['each value is kept'] = all(read(reg) == 0x5a000000 | reg for reg in stored)
        for reg in HALTS:
            write(reg, 0)
        checks['halt release reads 0'] = all(read(reg) == 0 for reg in HALTS)
        for reg in READS:
            read(reg)
        checks['nothing refused'] = (refused('writes'), refused('reads')) == (0, 0)
        for reg in HALTS:
            write(reg, 1)
        checks['halt request refused'] = refused('writes') == 2 and all(read(reg) == 0 for reg in HALTS)
        for reg in UNNAMED + READS:
            write(reg, 1)
        checks['other registers refused'] = refused('writes') == 2 + len(UNNAMED) + len(READS)
    finally:
        rig.close()
    result = {'passed': all(checks.values()) and len(checks) == 5, 'checks': checks, 'stored': len(stored)}
    (args.out / 'result.json').write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps(result, indent=2))
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    sys.exit(main())
