# Lenovo UFS initialization and G4 adaptation reference

This note records the fixed downstream initialization contract used by the
SM8250 UFS digital reference. The additional implementation covers three
known RX capability attributes and the G4 adaptation configuration attribute.
The reference does not implement physical PHY calibration or OEM wrapped-key
services.

## Fixed primary sources

All downstream sources below use
[tem423/android_kernel_lenovo_tb371fc at 9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1](https://github.com/tem423/android_kernel_lenovo_tb371fc/tree/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1).

| File | Git blob SHA-1 |
|---|---|
| `drivers/scsi/ufs/ufs-qcom.c` | `8c4811ddcc76db944a976e71f500b9aac463da0e` |
| `drivers/scsi/ufs/ufs-qcom.h` | `aa1c824ee3687d7049277b8c0af0888e4357d7e4` |
| `drivers/scsi/ufs/ufshcd.c` | `e57ad7dee2cc369e6ef221bd7919f126566e4c57` |
| `drivers/scsi/ufs/unipro.h` | `62aa8fcaf2aaa2b7c29b13132425e1e628c3e17c` |
| `drivers/scsi/ufs/ufshci.h` | `66c6a760ef5eca5c8b53fa7ae62ba0fba8b222a1` |
| `drivers/scsi/ufs/ufshcd-crypto-qti.c` | `a552fd37136e2cf4bbaa171bf4f58d2b284fbd3d` |
| `drivers/phy/qualcomm/phy-qcom-ufs-qmp-v4.c` | `ed3b8b35aa6cd508b9bcd05ab5cef35d0bac62bf` |
| `drivers/phy/qualcomm/phy-qcom-ufs-qmp-v4.h` | `4d4fd5ce5c0c6936aebbe2b0239fa5efd9cf5a17` |
| `drivers/phy/qualcomm/phy-qcom-ufs.c` | `a15d37504b5a58871fa88e622596082f08bc61bb` |
| `drivers/soc/qcom/crypto-qti-common.c` | `51a4a9beb10c1c1e8e9ab7b8d0fe87cef098b49b` |

## Reachable initialization sequence

The following sequence follows `ufshcd_init()`, `ufshcd_hba_execute_hce()`,
`ufs_qcom_hce_enable_notify()` and `ufshcd_probe_hba()` for the major-4
reference controller. Offsets are relative to the named device bank.

| Phase | Downstream accesses and ordering | Model boundary |
|---|---|---|
| PHY power | RX interface controls `0x734/0xb34` and power `0xc04` precede reference/auxiliary clock enables | These specific controls permit the documented preclock access; readiness still needs its clocks |
| Crypto discovery | CAP.CS, CCAP and capability array, then ICE version/fuse policy | Existing explicit ICE reference profile; raw SCM programming remains separately opt-in |
| PRE HCE | GCC memory/peripheral retention flags, HCI CFG1 PHY reset bit, 1 ms delay | Retention flags belong to GCC; the wrapper implements the reset control |
| PHY programming | PHY software reset `0xc08=1`, selected tables, `0xc08=0`; clear HCI PHY reset; delay; START `0xc00`; poll PCS `0xd80` | Digital register coverage and readiness conditions; no analog calibration assertion |
| Before HCE store | ICE advanced control OR `0x0d807100`, bounded BIST polling, IRQ mask update, then HCE with CGE | ICE can run its reference self-test before HCE; transfer readiness additionally requires HCE/CGE |
| POST HCE | GET TX FSM `0x0041`, TX selector 0, expecting Hibern8 | Readiness-dependent existing TX observation |
| Link PRE | SYS1CLK `0xc0`, RX LineCfg `0xd48` bit 1, DME `0xd002/0x9007`, CFG2, `0xa00b/0x9004`, local LCC and `0x9000` | Existing bounded timer, gating, LineCfg and DME state |
| Link POST | Connected TX lanes, PHY TX-lane callback, AH8_CFG `0xfc` request bits | The v4 driver's TX-lane callback is deliberately empty; connected lanes and AH8 state are modeled |
| G4 negotiation | RX/TX gear and lanes, peer RX0 `0x009f`, local `0x15d3`, INITIAL ADAPT `0x15d4`, then PA_PWRMODE | The missing RX selector and adaptation attributes are supplied by this change |

The fixed `ufs_qcom_update_sec_cfg()` body returns immediately. It does not
establish a requirement for another secure-firmware service.

All five fixed QMP v4 programming tables were compared with the existing
model register list. Every table entry resolves to a mapped byte-wide PHY
register. The G4 Rate-A two-lane path has 121 writes to 121 distinct offsets.
The non-G4 Rate-B two-lane path has 120 writes to 119 distinct offsets.
Both paths cover every address marked required by the digital model.
This is an address/coverage comparison; it does not validate physical
calibration parameters or claim measured settling times.

## RX selectors and G4 configuration

`ufshci.h` defines TX selector as the lane index, and RX selector as
`PA_MAXDATALANES + lane`; `unipro.h` defines that base as 4. The reference
has two lanes.

| Attribute | Access | Valid selectors | Reference value/state |
|---|---|---|---|
| `0x008f` RX_MIN_ACTIVATETIME_CAPABILITY | GET / PEER GET | 4, 5 | Existing reference value 1 |
| `0x0092` RX_HIBERN8TIME_CAPABILITY | GET / PEER GET | 4, 5 | Existing reference value 1 |
| `0x009f` RX_HS_ADAPT_INITIAL_CAPABILITY | GET / PEER GET | 4, 5 | Reference capability `0x91` |
| `0x15d3` PA_PEERRXHSADAPTINITIAL | GET / SET and peer variants | 0 | Independent local and peer programmed values; unprogrammed state is zero |

The `0x91` value comes from `PA_PEERRXHSADAPTINITIAL_Default` in the pinned
`unipro.h`. The driver uses this software fallback if its peer capability
read fails. The virtual reference exposes the same explicit configuration
value; it is not a sampled silicon capability or a claim that analog
adaptation completed.

RX capability SET/PEER SET is rejected as read-only. Invalid RX selectors are
rejected before accessing state. TX selectors remain 0 and 1, and PA-layer
attributes remain selector 0. Unknown attributes continue to return a UIC
error.

The existing DME state contains attribute ID, selector, local/peer identity
and value. The new configuration uses that representation without changing
the migration wire format. The existing load validator checks writable
attributes and their selectors through the same lookup as UIC access.
The source uses a 32-bit UIC attribute value without defining a narrower
bit mask for this configuration. The reference therefore accepts the full
range 0 through UINT32_MAX for 0x15d3; 0x91 does not imply an 8-bit limit.
Controller reset clears programmed local and peer values; static reference
capabilities remain available. Peer access still requires a started link.

The major-1 PA_RXHSUNTERMCAP workaround and error-only RX FSM diagnostics are
outside this major-4 initialization change. They have not been converted
into generic successful attributes.

## Observed failure before the change

The unchanged `full03` candidate with SHA-256
`8b7e2fdfcbad3f27b8c473db2e73e3b2b5e42bdf3c5141998e7e05d64f1f5789`
was tested through real GCC/PHY setup and UIC command completion:

- Local and peer `0x009f` at RX0 selector 4 returned BAD_INDEX (5).
- Existing `0x008f` at RX0 and `0x0092` at RX1 also returned BAD_INDEX (5).
- SET and GET of `0x15d3` returned INVALID_ATTR (1).

All six failures were recorded before the model edit. The baseline result
SHA-256 is
`0c59bcd670092901aa603258b0e852bbf766985f690633f40185b269014eedc6`.

## Focused runtime test

`tb371fc/tests/test_ufs_g4_adaptation.py` checks the corrected selectors,
local/peer read-only permissions, strict negative selectors, the driver's
G4 programming sequence, independent local/peer values, actual migration
and DME/HCE reset. It uses synthetic media and the existing real GCC/PHY/UFS
fixture. The output includes candidate, test, helper and migration hashes.

```sh
python3 tb371fc/tests/test_ufs_g4_adaptation.py --qemu /path/to/qemu-system-aarch64 --out /path/to/new-output
```

## Recorded result on full04

The frozen full04 candidate completed all 121 checks and 114 explicitly
recorded UIC commands in 2.739 seconds. The source and receiver both reported
completed migration. Local adaptation 0x91 and peer adaptation 0x123400a5
remained distinct; the reference capability and G4 mode survived migration.
DME_RESET and HCE disable/enable cleared both programmed values, and peer
access required a new link. The full 32-bit value 0xffffffff round-tripped
without truncation. Invalid selectors, read-only SETs and unknown attributes
remained rejected.

Candidate SHA-256:
`47e43bb92b40d11f55cf55c4d40bbc6f633cc55c00029241b6b20245c6e1be88`

Wrapper SHA-256:
`8b7fef28b52d467080264438c19a0d87a5d1bb3e52f6cc1bf06c50a57d7723a2`

Test SHA-256:
`cef3633fab23de9a8bd9f126cbea4971d7f30140b5e6eb1fa3de20d69e249bfb`

Runtime result SHA-256:
`4793243d004644d81cc00ceec6987fcb44adcad0ec68f98ef8869e7d30a29bbe`

The controller verified that the binary, wrapper and test were unchanged
across this run. These are digital reference and synthetic-media results;
this test does not establish native Android progress or physical G4 PHY
calibration.
