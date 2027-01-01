/* SPDX-License-Identifier: MIT */
/*
 * Standalone unit & integration test for Adreno A650 3D Pipeline Slice G4:
 *   1. Strict default-off / G3-only guards and G4 state/alignment/overlap
 *      validation (FLAG_DEPTH rejected, linear+UBWC rejected, unaligned TILE6_3
 *      pitch rejected, flag/color VA overlap rejected, unknown flag 0x05 rejected)
 *   2. Render into a 64x16 TILE6_3 + UBWC v3 RGBA8 render target with mixed
 *      0xff (zero) and 0xfe (solid-one) fast-clear blocks: verifies partial-write
 *      256B block materialization, flag transitions (0xff/0xfe -> 0x00), untouched
 *      blocks preserved, and exact 4 KiB macrotile pixel layout
 *   3. Pass 2: Sample that exact TILE6_3 + UBWC v3 surface via IR3 cat5 SAM
 *      (testing materialized 0x00, fast-clear 0xff, fast-clear 0xfe, RGBA32F
 *      TILE6_3 0xfe -> 1.0f, and unknown compressed flag 0x05 rejection)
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

#define VS_VA        UINT64_C(0x700010000)
#define FS_VA        UINT64_C(0x700011000)
#define VERTEX_VA    UINT64_C(0x700020000)
#define TEX_CONST_VA UINT64_C(0x700030000)
#define TEX_SAMP_VA  UINT64_C(0x700031000)
#define UBWC_DATA_VA UINT64_C(0x700040000)
#define UBWC_FLAG_VA UINT64_C(0x700050000)
#define OUT_COLOR_VA UINT64_C(0x700060000)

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

/* mov.f32f32 dst, imm32 (cat1) */
static uint64_t mov_f32_imm(unsigned dst, float f)
{
    return UINT64_C(0x2044400000000000) |
           ((uint64_t)(dst & 0xffu) << 32) | f32_bits(f);
}

typedef struct Region {
    uint64_t base;
    uint8_t *data;
    size_t size;
    bool readable, writable;
} Region;

typedef struct Fixture {
    uint32_t reg[0xbc00];
    uint8_t vs[128], fs[128], vertices[256], tex_const[128], tex_samp[64];
    uint8_t ubwc_data[4096], ubwc_flag[1024], out_color[1024];
    Region region[8];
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
    for (unsigned i = 0; i < 8; i++) {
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
    for (unsigned i = 0; i < 8; i++) {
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

static const AdrenoSPOps g4_ops = {
    .read_reg = read_reg_cb,
    .read_gpu = read_gpu_cb,
    .write_gpu = write_gpu_cb,
};

static void set_va(Fixture *f, uint32_t reg, uint64_t va)
{
    f->reg[reg] = (uint32_t)va;
    f->reg[reg + 1] = (uint32_t)(va >> 32);
}

static Fixture *make_pass1_fixture(void)
{
    Fixture *f = calloc(1, sizeof(*f));
    CHECK(f);
    f->region[0] = (Region){ VS_VA,        f->vs,        sizeof(f->vs),        true, false };
    f->region[1] = (Region){ FS_VA,        f->fs,        sizeof(f->fs),        true, false };
    f->region[2] = (Region){ VERTEX_VA,    f->vertices,  sizeof(f->vertices),  true, false };
    f->region[3] = (Region){ TEX_CONST_VA, f->tex_const, sizeof(f->tex_const), true, false };
    f->region[4] = (Region){ TEX_SAMP_VA,  f->tex_samp,  sizeof(f->tex_samp),  true, false };
    f->region[5] = (Region){ UBWC_DATA_VA, f->ubwc_data, sizeof(f->ubwc_data), true, true  };
    f->region[6] = (Region){ UBWC_FLAG_VA, f->ubwc_flag, sizeof(f->ubwc_flag), true, true  };
    f->region[7] = (Region){ OUT_COLOR_VA, f->out_color, sizeof(f->out_color), true, true  };

    const uint32_t regs[][2] = {
        { 0x8000, 0xc0 }, { 0x8005, 0 },
        { 0x80a1, 0xc00000 }, { 0x8800, 0xc00000 },
        { 0x8801, 0x00010000 }, /* FLAG_MRTS = bit 0 (MRT0 UBWC enabled) */
        { 0x80a3, 4 }, { 0x8803, 4 }, { 0xb301, 4 },
        { 0x8809, 0 },
        { 0x880c, 1 }, { 0x880d, 15 }, { 0x8820, 0x780 },
        { 0x8822, 0x330 }, /* RGBA8 (0x30) | TILE6_3 (3 << 8) */
        { 0x8823, 4 },     /* pitch = 256B (64 RGBA8 px = 1 macrotile wide) */
        { 0x8824, 64 },    /* array_pitch = 4096B (64x16 = 1 macrotile) */
        { 0x8905, 1u | (8u << 11) }, /* flag_pitch=64B, flag_array_pitch=1024B */
        { 0x8865, 0xffff0000 },
        { 0x9101, 0xffff00 }, { 0x9311, 0xffff00 },
        { 0x9104, 0xffff }, { 0x9314, 0xffff }, { 0x9108, 3 },
        { 0x9301, 0xff0004 }, { 0x9304, 0xff00ff00 }, { 0x9306, 1 },
        { 0x9981, 3 }, { 0x9b01, 4 },
        { 0x9e0b, 0x4086 }, { 0x9e0c, 1 }, { 0x9e0d, 4 }, /* 4-vtx TRISTRIP */
        { 0xa000, 0x0101 }, { 0xa001, 0xfcfcfcfc }, { 0xa009, 3 },
        { 0xa012, 256 }, { 0xa013, 16 },
        { 0xa090, 0xc8200000 }, { 0xa091, 1 }, { 0xa0d0, 15 },
        { 0xa800, 0x100100 }, { 0xa802, 1 }, { 0xa803, 0x0f00 },
        { 0xa813, 0 }, { 0xa823, 0x100 }, { 0xa824, 1 },
        { 0xa980, 0x81000400 }, { 0xa989, 0x100 }, { 0xa98b, 15 },
        { 0xa98c, 0xfcfcfc00 }, { 0xa98d, 1 }, { 0xa98e, 0 },
        { 0xa996, 0x30 }, { 0xab04, 0x100 }, { 0xab05, 1 },
        { 0xb800, 0x100 }, { 0xbb10, 0x100 }, { 0xb980, 0 },
        { 0xb983, 0xfcfcfcfc }, { 0xb984, 0xfcfcfcfc },
        { 0xb985, 0xfcfcfcfc }, { 0xb986, 0xfcfc },
        { 0x80b1, 0x000f003f }, { 0x80d1, 0x000f003f }, { 0x80f1, 0x000f003f },
    };
    for (size_t i = 0; i < sizeof(regs) / sizeof(regs[0]); i++) {
        f->reg[regs[i][0]] = regs[i][1];
    }
    set_va(f, 0xa81c, VS_VA);
    set_va(f, 0xa983, FS_VA);
    set_va(f, 0xa010, VERTEX_VA);
    set_va(f, 0x8825, UBWC_DATA_VA);
    set_va(f, 0x8903, UBWC_FLAG_VA);

    /* Viewport maps NDC [-1..1]x[-1..1] -> [0..64]x[0..16] */
    const float vp[6] = { 32.0f, 32.0f, 8.0f, 8.0f, 0.0f, 1.0f };
    for (unsigned i = 0; i < 6; i++) {
        f->reg[0x8010 + i] = f32_bits(vp[i]);
    }

    /* Quad covering x in [2..20) (centers 2.5..19.5), y in [1..3) (centers 1.5..2.5):
     * touches UBWC block (0,0) [x=0..15,y=0..3] AND block (1,0) [x=16..31,y=0..3]. */
    float x0 = (2.0f - 32.0f) / 32.0f, x1 = (20.0f - 32.0f) / 32.0f;
    float y0 = (1.0f - 8.0f) / 8.0f,   y1 = (3.0f - 8.0f) / 8.0f;
    const float vtx[4][4] = {
        { x0, y0, 0.0f, 1.0f }, { x1, y0, 0.0f, 1.0f },
        { x0, y1, 0.0f, 1.0f }, { x1, y1, 0.0f, 1.0f },
    };
    for (unsigned i = 0; i < 4; i++) {
        for (unsigned k = 0; k < 4; k++) {
            u32_le(f->vertices + i * 16 + k * 4, f32_bits(vtx[i][k]));
        }
    }
    const uint64_t vs[] = { END };
    const uint64_t fs[] = {
        mov_f32_imm(0, 240.0f / 255.0f),
        mov_f32_imm(1,  32.0f / 255.0f),
        mov_f32_imm(2,  16.0f / 255.0f),
        mov_f32_imm(3,   1.0f),
        END,
    };
    pack_words(f->vs, vs, 1);
    pack_words(f->fs, fs, 5);
    return f;
}

static void write_tex_const_ubwc(Fixture *f, unsigned slot, unsigned fmt,
                                 uint32_t w, uint32_t h, uint32_t pitch,
                                 uint64_t base, uint64_t flag_base,
                                 uint32_t flag_pitch)
{
    uint8_t *p = f->tex_const + slot * 64;
    memset(p, 0, 64);
    uint32_t dw0 = 3u | (0x688u << 4) | ((fmt & 0xffu) << 22); /* TILE6_3, XYZW */
    uint32_t dw1 = (w & 0x7fffu) | ((h & 0x7fffu) << 15);
    uint32_t dw2 = ((pitch & 0x3fffffu) << 7) | (1u << 29); /* A6XX_TEX_2D */
    uint32_t dw3 = (1u << 27) | (1u << 28); /* TILE_ALL | FLAG */
    uint32_t dw4 = (uint32_t)(base & ~UINT64_C(0x1f));
    uint32_t dw5 = (uint32_t)((base >> 32) & 0x1ffffu) | (1u << 17);
    uint32_t dw7 = (uint32_t)(flag_base & ~UINT64_C(0x1f));
    uint32_t dw8 = (uint32_t)((flag_base >> 32) & 0x1ffffu);
    uint32_t dw10 = (flag_pitch >> 6) & 0x7fu;
    u32_le(p + 0, dw0);   u32_le(p + 4, dw1);   u32_le(p + 8, dw2);
    u32_le(p + 12, dw3);  u32_le(p + 16, dw4);  u32_le(p + 20, dw5);
    u32_le(p + 28, dw7);  u32_le(p + 32, dw8);  u32_le(p + 40, dw10);
}

static void write_tex_samp_nearest(Fixture *f, unsigned slot)
{
    uint8_t *p = f->tex_samp + slot * 16;
    memset(p, 0, 16);
    /* NEAREST, CLAMP_TO_EDGE on S & T */
    u32_le(p, (1u << 5) | (1u << 8));
}

/* ---------- Check 1: Default-off & G4 Negative Validation Guards ---------- */
static void test_g4_guards(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;
    Fixture *f = make_pass1_fixture();

    /* Default caps=0 rejects 0x8801 FLAG_MRTS (use TRILIST so draw init passes) */
    f->reg[0x9e0b] = 0x4084;
    f->reg[0x9e0d] = 3;
    CHECK(adreno_raster_draw_caps(&g4_ops, f, &limits, 0, &r) ==
          ADRENO_RASTER_UNSUPPORTED_STATE);
    CHECK(r.fault_register == 0x8801);
    /* G3-only caps also reject 0x8801 FLAG_MRTS and TILE6_3 */
    CHECK(adreno_raster_draw_caps(&g4_ops, f, &limits, ADRENO_RASTER_CAP_G3_ALL, &r) ==
          ADRENO_RASTER_UNSUPPORTED_STATE);
    CHECK(r.fault_register == 0x8801);
    f->reg[0x8801] = 0;
    CHECK(adreno_raster_draw_caps(&g4_ops, f, &limits, ADRENO_RASTER_CAP_G3_ALL, &r) ==
          ADRENO_RASTER_UNSUPPORTED_STATE);
    CHECK(r.fault_register == 0x8822);

    /* A tiled target with a flag buffer needs its own FLAG_MRTS bit.
     * Preserve the cache control bits in the fault report. */
    f->reg[0x8801] = 0x10;
    CHECK(adreno_raster_draw_caps(&g4_ops, f, &limits, ADRENO_RASTER_CAP_G4_ALL, &r) ==
          ADRENO_RASTER_UNSUPPORTED_STATE);
    CHECK(r.fault_register == 0x8801 && r.fault_register_value == 0x10);
    CHECK(!r.color_bytes_written && !r.ubwc_blocks_written);

    /* Even with G4 enabled: FLAG_DEPTH (bit 14) is rejected */
    f->reg[0x8801] = 0x00004000;
    CHECK(adreno_raster_draw_caps(&g4_ops, f, &limits, ADRENO_RASTER_CAP_G4_ALL, &r) ==
          ADRENO_RASTER_UNSUPPORTED_STATE);
    CHECK(r.fault_register == 0x8801);

    /* UBWC flag enabled with linear tile_mode=0 rejected */
    f->reg[0x8801] = 0x00010000;
    f->reg[0x8822] = 0x30;
    CHECK(adreno_raster_draw_caps(&g4_ops, f, &limits, ADRENO_RASTER_CAP_G4_ALL, &r) ==
          ADRENO_RASTER_UNSUPPORTED_STATE);
    CHECK(r.fault_register == 0x8822);

    /* Unaligned TILE6_3 pitch (128B, not 256B aligned) rejected */
    f->reg[0x8822] = 0x330;
    f->reg[0x8823] = 2;
    CHECK(adreno_raster_draw_caps(&g4_ops, f, &limits, ADRENO_RASTER_CAP_G4_ALL, &r) ==
          ADRENO_RASTER_UNSUPPORTED_STATE);
    CHECK(r.fault_register == 0x8823);

    /* Flag VA overlapping color VA rejected */
    f->reg[0x8823] = 4;
    set_va(f, 0x8903, UBWC_DATA_VA + 512);
    CHECK(adreno_raster_draw_caps(&g4_ops, f, &limits, ADRENO_RASTER_CAP_G4_ALL, &r) ==
          ADRENO_RASTER_UNSUPPORTED_STATE);
    CHECK(r.fault_register == 0x8903);

    /* A flag that no one initialized (0x05): the block's pixels are undefined,
     * the ones that are drawn are not. */
    set_va(f, 0x8903, UBWC_FLAG_VA);
    f->reg[0x9e0b] = 0x4086;
    f->reg[0x9e0d] = 4;
    memset(f->ubwc_flag, 0x05, sizeof(f->ubwc_flag));
    CHECK(adreno_raster_draw_caps(&g4_ops, f, &limits, ADRENO_RASTER_CAP_G4_ALL, &r) ==
          ADRENO_RASTER_COMPLETE);
    CHECK(f->ubwc_flag[0] == 0 && r.ubwc_fast_clears == 0);

    free(f);
    printf("PASS test_g4_guards\n");
}

/* ---------- Check 1b: UBWC flag pitch must cover one logical block row ---------- */
static void test_ubwc_flag_pitch_guard(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;
    Fixture *f = make_pass1_fixture();

    /* A 2048-pixel RGBA8 row has 128 16-pixel UBWC blocks. The register's
     * minimum nonzero pitch is 64B, which aliases block rows and must fail. */
    f->reg[0x8823] = 128;  /* 8192B TILE6_3 pitch */
    f->reg[0x8824] = 128;  /* 8192B array pitch (one 16-pixel row) */
    f->reg[0x8905] = 1u | (8u << 11); /* flag_pitch=64B */
    CHECK(adreno_raster_draw_caps(&g4_ops, f, &limits, ADRENO_RASTER_CAP_G4_ALL, &r) ==
          ADRENO_RASTER_UNSUPPORTED_STATE);
    CHECK(r.fault_register == 0x8905);

    /* 128B is the minimum legal pitch and must remain accepted. Keep the
     * draw in row 0 so the 8 KiB color span does not overlap the flag VA. */
    f->reg[0x8905] = 2u | (8u << 11); /* flag_pitch=128B */
    memset(f->ubwc_flag, 0, sizeof(f->ubwc_flag));
    float y0 = -1.0f, y1 = -0.875f;
    for (unsigned i = 0; i < 4; i++) {
        f->vertices[i * 16 + 4] = f32_bits(i & 1 ? y1 : y0);
    }
    CHECK(adreno_raster_draw_caps(&g4_ops, f, &limits, ADRENO_RASTER_CAP_G4_ALL, &r) ==
          ADRENO_RASTER_COMPLETE);

    free(f);
    printf("PASS test_ubwc_flag_pitch_guard\n");
}

/* ---------- Check 2 & 3: Render-to-UBWC + Sample-UBWC Round-Trip ---------- */
static void test_ubwc_render_and_sample_roundtrip(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;
    Fixture *f = make_pass1_fixture();

    /* Poison backing RAM with 0xaa; fast-clear all blocks to 0xff except:
     *   block (1,0) [x=16..31, y=0..3] = 0xfe (solid-one, partially drawn)
     *   block (3,3) [x=48..63, y=12..15] = 0xfe (solid-one, untouched) */
    memset(f->ubwc_data, 0xaa, sizeof(f->ubwc_data));
    memset(f->ubwc_flag, 0xff, sizeof(f->ubwc_flag));
    f->ubwc_flag[0 * 64 + 1] = 0xfe;
    f->ubwc_flag[3 * 64 + 3] = 0xfe;

    CHECK(adreno_raster_draw_caps(&g4_ops, f, &limits, ADRENO_RASTER_CAP_G4_ALL, &r) ==
          ADRENO_RASTER_COMPLETE);
    /* Drawn quad x=[2..20), y=[1..3) = 18 * 2 = 36 fragments across 2 blocks */
    CHECK(r.fragments_completed == 36);
    CHECK(r.ubwc_fast_clears == 2);
    CHECK(r.ubwc_blocks_written == 36);

    /* Touched blocks transitioned to 0x00; untouched blocks preserved */
    CHECK(f->ubwc_flag[0 * 64 + 0] == 0x00);
    CHECK(f->ubwc_flag[0 * 64 + 1] == 0x00);
    CHECK(f->ubwc_flag[0 * 64 + 2] == 0xff);
    CHECK(f->ubwc_flag[3 * 64 + 3] == 0xfe);

    /* Verify exact Mesa 25.1.9 TILE6_3 storage. The UBWC pixel index for
     * local (4,1) is 18, and logical block (1,0) is XOR-swizzled to physical
     * block 7 (byte 1792), not row-major block 1 (byte 256). */
    CHECK(f->ubwc_data[0] == 0 && f->ubwc_data[1] == 0 &&
          f->ubwc_data[2] == 0 && f->ubwc_data[3] == 0);
    const uint8_t *p41 = f->ubwc_data + 18 * 4;
    CHECK(p41[0] == 240 && p41[1] == 32 && p41[2] == 16 && p41[3] == 255);

    /* block (1,0) = physical block 7, bytes [1792..2047]:
     *   (18,1) drawn -> local (2,1) -> pixel index 6 -> offset 1792 + 24
     *   (31,3) untouched in 0xfe block -> local (15,3) -> pixel index 63 */
    const uint8_t *p181 = f->ubwc_data + 7 * 256 + 6 * 4;
    CHECK(p181[0] == 240 && p181[1] == 32 && p181[2] == 16 && p181[3] == 255);
    const uint8_t *p313 = f->ubwc_data + 7 * 256 + 63 * 4;
    CHECK(p313[0] == 255 && p313[1] == 255 && p313[2] == 255 && p313[3] == 255);

    /* block (2,0) = physical block 10, byte 2560: untouched backing stays 0xaa. */
    CHECK(f->ubwc_data[10 * 256] == 0xaa);

    /* ----- Pass 2: Sample UBWC TILE6_3 texture into linear 4x4 RGBA8 RT ----- */
    write_tex_const_ubwc(f, 0, 0x30, 64, 16, 256,
                         UBWC_DATA_VA, UBWC_FLAG_VA, 64);
    write_tex_samp_nearest(f, 0);

    /* Switch RT0 to linear OUT_COLOR_VA. Leave pass 1's flag address and
     * pitch in place: only the texture descriptor uses UBWC in pass 2. */
    f->reg[0x8801] = 0;
    f->reg[0x8822] = 0x30;
    f->reg[0x8823] = 1;
    f->reg[0x8824] = 8;
    set_va(f, 0x8825, OUT_COLOR_VA);
    f->reg[0x80b1] = f->reg[0x80d1] = f->reg[0x80f1] = 0x00030003;
    const float vp2[6] = { 2.0f, 2.0f, 2.0f, 2.0f, 0.0f, 1.0f };
    for (unsigned i = 0; i < 6; i++) { f->reg[0x8010 + i] = f32_bits(vp2[i]); }

    /* Enable 1 varying (UV in r1.xy -> loc 0, pos in r0.xyzw -> loc 2) + FS tex */
    f->reg[0x8005] = 1;
    f->reg[0x8809] = 0x401;
    f->reg[0x9301] = 0xff0206;
    f->reg[0x9304] = 0xff01ff02;
    f->reg[0x9b01] = 6;
    f->reg[0xa000] = 0x0201;
    f->reg[0xa013] = 24;
    f->reg[0xa092] = 0xc6700200;
    f->reg[0xa093] = 1;
    f->reg[0xa0d1] = (4u << 4) | 3u;
    f->reg[0xa800] = 0x100200;
    f->reg[0xa802] = 2;
    f->reg[0xa803] = (0x0f00u << 16) | 0x0304u;
    f->reg[0xa813] = (2u << 8) | 0u;
    f->reg[0xa980] = 0x81100400;
    f->reg[0xa98e] = 8; /* export r2.xyzw */
    f->reg[0xa9a7] = 1;
    f->reg[0xab04] = 0x100u | (1u << 9) | (1u << 17);
    f->reg[0xb980] = 1;
    f->reg[0xb984] = 0xfcfcfc00;
    set_va(f, 0xa9e4, TEX_CONST_VA);
    set_va(f, 0xa9e0, TEX_SAMP_VA);

    /* Four single-pixel samples via a 4x4 full-screen quad with UVs [0..1]x[0..1]:
     *   (0,0) -> uv=(0.125, 0.125) -> texel (8, 2)   in drawn block (0,0) -> RED!
     *   (2,0) -> uv=(0.625, 0.125) -> texel (40, 2)  in untouched 0xff block (2,0) -> ZERO!
     *   (1,0) -> uv=(0.375, 0.125) -> texel (24, 2)  in materialized 0xfe block (1,0), outside red -> WHITE!
     *   (3,3) -> uv=(0.875, 0.875) -> texel (56, 14) in untouched 0xfe block (3,3) -> WHITE! */
    const float q2[4][6] = {
        { -1.0f, -1.0f, 0.0f, 1.0f, 0.0f, 0.0f },
        {  1.0f, -1.0f, 0.0f, 1.0f, 1.0f, 0.0f },
        { -1.0f,  1.0f, 0.0f, 1.0f, 0.0f, 1.0f },
        {  1.0f,  1.0f, 0.0f, 1.0f, 1.0f, 1.0f },
    };
    for (unsigned i = 0; i < 4; i++) {
        for (unsigned k = 0; k < 6; k++) {
            u32_le(f->vertices + i * 24 + k * 4, f32_bits(q2[i][k]));
        }
    }
    const uint64_t bary_uv =
        (UINT64_C(2) << 61) | (UINT64_C(57) << 53) | (UINT64_C(1) << 52) |
        (UINT64_C(1) << 47) | (UINT64_C(1) << 43) | (UINT64_C(1) << 40) |
        (UINT64_C(4) << 32) | (UINT64_C(0) << 16) | 0x2000u;
    const uint64_t fs2[] = {
        bary_uv,
        enc_cat5(ADRENO_IR3_TEX_SAM, 1 /* F32 */, 0xf, 8, 0, 0, 4, 0, true),
        END,
    };
    pack_words(f->fs, fs2, 3);
    memset(f->out_color, 0x55, sizeof(f->out_color));

    CHECK(adreno_raster_draw_caps(&g4_ops, f, &limits, ADRENO_RASTER_CAP_G4_ALL, &r) ==
          ADRENO_RASTER_COMPLETE);
    CHECK(r.fragments_completed == 16);
    CHECK(r.ubwc_blocks_read == 16);
    CHECK(r.ubwc_blocks_written == 0);
    CHECK(r.ubwc_fast_clears == 14); /* 16 - 2 pixels in materialized blocks (0,0) & (1,0) */

    const uint8_t *o00 = f->out_color + 0 * 64 + 0 * 4;
    const uint8_t *o10 = f->out_color + 0 * 64 + 1 * 4;
    const uint8_t *o20 = f->out_color + 0 * 64 + 2 * 4;
    const uint8_t *o33 = f->out_color + 3 * 64 + 3 * 4;
    CHECK(o00[0] == 240 && o00[1] == 32 && o00[2] == 16 && o00[3] == 255);
    CHECK(o10[0] == 255 && o10[1] == 255 && o10[2] == 255 && o10[3] == 255);
    CHECK(o20[0] == 0   && o20[1] == 0   && o20[2] == 0   && o20[3] == 0);
    CHECK(o33[0] == 255 && o33[1] == 255 && o33[2] == 255 && o33[3] == 255);

    /* Texture UBWC validation uses the same row-capacity rule: 2048 RGBA8
     * pixels need 128 flag bytes per block row. */
    write_tex_const_ubwc(f, 0, 0x30, 2048, 16, 8192,
                         UBWC_DATA_VA, UBWC_FLAG_VA, 64);
    CHECK(adreno_raster_draw_caps(&g4_ops, f, &limits, ADRENO_RASTER_CAP_G4_ALL, &r) ==
          ADRENO_RASTER_IR3_FAULT);
    CHECK(r.ir3_status == ADRENO_IR3_UNSUPPORTED);
    write_tex_const_ubwc(f, 0, 0x30, 2048, 16, 8192,
                         UBWC_DATA_VA, UBWC_FLAG_VA, 128);
    CHECK(adreno_raster_draw_caps(&g4_ops, f, &limits, ADRENO_RASTER_CAP_G4_ALL, &r) ==
          ADRENO_RASTER_COMPLETE);

    /* Unknown compressed UBWC flag byte (0x05) rejected on texture read */
    write_tex_const_ubwc(f, 0, 0x30, 64, 16, 256,
                         UBWC_DATA_VA, UBWC_FLAG_VA, 64);
    f->ubwc_flag[0 * 64 + 2] = 0x05;
    CHECK(adreno_raster_draw_caps(&g4_ops, f, &limits, ADRENO_RASTER_CAP_G4_ALL, &r) ==
          ADRENO_RASTER_IR3_FAULT);
    CHECK(r.ir3_status == ADRENO_IR3_UNSUPPORTED);

    free(f);
    printf("PASS test_ubwc_render_and_sample_roundtrip\n");
}

/* ---------- Check 4: RGBA32F TILE6_3 + UBWC 0xfe Fast-Clear -> 1.0f ---------- */
static void test_ubwc_rgba32f_fast_clear(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;
    Fixture *f = make_pass1_fixture();

    /* 16x16 RGBA32F TILE6_3 macrotile (cpp=16, pitch=256B, array_pitch=4096B) */
    f->reg[0x8822] = 0x382; /* RGBA32F (0x82) | TILE6_3 (3 << 8) */
    f->reg[0xa996] = 0x82;
    const float vp[6] = { 8.0f, 8.0f, 8.0f, 8.0f, 0.0f, 1.0f };
    for (unsigned i = 0; i < 6; i++) { f->reg[0x8010 + i] = f32_bits(vp[i]); }
    /* Single pixel quad covering (1, 1) inside block (0,0) [4x4 pixels] */
    float x0 = (1.0f - 8.0f) / 8.0f, x1 = (2.0f - 8.0f) / 8.0f;
    float y0 = (1.0f - 8.0f) / 8.0f, y1 = (2.0f - 8.0f) / 8.0f;
    const float vtx[4][4] = {
        { x0, y0, 0.0f, 1.0f }, { x1, y0, 0.0f, 1.0f },
        { x0, y1, 0.0f, 1.0f }, { x1, y1, 0.0f, 1.0f },
    };
    for (unsigned i = 0; i < 4; i++) {
        for (unsigned k = 0; k < 4; k++) {
            u32_le(f->vertices + i * 16 + k * 4, f32_bits(vtx[i][k]));
        }
    }
    const uint64_t fs[] = {
        mov_f32_imm(0, 0.25f), mov_f32_imm(1, 0.5f),
        mov_f32_imm(2, 0.75f), mov_f32_imm(3, 1.0f),
        END,
    };
    pack_words(f->fs, fs, 5);
    memset(f->ubwc_data, 0xaa, sizeof(f->ubwc_data));
    memset(f->ubwc_flag, 0xfe, sizeof(f->ubwc_flag));

    CHECK(adreno_raster_draw_caps(&g4_ops, f, &limits, ADRENO_RASTER_CAP_G4_ALL, &r) ==
          ADRENO_RASTER_COMPLETE);
    CHECK(r.fragments_completed == 1 && r.ubwc_fast_clears == 1);
    CHECK(f->ubwc_flag[0] == 0x00 && f->ubwc_flag[1] == 0xfe);

    /* (0,0) in block (0,0) materialized from 0xfe -> 1.0f (0x3f800000) x 4 */
    for (unsigned c = 0; c < 4; c++) {
        CHECK(rd_u32(f->ubwc_data + c * 4) == 0x3f800000u);
    }
    /* (1,1) in block (0,0) -> Mesa pixel index 3 -> offset 3*16 = 48. */
    CHECK(rd_u32(f->ubwc_data + 48 + 0) == f32_bits(0.25f));
    CHECK(rd_u32(f->ubwc_data + 48 + 4) == f32_bits(0.5f));
    CHECK(rd_u32(f->ubwc_data + 48 + 8) == f32_bits(0.75f));
    CHECK(rd_u32(f->ubwc_data + 48 + 12) == f32_bits(1.0f));

    /* Logical block (1,0) is physical block 7 for cpp=16. Draw local (1,1)
     * there and require the independently calculated 1792 + 3*16 offset. */
    x0 = (5.0f - 8.0f) / 8.0f; x1 = (6.0f - 8.0f) / 8.0f;
    y0 = (1.0f - 8.0f) / 8.0f; y1 = (2.0f - 8.0f) / 8.0f;
    const float vtx2[4][4] = {
        { x0, y0, 0.0f, 1.0f }, { x1, y0, 0.0f, 1.0f },
        { x0, y1, 0.0f, 1.0f }, { x1, y1, 0.0f, 1.0f },
    };
    for (unsigned i = 0; i < 4; i++) {
        for (unsigned k = 0; k < 4; k++) {
            u32_le(f->vertices + i * 16 + k * 4, f32_bits(vtx2[i][k]));
        }
    }
    CHECK(adreno_raster_draw_caps(&g4_ops, f, &limits, ADRENO_RASTER_CAP_G4_ALL, &r) ==
          ADRENO_RASTER_COMPLETE);
    CHECK(r.fragments_completed == 1 && r.ubwc_fast_clears == 1);
    CHECK(f->ubwc_flag[1] == 0x00);
    CHECK(rd_u32(f->ubwc_data + 7 * 256 + 48 + 0) == f32_bits(0.25f));
    CHECK(rd_u32(f->ubwc_data + 7 * 256 + 48 + 4) == f32_bits(0.5f));
    CHECK(rd_u32(f->ubwc_data + 7 * 256 + 48 + 8) == f32_bits(0.75f));
    CHECK(rd_u32(f->ubwc_data + 7 * 256 + 48 + 12) == f32_bits(1.0f));

    free(f);
    printf("PASS test_ubwc_rgba32f_fast_clear\n");
}

static void test_rg16f_masked_clear(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;
    Fixture *f = make_pass1_fixture();
    const uint64_t fs[] = {
        mov_f32_imm(0, -0.5f), mov_f32_imm(1, 0.25f),
        mov_f32_imm(2, 0.0f), mov_f32_imm(3, 1.0f), END,
    };
    pack_words(f->fs, fs, 5);
    f->reg[0x8822] = 0x345;
    f->reg[0xa996] = 0x45;
    f->reg[0x8820] = 1u << 7; /* R only, retain G from the fast clear. */
    memset(f->ubwc_flag, 0xfe, sizeof(f->ubwc_flag));
    CHECK(adreno_raster_draw_caps(&g4_ops, f, &limits, ADRENO_RASTER_CAP_G4_ALL, &r) ==
          ADRENO_RASTER_UNSUPPORTED_STATE);
    CHECK(adreno_raster_draw_caps(&g4_ops, f, &limits, ADRENO_RASTER_CAP_G6_ALL, &r) ==
          ADRENO_RASTER_COMPLETE);
    CHECK(r.fragments_completed == 36 && r.ubwc_fast_clears == 2);
    CHECK(rd_u32(f->ubwc_data + 18 * 4) == 0x3c00b800u);
    CHECK(rd_u32(f->ubwc_data + 7 * 256 + 6 * 4) == 0x3c00b800u);
    CHECK(rd_u32(f->ubwc_data) == 0x3c003c00u && f->ubwc_flag[2] == 0xfe);

    /* RG16UI: integers as they are, the clear value is 1, and no blending. */
    f->reg[0x8822] = 0x346;
    f->reg[0xa996] = 0x46;
    memset(f->ubwc_flag, 0xfe, sizeof(f->ubwc_flag));
    CHECK(adreno_raster_draw_caps(&g4_ops, f, &limits, ADRENO_RASTER_CAP_G6_ALL, &r) ==
          ADRENO_RASTER_UNSUPPORTED_STATE);
    CHECK(r.fault_register == 0xa996);
    f->reg[0xa996] = 0x246;
    f->reg[0xa98e] |= 0x100; /* hr0.x holds the low half of -0.5f: zero */
    CHECK(adreno_raster_draw_caps(&g4_ops, f, &limits, ADRENO_RASTER_CAP_G6_ALL, &r) ==
          ADRENO_RASTER_COMPLETE);
    CHECK(rd_u32(f->ubwc_data + 18 * 4) == 0x00010000u);
    f->reg[0xa98e] &= ~0x100u;
    CHECK(adreno_raster_draw_caps(&g4_ops, f, &limits, ADRENO_RASTER_CAP_G6_ALL, &r) ==
          ADRENO_RASTER_COMPLETE);
    CHECK(rd_u32(f->ubwc_data + 18 * 4) == 0x0001ffffu);
    CHECK(rd_u32(f->ubwc_data) == 0x00010001u && f->ubwc_flag[2] == 0xfe);
    free(f);
}

int main(void)
{
    test_rg16f_masked_clear();
    test_g4_guards();
    test_ubwc_flag_pitch_guard();
    test_ubwc_render_and_sample_roundtrip();
    test_ubwc_rgba32f_fast_clear();
    printf("ALL Adreno 650 3D Slice G4 standalone checks PASSED\n");
    return 0;
}
