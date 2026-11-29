# UFS qref firmware handoff

This opt-in policy supplies one piece of boot firmware state that is absent
from the captured kernel, ramdisk, device tree and block images:

```text
-machine tb371fc,ufs-qref-handoff=on
```

The default is off. With the policy enabled, GCC reset initializes only
`GCC_UFS_1X_CLKREF_EN` at offset `0x8c000`, bit 0, to enabled. Normal clock
propagation, source frequency, software gating, UFS power, reset, calibration
coverage and finite PCS readiness remain authoritative. No UFS PHY, HCE, link
or LUN status is forced to success.

## Why the policy is explicit

At Lenovo source commit
[9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1](https://github.com/tem423/android_kernel_lenovo_tb371fc/tree/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1):

* [kona.dtsi](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/arch/arm64/boot/dts/vendor/qcom/kona.dtsi)
  gives the UFS PHY only `ref_clk_src` (RPMh CXO) and `ref_aux_clk` (GCC
  PHY AUX). The captured device tree has the same two-clock list.
* [phy-qcom-ufs.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/phy/qualcomm/phy-qcom-ufs.c)
  enables the supplied source and auxiliary clocks. Its `ref_clk` and
  `ref_clk_parent` are optional and absent from that node.
* [gcc-kona.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/clk/qcom/gcc-kona.c)
  defines `gcc_ufs_1x_clkref_en` as the bit-0 branch at `0x8c000`, but its
  probe does not initialize that branch.
* Upstream [Linux v6.12.114 sm8250.dtsi](https://github.com/gregkh/linux/blob/v6.12.114/arch/arm64/boot/dts/qcom/sm8250.dtsi)
  explicitly lists the third PHY clock `qref`, supplied by
  `GCC_UFS_1X_CLKREF_EN`. Removing that clock dependency from the PHY would
  erase an existing hardware/software contract.

This supports treating the downstream omission as a boot firmware handoff
dependency. It does **not** establish the physical power-on reset value or
prove what a particular bootloader wrote. The policy is an explicit reference
assumption, not a silicon register capture. A read-only check found no
available `/dev/mem` or clock-debug register interface on the physical tablet;
no interface was enabled and no physical register was written.

## Observed failure before the policy

The unchanged full04 binary
`47e43bb92b40d11f55cf55c4d40bbc6f633cc55c00029241b6b20245c6e1be88`
was observed with the unchanged captured-device inputs and all six original
LUNs opened read-only beneath overlays. During the failed PCS wait:

| State | Observed value |
| --- | --- |
| GCC qref control, PA `0x0018c000` | `0x80000000`: software enable clear, halted |
| qref clock | 0 Hz |
| PHY reference and auxiliary clocks | 19.2 MHz each |
| UFS core / UniPro / aggregate clocks | 300 MHz each |
| UFS interface clock | 100 MHz |
| UFS PHY GDSC, PA `0x00177004` | `0x80000800` |
| UFS CFG1 | `0x00000001` |
| PHY START / POWER / SW_RESET / READY | 1 / 1 / 0 / 0 |

The observer read QEMU state and the documented non-clearing control/status
registers. It wrote no guest memory. The matching public evidence summary is
[ufs-qref-handoff-diagnosis.json](../evidence/ufs-qref-handoff-diagnosis.json).
That run remained a kernel failure, with no Android userspace claim. Raw LUN
hashes were tied to the previously completed full-hash receipt; they were not
recomputed during this attempt, and post-hash immutability is not certified.

## State and checkpoint contract

A guest write that clears bit 0 closes the real gate and propagates the loss
to PHY readiness. The policy does not keep the gate enabled in the background.
A system reset reapplies the explicitly selected boot policy. Migration
instead restores the source register value, including a software-disabled
gate, without reapplying reset policy.

The GCC migration stream binds the immutable handoff configuration. An
on-profile stream loaded by an off-profile machine, and an off-profile stream
loaded by an on-profile machine, are rejected with
`ufs-qref-handoff profile mismatch`. The off-to-on check also applies when
the source omitted the optional on-profile subsection.

## Public verification

[test_ufs_qref_handoff.py](../tests/test_ufs_qref_handoff.py) programs the
vendor driver's actual calibration tables through QTest. The independently
pinned data in
[ufs-vendor-phy-calibration.json](ufs-vendor-phy-calibration.json) comes from
[phy-qcom-ufs-qmp-v4.h](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/phy/qualcomm/phy-qcom-ufs-qmp-v4.h),
Git blob `4d4fd5ce5c0c6936aebbe2b0239fa5efd9cf5a17`, retaining the upstream
copyright and GPL-2.0-only attribution.

The fixture covers the 121-write G4 Rate-A/two-lane sequence and the
120-write non-G4 Rate-B/two-lane sequence, thereby using all five vendor
tables. It checks the default missing-qref failure, the explicit handoff,
missing calibration coverage, the finite PCS deadline, real UIC link startup,
AUX and qref loss, PHY and machine reset, actual migration with a
software-disabled gate, and both profile mismatch directions without resume
or media changes. This tests digital programming and clock contracts; it
does not establish physical analog calibration.

Runtime verdicts must come from a completed fixture result and its bound QEMU
hash. The source addition alone is not a passing result.

## Completed full05 verification

The frozen full05 QEMU binary
`3bb399285414ade2445a85e44445bf255ab05d2291c1f94ed52fadec5cf3100a`
passed all **47 / 47** checks, including actual migration and both profile
rejection directions. The fixture and binary hashes remained unchanged.
The sanitized result is [ufs-qref-handoff-runtime.json](../evidence/ufs-qref-handoff-runtime.json).

With the same binary and unchanged captured-device inputs, the downstream
4.19 driver passed its earlier PCS wait and reported the initial UFS link
power state (gear 1, one lane, SLOWAUTO in both directions). That bounded
run then stopped on an independent USB PHY register abort; six-LUN
enumeration and Android userspace had not yet been observed.
