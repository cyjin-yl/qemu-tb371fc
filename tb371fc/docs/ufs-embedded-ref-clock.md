# Explicit Kona embedded UFS reference-clock topology

`-machine tb371fc,ufs-embedded-ref-clock=on` selects the pinned vendor's
embedded-instance PHY clock contract. The default remains the existing
three-input contract: XO, PHY AUX and qref must all be running. This option
requires `ufs-enabled=on` and is fixed after machine creation.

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

These descriptions are not silently reconciled into a claim about the
tablet's physical clock wiring. The default preserves the later upstream
contract. The explicit option represents the older embedded-instance software
contract for controlled comparison with the unchanged vendor inputs. Neither
topology selection is a physical register measurement.

## Digital behavior

With the option enabled, PHY startup still requires the actual XO and PHY AUX
inputs, power, deasserted block and PHY resets, POWER/START requests, complete
source-backed calibration coverage, and the existing finite readiness timer.
Stopping XO or PHY AUX removes readiness. Missing calibration, held resets,
unqualified power loss and transfers without an active link retain their
existing failure behavior. Hibern8 state retention is unchanged.

Only qref is no longer a prerequisite for this selected PHY topology. The
GCC `0x8c000` register and its output continue to follow real guest writes and
the existing clock model; software may clear the gate and observe zero hertz.
The option neither seeds that register nor reinstates it after a write. It
creates no external vote or synthetic clock. `ufs-qref-handoff` remains a
separate, explicitly selected reset policy.

The standalone legacy ICE DT node names the same gate as `bus_clk`, while the
production UFS path uses the separate `crypto_qti` integration. That node name
alone does not establish a new access requirement for every ICE register. This
change leaves the existing ICE host/ICE-core qualification intact and does not
claim to implement all standalone ICE clock consumers. The GCC output itself
remains truthful.

No kernel, DT, boot arguments or storage bytes are changed by this option.
Native observations must record it as an explicit additional machine setting.

## Migration identity

The child property is `/machine/ufs` → `embedded-ref-clock`. The existing
32-byte immutable UFS configuration digest includes an `EMBEDREF` domain
marker and policy version 1 only when this option is enabled. The disabled
digest and version-1 migration layout remain byte-for-byte compatible.

Both enabled-to-disabled and disabled-to-enabled migrations are rejected with
`SM8250 UFS migration: configuration mismatch` before resume. A matching
profile may migrate while qref is zero or while the ordinary finite PHY-ready
timer is pending, subject to the existing strict state validation. Incoming
state cannot turn this configuration on or off.

## Runtime validation

The frozen full14 candidate passed all 95 focused checks. A frozen full13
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
