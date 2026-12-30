# SM8250 SDCC2 reference controller

`-M tb371fc,sdcc2-reference=on` creates the SDCC2 controller used by the
unmodified MSM v5 driver. The option defaults to off. The slot is empty unless
`sdcc2-drive` names a [card backend](sdcc2-empty-reference.md). With an empty
slot, commands cannot obtain a response or
transfer media data, and power requests require the guest's own interrupt
handler to acknowledge them.

The implementation subclasses QEMU's existing `generic-sdhci` controller.
Its standard command, response, SDMA/ADMA2, interrupt and SD bus machinery is
reused. The new code provides the MCI-removed MSM register layout, vendor
power-request interrupt, GCC qualification and reference-profile migration.
It does not modify the Android kernel, input DT or boot arguments.

## Fixed sources and original fault

The vendor source is
[`tem423/android_kernel_lenovo_tb371fc@9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1`](https://github.com/tem423/android_kernel_lenovo_tb371fc/tree/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1):

| Source | Git blob | Contract used |
|---|---|---|
| [`drivers/mmc/host/sdhci-msm.c`](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/mmc/host/sdhci-msm.c) | `eda46ed2429a449ac52bbe6d1a20f3a3eca95429` | v5 offset table, complete probe, power IRQ/W1C/ACK, clock and reset, DLL configuration, capability override |
| [`drivers/mmc/host/sdhci-msm.h`](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/mmc/host/sdhci-msm.h) | `d48df26097152e7826a3b68846d865fe44445143` | HSR word order, optional debug IP layout |
| [`drivers/mmc/host/sdhci.c`](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/mmc/host/sdhci.c) | `81b65020690732b35f8a2a9dc5070856cb8915f6` | RESET_ALL followed by BUS_OFF wait; power and Host Control 2 transitions |
| [`arch/arm64/boot/dts/vendor/qcom/kona.dtsi`](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/arch/arm64/boot/dts/vendor/qcom/kona.dtsi) | `938d949ede903fc0bed8e1560d0c5c46c9145f97` | `sdhci@8804000`, one host resource, IRQs, two clocks, four-bit bus, large DMA address bus, DLL HSR words |

The original `native-full007` observation, using full05, reached `sdhci_msm_probe+0x13a4`
and aborted on the first `0x0880420c = 0x00000a1c` write. The fixed source
identifies this as `CORE_VENDOR_SPEC_POR_VAL`, before the capability, power
interrupt and standard-host setup. This model covers that complete no-card
probe path, not only the faulting word. Native progress and controlled QTest
results are separate evidence; a model or fixture being present does not by
itself establish a subsequent native boot result.

## Board wiring and reference identity

| Interface | Mapping |
|---|---|
| QOM device | `/machine/sdcc2`, only when enabled |
| Standard SDHCI bank | Region 0, `0x08804000`, `0x100` bytes |
| Strict MSM vendor bank | Region 1, `0x08804100`, `0xf00` bytes |
| Standard HC interrupt | Sysbus IRQ 0 → GIC SPI 204 |
| MSM power interrupt | Sysbus IRQ 1 → GIC SPI 222 |
| Interface clock/gate | `iface-clk`, `gate[0]`, `gcc_sdcc2_ahb_clk`, model ID 137, CBCR `0x14008` |
| Core clock/gate | `core-clk`, `gate[1]`, `gcc_sdcc2_apps_clk`, model ID 138, CBCR `0x14004`; RCG ID 139 at `0x1400c` |
| Hardware reset | `reset[0]` ← GCC reset 29, `GCC_SDCC2_BCR` at `0x14000` |
| Card detection | `card-present` → TLMM input GPIO 14, active high, absent = 0 |
| Profile identity | Always-present `tb371fc/sdcc2-reference-config` plus device profile `0x82500201` |

The [captured device tree](../evidence/expansion-20261123/android-device-inventory.json)
records interrupt cells `<0 204 4>, <0 222 4>` for `/soc/sdhci@8804000`.
The generated node describes the enabled controller
even when the slot is empty. It lists level-high `hc_irq` and `pwr_irq` in
that order, the `iface` and `core` GCC clocks, the 19.2 MHz `xo` input and
the four-bit SD bus with GPIO card detection. The normal
[GCC firmware handoff](gcc-sm8250.md#cold-state-and-firmware-handoff-are-separate-configurations)
programs the fixed GPLL9 parent used by the Linux driver's maximum-rate vote.

The card-detect polarity and GPIO 14 are the board's actual input-DT
configuration. Generic Kona MTP/CDP DTs instead use GPIO 77 active low;
those board-specific values are not substituted for the delivered board.
The guest-controlled GPIO 75 is a Bayhub power output. The model creates no
Bayhub device and does not synthesize card insertion from that output.

The known AHB branch has no known parent frequency. An open `branch-open`
signal qualifies interface access, without inventing a rate. The core has a
real connected RCG source; its gate and nonzero Clock are both required for
`INTERNAL_CLOCK_STABLE`. Selecting a stopped PLL while retaining a branch
request cannot keep the controller clock stable. The SDCC2 option enables
the existing explicit parentless-gate reference policy for its interface.
No GDSC, ICE, calibration or sleep clock is fabricated for this DT node.

`CORE_MCI_VERSION = 0x10000071` is an explicit reference personality. No
physical SDCC revision was captured. The chosen major 1 / target 0x71
follows the driver's defined 7 nm DLL configuration path. The generic
standard version is SDHCI v3 (`HOST_VERSION = 0x2402`). Initial capabilities
`0x116834b4` derive from QEMU's implemented SDHCI features with ADMA1 removed,
64-bit ADMA2 enabled and the v5 software voltage override retained. The
nominal capability clock field is inherited reference data, not a physical
measurement; the vendor driver uses its DT frequency table, and execution
is qualified by the actual connected Clock.

## Registers and no-card behavior

The standard `0x00..0x5f` words and slot/version word at `0xfc` delegate to
the existing SDHCI engine, with explicit handling for power, voltage,
reset and clock qualification. The unused standard gap is not a RAM bank.

| MSM offsets | Behavior |
|---|---|
| `0x200`, `0x254`, `0x258`, `0x25c`, `0x388` | DLL/DDR configuration with the fixed source's fields and HSR word layout |
| `0x208` | DLL status remains zero: no DLL lock or DDR calibration is claimed |
| `0x20c` | Vendor control, reset `0xa1c`, with explicit power-save, DMA, pad, MCLK and selection fields |
| `0x210` | Reset workaround and MID controls; digital host-reset request self-clears |
| `0x214`, `0x218` | Read-only generic ADMA error address view; zero without an ADMA error |
| `0x21c` | Host capability override for voltages, 64-bit addressing and the 8-bit host flag set by mainline `sdhci_msm_probe`. The removable slot remains wired for four data lines. |
| `0x224`, `0x250` | Defined DDR control, power-save and FIFO fields |
| `0x240` | Latched BUS_OFF, BUS_ON, IO_LOW and IO_HIGH requests |
| `0x244` | Four-bit interrupt mask |
| `0x248` | Write-one-to-clear request status, reads zero |
| `0x24c` | Guest-written success/failure acknowledgement, never generated by the model |
| `0x318`, `0x320` | Explicit reference revision and switchable-voltage capability |
| `0x308`, `0x324`, `0x35c` | Empty MCI activity views in the no-card reference configuration |
| `0x328`, `0x32c`, `0x358` | Optional debug IP absent; bounded testbus selector storage and no instrumentation output |

The five publicly supplied HSR words can be programmed and read back. That
does not set either lock bit. Writing a tuned-clock selection also cannot
manufacture a successful tuning result. The new controller does not
advertise or implement the optional debug-IP history engine, CQE or secure
firmware services.

Vendor accesses support aligned byte, halfword and word operations within
one defined word. This includes the driver's byte PWRCTL accessors and its
word save/restore accessors. Unknown offsets, read-only writes, reserved
bits and unaligned accesses return a transaction error and preserve state.
Complete HSR words remain full width where the fixed source does not give
a narrower field definition.

The power handshake is observable:

1. Writing standard power-on latches a BUS_ON request and raises the power
   interrupt when unmasked. The requested standard register value remains
   readable even with no card; this is the MSM handshake that the generic
   controller alone does not provide.
2. The driver's interrupt handler reads status and clears it through W1C.
   When card detect is low, the real driver writes `BUS_FAIL = 2` and returns.
3. `sdhci_msm_check_power_status()` then writes standard power-off, producing
   a fresh BUS_OFF request. Guest cleanup and its acknowledgement complete
   that request. Neither acknowledgement creates a medium.
4. Host Control 2 bit 3 transitions independently latch IO_LOW or IO_HIGH.
   Rewriting the unchanged initial high-voltage selection produces no event,
   matching the driver's explicit no-transition exception.

The HC interrupt and MSM power interrupt have separate enable/status and
W1C controls. A no-card response command executes the real generic command
path and records command timeout. It does not supply a card response or
start media DMA. Address programming alone with no card is configuration,
not permission to transfer. Stopping the core or SD clock cancels an
already pending transfer and reports standard data timeout if enabled.

Standard RESET_ALL resets the inherited host state, preserves the vendor
configuration and generates BUS_OFF if the old requested power was on.
GCC BCR resets both the host and MSM registers. Held reset and closed AHB
gates reject MMIO mutation. Ordinary clock gating retains configuration.

## Migration and validation

The device wraps the existing SDHCI migration description and additionally
saves MSM registers, both input clocks, gates, reset and Host Control 2
(which is absent from generic SDHCI's v1 state). Post-load checks reject
reserved vendor state, a forged lock, incompatible capability changes,
mutually contradictory requests, held-reset stale configuration, invalid
FIFO/block sizes and impossible no-card transfer or insertion timers.
The optional generic pending-insert subsection is rejected because this
reference profile never enables that quirk. These checks prevent an
incoming stream from reaching inherited FIFO or pending-insert assertions.
Both actual HC/wakeup and power IRQ levels are restored from latched state.

The board's always-present configuration section rejects both directions
of enabled/disabled profile mismatch, including a source with no SDCC2
device section at all.

Run the controlled suite with:

```sh
python3 tb371fc/tests/test_sdhci_sm8250.py \
  --qemu /path/to/qemu-system-aarch64 --out /path/to/new-results
```

The suite uses real QTest/QMP processes, real GCC/TLMM wiring and no media.
It follows the v5 probe sequence, verifies the inherited command timeout
and absence of DMA, exercises the byte/word power handshake, two separate
IRQs, stopped-source qualification, reset, defined HSR programming and
strict invalid accesses. Two real file migrations preserve pending IRQs
and retained clock-off state. Profile mismatches and mutated lock/reset
streams must fail before resume. Runtime results and immutable binary/test
hashes are recorded only by an actual execution; they are not inferred
from source compilation.

## Actual runtime result

The full06 candidate passed all 83 controlled SDCC2 checks in 9.677 seconds.
The candidate SHA-256 is f9c07e78d9f8a953df870ec0c04eda1c1ecd88a1c608773935ae734da8744ee4,
from source tree 51a884225eb2367954ce8435ad024faa893fb0f6. The tested publication
fixture SHA-256 is 46dffa4782f4b873719f855cb291b8a16b1e29cde1dba62bcb5ddb6654f509fb.
The compiled model, binary and tested fixture hashes remained unchanged.

This includes two actual file migration round trips, both profile-mismatch
directions, and five malformed incoming states rejected before resume:
forged DLL lock, stale reset-held vendor state, oversized block length,
out-of-range FIFO cursor, and the unsupported inherited pending-insert
subsection. Vendor FUNC2 reset, standard software reset, and GCC hardware
reset have separate checks. No SD card or Android image was supplied.

The first attempt exposed a fixture variable collision that requested file:604
instead of the default-off migration file; QMP rejected that nonexistent path.
Only the fixture was corrected before the passing run. Both raw attempts are
retained. This component result does not claim a subsequent native boot result.

The [sanitized runtime receipt](../evidence/sdhci-reference-runtime.json) records
all actual check names, input hashes, migration stream hashes and process exits.
