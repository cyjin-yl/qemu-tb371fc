<!-- SPDX-License-Identifier: GPL-2.0-or-later -->

# UFS inline encryption and the SM8250 ICE reference

The opt-in model performs AES-256-XTS on the actual UFS transfer path. Encrypted
requests select an active key slot and a 64-bit data-unit number (DUN): writes
put ciphertext on the backend, and reads return decrypted data through the same
translated DMA path. Ordinary requests retain ordinary block I/O behavior.

This is a virtual digital reference. ICE version, fuse state and self-test
timing are explicit model choices. OEM wrapped-key envelopes, TEE secrets,
RPMB, secure-world isolation and physical analog behavior are outside its scope.

## Sources and reused work

The core implementation is adapted from Christian Hergert's GPL-2.0-or-later
[QEMU UFS work](https://github.com/chergert/qemu/compare/0f58166adf713b2b56bab39c6a822e6359ceb66e...3c43452d1475250a6b9b4c2c6520cdfdf8bc4835).
This six-commit range supplies scatter/gather, bounded transfer, XTS,
key-slot logic and unit/QTest coverage. Copyright notices are retained.
The later test-only wrapped-key mailbox was not imported.

The port preserves this repository's PCI/sysbus split, per-controller DMA
address space, PRDT bounds, reset/cancellation behavior and request ownership.
It consistently uses the existing sreq pointer. Reset cancels pending work,
releases crypto snapshots and prevents late completion through destroyed
queues. Normal rekey/eviction preserves an already accepted request's private
snapshot.

Two later source-supported fixes are included:

- [de6a267](https://github.com/chergert/qemu/commit/de6a26754e2f1d3104a52fcecf8ded1ea2557125):
  Query failures use the response UPIU with successful transport completion;
  an unconfigured standard LU has a disabled unit descriptor.
- [b837b7a](https://github.com/chergert/qemu/commit/b837b7af0e9d2e0c908ecc6164c7b5c0040fa638):
  successful device initialization clears SCSI power-on unit attention.

The original Android contract is pinned to
[tem423/android_kernel_lenovo_tb371fc@9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1](https://github.com/tem423/android_kernel_lenovo_tb371fc/tree/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1):
the ufs-qcom driver/header, QMP v4 PHY driver/header and QTI common/TZ crypto
drivers. The generated PHY register contract uses
[Linux v6.12.114](https://github.com/gregkh/linux/tree/v6.12.114/drivers/phy/qualcomm).

## Selecting the model

Both machine options default to off:

| Machine option | Effect |
| --- | --- |
| ufs-crypto-reference=on | Real UFS XTS engine, ICE MMIO reference and bounded SCM discovery. |
| ufs-scm-raw-key-reference=on | Additionally enable the explicitly raw-only QTI program/evict service. Requires the crypto option. |

The default profile retains its prior unsupported ICE probe and rejects
encrypted UTRDs before fetching their command or PRDT buffers.

Original Android observation uses ufs-crypto-reference=on with the raw-only
SCM option off. The QTI wire ABI has no reliable wrapped/raw key tag: a length
of 64 cannot identify an OEM envelope as a raw XTS key. The optional raw
service is for controlled software with known key material, as in the TCG test.

Generic PCI/sysbus transports expose a crypto property and retain 32 slots at
0x2000. The Qualcomm wrapper uses 16 slots at 0x1000..0x17ff to avoid its
vendor registers at 0x271c and 0x284c. CCAP is derived from actual controller
geometry, which survives reset.

The project build script and CI configure --enable-gcrypt. Realization checks
AES-256-XTS support and fails explicitly if no suitable backend is available.

## Engine and DMA behavior

The engine supports 512-byte and 4096-byte data units and 64-bit DUNs. Each
request snapshots a validated slot. A bounded 128-KiB bounce buffer handles
PRDT/SCSI boundaries; command, response and PRDT descriptors are not encrypted.

Key configuration separates staging from active state. Activation validates
algorithm, key length, data-unit size and reserved fields. Modifying staged
key words deactivates the previous configuration. Eviction and reset wipe key
material. Key-register reads return zero.

A crypto transport error returns a defined OCS failure, does not fabricate a
device response, and does not transfer plaintext or mutate the backend.
Nonidentity SMMU tests exercise command, response and data DMA.

## ICE registers, clocks and reset

The ICE window is 0x1d90000..0x1d97fff. It accepts documented, aligned 32-bit
accesses and rejects unknown words and reserved control bits.

| Offset | Reference behavior |
| --- | --- |
| 0x008 | Immutable virtual ICE 3.2 identity, 0x03020000. |
| 0x010 | No disabling fuse in the selected virtual engine. |
| 0x040 | Zero; no external non-secure ICE error source is modeled. |
| 0x044 | Interrupt mask: permitted bits 0x44, reset 0x44. |
| 0x070 | BIST: 0xf0000000 pending, zero passed, one failed. |
| 0x1000 | Advanced control: permitted mask 0x0d807100. |

BIST requires host power/clocks, gcc_ufs_phy_ice_core_clk and the complete
advanced-control mask. A finite 50-us virtual delay ends with an actual
AES-XTS known-answer encryption and decryption test.

New encrypted requests require HCE.HCE, HCE.CGE and an operational ICE engine.
Gating the ICE clock prevents admission while retaining slots and a completed
self-test. Removing required advanced-control bits returns BIST to pending.
Cold or non-retained power loss and block reset clear keys and ICE controls;
[qualified idle retention](ufs-idle-retention.md) preserves them while blocking
new encrypted-I/O admission.

The board connects core_clk_ice to GCC clock 164 in the model's mainline
binding; the original vendor binding uses a different numeric index.
Generated DTs receive the ICE resource and clock only for the selected profile.
The captured original full DT is not rewritten to enable crypto.

## Bounded QTI SCM service

An optional smccc-provider QOM interface is attached to board CPUs.
ARM PSCI invokes it only for otherwise unhandled SMC calls through the SMC
conduit. Existing PSCI cases and unrelated function IDs keep prior handling.

| Function IDs | Contract |
| --- | --- |
| 0xc2000601, 0x82000601, 0x42000601, 0x02000601 | INFO availability, argument info 1; status in x0/r0 and availability in x1/r1. |
| 0x42001005, 0x02001005 | Raw-only key program, argument info 0x86, six logical arguments. |
| 0x42001006, 0x02001006 | Raw-only eviction, argument info 2. |

Only exact implemented IDs are advertised; atomic ES variants remain unavailable.
INFO works without the ICE clock. Program/evict availability additionally
requires the raw-only option.

Programming takes slot, physical key address, length 64, cipher 3, data-unit
mask 1 or 8, and storage type 10. Arguments four through six are read from the
extra-argument buffer as three little-endian u64 values for SMC64 or u32 values
for SMC32. The model reverses the pinned driver's per-u32 big-endian key
conversion before programming the raw slot.

Reads are bounded to physical RAM with overflow and memory-section checks.
They do not use the UFS IOMMU address space or permit an MMIO key buffer.
QTI errors are returned in x0: unsupported -1, invalid -2 and engine-busy -12.
Temporary key and extra-argument buffers are wiped.

## Vendor link-startup controls

The original driver's pre-link clock-gating sequence requires retained MIBs
PA_VS_CLK_CFG_REG (0x9004, mask 0x1ff) and DL_VS_CLK_CFG (0xa00b, mask 0x3ff).
Live writes and migration use the same reserved-bit validator.

QMP v4 UFS_PHY_LINECFG_DISABLE is at PHY offset 0xd48, with RX LineCfg disable
at bit 1. It is an optional operational control, not a calibration requirement.
The generator and receipt include it. Comparing all five original
G4/non-G4/rate-B calibration tables found no missing model offset; both paths
cover every required model register. These controls supply no analog results.

## Checkpoints

The existing quiescent legacy-UFS contract remains in force. Active keys or any
nonzero staged slot bytes reject saving, and a target with slot state rejects
loading. Keys are never serialized by this device. The caller must evict active
keys and clear remaining staged configuration.

The default-off v1 register layout retains its original wire size and
configuration digest. Enabled profiles bind slot count, configuration base
and raw-service selection, and require an ICE subsection. That subsection
preserves controls, BIST, clock and timer state and validates consistency before
restoring encrypted-I/O admission.

This does not migrate active SCSI requests, MCQ queues, external media contents
or secure-world state.

## Executable checks

- tests/unit/test-ufs-crypto: independent XTS known answers, fragmented
  transforms, raw-slot helpers and staged-key detection.
- tests/unit/test-ufs-sg: descriptor, range and transfer coverage.
- tests/qtest/ufs-test.c: generic legacy/MCQ UFS and crypto behavior; the
  compatible suite is selected by run_ufs_pci_compat.py.
- test_ufs_crypto.py: default-off rejection and backend preservation.
- test_ufs_ice_reference.py: translated encrypted writes/reads, known ciphertext,
  high DUN, clocks, CGE, reset, active/staged-key rejection and empty-key ICE
  checkpoints.
- test_ufs_scm_reference.py: actual AArch64 SMC execution, discovery, opt-in,
  argument decoding and known ciphertext.
- test_ufs_sm8250.py: ordinary UFS DMA and additional vendor clock/LineCfg
  controls, including invalid values.

The Python board tests reside in tb371fc/tests. Runtime receipts record the
binary/source identities and checks actually executed. Component test success
and an original Android boot are separate observations.

### Native ICE probe source

The fixed original driver first reads the UFS crypto capabilities and then calls
[crypto_qti_init_crypto](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/scsi/ufs/ufshcd-crypto-qti.c).
Its [common ICE implementation](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/soc/qcom/crypto-qti-common.c)
checks the version and fuse, then uses advanced-control and finite BIST polling
when enabling the engine. Probe success therefore does not imply that an OEM
wrapped key has been accepted.

The separate generic ARM virt PCI candidate passed all 41 actual compatibility
cases, including legacy and MCQ encrypted transfers, fragmented PRDTs, backend
errors, concurrent requests, in-flight rekeying, resource bounds, and malformed
inputs. See ../evidence/ufs-pci-crypto-runtime.json for the candidate, harness,
runner, receipt hashes and individual results. These results are distinct from
the native full01 ICE and SCM observations.
