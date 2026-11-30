# UFS configuration descriptor reads

The generic UFS device now answers READ DESCRIPTOR IDN 1 from its actual
device, geometry, and logical-unit state. This fills the missing standard
query reported by the unchanged captured kernel in the full06 boot. It is
not a captured physical-device descriptor and does not provision or alter
the backing media.

## Wire contract

The existing device descriptor advertises a 22-byte configuration header
and 26-byte unit configuration records. The returned descriptor is therefore
230 bytes (0xe6), with eight unit records. Indices 0, 1, 2, and 3 describe
LUs 0–7, 8–15, 16–23, and 24–31 respectively. Index zero carries the device
configuration fields; bytes 3–21 of later headers are reserved and remain
zero. Missing logical units have zeroed, disabled configuration records.
No well-known logical unit is inserted into the ordinary-LU array.

The response copies already modeled boot, protection, memory, power,
priority, provisioning, context, and WriteBooster configuration. Shared
WriteBooster allocation comes from the device descriptor; per-LU values
come from the unit descriptor. RPMB region and HPB fields stay zero because
those facilities are not provisioned by this model.

Allocation counts are derived from logical capacity and the geometry's
allocation unit size. A partially used allocation unit counts as one whole
unit; this is an explicit virtual-device allocation policy, not a physical
flash measurement. Unit descriptor and SCSI capacity remain unchanged.
An allocation count larger than the 32-bit wire field fails the query
instead of wrapping.

The ordinary query transport handles requested response length and DMA.
Invalid indices and selectors return query errors with transport OCS
success. WRITE DESCRIPTOR retains the existing NOT_WRITEABLE response;
there is no repartitioning, persistent provisioning, or write-sequence
state. Accordingly bConfDescContinue is zero. The descriptor is derived
on demand and adds no mutable state or migration subsection.

## Primary references

- Microsoft Windows driver UFS 3.1 configuration and unit-configuration
  documentation, pinned at
  [7515063cea4c9e98db6a92986c5b4ddb0463fd16](https://github.com/MicrosoftDocs/windows-driver-docs-ddi/tree/7515063cea4c9e98db6a92986c5b4ddb0463fd16/wdk-ddi-src/content/ufs):
  configuration blob c887ab4b20554bcd1e8ca09fdc67d82222e224bd,
  unit-configuration blob 62ee096349c51878b0b5a2bad20c557d77e3402a.
- SanDisk/Western Digital
  [ufs-utils ufs_cmds.c](https://github.com/SanDisk-Open-Source/ufs-utils/blob/fc0fcc26edd955522c16ba5f61e49498330d8955/ufs_cmds.c),
  blob 93254f77b9204a50d0fd0e644c3c6263e30fe0e7, corroborates field offsets.
- Google's Fuchsia
  [ufsutil/query.cc](https://fuchsia.googlesource.com/fuchsia/+/693b0c8c6bb67c3bd695207fc6214537689a18bb/src/devices/block/bin/ufsutil/query.cc)
  explicitly maps the four descriptor indices to the four eight-LU ranges
  and marks later header bytes reserved. File SHA-256:
  125870e9822d5592079a62312eaf5a9c9f7e45f7cd12daa83b844f457a2d4465.
- The pinned TB371FC downstream
  [ufshcd.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/scsi/ufs/ufshcd.c)
  queries the configuration descriptor size during initialization; the
  previous INVALID_IDN reply forced its fallback path.

## Verification

The accompanying QTest uses real UTRD/UPIU DMA through SMMUv2, configured
sparse virtual disks, and the ordinary PHY/UIC setup. It checks all four
indices, disabled LUs, byte order, partial allocation units, request-length
clamping, error replies, write rejection without media changes, reset,
and a real quiescent migration. Runtime receipts are recorded only after
the candidate has actually executed the fixture.

## Recorded full07 result

The integrated full07 binary `cfa34bf0ba7a90ef39cfc09688fea3dbb704b5beca51ba88926bc30c1d4276b5`, built from tree
`b207a63dc1d707eaffa8a6a64e7bf304bd10d37f`, passed all **84 checks** on
2026-11-29. The test and binary stayed unchanged. This includes a real
quiescent save/load and post-migration SCSI capacity query. See
[`ufs-configuration-runtime.json`](../evidence/ufs-configuration-runtime.json)
for every check and input hash.

The unchanged captured-device boot on the same candidate enumerated all six
ordinary LUNs after a G4, two-lane transition. Its earlier configuration-query
error was absent. That separate boot stopped at the GENI wrapper version read
`0x008c0004`; Android userspace was not observed.
