# SM8250 DSI host reference

This is an opt-in digital controller model for the two SM8250 DSI hosts.
It implements controller registers, bounded command DMA descriptors and
interrupt semantics. It does not claim a working physical display link.

## Source profile and evidence boundary

The selected identity is **6G major 3, v2.4 step 0**:
hardware version at physical offset 0x000 is 0x20040000; version at 0x1f4
has major byte 3; scratch at 0x1f0 resets to zero. The latter permits the
Linux legacy-version probe to fall through to the 6G probe.

These are a deliberate reference profile. The exact TB371FC silicon step,
low version bits, reset image and cycle timing have not been measured here.
Linux supports both v2.4 step 0 and step 1. The compatible string
qcom,dsi-ctrl-hw-v2.4 alone does not distinguish those steps.

Primary sources:

- [Linux v6.12.114 dsi_host.c](https://github.com/gregkh/linux/blob/v6.12.114/drivers/gpu/drm/msm/dsi/dsi_host.c):
  dsi_get_version, 6G register shift, embedded MSM TX headers, DMA address,
  trigger, ISR and reset sequence.
- [Linux v6.12.114 dsi_cfg.h](https://github.com/gregkh/linux/blob/v6.12.114/drivers/gpu/drm/msm/dsi/dsi_cfg.h)
  and [dsi_cfg.c](https://github.com/gregkh/linux/blob/v6.12.114/drivers/gpu/drm/msm/dsi/dsi_cfg.c):
  v2.4.0/v2.4.1 IDs and supported controller configurations.
- [Linux DSI register XML](https://github.com/gregkh/linux/blob/v6.12.114/drivers/gpu/drm/msm/registers/display/dsi.xml):
  control, clock, status, IRQ and timing bit fields. These legacy XML
  offsets need the 6G +4 shift; the model uses physical shifted offsets.
- [Linux MIPI packet types](https://github.com/gregkh/linux/blob/v6.12.114/include/video/mipi_display.h)
  and [packet construction](https://github.com/gregkh/linux/blob/v6.12.114/drivers/gpu/drm/drm_mipi_dsi.c):
  short/long classification and semantic parameter lengths.
- [Qualcomm controller registers](https://github.com/OnePlusOSS/android_kernel_oneplus_sm8250/blob/98719830b0de5584f5588bbe9f4c8304d97a64c6/techpack/display/msm/dsi/dsi_ctrl_reg.h)
  and [common implementation](https://github.com/OnePlusOSS/android_kernel_oneplus_sm8250/blob/98719830b0de5584f5588bbe9f4c8304d97a64c6/techpack/display/msm/dsi/dsi_ctrl_hw_cmn.c):
  physical offsets, DMA trigger, extra interrupt pairs, error sources,
  inverse-polarity error mask, two-write ACK-error clear and reset retention.
- [Qualcomm v2.0 command implementation](https://github.com/OnePlusOSS/android_kernel_oneplus_sm8250/blob/98719830b0de5584f5588bbe9f4c8304d97a64c6/techpack/display/msm/dsi/dsi_ctrl_hw_2_0.c)
  and [v2.2 implementation](https://github.com/OnePlusOSS/android_kernel_oneplus_sm8250/blob/98719830b0de5584f5588bbe9f4c8304d97a64c6/techpack/display/msm/dsi/dsi_ctrl_hw_2_2.c):
  embedded command controls, readback and generation-specific configuration.
- [Kona display DT](https://github.com/OnePlusOSS/android_kernel_oneplus_sm8250/blob/98719830b0de5584f5588bbe9f4c8304d97a64c6/arch/arm64/boot/dts/vendor/qcom/kona-sde.dtsi):
  controller addresses and v2.4 compatible.
- [Linux SM8250 DT](https://github.com/torvalds/linux/blob/v6.12/arch/arm64/boot/dts/qcom/sm8250.dtsi):
  MDSS IOMMU stream 0x820 and DSI interrupt inputs 4/5 in the MDSS domain.

## Files and board contract

Production code is split into qcom-sm8250-dsi-host-core.c, which has no
QEMU dependencies, and qcom-sm8250-dsi-host.c, which adapts actual QEMU
power, clock, translated memory, timers and IRQs. Tests compile the same
production core, not a second implementation.

Each qcom-sm8250-dsi-host instance has one 0x400 MMIO aperture, mapped at
0x0ae94000 or 0x0ae96000. DSI1's previously absent version-probe access is
therefore physical 0x0ae961f0.

| Connection | Contract |
| --- | --- |
| enabled-reference | Boolean property, default false |
| dma | MemoryRegion link from arm_smmuv2_get_dma_mr(apps_smmu, 0x820) |
| mdss-provider | Enabled MDSS GDSC DeviceState link |
| irq-parent | Enabled MDSS IRQ aggregator DeviceState link |
| iface, byte, pixel, esc | Clock inputs; all must have actual sources when enabled |
| power-known, power-on | GPIO inputs from actual MDSS provider |
| reset | Active-high block-reset GPIO input |
| phy-ready | GPIO input from an actual modeled physical TX-ready producer |
| phy-reset | GPIO output reflecting PHY_RESET bit 0 |
| sysbus IRQ 0 | DSI0 to child-irq index 1; DSI1 to index 2 |

The existing aggregator maps GPIO indices 0/1/2/3 to hardware bits
0/4/5/12. Hardware interrupt bit 4 is not GPIO index 4.

An enabled device requires all supplier links and clock sources. MMIO
access then requires known/on power, a running iface clock, no block
reset and aligned 32-bit accesses. Byte/pixel clocks are not required
merely to identify the controller.

The board must bind the MDSS incoming-migration guard when enabling this
reference. Runtime migration and snapshots are blocked by the host;
a provider guard is also needed to reject an old stream lacking a DSI
VMState section. Default-off devices add no active VMState payload.

## Register behavior

Named configuration words have explicit masks. Unknown offsets and
unimplemented bits return MEMTX_ERROR instead of acting as a blanket
zero-filled register file. Configuration storage for video/DSC does not
activate a video, DSC or pixel path.

| Physical offset | Register | Implemented behavior |
| --- | --- | --- |
| 0x000 | HW_VERSION | Selected v2.4.0 reference identity |
| 0x004 | CTRL | Engine/lane controls; loss of required TX enable cancels DMA |
| 0x008 | STATUS | Actual core busy; contention leaf W1C |
| 0x00c | FIFO_STATUS | Empty flags when idle; source error W1C |
| 0x03c | COMMAND_MODE_DMA_CTRL | Embedded command mode; LP supported by contract |
| 0x048 / 0x04c | DMA_BASE / DMA_LEN | 32-bit IOVA and bounded length |
| 0x068 | ACK_ERR_STATUS | Captured leaf errors; write bits then zero clears them |
| 0x06c..0x078 | Readback words | Cleared storage; no fabricated RX response |
| 0x084 / 0x090 | TRIG_CTRL / TRIG_DMA | Software trigger selection and one-shot DMA request |
| 0x098 | BTA trigger | Unsupported; no fabricated turnaround response |
| 0x0a8 | Lane status | Unsupported; no fabricated stop/ULPS state |
| 0x0b4 / 0x0c0 | PHY / timeout status | Source-defined error leaves and W1C |
| 0x10c | ERR_INT_MASK0 | 1 suppresses a source, 0 enables it |
| 0x110 | INTR_CTRL | Interleaved W1C status and ordinary RW enables |
| 0x118 | Soft reset | Cancel execution, clear status/errors, retain configuration |
| 0x11c / 0x120 | Clock control/status | Stored gates; sourced AON activity subset |
| 0x12c | PHY_RESET | Hold/cancel boundary; does not implement analog reset |
| 0x1f0 / 0x1f4 | Scratch / VERSION | Writable scratch and selected major-3 identity |

INTR_CTRL status bits are 0, 8, 10, 12, 14, 16, 20, 24, 28 and 30.
Their enable bits are the adjacent bit above each status bit. Thus the
Linux ISR's read-then-write-back clears observed status while retaining
enables. The error summary is driven by unmasked error leaves; clearing
only the summary does not hide an uncleared leaf.

Only an actually completed supported DMA transaction produces status bit
0. No video, MDP, BTA or TE success event is generated. Other interrupt
pairs are stored/cleared so the register semantics remain consistent;
there is currently no producer for those unimplemented events.

Soft reset requires CTRL bit 0 cleared. The Linux path may retain command
mode bit 2, so requiring every engine bit to be zero would reject that
actual driver sequence. Reset preserves timing/configuration, DMA words
and enable masks because the cited drivers do not reprogram all of them
after their reset pulse. The profile models cancellation of the digital
pipeline; the full internal reset clock tree is not implemented. MMIO's
iface-clock check must not be interpreted as proof that all silicon
reset clocks were running.

## Actual command DMA path

The supported profile is nonbroadcast embedded TX, software trigger 4,
DPHY mode, enabled controller/command/clock lane and at least one data
lane. DMA IOVA and length must be four-byte aligned. Length is nonzero and
at most 65536 bytes, and the range cannot wrap beyond 32-bit IOVA space.

The QEMU adapter additionally requires:

1. Actual power and all command clock sources.
2. Local documented command clock gates.
3. A true PHY-ready input with PHY reset deasserted.
4. A connected TX transport registered before realization.

It then reads the complete descriptor buffer through the provided SMMU
AddressSpace. A failed translation or bus read delivers no packet. There
is no fallback to physical system RAM.

A successful snapshot is scheduled for a clock-derived dispatch quantum.
This is an explicit digital reference scheduling policy, not a measured
serializer timing formula. Any intervening clock, power, reset or
PHY-readiness loss discards the snapshot and cancels the timer. Elapsed
time alone cannot complete a command.

The core first validates the whole descriptor chain, then hands each
packet to the connected transport. A malformed later descriptor causes
zero handoffs. If a transport refuses a later valid packet, already
consumed packets remain counted, but the entire DMA does not complete.

The callback's true return means complete-packet consumption at the
**reference TX handoff boundary**. It does not mean panel acknowledgement,
readback, display acceptance, or a measured physical serializer-end
cycle. Ordinary non-BTA writes do not require a panel ACK. The callback
is synchronous and must not reenter the host.

Only when every validated packet was actually consumed does the core
clear busy, increment transactions and latch DMA_DONE. No transport
means this model's TX path is unsupported; it is not presented as a real
panel timeout or as a universal hardware rule.

### MSM descriptor format

The buffer is not a raw four-byte MIPI header:

| Byte | Meaning |
| --- | --- |
| 0 | Short data 0, or long word-count low byte |
| 1 | Short data 1, or long word-count high byte |
| 2 | Data ID: virtual channel in bits 7:6, data type in bits 5:0 |
| 3 | LAST bit 7, LONG bit 6, BTA bit 5 |
| 4 onward | Long payload, then four-byte alignment |

Short packet API length is the semantic number of command/parameter
bytes. The two original header data bytes are also preserved separately,
including unused short data bytes, so a future transport need not invent
them. For a long packet those bytes preserve the original word count.

The model checks known MIPI types, LONG/type agreement, byte bounds,
alignment, reserved flags and exact LAST termination. Alignment padding
values are ignored: the cited drivers emit ff, but no primary source
establishes ff as a hardware requirement. BTA and read types are refused
until a real receive/turnaround implementation exists.

Examples from the driver encoding:

- 11 00 05 80: DCS short sleep-out command, LAST.
- 03 00 79 c0 b0 01 02 ff: VC1 DCS long write with three payload bytes, LAST.

The bounded parser accepts either as actual descriptor input, and tests
also cover a combined short/long chain with one final LAST marker.

## Errors and limitations

A translated DMA fetch failure sets the documented FIFO DMA-underflow
leaf, bit 10. Mapping this emulator bus failure to starvation is an
explicit reference policy, not a captured hardware trace. ERR_INT_MASK0
bit 9 suppresses that source, and INTR_CTRL bit 25 enables the global
error IRQ. No DMA_DONE is generated.

Malformed descriptors and unsupported paths record last-error and fail
the reference transaction. They do not invent a hardware ACK, timeout,
lane-ready flag or successful completion. Readback remains empty until
a real RX producer exists.

Current exclusions are PHY analog enable/REFGEN_READY, lane sequencing,
ULPS/stop state, read/BTA response, broadcast/master synchronization,
video/MDP/DSC scanout, TPG FIFO mode, CPHY, panel initialization and pixels.
The existing hw/input/nt36532-reference.c is the SPI touchscreen model,
not a DSI panel. A display panel can share the NT36532 family name without
being that touch endpoint.

The existing DSI PLL implementation also has a separate mismatch with
the Linux PHY path: Linux's partial bias sequence and REFGEN_READY poll
do not satisfy the current full vendor-recipe PLL predicate. This host
does not relax that predicate, fabricate PHY-ready or modify the guest
DT to bypass it. A valid three-read identity proves only controller
identification, not completed panel initialization.

QOM exposes transactions, packets, payload-bytes, failures,
cancellations, successful-dma-bytes, dma-faults, busy, transport-bound,
phy-ready and last-error. DMA bytes count successful memory snapshots;
packets count successful transport handoffs; transactions count complete
descriptor chains. These are separate observations.

## Validation

Run inside the development container:

    DSI_HOST_SANITIZERS=address,undefined python3 tb371fc/tests/test_dsi_host.py

The test invokes a single C compiler and exercises the production core
with AddressSanitizer and UndefinedBehaviorSanitizer. Fifteen test groups
cover identity, short/long/chained packets, unused header bytes, arbitrary
alignment padding, absent/refusing transport, twelve malformed chains,
DMA bounds including a valid 64-KiB buffer, reset retention, held PHY
reset, lane disable, busy configuration, IRQ/W1C/masks and ACK clearing.

This core test does not verify QEMU board wiring, real SMMU translation,
virtual-timer cancellation or guest boot. Integration should verify those
separately, including clock/power/reset loss followed by a virtual-clock
advance with no late DMA_DONE. No native panel/display success is claimed
by the standalone tests.

## Board integration

The two 0x400-byte controller windows are opt-in with
`-global qcom-sm8250-dsi-host.enabled-reference=on`. Both bind the MDSS SID
0x820 DMA address space and existing DISPCC clocks. Their IRQ outputs enter
MDSS child GPIO indices 1 and 2 (hardware bits 4 and 5). Power feedback uses
the existing MDSS fanout. Each host PHY reset now drives its own PLL bank's
`host-reset` input, invalidating that bank's qualification and pending lock;
release does not invent a replacement recipe or a lock result.

Enabling this host also blocks incoming legacy streams at the existing MDSS
provider, before an absent DSI VMState section could be mistaken for restored
state. Disabled hosts leave legacy provider wire fields unchanged.

No PHY-ready producer or TX transport is wired by this contribution. The
reference PLL still does not implement REFGEN_READY or analog lanes, and
separate byte-interface/bus clock dependencies remain work for a real TX
transport. This contribution can establish host probing and controller/error
behavior; it cannot establish panel initialization or displayed pixels.

## Native Linux observation (2026-11-30)

The complete system binary at source `97a1ee494e356b5f78284ab29cc2c46265a7a1a5`
(SHA-256 `2ee5ec214b6011fed2c42db12041b9af8feaf129317cee02d04123297d42f5db`)
was run with the unchanged research7 Linux 6.12.114 kernel, Linux initrd, DTB
and Fedora research rootfs. The command-line model delta from the previous native005 observation was
enabling this host reference, alongside the new binary. The supplied initrd was used as an opaque boot input; it was not parsed.

Both `ae94000.dsi` and `ae96000.dsi` probed successfully. The previous external
abort reading DSI1 scratch at `0x0ae961f0` did not recur. The guest completed its
early suppliers with `enforcing=1`, entered systemd, reached `multi-user.target`
after 129.67 seconds of wall observation, and showed the serial login prompt
after 132.68 seconds. The 240.82-second observation ended at its time bound
with QMP stop/quit and a normally reaped QEMU process. No kernel panic, Oops or
external-abort marker was observed. The read-only input identities were unchanged;
the large rootfs digest remains a historical digest, not a new full-file hash.

This is a serial Linux boot result. It is not a panel scanout result. At stop,
both hosts reported zero transactions, packets and DMA bytes, no bound transport,
and `phy-ready=false`. Both DSI PLLs still lacked a complete recipe and were
unlocked. The log retained early parent-prepare PLL timeouts, a missing downstream
DRM bridge and a failed synchronized KTZ8866 backlight initialization. These
remaining dependencies must be implemented before claiming panel transmission.

The compiled-device reset regression reuses the existing literal PLL recipe.
Its three checks cover active reset and independent-bank isolation, cancellation
one nanosecond before a lock deadline, and real host `PHY_RESET` MMIO through the
board wire. The latter writes `0x0ae9412c` with an actual DISPCC-sourced iface clock;
it does not inject the PLL reset GPIO directly. It requires a fresh recipe to
recover after reset. The public functional workflow runs this regression in its own required
DSI host PHY reset step.

Compact source/binary identities, exact launch arguments, milestone lines,
final QOM state and log digests are in
[`../evidence/dsi-host-20261130-91bf`](../evidence/dsi-host-20261130-91bf).
The same binary also passed all nine GLINK guest/checkpoint checks. The core
ASan/UBSan step passed all 15 tests in workflow run 46333397615. That full
workflow subsequently passed both jobs, all 111 component gates, all five
Linux gates, and the active/runtime-suspended UFS checkpoint steps.
