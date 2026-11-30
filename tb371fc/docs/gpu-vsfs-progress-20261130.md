# A650 VS/FS continuation: captured programs through native device execution

## Result and physical acceptance boundary

The same native VS and FS saved from the physical TB371FC's Qualcomm GLES
program now execute through the original SQE constant-load and draw handlers,
HLSQ stage constants, the production IR3 core, native rasterization, and real
SMMU-protected color writes. The device integration suite passes **19/19**:
nine successful execution scenarios and ten expected fault scenarios.

This is not a new physical-device run. The saved physical program is a simple
`gl_VertexID` fullscreen VS with a uniform-color FS. The new joint probe for
vertex transformations, nonconstant varyings, fragment arithmetic/branches,
perspective interpolation, distinct MRT exports and binary reload is prepared,
but the actual TB371FC is unavailable. The newly accessible Windows ADB server
only exposes a redroid x86_64 emulator. No emulator result is presented as a
physical Adreno 650 result.

General VS/FS functionality on the physical target is therefore **not yet
accepted**. Ordinary varying interpolation, arbitrary clip W, textures and
general MRT storage remain outside the current QEMU raster implementation.
Authenticated SQE/ZAP startup, the existing GMU power/clock frontier and Android
display scanout are also not completed by these changes.

## What changed

### Load actual shader constants through the original firmware

The first diagnostic attempt stopped in the original SQE at PC `0xcb`,
instruction `0x9803f806`, on a write to `HLSQ_LOAD_STATE_FRAG_CMD` (`0xb9a0`).
The device lacked this constant-load behavior; replacing the shader with an
LDG-based hand-authored program had bypassed that missing path.

The device now implements the GEOM (`0xb820`/`0xb823`) and FRAG
(`0xb9a0`/`0xb9a3`) command/data ports for VS and FS constants. The original
`CP_LOAD_STATE6_GEOM` and `CP_LOAD_STATE6_FRAG` handlers perform the writes.
Direct constants come from the actual packet data. Indirect constants come
from GPU virtual memory through the existing SMMU and permission checks.
The supported indirect form uses the four-vec4 destination/count alignment
emitted by Mesa's `fd6_const.cc`; this is a stated implementation subset.

Every constant DWORD has its own validity byte. A sparse upload does not turn
unwritten slots into zeros. A DMA failure keeps the successful load prefix,
and an unfinished load blocks dispatch and keeps the engine busy. Unsupported
state blocks, source forms, ranges, extra DATA words and unknown status reads
stop explicitly. Reset invalidates our knowledge of the constants; it does
not claim that physical SRAM has been zeroed. Used shader/HLSQ state retains
the existing conservative migration admission rule.

`HLSQ_*_CNTL.CONSTLEN` bounds the constants visible to each stage. Its low
eight bits encode groups of four vec4 registers, so one unit provides a
16-DWORD allocation. The native VS uploads eight literal words; the FS uploads
four uniform words. The rest of the declared allocation remains unreadable
unless explicitly written.

### Respect the shader's register allocation

The IR3 core now enforces the configured full/half register footprint. Separate
half registers and merged half registers use their respective allocation
rules. VFD/system-value input writes and VS/FS output reads use checked accessors,
and LDG validates its entire destination vector before starting DMA.

This exposed a real defect in the old hand-authored triangle fixture: it
declared five full vec4 registers, but a four-word load at scalar register 17
and the subsequent output reached scalar 20, requiring six vec4 registers.
The fixture declaration is corrected. Its ALU-to-memory delay and global-load
completion wait also now follow Mesa's scheduling constraints: a six-slot
NOP delay precedes LDG, and END carries SY. The saved physical pixels are not
changed to accommodate these corrections.

### Run the captured vertex shader without invented vertex buffers

The captured VS uses `gl_VertexID`, with no vertex attribute fetch. Zero VFD
fetch/decode is now supported. An unused decode-step register does not need
to be initialized, and this path performs no vertex-buffer or palette DMA.

The shader generates `(-1,-1,0,1)`, `(3,-1,0,1)` and `(-1,3,0,1)`. Its
oversized triangle needs XY clipping. The raster core clips against the four
canonical XY planes, then triangulates the resulting polygon. The current
subset still requires W=1, Z inside the clip volume, and exact 1/256-grid
window coordinates for the final intersections. Nonrepresentable cases stop
instead of selecting an unmeasured rounding rule. Scissor rectangles larger
than the viewport do not permit writes outside the clipped viewport.

## Native program identity

The bounded descriptor extractor follows Mesa's Qualcomm program decoder and
retains unknown IO fields explicitly. It does not locate programs by scanning
for the first END or guess the driver's complete output binding.

| Artifact | Bytes | SHA256 |
| --- | ---: | --- |
| Physical `program.bin` | 1,381 | `e66fd7b261cb4468bd8ed1c4e6ccab038c62acb026118d2d17736428c90c2e1b` |
| Complete native VS descriptor | 512 | `7a889155cb7fb1d87dbd114e0bc30bbe5e18ede5bd7d244f28c19fb31f7d4eaa` |
| Native FS descriptor | 32 | `275568dc5f1da46cac344d0665ad2dd885675f81f4f7eea53e3bb680ed4589f0` |

The complete VS padding is retained. The FS fetch buffer explicitly appends
96 zero bytes to satisfy the 128-byte instruction-fetch allocation; the
original 32-byte instruction payload is unchanged. Dynamic FS constants come
from the saved physical result records. All three FS output vectors are
checked in the standalone IR3 test. Device-level storage currently checks
MRT0 RGBA8 only; identical vectors in this old capture cannot establish the
original hardware attachment order.

The original GPU MMIO command stream was not captured. Diagnostic stage
registers bind the proven code and constants. The 8x8 target replicates the
saved uniform-color pixel over the explicitly configured fullscreen coverage;
it is not described as a newly captured 8x8 physical image.

## Executed validation

The final QEMU binary SHA256 is
`2f43824ed7861b5553883b52ecbdb8d1c22a60c3b13fd8ae0ff53c49a73ed8ba`.
Compilation and execution occurred inside CT102's `qemu-tb371fc-dev` container.
This is an incremental rebuild and relink. Actual Ninja dependency records
identified all five linked IR3-header consumers: IR3, SP, raster, A650 and the
Vulkan adapter. All five were rebuilt; the last register-validation corrections
then rebuilt A650 and raster again, preserving the validated prior overrides. A final
rebuild after removing three extra EOF blank lines produces byte-identical
objects for all five consumers and a byte-identical QEMU binary; the existing
runtime results therefore apply exactly to the published source build.

| Check | Observed result |
| --- | --- |
| Captured VS/FS device integration | 19/19, including nine successful executions and ten expected rejections |
| Each of five saved physical uniform colors | 64 fragments, 280 IR3 instructions, 256 color bytes; exact target and padding |
| Original SQE direct/indirect and split constant uploads | Exact pixels; ordered loads and nonzero destination ranges work |
| Two draws sharing loaded constants | Two completed draws with twice the actual shader and color work |
| Missing/out-of-allocation constants and underdeclared FS registers | Fault, no completed draw or color write |
| Short/long direct loads, wrong stage, unsupported indirect granularity | Fault at the actual original handler/device port |
| Unmapped indirect source, page-crossing fault and read-only target | Actual SMMU/DMA faults; no false completion |
| Unchanged standalone IR3 regression | 17 groups pass |
| New IR3 register/constant boundary tests | 4 groups pass |
| Same captured shader instructions in the IR3 core | 16 successful invocations and 4 expected faults |
| Independent clipping/constant checks | 8/8 |
| Independent stage-input checks | 11/11 |
| Existing raster C regression | 6 groups pass |
| Original DRAW handler against the retained physical corpus | 26/26; unchanged visible bytes and target padding |
| Original CP_EXEC_CS, LABEL double draw and authored read-only target | All targeted regressions pass |
| New physical joint probe | Six offline input/reference checks pass; physical execution remains false |

The normal device case consumes all 24 ring DWORDs, returns to WAITIN, leaves
the CP error and interrupt state clear, and clears busy only after the real
shader/color work. The baseline fixture uses 154 original SQE steps. Fault
tests require the target to remain unchanged, no completed draw, and busy
state to remain asserted.

The separate retained 26-case physical corpus passes 26/26 after the strictly
validated native-template upgrade. Its original capture manifests, inputs and
pixel oracles remain unchanged; see the integrated machine-readable report
for the final comparison result and template provenance.

## Reproduction and evidence

```sh
python3 tb371fc/tests/test_adreno_driver_vsfs.py \
  --qemu /path/to/qemu-system-aarch64 \
  --sqe /path/to/externally-supplied/a650_sqe.fw \
  --out /path/to/new-output-directory
```

The runner verifies the external SQE hash, installs the original constant-load
and draw handlers in an explicitly labeled diagnostic bootstrap, and saves
every command stream, result, target and failure log. It does not complete or
claim authenticated firmware startup.

- [Integrated machine-readable result](../tests/results/gpu-vsfs-progress-20261130.json)
- [Build and device runtime evidence](../evidence/gpu-vsfs-20261130/README.md)
- [Captured-program extraction and IR3 details](a650-driver-vsfs-ir3.md)
- [Physical joint probe, exact acceptance conditions and current connection limit](../tests/results/adreno-a650-vsfs-physical-20261130/README.md)

The physical probe saves transform feedback and three differently ordered MRT
outputs, then deletes the original GL program, reloads its saved binary,
restores uniforms and reruns all six inputs. Acceptance requires twelve actual
draws and byte-identical results across the two program objects. The perspective
case uses W values 1, 2 and 4 and explicitly rejects the screen-linear image.
These are prepared acceptance conditions, not completed hardware results.

## Primary implementation references

The checked local source is Mesa 25.1.9:

- `src/freedreno/registers/adreno/adreno_pm4.xml`: LOAD_STATE6 packet fields,
  state blocks and sources.
- `src/freedreno/registers/adreno/a6xx.xml`: HLSQ ports, CONSTLEN, VFD controls
  and full/half footprint fields.
- `src/gallium/drivers/freedreno/a6xx/fd6_const.cc` and `fd6_program.cc`:
  constant emission, resource allocation and stage configuration.
- `src/freedreno/ir3/ir3_delay.c`, `ir3_legalize.c` and `ir3_compiler_nir.c`:
  ALU-to-memory delay, SY dependencies and shader output handling.
- `src/freedreno/decode/pgmdump2.c`: Qualcomm program descriptors.

The physical program-binary round-trip checks follow the
[OpenGL ES 3.0 specification](https://registry.khronos.org/OpenGL/specs/es/3.0/es_spec_3.0.pdf).
