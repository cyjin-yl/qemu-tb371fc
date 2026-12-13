# A650 ordinary-half SEL.B16 native slice

## Scope and provenance

This slice adds normal cat3 `SEL.B16` for three ordinary half-register sources
and an ordinary half-register destination. It completes a real half comparison
and selection path in fixed Mesa. The implementation parent is
`4c58b002cb7cb0398d0e1863a913196d4549e894`, tree
`d262cadc31df0ab2cdbe00a840c703c74780b44a`, in
`cyjin-yl/qemu-tb371fc`.

The new literals below are independently authored from the fixed ISA fields.
They are not machine code captured from a Mesa compilation, a device, or
firmware. The native tests exercise the existing CPU IR3 and SP interfaces.
This document specifies their expected results; it does not record a run of
the new tests. This slice does not add an owned QEMU case or change an owned
runner.

All primary compiler and ISA references are from
[`chaotic-cx/mesa-mirror@4a433b82f7c88ebecda1af6b1da69440b2a6ceb4`](https://github.com/chaotic-cx/mesa-mirror/tree/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4).
The complete source identities, measured as UTF-8 bytes and physical LF bytes,
are:

| Fixed primary path | Bytes | LF | SHA-256 |
| --- | ---: | ---: | --- |
| `src/compiler/nir/nir_opcodes.py` | 68588 | 1729 | `3ec7022e240fe9eb7e8febb8735f006ae3c85092262a2d443e7b9ccde88c0599` |
| `src/freedreno/ir3/ir3_compiler.c` | 14350 | 378 | `65b571118c6053b3518da289c71fdd75d8b494c7950124b4328a582fa7b732e8` |
| `src/freedreno/ir3/ir3_context.h` | 10926 | 293 | `23c2b7de5c19bc411f175250233852c100c9590b2249857ea7bb881b7adab5ec` |
| `src/freedreno/ir3/ir3_compiler_nir.c` | 201727 | 6048 | `7e71c09196e0f4207f07fcb0ad271a12db6ccb80ee6a45561a31f12043845160` |
| `src/freedreno/ir3/ir3_context.c` | 22090 | 696 | `9632df829ba4e64641096d97e8aaa33d5c0b03ce3232a3a91282222486d8b6a8` |
| `src/freedreno/ir3/ir3.c` | 51696 | 1718 | `76c63940f48b30a3a90e8a86defe8b6acfee6fb1b7a5a4c3d2cfd4d09a543505` |
| `src/freedreno/ir3/ir3.h` | 104213 | 3320 | `96e208fc69b938cab110c104a6ab2c11d72aab33dde077fc4df91e2b1a56649c` |
| `src/freedreno/isa/ir3-cat3.xml` | 14716 | 467 | `32f3d16738474e37347c7e9a5c5d5cd445675fc8ea61dad60ac25e0dc728b5a8` |

These are source references in this document. They are not extra files in the
runtime selected-source inventory.

## Actual compiler path and independent semantics

A dynamic expression such as `(s16(x) < s16(y)) ? u16(a) : u16(b)`, with
independent runtime arms, has a direct compiler path to half selection:

1. [`nir_opcodes.py:1057-1070`](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/compiler/nir/nir_opcodes.py#L1057)
   defines `bcsel` and `icsel_eqz` selection semantics.
2. [`ir3_compiler.c:103-104,315,353-357`](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3_compiler.c#L103)
   enables 16-bit integer conditional select, uses `TYPE_U16` for booleans on
   gen5 and later, and normally enables 16-bit ALU support on those generations.
   [`ir3_context.h:281-290`](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3_context.h#L281)
   maps a NIR one-bit boolean to that configured width.
3. [`ir3_compiler_nir.c:934-1012`](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3_compiler_nir.c#L934)
   emits the signed comparison, matches the condition precision to the two
   arms, swaps the arms for `icsel_eqz`, and emits `SEL_B16` for half arms.
   All three source modifier arguments of that emitted select are zero.
4. [`ir3_context.c:294-305`](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3_context.c#L294)
   marks definitions of at most 16 bits as half and fixes source precision.
   [`ir3.c:1247-1264`](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3.c#L1247)
   and `ir3.h:1337-1343` select the corresponding half opcode.

The resulting select operation is:

```text
half_dst = half_src2 != 0 ? half_src1 : half_src3
```

Both data arms are raw 16-bit patterns. There is no signed, unsigned, or floating
conversion inside the select. `icsel_eqz` supplies an integer condition directly
and swaps its arms; `ir3.c:1685-1696` preserves nonzero-ness when simplifying a
condition. Therefore testing only bit zero would be wrong for values such as
`0x0002` or `0x8000`. The comparison in the composed fixture produces zero or
one, consistent with `ir3.h:1883-1892`.

The fixed emitter proves this lowering path, not a particular final register
allocation or that every source expression survives all optimizations in this
shape. No compiler invocation or captured half-select disassembly is claimed
here.

## Encoding and implementation boundary

[`ir3-cat3.xml:41-170,254-257`](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/isa/ir3-cat3.xml#L41)
defines the fields and derives `FULL=false` for normal opcode 8.

| Field | Accepted interpretation in this slice |
| --- | --- |
| Category `[63:61]`, opcode `[58:55]`, selector bit 13 | Category 3, opcode 8, normal selector 0 |
| Source precision | Half for all three operands, derived from opcode 8 |
| `DST_CONV` bit 46 | Zero; the destination is also half |
| `SAT` bit 42 | Zero; this is SAT in the normal encoding |
| Source modifiers | `SRC1_NEG=14`, `SRC2_NEG=30`, `SRC3_NEG=31`, all zero |
| Source 1 / source 3 | Ordinary mode `[12:11]=00` / `[28:27]=00`; eight-bit register index |
| Source 1 / source 3 reserved bits | `[9:8]` / `[25:24]` must be zero |
| LAST | Bit 10 of each encoded arm is a lifetime hint, not an index bit |
| Source 2 / destination | Register indices `[54:47]` / `[39:32]` |
| Repeat and source increments | Repeat `[41:40]`; source R bits 43, 15, 29 |
| Architectural bounds | All sources and destination, including repeat endpoints, are below 192 |
| Actual allocation | Existing half-bank allocation checked as each operand is read or written |

`ir3.h:1765-1802` permits no source modifier for `SEL_B16`.
`ir3.h:1814-1870` does not define a foldable output conversion for it; the
opposite-width destination form remains outside this slice. Normal cat3
constant and relative modes, special/shared operands, and their repeated spans
remain unsupported. Normal cat3 does not provide the alternate immediate
encoding. Source-encoding reserved bits retain `BAD_ENCODING`; an ordinary
register beyond the configured allocation retains `BAD_REGISTER`.
Other excluded forms return `UNSUPPORTED`.

The decoder routes bit-13 alternate instructions first. Normal opcode 8 then
uses a small separate half-select function. The previous normal full32 cat3
body remains unchanged. In particular, alternate opcode 8 remains SHRM, where
bit 42 has a different meaning, and normal opcode 9 remains SEL.B32.

All three operands are read before the destination write, including the arm
that the condition does not choose. Reads and writes use the existing merged
or separate half-register helpers. No feature flag, new scheduling state, or
generic instruction framework is introduced.

Repeat iteration `i` reads sources at `srcN + RN*i` and writes `dst+i`.
Architectural span checks happen before any iteration; actual allocation is
checked within each iteration. Reads see prior staged writes from the same
instruction. If a later allocation check fails, the existing `next` transaction
discards the instruction's register writes. Earlier completed instructions
remain committed, while the fault status and offending word are retained.

## Native IR3 tests and the obsolete negative

One group is appended after the previous 46 groups. It covers both bank modes:

- Conditions `0,1,2,0x8000,0xffff`, bit-preserving data arms, and neighboring
  half values.
- Destination aliases of each source with both true and false conditions.
- LAST hints, exact ordinary index 191, repeat lengths zero through three,
  no source increment, every independent source increment, and all three.
- A sequential alias literal `6400810100040000`: starting with
  `h0=0,h1=1,h3=0xc0de,h4=0xbeef`, iteration zero writes `h1=0`;
  iteration one must reread that zero and write `h2=0xbeef`.
- Thirty-seven denial forms per bank: SAT, conversion, all three modifiers,
  constant/relative/nonordinary modes, special/shared indices, four repeated
  architectural crossings, four reserved-bit forms, four allocation failures on
  the first iteration, and four late allocation failures.
- An out-of-allocation unselected true arm with a zero condition, and an
  out-of-allocation unselected false arm with a nonzero condition.
- Complete register-array preservation on failure, no scalar request or shared
  write, terminal fault behavior, and preservation of an earlier half move.

There is one intentional correction in the previous alternate-cat3 negative
table. `6400800400020000` is a legal normal
`h4 = h1 != 0 ? h0 : h2` select. That old negative becomes
`6400c00400020000`, changing only DST_CONV bit 46 and retaining its
`UNSUPPORTED` expectation. The original word is explicitly tested as a new
positive. All other previous IR3 group text and ordering are preserved; no
artificial rejection keeps the obsolete test passing.

The eight-half allocation cases place a successful half move before the select.
In the four late cases the first iteration can change a destination and a later
source or destination reaches index 8. Both banks must retain the pre-select
arrays and the earlier `h6=0x1234`, with the PC and executed count still at one.
These cases exercise rollback after a staged prefix rather than merely an
up-front range rejection.

## Native SP composed program

One group is appended after the previous 27 SP groups, whose text and ordering
are unchanged. It uses the existing fixture, callbacks, descriptor decoder,
group scheduling, register configuration, and global storage path.

Two one-lane workgroups read four U16 values each through descriptor 0, a plain
R32 view with start 3 and four texels. The descriptor uses four-byte texels;
the load coordinate uses two-byte U16 units. Input occupies
`DATA_VA+[76,92)`; output occupies `DATA_VA+[96,128)`.
The fixture permits reads on descriptor/input bytes `[0,96)` and writes on
output bytes `[96,128)`. Those are native callback permissions, not new SMMU
mapping semantics.

Merged control is `0x80001000`, with 128 full and 192 addressable half
registers. Separate-bank control is `0x1020`, with 128 full and 64 half
registers. `0x1000` would allocate zero separate half registers and would
fail the earlier load.

| PC | Complete 64-bit word | Purpose |
| ---: | --- | --- |
| 0 | `200cc004000000d4` | Group x to full4 |
| 1 | `5610000420040004` | Group x times four halfword coordinates |
| 2 | `c02400200461b100` | LDIB.U16.4 to half32..35 |
| 3 | `42a0002400210020` | CMPS.S.lt half36, half32, half33 |
| 4 | `6412002500230022` | SEL.B16 half37, half34, half36, half35 |
| 5 | `2008c00800000025` | COV.U16U32 selected value to full8 |
| 6 | `2008c00900000024` | COV.U16U32 condition to full9 |
| 7 | `2008c00a00000022` | COV.U16U32 true arm to full10 |
| 8 | `2008c00b00000023` | COV.U16U32 false arm to full11 |
| 9 | `204cc00c67890060` | Output pointer low, DATA_VA + 96 |
| 10 | `204cc00d00000005` | Output pointer high |
| 11 | `200cc00e000000d4` | Group x to full14 |
| 12 | `5610000e2010000e` | Output displacement, group x times 16 bytes |
| 13 | `4210000c000e000c` | Add output displacement to full12 |
| 14 | `c0c6190004800010` | STG.U32 full8..11 |
| 15 | `0300000000000000` | END |

The complete program is exactly 16 words, 128 bytes, matching one instruction
fetch unit. The test checks the fetch address and size. In merged mode,
half32..37 occupy full16..18, disjoint from output full8..11 and pointer
full12..14. Half36 and half37 share full18. Reading half36 through COV after
writing half37 checks preservation of the neighboring condition bits.

| Group | Input half values `x,y,a,b` | Signed comparison | Output DWORDs `selected,condition,a,b` |
| ---: | --- | --- | --- |
| 0 | `8000,0001,8001,00ab` | -32768 < 1, true | `00008001,00000001,00008001,000000ab` |
| 1 | `7fff,ffff,1234,ffff` | 32767 < -1, false | `0000ffff,00000000,00001234,0000ffff` |

The independent expected 32 output bytes, little endian, are:

```text
018000000100000001800000ab000000ffff00000000000034120000ffff0000
```

Expected complete dispatch counters are 32 instructions, 16 payload bytes
read, and 32 bytes written, with two completed groups and invocations.
Descriptor callback reads are counted separately from payload-byte totals.

Eleven first-select denial forms are tested in each bank: SAT, DST_CONV, each
source modifier, source-1 constant mode, source-3 relative mode, each source
using a shared/special index, and a shared destination. Each faults before
PC 4 executes: four completed instructions, eight payload bytes read, zero
stores or written bytes, and no second group acquired. Native SP status is
IR3 fault with underlying `UNSUPPORTED`, offending word and PC 4. The
comparison and load remain committed; half37 retains its initial bits.
All 128 data bytes must stay unchanged. A later step preserves the terminal
fault without replaying reads or writes. These are native interface
assertions, not claims that an owned QOM interface exposes the IR3 PC or enum.

## Existing workflow contract

The existing LDIB workflow uses the dedicated push selector
`codex/adreno-sel-b16-20261213-847964cc`. Its expected native summaries become
47 IR3 groups and 28 SP groups. It retains the original 12 command tuples,
all command timeouts, five executable identities, 128 KiB owned report limits,
64 KiB printed-output/result limits, and the established build and retention
steps.

The old 47-file COV snapshot remains independent. Its existing extended map
adds only this document, growing from 50 to 51 selected source files; the four
extra documents are CLZ.S, alternate cat3 bitwise, IMUL, and SEL.B16.
Existing owned LDIB ten-case/120-check and independent IMUL three-case/36-check
gates remain unchanged, as do all other owned reports and predicates.
No CLI, capture framework, source reader, deadline, or owned program is added.

This native slice establishes a bounded authored oracle for compiler-reachable
half selection. It does not establish physical GPU behavior, arbitrary output
conversion, unsupported modifiers or addressing forms, Mesa-captured register
allocation, a new board-level half-select execution, renderer completeness, or
Linux GPU boot qualification.
