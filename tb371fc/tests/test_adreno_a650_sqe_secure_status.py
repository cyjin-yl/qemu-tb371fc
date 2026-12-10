#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""SETSECURE without a zap shader, and the direction of CP_CP2GMU_STATUS.

Firmware-free: an authored AFUC program runs on the device's SQE model. It
issues SETSECURE for mode 2, as the original startup does at PC 0x34. The
board has no authenticated zap shader, so the switch must be answered "not
performed": no fault, and the next two instructions are not skipped. The
first of them writes CP_CP2GMU_STATUS through the SQE register queue, so the
host sees that value only if the switch was not performed (a successful
switch skips it; a fault stops before it).

CP_CP2GMU_STATUS is written by the microcode and read by the host and GMU.
A host MMIO write must be rejected and counted, leaving the SQE's value.
Passing this test is not evidence of a secure switch, a zap shader or the
physical GPU.
"""
import argparse
import json
from pathlib import Path
import struct
import sys
import time
import traceback
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ufs_scm_reference import prepare
from test_eud_reference import EudRig

STATUS = 0x5a
CP_CP2GMU_STATUS = 0x812

# Encodings follow the A650 forms the model decodes (Mesa afuc): op 59 is
# SETSECURE, op 54 WAITIN, "mov" is "or $dst, $00, imm".
PROGRAM = (
    0x016dc093,  # A650 version-bearing NOP
    0x88020002,  # mov $02, 0x2            ; secure mode 2
    0x881d0812,  # mov $addr, 0x812        ; CP_CP2GMU_STATUS
    0xec000000,  # setsecure               ; skips two if performed
    0x881f005a,  # mov $data, 0x5a         ; only if not performed
    0x88030001,  # mov $03, 0x1
    0xd8000000,  # waitin
    0x981f0806,  # mov $01, $data
)
# The SQE idles here whether or not SETSECURE skipped, so a wrong skip fails
# on the status check rather than as a timeout.
IDLE_PC = PROGRAM.index(0xd8000000) + 1


def run(qemu, out):
    out.mkdir(parents=True, exist_ok=False)
    result = {'passed': False, 'checks': [],
              'scope': 'authored AFUC SETSECURE and CP_CP2GMU_STATUS direction'}
    r = None
    G, S, T, P = (0x03d00000, 0x03da0000, 0x81000000, 0x82000000)
    CODEVA, RINGVA, SHADOWVA = (0x1000, 0x10000, 0x20000)

    def check(name, ok, detail=None):
        result['checks'].append({'name': name, 'passed': bool(ok), 'detail': detail})
        assert ok, (name, detail)

    def q64(a, v):
        r.write(a, struct.pack('<Q', v))

    def regw(n, v):
        r.w(G + n * 4, v)

    def regr(n):
        return r.r(G + n * 4)

    def prop(name):
        return r.monitor('qom-get', {'path': '/machine/adreno-a650', 'property': name})
    try:
        payload, _ = prepare(out)
        d = out / 'vm'
        d.mkdir()
        r = EudRig(qemu, d, payload, enabled=False)
        r.command('irq_intercept_out /machine/adreno-a650 sysbus-irq')
        v = r.smc([0x42000c1b, 4, 0xffff0002, 0xffffffff, 0xffffffff, 0xffffffff, 0, 0])
        check('actual-SMC-selects-CB2', v[0] == 0)
        r.write(T, bytes(0x3000))
        q64(T, T + 0x1000 | 3)
        q64(T + 0x1000, T + 0x2000 | 3)
        for va in [CODEVA, RINGVA, SHADOWVA]:
            q64(T + 0x2000 + (va >> 12) * 8, P + va | 0x743)
        cb = S + 0xa000
        r.w(S + 0x1008, 1 << 0x10)
        r.w(S + 0x1808, 1)
        r.w(cb + 0x10, 5 | 7 << 15)
        r.w(cb + 0x30, 25 | 1 << 8 | 1 << 10 | 3 << 12)
        q64(cb + 0x20, T)
        r.w(cb + 0x38, 0xff)
        r.w(cb, 1 | 2 | 1 << 5 | 1 << 6)
        r.w(S + 0x800, 0x80000000)
        r.w(S + 0xc00, 2)
        r.w(S, 0x200436)
        r.write(P + CODEVA, struct.pack('<%dI' % len(PROGRAM), *PROGRAM))
        r.write(P + RINGVA, bytes(0x1000))
        r.write(P + SHADOWVA, bytes(0x1000))
        check('reset-status-is-zero', regr(CP_CP2GMU_STATUS) == 0,
              hex(regr(CP_CP2GMU_STATUS)))
        regw(0x800, RINGVA)
        regw(0x801, 0)
        regw(0x802, 0x20c)
        regw(0x804, SHADOWVA)
        regw(0x805, 0)
        regw(0x844, 0x6e)
        regw(0x830, CODEVA)
        regw(0x831, 0)
        regw(0x38, 1 << 9)
        regw(0x807, 0)
        regw(0x808, 1)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            r.step(1000000)
            if prop('firmware-pc') == IDLE_PC or regr(0x823):
                break
        else:
            raise TimeoutError('the SQE did not reach WAITIN')
        r.step(1000000)
        result['firmware_steps'] = prop('firmware-steps')
        result['firmware_pc'] = hex(prop('firmware-pc'))
        check('SETSECURE-without-zap-does-not-fault', regr(0x823) == 0, hex(regr(0x823)))
        check('SETSECURE-not-performed-runs-next-instructions',
              regr(CP_CP2GMU_STATUS) == STATUS, hex(regr(CP_CP2GMU_STATUS)))
        before = prop('unknown-writes')
        regw(CP_CP2GMU_STATUS, 0x1)
        after = prop('unknown-writes')
        check('host-write-to-CP_CP2GMU_STATUS-rejected',
              regr(CP_CP2GMU_STATUS) == STATUS and after == before + 1,
              {'status': hex(regr(CP_CP2GMU_STATUS)), 'unknown_writes': [before, after]})
        check('no-invented-interrupt', not r.irq.get(0, False))
        result['passed'] = True
    except Exception:
        result['error'] = traceback.format_exc()
    finally:
        if r is not None:
            r.close()
        (out / 'result.json').write_text(json.dumps(result, indent=2) + '\n')
        print(json.dumps(result, indent=2))
    return result['passed']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    args.qemu = args.qemu.resolve(strict=True)
    args.out.mkdir(parents=True, exist_ok=False)
    return 0 if run(args.qemu, args.out / 'case') else 1


if __name__ == '__main__':
    sys.exit(main())
