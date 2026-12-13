# Bounded A650 LDL32 shared-memory execution

This increment implements native IR3 LDL for 32-bit raw values in the existing
software SP. An authored shader can store a workgroup value, rendezvous at
BAR.G, load another invocation's value, and write that result through the actual
GPU SMMUv2 address space. The production change is one bounded reader and one
category-6 dispatch branch. The header changes only its contract comments.

The source parent is e2cdbc1d7719f99f0379671568f7441f886e958e.
STL, scheduling, barriers, shader fetch, global DMA, completion, GMU, SQE,
migration and profile selection keep their existing implementations. The new
device tests explicitly select qcom-adreno-a650.sp-backend=cpu.

## Fixed public sources

The Mesa contents below were retrieved from the public
[chaotic-cx/mesa-mirror Git mirror](https://github.com/chaotic-cx/mesa-mirror).
The annotated mesa-25.1.9 tag is Git object
66c868b938e8ad3e3e5b8fef257f5db39d474dc3, which points to commit
4a433b82f7c88ebecda1af6b1da69440b2a6ceb4. The retrieved GitHub tag API reports
the signature verified. The mirror and immutable Git identities are explicit;
a different later commit is not relabelled as release 25.1.9.

| Fixed source | Bytes | Full SHA-256 | Relevant lines |
| --- | ---: | --- | --- |
| [Mesa ir3-cat6.xml](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/isa/ir3-cat6.xml) | 53985 | 0a23817b5aa84476d2fa9475869f4d0913dc448ad4c46fc8a91c0992d3dd9295 | 379–403: LDL encoding and signed offset. |
| [Mesa ir3_compiler_nir.c](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3_compiler_nir.c) | 201727 | 7e71c09196e0f4207f07fcb0ad271a12db6ccb80ee6a45561a31f12043845160 | 1380–1399: emit LDL source/base/count/type and shared-memory barrier classification; 2866–2868: load_shared dispatch. |
| [Mesa fd6_compute.cc](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/gallium/drivers/freedreno/a6xx/fd6_compute.cc) | 13651 | f7f7bfc4bc1e68677c7ac92010c30d7a1bf78bc1960046edf7cbbe5f4eaf5716 | 159–175: compiled variant; 221–234: local-memory size; 290–295: CP_EXEC_CS submission. |
| [Mesa ir3-cat2.xml](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/isa/ir3-cat2.xml) | 11693 | 7702207d3142c2f2bac5a9a5d484f0d803a4d3ab068b2c15fb7f02b46b0e63ce | 238, 294, 306: add.u, xor.b and mul.u24 used by the owned program. |
| [Linux a6xx.xml](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/gpu/drm/msm/registers/adreno/a6xx.xml) | 307513 | 7f432c5e189f14ce559e0e7722c077ac778cfb63d64b2043c35d09b379bcd602 | 5052–5061: SP_CS_UNKNOWN_A9B1, shared-size encoding and cautious description of out-of-limit starting offsets. |

The Linux repository is gregkh/linux, fixed at
85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e. In that XML the 0xa9b1 name is
**SP_CS_UNKNOWN_A9B1**, not another version's CTRL_REG1 name. The tests preserve
the existing model's interpretation; they do not establish physical limits.

The parent implementation identities are:

| Parent source path | Bytes | Full SHA-256 |
| --- | ---: | --- |
| hw/display/qcom-adreno-ir3.c | 63174 | 22ea0eaf262e1e4f8aacad21a59dccd65949456922a0481e29df3607244b5f9c |
| include/hw/display/qcom-adreno-ir3.h | 10804 | 6970a8136e19ae6ebdcb9ffa5257f130f3f23534ab075e8dea23fd53340eed00 |
| hw/display/qcom-adreno-sp.c | 22987 | 5a90e3541f72804901202f337e3327041567c15ce50ff5e42d2498e03c0fc58d |
| hw/arm/qcom-adreno-a650.c | 75665 | e3dbc0c28b540b01392f90713a17b27f12c5785ef4074c10535cf3289bdd8048 |

The existing A650 adreno_sp_dispatch calls adreno_sp_compute_dispatch and
accumulates its actual result. The existing SP prepares workgroup sysvalues,
executes fibers to barriers, and releases the rendezvous. These paths,
including their errors and committed global-store prefix, are exercised
rather than replaced.

## Instruction and memory contract

LDL has its own decoding function. It does not reuse the different STL
address/source field layout.

| Field | Bits | Selected behavior |
| --- | --- | --- |
| Category | 63:61 | 6, through the existing dispatcher |
| Opcode | 58:54 | 1, LDL |
| Type | 51:49 | F32, U32 or S32 only |
| Destination | 39:32 | First full-width scalar register |
| Component count | 31:24 | 1 through 4 |
| Source | 21:14 | One full-width address operand |
| Immediate offset | 13:1 | Signed 13-bit byte offset |
| Required layout bits | 23 and 0 | Both set |
| Extension bits | 53:52 | Zero in this bounded implementation |

XML fields marked x are not interpreted as new features. Unsupported widths,
zero/excessive counts and unimplemented extensions remain rejected. F32 copies
raw bits: no FP conversion, rounding, NaN canonicalization or arithmetic.

The operation follows this order:

1. Validate the selected encoding and count.
2. Capture the original full address through the existing memory-source gate.
   Valid ordinary registers and caller-provided read-only shared registers
   remain usable; predicate/address-port operands are not silently accepted.
3. Validate every destination against the actual full-register footprint.
4. Add the signed offset using signed 64-bit arithmetic. Reject negative or
   non-four-byte-aligned results.
5. Apply only the existing STL software reference rule: a starting offset at
   or beyond a configured local limit becomes zero. A vector starting inside
   but straddling the limit is rejected, without component-wise wrapping.
   Validate the whole vector against the bound local buffer.
6. Gather all little-endian DWORDs into a temporary vector, then write the
   already-validated destination registers.

Address capture precedes every write, so destination aliasing does not change
later components' addresses. The reader does not modify local memory, issue
global DMA, or add statistics. Existing step commit semantics preserve all
registers, PC and executed count on rejection, while recording the actual
error and failing word. A previously executed STL remains committed. This is
per-instruction atomicity, not rollback of earlier work.

The start-at-limit behavior is inherited from the existing software reference
and the qualified wording in the XML. Physical local-memory size, hardware
behavior for straddling vectors, bank conflicts, contention, coherence and
cycle timing remain unqualified.

## Authored C tests

The original IR3 20 groups and SP 10 no-argument groups retain their original
bodies and expectations. The new tests compile the real production C.

| Added group | Discriminating checks |
| --- | --- |
| IR3 raw bits and aliasing | Actual STL before LDL; F32/U32/S32 each at count 1–4; sign bit, NaN payload and all-one bits; target aliases the original address register. |
| IR3 signed offsets and limit | -4096 and +4095 immediates; configured 2 KiB start-at-limit behavior; local bytes unchanged by LDL. |
| IR3 failure atomicity | Negative, unaligned, null, backing-end and shared-limit-straddling accesses; whole state compared except existing error fields; prior STL remains. |
| IR3 scope and footprint | Unsupported width/count/layout and special-register/whole-vector footprint failures; successful last full scalar, last full vector and last restricted-footprint vector, each ending exactly at the memory bound. |
| SP shared exchange | Four invocations in each of two workgroups run STL, BAR.G, neighbor LDL and STG; each loaded value depends on another invocation and the current group. |
| SP output failures | Real output callback denies the first byte or a later byte; exact 0-byte or 6-byte overall committed prefix, fault PC/address/invocation and no fabricated completed group. |

The 16-word exchange shader stores g+i+1 at local byte offset 4*i for group g
and invocation i, rendezvous at BAR.G, and loads offset 4*(i xor 1). The global
result must be g+(i xor 1)+1. Two groups require 128 instructions, two barriers,
eight local stores and eight global stores. Every loaded slot is initialized
by its own group. No initial-zero or security-wipe assumption is made.

Unit fixtures supply memory ownership and external callback boundaries; they
do not replace the LDL predicate or scheduler. Existing partial global stores
remain independent from the local vector reader's atomic commit.

## Owned A650 and real SMMU test

The new tb371fc/tests/test_adreno_a650_ldl.py reuses EudRig/TcgRig, the AFUC
encoder, source snapshots and the AArch64 SMC mailbox. No OEM shader, SQE/GMU
firmware, kernel, initrd or disk input is supplied. The mailbox actually
executes the existing context-selection SMC under TCG. The shader and AFUC
are authored words included in the test.

QTest transports page tables, code and initial sentinels. Real SQE instructions
program the compute registers, execute LOAD_STATE, and issue the established
compute event sequence. The software SP executes IR3. Shader fetch and global
output use actual SMMUv2 translation with non-identity 39-bit mappings. The
host does not install expected results or completion state after execution
starts. Shader/output high address words participate in the mappings.

The rig stops the VM for observations. The tests read SMMU FSR/FAR and
write-intent status, GPU error/counter state, output bytes, full guards, and
unchanged inputs/page tables/shadow bytes. They do not intercept a GPU IRQ
output or claim CPU interrupt delivery.

| Scenario | Actual result required |
| --- | --- |
| shared-exchange | Two groups of four produce the formula above, 128 instructions and 32 output bytes; no SP/DMA error, the event sequence reaches WAITIN/idle, no invented interrupt. |
| output-readonly | The real output PTE faults on the first STG: 32 instructions, zero output, FSR 0x408 and exact write FAR. |
| output-unmapped-prefix | Output begins at page offset 0xffa. One invocation writes four bytes; the next writes two before an absent next-page PTE. Exactly six bytes remain, instructions are 42, FSR is 0x402 and FAR is the next page. Another VM step must not replay the prefix. |

FSR's 0x400 is the selected context address-format state, not a fault bit;
success requires exactly 0x400. Each scenario has 12 checks and must exit QEMU
normally: 36 checks overall. The local-load path adds no global **data** reads;
AFUC and shader fetches still use translated reads.

A650 retains persistent software local storage between logical groups; this
does not represent physical multi-core SRAM or a whole-GPU security wipe.
The owned event sequence is not an OEM CP_EXEC_CS PM4 handler. Mesa's submit
source explains the usefulness to compute programs, not driver/runtime
qualification. Driver boot, OEM firmware execution, secure initialization,
rendering and physical GPU correctness remain unqualified.

## Normal CI and retention

The dedicated workflow .github/workflows/tb371fc-adreno-ldl.yml uses normal
push branch codex/adreno-ldl-20261213-847964cc, with no dispatch entry. It builds
minimal AArch64 TB371FC QEMU with Werror, and real IR3, SP and two SQE C suites
with AddressSanitizer/UndefinedBehaviorSanitizer. SP runs **without** its
optional original-zap argument.

| Entry | Required result |
| --- | --- |
| IR3 C | Original 20 plus four new groups = 24 |
| SP C, no argv | Original 10 plus two new groups = 12 |
| SQE ROQ/MRB C | All eight existing TAP cases |
| SQE register-stream C | All six existing groups and final success line |
| New LDL QEMU | Three scenarios, 36 checks |
| Existing ROQ/MRB QEMU | Eight scenarios, 78 checks |
| Existing PM4 QEMU | All fourteen existing authored scenarios |

The old ROQ workflow and fixtures are unchanged. The new workflow validates
the old 25-file selected-source subset separately and captures an extended
35-file set. Actual clean commit/tree, complete selected bytes and named-file
identities, plus the QEMU and four test ELFs, are compared before and after.
These receipts cover selected sources/tested executables, not every QEMU
dependency's source provenance.

Each C executable has a 30-second subprocess limit. Each Python suite has a
300-second enclosing limit, including its four-binutils mailbox preparation.
Those individual preparation processes do not claim separate deadlines.
Each new case has at most 32 polls and a 60-second observation boundary.
Blocking operations remain subject to the enclosing process timeout, not a
claimed per-syscall deadline. The execution step is 18 minutes; the job is 30.

Configure/build failures print only their final 65536 bytes and preserve
nonzero status. Test stdout/stderr has a 65536-byte print budget. The complete
pretty-encoded owned report is capped at 128 KiB; the CI report at 64 KiB.
Case, exit, name, count and source-retention gates all remain mandatory.
Finite summaries include primary/retention errors and the last failed check.

At source authoring these cases are authored, not executed evidence. Only a
subsequently observed normal CI can establish execution of this bounded
software slice. It cannot grant the unrelated runtime/physical qualifications.
