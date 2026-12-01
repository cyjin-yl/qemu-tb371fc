/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Synthetic architecture fixture, not Qualcomm firmware or a QSEE service. */
.equ REPORT, 0x80001000
.equ NS_DEST, 0x80002000
.section .text, "ax"
.global _start
_start:
    mov x18, x0
    mov x19, x1
    ldr x20, =REPORT
    mov x2, x20
    mov x3, #22
1:  str xzr, [x2], #8
    subs x3, x3, #1
    b.ne 1b
    /* Ordinary RAM persists across reset; prove a fresh fixture execution. */
    ldr x0, [x20, #256]
    add x0, x0, #1
    str x0, [x20, #256]
    str x0, [x20, #160]
    str x18, [x20, #8]
    str x19, [x20, #16]
    mrs x0, CurrentEL
    str x0, [x20, #24]
    adr x0, secure_marker
    ldr x1, [x0]
    str x1, [x20, #32]
    mov x1, #0x2222
    str x1, [x0]
    adr x0, probe_bss
    ldr x1, [x0]
    str x1, [x20, #40]
    mov x1, #0xbad
    str x1, [x0]
    adr x0, stack_top
    mov sp, x0
    adr x0, vectors_el3
    msr vbar_el3, x0

    adr x2, ns_start
    ldr x3, =NS_DEST
    mov x4, #(ns_end - ns_start) / 8
2:  ldr x5, [x2], #8
    str x5, [x3], #8
    subs x4, x4, #1
    b.ne 2b
    dsb sy
    ic iallu
    dsb sy
    isb
    ldr x0, =NS_DEST
    msr elr_el3, x0
    ldr x0, =0x80004000
    msr sp_el1, x0
    mov x0, #0x80000000
    msr hcr_el2, x0
    mov x0, #0x501
    msr scr_el3, x0
    mov x0, #0x3c5
    msr spsr_el3, x0
    isb
    eret
.ltorg

.balign 2048
vectors_el3:
.rept 8
    b unexpected
    .space 124
.endr
    b smc_handler
    .space 124
.rept 7
    b unexpected
    .space 124
.endr

smc_handler:
    ldr x20, =REPORT
    ldr x2, [x20, #48]
    add x3, x20, #56
    str x0, [x3, x2, lsl #3]
    add x2, x2, #1
    str x2, [x20, #48]
    mrs x3, esr_el3
    lsr x3, x3, #26
    str x3, [x20, #72]
    mrs x3, CurrentEL
    str x3, [x20, #80]
    mrs x3, spsr_el3
    str x3, [x20, #88]
    mrs x3, elr_el3
    str x3, [x20, #152]
    movz x0, #0x9bdf
    movk x0, #0x1357, lsl #16
    eret
unexpected:
    ldr x20, =REPORT
    mov x0, #0xdead
    str x0, [x20, #128]
3:  wfi
    b 3b
.ltorg

.balign 2048
ns_start:
    adr x0, vectors_el1
    msr vbar_el1, x0
    isb
    ldr x20, =REPORT
    mrs x0, CurrentEL
    str x0, [x20, #96]
    mov x0, #0x84000000
    smc #0
    str x0, [x20, #136]
    movz x0, #0x0603
    movk x0, #0x4200, lsl #16
    smc #0
    str x0, [x20, #144]
    ldr x1, =secure_marker
    ldr x2, [x1]
    mov x0, #0x4f4b
    str x0, [x20, #128]
    dsb sy
4:  wfi
    b 4b
.ltorg

.balign 2048
vectors_el1:
.rept 4
    b ns_unexpected
    .space 124
.endr
    b ns_data_abort
    .space 124
.rept 11
    b ns_unexpected
    .space 124
.endr
ns_data_abort:
    ldr x20, =REPORT
    mrs x0, esr_el1
    str x0, [x20, #104]
    mrs x0, far_el1
    str x0, [x20, #112]
    mrs x0, elr_el1
    add x0, x0, #4
    msr elr_el1, x0
    eret
ns_unexpected:
    ldr x20, =REPORT
    mov x0, #0xeeee
    str x0, [x20, #128]
5:  wfi
    b 5b
.ltorg
.balign 8
ns_end:

.section .data, "aw"
.balign 8
secure_marker:
    .quad 0x1122334455667788

.section .bss, "aw", %nobits
.balign 16
probe_bss:
    .skip 8
.balign 16
    .skip 4096
stack_top:
