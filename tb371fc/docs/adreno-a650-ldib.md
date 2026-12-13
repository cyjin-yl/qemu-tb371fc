# A650 bindless LDIB.B buffer loads

This increment implements a bounded buffer-load instruction in the existing
software IR3/SP backend. It adds no renderer, host graphics forwarding, firmware
input, PM4 compute fast path, device state, counter or migration field. The
existing SQE program still programs the compute registers and dispatches the
shader through the existing A650 event path.

The implemented instruction is `ldib.b.untyped.1d.u32`, with one to four
components, a MODE 0 immediate descriptor index and bindless base 0 through 4.
The selected descriptor must be a plain linear R32_UINT buffer view. The
instruction coordinate is an ordinary full GPR containing an unsigned DWORD
offset; the result is written to ordinary full GPRs as unchanged 32-bit words.
Other load types, dimensions, descriptors, indexing modes and instruction
offsets remain unsupported. This is a software reference subset, not a claim
that those forms are invalid on physical A650 hardware.

The source baseline is QEMU commit
`4acc018f470b669c91eb33e7920d478f62695556`, tree
`6a6b807a3baf29a4539750a2edb9784cf147cc6f`. Existing local atomic, LDL, STIB,
STG, scheduler, barrier and completion behavior is preserved. Source review of
this change does not establish that the new fixtures have executed; that
requires the normal workflow's actual result.

## Fixed public instruction and descriptor sources

The primary ISA/compiler source is the public upstream Git mirror
[chaotic-cx/mesa-mirror](https://github.com/chaotic-cx/mesa-mirror), at commit
[`4a433b82f7c88ebecda1af6b1da69440b2a6ceb4`](https://github.com/chaotic-cx/mesa-mirror/commit/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4).
The annotated `mesa-25.1.9` tag object is
`66c868b938e8ad3e3e5b8fef257f5db39d474dc3`; its target is that commit.
This is a Git-source reference, not a downloaded driver or binary input.

All sizes and SHA-256 values below identify complete source files at that
commit. The descriptor fields in this version are in `a6xx.xml`, not a later
`a6xx_descriptors.xml` file.

| Fixed source path | Bytes | SHA-256 |
| --- | ---: | --- |
| `src/freedreno/isa/ir3-cat6.xml` | 53985 | `0a23817b5aa84476d2fa9475869f4d0913dc448ad4c46fc8a91c0992d3dd9295` |
| `src/freedreno/ir3/ir3_compiler_nir.c` | 201727 | `7e71c09196e0f4207f07fcb0ad271a12db6ccb80ee6a45561a31f12043845160` |
| `src/freedreno/ir3/ir3_a6xx.c` | 22058 | `01c3e140f5b2e56f0e9b1489a5e658cd945d3bc6e8180cb16c933d8213b1e4b1` |
| `src/freedreno/ir3/ir3_nir_lower_io_offsets.c` | 10433 | `49ed80259a04432b0d446e38cf43729fe723ea354c2a080bf45932bc64627791` |
| `src/freedreno/registers/adreno/a6xx.xml` | 312896 | `89b78805aeb14c5717aefd9af9bb2fcee8353fe84ce00434b8f28496b146b115` |
| `src/freedreno/fdl/fd6_view.c` | 18783 | `9beb206d5d97456cc4b598aa5faf1b586c40ed6b3d92af49c48516f24510f8e6` |
| `src/gallium/drivers/freedreno/a6xx/fd6_image.cc` | 14699 | `d931c86f64db0430ae58c7951cb3a11f2b96962bb074cb4262a29dfd87502667` |
| `src/gallium/drivers/freedreno/a6xx/fd6_emit.cc` | 42156 | `a42b6e8b2a03e2cea2058c40454165ca70fa394bc535e04fe91e93618833233b` |

Relevant source relationships are narrow:

- [`ir3_compiler_nir.c` lines 1979-2009](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3_compiler_nir.c#L1979-L2009)
  chooses the SSBO load lowering path; reorderable loads can use the separate
  texture/ISAM route. This change does not imply that every Mesa SSBO load uses LDIB.
- [`ir3_a6xx.c` lines 22-94](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3_a6xx.c#L22-L94)
  supplies the component count, U32 default type, offset, bindless selection and
  destination of LDIB. The compiler also supports forms outside this subset.
- [`ir3_nir_lower_io_offsets.c` lines 161-178 and 228-242](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3_nir_lower_io_offsets.c#L161-L242)
  lowers the U32 byte offset to DWORD units.
- [`fd6_image.cc` lines 35-42 and 243-267](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/gallium/drivers/freedreno/a6xx/fd6_image.cc#L35-L267)
  constructs a Gallium SSBO R32_UINT view and emits the compute bindless table;
  [`fd6_emit.cc` lines 776-780](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/gallium/drivers/freedreno/a6xx/fd6_emit.cc#L776-L780)
  calls that state builder.
- [`fd6_view.c` lines 438-465](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/fdl/fd6_view.c#L438-L465)
  rounds the descriptor base down to 64 bytes, represents the remainder with
  STARTOFFSETTEXELS and encodes the element count. [`a6xx.xml` lines
  5223-5227 and 6000-6076](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/registers/adreno/a6xx.xml#L6000-L6076)
  supplies the bindless base/descriptor-size and descriptor field definitions.

### Instruction encoding accepted here

The bit positions below come from [`ir3-cat6.xml` lines 1086-1107,
1294-1352, 1370-1380 and 1574-1597](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/isa/ir3-cat6.xml#L1294-L1380).
They are decoded independently of the old STIB parser.

| Bits | This implementation |
| --- | --- |
| 0 | XML `x`: both values accepted, no invented semantic |
| 1:3 | Bindless base 0-4 |
| 4:5 | Zero: no immediate offset high bits |
| 6:7 | MODE 0: immediate descriptor index |
| 8 | BINDLESS = 1 |
| 9:10 | D_MINUS_ONE = 0: one dimension |
| 11 | TYPED = 0 |
| 12:13 | Component count minus one, 0-3 |
| 14:19 | Opcode 6 |
| 20:22 | Pattern 6 |
| 23 | HAS_OFFSET = 0 |
| 24:31 | Coordinate full-GPR scalar |
| 32:39 | First destination full-GPR scalar |
| 40 | Zero, as required by the inherited A6xx encoding |
| 41:48 | Immediate descriptor index 0-255 |
| 49:51 | U32 |
| 52:53 | Pattern 2 |
| 54:58 | Zero: no immediate offset low bits |

The surrounding instruction-category/scheduling checks remain the existing
IR3 checks. The subset does not add uniform/nonuniform descriptor indices,
half GPRs, shared-coordinate registers, signed coordinate offsets, image
dimensions, texture sampling or generic LDIB conversions.

## Execution and failure contract

`cat6_ibo_load()` first checks the encoding, coordinate register and the
entire destination vector against both the ordinary full-GPR bank and the
configured footprint. It captures the coordinate value before any destination
write. A destination overlapping that coordinate therefore uses the original
address. These checks precede LDIB's descriptor DMA; they do not imply that
earlier shader fetches or earlier instructions performed no reads.

The existing IBO operation table gains one optional trailing `resolve_load`
callback. Existing designated initializers retain their store callback; a
missing load callback returns `ADRENO_IR3_GLOBAL_FAULT` before descriptor or payload access.
A store callback is never used as a fallback for a load. The global read
callback must also exist before resolution starts.

The SP uses one private descriptor/range implementation with separate store
and load wrappers. The old store wrapper still accepts its existing R16_UINT
and R32_UINT views and keeps every read-versus-write fault transition.
The new load wrapper accepts only R32_UINT. Descriptor fetch always uses
`ADRENO_SP_DATA_READ` and requires `ADRENO_SP_CHECKED_READ`. The resolved
payload also uses the existing read path. No write permission is requested
for either part of a load.

The selected base register must declare a 64-byte descriptor. The code checks
the table/index addition and whole descriptor extent before fetching it,
validates its plain buffer shape, and rejects unknown descriptor words.
The accepted existing identity swizzles are XYZW and FDL's XYZ1. The view's
base is 64-byte aligned; STARTOFFSET and NUM_ELEMENTS use descriptor texels.
For this R32 view:

```text
view_start = descriptor_base + STARTOFFSETTEXELS * 4
view_bytes = NUM_ELEMENTS * 4
byte_offset = uint64_t(original_coordinate) * 4
payload_address = view_start + byte_offset
payload_bytes = component_count * 4
```

The whole payload must lie inside the declared view and fit in the address
space without unsigned overflow. Invalid or out-of-view access fails; this
change does not assign a physical robust-access zero/discard policy.

At most 16 payload bytes are read into a local temporary array. Only a complete
successful read commits destination words, the instruction's PC/step progress,
and successful global-load counters. On failure, the existing fault status,
fault word and fault address remain observable. Earlier instructions and their
real external writes remain committed. Re-entering a stopped fault does not
replay them.

Read failure has no exact external-prefix interface. A DMA implementation may
have fetched a prefix before reporting failure; this instruction does not
publish that temporary prefix to GPRs or invent a completed-byte count.
External SMMU fault state is retained. Whole-vector register commit is a
software interpreter property, not a claim about physical bus atomicity,
cache coherence or concurrent memory ordering.

## Real SMMUv2 access attributes

At the fixed QEMU parent, `hw/arm/arm-smmuv2.c` is 39868 bytes,
SHA-256 `3418c839a4b9ccee6ac0fdcbcbb6ed735e3f01599037d5d98342550209405d1c`.
Its [lines 352-364](https://github.com/cyjin-yl/qemu-tb371fc/blob/4acc018f470b669c91eb33e7920d478f62695556/hw/arm/arm-smmuv2.c#L352-L364)
check the access flag and user read permission separately from read-only
write denial. [Lines 473-482](https://github.com/cyjin-yl/qemu-tb371fc/blob/4acc018f470b669c91eb33e7920d478f62695556/hw/arm/arm-smmuv2.c#L473-L482)
apply S2CR.PRIVCFG; the owned cases retain its user-access path.
The A650's existing `adreno_sp_read_gpu()` uses nonsecure user attributes
with the actual SMMU AddressSpace. PTEs themselves are fetched by the
walker's physical-memory reads.

The permission negative case uses a present leaf with AF=1 and AP=0:
privileged read/write, user inaccessible. It is not a fictitious write-only
mapping. Descriptor/program pages remain separately accessible. Read-only
user-accessible descriptor and data pages are the positive case. Fault reads
retain the AArch64 FSR format bit `0x400`; translation and permission failures
are checked as `0x402` and `0x408`, with FAR and read direction, respectively.
The provider/translation implementation is unchanged by this patch.

## Authored C coverage

The normal workflow compiles the real IR3 and SP source files with Werror,
AddressSanitizer and UndefinedBehaviorSanitizer. It passes no firmware argument
to the SP executable. All original 28 IR3 and 14 SP test bodies and their call
order are preserved; four IR3 groups and three SP groups are appended.

The four IR3 groups cover:

1. Literal count 1-4 encodings, both bit-0 values, raw words, coordinate/destination
   aliasing, base slot 4, descriptor 255 and `UINT32_MAX * 4` through a 64-bit
   offset.
2. Last legal full-bank and configured-footprint scalar/vector destinations,
   payload exactly at memory end, and complete rejection of a vector crossing
   either register boundary before a resolver call.
3. Unsupported instruction/type/index/offset encodings with no memory callback.
4. Missing callbacks, resolver errors, address overflow and a read callback
   that changes only its temporary output before failing. Whole instruction
   state is compared, an earlier real STL remains committed, and stopped
   re-entry makes no new callback.

The three SP groups exercise the actual descriptor resolver and real
interpreter:

1. Two workgroups load distinct vectors from a real descriptor, perform ADD,
   and STG results into a separate output range. Descriptor and payload ranges
   are read-only in the C memory model.
2. Configuration/descriptor/table/range/permission rejection, and the old
   R16 STIB acceptance, descriptor-read failure, payload-write failure and
   actual partial-write intent paths. The C permission stub only models this
   C interface; it is not evidence of SMMU page-table behavior.
3. A later workgroup fails on its first payload read or after the external C
   callback has copied a partial temporary result. The earlier workgroup's
   output remains; the failed LDIB adds no successful read count or GPR commit.

## Owned A650 execution, not host-produced results

`tb371fc/tests/test_adreno_a650_ldib.py` reuses the existing owned EUD
mailbox/SMC harness, AFUC assembler, 39-bit SMMU page-table builder and retained
source/ELF helpers. Its only device selection is the existing explicit
`qcom-adreno-a650.sp-backend=cpu` property. No production callback, descriptor
checker or instruction decoder is replaced.

The host writes authored inputs, page tables, a 128-byte IR3 instruction
upload, the AFUC program and output guards. It never writes expected shader
results. A real AArch64 SMC selects Adreno context bank 2. Actual SQE register
transactions select the descriptor table, upload the shader with one indirect
LOAD_STATE unit, and perform the existing PIPE_EVENT/CP_EVENT/HLSQ/PC dispatch
sequence. The 11-word shader performs LDIB, integer ADD and STG before END.
There is no newly implemented direct CP_EXEC_CS completion path.

The fixture uses distinct IOVA and physical pages. The descriptor table is at
IOVA `0x6789a0000`, index 3, and the input mapping starts at
`0x789ab0000`. The descriptor base is 64 bytes before the input page end;
STARTOFFSETTEXELS=10 advances it by 40 bytes. NUM_ELEMENTS=8 describes exactly
32 bytes spanning the boundary. Each of two one-invocation workgroups reads
four DWORDs; the second vector ends exactly at the view end.

All shader, AFUC, descriptor, input, shadow and page-table pages are compared
byte-for-byte after execution. Output guards are checked over both complete
output pages, not only the expected result words. The existing SP instruction
and successful payload-byte counters distinguish progress from completion;
descriptor fetch bytes are not added to the successful IR3 payload counter.

| Owned case | Real access result required | IR3 instructions | Successful payload read / output bytes | Completion |
| --- | --- | ---: | ---: | --- |
| `readonly-inputs` | Read-only user descriptor and data pages; both vectors loaded, transformed and stored | 22 | 32 / 32 | One dispatch, two invocations; empty WAITIN, no invented IRQ |
| `descriptor-unmapped` | Descriptor fetch translation fault, FSR `0x402`, FAR at descriptor index 3 | 2 | 0 / 0 | No successful dispatch or invocation |
| `payload-user-denied` | Present AF=1/AP=0 payload page rejects actual user read, FSR `0x408` | 2 | 0 / 0 | No successful dispatch or invocation |
| `payload-unmapped-prefix` | The second vector crosses into an unmapped page; FAR identifies that page | 13 | 16 / 16 from the first workgroup only | No whole-dispatch completion; first result preserved |

The third row does not simulate an MMU with a callback. It uses the unchanged
real SMMUv2 user-attribute path. The last row observes the failed access and
preserved earlier result, not how many bytes of the failed vector the external
reader fetched. All failures require the existing CP/RBBM error status, busy
state, no final success event, and stable counters/fault/output after another
step. Success requires zero DMA/SP faults and no error interrupt. The test
observes device interrupt status, not CPU IRQ delivery.

There are four cases with twelve named checks each. Individual case polls are
bounded to 32 iterations and read/write checks enforce a 60-second case
boundary. The workflow supplies a separate 300-second subprocess limit around
the complete script, including its borrowed binutils preparation calls; the
case boundary is not a deadline for every subprocess or syscall. QEMU must
exit cleanly. Output is a complete, pretty-encoded report capped at 128 KiB and
a finite stdout summary containing the last failed check when present.

## Normal workflow and retained evidence

`.github/workflows/tb371fc-adreno-ldib.yml` is a dedicated normal-push workflow
for `codex/adreno-ldib-20261213-847964cc`. It has no manual dispatch entry.
It requires the expected public repository, a push event and attempt 1.
It builds the real minimal AArch64 system target with Werror and the established
public dependencies. Configuration and build failures print at most the last
64 KiB of their captured logs and keep their nonzero exit status.

The executable matrix is exact:

| Entry | Required authored contract |
| --- | --- |
| `adreno-ir3` | Original 28 plus four LDIB groups: 32 |
| `adreno-sp`, no arguments | Original 14 plus three LDIB groups: 17; no original-ZAP input |
| `adreno-sqe-roq` | Existing eight ROQ/MRB TAP cases |
| `adreno-sqe-register-stream` | Existing six register-stream groups and final PASS line |
| New LDIB QEMU script | Four cases, 48 named checks |
| Existing local atomic QEMU script | Three cases, 36 checks |
| Existing LDL QEMU script | Three cases, 36 checks |
| Existing ROQ/MRB QEMU script | Eight cases, 78 checks |
| Existing PM4 fence QEMU script | Fourteen existing cases |

The four C executables use ASan/UBSan and Werror. The Python device scripts use
ordinary `python3 -B`; their established imported harnesses reject optimized
Python. C processes have 30-second limits, each complete Python script has a
300-second limit, the execution step has a 29-minute limit, and the job has a
40-minute limit. These are bounded CI limits, not device timing claims.

The new script captures 41 selected complete source files. That is the prior
38-file local atomic set plus this script, this document and its workflow.
The workflow independently captures and rechecks the nested 38-file atomic,
35-file LDL and 25-file ROQ sets, verifies that they are exact subsets, and
binds each old report to its own set. It does not relabel an old 25/35/38-file
report as a new 41-file result.

Five complete executable identities are retained initially and finally:
QEMU, IR3, SP, SQE ROQ and SQE register-stream. The owned script additionally
retains the generated AArch64 mailbox bytes. A clean triggering HEAD/tree,
selected named file observations and full hashes are checked before and after.
The workflow preserves each command's stdout, stderr and exit, requires the
exact C output, case names and check counts, and rejects missing or failed
cases. It bounds each printed command stream to 64 KiB. The final complete
pretty CI report is capped at 64 KiB; individual device reports remain capped
at 128 KiB. Failure still runs the final identity/contract step and preserves
the available diagnostics.

This evidence can establish execution of the stated software subset and real
emulated SMMU faults. It cannot establish physical A650 descriptor timing,
read atomicity, cache behavior, robust out-of-range semantics, firmware boot,
Linux GPU initialization or rendering. No OEM firmware, physical GPU, host
Vulkan/OpenGL service or hardware forwarding is needed or qualified. Global
atomic instructions, additional IBO formats/modes and textures remain outside
this increment.
