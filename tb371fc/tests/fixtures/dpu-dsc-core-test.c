/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Standalone C verification for SM8250 DPU 6.0 opt-in DSC 1.1 <2 2 2>
 * dual-DSI topology (Tianma NT36532: 2944x1840, 1472/link, 736x20 slices,
 * 8 bpc / 8 bpp, compressed 491 pclk and widebus 246 pclk timings).
 */
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "hw/display/qcom-dpu-linear.h"

#define B(n)    (UINT32_C(1) << (n))
#define SOURCE  0x100000u
#define PIPE    0x25000u
#define CTL0    0x2000u
#define LM0     0x45000u
#define LM1     0x46000u
#define I1      0x6b800u
#define I2      0x6c000u
#define PP0     0x71000u
#define PP1     0x71800u
#define DSC0    0x81000u
#define DSC1    0x81400u
#define DSC_CTL 0x82800u

static QcomDpuLinear dpu;
static uint8_t src_mem[2944 * 40 * 4];
static uint8_t out_rgba[2944 * 40 * 4];
static unsigned checks;

static void w(uint32_t a, uint32_t v)
{
    int rc = qcom_dpu_linear_write(&dpu, a, v);
    if (rc) {
        fprintf(stderr, "write 0x%x=0x%x failed: %s\n", a, v, dpu.error);
    }
    assert(rc == 0);
}

static uint32_t r(uint32_t a)
{
    uint32_t v = 0;
    assert(qcom_dpu_linear_read(&dpu, a, &v) == 0);
    return v;
}

static size_t dma(void *opaque, uint64_t a, void *dst, size_t n)
{
    (void)opaque;
    if (a < SOURCE || n > sizeof(src_mem) || a - SOURCE > sizeof(src_mem) - n) {
        return 0;
    }
    memcpy(dst, src_mem + (a - SOURCE), n);
    return n;
}

static int reg_rd(void *opaque, uint32_t a, uint32_t *v)
{
    (void)opaque;
    return qcom_dpu_linear_read(&dpu, a, v);
}

static const QcomDpuSsppOps sspp_ops = { .reg_read32 = reg_rd, .dma_read = dma };

static void program_dsc_block(uint32_t base, unsigned idx, unsigned lm,
                              uint32_t pic_w, uint32_t pic_h,
                              uint32_t slice_w, uint32_t slice_h,
                              uint32_t chunk, uint32_t cmode)
{
    uint32_t enc = (0u << 20) | (((slice_w + 2u) % 3u) << 18) |
                   (0x80u << 8) | (1u << 7) | (9u << 3) | (1u << 1) | 8u;
    w(base + 0x000, cmode);
    w(base + 0x004, enc);
    w(base + 0x008, (pic_w << 16) | pic_h);
    w(base + 0x00c, (slice_w << 16) | slice_h);
    w(base + 0x010, chunk << 16);
    w(base + 0x014, (512u << 16) | 512u);
    w(base + 0x034, 8192u);
    w(base + 0x03c, 0x0eu);
    w(base + 0x074, 0x00u);
    w(base + 0x0b0, 0x04u);
    w(base + 0x0ec, 0x02u);
    w(base + 0x124, 0x34u);
    w(DSC_CTL + idx * 4u, lm);
}

static void program_intf(uint32_t base, uint32_t active_w, uint32_t height,
                         unsigned lm, uint32_t cfg2)
{
    uint32_t ht = active_w + 273u; /* hfp+hpw+hbp */
    uint32_t vt = height + 210u;   /* vfp+vpw+vbp */
    uint32_t h0 = 72u;
    uint32_t h1 = h0 + active_w - 1u;
    w(base + 0x008, (ht << 16) | 12u);
    w(base + 0x00c, ht * vt);
    w(base + 0x014, 2u * ht);
    w(base + 0x01c, 184u * ht);
    w(base + 0x024, (184u + height) * ht - 1u);
    w(base + 0x03c, (h1 << 16) | h0);
    w(base + 0x060, cfg2);
    if (cfg2 & B(4)) {
        w(base + 0x064, (h1 << 16) | h0);
    }
    w(base + 0x090, 0x213fu);
    w(base + 0x0a8, 3u);
    w(base + 0x25c, lm);
}

static void setup_tianma_dsc(uint32_t height, uint32_t intf_w, uint32_t cfg2,
                             bool setup_sspp)
{
    qcom_dpu_linear_set_dsc(&dpu, true);
    qcom_dpu_linear_reset(&dpu);

    /* Split-display enable */
    w(0x12f4, 1u);

    /* Mixers LM0 (left 1472xH) and LM1 (right 1472xH, BIT(31)) */
    w(LM0 + 0x000, B(1));
    w(LM0 + 0x004, (height << 16) | 1472u);
    w(LM0 + 0x020, 0x100u);
    w(LM0 + 0x024, 0x00ff0000u);

    w(LM1 + 0x000, B(31) | B(1));
    w(LM1 + 0x004, (height << 16) | 1472u);
    w(LM1 + 0x020, 0x100u);
    w(LM1 + 0x024, 0x00ff0000u);

    /* Pingpong DSC enable + endian swap (dpu_hw_pingpong.c) */
    w(PP0 + 0x0a0, 1u);
    w(PP0 + 0x0c8, B(18));
    w(PP1 + 0x0a0, 1u);
    w(PP1 + 0x0c8, B(18));

    /* DSC_0 -> PP0/LM0, DSC_1 -> PP1/LM1 (736x20, 8 bpp, split-panel video) */
    program_dsc_block(DSC0, 0, 0, 1472u, height, 736u, 20u, 736u, B(0) | B(2));
    program_dsc_block(DSC1, 1, 1, 1472u, height, 736u, 20u, 736u, B(0) | B(2));

    /* INTF1 + INTF2 */
    program_intf(I1, intf_w, height, 0, cfg2);
    program_intf(I2, intf_w, height, 1, cfg2);

    /* Optional dual-rect SSPP covering 2944xH */
    if (setup_sspp) {
        w(PIPE + 0x000, (height << 16) | 1472u);
        w(PIPE + 0x00c, (height << 16) | 1472u);
        w(PIPE + 0x014, SOURCE);
        w(PIPE + 0x024, (2944u * 4u) * 0x10001u);
        w(PIPE + 0x030, 0x237ffu);
        w(PIPE + 0x034, 0x03020100u);
        w(PIPE + 0x170, 3u);
        w(PIPE + 0x018, SOURCE);
        w(PIPE + 0x16c, (height << 16) | 1472u);
        w(PIPE + 0x168, 1472u);
        w(PIPE + 0x160, (height << 16) | 1472u);
        w(PIPE + 0x164, 1472u);
        w(PIPE + 0x174, 0x237ffu);
        w(PIPE + 0x178, 0x03020100u);
        w(CTL0 + 0x000, B(24) | (2u << 18));
        w(CTL0 + 0x004, B(24));
        w(CTL0 + 0x074, 2u << 8);
    } else {
        w(CTL0 + 0x000, B(24));
        w(CTL0 + 0x004, B(24));
    }

    /* CTL0 routes INTF1|INTF2 (0x6) and DSC_0|DSC_1 (0x3) */
    w(CTL0 + 0x0e8, 0x3u);  /* CTL_DSC_ACTIVE */
    w(CTL0 + 0x104, 0x3u);  /* CTL_DSC_FLUSH */
    w(CTL0 + 0x0f4, 0x6u);  /* CTL_INTF_ACTIVE */
    w(CTL0 + 0x110, 0x6u);  /* CTL_INTF_FLUSH */
    w(CTL0 + 0x018, B(11) | B(6) | B(7) | B(17) | B(22) | B(31));
    w(CTL0 + 0x01c, 1u);
    w(I1, 1u);
    w(I2, 1u);
}

static void done(const char *name)
{
    printf("PASS %s\n", name);
    checks++;
}

int main(void)
{
    QcomDpuLinearLayout l;
    QcomDpuSsppResult sr;
    uint32_t v;

    /* 1. Default linear mode (dsc_enabled=false) still rejects all DSC access */
    qcom_dpu_linear_set_dsc(&dpu, false);
    qcom_dpu_linear_reset(&dpu);
    assert(qcom_dpu_linear_read(&dpu, DSC0, &v) < 0);
    assert(qcom_dpu_linear_write(&dpu, DSC0, 5) < 0);
    assert(qcom_dpu_linear_write(&dpu, DSC_CTL, 0) < 0);
    assert(qcom_dpu_linear_write(&dpu, CTL0 + 0x0e8, 3) < 0);
    assert(qcom_dpu_linear_write(&dpu, CTL0 + 0x104, 3) < 0);
    assert(qcom_dpu_linear_write(&dpu, PP0 + 0x0a0, 1) < 0);
    assert(qcom_dpu_linear_write(&dpu, CTL0 + 0x018, B(22)) < 0);
    done("default-linear-mode-still-rejects-all-dsc-registers");

    /* 2. Exact Tianma NT36532 2944x1840 <2 2 2> compressed 491 pclk layout */
    setup_tianma_dsc(1840u, 491u, B(4) | B(12), false);
    assert(r(DSC0 + 0x008) == ((1472u << 16) | 1840u));
    assert(r(DSC_CTL) == 0u && r(DSC_CTL + 4u) == 1u);
    assert(qcom_dpu_linear_layout(&dpu, &l) == 0);
    assert(l.width == 2944u && l.height == 1840u);
    assert(l.half_width[0] == 1472u && l.half_width[1] == 1472u);
    assert(l.interfaces == 6u && l.dsc_active);
    assert(l.dsc_blocks[0] == 0u && l.dsc_blocks[1] == 1u);
    assert(l.dsc_slice_width == 736u && l.dsc_slice_height == 20u);
    assert(l.dsc_bpp_x16 == 0x80u && l.dsc_chunk_size == 736u);
    done("tianma-nt36532-2944x1840-dsc-1-1-491-pclk-layout");

    /* 3. Widebus 246 pclk (DATABUS_WIDEN) 2944x1840 layout */
    setup_tianma_dsc(1840u, 246u, B(0) | B(4) | B(12), false);
    assert(qcom_dpu_linear_layout(&dpu, &l) == 0);
    assert(l.width == 2944u && l.height == 1840u && l.dsc_active);
    done("tianma-nt36532-2944x1840-widebus-246-pclk-layout");

    /* 4. Pixel-exact dual-LM 2944x40 composite render under DSC <2 2 2> */
    for (unsigned y = 0; y < 40u; y++) {
        for (unsigned x = 0; x < 2944u; x++) {
            uint8_t *p = src_mem + ((size_t)y * 2944u + x) * 4u;
            p[0] = (uint8_t)((x * 5u + y * 11u) & 255u);
            p[1] = (uint8_t)((x * 3u + y * 17u) & 255u);
            p[2] = (uint8_t)((x >= 1472u ? 0xc0u : 0x30u) ^ (y & 0x1fu));
            p[3] = 0xffu;
        }
    }
    memset(out_rgba, 0xaa, sizeof(out_rgba));
    setup_tianma_dsc(40u, 491u, B(4) | B(12), true);
    assert(qcom_dpu_linear_layout(&dpu, &l) == 0);
    assert(l.width == 2944u && l.height == 40u && l.dsc_active);
    qcom_dpu_linear_latch(&dpu);
    assert(qcom_dpu_linear_render(&dpu, &sspp_ops, NULL, &l, out_rgba,
                                  sizeof(out_rgba), &sr) == 0);
    assert(sr.pixels_read == 2944u * 40u);
    for (unsigned i = 0; i < 2944u * 40u; i++) {
        assert(out_rgba[i * 4 + 0] == src_mem[i * 4 + 2]);
        assert(out_rgba[i * 4 + 1] == src_mem[i * 4 + 0]);
        assert(out_rgba[i * 4 + 2] == src_mem[i * 4 + 1]);
        assert(out_rgba[i * 4 + 3] == 0xffu);
    }
    done("dual-lm-2944x40-dsc-composite-pixel-exact-render");

    /* 5. Negative DSC geometry & wiring guards */
    setup_tianma_dsc(1840u, 490u, B(4), false); /* wrong compressed pclk */
    assert(qcom_dpu_linear_layout(&dpu, &l) < 0);

    setup_tianma_dsc(1840u, 491u, B(4), false);
    w(DSC0 + 0x010, 720u << 16); /* wrong chunk_size */
    w(CTL0 + 0x018, B(22));
    assert(qcom_dpu_linear_layout(&dpu, &l) < 0);

    setup_tianma_dsc(1840u, 491u, B(4), false);
    w(DSC1 + 0x000, B(2)); /* missing DSC_MODE_SPLIT_PANEL */
    w(CTL0 + 0x018, B(22));
    assert(qcom_dpu_linear_layout(&dpu, &l) < 0);

    setup_tianma_dsc(1840u, 491u, B(4), false);
    w(PP1 + 0x0a0, 0u); /* PP_DSC_MODE off */
    assert(qcom_dpu_linear_layout(&dpu, &l) < 0);

    assert(qcom_dpu_linear_write(&dpu, DSC_CTL, 7u) < 0);
    assert(qcom_dpu_linear_write(&dpu, CTL0 + 0x0e8, 0x10u) < 0);
    done("negative-dsc-geometry-split-and-mux-rejections");

    printf("ALL %u DPU DSC 1.1 CORE CHECKS PASSED\n", checks);
    return 0;
}
