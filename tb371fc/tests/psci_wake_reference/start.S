/* SPDX-License-Identifier: GPL-2.0-or-later */
.section .text.start, "ax"
.global _start
_start:
    msr daifset, #15
    ldr x0, =_stack_top
    mov sp, x0
    bl probe_main
1:  wfi
    b 1b
.section .note.GNU-stack,"",%progbits
