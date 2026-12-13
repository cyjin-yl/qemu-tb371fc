# A650 full32 integer multiplication

The native slice at `03fe8cec0841e6dce90162bdff6a51f164c593fc` closes the
ordinary-register path used by Mesa's 32-bit integer multiplication lowering.
It corrects MULL.U to multiply the low 16 bits of each input and adds the normal
cat3 MADSH.M16 form that supplies the two cross terms. Its parent is
`c0c694aea4e5ce18fdf2ab44a13dfa99a7931724`.
The new fixtures and workflow gates are authored expectations until a separate
normal CI run records their results. No firmware, device capture, native Linux
GPU initialization, or physical GPU result is claimed here.

## Fixed public source chain

The references below are the public Mesa Git mirror at commit
`4a433b82f7c88ebecda1af6b1da69440b2a6ceb4` (Mesa 25.1.9).
They supply compiler and ISA semantics, not a captured private shader.

The generated `ir3_nir_lower_imul` pass is linked into the IR3 compiler and
invoked late by `ir3_context.c`. Its 32-bit rewrite forms a low-half
product followed by two mixed-half multiply-adds. The emitter maps
`umul_low` to MULL.U. For ordinary registers it maps
`imadsh_mix16` to MADSH.M16; its shared-register branch instead emits
SHR, MULL, SHL and ADD. This change does not make MADSH a shared instruction.

For 32-bit bit patterns, define:

```text
L(a, b)    = (a & 0xffff) * (b & 0xffff)
H(a, b, c) = ((a & 0xffff) * (b >> 16) * 65536 + c) mod 2^32
imul(a,b)  = H(b, a, H(a, b, L(a, b))) = (a * b) mod 2^32
```

NIR's concrete `umul_low` definition masks both operands. The
mixed-half definition gives the cross term above. The implementation uses
unsigned 64-bit intermediates and narrows to 32 bits; it does not copy a signed
shift or signed-overflow expression into C.

The old full-source MULL expression evaluated the whole product. For the
source-derived example `a = b = 0x00010001`, that expression gives
`0x00020001` at the first instruction, where the lowering requires
`0x00000001`. This is an arithmetic source counterexample, not an
execution reproduced on a GPU or guest. The fixed intermediate sequence is
`0x00000001 → 0x00010001 → 0x00020001`.

The original MULL half-source/result-conversion path remains intact, including
truncation before a half-to-full zero extension. Mesa's conversion helper treats
MUL24 as a distinct exception; it does not justify widening MULL's half result.
Existing MULL encoding and scalar-rendezvous policies are unchanged.

## New MADSH subset and transaction boundary

| Item | Accepted behavior |
|---|---|
| Encoding | Normal category 3, opcode 3, bit 13 clear. Precision comes from the opcode. |
| Destination | Full GPR, DST_CONV bit 46 clear. |
| Saturation | Bit 42 is normal cat3 SAT and must be clear; it is not alternate-cat3 FULL. |
| Sources | Three ordinary full GPRs. Source 1/3 mode bits must be zero; reserved bits 8/9 produce bad-encoding. LAST bit 10 is a hint. |
| Modifiers | Source modifier bits 14, 30 and 31 must be clear. |
| Repeat | Existing repeat and three independent source-increment bits; every architectural source/destination endpoint must remain below 192. |
| Allocation | Actual allocation stays in the existing per-operand readers and destination writer, in their original order. |
| Commit | Each iteration reads its three operands before writing to the staged state. A later iteration reads earlier staged writes. Any failing iteration discards the entire instruction's register changes. |

The architectural guard does not duplicate allocation validation across the
whole span. This lets the new late-repeat fixtures reach an earlier staged
write before a later operand or destination fails. Previously committed
instructions remain committed. There is no DMA or shared-register write from
MADSH itself.

The existing normal cat3 reader, modifier calls, repeat loop and destination
writer are reused. The separate bit-13 alternate decoder remains unchanged.
Constant, relative, special/shared operands, SAT, destination conversion and
source modifiers are outside this new MADSH subset. No new ALU state,
scheduler, completion event, VMState, clock, or host GPU path is introduced.
Existing scheduling hint handling does not establish physical pipeline timing.

## Authored native regression paths

The 45 old IR3 groups and 26 old SP groups retain their bodies and call order.
One group is appended to each existing C entry point.

The IR3 group uses literal ISA words. Ten input pairs cover nonzero high halves,
negative bit patterns, zero, wraparound and cross terms. It checks fixed
intermediate words and separately checks the final result with direct
`uint32_t` multiplication. Both register-bank configurations cover
destination aliases with each source, LAST, the last ordinary GPR, the last
allocated result, independent/all source increments, and sequential repeat
aliasing. Refusals distinguish reserved bits from unsupported scope and test
each source/destination allocation at the first and later iterations. The
failure checks preserve all register banks, address/predicate state, shared
canaries, earlier instructions, PC and executed count.

The SP group reuses the existing real register decoder, GPU-VA fetch callbacks,
plain R32 buffer descriptor, group scheduler and write callback. Two sets of
input pairs run in merged and split banks:

```text
LDIB.U32 → MULL.U → MADSH.M16 → MADSH.M16 → STG.U32
```

The 14-word shader stores the low product, mixed intermediate, final product
and input guard through STG. Two one-invocation workgroups are expected to
execute 28 instructions, read 32 payload bytes and write 32 bytes. Descriptor
and input bytes are read-only in the fixture, and the output region is
write-only; the complete input and output intervals are compared.

Three first-MADSH refusals run in both banks: SAT, DST_CONV and a shared source.
Their expected prefix is four committed instructions, 16 payload bytes read
and no output write. The preceding MULL result must survive, later registers
must retain their canaries, group 1 must remain unacquired, and an extra step
must remain stopped. These native tests use C callback permissions; by
themselves they do not establish a SMMU or board-level multiplication observation.
The following owned slice adds separate assertions for that QEMU path.

## Native slice CI and retained scope

The native slice used the existing `.github/workflows/tb371fc-adreno-ldib.yml`
with normal push selector `codex/adreno-imul-20261213-847964cc`.
It retained the minimal AArch64 Werror build, sanitizer-enabled IR3/SP
compilation, the same 12 commands and the same five complete ELF captures.
The SP executable receives no firmware argument.

That slice changed the expected C inventories to 46 IR3 groups and 27 SP groups.
The previous SQE eight-case TAP, register-stream, seven-case/84-check LDIB owned
path, STIB, U16 LDIB, signed COV, atomic, LDL, ROQ and PM4 gates remained.
Their programs, output oracles and command deadlines were unchanged at that
stage. The native slice alone did not add a board-level imul test.

The native slice extended the source map from 49 to 50 files solely for this
document. The original independent 47-file COV chain and its smaller subsets
remain separate. Complete source/ELF identities are checked initially and
finally. The existing 300-second owned-command limit, 44-minute execution
step, 55-minute job, bounded failure-log tails and report limits are unchanged.
No result or runtime identity is prefilled.

## Owned QEMU multiplication assertions

The owned follow-on has fixed parent
`03fe8cec0841e6dce90162bdff6a51f164c593fc`. It changes only the existing
`test_adreno_a650_ldib.py`, this document and the existing LDIB workflow.
The three new cases below are authored expectations until their own normal CI
run records results; this source change does not report that they have run.
The original seven cases retain their order, shader programs, input words,
output oracles and acceptance branches.

| Appended case | SP register control | First MADSH |
|---|---:|---|
| `imul-merged` | `0x80001000` | unchanged |
| `imul-split` | `0x1000` | unchanged |
| `imul-sat-denied` | `0x1000` | SAT bit 42 set |

Each case reuses `EudRig` with the CPU SP backend, the owned SMC binding of
context 2, `mapped_inputs`, `configuration` and `program`. Host writes supply
the input data, shader, AFUC and page tables; observed output is written by STG.
The real MMIO start runs the owned SQE register program, HLSQ/PC dispatch and
SP interpreter through the existing SMMU DMA address space. No production
instruction, host GPU backend, firmware image, capture framework or CLI is added.

The native 14-word program is relocated only at LDIB and the output-address
immediate: descriptor 0 becomes descriptor 3
(`c02606080461b100`), and output low bits become `67890040`
(`204cc00c67890040`). It retains the two MADSH operand orders and stores
full16..19: low product, mixed intermediate, final product and input guard.
Two zero padding words retain the complete 128-byte fetch under INSTRLEN=1.
The rejected form changes only word 4 to `6184841100100008`; bit 42 here is
normal cat3 SAT, not alternate-cat3 FULL. These are independently authored ISA
words, not captured Mesa machine code or physical GPU observations.

| Mapping | GPU virtual address | Guest physical address | Permission |
|---|---|---|---|
| Shader | `0x456780000` | `0x82003000` | user read-only |
| Descriptor 3 | `0x6789a00c0` | `0x820060c0` | user read-only |
| Input start | `0x789ab0fe8` | `0x82007fe8` | two user read-only pages |
| Output start | `0x567890040` | `0x82004040` | two user read/write pages |

The existing descriptor has a ten-DWORD start and eight elements. Group 0 reads
the first four DWORDs; group 1's read crosses the two mapped input pages.
Each one-invocation group writes four DWORDs with a 16-byte group stride, so the
output intervals are `[64,80)` and `[80,96)` within the first output page.
The script compares both complete output pages, all 8192 bytes, including
`[0,64)` and `[96,8192)` guards. Input, descriptor, shader, AFUC, shadow and
table snapshots are taken after setup and must remain byte-exact. Unlike the
native callback fixture, these output page-table entries are read/write.

The input pairs and stored DWORDs are fixed independently of the interpreter:

| Group | Inputs a, b | Stored low, mixed, final, guard |
|---|---|---|
| 0 | `00010001, 00010001` | `00000001, 00010001, 00020001, 2468ace0` |
| 1 | `ffffffff, ffffffff` | `fffe0001, ffff0001, 00000001, 76543210` |

The successful 32-byte little-endian reference is:

```text
010000000100010001000200e0ac68240100feff0100ffff0100000010325476
```

Placed in `[64,96)` of two A5 pages, its statically calculated SHA-256 is
`714684a53c4d22914e86ce8d6672554fad46f490003505299e488f12a2c56dce`.
The denied output remains all A5, with SHA-256
`2ef1444bc950050c92f373cd2f5442022af98aa900aefd82c749cff93d4c0037`.
These are reference calculations, not measured output identities.

Each new case retains the seven common owned checks: CPU backend, real SMC
binding, translated user permissions, cold state, SQE register programming,
unchanged input/table/shadow pages, and zero unknown-register/raster/cache
shortcuts. Five branch checks then require:

| Branch observation | Success | SAT denial |
|---|---:|---:|
| Complete output | exact 32-byte reference and all guards | both pages unchanged |
| Dispatches / completed invocations | 1 / 2 | 0 / 0 |
| Instructions / payload bytes read / bytes written | 28 / 32 / 32 | 4 / 16 / 0 |
| SP faults / DMA faults | 0 / 0 | 1 / 0 |
| CP interrupt / RBBM interrupt | 0 / 0 | `0x6` / `0x200` |
| Busy and owned stop | zero, empty WAITIN reached | nonzero, success stop not reached |

Both branches retain SMMU `fsr=0x400, far=0, fsynr0=0`.
Payload counters do not count the separate shader or descriptor fetches.
The unchanged AFUC contains 120 words in merged mode and 119 in split mode.
Its authored stop reference is the final input instruction at PC 119 or 118,
where the SQE waits after WAITIN. The new report labels this reference
`authored_wait_pc` and compares it with the actual QOM `firmware-pc`;
it is not an IR3 PC observation. Ring read pointer and ring-word count are
read from the device and must both be zero on success.

After denial, one extra `step(1000000)` must leave the separately captured
counters, SMMU fault tuple and all 8192 output bytes unchanged. The finite
`no_replay` projection records the second counters/fault tuple and complete
output identity for an independent workflow comparison. Internal IR3 status,
PC and register contents are not exposed by these QOM observations.

The normal selector for this owned slice is
`codex/adreno-imul-owned-20261213-847964cc`. The workflow keeps the original
four LDIB cases and the exact three alternate-cat3 cases at `[4:7]`, then
checks the new three separately at `[7:]`. It independently rebuilds all
128 shader bytes and both complete output pages from literal references,
checks the actual 32-byte output projection, bank, counters, faults,
WAITIN state and denial replay projection, and requires all 36 new checks.
The whole LDIB report requires ten cases and 120 checks. The native 46/27
inventories, 12 commands, five ELF captures, independent 47-source COV map
and extended 50-source map remain unchanged. No source path is added.

The original four local windows remain 60 seconds, the three alternate-cat3
windows remain 10 seconds, and each new multiplication case has a 10-second
window. The outer command still has a hard 300-second timeout. Launch occurs
before the local window; preparation, close and retention also consume outer
time, and local checks do not interrupt blocking calls. The sum of local
windows is not a total runtime guarantee: the outer timeout can expire first.
Only a separate normal run can establish completion within this budget.
The complete owned report stays capped at 128 KiB, command stdout/stderr and
the complete workflow report at 64 KiB. No new case result is prefilled.

## Source identities

All SHA-256 values below cover complete UTF-8 source files at the fixed Mesa
commit above. Line references identify the relevant statements.

| Fixed source path | Lines | Bytes | SHA-256 |
|---|---|---:|---|
| [src/freedreno/ir3/ir3_nir_imul.py](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3_nir_imul.py) | 9–15 | 1010 | `bd631ea9d9f4e6aab3d69f812a008e76962fd66ac8dc44f23a28dc719c9c0c82` |
| [src/freedreno/ir3/ir3_context.c](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3_context.c) | 43–44, 74–82 | 22090 | `9632df829ba4e64641096d97e8aaa33d5c0b03ce3232a3a91282222486d8b6a8` |
| [src/freedreno/ir3/ir3_compiler_nir.c](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3_compiler_nir.c) | 844–873 | 201727 | `7e71c09196e0f4207f07fcb0ad271a12db6ccb80ee6a45561a31f12043845160` |
| [src/compiler/nir/nir_opcodes.py](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/compiler/nir/nir_opcodes.py) | 734–737, 1261–1267 | 68588 | `3ec7022e240fe9eb7e8febb8735f006ae3c85092262a2d443e7b9ccde88c0599` |
| [src/freedreno/isa/ir3-cat2.xml](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/isa/ir3-cat2.xml) | 31–69, 314–316 | 11693 | `7702207d3142c2f2bac5a9a5d484f0d803a4d3ab068b2c15fb7f02b46b0e63ce` |
| [src/freedreno/isa/ir3-cat3.xml](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/isa/ir3-cat3.xml) | 41–53, 102–171, 229–231 | 14716 | `32f3d16738474e37347c7e9a5c5d5cd445675fc8ea61dad60ac25e0dc728b5a8` |
| [src/freedreno/ir3/ir3.h](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3.h) | 1737–1741, 1780–1802, 1806–1870, 2986 | 104213 | `96e208fc69b938cab110c104a6ab2c11d72aab33dde077fc4df91e2b1a56649c` |
| [src/freedreno/ir3/ir3_cf.c](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3_cf.c) | 23–32 | 4756 | `6fbc7dfeba21b218ba6f2655b68518c540120090041935cef2a18edf5e0d8834` |
| [src/freedreno/ir3/meson.build](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/meson.build) | 15–24, 134–140 | 4121 | `88961b8db6dd68f8f462004419333bf5cb3721d2dcd6650dfb9b515b886c03da` |
| [src/freedreno/ir3/tests/disasm.c](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/tests/disasm.c) | 122, 139 | 37490 | `f8b3fe3d862c4013354e77a12deec926193fc106cd6bc92e064337e69896c07e` |

The 6xx disassembly fixture confirms the normal MADSH opcode using a constant
source; this slice continues to reject that operand form. The LAST example in
the same file is labelled 7xx, so it is not presented as an A650 capture.
The new ordinary-register words are authored from the fixed XML and compiler
chain. Neither these sources nor the synthetic tests establish proprietary
firmware execution, physical throughput, native graphics output, or complete
Mesa shader support.
