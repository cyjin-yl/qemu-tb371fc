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


static void ldib_put_word(Fixture *f, unsigned offset, uint32_t value)
{
    CHECK(offset + 4 <= sizeof(f->data_memory));
    for (unsigned i = 0; i < 4; i++) {
        f->data_memory[offset + i] = value >> (8 * i);
    }
}

static void ldib_buffer_descriptor(Fixture *f, unsigned format,
                                   unsigned start, unsigned elements)
{
    /* Mesa fdl6_buffer_view_init: a plain linear 64-byte BUFFER descriptor. */
    memset(f->data_memory, 0, 64);
    ldib_put_word(f, 0, (format << 22) | 0xa880);
    ldib_put_word(f, 4, elements);
    ldib_put_word(f, 8, 0x80000010 | (start << 16));
    ldib_put_word(f, 16, (uint32_t)(DATA_VA + 64));
    ldib_put_word(f, 20, (DATA_VA + 64) >> 32);
    wr(f, ADRENO_SP_CS_CONFIG, 0x104);
    wr(f, ADRENO_SP_CS_BINDLESS_BASE, (uint32_t)DATA_VA | 3);
    wr(f, ADRENO_SP_CS_BINDLESS_BASE + 1, DATA_VA >> 32);
}

static void ldib_buffer_program(Fixture *f)
{
    static const uint64_t code[] = {
        UINT64_C(0x200cc004000000d4), /* mov.u32 r1.x,r53.x: group x */
        UINT64_C(0x5610000420040004), /* mul.u24 r1.x,r1.x,4 */
        UINT64_C(0x4210000420010004), /* add.u r1.x,r1.x,1: DWORD coordinate */
        UINT64_C(0xc026000804619100), /* ldib.b.untyped.1d.u32.2 r2.x,r1.x,0 */
        UINT64_C(0x4210000820010008), /* add.u r2.x,r2.x,1 */
        UINT64_C(0x204cc00c67890060), /* mov.u32 r3.x,low(DATA_VA+96) */
        UINT64_C(0x204cc00d00000005), /* mov.u32 r3.y,high(DATA_VA) */
        UINT64_C(0x200cc00e000000d4), /* mov.u32 r3.z,r53.x */
        UINT64_C(0x5610000e2008000e), /* mul.u24 r3.z,r3.z,8 */
        UINT64_C(0x4210000c000e000c), /* add.u r3.x,r3.x,r3.z */
        UINT64_C(0xc0c6190002800010), /* stg.u32 g[r3.x],r2.x,2 */
        END,
    };
    CHECK(DATA_VA == UINT64_C(0x567890000));
    program(f, code, sizeof(code) / sizeof(code[0]));
    ldib_buffer_descriptor(f, 0x4b, 1, 7);
    for (unsigned i = 0; i < 8; i++) {
        ldib_put_word(f, 64 + i * 4, 0x11223340 + i * 0x11);
    }
    memset(f->data_permissions, 1, 96); /* Descriptor and data are read-only. */
}

static void bindless_buffer_load_dispatch(void)
{
    Fixture *f = fixture();
    const uint32_t one[] = { 1, 1, 1 }, two[] = { 2, 1, 1 };
    shape(f, one, two, 1);
    ldib_buffer_program(f);
    uint8_t original[96];
    memcpy(original, f->data_memory, sizeof(original));
    AdrenoSPResult r;
    CHECK(dispatch(f, &r) == ADRENO_SP_COMPLETE);
    CHECK(r.groups_completed == 2 && r.invocations_completed == 2);
    CHECK(r.instructions == 24 && r.global_loads == 2 && r.global_stores == 2);
    CHECK(r.global_bytes_read == 16 && r.global_bytes_written == 16);
    CHECK(f->data_reads == 4 && f->data_writes == 2);
    CHECK(!memcmp(f->data_memory, original, sizeof(original)));
    CHECK(!memcmp(f->data_memory + 96,
          "\x63\x33\x22\x11\x73\x33\x22\x11"
          "\xa7\x33\x22\x11\xb7\x33\x22\x11", 16));
    for (unsigned i = 112; i < sizeof(f->data_memory); i++) {
        CHECK(f->data_memory[i] == 0xa5);
    }
    for (unsigned g = 0; g < 2; g++) {
        const AdrenoIR3State *s = &f->group[g].fibers[0];
        CHECK(s->global_load_instructions == 1 && s->global_bytes_read == 8);
        CHECK(!s->ibo_ops && !s->ibo_opaque && !s->global_ops && !s->global_opaque);
    }
    CHECK(!r.local_stores && !r.local_bytes_written && !r.barriers);
    destroy(f);
    passed++;
}

static void bindless_buffer_load_scope_and_store_contract(void)
{
    const uint32_t one[] = { 1, 1, 1 };
    for (unsigned mode = 0; mode < 14; mode++) {
        Fixture *f = fixture();
        shape(f, one, one, 1);
        ldib_buffer_program(f);
        AdrenoIR3Status wanted = ADRENO_IR3_UNSUPPORTED;
        unsigned reads = 1;
        uint64_t address = DATA_VA;
        switch (mode) {
        case 0: wr(f, ADRENO_SP_CS_CONFIG, 0x100); reads = 0; address = 0; break;
        case 1:
            wr(f, ADRENO_SP_CS_BINDLESS_BASE, (uint32_t)DATA_VA | 1);
            reads = 0; address = 0; break;
        case 2:
            wr(f, ADRENO_SP_CS_BINDLESS_BASE, 0xffffffe3);
            wr(f, ADRENO_SP_CS_BINDLESS_BASE + 1, 0xffffffff);
            reads = 0; address = UINT64_MAX - 31;
            wanted = ADRENO_IR3_BAD_MEMORY; break;
        case 3: ldib_put_word(f, 0, (0x18U << 22) | 0xa880); break; /* R16 */
        case 4: ldib_put_word(f, 8, 0x40010010); break; /* not a BUFFER */
        case 5: ldib_put_word(f, 24, 1); break; /* extra descriptor state */
        case 6:
            ldib_put_word(f, 4, 2); address = DATA_VA + 72;
            wanted = ADRENO_IR3_BAD_MEMORY; break;
        case 7:
            ldib_put_word(f, 4, 0); address = DATA_VA + 72;
            wanted = ADRENO_IR3_BAD_MEMORY; break;
        case 8: f->data_permissions[20] = 0; wanted = ADRENO_IR3_GLOBAL_FAULT; break;
        case 9: f->report_data_read_permission = false; wanted = ADRENO_IR3_GLOBAL_FAULT; break;
        case 10:
            f->present[ADRENO_SP_CS_BINDLESS_BASE + 1] = false;
            reads = 0; address = 0; wanted = ADRENO_IR3_GLOBAL_FAULT; break;
        case 11:
            wr(f, ADRENO_SP_CS_BINDLESS_BASE, (uint32_t)DATA_VA + 0x1003);
            address = DATA_VA + 0x1000; wanted = ADRENO_IR3_GLOBAL_FAULT; break;
        case 12:
            f->data_permissions[72] = 2; reads = 2; address = DATA_VA + 72;
            wanted = ADRENO_IR3_GLOBAL_FAULT; break;
        case 13:
            wr(f, ADRENO_SP_CS_CTRL0, 0x80000100); /* Eight full GPR scalars. */
            reads = 0; address = 0; wanted = ADRENO_IR3_BAD_REGISTER; break;
        }
        uint8_t original[128];
        memcpy(original, f->data_memory, sizeof(original));
        AdrenoSPResult r;
        CHECK(dispatch(f, &r) == ADRENO_SP_IR3_FAULT);
        CHECK(r.ir3_status == wanted && r.fault_pc == 3 && r.instructions == 3);
        CHECK(!r.fault_write && !r.fault_bytes_completed && r.fault_address == address);
        CHECK(!r.groups_completed && !r.invocations_completed && f->finishes == 1);
        CHECK(!r.global_loads && !r.global_stores && !r.global_bytes_read);
        CHECK(!r.global_bytes_written && f->data_reads == reads && !f->data_writes);
        CHECK(f->group[0].fibers[0].r[8] == 0x1234f00d);
        CHECK(f->group[0].fibers[0].r[9] == 0x1234f00d);
        CHECK(!memcmp(f->data_memory, original, sizeof(original)));
        if (mode == 10) {
            CHECK(r.fault_register == ADRENO_SP_CS_BINDLESS_BASE + 1);
        }
        destroy(f);
    }

    /* The private shared resolver must not narrow or relabel existing STIB. */
    for (unsigned mode = 0; mode < 6; mode++) {
        Fixture *f = fixture();
        shape(f, one, one, 1);
        const uint64_t code[] = { UINT64_C(0xc026000300674100), END };
        program(f, code, 2);
        wr(f, ADRENO_SP_HLSQ_CS_CNTL0, 0xfcfcfcfc);
        ldib_buffer_descriptor(f, 0x18, 2, 14);
        memset(f->data_permissions, 1, 64);
        memset(f->data_permissions + 64, 2, 64); /* C owner write-only region. */
        f->group[0].fibers[0].r[0] = 1;
        f->group[0].fibers[0].r[3] = 0xdecafbad;
        if (mode == 1) {
            ldib_put_word(f, 24, 1); /* Descriptor rejection remains read intent. */
        } else if (mode == 2) {
            ldib_put_word(f, 4, 2); /* R16 length four bytes; offset is still four. */
        } else if (mode == 3) {
            f->data_permissions[20] = 0;
        } else if (mode == 4) {
            f->data_permissions[72] = 1;
        } else if (mode == 5) {
            f->data_permissions[74] = 1;
        }
        AdrenoSPResult r;
        CHECK(dispatch(f, &r) == (mode ? ADRENO_SP_IR3_FAULT : ADRENO_SP_COMPLETE));
        CHECK(f->data_reads == 1 && f->data_writes == (!mode || mode >= 4));
        CHECK(!r.global_loads && !r.global_bytes_read);
        CHECK(r.global_bytes_written == (!mode ? 4 : mode == 5 ? 2 : 0));
        if (!mode) {
            CHECK(r.global_stores == 1 && r.instructions == 2);
            CHECK(!memcmp(f->data_memory + 72, "\xad\xfb\xca\xde", 4));
        } else {
            bool write = mode == 2 || mode >= 4;
            CHECK(!r.groups_completed && !r.invocations_completed && !r.instructions);
            CHECK(r.ir3_status == (mode == 1 ? ADRENO_IR3_UNSUPPORTED :
                  mode == 2 ? ADRENO_IR3_BAD_MEMORY : ADRENO_IR3_GLOBAL_FAULT));
            CHECK(r.fault_write == write && r.fault_bytes_completed == (mode == 5 ? 2 : 0));
            CHECK(r.fault_address == DATA_VA + (write ? mode == 5 ? 74 : 72 : 0));
            CHECK(!r.global_stores);
            CHECK(f->data_memory[72] == (mode == 5 ? 0xad : 0xa5));
            CHECK(f->data_memory[73] == (mode == 5 ? 0xfb : 0xa5));
            CHECK(f->data_memory[74] == 0xa5);
        }
        destroy(f);
    }
    passed++;
}

static void bindless_buffer_read_fault_prefix(void)
{
    const uint32_t one[] = { 1, 1, 1 }, two[] = { 2, 1, 1 };
    for (unsigned mode = 0; mode < 2; mode++) {
        Fixture *f = fixture();
        shape(f, one, two, 1);
        ldib_buffer_program(f);
        /* Group zero completes; group one's read fails before/after four bytes. */
        f->data_permissions[mode ? 92 : 88] = 2;
        uint8_t original[96];
        memcpy(original, f->data_memory, sizeof(original));
        AdrenoSPResult r;
        CHECK(dispatch(f, &r) == ADRENO_SP_IR3_FAULT);
        CHECK(r.ir3_status == ADRENO_IR3_GLOBAL_FAULT && r.fault_group[0] == 1);
        CHECK(r.fault_pc == 3 && r.fault_fiber == 0 && r.instructions == 15);
        CHECK(r.groups_completed == 1 && r.invocations_completed == 1);
        CHECK(r.groups_started == 2 && r.invocations_started == 2 && f->finishes == 2);
        CHECK(r.global_loads == 1 && r.global_bytes_read == 8);
        CHECK(r.global_stores == 1 && r.global_bytes_written == 8);
        CHECK(r.fault_address == DATA_VA + 88 && !r.fault_write);
        CHECK(!r.fault_bytes_completed); /* No exact read-prefix ABI exists. */
        CHECK(f->data_reads == 4 && f->data_writes == 1);
        CHECK(!memcmp(f->data_memory, original, sizeof(original)));
        CHECK(!memcmp(f->data_memory + 96, "\x63\x33\x22\x11\x73\x33\x22\x11", 8));
        for (unsigned i = 104; i < sizeof(f->data_memory); i++) {
            CHECK(f->data_memory[i] == 0xa5);
        }
        AdrenoIR3State *s = &f->group[1].fibers[0];
        CHECK(s->r[4] == 5 && s->r[8] == 0x1234f00d && s->r[9] == 0x1234f00d);
        CHECK(!s->global_load_instructions && !s->global_bytes_read);
        CHECK(!s->ibo_ops && !s->global_ops && !f->group[1].completed);
        CHECK(adreno_ir3_step(s, UINT64_C(0xc026000804619100), 12) ==
              ADRENO_IR3_GLOBAL_FAULT);
        CHECK(f->data_reads == 4 && f->data_writes == 1);
        destroy(f);
    }
    passed++;
}


/* U16 STIB uses the existing byte-range resolver, with no new descriptor forms. */
static void bindless_half_store_views(void)
{
    static const uint64_t stores[] = {
        UINT64_C(0xc024000500674100), UINT64_C(0xc024000500675100),
        UINT64_C(0xc024000500676100), UINT64_C(0xc024000500677100),
    }; /* half5..8 and full0 occupy different merged storage. */
    static const uint16_t values[] = { 0x1234, 0x8000, 0xffff, 0x00ab };
    static const uint8_t wanted[] = { 0x34, 0x12, 0x00, 0x80, 0xff, 0xff, 0xab, 0x00 };
    const uint32_t one[] = { 1, 1, 1 };
    for (unsigned merged = 0; merged < 2; merged++) {
        for (unsigned format = 0; format < 2; format++) {
            for (unsigned n = 1; n <= 4; n++) {
                Fixture *f = fixture();
                shape(f, one, one, 1);
                const uint64_t code[] = { stores[n - 1], END };
                program(f, code, 2);
                wr(f, ADRENO_SP_CS_CTRL0, merged ? 0x80001000 : 0x1010);
                wr(f, ADRENO_SP_HLSQ_CS_CNTL0, 0xfcfcfcfc);
                /* R16: start=6 bytes, size=14; R32: start=8, size=12/16. */
                ldib_buffer_descriptor(f, format ? 0x4b : 0x18, format ? 2 : 3,
                                       format ? (n == 3 ? 3 : 4) : 7);
                memset(f->data_permissions, 1, 64);
                memset(f->data_permissions + 64, 2, 64); /* C owner write-only. */
                AdrenoIR3State *s = &f->group[0].fibers[0];
                adreno_ir3_init(s, NULL, 0, merged);
                s->r[0] = 3;
                s->r[5] = 0xf00dbeef;
                for (unsigned i = 0; i < 4; i++) {
                    CHECK(adreno_ir3_reg_write(s, 5 + i, true, values[i]));
                }
                uint32_t before_r[ADRENO_IR3_GPRS];
                uint16_t before_h[ADRENO_IR3_GPRS];
                uint8_t descriptor[64];
                memcpy(before_r, s->r, sizeof(before_r));
                memcpy(before_h, s->h, sizeof(before_h));
                memcpy(descriptor, f->data_memory, sizeof(descriptor));
                AdrenoSPResult r;
                CHECK(dispatch(f, &r) == ADRENO_SP_COMPLETE);
                unsigned start = format ? 78 : 76; /* Descriptor start + full0*2. */
                CHECK(r.config.merged_regs == !!merged && r.instructions == 2);
                CHECK(r.groups_completed == 1 && r.invocations_completed == 1);
                CHECK(f->finishes == 1 && f->data_reads == 1 && f->data_writes == 1);
                CHECK(r.global_stores == 1 && r.global_bytes_written == n * 2);
                CHECK(!r.global_loads && !r.global_bytes_read && !r.local_stores &&
                      !r.local_bytes_written && !r.barriers);
                CHECK(!memcmp(descriptor, f->data_memory, sizeof(descriptor)));
                for (unsigned i = 64; i < sizeof(f->data_memory); i++) {
                    CHECK(f->data_memory[i] ==
                          (i >= start && i < start + n * 2 ? wanted[i - start] : 0xa5));
                }
                CHECK(!memcmp(s->r, before_r, sizeof(before_r)));
                CHECK(!memcmp(s->h, before_h, sizeof(before_h)));
                CHECK(!s->ibo_ops && !s->global_ops && !s->ibo_opaque && !s->global_opaque);
                destroy(f);
            }
        }
    }
    passed++;
}

static void bindless_half_store_descriptor_and_write_faults(void)
{
    static const uint16_t values[] = { 0x1234, 0x8000, 0xffff, 0x00ab };
    static const uint8_t wanted[] = { 0x34, 0x12, 0x00, 0x80, 0xff, 0xff, 0xab, 0x00 };
    const uint32_t one[] = { 1, 1, 1 };
    const uint64_t code[] = { UINT64_C(0xc024000500677100), END };
    for (unsigned mode = 0; mode < 9; mode++) {
        Fixture *f = fixture();
        shape(f, one, one, 1);
        program(f, code, 2);
        wr(f, ADRENO_SP_HLSQ_CS_CNTL0, 0xfcfcfcfc);
        ldib_buffer_descriptor(f, 0x18, 3, 7); /* Eight bytes at DATA_VA+76 fit exactly. */
        AdrenoIR3State *s = &f->group[0].fibers[0];
        adreno_ir3_init(s, NULL, 0, true);
        s->r[0] = 3;
        for (unsigned i = 0; i < 4; i++) {
            CHECK(adreno_ir3_reg_write(s, 5 + i, true, values[i]));
        }
        AdrenoIR3Status status = ADRENO_IR3_GLOBAL_FAULT;
        uint64_t address = DATA_VA;
        bool write = false;
        unsigned prefix = 0;
        switch (mode) {
        case 0: ldib_put_word(f, 24, 1); status = ADRENO_IR3_UNSUPPORTED; break;
        case 1:
            ldib_put_word(f, 0, (0x19U << 22) | 0xa880);
            status = ADRENO_IR3_UNSUPPORTED;
            break;
        case 2: ldib_put_word(f, 4, 6); status = ADRENO_IR3_BAD_MEMORY; break;
        case 3: ldib_put_word(f, 4, 0); status = ADRENO_IR3_BAD_MEMORY; break;
        case 4: f->data_permissions[20] = 0; break;
        case 5: f->data_permissions[76] = 1; break;
        case 6: f->data_permissions[79] = 1; prefix = 3; break;
        case 7: f->report_data_read_permission = false; break;
        case 8:
            wr(f, ADRENO_SP_CS_CTRL0, 0x80000080); /* half5..7 fit, half8 does not. */
            status = ADRENO_IR3_BAD_REGISTER;
            address = 0;
            break;
        }
        if (mode == 2 || mode == 3 || mode == 5 || mode == 6) {
            write = true;
            address = DATA_VA + 76 + prefix;
        }
        uint8_t original[sizeof(f->data_memory)];
        uint32_t before_r[ADRENO_IR3_GPRS];
        memcpy(original, f->data_memory, sizeof(original));
        memcpy(before_r, s->r, sizeof(before_r));
        AdrenoSPResult r;
        CHECK(dispatch(f, &r) == ADRENO_SP_IR3_FAULT);
        CHECK(r.ir3_status == status && r.fault_pc == 0 && r.fault_instruction == code[0]);
        CHECK(r.fault_address == address && r.fault_write == write);
        CHECK(r.fault_bytes_completed == prefix && r.global_bytes_written == prefix);
        CHECK(!r.instructions && !r.global_stores && !r.global_loads && !r.global_bytes_read);
        CHECK(!r.groups_completed && !r.invocations_completed && f->finishes == 1);
        CHECK(f->data_reads == (mode != 8) && f->data_writes == (mode == 5 || mode == 6));
        CHECK(!memcmp(s->r, before_r, sizeof(before_r)));
        for (unsigned i = 0; i < sizeof(f->data_memory); i++) {
            CHECK(f->data_memory[i] ==
                  (i >= 76 && i < 76 + prefix ? wanted[i - 76] : original[i]));
        }
        CHECK(!s->ibo_ops && !s->global_ops && !f->group[0].completed);
        destroy(f);
    }
    passed++;
}

static void bindless_half_store_composed_group_prefix(void)
{
    const uint32_t one[] = { 1, 1, 1 }, two[] = { 2, 1, 1 };
    static const uint64_t code[] = {
        UINT64_C(0x200cc004000000d4), /* mov.u32 r1.x,r53.x: group */
        UINT64_C(0x5610000420040004), /* mul.u24 r1.x,r1.x,4: DWORD input coordinate */
        UINT64_C(0xc02600080461b100), /* ldib.b.untyped.1d.u32.4 r2.x,r1.x,0 */
        UINT64_C(0x4210000820010008), /* add.u r2.x,r2.x,1: first component only */
        UINT64_C(0x200c801800000008), /* cov.u32u16 hr6.x,r2.x */
        UINT64_C(0x200c801900000009), /* cov.u32u16 hr6.y,r2.y */
        UINT64_C(0x200c801a0000000a), /* cov.u32u16 hr6.z,r2.z */
        UINT64_C(0x200c801b0000000b), /* cov.u32u16 hr6.w,r2.w */
        UINT64_C(0x4210000420100004), /* add.u r1.x,r1.x,16: halfword output coordinate */
        UINT64_C(0xc024001804677100), /* stib.b.untyped.1d.u16.4 hr6.x,r1.x,0 */
        END,
    };
    static const uint8_t wanted[] = {
        0x41, 0x33, 0x51, 0x33, 0x62, 0x33, 0x73, 0x33,
        0x85, 0x33, 0x95, 0x33, 0xa6, 0x33, 0xb7, 0x33,
    };
    for (unsigned mode = 0; mode < 4; mode++) {
        Fixture *f = fixture();
        shape(f, one, two, 1);
        program(f, code, sizeof(code) / sizeof(code[0]));
        ldib_buffer_descriptor(f, 0x4b, 0, 16);
        for (unsigned i = 0; i < 8; i++) {
            ldib_put_word(f, 64 + i * 4, 0x11223340 + i * 0x11);
        }
        memset(f->data_permissions, 1, 96);
        memset(f->data_permissions + 96, 2, 32);
        unsigned prefix = mode == 0 ? 8 : mode == 1 ? 0 : mode == 2 ? 3 : 4;
        if (mode) {
            f->data_permissions[104 + prefix] = 1;
        }
        uint8_t original[96];
        memcpy(original, f->data_memory, sizeof(original));
        AdrenoSPResult r;
        CHECK(dispatch(f, &r) == (mode ? ADRENO_SP_IR3_FAULT : ADRENO_SP_COMPLETE));
        CHECK(r.groups_started == 2 && r.invocations_started == 2 && f->finishes == 2);
        CHECK(r.groups_completed == (mode ? 1 : 2) && r.invocations_completed == r.groups_completed);
        CHECK(r.instructions == (mode ? 20 : 22));
        CHECK(r.global_loads == 2 && r.global_bytes_read == 32);
        CHECK(r.global_stores == (mode ? 1 : 2) && r.global_bytes_written == 8 + prefix);
        CHECK(f->data_reads == 6 && f->data_writes == 2);
        CHECK(!memcmp(f->data_memory, original, sizeof(original)));
        CHECK(!memcmp(f->data_memory + 96, wanted, 8 + prefix));
        for (unsigned i = 104 + prefix; i < sizeof(f->data_memory); i++) {
            CHECK(f->data_memory[i] == 0xa5);
        }
        for (unsigned g = 0; g < 2; g++) {
            const AdrenoIR3State *s = &f->group[g].fibers[0];
            /* half24..27 are r12/r13; full4 and load results r8..11 survive. */
            CHECK(s->r[4] == 16 + g * 4);
            CHECK(s->r[8] == 0x11223341 + g * 0x44);
            CHECK(s->r[9] == 0x11223351 + g * 0x44);
            CHECK(s->r[10] == 0x11223362 + g * 0x44);
            CHECK(s->r[11] == 0x11223373 + g * 0x44);
            CHECK(s->r[12] == (g ? 0x33953385 : 0x33513341));
            CHECK(s->r[13] == (g ? 0x33b733a6 : 0x33733362));
            CHECK(!s->ibo_ops && !s->global_ops && !s->ibo_opaque && !s->global_opaque);
        }
        if (mode) {
            AdrenoIR3State *s = &f->group[1].fibers[0];
            CHECK(r.ir3_status == ADRENO_IR3_GLOBAL_FAULT && r.fault_group[0] == 1);
            CHECK(r.fault_fiber == 0 && r.fault_pc == 9 && r.fault_instruction == code[9]);
            CHECK(r.fault_write && r.fault_address == DATA_VA + 104 + prefix);
            CHECK(r.fault_bytes_completed == prefix && s->pc == 9 && s->executed == 9);
            CHECK(!s->global_store_instructions && s->global_bytes_written == prefix);
            CHECK(!f->group[1].completed);
            CHECK(adreno_ir3_step(s, code[9], sizeof(code) / sizeof(code[0])) ==
                  ADRENO_IR3_GLOBAL_FAULT);
            CHECK(f->data_reads == 6 && f->data_writes == 2);
        }
        destroy(f);
    }
    passed++;
}

/* U16 LDIB keeps the established plain R32 descriptor admission unchanged. */
static void bindless_half_load_views_and_banks(void)
{
    const uint32_t one[] = { 1, 1, 1 };
    static const uint64_t words[] = {
        UINT64_C(0xc024000502618100), UINT64_C(0xc024000502619101),
        UINT64_C(0xc02400050261a100), UINT64_C(0xc02400050261b101),
    }; /* half5..8, full2 coordinate: real merged-bank overlap. */
    static const uint16_t values[] = { 0x1234, 0x8000, 0xffff, 0x00ab };
    static const uint8_t raw[] = { 0x34, 0x12, 0x00, 0x80, 0xff, 0xff, 0xab, 0x00 };
    for (unsigned merged = 0; merged < 2; merged++) {
        for (unsigned n = 1; n <= 4; n++) {
            Fixture *f = fixture();
            shape(f, one, one, 1);
            wr(f, ADRENO_SP_CS_CTRL0, merged ? 0x80001000 : 0x1010);
            wr(f, ADRENO_SP_HLSQ_CS_CNTL0, 0xfcfcfcfc);
            const uint64_t code[] = { words[n - 1], END };
            program(f, code, 2);
            ldib_buffer_descriptor(f, 0x4b, 3, 4); /* R32 view: bytes 76..91. */
            memcpy(f->data_memory + 92 - n * 2, raw, n * 2);
            memset(f->data_permissions, 1, sizeof(f->data_permissions));
            AdrenoIR3State *s = &f->group[0].fibers[0];
            s->r[2] = 8 - n; /* Halfword offset reaches the exact view tail. */
            uint32_t wanted_r[ADRENO_IR3_GPRS];
            uint16_t wanted_h[ADRENO_IR3_GPRS];
            uint8_t original[128];
            memcpy(wanted_r, s->r, sizeof(wanted_r));
            memcpy(wanted_h, s->h, sizeof(wanted_h));
            memcpy(original, f->data_memory, sizeof(original));
            for (unsigned i = 0; i < n; i++) {
                unsigned h = 5 + i;
                if (merged) {
                    unsigned shift = (h & 1) * 16;
                    wanted_r[h / 2] = (wanted_r[h / 2] & ~(0xffffU << shift)) |
                                      ((uint32_t)values[i] << shift);
                } else {
                    wanted_h[h] = values[i];
                }
            }
            AdrenoSPResult r;
            CHECK(dispatch(f, &r) == ADRENO_SP_COMPLETE);
            CHECK(r.instructions == 2 && r.groups_completed == 1 &&
                  r.invocations_completed == 1 && f->finishes == 1);
            CHECK(r.global_loads == 1 && r.global_bytes_read == n * 2);
            CHECK(!r.global_stores && !r.global_bytes_written && !r.fault_write);
            CHECK(f->data_reads == 2 && !f->data_writes);
            CHECK(!memcmp(s->r, wanted_r, sizeof(wanted_r)));
            CHECK(!memcmp(s->h, wanted_h, sizeof(wanted_h)));
            CHECK(!memcmp(f->data_memory, original, sizeof(original)));
            CHECK(!s->ibo_ops && !s->global_ops && !s->ibo_opaque && !s->global_opaque);
            destroy(f);
        }
    }
    passed++;
}

static void bindless_half_load_scope_and_read_faults(void)
{
    const uint32_t one[] = { 1, 1, 1 };
    for (unsigned mode = 0; mode < 13; mode++) {
        Fixture *f = fixture();
        shape(f, one, one, 1);
        wr(f, ADRENO_SP_HLSQ_CS_CNTL0, 0xfcfcfcfc);
        uint64_t code[] = { UINT64_C(0xc02400050261b100), END };
        ldib_buffer_descriptor(f, 0x4b, 3, 4);
        memcpy(f->data_memory + 82, "\x34\x12\x00\x80\xff\xff\xab\x00", 8);
        f->group[0].fibers[0].r[2] = 3;
        AdrenoIR3Status wanted = ADRENO_IR3_UNSUPPORTED;
        uint64_t address = DATA_VA;
        unsigned reads = 1;
        switch (mode) {
        case 0: ldib_put_word(f, 0, (0x18U << 22) | 0xa880); break; /* R16 stays excluded. */
        case 1: ldib_put_word(f, 0, 0x4bU << 22); break; /* Unsupported attributes. */
        case 2: ldib_put_word(f, 24, 1); break;
        case 3: ldib_put_word(f, 8, 0x40030010); break;
        case 4:
            ldib_put_word(f, 4, 0); address = DATA_VA + 82;
            wanted = ADRENO_IR3_BAD_MEMORY; break;
        case 5:
            ldib_put_word(f, 4, 3); address = DATA_VA + 82;
            wanted = ADRENO_IR3_BAD_MEMORY; break;
        case 6: f->data_permissions[20] = 0; wanted = ADRENO_IR3_GLOBAL_FAULT; break;
        case 7: f->report_data_read_permission = false; wanted = ADRENO_IR3_GLOBAL_FAULT; break;
        case 8:
        case 9:
            f->data_permissions[mode == 8 ? 82 : 85] = 2;
            reads = 2; address = DATA_VA + 82; wanted = ADRENO_IR3_GLOBAL_FAULT; break;
        case 10:
            wr(f, ADRENO_SP_CS_CTRL0, 0x80000080); /* half5..8 exceeds eight halves. */
            reads = 0; address = 0; wanted = ADRENO_IR3_BAD_REGISTER; break;
        case 11:
            f->present[ADRENO_SP_CS_BINDLESS_BASE + 1] = false;
            reads = 0; address = 0; wanted = ADRENO_IR3_GLOBAL_FAULT; break;
        case 12:
            code[0] = UINT64_C(0xc0240005c061b100); /* Shared full coordinate stays excluded. */
            reads = 0; address = 0; wanted = ADRENO_IR3_BAD_REGISTER; break;
        }
        program(f, code, 2);
        uint32_t before_r[ADRENO_IR3_GPRS];
        uint16_t before_h[ADRENO_IR3_GPRS];
        uint8_t original[128];
        memcpy(before_r, f->group[0].fibers[0].r, sizeof(before_r));
        memcpy(before_h, f->group[0].fibers[0].h, sizeof(before_h));
        memcpy(original, f->data_memory, sizeof(original));
        AdrenoSPResult r;
        CHECK(dispatch(f, &r) == ADRENO_SP_IR3_FAULT);
        CHECK(r.ir3_status == wanted && !r.fault_pc && !r.instructions);
        CHECK(!r.fault_write && !r.fault_bytes_completed && r.fault_address == address);
        CHECK(!r.groups_completed && !r.invocations_completed && f->finishes == 1);
        CHECK(!r.global_loads && !r.global_bytes_read && !r.global_stores && !r.global_bytes_written);
        CHECK(f->data_reads == reads && !f->data_writes);
        CHECK(!memcmp(f->group[0].fibers[0].r, before_r, sizeof(before_r)));
        CHECK(!memcmp(f->group[0].fibers[0].h, before_h, sizeof(before_h)));
        CHECK(!memcmp(f->data_memory, original, sizeof(original)));
        if (mode == 11) {
            CHECK(r.fault_register == ADRENO_SP_CS_BINDLESS_BASE + 1);
        }
        destroy(f);
    }
    passed++;
}

static void bindless_half_load_composed_group_failure(void)
{
    const uint32_t one[] = { 1, 1, 1 }, two[] = { 2, 1, 1 };
    static const uint64_t code[] = {
        UINT64_C(0x200cc004000000d4), /* group x -> full4 */
        UINT64_C(0x5610000420040004), /* group * 4 halfword coordinate */
        UINT64_C(0xc02400200461b100), /* ldib.u16.4 half32..35,full4,descriptor0 */
        UINT64_C(0x2008c00800000020), /* cov.u16u32 full8,half32 */
        UINT64_C(0x2008c00900000021),
        UINT64_C(0x2008c00a00000022),
        UINT64_C(0x2008c00b00000023),
        UINT64_C(0x4210000820010008), /* Add to first component only. */
        UINT64_C(0x204cc00c67890060), /* full12/13 = DATA_VA + 96 */
        UINT64_C(0x204cc00d00000005),
        UINT64_C(0x200cc00e000000d4),
        UINT64_C(0x5610000e2010000e), /* group * 16 output bytes */
        UINT64_C(0x4210000c000e000c),
        UINT64_C(0xc0c6190004800010), /* stg.u32 full8..11 */
        END,
    };
    static const uint16_t values[] = {
        0x1234, 0x8000, 0xffff, 0x00ab, 0xfffe, 0x0010, 0x7fff, 0x8001,
    };
    static const uint8_t wanted[] = {
        0x35, 0x12, 0, 0, 0, 0x80, 0, 0, 0xff, 0xff, 0, 0, 0xab, 0, 0, 0,
        0xff, 0xff, 0, 0, 0x10, 0, 0, 0, 0xff, 0x7f, 0, 0, 1, 0x80, 0, 0,
    };
    CHECK(DATA_VA == UINT64_C(0x567890000));
    for (unsigned merged = 0; merged < 2; merged++) {
        for (unsigned mode = 0; mode < 4; mode++) {
            Fixture *f = fixture();
            shape(f, one, two, 1);
            wr(f, ADRENO_SP_CS_CTRL0, merged ? 0x80001000 : 0x1020);
            program(f, code, sizeof(code) / sizeof(code[0]));
            ldib_buffer_descriptor(f, 0x4b, 3, 4);
            for (unsigned i = 0; i < 8; i++) {
                f->data_memory[76 + i * 2] = values[i];
                f->data_memory[77 + i * 2] = values[i] >> 8;
            }
            memset(f->data_permissions, 1, 96);
            memset(f->data_permissions + 96, 2, 32);
            if (mode) {
                f->data_permissions[mode == 1 ? 84 : mode == 2 ? 87 : 88] = 2;
            }
            uint8_t original[96];
            memcpy(original, f->data_memory, sizeof(original));
            AdrenoSPResult r;
            CHECK(dispatch(f, &r) == (mode ? ADRENO_SP_IR3_FAULT : ADRENO_SP_COMPLETE));
            CHECK(r.groups_started == 2 && r.invocations_started == 2 && f->finishes == 2);
            CHECK(r.groups_completed == (mode ? 1 : 2) && r.invocations_completed == r.groups_completed);
            CHECK(r.instructions == (mode ? 17 : 30));
            CHECK(r.global_loads == (mode ? 1 : 2) && r.global_bytes_read == (mode ? 8 : 16));
            CHECK(r.global_stores == (mode ? 1 : 2) && r.global_bytes_written == (mode ? 16 : 32));
            CHECK(f->data_reads == 4 && f->data_writes == (mode ? 1 : 2));
            CHECK(!memcmp(f->data_memory, original, sizeof(original)));
            CHECK(!memcmp(f->data_memory + 96, wanted, mode ? 16 : 32));
            for (unsigned i = mode ? 112 : 128; i < sizeof(f->data_memory); i++) {
                CHECK(f->data_memory[i] == 0xa5);
            }
            for (unsigned g = 0; g < (mode ? 1U : 2U); g++) {
                const AdrenoIR3State *s = &f->group[g].fibers[0];
                CHECK(s->r[4] == g * 4 && s->r[8] == (uint32_t)values[g * 4] + 1);
                for (unsigned i = 0; i < 4; i++) {
                    uint32_t half;
                    CHECK(adreno_ir3_reg_read(s, 32 + i, true, &half));
                    CHECK(half == values[g * 4 + i]);
                    if (i) {
                        CHECK(s->r[8 + i] == values[g * 4 + i]);
                    }
                }
                CHECK(!s->ibo_ops && !s->global_ops && !s->ibo_opaque && !s->global_opaque);
            }
            if (mode) {
                AdrenoIR3State *s = &f->group[1].fibers[0];
                CHECK(r.ir3_status == ADRENO_IR3_GLOBAL_FAULT && r.fault_group[0] == 1);
                CHECK(r.fault_fiber == 0 && r.fault_pc == 2 && r.fault_instruction == code[2]);
                CHECK(!r.fault_write && r.fault_address == DATA_VA + 84);
                CHECK(!r.fault_bytes_completed && s->pc == 2 && s->executed == 2);
                CHECK(!s->global_load_instructions && !s->global_bytes_read);
                CHECK(s->r[4] == 4 && s->r[8] == 0x1234f00d && s->r[11] == 0x1234f00d);
                CHECK(s->r[16] == 0x1234f00d && s->r[17] == 0x1234f00d);
                CHECK(s->h[32] == 0xa1b2 && s->h[35] == 0xa1b2);
                CHECK(!s->ibo_ops && !s->global_ops && !s->ibo_opaque && !s->global_opaque);
                CHECK(!f->group[1].completed);
                CHECK(adreno_ir3_step(s, code[2], sizeof(code) / sizeof(code[0])) ==
                      ADRENO_IR3_GLOBAL_FAULT);
                CHECK(f->data_reads == 4 && f->data_writes == 1);
            }
            destroy(f);
        }
    }
    passed++;
}

/* Signed byte COVs consume low bytes of real U16 LDIB inputs, without byte loads. */
static void signed_byte_cov_dispatch(void)
{
    const uint32_t one[] = { 1, 1, 1 }, two[] = { 2, 1, 1 };
    static const uint64_t original_code[] = {
        UINT64_C(0x200cc004000000d4),
        UINT64_C(0x5610000420040004),
        UINT64_C(0xc02400200461b100), /* LDIB.U16 half32..35,full4,descriptor0 */
        UINT64_C(0x2019003000000020), /* U8 -> S16 half48,half32 */
        UINT64_C(0x2011400800000030), /* S16 -> S32 full8,half48 */
        UINT64_C(0x2019003100000021),
        UINT64_C(0x2011400900000031),
        UINT64_C(0x2019400a00000022), /* U8 -> S32 full10,half34 */
        UINT64_C(0x2019400b00000023),
        UINT64_C(0x204cc00c67890060), /* full12/13 = DATA_VA + 96 */
        UINT64_C(0x204cc00d00000005),
        UINT64_C(0x200cc00e000000d4),
        UINT64_C(0x5610000e2010000e),
        UINT64_C(0x4210000c000e000c),
        UINT64_C(0xc0c6190004800010),
        END,
    };
    static const uint16_t values[] = {
        0xa500, 0xff7f, 0x0080, 0xffff, 0xab01, 0xcdfe, 0x0180, 0x8001,
    };
    static const uint32_t results[] = {
        0, 127, 0xffffff80, 0xffffffff, 1, 0xfffffffe, 0xffffff80, 1,
    };
    static const uint8_t wanted[] = {
        0, 0, 0, 0, 0x7f, 0, 0, 0, 0x80, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff,
        1, 0, 0, 0, 0xfe, 0xff, 0xff, 0xff, 0x80, 0xff, 0xff, 0xff, 1, 0, 0, 0,
    };
    CHECK(DATA_VA == UINT64_C(0x567890000));
    CHECK(sizeof(original_code) / sizeof(original_code[0]) == 16);
    for (unsigned mode = 0; mode < 3; mode++) {
        bool merged = mode != 1, denied = mode == 2;
        Fixture *f = fixture();
        shape(f, one, two, 1);
        /* 32 full vec4; split mode additionally declares 16 half vec4 = 64 halves. */
        wr(f, ADRENO_SP_CS_CTRL0, merged ? 0x80001000 : 0x1020);
        uint64_t code[16];
        memcpy(code, original_code, sizeof(code));
        if (denied) {
            code[3] = UINT64_C(0x2018803000000020); /* U8 -> U16 stays unsupported. */
        }
        program(f, code, 16);
        ldib_buffer_descriptor(f, 0x4b, 3, 4);
        for (unsigned i = 0; i < 8; i++) {
            f->data_memory[76 + i * 2] = values[i];
            f->data_memory[77 + i * 2] = values[i] >> 8;
        }
        memset(f->data_permissions, 1, 96);
        memset(f->data_permissions + 96, 2, 32);
        uint8_t original[128];
        memcpy(original, f->data_memory, sizeof(original));
        AdrenoSPResult r;
        CHECK(dispatch(f, &r) == (denied ? ADRENO_SP_IR3_FAULT : ADRENO_SP_COMPLETE));
        CHECK(r.config.merged_regs == merged && r.config.sp_ctrl0 ==
              (merged ? UINT32_C(0x80001000) : UINT32_C(0x1020)));
        CHECK(r.groups_started == (denied ? 1 : 2) && r.invocations_started == r.groups_started);
        CHECK(r.groups_completed == (denied ? 0 : 2) && r.invocations_completed == r.groups_completed);
        CHECK(r.instructions == (denied ? 3 : 32) && f->finishes == r.groups_started);
        CHECK(r.global_loads == (denied ? 1 : 2) && r.global_bytes_read == (denied ? 8 : 16));
        CHECK(r.global_stores == (denied ? 0 : 2) && r.global_bytes_written == (denied ? 0 : 32));
        CHECK(f->data_reads == (denied ? 2 : 4) && f->data_writes == (denied ? 0 : 2));
        CHECK(!memcmp(f->data_memory, original, 96));
        CHECK(!memcmp(f->data_memory + 96, denied ? original + 96 : wanted, 32));
        for (unsigned g = 0; g < (denied ? 1U : 2U); g++) {
            const AdrenoIR3State *s = &f->group[g].fibers[0];
            CHECK(s->full_reg_count == 128 && s->half_reg_count == (merged ? 192 : 64));
            CHECK(s->r[4] == g * 4);
            for (unsigned i = 0; i < 4; i++) {
                uint32_t half;
                CHECK(adreno_ir3_reg_read(s, 32 + i, true, &half));
                CHECK(half == values[g * 4 + i]);
                CHECK(s->r[8 + i] == (denied ? UINT32_C(0x1234f00d) : results[g * 4 + i]));
            }
            if (!denied) {
                for (unsigned i = 0; i < 2; i++) {
                    uint32_t half;
                    CHECK(adreno_ir3_reg_read(s, 48 + i, true, &half));
                    CHECK(half == (results[g * 4 + i] & 0xffff));
                }
            }
            CHECK(s->r[25] == 0x1234f00d && s->h[50] == 0xa1b2 && s->h[51] == 0xa1b2);
            CHECK(!s->ibo_ops && !s->global_ops && !s->ibo_opaque && !s->global_opaque);
        }
        if (denied) {
            AdrenoIR3State *s = &f->group[0].fibers[0];
            CHECK(r.ir3_status == ADRENO_IR3_UNSUPPORTED && r.fault_group[0] == 0);
            CHECK(!r.fault_fiber && r.fault_pc == 3 && r.fault_instruction == code[3]);
            CHECK(!r.fault_write && !r.fault_address && !r.fault_bytes_completed);
            CHECK(s->pc == 3 && s->executed == 3 && s->r[24] == 0x1234f00d);
            CHECK(s->h[48] == 0xa1b2 && s->h[49] == 0xa1b2);
            CHECK(adreno_ir3_step(s, END, 16) == ADRENO_IR3_UNSUPPORTED);
            CHECK(f->data_reads == 2 && !f->data_writes);
        }
        destroy(f);
    }
    passed++;
}

/*
 * Fixed-ISA authored words, not a captured shader: U32 LDIB feeds the complete
 * Mesa signed findMSB lowering, and the existing STG publishes the results.
 */
static void signed_clz_buffer_dispatch(void)
{
    const uint32_t one[] = { 1, 1, 1 }, two[] = { 2, 1, 1 };
    static const uint64_t original_code[] = {
        UINT64_C(0x200cc004000000d4), /* full4 = group x */
        UINT64_C(0x5610000420040004), /* DWORD coordinate = group x * 4 */
        UINT64_C(0xc02600080461b100), /* LDIB.U32 full8..11,full4,descriptor0 */
        UINT64_C(0x4690001000000008), /* clz.s full16,full8 */
        UINT64_C(0x42b3001420000010), /* cmps.s.ge full20,full16,0 */
        UINT64_C(0x425000180010201f), /* sub.u full24,31,full16 */
        UINT64_C(0x648a000800100018), /* sel.b32 full8,full24,full20,full16 */
        UINT64_C(0x4690001100000009),
        UINT64_C(0x42b3001520000011),
        UINT64_C(0x425000190011201f),
        UINT64_C(0x648a800900110019),
        UINT64_C(0x469000120000000a),
        UINT64_C(0x42b3001620000012),
        UINT64_C(0x4250001a0012201f),
        UINT64_C(0x648b000a0012001a),
        UINT64_C(0x469000130000000b),
        UINT64_C(0x42b3001720000013),
        UINT64_C(0x4250001b0013201f),
        UINT64_C(0x648b800b0013001b),
        UINT64_C(0x204cc00c67890060), /* output address = DATA_VA + 96 */
        UINT64_C(0x204cc00d00000005),
        UINT64_C(0x200cc00e000000d4),
        UINT64_C(0x5610000e2010000e), /* output displacement = group x * 16 */
        UINT64_C(0x4210000c000e000c),
        UINT64_C(0xc0c6190004800010), /* STG.U32 full8..11 through full12/13 */
        END,
    };
    static const uint32_t values[] = {
        0, UINT32_MAX, 1, 0xfffffffe,
        0x80000000, 0x7fffffff, 0xffffff80, 128,
    };
    static const uint32_t counts[] = {
        UINT32_MAX, UINT32_MAX, 31, 31, 1, 1, 25, 24,
    };
    static const uint32_t results[] = {
        UINT32_MAX, UINT32_MAX, 0, 0, 30, 30, 6, 7,
    };
    static const uint8_t wanted[] = {
        0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff,
        0, 0, 0, 0, 0, 0, 0, 0,
        30, 0, 0, 0, 30, 0, 0, 0, 6, 0, 0, 0, 7, 0, 0, 0,
    };
    static const uint64_t denied[] = {
        UINT64_C(0x4680001000000008), /* half source */
        UINT64_C(0x4690401000000008), /* DST_CONV */
        UINT64_C(0x4690001000004008), /* source modifier */
        UINT64_C(0x4690001000001000), /* constant source */
        UINT64_C(0x46900010000000d4), /* valid group-id shared source */
        UINT64_C(0x469000c000000008), /* shared destination: never WAIT_SCALAR */
    };
    CHECK(DATA_VA == UINT64_C(0x567890000));
    CHECK(sizeof(original_code) / sizeof(original_code[0]) == 26);
    for (unsigned merged = 0; merged < 2; merged++) {
        for (unsigned mode = 0; mode <= sizeof(denied) / sizeof(denied[0]); mode++) {
            Fixture *f = fixture();
            shape(f, one, two, 1);
            /* Split mode has no half allocation: this is a full32-only path. */
            wr(f, ADRENO_SP_CS_CTRL0, merged ? 0x80001000 : 0x1000);
            wr(f, ADRENO_SP_CS_INSTRLEN, 2);
            uint64_t code[26];
            memcpy(code, original_code, sizeof(code));
            if (mode) {
                code[3] = denied[mode - 1];
            }
            program(f, code, 26);
            ldib_buffer_descriptor(f, 0x4b, 0, 8);
            for (unsigned i = 0; i < 8; i++) {
                ldib_put_word(f, 64 + i * 4, values[i]);
            }
            memset(f->data_permissions, 1, 96);
            memset(f->data_permissions + 96, 2, 32);
            uint8_t original[128];
            memcpy(original, f->data_memory, sizeof(original));
            AdrenoSPResult r;
            CHECK(dispatch(f, &r) == (mode ? ADRENO_SP_IR3_FAULT : ADRENO_SP_COMPLETE));
            CHECK(r.config.merged_regs == merged && r.config.sp_ctrl0 ==
                  (merged ? UINT32_C(0x80001000) : UINT32_C(0x1000)));
            CHECK(f->reads == 1 && f->fetch_va == GPU_VA && f->fetch_bytes == 256);
            CHECK(r.groups_started == (mode ? 1 : 2) && r.invocations_started == r.groups_started);
            CHECK(r.groups_completed == (mode ? 0 : 2) && r.invocations_completed == r.groups_completed);
            CHECK(r.instructions == (mode ? 3 : 52) && f->finishes == r.groups_started);
            CHECK(r.global_loads == (mode ? 1 : 2) && r.global_bytes_read == (mode ? 16 : 32));
            CHECK(r.global_stores == (mode ? 0 : 2) && r.global_bytes_written == (mode ? 0 : 32));
            CHECK(f->data_reads == (mode ? 2 : 4) && f->data_writes == (mode ? 0 : 2));
            CHECK(!r.local_stores && !r.local_bytes_written && !r.barriers &&
                  !r.scalar_instructions);
            CHECK(!memcmp(f->data_memory, original, 96));
            CHECK(!memcmp(f->data_memory + 96, mode ? original + 96 : wanted, 32));
            for (unsigned g = 0; g < (mode ? 1U : 2U); g++) {
                const AdrenoIR3State *s = &f->group[g].fibers[0];
                CHECK(s->full_reg_count == 128 && s->half_reg_count == (merged ? 192 : 0));
                CHECK(s->enable_scalar_alu && !s->scalar_instruction);
                CHECK(s->r[4] == g * 4 && s->global_load_instructions == 1 &&
                      s->global_bytes_read == 16);
                for (unsigned i = 0; i < 4; i++) {
                    CHECK(s->r[8 + i] == (mode ? values[g * 4 + i] : results[g * 4 + i]));
                    CHECK(s->r[16 + i] == (mode ? UINT32_C(0x1234f00d) : counts[g * 4 + i]));
                    CHECK(s->r[20 + i] == (mode ? UINT32_C(0x1234f00d) :
                          (uint32_t)(counts[g * 4 + i] != UINT32_MAX)));
                }
                CHECK(s->r[31] == 0x1234f00d && s->h[191] == 0xa1b2);
                CHECK(f->group[g].shared[0] == 0xa5a5a5a5 &&
                      f->group[g].shared[31] == 0xa5a5a5a5);
                CHECK(!s->ibo_ops && !s->global_ops && !s->ibo_opaque && !s->global_opaque);
                if (!mode) {
                    CHECK(s->pc == 25 && s->executed == 26 && f->group[g].completed);
                }
            }
            if (mode) {
                AdrenoIR3State *s = &f->group[0].fibers[0];
                CHECK(r.ir3_status == ADRENO_IR3_UNSUPPORTED && !r.fault_group[0]);
                CHECK(!r.fault_fiber && r.fault_pc == 3 && r.fault_instruction == code[3]);
                CHECK(!r.fault_write && !r.fault_address && !r.fault_bytes_completed);
                CHECK(s->status == ADRENO_IR3_UNSUPPORTED && s->pc == 3 && s->executed == 3);
                CHECK(s->r[12] == 0x1234f00d && s->r[24] == 0x1234f00d);
                CHECK(!f->group[0].completed && !f->group[1].acquired);
                CHECK(adreno_ir3_step(s, END, 26) == ADRENO_IR3_UNSUPPORTED);
                CHECK(s->fault_instruction == code[3] && !s->scalar_instruction);
                CHECK(f->data_reads == 2 && !f->data_writes);
            }
            destroy(f);
        }
    }
    passed++;
}

/*
 * Fixed-ISA authored words, not captured Mesa machine code.  Each opcode uses
 * the same real U32 LDIB input and four-DWORD STG output, preserving spectators.
 */
static void alternate_cat3_buffer_dispatch(void)
{
    const uint32_t one[] = { 1, 1, 1 }, two[] = { 2, 1, 1 };
    static const uint64_t original_code[] = {
        UINT64_C(0x200cc004000000d4), /* full4 = group x */
        UINT64_C(0x5610000420040004), /* DWORD coordinate = group x * 4 */
        UINT64_C(0xc02600080461b100), /* LDIB.U32 full8..11,full4,descriptor0 */
        UINT64_C(0x64040408000a2009), /* SHRM full8,full9,full8,full10 */
        UINT64_C(0x204cc00c67890060), /* output address = DATA_VA + 96 */
        UINT64_C(0x204cc00d00000005),
        UINT64_C(0x200cc00e000000d4),
        UINT64_C(0x5610000e2010000e), /* output displacement = group x * 16 */
        UINT64_C(0x4210000c000e000c),
        UINT64_C(0xc0c6190004800010), /* STG.U32 full8..11 through full12/13 */
        END,
    };
    static const uint64_t words[] = {
        UINT64_C(0x64040408000a2009), /* SHRM */
        UINT64_C(0x64840408000a2009), /* SHLM */
        UINT64_C(0x65040408000a2009), /* SHRG */
        UINT64_C(0x65840408000a2009), /* SHLG */
        UINT64_C(0x66040408000a2009), /* ANDG */
    };
    static const uint32_t values[] = {
        0x89abcdef, 4, 0x005500aa, 0x13579bdf,
        0x80000001, 31, 0x7ffffffe, 0x2468ace0,
    };
    static const uint32_t results[][2] = {
        { 0x0010008a, 0 },          /* SHRM */
        { 0x001400a0, 0 },          /* SHLM */
        { 0x08dfbcfe, 0x7fffffff }, /* SHRG */
        { 0x9afddefa, 0xfffffffe }, /* SHLG */
        { 0x005500ae, 0x7fffffff }, /* ANDG */
    };
    /* Independent ISA field mutations; opcode, category and alt bit stay fixed. */
    static const uint64_t denied_xor[] = {
        UINT64_C(0x0000040000000000), /* FULL -> half */
        UINT64_C(0x0000400000000000), /* DST_CONV */
        UINT64_C(0x0000000000004000), /* SRC1_NEG */
        UINT64_C(0x0000000040000000), /* SRC2_NEG */
        UINT64_C(0x0000000080000000), /* SRC3_NEG */
        UINT64_C(0x0000000000001000), /* src1 immediate */
        UINT64_C(0x0000000008000000), /* src3 relative GPR */
        UINT64_C(0x00000000000000dd), /* src1 full9 -> valid shared group x */
        UINT64_C(0x0064000000000000), /* src2 full8 -> shared full192 */
        UINT64_C(0x0000000000de0000), /* src3 full10 -> valid shared group x */
        UINT64_C(0x000000c800000000), /* destination full8 -> shared full192 */
    };
    CHECK(DATA_VA == UINT64_C(0x567890000));
    CHECK(sizeof(original_code) / sizeof(original_code[0]) == 11);
    CHECK(sizeof(words) / sizeof(words[0]) == sizeof(results) / sizeof(results[0]));
    for (unsigned merged = 0; merged < 2; merged++) {
        for (unsigned op = 0; op < sizeof(words) / sizeof(words[0]); op++) {
            for (unsigned mode = 0; mode <= sizeof(denied_xor) / sizeof(denied_xor[0]); mode++) {
                Fixture *f = fixture();
                shape(f, one, two, 1);
                wr(f, ADRENO_SP_CS_CTRL0, merged ? 0x80001000 : 0x1000);
                wr(f, ADRENO_SP_CS_INSTRLEN, 1);
                uint64_t code[11];
                memcpy(code, original_code, sizeof(code));
                code[3] = words[op];
                if (mode) {
                    code[3] ^= denied_xor[mode - 1];
                }
                program(f, code, 11);
                ldib_buffer_descriptor(f, 0x4b, 0, 8);
                uint8_t wanted[32];
                for (unsigned i = 0; i < 8; i++) {
                    ldib_put_word(f, 64 + i * 4, values[i]);
                    uint32_t v = i % 4 ? values[i] : results[op][i / 4];
                    for (unsigned j = 0; j < 4; j++) {
                        wanted[i * 4 + j] = v >> (j * 8);
                    }
                }
                memset(f->data_permissions, 1, 96);
                memset(f->data_permissions + 96, 2, 32);
                uint8_t original[128];
                memcpy(original, f->data_memory, sizeof(original));
                AdrenoSPResult r;
                CHECK(dispatch(f, &r) == (mode ? ADRENO_SP_IR3_FAULT : ADRENO_SP_COMPLETE));
                CHECK(r.config.merged_regs == merged && r.config.sp_ctrl0 ==
                      (merged ? UINT32_C(0x80001000) : UINT32_C(0x1000)));
                CHECK(f->reads == 1 && f->fetch_va == GPU_VA && f->fetch_bytes == 128);
                CHECK(r.groups_started == (mode ? 1 : 2) && r.invocations_started == r.groups_started);
                CHECK(r.groups_completed == (mode ? 0 : 2) && r.invocations_completed == r.groups_completed);
                CHECK(r.instructions == (mode ? 3 : 22) && f->finishes == r.groups_started);
                CHECK(r.global_loads == (mode ? 1 : 2) && r.global_bytes_read == (mode ? 16 : 32));
                CHECK(r.global_stores == (mode ? 0 : 2) && r.global_bytes_written == (mode ? 0 : 32));
                CHECK(f->data_reads == (mode ? 2 : 4) && f->data_writes == (mode ? 0 : 2));
                CHECK(!r.local_stores && !r.local_bytes_written && !r.barriers &&
                      !r.scalar_instructions);
                CHECK(!memcmp(f->data_memory, original, 96));
                CHECK(!memcmp(f->data_memory + 96, mode ? original + 96 : wanted, 32));
                for (unsigned g = 0; g < (mode ? 1U : 2U); g++) {
                    const AdrenoIR3State *s = &f->group[g].fibers[0];
                    CHECK(s->full_reg_count == 128 && s->half_reg_count == (merged ? 192 : 0));
                    CHECK(s->enable_scalar_alu && !s->scalar_instruction);
                    CHECK(s->r[4] == g * 4 && s->global_load_instructions == 1 &&
                          s->global_bytes_read == 16);
                    CHECK(s->r[8] == (mode ? values[g * 4] : results[op][g]));
                    for (unsigned i = 1; i < 4; i++) {
                        CHECK(s->r[8 + i] == values[g * 4 + i]);
                    }
                    CHECK(s->r[31] == 0x1234f00d && s->h[191] == 0xa1b2);
                    CHECK(f->group[g].shared[0] == 0xa5a5a5a5 &&
                          f->group[g].shared[31] == 0xa5a5a5a5);
                    CHECK(!s->ibo_ops && !s->global_ops && !s->ibo_opaque && !s->global_opaque);
                    if (!mode) {
                        CHECK(s->pc == 10 && s->executed == 11 && f->group[g].completed);
                    }
                }
                if (mode) {
                    AdrenoIR3State *s = &f->group[0].fibers[0];
                    CHECK(r.ir3_status == ADRENO_IR3_UNSUPPORTED && !r.fault_group[0]);
                    CHECK(!r.fault_fiber && r.fault_pc == 3 && r.fault_instruction == code[3]);
                    CHECK(!r.fault_write && !r.fault_address && !r.fault_bytes_completed);
                    CHECK(s->status == ADRENO_IR3_UNSUPPORTED && s->pc == 3 && s->executed == 3);
                    CHECK(s->r[12] == 0x1234f00d && s->r[13] == 0x1234f00d);
                    CHECK(s->r[14] == 0x1234f00d && s->r[24] == 0x1234f00d);
                    CHECK(!f->group[0].completed && !f->group[1].acquired);
                    CHECK(adreno_ir3_step(s, END, 11) == ADRENO_IR3_UNSUPPORTED);
                    CHECK(s->fault_instruction == code[3] && !s->scalar_instruction);
                    CHECK(f->data_reads == 2 && !f->data_writes);
                }
                destroy(f);
            }
        }
    }
    passed++;
}

static void full32_integer_multiply_dispatch(void)
{
    const uint32_t one[] = { 1, 1, 1 }, two[] = { 2, 1, 1 };
    /* Fixed Mesa's ordinary-GPR imul lowering, with each intermediate stored. */
    static const uint64_t original_code[] = {
        UINT64_C(0x200cc004000000d4), /* full4 = group x */
        UINT64_C(0x5610000420040004), /* DWORD coordinate = group x * 4 */
        UINT64_C(0xc02600080461b100), /* LDIB.U32 full8..11,full4,descriptor0 */
        UINT64_C(0x4650001000090008), /* MULL.U full16,full8,full9 */
        UINT64_C(0x6184801100100008), /* MADSH.M16 full17,full8,full9,full16 */
        UINT64_C(0x6184001200110009), /* MADSH.M16 full18,full9,full8,full17 */
        UINT64_C(0x200cc0130000000b), /* full19 = input canary full11 */
        UINT64_C(0x204cc00c67890060), /* output address = DATA_VA + 96 */
        UINT64_C(0x204cc00d00000005),
        UINT64_C(0x200cc00e000000d4),
        UINT64_C(0x5610000e2010000e), /* output displacement = group x * 16 */
        UINT64_C(0x4210000c000e000c),
        UINT64_C(0xc0c6190004800020), /* STG.U32 full16..19 through full12/13 */
        END,
    };
    static const uint32_t values[][8] = {
        { 0x00010001, 0x00010001, 0x13579bdf, 0x2468ace0,
          0xffffffff, 0xffffffff, 0x89abcdef, 0x76543210 },
        { 0x12345678, 0x9abcdef0, 0x10203040, 0x50607080,
          0x8000ffff, 0xffff0001, 0x11223344, 0x55667788 },
    };
    /* Fixed intermediate words plus an independent direct-product oracle. */
    static const uint32_t products[][2][3] = {
        { { 0x00000001, 0x00010001, 0x00020001 },
          { 0xfffe0001, 0xffff0001, 0x00000001 } },
        { { 0x4b4d2080, 0xfb6d2080, 0x242d2080 },
          { 0x0000ffff, 0x0001ffff, 0x8001ffff } },
    };
    static const uint64_t denied_xor[] = {
        UINT64_C(0x0000040000000000), /* Normal cat3 SAT, not a FULL bit. */
        UINT64_C(0x0000400000000000), /* DST_CONV */
        UINT64_C(0x00000000000000dc), /* src1 full8 -> shared group x */
    };
    CHECK(DATA_VA == UINT64_C(0x567890000));
    CHECK(sizeof(original_code) / sizeof(original_code[0]) == 14);
    for (unsigned merged = 0; merged < 2; merged++) {
        for (unsigned mode = 0; mode < 2 + sizeof(denied_xor) / sizeof(denied_xor[0]); mode++) {
            bool denied = mode >= 2;
            unsigned set = denied ? 0 : mode;
            Fixture *f = fixture();
            shape(f, one, two, 1);
            wr(f, ADRENO_SP_CS_CTRL0, merged ? 0x80001000 : 0x1000);
            wr(f, ADRENO_SP_CS_INSTRLEN, 1);
            uint64_t code[14];
            memcpy(code, original_code, sizeof(code));
            if (denied) {
                code[4] ^= denied_xor[mode - 2];
            }
            program(f, code, 14);
            ldib_buffer_descriptor(f, 0x4b, 0, 8);
            for (unsigned i = 0; i < 8; i++) {
                ldib_put_word(f, 64 + i * 4, values[set][i]);
            }
            uint8_t wanted[32];
            for (unsigned g = 0; g < 2; g++) {
                uint32_t product = (uint32_t)((uint64_t)values[set][g * 4] *
                                             values[set][g * 4 + 1]);
                CHECK(products[set][g][2] == product);
                for (unsigned i = 0; i < 4; i++) {
                    uint32_t v = i == 3 ? values[set][g * 4 + 3] : products[set][g][i];
                    for (unsigned j = 0; j < 4; j++) {
                        wanted[(g * 4 + i) * 4 + j] = v >> (j * 8);
                    }
                }
            }
            memset(f->data_permissions, 1, 96); /* Descriptor and input are read-only. */
            memset(f->data_permissions + 96, 2, 32); /* Output is write-only here. */
            uint8_t original[128];
            memcpy(original, f->data_memory, sizeof(original));
            AdrenoSPResult r;
            CHECK(dispatch(f, &r) == (denied ? ADRENO_SP_IR3_FAULT : ADRENO_SP_COMPLETE));
            CHECK(r.config.merged_regs == merged && r.config.sp_ctrl0 ==
                  (merged ? UINT32_C(0x80001000) : UINT32_C(0x1000)));
            CHECK(f->reads == 1 && f->fetch_va == GPU_VA && f->fetch_bytes == 128);
            CHECK(r.groups_started == (denied ? 1 : 2) && r.invocations_started == r.groups_started);
            CHECK(r.groups_completed == (denied ? 0 : 2) && r.invocations_completed == r.groups_completed);
            CHECK(r.instructions == (denied ? 4 : 28) && f->finishes == r.groups_started);
            CHECK(r.global_loads == (denied ? 1 : 2) && r.global_bytes_read == (denied ? 16 : 32));
            CHECK(r.global_stores == (denied ? 0 : 2) && r.global_bytes_written == (denied ? 0 : 32));
            CHECK(f->data_reads == (denied ? 2 : 4) && f->data_writes == (denied ? 0 : 2));
            CHECK(!r.local_stores && !r.local_bytes_written && !r.barriers &&
                  !r.scalar_instructions);
            CHECK(!memcmp(f->data_memory, original, 96));
            CHECK(!memcmp(f->data_memory + 96, denied ? original + 96 : wanted, 32));
            for (unsigned g = 0; g < (denied ? 1U : 2U); g++) {
                const AdrenoIR3State *s = &f->group[g].fibers[0];
                CHECK(s->full_reg_count == 128 && s->half_reg_count == (merged ? 192 : 0));
                CHECK(s->enable_scalar_alu && !s->scalar_instruction);
                CHECK(s->r[4] == g * 4 && s->global_load_instructions == 1 &&
                      s->global_bytes_read == 16);
                for (unsigned i = 0; i < 4; i++) {
                    CHECK(s->r[8 + i] == values[set][g * 4 + i]);
                }
                CHECK(s->r[16] == products[set][g][0]);
                CHECK(s->r[31] == 0x1234f00d && s->h[191] == 0xa1b2);
                CHECK(f->group[g].shared[0] == 0xa5a5a5a5 &&
                      f->group[g].shared[31] == 0xa5a5a5a5);
                CHECK(!s->ibo_ops && !s->global_ops && !s->ibo_opaque && !s->global_opaque);
                if (!denied) {
                    CHECK(s->r[17] == products[set][g][1] && s->r[18] == products[set][g][2]);
                    CHECK(s->r[19] == values[set][g * 4 + 3]);
                    CHECK(s->pc == 13 && s->executed == 14 && f->group[g].completed);
                }
            }
            if (denied) {
                AdrenoIR3State *s = &f->group[0].fibers[0];
                CHECK(r.ir3_status == ADRENO_IR3_UNSUPPORTED && !r.fault_group[0]);
                CHECK(!r.fault_fiber && r.fault_pc == 4 && r.fault_instruction == code[4]);
                CHECK(!r.fault_write && !r.fault_address && !r.fault_bytes_completed);
                CHECK(s->status == ADRENO_IR3_UNSUPPORTED && s->pc == 4 && s->executed == 4);
                CHECK(s->r[17] == 0x1234f00d && s->r[18] == 0x1234f00d &&
                      s->r[19] == 0x1234f00d);
                CHECK(s->r[12] == 0x1234f00d && s->r[13] == 0x1234f00d);
                CHECK(s->r[14] == 0x1234f00d && s->r[24] == 0x1234f00d);
                CHECK(!f->group[0].completed && !f->group[1].acquired);
                CHECK(adreno_ir3_step(s, END, 14) == ADRENO_IR3_UNSUPPORTED);
                CHECK(s->fault_instruction == code[4] && s->pc == 4 && s->executed == 4);
                CHECK(!s->scalar_instruction && f->data_reads == 2 && !f->data_writes);
                CHECK(!memcmp(f->data_memory, original, sizeof(original)));
            }
            destroy(f);
        }
    }
    passed++;
}

/*
 * ISA-authored U16 LDIB -> signed half comparison -> SEL.B16 -> U16/U32 COV
 * -> U32 STG. This is a native SP fixture, not captured compiler output.
 */
static void half_select_buffer_dispatch(void)
{
    const uint32_t one[] = { 1, 1, 1 }, two[] = { 2, 1, 1 };
    static const uint64_t original_code[] = {
        UINT64_C(0x200cc004000000d4), /* group x -> full4 */
        UINT64_C(0x5610000420040004), /* group * 4 halfword coordinate */
        UINT64_C(0xc02400200461b100), /* LDIB.U16.4 half32..35, full4, descriptor0 */
        UINT64_C(0x42a0002400210020), /* CMPS.S.lt half36,half32,half33 */
        UINT64_C(0x6412002500230022), /* SEL.B16 half37,half34,half36,half35 */
        UINT64_C(0x2008c00800000025), /* COV.U16U32 full8,half37: selected arm */
        UINT64_C(0x2008c00900000024), /* full9 = condition, after writing adjacent half37 */
        UINT64_C(0x2008c00a00000022), /* full10 = true arm */
        UINT64_C(0x2008c00b00000023), /* full11 = false arm */
        UINT64_C(0x204cc00c67890060), /* output address = DATA_VA + 96 */
        UINT64_C(0x204cc00d00000005),
        UINT64_C(0x200cc00e000000d4),
        UINT64_C(0x5610000e2010000e), /* group * 16 output bytes */
        UINT64_C(0x4210000c000e000c),
        UINT64_C(0xc0c6190004800010), /* STG.U32 full8..11 through full12/13 */
        END,
    };
    static const uint16_t values[] = {
        0x8000, 0x0001, 0x8001, 0x00ab,
        0x7fff, 0xffff, 0x1234, 0xffff,
    };
    static const uint32_t results[][4] = {
        { 0x8001, 1, 0x8001, 0x00ab },
        { 0xffff, 0, 0x1234, 0xffff },
    };
    static const uint8_t wanted[] = {
        0x01, 0x80, 0, 0, 1, 0, 0, 0, 0x01, 0x80, 0, 0, 0xab, 0, 0, 0,
        0xff, 0xff, 0, 0, 0, 0, 0, 0, 0x34, 0x12, 0, 0, 0xff, 0xff, 0, 0,
    };
    static const uint64_t denied_xor[] = {
        UINT64_C(0x0000040000000000), /* SAT */
        UINT64_C(0x0000400000000000), /* DST_CONV */
        UINT64_C(0x0000000000004000), /* SRC1_NEG */
        UINT64_C(0x0000000040000000), /* SRC2_NEG */
        UINT64_C(0x0000000080000000), /* SRC3_NEG */
        UINT64_C(0x0000000000001000), /* src1 constant */
        UINT64_C(0x0000000008000000), /* src3 relative GPR */
        UINT64_C(0x00000000000000f6), /* src1 shared group x */
        UINT64_C(0x0072000000000000), /* src2 shared */
        UINT64_C(0x0000000000e30000), /* src3 shared */
        UINT64_C(0x000000e500000000), /* shared destination */
    };
    CHECK(DATA_VA == UINT64_C(0x567890000));
    CHECK(sizeof(original_code) == 128 && sizeof(wanted) == 32);
    for (unsigned merged = 0; merged < 2; merged++) {
        for (unsigned mode = 0; mode <= sizeof(denied_xor) / sizeof(denied_xor[0]); mode++) {
            bool denied = mode != 0;
            Fixture *f = fixture();
            shape(f, one, two, 1);
            wr(f, ADRENO_SP_CS_CTRL0, merged ? 0x80001000 : 0x1020);
            wr(f, ADRENO_SP_CS_INSTRLEN, 1);
            uint64_t code[16];
            memcpy(code, original_code, sizeof(code));
            if (denied) {
                code[4] ^= denied_xor[mode - 1];
            }
            program(f, code, 16);
            ldib_buffer_descriptor(f, 0x4b, 3, 4);
            for (unsigned i = 0; i < 8; i++) {
                f->data_memory[76 + i * 2] = values[i];
                f->data_memory[77 + i * 2] = values[i] >> 8;
            }
            memset(f->data_permissions, 1, 96); /* Descriptor and input are read-only. */
            memset(f->data_permissions + 96, 2, 32); /* Output is write-only here. */
            uint8_t original[128];
            memcpy(original, f->data_memory, sizeof(original));
            AdrenoSPResult r;
            CHECK(dispatch(f, &r) == (denied ? ADRENO_SP_IR3_FAULT : ADRENO_SP_COMPLETE));
            CHECK(r.config.merged_regs == merged && r.config.sp_ctrl0 ==
                  (merged ? UINT32_C(0x80001000) : UINT32_C(0x1020)));
            CHECK(f->reads == 1 && f->fetch_va == GPU_VA && f->fetch_bytes == 128);
            CHECK(r.shader_permissions_checked == ADRENO_SP_CHECKED_READ);
            CHECK(r.groups_started == (denied ? 1 : 2) && r.invocations_started == r.groups_started);
            CHECK(r.groups_completed == (denied ? 0 : 2) && r.invocations_completed == r.groups_completed);
            CHECK(r.instructions == (denied ? 4 : 32) && f->finishes == r.groups_started);
            CHECK(r.global_loads == (denied ? 1 : 2) && r.global_bytes_read == (denied ? 8 : 16));
            CHECK(r.global_stores == (denied ? 0 : 2) && r.global_bytes_written == (denied ? 0 : 32));
            CHECK(f->data_reads == (denied ? 2 : 4) && f->data_writes == (denied ? 0 : 2));
            CHECK(!r.local_stores && !r.local_bytes_written && !r.barriers &&
                  !r.scalar_instructions);
            CHECK(!memcmp(f->data_memory, original, 96));
            CHECK(!memcmp(f->data_memory + 96, denied ? original + 96 : wanted, 32));
            for (unsigned g = 0; g < (denied ? 1U : 2U); g++) {
                const AdrenoIR3State *s = &f->group[g].fibers[0];
                CHECK(s->full_reg_count == 128 && s->half_reg_count == (merged ? 192 : 64));
                CHECK(s->enable_scalar_alu && !s->scalar_instruction);
                CHECK(s->r[4] == g * 4 && s->global_load_instructions == 1 &&
                      s->global_bytes_read == 8);
                for (unsigned i = 0; i < 4; i++) {
                    uint32_t half;
                    CHECK(adreno_ir3_reg_read(s, 32 + i, true, &half));
                    CHECK(half == values[g * 4 + i]);
                    CHECK(s->r[8 + i] == (denied ? UINT32_C(0x1234f00d) : results[g][i]));
                }
                uint32_t condition, selected;
                CHECK(adreno_ir3_reg_read(s, 36, true, &condition));
                CHECK(adreno_ir3_reg_read(s, 37, true, &selected));
                CHECK(condition == results[g][1]);
                CHECK(selected == (denied ? (merged ? 0x1234 : 0xa1b2) : results[g][0]));
                if (merged) {
                    CHECK(s->r[18] == ((selected << 16) | condition));
                } else {
                    CHECK(s->r[16] == 0x1234f00d && s->r[17] == 0x1234f00d &&
                          s->r[18] == 0x1234f00d);
                }
                CHECK(s->r[31] == 0x1234f00d && s->h[191] == 0xa1b2);
                CHECK(f->group[g].shared[0] == 0xa5a5a5a5 &&
                      f->group[g].shared[31] == 0xa5a5a5a5);
                CHECK(!s->ibo_ops && !s->global_ops && !s->ibo_opaque && !s->global_opaque);
                if (!denied) {
                    CHECK(s->pc == 15 && s->executed == 16 && f->group[g].completed);
                    CHECK(s->global_store_instructions == 1 && s->global_bytes_written == 16);
                }
            }
            if (denied) {
                AdrenoIR3State *s = &f->group[0].fibers[0];
                CHECK(r.ir3_status == ADRENO_IR3_UNSUPPORTED && !r.fault_group[0]);
                CHECK(!r.fault_fiber && r.fault_pc == 4 && r.fault_instruction == code[4]);
                CHECK(!r.fault_write && !r.fault_address && !r.fault_bytes_completed);
                CHECK(s->status == ADRENO_IR3_UNSUPPORTED && s->pc == 4 && s->executed == 4);
                CHECK(s->r[12] == 0x1234f00d && s->r[13] == 0x1234f00d &&
                      s->r[14] == 0x1234f00d);
                CHECK(!s->global_store_instructions && !s->global_bytes_written);
                CHECK(!f->group[0].completed && !f->group[1].acquired);
                AdrenoIR3State before = *s;
                CHECK(adreno_ir3_step(s, END, 16) == ADRENO_IR3_UNSUPPORTED);
                CHECK(!memcmp(s->r, before.r, sizeof(s->r)));
                CHECK(!memcmp(s->h, before.h, sizeof(s->h)));
                CHECK(s->fault_instruction == code[4] && s->pc == 4 && s->executed == 4);
                CHECK(!s->scalar_instruction && f->data_reads == 2 && !f->data_writes);
                CHECK(!memcmp(f->data_memory, original, sizeof(original)));
            }
            destroy(f);
        }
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
    bindless_buffer_load_dispatch();
    bindless_buffer_load_scope_and_store_contract();
    bindless_buffer_read_fault_prefix();
    bindless_half_store_views();
    bindless_half_store_descriptor_and_write_faults();
    bindless_half_store_composed_group_prefix();
    bindless_half_load_views_and_banks();
    bindless_half_load_scope_and_read_faults();
    bindless_half_load_composed_group_failure();
    signed_byte_cov_dispatch();
    signed_clz_buffer_dispatch();
    alternate_cat3_buffer_dispatch();
    full32_integer_multiply_dispatch();
    half_select_buffer_dispatch();
    if (argc == 2) {
        original_zap(argv[1]);
    }
    printf("SP/HLSQ compute: %u groups passed; real register shapes, guest VA "
           "reads, persistent results and bounded faults\n", passed);
    return 0;
}
