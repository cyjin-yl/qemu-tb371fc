# Local ATOMIC.ADD.u32 in the software A650 SP

This increment implements native IR3 `atomic.add.untyped.1d.u32.1.l` with
two ordinary full-register sources and one ordinary full-register destination.
It reads a local DWORD, stores its unsigned 32-bit sum with the addend, and
returns the old bits. The existing software SP scheduler owns this RMW in
one synchronous interpreter step.

The sole parent is 7055d3f7a7dc68ec68b1f058421af7ba75115271, tree
4c62272f01263f4b9079ac0b8c9592ecec03a408. Only the IR3 decoder/dispatcher and
header comments change in production. State, counters, VMState, STL/LDL,
scheduling, barriers, completion, DMA callbacks, SQE/GMU and backend selection
remain unchanged. Device tests select `qcom-adreno-a650.sp-backend=cpu`.

## Fixed public evidence

The public upstream Git mirror is
[chaotic-cx/mesa-mirror](https://github.com/chaotic-cx/mesa-mirror).
Annotated tag `mesa-25.1.9`, object
66c868b938e8ad3e3e5b8fef257f5db39d474dc3, points to
4a433b82f7c88ebecda1af6b1da69440b2a6ceb4. The retrieved GitHub tag record
reported its signature verified. No different later commit is relabelled
as release 25.1.9.

| Fixed primary source | Bytes | SHA-256 | Relevant lines |
| --- | ---: | --- | --- |
| [ir3-cat6.xml](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/isa/ir3-cat6.xml) | 53985 | 0a23817b5aa84476d2fa9475869f4d0913dc448ad4c46fc8a91c0992d3dd9295 | 734–794: A6xx local atomic fields, patterns and ADD opcode; 379–403: existing LDL. |
| [ir3_compiler_nir.c](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3_compiler_nir.c) | 201727 | 7e71c09196e0f4207f07fcb0ad271a12db6ccb80ee6a45561a31f12043845160 | 1488–1562: return-old RMW, iadd to ATOMIC_ADD, U32, one element/dimension, shared barrier classification and retained side effect; 2872–2875: NIR shared_atomic dispatch. |
| [ir3-cat2.xml](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/isa/ir3-cat2.xml) | 11693 | 7702207d3142c2f2bac5a9a5d484f0d803a4d3ab068b2c15fb7f02b46b0e63ce | 238/306: add.u and mul.u24 used by the owned shader. |
| [Linux a6xx.xml](https://github.com/gregkh/linux/blob/85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e/drivers/gpu/drm/msm/registers/adreno/a6xx.xml) | 307513 | 7f432c5e189f14ce559e0e7722c077ac778cfb63d64b2043c35d09b379bcd602 | 5052–5061: 0xa9b1 is SP_CS_UNKNOWN_A9B1 in this version. Its out-of-limit wording is not extended to atomics. |

Mesa's shared-atomic lowering supplies address/value operands and preserves
the side effect even when the return value is unused. This does not establish
support for every atomic form or complete shader that Mesa may emit.

| Parent source at 7055d3f7 | Bytes | SHA-256 |
| --- | ---: | --- |
| hw/display/qcom-adreno-ir3.c | 65394 | a23b74e7ff8cd8340e248c5c74e75a9b0c94430c351ec7c6105b1a3fb5079a8a |
| include/hw/display/qcom-adreno-ir3.h | 11107 | 7fafc549b0b885d444207b02935b894ef0f2bb00f7e5375ca9542c325b1402ec |
| hw/display/qcom-adreno-sp.c | 22987 | 5a90e3541f72804901202f337e3327041567c15ce50ff5e42d2498e03c0fc58d |
| hw/arm/qcom-adreno-a650.c | 75665 | e3dbc0c28b540b01392f90713a17b27f12c5785ef4074c10535cf3289bdd8048 |

Parent IR3 `cat6` L1400–1472 rejects local ADD. Unchanged SP
`execute_group` L341–428 runs fibers to END or rendezvous and releases
BAR.G only after all participating fibers arrive. A650 `adreno_sp_dispatch`
L1315–1353 retains actual instruction/write prefixes on failure without
increasing completed-dispatch or completed-invocation counters.

## Encoding and transaction

| Field | Bits | Selected form |
| --- | --- | --- |
| Category / opcode | 63:61 / 58:54 | 6 / 0x10 |
| Local patterns | 0, 8:1, 48:41, 53:52 | 1, zero, zero, zero |
| Dimension / typed / count | 10:9 / 11 / 13:12 | 0 / 0 / 0: untyped 1D, one element |
| Address / addend | 21:14 / 31:24 | Ordinary full GPRs |
| Immediate selectors | 22, 23 | Zero |
| Destination / type | 39:32 / 51:49 | Ordinary full GPR / U32 = 3 |
| Unspecified bit | 40 | XML x; ignored, both values tested |

JP/SY retain their existing treatment. Shared, predicate and address-port
operands are rejected, even if readable by another instruction. All three
ordinary registers must fit the actual full-register footprint.

All encoding/register checks precede the RMW. The original address/addend
are captured before a destination can alias them. The address must be aligned
to four bytes; the entire DWORD must fit backing storage and any configured
local limit. Missing backing, straddling and starting at/beyond the limit
fail. This instruction never applies the existing STL/LDL start-to-zero rule.

After preflight, four little-endian bytes are read; `uint32_t(old + addend)`
is stored and `old` returned. No fallible callback remains between read and
write. Existing step commit advances registers/PC/executed count on success.
Failure changes only existing error/fault reporting; earlier committed STL
and RMW instructions are not rolled back.

No statistic is added: local-store counters still count STL, and global
counters count actual global operations. Single-threaded ownership remains
required. This is not host-thread synchronization, global-memory atomicity
or a physical inter-SP/cache/coherence claim.

## Authored C and owned-device checks

Original 24 IR3 and 12 no-argument SP groups retain their bodies/expectations.

| New group | Discriminating checks |
| --- | --- |
| IR3 results | Real STL seed, old return vs new memory, destination/address and destination/addend aliases, both source operands sharing a GPR, all-three alias, bit40, add-zero, and 0xfffffffe + 3 → 1. |
| IR3 boundaries | Last full/restricted GPR and exact last backing/configured-limit DWORD succeed. |
| IR3 encoding/register rejection | Immediate, typed, multidimensional/vector, binding/global/other-op/type and special/shared/out-of-footprint forms reject; prior real STL plus atomic commit remains. |
| IR3 memory rejection | Misaligned, null, end, partial DWORD, large unsigned address and configured-limit errors; complete state/local-byte comparison and stopped-step checks. |
| SP tickets | Lane 0 initializes via STL, BAR.G; each lane atomic-adds one, BAR.G, LDL final count, STG old ticket and final count. |
| SP output faults | Real callback denies first byte or a later byte; exact output prefix remains, local RMWs remain and no group is marked complete. |

The 21-instruction shader is fetched in two 128-byte LOAD_STATE blocks, with
END before padding. Native machine words are literal inputs independent of
the decoder, not a production encoder shared with tests. A predicate branch
uses the actual local ID to select only lane 0's STL.

Two workgroups derive initial values 7 and 23 from actual group IDs. Old
ticket sets must be {7,8,9,10} and {23,24,25,26}; every post-barrier final count
must be 11 or 27. Set checks do not require a physical lane order. The existing
software scheduler's lane order is used only for exact fault-prefix checks.
Every group initializes its own counter; initial-zero/security-wipe behavior
is not assumed.

Success accounts for 162 instructions, four barriers, two STL operations /
eight local-store bytes and eight STG operations / 64 global bytes. Failure
on the first output follows 49 instructions with zero output bytes. Failure
in the second lane follows 59 instructions with one eight-byte STG plus four
bytes of its successor, retaining 12 bytes. All four RMWs in the group precede
these output attempts.

The new Python entry imports the established LDL page tables, configuration,
source capture and existing AFUC/EudRig transport. Only its own shader length
is changed to two blocks; no global monkeypatch is used. Host writes are
instruction/page-table inputs and 0xa5 output guards, never expected results.
Owned AFUC performs actual SP/HLSQ writes, LOAD_STATE and the existing dispatch
and event sequence. This does not add or bypass a PM4 CP_EXEC_CS implementation.

| Owned case | Actual path to be checked |
| --- | --- |
| local-atomic-tickets | Two groups/eight ticket-count pairs, whole output guards, completion counters, no SP/DMA error. |
| output-readonly | SMMU denies first STG byte: zero output, no completed dispatch, exact FSR 0x408/FAR/write syndrome. |
| output-unmapped-prefix | Offset 0xff4: first pair and next old ticket commit, then next page rejects final count; exact 12-byte prefix, FSR 0x402 and next-page FAR. |

Shader/output IOVAs differ from PAs. Reused SMMUv2 setup is 39-bit with three
levels and a read-only shader page. FSR includes AArch64 format bit 0x400.
Another step after a fault must not replay or change counters/output/fault.
Input, shadow and page-table pages are re-read. QTest writes do not establish
a successful MEMTX return; CPU IRQ delivery is not claimed.

Each case has 12 checks and a 32-poll/60-second checked boundary. Borrowed
mailbox preparation has four binutils subprocesses without individual
timeouts; the workflow's enclosing 300-second timeout bounds the complete
script, including preparation. Ordinary Python is used; borrowed harnesses
reject `-O`.

## Normal CI and source boundary

The independent workflow uses ordinary push branch
`codex/adreno-local-atomic-20261213-847964cc`, attempt 1, Ubuntu 24.04,
read-only permissions and fixed checkout/upload actions. It builds minimal
aarch64-softmmu QEMU with Werror and the real C tests with ASan/UBSan.
The SP executable receives no optional firmware argument.

| Entry | Exact required contract |
| --- | --- |
| IR3 C | Original 24 + four new groups = 28 |
| SP C, no arguments | Original 12 + two new groups = 14 |
| SQE ROQ/MRB C | Eight existing named TAP cases |
| Register-stream C | Six existing cases plus terminal PASS |
| New local-atomic QEMU | Three cases / 36 checks |
| Existing LDL QEMU | Three unchanged cases / 36 checks |
| Existing ROQ/MRB QEMU | Eight unchanged cases / 78 checks |
| Existing PM4 QEMU | Fourteen unchanged cases and per-case reports |

The selected source set is the original ROQ 25 files, LDL's ten additional
files and this script/document/workflow: 38 distinct files. Independent
25-file and 35-file subsets are captured and compared with their reports.
Five complete ELF identities are retained before/after execution: QEMU, IR3,
SP, SQE ROQ/MRB and SQE register stream. Declared source files are likewise
re-read, including named-file identity checks. This is a selected-source
boundary, not authentication of every compiler, host library or transitive
QEMU source.

Each C entry has a 30-second timeout, each of four Python suites 300 seconds.
The execution step has 24 minutes inside a 35-minute job. Configure/ninja
failures print at most the last 65536 bytes and preserve nonzero status.
Suite stdout/stderr each have a 64 KiB limit; complete owned reports have
128 KiB and the final CI report 64 KiB. Final checks require exact entry lists,
non-skipped success and initial/final source/ELF equality.

This describes authored source and intended checks, not an execution record.
Actual normal CI evidence is recorded separately. No OEM firmware, dump,
device, private input or host graphics backend is used. Global/typed/vector
atomics, other atomic operators, immediate sources, physical atomic ordering,
coherence/timing, physical local-memory size, full shader compatibility,
native Linux GPU boot and rendering remain outside the qualified scope.
