/* SPDX-License-Identifier: MIT */
/*
 * Independent stage-input contract checks using the integration raster fixture.
 * The production code is not included or replaced by this file. The inherited
 * fixture helpers provide checked guest-VA storage, while the new callbacks
 * exercise real stage constants and explicitly disabled vertex fetch.
 */
#define main adreno_raster_inherited_tests_main
#include "test_adreno_raster.c"
#undef main

static uint8_t captured_vs[512], captured_fs[32], captured_rgba[20];
static uint32_t captured_vs_constants[8], captured_uniform[4];

typedef struct StageFixture {
    Fixture *f;
    uint8_t vs[512];
    uint32_t vs_constants[16], fs_constants[16];
    uint8_t vs_valid[16], fs_valid[16];
    unsigned constant_blocks;
    unsigned callback_failure;
} StageFixture;

static void read_file_exact(const char *path, uint8_t *data, size_t bytes)
{
    FILE *stream = fopen(path, "rb");
    CHECK(stream);
    CHECK(fread(data, 1, bytes, stream) == bytes);
    CHECK(fgetc(stream) == EOF && !ferror(stream));
    CHECK(fclose(stream) == 0);
}

static uint32_t load_le32(const uint8_t *data)
{
    return data[0] | ((uint32_t)data[1] << 8) |
           ((uint32_t)data[2] << 16) | ((uint32_t)data[3] << 24);
}

static StageFixture *stage_fixture(void)
{
    StageFixture *s = calloc(1, sizeof(*s));
    CHECK(s);
    Fixture *f = s->f = fixture();
    memcpy(s->vs, captured_vs, sizeof(s->vs));
    f->region[0].data = s->vs;
    f->region[0].size = sizeof(s->vs);
    memset(f->fs, 0, sizeof(f->fs));
    memcpy(f->fs, captured_fs, sizeof(captured_fs));
    memcpy(s->vs_constants, captured_vs_constants, sizeof(captured_vs_constants));
    memcpy(s->fs_constants, captured_uniform, sizeof(captured_uniform));
    memset(s->vs_valid, 1, sizeof(captured_vs_constants) / 4);
    memset(s->fs_valid, 1, sizeof(captured_uniform) / 4);
    /* Allocated constant tails remain explicitly unknown and are never read. */
    f->reg[0xa000] = 0;
    f->reg[0xa001] = 0xfcfcfc00;
    f->reg[0xa091] = 0; /* decode-step zero when there is no vertex fetch */
    f->reg[0xa800] = 0x82;
    f->reg[0xa803] = 0xf00;
    f->reg[0xa824] = 4;
    f->reg[0xa980] = 0x01000180;
    f->reg[0xa98e] = 0;
    f->reg[0xb800] = 0x101;
    f->reg[0xbb10] = 0x101;
    f->region[2].readable = false;
    f->region[3].readable = false;
    const uint32_t irrelevant_fetch_regs[] = {
        0xa010, 0xa011, 0xa012, 0xa013, 0xa090, 0xa0d0,
    };
    for (unsigned i = 0; i < sizeof(irrelevant_fetch_regs) / sizeof(uint32_t); i++)
        f->present[irrelevant_fetch_regs[i]] = false;
    return s;
}

static bool stage_read_reg(void *opaque, uint32_t reg, uint32_t *value)
{
    return read_reg(((StageFixture *)opaque)->f, reg, value);
}

static bool stage_read_gpu(void *opaque, uint64_t va, void *data, size_t bytes,
                           AdrenoSPAccessIntent intent, uint32_t *checked)
{
    return read_gpu(((StageFixture *)opaque)->f, va, data, bytes, intent, checked);
}

static bool stage_write_gpu(void *opaque, uint64_t va, const void *data, size_t bytes,
                            AdrenoSPAccessIntent intent, uint32_t *checked,
                            size_t *completed)
{
    return write_gpu(((StageFixture *)opaque)->f, va, data, bytes, intent, checked, completed);
}

static bool stage_constants(void *opaque, unsigned block, const uint32_t **values,
                            const uint8_t **valid, size_t *capacity)
{
    StageFixture *s = opaque;
    CHECK(block == 8 || block == 12);
    s->constant_blocks |= block == 8 ? 1 : 2;
    if (block == 12 && s->callback_failure == 1) return false;
    *values = block == 8 ? s->vs_constants : s->fs_constants;
    *valid = block == 8 ? s->vs_valid : s->fs_valid;
    *capacity = 16;
    if (block == 12 && s->callback_failure == 2) *valid = NULL;
    if (block == 8 && s->callback_failure == 3) *capacity = 8;
    return true;
}

static const AdrenoSPOps stage_ops = {
    .read_reg = stage_read_reg,
    .read_gpu = stage_read_gpu,
    .write_gpu = stage_write_gpu,
    .shader_constants = stage_constants,
};

static AdrenoRasterResult stage_draw(StageFixture *s, const AdrenoSPOps *selected,
                                      AdrenoRasterStatus expected)
{
    const AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterResult result;
    AdrenoRasterStatus status = adreno_raster_draw(selected, s, &limits, &result);
    if (status != expected) {
        fprintf(stderr, "stage input status=%s expected=%s reg=%x stage=%u pc=%" PRIu64
                " ir3=%s\n", adreno_raster_status_name(status),
                adreno_raster_status_name(expected), result.fault_register,
                result.stage, result.fault_pc, adreno_ir3_status_name(result.ir3_status));
    }
    CHECK(status == expected);
    CHECK(s->f->vertex_reads == 0 && s->f->palette_reads == 0);
    return result;
}

static void require_no_color_write(StageFixture *s, const AdrenoRasterResult *r)
{
    CHECK(s->f->writes == 0 && r->color_bytes_written == 0);
    CHECK(r->fragments_completed == 0 && r->triangles_completed == 0);
    for (unsigned i = 0; i < sizeof(s->f->colors); i++) CHECK(s->f->colors[i] == 0xa5);
}

static void stage_free(StageFixture *s)
{
    free(s->f);
    free(s);
}

static void zero_vfd_uses_only_stage_inputs(void)
{
    StageFixture *s = stage_fixture();
    AdrenoRasterResult r = stage_draw(s, &stage_ops, ADRENO_RASTER_COMPLETE);
    CHECK(s->constant_blocks == 3);
    CHECK(r.vertices_completed == 3 && r.fragments_completed != 0);
    CHECK(s->f->fetches == 2 && s->f->writes != 0);
    CHECK(!memcmp(s->f->colors, captured_rgba, 4));
    CHECK(r.shader_bytes_read == 0);
    stage_free(s);
}

static void absent_and_invalid_callback(void)
{
    for (unsigned mode = 0; mode < 4; mode++) {
        StageFixture *s = stage_fixture();
        AdrenoSPOps selected = stage_ops;
        if (!mode) selected.shader_constants = NULL;
        else s->callback_failure = mode;
        AdrenoRasterResult r = stage_draw(s, &selected, ADRENO_RASTER_UNSUPPORTED_STATE);
        CHECK(r.fault_register == (mode == 1 || mode == 2 ? 0xbb10 : 0xb800));
        CHECK(s->f->fetches == 0 && r.vertices_completed == 0);
        require_no_color_write(s, &r);
        stage_free(s);
    }
}

static void constant_holes_and_allocation(void)
{
    StageFixture *s = stage_fixture();
    s->fs_valid[2] = 0;
    AdrenoRasterResult r = stage_draw(s, &stage_ops, ADRENO_RASTER_IR3_FAULT);
    CHECK(r.stage == ADRENO_RASTER_FRAGMENT && r.ir3_status == ADRENO_IR3_BAD_CONSTANT);
    CHECK(r.fault_pc == 0 && r.vertices_completed == 3);
    require_no_color_write(s, &r);
    stage_free(s);

    s = stage_fixture();
    s->vs_valid[3] = 0;
    r = stage_draw(s, &stage_ops, ADRENO_RASTER_IR3_FAULT);
    CHECK(r.stage == ADRENO_RASTER_VERTEX && r.ir3_status == ADRENO_IR3_BAD_CONSTANT);
    CHECK(r.fault_pc == 5 && r.vertices_completed == 0);
    require_no_color_write(s, &r);
    stage_free(s);

    s = stage_fixture();
    s->f->reg[0xbb10] = 0x100; /* FS CONSTLEN zero must not expose callback data. */
    r = stage_draw(s, &stage_ops, ADRENO_RASTER_IR3_FAULT);
    CHECK(r.stage == ADRENO_RASTER_FRAGMENT && r.ir3_status == ADRENO_IR3_BAD_CONSTANT);
    CHECK(r.fault_pc == 0 && s->constant_blocks == 1);
    require_no_color_write(s, &r);
    stage_free(s);
}

static void stage_register_allocation(void)
{
    StageFixture *s = stage_fixture();
    s->f->reg[0xa980] = 0x01000100; /* full2, while the original FS writes r2 */
    AdrenoRasterResult r = stage_draw(s, &stage_ops, ADRENO_RASTER_IR3_FAULT);
    CHECK(r.stage == ADRENO_RASTER_FRAGMENT && r.ir3_status == ADRENO_IR3_BAD_REGISTER);
    CHECK(r.fault_pc == 2 && r.vertices_completed == 3);
    require_no_color_write(s, &r);
    stage_free(s);

    s = stage_fixture();
    const uint64_t end_only[] = { END };
    words(s->f->fs, end_only, 1);
    s->f->reg[0xa980] = 0x01000000; /* full0: MRT0 extraction must also validate */
    r = stage_draw(s, &stage_ops, ADRENO_RASTER_IR3_FAULT);
    CHECK(r.stage == ADRENO_RASTER_FRAGMENT && r.ir3_status == ADRENO_IR3_BAD_REGISTER);
    require_no_color_write(s, &r);
    stage_free(s);

    s = stage_fixture();
    s->f->reg[0xa001] = 0xfcfcfc04; /* vertex ID preload outside VS full1 */
    r = stage_draw(s, &stage_ops, ADRENO_RASTER_IR3_FAULT);
    CHECK(r.stage == ADRENO_RASTER_VERTEX && r.ir3_status == ADRENO_IR3_BAD_REGISTER);
    CHECK(r.vertices_completed == 0);
    require_no_color_write(s, &r);
    stage_free(s);
}

int main(int argc, char **argv)
{
    uint8_t constants[32], uniform[80];
    CHECK(argc == 6);
    read_file_exact(argv[1], captured_vs, sizeof(captured_vs));
    read_file_exact(argv[2], captured_fs, sizeof(captured_fs));
    read_file_exact(argv[3], constants, sizeof(constants));
    read_file_exact(argv[4], uniform, sizeof(uniform));
    read_file_exact(argv[5], captured_rgba, sizeof(captured_rgba));
    for (unsigned i = 0; i < 8; i++) captured_vs_constants[i] = load_le32(constants + 4*i);
    for (unsigned i = 0; i < 4; i++) captured_uniform[i] = load_le32(uniform + 4*i);
    zero_vfd_uses_only_stage_inputs();
    absent_and_invalid_callback();
    constant_holes_and_allocation();
    stage_register_allocation();
    puts("A650 stage input interfaces: 11 cases passed; zero VFD DMA, sparse constants, checked inputs and outputs");
    return 0;
}
