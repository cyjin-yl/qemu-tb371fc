/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Dual-DSI Tianma NT36532 (2944x1840, DSC 1.1 736x20, 144 Hz) synthetic-
 * reference MIPI DSI command/PPS/BTA endpoint for SM8250 DSI0 + DSI1.
 *
 * Models the digital MIPI DSI command receiver, Novatek 0xff page table,
 * VESA DSC 1.1 128-byte PPS parser, 144 Hz (DCS 0xb3 = 0x00) vs 30/60/120 Hz
 * (0xb3 = 0x40) refresh-rate control, TLMM GPIO 69 active-low hardware reset,
 * and Linux 6.12 msm dsi_cmd_dma_rx() RDBK0..3 BTA response packets.
 *
 * Non-claims: synthetic-reference digital protocol model only. No physical
 * panel OTP dump, optical luminance, gamma calibration, or pixel scanout
 * decompression is claimed.
 */
#ifndef HW_DISPLAY_QCOM_DSI_PANEL_NT36532_H
#define HW_DISPLAY_QCOM_DSI_PANEL_NT36532_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define TYPE_QCOM_DSI_PANEL_NT36532     "nt36532-dsi-panel-reference"
#define NT36532_PANEL_PROFILE_ID        UINT32_C(0x4e543533) /* "NT53" */
#define NT36532_PANEL_RESET_GPIO        69
#define NT36532_PANEL_TE_GPIO           66

/* Physical Tianma NT36532 Round 7/8 verified DSC 1.1 geometry. */
#define NT36532_PANEL_FULL_WIDTH        2944u
#define NT36532_PANEL_LINK_WIDTH        1472u
#define NT36532_PANEL_HEIGHT            1840u
#define NT36532_PANEL_SLICE_WIDTH       736u
#define NT36532_PANEL_SLICE_HEIGHT      20u
#define NT36532_PANEL_DSC_VERSION       0x11u /* VESA DSC 1.1 */
#define NT36532_PANEL_DSC_BPC           8u
#define NT36532_PANEL_DSC_BPP_X16       0x080u /* 8.0 bpp in 6.4 format */

/* Refresh-rate register DCS 0xb3 (page 0x10). */
#define NT36532_REFRESH_144HZ           0x00u
#define NT36532_REFRESH_STD             0x40u /* 30/60/120 Hz */

/* Synthetic panel ID bytes (0xda/0xdb/0xdc); 0x04 reflects lcm_otp_info=04. */
#define NT36532_SYNTH_ID1               0x04u
#define NT36532_SYNTH_ID2               0x36u
#define NT36532_SYNTH_ID3               0x32u

#define NT36532_PAGE_SLOTS              12u
#define NT36532_PPS_BYTES               128u

typedef struct QcomNt36532PanelCore {
    bool reset_asserted;
    bool sleep_out;
    bool display_on;
    bool te_enabled;
    bool dsc_enabled;
    bool link_dsc_enabled[2];
    bool link_pps_received[2];
    bool pps_received;
    bool pps_tianma_valid;

    uint8_t active_page;
    uint8_t max_return_size;
    uint8_t refresh_reg_b3;
    uint8_t dsc_reg_c0;
    uint8_t video_reg_bb;
    uint8_t wrctrld;
    uint8_t wrcabc;
    uint8_t brightness[2];

    /* Parsed VESA DSC 1.1 PPS summary fields */
    uint8_t pps[NT36532_PPS_BYTES];
    uint8_t pps_version;
    uint8_t pps_bpc;
    uint8_t pps_linebuf_depth;
    bool pps_block_pred_enable;
    bool pps_convert_rgb;
    uint16_t pps_bpp_x16;
    uint16_t pps_pic_width;
    uint16_t pps_pic_height;
    uint16_t pps_slice_width;
    uint16_t pps_slice_height;
    uint16_t pps_chunk_size;

    /* Compact indexed Novatek command pages (0x10, 0x20..0x2a, 0xf0) */
    uint8_t page_regs[NT36532_PAGE_SLOTS][256];

    /* Counters */
    uint64_t link_packets[2];
    uint64_t pps_updates;
    uint64_t bta_responses;
    uint64_t sw_resets;
    uint64_t hw_resets;
} QcomNt36532PanelCore;

void qcom_nt36532_panel_reset(QcomNt36532PanelCore *p);
void qcom_nt36532_panel_set_hw_reset(QcomNt36532PanelCore *p, bool asserted);
size_t qcom_nt36532_panel_handle_tx(QcomNt36532PanelCore *p, unsigned bank,
                                    const uint8_t *staged, size_t staged_len,
                                    bool bta_requested,
                                    uint8_t response_out[16]);
uint8_t qcom_nt36532_mipi_ecc(uint8_t b0, uint8_t b1, uint8_t b2);

struct QcomDsiHostPanelOps;
const struct QcomDsiHostPanelOps *qcom_nt36532_panel_host_ops(void);

#endif /* HW_DISPLAY_QCOM_DSI_PANEL_NT36532_H */
