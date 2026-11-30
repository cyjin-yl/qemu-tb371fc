/* SPDX-License-Identifier: MIT */
/*
 * Real captured A650 VS/FS through the production VFD/VPC/raster/RB path.
 * The register setup is authored from Mesa's documented native register map;
 * it is not a captured stock-driver command stream. Expected readback bytes
 * are used only after the production renderer has completed its GPU VA writes.
 */
#define main legacy_raster_main
#include "test_adreno_raster.c"
#undef main
#include "fixtures/adreno-a650-joint-capture.h"

static uint32_t constants[2][32];
static uint8_t constants_valid[2][32], padded_fs[256];

static bool joint_constants(void *opaque, unsigned block,
                            const uint32_t **words_out, const uint8_t **valid,
                            size_t *capacity)
{
    (void)opaque;
    if (block != 8 && block != 12) { return false; }
    unsigned stage = block == 12;
    *words_out = constants[stage];
    *valid = constants_valid[stage];
    *capacity = 32;
    return true;
}

static const AdrenoSPOps joint_ops = {
    .read_reg = read_reg, .read_gpu = read_gpu, .write_gpu = write_gpu,
    .shader_constants = joint_constants,
};

static void set_constant(unsigned stage, unsigned word, float value)
{
    constants[stage][word] = f32(value);
    constants_valid[stage][word] = 1;
}

static Fixture *joint_fixture(const JointCase *c, bool merged)
{
    Fixture *f = fixture();
    f->region[0].data = (uint8_t *)captured_vs;
    f->region[0].size = sizeof(captured_vs);
    memset(padded_fs, 0, sizeof(padded_fs));
    memcpy(padded_fs, captured_fs, sizeof(captured_fs));
    f->region[1].data = padded_fs;
    f->region[1].size = sizeof(padded_fs);
    for (unsigned i = 0; i < 21; i++) {
        u32(f->vertices + i * 4, f32(c->vertices[i]));
    }
    const uint32_t settings[][2] = {
        {0xa000,0x401}, {0xa012,84}, {0xa013,28},
        {0xa090,0xc6700000}, {0xa091,1}, {0xa0d0,0x003},
        {0xa092,0xc7400100}, {0xa093,1}, {0xa0d1,0x027},
        {0xa094,0xc4a00300}, {0xa095,1}, {0xa0d2,0x051},
        {0xa096,0xc4a00280}, {0xa097,1}, {0xa0d3,0x061},
        {0xa802,3}, {0xa803,0x0f070f0b}, {0xa804,0x00000f00},
        {0xa813,0x00080400}, {0x9301,0x00ff080c}, {0x9b01,12},
        {0x9304,0xff01ff08}, {0x9212,0xffffff0f},
        {0x8005,1}, {0x8809,0x401}, {0xb984,0xfcfcfc00},
        {0xa824,4}, {0xab05,2}, {0xb800,0x102}, {0xbb10,0x102},
        {0xa98e,0},
    };
    for (unsigned i = 0; i < sizeof(settings)/sizeof(settings[0]); i++) {
        f->reg[settings[i][0]] = settings[i][1];
    }
    f->reg[0xa800] = (4 << 7) | (merged ? 0x100000 : 0);
    f->reg[0xa980] = (3 << 7) | (merged ? 0x80000000 : 0);
    f->reg[0xb980] = 0;
    memset(constants, 0, sizeof(constants));
    memset(constants_valid, 0, sizeof(constants_valid));
    for (unsigned i = 0; i < 2; i++) {
        set_constant(0, i, c->scale[i]);
        set_constant(0, 4+i, c->offset[i]);
    }
    for (unsigned i = 0; i < 3; i++) {
        set_constant(0, 8+i, c->vgain[i]);
        set_constant(0, 12+i, c->vbias[i]);
        set_constant(1, i, c->fgain[i]);
    }
    set_constant(0,16,0);
    set_constant(1,4,c->fbias);
    set_constant(1,8,c->threshold);
    set_constant(1,16,.5f);
    set_constant(1,17,.125f);
    set_constant(1,18,.25f);
    return f;
}

static void joint_draw(Fixture *f, AdrenoRasterStatus expected,
                       AdrenoRasterResult *r)
{
    const AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterStatus status = adreno_raster_draw(&joint_ops, f, &limits, r);
    if (status != expected) {
        fprintf(stderr,"joint raster=%s expected=%s reg=%x value=%x "
                "stage=%u pc=%"PRIu64" ir3=%s\n",
                adreno_raster_status_name(status),
                adreno_raster_status_name(expected), r->fault_register,
                r->fault_register_value, r->stage, r->fault_pc,
                adreno_ir3_status_name(r->ir3_status));
    }
    CHECK(status == expected);
}

static void native_joint_draws(void)
{
    unsigned draws = 0, fragments = 0;
    for (unsigned mode = 0; mode < 2; mode++) {
        for (unsigned i = 0; i < sizeof(joint_cases)/sizeof(joint_cases[0]); i++) {
            const JointCase *c = &joint_cases[i];
            Fixture *f = joint_fixture(c, mode);
            AdrenoRasterResult r;
            joint_draw(f, ADRENO_RASTER_COMPLETE, &r);
            unsigned expected_fragments = 0;
            for (unsigned y = 0; y < 8; y++) {
                for (unsigned x = 0; x < 16; x++) {
                    const uint8_t *expected = x < 8 ? c->rgba8+(y*8+x)*4 :
                                             (const uint8_t *)"\xa5\xa5\xa5\xa5";
                    if (memcmp(f->colors+y*64+x*4, expected, 4)) {
                        fprintf(stderr,"%s mode=%u pixel=%u,%u mismatch\n",
                                c->name,mode,x,y);
                    }
                    CHECK(!memcmp(f->colors+y*64+x*4,expected,4));
                    expected_fragments += x < 8 &&
                        memcmp(expected,"\xa5\xa5\xa5\xa5",4) != 0;
                }
            }
            CHECK(r.vertices_completed == 3 && r.triangles_completed == 1);
            CHECK(r.fragments_completed == expected_fragments);
            CHECK(r.instructions == 33 + 20 * expected_fragments);
            CHECK(r.color_bytes_written == expected_fragments * 4);
            CHECK(f->vertex_reads == 12 && f->fetches == 2);
            CHECK(f->palette_reads == 0 && f->writes == expected_fragments);
            printf("native raster %-20s merged=%u fragments=%u RGBA8 exact\n",
                   c->name,mode,expected_fragments);
            draws++;
            fragments += expected_fragments;
            free(f);
        }
    }
    CHECK(draws == 12 && fragments == 256);
}

static void joint_rejects_missing_inputs(void)
{
    for (unsigned n = 0; n < 8; n++) {
        Fixture *f = joint_fixture(&joint_cases[0], true);
        AdrenoRasterStatus expected = ADRENO_RASTER_UNSUPPORTED_STATE;
        switch (n) {
        case 0: f->reg[0x9200] = 1U << 8; break; /* Flat output slot 4. */
        case 1: f->reg[0x9208] = 1U << 8; break; /* Point-coordinate replacement. */
        case 2: f->reg[0xb984] = 0xfcfcfcfc; break; /* Disabled I/J. */
        case 3: f->reg[0xa094] |= 1U << 17; break; /* Instance-divisor fetch. */
        case 4: f->reg[0x9301] &= ~255U; break; /* Invalid zero stride. */
        case 5: f->reg[0x9212] |= 1U << 6; /* Native BARY reads disabled input. */
                expected = ADRENO_RASTER_IR3_FAULT; break;
        case 6: f->region[2].readable = false;
                expected = ADRENO_RASTER_VERTEX_FETCH_FAULT; break;
        default: f->region[4].writable = false;
                 expected = ADRENO_RASTER_MEMORY_FAULT; break;
        }
        AdrenoRasterResult r;
        joint_draw(f,expected,&r);
        CHECK(!r.color_bytes_written && !r.fragments_completed &&
              !r.triangles_completed);
        for (unsigned i = 0; i < sizeof(f->colors); i++) {
            CHECK(f->colors[i] == 0xa5);
        }
        if (n == 5) {
            CHECK(r.ir3_status == ADRENO_IR3_BAD_MEMORY && r.fault_pc == 0);
        }
        free(f);
    }
}

int main(void)
{
    int result = legacy_raster_main();
    if (result) { return result; }
    native_joint_draws();
    joint_rejects_missing_inputs();
    puts("A650 native VS -> VFD/VPC -> perspective BARY.F -> FS -> DMA: PASS");
    return 0;
}
