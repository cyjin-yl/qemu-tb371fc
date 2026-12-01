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
#include <math.h>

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


/* Real three-attachment capture: one FS execution exports independent vectors.
 * Extra targets use different row strides from RGBA8, including padding and
 * guards; the capture is never used to initialize an active pixel. */
typedef struct MRTFixture {
    Fixture *base;
    uint8_t rgba32f[2048], rgba32ui[2048];
    Region extra[2];
    unsigned writes;
} MRTFixture;

static bool mrt_read_reg(void *opaque, uint32_t reg, uint32_t *value)
{
    return read_reg(((MRTFixture *)opaque)->base, reg, value);
}

static bool mrt_read_gpu(void *opaque, uint64_t va, void *data, size_t bytes,
                         AdrenoSPAccessIntent intent, uint32_t *checked)
{
    return read_gpu(((MRTFixture *)opaque)->base, va, data, bytes, intent, checked);
}

static bool mrt_write_gpu(void *opaque, uint64_t va, const void *data,
                          size_t bytes, AdrenoSPAccessIntent intent,
                          uint32_t *checked, size_t *completed)
{
    MRTFixture *m = opaque;
    for (unsigned i = 0; i < 2; i++) {
        Region *r = &m->extra[i];
        if (va < r->base || va - r->base >= r->size) { continue; }
        CHECK(intent == ADRENO_SP_DATA_WRITE);
        *checked = ADRENO_SP_CHECKED_WRITE;
        *completed = 0;
        m->writes++;
        size_t offset = va - r->base;
        for (size_t j = 0; j < bytes; j++) {
            if (!r->writable || j >= r->size - offset ||
                offset + j >= r->writable_until) {
                return false;
            }
            r->data[offset+j] = ((const uint8_t *)data)[j];
            (*completed)++;
        }
        return true;
    }
    return write_gpu(m->base, va, data, bytes, intent, checked, completed);
}

static const AdrenoSPOps mrt_ops = {
    .read_reg = mrt_read_reg, .read_gpu = mrt_read_gpu,
    .write_gpu = mrt_write_gpu, .shader_constants = joint_constants,
};

static MRTFixture *mrt_fixture(const JointCase *c, bool merged)
{
    MRTFixture *m = calloc(1, sizeof(*m));
    CHECK(m);
    m->base = joint_fixture(c, merged);
    memset(m->rgba32f, 0xa5, sizeof(m->rgba32f));
    memset(m->rgba32ui, 0xa5, sizeof(m->rgba32ui));
    uint8_t *data[] = {m->rgba32f, m->rgba32ui};
    for (unsigned i = 0; i < 2; i++) {
        uint64_t va = COLOR_VA + (i+1) * 0x2000;
        m->extra[i] = (Region){va, data[i], 2048, 2048, false, true};
        uint32_t rb = 0x8820 + (i+1)*8;
        m->base->reg[rb] = 0x7e0;
        m->base->reg[rb+2] = i ? 0x83 : 0x82;
        m->base->reg[rb+3] = 3; /* 192 bytes, 128 pixels + 64 padding. */
        m->base->reg[rb+4] = 24;
        va_reg(m->base, rb+5, va);
        m->base->reg[0xa98f+i] = (i+1)*4;
        m->base->reg[0xa997+i] = i ? 0x283 : 0x82;
    }
    m->base->reg[0x880c] = m->base->reg[0xa98d] = 3;
    m->base->reg[0x880d] = m->base->reg[0xa98b] = 0xfff;
    return m;
}

static void mrt_free(MRTFixture *m)
{
    free(m->base);
    free(m);
}

static void mrt_draw(MRTFixture *m, AdrenoRasterStatus expected,
                      AdrenoRasterResult *r)
{
    const AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterStatus actual = adreno_raster_draw(&mrt_ops, m, &limits, r);
    if (actual != expected) {
        fprintf(stderr, "MRT status=%s expected=%s reg=%x value=%x addr=%"PRIx64"\n",
                adreno_raster_status_name(actual), adreno_raster_status_name(expected),
                r->fault_register, r->fault_register_value, r->fault_address);
    }
    CHECK(actual == expected);
}

static uint32_t mrt_word(const uint8_t *p)
{
    return p[0] | ((uint32_t)p[1]<<8) | ((uint32_t)p[2]<<16) |
           ((uint32_t)p[3]<<24);
}

static float mrt_float(uint32_t bits)
{
    float f;
    memcpy(&f, &bits, sizeof(f));
    return f;
}

static void all_canary(const uint8_t *data, size_t bytes)
{
    for (size_t i = 0; i < bytes; i++) { CHECK(data[i] == 0xa5); }
}

static void native_mrt_draws(void)
{
    unsigned draws = 0, total_fragments = 0, float_differences = 0, ui_differences = 0;
    for (unsigned merged = 0; merged < 2; merged++) {
        for (unsigned n = 0; n < sizeof(joint_cases)/sizeof(joint_cases[0]); n++) {
            const JointCase *c = &joint_cases[n];
            MRTFixture *m = mrt_fixture(c, merged);
            AdrenoRasterResult r;
            mrt_draw(m, ADRENO_RASTER_COMPLETE, &r);
            unsigned fragments = 0, fd = 0, ud = 0;
            for (unsigned y = 0; y < 8; y++) {
                CHECK(!memcmp(m->base->colors+y*64, c->rgba8+y*32, 32));
                all_canary(m->base->colors+y*64+32, 32);
                for (unsigned x = 0; x < 8; x++) {
                    bool covered = memcmp(c->rgba8+(y*8+x)*4, "\xa5\xa5\xa5\xa5", 4);
                    uint8_t *f = m->rgba32f+y*192+x*16;
                    uint8_t *u = m->rgba32ui+y*192+x*16;
                    if (!covered) {
                        all_canary(f,16); all_canary(u,16);
                        continue;
                    }
                    fragments++;
                    const unsigned permutation[] = {2,3,0,1};
                    for (unsigned k = 0; k < 4; k++) {
                        uint32_t actual = mrt_word(f+k*4);
                        uint32_t physical = mrt_word(c->rgba32f+(y*8+x)*16+k*4);
                        fd += actual != physical;
                        CHECK(isfinite(mrt_float(actual)) && isfinite(mrt_float(physical)));
                        CHECK(fabs((double)mrt_float(actual)-mrt_float(physical)) <= 0x1p-20);
                        uint32_t integer = mrt_word(u+k*4);
                        uint32_t physical_ui = mrt_word(c->rgba32ui+(y*8+x)*16+k*4);
                        ud += integer != physical_ui;
                        CHECK(integer == mrt_word(f+permutation[k]*4));
                        CHECK(physical_ui == mrt_word(c->rgba32f+(y*8+x)*16+
                                                     permutation[k]*4));
                    }
                }
                all_canary(m->rgba32f+y*192+128,64);
                all_canary(m->rgba32ui+y*192+128,64);
            }
            all_canary(m->rgba32f+1536,512); all_canary(m->rgba32ui+1536,512);
            CHECK(r.vertices_completed == 3 && r.triangles_completed == 1);
            CHECK(r.fragments_completed == fragments);
            CHECK(r.instructions == 33 + 20*fragments); /* No FS rerun per MRT. */
            CHECK(r.color_bytes_written == 36*fragments);
            CHECK(m->base->writes == fragments && m->writes == 2*fragments);
            bool perspective = !strcmp(c->name,"perspective_w");
            CHECK(fd == (perspective ? 12 : 0) && ud == (perspective ? 12 : 0));
            printf("native MRT %-20s merged=%u fragments=%u float_diffs=%u ui_diffs=%u\n",
                   c->name,merged,fragments,fd,ud);
            draws++; total_fragments += fragments;
            float_differences += fd; ui_differences += ud;
            mrt_free(m);
        }
    }
    CHECK(draws == 12 && total_fragments == 256);
    CHECK(float_differences == 24 && ui_differences == 24);
}

static void mrt_memory_failures(void)
{
    for (unsigned n = 0; n < 4; n++) {
        MRTFixture *m = mrt_fixture(&joint_cases[0], true);
        size_t prefix = 0;
        unsigned target = n == 3;
        if (n == 0 || n == 3) {
            m->extra[target].writable = false;
        } else {
            prefix = n == 1 ? 6 : 8;
            m->extra[0].writable_until = prefix;
            if (n == 2) { /* A 16-byte pixel crosses the modeled permission page. */
                m->extra[0].base = COLOR_VA+0x2ff8;
                va_reg(m->base,0x882d,m->extra[0].base);
            }
        }
        AdrenoRasterResult r;
        mrt_draw(m,ADRENO_RASTER_MEMORY_FAULT,&r);
        CHECK(!r.fragments_completed && !r.triangles_completed);
        CHECK(r.color_bytes_written == 4 + (target ? 16 : prefix));
        CHECK(r.fault_write && r.fault_bytes_completed == prefix);
        CHECK(r.fault_address == m->extra[target].base+prefix);
        CHECK(!memcmp(m->base->colors,joint_cases[0].rgba8,4));
        all_canary(m->base->colors+4,sizeof(m->base->colors)-4);
        size_t written_f = target ? 16 : prefix;
        CHECK(!memcmp(m->rgba32f,joint_cases[0].rgba32f,written_f));
        all_canary(m->rgba32f+written_f,sizeof(m->rgba32f)-written_f);
        all_canary(m->rgba32ui,sizeof(m->rgba32ui));
        mrt_free(m);
    }
}

static void mrt_state_and_bounds(void)
{
    for (unsigned n = 0; n < 6; n++) {
        MRTFixture *m = mrt_fixture(&joint_cases[0], false);
        switch (n) {
        case 0: m->base->reg[0xa997] = 0x83; break; /* Export/storage mismatch. */
        case 1: m->base->reg[0x880d] = m->base->reg[0xa98b] = 0xff7; break;
        case 2: va_reg(m->base,0x882d,COLOR_VA); break; /* Aliased targets. */
        case 3: va_reg(m->base,0x882d,UINT64_MAX-16); break;
        case 4: m->base->reg[0xa98d] = 4; break;
        default: m->base->reg[0x882a] = 0x84; break; /* Unsupported signed format. */
        }
        AdrenoRasterResult r;
        mrt_draw(m,ADRENO_RASTER_UNSUPPORTED_STATE,&r);
        CHECK(!r.instructions && !r.color_bytes_written && !r.fragments_completed);
        all_canary(m->base->colors,sizeof(m->base->colors));
        all_canary(m->rgba32f,sizeof(m->rgba32f));all_canary(m->rgba32ui,sizeof(m->rgba32ui));
        mrt_free(m);
    }
    for (unsigned n = 0; n < 2; n++) {
        MRTFixture *m = mrt_fixture(&joint_cases[0], false);
        m->base->reg[n ? 0x882b : 0x882c] = n ? 1 : 3;
        AdrenoRasterResult r;
        mrt_draw(m,ADRENO_RASTER_MEMORY_FAULT,&r);
        unsigned complete = n ? 4 : 0;
        if (!n) {
            for (unsigned x=0;x<8;x++) {
                complete += memcmp(joint_cases[0].rgba8+x*4,"\xa5\xa5\xa5\xa5",4) != 0;
            }
        }
        CHECK(r.fragments_completed == complete && !r.triangles_completed);
        CHECK(r.color_bytes_written == complete*36+4);
        CHECK(r.fault_address == m->extra[0].base && r.fault_write);
        all_canary(m->rgba32f+(n ? 64 : 192),sizeof(m->rgba32f)-(n ? 64 : 192));
        mrt_free(m);
    }
}

static void mrt_disabled_and_eighth(void)
{
    for (unsigned eighth = 0; eighth < 2; eighth++) {
        MRTFixture *m = mrt_fixture(&joint_cases[0], false);
        Fixture *f = m->base;
        if (eighth) {
            for (unsigned off=0;off<7;off++) { f->reg[0x8858+off]=f->reg[0x8830+off]; }
            f->reg[0xa995]=8;f->reg[0xa99d]=0x283;
            f->reg[0x880c]=f->reg[0xa98d]=8;
            f->reg[0x880d]=f->reg[0xa98b]=0xf000000f;
            CHECK(adreno_raster_register_known(0x885e));
            CHECK(adreno_raster_register_known(0xa99d));
        } else {
            f->reg[0x880d]=f->reg[0xa98b]=0xf0f;
        }
        for (unsigned off=0;off<7;off++) { f->present[0x8828+off]=false; }
        f->present[0xa98f]=f->present[0xa997]=false;
        AdrenoRasterResult r;
        mrt_draw(m,ADRENO_RASTER_COMPLETE,&r);
        CHECK(r.color_bytes_written==r.fragments_completed*20);
        CHECK(r.instructions==33+r.fragments_completed*20);
        all_canary(m->rgba32f,sizeof(m->rgba32f));
        for(unsigned y=0;y<8;y++) {
            CHECK(!memcmp(m->rgba32ui+y*192,joint_cases[0].rgba32ui+y*128,128));
            all_canary(m->rgba32ui+y*192+128,64);
        }
        all_canary(m->rgba32ui+1536,512);
        mrt_free(m);
    }
}

int main(void)
{
    int result = legacy_raster_main();
    if (result) { return result; }
    native_joint_draws();
    joint_rejects_missing_inputs();
    native_mrt_draws();
    mrt_memory_failures();
    mrt_state_and_bounds();
    mrt_disabled_and_eighth();
    puts("A650 native VS -> VFD/VPC -> perspective BARY.F -> FS -> MRT DMA: PASS");
    return 0;
}
