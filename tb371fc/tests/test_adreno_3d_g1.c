/* SPDX-License-Identifier: MIT */
/*
 * Standalone unit & integration test for Adreno A650 3D Pipeline Slice G1:
 *   1. IR3 cat4 SFU (rcp/rsq/log2/exp2/sin/cos/sqrt + hrsq/hlog2/hexp2 + sat/abs/neg/rpt)
 *   2. IR3 cat4 SFU inside VS/FS raster draw
 *   3. GRAS_SU_CNTL (0x8090) face culling (CULL_FRONT / CULL_BACK / FRONT_CW)
 *   4. DI_PT_TRISTRIP / DI_PT_TRIFAN + PC_PRIMITIVE_CNTL_0 primitive restart
 *   5. DI_SRC_SEL_DMA indexed draws (u8 / u16 / u32 + FIRST_INDX + base vertex)
 *   6. Multi-instance draws + VFD_DECODE.INSTANCED + STEP_RATE + gl_InstanceID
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
#define INST_VA    UINT64_C(0x600024000)
#define INDEX_VA   UINT64_C(0x600028000)
#define COLOR_VA   UINT64_C(0x600040000)

/* Encode Mesa 25.1.9 ir3-cat4.xml instruction word. */
static uint64_t enc_cat4(unsigned op, bool full, bool dst_conv, bool sat,
                         bool src_r, unsigned repeat, unsigned dst,
                         uint16_t src)
{
    return (UINT64_C(4) << 61) |
           ((uint64_t)(op & 0x3fu) << 53) |
           ((uint64_t)(full ? 1u : 0u) << 52) |
           ((uint64_t)(dst_conv ? 1u : 0u) << 46) |
           ((uint64_t)(src_r ? 1u : 0u) << 43) |
           ((uint64_t)(sat ? 1u : 0u) << 42) |
           ((uint64_t)(repeat & 3u) << 40) |
           ((uint64_t)(dst & 0xffu) << 32) |
           (uint64_t)src;
}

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

static bool nearf(float a, float b, float tol)
{
    return fabsf(a - b) <= tol;
}

static void u32_le(uint8_t *p, uint32_t v)
{
    p[0] = v & 0xff;
    p[1] = (v >> 8) & 0xff;
    p[2] = (v >> 16) & 0xff;
    p[3] = (v >> 24) & 0xff;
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

/* ---------- Check 1: IR3 cat4 SFU standalone ---------- */
static void test_cat4_sfu(void)
{
    AdrenoIR3State s;
    uint32_t v;

    /* Exact captured rcp encoding from test_adreno_ir3.c */
    const uint64_t captured_rcp = UINT64_C(0x8010000a00000003);
    CHECK(captured_rcp == enc_cat4(0, true, false, false, false, 0, 10, 3));

    /* Default-off must still reject cat4 */
    adreno_ir3_init(&s, NULL, 0, false);
    s.r[3] = f32_bits(4.0f);
    CHECK(adreno_ir3_step(&s, captured_rcp, 2) == ADRENO_IR3_UNSUPPORTED);
    CHECK(s.r[10] == 0);

    /* Opt-in cat4 enabled: rcp, rsq, log2, exp2, sin, cos, sqrt */
    adreno_ir3_init(&s, NULL, 0, false);
    adreno_ir3_set_cat4_sfu(&s, true);
    s.r[3] = f32_bits(4.0f);
    CHECK(adreno_ir3_step(&s, captured_rcp, 16) == ADRENO_IR3_RUNNING);
    CHECK(s.r[10] == f32_bits(0.25f));

    /* rsq(4.0) = 0.5 */
    CHECK(adreno_ir3_step(&s, enc_cat4(1, true, false, false, false, 0, 11, 3), 16)
          == ADRENO_IR3_RUNNING);
    CHECK(s.r[11] == f32_bits(0.5f));

    /* log2(8.0) = 3.0 */
    s.r[4] = f32_bits(8.0f);
    CHECK(adreno_ir3_step(&s, enc_cat4(2, true, false, false, false, 0, 12, 4), 16)
          == ADRENO_IR3_RUNNING);
    CHECK(s.r[12] == f32_bits(3.0f));

    /* exp2(3.0) = 8.0 */
    CHECK(adreno_ir3_step(&s, enc_cat4(3, true, false, false, false, 0, 13, 12), 16)
          == ADRENO_IR3_RUNNING);
    CHECK(s.r[13] == f32_bits(8.0f));

    /* sin(0.7) and cos(0.7): sin^2 + cos^2 == 1 */
    s.r[5] = f32_bits(0.7f);
    CHECK(adreno_ir3_step(&s, enc_cat4(4, true, false, false, false, 0, 14, 5), 16)
          == ADRENO_IR3_RUNNING);
    CHECK(adreno_ir3_step(&s, enc_cat4(5, true, false, false, false, 0, 15, 5), 16)
          == ADRENO_IR3_RUNNING);
    float sv = bits_f32(s.r[14]), cv = bits_f32(s.r[15]);
    CHECK(nearf(sv, sinf(0.7f), 1e-6f));
    CHECK(nearf(cv, cosf(0.7f), 1e-6f));
    CHECK(nearf(sv * sv + cv * cv, 1.0f, 1e-6f));

    /* sqrt(9.0) = 3.0 */
    s.r[6] = f32_bits(9.0f);
    CHECK(adreno_ir3_step(&s, enc_cat4(6, true, false, false, false, 0, 16, 6), 16)
          == ADRENO_IR3_RUNNING);
    CHECK(s.r[16] == f32_bits(3.0f));

    /* (sat) clamp + (abs) modifier (bits 15:14 = 2) + (neg) (bits 15:14 = 1) */
    s.r[7] = f32_bits(-0.5f);
    /* sat rcp(abs(-0.5)) = sat(2.0) = 1.0 */
    CHECK(adreno_ir3_step(&s, enc_cat4(0, true, false, true, false, 0, 17, (uint16_t)(7u | (2u << 14))), 16)
          == ADRENO_IR3_RUNNING);
    CHECK(s.r[17] == f32_bits(1.0f));
    /* sat rcp(-0.5) = sat(-2.0) = 0.0 */
    CHECK(adreno_ir3_step(&s, enc_cat4(0, true, false, true, false, 0, 18, 7), 16)
          == ADRENO_IR3_RUNNING);
    CHECK(s.r[18] == f32_bits(0.0f));

    /* (rpt2) sqrt r20..r22, (r)r24..r26 */
    s.r[24] = f32_bits(1.0f);
    s.r[25] = f32_bits(4.0f);
    s.r[26] = f32_bits(16.0f);
    CHECK(adreno_ir3_step(&s, enc_cat4(6, true, false, false, true, 2, 20, 24), 16)
          == ADRENO_IR3_RUNNING);
    CHECK(s.r[20] == f32_bits(1.0f) && s.r[21] == f32_bits(2.0f) &&
          s.r[22] == f32_bits(4.0f));

    /* Half-precision hrsq (op 9), hlog2 (op 10), hexp2 (op 11) + DST_CONV to f32 */
    adreno_ir3_init(&s, NULL, 0, false);
    adreno_ir3_set_cat4_sfu(&s, true);
    /* FP16: 4.0 = 0x4400, 8.0 = 0x4800, 3.0 = 0x4200, 0.5 = 0x3800 */
    CHECK(adreno_ir3_reg_write(&s, 0, true, 0x4400));
    CHECK(adreno_ir3_reg_write(&s, 1, true, 0x4800));
    CHECK(adreno_ir3_step(&s, enc_cat4(9, false, false, false, false, 0, 2, 0), 8)
          == ADRENO_IR3_RUNNING);
    CHECK(adreno_ir3_reg_read(&s, 2, true, &v) && v == 0x3800); /* 0.5 in fp16 */
    CHECK(adreno_ir3_step(&s, enc_cat4(10, false, true, false, false, 0, 3, 1), 8)
          == ADRENO_IR3_RUNNING);
    CHECK(s.r[3] == f32_bits(3.0f)); /* hlog2(8.0) widened to f32 */
    CHECK(adreno_ir3_reg_write(&s, 4, true, 0x4200));
    CHECK(adreno_ir3_step(&s, enc_cat4(11, false, false, false, false, 0, 5, 4), 8)
          == ADRENO_IR3_RUNNING);
    CHECK(adreno_ir3_reg_read(&s, 5, true, &v) && v == 0x4800); /* hexp2(3.0)=8.0 */

    /* Domain faults are atomic */
    adreno_ir3_init(&s, NULL, 0, false);
    adreno_ir3_set_cat4_sfu(&s, true);
    s.r[0] = f32_bits(0.0f);
    s.r[1] = f32_bits(-1.0f);
    s.r[9] = 0xdeadbeefu;
    CHECK(adreno_ir3_step(&s, enc_cat4(0, true, false, false, false, 0, 9, 0), 4)
          == ADRENO_IR3_NUMERIC_RANGE);
    CHECK(s.r[9] == 0xdeadbeefu && s.pc == 0);
    adreno_ir3_init(&s, NULL, 0, false);
    adreno_ir3_set_cat4_sfu(&s, true);
    s.r[1] = f32_bits(-4.0f);
    CHECK(adreno_ir3_step(&s, enc_cat4(6, true, false, false, false, 0, 9, 1), 4)
          == ADRENO_IR3_NUMERIC_RANGE);
    /* hrsq with FULL=1 rejected */
    adreno_ir3_init(&s, NULL, 0, false);
    adreno_ir3_set_cat4_sfu(&s, true);
    s.r[0] = f32_bits(4.0f);
    CHECK(adreno_ir3_step(&s, enc_cat4(9, true, false, false, false, 0, 2, 0), 4)
          == ADRENO_IR3_BAD_ENCODING);
    printf("PASS cat4-sfu-full-and-half\n");
}

/* ---------- Shared Fixture for Raster G1 Tests ---------- */
typedef struct Region {
    uint64_t base;
    uint8_t *data;
    size_t size;
    bool readable, writable;
} Region;

typedef struct Fixture {
    uint32_t reg[0xbc00];
    uint8_t vs[128], fs[128], vertices[1024], inst_buf[256], indices[256], colors[512];
    Region region[6];
    unsigned writes;
} Fixture;

static bool read_reg_cb(void *opaque, uint32_t reg, uint32_t *val)
{
    Fixture *f = opaque;
    if (reg >= 0xbc00) {
        return false;
    }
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
            if (!r->readable) {
                return false;
            }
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
            if (!r->writable) {
                return false;
            }
            memcpy(r->data + (va - r->base), data, bytes);
            *completed = bytes;
            f->writes++;
            return true;
        }
    }
    return false;
}

static const AdrenoSPOps g1_ops = {
    .read_reg = read_reg_cb,
    .read_gpu = read_gpu_cb,
    .write_gpu = write_gpu_cb,
};

static void set_va(Fixture *f, uint32_t reg, uint64_t va)
{
    f->reg[reg] = (uint32_t)va;
    f->reg[reg + 1] = (uint32_t)(va >> 32);
}

static Fixture *make_fixture(void)
{
    Fixture *f = calloc(1, sizeof(*f));
    CHECK(f);
    memset(f->colors, 0x00, sizeof(f->colors));
    f->region[0] = (Region){ VS_VA,     f->vs,       sizeof(f->vs),       true,  false };
    f->region[1] = (Region){ FS_VA,     f->fs,       sizeof(f->fs),       true,  false };
    f->region[2] = (Region){ VERTEX_VA, f->vertices, sizeof(f->vertices), true,  false };
    f->region[3] = (Region){ INST_VA,   f->inst_buf, sizeof(f->inst_buf), true,  false };
    f->region[4] = (Region){ INDEX_VA,  f->indices,  sizeof(f->indices),  true,  false };
    f->region[5] = (Region){ COLOR_VA,  f->colors,   sizeof(f->colors),   false, true  };

    const uint32_t regs[][2] = {
        { 0x8000, 0x80 }, { 0x80a1, 0xc00000 }, { 0x8800, 0xc00000 },
        { 0x80a3, 4 }, { 0x8803, 4 }, { 0xb301, 4 },
        { 0x880c, 1 }, { 0x880d, 15 }, { 0x8820, 0x7e0 },
        { 0x8822, 0x30 }, { 0x8823, 1 }, { 0x8824, 8 }, /* pitch=64B (16px), array=512B (8 rows) */
        { 0x8865, 0xffff0000 },
        { 0x9101, 0xffff00 }, { 0x9311, 0xffff00 },
        { 0x9104, 0xffff }, { 0x9314, 0xffff }, { 0x9108, 3 },
        { 0x9301, 0xff0004 }, { 0x9304, 0xff00ff00 }, { 0x9306, 1 },
        { 0x9981, 3 }, { 0x9b01, 4 },
        { 0x9e0b, 0x4084 }, { 0x9e0c, 1 }, { 0x9e0d, 3 },
        { 0xa000, 0x101 }, { 0xa001, 0xfcfcfcfc }, { 0xa009, 3 },
        { 0xa012, 1024 }, { 0xa013, 16 }, { 0xa090, 0xc8200000 },
        { 0xa091, 1 }, { 0xa0d0, 15 },
        { 0xa800, 0x100200 }, { 0xa802, 1 }, { 0xa803, 0xf04 },
        { 0xa823, 0x100 }, { 0xa824, 1 },
        { 0xa980, 0x81000400 }, { 0xa989, 0x100 }, { 0xa98b, 15 },
        { 0xa98c, 0xfcfcfc00 }, { 0xa98d, 1 }, { 0xa98e, 4 }, /* FS exports r1.xyzw */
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
    /* Viewport maps [-1, 1] x [-1, 1] -> [0, 8] x [0, 8] */
    const float vp[6] = { 4.0f, 4.0f, 4.0f, 4.0f, 0.0f, 1.0f };
    for (unsigned i = 0; i < 6; i++) {
        f->reg[0x8010 + i] = f32_bits(vp[i]);
    }

    /* Default pass-through VS: r1.xyzw = r0.xyzw */
    const uint64_t vs[] = {
        UINT64_C(0x20044b0400000000), /* (rpt3)mov.f32f32 r1.x, (r)r0.x */
        END,
    };
    /* Default solid green FS: r1.xyzw = (0.0, 1.0, 0.0, 1.0) */
    const uint64_t fs[] = {
        UINT64_C(0x2044400400000000), /* mov.f32f32 r1.x, 0.0 */
        UINT64_C(0x204440053f800000), /* mov.f32f32 r1.y, 1.0 */
        UINT64_C(0x2044400600000000), /* mov.f32f32 r1.z, 0.0 */
        UINT64_C(0x204440073f800000), /* mov.f32f32 r1.w, 1.0 */
        END,
    };
    pack_words(f->vs, vs, 2);
    pack_words(f->fs, fs, 5);
    return f;
}

static void put_vtx(Fixture *f, unsigned idx, float x, float y, float z, float w)
{
    uint8_t *p = f->vertices + idx * 16;
    u32_le(p + 0, f32_bits(x));
    u32_le(p + 4, f32_bits(y));
    u32_le(p + 8, f32_bits(z));
    u32_le(p + 12, f32_bits(w));
}

static const uint8_t *px(const Fixture *f, unsigned x, unsigned y)
{
    return f->colors + y * 64 + x * 4;
}

/* ---------- Check 2: cat4 SFU inside FS ---------- */
static void test_raster_cat4_sfu(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;
    Fixture *f = make_fixture();
    /* CCW quad half covering pixels (2..3, 2..3) = 2x2 triangle */
    put_vtx(f, 0, -0.5f, -0.5f, 0.0f, 1.0f);
    put_vtx(f, 1,  0.5f, -0.5f, 0.0f, 1.0f);
    put_vtx(f, 2, -0.5f,  0.5f, 0.0f, 1.0f);

    /* FS computes r1.x = rcp(2.0)=0.5, r1.y = sqrt(0.0625)=0.25, r1.z = cos(0)=1.0, r1.w = 1.0 */
    const uint64_t fs_sfu[] = {
        UINT64_C(0x2044400040000000), /* mov.f32 r0.x, 2.0 */
        UINT64_C(0x204440013d800000), /* mov.f32 r0.y, 0.0625 */
        UINT64_C(0x2044400200000000), /* mov.f32 r0.z, 0.0 */
        enc_cat4(0, true, false, false, false, 0, 4, 0), /* rcp r1.x, r0.x -> 0.5 */
        enc_cat4(6, true, false, false, false, 0, 5, 1), /* sqrt r1.y, r0.y -> 0.25 */
        enc_cat4(5, true, false, false, false, 0, 6, 2), /* cos r1.z, r0.z -> 1.0 */
        UINT64_C(0x204440073f800000), /* mov.f32 r1.w, 1.0 */
        END,
    };
    pack_words(f->fs, fs_sfu, 8);

    /* Default caps=0 must reject cat4 inside FS */
    CHECK(adreno_raster_draw(&g1_ops, f, &limits, &r) == ADRENO_RASTER_IR3_FAULT);
    CHECK(r.ir3_status == ADRENO_IR3_UNSUPPORTED && f->writes == 0);

    /* Opt-in G1 executes cat4 SFU cleanly */
    CHECK(adreno_raster_draw_caps(&g1_ops, f, &limits, ADRENO_RASTER_CAP_CAT4_SFU, &r)
          == ADRENO_RASTER_COMPLETE);
    CHECK(r.fragments_completed > 0);
    /* Pixel (2, 2) is strictly inside triangle: R=128 (0.5), G=64 (0.25), B=255 (1.0), A=255 */
    const uint8_t *p = px(f, 2, 2);
    CHECK(p[0] == 128 && p[1] == 64 && p[2] == 255 && p[3] == 255);
    free(f);
    printf("PASS cat4-sfu-inside-fs-raster\n");
}

/* ---------- Check 3: GRAS_SU_CNTL Face Culling ---------- */
static void test_face_culling(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;

    /* Default caps=0 rejects GRAS_SU_CNTL CULL_BACK */
    Fixture *f = make_fixture();
    put_vtx(f, 0, -0.5f, -0.5f, 0, 1);
    put_vtx(f, 1,  0.5f, -0.5f, 0, 1);
    put_vtx(f, 2, -0.5f,  0.5f, 0, 1);
    f->reg[0x8090] = 0x2; /* CULL_BACK */
    CHECK(adreno_raster_draw(&g1_ops, f, &limits, &r) == ADRENO_RASTER_UNSUPPORTED_STATE);
    CHECK(r.fault_register == 0x8090);
    free(f);

    /* Two triangles: tri0 = CCW (area > 0), tri1 = CW (area < 0), 6 px each */
    const struct { uint32_t su_cntl; uint64_t exp_culled; uint64_t exp_frags; } cases[] = {
        { 0x0, 0, 12 }, /* no cull -> both drawn */
        { 0x2, 1,  6 }, /* CULL_BACK, FRONT_CW=0 -> CCW passes, CW culled */
        { 0x1, 1,  6 }, /* CULL_FRONT, FRONT_CW=0 -> CCW culled, CW passes */
        { 0x6, 1,  6 }, /* CULL_BACK | FRONT_CW -> CW passes, CCW culled */
        { 0x5, 1,  6 }, /* CULL_FRONT | FRONT_CW -> CW culled, CCW passes */
        { 0x3, 2,  0 }, /* CULL_FRONT | CULL_BACK -> both culled */
    };
    for (size_t i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
        f = make_fixture();
        f->reg[0x9e0d] = 6;
        f->reg[0x8090] = cases[i].su_cntl;
        /* tri0 (CCW): (2,2)->(6,2)->(2,6) = 8 pixels */
        put_vtx(f, 0, -0.5f, -0.5f, 0, 1);
        put_vtx(f, 1,  0.5f, -0.5f, 0, 1);
        put_vtx(f, 2, -0.5f,  0.5f, 0, 1);
        /* tri1 (CW): (2,2)->(2,6)->(6,2) = 8 pixels */
        put_vtx(f, 3, -0.5f, -0.5f, 0, 1);
        put_vtx(f, 4, -0.5f,  0.5f, 0, 1);
        put_vtx(f, 5,  0.5f, -0.5f, 0, 1);
        CHECK(adreno_raster_draw_caps(&g1_ops, f, &limits, ADRENO_RASTER_CAP_FACE_CULL, &r)
              == ADRENO_RASTER_COMPLETE);
        CHECK(r.triangles_completed == 2);
        CHECK(r.triangles_culled == cases[i].exp_culled);
        CHECK(r.fragments_completed == cases[i].exp_frags);
        free(f);
    }
    printf("PASS gras-su-cntl-face-culling\n");
}

/* ---------- Check 4: TRISTRIP, TRIFAN, and Primitive Restart ---------- */
static void test_primitives_and_restart(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;

    /* 4x4 square [2..6) x [2..6) as 4-vertex CCW TRISTRIP with CULL_BACK enabled */
    Fixture *f = make_fixture();
    f->reg[0x9e0b] = 0x4086; /* DI_PT_TRISTRIP (6) | DI_SRC_SEL_AUTO_INDEX (2<<6) */
    f->reg[0x9e0d] = 4;
    f->reg[0x8090] = 0x2; /* CULL_BACK (verifies odd triangle winding flip!) */
    put_vtx(f, 0, -0.5f, -0.5f, 0, 1); /* (2, 2) */
    put_vtx(f, 1,  0.5f, -0.5f, 0, 1); /* (6, 2) */
    put_vtx(f, 2, -0.5f,  0.5f, 0, 1); /* (2, 6) */
    put_vtx(f, 3,  0.5f,  0.5f, 0, 1); /* (6, 6) */
    CHECK(adreno_raster_draw_caps(&g1_ops, f, &limits, ADRENO_RASTER_CAP_G1_ALL, &r)
          == ADRENO_RASTER_COMPLETE);
    CHECK(r.triangles_completed == 2 && r.triangles_culled == 0 &&
          r.fragments_completed == 16);
    for (unsigned y = 2; y < 6; y++) {
        for (unsigned x = 2; x < 6; x++) {
            CHECK(px(f, x, y)[1] == 255);
        }
    }
    free(f);

    /* Same 4x4 square as 4-vertex CCW TRIFAN. D3D ordering must reverse
     * winding, so CULL_BACK and FRONT_CW distinguish the two paths. */
    const struct {
        unsigned d3d;
        uint32_t su_cntl;
        uint64_t exp_culled;
        uint64_t exp_frags;
    } fan_cases[] = {
        { 0, 0x0, 0, 16 }, /* OpenGL, no cull */
        { 1, 0x0, 0, 16 }, /* D3D, no cull */
        { 0, 0x2, 0, 16 }, /* OpenGL CCW passes CULL_BACK */
        { 1, 0x2, 2,  0 }, /* D3D CW is culled by CULL_BACK */
        { 0, 0x6, 2,  0 }, /* OpenGL CCW is culled when FRONT_CW=1 */
        { 1, 0x6, 0, 16 }, /* D3D CW passes CULL_BACK when FRONT_CW=1 */
    };
    for (size_t i = 0; i < sizeof(fan_cases) / sizeof(fan_cases[0]); i++) {
        f = make_fixture();
        f->reg[0x9e0b] = 0x4085; /* DI_PT_TRIFAN (5) | AUTO_INDEX */
        f->reg[0x9e0d] = 4;
        f->reg[0x8090] = fan_cases[i].su_cntl;
        f->reg[0x9b00] = fan_cases[i].d3d ? 4u : 0u;
        put_vtx(f, 0, -0.5f, -0.5f, 0, 1);
        put_vtx(f, 1,  0.5f, -0.5f, 0, 1);
        put_vtx(f, 2,  0.5f,  0.5f, 0, 1);
        put_vtx(f, 3, -0.5f,  0.5f, 0, 1);
        CHECK(adreno_raster_draw_caps(&g1_ops, f, &limits, ADRENO_RASTER_CAP_G1_ALL, &r)
              == ADRENO_RASTER_COMPLETE);
        CHECK(r.triangles_completed == 2 &&
              r.triangles_culled == fan_cases[i].exp_culled &&
              r.fragments_completed == fan_cases[i].exp_frags);
        free(f);
    }

    /* Indexed u16 TRISTRIP with primitive restart (0xffff) drawing two 2x2 squares */
    f = make_fixture();
    f->reg[0x9e0b] = 0x4406; /* DI_PT_TRISTRIP (6) | DI_SRC_SEL_DMA (0) | INDEX4_SIZE_16_BIT (1<<10) */
    f->reg[0x9e0d] = 9; /* 4 + 1 restart + 4 */
    f->reg[0x9b00] = 1; /* PRIMITIVE_RESTART */
    f->reg[0x9803] = 0xffffu;
    set_va(f, 0x9e04, INDEX_VA);
    f->reg[0x9e06] = 0;
    f->reg[0x9e07] = 9;
    /* Strip A: [0..2) x [0..2) = 4 px */
    put_vtx(f, 0, -1.0f, -1.0f, 0, 1);
    put_vtx(f, 1, -0.5f, -1.0f, 0, 1);
    put_vtx(f, 2, -1.0f, -0.5f, 0, 1);
    put_vtx(f, 3, -0.5f, -0.5f, 0, 1);
    /* Strip B: [6..8) x [6..8) = 4 px */
    put_vtx(f, 4,  0.5f,  0.5f, 0, 1);
    put_vtx(f, 5,  1.0f,  0.5f, 0, 1);
    put_vtx(f, 6,  0.5f,  1.0f, 0, 1);
    put_vtx(f, 7,  1.0f,  1.0f, 0, 1);
    const uint16_t idx_arr[9] = { 0, 1, 2, 3, 0xffff, 4, 5, 6, 7 };
    memcpy(f->indices, idx_arr, sizeof(idx_arr));
    CHECK(adreno_raster_draw_caps(&g1_ops, f, &limits, ADRENO_RASTER_CAP_G1_ALL, &r)
          == ADRENO_RASTER_COMPLETE);
    CHECK(r.indices_fetched == 9 && r.vertices_completed == 8 &&
          r.triangles_completed == 4 && r.fragments_completed == 8);
    CHECK(px(f, 0, 0)[1] == 255 && px(f, 7, 7)[1] == 255 && px(f, 4, 4)[1] == 0);
    free(f);
    printf("PASS tristrip-trifan-and-primitive-restart\n");
}

/* ---------- Check 5: Indexed Draws (u8 / u16 / u32) + Bounds ---------- */
static void test_indexed_draws(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;

    for (unsigned sz = 0; sz < 3; sz++) {
        Fixture *f = make_fixture();
        /* DI_PT_TRILIST (4) | DI_SRC_SEL_DMA (0) | INDEX_SIZE = sz */
        f->reg[0x9e0b] = 0x4004u | (sz << 10);
        f->reg[0x9e0d] = 3;
        set_va(f, 0x9e04, INDEX_VA);
        f->reg[0x9e06] = 2; /* FIRST_INDX = 2 */
        f->reg[0x9e07] = 5; /* MAX_INDICES = 5 */
        f->reg[0xa00e] = 1; /* VFD_INDEX_OFFSET (base vertex) = 1 */
        /* Put triangle at vertex indices 2, 4, 3 -> raw indices 1, 3, 2 */
        put_vtx(f, 2, -0.5f, -0.5f, 0, 1);
        put_vtx(f, 4,  0.5f, -0.5f, 0, 1);
        put_vtx(f, 3, -0.5f,  0.5f, 0, 1);
        if (sz == 0) {
            const uint8_t arr[5] = { 9, 9, 1, 3, 2 };
            memcpy(f->indices, arr, sizeof(arr));
        } else if (sz == 1) {
            const uint16_t arr[5] = { 9, 9, 1, 3, 2 };
            memcpy(f->indices, arr, sizeof(arr));
        } else {
            const uint32_t arr[5] = { 9, 9, 1, 3, 2 };
            memcpy(f->indices, arr, sizeof(arr));
        }
        CHECK(adreno_raster_draw_caps(&g1_ops, f, &limits, ADRENO_RASTER_CAP_INDEXED_DRAW, &r)
              == ADRENO_RASTER_COMPLETE);
        CHECK(r.indices_fetched == 3 && r.fragments_completed == 6);
        CHECK(px(f, 2, 2)[1] == 255);

        /* Out-of-bounds MAX_INDICES rejected */
        f->reg[0x9e07] = 4; /* first(2) + count(3) > 4 */
        CHECK(adreno_raster_draw_caps(&g1_ops, f, &limits, ADRENO_RASTER_CAP_INDEXED_DRAW, &r)
              == ADRENO_RASTER_UNSUPPORTED_STATE);
        CHECK(r.fault_register == 0x9e07);

        /* Unmapped INDEX_BASE faults with VERTEX_FETCH_FAULT */
        f->reg[0x9e07] = 5;
        set_va(f, 0x9e04, UINT64_C(0x600090000));
        CHECK(adreno_raster_draw_caps(&g1_ops, f, &limits, ADRENO_RASTER_CAP_INDEXED_DRAW, &r)
              == ADRENO_RASTER_VERTEX_FETCH_FAULT);
        CHECK(r.fault_address == UINT64_C(0x600090000) + (2u << sz));
        free(f);
    }
    printf("PASS indexed-draws-u8-u16-u32-and-bounds\n");
}

/* ---------- Check 6: Multi-Instance + Per-Instance VFD + gl_InstanceID ---------- */
static void test_instancing(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;
    Fixture *f = make_fixture();

    /* 4 instances of a 2x2 quad (4-vtx TRISTRIP), translated into 4 quadrants by VFD fetch 1 */
    f->reg[0x9e0b] = 0x4086; /* TRISTRIP | AUTO_INDEX */
    f->reg[0x9e0c] = 4;      /* NUM_INSTANCES = 4 */
    f->reg[0x9e0d] = 4;      /* 4 vertices per instance */
    f->reg[0xa000] = 0x0202; /* 2 fetches, 2 attributes */
    /* Fetch 0: per-vertex local [0..0.5]x[0..0.5] quad (2x2 px) */
    put_vtx(f, 0, 0.0f, 0.0f, 0.0f, 1.0f);
    put_vtx(f, 1, 0.5f, 0.0f, 0.0f, 1.0f);
    put_vtx(f, 2, 0.0f, 0.5f, 0.0f, 1.0f);
    put_vtx(f, 3, 0.5f, 0.5f, 0.0f, 1.0f);
    /* Fetch 1: per-instance vec2 XY offset (stride=8B, INSTANCED=1, STEP_RATE=1) -> r2.xy */
    set_va(f, 0xa014, INST_VA);
    f->reg[0xa016] = 64;
    f->reg[0xa017] = 8;
    f->reg[0xa092] = 0xc6720001; /* format=0x67 (F32x2), INSTANCED(bit17)=1, IDX=1 */
    f->reg[0xa093] = 1;          /* STEP_RATE = 1 */
    f->reg[0xa0d1] = (8u << 4) | 3u; /* r2.xy (reg 8, mask 0x3) */

    /* 4 non-overlapping quadrants in [-1, 1] */
    const float offsets[4][2] = {
        { -1.0f, -1.0f }, /* inst 0 -> [0..2) x [0..2) */
        {  0.5f, -1.0f }, /* inst 1 -> [6..8) x [0..2) */
        { -1.0f,  0.5f }, /* inst 2 -> [0..2) x [6..8) */
        {  0.5f,  0.5f }, /* inst 3 -> [6..8) x [6..8) */
    };
    for (unsigned i = 0; i < 4; i++) {
        u32_le(f->inst_buf + i * 8 + 0, f32_bits(offsets[i][0]));
        u32_le(f->inst_buf + i * 8 + 4, f32_bits(offsets[i][1]));
    }

    /* VS: r1.x = r0.x + r2.x; r1.y = r0.y + r2.y; r1.z = r0.z; r1.w = r0.w */
    /* cat2 add.f (opc=0, full=1): dst=4 (r1.x), src1=0 (r0.x), src2=8 (r2.x) */
    const uint64_t vs_inst[] = {
        (UINT64_C(2) << 61) | (UINT64_C(1) << 52) | (UINT64_C(4) << 32) | (UINT64_C(8) << 16) | 0u,
        (UINT64_C(2) << 61) | (UINT64_C(1) << 52) | (UINT64_C(5) << 32) | (UINT64_C(9) << 16) | 1u,
        UINT64_C(0x2004400600000002), /* mov.f32f32 r1.z, r0.z */
        UINT64_C(0x2004400700000003), /* mov.f32f32 r1.w, r0.w */
        END,
    };
    pack_words(f->vs, vs_inst, 5);

    CHECK(adreno_raster_draw_caps(&g1_ops, f, &limits, ADRENO_RASTER_CAP_G1_ALL, &r)
          == ADRENO_RASTER_COMPLETE);
    CHECK(r.instances_completed == 4 && r.vertices_completed == 16 &&
          r.triangles_completed == 8 && r.fragments_completed == 16);
    CHECK(px(f, 0, 0)[1] == 255 && px(f, 7, 0)[1] == 255 &&
          px(f, 0, 7)[1] == 255 && px(f, 7, 7)[1] == 255 &&
          px(f, 4, 4)[1] == 0);

    /* STEP_RATE = 2 divisor: instances 0,1 read offset[0], instances 2,3 read offset[1] */
    memset(f->colors, 0, sizeof(f->colors));
    f->reg[0xa093] = 2;
    CHECK(adreno_raster_draw_caps(&g1_ops, f, &limits, ADRENO_RASTER_CAP_G1_ALL, &r)
          == ADRENO_RASTER_COMPLETE);
    CHECK(r.instances_completed == 4);
    CHECK(px(f, 0, 0)[1] == 255 && px(f, 7, 0)[1] == 255 &&
          px(f, 0, 7)[1] == 0 && px(f, 7, 7)[1] == 0);

    /* NUM_INSTANCES = 0 must still fail even with G1 enabled */
    f->reg[0x9e0c] = 0;
    CHECK(adreno_raster_draw_caps(&g1_ops, f, &limits, ADRENO_RASTER_CAP_G1_ALL, &r)
          == ADRENO_RASTER_UNSUPPORTED_STATE);
    CHECK(r.fault_register == 0x9e0c);
    free(f);
    printf("PASS instanced-draws-and-per-instance-vfd\n");
}

int main(void)
{
    test_cat4_sfu();
    test_raster_cat4_sfu();
    test_face_culling();
    test_primitives_and_restart();
    test_indexed_draws();
    test_instancing();
    printf("ALL 6 ADRENO A650 3D G1 CHECKS PASSED\n");
    return 0;
}
