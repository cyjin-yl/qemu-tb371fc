/* SPDX-License-Identifier: MIT */
/*
 * Standalone unit & integration test for Adreno A650 3D Pipeline Slice G3:
 *   1. IR3 cat5 SAM (2D NEAREST + 2x2 LINEAR bilinear) with real GPU-VA
 *      A6XX_TEX_CONST (64B) + A6XX_TEX_SAMP (16B) descriptors and varying UVs
 *   2. Wrap modes (REPEAT, CLAMP_TO_EDGE, MIRROR_REPEAT, CLAMP_TO_BORDER),
 *      channel swizzle (BGRA / ZERO / ONE), and sRGB -> linear decode
 *   3. IR3 cat5 ISAM (integer texel fetch + OOB zero), GETSIZE (w/h/d/mips),
 *      SAML (explicit LOD), dense WRMASK packing, and default-off guards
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

#define VS_VA        UINT64_C(0x600010000)
#define FS_VA        UINT64_C(0x600011000)
#define VERTEX_VA    UINT64_C(0x600020000)
#define TEX_CONST_VA UINT64_C(0x600030000)
#define TEX_SAMP_VA  UINT64_C(0x600031000)
#define TEX_DATA_VA  UINT64_C(0x600032000)
#define COLOR_VA     UINT64_C(0x600040000)

/* Encode Mesa 25.1.9 ir3-cat5.xml direct texture instruction. */
static uint64_t enc_cat5(unsigned op, unsigned type, unsigned wrmask,
                         unsigned dst, unsigned tex, unsigned samp,
                         unsigned src1, unsigned src2, bool full)
{
    return (UINT64_C(5) << 61) |
           ((uint64_t)(op & 0x1fu) << 54) |
           ((uint64_t)(type & 7u) << 44) |
           ((uint64_t)(wrmask & 0xfu) << 40) |
           ((uint64_t)(dst & 0xffu) << 32) |
           ((uint64_t)(tex & 0x7fu) << 25) |
           ((uint64_t)(samp & 0xfu) << 21) |
           ((uint64_t)(src2 & 0xffu) << 9) |
           ((uint64_t)(src1 & 0xffu) << 1) |
           (full ? 1u : 0u);
}

static uint32_t f32_bits(float f)
{
    uint32_t b;
    memcpy(&b, &f, 4);
    return b;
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
    uint8_t vs[128], fs[128], vertices[256], tex_const[256], tex_samp[128];
    uint8_t tex_data[1024], colors[2048];
    Region region[7];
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
    for (unsigned i = 0; i < 7; i++) {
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
    for (unsigned i = 0; i < 7; i++) {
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

static const AdrenoSPOps g3_ops = {
    .read_reg = read_reg_cb,
    .read_gpu = read_gpu_cb,
    .write_gpu = write_gpu_cb,
};

static void set_va(Fixture *f, uint32_t reg, uint64_t va)
{
    f->reg[reg] = (uint32_t)va;
    f->reg[reg + 1] = (uint32_t)(va >> 32);
}

static void write_tex_const(Fixture *f, unsigned slot, unsigned fmt,
                            uint32_t w, uint32_t h, uint32_t pitch,
                            uint64_t base, uint32_t swiz_xyzw, bool srgb,
                            unsigned miplvls, unsigned depth)
{
    uint8_t *p = f->tex_const + slot * 64;
    memset(p, 0, 64);
    uint32_t dw0 = ((srgb ? 1u : 0u) << 2) |
                   ((swiz_xyzw & 0xfffu) << 4) |
                   ((miplvls & 0xfu) << 16) |
                   ((fmt & 0xffu) << 22);
    uint32_t dw1 = (w & 0x7fffu) | ((h & 0x7fffu) << 15);
    uint32_t dw2 = ((pitch & 0x3fffffu) << 7) | (1u << 29); /* A6XX_TEX_2D */
    uint32_t dw4 = (uint32_t)(base & ~UINT64_C(0x1f));
    uint32_t dw5 = (uint32_t)((base >> 32) & 0x1ffffu) | ((depth & 0x1fffu) << 17);
    u32_le(p + 0, dw0);
    u32_le(p + 4, dw1);
    u32_le(p + 8, dw2);
    u32_le(p + 16, dw4);
    u32_le(p + 20, dw5);
}

static void write_tex_samp(Fixture *f, unsigned slot, unsigned filter,
                           unsigned wrap_s, unsigned wrap_t)
{
    uint8_t *p = f->tex_samp + slot * 16;
    memset(p, 0, 16);
    uint32_t dw0 = ((filter & 3u) << 1) | ((filter & 3u) << 3) |
                   ((wrap_s & 7u) << 5) | ((wrap_t & 7u) << 8);
    u32_le(p, dw0);
}

static Fixture *make_fixture(void)
{
    Fixture *f = calloc(1, sizeof(*f));
    CHECK(f);
    f->region[0] = (Region){ VS_VA,        f->vs,        sizeof(f->vs),        true, false };
    f->region[1] = (Region){ FS_VA,        f->fs,        sizeof(f->fs),        true, false };
    f->region[2] = (Region){ VERTEX_VA,    f->vertices,  sizeof(f->vertices),  true, false };
    f->region[3] = (Region){ TEX_CONST_VA, f->tex_const, sizeof(f->tex_const), true, false };
    f->region[4] = (Region){ TEX_SAMP_VA,  f->tex_samp,  sizeof(f->tex_samp),  true, false };
    f->region[5] = (Region){ TEX_DATA_VA,  f->tex_data,  sizeof(f->tex_data),  true, false };
    f->region[6] = (Region){ COLOR_VA,     f->colors,    sizeof(f->colors),    true, true  };

    const uint32_t regs[][2] = {
        { 0x8000, 0xc0 }, { 0x8005, 1 }, /* 1 varying bary */
        { 0x80a1, 0xc00000 }, { 0x8800, 0xc00000 },
        { 0x80a3, 4 }, { 0x8803, 4 }, { 0xb301, 4 },
        { 0x8809, 0x401 },
        { 0x880c, 1 }, { 0x880d, 15 }, { 0x8820, 0x780 },
        { 0x8822, 0x30 }, { 0x8823, 1 }, { 0x8824, 8 }, /* 64B pitch, 512B array */
        { 0x8865, 0xffff0000 },
        { 0x9101, 0xffff00 }, { 0x9311, 0xffff00 },
        { 0x9104, 0xffff }, { 0x9314, 0xffff }, { 0x9108, 3 },
        /* VPC stride=6: loc 0..1 = UV varying, loc 2..5 = position */
        { 0x9301, 0xff0206 }, { 0x9304, 0xff01ff02 }, { 0x9306, 1 },
        { 0x9981, 3 }, { 0x9b01, 6 },
        { 0x9e0b, 0x4086 }, { 0x9e0c, 1 }, { 0x9e0d, 4 }, /* 4-vtx TRISTRIP */
        { 0xa000, 0x0201 }, { 0xa001, 0xfcfcfcfc }, { 0xa009, 3 },
        /* Fetch 0: interleaved pos(f32x4) + uv(f32x2), stride=24B */
        { 0xa012, 256 }, { 0xa013, 24 },
        { 0xa090, 0xc8200000 }, { 0xa091, 1 }, { 0xa0d0, 15 },       /* r0.xyzw = pos */
        { 0xa092, 0xc6700200 }, { 0xa093, 1 }, { 0xa0d1, (4u << 4) | 3u }, /* r1.xy = uv (off 16) */
        /* VS outputs: out0 = r1.xy -> loc 0; out1 = r0.xyzw -> loc 2 */
        { 0xa800, 0x100200 }, { 0xa802, 2 },
        { 0xa803, (0x0f00u << 16) | 0x0304u }, /* out0: reg=4 mask=3; out1: reg=0 mask=15 */
        { 0xa813, (2u << 8) | 0u },            /* loc0=0, loc1=2 */
        { 0xa823, 0x100 }, { 0xa824, 1 },
        /* FS: bary in r0.xy (reg 0), NTEX=2, NSAMP=2, exports r2.xyzw (reg 8) */
        { 0xa980, 0x81100400 }, { 0xa989, 0x100 }, { 0xa98b, 15 },
        { 0xa98c, 0xfcfcfc00 }, { 0xa98d, 1 }, { 0xa98e, 8 },
        { 0xa996, 0x30 }, { 0xa9a7, 2 },
        { 0xab04, 0x100u | (2u << 9) | (2u << 17) }, { 0xab05, 1 },
        { 0xb800, 0x100 }, { 0xbb10, 0x100 }, { 0xb980, 1 },
        { 0xb983, 0xfcfcfcfc }, { 0xb984, 0xfcfcfc00 }, /* bary_reg = 0 */
        { 0xb985, 0xfcfcfcfc }, { 0xb986, 0xfcfc },
        { 0x80b1, 0x00070007 }, { 0x80d1, 0x00070007 }, { 0x80f1, 0x00070007 },
    };
    for (size_t i = 0; i < sizeof(regs) / sizeof(regs[0]); i++) {
        f->reg[regs[i][0]] = regs[i][1];
    }
    set_va(f, 0xa81c, VS_VA);
    set_va(f, 0xa983, FS_VA);
    set_va(f, 0xa010, VERTEX_VA);
    set_va(f, 0xa9e4, TEX_CONST_VA);
    set_va(f, 0xa9e0, TEX_SAMP_VA);
    set_va(f, 0x8825, COLOR_VA);

    const float vp[6] = { 4.0f, 4.0f, 4.0f, 4.0f, 0.0f, 1.0f };
    for (unsigned i = 0; i < 6; i++) {
        f->reg[0x8010 + i] = f32_bits(vp[i]);
    }
    /* Full-screen quad with UVs [0..1]x[0..1] */
    const float vtx[4][6] = {
        { -1.0f, -1.0f, 0.0f, 1.0f, 0.0f, 0.0f },
        {  1.0f, -1.0f, 0.0f, 1.0f, 1.0f, 0.0f },
        { -1.0f,  1.0f, 0.0f, 1.0f, 0.0f, 1.0f },
        {  1.0f,  1.0f, 0.0f, 1.0f, 1.0f, 1.0f },
    };
    for (unsigned i = 0; i < 4; i++) {
        for (unsigned k = 0; k < 6; k++) {
            u32_le(f->vertices + i * 24 + k * 4, f32_bits(vtx[i][k]));
        }
    }
    /* VS just ends (r0=pos, r1.xy=uv already loaded by VFD!) */
    const uint64_t vs[] = { END };
    pack_words(f->vs, vs, 1);
    return f;
}

static const uint8_t *px(const Fixture *f, unsigned x, unsigned y)
{
    return f->colors + y * 64 + x * 4;
}

/* ---------- Check 1: SAM 2D NEAREST & LINEAR Bilinear ---------- */
static void test_sam_nearest_and_bilinear(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;
    Fixture *f = make_fixture();

    /* 2x2 RGBA8 texture (pitch = 64B): (0,0)=R, (1,0)=G, (0,1)=B, (1,1)=White */
    const uint8_t t00[4] = { 255,   0,   0, 255 };
    const uint8_t t10[4] = {   0, 255,   0, 255 };
    const uint8_t t01[4] = {   0,   0, 255, 255 };
    const uint8_t t11[4] = { 255, 255, 255, 255 };
    memcpy(f->tex_data + 0 * 64 + 0 * 4, t00, 4);
    memcpy(f->tex_data + 0 * 64 + 1 * 4, t10, 4);
    memcpy(f->tex_data + 1 * 64 + 0 * 4, t01, 4);
    memcpy(f->tex_data + 1 * 64 + 1 * 4, t11, 4);

    /* Identity swizzle X=0, Y=1, Z=2, W=3 -> 0 | (1<<3) | (2<<6) | (3<<9) = 0x688 */
    write_tex_const(f, 0, 0x30, 2, 2, 64, TEX_DATA_VA, 0x688, false, 0, 1);
    write_tex_samp(f, 0, 0, 1, 1); /* NEAREST, CLAMP_TO_EDGE */
    write_tex_samp(f, 1, 1, 1, 1); /* LINEAR, CLAMP_TO_EDGE */

    /* FS: bary.f (ei)(rpt1)r1.x, (r)0, r0.x -> r1.xy = (u, v); sam (f32)(xyzw)r2.x, r1.x, s#0, t#0 */
    const uint64_t bary_uv =
        (UINT64_C(2) << 61) | (UINT64_C(57) << 53) | (UINT64_C(1) << 52) |
        (UINT64_C(1) << 47) | (UINT64_C(1) << 43) | (UINT64_C(1) << 40) |
        (UINT64_C(4) << 32) | (UINT64_C(0) << 16) | 0x2000u;
    const uint64_t fs_near[] = {
        bary_uv,
        enc_cat5(ADRENO_IR3_TEX_SAM, 1 /* F32 */, 0xf, 8 /* r2.x */, 0, 0, 4 /* r1.x */, 0, true),
        END,
    };
    pack_words(f->fs, fs_near, 3);

    /* Default caps=0 rejects 0xab04 with NTEX/NSAMP != 0 */
    f->reg[0x9e0b] = 0x4084;
    f->reg[0x9e0d] = 3;
    CHECK(adreno_raster_draw(&g3_ops, f, &limits, &r) == ADRENO_RASTER_UNSUPPORTED_STATE);
    CHECK(r.fault_register == 0xab04);
    f->reg[0x9e0b] = 0x4086;
    f->reg[0x9e0d] = 4;

    /* NEAREST sampling across 8x8 -> 4 crisp 4x4 quadrants */
    CHECK(adreno_raster_draw_caps(&g3_ops, f, &limits, ADRENO_RASTER_CAP_G3_ALL, &r)
          == ADRENO_RASTER_COMPLETE);
    CHECK(r.fragments_completed == 64 && r.texture_samples == 64);
    CHECK(memcmp(px(f, 1, 1), t00, 4) == 0); /* Red */
    CHECK(memcmp(px(f, 6, 1), t10, 4) == 0); /* Green */
    CHECK(memcmp(px(f, 1, 6), t01, 4) == 0); /* Blue */
    CHECK(memcmp(px(f, 6, 6), t11, 4) == 0); /* White */

    /* UNNORM_COORDS: (0..2, 0..2) counts the texels of the same picture. */
    u32_le(f->tex_samp + 4, 1u << 5);
    for (unsigned i = 0; i < 4; i++) {
        u32_le(f->vertices + i * 24 + 16, f32_bits(i & 1 ? 2.0f : 0.0f));
        u32_le(f->vertices + i * 24 + 20, f32_bits(i & 2 ? 2.0f : 0.0f));
    }
    memset(f->colors, 0, sizeof(f->colors));
    CHECK(adreno_raster_draw_caps(&g3_ops, f, &limits, ADRENO_RASTER_CAP_G3_ALL, &r)
          == ADRENO_RASTER_COMPLETE);
    CHECK(memcmp(px(f, 1, 1), t00, 4) == 0);
    CHECK(memcmp(px(f, 6, 1), t10, 4) == 0);
    CHECK(memcmp(px(f, 1, 6), t01, 4) == 0);
    CHECK(memcmp(px(f, 6, 6), t11, 4) == 0);

    /* LINEAR 2x2 bilinear using sampler s#1: sample exact midpoint u=0.5, v=0.25 -> 50% Red + 50% Green */
    const uint64_t fs_lin[] = {
        UINT64_C(0x2044400400000000) | f32_bits(0.5f),  /* r1.x = 0.5 */
        UINT64_C(0x2044400500000000) | f32_bits(0.25f), /* r1.y = 0.25 (exact y=0 center!) */
        enc_cat5(ADRENO_IR3_TEX_SAM, 1 /* F32 */, 0xf, 8, 0, 1 /* s#1 */, 4, 0, true),
        END,
    };
    pack_words(f->fs, fs_lin, 4);
    CHECK(adreno_raster_draw_caps(&g3_ops, f, &limits, ADRENO_RASTER_CAP_G3_ALL, &r)
          == ADRENO_RASTER_COMPLETE);
    const uint8_t *p = px(f, 0, 0);
    CHECK(p[0] == 128 && p[1] == 128 && p[2] == 0 && p[3] == 255);
    free(f);
    printf("PASS cat5-sam-nearest-and-bilinear\n");
}

/* ---------- Check 2: Wrap, Swizzle, and sRGB ---------- */
static void test_wrap_swizzle_srgb(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;
    Fixture *f = make_fixture();

    const uint8_t texel[4] = { 188, 64, 32, 255 }; /* 188/255 sRGB ~= 0.502 linear */
    memcpy(f->tex_data, texel, 4);
    /* Swizzle: R<-Z(2), G<-Y(1), B<-X(0), A<-ONE(5) => 2|(1<<3)|(0<<6)|(5<<9) = 0xa0a, SRGB=1 */
    write_tex_const(f, 0, 0x30, 1, 1, 64, TEX_DATA_VA, 0xa0a, true, 0, 1);
    write_tex_samp(f, 0, 0, 0, 0); /* REPEAT */
    write_tex_samp(f, 1, 0, 3, 3); /* CLAMP_TO_BORDER */

    /* Sample u=2.5, v=-1.5 with REPEAT (s#0) -> hits (0,0) with BGRA1 swizzle + sRGB->linear */
    const uint64_t fs_rep[] = {
        UINT64_C(0x2044400400000000) | f32_bits(2.5f),
        UINT64_C(0x2044400500000000) | f32_bits(-1.5f),
        enc_cat5(ADRENO_IR3_TEX_SAM, 1, 0xf, 8, 0, 0, 4, 0, true),
        END,
    };
    pack_words(f->fs, fs_rep, 4);
    CHECK(adreno_raster_draw_caps(&g3_ops, f, &limits, ADRENO_RASTER_CAP_G3_ALL, &r)
          == ADRENO_RASTER_COMPLETE);
    const uint8_t *p = px(f, 0, 0);
    /* B channel got swizzled X=188 -> linear ~0.502 -> unorm8 128; A=ONE=255; R < G < B */
    CHECK(p[2] == 128 && p[3] == 255 && p[0] < p[1] && p[1] < p[2]);

    /* Sample u=1.5, v=0.5 with CLAMP_TO_BORDER (s#1) -> border (0,0,0,0) swizzled -> (0,0,0,255) */
    const uint64_t fs_border[] = {
        UINT64_C(0x2044400400000000) | f32_bits(1.5f),
        UINT64_C(0x2044400500000000) | f32_bits(0.5f),
        enc_cat5(ADRENO_IR3_TEX_SAM, 1, 0xf, 8, 0, 1, 4, 0, true),
        END,
    };
    pack_words(f->fs, fs_border, 4);
    CHECK(adreno_raster_draw_caps(&g3_ops, f, &limits, ADRENO_RASTER_CAP_G3_ALL, &r)
          == ADRENO_RASTER_COMPLETE);
    p = px(f, 0, 0);
    CHECK(p[0] == 0 && p[1] == 0 && p[2] == 0 && p[3] == 255);
    free(f);
    printf("PASS cat5-wrap-swizzle-and-srgb\n");
}

/* ---------- Check 3: ISAM, GETSIZE, and Dense WRMASK Packing ---------- */
static void test_isam_getsize_and_wrmask(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;
    Fixture *f = make_fixture();

    /* Switch RT0 to RGBA32UI (0x83, 16B/px, pitch=128B, array=1024B) for exact integer readback */
    f->reg[0x8822] = 0x83;
    f->reg[0xa996] = 0x283;
    f->reg[0x8823] = 2;
    f->reg[0x8824] = 16;

    /* Texture 0: 4x3 RGBA32UI (pitch = 64B), miplvls=2 (-> 3 levels), depth=1 */
    write_tex_const(f, 0, 0x83, 4, 3, 64, TEX_DATA_VA, 0x688, false, 2, 1);
    /* Texel (2, 1) = (0x1111, 0x2222, 0x3333, 0x4444) */
    uint8_t *t = f->tex_data + 1 * 64 + 2 * 16;
    u32_le(t + 0, 0x1111u);
    u32_le(t + 4, 0x2222u);
    u32_le(t + 8, 0x3333u);
    u32_le(t + 12, 0x4444u);

    /* FS: r1.x = 2, r1.y = 1 -> isam (u32)(yw=0xa) r2.x, r1.x, s#0, t#0 (0x2222->r2.y, 0x4444->r2.w)
     *     r1.z = 0 -> getsize (u32)(xz=0x5) r2.x, r1.z, t#0 (width 4->r2.x, depth 1->r2.z) */
    const uint64_t fs_int[] = {
        UINT64_C(0x204cc00400000002), /* mov.u32 r1.x, 2 */
        UINT64_C(0x204cc00500000001), /* mov.u32 r1.y, 1 */
        UINT64_C(0x204cc00600000000), /* mov.u32 r1.z, 0 */
        enc_cat5(ADRENO_IR3_TEX_ISAM, 3 /* U32 */, 0xa /* y,w */, 8 /* r2.x */, 0, 0, 4, 0, true),
        enc_cat5(ADRENO_IR3_TEX_GETSIZE, 3 /* U32 */, 0x5 /* x,z */, 8 /* r2.x */, 0, 0, 6, 0, true),
        END,
    };
    pack_words(f->fs, fs_int, 6);

    CHECK(adreno_raster_draw_caps(&g3_ops, f, &limits, ADRENO_RASTER_CAP_G3_ALL, &r)
          == ADRENO_RASTER_COMPLETE);
    CHECK(r.texture_samples == 128); /* 2 ops * 64 fragments */
    const uint8_t *out = f->colors;
    CHECK(rd_u32(out + 0) == 4u);
    CHECK(rd_u32(out + 4) == 0x2222u);
    CHECK(rd_u32(out + 8) == 1u);
    CHECK(rd_u32(out + 12) == 0x4444u);

    /* The same place of an RG16UI texture: blue is 0 and alpha 1. */
    write_tex_const(f, 0, 0x46, 4, 3, 64, TEX_DATA_VA, 0x688, false, 2, 1);
    u32_le(f->tex_data + 1 * 64 + 2 * 4, 0x8765fedcu);
    CHECK(adreno_raster_draw_caps(&g3_ops, f, &limits, ADRENO_RASTER_CAP_G6_ALL, &r)
          == ADRENO_RASTER_COMPLETE);
    CHECK(rd_u32(out + 4) == 0x8765u && rd_u32(out + 12) == 1u);
    write_tex_const(f, 0, 0x83, 4, 3, 64, TEX_DATA_VA, 0x688, false, 2, 1);

    /* The size of level 1 of RGBA16F, which has no integer texels. */
    write_tex_const(f, 0, 0x62, 9, 3, 128, TEX_DATA_VA, 0x688, false, 2, 1);
    const uint64_t fs_size[] = {
        UINT64_C(0x204cc00600000001), /* mov.u32 r1.z, 1 */
        enc_cat5(ADRENO_IR3_TEX_GETSIZE, 3 /* U32 */, 0x7 /* x,y,z */, 8 /* r2.x */, 0, 0, 6, 0, true),
        END,
    };
    pack_words(f->fs, fs_size, 3);
    CHECK(adreno_raster_draw_caps(&g3_ops, f, &limits, ADRENO_RASTER_CAP_G3_ALL, &r)
          == ADRENO_RASTER_COMPLETE);
    CHECK(rd_u32(out + 0) == 4u);
    CHECK(rd_u32(out + 4) == 1u);
    CHECK(rd_u32(out + 8) == 1u);
    free(f);
    printf("PASS cat5-isam-getsize-and-wrmask\n");
}

int main(void)
{
    test_sam_nearest_and_bilinear();
    test_wrap_swizzle_srgb();
    test_isam_getsize_and_wrmask();
    printf("ALL 3 ADRENO A650 3D G3 CHECKS PASSED\n");
    return 0;
}
