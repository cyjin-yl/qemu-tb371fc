# Adreno 650 3D Pipeline Slice G1 (`adreno-3d-g1`)

## Overview

Opt-in machine flag `-machine tb371fc,adreno-3d-g1=on` (default `off`, device property `qcom-adreno-a650.extended-3d-g1=on`) extends the native Adreno A650 IR3 + raster pipeline (`hw/display/qcom-adreno-ir3.c`, `hw/display/qcom-adreno-raster.c`, `hw/arm/qcom-adreno-a650.c`) without altering any default-off behavior, strict negative tests (`test_adreno_ir3.c`, `test_adreno_raster.c`), or baseline `VMState` wire stream.

## Implemented Capabilities (Mesa 25.1.9 A6xx ISA & Register Parity)

| Capability Bit | Mesa 25.1.9 Source | Scope |
| --- | --- | --- |
| `ADRENO_RASTER_CAP_CAT4_SFU` | `freedreno/isa/ir3-cat4.xml`, `ir3_compiler_nir.c` | Unary SFU instructions `rcp` (`0`), `rsq` (`1`), `log2` (`2`), `exp2` (`3`), `sin` (`4`), `cos` (`5`), `sqrt` (`6`), half-precision `hrsq` (`9`), `hlog2` (`10`), `hexp2` (`11`), `(sat)` / `(abs)` / `(neg)` / `(rptN)` / `DST_CONV`, atomic domain range faults |
| `ADRENO_RASTER_CAP_FACE_CULL` | `a6xx.xml` `GRAS_SU_CNTL` (`0x8090`) | `CULL_FRONT` (bit 0), `CULL_BACK` (bit 1), `FRONT_CW` (bit 2) face culling before clipping/rasterization |
| `ADRENO_RASTER_CAP_PRIMITIVES` | `adreno_pm4.xml` `pc_di_primtype`, `a6xx.xml` `PC_PRIMITIVE_CNTL_0` (`0x9b00`) / `PC_RESTART_INDEX` (`0x9803`) | `DI_PT_TRILIST` (`4`), `DI_PT_TRIFAN` (`5`), `DI_PT_TRISTRIP` (`6`, alternating odd-triangle winding flip), `D3D_VERTEX_ORDERING`, indexed `PRIMITIVE_RESTART` |
| `ADRENO_RASTER_CAP_INDEXED_DRAW` | `adreno_pm4.xml` `vgt_draw_initiator_a4xx`, `a4xx_index_size`, `a6xx.xml` `PC_DRAW_INDX_BASE` (`0x9e04..0x9e05`), `FIRST_INDX` (`0x9e06`), `MAX_INDICES` (`0x9e07`) | Real GPU-VA SMMU index buffer DMA for `INDEX4_SIZE_8_BIT` (`u8`), `INDEX4_SIZE_16_BIT` (`u16`), `INDEX4_SIZE_32_BIT` (`u32`) with `VFD_INDEX_OFFSET` base vertex and strict bounds/fault checking |
| `ADRENO_RASTER_CAP_INSTANCING` | `a6xx.xml` `PC_DRAW_NUM_INSTANCES` (`0x9e0c`), `VFD_DECODE[i].INSTR` (`0xa090+2i` bit 17 `INSTANCED`), `STEP_RATE` (`0xa091+2i`) | Multi-instance loops (`NUM_INSTANCES >= 1`), per-instance VFD attribute fetch with divisor (`step_rate == 0` constant or `instance / step_rate`), `gl_InstanceID` (`VFD_INSTANCE_START_OFFSET`) |

## Migration & Telemetry

- Conditional VMState subsection `qcom-adreno-a650/3d-g1` (`"A6G1"`, `0x41364731`) is emitted only when `extended-3d-g1=on`, keeping default-off migration bit-identical while rejecting cross-profile loads.
- New read-only QOM counters on `/machine/adreno-a650`: `raster-triangles-culled`, `raster-instances`, `raster-indices-fetched`.

## Non-Claims (Reserved for Subsequent 3D Slices)

- Does not yet implement depth/stencil testing, alpha blending, or per-MRT write masks (planned for Slice G2).
- Does not yet implement `IR3 cat5` texture sampling (`SAM`/`ISAM`/`GETSIZE`, `TPL1` descriptors) or UBWC render target encode/decode (planned for Slices G3–G4).
- Does not claim host GPU acceleration, OEM SQE firmware execution, or cycle-accurate silicon timing.
