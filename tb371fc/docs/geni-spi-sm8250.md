# SM8250 GENI SPI SE0 reference master

The `geni-spi-reference=on` machine option supplies a real digital SPI master
at `0x00880000`, on QUPv3 wrapper 2. The original device tree calls this engine
SE14. The option defaults off. It uses the existing GCC clock/reset provider,
QEMU SSI bus, and apps SMMUv2 DMA address space. The board attaches no SPI
peripheral. In QEMU's SSI implementation an empty bus samples zero; this is
an explicit emulator input policy, not a captured electrical pull state.

SPI has no address acknowledgement. Sending a word to an empty bus can finish
normally; that does not mean a touchscreen acknowledged it. The model never
returns a Novatek chip ID, firmware status, touch event, or calibration data.
The original touchscreen driver remains responsible for rejecting an absent
device after its own bounded identification attempts.

The fixed SPI candidate is
[`drivers/input/touchscreen/nt36532/nt36xxx.c`](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/input/touchscreen/nt36532/nt36xxx.c),
blob `dc4217bac854ebe20695d9f136b46ca7d7296dfe`. Its trim identification tries
three register sets with five attempts per set. Every entry in its
[`nt36xxx_mem_map.h`](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/input/touchscreen/nt36532/nt36xxx_mem_map.h)
ID table (blob `b2f48face5e6f49b5b581530c903c3a545a76e3a`) requires a nonzero
masked byte, so zero samples cannot pass identification and the probe returns
`-EINVAL`. The similarly named `nt36xxx/nt36xxx.c` is an I2C driver. The original
panic stack and available SPI symbols support the SPI source correlation;
this does not claim byte-for-byte source/binary equivalence or a new native
boot result.

## Fixed sources and reuse

All downstream references use
[`tem423/android_kernel_lenovo_tb371fc@9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1`](https://github.com/tem423/android_kernel_lenovo_tb371fc/tree/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1).

| Source | Git blob | Contract used |
|---|---|---|
| [drivers/spi/spi-geni-qcom.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/spi/spi-geni-qcom.c) | `6b2fcc8ce50f7ce21eaff0d6bdd81b25974b7677` | Probe, message setup, SPI configuration, FIFO and DMA selection, transfer/IRQ/cancel paths |
| [drivers/platform/msm/qcom-geni-se.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/platform/msm/qcom-geni-se.c) | `032143296522fdc9696d173e7840b8484922caa3` | Actual vendor helper: initialization, packing, IRQ masks, descriptor ordering, diagnostic reads |
| [include/linux/qcom-geni-se.h](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/include/linux/qcom-geni-se.h) | `3e2888af87c3c64ee0cafe082df9980aea53956d` | Offsets, masks, opcodes, interrupt and DMA status bits |
| [arch/arm64/boot/dts/vendor/qcom/kona-qupv3.dtsi](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/arch/arm64/boot/dts/vendor/qcom/kona-qupv3.dtsi) | `2b30fff2c104f32fe8ab758081485763beafa1f6` | SE window, IRQ, clock roles and wrapper SID |

The similarly named `drivers/soc/qcom/qcom-geni-se.c` uses another API and is
not the helper called by this vendor SPI driver. The controller follows the
existing GENI UART/I2C clock, FIFO and interrupt conventions without modifying
their implementation or migration ABI. Data movement uses QEMU `ssi_transfer`
and DMA memory transactions, not a synthetic touchscreen response table.

## Board contract

| Resource | Wiring |
|---|---|
| QOM child | `/machine/geni-spi-se14`, present only when enabled |
| MMIO | `0x00880000`, size `0x4000`; only named 32-bit registers are implemented |
| Interrupt | GIC SPI 373, level high |
| Serial clock | `se-clk`, GCC `gcc_qupv3_wrap2_s0_clk`, current model index 119 |
| AHB clocks | `m-ahb` / `s-ahb`, GCC wrapper 2 branches, indices 135 / 136 |
| Shared reset | Wrapper 2 BCR, GCC index 26 / offset `0x1e000`; fanout includes SPI and enabled wrapper 2 I2C consumers. The console uses the separate wrapper 1 reset |
| DMA | Explicit `dma-memory` link through apps SMMUv2 stream ID `0x63` |
| Profile identity | Always-present `tb371fc/geni-spi-reference-config` rejects off/on mismatches in either direction |

The two AHB clock inputs use the board's existing fabric parent. AHB clock loss
rejects accesses without modifying state. Serial clock loss pauses the active
word, retains FIFOs and command state, and suppresses the external IRQ until
the provider runs again. Changing/restoring the clock schedules the unfinished
FIFO-word quantum from its saved data; individual analog bit edges are not
modeled. The integer deadline calculation cannot turn an overflowing future
deadline into an immediate completion.

## Implemented transfer behavior

The explicit personality advertises protocol 1, revision 0, a present FIFO
interface, and sixteen 32-bit words in each FIFO. These are reference settings,
not extracted firmware or silicon revision values. Initialization includes
the fixed helper's SE-window accesses and the error-path diagnostic reads.

An easily missed source detail is that `spi_geni_prepare_transfer_hardware`
calls `geni_se_init` before reading the FIFO depth. Its initial ready-for-receive
watermark is therefore signed minus two. That register stores the documented
six-bit field. The helper also writes all ones to `SE_IRQ_EN` and W1C registers;
the known registers apply their documented masks. Unknown offsets remain errors.

TX-only, RX-only and full duplex run after a nonzero external serial clock and
the internal serial-clock enable/divider qualify the command. A timer advances
one FIFO-word quantum at a time. TX waits for data; RX stops at a full FIFO;
the driver receives real watermark and last-word notifications. Completion
requires all declared words to have moved. The FIFO last-byte count preserves
short final words. Internal digital loopback supports known-data tests through
the same engine. The supported packing is the fixed helper's canonical MSB
packing for 8-, 16- and 32-bit words. Other word formats fail with `M_ILLEGAL`.

Chip selection, active-high inversion, fragmentation, explicit CS assert and
deassert, CPOL/CPHA configuration, and source-defined digital delay inputs are
retained. The model does not claim analog waveform fidelity. Timestamp, combined
TX-then-RX and clock-only firmware commands are outside this profile and report
`M_ILLEGAL`; unknown commands do not complete successfully.

Master/secondary status and enable registers, global interrupt routing, W1C,
FIFO overflow/underflow, command overrun, cancellation, abort and disable have
separate behavior. A command submitted over an active one leaves the existing
command intact and raises overrun. Cancel/abort flush the FIFOs and stop the
timer without setting completion. The secondary SPI firmware engine is absent:
secondary command submission reports illegal command, not fabricated data.

## DMA and memory boundaries

The vendor selects FIFO for transfers that fit within the advertised FIFO and
SE DMA for larger ones. DMA descriptors are written after the master command;
the pointer and attributes are configured before the length register arms each
direction. Full duplex waits until both required descriptors are armed.

Actual TX reads and RX writes pass through the board-supplied SMMU address
space. Transactions require normal memory and reject device MMIO, avoiding a
recursive write into the controller. Descriptor length must match the declared
word count, and the complete pointer span must not wrap. Translation/access
failure or malformed lengths raise DMA bus error plus command failure, without
DMA_DONE or M_CMD_DONE. No direct system-memory fallback exists.

Completion status follows real moved data and elapsed serial time. DMA FSM
reset reports RESET_DONE only; it does not manufacture DMA_DONE to satisfy an
ignored status bit in the vendor wait path. A reset-stalled master command can
still be cancelled. GSI is not implemented or advertised: the FIFO interface
is enabled and nonzero GSI event enable is rejected.

## Reset and migration

Wrapper reset clears all serial configuration, FIFOs, interrupts, descriptors,
pending timer and chip selection. Immutable reference identification remains
readable after reset release. Software cancel, DMA FSM reset and shared wrapper
reset are tested separately. The console at `0xa90000` belongs to wrapper 1
and retains its configuration across a wrapper 2 reset. The SPI fixture enables
its wrapper 1 SE4 and AHB clocks before checking this reset isolation.

Migration carries the controller profile, fifty named register slots, both
FIFOs, counters, DMA arm state, chip selection, clocks and the pending timer.
Incoming state is checked before resumption for register masks, FIFO bounds
and canonical unused storage, active-command/format/length consistency, DMA
span and direction, last-word metadata, held-reset invariants and timer
qualification. Both paused FIFO work and active translated DMA have actual
file-migration tests. Profile mismatches and deliberately invalid incoming
states must fail before a RESUME event.

## Runtime verification and native boundary

The concentrated fixture passed all **78 checks** on the frozen full07 binary
with SHA-256
`cfa34bf0ba7a90ef39cfc09688fea3dbb704b5beca51ba88926bc30c1d4276b5`.
The elapsed test time was 10.273 seconds. Binary, test and model source hashes
were unchanged throughout the run. The exact named checks and input hashes
are recorded in [the sanitized runtime evidence](../evidence/geni-spi-reference-runtime.json).

The run includes known-data FIFO loopback at 8, 16 and 32 bits; partial final
words; real SID `0x63` translated DMA; no-peer zero samples; distinct errors,
cancel and abort; clock pause/resume; and wrapper reset that still reached
that historical full07 board's then-shared console. Two actual file migrations
restore paused FIFO work and active DMA. Five malformed controller states and
both profile mismatch directions fail before resumption. The 78 checks include the expected process
exit checks: four ordinary exits and seven intentional incoming-load failures.

A separate unmodified native observation using the same binary printed
`tx_fifo 16 rx_fifo 16 tx_width 32` at guest time 8.408437 seconds. It then
faulted reading wrapper-common address `0x008c0004` in
`geni_se_qupv3_hw_version`, and init panicked at 8.416501 seconds. That run
establishes progress through protocol/FIFO discovery, not a completed native
SPI transaction or Android userspace. The common wrapper remains the next
integration boundary for this candidate. The fixture itself uses synthetic
RAM and an empty SSI bus and does not execute Android.
