# Adreno 650 3D Pipeline Slice G5 (`adreno-3d-g5`)

Opt-in machine property `-machine tb371fc,adreno-3d-g5=on` (default `off`,
sets `extended-3d-g5=true` on `/machine/adreno-a650` and implies Slices G1..G4)
adds four core Vulkan/Turnip and OpenGL ES 3.2 fragment/texture capabilities to
the native Adreno 650 IR3 + rasterizer core:

## Upstream Mesa 25.1.9 Contract

1. **`IR3 cat0 KILL` (`discard` with late-Z)**:
   - `ir3-cat0.xml`: `cat=0`, `opc=5` (`0101`), `COMP1 (54:53)` selecting
     `p0.{x,y,z,w}`, `INV1 (52)` inverting the condition.
   - Enabled exclusively for fragment shaders under `adreno-3d-g5=on`. Killed
     fragments halt cleanly and skip depth, stencil, and color writes
     (`raster-fragments-killed++`).
2. **`SP_FS_OUTPUT_CNTL0` (`0xa98c`) `DEPTH_REGID` (`gl_FragDepth`)**:
   - `a6xx.xml`: bits `15:8` select a full GPR (`0..191`; `0xfc` = disabled).
   - Feeds the finite fragment-exported depth directly into the late-Z
     `Z16_UNORM` / `Z24_UNORM_S8_UINT` / `Z32_FLOAT` depth test & write
     (`raster-depth-exports++`).
3. **2D Mipmapped Textures (`MIPLVLS`, `PITCHALIGN`, `SAML` NEAREST & Trilinear)**:
   - `a6xx.xml` + `fd6_layout.c`: computes per-level linear mipmap offsets and
     pitches aligned to `64 << PITCHALIGN` across `0..MIPLVLS`.
   - `SAML` clamps float LOD to `[0, MIPLVLS]` and executes either nearest-mip
     selection (`MIPFILTER_LINEAR_NEAR=0`) or trilinear interpolation between
     `floor(lod)` and `ceil(lod)` (`MIPFILTER_LINEAR_NEAR=1`).
4. **A6xx Bindless Descriptor Sets (`SP_BINDLESS_BASE[0..4]` `0xab10..0xab19`)**:
   - `a6xx.xml`: 5 descriptor-set base pointers with `DESC_SIZE` (`1=16B`,
     `3=64B`; `2` rejected) and `SP_{VS,FS}_CONFIG` `BINDLESS_TEX` (bit 0) /
     `BINDLESS_SAMP` (bit 1).
   - `ir3-cat5.xml`: `S2EN_BINDLESS=1` (bit 51), `BASE` (`(bits 20:19 << 1) |
     bit 47`), supporting `CAT5_BINDLESS_IMM (6)` and
     `CAT5_BINDLESS_UNIFORM (5)` / `CAT5_BINDLESS_NONUNIFORM (2)` via GPU-VA
     SMMU DMA (`raster-bindless-samples++`).

## Isolation, Migration & Verification

- Default `adreno-3d-g5=off` keeps every strict negative test and `VMState`
  stream unchanged. Opt-in `adreno-3d-g5=on` appends conditional `VMState`
  subsection `qcom-adreno-a650/3d-g5` (`0x41364735` `"A6G5"`).
- Verified by `tb371fc/tests/test_adreno_3d_g5.c` (UBSan standalone core suite)
  and `tb371fc/tests/test_adreno_a650_3d_g5.py` (2-gate full-QEMU AFUC + SMMU
  CB2 test exercising default-off rejection plus a combined `KILL` + bindless
  trilinear mipmap + `gl_FragDepth` draw).
- Non-claims: no derivative-based implicit LOD (`ddx`/`ddy`), no 3D/cube/array
  textures, no bindless UBO/SSBO/image stores, no host GPU acceleration.
