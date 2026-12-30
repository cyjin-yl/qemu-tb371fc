# Adreno 650 3D Pipeline Slice G4 (`adreno-3d-g4`)

Opt-in machine property `-machine tb371fc,adreno-3d-g4=on` (default `off`,
sets `extended-3d-g4=true` on `/machine/adreno-a650` and implies Slices G1, G2,
and G3) extends the bounded native Adreno 650 rasterization core in
`hw/display/qcom-adreno-raster.c` with A6xx `TILE6_3` 4 KiB macrotiled render
targets and textures plus UBWC v3 flag-buffer fast-clear materialization and
sampling.

## Upstream Mesa 25.1.9 Contract

All register addresses, bitfields, macrotile dimensions, and UBWC block sizes
follow Mesa 25.1.9 `a6xx.xml` and `src/freedreno/fdl/fd6_layout.c`:

- **`RB_RENDER_CNTL` (`0x8801`)**: enables `FLAG_MRTS` (bits `23:16`) per-MRT
  UBWC flag buffers when `adreno-3d-g4=on`. For an active UBWC-capable
  `TILE6_3` target the model rejects a nonzero flag address without the
  corresponding `FLAG_MRTS` bit. Linear targets ignore leftover flag addresses
  when their bit is clear. `FLAG_DEPTH` (bit `14`) remains strictly rejected
  because depth UBWC is not modeled in this slice.
- **`RB_MRT[i].BUF_INFO` (`0x8822 + 8i`)**: accepts `COLOR_TILE_MODE = TILE6_3 (3)`
  for `RGBA8` (`0x30`), `RGBA32F` (`0x82`), and `RGBA32UI` (`0x83`) with
  256-byte pitch alignment and 4096-byte array-pitch alignment. UBWC requires
  `TILE6_3`.
- **`RB_MRT_FLAG_BUFFER[i]` (`0x8903 + 3i`, `i = 0..7`)**:
  - `ADDR` (`0x8903 + 3i` / `0x8904 + 3i`, 64-byte aligned GPU VA)
  - `PITCH` (`0x8905 + 3i`): `PITCH[10:0] << 6`, `ARRAY_PITCH[28:11] << 7`
  - `PITCH` must be at least `ceil(surface_width / ubwc_block_width)` bytes so
    adjacent block rows cannot alias the same flag bytes.
  - Rejects VA overlap between any MRT color buffer and flag buffer.
- **`TILE6_3` 4 KiB macrotiling**:
  - Each 4 KiB macrotile contains `4 x 4` 256-byte UBWC blocks (`64x16` pixels
    for `cpp=4` RGBA8 with `16x4` blocks; `16x16` pixels for `cpp=16`
    RGBA32F/RGBA32UI with `4x4` blocks).
  - Macrotile stride is `pitch / 256` macrotiles per macrotile row.
  - Pixels within a block use Mesa's coordinate-interleaved offset
    `y2 x4 x3 x2 y1 x1 y0 x0` (bit 7 through bit 0).
  - Logical blocks within a macrotile use Mesa's XOR bank swizzle; for
    `cpp=16`, logical block `(1,0)` maps to physical block 7, and for `cpp=4`
    the 4-channel `x1` term is also folded into the block index.
- **UBWC v3 flag-buffer semantics**:
  - Flag `0x00`: uncompressed 256-byte block in backing `TILE6_3` storage.
  - Flag `0xff`: fast-clear zero (`0x00` RGBA8 / `0.0f` RGBA32F / `0` RGBA32UI).
  - Flag `0xfe`: fast-clear solid-one (`0xff` RGBA8 / `1.0f` RGBA32F / `1` RGBA32UI).
  - On partial pixel write to a `0xff`/`0xfe` block, RB materializes the full
    256-byte block to GPU-VA backing RAM, clears the flag byte to `0x00`, and
    applies the pixel update (preserving blending and write masks).
  - On `IR3 cat5` texture fetch (`A6XX_TEX_CONST` `dw[0].TILE_MODE = 3`,
    `dw[3].FLAG = 1`, `dw[7..8].FLAG_LO/HI`, `dw[10].FLAG_BUFFER_PITCH`),
    `FLAG_BUFFER_PITCH` must cover `ceil(width / ubwc_block_width)` flag bytes;
    TPL1 decodes `0xff`/`0xfe` directly without reading unmaterialized backing
    RAM, or reads the `TILE6_3` texel when `flag == 0x00`.
  - Unknown proprietary compressed flag bytes (`0x01..0xfd`) are strictly
    rejected (`ADRENO_RASTER_UNSUPPORTED_STATE` on RB write,
    `ADRENO_IR3_UNSUPPORTED` on texture read) instead of silently decoding
    garbage.

## Isolation, Migration & Telemetry

- Default `adreno-3d-g4=off` preserves every existing strict negative gate and
  emits zero extra `VMState` bytes.
- Enabling `adreno-3d-g4=on` appends conditional `VMState` subsection
  `qcom-adreno-a650/3d-g4` (`0x41364734` `"A6G4"`), rejecting `on`/`off`
  migration mismatches.
- Read-only QOM telemetry on `/machine/adreno-a650`:
  - `raster-ubwc-blocks-written`
  - `raster-ubwc-blocks-read`
  - `raster-ubwc-fast-clears`

## Verification

- Standalone C core suite: `tb371fc/tests/test_adreno_3d_g4.c` (default-off /
  G3-only / `FLAG_DEPTH` / alignment / overlap / compressed-flag `0x05` guards,
  independent Mesa TILE6_3 pixel/block offset expectations, minimum and
  undersized UBWC flag-pitch checks for RT and texture paths, Pass 1 64x16
  `TILE6_3` + UBWC fast-clear materialization, Pass 2 `IR3 cat5` `SAM` round-trip
  across `0x00`/`0xff`/`0xfe`, and RGBA32F `0xfe -> 1.0f`).
- Full-QEMU AFUC + SMMU CB2 suite: `tb371fc/tests/test_adreno_a650_3d_g4.py`
  (7 gates: default-off rejection, Pass 1 render-to-UBWC materialization, Pass 2
  sample-UBWC round-trip feeding Gate 2's actual QEMU RAM bytes back into Gate 3,
  and off→on/on→off rejection plus off→off/on→on migration acceptance).

## Non-Claims

This slice does **not** claim proprietary Qualcomm UBWC lossless compression
codecs (`0x01..0xfd`), depth/stencil UBWC (`RB_DEPTH_FLAG_BUFFER`), GMEM bin
resolves, host GPU acceleration, or Android SurfaceFlinger bring-up.
