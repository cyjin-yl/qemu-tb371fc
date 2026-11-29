/* SPDX-License-Identifier: GPL-2.0-or-later */
.arch armv8.2-a
.section .text.boot, "ax"
.global _start, access_read, access_write, access_begin, access_end
_start:
    msr daifset, #15
    ldr x0, =0x80500000
    mov sp, x0
    ldr x0, =0x80000010 /* RW | IMO: physical IRQ to EL2 */
    msr hcr_el2, x0
    adr x0, vectors
    msr vbar_el2, x0
    isb
    bl probe_main
    b .
access_begin:
access_read:
    cmp x1, #1
    b.eq read8
    cmp x1, #2
    b.eq read16
    cmp x1, #4
    b.eq read32
    ldr x0, [x0]
    ret
read8:
    ldrb w0, [x0]
    ret
read16:
    ldrh w0, [x0]
    ret
read32:
    ldr w0, [x0]
    ret
access_write:
    cmp x2, #1
    b.eq write8
    cmp x2, #2
    b.eq write16
    cmp x2, #4
    b.eq write32
    str x1, [x0]
    ret
write8:
    strb w1, [x0]
    ret
write16:
    strh w1, [x0]
    ret
write32:
    str w1, [x0]
    ret
access_end:
    nop
.macro save_regs
    sub sp, sp, #256
    stp x0, x1, [sp, #0]
    stp x2, x3, [sp, #16]
    stp x4, x5, [sp, #32]
    stp x6, x7, [sp, #48]
    stp x8, x9, [sp, #64]
    stp x10, x11, [sp, #80]
    stp x12, x13, [sp, #96]
    stp x14, x15, [sp, #112]
    stp x16, x17, [sp, #128]
    stp x18, x19, [sp, #144]
    stp x20, x21, [sp, #160]
    stp x22, x23, [sp, #176]
    stp x24, x25, [sp, #192]
    stp x26, x27, [sp, #208]
    stp x28, x29, [sp, #224]
    str x30, [sp, #240]
.endm
.macro restore_regs
    ldp x0, x1, [sp, #0]
    ldp x2, x3, [sp, #16]
    ldp x4, x5, [sp, #32]
    ldp x6, x7, [sp, #48]
    ldp x8, x9, [sp, #64]
    ldp x10, x11, [sp, #80]
    ldp x12, x13, [sp, #96]
    ldp x14, x15, [sp, #112]
    ldp x16, x17, [sp, #128]
    ldp x18, x19, [sp, #144]
    ldp x20, x21, [sp, #160]
    ldp x22, x23, [sp, #176]
    ldp x24, x25, [sp, #192]
    ldp x26, x27, [sp, #208]
    ldp x28, x29, [sp, #224]
    ldr x30, [sp, #240]
    add sp, sp, #256
.endm
.balign 2048
vectors:
.macro entry target
    b \target
    .balign 128
.endm
    entry sync_exception
    entry irq_exception
    entry unexpected_exception
    entry unexpected_exception
    entry sync_exception
    entry irq_exception
    entry unexpected_exception
    entry unexpected_exception
.rept 8
    entry unexpected_exception
.endr
sync_exception:
    save_regs
    mrs x0, esr_el2
    mrs x1, far_el2
    mrs x2, elr_el2
    bl probe_sync
    msr elr_el2, x0
    restore_regs
    eret
irq_exception:
    save_regs
    mrs x0, elr_el2
    bl probe_irq
    restore_regs
    eret
unexpected_exception:
    mrs x0, esr_el2
    orr x0, x0, #0x80000000
    bl probe_fatal
    b .
.section .note.GNU-stack, "", %progbits
