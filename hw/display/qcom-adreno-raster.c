/* SPDX-License-Identifier: MIT */
/*
 * Bounded A650 native triangle execution. Register and format contracts:
 * Mesa 25.1.9 a6xx.xml, adreno_pm4.xml, fd6_context.cc, fd6_program.cc,
 * fd6_emit.cc, fd6_gmem.cc and fdl/fd6_format_table.c. Ordinary draw argument
 * transfer is also present in the captured original A650 SQE CP_DRAW handler.
 * No host graphics API, replacement renderer or precomputed primitive is used.
 */
#include "hw/display/qcom-adreno-raster.h"
#include "hw/display/qcom-adreno-a2d.h"

#include <math.h>
#include <stdlib.h>
#include <string.h>

typedef struct RegisterRule {
    uint32_t reg, mask, value;
} RegisterRule;

/* Bits masked out have no effect in this stated subset, e.g. disabled ZFUNC. */
static const RegisterRule rules[] = {
    { 0x8000, ~UINT32_C(0xc0), 0 },       /* CL: ordinary transforms, no Z clamp. */
    { 0x8001, UINT32_MAX, 0 },           /* No user clip/cull distances. */
    { 0x8004, UINT32_MAX, 0 },           /* One render-target layer. */
    { 0x8005, ~UINT32_C(1), 0 },        /* Only center perspective barycentrics. */
    { 0x8090, ~UINT32_C(0x27fc), 0 },    /* No cull, polygon offset or multiview. */
    { 0x80a0, ~UINT32_C(0x121f), 0 },    /* Normal raster mode/direction/rotation. */
    { 0x80a1, ~UINT32_C(0x200000), 0xc00000 }, /* Sysmem, rendering pass. */
    { 0x80a2, UINT32_MAX, 0 }, { 0x80a3, UINT32_MAX, 4 }, /* One sample. */
    { 0x80a4, UINT32_MAX, 0 },           /* Default sample locations. */
    { 0x8100, UINT32_MAX, 0 },           /* No LRZ. */
    { 0x8114, UINT32_MAX, 0 },
    { 0x8800, ~UINT32_C(0x200000), 0xc00000 },
    { 0x8801, ~UINT32_C(0x78), 0 },      /* FS active, no UBWC/conservative raster. */
    { 0x8802, UINT32_MAX, 0 }, { 0x8803, UINT32_MAX, 4 },
    { 0x8804, UINT32_MAX, 0 },
    { 0x8809, ~UINT32_C(0x401), 0 }, { 0x880a, UINT32_MAX, 0 },
    { 0x880b, UINT32_MAX, 0 },
    { 0x880e, UINT32_MAX, 0 }, { 0x880f, UINT32_MAX, 0 }, /* No dither/sRGB. */
    { 0x8810, UINT32_MAX, 0 },
    { 0x8864, 0x100, 0 },              /* No alpha test. */
    { 0x8865, 0xffff, 0 },              /* No blend/dual color/alpha coverage. */
    { 0x8871, ~UINT32_C(0x1c), 0 },     /* Depth test/write/read/clamp/bounds off. */
    { 0x8880, 7, 0 },                  /* Stencil disabled, front and back. */
    { 0x8890, UINT32_MAX, 0 },          /* Sysmem window offset. */
    { 0x8898, UINT32_MAX, 0 },
    { 0x9101, 0xff0000ff, 0 }, { 0x9311, 0xff0000ff, 0 },
    { 0x9104, UINT32_MAX, 0xffff }, { 0x9314, UINT32_MAX, 0xffff },
    { 0x9108, UINT32_MAX, 3 },          /* Filled triangles. */
    { 0x9305, UINT32_MAX, 0 }, { 0x9306, UINT32_MAX, 1 }, /* No streamout. */
    { 0x9980, UINT32_MAX, 0 }, { 0x9981, UINT32_MAX, 3 },
    { 0x9b00, ~UINT32_C(6), 0 },        /* No restart; order flags irrelevant here. */
    { 0xa006, UINT32_MAX, 0 }, { 0xa007, UINT32_MAX, 0 },
    { 0xa008, UINT32_MAX, 0 },          /* No multiview/instanced fetch. */
    { 0xa801, UINT32_MAX, 0 },
    { 0xa81b, UINT32_MAX, 0 },
    { 0xa823, UINT32_MAX, 0x100 },      /* VS enabled, no resource descriptors. */
    { 0xa83b, UINT32_MAX, 0 }, { 0xa863, UINT32_MAX, 0 }, { 0xa894, UINT32_MAX, 0 },
    { 0xa981, UINT32_MAX, 0 }, { 0xa982, UINT32_MAX, 0 },
    { 0xa989, ~UINT32_C(0x100), 0 },    /* No SP blend/dual color/coverage. */
    { 0xa98a, UINT32_MAX, 0 },
    { 0xa98c, UINT32_MAX, 0xfcfcfc00 }, /* No depth/samplemask/stencil outputs. */
    { 0xab04, UINT32_MAX, 0x100 },
    { 0xb300, UINT32_MAX, 0 }, { 0xb301, UINT32_MAX, 4 },
    { 0xb307, UINT32_MAX, 0 }, { 0xb4d1, UINT32_MAX, 0 },
    { 0xb800, ~UINT32_C(0xff), 0x100 }, /* Enabled, bounded constant allocation. */
    { 0xb801, UINT32_MAX, 0 }, { 0xb802, UINT32_MAX, 0 }, { 0xb803, UINT32_MAX, 0 },
    { 0xb983, UINT32_MAX, 0xfcfcfcfc }, { 0xb984, 0xffffff00, 0xfcfcfc00 },
    { 0xb985, UINT32_MAX, 0xfcfcfcfc }, { 0xb986, UINT32_MAX, 0xfcfc },
    { 0xbb10, ~UINT32_C(0xff), 0x100 },
};

static const uint32_t variable_regs[] = {
    0x8010, 0x8011, 0x8012, 0x8013, 0x8014, 0x8015,
    0x80b0, 0x80b1, 0x80d0, 0x80d1, 0x80f0, 0x80f1,
    0x880c, 0x880d, 0x9301, 0x9b01,
    0x9e0b, 0x9e0c, 0x9e0d, 0x9e1c,
    0xa000, 0xa001, 0xa009, 0xa00e, 0xa00f, 0xa010, 0xa011, 0xa012, 0xa013,
    0xa090, 0xa091, 0xa0d0, 0xa800, 0xa803, 0xa813, 0xa81c, 0xa81d, 0xa824,
    0xa980, 0xa983, 0xa984, 0xa98b, 0xa98d, 0xab05, 0xb980,
};

bool adreno_raster_register_known(uint32_t reg)
{
    if ((reg >= 0x8820 && reg <= 0x885f && (reg & 7) != 7) ||
        (reg >= 0xa98e && reg <= 0xa99d) ||
        (reg >= 0xa010 && reg <= 0xa0ef) ||
        (reg >= 0xa802 && reg <= 0xa81a) ||
        (reg >= 0x9200 && reg <= 0x920f) ||
        (reg >= 0x9212 && reg <= 0x9215) || reg == 0x9304) {
        return true;
    }
    for (size_t i = 0; i < sizeof(rules) / sizeof(rules[0]); i++) {
        if (rules[i].reg == reg) {
            return true;
        }
    }
    for (size_t i = 0; i < sizeof(variable_regs) / sizeof(variable_regs[0]); i++) {
        if (variable_regs[i] == reg) {
            return true;
        }
    }
    return false;
}

static bool driver_register_known(uint32_t reg);

bool adreno_raster_register_known_caps(uint32_t reg, uint32_t caps)
{
    if (adreno_raster_register_known(reg)) {
        return true;
    }
    if ((caps & ADRENO_RASTER_CAP_INDEXED_DRAW) &&
        reg >= 0x9e04 && reg <= 0x9e07) {
        return true;
    }
    if ((caps & ADRENO_RASTER_CAP_PRIMITIVES) && reg == 0x9803) {
        return true;
    }
    if ((caps & ADRENO_RASTER_CAP_DEPTH) &&
        ((reg >= 0x8870 && reg <= 0x8876) || reg == 0x8114)) {
        return true;
    }
    if ((caps & ADRENO_RASTER_CAP_STENCIL) &&
        ((reg >= 0x8880 && reg <= 0x8889) || reg == 0x8115)) {
        return true;
    }
    if ((caps & ADRENO_RASTER_CAP_BLEND_MASK) &&
        reg >= 0x8860 && reg <= 0x8863) {
        return true;
    }
    if ((caps & ADRENO_RASTER_CAP_TEXTURES) &&
        (reg == 0xa822 || reg == 0xa8a0 || reg == 0xa8a1 ||
         reg == 0xa8a8 || reg == 0xa8a9 ||
         reg == 0xa9a7 || reg == 0xa9e0 || reg == 0xa9e1 ||
         reg == 0xa9e4 || reg == 0xa9e5)) {
        return true;
    }
    if ((caps & ADRENO_RASTER_CAP_UBWC) && reg >= 0x8903 && reg <= 0x891a) {
        return true;
    }
    if ((caps & ADRENO_RASTER_CAP_G5_EXT) &&
        ((reg >= 0xab10 && reg <= 0xab19) || (reg >= 0xbb20 && reg <= 0xbb29))) {
        return true;
    }
    if ((caps & ADRENO_RASTER_CAP_DRIVER_STATE) &&
        driver_register_known(reg)) {
        return true;
    }
    return false;
}

/*
 * State that a complete driver writes on every pass. A draw needs the listed
 * value: any other one selects a feature that this pipeline does not have.
 * Registers in driver_storage have no effect on what a supported draw writes
 * (caches, power, debug, points, state behind a feature bit checked above).
 */
static const RegisterRule driver_rules[] = {
    { 0x8099, UINT32_MAX, 0 }, { 0x809b, UINT32_MAX, 0 }, /* conservative, SIV */
    { 0x80af, UINT32_MAX, 0 }, { 0x8101, UINT32_MAX, 0 },
    { 0x8109, UINT32_MAX, 0 }, { 0x8110, UINT32_MAX, 0 }, /* sample frequency */
    { 0x8818, UINT32_MAX, 0 }, { 0x8819, UINT32_MAX, 0 },
    { 0x881a, UINT32_MAX, 0 }, { 0x881b, UINT32_MAX, 0 },
    { 0x881c, UINT32_MAX, 0 }, { 0x881d, UINT32_MAX, 0 },
    { 0x881e, UINT32_MAX, 0 }, { 0x88f0, UINT32_MAX, 0 },
    { 0x88f4, UINT32_MAX, 0 },                            /* shading rate */
    { 0x9107, UINT32_MAX, 0 }, { 0x9210, UINT32_MAX, 0 },
    { 0x9211, UINT32_MAX, 0 }, { 0x9236, UINT32_MAX, 0 }, /* point coordinates */
    { 0x9300, UINT32_MAX, 0 }, { 0x9802, UINT32_MAX, 0 },
    { 0x9806, UINT32_MAX, 0 }, { 0x9808, UINT32_MAX, 0 },
    { 0x980a, UINT32_MAX, 0 },
    { 0xa9a8, UINT32_MAX, 0 }, { 0xab20, UINT32_MAX, 0 },
    { 0xb182, UINT32_MAX, 0 }, { 0xb183, UINT32_MAX, 0 },
    { 0xb304, UINT32_MAX, 0 },                            /* sample positions */
    { 0xbb11, UINT32_MAX, 0 },
};

static const struct { uint32_t first, last; } driver_storage[] = {
    { 0x0e12, 0x0e12 }, { 0x8006, 0x8006 }, { 0x8016, 0x808f },
    { 0x8091, 0x8092 }, { 0x8094, 0x8098 }, { 0x80b2, 0x80cf },
    { 0x80d2, 0x80ef }, { 0x8102, 0x8102 },
    { 0x8600, 0x8600 }, { 0x8811, 0x8811 },
    { 0x8878, 0x8879 }, { 0x88c0, 0x88c1 }, { 0x88d3, 0x88d4 },
    { 0x8900, 0x8902 }, { 0x8e01, 0x8e01 },
    { 0x8e04, 0x8e04 }, { 0x8e07, 0x8e07 }, { 0x9216, 0x9216 },
    { 0x9600, 0x9600 }, { 0x9602, 0x9602 }, { 0x9804, 0x9805 },
    { 0x9b07, 0x9b07 }, { 0x9e72, 0x9e72 }, { 0xa002, 0xa005 },
    { 0xa0f8, 0xa0f8 }, { 0xa81e, 0xa821 }, { 0xa825, 0xa825 },
    { 0xa985, 0xa988 }, { 0xa99e, 0xa9a6 }, { 0xa9a9, 0xa9a9 }, { 0xab00, 0xab00 },
    { 0xae00, 0xae00 }, { 0xae03, 0xae04 }, { 0xae0f, 0xae0f },
    { 0xb309, 0xb309 }, { 0xb600, 0xb600 }, { 0xb605, 0xb605 },
    { 0xb982, 0xb982 }, { 0xbe00, 0xbe01 }, { 0xbe04, 0xbe04 },
};

/* Fields that a complete driver fills in although they do nothing here. */
static uint32_t driver_unused_bits(uint32_t reg, uint32_t value)
{
    switch (reg) {
    case 0x80a1: case 0x8800:
        return 0x07000000; /* LRZ feedback: GRAS_LRZ_CNTL turns LRZ off. */
    case 0x9104: case 0x9314: /* No shading rate output, as for the others. */
        return ((value >> 16) & 0xff) == 0xff ? 0x00ff0000 : 0;
    case 0x8005: case 0x8809:
        return 0xc8; /* IJ_LINEAR_PIXEL and COORD_MASK of x and y, see configure() */
    case 0xb984:
        return 0xff00;
    case 0xb985:
        return 0xffff0000;
    case 0xa008:
        return ~UINT32_C(1); /* Views matter only with ENABLE. */
    case 0xa823: case 0xab04:
        return 0xc; /* Bindless IBO and UBO: no shader can use them yet. */
    default:
        return 0;
    }
}

static bool driver_register_known(uint32_t reg)
{
    if (reg >= 0x8827 && reg <= 0x885f && (reg & 7) == 7) {
        return true; /* RB_MRT[n].BASE_GMEM: no GMEM in a sysmem pass */
    }
    for (size_t i = 0; i < sizeof(driver_rules) / sizeof(driver_rules[0]); i++) {
        if (driver_rules[i].reg == reg) {
            return true;
        }
    }
    for (size_t i = 0; i < sizeof(driver_storage) / sizeof(driver_storage[0]); i++) {
        if (reg >= driver_storage[i].first && reg <= driver_storage[i].last) {
            return true;
        }
    }
    return false;
}

typedef struct Shader {
    uint64_t va;
    size_t bytes;
    uint8_t *code;
    const uint32_t *constants;
    const uint8_t *constant_valid;
    size_t constant_dwords;
    AdrenoIR3PreambleMode preamble;
    uint32_t *preamble_constants; /* this draw's copy, freed after it */
    uint8_t *preamble_valid;
    unsigned full_vec4, half_vec4;
    bool merged;
    unsigned ntex, nsamp;
    uint64_t tex_const_va, tex_samp_va;
} Shader;

#define RASTER_VARYINGS 128

typedef struct VertexFetch {
    uint64_t base;
    uint32_t size, stride;
} VertexFetch;

typedef struct VertexAttribute {
    unsigned fetch, components, reg, offset;
    bool instanced, half; /* half: binary16 in memory */
    uint32_t step_rate;
} VertexAttribute;

typedef struct ColorTarget {
    uint64_t base, array_pitch;
    uint32_t pitch;
    unsigned reg, pixel_bytes, format, tile_mode;
    bool half; /* the shader's output is binary16 */
    bool swap_rb; /* color swap WXYZ: blue is the first byte in memory */
    bool enabled;
    bool blend_enable;
    bool ubwc_enabled;
    uint64_t flag_base, flag_array_pitch;
    uint32_t flag_pitch;
    uint8_t write_mask;
    uint32_t blend_control;
} ColorTarget;

typedef struct DepthConfig {
    bool test_enable, write_enable, clamp_enable;
    unsigned func, format, pixel_bytes;
    uint64_t base, array_pitch;
    uint32_t pitch;
} DepthConfig;

typedef struct StencilConfig {
    bool enable, enable_bf, separate;
    unsigned func, fail_op, zpass_op, zfail_op;
    unsigned func_bf, fail_bf, zpass_bf, zfail_bf;
    uint8_t ref, mask, wrmask;
    uint8_t bf_ref, bf_mask, bf_wrmask;
    uint64_t base, array_pitch;
    uint32_t pitch;
} StencilConfig;

typedef struct BindlessBase {
    uint64_t base;
    uint32_t stride; /* 0 = disabled, 16 or 64 bytes per descriptor */
} BindlessBase;

typedef struct RasterConfig {
    uint32_t caps;
    AdrenoIR3HalfConstants half_constants;
    Shader shader[2];
    ColorTarget color[8];
    DepthConfig depth;
    StencilConfig stencil;
    BindlessBase bindless[5];
    bool fs_depth_export;
    unsigned fs_depth_reg;
    float blend_const[4];
    uint32_t color_count;
    uint32_t index_offset, instance_offset;
    unsigned fetch_count, attribute_count, varying_count, bary_reg, linear_reg, xy_reg;
    unsigned prefetch_count;
    uint32_t prefetch[4], prefetch_index[4];
    VertexFetch fetch[32];
    VertexAttribute attribute[32];
    unsigned varying_source[RASTER_VARYINGS];
    uint8_t varying_valid[RASTER_VARYINGS];
    bool varying_flat[RASTER_VARYINGS], flat, provoking_last;
    uint32_t count, instances, prim_type, clip_control, add_offset, su_cntl;
    bool indexed, primitive_restart, d3d_vertex_ordering;
    unsigned index_bytes;
    uint64_t index_base;
    uint32_t first_index, max_indices, restart_index;
    unsigned position_reg, vertexid_reg, instanceid_reg;
    int32_t xmin, ymin, xmax, ymax;
    float viewport[6];
} RasterConfig;

typedef struct RasterRun {
    const AdrenoSPOps *ops;
    void *opaque;
    const AdrenoRasterLimits *limits;
    AdrenoRasterResult *r;
    RasterConfig config;
    uint64_t budget;
    bool again; /* A shared pixel needs a derivative: do all of it alone. */
    struct BandMemory *band; /* Non-NULL only during speculative work. */
    struct Quad *quad; /* The last 2x2 quad of the triangle in progress. */
} RasterRun;

typedef struct Vertex {
    /* Exact signed 24.8 framebuffer coordinates; no guessed rounding rule. */
    int32_t x, y;
    double clip_x, clip_y, clip_z, clip_w;
    uint32_t varying[RASTER_VARYINGS];
} Vertex;

static bool fail(RasterRun *run, AdrenoRasterStatus status)
{
    run->r->status = status;
    return false;
}

static bool read_reg(RasterRun *run, uint32_t reg, uint32_t *value)
{
    if (!run->ops->read_reg(run->opaque, reg, value)) {
        run->r->fault_register = reg;
        return fail(run, ADRENO_RASTER_REGISTER_FAULT);
    }
    return true;
}

static bool state_fault(RasterRun *run, uint32_t reg, uint32_t value)
{
    run->r->fault_register = reg;
    run->r->fault_register_value = value;
    return fail(run, ADRENO_RASTER_UNSUPPORTED_STATE);
}

static bool read_va(RasterRun *run, uint32_t reg, uint64_t *value)
{
    uint32_t lo, hi;
    if (!read_reg(run, reg, &lo) || !read_reg(run, reg + 1, &hi)) {
        return false;
    }
    *value = lo | ((uint64_t)hi << 32);
    return true;
}

static float bits_float(uint32_t bits)
{
    float f;
    memcpy(&f, &bits, sizeof(f));
    return f;
}

static uint32_t little_u32(const uint8_t *p)
{
    return p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) |
           ((uint32_t)p[3] << 24);
}

static void ubwc_block_dims(unsigned cpp, unsigned *bw, unsigned *bh)
{
    *bw = cpp == 16 ? 4u : cpp == 8 ? 8u : 16u;
    *bh = 4u;
}

static void swap_bytes(uint8_t *a, uint8_t *b)
{
    uint8_t byte = *a;

    *a = *b;
    *b = byte;
}

static bool blend_control_valid(uint32_t bc);

static bool configure(RasterRun *run)
{
    RasterConfig *c = &run->config;
    uint32_t value, init, instances, ids, output, map, pack, interp_cntl;
    bool input_used[ADRENO_IR3_GPRS] = { false };
#define READ(reg, dst) do { if (!read_reg(run, reg, &(dst))) { return false; } } while (0)
    READ(0x9e0b, init);
    /* Bit 14 is ORed by SQE; high byte is its draw tag, not a primitive flag. */
    if (init & ~UINT32_C(0xff004fff)) {
        return state_fault(run, 0x9e0b, init);
    }
    uint32_t prim_type = init & 0x3fu;
    uint32_t src_sel = (init >> 6) & 3u;
    uint32_t vis_cull = (init >> 8) & 3u;
    uint32_t index_size = (init >> 10) & 3u;
    if (vis_cull > 1) {
        return state_fault(run, 0x9e0b, init);
    }
    if (prim_type == 4) {
        c->prim_type = 4;
    } else if ((c->caps & ADRENO_RASTER_CAP_PRIMITIVES) &&
               (prim_type == 5 || prim_type == 6)) {
        c->prim_type = prim_type;
    } else {
        return state_fault(run, 0x9e0b, init);
    }
    if (src_sel == 2) {
        if (index_size != 0) {
            return state_fault(run, 0x9e0b, init);
        }
        c->indexed = false;
    } else if (src_sel == 0 && (c->caps & ADRENO_RASTER_CAP_INDEXED_DRAW)) {
        if (index_size > 2) {
            return state_fault(run, 0x9e0b, init);
        }
        c->indexed = true;
        c->index_bytes = 1u << index_size;
    } else {
        return state_fault(run, 0x9e0b, init);
    }
    if (init & 0x100) {
        READ(0x9e1c, value);
        if (value != 1) {
            return state_fault(run, 0x9e1c, value);
        }
    }
    READ(0x9e0c, instances);
    READ(0x9e0d, c->count);
    bool inst_ok = (c->caps & ADRENO_RASTER_CAP_INSTANCING) ? (instances >= 1) :
                                                              (instances == 1);
    if (!inst_ok) {
        return state_fault(run, 0x9e0c, instances);
    }
    c->instances = instances;
    if (!c->count || c->count < 3) {
        return state_fault(run, 0x9e0d, c->count);
    }
    run->r->vertex_count = c->count;
    if (c->count > run->limits->max_vertices ||
        (uint64_t)c->instances * c->count > run->limits->max_vertices) {
        return fail(run, ADRENO_RASTER_RESOURCE_LIMIT);
    }
    uint32_t rb_blend_enable = 0, sp_blend_enable = 0, rb_flag_mrts = 0;
    for (size_t i = 0; i < sizeof(rules) / sizeof(rules[0]); i++) {
        const RegisterRule *rule = &rules[i];
        uint32_t mask = rule->mask;
        uint32_t expected = rule->value;
        READ(rule->reg, value);
        if (rule->reg == 0x8090 && (c->caps & ADRENO_RASTER_CAP_FACE_CULL)) {
            mask = ~UINT32_C(0x27ff);
            c->su_cntl = value & 7u;
        } else if (rule->reg == 0x8801 && (c->caps & ADRENO_RASTER_CAP_UBWC)) {
            /* Allow FLAG_MRTS(16..23) in RB_RENDER_CNTL; depth UBWC stays rejected */
            mask = ~UINT32_C(0x00ff0078);
            rb_flag_mrts = (value >> 16) & 0xffu;
        } else if (rule->reg == 0x9b00 &&
                   (c->caps & ADRENO_RASTER_CAP_PRIMITIVES)) {
            mask = ~UINT32_C(7);
            c->primitive_restart = (value & 1u) != 0;
            c->d3d_vertex_ordering = (value & 4u) != 0;
            c->provoking_last = (value & 2u) != 0;
        } else if (rule->reg == 0x8871 && (c->caps & ADRENO_RASTER_CAP_DEPTH)) {
            /* Allow Z_TEST_ENABLE(0), Z_WRITE_ENABLE(1), ZFUNC(2..4), Z_CLAMP(5), Z_READ(6) */
            mask = ~UINT32_C(0x7f);
            c->depth.test_enable = (value & 1u) != 0;
            c->depth.write_enable = (value & 2u) != 0;
            c->depth.func = (value >> 2) & 7u;
            c->depth.clamp_enable = (value & 0x20u) != 0;
        } else if (rule->reg == 0x8114 && (c->caps & ADRENO_RASTER_CAP_DEPTH)) {
            mask = ~UINT32_C(1);
        } else if (rule->reg == 0x8880 && (c->caps & ADRENO_RASTER_CAP_STENCIL)) {
            mask = 0;
            c->stencil.enable = (value & 1u) != 0;
            c->stencil.enable_bf = (value & 2u) != 0;
            c->stencil.func = (value >> 8) & 7u;
            c->stencil.fail_op = (value >> 11) & 7u;
            c->stencil.zpass_op = (value >> 14) & 7u;
            c->stencil.zfail_op = (value >> 17) & 7u;
            c->stencil.func_bf = (value >> 20) & 7u;
            c->stencil.fail_bf = (value >> 23) & 7u;
            c->stencil.zpass_bf = (value >> 26) & 7u;
            c->stencil.zfail_bf = (value >> 29) & 7u;
        } else if (rule->reg == 0x8865 && (c->caps & ADRENO_RASTER_CAP_BLEND_MASK)) {
            /* Allow ENABLE_BLEND(0..7) and INDEPENDENT_BLEND(8); reject dual-color/a2c */
            mask = 0xfe00u;
            rb_blend_enable = value & 0xffu;
        } else if (rule->reg == 0xa989 && (c->caps & ADRENO_RASTER_CAP_BLEND_MASK)) {
            mask = ~UINT32_C(0x1ff);
            sp_blend_enable = value & 0xffu;
        } else if (rule->reg == 0xa98c && (c->caps & ADRENO_RASTER_CAP_G5_EXT)) {
            /* Allow SP_FS_OUTPUT_CNTL0.DEPTH_REGID (bits 15:8); keep sampmask/stencilref 0xfc */
            mask = UINT32_C(0xffff00ff);
            expected = UINT32_C(0xfcfc0000);
            unsigned dreg = (value >> 8) & 0xffu;
            if (dreg != 0xfcu) {
                if (dreg >= ADRENO_IR3_GPRS) {
                    return state_fault(run, rule->reg, value);
                }
                c->fs_depth_export = true;
                c->fs_depth_reg = dreg;
            }
        } else if ((rule->reg == 0xa823 || rule->reg == 0xab04) &&
                   (c->caps & ADRENO_RASTER_CAP_TEXTURES)) {
            /* Allow NTEX (9..16), NSAMP (17..21), plus BINDLESS_TEX/SAMP (0..1) in G5 */
            mask = (c->caps & ADRENO_RASTER_CAP_G5_EXT) ?
                   ~UINT32_C(0x003ffe03) : ~UINT32_C(0x003ffe00);
            unsigned st = rule->reg == 0xab04 ? 1 : 0;
            c->shader[st].ntex = (value >> 9) & 0xffu;
            c->shader[st].nsamp = (value >> 17) & 0x1fu;
        }
        if (c->caps & ADRENO_RASTER_CAP_DRIVER_STATE) {
            mask &= ~driver_unused_bits(rule->reg, value);
            expected &= mask;
        }
        if ((value & mask) != expected) {
            return state_fault(run, rule->reg, value);
        }
    }
    if (c->caps & ADRENO_RASTER_CAP_DRIVER_STATE) {
        for (size_t i = 0; i < sizeof(driver_rules) / sizeof(driver_rules[0]); i++) {
            READ(driver_rules[i].reg, value);
            if ((value & driver_rules[i].mask) != driver_rules[i].value) {
                return state_fault(run, driver_rules[i].reg, value);
            }
        }
        READ(0xab00, value);
        c->half_constants = value & 1 ? ADRENO_IR3_HALF_CONST_DEMOTED :
                                        ADRENO_IR3_HALF_CONST_PACKED;
    }
    if (c->caps & ADRENO_RASTER_CAP_G5_EXT) {
        for (unsigned b = 0; b < 5; b++) {
            uint64_t raw_base;
            if (!read_va(run, 0xab10 + b * 2, &raw_base)) {
                return false;
            }
            unsigned desc_sz = raw_base & 3u;
            if (desc_sz == 2) {
                return state_fault(run, 0xab10 + b * 2, (uint32_t)raw_base);
            }
            c->bindless[b].base = raw_base & ~UINT64_C(3);
            c->bindless[b].stride = desc_sz == 1 ? 16u : desc_sz == 3 ? 64u : 0u;
        }
    }
    if (c->caps & ADRENO_RASTER_CAP_TEXTURES) {
        static const uint32_t tc_reg[2] = { 0xa8a8, 0xa9e4 };
        static const uint32_t ts_reg[2] = { 0xa8a0, 0xa9e0 };
        for (unsigned st = 0; st < 2; st++) {
            if (c->shader[st].ntex) {
                if (!read_va(run, tc_reg[st], &c->shader[st].tex_const_va)) {
                    return false;
                }
            }
            if (c->shader[st].nsamp) {
                if (!read_va(run, ts_reg[st], &c->shader[st].tex_samp_va)) {
                    return false;
                }
            }
        }
    }
    if ((c->caps & ADRENO_RASTER_CAP_BLEND_MASK) &&
        rb_blend_enable != sp_blend_enable) {
        return state_fault(run, 0xa989, sp_blend_enable);
    }
    if (c->caps & ADRENO_RASTER_CAP_BLEND_MASK) {
        for (unsigned i = 0; i < 4; i++) {
            READ(0x8860 + i, value);
            c->blend_const[i] = bits_float(value);
            if (!isfinite(c->blend_const[i])) {
                return state_fault(run, 0x8860 + i, value);
            }
        }
    }
    if (c->depth.test_enable || c->depth.write_enable ||
        (c->stencil.enable && !c->stencil.separate)) {
        if (c->stencil.enable) {
            READ(0x8881, value);
            if (value & ~UINT32_C(3)) {
                return state_fault(run, 0x8881, value);
            }
            c->stencil.separate = (value & 1u) != 0;
        }
        if (c->depth.test_enable || c->depth.write_enable ||
            (c->stencil.enable && !c->stencil.separate)) {
            READ(0x8872, value);
            unsigned dfmt = value & 7u;
            if ((value & ~UINT32_C(0x1f)) ||
                (dfmt != 1 && dfmt != 2 && dfmt != 4)) {
                return state_fault(run, 0x8872, value);
            }
            if (c->stencil.enable && !c->stencil.separate && dfmt != 2) {
                return state_fault(run, 0x8872, value);
            }
            c->depth.format = dfmt;
            c->depth.pixel_bytes = dfmt == 1 ? 2 : 4;
            READ(0x8873, value);
            if (!value || (value >> 14)) {
                return state_fault(run, 0x8873, value);
            }
            c->depth.pitch = value << 6;
            READ(0x8874, value);
            if (!value || (value >> 28)) {
                return state_fault(run, 0x8874, value);
            }
            c->depth.array_pitch = (uint64_t)value << 6;
            if (!read_va(run, 0x8875, &c->depth.base)) {
                return false;
            }
            if (c->depth.array_pitch < c->depth.pitch ||
                c->depth.array_pitch - 1 > UINT64_MAX - c->depth.base) {
                return state_fault(run, 0x8874, value);
            }
        }
    }
    if (c->stencil.enable) {
        READ(0x8887, value);
        c->stencil.ref = value & 0xffu;
        c->stencil.bf_ref = (value >> 8) & 0xffu;
        READ(0x8888, value);
        c->stencil.mask = value & 0xffu;
        c->stencil.bf_mask = (value >> 8) & 0xffu;
        READ(0x8889, value);
        c->stencil.wrmask = value & 0xffu;
        c->stencil.bf_wrmask = (value >> 8) & 0xffu;
        if (c->stencil.separate) {
            READ(0x8882, value);
            if (!value || (value >> 12)) {
                return state_fault(run, 0x8882, value);
            }
            c->stencil.pitch = value << 6;
            READ(0x8883, value);
            if (!value || (value >> 24)) {
                return state_fault(run, 0x8883, value);
            }
            c->stencil.array_pitch = (uint64_t)value << 6;
            if (!read_va(run, 0x8884, &c->stencil.base)) {
                return false;
            }
            if (c->stencil.array_pitch < c->stencil.pitch ||
                c->stencil.array_pitch - 1 > UINT64_MAX - c->stencil.base) {
                return state_fault(run, 0x8883, value);
            }
        }
    }
    if (c->primitive_restart) {
        if (!c->indexed) {
            return state_fault(run, 0x9b00, 1);
        }
        READ(0x9803, c->restart_index);
    }
    if (c->prim_type == 4 && !c->primitive_restart && (c->count % 3)) {
        return state_fault(run, 0x9e0d, c->count);
    }
    if (c->indexed) {
        if (!read_va(run, 0x9e04, &c->index_base)) {
            return false;
        }
        READ(0x9e06, c->first_index);
        READ(0x9e07, c->max_indices);
        if (!c->max_indices || c->first_index > c->max_indices ||
            c->count > c->max_indices - c->first_index) {
            return state_fault(run, 0x9e07, c->max_indices);
        }
        uint64_t end_bytes = (uint64_t)(c->first_index + c->count) * c->index_bytes;
        if (!end_bytes || end_bytes - 1 > UINT64_MAX - c->index_base) {
            return state_fault(run, 0x9e04, (uint32_t)c->index_base);
        }
    }
    READ(0x8865, value);
    if (!(value & 0x10000)) { /* Single sample must not be masked. */
        return state_fault(run, 0x8865, value);
    }
    READ(0x8000, c->clip_control);
    READ(0xa800, value);
    /* EARLYPREAMBLE: when the preamble runs, not what it does. */
    if (value & ~(c->caps & ADRENO_RASTER_CAP_DRIVER_STATE ?
                  UINT32_C(0x3fffff) : UINT32_C(0x1fffff))) {
        return state_fault(run, 0xa800, value);
    }
    c->shader[0].merged = value & 0x100000;
    c->shader[0].full_vec4 = (value >> 7) & 63;
    c->shader[0].half_vec4 = (value >> 1) & 63;
    READ(0xa980, value);
    /*
     * VARYING, INOUTREGOVERLAP, LODPIXMASK and PIXLODENABLE (helpers) tell the
     * hardware what the shader shows. A sample that needs a derivative is
     * refused in raster_tex_sample_from_vas().
     */
    if (value & ~(c->caps & ADRENO_RASTER_CAP_DRIVER_STATE ?
                  UINT32_C(0x95dfffff) : UINT32_C(0x811fffff))) {
        return state_fault(run, 0xa980, value);
    }
    c->shader[1].merged = value & 0x80000000;
    c->shader[1].full_vec4 = (value >> 7) & 63;
    c->shader[1].half_vec4 = (value >> 1) & 63;
    READ(0xb980, ids);
    if (c->caps & ADRENO_RASTER_CAP_DRIVER_STATE) {
        /* THREADSIZE and VARYINGS must match SP_PS_CNTL_0. */
        if (ids != (((value >> 20) & 1) | ((value >> 21) & 2))) {
            return state_fault(run, 0xb980, ids);
        }
    } else if (ids != ((value >> 20) & 1)) {
        return state_fault(run, 0xb980, ids);
    }
    READ(0xa000, value);
    c->fetch_count = value & 63;
    c->attribute_count = (value >> 8) & 63;
    if (value & ~UINT32_C(0x3f3f) || c->fetch_count > 32 ||
        c->attribute_count > 32 || (!c->fetch_count != !c->attribute_count)) {
        return state_fault(run, 0xa000, value);
    }
    for (unsigned i = 0; i < c->fetch_count; i++) {
        VertexFetch *fetch = &c->fetch[i];
        if (!read_va(run, 0xa010 + i * 4, &fetch->base)) {
            return false;
        }
        READ(0xa012 + i * 4, fetch->size);
        READ(0xa013 + i * 4, fetch->stride);
        if (fetch->stride > 4095) {
            return state_fault(run, 0xa013 + i * 4, fetch->stride);
        }
    }
    for (unsigned i = 0; i < c->attribute_count; i++) {
        VertexAttribute *attr = &c->attribute[i];
        uint32_t decode, dest;
        READ(0xa090 + i * 2, decode);
        READ(0xa091 + i * 2, value);
        attr->instanced = (c->caps & ADRENO_RASTER_CAP_INSTANCING) &&
                          ((decode & (UINT32_C(1) << 17)) != 0);
        attr->step_rate = value;
        if (!attr->instanced && value != 1) {
            return state_fault(run, 0xa091 + i * 2, value);
        }
        attr->fetch = decode & 31;
        attr->offset = (decode >> 5) & 4095;
        /* Native F32 x1..x4, no swap. UNK30 follows Mesa. */
        unsigned format = (decode >> 20) & 255;
        attr->components = format == 0x4a ? 1 : format == 0x67 ? 2 :
                           format == 0x74 ? 3 : format == 0x82 ? 4 : 0;
        if (format == 0x62 && (c->caps & ADRENO_RASTER_CAP_DRIVER_STATE)) {
            attr->components = 4;
            attr->half = true;
        }
        uint32_t decode_allow = (c->caps & ADRENO_RASTER_CAP_INSTANCING) ?
                                UINT32_C(0x0ff3ffff) : UINT32_C(0x0ff1ffff);
        if ((decode & ~decode_allow) != 0xc0000000 ||
            !attr->components || attr->fetch >= c->fetch_count) {
            return state_fault(run, 0xa090 + i * 2, decode);
        }
        READ(0xa0d0 + i, dest);
        attr->reg = (dest >> 4) & 255;
        if ((dest & ~UINT32_C(0xff0)) != (1U << attr->components) - 1 ||
            attr->reg + attr->components > ADRENO_IR3_GPRS) {
            return state_fault(run, 0xa0d0 + i, dest);
        }
        for (unsigned k = 0; k < attr->components; k++) {
            if (input_used[attr->reg + k]) {
                return state_fault(run, 0xa0d0 + i, dest);
            }
            input_used[attr->reg + k] = true;
        }
    }
    READ(0xa001, ids);
    c->vertexid_reg = ids & 255;
    c->instanceid_reg = (ids >> 8) & 255;
    if ((ids >> 16) != 0xfcfc) {
        return state_fault(run, 0xa001, ids);
    }
    const unsigned system_regs[] = { c->vertexid_reg, c->instanceid_reg };
    for (unsigned i = 0; i < 2; i++) {
        unsigned reg = system_regs[i];
        if (reg != 252 && (reg >= ADRENO_IR3_GPRS ||
            input_used[reg] ||
            (i && reg == system_regs[0]))) {
            return state_fault(run, 0xa001, ids);
        }
    }
    READ(0xa009, c->add_offset);
    READ(0xa00e, c->index_offset);
    READ(0xa00f, c->instance_offset);
    if (c->add_offset & ~3U ||
        (!c->indexed && c->index_offset > UINT32_MAX - (c->count - 1))) {
        return state_fault(run, 0xa009, c->add_offset);
    }
    if (c->instances > 1 && c->instance_offset > UINT32_MAX - (c->instances - 1)) {
        return state_fault(run, 0xa00f, c->instance_offset);
    }
    READ(0x9301, pack);
    unsigned stride = pack & 255, position_loc = (pack >> 8) & 255;
    /* A point size may be written, but only points have one. */
    unsigned psize_loc = (pack >> 16) & 255;
    if (stride < 4 || stride > RASTER_VARYINGS ||
        position_loc > stride - 4 || (pack >> 24) ||
        (psize_loc != 255 && (psize_loc >= stride ||
                              !(c->caps & ADRENO_RASTER_CAP_DRIVER_STATE)))) {
        return state_fault(run, 0x9301, pack);
    }
    READ(0x9b01, value);
    if (value != (stride | (psize_loc != 255) << 8)) {
        return state_fault(run, 0x9b01, value);
    }
    READ(0xa802, output);
    if (!output || output > 32) {
        return state_fault(run, 0xa802, output);
    }
    bool mapped[RASTER_VARYINGS] = { false }, position_found = false;
    for (unsigned i = 0; i < output; i++) {
        uint32_t descriptor;
        READ(0xa803 + i / 2, descriptor);
        descriptor = (descriptor >> (i % 2 * 16)) & 65535;
        READ(0xa813 + i / 4, map);
        unsigned loc = (map >> (i % 4 * 8)) & 255;
        unsigned reg = descriptor & 255, mask = descriptor >> 8;
        unsigned components = mask == 1 ? 1 : mask == 3 ? 2 :
                              mask == 7 ? 3 : mask == 15 ? 4 : 0;
        if (!components || loc + components > stride ||
            reg + components > ADRENO_IR3_GPRS) {
            return state_fault(run, 0xa803 + i / 2, descriptor);
        }
        for (unsigned k = 0; k < components; k++) {
            if (mapped[loc + k]) {
                return state_fault(run, 0xa813 + i / 4, map);
            }
            mapped[loc + k] = true;
            c->varying_source[loc + k] = reg + k;
        }
        if (loc == position_loc && components == 4) {
            c->position_reg = reg;
            position_found = true;
        }
    }
    if (!position_found) {
        return state_fault(run, 0x9301, pack);
    }
    READ(0x9304, value);
    c->varying_count = value & 255;
    if ((value & ~UINT32_C(0x100ff)) != 0xff00ff00 ||
        c->varying_count > position_loc ||
        !!(value & 0x10000) != !!c->varying_count) {
        return state_fault(run, 0x9304, value);
    }
    /* I/J at the pixel center: bit 0 with perspective, bit 3 linear on the screen. */
    READ(0x8005, interp_cntl);
    c->xy_reg = 252;
    if ((interp_cntl & 0xc0) == 0xc0) {
        /* COORD_MASK x and y: SV_Position.xy in 1/16 of a pixel. */
        READ(0xb985, value);
        c->xy_reg = (value >> 16) & 255;
        if (c->xy_reg > ADRENO_IR3_GPRS - 2) {
            return state_fault(run, 0xb985, value);
        }
    } else if (interp_cntl & 0xc0) {
        return state_fault(run, 0x8005, interp_cntl);
    }
    /* Turnip also sets the linear one for the size, when the shader reads the
     * position (tu_pipeline.cc, need_size). No register gets an I/J then. */
    bool size_only = (interp_cntl & 0xc8) == 0xc8 &&
                     (c->caps & ADRENO_RASTER_CAP_DRIVER_STATE);
    if (c->varying_count ? !(interp_cntl & 9) :
                           interp_cntl & (size_only ? 1 : 9)) {
        return state_fault(run, 0x8005, interp_cntl);
    }
    READ(0x8809, value);
    if (value != (c->varying_count ? 0x400U | interp_cntl : interp_cntl)) {
        return state_fault(run, 0x8809, value);
    }
    READ(0xb984, value);
    c->bary_reg = value & 255;
    c->linear_reg = (value >> 8) & 255;
    if ((interp_cntl & 1 ? c->bary_reg > ADRENO_IR3_GPRS - 2 :
                           c->bary_reg != 252) ||
        (interp_cntl & 8 ? c->linear_reg > ADRENO_IR3_GPRS - 2 &&
                           !(size_only && c->linear_reg == 252) :
                           c->linear_reg != 252)) {
        return state_fault(run, 0xb984, value);
    }
    if (c->caps & ADRENO_RASTER_CAP_DRIVER_STATE) {
        /*
         * SP_PS_INITIAL_TEX_LOAD: samples that are ready when the fragment
         * shader starts. ENDOFQUAD ends helper invocations, which the model
         * does not have. IJ_WRITE_DISABLE is for a shader without an I/J
         * input; the coordinates are then the perspective ones.
         */
        READ(0xa99e, value);
        c->prefetch_count = value & 7;
        if (c->prefetch_count &&
            (c->prefetch_count > 4 || (value & 0x20) || !c->varying_count ||
             !!(value & 8) != (c->bary_reg == 252) ||
             (c->bary_reg && c->bary_reg != 252))) {
            return state_fault(run, 0xa99e, value);
        }
        for (unsigned i = 0; i < c->prefetch_count; i++) {
            READ(0xa99f + i, value);
            unsigned mask = (value >> 22) & 15, src = value & 0x7f;
            /* TEX_PREFETCH_SAM */
            if (value >> 29 != 1 || (value & (1u << 27)) || !mask ||
                src + 1 >= c->varying_count) {
                return state_fault(run, 0xa99f + i, value);
            }
            c->prefetch[i] = value;
            READ(0xa9a3 + i, c->prefetch_index[i]);
            /* Bindless: the two IDs are the bases, and must be the same. */
            if ((value & (1u << 28)) &&
                ((value >> 7) & 15) != ((value >> 11) & 31)) {
                return state_fault(run, 0xa99f + i, value);
            }
        }
    }
    /* The linked output slots, not input register order, address BARY.F.
     * Only enabled varyings without point-coordinate replacement. */
    for (unsigned i = 0; i < c->varying_count; i++) {
        uint32_t disable, interp, replacement;
        READ(0x9212 + i / 32, disable);
        READ(0x9200 + i / 16, interp);
        READ(0x9208 + i / 16, replacement);
        if ((disable >> (i % 32)) & 1) {
            continue;
        }
        if (((replacement >> (i % 16 * 2)) & 3) &&
            (c->caps & ADRENO_RASTER_CAP_DRIVER_STATE)) {
            /* A point coordinate. Vulkan leaves it undefined for triangles,
             * and what the hardware delivers is not established: 0 here. */
            c->varying_source[i] = 252;
            c->varying_valid[i] = 1;
            continue;
        }
        if (!mapped[i]) {
            return state_fault(run, 0x9212 + i / 32, disable);
        }
        switch ((interp >> (i % 16 * 2)) & 3) {
        case 0: /* INTERP_SMOOTH */
            break;
        case 1: /* INTERP_FLAT */
            /* Which vertex of a fan provokes is not established. */
            if ((c->caps & ADRENO_RASTER_CAP_DRIVER_STATE) && c->prim_type != 5) {
                c->varying_flat[i] = c->flat = true;
                break;
            }
            /* fall through */
        default:
            return state_fault(run, 0x9200 + i / 16, interp);
        }
        if ((replacement >> (i % 16 * 2)) & 3) {
            return state_fault(run, 0x9208 + i / 16, replacement);
        }
        c->varying_valid[i] = 1;
    }
    uint32_t sp_count, rb_components, sp_components;
    READ(0x880c, c->color_count);
    READ(0xa98d, sp_count);
    READ(0x880d, rb_components);
    READ(0xa98b, sp_components);
    if (!c->color_count || c->color_count > 8) {
        return state_fault(run, 0x880c, c->color_count);
    }
    if (sp_count != c->color_count) {
        return state_fault(run, 0xa98d, sp_count);
    }
    if (sp_components != rb_components) {
        return state_fault(run, 0xa98b, sp_components);
    }
    uint32_t component_mask = c->color_count == 8 ? UINT32_MAX :
                              (UINT32_C(1) << (c->color_count * 4)) - 1;
    if (!rb_components || (rb_components & ~component_mask)) {
        return state_fault(run, 0x880d, rb_components);
    }
    bool first_color = true;
    for (unsigned i = 0; i < c->color_count; i++) {
        ColorTarget *target = &c->color[i];
        unsigned components = (rb_components >> (i * 4)) & 15;
        if (!components) {
            continue; /* Disabled attachments consume neither exports nor DMA. */
        }
        if (components != 15) {
            return state_fault(run, 0x880d, rb_components);
        }
        target->enabled = true;
        uint32_t rb = 0x8820 + i * 8;
        READ(rb, value);
        if (c->caps & ADRENO_RASTER_CAP_BLEND_MASK) {
            /* Allow BLEND(0), BLEND2(1), COMPONENT_ENABLE(7..10); reject ROP(2) */
            if ((value & ~UINT32_C(0x7fb)) != 0 || (value & 4u)) {
                return state_fault(run, rb, value);
            }
            target->blend_enable = (value & 1u) != 0;
            target->write_mask = (uint8_t)((value >> 7) & 0xfu);
            if (target->blend_enable != ((rb_blend_enable >> i) & 1u)) {
                return state_fault(run, rb, value);
            }
            if (target->blend_enable) {
                READ(rb + 1, target->blend_control);
                if (!blend_control_valid(target->blend_control)) {
                    return state_fault(run, rb + 1, target->blend_control);
                }
            }
        } else {
            if ((value & ~UINT32_C(0x78)) != 0x780) {
                return state_fault(run, rb, value);
            }
            target->blend_enable = false;
            target->write_mask = 0xfu;
        }
        READ(rb + 2, value);
        /* Native linear RGBA8, RGBA32F and RGBA32UI, with WZYX swap; opt-in
         * G6 adds linear BGRA8, which is RGBA8 with WXYZ swap; opt-in G4 adds TILE6_3 (3) macrotiling and UBWC v3 flag-buffer surfaces. */
        unsigned color_fmt = value & 0xffu;
        unsigned color_tile = (value >> 8) & 3u;
        bool fmt_ok = (color_fmt == 0x30 || color_fmt == 0x82 || color_fmt == 0x83);
        bool tile_ok = (color_tile == 0) ||
                       ((c->caps & ADRENO_RASTER_CAP_UBWC) && color_tile == 3);
        /* FMT6_16_16_16_16_FLOAT, and FMT6_8_UNORM, this one linear only */
        if ((color_fmt == 0x62 || (color_fmt == 0x03 && !color_tile)) &&
            (c->caps & ADRENO_RASTER_CAP_DRIVER_STATE)) {
            fmt_ok = true;
        }
        target->swap_rb = (c->caps & ADRENO_RASTER_CAP_DRIVER_STATE) &&
                          color_fmt == 0x30 && !color_tile &&
                          ((value >> 13) & 3u) == 1;
        if (target->swap_rb) {
            value &= ~(UINT32_C(3) << 13);
        }
        if ((value & ~UINT32_C(0x3ff)) || !fmt_ok || !tile_ok) {
            return state_fault(run, rb + 2, value);
        }
        target->format = color_fmt;
        target->tile_mode = color_tile;
        target->ubwc_enabled = ((rb_flag_mrts >> i) & 1u) != 0;
        if (target->ubwc_enabled && target->tile_mode != 3) {
            return state_fault(run, rb + 2, value);
        }
        if (target->blend_enable && color_fmt == 0x83) {
            return state_fault(run, rb, value); /* Integer RT cannot blend. */
        }
        target->pixel_bytes = color_fmt == 0x30 ? 4 : color_fmt == 0x62 ? 8 :
                              color_fmt == 0x03 ? 1 : 16;
        READ(0xa996 + i, value);
        uint32_t export_format = target->format |
                                 (target->format == 0x83 ? 0x200 : 0);
        if (value != export_format) {
            return state_fault(run, 0xa996 + i, value);
        }
        READ(0xa98e + i, target->reg);
        if ((c->caps & ADRENO_RASTER_CAP_DRIVER_STATE) &&
            color_fmt != 0x83 && (target->reg & 0x100)) {
            target->half = true;
            target->reg &= ~0x100;
        }
        if (target->reg > ADRENO_IR3_GPRS - 4) {
            return state_fault(run, 0xa98e + i, target->reg);
        }
        if (!read_va(run, rb + 5, &target->base)) {
            return false;
        }
        READ(rb + 3, value);
        if (!value || value >> 16) {
            return state_fault(run, rb + 3, value);
        }
        target->pitch = value << 6;
        READ(rb + 4, value);
        if (!value || value >> 29) {
            return state_fault(run, rb + 4, value);
        }
        target->array_pitch = (uint64_t)value << 6;
        if (target->array_pitch < target->pitch ||
            target->array_pitch - 1 > UINT64_MAX - target->base) {
            return state_fault(run, rb + 4, value);
        }
        if (target->tile_mode == 3 &&
            ((target->pitch & 255u) || (target->array_pitch & 4095u))) {
            return state_fault(run, rb + 3, target->pitch >> 6);
        }
        if (target->ubwc_enabled) {
            uint32_t fb_reg = 0x8903 + i * 3;
            uint32_t fp;
            if (!read_va(run, fb_reg, &target->flag_base)) {
                return false;
            }
            if ((target->flag_base & 63u) != 0) {
                return state_fault(run, fb_reg, (uint32_t)target->flag_base);
            }
            READ(fb_reg + 2, fp);
            target->flag_pitch = (fp & 0x7ffu) << 6;
            /* In units of 128 bytes, and a quarter of the flags: Mesa fd6_view.cc. */
            target->flag_array_pitch = (uint64_t)((fp >> 11) & 0x3ffffu) << 9;
            if (!target->flag_pitch || !target->flag_array_pitch ||
                target->flag_array_pitch - 1 > UINT64_MAX - target->flag_base) {
                return state_fault(run, fb_reg + 2, fp);
            }
            unsigned bw, bh;
            ubwc_block_dims(target->pixel_bytes, &bw, &bh);
            uint32_t width = target->pitch / target->pixel_bytes;
            uint32_t min_flag_pitch = ((uint64_t)width + bw - 1) / bw;
            if (target->flag_pitch < min_flag_pitch) {
                return state_fault(run, fb_reg + 2, fp);
            }
            if (target->flag_base <= target->base + target->array_pitch - 1 &&
                target->base <= target->flag_base + target->flag_array_pitch - 1) {
                return state_fault(run, fb_reg, (uint32_t)target->flag_base);
            }
        }
        /* Reject overlapping GPU VA spans. Distinct VAs may still map to
         * the same physical storage through the DMA callback's translation;
         * this check cannot detect that aliasing or establish silicon write
         * ordering for it. Physical aliases are outside the validated subset. */
        for (unsigned j = 0; j < i; j++) {
            const ColorTarget *previous = &c->color[j];
            if (!previous->enabled) {
                continue;
            }
            if (target->base <= previous->base + previous->array_pitch - 1 &&
                previous->base <= target->base + target->array_pitch - 1) {
                return state_fault(run, rb + 5, (uint32_t)target->base);
            }
            if (target->ubwc_enabled &&
                target->flag_base <= previous->base + previous->array_pitch - 1 &&
                previous->base <= target->flag_base + target->flag_array_pitch - 1) {
                return state_fault(run, 0x8903 + i * 3, (uint32_t)target->flag_base);
            }
            if (previous->ubwc_enabled &&
                target->base <= previous->flag_base + previous->flag_array_pitch - 1 &&
                previous->flag_base <= target->base + target->array_pitch - 1) {
                return state_fault(run, rb + 5, (uint32_t)target->base);
            }
            if (target->ubwc_enabled && previous->ubwc_enabled &&
                target->flag_base <= previous->flag_base + previous->flag_array_pitch - 1 &&
                previous->flag_base <= target->flag_base + target->flag_array_pitch - 1) {
                return state_fault(run, 0x8903 + i * 3, (uint32_t)target->flag_base);
            }
        }
        if (first_color) {
            run->r->color_va = target->base;
            run->r->color_pitch = target->pitch;
            run->r->color_array_pitch = target->array_pitch;
            c->xmin = c->ymin = 0;
            c->xmax = target->pitch / target->pixel_bytes - 1;
            c->ymax = target->array_pitch / target->pitch > 16384 ? 16383 :
                      target->array_pitch / target->pitch - 1;
            first_color = false;
        }
    }
    const uint32_t obj[] = { 0xa81c, 0xa983 }, lengths[] = { 0xa824, 0xab05 };
    for (unsigned i = 0; i < 2; i++) {
        if (!read_va(run, obj[i], &c->shader[i].va)) {
            return false;
        }
        READ(lengths[i], value);
        uint64_t bytes = (uint64_t)value * 128;
        if (!bytes || value >> 28 || bytes > SIZE_MAX ||
            bytes > run->limits->max_shader_bytes) {
            return fail(run, ADRENO_RASTER_RESOURCE_LIMIT);
        }
        if (c->shader[i].va & 31 || bytes - 1 > UINT64_MAX - c->shader[i].va) {
            return state_fault(run, obj[i], c->shader[i].va);
        }
        c->shader[i].bytes = bytes;
        READ(i ? 0xbb10 : 0xb800, value);
        /* CONSTLEN is in units of four vec4 registers (16 scalar words). */
        c->shader[i].constant_dwords = (value & 255) * 16;
        if (c->shader[i].constant_dwords) {
            size_t capacity = 0;
            if (!run->ops->shader_constants ||
                !run->ops->shader_constants(run->opaque, i ? 12 : 8,
                    &c->shader[i].constants, &c->shader[i].constant_valid,
                    &capacity) || !c->shader[i].constants ||
                !c->shader[i].constant_valid ||
                c->shader[i].constant_dwords > capacity) {
                return state_fault(run, i ? 0xbb10 : 0xb800, value);
            }
        }
    }
    run->r->vertex_shader_va = c->shader[0].va;
    run->r->fragment_shader_va = c->shader[1].va;
    const uint32_t scissors[] = { 0x80b0, 0x80d0, 0x80f0 };
    for (unsigned i = 0; i < 3; i++) {
        uint32_t tl, br;
        READ(scissors[i], tl);
        READ(scissors[i] + 1, br);
        unsigned x0 = tl & 0xffff, y0 = tl >> 16;
        unsigned x1 = br & 0xffff, y1 = br >> 16;
        if (x0 > 16383 || y0 > 16383 || x1 > 16383 || y1 > 16383) {
            return state_fault(run, scissors[i], tl);
        }
        if ((int32_t)x0 > c->xmin) { c->xmin = x0; }
        if ((int32_t)y0 > c->ymin) { c->ymin = y0; }
        if ((int32_t)x1 < c->xmax) { c->xmax = x1; }
        if ((int32_t)y1 < c->ymax) { c->ymax = y1; }
    }
    for (unsigned i = 0; i < 6; i++) {
        READ(0x8010 + i, value);
        c->viewport[i] = bits_float(value);
        if (!isfinite(c->viewport[i])) {
            return state_fault(run, 0x8010 + i, value);
        }
    }
#undef READ
    return true;
}

/*
 * A worker sees only ordinary RAM and its own uncommitted writes. No worker
 * calls read_gpu/write_gpu, including texture, descriptor and helper lanes.
 * Bound scratch independently of the guest viewport. Excess pages take the
 * same ordered slow path as a failed translation or shader.
 */
#define BAND_PAGES 512u
#define BAND_COUNT 8u
#define BAND_ROWS 16u

typedef struct BandShadow {
    uint8_t data[4096];
    uint64_t dirty[64];
} BandShadow;

typedef struct BandPage {
    uint64_t va;
    uint8_t *host, *mapped;
    const uint8_t *tables[4];
    BandShadow *shadow;
    bool read;
} BandPage;

typedef struct BandMemory {
    unsigned count;
    unsigned slot[BAND_PAGES * 2]; /* one-based indices */
    BandPage pages[BAND_PAGES];
} BandMemory;

static BandPage *band_page(RasterRun *run, uint64_t va, bool write)
{
    BandMemory *m = run->band;
    unsigned slot = (va >> 12) % (BAND_PAGES * 2);
    BandPage *p;

    while (m->slot[slot] && m->pages[m->slot[slot] - 1].va != va) {
        slot = (slot + 1) % (BAND_PAGES * 2);
    }
    if (!m->slot[slot]) {
        if (m->count == BAND_PAGES) {
            return NULL;
        }
        m->slot[slot] = ++m->count;
    }
    p = &m->pages[m->slot[slot] - 1];
    if (!p->host || (write && !p->shadow)) {
        uint8_t *host = run->ops->probe_ram(run->opaque, va, write, p->tables);
        if (write) {
            p->mapped = host;
        }
        if (!host || (p->host && p->host != host)) {
            return NULL;
        }
        p->va = va;
        p->host = host;
        if (write) {
            p->shadow = malloc(sizeof(*p->shadow));
            if (!p->shadow) {
                return NULL;
            }
            memset(p->shadow->dirty, 0, sizeof(p->shadow->dirty));
            memcpy(p->shadow->data, host, 4096);
        }
    }
    p->read |= !write;
    return p;
}

static bool band_write(RasterRun *run, uint64_t va, const void *data, size_t bytes)
{
    size_t off = va & 4095;
    if (bytes > 4096 - off) {
        return false;
    }
    BandPage *p = band_page(run, va - off, true);
    if (!p) {
        return false;
    }
    memcpy(p->shadow->data + off, data, bytes);
    while (bytes) {
        unsigned n = 64 - (off & 63);
        if (n > bytes) {
            n = bytes;
        }
        p->shadow->dirty[off / 64] |= (UINT64_MAX >> (64 - n)) << (off & 63);
        bytes -= n;
        off += n;
    }
    return true;
}

static void band_commit(const BandPage *p)
{
    const BandShadow *s = p->shadow;
    for (unsigned i = 0; i < 64; i++) {
        uint64_t mask = s->dirty[i];
        if (mask == UINT64_MAX) {
            memcpy(p->host + i * 64, s->data + i * 64, 64);
        } else {
            while (mask) {
                unsigned off = i * 64 + __builtin_ctzll(mask);
                p->host[off] = s->data[off];
                mask &= mask - 1;
            }
        }
    }
}

static bool data_read(void *opaque, uint64_t va, void *data, size_t bytes)
{
    RasterRun *run = opaque;
    uint32_t checked = 0;
    if (run->band) {
        size_t off = va & 4095;
        if (bytes > 4096 - off) {
            return false;
        }
        BandPage *p = band_page(run, va - off, false);
        if (!p) {
            return false;
        }
        memcpy(data, (p->shadow ? p->shadow->data : p->host) + off, bytes);
        return true;
    }
    return run->ops->read_gpu(run->opaque, va, data, bytes,
                              ADRENO_SP_DATA_READ, &checked) &&
           (checked & ADRENO_SP_CHECKED_READ);
}

static bool data_write(void *opaque, uint64_t va, const void *data, size_t bytes,
                        size_t *completed)
{
    RasterRun *run = opaque;
    uint32_t checked = 0;
    *completed = 0;
    if (run->band) {
        if (!band_write(run, va, data, bytes)) {
            return false;
        }
        *completed = bytes;
        return true;
    }
    return run->ops->write_gpu(run->opaque, va, data, bytes,
                               ADRENO_SP_DATA_WRITE, &checked, completed) &&
           (checked & ADRENO_SP_CHECKED_WRITE);
}

static const AdrenoIR3GlobalOps global_ops = { data_read, data_write };

typedef struct RasterTexCtx {
    RasterRun *run;
    const Shader *shader;
} RasterTexCtx;

static unsigned tile6_pixel_index(unsigned x, unsigned y)
{
    /* Mesa 25.1.9 fd6_tiled_memcpy.cc: coordinate-interleaved UBWC pixel. */
    return (x & 1u) | ((y & 1u) << 1) | (((x & 2u) >> 1) << 2) |
           (((y & 2u) >> 1) << 3) | (((x & 0x1cu) >> 2) << 4) |
           (((y & 4u) >> 2) << 7);
}

static unsigned tile6_block_index(unsigned x, unsigned y, unsigned cpp)
{
    /* Mesa 25.1.9 fd6_tiled_memcpy.cc: XOR bank swizzle within a 4 KiB
     * macrotile. cpp=16 uses the common 8-channel layout; cpp=4 uses the
     * 4-channel layout with x bit 1 folded into the block offset. */
    unsigned index = ((x & 1u) * 7u) ^ ((y & 1u) * 6u) ^
                     (((y >> 1) & 1u) * 3u) ^ ((x >> 1) << 3);
    if (cpp < 16) {
        index ^= x & 2u;
    }
    return index;
}

bool adreno_surface_pixel_offset(unsigned tile_mode, uint32_t pitch,
                                 uint64_t array_pitch, unsigned cpp,
                                 uint32_t x, uint32_t y,
                                 uint64_t *pixel_off_out,
                                 uint64_t *block_off_out)
{
    if (tile_mode == 0) {
        uint64_t row_off = (uint64_t)x * cpp;
        uint64_t off = (uint64_t)y * pitch + row_off;
        if (row_off >= pitch || cpp > pitch - row_off ||
            off > array_pitch || cpp > array_pitch - off) {
            return false;
        }
        *pixel_off_out = off;
        if (block_off_out) { *block_off_out = off; }
        return true;
    }
    /* TILE6_3: 4 KiB macrotiles (4x4 UBWC blocks of 256B each; 64x16 RGBA8, 32x16 RGBA16 or 16x16 RGBA32). */
    if (tile_mode != 3 || (cpp != 4 && cpp != 8 && cpp != 16) || !pitch || (pitch & 255u)) {
        return false;
    }
    unsigned bw, bh;
    ubwc_block_dims(cpp, &bw, &bh);
    unsigned mt_w = bw * 4u, mt_h = bh * 4u;
    uint32_t mt_stride = pitch / 256u;
    uint32_t mt_x = x / mt_w, mt_y = y / mt_h;
    if (mt_x >= mt_stride) {
        return false;
    }
    unsigned bx_mt = (x % mt_w) / bw, by_mt = (y % mt_h) / bh;
    unsigned lx = x % bw, ly = y % bh;
    uint64_t block_off = ((uint64_t)mt_y * mt_stride + mt_x) * 4096u +
                         (uint64_t)tile6_block_index(bx_mt, by_mt, cpp) * 256u;
    uint64_t pix_off = block_off + (uint64_t)tile6_pixel_index(lx, ly) * cpp;
    if (block_off > array_pitch || 256u > array_pitch - block_off) {
        return false;
    }
    *pixel_off_out = pix_off;
    if (block_off_out) { *block_off_out = block_off; }
    return true;
}

bool adreno_ubwc_fast_clear(uint8_t out[16], unsigned fmt, uint8_t flag)
{
    if (flag == 0xffu) {
        memset(out, 0, 16);
        return true;
    }
    if (flag == 0xfeu) {
        if (fmt == 0x30) {
            memset(out, 0xff, 4);
        } else if (fmt == 0x60) {
            memset(out, 0xff, 8);
        } else if (fmt == 0x62) {
            for (unsigned c = 0; c < 4; c++) { /* 1.0 */
                out[c * 2] = 0;
                out[c * 2 + 1] = 0x3c;
            }
        } else if (fmt == 0x82) {
            uint32_t one = 0x3f800000u;
            for (unsigned c = 0; c < 4; c++) {
                out[c * 4 + 0] = one & 0xffu;
                out[c * 4 + 1] = (one >> 8) & 0xffu;
                out[c * 4 + 2] = (one >> 16) & 0xffu;
                out[c * 4 + 3] = (one >> 24) & 0xffu;
            }
        } else {
            for (unsigned c = 0; c < 4; c++) {
                out[c * 4 + 0] = 1;
                out[c * 4 + 1] = out[c * 4 + 2] = out[c * 4 + 3] = 0;
            }
        }
        return true;
    }
    return false;
}

static double srgb_to_linear(double c)
{
    return c <= 0.04045 ? c / 12.92 : pow((c + 0.055) / 1.055, 2.4);
}

static bool tex_wrap_coord(unsigned mode, int32_t coord, int32_t dim,
                           int32_t *out)
{
    switch (mode) {
    case 0: { /* REPEAT */
        int32_t m = coord % dim;
        *out = m < 0 ? m + dim : m;
        return true;
    }
    case 1: /* CLAMP_TO_EDGE */
        *out = coord < 0 ? 0 : (coord >= dim ? dim - 1 : coord);
        return true;
    case 2: { /* MIRROR_REPEAT */
        int32_t period = dim * 2;
        int32_t m = coord % period;
        if (m < 0) { m += period; }
        *out = m < dim ? m : (period - 1 - m);
        return true;
    }
    case 3: /* CLAMP_TO_BORDER */
        if (coord < 0 || coord >= dim) {
            return false;
        }
        *out = coord;
        return true;
    default:
        *out = coord < 0 ? 0 : (coord >= dim ? dim - 1 : coord);
        return true;
    }
}

static float half_float(uint32_t h)
{
    unsigned exponent = (h >> 10) & 31, fraction = h & 1023;
    float f = exponent == 31 ? (fraction ? NAN : INFINITY) :
              exponent ? ldexpf(1024 + fraction, (int)exponent - 25) :
                         ldexpf(fraction, -24);

    return h & 0x8000 ? -f : f;
}

/* Round to even, as the shader's own narrowing does; the rounding of the
 * blender itself is not measured. */
static uint32_t half_narrow(double value)
{
    uint32_t sign = signbit(value) ? 0x8000 : 0;
    int exponent;

    if (isnan(value)) {
        return sign | 0x7e00;
    }
    value = fabs(value);
    if (value >= 65520.0) {
        return sign | 0x7c00;
    }
    if (value < 0x1p-14) {
        return sign | (uint32_t)nearbyint(value * 0x1p24);
    }
    frexp(value, &exponent);
    /* A carry out of the mantissa goes to the exponent, as it should. */
    return sign | (((uint32_t)(exponent + 13) << 10) +
                   (uint32_t)nearbyint(ldexp(value, 11 - exponent)));
}

typedef struct TexSurface {
    uint64_t base, flag_base;
    uint32_t pitch, flag_pitch, width, height;
    unsigned fmt, tile_mode;
    bool srgb, ubwc, tile_all;
    bool bgra;
} TexSurface;

static AdrenoIR3Status tex_fetch_texel(RasterRun *run, const TexSurface *ts,
                                       uint32_t x, uint32_t y,
                                       double f_out[4], uint32_t u_out[4],
                                       bool is_int)
{
    unsigned bpp = ts->fmt == 0x30 ? 4 : ts->fmt == 0x82 || ts->fmt == 0x83 ? 16 :
                   ts->fmt == 0x02 || ts->fmt == 0x03 ? 1 :
                   (ts->fmt == 0x60 || ts->fmt == 0x62) ? 8 : 2;
    uint8_t raw[16] = { 0 };
    if (ts->ubwc) {
        unsigned bw, bh;
        ubwc_block_dims(bpp, &bw, &bh);
        uint64_t flag_off = (uint64_t)(y / bh) * ts->flag_pitch +
                            (uint64_t)(x / bw);
        if (flag_off > UINT64_MAX - ts->flag_base) {
            return ADRENO_IR3_BAD_MEMORY;
        }
        uint64_t flag_va = ts->flag_base + flag_off;
        uint8_t flag = 0;
        if (!data_read(run, flag_va, &flag, 1)) {
            run->r->fault_address = flag_va;
            return ADRENO_IR3_GLOBAL_FAULT;
        }
        run->r->texture_bytes_read += 1;
        run->r->ubwc_blocks_read++;
        if (flag == 0xffu || flag == 0xfeu) {
            adreno_ubwc_fast_clear(raw, ts->fmt, flag);
            run->r->ubwc_fast_clears++;
            goto decode;
        }
        if (flag != 0x00u) {
            return ADRENO_IR3_UNSUPPORTED;
        }
    }
    uint64_t off = 0;
    uint64_t max_bytes = UINT64_MAX - ts->base;
    if (!adreno_surface_pixel_offset(ts->tile_mode, ts->pitch, max_bytes, bpp,
                              x, y, &off, NULL) ||
        off > UINT64_MAX - ts->base || bpp - 1 > UINT64_MAX - (ts->base + off)) {
        return ADRENO_IR3_BAD_MEMORY;
    }
    if (!data_read(run, ts->base + off, raw, bpp)) {
        run->r->fault_address = ts->base + off;
        return ADRENO_IR3_GLOBAL_FAULT;
    }
    run->r->texture_bytes_read += bpp;
    if (ts->bgra) {
        swap_bytes(&raw[0], &raw[2]);
    }
decode:
    if (is_int) {
        if (ts->fmt == 0x83) {
            for (unsigned c = 0; c < 4; c++) {
                u_out[c] = little_u32(raw + c * 4);
            }
        } else if (ts->fmt == 0x30) {
            for (unsigned c = 0; c < 4; c++) { u_out[c] = raw[c]; }
        } else if (ts->fmt == 0x03) {
            u_out[0] = raw[0]; u_out[1] = 0; u_out[2] = 0; u_out[3] = 1;
        } else {
            u_out[0] = raw[0]; u_out[1] = raw[1]; u_out[2] = 0; u_out[3] = 1;
        }
        return ADRENO_IR3_RUNNING;
    }
    if (ts->fmt == 0x30) {
        for (unsigned c = 0; c < 4; c++) {
            double v = raw[c] / 255.0;
            f_out[c] = (ts->srgb && c < 3) ? srgb_to_linear(v) : v;
        }
    } else if (ts->fmt == 0x82) {
        for (unsigned c = 0; c < 4; c++) {
            f_out[c] = bits_float(little_u32(raw + c * 4));
        }
    } else if (ts->fmt == 0x60) {
        for (unsigned c = 0; c < 4; c++) {
            uint32_t v = raw[c * 2] | ((uint32_t)raw[c * 2 + 1] << 8);
            f_out[c] = v / 65535.0;
        }
    } else if (ts->fmt == 0x62) {
        for (unsigned c = 0; c < 4; c++) {
            f_out[c] = half_float(raw[c * 2] | raw[c * 2 + 1] << 8);
        }
    } else if (ts->fmt == 0x02) {
        /* FMT6_A8_UNORM needs no swizzle in the driver (fdl6_format_swiz()). */
        f_out[0] = f_out[1] = f_out[2] = 0.0; f_out[3] = raw[0] / 255.0;
    } else if (ts->fmt == 0x03) {
        f_out[0] = raw[0] / 255.0; f_out[1] = 0.0; f_out[2] = 0.0; f_out[3] = 1.0;
    } else {
        f_out[0] = raw[0] / 255.0; f_out[1] = raw[1] / 255.0;
        f_out[2] = 0.0; f_out[3] = 1.0;
    }
    return ADRENO_IR3_RUNNING;
}

static void tex_apply_swizzle_f(const uint32_t swiz[4], const double in[4],
                                uint32_t out_bits[4])
{
    for (unsigned i = 0; i < 4; i++) {
        double v = swiz[i] < 4 ? in[swiz[i]] : (swiz[i] == 5 ? 1.0 : 0.0);
        float f = (float)v;
        memcpy(&out_bits[i], &f, 4);
    }
}

static void tex_apply_swizzle_u(const uint32_t swiz[4], const uint32_t in[4],
                                uint32_t out_u[4])
{
    for (unsigned i = 0; i < 4; i++) {
        out_u[i] = swiz[i] < 4 ? in[swiz[i]] : (swiz[i] == 5 ? 1u : 0u);
    }
}

static AdrenoIR3Status tex_sample_2d_level(RasterRun *run, const TexSurface *ts,
                                           unsigned filter, unsigned wrap_s,
                                           unsigned wrap_t, double u, double v,
                                           double result[4])
{
    result[0] = result[1] = result[2] = result[3] = 0.0;
    if (filter == 0) { /* NEAREST */
        int32_t ix = (int32_t)floor(u * (double)ts->width);
        int32_t iy = (int32_t)floor(v * (double)ts->height);
        int32_t wx, wy;
        if (tex_wrap_coord(wrap_s, ix, (int32_t)ts->width, &wx) &&
            tex_wrap_coord(wrap_t, iy, (int32_t)ts->height, &wy)) {
            uint32_t dummy_u[4];
            return tex_fetch_texel(run, ts, (uint32_t)wx, (uint32_t)wy,
                                   result, dummy_u, false);
        }
        return ADRENO_IR3_RUNNING;
    }
    /* LINEAR (2x2 bilinear) */
    double fx = u * (double)ts->width - 0.5;
    double fy = v * (double)ts->height - 0.5;
    int32_t x0 = (int32_t)floor(fx), y0 = (int32_t)floor(fy);
    double ax = fx - (double)x0, ay = fy - (double)y0;
    const double weights[4] = {
        (1.0 - ax) * (1.0 - ay), ax * (1.0 - ay),
        (1.0 - ax) * ay,         ax * ay,
    };
    const int32_t ox[4] = { 0, 1, 0, 1 };
    const int32_t oy[4] = { 0, 0, 1, 1 };
    for (unsigned k = 0; k < 4; k++) {
        double tap[4] = { 0, 0, 0, 0 };
        int32_t wx, wy;
        if (tex_wrap_coord(wrap_s, x0 + ox[k], (int32_t)ts->width, &wx) &&
            tex_wrap_coord(wrap_t, y0 + oy[k], (int32_t)ts->height, &wy)) {
            uint32_t dummy_u[4];
            AdrenoIR3Status st = tex_fetch_texel(run, ts, (uint32_t)wx, (uint32_t)wy,
                                                 tap, dummy_u, false);
            if (st != ADRENO_IR3_RUNNING) {
                return st;
            }
        }
        for (unsigned c = 0; c < 4; c++) {
            result[c] += weights[k] * tap[c];
        }
    }
    return ADRENO_IR3_RUNNING;
}

static uint32_t tex_align(uint32_t value, uint32_t alignment)
{
    return (value + alignment - 1u) & ~(alignment - 1u);
}

static bool tex_level_linear(const TexSurface *base_ts, unsigned level)
{
    uint32_t width = base_ts->width;

    if (!base_ts->tile_mode || base_ts->tile_all) {
        return !base_ts->tile_mode;
    }
    for (unsigned l = 0; l < level; l++) {
        width = width > 1u ? width >> 1 : 1u;
    }
    /* Mesa fd6: non-TILE_ALL mips narrower than 16 texels are linear. */
    return width < 16u;
}

static bool tex_mip_surface(const TexSurface *base_ts, unsigned pitchalign,
                            unsigned level, TexSurface *out_ts)
{
    *out_ts = *base_ts;
    if (level == 0) {
        return true;
    }
    if (base_ts->ubwc) {
        return false;
    }
    unsigned min_align = 64u << (pitchalign <= 10 ? pitchalign : 10);
    uint64_t off = 0;
    uint32_t w = base_ts->width, h = base_ts->height;
    uint32_t p = base_ts->pitch;
    for (unsigned l = 0; l < level; l++) {
        bool linear = tex_level_linear(base_ts, l);
        uint64_t slice_height = linear ? h : tex_align(h, 16u);
        uint64_t sz = slice_height * p;
        if (sz > UINT64_MAX - off) {
            return false;
        }
        off += sz;
        w = w > 1u ? (w >> 1) : 1u;
        h = h > 1u ? (h >> 1) : 1u;
        /* fdl_pitch(): minify the base pitch, then align. Deriving the next
         * pitch from the minified width is wrong for non-power-of-two bases. */
        uint32_t minified_pitch = base_ts->pitch >> (l + 1u);
        p = tex_align(minified_pitch ? minified_pitch : 1u, min_align);
    }
    if (off > UINT64_MAX - base_ts->base) {
        return false;
    }
    out_ts->base = base_ts->base + off;
    out_ts->width = w;
    out_ts->height = h;
    out_ts->pitch = p;
    out_ts->tile_mode = tex_level_linear(base_ts, level) ? 0u : base_ts->tile_mode;
    return true;
}

/* Levels and filter of a sampler for one place at one LOD, bias included. */
typedef struct TexLevels {
    unsigned miplvls, pitchalign, wrap_s, wrap_t;
    bool mip_linear;
} TexLevels;

static AdrenoIR3Status tex_sample_lod(RasterRun *run, const TexSurface *ts,
                                      const TexLevels *l, unsigned filter,
                                      double lod, double u, double v,
                                      const int32_t offset[2], double result[4])
{
    unsigned first = floor(l->mip_linear ? lod : lod + 0.5);
    double part = l->mip_linear ? lod - first : 0;

    first = first > l->miplvls ? l->miplvls : first;
    result[0] = result[1] = result[2] = result[3] = 0;
    for (unsigned i = 0; i < 2; i++) {
        double texel[4], weight = i ? part : 1 - part;
        unsigned level = first + i > l->miplvls ? l->miplvls : first + i;
        TexSurface mts;

        if (i && !part) {
            break;
        }
        if (!tex_mip_surface(ts, l->pitchalign, level, &mts)) {
            return ADRENO_IR3_UNSUPPORTED;
        }
        AdrenoIR3Status st = tex_sample_2d_level(run, &mts, filter, l->wrap_s,
            l->wrap_t, u + (double)offset[0] / mts.width,
            v + (double)offset[1] / mts.height, texel);
        if (st != ADRENO_IR3_RUNNING) {
            return st;
        }
        for (unsigned c = 0; c < 4; c++) {
            result[c] += weight * texel[c];
        }
    }
    return ADRENO_IR3_RUNNING;
}

static AdrenoIR3Status raster_tex_sample_from_vas(RasterRun *run,
                                                  AdrenoIR3TexOp op,
                                                  uint64_t desc_va,
                                                  bool has_samp_va,
                                                  uint64_t samp_va,
                                                  unsigned dst_type,
                                                  uint32_t coord0,
                                                  uint32_t coord1,
                                                  uint32_t lod_or_layer,
                                                  const int32_t offset[2],
                                                  const float *gradient,
                                                  uint32_t out_rgba[4])
{
    uint8_t desc_raw[64];
    if (!data_read(run, desc_va, desc_raw, sizeof(desc_raw))) {
        run->r->fault_address = desc_va;
        return ADRENO_IR3_GLOBAL_FAULT;
    }
    run->r->texture_bytes_read += sizeof(desc_raw);

    uint32_t dw[11];
    for (unsigned i = 0; i < 11; i++) {
        dw[i] = little_u32(desc_raw + i * 4);
    }
    unsigned tile_mode = dw[0] & 3u;
    bool srgb = ((dw[0] >> 2) & 1u) != 0;
    uint32_t swiz[4] = {
        (dw[0] >> 4) & 7u, (dw[0] >> 7) & 7u,
        (dw[0] >> 10) & 7u, (dw[0] >> 13) & 7u,
    };
    unsigned miplvls = (dw[0] >> 16) & 0xfu;
    unsigned samples = (dw[0] >> 20) & 3u;
    unsigned fmt = (dw[0] >> 22) & 0xffu;
    unsigned swap = (dw[0] >> 30) & 3u;
    uint32_t width = dw[1] & 0x7fffu;
    uint32_t height = (dw[1] >> 15) & 0x7fffu;
    unsigned pitchalign = dw[2] & 0xfu;
    uint32_t pitch = (dw[2] >> 7) & 0x3fffffu;
    unsigned tex_type = (dw[2] >> 29) & 7u;
    bool ubwc = ((dw[3] >> 28) & 1u) != 0;
    bool tile_all = ((dw[3] >> 27) & 1u) != 0;
    uint64_t base = ((uint64_t)(dw[5] & 0x1ffffu) << 32) | (dw[4] & ~UINT32_C(0x1f));
    uint32_t depth = (dw[5] >> 17) & 0x1fffu;
    uint64_t flag_base = ((uint64_t)(dw[8] & 0x1ffffu) << 32) | (dw[7] & ~UINT32_C(0x1f));
    uint32_t flag_pitch = (dw[10] & 0x7fu) << 6;
    unsigned ubwc_bw = 0, ubwc_bh = 0;
    if (ubwc) {
        ubwc_block_dims(fmt == 0x30 ? 4u : (fmt == 0x60 || fmt == 0x62) ? 8u : 16u, &ubwc_bw, &ubwc_bh);
    }

    /* A buffer: WIDTH and HEIGHT are one element count, the layout is linear. */
    if (tex_type == 4 && (run->config.caps & ADRENO_RASTER_CAP_DRIVER_STATE)) {
        /* FMT6_8_UINT, FMT6_16_UINT and FMT6_32_UINT */
        unsigned bytes = fmt == 5 ? 1 : fmt == 24 ? 2 : fmt == 75 ? 4 : 0;
        /* STARTOFFSETTEXELS: the base is a multiple of 64 bytes. */
        uint64_t va = base + ((uint64_t)coord0 + (dw[2] >> 16 & 63)) * bytes;
        uint32_t value[4] = { 0, 0, 0, 1 };
        uint8_t raw[4] = { 0 };

        if (op != ADRENO_IR3_TEX_ISAM || !bytes || tile_mode || samples || swap ||
            ubwc || miplvls || (dw[2] >> 4 & 0xfff) != 1 ||
            (dst_type != 2 && dst_type != 3) ||
            /* 32 bits through a 16-bit format: isam.v, which is A7xx. */
            (dst_type == 3 && bytes != 4)) {
            return ADRENO_IR3_UNSUPPORTED;
        }
        run->r->texture_samples++;
        if (coord0 < (dw[1] & 0x3fffffffu)) { /* else zero, as robust access */
            if (!data_read(run, va, raw, bytes)) {
                run->r->fault_address = va;
                return ADRENO_IR3_GLOBAL_FAULT;
            }
            run->r->texture_bytes_read += bytes;
            value[0] = little_u32(raw);
        }
        tex_apply_swizzle_u(swiz, value, out_rgba);
        return ADRENO_IR3_RUNNING;
    }

    bool tile_ok = (tile_mode == 0) ||
                   ((run->config.caps & ADRENO_RASTER_CAP_UBWC) && tile_mode == 3 &&
                    (fmt == 0x30 || fmt == 0x60 || fmt == 0x62 || fmt == 0x82 || fmt == 0x83));
    /* SWAP=WXYZ is BGRA. A tiled surface has no component order of its own. */
    bool bgra = swap == 1 && fmt == 0x30 && !tile_mode &&
                (run->config.caps & ADRENO_RASTER_CAP_DRIVER_STATE);
    if (!tile_ok || samples != 0 || (swap != 0 && !bgra) ||
        /* A6XX_TEX_3D of one level, or A6XX_TEX_2D */
        (op == ADRENO_IR3_TEX_SAM_3D ? tex_type != 3 || miplvls || ubwc || !depth :
         tex_type != 1) ||
        !width || !height || !pitch ||
        (ubwc && (!(run->config.caps & ADRENO_RASTER_CAP_UBWC) ||
                  tile_mode != 3 || !flag_pitch ||
                  flag_pitch < ((uint64_t)width + ubwc_bw - 1) / ubwc_bw)) ||
        (fmt != 0x30 && fmt != 0x82 && fmt != 0x83 && fmt != 0x03 && fmt != 0x0f &&
         /* FMT6_A8_UNORM, FMT6_16_16_16_16_UNORM and FMT6_16_16_16_16_FLOAT */
         ((fmt != 0x60 && fmt != 0x62 && fmt != 0x02) || !(run->config.caps & ADRENO_RASTER_CAP_DRIVER_STATE) ||
          dst_type >= 2))) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    for (unsigned i = 0; i < 4; i++) {
        if (swiz[i] > 5) {
            return ADRENO_IR3_UNSUPPORTED;
        }
    }

    TexSurface ts = {
        .base = base, .flag_base = flag_base,
        .pitch = pitch, .flag_pitch = flag_pitch,
        .width = width, .height = height,
        .fmt = fmt, .tile_mode = tile_mode,
        .srgb = srgb, .ubwc = ubwc, .tile_all = tile_all, .bgra = bgra,
    };

    run->r->texture_samples++;
    if (op == ADRENO_IR3_TEX_GETSIZE) {
        out_rgba[0] = width;
        out_rgba[1] = height;
        out_rgba[2] = depth ? depth : 1u;
        out_rgba[3] = miplvls + 1u;
        return ADRENO_IR3_RUNNING;
    }

    if (op == ADRENO_IR3_TEX_GETINFO) {
        out_rgba[2] = miplvls; /* the shader adds one (emit_tex_info()) */
        return ADRENO_IR3_RUNNING;
    }

    bool is_int = (dst_type >= 2); /* U16, U32, S16, S32 */
    if (op == ADRENO_IR3_TEX_ISAML) {
        /* Outside of the levels there are only zeros, as robust access. */
        if (lod_or_layer > miplvls) {
            width = height = 0;
        } else if (lod_or_layer) {
            TexSurface level;
            if (!tex_mip_surface(&ts, pitchalign, lod_or_layer, &level)) {
                return ADRENO_IR3_UNSUPPORTED;
            }
            ts = level;
            width = ts.width;
            height = ts.height;
        }
    }
    if (op == ADRENO_IR3_TEX_ISAM || op == ADRENO_IR3_TEX_ISAML) {
        int32_t ix = (int32_t)coord0, iy = (int32_t)coord1;
        double f_val[4] = { 0, 0, 0, 0 };
        uint32_t u_val[4] = { 0, 0, 0, 0 };
        if (ix >= 0 && iy >= 0 && (uint32_t)ix < width && (uint32_t)iy < height) {
            AdrenoIR3Status st = tex_fetch_texel(run, &ts, (uint32_t)ix, (uint32_t)iy,
                                                 f_val, u_val, is_int);
            if (st != ADRENO_IR3_RUNNING) {
                return st;
            }
        }
        if (is_int) {
            tex_apply_swizzle_u(swiz, u_val, out_rgba);
        } else {
            tex_apply_swizzle_f(swiz, f_val, out_rgba);
        }
        return ADRENO_IR3_RUNNING;
    }

    /* SAM / SAML: read 16-byte A6XX_TEX_SAMP descriptor */
    if (!has_samp_va || is_int) {
        return ADRENO_IR3_BAD_MEMORY;
    }
    uint8_t samp_raw[16];
    if (!data_read(run, samp_va, samp_raw, sizeof(samp_raw))) {
        run->r->fault_address = samp_va;
        return ADRENO_IR3_GLOBAL_FAULT;
    }
    run->r->texture_bytes_read += sizeof(samp_raw);
    uint32_t sdw0 = little_u32(samp_raw);
    uint32_t sdw1 = little_u32(samp_raw + 4);
    bool mip_linear = (sdw0 & 1u) != 0;
    unsigned xy_mag = (sdw0 >> 1) & 3u;
    unsigned xy_min = (sdw0 >> 3) & 3u;
    unsigned wrap_s = (sdw0 >> 5) & 7u;
    unsigned wrap_t = (sdw0 >> 8) & 7u;
    /*
     * The LOD of SAM and SAMB in a fragment shader comes from the gradient, and
     * so does the choice between the two filters. An anisotropic filter needs
     * it too. Where nothing depends on it, do not make the quad wait.
     */
    bool implicit = (op == ADRENO_IR3_TEX_SAM || op == ADRENO_IR3_TEX_SAMB) &&
                    run->r->stage == ADRENO_RASTER_FRAGMENT &&
                    (run->config.caps & ADRENO_RASTER_CAP_DRIVER_STATE) &&
                    (miplvls || xy_mag != xy_min || xy_min == 2);
    unsigned max_ratio = xy_min == 2 || xy_mag == 2 ? 1u << (sdw0 >> 14 & 7) : 1;
    if (implicit && !gradient) {
        return ADRENO_IR3_WAIT_QUAD;
    }
    /* Without derivatives its footprint is one pixel: the linear filter. */
    xy_mag = xy_mag == 2 ? 1 : xy_mag;
    xy_min = xy_min == 2 ? 1 : xy_min;
    if (xy_mag > 1 || xy_min > 1 || wrap_s > 3 || wrap_t > 3 ||
        max_ratio > 16) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    unsigned filter = op == ADRENO_IR3_TEX_SAML ? xy_min : xy_mag;
    /* The bias goes to a LOD from derivatives, which only fragments have. */
    if (op == ADRENO_IR3_TEX_SAMB && !implicit && (miplvls || xy_min != xy_mag)) {
        return ADRENO_IR3_UNSUPPORTED;
    }

    double u = bits_float(coord0), v = bits_float(coord1);
    if (!isfinite(u) || !isfinite(v)) {
        return ADRENO_IR3_NUMERIC_RANGE;
    }
    double result[4] = { 0, 0, 0, 0 };
    const TexLevels levels = {
        .miplvls = miplvls, .pitchalign = pitchalign,
        .wrap_s = wrap_s, .wrap_t = wrap_t, .mip_linear = mip_linear,
    };
    if (implicit || (op == ADRENO_IR3_TEX_SAML && miplvls > 0 &&
                     (run->config.caps & ADRENO_RASTER_CAP_G5_EXT))) {
        double lod = op == ADRENO_IR3_TEX_SAM ? 0 : bits_float(lod_or_layer);
        double axis[2] = { 0, 0 };
        unsigned taps = 1;
        if (!isfinite(lod)) {
            return ADRENO_IR3_NUMERIC_RANGE;
        }
        if (implicit) {
            double x = hypot((double)gradient[0] * width, (double)gradient[1] * height);
            double y = hypot((double)gradient[2] * width, (double)gradient[3] * height);
            const float *major = gradient + (x < y ? 2 : 0);
            double longer = x < y ? y : x, shorter = x < y ? x : y;
            double ratio = longer >= shorter * max_ratio ? max_ratio :
                                                           longer / shorter;

            if (!isfinite(longer)) {
                return ADRENO_IR3_NUMERIC_RANGE;
            }
            /* Vulkan 1.3, 16.5.8: the taps stand along the longer axis. */
            lod += longer > 0 ? log2(longer / ratio) : -1000;
            if (longer > 1) {
                taps = (unsigned)ceil(ratio - 1e-6);
                axis[0] = major[0];
                axis[1] = major[1];
            }
        }
        uint32_t bias_bits = (sdw0 >> 19) & 0x1fffu;
        int32_t bias = (bias_bits & 0x1000u) ?
                       (int32_t)bias_bits - 0x2000 : (int32_t)bias_bits;
        double min_lod = ((sdw1 >> 20) & 0xfffu) / 256.0;
        double max_lod = ((sdw1 >> 8) & 0xfffu) / 256.0;
        double min_lod_clamp = (dw[6] & 0xfffu) / 256.0;
        if (min_lod > max_lod) {
            return ADRENO_IR3_UNSUPPORTED;
        }
        lod += bias / 256.0;
        if (lod < min_lod) { lod = min_lod; }
        if (lod > max_lod) { lod = max_lod; }
        if (implicit) {
            filter = lod > 0 ? xy_min : xy_mag;
        }
        if (lod < min_lod_clamp) { lod = min_lod_clamp; }
        if (lod < 0.0) { lod = 0.0; }
        if (lod > (double)miplvls) { lod = (double)miplvls; }
        for (unsigned i = 0; i < taps; i++) {
            double tap[4], along = (i + 0.5) / taps - 0.5;
            AdrenoIR3Status st = tex_sample_lod(run, &ts, &levels, filter, lod,
                                                u + along * axis[0],
                                                v + along * axis[1], offset, tap);
            if (st != ADRENO_IR3_RUNNING) {
                return st;
            }
            for (unsigned c = 0; c < 4; c++) {
                result[c] += tap[c] / taps;
            }
        }
    } else if (op == ADRENO_IR3_TEX_SAM_3D) {
        /* The layers of the one level are ARRAY_PITCH apart (fd6_layout.c). */
        uint64_t layer_bytes = (uint64_t)(dw[3] & 0x7fffffu) << 12;
        double w = bits_float(lod_or_layer) * depth - (filter ? 0.5 : 0.0);
        double w0 = floor(w), part = filter ? w - w0 : 0.0;

        if ((sdw0 >> 11 & 7) > 3) {
            return ADRENO_IR3_UNSUPPORTED;
        }
        if (!isfinite(w) || fabs(w0) > 1e9) {
            return ADRENO_IR3_NUMERIC_RANGE;
        }
        for (unsigned i = 0; i < 1 + filter; i++) {
            double layer[4], weight = i ? part : 1.0 - part;
            TexSurface slice = ts;
            int32_t z;

            if (!tex_wrap_coord(sdw0 >> 11 & 7, (int32_t)w0 + i, depth, &z)) {
                continue; /* a border of zeros, as in the plane */
            }
            slice.base += layer_bytes * z;
            AdrenoIR3Status st = tex_sample_2d_level(run, &slice, filter, wrap_s,
                                                     wrap_t, u, v, layer);
            if (st != ADRENO_IR3_RUNNING) {
                return st;
            }
            for (unsigned c = 0; c < 4; c++) {
                result[c] += weight * layer[c];
            }
        }
    } else {
        /* The one level 0, whose texels the offset counts. */
        AdrenoIR3Status st = tex_sample_2d_level(run, &ts, filter, wrap_s, wrap_t,
                                                 u + (double)offset[0] / width,
                                                 v + (double)offset[1] / height,
                                                 result);
        if (st != ADRENO_IR3_RUNNING) {
            return st;
        }
    }
    tex_apply_swizzle_f(swiz, result, out_rgba);
    return ADRENO_IR3_RUNNING;
}

static AdrenoIR3Status raster_tex_sample(void *opaque, AdrenoIR3TexOp op,
                                         unsigned tex_id, unsigned samp_id,
                                         unsigned dst_type,
                                         uint32_t coord0, uint32_t coord1,
                                         uint32_t lod_or_layer,
                                         const int32_t offset[2],
                                         const float *gradient,
                                         uint32_t out_rgba[4])
{
    RasterTexCtx *ctx = opaque;
    RasterRun *run = ctx->run;
    const Shader *sh = ctx->shader;

    if (tex_id >= sh->ntex) {
        return ADRENO_IR3_BAD_MEMORY;
    }
    uint64_t desc_va = sh->tex_const_va + (uint64_t)tex_id * 64u;
    bool has_samp = samp_id < sh->nsamp;
    uint64_t samp_va = has_samp ? sh->tex_samp_va + (uint64_t)samp_id * 16u : 0;
    return raster_tex_sample_from_vas(run, op, desc_va, has_samp, samp_va,
                                      dst_type, coord0, coord1, lod_or_layer,
                                      offset, gradient, out_rgba);
}

static AdrenoIR3Status raster_tex_sample_bindless(void *opaque, AdrenoIR3TexOp op,
                                                  unsigned base_slot,
                                                  unsigned tex_idx,
                                                  unsigned samp_idx,
                                                  unsigned dst_type,
                                                  uint32_t coord0, uint32_t coord1,
                                                  uint32_t lod_or_layer,
                                                  const int32_t offset[2],
                                                  const float *gradient,
                                                  uint32_t out_rgba[4])
{
    RasterTexCtx *ctx = opaque;
    RasterRun *run = ctx->run;
    const RasterConfig *c = &run->config;

    if (base_slot >= 5 || !c->bindless[base_slot].stride) {
        return ADRENO_IR3_BAD_MEMORY;
    }
    uint64_t base = c->bindless[base_slot].base;
    uint64_t stride = c->bindless[base_slot].stride;
    uint64_t tex_off = (uint64_t)tex_idx * stride;
    uint64_t samp_off = (uint64_t)samp_idx * stride;
    if (tex_off > UINT64_MAX - base || 63u > UINT64_MAX - (base + tex_off) ||
        samp_off > UINT64_MAX - base || 15u > UINT64_MAX - (base + samp_off)) {
        return ADRENO_IR3_BAD_MEMORY;
    }
    run->r->bindless_samples++;
    return raster_tex_sample_from_vas(run, op, base + tex_off, true,
                                      base + samp_off, dst_type,
                                      coord0, coord1, lod_or_layer, offset,
                                      gradient, out_rgba);
}

static AdrenoIR3Status raster_resolve_ubo(void *opaque, unsigned base_slot,
                                          unsigned index, uint64_t *va,
                                          uint64_t *bytes)
{
    RasterRun *run = opaque;
    const BindlessBase *b = &run->config.bindless[base_slot < 5 ? base_slot : 0];
    uint8_t d[8];

    if (base_slot >= 5 || !b->stride ||
        (uint64_t)index * b->stride > UINT64_MAX - 7 - b->base) {
        return ADRENO_IR3_BAD_MEMORY;
    }
    if (!data_read(run, b->base + (uint64_t)index * b->stride, d, sizeof(d))) {
        run->r->fault_address = b->base + (uint64_t)index * b->stride;
        return ADRENO_IR3_GLOBAL_FAULT;
    }
    /* A6XX_UBO: BASE_HI in bits 0..16, SIZE in vec4 above it. */
    uint32_t hi = little_u32(d + 4);
    *va = little_u32(d) | (uint64_t)(hi & 0x1ffff) << 32;
    *bytes = (uint64_t)(hi >> 17) * 16;
    return ADRENO_IR3_RUNNING;
}

/* Storage buffers of the bindless sets, in every stage. */
static AdrenoIR3Status raster_ibo_resolve(void *opaque, unsigned base_slot,
    unsigned index, uint64_t byte_offset, size_t component_bytes, size_t bytes,
    uint64_t *address, bool *data_access)
{
    RasterRun *run = opaque;
    const BindlessBase *b = &run->config.bindless[base_slot < 5 ? base_slot : 0];
    uint8_t raw[64];

    *data_access = false;
    *address = b->base + (uint64_t)index * sizeof(raw);
    if (base_slot >= 5 || b->stride != sizeof(raw)) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    if (*address < b->base || *address > UINT64_MAX - sizeof(raw)) {
        return ADRENO_IR3_BAD_MEMORY;
    }
    if (!data_read(run, *address, raw, sizeof(raw))) {
        return ADRENO_IR3_GLOBAL_FAULT;
    }
    return adreno_ir3_buffer_descriptor(raw, byte_offset, component_bytes, bytes,
                                        address, data_access);
}

static const AdrenoIR3IboOps raster_ibo_ops = {
    .resolve = raster_ibo_resolve,
};

static const AdrenoIR3TexOps raster_tex_ops = {
    .sample = raster_tex_sample,
    .sample_bindless = raster_tex_sample_bindless,
};

static bool register_fault(RasterRun *run)
{
    run->r->ir3_status = ADRENO_IR3_BAD_REGISTER;
    return fail(run, ADRENO_RASTER_IR3_FAULT);
}

static bool shader_init(RasterRun *run, AdrenoIR3State *s,
                         AdrenoRasterStage stage)
{
    Shader *shader = &run->config.shader[stage];
    run->r->stage = stage;
    adreno_ir3_init(s, shader->constants, shader->constant_dwords, shader->merged);
    adreno_ir3_set_cat4_sfu(s, (run->config.caps & ADRENO_RASTER_CAP_CAT4_SFU) != 0);
    adreno_ir3_set_cat0_kill(s, stage == ADRENO_RASTER_FRAGMENT &&
                                (run->config.caps & ADRENO_RASTER_CAP_G5_EXT) != 0);
    adreno_ir3_set_cat5_bindless(s, (run->config.caps & ADRENO_RASTER_CAP_G5_EXT) != 0);
    s->constant_valid = shader->constant_valid;
    s->half_constants = run->config.half_constants;
    s->preamble.mode = shader->preamble;
    s->float_ftz = run->config.caps & ADRENO_RASTER_CAP_DRIVER_STATE;
    s->preamble.resolve_ubo = raster_resolve_ubo;
    s->preamble.opaque = run;
    if (run->config.caps & ADRENO_RASTER_CAP_DRIVER_STATE) {
        s->uniform_shared = true;
        s->ibo_ops = &raster_ibo_ops;
        s->ibo_opaque = run;
    }
    if (!adreno_ir3_configure_registers(s, shader->full_vec4, shader->half_vec4)) {
        return register_fault(run);
    }
    return true;
}

/*
 * Samples at the interpolated input SRC and SRC + 1 and puts the texels into
 * the registers of the shader that is about to start.
 */
static bool prefetch_samples(RasterRun *run, AdrenoIR3State *s,
                             const AdrenoIR3Varying *varying,
                             const double ij[4][2])
{
    const RasterConfig *c = &run->config;
    RasterTexCtx ctx = { run, &run->config.shader[ADRENO_RASTER_FRAGMENT] };

    for (unsigned n = 0; n < c->prefetch_count; n++) {
        uint32_t cmd = c->prefetch[n], index = c->prefetch_index[n];
        uint32_t coord[2], texel[4];
        static const int32_t no_offset[2];
        unsigned src = cmd & 0x7f;
        bool half = cmd & (1u << 26);
        AdrenoIR3Status status = ADRENO_IR3_RUNNING;

        /* At the pixel, then at the first three of its quad for the gradient. */
        float at[4][2], gradient[4];
        for (unsigned k = 0; k < 8 && status == ADRENO_IR3_RUNNING; k++) {
            const uint32_t *v = varying[src + (k & 1)].vertex;
            double v0 = bits_float(v[0]), v1 = bits_float(v[1]);
            double v2 = bits_float(v[2]);
            float f = v0 + ij[k / 2][0] * (v1 - v0) + ij[k / 2][1] * (v2 - v0);

            if (!c->varying_valid[src + (k & 1)] || !isfinite(f)) {
                status = ADRENO_IR3_NUMERIC_RANGE;
            }
            at[k / 2][k & 1] = f;
        }
        memcpy(coord, at[0], sizeof(coord));
        for (unsigned k = 0; k < 4; k++) {
            gradient[k] = at[2 + k / 2][k & 1] - at[1][k & 1];
        }
        if (status == ADRENO_IR3_RUNNING) {
            status = cmd & (1u << 28) ?
                raster_tex_sample_bindless(&ctx, ADRENO_IR3_TEX_SAM,
                                           (cmd >> 11) & 31, index >> 16,
                                           index & 0xffff, half ? 0 : 1,
                                           coord[0], coord[1], 0, no_offset,
                                           gradient, texel) :
                raster_tex_sample(&ctx, ADRENO_IR3_TEX_SAM, (cmd >> 11) & 31,
                                  (cmd >> 7) & 15, half ? 0 : 1,
                                  coord[0], coord[1], 0, no_offset,
                                  gradient, texel);
        }
        if (status != ADRENO_IR3_RUNNING) {
            run->r->ir3_status = status;
            run->r->fault_register = 0xa99f + n;
            return fail(run, ADRENO_RASTER_IR3_FAULT);
        }
        for (unsigned i = 0; i < 4; i++) {
            uint32_t bits = texel[i];
            if (!(cmd >> 22 & 1u << i)) {
                continue;
            }
            if (half) {
                bits = half_narrow(bits_float(bits));
                bits = bits & 0x7c00 ? bits : bits & 0x8000; /* flushed */
            }
            if (!adreno_ir3_reg_write(s, ((cmd >> 16) & 63) + i, half, bits)) {
                return register_fault(run);
            }
        }
    }
    return true;
}

/* A pixel of a triangle, for the fragment shader. */
typedef struct Fragment {
    const Vertex *vertices;
    int64_t area;
    uint32_t x, y;
    AdrenoIR3Varying varying[RASTER_VARYINGS];
} Fragment;

/* The other pixels of the 2x2 quad: x is the other one, then y, then both. */
typedef struct Quad {
    AdrenoIR3State lane[3];
    Fragment pixel[3];
    bool ready;
    /* A pixel took another way, so that a lane has a gradient of its own. */
    bool split;
    /* The lanes stand behind the last derivative and may go on as pixels. */
    bool reusable;
} Quad;

static bool quad_step(RasterRun *run, AdrenoIR3State *s, const Fragment *f,
                      Quad *quad, uint64_t budget);

static bool shader_run(RasterRun *run, AdrenoIR3State *s, AdrenoRasterStage stage,
                       const Fragment *f)
{
    Shader *shader = &run->config.shader[stage];
    run->r->stage = stage;
    if (!run->budget) {
        return fail(run, ADRENO_RASTER_RESOURCE_LIMIT);
    }
    s->global_ops = &global_ops;
    s->global_opaque = run;
    RasterTexCtx tex_ctx = { run, shader };
    if (run->config.caps & ADRENO_RASTER_CAP_TEXTURES) {
        s->tex_ops = &raster_tex_ops;
        s->tex_opaque = &tex_ctx;
    }
    AdrenoIR3Status status = adreno_ir3_run(s, shader->code, shader->bytes, run->budget);
    bool reused = run->quad && s >= run->quad->lane && s < run->quad->lane + 3;
    if (status == ADRENO_IR3_WAIT_QUAD && reused) {
        /* The pixel before it ended without this derivative: other ways. */
        run->again = true;
        return false;
    } else if (status == ADRENO_IR3_WAIT_QUAD) {
        Quad own, *quad = run->quad ? run->quad : &own;

        quad->ready = quad->reusable = quad->split = false;
        while (status == ADRENO_IR3_WAIT_QUAD) {
            if (s->executed >= run->budget) {
                return fail(run, ADRENO_RASTER_RESOURCE_LIMIT);
            }
            if (!quad_step(run, s, f, quad, run->budget)) {
                return false;
            }
            status = adreno_ir3_run(s, shader->code, shader->bytes,
                                    run->budget - s->executed);
        }
        quad->reusable = status == ADRENO_IR3_END && !s->killed && !quad->split;
        for (unsigned i = 0; i < 3; i++) {
            /* A store or a kill does less in a lane that only helps. */
            quad->reusable &= !quad->lane[i].killed &&
                              !quad->lane[i].global_store_instructions;
        }
    }
    run->budget -= s->executed;
    run->r->instructions += s->executed;
    run->r->shader_bytes_read += s->global_bytes_read;
    run->r->shader_bytes_written += s->global_bytes_written;
    if (status != ADRENO_IR3_END) {
        run->r->ir3_status = status;
        run->r->fault_pc = s->pc;
        run->r->fault_instruction = s->fault_instruction;
        run->r->fault_address = s->global_fault_address;
        run->r->fault_write = s->global_fault_write;
        run->r->fault_bytes_completed = s->global_fault_bytes_completed;
        return fail(run, status == ADRENO_IR3_BUDGET ? ADRENO_RASTER_RESOURCE_LIMIT :
                    ADRENO_RASTER_IR3_FAULT);
    }
    return true;
}

/*
 * A shader that starts with SHPS has a preamble. It runs once for a draw and
 * writes the stage's constants. The copy ends with the draw: a next draw with
 * the same shader runs the preamble again.
 */
static bool shader_preamble(RasterRun *run, AdrenoRasterStage stage)
{
    Shader *shader = &run->config.shader[stage];
    AdrenoIR3State s;
    uint32_t hi = little_u32(shader->code + 4);
    size_t n = shader->constant_dwords;

    if (!(run->config.caps & ADRENO_RASTER_CAP_DRIVER_STATE) ||
        (hi & ~UINT32_C(0x18001000)) != 0x03820000) { /* any SY, JP, SS */
        return true;
    }
    shader->preamble_constants = calloc(n + 1, sizeof(uint32_t));
    shader->preamble_valid = calloc(n + 1, 1);
    if (!shader->preamble_constants || !shader->preamble_valid) {
        return fail(run, ADRENO_RASTER_RESOURCE_LIMIT);
    }
    if (n) {
        memcpy(shader->preamble_constants, shader->constants, n * 4);
        memcpy(shader->preamble_valid, shader->constant_valid, n);
    }
    shader->constants = shader->preamble_constants;
    shader->constant_valid = shader->preamble_valid;
    shader->preamble = ADRENO_IR3_PREAMBLE_RUN;
    if (!shader_init(run, &s, stage)) {
        return false;
    }
    s.preamble.constants = shader->preamble_constants;
    s.preamble.constant_valid = shader->preamble_valid;
    s.preamble.constant_dwords = n;
    if (!shader_run(run, &s, stage, NULL)) {
        return false;
    }
    /*
     * A preamble may leave out constants on a branch, and the main part then
     * reads undefined values that it does not use. They read as zero here.
     */
    memset(shader->preamble_valid, 1, n);
    shader->preamble = ADRENO_IR3_PREAMBLE_SKIP;
    return true;
}

static uint32_t half_widen(uint32_t h)
{
    float f = half_float(h);
    uint32_t bits;

    memcpy(&bits, &f, sizeof(bits));
    return bits;
}

static bool window_vertex(RasterRun *run, double clip_x, double clip_y,
                           Vertex *out)
{
    RasterConfig *c = &run->config;
    double x = clip_x * c->viewport[1] + c->viewport[0];
    double y = clip_y * c->viewport[3] + c->viewport[2];
    /* tu_device.cc subPixelPrecisionBits=8; tu_pipeline.cc grid=1/256. */
    if ((c->caps & ADRENO_RASTER_CAP_DRIVER_STATE) && isfinite(x) && isfinite(y)) {
        /* To the nearest point of the grid. Not measured on silicon. */
        x = floor(x * 256 + 0.5) / 256;
        y = floor(y * 256 + 0.5) / 256;
    }
    if (!isfinite(x) || !isfinite(y) ||
        x < -32768 || x > 32767 || y < -32768 || y > 32767 ||
        x * 256 != floor(x * 256) || y * 256 != floor(y * 256)) {
        return fail(run, ADRENO_RASTER_UNSUPPORTED_GEOMETRY);
    }
    out->x = (int32_t)(x * 256);
    out->y = (int32_t)(y * 256);
    out->clip_x = clip_x;
    out->clip_y = clip_y;
    return true;
}

static bool vertex(RasterRun *run, uint32_t index, uint32_t instance,
                   Vertex *out)
{
    RasterConfig *c = &run->config;
    AdrenoIR3State s;
    uint8_t input[16];
    run->r->stage = ADRENO_RASTER_VERTEX;
    run->r->fault_vertex = index;
    if (!shader_init(run, &s, ADRENO_RASTER_VERTEX)) {
        return false;
    }
    for (unsigned n = 0; n < c->attribute_count; n++) {
        const VertexAttribute *attr = &c->attribute[n];
        const VertexFetch *fetch = &c->fetch[attr->fetch];
        size_t bytes = attr->components * (attr->half ? 2 : 4);
        uint64_t elem;
        if (attr->instanced) {
            uint32_t step = attr->step_rate ? (instance / attr->step_rate) : 0;
            if (step > UINT32_MAX - c->instance_offset) {
                run->r->fault_address = fetch->base;
                return fail(run, ADRENO_RASTER_VERTEX_FETCH_FAULT);
            }
            elem = (uint64_t)(step + c->instance_offset);
        } else {
            if (index > UINT32_MAX - c->index_offset) {
                run->r->fault_address = fetch->base;
                return fail(run, ADRENO_RASTER_VERTEX_FETCH_FAULT);
            }
            elem = (uint64_t)(index + c->index_offset);
        }
        uint64_t offset = elem * fetch->stride + attr->offset;
        if (offset > fetch->size || bytes > fetch->size - offset ||
            offset > UINT64_MAX - fetch->base ||
            bytes - 1 > UINT64_MAX - (fetch->base + offset)) {
            run->r->fault_address = fetch->base;
            return fail(run, ADRENO_RASTER_VERTEX_FETCH_FAULT);
        }
        uint64_t va = fetch->base + offset;
        if (!data_read(run, va, input, bytes)) {
            run->r->fault_address = va;
            return fail(run, ADRENO_RASTER_VERTEX_FETCH_FAULT);
        }
        for (unsigned i = 0; i < attr->components; i++) {
            uint32_t bits = attr->half ?
                            half_widen(input[i * 2] | input[i * 2 + 1] << 8) :
                            little_u32(input + i * 4);
            if (!adreno_ir3_reg_write(&s, attr->reg + i, false, bits)) {
                return register_fault(run);
            }
        }
    }
    if (c->vertexid_reg != 252) {
        if (!adreno_ir3_reg_write(&s, c->vertexid_reg, false,
                index + (c->add_offset & 1 ? c->index_offset : 0))) {
            return register_fault(run);
        }
    }
    if (c->instanceid_reg != 252) {
        if (!adreno_ir3_reg_write(&s, c->instanceid_reg, false,
                instance + (c->add_offset & 2 ? c->instance_offset : 0))) {
            return register_fault(run);
        }
    }
    if (!shader_run(run, &s, ADRENO_RASTER_VERTEX, NULL)) {
        return false;
    }
    double p[4];
    for (unsigned i = 0; i < 4; i++) {
        uint32_t bits;
        if (!adreno_ir3_reg_read(&s, c->position_reg + i, false, &bits)) {
            return register_fault(run);
        }
        p[i] = bits_float(bits);
        if (!isfinite(p[i])) {
            return fail(run, ADRENO_RASTER_UNSUPPORTED_GEOMETRY);
        }
    }
    /* XY clipping is performed on each triangle below. Z/W remain bounded. */
    if (p[3] <= 0.0 || p[2] > p[3] ||
        p[2] < (c->clip_control & 0x40 ? 0.0 : -p[3])) {
        return fail(run, ADRENO_RASTER_UNSUPPORTED_GEOMETRY);
    }
    if (!window_vertex(run, p[0] / p[3], p[1] / p[3], out)) {
        return false;
    }
    out->clip_z = p[2] / p[3];
    out->clip_w = p[3];
    for (unsigned i = 0; i < c->varying_count; i++) {
        if (c->varying_valid[i] && c->varying_source[i] == 252) {
            out->varying[i] = 0;
        } else if (c->varying_valid[i] &&
                   !adreno_ir3_reg_read(&s, c->varying_source[i], false,
                                     &out->varying[i])) {
            return register_fault(run);
        }
    }
    run->r->vertices_completed++;
    return true;
}

static int64_t edge(const Vertex *a, const Vertex *b, int64_t x, int64_t y);

static bool blend_factor_supported(unsigned f)
{
    return f == 0 || f == 1 || (f >= 4 && f <= 16);
}

static bool blend_control_valid(uint32_t bc)
{
    unsigned rgb_s = bc & 31u, rgb_op = (bc >> 5) & 7u, rgb_d = (bc >> 8) & 31u;
    unsigned a_s = (bc >> 16) & 31u, a_op = (bc >> 21) & 7u, a_d = (bc >> 24) & 31u;
    return blend_factor_supported(rgb_s) && blend_factor_supported(rgb_d) &&
           blend_factor_supported(a_s) && blend_factor_supported(a_d) &&
           rgb_op <= 4 && a_op <= 4;
}

static bool cmp_u32(unsigned func, uint32_t a, uint32_t b)
{
    switch (func) {
    case 0: return false;
    case 1: return a < b;
    case 2: return a == b;
    case 3: return a <= b;
    case 4: return a > b;
    case 5: return a != b;
    case 6: return a >= b;
    case 7: return true;
    default: return false;
    }
}

static bool cmp_f32(unsigned func, float a, float b)
{
    switch (func) {
    case 0: return false;
    case 1: return a < b;
    case 2: return a == b;
    case 3: return a <= b;
    case 4: return a > b;
    case 5: return a != b;
    case 6: return a >= b;
    case 7: return true;
    default: return false;
    }
}

static uint8_t stencil_op(unsigned op, uint8_t cur, uint8_t ref)
{
    switch (op) {
    case 0: return cur;
    case 1: return 0;
    case 2: return ref;
    case 3: return cur < 255 ? (uint8_t)(cur + 1) : 255;
    case 4: return cur > 0 ? (uint8_t)(cur - 1) : 0;
    case 5: return (uint8_t)~cur;
    case 6: return (uint8_t)(cur + 1);
    case 7: return (uint8_t)(cur - 1);
    default: return cur;
    }
}

static double clamp01(double v)
{
    return v < 0.0 ? 0.0 : v > 1.0 ? 1.0 : v;
}

static uint8_t f32_to_unorm8(double value)
{
    if (value <= 0.0) {
        return 0;
    }
    if (value >= 1.0) {
        return 255;
    }
    /* Measured A650 F32 -> RGBA8 mapping from adreno-a650-unorm8.md. */
    return (uint8_t)floor(value / 0x1.0101p-8 + 0.5);
}

static void blend_factor_eval(unsigned factor, const double src[4],
                              const double dst[4], const float bc[4],
                              bool alpha_only, double out[4])
{
    double f = 0.0;
    if (alpha_only) {
        switch (factor) {
        case 0: f = 0.0; break;
        case 1: f = 1.0; break;
        case 4: case 6: f = src[3]; break;
        case 5: case 7: f = 1.0 - src[3]; break;
        case 8: case 10: f = dst[3]; break;
        case 9: case 11: f = 1.0 - dst[3]; break;
        case 12: case 14: f = bc[3]; break;
        case 13: case 15: f = 1.0 - bc[3]; break;
        case 16: f = 1.0; break;
        default: f = 0.0; break;
        }
        out[3] = f;
        return;
    }
    for (unsigned c = 0; c < 3; c++) {
        switch (factor) {
        case 0: out[c] = 0.0; break;
        case 1: out[c] = 1.0; break;
        case 4: out[c] = src[c]; break;
        case 5: out[c] = 1.0 - src[c]; break;
        case 6: out[c] = src[3]; break;
        case 7: out[c] = 1.0 - src[3]; break;
        case 8: out[c] = dst[c]; break;
        case 9: out[c] = 1.0 - dst[c]; break;
        case 10: out[c] = dst[3]; break;
        case 11: out[c] = 1.0 - dst[3]; break;
        case 12: out[c] = bc[c]; break;
        case 13: out[c] = 1.0 - bc[c]; break;
        case 14: out[c] = bc[3]; break;
        case 15: out[c] = 1.0 - bc[3]; break;
        case 16: out[c] = src[3] < (1.0 - dst[3]) ? src[3] : (1.0 - dst[3]); break;
        default: out[c] = 0.0; break;
        }
    }
}

static double blend_combine(unsigned op, double s, double sf, double d, double df)
{
    switch (op) {
    case 0: return s * sf + d * df;
    case 1: return s * sf - d * df;
    case 2: return d * df - s * sf;
    case 3: return s < d ? s : d;
    case 4: return s > d ? s : d;
    default: return s;
    }
}

static bool buffer_addr(RasterRun *run, uint64_t base, uint32_t pitch,
                        uint64_t array_pitch, unsigned pixel_bytes,
                        uint32_t x, uint32_t y, uint64_t *va_out)
{
    uint64_t row_offset = (uint64_t)x * pixel_bytes;
    uint64_t offset = (uint64_t)y * pitch + row_offset;
    if (row_offset >= pitch || pixel_bytes > pitch - row_offset ||
        offset > array_pitch || pixel_bytes > array_pitch - offset) {
        run->r->fault_address = base;
        run->r->fault_write = true;
        return fail(run, ADRENO_RASTER_MEMORY_FAULT);
    }
    *va_out = base + offset;
    return true;
}

static bool depth_stencil_test(RasterRun *run, uint32_t x, uint32_t y,
                               const Vertex vertices[3], int64_t area,
                               bool is_front, bool has_override_z,
                               double override_z, bool *passed_out)
{
    const RasterConfig *c = &run->config;
    const DepthConfig *dc = &c->depth;
    const StencilConfig *sc = &c->stencil;
    *passed_out = true;
    if (!dc->test_enable && !dc->write_enable && !sc->enable) {
        return true;
    }

    uint64_t z_va = 0, s_va = 0;
    uint8_t z_raw[4] = { 0 };
    bool need_z_buf = dc->test_enable || dc->write_enable ||
                      (sc->enable && !sc->separate);
    if (need_z_buf) {
        if (!buffer_addr(run, dc->base, dc->pitch, dc->array_pitch,
                         dc->pixel_bytes, x, y, &z_va)) {
            return false;
        }
        if (!data_read(run, z_va, z_raw, dc->pixel_bytes)) {
            run->r->fault_address = z_va;
            run->r->fault_write = false;
            return fail(run, ADRENO_RASTER_MEMORY_FAULT);
        }
    }

    uint8_t cur_s = 0;
    if (sc->enable) {
        if (sc->separate) {
            if (!buffer_addr(run, sc->base, sc->pitch, sc->array_pitch, 1,
                             x, y, &s_va)) {
                return false;
            }
            if (!data_read(run, s_va, &cur_s, 1)) {
                run->r->fault_address = s_va;
                run->r->fault_write = false;
                return fail(run, ADRENO_RASTER_MEMORY_FAULT);
            }
        } else {
            cur_s = z_raw[3];
        }
    }

    bool use_bf = sc->enable_bf && !is_front;
    uint8_t s_ref = use_bf ? sc->bf_ref : sc->ref;
    uint8_t s_mask = use_bf ? sc->bf_mask : sc->mask;
    uint8_t s_wrmask = use_bf ? sc->bf_wrmask : sc->wrmask;
    unsigned s_func = use_bf ? sc->func_bf : sc->func;
    unsigned s_fail = use_bf ? sc->fail_bf : sc->fail_op;
    unsigned s_zpass = use_bf ? sc->zpass_bf : sc->zpass_op;
    unsigned s_zfail = use_bf ? sc->zfail_bf : sc->zfail_op;

    bool stencil_pass = true;
    if (sc->enable) {
        stencil_pass = cmp_u32(s_func, (uint32_t)(s_ref & s_mask),
                               (uint32_t)(cur_s & s_mask));
    }

    bool depth_pass = true;
    double win_z = 0.0;
    if (stencil_pass && (dc->test_enable || dc->write_enable)) {
        if (has_override_z) {
            win_z = override_z;
        } else {
            int64_t sx = (int64_t)x * 256 + 128, sy = (int64_t)y * 256 + 128;
            double w0 = (double)edge(&vertices[1], &vertices[2], sx, sy) / (double)area;
            double w1 = (double)edge(&vertices[2], &vertices[0], sx, sy) / (double)area;
            double w2 = (double)edge(&vertices[0], &vertices[1], sx, sy) / (double)area;
            double cz = w0 * vertices[0].clip_z + w1 * vertices[1].clip_z +
                        w2 * vertices[2].clip_z;
            win_z = cz * c->viewport[5] + c->viewport[4];
        }
        if (!isfinite(win_z)) {
            return fail(run, ADRENO_RASTER_UNSUPPORTED_GEOMETRY);
        }
        if (dc->clamp_enable || dc->format != 4) {
            win_z = clamp01(win_z);
        }
        if (dc->test_enable) {
            if (dc->format == 1) {
                uint32_t cur_d = (uint32_t)z_raw[0] | ((uint32_t)z_raw[1] << 8);
                uint32_t new_d = (uint32_t)floor(win_z * 65535.0 + 0.5);
                depth_pass = cmp_u32(dc->func, new_d, cur_d);
            } else if (dc->format == 2) {
                uint32_t cur_d = little_u32(z_raw) & 0xffffffu;
                uint32_t new_d = (uint32_t)floor(win_z * 16777215.0 + 0.5);
                depth_pass = cmp_u32(dc->func, new_d, cur_d);
            } else {
                float cur_d = bits_float(little_u32(z_raw));
                depth_pass = cmp_f32(dc->func, (float)win_z, cur_d);
            }
        }
    }

    uint8_t new_s = cur_s;
    bool write_s = false;
    if (sc->enable) {
        unsigned op = !stencil_pass ? s_fail :
                      !depth_pass ? s_zfail : s_zpass;
        uint8_t updated = stencil_op(op, cur_s, s_ref);
        new_s = (uint8_t)((cur_s & ~s_wrmask) | (updated & s_wrmask));
        write_s = (s_wrmask != 0);
    }

    bool write_z = stencil_pass && depth_pass && dc->test_enable && dc->write_enable;
    if (write_z || (write_s && !sc->separate)) {
        uint8_t out_z[4];
        memcpy(out_z, z_raw, dc->pixel_bytes);
        if (write_z) {
            if (dc->format == 1) {
                uint32_t d16 = (uint32_t)floor(win_z * 65535.0 + 0.5);
                out_z[0] = d16 & 0xffu;
                out_z[1] = (d16 >> 8) & 0xffu;
            } else if (dc->format == 2) {
                uint32_t d24 = (uint32_t)floor(win_z * 16777215.0 + 0.5);
                out_z[0] = d24 & 0xffu;
                out_z[1] = (d24 >> 8) & 0xffu;
                out_z[2] = (d24 >> 16) & 0xffu;
            } else {
                uint32_t fb;
                float fz = (float)win_z;
                memcpy(&fb, &fz, 4);
                for (unsigned b = 0; b < 4; b++) {
                    out_z[b] = fb >> (b * 8);
                }
            }
        }
        if (write_s && !sc->separate) {
            out_z[3] = new_s;
        }
        size_t completed = 0;
        bool ok = data_write(run, z_va, out_z, dc->pixel_bytes, &completed);
        run->r->depth_bytes_written += completed;
        if (!ok || completed != dc->pixel_bytes) {
            run->r->fault_address = z_va + completed;
            run->r->fault_write = true;
            run->r->fault_bytes_completed = completed;
            return fail(run, ADRENO_RASTER_MEMORY_FAULT);
        }
    }
    if (write_s && sc->separate) {
        size_t completed = 0;
        bool ok = data_write(run, s_va, &new_s, 1, &completed);
        run->r->stencil_bytes_written += completed;
        if (!ok || completed != 1) {
            run->r->fault_address = s_va;
            run->r->fault_write = true;
            run->r->fault_bytes_completed = completed;
            return fail(run, ADRENO_RASTER_MEMORY_FAULT);
        }
    }

    if (!stencil_pass) {
        run->r->fragments_stencil_failed++;
        *passed_out = false;
    } else if (!depth_pass) {
        run->r->fragments_depth_failed++;
        *passed_out = false;
    }
    return true;
}

/* The registers and varyings a fragment shader starts with. */
/* Perspective-correct I and J at the centre of a pixel. */
static bool perspective_ij(const Fragment *f, uint32_t x, uint32_t y, double ij[2])
{
    double weight[3], norm = 0;

    for (unsigned i = 0; i < 3; i++) {
        weight[i] = (double)edge(&f->vertices[(i + 1) % 3],
                                 &f->vertices[(i + 2) % 3],
                                 (int64_t)x * 256 + 128,
                                 (int64_t)y * 256 + 128) / f->area /
                    f->vertices[i].clip_w;
        norm += weight[i];
    }
    ij[0] = weight[1] / norm;
    ij[1] = weight[2] / norm;
    return isfinite(ij[0]) && isfinite(ij[1]);
}

static bool fragment_inputs(RasterRun *run, AdrenoIR3State *s, Fragment *f,
                            bool helper)
{
    RasterConfig *c = &run->config;
    const Vertex *vertices = f->vertices;
    int64_t area = f->area;
    uint32_t x = f->x, y = f->y;

    if (!shader_init(run, s, ADRENO_RASTER_FRAGMENT)) {
        return false;
    }
    s->enable_quad = c->caps & ADRENO_RASTER_CAP_DRIVER_STATE;
    s->helper = helper;
    if (c->varying_count) {
        /* Perspective correction belongs here, once. BARY.F then uses the
         * resulting normalized I/J and the actual linked VS values. */
        const struct { unsigned reg; bool perspective; } ij[] = {
            { c->bary_reg, true }, { c->linear_reg, false },
        };
        double cover[3], fetch_ij[4][2] = { { 0 } };
        for (unsigned i = 0; i < 3; i++) {
            cover[i] = (double)edge(&vertices[(i + 1) % 3],
                                    &vertices[(i + 2) % 3],
                                    (int64_t)x * 256 + 128,
                                    (int64_t)y * 256 + 128) / area;
            for (unsigned k = 0; k < c->varying_count; k++) {
                if (c->varying_valid[k]) {
                    f->varying[k].vertex[i] = vertices[i].varying[k];
                }
            }
        }
        for (unsigned m = 0; m < 2; m++) {
            double weight[3], norm = 0;
            if (ij[m].reg == 252 && (m || !c->prefetch_count)) {
                continue;
            }
            for (unsigned i = 0; i < 3; i++) {
                weight[i] = ij[m].perspective ? cover[i] / vertices[i].clip_w :
                                                cover[i];
                norm += weight[i];
            }
            if (!isfinite(norm) || (s->helper ? norm == 0 : norm <= 0)) {
                return fail(run, ADRENO_RASTER_UNSUPPORTED_GEOMETRY);
            }
            for (unsigned i = 0; i < 2; i++) {
                double normalized = weight[i + 1] / norm;
                if (!isfinite(normalized) ||
                    (!s->helper && (normalized < 0 || normalized > 1))) {
                    return fail(run, ADRENO_RASTER_UNSUPPORTED_GEOMETRY);
                }
                if (!m) {
                    fetch_ij[0][i] = normalized;
                }
                float value = normalized;
                uint32_t bits;
                memcpy(&bits, &value, sizeof(bits));
                if (ij[m].reg != 252 &&
                    !adreno_ir3_reg_write(s, ij[m].reg + i, false, bits)) {
                    return register_fault(run);
                }
            }
        }
        if (!adreno_ir3_bind_varyings(s, f->varying, c->varying_valid,
                                     c->varying_count)) {
            return register_fault(run);
        }
        if (c->prefetch_count) {
            for (unsigned i = 0; i < 3; i++) {
                if (!perspective_ij(f, (x & ~1u) + (i == 1), (y & ~1u) + (i == 2),
                                    fetch_ij[i + 1])) {
                    return fail(run, ADRENO_RASTER_UNSUPPORTED_GEOMETRY);
                }
            }
            if (!prefetch_samples(run, s, f->varying, fetch_ij)) {
                return false;
            }
        }
    }
    if (c->xy_reg != 252 &&
        (!adreno_ir3_reg_write(s, c->xy_reg, false, x * 16 + 8) ||
         !adreno_ir3_reg_write(s, c->xy_reg + 1, false, y * 16 + 8))) {
        return register_fault(run);
    }
    return true;
}

/* What a helper invocation writes goes nowhere. */
static bool helper_write(void *opaque, uint64_t va, const void *data,
                         size_t bytes, size_t *completed)
{
    (void)opaque;
    (void)va;
    (void)data;
    *completed = bytes;
    return true;
}

static const AdrenoIR3GlobalOps helper_ops = { data_read, helper_write };

/*
 * S waits for a derivative. Bring the other pixels of its quad to the same
 * place, which are outside of the triangle or have their own turn: here they
 * only compute, and leave no trace.
 */
static bool quad_step(RasterRun *run, AdrenoIR3State *s, const Fragment *f,
                      Quad *quad, uint64_t budget)
{
    const Shader *shader = &run->config.shader[ADRENO_RASTER_FRAGMENT];
    AdrenoIR3State *lane[4];
    unsigned place = (f->x & 1) | (f->y & 1) << 1;
    AdrenoIR3Status status;

    lane[place] = s;
    for (unsigned i = 0; i < 3; i++) {
        AdrenoIR3State *h = &quad->lane[i];
        Fragment *p = &quad->pixel[i];

        if (!quad->ready) {
            p->vertices = f->vertices;
            p->area = f->area;
            p->x = f->x ^ ((i + 1) & 1);
            p->y = f->y ^ ((i + 1) >> 1);
            if (!fragment_inputs(run, h, p, true)) {
                return false;
            }
            h->global_ops = &helper_ops;
            h->global_opaque = run;
            h->tex_ops = s->tex_ops;
            h->tex_opaque = s->tex_opaque;
        }
        for (;;) {
            status = h->executed >= budget ? ADRENO_IR3_BUDGET :
                adreno_ir3_run(h, shader->code, shader->bytes, budget - h->executed);
            if (status != ADRENO_IR3_WAIT_QUAD || h->pc >= s->pc ||
                !adreno_ir3_waits_for_texture(h)) {
                break;
            }
            /* It is at a texture that S went around. */
            AdrenoIR3State *const alone[4] = { h };
            quad->split = true;
            status = adreno_ir3_release_texture(alone);
            if (status != ADRENO_IR3_RUNNING) {
                goto fault;
            }
        }
        lane[place ^ (i + 1)] = h;
        if (status == ADRENO_IR3_WAIT_QUAD && h->pc == s->pc) {
            continue;
        }
        if (!adreno_ir3_waits_for_texture(s) || status == ADRENO_IR3_BUDGET) {
            goto fault;
        }
        /* It goes around the texture where S is. */
        lane[place ^ (i + 1)] = NULL;
        quad->split = true;
    }
    quad->ready = true;
    status = adreno_ir3_waits_for_texture(s) ? adreno_ir3_release_texture(lane) :
                                               adreno_ir3_release_quad(lane);
    if (status == ADRENO_IR3_RUNNING) {
        return true;
    }
fault:
    /* Also a quad whose pixels took different ways: that has no derivative. */
    run->r->ir3_status = status == ADRENO_IR3_END ? ADRENO_IR3_UNSUPPORTED : status;
    run->r->fault_pc = s->pc;
    run->r->fault_instruction = s->scalar_instruction;
    return fail(run, status == ADRENO_IR3_BUDGET ? ADRENO_RASTER_RESOURCE_LIMIT :
                ADRENO_RASTER_IR3_FAULT);
}

static bool fragment(RasterRun *run, uint32_t x, uint32_t y,
                     const Vertex vertices[3], int64_t area, bool is_front)
{
    RasterConfig *c = &run->config;
    AdrenoIR3State own, *s = NULL;
    Fragment pixel_in = { .vertices = vertices, .area = area, .x = x, .y = y };
    uint8_t pixel[16];
    bool ds_passed = true;
    run->r->fault_x = x;
    run->r->fault_y = y;
    bool late_z = (c->caps & ADRENO_RASTER_CAP_G5_EXT) != 0;
    uint64_t budget_used = late_z ? run->r->fragments_attempted :
                                    run->r->fragments_completed;
    if (budget_used >= run->limits->max_fragments) {
        return fail(run, ADRENO_RASTER_RESOURCE_LIMIT);
    }
    run->r->fragments_attempted++;
    if (!late_z) {
        if (!depth_stencil_test(run, x, y, vertices, area, is_front,
                                false, 0.0, &ds_passed)) {
            return false;
        }
        if (!ds_passed) {
            return true;
        }
    }
    if (run->quad && run->quad->reusable) {
        for (unsigned i = 0; i < 3; i++) {
            if (run->quad->pixel[i].x == x && run->quad->pixel[i].y == y) {
                s = &run->quad->lane[i];
                s->helper = false;
            }
        }
    }
    if (!s) {
        s = &own;
        if (!fragment_inputs(run, s, &pixel_in, false)) {
            return false;
        }
    }
    if (!shader_run(run, s, ADRENO_RASTER_FRAGMENT, &pixel_in)) {
        if (!run->again || s->global_store_instructions) {
            return false;
        }
        run->again = run->quad->reusable = false;
        s = &own;
        if (!fragment_inputs(run, s, &pixel_in, false) ||
            !shader_run(run, s, ADRENO_RASTER_FRAGMENT, &pixel_in)) {
            return false;
        }
    }
    if (s->killed) {
        run->r->fragments_killed++;
        return true;
    }
    if (late_z) {
        bool has_override_z = false;
        double override_z = 0.0;
        if (c->fs_depth_export) {
            uint32_t zbits;
            if (!adreno_ir3_reg_read(s, c->fs_depth_reg, false, &zbits)) {
                return register_fault(run);
            }
            override_z = bits_float(zbits);
            if (!isfinite(override_z)) {
                return fail(run, ADRENO_RASTER_COLOR_CONVERSION_FAULT);
            }
            has_override_z = true;
            run->r->depth_exports++;
        }
        if (!depth_stencil_test(run, x, y, vertices, area, is_front,
                                has_override_z, override_z, &ds_passed)) {
            return false;
        }
        if (!ds_passed) {
            return true;
        }
    }
    /* The FS runs once. Each MRT selects its own native export vector and
     * storage format; expected readback data never enters this path. */
    for (unsigned target_index = 0; target_index < c->color_count; target_index++) {
        const ColorTarget *target = &c->color[target_index];
        if (!target->enabled) {
            continue;
        }
        uint32_t raw_bits[4];
        double src_f[4] = { 0 };
        for (unsigned i = 0; i < 4; i++) {
            if (!adreno_ir3_reg_read(s, target->reg + i, target->half,
                                     &raw_bits[i])) {
                return register_fault(run);
            }
            if (target->half) {
                raw_bits[i] = half_widen(raw_bits[i]);
            }
            if (target->format != 0x83) {
                src_f[i] = bits_float(raw_bits[i]);
                if (!isfinite(src_f[i]) &&
                    (target->format == 0x30 || target->format == 0x03 ||
                     target->blend_enable)) {
                    return fail(run, ADRENO_RASTER_COLOR_CONVERSION_FAULT);
                }
            }
        }
        if (target->write_mask == 0) {
            continue;
        }
        uint64_t offset = 0, block_off = 0;
        run->r->stage = ADRENO_RASTER_COLOR_WRITE;
        if (!adreno_surface_pixel_offset(target->tile_mode, target->pitch,
                                  target->array_pitch, target->pixel_bytes,
                                  x, y, &offset, &block_off)) {
            run->r->fault_address = target->base;
            run->r->fault_write = true;
            return fail(run, ADRENO_RASTER_MEMORY_FAULT);
        }
        uint64_t va = target->base + offset;
        uint64_t flag_va = 0;
        if (target->ubwc_enabled) {
            unsigned bw, bh;
            ubwc_block_dims(target->pixel_bytes, &bw, &bh);
            uint64_t flag_off = (uint64_t)(y / bh) * target->flag_pitch +
                                (uint64_t)(x / bw);
            if (flag_off >= target->flag_array_pitch) {
                run->r->fault_address = target->flag_base;
                run->r->fault_write = true;
                return fail(run, ADRENO_RASTER_MEMORY_FAULT);
            }
            flag_va = target->flag_base + flag_off;
            uint8_t flag = 0;
            if (!data_read(run, flag_va, &flag, 1)) {
                run->r->fault_address = flag_va;
                run->r->fault_write = false;
                return fail(run, ADRENO_RASTER_MEMORY_FAULT);
            }
            if (flag == 0xffu || flag == 0xfeu) {
                /* Materialize fast-clear UBWC block before partial pixel update. */
                uint8_t fill_px[16] = { 0 };
                uint8_t block_buf[256];
                adreno_ubwc_fast_clear(fill_px, target->format, flag);
                for (unsigned p = 0; p < 256u; p += target->pixel_bytes) {
                    memcpy(block_buf + p, fill_px, target->pixel_bytes);
                }
                size_t done = 0;
                if (!data_write(run, target->base + block_off, block_buf, 256u, &done) ||
                    done != 256u) {
                    run->r->fault_address = target->base + block_off + done;
                    run->r->fault_write = true;
                    run->r->fault_bytes_completed = done;
                    return fail(run, ADRENO_RASTER_MEMORY_FAULT);
                }
                uint8_t zero_flag = 0x00u;
                done = 0;
                if (!data_write(run, flag_va, &zero_flag, 1, &done) || done != 1) {
                    run->r->fault_address = flag_va;
                    run->r->fault_write = true;
                    run->r->fault_bytes_completed = done;
                    return fail(run, ADRENO_RASTER_MEMORY_FAULT);
                }
                run->r->ubwc_fast_clears++;
            } else if (flag != 0x00u) {
                return state_fault(run, 0x8903 + target_index * 3, flag);
            }
            run->r->ubwc_blocks_written++;
        }
        uint8_t dst_raw[16] = { 0 };
        if (target->blend_enable || target->write_mask != 0xfu) {
            if (!data_read(run, va, dst_raw, target->pixel_bytes)) {
                run->r->fault_address = va;
                run->r->fault_write = false;
                return fail(run, ADRENO_RASTER_MEMORY_FAULT);
            }
            if (target->swap_rb) {
                swap_bytes(&dst_raw[0], &dst_raw[2]);
            }
        }
        if (target->blend_enable) {
            double dst_f[4], sf[4], df[4], out_f[4];
            if (target->format == 0x30) {
                for (unsigned i = 0; i < 4; i++) {
                    src_f[i] = clamp01(src_f[i]);
                    dst_f[i] = dst_raw[i] / 255.0;
                }
            } else if (target->format == 0x03) {
                for (unsigned i = 0; i < 4; i++) {
                    src_f[i] = clamp01(src_f[i]);
                    dst_f[i] = i == 3; /* as a texture: r, 0, 0, 1 */
                }
                dst_f[0] = dst_raw[0] / 255.0;
            } else if (target->format == 0x62) {
                for (unsigned i = 0; i < 4; i++) {
                    dst_f[i] = half_float(dst_raw[i * 2] | dst_raw[i * 2 + 1] << 8);
                }
            } else {
                for (unsigned i = 0; i < 4; i++) {
                    dst_f[i] = bits_float(little_u32(dst_raw + i * 4));
                }
            }
            uint32_t bc = target->blend_control;
            blend_factor_eval(bc & 31u, src_f, dst_f, c->blend_const, false, sf);
            blend_factor_eval((bc >> 8) & 31u, src_f, dst_f, c->blend_const, false, df);
            blend_factor_eval((bc >> 16) & 31u, src_f, dst_f, c->blend_const, true, sf);
            blend_factor_eval((bc >> 24) & 31u, src_f, dst_f, c->blend_const, true, df);
            unsigned rgb_op = (bc >> 5) & 7u, a_op = (bc >> 21) & 7u;
            for (unsigned i = 0; i < 3; i++) {
                out_f[i] = blend_combine(rgb_op, src_f[i], sf[i], dst_f[i], df[i]);
            }
            out_f[3] = blend_combine(a_op, src_f[3], sf[3], dst_f[3], df[3]);
            for (unsigned i = 0; i < 4; i++) {
                if (target->format == 0x30 || target->format == 0x03) {
                    pixel[i] = f32_to_unorm8(out_f[i]);
                } else if (target->format == 0x62) {
                    uint32_t h = half_narrow(out_f[i]);
                    pixel[i * 2] = h;
                    pixel[i * 2 + 1] = h >> 8;
                } else {
                    float f = (float)out_f[i];
                    uint32_t fb;
                    memcpy(&fb, &f, 4);
                    for (unsigned b = 0; b < 4; b++) {
                        pixel[i * 4 + b] = fb >> (b * 8);
                    }
                }
            }
        } else if (target->format == 0x30 || target->format == 0x03) {
            for (unsigned i = 0; i < 4; i++) {
                pixel[i] = f32_to_unorm8(src_f[i]);
            }
        } else if (target->format == 0x62) {
            for (unsigned i = 0; i < 4; i++) {
                uint32_t h = half_narrow(src_f[i]);
                pixel[i * 2] = h;
                pixel[i * 2 + 1] = h >> 8;
            }
        } else {
            for (unsigned i = 0; i < 4; i++) {
                for (unsigned b = 0; b < 4; b++) {
                    pixel[i * 4 + b] = raw_bits[i] >> (b * 8);
                }
            }
        }
        if (target->write_mask != 0xfu) {
            unsigned channels = target->format == 0x03 ? 1 : 4;
            unsigned ch_bytes = target->pixel_bytes / channels;
            for (unsigned i = 0; i < channels; i++) {
                if (!(target->write_mask & (1u << i))) {
                    memcpy(pixel + i * ch_bytes, dst_raw + i * ch_bytes, ch_bytes);
                }
            }
        }
        if (target->swap_rb) {
            swap_bytes(&pixel[0], &pixel[2]);
        }
        size_t completed = 0;
        bool ok = data_write(run, va, pixel, target->pixel_bytes, &completed);
        if (completed > target->pixel_bytes) {
            return fail(run, ADRENO_RASTER_MEMORY_FAULT);
        }
        run->r->color_bytes_written += completed;
        if (!ok || completed != target->pixel_bytes) {
            run->r->fault_address = completed < target->pixel_bytes ?
                                    va + completed : va;
            run->r->fault_write = true;
            run->r->fault_bytes_completed = completed;
            return fail(run, ADRENO_RASTER_MEMORY_FAULT);
        }
    }
    run->r->fragments_completed++;
    return true;
}

static int64_t edge(const Vertex *a, const Vertex *b, int64_t x, int64_t y)
{
    return ((int64_t)b->x - a->x) * (y - a->y) -
           ((int64_t)b->y - a->y) * (x - a->x);
}

/* cat6 uses bits 14..19 for bindless operations and 54..58 otherwise.
 * Admit only known loads. This excludes STG, STL, STC, STIB, LDC.K (which
 * populates constants) and unimplemented atomics. Reject backward branches
 * so the shader length bounds each invocation's instruction count. */
static bool shader_can_batch(const uint8_t *code, size_t bytes)
{
    for (size_t off = 0; off + 8 <= bytes; off += 8) {
        uint64_t w = little_u32(code + off) |
                     ((uint64_t)little_u32(code + off + 4) << 32);
        unsigned category = w >> 61;
        if (category == 0) {
            unsigned op = ((w >> 55) & 15) | (((w >> 49) & 1) << 4);
            if ((op == 1 || op == 2 || op == 23) && (int32_t)w <= 0) {
                return false;
            }
        } else if (category == 6) {
            unsigned op = (w >> 54) & 31;
            unsigned ibo = (w >> 14) & 63;
            if ((w >> 53) & 1) {
                if (ibo != 0x06 && !(ibo == 0x1e && ((w >> 52) & 127) == 2)) {
                    return false;
                }
            } else if (op != 0 && op != 1) {
                return false;
            }
        }
    }
    return true;
}

static bool triangle_rows(RasterRun *run, const Vertex v[3], int64_t area,
                          const bool inclusive[3], int32_t xmin, int32_t ymin,
                          int32_t xmax, int32_t ymax, int32_t row_start,
                          int32_t row_end, int32_t n)
{
    const RasterConfig *c = &run->config;
    if (run->quad) {
        run->quad->reusable = false;
    }
    for (int32_t row = row_start; row <= row_end; row += n) {
        for (int32_t i = (xmin & -n) * n; i < ((xmax & -n) + n) * n; i++) {
            int32_t x = n == 1 ? i : (i >> 2) * 2 + (i & 1);
            int32_t y = n == 1 ? row : row + ((i >> 1) & 1);

            if (x < xmin || x > xmax || y < ymin || y > ymax) {
                continue;
            }
            if (run->r->samples_tested >= run->limits->max_samples) {
                return fail(run, ADRENO_RASTER_RESOURCE_LIMIT);
            }
            run->r->samples_tested++;
            bool outside = false;
            for (unsigned k = 0; k < 3; k++) {
                /* Khronos single-sample rule: center of each integer pixel. */
                int64_t e = edge(&v[k], &v[(k + 1) % 3], (int64_t)x * 256 + 128,
                                 (int64_t)y * 256 + 128);
                if (area < 0) {
                    e = -e;
                }
                outside |= e < 0 || (e == 0 && !inclusive[k]);
            }
            if (outside) {
                continue;
            }
            bool is_front = ((area < 0) == ((c->su_cntl & 4u) != 0));
            if (!fragment(run, x, y, v, area, is_front)) {
                return false;
            }
        }
    }
    return true;
}

typedef struct Band {
    AdrenoRasterResult result;
    BandMemory memory;
    bool ok;
} Band;

typedef struct BandWork {
    const RasterRun *base;
    const Vertex *v;
    int64_t area;
    const bool *inclusive;
    int32_t xmin, ymin, xmax, ymax, n, first;
    Band *bands;
} BandWork;

static void triangle_band_fn(void *ctx, unsigned index)
{
    BandWork *w = ctx;
    Band *b = &w->bands[index];
    int32_t first = w->first + index * BAND_ROWS;
    int32_t last = first + BAND_ROWS - w->n;
    RasterRun local = *w->base;
    Quad quad = { 0 };

    local.r = &b->result;
    local.band = &b->memory;
    local.quad = w->base->quad ? &quad : NULL;
    b->ok = triangle_rows(&local, w->v, w->area, w->inclusive,
                          w->xmin, w->ymin, w->xmax, w->ymax, first,
                          last < w->ymax ? last : w->ymax, w->n);
}

/* Key by backing RAM, not IOVA. Two virtual pages can alias each other or
 * the page tables. Writes alone can overlap because we commit dirty bytes
 * in order. A reader must see every preceding write through its own shadow. */
static BandPage **writer_slot(BandPage **writers, const uint8_t *host)
{
    unsigned mask = 2 * BAND_COUNT * BAND_PAGES - 1;
    unsigned slot = ((uintptr_t)host >> 12) & mask;
    while (writers[slot] && writers[slot]->host != host) {
        slot = (slot + 1) & mask;
    }
    return &writers[slot];
}

static bool bands_independent(Band *bands, unsigned count, BandPage **writers)
{
    for (unsigned i = 0; i < count; i++) {
        BandMemory *m = &bands[i].memory;
        if (!bands[i].ok) {
            return false;
        }
        for (unsigned j = 0; j < m->count; j++) {
            BandPage *p = &m->pages[j];
            if (!p->host) {
                return false;
            }
            BandPage **slot = writer_slot(writers, p->host);
            if (*slot && (p->read || (p->shadow && (*slot)->va != p->va))) {
                return false;
            }
            if (p->shadow) {
                *slot = p;
            }
        }
    }
    for (unsigned i = 0; i < count; i++) {
        BandMemory *m = &bands[i].memory;
        for (unsigned j = 0; j < m->count; j++) {
            BandPage *p = &m->pages[j];
            BandPage *writer = *writer_slot(writers, p->host);
            if (p->read && writer && writer != p) {
                return false;
            }
            for (unsigned k = 0; k < 4; k++) {
                if (p->tables[k] && *writer_slot(writers, p->tables[k])) {
                    return false;
                }
            }
        }
    }
    return true;
}

static void commit_bands(RasterRun *run, const Band *bands, unsigned count)
{
    for (unsigned i = 0; i < count; i++) {
        const AdrenoRasterResult *lr = &bands[i].result;
        const BandMemory *m = &bands[i].memory;
        for (unsigned j = 0; j < m->count; j++) {
            if (m->pages[j].shadow) {
                band_commit(&m->pages[j]);
            }
        }
        if (lr->fragments_attempted) {
            run->r->fault_x = lr->fault_x;
            run->r->fault_y = lr->fault_y;
            if (lr->instructions) {
                run->r->stage = lr->stage;
            }
        }
        run->r->samples_tested += lr->samples_tested;
        run->r->fragments_attempted += lr->fragments_attempted;
        run->r->fragments_completed += lr->fragments_completed;
        run->r->instructions += lr->instructions;
        run->budget -= lr->instructions;
        run->r->color_bytes_written += lr->color_bytes_written;
        run->r->shader_bytes_read += lr->shader_bytes_read;
        run->r->shader_bytes_written += lr->shader_bytes_written;
        run->r->fragments_depth_failed += lr->fragments_depth_failed;
        run->r->fragments_stencil_failed += lr->fragments_stencil_failed;
        run->r->depth_bytes_written += lr->depth_bytes_written;
        run->r->stencil_bytes_written += lr->stencil_bytes_written;
        run->r->texture_samples += lr->texture_samples;
        run->r->texture_bytes_read += lr->texture_bytes_read;
        run->r->ubwc_blocks_written += lr->ubwc_blocks_written;
        run->r->ubwc_blocks_read += lr->ubwc_blocks_read;
        run->r->ubwc_fast_clears += lr->ubwc_fast_clears;
        run->r->fragments_killed += lr->fragments_killed;
        run->r->bindless_samples += lr->bindless_samples;
        run->r->depth_exports += lr->depth_exports;
    }
}

static bool triangle_bands(RasterRun *run, const Vertex v[3], int64_t area,
                           const bool inclusive[3], int32_t xmin, int32_t ymin,
                           int32_t xmax, int32_t ymax, int32_t n)
{
    const Shader *fs = &run->config.shader[ADRENO_RASTER_FRAGMENT];
    int32_t first = ymin & -n;
    int32_t width = xmax - xmin + 1, height = ymax - ymin + 1;
    uint64_t samples = (uint64_t)width * height;
    BandWork work = { .base = run, .v = v, .area = area, .inclusive = inclusive,
                      .xmin = xmin, .ymin = ymin, .xmax = xmax, .ymax = ymax,
                      .n = n, .first = ymin & ~(int32_t)(BAND_ROWS - 1) };

    /* A sample admits at most one fragment. With no loop the full program
     * bounds its charged instructions, including any reused helper prefix. */
    if (!run->ops->parallel_for || !run->ops->probe_ram ||
        height < 64 || width < 64 ||
        samples > run->limits->max_samples - run->r->samples_tested ||
        run->r->fragments_attempted >= run->limits->max_fragments ||
        samples > run->limits->max_fragments - run->r->fragments_attempted ||
        fs->bytes / 8 > run->budget / samples ||
        !shader_can_batch(fs->code, fs->bytes)) {
        goto serial;
    }
    while (work.first <= ymax) {
        unsigned count = (ymax - work.first) / BAND_ROWS + 1;
        if (count > BAND_COUNT) {
            count = BAND_COUNT;
        }
        if (count == 1) {
            break;
        }
        BandPage **writers = calloc(2 * BAND_COUNT * BAND_PAGES, sizeof(*writers));
        work.bands = calloc(count, sizeof(*work.bands));
        bool ok = false;
        if (work.bands && writers) {
            run->ops->parallel_for(run->opaque, count, triangle_band_fn, &work);
            ok = bands_independent(work.bands, count, writers);
            if (ok) {
                commit_bands(run, work.bands, count);
            }
            for (unsigned i = 0; i < count; i++) {
                BandMemory *m = &work.bands[i].memory;
                for (unsigned j = 0; j < m->count; j++) {
                    BandPage *p = &m->pages[j];
                    if (p->mapped && run->ops->release_ram) {
                        run->ops->release_ram(run->opaque, p->mapped, ok);
                    }
                    free(p->shadow);
                }
            }
        }
        free(writers);
        free(work.bands);
        if (!ok) {
            /* No counters, DMA, or fault state from this batch are visible.
             * Only the ordinary ordered execution can publish the fault. */
            break;
        }
        work.first += count * BAND_ROWS;
        first = work.first;
    }
serial:
    return triangle_rows(run, v, area, inclusive, xmin, ymin, xmax, ymax,
                         first, ymax, n);
}

static bool triangle(RasterRun *run, const Vertex v[3])
{
    RasterConfig *c = &run->config;
    int64_t area = edge(&v[0], &v[1], v[2].x, v[2].y);
    if (!area) {
        return true;
    }
    bool inclusive[3];
    for (unsigned i = 0; i < 3; i++) {
        const Vertex *a = &v[i], *b = &v[(i + 1) % 3];
        if (area < 0) {
            const Vertex *swap = a;
            a = b;
            b = swap;
        }
        /* Physical A650 single-sample coverage, lower-left window origin:
         * after CCW normalization, downward and rightward horizontal edges
         * own a sample exactly on the edge. The reverse edge excludes it.
         * This also makes winding reversal preserve coverage and gives
         * adjacent triangles exactly one owner for each shared-edge sample.
         * See fixtures/adreno-a650-physical-edges.json for captured masks. */
        inclusive[i] = b->y < a->y || (b->y == a->y && b->x > a->x);
    }
    int32_t xmin = v[0].x, xmax = xmin, ymin = v[0].y, ymax = ymin;
    for (unsigned i = 1; i < 3; i++) {
        if (v[i].x < xmin) { xmin = v[i].x; }
        if (v[i].x > xmax) { xmax = v[i].x; }
        if (v[i].y < ymin) { ymin = v[i].y; }
        if (v[i].y > ymax) { ymax = v[i].y; }
    }
    xmin = (int32_t)floor((double)xmin / 256);
    ymin = (int32_t)floor((double)ymin / 256);
    xmax = (int32_t)ceil((double)xmax / 256) - 1;
    ymax = (int32_t)ceil((double)ymax / 256) - 1;
    if (xmin < c->xmin) { xmin = c->xmin; }
    if (ymin < c->ymin) { ymin = c->ymin; }
    if (xmax > c->xmax) { xmax = c->xmax; }
    if (ymax > c->ymax) { ymax = c->ymax; }
    /*
     * By rows, or by quads where shaders have derivatives, so that the four
     * pixels of a quad can share their work.
     */
    int32_t n = run->quad ? 2 : 1;
    if (run->quad) {
        run->quad->reusable = false;
    }
    return triangle_bands(run, v, area, inclusive, xmin, ymin, xmax, ymax, n);
}

static bool clipped_triangle(RasterRun *run, const Vertex original[3])
{
    typedef struct ClipPoint { double x, y, z; } ClipPoint;
    ClipPoint polygon[2][12];
    unsigned count = 3, current = 0;
    bool outside = false;

    if (run->config.su_cntl & 3u) {
        int64_t area = edge(&original[0], &original[1],
                            original[2].x, original[2].y);
        if (area) {
            bool is_cw = area < 0;
            bool front_cw = (run->config.su_cntl & 4u) != 0;
            bool is_front = (is_cw == front_cw);
            if ((is_front && (run->config.su_cntl & 1u)) ||
                (!is_front && (run->config.su_cntl & 2u))) {
                run->r->triangles_culled++;
                return true;
            }
        }
    }

    for (unsigned i = 0; i < 3; i++) {
        polygon[0][i] = (ClipPoint) { original[i].clip_x, original[i].clip_y,
                                      original[i].clip_z };
        outside |= fabs(original[i].clip_x) > 1 || fabs(original[i].clip_y) > 1;
    }
    /*
     * Inside the guardband nothing is clipped in x and y: the viewport scissor
     * bounds the triangle. The band is the range that window_vertex() accepts
     * (freedreno_guardband.h).
     */
    if (!outside || (run->config.caps & ADRENO_RASTER_CAP_DRIVER_STATE)) {
        return triangle(run, original);
    }
    if (run->config.varying_count) {
        /* Intersections need new homogeneous varying values. Do not use the
         * position-only clipping path and silently discard linked outputs. */
        return fail(run, ADRENO_RASTER_UNSUPPORTED_GEOMETRY);
    }
    /*
     * Sutherland-Hodgman clipping against x/y = +/-w, with the validated
     * positive-W position-only subset after division. No guardband or subpixel rounding is guessed: every final
     * intersection must lie exactly on the supported framebuffer grid.
     * A clipped triangle needs at most seven vertices; leave explicit room
     * for coincident boundary vertices rather than silently overflowing.
     */
    for (unsigned plane = 0; plane < 4 && count; plane++) {
        ClipPoint *in = polygon[current], *out = polygon[current ^ 1];
        unsigned next_count = 0;
        bool axis_y = plane >= 2;
        double sign = (plane & 1) ? -1 : 1;
        ClipPoint a = in[count - 1];
        double da = 1 + sign * (axis_y ? a.y : a.x);
        for (unsigned i = 0; i < count; i++) {
            ClipPoint b = in[i];
            double db = 1 + sign * (axis_y ? b.y : b.x);
            if ((da >= 0) != (db >= 0)) {
                double t = da / (da - db);
                if (next_count >= 12) {
                    return fail(run, ADRENO_RASTER_RESOURCE_LIMIT);
                }
                ClipPoint p = { a.x + t * (b.x - a.x), a.y + t * (b.y - a.y),
                                a.z + t * (b.z - a.z) };
                /* The clipped axis is the exact plane, not a rounded result. */
                if (axis_y) { p.y = -sign; } else { p.x = -sign; }
                out[next_count++] = p;
            }
            if (db >= 0) {
                if (next_count >= 12) {
                    return fail(run, ADRENO_RASTER_RESOURCE_LIMIT);
                }
                out[next_count++] = b;
            }
            a = b;
            da = db;
        }
        count = next_count;
        current ^= 1;
    }
    Vertex vertices[12];
    for (unsigned i = 0; i < count; i++) {
        if (!window_vertex(run, polygon[current][i].x, polygon[current][i].y,
                             &vertices[i])) {
            return false;
        }
        vertices[i].clip_z = polygon[current][i].z;
    }
    for (unsigned i = 1; i + 1 < count; i++) {
        Vertex fan[3] = { vertices[0], vertices[i], vertices[i + 1] };
        if (!triangle(run, fan)) {
            return false;
        }
    }
    return true;
}

static bool fetch_indices(RasterRun *run, uint32_t *indices, bool *restarts)
{
    const RasterConfig *c = &run->config;
    run->r->stage = ADRENO_RASTER_VERTEX;
    for (uint32_t i = 0; i < c->count; i++) {
        uint8_t raw[4] = { 0 };
        uint64_t va = c->index_base +
                      (uint64_t)(c->first_index + i) * c->index_bytes;
        if (!data_read(run, va, raw, c->index_bytes)) {
            run->r->fault_vertex = i;
            run->r->fault_address = va;
            return fail(run, ADRENO_RASTER_VERTEX_FETCH_FAULT);
        }
        uint32_t idx = raw[0];
        if (c->index_bytes >= 2) {
            idx |= (uint32_t)raw[1] << 8;
        }
        if (c->index_bytes == 4) {
            idx |= ((uint32_t)raw[2] << 16) | ((uint32_t)raw[3] << 24);
        }
        indices[i] = idx;
        restarts[i] = c->primitive_restart && (idx == c->restart_index);
        run->r->indices_fetched++;
    }
    return true;
}

/* FIRST and LAST are the places of the provoking vertex of the two orders. */
static bool emit_triangle(RasterRun *run, const Vertex v[3], unsigned first,
                          unsigned last)
{
    const RasterConfig *c = &run->config;
    Vertex flat[3];

    if (!c->flat) {
        return clipped_triangle(run, v);
    }
    memcpy(flat, v, sizeof(flat));
    for (unsigned k = 0; k < c->varying_count; k++) {
        for (unsigned i = 0; c->varying_flat[k] && i < 3; i++) {
            flat[i].varying[k] = v[c->provoking_last ? last : first].varying[k];
        }
    }
    return clipped_triangle(run, flat);
}

static bool emit_primitive_run(RasterRun *run, const Vertex *v, uint32_t len)
{
    const RasterConfig *c = &run->config;
    if (len < 3) {
        return true;
    }
    if (c->prim_type == 4) { /* DI_PT_TRILIST */
        for (uint32_t i = 0; i + 2 < len; i += 3) {
            if (!emit_triangle(run, v + i, 0, 2)) {
                return false;
            }
            run->r->triangles_completed++;
        }
        return true;
    }
    if (c->prim_type == 5) { /* DI_PT_TRIFAN */
        for (uint32_t i = 2; i < len; i++) {
            Vertex tri[3];
            if (c->d3d_vertex_ordering) {
                /* D3D fans use the opposite winding from OpenGL fans. */
                tri[0] = v[i];
                tri[1] = v[i - 1];
                tri[2] = v[0];
            } else {
                tri[0] = v[0];
                tri[1] = v[i - 1];
                tri[2] = v[i];
            }
            if (!clipped_triangle(run, tri)) {
                return false;
            }
            run->r->triangles_completed++;
        }
        return true;
    }
    /* DI_PT_TRISTRIP */
    for (uint32_t i = 2; i < len; i++) {
        Vertex tri[3];
        if ((i - 2) & 1u) {
            if (c->d3d_vertex_ordering) {
                tri[0] = v[i - 2];
                tri[1] = v[i];
                tri[2] = v[i - 1];
            } else {
                tri[0] = v[i - 1];
                tri[1] = v[i - 2];
                tri[2] = v[i];
            }
        } else {
            tri[0] = v[i - 2];
            tri[1] = v[i - 1];
            tri[2] = v[i];
        }
        /* v[i - 2] and v[i]; only the odd triangles have another order. */
        bool odd = (i - 2) & 1u;
        if (!emit_triangle(run, tri, odd && !c->d3d_vertex_ordering ? 1 : 0,
                           odd && c->d3d_vertex_ordering ? 1 : 2)) {
            return false;
        }
        run->r->triangles_completed++;
    }
    return true;
}

AdrenoRasterStatus adreno_raster_draw_caps(const AdrenoSPOps *ops, void *opaque,
                                            const AdrenoRasterLimits *limits,
                                            uint32_t caps,
                                            AdrenoRasterResult *r)
{
    if (!r) {
        return ADRENO_RASTER_BAD_ARGUMENT;
    }
    memset(r, 0, sizeof(*r));
    if (!ops || !ops->read_reg || !ops->read_gpu || !ops->write_gpu || !limits ||
        !limits->max_shader_bytes || !limits->max_vertices ||
        !limits->max_samples || !limits->max_fragments || !limits->instruction_budget) {
        return r->status = ADRENO_RASTER_BAD_ARGUMENT;
    }
    RasterRun run = { .ops = ops, .opaque = opaque, .limits = limits, .r = r,
                      .budget = limits->instruction_budget };
    Quad quad = { .ready = false };
    if (caps & ADRENO_RASTER_CAP_DRIVER_STATE) {
        run.quad = &quad;
    }
    run.config.caps = caps;
    if (!configure(&run)) {
        return r->status;
    }
    Vertex *vertices = calloc(run.config.count, sizeof(*vertices));
    uint32_t *indices = run.config.indexed ?
                        calloc(run.config.count, sizeof(*indices)) : NULL;
    bool *restarts = run.config.indexed ?
                     calloc(run.config.count, sizeof(*restarts)) : NULL;
    if (!vertices || (run.config.indexed && (!indices || !restarts))) {
        r->status = ADRENO_RASTER_RESOURCE_LIMIT;
        goto out;
    }
    for (unsigned i = 0; i < 2; i++) {
        Shader *shader = &run.config.shader[i];
        shader->code = malloc(shader->bytes);
        if (!shader->code) {
            r->status = ADRENO_RASTER_RESOURCE_LIMIT;
            goto out;
        }
        r->stage = i;
        if (!ops->read_gpu(opaque, shader->va, shader->code, shader->bytes,
                           ADRENO_SP_SHADER_FETCH, &r->shader_permissions_checked[i]) ||
            !(r->shader_permissions_checked[i] & ADRENO_SP_CHECKED_READ)) {
            r->fault_address = shader->va;
            r->status = ADRENO_RASTER_SHADER_FETCH_FAULT;
            goto out;
        }
    }
    if (run.config.indexed && !fetch_indices(&run, indices, restarts)) {
        goto out;
    }
    if (!shader_preamble(&run, ADRENO_RASTER_VERTEX) ||
        !shader_preamble(&run, ADRENO_RASTER_FRAGMENT)) {
        goto out;
    }
    for (uint32_t inst = 0; inst < run.config.instances; inst++) {
        for (uint32_t i = 0; i < run.config.count; i++) {
            if (restarts && restarts[i]) {
                continue;
            }
            uint32_t vidx = indices ? indices[i] : i;
            if (!vertex(&run, vidx, inst, &vertices[i])) {
                goto out;
            }
        }
        uint32_t seg_start = 0;
        for (uint32_t i = 0; i <= run.config.count; i++) {
            if (i == run.config.count || (restarts && restarts[i])) {
                if (!emit_primitive_run(&run, vertices + seg_start,
                                        i - seg_start)) {
                    goto out;
                }
                seg_start = i + 1;
            }
        }
        r->instances_completed++;
    }
    r->status = ADRENO_RASTER_COMPLETE;
out:
    for (unsigned i = 0; i < 2; i++) {
        free(run.config.shader[i].code);
        free(run.config.shader[i].preamble_constants);
        free(run.config.shader[i].preamble_valid);
    }
    free(restarts);
    free(indices);
    free(vertices);
    return r->status;
}

AdrenoRasterStatus adreno_raster_draw(const AdrenoSPOps *ops, void *opaque,
                                       const AdrenoRasterLimits *limits,
                                       AdrenoRasterResult *r)
{
    return adreno_raster_draw_caps(ops, opaque, limits, 0, r);
}

const char *adreno_raster_status_name(AdrenoRasterStatus status)
{
    static const char *const names[] = {
        "complete", "bad-argument", "register-fault", "unsupported-state",
        "resource-limit", "shader-fetch-fault", "vertex-fetch-fault", "ir3-fault",
        "unsupported-geometry", "color-conversion-fault", "memory-fault",
    };
    return (unsigned)status < sizeof(names) / sizeof(names[0]) ? names[status] :
           "invalid-status";
}
