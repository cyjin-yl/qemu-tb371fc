# Explicit Kona embedded UFS reference profile

`-machine tb371fc,ufs-embedded-ref-clock=on` retains the historical explicit
profile's construction and migration identity. It requires `ufs-enabled=on`
and is fixed after machine creation. Both settings now use the canonical
PCS/device-reference separation: internal PCS and PWM need real XO and PHY AUX;
high-speed operation additionally needs the real device-reference output.

## Two conflicting primary descriptions

The vendor history contains an intentional topology change, not merely an
absent DT property. Qualcomm author Can Guo's
[`6060f288b05327288647ee5436a202bbc98dba63`](https://github.com/tem423/android_kernel_lenovo_tb371fc/commit/6060f288b05327288647ee5436a202bbc98dba63)
of 2019-05-08 removes `GCC_UFS_1X_CLKREF_EN` and the `ref_clk` name from the
embedded Kona UFS PHY. Its design explanation says that this instance does not
need a separate CLKREF_EN. The retained inputs are `RPMH_CXO_CLK` and
`GCC_UFS_PHY_PHY_AUX_CLK`. The final pinned
[`kona.dtsi`](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/arch/arm64/boot/dts/vendor/qcom/kona.dtsi)
retains that two-clock PHY description; the delivered DT has the same two
PHY consumers.

The later upstream description differs. The
[2023-12-18 clock-topology series](https://lkml.rescloud.iu.edu/hypermail/linux/kernel/2312.2/01444.html)
states that QMP UFS on SM8250 needs XO, PHY AUX and qref, cites Qualcomm internal
information rather than downstream DT, and reports testing on the SM8250 RB5.
Its
[SM8250 patch](https://lkml.rescloud.iu.edu/hypermail/linux/kernel/2312.2/01459.html)
explicitly adds `GCC_UFS_1X_CLKREF_EN` as the PHY's third input. This is also the
topology in the tested Linux v6.12.114 DT.

The distinct consumer descriptions do not establish a different physical
readiness predicate for this tablet. The integrated model follows the actual
separation between the PHY's internal PCS reference and the external UFS device
reference. The old option remains an explicit identity for reproducing named
configurations; it cannot create a clock, choose a different readiness rule,
or certify the tablet's physical wiring.

## Digital behavior

In both profiles, PHY startup requires actual XO and PHY AUX, power, deasserted
block and PHY resets, POWER/START requests, complete source-backed calibration
coverage, and the finite 10-us readiness timer. Stopping XO or PHY AUX removes
readiness. Missing calibration, held resets, unqualified power loss and DMA
without an active link retain their failure behavior.

PCS readiness and a PWM link do not require qref. High-speed entry and Hibern8
exit require the running reference oscillator and either a running GCC qref
output or UFS_CFG1[26]'s real device-reference enable. Removing the last external
reference drops an active HS link while internal PCS can remain ready. Hibern8
may gate that external output; a subsequent HS exit fails until it is restored.
These conditions apply equally with `ufs-embedded-ref-clock=on` and `off`.

GCC `0x8c000` and its output follow real guest writes and clock propagation.
The option neither seeds that register nor reinstates it after a write.
`ufs-qref-handoff` remains a separate explicit reset policy. No kernel, DT,
boot arguments, firmware vote or storage bytes are changed by this selector.
Native observations must still record it as an explicit machine setting.

The standalone legacy ICE DT node names the same gate as `bus_clk`, while the
production UFS path uses separate `crypto_qti` integration. That name alone
does not establish a new access requirement for every ICE register. Existing
ICE host/ICE-core qualification remains in force.

## Migration identity and compatibility

The child property is `/machine/ufs` → `embedded-ref-clock`. The existing
32-byte immutable UFS configuration digest includes an `EMBEDREF` domain
marker and policy version 1 only when enabled. The disabled digest and the
version-1 main body retain the canonical default format.

Both enabled-to-disabled and disabled-to-enabled migrations are rejected with
`SM8250 UFS migration: configuration mismatch` before resume. A matching
profile can migrate with qref zero or a qualified PHY/Hibern8 timer pending,
subject to strict state validation. Incoming state cannot change the selector.
Register retention uses the canonical one-byte `gdsc-retention` subsection
described in [idle retention](ufs-idle-retention.md).

The former integration-only `idle-retention` five-byte subsection is not an
alias for this canonical wire. Historical full13/full14 streams and the old
three-input readiness rule are not covered by a compatibility claim. Optional
`--legacy-source` and `--legacy-qemu` comparisons require a compatible canonical
binary; `--negative-control` exists only to reproduce the historical three-input
control and is not current acceptance.

## Current acceptance

`test_ufs_embedded_ref_clock.py` checks finite XO/AUX startup and PWM operation
with qref genuinely off. It then checks HS admission, Hibern8 exit, real
CFG1[26] recovery, and active HS loss in both explicit profiles. The previous
power/reset/calibration, blocked DMA, pending timer and retained-power migration
checks remain, with the canonical retention format.

The integrated production tree `f49c88f914bcf96533a359f8e843a8fcbecb1012`
(commit `1b1100449a5d44bf2ea97b21d8a2d05904d7e56a`) was exercised using the
verified CI binary SHA-256
`db898f9bd12cc49e1767c5bb28871f9b2103630f7acdcc42e38f2a95dd6741d7`.
The current embedded suite passed **94/94 checks**, including three successful
migration receipts and three profile-mismatch rejections. Its shared idle helper
contains the one powered-retention assertion correction documented in
[the integration receipt](../evidence/ufs-mainline-integration-20261130.json).
All C and binary bytes stayed unchanged; historical counts below are separate.

## Historical full13/full14 validation

Before the canonical PCS/HS reconciliation, the frozen full14 candidate passed all 95 focused checks. A frozen full13
control run passed 13 checks documenting the default three-input behavior: a
real qref stop prevents readiness and Hibern8 exit, and restoring the real gate
restores operation. Neither control substitutes an unsupported-property startup
failure for an actual PHY transaction.

The positive suite keeps qref zero through calibration and ordinary idle
cycles while exercising real XO, AUX, power, START, PCS-reset, CFG1-reset and
missing-calibration failures. Five successful file migrations and five precise
rejections cover matching profiles, pending readiness/Hibern8 state, retained
power, both profile mismatch directions, and real old/default streams loaded
by new code and vice versa.

Full14 binary SHA-256 is
`7a7311db6c666941ecd572c8cc964b1b4e4b0017acd9e26aace82046130951c4`;
source tree is `03604f3062930c69c0e88846459bfc0c8c543716`. The final fixture
SHA-256 is
`aba015ae355764bcb312824e02ecfd44577e3eaf08fd9fb4ef4c5ba3a49efdc6`.
The positive result SHA-256 is
`d24625422feedb7ffc50b00fa33a6196962b9406bb938e5236866d2d0b63852f`;
the control result SHA-256 is
`809e4f283438fc2e749d5cd2bc5bd29fe025cc4b21e8c1d8b135b6130d6461c5`.
See [the runtime evidence](../evidence/ufs-embedded-ref-clock-runtime.json).
These component results establish the selected digital contract, not the
tablet physical topology or Android boot completion. Native observations are
recorded separately with the explicit machine option and immutable inputs.
