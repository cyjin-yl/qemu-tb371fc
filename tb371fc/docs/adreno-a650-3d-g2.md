# Adreno 650 3D Pipeline Slice G2 (`adreno-3d-g2`)

## Overview

Opt-in machine flag `-machine tb371fc,adreno-3d-g2=on` (default `off`, device property `qcom-adreno-a650.extended-3d-g2=on`, implies Slice G1) extends the native Adreno A650 rasterizer with depth testing/writing, front/back stencil testing/operations, alpha blending, and per-MRT color write masks per Mesa 25.1.9 `a6xx.xml` & `adreno_common.xml`, while leaving default strict negative tests and `VMState` streams completely unchanged.

## Implemented Capabilities (Mesa 25.1.9 RB Register Parity)

| Capability Bit | Mesa 25.1.9 Registers | Scope |
| --- | --- | --- |
| `ADRENO_RASTER_CAP_DEPTH` | `RB_DEPTH_CNTL` (`0x8871`), `GRAS_SU_DEPTH_CNTL` (`0x8114`), `RB_DEPTH_BUFFER_INFO` (`0x8872`), `PITCH` (`0x8873`), `ARRAY_PITCH` (`0x8874`), `BASE` (`0x8875..0x8876`) | Linear `DEPTH6_16` (`Z16_UNORM`), `DEPTH6_24_8` (`Z24_UNORM_S8_UINT`), `DEPTH6_32` (`Z32_FLOAT`); all 8 `adreno_compare_func` ops; viewport Z scale/offset interpolation (`GRAS_CL_VPORT_ZOFFSET`/`ZSCALE`); early Z fail skips FS & color writes |
| `ADRENO_RASTER_CAP_STENCIL` | `RB_STENCIL_CONTROL` (`0x8880`), `GRAS_SU_STENCIL_CNTL` (`0x8115`), `RB_STENCIL_INFO` (`0x8881`), `PITCH` (`0x8882`), `ARRAY_PITCH` (`0x8883`), `BASE` (`0x8884..0x8885`), `REF` (`0x8887`), `MASK` (`0x8888`), `WRMASK` (`0x8889`) | Packed `Z24_UNORM_S8_UINT` high byte and separate `S8` buffer; single- and two-sided (`STENCIL_ENABLE_BF`) front/back funcs, masks, write masks, and all 8 `adreno_stencil_op` actions (`KEEP/ZERO/REPLACE/INCR_CLAMP/DECR_CLAMP/INVERT/INCR_WRAP/DECR_WRAP`) |
| `ADRENO_RASTER_CAP_BLEND_MASK` | `RB_MRT[i].CONTROL` (`0x8820+8i`), `BLEND_CONTROL` (`0x8821+8i`), `RB_BLEND_RED..ALPHA_F32` (`0x8860..0x8863`), `RB_BLEND_CNTL` (`0x8865`), `SP_BLEND_CNTL` (`0xa989`) | Separate RGB/Alpha blend factors (all 15 non-dual-source `adreno_rb_blend_factor` modes) and all 5 `a3xx_rb_blend_opcode` equations (`ADD/SUB/REV_SUB/MIN/MAX`) for `RGBA8` and `RGBA32F` (integer `RGBA32UI` blend rejected); per-MRT 4-bit `COMPONENT_ENABLE` write masks. `BLEND` and `BLEND2` must both match the per-MRT `RB_BLEND_CNTL.ENABLE_BLEND` bit; only `COMPONENT_ENABLE` and the inactive `ROP_CODE` may vary |

## Migration & Telemetry

- Conditional VMState subsection `qcom-adreno-a650/3d-g2` (`"A6G2"`, `0x41364732`) emitted only when `extended-3d-g2=on`, preserving baseline wire compatibility while blocking cross-profile migration.
- New read-only QOM counters on `/machine/adreno-a650`: `raster-depth-failed`, `raster-stencil-failed`, `raster-depth-bytes`, `raster-stencil-bytes`.

## Non-Claims (Reserved for Slices G3–G4)

- Does not yet implement `IR3 cat5` texture sampling (`SAM`/`ISAM`/`GETSIZE`, `TPL1` descriptors) or UBWC v3 render target compression/decompression.
- Does not model LRZ, MSAA > 1 sample, ROP logic ops, dual-source blending, or host GPU forwarding.
