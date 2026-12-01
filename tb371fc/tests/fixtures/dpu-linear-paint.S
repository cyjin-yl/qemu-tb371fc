/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Authored EL1/EL2-neutral A64 probe. Host supplies clocks and SID page tables;
 * this CPU creates every source pixel and programs the complete video path.
 * This is not Linux, a panel firmware, or an Android desktop. */
.section .text
.global _start
.macro write32 offset, value
    ldr x0, =(0x0ae00000 + \offset)
    ldr w1, =\value
    str w1, [x0]
.endm
_start:
    msr daifset, #15
    ldr x10, =0x80180004
1:  ldr w0, [x10]
    cbz w0, 1b
    ldr x10, =0x81000000
    mov w11, #0
2:  mov w12, #0
3:  mov w0, #3
    mul w0, w12, w0
    mov w1, #13
    madd w0, w11, w1, w0
    and w0, w0, #255
    mov w1, #7
    mul w1, w12, w1
    mov w2, #5
    madd w1, w11, w2, w1
    and w1, w1, #255
    orr w0, w0, w1, lsl #8
    mov w1, #11
    mul w1, w12, w1
    mov w2, #19
    madd w1, w11, w2, w1
    and w1, w1, #255
    orr w0, w0, w1, lsl #16
    orr w0, w0, #0xff000000
    str w0, [x10], #4
    add w12, w12, #1
    cmp w12, #96
    b.lo 3b
    add w11, w11, #1
    cmp w11, #32
    b.lo 2b
    dsb sy
    /* DMA0: two real parallel rectangles from one 96-pixel stride. */
    write32 0x25000, 0x00200030
    write32 0x2500c, 0x00200030
    write32 0x25014, 0x00100000
    write32 0x25018, 0x00100000
    write32 0x25024, 0x01800180
    write32 0x25030, 0x000237ff
    write32 0x25034, 0x03020100
    write32 0x25160, 0x00200030
    write32 0x25164, 48
    write32 0x25168, 48
    write32 0x2516c, 0x00200030
    write32 0x25170, 3
    write32 0x25174, 0x000237ff
    write32 0x25178, 0x03020100
    /* Stage 0 on both mixers, spatially clipped by the right-mixer bit. */
    write32 0x2000, 0x01080000
    write32 0x2004, 0x01080000
    write32 0x2070, 0x00000200
    write32 0x2074, 0x00000200
    write32 0x45000, 2
    write32 0x45004, 0x00200030
    write32 0x45020, 0x100
    write32 0x45024, 0xff0000
    write32 0x46000, 0x80000002
    write32 0x46004, 0x00200030
    write32 0x46020, 0x100
    write32 0x46024, 0xff0000
    write32 0x12f4, 1
    /* Both physical video engines: 52 pixels x 34 lines, RGB888. */
    write32 0x6b808, 0x00340001
    write32 0x6b80c, 1768
    write32 0x6b814, 52
    write32 0x6b81c, 52
    write32 0x6b824, 1715
    write32 0x6b83c, 0x00310002
    write32 0x6b890, 0x213f
    write32 0x6b8a8, 3
    write32 0x6ba5c, 0
    write32 0x6c008, 0x00340001
    write32 0x6c00c, 1768
    write32 0x6c014, 52
    write32 0x6c01c, 52
    write32 0x6c024, 1715
    write32 0x6c03c, 0x00310002
    write32 0x6c090, 0x213f
    write32 0x6c0a8, 3
    write32 0x6c25c, 1
    write32 0x20f4, 6
    write32 0x2110, 6
    write32 0x1010, 0x28000000
    write32 0x2018, 0x800208c0
    write32 0x6b800, 1
    write32 0x6c000, 1
    dsb sy
    ldr x10, =0x0ae01014
4:  ldr w0, [x10]
    tbz w0, #27, 4b
    ldr x10, =0x80180000
    ldr w0, =0xc0def00d
    str w0, [x10]
    dsb sy
5:  wfi
    b 5b
