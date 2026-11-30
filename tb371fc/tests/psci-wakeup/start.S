/* SPDX-License-Identifier: GPL-2.0-or-later */
.arch armv8.2-a
.section .text.boot, "ax"
.global _start, secondary_entry, psci_call, psci_return, resume_unexpected
_start:
    mov x0, #0
secondary_entry:
    msr daifset, #15
    msr tpidr_el0, x0
    ldr x1, =0x80500000
    add x1, x1, x0, lsl #16
    mov sp, x1
    mov x1, #0x80000000
    msr hcr_el2, x1
    adr x1, vectors
    msr vbar_el2, x1
    isb
    bl probe_main
    b .
/* Return x0=result, x1=nonzero for changed callee-saved registers or SP. */
psci_call:
    stp x19, x20, [sp, #-96]!
    stp x21, x22, [sp, #16]
    stp x23, x24, [sp, #32]
    stp x25, x26, [sp, #48]
    stp x27, x28, [sp, #64]
    stp x29, x30, [sp, #80]
    ldr x19, =0x123456789abcdef0
    mov x20, sp
    mov x21, #0x21
    mov x22, #0x22
    mov x23, #0x23
    mov x24, #0x24
    mov x25, #0x25
    mov x26, #0x26
    mov x27, #0x27
    mov x28, #0x28
    mov x29, #0x29
    smc #0
psci_return:
    ldr x2, =0x123456789abcdef0
    eor x1, x19, x2
    mov x2, sp
    eor x2, x2, x20
    orr x1, x1, x2
.macro retained reg, value
    mov x2, #\value
    eor x2, \reg, x2
    orr x1, x1, x2
.endm
    retained x21, 0x21
    retained x22, 0x22
    retained x23, 0x23
    retained x24, 0x24
    retained x25, 0x25
    retained x26, 0x26
    retained x27, 0x27
    retained x28, 0x28
    retained x29, 0x29
    ldp x29, x30, [sp, #80]
    ldp x27, x28, [sp, #64]
    ldp x25, x26, [sp, #48]
    ldp x23, x24, [sp, #32]
    ldp x21, x22, [sp, #16]
    ldp x19, x20, [sp], #96
    ret
resume_unexpected:
    mov x0, #0x501
    bl probe_fatal
    b .
.balign 2048
vectors:
.rept 16
    b unexpected_exception
    .balign 128
.endr
unexpected_exception:
    mrs x0, esr_el2
    orr x0, x0, #0x80000000
    bl probe_fatal
    b .
.section .note.GNU-stack, "", %progbits
