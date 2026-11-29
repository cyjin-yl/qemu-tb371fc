# SM8250 MDSS RSC mode-2 request reference

This adds an explicit hardware-request producer for the existing MDSS GDSC.
It does not change the default machine's unknown hardware-request input.
Both properties below are optional and default to off:

```
-global qcom-sm8250-mdss-rsc.enabled-reference=on
-global qcom-sm8250-mdss-rsc.boot-handoff-awake=on
```

When disabled, the new device maps no MMIO and connects no request outputs.
The existing `sde-rsc-init-reference=on` initialization-storage profile therefore
retains ownership of these addresses. It is a distinct, incompatible profile:
enabling both at once fails machine creation with an explicit conflict error.
The focused test executes the original initializer/readback and checks this
startup refusal, in addition to the new state-machine tests.

The GDSC and DISPCC reference models must also be enabled. `boot-handoff-awake`
declares that firmware handed an enabled display RSC to the direct-boot kernel
with an outstanding wake request. It is not a measured silicon reset value.
It does not override the GDSC's SW_COLLAPSE/HW_CONTROL selection or MMCX parent.
If the parent is unknown or off, power remains unknown or off. The request is
latched when register clocks stop; stopping a clock does not invent a collapse.

## Source and mainline handoff

The fixed TB371FC vendor source is
[`tem423/android_kernel_lenovo_tb371fc@9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1`](https://github.com/tem423/android_kernel_lenovo_tb371fc/tree/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1).
The relevant paths are:

- [`techpack/display/msm/sde_rsc_hw_v3.c`](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/techpack/display/msm/sde_rsc_hw_v3.c):
  `sde_rsc_mode2_entry_v3` and the CLK/VID force-busy/force-idle trigger.
- [`techpack/display/msm/sde_rsc_hw.c`](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/techpack/display/msm/sde_rsc_hw.c):
  `sde_rsc_mode2_exit` clears the override, writes F1's compare value to zero,
  clears wrapper CTRL bit 3, and waits for PWR_CTRL bit 12 to clear.
- [`arch/arm64/boot/dts/vendor/qcom/kona-sde.dtsi`](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/arch/arm64/boot/dts/vendor/qcom/kona-sde.dtsi):
  version 3, driver resource `0x0af20000/0x3c50`, wrapper resource
  `0x0af30000/0x3fd4`, and the RSCC clocks.

The actual R7 `Image` SHA256 is
`932b52845cd593cce0dd5835f43176df074cb10e1224634c63f326368f9eac69`.
Its Linux 6.12.114 `drivers/gpu/drm/msm/msm_mdss.c` SHA256 is
`7633343141c618efeeb46abd186d70ee0d487f956f6f7b84186de6a86d9d72e9`.
That driver votes interconnect bandwidth, enables the iface/core clocks and
writes UBWC configuration, but does not initialize the display RSC. The awake
handoff property explicitly supplies that missing firmware condition.

## Owned words and behavior

Only nine 32-bit words respond. Both resources are transparent containers;
the other addresses remain unimplemented.

| Resource | Offset | Meaning in this reference |
| --- | --- | --- |
| driver | `0xc20` | Solver modes: source-used values 0, 3 and 7 |
| wrapper | `0x000` | CTRL enable bit 0 and mode-2 bit 3 |
| wrapper | `0x004` | Forced busy 3, forced idle `0x201`, solver control |
| wrapper | `0x024` | Read-only PWR_CTRL bit 12 from actual GDSC feedback |
| wrapper | `0x040` | CLK-mode override2; nonzero VSync modes rejected |
| wrapper | `0x2020`, `0x2024` | F0 compare value; mode-2 requires all ones |
| wrapper | `0x3020`, `0x3024` | Explicit zero writes arm manual wake |

The register buses use real DISPCC outputs `disp_cc_mdss_rscc_ahb_clk` and
`disp_cc_mdss_non_gdsc_ahb_clk`. A stopped input rejects access. The VSync clock
is not used by this manual CLK-state subset, and no VSync events are generated.

The entry path requires an awake, powered domain, solver modes 7, both F0 words
all ones, and CTRL 9. Forced idle is rejected unless forced busy was accepted
first. Forced idle changes the RSC request to off. PWR_CTRL acknowledges a
collapse only when the connected GDSC reports known-off. A software-on GDSC
therefore leaves this request pending; the test exercises that case.

For exit, the guest clears the solver override, writes both F1 words to zero,
then clears CTRL bit 3. This produces a wake request. A missing/off MMCX parent
leaves wake pending. Unknown power feedback rejects the status read instead
of returning a misleading zero. The same sequence can recover a cancelled
force-busy entry.

Whole-machine reference initialization reapplies the selected virtual handoff;
it preserves supplier inputs and does not change the GDSC's own reset policy.
The actual DISPCC `DISP_CC_MDSS_RSCC_BCR` output (`+0x4000`, bit 0) is connected
to the RSC block-reset input only when this profile is enabled. Assertion clears
the modeled registers and withdraws request validity even with register clocks
off. Accesses while held reject. Deassertion does not replay a firmware handoff:
`handoff-lost` stays set and manual-wake writes cannot recreate sequencer state.
Only whole-machine initialization can reapply the explicitly selected reference
handoff; reset does not synthesize a completed hardware wake sequence.

Wrong widths, unaligned
accesses, unsupported bits, timed wakes, VSync solver programming, and invalid
command order reject without changing state.

No hardware ID, sequence PC/busy result, sequencer bytecode execution, oscillator
calibration, timer deadline, RPMh TCS execution, frame, DMA, or display interrupt
is supplied. The vendor driver's full RSC initialization is outside this
subset. A source-used diagnostic PC read remains an explicit missing register,
not fabricated proof that the vendor function completed.

## Migration

The default disabled RSC emits no VMState section and does not connect request
outputs. Its GDSC retains the existing `MDS1` identity and wire layout.

An enabled RSC binds its GDSC to immutable identity `MDS2`. This is checked in
the existing GDSC section before functional state is loaded: an old stream
which has no RSC section cannot silently enter an RSC-enabled target. The
reverse direction is also rejected. The RSC's own `RSC2` section (VMState version 2, minimum 2) additionally
binds the handoff property and geometry, carries the command phase, reset-held
and handoff-loss state, and clocks,
and checks its request/feedback against the restored real provider. It never
repairs a mismatch by injecting new inputs during pre-load. Same-profile
awake, asleep, incomplete and reset-invalidated states can continue after
restore. The restored reset input must equal the actual restored DISPCC BCR;
it is checked before accepting the RSC state. Enabled version-1 streams are
rejected in both directions because they did not preserve guest block-reset
history. Default-disabled streams still contain no RSC section.

## Focused acceptance

```
python3 tb371fc/tests/test_mdss_rsc.py \
  --qemu /path/to/new/qemu-system-aarch64 \
  --legacy-qemu /path/to/preserved/pre-rsc/qemu-system-aarch64 \
  --out /private/output/mdss-rsc
```

The optional legacy argument runs real unmodified-stream rejection in both
directions. QTest only supplies the disconnected MMCX parent in this fixture;
it does not inject either RSC request or GDSC feedback. The test records real
QMP shutdown/reaping and distinguishes expected migration exit 1 from success.
These device tests do not establish Linux boot or an OS-produced image. Native
acceptance must record the paired early-supplier initrd and the explicit RSC
handoff properties separately from the unchanged kernel, modules, DTB and root.
