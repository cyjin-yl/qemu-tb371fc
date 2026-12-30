#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Read back a CP_DRAW_INDX_OFFSET and its CP_BLIT through the public A650 SQE.

QTest supplies the ring and guest memory. The two engines share the same
SMMU-mapped image, with no CPU copy, compute job or intermediate doorbell.
This tests the synchronous CPU model, not a guest driver or display scanout.
"""
import argparse
import hashlib
import json
from pathlib import Path
import shlex
import struct
import sys
import tempfile

from test_adreno_a650_event_ts_reference import FIXTURE, PUBLIC_SQE_SHA256
from test_adreno_a650_pm4_fence import (
    CODEVA, FENCE_IRQ, GPU, MEMORY, MEMPTRS, RINGVA, SMMU, TABLES,
    fence_packet, packet7, parity,
)
from test_eud_reference import EudRig
from test_ufs_scm_reference import prepare

TESTS = Path(__file__).resolve().parent
PAGE, RW, RO = 4096, 0x743, 0x7c3
SOURCE, DEST = 0x600040000, 0x600050000
SRC_PITCH, DST_PITCH = 64, 128
GUARD = bytes([0xcd]) * PAGE


def pkt4(reg, *values):
    n = len(values)
    return [4 << 28 | parity(reg) << 27 | reg << 8 | parity(n) << 7 | n, *values]


def draw_packet(triangle, target):
    draw = triangle['cp_packet']
    words = []
    for reg, value in triangle['registers_dword']:
        if reg not in draw['argument_registers_dword']:
            words += pkt4(reg, target.get(reg, value))
    return words + packet7(draw['opcode'], draw['payload'])


def draw_blit(triangle):
    words = draw_packet(triangle, {})

    # Linear RGBA8. Copy source [1..6,1..5] to [3..8,2..6], swapping R/B.
    control = 0xf << 20 | 0x30 << 8
    words += pkt4(0x8c01, 0)
    words += pkt4(0x8c00, control)
    words += pkt4(0x8400, control)
    words += pkt4(0xacc0, 0xf000 | 0x30 << 3)
    words += pkt4(0x8c17, 0x30 | 1 << 10, DEST & 0xffffffff, DEST >> 32, DST_PITCH // 64)
    words += pkt4(0xb4c0, 0x500030, 8 << 15 | 8, SOURCE & 0xffffffff, SOURCE >> 32,
                  SRC_PITCH // 64 << 9)
    words += pkt4(0x8401, 1 << 8, 6 << 8, 1 << 8, 5 << 8)
    words += pkt4(0x8405, 2 << 16 | 3, 6 << 16 | 8)
    return words + packet7(0x2c, [3]) + fence_packet(MEMPTRS + 4, 2)


def images(triangle):
    # Distinguish every background pixel, including alpha, from the triangle
    # and from the padding. Derive both expected pages before touching QEMU.
    background = bytearray([0xa5]) * PAGE
    for y in range(8):
        for x in range(8):
            offset = y * SRC_PITCH + x * 4
            background[offset:offset + 4] = bytes((x, 16 + y, 64 + 8 * y + x, 224 - x))
    source = background.copy()
    for pixel in triangle['expected']['pixels']:
        offset = pixel['y'] * SRC_PITCH + pixel['x'] * 4
        source[offset:offset + 4] = bytes(pixel['rgba'])
    dest = bytearray(GUARD)
    for y in range(1, 6):
        for x in range(1, 7):
            start = y * SRC_PITCH + x * 4
            r, g, b, a = source[start:start + 4]
            offset = (y + 1) * DST_PITCH + (x + 2) * 4
            dest[offset:offset + 4] = bytes((b, g, r, a))
    return background, source, dest


def setup_memory(vm, sqe, triangle, background):
    # Separate L2/L3 tables for the low ring and the fixture's 64-bit IOVAs.
    vm.write(TABLES, bytes(5 * PAGE))
    for index, base in enumerate((0, SOURCE & ~0xffffffff)):
        l2 = TABLES + (1 + 2 * index) * PAGE
        vm.qwrite(TABLES + (base >> 30) * 8, l2 | 3)
        vm.qwrite(l2, l2 + PAGE | 3)

    def put(va, data, access):
        pa = MEMORY + (va & 0xffffffff) + (0x100000 if va >> 32 else 0)
        l3 = TABLES + (4 if va >> 32 else 2) * PAGE
        for offset in range(0, len(data), PAGE):
            vm.qwrite(l3 + ((va + offset) >> 12 & 511) * 8, pa + offset | access)
        vm.write(pa, data)
        return pa

    put(CODEVA, sqe[4:], RO)
    put(RINGVA, bytes(PAGE), RO)
    put(MEMPTRS, bytes(PAGE), RW)
    for region in triangle['regions']:
        if region['name'] != 'render_target':
            put(int(region['gpu_va_hex'], 16), bytes.fromhex(region['initial_hex']), RO)
    src = put(SOURCE, background, RW)
    dst = put(DEST, GUARD, RW)
    cb = SMMU + 0xa000
    for address, value in (
            (SMMU + 0x1008, 1 << 16), (SMMU + 0x1808, 1), (cb + 0x10, 5 | 7 << 15),
            (cb + 0x30, 25 | 1 << 8 | 1 << 10 | 3 << 12), (cb + 0x20, TABLES),
            (cb + 0x24, 0), (cb + 0x38, 0xff), (cb, 0x63),
            (SMMU + 0x800, 0x80000000), (SMMU + 0xc00, 2), (SMMU, 0x200436)):
        vm.w(address, value)
    return src, dst


def check_page(name, actual, expected, pitch):
    if actual != expected:
        i = next(i for i, pair in enumerate(zip(actual, expected)) if pair[0] != pair[1])
        raise AssertionError(f'{name} row {i // pitch} byte {i % pitch}: '
                             f'got {actual[i]:#04x}, expected {expected[i]:#04x}')
    return hashlib.sha256(actual).hexdigest()


def run(vm, sqe, triangle):
    init = json.loads(FIXTURE.read_text())
    background, source, dest = images(triangle)
    vm.command('irq_intercept_out /machine/adreno-a650 sysbus-irq')
    assert vm.smc([0x42000c1b, 4, 0xffff0002, *[0xffffffff] * 3, 0, 0])[0] == 0
    src, dst = setup_memory(vm, sqe, triangle, background)
    ring = init['ring'] + draw_blit(triangle)
    assert len(ring) * 4 <= PAGE
    vm.write(MEMORY + RINGVA, struct.pack(f'<{len(ring)}I', *ring))
    for reg, value in init['attach_writes'] + [
            (0x844, 0x6e), (0x830, CODEVA), (0x831, 0),
            (0x38, init['rbbm_int_0_mask']), (0x808, 1)]:
        vm.w(GPU + reg * 4, value)

    for seqno, end in ((1, len(init['ring'])), (2, len(ring))):
        vm.w(GPU + 0x807 * 4, end)
        vm.wait(lambda: vm.r(MEMORY + MEMPTRS + 4) == seqno or vm.r(GPU + 0x823 * 4),
                f'CP fence {seqno}')
        assert not vm.r(GPU + 0x823 * 4), [line for line in (vm.d / 'tcg.log').read_text(
            errors='replace').splitlines() if 'CP fault' in line]
        assert vm.r(GPU + 0x201 * 4) == FENCE_IRQ and vm.irq.get(0)
        if seqno == 1:
            assert vm.read(src, PAGE) == background and vm.read(dst, PAGE) == GUARD
        vm.w(GPU + 0x37 * 4, FENCE_IRQ)
        assert not vm.irq.get(0)

    hashes = {'draw': check_page('draw', vm.read(src, PAGE), source, SRC_PITCH),
              'blit': check_page('blit', vm.read(dst, PAGE), dest, DST_PITCH)}
    expected = {'raster-draws': 1, 'raster-fragments': 4, 'raster-color-bytes': 16,
                'a2d-blits': 1, 'a2d-pixels': 30, 'event-ts-writes': 2,
                'sp-dispatches': 0, 'raster-faults': 0, 'a2d-faults': 0, 'dma-faults': 0}

    def check_counts():
        counts = {key: vm.monitor('qom-get', {'path': '/machine/adreno-a650', 'property': key})
                  for key in expected}
        assert counts == expected, counts
        return counts

    check_counts()
    # Reuse the source page for a tiled R16F draw. The original triangle
    # exports red = 1.0 at (2,2), (3,2), (4,2), (2,3). Their interleaved
    # TILE6_3 indices are 12, 13, 24, 14. Everything else must survive.
    target = {0x8822: 0x317, 0x8823: 4, 0x8824: 64, 0xa996: 0x17}
    words = draw_packet(triangle, target) + fence_packet(MEMPTRS + 4, 3)
    end = len(ring) + len(words)
    assert end * 4 <= PAGE
    vm.write(MEMORY + RINGVA + 4 * len(ring), struct.pack(f'<{len(words)}I', *words))
    vm.w(GPU + 0x807 * 4, end)
    vm.wait(lambda: vm.r(MEMORY + MEMPTRS + 4) == 3 or vm.r(GPU + 0x823 * 4),
            'R16F draw fence')
    assert not vm.r(GPU + 0x823 * 4)
    assert vm.r(GPU + 0x201 * 4) == FENCE_IRQ and vm.irq.get(0)
    for i in (12, 13, 24, 14):
        struct.pack_into('<e', source, 2 * i, 1.0)
    hashes['r16f'] = check_page('r16f', vm.read(src, PAGE), source, 256)
    assert vm.read(dst, PAGE) == dest
    expected.update({'raster-draws': 2, 'raster-fragments': 8,
                     'raster-color-bytes': 24, 'event-ts-writes': 3})
    return {'page_sha256': hashes, 'counts': check_counts()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', type=Path, required=True)
    parser.add_argument('--sqe', type=Path, required=True)
    args = parser.parse_args()
    sqe = args.sqe.read_bytes()
    assert hashlib.sha256(sqe).hexdigest() == PUBLIC_SQE_SHA256, 'not the pinned public SQE'
    triangle = json.loads((TESTS / 'fixtures/adreno-a650-triangle.json').read_text())
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        payload, _ = prepare(work)
        launcher = work / 'qemu-model-only'
        command = shlex.join([sys.executable, '-B', str(TESTS.parent / 'scripts/model_only.py'),
                              str(args.qemu.resolve(strict=True)), '-global',
                              'qcom-adreno-a650.sp-backend=cpu'])
        launcher.write_text(f'#!/bin/sh\nexec {command} "$@"\n')
        launcher.chmod(0o700)
        policies = ['event-ts-reference'] + [f'extended-3d-g{i}' for i in range(1, 7)]
        extra = [arg for p in policies for arg in ('-global', f'qcom-adreno-a650.{p}=on')]
        vm = EudRig(launcher, work, payload, enabled=False, extra_args=extra)
        try:
            result = run(vm, sqe, triangle)
        finally:
            vm.close()
        assert vm.p.returncode == 0, vm.p.returncode
    print(json.dumps({'passed': True, **result}, sort_keys=True))


if __name__ == '__main__':
    main()
