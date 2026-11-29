# SDE RSC hardware power request reference

The existing `qcom-sm8250-sde-rsc` device remains the sole owner of the
display wrapper at `0x0af30000`. Its bounded non-TCS DRV overlays are unchanged;
RPMh still owns the display DRV TCS transport at `0x0af20000`.

## Selecting the reference

The existing machine option `sde-rsc-init-reference=on` creates the device
and still requires RPMh. Its default profile remains passive initialization
storage. The additional, independent global options are:

```text
-machine tb371fc,...,rpmh-profile=reference,sde-rsc-init-reference=on
-global qcom-sm8250-sde-rsc.power-request-reference=on
-global qcom-sm8250-sde-rsc.awake-reference-init=on
```

Both new options default off. `awake-reference-init` requires
`power-request-reference`. Enabling the request profile without the awake
initialization leaves the hardware request unknown. Programming configuration
registers or waiting does not establish that an uploaded sequence executed.

**The awake initialization is an explicit reference assumption. It is not a
verified silicon reset word or a captured bootloader handoff.** It initializes
wrapper CTRL to 1, OVERRIDE_CTRL to 0x100, OVERRIDE_CTRL2 to zero and the
request to known active. It also specifies the reference state restored by
system reset. A guest DISPCC RSCC block reset withdraws validity and leaves it
unknown after deassertion; a local reset is not a new cold reference handoff.
Other existing initialization registers retain the model's zero reference
policy.

This option can test a kernel that inherits an already awake display RSC. A
native Linux run using it must report that assumption. The kernel does not
thereby execute the vendor RSC sequencer.

## Source boundary

The v3 register programming is pinned to
[OnePlusOSS SM8250 display modules commit
1d242bf29cb92defd2d569c42286e199de382bee](https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8250/blob/1d242bf29cb92defd2d569c42286e199de382bee/kernel/msm-4.19/techpack/display/msm/sde_rsc_hw_v3.c)
and the corresponding
[register definitions](https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8250/blob/1d242bf29cb92defd2d569c42286e199de382bee/kernel/msm-4.19/techpack/display/msm/sde_rsc_hw.h).
The board resource and reset remain the existing original-DT geometry and
DISPCC `DISP_CC_MDSS_RSCC_BCR`, register `0x0af04000`, bit 0.

The source initializes OVERRIDE_CTRL bit 8, enables the solver using bit 0,
and uses CTRL bits 3 and 0 followed by forced busy/idle writes (OVERRIDE_CTRL
bits 0/1 then 0/9) to enter mode 2. It polls PWR_CTRL bit 12 for the resulting
transition. Bit 8 alone is double-buffered vsync configuration, not evidence
that an off-to-on sequence completed.

| Wrapper offset | New request profile |
| --- | --- |
| `0x000` CTRL | Source-used mask `0x9`; bit 3 requests an unmodeled sequence |
| `0x004` OVERRIDE_CTRL | Source-used mask `0x303`; solver/forced busy/idle invalidate the awake result |
| `0x040` OVERRIDE_CTRL2 | Source-used mask `0x7f`; stores vsync selection, does not execute it |
| `0x024` PWR_CTRL | Read rejects; no mode-2 completion is fabricated |
| Other preexisting status words | Read rejects in the request profile; legacy passive behavior is preserved |

These are bounded source-used masks, not measured silicon write masks.
Malformed accesses and out-of-scope bits still reject without changing state.

Once a solver or mode-2 operation is requested, the control write is retained
and an unimplemented diagnostic is emitted. The request becomes unknown.
Clearing the controls cannot recover a known result because no sequence has
executed. Clearing CTRL also leaves the supported awake configuration and
invalidates the result. A guest block reset likewise loses the assumed awake
state and cannot recover it on release. A new cold/system initialization under
the explicit reference policy starts a new assumed awake state.

The model has no sequencer execution, PDC handshake, qtimer, vsync producer,
bandwidth acknowledgment, display DMA, frame or scanout. Uploaded sequence
words remain passive storage. The new profile does not turn existing zero
status reads into successful completion reports.

## Board wiring and migration

Only the request profile connects the existing MDSS GDSC
`hw-request-known` and `hw-request` inputs. GPIOs are derived outputs, not
writable QOM overrides. Loss of knowledge lowers validity before lowering
the request carrier; restoration raises the carrier before validity.
DISPCC reset output 1 drives the requester's reset input. No MDSS GDSC power
predicate is changed, and an RPMh MMCX vote remains independently necessary.

The RSC is registered before GDSC and the display clock consumers, so incoming
request state is restored before consumer validation. Its original v1 passive
VMState payload remains unchanged. The new profile uses a distinct profile
identity and an optional `/power-request` subsection for the awake policy,
lost-awake-state flag and external reset level. Profile mismatch or missing
request state rejects migration. Outputs are derived again before first
target MMIO. Default and legacy initialization-only profiles do not acquire a
power-request connection.

## Focused acceptance

`tb371fc/tests/test_sde_rsc_request.py` uses the existing owned-child QMP/QTest
transport. It issues actual RPMh XO/MMCX TCS commands, follows software enable
then hardware GDSC control, enables the two real DISPCC clocks and executes
the three SM8250 UBWC configuration writes. It does not inject power or request
GPIOs.

The checks cover the preserved passive profile, unknown default even after
configuration writes, successful handoff under the explicit awake assumption,
MMCX withdrawal, solver/mode-2 loss of validity, strict controls, RSCC/system
reset and real unmodified migrations of awake, unknown and reset-held states.
Restored state is checked through pure properties before target MMIO.
