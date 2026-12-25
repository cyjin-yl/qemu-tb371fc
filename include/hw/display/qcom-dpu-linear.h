/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef HW_DISPLAY_QCOM_DPU_LINEAR_H
#define HW_DISPLAY_QCOM_DPU_LINEAR_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include "hw/display/qcom-dpu-sspp.h"

#define QCOM_DPU_LINEAR_TYPE "qcom-sm8250-dpu-linear"
#define QCOM_DPU_LINEAR_BASE UINT64_C(0x0ae00000)
#define QCOM_DPU_VBIF_BASE UINT64_C(0x0aeb0000)
#define QCOM_DPU_VBIF_SIZE 0x1040u
#define QCOM_DPU_LINEAR_SID 0x820u
#define QCOM_DPU_LINEAR_REV 0x60000000u
#define QCOM_DPU_LINEAR_MAX_DIM 4096u
#define QCOM_DPU_DSC_COUNT 4u
#define QCOM_DPU_DSC_REGS (0x140u / 4u)

/* Offsets and dimensions follow the SM8250 6.0 catalog. All public API
 * addresses are MDSS-relative, including the MDP +0x1000 displacement. */
typedef struct QcomDpuLinearBank {
    uint32_t top[0x494 / 4];
    uint32_t ctl[6][0x1e0 / 4];
    uint32_t sspp[8][0x1f8 / 4];
    uint32_t lm[6][0x320 / 4];
    uint32_t intf[4][0x2c0 / 4];
    uint32_t pp[6][0xd4 / 4];
    uint32_t merge[3][2];
    uint32_t dsc[QCOM_DPU_DSC_COUNT][QCOM_DPU_DSC_REGS];
    uint32_t dsc_ctl[QCOM_DPU_DSC_COUNT];
} QcomDpuLinearBank;

typedef struct QcomDpuLinear {
    QcomDpuLinearBank shadow;
    QcomDpuLinearBank queued;
    QcomDpuLinearBank active;
    uint32_t flush[6];
    uint32_t start_mask;
    uint32_t irq_enable[3];
    uint32_t irq_status[3];
    uint32_t intf_irq_enable[4];
    uint32_t intf_irq_status[4];
    uint32_t tear_irq_enable[2];
    uint32_t tear_irq_status[2];
    uint32_t vbif_clk_force[2];
    uint32_t vbif_in_rd_lim[3];
    uint32_t vbif_in_wr_lim[3];
    uint32_t vbif_amemtype[2];
    uint32_t vbif_halt_ctrl0;
    uint32_t vbif_qos_rp_remap[16];
    uint32_t vbif_qos_lvl_remap[16];
    uint32_t frames[4];
    uint8_t enabled_intfs;
    bool dsc_enabled;
    char error[160];
} QcomDpuLinear;

typedef struct QcomDpuLinearWindow {
    uint32_t offset, size;
} QcomDpuLinearWindow;
extern const QcomDpuLinearWindow qcom_dpu_linear_windows[];
extern const size_t qcom_dpu_linear_window_count;
extern const QcomDpuLinearWindow qcom_dpu_dsc_windows[];
extern const size_t qcom_dpu_dsc_window_count;

typedef struct QcomDpuLinearLayout {
    uint32_t width, height, htotal, vtotal, frame_pixels;
    uint32_t half_width[2];
    uint8_t interfaces;
    uint8_t mixers[2];
    uint8_t controllers[2];
    bool dsc_active;
    uint8_t dsc_blocks[2];
    uint16_t dsc_slice_width, dsc_slice_height;
    uint16_t dsc_bpp_x16, dsc_chunk_size;
} QcomDpuLinearLayout;

void qcom_dpu_linear_reset(QcomDpuLinear *s);
void qcom_dpu_linear_set_dsc(QcomDpuLinear *s, bool enabled);
int qcom_dpu_linear_read(QcomDpuLinear *s, uint32_t offset, uint32_t *value);
int qcom_dpu_linear_write(QcomDpuLinear *s, uint32_t offset, uint32_t value);
int qcom_dpu_vbif_read(QcomDpuLinear *s, uint32_t offset, uint32_t *value);
int qcom_dpu_vbif_write(QcomDpuLinear *s, uint32_t offset, uint32_t value);
bool qcom_dpu_linear_irq(const QcomDpuLinear *s);
int qcom_dpu_linear_layout(QcomDpuLinear *s, QcomDpuLinearLayout *layout);
/* Latch only flushed blocks at a programmed video boundary. */
void qcom_dpu_linear_latch(QcomDpuLinear *s);
/* Write a complete candidate frame. The caller must publish it only on
 * success; DMA faults never promote a partly fetched buffer. */
int qcom_dpu_linear_render(QcomDpuLinear *s, const QcomDpuSsppOps *dma,
                           void *opaque, const QcomDpuLinearLayout *layout,
                           uint8_t *rgba, size_t length,
                           QcomDpuSsppResult *result);
/* A real timing boundary exists independently of fetch success. Failure
 * sets underrun as well as vsync; neither fabricates a displayed image. */
void qcom_dpu_linear_boundary(QcomDpuLinear *s, uint8_t interfaces,
                             bool fetch_ok);

#endif
