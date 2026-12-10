/* SPDX-License-Identifier: MIT */
/*
 * Standalone unit & integration test for Adreno A650 3D Pipeline Slice G2:
 *   1. Depth test & write for Z16_UNORM (DEPTH6_16), Z24_UNORM_S8_UINT (DEPTH6_24_8),
 *      and Z32_FLOAT (DEPTH6_32): front occluder rejects far quad, near passes
 *   2. Packed Z24S8 stencil + separate S8 two-sided front/back stencil ops
 *      (REPLACE, INCR_CLAMP, EQUAL, INVERT, write masks)
 *   3. Alpha blending (RGBA8 + RGBA32F): Porter-Duff SRC_ALPHA / ONE_MINUS_SRC_ALPHA,
 *      CONSTANT_COLOR, SUB/MIN/MAX opcodes, and integer RT blend rejection
 *   4. Per-MRT component write masks (RB_MRT[i].CONTROL COMPONENT_ENABLE bits 7..10):
 *      partial R|B write preserves G|A, mask=0 skips writes completely
 *   5. Non-G5 fragment budgets consume completed output, not early-Z attempts
 */
#include "hw/display/qcom-adreno-ir3.h"
#include "hw/display/qcom-adreno-raster.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(c) do { if (!(c)) { \
    fprintf(stderr, "FAIL %s:%d: %s\n", __func__, __LINE__, #c); abort(); \
} } while (0)

#define END UINT64_C(0x0300000000000000)

#define VS_VA      UINT64_C(0x600010000)
#define FS_VA      UINT64_C(0x600011000)
#define VERTEX_VA  UINT64_C(0x600020000)
#define COLOR_VA   UINT64_C(0x600040000)
#define DEPTH_VA   UINT64_C(0x600050000)
#define STENCIL_VA UINT64_C(0x600060000)

static uint32_t f32_bits(float f)
{
    uint32_t b;
    memcpy(&b, &f, 4);
    return b;
}

static float bits_f32(uint32_t b)
{
    float f;
    memcpy(&f, &b, 4);
    return f;
}

static void u32_le(uint8_t *p, uint32_t v)
{
    p[0] = v & 0xff;
    p[1] = (v >> 8) & 0xff;
    p[2] = (v >> 16) & 0xff;
    p[3] = (v >> 24) & 0xff;
}

static uint32_t rd_u32(const uint8_t *p)
{
    return p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) |
           ((uint32_t)p[3] << 24);
}

static void pack_words(uint8_t *out, const uint64_t *in, size_t count)
{
    CHECK(count * 8 <= 128);
    memset(out, 0, 128);
    for (size_t i = 0; i < count; i++) {
        u32_le(out + i * 8, (uint32_t)in[i]);
        u32_le(out + i * 8 + 4, (uint32_t)(in[i] >> 32));
    }
}

typedef struct Region {
    uint64_t base;
    uint8_t *data;
    size_t size;
    bool readable, writable;
} Region;

typedef struct Fixture {
    uint32_t reg[0xbc00];
    uint8_t vs[128], fs[128], vertices[256], colors[2048], depth[2048], stencil[512];
    Region region[6];
} Fixture;

static bool read_reg_cb(void *opaque, uint32_t reg, uint32_t *val)
{
    Fixture *f = opaque;
    if (reg >= 0xbc00) { return false; }
    *val = f->reg[reg];
    return true;
}

static bool read_gpu_cb(void *opaque, uint64_t va, void *data, size_t bytes,
                        AdrenoSPAccessIntent intent, uint32_t *checked)
{
    Fixture *f = opaque;
    (void)intent;
    *checked = ADRENO_SP_CHECKED_READ;
    for (unsigned i = 0; i < 6; i++) {
        Region *r = &f->region[i];
        if (va >= r->base && va - r->base <= r->size &&
            bytes <= r->size - (size_t)(va - r->base)) {
            if (!r->readable) { return false; }
            memcpy(data, r->data + (va - r->base), bytes);
            return true;
        }
    }
    return false;
}

static bool write_gpu_cb(void *opaque, uint64_t va, const void *data, size_t bytes,
                         AdrenoSPAccessIntent intent, uint32_t *checked,
                         size_t *completed)
{
    Fixture *f = opaque;
    (void)intent;
    *checked = ADRENO_SP_CHECKED_WRITE;
    *completed = 0;
    for (unsigned i = 0; i < 6; i++) {
        Region *r = &f->region[i];
        if (va >= r->base && va - r->base <= r->size &&
            bytes <= r->size - (size_t)(va - r->base)) {
            if (!r->writable) { return false; }
            memcpy(r->data + (va - r->base), data, bytes);
            *completed = bytes;
            return true;
        }
    }
    return false;
}

static const AdrenoSPOps g2_ops = {
    .read_reg = read_reg_cb,
    .read_gpu = read_gpu_cb,
    .write_gpu = write_gpu_cb,
};

static void set_va(Fixture *f, uint32_t reg, uint64_t va)
{
    f->reg[reg] = (uint32_t)va;
    f->reg[reg + 1] = (uint32_t)(va >> 32);
}

static void set_fs_color(Fixture *f, float r, float g, float b, float a)
{
    const uint64_t fs[] = {
        UINT64_C(0x2044400400000000) | f32_bits(r),
        UINT64_C(0x2044400500000000) | f32_bits(g),
        UINT64_C(0x2044400600000000) | f32_bits(b),
        UINT64_C(0x2044400700000000) | f32_bits(a),
        END,
    };
    pack_words(f->fs, fs, 5);
}

static void set_quad(Fixture *f, float x0, float y0, float x1, float y1,
                     float z, bool cw)
{
    /* TRISTRIP 4 vertices */
    const float v_ccw[4][4] = {
        { x0, y0, z, 1.0f }, { x1, y0, z, 1.0f },
        { x0, y1, z, 1.0f }, { x1, y1, z, 1.0f },
    };
    const float v_cw[4][4] = {
        { x0, y0, z, 1.0f }, { x0, y1, z, 1.0f },
        { x1, y0, z, 1.0f }, { x1, y1, z, 1.0f },
    };
    const float (*v)[4] = cw ? v_cw : v_ccw;
    for (unsigned i = 0; i < 4; i++) {
        for (unsigned k = 0; k < 4; k++) {
            u32_le(f->vertices + (i * 4 + k) * 4, f32_bits(v[i][k]));
        }
    }
}

static Fixture *make_fixture(void)
{
    Fixture *f = calloc(1, sizeof(*f));
    CHECK(f);
    f->region[0] = (Region){ VS_VA,      f->vs,       sizeof(f->vs),       true, false };
    f->region[1] = (Region){ FS_VA,      f->fs,       sizeof(f->fs),       true, false };
    f->region[2] = (Region){ VERTEX_VA,  f->vertices, sizeof(f->vertices), true, false };
    f->region[3] = (Region){ COLOR_VA,   f->colors,   sizeof(f->colors),   true, true  };
    f->region[4] = (Region){ DEPTH_VA,   f->depth,    sizeof(f->depth),    true, true  };
    f->region[5] = (Region){ STENCIL_VA, f->stencil,  sizeof(f->stencil),  true, true  };

    const uint32_t regs[][2] = {
        { 0x8000, 0xc0 }, /* Z_ZERO_TO_ONE (bit 6 = 0x40) | clip (0x80) */
        { 0x80a1, 0xc00000 }, { 0x8800, 0xc00000 },
        { 0x80a3, 4 }, { 0x8803, 4 }, { 0xb301, 4 },
        { 0x880c, 1 }, { 0x880d, 15 }, { 0x8820, 0x780 },
        { 0x8822, 0x30 }, { 0x8823, 1 }, { 0x8824, 8 }, /* pitch=64B, array=512B */
        { 0x8865, 0xffff0000 },
        { 0x9101, 0xffff00 }, { 0x9311, 0xffff00 },
        { 0x9104, 0xffff }, { 0x9314, 0xffff }, { 0x9108, 3 },
        { 0x9301, 0xff0004 }, { 0x9304, 0xff00ff00 }, { 0x9306, 1 },
        { 0x9981, 3 }, { 0x9b01, 4 },
        { 0x9e0b, 0x4086 }, { 0x9e0c, 1 }, { 0x9e0d, 4 }, /* 4-vtx TRISTRIP */
        { 0xa000, 0x101 }, { 0xa001, 0xfcfcfcfc }, { 0xa009, 3 },
        { 0xa012, 256 }, { 0xa013, 16 }, { 0xa090, 0xc8200000 },
        { 0xa091, 1 }, { 0xa0d0, 15 },
        { 0xa800, 0x100200 }, { 0xa802, 1 }, { 0xa803, 0xf04 },
        { 0xa823, 0x100 }, { 0xa824, 1 },
        { 0xa980, 0x81000400 }, { 0xa989, 0x100 }, { 0xa98b, 15 },
        { 0xa98c, 0xfcfcfc00 }, { 0xa98d, 1 }, { 0xa98e, 4 },
        { 0xa996, 0x30 }, { 0xab04, 0x100 }, { 0xab05, 1 },
        { 0xb800, 0x100 }, { 0xbb10, 0x100 },
        { 0xb983, 0xfcfcfcfc }, { 0xb984, 0xfcfcfcfc },
        { 0xb985, 0xfcfcfcfc }, { 0xb986, 0xfcfc },
        { 0x80b1, 0x00070007 }, { 0x80d1, 0x00070007 }, { 0x80f1, 0x00070007 },
    };
    for (size_t i = 0; i < sizeof(regs) / sizeof(regs[0]); i++) {
        f->reg[regs[i][0]] = regs[i][1];
    }
    set_va(f, 0xa81c, VS_VA);
    set_va(f, 0xa983, FS_VA);
    set_va(f, 0xa010, VERTEX_VA);
    set_va(f, 0x8825, COLOR_VA);
    set_va(f, 0x8875, DEPTH_VA);
    set_va(f, 0x8884, STENCIL_VA);

    const float vp[6] = { 4.0f, 4.0f, 4.0f, 4.0f, 0.0f, 1.0f };
    for (unsigned i = 0; i < 6; i++) {
        f->reg[0x8010 + i] = f32_bits(vp[i]);
    }
    const uint64_t vs[] = {
        UINT64_C(0x20044b0400000000), /* (rpt3)mov.f32f32 r1.x, (r)r0.x */
        END,
    };
    pack_words(f->vs, vs, 2);
    set_fs_color(f, 1.0f, 0.0f, 0.0f, 1.0f);
    return f;
}

static const uint8_t *px(const Fixture *f, unsigned x, unsigned y)
{
    return f->colors + y * 64 + x * 4;
}

/* ---------- Check 1: Z16, Z24S8, Z32F Depth Test & Write ---------- */
static void test_depth_formats(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;
    const unsigned fmts[3] = { 1, 2, 4 }; /* DEPTH6_16, DEPTH6_24_8, DEPTH6_32 */

    for (unsigned k = 0; k < 3; k++) {
        Fixture *f = make_fixture();
        unsigned fmt = fmts[k];
        /* Clear depth buffer to 1.0 (far plane) */
        for (unsigned y = 0; y < 8; y++) {
            for (unsigned x = 0; x < 8; x++) {
                if (fmt == 1) {
                    uint8_t *p = f->depth + y * 64 + x * 2;
                    p[0] = 0xff; p[1] = 0xff;
                } else if (fmt == 2) {
                    u32_le(f->depth + y * 64 + x * 4, 0x00ffffffu);
                } else {
                    u32_le(f->depth + y * 64 + x * 4, f32_bits(1.0f));
                }
            }
        }
        /* Z_TEST_ENABLE(1) | Z_WRITE_ENABLE(2) | ZFUNC=LESS(1<<2) | Z_READ(64) */
        f->reg[0x8871] = 1u | 2u | (1u << 2) | (1u << 6);
        f->reg[0x8114] = 1u;
        f->reg[0x8872] = fmt;
        f->reg[0x8873] = 1; /* pitch = 64B */
        f->reg[0x8874] = 8; /* array_pitch = 512B */

        /* Pass 1: Red quad at z=0.5 covering [2..6)x[2..6) = 16 px */
        set_quad(f, -0.5f, -0.5f, 0.5f, 0.5f, 0.5f, false);
        set_fs_color(f, 1.0f, 0.0f, 0.0f, 1.0f);
        CHECK(adreno_raster_draw_caps(&g2_ops, f, &limits, ADRENO_RASTER_CAP_G2_ALL, &r)
              == ADRENO_RASTER_COMPLETE);
        CHECK(r.fragments_completed == 16 && r.fragments_depth_failed == 0);
        CHECK(r.depth_bytes_written == (fmt == 1 ? 32u : 64u));

        /* Pass 2: Blue quad at z=0.75 (farther) over full [0..8)x[0..8) = 64 px:
         * 16 center pixels MUST fail depth test (stay red), 48 outer pixels pass (blue)! */
        set_quad(f, -1.0f, -1.0f, 1.0f, 1.0f, 0.75f, false);
        set_fs_color(f, 0.0f, 0.0f, 1.0f, 1.0f);
        CHECK(adreno_raster_draw_caps(&g2_ops, f, &limits, ADRENO_RASTER_CAP_G2_ALL, &r)
              == ADRENO_RASTER_COMPLETE);
        CHECK(r.fragments_depth_failed == 16 && r.fragments_completed == 48);
        CHECK(px(f, 3, 3)[0] == 255 && px(f, 3, 3)[2] == 0);
        CHECK(px(f, 0, 0)[0] == 0 && px(f, 0, 0)[2] == 255);

        /* Pass 3: Green quad at z=0.25 (nearer) over [2..4)x[2..4) = 4 px passes */
        set_quad(f, -0.5f, -0.5f, 0.0f, 0.0f, 0.25f, false);
        set_fs_color(f, 0.0f, 1.0f, 0.0f, 1.0f);
        CHECK(adreno_raster_draw_caps(&g2_ops, f, &limits, ADRENO_RASTER_CAP_G2_ALL, &r)
              == ADRENO_RASTER_COMPLETE);
        CHECK(r.fragments_completed == 4 && r.fragments_depth_failed == 0);
        CHECK(px(f, 2, 2)[1] == 255 && px(f, 5, 5)[0] == 255);

        /* Default caps=0 must still reject 0x8871 != 0 */
        f->reg[0x9e0b] = 0x4084;
        f->reg[0x9e0d] = 3;
        f->reg[0x8114] = 0;
        CHECK(adreno_raster_draw(&g2_ops, f, &limits, &r) == ADRENO_RASTER_UNSUPPORTED_STATE);
        CHECK(r.fault_register == 0x8871);
        free(f);
    }
    printf("PASS depth-z16-z24s8-z32f-occlusion\n");
}

/* ---------- Check 2: Packed Z24S8 & Separate S8 Two-Sided Stencil ---------- */
static void test_stencil(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;

    /* 2A: Packed Z24S8 stencil mask: write ref=0x55 into [2..6)x[2..6), then draw where EQUAL */
    Fixture *f = make_fixture();
    for (unsigned i = 0; i < 128; i++) {
        u32_le(f->depth + i * 4, 0x00ffffffu); /* z=1.0, s=0x00 */
    }
    f->reg[0x8872] = 2; /* DEPTH6_24_8 */
    f->reg[0x8873] = 1;
    f->reg[0x8874] = 8;
    f->reg[0x8881] = 0; /* packed Z24S8 */
    /* STENCIL_ENABLE(1) | FUNC=ALWAYS(7<<8) | ZPASS=REPLACE(2<<14) */
    f->reg[0x8880] = 1u | (7u << 8) | (2u << 14);
    f->reg[0x8887] = 0x55u; /* REF=0x55 */
    f->reg[0x8888] = 0xffu; /* MASK=0xff */
    f->reg[0x8889] = 0xffu; /* WRMASK=0xff */
    f->reg[0x8820] = 0x000u; /* color write_mask=0 during stencil mark pass */
    set_quad(f, -0.5f, -0.5f, 0.5f, 0.5f, 0.5f, false);
    CHECK(adreno_raster_draw_caps(&g2_ops, f, &limits, ADRENO_RASTER_CAP_G2_ALL, &r)
          == ADRENO_RASTER_COMPLETE);
    CHECK(r.color_bytes_written == 0 && r.depth_bytes_written == 64);
    CHECK((rd_u32(f->depth + 3 * 64 + 3 * 4) >> 24) == 0x55u);
    CHECK((rd_u32(f->depth + 0 * 64 + 0 * 4) >> 24) == 0x00u);

    /* Pass 2: Draw green full-screen ONLY where stencil EQUAL 0x55 */
    f->reg[0x8820] = 0x780u; /* RGBA write mask = 0xf */
    f->reg[0x8880] = 1u | (2u << 8); /* FUNC=EQUAL(2), KEEP(0) */
    set_quad(f, -1.0f, -1.0f, 1.0f, 1.0f, 0.5f, false);
    set_fs_color(f, 0.0f, 1.0f, 0.0f, 1.0f);
    CHECK(adreno_raster_draw_caps(&g2_ops, f, &limits, ADRENO_RASTER_CAP_G2_ALL, &r)
          == ADRENO_RASTER_COMPLETE);
    CHECK(r.fragments_completed == 16 && r.fragments_stencil_failed == 48);
    CHECK(px(f, 3, 3)[1] == 255 && px(f, 0, 0)[1] == 0);
    free(f);

    /* 2B: Separate S8 two-sided stencil: front INCR_CLAMP (+1), back INVERT (~0=0xff) */
    f = make_fixture();
    f->reg[0x8881] = 1; /* SEPARATE_STENCIL */
    f->reg[0x8882] = 1; /* pitch = 64B */
    f->reg[0x8883] = 8; /* array = 512B */
    /* Front: ALWAYS, ZPASS=INCR_CLAMP(3<<14); Back: ALWAYS(7<<20), ZPASS_BF=INVERT(5<<26) */
    f->reg[0x8880] = 1u | 2u | (7u << 8) | (3u << 14) | (7u << 20) | (5u << 26);
    f->reg[0x8887] = 0x0000u;
    f->reg[0x8888] = 0xffffu;
    f->reg[0x8889] = 0xffffu;
    /* CCW (front) on [0..2)x[0..2) -> stencil = 1 */
    set_quad(f, -1.0f, -1.0f, -0.5f, -0.5f, 0.5f, false);
    CHECK(adreno_raster_draw_caps(&g2_ops, f, &limits, ADRENO_RASTER_CAP_G2_ALL, &r)
          == ADRENO_RASTER_COMPLETE);
    CHECK(r.stencil_bytes_written == 4 && f->stencil[0] == 1);
    /* CW (back) on [6..8)x[6..8) -> stencil = ~0 = 0xff */
    set_quad(f, 0.5f, 0.5f, 1.0f, 1.0f, 0.5f, true);
    CHECK(adreno_raster_draw_caps(&g2_ops, f, &limits, ADRENO_RASTER_CAP_G2_ALL, &r)
          == ADRENO_RASTER_COMPLETE);
    CHECK(r.stencil_bytes_written == 4 && f->stencil[7 * 64 + 7] == 0xff);
    free(f);
    printf("PASS packed-z24s8-and-separate-s8-two-sided-stencil\n");
}

/* ---------- Check 3: Alpha Blending (RGBA8 + RGBA32F) ---------- */
static void test_alpha_blending(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;
    Fixture *f = make_fixture();

    /* Pre-fill destination (2,2) with opaque blue (0, 0, 255, 255) */
    for (unsigned y = 0; y < 8; y++) {
        for (unsigned x = 0; x < 8; x++) {
            uint8_t *p = f->colors + y * 64 + x * 4;
            p[0] = 0; p[1] = 0; p[2] = 255; p[3] = 255;
        }
    }
    /* Enable blend on RT0: RGB = SRC_ALPHA(6) * src + ONE_MINUS_SRC_ALPHA(7) * dst;
     * Alpha = ONE(1) * src + ZERO(0) * dst */
    f->reg[0x8865] = 0xffff0001u; /* ENABLE_BLEND bit 0 */
    f->reg[0xa989] = 0x00000101u; /* SP_BLEND_CNTL bit 0 */
    f->reg[0x8820] = 0x783u;      /* BLEND | BLEND2 | COMPONENT_ENABLE=0xf */
    f->reg[0x8821] = (6u << 0) | (0u << 5) | (7u << 8) |
                     (1u << 16) | (0u << 21) | (0u << 24);
    set_quad(f, -0.5f, -0.5f, 0.5f, 0.5f, 0.5f, false);
    /* Source = (1.0, 0.0, 0.0, 0.5) -> blended = (0.5, 0.0, 0.5, 0.5) -> (128, 0, 128, 128) */
    set_fs_color(f, 1.0f, 0.0f, 0.0f, 0.5f);
    CHECK(adreno_raster_draw_caps(&g2_ops, f, &limits, ADRENO_RASTER_CAP_G2_ALL, &r)
          == ADRENO_RASTER_COMPLETE);
    const uint8_t *p = px(f, 2, 2);
    CHECK(p[0] == 128 && p[1] == 0 && p[2] == 128 && p[3] == 128);

    /* Blend with CONSTANT_COLOR (12) + BLEND_MAX (4) on RGBA32F (0x82) */
    f->reg[0x8822] = 0x82; /* RGBA32F (16B/px) */
    f->reg[0xa996] = 0x82;
    f->reg[0x8823] = 2;    /* pitch = 128B (8 px) */
    f->reg[0x8824] = 16;   /* array = 1024B */
    f->reg[0x8860] = f32_bits(0.5f); /* const R */
    f->reg[0x8861] = f32_bits(0.25f); /* const G */
    f->reg[0x8862] = f32_bits(1.0f); /* const B */
    f->reg[0x8863] = f32_bits(1.0f); /* const A */
    /* RGB: SRC*CONST_COLOR(12) + DST*ONE(1); Alpha: MAX(4) */
    f->reg[0x8821] = (12u << 0) | (0u << 5) | (1u << 8) |
                     (1u << 16) | (4u << 21) | (1u << 24);
    /* Pre-fill dst pixel (2,2) = (0.25, 0.5, 0.0, 0.75) */
    uint8_t *fp = f->colors + 2 * 128 + 2 * 16;
    u32_le(fp + 0, f32_bits(0.25f));
    u32_le(fp + 4, f32_bits(0.5f));
    u32_le(fp + 8, f32_bits(0.0f));
    u32_le(fp + 12, f32_bits(0.75f));
    set_fs_color(f, 1.0f, 2.0f, 0.5f, 0.25f);
    CHECK(adreno_raster_draw_caps(&g2_ops, f, &limits, ADRENO_RASTER_CAP_G2_ALL, &r)
          == ADRENO_RASTER_COMPLETE);
    /* R = 1.0*0.5 + 0.25 = 0.75; G = 2.0*0.25 + 0.5 = 1.0; B = 0.5*1 + 0 = 0.5; A = max(0.25,0.75)=0.75 */
    CHECK(fabsf(bits_f32(rd_u32(fp + 0)) - 0.75f) < 1e-6f);
    CHECK(fabsf(bits_f32(rd_u32(fp + 4)) - 1.00f) < 1e-6f);
    CHECK(fabsf(bits_f32(rd_u32(fp + 8)) - 0.50f) < 1e-6f);
    CHECK(fabsf(bits_f32(rd_u32(fp + 12)) - 0.75f) < 1e-6f);

    /* Integer RT (RGBA32UI = 0x83) with blend enabled must reject */
    f->reg[0x8822] = 0x83;
    f->reg[0xa996] = 0x283;
    CHECK(adreno_raster_draw_caps(&g2_ops, f, &limits, ADRENO_RASTER_CAP_G2_ALL, &r)
          == ADRENO_RASTER_UNSUPPORTED_STATE);
    free(f);
    printf("PASS alpha-blending-rgba8-and-rgba32f\n");
}

/* ---------- Check 4: Per-MRT Write Masks ---------- */
static void test_write_masks(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;
    Fixture *f = make_fixture();

    /* Pre-fill dst with (10, 20, 30, 40) */
    for (unsigned y = 0; y < 8; y++) {
        for (unsigned x = 0; x < 8; x++) {
            uint8_t *p = f->colors + y * 64 + x * 4;
            p[0] = 10; p[1] = 20; p[2] = 30; p[3] = 40;
        }
    }
    /* Write mask = 0x5 (R=bit0, B=bit2 only) -> bits 7..10 = 0x5 << 7 = 0x280 */
    f->reg[0x8820] = 0x280u;
    set_quad(f, -0.5f, -0.5f, 0.5f, 0.5f, 0.5f, false);
    set_fs_color(f, 1.0f, 1.0f, 1.0f, 1.0f);
    CHECK(adreno_raster_draw_caps(&g2_ops, f, &limits, ADRENO_RASTER_CAP_G2_ALL, &r)
          == ADRENO_RASTER_COMPLETE);
    const uint8_t *p = px(f, 3, 3);
    CHECK(p[0] == 255 && p[1] == 20 && p[2] == 255 && p[3] == 40);
    /* Outside quad untouched */
    const uint8_t *o = px(f, 0, 0);
    CHECK(o[0] == 10 && o[1] == 20 && o[2] == 30 && o[3] == 40);
    free(f);
    printf("PASS per-mrt-component-write-masks\n");
}

/* ---------- Check 5: Non-G5 budget remains based on completed output ---------- */
static void test_fragment_completed_budget(void)
{
    const uint32_t caps[4] = {
        ADRENO_RASTER_CAP_G1_ALL, ADRENO_RASTER_CAP_G2_ALL,
        ADRENO_RASTER_CAP_G3_ALL, ADRENO_RASTER_CAP_G4_ALL,
    };

    /* Every non-G5 profile stops after four completed fragments. */
    for (unsigned k = 0; k < 4; k++) {
        AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
        AdrenoRasterResult r;
        Fixture *f = make_fixture();
        limits.max_fragments = 4;
        set_quad(f, -1.0f, -1.0f, 1.0f, 1.0f, 0.5f, false);
        set_fs_color(f, 1.0f, 1.0f, 1.0f, 1.0f);
        CHECK(adreno_raster_draw_caps(&g2_ops, f, &limits, caps[k], &r) ==
              ADRENO_RASTER_RESOURCE_LIMIT);
        CHECK(r.fragments_attempted == 4 && r.fragments_completed == 4);
        free(f);
    }

    /* Early-Z rejection must not consume that completed-fragment budget. */
    for (unsigned k = 1; k < 4; k++) {
        AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
        AdrenoRasterResult r;
        Fixture *f = make_fixture();
        limits.max_fragments = 4;
        for (unsigned y = 0; y < 8; y++) {
            for (unsigned x = 0; x < 8; x++) {
                u32_le(f->depth + y * 64 + x * 4, f32_bits(1.0f));
            }
        }
        f->reg[0x8871] = 1u | (1u << 6); /* Z_TEST_ENABLE | Z_READ, LESS */
        f->reg[0x8872] = 4; /* DEPTH6_32 */
        f->reg[0x8873] = 1;
        f->reg[0x8874] = 8;
        set_quad(f, -1.0f, -1.0f, 1.0f, 1.0f, 0.5f, false);
        CHECK(adreno_raster_draw_caps(&g2_ops, f, &limits, caps[k], &r) ==
              ADRENO_RASTER_COMPLETE);
        CHECK(r.fragments_attempted == 64 && r.fragments_depth_failed == 64);
        CHECK(r.fragments_completed == 0);
        free(f);
    }
    printf("PASS non-g5-completed-fragment-budget\n");
}

int main(void)
{
    test_depth_formats();
    test_stencil();
    test_alpha_blending();
    test_write_masks();
    test_fragment_completed_budget();
    printf("ALL 5 ADRENO A650 3D G2 CHECKS PASSED\n");
    return 0;
}
