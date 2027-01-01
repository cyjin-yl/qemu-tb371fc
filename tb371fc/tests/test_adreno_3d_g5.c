/* SPDX-License-Identifier: MIT */
/*
 * Standalone unit & integration test for Adreno A650 3D Pipeline Slice G5:
 *   1. Strict default-off / G4-only guards & invalid SP_BINDLESS_BASE rejection
 *   2. IR3 cat0 KILL (fragment discard) with late-Z: killed fragments skip BOTH
 *      color writes AND depth writes; surviving fragments write color + depth
 *   3. SP_FS_OUTPUT_CNTL0.DEPTH_REGID (gl_FragDepth): FS-exported depth overrides
 *      interpolated vertex Z in Z32F depth test & write
 *   4. A6xx bindless textures + 2D mipmaps with SAML and trilinear interpolation
 *   5. fdl_pitch minification, TILE6_3 linear fallback, SAML XY_MIN and LOD
 *   6. max_fragments bounds attempted invocations even without color output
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
#define BINDLESS_VA  UINT64_C(0x700030000)
#define MIP_DATA_VA  UINT64_C(0x700080000)
#define COLOR_VA     UINT64_C(0x700040000)
#define DEPTH_VA     UINT64_C(0x700050000)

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

static uint64_t mov_f32_imm(unsigned dst, float f)
{
    return UINT64_C(0x2044400000000000) |
           ((uint64_t)(dst & 0xffu) << 32) | f32_bits(f);
}

static uint64_t mov_u32_imm(unsigned dst, uint32_t u)
{
    /* mov.u32u32 dst, imm32 (form=2 imm, from=U32=3, to=U32=3) */
    return (UINT64_C(1) << 61) | (UINT64_C(2) << 53) | (UINT64_C(3) << 50) |
           (UINT64_C(3) << 46) | ((uint64_t)(dst & 0xffu) << 32) | u;
}

static uint64_t enc_cat0_kill(unsigned comp, bool inv)
{
    return (UINT64_C(5) << 55) | ((uint64_t)(comp & 3u) << 53) |
           ((uint64_t)(inv ? 1u : 0u) << 52);
}

static uint64_t enc_cat5_bindless(unsigned op, unsigned type, unsigned wrmask,
                                  unsigned dst, unsigned desc_mode,
                                  unsigned base_slot, unsigned src3,
                                  unsigned src1, unsigned src2, bool full)
{
    return (UINT64_C(5) << 61) |
           ((uint64_t)(op & 0x1fu) << 54) |
           (UINT64_C(1) << 51) |
           ((uint64_t)(base_slot & 1u) << 47) |
           ((uint64_t)(type & 7u) << 44) |
           ((uint64_t)(wrmask & 0xfu) << 40) |
           ((uint64_t)(dst & 0xffu) << 32) |
           ((uint64_t)(desc_mode & 7u) << 29) |
           ((uint64_t)(src3 & 0xffu) << 21) |
           ((uint64_t)((base_slot >> 1) & 3u) << 19) |
           ((uint64_t)(src2 & 0xffu) << 9) |
           ((uint64_t)(src1 & 0xffu) << 1) |
           (full ? 1u : 0u);
}

typedef struct Region {
    uint64_t base;
    uint8_t *data;
    size_t size;
    bool readable, writable;
} Region;

typedef struct Fixture {
    uint32_t reg[0xbc00];
    uint8_t vs[128], fs[128], vertices[256], bindless[512];
    uint8_t mip_data[40960], color[512], depth[512];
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

static unsigned ordered_writes;

static bool write_gpu_cb(void *opaque, uint64_t va, const void *data, size_t bytes,
                         AdrenoSPAccessIntent intent, uint32_t *checked,
                         size_t *completed)
{
    Fixture *f = opaque;
    (void)intent;
    ordered_writes++;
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

static const AdrenoSPOps g5_ops = {
    .read_reg = read_reg_cb,
    .read_gpu = read_gpu_cb,
    .write_gpu = write_gpu_cb,
};

static void set_va(Fixture *f, uint32_t reg, uint64_t va)
{
    f->reg[reg] = (uint32_t)va;
    f->reg[reg + 1] = (uint32_t)(va >> 32);
}

static Fixture *make_fixture(float z_val)
{
    Fixture *f = calloc(1, sizeof(*f));
    CHECK(f);
    f->region[0] = (Region){ VS_VA,       f->vs,       sizeof(f->vs),       true, false };
    f->region[1] = (Region){ FS_VA,       f->fs,       sizeof(f->fs),       true, false };
    f->region[2] = (Region){ VERTEX_VA,   f->vertices, sizeof(f->vertices), true, false };
    f->region[3] = (Region){ BINDLESS_VA, f->bindless, sizeof(f->bindless), true, false };
    f->region[4] = (Region){ MIP_DATA_VA, f->mip_data, sizeof(f->mip_data), true, false };
    f->region[5] = (Region){ COLOR_VA,    f->color,    sizeof(f->color),    true, true  };
    f->region[6] = (Region){ DEPTH_VA,    f->depth,    sizeof(f->depth),    true, true  };

    const uint32_t regs[][2] = {
        { 0x8000, 0xc0 }, { 0x8005, 1 },
        { 0x80a1, 0xc00000 }, { 0x8800, 0xc00000 },
        { 0x80a3, 4 }, { 0x8803, 4 }, { 0xb301, 4 },
        { 0x8809, 0x401 },
        { 0x880c, 1 }, { 0x880d, 15 }, { 0x8820, 0x780 },
        { 0x8822, 0x30 }, { 0x8823, 1 }, { 0x8824, 8 }, /* 64B pitch, 512B array */
        { 0x8865, 0xffff0000 },
        { 0x8872, 4 }, { 0x8873, 1 }, { 0x8874, 8 }, /* Z32F 64B pitch */
        { 0x9101, 0xffff00 }, { 0x9311, 0xffff00 },
        { 0x9104, 0xffff }, { 0x9314, 0xffff }, { 0x9108, 3 },
        { 0x9301, 0xff0206 }, { 0x9304, 0xff01ff02 }, { 0x9306, 1 },
        { 0x9981, 3 }, { 0x9b01, 6 },
        { 0x9e0b, 0x4086 }, { 0x9e0c, 1 }, { 0x9e0d, 4 },
        { 0xa000, 0x0201 }, { 0xa001, 0xfcfcfcfc }, { 0xa009, 3 },
        { 0xa012, 256 }, { 0xa013, 24 },
        { 0xa090, 0xc8200000 }, { 0xa091, 1 }, { 0xa0d0, 15 },
        { 0xa092, 0xc6700200 }, { 0xa093, 1 }, { 0xa0d1, (4u << 4) | 3u },
        { 0xa800, 0x100200 }, { 0xa802, 2 },
        { 0xa803, (0x0f00u << 16) | 0x0304u }, { 0xa813, (2u << 8) | 0u },
        { 0xa823, 0x100 }, { 0xa824, 1 },
        { 0xa980, 0x81100400 }, { 0xa989, 0x100 }, { 0xa98b, 15 },
        { 0xa98c, 0xfcfcfc00 }, { 0xa98d, 1 }, { 0xa98e, 8 }, /* export r2.xyzw */
        { 0xa996, 0x30 }, { 0xab04, 0x100 }, { 0xab05, 1 },
        { 0xb800, 0x100 }, { 0xbb10, 0x100 }, { 0xb980, 1 },
        { 0xb983, 0xfcfcfcfc }, { 0xb984, 0xfcfcfc00 },
        { 0xb985, 0xfcfcfcfc }, { 0xb986, 0xfcfc },
        { 0x80b1, 0x00030003 }, { 0x80d1, 0x00030003 }, { 0x80f1, 0x00030003 },
    };
    for (size_t i = 0; i < sizeof(regs) / sizeof(regs[0]); i++) {
        f->reg[regs[i][0]] = regs[i][1];
    }
    set_va(f, 0xa81c, VS_VA);
    set_va(f, 0xa983, FS_VA);
    set_va(f, 0xa010, VERTEX_VA);
    set_va(f, 0x8825, COLOR_VA);
    set_va(f, 0x8875, DEPTH_VA);

    const float vp[6] = { 2.0f, 2.0f, 2.0f, 2.0f, 0.0f, 1.0f };
    for (unsigned i = 0; i < 6; i++) { f->reg[0x8010 + i] = f32_bits(vp[i]); }
    const float vtx[4][6] = {
        { -1.0f, -1.0f, z_val, 1.0f, 0.0f, 0.0f },
        {  1.0f, -1.0f, z_val, 1.0f, 1.0f, 0.0f },
        { -1.0f,  1.0f, z_val, 1.0f, 0.0f, 1.0f },
        {  1.0f,  1.0f, z_val, 1.0f, 1.0f, 1.0f },
    };
    for (unsigned i = 0; i < 4; i++) {
        for (unsigned k = 0; k < 6; k++) {
            u32_le(f->vertices + i * 24 + k * 4, f32_bits(vtx[i][k]));
        }
    }
    const uint64_t vs[] = { END };
    pack_words(f->vs, vs, 1);
    return f;
}

static const uint64_t BARY_UV =
    (UINT64_C(2) << 61) | (UINT64_C(57) << 53) | (UINT64_C(1) << 52) |
    (UINT64_C(1) << 47) | (UINT64_C(1) << 43) | (UINT64_C(1) << 40) |
    (UINT64_C(4) << 32) | (UINT64_C(0) << 16) | 0x2000u;

/* ---------- Check 1: Default-off / G4-only Guards ---------- */
static void test_g5_guards(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;
    Fixture *f = make_fixture(0.5f);

    /* Standalone IR3 rejects cat0 kill when enable_cat0_kill == false */
    AdrenoIR3State st;
    adreno_ir3_init(&st, NULL, 0, false);
    st.predicate[0] = 1;
    CHECK(adreno_ir3_step(&st, enc_cat0_kill(0, false), 1) == ADRENO_IR3_UNSUPPORTED);
    adreno_ir3_init(&st, NULL, 0, false);
    st.predicate[0] = 1;
    CHECK(adreno_ir3_step(&st, enc_cat0_kill(0, false) |
                              (UINT64_C(1) << 32), 1) ==
          ADRENO_IR3_BAD_ENCODING);

    /* The cat0 kill encoding reserves bits 32..36 even when KILL is enabled. */
    for (unsigned bit = 32; bit <= 36; bit++) {
        adreno_ir3_init(&st, NULL, 0, false);
        adreno_ir3_set_cat0_kill(&st, true);
        st.predicate[0] = 1;
        CHECK(adreno_ir3_step(&st, enc_cat0_kill(0, false) |
                                  (UINT64_C(1) << bit), 1) ==
              ADRENO_IR3_BAD_ENCODING);
    }

    /* G4-only rejects SP_FS_OUTPUT_CNTL0.DEPTH_REGID != 0xfc */
    f->reg[0xa98c] = 0xfcfc0500;
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, ADRENO_RASTER_CAP_G4_ALL, &r) ==
          ADRENO_RASTER_UNSUPPORTED_STATE);
    CHECK(r.fault_register == 0xa98c);

    /* G4-only rejects SP_FS_CONFIG BINDLESS_TEX|SAMP */
    f->reg[0xa98c] = 0xfcfcfc00;
    f->reg[0xab04] = 0x103;
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, ADRENO_RASTER_CAP_G4_ALL, &r) ==
          ADRENO_RASTER_UNSUPPORTED_STATE);
    CHECK(r.fault_register == 0xab04);

    /* G5 rejects invalid SP_BINDLESS_BASE[0] DESC_SIZE == 2 */
    set_va(f, 0xab10, BINDLESS_VA | 2u);
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, ADRENO_RASTER_CAP_G5_ALL, &r) ==
          ADRENO_RASTER_UNSUPPORTED_STATE);
    CHECK(r.fault_register == 0xab10);

    free(f);
    printf("PASS test_g5_guards\n");
}

/* ---------- Check 2: IR3 cat0 KILL (discard) + Late-Z ---------- */
static void test_cat0_kill_discard_and_late_z(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;
    Fixture *f = make_fixture(0.25f);

    /* Depth test LESS (1) + Z_TEST_ENABLE(1) + Z_WRITE_ENABLE(2) -> 0x07 */
    f->reg[0x8871] = 0x07;
    f->reg[0x8114] = 1;
    memset(f->color, 0x22, sizeof(f->color));
    for (unsigned y = 0; y < 4; y++) {
        for (unsigned x = 0; x < 4; x++) {
            u32_le(f->depth + y * 64 + x * 4, f32_bits(1.0f));
        }
    }

    /* cmps.f.lt p0.x, r1.x, 0.5f; kill p0.x; mov r2.xyzw = red; end */
    const uint64_t cmps_u_lt_half =
        (UINT64_C(2) << 61) | (UINT64_C(5) << 53) | (UINT64_C(1) << 52) |
        (UINT64_C(248) << 32) | (UINT64_C(0x2801) << 16) | 4u;
    const uint64_t fs[] = {
        BARY_UV,
        cmps_u_lt_half,
        enc_cat0_kill(0, false),
        mov_f32_imm(8, 1.0f), mov_f32_imm(9, 0.0f),
        mov_f32_imm(10, 0.0f), mov_f32_imm(11, 1.0f),
        END,
    };
    pack_words(f->fs, fs, 8);

    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, ADRENO_RASTER_CAP_G5_ALL, &r) ==
          ADRENO_RASTER_COMPLETE);
    CHECK(r.fragments_attempted == 16);
    CHECK(r.fragments_killed == 8);
    CHECK(r.fragments_completed == 8);

    for (unsigned y = 0; y < 4; y++) {
        for (unsigned x = 0; x < 4; x++) {
            const uint8_t *c = f->color + y * 64 + x * 4;
            float z = bits_f32(rd_u32(f->depth + y * 64 + x * 4));
            if (x < 2) {
                /* Killed: neither color nor depth modified! */
                CHECK(c[0] == 0x22 && c[1] == 0x22 && c[2] == 0x22 && c[3] == 0x22);
                CHECK(fabsf(z - 1.0f) < 1e-6f);
            } else {
                CHECK(c[0] == 255 && c[1] == 0 && c[2] == 0 && c[3] == 255);
                CHECK(fabsf(z - 0.25f) < 1e-6f);
            }
        }
    }
    free(f);
    printf("PASS test_cat0_kill_discard_and_late_z\n");
}

/* ---------- Check 3: SP_FS_OUTPUT_CNTL0.DEPTH_REGID (gl_FragDepth) ---------- */
static void test_fs_depth_export_gl_fragdepth(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;
    /* Vertex Z=0.9f would fail < 0.5f, but FS exports r1.x (u in [0..1]) as depth! */
    Fixture *f = make_fixture(0.9f);
    f->reg[0x8871] = 0x07; /* LESS + test + write */
    f->reg[0x8114] = 1;
    f->reg[0xa98c] = 0xfcfc0400; /* DEPTH_REGID = 4 (r1.x = u) */

    memset(f->color, 0x33, sizeof(f->color));
    for (unsigned y = 0; y < 4; y++) {
        for (unsigned x = 0; x < 4; x++) {
            u32_le(f->depth + y * 64 + x * 4, f32_bits(0.5f));
        }
    }
    const uint64_t fs[] = {
        BARY_UV,
        mov_f32_imm(8, 0.0f), mov_f32_imm(9, 1.0f),
        mov_f32_imm(10, 0.0f), mov_f32_imm(11, 1.0f),
        END,
    };
    pack_words(f->fs, fs, 6);

    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, ADRENO_RASTER_CAP_G5_ALL, &r) ==
          ADRENO_RASTER_COMPLETE);
    CHECK(r.depth_exports == 16);
    CHECK(r.fragments_attempted == 16);
    CHECK(r.fragments_depth_failed == 8);
    CHECK(r.fragments_completed == 8);

    for (unsigned y = 0; y < 4; y++) {
        for (unsigned x = 0; x < 4; x++) {
            const uint8_t *c = f->color + y * 64 + x * 4;
            float z = bits_f32(rd_u32(f->depth + y * 64 + x * 4));
            float expected_u = (x + 0.5f) / 4.0f;
            if (x < 2) {
                CHECK(c[0] == 0 && c[1] == 255 && c[2] == 0 && c[3] == 255);
                CHECK(fabsf(z - expected_u) < 1e-5f);
            } else {
                CHECK(c[0] == 0x33 && c[1] == 0x33 && c[2] == 0x33 && c[3] == 0x33);
                CHECK(fabsf(z - 0.5f) < 1e-6f);
            }
        }
    }
    free(f);
    printf("PASS test_fs_depth_export_gl_fragdepth\n");
}

static void expect_output_fault(Fixture *f, uint32_t caps, uint32_t reg)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;
    uint32_t color = rd_u32(f->color), depth = rd_u32(f->depth);

    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, caps, &r) ==
          ADRENO_RASTER_UNSUPPORTED_STATE);
    CHECK(r.fault_register == reg && r.fault_register_value == f->reg[reg]);
    CHECK(!r.instructions && !r.color_bytes_written && !r.depth_bytes_written);
    CHECK(rd_u32(f->color) == color && rd_u32(f->depth) == depth);
}

static void test_depth_control_contract(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;
    Fixture *f = make_fixture(0.9f);
    const uint64_t fs[] = {
        mov_f32_imm(4, 0.25f), mov_f32_imm(8, 0.0f), mov_f32_imm(9, 1.0f),
        mov_f32_imm(10, 0.0f), mov_f32_imm(11, 1.0f), END,
    };

    pack_words(f->fs, fs, 6);
    for (unsigned i = 0; i < sizeof(f->depth); i += 4) {
        u32_le(f->depth + i, f32_bits(0.5f));
    }
    f->reg[0x8114] = 1;
    f->reg[0x8871] = 7; /* LESS with depth writes. Only the FS depth passes. */
    f->reg[0x880b] = 2; /* FRAG_WRITES_Z */
    f->reg[0xa98c] = 0xfcfc0400; /* r1.x */
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, ADRENO_RASTER_CAP_G5_ALL,
                                  &r) == ADRENO_RASTER_COMPLETE);
    CHECK(r.depth_exports == 16 && r.depth_bytes_written == 64);
    CHECK(rd_u32(f->depth) == f32_bits(0.25f) && rd_u32(f->color) == 0xff00ff00);
    f->reg[0xa98c] = 0xfcfcfc00; /* No source for the declared depth. */
    expect_output_fault(f, ADRENO_RASTER_CAP_G5_ALL, 0xa98c);
    f->reg[0x880b] = 4; /* Sample-mask export remains unsupported. */
    expect_output_fault(f, ADRENO_RASTER_CAP_G5_ALL, 0x880b);
    free(f);
    printf("PASS test_depth_control_contract\n");
}

static void test_blend_control_contract(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;
    Fixture *f = make_fixture(0.5f);
    const uint64_t fs[] = {
        mov_f32_imm(8, 1.0f), mov_f32_imm(9, 0.0f),
        mov_f32_imm(10, 0.0f), mov_f32_imm(11, 1.0f), END,
    };

    pack_words(f->fs, fs, 5);
    f->reg[0xacc0] = 0xf310; /* Stale SP_2D_DST_FORMAT must not select FS output. */
    f->reg[0x8822] = 0x37;
    f->reg[0xa996] = 0x62;
    expect_output_fault(f, ADRENO_RASTER_CAP_G6_ALL, 0xa996);
    f->reg[0xa996] = 0x37;
    f->reg[0x8820] = 0x782; /* BLEND2 alone, global enables clear. */
    expect_output_fault(f, ADRENO_RASTER_CAP_G6_ALL, 0x8820);
    f->reg[0x8820] = 0x780;
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, ADRENO_RASTER_CAP_G6_ALL,
                                  &r) == ADRENO_RASTER_COMPLETE);
    CHECK(r.color_bytes_written == 64 && rd_u32(f->color) == 0xc00003ff);

    f->reg[0x8865] |= 1;
    f->reg[0xa989] |= 1;
    f->reg[0x8821] = 0x01010101; /* ONE + ONE */
    f->reg[0x8820] = 0x781; /* BLEND alone, global enables set. */
    u32_le(f->color, 1u << 10);
    expect_output_fault(f, ADRENO_RASTER_CAP_G6_ALL, 0x8820);
    f->reg[0x8820] = 0x783;
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, ADRENO_RASTER_CAP_G6_ALL,
                                  &r) == ADRENO_RASTER_COMPLETE);
    CHECK(r.color_bytes_written == 64 && rd_u32(f->color) == 0xc00007ff);
    free(f);
    printf("PASS test_blend_control_contract\n");
}

/* ---------- Check 4: Bindless Descriptor Sets + Mipmaps & Trilinear SAML ---------- */
static void test_bindless_and_mipmaps_trilinear(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;
    Fixture *f = make_fixture(0.5f);

    /* 3-level mipmap RGBA8 (4x4 -> 2x2 -> 1x1, pitch=64B each):
     *   Mip 0 [0..255]:   RED   (255, 0, 0, 255)
     *   Mip 1 [256..383]: GREEN (0, 255, 0, 255)
     *   Mip 2 [384..447]: BLUE  (0, 0, 255, 255) */
    for (unsigned y = 0; y < 4; y++) {
        for (unsigned x = 0; x < 4; x++) {
            uint8_t *p = f->mip_data + y * 64 + x * 4;
            p[0] = 255; p[1] = 0; p[2] = 0; p[3] = 255;
        }
    }
    for (unsigned y = 0; y < 2; y++) {
        for (unsigned x = 0; x < 2; x++) {
            uint8_t *p = f->mip_data + 256 + y * 64 + x * 4;
            p[0] = 0; p[1] = 255; p[2] = 0; p[3] = 255;
        }
    }
    f->mip_data[384 + 0] = 0; f->mip_data[384 + 1] = 0;
    f->mip_data[384 + 2] = 255; f->mip_data[384 + 3] = 255;

    /* Bindless descriptor set 2 (SP_BINDLESS_BASE[2] = 0xab14..0xab15), stride=64B (DESC_SIZE=3):
     *   slot 0 (off 0):   A6XX_TEX_SAMP NEAREST mip (MIPFILTER=0)
     *   slot 1 (off 64):  A6XX_TEX_CONST 4x4 RGBA8 MIPLVLS=2 (3 levels)
     *   slot 2 (off 128): A6XX_TEX_SAMP LINEAR mip (MIPFILTER=1, trilinear) */
    f->reg[0xab04] = 0x103; /* ENABLED | BINDLESS_TEX | BINDLESS_SAMP */
    set_va(f, 0xab14, BINDLESS_VA | 3u);
    u32_le(f->bindless + 0, (1u << 5) | (1u << 8)); /* slot 0: NEAREST + MIP_NEAREST */
    u32_le(f->bindless + 4, 512u << 8); /* MAX_LOD raw 512 => 2.0, MIN_LOD=0 */
    u32_le(f->bindless + 128, 1u | (1u << 1) | (1u << 3) | (1u << 5) | (1u << 8)); /* slot 2: TRILINEAR */
    u32_le(f->bindless + 132, 512u << 8); /* MAX_LOD raw 512 => 2.0, MIN_LOD=0 */
    uint8_t *tc = f->bindless + 64;
    u32_le(tc + 0, (0x688u << 4) | (2u << 16) | (0x30u << 22)); /* MIPLVLS=2, RGBA8 */
    u32_le(tc + 4, 4u | (4u << 15));
    u32_le(tc + 8, (64u << 7) | (1u << 29)); /* pitch=64B, pitchalign=0, TEX_2D */
    u32_le(tc + 16, (uint32_t)(MIP_DATA_VA & ~UINT64_C(0x1f)));
    u32_le(tc + 20, (uint32_t)((MIP_DATA_VA >> 32) & 0x1ffffu) | (1u << 17));

    /* Case A: CAT5_BINDLESS_IMM (desc_mode=6, base=2, tex=1, samp=0) with lod=0, 1, 2 */
    const float lods[3] = { 0.0f, 1.0f, 2.0f };
    const uint8_t exp_rgb[3][3] = { { 255, 0, 0 }, { 0, 255, 0 }, { 0, 0, 255 } };
    for (unsigned k = 0; k < 3; k++) {
        const uint64_t fs[] = {
            BARY_UV,
            mov_f32_imm(6, lods[k]), /* r1.z = lod */
            enc_cat5_bindless(ADRENO_IR3_TEX_SAML, 1, 0xf, 8, 6 /* IMM */,
                              2 /* base_slot */, (1u << 4) | 0u, 4, 6, true),
            END,
        };
        pack_words(f->fs, fs, 4);
        CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, ADRENO_RASTER_CAP_G5_ALL, &r) ==
              ADRENO_RASTER_COMPLETE);
        CHECK(r.bindless_samples == 16);
        const uint8_t *p = f->color;
        if (p[0] != exp_rgb[k][0] || p[1] != exp_rgb[k][1] ||
            p[2] != exp_rgb[k][2] || p[3] != 255) {
            fprintf(stderr, "nearest mip lod=%u got (%u,%u,%u,%u), expected (%u,%u,%u,255)\n",
                    k, p[0], p[1], p[2], p[3], exp_rgb[k][0], exp_rgb[k][1],
                    exp_rgb[k][2]);
        }
        CHECK(p[0] == exp_rgb[k][0] && p[1] == exp_rgb[k][1] &&
              p[2] == exp_rgb[k][2] && p[3] == 255);
    }

    /* Case B: CAT5_BINDLESS_UNIFORM (desc_mode=5, base=2, r3.x=(1<<16)|2) trilinear lod=0.5 & 1.5 */
    const uint64_t fs_tri05[] = {
        BARY_UV,
        mov_f32_imm(6, 0.5f),
        mov_u32_imm(12, (1u << 16) | 2u), /* r3.x = tex=1, samp=2 (trilinear) */
        enc_cat5_bindless(ADRENO_IR3_TEX_SAML, 1, 0xf, 8, 5 /* UNIFORM */,
                          2, 12, 4, 6, true),
        END,
    };
    pack_words(f->fs, fs_tri05, 5);
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, ADRENO_RASTER_CAP_G5_ALL, &r) ==
          ADRENO_RASTER_COMPLETE);
    CHECK(r.bindless_samples == 16);
    CHECK(abs((int)f->color[0] - 128) <= 1 && abs((int)f->color[1] - 128) <= 1 &&
          f->color[2] == 0 && f->color[3] == 255);

    const uint64_t fs_tri15[] = {
        BARY_UV,
        mov_f32_imm(6, 1.5f),
        mov_u32_imm(12, (1u << 16) | 2u),
        enc_cat5_bindless(ADRENO_IR3_TEX_SAML, 1, 0xf, 8, 5 /* UNIFORM */,
                          2, 12, 4, 6, true),
        END,
    };
    pack_words(f->fs, fs_tri15, 5);
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, ADRENO_RASTER_CAP_G5_ALL, &r) ==
          ADRENO_RASTER_COMPLETE);
    CHECK(f->color[0] == 0 && abs((int)f->color[1] - 128) <= 1 &&
          abs((int)f->color[2] - 128) <= 1 && f->color[3] == 255);

    /* Case C: sam.3d, 4x4x2, red then blue, a third of the way between them */
    memset(f->mip_data, 0, sizeof(f->mip_data));
    for (unsigned i = 0; i < 4 * 64; i += 4) {
        f->mip_data[i] = 255;
        f->mip_data[4096 + i + 2] = 255;
    }
    u32_le(tc + 0, (0x688u << 4) | (0x30u << 22));
    u32_le(tc + 8, (64u << 7) | (3u << 29)); /* TEX_3D */
    u32_le(tc + 12, 1); /* ARRAY_PITCH: 4096 bytes */
    u32_le(tc + 20, (uint32_t)((MIP_DATA_VA >> 32) & 0x1ffffu) | (2u << 17));
    const uint64_t fs_3d[] = {
        BARY_UV,
        mov_f32_imm(6, 0.25f + 1 / 6.0f),
        enc_cat5_bindless(ADRENO_IR3_TEX_SAM, 1, 0xf, 8, 6 /* IMM */, 2,
                          (1u << 4) | 2u, 4, 0, true) | UINT64_C(1) << 48,
        END,
    };
    pack_words(f->fs, fs_3d, 4);
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, ADRENO_RASTER_CAP_G5_ALL, &r) ==
          ADRENO_RASTER_COMPLETE);
    CHECK(f->color[0] == 170 && f->color[1] == 0 && f->color[2] == 85 &&
          f->color[3] == 0);
    u32_le(tc + 8, (64u << 7) | (1u << 29)); /* not a 3D texture */
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, ADRENO_RASTER_CAP_G5_ALL, &r) ==
          ADRENO_RASTER_IR3_FAULT);

    free(f);
    printf("PASS test_bindless_and_mipmaps_trilinear\n");
}

static void set_constant_uv(Fixture *f, float u, float v)
{
    for (unsigned i = 0; i < 4; i++) {
        u32_le(f->vertices + i * 24 + 16, f32_bits(u));
        u32_le(f->vertices + i * 24 + 20, f32_bits(v));
    }
}

static void set_mip_descriptor(Fixture *f, unsigned width, unsigned height,
                               unsigned pitch, unsigned miplvls,
                               unsigned tile_mode, bool tile_all)
{
    uint8_t *tc = f->bindless + 64;
    u32_le(tc + 0, (0x688u << 4) | (miplvls << 16) | (0x30u << 22) |
                  tile_mode);
    u32_le(tc + 4, width | (height << 15));
    u32_le(tc + 8, (pitch << 7) | (tile_mode ? 2u : 0u) | (1u << 29));
    u32_le(tc + 12, (tile_all ? 1u << 27 : 0u) | (1u << 17));
    u32_le(tc + 16, (uint32_t)(MIP_DATA_VA & ~UINT64_C(0x1f)));
    u32_le(tc + 20, (uint32_t)((MIP_DATA_VA >> 32) & 0x1ffffu));
}

static void draw_mip_nearest(Fixture *f, float lod, AdrenoRasterResult *r)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    const uint64_t fs[] = {
        BARY_UV,
        mov_f32_imm(6, lod),
        enc_cat5_bindless(ADRENO_IR3_TEX_SAML, 1, 0xf, 8, 6,
                          2, 1u << 4, 4, 6, true),
        END,
    };
    pack_words(f->fs, fs, 4);
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, ADRENO_RASTER_CAP_G5_ALL, r) ==
          ADRENO_RASTER_COMPLETE);
    CHECK(r->bindless_samples == 16);
}

static void test_mip_pitch_tiled_fallback_filter_and_lod(void)
{
    AdrenoRasterResult r;
    Fixture *f = make_fixture(0.5f);

    f->reg[0xab04] = 0x103;
    set_va(f, 0xab14, BINDLESS_VA | 3u);
    u32_le(f->bindless + 0, (1u << 5) | (1u << 8));
    u32_le(f->bindless + 4, 512u << 8); /* MAX_LOD raw 512 => 2.0 */

    /* Non-power-of-two base: 33x4 RGBA8, pitch0=192, PITCHALIGN=0.
     * Mip1 is 16x2 at offset 768 with pitch 128; Mip2 is 8x1 at 1024. */
    memset(f->mip_data, 0, sizeof(f->mip_data));
    set_mip_descriptor(f, 33, 4, 192, 2, 0, false);
    for (unsigned y = 0; y < 4; y++) {
        for (unsigned x = 0; x < 33; x++) {
            f->mip_data[y * 192 + x * 4] = 255;
            f->mip_data[y * 192 + x * 4 + 3] = 255;
        }
    }
    for (unsigned x = 0; x < 16; x++) {
        f->mip_data[768 + x * 4 + 1] = 255;
        f->mip_data[768 + x * 4 + 3] = 255;
        f->mip_data[768 + 128 + x * 4 + 2] = 255;
        f->mip_data[768 + 128 + x * 4 + 3] = 255;
    }
    for (unsigned x = 0; x < 4; x++) {
        f->mip_data[1024 + x * 4] = 255;
        f->mip_data[1024 + x * 4 + 1] = 255;
        f->mip_data[1024 + x * 4 + 3] = 255;
    }
    set_constant_uv(f, 0.25f, 0.75f);
    draw_mip_nearest(f, 1.0f, &r);
    CHECK(f->color[0] == 0 && f->color[1] == 0 && f->color[2] == 255 &&
          f->color[3] == 255);
    draw_mip_nearest(f, 2.0f, &r);
    CHECK(f->color[0] == 255 && f->color[1] == 255 && f->color[2] == 0 &&
          f->color[3] == 255);

    /* TILE6_3 base with linear fallback: 64x64 -> ... -> 2x2. The target
     * mip starts after four tiled/linear slices at byte 31744. */
    memset(f->mip_data, 0xcc, sizeof(f->mip_data));
    set_mip_descriptor(f, 64, 64, 256, 5, 3, false);
    u32_le(f->bindless + 4, 1280u << 8); /* MAX_LOD raw 1280 => 5.0 */
    for (unsigned y = 0; y < 2; y++) {
        for (unsigned x = 0; x < 2; x++) {
            uint8_t *p = f->mip_data + 31744 + y * 256 + x * 4;
            p[0] = 0; p[1] = 255; p[2] = 0; p[3] = 255;
        }
    }
    draw_mip_nearest(f, 5.0f, &r);
    CHECK(f->color[0] == 0 && f->color[1] == 255 && f->color[2] == 0 &&
          f->color[3] == 255);

    /* XY_MAG=NEAREST, XY_MIN=LINEAR must bilinearly filter the selected mip. */
    memset(f->mip_data, 0, sizeof(f->mip_data));
    set_mip_descriptor(f, 4, 4, 64, 2, 0, false);
    u32_le(f->bindless + 4, 512u << 8); /* MAX_LOD raw 512 => 2.0 */
    for (unsigned y = 0; y < 4; y++) {
        for (unsigned x = 0; x < 4; x++) {
            uint8_t *p = f->mip_data + y * 64 + x * 4;
            p[0] = 255; p[3] = 255;
        }
    }
    const uint8_t colors[4][4] = {
        { 255, 0, 0, 255 }, { 0, 255, 0, 255 },
        { 0, 0, 255, 255 }, { 255, 255, 255, 255 },
    };
    for (unsigned y = 0; y < 2; y++) {
        for (unsigned x = 0; x < 2; x++) {
            memcpy(f->mip_data + 256 + y * 64 + x * 4, colors[y * 2 + x], 4);
        }
    }
    f->mip_data[384 + 2] = 255;
    f->mip_data[384 + 3] = 255;
    u32_le(f->bindless + 0, (1u << 3) | (1u << 5) | (1u << 8));
    set_constant_uv(f, 0.375f, 0.375f);
    draw_mip_nearest(f, 1.0f, &r);
    CHECK(abs((int)f->color[0] - 159) <= 1 &&
          abs((int)f->color[1] - 64) <= 1 &&
          abs((int)f->color[2] - 64) <= 1 && f->color[3] == 255);

    /* An anisotropic filter with an explicit LOD is the linear one. */
    memset(f->color, 0, sizeof(f->color));
    u32_le(f->bindless + 0, (2u << 3) | (1u << 5) | (1u << 8) | (3u << 14));
    draw_mip_nearest(f, 1.0f, &r);
    CHECK(abs((int)f->color[0] - 159) <= 1 &&
          abs((int)f->color[1] - 64) <= 1 &&
          abs((int)f->color[2] - 64) <= 1 && f->color[3] == 255);

    /* LOD_BIAS, MIN_LOD and MAX_LOD clamp before mip selection. */
    for (unsigned y = 0; y < 2; y++) {
        for (unsigned x = 0; x < 2; x++) {
            uint8_t *p = f->mip_data + 256 + y * 64 + x * 4;
            p[0] = 0; p[1] = 255; p[2] = 0; p[3] = 255;
        }
    }
    u32_le(f->bindless + 0, (1u << 5) | (1u << 8));
    u32_le(f->bindless + 4, 0); /* MAX_LOD=0 */
    draw_mip_nearest(f, 1.5f, &r);
    CHECK(f->color[0] == 255 && f->color[1] == 0 && f->color[2] == 0);

    u32_le(f->bindless + 0, (1u << 5) | (1u << 8) | (256u << 19));
    u32_le(f->bindless + 4, 512u << 8); /* MAX_LOD raw 512 => 2.0 */
    draw_mip_nearest(f, 0.0f, &r);
    CHECK(f->color[0] == 0 && f->color[1] == 255 && f->color[2] == 0);

    u32_le(f->bindless + 0, (1u << 5) | (1u << 8));
    u32_le(f->bindless + 4, (512u << 8) | (512u << 20));
    draw_mip_nearest(f, 0.0f, &r);
    CHECK(f->color[0] == 0 && f->color[1] == 0 && f->color[2] == 255);

    /* MIN_LOD=1.0 and MAX_LOD=2.0 are distinct radix-8 values. */
    u32_le(f->bindless + 4, (512u << 8) | (256u << 20));
    draw_mip_nearest(f, 0.0f, &r);
    CHECK(f->color[0] == 0 && f->color[1] == 255 && f->color[2] == 0);

    /* MAX_LOD=1.0 must reject a higher explicit LOD. */
    u32_le(f->bindless + 4, 256u << 8);
    draw_mip_nearest(f, 2.0f, &r);
    CHECK(f->color[0] == 0 && f->color[1] == 255 && f->color[2] == 0);

    /* A6XX_TEX_MEMOBJ_6.MIN_LOD_CLAMP is also ufixed radix-8. */
    u32_le(f->bindless + 4, 512u << 8);
    u32_le(f->bindless + 64 + 24, 512u); /* raw MIN_LOD_CLAMP=512 => 2.0 */
    draw_mip_nearest(f, 0.0f, &r);
    CHECK(f->color[0] == 0 && f->color[1] == 0 && f->color[2] == 255);
    u32_le(f->bindless + 64 + 24, 0);
    draw_mip_nearest(f, 0.0f, &r);
    CHECK(f->color[0] == 255 && f->color[1] == 0 && f->color[2] == 0);

    free(f);
    printf("PASS test_mip_pitch_tiled_fallback_filter_and_lod\n");
}

/* ---------- Check 6: Fragment invocation budget is independent of output ---------- */
static void test_fragment_attempt_budget(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;
    Fixture *f = make_fixture(0.25f);

    limits.max_fragments = 4;
    memset(f->color, 0x22, sizeof(f->color));
    for (unsigned y = 0; y < 4; y++) {
        for (unsigned x = 0; x < 4; x++) {
            u32_le(f->depth + y * 64 + x * 4, f32_bits(1.0f));
        }
    }
    const uint64_t kill_all[] = { enc_cat0_kill(0, true), END };
    pack_words(f->fs, kill_all, 2);
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, ADRENO_RASTER_CAP_G5_ALL, &r) ==
          ADRENO_RASTER_RESOURCE_LIMIT);
    CHECK(r.fragments_attempted == 4);
    CHECK(r.fragments_killed == 4);
    CHECK(r.fragments_completed == 0);
    for (size_t i = 0; i < sizeof(f->color); i++) {
        CHECK(f->color[i] == 0x22);
    }
    for (unsigned y = 0; y < 4; y++) {
        for (unsigned x = 0; x < 4; x++) {
            CHECK(fabsf(bits_f32(rd_u32(f->depth + y * 64 + x * 4)) - 1.0f) < 1e-6f);
        }
    }
    free(f);

    f = make_fixture(0.9f);
    f->reg[0x8871] = 0x07;
    f->reg[0x8114] = 1;
    memset(f->color, 0x33, sizeof(f->color));
    for (unsigned y = 0; y < 4; y++) {
        for (unsigned x = 0; x < 4; x++) {
            u32_le(f->depth + y * 64 + x * 4, f32_bits(0.5f));
        }
    }
    const uint64_t no_output[] = { END };
    pack_words(f->fs, no_output, 1);
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, ADRENO_RASTER_CAP_G5_ALL, &r) ==
          ADRENO_RASTER_RESOURCE_LIMIT);
    CHECK(r.fragments_attempted == 4);
    CHECK(r.fragments_depth_failed == 4);
    CHECK(r.fragments_killed == 0);
    CHECK(r.fragments_completed == 0);
    for (size_t i = 0; i < sizeof(f->color); i++) {
        CHECK(f->color[i] == 0x33);
    }
    for (unsigned y = 0; y < 4; y++) {
        for (unsigned x = 0; x < 4; x++) {
            CHECK(fabsf(bits_f32(rd_u32(f->depth + y * 64 + x * 4)) - 0.5f) < 1e-6f);
        }
    }
    free(f);
    printf("PASS test_fragment_attempt_budget\n");
}

/* ---------- G6: linear BGRA8 is RGBA8 with the WXYZ colour swap ---------- */
static void test_g6_bgra8_swap(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;
    const uint32_t bgra8 = 0x30 | (UINT32_C(1) << 13);

    for (unsigned masked = 0; masked < 2; masked++) {
        Fixture *f = make_fixture(0.5f);
        /* mov r2.x..w = 1.0, 0.0, 0.0, 1.0: red */
        const uint64_t fs[] = {
            mov_f32_imm(8, 1.0f), mov_f32_imm(9, 0.0f),
            mov_f32_imm(10, 0.0f), mov_f32_imm(11, 1.0f), END,
        };
        pack_words(f->fs, fs, 5);
        memset(f->color, 0x22, sizeof(f->color));
        f->reg[0x8822] = bgra8;
        if (masked) {
            f->reg[0x8820] = 1u << 7; /* red only */
        }
        CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits,
                                      ADRENO_RASTER_CAP_G5_ALL, &r) ==
              ADRENO_RASTER_UNSUPPORTED_STATE);
        CHECK(r.fault_register == 0x8822);
        CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits,
                                      ADRENO_RASTER_CAP_G6_ALL, &r) ==
              ADRENO_RASTER_COMPLETE);
        const uint8_t want[2][4] = { { 0, 0, 0xff, 0xff },
                                     { 0x22, 0x22, 0xff, 0x22 } };
        CHECK(!memcmp(f->color, want[masked], 4));
        f->reg[0x8822] = bgra8 | 0x300; /* tiled surfaces have no swap */
        CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits,
                                      ADRENO_RASTER_CAP_G6_ALL, &r) ==
              ADRENO_RASTER_UNSUPPORTED_STATE);
        free(f);
    }
    printf("PASS test_g6_bgra8_swap\n");
}

/* ---------- G6: RGB10A2, drawn (also blended, masked, swapped) and sampled ---------- */
static void test_g6_rgb10a2(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;
    /* 1.0, 0.5 (a tie, up), -2 (clamped), 1/3 */
    const uint64_t draw[] = {
        mov_f32_imm(8, 1.0f), mov_f32_imm(9, 0.5f),
        mov_f32_imm(10, -2.0f), mov_f32_imm(11, 0x1.555556p-2f), END,
    };
    const uint32_t want[] = {
        1023u | 512u << 10 | 1u << 30,
        1023u << 20 | 512u << 10 | 1u << 30,        /* BGR10A2 */
        1023u | 513u << 10 | 3u << 20 | 3u << 30,   /* ONE + ONE over 4, 1, 3, 2 */
        4u | 512u << 10 | 3u << 20 | 2u << 30,      /* green only */
    };

    for (unsigned i = 0; i < 4; i++) {
        Fixture *f = make_fixture(0.5f);

        pack_words(f->fs, draw, 5);
        for (unsigned p = 0; p < sizeof(f->color) / 4; p++) {
            u32_le(f->color + p * 4, 4u | 1u << 10 | 3u << 20 | 2u << 30);
        }
        f->reg[0x8822] = f->reg[0xa996] = 0x37;
        f->reg[0x8822] |= i == 1 ? 1u << 13 : 0;
        if (i == 2) {
            f->reg[0x8820] = 0x783;
            f->reg[0x8821] = 0x01010101;
            f->reg[0x8865] |= 1;
            f->reg[0xa989] |= 1;
        } else if (i == 3) {
            f->reg[0x8820] = 2u << 7;
        }
        CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits,
                                      ADRENO_RASTER_CAP_G5_ALL, &r) ==
              ADRENO_RASTER_UNSUPPORTED_STATE);
        CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits,
                                      ADRENO_RASTER_CAP_G6_ALL, &r) ==
              ADRENO_RASTER_COMPLETE);
        CHECK(rd_u32(f->color) == want[i]);
        free(f);
    }

    /* The texture, as it is, swapped, and a tiled one with a fast clear to 1. */
    for (unsigned i = 0; i < 3; i++) {
        Fixture *f = make_fixture(0.5f);
        uint8_t *tc = f->bindless + 64;
        const uint64_t fs[] = {
            BARY_UV, enc_cat5_bindless(ADRENO_IR3_TEX_SAM, 1, 0xf, 8, 6, 2,
                                       1u << 4, 4, 0, true), END,
        };

        for (unsigned p = 0; p < 64; p++) {
            u32_le(f->mip_data + p * 4, 1023u | 2u << 30);
        }
        f->reg[0xab04] = 0x103;
        set_va(f, 0xab14, BINDLESS_VA | 3u);
        u32_le(f->bindless, (1u << 5) | (1u << 8)); /* nearest, clamp */
        u32_le(tc, (0x688u << 4) | (0x36u << 22) | (i == 1 ? 1u << 30 : 0) |
               (i == 2 ? 3u : 0));
        u32_le(tc + 4, 4u | (4u << 15));
        u32_le(tc + 8, ((i == 2 ? 256u : 64u) << 7) | (1u << 29));
        u32_le(tc + 12, i == 2 ? 1u << 28 : 0);
        u32_le(tc + 16, (uint32_t)MIP_DATA_VA);
        u32_le(tc + 20, (MIP_DATA_VA >> 32) | (1u << 17));
        if (i == 2) {
            u32_le(tc + 28, (uint32_t)(BINDLESS_VA + 256));
            u32_le(tc + 32, (BINDLESS_VA + 256) >> 32);
            u32_le(tc + 40, 1);
            f->bindless[256] = 0xfe;
        }
        pack_words(f->fs, fs, sizeof(fs) / 8);
        CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits,
                                      ADRENO_RASTER_CAP_G6_ALL, &r) ==
              ADRENO_RASTER_COMPLETE);
        CHECK(rd_u32(f->color) == (i == 0 ? 0xaa0000ff : i == 1 ? 0xaaff0000 :
                                   0xffffffff));
        free(f);
    }
    printf("PASS test_g6_rgb10a2\n");
}

/* ---------- G6: linear RGBA16F, stored and added to what is there ---------- */
static void test_g6_rgba16f(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;

    for (unsigned blend = 0; blend < 2; blend++) {
        Fixture *f = make_fixture(0.5f);
        const uint64_t fs[] = {
            mov_f32_imm(8, 1.0f), mov_f32_imm(9, 0.5f),
            mov_f32_imm(10, -2.0f), mov_f32_imm(11, 0x1.002p0f), END,
        };
        /* 1, 0.5, -2 and a tie, which goes to the even 1 */
        const uint16_t want[2][4] = { { 0x3c00, 0x3800, 0xc000, 0x3c00 },
                                      { 0x4000, 0x3e00, 0xbc00, 0x4000 } };

        pack_words(f->fs, fs, 5);
        for (unsigned i = 0; i + 1 < sizeof(f->color); i += 2) {
            f->color[i] = 0;
            f->color[i + 1] = 0x3c; /* 1.0 */
        }
        f->reg[0x8822] = f->reg[0xa996] = 0x62;
        f->reg[0x8823] = 2;
        f->reg[0x8824] = 16;
        if (blend) {
            f->reg[0x8820] = 0x783;
            f->reg[0x8821] = 0x01010101; /* ONE, ONE, ADD */
            f->reg[0x8865] |= 1;
            f->reg[0xa989] |= 1;
        }
        CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits,
                                      ADRENO_RASTER_CAP_G5_ALL, &r) ==
              ADRENO_RASTER_UNSUPPORTED_STATE);
        AdrenoRasterStatus st = adreno_raster_draw_caps(&g5_ops, f, &limits,
                                      ADRENO_RASTER_CAP_G6_ALL, &r);
        if (st != ADRENO_RASTER_COMPLETE) {
            printf("reg %x\n", r.fault_register);
        }
        CHECK(st == ADRENO_RASTER_COMPLETE);
        CHECK(!memcmp(f->color, want[blend], 8));
        free(f);
    }
    printf("PASS test_g6_rgba16f\n");
}

/* A draw without a color output changes the depth buffer and nothing else. */
static void test_g6_no_color_output(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;
    for (unsigned count = 0; count < 2; count++) {
        Fixture *f = make_fixture(0.25f);
        const uint64_t fs[] = { END };
        pack_words(f->fs, fs, 1);
        f->reg[0x8871] = 0x07; /* LESS + test + write */
        f->reg[0x8114] = 1;
        f->reg[0x880d] = f->reg[0xa98b] = 0;
        f->reg[0x880c] = f->reg[0xa98d] = count;
        memset(f->color, 0x33, sizeof(f->color));
        for (unsigned i = 0; i < 16; i++) {
            u32_le(f->depth + i / 4 * 64 + i % 4 * 4, f32_bits(0.5f));
        }
        CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits,
                                      ADRENO_RASTER_CAP_G5_ALL, &r) ==
              ADRENO_RASTER_UNSUPPORTED_STATE);
        CHECK(r.fault_register == (count ? 0x880d : 0x880c));
        CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits,
                                      ADRENO_RASTER_CAP_G6_ALL, &r) ==
              ADRENO_RASTER_COMPLETE);
        CHECK(r.fragments_completed == 16 && !r.color_bytes_written);
        for (unsigned i = 0; i < 16; i++) {
            CHECK(rd_u32(f->depth + i / 4 * 64 + i % 4 * 4) == f32_bits(0.25f));
            CHECK(rd_u32(f->color + i / 4 * 64 + i % 4 * 4) == 0x33333333);
        }
        free(f);
    }
}

static void test_g6_narrow_exports(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;
    const uint32_t caps = ADRENO_RASTER_CAP_G6_ALL;
    Fixture *f = make_fixture(0.5f);
    const uint64_t fs[] = {
        mov_f32_imm(8, 1.0f), mov_f32_imm(9, 0.5f),
        mov_f32_imm(10, 0.0f), mov_f32_imm(11, 1.0f),
        mov_f32_imm(13, 0.25f), mov_f32_imm(14, -2.0f),
        mov_f32_imm(15, 0.5f), END,
    };
    pack_words(f->fs, fs, 8);
    f->reg[0xa980] = 0x81100200;
    f->reg[0x880c] = f->reg[0xa98d] = 2;
    f->reg[0x880d] = f->reg[0xa98b] = 0xff;
    f->reg[0xa98f] = 13;
    f->reg[0xa997] = 0x45;
    f->reg[0x8828] = 2u << 7;
    f->reg[0x882a] = 0x345;
    f->reg[0x882b] = 4;
    f->reg[0x882c] = 64;
    set_va(f, 0x882d, MIP_DATA_VA);
    f->region[4].writable = true;
    memset(f->mip_data, 0x55, sizeof(f->mip_data));
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, caps, &r) ==
          ADRENO_RASTER_COMPLETE);
    CHECK(r.fragments_completed == 16 && r.color_bytes_written == 128);
    CHECK(rd_u32(f->color) == 0xff0080ff);
    CHECK(rd_u32(f->mip_data) == 0xc0005555);
    f->reg[0xa98f] = 15;
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, caps, &r) ==
          ADRENO_RASTER_IR3_FAULT);
    CHECK(r.ir3_status == ADRENO_IR3_BAD_REGISTER &&
          r.stage == ADRENO_RASTER_COLOR_WRITE && r.color_bytes_written == 4);
    free(f);
    f = make_fixture(0.5f);
    pack_words(f->fs, fs, 8);
    f->reg[0xa980] = 0x81100200;
    f->reg[0x8822] = f->reg[0xa996] = 0x03;
    f->reg[0xa98e] = 15;
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, caps, &r) ==
          ADRENO_RASTER_COMPLETE);
    CHECK(f->color[0] == 128 && r.color_bytes_written == 16);
    f->reg[0x8820] = 0x783;
    f->reg[0x8865] |= 1;
    f->reg[0xa989] |= 1;
    f->reg[0x8821] = 0x01010101;
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, caps, &r) ==
          ADRENO_RASTER_COMPLETE);
    CHECK(f->color[0] == 255);
    f->reg[0x8821] = 6;
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, caps, &r) ==
          ADRENO_RASTER_IR3_FAULT);
    CHECK(r.ir3_status == ADRENO_IR3_BAD_REGISTER && !r.color_bytes_written);
    f->reg[0xa98e] = 8;
    const uint64_t blend_fs[] = {
        mov_f32_imm(8, 0.5f), mov_f32_imm(9, NAN),
        mov_f32_imm(11, 0.25f), END,
    };
    pack_words(f->fs, blend_fs, 4);
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, caps, &r) ==
          ADRENO_RASTER_COMPLETE);
    CHECK(f->color[0] == 32);
    free(f);
    printf("PASS test_g6_narrow_exports\n");
}

static void test_g6_r16f(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;
    const uint32_t caps = ADRENO_RASTER_CAP_G6_ALL;
    Fixture *f = make_fixture(0.5f);
    const uint64_t fs[] = { mov_f32_imm(15, -2.0f), END };
    pack_words(f->fs, fs, 2);
    f->reg[0xa980] = 0x81100200;
    f->reg[0xa98e] = 15; /* Last available scalar. */
    f->reg[0x8822] = 0x317;
    f->reg[0xa996] = 0x17;
    f->reg[0x8823] = 4;
    f->reg[0x8824] = 64;
    set_va(f, 0x8825, MIP_DATA_VA);
    f->region[4].writable = true;
    memset(f->mip_data, 0x55, sizeof(f->mip_data));
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits,
                                  ADRENO_RASTER_CAP_G5_ALL, &r) ==
          ADRENO_RASTER_UNSUPPORTED_STATE);
    CHECK(r.fault_register == 0x8822 && !r.color_bytes_written);
    f->reg[0x8822] |= 1u << 13;
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, caps, &r) ==
          ADRENO_RASTER_UNSUPPORTED_STATE);
    CHECK(r.fault_register == 0x8822 && !r.color_bytes_written);
    f->reg[0x8822] = 0x317;
    f->reg[0xa996] = 0x45;
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, caps, &r) ==
          ADRENO_RASTER_UNSUPPORTED_STATE);
    CHECK(r.fault_register == 0xa996 && !r.color_bytes_written);
    f->reg[0xa996] = 0x17;
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, caps, &r) ==
          ADRENO_RASTER_COMPLETE);
    CHECK(r.fragments_completed == 16 && r.color_bytes_written == 32);
    for (unsigned i = 0; i < 32; i += 4) {
        CHECK(rd_u32(f->mip_data + i) == 0xc000c000); /* -2.0 */
    }
    CHECK(rd_u32(f->mip_data + 32) == 0x55555555);

    /* Blend ONE + ONE over a half-float fast clear. Only the first
     * 16x4 compression block of the 32x4 tile may be materialized. */
    f->reg[0x8801] = 1u << 16;
    f->reg[0x8905] = 1u | (1u << 11);
    set_va(f, 0x8903, BINDLESS_VA);
    f->region[3].writable = true;
    f->bindless[0] = f->bindless[1] = 0xfe;
    f->reg[0x8820] = 0x783;
    f->reg[0x8821] = 0x01010101;
    f->reg[0x8865] |= 1;
    f->reg[0xa989] |= 1;
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, caps, &r) ==
          ADRENO_RASTER_COMPLETE);
    CHECK(r.ubwc_fast_clears == 1 && r.color_bytes_written == 32);
    CHECK(!f->bindless[0] && f->bindless[1] == 0xfe);
    for (unsigned i = 0; i < 256; i += 4) {
        uint32_t want = i < 32 ? 0xbc00bc00 : i < 128 ? 0x3c003c00 : 0x55555555;
        CHECK(rd_u32(f->mip_data + i) == want);
    }
    free(f);
    printf("PASS test_g6_r16f\n");
}

static void test_g6_r16f_sample(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;
    const uint32_t caps = ADRENO_RASTER_CAP_G6_ALL;
    Fixture *f = make_fixture(0.5f);
    /* Put the descriptor table beyond the first macrotile. */
    uint8_t *table = f->mip_data + 4096;
    uint8_t *tc = table + 32 * 64;
    const uint32_t fmt = (0x17u << 22) | (0x688u << 4) | 3u;
    const uint32_t layout = (1u << 29) | (256u << 7) | 2u;
    const uint64_t samb = UINT64_C(0xa108810ef400080b);
    uint64_t fs[] = {
        UINT64_C(0x204880f500000101), /* mova1: base 1, texture 32 */
        mov_f32_imm(4, 0), mov_f32_imm(5, 0), mov_f32_imm(6, 0),
        mov_u32_imm(7, 0x38000000), /* hr3.w = 0.5 */
        samb, END, /* samb.base1 (f16)(x)hr3.z, r1.y, r1.x, s#160, a1.x */
    };

    set_va(f, 0xab12, (MIP_DATA_VA + 4096) | 3u);
    u32_le(table + 160 * 64, (1u << 5) | (1u << 8)); /* nearest, clamp */
    u32_le(tc, fmt);
    u32_le(tc + 4, 64u | (4u << 15));
    u32_le(tc + 8, layout);
    u32_le(tc + 12, 1u << 28);
    u32_le(tc + 16, (uint32_t)MIP_DATA_VA);
    u32_le(tc + 20, (MIP_DATA_VA >> 32) | (1u << 17));
    u32_le(tc + 28, (uint32_t)BINDLESS_VA);
    u32_le(tc + 32, BINDLESS_VA >> 32);
    u32_le(tc + 40, 1);
    f->reg[0xa98e] = 0x10e; /* export hr3.zw */
    f->reg[0x8822] = f->reg[0xa996] = 0x45;
    u32_le(f->mip_data, 0xc000); /* -2 */
    f->bindless[1] = 0xfe; /* second half of the same tile is cleared to 1 */
    u32_le(f->mip_data + 7 * 256, 0x3400); /* x = 32, next tile */
    const uint32_t want[] = { 0x3800c000, 0x38003c00, 0x38003400 };
    for (unsigned i = 0; i < 3; i++) {
        fs[2] = mov_f32_imm(5, (16 * i + 0.5f) / 64);
        pack_words(f->fs, fs, 7);
        CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, caps, &r) ==
              ADRENO_RASTER_COMPLETE);
        CHECK(r.fragments_completed == 16 && rd_u32(f->color) == want[i]);
        CHECK(r.ubwc_fast_clears == (i == 1 ? 16u : 0u));
    }

    /* A four-component sample supplies zero for G/B and one for A. */
    fs[5] = samb | (UINT64_C(14) << 40);
    f->reg[0x8822] = f->reg[0xa996] = 0x62;
    f->reg[0x8823] = 2;
    pack_words(f->fs, fs, 7);
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, caps, &r) ==
          ADRENO_RASTER_COMPLETE);
    CHECK(rd_u32(f->color) == 0x3400 && rd_u32(f->color + 4) == 0x3c000000);

    const uint32_t invalid[][3] = {
        { fmt | 4, layout }, { fmt | (1u << 16), layout },
        { fmt, (1u << 29) | (128u << 7) }, /* unaligned pitch */
        { fmt, (1u << 29) | (64u << 7) },  /* short row */
        { (0x0fu << 22) | 3, layout }, /* split RG8 */
        { fmt, layout, 2 }, /* integer result */
    };
    for (unsigned i = 0; i < sizeof(invalid) / sizeof(invalid[0]); i++) {
        u32_le(tc, invalid[i][0]);
        u32_le(tc + 8, invalid[i][1]);
        fs[5] = samb | ((uint64_t)invalid[i][2] << 44);
        pack_words(f->fs, fs, 7);
        CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, caps, &r) ==
              ADRENO_RASTER_IR3_FAULT);
        CHECK(r.ir3_status == ADRENO_IR3_UNSUPPORTED && !r.color_bytes_written &&
              r.fault_instruction == fs[5]);
    }
    free(f);
    printf("PASS test_g6_r16f_sample\n");
}

/* ---------- G6: a sample that is ready when the fragment shader starts ---------- */
static void test_g6_prefetch(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;
    uint8_t shown[2][512];

    for (unsigned prefetch = 0; prefetch < 2; prefetch++) {
        Fixture *f = make_fixture(0.5f);
        uint8_t *tc = f->bindless + 64;
        const uint64_t in_shader[] = {
            BARY_UV, enc_cat5_bindless(ADRENO_IR3_TEX_SAM, 1, 0xf, 8, 6, 2,
                                       1u << 4, 4, 0, true), END,
        };
        const uint64_t before[] = { END };

        for (unsigned i = 0; i < 256; i++) {
            f->mip_data[i] = i * 7;
        }
        f->reg[0xab04] = 0x103;
        set_va(f, 0xab14, BINDLESS_VA | 3u);
        u32_le(f->bindless, (1u << 5) | (1u << 8)); /* nearest, clamp */
        u32_le(tc, (0x688u << 4) | (0x30u << 22));
        u32_le(tc + 4, 4u | (4u << 15));
        u32_le(tc + 8, (64u << 7) | (1u << 29));
        u32_le(tc + 16, (uint32_t)(MIP_DATA_VA & ~UINT64_C(0x1f)));
        u32_le(tc + 20, (uint32_t)((MIP_DATA_VA >> 32) & 0x1ffffu) | (1u << 17));
        if (prefetch) {
            pack_words(f->fs, before, 1);
            f->reg[0xa99e] = 1;
            /* SAM, bindless base 2, all components to r2.x, input 0 */
            f->reg[0xa99f] = 1u << 29 | 1u << 28 | 15u << 22 | 8u << 16 |
                             2u << 11 | 2u << 7;
            f->reg[0xa9a3] = 1u << 16; /* texture 1, sampler 0 */
        } else {
            pack_words(f->fs, in_shader, 3);
        }
        CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits,
                                      ADRENO_RASTER_CAP_G6_ALL, &r) ==
              ADRENO_RASTER_COMPLETE);
        CHECK(r.bindless_samples == 16);
        memcpy(shown[prefetch], f->color, 512);
        if (prefetch) {
            /* The linear pair in r0.x, the perspective one behind it. */
            f->reg[0x8005] |= 8;
            f->reg[0x8809] |= 8;
            f->reg[0xb984] = 0xfcfc0002;
            memset(f->color, 0, 512);
            CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits,
                                          ADRENO_RASTER_CAP_G6_ALL, &r) ==
                  ADRENO_RASTER_COMPLETE);
            CHECK(!memcmp(shown[prefetch], f->color, 512));
            f->reg[0xb984] = 0xfcfc0402; /* neither is there */
            CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits,
                                          ADRENO_RASTER_CAP_G6_ALL, &r) ==
                  ADRENO_RASTER_UNSUPPORTED_STATE);
            CHECK(r.fault_register == 0xa99e);
            f->reg[0xb984] = 0xfcfc0002;
            f->reg[0xa99f] |= 1u << 27;
            CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits,
                                          ADRENO_RASTER_CAP_G6_ALL, &r) ==
                  ADRENO_RASTER_UNSUPPORTED_STATE);
            CHECK(r.fault_register == 0xa99f);
        }
        free(f);
    }
    CHECK(!memcmp(shown[0], shown[1], 512));
    CHECK(memcmp(shown[0], shown[0] + 4, 4)); /* not one flat color */
    printf("PASS test_g6_prefetch\n");
}

/* FMT6_A8_UNORM: the one byte is alpha, the colours are zero. */
static void test_g6_a8(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;
    Fixture *f = make_fixture(0.5f);
    uint8_t *tc = f->bindless + 64;
    const uint64_t fs[] = {
        BARY_UV, enc_cat5_bindless(ADRENO_IR3_TEX_SAM, 1, 0xf, 8, 6, 2,
                                   1u << 4, 4, 0, true), END,
    };

    memset(f->mip_data, 85, sizeof(f->mip_data));
    set_va(f, 0xab14, BINDLESS_VA | 3u);
    u32_le(f->bindless, (1u << 5) | (1u << 8)); /* nearest, clamp */
    u32_le(tc, (0x688u << 4) | (0x02u << 22));
    u32_le(tc + 4, 4u | (4u << 15));
    u32_le(tc + 8, (64u << 7) | (1u << 29));
    u32_le(tc + 16, (uint32_t)(MIP_DATA_VA & ~UINT64_C(0x1f)));
    u32_le(tc + 20, (uint32_t)((MIP_DATA_VA >> 32) & 0x1ffffu) | (1u << 17));
    pack_words(f->fs, fs, 3);
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits,
                                  ADRENO_RASTER_CAP_G6_ALL,
                                  &r) == ADRENO_RASTER_COMPLETE);
    CHECK(f->color[0] == 0 && f->color[1] == 0 && f->color[2] == 0 &&
          f->color[3] == 85);

    /* A 4x4 draw samples the centres of 8x8 squares in a 32x32 texture.
     * (4,4) is byte 144, (4,28) is in physical tile 5. */
    memset(f->mip_data, 0, sizeof(f->mip_data));
    f->mip_data[144] = 17;
    f->mip_data[176] = 29;
    f->mip_data[5 * 256 + 144] = 93;
    u32_le(tc, 3u | (0x688u << 4) | (0x02u << 22));
    u32_le(tc + 4, 32u | (32u << 15));
    u32_le(tc + 8, 1u | (128u << 7) | (1u << 29));
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, ADRENO_RASTER_CAP_G6_ALL,
                                  &r) == ADRENO_RASTER_COMPLETE);
    CHECK(f->color[3] == 17 && f->color[7] == 29 && f->color[3 * 64 + 3] == 93);

    /* The same bytes as R8, rendered into a tiled R8 target. */
    u32_le(tc, 3u | (0x688u << 4) | (0x03u << 22));
    f->reg[0x8822] = 0x303;
    f->reg[0xa996] = 3;
    f->reg[0x8823] = 2;
    f->reg[0x8824] = 64;
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, ADRENO_RASTER_CAP_G5_ALL,
                                  &r) == ADRENO_RASTER_UNSUPPORTED_STATE);
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, ADRENO_RASTER_CAP_G6_ALL,
                                  &r) == ADRENO_RASTER_COMPLETE);
    CHECK(f->color[0] == 17 && f->color[1] == 29 && f->color[10] == 93);
    f->reg[0x8801] = 1;
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, ADRENO_RASTER_CAP_G6_ALL,
                                  &r) == ADRENO_RASTER_UNSUPPORTED_STATE);
    f->reg[0x8801] = 0;
    u32_le(tc + 12, 1u << 28);
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits, ADRENO_RASTER_CAP_G6_ALL,
                                  &r) == ADRENO_RASTER_IR3_FAULT);
    free(f);
    printf("PASS test_g6_a8\n");
}


/* FMT6_16_16_16_16_UNORM (0x60): linear sampling and UBWC 0xfe fast-clear. */
static void test_g6_rgba16_unorm(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;
    Fixture *f = make_fixture(0.5f);
    uint8_t *tc = f->bindless + 64;
    const uint64_t fs[] = {
        BARY_UV, enc_cat5_bindless(ADRENO_IR3_TEX_SAM, 1, 0xf, 8, 6, 2,
                                   1u << 4, 4, 0, true), END,
    };

    /* 4x4 RGBA16_UNORM texels: R=0xffff, G=0x8000, B=0x4000, A=0xffff. */
    for (unsigned y = 0; y < 4; y++) {
        for (unsigned x = 0; x < 4; x++) {
            uint8_t *t = f->mip_data + y * 64 + x * 8;
            t[0] = 0xff; t[1] = 0xff;
            t[2] = 0x00; t[3] = 0x80;
            t[4] = 0x00; t[5] = 0x40;
            t[6] = 0xff; t[7] = 0xff;
        }
    }
    set_va(f, 0xab14, BINDLESS_VA | 3u);
    u32_le(f->bindless, (1u << 5) | (1u << 8)); /* nearest, clamp */
    u32_le(tc, (0x688u << 4) | (0x60u << 22));
    u32_le(tc + 4, 4u | (4u << 15));
    u32_le(tc + 8, (64u << 7) | (1u << 29));
    u32_le(tc + 16, (uint32_t)(MIP_DATA_VA & ~UINT64_C(0x1f)));
    u32_le(tc + 20, (uint32_t)((MIP_DATA_VA >> 32) & 0x1ffffu) | (1u << 17));
    pack_words(f->fs, fs, 3);

    /* Requires ADRENO_RASTER_CAP_DRIVER_STATE (part of G6_ALL, not G5_ALL). */
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits,
                                  ADRENO_RASTER_CAP_G5_ALL,
                                  &r) == ADRENO_RASTER_IR3_FAULT);
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits,
                                  ADRENO_RASTER_CAP_G6_ALL,
                                  &r) == ADRENO_RASTER_COMPLETE);
    CHECK(f->color[0] == 255 && f->color[1] == 128 &&
          f->color[2] == 64 && f->color[3] == 255);

    /* UBWC 0xfe fast-clear on FMT6_16_16_16_16_UNORM samples as (1,1,1,1). */
    memset(f->mip_data, 0x00, 64); /* zeroed pixel data ignored by 0xfe flag */
    memset(f->mip_data + 1024, 0xfe, 64); /* UBWC flag plane */
    u32_le(tc, (0x688u << 4) | 3u | (0x60u << 22)); /* TILE6_3 */
    u32_le(tc + 12, 1u << 28); /* UBWC */
    u32_le(tc + 28, (uint32_t)((MIP_DATA_VA + 1024) & ~UINT64_C(0x1f)));
    u32_le(tc + 32, (uint32_t)(((MIP_DATA_VA + 1024) >> 32) & 0x1ffffu));
    u32_le(tc + 40, 1u); /* flag pitch = 64 bytes */
    memset(f->color, 0, sizeof(f->color));
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits,
                                  ADRENO_RASTER_CAP_G6_ALL,
                                  &r) == ADRENO_RASTER_COMPLETE);
    CHECK(r.ubwc_fast_clears > 0);
    CHECK(f->color[0] == 255 && f->color[1] == 255 &&
          f->color[2] == 255 && f->color[3] == 255);

    free(f);
    printf("PASS test_g6_rgba16_unorm\n");
}

/* Colour (du/dx, u, v, 1): the four pixels of a quad share one run of it. */
static void test_g6_quads(void)
{
    uint8_t seen[2];
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;
    Fixture *f = make_fixture(0.5f);
    const uint64_t fs[] = {
        (BARY_UV & ~(UINT64_C(0xff) << 32)) | UINT64_C(9) << 32,
        mov_f32_imm(11, 1.0f),
        /* dsxpp.1(.p) r2.x, r2.y */
        UINT64_C(0xa600110800000000) | 9 << 1 | 1,
        UINT64_C(0xa620110800000000) | 9 << 1 | 1, END,
    };

    set_va(f, 0xab14, BINDLESS_VA | 3u);
    pack_words(f->fs, fs, 5);
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits,
                                  ADRENO_RASTER_CAP_G6_ALL,
                                  &r) == ADRENO_RASTER_COMPLETE);
    for (unsigned y = 0; y < 4; y++) {
        for (unsigned x = 0; x < 4; x++) {
            const uint8_t *c = f->color + y * 64 + x * 4;
            CHECK(abs(c[0] - 64) <= 1 && abs(c[1] - (int)(64 * x + 32)) <= 1 &&
                  abs(c[2] - (int)(64 * y + 32)) <= 1 && c[3] == 255);
        }
    }

    /* The side of the triangle, a half register: cov.u16f32 r2.y, hr6.x */
    const uint64_t side[] = {
        BARY_UV, mov_f32_imm(8, 0), UINT64_C(0x2008400900000018),
        mov_f32_imm(10, 0), mov_f32_imm(11, 1.0f), END,
    };
    pack_words(f->fs, side, 6);
    f->reg[0x8005] |= 0x408;
    f->reg[0x8809] |= 8;
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits,
                                  ADRENO_RASTER_CAP_G6_ALL,
                                  &r) == ADRENO_RASTER_UNSUPPORTED_STATE);
    f->reg[0x880a] = 4;
    f->reg[0xb983] = 0xfcfcfc18;
    for (unsigned i = 0; i < 2; i++) {
        CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits,
                                      ADRENO_RASTER_CAP_G6_ALL,
                                      &r) == ADRENO_RASTER_COMPLETE);
        seen[i] = f->color[1];
        CHECK(!f->color[0] && f->color[3] == 255);
        f->reg[0x8090] ^= 4; /* FRONT_CW */
    }
    CHECK(seen[0] + seen[1] == 255 && (!seen[0] || !seen[1]));
    free(f);
    printf("PASS test_g6_quads\n");
}

/*
 * SAM and SAMB take the level from the gradient. The square of 4x4 pixels shows
 * all of a texture with 8x4 texels: 2 texels for a pixel along x, 1 along y.
 */
static void test_g6_implicit_lod(void)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;
    Fixture *f = make_fixture(0.5f);
    static const struct {
        unsigned op, samp; float bias; unsigned level;
    } cases[] = {
        { ADRENO_IR3_TEX_SAM, 1u << 3 | 1u << 1, 0, 1 },
        { ADRENO_IR3_TEX_SAMB, 1u << 3 | 1u << 1, 1, 2 },
        { ADRENO_IR3_TEX_SAMB, 1u << 3 | 1u << 1, -1, 0 },
        /* Anisotropic 2:1, two taps of level 0 */
        { ADRENO_IR3_TEX_SAM, 2u << 3 | 2u << 1 | 1u << 14, 0, 0 },
    };

    /* Level n has the red value 50 * (n + 1). */
    for (unsigned y = 0; y < 7; y++) {
        for (unsigned x = 0; x < 8; x++) {
            uint8_t *p = f->mip_data + y * 64 + x * 4;
            p[0] = y < 4 ? 50 : y < 6 ? 100 : 150;
            p[3] = 255;
        }
    }
    set_mip_descriptor(f, 8, 4, 64, 2, 0, false);
    set_va(f, 0xab14, BINDLESS_VA | 3u);
    for (unsigned k = 0; k < sizeof(cases) / sizeof(cases[0]); k++) {
        const uint64_t fs[] = {
            BARY_UV, mov_f32_imm(6, cases[k].bias),
            enc_cat5_bindless(cases[k].op, 1, 0xf, 8, 6, 2, 1u << 4, 4,
                              cases[k].op == ADRENO_IR3_TEX_SAMB ? 6 : 0, true),
            END,
        };
        u32_le(f->bindless, cases[k].samp | 1u << 5 | 1u << 8);
        u32_le(f->bindless + 4, 512u << 8);
        pack_words(f->fs, fs, 4);
        CHECK(adreno_raster_draw_caps(&g5_ops, f, &limits,
                                      ADRENO_RASTER_CAP_G6_ALL,
                                      &r) == ADRENO_RASTER_COMPLETE);
        for (unsigned i = 0; i < 16; i++) {
            CHECK(f->color[i / 4 * 64 + i % 4 * 4] == 50 * (cases[k].level + 1));
        }
    }
    free(f);
    printf("PASS test_g6_implicit_lod\n");
}

static uint8_t *probe_ram(void *opaque, uint64_t page, bool write,
                          const uint8_t *tables[4])
{
    Fixture *f = opaque;
    (void)tables;
    for (unsigned i = 0; i < 7; i++) {
        Region *r = &f->region[i];
        if (page >= r->base && r->size >= 4096 &&
            page - r->base <= r->size - 4096 && r->readable &&
            (!write || r->writable)) {
            return r->data + (page - r->base);
        }
    }
    return NULL;
}

static unsigned parallel_for_calls;
static unsigned parallel_for_last_count;

static bool band_constants(void *opaque, unsigned block, const uint32_t **words,
                           const uint8_t **valid, size_t *capacity)
{
    static const uint32_t initial[16];
    static const uint8_t defined[16];

    (void)opaque;
    *words = initial;
    *valid = defined;
    *capacity = 16;
    return block == 12;
}

static void reverse_parallel_for(void *opaque, unsigned count,
                                 void (*fn)(void *ctx, unsigned index),
                                 void *ctx)
{
    (void)opaque;
    parallel_for_calls++;
    parallel_for_last_count = count;
    for (unsigned i = count; i-- > 0; ) {
        fn(ctx, i);
    }
}

/*
 * Verify 16-row parallel band rasterization matches sequential execution
 * bit-for-bit across a 64x64 viewport (4 bands) and deterministically reports
 * the lowest band index fault even when bands execute in reverse order.
 */
static void test_parallel_bands(void)
{
    static const AdrenoSPOps par_ops = {
        .read_reg = read_reg_cb,
        .read_gpu = read_gpu_cb,
        .write_gpu = write_gpu_cb,
        .probe_ram = probe_ram,
        .parallel_for = reverse_parallel_for,
    };
    const AdrenoRasterLimits big_limits = {
        .max_shader_bytes = 4096,
        .max_vertices = 16,
        .max_samples = 64 * 64 * 2,
        .max_fragments = 64 * 64 * 2,
        .instruction_budget = 1000000,
    };
    const size_t fb_bytes = 64u * 256u;
    uint8_t *ref_fb = calloc(1, fb_bytes + 4096);
    uint8_t *par_fb = calloc(1, fb_bytes + 4096);
    CHECK(ref_fb && par_fb);

    Fixture *f = make_fixture(0.5f);
    /* Expand viewport/scissor/MRT0 to 64x64 RGBA8 (256B pitch, 16KiB array). */
    f->reg[0x8823] = 256u >> 6;
    f->reg[0x8824] = (uint32_t)(fb_bytes >> 6);
    f->reg[0x80b1] = 0x003f003fu;
    f->reg[0x80d1] = 0x003f003fu;
    f->reg[0x80f1] = 0x003f003fu;
    const float vp[6] = { 32.0f, 32.0f, 32.0f, 32.0f, 0.0f, 1.0f };
    for (unsigned i = 0; i < 6; i++) {
        f->reg[0x8010 + i] = f32_bits(vp[i]);
    }
    /* FS outputs interpolated UV in r1.xy plus (0.25, 1.0) in r1.zw. */
    const uint64_t fs_uv[] = {
        BARY_UV,
        mov_f32_imm(6, 0.25f),
        mov_f32_imm(7, 1.0f),
        END,
    };
    pack_words(f->fs, fs_uv, 4);
    f->reg[0xa98e] = 4u; /* export r1.xyzw */

    f->region[5] = (Region){ COLOR_VA, ref_fb, fb_bytes, true, true };
    AdrenoRasterResult r_seq, r_par;
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &big_limits,
                                  ADRENO_RASTER_CAP_G6_ALL,
                                  &r_seq) == ADRENO_RASTER_COMPLETE);
    CHECK(r_seq.fragments_completed == 64 * 64);

    /* Without the quads of CAP_DRIVER_STATE each pixel runs by itself. Pixels
     * of one batch take both ways of a branch here, and a part of them ends. */
    AdrenoSPOps with_constants = g5_ops;
    with_constants.shader_constants = band_constants; /* or nothing is decoded */
    f->reg[0xbb10] = 0x101;
    const uint64_t ways[] = {
        BARY_UV, mov_f32_imm(7, 1.0f),
        UINT64_C(0x40b000f828010004), /* cmps.f.lt p0.x, r1.x, 0.5 */
        UINT64_C(0x0080000000000003), /* br p0.x, +3 */
        mov_f32_imm(6, 0.25f),
        UINT64_C(0x0100000000000002), /* jump +2 */
        mov_f32_imm(6, 0.75f),
        UINT64_C(0x40b000f828010005), /* the same of r1.y */
        enc_cat0_kill(0, false),
        mov_f32_imm(4, 0.5f), END,
    };
    pack_words(f->fs, ways, sizeof(ways) / sizeof(ways[0]));
    memset(ref_fb, 0x21, fb_bytes);
    CHECK(adreno_raster_draw_caps(&with_constants, f, &big_limits, ADRENO_RASTER_CAP_G5_ALL,
                                  &r_par) == ADRENO_RASTER_COMPLETE);
    CHECK(r_par.fragments_killed > 1000 && r_par.fragments_completed > 1000);
    f->region[5] = (Region){ COLOR_VA, par_fb, fb_bytes, true, true };
    memset(par_fb, 0x21, fb_bytes);
    AdrenoRasterResult r_ways;
    CHECK(adreno_raster_draw_caps(&with_constants, f, &big_limits, ADRENO_RASTER_CAP_G6_ALL,
                                  &r_ways) == ADRENO_RASTER_COMPLETE);
    CHECK(!memcmp(&r_ways, &r_par, sizeof(r_par)));
    CHECK(!memcmp(ref_fb, par_fb, fb_bytes));
    f->reg[0xbb10] = 0x100;
    pack_words(f->fs, fs_uv, 4);
    f->region[5] = (Region){ COLOR_VA, ref_fb, fb_bytes, true, true };
    CHECK(adreno_raster_draw_caps(&g5_ops, f, &big_limits, ADRENO_RASTER_CAP_G6_ALL,
                                  &r_ways) == ADRENO_RASTER_COMPLETE);

    parallel_for_calls = 0;
    parallel_for_last_count = 0;
    f->region[5] = (Region){ COLOR_VA, par_fb, fb_bytes, true, true };
    CHECK(adreno_raster_draw_caps(&par_ops, f, &big_limits,
                                  ADRENO_RASTER_CAP_G6_ALL,
                                  &r_par) == ADRENO_RASTER_COMPLETE);
    CHECK(parallel_for_calls == 2); /* 2 triangles in quad */
    CHECK(parallel_for_last_count == 4); /* 64 rows / 16 rows per band */
    CHECK(memcmp(ref_fb, par_fb, fb_bytes) == 0);
    CHECK(r_par.samples_tested == r_seq.samples_tested);
    CHECK(r_par.fragments_attempted == r_seq.fragments_attempted);
    CHECK(r_par.fragments_completed == r_seq.fragments_completed);
    CHECK(r_par.instructions == r_seq.instructions);
    CHECK(r_par.color_bytes_written == r_seq.color_bytes_written);

    /* Blend with the bands' borders inside pages: neighbours read and write
     * different lines of a page, which must not send the draw to the ordered
     * path. Only that path calls write_gpu. */
    set_va(f, 0x8825, COLOR_VA + 2048);
    f->reg[0x8820] = 0x783;
    f->reg[0x8821] = 0x01010101; /* ONE + ONE */
    f->reg[0x8865] |= 1;
    f->reg[0xa989] |= 1;
    for (unsigned pass = 0; pass < 2; pass++) {
        uint8_t *fb = pass ? par_fb : ref_fb;
        memset(fb, 0x21, fb_bytes + 4096);
        f->region[5] = (Region){ COLOR_VA, fb, fb_bytes + 4096, true, true };
        ordered_writes = 0;
        CHECK(adreno_raster_draw_caps(pass ? &par_ops : &g5_ops, f, &big_limits,
                                      ADRENO_RASTER_CAP_G6_ALL,
                                      pass ? &r_par : &r_seq) ==
              ADRENO_RASTER_COMPLETE);
        CHECK((ordered_writes == 0) == (pass == 1));
    }
    CHECK(!memcmp(&r_seq, &r_par, sizeof(r_seq)));
    CHECK(!memcmp(ref_fb, par_fb, fb_bytes + 4096));
    set_va(f, 0x8825, COLOR_VA);
    f->reg[0x8820] = 0x780;
    f->reg[0x8865] &= ~1u;
    f->reg[0xa989] &= ~1u;

    /* Neither a tight draw limit nor a hole may commit a later band. */
    for (unsigned i = 0; i < 5; i++) {
        AdrenoRasterLimits bounded = big_limits;
        AdrenoRasterStatus expected = ADRENO_RASTER_RESOURCE_LIMIT;
        if (i == 0) {
            bounded.max_fragments = 4;
        } else if (i == 1) {
            bounded.max_samples = 4096 + 73;
        } else if (i == 2) {
            bounded.instruction_budget = 101;
        } else {
            expected = ADRENO_RASTER_MEMORY_FAULT;
        }
        parallel_for_calls = 0;
        for (unsigned pass = 0; pass < 2; pass++) {
            uint8_t *fb = pass ? par_fb : ref_fb;
            memset(fb, 0xa5, fb_bytes);
            f->region[5] = (Region){ COLOR_VA, fb, i >= 3 ? 20 * 256 : fb_bytes,
                                     true, true };
            if (i == 4) {
                f->region[6] = (Region){ COLOR_VA + 8192, fb + 8192, 8192,
                                         true, true };
            }
            CHECK(adreno_raster_draw_caps(pass ? &par_ops : &g5_ops, f,
                                          &bounded, ADRENO_RASTER_CAP_G6_ALL,
                                          pass ? &r_par : &r_seq) == expected);
        }
        CHECK(memcmp(&r_seq, &r_par, sizeof(r_seq)) == 0);
        CHECK(memcmp(ref_fb, par_fb, fb_bytes) == 0);
        if (i == 0) {
            CHECK(r_par.fragments_attempted == 4 && r_par.fragments_completed == 4);
            CHECK(r_par.color_bytes_written == 16);
        } else if (i >= 3) {
            CHECK(r_par.fragments_completed == 1070 && r_par.fault_y == 20);
            CHECK(r_par.fault_address == COLOR_VA + 20 * 256);
        }
    }

    /* Unbound IBO. STIB must never dispatch, while LDIB may speculate and
     * then report the same ordered descriptor failure as the serial path. */
    for (unsigned store = 0; store < 2; store++) {
        const uint64_t ibo[] = { store ? UINT64_C(0xc026000300674100) :
                                         UINT64_C(0xc026000300618100), END };
        pack_words(f->fs, ibo, 2);
        parallel_for_calls = 0;
        CHECK(adreno_raster_draw_caps(&par_ops, f, &big_limits,
                                      ADRENO_RASTER_CAP_G6_ALL,
                                      &r_par) == ADRENO_RASTER_IR3_FAULT);
        CHECK(parallel_for_calls == (store ? 0u : 1u));
        CHECK(!r_par.color_bytes_written && !r_par.shader_bytes_written);
    }

    /* A wide 16-row strip, a preamble STC and a two-iteration loop. A
     * partially exhausted budget must expose exactly the serial prefix. */
    const uint64_t loop[] = {
        UINT64_C(0x0382000000000004), /* shps +4 */
        mov_f32_imm(0, 0.25f),
        UINT64_C(0xc706000001800000), /* stc.u32 c[0], r0.x, 1 */
        UINT64_C(0x1402100000000000), /* shpe */
        mov_u32_imm(4, 0),
        UINT64_C(0x4210000420010004), /* add.u r1.x, r1.x, 1 */
        UINT64_C(0x42b400f820010004), /* cmps.s.eq p0.x, r1.x, 1 */
        UINT64_C(0x00800000fffffffe), /* br p0.x, -2 */
        BARY_UV,
        UINT64_C(0x4210000620001000), /* add.u r1.z, c[0], 0 */
        mov_f32_imm(7, 1.0f), END,
    };
    pack_words(f->fs, loop, sizeof(loop) / sizeof(loop[0]));
    f->reg[0xbb10] = 0x101;
    f->reg[0x8823] = 1024 >> 6;
    f->reg[0x80b1] = f->reg[0x80d1] = f->reg[0x80f1] = 0x000f00ff;
    f->reg[0x8010] = f->reg[0x8011] = f32_bits(128.0f);
    f->reg[0x8012] = f->reg[0x8013] = f32_bits(8.0f);
    AdrenoSPOps serial = g5_ops, parallel = par_ops;
    serial.shader_constants = parallel.shader_constants = band_constants;
    for (unsigned tight = 0; tight < 2; tight++) {
        AdrenoRasterLimits limits = big_limits;
        limits.instruction_budget = tight ? 20000 : 1000000;
        parallel_for_calls = 0;
        for (unsigned pass = 0; pass < 2; pass++) {
            uint8_t *fb = pass ? par_fb : ref_fb;
            memset(fb, 0xa5, fb_bytes);
            f->region[5] = (Region){ COLOR_VA, fb, fb_bytes, true, true };
            CHECK(adreno_raster_draw_caps(pass ? &parallel : &serial, f, &limits,
                                          ADRENO_RASTER_CAP_G6_ALL,
                                          pass ? &r_par : &r_seq) ==
                  (tight ? ADRENO_RASTER_RESOURCE_LIMIT : ADRENO_RASTER_COMPLETE));
        }
        CHECK(parallel_for_calls && !memcmp(&r_seq, &r_par, sizeof(r_seq)));
        CHECK(!memcmp(ref_fb, par_fb, fb_bytes));
        if (tight) {
            CHECK(r_par.instructions == limits.instruction_budget);
            CHECK(r_par.fragments_completed && r_par.fragments_completed < 4096);
        } else {
            CHECK(r_par.fragments_completed == 4096);
            CHECK(par_fb[2] == 64 && par_fb[fb_bytes - 1] == 255);
        }
    }
    free(f);
    free(ref_fb);
    free(par_fb);
    printf("PASS test_parallel_bands\n");
}

int main(void)
{
    test_g6_quads();
    test_g6_implicit_lod();
    test_g6_prefetch();
    test_g6_a8();
    test_g6_rgba16_unorm();
    test_g6_rgba16f();
    test_g6_rgb10a2();
    test_g6_narrow_exports();
    test_g6_no_color_output();
    test_g6_r16f();
    test_g6_r16f_sample();
    test_g6_bgra8_swap();
    test_depth_control_contract();
    test_blend_control_contract();
    test_g5_guards();
    test_cat0_kill_discard_and_late_z();
    test_fs_depth_export_gl_fragdepth();
    test_bindless_and_mipmaps_trilinear();
    test_mip_pitch_tiled_fallback_filter_and_lod();
    test_fragment_attempt_budget();
    test_parallel_bands();
    printf("ALL Adreno 650 3D Slice G5 standalone checks PASSED\n");
    return 0;
}
