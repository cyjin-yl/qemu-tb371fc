> **Historical branch report.** This document records the pre-integration `11e00` implementation and its original runtime observations. For current emulator behavior and the retained replacement models, see [the integration note](stockboot-11e00-integration.md). Original source: [`e33e65fb`](https://github.com/cyjin-yl/qemu-tb371fc/tree/e33e65fbecf4ef58c9569e0995ef4fcd7f2a1530).

# Historical first GENI SPI model review

This records the first controller/source review. Stock05 subsequently
showed that the board clock mapping assumed here was wrong: the original
DT binds wrapper 2, not wrapper 1. The current correction and independent
wiring review are in [geni-spi-wrapper2-review.md](geni-spi-wrapper2-review.md).
The historical source hashes and statements below are retained as the
record of that review, not presented as the current clock contract.

Result: no blocking issue found in the frozen source reviewed below. This is
a read-only C/header/board review; it is not compilation, QTest or original
kernel qualification. The implementation and runtime fixtures remain with
their respective owners.

| File | Reviewed SHA-256 |
| --- | --- |
| hw/ssi/qcom-sm8250-geni-spi.c | 0abe25d38872bbc39231f6b7b5a3b13e2ed070b92d99c8a7f224e494b4bcb53f |
| include/hw/ssi/qcom-sm8250-geni-spi.h | 251e8f979f54cdd6baa48dc98c04e6393673db891c7b5446627d9d0459b61f33 |
| hw/arm/lenovo-tb371fc.c | 22f02ea3279fd9abfa717690d4d0907208a591d7aa3048a270ba34211b9f5757 |

The board comparison is against the already reviewed retention candidate at
`ufs-runtime01/source/hw/arm/lenovo-tb371fc.c`. It adds the independent SPI
device and opt-in property, not an I2C mode switch. The default remains off.
The new child exists before GCC wiring, and uses the exact wrapper 1 clock
outputs. Reset 25 keeps one provider output and fans out to the existing
console UART, enabled I2C instances and the SPI child. With both added bus
profiles off, the original direct reset destination is retained. Profile
selection becomes immutable after machine creation, and its board VMState
configuration is compared on load.

For FIFO writes, M_CMD is established before TX watermark service. A final
TX write clears active state and raises DONE. Clearing the previously read
watermark IRQ uses W1C, preserving that newly raised DONE; update_irq derives
watermark levels again from the remaining payload. RX LAST and byte count
reflect the actual bounded buffer and final partial word. The 8-bit format,
packing, chip-select and lengths are checked before a transaction starts;
TX/RX lengths are at most 64 bytes and duplex lengths must match. Active
format/length writes fail instead of changing the command's owned state.
Extra FIFO writes fail without advancing an array index.

All MMIO requires the AHB clocks and a released reset. Starting a command or
writing TX additionally requires the SE clock. Losing a clock while active
or holding CS aborts and fails the transaction, without setting successful
completion. Reset clears transaction/register/counter state and preserves
the external reset input. IRQ output is gated while clocked off or reset.

DMA/GSI commands are rejected. Nonzero DMA lengths set slave-bus error and
main failure; no memory read/write or DMA_DONE path exists. DMA reset and
flush acknowledge only the corresponding digital control operations.

Migration is intentionally limited to an idle, deasserted-CS, fully drained
transaction. An active command, held CS or unread RX data returns EBUSY.
Load compares the profile, reset provider input and all three clock periods;
rejects oversized buffers, active/held states, nonempty drained FIFO, bad
register masks and inconsistent completed RX metadata; and recomputes IRQ
only after validation. This review does not claim compatibility with any
other SPI profile or successful migration of a transaction in progress.

The model's normal RX value is the explicit empty-bus pull-up, and internal
loopback returns transmitted bytes. Neither path fabricates a Novatek chip
ID, touch firmware or peripheral acknowledgement. Acceptance of that absent
device by the original driver's cleanup path is a separate source/runtime
finding owned by the root and SPI agents.
