/* SPDX-License-Identifier: GPL-2.0-or-later */
/* x0 of a secondary CPU is its number; the first CPU comes with the DTB. */
.arch armv8-a
.section .text.boot, "ax"
.global _start
_start:
    mov x19, #0
    adrp x1, __bss_start
    adrp x2, __bss_end
1:  stp xzr, xzr, [x1], #16
    cmp x1, x2
    b.lo 1b
    b 2f
.global secondary_start
secondary_start:
    mov x19, x0
2:  ldr x0, =stacks
    add x1, x19, #1
    add x0, x0, x1, lsl #14
    mov sp, x0
    ldr x0, =vectors
    msr vbar_el1, x0
    mov x0, #3 << 20
    msr cpacr_el1, x0
    isb
    cbnz x19, 3f
    bl make_tables
3:  ldr x0, =table0
    mov x1, #1
    orr x0, x0, x1, lsl #48
    msr ttbr0_el1, x0
    ldr x0, =table1
    msr ttbr1_el1, x0
    /* 16 KiB granule, 36 address bits in both halves, 16-bit ASID, 40-bit PA */
    ldr x0, =tcr_value
    ldr x0, [x0]
    msr tcr_el1, x0
    mov x0, #0xff00             /* 0 device, 1 normal write-back */
    msr mair_el1, x0
    tlbi vmalle1
    dsb nsh
    isb
    mrs x0, sctlr_el1
    mov x1, #0x1005             /* M, C, I */
    orr x0, x0, x1
    msr sctlr_el1, x0
    isb
    mov x0, x19
    bl probe_main
4:  wfi
    b 4b

.balign 2048
vectors:
.rept 16
.balign 128
    mrs x0, esr_el1
    mrs x1, elr_el1
    mrs x2, far_el1
    b unexpected
.endr
