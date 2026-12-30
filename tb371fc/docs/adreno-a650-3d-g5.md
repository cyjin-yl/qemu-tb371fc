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
     `0xa98c` before any fragment executes.
   - Feeds the finite fragment-exported depth directly into the late-Z
     `Z16_UNORM` / `Z24_UNORM_S8_UINT` / `Z32_FLOAT` depth test & write
     (`raster-depth-exports++`).
   - `SP_OUTPUT_INFO` (`0xacc0`) is the 2D blit destination format and does
     not select the 3D FS export format. The 3D output format is `SP_FS_OUTPUT`
     (`0xa996+i`), checked against `RB_MRT[i].BUF_INFO` format and integer
     adjustment at draw configure time. A stale `0xacc0` value has no effect
     on 3D target selection or validation.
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
4. **A6xx Bindless Descriptor Sets (`SP_BINDLESS_BASE[0..4]` `0xab10..0xab19`)**:
   - `a6xx.xml`: 5 descriptor-set base pointers with `DESC_SIZE` (`1=16B`,
     `3=64B`; `2` rejected) and `SP_{VS,FS}_CONFIG` `BINDLESS_TEX` (bit 0) /
     `BINDLESS_SAMP` (bit 1).
   - `ir3-cat5.xml`: `S2EN_BINDLESS=1` (bit 51), `BASE` (`(bits 20:19 << 1) |
     bit 47`), supporting `CAT5_BINDLESS_IMM (6)` and
     `CAT5_BINDLESS_UNIFORM (5)` / `CAT5_BINDLESS_NONUNIFORM (2)` via GPU-VA
     SMMU DMA (`raster-bindless-samples++`).

## Isolation, Migration & Verification

With `extended-3d-g6=on`, a single-channel `FMT6_16_FLOAT` target uses
`RB_MRT[i].BUF_INFO = 0x17` for linear storage or `0x317` for `TILE6_3`,
with matching shader export format `0x17`. Mesa's `fd6_tiled_memcpy.cc`
uses 32×4 storage tiles, while `fd6_layout.c` gives each 16×4 half its own
UBWC flag. A fast clear expands only the selected 128 bytes. Single-level
2D R16F textures support linear and tiled sampling, including tiled UBWC
fast clears. The sampler supplies `(R, 0, 0, 1)` before swizzling. Split
RG8 surfaces and R16F storage-image operations remain unsupported.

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
  `0x8820` and `0xa996` with stale `0xacc0`) and `tb371fc/tests/test_adreno_a650_3d_g5.py` (12-gate full-QEMU AFUC +
  SMMU CB2 test covering exact default-off KILL rejection, combined KILL +
  bindless trilinear mipmap + `gl_FragDepth`, G5 mismatch rejection, and the
  complete G2/G3 matching/mismatching migration matrix).
- Non-claims: no derivative-based implicit LOD (`ddx`/`ddy`), no 3D/cube/array
  textures, no bindless UBO/SSBO/image stores, no host GPU acceleration.
