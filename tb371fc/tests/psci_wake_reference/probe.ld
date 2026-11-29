ENTRY(_start)
SECTIONS {
    . = 0x80080000;
    .text : { *(.text.start) *(.text*) }
    .rodata : { *(.rodata*) }
    .data : { *(.data*) }
    .bss : { *(.bss*) *(COMMON) }
    . = ALIGN(16);
    . += 0x10000;
    _stack_top = .;
    /DISCARD/ : { *(.comment*) *(.eh_frame*) }
}
