/* SPDX-License-Identifier: MIT */
#include "hw/display/qcom-adreno-ir3.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(c) do { if (!(c)) { \
    fprintf(stderr, "%s:%d: %s\n", __func__, __LINE__, #c); abort(); \
} } while (0)

static void fault_without_register_commit(AdrenoIR3State *s, uint64_t word,
                                          AdrenoIR3Status expected)
{
    AdrenoIR3State before = *s;
    CHECK(adreno_ir3_step(s, word, 1) == expected);
    CHECK(s->pc == before.pc && s->executed == before.executed);
    CHECK(!memcmp(s->r, before.r, sizeof(s->r)));
    CHECK(!memcmp(s->h, before.h, sizeof(s->h)));
    CHECK(!memcmp(s->address, before.address, sizeof(s->address)));
    CHECK(!memcmp(s->predicate, before.predicate, sizeof(s->predicate)));
    CHECK(s->fault_instruction == word);
}

static void scalar_limits(void)
{
    AdrenoIR3State s;
    uint32_t value;
    adreno_ir3_init(&s, NULL, 0, false);
    CHECK(s.full_reg_count == 192 && s.half_reg_count == 192);
    CHECK(adreno_ir3_configure_registers(&s, 1, 1));
    CHECK(adreno_ir3_reg_write(&s, 3, false, 0x12345678));
    CHECK(adreno_ir3_reg_read(&s, 3, false, &value) && value == 0x12345678);
    CHECK(!adreno_ir3_reg_write(&s, 4, false, 9));
    CHECK(!adreno_ir3_reg_read(&s, 4, false, &value));
    CHECK(adreno_ir3_reg_write(&s, 3, true, 0x5678));
    CHECK(adreno_ir3_reg_read(&s, 3, true, &value) && value == 0x5678);
    CHECK(!adreno_ir3_reg_write(&s, 4, true, 9));
    CHECK(!adreno_ir3_reg_read(&s, 4, true, &value));
    CHECK(!adreno_ir3_configure_registers(&s, 49, 1));
    CHECK(!adreno_ir3_configure_registers(&s, 1, 49));
    CHECK(s.full_reg_count == 4 && s.half_reg_count == 4);

    adreno_ir3_init(&s, NULL, 0, true);
    CHECK(adreno_ir3_configure_registers(&s, 1, 63)); /* ignored when merged */
    CHECK(s.full_reg_count == 4 && s.half_reg_count == 8);
    CHECK(adreno_ir3_reg_write(&s, 7, true, 0xbeef));
    CHECK(s.r[3] == 0xbeef0000);
    CHECK(!adreno_ir3_reg_write(&s, 8, true, 1));
    CHECK(!adreno_ir3_reg_read(&s, 8, true, &value));
    CHECK(!adreno_ir3_reg_write(&s, 4, false, 1));
    CHECK(adreno_ir3_configure_registers(&s, 48, 0));
    CHECK(s.half_reg_count == 192);
    CHECK(adreno_ir3_reg_write(&s, 191, true, 0x1234));
    CHECK(!adreno_ir3_reg_read(&s, 192, true, &value));

    /* Registers global to the wave and address/predicate state are separate. */
    uint32_t shared[ADRENO_IR3_SHARED_DWORDS] = { 0x89abcdef };
    CHECK(adreno_ir3_configure_registers(&s, 0, 0));
    s.shared_registers = shared;
    s.shared_register_dwords = ADRENO_IR3_SHARED_DWORDS;
    CHECK(!adreno_ir3_reg_read(&s, 0, false, &value));
    CHECK(!adreno_ir3_reg_read(&s, 0, true, &value));
    CHECK(adreno_ir3_reg_read(&s, 192, false, &value) && value == 0x89abcdef);
    CHECK(!adreno_ir3_reg_write(&s, 192, false, 1));
    CHECK(!adreno_ir3_reg_read(&s, 224, false, &value));
    CHECK(adreno_ir3_reg_write(&s, 244, true, 7));
    CHECK(adreno_ir3_reg_read(&s, 244, true, &value) && value == 7);
    CHECK(adreno_ir3_reg_write(&s, 248, false, 1));
    CHECK(adreno_ir3_reg_read(&s, 248, false, &value) && value == 1);
}

static void direct_full_moves(void)
{
    AdrenoIR3State s;
    adreno_ir3_init(&s, NULL, 0, true);
    CHECK(adreno_ir3_configure_registers(&s, 2, 0));

    /* (rpt3)mov.f32f32 r0.y,(r)r0.x observes each preceding write. */
    s.r[0] = 0x7fc01234;
    CHECK(adreno_ir3_step(&s, UINT64_C(0x20044b0100000000), 3) ==
          ADRENO_IR3_RUNNING);
    for (unsigned i = 1; i <= 4; i++) {
        CHECK(s.r[i] == 0x7fc01234);
    }

    /* Immediate to the last vec4, then broadcast its last register. */
    CHECK(adreno_ir3_step(&s, UINT64_C(0x2055430480000001), 3) ==
          ADRENO_IR3_RUNNING);
    CHECK(adreno_ir3_step(&s, UINT64_C(0x200cc30000000007), 3) ==
          ADRENO_IR3_RUNNING);
    CHECK(s.pc == 3 && s.executed == 3);
    for (unsigned i = 0; i < 8; i++) {
        CHECK(s.r[i] == 0x80000001);
    }

    /* A direct immediate crossing the allocation must commit no writes. */
    adreno_ir3_init(&s, NULL, 0, false);
    CHECK(adreno_ir3_configure_registers(&s, 1, 0));
    fault_without_register_commit(&s, UINT64_C(0x204cc30211223344),
                                   ADRENO_IR3_BAD_REGISTER);

    /* A malformed source cannot wrap into the GPR range on a repeat. */
    adreno_ir3_init(&s, NULL, 0, false);
    fault_without_register_commit(&s, UINT64_C(0x20044b00ffffffff),
                                   ADRENO_IR3_BAD_ENCODING);
}

static void repeated_and_indirect_limits(void)
{
    const uint32_t constants[] = { 1, 2, 3, 4 };
    AdrenoIR3State s;
    adreno_ir3_init(&s, constants, 4, false);
    CHECK(adreno_ir3_configure_registers(&s, 1, 1));
    for (unsigned i = 0; i < 192; i++) s.r[i] = 0xa5a50000 + i;
    /* (rpt3) mov.f32f32 r0.z, (r)c0.x straddles the allocation. */
    fault_without_register_commit(&s, UINT64_C(0x20244b0200000000),
                                   ADRENO_IR3_BAD_REGISTER);
    adreno_ir3_init(&s, constants, 4, false);
    CHECK(adreno_ir3_configure_registers(&s, 1, 1));
    s.r[2] = 1; s.r[3] = 2;
    /* Repeated register source also crosses r0.w. */
    fault_without_register_commit(&s, UINT64_C(0x20044b0000000002),
                                   ADRENO_IR3_BAD_REGISTER);
    adreno_ir3_init(&s, constants, 4, false);
    CHECK(adreno_ir3_configure_registers(&s, 1, 1));
    s.address[0] = 4;
    /* mov.f32f32 r0.x, r<a0.x> */
    fault_without_register_commit(&s, UINT64_C(0x2004400000000800),
                                   ADRENO_IR3_BAD_REGISTER);
}

typedef struct Memory { unsigned reads; size_t expected_bytes; } Memory;
static bool read_memory(void *opaque, uint64_t va, void *data, size_t bytes)
{
    Memory *m = opaque;
    m->reads++;
    CHECK(va == 0x1000 && bytes == m->expected_bytes);
    for (size_t i = 0; i < bytes; i++) ((unsigned char *)data)[i] = i + 1;
    return true;
}
static const AdrenoIR3GlobalOps memory_ops = { .read = read_memory };

static void vector_load_limits(void)
{
    AdrenoIR3State s;
    Memory m = { .expected_bytes = 16 };
    adreno_ir3_init(&s, NULL, 0, true);
    CHECK(adreno_ir3_configure_registers(&s, 5, 0));
    s.global_ops = &memory_ops; s.global_opaque = &m;
    s.r[2] = 0x1000; s.r[3] = 0; s.r[17] = 0;
    s.r[18] = 0xdeadbeef; s.r[19] = 0xa5a5a5a5; s.r[20] = 0x12345678;
    /* Original native fixture LDG.A r4.y..r5.x needs six vec4 registers. */
    fault_without_register_commit(&s, UINT64_C(0xc002001104c08023),
                                   ADRENO_IR3_BAD_REGISTER);
    CHECK(m.reads == 0 && s.global_load_instructions == 0 &&
          s.global_bytes_read == 0);
    adreno_ir3_init(&s, NULL, 0, true);
    CHECK(adreno_ir3_configure_registers(&s, 6, 0));
    s.global_ops = &memory_ops; s.global_opaque = &m;
    s.r[2] = 0x1000;
    CHECK(adreno_ir3_step(&s, UINT64_C(0xc002001104c08023), 1) ==
          ADRENO_IR3_RUNNING);
    CHECK(m.reads == 1 && s.global_bytes_read == 16);
    CHECK(s.r[17] == 0x04030201 && s.r[20] == 0x100f0e0d);
    CHECK(!adreno_ir3_configure_registers(&s, 5, 0)); /* no mid-shader resize */

    /* Half destinations use their own scalar capacity, not the full limit. */
    m.reads = 0; m.expected_bytes = 2;
    adreno_ir3_init(&s, NULL, 0, true);
    CHECK(adreno_ir3_configure_registers(&s, 1, 0));
    s.global_ops = &memory_ops; s.global_opaque = &m; s.r[0] = 0x1000;
    CHECK(adreno_ir3_step(&s, UINT64_C(0xc004000701800001), 1) ==
          ADRENO_IR3_RUNNING); /* ldg.u16 hr1.w,g[r0.x],1 */
    CHECK(m.reads == 1 && s.r[3] == 0x02010000 && s.global_bytes_read == 2);
    m.reads = 0;
    adreno_ir3_init(&s, NULL, 0, true);
    CHECK(adreno_ir3_configure_registers(&s, 1, 0));
    s.global_ops = &memory_ops; s.global_opaque = &m; s.r[0] = 0x1000;
    fault_without_register_commit(&s, UINT64_C(0xc004000801800001),
                                   ADRENO_IR3_BAD_REGISTER);
    CHECK(m.reads == 0);
    adreno_ir3_init(&s, NULL, 0, false);
    CHECK(adreno_ir3_configure_registers(&s, 1, 1));
    s.global_ops = &memory_ops; s.global_opaque = &m; s.r[0] = 0x1000;
    fault_without_register_commit(&s, UINT64_C(0xc004000701800001),
                                   ADRENO_IR3_BAD_REGISTER);
    CHECK(m.reads == 0);
    adreno_ir3_init(&s, NULL, 0, false);
    CHECK(adreno_ir3_configure_registers(&s, 1, 2));
    s.global_ops = &memory_ops; s.global_opaque = &m; s.r[0] = 0x1000;
    CHECK(adreno_ir3_step(&s, UINT64_C(0xc004000701800001), 1) ==
          ADRENO_IR3_RUNNING);
    CHECK(m.reads == 1 && s.h[7] == 0x0201 && s.r[3] == 0);
}

static void sparse_constants(void)
{
    const uint32_t constants[] = { 0x3f800000, 0x40000000, 0x40400000, 0x40800000 };
    uint8_t valid[] = { 1, 1, 0, 1 };
    AdrenoIR3State s;
    adreno_ir3_init(&s, constants, 4, false);
    s.constant_valid = valid;
    for (unsigned i = 0; i < 4; i++) s.r[i] = 0xdeadbeef;
    fault_without_register_commit(&s, UINT64_C(0x20244b0000000000),
                                   ADRENO_IR3_BAD_CONSTANT);
    adreno_ir3_init(&s, constants, 4, false);
    s.constant_valid = valid; s.address[0] = 2; s.r[0] = 0xdeadbeef;
    fault_without_register_commit(&s, UINT64_C(0x2004400000000c00),
                                   ADRENO_IR3_BAD_CONSTANT);
    adreno_ir3_init(&s, constants, 4, false);
    valid[2] = 7; /* Any nonzero byte establishes validity. */
    s.constant_valid = valid;
    CHECK(adreno_ir3_step(&s, UINT64_C(0x20244b0000000000), 1) ==
          ADRENO_IR3_RUNNING);
    CHECK(!memcmp(s.r, constants, sizeof(constants)));
    adreno_ir3_init(&s, constants, 4, false);
    CHECK(s.constant_valid == NULL);
    CHECK(adreno_ir3_step(&s, UINT64_C(0x20244b0000000000), 1) ==
          ADRENO_IR3_RUNNING);
}

int main(void)
{
    scalar_limits();
    direct_full_moves();
    repeated_and_indirect_limits();
    vector_load_limits();
    sparse_constants();
    puts("IR3 register limits and sparse constants: 5 groups passed");
    return 0;
}
