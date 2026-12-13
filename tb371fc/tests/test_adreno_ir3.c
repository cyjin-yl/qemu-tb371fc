/*
 * SPDX-License-Identifier: MIT
 * Instruction fixtures from Mesa 25.1.9 src/freedreno/ir3/tests/disasm.c:
 * Copyright © 2016 Broadcom
 * Copyright © 2020 Google LLC
 *
 * These are fixed native machine words, not an encoder shared with the core.
 * Expected arithmetic results are separate from the decoding implementation.
 */
#include "hw/display/qcom-adreno-ir3.h"

#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define END UINT64_C(0x0300000000000000)
#define CHECK(c) do { if (!(c)) { \
    fprintf(stderr, "%s:%d: %s\n", __func__, __LINE__, #c); abort(); \
} } while (0)

static uint32_t constants[2048];
static unsigned passed;

static void init(AdrenoIR3State *s)
{
    memset(constants, 0, sizeof(constants));
    adreno_ir3_init(s, constants, 2048, true);
}

static uint32_t reg(const AdrenoIR3State *s, unsigned index, bool half)
{
    uint32_t value;
    CHECK(adreno_ir3_reg_read(s, index, half, &value));
    return value;
}

static AdrenoIR3Status run(AdrenoIR3State *s, const uint64_t *code,
                           size_t count, uint64_t budget)
{
    uint8_t bytes[1024];
    CHECK(count <= sizeof(bytes) / 8);
    for (size_t i = 0; i < count; i++) {
        for (unsigned j = 0; j < 8; j++) {
            bytes[i * 8 + j] = code[i] >> (j * 8);
        }
    }
    return adreno_ir3_run(s, bytes, count * 8, budget);
}

static void single(AdrenoIR3State *s, uint64_t word)
{
    const uint64_t code[] = { word, END };
    AdrenoIR3Status status = run(s, code, 2, 16);
    if (status != ADRENO_IR3_END) {
        fprintf(stderr, "status=%s pc=%" PRIu64 " word=%016" PRIx64 "\n",
                adreno_ir3_status_name(status), s->pc, s->fault_instruction);
    }
    CHECK(status == ADRENO_IR3_END);
    CHECK(s->pc == 1 && s->executed == 2);
}

static void moves_and_merged_halves(void)
{
    AdrenoIR3State s;
    init(&s);
    constants[32] = 0x3fc00000;
    single(&s, UINT64_C(0x2024400000000020)); /* mov.f32f32 r0.x,c8.x */
    CHECK(s.r[0] == 0x3fc00000);

    init(&s);
    s.r[2] = 0xaaaa1111;
    single(&s, UINT64_C(0x205100050000ffff)); /* mov.s16s16 hr1.y,-1 */
    CHECK(s.r[2] == 0xffff1111 && reg(&s, 5, true) == 0xffff);

    init(&s);
    const uint64_t half_code[] = {
        UINT64_C(0x2040000500003900), /* hr1.y = 0.625 */
        UINT64_C(0x2040000600003800), /* hr1.z = 0.5 */
        END,
    };
    CHECK(run(&s, half_code, 3, 16) == ADRENO_IR3_END);
    CHECK(reg(&s, 5, true) == 0x3900 && reg(&s, 6, true) == 0x3800);
    CHECK(s.r[2] == 0x39000000 && s.r[3] == 0x3800);

    init(&s);
    s.merged_regs = false;
    s.r[0] = 0x12348001;
    single(&s, UINT64_C(0x2015000000000000)); /* cov.s32s16 hr0.x,r0.x */
    CHECK(s.h[0] == 0x8001 && s.r[0] == 0x12348001);
    passed++;
}

static void relative_and_repeat(void)
{
    AdrenoIR3State s;
    init(&s);
    s.address[0] = 3;
    constants[20] = 0xdeadbeef;
    s.r[8] = 0xabcd1234;
    const uint64_t code[] = {
        UINT64_C(0x2015600400000c11), /* mov.s32s32 r1.x,c<a0.x+17> */
        UINT64_C(0x2017400400000008), /* mov.s32s32 r<a0.x+4>,r2.x */
        END,
    };
    CHECK(run(&s, code, 3, 16) == ADRENO_IR3_END);
    CHECK(s.r[4] == 0xdeadbeef && s.r[7] == 0xabcd1234);

    init(&s);
    constants[1040] = 0x3f800000;
    constants[1041] = 0x40000000;
    single(&s, UINT64_C(0x2024490500000410)); /* (rpt1)mov r1.y,(r)c260.x */
    CHECK(s.r[5] == 0x3f800000 && s.r[6] == 0x40000000);
    passed++;
}

static void float_and_integer_alu(void)
{
    AdrenoIR3State s;
    init(&s);
    s.r[8] = 0x40600000; /* 3.5 */
    single(&s, UINT64_C(0x4010000768030008)); /* add.f r1.w,r2.x,-2.0 */
    CHECK(s.r[7] == 0x3fc00000); /* 1.5 */

    init(&s);
    CHECK(adreno_ir3_reg_write(&s, 4, true, 0x3a00)); /* 0.75 */
    single(&s, UINT64_C(0x506000042c030004)); /* mul.f hr1.x,hr1.x,h(2) */
    CHECK(reg(&s, 4, true) == 0x3e00); /* 1.5 */

    init(&s);
    CHECK(adreno_ir3_reg_write(&s, 0, true, 5));
    single(&s, UINT64_C(0x4228080727ff0000)); /* add.s hr1.w,hr0.x,h(-1) */
    CHECK(reg(&s, 7, true) == 4);

    init(&s);
    s.r[1] = 0x7fffffff;
    s.r[4] = 9;
    single(&s, UINT64_C(0x42380c0100040001)); /* (sat)add.s r0.y,r0.y,r1.x */
    CHECK(s.r[1] == 0x7fffffff);
    passed++;
}

static void cat2_source_precision_and_conversion(void)
{
    /*
     * Fixed words encoded from Mesa 25.1.9 ir3-cat2.xml. The independent
     * result contract is ir3.h ir3_output_conv_type/src_type/dst_type and
     * ir3_cf.c: operate/saturate in source precision, then convert.
     * MUL24's 32-bit product is explicitly excluded from ordinary folding.
     * No device, shader hash or test pattern is recognized by the executor.
     */
    static const struct {
        const char *name;
        uint64_t word;
        bool src_half, dst_half;
        uint32_t a, b, expected;
    } cases[] = {
        { "add.u wrap then widen", UINT64_C(0x4200400400010000),
          true, false, 0xffffu, 0x1u, 0x0u },
        { "add.s sign extension", UINT64_C(0x4220400400010000),
          true, false, 0x7fffu, 0x1u, 0xffff8000u },
        { "sub.u wrap then widen", UINT64_C(0x4240400400010000),
          true, false, 0x0u, 0x1u, 0xffffu },
        { "sub.s sign extension", UINT64_C(0x4260400400010000),
          true, false, 0x8000u, 0x1u, 0x7fffu },
        { "not.b result width", UINT64_C(0x43c0400400010000),
          true, false, 0x0u, 0x0u, 0xffffu },
        { "shl.b result width", UINT64_C(0x46c0400400010000),
          true, false, 0x8000u, 0x1u, 0x0u },
        { "ashr.b zero extension", UINT64_C(0x4700400400010000),
          true, false, 0x8000u, 0x1u, 0xc000u },
        { "mull.u result width", UINT64_C(0x4640400400010000),
          true, false, 0xffffu, 0xffffu, 0x1u },
        { "mul.u24 wide product", UINT64_C(0x4600400400010000),
          true, false, 0xffffu, 0x2u, 0x1fffeu },
        { "mul.s24 half inputs", UINT64_C(0x4620400400010000),
          true, false, 0xffffu, 0x2u, 0x1fffeu },
        { "mul.s24 signed full inputs", UINT64_C(0x4630000400010000),
          false, false, 0xffffffu, 0x2u, 0xfffffffeu },
        { "sat add.u before widening", UINT64_C(0x4200440400010000),
          true, false, 0xffffu, 0x1u, 0xffffu },
        { "sat add.s before widening", UINT64_C(0x4220440400010000),
          true, false, 0x7fffu, 0x1u, 0x7fffu },
        { "sat sub.u before widening", UINT64_C(0x4240440400010000),
          true, false, 0x0u, 0x1u, 0x0u },
        { "sat sub.s before widening", UINT64_C(0x4260440400010000),
          true, false, 0x8000u, 0x1u, 0xffff8000u },
        { "sat add.u before narrowing", UINT64_C(0x4210440400010000),
          false, true, 0xffffu, 0x1u, 0x0u },
        { "sat add.s before narrowing", UINT64_C(0x4230440400010000),
          false, true, 0x7fffffffu, 0x1u, 0xffffu },
        { "sat sub.s before narrowing", UINT64_C(0x4270440400010000),
          false, true, 0x80000000u, 0x1u, 0x0u },
        { "sat sub.u before narrowing", UINT64_C(0x4250440400010000),
          false, true, 0x0u, 0x1u, 0x0u },
        { "half add.f tie-even down", UINT64_C(0x4000400400010000),
          true, false, 0x3c00u, 0x1000u, 0x3f800000u },
        { "half add.f tie-even up", UINT64_C(0x4000400400010000),
          true, false, 0x3c01u, 0x1000u, 0x3f804000u },
        { "half mul.f then widen", UINT64_C(0x4060400400010000),
          true, false, 0x3c01u, 0x3c01u, 0x3f804000u },
        { "full add.f then narrow", UINT64_C(0x4010400400010000),
          false, true, 0x3f800000u, 0x3a000000u, 0x3c00u },
        { "full add.u still wraps", UINT64_C(0x4210000400010000),
          false, false, 0xffffffffu, 0x1u, 0x0u },
    };
    for (unsigned merged = 0; merged < 2; merged++) {
        for (size_t i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
            AdrenoIR3State s;
            adreno_ir3_init(&s, NULL, 0, merged);
            CHECK(adreno_ir3_reg_write(&s, 0, cases[i].src_half, cases[i].a));
            CHECK(adreno_ir3_reg_write(&s, 1, cases[i].src_half, cases[i].b));
            s.r[95] = 0xa650cafe;
            s.h[191] = 0xface;
            single(&s, cases[i].word);
            uint32_t actual = reg(&s, 4, cases[i].dst_half);
            if (actual != cases[i].expected) {
                fprintf(stderr, "%s merged=%u word=%016" PRIx64
                        " actual=%08" PRIx32 " expected=%08" PRIx32 "\n",
                        cases[i].name, merged, cases[i].word,
                        actual, cases[i].expected);
            }
            CHECK(actual == cases[i].expected);
            CHECK(reg(&s, 0, cases[i].src_half) == cases[i].a);
            CHECK(reg(&s, 1, cases[i].src_half) == cases[i].b);
            CHECK(s.r[95] == 0xa650cafe && s.h[191] == 0xface);
        }
    }
    passed++;
}

static void native_multiply_add(void)
{
    AdrenoIR3State s;
    init(&s);
    constants[48] = 0x40000000; /* 2 */
    constants[49] = 0x40e00000; /* 7 */
    s.r[4] = 0x40400000;       /* 3 */
    single(&s, UINT64_C(0x6382000510315030)); /* mad.f32 r1.y,-c12.x,r1.x,c12.y */
    CHECK(s.r[5] == 0x3f800000); /* -2*3 + 7 = 1 */

    init(&s);
    constants[48] = 0xbf800001; /* Source negation produces 1 + 2^-23. */
    constants[49] = 0xbf800000; /* -1 */
    s.r[4] = 0x3f7ffffe;       /* 1 - 2^-23 */
    single(&s, UINT64_C(0x6382000510315030));
    /* Unfused a6xx MAD rounds the product to 1, then subtracts 1.
     * A host fused fmaf would instead return -2^-46. */
    CHECK(s.r[5] == 0);

    init(&s);
    constants[0] = 0x01000003;
    s.r[10] = 4;
    s.r[9] = 5;
    single(&s, UINT64_C(0x6205000900091000)); /* mad.u24 r2.y,c0.x,r2.z,r2.y */
    CHECK(s.r[9] == 17);
    passed++;
}

static void select_and_bit_operations(void)
{
    AdrenoIR3State s;
    init(&s);
    constants[153] = 0x12345678;
    constants[154] = 0xabcdef00;
    s.r[9] = 1;
    s.r[10] = 0;
    single(&s, UINT64_C(0x64848109109a9099));
    CHECK(s.r[9] == 0x12345678 && s.r[10] == 0xabcdef00);

    init(&s);
    s.r[9] = 0x12345678;
    single(&s, UINT64_C(0x4670000900000009)); /* bfrev.b r2.y,r2.y */
    CHECK(s.r[9] == 0x1e6a2c48);

    init(&s);
    constants[32] = 0x80000000;
    single(&s, UINT64_C(0x46b0000100001020)); /* clz.b r0.y,c8.x */
    CHECK(s.r[1] == 0);
    init(&s);
    single(&s, UINT64_C(0x46b0000100001020));
    CHECK(s.r[1] == UINT32_MAX);
    passed++;
}

static void predicate_control_flow(void)
{
    AdrenoIR3State s;
    const uint64_t code[] = {
        UINT64_C(0x42b400f820010004), /* cmps.s.eq p0.x,r1.x,1 */
        UINT64_C(0x0080000000000004), /* br p0.x,#4 */
        UINT64_C(0x2044400000000000), /* mov.f32f32 r0.x,0 */
        END,
        0,                         /* nop */
        UINT64_C(0x2044400040000000), /* mov.f32f32 r0.x,2 */
        END,
    };
    init(&s);
    s.r[4] = 1;
    CHECK(run(&s, code, 7, 16) == ADRENO_IR3_END);
    CHECK(s.r[0] == 0x40000000 && s.pc == 6 && s.executed == 4);
    init(&s);
    s.r[0] = 0xdeadbeef;
    CHECK(run(&s, code, 7, 16) == ADRENO_IR3_END);
    CHECK(s.r[0] == 0 && s.pc == 3 && s.executed == 4);

    init(&s);
    CHECK(adreno_ir3_reg_write(&s, 9, true, 3));
    single(&s, UINT64_C(0x438000f820010009)); /* and.b p0.x,hr2.y,h(1) */
    CHECK(s.predicate[0] == 1);
    passed++;
}

static void typed_conversion_rounding(void)
{
    /* These additional fixed encodings follow ir3-cat1.xml's type and ROUND
     * fields. Unlike the other fixtures, they are not copied disasm cases. */
    AdrenoIR3State s;
    init(&s);
    single(&s, UINT64_C(0x20cc400001000001)); /* cov.u32f32 even: 16777217 */
    CHECK(s.r[0] == 0x4b800000); /* 16777216 */
    init(&s);
    single(&s, UINT64_C(0x214c400001000001)); /* cov.u32f32 toward +infinity */
    CHECK(s.r[0] == 0x4b800001); /* 16777218 */
    init(&s);
    single(&s, UINT64_C(0x204540003fe00000)); /* cov.f32s32 toward zero: 1.75 */
    CHECK(s.r[0] == 1);
    init(&s);
    single(&s, UINT64_C(0x20c540003fe00000)); /* cov.f32s32 even: 1.75 */
    CHECK(s.r[0] == 2);
    init(&s);
    single(&s, UINT64_C(0x204400003f801001)); /* cov.f32f16 toward zero */
    CHECK(reg(&s, 0, true) == 0x3c00);
    init(&s);
    single(&s, UINT64_C(0x20c400003f801001)); /* cov.f32f16 even */
    CHECK(reg(&s, 0, true) == 0x3c01);
    init(&s);
    single(&s, UINT64_C(0x2040400000003e00)); /* cov.f16f32 1.5 */
    CHECK(s.r[0] == 0x3fc00000);
    passed++;
}

static void unsupported_and_fault_atomicity(void)
{
    AdrenoIR3State s;
    const uint64_t unknown[] = {
        UINT64_C(0x204440003f800000), /* mov 1 */
        UINT64_C(0x8010000a00000003), /* Real rcp encoding; not implemented. */
        END,
    };
    init(&s);
    CHECK(run(&s, unknown, 3, 16) == ADRENO_IR3_UNSUPPORTED);
    CHECK(s.pc == 1 && s.executed == 1 && s.r[0] == 0x3f800000);
    CHECK(s.fault_instruction == unknown[1] && s.r[10] == 0);

    init(&s);
    s.constant_dwords = 1041;
    s.r[5] = 0x11223344;
    constants[1040] = 0xffffffff;
    CHECK(adreno_ir3_step(&s, UINT64_C(0x2024490500000410), 2) ==
          ADRENO_IR3_BAD_CONSTANT);
    CHECK(s.r[5] == 0x11223344 && s.pc == 0 && s.executed == 0);

    init(&s);
    s.r[8] = 1; /* Subnormal input: not guessed or flushed silently. */
    s.r[7] = 0x12345678;
    CHECK(adreno_ir3_step(&s, UINT64_C(0x4010000768030008), 2) ==
          ADRENO_IR3_NUMERIC_RANGE);
    CHECK(s.r[7] == 0x12345678 && s.pc == 0);
    passed++;
}

static void branch_bounds_and_budget(void)
{
    AdrenoIR3State s;
    init(&s);
    s.predicate[0] = 1;
    CHECK(adreno_ir3_step(&s, UINT64_C(0x00800000fffffffc), 5) ==
          ADRENO_IR3_BAD_BRANCH);
    CHECK(s.pc == 0 && s.executed == 0);

    init(&s);
    s.predicate[0] = 1;
    const uint64_t loop[] = {
        UINT64_C(0x0080000000000004), 0, 0, 0,
        UINT64_C(0x00800000fffffffc),
    };
    CHECK(run(&s, loop, 5, 3) == ADRENO_IR3_BUDGET);
    CHECK(s.pc == 4 && s.executed == 3);
    passed++;
}

static void local_stores_and_bounds(void)
{
    AdrenoIR3State s;
    uint8_t memory[48], before[48];

    memset(memory, 0xa5, sizeof(memory));
    init(&s);
    CHECK(adreno_ir3_bind_workgroup(&s, 1, memory, sizeof(memory)));
    s.r[2] = 4;
    s.r[4] = 0x12345678;
    single(&s, UINT64_C(0xc106050001800008)); /* stl.u32 l[r0.z],r1.x,1 */
    CHECK(!memcmp(memory + 4, "\x78\x56\x34\x12", 4));
    CHECK(memory[3] == 0xa5 && memory[8] == 0xa5);
    CHECK(s.local_store_instructions == 1 && s.local_bytes_written == 4);

    init(&s);
    CHECK(adreno_ir3_bind_workgroup(&s, 1, memory, sizeof(memory)));
    s.r[11] = 0;
    s.r[0] = 0x3f800000;
    s.r[1] = 0x80000000;
    s.r[2] = 0x7fc01234; /* Stores preserve even bits outside ALU float scope. */
    s.r[3] = 0xffffffff;
    single(&s, UINT64_C(0xc102171004800000)); /* stl.f32 l[r2.w+16],r0.x,4 */
    CHECK(!memcmp(memory + 16, "\x00\x00\x80\x3f\x00\x00\x00\x80"
                              "\x34\x12\xc0\x7f\xff\xff\xff\xff", 16));
    CHECK(memory[15] == 0xa5 && memory[32] == 0xa5);

    memcpy(before, memory, sizeof(memory));
    init(&s);
    CHECK(adreno_ir3_bind_workgroup(&s, 1, memory, sizeof(memory)));
    s.r[3] = sizeof(memory) - 12;
    CHECK(adreno_ir3_step(&s, UINT64_C(0xc106070004800008), 1) ==
          ADRENO_IR3_BAD_MEMORY);
    CHECK(!memcmp(memory, before, sizeof(memory)));
    CHECK(s.pc == 0 && s.executed == 0 && s.local_bytes_written == 0);

    init(&s);
    CHECK(adreno_ir3_bind_workgroup(&s, 1, memory, sizeof(memory)));
    /* XML encoding: a four-component source starting at the final GPR. */
    CHECK(adreno_ir3_step(&s, UINT64_C(0xc10601000480017e), 1) ==
          ADRENO_IR3_BAD_REGISTER);
    CHECK(!memcmp(memory, before, sizeof(memory)));
    CHECK(s.local_store_instructions == 0);

    init(&s);
    CHECK(adreno_ir3_step(&s, UINT64_C(0xc106050001800008), 1) ==
          ADRENO_IR3_BAD_MEMORY);
    passed++;
}

static void workgroup_barrier(void)
{
    AdrenoIR3State s[2];
    uint8_t memory[4];
    const uint64_t modern[] = { UINT64_C(0xf042000000000000), END };
    const uint64_t legacy[] = { UINT64_C(0xe040000000000000), END };

    init(&s[0]);
    init(&s[1]);
    CHECK(adreno_ir3_bind_workgroup(s, 2, memory, sizeof(memory)));
    CHECK(run(&s[0], modern, 2, 16) == ADRENO_IR3_WAIT_BARRIER);
    CHECK(s[0].pc == 1 && s[0].executed == 1 && s[0].barrier_pc == 0);
    CHECK(!adreno_ir3_release_barrier(&s[0]));
    CHECK(!adreno_ir3_bind_workgroup(s, 1, memory, sizeof(memory)));
    CHECK(run(&s[1], legacy, 2, 16) == ADRENO_IR3_WAIT_BARRIER);
    CHECK(adreno_ir3_release_barrier(&s[1]));
    CHECK(s[0].barrier_generation == 1 && s[1].barrier_generation == 1);
    CHECK(run(&s[0], modern, 2, 16) == ADRENO_IR3_END);
    CHECK(run(&s[1], legacy, 2, 16) == ADRENO_IR3_END);
    CHECK(s[0].executed == 2 && s[1].executed == 2);

    init(&s[0]);
    init(&s[1]);
    CHECK(adreno_ir3_bind_workgroup(s, 2, memory, sizeof(memory)));
    CHECK(run(&s[0], legacy, 2, 16) == ADRENO_IR3_WAIT_BARRIER);
    CHECK(run(&s[1], legacy, 2, 16) == ADRENO_IR3_WAIT_BARRIER);
    s[1].barrier_pc = 1; /* Divergent barriers cannot release one another. */
    CHECK(!adreno_ir3_release_barrier(&s[0]));
    passed++;
}

static void a6xx_shared_limit(void)
{
    AdrenoIR3State s;
    uint8_t memory[2048 + 16];
    memset(memory, 0xa5, sizeof(memory));
    init(&s);
    CHECK(adreno_ir3_bind_workgroup(&s, 1, memory, sizeof(memory)));
    CHECK(adreno_ir3_configure_shared(&s, 1)); /* (1 + 1) KiB */
    s.r[3] = 2048;
    s.r[4] = 0x12345678;
    single(&s, UINT64_C(0xc106070004800008));
    CHECK(!memcmp(memory, "\x78\x56\x34\x12", 4));
    CHECK(memory[16] == 0xa5 && memory[2048] == 0xa5);
    CHECK(s.local_redirected_stores == 1);

    init(&s);
    CHECK(adreno_ir3_bind_workgroup(&s, 1, memory, sizeof(memory)));
    CHECK(adreno_ir3_configure_shared(&s, 1));
    s.r[3] = 2044; /* Unknown vector-boundary case must not be guessed. */
    CHECK(adreno_ir3_step(&s, UINT64_C(0xc106070004800008), 1) ==
          ADRENO_IR3_BAD_MEMORY);
    CHECK(s.local_redirected_stores == 0 && memory[2044] == 0xa5);
    passed++;
}

static void scalar_wave_rendezvous(void)
{
    AdrenoIR3State s[4];
    uint32_t shared[ADRENO_IR3_SHARED_DWORDS] = { 1, 0x12345678 };
    /* The unchanged NativeMetal A650 instruction: shl.b r48.x,r48.x,6. */
    const uint64_t shift = UINT64_C(0x46d000c0200600c0);
    for (unsigned i = 0; i < 4; i++) {
        init(&s[i]);
        s[i].shared_registers = shared;
        s[i].shared_register_dwords = ADRENO_IR3_SHARED_DWORDS;
        adreno_ir3_set_scalar_alu(&s[i], true);
    }
    CHECK(adreno_ir3_bind_workgroup(s, 4, NULL, 0));
    for (unsigned i = 0; i < 4; i++) {
        CHECK(adreno_ir3_step(&s[i], shift, 3) == ADRENO_IR3_WAIT_SCALAR);
        CHECK(shared[0] == 1 && !s[i].executed && !s[i].pc);
    }
    CHECK(adreno_ir3_release_scalar(s, 2, shared, ADRENO_IR3_SHARED_DWORDS) ==
          ADRENO_IR3_UNSUPPORTED); /* A subset is not a complete wave. */
    CHECK(shared[0] == 1);
    CHECK(adreno_ir3_release_scalar(s, 4, shared, ADRENO_IR3_SHARED_DWORDS) ==
          ADRENO_IR3_RUNNING);
    CHECK(shared[0] == 64 && shared[1] == 0x12345678);
    CHECK(!adreno_ir3_reg_write(s, 192, false, 9));
    for (unsigned i = 0; i < 4; i++) {
        CHECK(s[i].pc == 1 && s[i].executed == 1);
        CHECK(reg(&s[i], 192, false) == 64);
        CHECK(adreno_ir3_step(&s[i], shift, 3) == ADRENO_IR3_WAIT_SCALAR);
    }
    CHECK(adreno_ir3_release_scalar(s, 4, shared, ADRENO_IR3_SHARED_DWORDS) ==
          ADRENO_IR3_RUNNING);
    CHECK(shared[0] == 4096); /* Exactly one shift per issue, not per lane. */

    /* Different PCs or instructions cannot update a common bank. */
    for (unsigned i = 0; i < 4; i++) {
        CHECK(adreno_ir3_step(&s[i], shift, 3) == ADRENO_IR3_WAIT_SCALAR);
    }
    s[3].pc--;
    CHECK(adreno_ir3_release_scalar(s, 4, shared, ADRENO_IR3_SHARED_DWORDS) ==
          ADRENO_IR3_UNSUPPORTED);
    s[3].pc++;
    s[3].scalar_instruction ^= UINT64_C(1) << 16;
    CHECK(adreno_ir3_release_scalar(s, 4, shared, ADRENO_IR3_SHARED_DWORDS) ==
          ADRENO_IR3_UNSUPPORTED);
    CHECK(shared[0] == 4096 && s[0].pc == 2 && s[0].executed == 2);
    passed++;
}

static void scalar_fault_atomicity(void)
{
    AdrenoIR3State s;
    uint32_t shared[ADRENO_IR3_SHARED_DWORDS];
    const uint64_t denied[] = {
        UINT64_C(0x46d000c020060000), /* Shared destination, per-lane r0.x source. */
        UINT64_C(0x46c000c0200600c0), /* Half-register scalar ALU not implemented. */
        UINT64_C(0x46d001df200600c0), /* Repeat crosses r55.w. */
    };
    for (unsigned i = 0; i < sizeof(denied) / sizeof(denied[0]); i++) {
        memset(shared, 0xa5, sizeof(shared));
        init(&s);
        s.shared_registers = shared;
        s.shared_register_dwords = ADRENO_IR3_SHARED_DWORDS;
        adreno_ir3_set_scalar_alu(&s, true);
        CHECK(adreno_ir3_step(&s, denied[i], 1) == ADRENO_IR3_WAIT_SCALAR);
        CHECK(adreno_ir3_release_scalar(&s, 1, shared, ADRENO_IR3_SHARED_DWORDS) ==
              ADRENO_IR3_UNSUPPORTED);
        CHECK(shared[0] == 0xa5a5a5a5 && shared[31] == 0xa5a5a5a5);
        CHECK(!s.pc && !s.executed);
    }
    /* The first repeat result is staged; c512.x is outside the bound constants. */
    init(&s);
    constants[2047] = 3;
    s.shared_registers = shared;
    s.shared_register_dwords = ADRENO_IR3_SHARED_DWORDS;
    adreno_ir3_set_scalar_alu(&s, true);
    CHECK(adreno_ir3_step(&s, UINT64_C(0x46d009c0200617ff), 1) ==
          ADRENO_IR3_WAIT_SCALAR);
    CHECK(adreno_ir3_release_scalar(&s, 1, shared, ADRENO_IR3_SHARED_DWORDS) ==
          ADRENO_IR3_BAD_CONSTANT);
    CHECK(shared[0] == 0xa5a5a5a5 && shared[1] == 0xa5a5a5a5);
    CHECK(!s.pc && !s.executed);
    passed++;
}

typedef struct GlobalMemory {
    uint64_t base, last_va;
    uint8_t data[128], permissions[128]; /* Bit 0: read, bit 1: write. */
    unsigned reads, writes;
    size_t last_bytes;
} GlobalMemory;

static bool global_read(void *opaque, uint64_t va, void *data, size_t bytes)
{
    GlobalMemory *m = opaque;
    m->reads++;
    m->last_va = va;
    m->last_bytes = bytes;
    for (size_t i = 0; i < bytes; i++) {
        if (va < m->base || va - m->base >= sizeof(m->data) ||
            i >= sizeof(m->data) - (size_t)(va - m->base) ||
            !(m->permissions[va - m->base + i] & 1)) {
            return false;
        }
        ((uint8_t *)data)[i] = m->data[va - m->base + i];
    }
    return true;
}

static bool global_write(void *opaque, uint64_t va, const void *data, size_t bytes,
                          size_t *completed)
{
    GlobalMemory *m = opaque;
    m->writes++;
    m->last_va = va;
    m->last_bytes = bytes;
    *completed = 0;
    for (size_t i = 0; i < bytes; i++) {
        if (va < m->base || va - m->base >= sizeof(m->data) ||
            i >= sizeof(m->data) - (size_t)(va - m->base) ||
            !(m->permissions[va - m->base + i] & 2)) {
            return false;
        }
        m->data[va - m->base + i] = ((const uint8_t *)data)[i];
        (*completed)++;
    }
    return true;
}

static const AdrenoIR3GlobalOps memory_ops = {
    .read = global_read, .write = global_write,
};

static void global_init(AdrenoIR3State *s, GlobalMemory *m, uint64_t base)
{
    init(s);
    memset(m, 0, sizeof(*m));
    m->base = base;
    memset(m->data, 0xa5, sizeof(m->data));
    memset(m->permissions, 3, sizeof(m->permissions));
    s->global_ops = &memory_ops;
    s->global_opaque = m;
}

static void address_pair(AdrenoIR3State *s, unsigned low, uint64_t va)
{
    s->r[low] = va;
    s->r[low + 1] = va >> 32;
}

static void global_native_vectors(void)
{
    AdrenoIR3State s;
    GlobalMemory m;
    const uint64_t base = UINT64_C(0x234560100);
    global_init(&s, &m, base);
    address_pair(&s, 2, base);
    s.r[33] = 0x12345678;
    s.r[34] = 0x80000000;
    s.r[35] = 0x7fc01234;
    memset(m.permissions, 2, sizeof(m.permissions)); /* Write-only, no RMW. */
    single(&s, UINT64_C(0xc0ca050503800042)); /* stg.s32 g[r0.z+5],r8.y,3 */
    CHECK(!memcmp(m.data + 5, "\x78\x56\x34\x12\x00\x00\x00\x80"
                              "\x34\x12\xc0\x7f", 12));
    CHECK(m.data[4] == 0xa5 && m.data[17] == 0xa5 && !m.reads);
    CHECK(s.global_store_instructions == 1 && s.global_bytes_written == 12);

    global_init(&s, &m, base);
    address_pair(&s, 2, base);
    s.r[17] = 1; /* Destination aliases the address index; read it before loads. */
    memcpy(m.data + 4, "\x78\x56\x34\x12\x00\x00\x00\x80"
                        "\x34\x12\xc0\x7f\xff\xff\xff\xff", 16);
    single(&s, UINT64_C(0xc002001104c08023)); /* ldg.a.f32 r4.y,g[r0.z+r4.y*4],4 */
    CHECK(s.r[17] == 0x12345678 && s.r[18] == 0x80000000);
    CHECK(s.r[19] == 0x7fc01234 && s.r[20] == UINT32_MAX);
    CHECK(s.global_load_instructions == 1 && s.global_bytes_read == 16);
    CHECK(m.last_va == base + 4 && m.last_bytes == 16);

    global_init(&s, &m, base);
    address_pair(&s, 6, base);
    memcpy(m.data + 7, "\x44\x33\x22\x11", 4);
    single(&s, UINT64_C(0xc00600060181800f)); /* ldg.u32 r1.z,g[r1.z+7],1 */
    CHECK(s.r[6] == 0x11223344 && m.last_va == base + 7);
    passed++;
}

static void global_64bit_and_signed_offsets(void)
{
    AdrenoIR3State s;
    GlobalMemory m;
    global_init(&s, &m, UINT64_C(0x20ffffffe3));
    address_pair(&s, 6, UINT64_C(0x100000003));
    s.r[11] = UINT32_MAX;
    memcpy(m.data, "\x12\x34\x56\x78", 4);
    single(&s, UINT64_C(0xc006000601c1b017)); /* ldg.a.u32 ...,r2.w<<5 */
    CHECK(m.last_va == UINT64_C(0x20ffffffe3) && s.r[6] == 0x78563412);

    global_init(&s, &m, UINT64_C(0x60000000d));
    address_pair(&s, 8, UINT64_C(0x200000001));
    s.r[4] = 0x40000000;
    s.r[20] = 0xfeedface;
    single(&s, UINT64_C(0xc0d6110401802628)); /* stg.a.u32 ...,((r1.x<<2)+3)<<2 */
    CHECK(m.last_va == UINT64_C(0x60000000d));
    CHECK(!memcmp(m.data, "\xce\xfa\xed\xfe", 4));

    global_init(&s, &m, UINT64_C(0x100000000));
    address_pair(&s, 2, m.base + 7);
    s.r[33] = 0x12345678;
    /* XML signed -7 encoding, independently checked with Mesa ir3-disasm. */
    single(&s, UINT64_C(0xc0ca05f903803e42));
    CHECK(m.last_va == m.base && m.last_bytes == 12 && m.data[0] == 0x78);

    global_init(&s, &m, UINT64_C(0x100000000));
    address_pair(&s, 6, m.base + 7);
    memcpy(m.data, "\xef\xbe\xad\xde", 4);
    single(&s, UINT64_C(0xc00600060181bff3)); /* ldg.u32 r1.z,g[r1.z-7],1 */
    CHECK(m.last_va == m.base && s.r[6] == 0xdeadbeef);
    passed++;
}

static void global_half_and_byte_storage(void)
{
    AdrenoIR3State s;
    GlobalMemory m;
    global_init(&s, &m, UINT64_C(0x345670135));
    address_pair(&s, 3, m.base - 308);
    s.r[1] = 0xaaaa5555;
    m.data[0] = 0x34;
    m.data[1] = 0x12;
    single(&s, UINT64_C(0xc00400030180c269)); /* ldg.u16 hr0.w,g[r0.w+308],1 */
    CHECK(s.r[1] == 0x12345555 && s.global_bytes_read == 2);

    global_init(&s, &m, UINT64_C(0x345670135));
    address_pair(&s, 6, m.base - 6);
    s.r[11] = 3;
    s.r[3] = 0xbeef0000;
    m.data[0] = 0x12;
    m.data[1] = 0x7e;
    single(&s, UINT64_C(0xc000000601c18017)); /* ldg.a.f16 hr1.z,g[r1.z+r2.w*2],1 */
    CHECK(s.r[3] == 0xbeef7e12); /* Raw half NaN bits, not float conversion. */

    global_init(&s, &m, UINT64_C(0x345670135));
    s.merged_regs = false;
    address_pair(&s, 0, m.base);
    s.h[0] = 0x7e12;
    s.h[1] = 0x8000;
    single(&s, UINT64_C(0xc0c0010002800000)); /* stg.f16 g[r0.x],hr0.x,2 */
    CHECK(!memcmp(m.data, "\x12\x7e\x00\x80", 4) && m.data[4] == 0xa5);

    global_init(&s, &m, UINT64_C(0x345670135));
    address_pair(&s, 2, m.base - 3);
    s.r[46] = 3;
    CHECK(adreno_ir3_reg_write(&s, 33, true, 0x12ab));
    single(&s, UINT64_C(0xc0dc052e01800042)); /* stg.a.u8 g[r0.z+r11.z],hr8.y,1 */
    CHECK(m.data[0] == 0xab && m.data[1] == 0xa5 && s.global_bytes_written == 1);

    global_init(&s, &m, UINT64_C(0x345670135));
    address_pair(&s, 2, m.base - 3);
    s.r[46] = 3;
    s.r[33] = 0x123456cd;
    single(&s, UINT64_C(0xc0de052e01800042)); /* stg.a.u8_32 ...,r8.y,1 */
    CHECK(m.data[0] == 0xcd && m.data[1] == 0xa5 && m.last_bytes == 1);
    passed++;
}

static void global_faults_and_partial_writes(void)
{
    AdrenoIR3State s;
    GlobalMemory m;
    const uint64_t base = UINT64_C(0x234560100);
    global_init(&s, &m, base);
    address_pair(&s, 4, base);
    s.r[6] = 0;
    s.r[2] = 0x12345678;
    s.r[3] = 0xdeadbeef;
    m.permissions[3] = 1;
    CHECK(adreno_ir3_step(&s, UINT64_C(0xc0d2090602800004), 1) ==
          ADRENO_IR3_GLOBAL_FAULT);
    CHECK(!memcmp(m.data, "\x78\x56\x34", 3) && m.data[3] == 0xa5);
    CHECK(s.global_bytes_written == 3 && !s.global_store_instructions);
    CHECK(s.global_fault_address == base + 3 && s.global_fault_bytes_completed == 3);
    CHECK(s.global_fault_write && !s.executed && !s.pc && s.r[2] == 0x12345678);
    CHECK(adreno_ir3_step(&s, END, 1) == ADRENO_IR3_GLOBAL_FAULT && m.writes == 1);

    global_init(&s, &m, base);
    address_pair(&s, 2, base);
    s.r[17] = 0;
    s.r[18] = 0x12345678;
    m.permissions[6] = 2; /* Callback copied a prefix; architectural load does not. */
    CHECK(adreno_ir3_step(&s, UINT64_C(0xc002001104c08023), 1) ==
          ADRENO_IR3_GLOBAL_FAULT);
    CHECK(s.r[17] == 0 && s.r[18] == 0x12345678 && !s.r[19] && !s.r[20]);
    CHECK(!s.global_bytes_read && !s.executed && s.global_fault_address == base);

    global_init(&s, &m, base);
    address_pair(&s, 6, base + sizeof(m.data) - 2);
    CHECK(adreno_ir3_step(&s, UINT64_C(0xc006000601818001), 1) ==
          ADRENO_IR3_GLOBAL_FAULT);
    CHECK(!s.global_load_instructions && s.r[6] == (uint32_t)(base + 126));

    global_init(&s, &m, base);
    address_pair(&s, 6, 3);
    CHECK(adreno_ir3_step(&s, UINT64_C(0xc00600060181bff3), 1) == ADRENO_IR3_BAD_MEMORY);
    CHECK(!m.reads && !s.executed);

    global_init(&s, &m, base);
    address_pair(&s, 2, UINT64_MAX - 12);
    CHECK(adreno_ir3_step(&s, UINT64_C(0xc0ca050503800042), 1) == ADRENO_IR3_BAD_MEMORY);
    CHECK(!m.writes && !s.global_bytes_written);

    global_init(&s, &m, base);
    address_pair(&s, 6, UINT64_MAX - 3);
    s.r[11] = 1;
    CHECK(adreno_ir3_step(&s, UINT64_C(0xc006000601c18017), 1) == ADRENO_IR3_BAD_MEMORY);
    CHECK(!m.reads);

    const uint64_t unsupported[] = {
        UINT64_C(0xc016001000b001a1), /* ldg.k, not ordinary destination GPRs. */
        UINT64_C(0xc416000202000001), /* Actual A6xx atomic.g.add. */
        UINT64_C(0xc00c000601818001), /* U8 load extension remains unimplemented. */
        UINT64_C(0xc006000605818001), /* Five-component encoding outside this scope. */
    };
    for (unsigned i = 0; i < sizeof(unsupported) / sizeof(unsupported[0]); i++) {
        global_init(&s, &m, base);
        CHECK(adreno_ir3_step(&s, unsupported[i], 1) == ADRENO_IR3_UNSUPPORTED);
        CHECK(!m.reads && !m.writes && !s.executed);
    }
    passed++;
}

typedef struct IboFixture {
    uint64_t base, offset;
    size_t bytes;
    unsigned calls, slot, descriptor;
    AdrenoIR3Status status;
} IboFixture;

static AdrenoIR3Status resolve_ibo(void *opaque, unsigned slot, unsigned descriptor,
    uint64_t offset, size_t bytes, uint64_t *address, bool *write)
{
    IboFixture *f = opaque;
    f->calls++;
    f->slot = slot;
    f->descriptor = descriptor;
    f->offset = offset;
    f->bytes = bytes;
    *address = f->base + offset;
    *write = true;
    return f->status;
}

static void bindless_stib_decode(void)
{
    const AdrenoIR3IboOps ibo = { .resolve_store = resolve_ibo };
    /* Native A650 word, followed by independently varied ISA fields. */
    const uint64_t stib = UINT64_C(0xc026000300674100);
    const uint64_t base = UINT64_C(0x123456000);
    const uint64_t denied[] = {
        stib | (UINT64_C(1) << 6),  /* Uniform register descriptor index. */
        stib | (UINT64_C(1) << 11), /* Typed access. */
        stib | (UINT64_C(1) << 9),  /* 2D access. */
        stib | (UINT64_C(1) << 23), /* A660 immediate-offset form. */
        stib | (UINT64_C(5) << 1),  /* A650 has only five bindless base slots. */
        (stib & ~(UINT64_C(7) << 49)) | (UINT64_C(4) << 49), /* S16 remains unsupported. */
        stib & ~(UINT64_C(1) << 8), /* Non-bindless descriptor path. */
    };
    AdrenoIR3State s;
    GlobalMemory memory;
    IboFixture f = { .base = base };
    global_init(&s, &memory, base);
    s.ibo_ops = &ibo;
    s.ibo_opaque = &f;
    s.r[0] = 3;
    s.r[3] = 0x12345678;
    single(&s, stib);
    CHECK(f.calls == 1 && !f.slot && !f.descriptor && f.offset == 12 && f.bytes == 4);
    CHECK(memory.writes == 1 && !memory.reads && memory.last_va == base + 12);
    CHECK(!memcmp(memory.data + 12, "\x78\x56\x34\x12", 4));
    CHECK(memory.data[11] == 0xa5 && memory.data[16] == 0xa5);

    for (unsigned i = 0; i < sizeof(denied) / sizeof(denied[0]); i++) {
        global_init(&s, &memory, base);
        f.calls = 0;
        s.ibo_ops = &ibo;
        s.ibo_opaque = &f;
        CHECK(adreno_ir3_step(&s, denied[i], 1) == ADRENO_IR3_UNSUPPORTED);
        CHECK(!f.calls && !memory.writes && !s.executed && !s.pc);
    }
    global_init(&s, &memory, base);
    CHECK(adreno_ir3_step(&s, stib, 1) == ADRENO_IR3_GLOBAL_FAULT);
    CHECK(!memory.writes && !s.executed); /* Missing descriptor owner is a fault. */
    const AdrenoIR3Status invalid[] = {
        ADRENO_IR3_END, ADRENO_IR3_WAIT_BARRIER, ADRENO_IR3_WAIT_SCALAR,
    };
    for (unsigned i = 0; i < sizeof(invalid) / sizeof(invalid[0]); i++) {
        global_init(&s, &memory, base);
        s.ibo_ops = &ibo;
        s.ibo_opaque = &f;
        f.status = invalid[i];
        CHECK(adreno_ir3_step(&s, stib, 1) == ADRENO_IR3_BACKEND_FAULT);
        CHECK(!memory.writes && !s.executed && !s.pc);
    }
    passed++;
}


/* Authored LDL words follow Mesa 25.1.9 ir3-cat6.xml, not captured firmware. */
static void local_load_raw_bits_and_aliases(void)
{
    static const uint64_t loads[3][4] = {
        { UINT64_C(0xc042000801823fe1), UINT64_C(0xc042000802823fe1),
          UINT64_C(0xc042000803823fe1), UINT64_C(0xc042000804823fe1) },
        { UINT64_C(0xc046000801823fe1), UINT64_C(0xc046000802823fe1),
          UINT64_C(0xc046000803823fe1), UINT64_C(0xc046000804823fe1) },
        { UINT64_C(0xc04a000801823fe1), UINT64_C(0xc04a000802823fe1),
          UINT64_C(0xc04a000803823fe1), UINT64_C(0xc04a000804823fe1) },
    };
    static const uint32_t values[] = {
        0x3f800000, 0x80000000, 0x7fc01234, 0xffffffff,
    };
    for (unsigned type = 0; type < 3; type++) {
        for (unsigned count = 1; count <= 4; count++) {
            AdrenoIR3State s;
            uint8_t memory[48];
            uint32_t before[4];
            memset(memory, 0xa5, sizeof(memory));
            init(&s);
            CHECK(adreno_ir3_bind_workgroup(&s, 1, memory, sizeof(memory)));
            memcpy(s.r, values, sizeof(values));
            s.r[8] = 32;
            s.r[9] = s.r[10] = 0xfeedface;
            s.r[11] = 0;
            memcpy(before, s.r + 8, sizeof(before));
            const uint64_t code[] = {
                UINT64_C(0xc102171004800000), /* stl.f32 l[r2.w+16],r0.x,4 */
                loads[type][count - 1],      /* ldl.{f,u,s}32 r2.x,l[r2.x-16],n */
                END,
            };
            CHECK(run(&s, code, 3, 16) == ADRENO_IR3_END);
            CHECK(s.pc == 2 && s.executed == 3);
            for (unsigned i = 0; i < 4; i++) {
                CHECK(s.r[8 + i] == (i < count ? values[i] : before[i]));
                for (unsigned j = 0; j < 4; j++) {
                    CHECK(memory[16 + i * 4 + j] == ((values[i] >> (j * 8)) & 255));
                }
            }
            CHECK(memory[15] == 0xa5 && memory[32] == 0xa5);
            CHECK(s.local_store_instructions == 1 && s.local_bytes_written == 16);
            CHECK(!s.global_load_instructions && !s.global_store_instructions);
        }
    }
    passed++;
}

static void local_load_signed_offsets_and_limit(void)
{
    AdrenoIR3State s;
    uint8_t memory[4112];
    memset(memory, 0xa5, sizeof(memory));
    memcpy(memory, "\x44\x33\x22\x11\x88\x77\x66\x55"
                   "\xcc\xbb\xaa\x99\x00\xff\xee\xdd", 16);
    memcpy(memory + 4096, "\xdd\xcc\xbb\xaa", 4);

    init(&s);
    CHECK(adreno_ir3_bind_workgroup(&s, 1, memory, sizeof(memory)));
    s.r[2] = 4096;
    single(&s, UINT64_C(0xc046000c0180a001)); /* ldl.u32 r3.x,l[r0.z-4096],1 */
    CHECK(s.r[12] == 0x11223344);
    init(&s);
    CHECK(adreno_ir3_bind_workgroup(&s, 1, memory, sizeof(memory)));
    s.r[2] = 1;
    single(&s, UINT64_C(0xc046000c01809fff)); /* ldl.u32 r3.x,l[r0.z+4095],1 */
    CHECK(s.r[12] == 0xaabbccdd);

    init(&s);
    CHECK(adreno_ir3_bind_workgroup(&s, 1, memory, sizeof(memory)));
    CHECK(adreno_ir3_configure_shared(&s, 1)); /* Existing 2 KiB reference limit. */
    s.r[2] = 2048;
    single(&s, UINT64_C(0xc046000c04808001));
    CHECK(s.r[12] == 0x11223344 && s.r[13] == 0x55667788);
    CHECK(s.r[14] == 0x99aabbcc && s.r[15] == 0xddeeff00);
    CHECK(memory[2048] == 0xa5 && !s.local_store_instructions);
    passed++;
}

static void ldl_failure_after_store(uint64_t word, uint32_t address,
                                    size_t local_bytes, bool bound, bool limit,
                                    unsigned footprint, AdrenoIR3Status wanted)
{
    AdrenoIR3State s, before, after;
    uint8_t memory[2064], original[sizeof(memory)];
    memset(memory, 0xa5, sizeof(memory));
    init(&s);
    CHECK(adreno_ir3_configure_registers(&s, footprint, 0));
    CHECK(adreno_ir3_bind_workgroup(&s, 1, memory, sizeof(memory)));
    if (limit) {
        CHECK(adreno_ir3_configure_shared(&s, 1));
    }
    for (unsigned i = 0; i < ADRENO_IR3_GPRS; i++) {
        s.r[i] = 0xfeed0000 + i;
    }
    s.r[3] = 0;
    s.r[4] = 0xdecafbad;
    CHECK(adreno_ir3_step(&s, UINT64_C(0xc106070001800008), 3) ==
          ADRENO_IR3_RUNNING); /* A real prior STL must remain committed. */
    s.r[8] = address;
    s.local_memory = bound ? memory : NULL;
    s.local_bytes = bound ? local_bytes : 0;
    memcpy(&before, &s, sizeof(before));
    memcpy(original, memory, sizeof(memory));
    CHECK(adreno_ir3_step(&s, word, 3) == wanted);
    CHECK(s.pc == 1 && s.executed == 1 && s.fault_instruction == word);
    CHECK(s.local_store_instructions == 1 && s.local_bytes_written == 4);
    CHECK(!memcmp(memory, original, sizeof(memory)));
    CHECK(!memcmp(memory, "\xad\xfb\xca\xde", 4));
    memcpy(&after, &s, sizeof(after));
    after.status = before.status;
    after.fault_instruction = before.fault_instruction;
    CHECK(!memcmp(&after, &before, sizeof(before)));
}

static void local_load_fault_atomicity(void)
{
    const uint64_t vector = UINT64_C(0xc046000c04820001);
    ldl_failure_after_store(UINT64_C(0xc046000c01823ff9), 0, 16,
                            true, false, 48, ADRENO_IR3_BAD_MEMORY);
    ldl_failure_after_store(vector, 2, 32, true, false, 48, ADRENO_IR3_BAD_MEMORY);
    ldl_failure_after_store(vector, 4, 16, true, false, 48, ADRENO_IR3_BAD_MEMORY);
    ldl_failure_after_store(vector, 0, 0, false, false, 48, ADRENO_IR3_BAD_MEMORY);
    ldl_failure_after_store(vector, 2044, 2064, true, true, 48,
                            ADRENO_IR3_BAD_MEMORY);
    passed++;
}

static void local_load_scope_and_footprint(void)
{
    static const struct {
        uint64_t word;
        unsigned footprint;
        AdrenoIR3Status status;
    } cases[] = {
        { UINT64_C(0xc044000c01820001), 48, ADRENO_IR3_UNSUPPORTED }, /* U16 */
        { UINT64_C(0xc046000c00820001), 48, ADRENO_IR3_UNSUPPORTED }, /* zero */
        { UINT64_C(0xc046000c05820001), 48, ADRENO_IR3_UNSUPPORTED }, /* five */
        { UINT64_C(0xc046000c01820000), 48, ADRENO_IR3_UNSUPPORTED }, /* bit 0 */
        { UINT64_C(0xc046000c01020001), 48, ADRENO_IR3_UNSUPPORTED }, /* bit 23 */
        { UINT64_C(0xc056000c01820001), 48, ADRENO_IR3_UNSUPPORTED }, /* extension */
        { UINT64_C(0xc04600bf02820001), 48, ADRENO_IR3_BAD_REGISTER },
        { UINT64_C(0xc046001f02820001), 8, ADRENO_IR3_BAD_REGISTER },
        { UINT64_C(0xc046000c01880001), 8, ADRENO_IR3_BAD_REGISTER },
        { UINT64_C(0xc046000c01be0001), 48, ADRENO_IR3_BAD_REGISTER }, /* p0 */
        { UINT64_C(0xc04600c001820001), 48, ADRENO_IR3_BAD_REGISTER }, /* shared dst */
    };
    for (unsigned i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
        ldl_failure_after_store(cases[i].word, 0, 32, true, false,
                                cases[i].footprint, cases[i].status);
    }
    static const struct {
        uint64_t word;
        unsigned footprint, first, count, address;
    } legal[] = {
        { UINT64_C(0xc04600bf01820001), 48, 191, 1, 28 },
        { UINT64_C(0xc04600bc04820001), 48, 188, 4, 16 },
        { UINT64_C(0xc046001c04820001), 8, 28, 4, 16 },
    };
    for (unsigned n = 0; n < sizeof(legal) / sizeof(legal[0]); n++) {
        AdrenoIR3State s;
        uint8_t memory[32], original[sizeof(memory)];
        uint32_t before[ADRENO_IR3_GPRS];
        init(&s);
        CHECK(adreno_ir3_configure_registers(&s, legal[n].footprint, 0));
        memset(memory, 0xa5, sizeof(memory));
        CHECK(adreno_ir3_bind_workgroup(&s, 1, memory, sizeof(memory)));
        for (unsigned i = 0; i < ADRENO_IR3_GPRS; i++) {
            s.r[i] = 0xfeed0000 + i;
        }
        s.r[11] = 0;
        CHECK(adreno_ir3_step(&s, UINT64_C(0xc102171004800000), 3) ==
              ADRENO_IR3_RUNNING); /* Actual STL fills memory[16..31]. */
        s.r[8] = legal[n].address;
        memcpy(before, s.r, sizeof(before));
        memcpy(original, memory, sizeof(memory));
        CHECK(adreno_ir3_step(&s, legal[n].word, 3) == ADRENO_IR3_RUNNING);
        CHECK(s.pc == 2 && s.executed == 2 && !memcmp(memory, original, sizeof(memory)));
        for (unsigned i = 0; i < ADRENO_IR3_GPRS; i++) {
            unsigned value = before[i];
            if (i >= legal[n].first && i - legal[n].first < legal[n].count) {
                value = 0xfeed0000 + (legal[n].address - 16) / 4 + i - legal[n].first;
            }
            CHECK(s.r[i] == value);
        }
        CHECK(s.local_store_instructions == 1 && s.local_bytes_written == 16);
    }
    passed++;
}

/* Local ATOMIC.ADD uses independent native words, never a shared encoder. */
static void atomic_result(uint64_t word, unsigned address_reg, unsigned addend_reg,
                          unsigned destination, uint32_t address, uint32_t old,
                          uint32_t addend, uint32_t result, unsigned footprint,
                          size_t local_bytes, bool limit)
{
    AdrenoIR3State s, expected;
    uint8_t memory[2064], original[sizeof(memory)];
    init(&s);
    CHECK(adreno_ir3_configure_registers(&s, footprint, 0));
    memset(memory, 0xa5, sizeof(memory));
    CHECK(adreno_ir3_bind_workgroup(&s, 1, memory, sizeof(memory)));
    if (limit) {
        CHECK(adreno_ir3_configure_shared(&s, 1)); /* 2048-byte configured limit. */
    }
    s.local_bytes = local_bytes;
    for (unsigned i = 0; i < ADRENO_IR3_GPRS; i++) {
        s.r[i] = 0xfeed0000 + i;
    }
    s.r[11] = address;
    s.r[10] = old;
    CHECK(adreno_ir3_step(&s, UINT64_C(0xc106170001800014), 3) ==
          ADRENO_IR3_RUNNING); /* Actual STL seeds the target. */
    s.r[address_reg] = address;
    s.r[addend_reg] = addend;
    memcpy(original, memory, sizeof(memory));
    memcpy(&expected, &s, sizeof(expected));
    expected.r[destination] = old;
    expected.pc++;
    expected.executed++;
    CHECK(adreno_ir3_step(&s, word, 3) == ADRENO_IR3_RUNNING);
    CHECK(!memcmp(&s, &expected, sizeof(s)));
    for (size_t i = 0; i < sizeof(memory); i++) {
        uint8_t wanted = original[i];
        if (i >= address && i - address < 4) {
            wanted = result >> ((i - address) * 8);
        }
        CHECK(memory[i] == wanted);
    }
    CHECK(s.local_store_instructions == 1 && s.local_bytes_written == 4);
    CHECK(!s.local_redirected_stores && !s.global_bytes_read && !s.global_bytes_written);
}

static void local_atomic_add_results(void)
{
    atomic_result(UINT64_C(0xc406000403008001), 2, 3, 4, 12,
                  0x11223344, 5, 0x11223349, 48, 32, false);
    atomic_result(UINT64_C(0xc406010403008001), 2, 3, 4, 12,
                  0x11223344, 5, 0x11223349, 48, 32, false); /* XML bit 40 is x. */
    atomic_result(UINT64_C(0xc406000203008001), 2, 3, 2, 12,
                  11, 5, 16, 48, 32, false); /* Destination aliases address. */
    atomic_result(UINT64_C(0xc406000303008001), 2, 3, 3, 12,
                  9, 7, 16, 48, 32, false); /* Destination aliases addend. */
    atomic_result(UINT64_C(0xc406000402008001), 2, 2, 4, 12,
                  20, 12, 32, 48, 32, false); /* Both sources alias. */
    atomic_result(UINT64_C(0xc406000202008001), 2, 2, 2, 12,
                  4, 12, 16, 48, 32, false); /* All three alias. */
    atomic_result(UINT64_C(0xc406000403008001), 2, 3, 4, 12,
                  0xfffffffeU, 3, 1, 48, 32, false); /* Defined U32 wrap. */
    atomic_result(UINT64_C(0xc406000403008001), 2, 3, 4, 12,
                  0x80000000U, 0, 0x80000000U, 48, 32, false);
    passed++;
}

static void local_atomic_add_boundaries(void)
{
    atomic_result(UINT64_C(0xc40600bfbe2f4001), 189, 190, 191, 28,
                  UINT32_MAX, 1, 0, 48, 32, false);
    atomic_result(UINT64_C(0xc406001f1e074001), 29, 30, 31, 28,
                  5, 6, 11, 8, 32, false);
    atomic_result(UINT64_C(0xc406001f1e074001), 29, 30, 31, 2044,
                  5, 6, 11, 8, 2048, true);
    passed++;
}

static void atomic_rejected(uint64_t word, uint32_t address, size_t local_bytes,
                            bool bound, bool limit, unsigned footprint,
                            AdrenoIR3Status wanted)
{
    AdrenoIR3State s, before, after;
    uint8_t memory[2064], original[sizeof(memory)];
    uint32_t shared[ADRENO_IR3_SHARED_DWORDS] = { 0 };
    init(&s);
    CHECK(adreno_ir3_configure_registers(&s, footprint, 0));
    memset(memory, 0xa5, sizeof(memory));
    CHECK(adreno_ir3_bind_workgroup(&s, 1, memory, sizeof(memory)));
    if (limit) {
        CHECK(adreno_ir3_configure_shared(&s, 1));
    }
    s.r[11] = 0;
    s.r[10] = 0x10203040;
    CHECK(adreno_ir3_step(&s, UINT64_C(0xc106170001800014), 4) ==
          ADRENO_IR3_RUNNING);
    s.r[2] = 0;
    s.r[3] = 1;
    CHECK(adreno_ir3_step(&s, UINT64_C(0xc406000403008001), 4) ==
          ADRENO_IR3_RUNNING); /* Earlier real RMW must remain committed. */
    CHECK(s.r[4] == 0x10203040);
    s.r[2] = address;
    s.r[3] = 0x2468;
    s.shared_registers = shared; /* Shared operands still must be rejected. */
    s.shared_register_dwords = ADRENO_IR3_SHARED_DWORDS;
    s.local_memory = bound ? memory : NULL;
    s.local_bytes = bound ? local_bytes : 0;
    memcpy(&before, &s, sizeof(before));
    memcpy(original, memory, sizeof(memory));
    CHECK(adreno_ir3_step(&s, word, 4) == wanted);
    CHECK(s.pc == 2 && s.executed == 2 && s.fault_instruction == word);
    CHECK(s.local_store_instructions == 1 && s.local_bytes_written == 4);
    CHECK(!memcmp(memory, original, sizeof(memory)));
    CHECK(!memcmp(memory, "\x41\x30\x20\x10", 4));
    memcpy(&after, &s, sizeof(after));
    after.status = before.status;
    after.fault_instruction = before.fault_instruction;
    CHECK(!memcmp(&after, &before, sizeof(before)));
    memcpy(&after, &s, sizeof(after));
    CHECK(adreno_ir3_step(&s, UINT64_C(0xc406000403008001), 4) == wanted);
    CHECK(!memcmp(&s, &after, sizeof(s)) && !memcmp(memory, original, sizeof(memory)));
}

static void local_atomic_add_encoding_and_registers(void)
{
    static const struct {
        uint64_t word;
        unsigned footprint;
        AdrenoIR3Status status;
    } cases[] = {
        { UINT64_C(0xc406000403008000), 48, ADRENO_IR3_UNSUPPORTED }, /* bit0 */
        { UINT64_C(0xc406000403008003), 48, ADRENO_IR3_UNSUPPORTED }, /* src3 */
        { UINT64_C(0xc406000403008201), 48, ADRENO_IR3_UNSUPPORTED }, /* two-dim */
        { UINT64_C(0xc406000403008801), 48, ADRENO_IR3_UNSUPPORTED }, /* typed */
        { UINT64_C(0xc406000403009001), 48, ADRENO_IR3_UNSUPPORTED }, /* two-components */
        { UINT64_C(0xc406000403408001), 48, ADRENO_IR3_UNSUPPORTED }, /* address immediate */
        { UINT64_C(0xc406000403808001), 48, ADRENO_IR3_UNSUPPORTED }, /* addend immediate */
        { UINT64_C(0xc406020403008001), 48, ADRENO_IR3_UNSUPPORTED }, /* binding point */
        { UINT64_C(0xc416000403008001), 48, ADRENO_IR3_UNSUPPORTED }, /* global */
        { UINT64_C(0xc426000403008001), 48, ADRENO_IR3_UNSUPPORTED }, /* SSBO immediate */
        { UINT64_C(0xc402000403008001), 48, ADRENO_IR3_UNSUPPORTED }, /* F32 */
        { UINT64_C(0xc404000403008001), 48, ADRENO_IR3_UNSUPPORTED }, /* U16 */
        { UINT64_C(0xc40a000403008001), 48, ADRENO_IR3_UNSUPPORTED }, /* S32 */
        { UINT64_C(0xc446000403008001), 48, ADRENO_IR3_UNSUPPORTED }, /* atomic.sub */
        { UINT64_C(0xc406000403300001), 48, ADRENO_IR3_BAD_REGISTER }, /* shared address */
        { UINT64_C(0xc4060004033d0001), 48, ADRENO_IR3_BAD_REGISTER }, /* special address */
        { UINT64_C(0xc4060004033e0001), 48, ADRENO_IR3_BAD_REGISTER }, /* predicate address */
        { UINT64_C(0xc4060004c0008001), 48, ADRENO_IR3_BAD_REGISTER }, /* shared addend */
        { UINT64_C(0xc4060004f8008001), 48, ADRENO_IR3_BAD_REGISTER }, /* predicate addend */
        { UINT64_C(0xc40600c003008001), 48, ADRENO_IR3_BAD_REGISTER }, /* shared destination */
        { UINT64_C(0xc40600f803008001), 48, ADRENO_IR3_BAD_REGISTER }, /* predicate destination */
        { UINT64_C(0xc406000403080001), 8, ADRENO_IR3_BAD_REGISTER }, /* outside address footprint */
        { UINT64_C(0xc406000420008001), 8, ADRENO_IR3_BAD_REGISTER }, /* outside addend footprint */
        { UINT64_C(0xc406002003008001), 8, ADRENO_IR3_BAD_REGISTER }, /* outside destination footprint */
    };
    for (unsigned i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
        atomic_rejected(cases[i].word, 0, 32, true, false,
                        cases[i].footprint, cases[i].status);
    }
    passed++;
}

static void local_atomic_add_memory_failures(void)
{
    const uint64_t word = UINT64_C(0xc406000403008001);
    atomic_rejected(word, 2, 32, true, false, 48, ADRENO_IR3_BAD_MEMORY);
    atomic_rejected(word, 32, 32, true, false, 48, ADRENO_IR3_BAD_MEMORY);
    atomic_rejected(word, 28, 31, true, false, 48, ADRENO_IR3_BAD_MEMORY);
    atomic_rejected(word, 0xfffffffcU, 32, true, false, 48, ADRENO_IR3_BAD_MEMORY);
    atomic_rejected(word, 0, 0, false, false, 48, ADRENO_IR3_BAD_MEMORY);
    atomic_rejected(word, 2048, 2064, true, true, 48, ADRENO_IR3_BAD_MEMORY);
    atomic_rejected(word, 2052, 2064, true, true, 48, ADRENO_IR3_BAD_MEMORY);
    atomic_rejected(word, 2044, 2047, true, true, 48, ADRENO_IR3_BAD_MEMORY);
    passed++;
}


/* Authored LDIB words follow the fixed Mesa XML; no production encoder is used. */
static AdrenoIR3Status resolve_ibo_load(void *opaque, unsigned slot,
    unsigned descriptor, uint64_t offset, size_t bytes, uint64_t *address)
{
    IboFixture *f = opaque;
    f->calls++;
    f->slot = slot;
    f->descriptor = descriptor;
    f->offset = offset;
    f->bytes = bytes;
    *address = f->base + offset;
    return f->status;
}

static const AdrenoIR3IboOps load_ibo = { .resolve_load = resolve_ibo_load };

static void bindless_ldib_vectors_and_aliases(void)
{
    static const uint64_t words[] = {
        UINT64_C(0xc026000808618100), UINT64_C(0xc026000808619101),
        UINT64_C(0xc02600080861a100), UINT64_C(0xc02600080861b101),
    };
    static const uint32_t wanted[] = {
        0x12345678, 0x80000000, 0x7fc01234, 0xffffffff,
    };
    for (unsigned n = 0; n < 4; n++) {
        AdrenoIR3State s;
        GlobalMemory m;
        IboFixture f = { .base = UINT64_C(0x123456000) };
        global_init(&s, &m, f.base);
        memset(m.permissions, 1, sizeof(m.permissions)); /* Read-only owner RAM. */
        memcpy(m.data + 16, "\x78\x56\x34\x12\x00\x00\x00\x80"
                           "\x34\x12\xc0\x7f\xff\xff\xff\xff", 16);
        s.ibo_ops = &load_ibo;
        s.ibo_opaque = &f;
        s.r[8] = 4; /* Coordinate aliases the first destination. */
        s.r[12] = 0xfacefeed;
        single(&s, words[n]);
        CHECK(f.calls == 1 && !f.slot && !f.descriptor);
        CHECK(f.offset == 16 && f.bytes == (n + 1) * 4);
        CHECK(m.reads == 1 && !m.writes && m.last_va == f.base + 16);
        CHECK(m.last_bytes == (n + 1) * 4);
        for (unsigned i = 0; i <= n; i++) {
            CHECK(s.r[8 + i] == wanted[i]);
        }
        CHECK(s.r[12] == 0xfacefeed);
        CHECK(s.global_load_instructions == 1 && s.global_bytes_read == (n + 1) * 4);
        CHECK(!s.global_store_instructions && !s.global_bytes_written);
        CHECK(!s.global_fault_address && !s.global_fault_write);
    }

    AdrenoIR3State s;
    GlobalMemory m;
    IboFixture f = { 0 };
    global_init(&s, &m, UINT64_C(0x3fffffffc));
    memcpy(m.data, "\xef\xbe\xad\xde", 4);
    s.r[8] = UINT32_MAX; /* Zero extend before multiplying by four. */
    s.ibo_ops = &load_ibo;
    s.ibo_opaque = &f;
    single(&s, UINT64_C(0xc027fe0808618108)); /* slot4, descriptor255 */
    CHECK(f.slot == 4 && f.descriptor == 255 && f.offset == UINT64_C(0x3fffffffc));
    CHECK(m.last_va == UINT64_C(0x3fffffffc) && s.r[8] == 0xdeadbeef);
    passed++;
}

static void bindless_ldib_register_boundaries(void)
{
    static const struct {
        uint64_t word;
        unsigned footprint, first, count;
    } valid[] = {
        { UINT64_C(0xc02600bf00618100), 48, 191, 1 },
        { UINT64_C(0xc02600bc0061b100), 48, 188, 4 },
        { UINT64_C(0xc026001c0061b100), 8, 28, 4 },
    };
    for (unsigned n = 0; n < sizeof(valid) / sizeof(valid[0]); n++) {
        AdrenoIR3State s;
        GlobalMemory m;
        IboFixture f = { .base = UINT64_C(0x123456000) };
        global_init(&s, &m, f.base);
        CHECK(adreno_ir3_configure_registers(&s, valid[n].footprint, 0));
        s.r[0] = 28; /* Four-component access ends exactly at the RAM boundary. */
        memset(m.data + 112, 0x3c, 16);
        s.ibo_ops = &load_ibo;
        s.ibo_opaque = &f;
        single(&s, valid[n].word);
        CHECK(m.last_va == f.base + 112 && m.last_bytes == valid[n].count * 4);
        for (unsigned i = 0; i < valid[n].count; i++) {
            CHECK(s.r[valid[n].first + i] == 0x3c3c3c3c);
        }
    }
    static const struct {
        uint64_t word;
        unsigned footprint;
    } invalid[] = {
        { UINT64_C(0xc02600bf00619100), 48 }, /* r191 plus one */
        { UINT64_C(0xc02600c000618100), 48 }, /* outside full GPR bank */
        { UINT64_C(0xc02600f800618100), 48 }, /* predicate destination */
        { UINT64_C(0xc026001c0061b100), 7 },  /* configured footprint */
        { UINT64_C(0xc026000820618100), 8 },  /* coordinate beyond footprint */
        { UINT64_C(0xc0260008d4618100), 48 }, /* shared coordinate excluded */
        { UINT64_C(0xc0260008f8618100), 48 }, /* predicate coordinate */
    };
    for (unsigned n = 0; n < sizeof(invalid) / sizeof(invalid[0]); n++) {
        AdrenoIR3State s, before;
        GlobalMemory m;
        IboFixture f = { .base = UINT64_C(0x123456000) };
        global_init(&s, &m, f.base);
        CHECK(adreno_ir3_configure_registers(&s, invalid[n].footprint, 0));
        s.ibo_ops = &load_ibo;
        s.ibo_opaque = &f;
        before = s;
        CHECK(adreno_ir3_step(&s, invalid[n].word, 1) == ADRENO_IR3_BAD_REGISTER);
        CHECK(!f.calls && !m.reads && !m.writes && !s.pc && !s.executed);
        CHECK(!memcmp(s.r, before.r, sizeof(s.r)));
    }
    passed++;
}

static void bindless_ldib_encoding_scope(void)
{
    const uint64_t word = UINT64_C(0xc026000808618100);
    const uint64_t rejected[] = {
        word | (UINT64_C(1) << 6), word | (UINT64_C(2) << 6),
        word | (UINT64_C(1) << 9), word | (UINT64_C(1) << 11),
        word | (UINT64_C(1) << 23), word | (UINT64_C(1) << 4),
        word | (UINT64_C(1) << 54), word | (UINT64_C(1) << 40),
        (word & ~(UINT64_C(7) << 49)) | (UINT64_C(4) << 49), /* S16 */
        word & ~(UINT64_C(1) << 8),
        word | (UINT64_C(5) << 1), word ^ (UINT64_C(1) << 20),
        word | (UINT64_C(1) << 52),
    };
    for (unsigned n = 0; n < sizeof(rejected) / sizeof(rejected[0]); n++) {
        AdrenoIR3State s;
        GlobalMemory m;
        IboFixture f = { .base = UINT64_C(0x123456000) };
        global_init(&s, &m, f.base);
        s.ibo_ops = &load_ibo;
        s.ibo_opaque = &f;
        s.r[8] = 1;
        CHECK(adreno_ir3_step(&s, rejected[n], 1) == ADRENO_IR3_UNSUPPORTED);
        CHECK(!f.calls && !m.reads && !m.writes && !s.pc && !s.executed);
        CHECK(s.r[8] == 1);
    }
    passed++;
}

static void bindless_ldib_read_failure_atomicity(void)
{
    static const AdrenoIR3IboOps store_only = { .resolve_store = resolve_ibo };
    static const AdrenoIR3GlobalOps no_read = { .write = global_write };
    const uint64_t word = UINT64_C(0xc02600080861b100);
    const AdrenoIR3Status wanted[] = {
        ADRENO_IR3_GLOBAL_FAULT, ADRENO_IR3_GLOBAL_FAULT,
        ADRENO_IR3_GLOBAL_FAULT, ADRENO_IR3_GLOBAL_FAULT,
        ADRENO_IR3_BAD_MEMORY, ADRENO_IR3_BACKEND_FAULT,
        ADRENO_IR3_BACKEND_FAULT, ADRENO_IR3_BACKEND_FAULT,
        ADRENO_IR3_GLOBAL_FAULT, ADRENO_IR3_BAD_MEMORY,
    };
    for (unsigned mode = 0; mode < sizeof(wanted) / sizeof(wanted[0]); mode++) {
        AdrenoIR3State s, before, after;
        GlobalMemory m;
        IboFixture f = { .base = UINT64_C(0x123456000) };
        uint8_t local[16], original[sizeof(m.data)];
        global_init(&s, &m, f.base);
        memset(local, 0xa5, sizeof(local));
        CHECK(adreno_ir3_bind_workgroup(&s, 1, local, sizeof(local)));
        s.r[3] = 0;
        s.r[4] = 0xdecafbad;
        CHECK(adreno_ir3_step(&s, UINT64_C(0xc106070001800008), 3) ==
              ADRENO_IR3_RUNNING); /* Earlier real STL remains committed. */
        s.r[8] = 4;
        s.r[9] = 0x11111111;
        s.r[10] = 0x22222222;
        s.r[11] = 0x33333333;
        s.ibo_ops = &load_ibo;
        s.ibo_opaque = &f;
        switch (mode) {
        case 0: s.ibo_ops = NULL; break;
        case 1: s.ibo_ops = &store_only; break;
        case 2: s.global_ops = &no_read; break;
        case 3: f.status = ADRENO_IR3_GLOBAL_FAULT; break;
        case 4: f.status = ADRENO_IR3_BAD_MEMORY; break;
        case 5: f.status = ADRENO_IR3_END; break;
        case 6: f.status = ADRENO_IR3_WAIT_BARRIER; break;
        case 7: f.status = ADRENO_IR3_WAIT_SCALAR; break;
        case 8: m.permissions[22] = 2; break; /* Six bytes copied, then denied. */
        case 9: f.base = UINT64_MAX - 23; break;
        }
        memcpy(&before, &s, sizeof(before));
        memcpy(original, m.data, sizeof(original));
        CHECK(adreno_ir3_step(&s, word, 3) == wanted[mode]);
        CHECK(s.pc == 1 && s.executed == 1 && s.fault_instruction == word);
        CHECK(!s.global_load_instructions && !s.global_bytes_read);
        CHECK(!s.global_store_instructions && !s.global_bytes_written);
        CHECK(!s.global_fault_write && !s.global_fault_bytes_completed);
        CHECK(f.calls == (mode >= 3) && m.reads == (mode == 8) && !m.writes);
        CHECK(s.global_fault_address == (mode < 3 ? 0 : f.base + 16));
        CHECK(!memcmp(local, "\xad\xfb\xca\xde", 4));
        CHECK(s.local_store_instructions == 1 && s.local_bytes_written == 4);
        CHECK(!memcmp(m.data, original, sizeof(original)));
        memcpy(&after, &s, sizeof(after));
        after.status = before.status;
        after.fault_instruction = before.fault_instruction;
        after.global_fault_address = before.global_fault_address;
        CHECK(!memcmp(&after, &before, sizeof(before)));
        CHECK(adreno_ir3_step(&s, word, 3) == wanted[mode]);
        CHECK(f.calls == (mode >= 3) && m.reads == (mode == 8));
    }
    passed++;
}


/* Mesa 25.1.9 disasm.c fixes the first U16 word; other fields are literal. */
static void bindless_stib_u16_vectors_and_banks(void)
{
    static const AdrenoIR3IboOps ibo = { .resolve_store = resolve_ibo };
    static const uint64_t words[] = {
        UINT64_C(0xc024040510674100), UINT64_C(0xc024040510675100),
        UINT64_C(0xc024040510676100), UINT64_C(0xc024040510677100),
    }; /* half5..8, full16 coordinate, descriptor2; no merged-bank alias. */
    static const uint16_t values[] = { 0x1234, 0x8000, 0xffff, 0x00ab };
    static const uint8_t wanted[] = { 0x34, 0x12, 0x00, 0x80, 0xff, 0xff, 0xab, 0x00 };
    const uint64_t base = UINT64_C(0x123456000);

    for (unsigned merged = 0; merged < 2; merged++) {
        AdrenoIR3State s;
        GlobalMemory m;
        IboFixture f = { .base = base };
        global_init(&s, &m, base);
        s.merged_regs = merged;
        s.ibo_ops = &ibo;
        s.ibo_opaque = &f;
        s.r[0] = 3;
        CHECK(adreno_ir3_reg_write(&s, 2, true, 0xcafe));
        single(&s, UINT64_C(0xc024040200674100)); /* Exact upstream fixture. */
        CHECK(f.calls == 1 && f.slot == 0 && f.descriptor == 2);
        CHECK(f.offset == 6 && f.bytes == 2 && m.writes == 1 && !m.reads);
        CHECK(m.data[5] == 0xa5 && m.data[6] == 0xfe && m.data[7] == 0xca &&
              m.data[8] == 0xa5 && s.global_bytes_written == 2);

        for (unsigned n = 1; n <= 4; n++) {
            uint32_t before_r[ADRENO_IR3_GPRS];
            uint16_t before_h[ADRENO_IR3_GPRS];
            global_init(&s, &m, base);
            s.merged_regs = merged;
            f = (IboFixture) { .base = base };
            s.ibo_ops = &ibo;
            s.ibo_opaque = &f;
            memset(m.permissions, 2, sizeof(m.permissions)); /* Write-only C owner. */
            for (unsigned i = 0; i < ADRENO_IR3_GPRS; i++) {
                s.r[i] = 0xdeadbeef;
                s.h[i] = 0x5a5a;
            }
            s.r[16] = 3;
            for (unsigned i = 0; i < 4; i++) {
                CHECK(adreno_ir3_reg_write(&s, 5 + i, true, values[i]));
            }
            memcpy(before_r, s.r, sizeof(before_r));
            memcpy(before_h, s.h, sizeof(before_h));
            single(&s, words[n - 1]);
            CHECK(f.calls == 1 && f.offset == 6 && f.bytes == n * 2);
            CHECK(f.slot == 0 && f.descriptor == 2 && m.writes == 1 && !m.reads);
            CHECK(m.last_va == base + 6 && m.last_bytes == n * 2);
            for (unsigned i = 0; i < sizeof(m.data); i++) {
                CHECK(m.data[i] == (i >= 6 && i < 6 + n * 2 ? wanted[i - 6] : 0xa5));
            }
            CHECK(!memcmp(s.r, before_r, sizeof(before_r)));
            CHECK(!memcmp(s.h, before_h, sizeof(before_h)));
            CHECK(s.global_store_instructions == 1 && s.global_bytes_written == n * 2);
            CHECK(!s.global_load_instructions && !s.global_bytes_read);
            CHECK(!s.global_fault_address && !s.global_fault_write &&
                  !s.global_fault_bytes_completed);
        }
    }

    AdrenoIR3State s;
    GlobalMemory m;
    IboFixture f = { .base = 0 };
    global_init(&s, &m, UINT64_C(0x1fffffffe));
    s.ibo_ops = &ibo;
    s.ibo_opaque = &f;
    s.r[16] = UINT32_MAX;
    for (unsigned i = 0; i < 4; i++) {
        CHECK(adreno_ir3_reg_write(&s, 5 + i, true, values[i]));
    }
    single(&s, UINT64_C(0xc025fe0510677108));
    CHECK(f.calls == 1 && f.slot == 4 && f.descriptor == 255);
    CHECK(f.offset == UINT64_C(0x1fffffffe) && f.bytes == 8);
    CHECK(m.last_va == UINT64_C(0x1fffffffe) && !memcmp(m.data, wanted, 8));
    CHECK(m.data[8] == 0xa5 && !m.reads && m.writes == 1);

    uint32_t shared[ADRENO_IR3_SHARED_DWORDS] = { 0xdecafbad, 3 };
    global_init(&s, &m, base);
    f = (IboFixture) { .base = base };
    s.ibo_ops = &ibo;
    s.ibo_opaque = &f;
    s.shared_registers = shared;
    s.shared_register_dwords = ADRENO_IR3_SHARED_DWORDS;
    single(&s, UINT64_C(0xc02604c0c1674100)); /* Existing U32 shared data/coordinate. */
    CHECK(f.offset == 12 && f.bytes == 4 && f.calls == 1 && m.writes == 1);
    CHECK(!memcmp(m.data + 12, "\xad\xfb\xca\xde", 4));
    CHECK(shared[0] == 0xdecafbad && shared[1] == 3);

    global_init(&s, &m, base);
    f = (IboFixture) { .base = base };
    shared[0] = 3;
    s.ibo_ops = &ibo;
    s.ibo_opaque = &f;
    s.shared_registers = shared;
    s.shared_register_dwords = ADRENO_IR3_SHARED_DWORDS;
    CHECK(adreno_ir3_reg_write(&s, 5, true, 0x8910));
    single(&s, UINT64_C(0xc0240405c0674100)); /* U16 still has a full shared coordinate. */
    CHECK(f.offset == 6 && f.bytes == 2 && m.data[6] == 0x10 && m.data[7] == 0x89);
    CHECK(shared[0] == 3 && f.calls == 1 && m.writes == 1);
    passed++;
}

static void bindless_stib_u16_scope_and_registers(void)
{
    static const AdrenoIR3IboOps ibo = { .resolve_store = resolve_ibo };
    const uint64_t word = UINT64_C(0xc024040510674100);
    const uint64_t denied[] = {
        word | UINT64_C(1), word | (UINT64_C(1) << 4),
        word | (UINT64_C(1) << 6), word & ~(UINT64_C(1) << 8),
        word | (UINT64_C(1) << 9), word | (UINT64_C(1) << 11),
        word | (UINT64_C(1) << 20), word | (UINT64_C(1) << 23),
        word | (UINT64_C(1) << 40), word | (UINT64_C(1) << 52),
        word | (UINT64_C(1) << 54), word | (UINT64_C(5) << 1),
    };
    for (unsigned i = 0; i < sizeof(denied) / sizeof(denied[0]) + 8; i++) {
        uint64_t bad;
        if (i < sizeof(denied) / sizeof(denied[0])) {
            bad = denied[i];
        } else {
            unsigned type = i - sizeof(denied) / sizeof(denied[0]);
            if (type == 2 || type == 3) {
                continue;
            }
            bad = (word & ~(UINT64_C(7) << 49)) | ((uint64_t)type << 49);
        }
        AdrenoIR3State s;
        GlobalMemory m;
        IboFixture f = { .base = UINT64_C(0x123456000) };
        global_init(&s, &m, f.base);
        s.ibo_ops = &ibo;
        s.ibo_opaque = &f;
        CHECK(adreno_ir3_step(&s, bad, 1) == ADRENO_IR3_UNSUPPORTED);
        CHECK(!f.calls && !m.reads && !m.writes && !s.pc && !s.executed);
        CHECK(s.fault_instruction == bad && !s.global_bytes_written);
        for (unsigned j = 0; j < sizeof(m.data); j++) {
            CHECK(m.data[j] == 0xa5);
        }
    }

    static const struct {
        uint64_t word;
        unsigned full, half;
        bool merged;
    } cases[] = {
        { UINT64_C(0xc024040700675100), 1, 0, true }, /* half7 valid, half8 outside. */
        { UINT64_C(0xc024040300675100), 1, 1, false }, /* half3 valid, half4 outside. */
        { UINT64_C(0xc02404bf00675100), 48, 48, true }, /* half191 then shared boundary. */
        { UINT64_C(0xc02404c000674100), 48, 48, true }, /* No half shared data. */
        { UINT64_C(0xc02404f400674100), 48, 48, true }, /* a0 is not payload. */
        { UINT64_C(0xc02404f800674100), 48, 48, true }, /* p0 is not payload. */
        { UINT64_C(0xc0240405f8674100), 48, 48, true }, /* p0 is not coordinate. */
        { UINT64_C(0xc0240405f4674100), 48, 48, true }, /* a0 is not coordinate. */
        { UINT64_C(0xc024040504674100), 1, 0, true }, /* Full4 outside full footprint. */
    };
    for (unsigned i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
        AdrenoIR3State s, before, after;
        GlobalMemory m;
        IboFixture f = { .base = UINT64_C(0x123456000) };
        uint32_t shared[ADRENO_IR3_SHARED_DWORDS] = { 0 };
        global_init(&s, &m, f.base);
        s.merged_regs = cases[i].merged;
        CHECK(adreno_ir3_configure_registers(&s, cases[i].full, cases[i].half));
        s.ibo_ops = &ibo;
        s.ibo_opaque = &f;
        s.shared_registers = shared;
        s.shared_register_dwords = ADRENO_IR3_SHARED_DWORDS;
        memcpy(&before, &s, sizeof(before));
        CHECK(adreno_ir3_step(&s, cases[i].word, 1) == ADRENO_IR3_BAD_REGISTER);
        CHECK(!f.calls && !m.reads && !m.writes && !s.pc && !s.executed);
        memcpy(&after, &s, sizeof(after));
        after.status = before.status;
        after.fault_instruction = before.fault_instruction;
        CHECK(!memcmp(&before, &after, sizeof(before)));
    }

    for (unsigned merged = 0; merged < 2; merged++) {
        AdrenoIR3State s;
        GlobalMemory m;
        IboFixture f = { .base = UINT64_C(0x123456000) };
        global_init(&s, &m, f.base);
        s.merged_regs = merged;
        CHECK(adreno_ir3_configure_registers(&s, 48, 48));
        s.ibo_ops = &ibo;
        s.ibo_opaque = &f;
        s.r[0] = 1;
        for (unsigned i = 0; i < 4; i++) {
            CHECK(adreno_ir3_reg_write(&s, 188 + i, true, 0xa100 + i));
        }
        single(&s, UINT64_C(0xc02404bc00677100));
        CHECK(f.offset == 2 && f.bytes == 8 && m.writes == 1 && f.calls == 1);
        CHECK(!memcmp(m.data + 2, "\x00\xa1\x01\xa1\x02\xa1\x03\xa1", 8));
        CHECK(m.data[1] == 0xa5 && m.data[10] == 0xa5);
    }
    passed++;
}

static bool stib_u16_overreported_write(void *opaque, uint64_t va,
    const void *data, size_t bytes, size_t *completed)
{
    GlobalMemory *m = opaque;
    (void)data;
    m->writes++;
    m->last_va = va;
    m->last_bytes = bytes;
    *completed = bytes + 1;
    return true;
}

static bool stib_u16_short_success(void *opaque, uint64_t va,
    const void *data, size_t bytes, size_t *completed)
{
    global_write(opaque, va, data, bytes, completed);
    return true; /* Actual denied fourth byte still leaves a three-byte prefix. */
}

static bool stib_u16_full_failure(void *opaque, uint64_t va,
    const void *data, size_t bytes, size_t *completed)
{
    global_write(opaque, va, data, bytes, completed);
    return false; /* Failure does not imply that the owner wrote zero bytes. */
}

static void bindless_stib_u16_owner_failures(void)
{
    static const AdrenoIR3IboOps ibo = { .resolve_store = resolve_ibo };
    static const AdrenoIR3GlobalOps no_write = { .read = global_read };
    static const AdrenoIR3GlobalOps over = { .write = stib_u16_overreported_write };
    static const AdrenoIR3GlobalOps short_ok = { .write = stib_u16_short_success };
    static const AdrenoIR3GlobalOps full_bad = { .write = stib_u16_full_failure };
    const uint64_t word = UINT64_C(0xc024040510675100);
    const AdrenoIR3Status wanted[] = {
        ADRENO_IR3_GLOBAL_FAULT, ADRENO_IR3_GLOBAL_FAULT,
        ADRENO_IR3_GLOBAL_FAULT, ADRENO_IR3_GLOBAL_FAULT,
        ADRENO_IR3_GLOBAL_FAULT, ADRENO_IR3_BAD_MEMORY,
        ADRENO_IR3_BACKEND_FAULT, ADRENO_IR3_BACKEND_FAULT,
        ADRENO_IR3_BACKEND_FAULT, ADRENO_IR3_BAD_MEMORY,
        ADRENO_IR3_GLOBAL_FAULT, ADRENO_IR3_GLOBAL_FAULT,
        ADRENO_IR3_GLOBAL_FAULT,
    };
    for (unsigned mode = 0; mode < sizeof(wanted) / sizeof(wanted[0]); mode++) {
        AdrenoIR3State s, before, after;
        GlobalMemory m;
        IboFixture f = { .base = UINT64_C(0x123456000) };
        global_init(&s, &m, f.base);
        s.ibo_ops = &ibo;
        s.ibo_opaque = &f;
        s.r[16] = 4;
        CHECK(adreno_ir3_reg_write(&s, 5, true, 0x1234));
        CHECK(adreno_ir3_reg_write(&s, 6, true, 0x8000));
        switch (mode) {
        case 0: s.ibo_ops = NULL; break;
        case 1: s.ibo_ops = &load_ibo; break;
        case 2: s.global_ops = NULL; break;
        case 3: s.global_ops = &no_write; break;
        case 4: f.status = ADRENO_IR3_GLOBAL_FAULT; break;
        case 5: f.status = ADRENO_IR3_BAD_MEMORY; break;
        case 6: f.status = ADRENO_IR3_END; break;
        case 7: f.status = ADRENO_IR3_WAIT_BARRIER; break;
        case 8: f.status = ADRENO_IR3_WAIT_SCALAR; break;
        case 9: f.base = UINT64_MAX - 9; break;
        case 10: s.global_ops = &over; break;
        case 11: s.global_ops = &short_ok; m.permissions[11] = 1; break;
        case 12: s.global_ops = &full_bad; break;
        }
        memcpy(&before, &s, sizeof(before));
        CHECK(adreno_ir3_step(&s, word, 1) == wanted[mode]);
        unsigned prefix = mode == 11 ? 3 : mode == 12 ? 4 : 0;
        CHECK(f.calls == (mode >= 2) && m.writes == (mode >= 10) && !m.reads);
        CHECK(!s.pc && !s.executed && !s.global_store_instructions);
        CHECK(s.global_bytes_written == prefix && s.global_fault_bytes_completed == prefix);
        CHECK(s.global_fault_write == (mode >= 2));
        CHECK(s.global_fault_address ==
              (mode < 2 ? 0 : f.base + 8 + (mode == 11 ? 3 : 0)));
        static const uint8_t bytes[] = { 0x34, 0x12, 0x00, 0x80 };
        for (unsigned i = 0; i < sizeof(m.data); i++) {
            CHECK(m.data[i] == (i >= 8 && i < 8 + prefix ? bytes[i - 8] : 0xa5));
        }
        memcpy(&after, &s, sizeof(after));
        after.status = before.status;
        after.fault_instruction = before.fault_instruction;
        after.global_bytes_written = before.global_bytes_written;
        after.global_fault_address = before.global_fault_address;
        after.global_fault_bytes_completed = before.global_fault_bytes_completed;
        after.global_fault_write = before.global_fault_write;
        CHECK(!memcmp(&before, &after, sizeof(before)));
        CHECK(adreno_ir3_step(&s, word, 1) == wanted[mode]);
        CHECK(f.calls == (mode >= 2) && m.writes == (mode >= 10));
    }
    passed++;
}

static void bindless_stib_u16_prefix_commit(void)
{
    static const AdrenoIR3IboOps ibo = { .resolve_store = resolve_ibo };
    static const uint16_t values[] = { 0x1234, 0x8000, 0xffff, 0x00ab };
    static const uint8_t wanted[] = { 0x34, 0x12, 0x00, 0x80, 0xff, 0xff, 0xab, 0x00 };
    const uint64_t word = UINT64_C(0xc024040510677100);
    for (unsigned prefix = 0; prefix <= 8; prefix++) {
        AdrenoIR3State s;
        GlobalMemory m;
        IboFixture f = { .base = UINT64_C(0x123456000) };
        global_init(&s, &m, f.base);
        s.ibo_ops = &ibo;
        s.ibo_opaque = &f;
        s.r[0] = 0;
        s.r[3] = 0xdecafbad;
        CHECK(adreno_ir3_step(&s, UINT64_C(0xc026000300674100), 3) ==
              ADRENO_IR3_RUNNING); /* Earlier U32 store remains committed. */
        CHECK(s.global_bytes_written == 4 && s.global_store_instructions == 1);
        s.r[16] = 4;
        for (unsigned i = 0; i < 4; i++) {
            CHECK(adreno_ir3_reg_write(&s, 5 + i, true, values[i]));
        }
        uint32_t before_r[ADRENO_IR3_GPRS];
        uint16_t before_h[ADRENO_IR3_GPRS];
        memcpy(before_r, s.r, sizeof(before_r));
        memcpy(before_h, s.h, sizeof(before_h));
        f.calls = 0;
        if (prefix < 8) {
            m.permissions[8 + prefix] = 1;
        }
        AdrenoIR3Status status = prefix < 8 ? ADRENO_IR3_GLOBAL_FAULT : ADRENO_IR3_RUNNING;
        CHECK(adreno_ir3_step(&s, word, 3) == status);
        CHECK(f.calls == 1 && m.writes == 2 && !m.reads);
        CHECK(f.offset == 8 && f.bytes == 8 && m.last_bytes == 8);
        CHECK(s.global_bytes_written == 4 + prefix);
        CHECK(s.global_store_instructions == (prefix == 8 ? 2 : 1));
        CHECK(s.pc == (prefix == 8 ? 2 : 1) && s.executed == s.pc);
        CHECK(!memcmp(s.r, before_r, sizeof(before_r)));
        CHECK(!memcmp(s.h, before_h, sizeof(before_h)));
        CHECK(!memcmp(m.data, "\xad\xfb\xca\xde", 4));
        for (unsigned i = 4; i < sizeof(m.data); i++) {
            CHECK(m.data[i] == (i >= 8 && i < 8 + prefix ? wanted[i - 8] : 0xa5));
        }
        if (prefix < 8) {
            CHECK(s.global_fault_address == f.base + 8 + prefix && s.global_fault_write);
            CHECK(s.global_fault_bytes_completed == prefix && s.fault_instruction == word);
            CHECK(adreno_ir3_step(&s, word, 3) == status);
            CHECK(f.calls == 1 && m.writes == 2); /* No retry after the fault. */
        } else {
            CHECK(!s.global_fault_address && !s.global_fault_write &&
                  !s.global_fault_bytes_completed);
        }
    }
    passed++;
}

/* These U16 LDIB words are authored from Mesa XML, not upstream raw fixtures. */
static void bindless_ldib_u16_vectors_and_aliases(void)
{
    static const struct {
        unsigned first, coordinate;
        uint64_t words[4];
    } cases[] = {
        { 4, 2, { UINT64_C(0xc024040402618100), UINT64_C(0xc024040402619101),
                  UINT64_C(0xc02404040261a100), UINT64_C(0xc02404040261b101) } },
        { 5, 2, { UINT64_C(0xc024040502618100), UINT64_C(0xc024040502619101),
                  UINT64_C(0xc02404050261a100), UINT64_C(0xc02404050261b101) } },
        { 5, 3, { UINT64_C(0xc024040503618100), UINT64_C(0xc024040503619101),
                  UINT64_C(0xc02404050361a100), UINT64_C(0xc02404050361b101) } },
    };
    static const uint16_t values[] = { 0x1234, 0x8000, 0xffff, 0x00ab };
    static const uint8_t raw[] = { 0x34, 0x12, 0x00, 0x80, 0xff, 0xff, 0xab, 0x00 };
    const uint64_t base = UINT64_C(0x123456000);
    for (unsigned merged = 0; merged < 2; merged++) {
        for (unsigned c = 0; c < sizeof(cases) / sizeof(cases[0]); c++) {
            for (unsigned n = 1; n <= 4; n++) {
                AdrenoIR3State s;
                GlobalMemory m;
                IboFixture f = { .base = base };
                uint32_t wanted_r[ADRENO_IR3_GPRS];
                uint16_t wanted_h[ADRENO_IR3_GPRS];
                global_init(&s, &m, base);
                s.merged_regs = merged;
                s.ibo_ops = &load_ibo;
                s.ibo_opaque = &f;
                memset(m.permissions, 1, sizeof(m.permissions));
                memcpy(m.data + 6, raw, sizeof(raw));
                for (unsigned i = 0; i < ADRENO_IR3_GPRS; i++) {
                    s.r[i] = 0xdeadbeef;
                    s.h[i] = 0x5a5a;
                }
                s.r[cases[c].coordinate] = 3;
                memcpy(wanted_r, s.r, sizeof(wanted_r));
                memcpy(wanted_h, s.h, sizeof(wanted_h));
                for (unsigned i = 0; i < n; i++) {
                    unsigned h = cases[c].first + i;
                    if (merged) {
                        unsigned shift = (h & 1) * 16;
                        wanted_r[h / 2] = (wanted_r[h / 2] & ~(0xffffU << shift)) |
                                          ((uint32_t)values[i] << shift);
                    } else {
                        wanted_h[h] = values[i];
                    }
                }
                single(&s, cases[c].words[n - 1]);
                CHECK(f.calls == 1 && !f.slot && f.descriptor == 2);
                CHECK(f.offset == 6 && f.bytes == n * 2);
                CHECK(m.reads == 1 && !m.writes && m.last_va == base + 6);
                CHECK(m.last_bytes == n * 2 && !memcmp(m.data + 6, raw, sizeof(raw)));
                CHECK(!memcmp(s.r, wanted_r, sizeof(wanted_r)));
                CHECK(!memcmp(s.h, wanted_h, sizeof(wanted_h)));
                CHECK(s.global_load_instructions == 1 && s.global_bytes_read == n * 2);
                CHECK(!s.global_store_instructions && !s.global_bytes_written);
                CHECK(!s.global_fault_address && !s.global_fault_write &&
                      !s.global_fault_bytes_completed);
            }
        }
    }
    AdrenoIR3State s;
    GlobalMemory m;
    IboFixture f = { 0 };
    global_init(&s, &m, UINT64_C(0x1fffffffe));
    s.ibo_ops = &load_ibo;
    s.ibo_opaque = &f;
    s.r[16] = UINT32_MAX;
    s.r[2] = 0xdeadbeef;
    s.r[4] = 0xcafef00d;
    memcpy(m.data, raw, sizeof(raw));
    single(&s, UINT64_C(0xc025fe051061b108)); /* base4, descriptor255, half5..8 */
    CHECK(f.calls == 1 && f.slot == 4 && f.descriptor == 255);
    CHECK(f.offset == UINT64_C(0x1fffffffe) && f.bytes == 8);
    CHECK(m.reads == 1 && !m.writes && m.last_va == UINT64_C(0x1fffffffe));
    CHECK(s.r[16] == UINT32_MAX && s.r[2] == 0x1234beef && s.r[3] == 0xffff8000);
    CHECK(s.r[4] == 0xcafe00ab && s.global_bytes_read == 8);
    passed++;
}

static void bindless_ldib_u16_scope_and_registers(void)
{
    const uint64_t word = UINT64_C(0xc02404050261b100);
    static const struct {
        uint64_t word;
        unsigned full, half, first, count;
    } valid[] = {
        { UINT64_C(0xc02404bf00618100), 48, 48, 191, 1 },
        { UINT64_C(0xc02404bc0061b100), 48, 48, 188, 4 },
        { UINT64_C(0xc02404040061b100), 1, 2, 4, 4 },
    };
    for (unsigned merged = 0; merged < 2; merged++) {
        for (unsigned v = 0; v < sizeof(valid) / sizeof(valid[0]); v++) {
            AdrenoIR3State s;
            GlobalMemory m;
            IboFixture f = { .base = UINT64_C(0x123456000) };
            global_init(&s, &m, f.base);
            s.merged_regs = merged;
            CHECK(adreno_ir3_configure_registers(&s, valid[v].full, valid[v].half));
            s.ibo_ops = &load_ibo;
            s.ibo_opaque = &f;
            s.r[0] = 64 - valid[v].count; /* Last bytes of the 128-byte owner. */
            memset(m.data + 128 - valid[v].count * 2, 0x8c, valid[v].count * 2);
            single(&s, valid[v].word);
            CHECK(f.calls == 1 && f.bytes == valid[v].count * 2 && m.reads == 1);
            CHECK(m.last_va == f.base + 128 - valid[v].count * 2);
            for (unsigned i = 0; i < valid[v].count; i++) {
                CHECK(reg(&s, valid[v].first + i, true) == 0x8c8c);
            }
        }
    }
    static const struct {
        uint64_t word;
        bool merged;
        unsigned full, half;
    } bad_regs[] = {
        { UINT64_C(0xc024040700619100), true, 1, 0 }, /* half7 plus one */
        { UINT64_C(0xc024040300619100), false, 1, 1 }, /* separate half footprint */
        { UINT64_C(0xc02404bf00619100), true, 48, 0 }, /* half191 plus one */
        { UINT64_C(0xc02404bf00619100), false, 48, 48 },
        { UINT64_C(0xc02404c000618100), true, 48, 0 }, /* shared destination */
        { UINT64_C(0xc02404f400618100), true, 48, 0 }, /* a0 */
        { UINT64_C(0xc02404f800618100), true, 48, 0 }, /* p0 */
        { UINT64_C(0xc024040504618100), true, 1, 0 }, /* full4 outside footprint */
        { UINT64_C(0xc0240405c0618100), true, 48, 0 }, /* shared coordinate */
        { UINT64_C(0xc0240405f4618100), true, 48, 0 },
        { UINT64_C(0xc0240405f8618100), true, 48, 0 },
    };
    for (unsigned n = 0; n < sizeof(bad_regs) / sizeof(bad_regs[0]); n++) {
        AdrenoIR3State s, before, after;
        GlobalMemory m;
        IboFixture f = { .base = UINT64_C(0x123456000) };
        uint32_t shared[ADRENO_IR3_SHARED_DWORDS] = { 3 };
        global_init(&s, &m, f.base);
        s.merged_regs = bad_regs[n].merged;
        CHECK(adreno_ir3_configure_registers(&s, bad_regs[n].full, bad_regs[n].half));
        s.ibo_ops = &load_ibo;
        s.ibo_opaque = &f;
        s.shared_registers = shared;
        s.shared_register_dwords = ADRENO_IR3_SHARED_DWORDS;
        memcpy(&before, &s, sizeof(before));
        CHECK(adreno_ir3_step(&s, bad_regs[n].word, 1) == ADRENO_IR3_BAD_REGISTER);
        CHECK(!f.calls && !m.reads && !m.writes && !s.pc && !s.executed);
        memcpy(&after, &s, sizeof(after));
        after.status = before.status;
        after.fault_instruction = before.fault_instruction;
        CHECK(!memcmp(&after, &before, sizeof(before)) && shared[0] == 3);
    }
    const uint64_t rejected[] = {
        word | (UINT64_C(1) << 6), word | (UINT64_C(2) << 6),
        word | (UINT64_C(1) << 9), word | (UINT64_C(1) << 11),
        word | (UINT64_C(1) << 23), word | (UINT64_C(1) << 4),
        word | (UINT64_C(1) << 54), word | (UINT64_C(1) << 40),
        word & ~(UINT64_C(1) << 8), word | (UINT64_C(5) << 1),
        word ^ (UINT64_C(1) << 20), word | (UINT64_C(1) << 52),
    };
    for (unsigned n = 0; n < sizeof(rejected) / sizeof(rejected[0]) + 8; n++) {
        if (n >= sizeof(rejected) / sizeof(rejected[0]) &&
            (n - sizeof(rejected) / sizeof(rejected[0]) == 2 ||
             n - sizeof(rejected) / sizeof(rejected[0]) == 3)) {
            continue;
        }
        uint64_t selected = n < sizeof(rejected) / sizeof(rejected[0]) ? rejected[n] :
            (word & ~(UINT64_C(7) << 49)) |
            ((uint64_t)(n - sizeof(rejected) / sizeof(rejected[0])) << 49);
        AdrenoIR3State s, before;
        GlobalMemory m;
        IboFixture f = { .base = UINT64_C(0x123456000) };
        global_init(&s, &m, f.base);
        s.ibo_ops = &load_ibo;
        s.ibo_opaque = &f;
        s.r[2] = 3;
        before = s;
        CHECK(adreno_ir3_step(&s, selected, 1) == ADRENO_IR3_UNSUPPORTED);
        CHECK(!f.calls && !m.reads && !m.writes && !s.pc && !s.executed);
        CHECK(!memcmp(s.r, before.r, sizeof(s.r)) &&
              !memcmp(s.h, before.h, sizeof(s.h)));
    }
    passed++;
}

static void bindless_ldib_u16_owner_failures(void)
{
    static const AdrenoIR3IboOps store_only = { .resolve_store = resolve_ibo };
    static const AdrenoIR3GlobalOps no_read = { .write = global_write };
    const uint64_t word = UINT64_C(0xc02404050261b100);
    static const AdrenoIR3Status wanted[] = {
        ADRENO_IR3_GLOBAL_FAULT, ADRENO_IR3_GLOBAL_FAULT,
        ADRENO_IR3_GLOBAL_FAULT, ADRENO_IR3_GLOBAL_FAULT,
        ADRENO_IR3_GLOBAL_FAULT, ADRENO_IR3_BAD_MEMORY,
        ADRENO_IR3_BACKEND_FAULT, ADRENO_IR3_BACKEND_FAULT,
        ADRENO_IR3_BACKEND_FAULT, ADRENO_IR3_BAD_MEMORY,
    };
    for (unsigned mode = 0; mode < sizeof(wanted) / sizeof(wanted[0]); mode++) {
        AdrenoIR3State s, before, after;
        GlobalMemory m;
        IboFixture f = { .base = UINT64_C(0x123456000) };
        global_init(&s, &m, f.base);
        s.ibo_ops = &load_ibo;
        s.ibo_opaque = &f;
        s.r[2] = 3;
        s.r[3] = 0x11223344;
        s.r[4] = 0x55667788;
        switch (mode) {
        case 0: s.ibo_ops = NULL; break;
        case 1: s.ibo_ops = &store_only; break;
        case 2: s.global_ops = NULL; break;
        case 3: s.global_ops = &no_read; break;
        case 4: f.status = ADRENO_IR3_GLOBAL_FAULT; break;
        case 5: f.status = ADRENO_IR3_BAD_MEMORY; break;
        case 6: f.status = ADRENO_IR3_END; break;
        case 7: f.status = ADRENO_IR3_WAIT_BARRIER; break;
        case 8: f.status = ADRENO_IR3_WAIT_SCALAR; break;
        case 9: f.base = UINT64_MAX - 10; break;
        }
        memcpy(&before, &s, sizeof(before));
        CHECK(adreno_ir3_step(&s, word, 1) == wanted[mode]);
        CHECK(f.calls == (mode >= 4) && !m.reads && !m.writes);
        CHECK(!s.pc && !s.executed && !s.global_load_instructions && !s.global_bytes_read);
        CHECK(!s.global_store_instructions && !s.global_bytes_written);
        CHECK(!s.global_fault_write && !s.global_fault_bytes_completed);
        CHECK(s.global_fault_address == (mode < 4 ? 0 : f.base + 6));
        memcpy(&after, &s, sizeof(after));
        after.status = before.status;
        after.fault_instruction = before.fault_instruction;
        after.global_fault_address = before.global_fault_address;
        CHECK(!memcmp(&after, &before, sizeof(before)));
        CHECK(adreno_ir3_step(&s, word, 1) == wanted[mode]);
        CHECK(f.calls == (mode >= 4) && !m.reads && !m.writes);
    }
    passed++;
}

static bool ldib_u16_full_read_failure(void *opaque, uint64_t va,
                                      void *data, size_t bytes)
{
    CHECK(global_read(opaque, va, data, bytes));
    return false; /* All temporary bytes were filled, but the read failed. */
}

static void bindless_ldib_u16_whole_read_commit(void)
{
    static const AdrenoIR3GlobalOps full_failure = { .read = ldib_u16_full_read_failure };
    static const uint8_t raw[] = { 0x34, 0x12, 0x00, 0x80, 0xff, 0xff, 0xab, 0x00 };
    const uint64_t word = UINT64_C(0xc02404050261b100);
    for (unsigned merged = 0; merged < 2; merged++) {
        for (unsigned mode = 0; mode < 10; mode++) {
            AdrenoIR3State s, before, after;
            GlobalMemory m;
            IboFixture f = { .base = UINT64_C(0x123456000) };
            uint8_t local[16], original[128];
            global_init(&s, &m, f.base);
            s.merged_regs = merged;
            memset(local, 0xa5, sizeof(local));
            CHECK(adreno_ir3_bind_workgroup(&s, 1, local, sizeof(local)));
            s.r[3] = 0;
            s.r[4] = 0xdecafbad;
            CHECK(adreno_ir3_step(&s, UINT64_C(0xc106070001800008), 3) ==
                  ADRENO_IR3_RUNNING);
            s.r[2] = 3;
            s.r[3] = 0x11223344;
            s.r[4] = 0x55667788;
            memset(s.h, 0x5a, sizeof(s.h));
            s.ibo_ops = &load_ibo;
            s.ibo_opaque = &f;
            memcpy(m.data + 6, raw, sizeof(raw));
            memset(m.permissions, 1, sizeof(m.permissions));
            if (mode < 8) {
                m.permissions[6 + mode] = 2; /* Copy 0..7 bytes, then return false. */
            } else if (mode == 9) {
                s.global_ops = &full_failure;
            }
            memcpy(original, m.data, sizeof(original));
            memcpy(&before, &s, sizeof(before));
            bool ok = mode == 8;
            CHECK(adreno_ir3_step(&s, word, 3) ==
                  (ok ? ADRENO_IR3_RUNNING : ADRENO_IR3_GLOBAL_FAULT));
            CHECK(f.calls == 1 && f.offset == 6 && f.bytes == 8);
            CHECK(m.reads == 1 && !m.writes && m.last_va == f.base + 6 && m.last_bytes == 8);
            CHECK(!memcmp(m.data, original, sizeof(original)));
            CHECK(!memcmp(local, "\xad\xfb\xca\xde", 4));
            for (unsigned i = 4; i < sizeof(local); i++) {
                CHECK(local[i] == 0xa5);
            }
            CHECK(s.local_store_instructions == 1 && s.local_bytes_written == 4);
            CHECK(s.pc == (ok ? 2 : 1) && s.executed == s.pc);
            CHECK(s.global_load_instructions == ok && s.global_bytes_read == (ok ? 8 : 0));
            CHECK(!s.global_store_instructions && !s.global_bytes_written);
            CHECK(!s.global_fault_write && !s.global_fault_bytes_completed);
            if (ok) {
                CHECK(reg(&s, 5, true) == 0x1234 && reg(&s, 6, true) == 0x8000 &&
                      reg(&s, 7, true) == 0xffff && reg(&s, 8, true) == 0x00ab);
                CHECK(!s.global_fault_address);
                if (merged) {
                    CHECK(s.r[2] == 0x12340003 && s.r[3] == 0xffff8000 &&
                          s.r[4] == 0x556600ab && !memcmp(s.h, before.h, sizeof(s.h)));
                } else {
                    CHECK(!memcmp(s.r, before.r, sizeof(s.r)));
                    CHECK(s.h[4] == 0x5a5a && s.h[9] == 0x5a5a);
                }
            } else {
                CHECK(s.global_fault_address == f.base + 6 && s.fault_instruction == word);
                memcpy(&after, &s, sizeof(after));
                after.status = before.status;
                after.fault_instruction = before.fault_instruction;
                after.global_fault_address = before.global_fault_address;
                CHECK(!memcmp(&after, &before, sizeof(before)));
                CHECK(adreno_ir3_step(&s, word, 3) == ADRENO_IR3_GLOBAL_FAULT);
                CHECK(f.calls == 1 && m.reads == 1);
            }
        }
    }
    passed++;
}

/* Fixed cat1 fields from Mesa 25.1.9; no upstream raw U8 COV fixture is claimed. */
static void signed_byte_cov_values_and_aliases(void)
{
    static const struct {
        uint16_t input;
        uint32_t expected;
    } values[] = {
        { 0xa500, 0 }, { 0x8001, 1 }, { 0xff7f, 127 },
        { 0x0080, 0xffffff80 }, { 0x0180, 0xffffff80 },
        { 0xcdfe, 0xfffffffe }, { 0xffff, 0xffffffff },
    };
    static const uint64_t words[] = {
        UINT64_C(0x2019002000000006), UINT64_C(0x2019002100000407),
        UINT64_C(0x2019402000000006), UINT64_C(0x2019402100000407),
    }; /* half6/7 -> half/full32/33; odd cases carry LAST, not an index bit. */
    for (unsigned merged = 0; merged < 2; merged++) {
        for (unsigned full = 0; full < 2; full++) {
            for (unsigned odd = 0; odd < 2; odd++) {
                for (size_t n = 0; n < sizeof(values) / sizeof(values[0]); n++) {
                    AdrenoIR3State s;
                    adreno_ir3_init(&s, NULL, 0, merged);
                    for (unsigned r = 0; r < ADRENO_IR3_GPRS; r++) {
                        s.r[r] = 0xdeadbeef;
                        s.h[r] = 0xface;
                    }
                    CHECK(adreno_ir3_reg_write(&s, 6 + odd, true, values[n].input));
                    uint32_t expected_r[ADRENO_IR3_GPRS];
                    uint16_t expected_h[ADRENO_IR3_GPRS];
                    memcpy(expected_r, s.r, sizeof(expected_r));
                    memcpy(expected_h, s.h, sizeof(expected_h));
                    unsigned dst = 32 + odd;
                    uint32_t expected = values[n].expected;
                    if (full) {
                        expected_r[dst] = expected;
                    } else if (merged) {
                        unsigned shift = odd * 16;
                        expected_r[dst / 2] =
                            (expected_r[dst / 2] & ~(UINT32_C(0xffff) << shift)) |
                            ((expected & 0xffff) << shift);
                    } else {
                        expected_h[dst] = expected;
                    }
                    single(&s, words[full * 2 + odd]);
                    CHECK(!memcmp(s.r, expected_r, sizeof(expected_r)));
                    CHECK(!memcmp(s.h, expected_h, sizeof(expected_h)));
                    CHECK(reg(&s, 6 + odd, true) == values[n].input);
                    CHECK(!s.global_bytes_read && !s.global_bytes_written);
                }
            }
        }
        AdrenoIR3State s;
        adreno_ir3_init(&s, NULL, 0, merged);
        s.r[3] = 0xabcd0080;
        s.h[6] = 0x0180;
        single(&s, UINT64_C(0x2019400300000006)); /* half6 -> full3: real merged alias. */
        CHECK(s.r[3] == 0xffffff80 && s.h[6] == 0x0180);
        adreno_ir3_init(&s, NULL, 0, merged);
        s.r[3] = 0xff7f55aa;
        s.h[6] = 0x55aa;
        s.h[7] = 0xff7f;
        single(&s, UINT64_C(0x2019000600000007)); /* half7 -> half6, preserve sibling. */
        CHECK(reg(&s, 6, true) == 127 && reg(&s, 7, true) == 0xff7f);
        CHECK(s.r[3] == (merged ? UINT32_C(0xff7f007f) : UINT32_C(0xff7f55aa)));
        CHECK(s.h[6] == (merged ? 0x55aa : 127) && s.h[7] == 0xff7f);
    }
    passed++;
}

static void signed_byte_cov_scope_and_repeat(void)
{
    static const uint64_t repeats[] = {
        UINT64_C(0x201903140000000a), UINT64_C(0x20190b140000000a),
        UINT64_C(0x201943140000000a), UINT64_C(0x20194b140000000a),
    }; /* Four destinations, SRC_R false/true, half/full. */
    static const uint16_t inputs[] = { 0xff7f, 0x0080, 0xcdfe, 0x8001 };
    static const uint32_t expected[] = { 127, 0xffffff80, 0xfffffffe, 1 };
    for (unsigned merged = 0; merged < 2; merged++) {
        for (unsigned full = 0; full < 2; full++) {
            for (unsigned increment = 0; increment < 2; increment++) {
                AdrenoIR3State s;
                adreno_ir3_init(&s, NULL, 0, merged);
                for (unsigned i = 0; i < 4; i++) {
                    CHECK(adreno_ir3_reg_write(&s, 10 + i, true, inputs[i]));
                }
                single(&s, repeats[full * 2 + increment]);
                for (unsigned i = 0; i < 4; i++) {
                    CHECK(reg(&s, 20 + i, !full) ==
                          (expected[increment ? i : 0] & (full ? UINT32_MAX : 0xffff)));
                    CHECK(reg(&s, 10 + i, true) == inputs[i]);
                }
            }
        }
        /* Preserve cat1's sequential repeat behavior inside the next-state copy. */
        AdrenoIR3State s;
        adreno_ir3_init(&s, NULL, 0, merged);
        CHECK(adreno_ir3_reg_write(&s, 10, true, 0x0080));
        CHECK(adreno_ir3_reg_write(&s, 11, true, 0x007f));
        single(&s, UINT64_C(0x2019090b0000000a));
        CHECK(reg(&s, 11, true) == 0xff80 && reg(&s, 12, true) == 0xff80);
        adreno_ir3_init(&s, NULL, 0, merged);
        CHECK(adreno_ir3_reg_write(&s, 10, true, 0x0080));
        CHECK(adreno_ir3_reg_write(&s, 11, true, 0x007f));
        single(&s, UINT64_C(0x201949050000000a));
        CHECK(s.r[5] == 0xffffff80);
        CHECK(s.r[6] == (merged ? UINT32_MAX : 127));

        static const struct {
            uint64_t word;
            unsigned full_vec4, half_vec4;
        } limits[] = {
            { UINT64_C(0x20190b160000000a), 3, 6 }, /* late half destination */
            { UINT64_C(0x20194b160000000a), 6, 6 }, /* late full destination */
            { UINT64_C(0x20190b0800000016), 3, 6 }, /* late half source */
            { UINT64_C(0x20194b0800000016), 3, 6 },
            { UINT64_C(0x20190908000000bf), 48, 48 }, /* source becomes shared */
            { UINT64_C(0x201909bf0000000a), 48, 48 }, /* half destination 192 */
            { UINT64_C(0x201949bf0000000a), 48, 48 }, /* full destination 192 */
        };
        for (size_t n = 0; n < sizeof(limits) / sizeof(limits[0]); n++) {
            adreno_ir3_init(&s, NULL, 0, merged);
            CHECK(adreno_ir3_configure_registers(&s, limits[n].full_vec4,
                                                limits[n].half_vec4));
            for (unsigned r = 0; r < ADRENO_IR3_GPRS; r++) {
                s.r[r] = 0x007f0080;
                s.h[r] = 0x0180;
            }
            uint32_t before_r[ADRENO_IR3_GPRS];
            uint16_t before_h[ADRENO_IR3_GPRS];
            memcpy(before_r, s.r, sizeof(before_r));
            memcpy(before_h, s.h, sizeof(before_h));
            CHECK(adreno_ir3_step(&s, limits[n].word, 2) == ADRENO_IR3_BAD_REGISTER);
            CHECK(s.fault_instruction == limits[n].word && !s.pc && !s.executed);
            CHECK(!memcmp(s.r, before_r, sizeof(before_r)));
            CHECK(!memcmp(s.h, before_h, sizeof(before_h)));
            CHECK(adreno_ir3_step(&s, END, 2) == ADRENO_IR3_BAD_REGISTER);
        }
    }

    static const struct {
        uint64_t word;
        AdrenoIR3Status status;
    } denied[] = {
        { UINT64_C(0x2018802000000006), ADRENO_IR3_UNSUPPORTED }, /* U8 -> U16 */
        { UINT64_C(0x2018c02000000006), ADRENO_IR3_UNSUPPORTED }, /* U8 -> U32 */
        { UINT64_C(0x2018002000000006), ADRENO_IR3_UNSUPPORTED }, /* U8 -> F16 */
        { UINT64_C(0x2018402000000006), ADRENO_IR3_UNSUPPORTED }, /* U8 -> F32 */
        { UINT64_C(0x2019802000000006), ADRENO_IR3_UNSUPPORTED }, /* U8 -> U8 */
        { UINT64_C(0x201d002000000006), ADRENO_IR3_UNSUPPORTED }, /* U8_32 -> S16 */
        { UINT64_C(0x2059002000000100), ADRENO_IR3_UNSUPPORTED }, /* immediate 256 */
        { UINT64_C(0x2039002000000006), ADRENO_IR3_UNSUPPORTED }, /* constant */
        { UINT64_C(0x2019002000000806), ADRENO_IR3_UNSUPPORTED }, /* relative source */
        { UINT64_C(0x201b002000000006), ADRENO_IR3_UNSUPPORTED }, /* relative destination */
        { UINT64_C(0x2019002000000106), ADRENO_IR3_BAD_ENCODING },
        { UINT64_C(0x2019042000000006), ADRENO_IR3_UNSUPPORTED }, /* reserved bit 42 */
        { UINT64_C(0x20190020000000c0), ADRENO_IR3_BAD_REGISTER }, /* shared source */
        { UINT64_C(0x20190020000000f4), ADRENO_IR3_BAD_REGISTER }, /* a0 source */
        { UINT64_C(0x20190020000000f8), ADRENO_IR3_BAD_REGISTER }, /* p0 source */
        { UINT64_C(0x201940c000000006), ADRENO_IR3_BAD_REGISTER }, /* shared dest */
        { UINT64_C(0x201900f400000006), ADRENO_IR3_BAD_REGISTER }, /* a0 dest */
        { UINT64_C(0x201900f800000006), ADRENO_IR3_BAD_REGISTER }, /* p0 dest */
    };
    for (unsigned merged = 0; merged < 2; merged++) {
        for (size_t n = 0; n < sizeof(denied) / sizeof(denied[0]); n++) {
            AdrenoIR3State s;
            adreno_ir3_init(&s, constants, 2048, merged);
            CHECK(adreno_ir3_reg_write(&s, 6, true, 0x0180));
            s.address[0] = 6;
            s.predicate[0] = 1;
            const uint32_t shared[ADRENO_IR3_SHARED_DWORDS] = { 0x80 };
            s.shared_registers = shared;
            s.shared_register_dwords = ADRENO_IR3_SHARED_DWORDS;
            uint32_t before_r[ADRENO_IR3_GPRS];
            uint16_t before_h[ADRENO_IR3_GPRS];
            memcpy(before_r, s.r, sizeof(before_r));
            memcpy(before_h, s.h, sizeof(before_h));
            CHECK(adreno_ir3_step(&s, denied[n].word, 2) == denied[n].status);
            CHECK(s.fault_instruction == denied[n].word && !s.pc && !s.executed);
            CHECK(!memcmp(s.r, before_r, sizeof(before_r)));
            CHECK(!memcmp(s.h, before_h, sizeof(before_h)));
            CHECK(s.address[0] == 6 && s.predicate[0] == 1 && shared[0] == 0x80);
        }
    }
    passed++;
}

/* Canonical immediate fields from fixed Mesa XML, not a captured raw word. */
static void signed_byte_cov_canonical_immediates(void)
{
    static const struct {
        uint32_t literal;
        uint32_t expected;
    } values[] = {
        { 0, 0 }, { 1, 1 }, { 0x7f, 127 }, { 0x80, 0xffffff80 },
        { 0xfe, 0xfffffffe }, { 0xff, 0xffffffff },
    };
    static const uint64_t words[] = {
        UINT64_C(0x2059002000000000), UINT64_C(0x2059402000000000),
    };
    for (unsigned merged = 0; merged < 2; merged++) {
        for (unsigned full = 0; full < 2; full++) {
            for (unsigned odd = 0; odd < 2; odd++) {
                for (size_t n = 0; n < sizeof(values) / sizeof(values[0]); n++) {
                    AdrenoIR3State s;
                    adreno_ir3_init(&s, NULL, 0, merged);
                    for (unsigned r = 0; r < ADRENO_IR3_GPRS; r++) {
                        s.r[r] = 0xdeadbeef;
                        s.h[r] = 0xface;
                    }
                    uint32_t expected_r[ADRENO_IR3_GPRS];
                    uint16_t expected_h[ADRENO_IR3_GPRS];
                    memcpy(expected_r, s.r, sizeof(expected_r));
                    memcpy(expected_h, s.h, sizeof(expected_h));
                    unsigned dst = 32 + odd;
                    uint32_t expected = values[n].expected;
                    if (full) {
                        expected_r[dst] = expected;
                    } else if (merged) {
                        unsigned shift = (dst & 1) * 16;
                        expected_r[dst / 2] =
                            (expected_r[dst / 2] & ~(UINT32_C(0xffff) << shift)) |
                            ((expected & 0xffff) << shift);
                    } else {
                        expected_h[dst] = expected;
                    }
                    uint64_t word = words[full] | ((uint64_t)odd << 32) |
                                    values[n].literal;
                    if (!full && !odd && values[n].literal == 0x80) {
                        /* This exact word was the prior unsupported fixture. */
                        CHECK(word == UINT64_C(0x2059002000000080));
                    }
                    single(&s, word);
                    CHECK(reg(&s, dst, !full) == (full ? expected : expected & 0xffff));
                    CHECK(!memcmp(s.r, expected_r, sizeof(expected_r)));
                    CHECK(!memcmp(s.h, expected_h, sizeof(expected_h)));
                    CHECK(!s.local_bytes_written && !s.global_bytes_read &&
                          !s.global_bytes_written);
                }
            }
            for (unsigned invalid = 0; invalid < 2; invalid++) {
                AdrenoIR3State s;
                adreno_ir3_init(&s, NULL, 0, merged);
                CHECK(adreno_ir3_configure_registers(&s, 8, 4));
                unsigned limit = full ? 32 : (merged ? 64 : 16);
                unsigned dst = limit - 1 + invalid;
                uint64_t word = (words[full] & ~(UINT64_C(255) << 32)) |
                                ((uint64_t)dst << 32) | UINT64_C(0xff);
                uint32_t before_r[ADRENO_IR3_GPRS];
                uint16_t before_h[ADRENO_IR3_GPRS];
                memcpy(before_r, s.r, sizeof(before_r));
                memcpy(before_h, s.h, sizeof(before_h));
                if (!invalid) {
                    single(&s, word);
                    CHECK(reg(&s, dst, !full) == (full ? UINT32_MAX : 0xffff));
                } else {
                    CHECK(adreno_ir3_step(&s, word, 2) == ADRENO_IR3_BAD_REGISTER);
                    CHECK(!s.pc && !s.executed && s.fault_instruction == word);
                    CHECK(!memcmp(s.r, before_r, sizeof(before_r)));
                    CHECK(!memcmp(s.h, before_h, sizeof(before_h)));
                }
            }
        }
    }

    /* An immediate has no source-half footprint, even when its value is 255. */
    AdrenoIR3State s;
    adreno_ir3_init(&s, NULL, 0, false);
    CHECK(adreno_ir3_configure_registers(&s, 1, 0));
    CHECK(s.full_reg_count == 4 && s.half_reg_count == 0);
    single(&s, UINT64_C(0x20594000000000ff));
    CHECK(s.r[0] == UINT32_MAX);
    adreno_ir3_init(&s, NULL, 0, false);
    CHECK(adreno_ir3_configure_registers(&s, 1, 0));
    CHECK(adreno_ir3_step(&s, UINT64_C(0x20590000000000ff), 2) ==
          ADRENO_IR3_BAD_REGISTER);
    CHECK(!s.pc && !s.executed && !s.r[0] && !s.h[0]);

    static const struct {
        uint64_t word;
        AdrenoIR3Status status;
    } denied[] = {
        { UINT64_C(0x2059002000000100), ADRENO_IR3_UNSUPPORTED }, /* literal 256 */
        { UINT64_C(0x20590020ffff0080), ADRENO_IR3_UNSUPPORTED }, /* noncanonical high bits */
        { UINT64_C(0x2059012000000080), ADRENO_IR3_UNSUPPORTED }, /* repeat */
        { UINT64_C(0x2059082000000080), ADRENO_IR3_UNSUPPORTED }, /* mova-style SRC_R */
        { UINT64_C(0x205b002000000080), ADRENO_IR3_UNSUPPORTED }, /* relative destination */
        { UINT64_C(0x20d9002000000080), ADRENO_IR3_UNSUPPORTED }, /* round 1 */
        { UINT64_C(0x2159002000000080), ADRENO_IR3_UNSUPPORTED }, /* round 2 */
        { UINT64_C(0x21d9002000000080), ADRENO_IR3_UNSUPPORTED }, /* round 3 */
        { UINT64_C(0x2058802000000080), ADRENO_IR3_UNSUPPORTED }, /* U8 -> U16 */
        { UINT64_C(0x205d002000000080), ADRENO_IR3_UNSUPPORTED }, /* U8_32 -> S16 */
        { UINT64_C(0x205900c000000080), ADRENO_IR3_BAD_REGISTER }, /* shared destination */
        { UINT64_C(0x205940f400000080), ADRENO_IR3_BAD_REGISTER }, /* a0 destination */
        { UINT64_C(0x205900f800000080), ADRENO_IR3_BAD_REGISTER }, /* p0 destination */
    };
    for (unsigned merged = 0; merged < 2; merged++) {
        for (size_t n = 0; n < sizeof(denied) / sizeof(denied[0]); n++) {
            adreno_ir3_init(&s, constants, 2048, merged);
            for (unsigned r = 0; r < ADRENO_IR3_GPRS; r++) {
                s.r[r] = 0x13579bdf;
                s.h[r] = 0xace0;
            }
            s.address[0] = 7;
            s.predicate[0] = 1;
            uint32_t before_r[ADRENO_IR3_GPRS];
            uint16_t before_h[ADRENO_IR3_GPRS];
            memcpy(before_r, s.r, sizeof(before_r));
            memcpy(before_h, s.h, sizeof(before_h));
            CHECK(adreno_ir3_step(&s, denied[n].word, 2) == denied[n].status);
            CHECK(!s.pc && !s.executed && s.fault_instruction == denied[n].word);
            CHECK(!memcmp(s.r, before_r, sizeof(before_r)));
            CHECK(!memcmp(s.h, before_h, sizeof(before_h)));
            CHECK(s.address[0] == 7 && s.predicate[0] == 1);
            CHECK(adreno_ir3_step(&s, END, 2) == denied[n].status);
        }
    }
    passed++;
}

/*
 * Independently encoded from fixed Mesa ir3-cat2/3.xml, not captured machine
 * code. The expected counts and signed indices follow nir_opcodes.py's
 * ifind_msb and ir3_compiler_nir.c's CLZ.S/CMPS.S/SUB.U/SEL.B32 lowering.
 */
static void signed_clz_full32(void)
{
    static const struct {
        uint32_t input, count, msb;
    } values[] = {
        { 0, UINT32_MAX, UINT32_MAX },
        { UINT32_MAX, UINT32_MAX, UINT32_MAX },
        { 1, 31, 0 },
        { 0xfffffffe, 31, 0 },
        { 0x80000000, 1, 30 },
        { 0x7fffffff, 1, 30 },
        { 0xffffff80, 25, 6 },
        { 128, 24, 7 },
    };
    static const uint64_t lowering[] = {
        UINT64_C(0x4690000400000000), /* clz.s r1.x,r0.x */
        UINT64_C(0x42b3000520000004), /* cmps.s.ge r1.y,r1.x,0 */
        UINT64_C(0x425000060004201f), /* sub.u r1.z,31,r1.x */
        UINT64_C(0x6482800700040006), /* sel.b32 r1.w,r1.z,r1.y,r1.x */
        END,
    };
    static const struct {
        uint64_t word;
        unsigned full_vec4;
        AdrenoIR3Status status;
    } denied[] = {
        { UINT64_C(0x4680000400000000), 48, ADRENO_IR3_UNSUPPORTED }, /* half */
        { UINT64_C(0x4690400400000000), 48, ADRENO_IR3_UNSUPPORTED }, /* full -> half */
        { UINT64_C(0x4680400400000000), 48, ADRENO_IR3_UNSUPPORTED }, /* half -> full */
        { UINT64_C(0x4690040400000000), 48, ADRENO_IR3_UNSUPPORTED }, /* SAT */
        { UINT64_C(0x4690000400004000), 48, ADRENO_IR3_UNSUPPORTED }, /* modifier bit 14 */
        { UINT64_C(0x4690000400008000), 48, ADRENO_IR3_UNSUPPORTED }, /* modifier bit 15 */
        { UINT64_C(0x469000040000c000), 48, ADRENO_IR3_UNSUPPORTED }, /* both modifiers */
        { UINT64_C(0x4690000400001000), 48, ADRENO_IR3_UNSUPPORTED }, /* constant */
        { UINT64_C(0x4690000400003000), 48, ADRENO_IR3_UNSUPPORTED }, /* upper constant */
        { UINT64_C(0x4690000400002001), 48, ADRENO_IR3_UNSUPPORTED }, /* immediate */
        { UINT64_C(0x4690000400000800), 48, ADRENO_IR3_UNSUPPORTED }, /* relative GPR */
        { UINT64_C(0x4690000400000c00), 48, ADRENO_IR3_UNSUPPORTED }, /* relative constant */
        { UINT64_C(0x46900004000000c0), 48, ADRENO_IR3_UNSUPPORTED }, /* shared source */
        { UINT64_C(0x46900004000000e0), 48, ADRENO_IR3_UNSUPPORTED }, /* special gap */
        { UINT64_C(0x46900004000000f4), 48, ADRENO_IR3_UNSUPPORTED }, /* address source */
        { UINT64_C(0x46900004000000f8), 48, ADRENO_IR3_UNSUPPORTED }, /* predicate source */
        { UINT64_C(0x469000c000000000), 48, ADRENO_IR3_UNSUPPORTED }, /* shared destination */
        { UINT64_C(0x469000f800000000), 48, ADRENO_IR3_UNSUPPORTED }, /* predicate destination */
        { UINT64_C(0x469001bf00000000), 48, ADRENO_IR3_UNSUPPORTED }, /* repeat enters shared dst */
        { UINT64_C(0x46900904000000bf), 48, ADRENO_IR3_UNSUPPORTED }, /* repeat enters shared src */
        { UINT64_C(0x4690800400000000), 48, ADRENO_IR3_UNSUPPORTED }, /* EI */
        { UINT64_C(0x4690000400000100), 48, ADRENO_IR3_BAD_ENCODING },
        { UINT64_C(0x4690000400000200), 48, ADRENO_IR3_BAD_ENCODING },
        { UINT64_C(0x4690000000000004), 1, ADRENO_IR3_BAD_REGISTER },
        { UINT64_C(0x4690000400000000), 1, ADRENO_IR3_BAD_REGISTER },
        { UINT64_C(0x4690010300000000), 1, ADRENO_IR3_BAD_REGISTER }, /* late dst */
        { UINT64_C(0x4690090000000003), 1, ADRENO_IR3_BAD_REGISTER }, /* late src */
    };
    for (unsigned merged = 0; merged < 2; merged++) {
        for (unsigned i = 0; i < sizeof(values) / sizeof(values[0]); i++) {
            AdrenoIR3State s;
            adreno_ir3_init(&s, NULL, 0, merged);
            CHECK(adreno_ir3_configure_registers(&s, 2, 0));
            s.r[0] = values[i].input;
            s.r[95] = 0xa650cafe;
            s.h[191] = 0xface;
            CHECK(run(&s, lowering, 5, 16) == ADRENO_IR3_END);
            CHECK(s.r[0] == values[i].input && s.r[4] == values[i].count);
            CHECK(s.r[5] == (values[i].count != UINT32_MAX));
            CHECK(s.r[7] == values[i].msb && s.pc == 4 && s.executed == 5);
            CHECK(s.r[95] == 0xa650cafe && s.h[191] == 0xface);
            CHECK(!s.scalar_instruction && !s.global_load_instructions &&
                  !s.global_store_instructions);
        }

        AdrenoIR3State s;
        adreno_ir3_init(&s, NULL, 0, merged);
        s.r[0] = 0xfffffffe;
        /* LAST is a hint; unused SRC2 and COND must not acquire operands. */
        single(&s, UINT64_C(0x46970004ffff0400));
        CHECK(s.r[0] == 0xfffffffe && s.r[4] == 31);

        adreno_ir3_init(&s, NULL, 0, merged);
        for (unsigned i = 0; i < 4; i++) {
            s.r[i] = values[i].input;
        }
        single(&s, UINT64_C(0x46900b0400000000)); /* rpt3, increment source */
        for (unsigned i = 0; i < 4; i++) {
            CHECK(s.r[i] == values[i].input && s.r[4 + i] == values[i].count);
        }

        adreno_ir3_init(&s, NULL, 0, merged);
        s.r[191] = 0xfffffffe;
        single(&s, UINT64_C(0x46900104000000bf)); /* rpt1, fixed last GPR source */
        CHECK(s.r[4] == 31 && s.r[5] == 31 && s.r[191] == 0xfffffffe);

        adreno_ir3_init(&s, NULL, 0, merged);
        s.r[0] = 0xfffffffe;
        single(&s, UINT64_C(0x469000bf00000000)); /* last ordinary destination */
        CHECK(s.r[0] == 0xfffffffe && s.r[191] == 31);

        adreno_ir3_init(&s, NULL, 0, merged);
        s.r[0] = 0xfffffffe;
        s.r[1] = 0x80000000;
        single(&s, UINT64_C(0x4690090100000000)); /* sequential repeat alias */
        CHECK(s.r[0] == 0xfffffffe && s.r[1] == 31 && s.r[2] == 27);

        for (unsigned i = 0; i < sizeof(denied) / sizeof(denied[0]); i++) {
            uint32_t shared[ADRENO_IR3_SHARED_DWORDS];
            memset(shared, 0xa5, sizeof(shared));
            adreno_ir3_init(&s, constants, 2048, merged);
            CHECK(adreno_ir3_configure_registers(&s, denied[i].full_vec4, 0));
            for (unsigned j = 0; j < ADRENO_IR3_GPRS; j++) {
                s.r[j] = 0xa6500000 + j;
                s.h[j] = 0xcafe;
            }
            s.address[0] = 7;
            s.predicate[0] = 1;
            s.shared_registers = shared;
            s.shared_register_dwords = ADRENO_IR3_SHARED_DWORDS;
            adreno_ir3_set_scalar_alu(&s, true);
            AdrenoIR3State before = s;
            CHECK(adreno_ir3_step(&s, denied[i].word, 2) == denied[i].status);
            CHECK(!s.pc && !s.executed && s.fault_instruction == denied[i].word);
            CHECK(!memcmp(s.r, before.r, sizeof(s.r)));
            CHECK(!memcmp(s.h, before.h, sizeof(s.h)));
            CHECK(!memcmp(s.address, before.address, sizeof(s.address)));
            CHECK(!memcmp(s.predicate, before.predicate, sizeof(s.predicate)));
            CHECK(!s.scalar_instruction && s.status != ADRENO_IR3_WAIT_SCALAR);
            for (unsigned j = 0; j < ADRENO_IR3_SHARED_DWORDS; j++) {
                CHECK(shared[j] == 0xa5a5a5a5);
            }
            CHECK(adreno_ir3_step(&s, END, 2) == denied[i].status);
            CHECK(s.fault_instruction == denied[i].word);
        }

        /* Even a directly supplied scalar rendezvous cannot widen this scope. */
        uint32_t shared[ADRENO_IR3_SHARED_DWORDS];
        memset(shared, 0xa5, sizeof(shared));
        adreno_ir3_init(&s, NULL, 0, merged);
        s.shared_registers = shared;
        s.shared_register_dwords = ADRENO_IR3_SHARED_DWORDS;
        adreno_ir3_set_scalar_alu(&s, true);
        s.status = ADRENO_IR3_WAIT_SCALAR;
        s.scalar_instruction = UINT64_C(0x469000c0000000c0);
        AdrenoIR3State before;
        memcpy(&before, &s, sizeof(before));
        CHECK(adreno_ir3_release_scalar(&s, 1, shared, ADRENO_IR3_SHARED_DWORDS) ==
              ADRENO_IR3_UNSUPPORTED);
        CHECK(!memcmp(&s, &before, sizeof(s)));
        for (unsigned j = 0; j < ADRENO_IR3_SHARED_DWORDS; j++) {
            CHECK(shared[j] == 0xa5a5a5a5);
        }
    }
    passed++;
}

/*
 * Fixed-ISA authored alternate cat3 words, not captured Mesa machine code.
 * src1 is the shift/mask, src2 the value, src3 the final AND/OR operand.
 */
static void alternate_cat3_bitwise_full32(void)
{
    static const uint64_t words[] = {
        UINT64_C(0x6400840400022000), /* SHRM r1.x,r0.x,r0.y,r0.z */
        UINT64_C(0x6480840400022000), /* SHLM */
        UINT64_C(0x6500840400022000), /* SHRG */
        UINT64_C(0x6580840400022000), /* SHLG */
        UINT64_C(0x6600840400022000), /* ANDG */
    };
    static const struct {
        uint32_t a, b, c, result[5];
    } values[] = {
        { 4, 0x89abcdef, 0x005500aa,
          { 0x0010008a, 0x001400a0, 0x08dfbcfe, 0x9afddefa, 0x005500ae } },
        { 31, 0x80000001, 0x7ffffffe,
          { 0, 0, 0x7fffffff, 0xfffffffe, 0x7fffffff } },
        { 0, UINT32_MAX, 0,
          { 0, 0, UINT32_MAX, UINT32_MAX, 0 } },
        { 0, 0, UINT32_MAX,
          { 0, 0, UINT32_MAX, UINT32_MAX, UINT32_MAX } },
        { 32, 0x12345678, 0xff00ff00,
          { 0x12005600, 0x12005600, 0xff34ff78, 0xff34ff78, 0xff00ff20 } },
        { 33, 0x80000001, 0x000000ff,
          { 0, 2, 0x400000ff, 0x000000ff, 0x000000ff } },
        { UINT32_MAX, 0x80000001, UINT32_MAX,
          { 1, 0x80000000, UINT32_MAX, UINT32_MAX, UINT32_MAX } },
        { 0xf0f0f004, 0x89abcdef, 0x005500aa,
          { 0x0010008a, 0x001400a0, 0x08dfbcfe, 0x9afddefa, 0x80f5c0ae } },
    };
    static const struct {
        uint64_t word;
        uint32_t second;
    } one_source_repeat[] = {
        { UINT64_C(0x66020d0c00082000), 0x130 }, /* SRC1_R */
        { UINT64_C(0x6602050c0008a000), 0x10c }, /* SRC2_R */
        { UINT64_C(0x6602050c20082000), 0x203 }, /* SRC3_R */
    };
    static const struct {
        uint64_t word;
        unsigned full_vec4;
        AdrenoIR3Status status;
    } denied[] = {
        { UINT64_C(0x6400800400022000), 48, ADRENO_IR3_UNSUPPORTED }, /* half */
        { UINT64_C(0x6400c40400022000), 48, ADRENO_IR3_UNSUPPORTED }, /* DST_CONV */
        { UINT64_C(0x6400840400026000), 48, ADRENO_IR3_UNSUPPORTED }, /* SRC1_NEG */
        { UINT64_C(0x6400840440022000), 48, ADRENO_IR3_UNSUPPORTED }, /* SRC2_NEG */
        { UINT64_C(0x6400840480022000), 48, ADRENO_IR3_UNSUPPORTED }, /* SRC3_NEG */
        { UINT64_C(0x6400840400023000), 48, ADRENO_IR3_UNSUPPORTED }, /* src1 immediate */
        { UINT64_C(0x6400840410022000), 48, ADRENO_IR3_UNSUPPORTED }, /* src3 immediate */
        { UINT64_C(0x6400840400022800), 48, ADRENO_IR3_UNSUPPORTED }, /* src1 relative GPR */
        { UINT64_C(0x6400840408022000), 48, ADRENO_IR3_UNSUPPORTED }, /* src3 relative GPR */
        { UINT64_C(0x6400840400022c00), 48, ADRENO_IR3_UNSUPPORTED }, /* src1 relative constant */
        { UINT64_C(0x640084040c022000), 48, ADRENO_IR3_UNSUPPORTED }, /* src3 relative constant */
        { UINT64_C(0x64008404000220c0), 48, ADRENO_IR3_UNSUPPORTED }, /* src1 shared */
        { UINT64_C(0x6460040400022000), 48, ADRENO_IR3_UNSUPPORTED }, /* src2 shared */
        { UINT64_C(0x6400840400c02000), 48, ADRENO_IR3_UNSUPPORTED }, /* src3 shared */
        { UINT64_C(0x640084c000022000), 48, ADRENO_IR3_UNSUPPORTED }, /* dst shared */
        { UINT64_C(0x64008404000220f8), 48, ADRENO_IR3_UNSUPPORTED }, /* predicate source */
        { UINT64_C(0x647a040400022000), 48, ADRENO_IR3_UNSUPPORTED }, /* address source */
        { UINT64_C(0x6400840400e02000), 48, ADRENO_IR3_UNSUPPORTED }, /* special gap */
        { UINT64_C(0x640084f800022000), 48, ADRENO_IR3_UNSUPPORTED }, /* predicate dst */
        { UINT64_C(0x64008d04000220bf), 48, ADRENO_IR3_UNSUPPORTED }, /* repeated src1 enters shared */
        { UINT64_C(0x645f85040002a000), 48, ADRENO_IR3_UNSUPPORTED }, /* repeated src2 enters shared */
        { UINT64_C(0x6400850420bf2000), 48, ADRENO_IR3_UNSUPPORTED }, /* repeated src3 enters shared */
        { UINT64_C(0x640085bf00022000), 48, ADRENO_IR3_UNSUPPORTED }, /* repeated dst enters shared */
        { UINT64_C(0x6400840400022100), 48, ADRENO_IR3_BAD_ENCODING },
        { UINT64_C(0x6400840400022200), 48, ADRENO_IR3_BAD_ENCODING },
        { UINT64_C(0x6400840401022000), 48, ADRENO_IR3_BAD_ENCODING },
        { UINT64_C(0x6400840402022000), 48, ADRENO_IR3_BAD_ENCODING },
        { UINT64_C(0x6400840000022004), 1, ADRENO_IR3_BAD_REGISTER }, /* src1 allocation */
        { UINT64_C(0x6402040000022000), 1, ADRENO_IR3_BAD_REGISTER }, /* src2 allocation */
        { UINT64_C(0x6400840000042000), 1, ADRENO_IR3_BAD_REGISTER }, /* src3 allocation */
        { UINT64_C(0x6400840400022000), 1, ADRENO_IR3_BAD_REGISTER }, /* dst allocation */
        { UINT64_C(0x64008d0000022003), 1, ADRENO_IR3_BAD_REGISTER }, /* late src1 */
        { UINT64_C(0x640185000002a000), 1, ADRENO_IR3_BAD_REGISTER }, /* late src2 */
        { UINT64_C(0x6400850020032000), 1, ADRENO_IR3_BAD_REGISTER }, /* late src3 */
        { UINT64_C(0x6400850300022000), 1, ADRENO_IR3_BAD_REGISTER }, /* late dst */
        { UINT64_C(0x6380840400022000), 48, ADRENO_IR3_UNSUPPORTED }, /* alt op7 */
        { UINT64_C(0x6680840400022000), 48, ADRENO_IR3_UNSUPPORTED }, /* alt op13 */
        { UINT64_C(0x6400c00400020000), 48, ADRENO_IR3_UNSUPPORTED }, /* normal SEL.B16 DST_CONV */
    };
    for (unsigned merged = 0; merged < 2; merged++) {
        for (unsigned op = 0; op < sizeof(words) / sizeof(words[0]); op++) {
            for (unsigned i = 0; i < sizeof(values) / sizeof(values[0]); i++) {
                AdrenoIR3State s;
                adreno_ir3_init(&s, NULL, 0, merged);
                CHECK(adreno_ir3_configure_registers(&s, 2, 0));
                s.r[0] = values[i].a;
                s.r[1] = values[i].b;
                s.r[2] = values[i].c;
                s.r[7] = 0xa650cafe;
                s.h[191] = 0xface;
                single(&s, words[op]);
                CHECK(s.r[0] == values[i].a && s.r[1] == values[i].b);
                CHECK(s.r[2] == values[i].c && s.r[4] == values[i].result[op]);
                if (merged) {
                    CHECK(reg(&s, 8, true) == (values[i].result[op] & 0xffff));
                    CHECK(reg(&s, 9, true) == values[i].result[op] >> 16);
                }
                CHECK(s.r[7] == 0xa650cafe && s.h[191] == 0xface);
                CHECK(!s.scalar_instruction && !s.global_load_instructions &&
                      !s.global_store_instructions);
            }
        }

        AdrenoIR3State s;
        adreno_ir3_init(&s, NULL, 0, merged);
        s.r[0] = 4;
        s.r[1] = 0x89abcdef;
        s.r[2] = 0x005500aa;
        single(&s, UINT64_C(0x6400840404022400)); /* LAST on both encoded sources */
        CHECK(s.r[4] == 0x0010008a);

        adreno_ir3_init(&s, NULL, 0, merged);
        const uint32_t a[] = { 0x0f0f0f0f, 0xffff0000, 0xffff, UINT32_MAX };
        const uint32_t b[] = { 0x12345678, 0x89abcdef, 0x89abcdef, 0 };
        const uint32_t c[] = { 0xf0000000, 0x1234, 0xabcd0000, 0x55aa55aa };
        const uint32_t result[] = { 0xf2040608, 0x89ab1234, 0xabcdcdef, 0x55aa55aa };
        for (unsigned i = 0; i < 4; i++) {
            s.r[i] = a[i];
            s.r[4 + i] = b[i];
            s.r[8 + i] = c[i];
        }
        single(&s, UINT64_C(0x66020f0c2008a000)); /* rpt3, all three sources increment */
        for (unsigned i = 0; i < 4; i++) {
            CHECK(s.r[i] == a[i] && s.r[4 + i] == b[i] && s.r[8 + i] == c[i]);
            CHECK(s.r[12 + i] == result[i]);
        }

        for (unsigned i = 0; i < sizeof(one_source_repeat) / sizeof(one_source_repeat[0]); i++) {
            adreno_ir3_init(&s, NULL, 0, merged);
            s.r[0] = 0xf;
            s.r[1] = 0xf0;
            s.r[4] = 0x33;
            s.r[5] = 0xcc;
            s.r[8] = 0x100;
            s.r[9] = 0x200;
            single(&s, one_source_repeat[i].word);
            CHECK(s.r[12] == 0x103 && s.r[13] == one_source_repeat[i].second);
        }

        adreno_ir3_init(&s, NULL, 0, merged);
        s.r[191] = 0x89abcdef;
        single(&s, UINT64_C(0x665f850400bf20bf)); /* rpt1, fixed last ordinary sources */
        CHECK(s.r[4] == 0x89abcdef && s.r[5] == 0x89abcdef);
        CHECK(s.r[191] == 0x89abcdef);

        adreno_ir3_init(&s, NULL, 0, merged);
        s.r[0] = 4;
        s.r[1] = 0x89abcdef;
        s.r[2] = 0x005500aa;
        single(&s, UINT64_C(0x660084bf00022000)); /* last ordinary destination */
        CHECK(s.r[191] == 0x005500ae);

        adreno_ir3_init(&s, NULL, 0, merged);
        s.r[0] = 0x80000000;
        s.r[1] = 1;
        s.r[8] = 1;
        s.r[9] = UINT32_MAX;
        single(&s, UINT64_C(0x640005010009a008)); /* read next-state src2 on the second repeat */
        CHECK(s.r[0] == 0x80000000 && s.r[1] == 0x40000000 && s.r[2] == 0x20000000);

        adreno_ir3_init(&s, NULL, 0, merged);
        s.r[0] = 0xaaaa1111;
        s.r[1] = 1;
        s.r[2] = 0xbbbb2222;
        single(&s, UINT64_C(0x6480800400020000)); /* normal op9 remains SEL_B32 */
        CHECK(s.r[4] == 0xaaaa1111);

        for (unsigned i = 0; i < sizeof(denied) / sizeof(denied[0]); i++) {
            uint32_t shared[ADRENO_IR3_SHARED_DWORDS];
            memset(shared, 0xa5, sizeof(shared));
            adreno_ir3_init(&s, constants, 2048, merged);
            CHECK(adreno_ir3_configure_registers(&s, denied[i].full_vec4, 0));
            for (unsigned j = 0; j < ADRENO_IR3_GPRS; j++) {
                s.r[j] = 0xa6500000 + j;
                s.h[j] = 0xcafe;
            }
            s.address[0] = 7;
            s.predicate[0] = 1;
            s.shared_registers = shared;
            s.shared_register_dwords = ADRENO_IR3_SHARED_DWORDS;
            adreno_ir3_set_scalar_alu(&s, true);
            AdrenoIR3State before = s;
            CHECK(adreno_ir3_step(&s, denied[i].word, 2) == denied[i].status);
            CHECK(!s.pc && !s.executed && s.fault_instruction == denied[i].word);
            CHECK(!memcmp(s.r, before.r, sizeof(s.r)));
            CHECK(!memcmp(s.h, before.h, sizeof(s.h)));
            CHECK(!memcmp(s.address, before.address, sizeof(s.address)));
            CHECK(!memcmp(s.predicate, before.predicate, sizeof(s.predicate)));
            CHECK(!s.scalar_instruction && s.status != ADRENO_IR3_WAIT_SCALAR);
            for (unsigned j = 0; j < ADRENO_IR3_SHARED_DWORDS; j++) {
                CHECK(shared[j] == 0xa5a5a5a5);
            }
            CHECK(adreno_ir3_step(&s, END, 2) == denied[i].status);
            CHECK(s.fault_instruction == denied[i].word);
        }
    }
    passed++;
}

/*
 * Independent fixed-ISA words for Mesa's 32-bit imul lowering. The two
 * intermediates are fixed data; the final oracle is a direct uint32 product.
 */
static void full32_integer_multiply_lowering(void)
{
    static const uint64_t lowering[] = {
        UINT64_C(0x4650001000090008), /* MULL.U full16,full8,full9 */
        UINT64_C(0x6184801100100008), /* MADSH.M16 full17,full8,full9,full16 */
        UINT64_C(0x6184001200110009), /* MADSH.M16 full18,full9,full8,full17 */
        END,
    };
    static const struct {
        uint32_t a, b, low, mixed, product;
    } values[] = {
        { 0x00010001, 0x00010001, 0x00000001, 0x00010001, 0x00020001 },
        { 0xffffffff, 0xffffffff, 0xfffe0001, 0xffff0001, 0x00000001 },
        { 0x12345678, 0x9abcdef0, 0x4b4d2080, 0xfb6d2080, 0x242d2080 },
        { 0x0000ffff, 0x0000ffff, 0xfffe0001, 0xfffe0001, 0xfffe0001 },
        { 0x00010000, 0x00000001, 0x00000000, 0x00000000, 0x00010000 },
        { 0x00000001, 0x00010000, 0x00000000, 0x00010000, 0x00010000 },
        { 0x80000000, 0x00000002, 0x00000000, 0x00000000, 0x00000000 },
        { 0x00010000, 0x00010000, 0x00000000, 0x00000000, 0x00000000 },
        { 0x00000000, 0xffffffff, 0x00000000, 0x00000000, 0x00000000 },
        { 0x8000ffff, 0xffff0001, 0x0000ffff, 0x0001ffff, 0x8001ffff },
    };
    static const uint64_t aliases[] = {
        UINT64_C(0x6180800000020000), /* destination aliases src1 */
        UINT64_C(0x6180800100020000), /* destination aliases src2 */
        UINT64_C(0x6180800200020000), /* destination aliases src3 */
    };
    static const struct {
        uint64_t word;
        uint32_t second;
    } one_source_repeat[] = {
        { UINT64_C(0x6182090c00080000), 0x00020007 }, /* SRC1_R */
        { UINT64_C(0x6182010c00088000), 0x00030007 }, /* SRC2_R */
        { UINT64_C(0x6182010c20080000), 0x00010009 }, /* SRC3_R */
    };
    static const struct {
        uint64_t word;
        unsigned full_vec4;
        AdrenoIR3Status status;
    } denied[] = {
        { UINT64_C(0x6180840400020000), 48, ADRENO_IR3_UNSUPPORTED }, /* SAT */
        { UINT64_C(0x6180c00400020000), 48, ADRENO_IR3_UNSUPPORTED }, /* DST_CONV */
        { UINT64_C(0x6180800400024000), 48, ADRENO_IR3_UNSUPPORTED }, /* src1 modifier */
        { UINT64_C(0x6180800440020000), 48, ADRENO_IR3_UNSUPPORTED }, /* src2 modifier */
        { UINT64_C(0x6180800480020000), 48, ADRENO_IR3_UNSUPPORTED }, /* src3 modifier */
        { UINT64_C(0x6180800400021000), 48, ADRENO_IR3_UNSUPPORTED }, /* src1 constant */
        { UINT64_C(0x6180800410020000), 48, ADRENO_IR3_UNSUPPORTED }, /* src3 constant */
        { UINT64_C(0x6180800400020800), 48, ADRENO_IR3_UNSUPPORTED }, /* src1 relative */
        { UINT64_C(0x6180800408020000), 48, ADRENO_IR3_UNSUPPORTED }, /* src3 relative */
        { UINT64_C(0x6180800400020100), 48, ADRENO_IR3_BAD_ENCODING }, /* src1 reserved bit8 */
        { UINT64_C(0x6180800400020200), 48, ADRENO_IR3_BAD_ENCODING }, /* src1 reserved bit9 */
        { UINT64_C(0x6180800401020000), 48, ADRENO_IR3_BAD_ENCODING }, /* src3 reserved bit8 */
        { UINT64_C(0x6180800402020000), 48, ADRENO_IR3_BAD_ENCODING }, /* src3 reserved bit9 */
        { UINT64_C(0x61808004000200c0), 48, ADRENO_IR3_UNSUPPORTED }, /* src1 shared */
        { UINT64_C(0x61e0000400020000), 48, ADRENO_IR3_UNSUPPORTED }, /* src2 shared */
        { UINT64_C(0x6180800400c00000), 48, ADRENO_IR3_UNSUPPORTED }, /* src3 shared */
        { UINT64_C(0x618080c000020000), 48, ADRENO_IR3_UNSUPPORTED }, /* shared destination */
        { UINT64_C(0x61808004000200f4), 48, ADRENO_IR3_UNSUPPORTED }, /* address source */
        { UINT64_C(0x61fc000400020000), 48, ADRENO_IR3_UNSUPPORTED }, /* predicate source */
        { UINT64_C(0x618080f800020000), 48, ADRENO_IR3_UNSUPPORTED }, /* predicate destination */
        { UINT64_C(0x61808904000200bf), 48, ADRENO_IR3_UNSUPPORTED }, /* repeat src1 enters shared */
        { UINT64_C(0x61df810400028000), 48, ADRENO_IR3_UNSUPPORTED }, /* repeat src2 enters shared */
        { UINT64_C(0x6180810420bf0000), 48, ADRENO_IR3_UNSUPPORTED }, /* repeat src3 enters shared */
        { UINT64_C(0x618081bf00020000), 48, ADRENO_IR3_UNSUPPORTED }, /* repeat destination enters shared */
        { UINT64_C(0x6180800000020004), 1, ADRENO_IR3_BAD_REGISTER }, /* src1 allocation */
        { UINT64_C(0x6182000000020000), 1, ADRENO_IR3_BAD_REGISTER }, /* src2 allocation */
        { UINT64_C(0x6180800000040000), 1, ADRENO_IR3_BAD_REGISTER }, /* src3 allocation */
        { UINT64_C(0x6180800400020000), 1, ADRENO_IR3_BAD_REGISTER }, /* destination allocation */
        { UINT64_C(0x6180890000020003), 1, ADRENO_IR3_BAD_REGISTER }, /* late src1 allocation */
        { UINT64_C(0x6181810000028000), 1, ADRENO_IR3_BAD_REGISTER }, /* late src2 allocation */
        { UINT64_C(0x6180810020030000), 1, ADRENO_IR3_BAD_REGISTER }, /* late src3 allocation */
        { UINT64_C(0x6180810300020000), 1, ADRENO_IR3_BAD_REGISTER }, /* late destination allocation */
        { UINT64_C(0x6180800400022000), 48, ADRENO_IR3_UNSUPPORTED }, /* alternate opcode3 remains unsupported */
        { UINT64_C(0x6000800400020000), 48, ADRENO_IR3_UNSUPPORTED }, /* normal MAD_U16 remains unsupported */
    };
    for (unsigned merged = 0; merged < 2; merged++) {
        for (unsigned i = 0; i < sizeof(values) / sizeof(values[0]); i++) {
            AdrenoIR3State s;
            adreno_ir3_init(&s, NULL, 0, merged);
            CHECK(adreno_ir3_configure_registers(&s, 8, 0));
            s.r[8] = values[i].a;
            s.r[9] = values[i].b;
            s.r[31] = 0xa650cafe;
            s.h[191] = 0xface;
            CHECK(run(&s, lowering, 4, 16) == ADRENO_IR3_END);
            CHECK(s.pc == 3 && s.executed == 4);
            CHECK(s.r[8] == values[i].a && s.r[9] == values[i].b);
            CHECK(s.r[16] == values[i].low && s.r[17] == values[i].mixed);
            CHECK(s.r[18] == values[i].product &&
                  s.r[18] == (uint32_t)((uint64_t)values[i].a * values[i].b));
            if (merged) {
                CHECK(reg(&s, 36, true) == (values[i].product & 0xffff));
                CHECK(reg(&s, 37, true) == values[i].product >> 16);
            }
            CHECK(s.r[31] == 0xa650cafe && s.h[191] == 0xface);
            CHECK(!s.global_load_instructions && !s.global_store_instructions &&
                  !s.scalar_instruction);
        }

        for (unsigned i = 0; i < sizeof(aliases) / sizeof(aliases[0]); i++) {
            AdrenoIR3State s;
            adreno_ir3_init(&s, NULL, 0, merged);
            const uint32_t initial[] = { 0xdead0002, 0x000300ff, 0xffff0007 };
            for (unsigned j = 0; j < 3; j++) {
                s.r[j] = initial[j];
            }
            single(&s, aliases[i]);
            for (unsigned j = 0; j < 3; j++) {
                CHECK(s.r[j] == (j == i ? 0x00050007 : initial[j]));
            }
        }

        AdrenoIR3State s;
        adreno_ir3_init(&s, NULL, 0, merged);
        s.r[0] = 0xdead0002;
        s.r[1] = 0x000300ff;
        s.r[2] = 0xffff0007;
        single(&s, UINT64_C(0x6180800404020400)); /* LAST is not an index bit */
        CHECK(s.r[4] == 0x00050007);

        adreno_ir3_init(&s, NULL, 0, merged);
        s.r[191] = 0x00010001;
        single(&s, UINT64_C(0x61df80bf00bf00bf)); /* exact last GPR, all operands alias */
        CHECK(s.r[191] == 0x00020001);

        adreno_ir3_init(&s, NULL, 0, merged);
        CHECK(adreno_ir3_configure_registers(&s, 4, 0));
        const uint32_t a[] = { 1, 2, 0xffff, 0x12345678 };
        const uint32_t b[] = { 0x10000, 0x30000, 0x12340000, 0x9abcdef0 };
        const uint32_t c[] = { 7, 9, UINT32_MAX, 0x4b4d2080 };
        const uint32_t wanted[] = { 0x00010007, 0x00060009, 0xedcbffff, 0xfb6d2080 };
        for (unsigned i = 0; i < 4; i++) {
            s.r[i] = a[i];
            s.r[4 + i] = b[i];
            s.r[8 + i] = c[i];
        }
        single(&s, UINT64_C(0x61820b0c20088000)); /* rpt3, all sources increment */
        for (unsigned i = 0; i < 4; i++) {
            CHECK(s.r[i] == a[i] && s.r[4 + i] == b[i] && s.r[8 + i] == c[i]);
            CHECK(s.r[12 + i] == wanted[i]); /* includes last allocated full15 */
        }

        for (unsigned i = 0; i < sizeof(one_source_repeat) / sizeof(one_source_repeat[0]); i++) {
            adreno_ir3_init(&s, NULL, 0, merged);
            s.r[0] = 1;
            s.r[1] = 2;
            s.r[4] = 0x10000;
            s.r[5] = 0x30000;
            s.r[8] = 7;
            s.r[9] = 9;
            single(&s, one_source_repeat[i].word);
            CHECK(s.r[12] == 0x00010007 && s.r[13] == one_source_repeat[i].second);
        }

        adreno_ir3_init(&s, NULL, 0, merged);
        s.r[0] = 1;
        s.r[1] = 0xdeadbeef;
        s.r[8] = 1;
        s.r[9] = 0x10000;
        single(&s, UINT64_C(0x6184810120000008)); /* repeat reads prior next-state result */
        CHECK(s.r[0] == 1 && s.r[1] == 0x00010001 && s.r[2] == 0x00020001);

        for (unsigned i = 0; i < sizeof(denied) / sizeof(denied[0]); i++) {
            uint32_t shared[ADRENO_IR3_SHARED_DWORDS];
            memset(shared, 0xa5, sizeof(shared));
            adreno_ir3_init(&s, constants, 2048, merged);
            CHECK(adreno_ir3_configure_registers(&s, denied[i].full_vec4, 0));
            for (unsigned j = 0; j < ADRENO_IR3_GPRS; j++) {
                s.r[j] = 0xa6500000 + j;
                s.h[j] = 0xcafe;
            }
            s.address[0] = 7;
            s.predicate[0] = 1;
            s.shared_registers = shared;
            s.shared_register_dwords = ADRENO_IR3_SHARED_DWORDS;
            adreno_ir3_set_scalar_alu(&s, true);
            CHECK(adreno_ir3_step(&s, UINT64_C(0x204cc00012345678), 3) ==
                  ADRENO_IR3_RUNNING); /* earlier instruction must survive */
            AdrenoIR3State before = s;
            CHECK(adreno_ir3_step(&s, denied[i].word, 3) == denied[i].status);
            CHECK(s.pc == 1 && s.executed == 1 && s.r[0] == 0x12345678);
            CHECK(s.fault_instruction == denied[i].word);
            CHECK(!memcmp(s.r, before.r, sizeof(s.r)));
            CHECK(!memcmp(s.h, before.h, sizeof(s.h)));
            CHECK(!memcmp(s.address, before.address, sizeof(s.address)));
            CHECK(!memcmp(s.predicate, before.predicate, sizeof(s.predicate)));
            CHECK(!s.scalar_instruction && s.status != ADRENO_IR3_WAIT_SCALAR);
            CHECK(!s.global_load_instructions && !s.global_store_instructions);
            for (unsigned j = 0; j < ADRENO_IR3_SHARED_DWORDS; j++) {
                CHECK(shared[j] == 0xa5a5a5a5);
            }
            CHECK(adreno_ir3_step(&s, END, 3) == denied[i].status);
            CHECK(s.pc == 1 && s.executed == 1 && s.fault_instruction == denied[i].word);
        }
    }
    passed++;
}

/*
 * Fixed-ISA authored SEL.B16 words, not compiler-captured machine code.
 * Normal opcode 8 uses three half sources and a half destination at CONV=0.
 */
static void half_bit_select_and_repeats(void)
{
    static const uint16_t conditions[] = { 0, 1, 2, 0x8000, 0xffff };
    static const uint64_t aliases[] = {
        UINT64_C(0x6400800000020000),
        UINT64_C(0x6400800100020000),
        UINT64_C(0x6400800200020000),
    };
    static const uint64_t all_source_repeat[] = {
        UINT64_C(0x6402080c20088000), /* rpt0 */
        UINT64_C(0x6402090c20088000), /* rpt1 */
        UINT64_C(0x64020a0c20088000), /* rpt2 */
        UINT64_C(0x64020b0c20088000), /* rpt3 */
    };
    static const struct {
        uint64_t word;
        uint16_t condition, first, second;
    } one_source_repeat[] = {
        { UINT64_C(0x6402010c00080000), 1, 0x8001, 0x8001 }, /* no source increments */
        { UINT64_C(0x6402090c00080000), 1, 0x8001, 0x8002 }, /* SRC1_R */
        { UINT64_C(0x6402010c00088000), 1, 0x8001, 0x4001 }, /* SRC2_R */
        { UINT64_C(0x6402010c20080000), 0, 0x4001, 0x4002 }, /* SRC3_R */
    };
    static const struct {
        uint64_t word;
        unsigned halves;
        uint16_t condition;
        AdrenoIR3Status status;
    } denied[] = {
        { UINT64_C(0x6400840400020000), 192, 1, ADRENO_IR3_UNSUPPORTED }, /* SAT */
        { UINT64_C(0x6400c00400020000), 192, 1, ADRENO_IR3_UNSUPPORTED }, /* DST_CONV */
        { UINT64_C(0x6400800400024000), 192, 1, ADRENO_IR3_UNSUPPORTED }, /* SRC1_NEG */
        { UINT64_C(0x6400800440020000), 192, 1, ADRENO_IR3_UNSUPPORTED }, /* SRC2_NEG */
        { UINT64_C(0x6400800480020000), 192, 1, ADRENO_IR3_UNSUPPORTED }, /* SRC3_NEG */
        { UINT64_C(0x6400800400021000), 192, 1, ADRENO_IR3_UNSUPPORTED }, /* src1 constant */
        { UINT64_C(0x6400800410020000), 192, 1, ADRENO_IR3_UNSUPPORTED }, /* src3 constant */
        { UINT64_C(0x6400800400020800), 192, 1, ADRENO_IR3_UNSUPPORTED }, /* src1 relative GPR */
        { UINT64_C(0x6400800408020000), 192, 1, ADRENO_IR3_UNSUPPORTED }, /* src3 relative GPR */
        { UINT64_C(0x6400800400020c00), 192, 1, ADRENO_IR3_UNSUPPORTED }, /* src1 relative constant */
        { UINT64_C(0x640080040c020000), 192, 1, ADRENO_IR3_UNSUPPORTED }, /* src3 relative constant */
        { UINT64_C(0x6400800400021800), 192, 1, ADRENO_IR3_UNSUPPORTED }, /* src1 nonordinary mode 3 */
        { UINT64_C(0x6400800418020000), 192, 1, ADRENO_IR3_UNSUPPORTED }, /* src3 nonordinary mode 3 */
        { UINT64_C(0x64008004000200c0), 192, 1, ADRENO_IR3_UNSUPPORTED }, /* src1 shared */
        { UINT64_C(0x6460000400020000), 192, 1, ADRENO_IR3_UNSUPPORTED }, /* src2 shared */
        { UINT64_C(0x6400800400c00000), 192, 1, ADRENO_IR3_UNSUPPORTED }, /* src3 shared */
        { UINT64_C(0x640080c000020000), 192, 1, ADRENO_IR3_UNSUPPORTED }, /* dst shared */
        { UINT64_C(0x64008004000200f8), 192, 1, ADRENO_IR3_UNSUPPORTED }, /* predicate source */
        { UINT64_C(0x647a000400020000), 192, 1, ADRENO_IR3_UNSUPPORTED }, /* address source */
        { UINT64_C(0x6400800400e00000), 192, 1, ADRENO_IR3_UNSUPPORTED }, /* special gap */
        { UINT64_C(0x640080f800020000), 192, 1, ADRENO_IR3_UNSUPPORTED }, /* predicate destination */
        { UINT64_C(0x64008904000200bf), 192, 1, ADRENO_IR3_UNSUPPORTED }, /* src1 repeat enters shared */
        { UINT64_C(0x645f810400028000), 192, 1, ADRENO_IR3_UNSUPPORTED }, /* src2 repeat enters shared */
        { UINT64_C(0x6400810420bf0000), 192, 1, ADRENO_IR3_UNSUPPORTED }, /* src3 repeat enters shared */
        { UINT64_C(0x640081bf00020000), 192, 1, ADRENO_IR3_UNSUPPORTED }, /* dst repeat enters shared */
        { UINT64_C(0x6400800400020100), 192, 1, ADRENO_IR3_BAD_ENCODING }, /* src1 reserved8 */
        { UINT64_C(0x6400800400020200), 192, 1, ADRENO_IR3_BAD_ENCODING }, /* src1 reserved9 */
        { UINT64_C(0x6400800401020000), 192, 1, ADRENO_IR3_BAD_ENCODING }, /* src3 reserved8 */
        { UINT64_C(0x6400800402020000), 192, 1, ADRENO_IR3_BAD_ENCODING }, /* src3 reserved9 */
        { UINT64_C(0x6400800400020008), 8, 0, ADRENO_IR3_BAD_REGISTER }, /* unselected src1 allocation */
        { UINT64_C(0x6404000400020000), 8, 1, ADRENO_IR3_BAD_REGISTER }, /* src2 allocation */
        { UINT64_C(0x6400800400080000), 8, 1, ADRENO_IR3_BAD_REGISTER }, /* unselected src3 allocation */
        { UINT64_C(0x6400800800020000), 8, 1, ADRENO_IR3_BAD_REGISTER }, /* destination allocation */
        { UINT64_C(0x6400890400020007), 8, 1, ADRENO_IR3_BAD_REGISTER }, /* late src1 allocation */
        { UINT64_C(0x6403810400028000), 8, 1, ADRENO_IR3_BAD_REGISTER }, /* late src2 allocation */
        { UINT64_C(0x6400810420070000), 8, 0, ADRENO_IR3_BAD_REGISTER }, /* late src3 allocation */
        { UINT64_C(0x6400810700020000), 8, 1, ADRENO_IR3_BAD_REGISTER }, /* late destination allocation */
    };
    for (unsigned merged = 0; merged < 2; merged++) {
        for (unsigned i = 0; i < sizeof(conditions) / sizeof(conditions[0]); i++) {
            AdrenoIR3State s;
            adreno_ir3_init(&s, NULL, 0, merged);
            CHECK(adreno_ir3_configure_registers(&s, 2, 4));
            CHECK(s.half_reg_count == 16);
            CHECK(adreno_ir3_reg_write(&s, 0, true, 0x8001));
            CHECK(adreno_ir3_reg_write(&s, 1, true, conditions[i]));
            CHECK(adreno_ir3_reg_write(&s, 2, true, 0xabcd));
            CHECK(adreno_ir3_reg_write(&s, 3, true, 0xc0de));
            CHECK(adreno_ir3_reg_write(&s, 4, true, 0xdead));
            CHECK(adreno_ir3_reg_write(&s, 5, true, 0xcafe));
            s.r[7] = 0xa650beef;
            s.h[191] = 0xface;
            AdrenoIR3State before = s;
            /* This exact formerly negative word is canonical normal SEL.B16. */
            single(&s, UINT64_C(0x6400800400020000));
            CHECK(reg(&s, 4, true) == (conditions[i] ? 0x8001 : 0xabcd));
            CHECK(reg(&s, 0, true) == 0x8001 && reg(&s, 1, true) == conditions[i]);
            CHECK(reg(&s, 2, true) == 0xabcd && reg(&s, 3, true) == 0xc0de);
            CHECK(reg(&s, 5, true) == 0xcafe && s.r[7] == 0xa650beef);
            CHECK(s.h[191] == 0xface && !s.scalar_instruction);
            CHECK(merged ? !memcmp(s.h, before.h, sizeof(s.h)) :
                           !memcmp(s.r, before.r, sizeof(s.r)));
        }

        for (unsigned i = 0; i < sizeof(aliases) / sizeof(aliases[0]); i++) {
            for (unsigned taken = 0; taken < 2; taken++) {
                AdrenoIR3State s;
                adreno_ir3_init(&s, NULL, 0, merged);
                CHECK(adreno_ir3_configure_registers(&s, 2, 4));
                const uint16_t initial[] = { 0x8001, taken ? 0x8000 : 0, 0xffff };
                for (unsigned j = 0; j < 3; j++) {
                    CHECK(adreno_ir3_reg_write(&s, j, true, initial[j]));
                }
                CHECK(adreno_ir3_reg_write(&s, 3, true, 0xc0de));
                single(&s, aliases[i]);
                for (unsigned j = 0; j < 3; j++) {
                    CHECK(reg(&s, j, true) == (j == i ? (taken ? 0x8001 : 0xffff) :
                                                                       initial[j]));
                }
                CHECK(reg(&s, 3, true) == 0xc0de);
            }
        }

        AdrenoIR3State s;
        adreno_ir3_init(&s, NULL, 0, merged);
        CHECK(adreno_ir3_reg_write(&s, 0, true, 0x8001));
        CHECK(adreno_ir3_reg_write(&s, 1, true, 2));
        CHECK(adreno_ir3_reg_write(&s, 2, true, 0xffff));
        single(&s, UINT64_C(0x6400800404020400)); /* LAST on both encoded arms */
        CHECK(reg(&s, 4, true) == 0x8001);

        adreno_ir3_init(&s, NULL, 0, merged);
        CHECK(adreno_ir3_configure_registers(&s, 24, 48));
        CHECK(s.half_reg_count == 192);
        CHECK(adreno_ir3_reg_write(&s, 190, true, 0xc0de));
        CHECK(adreno_ir3_reg_write(&s, 191, true, 0xffff));
        single(&s, UINT64_C(0x645f80bf00bf00bf)); /* Last ordinary half, all alias */
        CHECK(reg(&s, 190, true) == 0xc0de && reg(&s, 191, true) == 0xffff);

        const uint16_t a[] = { 0x8001, 0x2345, 0xabcd, 0xffff };
        const uint16_t b[] = { 0, 2, 0x8000, 0 };
        const uint16_t c[] = { 0x100, 0x200, 0x300, 0x400 };
        const uint16_t wanted[] = { 0x100, 0x2345, 0xabcd, 0x400 };
        for (unsigned n = 0; n < sizeof(all_source_repeat) / sizeof(all_source_repeat[0]); n++) {
            adreno_ir3_init(&s, NULL, 0, merged);
            CHECK(adreno_ir3_configure_registers(&s, 2, 4));
            for (unsigned i = 0; i < 4; i++) {
                CHECK(adreno_ir3_reg_write(&s, i, true, a[i]));
                CHECK(adreno_ir3_reg_write(&s, 4 + i, true, b[i]));
                CHECK(adreno_ir3_reg_write(&s, 8 + i, true, c[i]));
                CHECK(adreno_ir3_reg_write(&s, 12 + i, true, 0xa5a5));
            }
            single(&s, all_source_repeat[n]);
            for (unsigned i = 0; i < 4; i++) {
                CHECK(reg(&s, i, true) == a[i] && reg(&s, 4 + i, true) == b[i]);
                CHECK(reg(&s, 8 + i, true) == c[i]);
                CHECK(reg(&s, 12 + i, true) == (i <= n ? wanted[i] : 0xa5a5));
            }
        }

        for (unsigned i = 0; i < sizeof(one_source_repeat) / sizeof(one_source_repeat[0]); i++) {
            adreno_ir3_init(&s, NULL, 0, merged);
            CHECK(adreno_ir3_configure_registers(&s, 2, 4));
            CHECK(adreno_ir3_reg_write(&s, 0, true, 0x8001));
            CHECK(adreno_ir3_reg_write(&s, 1, true, 0x8002));
            CHECK(adreno_ir3_reg_write(&s, 4, true, one_source_repeat[i].condition));
            CHECK(adreno_ir3_reg_write(&s, 5, true, 0));
            CHECK(adreno_ir3_reg_write(&s, 8, true, 0x4001));
            CHECK(adreno_ir3_reg_write(&s, 9, true, 0x4002));
            single(&s, one_source_repeat[i].word);
            CHECK(reg(&s, 12, true) == one_source_repeat[i].first);
            CHECK(reg(&s, 13, true) == one_source_repeat[i].second);
        }

        adreno_ir3_init(&s, NULL, 0, merged);
        CHECK(adreno_ir3_reg_write(&s, 0, true, 0));
        CHECK(adreno_ir3_reg_write(&s, 1, true, 1));
        CHECK(adreno_ir3_reg_write(&s, 3, true, 0xc0de));
        CHECK(adreno_ir3_reg_write(&s, 4, true, 0xbeef));
        single(&s, UINT64_C(0x6400810100040000));
        CHECK(reg(&s, 0, true) == 0 && reg(&s, 1, true) == 0);
        CHECK(reg(&s, 2, true) == 0xbeef && reg(&s, 3, true) == 0xc0de);
        CHECK(reg(&s, 4, true) == 0xbeef);

        for (unsigned i = 0; i < sizeof(denied) / sizeof(denied[0]); i++) {
            uint32_t shared[ADRENO_IR3_SHARED_DWORDS];
            memset(shared, 0xa5, sizeof(shared));
            adreno_ir3_init(&s, constants, 2048, merged);
            CHECK(adreno_ir3_configure_registers(&s, denied[i].halves / 8,
                                                denied[i].halves / 4));
            CHECK(s.half_reg_count == denied[i].halves);
            for (unsigned j = 0; j < ADRENO_IR3_GPRS; j++) {
                s.r[j] = 0xa6500000 + j;
                s.h[j] = 0xcafe;
            }
            for (unsigned j = 0; j < denied[i].halves; j++) {
                CHECK(adreno_ir3_reg_write(&s, j, true, 0x8000 + j));
            }
            CHECK(adreno_ir3_reg_write(&s, 1, true, denied[i].condition));
            s.address[0] = 7;
            s.predicate[0] = 1;
            s.shared_registers = shared;
            s.shared_register_dwords = ADRENO_IR3_SHARED_DWORDS;
            adreno_ir3_set_scalar_alu(&s, true);
            CHECK(adreno_ir3_step(&s, UINT64_C(0x2051000600001234), 3) ==
                  ADRENO_IR3_RUNNING); /* Earlier half move must survive. */
            AdrenoIR3State before = s;
            CHECK(adreno_ir3_step(&s, denied[i].word, 3) == denied[i].status);
            CHECK(s.pc == 1 && s.executed == 1 && reg(&s, 6, true) == 0x1234);
            CHECK(s.fault_instruction == denied[i].word);
            CHECK(!memcmp(s.r, before.r, sizeof(s.r)));
            CHECK(!memcmp(s.h, before.h, sizeof(s.h)));
            CHECK(!memcmp(s.address, before.address, sizeof(s.address)));
            CHECK(!memcmp(s.predicate, before.predicate, sizeof(s.predicate)));
            CHECK(!s.scalar_instruction && s.status != ADRENO_IR3_WAIT_SCALAR);
            CHECK(!s.global_load_instructions && !s.global_store_instructions);
            for (unsigned j = 0; j < ADRENO_IR3_SHARED_DWORDS; j++) {
                CHECK(shared[j] == 0xa5a5a5a5);
            }
            CHECK(adreno_ir3_step(&s, END, 3) == denied[i].status);
            CHECK(s.pc == 1 && s.executed == 1 && s.fault_instruction == denied[i].word);
        }
    }
    passed++;
}

int main(void)
{
    moves_and_merged_halves();
    relative_and_repeat();
    float_and_integer_alu();
    cat2_source_precision_and_conversion();
    native_multiply_add();
    select_and_bit_operations();
    predicate_control_flow();
    typed_conversion_rounding();
    unsupported_and_fault_atomicity();
    branch_bounds_and_budget();
    local_stores_and_bounds();
    workgroup_barrier();
    a6xx_shared_limit();
    scalar_wave_rendezvous();
    scalar_fault_atomicity();
    global_native_vectors();
    global_64bit_and_signed_offsets();
    global_half_and_byte_storage();
    global_faults_and_partial_writes();
    bindless_stib_decode();
    local_load_raw_bits_and_aliases();
    local_load_signed_offsets_and_limit();
    local_load_fault_atomicity();
    local_load_scope_and_footprint();
    local_atomic_add_results();
    local_atomic_add_boundaries();
    local_atomic_add_encoding_and_registers();
    local_atomic_add_memory_failures();
    bindless_ldib_vectors_and_aliases();
    bindless_ldib_register_boundaries();
    bindless_ldib_encoding_scope();
    bindless_ldib_read_failure_atomicity();
    bindless_stib_u16_vectors_and_banks();
    bindless_stib_u16_scope_and_registers();
    bindless_stib_u16_owner_failures();
    bindless_stib_u16_prefix_commit();
    bindless_ldib_u16_vectors_and_aliases();
    bindless_ldib_u16_scope_and_registers();
    bindless_ldib_u16_owner_failures();
    bindless_ldib_u16_whole_read_commit();
    signed_byte_cov_values_and_aliases();
    signed_byte_cov_scope_and_repeat();
    signed_byte_cov_canonical_immediates();
    signed_clz_full32();
    alternate_cat3_bitwise_full32();
    full32_integer_multiply_lowering();
    half_bit_select_and_repeats();
    printf("IR3 native execution: %u groups passed; original A6xx words, "
           "register results, bounded faults, no renderer claim\n", passed);
    return 0;
}
