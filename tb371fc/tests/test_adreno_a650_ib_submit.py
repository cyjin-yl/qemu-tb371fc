#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Submit a compute job through the public A650 SQE as a driver does.

The ring holds CP_ME_INIT, the cache prologue, CP_INDIRECT_BUFFER and a
CACHE_FLUSH_TS fence; the indirect buffer holds CP_SET_MARKER, the complete
Mesa compute state, CP_LOAD_STATE6 and CP_EXEC_CS. The unchanged firmware
interprets the packets, so this covers the PM4 handlers that the authored AFUC
program of test_adreno_a650_nativemetal.py does not. The shader is the fixed
NativeMetal fixture: out[i] = 3 * i + 7 for two workgroups of 64.

The job needs the two default-off policies ET01 (fence) and IB01 (indirect
buffer and marker). QTest writes the buffers and rings the doorbell: this is
neither a guest driver nor Metal, and no result describes physical hardware.

--sqe names a local copy of the pinned public firmware. Without it the file is
downloaded and kept in memory. It is never written to --out.
"""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys
import tempfile
import time
import traceback

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS), str(TESTS.parent / 'scripts')]
import ci_adreno_native_ring as public
from source_download import read_source
from test_eud_reference import EudRig, migration_result
from test_ufs_scm_reference import prepare

if not __debug__:
    raise SystemExit('Acceptance checks require assertions; do not use -O.')

SHADER = (TESTS / 'fixtures/nativemetal-a650-compute/a650_compute.ir3.bin').read_bytes()
FIXTURE = json.loads((TESTS / 'native-adreno/a6xx-cpinit-ring.json').read_text())
ME_INIT = FIXTURE['ring'][:9]
GPU, SMMU, TABLES, MEMORY = 0x03d00000, 0x03da0000, 0x81000000, 0x82000000
SQE_VA, RING_VA = 0x1000, 0x10000
FENCE_VA, OUT_VA, SHADER_VA, TABLE_VA, IB1_VA, IB2_VA = range(0x20000, 0x26000, 0x1000)
SSBO_VA = OUT_VA + 0x120            # not 64-byte aligned: uses STARTOFFSET
RW, RO, PAGE, FILL = 0x743, 0x7c3, 0x1000, 0xa5
POLICIES = ('event-ts-reference', 'ib-submit-reference')
IB01 = 0x49423031
CP_HW_ERROR, CP_CACHE_FLUSH_TS = 1 << 9, 1 << 20
AHB_ERROR, HW_FAULT, UCODE_ERROR = 1 << 5, 1 << 2, 1 << 1


def parity(value):
    return value.bit_count() & 1 ^ 1


def pkt4(reg, *values):
    n = len(values)
    return [4 << 28 | parity(reg) << 27 | reg << 8 | parity(n) << 7 | n, *values]


def pkt7(op, *values):
    n = len(values)
    return [7 << 28 | parity(op) << 23 | op << 16 | parity(n) << 15 | n, *values]


def indirect(va, words, flags=0):
    return pkt7(0x3f, va, 0, len(words) | flags)


def descriptor():
    """Linear R32_UINT buffer view of 128 elements, Mesa fdl6_buffer_view_init."""
    base, start = SSBO_VA & ~63, (SSBO_VA & 63) // 4
    return [0x4b << 22 | 0xa880, 128, 4 << 29 | start << 16 | 1 << 4, 0, base] + [0] * 11


def job(*, load=True, hlsq_base=TABLE_VA | 3, shader_va=SHADER_VA,
        length_units=None, load_units=None, extra_before=(), extra_after=()):
    """fd6_compute.cc order; registers and fields from Mesa a6xx.xml."""
    length_units = len(SHADER) // 128 if length_units is None else length_units
    load_units = length_units if load_units is None else load_units
    words = (pkt7(0x65, 8) +                     # CP_SET_MARKER RM6_COMPUTE
             pkt4(0xbb08, 0xff) +                # SP_UPDATE_CNTL: programs, UAVs
             pkt4(0xb987, 0x100) + pkt4(0xa9bb, 0x104) +
             pkt4(0xb997, 0x00fcfcc0, 0xfc) + pkt4(0xa9b0, 0x80000080) +
             pkt4(0xa9b3, 0, shader_va, 0) +
             pkt4(0xa9b6, 0, 0, 0, 0x80000000, 0) +
             pkt4(0xa9bc, length_units) + pkt4(0xa9bd, 0) + pkt4(0xaa00, 0))
    words += extra_before
    if load:                                     # CP_LOAD_STATE6_FRAG CS_SHADER
        words += pkt7(0x34, load_units << 22 | 13 << 18 | 2 << 16, shader_va, 0)
    words += extra_after
    return (words + pkt4(0xbb08, 0x3e00) +       # SP_UPDATE_CNTL: CS bindless
            pkt4(0xa9e8, TABLE_VA | 3, 0) + pkt4(0xb9c0, hlsq_base, 0) +
            pkt4(0xa9b1, 1) + pkt4(0xb990, 0xff, 128, 0, 1, 0, 1, 0) +
            pkt4(0xb999, 2, 1, 1) + pkt7(0x33, 0, 2, 1, 1))


def frame(body, seqno):
    """NativeAdrenoRing generation 6 prologue and fence around a job."""
    return (pkt7(0x46, 0x31) + pkt7(0x46, 0x18) + pkt7(0x46, 0x19) + body +
            pkt4(0x885, seqno) + pkt7(0x46, 0x80000004, FENCE_VA + 4, 0, seqno))


def words_page(words):
    page = bytearray([FILL]) * PAGE
    struct.pack_into('<128I', page, SSBO_VA - OUT_VA, *words)
    return bytes(page)


def output_page(bias):
    return words_page(3 * i + bias for i in range(128))


def shader(bias):
    """The fixture with another constant in `add.u r0.w, r0.w, 7`."""
    code = bytearray(SHADER)
    assert struct.unpack_from('<I', code, 24)[0] == 0x20070003
    struct.pack_into('<I', code, 24, 0x20000003 | bias << 16)
    return bytes(code)


def enc_mov_u32_const(dst, cidx):
    """`add.u dst, c[cidx], 0` from the IR3 fixture encoding."""
    return ((2 << 61) | (16 << 53) | (1 << 52) | ((dst & 0xff) << 32) |
            (4 << 27) | (2 << 11) | (cidx & 0x7ff))


def constant_shader(instruction, *, preamble=False):
    """Read a constant into r0.w, optionally via a preamble STC to c[0]."""
    code = bytearray(SHADER)
    struct.pack_into('<Q', code, 24, enc_mov_u32_const(3, 0) if preamble else instruction)
    if preamble:
        prefix = struct.pack('<5Q', 0x0382000000000005,  # shps +5
                             0x0282000000000004,         # getone +4
                             instruction,
                             0xc706000001800006,         # stc.u32 c[0], r0.w, 1
                             0x1402100000000000)         # shpe
        code = prefix + code[:-len(prefix)]
    return bytes(code)


def cs_upload(vec4, value):
    """One direct ST6_CONSTANTS vec4 in SB6_CS_SHADER."""
    return pkt7(0x34, 1 << 22 | 13 << 18 | 1 << 14 | vec4, 0, 0, value, 0, 0, 0)


def bindless_prefetch(st, block, offset=0, base=0, units=1):
    """Mesa emit_load_state(): SS6_BINDLESS, DST_OFF 0, qword offset|base<<28."""
    command = st << 14 | 1 << 16 | block << 18 | units << 22
    return pkt7(0x34, command, offset | base << 28, 0)


def shared_upload(value, *, enable=True, offset=0, units=1):
    """Mesa tu6_emit_shared_consts(): ST6_UBO, SS6_DIRECT, SB6_UAV, dwords."""
    command = offset | 2 << 14 | 0 << 16 | 14 << 18 | units << 22
    header = pkt4(0xbb11, 1) + pkt4(0xab00, 0xd) if enable else []
    return header + pkt7(0x34, command, 0, 0, *([value] * units))


class Rig:
    def __init__(self, qemu, sqe, out, policies=POLICIES, pages=None):
        out.mkdir()
        payload, _ = prepare(out)
        extra = [a for p in policies for a in ('-global', f'qcom-adreno-a650.{p}=on')]
        (out / 'vm').mkdir()
        self.log = out / 'vm/tcg.log'
        self.r = r = EudRig(qemu, out / 'vm', payload, enabled=False, extra_args=tuple(extra))
        self.wptr = 0
        try:
            r.command('irq_intercept_out /machine/adreno-a650 sysbus-irq')
            assert r.smc([0x42000c1b, 4, 0xffff0002, *[0xffffffff] * 3, 0, 0])[0] == 0
            self.map(pages or {})
            r.write(MEMORY + SQE_VA, sqe[4:])
            r.write(MEMORY + RING_VA, bytes(8 * PAGE))
            r.write(MEMORY + FENCE_VA, bytes(PAGE))
            r.write(MEMORY + SHADER_VA, SHADER)
            self.words(TABLE_VA, descriptor())
            self.clear_output()
            for reg, value in FIXTURE['attach_writes']:
                self.write(reg, value)
            for reg, value in ((0x844, 0x6e), (0x830, SQE_VA), (0x831, 0),
                               (0x38, FIXTURE['rbbm_int_0_mask']), (0x808, 1)):
                self.write(reg, value)
        except BaseException:
            r.close()
            raise

    def map(self, changed):
        r, cb = self.r, SMMU + 0xa000
        pages = {va: RW for start in (SQE_VA, RING_VA)
                 for va in range(start, start + 8 * PAGE, PAGE)}
        pages |= {FENCE_VA: RW, OUT_VA: RW, SHADER_VA: RO, TABLE_VA: RO, IB1_VA: RO, IB2_VA: RO}
        pages |= changed
        r.write(TABLES, bytes(3 * PAGE))
        for level in range(2):
            r.write(TABLES + level * PAGE, struct.pack('<Q', TABLES + (level + 1) * PAGE | 3))
        for va, attributes in pages.items():
            if attributes:
                r.write(TABLES + 2 * PAGE + (va >> 12) * 8,
                        struct.pack('<Q', MEMORY + va | attributes))
        for address, value in (
                (SMMU + 0x1008, 1 << 16), (SMMU + 0x1808, 1), (cb + 0x10, 5 | 7 << 15),
                (cb + 0x30, 25 | 1 << 8 | 1 << 10 | 3 << 12), (cb + 0x20, TABLES),
                (cb + 0x24, 0), (cb + 0x38, 0xff), (cb, 0x63),
                (SMMU + 0x800, 0x80000000), (SMMU + 0xc00, 2), (SMMU, 0x200436)):
            r.w(address, value)

    def words(self, va, words):
        self.r.write(MEMORY + va, struct.pack(f'<{len(words)}I', *words))

    def clear_output(self):
        self.r.write(MEMORY + OUT_VA, bytes([FILL]) * PAGE)

    def output(self):
        return self.r.read(MEMORY + OUT_VA, PAGE)

    def write(self, reg, value):
        self.r.w(GPU + reg * 4, value)

    def read(self, reg):
        return self.r.r(GPU + reg * 4)

    def prop(self, name):
        return self.r.monitor('qom-get', {'path': '/machine/adreno-a650', 'property': name})

    def fence(self):
        return struct.unpack('<2I', self.r.read(MEMORY + FENCE_VA, 8))

    def submit(self, words, seqno):
        """Ring the doorbell; return once the fence is written or the CP stops."""
        self.words(RING_VA + self.wptr * 4, words)
        self.wptr += len(words)
        self.write(0x807, self.wptr)
        for _ in range(2000):
            self.r.step(1000)
            if self.fence()[1] == seqno or self.read(0x823):
                return
        raise AssertionError('neither a fence nor a CP fault')

    def completed(self, seqno, bias=None, expected=None):
        assert self.fence()[1] == seqno, self.stop()
        assert expected is not None or bias is not None
        assert self.output() == (expected if expected is not None else output_page(bias))
        assert self.read(0x201) == CP_CACHE_FLUSH_TS and self.r.irq.get(0)
        assert self.read(0x823) == 0 and self.prop('dma-faults') == 0
        self.r.step(100000)
        assert self.read(0x210) == 0 and self.read(0x806) == self.wptr
        self.write(0x37, CP_CACHE_FLUSH_TS)
        assert not self.r.irq.get(0)

    def stop(self):
        return [line for line in self.log.read_text(errors='replace').splitlines()
                if 'CP fault' in line]

    def failed(self, interrupt, message, smmu=None, *, previous_seqno=0, dispatches=0):
        """No new fence, no output, engine still busy, and exactly this cause."""
        self.r.step(1000000)
        assert self.fence() == (0, previous_seqno) and self.output() == bytes([FILL]) * PAGE
        assert self.read(0x823) == interrupt, hex(self.read(0x823))
        assert self.read(0x201) == CP_HW_ERROR and self.r.irq.get(0)
        assert self.read(0x210) != 0 and self.prop('sp-dispatches') == dispatches
        # The first line is the cause; a failed dispatch also stops the SQE.
        assert self.stop() and message in self.stop()[0], self.stop()
        cb = SMMU + 0xa000
        if smmu:
            assert (self.r.r(cb + 0x58) & 0xff, self.r.r(cb + 0x60), self.r.r(cb + 0x68)) == smmu
        else:
            assert self.r.r(cb + 0x58) & 0xff == 0 and self.prop('dma-faults') == 0


def three_jobs(start):
    """IB1; then IB1 -> IB2 with a reloaded program; then no CP_LOAD_STATE6."""
    rig = start()
    try:
        assert rig.prop('ib-submit-policy') == IB01
        rig.words(IB1_VA, job())
        rig.submit(ME_INIT + frame(indirect(IB1_VA, job()), 41), 41)
        rig.completed(41, 7)

        rig.clear_output()
        rig.r.write(MEMORY + SHADER_VA, shader(9))
        rig.words(IB2_VA, job())
        rig.words(IB1_VA, indirect(IB2_VA, job()))
        rig.submit(frame(indirect(IB1_VA, [0] * 4), 42), 42)
        rig.completed(42, 9)

        # SP_UPDATE_CNTL.CS_STATE dropped the old load, so it is not compared.
        rig.clear_output()
        rig.r.write(MEMORY + SHADER_VA, shader(11))
        rig.words(IB1_VA, job(load=False))
        rig.submit(frame(indirect(IB1_VA, job(load=False)), 43), 43)
        rig.completed(43, 11)
        assert rig.prop('sp-dispatches') == rig.prop('event-ts-writes') == 3
    finally:
        rig.r.close()


BIG_VA = 0x28000
BIG_PAGES = {BIG_VA + i * PAGE: RO for i in range(4)}
SHARED_VALUE = 0x11223344


def partial_preload(start):
    """A 128-unit program preloaded as 127 cache units still executes fully."""
    rig = start(pages=BIG_PAGES)
    try:
        rig.r.write(MEMORY + BIG_VA, SHADER + bytes(128 * 128 - len(SHADER)))
        words = job(shader_va=BIG_VA, length_units=128, load_units=127)
        rig.words(IB1_VA, words)
        rig.submit(ME_INIT + frame(indirect(IB1_VA, words), 41), 41)
        rig.completed(41, 7)
        assert rig.prop('sp-dispatches') == 1 and rig.prop('sp-faults') == 0
    finally:
        rig.r.close()


def bindless_prefetch_job(start):
    """Mesa pipeline-bind descriptor prefetches leave the program dispatchable."""
    rig = start()
    try:
        prefetch = (bindless_prefetch(2, 13, 0x10, 2) +
                    bindless_prefetch(3, 13, 0x20, 3) +
                    bindless_prefetch(0, 5, 0x30, 4) +
                    bindless_prefetch(1, 5, 0x40, 0))
        words = job(extra_after=prefetch)
        rig.words(IB1_VA, words)
        rig.submit(ME_INIT + frame(indirect(IB1_VA, words), 41), 41)
        rig.completed(41, 7)
        assert rig.prop('sp-dispatches') == 1 and rig.prop('sp-faults') == 0
    finally:
        rig.r.close()


def shared_consts_job(start):
    """Shared push constants reach c504..c511, read by a real IR3 program."""
    rig = start()
    try:
        rig.r.write(MEMORY + SHADER_VA, constant_shader(enc_mov_u32_const(3, 2016)))
        words = job(extra_before=shared_upload(SHARED_VALUE))
        rig.words(IB1_VA, words)
        rig.submit(ME_INIT + frame(indirect(IB1_VA, words), 41), 41)
        rig.completed(41, expected=words_page([SHARED_VALUE] * 128))
        rig.clear_output()
        rig.r.write(MEMORY + SHADER_VA, constant_shader(enc_mov_u32_const(3, 2047), preamble=True))
        words = job(extra_before=pkt4(0xb987, 0x101) + shared_upload(SHARED_VALUE + 1, offset=31))
        rig.words(IB1_VA, words)
        rig.submit(frame(indirect(IB1_VA, words), 42), 42)
        rig.completed(42, expected=words_page([SHARED_VALUE + 1] * 128))
        assert rig.prop('sp-dispatches') == 2 and rig.prop('sp-faults') == 0
    finally:
        rig.r.close()


def constlen_fault(preamble):
    """DWORD 64 remains loaded but becomes inaccessible when CONSTLEN shrinks."""
    def case(start):
        rig = start()
        try:
            read = enc_mov_u32_const(3, 64)
            rig.r.write(MEMORY + SHADER_VA, constant_shader(read, preamble=preamble))
            words = job(extra_before=pkt4(0xb987, 0x105) + cs_upload(16, SHARED_VALUE))
            rig.words(IB1_VA, words)
            rig.submit(ME_INIT + frame(indirect(IB1_VA, words), 41), 41)
            rig.completed(41, expected=words_page([SHARED_VALUE] * 128))
            rig.clear_output()
            words = job(extra_before=pkt4(0xb987, 0x101) + shared_upload(SHARED_VALUE + 1))
            rig.words(IB1_VA, words)
            rig.submit(frame(indirect(IB1_VA, words), 42), 42)
            pc = 2 if preamble else 3
            rig.failed(HW_FAULT | UCODE_ERROR, f'pc={pc:#x} instruction={read:#x}',
                       previous_seqno=41, dispatches=1)
            assert rig.prop('sp-faults') == 1
        finally:
            rig.r.close()
    return case


def packed_half_job(start):
    """mov.u16u32 r0.w, hc[1] reads the high half of DWORD 0 in packed mode."""
    rig = start()
    try:
        rig.r.write(MEMORY + SHADER_VA, constant_shader(0x2028c00300000001))
        state = pkt4(0xb987, 0x101) + cs_upload(0, SHARED_VALUE)
        for seqno, mode, expected in ((41, 1, 0), (42, 0, SHARED_VALUE >> 16)):
            rig.clear_output()
            words = job(extra_before=state + pkt4(0xab00, mode))
            rig.words(IB1_VA, words)
            ring = frame(indirect(IB1_VA, words), seqno)
            rig.submit(ME_INIT + ring if seqno == 41 else ring, seqno)
            rig.completed(seqno, expected=words_page([expected] * 128))
    finally:
        rig.r.close()


def one_failure(interrupt, message, smmu=None, *, policies=POLICIES, pages=None, flags=0, **state):
    def case(start):
        rig = start(policies=policies, pages=pages)
        try:
            words = job(**state)
            rig.words(IB1_VA, words)
            rig.submit(ME_INIT + frame(indirect(IB1_VA, words, flags), 41), 41)
            rig.failed(interrupt, message, smmu)
        finally:
            rig.r.close()
    return case


def migration(qemu, out):
    """The policy is part of the migrated identity, in both directions."""
    out.mkdir()
    payload, _ = prepare(out)

    def start(name, enabled, incoming=False):
        (out / name).mkdir()
        extra = ('-global', 'qcom-adreno-a650.ib-submit-reference=on') if enabled else ()
        return EudRig(qemu, out / name, payload, enabled=False, incoming=incoming, extra_args=extra)

    for source_on, target_on, reason in (
            (True, True, None), (True, False, '0 != 49423031'),
            (False, True, 'ib-submit-reference profile mismatch on migration')):
        name = f'{source_on}-{target_on}'
        image = {'uri': f'file:{out / (name + ".migration")}'}
        source, target = start(name + '-source', source_on), None
        try:
            source.w(GPU + 0x885 * 4, 0x10203040)
            source.monitor('migrate', image)
            assert migration_result(source)['status'] == 'completed'
            target = start(name + '-target', target_on, incoming=True)
            try:
                target.monitor('migrate-incoming', image)
            except (AssertionError, ValueError, OSError):
                assert reason                    # the target exits on a mismatch
            if reason:
                assert target.p.wait(timeout=20) == 1
                assert reason in (target.d / 'qemu.stderr').read_text(errors='replace')
            else:
                assert migration_result(target)['status'] == 'completed'
                assert target.r(GPU + 0x885 * 4) == 0x10203040
        finally:
            if target is not None:
                target.close()
            source.close()


CASES = {
    'three-jobs': three_jobs,
    'partial-preload': partial_preload,
    'bindless-prefetch': bindless_prefetch_job,
    'shared-consts': shared_consts_job,
    'constlen-main': constlen_fault(False),
    'constlen-preamble': constlen_fault(True),
    'packed-half-zero': packed_half_job,
    'policy-off': one_failure(UCODE_ERROR, 'unimplemented hardware control write 0xad',
                              policies=POLICIES[:1]),
    'unknown-ib-flag': one_failure(UCODE_ERROR, 'unimplemented hardware control write 0xad',
                                   flags=1 << 20),
    'ib-unmapped': one_failure(AHB_ERROR, f'DMA read fault at {IB1_VA:#x}', (0x02, IB1_VA, 0x3),
                               pages={IB1_VA: 0}),
    'output-read-only': one_failure(AHB_ERROR, 'SP ir3-fault', (0x08, SSBO_VA, 0x13),
                                    pages={OUT_VA: RO}),
    'hlsq-base-missing': one_failure(HW_FAULT | UCODE_ERROR, 'SP ir3-fault: reg=0xb9c0',
                                     hlsq_base=0),
    'bindless-prefetch-invalid-base': one_failure(
        UCODE_ERROR, 'GPU register write fault at DWORD 0xb9a0',
        extra_after=bindless_prefetch(2, 13, 0, 5)),
    'bindless-prefetch-zero-units': one_failure(
        UCODE_ERROR, 'GPU register write fault at DWORD 0xb9a0',
        extra_after=bindless_prefetch(2, 13, 0, 0, units=0)),
    'shared-consts-disabled': one_failure(
        UCODE_ERROR, 'GPU register write fault at DWORD 0xb9a0',
        extra_before=shared_upload(SHARED_VALUE, enable=False)),
    'cs-upload-overlaps-shared': one_failure(
        UCODE_ERROR, 'GPU register write fault at DWORD 0xb9a0',
        extra_before=cs_upload(504, SHARED_VALUE)),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', type=Path, required=True)
    parser.add_argument('--sqe', type=Path)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    out = args.out.resolve()
    sqe = (args.sqe.read_bytes() if args.sqe else
           read_source(public.FIRMWARE_URL, max_bytes=public.FIRMWARE_SIZE, timeout=20))
    assert hashlib.sha256(sqe).hexdigest() == public.FIRMWARE_SHA256, 'not the pinned public SQE'
    report = {'schema': 'tb371fc-adreno-a650-ib-submit-v1', 'passed': False,
              'policies': list(POLICIES), 'cases': {},
              'guest_driver_tested': False, 'physical_gpu_tested': False}
    with tempfile.TemporaryDirectory() as work:
        qemu = public.guarded_launcher(Path(work), args.qemu.resolve(strict=True))
        cases = {name: lambda case=case, name=name: case(
                     lambda **kw: Rig(qemu, sqe, out / name, **kw)) for name, case in CASES.items()}
        cases['migration'] = lambda: migration(qemu, out / 'migration')
        for name, case in cases.items():
            begin = time.monotonic()
            try:
                case()
                report['cases'][name] = 'passed'
            except Exception:
                report['cases'][name] = traceback.format_exc()
            print(f'{name}: {report["cases"][name]} ({time.monotonic() - begin:.1f} s)', flush=True)
    report['passed'] = all(v == 'passed' for v in report['cases'].values())
    (out / 'result.json').write_text(json.dumps(report, indent=2) + '\n')
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    sys.exit(main())
