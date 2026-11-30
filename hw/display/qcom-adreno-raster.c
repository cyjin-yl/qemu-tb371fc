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
    { 0x8005, UINT32_MAX, 0 },           /* No FS coordinates/barycentrics. */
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
    { 0x8809, UINT32_MAX, 0 }, { 0x880a, UINT32_MAX, 0 },
    { 0x880b, UINT32_MAX, 0 }, { 0x880c, UINT32_MAX, 1 },
    { 0x880d, UINT32_MAX, 15 },          /* Exactly MRT0 RGBA. */
    { 0x880e, UINT32_MAX, 0 }, { 0x880f, UINT32_MAX, 0 }, /* No dither/sRGB. */
    { 0x8810, UINT32_MAX, 0 },
    { 0x8820, ~UINT32_C(0x78), 0x780 }, /* All components, blend/ROP disabled. */
    { 0x8822, UINT32_MAX, 0x30 },        /* RGBA8_UNORM, LINEAR, WZYX swap. */
    { 0x8864, 0x100, 0 },              /* No alpha test. */
    { 0x8865, 0xffff, 0 },              /* No blend/dual color/alpha coverage. */
    { 0x8871, ~UINT32_C(0x1c), 0 },     /* Depth test/write/read/clamp/bounds off. */
    { 0x8880, 7, 0 },                  /* Stencil disabled, front and back. */
    { 0x8890, UINT32_MAX, 0 },          /* Sysmem window offset. */
    { 0x8898, UINT32_MAX, 0 },
    { 0x9101, 0xff0000ff, 0 }, { 0x9311, 0xff0000ff, 0 },
    { 0x9104, UINT32_MAX, 0xffff }, { 0x9314, UINT32_MAX, 0xffff },
    { 0x9108, UINT32_MAX, 3 },          /* Filled triangles. */
    { 0x9304, UINT32_MAX, 0xff00ff00 }, /* No non-position varyings/prim/view ID. */
    { 0x9305, UINT32_MAX, 0 }, { 0x9306, UINT32_MAX, 1 }, /* No streamout. */
    { 0x9980, UINT32_MAX, 0 }, { 0x9981, UINT32_MAX, 3 },
    { 0x9b00, ~UINT32_C(6), 0 },        /* No restart; order flags irrelevant here. */
    { 0xa006, UINT32_MAX, 0 }, { 0xa007, UINT32_MAX, 0 },
    { 0xa008, UINT32_MAX, 0 },          /* No multiview/instanced fetch. */
    { 0xa801, UINT32_MAX, 0 },
    { 0xa802, UINT32_MAX, 1 },          /* One VS output vector. */
    { 0xa81b, UINT32_MAX, 0 },
    { 0xa823, UINT32_MAX, 0x100 },      /* VS enabled, no resource descriptors. */
    { 0xa83b, UINT32_MAX, 0 }, { 0xa863, UINT32_MAX, 0 }, { 0xa894, UINT32_MAX, 0 },
    { 0xa981, UINT32_MAX, 0 }, { 0xa982, UINT32_MAX, 0 },
    { 0xa989, ~UINT32_C(0x100), 0 },    /* No SP blend/dual color/coverage. */
    { 0xa98a, UINT32_MAX, 0 }, { 0xa98b, UINT32_MAX, 15 },
    { 0xa98c, UINT32_MAX, 0xfcfcfc00 }, /* No depth/samplemask/stencil outputs. */
    { 0xa98d, UINT32_MAX, 1 }, { 0xa996, UINT32_MAX, 0x30 },
    { 0xab04, UINT32_MAX, 0x100 },
    { 0xb300, UINT32_MAX, 0 }, { 0xb301, UINT32_MAX, 4 },
    { 0xb307, UINT32_MAX, 0 }, { 0xb4d1, UINT32_MAX, 0 },
    { 0xb800, ~UINT32_C(0xff), 0x100 }, /* Enabled, bounded constant allocation. */
    { 0xb801, UINT32_MAX, 0 }, { 0xb802, UINT32_MAX, 0 }, { 0xb803, UINT32_MAX, 0 },
    { 0xb983, UINT32_MAX, 0xfcfcfcfc }, { 0xb984, UINT32_MAX, 0xfcfcfcfc },
    { 0xb985, UINT32_MAX, 0xfcfcfcfc }, { 0xb986, UINT32_MAX, 0xfcfc },
    { 0xbb10, ~UINT32_C(0xff), 0x100 },
};

static const uint32_t variable_regs[] = {
    0x8010, 0x8011, 0x8012, 0x8013, 0x8014, 0x8015,
    0x80b0, 0x80b1, 0x80d0, 0x80d1, 0x80f0, 0x80f1,
    0x8823, 0x8824, 0x8825, 0x8826, 0x9301, 0x9b01,
    0x9e0b, 0x9e0c, 0x9e0d, 0x9e1c,
    0xa000, 0xa001, 0xa009, 0xa00e, 0xa00f, 0xa010, 0xa011, 0xa012, 0xa013,
    0xa090, 0xa091, 0xa0d0, 0xa800, 0xa803, 0xa813, 0xa81c, 0xa81d, 0xa824,
    0xa980, 0xa983, 0xa984, 0xa98e, 0xab05, 0xb980,
};

bool adreno_raster_register_known(uint32_t reg)
{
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

typedef struct RasterConfig {
    Shader shader[2];
    uint64_t vertex_base, color_base, array_pitch;
    uint32_t vertex_size, vertex_stride, vertex_offset, index_offset, instance_offset;
    uint32_t pitch, count, clip_control, add_offset;
    unsigned input_reg, position_reg, color_reg, vertexid_reg, instanceid_reg;
    int32_t xmin, ymin, xmax, ymax;
    float viewport[6];
    bool vertex_fetch;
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
    double clip_x, clip_y;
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
#define READ(reg, dst) do { if (!read_reg(run, reg, &(dst))) { return false; } } while (0)
    READ(0x9e0b, init);
    /* Bit 14 is ORed by SQE; high byte is its draw tag, not a primitive flag. */
    if ((init & ~UINT32_C(0xff004300)) != 0x84 || ((init >> 8) & 3) > 1) {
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
    if (instances != 1 || !c->count || c->count % 3) {
        return state_fault(run, instances != 1 ? 0x9e0c : 0x9e0d,
                            instances != 1 ? instances : c->count);
    }
    run->r->vertex_count = c->count;
    if (c->count > run->limits->max_vertices) {
        return fail(run, ADRENO_RASTER_RESOURCE_LIMIT);
    }
    for (size_t i = 0; i < sizeof(rules) / sizeof(rules[0]); i++) {
        const RegisterRule *rule = &rules[i];
        READ(rule->reg, value);
        if ((value & rule->mask) != rule->value) {
            return state_fault(run, rule->reg, value);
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
    if (value != 0 && value != 0x101) {
        return state_fault(run, 0xa000, value);
    }
    c->vertex_fetch = value != 0;
    if (c->vertex_fetch) {
        READ(0xa091, value);
        if (value != 1) {
            return state_fault(run, 0xa091, value);
        }
        READ(0xa090, value);
        /* FLOAT4, no swap, no instance divisor; UNK30 follows the emitter. */
        if ((value & ~UINT32_C(0x1ffe0)) != 0xc8200000) {
            return state_fault(run, 0xa090, value);
        }
        c->vertex_offset = (value >> 5) & 0xfff;
        READ(0xa0d0, value);
        c->input_reg = (value >> 4) & 255;
        if ((value & ~UINT32_C(0xff0)) != 15 ||
            c->input_reg + 4 > ADRENO_IR3_GPRS) {
            return state_fault(run, 0xa0d0, value);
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
            (c->vertex_fetch && reg >= c->input_reg && reg < c->input_reg + 4) ||
            (i && reg == system_regs[0]))) {
            return state_fault(run, 0xa001, ids);
        }
    }
    READ(0xa009, c->add_offset);
    READ(0xa00e, c->index_offset);
    READ(0xa00f, c->instance_offset);
    if (c->add_offset & ~3U || c->index_offset > UINT32_MAX - (c->count - 1)) {
        return state_fault(run, 0xa009, c->add_offset);
    }
    if (c->vertex_fetch) {
        if (!read_va(run, 0xa010, &c->vertex_base)) {
            return false;
        }
        READ(0xa012, c->vertex_size);
        READ(0xa013, c->vertex_stride);
        if (c->vertex_stride > 4095) {
            return state_fault(run, 0xa013, c->vertex_stride);
        }
    }
    READ(0xa803, output);
    READ(0xa813, map);
    READ(0x9301, pack);
    c->position_reg = output & 255;
    if ((output & ~255U) != 0xf00 || c->position_reg + 4 > ADRENO_IR3_GPRS ||
        map > 251 || ((pack >> 8) & 255) != map ||
        (pack & 255) != map + 4 || (pack >> 16) != 255) {
        return state_fault(run, 0x9301, pack);
    }
    READ(0x9b01, value);
    if (value != (pack & 255)) {
        return state_fault(run, 0x9b01, value);
    }
    READ(0xa98e, c->color_reg);
    if (c->color_reg > ADRENO_IR3_GPRS - 4) { /* Half outputs deferred. */
        return state_fault(run, 0xa98e, c->color_reg);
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
    if (!read_va(run, 0x8825, &c->color_base)) {
        return false;
    }
    READ(0x8823, value);
    if (!value || value >> 16) {
        return state_fault(run, 0x8823, value);
    }
    c->pitch = value << 6;
    READ(0x8824, value);
    if (!value || value >> 29) {
        return state_fault(run, 0x8824, value);
    }
    c->array_pitch = (uint64_t)value << 6;
    if (c->array_pitch < c->pitch || c->array_pitch - 1 > UINT64_MAX - c->color_base) {
        return state_fault(run, 0x8824, value);
    }
    run->r->color_va = c->color_base;
    run->r->color_pitch = c->pitch;
    run->r->color_array_pitch = c->array_pitch;
    c->xmin = c->ymin = 0;
    c->xmax = c->pitch / 4 - 1;
    c->ymax = c->array_pitch / c->pitch > 16384 ? 16383 :
              c->array_pitch / c->pitch - 1;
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

static bool vertex(RasterRun *run, uint32_t index, Vertex *out)
{
    RasterConfig *c = &run->config;
    AdrenoIR3State s;
    uint8_t input[16];
    run->r->stage = ADRENO_RASTER_VERTEX;
    run->r->fault_vertex = index;
    if (!shader_init(run, &s, ADRENO_RASTER_VERTEX)) {
        return false;
    }
    if (c->vertex_fetch) {
        uint64_t offset = (uint64_t)(index + c->index_offset) * c->vertex_stride +
                           c->vertex_offset;
        if (offset > c->vertex_size || sizeof(input) > c->vertex_size - offset ||
            offset > UINT64_MAX - c->vertex_base ||
            sizeof(input) - 1 > UINT64_MAX - (c->vertex_base + offset)) {
            run->r->fault_address = c->vertex_base;
            return fail(run, ADRENO_RASTER_VERTEX_FETCH_FAULT);
        }
        uint64_t va = c->vertex_base + offset;
        if (!data_read(run, va, input, sizeof(input))) {
            run->r->fault_address = va;
            return fail(run, ADRENO_RASTER_VERTEX_FETCH_FAULT);
        }
        for (unsigned i = 0; i < 4; i++) {
            if (!adreno_ir3_reg_write(&s, c->input_reg + i, false,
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
                c->add_offset & 2 ? c->instance_offset : 0)) {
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
    if (p[3] != 1.0 || p[2] > 1.0 ||
        p[2] < (c->clip_control & 0x40 ? 0.0 : -1.0)) {
        return fail(run, ADRENO_RASTER_UNSUPPORTED_GEOMETRY);
    }
    if (!window_vertex(run, p[0], p[1], out)) {
        return false;
    }
    run->r->vertices_completed++;
    return true;
}

static bool fragment(RasterRun *run, uint32_t x, uint32_t y)
{
    RasterConfig *c = &run->config;
    AdrenoIR3State s;
    uint8_t pixel[4];
    run->r->fault_x = x;
    run->r->fault_y = y;
    if (run->r->fragments_completed >= run->limits->max_fragments) {
        return fail(run, ADRENO_RASTER_RESOURCE_LIMIT);
    }
    if (!shader_init(run, &s, ADRENO_RASTER_FRAGMENT)) {
        return false;
    }
    if (!shader_run(run, &s, ADRENO_RASTER_FRAGMENT)) {
        return false;
    }
    for (unsigned i = 0; i < 4; i++) {
        uint32_t bits;
        if (!adreno_ir3_reg_read(&s, c->color_reg + i, false, &bits)) {
            return register_fault(run);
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
            /*
             * Measured A650 F32 -> RGBA8 mapping: the normalized step is
             * 0x010101 / 2^24 (three copies of an 8-bit code), with half
             * steps selecting the higher code.  This is an observable
             * conversion model, not a claim about the silicon arithmetic.
             *
             * The physical ES3 highp/MRT capture checks all 255 transition
             * neighborhoods and preserves the same F32 bits at float and
             * integer outputs.  Its FS contains only F32 vector moves.
             * See tb371fc/docs/adreno-a650-unorm8.md.  Using 1/255 instead
             * selects the wrong code for captured adjacent-F32 inputs.
             */
            double scaled = value / 0x1.0101p-8;
            pixel[i] = (uint8_t)floor(scaled + 0.5);
        }
    }
    uint64_t offset = (uint64_t)y * c->pitch + (uint64_t)x * 4;
    run->r->stage = ADRENO_RASTER_COLOR_WRITE;
    if (offset > c->array_pitch || sizeof(pixel) > c->array_pitch - offset) {
        run->r->fault_address = c->color_base;
        return fail(run, ADRENO_RASTER_MEMORY_FAULT);
    }
    uint64_t va = c->color_base + offset;
    size_t completed = 0;
    bool ok = data_write(run, va, pixel, sizeof(pixel), &completed);
    if (completed > sizeof(pixel)) {
        return fail(run, ADRENO_RASTER_MEMORY_FAULT);
    }
    run->r->color_bytes_written += completed;
    if (!ok || completed != sizeof(pixel)) {
        run->r->fault_address = completed < sizeof(pixel) ? va + completed : va;
        run->r->fault_write = true;
        run->r->fault_bytes_completed = completed;
        return fail(run, ADRENO_RASTER_MEMORY_FAULT);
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
            if (!fragment(run, x, y)) {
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

    for (unsigned i = 0; i < 3; i++) {
        polygon[0][i] = (ClipPoint) { original[i].clip_x, original[i].clip_y };
        outside |= fabs(original[i].clip_x) > 1 || fabs(original[i].clip_y) > 1;
    }
    if (!outside) {
        return triangle(run, original);
    }
    /*
     * Sutherland-Hodgman clipping against x/y = +/-w, with the validated
     * w=1 subset. No guardband or subpixel rounding is guessed: every final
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

AdrenoRasterStatus adreno_raster_draw(const AdrenoSPOps *ops, void *opaque,
                                       const AdrenoRasterLimits *limits,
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
    if (!configure(&run)) {
        return r->status;
    }
    Vertex *vertices = calloc(run.config.count, sizeof(*vertices));
    if (!vertices) {
        return r->status = ADRENO_RASTER_RESOURCE_LIMIT;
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
    for (uint32_t i = 0; i < run.config.count; i++) {
        if (!vertex(&run, i, &vertices[i])) {
            goto out;
        }
    }
    for (uint32_t i = 0; i < run.config.count; i += 3) {
        if (!clipped_triangle(&run, vertices + i)) {
            goto out;
        }
        r->triangles_completed++;
    }
    r->status = ADRENO_RASTER_COMPLETE;
out:
    for (unsigned i = 0; i < 2; i++) {
        free(run.config.shader[i].code);
    }
    free(vertices);
    return r->status;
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
