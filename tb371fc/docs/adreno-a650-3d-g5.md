# Adreno 650 3D Pipeline Slice G5 (`adreno-3d-g5`)

Opt-in machine property `-machine tb371fc,adreno-3d-g5=on` (default `off`,
sets `extended-3d-g5=true` on `/machine/adreno-a650` and implies Slices G1..G4)
adds four core Vulkan/Turnip and OpenGL ES 3.2 fragment/texture capabilities to
the native Adreno 650 IR3 + rasterizer core:

## Upstream Mesa 25.1.9 Contract

1. **`IR3 cat0 KILL` (`discard` with late-Z)**:
   - `ir3-cat0.xml`: `cat=0`, `opc=5` (`0101`), `COMP1 (54:53)` selecting
     `p0.{x,y,z,w}`, `INV1 (52)` inverting the condition. Reserved bits `32..36`,
     `37..39`, and `45..47` must be zero; other encodings are rejected.
   - Enabled exclusively for fragment shaders under `adreno-3d-g5=on`. Killed
     fragments halt cleanly and skip depth, stencil, and color writes
     (`raster-fragments-killed++`).
2. **`SP_FS_OUTPUT_CNTL0` (`0xa98c`) `DEPTH_REGID` (`gl_FragDepth`)**:
   - `a6xx.xml`: bits `15:8` select a full GPR (`0..191`; `0xfc` = disabled).
     When `RB_FS_OUTPUT_CNTL0.FRAG_WRITES_Z` (`0x880b` bit 1) is set, the
     SP source is required and a disabled `0xfc` source is rejected at
     `0xa98c` before any fragment executes. Turnip sets this bit for
     `writes_pos` in `tu_shader.cc`. The existing SP-only depth export
     remains supported with `0x880b = 0`. Other RB output bits are rejected.
   - Feeds the finite fragment-exported depth directly into the late-Z
     `Z16_UNORM` / `Z24_UNORM_S8_UINT` / `Z32_FLOAT` depth test & write
     (`raster-depth-exports++`).
3. **2D Mipmapped Textures (`MIPLVLS`, `PITCHALIGN`, `SAML` filters & LOD)**:
   - `fdl_pitch()` minifies the base pitch and then aligns to
     `64 << PITCHALIGN`; it does not recompute pitch from the minified width.
   - Non-`TILE_ALL` mips narrower than 16 texels use linear layout. Tiled mip
     slices use 16-row height alignment before the next slice offset.
   - `SAML` uses `XY_MIN`; non-LOD sampling uses `XY_MAG`. Signed fixed-point
     `LOD_BIAS` is applied before `MIN_LOD`/`MAX_LOD` and `[0, MIPLVLS]` clamps.
     `MIN_LOD`, `MAX_LOD`, and `A6XX_TEX_MEMOBJ_6.MIN_LOD_CLAMP` are 12-bit
     unsigned fixed-point values with radix 8 (raw value divided by 256).
   - `MIPFILTER_LINEAR_NEAR=0` selects the nearest mip; `=1` interpolates
     between `floor(lod)` and `ceil(lod)`.
   - `UNNORM_COORDS` of the sampler makes the coordinates count texels of
     level 0; no LOD is computed. It is refused for 3D textures.
4. **A6xx Bindless Descriptor Sets (`SP_BINDLESS_BASE[0..4]` `0xab10..0xab19`)**:
   - `a6xx.xml`: 5 descriptor-set base pointers with `DESC_SIZE` (`1=16B`,
     `3=64B`; `2` rejected) and `SP_{VS,FS}_CONFIG` `BINDLESS_TEX` (bit 0) /
     `BINDLESS_SAMP` (bit 1).
   - `ir3-cat5.xml`: `S2EN_BINDLESS=1` (bit 51), `BASE` (`(bits 20:19 << 1) |
     bit 47`), supporting `CAT5_BINDLESS_IMM (6)` and
     `CAT5_BINDLESS_UNIFORM (5)` / `CAT5_BINDLESS_NONUNIFORM (2)` via GPU-VA
     SMMU DMA (`raster-bindless-samples++`).

## Draw, blit and compute registers

The A650 trace field `mrt` shows `RB_MRT[0].BUF_INFO` at `0x8822`.
For a draw, `0x8822 + 8i` selects storage format in bits 7:0, tile mode in
9:8 and swap in 14:13. For example, `0x362` is tiled RGBA16F. The model
checks `SP_FS_MRT[i].REG` (`0xa996 + i`) against the format alone, plus
bit 9 for RGBA32UI. `SP_FS_OUTPUT[i].REG` (`0xa98e + i`) selects the
source register and precision. The [G2 blend checks](adreno-a650-3d-g2.md)
apply independently to each active target.

The G6 2D path dispatches at `PC_2D_EVENT_CMD` (`0x9c00`). In a solid
clear with `GRAS_2D_BLIT_CNTL` and `RB_2D_BLIT_CNTL` both `0x03f03780`,
bit 7 selects solid color, bits 15:8 select `0x37` (RGB10A2), bits 23:20
enable all channels and bits 28:24 select `R2D_FLOAT16`. For this format
Mesa's `tu_clear_blit.cc` uses `RB_2D_DST_INFO` (`0x8c17`) format `0x37`
and `SP_2D_DST_FORMAT` (`0xacc0`) value `0xf310`. Its bits 10:3 encode
`0x62` (RGBA16F) and bits 15:12 encode mask `0xf`. Requiring the two
format fields to be equal would reject this pair before destination DMA.
This conversion belongs to the blit path. A 3D RGB10A2 target still
requires `0x37` at `0xa996 + i` regardless of any previous `0xacc0`.

Compute dispatch reads `SP_CS_CONFIG` (`0xa9bb`) in `qcom-adreno-sp.c`.
It checks `ENABLED` at bit 8 and reads the texture and sampler counts
from bits 16:9 and 21:17. Draws use separate `SP_VS_CONFIG` (`0xa823`)
and `SP_FS_CONFIG` (`0xab04`). A draw trace alone cannot establish the
compute configuration or the outcome of a compute dispatch.

## Isolation, Migration & Verification

With `extended-3d-g6=on`, a single-channel `FMT6_16_FLOAT` target uses
`RB_MRT[i].BUF_INFO = 0x17` for linear storage or `0x317` for `TILE6_3`,
with matching shader export format `0x17`. Mesa's `fd6_tiled_memcpy.cc`
uses 32×4 storage tiles, while `fd6_layout.c` gives each 16×4 half its own
UBWC flag. A fast clear expands only the selected 128 bytes. Single-level
2D R16F textures support linear and tiled sampling, including tiled UBWC
fast clears. The sampler supplies `(R, 0, 0, 1)` before swizzling. Split
RG8 surfaces and R16F storage-image operations remain unsupported.

2D copies and clears (`CP_BLIT`) take a UBWC source or destination in RGBA8,
10_10_10_2 as a destination, RG16 UNORM/FLOAT/UINT, R32 FLOAT/UINT, RGBA16
UNORM/FLOAT/UINT and RGBA32 FLOAT/UINT, in `TILE6_3` and without a component
swap. Other formats with flags are refused. macOS's WindowServer copies RG16UI
surfaces so. Flag `0xfe` stands for 1.0, or for the integer 1 in UINT formats;
for the 16-bit UINT and the R32 formats this follows the measured RGBA32UI and
RGBA32F cases and has not been measured itself.

RG16UI (`0x46`) and RGBA16UI (`0x63`) are color targets too, linear or
`TILE6_3`, with half or full exports and without blending, and textures for
`ISAM` and `ISAML` with U16 or U32 results. A full export above 65535 is
stored as 65535; what the hardware does is not measured. Storage images of
these formats are refused.

Use `-trace adreno_a650_draw_write` to inspect the phase before each draw
write. The expected order is `PIPE_EVENT_CMD`, `CP_EVENT_START`,
`HLSQ_DRAW_CMD`, `PC_DRAW_CMD`. A rejected raster operation at the last
step raises the raster hardware or DMA interrupt once. A premature PC
write still raises a microcode error without starting rasterization.

- Default `adreno-3d-g5=off` keeps every strict negative test and `VMState`
  stream unchanged. The default-off end-to-end case enables G1..G4, uses an
  always-pass depth test and a baseline triangle list, then reaches fragment
  instruction 2 and verifies that cat0 KILL is rejected with the exact fault PC
  and opcode while color/depth remain unchanged. Opt-in `adreno-3d-g5=on`
  appends conditional `VMState` subsection `qcom-adreno-a650/3d-g5`
  (`0x41364735` `"A6G5"`). G1..G5 subsections all track load presence and reject
  cross-profile migration in both directions; G2/G3 also verify matching
  off/off and on/on migration succeeds.
- `raster-fragments-attempted` counts fragment candidates independently of
  completed output. G5 `max_fragments` limits these attempts, so all-KILL and
  all-late-Z-rejected draws still consume the bounded invocation budget. G1..G4
  retain completed-output budgeting, and early-Z rejection does not consume it;
  the G2 standalone suite covers all four non-G5 profiles.
- Verified by `tb371fc/tests/test_adreno_3d_g5.c` (UBSan standalone core suite,
  including non-power-of-two pitch, TILE6_3 linear mip fallback, distinct
  `XY_MAG`/`XY_MIN`, LOD bias/clamp, and small-budget all-KILL/all-depth-reject
  cases, plus depth and blend register contract checks for `0x880b`, `0xa98c`,
  `0x8820` and `0xa996` with stale `0xacc0`) and
  `tb371fc/tests/test_adreno_a650_3d_g5.py` (12-gate full-QEMU AFUC +
  SMMU CB2 test covering exact default-off KILL rejection, combined KILL +
  bindless trilinear mipmap + `gl_FragDepth`, G5 mismatch rejection, and the
  complete G2/G3 matching/mismatching migration matrix).
- `LINELIST`, `LINESTRIP` and `POINTLIST` are drawn for the driver-state
  subset: lines as parallelograms from `LINEHALFWIDTH` and `LINE_MODE`, points
  as squares from the size that the vertex shader writes or
  `GRAS_SU_POINT_SIZE`, within `GRAS_SU_POINT_MINMAX`, with their S and T.
  Neither is culled (`lines_and_points()` in
  `tb371fc/tests/test_adreno_raster.c`). Which pixel a slanted line's ends own
  has not been compared with hardware.
- A vertex format with fewer components than the register mask gives 0, 0, 0, 1
  for the rest.
- `DSXPP.1`/`DSYPP.1` where the pixels of a quad took different ways: the
  difference to a pixel that is not there is 0. The APIs leave it undefined.
- Non-claims: no derivative-based implicit LOD (`ddx`/`ddy`), no 3D/cube/array
  textures, no bindless UBO/SSBO/image stores, no host GPU acceleration.

## Speed: decoded programs

A window of macOS 27 has a fragment shader of 48512 instructions, of which
about 5400 run for each pixel. `adreno_ir3_decode()` takes the program apart
once for a draw: each common instruction of categories 0 to 3 becomes the
function for its operation, with register indices and with constants whose
modifiers are already applied. The arithmetic is the code that
`adreno_ir3_step()` uses. An instruction that is not decoded, or that would
fail, goes through `adreno_ir3_step()`, which reports the fault; so the results
and the faults are the same. `test_adreno_3d_g6.c` compares both on 400000
random programs. A mix of MAD, MUL, ADD and MOV takes 8 ns for an instruction
instead of 28 (one host, GCC -O2).

Shared registers, category 4 and the parts between `predt`, `predf` and
`prede` are decoded too.

## Speed: 16 pixels at a time

`adreno_ir3_run_wide()` runs up to 16 fibers of one decoded program together.
Their registers lie side by side, so one instruction is one operation of the
host's AVX2 or AVX-512 vectors; the functions are compiled for both and chosen
at run time. Lanes that take different ways of a branch take turns until they
are at the same place again. What is not decoded (textures, derivatives,
`bary.f`) is done lane by lane with `adreno_ir3_step()`. Without AVX2 an x86
host runs the pixels one by one as before.

The rasterizer collects four quads of a triangle for it, in raster order, if
the shader stores nothing and depth is tested after it. Depth, blending and the
targets follow pixel by pixel. If anything stands in the way (a fault, pixels
of a quad that separate before a derivative, the budget), nothing of the 16 has
been written yet, and they run one by one: that path alone reports faults and
counts. `test_adreno_ir3.c` compares lanes and single fibers on random programs
with branches and predication, `test_adreno_3d_g5.c` a draw in both ways.

A draw or a blit also keeps the pages that it writes mapped until its end,
instead of a translation for every pixel.

With macOS 27 in QEMU on one host with four cores: the lock screen after the
display was off came after 46 s instead of about 90 s, the longest submission
of that run took 19 s instead of 75 s and more, and copying a frame to the
screen 41 ms instead of 117 ms to 175 ms.
