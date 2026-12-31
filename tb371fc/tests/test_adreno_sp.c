/* SPDX-License-Identifier: MIT */
/*
 * End-to-end register -> GPU VA fetch -> workgroups -> native IR3 test.
 * Optional ZAP is supplied privately as DMA memory; no firmware is included.
 * Selected raw instruction fixtures are from Mesa 25.1.9 disasm.c,
 * Copyright 2016 Broadcom / 2020 Google LLC, MIT licensed.
 */
#include "hw/display/qcom-adreno-sp.h"

#include <inttypes.h>
#include <math.h>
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


#define W64(hi, lo) ((UINT64_C(0x##hi) << 32) | UINT64_C(0x##lo))
#define EXT_DATA_VA UINT64_C(0x600000000)

typedef struct ExtFixture {
    uint32_t reg[REG_COUNT];
    bool present[REG_COUNT];
    uint8_t shader[512];
    uint8_t mem[4096];
    size_t mem_limit;
    AdrenoIR3State fibers[128];
    uint8_t ram[SHARED];
    uint32_t shared[ADRENO_IR3_SHARED_DWORDS];
} ExtFixture;

static void ext_u32(uint8_t *dst, uint32_t v)
{
    dst[0] = v & 0xffu;
    dst[1] = (v >> 8) & 0xffu;
    dst[2] = (v >> 16) & 0xffu;
    dst[3] = (v >> 24) & 0xffu;
}

static uint32_t ext_f32_bits(float f)
{
    uint32_t b;
    memcpy(&b, &f, 4);
    return b;
}

static float ext_bits_f32(uint32_t b)
{
    float f;
    memcpy(&f, &b, 4);
    return f;
}

static void ext_wr(ExtFixture *f, unsigned reg, uint32_t val)
{
    CHECK(reg < REG_COUNT);
    f->reg[reg] = val;
    f->present[reg] = true;
}

static void ext_wr64(ExtFixture *f, unsigned reg, uint64_t val)
{
    ext_wr(f, reg, (uint32_t)val);
    ext_wr(f, reg + 1, (uint32_t)(val >> 32));
}

static void ext_program(ExtFixture *f, const uint64_t *words, size_t n)
{
    CHECK(n * 8 <= sizeof(f->shader));
    memset(f->shader, 0, sizeof(f->shader));
    for (size_t i = 0; i < n; i++) {
        ext_u32(f->shader + i * 8, (uint32_t)words[i]);
        ext_u32(f->shader + i * 8 + 4, (uint32_t)(words[i] >> 32));
    }
    ext_wr(f, ADRENO_SP_CS_INSTRLEN, (uint32_t)((n * 8 + 127) / 128));
}

static bool ext_read_reg(void *opaque, uint32_t reg, uint32_t *val)
{
    ExtFixture *f = opaque;
    if (reg >= REG_COUNT || !f->present[reg]) {
        return false;
    }
    *val = f->reg[reg];
    return true;
}

static bool ext_read_gpu(void *opaque, uint64_t va, void *data, size_t bytes,
                         AdrenoSPAccessIntent intent, uint32_t *checked)
{
    ExtFixture *f = opaque;
    *checked = ADRENO_SP_CHECKED_READ;
    if (intent == ADRENO_SP_SHADER_FETCH) {
        if (va < GPU_VA || va - GPU_VA > sizeof(f->shader) ||
            bytes > sizeof(f->shader) - (size_t)(va - GPU_VA)) {
            return false;
        }
        memcpy(data, f->shader + (va - GPU_VA), bytes);
        return true;
    }
    if (va < EXT_DATA_VA || va - EXT_DATA_VA > f->mem_limit ||
        bytes > f->mem_limit - (size_t)(va - EXT_DATA_VA)) {
        return false;
    }
    memcpy(data, f->mem + (va - EXT_DATA_VA), bytes);
    return true;
}

static bool ext_write_gpu(void *opaque, uint64_t va, const void *data,
                          size_t bytes, AdrenoSPAccessIntent intent,
                          uint32_t *checked, size_t *completed)
{
    ExtFixture *f = opaque;
    CHECK(intent == ADRENO_SP_DATA_WRITE);
    *checked = ADRENO_SP_CHECKED_WRITE;
    *completed = 0;
    if (va < EXT_DATA_VA || va - EXT_DATA_VA > f->mem_limit ||
        bytes > f->mem_limit - (size_t)(va - EXT_DATA_VA)) {
        return false;
    }
    memcpy(f->mem + (va - EXT_DATA_VA), data, bytes);
    *completed = bytes;
    return true;
}

static bool ext_acquire(void *opaque, const AdrenoSPConfig *c,
                        const uint32_t group[3], AdrenoSPGroupStorage *out)
{
    ExtFixture *f = opaque;
    (void)c;
    (void)group;
    memset(f->fibers, 0, sizeof(f->fibers));
    memset(f->shared, 0, sizeof(f->shared));
    *out = (AdrenoSPGroupStorage) {
        .fibers = f->fibers,
        .fiber_capacity = 128,
        .local_memory = f->ram,
        .local_capacity = SHARED,
        .half_constants = ADRENO_IR3_HALF_CONST_PACKED,
        .shared_registers = f->shared,
        .shared_register_capacity = ADRENO_IR3_SHARED_DWORDS,
    };
    return true;
}

static void ext_finish(void *opaque, const uint32_t group[3],
                       const AdrenoSPGroupStorage *storage, bool completed)
{
    (void)opaque;
    (void)group;
    (void)storage;
    (void)completed;
}

static const AdrenoSPOps ext_ops = {
    .read_reg = ext_read_reg,
    .read_gpu = ext_read_gpu,
    .write_gpu = ext_write_gpu,
    .acquire_workgroup = ext_acquire,
    .finish_workgroup = ext_finish,
};

static ExtFixture *ext_fixture(uint32_t lx, uint32_t ly, uint32_t gx, uint32_t gy)
{
    ExtFixture *f = calloc(1, sizeof(*f));
    CHECK(f);
    f->mem_limit = sizeof(f->mem);
    /* full_vec4=8 (32 full GPRs), merged_regs=1, THREAD64 */
    ext_wr(f, ADRENO_SP_CS_CTRL0, 0x80000400u);
    ext_wr(f, ADRENO_SP_CS_CTRL1, 0x21u); /* SHARED_SIZE=1, CONSTANTRAMMODE=1 */
    ext_wr(f, ADRENO_SP_CS_CONFIG, 0x10fu); /* ENABLED | BINDLESS_TEX|SAMP|UAV|UBO */
    ext_wr(f, ADRENO_SP_HLSQ_CS_CNTL, 0x104u); /* ENABLED | CONSTLEN=4 (64 dwords) */
    ext_wr(f, ADRENO_SP_CS_FIRST_EXEC, 0);
    ext_wr64(f, ADRENO_SP_CS_OBJ_START, GPU_VA);
    ext_wr(f, ADRENO_SP_HLSQ_CS_CNTL0, 0x00dcd8d4u); /* local_id -> r0.xyz */
    ext_wr(f, ADRENO_SP_HLSQ_CS_CNTL1, 0xfcu);
    ext_wr(f, ADRENO_SP_HLSQ_NDRANGE0, 2u | ((lx - 1u) << 2) | ((ly - 1u) << 12));
    ext_wr(f, ADRENO_SP_HLSQ_NDRANGE0 + 1, lx * gx);
    ext_wr(f, ADRENO_SP_HLSQ_NDRANGE0 + 2, 0);
    ext_wr(f, ADRENO_SP_HLSQ_NDRANGE0 + 3, ly * gy);
    ext_wr(f, ADRENO_SP_HLSQ_NDRANGE0 + 4, 0);
    ext_wr(f, ADRENO_SP_HLSQ_NDRANGE0 + 5, 1);
    ext_wr(f, ADRENO_SP_HLSQ_NDRANGE0 + 6, 0);
    ext_wr(f, ADRENO_SP_HLSQ_GROUP_X, gx);
    ext_wr(f, ADRENO_SP_HLSQ_GROUP_X + 1, gy);
    ext_wr(f, ADRENO_SP_HLSQ_GROUP_X + 2, 1);
    return f;
}

static uint64_t enc_mov_u32_imm(unsigned dst, uint32_t imm)
{
    return (UINT64_C(1) << 61) | (UINT64_C(2) << 53) | (UINT64_C(3) << 50) |
           (UINT64_C(3) << 46) | ((uint64_t)(dst & 0xffu) << 32) | imm;
}

static uint64_t enc_mov_f32_imm(unsigned dst, float f)
{
    return UINT64_C(0x2044400000000000) |
           ((uint64_t)(dst & 0xffu) << 32) | ext_f32_bits(f);
}

static uint64_t enc_mov_u32_const(unsigned dst, unsigned cidx)
{
    /* add.u dst, c[cidx], 0 */
    return (UINT64_C(2) << 61) | (UINT64_C(16) << 53) | (UINT64_C(1) << 52) |
           ((uint64_t)(dst & 0xffu) << 32) |
           (UINT64_C(4) << 27) | /* src2 = imm 0 */
           (UINT64_C(2) << 11) | (cidx & 0x7ffu);
}

static uint64_t enc_cat5_bindless_sp(unsigned op, unsigned type, unsigned wrmask,
                                     unsigned dst, unsigned desc_mode,
                                     unsigned base_slot, unsigned src3,
                                     unsigned src1, unsigned src2, bool full)
{
    return (UINT64_C(5) << 61) |
           ((uint64_t)(op & 0x1fu) << 54) |
           (UINT64_C(1) << 51) |
           ((uint64_t)(base_slot & 1u) << 47) |
           ((uint64_t)(type & 7u) << 44) |
           ((uint64_t)(wrmask & 0xfu) << 40) |
           ((uint64_t)(dst & 0xffu) << 32) |
           ((uint64_t)(desc_mode & 7u) << 29) |
           ((uint64_t)(src3 & 0xffu) << 21) |
           ((uint64_t)((base_slot >> 1) & 3u) << 19) |
           ((uint64_t)(src2 & 0xffu) << 9) |
           ((uint64_t)(src1 & 0xffu) << 1) |
           (full ? 1u : 0u);
}

static uint64_t enc_cat5_direct_sp(unsigned op, unsigned type, unsigned wrmask,
                                   unsigned dst, unsigned tex_id,
                                   unsigned samp_id, unsigned src1,
                                   unsigned src2, bool full)
{
    return (UINT64_C(5) << 61) |
           ((uint64_t)(op & 0x1fu) << 54) |
           ((uint64_t)(type & 7u) << 44) |
           ((uint64_t)(wrmask & 0xfu) << 40) |
           ((uint64_t)(dst & 0xffu) << 32) |
           ((uint64_t)(tex_id & 0xfu) << 25) |
           ((uint64_t)(samp_id & 0xfu) << 21) |
           ((uint64_t)(src2 & 0xffu) << 9) |
           ((uint64_t)(src1 & 0xffu) << 1) |
           (full ? 1u : 0u);
}

static uint64_t enc_cat6_ibo_sp(unsigned opc, unsigned base_slot, unsigned dims,
                                bool typed, unsigned count, unsigned coord_reg,
                                unsigned data_reg, unsigned uav_idx,
                                unsigned type)
{
    return (UINT64_C(6) << 61) |
           (UINT64_C(2) << 52) |
           ((uint64_t)(type & 7u) << 49) |
           ((uint64_t)(uav_idx & 0xffu) << 41) |
           ((uint64_t)(data_reg & 0xffu) << 32) |
           ((uint64_t)(coord_reg & 0xffu) << 24) |
           (UINT64_C(6) << 20) |
           ((uint64_t)(opc & 0x3fu) << 14) |
           ((uint64_t)((count - 1u) & 3u) << 12) |
           ((uint64_t)(typed ? 1u : 0u) << 11) |
           ((uint64_t)((dims - 1u) & 3u) << 9) |
           (UINT64_C(1) << 8) | /* bindless imm */
           ((uint64_t)(base_slot & 7u) << 1);
}

static void compute_preamble_ubo_and_group_scalar(void)
{
    /*
     * Preamble runs ldc.4.k (64B) on a 16B UBO (robust zero-fill past end!),
     * plus ldc + stc into c[1], then main body skips preamble, computes a
     * wave-uniform shared register (shr.b r53.y, c16.x, 16) in >64-lane
     * group scalar mode, and copies c[16], c[20] (zero-filled), c[1], r53.y
     * into r1.x..r1.w.
     */
    const uint64_t code[] = {
        W64(03820000, 00000007), /* 0: shps #7 */
        W64(02820000, 00000006), /* 1: getone #6 */
        W64(204880f5, 00000010), /* 2: mova1 a1.x, 16 */
        W64(c0360403, 00c78100), /* 3: ldc.4.k.imm.base0 c[a1.x], 0, 2 */
        W64(c02604c0, 00c78900), /* 4: ldc.u.offset0.1.imm.base0 r48.x, 0, 2 */
        W64(c7060001, 01800180), /* 5: stc.u32 c[1], r48.x, 1 */
        W64(14021000, 00000000), /* 6: shpe */
        /* 7: shr.b r53.y (213), c16.x (16), 16 */
        (UINT64_C(2) << 61) | (UINT64_C(55) << 53) | (UINT64_C(1) << 52) |
            (UINT64_C(213) << 32) | (UINT64_C(4) << 27) | (UINT64_C(16) << 16) |
            (UINT64_C(2) << 11) | 16u,
        /* 8: r1.x = c16.x */
        enc_mov_u32_const(4, 16),
        /* 9: r1.y = c20.x (beyond 16B UBO -> robust zero) */
        enc_mov_u32_const(5, 20),
        /* 10: r1.z = c1.x (from stc) */
        enc_mov_u32_const(6, 1),
        /* 11: add.u r1.w (7), r53.y (213), 0 */
        (UINT64_C(2) << 61) | (UINT64_C(16) << 53) | (UINT64_C(1) << 52) |
            (UINT64_C(7) << 32) | (UINT64_C(4) << 27) | 213u,
        W64(204cc0c0, 5151eeee), /* mov.u32u32 r48.x, immediate */
        W64(202880c0, 00000021), /* mov.u16u16 hr48.x, hc[33] */
        W64(200cc008, 000000c0), /* read both halves in each lane */
        END,
    };

    /* Test both DESC_SIZE=3 (64B) and DESC_SIZE=1 (16B) bindless UBO bases. */
    for (unsigned mode = 0; mode < 2; mode++) {
        ExtFixture *f = ext_fixture(65, 1, 2, 1);
        uint64_t stride = mode == 0 ? 64u : 16u;
        uint32_t desc_bits = mode == 0 ? 3u : 1u;
        uint64_t table_va = EXT_DATA_VA;
        uint64_t ubo_va = EXT_DATA_VA + 512u;
        /* Limit mapped memory right at ubo_va + 16 so over-reads would fault! */
        f->mem_limit = 512u + 16u;
        ext_wr64(f, ADRENO_SP_CS_BINDLESS_BASE, table_va | desc_bits);
        ext_wr64(f, ADRENO_SP_HLSQ_CS_BINDLESS_BASE, table_va | desc_bits);
        /* Descriptor index 2: 1 vec4 (16 bytes) at ubo_va */
        uint8_t *desc = f->mem + 2 * stride;
        ext_u32(desc, (uint32_t)ubo_va);
        ext_u32(desc + 4, (uint32_t)((ubo_va >> 32) & 0x1ffffu) | (1u << 17));
        ext_u32(f->mem + 512u, 0xabcd1234u);
        ext_u32(f->mem + 516u, 0xdeadbeefu);
        ext_program(f, code, sizeof(code) / sizeof(code[0]));

        AdrenoSPLimits limits = ADRENO_SP_DEFAULT_LIMITS;
        limits.group_scalar = true;
        AdrenoSPResult r;
        CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) ==
              ADRENO_SP_COMPLETE);
        CHECK(r.groups_completed == 2 && r.invocations_completed == 130);
        CHECK(r.scalar_instructions == 6 && f->shared[21] == 0xabcdu);
        CHECK(f->fibers[0].r[8] == 0x5151abcdu);
        CHECK(f->fibers[64].r[8] == 0x5151abcdu);
        CHECK(f->fibers[0].r[4] == 0xabcd1234u);
        CHECK(f->fibers[0].r[5] == 0u);
        CHECK(f->fibers[0].r[6] == 0xabcd1234u);
        CHECK(f->fibers[0].r[7] == 0xabcdu);
        CHECK(f->fibers[64].r[7] == 0xabcdu);
        CHECK(r.global_loads == 2 && r.global_bytes_read == 20);

        /* Both the preamble and all lanes consume private initializers. */
        const uint64_t initialized[] = {
            enc_mov_u32_imm(9, 0x11223344), enc_mov_u32_imm(10, 0xa5a5),
            W64(13821000, 00000004), /* (sy)(ss)shps +4 */
            W64(02820000, 00000003), /* getone +3 */
            W64(c7060001, 01800012), /* stc.u32 c[1], r2.y, 1 */
            W64(14021000, 00000000), /* shpe */
            enc_mov_u32_const(4, 1), END,
        };
        ext_program(f, initialized, sizeof(initialized) / sizeof(initialized[0]));
        CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) == ADRENO_SP_COMPLETE);
        CHECK(r.instructions == 6 + 130 * 5);
        CHECK(f->fibers[0].r[4] == 0x11223344 && f->fibers[64].r[10] == 0xa5a5);

        /* A lane-dependent MOV must not enable preamble execution. */
        const uint64_t dependent[] = {
            W64(200cc009, 00000000), /* mov.u32u32 r2.y, r0.x */
            W64(03820000, 00000002), W64(14021000, 00000000), END,
        };
        ext_program(f, dependent, sizeof(dependent) / sizeof(dependent[0]));
        CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) == ADRENO_SP_IR3_FAULT);
        CHECK(r.ir3_status == ADRENO_IR3_UNSUPPORTED && r.fault_pc == 1);

        /* The same packed half constant remains available after lane 0 exits. */
        const uint64_t early[] = {
            code[0], code[1], code[2], code[3], code[4], code[5], code[6],
            W64(429400f8, 20000000), W64(00800000, 00000003),
            W64(202880c0, 00000021), W64(200cc008, 000000c0), END,
        };
        ext_program(f, early, sizeof(early) / sizeof(early[0]));
        CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) ==
              ADRENO_SP_COMPLETE);
        CHECK(r.scalar_instructions == 2 && r.invocations_completed == 130);
        CHECK(!f->fibers[0].r[8] && f->fibers[64].r[8] == 0xabcd);

        /* A skipped word is not a zero-filled UBO tail. */
        const uint64_t missing[] = {
            W64(03820000, 00000002), W64(14021000, 00000000),
            enc_mov_u32_const(4, 2), END,
        };
        ext_program(f, missing, sizeof(missing) / sizeof(missing[0]));
        CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) ==
              ADRENO_SP_IR3_FAULT);
        CHECK(r.ir3_status == ADRENO_IR3_BAD_CONSTANT && r.fault_pc == 2);
        const uint64_t partial[] = {
            W64(03820000, 00000005), W64(02820000, 00000004),
            W64(c02604c0, 00c78900), W64(c7060001, 01800180),
            W64(14021000, 00000000),
            W64(202889c0, 00000003), /* hc[3] valid, hc[4] missing */
            END,
        };
        ext_program(f, partial, sizeof(partial) / sizeof(partial[0]));
        CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) ==
              ADRENO_SP_IR3_FAULT);
        CHECK(r.ir3_status == ADRENO_IR3_BAD_CONSTANT && r.fault_pc == 5);
        CHECK(!f->shared[0] && !r.scalar_instructions);
        ext_wr(f, ADRENO_SP_CS_CTRL1, 0x61u);
        CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) ==
              ADRENO_SP_UNSUPPORTED_CONFIG);
        free(f);
    }

    /* Fail-closed checks: missing BINDLESS_UBO, HLSQ mirror mismatch, bad DESC_SIZE=2, unmapped desc. */
    for (unsigned neg = 0; neg < 4; neg++) {
        ExtFixture *f = ext_fixture(1, 1, 1, 1);
        uint64_t table_va = EXT_DATA_VA;
        ext_wr64(f, ADRENO_SP_CS_BINDLESS_BASE, table_va | 3u);
        ext_wr64(f, ADRENO_SP_HLSQ_CS_BINDLESS_BASE, table_va | 3u);
        if (neg == 0) {
            ext_wr(f, ADRENO_SP_CS_CONFIG, 0x107u); /* no BINDLESS_UBO */
        } else if (neg == 1) {
            ext_wr64(f, ADRENO_SP_HLSQ_CS_BINDLESS_BASE, (table_va + 64u) | 3u);
        } else if (neg == 2) {
            ext_wr64(f, ADRENO_SP_CS_BINDLESS_BASE, table_va | 2u);
            ext_wr64(f, ADRENO_SP_HLSQ_CS_BINDLESS_BASE, table_va | 2u);
        } else {
            f->mem_limit = 64u; /* index 2 at +128 is unmapped */
        }
        ext_program(f, code, sizeof(code) / sizeof(code[0]));
        AdrenoSPLimits limits = ADRENO_SP_DEFAULT_LIMITS;
        limits.group_scalar = true;
        AdrenoSPResult r;
        CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) ==
              ADRENO_SP_IR3_FAULT);
        if (neg < 3) {
            CHECK(r.ir3_status == ADRENO_IR3_UNSUPPORTED);
            if (neg == 1) {
                CHECK(r.fault_register == ADRENO_SP_HLSQ_CS_BINDLESS_BASE);
            }
        } else {
            CHECK(r.ir3_status == ADRENO_IR3_GLOBAL_FAULT);
            CHECK(r.fault_address == table_va + 128u);
        }
        free(f);
    }
    passed++;
}

static void retired_group_lanes(void)
{
    /* The first lane of each row exits. Its r1.x stays zero while the
     * remaining lanes move a common value and increment it once. */
    uint64_t code[] = {
        W64(429400f8, 20000000), /* cmps.u.eq p0.x, r0.x, 0 */
        W64(00800000, 00000005), /* br p0.x, +5 */
        enc_mov_u32_imm(4, 41),
        W64(200cc0c0, 00000004), /* mov.u32u32 r48.x, r1.x */
        W64(421000c1, 200100c0), /* add.u r48.y, r48.x, 1 */
        W64(200cc008, 000000c1),
        END,
    };
    ExtFixture *f = ext_fixture(4, 32, 1, 1);
    AdrenoSPLimits limits = ADRENO_SP_DEFAULT_LIMITS;
    AdrenoSPResult r;
    limits.group_scalar = true;
    limits.instruction_budget = 32 * 3 + 96 * 7;
    ext_program(f, code, 7);
    CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) == ADRENO_SP_COMPLETE);
    CHECK(r.instructions == limits.instruction_budget && r.scalar_instructions == 2);
    CHECK(r.invocations_completed == 128 && f->shared[1] == 42);
    for (unsigned i = 0; i < 128; i++) {
        CHECK(f->fibers[i].executed == (i % 4 ? 7 : 3));
        CHECK(f->fibers[i].r[8] == (i % 4 ? 42 : 0));
    }

    limits.instruction_budget = 128 * 3 + 95;
    CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) == ADRENO_SP_RESOURCE_LIMIT);
    CHECK(r.instructions == 384 && !r.scalar_instructions && !f->shared[0]);
    CHECK(r.fault_fiber == 1 && r.fault_pc == 3 && r.ir3_status == ADRENO_IR3_BUDGET);

    limits.instruction_budget = 1000;
    code[3] = W64(200cc0c0, 00000000); /* Local IDs disagree among live lanes. */
    ext_program(f, code, 7);
    CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) == ADRENO_SP_IR3_FAULT);
    CHECK(r.ir3_status == ADRENO_IR3_UNSUPPORTED && !f->shared[0]);

    code[2] = W64(429400f8, 20010000); /* Split the remaining lanes at x=1. */
    code[3] = W64(00800000, 00000002);
    code[4] = enc_mov_u32_imm(192, 1);
    code[5] = enc_mov_u32_imm(192, 1);
    ext_program(f, code, 7);
    CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) == ADRENO_SP_IR3_FAULT);
    CHECK(!r.scalar_instructions && !f->shared[0]);
    code[4] = W64(f0420000, 00000000); /* A waiting barrier is not END. */
    ext_program(f, code, 7);
    CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) == ADRENO_SP_IR3_FAULT);
    CHECK(!r.barriers && !r.scalar_instructions && !f->shared[0]);
    free(f);
    passed++;
}

static void compute_group_scalar_scope(void)
{
    const uint64_t local_id[] = {
        W64(421000c0, 20000000), /* add.u r48.x, r0.x, 0 */
        END,
    };
    const uint64_t divergent[] = {
        W64(429400f8, 20000000), /* cmps.u.eq p0.x, r0.x, 0 */
        W64(00800000, 00000002), /* br p0.x, +2 */
        W64(421000c0, 20012001), /* add.u r48.x, 1, 1 */
        END,
    };
    AdrenoSPLimits limits = ADRENO_SP_DEFAULT_LIMITS;
    limits.group_scalar = true;
    for (unsigned n = 0; n < 3; n++) {
        ExtFixture *f = ext_fixture(n == 1 ? 65 : 2, 1, 1, 1);
        AdrenoSPResult r;
        if (n == 2) {
            ext_wr(f, ADRENO_SP_CS_CTRL0, 0x80100400u);
            ext_wr(f, ADRENO_SP_HLSQ_CS_CNTL1, 0x2fcu);
        }
        ext_program(f, local_id, 2);
        CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) == ADRENO_SP_IR3_FAULT);
        CHECK(r.ir3_status == ADRENO_IR3_UNSUPPORTED && r.fault_pc == 0);
        CHECK(!r.scalar_instructions && !f->shared[0]);
        const uint64_t lane_mov[] = { W64(200cc0c0, 00000000), END };
        ext_program(f, lane_mov, 2);
        CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) == ADRENO_SP_IR3_FAULT);
        CHECK(r.ir3_status == ADRENO_IR3_UNSUPPORTED && r.fault_pc == 0);
        CHECK(!r.scalar_instructions && !f->shared[0]);
        const uint64_t narrow[] = {
            enc_mov_u32_imm(4, 0x13572468),
            W64(200c80c1, 00000004), /* mov.u32u16 hr48.y, r1.x */
            W64(200cc008, 000000c0), END,
        };
        ext_program(f, narrow, 4);
        CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) == ADRENO_SP_COMPLETE);
        CHECK(r.scalar_instructions == 1 && f->shared[0] == 0x24680000);
        CHECK(f->fibers[n == 1 ? 64 : 1].r[8] == 0x24680000);
        const uint64_t shared_mov[] = {
            enc_mov_u32_imm(192, 0x12345678),
            enc_mov_u32_imm(195, 0x8765abcd),
            W64(200cc0c1, 000000c3), /* mov.u32u32 r48.y, r48.w */
            W64(200880c0, 000000c2), /* mov.u16u16 hr48.x, hr48.z */
            W64(200cc008, 000000c0), END,
        };
        ext_program(f, shared_mov, 6);
        CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) == ADRENO_SP_COMPLETE);
        CHECK(r.scalar_instructions == 4 && f->shared[0] == 0x1234abcd);
        CHECK(f->shared[1] == 0x8765abcd);
        CHECK(f->fibers[n == 1 ? 64 : 1].r[8] == 0x1234abcd);
        const uint64_t diverging_repeat[] = {
            enc_mov_u32_imm(4, 7),
            W64(200cc005, 00000000), /* r1.y = local_id.x */
            W64(200c89c0, 00000004), /* second component differs */
            END,
        };
        ext_program(f, diverging_repeat, 4);
        CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) == ADRENO_SP_IR3_FAULT);
        CHECK(r.ir3_status == ADRENO_IR3_UNSUPPORTED && r.fault_pc == 2);
        CHECK(!r.scalar_instructions && !f->shared[0]);
        ext_program(f, divergent, 4);
        if (n == 0) { /* Single THREAD64 wave still requires all lanes. */
            CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) ==
                  ADRENO_SP_IR3_FAULT);
            CHECK(r.ir3_status == ADRENO_IR3_UNSUPPORTED && r.fault_pc == 2);
            CHECK(!r.scalar_instructions && !f->shared[0]);
        } else {
            CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) ==
                  ADRENO_SP_COMPLETE);
            CHECK(r.scalar_instructions == 1 && f->shared[0] == 2);
            CHECK(r.instructions == (n == 1 ? 65 : 2) * 4 - 1);
        }
        free(f);
    }
    passed++;
}

static void compute_texture_sampling_and_fail_closed(void)
{
    /*
     * Bindless GETSIZE + SAM (RGBA8 0x30) + ISAM (RGBA16_UNORM 0x60 + OOB zero)
     * plus direct non-bindless compute texture sampling.
     */
    const uint64_t bindless_code[] = {
        enc_mov_f32_imm(4, 0.25f),  /* r1.x = u */
        enc_mov_f32_imm(5, 0.25f),  /* r1.y = v */
        enc_mov_u32_imm(6, 0),      /* r1.z = ix = 0 */
        enc_mov_u32_imm(7, 0),      /* r1.w = iy = 0 */
        enc_mov_u32_imm(20, 99),    /* r5.x = oob x */
        enc_mov_u32_imm(21, 99),    /* r5.y = oob y */
        /* r2.xyzw (8) = sam.b.f32 (desc_mode=6 imm, base=0, samp=0, tex=1) */
        enc_cat5_bindless_sp(ADRENO_IR3_TEX_SAM, 1, 0xf, 8, 6, 0,
                             (1u << 4) | 0u, 4, 0, true),
        /* r3.xyzw (12) = isam.b.f32 (tex=2, RGBA16_UNORM) */
        enc_cat5_bindless_sp(ADRENO_IR3_TEX_ISAM, 1, 0xf, 12, 6, 0,
                             (2u << 4) | 0u, 6, 0, true),
        /* r4.xyzw (16) = getsize.b.u32 (tex=1) */
        enc_cat5_bindless_sp(ADRENO_IR3_TEX_GETSIZE, 3, 0xf, 16, 6, 0,
                             (1u << 4) | 0u, 6, 0, true),
        /* r6.xyzw (24) = isam.b.f32 OOB -> robust zeros */
        enc_cat5_bindless_sp(ADRENO_IR3_TEX_ISAM, 1, 0xf, 24, 6, 0,
                             (2u << 4) | 0u, 20, 0, true),
        END,
    };

    ExtFixture *f = ext_fixture(1, 1, 1, 1);
    uint64_t table_va = EXT_DATA_VA;
    uint64_t tex1_va = EXT_DATA_VA + 512u;
    uint64_t tex2_va = EXT_DATA_VA + 1024u;
    ext_wr64(f, ADRENO_SP_CS_BINDLESS_BASE, table_va | 3u);
    ext_wr64(f, ADRENO_SP_HLSQ_CS_BINDLESS_BASE, table_va | 3u);

    /* Slot 0: NEAREST CLAMP_TO_EDGE sampler */
    ext_u32(f->mem + 0, (1u << 5) | (1u << 8));
    /* Slot 1: 2x2 RGBA8 (0x30), linear pitch=64 */
    uint8_t *t1 = f->mem + 64u;
    ext_u32(t1 + 0, (0x30u << 22) | (0u << 4) | (1u << 7) | (2u << 10) | (3u << 13));
    ext_u32(t1 + 4, 2u | (2u << 15));
    ext_u32(t1 + 8, (1u << 29) | (64u << 7));
    ext_u32(t1 + 16, (uint32_t)(tex1_va & ~UINT64_C(0x1f)));
    ext_u32(t1 + 20, (uint32_t)((tex1_va >> 32) & 0x1ffffu) | (1u << 17));
    f->mem[512] = 255; f->mem[513] = 0; f->mem[514] = 128; f->mem[515] = 255;

    /* Slot 2: 2x2 RGBA16_UNORM (0x60), linear pitch=64 */
    uint8_t *t2 = f->mem + 128u;
    ext_u32(t2 + 0, (0x60u << 22) | (0u << 4) | (1u << 7) | (2u << 10) | (3u << 13));
    ext_u32(t2 + 4, 2u | (2u << 15));
    ext_u32(t2 + 8, (1u << 29) | (64u << 7));
    ext_u32(t2 + 16, (uint32_t)(tex2_va & ~UINT64_C(0x1f)));
    ext_u32(t2 + 20, (uint32_t)((tex2_va >> 32) & 0x1ffffu) | (1u << 17));
    ext_u32(f->mem + 1024, 0x0000ffffu); /* R=1.0, G=0.0 */
    ext_u32(f->mem + 1028, 0xffff8000u); /* B=~0.5, A=1.0 */

    ext_program(f, bindless_code, sizeof(bindless_code) / sizeof(bindless_code[0]));
    AdrenoSPLimits limits = ADRENO_SP_DEFAULT_LIMITS;
    AdrenoSPResult r;
    CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) == ADRENO_SP_COMPLETE);
    CHECK(r.texture_samples == 4);
    CHECK(fabsf(ext_bits_f32(f->fibers[0].r[8]) - 1.0f) < 1e-4f);
    CHECK(fabsf(ext_bits_f32(f->fibers[0].r[9]) - 0.0f) < 1e-4f);
    CHECK(fabsf(ext_bits_f32(f->fibers[0].r[10]) - (128.0f / 255.0f)) < 1e-4f);
    CHECK(fabsf(ext_bits_f32(f->fibers[0].r[11]) - 1.0f) < 1e-4f);
    CHECK(fabsf(ext_bits_f32(f->fibers[0].r[12]) - 1.0f) < 1e-4f);
    CHECK(fabsf(ext_bits_f32(f->fibers[0].r[13]) - 0.0f) < 1e-4f);
    CHECK(fabsf(ext_bits_f32(f->fibers[0].r[14]) - (32768.0f / 65535.0f)) < 1e-4f);
    CHECK(fabsf(ext_bits_f32(f->fibers[0].r[15]) - 1.0f) < 1e-4f);
    CHECK(f->fibers[0].r[16] == 2u && f->fibers[0].r[17] == 2u &&
          f->fibers[0].r[18] == 1u && f->fibers[0].r[19] == 1u);
    CHECK(f->fibers[0].r[24] == 0u && f->fibers[0].r[25] == 0u &&
          f->fibers[0].r[26] == 0u && f->fibers[0].r[27] == 0u);

    /* RG16F fills missing B/A before swizzling. Negative R survives ISAM. */
    ext_u32(t2, (0x45u << 22) | (0x688u << 4));
    ext_u32(f->mem + 1024, 0x3400b800u);
    CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) == ADRENO_SP_COMPLETE);
    CHECK(f->fibers[0].r[12] == ext_f32_bits(-0.5f));
    CHECK(f->fibers[0].r[13] == ext_f32_bits(0.25f));
    CHECK(f->fibers[0].r[14] == 0 && f->fibers[0].r[15] == ext_f32_bits(1.0f));
    t2[0] |= 4; /* sRGB is not defined for RG16F. */
    CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) == ADRENO_SP_IR3_FAULT);
    CHECK(r.ir3_status == ADRENO_IR3_UNSUPPORTED);
    ext_u32(t2, (0x60u << 22) | (0x688u << 4));

    /* Bindless SAML.O (LOD + texel offset +1 in X -> reads texel (1, 0) = green) */
    f->mem[516] = 0; f->mem[517] = 255; f->mem[518] = 0; f->mem[519] = 255;
    const uint64_t samlo_code[] = {
        enc_mov_f32_imm(4, 0.25f),  /* r1.x = u */
        enc_mov_f32_imm(5, 0.25f),  /* r1.y = v */
        enc_mov_u32_imm(12, 1),     /* r3.x = off_x = +1 */
        enc_mov_u32_imm(13, 0),     /* r3.y = off_y = 0 */
        enc_mov_f32_imm(14, 0.0f),  /* r3.z = lod = 0.0 */
        /* saml.o.b.f32 r2.xyzw (8), r1.xy (4), r3.xyz (12), imm(tex=1, samp=0) */
        enc_cat5_bindless_sp(ADRENO_IR3_TEX_SAML, 1, 0xf, 8, 6, 0,
                             (1u << 4) | 0u, 4, 12, true) | (UINT64_C(1) << 52),
        END,
    };
    ext_program(f, samlo_code, sizeof(samlo_code) / sizeof(samlo_code[0]));
    CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) == ADRENO_SP_COMPLETE);
    CHECK(fabsf(ext_bits_f32(f->fibers[0].r[8]) - 0.0f) < 1e-4f);
    CHECK(fabsf(ext_bits_f32(f->fibers[0].r[9]) - 1.0f) < 1e-4f);
    CHECK(fabsf(ext_bits_f32(f->fibers[0].r[10]) - 0.0f) < 1e-4f);
    CHECK(fabsf(ext_bits_f32(f->fibers[0].r[11]) - 1.0f) < 1e-4f);

    /* Direct non-bindless compute texture (SP_CS_TEXMEMOBJ_BASE / SAMPLER_BASE) */
    const uint64_t direct_code[] = {
        enc_mov_f32_imm(4, 0.25f),
        enc_mov_f32_imm(5, 0.25f),
        enc_cat5_direct_sp(ADRENO_IR3_TEX_SAM, 1, 0xf, 8, 0, 0, 4, 0, true),
        END,
    };
    ext_wr(f, ADRENO_SP_CS_CONFIG, 0x100u | (1u << 9) | (1u << 17));
    ext_wr64(f, ADRENO_SP_CS_SAMPLER_BASE, table_va);
    ext_wr64(f, ADRENO_SP_CS_TEXMEMOBJ_BASE, table_va + 64u);
    ext_program(f, direct_code, sizeof(direct_code) / sizeof(direct_code[0]));
    CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) == ADRENO_SP_COMPLETE);
    CHECK(fabsf(ext_bits_f32(f->fibers[0].r[8]) - 1.0f) < 1e-4f);
    CHECK(fabsf(ext_bits_f32(f->fibers[0].r[10]) - (128.0f / 255.0f)) < 1e-4f);

    /* A green 1x1 mip follows both 64-byte rows of the base level. */
    t1[2] |= 1u;
    ext_u32(f->mem + 512 + 128, 0xff00ff00u);
    ext_u32(f->mem + 4, (256u << 20) | (256u << 8)); /* min = max = 1 */
    CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) == ADRENO_SP_COMPLETE);
    CHECK(f->fibers[0].r[8] == 0 && f->fibers[0].r[9] == ext_f32_bits(1.0f));
    ext_u32(f->mem + 4, 256u << 20); /* min > max */
    CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) == ADRENO_SP_IR3_FAULT);
    CHECK(r.ir3_status == ADRENO_IR3_UNSUPPORTED);

    ext_program(f, bindless_code, sizeof(bindless_code) / sizeof(bindless_code[0]));
    ext_wr(f, ADRENO_SP_CS_CONFIG, 0x10fu);
    ext_u32(f->mem + 4, 256u << 8);
    ext_u32(t1 + 24, 256u); /* texture minimum LOD = 1 */
    CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) == ADRENO_SP_COMPLETE);
    CHECK(f->fibers[0].r[8] == 0 && f->fibers[0].r[9] == ext_f32_bits(1.0f));
    ext_u32(t1 + 24, 128u);
    f->mem[0] |= 1u; /* linear mip interpolation at LOD 0.5 */
    CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) == ADRENO_SP_COMPLETE);
    CHECK(f->fibers[0].r[8] == ext_f32_bits(0.5f));
    CHECK(f->fibers[0].r[9] == ext_f32_bits(0.5f));
    f->mem[0] &= ~1u;
    ext_u32(f->mem + 4, 0);
    ext_u32(t1 + 24, 0);

    /* Fail-closed: unsupported format (0x7f), missing BINDLESS_SAMP, missing BINDLESS_TEX, unmapped desc. */
    ext_u32(t1 + 0, (0x7fu << 22) | (0u << 4) | (1u << 7) | (2u << 10) | (3u << 13));
    CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) == ADRENO_SP_IR3_FAULT);
    CHECK(r.ir3_status == ADRENO_IR3_UNSUPPORTED);

    ext_u32(t1 + 0, (0x30u << 22) | (0u << 4) | (1u << 7) | (2u << 10) | (3u << 13));
    ext_wr(f, ADRENO_SP_CS_CONFIG, 0x10du); /* no BINDLESS_SAMP */
    CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) == ADRENO_SP_IR3_FAULT);
    CHECK(r.ir3_status == ADRENO_IR3_BAD_MEMORY);

    ext_wr(f, ADRENO_SP_CS_CONFIG, 0x10eu); /* no BINDLESS_TEX */
    CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) == ADRENO_SP_IR3_FAULT);
    CHECK(r.ir3_status == ADRENO_IR3_UNSUPPORTED);

    ext_wr(f, ADRENO_SP_CS_CONFIG, 0x10fu);
    f->mem_limit = 64u; /* slot 1 at +64 unmapped */
    CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) == ADRENO_SP_IR3_FAULT);
    CHECK(r.ir3_status == ADRENO_IR3_GLOBAL_FAULT && r.fault_address == table_va + 64u);
    free(f);
    passed++;
}

static void compute_typed_2d_image_store_load_and_resinfo(void)
{
    /*
     * RESINFO.B + STIB.B.typed.2d.f32.4 (in-bounds & OOB no-op) +
     * LDIB.B.typed.2d.f32.4 (round-trip & OOB zero) on BGRA8 linear (swap=1).
     */
    const uint64_t code[] = {
        enc_mov_u32_imm(4, 1),       /* r1.x = x = 1 */
        enc_mov_u32_imm(5, 0),       /* r1.y = y = 0 */
        enc_mov_u32_imm(6, 9),       /* r1.z = oob x */
        enc_mov_u32_imm(7, 9),       /* r1.w = oob y */
        enc_mov_f32_imm(8, 1.0f),    /* r2.x = R */
        enc_mov_f32_imm(9, 0.5f),    /* r2.y = G */
        enc_mov_f32_imm(10, 0.0f),   /* r2.z = B */
        enc_mov_f32_imm(11, 1.0f),   /* r2.w = A */
        /* resinfo.b.untyped.2d.u32 r3.xyz (12), uav 0 */
        enc_cat6_ibo_sp(0x0f, 0, 2, false, 1, 0, 12, 0, 3),
        /* stib.b.typed.2d.f32.4 r2.xyzw (8), r1.xy (4), uav 0 */
        enc_cat6_ibo_sp(0x1d, 0, 2, true, 4, 4, 8, 0, 1),
        /* stib.b.typed.2d.f32.4 OOB r2.xyzw (8), r1.zw (6), uav 0 -> silent no-op */
        enc_cat6_ibo_sp(0x1d, 0, 2, true, 4, 6, 8, 0, 1),
        /* ldib.b.typed.2d.f32.4 r4.xyzw (16), r1.xy (4), uav 0 */
        enc_cat6_ibo_sp(0x06, 0, 2, true, 4, 4, 16, 0, 1),
        /* ldib.b.typed.2d.f32.4 OOB r5.xyzw (20), r1.zw (6), uav 0 -> robust zeros */
        enc_cat6_ibo_sp(0x06, 0, 2, true, 4, 6, 20, 0, 1),
        END,
    };

    ExtFixture *f = ext_fixture(1, 1, 1, 1);
    uint64_t table_va = EXT_DATA_VA;
    uint64_t img_va = EXT_DATA_VA + 512u;
    ext_wr64(f, ADRENO_SP_CS_BINDLESS_BASE, table_va | 3u);
    ext_wr64(f, ADRENO_SP_HLSQ_CS_BINDLESS_BASE, table_va | 3u);

    /* UAV 0: 4x2 BGRA8 (fmt=0x30, swap=1), linear pitch=64 */
    ext_u32(f->mem + 0, (1u << 30) | (0x30u << 22) | (0u << 4) | (1u << 7) |
                        (2u << 10) | (3u << 13));
    ext_u32(f->mem + 4, 4u | (2u << 15));
    ext_u32(f->mem + 8, (1u << 29) | (64u << 7));
    ext_u32(f->mem + 16, (uint32_t)(img_va & ~UINT64_C(0x1f)));
    ext_u32(f->mem + 20, (uint32_t)((img_va >> 32) & 0x1ffffu) | (1u << 17));

    ext_program(f, code, sizeof(code) / sizeof(code[0]));
    AdrenoSPLimits limits = ADRENO_SP_DEFAULT_LIMITS;
    AdrenoSPResult r;
    CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) == ADRENO_SP_COMPLETE);
    /* RESINFO returned (4, 2, 1) */
    CHECK(f->fibers[0].r[12] == 4u && f->fibers[0].r[13] == 2u &&
          f->fibers[0].r[14] == 1u);
    /* Stored pixel (1, 0) in BGRA8 memory: [B=0, G=128, R=255, A=255] */
    const uint8_t *px = f->mem + 512u + 4u;
    CHECK(px[0] == 0 && px[1] == 128 && px[2] == 255 && px[3] == 255);
    /* Round-trip LDIB read back RGBA(1.0, 128/255, 0.0, 1.0) */
    CHECK(fabsf(ext_bits_f32(f->fibers[0].r[16]) - 1.0f) < 1e-4f);
    CHECK(fabsf(ext_bits_f32(f->fibers[0].r[17]) - (128.0f / 255.0f)) < 1e-4f);
    CHECK(fabsf(ext_bits_f32(f->fibers[0].r[18]) - 0.0f) < 1e-4f);
    CHECK(fabsf(ext_bits_f32(f->fibers[0].r[19]) - 1.0f) < 1e-4f);
    /* OOB LDIB returned zeros */
    CHECK(f->fibers[0].r[20] == 0u && f->fibers[0].r[21] == 0u &&
          f->fibers[0].r[22] == 0u && f->fibers[0].r[23] == 0u);
    CHECK(r.global_bytes_written == 4);

    /* A two-component store must update both 16-bit channels and no neighbour. */
    const uint64_t rg_code[] = {
        enc_mov_u32_imm(4, 1), enc_mov_u32_imm(5, 0),
        enc_mov_f32_imm(8, -0.5f), enc_mov_f32_imm(9, 0.25f),
        enc_cat6_ibo_sp(0x1d, 0, 2, true, 2, 4, 8, 0, 1),
        enc_cat6_ibo_sp(0x06, 0, 2, true, 4, 4, 16, 0, 1), END,
    };
    ext_u32(f->mem, (0x45u << 22) | (0x688u << 4));
    memset(f->mem + 512, 0xa5, 64);
    ext_program(f, rg_code, sizeof(rg_code) / sizeof(rg_code[0]));
    CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) == ADRENO_SP_COMPLETE);
    CHECK(!memcmp(px, "\0\xb8\0\x34", 4) && px[-1] == 0xa5 && px[4] == 0xa5);
    CHECK(f->fibers[0].r[16] == ext_f32_bits(-0.5f));
    CHECK(f->fibers[0].r[17] == ext_f32_bits(0.25f));
    CHECK(f->fibers[0].r[18] == 0 && f->fibers[0].r[19] == ext_f32_bits(1.0f));
    ext_program(f, code, sizeof(code) / sizeof(code[0]));

    /*
     * A tiled, compressed RGBA16F image whose flag nobody initialized (0x05):
     * a store makes the block a plain one, a load of it fails.
     */
    const uint64_t ubwc_code[] = {
        enc_mov_u32_imm(4, 1), enc_mov_u32_imm(5, 0),
        enc_mov_f32_imm(8, -0.5f), enc_mov_f32_imm(9, 0.25f),
        enc_mov_f32_imm(10, 1.0f), enc_mov_f32_imm(11, 0.5f),
        enc_cat6_ibo_sp(0x1d, 0, 2, true, 4, 4, 8, 0, 1),
        enc_cat6_ibo_sp(0x06, 0, 2, true, 4, 4, 16, 0, 1), END,
    };
    uint8_t *flag = f->mem + 512 + 256;
    ext_u32(f->mem, 3u | (0x62u << 22) | (0x688u << 4));
    ext_u32(f->mem + 8, (1u << 29) | (512u << 7) | 3u);
    ext_u32(f->mem + 12, 1u << 28);
    ext_u32(f->mem + 28, (uint32_t)((img_va + 256u) & ~UINT64_C(0x1f)));
    ext_u32(f->mem + 32, (uint32_t)(((img_va + 256u) >> 32) & 0x1ffffu));
    ext_u32(f->mem + 40, 1u);
    memset(f->mem + 512, 0xa5, 256);
    *flag = 0x05;
    ext_program(f, ubwc_code, sizeof(ubwc_code) / sizeof(ubwc_code[0]));
    CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) == ADRENO_SP_COMPLETE);
    CHECK(!*flag && r.global_bytes_written == 9);
    CHECK(!memcmp(f->mem + 512 + 8, "\0\xb8\0\x34\0\x3c\0\x38", 8));
    CHECK(f->mem[512] == 0xa5 && f->fibers[0].r[18] == ext_f32_bits(1.0f));
    *flag = 0x05;
    ext_program(f, (const uint64_t[]) {
        enc_mov_u32_imm(4, 1), enc_mov_u32_imm(5, 0),
        enc_cat6_ibo_sp(0x06, 0, 2, true, 4, 4, 16, 0, 1), END }, 4);
    CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) == ADRENO_SP_IR3_FAULT);
    CHECK(r.ir3_status == ADRENO_IR3_UNSUPPORTED && *flag == 0x05);
    memset(f->mem, 0, 64);
    ext_u32(f->mem + 4, 4u | (2u << 15));
    ext_u32(f->mem + 8, (1u << 29) | (64u << 7));
    ext_u32(f->mem + 16, (uint32_t)(img_va & ~UINT64_C(0x1f)));
    ext_u32(f->mem + 20, (uint32_t)((img_va >> 32) & 0x1ffffu) | (1u << 17));
    ext_program(f, code, sizeof(code) / sizeof(code[0]));

    /* A float store into an integer image must leave memory untouched. */
    ext_u32(f->mem, (0x83u << 22) | (0x688u << 4));
    memset(f->mem + 512u, 0xa5, 64);
    CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) == ADRENO_SP_IR3_FAULT);
    CHECK(r.ir3_status == ADRENO_IR3_UNSUPPORTED && !r.global_bytes_written);
    for (unsigned i = 0; i < 64; i++) {
        CHECK(f->mem[512u + i] == 0xa5);
    }

    /* Fail-closed: unsupported format 0x7f, missing BINDLESS_UAV */
    ext_u32(f->mem + 0, (0x7fu << 22) | (0u << 4) | (1u << 7) |
                        (2u << 10) | (3u << 13));
    CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) == ADRENO_SP_IR3_FAULT);
    CHECK(r.ir3_status == ADRENO_IR3_UNSUPPORTED);

    ext_u32(f->mem + 0, (1u << 30) | (0x30u << 22) | (0u << 4) | (1u << 7) |
                        (2u << 10) | (3u << 13));
    ext_wr(f, ADRENO_SP_CS_CONFIG, 0x10bu); /* no BINDLESS_UAV */
    CHECK(adreno_sp_compute_dispatch(&ext_ops, f, &limits, &r) == ADRENO_SP_IR3_FAULT);
    CHECK(r.ir3_status == ADRENO_IR3_UNSUPPORTED);
    free(f);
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
    compute_preamble_ubo_and_group_scalar();
    retired_group_lanes();
    compute_group_scalar_scope();
    compute_texture_sampling_and_fail_closed();
    compute_typed_2d_image_store_load_and_resinfo();
    if (argc == 2) {
        original_zap(argv[1]);
    }
    printf("SP/HLSQ compute: %u groups passed; real register shapes, guest VA "
           "reads, persistent results and bounded faults\n", passed);
    return 0;
}
