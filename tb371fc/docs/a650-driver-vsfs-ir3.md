# Captured Qualcomm A650 VS/FS execution in the IR3 core

## Result and scope

The original Qualcomm GLES program from the A650 MRT capture can execute in the
QEMU production IR3 scalar core without translating or rewriting its instructions.
The vertex shader reaches END after eight instruction slots and produces the
three positions defined by the captured GLSL. The fragment shader reaches END
after four instruction slots and produces the exact 32-bit values recorded by the
five physical MRT cases.

This is an execution result for the production scalar core. It is not a new
physical-device run, a captured GPU command-stream replay, or proof that every
VS/FS feature is supported. QEMU device command submission, stage-state binding,
rasterization, and completion are verified separately by the integration owner.
The physical device was unavailable during this extension.

## Source and binary identity

The IR3 source, header, and preexisting regression test were copied from the
integration tree and independently matched against the published Git blobs at
PR96 commit `167c7be88f28438ddd0c270bd2b5ac6c1c581cdb`.
The baseline identities are recorded in
`tb371fc/evidence/adreno-ir3-vsfs-20261130/baseline.json`.

The captured program has format `0x8740`. Its four-byte little-endian length is
followed by a zlib stream. The full compressed program SHA256 is
`e66fd7b261cb4468bd8ed1c4e6ccab038c62acb026118d2d17736428c90c2e1b`;
the 10,716-byte inflated image SHA256 is
`be655193d8acba4c0004c4bd42211dfd55d4d76695a023cfa5eed66949a68535`.

The bounded extractor in `tb371fc/tests/decode_adreno_a650_program.py` follows
Mesa 25.1.9 `src/freedreno/decode/pgmdump2.c` for shader-info, 20-byte block
descriptors, 40-byte constant records, and register-count configuration. Its
32-byte outer descriptor table is explicitly identified as an extension verified
against this capture format. It retains unknown IO fields with
`binding_decoded=false`.

| Stage | Inflated code offset | Descriptor code bytes | Live slots through END | Config full/half vec4 counts |
| --- | --- | --- | --- | --- |
| FS | 0x960 | 32 | 4 | 3 / 0 |
| VS | 0x16dc | 512 | 8 | 1 / 1 |
| Secondary VS | 0x24d8 | 512 | 8 | 1 / 1 |

The two VS instruction images and their constant records are byte-identical.
The complete 512-byte VS descriptor is retained, including padding after END.
The original FS descriptor has 32 bytes; a separate 128-byte fetch-padded
artifact clearly marks its appended zero bytes as integration-generated data.

VS constant records establish these eight scalar words, in order:

```text
bf800000 40400000 bf800000 bf800000 bf800000 40400000 00000000 3f800000
```

Their record IDs are 0 through 7. FS `c0.xyzw` is a dynamic uniform: its test
values come from the original physical result records, not from a nonexistent
literal constant in the program binary.

Mesa's A650 disassembly of the VS is:

```text
cov.s32s16 hr0.x, r0.x
(rpt2)nop
mova a0.x, hr0.x
(rpt5)nop
mov.f32f32 r0.x, c<a0.x>
(ul)mov.f32f32 r0.y, c<a0.x + 3>
(rpt1)mov.f32f32 r0.z, (r)c1.z
end
```

The FS contains:

```text
(rpt3)mov.f32f32 r0.x, (r)c0.x
(rpt3)mov.f32f32 r1.x, (r)r0.x
(rpt3)mov.f32f32 r2.x, (r)r0.x
end
```

The executable tests deliberately configure their input register and constant
bindings. The code establishes which scalar registers it reads and writes, and
the binary preserves names including gl_VertexID and gl_Position, but no original
MMIO register setup was captured. The merged-register selection and complete
MRT output binding cannot be asserted from the undecoded IO words. Both merged
and separate-half core modes are tested; that is not an observation that the
driver selected both modes. All three FS output vectors are identical in this
capture, so those values cannot independently resolve their attachment ordering.

## Production changes

### Respect declared register allocation

`adreno_ir3_configure_registers(state, full_vec4, half_vec4)` must be called after
initialization and before writing stage inputs or executing instructions.

Mesa 25.1.9 `ir3.c:collect_reg_info()` calculates full allocation from the largest
scalar index shifted by two. For half registers it shifts by three in merged
mode, and by two in separate mode. `fd6_program.cc` programs each footprint as
the resulting maximum vec4 index plus one. Accordingly:

- Full scalar capacity is `full_vec4 * 4`.
- Separate-half scalar capacity is `half_vec4 * 4`.
- Merged half capacity is `full_vec4 * 8`, capped by this core's existing
  implemented encoded-register range.
- Shared full registers r48-r55, address registers, and predicates retain their
  separate access rules. Shared writes remain unsupported.

Without an explicit configuration, initialization preserves the original
standalone capacity. Invalid configurations fail without changing it.
Reconfiguration after execution starts is rejected.

All ordinary instruction register reads and writes use the limits. LDG validates
its entire destination vector before calling DMA. This specifically closes the
old authored fragment fixture's mismatch: an LDG beginning at scalar 17 and
loading four words reaches scalar 20, so five vec4 registers are insufficient
and six are required. Invalid vectors perform no DMA and commit no register
prefix. Stage owners must also use the checked register accessors for preloaded
VFD/system inputs and stage output reads.

### Keep unwritten constants unknown

`AdrenoIR3State.constant_valid` optionally supplies one byte per constant DWORD.
A null pointer retains the old contract that all supplied words are established.
With a validity array, a zero byte causes BAD_CONSTANT for that word, including
indirect addressing and repeated instruction sources.

This permits the command processor to upload sparse constant ranges without
inventing zero values in holes. A failed repeated instruction commits no
destination register changes. Earlier successful instructions remain visible,
and the failed shader does not reach END.

## Verification

All compilation and execution took place in CT102's `qemu-tb371fc-dev` container
under the independent `gpu-vsfs-ir3-1130` tmux session. The standalone tests compile
the same production `hw/display/qcom-adreno-ir3.c` with C11, optimization, and
`-Wall -Wextra -Werror`.

- The unchanged preexisting native IR3 regression passes all 17 groups.
- The new register/constant test passes four groups: full and half capacities;
  repeated and indirect accesses; complete LDG destination validation before
  DMA, including separate/merged half destinations; and sparse constants.
- The captured shader test passes 16 native invocations: three VS vertices and
  five FS input cases, each under both register modes.
- Four captured-code negative cases pass: absent FS constants, a hole inside
  a repeated FS constant read, a VS indirect constant hole after earlier
  instructions succeeded, and insufficient FS output register capacity.

The independent descriptor extractor produces the same VS, FS, and constant
SHA256 values as the files already used by the scalar-core execution test.
Build commands, raw logs, source hashes, input hashes, and descriptor metadata
are included under `tb371fc/evidence/adreno-ir3-vsfs-20261130`.

The header dependency audit uses the existing full QEMU build's Ninja database.
Five linked objects depend on `qcom-adreno-ir3.h`: IR3, SP, raster, A650, and the
Vulkan adapter. All must be rebuilt when the state structure changes; separately
compiled tools using this header require their own rebuild as well.

## QEMU fixture handoff

`tb371fc/tests/make_adreno_driver_vsfs_fixtures.py` creates five fixtures from the
same program and the five captured MRT color cases. Frozen outputs are under
`tb371fc/tests/fixtures/adreno-a650-driver-vsfs` with a hash manifest.

The fixtures use original SQE packet handlers through `cp_prefix_packets`:
CP_LOAD_STATE6_GEOM (0x32) uploads the eight VS literal words, and
CP_LOAD_STATE6_FRAG (0x34) uploads the selected four FS uniform words. They use
ST6_CONSTANTS, SS6_DIRECT, destination zero, and VS/FS shader blocks 8/12. The
command words are 0x00a04000 and 0x00704000 respectively. They do not preload
constant RAM or shader outputs through a host-side shortcut.

The diagnostic binds vertex ID to r0.x, position to r0.xyzw, disables vertex
fetch, and allocates the descriptor's full1/half1 VS and full3/half0 FS registers
in separate-half mode. MRT0 reads r0.xyzw. These choices are explicitly recorded
as diagnostic setup because the original driver MMIO bindings were not captured.

Each target repeats the exact captured RGBA8 pixel over the analytically covered
8x8 viewport, preserving 32 padding bytes per row. The generator never computes
an expected float-to-UNORM conversion. This expanded 8x8 image is not described
as a physical 8x8 capture. The expected execution counters are 64 fragments,
280 IR3 instruction slots, and 256 color bytes. Full QEMU execution of these
fixtures belongs to the integration evidence, separate from this agent's
scalar-core results.
