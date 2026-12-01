# USB SS PHY TX tuning and diagnostic reads

The fixed Lenovo Kona binding names nine byte-wide TX tuning registers: DRV_LVL, PRE_EMPH and EMP_POST1_LVL for combo lane A, combo lane B and the secondary UNI lane. Their exact names, offsets, source lines and pinned source hash are in [usb-ssphy-tuning-registers.json](usb-ssphy-tuning-registers.json).

The existing captured kernel differs from the public mirror: its msm_ssphy_qmp_init applies optional TX settings and reads these three values per lane before starting PCS. The first native read at secondary offset 0x214 is TX_DRV_LVL, not PHY readiness. The captured Image hash and bounded semantic observation are recorded without distributing the private image or logs.

All nine registers store the six-bit digital tuning values used by the captured driver, support readback and migrate in the existing SS register array. Values from 0 to 0x3f are accepted; setting bit 6 or any higher bit is rejected without changing the previous value. The reference reset value is zero; no physical reset or analog eye-quality measurement is asserted. Unspecified addresses remain rejected. The captured primary-lane AND 0x3f instructions and the existing secondary-lane constraint are recorded in [usb-production-tuning.md](usb-production-tuning.md); the register binding still describes byte-wide PHY words. The PCS status addresses remain primary 0x1c14 and secondary 0x814. Tuning values do not provide a missing PLL recipe, clock, reset release, cable, endpoint or ready result.

The existing USB suite covers both controllers, both combo lanes, independent readback, wide-write atomic rejection, reset clearing, zero PIPE without a valid recipe, and preservation of all nine nonzero values across an actual file migration. Existing recipe, timer, shared reference gate, DMA, PMIC and profile rejection checks remain enabled. Runtime results belong to the subsequent frozen candidate, not this source edit.

## Historical upstream full06 regression

The frozen full06 binary SHA256 `f9c07e78d9f8a953df870ec0c04eda1c1ecd88a1c608773935ae734da8744ee4` passed all 40 USB/PMIC groups, including the complete nine-register readback/reset/file-migration checks. The same candidate passed 19 GCC groups, five GCC migration groups, 26 ICE checks and 58 actual TCG SCM checks (148 total). Binary and test hashes stayed unchanged. See [the runtime receipt](../evidence/gcc-usb-full06-runtime.json). This result does not claim original-kernel or Android boot success.

This inherited full06 receipt predates the merged userspace candidate and its
six-bit rejection contract. It does not qualify the newly built executable.
The integrated ordinary suite retains 46 groups, and the separate DWC3 debug
suite retains 48; their new runtime receipts must bind the new binary.
