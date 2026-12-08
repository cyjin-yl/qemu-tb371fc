/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Pure C core for the Dual-DSI Tianma NT36532 DSC 1.1 synthetic-reference
 * MIPI DSI panel endpoint. Independent of QEMU headers for standalone
 * sanitizer testing.
 */
#include "hw/display/qcom-dsi-panel-nt36532.h"
#include <string.h>

static const uint8_t nt36532_page_ids[NT36532_PAGE_SLOTS] = {
    0x10, 0x20, 0x21, 0x23, 0x24, 0x25, 0x26, 0x27, 0x2a, 0x2b, 0x2c, 0xf0,
};

static int page_slot(uint8_t page)
{
    for (unsigned i = 0; i < NT36532_PAGE_SLOTS; i++) {
        if (nt36532_page_ids[i] == page) {
            return (int)i;
        }
    }
    return -1;
}

static uint16_t dsi_crc16(const uint8_t *data, size_t len)
{
    uint16_t crc = 0xffffu;
    for (size_t i = 0; i < len; i++) {
        crc ^= data[i];
        for (unsigned b = 0; b < 8; b++) {
            crc = (crc >> 1) ^ ((crc & 1u) ? 0x8408u : 0u);
        }
    }
    return crc;
}

/* MIPI DSI 24-bit packet header 6-bit ECC (MIPI DSI Specification v1.3). */
uint8_t qcom_nt36532_mipi_ecc(uint8_t b0, uint8_t b1, uint8_t b2)
{
    uint32_t d = (uint32_t)b0 | ((uint32_t)b1 << 8) | ((uint32_t)b2 << 16);
    static const uint32_t masks[6] = {
        0x00f12cb7u, /* P0 */
        0x00f2555bu, /* P1 */
        0x00749a6du, /* P2 */
        0x00b8e38eu, /* P3 */
        0x00df03f0u, /* P4 */
        0x00effc00u, /* P5 */
    };
    uint8_t ecc = 0;
    for (unsigned i = 0; i < 6; i++) {
        uint32_t v = d & masks[i];
        uint8_t parity = 0;
        while (v) {
            parity ^= (uint8_t)(v & 1u);
            v >>= 1;
        }
        ecc |= (uint8_t)(parity << i);
    }
    return ecc;
}

static void nt36532_soft_reset(QcomNt36532PanelCore *p)
{
    p->sleep_out = false;
    p->display_on = false;
    p->te_enabled = false;
    p->dsc_enabled = false;
    p->link_dsc_enabled[0] = p->link_dsc_enabled[1] = false;
    p->link_pps_received[0] = p->link_pps_received[1] = false;
    p->pps_received = false;
    p->pps_tianma_valid = false;
    p->active_page = 0x10;
    p->max_return_size = 1;
    p->refresh_reg_b3 = NT36532_REFRESH_STD;
    p->dsc_reg_c0 = 0x00;
    p->video_reg_bb = 0x03;
    p->wrctrld = 0x00;
    p->wrcabc = 0x00;
    p->brightness[0] = 0x00;
    p->brightness[1] = 0x00;
    memset(p->pps, 0, sizeof(p->pps));
    p->pps_version = 0;
    p->pps_bpc = 0;
    p->pps_linebuf_depth = 0;
    p->pps_block_pred_enable = false;
    p->pps_convert_rgb = false;
    p->pps_bpp_x16 = 0;
    p->pps_pic_width = 0;
    p->pps_pic_height = 0;
    p->pps_slice_width = 0;
    p->pps_slice_height = 0;
    p->pps_chunk_size = 0;
    memset(p->page_regs, 0, sizeof(p->page_regs));
    p->page_regs[0][0xb3] = NT36532_REFRESH_STD;
    p->page_regs[0][0xbb] = 0x03;
    p->page_regs[0][0xda] = NT36532_SYNTH_ID1;
    p->page_regs[0][0xdb] = NT36532_SYNTH_ID2;
    p->page_regs[0][0xdc] = NT36532_SYNTH_ID3;
}

void qcom_nt36532_panel_reset(QcomNt36532PanelCore *p)
{
    bool reset_pin = p->reset_asserted;
    memset(p, 0, sizeof(*p));
    p->reset_asserted = reset_pin;
    nt36532_soft_reset(p);
}

void qcom_nt36532_panel_set_hw_reset(QcomNt36532PanelCore *p, bool asserted)
{
    if (asserted == p->reset_asserted) {
        return;
    }
    p->reset_asserted = asserted;
    if (asserted) {
        nt36532_soft_reset(p);
        p->hw_resets++;
    }
}

static void parse_pps(QcomNt36532PanelCore *p, unsigned bank,
                      const uint8_t *payload, size_t len)
{
    if (len != NT36532_PPS_BYTES) {
        return;
    }
    memcpy(p->pps, payload, NT36532_PPS_BYTES);
    p->pps_version = payload[0];
    p->pps_bpc = (uint8_t)(payload[3] >> 4);
    p->pps_linebuf_depth = (uint8_t)(payload[3] & 0x0fu);
    p->pps_block_pred_enable = ((payload[4] >> 5) & 1u) != 0;
    p->pps_convert_rgb = ((payload[4] >> 4) & 1u) != 0;
    p->pps_bpp_x16 = (uint16_t)(((payload[4] & 0x03u) << 8) | payload[5]);
    p->pps_pic_height = (uint16_t)(((uint16_t)payload[6] << 8) | payload[7]);
    p->pps_pic_width = (uint16_t)(((uint16_t)payload[8] << 8) | payload[9]);
    p->pps_slice_height = (uint16_t)(((uint16_t)payload[10] << 8) | payload[11]);
    p->pps_slice_width = (uint16_t)(((uint16_t)payload[12] << 8) | payload[13]);
    p->pps_chunk_size = (uint16_t)(((uint16_t)payload[14] << 8) | payload[15]);
    p->link_pps_received[bank & 1u] = true;
    p->pps_received = true;
    p->pps_updates++;
    p->pps_tianma_valid =
        p->pps_version == NT36532_PANEL_DSC_VERSION &&
        p->pps_bpc == NT36532_PANEL_DSC_BPC &&
        p->pps_bpp_x16 == NT36532_PANEL_DSC_BPP_X16 &&
        p->pps_pic_height == NT36532_PANEL_HEIGHT &&
        (p->pps_pic_width == NT36532_PANEL_LINK_WIDTH ||
         p->pps_pic_width == NT36532_PANEL_FULL_WIDTH) &&
        p->pps_slice_height == NT36532_PANEL_SLICE_HEIGHT &&
        p->pps_slice_width == NT36532_PANEL_SLICE_WIDTH &&
        p->pps_chunk_size == NT36532_PANEL_SLICE_WIDTH &&
        p->pps_block_pred_enable &&
        p->pps_convert_rgb;
}

static void apply_dcs_write(QcomNt36532PanelCore *p, unsigned bank,
                            uint8_t cmd, const uint8_t *params, size_t nparams)
{
    int slot;

    if (cmd == 0xff && nparams >= 1) {
        p->active_page = params[0];
        return;
    }
    slot = page_slot(p->active_page);
    if (slot >= 0 && nparams >= 1) {
        p->page_regs[slot][cmd] = params[0];
    }
    if (p->active_page != 0x10) {
        return;
    }
    switch (cmd) {
    case 0x01: /* MIPI_DCS_SOFT_RESET */
        nt36532_soft_reset(p);
        p->sw_resets++;
        break;
    case 0x10: /* MIPI_DCS_ENTER_SLEEP_MODE */
        p->sleep_out = false;
        p->display_on = false;
        break;
    case 0x11: /* MIPI_DCS_EXIT_SLEEP_MODE */
        p->sleep_out = true;
        break;
    case 0x28: /* MIPI_DCS_SET_DISPLAY_OFF */
        p->display_on = false;
        break;
    case 0x29: /* MIPI_DCS_SET_DISPLAY_ON */
        if (p->sleep_out) {
            p->display_on = true;
        }
        break;
    case 0x34: /* MIPI_DCS_SET_TEAR_OFF */
        p->te_enabled = false;
        break;
    case 0x35: /* MIPI_DCS_SET_TEAR_ON */
        p->te_enabled = true;
        break;
    case 0x51: /* MIPI_DCS_SET_DISPLAY_BRIGHTNESS */
        if (nparams >= 2) {
            p->brightness[0] = params[0];
            p->brightness[1] = params[1];
        } else if (nparams == 1) {
            p->brightness[0] = params[0];
            p->brightness[1] = 0;
        }
        break;
    case 0x53: /* MIPI_DCS_WRITE_CONTROL_DISPLAY */
        if (nparams >= 1) {
            p->wrctrld = params[0];
        }
        break;
    case 0x55: /* MIPI_DCS_WRITE_POWER_SAVE */
        if (nparams >= 1) {
            p->wrcabc = params[0];
        }
        break;
    case 0xb3: /* Tianma NT36532 refresh mode: 0x00=144Hz, 0x40=30/60/120Hz */
        if (nparams >= 1) {
            p->refresh_reg_b3 = params[0];
        }
        break;
    case 0xbb: /* Video/VBP control */
        if (nparams >= 1) {
            p->video_reg_bb = params[0];
        }
        break;
    case 0xc0: /* DSC compression control (0x03 = DSC enabled) */
        if (nparams >= 1) {
            p->dsc_reg_c0 = params[0];
            p->link_dsc_enabled[bank & 1u] = (params[0] & 0x03u) != 0;
            p->dsc_enabled = p->link_dsc_enabled[0] || p->link_dsc_enabled[1];
        }
        break;
    default:
        break;
    }
}

static size_t read_dcs_bytes(const QcomNt36532PanelCore *p, uint8_t cmd,
                             uint8_t *buf, size_t max_len)
{
    size_t n = max_len ? max_len : 1;
    if (n > 10) {
        n = 10;
    }
    memset(buf, 0, n);
    if (p->active_page == 0x10) {
        switch (cmd) {
        case 0x0a: /* GET_POWER_MODE */
            buf[0] = (uint8_t)(0x08u | (p->sleep_out ? 0x10u : 0u) |
                               (p->display_on ? 0x04u : 0u));
            return 1;
        case 0x0e: /* GET_SIGNAL_MODE */
            buf[0] = p->te_enabled ? 0x80u : 0x00u;
            return 1;
        case 0x52: /* GET_DISPLAY_BRIGHTNESS */
            buf[0] = p->brightness[0];
            if (n >= 2) {
                buf[1] = p->brightness[1];
                return 2;
            }
            return 1;
        case 0x54: /* GET_CONTROL_DISPLAY */
            buf[0] = p->wrctrld;
            return 1;
        case 0x56: /* GET_POWER_SAVE */
            buf[0] = p->wrcabc;
            return 1;
        case 0xb3:
            buf[0] = p->refresh_reg_b3;
            return 1;
        case 0xbb:
            buf[0] = p->video_reg_bb;
            return 1;
        case 0xc0:
            buf[0] = p->dsc_reg_c0;
            return 1;
        case 0xda:
            buf[0] = NT36532_SYNTH_ID1;
            return 1;
        case 0xdb:
            buf[0] = NT36532_SYNTH_ID2;
            return 1;
        case 0xdc:
            buf[0] = NT36532_SYNTH_ID3;
            return 1;
        default:
            break;
        }
    }
    {
        int slot = page_slot(p->active_page);
        if (slot >= 0) {
            for (size_t i = 0; i < n; i++) {
                buf[i] = p->page_regs[slot][(cmd + i) & 0xffu];
            }
            return n;
        }
    }
    return 1;
}

static size_t build_read_response(uint8_t req_dt, const uint8_t *data,
                                  size_t data_len, uint8_t out[16])
{
    bool is_dcs = (req_dt == 0x06);

    memset(out, 0, 16);
    if (data_len <= 1) {
        uint8_t dt = is_dcs ? 0x21u : 0x11u; /* 1-byte short read response */
        out[0] = dt;
        out[1] = data_len ? data[0] : 0;
        out[2] = 0;
        out[3] = qcom_nt36532_mipi_ecc(out[0], out[1], out[2]);
        return 4;
    }
    if (data_len == 2) {
        uint8_t dt = is_dcs ? 0x22u : 0x12u; /* 2-byte short read response */
        out[0] = dt;
        out[1] = data[0];
        out[2] = data[1];
        out[3] = qcom_nt36532_mipi_ecc(out[0], out[1], out[2]);
        return 4;
    }
    if (data_len > 10) {
        data_len = 10; /* 4B hdr + 10B payload + 2B CRC = 16B RDBK0..3 cap */
    }
    {
        uint8_t dt = is_dcs ? 0x1cu : 0x1au; /* long read response */
        uint16_t crc = dsi_crc16(data, data_len);
        out[0] = dt;
        out[1] = (uint8_t)(data_len & 0xffu);
        out[2] = (uint8_t)(data_len >> 8);
        out[3] = qcom_nt36532_mipi_ecc(out[0], out[1], out[2]);
        memcpy(out + 4, data, data_len);
        out[4 + data_len] = (uint8_t)(crc & 0xffu);
        out[5 + data_len] = (uint8_t)(crc >> 8);
        return 6 + data_len;
    }
}

size_t qcom_nt36532_panel_handle_tx(QcomNt36532PanelCore *p, unsigned bank,
                                    const uint8_t *staged, size_t staged_len,
                                    bool bta_requested,
                                    uint8_t response_out[16])
{
    size_t pos = 0;
    size_t resp_len = 0;

    if (p->reset_asserted || bank > 1 || !staged || !staged_len) {
        /* Held in active-low HW reset: no panel reception or BTA response. */
        return 0;
    }

    while (pos + 4 <= staged_len) {
        const uint8_t *h = staged + pos;
        uint8_t dt = h[2] & 0x3fu;
        uint8_t flags = h[3];
        bool is_long = (flags & 0x40u) != 0;
        uint32_t payload_len = is_long ? ((uint32_t)h[0] | ((uint32_t)h[1] << 8)) : 0;
        uint32_t pkt_size = (payload_len + 7u) & ~3u;

        if (pkt_size > staged_len - pos) {
            break;
        }
        p->link_packets[bank]++;

        switch (dt) {
        case 0x05: /* DCS short write, 0 params */
            apply_dcs_write(p, bank, h[0], NULL, 0);
            break;
        case 0x15: /* DCS short write, 1 param */
        case 0x23: /* Generic short write, 2 params (treated as cmd+param) */
            apply_dcs_write(p, bank, h[0], &h[1], 1);
            break;
        case 0x13: /* Generic short write, 1 param */
            apply_dcs_write(p, bank, h[0], NULL, 0);
            break;
        case 0x39: /* DCS long write */
        case 0x29: /* Generic long write */
            if (payload_len >= 1) {
                apply_dcs_write(p, bank, h[4], h + 5, payload_len - 1);
            }
            break;
        case 0x07: /* MIPI_DSI_COMPRESSION_MODE */
            p->link_dsc_enabled[bank] = (h[0] & 0x01u) != 0;
            p->dsc_enabled = p->link_dsc_enabled[0] || p->link_dsc_enabled[1];
            break;
        case 0x0a: /* MIPI_DSI_PICTURE_PARAMETER_SET */
            parse_pps(p, bank, h + 4, payload_len);
            break;
        case 0x37: /* MIPI_DSI_SET_MAXIMUM_RETURN_PACKET_SIZE */
            p->max_return_size = h[0] ? (h[0] > 10 ? 10 : h[0]) : 1;
            break;
        case 0x06: /* DCS read, 0 params */
        case 0x14: /* Generic read, 1 param */
        case 0x24: /* Generic read, 2 params */
            if (bta_requested && (flags & 0x20u) && response_out) {
                uint8_t rbuf[10];
                size_t got = read_dcs_bytes(p, h[0], rbuf, p->max_return_size);
                resp_len = build_read_response(dt, rbuf, got, response_out);
                p->bta_responses++;
            }
            break;
        default:
            break;
        }
        pos += pkt_size;
    }
    return resp_len;
}
