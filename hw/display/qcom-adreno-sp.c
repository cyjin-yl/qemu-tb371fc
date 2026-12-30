/* SPDX-License-Identifier: MIT */
/*
 * A6xx SP/HLSQ compute execution. Register contracts follow Mesa 25.1.9
 * freedreno/registers/adreno/a6xx.xml, fd6_compute.cc and ir3_shader.h.
 * The SQE's CP_EXEC_CS handler writes HLSQ_CS_KERNEL_GROUP_X/Y/Z before
 * HLSQ_DISPATCH_CMD and PC_DISPATCH_CMD; neither the shader nor its shape is
 * identified by a hash or by a firmware-specific path in this implementation.
 * Scalar ALU and bindless buffer-store contracts additionally follow Mesa
 * 85fda3b36405bcaea8bffc64aa4f2651dc90770d: ir3.c, ir3_a6xx.c,
 * ir3-cat6.xml, a6xx_descriptors.xml and fdl6_buffer_view_init().
 */
#include "hw/display/qcom-adreno-sp.h"
#include "hw/display/qcom-adreno-tex.h"

#include <stdlib.h>
#include <string.h>

#define INVALID_REG 252

typedef struct AdrenoSPGlobalMemory {
    const AdrenoSPOps *ops;
    void *opaque;
    const AdrenoSPConfig *config;
    AdrenoSPResult *result;
} AdrenoSPGlobalMemory;

static bool global_read(void *opaque, uint64_t va, void *data, size_t bytes)
{
    AdrenoSPGlobalMemory *memory = opaque;
    uint32_t checked = 0;
    bool ok = memory->ops->read_gpu(memory->opaque, va, data, bytes,
                                    ADRENO_SP_DATA_READ, &checked);
    return ok && (checked & ADRENO_SP_CHECKED_READ);
}

static bool global_write(void *opaque, uint64_t va, const void *data, size_t bytes,
                         size_t *completed)
{
    AdrenoSPGlobalMemory *memory = opaque;
    uint32_t checked = 0;
    *completed = 0;
    if (!memory->ops->write_gpu) {
        return false;
    }
    bool ok = memory->ops->write_gpu(memory->opaque, va, data, bytes,
                                     ADRENO_SP_DATA_WRITE, &checked, completed);
    return ok && (checked & ADRENO_SP_CHECKED_WRITE);
}

static const AdrenoIR3GlobalOps global_ops = {
    .read = global_read, .write = global_write,
};

static bool read_reg(const AdrenoSPOps *ops, void *opaque, AdrenoSPResult *r,
                     uint32_t reg, uint32_t *value)
{
    if (ops->read_reg(opaque, reg, value)) {
        return true;
    }
    r->fault_register = reg;
    r->status = ADRENO_SP_REGISTER_FAULT;
    return false;
}

static AdrenoIR3Status cs_bindless_base(AdrenoSPGlobalMemory *memory,
                                        uint32_t config_bit,
                                        unsigned base_slot,
                                        bool require_64b,
                                        uint64_t *base_out,
                                        uint64_t *stride_out)
{
    uint32_t low, high, hlsq_low, hlsq_high;
    if (!(memory->config->sp_config & config_bit) || base_slot >= 5) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    uint32_t reg = ADRENO_SP_CS_BINDLESS_BASE + base_slot * 2;
    if (!read_reg(memory->ops, memory->opaque, memory->result, reg, &low) ||
        !read_reg(memory->ops, memory->opaque, memory->result, reg + 1, &high)) {
        return ADRENO_IR3_GLOBAL_FAULT;
    }
    /*
     * The A6xx HLSQ has its own copy (Mesa a6xx.xml, fd6_image.cc writes both).
     * What silicon does with differing copies is not known: do not guess which
     * one wins, and do not hide a driver that forgot the second one.
     */
    reg = ADRENO_SP_HLSQ_CS_BINDLESS_BASE + base_slot * 2;
    if (!read_reg(memory->ops, memory->opaque, memory->result, reg, &hlsq_low) ||
        !read_reg(memory->ops, memory->opaque, memory->result, reg + 1,
                  &hlsq_high)) {
        return ADRENO_IR3_GLOBAL_FAULT;
    }
    if (hlsq_low != low || hlsq_high != high) {
        memory->result->fault_register = hlsq_low != low ? reg : reg + 1;
        return ADRENO_IR3_UNSUPPORTED;
    }
    unsigned desc_sz = low & 3u;
    if (require_64b) {
        if (desc_sz != 3u) {
            return ADRENO_IR3_UNSUPPORTED;
        }
        *stride_out = 64u;
    } else if (desc_sz == 1u) {
        *stride_out = 16u;
    } else if (desc_sz == 3u) {
        *stride_out = 64u;
    } else {
        return ADRENO_IR3_UNSUPPORTED;
    }
    *base_out = ((uint64_t)high << 32) | (low & ~UINT32_C(3));
    return ADRENO_IR3_RUNNING;
}

static AdrenoIR3Status ibo_resolve(void *opaque, unsigned base_slot,
    unsigned descriptor_index, uint64_t byte_offset, size_t component_bytes,
    size_t bytes, uint64_t *address, bool *data_access)
{
    AdrenoSPGlobalMemory *memory = opaque;
    uint64_t table = 0, stride = 0;
    uint32_t checked = 0;
    uint8_t raw[64];
    *data_access = false;
    *address = 0;
    /* A6xx SP_CS_CONFIG.BINDLESS_UAV and SP_CS_BINDLESS_BASE[0..4], 64B only. */
    AdrenoIR3Status st = cs_bindless_base(memory, 4u, base_slot, true,
                                          &table, &stride);
    if (st != ADRENO_IR3_RUNNING) {
        return st;
    }
    uint64_t descriptor_offset = (uint64_t)descriptor_index * stride;
    *address = table;
    if (descriptor_offset > UINT64_MAX - table ||
        sizeof(raw) - 1 > UINT64_MAX - table - descriptor_offset) {
        return ADRENO_IR3_BAD_MEMORY;
    }
    *address = table + descriptor_offset;
    if (!memory->ops->read_gpu(memory->opaque, *address, raw, sizeof(raw),
                               ADRENO_SP_DATA_READ, &checked) ||
        !(checked & ADRENO_SP_CHECKED_READ)) {
        return ADRENO_IR3_GLOBAL_FAULT;
    }
    return adreno_ir3_buffer_descriptor(raw, byte_offset, component_bytes, bytes,
                                        address, data_access);
}

static AdrenoIR3Status ibo_image_access(void *opaque, AdrenoIR3ImageOp op,
    unsigned base_slot, unsigned descriptor_index, unsigned dims,
    unsigned type, unsigned count, const uint32_t coord[3], uint32_t data[4],
    uint64_t *fault_address, size_t *bytes_completed, bool *fault_write,
    size_t *bytes_transferred)
{
    AdrenoSPGlobalMemory *memory = opaque;
    uint64_t table = 0, stride = 0;

    /* A6xx SP_CS_CONFIG.BINDLESS_UAV and SP_CS_BINDLESS_BASE[0..4], 64B only. */
    AdrenoIR3Status st = cs_bindless_base(memory, 4u, base_slot, true,
                                          &table, &stride);
    if (st != ADRENO_IR3_RUNNING) {
        return st;
    }
    uint64_t off = (uint64_t)descriptor_index * stride;
    if (off > UINT64_MAX - table || 63u > UINT64_MAX - (table + off)) {
        return ADRENO_IR3_BAD_MEMORY;
    }
    const AdrenoTexReader reader = {
        .read_gpu = global_read,
        .opaque = memory,
        .fault_address = fault_address,
        .texture_samples = NULL,
        .texture_bytes_read = &memory->result->texture_bytes_read,
        .allow_driver_state = true,
        .allow_ubwc = true,
        .allow_g5_mip = true,
        .is_fragment_stage = false,
    };
    const AdrenoTexImageWriter writer = {
        .write_gpu = global_write,
        .opaque = memory,
    };
    return adreno_tex_image_access(&reader, &writer, op, table + off, dims,
                                   type, count, coord, data, bytes_completed,
                                   fault_write, bytes_transferred);
}

static const AdrenoIR3IboOps ibo_ops = {
    .resolve = ibo_resolve,
    .image_access = ibo_image_access,
};

static AdrenoIR3Status cs_resolve_ubo(void *opaque, unsigned base_slot,
                                      unsigned index, uint64_t *va,
                                      uint64_t *bytes)
{
    AdrenoSPGlobalMemory *memory = opaque;
    uint64_t table = 0, stride = 0;
    uint8_t d[8];

    /* A6xx SP_CS_CONFIG.BINDLESS_UBO (bit 3) and SP_CS_BINDLESS_BASE[0..4]. */
    AdrenoIR3Status st = cs_bindless_base(memory, 8u, base_slot, false,
                                          &table, &stride);
    if (st != ADRENO_IR3_RUNNING) {
        return st;
    }
    uint64_t off = (uint64_t)index * stride;
    if (off > UINT64_MAX - table || sizeof(d) - 1 > UINT64_MAX - table - off) {
        return ADRENO_IR3_BAD_MEMORY;
    }
    if (!global_read(memory, table + off, d, sizeof(d))) {
        memory->result->fault_address = table + off;
        return ADRENO_IR3_GLOBAL_FAULT;
    }
    /* A6XX_UBO: BASE_HI in bits 0..16, SIZE in vec4 above it. */
    uint32_t hi = adreno_tex_little_u32(d + 4);
    *va = adreno_tex_little_u32(d) | ((uint64_t)(hi & 0x1ffffu) << 32);
    *bytes = (uint64_t)(hi >> 17) * 16u;
    return ADRENO_IR3_RUNNING;
}

static AdrenoIR3Status cs_tex_sample_from_vas(AdrenoSPGlobalMemory *memory,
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
    const AdrenoTexReader reader = {
        .read_gpu = global_read,
        .opaque = memory,
        .fault_address = &memory->result->fault_address,
        .texture_samples = &memory->result->texture_samples,
        .texture_bytes_read = &memory->result->texture_bytes_read,
        .allow_driver_state = true,
        .allow_ubwc = true,
        .allow_g5_mip = true,
        .is_fragment_stage = false,
    };
    return adreno_tex_sample_from_vas(&reader, op, desc_va, has_samp_va,
                                      samp_va, dst_type, coord0, coord1,
                                      lod_or_layer, offset, gradient, out_rgba);
}

static AdrenoIR3Status cs_tex_sample(void *opaque, AdrenoIR3TexOp op,
                                     unsigned tex_id, unsigned samp_id,
                                     unsigned dst_type,
                                     uint32_t coord0, uint32_t coord1,
                                     uint32_t lod_or_layer,
                                     const int32_t offset[2],
                                     const float *gradient,
                                     uint32_t out_rgba[4])
{
    AdrenoSPGlobalMemory *memory = opaque;
    unsigned ntex = (memory->config->sp_config >> 9) & 0xffu;
    unsigned nsamp = (memory->config->sp_config >> 17) & 0x1fu;
    uint32_t low = 0, high = 0;

    if (tex_id >= ntex) {
        return ADRENO_IR3_BAD_MEMORY;
    }
    if (!read_reg(memory->ops, memory->opaque, memory->result,
                  ADRENO_SP_CS_TEXMEMOBJ_BASE, &low) ||
        !read_reg(memory->ops, memory->opaque, memory->result,
                  ADRENO_SP_CS_TEXMEMOBJ_BASE + 1, &high)) {
        return ADRENO_IR3_GLOBAL_FAULT;
    }
    uint64_t tex_base = ((uint64_t)high << 32) | low;
    uint64_t tex_off = (uint64_t)tex_id * 64u;
    if ((tex_base & 63) || tex_off > UINT64_MAX - tex_base ||
        63u > UINT64_MAX - (tex_base + tex_off)) {
        return ADRENO_IR3_BAD_MEMORY;
    }
    bool has_samp = samp_id < nsamp;
    uint64_t samp_va = 0;
    if (has_samp) {
        if (!read_reg(memory->ops, memory->opaque, memory->result,
                      ADRENO_SP_CS_SAMPLER_BASE, &low) ||
            !read_reg(memory->ops, memory->opaque, memory->result,
                      ADRENO_SP_CS_SAMPLER_BASE + 1, &high)) {
            return ADRENO_IR3_GLOBAL_FAULT;
        }
        uint64_t samp_base = ((uint64_t)high << 32) | low;
        uint64_t samp_off = (uint64_t)samp_id * 16u;
        if ((samp_base & 15) || samp_off > UINT64_MAX - samp_base ||
            15u > UINT64_MAX - (samp_base + samp_off)) {
            return ADRENO_IR3_BAD_MEMORY;
        }
        samp_va = samp_base + samp_off;
    }
    return cs_tex_sample_from_vas(memory, op, tex_base + tex_off, has_samp,
                                  samp_va, dst_type, coord0, coord1,
                                  lod_or_layer, offset, gradient, out_rgba);
}

static AdrenoIR3Status cs_tex_sample_bindless(void *opaque, AdrenoIR3TexOp op,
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
    AdrenoSPGlobalMemory *memory = opaque;
    uint64_t base = 0, stride = 0;

    /* A6xx SP_CS_CONFIG.BINDLESS_TEX (bit 0) and SP_CS_BINDLESS_BASE[0..4]. */
    AdrenoIR3Status st = cs_bindless_base(memory, 1u, base_slot, false,
                                          &base, &stride);
    if (st != ADRENO_IR3_RUNNING) {
        return st;
    }
    uint64_t tex_off = (uint64_t)tex_idx * stride;
    if (tex_off > UINT64_MAX - base || 63u > UINT64_MAX - (base + tex_off)) {
        return ADRENO_IR3_BAD_MEMORY;
    }
    bool has_samp = (memory->config->sp_config & 2u) != 0;
    uint64_t samp_va = 0;
    if (has_samp) {
        uint64_t samp_off = (uint64_t)samp_idx * stride;
        if (samp_off > UINT64_MAX - base ||
            15u > UINT64_MAX - (base + samp_off)) {
            return ADRENO_IR3_BAD_MEMORY;
        }
        samp_va = base + samp_off;
    }
    return cs_tex_sample_from_vas(memory, op, base + tex_off, has_samp,
                                  samp_va, dst_type, coord0, coord1,
                                  lod_or_layer, offset, gradient, out_rgba);
}

static const AdrenoIR3TexOps cs_tex_ops = {
    .sample = cs_tex_sample,
    .sample_bindless = cs_tex_sample_bindless,
};

static bool shared_id(unsigned reg)
{
    return reg == INVALID_REG ||
           (reg >= ADRENO_IR3_SHARED_BASE &&
            reg + 3 <= ADRENO_IR3_SHARED_BASE + ADRENO_IR3_SHARED_DWORDS);
}

static bool overlaps(unsigned a, unsigned acount, unsigned b, unsigned bcount)
{
    return a != INVALID_REG && b != INVALID_REG &&
           a < b + bcount && b < a + acount;
}

static AdrenoSPStatus configuration(const AdrenoSPOps *ops, void *opaque,
                                     const AdrenoSPLimits *limits,
                                     AdrenoSPResult *r)
{
    AdrenoSPConfig *c = &r->config;
    uint32_t low, high, length, first, ndrange, ids;
#define READ(reg, dst) do { if (!read_reg(ops, opaque, r, reg, &(dst))) { \
    return r->status; } } while (0)
    READ(ADRENO_SP_CS_CTRL0, c->sp_ctrl0);
    READ(ADRENO_SP_CS_CTRL1, c->sp_ctrl1);
    READ(ADRENO_SP_CS_CONFIG, c->sp_config);
    READ(ADRENO_SP_HLSQ_CS_CNTL, c->hlsq_ctrl);
    READ(ADRENO_SP_CS_FIRST_EXEC, first);
    READ(ADRENO_SP_CS_OBJ_START, low);
    READ(ADRENO_SP_CS_OBJ_START + 1, high);
    READ(ADRENO_SP_CS_INSTRLEN, length);
    READ(ADRENO_SP_HLSQ_NDRANGE0, ndrange);
    READ(ADRENO_SP_HLSQ_CS_CNTL0, ids);
    READ(ADRENO_SP_HLSQ_CS_CNTL1, c->hlsq_ctrl1);
    for (unsigned i = 0; i < 3; i++) {
        READ(ADRENO_SP_HLSQ_NDRANGE0 + 1 + i * 2, c->global_size[i]);
        READ(ADRENO_SP_HLSQ_NDRANGE0 + 2 + i * 2, c->global_offset[i]);
        READ(ADRENO_SP_HLSQ_GROUP_X + i, c->group_count[i]);
    }
#undef READ
    c->shader_va = ((uint64_t)high << 32) | low;
    c->dimensions = ndrange & 3;
    c->merged_regs = c->sp_ctrl0 >> 31;
    c->group_id_reg = ids;
    c->group_size_reg = ids >> 8;
    c->group_offset_reg = ids >> 16;
    c->local_id_reg = ids >> 24;
    c->linear_local_id_reg = c->hlsq_ctrl1;
    c->shared_bytes = (c->sp_ctrl1 & 31) ? ((c->sp_ctrl1 & 31) + 1) * 1024 : 32768;
    c->shared_consts = ops->shared_consts_enabled &&
                       ops->shared_consts_enabled(opaque);
    /* CONSTLEN is encoded in groups of four vec4 constants. */
    c->constant_dwords = (c->hlsq_ctrl & 255) * 16;

    if (!(c->sp_config & 0x100) || !(c->hlsq_ctrl & 0x100) ||
        !c->dimensions || !length || (length & 0xf0000000) ||
        (c->shader_va & 31)) {
        return ADRENO_SP_BAD_CONFIG;
    }
    /* SP_CS_CNTL_1 bits 0..4 SHARED_SIZE, bits 5..6 CONSTANTRAMMODE. */
    static const unsigned ram_vec4[] = { 128, 192, 256, 0 }; /* 512 is A7xx. */
    unsigned ram_mode = (c->sp_ctrl1 >> 5) & 3;
    if (first || (c->sp_ctrl1 & ~0x7fU) || (c->hlsq_ctrl & ~0x1ffU) ||
        !ram_vec4[ram_mode] || c->constant_dwords > 4 * ram_vec4[ram_mode] ||
        (c->sp_ctrl0 & 0x7f000000U) ||
        (c->sp_config & 0xe00000f0U) || (c->hlsq_ctrl1 & ~0x7ffU)) {
        return ADRENO_SP_UNSUPPORTED_CONFIG;
    }
    /* Mesa a6xx.xml: footprints are vec4 counts, independent of shared r48-r55. */
    unsigned full_vec4 = (c->sp_ctrl0 >> 7) & 63;
    unsigned half_vec4 = (c->sp_ctrl0 >> 1) & 63;
    if (full_vec4 > ADRENO_IR3_GPRS / 4 ||
        (!c->merged_regs && half_vec4 > ADRENO_IR3_GPRS / 4)) {
        return ADRENO_SP_UNSUPPORTED_CONFIG;
    }
    if (((c->sp_ctrl0 >> 20) & 1) != ((c->hlsq_ctrl1 >> 9) & 1) ||
        !shared_id(c->group_id_reg) || !shared_id(c->group_size_reg) ||
        !shared_id(c->group_offset_reg) ||
        (c->local_id_reg != INVALID_REG && c->local_id_reg + 3U > full_vec4 * 4) ||
        (c->linear_local_id_reg != INVALID_REG &&
         c->linear_local_id_reg >= full_vec4 * 4) ||
        overlaps(c->group_id_reg, 3, c->group_size_reg, 3) ||
        overlaps(c->group_id_reg, 3, c->group_offset_reg, 3) ||
        overlaps(c->group_size_reg, 3, c->group_offset_reg, 3) ||
        overlaps(c->local_id_reg, 3, c->linear_local_id_reg, 1)) {
        return ADRENO_SP_BAD_CONFIG;
    }
    c->local_invocations = 1;
    c->workgroups = 1;
    for (unsigned i = 0; i < 3; i++) {
        c->local_size[i] = ((ndrange >> (2 + i * 10)) & 1023) + 1;
        if (c->global_offset[i]) {
            /* The nonzero-offset system-value contract is not established. */
            return ADRENO_SP_UNSUPPORTED_CONFIG;
        }
        if (!c->global_size[i] || !c->group_count[i] ||
            (uint64_t)c->local_size[i] * c->group_count[i] != c->global_size[i] ||
            (i >= c->dimensions && (c->local_size[i] != 1 ||
                                   c->group_count[i] != 1))) {
            return ADRENO_SP_BAD_CONFIG;
        }
        if (c->local_invocations > 1024 / c->local_size[i] ||
            c->workgroups > limits->max_workgroups / c->group_count[i]) {
            return ADRENO_SP_RESOURCE_LIMIT;
        }
        c->local_invocations *= c->local_size[i];
        c->workgroups *= c->group_count[i];
    }
    if (c->workgroups > limits->max_invocations / c->local_invocations ||
        length > limits->max_shader_bytes / 128) {
        return ADRENO_SP_RESOURCE_LIMIT;
    }
    c->invocations = c->workgroups * c->local_invocations;
    c->shader_bytes = (size_t)length * 128;
    if (c->shader_va > UINT64_MAX - c->shader_bytes) {
        return ADRENO_SP_BAD_CONFIG;
    }
    return ADRENO_SP_COMPLETE;
}

static void input_vec3(uint32_t *shared, unsigned reg, const uint32_t values[3])
{
    if (reg != INVALID_REG) {
        memcpy(shared + reg - ADRENO_IR3_SHARED_BASE, values, 3 * sizeof(*shared));
    }
}

static size_t shared_constant_count(const AdrenoSPConfig *c, size_t available)
{
    if (!c->shared_consts || available <= ADRENO_SP_SHARED_CONST_BASE_DWORD) {
        return 0;
    }
    size_t tail = available - ADRENO_SP_SHARED_CONST_BASE_DWORD;
    return tail < ADRENO_SP_SHARED_CONST_DWORDS ? tail : ADRENO_SP_SHARED_CONST_DWORDS;
}

static void copy_constants(uint32_t *values, uint8_t *valid,
                           const AdrenoSPGroupStorage *storage,
                           size_t first, size_t count)
{
    if (!count) {
        return;
    }
    memcpy(values + first, storage->constants + first, count * sizeof(*values));
    if (storage->constant_valid) {
        memcpy(valid + first, storage->constant_valid + first, count);
    } else {
        memset(valid + first, 1, count);
    }
}

static AdrenoSPStatus run_preamble(const AdrenoSPConfig *c,
                                   const AdrenoSPGroupStorage *storage,
                                   AdrenoSPGlobalMemory *memory,
                                   const uint8_t *shader, uint64_t *budget,
                                   AdrenoSPResult *r,
                                   uint32_t **out_constants,
                                   uint8_t **out_valid)
{
    if (!storage->constants && storage->constant_dwords) {
        return ADRENO_SP_STORAGE_FAULT;
    }
    size_t bound = c->constant_dwords;
    /* The snapshot spans both ranges. Only CONSTLEN is writable by STC/LDC.K. */
    size_t n = c->shared_consts ? ADRENO_SP_SHARED_CONST_BASE_DWORD +
                                   ADRENO_SP_SHARED_CONST_DWORDS : bound;
    uint32_t *pconst = calloc(n + 1, sizeof(uint32_t));
    uint8_t *pvalid = calloc(n + 1, 1);
    if (!pconst || !pvalid) {
        free(pconst);
        free(pvalid);
        return ADRENO_SP_RESOURCE_LIMIT;
    }
    size_t init_n = storage->constant_dwords < bound ?
                    storage->constant_dwords : bound;
    size_t shared = shared_constant_count(c, storage->constant_dwords);
    copy_constants(pconst, pvalid, storage, 0, init_n);
    copy_constants(pconst, pvalid, storage, ADRENO_SP_SHARED_CONST_BASE_DWORD, shared);
    AdrenoIR3State ps;
    adreno_ir3_init(&ps, pconst, bound, c->merged_regs);
    adreno_ir3_set_shared_constants(&ps, ADRENO_SP_SHARED_CONST_BASE_DWORD, shared);
    ps.constant_valid = pvalid;
    ps.half_constants = storage->half_constants;
    ps.float_ftz = true;
    adreno_ir3_set_cat4_sfu(&ps, true);
    adreno_ir3_set_cat5_bindless(&ps, true);
    if (!adreno_ir3_configure_registers(&ps, (c->sp_ctrl0 >> 7) & 63,
                                        (c->sp_ctrl0 >> 1) & 63)) {
        free(pconst);
        free(pvalid);
        return ADRENO_SP_UNSUPPORTED_CONFIG;
    }
    ps.preamble.mode = ADRENO_IR3_PREAMBLE_RUN;
    ps.preamble.constants = pconst;
    ps.preamble.constant_valid = pvalid;
    ps.preamble.constant_dwords = bound;
    ps.preamble.resolve_ubo = cs_resolve_ubo;
    ps.preamble.opaque = memory;
    ps.global_ops = &global_ops;
    ps.global_opaque = memory;
    ps.ibo_ops = &ibo_ops;
    ps.ibo_opaque = memory;
    ps.tex_ops = &cs_tex_ops;
    ps.tex_opaque = memory;

    if (!*budget) {
        free(pconst);
        free(pvalid);
        r->fault_fiber = 0;
        r->fault_pc = 0;
        return ADRENO_SP_RESOURCE_LIMIT;
    }
    r->fault_address = 0;
    AdrenoIR3Status st = adreno_ir3_run(&ps, shader, c->shader_bytes, *budget);
    *budget -= ps.executed;
    r->instructions += ps.executed;
    r->global_loads += ps.global_load_instructions;
    r->global_stores += ps.global_store_instructions;
    r->global_bytes_read += ps.global_bytes_read;
    r->global_bytes_written += ps.global_bytes_written;
    if (st != ADRENO_IR3_END) {
        r->fault_fiber = 0;
        r->fault_pc = ps.pc;
        r->fault_instruction = ps.fault_instruction;
        if (ps.global_fault_address) {
            r->fault_address = ps.global_fault_address;
        }
        r->fault_bytes_completed = ps.global_fault_bytes_completed;
        r->fault_write = ps.global_fault_write;
        r->ir3_status = st;
        free(pconst);
        free(pvalid);
        return st == ADRENO_IR3_BUDGET ? ADRENO_SP_RESOURCE_LIMIT :
               ADRENO_SP_IR3_FAULT;
    }
    /* Only loaded constants and explicit LDC.K/STC results are defined. */
    *out_constants = pconst;
    *out_valid = pvalid;
    return ADRENO_SP_COMPLETE;
}

static AdrenoSPStatus prepare_group(const AdrenoSPConfig *c,
                                    const uint32_t group[3],
                                    AdrenoSPGroupStorage *storage,
                                    const uint32_t *preamble_constants,
                                    const uint8_t *preamble_valid,
                                    bool group_scalar)
{
    bool need_shared = c->group_id_reg != INVALID_REG ||
                       c->group_size_reg != INVALID_REG ||
                       c->group_offset_reg != INVALID_REG;
    if (!storage->fibers || storage->fiber_capacity < c->local_invocations ||
        !storage->local_memory || storage->local_capacity < c->shared_bytes ||
        (need_shared && (!storage->shared_registers ||
                        storage->shared_register_capacity < ADRENO_IR3_SHARED_DWORDS)) ||
        (!storage->constants && storage->constant_dwords) ||
        (!storage->shared_registers && storage->shared_register_capacity)) {
        return ADRENO_SP_STORAGE_FAULT;
    }
    uint32_t offset[3];
    for (unsigned i = 0; i < 3; i++) {
        offset[i] = group[i] * c->local_size[i];
    }
    input_vec3(storage->shared_registers, c->group_id_reg, group);
    input_vec3(storage->shared_registers, c->group_size_reg, c->local_size);
    input_vec3(storage->shared_registers, c->group_offset_reg, offset);
    const uint32_t *const_ptr = preamble_constants ? preamble_constants :
                                storage->constants;
    const uint8_t *valid_ptr = preamble_constants ? preamble_valid :
                               storage->constant_valid;
    size_t constants = preamble_constants ? c->constant_dwords :
                       (storage->constant_dwords < c->constant_dwords ?
                        storage->constant_dwords : c->constant_dwords);
    size_t shared = preamble_constants && c->shared_consts ?
                    ADRENO_SP_SHARED_CONST_DWORDS :
                    shared_constant_count(c, storage->constant_dwords);
    for (uint32_t i = 0; i < c->local_invocations; i++) {
        AdrenoIR3State *s = &storage->fibers[i];
        uint32_t full[ADRENO_IR3_GPRS];
        uint16_t half[ADRENO_IR3_GPRS];
        memcpy(full, s->r, sizeof(full));
        memcpy(half, s->h, sizeof(half));
        adreno_ir3_init(s, const_ptr, constants, c->merged_regs);
        if (shared) {
            adreno_ir3_set_shared_constants(s, ADRENO_SP_SHARED_CONST_BASE_DWORD,
                                            shared);
        }
        s->constant_valid = valid_ptr;
        s->half_constants = storage->half_constants;
        s->float_ftz = true;
        s->preamble.mode = preamble_constants ?
                           ADRENO_IR3_PREAMBLE_SKIP : ADRENO_IR3_PREAMBLE_NONE;
        adreno_ir3_set_cat4_sfu(s, true);
        adreno_ir3_set_cat5_bindless(s, true);
        if (!adreno_ir3_configure_registers(s, (c->sp_ctrl0 >> 7) & 63,
                                            (c->sp_ctrl0 >> 1) & 63)) {
            return ADRENO_SP_UNSUPPORTED_CONFIG;
        }
        memcpy(s->r, full, sizeof(full));
        memcpy(s->h, half, sizeof(half));
        s->shared_registers = storage->shared_registers;
        s->shared_register_dwords = storage->shared_register_capacity <
                                    ADRENO_IR3_SHARED_DWORDS ?
                                    storage->shared_register_capacity :
                                    ADRENO_IR3_SHARED_DWORDS;
        /* Only the opted-in group path can retire lanes before a scalar
         * issue. Shuffles still require a complete single wave. */
        bool single_wave = c->local_invocations <= 64 &&
                           !(c->sp_ctrl0 & (1U << 20));
        s->group_scalar = group_scalar && !single_wave;
        adreno_ir3_set_scalar_alu(s, (single_wave || s->group_scalar) &&
                                  !(c->hlsq_ctrl1 & (1U << 10)));
        uint32_t local[3] = { i % c->local_size[0],
                             (i / c->local_size[0]) % c->local_size[1],
                             i / c->local_size[0] / c->local_size[1] };
        if (c->local_id_reg != INVALID_REG) {
            for (unsigned j = 0; j < 3; j++) {
                if (!adreno_ir3_reg_write(s, c->local_id_reg + j, false, local[j])) {
                    return ADRENO_SP_BAD_CONFIG;
                }
            }
        }
        if (c->linear_local_id_reg != INVALID_REG &&
            !adreno_ir3_reg_write(s, c->linear_local_id_reg, false, i)) {
            return ADRENO_SP_BAD_CONFIG;
        }
    }
    if (!adreno_ir3_bind_workgroup(storage->fibers, c->local_invocations,
                                   storage->local_memory, storage->local_capacity) ||
        !adreno_ir3_configure_shared(storage->fibers, c->sp_ctrl1 & 31U)) {
        return ADRENO_SP_STORAGE_FAULT;
    }
    return ADRENO_SP_COMPLETE;
}

static AdrenoSPStatus execute_group(const AdrenoSPConfig *c,
                                    AdrenoSPGroupStorage *storage,
                                    const uint8_t *shader, uint64_t *budget,
                                    AdrenoSPResult *r)
{
    for (;;) {
        uint32_t ended = 0, waiting = 0, scalar = 0;
        for (uint32_t i = 0; i < c->local_invocations; i++) {
            AdrenoIR3State *s = &storage->fibers[i];
            if (s->status == ADRENO_IR3_RUNNING) {
                uint64_t before = s->executed;
                if (!*budget) {
                    r->fault_fiber = i;
                    r->fault_pc = s->pc;
                    return ADRENO_SP_RESOURCE_LIMIT;
                }
                r->fault_address = 0;
                AdrenoIR3Status status = adreno_ir3_run(s, shader, c->shader_bytes, *budget);
                uint64_t used = s->executed - before;
                *budget -= used;
                r->instructions += used;
                if (status != ADRENO_IR3_END && status != ADRENO_IR3_WAIT_BARRIER &&
                    status != ADRENO_IR3_WAIT_SCALAR) {
                    r->fault_fiber = i;
                    r->fault_pc = s->pc;
                    r->fault_instruction = s->fault_instruction;
                    if (s->global_fault_address) {
                        r->fault_address = s->global_fault_address;
                    }
                    r->fault_bytes_completed = s->global_fault_bytes_completed;
                    r->fault_write = s->global_fault_write;
                    r->ir3_status = status;
                    return status == ADRENO_IR3_BUDGET ? ADRENO_SP_RESOURCE_LIMIT :
                           ADRENO_SP_IR3_FAULT;
                }
            }
            ended += s->status == ADRENO_IR3_END;
            waiting += s->status == ADRENO_IR3_WAIT_BARRIER;
            scalar += s->status == ADRENO_IR3_WAIT_SCALAR;
        }
        if (ended == c->local_invocations) {
            return ADRENO_SP_COMPLETE;
        }
        if (scalar) {
            AdrenoIR3Status status = ADRENO_IR3_UNSUPPORTED;
            if (!waiting && (!ended || storage->fibers->group_scalar)) {
                status = *budget < scalar ? ADRENO_IR3_BUDGET :
                    adreno_ir3_release_scalar(storage->fibers,
                        c->local_invocations,
                        storage->shared_registers,
                        storage->shared_register_capacity < ADRENO_IR3_SHARED_DWORDS ?
                        storage->shared_register_capacity : ADRENO_IR3_SHARED_DWORDS);
            }
            if (status != ADRENO_IR3_RUNNING) {
                for (uint32_t i = 0; i < c->local_invocations; i++) {
                    AdrenoIR3State *s = &storage->fibers[i];
                    if (s->status == ADRENO_IR3_WAIT_SCALAR) {
                        r->fault_fiber = i;
                        r->fault_pc = s->pc;
                        r->fault_instruction = s->scalar_instruction;
                        r->ir3_status = status;
                        break;
                    }
                }
                return status == ADRENO_IR3_BUDGET ? ADRENO_SP_RESOURCE_LIMIT :
                       ADRENO_SP_IR3_FAULT;
            }
            /* Instructions counts logical lane executions, not issue cycles. */
            *budget -= scalar;
            r->instructions += scalar;
            r->scalar_instructions++;
            continue;
        }
        if (waiting != c->local_invocations ||
            !adreno_ir3_release_barrier(storage->fibers)) {
            for (uint32_t i = 0; i < c->local_invocations; i++) {
                const AdrenoIR3State *s = &storage->fibers[i];
                if (s->status == ADRENO_IR3_WAIT_BARRIER) {
                    r->fault_fiber = i;
                    r->fault_pc = s->barrier_pc;
                    r->ir3_status = s->status;
                    for (unsigned j = 0; j < 8; j++) {
                        r->fault_instruction |=
                            (uint64_t)shader[s->barrier_pc * 8 + j] << (j * 8);
                    }
                    break;
                }
            }
            return ADRENO_SP_BARRIER_FAULT;
        }
        r->barriers++;
    }
}

AdrenoSPStatus adreno_sp_compute_dispatch(const AdrenoSPOps *ops, void *opaque,
                                           const AdrenoSPLimits *limits,
                                           AdrenoSPResult *r)
{
    if (!r) {
        return ADRENO_SP_BAD_ARGUMENT;
    }
    memset(r, 0, sizeof(*r));
    if (!ops || !ops->read_reg || !ops->read_gpu || !ops->acquire_workgroup ||
        !ops->finish_workgroup || !limits || !limits->max_shader_bytes ||
        !limits->max_workgroups || !limits->max_invocations ||
        !limits->instruction_budget) {
        r->status = ADRENO_SP_BAD_ARGUMENT;
        return r->status;
    }
    r->status = configuration(ops, opaque, limits, r);
    if (r->status != ADRENO_SP_COMPLETE) {
        return r->status;
    }
    AdrenoSPConfig *c = &r->config;
    uint8_t *shader = malloc(c->shader_bytes);
    if (!shader) {
        r->status = ADRENO_SP_RESOURCE_LIMIT;
        return r->status;
    }
    if (!ops->read_gpu(opaque, c->shader_va, shader, c->shader_bytes,
                       ADRENO_SP_SHADER_FETCH, &r->shader_permissions_checked) ||
        !(r->shader_permissions_checked & ADRENO_SP_CHECKED_READ)) {
        r->fault_address = c->shader_va;
        r->status = ADRENO_SP_SHADER_FETCH_FAULT;
        free(shader);
        return r->status;
    }
    bool has_preamble = !ops->execute_workgroup &&
                        adreno_ir3_has_preamble(shader, c->shader_bytes);
    uint32_t *preamble_constants = NULL;
    uint8_t *preamble_valid = NULL;
    uint64_t budget = limits->instruction_budget;
    AdrenoSPGlobalMemory memory = { ops, opaque, c, r };
    for (uint32_t z = 0; z < c->group_count[2]; z++) {
        for (uint32_t y = 0; y < c->group_count[1]; y++) {
            for (uint32_t x = 0; x < c->group_count[0]; x++) {
                const uint32_t group[] = { x, y, z };
                AdrenoSPGroupStorage storage = { 0 };
                memcpy(r->fault_group, group, sizeof(group));
                if (!ops->acquire_workgroup(opaque, c, group, &storage)) {
                    r->status = ADRENO_SP_STORAGE_FAULT;
                    goto out;
                }
                if (has_preamble && !preamble_constants) {
                    r->status = run_preamble(c, &storage, &memory, shader,
                                             &budget, r, &preamble_constants,
                                             &preamble_valid);
                } else {
                    r->status = ADRENO_SP_COMPLETE;
                }
                if (r->status == ADRENO_SP_COMPLETE) {
                    r->status = prepare_group(c, group, &storage,
                                              preamble_constants,
                                              preamble_valid,
                                              limits->group_scalar);
                }
                if (r->status == ADRENO_SP_COMPLETE) {
                    for (uint32_t i = 0; i < c->local_invocations; i++) {
                        storage.fibers[i].global_ops = &global_ops;
                        storage.fibers[i].global_opaque = &memory;
                        storage.fibers[i].ibo_ops = &ibo_ops;
                        storage.fibers[i].ibo_opaque = &memory;
                        storage.fibers[i].tex_ops = &cs_tex_ops;
                        storage.fibers[i].tex_opaque = &memory;
                        storage.fibers[i].preamble.resolve_ubo = cs_resolve_ubo;
                        storage.fibers[i].preamble.opaque = &memory;
                    }
                    r->groups_started++;
                    r->invocations_started += c->local_invocations;
                    r->status = ops->execute_workgroup ?
                        ops->execute_workgroup(opaque, c, &storage, shader, &budget, r) :
                        execute_group(c, &storage, shader, &budget, r);
                    for (uint32_t i = 0; i < c->local_invocations; i++) {
                        AdrenoIR3State *s = &storage.fibers[i];
                        r->invocations_completed += s->status == ADRENO_IR3_END;
                        r->local_stores += s->local_store_instructions;
                        r->local_bytes_written += s->local_bytes_written;
                        r->local_redirected_stores += s->local_redirected_stores;
                        r->global_loads += s->global_load_instructions;
                        r->global_stores += s->global_store_instructions;
                        r->global_bytes_read += s->global_bytes_read;
                        r->global_bytes_written += s->global_bytes_written;
                        /* The dispatch owns the adapter lifetime, not the RAM. */
                        s->global_ops = NULL;
                        s->global_opaque = NULL;
                        s->ibo_ops = NULL;
                        s->ibo_opaque = NULL;
                        s->tex_ops = NULL;
                        s->tex_opaque = NULL;
                        s->preamble.resolve_ubo = NULL;
                        s->preamble.opaque = NULL;
                        if (preamble_constants) {
                            s->constants = NULL;
                            s->constant_valid = NULL;
                            s->constant_dwords = 0;
                            s->shared_const_base = 0;
                            s->shared_const_dwords = 0;
                        }
                    }
                }
                bool completed = r->status == ADRENO_SP_COMPLETE;
                r->groups_completed += completed;
                ops->finish_workgroup(opaque, group, &storage, completed);
                if (!completed) {
                    goto out;
                }
            }
        }
    }
    memset(r->fault_group, 0, sizeof(r->fault_group));
out:
    free(preamble_constants);
    free(preamble_valid);
    free(shader);
    return r->status;
}

const char *adreno_sp_status_name(AdrenoSPStatus status)
{
    static const char *const names[] = {
        "complete", "bad-argument", "register-fault", "bad-config",
        "unsupported-config", "resource-limit", "shader-fetch-fault",
        "storage-fault", "ir3-fault", "barrier-fault", "backend-fault",
    };
    return (unsigned)status < sizeof(names) / sizeof(names[0]) ?
           names[status] : "invalid-status";
}
