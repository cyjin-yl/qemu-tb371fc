#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""AArch64 bare-metal TCG and VMState gate for NB7VPQ904M on SE15 (standalone & quad TFA9894 coexistence)."""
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
import tempfile
import time
import traceback

if not __debug__:
    raise SystemExit("Acceptance requires assertions; do not use Python -O.")

SCHEMA = "tb371fc-nb7vpq904m-reference-v1"
EXPECTED_CHECKS = 8
GENI_LEGACY_PROFILE_ID = 0x47493231
GENI_EMPTY_PROFILE_ID = 0x47493232
GENI_TFA_PROFILE_ID = 0x47493238
GENI_NB7_PROFILE_ID = 0x47493241
GENI_SE15_COEXIST_PROFILE_ID = 0x47493242
NB7_PROFILE_ID = 0x4E423739  # "NB79"
NB7_I2C_ADDR = 0x1C
NB7_CHIP_VERSION = 0x01
NB7_GEN_DEV_SET_POR = 0xFB
NB7_AUX_CC_POR = 0x02
TFA_REVISION = 0x1A94

MAILBOX_ADDR = 0x81000000
ENTRY_ADDR = 0x80200000

COMMON_SE15_ASM = r"""
geni_se15_init:
    /* Enable GCC wrap2_s1 + wrap2_m_ahb + wrap2_s_ahb votes at 0x00152010 */
    movz x18, #0x2010
    movk x18, #0x0015, lsl #16
    ldr w0, [x18]
    mov w1, #0x26
    orr w0, w0, w1
    str w0, [x18]
    dsb sy

    /* Configure GENI SE15 (x19 = 0x00884000) in FIFO mode */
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

/* w0 = addr, w1 = reg, w2 = val8 -> returns post-transfer M_STATUS in w0 */
nb7_write8:
    mvn w3, wzr
    str w3, [x19, #0x618]
    mov w3, #2
    str w3, [x19, #0x26c]
    lsl w3, w0, #9
    movz w4, #0x0800, lsl #16
    orr w3, w3, w4
    str w3, [x19, #0x600]
    dsb sy
    ldr w4, [x19, #0x610]
    movz w5, #0x043c
    tst w4, w5
    b.ne 32f
    and w3, w1, #0xff
    and w5, w2, #0xff
    orr w3, w3, w5, lsl #8
    str w3, [x19, #0x700]
    dsb sy
31: ldr w4, [x19, #0x610]
    movz w5, #0x043d
    tst w4, w5
    b.eq 31b
32: mvn w3, wzr
    str w3, [x19, #0x618]
    dsb sy
    mov w0, w4
    ret

/* Combined opcode=3: w0 = addr, w1 = reg -> w0 = post-drain M_STATUS, w1 = val8 */
nb7_read8:
    mvn w2, wzr
    str w2, [x19, #0x618]
    mov w2, #1
    str w2, [x19, #0x26c]
    mov w2, #1
    str w2, [x19, #0x270]
    lsl w2, w0, #9
    movz w3, #0x1800, lsl #16
    orr w2, w2, w3
    str w2, [x19, #0x600]
    dsb sy
    ldr w4, [x19, #0x610]
    movz w5, #0x043c
    tst w4, w5
    b.ne 35f
    and w2, w1, #0xff
    str w2, [x19, #0x700]
    dsb sy
34: ldr w4, [x19, #0x610]
    movz w5, #0x043d
    tst w4, w5
    b.eq 34b
    movz w5, #0x043c
    tst w4, w5
    b.ne 35f
    ldr w6, [x19, #0x804]
    ldr w6, [x19, #0x780]
    and w1, w6, #0xff
    ldr w4, [x19, #0x610]
    mvn w2, wzr
    str w2, [x19, #0x618]
    dsb sy
    mov w0, w4
    ret
35: mov w1, #0xff
    mvn w2, wzr
    str w2, [x19, #0x618]
    dsb sy
    mov w0, w4
    ret

/* Split opcode=1 (1B pointer + STOP) then opcode=2 (1B read) */
nb7_split_read8:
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
36: ldr w4, [x19, #0x610]
    movz w5, #0x043d
    tst w4, w5
    b.eq 36b
    mvn w2, wzr
    str w2, [x19, #0x618]

    mov w2, #1
    str w2, [x19, #0x270]
    lsl w2, w7, #9
    movz w3, #0x1000, lsl #16
    orr w2, w2, w3
    str w2, [x19, #0x600]
    dsb sy
37: ldr w4, [x19, #0x610]
    movz w5, #0x043d
    tst w4, w5
    b.eq 37b
    ldr w6, [x19, #0x804]
    ldr w6, [x19, #0x780]
    and w1, w6, #0xff
    ldr w4, [x19, #0x610]
    mvn w2, wzr
    str w2, [x19, #0x618]
    dsb sy
    mov w0, w4
    ret

/* Combined opcode=3 sequential 2B read: w0 = addr, w1 = reg -> w0 = status, w1 = b0 | (b1<<8) */
nb7_read16_seq:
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
    b.ne 39f
    and w2, w1, #0xff
    str w2, [x19, #0x700]
    dsb sy
38: ldr w4, [x19, #0x610]
    movz w5, #0x043d
    tst w4, w5
    b.eq 38b
    movz w5, #0x043c
    tst w4, w5
    b.ne 39f
    ldr w6, [x19, #0x804]
    ldr w6, [x19, #0x780]
    uxth w1, w6
    ldr w4, [x19, #0x610]
    mvn w2, wzr
    str w2, [x19, #0x618]
    dsb sy
    mov w0, w4
    ret
39: movz w1, #0xffff
    mvn w2, wzr
    str w2, [x19, #0x618]
    dsb sy
    mov w0, w4
    ret

/* TFA9894 16-bit big-endian write: w0 = addr, w1 = reg, w2 = word16 -> w0 = status */
tfa_write16:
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
    b.ne 42f
    and w3, w1, #0xff
    lsr w5, w2, #8
    and w5, w5, #0xff
    orr w3, w3, w5, lsl #8
    and w5, w2, #0xff
    orr w3, w3, w5, lsl #16
    str w3, [x19, #0x700]
    dsb sy
41: ldr w4, [x19, #0x610]
    movz w5, #0x043d
    tst w4, w5
    b.eq 41b
42: mvn w3, wzr
    str w3, [x19, #0x618]
    dsb sy
    mov w0, w4
    ret

/* TFA9894 16-bit big-endian read: w0 = addr, w1 = reg -> w0 = status, w1 = word16 */
tfa_read16:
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
    b.ne 45f
    and w2, w1, #0xff
    str w2, [x19, #0x700]
    dsb sy
44: ldr w4, [x19, #0x610]
    movz w5, #0x043d
    tst w4, w5
    b.eq 44b
    movz w5, #0x043c
    tst w4, w5
    b.ne 45f
    ldr w6, [x19, #0x804]
    ldr w6, [x19, #0x780]
    rev16 w1, w6
    uxth w1, w1
    ldr w4, [x19, #0x610]
    mvn w2, wzr
    str w2, [x19, #0x618]
    dsb sy
    mov w0, w4
    ret
45: movz w1, #0xffff
    mvn w2, wzr
    str w2, [x19, #0x618]
    dsb sy
    mov w0, w4
    ret
"""

EMPTY_PROBE_ASM = r"""
.section .text
.global _start
_start:
    msr daifset, #15
    movz x19, #0x4000
    movk x19, #0x0088, lsl #16
    movz x20, #0x0000
    movk x20, #0x8100, lsl #16
    bl geni_se15_init

    mov w0, #0x1c
    mov w1, #0x17
    bl nb7_read8
    str w0, [x20, #4]

    movz w9, #0x4d50
    movk w9, #0x454d, lsl #16
    dsb sy
    str w9, [x20, #0]
    dsb sy
1:  wfi
    b 1b
""" + COMMON_SE15_ASM

STANDALONE_NB7_ASM = r"""
.section .text
.global _start
_start:
    msr daifset, #15
    movz x19, #0x4000
    movk x19, #0x0088, lsl #16
    movz x20, #0x0000
    movk x20, #0x8100, lsl #16
    add x21, x20, #0x10
    bl geni_se15_init

    /* --- Section A: POR defaults, split read, RO & boundary checks --- */
    mov w0, #0x1c
    mov w1, #0x00
    bl nb7_read8
    bl emit_pair       /* [0..1]: status=1, GEN_DEV_SET=0xfb */

    mov w0, #0x1c
    mov w1, #0x09
    bl nb7_read8
    bl emit_pair       /* [2..3]: status=1, AUX_CC=0x02 */

    mov w0, #0x1c
    mov w1, #0x17
    bl nb7_split_read8
    bl emit_pair       /* [4..5]: status=1, CHIP_VERSION=0x01 */

    mov w0, #0x1c
    mov w1, #0x0a
    bl nb7_read8
    bl emit_pair       /* [6..7]: status=1, reserved 0x0a=0x00 */

    /* Attempt write to RO 0x17 & reserved 0x0a -> remain unchanged */
    mov w0, #0x1c
    mov w1, #0x17
    mov w2, #0xaa
    bl nb7_write8
    mov w1, w0
    bl emit_val        /* [8]: status=1 */
    mov w0, #0x1c
    mov w1, #0x17
    bl nb7_read8
    bl emit_val        /* [9]: still 0x01 */

    mov w0, #0x1c
    mov w1, #0x0a
    mov w2, #0x55
    bl nb7_write8
    mov w1, w0
    bl emit_val        /* [10]: status=1 */
    mov w0, #0x1c
    mov w1, #0x0a
    bl nb7_read8
    bl emit_val        /* [11]: still 0x00 */

    /* Out-of-range reg 0x20 (> max_register 0x1f) must NACK (0x408) */
    mov w0, #0x1c
    mov w1, #0x20
    bl nb7_read8
    mov w1, w0
    bl emit_val        /* [12]: 0x408 */
    mov w0, #0x1c
    mov w1, #0x20
    mov w2, #0x11
    bl nb7_write8
    mov w1, w0
    bl emit_val        /* [13]: 0x408 */

    /* Unattached 0x34 (TFA off) and 0x1d must NACK (0x408) */
    mov w0, #0x34
    mov w1, #0x03
    bl tfa_read16
    mov w1, w0
    bl emit_val        /* [14]: 0x408 */
    mov w0, #0x1d
    mov w1, #0x00
    bl nb7_read8
    mov w1, w0
    bl emit_val        /* [15]: 0x408 */

    /* --- Section B: Linux 6.12 nb7vpq904m.c mode programming --- */
    /* 1. TYPEC_STATE_USB (normal, CHNC+CHND): 0x00=0xcb, AUX=0x02 */
    mov w0, #0x1c
    mov w1, #0x00
    mov w2, #0xcb
    bl nb7_write8
    mov w1, w0
    bl emit_val        /* [16]: 1 */

    /* 2. TYPEC_DP_STATE_C (4-lane DP, reverse): 0x00=0xf5, AUX=0x01 */
    mov w0, #0x1c
    mov w1, #0x09
    mov w2, #0x01
    bl nb7_write8
    mov w0, #0x1c
    mov w1, #0x00
    mov w2, #0xf5
    bl nb7_write8
    mov w0, #0x1c
    mov w1, #0x00
    bl nb7_read8
    bl emit_val        /* [17]: 0xf5 */

    /* 3. Standby toggle (CHIP_EN=0 -> 0xf2) then TYPEC_DP_STATE_D (DP_CC1 -> 0xf3, AUX=0x00) */
    mov w0, #0x1c
    mov w1, #0x00
    mov w2, #0xf2
    bl nb7_write8
    mov w0, #0x1c
    mov w1, #0x00
    bl nb7_read8
    bl emit_val        /* [18]: 0xf2 */

    mov w0, #0x1c
    mov w1, #0x09
    mov w2, #0x00
    bl nb7_write8
    mov w0, #0x1c
    mov w1, #0x00
    mov w2, #0xf3
    bl nb7_write8

    /* Program all 4 channels (EQ, OUT_COMP, FLAT_GAIN, LOSS_MATCH) */
    /* CHNA: 0x01=0x08, 0x02=0x06, 0x18=0x03, 0x19=0x01 */
    mov w0, #0x1c
    mov w1, #0x01
    mov w2, #0x08
    bl nb7_write8
    mov w0, #0x1c
    mov w1, #0x02
    mov w2, #0x06
    bl nb7_write8
    mov w0, #0x1c
    mov w1, #0x18
    mov w2, #0x03
    bl nb7_write8
    mov w0, #0x1c
    mov w1, #0x19
    mov w2, #0x01
    bl nb7_write8

    /* CHNB: 0x03=0x08, 0x04=0x06, 0x1a=0x01, 0x1b=0x03 */
    mov w0, #0x1c
    mov w1, #0x03
    mov w2, #0x08
    bl nb7_write8
    mov w0, #0x1c
    mov w1, #0x04
    mov w2, #0x06
    bl nb7_write8
    mov w0, #0x1c
    mov w1, #0x1a
    mov w2, #0x01
    bl nb7_write8
    mov w0, #0x1c
    mov w1, #0x1b
    mov w2, #0x03
    bl nb7_write8

    /* CHNC: 0x05=0x08, 0x06=0x06, 0x1c=0x01, 0x1d=0x03 */
    mov w0, #0x1c
    mov w1, #0x05
    mov w2, #0x08
    bl nb7_write8
    mov w0, #0x1c
    mov w1, #0x06
    mov w2, #0x06
    bl nb7_write8
    mov w0, #0x1c
    mov w1, #0x1c
    mov w2, #0x01
    bl nb7_write8
    mov w0, #0x1c
    mov w1, #0x1d
    mov w2, #0x03
    bl nb7_write8

    /* CHND: 0x07=0x0c, 0x08=0x06, 0x1e=0x02, 0x1f=0x03 */
    mov w0, #0x1c
    mov w1, #0x07
    mov w2, #0x0c
    bl nb7_write8
    mov w0, #0x1c
    mov w1, #0x08
    mov w2, #0x06
    bl nb7_write8
    mov w0, #0x1c
    mov w1, #0x1e
    mov w2, #0x02
    bl nb7_write8
    mov w0, #0x1c
    mov w1, #0x1f
    mov w2, #0x03
    bl nb7_write8

    /* Sequential 2B read at 0x1e..0x1f -> 0x0302 (tests max_register=0x1f EOF boundary) */
    mov w0, #0x1c
    mov w1, #0x1e
    bl nb7_read16_seq
    bl emit_pair       /* [19..20]: status=1, val=0x0302 */

    /* Record Phase 1 word count (21) and publish magic 0x4e423731 ("NB71") */
    sub x9, x21, x20
    sub x9, x9, #0x10
    lsr w9, w9, #2
    str w9, [x20, #4]
    str wzr, [x20, #12]
    movz w9, #0x3731
    movk w9, #0x4e42, lsl #16
    dsb sy
    str w9, [x20, #0]
    dsb sy

10: ldr w10, [x20, #12]
    cbnz w10, 11f
    yield
    b 10b
11: dsb sy

    /* --- Phase 2 (post-migration): read back registers on target VM --- */
    mov w0, #0x1c
    mov w1, #0x00
    bl nb7_read8
    bl emit_pair       /* status=1, 0xf3 */

    mov w0, #0x1c
    mov w1, #0x07
    bl nb7_read8
    bl emit_val        /* 0x0c */

    mov w0, #0x1c
    mov w1, #0x09
    bl nb7_read8
    bl emit_val        /* 0x00 */

    mov w0, #0x1c
    mov w1, #0x17
    bl nb7_read8
    bl emit_val        /* 0x01 */

    mov w0, #0x1c
    mov w1, #0x18
    bl nb7_read16_seq
    bl emit_pair       /* status=1, 0x0103 (0x18=0x03, 0x19=0x01) */

    mov w0, #0x1c
    mov w1, #0x1e
    bl nb7_read16_seq
    bl emit_pair       /* status=1, 0x0302 (0x1e=0x02, 0x1f=0x03) */

    sub x9, x21, x20
    sub x9, x9, #0x10
    lsr w9, w9, #2
    str w9, [x20, #8]
    movz w9, #0x3732
    movk w9, #0x4e42, lsl #16
    dsb sy
    str w9, [x20, #0]
    dsb sy
12: wfi
    b 12b
""" + COMMON_SE15_ASM

COEXIST_SE15_ASM = r"""
.section .text
.global _start
_start:
    msr daifset, #15
    movz x19, #0x4000
    movk x19, #0x0088, lsl #16
    movz x20, #0x0000
    movk x20, #0x8100, lsl #16
    add x21, x20, #0x10
    bl geni_se15_init

    /* --- Interleaved NB7VPQ904M (0x1c) + Quad TFA9894 (0x34..0x37) on SE15 --- */
    mov w0, #0x1c
    mov w1, #0x17
    bl nb7_read8
    bl emit_pair       /* [0..1]: status=1, CHIP_VERSION=0x01 */

    mov w22, #0x34
1:  mov w0, w22
    mov w1, #0x03
    bl tfa_read16
    bl emit_pair       /* [2..9]: 4x (status=1, REV=0x1a94) */
    add w22, w22, #1
    cmp w22, #0x38
    b.lo 1b

    /* Configure NB7VPQ904M to 4-lane DP reverse: 0x00=0xf5, 0x09=0x01, 0x18=0x02, 0x1f=0x03 */
    mov w0, #0x1c
    mov w1, #0x00
    mov w2, #0xf5
    bl nb7_write8
    mov w0, #0x1c
    mov w1, #0x09
    mov w2, #0x01
    bl nb7_write8
    mov w0, #0x1c
    mov w1, #0x18
    mov w2, #0x02
    bl nb7_write8
    mov w0, #0x1c
    mov w1, #0x1f
    mov w2, #0x03
    bl nb7_write8

    /* Drive 0x34 to MANSTATE=9, 0x35 to MANSTATE=6, 0x36 to MANSTATE=9 */
    mov w0, #0x34
    mov w1, #0x01
    mov w2, #0x0004
    bl tfa_write16
    mov w0, #0x34
    mov w1, #0x00
    mov w2, #0x0008
    bl tfa_write16
    mov w0, #0x34
    mov w1, #0x40
    movz w2, #0x34cc
    bl tfa_write16

    mov w0, #0x35
    mov w1, #0x01
    mov w2, #0x0004
    bl tfa_write16
    mov w0, #0x35
    mov w1, #0x00
    mov w2, #0x0000
    bl tfa_write16
    mov w0, #0x35
    mov w1, #0x40
    movz w2, #0x35dd
    bl tfa_write16

    mov w0, #0x36
    mov w1, #0x01
    mov w2, #0x0004
    bl tfa_write16
    mov w0, #0x36
    mov w1, #0x00
    mov w2, #0x0008
    bl tfa_write16
    mov w0, #0x36
    mov w1, #0x40
    movz w2, #0x36ee
    bl tfa_write16

    /* Read 0x34 MANSTATE=9 (0x0048) and NB7 0x00 (0xf5) interleaved */
    mov w0, #0x34
    mov w1, #0x14
    bl tfa_read16
    bl emit_val        /* [10]: 0x0048 */
    mov w0, #0x1c
    mov w1, #0x00
    bl nb7_read8
    bl emit_val        /* [11]: 0xf5 */

    /* Assert TLMM GPIO115 (reset 0x34) HIGH -> 0x34 NACKs, NB7 0x1c & 0x35 stay ACK! */
    movz x0, #0x3000
    movk x0, #0x0f97, lsl #16
    mov w1, #1
    bl tlmm_drive

    mov w0, #0x34
    mov w1, #0x03
    bl tfa_read16
    mov w1, w0
    bl emit_val        /* [12]: 0x408 (0x34 in reset) */

    mov w0, #0x1c
    mov w1, #0x00
    bl nb7_read8
    bl emit_pair       /* [13..14]: status=1, 0xf5 (NB7 unaffected!) */

    mov w0, #0x35
    mov w1, #0x40
    bl tfa_read16
    bl emit_val        /* [15]: 0x35dd (0x35 unaffected!) */

    /* Release GPIO115 LOW -> 0x34 returns to POR while NB7 stays 0xf5 */
    movz x0, #0x3000
    movk x0, #0x0f97, lsl #16
    mov w1, #0
    bl tlmm_drive

    mov w0, #0x34
    mov w1, #0x40
    bl tfa_read16
    bl emit_val        /* [16]: 0x0000 (0x34 POR) */
    mov w0, #0x1c
    mov w1, #0x1f
    bl nb7_read8
    bl emit_val        /* [17]: 0x03 (NB7 intact) */

    /* Unmapped 0x1d and 0x38 NACK */
    mov w0, #0x1d
    mov w1, #0x00
    bl nb7_read8
    mov w1, w0
    bl emit_val        /* [18]: 0x408 */
    mov w0, #0x38
    mov w1, #0x03
    bl tfa_read16
    mov w1, w0
    bl emit_val        /* [19]: 0x408 */

    /* Hold 0x37 in active-high TLMM GPIO116 reset across migration */
    movz x0, #0x4000
    movk x0, #0x0f97, lsl #16
    mov w1, #1
    bl tlmm_drive

    /* Record Phase 1 word count (20) and publish magic 0x434f5831 ("COX1") */
    sub x9, x21, x20
    sub x9, x9, #0x10
    lsr w9, w9, #2
    str w9, [x20, #4]
    str wzr, [x20, #12]
    movz w9, #0x5831
    movk w9, #0x434f, lsl #16
    dsb sy
    str w9, [x20, #0]
    dsb sy

20: ldr w10, [x20, #12]
    cbnz w10, 21f
    yield
    b 20b
21: dsb sy

    /* --- Phase 2 (post-migration on target VM): verify all 5 slaves --- */
    mov w0, #0x1c
    mov w1, #0x00
    bl nb7_read8
    bl emit_pair       /* status=1, 0xf5 */
    mov w0, #0x1c
    mov w1, #0x09
    bl nb7_read8
    bl emit_val        /* 0x01 */
    mov w0, #0x1c
    mov w1, #0x18
    bl nb7_read8
    bl emit_val        /* 0x02 */
    mov w0, #0x1c
    mov w1, #0x1f
    bl nb7_read8
    bl emit_val        /* 0x03 */

    mov w0, #0x34
    mov w1, #0x14
    bl tfa_read16
    bl emit_val        /* 0x0000 (POR) */
    mov w0, #0x35
    mov w1, #0x14
    bl tfa_read16
    bl emit_val        /* 0x0030 (MANSTATE=6) */
    mov w0, #0x35
    mov w1, #0x40
    bl tfa_read16
    bl emit_val        /* 0x35dd */
    mov w0, #0x36
    mov w1, #0x14
    bl tfa_read16
    bl emit_val        /* 0x0048 (MANSTATE=9) */
    mov w0, #0x36
    mov w1, #0x40
    bl tfa_read16
    bl emit_val        /* 0x36ee */

    /* 0x37 still NACKs in GPIO116 reset */
    mov w0, #0x37
    mov w1, #0x03
    bl tfa_read16
    mov w1, w0
    bl emit_val        /* 0x408 */

    /* Release GPIO116 -> 0x37 responds with REV=0x1a94 */
    movz x0, #0x4000
    movk x0, #0x0f97, lsl #16
    mov w1, #0
    bl tlmm_drive

    mov w0, #0x37
    mov w1, #0x03
    bl tfa_read16
    bl emit_pair       /* status=1, 0x1a94 */

    sub x9, x21, x20
    sub x9, x9, #0x10
    lsr w9, w9, #2
    str w9, [x20, #8]
    movz w9, #0x5832
    movk w9, #0x434f, lsl #16
    dsb sy
    str w9, [x20, #0]
    dsb sy
22: wfi
    b 22b
""" + COMMON_SE15_ASM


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
        ["aarch64-linux-gnu-readelf", "-r", str(obj_path)],
        text=True,
        env={**os.environ, "LC_ALL": "C"},
    )
    assert "There are no relocations" in relocs, relocs
    return bin_path


class ShortQmpVm:
    """QEMU wrapper using a short /tmp/nb7_* AF_UNIX socket."""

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
        self.sock_dir = tempfile.TemporaryDirectory(dir="/tmp", prefix="nb7_")
        self.sock_path = Path(self.sock_dir.name) / "q.s"
        self.gdb_path = Path(self.sock_dir.name) / "g.s"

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
                    f"QMP EOF on {self.label} ({execute}): {self.stderr_text()}"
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

    def qom_set(self, path: str, prop: str, value):
        return self.cmd("qom-set", {"path": path, "property": prop, "value": value})

    def read_ram_words(self, addr: int, count: int) -> tuple[int, ...]:
        dump = self.log_dir / "ram_dump.bin"
        self.cmd("pmemsave", {"val": addr, "size": count * 4, "filename": str(dump)})
        raw = dump.read_bytes()
        assert len(raw) == count * 4, len(raw)
        return struct.unpack(f"<{count}I", raw)

    def wait_mailbox_magic(self, expected_magic: int, timeout: float = 20.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            magic = self.read_ram_words(MAILBOX_ADDR, 1)[0]
            if magic == expected_magic:
                return
            time.sleep(0.01)
        got = self.read_ram_words(MAILBOX_ADDR, 8)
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


def assert_geni_done(status: int, label: str) -> None:
    """Verify M_DONE with zero GENI error bits and clean post-drain RX FIFO."""
    assert (status & 0x000007FE) == 0, (label, hex(status))
    assert (status & 1) == 1, (label, hex(status))
    assert (status & ~0x0C000001) == 0, (label, hex(status))
    assert status == 1, (label, hex(status))


def snapshot_nb7_qom(vm: ShortQmpVm) -> dict:
    props = (
        "chip-version", "gen-dev-set", "op-mode", "channel-enable-mask",
        "aux-cc", "i2c-tx-count", "i2c-rx-count", "register-writes",
        "synthetic-reference-only", "analog-signal-modeled",
        "dp-aux-phy-modeled", "chip-enabled", "i2c-ready", "registers-hex",
    )
    return {k: vm.qom_get("/machine/nb7vpq904m", k) for k in props}


def snapshot_coexist_qom(vm: ShortQmpVm) -> dict:
    snap = {"nb7vpq904m": snapshot_nb7_qom(vm)}
    for addr in (0x34, 0x35, 0x36, 0x37):
        path = f"/machine/tfa9894-{addr:02x}"
        snap[f"tfa9894-{addr:02x}"] = {
            k: vm.qom_get(path, k)
            for k in ("revision", "manstate", "in-reset", "i2c-ready",
                      "i2c-tx-count", "i2c-rx-count", "register-writes")
        }
    return snap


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
    combined = vm.stderr_text() + "\n" + err_seen
    assert expected_err_substr in combined, (label, expected_err_substr, combined)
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
    empty_bin = assemble_flat_binary(EMPTY_PROBE_ASM, bins_dir, "empty_se15")
    standalone_bin = assemble_flat_binary(STANDALONE_NB7_ASM, bins_dir, "nb7_standalone")
    coexist_bin = assemble_flat_binary(COEXIST_SE15_ASM, bins_dir, "se15_coexist")

    # ------------------------------------------------------------------
    # Gate 1: Default-off & empty-bus SE15 preservation
    # ------------------------------------------------------------------
    off_mig = out / "default-off.mig"
    vm_off = ShortQmpVm(qemu, "tb371fc,ufs-enabled=off", out / "default-off", "default-off")
    try:
        assert vm_off.qom_get("/machine", "nb7vpq904m-reference") is False
        assert vm_off.qom_get("/machine/geni-i2c-se15", "profile") == "disabled"
        assert vm_off.qom_get("/machine/geni-i2c-se15", "reference-identity") == GENI_LEGACY_PROFILE_ID
        assert vm_off.qom_get("/machine/geni-i2c-se15", "attached-slaves") == 0
        children = {c["name"] for c in vm_off.cmd("qom-list", {"path": "/machine"})}
        assert "nb7vpq904m" not in children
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
        assert vm_empty.qom_get("/machine", "nb7vpq904m-reference") is False
        assert vm_empty.qom_get("/machine/geni-i2c-se15", "profile") == "empty-bus-v2"
        assert vm_empty.qom_get("/machine/geni-i2c-se15", "reference-identity") == GENI_EMPTY_PROFILE_ID
        assert vm_empty.qom_get("/machine/geni-i2c-se15", "attached-slaves") == 0
        vm_empty.cmd("cont")
        vm_empty.wait_mailbox_magic(0x454D4D50)
        vm_empty.cmd("stop")
        assert vm_empty.read_ram_words(MAILBOX_ADDR, 2) == (0x454D4D50, 0x408)
    finally:
        vm_empty.close(cleanup, expected_exit=0)

    record(
        "default-off-and-empty-bus-se15-preservation",
        legacy_profile_id=hex(GENI_LEGACY_PROFILE_ID),
        empty_profile_id=hex(GENI_EMPTY_PROFILE_ID),
    )

    # ------------------------------------------------------------------
    # Gates 2..4: Standalone NB7VPQ904M on SE15 (GI2A, slave_count=1)
    # ------------------------------------------------------------------
    nb7_mig = out / "nb7-standalone.mig"
    por_regs = bytearray(0x20)
    por_regs[0x00] = NB7_GEN_DEV_SET_POR
    por_regs[0x09] = NB7_AUX_CC_POR
    por_regs[0x17] = NB7_CHIP_VERSION

    vm_nb7 = ShortQmpVm(
        qemu,
        "tb371fc,ufs-enabled=off,nb7vpq904m-reference=on",
        out / "nb7-source",
        "nb7-source",
        bin_path=standalone_bin,
    )
    try:
        assert vm_nb7.qom_get("/machine", "nb7vpq904m-reference") is True
        try:
            vm_nb7.qom_set("/machine", "nb7vpq904m-reference", False)
            raise AssertionError("qom-set after init must fail")
        except RuntimeError as exc:
            assert "fixed after machine creation" in str(exc), exc

        assert vm_nb7.qom_get("/machine/geni-i2c-se15", "profile") == "nb7vpq904m-bus-v1"
        assert vm_nb7.qom_get("/machine/geni-i2c-se15", "reference-identity") == GENI_NB7_PROFILE_ID
        assert vm_nb7.qom_get("/machine/geni-i2c-se15", "attached-slaves") == 1
        children = {c["name"] for c in vm_nb7.cmd("qom-list", {"path": "/machine"})}
        assert "nb7vpq904m" in children
        assert "tfa9894-34" not in children

        cold = snapshot_nb7_qom(vm_nb7)
        assert cold == {
            "chip-version": NB7_CHIP_VERSION,
            "gen-dev-set": NB7_GEN_DEV_SET_POR,
            "op-mode": 5,
            "channel-enable-mask": 0xF,
            "aux-cc": NB7_AUX_CC_POR,
            "i2c-tx-count": 0,
            "i2c-rx-count": 0,
            "register-writes": 0,
            "synthetic-reference-only": True,
            "analog-signal-modeled": False,
            "dp-aux-phy-modeled": False,
            "chip-enabled": True,
            "i2c-ready": True,
            "registers-hex": por_regs.hex(),
        }, cold
        record(
            "qom-immutability-and-cold-por-contract",
            se15_profile_id=hex(GENI_NB7_PROFILE_ID),
            por_gen_dev_set=hex(NB7_GEN_DEV_SET_POR),
        )

        # Phase 1 bare-metal execution
        vm_nb7.cmd("cont")
        vm_nb7.wait_mailbox_magic(0x4E423731)
        vm_nb7.cmd("stop")

        hdr = vm_nb7.read_ram_words(MAILBOX_ADDR, 4)
        assert hdr[0] == 0x4E423731 and hdr[1] == 21, hdr
        p1 = list(vm_nb7.read_ram_words(MAILBOX_ADDR + 0x10, 21))
        assert_geni_done(p1[0], "por-gen-dev-set")
        assert p1[1] == 0xFB, hex(p1[1])
        assert_geni_done(p1[2], "por-aux-cc")
        assert p1[3] == 0x02, hex(p1[3])
        assert_geni_done(p1[4], "split-chip-version")
        assert p1[5] == 0x01, hex(p1[5])
        assert_geni_done(p1[6], "por-reserved-0a")
        assert p1[7] == 0x00, hex(p1[7])
        assert_geni_done(p1[8], "ro-write-17")
        assert p1[9] == 0x01, hex(p1[9])
        assert_geni_done(p1[10], "rsvd-write-0a")
        assert p1[11] == 0x00, hex(p1[11])
        assert p1[12:16] == [0x408, 0x408, 0x408, 0x408], [hex(x) for x in p1[12:16]]
        assert_geni_done(p1[16], "usb-mode-write")
        assert p1[17] == 0xF5, hex(p1[17])
        assert p1[18] == 0xF2, hex(p1[18])
        assert_geni_done(p1[19], "seq-read-1e-1f")
        assert p1[20] == 0x0302, hex(p1[20])

        pre_nb7_qom = snapshot_nb7_qom(vm_nb7)
        assert pre_nb7_qom["gen-dev-set"] == 0xF3
        assert pre_nb7_qom["op-mode"] == 1  # DP_CC1
        assert pre_nb7_qom["channel-enable-mask"] == 0xF
        assert pre_nb7_qom["aux-cc"] == 0x00
        assert pre_nb7_qom["chip-enabled"] is True
        record(
            "standalone-nb7vpq904m-por-linux-regmap-and-boundary-contract",
            gen_dev_set=hex(pre_nb7_qom["gen-dev-set"]),
            register_writes=pre_nb7_qom["register-writes"],
        )

        vm_nb7.cmd("migrate", file_uri_args(nb7_mig))
        vm_nb7.wait_migration_done()
        nb7_mig_sha = sha256_file(nb7_mig)
    finally:
        vm_nb7.close(cleanup, expected_exit=0)

    vm_nb7_dst = ShortQmpVm(
        qemu,
        "tb371fc,ufs-enabled=off,nb7vpq904m-reference=on",
        out / "nb7-target",
        "nb7-target",
        incoming_defer=True,
    )
    try:
        vm_nb7_dst.cmd("migrate-incoming", file_uri_args(nb7_mig))
        vm_nb7_dst.wait_incoming_done()
        assert sha256_file(nb7_mig) == nb7_mig_sha
        assert snapshot_nb7_qom(vm_nb7_dst) == pre_nb7_qom

        vm_nb7_dst.write_ram_u32_gdb(MAILBOX_ADDR + 12, 1)
        vm_nb7_dst.cmd("cont")
        vm_nb7_dst.wait_mailbox_magic(0x4E423732)
        vm_nb7_dst.cmd("stop")

        hdr2 = vm_nb7_dst.read_ram_words(MAILBOX_ADDR, 4)
        assert hdr2[2] == 21 + 9, hdr2
        p2 = list(vm_nb7_dst.read_ram_words(MAILBOX_ADDR + 0x10 + 21 * 4, 9))
        assert_geni_done(p2[0], "post-mig-reg00")
        assert p2[1:5] == [0xF3, 0x0C, 0x00, 0x01], [hex(x) for x in p2[1:5]]
        assert_geni_done(p2[5], "post-mig-seq-18-19")
        assert p2[6] == 0x0103, hex(p2[6])
        assert_geni_done(p2[7], "post-mig-seq-1e-1f")
        assert p2[8] == 0x0302, hex(p2[8])
        record(
            "standalone-vmstate-save-and-restore",
            stream_bytes=nb7_mig.stat().st_size,
            stream_sha256=nb7_mig_sha,
        )
    finally:
        vm_nb7_dst.close(cleanup, expected_exit=0)

    # ------------------------------------------------------------------
    # Gates 5..6: SE15 Coexistence (tfa9894 + nb7vpq904m -> GI2B, 5 slaves)
    # ------------------------------------------------------------------
    coexist_mig = out / "se15-coexist.mig"
    vm_cox = ShortQmpVm(
        qemu,
        "tb371fc,ufs-enabled=off,tfa9894-reference=on,nb7vpq904m-reference=on",
        out / "coexist-source",
        "coexist-source",
        bin_path=coexist_bin,
    )
    try:
        assert vm_cox.qom_get("/machine", "tfa9894-reference") is True
        assert vm_cox.qom_get("/machine", "nb7vpq904m-reference") is True
        assert vm_cox.qom_get("/machine/geni-i2c-se15", "profile") == "se15-tfa9894-nb7vpq904m-bus-v1"
        assert vm_cox.qom_get("/machine/geni-i2c-se15", "reference-identity") == GENI_SE15_COEXIST_PROFILE_ID
        assert vm_cox.qom_get("/machine/geni-i2c-se15", "attached-slaves") == 5

        vm_cox.cmd("cont")
        vm_cox.wait_mailbox_magic(0x434F5831)
        vm_cox.cmd("stop")

        hdr = vm_cox.read_ram_words(MAILBOX_ADDR, 4)
        assert hdr[0] == 0x434F5831 and hdr[1] == 20, hdr
        c1 = list(vm_cox.read_ram_words(MAILBOX_ADDR + 0x10, 20))
        assert_geni_done(c1[0], "coexist-nb7-ver")
        assert c1[1] == 0x01, hex(c1[1])
        for slot in range(4):
            assert_geni_done(c1[2 + slot * 2], f"coexist-tfa-{slot}")
            assert c1[3 + slot * 2] == TFA_REVISION, hex(c1[3 + slot * 2])
        assert c1[10:13] == [0x0048, 0xF5, 0x408], [hex(x) for x in c1[10:13]]
        assert_geni_done(c1[13], "coexist-nb7-during-tfa-reset")
        assert c1[14:20] == [0xF5, 0x35DD, 0x0000, 0x03, 0x408, 0x408], [hex(x) for x in c1[14:20]]

        pre_cox_qom = snapshot_coexist_qom(vm_cox)
        assert pre_cox_qom["nb7vpq904m"]["gen-dev-set"] == 0xF5
        assert pre_cox_qom["nb7vpq904m"]["op-mode"] == 2  # DP_4LANE
        assert pre_cox_qom["tfa9894-34"]["manstate"] == 0
        assert pre_cox_qom["tfa9894-35"]["manstate"] == 6
        assert pre_cox_qom["tfa9894-36"]["manstate"] == 9
        assert pre_cox_qom["tfa9894-37"]["in-reset"] is True
        record(
            "se15-coexistence-profile-and-concurrent-nb7-quad-tfa9894-execution",
            se15_profile_id=hex(GENI_SE15_COEXIST_PROFILE_ID),
            attached_slaves=5,
        )

        vm_cox.cmd("migrate", file_uri_args(coexist_mig))
        vm_cox.wait_migration_done()
        cox_mig_sha = sha256_file(coexist_mig)
    finally:
        vm_cox.close(cleanup, expected_exit=0)

    vm_cox_dst = ShortQmpVm(
        qemu,
        "tb371fc,ufs-enabled=off,tfa9894-reference=on,nb7vpq904m-reference=on",
        out / "coexist-target",
        "coexist-target",
        incoming_defer=True,
    )
    try:
        vm_cox_dst.cmd("migrate-incoming", file_uri_args(coexist_mig))
        vm_cox_dst.wait_incoming_done()
        assert sha256_file(coexist_mig) == cox_mig_sha
        assert snapshot_coexist_qom(vm_cox_dst) == pre_cox_qom

        vm_cox_dst.write_ram_u32_gdb(MAILBOX_ADDR + 12, 1)
        vm_cox_dst.cmd("cont")
        vm_cox_dst.wait_mailbox_magic(0x434F5832)
        vm_cox_dst.cmd("stop")

        hdr2 = vm_cox_dst.read_ram_words(MAILBOX_ADDR, 4)
        assert hdr2[2] == 20 + 13, hdr2
        c2 = list(vm_cox_dst.read_ram_words(MAILBOX_ADDR + 0x10 + 20 * 4, 13))
        assert_geni_done(c2[0], "coexist-post-mig-nb7")
        assert c2[1:11] == [
            0xF5, 0x01, 0x02, 0x03,
            0x0000, 0x0030, 0x35DD, 0x0048, 0x36EE, 0x408,
        ], [hex(x) for x in c2[1:11]]
        assert_geni_done(c2[11], "coexist-post-mig-tfa37-release")
        assert c2[12] == TFA_REVISION, hex(c2[12])
        record(
            "se15-coexistence-vmstate-save-and-restore",
            stream_bytes=coexist_mig.stat().st_size,
            stream_sha256=cox_mig_sha,
        )
    finally:
        vm_cox_dst.close(cleanup, expected_exit=0)

    # ------------------------------------------------------------------
    # Gate 7: Preserve existing tfa9894-only GI28 profile unchanged
    # ------------------------------------------------------------------
    tfa_only_mig = out / "tfa-only.mig"
    vm_tfa = ShortQmpVm(
        qemu,
        "tb371fc,ufs-enabled=off,tfa9894-reference=on",
        out / "tfa-only",
        "tfa-only",
    )
    try:
        assert vm_tfa.qom_get("/machine", "tfa9894-reference") is True
        assert vm_tfa.qom_get("/machine", "nb7vpq904m-reference") is False
        assert vm_tfa.qom_get("/machine/geni-i2c-se15", "profile") == "tfa9894-bus-v1"
        assert vm_tfa.qom_get("/machine/geni-i2c-se15", "reference-identity") == GENI_TFA_PROFILE_ID
        assert vm_tfa.qom_get("/machine/geni-i2c-se15", "attached-slaves") == 4
        children = {c["name"] for c in vm_tfa.cmd("qom-list", {"path": "/machine"})}
        assert "nb7vpq904m" not in children
        assert "tfa9894-34" in children
        vm_tfa.cmd("migrate", file_uri_args(tfa_only_mig))
        vm_tfa.wait_migration_done()
    finally:
        vm_tfa.close(cleanup, expected_exit=0)

    record(
        "tfa9894-only-gi28-preservation",
        tfa_profile_id=hex(GENI_TFA_PROFILE_ID),
        attached_slaves=4,
    )

    # ------------------------------------------------------------------
    # Gate 8: Full SE15 profile mismatch matrix & corrupted VMState rejection
    # ------------------------------------------------------------------
    rejections = [
        expect_rejected_incoming(
            qemu, "tb371fc,ufs-enabled=off", nb7_mig,
            out / "reject-gi2a-to-gi21", "reject-gi2a-to-gi21",
            "load of migration failed: Invalid argument", cleanup,
        ),
        expect_rejected_incoming(
            qemu, "tb371fc,ufs-enabled=off,geni-i2c-enabled=on", nb7_mig,
            out / "reject-gi2a-to-gi22", "reject-gi2a-to-gi22",
            "qcom-sm8250-geni-i2c: invalid migration profile", cleanup,
        ),
        expect_rejected_incoming(
            qemu, "tb371fc,ufs-enabled=off,nb7vpq904m-reference=on", off_mig,
            out / "reject-gi21-to-gi2a", "reject-gi21-to-gi2a",
            "qcom-sm8250-geni-i2c: invalid migration profile", cleanup,
        ),
        expect_rejected_incoming(
            qemu, "tb371fc,ufs-enabled=off,tfa9894-reference=on", nb7_mig,
            out / "reject-gi2a-to-gi28", "reject-gi2a-to-gi28",
            "qcom-sm8250-geni-i2c: invalid migration profile", cleanup,
        ),
        expect_rejected_incoming(
            qemu, "tb371fc,ufs-enabled=off,tfa9894-reference=on,nb7vpq904m-reference=on",
            tfa_only_mig, out / "reject-gi28-to-gi2b", "reject-gi28-to-gi2b",
            "qcom-sm8250-geni-i2c: invalid migration profile", cleanup,
        ),
        expect_rejected_incoming(
            qemu, "tb371fc,ufs-enabled=off,nb7vpq904m-reference=on",
            coexist_mig, out / "reject-gi2b-to-gi2a", "reject-gi2b-to-gi2a",
            "qcom-sm8250-geni-i2c: invalid migration profile", cleanup,
        ),
        expect_rejected_incoming(
            qemu, "tb371fc,ufs-enabled=off,tfa9894-reference=on",
            coexist_mig, out / "reject-gi2b-to-gi28", "reject-gi2b-to-gi28",
            "qcom-sm8250-geni-i2c: invalid migration profile", cleanup,
        ),
    ]

    # Corrupt RO CHIP_VERSION (0x17) and reserved 0x0a in nb7-standalone.mig
    base_raw = nb7_mig.read_bytes()
    needle = b"\x4e\x42\x37\x39\x1c"  # "NB79" + I2C addr 0x1c
    pos = base_raw.find(needle)
    assert pos >= 0, "Missing NB79 profile + addr in migration stream"
    regs_off = pos + 5
    assert base_raw[regs_off + 0x00] == 0xF3, hex(base_raw[regs_off + 0x00])
    assert base_raw[regs_off + 0x17] == NB7_CHIP_VERSION, hex(base_raw[regs_off + 0x17])
    assert base_raw[regs_off + 0x0A] == 0x00, hex(base_raw[regs_off + 0x0A])

    bad_ver_mig = out / "nb7-corrupted-ver.mig"
    raw_ver = bytearray(base_raw)
    raw_ver[regs_off + 0x17] = 0x02
    bad_ver_mig.write_bytes(bytes(raw_ver))
    rejections.append(
        expect_rejected_incoming(
            qemu, "tb371fc,ufs-enabled=off,nb7vpq904m-reference=on",
            bad_ver_mig, out / "reject-corrupted-chip-version",
            "reject-corrupted-chip-version",
            "nb7vpq904m-reference: invalid migration state", cleanup,
        )
    )

    bad_rsvd_mig = out / "nb7-corrupted-rsvd.mig"
    raw_rsvd = bytearray(base_raw)
    raw_rsvd[regs_off + 0x0A] = 0x42
    bad_rsvd_mig.write_bytes(bytes(raw_rsvd))
    rejections.append(
        expect_rejected_incoming(
            qemu, "tb371fc,ufs-enabled=off,nb7vpq904m-reference=on",
            bad_rsvd_mig, out / "reject-corrupted-reserved-reg",
            "reject-corrupted-reserved-reg",
            "nb7vpq904m-reference: invalid migration state", cleanup,
        )
    )

    record(
        "vmstate-profile-mismatch-matrix-and-corrupted-stream-rejection",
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
        "analog_signal_modeled": False,
        "dp_aux_phy_modeled": False,
    }


def main() -> int:
    precache = os.environ.get("QEMU_TEST_PRECACHE")
    if precache:
        Path(precache).parent.mkdir(parents=True, exist_ok=True)
        Path(precache).touch()
        return 0

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", default=os.environ.get("QEMU_TEST_QEMU_BINARY"))
    parser.add_argument("--out", default=None)
    args, _ = parser.parse_known_args()
    if not args.qemu:
        raise SystemExit("Specify --qemu or set QEMU_TEST_QEMU_BINARY")

    tap_mode = args.out is None
    started = time.monotonic()

    if tap_mode:
        with tempfile.TemporaryDirectory(dir="/tmp", prefix="nb7_out_") as tmp_out:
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
        "started_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "checks": [],
        "guest_cpu_executed": True,
        "synthetic_reference_only": True,
        "analog_signal_modeled": False,
        "dp_aux_phy_modeled": False,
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
