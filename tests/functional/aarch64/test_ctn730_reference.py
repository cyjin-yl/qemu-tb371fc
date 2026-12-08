#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""AArch64 bare-metal TCG and VMState gate for NXP CTN730 WLC-Host stylus charger on GENI SE1."""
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

SCHEMA = "tb371fc-ctn730-reference-v1"
EXPECTED_CHECKS = 8
GENI_LEGACY_PROFILE_ID = 0x47493231
GENI_EMPTY_PROFILE_ID = 0x47493232
GENI_CTN730_PROFILE_ID = 0x47493243
CTN730_PROFILE_ID = 0x43544E37  # "CTN7"
CTN730_FW_VERSION = 0x0100

MAILBOX_ADDR = 0x81000000
RX_BUF_BASE = 0x81000200
ENTRY_ADDR = 0x80200000

COMMON_SE1_ASM = r"""
geni_se1_init:
    /* Enable GCC wrap0_s1 (0x800) + wrap_0_m_ahb (0x40) + wrap_0_s_ahb (0x80) at 0x00152008 */
    movz x18, #0x2008
    movk x18, #0x0015, lsl #16
    ldr w0, [x18]
    movz w1, #0x08c0
    orr w0, w0, w1
    str w0, [x18]
    dsb sy

    /* Configure GENI SE1 (x19 = 0x00984000) in FIFO mode */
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
    mov w0, #8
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

/* x0 = TLMM pin base, w1 = high(1)/low(0) */
tlmm_drive:
    lsl w2, w1, #1
    str w2, [x0, #4]
    mov w2, #0x200
    str w2, [x0, #0]
    dsb sy
    ret

/*
 * geni_txrx(w0=addr, w1=opcode, w2=tx_len, w3=rx_len, w4=tx_w0, w5=tx_w1, x6=rx_dst)
 * Returns w0 = post-drain M_IRQ_STATUS (0x1 = M_DONE, 0x408 = FAILURE|NACK).
 */
geni_txrx:
    mvn w7, wzr
    str w7, [x19, #0x618]
    str w2, [x19, #0x26c]
    str w3, [x19, #0x270]
    lsl w7, w1, #27
    lsl w8, w0, #9
    orr w7, w7, w8
    str w7, [x19, #0x600]
    dsb sy

    ldr w7, [x19, #0x610]
    movz w8, #0x043c
    tst w7, w8
    b.ne 9f

    cbz w2, 1f
    str w4, [x19, #0x700]
    cmp w2, #4
    b.le 1f
    str w5, [x19, #0x700]
1:  dsb sy

2:  cbz w3, 4f
3:  ldr w9, [x19, #0x804]
    and w9, w9, #0x0fffffff
    cbz w9, 4f
    ldr w10, [x19, #0x780]
    str w10, [x6], #4
    b 3b

4:  ldr w7, [x19, #0x610]
    movz w8, #0x043d
    tst w7, w8
    b.eq 2b

    cbz w3, 9f
5:  ldr w9, [x19, #0x804]
    and w9, w9, #0x0fffffff
    cbz w9, 6f
    ldr w10, [x19, #0x780]
    str w10, [x6], #4
    b 5b

6:  ldr w7, [x19, #0x610]

9:  mvn w8, wzr
    str w8, [x19, #0x618]
    dsb sy
    mov w0, w7
    ret
"""

EMPTY_PROBE_ASM = r"""
.section .text
.global _start
_start:
    msr daifset, #15
    movz x19, #0x4000
    movk x19, #0x0098, lsl #16
    movz x20, #0x0000
    movk x20, #0x8100, lsl #16
    bl geni_se1_init

    mov w0, #0x28
    mov w1, #2
    mov w2, #0
    mov w3, #2
    mov w4, #0
    mov w5, #0
    add x6, x20, #0x200
    bl geni_txrx
    str w0, [x20, #4]

    movz w9, #0x4d50
    movk w9, #0x454d, lsl #16
    dsb sy
    str w9, [x20, #0]
    dsb sy
1:  wfi
    b 1b
""" + COMMON_SE1_ASM

FULL_CTN730_ASM = r"""
.section .text
.global _start
_start:
    msr daifset, #15
    /* x19 = GENI SE1 (0x00984000), x20 = MAILBOX (0x81000000) */
    movz x19, #0x4000
    movk x19, #0x0098, lsl #16
    movz x20, #0x0000
    movk x20, #0x8100, lsl #16
    /* x21 = GPIO160 enable (0x0f1a0000), x22 = GPIO84 reset (0x0f954000), x23 = GPIO111 irq (0x0f96f000) */
    movz x21, #0x0000
    movk x21, #0x0f1a, lsl #16
    movz x22, #0x4000
    movk x22, #0x0f95, lsl #16
    movz x23, #0xf000
    movk x23, #0x0f96, lsl #16

    bl geni_se1_init

    /* Configure TLMM GPIO111 as input + active-HIGH level IRQ (0x73) */
    str wzr, [x23, #0]
    mov w0, #0x73
    str w0, [x23, #8]
    str wzr, [x23, #12]
    dsb sy

    /* Result cursor x24 starts at MAILBOX + 0x10; RX dump cursor x25 at MAILBOX + 0x200 */
    add x24, x20, #0x10

    /* === SECTION A: TLMM GPIO160 enable, active-high GPIO111 IRQ, split RESET_EVT read === */
    /* A0: disabled (GPIO160=0) -> 0x28 NACK (0x408), GPIO111 IN=0, intr_status=0 */
    mov w0, #0x28
    mov w1, #2
    mov w2, #0
    mov w3, #2
    mov w4, #0
    mov w5, #0
    add x6, x20, #0x200
    bl geni_txrx
    str w0, [x24], #4        /* [0]: 0x408 */
    ldr w0, [x23, #4]
    and w0, w0, #1
    str w0, [x24], #4        /* [1]: 0 */
    ldr w0, [x23, #12]
    str w0, [x24], #4        /* [2]: 0 */

    /* A1: Drive GPIO160 HIGH -> CTN730 boots Normal Mode & queues RESET_EVT -> GPIO111 HIGH! */
    mov x0, x21
    mov w1, #1
    bl tlmm_drive
    ldr w0, [x23, #4]
    and w0, w0, #1
    str w0, [x24], #4        /* [3]: 1 */
    ldr w0, [x23, #12]
    str w0, [x24], #4        /* [4]: 1 */

    /* A2: Unmapped 0x29 NACKs (0x408) */
    mov w0, #0x29
    mov w1, #2
    mov w2, #0
    mov w3, #2
    mov w4, #0
    mov w5, #0
    add x6, x20, #0x200
    bl geni_txrx
    str w0, [x24], #4        /* [5]: 0x408 */

    /* A3: ChromiumOS-style SPLIT read of boot RESET_EVT (2B header -> [0x80, 0x03], then 3B payload -> [0x00, 0x01, 0x00]) */
    mov w0, #0x28
    mov w1, #2
    mov w2, #0
    mov w3, #2
    mov w4, #0
    mov w5, #0
    add x6, x20, #0x200      /* buf +0x00: [0x80, 0x03] */
    bl geni_txrx
    str w0, [x24], #4        /* [6]: 1 */
    /* GPIO111 must STILL be HIGH while payload unread */
    ldr w0, [x23, #4]
    and w0, w0, #1
    str w0, [x24], #4        /* [7]: 1 */

    mov w0, #0x28
    mov w1, #2
    mov w2, #0
    mov w3, #3
    mov w4, #0
    mov w5, #0
    add x6, x20, #0x204      /* buf +0x04: [0x00, 0x01, 0x00] */
    bl geni_txrx
    str w0, [x24], #4        /* [8]: 1 */

    /* Clear GPIO111 intr_status -> IN=0, intr_status=0 */
    str wzr, [x23, #12]
    dsb sy
    ldr w0, [x23, #4]
    and w0, w0, #1
    str w0, [x24], #4        /* [9]: 0 */
    ldr w0, [x23, #12]
    str w0, [x24], #4        /* [10]: 0 */

    /* === SECTION B: WLC-Host RESET(DL/Normal), BIST, CHG_ENABLE, CHG_INFO === */
    /* B0: RESET Download Mode [0x00, 0x01, 0x01] -> RSP [0x40, 0x01, 0x00] + EVT [0x80, 0x02, 0x01, 0x00] */
    mov w0, #0x28
    mov w1, #1
    mov w2, #3
    mov w3, #0
    movz w4, #0x0100
    movk w4, #0x0001, lsl #16
    mov w5, #0
    mov x6, #0
    bl geni_txrx
    str w0, [x24], #4        /* [11]: 1 */

    mov w0, #0x28
    mov w1, #2
    mov w2, #0
    mov w3, #3
    mov w4, #0
    mov w5, #0
    add x6, x20, #0x208      /* buf +0x08: RSP [0x40, 0x01, 0x00] */
    bl geni_txrx
    str w0, [x24], #4        /* [12]: 1 */

    mov w0, #0x28
    mov w1, #2
    mov w2, #0
    mov w3, #4
    mov w4, #0
    mov w5, #0
    add x6, x20, #0x20c      /* buf +0x0c: EVT [0x80, 0x02, 0x01, 0x00] */
    bl geni_txrx
    str w0, [x24], #4        /* [13]: 1 */

    /* B1: CHG_ENABLE in Download Mode -> STATE_ERROR [0x50, 0x01, 0x02] */
    mov w0, #0x28
    mov w1, #1
    mov w2, #4
    mov w3, #0
    movz w4, #0x0210
    movk w4, #0x01f4, lsl #16
    mov w5, #0
    mov x6, #0
    bl geni_txrx
    mov w0, #0x28
    mov w1, #2
    mov w2, #0
    mov w3, #3
    mov w4, #0
    mov w5, #0
    add x6, x20, #0x210      /* buf +0x10: RSP [0x50, 0x01, 0x02] */
    bl geni_txrx
    str w0, [x24], #4        /* [14]: 1 */

    /* B2: RESET Normal Mode [0x00, 0x01, 0x00] -> drain RSP (3B) + EVT (5B) */
    mov w0, #0x28
    mov w1, #1
    mov w2, #3
    mov w3, #0
    movz w4, #0x0100
    mov w5, #0
    mov x6, #0
    bl geni_txrx
    mov w0, #0x28
    mov w1, #2
    mov w2, #0
    mov w3, #3
    mov w4, #0
    mov w5, #0
    add x6, x20, #0x214      /* buf +0x14: RSP [0x40, 0x01, 0x00] */
    bl geni_txrx
    mov w0, #0x28
    mov w1, #2
    mov w2, #0
    mov w3, #5
    mov w4, #0
    mov w5, #0
    add x6, x20, #0x218      /* buf +0x18: EVT [0x80, 0x03, 0x00, 0x01, 0x00] */
    bl geni_txrx
    str w0, [x24], #4        /* [15]: 1 */

    /* B3: BIST RF_SWITCH_ON [0x06, 0x01, 0x01] -> RSP [0x46, 0x01, 0x00] */
    mov w0, #0x28
    mov w1, #1
    mov w2, #3
    mov w3, #0
    movz w4, #0x0106
    movk w4, #0x0001, lsl #16
    mov w5, #0
    mov x6, #0
    bl geni_txrx
    mov w0, #0x28
    mov w1, #2
    mov w2, #0
    mov w3, #3
    mov w4, #0
    mov w5, #0
    add x6, x20, #0x220      /* buf +0x20: RSP [0x46, 0x01, 0x00] */
    bl geni_txrx
    str w0, [x24], #4        /* [16]: 1 */

    /* B4: CHG_ENABLE (500ms = 0x01f4) [0x10, 0x02, 0xf4, 0x01] -> RSP [0x50, 0x01, 0x00] */
    mov w0, #0x28
    mov w1, #1
    mov w2, #4
    mov w3, #0
    movz w4, #0x0210
    movk w4, #0x01f4, lsl #16
    mov w5, #0
    mov x6, #0
    bl geni_txrx
    mov w0, #0x28
    mov w1, #2
    mov w2, #0
    mov w3, #3
    mov w4, #0
    mov w5, #0
    add x6, x20, #0x224      /* buf +0x24: RSP [0x50, 0x01, 0x00] */
    bl geni_txrx
    str w0, [x24], #4        /* [17]: 1 */

    /* B5: CHG_INFO while undocked [0x15, 0x00] -> RSP [0x55, 0x02, 0x02, 0x00] */
    mov w0, #0x28
    mov w1, #1
    mov w2, #2
    mov w3, #0
    movz w4, #0x0015
    mov w5, #0
    mov x6, #0
    bl geni_txrx
    mov w0, #0x28
    mov w1, #2
    mov w2, #0
    mov w3, #4
    mov w4, #0
    mov w5, #0
    add x6, x20, #0x228      /* buf +0x28: RSP [0x55, 0x02, 0x02, 0x00] */
    bl geni_txrx
    str w0, [x24], #4        /* [18]: 1 */

    str wzr, [x23, #12]
    dsb sy

    /* Publish Phase 1 complete (magic 0x43544e31 "CTN1"), wait for host stylus dock */
    movz w9, #0x4e31
    movk w9, #0x4354, lsl #16
    dsb sy
    str w9, [x20, #0]
    dsb sy
10: ldr w0, [x20, #4]
    cbnz w0, 100f
    yield
    b 10b
100: dsb sy

    /* === SECTION C (Phase 2): Docked stylus events, SoC query, GPIO84 HW reset === */
    ldr w0, [x23, #4]
    and w0, w0, #1
    str w0, [x24], #4        /* p2[0]: GPIO111 IN=1 */
    ldr w0, [x23, #12]
    str w0, [x24], #4        /* p2[1]: intr_status=1 */

    /* Read 3 queued events: DOCKED (3B), CHARGE_STARTED (3B), CHARGING_INFO (7B) */
    mov w0, #0x28
    mov w1, #2
    mov w2, #0
    mov w3, #3
    mov w4, #0
    mov w5, #0
    add x6, x20, #0x22c      /* buf +0x2c: [0x92, 0x01, 0x04] */
    bl geni_txrx
    str w0, [x24], #4        /* p2[2]: 1 */

    mov w0, #0x28
    mov w1, #2
    mov w2, #0
    mov w3, #3
    mov w4, #0
    mov w5, #0
    add x6, x20, #0x230      /* buf +0x30: [0x94, 0x01, 0x00] */
    bl geni_txrx
    str w0, [x24], #4        /* p2[3]: 1 */

    mov w0, #0x28
    mov w1, #2
    mov w2, #0
    mov w3, #7
    mov w4, #0
    mov w5, #0
    add x6, x20, #0x234      /* buf +0x34: [0x95, 0x05, 82, 0, 0, 0, 0] */
    bl geni_txrx
    str w0, [x24], #4        /* p2[4]: 1 */

    /* Clear GPIO111 intr_status -> IN=0, intr_status=0 */
    str wzr, [x23, #12]
    dsb sy
    ldr w0, [x23, #4]
    and w0, w0, #1
    str w0, [x24], #4        /* p2[5]: 0 */
    ldr w0, [x23, #12]
    str w0, [x24], #4        /* p2[6]: 0 */

    /* Query CHG_INFO [0x15, 0x00] -> RSP [0x55, 0x02, 0x00, 82] */
    mov w0, #0x28
    mov w1, #1
    mov w2, #2
    mov w3, #0
    movz w4, #0x0015
    mov w5, #0
    mov x6, #0
    bl geni_txrx
    mov w0, #0x28
    mov w1, #2
    mov w2, #0
    mov w3, #4
    mov w4, #0
    mov w5, #0
    add x6, x20, #0x23c      /* buf +0x3c: [0x55, 0x02, 0x00, 82] */
    bl geni_txrx
    str w0, [x24], #4        /* p2[7]: 1 */

    /* Send CHG_DISABLE [0x11, 0x00] -> RSP [0x51, 0x01, 0x00] */
    mov w0, #0x28
    mov w1, #1
    mov w2, #2
    mov w3, #0
    movz w4, #0x0011
    mov w5, #0
    mov x6, #0
    bl geni_txrx
    mov w0, #0x28
    mov w1, #2
    mov w2, #0
    mov w3, #3
    mov w4, #0
    mov w5, #0
    add x6, x20, #0x240      /* buf +0x40: [0x51, 0x01, 0x00] */
    bl geni_txrx
    str w0, [x24], #4        /* p2[8]: 1 */

    /* Assert TLMM GPIO84 HIGH (active-high hardware reset!) -> 0x28 NACK (0x408), GPIO111=0 */
    mov x0, x22
    mov w1, #1
    bl tlmm_drive
    mov w0, #0x28
    mov w1, #2
    mov w2, #0
    mov w3, #2
    mov w4, #0
    mov w5, #0
    add x6, x20, #0x244
    bl geni_txrx
    str w0, [x24], #4        /* p2[9]: 0x408 */
    ldr w0, [x23, #4]
    and w0, w0, #1
    str w0, [x24], #4        /* p2[10]: 0 */

    /* Release GPIO84 LOW -> wakes with boot RESET_EVT (5B), GPIO111=1 */
    mov x0, x22
    mov w1, #0
    bl tlmm_drive
    ldr w0, [x23, #4]
    and w0, w0, #1
    str w0, [x24], #4        /* p2[11]: 1 */
    mov w0, #0x28
    mov w1, #2
    mov w2, #0
    mov w3, #5
    mov w4, #0
    mov w5, #0
    add x6, x20, #0x244      /* buf +0x44: [0x80, 0x03, 0x00, 0x01, 0x00] */
    bl geni_txrx
    str w0, [x24], #4        /* p2[12]: 1 */

    /* Re-enable charging (250ms = 0x00fa) with pen still docked -> drains RSP + CHARGE_STARTED */
    mov w0, #0x28
    mov w1, #1
    mov w2, #4
    mov w3, #0
    movz w4, #0x0210
    movk w4, #0x00fa, lsl #16
    mov w5, #0
    mov x6, #0
    bl geni_txrx
    mov w0, #0x28
    mov w1, #2
    mov w2, #0
    mov w3, #3
    mov w4, #0
    mov w5, #0
    add x6, x20, #0x24c      /* buf +0x4c: [0x50, 0x01, 0x00] */
    bl geni_txrx
    mov w0, #0x28
    mov w1, #2
    mov w2, #0
    mov w3, #3
    mov w4, #0
    mov w5, #0
    add x6, x20, #0x250      /* buf +0x50: [0x94, 0x01, 0x00] */
    bl geni_txrx
    str w0, [x24], #4        /* p2[13]: 1 */

    str wzr, [x23, #12]
    dsb sy

    /* Publish Phase 2 complete (magic 0x43544e32 "CTN2"), host sets SoC=91 & migrates! */
    movz w9, #0x4e32
    movk w9, #0x4354, lsl #16
    dsb sy
    str w9, [x20, #0]
    dsb sy
11: ldr w0, [x20, #8]
    cbnz w0, 110f
    yield
    b 11b
110: dsb sy

    /* === SECTION D (Phase 3 post-migration): read migrated CHARGING_INFO_EVT (91%) & verify IRQ === */
    ldr w0, [x23, #4]
    and w0, w0, #1
    str w0, [x24], #4        /* p3[0]: GPIO111 IN=1 */
    ldr w0, [x23, #12]
    str w0, [x24], #4        /* p3[1]: intr_status=1 */

    mov w0, #0x28
    mov w1, #2
    mov w2, #0
    mov w3, #7
    mov w4, #0
    mov w5, #0
    add x6, x20, #0x254      /* buf +0x54: [0x95, 0x05, 91, 0, 0, 0, 0] */
    bl geni_txrx
    str w0, [x24], #4        /* p3[2]: 1 */

    str wzr, [x23, #12]
    dsb sy
    ldr w0, [x23, #4]
    and w0, w0, #1
    str w0, [x24], #4        /* p3[3]: 0 */
    ldr w0, [x23, #12]
    str w0, [x24], #4        /* p3[4]: 0 */

    /* Query CHG_INFO post-migration -> RSP [0x55, 0x02, 0x00, 91] */
    mov w0, #0x28
    mov w1, #1
    mov w2, #2
    mov w3, #0
    movz w4, #0x0015
    mov w5, #0
    mov x6, #0
    bl geni_txrx
    mov w0, #0x28
    mov w1, #2
    mov w2, #0
    mov w3, #4
    mov w4, #0
    mov w5, #0
    add x6, x20, #0x25c      /* buf +0x5c: [0x55, 0x02, 0x00, 91] */
    bl geni_txrx
    str w0, [x24], #4        /* p3[5]: 1 */

    movz w9, #0x4e33
    movk w9, #0x4354, lsl #16
    dsb sy
    str w9, [x20, #0]
    dsb sy
12: wfi
    b 12b
""" + COMMON_SE1_ASM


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
    """QEMU wrapper using a short /tmp/ctn_* AF_UNIX socket."""

    def __init__(
        self,
        qemu: str,
        machine: str,
        log_dir: Path,
        label: str,
        *,
        bin_path: Path | None = None,
        incoming_defer: bool = False,
        enable_gdb: bool = False,
    ):
        self.label = label
        self.log_dir = log_dir
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.stderr_path = self.log_dir / "qemu.stderr"
        self.sock_dir = tempfile.TemporaryDirectory(dir="/tmp", prefix="ctn_")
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
            cmd.extend(["-incoming", "defer"])
        if incoming_defer or enable_gdb:
            cmd.extend(["-gdb", f"unix:{self.gdb_path},server=on,wait=off"])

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

    def read_ram_bytes(self, addr: int, size: int) -> bytes:
        dump = self.log_dir / "ram_dump.bin"
        self.cmd("pmemsave", {"val": addr, "size": size, "filename": str(dump)})
        raw = dump.read_bytes()
        assert len(raw) == size, len(raw)
        return raw

    def read_ram_words(self, addr: int, count: int) -> tuple[int, ...]:
        raw = self.read_ram_bytes(addr, count * 4)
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


def snapshot_ctn_qom(vm: ShortQmpVm) -> dict:
    props = (
        "fw-version", "mode", "poll-interval-ms", "queue-count",
        "i2c-tx-count", "i2c-rx-count", "commands-processed",
        "messages-delivered", "software-resets", "hardware-resets",
        "synthetic-reference-only", "rf-field-modeled", "nfc-firmware-modeled",
        "in-reset", "mcu-ready", "charging-enabled", "charging-active",
        "irq-asserted", "pen-docked", "pen-battery-percent",
    )
    return {k: vm.qom_get("/machine/ctn730", k) for k in props}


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
    empty_bin = assemble_flat_binary(EMPTY_PROBE_ASM, bins_dir, "empty_se1")
    ctn_bin = assemble_flat_binary(FULL_CTN730_ASM, bins_dir, "ctn730_full")

    # ------------------------------------------------------------------
    # Gate 1: Default-off & empty-bus SE1 preservation
    # ------------------------------------------------------------------
    off_mig = out / "default-off.mig"
    vm_off = ShortQmpVm(qemu, "tb371fc,ufs-enabled=off", out / "default-off", "default-off")
    try:
        assert vm_off.qom_get("/machine", "ctn730-reference") is False
        assert vm_off.qom_get("/machine/geni-i2c-se1", "profile") == "disabled"
        assert vm_off.qom_get("/machine/geni-i2c-se1", "reference-identity") == GENI_LEGACY_PROFILE_ID
        assert vm_off.qom_get("/machine/geni-i2c-se1", "attached-slaves") == 0
        children = {c["name"] for c in vm_off.cmd("qom-list", {"path": "/machine"})}
        assert "ctn730" not in children
        vm_off.cmd("migrate", file_uri_args(off_mig))
        vm_off.wait_migration_done()
    finally:
        vm_off.close(cleanup, expected_exit=0)

    vm_empty = ShortQmpVm(
        qemu,
        "tb371fc,ufs-enabled=off,geni-i2c-enabled=on",
        out / "empty-se1",
        "empty-se1",
        bin_path=empty_bin,
    )
    try:
        assert vm_empty.qom_get("/machine", "ctn730-reference") is False
        assert vm_empty.qom_get("/machine/geni-i2c-se1", "profile") == "empty-bus-v2"
        assert vm_empty.qom_get("/machine/geni-i2c-se1", "reference-identity") == GENI_EMPTY_PROFILE_ID
        assert vm_empty.qom_get("/machine/geni-i2c-se1", "attached-slaves") == 0
        vm_empty.cmd("cont")
        vm_empty.wait_mailbox_magic(0x454D4D50)
        vm_empty.cmd("stop")
        assert vm_empty.read_ram_words(MAILBOX_ADDR, 2) == (0x454D4D50, 0x408)
    finally:
        vm_empty.close(cleanup, expected_exit=0)

    record(
        "default-off-and-empty-bus-se1-preservation",
        legacy_profile_id=hex(GENI_LEGACY_PROFILE_ID),
        empty_profile_id=hex(GENI_EMPTY_PROFILE_ID),
    )

    # ------------------------------------------------------------------
    # Gates 2..6: CTN730 GPIO160/84/111, WLC-Host protocol, stylus dock & save
    # ------------------------------------------------------------------
    ctn_mig = out / "ctn730.mig"
    vm_src = ShortQmpVm(
        qemu,
        "tb371fc,ufs-enabled=off,ctn730-reference=on",
        out / "ctn-source",
        "ctn-source",
        bin_path=ctn_bin,
        enable_gdb=True,
    )
    try:
        assert vm_src.qom_get("/machine", "ctn730-reference") is True
        try:
            vm_src.qom_set("/machine", "ctn730-reference", False)
            raise AssertionError("qom-set after init must fail")
        except RuntimeError as exc:
            assert "fixed after machine creation" in str(exc), exc

        assert vm_src.qom_get("/machine/geni-i2c-se1", "profile") == "ctn730-bus-v1"
        assert vm_src.qom_get("/machine/geni-i2c-se1", "reference-identity") == GENI_CTN730_PROFILE_ID
        assert vm_src.qom_get("/machine/geni-i2c-se1", "attached-slaves") == 1

        cold = snapshot_ctn_qom(vm_src)
        assert cold == {
            "fw-version": CTN730_FW_VERSION,
            "mode": 0,
            "poll-interval-ms": 0,
            "queue-count": 0,
            "i2c-tx-count": 0,
            "i2c-rx-count": 0,
            "commands-processed": 0,
            "messages-delivered": 0,
            "software-resets": 0,
            "hardware-resets": 0,
            "synthetic-reference-only": True,
            "rf-field-modeled": False,
            "nfc-firmware-modeled": False,
            "in-reset": False,
            "mcu-ready": False,
            "charging-enabled": False,
            "charging-active": False,
            "irq-asserted": False,
            "pen-docked": False,
            "pen-battery-percent": 75,
        }, cold
        record(
            "qom-immutability-and-cold-por-contract",
            se1_profile_id=hex(GENI_CTN730_PROFILE_ID),
            fw_version=hex(CTN730_FW_VERSION),
        )

        # Phase 1: GPIO160 enable, active-high GPIO111 IRQ, split RESET_EVT, WLC commands
        vm_src.cmd("cont")
        vm_src.wait_mailbox_magic(0x43544E31)
        vm_src.cmd("stop")

        p1 = list(vm_src.read_ram_words(MAILBOX_ADDR + 0x10, 19))
        assert p1[0:6] == [0x408, 0, 0, 1, 1, 0x408], [hex(x) for x in p1[0:6]]
        assert_geni_done(p1[6], "boot-reset-evt-hdr")
        assert p1[7] == 1, p1[7]
        assert_geni_done(p1[8], "boot-reset-evt-payload")
        assert p1[9:11] == [0, 0], p1[9:11]

        rx1 = vm_src.read_ram_bytes(RX_BUF_BASE, 0x2C)
        assert rx1[0x00:0x02] == bytes([0x80, 0x03]), rx1[0x00:0x02].hex()
        assert rx1[0x04:0x07] == bytes([0x00, 0x01, 0x00]), rx1[0x04:0x07].hex()
        record(
            "tlmm-gpio160-enable-gpio84-reset-and-boot-reset-evt-handshake",
            enable_gpio=160,
            reset_gpio=84,
            irq_gpio=111,
        )

        for idx, lbl in (
            (11, "dl-reset-cmd"), (12, "dl-reset-rsp"), (13, "dl-reset-evt"),
            (14, "dl-chg-enable-err"), (15, "norm-reset-evt"),
            (16, "bist-rf-on"), (17, "chg-enable-500ms"), (18, "chg-info-undocked"),
        ):
            assert_geni_done(p1[idx], lbl)
        assert rx1[0x08:0x0B] == bytes([0x40, 0x01, 0x00])
        assert rx1[0x0C:0x10] == bytes([0x80, 0x02, 0x01, 0x00])
        assert rx1[0x10:0x13] == bytes([0x50, 0x01, 0x02])
        assert rx1[0x14:0x17] == bytes([0x40, 0x01, 0x00])
        assert rx1[0x18:0x1D] == bytes([0x80, 0x03, 0x00, 0x01, 0x00])
        assert rx1[0x20:0x23] == bytes([0x46, 0x01, 0x00])
        assert rx1[0x24:0x27] == bytes([0x50, 0x01, 0x00])
        assert rx1[0x28:0x2C] == bytes([0x55, 0x02, 0x02, 0x00])

        q1 = snapshot_ctn_qom(vm_src)
        assert q1["charging-enabled"] is True
        assert q1["poll-interval-ms"] == 500
        assert q1["software-resets"] == 2
        assert q1["irq-asserted"] is False
        record(
            "wlc-host-reset-bist-and-charging-enable-disable-protocol",
            poll_interval_ms=q1["poll-interval-ms"],
            software_resets=q1["software-resets"],
        )

        # Phase 2: Dock stylus at 82% SoC -> active-high GPIO111 -> 3 events -> GPIO84 HW reset
        vm_src.qom_set("/machine/ctn730", "pen-battery-percent", 82)
        vm_src.qom_set("/machine/ctn730", "pen-docked", True)
        assert vm_src.qom_get("/machine/ctn730", "irq-asserted") is True
        assert vm_src.qom_get("/machine/ctn730", "queue-count") == 3
        vm_src.write_ram_u32_gdb(MAILBOX_ADDR + 4, 1)
        vm_src.cmd("cont")
        vm_src.wait_mailbox_magic(0x43544E32)
        vm_src.cmd("stop")

        p2 = list(vm_src.read_ram_words(MAILBOX_ADDR + 0x10 + 19 * 4, 14))
        assert p2[0:2] == [1, 1], p2[0:2]
        assert_geni_done(p2[2], "evt-docked")
        assert_geni_done(p2[3], "evt-charge-started")
        assert_geni_done(p2[4], "evt-charge-info-82")
        assert p2[5:7] == [0, 0], p2[5:7]
        assert_geni_done(p2[7], "rsp-chg-info-82")
        assert_geni_done(p2[8], "rsp-chg-disable")
        assert p2[9:12] == [0x408, 0, 1], [hex(x) for x in p2[9:12]]
        assert_geni_done(p2[12], "hw-reset-boot-evt")
        assert_geni_done(p2[13], "re-enable-charge-started")

        rx2 = vm_src.read_ram_bytes(RX_BUF_BASE + 0x2C, 0x28)
        assert rx2[0x00:0x03] == bytes([0x92, 0x01, 0x04])
        assert rx2[0x04:0x07] == bytes([0x94, 0x01, 0x00])
        assert rx2[0x08:0x0F] == bytes([0x95, 0x05, 82, 0, 0, 0, 0])
        assert rx2[0x10:0x14] == bytes([0x55, 0x02, 0x00, 82])
        assert rx2[0x14:0x17] == bytes([0x51, 0x01, 0x00])
        assert rx2[0x18:0x1D] == bytes([0x80, 0x03, 0x00, 0x01, 0x00])
        assert rx2[0x20:0x23] == bytes([0x50, 0x01, 0x00])
        assert rx2[0x24:0x27] == bytes([0x94, 0x01, 0x00])
        assert vm_src.qom_get("/machine/ctn730", "hardware-resets") == 1
        assert vm_src.qom_get("/machine/ctn730", "poll-interval-ms") == 250
        record(
            "stylus-dock-charging-events-soc-query-and-gpio84-hardware-reset",
            hardware_resets=1,
            docked_soc=82,
        )

        # Queue SoC=91% CHARGING_INFO_EVT & migrate with live pending IRQ
        vm_src.qom_set("/machine/ctn730", "pen-battery-percent", 91)
        pre_mig_qom = snapshot_ctn_qom(vm_src)
        assert pre_mig_qom["pen-battery-percent"] == 91
        assert pre_mig_qom["queue-count"] == 1
        assert pre_mig_qom["irq-asserted"] is True
        assert pre_mig_qom["charging-active"] is True

        vm_src.cmd("migrate", file_uri_args(ctn_mig))
        vm_src.wait_migration_done()
        mig_sha = sha256_file(ctn_mig)
        record(
            "vmstate-save-with-pending-wlc-events-and-active-irq",
            stream_bytes=ctn_mig.stat().st_size,
            stream_sha256=mig_sha,
        )
    finally:
        vm_src.close(cleanup, expected_exit=0)

    # ------------------------------------------------------------------
    # Gate 7: Restore VMState & verify migrated CHARGING_INFO_EVT + IRQ clear
    # ------------------------------------------------------------------
    vm_dst = ShortQmpVm(
        qemu,
        "tb371fc,ufs-enabled=off,ctn730-reference=on",
        out / "ctn-target",
        "ctn-target",
        incoming_defer=True,
    )
    try:
        vm_dst.cmd("migrate-incoming", file_uri_args(ctn_mig))
        vm_dst.wait_incoming_done()
        assert sha256_file(ctn_mig) == mig_sha
        assert snapshot_ctn_qom(vm_dst) == pre_mig_qom

        vm_dst.write_ram_u32_gdb(MAILBOX_ADDR + 8, 1)
        vm_dst.cmd("cont")
        vm_dst.wait_mailbox_magic(0x43544E33)
        vm_dst.cmd("stop")

        p3 = list(vm_dst.read_ram_words(MAILBOX_ADDR + 0x10 + 33 * 4, 6))
        assert p3[0:2] == [1, 1], p3[0:2]
        assert_geni_done(p3[2], "migrated-charge-info-evt-91")
        assert p3[3:5] == [0, 0], p3[3:5]
        assert_geni_done(p3[5], "post-mig-chg-info-rsp-91")

        rx3 = vm_dst.read_ram_bytes(RX_BUF_BASE + 0x54, 12)
        assert rx3[0:7] == bytes([0x95, 0x05, 91, 0, 0, 0, 0]), rx3[0:7].hex()
        assert rx3[8:12] == bytes([0x55, 0x02, 0x00, 91]), rx3[8:12].hex()
        assert vm_dst.qom_get("/machine/ctn730", "irq-asserted") is False
        record(
            "vmstate-restore-and-migrated-charging-info-delivery",
            migrated_soc=91,
        )
    finally:
        vm_dst.close(cleanup, expected_exit=0)

    # ------------------------------------------------------------------
    # Gate 8: Bidirectional profile mismatch & corrupted VMState rejection
    # ------------------------------------------------------------------
    rejections = [
        expect_rejected_incoming(
            qemu, "tb371fc,ufs-enabled=off", ctn_mig,
            out / "reject-on-to-off", "reject-on-to-off",
            "load of migration failed: Invalid argument", cleanup,
        ),
        expect_rejected_incoming(
            qemu, "tb371fc,ufs-enabled=off,geni-i2c-enabled=on", ctn_mig,
            out / "reject-on-to-empty-gi22", "reject-on-to-empty-gi22",
            "qcom-sm8250-geni-i2c: invalid migration profile", cleanup,
        ),
        expect_rejected_incoming(
            qemu, "tb371fc,ufs-enabled=off,ctn730-reference=on", off_mig,
            out / "reject-off-to-on", "reject-off-to-on",
            "qcom-sm8250-geni-i2c: invalid migration profile", cleanup,
        ),
    ]

    # Corrupt pen_battery_pct (offset +15 after "CTN7" + 0x28: 4B profile + 1B addr + 10B bools/mode)
    corrupted_mig = out / "ctn730-corrupted.mig"
    raw = bytearray(ctn_mig.read_bytes())
    pos = raw.find(b"\x43\x54\x4e\x37\x28")
    assert pos >= 0, "Missing CTN7 profile + addr in migration stream"
    soc_off = pos + 15
    assert raw[soc_off] == 91, raw[soc_off]
    raw[soc_off] = 150
    corrupted_mig.write_bytes(bytes(raw))
    rejections.append(
        expect_rejected_incoming(
            qemu, "tb371fc,ufs-enabled=off,ctn730-reference=on", corrupted_mig,
            out / "reject-corrupted-soc", "reject-corrupted-soc",
            "ctn730-reference: invalid migration state", cleanup,
        )
    )
    record(
        "vmstate-bidirectional-mismatch-and-corrupted-stream-rejection",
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
        "rf_field_modeled": False,
        "nfc_firmware_modeled": False,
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
        with tempfile.TemporaryDirectory(dir="/tmp", prefix="ctn_out_") as tmp_out:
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
        "rf_field_modeled": False,
        "nfc_firmware_modeled": False,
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
