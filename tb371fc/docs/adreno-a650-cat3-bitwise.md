# A650 ordinary full32 alternate cat3 bitwise operations

This slice implements SHRM, SHLM, SHRG, SHLG and ANDG for ordinary full32
GPR inputs and outputs. It closes one compiler-generated family of fused
shift/bitwise expressions. The fixed parent is
`3321d5a90bda0e6ff3c5fc7dc4b98f205fee374f`.

The new instruction literals are independently authored from the fixed ISA
fields. They are not captured Mesa machine code and are not a device trace.
The tests specify functional model results and failure boundaries; this
document does not claim that a candidate has been executed.

## Fixed public source contract

The primary source is
[chaotic-cx/mesa-mirror at 4a433b82f7c88ebecda1af6b1da69440b2a6ceb4](https://github.com/chaotic-cx/mesa-mirror/tree/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4).

| Source | Blob identity | Relevant contract |
| --- | --- | --- |
| `src/freedreno/ir3/ir3_nir_triop_bitwise.py` | `c6e8888a691dc9437e0eb408ddf988c83c731c21` | Lines 9-14 contain all five actual fusion rules. |
| `src/freedreno/ir3/ir3_context.c` | `a590749a8a6e4b06a9171e7b710421edb43fcf54` | Lines 100-107 call the pass after the final ordinary algebraic optimization. |
| `src/freedreno/ir3/ir3_compiler.c` | `ee9a101acffbb2f18fe1f9fcedf342eef1dbe3ca` | Line 317 enables bitwise triops for generation 5 and later. |
| `src/compiler/nir/nir_search_helpers.h` | `e45a78f06f178e36a7bc24fa0daf6aa459d20f0c` | Lines 653-686 require all uses of the intermediate to have the relevant ALU opcode, not a single consumer. |
| `src/freedreno/ir3/ir3_compiler_nir.c` | `4cc32be3848d7757612bb1fe2f5bf6d581761f51` | Lines 911-932 emit all five operations; shifted expressions place the shift in ISA src1 and value in src2. |
| `src/compiler/nir/nir_opcodes.py` | `ad73d75b000cecb6999c75020b75b0baaed21d61` | Lines 1275-1283 specify unsigned results and low-bit shift masking. |
| `src/freedreno/isa/ir3-cat3.xml` | `457d14bacfaedaa97f0768dfe6f384b66cc0ae7e` | Lines 41-53, 102-134, 174-212 and 294-332 specify direct GPR fields, alternate layout and the five formulas. |

The compiler gate includes A650's generation 6. The alternate ISA bitset
explicitly has minimum generation 600. This slice does not infer a5xx
encoding support from the compiler's broader generation gate.

The
[fusion table](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3_nir_triop_bitwise.py#L9)
and
[actual pass call](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3_context.c#L100)
establish the following source paths:

| Dynamic NIR expression | Fused NIR | IR3 operation |
| --- | --- | --- |
| logical right shift followed by AND | `shrm_ir3` | SHRM |
| left shift followed by AND | `shlm_ir3` | SHLM |
| logical right shift followed by OR | `shrg_ir3` | SHRG |
| left shift followed by OR | `shlg_ir3` | SHLG |
| AND followed by OR | `andg_ir3` | ANDG |

The shifted/AND intermediate must have only users of the rule's indicated
outer ALU opcode. There may be multiple such users. Per-invocation dynamic
32-bit inputs provide a natural ordinary GPR path: emitter lines 577-614
choose shared inputs according to divergence, and the INSTR3S builder in
`ir3.h:2776-2808` propagates a shared destination only when all three inputs
are shared. This implementation does not expand the shared path.

Unsigned GLSL bitfield extraction also reaches the right-shift/AND shape.
[glsl_to_nir.cpp:2463](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/compiler/glsl/glsl_to_nir.cpp#L2463)
emits `ubitfield_extract`; the IR3 options enable its lowering and do not
enable `has_bfe`.
[nir_opt_algebraic.py:2480](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/compiler/nir/nir_opt_algebraic.py#L2480)
builds logical right shift followed by a width-dependent mask. The width-32
mask is all ones; the other mask is built with a left shift and subtraction.
The late fusion can then emit SHRM. This is a source-level compilation
argument, not a claim that this document contains a captured shader.

Existing full32 integer comparisons emit CMPS.S/U, boolean-width conversion
emits ABSNEG.S, and full32 selection uses SEL_B32 with the existing condition
conversion. Signed 32-bit extraction lowers through shifts and select.
Those paths do not require adding CMPV or a new direct BFE operation in this
slice. Half-precision selection is not qualified by this observation.

## Exact accepted encoding and result

The parent rejects every cat3 instruction with bit13 set. It interprets
bit42 as SAT for normal cat3. Alternate cat3 instead uses bit42 as FULL and
has SAT fixed false in the ISA. The implementation separates this layout
before normal cat3 opcode and SAT handling.

| Field | Accepted value or interpretation |
| --- | --- |
| category bits61:63 | 3 |
| alternate bit13 | 1 |
| opcode bits55:58 | 8 SHRM, 9 SHLM, 10 SHRG, 11 SHLG, 12 ANDG |
| FULL bit42 | 1 |
| DST_CONV bit46 | 0 |
| source modifiers bits14,30,31 | All zero |
| src1 bits0:12; src3 bits16:28 | Direct GPR mode, each local bits11:12 zero |
| source reserved bits8:9 | Zero; a nonzero reserved field is BAD_ENCODING |
| LAST, local bit10 in src1/src3 | Allowed lifetime hint, excluded from register index |
| src2 bits47:54 | Direct ordinary full32 register index |
| destination bits32:39 | Ordinary full32 register index |
| repeat bits40:41 | 0 through 3, destination increments each iteration |
| SRC1_R43, SRC2_R15, SRC3_R29 | Independently increment their corresponding sources |

The three source spans and the destination span must stay within component
indices 0 through 191 (r0.x through r47.w), including every repeat iteration.
A span entering shared or special registers is UNSUPPORTED before writes.
Actual allocation is still checked through the existing register accessors:
a missing ordinary register is BAD_REGISTER, and a late allocation failure
does not commit any earlier iteration. Repeated aliases read the staged
state produced by earlier iterations, as in existing cat3 operations.

Let a, b and c be the unsigned 32-bit ISA src1, src2 and src3 values. The
source contract is
[nir_opcodes.py:1275](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/compiler/nir/nir_opcodes.py#L1275)
together with
[ir3-cat3.xml:294](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/isa/ir3-cat3.xml#L294).

| Operation | Result, with k = a & 31 |
| --- | --- |
| SHRM | logical-right-shift b by k, then AND c |
| SHLM | left-shift b by k, retain 32 bits, then AND c |
| SHRG | logical-right-shift b by k, then OR c |
| SHLG | left-shift b by k, retain 32 bits, then OR c |
| ANDG | (b AND a) OR c, using all 32 bits of a |

There is no sentinel result. Zero and all-ones are ordinary data. Shift
amounts 32, 33 and UINT32_MAX are unit-tested against the fixed NIR low-five-bit
contract; this is not a statement that GLSL or SPIR-V defines arbitrary
oversized shifts.

Half, destination conversion, source modifiers, immediate, relative and
special/shared-register forms remain unsupported. Alternate mode has
immediate encoding where normal cat3 has a plain constant slot; the normal
constant decoder is not reused. `ir3_cat3_absneg()` in fixed
`ir3.h:1767-1802` permits no source modifiers for this family. Normal opcode9
continues to mean SEL_B32; only alternate opcode9 means SHLM.

Existing scheduling annotations are not given new timing semantics. The
cat2-only shared-destination request and scalar-release paths are unchanged.

## Independent instruction and arithmetic fixtures

`alternate_cat3_bitwise_full32()` appends one IR3 group after all 44 previous
groups. Its five main literals target component4 from components0,1,2:

| Operation | ISA-authored uint64 literal |
| --- | --- |
| SHRM | `6400840400022000` |
| SHLM | `6480840400022000` |
| SHRG | `6500840400022000` |
| SHLG | `6580840400022000` |
| ANDG | `6600840400022000` |

Eight independently specified input/result rows cover signed-looking bit
patterns, zero, all ones, shift 0/31, shift 32/33/UINT32_MAX, left-shift truncation
and an ANDG mask whose upper bits matter. Each row runs all five operations
in split and merged modes. Additional literals cover both LAST hints,
rpt3/all source increments, each independent SRC_R, fixed sources at index 191,
destination 191, sequential repeat aliasing and the normal SEL_B32 layout.
The merged case also checks the destination's half-register views.

There are 38 denied words per bank covering the excluded source/precision
forms, all four repeat spans crossing into shared registers, reserved source
bits, each missing ordinary operand/destination allocation, late repeated
allocation faults and neighboring normal/alternate opcodes. Registers,
address/predicate state and the bound shared bank remain unchanged on failure;
fault PC/instruction and the terminal status remain sticky.

The public
[fixed disassembler tests](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/tests/disasm.c#L123)
include full32 ordinary-GPR SHLG word `65ae0c5c_0002a001`. Neighboring fixtures
include half/modifier and immediate/shared forms outside this slice.
Those examples corroborate encoding layout only; their presence is not
treated as measurement of the new accepted subset on physical hardware.

## Existing SP input-to-output path

`alternate_cat3_buffer_dispatch()` appends one SP group after all 25 previous
groups. Each of five operations runs in split and merged modes, with one lane
in each of two workgroups. The existing data fixture has:

- descriptor bytes 0 through 63;
- two four-DWORD U32 input records at bytes 64 through 95;
- two four-DWORD output records at bytes 96 through 127;
- R32 descriptor start 0, elements 8;
- full register allocation 128; split half allocation 0 or the existing merged
  view; no new half operation.

The two input records are `[89abcdef,4,005500aa,13579bdf]` and
`[80000001,31,7ffffffe,2468ace0]`. The three semantic operands come from the
actual LDIB payload, with the fourth DWORD preserved as a spectator. The
result replaces the first DWORD and all four are written by the existing
STG instruction.

| Operation | New first DWORD of output record 0 | New first DWORD of output record 1 |
| --- | --- | --- |
| SHRM | `0010008a` | `00000000` |
| SHLM | `001400a0` | `00000000` |
| SHRG | `08dfbcfe` | `7fffffff` |
| SHLG | `9afddefa` | `fffffffe` |
| ANDG | `005500ae` | `7fffffff` |

The eleven words consist of three existing group/coordinate/LDIB instructions,
one family instruction, and seven existing output-address/STG/END instructions.
The five family literals are `64040408000a2009`, `64840408000a2009`,
`65040408000a2009`, `65840408000a2009` and `66040408000a2009`.
Each writes component8 from src1=9, src2=8 and src3=10. Pointer components 12/13/14
and coordinate 4 do not alias those operands. INSTRLEN 1 fetches 128 bytes.

Successful assertions require 22 instructions across the two groups,
32 payload bytes read and 32 bytes written, unchanged descriptors/inputs and
unchanged spectator words. Eleven independent ISA bit mutations per
opcode/bank exercise half, conversion, all three modifiers, immediate,
relative, all three shared sources and shared destination. Every denied run
stops at pc 3 after the same 16-byte payload read: 3 instructions, no store,
no scalar request, no DMA fault and no second workgroup acquired. These are
ten successful and 110 denied dispatch assertions inside one registered group.

## Native slice source and execution retention boundary

The existing workflow keeps its twelve command tuples, five ELF captures,
owned-report contracts and resource budgets. Native stdout expectations become
45 IR3 groups and 26 SP groups. The previous 44/25 test bodies and call order are
unchanged; the additions can be removed to restore each parent file exactly.

The independent COV source map stays at 47 files, including its existing report
comparison. The previous extra-document capture is extended directly from 48
to 49 files by including both the CLZ.S document and this document. A single
`extended-source-before.json` replaces the earlier CLZ-only extra capture;
there is no third capture chain. Final retention checks both the original
47-file COV map and the extended 49-file map against fresh file snapshots.

The native slice used the push selector
`codex/adreno-cat3-bitwise-20261213-847964cc`. The owned path extension below
has a separate selector. Neither source change creates or updates a ref.

The tests add no owned CLI, SQE framework, descriptor format, physical GPU
clock claim, firmware requirement or host GPU dependency. This slice does not
qualify physical GPU behavior, captured Mesa shader execution, general shader
coverage, Android graphics-driver boot or rendering.

## Owned QEMU input-to-output extension

The fixed parent for this extension is
`80059ea553b7d96a0a13efe3c9600e668fa4f196`. It appends three cases to
`test_adreno_a650_ldib.py`: `alt-cat3-merged`, `alt-cat3-split` and
`alt-cat3-half-denied`. There is no additional command or production change.
The original four cases, their input words, eleven-word shader and acceptance
branches remain in place. The old `configuration()`, `program()` and
`mapped_inputs(rig, mode)` calls retain their default behavior, including when
imported by the existing U16 and COV runners.

The extension reuses the owned runner's
[SMC, mapping, launch and observation path](https://github.com/cyjin-yl/qemu-tb371fc/blob/80059ea553b7d96a0a13efe3c9600e668fa4f196/tb371fc/tests/test_adreno_a650_ldib.py#L146).
Each case creates a fresh CPU-backed A650 instance, binds the real SMMUv2 context
bank 2 through the owned CPU mailbox, and keeps translation and user permission
checks enabled. The existing owned AFUC writes the compute registers and
issues the HLSQ/PC dispatch sequence through MMIO/SQE. Shader fetch, descriptor
resolution, payload reads and stores use the existing device DMA path. Only
the LDIB payload contributes to the SP global-read counter; descriptor and
shader fetches do not.

### Program, memory and expected results

The new independently ISA-authored shader is sixteen uint64 words, exactly
128 bytes under the existing INSTRLEN 1 and one-unit indirect LOAD_STATE.
It is not captured Mesa machine code. Three group/coordinate/LDIB instructions
load full8 through full11. The five ordinary-full32 instructions then write
full16 through full20, in this order:

| Operation | Authored word | ISA operands |
| --- | --- | --- |
| SHRM | `64040410000a2009` | dst16, src1=9, src2=8, src3=10 |
| SHLM | `64840411000a2009` | dst17, src1=9, src2=8, src3=10 |
| SHRG | `65040412000a2009` | dst18, src1=9, src2=8, src3=10 |
| SHLG | `65840413000a2009` | dst19, src1=9, src2=8, src3=10 |
| ANDG | `66040414000a2009` | dst20, src1=9, src2=8, src3=10 |

Five existing pointer instructions use full12/13/14 and multiply group x by
20 bytes. Coordinate full4, input full8..11, pointer full12..14 and result
full16..20 do not alias. Two STG instructions and END complete the sixteen
words. The STG words are `c0c6190004800020` (base12, data16, four DWORDs,
byte offset 0) and `c0c6191001800028` (base12, data20, one DWORD,
byte offset 16). The offset is signed13 bytes, as specified by fixed
[cat6 XML](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/isa/ir3-cat6.xml#L251)
and decoded by the parent's
[cat6_global](https://github.com/cyjin-yl/qemu-tb371fc/blob/80059ea553b7d96a0a13efe3c9600e668fa4f196/hw/display/qcom-adreno-ir3.c#L1261).
It is not a DWORD-scaled offset.

The two input records are the same ones listed in the SP fixture above.
They replace the default input before the runner snapshots its watched pages.
Descriptor 3 retains the real R32 view: its aligned base is INPUTVA+PAGE-64,
start is ten DWORDs, and the view holds eight DWORDs at INPUTVA+PAGE-24.
The second sixteen-byte payload read crosses onto the next mapped input page.
Shader, descriptor and input pages remain user read-only (PTE `0x7c3`);
both output pages retain user read/write permissions (PTE `0x743`).
No output/input mapping is shared.

The first output pointer is OUTPUTVA+64 (`0x567890040`). Group 0 writes
bytes [64,84), and group 1 uses the twenty-byte stride to write [84,104).
Each group's first STG writes sixteen bytes and its second writes the final
four. All forty bytes are therefore separate from each other and from the
input. Their group-major little-endian value is:

```text
8a001000a0001400febcdf08fadefd9aae0055000000000000000000ffffff7ffeffffffffffff7f
```

Both complete output pages are initialized to A5 and compared as one 8192-byte
buffer. The success expectation replaces only [64,104); guards [0,64) and
[104,8192) remain A5. This checks the final eight bytes beyond the previous
fixture's thirty-two-byte result as well as any stray store. The new rows
retain `output_view_hex` from the actual forty RAM bytes and the existing
`output` byte-count/SHA256 identity from the actual complete two-page read.

### Observable success and denial boundaries

Each success case has two workgroups with one lane apiece. The merged case
programs register `0xa9b0` as `0x80001000`; the split case uses `0x1000`.
Each has the same full-register allocation. The split denial clears FULL42
on the first SHRM word, producing `64040010000a2009`; every other word and
the mapped input remain the same. It does not enable half arithmetic.

| Required observation | Merged success | Split success | FULL-clear denial |
| --- | --- | --- | --- |
| Completed dispatches / invocations | 1 / 2 | 1 / 2 | 0 / 0 |
| SP instructions | 32 | 32 | 3 |
| Payload bytes read / written | 32 / 40 | 32 / 40 | 16 / 0 |
| SP faults / DMA faults | 0 / 0 | 0 / 0 | 1 / 0 |
| CP / RBBM interrupt status | 0 / 0 | 0 / 0 | 0x6 / 0x200 |
| Output | Exact forty bytes and full guards | Exact forty bytes and full guards | All 8192 bytes A5 |

The seven common checks remain active. Each new branch adds five checks,
so all seven cases have twelve checks: 84 total, of which 36 belong to the
new cases. Success must reach the owned AFUC's empty WAITIN, with idle RBBM,
zero ring words and no error event. The denial instead requires non-idle
RBBM, no successful WAITIN completion, a clean SMMU fault record
(FSR `0x400`, FAR 0, FSYNR0 0), and unchanged counters, fault record and both
output pages after another bounded SQE step. Unknown-register, raster and
cache counters remain zero.

These are the actual aggregate QOM counters, MMIO statuses and RAM observations
available through the
[parent dispatch accounting](https://github.com/cyjin-yl/qemu-tb371fc/blob/80059ea553b7d96a0a13efe3c9600e668fa4f196/hw/arm/qcom-adreno-a650.c#L1315).
The denial's failing IR3 instruction and internal status can be reasoned about
from source, but the owned report does not directly observe an IR3 PC or
enumeration. Its firmware PC is the existing SQE PC. No physical execution,
captured Mesa shader, PM4 driver submission or GPU-driver boot is claimed.

### Existing report, workflow and budget gates

The LDIB report schema and CLI stay unchanged. The workflow retains the
original four-row gate, applies it to the first four rows, and checks the three
appended rows separately. Its independent forty-byte literal reconstructs
both complete A5 pages; it compares both the actual output window and complete
8192-byte identity, register control, exact counters and visible fault/status
fields. The finite CI report includes those three actual counter/output
summaries. Case and check counts alone are not the new acceptance gate.

The original LDIB stdout is a limited whole-run summary, not four separate
case JSON outputs. Preserving the old source branches and checks does not
assert byte-identical old per-case stdout. A future execution must still pass
all four original acceptance branches.

The original four local windows remain sixty seconds each. Each new case has
a ten-second local window at the same point after EudRig launch, plus a final
deadline check before success. The existing 300-second command timeout remains
the overall wall-clock boundary, including preparation, launch, close and
retention. Local windows sum to 270 seconds; the remaining thirty seconds is
headroom, not measured proof that all setup will fit. Local deadline checks
do not interrupt blocking host calls, and they do not replace the overall
timeout. The 128 KiB owned-report cap, 64 KiB command-output and final-CI-report
caps, existing step/job timeouts and all other budgets are unchanged.

The workflow still has twelve command tuples, the same five ELF captures,
and the same 25/35/38/41/43/45/47 source subsets plus the single extended
49-source map. No source path or capture layer is added; identities of changed
files naturally change. Native expectations stay at 45 IR3 and 26 SP groups.
The only push selector becomes
`codex/adreno-cat3-owned-20261213-847964cc`. This document describes the new
source contract and assertions; it does not report execution of this extension.
