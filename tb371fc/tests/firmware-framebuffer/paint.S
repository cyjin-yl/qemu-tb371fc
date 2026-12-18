/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Freestanding CPU0 producer: four exact RGB bands in the inherited RAM. */
.section .text
.global _start
_start:
#ifdef BOOT_ARGS_PA
    /* ARM64 Boot_Video: physical-address flag, graphics display, packed
     * 32-bit pixels. Validate the entire tuple before any framebuffer store. */
    ldr x4, =(BOOT_ARGS_PA + 0x28)
    ldp x0, x5, [x4]
    ldr x6, =0xbe000001
    cmp x0, x6
    b.ne idle
    cmp x5, #1
    b.ne idle
    and x0, x0, #-4
    ldp x5, x6, [x4, #16]
    mov x7, #11776
    cmp x5, x7
    b.ne idle
    cmp x6, #2944
    b.ne idle
    ldp x1, x5, [x4, #32]
    cmp x1, #1840
    b.ne idle
    cmp x5, #32
    b.ne idle
#else
    ldr x0, =0x9c000000
    mov x1, #1840
#endif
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
