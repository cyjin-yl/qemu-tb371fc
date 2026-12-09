/* SPDX-License-Identifier: MIT */
/*
 * Bounded A650 native triangle execution. Register and format contracts:
 * Mesa 25.1.9 a6xx.xml, adreno_pm4.xml, fd6_context.cc, fd6_program.cc,
 * fd6_emit.cc, fd6_gmem.cc and fdl/fd6_format_table.c. Ordinary draw argument
 * transfer is also present in the captured original A650 SQE CP_DRAW handler.
 * No host graphics API, replacement renderer or precomputed primitive is used.
 */
#include "hw/display/qcom-adreno-raster.h"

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
    return false;
}

typedef struct Shader {
    uint64_t va;
    size_t bytes;
    uint8_t *code;
    const uint32_t *constants;
    const uint8_t *constant_valid;
    size_t constant_dwords;
    unsigned full_vec4, half_vec4;
    bool merged;
} Shader;

#define RASTER_VARYINGS 128

typedef struct VertexFetch {
    uint64_t base;
    uint32_t size, stride;
} VertexFetch;

typedef struct VertexAttribute {
    unsigned fetch, components, reg, offset;
    bool instanced;
    uint32_t step_rate;
} VertexAttribute;

typedef struct ColorTarget {
    uint64_t base, array_pitch;
    uint32_t pitch;
    unsigned reg, pixel_bytes, format;
    bool enabled;
} ColorTarget;

typedef struct RasterConfig {
    uint32_t caps;
    Shader shader[2];
    ColorTarget color[8];
    uint32_t color_count;
    uint32_t index_offset, instance_offset;
    unsigned fetch_count, attribute_count, varying_count, bary_reg;
    VertexFetch fetch[32];
    VertexAttribute attribute[32];
    unsigned varying_source[RASTER_VARYINGS];
    uint8_t varying_valid[RASTER_VARYINGS];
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
} RasterRun;

typedef struct Vertex {
    /* Exact signed 24.8 framebuffer coordinates; no guessed rounding rule. */
    int32_t x, y;
    double clip_x, clip_y, clip_w;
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

static bool configure(RasterRun *run)
{
    RasterConfig *c = &run->config;
    uint32_t value, init, instances, ids, output, map, pack;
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
    for (size_t i = 0; i < sizeof(rules) / sizeof(rules[0]); i++) {
        const RegisterRule *rule = &rules[i];
        uint32_t mask = rule->mask;
        READ(rule->reg, value);
        if (rule->reg == 0x8090 && (c->caps & ADRENO_RASTER_CAP_FACE_CULL)) {
            mask = ~UINT32_C(0x27ff);
            c->su_cntl = value & 7u;
        } else if (rule->reg == 0x9b00 &&
                   (c->caps & ADRENO_RASTER_CAP_PRIMITIVES)) {
            mask = ~UINT32_C(7);
            c->primitive_restart = (value & 1u) != 0;
            c->d3d_vertex_ordering = (value & 4u) != 0;
        }
        if ((value & mask) != rule->value) {
            return state_fault(run, rule->reg, value);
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
    if (value & ~UINT32_C(0x1fffff)) {
        return state_fault(run, 0xa800, value);
    }
    c->shader[0].merged = value & 0x100000;
    c->shader[0].full_vec4 = (value >> 7) & 63;
    c->shader[0].half_vec4 = (value >> 1) & 63;
    READ(0xa980, value);
    if (value & ~UINT32_C(0x811fffff)) {
        return state_fault(run, 0xa980, value);
    }
    c->shader[1].merged = value & 0x80000000;
    c->shader[1].full_vec4 = (value >> 7) & 63;
    c->shader[1].half_vec4 = (value >> 1) & 63;
    READ(0xb980, ids);
    if (ids != ((value >> 20) & 1)) {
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
    if (stride < 4 || stride > RASTER_VARYINGS ||
        position_loc > stride - 4 || (pack >> 16) != 255) {
        return state_fault(run, 0x9301, pack);
    }
    READ(0x9b01, value);
    if (value != stride) {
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
    READ(0x8005, value);
    if (value != !!c->varying_count) {
        return state_fault(run, 0x8005, value);
    }
    READ(0x8809, value);
    if (value != (c->varying_count ? 0x401U : 0U)) {
        return state_fault(run, 0x8809, value);
    }
    READ(0xb984, value);
    c->bary_reg = value & 255;
    if (c->varying_count ? c->bary_reg > ADRENO_IR3_GPRS - 2 :
                          c->bary_reg != 252) {
        return state_fault(run, 0xb984, value);
    }
    /* The linked output slots, not input register order, address BARY.F.
     * Only enabled smooth varyings without point-coordinate replacement. */
    for (unsigned i = 0; i < c->varying_count; i++) {
        uint32_t disable, interp, replacement;
        READ(0x9212 + i / 32, disable);
        READ(0x9200 + i / 16, interp);
        READ(0x9208 + i / 16, replacement);
        if ((disable >> (i % 32)) & 1) {
            continue;
        }
        if (!mapped[i]) {
            return state_fault(run, 0x9212 + i / 32, disable);
        }
        if ((interp >> (i % 16 * 2)) & 3) {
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
        if ((value & ~UINT32_C(0x78)) != 0x780) {
            return state_fault(run, rb, value);
        }
        READ(rb + 2, value);
        /* Native linear RGBA8, RGBA32F and RGBA32UI, with WZYX swap.
         * Tiled, UBWC, other swizzles and converted integer formats are
         * rejected instead of aliasing a different storage layout. */
        if (value != 0x30 && value != 0x82 && value != 0x83) {
            return state_fault(run, rb + 2, value);
        }
        target->format = value;
        target->pixel_bytes = value == 0x30 ? 4 : 16;
        READ(0xa996 + i, value);
        uint32_t export_format = target->format |
                                 (target->format == 0x83 ? 0x200 : 0);
        if (value != export_format) {
            return state_fault(run, 0xa996 + i, value);
        }
        READ(0xa98e + i, target->reg);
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
        /* Reject overlapping GPU VA spans. Distinct VAs may still map to
         * the same physical storage through the DMA callback's translation;
         * this check cannot detect that aliasing or establish silicon write
         * ordering for it. Physical aliases are outside the validated subset. */
        for (unsigned j = 0; j < i; j++) {
            const ColorTarget *previous = &c->color[j];
            if (previous->enabled &&
                target->base <= previous->base + previous->array_pitch - 1 &&
                previous->base <= target->base + target->array_pitch - 1) {
                return state_fault(run, rb + 5, (uint32_t)target->base);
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

static bool data_read(void *opaque, uint64_t va, void *data, size_t bytes)
{
    RasterRun *run = opaque;
    uint32_t checked = 0;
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
    return run->ops->write_gpu(run->opaque, va, data, bytes,
                               ADRENO_SP_DATA_WRITE, &checked, completed) &&
           (checked & ADRENO_SP_CHECKED_WRITE);
}

static const AdrenoIR3GlobalOps global_ops = { data_read, data_write };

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
    s->constant_valid = shader->constant_valid;
    if (!adreno_ir3_configure_registers(s, shader->full_vec4, shader->half_vec4)) {
        return register_fault(run);
    }
    return true;
}

static bool shader_run(RasterRun *run, AdrenoIR3State *s, AdrenoRasterStage stage)
{
    Shader *shader = &run->config.shader[stage];
    run->r->stage = stage;
    if (!run->budget) {
        return fail(run, ADRENO_RASTER_RESOURCE_LIMIT);
    }
    s->global_ops = &global_ops;
    s->global_opaque = run;
    AdrenoIR3Status status = adreno_ir3_run(s, shader->code, shader->bytes, run->budget);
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

static bool window_vertex(RasterRun *run, double clip_x, double clip_y,
                           Vertex *out)
{
    RasterConfig *c = &run->config;
    double x = clip_x * c->viewport[1] + c->viewport[0];
    double y = clip_y * c->viewport[3] + c->viewport[2];
    /* tu_device.cc subPixelPrecisionBits=8; tu_pipeline.cc grid=1/256. */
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
        size_t bytes = attr->components * 4;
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
            if (!adreno_ir3_reg_write(&s, attr->reg + i, false,
                                      little_u32(input + i * 4))) {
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
    if (!shader_run(run, &s, ADRENO_RASTER_VERTEX)) {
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
    out->clip_w = p[3];
    for (unsigned i = 0; i < c->varying_count; i++) {
        if (c->varying_valid[i] &&
            !adreno_ir3_reg_read(&s, c->varying_source[i], false,
                                &out->varying[i])) {
            return register_fault(run);
        }
    }
    run->r->vertices_completed++;
    return true;
}

static int64_t edge(const Vertex *a, const Vertex *b, int64_t x, int64_t y);

static bool fragment(RasterRun *run, uint32_t x, uint32_t y,
                     const Vertex vertices[3], int64_t area)
{
    RasterConfig *c = &run->config;
    AdrenoIR3State s;
    uint8_t pixel[16];
    run->r->fault_x = x;
    run->r->fault_y = y;
    if (run->r->fragments_completed >= run->limits->max_fragments) {
        return fail(run, ADRENO_RASTER_RESOURCE_LIMIT);
    }
    if (!shader_init(run, &s, ADRENO_RASTER_FRAGMENT)) {
        return false;
    }
    AdrenoIR3Varying varying[RASTER_VARYINGS];
    if (c->varying_count) {
        double weight[3], norm = 0;
        for (unsigned i = 0; i < 3; i++) {
            /* Perspective correction belongs here, once. BARY.F then uses
             * the resulting normalized I/J and the actual linked VS values. */
            weight[i] = (double)edge(&vertices[(i + 1) % 3],
                                    &vertices[(i + 2) % 3],
                                    (int64_t)x * 256 + 128,
                                    (int64_t)y * 256 + 128) /
                        area / vertices[i].clip_w;
            norm += weight[i];
            for (unsigned k = 0; k < c->varying_count; k++) {
                if (c->varying_valid[k]) {
                    varying[k].vertex[i] = vertices[i].varying[k];
                }
            }
        }
        if (!isfinite(norm) || norm <= 0) {
            return fail(run, ADRENO_RASTER_UNSUPPORTED_GEOMETRY);
        }
        for (unsigned i = 0; i < 2; i++) {
            double normalized = weight[i + 1] / norm;
            if (!isfinite(normalized) || normalized < 0 || normalized > 1) {
                return fail(run, ADRENO_RASTER_UNSUPPORTED_GEOMETRY);
            }
            float f = normalized;
            uint32_t bits;
            memcpy(&bits, &f, sizeof(bits));
            if (!adreno_ir3_reg_write(&s, c->bary_reg + i, false, bits)) {
                return register_fault(run);
            }
        }
        if (!adreno_ir3_bind_varyings(&s, varying, c->varying_valid,
                                     c->varying_count)) {
            return register_fault(run);
        }
    }
    if (!shader_run(run, &s, ADRENO_RASTER_FRAGMENT)) {
        return false;
    }
    /* The FS runs once. Each MRT selects its own native export vector and
     * storage format; expected readback data never enters this path. */
    for (unsigned target_index = 0; target_index < c->color_count; target_index++) {
        const ColorTarget *target = &c->color[target_index];
        if (!target->enabled) {
            continue;
        }
        for (unsigned i = 0; i < 4; i++) {
            uint32_t bits;
            if (!adreno_ir3_reg_read(&s, target->reg + i, false, &bits)) {
                return register_fault(run);
            }
            if (target->format != 0x30) {
                /* RGBA32F exports the native binary32 bits. RGBA32UI exports
                 * the native uint32 bits, without a host float conversion. */
                for (unsigned b = 0; b < 4; b++) {
                    pixel[i * 4 + b] = bits >> (b * 8);
                }
                continue;
            }
            double value = bits_float(bits);
            if (!isfinite(value)) {
                return fail(run, ADRENO_RASTER_COLOR_CONVERSION_FAULT);
            }
            if (value <= 0) {
                pixel[i] = 0;
            } else if (value >= 1) {
                pixel[i] = 255;
            } else {
                /* Measured A650 F32 -> RGBA8 mapping; retain the physical
                 * 0x010101 / 2^24 transition rule from adreno-a650-unorm8.md.
                 * This describes observable conversion, not silicon ALU. */
                double scaled = value / 0x1.0101p-8;
                pixel[i] = (uint8_t)floor(scaled + 0.5);
            }
        }
        uint64_t row_offset = (uint64_t)x * target->pixel_bytes;
        uint64_t offset = (uint64_t)y * target->pitch + row_offset;
        run->r->stage = ADRENO_RASTER_COLOR_WRITE;
        if (row_offset >= target->pitch ||
            target->pixel_bytes > target->pitch - row_offset ||
            offset > target->array_pitch ||
            target->pixel_bytes > target->array_pitch - offset) {
            run->r->fault_address = target->base;
            run->r->fault_write = true;
            return fail(run, ADRENO_RASTER_MEMORY_FAULT);
        }
        uint64_t va = target->base + offset;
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
    for (int32_t y = ymin; y <= ymax; y++) {
        for (int32_t x = xmin; x <= xmax; x++) {
            if (run->r->samples_tested >= run->limits->max_samples) {
                return fail(run, ADRENO_RASTER_RESOURCE_LIMIT);
            }
            run->r->samples_tested++;
            bool outside = false;
            for (unsigned i = 0; i < 3; i++) {
                /* Khronos single-sample rule: center of each integer pixel. */
                int64_t e = edge(&v[i], &v[(i + 1) % 3], (int64_t)x * 256 + 128,
                                 (int64_t)y * 256 + 128);
                if (area < 0) {
                    e = -e;
                }
                outside |= e < 0 || (e == 0 && !inclusive[i]);
            }
            if (outside) {
                continue;
            }
            if (!fragment(run, x, y, v, area)) {
                return false;
            }
        }
    }
    return true;
}

static bool clipped_triangle(RasterRun *run, const Vertex original[3])
{
    typedef struct ClipPoint { double x, y; } ClipPoint;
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
        polygon[0][i] = (ClipPoint) { original[i].clip_x, original[i].clip_y };
        outside |= fabs(original[i].clip_x) > 1 || fabs(original[i].clip_y) > 1;
    }
    if (!outside) {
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
                ClipPoint p = { a.x + t * (b.x - a.x), a.y + t * (b.y - a.y) };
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

static bool emit_primitive_run(RasterRun *run, const Vertex *v, uint32_t len)
{
    const RasterConfig *c = &run->config;
    if (len < 3) {
        return true;
    }
    if (c->prim_type == 4) { /* DI_PT_TRILIST */
        for (uint32_t i = 0; i + 2 < len; i += 3) {
            if (!clipped_triangle(run, v + i)) {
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
        if (!clipped_triangle(run, tri)) {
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
