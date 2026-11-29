# GENI SPI reference for the original TB371FC startup

## Observed boundary and consumer

The qualified UFS retention candidate `5da632223457712160e056beae603d6e6e3675a486c2cf389db1fbd37eecae4c`
ran once in `stock-sdhci-11e00/followup04/native001`. The earlier UFS
`Controller not ready` / Hibern8 failure did not recur before the next fault.
The captured kernel reached successful MM8013 probe, the empty SDHC slot,
SPSS `nospss`, and USB port 0 exit/re-entry to low power.

The next first fatal access was a 32-bit **read at physical `0x00880068`**.
QEMU reported an unmapped region. FAR was `ffffff8017af8068`; PC was
`ffffff8008ce8194`, `get_se_proto+4`. The original instruction is
`b9400108` (`ldr w8, [x8]`), following an add of `0x68` to the SE base.
The caller was `spi_geni_prepare_transfer_hardware+0x1c4`, reached by
`nvt_ts_probe → nvt_write_addr → CTP_SPI_WRITE → spi_sync`.

This fault occurred in **PID 1**. Unlike the earlier workqueue Oops runs,
the captured kernel explicitly printed `Kernel panic - not syncing:
Attempted to kill init! exitcode=0x0000000b` at guest time 11.710268.
The observer subsequently used QMP quit; QEMU exited 0. That exit code is
not a boot-success result. No Android first-stage init was observed.

The terminal result SHA-256 is
`c1490c131646702ff50597b22bdf62e7c52b7ecaa9ea004184e4f6bc96ccaa94`.
Final `printk-0014/kernel-printk.log` SHA-256 is
`187f407bc0474f726672f02c148569de0e8838bc692a64341009533862216024`.

## Placement and source pins

The original DTB SHA-256 is
`5114262a0dea5ef82b53db69b3d489ddbe57040e1a50b57365e87a28d2946207`.
Its `/soc/spi@880000` is `qcom,spi-geni`, status `ok`, with a `0x4000`
register window and GIC SPI **373**, level high. Wrapper phandle `0x2c0`
resolves to `/soc/qcom,qupv3_2_geni_se@8c0000`; that wrapper version window
already belongs to the board's console UART provider.

| Input | Original DT binding | QEMU provider |
| --- | --- | --- |
| SE clock | GCC ID 120 | `gcc_qupv3_wrap1_s0_clk`, table index 105 |
| Master AHB | GCC ID 136 | `gcc_qupv3_wrap_1_m_ahb_clk`, index 133 |
| Slave AHB | GCC ID 137 | `gcc_qupv3_wrap_1_s_ahb_clk`, index 134 |
| Wrapper reset | Existing GCC wrapper 1 BCR | GPIO reset 25, register `0x18000` |
| Peripheral | `/novatek@0`, `novatek,NVT-ts-spi` | CS0, maximum 9.6 MHz |
| Peripheral GPIOs | TLMM 56 reset; 68 IRQ | Existing TLMM, no invented touch IRQ |

These binding IDs and provider table indices are different numbering schemes.
The new device joins the existing wrapper reset fanout; it does not replace
the UART or I2C reset destination. Its clocks use the existing GCC outputs.

The public consumer is pinned to
[`9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1`](https://github.com/tem423/android_kernel_lenovo_tb371fc/tree/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1):

| File | SHA-256 |
| --- | --- |
| `drivers/spi/spi-geni-qcom.c` | `ee8afd17d7022c494b7bf7529e9cafd6e080cd6b0575803fd8724e44c7aa2231` |
| `drivers/platform/msm/qcom-geni-se.c` | `825bc397caabf39af269127ca641e86f1244929fdc9daad613f2cb7d913d1dd3` |
| `include/linux/qcom-geni-se.h` | `ff0313eaa597c87be8dc83fc7f9befc89ec0bdf26889f98aa1a5652ce980dff7` |
| `drivers/input/touchscreen/nt36532/nt36xxx.c` | `69820b99758eee75eb4b0f3e06d0f78788f14c836425ff5476a507b1b03c1dea` |
| `drivers/input/touchscreen/nt36532/nt36xxx_mem_map.h` | `f6489af42a0eceee1fece3f5013cb8cad03c4c0a34415533343bf06ef20566cd` |

The similarly named helper under `drivers/soc/qcom` is a different API and
is not the contract used here. No unpinned branch head supplies register values.

The captured Image SHA-256 is
`ef9e7b5cdb9ef3c66977a04d6b6e21cf83e83f2f45476390c861827d1bb1cf0f`.
`tb371fc/docs/geni-spi-original-function-pins.json` records exact offsets, lengths and hashes for
11 original functions, including SPI preparation, transfer and IRQ handling,
GENI init/mode helpers, and Novatek read/write/probe. Its SHA-256 is
`3e17e352be7efc9c2be58bce27db3617b5b6d6b4573b1590c9a584a55b7ebdd1`;
the corresponding complete disassembly SHA-256 is
`59bd72eec8eaebc5671c870b9339152fd5a5e3aeed7455faed618f83e62ae474`.

## Finite reference contract

The machine option is **`geni-spi-reference=on`**. It defaults off, with no
SPI device or MMIO mapping. The enabled QOM path is
`/machine/geni-spi-se8`; the existing I2C and UART device classes are unchanged.
An immutable board migration field rejects a mismatch of this option.

The virtual profile is `empty-spi-pullup-v1`, ABI identity `0x47535031`.
The profile declares SPI protocol value 1 in firmware-revision bits 15:8,
revision 0, a FIFO interface, 16 FIFO words of 32 bits, and a high idle MISO
input. These are reference values, not sampled hardware or executed firmware.

The controller implements the actual command/FIFO/IRQ lifecycle for packed
8-bit, MSB-first transfers up to **64 bytes**. The driver's packing values
are `0x7f8fe` and `0xffefe`, with word-length register value 4. TX-only,
RX-only and full-duplex commands are supported. Full-duplex lengths must
agree. TX words are consumed in little-endian byte order, including a final
partial word. RX reports word count, RX_LAST and the valid-byte count.

The driver writes M_CMD before enabling the TX watermark. A command remains
active until all required TX bytes arrive. Only then does the controller
report DONE. A W1C of the previous watermark snapshot cannot erase a newly
generated DONE or RX interrupt. Watermarks reflect unserviced FIFO state and
reassert if cleared prematurely. IRQ enable fields and the aggregate IRQ
gate both apply. An empty FIFO read reports its defined FIFO read error.

CS assertion/deassertion and the FRAGMENTATION parameter retain a logical
CS selection across bounded commands. Cancel, abort, reset and forced idle
release CS and discard unfinished RX data. Changing command format or
length while a transfer owns it reports overrun/failure. An unsupported
opcode, length, packing, word size or command parameter reports illegal
command/failure and never fabricated DONE.

Normal RX bytes are **`0xff`**, because this explicit empty reference has a
pull-up and no selected peripheral driving MISO. SPI has no I2C-style address
acknowledgement: the controller can complete clocking a transfer while the
consumer rejects the returned identity. The bounded internal loopback bit
returns the actual submitted TX bytes and permits FIFO packing validation.
Neither path recognizes Novatek commands or synthesizes an ID, firmware,
register map, interrupt, or touch sample.

No DMA memory operation is implemented. DMA/GSI commands report failure;
nonzero DMA lengths produce the documented slave-bus-error status. Reset
and flush controls report only their corresponding reset/flush completion,
never DMA_DONE. Descriptor metadata cannot trigger payload movement. The
pinned SPI driver does not treat these errors as payload completion; its
bounded timeout/cancel path remains available. The actual chip-ID probe uses
small FIFO transfers and does not require this fallback.

MMIO is limited to explicitly listed 32-bit registers. Unknown holes,
read-only writes, bad widths and unaligned accesses are rejected. No blanket
zero-filled register window is added. The source-defined diagnostic registers
used by the driver's timeout dump are explicitly represented, so an honest
unsupported transfer can be diagnosed without creating a secondary abort.

AHB clock loss gates register access. SE clock loss gates command execution
and IRQ output; an unfinished transfer is aborted, never completed on
restoration. Idle configuration is retained through clock gating. Wrapper
BCR resets registers, FIFO state, CS state and counters. Migration admits
only quiescent transfers with no held CS and no unread RX payload. It checks
the virtual profile, bounds, masks, reset input and exact provider periods
before restoring IRQ output. Active or fragmented transfers are rejected
before save; no half-completed transaction is replayed.

This model is not an electrical waveform or cycle-accurate timing model. It
does not implement arbitrary GENI firmware, DMA/GSI, external SPI slaves,
non-8-bit packing, timestamps, or programmable command-delay semantics.

## Why the absent peripheral is a valid consumer outcome

The original Image, not merely a similar source tree, confirms the path:

* At `ffffff8008ada290`, `nvt_ts_probe` calls `nvt_write_addr` with data
  `0x5a` and original `ENG_RST_ADDR = 0x7fff80`. This produces the initial
  3-byte page select `ff ff ff`, followed by the 2-byte write `80 5a`.
* The identification loop performs page writes of length 3, writes of
  length 7, and a read wrapper of length 7 plus one dummy byte. All fit
  within the 64-byte reference FIFO.
* The original code checks 36 ID rows, decrements a five-attempt counter,
  and tries three address profiles. Independent review matched all 36
  ID/mask tuples byte-for-byte in the Image at offset `0x1792fc8`, stride 40.
  `ff ff ff ff ff ff` fails every row.
* At `ffffff8008ada578`, exhausted identification sets the return value to
  **`-EINVAL`**. It branches to GPIO cleanup, clears client driver data,
  frees both buffers and the global state, writes global `ts = NULL`, and
  returns at `ffffff8008ada6dc`. Input devices, IRQs, notifiers and firmware
  work are registered only after a successful chip match.

Consequently an absent touch peripheral has an original-kernel failure path
that does not require modifying the kernel or inventing a successful device.
The native run after enabling this model must still demonstrate that path;
source analysis and qtests alone are not a claim of Android userspace boot.

## Integration and validation ownership

The diagnostic board is derived from qualified build05 board SHA-256
`7963844f0d52f10061a5ed51305745f46de94b296086ee187f31ed4977ea23a3`.
`wire_spi_board.py` applies only the new option, child device, clock requests,
reset fanout destination and configuration migration check. Root owns the
build, independent focused fixture, and the next single original six-LUN run.
The sealed build05 and stock04 evidence remain unchanged.

Building the candidate requires the new SPI translation unit and the board.
It introduces no SSI-core, I2C-core or DMA dependency. A full source build
also needs the accompanying Kconfig/Meson patch. The manifest identifies
the exact source and evidence hashes; runtime qualification is recorded in
the separate build receipt rather than inferred from this document.

## Qualified diagnostic candidate and public integration

The exact new C/header and reviewed board integration built successfully in
`build06`. The resulting binary SHA-256 is
`e175aad227696570327076d81daab6a28bef2e79cda457173781abd08b3c53a3`.
The independent SPI fixture passed 11 groups, the existing native-SE4 GENI
fixture passed 11 groups, and the MM8013 fixture passed all 3 scenarios.
Source, fixture and binary seals remained unchanged. The evidence receipt is
[`geni-spi-reference-build06.json`](evidence/2026-11-29/geni-spi-reference-build06.json).

The SPI fixture exercises default-off mapping, actual original-driver packing
and FIFO/IRQ order, 1/2/3/7/64-byte transfers, pull-up RX, internal loopback,
watermarks and W1C, unsupported commands and DMA rejection, clock loss, shared
wrapper reset, blocked active migration, and idle migration with pending DONE.
It does not inspect the implementation source to derive its expected results.

The public branch adds the same SPI C/header and applies only its wiring to
the public board. Kconfig/Meson include the new translation unit, and the
functional workflow runs the independent fixture. This source integration
does not silently import the diagnostic candidate's separate UFS retention
patch. A clean public workflow result is tracked separately from the qualified
incremental diagnostic build. Native Android outcomes are recorded only after
the corresponding unchanged-input six-LUN observation completes.

## First original observation: stock05

The first qualified SPI candidate was executed once with the unchanged
original kernel, ramdisk, DT, bootargs and six backing LUNs. It did not reach
Android userspace. The new device received the first FW_REVISION read but
rejected it through its availability guard; the PID 1 caller then panicked.
This differs from stock04's unmapped access and does not establish a working
native SPI probe. Clock-provider/reset wiring is the next investigation.

The independent controller qtests remain valid as tests of their explicit
clock configuration. They did not validate the original driver's bound
clock topology. The consumed native run is preserved separately, with no
original input mutation or live QEMU left behind. See
[stock05 observed boundary](evidence/2026-11-29/geni-spi-original-stock05.json).
