#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""CP_BLIT through the unchanged public A650 SQE into the 2D engine model.

A solid fill, a copy that swaps red and blue, and one refused format. QTest
writes the ring; this is no guest driver and no physical GPU.
"""
import argparse
from pathlib import Path
import tempfile

from test_adreno_a650_ib_submit import FIXTURE, MEMORY, POLICIES, RW, Rig, frame, pkt4, pkt7

G6 = POLICIES + tuple(f'extended-3d-g{i}' for i in range(1, 7))
FILL_VA, COPY_VA = 0x80000, 0x81000


def common(control, fmt, swap, dst, pitch):
    return (pkt4(0x8c01, 0) + pkt4(0x8c00, control) + pkt4(0x8400, control) +
            pkt4(0xacc0, 0xf000 | fmt << 3) +
            pkt4(0x8c17, fmt | swap << 10, dst, 0, pitch // 64))


def fill(dst, width, height, pitch, color, fmt=0x30):
    return (common(0xf << 20 | fmt << 8 | 1 << 7, fmt, 0, dst, pitch) +
            pkt4(0x8c2c, *color) + pkt4(0x8405, 0, (height - 1) << 16 | width - 1) + pkt7(0x2c, 3))


def copy(src, dst, width, height, src_pitch, dst_pitch, swap):
    return (common(0xf << 20 | 0x30 << 8, 0x30, swap, dst, dst_pitch) +
            pkt4(0xb4c0, 0x500030, height << 15 | width, src, 0, src_pitch // 64 << 9) +
            pkt4(0x8401, 0, (width - 1) << 8, 0, (height - 1) << 8) +
            pkt4(0x8405, 0, (height - 1) << 16 | width - 1) + pkt7(0x2c, 3))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', type=Path, required=True)
    parser.add_argument('--sqe', type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        rig = Rig(args.qemu.resolve(), args.sqe.read_bytes(), Path(directory) / 'blit',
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

            # Cross two state-ID wraps. Change the pixel on the first blit
            # after each wrap so a skipped dispatch cannot pass on fences alone.
            completed = 2
            for seq, target in ((3, 257), (4, 513)):
                body = fill(FILL_VA, 1, 1, 64, (0, 0, 0, 0))
                body += pkt7(0x2c, 3) * (target - completed - 2)
                body += fill(FILL_VA, 1, 1, 64, (1, 2, 3, seq))
                rig.submit(frame(body, seq), seq)
                assert rig.fence()[1] == seq, rig.stop()
                assert rig.prop('a2d-blits') == target
                assert rig.r.read(MEMORY + FILL_VA, 4) == bytes((1, 2, 3, seq))
                completed = target
            rig.submit(frame(fill(FILL_VA, 16, 4, 64, (1, 2, 3, 4), fmt=0x35), 5), 5)
            assert rig.fence()[1] == 4 and '2D blit unsupported-state: reg=0x8c17' in rig.stop()[0]
        finally:
            rig.r.close()
    print('PASS: fill, swapped copy, refused format')


if __name__ == '__main__':
    main()
