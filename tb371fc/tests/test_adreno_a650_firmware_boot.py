#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Start an unmodified A650 SQE firmware and run Linux's first packets.

Requires an AArch64 cross assembler and an externally supplied original SQE
firmware file; no GPU firmware is included in this repository. Unlike the
diagnostic tests, nothing in the firmware is replaced: CP_SQE_INSTR_BASE
points at the image without its first dword, as KGSL and Linux load it.

The board has no authenticated zap shader, so the startup's SETSECURE is
answered "not performed", as on the tablet before its zap load. The ring then
carries what Linux's a6xx_cp_init sends (CP_ME_INIT) and one CP_MEM_WRITE.
The write must land through the GPU SMMU; with a read-only output PTE it must
fault without changing memory. Passing this test is not evidence of a secure
switch, a zap shader, rendering or the physical GPU.
"""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys
import time
import traceback
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ufs_scm_reference import prepare
from test_eud_reference import EudRig

MARKER = 0x5a17c0de


def run_case(qemu, sqe, out, readonly):
    out.mkdir(parents=True, exist_ok=False)
    result = {'passed': False, 'checks': [], 'readonly': readonly,
              'scope': 'unmodified SQE startup, CP_ME_INIT and CP_MEM_WRITE'}
    r = None
    G, S, T, P = (0x03d00000, 0x03da0000, 0x81000000, 0x82000000)
    CODEVA, RINGVA, SHADOWVA, OUTVA = (0x1000, 0x10000, 0x20000, 0x21000)

    def check(name, ok, detail=None):
        result['checks'].append({'name': name, 'passed': bool(ok), 'detail': detail})
        assert ok, (name, detail)

    def q64(a, v):
        r.write(a, struct.pack('<Q', v))

    def parity(v):
        return v.bit_count() & 1 ^ 1

    def pkt7(op, n):
        return 0x70000000 | op << 0x10 | parity(op) << 23 | n | parity(n) << 15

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
        pages = (list(range(CODEVA, CODEVA + 0x8000, 0x1000)) +
                 list(range(RINGVA, RINGVA + 0x8000, 0x1000)) + [SHADOWVA, OUTVA])
        for va in pages:
            perms = 0x7c3 if readonly and va == OUTVA else 0x743
            q64(T + 0x2000 + (va >> 12) * 8, P + va | perms)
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
        fwdata = sqe.read_bytes()
        result['sqe_sha256'] = hashlib.sha256(fwdata).hexdigest()
        check('SQE-file-format', len(fwdata) > 0x20 and len(fwdata) % 4 == 0 and
              len(fwdata) - 4 <= 0x8000)
        result['sqe_version'] = hex(struct.unpack_from('<I', fwdata, 4)[0])
        r.write(P + CODEVA, fwdata[4:])
        r.write(P + RINGVA, bytes(0x8000))
        r.write(P + SHADOWVA, bytes(0x1000))
        r.write(P + OUTVA, bytes([0xa5]) * 0x1000)
        # a6xx_cp_init in Linux: CP_ME_INIT with eight dwords. Then one
        # CP_MEM_WRITE of a marker 8 bytes into the output page.
        packet = [pkt7(0x48, 8), 0x2f, 0x3, 0x20000000, 0, 0, 0, 0, 0,
                  pkt7(0x3d, 3), OUTVA + 8, 0, MARKER]
        r.write(P + RINGVA, struct.pack('<%dI' % len(packet), *packet))
        regw(0x800, RINGVA)
        regw(0x801, 0)
        regw(0x802, 0x20c)
        regw(0x804, SHADOWVA)
        regw(0x805, 0)
        regw(0x844, 0x6e)
        regw(0x830, CODEVA)
        regw(0x831, 0)
        regw(0x38, 1 << 9)
        regw(0x807, len(packet))
        regw(0x808, 1)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            r.step(1000000)
            if regr(0x806) == len(packet) or regr(0x823):
                break
        else:
            raise TimeoutError('the CP did not consume the ring')
        r.step(1000000)
        actual = r.read(P + OUTVA, 0x10)
        result['firmware_steps'] = prop('firmware-steps')
        result['firmware_pc'] = hex(prop('firmware-pc'))
        if readonly:
            check('SMMU-denies-CP_MEM_WRITE', bool(regr(0x823) & 1 << 5), hex(regr(0x823)))
            check('denied-write-preserves-memory', actual == bytes([0xa5]) * 0x10, actual.hex())
        else:
            check('startup-and-CP_ME_INIT-complete-without-fault', regr(0x823) == 0, hex(regr(0x823)))
            check('CP_MEM_WRITE-writes-only-its-dword', actual == bytes([0xa5]) * 8 +
                  struct.pack('<I', MARKER) + bytes([0xa5]) * 4, actual.hex())
            check('CP-consumed-ring-and-returned-to-WAITIN', regr(0x806) == len(packet) and
                  r.r(P + SHADOWVA) == len(packet) and regr(0x210) == 0,
                  {'rptr': regr(0x806), 'shadow': r.r(P + SHADOWVA), 'status': hex(regr(0x210))})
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
    parser.add_argument('--sqe', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--mode', choices=('both', 'readwrite', 'readonly'), default='both')
    args = parser.parse_args()
    args.qemu = args.qemu.resolve(strict=True)
    args.sqe = args.sqe.resolve(strict=True)
    args.out.mkdir(parents=True, exist_ok=False)
    modes = ('readwrite', 'readonly') if args.mode == 'both' else (args.mode,)
    for mode in modes:
        if not run_case(args.qemu, args.sqe, args.out / mode, mode == 'readonly'):
            return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
