/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Independently authored register transactions and source pixels. */
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "hw/display/qcom-dpu-linear.h"

#define B(n) (UINT32_C(1) << (n))
#define SOURCE 0x100000u
#define OTHER  0x110000u
#define PIPE   0x25000u
#define CTL    0x2000u
#define LM0    0x45000u
#define LM1    0x46000u
#define I1     0x6b800u
#define I2     0x6c000u
static QcomDpuLinear s;
static uint8_t memory[0x20000], pixels[4096 * 4 * 4];
static uint64_t fault;
static size_t reads;

static void w(uint32_t a, uint32_t v) { assert(!qcom_dpu_linear_write(&s, a, v)); }
static uint32_t r(uint32_t a) { uint32_t v; assert(!qcom_dpu_linear_read(&s, a, &v)); return v; }
static size_t dma(void *opaque, uint64_t a, void *d, size_t n)
{
    if (a < SOURCE || n > sizeof(memory) || a - SOURCE > sizeof(memory) - n ||
        (fault && a + n > fault)) { return 0; }
    memcpy(d, memory + a - SOURCE, n);
    reads += n;
    return n;
}
static int reg(void *opaque, uint32_t a, uint32_t *v)
{
    return qcom_dpu_linear_read(&s, a, v);
}
static const QcomDpuSsppOps ops = { .reg_read32 = reg, .dma_read = dma };

static void source(unsigned width, unsigned height)
{
    for (unsigned y = 0; y < height; y++) {
        for (unsigned x = 0; x < width; x++) {
            uint8_t *p = memory + (y * width + x) * 4;
            p[0] = (x * 3 + y * 13) & 255;
            p[1] = (x * 7 + y * 5) & 255;
            p[2] = (x * 11 + y * 19) & 255;
            p[3] = 255;
        }
    }
    memcpy(memory + OTHER - SOURCE, memory, width * height * 4);
    for (unsigned i = 0; i < width * height * 4; i += 4) {
        memory[OTHER - SOURCE + i + 2] ^= 0xff;
    }
}

static void timing(unsigned base, unsigned width, unsigned height, unsigned lm)
{
    unsigned ht = width + 4, vt = height + 2;
    w(base + 8, ht << 16 | 1);
    w(base + 0xc, ht * vt);
    w(base + 0x14, ht);
    w(base + 0x1c, ht);
    w(base + 0x24, (height + 1) * ht - 1);
    w(base + 0x3c, (width + 1) << 16 | 2);
    w(base + 0x90, 0x213f);
    w(base + 0xa8, 3);
    w(base + 0x25c, lm);
}

static void setup(unsigned width, unsigned height, bool dual, bool rects)
{
    unsigned half = dual ? width / 2 : width;
    qcom_dpu_linear_reset(&s);
    fault = reads = 0;
    memset(memory, 0, sizeof(memory));
    memset(pixels, 0xcc, sizeof(pixels));
    source(width, height);
    w(PIPE, height << 16 | (rects ? width / 2 : width));
    w(PIPE + 0xc, r(PIPE));
    w(PIPE + 0x14, SOURCE);
    w(PIPE + 0x24, rects ? width * 4 * 0x10001u : width * 4);
    w(PIPE + 0x30, 0x237ff);
    w(PIPE + 0x34, 0x03020100);
    if (rects) {
        w(PIPE + 0x170, 3);
        w(PIPE + 0x18, SOURCE);
        w(PIPE + 0x16c, height << 16 | width / 2);
        w(PIPE + 0x168, width / 2);
        w(PIPE + 0x160, height << 16 | width / 2);
        w(PIPE + 0x164, width / 2);
        w(PIPE + 0x174, 0x237ff);
        w(PIPE + 0x178, 0x03020100);
    }
    w(CTL, B(24) | 2 << 18);
    w(CTL + 0x70, rects ? 2 << 8 : 0);
    w(LM0, B(1)); w(LM0 + 4, height << 16 | half);
    w(LM0 + 0x20, 0x100); w(LM0 + 0x24, 0xff0000);
    timing(I1, half, height, 0);
    if (dual) {
        w(0x12f4, 1);
        w(CTL + 4, B(24) | 2 << 18);
        w(CTL + 0x74, rects ? 2 << 8 : 0);
        w(LM1, B(31) | B(1)); w(LM1 + 4, height << 16 | half);
        w(LM1 + 0x20, 0x100); w(LM1 + 0x24, 0xff0000);
        timing(I2, half, height, 1);
    }
    w(CTL + 0xf4, dual ? 6 : 2); w(CTL + 0x110, dual ? 6 : 2);
    w(CTL + 0x18, B(11) | B(6) | (dual ? B(7) : 0) | B(17) | B(31));
    w(I1, 1); if (dual) { w(I2, 1); }
}

static QcomDpuLinearLayout draw(void)
{
    QcomDpuLinearLayout l;
    QcomDpuSsppResult result;
    assert(!qcom_dpu_linear_layout(&s, &l));
    qcom_dpu_linear_latch(&s);
    int rc = qcom_dpu_linear_render(&s, &ops, NULL, &l, pixels, sizeof(pixels), &result);
    if (rc) { fprintf(stderr, "render: %s\n", s.error); }
    assert(!rc);
    assert(result.dma_bytes_read == reads);
    qcom_dpu_linear_boundary(&s, l.interfaces, true);
    return l;
}

static void compare(unsigned width, unsigned height, bool second)
{
    const uint8_t *m = memory + (second ? OTHER - SOURCE : 0);
    for (unsigned i = 0; i < width * height; i++) {
        assert(pixels[i * 4] == m[i * 4 + 2]);
        assert(pixels[i * 4 + 1] == m[i * 4]);
        assert(pixels[i * 4 + 2] == m[i * 4 + 1]);
        assert(pixels[i * 4 + 3] == 255);
    }
}

static void ok(const char *name) { puts(name); }

int main(void)
{
    QcomDpuLinearLayout l;
    QcomDpuSsppResult result;
    QcomDpuSsppPlane plane;
    uint32_t value;

    setup(8, 4, false, false);
    assert(r(0) == QCOM_DPU_LINEAR_REV && reads == 0 && r(I1 + 0xac) == 0);
    assert(r(CTL + 0x18) != 0 && !qcom_dpu_linear_irq(&s));
    ok("register-programming-does-not-fetch-or-complete");
    l = draw(); compare(8, 4, false);
    assert(l.width == 8 && l.height == 4 && l.frame_pixels == 72);
    assert(r(CTL + 0x18) == 0 && r(I1 + 0xac) == 1);
    ok("single-linear-frame-from-source-bytes");
    assert(!qcom_dpu_linear_irq(&s) && (r(0x1014) & B(27)));
    w(0x1010, B(27)); assert(qcom_dpu_linear_irq(&s));
    w(0x1018, B(27)); assert(!qcom_dpu_linear_irq(&s));
    ok("masked-vsync-and-write-one-clear");

    w(PIPE + 0x14, OTHER); reads = 0; draw(); compare(8, 4, false);
    ok("unflushed-shadow-does-not-change-active-pixels");
    w(CTL + 0x18, B(11)); w(PIPE + 0x14, SOURCE);
    reads = 0; draw(); compare(8, 4, true);
    ok("flush-captures-state-before-subsequent-writes");

    setup(8, 4, true, true);
    assert(qcom_dpu_sspp_decode(&ops, NULL, PIPE, &plane, &result));
    assert(!qcom_dpu_sspp_decode_rect(&ops, NULL, PIPE, 1, &plane, &result));
    assert(plane.source_x == 4 && plane.output_x == 4 && plane.stride == 32);
    assert(plane.buffer_address == SOURCE);
    ok("old-solo-contract-retained-and-real-rect1-decoded");
    l = draw(); compare(8, 4, false);
    assert(l.width == 8 && l.half_width[0] == 4 && l.half_width[1] == 4);
    assert(r(I1 + 0xac) == 1 && r(I2 + 0xac) == 1);
    assert((r(0x1014) & (B(27) | B(29))) == (B(27) | B(29)));
    ok("parallel-rects-dual-mixers-and-dual-vsync");

    setup(2944, 2, true, true);
    l = draw(); compare(2944, 2, false);
    assert(l.width == 2944 && l.half_width[0] == 1472 && l.half_width[1] == 1472);
    ok("real-panel-width-two-1472-pixel-rectangles");

    setup(8, 4, false, false); l = draw();
    fault = SOURCE + 40; reads = 0;
    assert(qcom_dpu_linear_render(&s, &ops, NULL, &l, pixels, sizeof(pixels), &result));
    assert(result.fault_address == fault);
    qcom_dpu_linear_boundary(&s, 2, false);
    assert(r(0x1014) & B(26));
    ok("dma-fault-produces-underrun-without-success");

    setup(8, 4, false, false);
    assert(!qcom_dpu_vbif_write(&s, 0x0200, B(1)));
    assert(qcom_dpu_vbif_write(&s, 0x0204, B(2)));
    assert(!qcom_dpu_vbif_read(&s, 0x0200, &value) && value == B(1));
    reads = 0;
    assert(!qcom_dpu_linear_layout(&s, &l)); qcom_dpu_linear_latch(&s);
    assert(qcom_dpu_linear_render(&s, &ops, NULL, &l, pixels, sizeof(pixels), &result));
    assert(strstr(s.error, "halt"));
    assert(reads == 0);
    ok("vbif-xin-halt-stops-active-pipe-fetch");
    assert(!qcom_dpu_vbif_write(&s, 0x0200, 0));
    l = draw(); compare(8, 4, false);
    ok("clearing-vbif-xin-halt-restores-scanout");
    qcom_dpu_linear_reset(&s);
    assert(!qcom_dpu_vbif_read(&s, 0x0200, &value) && value == 0);

    setup(8, 4, false, false);
    w(PIPE + 0x30, 0); w(CTL + 0x18, B(11));
    assert(!qcom_dpu_linear_layout(&s, &l)); qcom_dpu_linear_latch(&s);
    assert(qcom_dpu_linear_render(&s, &ops, NULL, &l, pixels, sizeof(pixels), &result));
    ok("unsupported-format-does-not-render");

    setup(8, 4, true, true);
    w(PIPE + 0x164, 2); w(CTL + 0x18, B(11));
    assert(!qcom_dpu_linear_layout(&s, &l)); qcom_dpu_linear_latch(&s);
    assert(qcom_dpu_linear_render(&s, &ops, NULL, &l, pixels, sizeof(pixels), &result));
    assert(strstr(s.error, "overlapping"));
    ok("overlapping-same-stage-rectangles-reject");

    setup(8, 4, true, true);
    w(I2 + 8, 9 << 16 | 1); w(CTL + 0x18, B(31));
    assert(qcom_dpu_linear_layout(&s, &l));
    ok("inconsistent-dual-interface-timing-rejects");
    setup(8, 4, true, true); w(0x12f4, 0);
    assert(qcom_dpu_linear_layout(&s, &l));
    ok("dual-interface-needs-real-split-control");
    setup(8, 4, false, false);
    assert(qcom_dpu_linear_write(&s, CTL + 0xe8, 1));
    assert(r(CTL + 0xe8) == 0);
    assert(qcom_dpu_linear_write(&s, CTL + 0x14, B(17)));
    assert(qcom_dpu_linear_write(&s, PIPE + 0x170, 7));
    assert(qcom_dpu_linear_write(&s, I1 + 0x84, 1));
    ok("dsc-command-and-time-multiplex-reject-atomically");
    assert(qcom_dpu_linear_write(&s, PIPE + 1, 0));
    assert(qcom_dpu_linear_read(&s, 0x3000, &value));
    assert(qcom_dpu_linear_write(&s, 0x1014, 0));
    ok("unowned-holes-unaligned-and-readonly-reject");

    setup(8, 4, false, false); w(CTL + 0x1c, 1);
    assert(r(CTL + 0x1c) == 1 && !(r(0x100c) & B(9)));
    draw(); assert(!r(CTL + 0x1c) && (r(0x100c) & B(9)));
    w(0x1008, B(9)); assert(qcom_dpu_linear_irq(&s));
    w(0x102c, B(9)); assert(!qcom_dpu_linear_irq(&s));
    ok("ctl-start-interrupt-follows-latch");
    w(CTL + 0x30, 1);
    assert(!r(CTL + 0x30) && !r(CTL + 0x18) && !s.enabled_intfs);
    qcom_dpu_linear_reset(&s);
    assert(!r(I1 + 0xac) && !r(0x1014) && !qcom_dpu_linear_irq(&s));
    ok("ctl-and-device-reset-cancel-real-state");
    return 0;
}
