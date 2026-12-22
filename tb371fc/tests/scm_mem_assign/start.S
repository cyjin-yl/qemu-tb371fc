/* SPDX-License-Identifier: GPL-2.0-or-later */
.section .text.start, "ax"
.global _start
_start:
    msr daifset, #15
    adr x0, vectors
    msr vbar_el2, x0
    isb
    ldr x0, =0x80180000
    mov sp, x0
    bl probe_main
1:  wfi
    b 1b

.global second_cpu
second_cpu:
    msr daifset, #15
    adr x0, vectors
    msr vbar_el2, x0
    isb
    ldr x0, =0x80190000
    mov sp, x0
    bl second_main
1:  wfi
    b 1b

/* Record the last synchronous exception of this CPU, then step over it. */
.balign 2048
vectors:
.rept 4
    .balign 128
    b fault
.endr
.rept 4
    .balign 128
    b fault
.endr
fault:
    stp x0, x1, [sp, #-16]!
    mrs x0, esr_el2
    msr tpidr_el1, x0
    mrs x0, far_el2
    msr tpidr_el0, x0
    mrs x0, elr_el2
    add x0, x0, #4
    msr elr_el2, x0
    ldp x0, x1, [sp], #16
    eret
.section .note.GNU-stack,"",%progbits
