# UFS SMMUv2 firmware handoff reference

The board property `ufs-smmu-handoff=on` supplies an explicit initial SMMUv2
state for downstream UFS. It defaults off. It is independent of the UFS
reference-clock handoff and of the raw-key SCM reference.

## Evidence and inference

The [sanitized failed-boot diagnosis](../evidence/ufs-smmu-handoff-diagnosis.json) binds these observations to the exact full05 binary and retained trace/log hashes.

The fixed Lenovo kernel source is
[tem423/android_kernel_lenovo_tb371fc, 9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1](https://github.com/tem423/android_kernel_lenovo_tb371fc/tree/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1).
Its [kona.dtsi](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/arch/arm64/boot/dts/vendor/qcom/kona.dtsi)
does not attach an `iommus` property to the UFS host. The unchanged captured
full DT has the same absence. This differs from the mainline explicit UFS
stream attachment.

The fixed [arm-smmu.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/iommu/arm-smmu.c)
(blob `469649eb78e7592a0fb5989ee21b2b0fb34b2fb3`) implements
`arm_smmu_handoff_cbs()`: it preserves valid TRANS stream matches and
reserves the associated context banks. The device reset writes those matches
back. A context without a kernel domain is disabled by clearing SCTLR; its
CBAR/CBA2R configuration remains.

Read-only full05 diagnostics observed CR0 `0x1d36` with unmatched-stream
faults enabled, no valid SMR for UFS SID `0xe0`, and GFSYNR1 `0xe0`.
The UFS controller received the slot-31 doorbell, but its first UTRD DMA read
failed before any NOP response could be executed. The physical descriptor
address was within captured RAM. This diagnosis does not establish what
register values the physical bootloader used.

The model therefore offers a **reference firmware initial state**, inferred
from those contracts. SMR127 and CB95 are chosen reference slots, not captured
hardware values. This option must not be described as silicon reset state or
as physical firmware attestation.

## Exact initial state

| Register | Value | Meaning |
| --- | ---: | --- |
| SMR127 | `0x840000e0` | Valid SID `0xe0`, mask `0x400` |
| S2CR127 | `95` | TRANS through CB95 |
| CBAR95 | `0x10000` | Stage-1 translation, stage-2 bypass |
| CBA2R95 | `1` | AArch64 context |
| SCTLR95 | `0` | Stage 1 disabled; architectural identity bypass |

Normal CR0 reset behavior is unchanged. When downstream Linux enables
unmatched-stream faults, only the declared stream still matches. UFS remains
connected to its SMMU DMA address space. Existing SMMUv500/TBU admission,
stream matching and context-bank behavior remain authoritative.

Software may remove the stream, select FAULT, replace it with a real translated
domain, or change any other permitted register. No access path overrides a
guest register write. A whole-machine reset reapplies the selected initial
state. Migration restores the sender's current guest register state instead
of reapplying the initial seed.

## Generic SMMUv2 properties and migration

The generic device accepts `boot-stream-id`, `boot-stream-mask`,
`boot-stream-index` and `boot-context-bank`. SID `UINT32_MAX` disables
the feature by default, requiring zero for the other three fields. Enabled
configurations validate the 15-bit stream namespace, canonical SID/mask,
implemented SMR count and context-bank count before realization.

The existing version-3 VMState register layout is retained. An on-only
`arm-smmuv2/boot-stream-handoff` subsection binds all four immutable
profile values. Missing/off incoming subsections initialize an explicit
disabled profile. Loading either direction across a profile mismatch fails
with `arm-smmuv2: boot-stream-handoff profile mismatch` before resume.
This also preserves old default-off streams.

## Executable coverage

`tests/test_ufs_smmu_handoff.py` uses actual QTest registers, synthetic
storage and real file migration. It exercises:

- Default-off denial with the actual UFS slot-31 NOP DMA request.
- The exact initial mapping and the downstream preserve/reset sequence.
- Slot-31 NOP completion, real SCSI read/write and host backing-file content.
- Continued faults for an unrelated stream.
- Guest replacement by nonidentity page-table translation, including both
  `0xe0` and `0x4e0` through existing QTest-only DMA aliases.
- Restored translated I/O after actual migration, guest mapping removal,
  whole-machine reset, and both migration-profile rejection directions.
- Invalid generic handoff geometry rejected during real QEMU realization.

These checks do not establish Android userspace, active-I/O migration,
physical SMMU firmware state, or physical device behavior. Runtime results are
reported only after the fixture has executed against an identified binary.

## Executed full06 verification

[The sanitized runtime receipt](../evidence/ufs-smmu-handoff-runtime.json)
binds 59 passing checks to the frozen full06 binary. It includes real disk
I/O, guest stream replacement, a completed migration, both profile mismatch
directions, and four corrupted handoff fields. The prior clock-step fixture
error and test-only correction are retained explicitly.
