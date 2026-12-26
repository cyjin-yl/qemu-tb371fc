# SM8250 DP host finite control reference

## Scope and identity

The `dp-host-reference=on` machine option enables one
`qcom-sm8250-dp-host` at `/machine/dp-host`. Its immutable reference identity
is `0x44504831` (DPH1). The default is off. This profile provides the control
registers used by Linux v6.12.114 to resume and suspend an external DP host
while no external display is connected.

There is no HPD source, AUX peer or transport, DPCD/EDID storage, mainlink,
training, pixel output, or PHY-ready producer. A valid register write records
the specified control operation. It never creates a hotplug, AUX success,
video-ready, frame, CRC, or PLL event. The existing DP PLL is a separate
device and is not a host-access prerequisite.

The motivating native05 failure was observed in the original kernel at
`dp_catalog_ctrl_reset+0x30`. Its reported `b9400114` instruction agrees
with the candidate ELF's `ldr w20,[x8]`; source/resource arithmetic selects
AHB resource 0 plus `REG_DP_SW_RESET=0x10`, or `0x0ae90010`. That is a
source/DT attribution; no live VA-to-GPA page-table walk was performed.
The [runtime and component receipts](../evidence/dp-host-20261130-91bf/README.md)
preserve this native05 observation, made with the earlier DIO executable.

Native06, using compiled source `d860f432`, passed the preceding DP control
access and ended at `qfprom_reg_read+0x44/0x78` during Adreno speed-bin reading.
Its DP counters record 8 accepted reads, 24 accepted writes, 4 software resets,
zero rejections and zero AUX GO attempts; HPD/AUX remain unbound. The new fault
is recorded by function and printed instructions without physical-address
attribution. The observation ended in kernel failure; native boot and display
remain unverified.

## Primary source contract

These are pinned official Linux stable sources at tag `v6.12.114`:

- [SM8250 DT, MDSS parent](https://github.com/gregkh/linux/blob/v6.12.114/arch/arm64/boot/dts/qcom/sm8250.dtsi#L4670-L4691)
  defines MDSS GDSC and level-high GIC SPI83.
- [SM8250 DT, DP resources](https://github.com/gregkh/linux/blob/v6.12.114/arch/arm64/boot/dts/qcom/sm8250.dtsi#L4772-L4803)
  defines AHB/AUX/link/stream resources, MDSS interrupt12, the five named
  clocks, and DP's RPMh MMCX domain.
- [dp_catalog.c](https://github.com/gregkh/linux/blob/v6.12.114/drivers/gpu/drm/msm/dp/dp_catalog.c)
  blob `6e55cbf696748a92f7fad477d64b7dcbce51b67a` implements the actual
  register reads, reset pulses, IRQ masks/ACKs, HPD control and AUX enable.
- [dp_reg.h](https://github.com/gregkh/linux/blob/v6.12.114/drivers/gpu/drm/msm/dp/dp_reg.h)
  blob `2b6c8ba2335fcc86e7bec95572347758f76b928b` defines offsets and fields.
- [dp_catalog.h](https://github.com/gregkh/linux/blob/v6.12.114/drivers/gpu/drm/msm/dp/dp_catalog.h#L14-L29)
  blob `4679d50b8c73cbd95e5721375a15e1de96806a1f` defines IRQ status bits.
- [dp_ctrl reset](https://github.com/gregkh/linux/blob/v6.12.114/drivers/gpu/drm/msm/dp/dp_ctrl.c#L1467-L1482)
  says DP_SW_RESET does not restore all programmable registers, so the
  driver explicitly rewrites the interrupt masks.
- [dp_display runtime PM](https://github.com/gregkh/linux/blob/v6.12.114/drivers/gpu/drm/msm/dp/dp_display.c#L1347-L1382)
  enables only the external DP host; PHY initialization belongs to a later
  plug handler.
- [dp_aux transfer](https://github.com/gregkh/linux/blob/v6.12.114/drivers/gpu/drm/msm/dp/dp_aux.c#L268-L319)
  rejects nonempty external DP transfers before hardware access when
  `enable_xfers` is false. Zero-sized messages can be acknowledged entirely
  in Linux software and are not evidence of an AUX hardware transaction.

The public source describes consumer behavior and several register effects.
It does not establish a full silicon POR image, electrical rail timing,
every reserved-bit behavior, or all reset-retention domains.

## Mapped registers

Only two `0x200` windows are mapped when enabled. Reads and writes must be
32-bit and naturally aligned. Unsupported offsets fail with
`MEMTX_ERROR` and a `guest_errors` diagnostic. The following table uses
physical addresses, including the AUX resource's `+0x200`.

| Address | Register | Supported contract |
|---|---|---|
| `0x0ae90010` | SW_RESET | bit0, software-held reset |
| `0x0ae90020` | INTR_STATUS1 | Separate RO pending, ACK action, RW enables |
| `0x0ae90024` | INTR_STATUS2 | Same mixed-field structure |
| `0x0ae90200` | HPD_CTRL | bit0 control latch |
| `0x0ae90204` | HPD_INT_STATUS | RO pending low4 and state bits31:29; production stays disconnected |
| `0x0ae90208` | HPD_INT_ACK | W1 action on pending low4; reads zero |
| `0x0ae9020c` | HPD_INT_MASK | RW low4, 1 enables |
| `0x0ae90218` | HPD_REFTIMER | bit16 control latch only |
| `0x0ae90230` | AUX_CTRL | bit0 enable, bit1 software-held reset |
| `0x0ae9023c` | TIMEOUT_COUNT | 16-bit reference configuration subset |
| `0x0ae90240` | AUX_LIMITS | 16-bit reference configuration subset |

No identity value is fabricated at AHB offset0. PHY_CTRL, CLK_CTRL/ACTIVE,
PSR registers, HPD event timers, AUX DATA/STATUS and other holes remain
unsupported. LINK `0x0ae90400`, P0 `0x0ae91000`, and P1
`0x0ae91400` are not mapped by this host.

Every AUX_TRANS_CTRL write is explicitly unsupported. A write carrying
GO bit9 increments only `aux-go-attempts` and fails; it does not count as an
accepted write or set any DONE/error/status result. The absence of a transport
is not represented as a measured physical sink timeout or NACK.

### IRQ fields

| Group | Pending S | ACK S shifted left 1 | Enables S shifted left 2 |
|---|---:|---:|---:|
| STATUS1 | `0x09249248` | `0x12492490` | `0x24924920` |
| STATUS2 | `0x00000249` | `0x00000492` | `0x00000924` |

STATUS1 includes status bits3,6,9,12,15,18,21,24,27. STATUS2 includes
bits0,3,6,9. Writes apply:

```c
pending &= ~((value >> 1) & S);
enables = value & (S << 2);
```

Writing status bits cannot create pending. A zero enable masks without
acknowledging; an ACK-only write also clears enables not carried in that
write. ACK bits have no persistent readback. This is the mixed register
behavior consumed by Linux's `ACK | all_enables` ISR writes.

The documented STATUS1 HPD bit0 is not in the AUX enable set. This no-peer
profile returns zero for it and tolerates it as a carried RO bit on writes.
HPD pending has its own low4 mask; no AHB bit2 global HPD gate is added.
HPD ACK clears specified pending whether currently masked or enabled.
ACK, mask, disable and reset do not create connection or disconnection events.

The pure core exposes pending/state members so isolated C test fixtures can
seed events and verify masking/acknowledgement. No production API or QOM
setter seeds those fields. The wrapper has no HPD or AUX result input.

### Reset and finite policies

Linux manually asserts and clears SW_RESET and AUX_RESET around a recommended
1000–1100us delay. The model retains the requested reset bit until software
clears it. There is no self-clear or reset-completion event, and the recommended
driver delay is not promoted into a measured minimum silicon pulse width.

Both reset functions explicitly document clearing HPD pending. SW_RESET's
non-POR behavior is independently documented by `dp_ctrl_reset_irq_ctrl`.
This profile preserves all modeled configuration, IRQ enables, non-HPD pending
and HPD connection-state storage across SW_RESET. Output IRQ is suppressed
while SW_RESET is held; other writes are refused until software releases it.
These detailed preservation/gating choices are a bounded digital reference
policy, not a claim that every physical register follows the same reset domain.

AUX_RESET also clears HPD pending. Preservation of every other modeled field
across AUX_RESET is explicitly a reference policy; the public comment alone
does not establish its complete retention behavior.

Initial device-reset values are zero reference defaults in an unconnected
environment. Device/system reset clears the core and its audit counters.
Software resets retain historical counters and update only their own rising
assertion counts. External power inputs remain owned by their providers.

TIMEOUT_COUNT and AUX_LIMITS accept only the 16-bit reference subset containing
Linux's `0xffff` writes. HPD_REFTIMER accepts only its documented bit16.
Rejecting other bits is an unsupported-profile policy, not a claim of the
silicon's reserved-bit response. No HPD period or AUX timeout is simulated.

## Suppliers and IRQ wiring

All mapped host MMIO in this first profile requires MDSS power to be known and
on, plus both actual `iface` and `aux` Clock inputs to be nonzero. This is
one consistent conservative qualification: Linux's core clock enable prepares
both clocks before the first AHB reset read. The model does not claim that
physical AHB access necessarily requires AUX clock; finer clock-domain access
rules are outside the demonstrated subset.

The board connects:

- `iface` to `disp_cc_mdss_ahb_clk`;
- `aux` to `disp_cc_mdss_dp_aux_clk`;
- `power-known` and `power-on` through the existing stateless MDSS fanout;
- the host level IRQ to MDSS UBWC child input3, representing hardware bit12,
  then through the existing aggregator to GIC SPI83.

DP_PLL lock, link clocks and pixel clocks are not consulted. The existing
MDSS provider is realized before the DP host. Its incoming-stream guard is
also bound before host realization.

Power/clock changes do not finish a transaction. This profile retains its
digital configuration across supplier changes; inaccessible MMIO fails.
The pending IRQ is logically latched and power-qualified, separate from the
MMIO access clock check. Current production has no source that asserts it.
This does not model analog retention or the whole RPMh MMCX rail.

Enabling the host requires enabled MDSS power and IRQ reference suppliers.
An enabled host with a disabled IRQ parent is a configuration error rather
than a silent loss of interrupt routing.

## Migration and default off

Enabled migration and snapshots are deliberately blocked. The wrapper has an
outgoing blocker and enabled-only pre-save/pre-load failures. That alone
would not reject an older incoming stream which lacks the optional section.
An independent local `dp_load_blocked` binding in MDSS rejects such streams
before successful provider outputs can be republished. It does not reuse a
DSI host index and does not add any VMState fields.

When disabled, the new device has no mapped windows, connected IRQ output or
VMState section. The guard is not bound. The stateless power fanout and added
clock consumers do not add migration wire fields. Tests exercise actual
default-off migration, an incoming disabled-source to enabled-target refusal,
and savevm/loadvm refusal. An optional genuine pre-DP binary permits an
additional old-to-new guard and current-to-old-to-current default-off roundtrip.

## Tests and audit interface

Run the pure production core tests:

```sh
DP_HOST_SANITIZERS=address,undefined python3 -B tb371fc/tests/test_dp_host_core.py
```

The 12 cases exercise all 13 IRQ status/ACK/enable triplets, independent
mask replacement and subset ACK, no event creation from software writes,
HPD pending/state separation, SW/AUX reference retention, atomic invalid
writes, unsupported registers/GO, and device reset. Core fixture events are
not AUX transfers or physical HPD observations.

Run the compiled-device fixture:

```sh
python3 -B tb371fc/tests/test_dp_host_reference.py \
  --qemu /path/to/qemu-system-aarch64 \
  --out /fresh/output/dp-host
```

For a genuine old executable, add `--legacy-qemu /path/to/pre-dp-qemu`.
The fixture uses qtest and no guest CPU. It drives only otherwise-disconnected
upstream MMCX inputs, programs actual MDSS GDSCR/DISPCC registers, and observes
the real host and MDSS IRQ output. It never injects a DP/MDSS IRQ, HPD state,
PLL carrier, AUX result or PHY-ready value.

The local required CI workflow includes the sanitizer core test and compiled
21-check fixture, with migration streams and snapshots excluded from artifact
uploads. Publication CI has not yet run for this DP change. Compiled checks
include the original runtime resume/suspend
sequence, held resets, no-peer time advance, independent supplier loss,
unsupported accesses, absent link/stream mappings, enabled migration and
snapshot guards, default-off restore, and actual child wait/reap. Optional
old-binary comparisons are reported separately.

Readonly QOM fields include the register latches, IRQ pending/enables,
`power-known`, `power-on`, actual `iface-hz`/`aux-hz`,
`hpd-source-bound=false`, `aux-transport-bound=false`, and:
`accepted-reads`, `accepted-writes`, `software-resets`, `aux-resets`,
`aux-go-attempts`, `rejected-accesses`, and `last-error`.
QOM observation does not increment accepted MMIO counters. There is no
counter or register asserting successful AUX execution.

A component pass establishes this finite control contract and its failures.
Native boot, a connected DP sink, panel prepare, DSI transmission, and display
scanout require their own later evidence.

## Linux 7.3 opt-in extensions

All additions for mainline Linux 7.3 `msm.ko` / `mdss_dp` probing are opt-in
(default off) so the default `dp-host-reference=on` 21-check contract and all
existing migration streams remain unchanged:

- `qcom-sm8250-dp-host.hw-version-reference=on` (requires `enabled-reference=on`):
  maps read-only `REG_DP_HW_VERSION` (`0x0ae90000` -> `0x10020000`,
  `DP_HW_VERSION_1_2`) and `REG_DP_PHY_CTRL` (`0x0ae90014`). Linux MSM
  `dp_reg.h` defines bit 0 as `DP_PHY_CTRL_SW_RESET_PLL` and bit 2 as
  `DP_PHY_CTRL_SW_RESET`. Asserting either requires an enabled, connected
  DP PLL. Both controls reset the shared digital sequence, clear PLL, PHY,
  TX and optional AUX configuration, cancel timers and stop all six clocks.
  Programming is rejected while either bit remains set. Clearing both bits
  permits fresh initialization. System reset also releases the line.
  The enabled host still blocks migration and snapshots, so the line adds
  no state to the host-disabled migration stream.
- `qcom-sm8250-dp-host.aux-timeout-reference=on` (requires `enabled-reference=on`):
  accepts `REG_DP_AUX_DATA` (`0x234`), `REG_DP_AUX_TRANS_CTRL` (`0x238`),
  `REG_DP_PHY_AUX_INTERRUPT_CLEAR` (`0x24c`), and read-only
  `REG_DP_PHY_AUX_INTERRUPT_STATUS` (`0x2bc`). Writing `AUX_TRANS_CTRL_GO`
  increments `aux-go-attempts` and asserts `DP_INTR_TIMEOUT` (`BIT(9)`) via
  MDSS child IRQ 3 (bit 12) -> GIC SPI 83 without fabricating sink DPCD/EDID
  data or `AUX_XFER_DONE`.
- `qcom-sm8250-dp-pll.aux-cfg-reference=on` (requires `enabled-reference=on`):
  maps `QSERDES_DP_PHY_AUX_CFG0` (`0x088eaa20`), `AUX_CFG3..9`
  (`0x088eaa2c..0x088eaa44`), and `QSERDES_V4_DP_PHY_AUX_INTERRUPT_MASK`
  (`0x088eaa54`) used by `phy-qcom-qmp-combo`, with a VMState subsection
  enforcing matching source/target profiles.
- `qcom-sm8250-mdss-ubwc.hw-version-reference=on` (requires `enabled-reference=on`,
  mutually exclusive with `qcom-dpu-linear.enabled-reference=on`): maps
  read-only `REG_MDSS_HW_VERSION` (`0x0ae00000` -> `0x60000000`) when DPU is
  not enabled.

Physical DP sink DPCD/EDID negotiation, link training, and audio playback over
QDSP6/ADSP remain hardware-only boundaries.
