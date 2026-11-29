# Production USB UNI TX tuning controls

The captured 4.19.157 production kernel reads three secondary PHY words before
starting PCS. This is an extra tuning/debug path absent from the currently
pinned public Lenovo `phy-msm-ssusb-qmp.c`; the driver and DT still use PCS
status offset `0x814`.

| UNI PHY offset | Production diagnostic name | Implemented software field |
| --- | --- | --- |
| `0x214` | `tx_drv_lvl` | Bits 5:0 |
| `0x308` | `tx_pre_emph` | Bits 5:0 |
| `0x20c` | `tx_emp_post1_lvl` | Bits 5:0 |

These addresses match the pinned Lenovo Kona PHY binding constants
`USB3_UNI_QSERDES_TX_TX_DRV_LVL`, `USB3_UNI_QSERDES_TX_PRE_EMPH`, and
`USB3_UNI_QSERDES_TX_TX_EMP_POST1_LVL`:

https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/include/dt-bindings/phy/qcom,kona-qmp-usb3.h
The same offsets are also published in:
https://android.googlesource.com/kernel/msm/+/25b966145358d9b9238860b4c4fe6e029514294a/include/dt-bindings/phy/qcom,kona-qmp-usb3.h

The fixed header SHA-256 is
`e5728312490a0800ddcd1ecc8e31eb563d3a406cacbad3be014c25b6569292cc`.
Its source commit is `9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1`,
blob `9ae25ec821333a170b2a3dc0d89206b10529c33c`.

The production Image SHA-256 is
`ef9e7b5cdb9ef3c66977a04d6b6e21cf83e83f2f45476390c861827d1bb1cf0f`.
`msm_ssphy_qmp_init` starts at virtual address `0xffffff8008a15e90`,
Image offset `0x995e90`, length `0x608`. The extracted function SHA-256 is
`f875429e937e7ff10bed4421792470bf94bd46eb00eb78cabf8283af4048076c`.
The actual faulting instruction at function offset `0x504` is `0xb9400103`.
Its preceding instruction adds `0x214` to the secondary PHY base; subsequent
loads use `0x308` and `0x20c`. The matching format string is at virtual address
`0xffffff8009b80da1`. Earlier optional writes to these words mask values with
`0x3f`. This is evidence of the software interface, not a complete register
datasheet or analog characterization.

The opt-in USB reference model now stores and reads back those three fields.
Their declared reference reset value is zero; no physical silicon reset value
has been established. Writes outside the observed six-bit field fail without
altering the previous setting. The fields migrate with the existing SS PHY
state, and incoming states with unsupported bits are rejected.

Reading or writing tuning does not create PHY lock, a device connection, an
interrupt, or a transfer completion. Existing reference PLL calibration,
clock, reset, power, and virtual-time requirements still determine PCS and
pipe readiness. Analog amplitude, pre-emphasis, and signal quality are not
simulated. Unknown neighboring registers remain unsupported.

The real QEMU test covers the production read order, independent stored
values, every rejected high-bit write, absence of readiness before the PLL
recipe, loss of readiness after the auxiliary clock is removed, hardware
reset clearing, normal migration, and rejection of malformed migration
streams carrying bit 6 in each newly modeled field.
