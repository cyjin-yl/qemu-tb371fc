#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise only the explicit ET01 policy with the fixed public A650 SQE.

The original default-off driver/Rust boundary test is a separate unchanged
test. ET01 is a binary-informed, synchronous reference policy: controls
0x033/0x03b count timestamp tuples, SQE STAT index 0x2a returns a whole zero
word, and EVENT_CMD bit 4 retires one tuple after a successful DMA write.
Neither the counter's physical reset value nor any of the STAT bits is a
measurement of silicon.

Use the two existing real-producer fixtures. The driver and Rust cases
require an actual model SMMU write, full fence-page comparison, one retirement,
and the fence IRQ. An unmapped-page case requires the actual DMA fault,
unchanged memory, a still-pending tuple and no fence IRQ. Returned success
means these finite model cases passed with this one public firmware image.
No physical GPU, full board, stock Android or macOS qualification is made.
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
from test_eud_reference import EudRig, migration_result

if not __debug__:
    raise SystemExit("ET01 acceptance requires assertions; do not use -O.")

FIXTURE = Path(__file__).resolve().parent / 'native-adreno' / 'a6xx-cpinit-ring.json'
RUST_FIXTURE = Path(__file__).resolve().parent / 'native-adreno' / 'a650-pm4-stream.json'
CP_ME_INIT_WORDS = 9
PUBLIC_SQE_VERSION = 0x016dd112
PUBLIC_SQE_SIZE = 31964
PUBLIC_SQE_SHA256 = 'c863ceac3a823af215205d7803776bfdc68098c2c2a5d2fd05b4aa77cd336b4b'
POLICY_ID = 0x45543031
SCOPE = 'ET01 fixed public SQE model DMA and IRQ reference'
QUALIFICATIONS = ('physical_hardware_tested', 'full_board_tested',
                  'stock_android_tested', 'macos_tested')
CP_HW_ERROR, CP_CACHE_FLUSH_TS = 1 << 9, 1 << 20


def run_case(qemu, sqe, out, case):
    out.mkdir(parents=True, exist_ok=False)
    fixture = json.loads(FIXTURE.read_text())
    result = {'schema': 'tb371fc-public-sqe-et01-case-v1', 'passed': False,
              'checks': [], 'fixture': fixture['provenance'], 'case': case,
              'scope': SCOPE, 'policy_name': 'ET01',
              'stat_0x2a_policy': 'whole-word-zero-synchronous-model-policy',
              'model_fence_completed': False,
              **{name: False for name in QUALIFICATIONS}}
    stream = None
    ring = fixture['ring']
    if case == 'rust':
        stream = json.loads(RUST_FIXTURE.read_text())
        result['rust_fixture'] = stream['provenance']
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
        r = EudRig(qemu, d, payload, enabled=False,
                   extra_args=('-global', 'qcom-adreno-a650.event-ts-reference=on'))
        result['policy_identity'] = prop('event-ts-policy')
        result['event_ts_reference'] = prop('event-ts-reference')
        check('explicit-ET01-policy-is-enabled', result['policy_identity'] == POLICY_ID and
              result['event_ts_reference'] is True, result['policy_identity'])
        r.command('irq_intercept_out /machine/adreno-a650 sysbus-irq')
        v = r.smc([0x42000c1b, 4, 0xffff0002, 0xffffffff, 0xffffffff, 0xffffffff, 0, 0])
        check('actual-SMC-selects-CB2', v[0] == 0)
        r.write(T, bytes(0x3000))
        q64(T, T + 0x1000 | 3)
        q64(T + 0x1000, T + 0x2000 | 3)
        pages = (list(range(CODEVA, CODEVA + 0x8000, 0x1000)) +
                 list(range(RINGVA, RINGVA + 0x8000, 0x1000)) + [SHADOWVA, OUTVA])
        if case == 'unmapped':
            pages.remove(SHADOWVA)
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
        result['sqe_bytes'] = len(fwdata)
        check('fixed-public-SQE-identity', len(fwdata) == PUBLIC_SQE_SIZE and
              result['sqe_sha256'] == PUBLIC_SQE_SHA256 and
              struct.unpack_from('<I', fwdata, 4)[0] == PUBLIC_SQE_VERSION)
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
            if (regr(0x806) == len(ring) and prop('event-ts-writes') == 1) or regr(0x823):
                break
        else:
            raise TimeoutError('the CP neither consumed the ring nor stopped')
        r.step(1000000)
        log = (d / 'tcg.log').read_text(errors='replace')
        result['firmware_steps'] = prop('firmware-steps')
        result['firmware_pc'] = hex(prop('firmware-pc'))
        result['firmware_instruction'] = '0x%08x' % prop('firmware-instruction')
        result['rptr'] = regr(0x806)
        result['fault_log'] = [line for line in log.splitlines() if 'adreno-a650: CP fault' in line]
        result.update({'cp_interrupt_status': regr(0x823), 'event_ts_writes': prop('event-ts-writes'),
                       'event_ts_pending': prop('event-ts-pending'), 'dma_faults': prop('dma-faults')})
        fence_va, fence_value = ring[-3], ring[-1]
        check('the-ring-ends-in-a-CACHE_FLUSH_TS-with-IRQ-to-the-fence-page', ring[-5:-3] ==
              [pkt7(0x46, 4), 0x80000004] and ring[-2] == 0 and SHADOWVA <= fence_va < SHADOWVA + 0x1000,
              [hex(w) for w in ring[-5:]])
        page = r.read(P + SHADOWVA, 0x1000)
        status = regr(0x201)
        result['rbbm_interrupt_status'] = status
        result['irq_asserted'] = r.irq.get(0, False)
        if case == 'unmapped':
            check('the-CP-stopped-at-the-event-whose-timestamp-write-failed', result['fault_log'] and
                  result['fault_log'][-1].endswith('GPU register write fault at DWORD 0x9842') and
                  prop('dma-faults') == 1 and result['cp_interrupt_status'] == (1 << 5),
                  result['fault_log'])
            check('a-failed-write-retires-nothing', prop('event-ts-writes') == 0 and
                  prop('event-ts-pending') == 1,
                  [prop('event-ts-writes'), prop('event-ts-pending')])
            check('nothing-reached-the-unmapped-page', page == bytes([0xa5]) * 0x1000)
            check('only-the-DMA-error-interrupt-and-no-fence-interrupt',
                  status == CP_HW_ERROR and result['irq_asserted'] is True, hex(status))
        else:
            check('the-CP-did-not-fault', not result['fault_log'] and regr(0x823) == 0 and
                      prop('dma-faults') == 0, result['fault_log'])
            check('the-whole-ring-was-consumed', regr(0x806) == len(ring), regr(0x806))
            expected = bytearray([0xa5]) * 0x1000
            struct.pack_into('<I', expected, fence_va - SHADOWVA, fence_value)
            check('the-fence-value-and-nothing-else-was-written', page == bytes(expected),
                  page[:16].hex())
            check('one-timestamp-write-retired-the-one-counted-tuple', prop('event-ts-writes') == 1 and
                  prop('event-ts-pending') == 0,
                  [prop('event-ts-writes'), prop('event-ts-pending')])
            check('only-the-CP_CACHE_FLUSH_TS-interrupt', status == CP_CACHE_FLUSH_TS and
                  fixture['rbbm_int_0_mask'] & CP_CACHE_FLUSH_TS and r.irq.get(0, False), hex(status))
            if stream is None:
                check('CP_ME_INIT-and-CP_SCRATCH-ran-before-the-fence', regr(0x885) == 1, regr(0x885))
            else:
                marker = struct.pack('<%dI' % len(stream['marker']), *stream['marker'])
                out_page = r.read(P + OUTVA, 0x1000)
                check('the-Rust-CP_MEM_WRITE-wrote-the-marker-and-nothing-else', out_page[:len(marker)] == marker and
                      out_page[len(marker):] == bytes([0xa5]) * (0x1000 - len(marker)), out_page[:16].hex())
            result['model_fence_completed'] = True
        if case == 'driver':
            # This VM has actually executed SQE. A completed fence does not
            # make the still-started microcode state serializable.
            r.monitor('migrate', {'uri': 'file:' + str(out / 'active.migration')})
            state = migration_result(r)
            stderr = (d / 'qemu.stderr').read_text(errors='replace')
            reason = ('adreno-a650: active SQE/SP migration requires native '
                      'state serialization, which is not implemented')
            result['active_migration_status'] = state.get('status')
            result['active_migration_refused'] = reason in stderr
            check('active-SQE-migration-is-still-refused',
                  result['active_migration_status'] == 'failed' and
                  result['active_migration_refused'] is True,
                  {'status': result['active_migration_status'], 'native_reason_matched': True})
        result['passed'] = True
    except Exception:
        result['error'] = traceback.format_exc()
    finally:
        if r is not None:
            r.close()
            result['qemu_exit_code'] = r.p.returncode
            result['passed'] = result['passed'] and r.p.returncode == 0
        else:
            result['qemu_exit_code'] = None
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
    passed = [run_case(qemu, sqe, args.out / case, case) for case in ('driver', 'rust', 'unmapped')]
    return 0 if all(passed) else 1


if __name__ == '__main__':
    sys.exit(main())
