/* SPDX-License-Identifier: GPL-2.0-or-later */
/* The CPU authors the packet, all host MMIO, and the completion/IRQ proof.
 * QTest prepares only external suppliers and the actual SMMU page tables. */
.arch armv8-a
.section .text
.global _start
_start:
    ldr x20, =0x80180000
1:  ldr w0, [x20, #4]
    cbz w0, 1b

    ldr x0, =0x81000000
    ldr x1, =0xffcdab51c0390003
    str x1, [x0]
    dsb sy

    ldr x21, =0x0ae94000
    mov w0, #0x3f
    str w0, [x21, #0x11c]
    str wzr, [x21, #0x004]
    mov w0, #1
    str w0, [x21, #0x118]
    dsb sy
    str wzr, [x21, #0x118]
    mov w0, #0x1f5
    str w0, [x21, #0x004]
    mov w0, #0x14000000
    str w0, [x21, #0x03c]
    mov w0, #4
    str w0, [x21, #0x084]
    mov w0, #2
    str w0, [x21, #0x110]
    str wzr, [x21, #0x10c]
    mov w0, #0x100000
    str w0, [x21, #0x048]
    mov w0, #8
    str w0, [x21, #0x04c]
    dsb sy
    mov w0, #1
    str w0, [x21, #0x090]
    dsb sy

    mov w5, #1
    ldr w3, =1000000
2:  ldr w2, [x21, #0x110]
    tbnz w2, #24, fail
    tbnz w2, #0, complete
    subs w3, w3, #1
    b.ne 2b
    b fail

complete:
    str w2, [x20, #12]
    mov w5, #2
    ldr x22, =0x0ae00000
    ldr w2, [x22, #0x10]
    str w2, [x20, #16]
    tbz w2, #4, fail
    mov w5, #3
    ldr x23, =0x17a0020c
    ldr w2, [x23]
    str w2, [x20, #20]
    tbz w2, #19, fail
    mov w0, #3
    str w0, [x21, #0x110]
    dsb sy
    ldr w2, [x22, #0x10]
    str w2, [x20, #24]
    mov w5, #4
    tbnz w2, #4, fail
    str wzr, [x20, #8]
    ldr w0, =0xd510d510
    str w0, [x20]
    dsb sy
3:  wfe
    b 3b
fail:
    str w5, [x20, #8]
    ldr w0, =0xdeadd510
    str w0, [x20]
    dsb sy
    b 3b
