#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""AArch64 bare-metal TCG and VMState gate for quad NXP TFA9894 on SE15."""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import time
import traceback

if not __debug__:
    raise SystemExit("Acceptance requires assertions; do not use Python -O.")

SCHEMA = "tb371fc-tfa9894-reference-v1"
EXPECTED_CHECKS = 8
GENI_TFA_PROFILE_ID = 0x47493238
GENI_EMPTY_PROFILE_ID = 0x47493232
GENI_LEGACY_PROFILE_ID = 0x47493231
TFA_PROFILE_ID = 0x54463934
TFA_REVISION = 0x1A94
TFA_R25C_MOHM = 0x1F40

QUAD_MAP = (
    (0x34, 115, 0x0F973000, "Primary Left"),
    (0x35, 117, 0x0F975000, "Primary Right"),
    (0x36, 118, 0x0F976000, "Secondary Left"),
    (0x37, 116, 0x0F974000, "Secondary Right"),
)

MAILBOX_ADDR = 0x81000000
ENTRY_ADDR = 0x80200000

EMPTY_PROBE_ASM = r"""
.section .text
.global _start
_start:
    msr daifset, #15
    /* Enable GCC wrap2_s1 + wrap2_m_ahb + wrap2_s_ahb votes at 0x00152010 */
    movz x18, #0x2010
    movk x18, #0x0015, lsl #16
    ldr w0, [x18]
    mov w1, #0x26
    orr w0, w0, w1
    str w0, [x18]
    dsb sy

    /* x19 = GENI SE15 (0x00884000), x20 = MAILBOX (0x81000000) */
    movz x19, #0x4000
    movk x19, #0x0088, lsl #16
    movz x20, #0x0000
    movk x20, #0x8100, lsl #16

    bl geni_init

    mov w0, #0x34
    mov w1, #0x03
    bl geni_read16
    str w0, [x20, #4]

    mov w0, #0x35
    mov w1, #0x03
    bl geni_read16
    str w0, [x20, #8]

    mov w0, #0x36
    mov w1, #0x03
    bl geni_read16
    str w0, [x20, #12]

    mov w0, #0x37
    mov w1, #0x03
    bl geni_read16
    str w0, [x20, #16]

    movz w9, #0x4d50
    movk w9, #0x454d, lsl #16
    dsb sy
    str w9, [x20, #0]
    dsb sy
1:  wfi
    b 1b

geni_init:
    mov w0, #0x7f
    str w0, [x19, #0x028]
    mov w0, #0x0f
    str w0, [x19, #0xe30]
    mov w0, #0x7f
    str w0, [x19, #0x024]
    mov w0, #0x01
    str w0, [x19, #0x020]
    mov w0, #0x0f
    str w0, [x19, #0xe1c]
    str wzr, [x19, #0x258]
    str wzr, [x19, #0xe18]
    mov w0, #15
    str w0, [x19, #0x810]
    mov w0, #16
    str w0, [x19, #0x814]
    movz w0, #0x007f
    movk w0, #0x7fc0, lsl #16
    str w0, [x19, #0x614]
    movz w0, #0x3e3f
    movk w0, #0x0300, lsl #16
    str w0, [x19, #0x644]
    movz w0, #0xf8fe
    movk w0, #0x0007, lsl #16
    str w0, [x19, #0x260]
    str w0, [x19, #0x284]
    movz w0, #0xfefe
    movk w0, #0x000f, lsl #16
    str w0, [x19, #0x264]
    str w0, [x19, #0x288]
    str wzr, [x19, #0x254]
    str wzr, [x19, #0x07c]
    mov w0, #0x11
    str w0, [x19, #0x048]
    movz w0, #0x2412
    movk w0, #0x0030, lsl #16
    str w0, [x19, #0x278]
    mvn w0, wzr
    str w0, [x19, #0x618]
    dsb sy
    ret

geni_read16:
    mvn w2, wzr
    str w2, [x19, #0x618]
    mov w2, #1
    str w2, [x19, #0x26c]
    mov w2, #2
    str w2, [x19, #0x270]
    lsl w2, w0, #9
    movz w3, #0x1800, lsl #16
    orr w2, w2, w3
    str w2, [x19, #0x600]
    dsb sy
    ldr w4, [x19, #0x610]
    movz w5, #0x043c
    tst w4, w5
    b.ne 3f
    and w2, w1, #0xff
    str w2, [x19, #0x700]
    dsb sy
2:  ldr w4, [x19, #0x610]
    movz w5, #0x043d
    tst w4, w5
    b.eq 2b
3:  mvn w2, wzr
    str w2, [x19, #0x618]
    mov w0, w4
    ret
"""

FULL_QUAD_ASM = r"""
.section .text
.global _start
_start:
    msr daifset, #15
    /* Enable GCC wrap2_s1 + wrap2_m_ahb + wrap2_s_ahb votes at 0x00152010 */
    movz x18, #0x2010
    movk x18, #0x0015, lsl #16
    ldr w0, [x18]
    mov w1, #0x26
    orr w0, w0, w1
    str w0, [x18]
    dsb sy

    /* x19 = GENI SE15 (0x00884000), x20 = MAILBOX (0x81000000) */
    movz x19, #0x4000
    movk x19, #0x0088, lsl #16
    movz x20, #0x0000
    movk x20, #0x8100, lsl #16
    add x21, x20, #0x10

    bl geni_init

    /* ===================================================================
     * SECTION A: Quad addressing, REV=0x1a94, POR, isolation, 0x38 NACK
     * =================================================================== */
    mov w22, #0x34
1:  mov w0, w22
    mov w1, #0x03
    bl geni_read16
    bl emit_pair       /* status, rev (0x1a94) */

    mov w0, w22
    mov w1, #0x03
    bl geni_split_read16
    bl emit_pair       /* split write+STOP+read status, rev (0x1a94) */

    mov w0, w22
    mov w1, #0x00
    bl geni_read16
    bl emit_val        /* POR SYS_CONTROL0 = 0x0001 */

    mov w0, w22
    mov w1, #0x02
    bl geni_read16
    bl emit_val        /* POR SYS_CONTROL2 = 0x0800 */

    mov w0, w22
    mov w1, #0xf5
    bl geni_read16
    bl emit_val        /* POR R25C = 0x1f40 */

    add w22, w22, #1
    cmp w22, #0x38
    b.lo 1b

    /* Distinct register writes across 0x34..0x37 with zero cross-talk */
    mov w22, #0x34
2:  sub w23, w22, #0x33   /* 1..4 */
    lsl w24, w23, #12
    orr w24, w24, w22     /* 0x1034, 0x2035, 0x3036, 0x4037 */

    mov w0, w22
    mov w1, #0x02
    mov w2, w24
    bl geni_write16

    mov w0, w22
    mov w1, #0x20
    add w2, w24, #0x0100
    bl geni_write16

    mov w0, w22
    mov w1, #0x40
    add w2, w24, #0x0200
    bl geni_write16

    mov w0, w22
    mov w1, #0x51
    add w2, w24, #0x0300
    bl geni_write16

    mov w0, w22
    mov w1, #0xa0
    add w2, w24, #0x0400
    bl geni_write16

    mov w0, w22
    mov w1, #0xf0
    add w2, w24, #0x0500
    bl geni_write16

    add w22, w22, #1
    cmp w22, #0x38
    b.lo 2b

    /* Burst 2-word sequential write on 0x34 at 0x21..0x22 */
    mov w0, #0x34
    mov w1, #0x21
    movz w2, #0x21aa
    movz w3, #0x22bb
    bl geni_write_burst2
    mov w1, w0
    bl emit_val        /* burst status = 0x1 (M_DONE) */

    mov w0, #0x34
    mov w1, #0x21
    bl geni_read16
    bl emit_val        /* 0x21aa */

    mov w0, #0x34
    mov w1, #0x22
    bl geni_read16
    bl emit_val        /* 0x22bb */

    /* Verify all 6 distinct registers across all 4 chips */
    mov w22, #0x34
3:  mov w0, w22
    mov w1, #0x02
    bl geni_read16
    bl emit_val
    mov w0, w22
    mov w1, #0x20
    bl geni_read16
    bl emit_val
    mov w0, w22
    mov w1, #0x40
    bl geni_read16
    bl emit_val
    mov w0, w22
    mov w1, #0x51
    bl geni_read16
    bl emit_val
    mov w0, w22
    mov w1, #0xa0
    bl geni_read16
    bl emit_val
    mov w0, w22
    mov w1, #0xf0
    bl geni_read16
    bl emit_val
    add w22, w22, #1
    cmp w22, #0x38
    b.lo 3b

    /* Attempt writes to read-only 0x03, 0x10, 0x14, 0xf5 on 0x34 -> stay RO */
    mov w0, #0x34
    mov w1, #0x03
    movz w2, #0xdead
    bl geni_write16
    mov w0, #0x34
    mov w1, #0x10
    movz w2, #0xbeef
    bl geni_write16
    mov w0, #0x34
    mov w1, #0x14
    movz w2, #0xffff
    bl geni_write16
    mov w0, #0x34
    mov w1, #0xf5
    movz w2, #0x1234
    bl geni_write16

    mov w0, #0x34
    mov w1, #0x03
    bl geni_read16
    bl emit_val        /* still 0x1a94 */
    mov w0, #0x34
    mov w1, #0xf5
    bl geni_read16
    bl emit_val        /* still 0x1f40 */

    /* Unattached slave 0x38 must NACK (M_FAILURE | M_NACK = 0x408) */
    mov w0, #0x38
    mov w1, #0x03
    bl geni_read16
    mov w1, w0
    bl emit_val        /* 0x408 */

    mov w0, #0x38
    mov w1, #0x00
    mov w2, #0x0001
    bl geni_write16
    mov w1, w0
    bl emit_val        /* 0x408 */

    /* ===================================================================
     * SECTION B: TFA2 MANSTATE (0->1->6->9) and I2CR soft reset
     * =================================================================== */
    /* Initial PWDN=1 -> MANSTATE=0 */
    mov w0, #0x34
    mov w1, #0x14
    bl geni_read16
    bl emit_val        /* 0x0000 (MANSTATE=0) */
    mov w0, #0x34
    mov w1, #0x10
    bl geni_read16
    bl emit_val        /* 0x201d */

    /* PWDN=0, MANSCONF=0, AMPE=0 -> MANSTATE=1 */
    mov w0, #0x34
    mov w1, #0x00
    mov w2, #0x0000
    bl geni_write16
    mov w0, #0x34
    mov w1, #0x14
    bl geni_read16
    bl emit_val        /* 0x0008 (MANSTATE=1) */
    mov w0, #0x34
    mov w1, #0x10
    bl geni_read16
    bl emit_val        /* 0x205f (CLKS|PLLS|VDDS|AREFS) */

    /* PWDN=0, MANSCONF=1, AMPE=0 -> MANSTATE=6 */
    mov w0, #0x34
    mov w1, #0x01
    mov w2, #0x0004
    bl geni_write16
    mov w0, #0x34
    mov w1, #0x14
    bl geni_read16
    bl emit_val        /* 0x0030 (MANSTATE=6) */
    mov w0, #0x34
    mov w1, #0x10
    bl geni_read16
    bl emit_val        /* 0x205f */

    /* PWDN=0, MANSCONF=1, AMPE=1 -> MANSTATE=9 */
    mov w0, #0x34
    mov w1, #0x00
    mov w2, #0x0008
    bl geni_write16
    mov w0, #0x34
    mov w1, #0x14
    bl geni_read16
    bl emit_val        /* 0x0048 (MANSTATE=9) */
    mov w0, #0x34
    mov w1, #0x10
    bl geni_read16
    bl emit_val        /* 0x385f (SWS|AMPS|CLKS|PLLS|VDDS|AREFS) */
    mov w0, #0x34
    mov w1, #0x12
    bl geni_read16
    bl emit_val        /* 0x004f (OCPOK | MANOPER) */

    /* Trigger I2CR=1 (0x0002) soft reset on 0x34 */
    mov w0, #0x34
    mov w1, #0x00
    mov w2, #0x0002
    bl geni_write16

    mov w0, #0x34
    mov w1, #0x00
    bl geni_read16
    bl emit_val        /* 0x0001 (PWDN=1, I2CR auto-cleared!) */
    mov w0, #0x34
    mov w1, #0x01
    bl geni_read16
    bl emit_val        /* 0x0000 */
    mov w0, #0x34
    mov w1, #0x02
    bl geni_read16
    bl emit_val        /* 0x0800 */
    mov w0, #0x34
    mov w1, #0x40
    bl geni_read16
    bl emit_val        /* 0x0000 */
    mov w0, #0x34
    mov w1, #0xf0
    bl geni_read16
    bl emit_val        /* 0x0003 */
    mov w0, #0x34
    mov w1, #0x14
    bl geni_read16
    bl emit_val        /* 0x0000 (MANSTATE=0) */
    /* Confirm 0x35 was unaffected by 0x34 I2CR soft reset */
    mov w0, #0x35
    mov w1, #0x40
    bl geni_read16
    bl emit_val        /* 0x2235 */

    /* ===================================================================
     * SECTION C: TLMM GPIO 115/117/118/116 active-high reset gate
     * =================================================================== */
    /* Seed 0x40 = 0xa034..0xa037 on all 4 chips */
    mov w22, #0x34
4:  mov w0, w22
    mov w1, #0x40
    movz w2, #0xa000
    orr w2, w2, w22
    bl geni_write16
    add w22, w22, #1
    cmp w22, #0x38
    b.lo 4b

    /* Drive GPIO 115 (0x0f973000) HIGH -> 0x34 NACKs, 0x35..0x37 stay ACK */
    movz x0, #0x3000
    movk x0, #0x0f97, lsl #16
    mov w1, #1
    bl tlmm_drive

    mov w0, #0x34
    mov w1, #0x03
    bl geni_read16
    mov w1, w0
    bl emit_val        /* 0x408 (NACK while GPIO115=1) */

    mov w0, #0x34
    mov w1, #0x40
    movz w2, #0x9999
    bl geni_write16
    mov w1, w0
    bl emit_val        /* 0x408 (write NACK while GPIO115=1) */

    mov w0, #0x35
    mov w1, #0x40
    bl geni_read16
    bl emit_val        /* 0xa035 */
    mov w0, #0x36
    mov w1, #0x40
    bl geni_read16
    bl emit_val        /* 0xa036 */
    mov w0, #0x37
    mov w1, #0x40
    bl geni_read16
    bl emit_val        /* 0xa037 */

    /* Release GPIO 115 LOW -> 0x34 responds at POR defaults */
    movz x0, #0x3000
    movk x0, #0x0f97, lsl #16
    mov w1, #0
    bl tlmm_drive

    mov w0, #0x34
    mov w1, #0x03
    bl geni_read16
    bl emit_pair       /* status=1, rev=0x1a94 */
    mov w0, #0x34
    mov w1, #0x40
    bl geni_read16
    bl emit_val        /* 0x0000 (POR) */
    mov w0, #0x34
    mov w1, #0x02
    bl geni_read16
    bl emit_val        /* 0x0800 (POR) */

    /* Verify GPIO 117 (0x0f975000) -> 0x35, GPIO 118 (0x0f976000) -> 0x36,
     * GPIO 116 (0x0f974000) -> 0x37 individual reset lines */
    movz x0, #0x5000
    movk x0, #0x0f97, lsl #16
    mov w1, #1
    bl tlmm_drive
    mov w0, #0x35
    mov w1, #0x03
    bl geni_read16
    mov w1, w0
    bl emit_val        /* 0x408 */
    movz x0, #0x5000
    movk x0, #0x0f97, lsl #16
    mov w1, #0
    bl tlmm_drive
    mov w0, #0x35
    mov w1, #0x40
    bl geni_read16
    bl emit_val        /* 0x0000 */

    movz x0, #0x6000
    movk x0, #0x0f97, lsl #16
    mov w1, #1
    bl tlmm_drive
    mov w0, #0x36
    mov w1, #0x03
    bl geni_read16
    mov w1, w0
    bl emit_val        /* 0x408 */
    movz x0, #0x6000
    movk x0, #0x0f97, lsl #16
    mov w1, #0
    bl tlmm_drive
    mov w0, #0x36
    mov w1, #0x40
    bl geni_read16
    bl emit_val        /* 0x0000 */

    /* ===================================================================
     * SECTION D: Pre-migration heterogeneous quad state setup
     *   0x34: MANSTATE=9 (Operating), 0x40=0x34aa, 0x51=0x1122
     *   0x35: MANSTATE=6 (Configured), 0x40=0x35bb, 0x51=0x3344
     *   0x36: MANSTATE=1 (Wait-for-src), 0x40=0x36cc, 0x51=0x5566
     *   0x37: Held in TLMM GPIO 116 active-high hardware reset!
     * =================================================================== */
    mov w0, #0x34
    mov w1, #0x01
    mov w2, #0x0004
    bl geni_write16
    mov w0, #0x34
    mov w1, #0x00
    mov w2, #0x0008
    bl geni_write16
    mov w0, #0x34
    mov w1, #0x40
    movz w2, #0x34aa
    bl geni_write16
    mov w0, #0x34
    mov w1, #0x51
    movz w2, #0x1122
    bl geni_write16

    mov w0, #0x35
    mov w1, #0x01
    mov w2, #0x0004
    bl geni_write16
    mov w0, #0x35
    mov w1, #0x00
    mov w2, #0x0000
    bl geni_write16
    mov w0, #0x35
    mov w1, #0x40
    movz w2, #0x35bb
    bl geni_write16
    mov w0, #0x35
    mov w1, #0x51
    movz w2, #0x3344
    bl geni_write16

    mov w0, #0x36
    mov w1, #0x01
    mov w2, #0x0000
    bl geni_write16
    mov w0, #0x36
    mov w1, #0x00
    mov w2, #0x0000
    bl geni_write16
    mov w0, #0x36
    mov w1, #0x40
    movz w2, #0x36cc
    bl geni_write16
    mov w0, #0x36
    mov w1, #0x51
    movz w2, #0x5566
    bl geni_write16

    /* Hold 0x37 in active-high reset via TLMM GPIO 116 (0x0f974000) */
    movz x0, #0x4000
    movk x0, #0x0f97, lsl #16
    mov w1, #1
    bl tlmm_drive

    /* Record Phase 1 word count at [x20, #4] and publish magic 0x54464131. */
    sub x9, x21, x20
    sub x9, x9, #0x10
    lsr w9, w9, #2
    str w9, [x20, #4]
    str wzr, [x20, #12]
    movz w9, #0x4131
    movk w9, #0x5446, lsl #16
    dsb sy
    str w9, [x20, #0]
    dsb sy

    /* Spin on post-migration doorbell [x20, #12] != 0 on target VM. */
5:  ldr w10, [x20, #12]
    cbnz w10, 6f
    yield
    b 5b
6:  dsb sy

    /* ===================================================================
     * SECTION E: Post-migration guest verification on target VM
     * =================================================================== */
    mov w0, #0x34
    mov w1, #0x14
    bl geni_read16
    bl emit_val        /* 0x0048 (MANSTATE=9) */
    mov w0, #0x34
    mov w1, #0x10
    bl geni_read16
    bl emit_val        /* 0x385f */
    mov w0, #0x34
    mov w1, #0x40
    bl geni_read16
    bl emit_val        /* 0x34aa */
    mov w0, #0x34
    mov w1, #0x51
    bl geni_read16
    bl emit_val        /* 0x1122 */

    mov w0, #0x35
    mov w1, #0x14
    bl geni_read16
    bl emit_val        /* 0x0030 (MANSTATE=6) */
    mov w0, #0x35
    mov w1, #0x40
    bl geni_read16
    bl emit_val        /* 0x35bb */
    mov w0, #0x35
    mov w1, #0x51
    bl geni_read16
    bl emit_val        /* 0x3344 */

    mov w0, #0x36
    mov w1, #0x14
    bl geni_read16
    bl emit_val        /* 0x0008 (MANSTATE=1) */
    mov w0, #0x36
    mov w1, #0x40
    bl geni_read16
    bl emit_val        /* 0x36cc */
    mov w0, #0x36
    mov w1, #0x51
    bl geni_read16
    bl emit_val        /* 0x5566 */

    /* 0x37 must STILL NACK while GPIO 116 latch survives migration */
    mov w0, #0x37
    mov w1, #0x03
    bl geni_read16
    mov w1, w0
    bl emit_val        /* 0x408 */

    /* Release TLMM GPIO 116 -> 0x37 wakes up at clean POR defaults */
    movz x0, #0x4000
    movk x0, #0x0f97, lsl #16
    mov w1, #0
    bl tlmm_drive

    mov w0, #0x37
    mov w1, #0x03
    bl geni_read16
    bl emit_pair       /* status=1, rev=0x1a94 */
    mov w0, #0x37
    mov w1, #0x00
    bl geni_read16
    bl emit_val        /* 0x0001 */
    mov w0, #0x37
    mov w1, #0x02
    bl geni_read16
    bl emit_val        /* 0x0800 */
    mov w0, #0x37
    mov w1, #0x14
    bl geni_read16
    bl emit_val        /* 0x0000 */

    sub x9, x21, x20
    sub x9, x9, #0x10
    lsr w9, w9, #2
    str w9, [x20, #8]

    movz w9, #0x4132
    movk w9, #0x5446, lsl #16
    dsb sy
    str w9, [x20, #0]
    dsb sy
7:  wfi
    b 7b

emit_val:
    str w1, [x21], #4
    ret

emit_pair:
    str w0, [x21], #4
    str w1, [x21], #4
    ret

/* x0 = TLMM pin base, w1 = high(1)/low(0) */
tlmm_drive:
    lsl w2, w1, #1
    str w2, [x0, #4]
    mov w2, #0x200
    str w2, [x0, #0]
    dsb sy
    ret

geni_init:
    mov w0, #0x7f
    str w0, [x19, #0x028]
    mov w0, #0x0f
    str w0, [x19, #0xe30]
    mov w0, #0x7f
    str w0, [x19, #0x024]
    mov w0, #0x01
    str w0, [x19, #0x020]
    mov w0, #0x0f
    str w0, [x19, #0xe1c]
    str wzr, [x19, #0x258]
    str wzr, [x19, #0xe18]
    mov w0, #15
    str w0, [x19, #0x810]
    mov w0, #16
    str w0, [x19, #0x814]
    movz w0, #0x007f
    movk w0, #0x7fc0, lsl #16
    str w0, [x19, #0x614]
    movz w0, #0x3e3f
    movk w0, #0x0300, lsl #16
    str w0, [x19, #0x644]
    movz w0, #0xf8fe
    movk w0, #0x0007, lsl #16
    str w0, [x19, #0x260]
    str w0, [x19, #0x284]
    movz w0, #0xfefe
    movk w0, #0x000f, lsl #16
    str w0, [x19, #0x264]
    str w0, [x19, #0x288]
    str wzr, [x19, #0x254]
    str wzr, [x19, #0x07c]
    mov w0, #0x11
    str w0, [x19, #0x048]
    movz w0, #0x2412
    movk w0, #0x0030, lsl #16
    str w0, [x19, #0x278]
    mvn w0, wzr
    str w0, [x19, #0x618]
    dsb sy
    ret

/* w0 = i2c_addr, w1 = reg, w2 = word16 -> returns M_STATUS in w0 */
geni_write16:
    mvn w3, wzr
    str w3, [x19, #0x618]
    mov w3, #3
    str w3, [x19, #0x26c]
    lsl w3, w0, #9
    movz w4, #0x0800, lsl #16
    orr w3, w3, w4
    str w3, [x19, #0x600]
    dsb sy
    ldr w4, [x19, #0x610]
    movz w5, #0x043c
    tst w4, w5
    b.ne 12f
    and w3, w1, #0xff
    lsr w5, w2, #8
    and w5, w5, #0xff
    orr w3, w3, w5, lsl #8
    and w5, w2, #0xff
    orr w3, w3, w5, lsl #16
    str w3, [x19, #0x700]
    dsb sy
11: ldr w4, [x19, #0x610]
    movz w5, #0x043d
    tst w4, w5
    b.eq 11b
12: mvn w3, wzr
    str w3, [x19, #0x618]
    mov w0, w4
    ret

/* w0 = i2c_addr, w1 = reg, w2 = word0, w3 = word1 -> returns M_STATUS in w0 */
geni_write_burst2:
    mvn w4, wzr
    str w4, [x19, #0x618]
    mov w4, #5
    str w4, [x19, #0x26c]
    lsl w4, w0, #9
    movz w5, #0x0800, lsl #16
    orr w4, w4, w5
    str w4, [x19, #0x600]
    dsb sy
    and w4, w1, #0xff
    lsr w5, w2, #8
    and w5, w5, #0xff
    orr w4, w4, w5, lsl #8
    and w5, w2, #0xff
    orr w4, w4, w5, lsl #16
    lsr w5, w3, #8
    and w5, w5, #0xff
    orr w4, w4, w5, lsl #24
    str w4, [x19, #0x700]
    and w4, w3, #0xff
    str w4, [x19, #0x700]
    dsb sy
13: ldr w4, [x19, #0x610]
    movz w5, #0x043d
    tst w4, w5
    b.eq 13b
    mvn w5, wzr
    str w5, [x19, #0x618]
    mov w0, w4
    ret

/* Combined opcode=3: w0 = i2c_addr, w1 = reg -> w0 = M_STATUS, w1 = word16 */
geni_read16:
    mvn w2, wzr
    str w2, [x19, #0x618]
    mov w2, #1
    str w2, [x19, #0x26c]
    mov w2, #2
    str w2, [x19, #0x270]
    lsl w2, w0, #9
    movz w3, #0x1800, lsl #16
    orr w2, w2, w3
    str w2, [x19, #0x600]
    dsb sy
    ldr w4, [x19, #0x610]
    movz w5, #0x043c
    tst w4, w5
    b.ne 15f
    and w2, w1, #0xff
    str w2, [x19, #0x700]
    dsb sy
14: ldr w4, [x19, #0x610]
    movz w5, #0x043d
    tst w4, w5
    b.eq 14b
    movz w5, #0x043c
    tst w4, w5
    b.ne 15f
    ldr w6, [x19, #0x804]
    ldr w6, [x19, #0x780]
    rev16 w1, w6
    uxth w1, w1
    mvn w2, wzr
    str w2, [x19, #0x618]
    mov w0, w4
    ret
15: movz w1, #0xffff
    mvn w2, wzr
    str w2, [x19, #0x618]
    mov w0, w4
    ret

/* Split opcode=1 (1B pointer + STOP) then opcode=2 (2B read) */
geni_split_read16:
    mov w7, w0
    mvn w2, wzr
    str w2, [x19, #0x618]
    mov w2, #1
    str w2, [x19, #0x26c]
    lsl w2, w7, #9
    movz w3, #0x0800, lsl #16
    orr w2, w2, w3
    str w2, [x19, #0x600]
    and w2, w1, #0xff
    str w2, [x19, #0x700]
    dsb sy
16: ldr w4, [x19, #0x610]
    movz w5, #0x043d
    tst w4, w5
    b.eq 16b
    mvn w2, wzr
    str w2, [x19, #0x618]

    mov w2, #2
    str w2, [x19, #0x270]
    lsl w2, w7, #9
    movz w3, #0x1000, lsl #16
    orr w2, w2, w3
    str w2, [x19, #0x600]
    dsb sy
17: ldr w4, [x19, #0x610]
    movz w5, #0x043d
    tst w4, w5
    b.eq 17b
    ldr w6, [x19, #0x804]
    ldr w6, [x19, #0x780]
    rev16 w1, w6
    uxth w1, w1
    mvn w2, wzr
    str w2, [x19, #0x618]
    mov w0, w4
    ret
"""


def sha256_file(path: Path | str) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def file_uri_args(path: Path) -> dict:
    return {
        "channels": [{
            "channel-type": "main",
            "addr": {"transport": "file", "filename": str(path), "offset": 0},
        }]
    }


def assemble_flat_binary(asm_source: str, out_dir: Path, stem: str) -> Path:
    asm_path = out_dir / f"{stem}.S"
    obj_path = out_dir / f"{stem}.o"
    bin_path = out_dir / f"{stem}.bin"
    asm_path.write_text(asm_source)
    subprocess.run(
        ["aarch64-linux-gnu-as", "-march=armv8-a",
         "-o", str(obj_path), str(asm_path)],
        check=True,
    )
    subprocess.run(
        ["aarch64-linux-gnu-objcopy", "-O", "binary", "-j", ".text",
         str(obj_path), str(bin_path)],
        check=True,
    )
    relocs = subprocess.check_output(
        ["aarch64-linux-gnu-readelf", "-r", str(obj_path)], text=True
    )
    assert "There are no relocations" in relocs, relocs
    return bin_path


class ShortQmpVm:
    """QEMU wrapper using a short /tmp/tfa_* AF_UNIX socket (< 40 bytes)."""

    def __init__(
        self,
        qemu: str,
        machine: str,
        log_dir: Path,
        label: str,
        *,
        bin_path: Path | None = None,
        incoming_defer: bool = False,
    ):
        self.label = label
        self.log_dir = log_dir
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.stderr_path = self.log_dir / "qemu.stderr"
        self.sock_dir = tempfile.TemporaryDirectory(dir="/tmp", prefix="tfa_")
        self.sock_path = Path(self.sock_dir.name) / "q.s"
        assert len(str(self.sock_path)) < 64, str(self.sock_path)

        cmd = [
            qemu,
            "-M", machine,
            "-accel", "tcg",
            "-m", "128M",
            "-smp", "8",
            "-S",
            "-display", "none",
            "-serial", "null",
            "-monitor", "none",
            "-qmp", f"unix:{self.sock_path},server=on,wait=off",
            "-d", "unimp,guest_errors",
        ]
        if bin_path is not None:
            cmd.extend([
                "-device",
                f"loader,file={bin_path},addr={ENTRY_ADDR:#x},"
                "cpu-num=0,force-raw=on",
            ])
        self.gdb_path = Path(self.sock_dir.name) / "g.s"
        if incoming_defer:
            cmd.extend([
                "-incoming", "defer",
                "-gdb", f"unix:{self.gdb_path},server=on,wait=off",
            ])

        self.stderr_fh = self.stderr_path.open("wb")
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=self.stderr_fh,
        )
        self.events: list[dict] = []
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(20.0)
        deadline = time.monotonic() + 20.0
        while True:
            try:
                self.sock.connect(str(self.sock_path))
                break
            except (FileNotFoundError, ConnectionRefusedError):
                if self.proc.poll() is not None:
                    raise RuntimeError(
                        f"{label} exited early ({self.proc.returncode}): "
                        f"{self.stderr_text()}"
                    )
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Timed out connecting QMP for {label}")
                time.sleep(0.02)
        self.stream = self.sock.makefile("rb")
        greeting = json.loads(self.stream.readline())
        assert "QMP" in greeting, greeting
        self.cmd("qmp_capabilities")

    def stderr_text(self) -> str:
        if not self.stderr_fh.closed:
            self.stderr_fh.flush()
        return self.stderr_path.read_text(errors="replace")

    def cmd(self, execute: str, arguments: dict | None = None):
        payload: dict = {"execute": execute}
        if arguments is not None:
            payload["arguments"] = arguments
        self.sock.sendall((json.dumps(payload) + "\n").encode())
        while True:
            line = self.stream.readline()
            if not line:
                raise RuntimeError(
                    f"QMP EOF on {self.label} ({execute}): "
                    f"{self.stderr_text()}"
                )
            msg = json.loads(line)
            if "event" in msg:
                self.events.append(msg)
                continue
            if "error" in msg:
                raise RuntimeError(f"QMP {execute} error: {msg['error']}")
            return msg["return"]

    def qom_get(self, path: str, prop: str):
        return self.cmd("qom-get", {"path": path, "property": prop})

    def read_ram_words(self, addr: int, count: int) -> tuple[int, ...]:
        dump = self.log_dir / "ram_dump.bin"
        self.cmd(
            "pmemsave",
            {"val": addr, "size": count * 4, "filename": str(dump)},
        )
        raw = dump.read_bytes()
        assert len(raw) == count * 4, len(raw)
        return struct.unpack(f"<{count}I", raw)

    def wait_mailbox_magic(
        self, expected_magic: int, timeout: float = 20.0
    ) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            magic = self.read_ram_words(MAILBOX_ADDR, 1)[0]
            if magic == expected_magic:
                return
            time.sleep(0.01)
        got = self.read_ram_words(MAILBOX_ADDR, 4)
        raise TimeoutError(
            f"{self.label}: timed out waiting for {expected_magic:#x}, "
            f"got {[hex(x) for x in got]}, stderr={self.stderr_text()}"
        )

    def wait_incoming_done(self, timeout: float = 20.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            st = self.cmd("query-status").get("status")
            if st != "inmigrate":
                assert st == "paused", st
                return
            time.sleep(0.02)
        raise TimeoutError(f"Incoming timed out on {self.label}")

    def write_ram_u32_gdb(self, addr: int, val: int) -> None:
        le_hex = struct.pack("<I", val).hex()
        body = f"M{addr:x},4:{le_hex}"
        csum = sum(body.encode()) & 0xFF
        pkt = f"+${body}#{csum:02x}".encode()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as gs:
            gs.settimeout(5.0)
            gs.connect(str(self.gdb_path))
            gs.sendall(pkt)
            resp = b""
            while b"#" not in resp:
                resp += gs.recv(64)
            assert b"$OK#9a" in resp, resp
            gs.sendall(b"+$D#44")
            resp = b""
            while b"#" not in resp:
                resp += gs.recv(64)
            gs.sendall(b"+")

    def wait_migration_done(self, timeout: float = 20.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            info = self.cmd("query-migrate")
            status = info.get("status")
            if status == "completed":
                return info
            if status in ("failed", "cancelled"):
                raise RuntimeError(f"Migration failed on {self.label}: {info}")
            time.sleep(0.02)
        raise TimeoutError(f"Migration timed out on {self.label}")

    def close(self, cleanup: list[dict], expected_exit: int = 0) -> None:
        if self.proc.poll() is None and expected_exit == 0:
            try:
                self.cmd("quit")
            except Exception:
                pass
        try:
            self.stream.close()
        except Exception:
            pass
        try:
            self.sock.close()
        except Exception:
            pass
        forced = False
        try:
            self.proc.wait(timeout=10.0)
        except subprocess.TimeoutExpired:
            forced = True
            self.proc.kill()
            self.proc.wait()
        self.stderr_fh.close()
        self.sock_dir.cleanup()
        rec = {
            "fixture": self.label,
            "exit_code": self.proc.returncode,
            "expected_exit_code": expected_exit,
            "forced": forced,
        }
        cleanup.append(rec)
        assert not forced, rec
        assert self.proc.returncode == expected_exit, (rec, self.stderr_text())


def snapshot_quad_qom(vm: ShortQmpVm) -> dict[str, dict]:
    props_int = (
        "revision", "sys-control0", "sys-control1", "sys-control2",
        "status-flags0", "status-flags4", "manstate", "r25c-mohm",
        "i2c-tx-count", "i2c-rx-count", "register-writes",
        "software-resets", "hardware-resets",
    )
    props_bool = (
        "synthetic-reference-only", "analog-audio-modeled",
        "dsp-firmware-modeled", "in-reset", "i2c-ready",
        "powerdown", "amp-enabled", "configured",
    )
    out = {}
    for addr, _, _, _ in QUAD_MAP:
        path = f"/machine/tfa9894-{addr:02x}"
        d = {k: vm.qom_get(path, k) for k in props_int + props_bool}
        out[f"0x{addr:02x}"] = d
    return out


def expect_rejected_incoming(
    qemu: str,
    machine: str,
    mig_file: Path,
    log_dir: Path,
    label: str,
    expected_err_substr: str,
    cleanup: list[dict],
) -> dict:
    vm = ShortQmpVm(qemu, machine, log_dir, label, incoming_defer=True)
    err_seen = ""
    try:
        try:
            vm.cmd("migrate-incoming", file_uri_args(mig_file))
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline and vm.proc.poll() is None:
                time.sleep(0.02)
        except Exception as exc:
            err_seen = str(exc)
    finally:
        vm.close(cleanup, expected_exit=1)
    stderr_txt = vm.stderr_text()
    combined = stderr_txt + "\n" + err_seen
    assert expected_err_substr in combined, (
        label, expected_err_substr, combined
    )
    return {
        "case": label,
        "machine": machine,
        "expected_substring": expected_err_substr,
        "exit_code": 1,
    }


def run_all_checks(qemu: str, out: Path) -> dict:
    qemu_before_sha = sha256_file(qemu)
    checks: list[dict] = []
    cleanup: list[dict] = []

    def record(name: str, **details) -> None:
        checks.append({"name": name, "passed": True, **details})

    bins_dir = out / "bins"
    bins_dir.mkdir(parents=True, exist_ok=True)
    empty_bin = assemble_flat_binary(EMPTY_PROBE_ASM, bins_dir, "empty_probe")
    quad_bin = assemble_flat_binary(FULL_QUAD_ASM, bins_dir, "quad_full")

    # ------------------------------------------------------------------
    # Gate 1: Default-off & empty-bus GI22 preservation
    # ------------------------------------------------------------------
    off_mig = out / "default-off.mig"
    vm_off = ShortQmpVm(
        qemu, "tb371fc,ufs-enabled=off", out / "default-off", "default-off"
    )
    try:
        assert vm_off.qom_get("/machine", "tfa9894-reference") is False
        assert (
            vm_off.qom_get("/machine/geni-i2c-se15", "profile") == "disabled"
        )
        assert (
            vm_off.qom_get("/machine/geni-i2c-se15", "reference-identity")
            == GENI_LEGACY_PROFILE_ID
        )
        assert vm_off.qom_get("/machine/geni-i2c-se15", "attached-slaves") == 0
        children = {
            c["name"]
            for c in vm_off.cmd("qom-list", {"path": "/machine"})
        }
        for addr, _, _, _ in QUAD_MAP:
            assert f"tfa9894-{addr:02x}" not in children
        vm_off.cmd("migrate", file_uri_args(off_mig))
        vm_off.wait_migration_done()
    finally:
        vm_off.close(cleanup, expected_exit=0)

    vm_empty = ShortQmpVm(
        qemu,
        "tb371fc,ufs-enabled=off,geni-i2c-enabled=on",
        out / "empty-se15",
        "empty-se15",
        bin_path=empty_bin,
    )
    try:
        assert vm_empty.qom_get("/machine", "tfa9894-reference") is False
        assert (
            vm_empty.qom_get("/machine/geni-i2c-se15", "profile")
            == "empty-bus-v2"
        )
        assert (
            vm_empty.qom_get("/machine/geni-i2c-se15", "reference-identity")
            == GENI_EMPTY_PROFILE_ID
        )
        assert (
            vm_empty.qom_get("/machine/geni-i2c-se15", "attached-slaves") == 0
        )
        vm_empty.cmd("cont")
        vm_empty.wait_mailbox_magic(0x454D4D50)
        vm_empty.cmd("stop")
        empty_words = vm_empty.read_ram_words(MAILBOX_ADDR, 5)
        assert empty_words[1:] == (0x408, 0x408, 0x408, 0x408), empty_words
    finally:
        vm_empty.close(cleanup, expected_exit=0)

    record(
        "default-off-and-empty-bus-se15-preservation",
        legacy_profile_id=hex(GENI_LEGACY_PROFILE_ID),
        empty_profile_id=hex(GENI_EMPTY_PROFILE_ID),
    )

    # ------------------------------------------------------------------
    # Gate 2..6: Main bare-metal AArch64 quad TFA9894 run + snapshot save
    # ------------------------------------------------------------------
    quad_mig = out / "tfa9894-quad.mig"
    vm_src = ShortQmpVm(
        qemu,
        "tb371fc,ufs-enabled=off,tfa9894-reference=on",
        out / "quad-source",
        "quad-source",
        bin_path=quad_bin,
    )
    try:
        assert vm_src.qom_get("/machine", "tfa9894-reference") is True
        try:
            vm_src.cmd(
                "qom-set",
                {
                    "path": "/machine",
                    "property": "tfa9894-reference",
                    "value": False,
                },
            )
            raise AssertionError("qom-set after init must fail")
        except RuntimeError as exc:
            assert "fixed after machine creation" in str(exc), exc

        assert (
            vm_src.qom_get("/machine/geni-i2c-se15", "profile")
            == "tfa9894-bus-v1"
        )
        assert (
            vm_src.qom_get("/machine/geni-i2c-se15", "reference-identity")
            == GENI_TFA_PROFILE_ID
        )
        assert vm_src.qom_get("/machine/geni-i2c-se15", "attached-slaves") == 4

        cold_qom = snapshot_quad_qom(vm_src)
        for key, q in cold_qom.items():
            assert q == {
                "revision": TFA_REVISION,
                "sys-control0": 0x0001,
                "sys-control1": 0x0000,
                "sys-control2": 0x0800,
                "status-flags0": 0x201D,
                "status-flags4": 0x0000,
                "manstate": 0,
                "r25c-mohm": TFA_R25C_MOHM,
                "i2c-tx-count": 0,
                "i2c-rx-count": 0,
                "register-writes": 0,
                "software-resets": 0,
                "hardware-resets": 0,
                "synthetic-reference-only": True,
                "analog-audio-modeled": False,
                "dsp-firmware-modeled": False,
                "in-reset": False,
                "i2c-ready": True,
                "powerdown": True,
                "amp-enabled": False,
                "configured": False,
            }, (key, q)
        record(
            "qom-property-immutability-and-cold-por-contract",
            se15_profile_id=hex(GENI_TFA_PROFILE_ID),
        )

        # Execute Phase 1 on CPU0
        vm_src.cmd("cont")
        vm_src.wait_mailbox_magic(0x54464131)
        vm_src.cmd("stop")

        hdr = vm_src.read_ram_words(MAILBOX_ADDR, 4)
        assert hdr[0] == 0x54464131, hex(hdr[0])
        p1_count = hdr[1]
        assert p1_count == 88, p1_count
        vals = list(vm_src.read_ram_words(MAILBOX_ADDR + 0x10, p1_count))
        idx = 0

        def take(n: int) -> list[int]:
            nonlocal idx
            chunk = vals[idx:idx + n]
            assert len(chunk) == n
            idx += n
            return chunk

        # Section A: Quad REV=0x1a94, POR, burst, isolation, RO, 0x38 NACK
        for addr, _, _, _ in QUAD_MAP:
            c = take(7)
            exp_a = [
                0x08000001, 0x1A94, 0x08000001, 0x1A94,
                0x0001, 0x0800, 0x1F40,
            ]
            assert c == exp_a, (hex(addr), c)
        assert take(3) == [1, 0x21AA, 0x22BB]
        for chip_idx, (addr, _, _, _) in enumerate(QUAD_MAP, start=1):
            base_w = (chip_idx << 12) | addr
            offs = (0, 0x100, 0x200, 0x300, 0x400, 0x500)
            expected_6 = [base_w + off for off in offs]
            assert take(6) == expected_6, hex(addr)
        assert take(4) == [0x1A94, 0x1F40, 0x408, 0x408]
        record(
            "quad-geni-se15-addressing-rev-0x1a94-isolation-and-0x38-nack",
            verified_addresses=["0x34", "0x35", "0x36", "0x37"],
            unmapped_nack_address="0x38",
        )

        # Section B verification: MANSTATE 0 -> 1 -> 6 -> 9 & I2CR soft reset
        sec_b = take(16)
        assert sec_b == [
            0x0000, 0x201D,          # PWDN=1 -> MANSTATE=0
            0x0008, 0x205F,          # PWDN=0, MANSCONF=0 -> MANSTATE=1
            0x0030, 0x205F,          # PWDN=0, MANSCONF=1, AMPE=0 -> MANSTATE=6
            0x0048, 0x385F, 0x004F,  # PWDN=0, MANSCONF=1, AMPE=1 -> MANSTATE=9
            0x0001, 0x0000, 0x0800, 0x0000, 0x0003, 0x0000,
            0x2235,                  # 0x35 unaffected
        ], [hex(x) for x in sec_b]
        record(
            "tfa2-manstate-0-1-6-9-status-flags-and-i2cr-soft-reset",
            manstate_sequence=[0, 1, 6, 9, 0],
        )

        # Section C verification: TLMM GPIO 115/117/118/116 active-high reset
        sec_c = take(13)
        assert sec_c == [
            0x408, 0x408,            # 0x34 read & write NACK while GPIO115=1
            0xA035, 0xA036, 0xA037,  # 0x35..0x37 unaffected
            0x08000001, 0x1A94, 0x0000, 0x0800,  # 0x34 POR
            0x408, 0x0000,           # GPIO117 -> 0x35 NACK & POR
            0x408, 0x0000,           # GPIO118 -> 0x36 NACK & POR
        ], [hex(x) for x in sec_c]
        assert idx == p1_count
        record(
            "tlmm-gpio-115-117-118-116-active-high-hardware-reset-gate",
            gpio_mapping={"0x34": 115, "0x35": 117, "0x36": 118, "0x37": 116},
        )

        # Verify heterogeneous pre-migration QOM state and save snapshot
        pre_mig_qom = snapshot_quad_qom(vm_src)
        assert pre_mig_qom["0x34"]["manstate"] == 9
        assert pre_mig_qom["0x34"]["amp-enabled"] is True
        assert pre_mig_qom["0x34"]["in-reset"] is False
        assert pre_mig_qom["0x34"]["software-resets"] == 1
        assert pre_mig_qom["0x34"]["hardware-resets"] == 1

        assert pre_mig_qom["0x35"]["manstate"] == 6
        assert pre_mig_qom["0x35"]["configured"] is True
        assert pre_mig_qom["0x35"]["amp-enabled"] is False
        assert pre_mig_qom["0x35"]["in-reset"] is False
        assert pre_mig_qom["0x35"]["hardware-resets"] == 1

        assert pre_mig_qom["0x36"]["manstate"] == 1
        assert pre_mig_qom["0x36"]["powerdown"] is False
        assert pre_mig_qom["0x36"]["configured"] is False
        assert pre_mig_qom["0x36"]["in-reset"] is False
        assert pre_mig_qom["0x36"]["hardware-resets"] == 1

        assert pre_mig_qom["0x37"]["manstate"] == 0
        assert pre_mig_qom["0x37"]["in-reset"] is True
        assert pre_mig_qom["0x37"]["i2c-ready"] is False
        assert pre_mig_qom["0x37"]["hardware-resets"] == 1

        vm_src.cmd("migrate", file_uri_args(quad_mig))
        vm_src.wait_migration_done()
        mig_sha = sha256_file(quad_mig)
        record(
            "vmstate-snapshot-save-with-heterogeneous-quad-and-gpio-reset",
            stream_bytes=quad_mig.stat().st_size,
            stream_sha256=mig_sha,
        )
    finally:
        vm_src.close(cleanup, expected_exit=0)

    # ------------------------------------------------------------------
    # Gate 7: Restore VMState snapshot and verify guest execution
    # ------------------------------------------------------------------
    vm_dst = ShortQmpVm(
        qemu,
        "tb371fc,ufs-enabled=off,tfa9894-reference=on",
        out / "quad-target",
        "quad-target",
        incoming_defer=True,
    )
    try:
        vm_dst.cmd("migrate-incoming", file_uri_args(quad_mig))
        vm_dst.wait_incoming_done()
        assert sha256_file(quad_mig) == mig_sha
        # While paused after incoming migration, verify QOM and RAM match
        post_load_qom = snapshot_quad_qom(vm_dst)
        assert post_load_qom == pre_mig_qom, (post_load_qom, pre_mig_qom)
        assert vm_dst.read_ram_words(MAILBOX_ADDR, 4) == (
            0x54464131, p1_count, 0, 0
        )
        vm_dst.write_ram_u32_gdb(MAILBOX_ADDR + 12, 1)

        vm_dst.cmd("cont")
        vm_dst.wait_mailbox_magic(0x54464132)
        vm_dst.cmd("stop")

        hdr2 = vm_dst.read_ram_words(MAILBOX_ADDR, 4)
        total_words = hdr2[2]
        assert total_words == p1_count + 16, (total_words, p1_count)
        sec_e = list(
            vm_dst.read_ram_words(MAILBOX_ADDR + 0x10 + p1_count * 4, 16)
        )
        assert sec_e == [
            0x0048, 0x385F, 0x34AA, 0x1122,  # 0x34 Operating state preserved
            0x0030, 0x35BB, 0x3344,          # 0x35 Configured state preserved
            0x0008, 0x36CC, 0x5566,          # 0x36 Wait-for-source preserved
            0x408,  # 0x37 STILL NACKs in GPIO116 reset
            0x08000001, 0x1A94, 0x0001, 0x0800, 0x0000,  # 0x37 POR
        ], [hex(x) for x in sec_e]

        final_qom = snapshot_quad_qom(vm_dst)
        assert final_qom["0x37"]["in-reset"] is False
        assert final_qom["0x37"]["i2c-ready"] is True
        record(
            "vmstate-snapshot-restore-and-guest-post-migration-execution",
            post_migration_words=len(sec_e),
        )
    finally:
        vm_dst.close(cleanup, expected_exit=0)

    # ------------------------------------------------------------------
    # Gate 8: Bidirectional flag mismatch & corrupted VMState rejection
    # ------------------------------------------------------------------
    rejections = []
    rejections.append(
        expect_rejected_incoming(
            qemu,
            "tb371fc,ufs-enabled=off",
            quad_mig,
            out / "reject-on-to-off",
            "reject-on-to-off",
            "load of migration failed: Invalid argument",
            cleanup,
        )
    )
    rejections.append(
        expect_rejected_incoming(
            qemu,
            "tb371fc,ufs-enabled=off,geni-i2c-enabled=on",
            quad_mig,
            out / "reject-on-to-empty-gi22",
            "reject-on-to-empty-gi22",
            "qcom-sm8250-geni-i2c: invalid migration profile",
            cleanup,
        )
    )
    rejections.append(
        expect_rejected_incoming(
            qemu,
            "tb371fc,ufs-enabled=off,tfa9894-reference=on",
            off_mig,
            out / "reject-off-to-on",
            "reject-off-to-on",
            "qcom-sm8250-geni-i2c: invalid migration profile",
            cleanup,
        )
    )

    # Corrupt read-only REVISIONNUMBER (0x1a94 -> 0x1a95) in stream
    corrupted_mig = out / "tfa9894-corrupted.mig"
    raw_bytes = bytearray(quad_mig.read_bytes())
    # Locate profile 0x54463934 ("TF94") + addr + 3 bools + regs[0..3]
    needle = b"\x54\x46\x39\x34"
    pos = raw_bytes.find(needle)
    assert pos >= 0, "Missing TFA9894_PROFILE_ID in migration stream"
    # After 4B profile + 1B I2CSlave.address + 3B wire_out/wire_oe/in_reset,
    # regs[0..3] are big-endian uint16; regs[3] is at offset +14.
    rev_off = pos + 14
    got_rev = raw_bytes[rev_off:rev_off + 2]
    assert got_rev == b"\x1a\x94", got_rev.hex()
    raw_bytes[rev_off + 1] = 0x95
    corrupted_mig.write_bytes(bytes(raw_bytes))

    rejections.append(
        expect_rejected_incoming(
            qemu,
            "tb371fc,ufs-enabled=off,tfa9894-reference=on",
            corrupted_mig,
            out / "reject-corrupted-ro-reg",
            "reject-corrupted-ro-reg",
            "tfa9894-reference: invalid migration state",
            cleanup,
        )
    )
    record(
        "vmstate-bidirectional-flag-mismatch-and-corrupted-stream-rejection",
        rejected_cases=rejections,
    )

    binary_unchanged = sha256_file(qemu) == qemu_before_sha
    assert binary_unchanged
    assert len(checks) == EXPECTED_CHECKS
    return {
        "schema": SCHEMA,
        "passed": True,
        "check_count": len(checks),
        "checks": checks,
        "cleanup": cleanup,
        "qemu_sha256": qemu_before_sha,
        "binary_unchanged": binary_unchanged,
        "guest_cpu_executed": True,
        "synthetic_reference_only": True,
        "analog_audio_modeled": False,
        "dsp_firmware_modeled": False,
    }


def main() -> int:
    precache = os.environ.get("QEMU_TEST_PRECACHE")
    if precache:
        Path(precache).parent.mkdir(parents=True, exist_ok=True)
        Path(precache).touch()
        return 0

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--qemu", default=os.environ.get("QEMU_TEST_QEMU_BINARY")
    )
    parser.add_argument("--out", default=None)
    args, _ = parser.parse_known_args()

    if not args.qemu:
        raise SystemExit("Specify --qemu or set QEMU_TEST_QEMU_BINARY")

    tap_mode = args.out is None
    started = time.monotonic()

    if tap_mode:
        with tempfile.TemporaryDirectory(
            dir="/tmp", prefix="tfa_out_"
        ) as tmp_out:
            report = run_all_checks(args.qemu, Path(tmp_out))
            print("TAP version 13")
            print(f"1..{report['check_count']}")
            for idx, chk in enumerate(report["checks"], start=1):
                print(f"ok {idx} - {chk['name']}")
        return 0

    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    report: dict = {
        "schema": SCHEMA,
        "passed": False,
        "started_utc": datetime.datetime.now(
            datetime.timezone.utc
        ).isoformat(),
        "checks": [],
        "guest_cpu_executed": True,
        "synthetic_reference_only": True,
        "analog_audio_modeled": False,
        "dsp_firmware_modeled": False,
    }
    try:
        report.update(run_all_checks(args.qemu, out))
    except BaseException:
        report["passed"] = False
        report["failure"] = traceback.format_exc()
    report["elapsed_seconds"] = round(time.monotonic() - started, 6)
    report["check_count"] = len(report["checks"])
    (out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    print(
        json.dumps({
            k: report.get(k)
            for k in ("passed", "check_count", "elapsed_seconds", "failure")
        }),
        flush=True,
    )
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
