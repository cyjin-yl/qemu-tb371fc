# A650 bounded U16 bindless buffer stores

This slice extends the existing software IR3 STIB path with
STIB.B.untyped.1d.u16, one to four components, an immediate descriptor index,
and bindless base slots zero through four. It uses the existing SP descriptor
resolver and the existing single global write callback. No SP resolver code,
descriptor acceptance rule, QOM property, migration state, PM4 handler or GPU
backend is added.

The sole source parent is
[63aab813a426e1d4edaba6edafa4edc232dd6749](https://github.com/cyjin-yl/qemu-tb371fc/commit/63aab813a426e1d4edaba6edafa4edc232dd6749),
tree 52efe5f5179bf64da48c7a82eadfa9a2780fc340. That parent already implements
U32 STIB, U32 LDIB, local LDL, local atomic ADD and the earlier ROQ/MRB work.
The new scope is the U16 payload width and its composition with those existing
operations. Source review is not evidence that any test, QEMU binary or
physical GPU has executed successfully.

## Fixed public primary sources

All files below are complete UTF-8 source at Mesa 25.1.9 mirror commit
[4a433b82f7c88ebecda1af6b1da69440b2a6ceb4](https://github.com/chaotic-cx/mesa-mirror/commit/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4).
The reference is public Git source, not an OEM binary, driver package or
captured firmware input.

| Path under the fixed Mesa commit | Bytes | SHA-256 |
| --- | ---: | --- |
| src/freedreno/isa/ir3-common.xml | 9896 | 9d3883119c6128d759711d65aa59f564363d5a0fa47001de51fa09db4f201969 |
| src/freedreno/isa/ir3-cat6.xml | 53985 | 0a23817b5aa84476d2fa9475869f4d0913dc448ad4c46fc8a91c0992d3dd9295 |
| src/freedreno/ir3/tests/disasm.c | 37490 | f8b3fe3d862c4013354e77a12deec926193fc106cd6bc92e064337e69896c07e |
| src/freedreno/ir3/ir3_a6xx.c | 22058 | 01c3e140f5b2e56f0e9b1489a5e658cd945d3bc6e8180cb16c933d8213b1e4b1 |
| src/freedreno/ir3/ir3_nir_lower_io_offsets.c | 10433 | 49ed80259a04432b0d446e38cf43729fe723ea354c2a080bf45932bc64627791 |
| src/freedreno/common/freedreno_devices.py | 50056 | 821ff24e6971eacd1c9fc32053dba5793ba57ca506f2f1abb4ad513a12eda1eb |
| src/freedreno/fdl/fd6_view.c | 18783 | 9beb206d5d97456cc4b598aa5faf1b586c40ed6b3d92af49c48516f24510f8e6 |
| src/freedreno/registers/adreno/a6xx.xml | 312896 | 89b78805aeb14c5717aefd9af9bb2fcee8353fe84ce00434b8f28496b146b115 |
| src/freedreno/isa/ir3-cat1.xml | 13901 | 91cd197c0a6992b8602531c39823ac3796d3f66a4dba96b19bed57432ced86d6 |

The specific source relationships are:

- [ir3-common.xml lines 307-323](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/isa/ir3-common.xml#L307-L323)
  defines U16 as TYPE=2 and classifies it as a half-register type.
- [ir3-cat6.xml lines 66-74](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/isa/ir3-cat6.xml#L66-L74),
  [1086-1107](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/isa/ir3-cat6.xml#L1086-L1107)
  and [1294-1368](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/isa/ir3-cat6.xml#L1294-L1368)
  define the half payload, full coordinate, component count, bindless base,
  descriptor index and STIB opcode. The XML applies TYPE_HALF to SRC1, not SRC2.
- [disasm.c line 271](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/tests/disasm.c#L271)
  supplies the existing machine word 0xc024040200674100: U16, one component,
  base0, descriptor2, half2 payload and full0 coordinate. The C fixture uses
  that exact word, without an encoder shared with the interpreter.
- [ir3_a6xx.c lines 108-171](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3_a6xx.c#L108-L171)
  emits TYPE_U16 for 16-bit SSBO stores. The separate 8-bit path sets typed
  access and overrides the component field; it is not admitted here.
- [ir3_nir_lower_io_offsets.c lines 161-178](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3_nir_lower_io_offsets.c#L161-L178)
  and [228-242](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/ir3/ir3_nir_lower_io_offsets.c#L228-L242)
  lower 16-bit SSBO offsets to halfword units, so the byte displacement is the
  zero-extended full coordinate multiplied by two.
- [freedreno_devices.py lines 388-409](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/common/freedreno_devices.py#L388-L409)
  and [667-671](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/common/freedreno_devices.py#L667-L671)
  bind A650 to gen3 with storage_16bit. This public driver configuration is
  a modeling constraint, not a physical-device test result.
- [fd6_view.c lines 438-465](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/fdl/fd6_view.c#L438-L465)
  constructs linear buffer views with base aligned down to 64 bytes and
  start/count in descriptor texels.
  [a6xx.xml lines 6000-6076](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/registers/adreno/a6xx.xml#L6000-L6076)
  defines those descriptor fields; format values 0x18/0x4b identify R16/R32 UINT.
- [ir3-cat1.xml lines 86-147](https://github.com/chaotic-cx/mesa-mirror/blob/4a433b82f7c88ebecda1af6b1da69440b2a6ceb4/src/freedreno/isa/ir3-cat1.xml#L86-L147)
  defines the existing full-source/half-destination COV form used by the owned
  composition. The implementation's existing unsigned narrowing keeps the low
  sixteen bits.

## Execution contract

Only cat6_ibo_store() changes its execution logic. TYPE may be U32 or U16.
Component width is four or two bytes respectively; all other opcode, MODE=0,
bindless, untyped, one-dimensional, base0..4 and no-immediate-offset checks
remain. JP/SY handling stays as before.

The coordinate is read first through the existing full memory-operand helper.
For U16, all one to four ordinary half payload registers are then read and
packed in little-endian order before the resolver can read a descriptor.
Half shared registers, a0/p0 and a vector whose last register exceeds the
allocated footprint are rejected before descriptor access or payload writes.

Merged half index N reads the selected half of full register N/2. It does not
mean full register N. In unmerged mode it reads h[N]. The ordinary register
allocation limits still apply. U32 retains its previous full and shared
payload sources; its coordinate, four-byte scaling and write semantics do not
change. U16 also retains the full/shared coordinate path.

The resolver receives coordinate*component_bytes as uint64_t and
count*component_bytes as its bounded size. The descriptor independently
computes base + start_texels*descriptor_element_bytes and its byte range.
R16/R32 descriptor units never replace the U16 instruction's two-byte units.
The existing finite descriptor shapes remain the only admitted forms:
linear BUFFER, established XYZW/XYZ1 attributes, STRUCTSIZETEXELS=1 and all
previous reserved-field and overflow checks. This does not admit arbitrary
driver descriptors or typed image accesses.

Exactly one payload write callback follows successful preflight. Encoding,
register and whole-view failures produce no payload write. A later DMA
failure may already have written any byte prefix, including an odd length in
a C owner. The interpreter keeps that actual prefix, byte count, address and
write intent; it does not round the prefix to halfwords or roll it back.
A failed instruction does not advance its PC/executed/store-instruction
count or commit register changes. Earlier instructions and workgroups keep
their committed effects. Missing callbacks and invalid resolver status
returns remain explicit failures.

## C fixtures

The normal workflow compiles the real IR3/SP sources with C11, Werror,
AddressSanitizer and UndefinedBehaviorSanitizer. It supplies no firmware
argument to the SP test. The resulting executable contracts are 36 IR3 groups
and 20 SP groups; these are expected suite counts, not a claim of execution.

The four new IR3 groups cover the exact upstream word, 1..4 components,
merged/unmerged banks, an odd half index, the last valid half register,
full-coordinate zero extension at UINT32_MAX, slot4/descriptor255, and
unchanged U32 shared data/coordinate input. They also cover full-vector
preflight, all other TYPE values, typed/dimensional/index/offset refusals,
missing owners, invalid resolver status, address overflow, overreported
completion, short-success/full-failure owners, every prefix length 0..8,
and a prior actual U32 store retained across the new store's failure.

One pre-existing negative changes intentionally: the U16 unsupported entry
in bindless_stib_decode() clears the full TYPE mask and sets S16=4 instead.
Its remaining assertions and all other previous IR3 groups remain. All
previous seventeen SP groups remain unchanged.

The three new SP groups use the unchanged real descriptor resolver. They
check both R16/R32 views, both register-bank modes, nonzero descriptor starts,
exact tail bounds, write-only C-owner permission, read-versus-write fault
intent, descriptor and allocated-register rejection, and partial payload
writes. The final group executes actual LDIB, first-component ADD, four COVs
and U16 STIB for two workgroups. COV writes half24..27, which occupy full12/13;
full4 coordinates and full8..11 loaded values remain available. The C case
uses one R32 view containing separate input/output byte ranges and therefore
has an extra coordinate ADD: 22 successful instructions, or 20 when the
second store faults. Its retained prefix includes an odd three-byte case.

## Owned software A650 cases

test_adreno_a650_stib_u16.py reuses the existing LDIB/LDL AFUC program,
EudRig mailbox, page tables, source/ELF helpers and configuration. The only
backend selection is the existing explicit sp-backend=cpu property. No host
graphics API, new firmware input or PM4 compute handler is supplied.

The host fills inputs, two descriptors, page tables and output guards before
execution. An owned ten-instruction shader runs the real chain:

LDIB.U32x4 -> ADD on component zero -> four COV.U32U16 -> STIB.U16x4 -> END.

The full4 coordinate is group_id*4: LDIB uses it in DWORD units, and STIB uses
the same full32 value in halfword units. COV destinations half24..27 are
separate from full4 and full8..11 in the merged bank. The high input bits
0x1122 are removed by COV; only the first loaded component of each group
receives ADD. Expected output is independently fixed as:

413351336233733385339533a633b733

Input descriptor index3 and both input pages remain user read-only. Output
descriptor index4 has an aligned base OUTPUTVA+PAGE-64 and a 16-byte view
starting at OUTPUTVA+PAGE-12. R16 uses start26/elements8; R32 uses
start13/elements4. The second workgroup starts four bytes before the next
output page. No write-only ARM page-table permission is invented.

| Case | Output descriptor | Successful IR3 instructions | Counted load bytes | Committed output bytes | Expected completion |
| --- | --- | ---: | ---: | ---: | --- |
| r16-buffer | R16, start26, elements8 | 20 | 32 | 16 | Whole dispatch succeeds |
| r32-buffer | R32, start13, elements4 | 20 | 32 | 16 | Whole dispatch succeeds |
| output-readonly | R16; first output page user read-only | 8 | 16 | 0 | Permission write fault at first output byte |
| output-unmapped-prefix | R16; second output page unmapped | 18 | 32 | 12 | First store keeps 8 bytes; second keeps 4 before translation fault |

Each case checks all output guard bytes, unchanged shader/input/descriptor/
table/shadow bytes, real SP counters, SMMU FSR/FAR/write direction, event
completion or stopped fault state, and no unknown-register/raster/cache
shortcut. A second bounded clock step after either failure must leave
counters, fault state and output unchanged. There are thirteen named
predicates per case, fifty-two total, plus clean QEMU exit.

Each case has a 60-second boundary and at most 32 SQE polls. The workflow
also bounds the whole script at 300 seconds. The complete pretty-encoded
report including its trailing LF is limited to 128 KiB. Errors and final
retention errors are bounded; stdout includes the finite actual counters,
fault and 16-byte output view for all four cases.

## Normal workflow and retained identities

The existing .github/workflows/tb371fc-adreno-ldib.yml adds the normal-push
branch codex/adreno-stib-u16-20261213-847964cc. The old branch and all nine
previous commands remain. The new command is a tenth command with a
300-second bound. Four C commands each keep their 30-second bound; six owned
commands each have 300 seconds. Their total maximum is 1920 seconds, within
the 34-minute execution step. The job budget is 45 minutes, adding the same
five minutes to the prior 40-minute job.

The new source capture contains 43 complete selected sources: the original
41-file LDIB closure plus this script and document. The workflow separately
captures and rechecks the old 41-file LDIB, 38-file atomic, 35-file LDL and
25-file ROQ subsets. The unchanged LDIB report is compared with its own
41-file capture, never with the new 43-file object.

All five complete tested executables retain their initial identities:
QEMU, IR3 C, SP C, SQE ROQ/MRB C and register-stream C. The owned script
also retains its compiled mailbox identity. The final always-run workflow
step checks sources, executables, every required exit/stdout/stderr, exact
36/20 C group summaries, all 52 new predicates and the fixed actual
instruction/read/write/output-unit matrix. All earlier LDIB, atomic, LDL,
ROQ/MRB, register-stream and PM4 reports retain their separate contracts.
The complete CI result remains bounded to 64 KiB; each child owned report
remains bounded to 128 KiB and printed command output to 64 KiB.

Successful finite execution would establish this emulator path and its
observed faults only. It would not establish native Linux GPU boot,
complete Vulkan/OpenGL behavior, physical halfword atomicity, parallel-host
ordering, robust out-of-range behavior, firmware/HFI/GMU bring-up, CPU IRQ
delivery or physical rendering. Those qualifications stay false.
