#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""AArch64 bare-metal TCG and VMState gate for Qualcomm SMB1396 (SMB1398_V3) on GENI SE16."""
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

SCHEMA = "tb371fc-smb1396-reference-v1"
EXPECTED_CHECKS = 8
GENI_LEGACY_PROFILE_ID = 0x47493231
GENI_EMPTY_PROFILE_ID = 0x47493232
GENI_SMB1396_PROFILE_ID = 0x47493244  # "GI2D"
SMB1396_PROFILE_ID = 0x534D3936       # "SM96"
SMB1396_I2C_ADDR = 0x34

MAILBOX_ADDR = 0x81000000
RX_BUF_BASE = 0x81000200
ENTRY_ADDR = 0x80200000

COMMON_SE16_ASM = r"""
geni_se16_init:
    /* Enable GCC wrap_2_s_ahb (0x02) + wrap_2_m_ahb (0x04) + wrap2_s2 (0x40) at 0x00152010 */
    movz x18, #0x2010
    movk x18, #0x0015, lsl #16
    ldr w0, [x18]
    movz w1, #0x46
    orr w0, w0, w1
    str w0, [x18]
    dsb sy

    /* Configure GENI SE16 (x19 = 0x00888000) in FIFO mode */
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

/*
 * geni_txrx(w0=addr, w1=opcode, w2=tx_len, w3=rx_len, w4=tx_w0, w5=tx_w1, x6=rx_dst)
 * Drains RX FIFO before re-reading M_IRQ_STATUS so M_RX_LAST/M_RX_WM clear cleanly.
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
    b.ne 5f
    yield
    b 2b

5:  cbz w3, 9f
6:  ldr w9, [x19, #0x804]
    and w9, w9, #0x0fffffff
    cbz w9, 7f
    ldr w10, [x19, #0x780]
    str w10, [x6], #4
    b 6b

7:  ldr w7, [x19, #0x610]

9:  mvn w8, wzr
    str w8, [x19, #0x618]
    dsb sy
    mov w0, w7
    ret

/* Helper: smb_write_reg16(w11=reg16, w12=val) -> w0=status */
smb_write_reg16:
    mov x15, x30
    mov w0, #0x34
    mov w1, #1
    mov w2, #3
    mov w3, #0
    lsr w4, w11, #8
    and w13, w11, #0xff
    orr w4, w4, w13, lsl #8
    and w13, w12, #0xff
    orr w4, w4, w13, lsl #16
    mov w5, #0
    mov x6, #0
    bl geni_txrx
    ret x15

/* Helper: smb_read_reg16(w11=reg16, w3=len, x6=dst) -> w0=status */
smb_read_reg16:
    mov x15, x30
    mov w0, #0x34
    mov w1, #3
    mov w2, #2
    lsr w4, w11, #8
    and w13, w11, #0xff
    orr w4, w4, w13, lsl #8
    mov w5, #0
    bl geni_txrx
    ret x15
"""

EMPTY_SE16_ASM = r"""
.section .text
.global _start
_start:
    msr daifset, #15
    movz x19, #0x8000
    movk x19, #0x0088, lsl #16
    movz x20, #0x0000
    movk x20, #0x8100, lsl #16
    bl geni_se16_init

    /* Probe 0x34 with 16-bit REVID_TYPE pointer 0x0104 -> expect NACK 0x408 */
    movz w11, #0x0104
    mov w3, #1
    add x6, x20, #0x200
    bl smb_read_reg16
    str w0, [x20, #4]

    movz w9, #0x4d50
    movk w9, #0x454d, lsl #16
    dsb sy
    str w9, [x20, #0]
    dsb sy
1:  wfi
    b 1b
""" + COMMON_SE16_ASM

SMB1396_FULL_ASM = r"""
.section .text
.global _start
_start:
    msr daifset, #15
    movz x19, #0x8000
    movk x19, #0x0088, lsl #16
    movz x20, #0x0000
    movk x20, #0x8100, lsl #16
    add x24, x20, #0x10          /* status words array */
    bl geni_se16_init

    /* ==================================================================
     * Phase 1: REVID/periph probe, DIV2_CP V3 init, DACs, negatives, INT_TEST
     * ================================================================== */
    /* s[0]: 6-byte bulk read 0x0100..0x0105 -> rx+0x00 */
    movz w11, #0x0100
    mov w3, #6
    add x6, x20, #0x200
    bl smb_read_reg16
    str w0, [x24], #4

    /* s[1]: read 0x0108 (REVID_STATUS1) -> rx+0x08 */
    movz w11, #0x0108
    mov w3, #1
    add x6, x20, #0x208
    bl smb_read_reg16
    str w0, [x24], #4

    /* s[2]: read 0x0603 (MISC REV4) -> rx+0x0c */
    movz w11, #0x0603
    mov w3, #1
    add x6, x20, #0x20c
    bl smb_read_reg16
    str w0, [x24], #4

    /* s[3]: read 0x2603 (PERPH0_REVISION4) -> rx+0x10 */
    movz w11, #0x2603
    mov w3, #1
    add x6, x20, #0x210
    bl smb_read_reg16
    str w0, [x24], #4

    /* s[4]: read 0x2703 (PERPH1_REVISION4) -> rx+0x14 */
    movz w11, #0x2703
    mov w3, #1
    add x6, x20, #0x214
    bl smb_read_reg16
    str w0, [x24], #4

    /* s[5]: read initial IIN_SS_DAC 0x2669 (0x0f = 750 mA) -> rx+0x18 */
    movz w11, #0x2669
    mov w3, #1
    add x6, x20, #0x218
    bl smb_read_reg16
    str w0, [x24], #4

    /* s[6]: read initial DIV2_CURRENT 0x2655 (0x07) -> rx+0x1c */
    movz w11, #0x2655
    mov w3, #1
    add x6, x20, #0x21c
    bl smb_read_reg16
    str w0, [x24], #4

    /* s[7..9]: 5-byte bulk reads of INT_SET_TYPE..INT_EN_SET (i2c_pmic_determine_initial_status) */
    movz w11, #0x0611
    mov w3, #5
    add x6, x20, #0x220
    bl smb_read_reg16
    str w0, [x24], #4

    movz w11, #0x2611
    mov w3, #5
    add x6, x20, #0x228
    bl smb_read_reg16
    str w0, [x24], #4

    movz w11, #0x2711
    mov w3, #5
    add x6, x20, #0x230
    bl smb_read_reg16
    str w0, [x24], #4

    /* s[10..11]: split pointer write (STOP) + read of summary 0x0550 -> rx+0x38 */
    mov w0, #0x34
    mov w1, #1
    mov w2, #2
    mov w3, #0
    movz w4, #0x5005
    mov w5, #0
    mov x6, #0
    bl geni_txrx
    str w0, [x24], #4

    mov w0, #0x34
    mov w1, #2
    mov w2, #0
    mov w3, #1
    mov w4, #0
    mov w5, #0
    add x6, x20, #0x238
    bl geni_txrx
    str w0, [x24], #4

    /* --- V3 OVP + DIV2_CP hw_init (smb1398-charger.c) --- */
    /* s[12]: 0x2682 = 0x80 (EN_HV_OV_OPTION2_BIT) */
    movz w11, #0x2682
    mov w12, #0x80
    bl smb_write_reg16
    str w0, [x24], #4

    /* s[13]: 0x27c3 = 0x40 (OVP_14V << 6) */
    movz w11, #0x27c3
    mov w12, #0x40
    bl smb_write_reg16
    str w0, [x24], #4

    /* s[14]: 0x2656 = 0x03 (WIN_OV_500_MV) */
    movz w11, #0x2656
    mov w12, #0x03
    bl smb_write_reg16
    str w0, [x24], #4

    /* s[15]: 0x2637 = 0x00 (WIN_UV_10_MV) */
    movz w11, #0x2637
    mov w12, #0x00
    bl smb_write_reg16
    str w0, [x24], #4

    /* s[16]: 0x2683 = 0x20 (SEL_OUT_VTEMP) */
    movz w11, #0x2683
    mov w12, #0x20
    bl smb_write_reg16
    str w0, [x24], #4

    /* s[17]: 0x2636 = 0x00 (PERPH0_MISC_CFG2) */
    movz w11, #0x2636
    mov w12, #0x00
    bl smb_write_reg16
    str w0, [x24], #4

    /* s[18]: 0x2671 = 0x00 (IREV_REF 200mA) */
    movz w11, #0x2671
    mov w12, #0x00
    bl smb_write_reg16
    str w0, [x24], #4

    /* s[19]: 0x2632 = 0x04 (EN_DIV2_CP) */
    movz w11, #0x2632
    mov w12, #0x04
    bl smb_write_reg16
    str w0, [x24], #4

    /* s[20]: 0x2635 = 0x02 (OP_MODE_COMBO) */
    movz w11, #0x2635
    mov w12, #0x02
    bl smb_write_reg16
    str w0, [x24], #4

    /* s[21]: 0x2634 = 0x08 (SW_EN_SWITCHER_BIT) */
    movz w11, #0x2634
    mov w12, #0x08
    bl smb_write_reg16
    str w0, [x24], #4

    /* DAC masking checks: 0x2669 (mask 0x7f), 0x2660 (mask 0x3f), 0x2663 (0xff) */
    /* s[22]: write 0x2669 = 0xff, s[23]: read -> rx+0x3c (expect 0x7f) */
    movz w11, #0x2669
    mov w12, #0xff
    bl smb_write_reg16
    str w0, [x24], #4
    movz w11, #0x2669
    mov w3, #1
    add x6, x20, #0x23c
    bl smb_read_reg16
    str w0, [x24], #4

    /* s[24]: write 0x2669 = 0x1e (1500 mA stock MIN_ICL) */
    movz w11, #0x2669
    mov w12, #0x1e
    bl smb_write_reg16
    str w0, [x24], #4

    /* s[25]: write 0x2660 = 0xff, s[26]: read -> rx+0x40 (expect 0x3f) */
    movz w11, #0x2660
    mov w12, #0xff
    bl smb_write_reg16
    str w0, [x24], #4
    movz w11, #0x2660
    mov w3, #1
    add x6, x20, #0x240
    bl smb_read_reg16
    str w0, [x24], #4

    /* s[27]: write 0x2660 = 0x1e (3000 mA), s[28]: write 0x2663 = 0x78 (4500 mV) */
    movz w11, #0x2660
    mov w12, #0x1e
    bl smb_write_reg16
    str w0, [x24], #4
    movz w11, #0x2663
    mov w12, #0x78
    bl smb_write_reg16
    str w0, [x24], #4

    /* s[29..32]: readback 0x2682, 0x27c3, 0x2632, 0x2663 -> rx+0x44..0x50 */
    movz w11, #0x2682
    mov w3, #1
    add x6, x20, #0x244
    bl smb_read_reg16
    str w0, [x24], #4
    movz w11, #0x27c3
    mov w3, #1
    add x6, x20, #0x248
    bl smb_read_reg16
    str w0, [x24], #4
    movz w11, #0x2632
    mov w3, #1
    add x6, x20, #0x24c
    bl smb_read_reg16
    str w0, [x24], #4
    movz w11, #0x2663
    mov w3, #1
    add x6, x20, #0x250
    bl smb_read_reg16
    str w0, [x24], #4

    /* --- Negative NACK / abort checks --- */
    /* s[33]: wrong slave address 0x35 -> 0x408 */
    mov w0, #0x35
    mov w1, #1
    mov w2, #2
    mov w3, #0
    movz w4, #0x0401
    mov w5, #0
    mov x6, #0
    bl geni_txrx
    str w0, [x24], #4

    /* s[34]: unsupported 16-bit pointer 0x26ff -> 0x408 */
    movz w11, #0x26ff
    mov w3, #1
    add x6, x20, #0x254
    bl smb_read_reg16
    str w0, [x24], #4

    /* s[35]: write to read-only REVID_REV4 0x0103 -> 0x408 */
    movz w11, #0x0103
    mov w12, #0x99
    bl smb_write_reg16
    str w0, [x24], #4

    /* s[36]: write to read-only MODE_STATUS 0x2641 -> 0x408 */
    movz w11, #0x2641
    mov w12, #0xff
    bl smb_write_reg16
    str w0, [x24], #4

    /* s[37]: read spanning unsupported 0x2646..0x2647 -> 0x208 (FAILURE|GP0), rx+0x58=0x00 */
    movz w11, #0x2646
    mov w3, #2
    add x6, x20, #0x258
    bl smb_read_reg16
    str w0, [x24], #4

    /* --- i2c_pmic_toggle_stat() INT_TEST on periph 0 (0x0600) --- */
    /* s[38]: 0x0615 = 0x01 (EN_SET) */
    movz w11, #0x0615
    mov w12, #0x01
    bl smb_write_reg16
    str w0, [x24], #4
    /* s[39]: 0x06e0 = 0x80 (INT_TEST_MODE_EN) */
    movz w11, #0x06e0
    mov w12, #0x80
    bl smb_write_reg16
    str w0, [x24], #4
    /* s[40]: 0x06e1 = 0x01 (INT_TEST_VAL) */
    movz w11, #0x06e1
    mov w12, #0x01
    bl smb_write_reg16
    str w0, [x24], #4
    /* s[41]: read 0x0550 -> rx+0x5c (expect 0x01) */
    movz w11, #0x0550
    mov w3, #1
    add x6, x20, #0x25c
    bl smb_read_reg16
    str w0, [x24], #4
    /* s[42]: read 0x0618..0x0619 (2B) -> rx+0x60 (expect 0x01, 0x01) */
    movz w11, #0x0618
    mov w3, #2
    add x6, x20, #0x260
    bl smb_read_reg16
    str w0, [x24], #4
    /* s[43]: 0x06e1 = 0x00, s[44]: 0x0614 = 0x01 (LATCHED_CLR) */
    movz w11, #0x06e1
    mov w12, #0x00
    bl smb_write_reg16
    str w0, [x24], #4
    movz w11, #0x0614
    mov w12, #0x01
    bl smb_write_reg16
    str w0, [x24], #4
    /* s[45]: read 0x0550 -> rx+0x64 (expect 0x00) */
    movz w11, #0x0550
    mov w3, #1
    add x6, x20, #0x264
    bl smb_read_reg16
    str w0, [x24], #4
    /* s[46]: 0x06e0 = 0x00, s[47]: 0x0616 = 0x01 (EN_CLR) */
    movz w11, #0x06e0
    mov w12, #0x00
    bl smb_write_reg16
    str w0, [x24], #4
    movz w11, #0x0616
    mov w12, #0x01
    bl smb_write_reg16
    str w0, [x24], #4

    /* Enable PERPH0 TEMP_SHDWN (bit 1) + USB_OVLO (bit 7) and PERPH1 DIV2_ILIM (bit 5) */
    /* s[48]: 0x2615 = 0x82, s[49]: 0x2715 = 0x20 */
    movz w11, #0x2615
    mov w12, #0x82
    bl smb_write_reg16
    str w0, [x24], #4
    movz w11, #0x2715
    mov w12, #0x20
    bl smb_write_reg16
    str w0, [x24], #4

    /* Signal Phase 1 done: "SM91" (0x534d3931) */
    movz w9, #0x3931
    movk w9, #0x534d, lsl #16
    dsb sy
    str w9, [x20, #0]
    dsb sy

10: ldr w9, [x20, #4]
    cbnz w9, 11f
    yield
    b 10b

    /* ==================================================================
     * Phase 2: USB_IN present -> switcher enable, slave enable, suspend toggle
     * ================================================================== */
11: /* p2[0] = s[50]: read INPUT_STATUS 0x2609 -> rx+0x68 (expect 0x02) */
    movz w11, #0x2609
    mov w3, #1
    add x6, x20, #0x268
    bl smb_read_reg16
    str w0, [x24], #4

    /* p2[1..2]: write 0x2631 = 0x01 (EN_SWITCHER), read 0x2641 -> rx+0x6c (expect 0xcb) */
    movz w11, #0x2631
    mov w12, #0x01
    bl smb_write_reg16
    str w0, [x24], #4
    movz w11, #0x2641
    mov w3, #1
    add x6, x20, #0x26c
    bl smb_read_reg16
    str w0, [x24], #4

    /* p2[3..4]: write 0x2631 = 0x03 (EN_SLAVE|EN_SWITCHER), read 0x2641 -> rx+0x70 (expect 0xeb) */
    movz w11, #0x2631
    mov w12, #0x03
    bl smb_write_reg16
    str w0, [x24], #4
    movz w11, #0x2641
    mov w3, #1
    add x6, x20, #0x270
    bl smb_read_reg16
    str w0, [x24], #4

    /* p2[5..6]: write 0x2630 = 0x01 (USB_SUSPEND), read 0x2641 -> rx+0x74 (expect 0x00) */
    movz w11, #0x2630
    mov w12, #0x01
    bl smb_write_reg16
    str w0, [x24], #4
    movz w11, #0x2641
    mov w3, #1
    add x6, x20, #0x274
    bl smb_read_reg16
    str w0, [x24], #4

    /* p2[7..8]: write 0x2630 = 0x00 (unsuspend), read 0x2641 -> rx+0x78 (expect 0xeb) */
    movz w11, #0x2630
    mov w12, #0x00
    bl smb_write_reg16
    str w0, [x24], #4
    movz w11, #0x2641
    mov w3, #1
    add x6, x20, #0x278
    bl smb_read_reg16
    str w0, [x24], #4

    /* Signal Phase 2 done: "SM92" (0x534d3932) */
    movz w9, #0x3932
    movk w9, #0x534d, lsl #16
    dsb sy
    str w9, [x20, #0]
    dsb sy

12: ldr w9, [x20, #8]
    cbnz w9, 13f
    yield
    b 12b

    /* ==================================================================
     * Phase 3 (post-migration): read migrated faults & summary IRQ, clear W1C
     * ================================================================== */
13: /* p3[0] = s[59]: read 0x0550 -> rx+0x7c (expect 0x06) */
    movz w11, #0x0550
    mov w3, #1
    add x6, x20, #0x27c
    bl smb_read_reg16
    str w0, [x24], #4

    /* p3[1]: read 0x2618 -> rx+0x80 (expect 0x02) */
    movz w11, #0x2618
    mov w3, #1
    add x6, x20, #0x280
    bl smb_read_reg16
    str w0, [x24], #4

    /* p3[2]: read 0x2644 (FAULT) -> rx+0x84 (expect 0x02) */
    movz w11, #0x2644
    mov w3, #1
    add x6, x20, #0x284
    bl smb_read_reg16
    str w0, [x24], #4

    /* p3[3]: read 0x2641 (MODE_STATUS) -> rx+0x88 (expect 0x00 while fault active) */
    movz w11, #0x2641
    mov w3, #1
    add x6, x20, #0x288
    bl smb_read_reg16
    str w0, [x24], #4

    /* p3[4]: read 0x2718 -> rx+0x8c (expect 0x20) */
    movz w11, #0x2718
    mov w3, #1
    add x6, x20, #0x28c
    bl smb_read_reg16
    str w0, [x24], #4

    /* p3[5]: read 0x2646 (IIN_REGULATION) -> rx+0x90 (expect 0x01) */
    movz w11, #0x2646
    mov w3, #1
    add x6, x20, #0x290
    bl smb_read_reg16
    str w0, [x24], #4

    /* p3[6..7]: W1C ack 0x2614 = 0x02 and 0x2714 = 0x20 */
    movz w11, #0x2614
    mov w12, #0x02
    bl smb_write_reg16
    str w0, [x24], #4
    movz w11, #0x2714
    mov w12, #0x20
    bl smb_write_reg16
    str w0, [x24], #4

    /* p3[8]: read 0x0550 -> rx+0x94 (expect 0x00) */
    movz w11, #0x0550
    mov w3, #1
    add x6, x20, #0x294
    bl smb_read_reg16
    str w0, [x24], #4

    /* p3[9]: read migrated IIN DAC 0x2669 -> rx+0x98 (expect 0x1e) */
    movz w11, #0x2669
    mov w3, #1
    add x6, x20, #0x298
    bl smb_read_reg16
    str w0, [x24], #4

    /* Signal Phase 3 done: "SM93" (0x534d3933) */
    movz w9, #0x3933
    movk w9, #0x534d, lsl #16
    dsb sy
    str w9, [x20, #0]
    dsb sy

14: ldr w9, [x20, #12]
    cbnz w9, 15f
    yield
    b 14b

    /* Phase 4 (after host clears RT faults): verify MODE_STATUS recovers to 0xeb */
15: /* p4[0] = s[69]: read 0x2641 -> rx+0x9c (expect 0xeb) */
    movz w11, #0x2641
    mov w3, #1
    add x6, x20, #0x29c
    bl smb_read_reg16
    str w0, [x24], #4

    movz w9, #0x3934
    movk w9, #0x534d, lsl #16
    dsb sy
    str w9, [x20, #0]
    dsb sy
16: wfi
    b 16b
""" + COMMON_SE16_ASM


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


def assert_geni_done(status: int, label: str) -> None:
    assert (status & 0x000007FE) == 0, f"{label}: error bits {status:#x}"
    assert status == 1, f"{label}: expected M_DONE=0x1, got {status:#x}"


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
    """QEMU wrapper using a short /tmp/smb_* AF_UNIX socket."""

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
        self.sock_dir = tempfile.TemporaryDirectory(dir="/tmp", prefix="smb_")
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
        for fh in (self.stream, self.sock):
            try:
                fh.close()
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


def expect_rejected_incoming(
    qemu: str,
    machine: str,
    mig_path: Path,
    log_dir: Path,
    label: str,
    needle: str,
    cleanup: list[dict],
) -> dict:
    before_sha = sha256_file(mig_path)
    vm = ShortQmpVm(qemu, machine, log_dir, label, incoming_defer=True)
    try:
        try:
            vm.cmd("migrate-incoming", file_uri_args(mig_path))
            deadline = time.monotonic() + 10.0
            while vm.proc.poll() is None and time.monotonic() < deadline:
                time.sleep(0.02)
        except RuntimeError:
            pass
        stderr = vm.stderr_text()
        assert needle in stderr, f"{label}: missing {needle!r} in:\n{stderr}"
        assert sha256_file(mig_path) == before_sha
        rc = vm.proc.wait(timeout=10.0)
        assert rc != 0, f"{label}: expected non-zero exit"
        return {"fixture": label, "exit_code": rc, "matched_diagnostic": needle}
    finally:
        vm.close(cleanup, expected_exit=vm.proc.returncode or 1)


def snapshot_smb_qom(vm: ShortQmpVm) -> dict:
    props = (
        "reference-identity",
        "model-name",
        "chip-version",
        "summary-irq-status",
        "mode-status",
        "iin-limit-ma",
        "ichg-target-ma",
        "tx-bytes",
        "rx-bytes",
        "register-writes",
        "irq-assertions",
        "misc-rt-sts",
        "perph0-rt-sts",
        "perph1-rt-sts",
        "usb-in-present",
        "wls-in-present",
        "switcher-active",
        "irq-asserted",
        "synthetic-reference-only",
        "analog-power-modeled",
        "thermal-physics-modeled",
    )
    return {p: vm.qom_get("/machine/smb1396", p) for p in props}


def run_all_checks(qemu: str, out: Path) -> dict:
    qemu_before_sha = sha256_file(qemu)
    asm_dir = out / "asm"
    asm_dir.mkdir(parents=True, exist_ok=True)
    empty_bin = assemble_flat_binary(EMPTY_SE16_ASM, asm_dir, "empty_se16")
    full_bin = assemble_flat_binary(SMB1396_FULL_ASM, asm_dir, "smb1396_full")

    checks: list[dict] = []
    cleanup: list[dict] = []

    def record(name: str, **details) -> None:
        checks.append({"name": name, "passed": True, **details})

    # Gate 1: Default-off machine preserves disabled GI21 SE16
    off_mig = out / "se16-default-off.mig"
    vm_off = ShortQmpVm(qemu, "tb371fc,ufs-enabled=off", out / "default-off", "default-off")
    try:
        assert vm_off.qom_get("/machine", "smb1396-reference") is False
        assert vm_off.qom_get("/machine/geni-i2c-se16", "reference-identity") == GENI_LEGACY_PROFILE_ID
        assert vm_off.qom_get("/machine/geni-i2c-se16", "profile") == "disabled"
        assert vm_off.qom_get("/machine/geni-i2c-se16", "attached-slaves") == 0
        children = [c["name"] for c in vm_off.cmd("qom-list", {"path": "/machine"})]
        assert "smb1396" not in children
        vm_off.cmd("migrate", file_uri_args(off_mig))
        vm_off.wait_migration_done()
        record("default-off-preserves-gi21-disabled-se16", mig_bytes=off_mig.stat().st_size)
    finally:
        vm_off.close(cleanup, expected_exit=0)

    # Gate 2: Empty GI22 SE16 NACKs 0x34 from real AArch64 CPU
    vm_empty = ShortQmpVm(
        qemu,
        "tb371fc,ufs-enabled=off,geni-i2c-enabled=on",
        out / "empty-gi22",
        "empty-gi22",
        bin_path=empty_bin,
    )
    try:
        assert vm_empty.qom_get("/machine/geni-i2c-se16", "reference-identity") == GENI_EMPTY_PROFILE_ID
        assert vm_empty.qom_get("/machine/geni-i2c-se16", "attached-slaves") == 0
        vm_empty.cmd("cont")
        vm_empty.wait_mailbox_magic(0x454D4D50)
        vm_empty.cmd("stop")
        status = vm_empty.read_ram_words(MAILBOX_ADDR + 4, 1)[0]
        assert status == 0x408, hex(status)
        record("empty-gi22-se16-nacks-0x34", probe_status=hex(status))
    finally:
        vm_empty.close(cleanup, expected_exit=0)

    # Gates 3..6: Live bare-metal TCG run on smb1396-reference=on
    smb_mig = out / "smb1396-active.mig"
    vm_src = ShortQmpVm(
        qemu,
        "tb371fc,ufs-enabled=off,smb1396-reference=on",
        out / "smb-source",
        "smb-source",
        bin_path=full_bin,
        enable_gdb=True,
    )
    try:
        assert vm_src.qom_get("/machine", "smb1396-reference") is True
        assert vm_src.qom_get("/machine/geni-i2c-se16", "reference-identity") == GENI_SMB1396_PROFILE_ID
        assert vm_src.qom_get("/machine/geni-i2c-se16", "profile") == "smb1396-bus-v1"
        assert vm_src.qom_get("/machine/geni-i2c-se16", "attached-slaves") == 1
        assert vm_src.qom_get("/machine/geni-i2c-se16", "physical-base") == 0x00888000
        assert vm_src.qom_get("/machine/geni-i2c-se16", "interrupt-spi") == 584
        assert vm_src.qom_get("/machine/geni-i2c-se16", "wrapper-index") == 2
        assert vm_src.qom_get("/machine/smb1396", "reference-identity") == SMB1396_PROFILE_ID
        assert vm_src.qom_get("/machine/smb1396", "model-name") == "SMB1398_V3"
        assert vm_src.qom_get("/machine/smb1396", "chip-version") == 3
        assert vm_src.qom_get("/machine/smb1396", "iin-limit-ma") == 750
        assert vm_src.qom_get("/machine/smb1396", "synthetic-reference-only") is True
        assert vm_src.qom_get("/machine/smb1396", "analog-power-modeled") is False
        assert vm_src.qom_get("/machine/smb1396", "thermal-physics-modeled") is False

        # Immutable property after creation
        try:
            vm_src.qom_set("/machine", "smb1396-reference", False)
            raise AssertionError("smb1396-reference allowed runtime mutation")
        except RuntimeError as exc:
            assert "fixed after machine creation" in str(exc), exc

        vm_src.cmd("cont")
        vm_src.wait_mailbox_magic(0x534D3931)
        vm_src.cmd("stop")

        s = list(vm_src.read_ram_words(MAILBOX_ADDR + 0x10, 50))
        rx = vm_src.read_ram_bytes(RX_BUF_BASE, 0x68)

        # Gate 3: REVID, periph revision V3, initial DACs, 5-byte bulk IRQ probe, split read
        for idx in range(12):
            assert_geni_done(s[idx], f"gate3-s[{idx}]")
        assert rx[0x00:0x06] == bytes([0x00, 0x00, 0x00, 0x03, 0x51, 0x23]), rx[0x00:0x06].hex()
        assert rx[0x08] == 0x00
        assert rx[0x0c] == 0x03
        assert rx[0x10] == 0x03
        assert rx[0x14] == 0x03
        assert rx[0x18] == 0x0f  # 750 mA DT default
        assert rx[0x1c] == 0x07  # DIV2_CURRENT default
        for off in (0x20, 0x28, 0x30):
            assert rx[off:off + 5] == bytes([0xff, 0xff, 0x00, 0x00, 0x00]), rx[off:off + 5].hex()
        assert rx[0x38] == 0x00  # split read 0x0550
        record("revid-and-periph-revision-v3-probe", revid_hex=rx[0x00:0x06].hex())

        # Gate 4: DIV2_CP V3 hw_init, DAC masking, and negative NACK/abort checks
        for idx in range(12, 33):
            assert_geni_done(s[idx], f"gate4-s[{idx}]")
        assert rx[0x3c] == 0x7f, hex(rx[0x3c])
        assert rx[0x40] == 0x3f, hex(rx[0x40])
        assert rx[0x44] == 0x80, hex(rx[0x44])  # 0x2682
        assert rx[0x48] == 0x40, hex(rx[0x48])  # 0x27c3 OVP_14V
        assert rx[0x4c] == 0x04, hex(rx[0x4c])  # 0x2632 EN_DIV2_CP
        assert rx[0x50] == 0x78, hex(rx[0x50])  # 0x2663 VOUT_DAC
        assert s[33] == 0x408, hex(s[33])       # wrong addr 0x35
        assert s[34] == 0x408, hex(s[34])       # unsupported 0x26ff
        assert s[35] == 0x408, hex(s[35])       # RO 0x0103
        assert s[36] == 0x408, hex(s[36])       # RO 0x2641
        assert s[37] == 0x208, hex(s[37])       # read crossing 0x2646->0x2647
        assert rx[0x58] == 0x00
        assert vm_src.qom_get("/machine/smb1396", "iin-limit-ma") == 1500
        assert vm_src.qom_get("/machine/smb1396", "ichg-target-ma") == 3000
        record(
            "div2-cp-v3-hw-init-dac-masking-and-nacks",
            iin_ma=1500,
            ichg_ma=3000,
            nack_statuses=[hex(x) for x in s[33:38]],
        )

        # Gate 5: qcom-i2c-pmic INT_TEST summary IRQ & W1C ack
        for idx in range(38, 50):
            assert_geni_done(s[idx], f"gate5-s[{idx}]")
        assert rx[0x5c] == 0x01, hex(rx[0x5c])
        assert rx[0x60:0x62] == bytes([0x01, 0x01]), rx[0x60:0x62].hex()
        assert rx[0x64] == 0x00, hex(rx[0x64])
        assert vm_src.qom_get("/machine/smb1396", "irq-assertions") == 1
        assert vm_src.qom_get("/machine/smb1396", "irq-asserted") is False
        assert vm_src.qom_get("/machine/smb1396", "summary-irq-status") == 0
        record("i2c-pmic-int-test-summary-and-w1c-ack", irq_assertions=1)

        # Gate 6: USB_IN switcher transitions, fault IRQ injection & VMState save
        vm_src.qom_set("/machine/smb1396", "usb-in-present", True)
        vm_src.write_ram_u32_gdb(MAILBOX_ADDR + 4, 1)
        vm_src.cmd("cont")
        vm_src.wait_mailbox_magic(0x534D3932)
        vm_src.cmd("stop")

        p2 = list(vm_src.read_ram_words(MAILBOX_ADDR + 0x10 + 50 * 4, 9))
        for idx, st in enumerate(p2):
            assert_geni_done(st, f"gate6-p2[{idx}]")
        rx2 = vm_src.read_ram_bytes(RX_BUF_BASE + 0x68, 0x14)
        assert rx2[0x00] == 0x02, hex(rx2[0x00])  # INPUT_USB_IN
        assert rx2[0x04] == 0xcb, hex(rx2[0x04])  # master DIV2_CP active
        assert rx2[0x08] == 0xeb, hex(rx2[0x08])  # master + slave active
        assert rx2[0x0c] == 0x00, hex(rx2[0x0c])  # suspended -> off
        assert rx2[0x10] == 0xeb, hex(rx2[0x10])  # unsuspended -> active
        assert vm_src.qom_get("/machine/smb1396", "switcher-active") is True

        # Inject PERPH0 TEMP_SHUTDOWN (0x02) + PERPH1 DIV2_ILIM (0x20) before save
        vm_src.qom_set("/machine/smb1396", "perph0-rt-sts", 0x02)
        vm_src.qom_set("/machine/smb1396", "perph1-rt-sts", 0x20)
        pre_mig_qom = snapshot_smb_qom(vm_src)
        assert pre_mig_qom["summary-irq-status"] == 0x06
        assert pre_mig_qom["irq-asserted"] is True
        assert pre_mig_qom["switcher-active"] is False
        assert pre_mig_qom["mode-status"] == 0
        assert pre_mig_qom["irq-assertions"] == 2

        vm_src.cmd("migrate", file_uri_args(smb_mig))
        vm_src.wait_migration_done()
        mig_sha = sha256_file(smb_mig)
        record(
            "usb-in-switcher-enable-fault-irq-and-vmstate-save",
            stream_bytes=smb_mig.stat().st_size,
            stream_sha256=mig_sha,
        )
    finally:
        vm_src.close(cleanup, expected_exit=0)

    # Gate 7: Restore VMState, verify migrated faults, W1C ack, and recovery
    vm_dst = ShortQmpVm(
        qemu,
        "tb371fc,ufs-enabled=off,smb1396-reference=on",
        out / "smb-target",
        "smb-target",
        incoming_defer=True,
    )
    try:
        vm_dst.cmd("migrate-incoming", file_uri_args(smb_mig))
        vm_dst.wait_incoming_done()
        assert sha256_file(smb_mig) == mig_sha
        assert snapshot_smb_qom(vm_dst) == pre_mig_qom

        vm_dst.write_ram_u32_gdb(MAILBOX_ADDR + 8, 1)
        vm_dst.cmd("cont")
        vm_dst.wait_mailbox_magic(0x534D3933)
        vm_dst.cmd("stop")

        p3 = list(vm_dst.read_ram_words(MAILBOX_ADDR + 0x10 + 59 * 4, 10))
        for idx, st in enumerate(p3):
            assert_geni_done(st, f"gate7-p3[{idx}]")
        rx3 = vm_dst.read_ram_bytes(RX_BUF_BASE + 0x7c, 0x20)
        assert rx3[0x00] == 0x06, hex(rx3[0x00])  # summary bits 1|2
        assert rx3[0x04] == 0x02, hex(rx3[0x04])  # 0x2618 TEMP_SHDWN
        assert rx3[0x08] == 0x02, hex(rx3[0x08])  # 0x2644 FAULT
        assert rx3[0x0c] == 0x00, hex(rx3[0x0c])  # 0x2641 blocked
        assert rx3[0x10] == 0x20, hex(rx3[0x10])  # 0x2718 DIV2_ILIM
        assert rx3[0x14] == 0x01, hex(rx3[0x14])  # 0x2646 DIV2_IN_ILIM
        assert rx3[0x18] == 0x00, hex(rx3[0x18])  # 0x0550 cleared
        assert rx3[0x1c] == 0x1e, hex(rx3[0x1c])  # 0x2669 retained
        assert vm_dst.qom_get("/machine/smb1396", "irq-asserted") is False
        assert vm_dst.qom_get("/machine/smb1396", "summary-irq-status") == 0

        # Clear RT faults and verify switcher recovers to 0xeb
        vm_dst.qom_set("/machine/smb1396", "perph0-rt-sts", 0)
        vm_dst.qom_set("/machine/smb1396", "perph1-rt-sts", 0)
        vm_dst.write_ram_u32_gdb(MAILBOX_ADDR + 12, 1)
        vm_dst.cmd("cont")
        vm_dst.wait_mailbox_magic(0x534D3934)
        vm_dst.cmd("stop")
        p4 = vm_dst.read_ram_words(MAILBOX_ADDR + 0x10 + 69 * 4, 1)[0]
        assert_geni_done(p4, "gate7-p4[0]")
        mode_after = vm_dst.read_ram_bytes(RX_BUF_BASE + 0x9c, 1)[0]
        assert mode_after == 0xeb, hex(mode_after)
        assert vm_dst.qom_get("/machine/smb1396", "switcher-active") is True
        record("vmstate-restore-fault-read-irq-clear-and-recovery", recovered_mode=hex(mode_after))
    finally:
        vm_dst.close(cleanup, expected_exit=0)

    # Gate 8: Bidirectional profile mismatch & corrupted VMState rejection
    rejections = [
        expect_rejected_incoming(
            qemu, "tb371fc,ufs-enabled=off", smb_mig,
            out / "reject-gi2d-to-gi21", "reject-gi2d-to-gi21",
            "load of migration failed: Invalid argument", cleanup,
        ),
        expect_rejected_incoming(
            qemu, "tb371fc,ufs-enabled=off,geni-i2c-enabled=on", smb_mig,
            out / "reject-gi2d-to-gi22", "reject-gi2d-to-gi22",
            "qcom-sm8250-geni-i2c: invalid migration profile", cleanup,
        ),
        expect_rejected_incoming(
            qemu, "tb371fc,ufs-enabled=off,smb1396-reference=on", off_mig,
            out / "reject-gi21-to-gi2d", "reject-gi21-to-gi2d",
            "qcom-sm8250-geni-i2c: invalid migration profile", cleanup,
        ),
    ]

    raw = bytearray(smb_mig.read_bytes())
    pos = raw.find(b"\x53\x4d\x39\x36\x34")  # "SM96" + addr 0x34
    assert pos >= 0, "Missing SM96 profile + addr needle in migration stream"
    assert raw[pos + 13] == 1, raw[pos + 13]
    assert raw[pos + 15:pos + 18] == b"\x00\x02\x20", raw[pos + 15:pos + 18].hex()
    assert raw[pos + 36] == 0, raw[pos + 36]
    assert raw[pos + 66] == 0x1e, hex(raw[pos + 66])

    corrupt_mid = bytearray(raw)
    corrupt_mid[pos + 36] = 0x04  # reserved bit in int_mid_sel[0]
    corrupt_mid_path = out / "smb1396-corrupt-mid.mig"
    corrupt_mid_path.write_bytes(bytes(corrupt_mid))
    rejections.append(
        expect_rejected_incoming(
            qemu, "tb371fc,ufs-enabled=off,smb1396-reference=on", corrupt_mid_path,
            out / "reject-corrupt-mid", "reject-corrupt-mid",
            "smb1396-reference: incompatible profile or invalid state", cleanup,
        )
    )

    corrupt_dac = bytearray(raw)
    corrupt_dac[pos + 66] = 0xfe  # reserved bit 7 in IIN_SS_DAC_TARGET_REG
    corrupt_dac_path = out / "smb1396-corrupt-dac.mig"
    corrupt_dac_path.write_bytes(bytes(corrupt_dac))
    rejections.append(
        expect_rejected_incoming(
            qemu, "tb371fc,ufs-enabled=off,smb1396-reference=on", corrupt_dac_path,
            out / "reject-corrupt-dac", "reject-corrupt-dac",
            "smb1396-reference: incompatible profile or invalid state", cleanup,
        )
    )
    record("vmstate-bidirectional-mismatch-and-corrupted-stream-rejection",
           rejected_cases=rejections)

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
        "analog_power_modeled": False,
        "thermal_physics_modeled": False,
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
        with tempfile.TemporaryDirectory(dir="/tmp", prefix="smb_out_") as tmp_out:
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
        "analog_power_modeled": False,
        "thermal_physics_modeled": False,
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
