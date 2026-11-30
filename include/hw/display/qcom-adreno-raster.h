/* SPDX-License-Identifier: MIT */
#ifndef HW_QCOM_ADRENO_RASTER_H
#define HW_QCOM_ADRENO_RASTER_H

#include "hw/display/qcom-adreno-sp.h"

typedef enum AdrenoRasterStatus {
    ADRENO_RASTER_COMPLETE,
    ADRENO_RASTER_BAD_ARGUMENT,
    ADRENO_RASTER_REGISTER_FAULT,
    ADRENO_RASTER_UNSUPPORTED_STATE,
    ADRENO_RASTER_RESOURCE_LIMIT,
    ADRENO_RASTER_SHADER_FETCH_FAULT,
    ADRENO_RASTER_VERTEX_FETCH_FAULT,
    ADRENO_RASTER_IR3_FAULT,
    ADRENO_RASTER_UNSUPPORTED_GEOMETRY,
    ADRENO_RASTER_COLOR_CONVERSION_FAULT,
    ADRENO_RASTER_MEMORY_FAULT,
} AdrenoRasterStatus;

typedef enum AdrenoRasterStage {
    ADRENO_RASTER_VERTEX,
    ADRENO_RASTER_FRAGMENT,
    ADRENO_RASTER_COLOR_WRITE,
} AdrenoRasterStage;

typedef struct AdrenoRasterLimits {
    size_t max_shader_bytes;
    uint32_t max_vertices;
    uint64_t max_samples, max_fragments, instruction_budget;
} AdrenoRasterLimits;

#define ADRENO_RASTER_DEFAULT_LIMITS \
    { 1024 * 1024, 65536, 64 * 1024 * 1024, 16 * 1024 * 1024, 100000000 }

typedef struct AdrenoRasterResult {
    AdrenoRasterStatus status;
    AdrenoRasterStage stage;
    AdrenoIR3Status ir3_status;
    uint32_t fault_register, fault_register_value;
    uint64_t fault_address, fault_pc, fault_instruction;
    size_t fault_bytes_completed;
    bool fault_write;
    uint32_t vertex_count, fault_vertex, fault_x, fault_y;
    uint64_t vertex_shader_va, fragment_shader_va, color_va;
    uint32_t color_pitch;
    uint64_t color_array_pitch;
    uint64_t vertices_completed, triangles_completed, fragments_completed;
    uint64_t samples_tested, instructions, color_bytes_written;
    uint64_t shader_bytes_read, shader_bytes_written;
    uint32_t shader_permissions_checked[2];
} AdrenoRasterResult;

/* Configuration registers this bounded native pipeline actually consumes. */
bool adreno_raster_register_known(uint32_t reg);

/*
 * The device calls this only after actual DRAW EVENT/START/HLSQ/PC sequencing.
 * Draw counts come from PC_DRAW_INITIATOR/NUM_INSTANCES/NUM_INDICES. This core
 * fetches VFD vertices and VS/FS IR3 instructions through GPU-VA DMA callbacks,
 * runs the native programs, and writes RB MRT0 through the same real DMA policy.
 * It uses read_reg/read_gpu/write_gpu and shader_constants from AdrenoSPOps,
 * not workgroup callbacks. Constants retain per-word initialization state.
 *
 * Bounded scope: automatic-index triangle lists, one instance, ordinary
 * F32 x1/x2/x3/x4 VFD attributes and smooth center-perspective VPC inputs.
 * Sysmem linear RGBA8, single sample; no textures/depth/stencil/blend/UBWC.
 * Clip-space W is positive, Z is inside the clip volume, and viewport
 * coordinates lie on the exact 1/256 grid advertised by A6xx Mesa.
 * Varying triangles must remain inside the XY clip volume. Position-only
 * XY clipping requires every resulting intersection to lie on that grid.
 * Samples exactly on edges use the ownership rule checked against physical
 * A650 captures in the stated single-sample subset. RGBA8 conversion follows
 * the measured finite-F32 transition rule described in adreno-a650-unorm8.md.
 * Prior real DMA effects remain visible after any fault; COMPLETE requires
 * every invoked native shader to reach END and every color write to succeed.
 */
AdrenoRasterStatus adreno_raster_draw(const AdrenoSPOps *ops, void *opaque,
                                       const AdrenoRasterLimits *limits,
                                       AdrenoRasterResult *result);
const char *adreno_raster_status_name(AdrenoRasterStatus status);

#endif
