/* SPDX-License-Identifier: MIT */
/* Independent root raster review: real native VS, bounded XY clipping. */
#define main inherited_raster_test_main
#include "/work/gpu-vsfs-review-1130/schedule-fix/tb371fc/tests/test_adreno_raster.c"
#undef main

static uint32_t review_constants[32];
static uint8_t review_valid[32];
static bool review_constant_provider(void *opaque, unsigned block,
    const uint32_t **values, const uint8_t **valid, size_t *capacity)
{
    (void)opaque;
    if (block != 8) { return false; }
    *values = review_constants;
    *valid = review_valid;
    *capacity = 32;
    return true;
}
static unsigned count_colored(Fixture *f)
{
    unsigned count = 0;
    const uint8_t orange[] = { 255, 64, 0, 255 };
    for (unsigned y = 0; y < 8; ++y) {
        for (unsigned x = 0; x < 16; ++x) {
            const uint8_t *px = f->colors + y * 64 + x * 4;
            if (!memcmp(px, orange, 4)) { count++; }
            else { CHECK(!memcmp(px, "\xa5\xa5\xa5\xa5", 4)); }
            if (x >= 8) { CHECK(!memcmp(px, "\xa5\xa5\xa5\xa5", 4)); }
        }
    }
    return count;
}
int main(void)
{
    static const char *names[] = {
        "native_fullscreen", "no_fetch_ignores_step_rate",
        "reversed_winding", "viewport_clip_with_larger_scissor",
        "wholly_clipped", "off_grid_clip_intersection",
        "uninitialized_constant", "zero_constant_allocation"
    };
    static const AdrenoRasterStatus expected_status[] = {
        ADRENO_RASTER_COMPLETE, ADRENO_RASTER_COMPLETE,
        ADRENO_RASTER_COMPLETE, ADRENO_RASTER_COMPLETE,
        ADRENO_RASTER_COMPLETE, ADRENO_RASTER_UNSUPPORTED_GEOMETRY,
        ADRENO_RASTER_IR3_FAULT, ADRENO_RASTER_IR3_FAULT
    };
    static const unsigned expected_pixels[] = {64,64,64,16,0,0,0,0};
    bool all_ok = true;
    printf("{\"cases\":[");
    for (unsigned test = 0; test < 8; ++test) {
        Fixture *f = fixture();
        AdrenoRasterResult result;
        AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
        AdrenoSPOps review_ops = ops;
        review_ops.shader_constants = review_constant_provider;
        FILE *stream = fopen("/work/gpu-vsfs-review-1130/captured-mrt-program/vs-code.bin", "rb");
        CHECK(stream && fread(f->vs, 1, 128, stream) == 128);
        CHECK(fclose(stream) == 0);
        /* All 8 live native VS instructions are unchanged; tail is unreachable. */
        const float constants[] = {-1,3,-1,-1,-1,3,0,1};
        memset(review_constants, 0, sizeof(review_constants));
        memset(review_valid, 0, sizeof(review_valid));
        for (unsigned i = 0; i < 8; ++i) {
            review_constants[i] = f32(constants[i]);
            review_valid[i] = 1;
        }
        f->reg[0xa000] = 0;
        f->reg[0xa001] = 0xfcfcfc00;
        f->reg[0xa800] = 0x82; /* one full and one separate half vec4 */
        f->reg[0xa803] = 0xf00; /* position r0.xyzw */
        f->reg[0xb800] = 0x101; /* 16 scalar allocation; only c0..c1 initialized */
        if (test == 1) { f->reg[0xa091] = 0; }
        if (test == 2) {
            review_constants[1] = f32(-1);
            review_constants[2] = f32(3);
            review_constants[4] = f32(3);
            review_constants[5] = f32(-1);
        }
        if (test == 3) {
            f->reg[0x8011] = f32(2);
            f->reg[0x8013] = f32(2);
        }
        if (test == 4) {
            review_constants[0] = f32(2);
            review_constants[1] = f32(4);
            review_constants[2] = f32(2);
            review_constants[5] = f32(1);
        }
        if (test == 5) {
            review_constants[1] = f32(2);
            review_constants[5] = f32(1);
        }
        if (test == 6) { review_valid[7] = 0; }
        if (test == 7) { f->reg[0xb800] = 0x100; }
        AdrenoRasterStatus status = adreno_raster_draw(&review_ops, f, &limits, &result);
        unsigned pixels = count_colored(f);
        bool ok = status == expected_status[test] && pixels == expected_pixels[test];
        if (test == 3 && ok) {
            for (unsigned y = 0; y < 8; ++y) {
                for (unsigned x = 0; x < 8; ++x) {
                    bool changed = f->colors[y * 64 + x * 4] != 0xa5;
                    ok &= changed == (x >= 2 && x < 6 && y >= 2 && y < 6);
                }
            }
        }
        all_ok &= ok;
        printf("%s{\"name\":\"%s\",\"expected\":\"%s\",\"status\":\"%s\",\"expected_pixels\":%u,\"pixels\":%u,\"vertex_reads\":%u,\"fault_register\":%u,\"ir3_status\":\"%s\",\"passed\":%s}",
               test ? "," : "", names[test],
               adreno_raster_status_name(expected_status[test]), adreno_raster_status_name(status),
               expected_pixels[test], pixels, f->vertex_reads, result.fault_register,
               adreno_ir3_status_name(result.ir3_status), ok ? "true" : "false");
        CHECK(f->vertex_reads == 0);
        free(f);
    }
    printf("],\"passed\":%s}\n", all_ok ? "true" : "false");
    return all_ok ? 0 : 1;
}
