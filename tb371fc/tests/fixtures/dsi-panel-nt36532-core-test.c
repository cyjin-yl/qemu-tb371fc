/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Standalone sanitizer test for Dual-DSI Tianma NT36532 DSC 1.1 panel core
 * coupled to SM8250 DSI0 + DSI1 command host cores.
 */
#include "hw/display/qcom-sm8250-dsi-host.h"
#include "hw/display/qcom-dsi-panel-nt36532.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

static QcomDsiHost host0, host1;
static QcomNt36532PanelCore panel;
static uint8_t dma_mem[QCOM_DSI_HOST_MAX_DMA];
static unsigned checks;

static size_t dma_read(void *opaque, uint64_t address, void *data, size_t length)
{
    (void)opaque;
    if (address < 0x100000 || address + length > 0x100000 + sizeof(dma_mem)) {
        return 0;
    }
    memcpy(data, dma_mem + address - 0x100000, length);
    return length;
}

static size_t panel_tx_cb(void *opaque, unsigned bank,
                          const uint8_t *staged, size_t staged_len,
                          bool bta_requested, uint8_t response_out[16])
{
    return qcom_nt36532_panel_handle_tx((QcomNt36532PanelCore *)opaque, bank,
                                        staged, staged_len, bta_requested,
                                        response_out);
}

static const QcomDsiHostOps host_ops = { .dma_read = dma_read };
static const QcomDsiHostPanelOps panel_ops = { .packet_tx = panel_tx_cb };

static void wreg(QcomDsiHost *h, unsigned off, uint32_t val, int64_t now)
{
    assert(qcom_dsi_host_write(h, off, val, now, &host_ops, NULL) == 0);
}

static uint32_t rreg(QcomDsiHost *h, unsigned off)
{
    uint32_t v = 0;
    assert(qcom_dsi_host_read(h, off, &v) == 0);
    return v;
}

static void setup_host(QcomDsiHost *h, unsigned bank)
{
    QcomDsiHostInputs in = {
        .hz = { 19200000, 19200000, 19200000, 19200000, 19200000, 19200000 },
        .power_known = true,
        .power_on = true,
        .phy_ready = true,
    };
    qcom_dsi_host_reset(h, QCOM_DSI_HOST_REFERENCE_VERSION);
    qcom_dsi_host_bind_panel(h, bank, &panel_ops, &panel);
    qcom_dsi_host_set_inputs(h, &in);
    wreg(h, DSIH_CLK_CTRL, 0x3f, 0);
    wreg(h, DSIH_CTRL, 0x1f5, 0);
    wreg(h, DSIH_DMA_CTRL, 0x14000000, 0);
    wreg(h, DSIH_TRIG_CTRL, 4, 0);
    wreg(h, DSIH_DMA_BASE, 0x100000, 0);
    wreg(h, DSIH_ERR_MASK, 0, 0);
}

static int64_t send_pkt(QcomDsiHost *h, const uint8_t *pkt, size_t len, int64_t now)
{
    assert((len & 3) == 0);
    memcpy(dma_mem, pkt, len);
    wreg(h, DSIH_INTR, DSIH_IRQ_STATUS_MASK, now);
    wreg(h, DSIH_DMA_LEN, (uint32_t)len, now);
    wreg(h, DSIH_TRIG_DMA, 1, now);
    assert(h->phase == DSIH_TRANSMIT);
    int64_t end = h->deadline_ns;
    qcom_dsi_host_advance(h, end);
    return end;
}

/* Exact Linux 6.12 drivers/gpu/drm/msm/dsi/dsi_host.c dsi_cmd_dma_rx() unpack. */
static void unpack_rdbk(QcomDsiHost *h, unsigned rx_bytes, uint8_t out[16])
{
    unsigned cnt = (rx_bytes + 3u) >> 2;
    assert(cnt >= 1 && cnt <= 4);
    memset(out, 0, 16);
    for (int i = (int)cnt - 1, w = 0; i >= 0; i--, w++) {
        uint32_t data = rreg(h, DSIH_RDBK0 + (unsigned)i * 4u);
        out[w * 4 + 0] = (uint8_t)(data >> 24);
        out[w * 4 + 1] = (uint8_t)(data >> 16);
        out[w * 4 + 2] = (uint8_t)(data >> 8);
        out[w * 4 + 3] = (uint8_t)(data & 0xffu);
    }
}

static uint16_t crc16(const uint8_t *d, size_t len)
{
    uint16_t crc = 0xffffu;
    for (size_t i = 0; i < len; i++) {
        crc ^= d[i];
        for (unsigned b = 0; b < 8; b++) {
            crc = (crc >> 1) ^ ((crc & 1u) ? 0x8408u : 0u);
        }
    }
    return crc;
}

static void build_tianma_pps(uint8_t pps[128], uint16_t pic_w, uint16_t slice_w)
{
    memset(pps, 0, 128);
    pps[0] = 0x11; /* VESA DSC 1.1 */
    pps[3] = (8u << 4) | 9u; /* 8 bpc, linebuf_depth = 9 */
    pps[4] = (1u << 5) | (1u << 4) | 0x00u; /* block_pred_enable, convert_rgb */
    pps[5] = 0x80; /* 8.0 bpp (6.4 fixed point = 0x080) */
    pps[6] = (uint8_t)(1840u >> 8);
    pps[7] = (uint8_t)(1840u & 0xffu);
    pps[8] = (uint8_t)(pic_w >> 8);
    pps[9] = (uint8_t)(pic_w & 0xffu);
    pps[10] = 0;
    pps[11] = 20; /* slice_height = 20 */
    pps[12] = (uint8_t)(slice_w >> 8);
    pps[13] = (uint8_t)(slice_w & 0xffu);
    pps[14] = (uint8_t)(slice_w >> 8); /* chunk_size = slice_w at 8 bpp */
    pps[15] = (uint8_t)(slice_w & 0xffu);
}

static void done(const char *name)
{
    printf("PASS %s\n", name);
    checks++;
}

int main(void)
{
    int64_t t = 100;
    uint8_t rx[16];

    qcom_nt36532_panel_reset(&panel);
    setup_host(&host0, 0);
    setup_host(&host1, 1);

    /* 1. Active-low HW reset suppresses panel reception and causes real BTA timeout */
    qcom_nt36532_panel_set_hw_reset(&panel, true);
    assert(panel.reset_asserted && panel.hw_resets == 1);
    {
        const uint8_t rd_id1[4] = { 0xda, 0x00, 0x06, 0xa0 };
        t = send_pkt(&host0, rd_id1, sizeof(rd_id1), t);
        assert(host0.phase == DSIH_WAIT_BTA);
        t = host0.deadline_ns;
        qcom_dsi_host_advance(&host0, t);
        assert(host0.phase == DSIH_IDLE && host0.bta_timeouts == 1);
        assert(panel.bta_responses == 0 && panel.link_packets[0] == 0);
        wreg(&host0, DSIH_TIMEOUT, 0x100, t);
        wreg(&host0, DSIH_INTR, DSIH_IRQ_STATUS_MASK, t);
    }
    done("hw-reset-asserted-causes-real-bta-timeout");

    /* 2. Release HW reset and verify synthetic Tianma IDs (0xda/0xdb/0xdc) + ECC */
    qcom_nt36532_panel_set_hw_reset(&panel, false);
    assert(!panel.reset_asserted);
    {
        const uint8_t regs[3] = { 0xda, 0xdb, 0xdc };
        const uint8_t exp[3] = { NT36532_SYNTH_ID1, NT36532_SYNTH_ID2, NT36532_SYNTH_ID3 };
        for (unsigned i = 0; i < 3; i++) {
            uint8_t pkt[4] = { regs[i], 0x00, 0x06, 0xa0 };
            t = send_pkt(&host0, pkt, sizeof(pkt), t);
            assert(host0.phase == DSIH_IDLE);
            assert((rreg(&host0, DSIH_INTR) & (DSIH_IRQ_DMA | DSIH_IRQ_BTA)) ==
                   (DSIH_IRQ_DMA | DSIH_IRQ_BTA));
            unpack_rdbk(&host0, 4, rx);
            assert(rx[0] == 0x21 && rx[1] == exp[i] && rx[2] == 0x00);
            assert(rx[3] == qcom_nt36532_mipi_ecc(rx[0], rx[1], rx[2]));
        }
        assert(panel.bta_responses == 3 && host0.bta_timeouts == 1);
    }
    done("dcs-id-readback-ecc-and-bta-irq");

    /* 3. SLPOUT, TEON, DISPON, 144Hz (0xb3=0x00) vs 120/60/30Hz (0xb3=0x40) */
    {
        const uint8_t slpout[4] = { 0x11, 0x00, 0x05, 0x80 };
        const uint8_t teon[4]   = { 0x35, 0x00, 0x15, 0x80 };
        const uint8_t dispon[4] = { 0x29, 0x00, 0x05, 0x80 };
        const uint8_t hz144[4]  = { 0xb3, 0x00, 0x15, 0x80 };
        const uint8_t hz120[4]  = { 0xb3, 0x40, 0x15, 0x80 };
        const uint8_t rd_pwr[4] = { 0x0a, 0x00, 0x06, 0xa0 };
        const uint8_t rd_sig[4] = { 0x0e, 0x00, 0x06, 0xa0 };
        const uint8_t rd_b3[4]  = { 0xb3, 0x00, 0x06, 0xa0 };

        t = send_pkt(&host0, slpout, 4, t);
        t = send_pkt(&host0, teon, 4, t);
        t = send_pkt(&host0, dispon, 4, t);
        t = send_pkt(&host0, hz144, 4, t);
        assert(panel.sleep_out && panel.te_enabled && panel.display_on);
        assert(panel.refresh_reg_b3 == NT36532_REFRESH_144HZ);

        t = send_pkt(&host0, rd_pwr, 4, t);
        unpack_rdbk(&host0, 4, rx);
        assert(rx[0] == 0x21 && rx[1] == 0x1c);

        t = send_pkt(&host0, rd_sig, 4, t);
        unpack_rdbk(&host0, 4, rx);
        assert(rx[0] == 0x21 && rx[1] == 0x80);

        t = send_pkt(&host0, rd_b3, 4, t);
        unpack_rdbk(&host0, 4, rx);
        assert(rx[0] == 0x21 && rx[1] == 0x00);

        t = send_pkt(&host0, hz120, 4, t);
        t = send_pkt(&host0, rd_b3, 4, t);
        unpack_rdbk(&host0, 4, rx);
        assert(rx[0] == 0x21 && rx[1] == 0x40);
    }
    done("power-te-and-144hz-0xb3-refresh-transitions");

    /* 4. 2-byte short brightness read + 4-byte long Novatek page-0x20 read with CRC16 */
    {
        const uint8_t wr_bl[8] = { 3, 0, 0x39, 0xc0, 0x51, 0x0f, 0xd5, 0x00 };
        const uint8_t mrps2[4] = { 2, 0, 0x37, 0x80 };
        const uint8_t rd_bl[4] = { 0x52, 0, 0x06, 0xa0 };
        t = send_pkt(&host0, wr_bl, 8, t);
        t = send_pkt(&host0, mrps2, 4, t);
        t = send_pkt(&host0, rd_bl, 4, t);
        unpack_rdbk(&host0, 4, rx);
        assert(rx[0] == 0x22 && rx[1] == 0x0f && rx[2] == 0xd5);
        assert(rx[3] == qcom_nt36532_mipi_ecc(rx[0], rx[1], rx[2]));

        /* Switch to Novatek page 0x20, write 4 regs, read 4-byte long packet */
        const uint8_t pg20[4]  = { 0xff, 0x20, 0x15, 0x80 };
        const uint8_t r0[4]    = { 0x10, 0xaa, 0x15, 0x80 };
        const uint8_t r1[4]    = { 0x11, 0xbb, 0x15, 0x80 };
        const uint8_t r2[4]    = { 0x12, 0xcc, 0x15, 0x80 };
        const uint8_t r3[4]    = { 0x13, 0xdd, 0x15, 0x80 };
        const uint8_t mrps4[4] = { 4, 0, 0x37, 0x80 };
        const uint8_t rd4[4]   = { 0x10, 0, 0x06, 0xa0 };
        const uint8_t pg10[4]  = { 0xff, 0x10, 0x15, 0x80 };
        t = send_pkt(&host0, pg20, 4, t);
        assert(panel.active_page == 0x20);
        t = send_pkt(&host0, r0, 4, t);
        t = send_pkt(&host0, r1, 4, t);
        t = send_pkt(&host0, r2, 4, t);
        t = send_pkt(&host0, r3, 4, t);
        t = send_pkt(&host0, mrps4, 4, t);
        t = send_pkt(&host0, rd4, 4, t);
        unpack_rdbk(&host0, 10, rx);
        assert(rx[0] == 0x1c && rx[1] == 4 && rx[2] == 0);
        assert(rx[3] == qcom_nt36532_mipi_ecc(rx[0], rx[1], rx[2]));
        assert(rx[4] == 0xaa && rx[5] == 0xbb && rx[6] == 0xcc && rx[7] == 0xdd);
        uint16_t exp_crc = crc16(rx + 4, 4);
        assert(rx[8] == (exp_crc & 0xffu) && rx[9] == (exp_crc >> 8));
        t = send_pkt(&host0, pg10, 4, t);
        assert(panel.active_page == 0x10);
    }
    done("novatek-page-table-short-2b-and-long-crc16-rdbk");

    /* 5. Dual-DSI 128-byte VESA DSC 1.1 PPS (736x20, 1472x1840) on DSI0 + DSI1 */
    {
        uint8_t pps_pkt[4 + 128];
        const uint8_t comp_on[4] = { 0x01, 0x00, 0x07, 0x80 };
        pps_pkt[0] = 128;
        pps_pkt[1] = 0;
        pps_pkt[2] = 0x0a; /* MIPI_DSI_PICTURE_PARAMETER_SET */
        pps_pkt[3] = 0xc0; /* long + last */
        build_tianma_pps(pps_pkt + 4, 1472, 736);

        t = send_pkt(&host0, comp_on, 4, t);
        t = send_pkt(&host0, pps_pkt, sizeof(pps_pkt), t);
        t = send_pkt(&host1, comp_on, 4, t);
        t = send_pkt(&host1, pps_pkt, sizeof(pps_pkt), t);
        assert(panel.dsc_enabled && panel.link_dsc_enabled[0] && panel.link_dsc_enabled[1]);
        assert(panel.pps_received && panel.pps_tianma_valid);
        assert(panel.link_pps_received[0] && panel.link_pps_received[1]);
        assert(panel.pps_updates == 2 && panel.link_packets[1] == 2);
        assert(panel.pps_pic_width == 1472 && panel.pps_pic_height == 1840);
        assert(panel.pps_slice_width == 736 && panel.pps_slice_height == 20);
        assert(panel.pps_bpp_x16 == 0x080 && panel.pps_bpc == 8);

        /* Bad slice_width rejects Tianma PPS validity */
        build_tianma_pps(pps_pkt + 4, 1472, 720);
        t = send_pkt(&host0, pps_pkt, sizeof(pps_pkt), t);
        assert(panel.pps_received && !panel.pps_tianma_valid);
    }
    done("dual-dsi-vesa-dsc-1-1-pps-736x20-validation");

    /* 6. DCS SWRESET restores POR defaults */
    {
        const uint8_t swrst[4] = { 0x01, 0x00, 0x05, 0x80 };
        t = send_pkt(&host0, swrst, 4, t);
        assert(panel.sw_resets == 1);
        assert(!panel.sleep_out && !panel.display_on && !panel.dsc_enabled && !panel.pps_received);
        assert(panel.refresh_reg_b3 == NT36532_REFRESH_STD);
    }
    done("dcs-swreset-restores-por-state");

    printf("ALL %u DUAL-DSI NT36532 PANEL CORE CHECKS PASSED\n", checks);
    return 0;
}
