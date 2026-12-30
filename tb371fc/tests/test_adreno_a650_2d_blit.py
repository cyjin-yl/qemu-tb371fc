#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""CP_BLIT through the unchanged public A650 SQE into the 2D engine model.

Solid fills, a copy that swaps red and blue, a half float copy to BGRA8 as a
display needs it, and refused formats. QTest
writes the ring; this is no guest driver and no physical GPU.
"""
import argparse
import hashlib
from pathlib import Path
import struct
import tempfile

from test_adreno_a650_ib_submit import (
    CP_CACHE_FLUSH_TS, FIXTURE, HW_FAULT, MEMORY, PAGE, POLICIES, RW, Rig,
    frame, pkt4, pkt7, public)

G6 = POLICIES + tuple(f'extended-3d-g{i}' for i in range(1, 7))
FILL_VA, COPY_VA = 0x80000, 0x81000


def common(control, fmt, swap, dst, pitch, sp_fmt=None):
    if sp_fmt is None:
        sp_fmt = fmt
    return (pkt4(0x8c01, 0) + pkt4(0x8c00, control) + pkt4(0x8400, control) +
            pkt4(0xacc0, 0xf000 | sp_fmt << 3) +
            pkt4(0x8c17, fmt | swap << 10, dst, 0, pitch // 64))


def fill(dst, width, height, pitch, color, fmt=0x30, *, ifmt=0, sp_fmt=None):
    control = ifmt << 24 | 0xf << 20 | fmt << 8 | 1 << 7
    return (common(control, fmt, 0, dst, pitch, sp_fmt) +
            pkt4(0x8c2c, *color) + pkt4(0x8405, 0, (height - 1) << 16 | width - 1) + pkt7(0x2c, 3))


def copy(src, dst, width, height, src_pitch, dst_pitch, swap, src_fmt=0x30):
    return (common(0xf << 20 | 0x30 << 8, 0x30, swap, dst, dst_pitch) +
            pkt4(0xb4c0, 0x500000 | src_fmt, height << 15 | width, src, 0, src_pitch // 64 << 9) +
            pkt4(0x8401, 0, (width - 1) << 8, 0, (height - 1) << 8) +
            pkt4(0x8405, 0, (height - 1) << 16 | width - 1) + pkt7(0x2c, 3))


def rgb10a2_clear(qemu, sqe, work):
    # RGB10A2 in memory, FLOAT16 internal format, RGBA16F at SP_2D_DST_FORMAT.
    width, height, pitch = 106, 106, 512
    pages = {FILL_VA + off: RW for off in range(0, height * pitch, PAGE)}
    rig = Rig(qemu, sqe, work / 'rgb10a2', policies=G6, pages=pages)
    try:
        rig.submit(FIXTURE['ring'], 1)
        assert rig.fence()[1] == 1, rig.stop()
        guard = b'\xa5' * (height * pitch)
        rig.r.write(MEMORY + FILL_VA, guard)
        clear = fill(FILL_VA, width, height, pitch, (0, 0, 0, 0),
                     fmt=0x37, ifmt=3, sp_fmt=0x62)
        rig.submit(frame(clear, 2), 2)
        assert rig.fence()[1] == 2 and not rig.read(0x823), rig.stop()
        row = bytes(width * 4) + guard[width * 4:pitch]
        assert rig.r.read(MEMORY + FILL_VA, len(guard)) == row * height
        assert rig.prop('a2d-faults') == 0 and not rig.stop()
        rig.write(0x37, CP_CACHE_FLUSH_TS)

        # Using the RB format at the SP must stop the blit before any store.
        rig.r.write(MEMORY + FILL_VA, guard)
        bad = fill(FILL_VA, width, height, pitch, (0, 0, 0, 0),
                   fmt=0x37, ifmt=3, sp_fmt=0x37)
        rig.submit(frame(bad, 3), 3)
        rig.failed(HW_FAULT, '2D blit unsupported-state: reg=0xacc0 value=0xf1b8',
                   previous_seqno=2)
        assert len(rig.stop()) == 1 and rig.prop('a2d-faults') == 1, rig.stop()
        assert rig.prop('a2d-blits') == 1 and rig.prop('a2d-pixels') == width * height
        assert rig.r.read(MEMORY + FILL_VA, len(guard)) == guard
    finally:
        rig.r.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', type=Path, required=True)
    parser.add_argument('--sqe', type=Path, required=True)
    args = parser.parse_args()
    sqe = args.sqe.read_bytes()
    assert hashlib.sha256(sqe).hexdigest() == public.FIRMWARE_SHA256, 'not the pinned public SQE'
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        qemu = public.guarded_launcher(work, args.qemu.resolve(strict=True))
        rgb10a2_clear(qemu, sqe, work)
        rig = Rig(qemu, sqe, work / 'blit',
                  policies=G6, pages={FILL_VA: RW, COPY_VA: RW})
        try:
            rig.submit(FIXTURE['ring'], 1)
            assert rig.fence()[1] == 1, rig.stop()
            rig.submit(frame(fill(FILL_VA, 16, 4, 64, (1, 2, 3, 4)) +
                             copy(FILL_VA, COPY_VA, 16, 4, 64, 128, 1), 2), 2)
            assert rig.fence()[1] == 2, rig.stop()
            assert rig.r.read(MEMORY + FILL_VA, 256) == bytes((1, 2, 3, 4)) * 64
            row = bytes((3, 2, 1, 4)) * 16 + bytes(64)
            assert rig.r.read(MEMORY + COPY_VA, 512) == row * 4
            assert rig.prop('a2d-blits') == 2 and rig.prop('a2d-pixels') == 128

            # Below 0, 0, a tie, 0.25, 1 and above 1; alpha one half.
            halves = (0xbc00, 0x0000, 0x3800, 0x3400, 0x3c00, 0x4200)
            bytes8 = (0, 0, 128, 64, 255, 255)
            texels = [(halves[i % 6], halves[(i + 1) % 6], halves[(i + 2) % 6], 0x3800) for i in range(8)]
            rig.r.write(MEMORY + FILL_VA, b''.join(struct.pack('<4H', *t) for t in texels) * 4)
            rig.submit(frame(copy(FILL_VA, COPY_VA, 8, 4, 64, 64, 1, 0x62), 3), 3)
            assert rig.fence()[1] == 3, rig.stop()
            row = b''.join(bytes((bytes8[(i + 2) % 6], bytes8[(i + 1) % 6], bytes8[i % 6], 128)) for i in range(8))
            for y in range(4):
                assert rig.r.read(MEMORY + COPY_VA + 64 * y, 32) == row

            # Cross two state-ID wraps. Change the pixel on the first blit
            # after each wrap so a skipped dispatch cannot pass on fences alone.
            completed = 3
            for seq, target in ((4, 257), (5, 513)):
                body = fill(FILL_VA, 1, 1, 64, (0, 0, 0, 0))
                body += pkt7(0x2c, 3) * (target - completed - 2)
                body += fill(FILL_VA, 1, 1, 64, (1, 2, 3, seq))
                rig.submit(frame(body, seq), seq)
                assert rig.fence()[1] == seq, rig.stop()
                assert rig.prop('a2d-blits') == target
                assert rig.r.read(MEMORY + FILL_VA, 4) == bytes((1, 2, 3, seq))
                completed = target
            rig.submit(frame(fill(FILL_VA, 16, 4, 64, (1, 2, 3, 4), fmt=0x35), 6), 6)
            assert rig.fence()[1] == 5 and '2D blit unsupported-state: reg=0x8c17' in rig.stop()[0]
        finally:
            rig.r.close()
    print('PASS: fill, swapped copy, half float copy, refused format')


if __name__ == '__main__':
    main()
