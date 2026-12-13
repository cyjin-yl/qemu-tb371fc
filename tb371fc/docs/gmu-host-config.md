# GMU host FAL and AHB range configuration

This change accepts two configurations used by fixed public Linux A6xx drivers
without treating either driver's literal as the only hardware-valid range.
It adds the missing FALNEXT register to the existing shared configuration path,
and retains the complete RANGE0 word while the existing fence control is ALLOW.

The production change is confined to `hw/arm/tb371fc-gmu.c`. It does not start
the Cortex-M3, load firmware, implement an AHB filter, acknowledge a firmware
request, or make a Linux native GPU initialization succeed. The tests below are
owned software inputs. They have no OEM firmware argument.

## Fixed source evidence

The source base is QEMU commit
`598615e60d4d4a966ddc8a6b73cfe5132c50215f`, tree
`a702ad037665c4677825aec9000d40134a2da323`.
The primary Linux source is
`gregkh/linux@85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e`.
The independent downstream source is
`MiCode/Xiaomi_Kernel_OpenSource@2fdca387269615872d4ff798e8da7d33345c1338`
(`alioth-r-oss`), not a claimed complete TB371FC firmware or kernel release.

| Fixed source | Bytes | SHA256 |
| --- | ---: | --- |
| Linux `drivers/gpu/drm/msm/adreno/a6xx_gmu.c` | 49621 | `31eae281c92bdd6cfcbacfcb396189f4571d6956567e8670ce983ada58fcfa2b` |
| Linux `drivers/gpu/drm/msm/registers/adreno/a6xx_gmu.xml` | 11830 | `462b896035f35fd689c2d7b95c18d7c78b669fd21c7055e7c32cbd8cedc700c1` |
| MiCode `drivers/gpu/msm/adreno_a6xx_gmu.c` | 51458 | `334246f3444dffd54fbf3bf4a81b36b6b3011a4f56ac011cb7af6d1adca89cac` |
| Parent QEMU `hw/arm/tb371fc-gmu.c` | 37879 | `15c8c916a26b3c20798f32c360b34d560a103102857944f8d612746041cf1a41` |
| Unchanged QEMU `hw/arm/tb371fc-gmu-harness.c` | 25111 | `1b39a26af4a9222d42fbc1d1f8625a65afd076f34195099770f74be5008a4746` |

At fixed Linux `a6xx_gmu.c` lines 801-805, the A650 family writes one to
[FALNEXT and FAL](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/gpu/drm/msm/adreno/a6xx_gmu.c#L801-L805).
FALNEXT is at XML offset `0x50f1`; FAL is `0x50f0`
([XML lines 115-116](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/gpu/drm/msm/registers/adreno/a6xx_gmu.xml#L115-L116)).
The model already accepted FAL through `gmu_shared_register()`, but rejected
FALNEXT. Both now use the same bounded, aligned, 32-bit shared storage.
No new bit-specific behavior is inferred from the name "FAL10 veto".

Linux [lines 835-846](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/gpu/drm/msm/adreno/a6xx_gmu.c#L835-L846)
construct the non-A7xx RANGE0 value as:

```text
bit 31 | (0x0a in bits 30:18) | (0x0a0 in bits 17:0) = 0x802800a0
```

The MiCode source
[defines a different word at line 1021](https://github.com/MiCode/Xiaomi_Kernel_OpenSource/blob/2fdca387269615872d4ff798e8da7d33345c1338/drivers/gpu/msm/adreno_a6xx_gmu.c#L1020-L1021)
and [writes it at lines 1100-1101](https://github.com/MiCode/Xiaomi_Kernel_OpenSource/blob/2fdca387269615872d4ff798e8da7d33345c1338/drivers/gpu/msm/adreno_a6xx_gmu.c#L1100-L1101):

```text
bit 31 | ((0x0a << 2) << 18) | 0x8a0 = 0x80a008a0
```

The parent model's unique `GMU_AHB_FENCE_A650_RANGE_0` constant selected the
second value. Its only use was the RANGE0 write equality check. Removing that
constant and check does not change the existing harness, whose old
`0x80a008a0` literal remains byte for byte.

These sources establish actual driver values and host field placement. They
do not establish field units, physical range ordering, or every valid silicon
configuration. The model therefore records the word while ALLOW leaves the
bus open. It does not approve arbitrary words as physical fence ranges.

## Production contract

| Register | Model GPU DWORD index | Host physical address | Behavior in this change |
| --- | ---: | ---: | --- |
| CX FAL | `0x1f8f0` | `0x03d7e3c0` | Existing shared storage unchanged |
| CX FALNEXT | `0x1f8f1` | `0x03d7e3c4` | Same shared storage path as FAL |
| AO AHB FENCE CTRL | `0x23b10` | `0x03d8ec40` | Existing ALLOW-only acceptance unchanged |
| AHB FENCE RANGE0 | `0x23b11` | `0x03d8ec44` | Full word stored only when CTRL is ALLOW |
| AHB FENCE RANGE1 | `0x23b12` | `0x03d8ec48` | Existing read/write rejection unchanged |
| AHB FENCE STATUS | `0x23b13` | `0x03d8ec4c` | Existing state; RANGE0 does not update it |

The host address mapping is the existing QEMU GPU aperture at `0x03d00000`
plus four times the model DWORD index. The public XML uses the existing GMU
sub-aperture offsets; this change does not add a new alias or move a window.

The original access width/alignment checks remain in force. Non-ALLOW CTRL
writes still return the existing unsupported transaction result without
changing stored configuration. The neighboring FAL hole, RANGE1, and unsupported
status accesses are not made into a larger permissive register bank.

Writing RANGE0 does not publish MODE_COMMITTED, dropped-write status, a cache
operation, an interrupt, a DMA completion, a reset release, or a firmware-ready
value. An explicit CTRL=ALLOW request continues to use its old behavior,
including the old STATUS bit 4. The test distinguishes that existing operation
from the newly accepted configuration writes.

The reset path already clears `regs[]`, so both added FALNEXT storage and
RANGE0 return to zero. Existing cumulative diagnostic counters keep their old
reset behavior. The version-2 VMState already serializes the complete
`regs[]` array: no field, version, subsection, clock, or migration gate changes.
A stopped default/off machine can migrate the configuration. The existing
`gmu-rpmh-config-reference=on` blocker continues to reject migration and
snapshots; this change does not bypass it.

## Owned execution and rejection evidence

`tb371fc/tests/test_gmu_host_config.py` reuses the fixed HFI test's AArch64
load/store and synchronous exception mailbox. The payload uses real TCG CPU
instructions for every device access. QTest transports only the owned request
and reply RAM; an `OK` reply to a QTest write is never a successful device-bus
oracle. Rejected register operations must cause the owned CPU's external abort
and increase exactly the existing unknown-access counter. The test does not
intercept or drive IRQ outputs.

The three QEMU processes are a default source, an explicit-off migration
receiver, and a selected RPMh-configuration instance. The twelve ordered checks
cover the following behavior, with 250 actual device accesses in the authored
path:

- Cold reset and configuration do not start the GMU.
- The mainline FALNEXT/FAL/RANGE0 sequence is retained.
- The previous downstream RANGE0 word remains accepted.
- Nine independent full-word vectors and identical repeats retain all bits.
- Three non-ALLOW CTRL values abort atomically.
- RANGE1 and the neighboring FAL hole still reject reads and writes.
- Reset-release, firmware-status, cache, and actual GIC pending observations
  remain quiescent during configuration.
- A real system reset clears the configuration without clearing cumulative
  rejection counters.
- An unedited UNIX migration stream restores the stopped off-profile CPU,
  mailbox, registers and diagnostics.
- Both public range words remain accepted with the existing RPMh selection.
- That selected profile still rejects outgoing migration.
- All three owned processes are waited and reaped without forced cleanup, and
  their sources, executable, payload and bounded outputs remain unchanged.

The target's mailbox request count is mirrored in the host transport only
after migration has independently restored the stopped mailbox bytes and GMU
counters. No register or reply value is injected to manufacture a successful
migration. The test checks GIC pending bits for GMU SPI 304/305
(architectural INTID 336/337); it does not claim CPU IRQ delivery.

Mailbox admission uses a 90-second per-instance deadline; each migration wait
is at most 30 seconds. This is not a deadline on every QMP or cleanup call.
The existing mailbox bounds individual operations. The inherited five
binutils calls each have a 30-second limit. The workflow additionally bounds
the complete new script to 300 seconds. Its pretty JSON report is limited to
128 KiB; device-access samples are the first eight and last eight only, with a
separate full count. QEMU stdout/stderr files are bounded to 64 KiB each.

## Normal CI and retained scope

The dedicated workflow accepts only a normal first push to
`codex/gmu-host-config-20261213-847964cc`. It uses the established minimal
TB371FC AArch64 system build with Werror, then runs:

1. The new ordinary-Python owned CPU test.
2. The unchanged no-firmware `test_gmu_rpmh_config.py` entry, without
   `--legacy-qemu`: its 25 existing checks, 104 access rejections and nine
   processes remain required.

The second entry requires the runner's `qemu-img` only to create owned QCOW2
snapshot fixtures. The workflow captures that actual executable separately;
it does not represent the runner tool as built from this QEMU commit. Neither
test receives an OEM image, a captured firmware path or a native kernel.

The workflow captures all 28 explicitly selected source files and the clean
triggering commit/tree before tests, then checks the same named identities
afterwards. This is a fixed selected source set, not a claim that every QEMU
translation unit has a separate source pin. The actual system QEMU, runner
`qemu-img`, and generated AArch64 mailbox ELF are retained independently.
The mailbox assembly/object/raw input, both complete test reports, command
stdout/stderr/exit results, and the new test's owned QEMU outputs are also
checked before publication. Failed configure/build/test commands retain a
nonzero exit and print bounded diagnostic tails.

No actual execution result is asserted by this source document. Normal CI
must satisfy the precise check/process/access matrices and the final identity
gate before it can report software test success.

## Remaining native initialization boundary

The mainline driver enables its clock set before
`a6xx_gmu_fw_start()`:
[a6xx_gmu.c lines 1051-1060](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/gpu/drm/msm/adreno/a6xx_gmu.c#L1051-L1060).
The current GPUCC model's CXO-parent input is a separate unresolved wiring
question. The public clock name and this configuration fix do not establish a
valid carrier. This patch changes neither GPUCC nor the board clock graph.

Actual GMU firmware execution, queue handshakes, power transitions, native
driver probe, hardware fence behavior and physical GPU results remain
unqualified. Passing these owned host-register checks would remove two
specific source-level compatibility mismatches, not prove that the complete
native initialization sequence has run.
