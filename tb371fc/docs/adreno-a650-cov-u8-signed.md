# A650 ordinary-GPR signed low-byte COV

This slice adds two finite conversion pairs to the software IR3 executor:
encoded source type 6 (Mesa `TYPE_U8`) to destination type 4 (`S16`) or
5 (`S32`). It interprets bit 7 as the sign and ignores bits 8 through 15
of the source half register. The implementation is restricted to normal
ordinary-GPR cat1 operands. It does not add byte memory loads, unsigned
byte conversion, special-register conversions or a new GPU backend.

The fixed parent is
`077c26e8ab681a3fb72e8757b4b1ab54e833228c`, tree
`81a2a720c4f042d052767cdba7c3185008ae2375`. That tree already implements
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

The compiler chain establishes a useful instruction family and signed
interpretation. It does not establish all possible constant, relative,
shared or special-register forms. Those remain rejected for the new pair.

## Production boundary and state semantics

Only `convert()` and `cat1()` in
`hw/display/qcom-adreno-ir3.c` change. The header documents this scope;
the SP resolver, SP state layout, DMA callbacks, descriptor support and
board are unchanged.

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

For these two new pairs, cat1 requires normal source form, no source or
destination relative addressing, and the established zero reserved bits.
LAST remains permitted at bit 10 and is removed from the source index.
Immediate and constant forms are not admitted. Each actual repeated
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

The C SP test checks those actual decoded counts. The owned QEMU test
checks the actual register readback and the resulting shader behavior;
its report labels the derived counts as expected, not as a second hidden
state observation. Both configurations make half48 and half49 available.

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

## Authored checks and finite expected results

The old 40 IR3 groups and 23 SP groups retain all function bodies and
their relative invocation order byte for byte. There is no replaced
old unsupported example in this slice.

Two IR3 groups are appended:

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
The authored standalone totals are therefore 42 IR3 / 24 SP groups.

The new owned test uses three actual QEMU processes and 13 named checks
per case, 39 checks in total. It supplies all input bytes, guards,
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

The 16-word sequence, counts and expected output are test assertions,
not a claim that this unexecuted source candidate already passed them.

## Source closure, workflow and report budgets

Seven leaves comprise this slice: IR3 C, its header, the existing IR3 and
SP C tests, the new owned test, this document and the existing
`tb371fc-adreno-ldib.yml`. No SP production file or model state changes.

The new owned capture extends the actual 45-file U16 LDIB source
inventory with its own test and this document, giving 47 files.
The workflow separately captures and rechecks the unchanged inventory
shapes for U16 LDIB (45), U16 STIB (43), original LDIB (41), local atomic
(38), LDL (35) and ROQ (25). Each older report is compared to its own
before-capture, never to the new 47-file map. The maps are of this
selected source tree; they are not claimed to match historical binaries.

All old eleven command tuples and their time limits remain literal and
in order. One 300-second owned COV command is inserted. The four 30-second
C commands and eight 300-second owned commands have a total command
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
