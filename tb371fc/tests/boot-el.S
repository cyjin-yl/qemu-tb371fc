/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Eight CPUs check the exception level they start in and that their virtual
 * and physical timers raise INTID 27 and 30. At EL1, HVC must be undefined.
 * CPU 0 exits with 0 through semihosting only when all eight have passed.
 */
        .arch   armv8-a
        .globl  _start
        /* Arm64 Image header: the loader treats the file as Linux. */
_start: b       cpu0
        .long   0
        .quad   0, 0x10000, 0xa, 0, 0, 0
        .long   0x644d5241, 0

cpu0:   mov     x19, #0
        mov     x20, #1
1:      ldr     x0, =0xc4000003         /* PSCI CPU_ON */
        lsl     x1, x20, #8
        adr     x2, secondary
        mov     x3, x20
        smc     #0
        cbnz    x0, fail
        add     x20, x20, #1
        cmp     x20, #8
        b.ne    1b
        b       check

secondary:
        mov     x19, x0

check:  mrs     x0, CurrentEL
        cmp     x0, #(EXPECT_EL << 2)
        b.ne    fail
        ldr     x5, =0x17a70000         /* This CPU's GICR SGI frame */
        add     x5, x5, x19, lsl #17
        .macro  timer reg, count, bit
        isb
        mrs     x0, \count
        add     x0, x0, #1000
        msr     \reg\()_cval_el0, x0
        mov     x0, #1
        msr     \reg\()_ctl_el0, x0
        isb
2:      ldr     w0, [x5, #0x200]        /* GICR_ISPENDR0 */
        tbz     w0, #\bit, 2b
        msr     \reg\()_ctl_el0, xzr
        .endm
        timer   cntv, cntvct_el0, 27
        timer   cntp, cntpct_el0, 30
#if EXPECT_EL == 1
        adr     x0, vectors
        msr     vbar_el1, x0
        isb
        hvc     #0
        b       fail                    /* HVC reached a hypervisor */
#endif
passed: adr     x0, flags
        mov     w1, #1
        strb    w1, [x0, x19]
        dsb     sy
        cbnz    x19, park
3:      ldr     x1, [x0]
        ldr     x2, =0x0101010101010101
        cmp     x1, x2
        b.ne    3b
        mov     x3, #0
        b       leave
fail:   mov     x3, #1
leave:  adr     x1, block
        str     x3, [x1, #8]
        mov     x0, #0x20               /* SYS_EXIT_EXTENDED */
        hlt     #0xf000
park:   wfi
        b       park
        .ltorg
        .balign 8
block:  .quad   0x20026, 1
flags:  .quad   0

        .balign 2048
vectors:
        .space  0x200
        mrs     x0, esr_el1             /* Synchronous, current EL, SP_ELx */
        lsr     x0, x0, #26
        cbnz    x0, fail                /* Undefined has exception class 0 */
        b       passed
