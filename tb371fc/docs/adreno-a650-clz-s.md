# A650 ordinary full32 signed CLZ and Mesa findMSB

## Source basis and bounded purpose

This slice follows parent
`9deecb8a84f05b02cd309d5e0cc4a120955f532a` (Q226).
Its Mesa primary is the fixed public tree
`chaotic-cx/mesa-mirror@4a433b82f7c88ebecda1af6b1da69440b2a6ceb4`.

The concrete gap is cat2 opcode 52, CLZ.S. The parent's supported-opcode
ranges skipped 52, and its unary-opcode list also omitted it. A signed
32-bit findMSB operation therefore stopped before Mesa's remaining
comparison/subtract/select instructions could run.

This adds only ordinary full32 GPR CLZ.S. It does not add a memory
operation, descriptor format, scalar scheduler path or owned command.
All new instruction words are independently encoded from the fixed ISA
XML. They are authored fixtures, not captured Mesa compiler output or
physical GPU observations. No execution was performed during authoring;
the counts below are test assertions for subsequent normal validation.

## Actual compiler path and result contract

The fixed sources establish this path:

* [GLSL signed findMSB to nir_ifind_msb](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/compiler/glsl/glsl_to_nir.cpp#L2236-L2243).
* [SPIR-V GLSLstd450FindSMsb to nir_op_ifind_msb](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/compiler/spirv/vtn_glsl450.c#L262-L264).
* [NIR fixed int32 operation and constant-expression semantics](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/compiler/nir/nir_opcodes.py#L505-L517).
  The [unop constructor](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/compiler/nir/nir_opcodes.py#L164-L169)
  gives this operation matching int32 input and output types.
* [IR3 lowering](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3_compiler_nir.c#L1048-L1061)
  emits CLZ.S, compares its result to zero with CMPS.S.ge, and selects
  either 31 minus that count or the original negative sentinel.
* [ISA opcode](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/isa/ir3-cat2.xml#L322-L327)
  identifies CLZ.S as cat2 opcode 52 and CLZ.B as the distinct opcode 53.

For the supported 32-bit form, the combined NIR and lowering contract
implies the following raw CLZ.S result. When the input sign bit is set,
complement the 32-bit pattern; otherwise retain it. A zero normalized
pattern returns UINT32_MAX. Any other normalized pattern returns its
32-bit leading-zero count, including the leading sign bit.

This is a source-derived inference from the compiler contract, not a
hardware measurement. It uses neither abs(input) nor a leading-sign
count minus one. Zero and minus one both preserve the negative sentinel.

| Signed input | Input bits | Raw CLZ.S count | Complete findMSB |
|---|---|---:|---:|
| 0 | 00000000 | ffffffff | -1 |
| -1 | ffffffff | ffffffff | -1 |
| 1 | 00000001 | 31 | 0 |
| -2 | fffffffe | 31 | 0 |
| INT_MIN | 80000000 | 1 | 30 |
| INT_MAX | 7fffffff | 1 | 30 |
| -128 | ffffff80 | 25 | 6 |
| 128 | 00000080 | 24 | 7 |

A dynamic signed SSBO value is a concrete input for this compiler path.
A compile-time constant can instead be folded away. The new C tests
exercise the expected native sequence but do not claim to have compiled
and captured that shader.

## Exact admitted form

| Field or operand | This slice |
|---|---|
| Category/opcode | cat2 / 52 |
| FULL bit 52 | 1 |
| DST_CONV bit 46 | 0 |
| SAT bit 42 | 0 |
| Source mode bits 11..13 | 0, ordinary GPR form |
| Source modifier bits 14..15 | 0 |
| Source index bits 0..7 | Ordinary full GPR, including the entire repeated range |
| Source bits 8..9 | Nonzero remains BAD_ENCODING |
| LAST bit 10 | Accepted as a hint, excluded from the GPR index |
| Destination bits 32..39 | Ordinary full GPR, including the entire repeated range |
| REPEAT bits 40..41 and SRC1_R bit 43 | Existing sequential repeat behavior |
| Unused source 2 bits 16..31 and COND bits 48..50 | Ignored, as the one-source XML marks them x |

The [ordinary multisrc encoding](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/isa/ir3-common.xml#L200-L213)
defines index bits 0..7, zero reserved bits 8..9 and LAST at bit 10.
The ordinary architectural bank is indices 0..191. A source range uses
source + repeat only when SRC1_R is set; the destination always advances.
A range crossing index 192 is rejected as unsupported before issue.
An ordinary register inside that bank but outside the configured
allocation retains BAD_REGISTER and the existing whole-instruction
temporary-state rollback. Repeats read the prior iteration's temporary
result if registers alias.

The fixed
[cat2 modifier validator](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3.h#L1704-L1758)
returns zero allowed abs/neg flags for CLZ.S; CLZ.B separately permits
BNOT. Accordingly CLZ.S rejects source modifiers before the generic
multisrc modifier handler. Merely adding 52 to the bit-operation range
would incorrectly admit BNOT.

Half, output-conversion, saturation, constant, immediate, relative,
shared, address and predicate forms remain unsupported. The fixed
32-bit lowering supplies no result contract for half or DST_CONV forms
in this slice. The common cat2 EI rejection remains in force.

The same CLZ.S scope check is used before the step function's shared
destination request path and at cat2 execution. Thus this opcode cannot
request WAIT_SCALAR, and a caller-supplied scalar rendezvous cannot
enable it through release_scalar. Existing other scalar opcodes and
their rendezvous behavior are unchanged.

## One appended IR3 group

The prior 43 group bodies and their invocation order are unchanged.
The appended signed_clz_full32 group runs the eight inputs above through
all four instructions and END in merged and separate banks. Split
full32 operation is also checked with no half allocation.

The four independently encoded arithmetic words are:

| Word | Operation |
|---|---|
| 4690000400000000 | CLZ.S full4 from full0 |
| 42b3000520000004 | CMPS.S.ge full5 from full4 and immediate zero |
| 425000060004201f | SUB.U full6 = immediate 31 minus full4 |
| 6482800700040006 | SEL.B32 full7 = full5 ? full6 : full4 |

Additional assertions cover LAST, ignored source2/COND bits, fixed and
incremented repeat sources, ordinary register 191, and sequential
repeat aliases. For example, source full0 = -2 with destination full1,
rpt1 and SRC1_R first writes 31 into full1, then reads that 31 and writes
27 into full2.

The 27-entry rejection table covers the excluded encodings, both
reserved source bits, configured source/destination limits and late
repeat allocation failures. It checks unchanged GPR, half, address,
predicate and shared state, unchanged PC/executed counts, the fault
word, sticky failure, and absence of a scalar request. A directly
supplied shared rendezvous is also rejected without state or bank
commit. The authored IR3 total is 44 groups.

## One appended SP group with real input and output bytes

The existing Fixture supplies a 64-byte plain R32 buffer descriptor at
DATA_VA + 0, eight input DWORDs at +64..+95, and 32 output bytes at
+96..+127. The descriptor uses start offset zero and eight elements.
Input and descriptor bytes are read-only; output bytes are write-only.
The old global read/write callbacks produce and retain the actual bytes.

There are two workgroups with one invocation each. The existing group
input MOV sets full4; a multiply computes group x times four DWORDs.
U32 LDIB loads four inputs into full8..11. Each input then executes the
four-instruction signed lowering, with raw counts in full16..19,
comparisons in full20..23 and subtract results in full24..27. The final
SEL writes full8..11, and the existing STG writes the four output DWORDs.

| PC | Literal word | Purpose |
|---:|---|---|
| 0 | 200cc004000000d4 | Group x to full4 |
| 1 | 5610000420040004 | DWORD coordinate = group x times 4 |
| 2 | c02600080461b100 | U32 LDIB x4 into full8..11 |
| 3 | 4690001000000008 | CLZ.S full16 from full8 |
| 4 | 42b3001420000010 | CMPS.S.ge full20 from full16 and zero |
| 5 | 425000180010201f | SUB.U full24 = 31 minus full16 |
| 6 | 648a000800100018 | SEL.B32 full8 |
| 7 | 4690001100000009 | CLZ.S full17 from full9 |
| 8 | 42b3001520000011 | CMPS.S.ge full21 |
| 9 | 425000190011201f | SUB.U full25 |
| 10 | 648a800900110019 | SEL.B32 full9 |
| 11 | 469000120000000a | CLZ.S full18 from full10 |
| 12 | 42b3001620000012 | CMPS.S.ge full22 |
| 13 | 4250001a0012201f | SUB.U full26 |
| 14 | 648b000a0012001a | SEL.B32 full10 |
| 15 | 469000130000000b | CLZ.S full19 from full11 |
| 16 | 42b3001720000013 | CMPS.S.ge full23 |
| 17 | 4250001b0013201f | SUB.U full27 |
| 18 | 648b800b0013001b | SEL.B32 full11 |
| 19 | 204cc00c67890060 | Output low DWORD = low(DATA_VA + 96) |
| 20 | 204cc00d00000005 | Output high DWORD |
| 21 | 200cc00e000000d4 | Group x to full14 |
| 22 | 5610000e2010000e | Output displacement = group x times 16 bytes |
| 23 | 4210000c000e000c | Add output displacement |
| 24 | c0c6190004800010 | Existing U32 STG of full8..11 |
| 25 | 0300000000000000 | END |

SP_CS_INSTRLEN is two: the existing shader fetch reads 256 bytes.
The program has 26 words and six zero padding words after END.
No padding executes.

The new group tests actual SP CTRL0 values 0x80001000 (128 full GPRs,
merged half capacity 192) and 0x00001000 (128 full GPRs, zero separate
halves). Each successful dispatch executes 52 instructions, reads 32
payload bytes and writes 32 bytes. There are four data-read callback
calls: two descriptor reads and two payload reads. Descriptor reads are
not counted as shader payload bytes.

Expected output bytes are:

```text
ffffffffffffffff00000000000000001e0000001e0000000600000007000000
```

For each bank configuration, six additional cases replace only PC 3
with a half, DST_CONV, source-modifier, constant-source, shared-source or
shared-destination form. They preserve the three already completed
instructions and 16-byte load, stop at PC 3 with UNSUPPORTED, publish no
output and do not start the second workgroup. The shared-destination
case runs with scalar ALU enabled and still makes no scalar request.
The tests check raw counts, comparisons, unchanged inputs and
spectators, exact output bytes, callbacks and fault retention. The
prior 24 SP group bodies and call order remain unchanged; the authored
SP total is 25 groups.

## Source retention and existing validation matrix

This increment changes six leaves: IR3 C, its header comment, IR3 C
tests, SP C tests, this new document, and the existing
tb371fc-adreno-ldib.yml. SP production, SQE and existing owned Python
commands are unchanged.

The workflow retains the original signed-byte 47-file source map
separately and adds this document to a 48-file CLZ.S map. It rechecks
both maps after execution. Existing owned reports continue comparing
to their own unchanged inventory shapes, including the 47-file COV
map; no old report is compared to the expanded map.

The dedicated push branch is
codex/adreno-clz-s-20261213-847964cc. All twelve existing command tuples,
their order and their time limits remain unchanged. The same five
complete host ELFs are retained before and after execution. Four
30-second C commands and eight 300-second owned commands retain the
2520-second command ceiling, 44-minute step and 55-minute job limits.
Stream, owned-report and final CI-report caps remain 64 KiB, 128 KiB
and 64 KiB respectively. There is no added CLI, retry or dispatch trigger.

The new tests qualify only the stated software execution subset.
They do not establish physical A650 behavior, complete Mesa shader
coverage, driver boot, rendering, or a general PM4 compute path.
