#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Run UniXNU NativeAdreno's real A6XX CP init ring on an unmodified A650 SQE.

The ring words, register writes and interrupt mask come from
native-adreno/a6xx-cpinit-ring.json, which the driver itself produced on the
host (see its provenance and generate_a6xx_cpinit_fixture.py): CP_ME_INIT,
CP_SCRATCH(2) = 1, then the fence, CP_EVENT_WRITE CACHE_FLUSH_TS with IRQ.

Before the fence's timestamp tuple the firmware runs its throttle: it reads
SQE control 0x03b and CP_SQE_STAT index 0x2a, loops while bits 15:12 of the
latter plus the former are 4 or more, counts the tuple with control 0x033 and
issues EVENT_CMD with TS_WRITE and bit 4 (0x1d for CACHE_FLUSH_TS). The model
implements that protocol (docs/a650-sqe-event-ts-throttle.md; inferred from
the microcode, not measured on the tablet), so the SQE leaves the loop.

This device does not yet execute a timestamp event, so the EVENT_CMD must
stop the CP visibly: this test asserts that it stops at that pipe write (PC
0x155 in the public firmware 0x016dd112), after the packet before the fence
ran, without writing the fence or raising its interrupt. It is the boundary
of the model, not a fence result.

A second case runs the Rust a650-pm4 encoder's words the same way
(native-adreno/a650-pm4-stream.json, from generate_a650_pm4_fixture.py): the
driver's CP_ME_INIT, then the encoder's CP_MEM_WRITE of a marker and its a6xx
timestamp. The SQE must write the marker and stop at the same pipe write. Requires
an externally supplied SQE file; no GPU firmware is in this repository.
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

FIXTURE = Path(__file__).resolve().parent / 'native-adreno' / 'a6xx-cpinit-ring.json'
RUST_FIXTURE = Path(__file__).resolve().parent / 'native-adreno' / 'a650-pm4-stream.json'
CP_ME_INIT_WORDS = 9
PUBLIC_SQE_VERSION = 0x016dd112
CP_HW_ERROR, CP_CACHE_FLUSH_TS = 1 << 9, 1 << 20


def run_case(qemu, sqe, out, case):
    out.mkdir(parents=True, exist_ok=False)
    fixture = json.loads(FIXTURE.read_text())
    result = {'passed': False, 'checks': [], 'fixture': fixture['provenance'], 'case': case,
              'scope': 'NativeAdreno A6XX CP init ring up to the first unexecuted pipeline event'}
    stream = None
    ring = fixture['ring']
    if case == 'rust':
        stream = json.loads(RUST_FIXTURE.read_text())
        result['rust_fixture'] = stream['provenance']
        result['scope'] = 'the driver CP_ME_INIT, then the Rust a650-pm4 words, up to the first unexecuted pipeline event'
        ring = ring[:CP_ME_INIT_WORDS] + stream['words']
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
            perms = 0x743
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
        check('fixture-IOVAs-are-the-mapped-ones', (fixture['ring_iova'], fixture['fence_iova'],
              fixture['sqe_iova']) == (RINGVA, SHADOWVA, CODEVA))
        if stream is not None:
            check('rust-fixture-IOVAs-are-the-mapped-ones', (stream['marker_iova'], stream['fence_iova']) ==
                  (OUTVA, SHADOWVA + 4))
            check('the-first-driver-packet-is-CP_ME_INIT', ring[0] == pkt7(0x48, CP_ME_INIT_WORDS - 1))
        r.write(P + RINGVA, bytes(0x8000))
        r.write(P + SHADOWVA, bytes([0xa5]) * 0x1000)
        r.write(P + OUTVA, bytes([0xa5]) * 0x1000)
        r.write(P + RINGVA, struct.pack('<%dI' % len(ring), *ring))
        # a6xx_hw_init order: the ring and SQE base, the interrupt mask, then
        # CP_SQE_CNTL starts the SQE. The driver's own attach writes include
        # WPTR 0; its CP init write is the WPTR that hands the ring over.
        for reg, value in fixture['attach_writes']:
            regw(reg, value)
        regw(0x844, 0x6e)
        regw(0x830, CODEVA)
        regw(0x831, 0)
        regw(0x38, fixture['rbbm_int_0_mask'])
        regw(0x808, 1)
        if stream is None:
            for reg, value in fixture['cp_init_writes']:
                regw(reg, value)
            check('CP-init-hands-over-the-whole-ring', fixture['cp_init_writes'] == [[0x807, len(ring)]])
        else:
            regw(0x807, len(ring))
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            r.step(1000000)
            if regr(0x806) == len(ring) or regr(0x823):
                break
        else:
            raise TimeoutError('the CP neither consumed the ring nor stopped')
        r.step(1000000)
        log = (d / 'tcg.log').read_text(errors='replace')
        result['firmware_steps'] = prop('firmware-steps')
        result['firmware_pc'] = hex(prop('firmware-pc'))
        result['rptr'] = regr(0x806)
        result['fault_log'] = [line for line in log.splitlines() if 'adreno-a650: CP fault' in line]
        if fwdata[4:8] == struct.pack('<I', PUBLIC_SQE_VERSION):
            check('stops-at-the-timestamp-EVENT_CMD-after-the-throttle', prop('firmware-pc') == 0x155 and
                  prop('firmware-instruction') == 0x309f0005, result['firmware_pc'])
        check('the-stop-names-the-unexecuted-event', result['fault_log'] and
              result['fault_log'][-1].endswith('unsupported pipeline operation 0xe7'),
              result['fault_log'])
        refused = [line for line in log.splitlines() if 'adreno-a650: unsupported write reg=0xe7' in line]
        check('the-refused-EVENT_CMD-is-a-counted-CACHE_FLUSH_TS-tuple', len(refused) == 1 and
              refused[0].endswith('value=0x0000001d'), refused)
        check('the-stop-is-a-microcode-fault', regr(0x823) == 0x2, hex(regr(0x823)))
        if stream is None:
            check('CP_ME_INIT-and-CP_SCRATCH-ran-before-the-fence', regr(0x885) == 1 and
                  len(ring) - 5 < regr(0x806) < len(ring), {'scratch2': regr(0x885), 'rptr': regr(0x806)})
        else:
            marker = struct.pack('<%dI' % len(stream['marker']), *stream['marker'])
            page = r.read(P + OUTVA, 0x1000)
            check('the-Rust-CP_MEM_WRITE-wrote-the-marker-and-nothing-else', page[:len(marker)] == marker and
                  page[len(marker):] == bytes([0xa5]) * (0x1000 - len(marker)), page[:16].hex())
            check('the-SQE-stopped-inside-the-Rust-timestamp', len(ring) - 5 < regr(0x806) < len(ring),
                  {'rptr': regr(0x806)})
        check('no-fence-value-was-written', r.read(P + SHADOWVA, 0x1000) == bytes([0xa5]) * 0x1000)
        status = regr(0x201)
        check('only-the-CP_HW_ERROR-interrupt', status == CP_HW_ERROR and
              fixture['rbbm_int_0_mask'] & CP_CACHE_FLUSH_TS and r.irq.get(0, False), hex(status))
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
    args = parser.parse_args()
    qemu, sqe = args.qemu.resolve(strict=True), args.sqe.resolve(strict=True)
    passed = [run_case(qemu, sqe, args.out / case, case) for case in ('driver', 'rust')]
    return 0 if all(passed) else 1


if __name__ == '__main__':
    sys.exit(main())
