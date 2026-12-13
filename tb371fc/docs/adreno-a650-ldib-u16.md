# A650 bounded U16 bindless buffer loads

This slice extends the existing software IR3 LDIB path with
LDIB.B.untyped.1d.u16, one to four components, an immediate descriptor index,
and bindless base slots zero through four. The only execution change is
inside cat6_ibo_load(). SP continues to admit its existing plain R32_UINT
buffer view. Descriptor resolution, SMMUv2 translation, global read callbacks
and the interpreter's state-commit boundary keep their existing interfaces.

The sole source parent is
[a5e331b3f5e8418ceeb4eaed2c9dca64cf899b9d](https://github.com/cyjin-yl/qemu-tb371fc/commit/a5e331b3f5e8418ceeb4eaed2c9dca64cf899b9d),
tree fb799615e4d7b9430ff07c371a2ede7ad0d866a1. That parent includes U16/U32
STIB, U32 LDIB and the earlier local-memory and SQE work. The new tests
described here still require execution against this slice. Source review,
authored instruction words and expected counts are not a passing run.

## Fixed public primary sources

All files in this table are complete UTF-8 source at Mesa 25.1.9 mirror commit
[4a433b82f7c88ebecda1af6b1da69440b2a6ceb4](https://github.com/chaotic-cx/mesa-mirror/commit/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4).
No driver binary, OEM firmware, device trace or host graphics execution is
used as an instruction oracle.

| Path under the fixed Mesa commit | Bytes | SHA-256 |
| --- | ---: | --- |
| src/freedreno/isa/ir3-common.xml | 9896 | 9d3883119c6128d759711d65aa59f564363d5a0fa47001de51fa09db4f201969 |
| src/freedreno/isa/ir3-cat6.xml | 53985 | 0a23817b5aa84476d2fa9475869f4d0913dc448ad4c46fc8a91c0992d3dd9295 |
| src/freedreno/isa/ir3-cat1.xml | 13901 | 91cd197c0a6992b8602531c39823ac3796d3f66a4dba96b19bed57432ced86d6 |
| src/freedreno/ir3/ir3_a6xx.c | 22058 | 01c3e140f5b2e56f0e9b1489a5e658cd945d3bc6e8180cb16c933d8213b1e4b1 |
| src/freedreno/ir3/ir3_nir_lower_io_offsets.c | 10433 | 49ed80259a04432b0d446e38cf43729fe723ea354c2a080bf45932bc64627791 |
| src/freedreno/ir3/ir3_compiler_nir.c | 201727 | 7e71c09196e0f4207f07fcb0ad271a12db6ccb80ee6a45561a31f12043845160 |
| src/gallium/drivers/freedreno/a6xx/fd6_image.cc | 14699 | d931c86f64db0430ae58c7951cb3a11f2b96962bb074cb4262a29dfd87502667 |
| src/freedreno/fdl/fd6_view.c | 18783 | 9beb206d5d97456cc4b598aa5faf1b586c40ed6b3d92af49c48516f24510f8e6 |
| src/freedreno/registers/adreno/a6xx.xml | 312896 | 89b78805aeb14c5717aefd9af9bb2fcee8353fe84ce00434b8f28496b146b115 |
| src/freedreno/common/freedreno_devices.py | 50056 | 821ff24e6971eacd1c9fc32053dba5793ba57ca506f2f1abb4ad513a12eda1eb |
| src/freedreno/vulkan/tu_descriptor_set.cc | 66107 | 03df74cbf1a4720274d0ba671d7b98fa7f7d931a44992fa5c41bb0829cc61b84 |
| src/freedreno/ir3/tests/disasm.c | 37490 | f8b3fe3d862c4013354e77a12deec926193fc106cd6bc92e064337e69896c07e |

The specific source relationships are:

- [src/freedreno/isa/ir3-common.xml L307-L323](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/isa/ir3-common.xml#L307-L323) defines TYPE_U16=2 and its half-register classification.

- [src/freedreno/isa/ir3-cat6.xml L1294-L1380](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/isa/ir3-cat6.xml#L1294-L1380) applies TYPE_HALF to the load destination, leaving the coordinate full. Opcode 6 is at bits 14..19, TYPE at 49..51, destination at 32..39, coordinate at 24..31 and descriptor at 41..48. Bit 0 is unspecified in this form; both values remain accepted. The existing base/mode/count fields are at [src/freedreno/isa/ir3-cat6.xml L1086-L1107](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/isa/ir3-cat6.xml#L1086-L1107).

- [src/freedreno/ir3/ir3_a6xx.c L36-L93](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3_a6xx.c#L36-L93) emits TYPE_U16 for 16-bit SSBO loads. Its separate 8-bit path also changes typed access and restricts vectorization; that path remains excluded.

- [src/freedreno/ir3/ir3_nir_lower_io_offsets.c L161-L178](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3_nir_lower_io_offsets.c#L161-L178) selects a one-bit offset shift for 16-bit loads. The full32 coordinate is zero-extended and multiplied by two.

- [src/freedreno/ir3/ir3_compiler_nir.c L1979-L1994](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3_compiler_nir.c#L1979-L1994) sends a non-reorderable SSBO load to the generation-specific load emitter. This establishes a compiler path to A6xx LDIB, not that every API load uses it.

- [src/gallium/drivers/freedreno/a6xx/fd6_image.cc L35-L43](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/gallium/drivers/freedreno/a6xx/fd6_image.cc#L35-L43) supplies Gallium's plain PIPE_FORMAT_R32_UINT SSBO descriptor. [src/freedreno/fdl/fd6_view.c L438-L465](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/fdl/fd6_view.c#L438-L465) and [src/freedreno/registers/adreno/a6xx.xml L6000-L6076](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/registers/adreno/a6xx.xml#L6000-L6076) constrain its aligned base and start/count in descriptor texels.

- [src/freedreno/common/freedreno_devices.py L388-L409](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/common/freedreno_devices.py#L388-L409) and [src/freedreno/common/freedreno_devices.py L667-L671](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/common/freedreno_devices.py#L667-L671) bind A650 to gen3 storage_16bit. This is public driver configuration evidence.

- [src/freedreno/isa/ir3-cat1.xml L87-L149](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/isa/ir3-cat1.xml#L87-L149) defines the existing typed COV used to widen loaded unsigned halves to full GPRs.

- [src/freedreno/vulkan/tu_descriptor_set.cc L1049-L1073](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/vulkan/tu_descriptor_set.cc#L1049-L1073) shows a distinct conditional 16/32-bit descriptor arrangement. It is a scope boundary: this slice neither infers compatibility with that layout nor adds those descriptors to SP.

The fixed disasm.c does not supply an existing raw machine-word fixture for
this U16, untyped, 1D, immediate-index LDIB subset. Its typed, nonuniform U32
and A7 offset examples are not presented as such a fixture. New words are
authored from the fixed XML/compiler fields independently of the decoder.

## Execution and failure contract

Only U16 joins the previously admitted U32 type. Existing dimension,
typed-access, immediate-offset, descriptor-mode and base-slot checks remain.
The ordinary full GPR coordinate is captured before destination checks or
writes. Load coordinates still exclude shared/a0/p0 inputs; STIB's wider
shared-coordinate policy is not inherited.

Every destination is checked with the existing half/full allocation helper
before descriptor or payload DMA. Merged half N selects the corresponding
half of full register N/2; unmerged mode selects h[N]. Writes preserve the
neighboring half and all unrelated registers. Coordinate/destination aliases
use the original captured coordinate.

The resolver receives uint64_t(coordinate)*component_bytes and
count*component_bytes, using two or four bytes. SP still requires the existing
plain linear R32_UINT BUFFER view, attributes, reserved fields and complete
view bounds. R16, typed images and extra descriptor state stay rejected.
There is no SP execution change, new callback, property or migration state.

One payload read fills the existing temporary data[16]. Descriptor resolution
can separately read a descriptor. Only whole successful payload completion
reaches little-endian decoding, half/full register writes and load counters.
The original per-step state-copy commit remains.

The bool read callback has no completed-prefix output. It can fill part or
all of the temporary buffer and still fail. Such failure commits no
destination, PC, executed count or loaded-byte count. The IR3 fault address
identifies the attempted payload start; the SMMU FAR may independently name
a later failed page. Neither becomes an exact DMA read-prefix claim. Earlier
successful instructions/workgroups keep their committed state and output.

Missing owners, resolver errors, overflow and invalid resolver END/WAIT
returns keep their old failure behavior. Stopped instructions do not retry.
Physical read atomicity, concurrent-memory order and robust out-of-range
completion are outside this finite model.

## C fixtures

The existing C11/Werror/ASan/UBSan compilation stays in place and supplies no
optional firmware argument. Four new IR3 groups make the expected summary
40 groups; three new SP groups make it 23 groups. These are suite contracts,
not execution results.

The old 36 IR3 groups retain their bodies and order except one explicit
negative-input change: bindless_ldib_encoding_scope() formerly used XOR bit
49 to select the then-unsupported U16. That entry now clears all TYPE bits
and sets S16=4, keeping its rejection/no-callback predicates. All 20 old SP
group bodies remain, including R16 load rejection and the U16 STIB cases.

| Added IR3 group | Distinguishing coverage |
| --- | --- |
| bindless_ldib_u16_vectors_and_aliases | 1..4 components, both banks, even/odd half starts, first/middle coordinate alias, untouched sibling halves, bit 0 both ways, UINT32_MAX*2, base4/descriptor255 |
| bindless_ldib_u16_scope_and_registers | Last legal halves, narrow merged/unmerged footprints, whole-vector refusal before DMA, shared/a0/p0 destinations or coordinates, other TYPE and excluded forms |
| bindless_ldib_u16_owner_failures | Missing/global/store-only owners, resolver failures and invalid END/WAIT, address overflow, stopped-state no retry |
| bindless_ldib_u16_whole_read_commit | Prior real STL retained; callback copies 0..7 bytes then fails, succeeds with all 8, or fills all 8 then fails; both banks and loaded-byte credit checked |

| Added SP group | Distinguishing coverage |
| --- | --- |
| bindless_half_load_views_and_banks | Both banks/counts, nonzero R32 start, exact view-tail reads, real coordinate/half overlap, complete register and input preservation |
| bindless_half_load_scope_and_read_faults | 13 descriptor/permission/footprint/coordinate cases; R16 and unsupported attributes remain excluded; three-byte temporary read failure commits neither bank |
| bindless_half_load_composed_group_failure | Two actual workgroups in both banks, successful load or second-load failure after 0/3/4 temporary bytes; first group's 16 output bytes preserved |

The composed SP case executes 30 instructions on success. Its failed
second-load variants execute 17, credit only the first complete 8-byte load
and retain exactly the first 16 output bytes. Read prefixes never add to
the loaded-byte counter.

## Owned software A650 program

The new script reuses the old LDIB EudRig, AFUC program, configuration and
real page-table fault choices. Its only backend choice is the established
sp-backend=cpu. Inputs, descriptors, shader words, tables and guards are
authored before execution; expected values never replace observed outputs.

The literal fifteen-instruction program is:

| Index | Word or fixed immediate form | Operation |
| ---: | --- | --- |
| 0 | 200cc004000000d4 | Group x to full4 |
| 1 | 5610000420040004 | full4 *= 4, in halfword units |
| 2 | c02406200461b100 | LDIB.U16x4 half32..35, full4, descriptor3 |
| 3 | 2008c00800000020 | COV.U16U32 half32 to full8 |
| 4 | 2008c00900000021 | half33 to full9 |
| 5 | 2008c00a00000022 | half34 to full10 |
| 6 | 2008c00b00000023 | half35 to full11 |
| 7 | 4210000820010008 | ADD 1 to first component only |
| 8 | 204cc00c00000000 OR output.low32 | Output pointer low |
| 9 | 204cc00d00000000 OR output.high32 | Output pointer high |
| 10 | 200cc00e000000d4 | Group x to full14 |
| 11 | 5610000e2010000e | Output displacement *= 16 |
| 12 | 4210000c000e000c | Add displacement to output pointer |
| 13 | c0c6190004800010 | STG.U32x4 from full8..11 |
| 14 | 0300000000000000 | END |

Merged half32..35 occupy full16/17, away from full4, full8..11 and the
full12..14 output pointer/displacement. The SP C case uses this same sequence
with descriptor0 and DATA_VA+96; the owned case uses descriptor3 and
OUTPUTVA+64. The 15 instructions fit the existing 128-byte fetch unit.

The input plain R32 descriptor has aligned base INPUTVA+PAGE-64,
start13/elements4, making a 16-byte view at INPUTVA+PAGE-12. Each load reads
8 bytes. Group zero stays in the first page; group one starts four bytes
before the next page. Half inputs are 1234, 8000, ffff, 00ab, fffe, 0010,
7fff and 8001. COV zero-extends them, then ADD changes each group's first
value. The independent expected 32-byte output is:

3512000000800000ffff0000ab000000ffff000010000000ff7f000001800000

| Case | Successful instructions | Counted read bytes | Committed output bytes | Observed boundary required |
| --- | ---: | ---: | ---: | --- |
| readonly-inputs | 30 | 16 | 32 | Two completed workgroups through read-only descriptor/input pages |
| descriptor-unmapped | 2 | 0 | 0 | Descriptor read translation fault |
| payload-user-denied | 2 | 0 | 0 | First input read permission fault |
| payload-unmapped-prefix | 17 | 8 | 16 | Second read crosses into an unmapped page; first output remains |

The permission case uses the old AP=0 user-read denial, not a write-only
PTE. All failures require read direction. Translation/permission FSRs are
0x402/0x408; the missing-page FAR identifies the second input page. A failed
whole dispatch remains incomplete even if its first group produced output.

Each of four cases checks 13 named predicates (52 total), plus clean QEMU
exit: complete output guards, unchanged inputs/tables/shadow, compute
registers, real counters and SMMU faults, and no replay after stopped failure.
Each case has a 60-second boundary and at most 32 polls. The complete script
has a 300-second workflow limit. Its actual pretty JSON plus final LF is
bounded to 128 KiB; stdout exposes finite actual counters, faults and the
32-byte output view.

## Workflow and retained identities

The existing tb371fc-adreno-ldib.yml adds normal-push branch
codex/adreno-ldib-u16-20261213-847964cc. All ten prior command definitions
and their individual 30-second C / 300-second owned bounds remain. The new
eleventh command adds 300 seconds: four C plus seven owned commands total
2220 seconds (37 minutes), within a 39-minute execution step and 50-minute job.

The new source capture has exactly 45 complete selected files: the old
43-file U16 STIB closure plus this script and document. Independent old
43/41/38/35/25 source captures remain for U16 STIB, U32 LDIB, local atomic,
LDL and ROQ. Each old report compares against its own unchanged-size object,
not the new top-level 45-file capture.

All five tested executables retain initial/final complete identities. The
owned script also retains its compiled mailbox. The final always-run step
checks all exits/stdout/stderr, exact 40/23 C summaries, every old contract,
the 52 new predicates and fixed instruction/read/write/output/fault matrix.
Complete CI JSON remains <=64 KiB, each owned report <=128 KiB and each
printed command stream <=64 KiB.

Successful finite execution would establish this emulator path only.
Physical GPU behavior, exact DMA read prefixes, physical read atomicity,
CPU IRQ delivery, native Linux GPU boot, firmware/HFI/GMU bring-up,
arbitrary Turnip descriptors and complete Vulkan/OpenGL execution remain
outside the demonstrated scope.
