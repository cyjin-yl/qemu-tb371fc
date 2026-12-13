# A650 ordinary-GPR and canonical-immediate signed low-byte COV

This slice adds two finite conversion pairs to the software IR3 executor:
encoded source type 6 (Mesa `TYPE_U8`) to destination type 4 (`S16`) or
5 (`S32`). It interprets bit 7 as the sign and ignores bits 8 through 15
of a source half register. The implemented forms are normal ordinary-GPR
cat1 operands and canonical 0..255 immediate operands with an ordinary
destination. It does not add byte memory loads, unsigned byte conversion,
special-register conversions or a new GPU backend.

The fixed parent is
`9d12c0cf19ce5f1961ba8b4b7793e50dcb350109`, tree
`cf89398404ac23db47e6edf45be89d3d625b7684`. That tree already implements
F16/U16/S16 global LDG/STG and U16 LDIB/STIB. Those paths are unchanged.
This document describes authored code and checks; it is not an execution
receipt for the new candidate.

## Fixed primary sources and the exact inference

All Mesa links below name the complete fixed commit
`4a433b82f7c88ebecda1af6b1da69440b2a6ceb4` in
`chaotic-cx/mesa-mirror`. Bytes and SHA256 cover each complete source file.

| Source | Bytes | SHA256 |
|---|---:|---|
| [src/freedreno/isa/ir3-common.xml](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/isa/ir3-common.xml) | 9896 | `9d3883119c6128d759711d65aa59f564363d5a0fa47001de51fa09db4f201969` |
| [src/freedreno/isa/ir3-cat1.xml](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/isa/ir3-cat1.xml) | 13901 | `91cd197c0a6992b8602531c39823ac3796d3f66a4dba96b19bed57432ced86d6` |
| [src/freedreno/ir3/ir3_compiler_nir.c](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3_compiler_nir.c) | 201727 | `7e71c09196e0f4207f07fcb0ad271a12db6ccb80ee6a45561a31f12043845160` |
| [src/freedreno/ir3/instr-a3xx.h](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/instr-a3xx.h) | 23616 | `a9980314b33e8cd0152916c8fcd422f64b985838711dd9e2bd0d8be3c2937a3c` |
| [src/freedreno/ir3/ir3.h](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3.h) | 104213 | `96e208fc69b938cab110c104a6ab2c11d72aab33dde077fc4df91e2b1a56649c` |
| [src/freedreno/ir3/ir3.c](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3.c) | 51696 | `76c63940f48b30a3a90e8a86defe8b6acfee6fb1b7a5a4c3d2cfd4d09a543505` |
| [src/freedreno/ir3/ir3_context.h](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3_context.h) | 10926 | `23c2b7de5c19bc411f175250233852c100c9590b2249857ea7bb881b7adab5ec` |
| [src/compiler/nir/nir_opcodes.py](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/compiler/nir/nir_opcodes.py) | 68588 | `3ec7022e240fe9eb7e8febb8735f006ae3c85092262a2d443e7b9ccde88c0599` |
| [src/freedreno/registers/adreno/a6xx.xml](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/registers/adreno/a6xx.xml) | 312896 | `89b78805aeb14c5717aefd9af9bb2fcee8353fe84ce00434b8f28496b146b115` |
| [src/freedreno/ir3/ir3_cp.c](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3_cp.c) | 20897 | `9df304cbc958a116f8d5f8b6012607ed0571104861fb3f2ffacd8e508b05de1e` |
| [src/freedreno/isa/encode.c](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/isa/encode.c) | 7662 | `4a62b118c738dbef2a53dc3bc96c04c95c22eb69d9580c7dbbbb3ae644493789` |
| [src/freedreno/ir3/ir3_validate.c](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3_validate.c) | 23324 | `e0f718a237670c19602814597a967f01077195e9645a4747bd29487f1658f156` |

The evidence chain is deliberately narrower than support for every opcode
that Mesa can generate:

* `ir3_compiler_nir.c` lines 237–255 assigns `TYPE_U8` to an 8-bit
  source of signed `i2i16` / `i2i32`; lines 306–316 selects the signed
  destination types; lines 394–395 emits the corresponding COV.
  Lines 374–375 also explicitly use U8-to-S16 as the first step of a
  signed 8-bit-to-float conversion. This slice enables that integer
  intermediate, not a direct U8-to-float COV.
* Lines 346–355 of the same file use an AND with 0xff for unsigned
  widening. A type name containing “U8” therefore does not justify
  zero-extension in this signed conversion pair or enabling U8-to-U16/U32.
* `nir_opcodes.py` lines 235–309 defines the numeric signed conversion
  family. `ir3_context.h` lines 281–290 changes the special one-bit
  boolean representation without turning an 8-bit source into a
  16-bit signed value.
* `instr-a3xx.h` lines 410–438 supplies the numeric type assignments
  and type sizes. `ir3.h` lines 2517–2521 and 2630–2657 selects HALF
  operands for narrow source/destination types and passes the COV types.
* `ir3-cat1.xml` lines 87–113 defines source/destination type fields
  and HALF selection. Lines 149–154 defines destination, repeat and
  destination-relative bits; lines 280–293 defines the normal source
  register field, LAST bit and SRC_R. The words below are assembled
  from those fields. They are **not claimed to be upstream raw disassembly**.
* `ir3.c` lines 1400–1413 places extra restrictions on conversions
  involving shared registers, including 8-bit sign extension. This
  candidate admits no new shared-register case.
* `a6xx.xml` lines 4675–4676 and 5114–5121 defines the SP footprint
  fields and the CS control register used by the existing model. Its
  comments about merged hardware registers are not treated as a new
  physical-hardware qualification.

The compiler chain establishes the signed interpretation. The canonical
immediate chain below establishes a second finite source form. It does
not establish all possible constant, relative, shared or special-register
forms; those remain rejected for the new pair.

## Production boundary and state semantics

The preceding ordinary-GPR slice added `convert()` and `cat1()` behavior
in `hw/display/qcom-adreno-ir3.c`. This canonical-immediate increment
changes only `cat1()`; `convert()` and `read_source()` are unchanged.
The header documents the scope. The SP resolver, SP state layout, DMA
callbacks, descriptor support and board are unchanged.

`convert()` handles only source 6 with destination 4 or 5 before its old
type-range guard. It computes `signed_value(value, 8)`, then masks the
result to the selected destination width. For example:

| Loaded half register | Low-byte signed value | S16 result | S32 result |
|---|---:|---|---|
| 0xa500 | 0 | 0x0000 | 0x00000000 |
| 0xff7f | 127 | 0x007f | 0x0000007f |
| 0x0080 | −128 | 0xff80 | 0xffffff80 |
| 0x0180 | −128 | 0xff80 | 0xffffff80 |
| 0xcdfe | −2 | 0xfffe | 0xfffffffe |
| 0xffff | −1 | 0xffff | 0xffffffff |

The 0xff7f and 0x0080 cases distinguish bit-7 sign extension from an
incorrect bit-15 sign extension. Bits above the low byte do not supply
an additional sign or magnitude.

For the ordinary-GPR form of these pairs, cat1 requires normal source
form, no source or destination relative addressing, and the established
zero reserved bits.
LAST remains permitted at bit 10 and is removed from the source index.
Constant forms are not admitted. Each actual repeated
source and destination must be an ordinary index below 192 and fit the
configured half/full footprint. This also rejects a0, p0 and shared
register indices for the new pairs. Old type-0-through-5 paths retain
their existing source/special-register rules.

Repeat and SRC_R retain the existing loop. Each iteration reads the
current temporary `next` state and then writes that iteration's result.
Thus a later repeat can observe a register alias changed by an earlier
iteration. The instruction is not changed into an all-sources snapshot.
The existing outer step commits `next` only after the entire instruction
succeeds. A later footprint or index error therefore commits no partial
GPR, PC or executed-instruction change. Sticky fault reporting is retained.

## Canonical immediate source: exact finite admission

The second form uses source type 6, destination type 4 or 5, and source
form bits 53..54 equal to 2. Its 32-bit encoded literal is accepted only
when it is in 0..255. Repeat (40..41), SRC_R (43), destination-relative
(49) and rounding (55..56) must all be zero. The destination must be an
ordinary index below 192 and fit the actual half/full footprint. No
source GPR is read or checked for this form.

This is a supported subset, not a statement that values above 255 or
other immediate forms are illegal in hardware. The XML defines a
32-bit immediate field. The narrow range follows the exact emitter
path below and avoids extending this slice to unproved high bits.

* `ir3_compiler_nir.c` lines 3421–3429 passes `value.u8` into
  `create_immed_typed(..., TYPE_U8)`; `ir3.h` lines 2525–2535 gives
  that instruction matching U8 types and IMMED/HALF source flags.
* The signed COV builder at `ir3.h` lines 2630–2643 keeps source 6 and
  destination 4/5. `ir3_cp.c` lines 328–340 and 423–459 can fold a
  same-type immediate producer into that COV after the real flags and
  immediate validators accept it.
* `ir3.c` lines 1400–1427 accepts IMMED for ordinary cat1, and
  lines 1642–1645 accepts MOV immediates. `ir3_validate.c` lines
  196–198 and 357–362 retains the operand type/HALF checks.
  `ir3_compiler_nir.c` lines 5770 and 5786 invokes the actual CP pass.
* The unsigned-only immediate rewrite in `ir3_cp.c` lines 542–557
  does not match S16/S32 destinations. `encode.c` lines 67–80 selects
  MOV_IMMED and lines 121–124 returns the literal unchanged.
* `ir3-cat1.xml` lines 163–211 and 258–268 maps that literal into
  bits 0..31 with form 2. Its note about immediate SRC_R concerns a mova
  hazard, not normal repeat; this slice keeps that bit zero.

The existing signed-low-byte conversion computes the result. It does
not use the literal as a half-register index: a split bank with no
half-register footprint can still produce an S32 destination. S16
destinations continue to require an available destination half.

The normal-GPR path retains its LAST/repeat/SRC_R and sequential
temporary-state behavior. Other old conversion types retain their
existing immediate handling. Packed half constants remain rejected
by `read_source()`; this admission does not touch its layout guard.
No U8_32, unsigned U8 COV, relative addressing or byte load is added.

## Actual SP bank configuration and the 16-word program

The owned test programs the real SP control register through the existing
SQE register stream. It does not change a host flag to simulate the bank.

In the fixed parent, `hw/display/qcom-adreno-sp.c` lines 215 and 235–239
decodes merged bit 31, full vec4 count at bits 7–12 and half vec4 count
at bits 1–6; lines 325–326 calls
`adreno_ir3_configure_registers()`. The latter in
`hw/display/qcom-adreno-ir3.c` multiplies by four and applies the existing
192-register cap.

| Actual SP CS CTRL0 value | Merged | Full registers in model | Half registers in model |
|---|---|---:|---:|
| 0x80001000 | yes | 128 | 192, after existing cap |
| 0x00001020 | no | 128 | 64 separate halves |
| 0x00001000 | no | 128 | 0 halves, canonical-immediate case |

The unchanged C SP test checks decoded counts for the original first
two layouts. The added IR3 C group separately checks a zero-half layout.
The owned QEMU test checks the actual register readback and resulting
shader behavior; its report labels derived counts as expected, not as a
second hidden state observation. The first two layouts make half48 and
half49 available. The new layout intentionally has no such halves.

The two input workgroups each load four halfwords with the established
U16 LDIB through a plain R32 descriptor. Descriptor element size stays
four bytes, start remains 13 texels (52 bytes), and the view remains
16 bytes. LDIB coordinate is a full register and its components remain
two bytes. No resolver mode or descriptor permission is added.

The owned shader is exactly one 128-byte load unit:

| PC | Literal word | Meaning |
|---:|---|---|
| 0 | 200cc004000000d4 | Group x to full4 |
| 1 | 5610000420040004 | Halfword coordinate = group x × 4 |
| 2 | c02406200461b100 | LDIB U16 × 4 into half32–35, full4 coordinate, descriptor 3 |
| 3 | 2019003000000020 | New U8-to-S16 half48 from half32 |
| 4 | 2011400800000030 | Existing S16-to-S32 full8 from half48 |
| 5 | 2019003100000021 | New U8-to-S16 half49 from half33 |
| 6 | 2011400900000031 | Existing S16-to-S32 full9 from half49 |
| 7 | 2019400a00000022 | New U8-to-S32 full10 from half34 |
| 8 | 2019400b00000023 | New U8-to-S32 full11 from half35 |
| 9 | 204cc00c00000000 OR output.low | Output VA low DWORD to full12 |
| 10 | 204cc00d00000000 OR output.high | Output VA high DWORD to full13 |
| 11 | 200cc00e000000d4 | Group x to full14 |
| 12 | 5610000e2010000e | Output byte displacement = group x × 16 |
| 13 | 4210000c000e000c | Add byte displacement to output low DWORD |
| 14 | c0c6190004800010 | Existing U32 STG of full8–11 through full12/13 |
| 15 | 0300000000000000 | End |

When merged, half32–35 occupy full16/17 and half48/49 occupy full24.
They do not overwrite full4, full8–11, full12/13 or full14.
The first two components take the new S16 route followed by the existing
S16-to-S32 route; the other two take the new S32 route directly. There is
no ADD to the loaded values.

Input halves are
`a500 ff7f 0080 ffff ab01 cdfe 0180 8001`.
The independent expected signed DWORDs are
`0, 127, -128, -1, 1, -2, -128, 1`.
Their little-endian output is:

```text
000000007f00000080ffffffffffffff01000000feffffff80ffffff01000000
```

The negative case changes only word 3's destination-type field to U16,
producing `2018803000000020`. That pair remains unsupported. It is not
a page fault case: all the same descriptor/input mappings remain valid.

### Additional literal-only workgroup

The added `canonical-immediate-split` case selects actual CTRL0 0x1000.
It executes the following eleven words per workgroup and pads the shader
fetch unit with five zeros after END. Those padding words do not execute.

| PC | Literal word | Meaning |
|---:|---|---|
| 0 | 2059400800000000 | U8 immediate 0 to S32 full8 |
| 1 | 205940090000007f | U8 immediate 127 to S32 full9 |
| 2 | 2059400a00000080 | U8 immediate 128 to S32 full10: −128 |
| 3 | 2059400b000000ff | U8 immediate 255 to S32 full11: −1 |
| 4 | 204cc00c00000000 OR output.low | Output low DWORD to full12 |
| 5 | 204cc00d00000000 OR output.high | Output high DWORD to full13 |
| 6 | 200cc00e000000d4 | Group x to full14 |
| 7 | 5610000e2010000e | Group x × 16 output bytes |
| 8 | 4210000c000e000c | Add output displacement |
| 9 | c0c6190004800010 | Existing U32 STG of full8–11 |
| 10 | 0300000000000000 | End |

There is no LDIB or source-half scratch in this branch. Full8–11 results,
full12/13 output address and full14 displacement are distinct. Two groups
produce `0,127,-128,-1` twice, in 22 executed instructions, zero payload
bytes read and 32 bytes written. The old descriptor/input pages are still
authored and retained unchanged, but do not substitute for literals.

```text
000000007f00000080ffffffffffffff000000007f00000080ffffffffffffff
```

The existing three cases take their prior shader and outcome branches.
The shared configuration helper has one additional mode, the shader has
one early literal branch, and result checking has one additional success
branch. No existing case or check is removed.

## Authored checks and finite expected results

The parent has 42 IR3 groups and 24 SP groups. Its old immediate128
unsupported example, word `2059002000000080`, is deliberately moved
to a positive case. That one negative-table entry becomes immediate256,
`2059002000000100`, preserving a rejection at the new subset boundary.
Apart from this literal and its comment, all parent IR3 group bodies
and their invocation order are unchanged. The SP C test is unchanged.

The preceding ordinary-GPR slice supplied two IR3 groups:

1. `signed_byte_cov_values_and_aliases` checks signed values with
   deliberately conflicting high bytes in both register banks and
   both destination widths, even/odd source and destination halves,
   LAST, unchanged siblings and true merged source/destination aliases.
2. `signed_byte_cov_scope_and_repeat` checks SRC_R disabled/enabled,
   repeated S16/S32 destinations, sequential half/full alias effects,
   the configured footprint and architectural index limit, late-repeat
   failure without partial commit, and rejected forms/types/special
   registers. It continues to use the real public step function.

One SP group, `signed_byte_cov_dispatch`, exercises the real descriptor
resolver and load/COV/store chain in merged and separate banks, then the
single U8-to-U16 denial. It checks the actual decoded counts, input
preservation, scratch halves, success counts and fault noncommit.
A single new group, `signed_byte_cov_canonical_immediates`, covers both
destination widths and banks, even/odd half siblings, the exact prior
128 word as a success, boundary footprints, full-valid/half-zero success,
half-zero destination failure, and noncanonical literal/flags/types or
special destinations. The authored totals are now 43 IR3 / 24 SP groups.

The owned test now specifies four actual QEMU processes and 13 named
checks per case, 52 checks in total. The original three cases keep their
prior paths and 39 checks, including the corrected non-DMA CP assertion. It supplies all input bytes, guards,
page tables, AFUC and IR3; output bytes come from actual SP stores.
All input pages use the existing read-only user mappings. Input pages,
descriptor pages, page tables, shader, AFUC and shadow are compared
after dispatch. All output bytes outside the intended 32 bytes remain
guarded.

| Case | SP CTRL0 | Successful instructions | Successful payload reads | Writes | Completed dispatches / invocations | SP faults / DMA faults |
|---|---|---:|---:|---:|---|---|
| merged-signed | 0x80001000 | 32 | 16 B | 32 B | 1 / 2 | 0 / 0 |
| unmerged-signed | 0x00001020 | 32 | 16 B | 32 B | 1 / 2 | 0 / 0 |
| unsigned-pair-denied | 0x80001000 | 3 | 8 B | 0 B | 0 / 0 | 1 / 0 |
| canonical-immediate-split | 0x00001000 | 22 | 0 B | 32 B | 1 / 2 | 0 / 0 |

The denied case retains the three already completed instructions
(group move, coordinate multiply, LDIB), faults before committing the
first COV, publishes no output, and remains stopped on an additional
bounded step. CP/RBBM error-status checks are separate from CPU interrupt
delivery. For this non-DMA encoding denial, the board first records
CP_HW_FAULT (bit 2); the failed GPU register write then faults the SQE,
whose return records CP_UCODE_ERROR (bit 1). The status is their OR,
0x6, rather than the DMA AHB-error bit 5. Both layers retain RBBM bit 9
and busy state; the SQE stops on the failed dispatch write before the
success events and final wait. The bounded stdout includes the already
captured CP/RBBM/busy values for checking this contract in an actual run.
Descriptor DMA is not counted as a payload read or described as a new
single-DMA guarantee.

The initial ordinary CI attempt for
`b37676f4d9b0dfe5a64fbb051bb54e786e0107ff` failed the joint
CP/RBBM/busy/PC assertion in `unsigned-pair-denied`. Its finite stdout
did not print the captured CP interrupt, RBBM interrupt or busy values.
Consequently 0x6 above is a source-derived expectation, not an observed
status value from that attempt. The corrected run must check the actual
captured values; this source fix does not claim that it has passed.

The sequences, counts and expected outputs remain test assertions.
This canonical-immediate extension has not been executed during authoring.

## Source closure, workflow and report budgets

This increment changes six existing leaves: IR3 C, its header, the IR3
C test, the signed-byte owned test, this document and the existing
`tb371fc-adreno-ldib.yml`. It changes no SP C test, SP production file
or model state and adds no file.

The existing owned capture still extends the actual 45-file U16 LDIB
source inventory with the signed-byte test and this document: 47 files.
The workflow separately captures and rechecks the unchanged inventory
shapes for U16 LDIB (45), U16 STIB (43), original LDIB (41), local atomic
(38), LDL (35) and ROQ (25). Each older report is compared to its own
before-capture, never to the new 47-file map. The maps are of this
selected source tree; they are not claimed to match historical binaries.

All twelve parent command tuples and their time limits remain literal
and in order. The added case uses the existing 300-second owned COV
command. The four 30-second C commands and eight 300-second owned commands
have a total command
ceiling of 2520 seconds; the execution step is 44 minutes and the job
55 minutes. Each new case additionally uses a 60-second boundary and at
most 32 SQE polls. There is no retry, dispatch trigger or host graphics
forwarding.

The same five complete host ELFs are captured before execution and
rechecked afterward: system QEMU, IR3, SP, ROQ/MRB and register-stream
tests. Each stream is limited to 64 KiB; each complete owned report,
including all cases, source captures and final retention, is limited
to 128 KiB after pretty JSON serialization plus its final newline.
The complete CI result retains its 64 KiB bound. The final summary
checks the new exact case names, bank controls, counts, signed output,
denial state, process exits, unique named checks and all false scope
qualifications. Existing suites and their fact shapes remain required.

No OEM firmware, physical GPU, host Vulkan/Metal/GPU execution, Linux
GPU-driver boot, renderer, general PM4 compute handler or CPU interrupt
delivery is qualified. No direct unsigned U8 COV, byte global load,
special-register conversion or physical signed-conversion claim is
added. Existing parent memory-fault matrices remain the regression
coverage for those already implemented paths; this test does not
duplicate them or extend their semantics.
