/* SPDX-License-Identifier: MIT */
#ifndef HW_QCOM_ADRENO_A2D_H
#define HW_QCOM_ADRENO_A2D_H

#include "hw/display/qcom-adreno-sp.h"

typedef enum AdrenoA2DStatus {
    ADRENO_A2D_COMPLETE,
    ADRENO_A2D_REGISTER_FAULT,
    ADRENO_A2D_UNSUPPORTED_STATE,
    ADRENO_A2D_MEMORY_FAULT,
} AdrenoA2DStatus;

typedef struct AdrenoA2DResult {
    uint32_t fault_register, fault_register_value;
    uint64_t fault_address;
    uint64_t pixels, bytes_written;
} AdrenoA2DResult;

/* Registers of the 2D engine: storage only, they are checked by the blit. */
bool adreno_a2d_register_known(uint32_t reg);

/*
 * One BLIT_OP_SCALE_2D event of CP_BLIT: a solid fill or an unscaled copy of
 * single-sampled surfaces, linear or TILE6_3, the latter also with UBWC flags.
 * The caller has seen the START/HLSQ/PC sequence of the unchanged SQE. Rows go
 * through the real GPU VA policy; rows written before a fault stay visible. Everything else is an
 * UNSUPPORTED_STATE that names the register.
 */
AdrenoA2DStatus adreno_a2d_blit(const AdrenoSPOps *ops, void *opaque,
                                AdrenoA2DResult *result);

/* Byte offset of a pixel; shared with the 3D pipeline (qcom-adreno-raster.c). */
bool adreno_surface_pixel_offset(unsigned tile_mode, uint32_t pitch,
                                 uint64_t array_pitch, unsigned cpp,
                                 uint32_t x, uint32_t y,
                                 uint64_t *pixel_off_out,
                                 uint64_t *block_off_out);

/* The texel of a UBWC block with this flag byte; false if the block has data. */
bool adreno_ubwc_fast_clear(uint8_t out[16], unsigned fmt, uint8_t flag);

#endif
