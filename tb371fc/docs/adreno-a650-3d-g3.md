# Adreno 650 3D Pipeline Slice G3 (`adreno-3d-g3`)

## Overview

Opt-in machine flag `-machine tb371fc,adreno-3d-g3=on` (default `off`, device property `qcom-adreno-a650.extended-3d-g3=on`, implies Slices G1+G2) adds direct `IR3 cat5` texture sampling (`SAM`, `SAML`, `ISAM`, `GETSIZE`) and Mesa 25.1.9 A6xx `A6XX_TEX_CONST` (64B) / `A6XX_TEX_SAMP` (16B) GPU-VA SMMU descriptor + texel fetching, keeping default strict negative tests and `VMState` streams untouched.

## Implemented Capabilities (Mesa 25.1.9 ISA & Descriptor Parity)

| Component | Mesa 25.1.9 Source | Scope |
| --- | --- | --- |
| `IR3 cat5` | `freedreno/isa/ir3-cat5.xml` | Direct `ISAM` (`0`), `SAM` (`3`), `SAML` (`5`), `GETSIZE` (`10`); full & half coordinates; `F16/F32/U16/U32/S16/S32` destination types; `WRMASK`: component n goes to `dst + n` (`ir3_legalize.c`, `ir3_dce.c`; until 2026-12-25 the model packed them) |
| Stage descriptor regs | `a6xx.xml` `SP_{VS,FS}_CONFIG` (`0xa823`/`0xab04`), `SP_{VS,FS}_TEX_COUNT` (`0xa822`/`0xa9a7`), `SP_{VS,FS}_TEX_SAMP` (`0xa8a0`/`0xa9e0`), `SP_{VS,FS}_TEX_CONST` (`0xa8a8`/`0xa9e4`) | Per-stage `NTEX` & `NSAMP` bounds and 64-bit GPU-VA descriptor tables translated through GPU SMMU CB2 |
| `A6XX_TEX_CONST` / `A6XX_TEX_SAMP` | `a6xx.xml`, `fdl/fd6_view.c` | Linear 2D `RGBA8_UNORM` (`0x30`), `RGBA32_FLOAT` (`0x82`), `RGBA32_UINT` (`0x83`), `R8_UNORM` (`0x03`), `R8G8_UNORM` (`0x0f`); `sRGB -> linear` decode; 6-way channel swizzles (`X/Y/Z/W/ZERO/ONE`); `NEAREST` and 2x2 `LINEAR` bilinear filters; `REPEAT`, `CLAMP_TO_EDGE`, `MIRROR_REPEAT`, and `CLAMP_TO_BORDER` wrap modes |

## Migration & Telemetry

- Conditional VMState subsection `qcom-adreno-a650/3d-g3` (`"A6G3"`, `0x41364733`) emitted only when `extended-3d-g3=on`.
- New read-only QOM counters on `/machine/adreno-a650`: `raster-texture-samples`, `raster-texture-bytes-read`.

## Non-Claims (Reserved for Slice G4+)

- Does not yet implement bindless (`S2EN_BINDLESS`) descriptor sets, 3D/cube/array textures, mipmap LOD filtering, or UBWC v3 tile decompression (planned for Slice G4).
