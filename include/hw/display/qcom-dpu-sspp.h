/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef QCOM_DPU_SSPP_H
#define QCOM_DPU_SSPP_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* SM8250 SSPP source fetch, before the scaler, LM, DSPP and DSI pipeline. */
typedef struct QcomDpuSsppOps {
    /* Byte offsets in the latched MDSS register view, not GPU DWORD indices. */
    int (*reg_read32)(void *opaque, uint32_t offset, uint32_t *value);
    /* DPU virtual addresses. The device adapter must perform its SMMU lookup.
     * Return the number of bytes actually read; a short read is a DMA fault. */
    size_t (*dma_read)(void *opaque, uint64_t address, void *data, size_t size);
} QcomDpuSsppOps;

typedef struct QcomDpuSsppPlane {
    uint32_t source_base;
    uint32_t buffer_address;
    uint32_t stride;
    uint16_t width, height;
    uint16_t source_x, source_y;
    uint16_t output_x, output_y;
    uint8_t unpack[4];
    bool alpha_enabled;
    bool flip_x, flip_y;
} QcomDpuSsppPlane;

typedef struct QcomDpuSsppResult {
    size_t pixels_read;
    size_t dma_bytes_read;
    uint64_t fault_address;
    char error[160];
} QcomDpuSsppResult;

/* Decode the real SSPP source registers. Supported: interleaved, linear,
 * tight 8-bit four-component RGB(A), crop, stride and horizontal/vertical
 * flip. Unsupported format/rotation/decimation/multirect/scaling faults.
 * This does not claim to implement LM blending, postprocessing or a panel. */
int qcom_dpu_sspp_decode(const QcomDpuSsppOps *ops, void *opaque,
                        uint32_t source_base, QcomDpuSsppPlane *plane,
                        QcomDpuSsppResult *result);

/* Select a real parallel-multirect register view (rectangle 0 or 1).
 * The original entry point deliberately retains its solo-only contract.
 * Time-multiplexed rectangles remain unsupported. */
int qcom_dpu_sspp_decode_rect(const QcomDpuSsppOps *ops, void *opaque,
                             uint32_t source_base, unsigned rectangle,
                             QcomDpuSsppPlane *plane,
                             QcomDpuSsppResult *result);

/* Read one source scanline into RGBA byte order. A DMA fault retains only
 * fully fetched pixels in the output prefix and never reports completion.
 * The caller must not deliver an incomplete line as a completed frame. */
int qcom_dpu_sspp_read_line(const QcomDpuSsppOps *ops, void *opaque,
                           const QcomDpuSsppPlane *plane, uint32_t line,
                           uint8_t *rgba, size_t rgba_bytes,
                           QcomDpuSsppResult *result);

#endif
