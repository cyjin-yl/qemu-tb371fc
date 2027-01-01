/* SPDX-License-Identifier: MIT */
/* Native A6xx VFD -> VS IR3 -> coverage -> FS IR3 -> RB guest-VA memory test. */
#include "hw/display/qcom-adreno-raster.h"

#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(c) do { if (!(c)) { \
    fprintf(stderr, "%s:%d: %s\n", __func__, __LINE__, #c); abort(); \
} } while (0)
#define END UINT64_C(0x0300000000000000)
#define VS_VA UINT64_C(0x600010000)
#define FS_VA UINT64_C(0x600011000)
#define VERTEX_VA UINT64_C(0x600020000)
#define PALETTE_VA UINT64_C(0x600030000)
#define COLOR_VA UINT64_C(0x600040000)

typedef struct Region {
    uint64_t base;
    uint8_t *data;
    size_t size, writable_until;
    bool readable, writable;
} Region;

typedef struct Fixture {
    uint32_t reg[0xbc00];
    bool present[0xbc00];
    uint8_t vs[128], fs[128], vertices[96], palette[16], colors[512];
    Region region[5];
    unsigned fetches, vertex_reads, palette_reads, writes;
} Fixture;

static unsigned passed;

static void u32(uint8_t *p, uint32_t value)
{
    for (unsigned i = 0; i < 4; i++) { p[i] = value >> (i * 8); }
}

static uint32_t f32(float f)
{
    uint32_t bits;
    memcpy(&bits, &f, 4);
    return bits;
}

static void words(uint8_t *out, const uint64_t *in, size_t count)
{
    CHECK(count * 8 <= 128);
    memset(out, 0, 128);
    for (size_t i = 0; i < count; i++) {
        u32(out + i * 8, in[i]);
        u32(out + i * 8 + 4, in[i] >> 32);
    }
}

static void va_reg(Fixture *f, uint32_t reg, uint64_t va)
{
    f->reg[reg] = va;
    f->reg[reg + 1] = va >> 32;
}

static Fixture *fixture(void)
{
    Fixture *f = calloc(1, sizeof(*f));
    CHECK(f);
    memset(f->present, 1, sizeof(f->present));
    memset(f->colors, 0xa5, sizeof(f->colors));
    f->region[0] = (Region){ VS_VA, f->vs, sizeof(f->vs), 0, true, false };
    f->region[1] = (Region){ FS_VA, f->fs, sizeof(f->fs), 0, true, false };
    f->region[2] = (Region){ VERTEX_VA, f->vertices, sizeof(f->vertices), 0, true, false };
    f->region[3] = (Region){ PALETTE_VA, f->palette, sizeof(f->palette), 0, true, false };
    /* Render-target writes need no read permission. */
    f->region[4] = (Region){ COLOR_VA, f->colors, sizeof(f->colors), sizeof(f->colors), false, true };
    const uint32_t settings[][2] = {
        { 0x8000, 0x80 }, { 0x80a1, 0xc00000 }, { 0x8800, 0xc00000 },
        { 0x80a3, 4 }, { 0x8803, 4 }, { 0xb301, 4 },
        { 0x880c, 1 }, { 0x880d, 15 }, { 0x8820, 0x7e0 },
        { 0x8822, 0x30 }, { 0x8823, 1 }, { 0x8824, 8 },
        { 0x8865, 0xffff0000 },
        { 0x9101, 0xffff00 }, { 0x9311, 0xffff00 },
        { 0x9104, 0xffff }, { 0x9314, 0xffff }, { 0x9108, 3 },
        { 0x9301, 0xff0004 }, { 0x9304, 0xff00ff00 }, { 0x9306, 1 },
        { 0x9981, 3 }, { 0x9b01, 4 },
        { 0x9e0b, 0x4084 }, { 0x9e0c, 1 }, { 0x9e0d, 3 },
        { 0xa000, 0x101 }, { 0xa001, 0xfcfcfcfc }, { 0xa009, 3 },
        { 0xa012, 48 }, { 0xa013, 16 }, { 0xa090, 0xc8200000 },
        { 0xa091, 1 }, { 0xa0d0, 15 },
        { 0xa800, 0x100100 }, { 0xa802, 1 }, { 0xa803, 0xf04 },
        { 0xa823, 0x100 }, { 0xa824, 1 },
        { 0xa980, 0x81000300 }, { 0xa989, 0x100 }, { 0xa98b, 15 },
        { 0xa98c, 0xfcfcfc00 }, { 0xa98d, 1 }, { 0xa98e, 17 },
        { 0xa996, 0x30 }, { 0xab04, 0x100 }, { 0xab05, 1 },
        { 0xb800, 0x100 }, { 0xbb10, 0x100 },
        { 0xb983, 0xfcfcfcfc }, { 0xb984, 0xfcfcfcfc },
        { 0xb985, 0xfcfcfcfc }, { 0xb986, 0xfcfc },
        { 0x80b1, 0x70007 }, { 0x80d1, 0x70007 }, { 0x80f1, 0x70007 },
    };
    for (size_t i = 0; i < sizeof(settings) / sizeof(settings[0]); i++) {
        f->reg[settings[i][0]] = settings[i][1];
    }
    va_reg(f, 0xa81c, VS_VA);
    va_reg(f, 0xa983, FS_VA);
    va_reg(f, 0xa010, VERTEX_VA);
    va_reg(f, 0x8825, COLOR_VA);
    const float viewport[] = { 4, 4, 4, 4, 0, 1 };
    for (unsigned i = 0; i < 6; i++) { f->reg[0x8010 + i] = f32(viewport[i]); }
    const float vertices[] = { -.5f, -.5f, 0, 1, .5f, -.5f, 0, 1, -.5f, 0, 0, 1 };
    for (unsigned i = 0; i < 12; i++) { u32(f->vertices + i * 4, f32(vertices[i])); }
    const float color[] = { 1, .25f, 0, 1 };
    for (unsigned i = 0; i < 4; i++) { u32(f->palette + i * 4, f32(color[i])); }
    const uint64_t vs[] = {
        UINT64_C(0x20044b0400000000), /* (rpt3)mov.f32f32 r1.x,(r)r0.x */
        END,
    };
    const uint64_t fs[] = {
        UINT64_C(0x204cc00200030000), /* mov.u32u32 r0.z,0x30000 */
        UINT64_C(0x204cc00300000006), /* mov.u32u32 r0.w,6: 64-bit PALETTE_VA */
        UINT64_C(0x204cc01100000000), /* mov.u32u32 r4.y,0 */
        UINT64_C(0x0000050000000000), /* (rpt5)nop: ALU -> memory delay slots. */
        UINT64_C(0xc002001104c08023), /* Upstream ldg.a.f32 r4.y,g[r0.z+r4.y*4],4 */
        UINT64_C(0x1300000000000000), /* (sy)end: wait for the global load. */
    };
    words(f->vs, vs, 2);
    words(f->fs, fs, 6);
    return f;
}

static bool read_reg(void *opaque, uint32_t reg, uint32_t *value)
{
    Fixture *f = opaque;
    if (reg >= 0xbc00 || !f->present[reg]) { return false; }
    *value = f->reg[reg];
    return true;
}

static bool read_gpu(void *opaque, uint64_t va, void *data, size_t bytes,
                     AdrenoSPAccessIntent intent, uint32_t *checked)
{
    Fixture *f = opaque;
    CHECK(intent == ADRENO_SP_SHADER_FETCH || intent == ADRENO_SP_DATA_READ);
    *checked = ADRENO_SP_CHECKED_READ; /* Execute/XN deliberately unavailable. */
    f->fetches += intent == ADRENO_SP_SHADER_FETCH;
    for (unsigned i = 0; i < 5; i++) {
        Region *r = &f->region[i];
        if (va < r->base || va - r->base >= r->size) { continue; }
        f->vertex_reads += i == 2;
        f->palette_reads += i == 3;
        if (!r->readable || bytes > r->size - (size_t)(va - r->base)) { return false; }
        memcpy(data, r->data + (va - r->base), bytes);
        return true;
    }
    return false;
}

static bool write_gpu(void *opaque, uint64_t va, const void *data, size_t bytes,
                      AdrenoSPAccessIntent intent, uint32_t *checked, size_t *completed)
{
    Fixture *f = opaque;
    CHECK(intent == ADRENO_SP_DATA_WRITE);
    *checked = ADRENO_SP_CHECKED_WRITE;
    *completed = 0;
    f->writes++;
    for (unsigned i = 0; i < 5; i++) {
        Region *r = &f->region[i];
        if (va < r->base || va - r->base >= r->size) { continue; }
        size_t offset = va - r->base;
        for (size_t j = 0; j < bytes; j++) {
            if (!r->writable || j >= r->size - offset || offset + j >= r->writable_until) {
                return false;
            }
            r->data[offset + j] = ((const uint8_t *)data)[j];
            (*completed)++;
        }
        return true;
    }
    return false;
}

static const AdrenoSPOps ops = {
    .read_reg = read_reg, .read_gpu = read_gpu, .write_gpu = write_gpu,
};

static void draw(Fixture *f, AdrenoRasterStatus expected, AdrenoRasterResult *r)
{
    const AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterStatus status = adreno_raster_draw(&ops, f, &limits, r);
    if (status != expected) {
        fprintf(stderr, "raster=%s expected=%s reg=%x value=%x stage=%u pc=%" PRIu64
                " address=%" PRIx64 " ir3=%s\n", adreno_raster_status_name(status),
                adreno_raster_status_name(expected), r->fault_register,
                r->fault_register_value, r->stage, r->fault_pc, r->fault_address,
                adreno_ir3_status_name(r->ir3_status));
    }
    CHECK(status == expected);
}

static void check_pixels(Fixture *f, unsigned dx, const uint8_t color[4])
{
    for (unsigned y = 0; y < 8; y++) {
        for (unsigned x = 0; x < 16; x++) { /* Includes 32 bytes of row padding. */
            bool covered = (y == 2 && x >= 2 + dx && x <= 4 + dx) ||
                           (y == 3 && x == 2 + dx);
            const uint8_t *p = f->colors + y * 64 + x * 4;
            if (covered) { CHECK(!memcmp(p, color, 4)); }
            else { CHECK(!memcmp(p, "\xa5\xa5\xa5\xa5", 4)); }
        }
    }
}

static void fragment_initialization_before_shps(void)
{
    Fixture *f = fixture();
    const AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult r;
    const uint64_t fs[] = {
        UINT64_C(0x204440113f800000), /* mov.f32f32 r4.y, 1.0 */
        UINT64_C(0x0382000000000003), /* shps +3 */
        UINT64_C(0x2044401100000000), /* private to the preamble */
        UINT64_C(0x1402100000000000), /* shpe */
        UINT64_C(0x204440123e800000), /* mov.f32f32 r4.z, 0.25 */
        UINT64_C(0x2044401300000000), /* mov.f32f32 r4.w, 0.0 */
        UINT64_C(0x204440143f800000), /* mov.f32f32 r5.x, 1.0 */
        END,
    };
    const uint8_t orange[] = { 255, 64, 0, 255 };

    words(f->fs, fs, sizeof(fs) / sizeof(fs[0]));
    draw(f, ADRENO_RASTER_IR3_FAULT, &r);
    CHECK(r.fault_pc == 1 && !f->writes);
    CHECK(adreno_raster_draw_caps(&ops, f, &limits, ADRENO_RASTER_CAP_DRIVER_STATE,
                                  &r) == ADRENO_RASTER_COMPLETE);
    CHECK(r.instructions == 3 * 2 + 4 + 4 * 6);
    check_pixels(f, 0, orange);
    free(f);
    passed++;
}

static void fragment_face(void)
{
    const AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    const uint32_t caps = ADRENO_RASTER_CAP_G6_ALL;
    const uint64_t fs[] = {
        UINT64_C(0x42a4401220000001), /* cmps.s.eq r4.z, hr0.y, 0 */
        UINT64_C(0x2008c01100000001), /* cov.u16u32 r4.y, hr0.y */
        UINT64_C(0x200cc01300000000), /* mov.u32u32 r4.w, r0.x */
        UINT64_C(0x204cc01400000000), /* mov.u32u32 r5.x, 0 */
        END,
    };
    Fixture *f = fixture();
    AdrenoRasterResult r;

    words(f->fs, fs, sizeof(fs) / sizeof(fs[0]));
    f->reg[0x8005] = 0x408;
    f->reg[0x8809] = 8; /* Size only, no varying interpolation. */
    f->reg[0x880a] = 4;
    f->reg[0xb983] = 0xfcfcfc01;
    f->reg[0x8822] = 0x83; /* RGBA32UI exposes the exact scalar values. */
    f->reg[0x8823] = 2;
    f->reg[0xa996] = 0x283;
    draw(f, ADRENO_RASTER_UNSUPPORTED_STATE, &r);
    CHECK(r.fault_register == 0x8005 && !f->writes);

    for (unsigned i = 0; i < 8; i++) {
        bool reverse = i & 1, front_cw = i & 2, merged = i & 4;
        bool front = reverse == front_cw;
        uint8_t expected[16];

        f->reg[0x8005] = merged ? 0x408 : 8;
        f->reg[0x8090] = front_cw ? 4 : 0;
        f->reg[0xa980] = merged ? 0x81000300 : 0x01000302;
        u32(f->vertices + 16, f32(reverse ? -.5f : .5f));
        u32(f->vertices + 20, f32(reverse ? 0 : -.5f));
        u32(f->vertices + 32, f32(reverse ? .5f : -.5f));
        u32(f->vertices + 36, f32(reverse ? -.5f : 0));
        CHECK(adreno_raster_draw_caps(&ops, f, &limits, caps, &r) == ADRENO_RASTER_COMPLETE);
        CHECK(r.fragments_completed == 4 && r.color_bytes_written == 64);
        u32(expected, front ? 0 : 0xffff);
        u32(expected + 4, front);
        u32(expected + 8, !front && merged ? 0xffff0000 : 0);
        u32(expected + 12, 0);
        CHECK(!memcmp(f->colors + 2 * 128 + 2 * 16, expected, 16));
    }
    const uint32_t bad[][2] = {
        { 0x8005, 0x400 }, { 0x8809, 0x408 }, { 0x880a, 0 }, { 0x880a, 5 },
        { 0xb983, 0xfcfcfcfc }, { 0xb983, 0xfcfcfc30 }, { 0xb983, 0xfcfc0001 },
        { 0xb984, 0xfcfc00fc },
    };
    for (unsigned i = 0; i < sizeof(bad) / sizeof(bad[0]); i++) {
        uint32_t reg = bad[i][0], saved = f->reg[reg];
        f->reg[reg] = bad[i][1];
        f->writes = 0;
        CHECK(adreno_raster_draw_caps(&ops, f, &limits, caps, &r) == ADRENO_RASTER_UNSUPPORTED_STATE);
        CHECK(!f->writes);
        f->reg[reg] = saved;
    }
    free(f);
    passed++;
}

static void native_pixels_and_program_changes(void)
{
    Fixture *f = fixture();
    AdrenoRasterResult r;
    draw(f, ADRENO_RASTER_COMPLETE, &r);
    CHECK(r.vertices_completed == 3 && r.triangles_completed == 1 && r.fragments_completed == 4);
    CHECK(r.samples_tested == 8 && r.instructions == 30);
    CHECK(r.color_bytes_written == 16 && r.shader_bytes_read == 64);
    CHECK(f->fetches == 2 && f->vertex_reads == 3 && f->palette_reads == 4 && f->writes == 4);
    CHECK(r.shader_permissions_checked[0] == ADRENO_SP_CHECKED_READ);
    CHECK(r.shader_permissions_checked[1] == ADRENO_SP_CHECKED_READ);
    const uint8_t orange[] = { 255, 64, 0, 255 };
    check_pixels(f, 0, orange);
    free(f);

    f = fixture();
    const uint64_t shifted_vs[] = {
        UINT64_C(0x20044b0400000000),
        UINT64_C(0x4010000428010004), /* add.f r1.x,r1.x,(0.5) */
        END,
    };
    words(f->vs, shifted_vs, 3);
    u32(f->palette, f32(0));
    u32(f->palette + 4, f32(1));
    draw(f, ADRENO_RASTER_COMPLETE, &r);
    CHECK(r.instructions == 33 && r.fragments_completed == 4);
    const uint8_t green[] = { 0, 255, 0, 255 };
    check_pixels(f, 2, green); /* Both position and color follow native programs/data. */
    free(f);
    passed++;
}

static void real_dma_failures(void)
{
    for (unsigned mode = 0; mode < 5; mode++) {
        Fixture *f = fixture();
        AdrenoRasterStatus expected;
        switch (mode) {
        case 0: f->region[1].readable = false; expected = ADRENO_RASTER_SHADER_FETCH_FAULT; break;
        case 1: f->region[2].readable = false; expected = ADRENO_RASTER_VERTEX_FETCH_FAULT; break;
        case 2: f->region[3].readable = false; expected = ADRENO_RASTER_IR3_FAULT; break;
        case 3: f->region[4].writable_until = 2 * 64 + 2 * 4 + 2;
                expected = ADRENO_RASTER_MEMORY_FAULT; break;
        default: va_reg(f, 0x8825, COLOR_VA + (UINT64_C(1) << 32));
                 expected = ADRENO_RASTER_MEMORY_FAULT; break;
        }
        AdrenoRasterResult r;
        draw(f, expected, &r);
        CHECK(!r.triangles_completed && !r.fragments_completed);
        if (mode == 3) {
            CHECK(r.fault_write && r.fault_bytes_completed == 2 && r.color_bytes_written == 2);
            CHECK(r.fault_address == COLOR_VA + 138);
            CHECK(f->colors[136] == 255 && f->colors[137] == 64 && f->colors[138] == 0xa5);
        } else {
            CHECK(!r.color_bytes_written);
            for (unsigned i = 0; i < sizeof(f->colors); i++) { CHECK(f->colors[i] == 0xa5); }
        }
        if (mode == 2) {
            CHECK(r.stage == ADRENO_RASTER_FRAGMENT && r.fault_pc == 4);
            CHECK(r.ir3_status == ADRENO_IR3_GLOBAL_FAULT && r.fault_address == PALETTE_VA);
        }
        if (mode == 4) { CHECK(r.fault_address == COLOR_VA + (UINT64_C(1) << 32) + 136); }
        free(f);
    }
    passed++;
}

static void unsupported_pipeline_and_shader(void)
{
    const uint32_t bad[][2] = {
        { 0x8801, 0x10000 }, /* UBWC */ { 0x8820, 0x7e1 }, /* blend */
        { 0x8871, 1 }, /* depth */ { 0x80a2, 1 }, /* MSAA */
        { 0xab04, 0x300 }, /* texture descriptors */ { 0xa98e, UINT32_MAX },
        { 0x9e0c, 0 }, /* ZAP-special draw is not a normal one-instance draw. */
    };
    for (unsigned i = 0; i < sizeof(bad) / sizeof(bad[0]); i++) {
        Fixture *f = fixture();
        f->reg[bad[i][0]] = bad[i][1];
        AdrenoRasterResult r;
        draw(f, ADRENO_RASTER_UNSUPPORTED_STATE, &r);
        CHECK(r.fault_register == bad[i][0] && !f->fetches && !f->writes);
        free(f);
    }
    Fixture *f = fixture();
    const uint64_t texture[] = { UINT64_C(0xa1489f3425e06e07), END };
    words(f->fs, texture, 2);
    AdrenoRasterResult r;
    draw(f, ADRENO_RASTER_IR3_FAULT, &r);
    CHECK(r.ir3_status == ADRENO_IR3_UNSUPPORTED && r.stage == ADRENO_RASTER_FRAGMENT);
    CHECK(r.vertices_completed == 3 && !r.fragments_completed && !f->writes);
    free(f);
    passed++;
}

static void strict_geometry_and_limits(void)
{
    Fixture *f = fixture();
    /* One exact 1/256-grid step, with no rounding and no change of coverage. */
    u32(f->vertices, f32(-.5f + 1.0f / 1024));
    AdrenoRasterResult r;
    draw(f, ADRENO_RASTER_COMPLETE, &r);
    CHECK(r.fragments_completed == 4);
    free(f);

    f = fixture();
    u32(f->vertices, f32(-.4f)); /* Off the representable 8-bit subpixel grid. */
    draw(f, ADRENO_RASTER_UNSUPPORTED_GEOMETRY, &r);
    CHECK(!f->writes);
    free(f);

    f = fixture();
    u32(f->vertices + 36, f32(.5f)); /* Diagonal passes through sample centers. */
    draw(f, ADRENO_RASTER_COMPLETE, &r);
    CHECK(r.triangles_completed == 1 && r.fragments_completed == 6);
    CHECK(r.color_bytes_written == 24);
    free(f);

    f = fixture();
    u32(f->palette + 4, f32(.5f)); /* Physical ES3 highp capture: 128. */
    draw(f, ADRENO_RASTER_COMPLETE, &r);
    const uint8_t half_green[] = { 255, 128, 0, 255 };
    check_pixels(f, 0, half_green);
    free(f);

    f = fixture();
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    limits.instruction_budget = 2;
    CHECK(adreno_raster_draw(&ops, f, &limits, &r) == ADRENO_RASTER_RESOURCE_LIMIT);
    CHECK(r.vertices_completed == 1 && r.instructions == 2 && !f->writes);
    free(f);

    f = fixture();
    /*
     * Real compiler53 draw 464 vertex 0: [2.86102318e-06, 0.0831163228, 0, 0],
     * exactly on the w=0 plane. The clipper accepts it; the triangle has zero
     * window area and is discarded without a fault or write, while still
     * counting as a completed (discarded) triangle.
     */
    u32(f->vertices, f32(2.86102318e-06f)); /* vertex 0: x */
    u32(f->vertices + 4, f32(0.0831163228f)); /* vertex 0: y */
    u32(f->vertices + 8, f32(0)); /* vertex 0: z = 0 */
    u32(f->vertices + 12, f32(0)); /* vertex 0: w = 0 */
    draw(f, ADRENO_RASTER_COMPLETE, &r);
    CHECK(r.vertices_completed == 3 && r.triangles_completed == 1 && !f->writes);
    CHECK(!r.fragments_completed && !r.color_bytes_written);
    free(f);

    f = fixture();
    /* w = 0 alone is accepted, but z beyond the near plane still faults. */
    u32(f->vertices + 8, f32(0.5f)); /* vertex 0: z = 0.5 > w = 0 */
    u32(f->vertices + 12, f32(0)); /* vertex 0: w = 0 */
    draw(f, ADRENO_RASTER_UNSUPPORTED_GEOMETRY, &r);
    CHECK(!f->writes);
    free(f);

    f = fixture();
    f->present[0xa81c] = false;
    draw(f, ADRENO_RASTER_REGISTER_FAULT, &r);
    CHECK(r.fault_register == 0xa81c && !f->fetches);
    free(f);
    passed++;
}

static uint64_t check_coverage(Fixture *f, uint64_t expected, const uint8_t color[4])
{
    uint64_t actual = 0;
    for (unsigned y = 0; y < 8; y++) {
        for (unsigned x = 0; x < 16; x++) {
            const uint8_t *p = f->colors + y * 64 + x * 4;
            if (x < 8 && ((expected >> (y * 8 + x)) & 1)) {
                CHECK(!memcmp(p, color, 4));
                actual |= UINT64_C(1) << (y * 8 + x);
            } else {
                CHECK(!memcmp(p, "\xa5\xa5\xa5\xa5", 4));
            }
        }
    }
    return actual;
}

static void window_triangle(uint8_t *out, const float xy[6], bool reverse)
{
    for (unsigned i = 0; i < 3; i++) {
        unsigned at = reverse && i ? 3 - i : i;
        u32(out + i * 16, f32((xy[at * 2] - 4) / 4));
        u32(out + i * 16 + 4, f32((xy[at * 2 + 1] - 4) / 4));
        u32(out + i * 16 + 8, 0);
        u32(out + i * 16 + 12, f32(1));
    }
}

static unsigned count_bits(uint64_t mask)
{
    unsigned count = 0;
    for (; mask; mask >>= 1) { count += mask & 1; }
    return count;
}

static void physical_boundary_coverage(void)
{
    /* Captured Adreno 650 glReadPixels masks, not a second edge-rule model.
     * See fixtures/adreno-a650-physical-edges.json and physical-cases.json.
     * Adjacent rows form pairs sharing descending/ascending/horizontal/
     * vertical edges through pixel centers. Each winding was also captured. */
    static const struct { float xy[6]; uint64_t mask; } captures[] = {
        { { .5f,.5f, 6.5f,.5f, .5f,6.5f }, UINT64_C(0x0103070f1f3f) },
        { { 6.5f,.5f, 6.5f,6.5f, .5f,6.5f }, UINT64_C(0x3e3c38302000) },
        { { .5f,.5f, 6.5f,.5f, 6.5f,6.5f }, UINT64_C(0x2030383c3e3f) },
        { { .5f,.5f, 6.5f,6.5f, .5f,6.5f }, UINT64_C(0x1f0f07030100) },
        { { .5f,.5f, 6.5f,3.5f, .5f,3.5f }, UINT64_C(0x0f0300) },
        { { .5f,3.5f, 6.5f,3.5f, 6.5f,6.5f }, UINT64_C(0x303c3f000000) },
        { { .5f,.5f, 3.5f,.5f, 3.5f,6.5f }, UINT64_C(0x0404060607) },
        { { 3.5f,.5f, 6.5f,6.5f, 3.5f,6.5f }, UINT64_C(0x381818080800) },
        { { 0,0, 8,0, 0,8 }, UINT64_C(0x0103070f1f3f7f) },
        { { .75f,1.25f, 6.75f,2.75f, 2.25f,7.25f }, UINT64_C(0x040c1c3e3e0200) },
    };
    const uint8_t orange[] = { 255, 64, 0, 255 };
    for (unsigned n = 0; n < sizeof(captures) / sizeof(captures[0]); n++) {
        for (unsigned reverse = 0; reverse < 2; reverse++) {
            Fixture *f = fixture();
            AdrenoRasterResult r;
            window_triangle(f->vertices, captures[n].xy, reverse);
            draw(f, ADRENO_RASTER_COMPLETE, &r);
            CHECK(check_coverage(f, captures[n].mask, orange) == captures[n].mask);
            CHECK(r.fragments_completed == count_bits(captures[n].mask));
            CHECK(f->writes == r.fragments_completed);
            free(f);
        }
    }
    for (unsigned pair = 0; pair < 4; pair++) {
        for (unsigned order = 0; order < 2; order++) {
            Fixture *f = fixture();
            AdrenoRasterResult r;
            unsigned first = pair * 2 + order, second = pair * 2 + (1 - order);
            f->reg[0x9e0d] = 6;
            f->reg[0xa012] = sizeof(f->vertices);
            window_triangle(f->vertices, captures[first].xy, order);
            window_triangle(f->vertices + 48, captures[second].xy, !order);
            CHECK(!(captures[first].mask & captures[second].mask));
            uint64_t mask = captures[first].mask | captures[second].mask;
            draw(f, ADRENO_RASTER_COMPLETE, &r);
            CHECK(check_coverage(f, mask, orange) == mask);
            CHECK(r.triangles_completed == 2 && r.fragments_completed == count_bits(mask));
            CHECK(f->writes == r.fragments_completed); /* No shared-edge overdraw. */
            free(f);
        }
    }
    passed++;
}

static void physical_unorm8_conversion(void)
{
    static const struct {
        uint32_t words[4];
        uint8_t rgba[4];
    } captures[] = {
#include "fixtures/adreno-a650-unorm8-captures.inc"
    };
    for (unsigned n = 0; n < sizeof(captures) / sizeof(captures[0]); n++) {
        Fixture *f = fixture();
        AdrenoRasterResult r;
        for (unsigned i = 0; i < 4; i++) {
            u32(f->palette + i * 4, captures[n].words[i]);
        }
        draw(f, ADRENO_RASTER_COMPLETE, &r);
        check_pixels(f, 0, captures[n].rgba);
        CHECK(r.fragments_completed == 4 && r.color_bytes_written == 16);
        CHECK(f->writes == 4);
        free(f);
    }
    /* A division by zero in a shader is no fault of the GPU: infinities are clamped and NaN is 0 in a normalized format. */
    static const uint32_t nonfinite[] = { 0x7f800000, 0xff800000, 0x7fc00001, 0x3f800000 };
    static const uint8_t expected[] = { 255, 0, 0, 255 };
    Fixture *f = fixture();
    AdrenoRasterResult r;
    for (unsigned i = 0; i < 4; i++) {
        u32(f->palette + i * 4, nonfinite[i]);
    }
    draw(f, ADRENO_RASTER_COMPLETE, &r);
    check_pixels(f, 0, expected);
    CHECK(r.fragments_completed == 4 && r.color_bytes_written == 16);
    free(f);
    passed++;
}

/* One pixel wide lines and points of two: each pixel once, never culled. */
static void lines_and_points(void)
{
    static const struct {
        float from[2], to[2]; /* in pixels */
        uint32_t primitive, cull;
        unsigned x, y, width, height;
    } line[] = {
        { { 2, 2.5f }, { 6, 2.5f }, 2, 0, 2, 2, 4, 1 },
        { { 3.5f, 7 }, { 3.5f, 1 }, 2, 3, 3, 1, 1, 6 },
        /* z and w are not in memory: 0 and 1. */
        { { 3, 5 }, { 0 }, 9, 3, 2, 4, 2, 2 },
    };
    const AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    const uint8_t orange[] = { 255, 64, 0, 255 };

    for (unsigned i = 0; i < 3; i++) {
        Fixture *f = fixture();
        AdrenoRasterResult r;
        const float v[8] = {
            line[i].from[0] / 4 - 1, line[i].from[1] / 4 - 1, 0, 1,
            line[i].to[0] / 4 - 1, line[i].to[1] / 4 - 1, 0, 1,
        };

        for (unsigned k = 0; k < 8; k++) {
            u32(f->vertices + k * 4, f32(v[k]));
        }
        f->reg[0x9e0b] = 0x4080 | line[i].primitive;
        f->reg[0x9e0d] = 2;
        if (line[i].primitive == 9) {
            f->reg[0x9e0d] = 1;
            f->reg[0x8091] = 64 << 20 | 16;
            f->reg[0x8092] = 2 * 16;
            f->reg[0xa090] = 0xc6700000; /* 32_32_FLOAT */
            u32(f->vertices + 8, f32(7));
            u32(f->vertices + 12, f32(9));
        }
        f->reg[0x8090] = 2 << 3 | line[i].cull;
        CHECK(adreno_raster_draw_caps(&ops, f, &limits,
                                      ADRENO_RASTER_CAP_DRIVER_STATE |
                                      ADRENO_RASTER_CAP_FACE_CULL, &r) ==
              ADRENO_RASTER_COMPLETE);
        CHECK(r.fragments_completed == line[i].width * line[i].height);
        for (unsigned y = 0; y < 8; y++) {
            for (unsigned x = 0; x < 16; x++) {
                bool covered = x - line[i].x < line[i].width &&
                               y - line[i].y < line[i].height;

                CHECK(!memcmp(f->colors + y * 64 + x * 4,
                              covered ? orange : (const uint8_t *)"\xa5\xa5\xa5\xa5", 4));
            }
        }
        free(f);
    }
    passed++;
}

int main(void)
{
    native_pixels_and_program_changes();
    fragment_face();
    fragment_initialization_before_shps();
    real_dma_failures();
    unsupported_pipeline_and_shader();
    strict_geometry_and_limits();
    physical_boundary_coverage();
    physical_unorm8_conversion();
    lines_and_points();
    printf("A650 native raster: %u groups passed; guest float4 vertices, VS/FS IR3, "
           "actual RGBA8 DMA pixels and partial faults; bounded subset, no display claim\n", passed);
    return 0;
}
