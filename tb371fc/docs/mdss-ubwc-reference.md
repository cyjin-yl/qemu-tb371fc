# SM8250 MDSS UBWC configuration reference

This explicit opt-in device implements three MDSS configuration words and a
child interrupt summary. It addresses the first missing MMIO operation reached
by the Linux early-supplier diagnostic. It does not implement a DPU, UBWC
decoder, display controller, framebuffer, scanout or physical display.

## Evidence and the observed boundary

The exact Linux 6.12.114 source used by both the 84-module diagnostic build and
the 80-module native-console build contains
`drivers/gpu/drm/msm/msm_mdss.c`, 18,963 bytes, SHA-256
`7633343141c618efeeb46abd186d70ee0d487f956f6f7b84186de6a86d9d72e9`.
The relevant upstream sources are
[msm_mdss.c](https://git.kernel.org/pub/scm/linux/kernel/git/stable/linux.git/tree/drivers/gpu/drm/msm/msm_mdss.c?h=v6.12.114)
and
[sm8250.dtsi](https://git.kernel.org/pub/scm/linux/kernel/git/stable/linux.git/tree/arch/arm64/boot/dts/qcom/sm8250.dtsi?h=v6.12.114).

The diagnostic initramfs revision 005 loaded the normal signed RPMh regulator,
SM8250 interconnect and DISPCC suppliers before PID 1 entered systemd. It
retained the SELinux Enforcing and loader checks. In the resulting real guest,
the early-supplier completion marker reported successful kmod exit, and MDSS
then reached `mdss_runtime_resume`. The first UBWC write caused an external
abort at physical `0x0ae00144`, with value `0x103e`. This was a failed diagnostic
boot, not a successful display or an extension of the earlier native-console
qualification. The early-supplier helper remains outside the default formal
Linux path.

The SM8250 MDSS DT resource is `0x0ae00000` plus `0x1000`, with parent interrupt
GIC SPI 83. Its existing GDSC at `0x0af03000` and DISPCC at `0x0af00000` are
separate resources. Mapping either supplier does not map the MDSS core.

## Supported registers

Only aligned, little-endian 32-bit accesses are accepted at these four words.
The enclosing 4 KiB container is transparent; it contains four four-byte
leaves. All remaining offsets remain unassigned and reject transactions.

| Offset | Word | Stored mask | Linux SM8250 write |
| --- | --- | --- | --- |
| `0x010` | `HW_INTR_STATUS` | Read only; child bits `0x1031` | None |
| `0x144` | `UBWC_STATIC` | `0x107f` | `0x103e` |
| `0x150` | `UBWC_CTRL_2` | `0x3` | `0x2` |
| `0x154` | `UBWC_PREDICTION_MODE` | `0x1` | `0x1` |

The static value contains swizzle 6, static mode 1, highest bank bit 3, and
macrotile mode 1. The masks delimit source-used fields; they are not measured
silicon masks. The source writes the three words without polling a decoder
completion or readiness bit. The model therefore stores accepted values and
provides readback without inventing such a bit or requiring a scripted order.
Reset-to-zero is a declared reference policy, not a captured hardware reset.

Narrow, unaligned and 64-bit accesses, read-only writes and unsupported bits
return `MEMTX_ERROR`. The MemoryRegion operations retain the original width
for callback rejection. The focused test must prove that an isolated leaf's
wide access does not commit a low word before rejection. A QTest `OK` response
alone is not proof: tests also require the exact rejection diagnostic and
unchanged observable state.

## Suppliers and IRQs

The board connects the new receiver to the existing GDSC state-known/power
fanouts, preserving the DSI and DP PLL receivers. A typed `mdss-provider` link
identifies that same supplier for migration validation. No regulator vote or
power state is synthesized by enabling the new device.

Register access requires known-on power and both actual DISPCC Clock inputs:

| Input | Existing output |
| --- | --- |
| `iface` | `disp_cc_mdss_ahb_clk` |
| `core` | `disp_cc_mdss_mdp_clk` |

Linux also requests HF/SF AXI bus clocks. Their external GCC parents are not
established by this reference. The model's limited configuration-storage
contract requires iface/core carriers; it does not invent an AXI frequency,
bus bandwidth or display DMA timing.

The four `child-irq` inputs correspond to DPU, DSI0, DSI1 and DP, respectively.
Their actual asserted levels produce status bits 0, 4, 5 and 12 and a level
output to GIC SPI 83. The current board has no such child interrupt producers,
so its production levels stay zero. Positive tests inject explicit QTest
levels. These fixtures do not establish a physical frame or decoder interrupt.

The top level has no interrupt mask, W1C acknowledgement, periodic timer or
synthetic completion. Known-on power gates its output. Register clock gating
does not acknowledge or clear a child level: an asserted child can keep IRQ
high while a status read rejects because a register clock is stopped.
Power-off/unknown suppresses the output while retaining the input levels.

Configuration latches survive supplier power and clock changes. Protocol reset
clears the three latches and preserves externally owned inputs. Whole-board
reset lets each supplier independently reset its own state. A still-asserted
child is not silently acknowledged by resetting this receiver.

## Selection and migration

The device is present as `/machine/mdss-ubwc` and defaults to disabled. Its
leaves reject accesses while disabled. A diagnostic using the corresponding
supplier references may add:

```text
-global qcom-sm8250-mdss-ubwc.enabled-reference=on
```

The option does not enable the GDSC or DISPCC references, alter the initramfs,
modify a DT, or establish a successful boot. Each input must belong to the
specific recorded runtime recipe.

VMState binds profile `MUB1`, base, supported words/masks and the IRQ mask. It
preserves configuration, canonical child/GDSC input levels and input clocks.
Before accepting restored state, the enabled receiver checks the GDSC's actual
restored observations and both connected source Clock periods and ratios.
IRQ is retracted before load and derived again only after validation. A stored
ready/completion boolean cannot override those checks.

`configuration-matches-sm8250` is a read-only comparison of the three latches
against `0x103e`, `2`, `1`; it is not hardware or display readiness. Other QOM
observations are pure and cannot repair a pending transaction.

## Verification and next boundary

`tb371fc/tests/test_mdss_ubwc.py` exercises the compiled device using normal
DISPCC RCG/branch writes, GDSC input fixtures without a connected RPMh parent,
literal Linux configuration, strict rejection/no mutation, IRQ routing,
retention, reset and three unmodified-stream migrations. It checks the first
restored state before target device MMIO, continuation, and normal QMP quit,
EOF and actual owned-child reaping. This is a device test, not a Linux boot.

The next independent source access in DPU initialization reads the revision
at `0x0ae01000`. That DPU resource remains unmapped, as do DSI controller and
VBIF functionality. This change must not be described as completing MDSS,
graphics or GUI migration. An actual new diagnostic run is required to
establish what progresses beyond the original UBWC write.
