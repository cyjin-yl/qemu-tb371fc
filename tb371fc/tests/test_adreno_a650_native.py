#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise native A650 CP -> SP -> IR3 -> SMMU transactions.

Requires an AArch64 cross assembler and an externally supplied original SQE
firmware file; no GPU firmware is included in this repository. The diagnostic
bootstrap installs the firmware's own CP_EXEC_CS handler and retains the
original handler instructions. It deliberately bypasses the still unsupported
secure bootstrap, so passing this test is not evidence of full firmware boot,
Android graphics, or host GPU acceleration.

Native MOV.U32 instructions produce three distinct nonzero values; STG.S32
changes exactly twelve bytes of a guarded guest
page. Repeating with a read-only SMMU PTE must leave memory unchanged and report
a GPU fault without compute completion or an invented fence.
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

def run_case(qemu, sqe, out, readonly):
    out.mkdir(parents=True, exist_ok=False)
    result = {'passed': False, 'checks': [], 'readonly': readonly, 'scope': 'captured CP_EXEC_CS handler and native IR3 global store'}
    r = None
    G, S, T, P = (0x03d00000, 0x03da0000, 0x81000000, 0x82000000)
    CODEVA, RINGVA, SHADOWVA, OUTVA, SHADERVA = (0x1000, 0x10000, 0x20000, 0x21000, 0x30000)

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
        for va in [OUTVA] + list(range(CODEVA, CODEVA + 0x8000, 0x1000)) + list(range(RINGVA, RINGVA + 0x8000, 0x1000)) + [SHADOWVA, SHADERVA]:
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
        check('SQE-file-format', len(fwdata) > 0x20 and len(fwdata) % 4 == 0)
        fwbytes = fwdata[4:]
        fw = list(struct.unpack('<%dI' % (len(fwbytes) // 4), fwbytes))
        value = fw[1]
        off = ((value << 8 | value >> 24) & 0xffffffff) >> 6
        check('SQE-dispatch-table-bounds', off % 4 == 0 and off // 4 + 0x33 < len(fw))
        pc = fw[off // 4 + 0x33]
        check('firmware-CP_EXEC_CS-PC', 0 <= pc < len(fw), hex(pc))
        boot = [0x88020033, 0xa8020060, 0x88020000 | pc, 0xa8020061, 0xd8000000, 0x981f0806]
        fw[:len(boot)] = boot
        r.write(P + CODEVA, struct.pack('<%dI' % len(fw), *fw))
        r.write(P + RINGVA, bytes(0x8000))
        r.write(P + SHADOWVA, bytes(0x1000))
        r.write(P + OUTVA, bytes([0xa5]) * 0x1000)
        # Native encodings verified with Mesa 25.1.9 ir3-disasm for A650.
        # Address and all three stored scalars are explicitly produced by MOV.
        shader_words = [
            0x204cc00200021000,  # mov.u32u32 r0.z, 0x21000
            0x204cc00300000000,  # mov.u32u32 r0.w, 0
            0x204cc02111223344,  # mov.u32u32 r8.y, 0x11223344
            0x204cc02255667788,  # mov.u32u32 r8.z, 0x55667788
            0x204cc02399aabbcc,  # mov.u32u32 r8.w, 0x99aabbcc
            0xc0ca050503800042,  # stg.s32 g[r0.z+5], r8.y, 3
            0x0300000000000000,  # end
        ]
        shader = struct.pack('<7Q', *shader_words) + bytes(72)
        r.write(P + SHADERVA, shader)
        regs = {0xa9b0: 0x00421000, 0xa9b1: 1, 0xa9b3: 0, 0xa9b4: SHADERVA, 0xa9b5: 0, 0xa9bb: 0x00200100, 0xa9bc: 1, 0xb987: 0x100, 0xb990: 1, 0xb991: 1, 0xb992: 0, 0xb993: 1, 0xb994: 0, 0xb995: 1, 0xb996: 0, 0xb997: 0xfcfcfcfc, 0xb998: 0xfc}
        for n, v in regs.items():
            regw(n, v)
        regw(0xb9a1, SHADERVA)
        regw(0xb9a2, 0)
        regw(0xb9a0, 1 << 22 | 13 << 18 | 2 << 0x10)
        packet = [pkt7(0x33, 4), 0, 1, 1, 1]
        r.write(P + RINGVA, struct.pack('<5I', *packet))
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
            if regr(0x823) or prop('sp-dispatches'):
                break
        else:
            raise TimeoutError('native dispatch did not execute')
        r.step(1000000)
        actual = r.read(P + OUTVA, 0x20)
        if readonly:
            check('SMMU-denies-native-STG', bool(regr(0x823) & 1 << 5), hex(regr(0x823)))
            check('denied-store-preserves-memory', actual == bytes([0xa5]) * 0x20, actual.hex())
            check('fault-never-completes-compute', prop('sp-dispatches') == 0 and prop('sp-faults') == 1)
            check('denied-store-writes-no-bytes', prop('sp-global-bytes-written') == 0)
        else:
            check('native-IR3-store-writes-only-requested-bytes', actual == bytes([0xa5]) * 5 + struct.pack('<3I', 0x11223344, 0x55667788, 0x99aabbcc) + bytes([0xa5]) * 15, actual.hex())
            check('all-invocations-END-before-completion', prop('sp-dispatches') == 1 and prop('sp-invocations') == 1 and (prop('sp-instructions') == 7), {k: prop(k) for k in ('sp-dispatches', 'sp-invocations', 'sp-instructions')})
            check('native-byte-DMA-count', prop('sp-global-bytes-written') == 12)
            check('compute-does-not-invent-fence', regr(0x201) == 0 and (not r.irq.get(0, False)))
            check('CP-consumed-input-and-returned-to-WAITIN', regr(0x806) == 5 and r.r(P + SHADOWVA) == 5 and (regr(0x823) == 0) and (regr(0x210) == 0))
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
