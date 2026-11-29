# Production USB TX tuning controls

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

## Primary combo PHY lanes

The same production Image reaches the primary combo PHY once the USB primary
GDSCR retain request is accepted. The coherent04 original-kernel observation
records `msm_ssphy_qmp_init+0x4a0` reading primary offset `0x1308`, with the
faulting instruction `0xb9400104`, `x9=0x1308` and `x3=0x3f`. The pinned Kona
header identifies the complete two-lane software tuning group:

| Combo PHY offset | Pinned binding suffix | Software field |
| --- | --- | --- |
| `0x1214` | `USB3_DP_QSERDES_TXA_TX_DRV_LVL` | Bits 5:0 |
| `0x1308` | `USB3_DP_QSERDES_TXA_PRE_EMPH` | Bits 5:0 |
| `0x120c` | `USB3_DP_QSERDES_TXA_TX_EMP_POST1_LVL` | Bits 5:0 |
| `0x1614` | `USB3_DP_QSERDES_TXB_TX_DRV_LVL` | Bits 5:0 |
| `0x1708` | `USB3_DP_QSERDES_TXB_PRE_EMPH` | Bits 5:0 |
| `0x160c` | `USB3_DP_QSERDES_TXB_TX_EMP_POST1_LVL` | Bits 5:0 |

The fixed extracted function contains actual `AND #0x3f` instructions for both
lanes: at virtual addresses `0xffffff8008a1620c` and `0xffffff8008a16228`
(drive level), `0xffffff8008a16264` and `0xffffff8008a16280` (pre-emphasis),
and `0xffffff8008a162bc` and `0xffffff8008a162d8` (post-emphasis). The
primary diagnostic loads span `0xffffff8008a16310` through
`0xffffff8008a16388`. These instructions, rather than a sampled register
value at the fault, establish the implemented software-field width.

Both lanes use the same declared digital reference reset value of zero and
the same finite six-bit software-field contract as the secondary UNI PHY.
The two pre-emphasis words are newly accessible; the four previously retained
drive/post-emphasis words now apply the observed six-bit restriction on writes
and incoming state. Existing valid six-bit settings preserve their wire layout.
The fixed PLL calibration table, status derivation, clock requirements and
reset behavior are unchanged. A tuning read or write cannot supply a missing
PLL recipe, assert pipe readiness, connect a device or complete a transfer.

The ordinary primary-lane test exercises all six words, distinct settings,
high-bit rejection without mutation, unsupported neighboring words, actual
PLL readiness, auxiliary-clock loss and PHY reset. The existing normal
save/load round trip also checks all six primary settings. These checks are
component qualification; original-kernel and userspace results retain their
own binary identities and must be reported separately.
