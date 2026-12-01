/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Bare-metal execution probe using the existing DSU mailbox/CPU_ON pattern. */
.arch armv8.2-a
.section .text.boot, "ax"
.global _start, secondary_entry, psci_call, resume_unexpected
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
/* Return x0 = PSCI result and x1 = nonzero if X19 or SP changed. */
psci_call:
    stp x19, x20, [sp, #-32]!
    stp x21, x30, [sp, #16]
    ldr x19, =0x123456789abcdef0
    mov x20, sp
    smc #0
    ldr x21, =0x123456789abcdef0
    eor x1, x19, x21
    mov x21, sp
    eor x21, x21, x20
    orr x1, x1, x21
    ldp x21, x30, [sp, #16]
    ldp x19, x20, [sp], #32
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
