/* SPDX-License-Identifier: GPL-2.0-or-later */
ENTRY(_start)
SECTIONS {
    . = 0x40200000;
    .text : { *(.text.boot) *(.text*) *(.rodata*) }
    . = ALIGN(16384);
    .data : { *(.data*) }
    . = ALIGN(16384);
    __bss_start = .;
    .bss (NOLOAD) : { *(.bss*) *(COMMON) }
    . = ALIGN(4096);
    __bss_end = .;
    /DISCARD/ : { *(.comment) *(.eh_frame*) *(.note*) }
}
