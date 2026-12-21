#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Run UniXNU NativeAdreno's real A6XX CP init ring on an unmodified A650 SQE.

The ring words, register writes and interrupt mask come from
native-adreno/a6xx-cpinit-ring.json, which the driver itself produced on the
host (see its provenance and generate_a6xx_cpinit_fixture.py): CP_ME_INIT,
CP_SCRATCH(2) = 1, then the fence, CP_EVENT_WRITE CACHE_FLUSH_TS with IRQ.

The public firmware first writes seven A650 startup controls whose hardware
effects are unmodeled: 0x048, 0x059, 0x05a, 0x065, 0x07a, 0x087 and 0x08c.
The model faults at the first such write instead of silently latching it.
This test asserts that startup boundary before any ring word is consumed,
without writing the scratch, marker or fence pages. It is the boundary of the
model, not a CP-init or fence result.

A second case runs the Rust a650-pm4 encoder's words the same way
(native-adreno/a650-pm4-stream.json, from generate_a650_pm4_fixture.py): the
driver's CP_ME_INIT, then the encoder's CP_MEM_WRITE of a marker and its a6xx
timestamp. The startup fault must happen before those words are consumed.
Requires an externally supplied SQE file; no GPU firmware is in this
repository.
"""
import argparse
import ctypes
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


class NativeIrqBridge:
    """Run the real C++ class; callbacks always reach the supplied MMIO.

    The barrier callback completes a synchronous RBBM status readback on the
    same QTest connection. It establishes this serialized model transaction
    order, not an ARM cache/memory-ordering or XNU interrupt-controller result.
    """
    READ = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32,
                            ctypes.POINTER(ctypes.c_uint32))
    WRITE = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32,
                             ctypes.c_uint32)
    BARRIER = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p)

    def __init__(self, library, read32, write32):
        self.operations = []
        self.callback_error = None
        self._handle = None
        self._library = ctypes.CDLL(str(library))
        lib = self._library
        lib.tb371fc_irq_create.argtypes = [
            self.READ, self.WRITE, self.BARRIER, ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint32)]
        lib.tb371fc_irq_create.restype = ctypes.c_void_p
        lib.tb371fc_irq_program_mask.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        lib.tb371fc_irq_program_mask.restype = ctypes.c_uint32
        lib.tb371fc_irq_handle.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_size_t]
        lib.tb371fc_irq_handle.restype = ctypes.c_uint32
        lib.tb371fc_irq_destroy.argtypes = [ctypes.c_void_p]
        lib.tb371fc_irq_destroy.restype = None

        def read_value(reg):
            value = read32(reg)
            if type(value) is not int or not 0 <= value <= 0xffffffff:
                raise ValueError('MMIO read is not a uint32')
            return value

        def read(_cookie, reg, output):
            try:
                value = read_value(reg)
                output[0] = value
                self.operations.append(['read', reg, value])
                return 0
            except BaseException as error:
                # Never let ctypes turn a callback exception into an
                # unspecified C return value or a successful device access.
                self.callback_error = type(error).__name__
                return 1

        def write(_cookie, reg, value):
            try:
                write32(reg, value)
                self.operations.append(['write', reg, value])
                return 0
            except BaseException as error:
                self.callback_error = type(error).__name__
                return 1

        def barrier(_cookie):
            try:
                value = read_value(0x201)
                self.operations.append(['barrier-readback', 0x201, value])
                return 0
            except BaseException as error:
                self.callback_error = type(error).__name__
                return 1

        # Keep the callbacks alive until the C++ instance has been destroyed.
        self._callbacks = (self.READ(read), self.WRITE(write), self.BARRIER(barrier))
        status = ctypes.c_uint32()
        self._handle = lib.tb371fc_irq_create(
            *self._callbacks, None, ctypes.byref(status))
        if not self._handle or status.value != 0:
            self.close()
            raise RuntimeError('NativeAdrenoIrq attach failed')

    def program_mask(self):
        if self._handle is None:
            raise RuntimeError('NativeAdrenoIrq bridge is closed')
        programmed = ctypes.c_uint32()
        status = self._library.tb371fc_irq_program_mask(
            self._handle, ctypes.byref(programmed))
        return status, programmed.value

    def handle(self):
        if self._handle is None:
            raise RuntimeError('NativeAdrenoIrq bridge is closed')
        words = (ctypes.c_uint32 * 5)()
        status = self._library.tb371fc_irq_handle(self._handle, words, len(words))
        return dict(zip(('flags', 'status', 'unknown', 'cp_status', 'protect_status'), words),
                    return_code=status)

    def close(self):
        if self._handle is not None:
            self._library.tb371fc_irq_destroy(self._handle)
            self._handle = None
        self._callbacks = ()


def run_case(qemu, sqe, out, case, irq_bridge=None):
    out.mkdir(parents=True, exist_ok=False)
    fixture = json.loads(FIXTURE.read_text())
    result = {'passed': False, 'checks': [], 'fixture': fixture['provenance'], 'case': case,
              'scope': 'NativeAdreno A6XX CP init ring up to the first unmodeled SQE access'}
    stream = None
    ring = fixture['ring']
    if case == 'rust':
        stream = json.loads(RUST_FIXTURE.read_text())
        result['rust_fixture'] = stream['provenance']
        result['scope'] = 'the driver CP_ME_INIT, then the Rust a650-pm4 words, up to the first unmodeled SQE access'
        ring = ring[:CP_ME_INIT_WORDS] + stream['words']
    r = None
    irq = None
    irq_result = None
    G, S, T, P = (0x03d00000, 0x03da0000, 0x81000000, 0x82000000)
    CODEVA, RINGVA, SHADOWVA, OUTVA = (0x1000, 0x10000, 0x20000, 0x21000)

    def check(name, ok, detail=None):
        result['checks'].append({'name': name, 'passed': bool(ok), 'detail': detail})
        assert ok, (name, detail)

    def irq_check(name, ok):
        irq_result['checks'].append({'name': name, 'passed': bool(ok)})
        assert ok, name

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
        # WPTR 0; retain the complete ring handoff in the fixture even though
        # startup faults before the SQE can consume it.
        for reg, value in fixture['attach_writes']:
            regw(reg, value)
        regw(0x844, 0x6e)
        regw(0x830, CODEVA)
        regw(0x831, 0)
        if irq_bridge is None:
            regw(0x38, fixture['rbbm_int_0_mask'])
        else:
            irq_result = {'passed': False, 'checks': [],
                          'bridge_sha256': hashlib.sha256(irq_bridge.read_bytes()).hexdigest()}
            result['irq_consumer'] = irq_result
            irq_result['mask_vm_stopped'] = not r.monitor('query-status')['running']
            if not irq_result['mask_vm_stopped']:
                raise RuntimeError('IRQ mask programming requires stopped TCG CPUs')
            irq = NativeIrqBridge(irq_bridge, regr, regw)
            mask_return, programmed = irq.program_mask()
            irq_result.update(program_mask_return=mask_return, programmed_mask=programmed)
            irq_check('native-irq-programMask-live-mask-readback',
                      mask_return == 0 and irq.callback_error is None and
                      programmed == fixture['rbbm_int_0_mask'] and irq.operations == [
                          ['write', 0x38, programmed], ['read', 0x38, programmed]])
        regw(0x808, 1)
        if stream is None:
            for reg, value in fixture['cp_init_writes']:
                regw(reg, value)
            check('CP-init-ring-is-pinned', fixture['cp_init_writes'] == [[0x807, len(ring)]])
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
        result['firmware_instruction'] = '0x%08x' % prop('firmware-instruction')
        result['rptr'] = regr(0x806)
        result['fault_log'] = [line for line in log.splitlines() if 'adreno-a650: CP fault' in line]
        if fwdata[4:8] == struct.pack('<I', PUBLIC_SQE_VERSION):
            check('stops-at-the-wait-loop-read-of-SQE-control-0x03b', prop('firmware-pc') == 0x161 and
                  result['firmware_instruction'] == '0xb80a003b', result['firmware_pc'])
        check('the-stop-names-the-unmodeled-control', result['fault_log'] and
              result['fault_log'][-1].endswith('unimplemented hardware control read 0x3b'),
              result['fault_log'])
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
        if irq is not None:
            irq_result['handler_vm_stopped'] = not r.monitor('query-status')['running']
            if not irq_result['handler_vm_stopped']:
                raise RuntimeError('IRQ handling requires stopped TCG CPUs')
            decoded = irq.handle()
            irq_result.update(decoded=decoded, operations=irq.operations,
                              callback_error=irq.callback_error)
            irq_check('native-irq-handle-CP-error-without-fence',
                      irq.callback_error is None and decoded == {
                          'return_code': 0, 'flags': (1 << 2) | (1 << 9),
                          'status': CP_HW_ERROR, 'unknown': 0, 'cp_status': 2,
                          'protect_status': 0})
            irq_check('native-irq-ack-before-live-cause-read',
                      irq.operations[2:] == [
                          ['read', 0x201, CP_HW_ERROR], ['write', 0x37, CP_HW_ERROR],
                          ['barrier-readback', 0x201, 0], ['read', 0x823, 2],
                          ['read', 0x824, 0]])
            # Let this same TCG VM advance once after acknowledgement. W1C
            # must not reset or resume the CP, synthesize a fence, or mask it.
            irq_result['post_ack_step_requested_ns'] = 1000000
            r.step(irq_result['post_ack_step_requested_ns'])
            after_status = regr(0x201)  # Also drains the IRQ edge on QTest.
            fence_page = r.read(P + SHADOWVA, 0x1000)
            after = {
                'rbbm_status': after_status, 'irq_level': r.irq.get(0, False),
                'mask': regr(0x38), 'cp_status': regr(0x823),
                'firmware_pc': hex(prop('firmware-pc')),
                'firmware_instruction': hex(prop('firmware-instruction')),
                'firmware_steps': prop('firmware-steps'), 'rptr': regr(0x806),
                'fence_page_sha256': hashlib.sha256(fence_page).hexdigest(),
            }
            irq_result['after'] = after
            irq_check('native-irq-W1C-retracts-only-RBBM-level',
                      after_status == 0 and not after['irq_level'] and
                      after['mask'] == fixture['rbbm_int_0_mask'])
            irq_check('native-irq-W1C-preserves-CP-stop',
                      after['cp_status'] == 2 and after['firmware_pc'] == result['firmware_pc'] and
                      after['firmware_instruction'] == result['firmware_instruction'] and
                      after['firmware_steps'] == result['firmware_steps'] and
                      after['rptr'] == result['rptr'])
            irq_check('native-irq-W1C-does-not-write-fence',
                      fence_page == bytes([0xa5]) * 0x1000)
            irq_result['bridge_sha256_after'] = hashlib.sha256(irq_bridge.read_bytes()).hexdigest()
            if irq_result['bridge_sha256_after'] != irq_result['bridge_sha256']:
                raise RuntimeError('NativeAdrenoIrq bridge changed during execution')
            irq_result['passed'] = True
        result['passed'] = True
    except Exception:
        result['error'] = traceback.format_exc()
    finally:
        if irq is not None:
            irq.close()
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
    parser.add_argument('--irq-bridge', type=Path,
                        help='test C ABI library built from the pinned NativeAdrenoIrq source')
    args = parser.parse_args()
    qemu, sqe = args.qemu.resolve(strict=True), args.sqe.resolve(strict=True)
    irq_bridge = args.irq_bridge.resolve(strict=True) if args.irq_bridge is not None else None
    passed = [run_case(qemu, sqe, args.out / case, case, irq_bridge) for case in ('driver', 'rust')]
    return 0 if all(passed) else 1


if __name__ == '__main__':
    sys.exit(main())
