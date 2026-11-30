# UFS idle Hibern8 retention and PHY diagnostics

The digital wrapper models the fixed vendor driver's idle clock-gating sequence: enter Hibern8, turn off PHY and clocks, collapse the host GDSC with register retention requested, restore power and clocks, then issue Hibern8 exit without reinitializing HCE or the request lists.

## Source contract

All vendor references below are pinned to Lenovo source commit `9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1`:

- [ufshcd.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/scsi/ufs/ufshcd.c), blob `e57ad7dee2cc369e6ef221bd7919f126566e4c57`: `ufshcd_gate_work`, `ufshcd_ungate_work`, and `ufshcd_hba_vreg_set_lpm/hpm` permit a quiescent Hibern8 link to survive the host supply toggle. The ungate path does not rewrite HCE, IE, queue bases or the prior protocol configuration. Preserving those registers is an inference required by that software sequence, not a physical retention measurement.
- [ufs-qcom.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/scsi/ufs/ufs-qcom.c), blob `8c4811ddcc76db944a976e71f500b9aac463da0e`: `ufs_qcom_setup_clocks` powers down/up the analog PHY during idle gating; `ufs_qcom_set_caps` permits Hibern8 power collapse for the modeled controller revision. `ufs_qcom_force_mem_config` retains ICE memory and permits non-ICE RAM powerdown; these CBCR controls are distinct from register FF retention.
- [gdsc-regulator.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/clk/qcom/gdsc-regulator.c), blob `ee8b6a2cde8994d3f767071e0855fddd8f4a73fd`: `qcom,retain-regs` requests GDSCR bit 11. Software collapse sets bit 0 without clearing bit 11; hardware control bit 1 is not a prerequisite. The pinned [kona.dtsi](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/arch/arm64/boot/dts/vendor/qcom/kona.dtsi), blob `938d949ede903fc0bed8e1560d0c5c46c9145f97`, declares this property on the UFS PHY GDSC used by `vdd-hba`.
- [phy-qcom-ufs-qmp-v4.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/phy/qualcomm/phy-qcom-ufs-qmp-v4.c), blob `ed3b8b35aa6cd508b9bcd05ab5cef35d0bac62bf`, and [its header](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/phy/qualcomm/phy-qcom-ufs-qmp-v4.h), blob `4d4fd5ce5c0c6936aebbe2b0239fa5efd9cf5a17`, define the analog-power controls, separate PHY reset and six diagnostic dump ranges.

The Linux v6.12.114 path also constrains this boundary. Its [QMP UFS driver](https://github.com/gregkh/linux/blob/v6.12.114/drivers/phy/qualcomm/phy-qcom-qmp-ufs.c), blob `ca943ce4c8a9ea46725680c41b9217c0d51e00d8`, asserts PCS SW_RESET, clears START and powers down during ordinary `phy_power_off`. On resume it reprograms calibration, clears PCS SW_RESET, starts the PHY and polls readiness. [ufs-qcom.c](https://github.com/gregkh/linux/blob/v6.12.114/drivers/ufs/host/ufs-qcom.c), blob `ba760aab3a7d7035f3c56af22c06eec96be5263a`, invokes these operations from clock gating; [ufshcd.c](https://github.com/gregkh/linux/blob/v6.12.114/drivers/ufs/core/ufshcd.c), blob `c8f007f5a05975cc9ef9bfb6398a2768cdbbbb14`, enters Hibern8 first and exits it after clock restoration. This path therefore preserves the saved Hibern8 protocol state across PCS SW_RESET while the analog PHY is unavailable. The SM8250 configuration uses PCS reset and does not acquire the optional `ufsphy` reset-controller handle, so its generic assert/deassert calls do not assert CFG1; this does not establish retention across the separate CFG1 reset.

## Digital behavior

GCC derives `retain-regs[4]` from the existing UFS GDSCR bit 11 and publishes it before `power`, including reset and migration restoration. The board connects this output to the wrapper's `retain-regs` input. The GPIO has no independent GCC migration state, clock rate or forced-ready behavior. The older integration-only `power-retain`/`retention` wiring is not connected in parallel.

Retention requires the input, enabled HCE, a Hibern8 link, no active UIC command, idle request queues and deasserted host/device resets. On qualified collapse the wrapper keeps the HCI configuration, saved PHY configuration and protocol state. It cancels readiness/completion timers, withdraws PHY symbol clocks and suppresses the external IRQ while the domain is off. Actual register access remains power/clock gated. Power restoration does not reapply a firmware initial state: the saved PHY configuration must still satisfy its real clock and control conditions, followed by the finite readiness interval.

A Hibern8 exit admitted during that genuine PHY wake interval waits for its already pending readiness event. Missing calibration, a stopped required clock or asserted reset does not gain a ready indication or successful exit. Clearing retention while collapsed discards the saved state. Collapse without retention, while active, or during an outstanding command performs the existing cold reset. HCE disable, GCC BCR and device reset remain destructive. PCS SW_RESET removes PHY readiness and symbol clocks; an already quiescent Hibern8 protocol context survives it, while an active link is discarded. The separate CFG1 PHY reset discards the established link without clearing the separate host-controller configuration.

The optional `qcom-sm8250-ufs/gdsc-retention` subsection carries exactly one byte, `1`, whenever GDSCR bit 11 is selected, including powered and pending-command states. The version-1 main body is unchanged. This serializes the actual register-retention request, not a synthetic retained-phase flag. Post-load compares it with the independently restored GCC GPIO; an actually collapsed enabled controller must additionally satisfy the HCE, Hibern8, reset, queue and timer invariants. Missing, duplicate, zero, non-Boolean or contradictory selections are rejected before resume. Restoring a stream never applies a new reset or handoff policy to saved state. The former integration-only five-byte `idle-retention` format is not accepted as an alias.

## Exact diagnostic apertures

| Block | Offset | Byte length |
|---|---:|---:|
| QSERDES COM | `0x000` | `0x1c0` |
| PCS | `0xc00` | `0x200` |
| RX0 | `0x600` | `0x200` |
| RX1 | `0xa00` | `0x200` |
| TX0 | `0x400` | `0x16c` |
| TX1 | `0x800` | `0x16c` |

Aligned 32-bit reads of existing calibration/control leaves return their actual modeled values, including dynamic PCS_READY. Other words within these source-declared dump ranges return explicitly logged inactive diagnostic zero. They do not become writable calibration leaves, provide analog measurements, or satisfy any readiness predicate. Unknown words outside the six ranges and unsupported access sizes remain rejected; normal PHY power/clock access checks still apply.

## Current acceptance

The integrated suite uses the canonical `retain-regs` GPIO and one-byte
`gdsc-retention` wire. It verifies both retained-off and powered pending-exit
streams, then rejects missing, duplicate, zero, non-Boolean and independently
contradictory requests. The cold injection control leaves the actual GCC
retention request clear. A powered HCE-disabled controller may legitimately
select retention; that alone does not claim that a collapse retained a link.

The finite-failure clock control stops actual PHY AUX, which cancels the PCS
readiness event. The separate embedded-profile suite checks HS reference loss.
Internal PCS/PWM readiness no longer depends on the external qref gate.

The integrated production tree `f49c88f914bcf96533a359f8e843a8fcbecb1012`
passed **90/90 current checks**, three actual migration receipts and all five
malformed-stream rejections on verified CI binary SHA-256
`db898f9bd12cc49e1767c5bb28871f9b2103630f7acdcc42e38f2a95dd6741d7`.
The first attempt stopped at check 63 because an overlooked old assertion
expected no subsection in a powered PCS-reset state whose GDSCR[11] was set.
The one-byte canonical request was correctly present. The test now checks the
actual request, powered phase and exact one-byte payload; C and binary bytes
were not changed, no check was removed, and the failed receipt was preserved.
See [the integration receipt](../evidence/ufs-mainline-integration-20261130.json)
for both test identities, every accepted check and raw-result hashes. The
archived counts below describe historical binaries and remain unchanged.

## Historical runtime validation

The frozen full09 negative control passed 10 checks and distinguishes a successful clock/analog-power-only Hibern8 cycle from the same sequence with GDSCR `0x801` collapse: the latter loses HCE, HCS, list configuration and PHY programming in the previous implementation. The first full10 implementation passed 65 dedicated checks, including two actual migrations and five malformed-stream rejections, but subsequently failed all five Linux v6.12.114 gates during idle ungating. Its incorrect PCS-reset handling discarded the Hibern8 state and returned DME_FAILURE on exit. That candidate, the initial component results, the Linux failures and a focused upstream-sequence negative control are preserved.

The corrected full11 binary has SHA-256 `40643f73aa50cfc5a20acfa2749b03c8d78c11055db517a3bafdebe565b69e03`, built normally from tree `eb27a37fcfb9e19cf008bf66de5f962445ad3adb`. The separately frozen test overlay `83fd02b39a6b68762b276e0bb6f36eb1a0b07f186c111c433be131c8637e07fe` passed **89/89 checks** in 29.208 seconds. This includes the complete upstream PCS power-off/on order, 158 source-table writes covering 116 PHY words, finite 10-us readiness, HCE/list/DME retention and real NOP DMA continuation. An actual stream captured in Hibern8 with PCS reset asserted restores and resumes correctly. The earlier retained-off and pending-exit streams, five malformed-stream rejections, genuine reset boundaries, and the six diagnostic ranges remain covered.

The same full11 binary also passed all **five real Linux v6.12.114 gates**: console/userspace, empty UFS, UFS through the SMMU, UFS/RPMh supplies, and UFS runtime PM. Their binary and script hashes remained unchanged. These Linux results are separate from the 89 controlled component checks. The component receipt SHA-256 is `95b448477ccde8a37970d4bf5611eeb9c26942aeedd38865feb90783d164d2d0`; the Linux controller and raw gate receipts are `731c8322eb54e89293b3079ed753ac779d983380d01f3b595df2e2f74641fa63` and `f995e2cd4b6c316884bac5285d32910f94c3cf90ed881e6c6c85f022102d58c7`.

See [the sanitized component runtime record](../evidence/ufs-idle-retention-runtime.json). QTest does not expose `MemTxResult` through its data-return protocol; strict-access checks use exact diagnostics and unchanged state. Active or staged cryptographic keys remain subject to the existing migration rejection policy. These controlled tests do not establish physical retention timing or Android userspace boot.
