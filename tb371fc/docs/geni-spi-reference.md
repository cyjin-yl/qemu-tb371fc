> **Historical branch report.** This document records the pre-integration `11e00` implementation and its original runtime observations. For current emulator behavior and the retained replacement models, see [the integration note](stockboot-11e00-integration.md). Original source: [`e33e65fb`](https://github.com/cyjin-yl/qemu-tb371fc/tree/e33e65fbecf4ef58c9569e0995ef4fcd7f2a1530).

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
resolves to `/soc/qcom,qupv3_2_geni_se@8c0000`. The existing synthetic
wrapper version word at `0x8c0004` is available when SPI is enabled.
Its reference value remains `0x20050000`; the qualified diagnostic board
also provides this word to its I2C profile.

| Input | Original DT binding | QEMU provider |
| --- | --- | --- |
| SE clock | GCC ID 120 | `gcc_qupv3_wrap2_s0_clk`, table index 119 |
| Master AHB | GCC ID 136 | `gcc_qupv3_wrap_2_m_ahb_clk`, index 135 |
| Slave AHB | GCC ID 137 | `gcc_qupv3_wrap_2_s_ahb_clk`, index 136 |
| Wrapper reset | GCC wrapper 2 BCR | GPIO reset 26, register `0x1e000` |
| Peripheral | `/novatek@0`, `novatek,NVT-ts-spi` | CS0, maximum 9.6 MHz |
| Peripheral GPIOs | TLMM 56 reset; 68 IRQ | Existing TLMM, no invented touch IRQ |

These binding IDs and provider table indices are different numbering schemes.
The SPI device joins wrapper 2 I2C instances 15, 16 and 19 on reset 26.
The older public base retains its legacy console on that same reset; the
diagnostic board retains its existing console on wrapper 1. Neither is
rewired by this SPI change. SPI alone also receives
the wrapper 2 parent clocks, reset and version word. The original Kona
driver votes master AHB, slave AHB and SE in that order at `0x52010`,
using bits 2, 1 and 4. Wrapper 1 votes cannot power this controller.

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
`/machine/geni-spi-wrap2-s0`; the existing I2C and UART device classes are unchanged.
An immutable board migration field uses topology profile 2 when enabled
and rejects the earlier diagnostic wrapper-1 profile as well as an option
mismatch. The controller transfer-state profile remains unchanged.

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

## Historical first diagnostic candidate (build06)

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

## Corrected original clock contract (build07)

Stock05 exposed an incorrect mapping of the original vendor clock IDs to
wrapper 1. The exact Kona binding header identifies IDs 120/136/137 as
wrapper 2 SE0/master AHB/slave AHB. The pinned clock driver supplies vote
register `0x52010`, masks `0x10`/`0x4`/`0x2`, and BCR26 at `0x1e000`.
The current mapping table above includes this correction. The historical
build06 and stock05 receipts remain unchanged.

The board correction also supplies wrapper 2 parent clocks and its existing
version word when SPI is used without I2C. It preserves all I2C instance
accessors, unrelated UART reset paths, UFS integration and original inputs.
The controller's FIFO, IRQ, unsupported-DMA and strict access behavior is
unchanged; rejected accesses now log their clock and reset state.

The independent fixture now uses the original driver's master-AHB →
slave-AHB → SE clock order. It verifies that wrong-wrapper votes/reset cannot
enable SPI, tests SPI with the I2C profile disabled, and checks BCR26 sharing
with I2C 15/16/19 while leaving wrapper-1 devices untouched. The corrected
candidate passed all 13 SPI groups, the existing 11 native-SE4 GENI groups,
and 3 MM8013 scenarios, with source/fixture/binary seals unchanged.

The source contracts are pinned to vendor header SHA-256
`ec7b2a775a7f96a543c064c7fc733fb83ffa7e3dae3c4bb517200627ae5f7fed`
and clock driver SHA-256
`ed208678508c983d0989f1f135fac898c5a9a91c14af1fa42cd7ea2f24cd14cd`.
See [the corrected wiring review](geni-spi-wrapper2-review.md) and
[build07 evidence](evidence/2026-11-29/geni-spi-reference-build07.json).
These tests establish the modeled clock and transfer contract; the next
unchanged-input native observation remains a separate boot gate.

### Public-base adaptation

The public base already supplies wrapper 2 fabric parents and a legacy
console destination on reset 26. Its SPI correction preserves those existing
connections and adds the SPI reset destination to the same splitter. The
new four-byte wrapper version mapping is present only with SPI enabled; its
read/write implementation is identical to the qualified diagnostic version
word after changing only the private field names. This adaptation is subject
to the clean public build and functional workflow, separately from build07.

## Original stock06: SPI consumer advances

The corrected candidate ran once with the same machine options and unchanged
original boot inputs and six backing LUNs. The original SPI driver reported
16-word TX/RX FIFOs and 32-bit FIFO width, completed all three sets of five
Novatek identity attempts, rejected the all-FF absent chip, and finished its
driver initialization. No rejected SPI access was logged.

The kernel then reached later bus initialization. Its next real failure was
an unsupported RPMh late-init bandwidth-unvote command at address `0x50080`,
data `0x40000000`, followed by the original timeout diagnostic BUG in
`rpmh_rsc_debug` and a PID 1 panic. Android userspace was not observed. This
new runtime boundary is separate from the now-consumed SPI probe fix.

See [stock06 native evidence](evidence/2026-11-29/geni-spi-original-stock06.json)
and [original Image clock relocation proof](geni-spi-original-clock-relocations.json).
The original image's `gcc_kona_clocks` slots for IDs 120/136/137 resolve by
actual R_AARCH64_RELATIVE entries to the wrapper-2 clock objects, independently
confirming the pinned public source mapping. Original backing LUNs remained
read-only, preservation checks passed, and no owned QEMU remained alive.

## Clean public build and functional workflow

The exact public code head `a0f091562638756932c043cb2e5fb85725bbec39`
passed [workflow 46228630974](https://github.com/cyjin-yl/qemu-tb371fc/actions/runs/46228630974)
on 2026-11-29. Both `cortex-a77-architecture` and
`board-components-and-linux` completed successfully. The latter built the
public machine from source and ran the SPI fixture, all public component
gates, five Linux userspace/storage/runtime-PM gates, and both active and
suspended UFS process-checkpoint continuations. The source identity and job
steps are recorded in [the CI receipt](evidence/2026-11-29/geni-spi-public-ci.json).
This is the separate clean-build gate promised above. It does not replace
stock06's original-input outcome or turn a normal QMP exit into boot success.

## Subsequent original-input userspace evidence

A separate integrated full14 build, recorded by [PR #76](https://github.com/cyjin-yl/qemu-tb371fc/pull/76)
at `2d8f7a9d99ec46221bbaaf0325243a434d5366fb`, has already consumed
its own original six-LUN observation. It incorporates the qualified ALC
bandwidth-unvote provider and embedded UFS reference-clock contract and
reached Android first-stage init, second-stage init, ueventd coldboot and
foundational service managers. This is a different source tree and binary;
its success is not attributed to the SPI-only public branch or to stock06.
No extra original guest run was launched for this review.

The [full14 QSEE review](full14-qsee-userspace-review.md) pins that observation,
explains the next `/dev/qseecom` init action, and separates a failed feature
query's stale register value from a valid QSEE version. Its original daemon
and storage analysis establishes why the six ordinary LUNs do not supply
RPMB or a running trusted environment. Android framework completion,
interactive display, Keymaster and encrypted userdata remain unqualified.
