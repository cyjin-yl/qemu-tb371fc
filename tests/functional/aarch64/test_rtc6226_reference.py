#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""AArch64 bare-metal TCG and VMState gate for Richwave RTC6226 on SE15 (standalone & full SE15 coexistence)."""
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

SCHEMA = "tb371fc-rtc6226-reference-v1"
EXPECTED_CHECKS = 9

GENI_LEGACY_PROFILE_ID = 0x47493231
GENI_EMPTY_PROFILE_ID = 0x47493232
GENI_TFA_PROFILE_ID = 0x47493238
GENI_NB7_PROFILE_ID = 0x47493241
GENI_SE15_COEXIST_PROFILE_ID = 0x47493242
GENI_RTC_PROFILE_ID = 0x47493246
GENI_SE15_TFA_RTC_PROFILE_ID = 0x47493247
GENI_SE15_NB7_RTC_PROFILE_ID = 0x47493248
GENI_SE15_ALL_PROFILE_ID = 0x47493249

RTC_PROFILE_ID = 0x52543632  # "RT62"
RTC_I2C_ADDR = 0x64
RTC_DEVICE_ID = 0x1688
RTC_CHIP_ID = 0x1120
RTC_PHASE_IDLE = 0
RTC_PHASE_SEND = 1
RTC_PHASE_RECV = 2
RTC_REG_COUNT = 256
NB7_CHIP_VERSION = 0x01
TFA_REVISION = 0x1A94

MAILBOX_ADDR = 0x81000000
ENTRY_ADDR = 0x80200000


def rtc_vmstate_offsets(raw: bytes | bytearray) -> dict[str, int]:
    """Locate RTC6226State fields after its big-endian RT62 profile tag.

    VMSTATE_I2C_SLAVE serializes the one-byte address before this struct's
    fields.  After RT62 + version come profile(u32), three bools, channel(u16),
    registers(u16[256]), then the transfer fields; every multi-byte field is
    big-endian in the migration stream.
    """
    pos = raw.find(b"RT62")
    assert pos > 0, "Missing unique RT62 profile tag in RTC6226 stream"
    assert raw.find(b"RT62", pos + 1) == -1, "Duplicate RT62 profile tag"
    pointer_valid_off = pos + 4 + 3 + 2 + RTC_REG_COUNT * 2
    phase_off = pointer_valid_off + 4
    return {
        "address": pos - 1,
        "pointer_valid": pointer_valid_off,
        "phase": phase_off,
        "received": phase_off + 1,
        "sent": phase_off + 1 + 1 + 2,
    }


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

/* x0 = TLMM pin base, w1 = high(1)/low(0) */
tlmm_drive:
    lsl w2, w1, #1
    str w2, [x0, #4]
    mov w2, #0x200
    str w2, [x0, #0]
    dsb sy
    ret

/* Write [reg, hi, lo]: w0 = addr, w1 = reg, w2 = val16 -> w0 = M_STATUS */
i2c_write_reg16:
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
    b.ne 32f
    and w3, w1, #0xff
    ubfx w5, w2, #8, #8
    orr w3, w3, w5, lsl #8
    and w5, w2, #0xff
    orr w3, w3, w5, lsl #16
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

/* Read 16-bit BE reg: w0 = addr, w1 = reg -> w0 = M_STATUS, w1 = val16 */
i2c_read_reg16:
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
    and w2, w6, #0xff
    ubfx w3, w6, #8, #8
    orr w1, w3, w2, lsl #8
    ldr w4, [x19, #0x610]
    mvn w2, wzr
    str w2, [x19, #0x618]
    dsb sy
    mov w0, w4
    ret
35: mov w1, #0xffff
    mvn w2, wzr
    str w2, [x19, #0x618]
    dsb sy
    mov w0, w4
    ret

/* Read 32 bytes (8 x u32 LE FIFO words): w0 = addr, w1 = reg, x6 = dst -> w0 = M_STATUS */
i2c_read_32b:
    mvn w2, wzr
    str w2, [x19, #0x618]
    mov w2, #1
    str w2, [x19, #0x26c]
    mov w2, #32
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
36: ldr w4, [x19, #0x610]
    movz w5, #0x043d
    tst w4, w5
    b.eq 36b
    movz w5, #0x043c
    tst w4, w5
    b.ne 39f
    mov w7, #8
37: ldr w2, [x19, #0x780]
    str w2, [x6], #4
    subs w7, w7, #1
    b.ne 37b
    ldr w4, [x19, #0x610]
39: mvn w2, wzr
    str w2, [x19, #0x618]
    dsb sy
    mov w0, w4
    ret

/* Read 8-bit reg (NB7VPQ904M): w0 = addr, w1 = reg -> w0 = M_STATUS, w1 = val8 */
i2c_read_reg8:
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
    and w1, w6, #0xff
    ldr w4, [x19, #0x610]
    mvn w2, wzr
    str w2, [x19, #0x618]
    dsb sy
    mov w0, w4
    ret
45: mov w1, #0xff
    mvn w2, wzr
    str w2, [x19, #0x618]
    dsb sy
    mov w0, w4
    ret

/* Read 2 bytes, but wait for M_DONE before touching RX_FIFO. */
i2c_read_2b_wait_done:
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
    b.ne 48f
    and w2, w1, #0xff
    str w2, [x19, #0x700]
    dsb sy
46: ldr w4, [x19, #0x610]
    tst w4, #1
    b.ne 47f
    tst w4, #0x7fe
    b.ne 47f
    b 46b
47: ldr w6, [x19, #0x780]
    and w2, w6, #0xff
    ubfx w3, w6, #8, #8
    orr w1, w3, w2, lsl #8
    mvn w2, wzr
    str w2, [x19, #0x618]
    dsb sy
    mov w0, w4
    ret
48: mov w1, #0xffff
    mvn w2, wzr
    str w2, [x19, #0x618]
    dsb sy
    mov w0, w4
    ret
"""

STANDALONE_ASM = r"""
.text
.global _start
_start:
    movz x19, #0x4000
    movk x19, #0x0088, lsl #16   /* GENI SE15 */
    movz x20, #0x0000
    movk x20, #0x8100, lsl #16   /* MAILBOX */
    add x21, x20, #0x20          /* pairs array */
    bl geni_se15_init

    /* [0..2] POR reads: DEVICEID(0x00)=0x1688, CHIPID(0x01)=0x1120, POWERCFG(0x06)=0x4000 */
    mov w0, #0x64
    mov w1, #0x00
    bl i2c_read_reg16
    str w0, [x21], #4
    str w1, [x21], #4

    mov w0, #0x64
    mov w1, #0x01
    bl i2c_read_reg16
    str w0, [x21], #4
    str w1, [x21], #4

    mov w0, #0x64
    mov w1, #0x06
    bl i2c_read_reg16
    str w0, [x21], #4
    str w1, [x21], #4

    /* [3..4] Wakeup sequence: write 0x00=0x16aa (soft-reset), 0x00=0x96aa (boot) */
    mov w0, #0x64
    mov w1, #0x00
    movz w2, #0x16aa
    bl i2c_write_reg16
    str w0, [x21], #4
    str wzr, [x21], #4

    mov w0, #0x64
    mov w1, #0x00
    movz w2, #0x96aa
    bl i2c_write_reg16
    str w0, [x21], #4
    str wzr, [x21], #4

    /* [5..6] Vendor init patch regs: 0x40=0x0038, 0x8e=0xc100 */
    mov w0, #0x64
    mov w1, #0x40
    movz w2, #0x0038
    bl i2c_write_reg16
    str w0, [x21], #4
    str wzr, [x21], #4

    mov w0, #0x64
    mov w1, #0x8e
    movz w2, #0xc100
    bl i2c_write_reg16
    str w0, [x21], #4
    str wzr, [x21], #4

    /* [7..9] Power up 0x06=0x8000, unmute 0x02=0xc00f, tune ch 0x00c8 (0x03=0x80c8) */
    mov w0, #0x64
    mov w1, #0x06
    movz w2, #0x8000
    bl i2c_write_reg16
    str w0, [x21], #4
    str wzr, [x21], #4

    mov w0, #0x64
    mov w1, #0x02
    movz w2, #0xc00f
    bl i2c_write_reg16
    str w0, [x21], #4
    str wzr, [x21], #4

    mov w0, #0x64
    mov w1, #0x03
    movz w2, #0x80c8
    bl i2c_write_reg16
    str w0, [x21], #4
    str wzr, [x21], #4

    /* [10..11] Read STATUS(0x0a)=0x4400 (STD|SI), RSSI(0x0b)=0x0048 */
    mov w0, #0x64
    mov w1, #0x0a
    bl i2c_read_reg16
    str w0, [x21], #4
    str w1, [x21], #4

    mov w0, #0x64
    mov w1, #0x0b
    bl i2c_read_reg16
    str w0, [x21], #4
    str w1, [x21], #4

    /* [12..13] Clear TUNE (0x03=0x00c8), read STATUS(0x0a)=0x0400 (SI only) */
    mov w0, #0x64
    mov w1, #0x03
    movz w2, #0x00c8
    bl i2c_write_reg16
    str w0, [x21], #4
    str wzr, [x21], #4

    mov w0, #0x64
    mov w1, #0x0a
    bl i2c_read_reg16
    str w0, [x21], #4
    str w1, [x21], #4

    /* [14..16] Seek up (0x05=0xc000), read CHANNEL(0x03)=0x00c9, STATUS(0x0a)=0x4400 */
    mov w0, #0x64
    mov w1, #0x05
    movz w2, #0xc000
    bl i2c_write_reg16
    str w0, [x21], #4
    str wzr, [x21], #4

    mov w0, #0x64
    mov w1, #0x03
    bl i2c_read_reg16
    str w0, [x21], #4
    str w1, [x21], #4

    mov w0, #0x64
    mov w1, #0x0a
    bl i2c_read_reg16
    str w0, [x21], #4
    str w1, [x21], #4

    /* [17] Clear SEEK (0x05=0x4000) */
    mov w0, #0x64
    mov w1, #0x05
    movz w2, #0x4000
    bl i2c_write_reg16
    str w0, [x21], #4
    str wzr, [x21], #4

    /* [18] 32-byte burst read (rtc6226_get_all_registers) into mailbox+0x200 */
    mov w0, #0x64
    mov w1, #0x00
    add x6, x20, #0x200
    bl i2c_read_32b
    str w0, [x21], #4
    str wzr, [x21], #4

    /* [19..20] Unpopulated addr NACKs: 0x1c and 0x34 */
    mov w0, #0x1c
    mov w1, #0x00
    bl i2c_read_reg8
    str w0, [x21], #4
    str w1, [x21], #4

    mov w0, #0x34
    mov w1, #0x03
    bl i2c_read_reg16
    str w0, [x21], #4
    str w1, [x21], #4

    /* Phase 1 done: "RT61" (0x52543631) -> wait for host migration go-flag at [x20, #4] */
    movz w9, #0x3631
    movk w9, #0x5254, lsl #16
    dsb sy
    str w9, [x20, #0]
    dsb sy

10: ldr w9, [x20, #4]
    cbnz w9, 11f
    yield
    b 10b

    /* Phase 2 (post-migration): verify migrated patch regs, CHANNEL, RSSI, then power down */
11: /* [21..24] read 0x40=0x0038, 0x8e=0xc100, 0x03=0x00c9, 0x0b=0x0048 */
    mov w0, #0x64
    mov w1, #0x40
    bl i2c_read_reg16
    str w0, [x21], #4
    str w1, [x21], #4

    mov w0, #0x64
    mov w1, #0x8e
    bl i2c_read_reg16
    str w0, [x21], #4
    str w1, [x21], #4

    mov w0, #0x64
    mov w1, #0x03
    bl i2c_read_reg16
    str w0, [x21], #4
    str w1, [x21], #4

    mov w0, #0x64
    mov w1, #0x0b
    bl i2c_read_reg16
    str w0, [x21], #4
    str w1, [x21], #4

    /* [25..27] Power down 0x06=0x4000, read STATUS=0x0000, RSSI=0x0000 */
    mov w0, #0x64
    mov w1, #0x06
    movz w2, #0x4000
    bl i2c_write_reg16
    str w0, [x21], #4
    str wzr, [x21], #4

    mov w0, #0x64
    mov w1, #0x0a
    bl i2c_read_reg16
    str w0, [x21], #4
    str w1, [x21], #4

    mov w0, #0x64
    mov w1, #0x0b
    bl i2c_read_reg16
    str w0, [x21], #4
    str w1, [x21], #4

    movz w9, #0x3632
    movk w9, #0x5254, lsl #16
    dsb sy
    str w9, [x20, #0]
    dsb sy
12: wfi
    b 12b
""" + COMMON_SE15_ASM

FMINT_IRQ_ASM = r"""
.text
.global _start
_start:
    movz x19, #0x4000
    movk x19, #0x0088, lsl #16   /* GENI SE15 */
    movz x20, #0x0000
    movk x20, #0x8100, lsl #16   /* MAILBOX */
    bl geni_se15_init
    mov w8, #0

    /* GPIO51: raw + KPSS target + falling-edge detection. */
    movz x10, #0x3000
    movk x10, #0x0f53, lsl #16   /* TLMM base 0x0f000000 + GPIO51 0x533000 */
    mov w1, #0x79
    str w1, [x10, #8]

    mov w0, #0x64
    mov w1, #0x00
    movz w2, #0x96aa
    bl i2c_write_reg16
    orr w8, w8, w0

    mov w0, #0x64
    mov w1, #0x06
    movz w2, #0x8000
    bl i2c_write_reg16
    orr w8, w8, w0

    /* Completed tune asserts fmint low and latches GPIO51 falling IRQ. */
    mov w0, #0x64
    mov w1, #0x03
    movz w2, #0x80c8
    bl i2c_write_reg16
    orr w8, w8, w0
    ldr w9, [x10, #4]
    str w9, [x20, #0x20]
    ldr w9, [x10, #0xc]
    str w9, [x20, #0x24]

    /* Driver STATUS handling clears TUNE, releasing fmint high. */
    mov w0, #0x64
    mov w1, #0x03
    movz w2, #0x00c8
    bl i2c_write_reg16
    orr w8, w8, w0
    ldr w9, [x10, #4]
    str w9, [x20, #0x28]
    str w8, [x20, #0x2c]

    movz w9, #0x3633
    movk w9, #0x5254, lsl #16
    dsb sy
    str w9, [x20]
    dsb sy
1: wfi
    b 1b
""" + COMMON_SE15_ASM

ACTIVE_READ_ASM = r"""
.text
.global _start
_start:
    movz x19, #0x4000
    movk x19, #0x0088, lsl #16   /* GENI SE15 */
    movz x20, #0x0000
    movk x20, #0x8100, lsl #16   /* MAILBOX */
    bl geni_se15_init

    /* Write the last pointer so it wraps to DEVICEID, then slow each byte. */
    mov w0, #0x64
    mov w1, #0xff
    mov w2, #0
    bl i2c_write_reg16
    movz w0, #0x0fff
    movk w0, #0x000f, lsl #16
    orr w0, w0, #1
    str w0, [x19, #0x048]
    movz w0, #0x03ff
    str w0, [x19, #0x278]

    mov w0, #0x64
    mov w1, #0x00
    bl i2c_read_2b_wait_done
    str w1, [x20, #0x20]
    str w0, [x20, #0x24]

    movz w9, #0x3634
    movk w9, #0x5254, lsl #16
    dsb sy
    str w9, [x20]
    dsb sy
1: wfi
    b 1b
""" + COMMON_SE15_ASM

ACTIVE_WRITE_ASM = r"""
.text
.global _start
_start:
    movz x19, #0x4000
    movk x19, #0x0088, lsl #16   /* GENI SE15 */
    movz x20, #0x0000
    movk x20, #0x8100, lsl #16   /* MAILBOX */
    bl geni_se15_init

    /* Slow each byte so QMP can freeze after the pointer and high byte. */
    movz w0, #0x0fff
    movk w0, #0x000f, lsl #16
    orr w0, w0, #1
    str w0, [x19, #0x048]
    movz w0, #0x03ff
    str w0, [x19, #0x278]

    mov w0, #0x64
    mov w1, #0x40
    movz w2, #0x0038
    bl i2c_write_reg16
    str w0, [x20, #0x40]

    /* Restore fast timing, then verify the migrated write through the bus. */
    mov w0, #0x11
    str w0, [x19, #0x048]
    movz w0, #0x2412
    movk w0, #0x0030, lsl #16
    str w0, [x19, #0x278]
    mov w0, #0x64
    mov w1, #0x40
    bl i2c_read_reg16
    str w1, [x20, #0x20]
    str w0, [x20, #0x24]

    movz w9, #0x3635
    movk w9, #0x5254, lsl #16
    dsb sy
    str w9, [x20]
    dsb sy
1: wfi
    b 1b
""" + COMMON_SE15_ASM

COEXIST_ALL_ASM = r"""
.text
.global _start
_start:
    movz x19, #0x4000
    movk x19, #0x0088, lsl #16   /* GENI SE15 */
    movz x20, #0x0000
    movk x20, #0x8100, lsl #16   /* MAILBOX */
    add x21, x20, #0x20
    bl geni_se15_init

    /* Release active-high TLMM reset GPIOs 115..118 (North tile 0x0f900000 + n*0x1000) */
    movz x10, #0x3000
    movk x10, #0x0f97, lsl #16   /* GPIO 115 = 0x0f973000 */
    mov x0, x10
    mov w1, #0
    bl tlmm_drive
    add x0, x10, #0x1000         /* GPIO 116 */
    mov w1, #0
    bl tlmm_drive
    add x0, x10, #0x2000         /* GPIO 117 */
    mov w1, #0
    bl tlmm_drive
    add x0, x10, #0x3000         /* GPIO 118 */
    mov w1, #0
    bl tlmm_drive

    /* [0..3] Probe all 4 TFA9894 amps (0x34..0x37) reg 0x03 -> 0x1a94 */
    mov w0, #0x34
    mov w1, #0x03
    bl i2c_read_reg16
    str w0, [x21], #4
    str w1, [x21], #4

    mov w0, #0x35
    mov w1, #0x03
    bl i2c_read_reg16
    str w0, [x21], #4
    str w1, [x21], #4

    mov w0, #0x36
    mov w1, #0x03
    bl i2c_read_reg16
    str w0, [x21], #4
    str w1, [x21], #4

    mov w0, #0x37
    mov w1, #0x03
    bl i2c_read_reg16
    str w0, [x21], #4
    str w1, [x21], #4

    /* [4] Probe NB7VPQ904M (0x1c) CHIP_VERSION (0x17) -> 0x01 */
    mov w0, #0x1c
    mov w1, #0x17
    bl i2c_read_reg8
    str w0, [x21], #4
    str w1, [x21], #4

    /* [5..8] Probe & tune RTC6226 (0x64): DEVICEID=0x1688, boot, power, tune 0x0110 */
    mov w0, #0x64
    mov w1, #0x00
    bl i2c_read_reg16
    str w0, [x21], #4
    str w1, [x21], #4

    mov w0, #0x64
    mov w1, #0x00
    movz w2, #0x96aa
    bl i2c_write_reg16
    str w0, [x21], #4
    str wzr, [x21], #4

    mov w0, #0x64
    mov w1, #0x06
    movz w2, #0x8000
    bl i2c_write_reg16
    str w0, [x21], #4
    str wzr, [x21], #4

    mov w0, #0x64
    mov w1, #0x03
    movz w2, #0x8110
    bl i2c_write_reg16
    str w0, [x21], #4
    str wzr, [x21], #4

    /* [9] Read RTC6226 STATUS (0x0a) -> 0x4400 */
    mov w0, #0x64
    mov w1, #0x0a
    bl i2c_read_reg16
    str w0, [x21], #4
    str w1, [x21], #4

    movz w9, #0x3639
    movk w9, #0x5254, lsl #16    /* "RT69" */
    dsb sy
    str w9, [x20, #0]
    dsb sy
14: wfi
    b 14b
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


def recv_gdb_until_hash(sock: socket.socket, label: str) -> bytes:
    resp = b""
    while b"#" not in resp:
        chunk = sock.recv(64)
        if not chunk:
            raise RuntimeError(f"GDB EOF on {label}")
        resp += chunk
    return resp


def assert_geni_done(status: int, label: str) -> None:
    assert (status & 0x000007FE) == 0, f"{label}: error bits {status:#x}"
    assert (status & 1) == 1, f"{label}: missing M_DONE {status:#x}"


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
    """QEMU wrapper using a short /tmp/rtc_* AF_UNIX socket."""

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
        startup_timeout: float = 20.0,
    ):
        self.label = label
        self.log_dir = log_dir
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.stderr_path = self.log_dir / "qemu.stderr"
        self.sock_dir = tempfile.TemporaryDirectory(dir="/tmp", prefix="rtc_")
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
        self.proc: subprocess.Popen | None = None
        self.stream = None
        self.events: list[dict] = []
        self.sock = None
        try:
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=self.stderr_fh,
            )
            self.sock.settimeout(startup_timeout)
            deadline = time.monotonic() + startup_timeout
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
        except BaseException:
            self._cleanup_failed_init()
            raise

    def _cleanup_failed_init(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5.0)
        if self.stream is not None:
            self.stream.close()
        if self.sock is not None:
            self.sock.close()
        if not self.stderr_fh.closed:
            self.stderr_fh.close()
        self.sock_dir.cleanup()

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
            resp = recv_gdb_until_hash(gs, f"{self.label} write-memory")
            assert b"$OK#9a" in resp, resp
            gs.sendall(b"+$D#44")
            recv_gdb_until_hash(gs, f"{self.label} detach")
            gs.sendall(b"+")

    def wait_migration_done(self, timeout: float = 20.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            info = self.cmd("query-migrate")
            st = info.get("status")
            if st == "completed":
                return info
            if st in ("failed", "cancelled"):
                raise RuntimeError(f"Migration {st}: {info}")
            time.sleep(0.02)
        raise TimeoutError(f"Migration timed out on {self.label}")

    def close(self, cleanup_log: list[dict], *, expected_exit: int = 0) -> None:
        try:
            if self.proc.poll() is None:
                try:
                    self.cmd("quit")
                except Exception:
                    pass
                try:
                    self.proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=5.0)
        finally:
            try:
                self.stream.close()
            except Exception:
                pass
            try:
                self.sock.close()
            except Exception:
                pass
            if not self.stderr_fh.closed:
                self.stderr_fh.close()
            self.sock_dir.cleanup()
        cleanup_log.append({
            "label": self.label,
            "pid": self.proc.pid,
            "returncode": self.proc.returncode,
            "expected_exit": expected_exit,
        })
        if expected_exit is not None:
            assert self.proc.returncode == expected_exit, (
                self.label, self.proc.returncode, self.stderr_text()
            )


def test_short_qmp_init_cleanup(out: Path) -> None:
    fake_qemu = out / "fake-qemu"
    fake_qemu.write_text("#!/bin/sh\nexec sleep 60\n")
    fake_qemu.chmod(0o755)
    spawned: list[subprocess.Popen] = []
    real_popen = subprocess.Popen

    def capture_popen(*args, **kwargs):
        proc = real_popen(*args, **kwargs)
        spawned.append(proc)
        return proc

    subprocess.Popen = capture_popen
    try:
        try:
            ShortQmpVm(
                str(fake_qemu), "tb371fc,ufs-enabled=off",
                out / "fake-qmp", "fake-qmp", startup_timeout=0.1,
            )
        except TimeoutError as exc:
            assert "Timed out connecting QMP" in str(exc), exc
        else:
            raise AssertionError("fake QEMU unexpectedly completed QMP startup")
    finally:
        subprocess.Popen = real_popen

    assert len(spawned) == 1, len(spawned)
    assert spawned[0].poll() is not None, "startup failure left QEMU running"
    qmp_arg = next(arg for arg in spawned[0].args if arg.startswith("unix:"))
    sock_path = Path(qmp_arg.removeprefix("unix:").split(",", 1)[0])
    assert not sock_path.parent.exists(), sock_path.parent


def test_gdb_eof_rejected() -> None:
    reader, writer = socket.socketpair()
    try:
        writer.sendall(b"$OK")
        writer.shutdown(socket.SHUT_WR)
        try:
            recv_gdb_until_hash(reader, "eof-test")
        except RuntimeError as exc:
            assert "GDB EOF" in str(exc), exc
        else:
            raise AssertionError("GDB EOF did not fail immediately")
    finally:
        reader.close()
        writer.close()


def expect_rejected_incoming(
    qemu: str,
    machine: str,
    mig_file: Path,
    log_dir: Path,
    label: str,
    expected_substr: str,
    cleanup_log: list[dict],
) -> dict:
    vm = ShortQmpVm(qemu, machine, log_dir, label, incoming_defer=True)
    err_seen = ""
    try:
        try:
            vm.cmd("migrate-incoming", file_uri_args(mig_file))
        except Exception as exc:
            err_seen = str(exc)
        rc = vm.proc.wait(timeout=15.0)
        assert rc != 0, f"{label}: expected non-zero exit on rejected stream"
        stderr = vm.stderr_text()
        combined = f"{err_seen}\n{stderr}"
        assert expected_substr in combined, (label, expected_substr, combined)
    finally:
        vm.close(cleanup_log, expected_exit=None)
    return {
        "label": label,
        "returncode": vm.proc.returncode,
        "matched": expected_substr,
    }


def assert_active_transfer_restored(
    qemu: str,
    mig_file: Path,
    out: Path,
    label: str,
    progress: int,
    cleanup_log: list[dict],
    *,
    read_phase: bool = True,
) -> None:
    vm = ShortQmpVm(
        qemu, "tb371fc,ufs-enabled=off,rtc6226-reference=on",
        out / label, label, incoming_defer=True,
    )
    try:
        vm.cmd("migrate-incoming", file_uri_args(mig_file))
        vm.wait_incoming_done()
        geni = "/machine/geni-i2c-se15"
        rtc = "/machine/rtc6226"
        assert vm.qom_get(geni, "bus-held") is True
        assert vm.qom_get(geni, "read-phase") is read_phase
        progress_prop = "rx-progress" if read_phase else "tx-progress"
        assert vm.qom_get(geni, progress_prop) == progress
        assert vm.qom_get(rtc, "transfer-progress") == progress

        vm.cmd("cont")
        vm.wait_mailbox_magic(0x52543634 if read_phase else 0x52543635)
        value, status = vm.read_ram_words(MAILBOX_ADDR + 0x20, 2)
        assert value == (RTC_DEVICE_ID if read_phase else 0x0038), hex(value)
        assert_geni_done(status, f"{label}-resumed-status")
        assert vm.qom_get(geni, "bus-held") is False
        assert vm.qom_get(geni, "command-active") is False
        if read_phase:
            assert vm.qom_get(geni, "rx-progress") == 2
        else:
            # The guest reads the written register back before signalling done.
            # The final READ resets TX progress to its one address byte.
            assert vm.qom_get(geni, "read-phase") is True
            assert vm.qom_get(geni, "rx-progress") == 2
            assert vm.qom_get(geni, "tx-progress") == 1
        assert vm.qom_get(rtc, "transfer-progress") == 0
    finally:
        vm.close(cleanup_log, expected_exit=0)


def run_all_checks(qemu: str, out: Path) -> dict:
    qemu_before_sha = sha256_file(qemu)
    checks: list[dict] = []
    cleanup: list[dict] = []

    def record(name: str, **extra) -> None:
        checks.append({"name": name, "passed": True, **extra})

    test_short_qmp_init_cleanup(out)
    test_gdb_eof_rejected()
    record("harness-startup-cleanup-and-gdb-eof")

    standalone_bin = assemble_flat_binary(STANDALONE_ASM, out, "rtc_standalone")
    fmint_bin = assemble_flat_binary(FMINT_IRQ_ASM, out, "rtc_fmint_irq")
    active_bin = assemble_flat_binary(ACTIVE_READ_ASM, out, "rtc_active_read")
    active_write_bin = assemble_flat_binary(ACTIVE_WRITE_ASM, out, "rtc_active_write")
    coexist_bin = assemble_flat_binary(COEXIST_ALL_ASM, out, "rtc_coexist_all")

    # Gate 1: Default-off GI21 isolation
    off_mig = out / "default-off.mig"
    vm_off = ShortQmpVm(qemu, "tb371fc,ufs-enabled=off", out / "default-off", "default-off")
    try:
        assert vm_off.qom_get("/machine", "rtc6226-reference") is False
        assert vm_off.qom_get("/machine/geni-i2c-se15", "profile") == "disabled"
        assert vm_off.qom_get("/machine/geni-i2c-se15", "reference-identity") == GENI_LEGACY_PROFILE_ID
        children = {c["name"] for c in vm_off.cmd("qom-list", {"path": "/machine"})}
        assert "rtc6226" not in children
        vm_off.cmd("migrate", file_uri_args(off_mig))
        vm_off.wait_migration_done()
    finally:
        vm_off.close(cleanup, expected_exit=0)
    record("default-off-gi21-isolation", profile_id=hex(GENI_LEGACY_PROFILE_ID))

    # Gate 2: Standalone GI2F bare-metal driver flow + 32B burst read
    rtc_mig = out / "rtc-standalone.mig"
    vm_src = ShortQmpVm(
        qemu, "tb371fc,ufs-enabled=off,rtc6226-reference=on",
        out / "rtc-src", "rtc-src", bin_path=standalone_bin, enable_gdb=True,
    )
    try:
        assert vm_src.qom_get("/machine", "rtc6226-reference") is True
        assert vm_src.qom_get("/machine/geni-i2c-se15", "profile") == "rtc6226-bus-v1"
        assert vm_src.qom_get("/machine/geni-i2c-se15", "reference-identity") == GENI_RTC_PROFILE_ID
        assert vm_src.qom_get("/machine/geni-i2c-se15", "attached-slaves") == 1
        assert vm_src.qom_get("/machine/rtc6226", "synthetic-reference-only") is True
        assert vm_src.qom_get("/machine/rtc6226", "rf-demodulation-modeled") is False

        vm_src.cmd("cont")
        vm_src.wait_mailbox_magic(0x52543631)  # "RT61"
        vm_src.cmd("stop")

        words = vm_src.read_ram_words(MAILBOX_ADDR + 0x20, 42)
        pairs = [(words[i * 2], words[i * 2 + 1]) for i in range(21)]
        for idx in range(19):
            assert_geni_done(pairs[idx][0], f"phase1[{idx}]")
        assert pairs[0][1] == RTC_DEVICE_ID, hex(pairs[0][1])
        assert pairs[1][1] == RTC_CHIP_ID, hex(pairs[1][1])
        assert pairs[2][1] == 0x4000, hex(pairs[2][1])
        assert pairs[10][1] == 0x4400, hex(pairs[10][1])  # STD | SI
        assert pairs[11][1] == 0x0048, hex(pairs[11][1])  # synthetic RSSI
        assert pairs[13][1] == 0x0400, hex(pairs[13][1])  # SI only
        assert pairs[15][1] == 0x00C9, hex(pairs[15][1])  # seek up channel
        assert pairs[16][1] == 0x4400, hex(pairs[16][1])  # STD | SI
        # Unpopulated NACKs (0x1c, 0x34)
        assert (pairs[19][0] & 0x408) == 0x408, hex(pairs[19][0])
        assert (pairs[20][0] & 0x408) == 0x408, hex(pairs[20][0])

        # Verify the complete 32-byte burst read covers regs 0x00..0x0f in order.
        burst = vm_src.read_ram_bytes(MAILBOX_ADDR + 0x200, 32)
        regs16 = struct.unpack(">16H", burst)
        expected_regs16 = (
            RTC_DEVICE_ID, RTC_CHIP_ID, 0xC00F, 0x00C9,
            0x0000, 0x4000, 0x8000, 0x0000,
            0x0000, 0x0000, 0x0400, 0x0048,  # STATUS: SI after SEEK clear
            0x0000, 0x0000, 0x0000, 0x0000,
        )
        assert regs16 == expected_regs16, tuple(hex(x) for x in regs16)

        assert vm_src.qom_get("/machine/rtc6226", "core-enabled") is True
        assert vm_src.qom_get("/machine/rtc6226", "powered") is True
        assert vm_src.qom_get("/machine/rtc6226", "tuned") is True
        assert vm_src.qom_get("/machine/rtc6226", "tuned-channel") == 0x00C9
        assert vm_src.qom_get("/machine/rtc6226", "soft-resets") == 1
        assert vm_src.qom_get("/machine/rtc6226", "wakeups") == 1
        assert vm_src.qom_get("/machine/rtc6226", "tune-count") == 1
        assert vm_src.qom_get("/machine/rtc6226", "seek-count") == 1

        vm_src.cmd("migrate", file_uri_args(rtc_mig))
        vm_src.wait_migration_done()
    finally:
        vm_src.close(cleanup, expected_exit=0)
    record("standalone-rtc6226-gi2f-driver-and-32b-burst", burst_regs=[hex(x) for x in regs16])

    # Gate 2b: tune completion drives fmint low into TLMM GPIO51 and latches
    # the stock driver's falling-edge interrupt; clearing TUNE releases it.
    vm_irq = ShortQmpVm(
        qemu, "tb371fc,ufs-enabled=off,rtc6226-reference=on",
        out / "rtc-fmint", "rtc-fmint", bin_path=fmint_bin,
    )
    try:
        vm_irq.cmd("cont")
        vm_irq.wait_mailbox_magic(0x52543633)  # "RT63"
        vm_irq.cmd("stop")
        irq_words = vm_irq.read_ram_words(MAILBOX_ADDR + 0x20, 4)
        assert irq_words[0] == 0, hex(irq_words[0])  # GPIO51 IN low
        assert irq_words[1] == 1, hex(irq_words[1])  # falling IRQ latched
        assert irq_words[2] == 1, hex(irq_words[2])  # GPIO51 IN high
        assert_geni_done(irq_words[3], "fmint-i2c-status")
        rtc = "/machine/rtc6226"
        assert vm_irq.qom_get(rtc, "fmint-asserted") is False
        assert vm_irq.qom_get(rtc, "fmint-count") == 1
    finally:
        vm_irq.close(cleanup, expected_exit=0)
    record("rtc6226-fmint-tlmm-gpio51-falling-irq")

    # Gate 3: Standalone GI2F live VMState migration round-trip
    vm_dst = ShortQmpVm(
        qemu, "tb371fc,ufs-enabled=off,rtc6226-reference=on",
        out / "rtc-dst", "rtc-dst", incoming_defer=True,
    )
    try:
        vm_dst.cmd("migrate-incoming", file_uri_args(rtc_mig))
        vm_dst.wait_incoming_done()
        assert vm_dst.qom_get("/machine/rtc6226", "core-enabled") is True
        assert vm_dst.qom_get("/machine/rtc6226", "powered") is True
        assert vm_dst.qom_get("/machine/rtc6226", "tuned-channel") == 0x00C9
        assert vm_dst.qom_get("/machine/rtc6226", "soft-resets") == 1
        assert vm_dst.qom_get("/machine/rtc6226", "wakeups") == 1
        assert vm_dst.qom_get("/machine/rtc6226", "tune-count") == 1
        assert vm_dst.qom_get("/machine/rtc6226", "seek-count") == 1

        vm_dst.write_ram_u32_gdb(MAILBOX_ADDR + 4, 1)
        vm_dst.cmd("cont")
        vm_dst.wait_mailbox_magic(0x52543632)  # "RT62"
        vm_dst.cmd("stop")

        words2 = vm_dst.read_ram_words(MAILBOX_ADDR + 0x20 + 42 * 4, 14)
        p2 = [(words2[i * 2], words2[i * 2 + 1]) for i in range(7)]
        for idx, (st, _) in enumerate(p2):
            assert_geni_done(st, f"phase2[{idx}]")
        assert p2[0][1] == 0x0038, hex(p2[0][1])
        assert p2[1][1] == 0xC100, hex(p2[1][1])
        assert p2[2][1] == 0x00C9, hex(p2[2][1])
        assert p2[3][1] == 0x0048, hex(p2[3][1])
        assert p2[5][1] == 0x0000, hex(p2[5][1])  # STATUS after power-down
        assert p2[6][1] == 0x0000, hex(p2[6][1])  # RSSI after power-down
        assert vm_dst.qom_get("/machine/rtc6226", "powered") is False
    finally:
        vm_dst.close(cleanup, expected_exit=0)
    record("standalone-rtc6226-vmstate-migration-roundtrip", stream_bytes=rtc_mig.stat().st_size)

    # Gate 4: Full SE15 6-slave coexistence (quad TFA9894 + NB7VPQ904M + RTC6226 -> GI2I)
    all_mig = out / "se15-all.mig"
    vm_all = ShortQmpVm(
        qemu,
        "tb371fc,ufs-enabled=off,tfa9894-reference=on,nb7vpq904m-reference=on,rtc6226-reference=on",
        out / "se15-all", "se15-all", bin_path=coexist_bin,
    )
    try:
        assert vm_all.qom_get("/machine/geni-i2c-se15", "profile") == "se15-tfa9894-nb7vpq904m-rtc6226-bus-v1"
        assert vm_all.qom_get("/machine/geni-i2c-se15", "reference-identity") == GENI_SE15_ALL_PROFILE_ID
        assert vm_all.qom_get("/machine/geni-i2c-se15", "attached-slaves") == 6
        vm_all.cmd("cont")
        vm_all.wait_mailbox_magic(0x52543639)  # "RT69"
        vm_all.cmd("stop")

        w = vm_all.read_ram_words(MAILBOX_ADDR + 0x20, 20)
        cp = [(w[i * 2], w[i * 2 + 1]) for i in range(10)]
        for idx, (st, _) in enumerate(cp):
            assert_geni_done(st, f"coexist[{idx}]")
        for slot in range(4):
            assert cp[slot][1] == TFA_REVISION, (slot, hex(cp[slot][1]))
        assert cp[4][1] == NB7_CHIP_VERSION, hex(cp[4][1])
        assert cp[5][1] == RTC_DEVICE_ID, hex(cp[5][1])
        assert cp[9][1] == 0x4400, hex(cp[9][1])
        assert vm_all.qom_get("/machine/rtc6226", "tuned-channel") == 0x0110
        vm_all.cmd("migrate", file_uri_args(all_mig))
        vm_all.wait_migration_done()
    finally:
        vm_all.close(cleanup, expected_exit=0)

    vm_all_dst = ShortQmpVm(
        qemu,
        "tb371fc,ufs-enabled=off,tfa9894-reference=on,nb7vpq904m-reference=on,rtc6226-reference=on",
        out / "se15-all-dst", "se15-all-dst", incoming_defer=True,
    )
    try:
        vm_all_dst.cmd("migrate-incoming", file_uri_args(all_mig))
        vm_all_dst.wait_incoming_done()
        assert vm_all_dst.qom_get("/machine/rtc6226", "tuned-channel") == 0x0110
    finally:
        vm_all_dst.close(cleanup, expected_exit=0)
    record("full-se15-6-slave-coexistence-gi2i-and-migration", attached_slaves=6)

    # Gate 4b: migrate genuine active READ states at rx_progress 0 and 1.
    # The ~2 s byte period makes the QMP stop deterministic rather than racy.
    active_zero = out / "rtc-active-read-zero.mig"
    active_one = out / "rtc-active-read-one.mig"
    vm_active = ShortQmpVm(
        qemu, "tb371fc,ufs-enabled=off,rtc6226-reference=on",
        out / "rtc-active-src", "rtc-active-src", bin_path=active_bin,
    )
    geni = "/machine/geni-i2c-se15"
    rtc = "/machine/rtc6226"

    def wait_active_progress(progress: int) -> None:
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            if (vm_active.qom_get(geni, "bus-held") is True and
                    vm_active.qom_get(geni, "read-phase") is True and
                    vm_active.qom_get(geni, "rx-progress") == progress):
                return
            time.sleep(0.01)
        raise TimeoutError(
            f"active READ did not reach rx_progress={progress}: "
            f"{vm_active.stderr_text()}"
        )

    try:
        vm_active.cmd("cont")
        wait_active_progress(0)
        vm_active.cmd("stop")
        assert vm_active.qom_get(rtc, "transfer-progress") == 0
        vm_active.cmd("migrate", file_uri_args(active_zero))
        vm_active.wait_migration_done()
        assert_active_transfer_restored(
            qemu, active_zero, out, "rtc-active-zero-dst", 0, cleanup,
        )

        # Corrupt only RTC sent: GENI remains READ with rx_progress=0.
        raw_active = bytearray(active_zero.read_bytes())
        offsets = rtc_vmstate_offsets(raw_active)
        address_off = offsets["address"]
        pointer_valid_off = offsets["pointer_valid"]
        phase_off = offsets["phase"]
        sent_off = offsets["sent"]
        assert raw_active[address_off] == RTC_I2C_ADDR
        assert raw_active[pointer_valid_off] == 1
        assert raw_active[phase_off] == RTC_PHASE_RECV
        assert struct.unpack_from(">I", raw_active, sent_off)[0] == 0
        struct.pack_into(">I", raw_active, sent_off, 1)
        bad_active = out / "rtc-active-read-bad-progress.mig"
        bad_active.write_bytes(bytes(raw_active))
        bad_rejection = expect_rejected_incoming(
            qemu, "tb371fc,ufs-enabled=off,rtc6226-reference=on",
            bad_active, out / "rej-active-bad-progress",
            "rej-active-bad-progress",
            "rtc6226-reference: invalid migration state", cleanup,
        )

        vm_active.cmd("cont")
        wait_active_progress(1)
        vm_active.cmd("stop")
        assert vm_active.qom_get(rtc, "transfer-progress") == 1
        vm_active.cmd("migrate", file_uri_args(active_one))
        vm_active.wait_migration_done()
        assert_active_transfer_restored(
            qemu, active_one, out, "rtc-active-one-dst", 1, cleanup,
        )
    finally:
        vm_active.close(cleanup, expected_exit=0)
    record(
        "rtc6226-active-read-migration-progress",
        restored_progress=[0, 1], rejected=bad_rejection["label"],
    )

    # Gate 4c: the SEND phase restores at both legal byte boundaries.
    active_write_one = out / "rtc-active-write-one.mig"
    active_write_two = out / "rtc-active-write-two.mig"
    vm_write = ShortQmpVm(
        qemu, "tb371fc,ufs-enabled=off,rtc6226-reference=on",
        out / "rtc-active-write-src", "rtc-active-write-src",
        bin_path=active_write_bin,
    )

    def wait_write_progress(progress: int) -> None:
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            if (vm_write.qom_get(geni, "bus-held") is True and
                    vm_write.qom_get(geni, "read-phase") is False and
                    vm_write.qom_get(geni, "tx-progress") == progress):
                return
            time.sleep(0.01)
        raise TimeoutError(
            f"active WRITE did not reach tx_progress={progress}: "
            f"{vm_write.stderr_text()}"
        )

    try:
        vm_write.cmd("cont")
        wait_write_progress(1)
        vm_write.cmd("stop")
        assert vm_write.qom_get(rtc, "transfer-progress") == 1
        vm_write.cmd("migrate", file_uri_args(active_write_one))
        vm_write.wait_migration_done()
        assert_active_transfer_restored(
            qemu, active_write_one, out, "rtc-active-write-one-dst", 1,
            cleanup, read_phase=False,
        )

        vm_write.cmd("cont")
        wait_write_progress(2)
        vm_write.cmd("stop")
        assert vm_write.qom_get(rtc, "transfer-progress") == 2
        vm_write.cmd("migrate", file_uri_args(active_write_two))
        vm_write.wait_migration_done()
        assert_active_transfer_restored(
            qemu, active_write_two, out, "rtc-active-write-two-dst", 2,
            cleanup, read_phase=False,
        )
    finally:
        vm_write.close(cleanup, expected_exit=0)
    record("rtc6226-active-write-migration-progress", restored_progress=[1, 2])

    # Gate 5: Pairwise SE15 identities + profile mismatch & corrupted stream rejections
    for label, flags, exp_prof, exp_id, exp_slaves in (
        ("se15-tfa-rtc", "tfa9894-reference=on,rtc6226-reference=on",
         "se15-tfa9894-rtc6226-bus-v1", GENI_SE15_TFA_RTC_PROFILE_ID, 5),
        ("se15-nb7-rtc", "nb7vpq904m-reference=on,rtc6226-reference=on",
         "se15-nb7vpq904m-rtc6226-bus-v1", GENI_SE15_NB7_RTC_PROFILE_ID, 2),
        ("se15-tfa-nb7-preserved", "tfa9894-reference=on,nb7vpq904m-reference=on",
         "se15-tfa9894-nb7vpq904m-bus-v1", GENI_SE15_COEXIST_PROFILE_ID, 5),
    ):
        vm_p = ShortQmpVm(qemu, f"tb371fc,ufs-enabled=off,{flags}", out / label, label)
        try:
            assert vm_p.qom_get("/machine/geni-i2c-se15", "profile") == exp_prof
            assert vm_p.qom_get("/machine/geni-i2c-se15", "reference-identity") == exp_id
            assert vm_p.qom_get("/machine/geni-i2c-se15", "attached-slaves") == exp_slaves
        finally:
            vm_p.close(cleanup, expected_exit=0)

    rejections = [
        expect_rejected_incoming(
            qemu, "tb371fc,ufs-enabled=off", rtc_mig,
            out / "rej-gi2f-to-gi21", "rej-gi2f-to-gi21",
            "load of migration failed: Invalid argument", cleanup,
        ),
        expect_rejected_incoming(
            qemu, "tb371fc,ufs-enabled=off,geni-i2c-enabled=on", rtc_mig,
            out / "rej-gi2f-to-gi22", "rej-gi2f-to-gi22",
            "qcom-sm8250-geni-i2c: invalid migration profile", cleanup,
        ),
        expect_rejected_incoming(
            qemu, "tb371fc,ufs-enabled=off,tfa9894-reference=on", rtc_mig,
            out / "rej-gi2f-to-gi28", "rej-gi2f-to-gi28",
            "qcom-sm8250-geni-i2c: invalid migration profile", cleanup,
        ),
        expect_rejected_incoming(
            qemu, "tb371fc,ufs-enabled=off,nb7vpq904m-reference=on", rtc_mig,
            out / "rej-gi2f-to-gi2a", "rej-gi2f-to-gi2a",
            "qcom-sm8250-geni-i2c: invalid migration profile", cleanup,
        ),
        expect_rejected_incoming(
            qemu, "tb371fc,ufs-enabled=off,tfa9894-reference=on,nb7vpq904m-reference=on",
            all_mig, out / "rej-gi2i-to-gi2b", "rej-gi2i-to-gi2b",
            "qcom-sm8250-geni-i2c: invalid migration profile", cleanup,
        ),
        expect_rejected_incoming(
            qemu, "tb371fc,ufs-enabled=off,rtc6226-reference=on",
            all_mig, out / "rej-gi2i-to-gi2f", "rej-gi2i-to-gi2f",
            "qcom-sm8250-geni-i2c: invalid migration profile", cleanup,
        ),
    ]

    # Corrupt "RT62" profile tag in rtc_mig -> rejected by rtc_post_load
    raw = bytearray(rtc_mig.read_bytes())
    pos = raw.find(b"RT62")
    assert pos >= 0, "Missing RT62 profile tag in rtc-standalone.mig"
    raw[pos + 3] = ord("X")
    bad_mig = out / "rtc-corrupt.mig"
    bad_mig.write_bytes(bytes(raw))
    rejections.append(
        expect_rejected_incoming(
            qemu, "tb371fc,ufs-enabled=off,rtc6226-reference=on",
            bad_mig, out / "rej-corrupt-rt62", "rej-corrupt-rt62",
            "rtc6226-reference: invalid migration state", cleanup,
        )
    )

    # Claim RTC_RECV while the migrated GENI bus is idle. The endpoint's
    # pointer remains valid, so only the bus-held/phase cross-check rejects it.
    raw_bus = bytearray(rtc_mig.read_bytes())
    offsets = rtc_vmstate_offsets(raw_bus)
    address_off = offsets["address"]
    pointer_valid_off = offsets["pointer_valid"]
    phase_off = offsets["phase"]
    assert raw_bus[address_off] == RTC_I2C_ADDR, hex(raw_bus[address_off])
    assert raw_bus[pointer_valid_off] == 1, hex(raw_bus[pointer_valid_off])
    assert raw_bus[phase_off] == RTC_PHASE_IDLE, hex(raw_bus[phase_off])
    raw_bus[phase_off] = RTC_PHASE_RECV
    bad_bus_mig = out / "rtc-invalid-bus-state.mig"
    bad_bus_mig.write_bytes(bytes(raw_bus))
    rejections.append(
        expect_rejected_incoming(
            qemu, "tb371fc,ufs-enabled=off,rtc6226-reference=on",
            bad_bus_mig, out / "rej-invalid-bus-state", "rej-invalid-bus-state",
            "rtc6226-reference: invalid migration state", cleanup,
        )
    )
    record("pairwise-se15-identities-and-vmstate-rejection-matrix", rejected_cases=rejections)

    assert sha256_file(qemu) == qemu_before_sha
    assert len(checks) == EXPECTED_CHECKS
    return {
        "schema": SCHEMA,
        "passed": True,
        "check_count": len(checks),
        "checks": checks,
        "cleanup": cleanup,
        "qemu_sha256": qemu_before_sha,
        "binary_unchanged": True,
        "guest_cpu_executed": True,
        "synthetic_reference_only": True,
        "rf_demodulation_modeled": False,
        "i2s_audio_modeled": False,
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
        with tempfile.TemporaryDirectory(dir="/tmp", prefix="rtc_out_") as tmp_out:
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
        "rf_demodulation_modeled": False,
        "i2s_audio_modeled": False,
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
