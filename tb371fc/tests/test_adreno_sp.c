/* SPDX-License-Identifier: MIT */
/*
 * End-to-end register -> GPU VA fetch -> workgroups -> native IR3 test.
 * Optional ZAP is supplied privately as DMA memory; no firmware is included.
 * Selected raw instruction fixtures are from Mesa 25.1.9 disasm.c,
 * Copyright 2016 Broadcom / 2020 Google LLC, MIT licensed.
 */
#include "hw/display/qcom-adreno-sp.h"

#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(c) do { if (!(c)) { \
    fprintf(stderr, "%s:%d: %s\n", __func__, __LINE__, #c); abort(); \
} } while (0)

#define END UINT64_C(0x0300000000000000)
#define GPU_VA UINT64_C(0x123452000)
#define DATA_VA UINT64_C(0x567890000)
enum { GROUPS = 8, FIBERS = 256, SHARED = 32768, GUARD = 32, REG_COUNT = 0xbc00 };

typedef struct Group {
    AdrenoIR3State *fibers;
    uint8_t *ram;
    uint32_t shared[ADRENO_IR3_SHARED_DWORDS];
    bool acquired, finished, completed;
} Group;

typedef struct Fixture {
    uint32_t reg[REG_COUNT];
    bool present[REG_COUNT];
    uint8_t gpu_memory[512];
    uint8_t data_memory[128], data_permissions[128];
    bool readable;
    bool report_data_read_permission;
    unsigned reads, acquires, finishes, completed;
    unsigned data_reads, data_writes;
    size_t fetch_bytes;
    uint64_t fetch_va;
    Group group[GROUPS];
    AdrenoSPConfig config;
} Fixture;

static unsigned passed;

static void wr(Fixture *f, unsigned reg, uint32_t value)
{
    CHECK(reg < REG_COUNT);
    f->reg[reg] = value;
    f->present[reg] = true;
}

static Fixture *fixture(void)
{
    Fixture *f = calloc(1, sizeof(*f));
    CHECK(f);
    f->readable = true;
    f->report_data_read_permission = true;
    memset(f->data_memory, 0xa5, sizeof(f->data_memory));
    memset(f->data_permissions, 3, sizeof(f->data_permissions));
    for (unsigned g = 0; g < GROUPS; g++) {
        Group *s = &f->group[g];
        s->fibers = calloc(FIBERS, sizeof(*s->fibers));
        s->ram = malloc(SHARED + 2 * GUARD);
        CHECK(s->fibers && s->ram);
        memset(s->ram, 0xa5, SHARED + 2 * GUARD);
        memset(s->shared, 0xa5, sizeof(s->shared));
        for (unsigned i = 0; i < FIBERS; i++) {
            for (unsigned r = 0; r < ADRENO_IR3_GPRS; r++) {
                s->fibers[i].r[r] = 0x1234f00d;
                s->fibers[i].h[r] = 0xa1b2;
            }
        }
    }
    wr(f, ADRENO_SP_CS_CTRL0, 0x80001000);
    wr(f, ADRENO_SP_CS_CTRL1, 1);
    wr(f, ADRENO_SP_CS_CONFIG, 0x100);
    wr(f, ADRENO_SP_HLSQ_CS_CNTL, 0x100);
    wr(f, ADRENO_SP_CS_FIRST_EXEC, 0);
    wr(f, ADRENO_SP_CS_OBJ_START, (uint32_t)GPU_VA);
    wr(f, ADRENO_SP_CS_OBJ_START + 1, GPU_VA >> 32);
    wr(f, ADRENO_SP_CS_INSTRLEN, 1);
    wr(f, ADRENO_SP_HLSQ_CS_CNTL0, 0x00dcd8d4);
    wr(f, ADRENO_SP_HLSQ_CS_CNTL1, 0xfc);
    return f;
}

static void destroy(Fixture *f)
{
    for (unsigned i = 0; i < GROUPS; i++) {
        free(f->group[i].fibers);
        free(f->group[i].ram);
    }
    free(f);
}

static void shape(Fixture *f, const uint32_t local[3], const uint32_t groups[3],
                  unsigned dimensions)
{
    wr(f, ADRENO_SP_HLSQ_NDRANGE0, dimensions | ((local[0] - 1) << 2) |
        ((local[1] - 1) << 12) | ((local[2] - 1) << 22));
    for (unsigned i = 0; i < 3; i++) {
        wr(f, ADRENO_SP_HLSQ_NDRANGE0 + 1 + i * 2, local[i] * groups[i]);
        wr(f, ADRENO_SP_HLSQ_NDRANGE0 + 2 + i * 2, 0);
        wr(f, ADRENO_SP_HLSQ_GROUP_X + i, groups[i]);
    }
}

static void program(Fixture *f, const uint64_t *words, size_t count)
{
    CHECK(count * 8 <= sizeof(f->gpu_memory));
    memset(f->gpu_memory, 0, sizeof(f->gpu_memory));
    for (size_t i = 0; i < count; i++) {
        for (unsigned j = 0; j < 8; j++) {
            f->gpu_memory[i * 8 + j] = words[i] >> (j * 8);
        }
    }
}

static bool reg_read(void *opaque, uint32_t reg, uint32_t *value)
{
    Fixture *f = opaque;
    if (reg >= REG_COUNT || !f->present[reg]) {
        return false;
    }
    *value = f->reg[reg];
    return true;
}

static bool gpu_read(void *opaque, uint64_t va, void *data, size_t bytes,
                     AdrenoSPAccessIntent intent, uint32_t *checked)
{
    Fixture *f = opaque;
    if (intent == ADRENO_SP_DATA_READ) {
        f->data_reads++;
        *checked = f->report_data_read_permission ? ADRENO_SP_CHECKED_READ : 0;
        for (size_t i = 0; i < bytes; i++) {
            if (va < DATA_VA || va - DATA_VA >= sizeof(f->data_memory) ||
                i >= sizeof(f->data_memory) - (size_t)(va - DATA_VA) ||
                !(f->data_permissions[va - DATA_VA + i] & 1)) {
                return false;
            }
            ((uint8_t *)data)[i] = f->data_memory[va - DATA_VA + i];
        }
        return true;
    }
    CHECK(intent == ADRENO_SP_SHADER_FETCH);
    f->reads++;
    f->fetch_va = va;
    f->fetch_bytes = bytes;
    *checked = ADRENO_SP_CHECKED_READ;
    if (!f->readable || va < GPU_VA || va - GPU_VA > sizeof(f->gpu_memory) ||
        bytes > sizeof(f->gpu_memory) - (size_t)(va - GPU_VA)) {
        return false;
    }
    memcpy(data, f->gpu_memory + (va - GPU_VA), bytes);
    return true;
}

static bool gpu_write(void *opaque, uint64_t va, const void *data, size_t bytes,
                      AdrenoSPAccessIntent intent, uint32_t *checked,
                      size_t *completed)
{
    Fixture *f = opaque;
    CHECK(intent == ADRENO_SP_DATA_WRITE);
    f->data_writes++;
    *checked = ADRENO_SP_CHECKED_WRITE;
    *completed = 0;
    for (size_t i = 0; i < bytes; i++) {
        if (va < DATA_VA || va - DATA_VA >= sizeof(f->data_memory) ||
            i >= sizeof(f->data_memory) - (size_t)(va - DATA_VA) ||
            !(f->data_permissions[va - DATA_VA + i] & 2)) {
            return false;
        }
        f->data_memory[va - DATA_VA + i] = ((const uint8_t *)data)[i];
        (*completed)++;
    }
    return true;
}

static unsigned group_index(const AdrenoSPConfig *c, const uint32_t g[3])
{
    return g[0] + c->group_count[0] * (g[1] + c->group_count[1] * g[2]);
}

static bool acquire(void *opaque, const AdrenoSPConfig *c, const uint32_t g[3],
                    AdrenoSPGroupStorage *out)
{
    Fixture *f = opaque;
    unsigned index = group_index(c, g);
    if (index >= GROUPS || c->local_invocations > FIBERS) {
        return false;
    }
    Group *s = &f->group[index];
    CHECK(!s->acquired);
    s->acquired = true;
    f->config = *c;
    f->acquires++;
    *out = (AdrenoSPGroupStorage) {
        .fibers = s->fibers, .fiber_capacity = FIBERS,
        .local_memory = s->ram + GUARD, .local_capacity = SHARED,
        .shared_registers = s->shared,
        .shared_register_capacity = ADRENO_IR3_SHARED_DWORDS,
    };
    return true;
}

static void finish(void *opaque, const uint32_t g[3],
                   const AdrenoSPGroupStorage *storage, bool completed)
{
    Fixture *f = opaque;
    unsigned index = group_index(&f->config, g);
    CHECK(index < GROUPS);
    Group *s = &f->group[index];
    CHECK(s->acquired && !s->finished && storage->fibers == s->fibers);
    s->finished = true;
    s->completed = completed;
    f->finishes++;
    f->completed += completed;
    if (completed) {
        for (unsigned i = 0; i < f->config.local_invocations; i++) {
            CHECK(s->fibers[i].status == ADRENO_IR3_END);
        }
    }
    for (unsigned i = 0; i < GUARD; i++) {
        CHECK(s->ram[i] == 0xa5 && s->ram[GUARD + SHARED + i] == 0xa5);
    }
}

static const AdrenoSPOps ops = {
    .read_reg = reg_read, .read_gpu = gpu_read,
    .write_gpu = gpu_write,
    .acquire_workgroup = acquire, .finish_workgroup = finish,
};

static AdrenoSPStatus dispatch(Fixture *f, AdrenoSPResult *r)
{
    const AdrenoSPLimits limits = ADRENO_SP_DEFAULT_LIMITS;
    return adreno_sp_compute_dispatch(&ops, f, &limits, r);
}

static void general_compute(void)
{
    Fixture *f = fixture();
    const uint32_t local[] = { 4, 1, 1 }, groups[] = { 3, 1, 1 };
    const uint64_t code[] = {
        UINT64_C(0x5610000320040000), /* mul.u24 r0.w,r0.x,4 */
        UINT64_C(0x200cc004000000d4), /* mov.u32 r1.x,r53.x: actual WGID */
        UINT64_C(0x4210000420010004), /* add.u r1.x,r1.x,1 */
        UINT64_C(0xc106070001800008), /* stl.u32 l[r0.w],r1.x,1 */
        END,
    };
    shape(f, local, groups, 1);
    program(f, code, 5);
    AdrenoSPResult r;
    CHECK(dispatch(f, &r) == ADRENO_SP_COMPLETE);
    CHECK(r.config.merged_regs && r.config.shared_bytes == 2048);
    CHECK(r.groups_completed == 3 && r.invocations_completed == 12);
    CHECK(r.instructions == 60 && r.local_stores == 12 && r.local_bytes_written == 48);
    CHECK(f->reads == 1 && f->fetch_va == GPU_VA && f->fetch_bytes == 128);
    CHECK(r.shader_permissions_checked == ADRENO_SP_CHECKED_READ);
    for (unsigned g = 0; g < 3; g++) {
        const uint8_t *p = f->group[g].ram + GUARD;
        for (unsigned i = 0; i < 4; i++) {
            CHECK(p[i * 4] == g + 1);
            CHECK(!p[i * 4 + 1] && !p[i * 4 + 2] && !p[i * 4 + 3]);
        }
        CHECK(p[16] == 0xa5);
        CHECK(f->group[g].shared[212 - ADRENO_IR3_SHARED_BASE] == g);
        CHECK(f->group[g].shared[216 - ADRENO_IR3_SHARED_BASE] == 4);
        CHECK(f->group[g].shared[220 - ADRENO_IR3_SHARED_BASE] == g * 4);
    }
    destroy(f);
    passed++;
}

static void three_dimensional_inputs(void)
{
    Fixture *f = fixture();
    const uint32_t local[] = { 2, 2, 2 }, groups[] = { 2, 2, 2 };
    const uint64_t code[] = { END };
    shape(f, local, groups, 3);
    wr(f, ADRENO_SP_HLSQ_CS_CNTL0, 0x04dcd8d4); /* local ID -> r1.xyz */
    wr(f, ADRENO_SP_HLSQ_CS_CNTL1, 8); /* linear local ID -> r2.x */
    program(f, code, 1);
    AdrenoSPResult r;
    CHECK(dispatch(f, &r) == ADRENO_SP_COMPLETE);
    CHECK(r.groups_completed == 8 && r.invocations_completed == 64 && r.instructions == 64);
    for (unsigned g = 0; g < GROUPS; g++) {
        CHECK(f->group[g].shared[20] == g % 2);
        CHECK(f->group[g].shared[21] == (g / 2) % 2);
        CHECK(f->group[g].shared[22] == g / 4);
        for (unsigned i = 0; i < 8; i++) {
            const AdrenoIR3State *s = &f->group[g].fibers[i];
            CHECK(s->r[4] == i % 2 && s->r[5] == (i / 2) % 2 && s->r[6] == i / 4);
            CHECK(s->r[8] == i && s->r[9] == 0x1234f00d);
        }
        CHECK(f->group[g].ram[GUARD] == 0xa5);
    }
    destroy(f);
    passed++;
}

static void memory_and_config_faults(void)
{
    Fixture *f = fixture();
    const uint32_t one[] = { 1, 1, 1 };
    const uint64_t code[] = { END };
    shape(f, one, one, 1);
    program(f, code, 1);
    f->readable = false;
    AdrenoSPResult r;
    CHECK(dispatch(f, &r) == ADRENO_SP_SHADER_FETCH_FAULT);
    CHECK(r.fault_address == GPU_VA && !f->acquires && !f->completed);
    CHECK(!r.instructions && !r.invocations_started && f->group[0].ram[GUARD] == 0xa5);
    f->readable = true;
    wr(f, ADRENO_SP_CS_OBJ_START + 1, (GPU_VA >> 32) + 1);
    CHECK(dispatch(f, &r) == ADRENO_SP_SHADER_FETCH_FAULT);
    CHECK(r.fault_address == GPU_VA + (UINT64_C(1) << 32) && !f->acquires);
    wr(f, ADRENO_SP_CS_OBJ_START + 1, GPU_VA >> 32);
    wr(f, ADRENO_SP_HLSQ_GROUP_X, 2);
    unsigned reads = f->reads;
    CHECK(dispatch(f, &r) == ADRENO_SP_BAD_CONFIG);
    CHECK(f->reads == reads && !f->acquires);
    wr(f, ADRENO_SP_HLSQ_GROUP_X, 1);
    f->present[ADRENO_SP_CS_OBJ_START] = false;
    CHECK(dispatch(f, &r) == ADRENO_SP_REGISTER_FAULT);
    CHECK(r.fault_register == ADRENO_SP_CS_OBJ_START && f->reads == reads);
    destroy(f);
    passed++;
}

static void unsupported_shaders(void)
{
    /* Actual atomics, sampler and graphics EMIT remain unimplemented. */
    const uint64_t unsupported[] = {
        UINT64_C(0xc416000202000001),
        UINT64_C(0xa1489f3425e06e07),
        UINT64_C(0x0380000000000000),
    };
    const uint32_t one[] = { 1, 1, 1 };
    for (unsigned i = 0; i < sizeof(unsupported) / sizeof(unsupported[0]); i++) {
        Fixture *f = fixture();
        uint64_t code[] = { 0, unsupported[i], END };
        shape(f, one, one, 1);
        program(f, code, 3);
        AdrenoSPResult r;
        CHECK(dispatch(f, &r) == ADRENO_SP_IR3_FAULT);
        CHECK(r.ir3_status == ADRENO_IR3_UNSUPPORTED && r.fault_pc == 1);
        CHECK(r.fault_instruction == unsupported[i]);
        CHECK(r.instructions == 1 && !r.groups_completed && !r.invocations_completed);
        CHECK(f->finishes == 1 && !f->completed && !r.local_stores);
        destroy(f);
    }
    passed++;
}

static void memory_address(AdrenoIR3State *s, unsigned low, uint64_t va)
{
    s->r[low] = va;
    s->r[low + 1] = va >> 32;
}

static void global_program(Fixture *f)
{
    const uint64_t code[] = {
        UINT64_C(0xc0ca050503800042), /* stg.s32 g[r0.z+5],r8.y,3 */
        UINT64_C(0xc00600060181800f), /* ldg.u32 r1.z,g[r1.z+7],1 */
        END,
    };
    program(f, code, 3);
    /* Retained GPR input addresses; system-value registers are unused here. */
    wr(f, ADRENO_SP_HLSQ_CS_CNTL0, 0xfcfcfcfc);
    for (unsigned g = 0; g < 2; g++) {
        for (unsigned i = 0; i < 2; i++) {
            AdrenoIR3State *s = &f->group[g].fibers[i];
            uint64_t va = DATA_VA + g * 32 + i * 16;
            memory_address(s, 2, va - 5);
            memory_address(s, 6, va - 7);
            s->r[33] = 0x11223344 + g * 2 + i;
            s->r[34] = 0x80000000;
            s->r[35] = 0x7fc01234;
        }
    }
}

static void global_memory_dispatch(void)
{
    Fixture *f = fixture();
    const uint32_t two[] = { 2, 1, 1 }, one[] = { 1, 1, 1 };
    shape(f, two, two, 1);
    global_program(f);
    AdrenoSPResult r;
    CHECK(dispatch(f, &r) == ADRENO_SP_COMPLETE);
    CHECK(r.groups_completed == 2 && r.invocations_completed == 4 && r.instructions == 12);
    CHECK(r.global_stores == 4 && r.global_loads == 4);
    CHECK(r.global_bytes_written == 48 && r.global_bytes_read == 16);
    CHECK(f->data_writes == 4 && f->data_reads == 4);
    for (unsigned g = 0; g < 2; g++) {
        for (unsigned i = 0; i < 2; i++) {
            const AdrenoIR3State *s = &f->group[g].fibers[i];
            CHECK(s->r[6] == 0x11223344 + g * 2 + i);
            CHECK(f->data_memory[g * 32 + i * 16] == 0x44 + g * 2 + i);
            CHECK(f->data_memory[g * 32 + i * 16 + 12] == 0xa5);
            CHECK(!s->global_ops && !s->global_opaque); /* No dangling adapter. */
        }
    }
    destroy(f);

    f = fixture();
    shape(f, one, one, 1);
    global_program(f);
    const uint64_t write_only[] = { UINT64_C(0xc0ca050503800042), END };
    program(f, write_only, 2);
    memset(f->data_permissions, 2, sizeof(f->data_permissions));
    CHECK(dispatch(f, &r) == ADRENO_SP_COMPLETE);
    CHECK(r.global_bytes_written == 12 && !r.global_loads && !f->data_reads);
    CHECK(r.invocations_completed == 1 && f->completed == 1);
    destroy(f);
    passed++;
}

static void global_dma_faults(void)
{
    const uint32_t one[] = { 1, 1, 1 };
    for (unsigned mode = 0; mode < 7; mode++) {
        Fixture *f = fixture();
        shape(f, one, one, 1);
        global_program(f);
        AdrenoSPOps test_ops = ops;
        AdrenoIR3State *s = &f->group[0].fibers[0];
        switch (mode) {
        case 0: memset(f->data_permissions, 1, sizeof(f->data_permissions)); break;
        case 1: f->data_permissions[6] = 1; break; /* Genuine six-byte write prefix. */
        case 2: memset(f->data_permissions, 2, sizeof(f->data_permissions)); break;
        case 3: memory_address(s, 2, DATA_VA + (UINT64_C(1) << 32) - 5); break;
        case 4: memory_address(s, 6, DATA_VA + (UINT64_C(1) << 32) - 7); break;
        case 5: test_ops.write_gpu = NULL; break;
        case 6: f->report_data_read_permission = false; break;
        }
        uint32_t original_dst = s->r[6];
        AdrenoSPLimits limits = ADRENO_SP_DEFAULT_LIMITS;
        AdrenoSPResult r;
        CHECK(adreno_sp_compute_dispatch(&test_ops, f, &limits, &r) == ADRENO_SP_IR3_FAULT);
        bool write_fault = mode == 0 || mode == 1 || mode == 3 || mode == 5;
        CHECK(r.ir3_status == ADRENO_IR3_GLOBAL_FAULT && r.fault_write == write_fault);
        CHECK(!r.groups_completed && !r.invocations_completed && !f->completed);
        CHECK(r.fault_pc == (write_fault ? 0 : 1) && r.instructions == r.fault_pc);
        CHECK(r.fault_group[0] == 0 && r.fault_fiber == 0 && f->finishes == 1);
        CHECK(r.global_stores == (write_fault ? 0 : 1) && !r.global_loads);
        CHECK(r.global_bytes_written == (mode == 1 ? 6 : write_fault ? 0 : 12));
        CHECK(r.fault_bytes_completed == (mode == 1 ? 6 : 0));
        CHECK(r.fault_address == DATA_VA + (mode == 1 ? 6 : 0) +
              ((mode == 3 || mode == 4) ? (UINT64_C(1) << 32) : 0));
        CHECK(s->r[6] == original_dst && !s->global_ops && !s->global_opaque);
        if (mode == 1) {
            CHECK(!memcmp(f->data_memory, "\x44\x33\x22\x11\x00\x00", 6));
            CHECK(f->data_memory[6] == 0xa5);
        } else if (write_fault) {
            CHECK(f->data_memory[0] == 0xa5);
        } else {
            CHECK(f->data_memory[0] == 0x44 && f->data_memory[11] == 0x7f);
        }
        destroy(f);
    }
    passed++;
}

static void budget_and_barrier_faults(void)
{
    Fixture *f = fixture();
    const uint32_t one[] = { 1, 1, 1 }, two[] = { 2, 1, 1 };
    const uint64_t loop[] = { UINT64_C(0x0100000000000000) };
    shape(f, one, one, 1);
    program(f, loop, 1);
    AdrenoSPLimits limits = ADRENO_SP_DEFAULT_LIMITS;
    limits.instruction_budget = 100;
    AdrenoSPResult r;
    CHECK(adreno_sp_compute_dispatch(&ops, f, &limits, &r) == ADRENO_SP_RESOURCE_LIMIT);
    CHECK(r.instructions == 100 && r.ir3_status == ADRENO_IR3_BUDGET && !f->completed);
    destroy(f);

    f = fixture();
    const uint64_t divergent[] = {
        UINT64_C(0x429400f820000000), /* cmps.u.eq p0.x,r0.x,0 */
        UINT64_C(0x0080000000000002), /* br p0.x,+2 */
        UINT64_C(0xe040000000000000), /* bar.g */
        END,
    };
    shape(f, two, one, 1);
    program(f, divergent, 4);
    CHECK(dispatch(f, &r) == ADRENO_SP_BARRIER_FAULT);
    CHECK(!r.groups_completed && r.invocations_completed == 1);
    CHECK(r.fault_pc == 2 && r.fault_fiber == 1 && !f->completed);
    destroy(f);
    passed++;
}

static void single_wave_scalar_dispatch(void)
{
    Fixture *f = fixture();
    const uint32_t local[] = { 64, 1, 1 }, groups[] = { 2, 1, 1 };
    const uint64_t code[] = { UINT64_C(0x46d000c0200600c0), END };
    shape(f, local, groups, 1);
    wr(f, ADRENO_SP_HLSQ_CS_CNTL0, 0x00fcfcc0);
    program(f, code, 2);
    AdrenoSPResult r;
    CHECK(dispatch(f, &r) == ADRENO_SP_COMPLETE);
    CHECK(r.groups_completed == 2 && r.invocations_completed == 128);
    CHECK(r.scalar_instructions == 2 && r.instructions == 256);
    CHECK(f->group[0].shared[0] == 0 && f->group[1].shared[0] == 64);
    CHECK(!r.global_stores && !r.local_stores);
    destroy(f);
    passed++;
}

static void scalar_scope_and_budget_faults(void)
{
    const uint64_t code[] = { UINT64_C(0x46d000c0200600c0), END };
    const uint32_t one[] = { 1, 1, 1 };
    AdrenoSPResult r;
    for (unsigned mode = 0; mode < 3; mode++) {
        Fixture *f = fixture();
        const uint32_t local[] = { mode == 0 ? 65 : 64, 1, 1 };
        shape(f, local, one, 1);
        program(f, code, 2);
        if (mode == 1) {
            wr(f, ADRENO_SP_CS_CTRL0, 0x80101000); /* THREAD128. */
            wr(f, ADRENO_SP_HLSQ_CS_CNTL1, 0x2fc);
        } else if (mode == 2) {
            wr(f, ADRENO_SP_HLSQ_CS_CNTL1, 0x4fc); /* Scalar-thread mode. */
        }
        CHECK(dispatch(f, &r) == ADRENO_SP_IR3_FAULT);
        CHECK(r.ir3_status == ADRENO_IR3_UNSUPPORTED && r.fault_pc == 0);
        CHECK(!r.instructions && !r.scalar_instructions && !r.groups_completed);
        CHECK(f->group[0].shared[0] == 0xa5a5a5a5 && !f->completed);
        destroy(f);
    }

    Fixture *f = fixture();
    const uint32_t four[] = { 4, 1, 1 };
    shape(f, four, one, 1);
    program(f, code, 2);
    AdrenoSPLimits limits = ADRENO_SP_DEFAULT_LIMITS;
    limits.instruction_budget = 3;
    CHECK(adreno_sp_compute_dispatch(&ops, f, &limits, &r) == ADRENO_SP_RESOURCE_LIMIT);
    CHECK(r.ir3_status == ADRENO_IR3_BUDGET && !r.instructions);
    CHECK(!r.scalar_instructions && f->group[0].shared[0] == 0xa5a5a5a5);
    destroy(f);

    f = fixture();
    const uint32_t two[] = { 2, 1, 1 };
    const uint64_t divergent[] = {
        UINT64_C(0x429400f820000000), /* cmps.u.eq p0.x,r0.x,0 */
        UINT64_C(0x0080000000000002), /* br p0.x,+2 */
        UINT64_C(0x46d000c0200600c0),
        END,
    };
    shape(f, two, one, 1);
    program(f, divergent, 4);
    CHECK(dispatch(f, &r) == ADRENO_SP_IR3_FAULT);
    CHECK(r.ir3_status == ADRENO_IR3_UNSUPPORTED && r.fault_pc == 2);
    CHECK(!r.scalar_instructions && !r.groups_completed && !f->completed);
    CHECK(f->group[0].shared[0] == 0xa5a5a5a5);
    destroy(f);
    passed++;
}

static void register_footprint_dispatch(void)
{
    const uint32_t one[] = { 1, 1, 1 };
    const uint64_t half_code[] = { UINT64_C(0x205100050000ffff), END };
    /* mov.s16s16 hr1.y,-1: fits one merged full vec4, needs two split half vec4. */
    const uint32_t controls[] = { 0x800000fe, 0x82, 0x84 };
    AdrenoSPResult r;
    for (unsigned mode = 0; mode < 3; mode++) {
        Fixture *f = fixture();
        shape(f, one, one, 1);
        wr(f, ADRENO_SP_CS_CTRL0, controls[mode]);
        program(f, half_code, 2);
        AdrenoSPStatus result = dispatch(f, &r);
        const AdrenoIR3State *s = &f->group[0].fibers[0];
        CHECK(s->full_reg_count == 4);
        if (mode == 1) {
            CHECK(result == ADRENO_SP_IR3_FAULT && r.ir3_status == ADRENO_IR3_BAD_REGISTER);
            CHECK(s->half_reg_count == 4 && s->h[5] == 0xa1b2);
            CHECK(!r.instructions && !f->completed);
        } else {
            CHECK(result == ADRENO_SP_COMPLETE && s->half_reg_count == 8);
            if (mode == 0) {
                CHECK(s->r[2] == 0xffff0000 && s->h[5] == 0xa1b2);
            } else {
                CHECK(s->h[5] == 0xffff && s->r[2] == 0);
            }
        }
        destroy(f);
    }

    Fixture *f = fixture();
    const uint64_t outside[] = { UINT64_C(0x200cc004000000d4), END };
    shape(f, one, one, 1);
    wr(f, ADRENO_SP_CS_CTRL0, 0x80000080);
    program(f, outside, 2); /* r1.x is outside one full vec4. */
    CHECK(dispatch(f, &r) == ADRENO_SP_IR3_FAULT);
    CHECK(r.ir3_status == ADRENO_IR3_BAD_REGISTER && !r.instructions);
    CHECK(f->group[0].fibers[0].r[4] == 0x1234f00d && !f->completed);
    destroy(f);

    const uint32_t bad_ctrl[] = { 0x80000000, 0x80000080, 0x80000080,
                                  0x80001880, 0x000000e2 };
    for (unsigned mode = 0; mode < 5; mode++) {
        f = fixture();
        shape(f, one, one, 1);
        wr(f, ADRENO_SP_CS_CTRL0, bad_ctrl[mode]);
        if (mode == 1) {
            wr(f, ADRENO_SP_HLSQ_CS_CNTL0, 0x03fcfcfc); /* xyz at r0.w exceeds footprint. */
        } else if (mode == 2) {
            wr(f, ADRENO_SP_HLSQ_CS_CNTL0, 0xfcfcfcfc);
            wr(f, ADRENO_SP_HLSQ_CS_CNTL1, 4); /* Linear ID outside r0. */
        }
        CHECK(dispatch(f, &r) == (mode < 3 ? ADRENO_SP_BAD_CONFIG :
                                            ADRENO_SP_UNSUPPORTED_CONFIG));
        CHECK(!f->reads && !f->acquires && !r.instructions);
        destroy(f);
    }
    passed++;
}

static void original_zap(const char *path)
{
    Fixture *f = fixture();
    FILE *file = fopen(path, "rb");
    CHECK(file);
    CHECK(fread(f->gpu_memory, 1, 384, file) == 384 && fgetc(file) == EOF);
    CHECK(!fclose(file));
    const uint32_t local[] = { 256, 1, 1 }, groups[] = { 6, 1, 1 };
    shape(f, local, groups, 1);
    wr(f, ADRENO_SP_CS_CTRL0, 0x00421000);
    wr(f, ADRENO_SP_CS_CTRL1, 0x1f);
    wr(f, ADRENO_SP_CS_CONFIG, 0x00200100);
    wr(f, ADRENO_SP_HLSQ_CS_CNTL, 0x101);
    wr(f, ADRENO_SP_CS_INSTRLEN, 3);
    AdrenoSPResult r;
    AdrenoSPStatus status = dispatch(f, &r);
    if (status != ADRENO_SP_COMPLETE) {
        fprintf(stderr, "ZAP status=%s ir3=%s group=%u fiber=%u pc=%" PRIu64 "\n",
                adreno_sp_status_name(status), adreno_ir3_status_name(r.ir3_status),
                r.fault_group[0], r.fault_fiber, r.fault_pc);
    }
    CHECK(status == ADRENO_SP_COMPLETE);
    CHECK(r.config.local_invocations == 256 && r.config.workgroups == 6);
    CHECK(r.config.invocations == 1536 && !r.config.merged_regs);
    CHECK(r.groups_completed == 6 && r.invocations_completed == 1536);
    CHECK(r.instructions == 176640 && r.barriers == 6);
    CHECK(r.local_stores == 13824 && r.local_bytes_written == 221184);
    CHECK(r.local_redirected_stores == 1536 && f->completed == 6);
    CHECK(f->fetch_va == GPU_VA && f->fetch_bytes == 384 && f->reads == 1);
    CHECK(r.shader_permissions_checked == ADRENO_SP_CHECKED_READ);
    for (unsigned g = 0; g < 6; g++) {
        for (unsigned i = 0; i < SHARED; i++) {
            CHECK(f->group[g].ram[GUARD + i] == 0);
        }
        for (unsigned i = 0; i < 256; i++) {
            const AdrenoIR3State *s = &f->group[g].fibers[i];
            CHECK(s->local_bytes_written == 144 && s->executed == 115);
            for (unsigned n = 0; n < ADRENO_IR3_GPRS; n++) {
                CHECK(s->r[n] == (n < 128 ? 0 : 0x1234f00d));
                CHECK(s->h[n] == 0xa1b2); /* Real SP_CTRL0 split mode. */
            }
        }
    }
    printf("Native ZAP through SP/HLSQ: 6 groups, 1536 ENDs, 176640 instructions; "
           "32KiB cleared / 36KiB written / 256 redirects per group; "
           "DMA READ checked, EXECUTE check unavailable; no physical-SP mapping "
           "or SETSECURE completion claim\n");
    destroy(f);
    passed++;
}


/* Authored native words: actual STL -> BAR.G -> another invocation's LDL -> STG. */
static void shared_exchange_program(Fixture *f)
{
    static const uint64_t code[] = {
        UINT64_C(0x5610000320040000), /* mul.u24 r0.w,r0.x,4 */
        UINT64_C(0x200cc004000000d4), /* mov.u32 r1.x,r53.x (workgroup x) */
        UINT64_C(0x4210000400000004), /* add.u r1.x,r1.x,r0.x */
        UINT64_C(0x4210000420010004), /* add.u r1.x,r1.x,1 */
        UINT64_C(0xc106070001800008), /* stl.u32 l[r0.w],r1.x,1 */
        UINT64_C(0xf042000000000000), /* bar.g */
        UINT64_C(0x43f0000520040003), /* xor.b r1.y,r0.w,4: swap neighbours */
        UINT64_C(0xc046000601814001), /* ldl.u32 r1.z,l[r1.y],1 */
        UINT64_C(0x204cc00867890000), /* mov.u32 r2.x, low(DATA_VA) */
        UINT64_C(0x204cc00900000005), /* mov.u32 r2.y, high(DATA_VA) */
        UINT64_C(0x200cc00a000000d4), /* mov.u32 r2.z,r53.x */
        UINT64_C(0x5610000a2010000a), /* mul.u24 r2.z,r2.z,16 */
        UINT64_C(0x42100008000a0008), /* add.u r2.x,r2.x,r2.z */
        UINT64_C(0x4210000800030008), /* add.u r2.x,r2.x,r0.w */
        UINT64_C(0xc0c611000180000c), /* stg.u32 g[r2.x],r1.z,1 */
        END,
    };
    CHECK(DATA_VA == UINT64_C(0x567890000)); /* Independent fixed-word address. */
    program(f, code, sizeof(code) / sizeof(code[0]));
}

static void shared_load_exchange(void)
{
    Fixture *f = fixture();
    const uint32_t local[] = { 4, 1, 1 }, groups[] = { 2, 1, 1 };
    shape(f, local, groups, 1);
    shared_exchange_program(f);
    AdrenoSPResult r;
    CHECK(dispatch(f, &r) == ADRENO_SP_COMPLETE);
    CHECK(r.groups_completed == 2 && r.invocations_completed == 8);
    CHECK(r.instructions == 128 && r.barriers == 2);
    CHECK(r.local_stores == 8 && r.local_bytes_written == 32);
    CHECK(r.global_stores == 8 && r.global_bytes_written == 32);
    CHECK(!r.global_loads && !r.global_bytes_read && !f->data_reads);
    CHECK(f->reads == 1 && f->data_writes == 8 && f->completed == 2);
    for (unsigned g = 0; g < 2; g++) {
        for (unsigned i = 0; i < 4; i++) {
            unsigned result = g + (i ^ 1) + 1;
            const AdrenoIR3State *s = &f->group[g].fibers[i];
            const uint8_t *local_slot = f->group[g].ram + GUARD + i * 4;
            CHECK(s->r[6] == result && s->barrier_generation == 1);
            CHECK(s->pc == 15 && s->executed == 16);
            CHECK(local_slot[0] == g + i + 1);
            CHECK(!local_slot[1] && !local_slot[2] && !local_slot[3]);
            CHECK(f->data_memory[g * 16 + i * 4] == result);
            CHECK(!f->data_memory[g * 16 + i * 4 + 1]);
            CHECK(!f->data_memory[g * 16 + i * 4 + 2]);
            CHECK(!f->data_memory[g * 16 + i * 4 + 3]);
            CHECK(!s->global_ops && !s->global_opaque);
        }
        CHECK(f->group[g].ram[GUARD + 16] == 0xa5);
    }
    for (unsigned i = 32; i < sizeof(f->data_memory); i++) {
        CHECK(f->data_memory[i] == 0xa5);
    }
    destroy(f);
    passed++;
}

static void shared_load_output_faults(void)
{
    const uint32_t local[] = { 4, 1, 1 }, one[] = { 1, 1, 1 };
    for (unsigned mode = 0; mode < 2; mode++) {
        Fixture *f = fixture();
        shape(f, local, one, 1);
        shared_exchange_program(f);
        /* Reject the first output, or retain one output plus a two-byte prefix. */
        f->data_permissions[mode ? 6 : 0] = 1;
        AdrenoSPResult r;
        CHECK(dispatch(f, &r) == ADRENO_SP_IR3_FAULT);
        CHECK(r.ir3_status == ADRENO_IR3_GLOBAL_FAULT && r.fault_write);
        CHECK(!r.groups_completed && !f->completed && f->finishes == 1);
        CHECK(r.invocations_completed == mode && r.fault_fiber == mode);
        CHECK(r.fault_pc == 14 && r.fault_instruction == UINT64_C(0xc0c611000180000c));
        CHECK(r.fault_address == DATA_VA + (mode ? 6 : 0));
        CHECK(r.fault_bytes_completed == (mode ? 2 : 0));
        CHECK(r.instructions == (mode ? 42 : 32) && r.barriers == 1);
        CHECK(r.local_stores == 4 && r.local_bytes_written == 16);
        CHECK(r.global_stores == mode && r.global_bytes_written == (mode ? 6 : 0));
        CHECK(!r.global_loads && !f->data_reads && f->data_writes == mode + 1);
        CHECK(f->group[0].fibers[mode].r[6] == (mode ? 1 : 2));
        for (unsigned i = 0; i < 4; i++) {
            CHECK(f->group[0].ram[GUARD + i * 4] == i + 1);
            CHECK(!f->group[0].fibers[i].global_ops);
        }
        if (mode) {
            CHECK(!memcmp(f->data_memory, "\x02\x00\x00\x00\x01\x00", 6));
        }
        for (unsigned i = mode ? 6 : 0; i < sizeof(f->data_memory); i++) {
            CHECK(f->data_memory[i] == 0xa5);
        }
        destroy(f);
    }
    passed++;
}

/*
 * Lane 0 initializes each workgroup through STL, not caller-populated RAM.
 * Every lane returns its old ticket, then reads the final value after BAR.G.
 */
static void local_atomic_program(Fixture *f)
{
    static const uint64_t code[] = {
        UINT64_C(0x200cc003000000d4), /* mov.u32 r0.w,r53.x (group x) */
        UINT64_C(0x5610000320100003), /* mul.u24 r0.w,r0.w,16 */
        UINT64_C(0x4210000320070003), /* add.u r0.w,r0.w,7 */
        UINT64_C(0x204cc00500000000), /* mov.u32 r1.y,0 */
        UINT64_C(0x42b400f820000000), /* cmps.s.eq p0.x,r0.x,0 */
        UINT64_C(0x0090000000000002), /* br !p0.x,+2 (only lane 0 reaches STL) */
        UINT64_C(0xc1060b0001800006), /* stl.u32 l[r1.y],r0.w,1 */
        UINT64_C(0xf042000000000000), /* bar.g */
        UINT64_C(0x204cc00600000001), /* mov.u32 r1.z,1 */
        UINT64_C(0xc406000706014001), /* atomic.add.untyped.1d.u32.1.l r1.w,l[r1.y],r1.z */
        UINT64_C(0xf042000000000000), /* bar.g */
        UINT64_C(0xc046000801814001), /* ldl.u32 r2.x,l[r1.y],1 */
        UINT64_C(0x204cc00a67890000), /* mov.u32 r2.z, low(DATA_VA) */
        UINT64_C(0x204cc00b00000005), /* mov.u32 r2.w, high(DATA_VA) */
        UINT64_C(0x200cc00c000000d4), /* mov.u32 r3.x,r53.x */
        UINT64_C(0x5610000c2020000c), /* mul.u24 r3.x,r3.x,32 */
        UINT64_C(0x4210000a000c000a), /* add.u r2.z,r2.z,r3.x */
        UINT64_C(0x5610000c20080000), /* mul.u24 r3.x,r0.x,8 */
        UINT64_C(0x4210000a000c000a), /* add.u r2.z,r2.z,r3.x */
        UINT64_C(0xc0c615000280000e), /* stg.u32 g[r2.z],r1.w,2 (old, final) */
        UINT64_C(0x0300000000000000), /* end */
    };
    CHECK(DATA_VA == UINT64_C(0x567890000));
    wr(f, ADRENO_SP_CS_INSTRLEN, 2); /* 256-byte fetch includes the authored END. */
    program(f, code, sizeof(code) / sizeof(code[0]));
}

static uint32_t atomic_output_word(const uint8_t *p)
{
    return (uint32_t)p[0] | (uint32_t)p[1] << 8 |
           (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

static void local_atomic_tickets(void)
{
    Fixture *f = fixture();
    const uint32_t local[] = { 4, 1, 1 }, groups[] = { 2, 1, 1 };
    shape(f, local, groups, 1);
    local_atomic_program(f);
    AdrenoSPResult r;
    CHECK(dispatch(f, &r) == ADRENO_SP_COMPLETE);
    CHECK(r.groups_completed == 2 && r.invocations_completed == 8);
    CHECK(r.instructions == 162 && r.barriers == 4);
    CHECK(r.local_stores == 2 && r.local_bytes_written == 8);
    CHECK(!r.local_redirected_stores && r.global_stores == 8);
    CHECK(r.global_bytes_written == 64 && !r.global_loads && !r.global_bytes_read);
    CHECK(f->reads == 1 && f->fetch_bytes == 256 && f->data_writes == 8);
    CHECK(!f->data_reads && f->completed == 2);
    for (unsigned g = 0; g < 2; g++) {
        uint32_t initial = g ? 23 : 7;
        unsigned seen = 0;
        CHECK(atomic_output_word(f->group[g].ram + GUARD) == initial + 4);
        for (unsigned i = 0; i < 4; i++) {
            const AdrenoIR3State *s = &f->group[g].fibers[i];
            uint32_t ticket = atomic_output_word(f->data_memory + g * 32 + i * 8);
            CHECK(ticket >= initial && ticket < initial + 4);
            CHECK(!(seen & (1U << (ticket - initial))));
            seen |= 1U << (ticket - initial);
            CHECK(atomic_output_word(f->data_memory + g * 32 + i * 8 + 4) ==
                  initial + 4);
            CHECK(s->r[7] == ticket && s->r[8] == initial + 4);
            CHECK(s->barrier_generation == 2 && s->pc == 20);
            CHECK(s->executed == (i ? 20 : 21));
            CHECK(s->local_store_instructions == (i ? 0 : 1));
            CHECK(s->local_bytes_written == (i ? 0 : 4));
            CHECK(!s->global_ops && !s->global_opaque);
        }
        CHECK(seen == 15);
        for (unsigned i = 4; i < SHARED; i++) {
            CHECK(f->group[g].ram[GUARD + i] == 0xa5);
        }
    }
    for (unsigned i = 64; i < sizeof(f->data_memory); i++) {
        CHECK(f->data_memory[i] == 0xa5);
    }
    destroy(f);
    passed++;
}

static void local_atomic_output_faults(void)
{
    const uint32_t local[] = { 4, 1, 1 }, one[] = { 1, 1, 1 };
    for (unsigned mode = 0; mode < 2; mode++) {
        Fixture *f = fixture();
        shape(f, local, one, 1);
        local_atomic_program(f);
        /* Reject all first output, or retain one ticket pair plus next old value. */
        f->data_permissions[mode ? 12 : 0] = 1;
        AdrenoSPResult r;
        CHECK(dispatch(f, &r) == ADRENO_SP_IR3_FAULT);
        CHECK(r.ir3_status == ADRENO_IR3_GLOBAL_FAULT && r.fault_write);
        CHECK(!r.groups_completed && !f->completed && f->finishes == 1);
        CHECK(r.invocations_completed == mode && r.fault_fiber == mode);
        CHECK(r.fault_pc == 19 && r.fault_instruction == UINT64_C(0xc0c615000280000e));
        CHECK(r.fault_address == DATA_VA + (mode ? 12 : 0));
        CHECK(r.fault_bytes_completed == (mode ? 4 : 0));
        CHECK(r.instructions == (mode ? 59 : 49) && r.barriers == 2);
        CHECK(r.local_stores == 1 && r.local_bytes_written == 4);
        CHECK(r.global_stores == mode && r.global_bytes_written == (mode ? 12 : 0));
        CHECK(!r.global_loads && !f->data_reads && f->data_writes == mode + 1);
        CHECK(atomic_output_word(f->group[0].ram + GUARD) == 11);
        unsigned seen = 0;
        for (unsigned i = 0; i < 4; i++) {
            const AdrenoIR3State *s = &f->group[0].fibers[i];
            CHECK(s->r[7] >= 7 && s->r[7] < 11 && s->barrier_generation == 2);
            CHECK(!(seen & (1U << (s->r[7] - 7))));
            seen |= 1U << (s->r[7] - 7);
            CHECK(!s->global_ops && !s->global_opaque);
        }
        CHECK(seen == 15); /* All RMWs committed before the first output attempt. */
        if (mode) {
            CHECK(atomic_output_word(f->data_memory) == f->group[0].fibers[0].r[7]);
            CHECK(atomic_output_word(f->data_memory + 4) == 11);
            CHECK(atomic_output_word(f->data_memory + 8) == f->group[0].fibers[1].r[7]);
        }
        for (unsigned i = mode ? 12 : 0; i < sizeof(f->data_memory); i++) {
            CHECK(f->data_memory[i] == 0xa5);
        }
        for (unsigned i = 4; i < SHARED; i++) {
            CHECK(f->group[0].ram[GUARD + i] == 0xa5);
        }
        destroy(f);
    }
    passed++;
}

int main(int argc, char **argv)
{
    CHECK(argc == 1 || argc == 2);
    general_compute();
    three_dimensional_inputs();
    memory_and_config_faults();
    unsupported_shaders();
    global_memory_dispatch();
    global_dma_faults();
    budget_and_barrier_faults();
    single_wave_scalar_dispatch();
    scalar_scope_and_budget_faults();
    register_footprint_dispatch();
    shared_load_exchange();
    shared_load_output_faults();
    local_atomic_tickets();
    local_atomic_output_faults();
    if (argc == 2) {
        original_zap(argv[1]);
    }
    printf("SP/HLSQ compute: %u groups passed; real register shapes, guest VA "
           "reads, persistent results and bounded faults\n", passed);
    return 0;
}
