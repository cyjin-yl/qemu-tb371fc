# Native A650 VS-to-FS linkage against the physical joint capture

## Result and scope

The renderer now carries executed vertex-shader outputs through VFD attribute
fetch, SP/VPC linkage, center-sample perspective interpolation, unmodified
captured BARY.F instructions, the fragment program and SMMU-checked RGBA8
stores. Expected pixels never enter shader inputs, interpolation values or
initial render-target memory.

The full QEMU diagnostic executed all six physical cases with separate and
merged register configurations: 12 completed draws, 36 vertices and 256
fragments. Every RGBA8 pixel and row-padding byte matched the captured output.
Two additional read-only targets faulted through the real SMMU write path,
retained the entire canary buffer and published no completed draw. The binary
is an incremental rebuild/relink, SHA256
f83af6d21b686a107f4efcbebbeb58766a25155cd9e94b1c0f7364f3d3972129;
all five users of changed shader state were recompiled.

Host QTest programs emulated MMIO, GPU virtual-memory page tables and guest
RAM. A small guest CPU payload performs SCM context-bank binding. The
original SQE CP_LOAD_STATE6_GEOM, CP_LOAD_STATE6_FRAG and CP_DRAW_INDX_OFFSET
handlers execute under an explicit diagnostic bootstrap. Authenticated
SQE/ZAP startup is still omitted. This is not a guest graphics-driver boot or
an Android displayed frame.

Only MRT0 RGBA8 is written by the raster backend. Physical MRT1 float and MRT2
integer-bit outputs were measured, and all three output register vectors are
checked by scalar-core replay; multi-target raster DMA is not claimed.

## Physical evidence and numerical limits

The Android C probe creates an 8x8 EGL pbuffer and performs six input sets from
source and again after driver-program reload. It ran as shell UID 2000 on the
connected Adreno 650. All 12 physical draws passed transform feedback, RGBA8,
float-reference, integer-bit permutation and untouched-background checks.
Source and reloaded outputs were byte-identical.

The initial 2,111-byte saved program is a little-endian expanded length
followed by zlib. Its 17,356-byte expansion exactly equals the later
uncompressed saved program. Both shader instruction streams are unchanged.
The capture manifest records source, program, input and readback hashes and
extraction offsets. No device shared library, original firmware or FDT is
shipped.

The core replay executes the real VS before deriving geometry and linked
varyings: 36 VS executions and 256 FS executions across both register modes.
RGBA8 is byte-exact. The first five cases also have bit-exact float words.
The perspective_w case, with vertex W values 1, 2 and 4, retains 12 differing
float words per register mode, maximum absolute error 5.96046448e-08. The
original 2^-20 absolute comparison limit is unchanged. The double-precision
interpolation formula is a bounded numerical model, not proof of bit-exact
silicon rounding for every binary32 input.

## Execution details

BARY.F consumes caller-owned triples of actual VS output words. Its immediate
selects the scalar VPC slot. Repeat advances that slot only when requested by
the encoding. I/J are read before repeated destination writes, including the
final EI write that overlaps the original coordinate register. EI releases
inputs only after successful completion. Failed repeats restore registers,
counters and input-release state through the instruction transaction. Finite
double results are checked against binary32 range before conversion; a
finite-overflow counterexample verifies rollback.

The raster configuration decodes up to 32 fetch descriptors and 32 ordinary
F32 x1/x2/x3/x4 attributes. It validates fetch indices, offsets, register
footprints and overlapping input destinations. Permission-aware GPU memory
callbacks read inputs. SP output masks and VPC destinations map each enabled
smooth scalar input to an actual VS result register.

Coverage uses the existing measured single-sample edge ownership. Positive W
is divided out for screen positions. At each covered sample, barycentric
weights are divided by the three W values and normalized exactly once.
These I/J values enter native fragment registers; BARY.F does not apply a
second correction. Disabled VPC slots are not read or copied.

The extension supports smooth center-sample interpolation of finite
full-width values on the existing exact subpixel grid. Flat/half
interpolation, centroid/sample modes, point-coordinate replacement,
instanced or converted vertex formats and varying clipping are rejected.
Position-only clipping remains available. Textures, depth, blending, MSAA,
UBWC, authenticated startup and display scanout remain outside this change.

## Dependency ownership and merged-base alignment

The candidate initially used published PR96 commit
167c7be88f28438ddd0c270bd2b5ac6c1c581cdb plus an explicitly identified local
snapshot of the existing register-footprint and stage-constant work from
/work/gpu-vsfs-ir3-1130/repo and /work/dbd0-vsfs-20261130/repo.

PR96 subsequently published that work as
63ae197fbc02f070bf914dab8314bfb761727c09 and merged into
feat/tb371fc-native-adreno-execution-cf805 through
f303d9f6643d4cdd5e7a617c1e938a26905fa029. Every functional dependency source and
supporting test was compared against the published content. They are
byte-identical; sp.h differs only by a trailing blank line. The raster header
changes are comments only. Both legacy triangle fixtures are also identical.
The prior unpublished-dependency blocker is therefore resolved.

PR100 merges that integrated base through a normal two-parent commit. Existing
owner files and history are retained, and the PR diff now contains the new
BARY.F, joint fixtures and raster linkage rather than duplicate dependencies.
No owner branch was rewritten. SP and Vulkan sources remain unchanged.

The initial partial snapshot is checkpoint d793b5d8. The pure local BARY.F
patch is d707fd3f995509344f36374f81effcb431b0ce1d, and the pure raster patch is
59955048fe9bffefb29138cf92bff1b71cffdf9d. Their published commits and exact
source comparison are retained in the dependency/alignment manifests.

The source and ABI used by the tested QEMU binary are unchanged by alignment;
only branch ancestry, documentation and an EOF blank line change. No extra
runtime result is claimed for this publication-only update. All functional
results above were executed on the same implementation, not inherited from
an earlier owner's test qualification.

## Reproduce

From the repository root, build the scalar-core replay:

    cc -std=c11 -O2 -Wall -Wextra -Werror -fsanitize=undefined \
       -fno-sanitize-recover=all -Iinclude \
       hw/display/qcom-adreno-ir3.c tb371fc/tests/test_adreno_ir3_joint.c \
       -lm -o /tmp/adreno-joint-core
    /tmp/adreno-joint-core

The production raster replay also executes the existing raster regression:

    cc -std=c11 -O2 -Wall -Wextra -Werror -fsanitize=undefined \
       -fno-sanitize-recover=all -Iinclude \
       hw/display/qcom-adreno-ir3.c hw/display/qcom-adreno-raster.c \
       tb371fc/tests/test_adreno_raster_joint.c -lm -o /tmp/adreno-joint-raster
    /tmp/adreno-joint-raster

The QEMU diagnostic requires a built binary and externally supplied original
SQE firmware. It generates 12 fixtures from the committed own-GLSL program,
capture manifest and raw readback arrays:

    python3 tb371fc/tests/test_adreno_joint_qemu.py \
       --qemu /absolute/path/qemu-system-aarch64 \
       --sqe /absolute/path/a650_sqe.fw \
       --out /fresh/output/directory

The native probe and NDK instructions are in tb371fc/tests/native-a650-joint/.
The integrated report is
tb371fc/tests/results/adreno-a650-joint-20261130.json.

## Primary ISA and register basis

Mesa 25.1.9 primary sources are also retained at
/work/android-graphics-cf805-20261129/sources/mesa-25.1.9:

- [IR3 category 2](https://gitlab.freedesktop.org/mesa/mesa/-/blob/mesa-25.1.9/src/freedreno/isa/ir3-cat2.xml):
  BARY.F opcode, flat flag, repeat and source encoding.
- [IR3 instruction definitions](https://gitlab.freedesktop.org/mesa/mesa/-/blob/mesa-25.1.9/src/freedreno/ir3/instr-a3xx.h)
  and [legalization](https://gitlab.freedesktop.org/mesa/mesa/-/blob/mesa-25.1.9/src/freedreno/ir3/ir3_legalize.c):
  input lifetime and A6xx BARY.F scheduling/flags.
- [A6xx registers](https://gitlab.freedesktop.org/mesa/mesa/-/blob/mesa-25.1.9/src/freedreno/registers/adreno/a6xx.xml)
  and [program linkage emission](https://gitlab.freedesktop.org/mesa/mesa/-/blob/mesa-25.1.9/src/gallium/drivers/freedreno/a6xx/fd6_program.cc):
  VFD attributes, SP outputs, VPC slots and I/J destinations.

QTest register settings are authored from these definitions and decoded
shader register use. They are not a stock-driver command-stream capture.
