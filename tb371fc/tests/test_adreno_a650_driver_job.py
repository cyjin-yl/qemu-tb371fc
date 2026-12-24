#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Run the compute job that UniXNU's a650-pm4 encoder wrote, byte for byte.

fixtures/unixnu-a650-n2-job holds the files of `n2_job`: a ring, an indirect
buffer, the descriptor table, the IR3 that Mesa compiled from Metal AIR, and
the output page before and after. The unchanged public SQE starts with the
CP_ME_INIT submission of NativeAdrenoCpInit (fence 1), then takes this job
through ring, indirect buffer, SMMU, SP and timestamp fence (fence 42).
--job runs another directory of the same form, also the inline one.

Each failure case changes one thing in the files, the page tables or the
policies and must stop with exactly one cause. Every interrupt value pinned
here is this model's policy, not a statement about the A650; so is the refusal
of resinfo, which is a valid A6xx instruction that the model does not implement.

The model finishes a dispatch inside the register write that starts it and has
no GPU caches. The order cases show the order of the packets only, not that
CACHE_FLUSH_TS waits for shaders or flushes a cache.

QTest writes memory and the doorbell. This is no guest driver, no Metal and no
physical GPU.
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

from test_adreno_a650_ib_submit import (
    AHB_ERROR, CP_CACHE_FLUSH_TS, CP_HW_ERROR, FENCE_VA, FIXTURE, GPU, HW_FAULT, IB2_VA, MEMORY,
    PAGE, POLICIES, RING_VA, RO, RW, SMMU, TABLES, UCODE_ERROR, Rig, public, read_source)

TESTS = Path(__file__).resolve().parent
ACCESS = {'user-read': RO, 'user-read-write': RW}
PRIVILEGED_RW = 0x703
FENCE_DWORDS = 7                    # CP_SCRATCH(2), then CACHE_FLUSH_TS
LAST = 127
STIB_PC = 5
CP_LOAD_STATE6_FRAG, OTHER_PROGRAM = 0x34, 0x200
RESERVED = (1 << 64) - 1
RESINFO = 0xc026000300674100 & ~(0x3f << 14) | 0xf << 14


def dwords(data):
    return list(struct.unpack(f'<{len(data) // 4}I', data))


def packed(words):
    return struct.pack(f'<{len(words)}I', *words)


class Job:
    """The files of one n2_job directory; `data` may be changed by a case."""
    def __init__(self, directory):
        self.meta = json.loads((directory / 'job.json').read_text())
        self.data = {p.name: p.read_bytes() for p in directory.glob('*.bin')}
        self.address = {o['file']: o['gpu_address'] for o in self.meta['objects']}
        self.pages = {o['gpu_address']: ACCESS[o['access']] for o in self.meta['objects']}
        self.commands = 'ring.bin' if self.meta['ring']['inline'] else 'ib.bin'
        self.fence, self.seqno = self.meta['fence']['gpu_address'], self.meta['fence']['value']
        self.output = self.address['output-before.bin']
        before, expected = self.data['output-before.bin'], self.data['output-expected.bin']
        self.start = next(i for i in range(PAGE) if before[i] != expected[i]) & ~3
        # The files must describe the job this test claims to run.
        assert self.fence == FENCE_VA + 4 and self.meta['ring']['needs_cp_me_init_before']
        assert self.meta['ring']['dwords'] * 4 == len(self.data['ring.bin'])
        assert all(o['bytes'] == len(self.data[o['file']]) for o in self.meta['objects'])
        assert self.data['shader.bin'] == (
            TESTS / 'fixtures/nativemetal-a650-compute/a650_compute.ir3.bin').read_bytes()
        assert expected == self.page(range(128))

    def page(self, written, **words):
        """The output page with these elements stored, then single words replaced."""
        page = bytearray(self.data['output-before.bin'])
        assert len(page) == PAGE and set(page) == {0xa5}
        for j in written:
            struct.pack_into('<I', page, self.start + 4 * j, 3 * j + 7)
        for j, value in words.get('changed', {}).items():
            struct.pack_into('<I', page, self.start + 4 * j, value)
        return bytes(page)

    def patch(self, name, index, value):
        words = dwords(self.data[name])
        words[index] = value
        self.data[name] = packed(words)

    def instruction(self, index, value):
        code = bytearray(self.data['shader.bin'])
        struct.pack_into('<Q', code, index * 8, value)
        self.data['shader.bin'] = bytes(code)

    def command(self, value, *, reg=None, packet=None):
        """Change the one write of `reg`, or one payload dword of the one
        type-7 packet: packet=(opcode, index)."""
        words, at, found = dwords(self.data[self.commands]), 0, []
        while at < len(words):
            header = words[at]
            if header >> 28 == 4:
                first, count = header >> 8 & 0x3ffff, header & 0x7f
                if reg is not None and first <= reg < first + count:
                    found.append(at + 1 + reg - first)
            else:
                assert header >> 28 == 7
                count = header & 0x3fff
                if packet and packet[0] == header >> 16 & 0x7f:
                    found.append(at + 1 + packet[1])
            at += 1 + count
        assert at == len(words) and len(found) == 1
        self.patch(self.commands, found[0], value)

    def load_other_program(self):
        """CP_LOAD_STATE6 names a valid program that stores 3*j+9 instead."""
        code = self.data['shader.bin']
        other = bytearray(code)
        struct.pack_into('<I', other, 24, 0x20090003)
        assert len(code) <= OTHER_PROGRAM
        self.data['shader.bin'] = code.ljust(OTHER_PROGRAM, b'\0') + other
        self.command(self.address['shader.bin'] + OTHER_PROGRAM, packet=(CP_LOAD_STATE6_FRAG, 1))


class Run:
    """A started SQE whose first submission, CP_ME_INIT, has completed."""
    def __init__(self, start, job, pages=None, policies=POLICIES):
        self.job = job
        mapped = {FENCE_VA: RW, IB2_VA: 0, **{va: 0 for va in range(0x21000, 0x25000, PAGE)}}
        self.rig = rig = start(policies=policies, pages=mapped | job.pages)
        try:
            for name, address in job.address.items():
                rig.r.write(MEMORY + address, job.data[name])
            if POLICIES[0] in policies:
                rig.submit(FIXTURE['ring'], 1)
                assert rig.fence() == (0, 1) and self.read(0x201) == CP_CACHE_FLUSH_TS, rig.stop()
                rig.write(0x37, CP_CACHE_FLUSH_TS)
                assert not rig.r.irq.get(0) and self.output() == job.page(())
                self.before = 1
            else:                   # no fence is possible: only CP_ME_INIT
                self.ring(FIXTURE['ring'][:9])
                rig.r.step(1000000)
                assert self.read(0x806) == rig.wptr and not self.read(0x823), rig.stop()
                self.before = 0
            # Cases change a page only now, so the start-up above stays valid.
            for va, attributes in (pages or {}).items():
                leaf = MEMORY + va | attributes if attributes else 0
                rig.r.write(TABLES + 2 * PAGE + (va >> 12) * 8, struct.pack('<Q', leaf))
                rig.r.w(SMMU + 0x68, 0)     # TLBIALLNSNH
        except BaseException:
            rig.r.close()
            raise

    def read(self, reg):
        return self.rig.read(reg)

    def output(self):
        return self.rig.r.read(MEMORY + self.job.output, PAGE)

    def ring(self, words):
        rig = self.rig
        rig.words(RING_VA + rig.wptr * 4, words)
        rig.wptr += len(words)
        rig.write(0x807, rig.wptr)

    def finish(self):
        """Step until fence or fault. No sample may show a result out of order."""
        for _ in range(4000):
            self.rig.r.step(1000)
            irq, fence = self.read(0x201) & CP_CACHE_FLUSH_TS, self.rig.fence()[1]
            done = self.output() == self.job.page(range(128))
            assert not irq or fence == self.job.seqno, 'IRQ without the fence'
            assert fence == self.before or done, 'fence without the data'
            if fence != self.before or self.read(0x823):
                return
        raise AssertionError('neither a fence nor a CP fault')

    def completed(self, page=None):
        rig = self.rig
        assert rig.fence() == (0, self.job.seqno), rig.stop()
        assert self.output() == (page or self.job.page(range(128)))
        assert self.read(0x201) == CP_CACHE_FLUSH_TS and rig.r.irq.get(0)
        assert self.read(0x823) == 0 and rig.prop('dma-faults') == 0 and not rig.stop()
        assert self.read(0x885) == self.job.seqno
        rig.r.step(100000)
        assert self.read(0x210) == 0 and self.read(0x806) == rig.wptr
        rig.write(0x37, CP_CACHE_FLUSH_TS)
        assert not rig.r.irq.get(0)

    def failed(self, interrupt, message, smmu, written, reached_fence):
        rig, cb = self.rig, SMMU + 0xa000
        rig.r.step(1000000)
        state = {
            'fence': rig.fence()[1], 'scratch': self.read(0x885), 'int': self.read(0x823),
            'rbbm': self.read(0x201), 'irq': rig.r.irq.get(0), 'status': self.read(0x210),
            'status3': self.read(0x213),
            'smmu': (rig.r.r(cb + 0x58) & 0xff, rig.r.r(cb + 0x60), rig.r.r(cb + 0x68))}
        wanted = {
            'fence': self.before, 'scratch': self.job.seqno if reached_fence else self.before,
            'int': interrupt, 'rbbm': CP_HW_ERROR, 'irq': True, 'status': 0x800004,
            'status3': 0x01000000 if smmu else 0, 'smmu': smmu or (0, 0, 0)}
        assert state == wanted, (state, rig.stop())
        assert self.output() == self.job.page(range(written))
        # The first line is the cause; a failed dispatch also stops the SQE.
        assert rig.stop() and message in rig.stop()[0], rig.stop()


def complete(run, job):
    run.ring(dwords(job.data['ring.bin']))
    run.finish()
    run.completed()
    counts = {n: run.rig.prop(n) for n in ('sp-dispatches', 'event-ts-writes')}
    assert counts == {'sp-dispatches': 1, 'event-ts-writes': 2}, counts


def data_before_fence(run, job):
    """Stop the doorbell in front of the fence packets, then release them."""
    ring = dwords(job.data['ring.bin'])
    run.ring(ring[:-FENCE_DWORDS])
    run.rig.r.step(1000000)
    assert run.output() == job.page(range(128)), run.rig.stop()
    assert run.rig.fence() == (0, 1) and run.read(0x201) == 0 and not run.rig.r.irq.get(0)
    run.ring(ring[-FENCE_DWORDS:])
    run.finish()
    run.completed()


def last_writer(word, *, fence_first=False):
    """Aim the fence at an element the shader stores: the later write survives.

    One doorbell covers the whole ring. The control case swaps the packets and
    must keep the shader's value, so the method does see the order.
    """
    def case(run, job):
        ring = dwords(job.data['ring.bin'])
        assert ring[-3] == job.fence
        ring[-3] = job.output + job.start + 4 * word
        if fence_first:
            ring = ring[-FENCE_DWORDS:] + ring[:-FENCE_DWORDS]
        run.ring(ring)
        run.rig.r.step(1000000)
        changed = {} if fence_first else {word: job.seqno}
        assert run.output() == job.page(range(128), changed=changed), run.rig.stop()
        assert run.rig.fence() == (0, 1) and run.read(0x201) == CP_CACHE_FLUSH_TS
    return case


def no_fence_packet(run, job):
    """The job ends, yet nothing may look like completion to a waiting driver."""
    run.ring(dwords(job.data['ring.bin'])[:-FENCE_DWORDS])
    run.rig.r.step(20000000)
    assert run.output() == job.page(range(128)), run.rig.stop()
    assert run.rig.fence() == (0, 1) and run.read(0x885) == 1
    assert run.read(0x201) == run.read(0x823) == 0 and not run.rig.r.irq.get(0)


def fails(interrupt, message, smmu=None, written=0, reached_fence=False):
    def case(run, job):
        run.ring(dwords(job.data['ring.bin']))
        run.finish()
        run.failed(interrupt, message, smmu, written, reached_fence)
    return case


def cases(job):
    """name: (check, change to the files, pages, policies)"""
    at, start = job.address, job.output + job.start
    shader, table = at['shader.bin'], at['descriptors.bin']
    sp = HW_FAULT | UCODE_ERROR
    stib, = struct.unpack_from('<Q', job.data['shader.bin'], 8 * STIB_PC)

    def shader_fault(va, pc=STIB_PC, instruction=stib, reg=0):
        return f'SP ir3-fault: reg={reg:#x} va={va:#x} pc={pc:#x} instruction={instruction:#x}'

    def desc(index, value):
        return lambda j: j.patch('descriptors.bin', index, value)

    def bases(value):
        return lambda j: (j.command(value, reg=0xa9e8), j.command(value, reg=0xb9c0))

    table_cases = {
        'complete': (complete,),
        'data-before-fence': (data_before_fence,),
        'fence-after-first-word': (last_writer(0),),
        'fence-after-last-word': (last_writer(LAST),),
        'fence-order-control': (last_writer(LAST, fence_first=True),),
        'no-fence-packet': (no_fence_packet,),
        'output-unmapped': (fails(AHB_ERROR, shader_fault(start), (0x02, start, 0x13)), None,
                            {job.output: 0}),
        'output-read-only': (fails(AHB_ERROR, shader_fault(start), (0x08, start, 0x13)), None,
                             {job.output: RO}),
        'output-privileged': (fails(AHB_ERROR, shader_fault(start), (0x08, start, 0x13)), None,
                              {job.output: PRIVILEGED_RW}),
        'table-unmapped': (fails(AHB_ERROR, shader_fault(table), (0x02, table, 0x3)), None, {table: 0}),
        # The shader is read by CP_LOAD_STATE6, the fence written by the event.
        'shader-unmapped': (fails(AHB_ERROR, 'write fault at DWORD 0xb9a0', (0x02, shader, 0x3)),
                            None, {shader: 0}),
        'fence-unmapped': (fails(AHB_ERROR, 'write fault at DWORD 0x9842', (0x02, job.fence, 0x33),
                                 128, True),
                           None, {FENCE_VA: 0}),
        'elements-127': (fails(sp, shader_fault(start + 4 * LAST), None, 127), desc(1, 127)),
        'elements-0': (fails(sp, shader_fault(start)), desc(1, 0)),
        'descriptor-zero': (fails(sp, shader_fault(table)),
                            lambda j: j.data.update({'descriptors.bin': bytes(64)})),
        'descriptor-r8': (fails(sp, shader_fault(table)), desc(0, 0x00c0a880)),
        'descriptor-size-0': (fails(sp, shader_fault(0)), bases(table)),
        'hlsq-base-missing': (fails(sp, shader_fault(0, reg=0xb9c0)),
                              lambda j: j.command(0, reg=0xb9c0)),
        'uav-disabled': (fails(sp, shader_fault(0)), lambda j: j.command(0x100, reg=0xa9bb)),
        'load-other-program': (
            fails(sp, f'SP program load at {shader + OTHER_PROGRAM:#x} is not SP_CS_BASE {shader:#x}'),
            Job.load_other_program),
        'opcode-resinfo': (fails(sp, shader_fault(0, instruction=RESINFO)),
                           lambda j: j.instruction(STIB_PC, RESINFO)),
        'opcode-reserved': (fails(sp, shader_fault(0, 2, RESERVED)),
                            lambda j: j.instruction(2, RESERVED)),
        'global-size-127': (fails(sp, 'SP bad-config'), lambda j: j.command(127, reg=0xb991)),
        'endless-loop': (fails(sp, 'SP resource-limit'), lambda j: j.instruction(4, 1 << 56)),
        'fence-policy-off': (fails(UCODE_ERROR, 'control read 0x3b', None, 128, True), None, None,
                             POLICIES[1:]),
    }
    if 'ib.bin' in at:
        table_cases |= {
            'ib-unmapped': (fails(AHB_ERROR, f'DMA read fault at {at["ib.bin"]:#x}',
                                  (0x02, at['ib.bin'], 0x3)), None,
                            {at['ib.bin']: 0}),
            'ib-policy-off': (fails(UCODE_ERROR, 'control write 0xad'), None, None, POLICIES[:1])}
    return table_cases


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', type=Path, required=True)
    parser.add_argument('--sqe', type=Path)
    parser.add_argument('--job', type=Path, default=TESTS / 'fixtures/unixnu-a650-n2-job')
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--case', action='append')
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    out = args.out.resolve()
    sqe = (args.sqe.read_bytes() if args.sqe else
           read_source(public.FIRMWARE_URL, max_bytes=public.FIRMWARE_SIZE, timeout=20))
    assert hashlib.sha256(sqe).hexdigest() == public.FIRMWARE_SHA256, 'not the pinned public SQE'
    report = {'schema': 'tb371fc-adreno-a650-driver-job-v1', 'passed': False,
              'job_sha256': {n: hashlib.sha256(d).hexdigest() for n, d in sorted(Job(args.job).data.items())},
              'cases': {}, 'guest_driver_tested': False, 'physical_gpu_tested': False}
    with tempfile.TemporaryDirectory() as work:
        qemu = public.guarded_launcher(Path(work), args.qemu.resolve(strict=True))
        for name, (check, change, pages, policies) in (
                (n, (*c, None, None, None)[:4]) for n, c in cases(Job(args.job)).items()):
            if args.case and name not in args.case:
                continue
            begin, job, run = time.monotonic(), Job(args.job), None
            try:
                if change:
                    change(job)
                run = Run(lambda **kw: Rig(qemu, sqe, out / name, **kw), job, pages, policies or POLICIES)
                check(run, job)
                report['cases'][name] = 'passed'
            except Exception:
                report['cases'][name] = traceback.format_exc()
            finally:
                if run:
                    run.rig.r.close()
            cause = run.rig.stop()[:1] if run else []
            print(f'{name}: {report["cases"][name]} ({time.monotonic() - begin:.1f} s) {" ".join(cause)}',
                  flush=True)
    report['passed'] = all(v == 'passed' for v in report['cases'].values())
    (out / 'result.json').write_text(json.dumps(report, indent=2) + '\n')
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    sys.exit(main())
