/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Freestanding CPU0 producer: four exact RGB bands in the inherited RAM. */
.section .text
.global _start
_start:
    ldr x0, =0x9c000000
    mov x1, #1840
row:
    ldr w2, =0xffd84f57
    bl band
    ldr w2, =0xff31b5a5
    bl band
    ldr w2, =0xff417de0
    bl band
    ldr w2, =0xffe6ba4a
    bl band
    subs x1, x1, #1
    b.ne row
    dsb sy
    ldr x0, =0x80180000
    ldr w2, =0x46574231
    str w2, [x0]
    dsb sy
idle:
    wfi
    b idle
band:
    mov x3, #736
pixel:
    str w2, [x0], #4
    subs x3, x3, #1
    b.ne pixel
    ret
