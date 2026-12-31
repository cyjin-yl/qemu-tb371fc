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

/* Instructions of one draw: 2560x1600 pixels with a shader of 1000. */
#define ADRENO_RASTER_DEFAULT_LIMITS \
    { 1024 * 1024, 65536, 64 * 1024 * 1024, 16 * 1024 * 1024, UINT64_C(4096000000) }

/* Opt-in Adreno A650 3D pipeline capabilities (default 0 preserves strict subset). */
#define ADRENO_RASTER_CAP_CAT4_SFU     (UINT32_C(1) << 0)
#define ADRENO_RASTER_CAP_FACE_CULL    (UINT32_C(1) << 1)
#define ADRENO_RASTER_CAP_PRIMITIVES   (UINT32_C(1) << 2)
#define ADRENO_RASTER_CAP_INDEXED_DRAW (UINT32_C(1) << 3)
#define ADRENO_RASTER_CAP_INSTANCING   (UINT32_C(1) << 4)
#define ADRENO_RASTER_CAP_G1_ALL       UINT32_C(0x1f)
#define ADRENO_RASTER_CAP_DEPTH        (UINT32_C(1) << 5)
#define ADRENO_RASTER_CAP_STENCIL      (UINT32_C(1) << 6)
#define ADRENO_RASTER_CAP_BLEND_MASK   (UINT32_C(1) << 7)
#define ADRENO_RASTER_CAP_G2_ALL       UINT32_C(0xff)
#define ADRENO_RASTER_CAP_TEXTURES     (UINT32_C(1) << 8)
#define ADRENO_RASTER_CAP_G3_ALL       UINT32_C(0x1ff)
#define ADRENO_RASTER_CAP_UBWC         (UINT32_C(1) << 9)
#define ADRENO_RASTER_CAP_G4_ALL       UINT32_C(0x3ff)
#define ADRENO_RASTER_CAP_G5_EXT       (UINT32_C(1) << 10)
#define ADRENO_RASTER_CAP_G5_ALL       UINT32_C(0x7ff)
#define ADRENO_RASTER_CAP_DRIVER_STATE (UINT32_C(1) << 11)
#define ADRENO_RASTER_CAP_G6_ALL       UINT32_C(0xfff)

typedef struct AdrenoRasterResult {
    AdrenoRasterStatus status;
    AdrenoRasterStage stage;
    AdrenoIR3Status ir3_status;
    uint32_t fault_register, fault_register_value;
    uint64_t fault_address, fault_pc, fault_instruction;
    size_t fault_bytes_completed;
    /* The texture's descriptor, when a shader's texture access is refused. */
    uint32_t fault_descriptor[8];
    bool fault_write;
    uint32_t vertex_count, fault_vertex, fault_x, fault_y;
    uint64_t vertex_shader_va, fragment_shader_va, color_va;
    uint32_t color_pitch;
    uint64_t color_array_pitch;
    uint64_t vertices_completed, triangles_completed;
    /* Fragment candidates admitted past the max_fragments budget check. */
    uint64_t fragments_attempted, fragments_completed;
    uint64_t samples_tested, instructions, color_bytes_written;
    uint64_t shader_bytes_read, shader_bytes_written;
    uint32_t shader_permissions_checked[2];
    uint64_t triangles_culled, instances_completed, indices_fetched;
    uint64_t fragments_depth_failed, fragments_stencil_failed;
    uint64_t depth_bytes_written, stencil_bytes_written;
    uint64_t texture_samples, texture_bytes_read;
    uint64_t ubwc_blocks_written, ubwc_blocks_read, ubwc_fast_clears;
    uint64_t fragments_killed, bindless_samples, depth_exports;
} AdrenoRasterResult;

/* Configuration registers this bounded native pipeline actually consumes. */
bool adreno_raster_register_known(uint32_t reg);
bool adreno_raster_register_known_caps(uint32_t reg, uint32_t caps);

/*
 * The device calls this only after actual DRAW EVENT/START/HLSQ/PC sequencing.
 * Draw counts come from PC_DRAW_INITIATOR/NUM_INSTANCES/NUM_INDICES. This core
 * fetches VFD vertices and VS/FS IR3 instructions through GPU-VA DMA callbacks,
 * runs the native programs, and writes enabled RB MRTs through the same real DMA policy.
 * It uses read_reg/read_gpu/write_gpu and shader_constants from AdrenoSPOps,
 * not workgroup callbacks. Constants retain per-word initialization state.
 *
 * Bounded scope: automatic-index triangle lists, one instance, ordinary
 * F32 x1/x2/x3/x4 VFD attributes and smooth center-perspective VPC inputs.
 * Up to eight disjoint linear RGBA8/RGBA32F/RGBA32UI targets, full component
 * masks, full-width FS exports and one layer/sample. No textures/depth/stencil/
 * blend/UBWC. Disabled target slots consume neither registers nor memory.
 * Clip-space W is positive, Z is inside the clip volume, and viewport
 * coordinates lie on the exact 1/256 grid advertised by A6xx Mesa.
 * Varying triangles must remain inside the XY clip volume. Position-only
 * XY clipping requires every resulting intersection to lie on that grid.
 * Samples exactly on edges use the ownership rule checked against physical
 * A650 captures in the stated single-sample subset. RGBA8 conversion follows
 * the measured finite-F32 transition rule described in adreno-a650-unorm8.md.
 * Prior real DMA effects remain visible after any fault; COMPLETE requires
 * every invoked native shader to reach END and every enabled color write to
 * succeed. A fragment completes once all its targets succeed; earlier actual
 * stores remain visible if a later target or page faults. color_* identifies
 * the first enabled attachment; color_bytes_written sums all attachments.
 */
AdrenoRasterStatus adreno_raster_draw(const AdrenoSPOps *ops, void *opaque,
                                       const AdrenoRasterLimits *limits,
                                       AdrenoRasterResult *result);
AdrenoRasterStatus adreno_raster_draw_caps(const AdrenoSPOps *ops, void *opaque,
                                            const AdrenoRasterLimits *limits,
                                            uint32_t caps,
                                            AdrenoRasterResult *result);
const char *adreno_raster_status_name(AdrenoRasterStatus status);

#endif
