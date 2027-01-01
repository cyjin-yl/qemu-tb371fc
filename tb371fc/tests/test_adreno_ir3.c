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

/* The unchanged instruction of a Metal kernel: shfl.xor.u32 r0.w, r0.x, 1. */
static void wave_shuffle_xor(void)
{
    const uint64_t shuffle = UINT64_C(0xc6e6200301800000);
    uint32_t shared[ADRENO_IR3_SHARED_DWORDS] = { 0 };
    AdrenoIR3State s[4];

    for (unsigned count = 4; count >= 3; count--) {
        for (unsigned i = 0; i < count; i++) {
            init(&s[i]);
            s[i].r[0] = 100 + i;
            s[i].shared_registers = shared;
            s[i].shared_register_dwords = ADRENO_IR3_SHARED_DWORDS;
            adreno_ir3_set_scalar_alu(&s[i], true);
        }
        CHECK(adreno_ir3_bind_workgroup(s, count, NULL, 0));
        for (unsigned i = 0; i < count; i++) {
            CHECK(adreno_ir3_step(&s[i], shuffle, 1) == ADRENO_IR3_WAIT_SCALAR);
        }
        /* The third fiber of three has no active partner. */
        CHECK(adreno_ir3_release_scalar(s, count, shared,
                                        ADRENO_IR3_SHARED_DWORDS) ==
              (count == 4 ? ADRENO_IR3_RUNNING : ADRENO_IR3_UNSUPPORTED));
        for (unsigned i = 0; count == 4 && i < 4; i++) {
            CHECK(s[i].r[3] == 100 + (i ^ 1) && s[i].r[0] == 100 + i);
            CHECK(s[i].pc == 1 && s[i].status == ADRENO_IR3_RUNNING);
        }
    }
    passed++;
}

/* The scalar ALU also takes the floating-point opcodes of cat2. */
static void scalar_float(void)
{
    AdrenoIR3State s[2];
    uint32_t shared[ADRENO_IR3_SHARED_DWORDS] = { 0 };

    for (unsigned i = 0; i < 2; i++) {
        init(&s[i]);
        s[i].workgroup = s;
        s[i].workgroup_fibers = 2;
        s[i].shared_registers = shared;
        s[i].shared_register_dwords = ADRENO_IR3_SHARED_DWORDS;
        adreno_ir3_set_scalar_alu(&s[i], true);
    }
    constants[37] = 0x3fc00000; /* c9.y = 1.5 */
    const struct {
        uint64_t word;
        unsigned reg;
        uint32_t bits;
    } step[] = {
        { UINT64_C(0x40d000c400005025), 4, 0xbfc00000 }, /* absneg.f r49.x, (neg)c9.y */
        { UINT64_C(0x401000c5102500c4), 5, 0x00000000 }, /* add.f r49.y, r49.x, c9.y */
        { UINT64_C(0x407000c6102500c4), 6, 0xc0100000 }, /* mul.f r49.z, r49.x, c9.y */
        { UINT64_C(0x40b340d200c41025), 9, 0x00000001 }, /* cmps.f.ge hr52.z, c9.y, r49.x */
        { UINT64_C(0x46c040c7200100d2), 7, 0x00000002 }, /* shl.b r49.w, hr52.z, 1 */
        { UINT64_C(0x401000c6280200c6), 6, 0xbfa00000 }, /* add.f r49.z, r49.z, (1.0) */
    };
    for (unsigned n = 0; n < sizeof(step) / sizeof(step[0]); n++) {
        for (unsigned i = 0; i < 2; i++) {
            CHECK(adreno_ir3_step(&s[i], step[n].word, 8) == ADRENO_IR3_WAIT_SCALAR);
        }
        CHECK(adreno_ir3_release_scalar(s, 2, shared, ADRENO_IR3_SHARED_DWORDS) ==
              ADRENO_IR3_RUNNING);
        CHECK(shared[step[n].reg] == step[n].bits && s[1].pc == n + 1);
    }
    passed++;
}

static void scalar_fault_atomicity(void)
{
    AdrenoIR3State s;
    uint32_t shared[ADRENO_IR3_SHARED_DWORDS];
    const uint64_t denied[] = {
        UINT64_C(0x46d000c020060000), /* Shared destination, per-lane r0.x source. */
        UINT64_C(0x46d001df200600c0), /* Repeat crosses r55.w. */
        UINT64_C(0x200cc9c0000000df), /* MOV source repeat crosses r55.w. */
        UINT64_C(0x200880c0000000f4), /* Address register. */
        UINT64_C(0x200cc0c0ffffffff), /* Malformed source must not wrap. */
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
    /* The high half aliases the same shared dword. An overflowing add must
     * neither carry into another component nor clobber its low neighbour. */
    init(&s);
    s.shared_registers = shared;
    s.shared_register_dwords = 1;
    s.half_constants = ADRENO_IR3_HALF_CONST_PACKED;
    constants[3] = 0x00050013;
    shared[0] = 0xfffe1357;
    adreno_ir3_set_scalar_alu(&s, true);
    CHECK(adreno_ir3_step(&s, UINT64_C(0x420000c1100700c1), 3) ==
          ADRENO_IR3_WAIT_SCALAR);
    CHECK(adreno_ir3_release_scalar(&s, 1, shared, 1) == ADRENO_IR3_RUNNING);
    CHECK(shared[0] == 0x00031357 && shared[1] == 0xa5a5a5a5);
    CHECK(adreno_ir3_step(&s, UINT64_C(0x46c000c0200600c0), 3) ==
          ADRENO_IR3_WAIT_SCALAR);
    CHECK(adreno_ir3_release_scalar(&s, 1, shared, 1) == ADRENO_IR3_RUNNING);
    CHECK(shared[0] == 0x0003d5c0);
    CHECK(adreno_ir3_step(&s, UINT64_C(0x420001c1100700c1), 3) ==
          ADRENO_IR3_WAIT_SCALAR);
    CHECK(adreno_ir3_release_scalar(&s, 1, shared, 1) == ADRENO_IR3_UNSUPPORTED);
    CHECK(shared[0] == 0x0003d5c0 && s.pc == 2 && s.executed == 2);
    /* Only the first word is bound. Both halves are readable, but an
     * incrementing repeat from the high half must fail atomically. */
    init(&s);
    s.shared_registers = shared;
    s.shared_register_dwords = 1;
    adreno_ir3_set_scalar_alu(&s, true);
    CHECK(adreno_ir3_step(&s, UINT64_C(0x200889c0000000c1), 1) ==
          ADRENO_IR3_WAIT_SCALAR);
    CHECK(adreno_ir3_release_scalar(&s, 1, shared, 1) == ADRENO_IR3_UNSUPPORTED);
    CHECK(shared[0] == 0x0003d5c0 && !s.pc && !s.executed);

    shared[0] = 0xa5a5a5a5;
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
    uint64_t offset, size_t component_bytes, size_t bytes, uint64_t *address,
    bool *data_access)
{
    IboFixture *f = opaque;
    CHECK(component_bytes == 2 || component_bytes == 4);
    f->calls++;
    f->slot = slot;
    f->descriptor = descriptor;
    f->offset = offset;
    f->bytes = bytes;
    *address = f->base + offset;
    *data_access = true;
    return f->status;
}

static void bindless_stib_decode(void)
{
    const AdrenoIR3IboOps ibo = { .resolve = resolve_ibo };
    /* Native A650 word, followed by independently varied ISA fields. */
    const uint64_t stib = UINT64_C(0xc026000300674100);
    const uint64_t base = UINT64_C(0x123456000);
    const uint64_t denied[] = {
        stib | (UINT64_C(1) << 6),  /* Uniform register descriptor index. */
        stib | (UINT64_C(1) << 11), /* Typed access. */
        stib | (UINT64_C(1) << 9),  /* 2D access. */
        stib | (UINT64_C(1) << 23), /* A660 immediate-offset form. */
        stib | (UINT64_C(5) << 1),  /* A650 has only five bindless base slots. */
        stib ^ (UINT64_C(2) << 49), /* F32 is not an untyped type. */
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

/* The loop body of a Metal kernel, out[i] = in[i] * 2 + 1 in half floats. */
static void bindless_half_buffers(void)
{
    const AdrenoIR3IboOps ibo = { .resolve = resolve_ibo };
    const uint64_t code[] = {
        UINT64_C(0xc024020600618100), /* ldib.b.untyped.1d.u16.1.imm.base0 hr1.z, r0.x, 1 */
        UINT64_C(0x7303080610009001), /* (sy)(nop3)mad.f16 hr1.z, hc0.y, hr1.z, hc0.x */
        UINT64_C(0xc024000600674100), /* stib.b.untyped.1d.u16.1.imm.base0 hr1.z, r0.x, 0 */
    };
    const uint32_t demoted[] = { 0x3f800000, 0x40000000 };
    const uint32_t packed[] = { 0x40003c00 };
    const uint64_t base = UINT64_C(0x123456000);
    AdrenoIR3State s;
    GlobalMemory memory;

    for (unsigned mode = 0; mode < 3; mode++) {
        IboFixture f = { .base = base };
        global_init(&s, &memory, base);
        s.merged_regs = true;
        s.ibo_ops = &ibo;
        s.ibo_opaque = &f;
        s.half_constants = mode;
        s.constants = mode == ADRENO_IR3_HALF_CONST_PACKED ? packed : demoted;
        s.constant_dwords = mode == ADRENO_IR3_HALF_CONST_PACKED ? 1 : 2;
        s.r[0] = 5;
        s.r[3] = 0x77770000;
        memory.data[10] = 0x00;
        memory.data[11] = 0x42; /* 3.0 */
        single(&s, code[0]);
        CHECK(f.descriptor == 1 && f.offset == 10 && f.bytes == 2);
        CHECK(s.r[3] == 0x77774200 && s.global_bytes_read == 2);
        s.status = ADRENO_IR3_RUNNING;
        s.pc = s.executed = 0;
        if (mode == ADRENO_IR3_HALF_CONST_UNKNOWN) {
            CHECK(adreno_ir3_step(&s, code[1], 1) == ADRENO_IR3_UNSUPPORTED);
            continue;
        }
        single(&s, code[1]);
        CHECK(s.r[3] == 0x77774700); /* 7.0 */
        s.status = ADRENO_IR3_RUNNING;
        s.pc = s.executed = 0;
        single(&s, code[2]);
        CHECK(!f.descriptor && memory.writes == 1);
        CHECK(!memcmp(memory.data + 9, "\xa5\x00\x47\xa5", 4));
    }
    passed++;
}

/*
 * Positive coverage for the whole promised STIB.B form space: every 1..4
 * component count, every A650 base slot 0..4 and nonzero descriptor indices.
 * Each step asserts the exact resolver arguments (slot, descriptor index,
 * byte offset, byte count), the committed write count and the little-endian
 * component content, so hard-coding one count, slot or descriptor index in
 * the decoder cannot pass unnoticed.
 */
static void bindless_stib_form_matrix(void)
{
    const AdrenoIR3IboOps ibo = { .resolve = resolve_ibo };
    /* Native A650 word; count, base slot and descriptor are varied below. */
    const uint64_t stib = UINT64_C(0xc026000300674100);
    const uint64_t base = UINT64_C(0x123456000);
    static const uint32_t components[4] = {
        0x11223344, 0x55667788, 0x99aabbcc, 0xddeeff00,
    };
    static const unsigned descriptors[] = { 0, 1, 255 };
    AdrenoIR3State s;
    GlobalMemory memory;
    IboFixture f = { .base = base };

    for (unsigned count = 1; count <= 4; count++) {
        for (unsigned slot = 0; slot < 5; slot++) {
            for (unsigned i = 0;
                 i < sizeof(descriptors) / sizeof(descriptors[0]); i++) {
                unsigned descriptor = descriptors[i];
                uint8_t expected[16] = { 0 };
                global_init(&s, &memory, base);
                f.calls = 0;
                s.ibo_ops = &ibo;
                s.ibo_opaque = &f;
                s.r[0] = 2; /* Coordinate 2 is byte offset 8, inside the map. */
                for (unsigned c = 0; c < count; c++) {
                    s.r[3 + c] = components[c];
                    for (unsigned j = 0; j < 4; j++) {
                        expected[c * 4 + j] =
                            (uint8_t)(components[c] >> (j * 8));
                    }
                }
                const uint64_t word = stib |
                    ((uint64_t)(count - 1) << 12) |
                    ((uint64_t)slot << 1) |
                    ((uint64_t)descriptor << 41);
                single(&s, word);
                CHECK(f.calls == 1);
                CHECK(f.slot == slot && f.descriptor == descriptor);
                CHECK(f.offset == 8 && f.bytes == count * 4);
                CHECK(memory.writes == 1 && !memory.reads);
                CHECK(memory.last_va == base + 8);
                CHECK(!memcmp(memory.data + 8, expected, count * 4));
                CHECK(memory.data[7] == 0xa5 &&
                      memory.data[8 + count * 4] == 0xa5);
                CHECK(s.global_store_instructions == 1);
                CHECK(s.global_bytes_written == count * 4);
            }
        }
    }
    passed++;
}

/*
 * The decoded form of a program must do what the undecoded instructions do.
 * Random instructions of categories 1 to 4, with the fiber's own shared
 * registers and parts under PREDT and PREDF, run in both forms.
 */
static uint64_t random_word(uint64_t *seed)
{
    *seed = *seed * UINT64_C(6364136223846793005) + UINT64_C(1442695040888963407);
    return *seed ^ *seed >> 29;
}

static uint64_t random_source(uint64_t *seed)
{
    uint64_t r = random_word(seed);
    return r & 3 ? (r & 12 ? r >> 8 & 31 : 192 + (r >> 8 & 15)) :
           r & 12 ? 2 << 11 | (r >> 8 & 31) : 4 << 11 | (r >> 8 & 0x7ff);
}

static uint64_t random_instruction(uint64_t *seed)
{
    static const uint8_t cat2[] = { 0, 1, 2, 3, 4, 5, 6, 9, 13, 16, 17, 18, 19,
        20, 21, 22, 23, 24, 25, 28, 29, 30, 31, 48, 49, 50, 54, 55, 56 };
    static const uint8_t cat4[] = { 0, 1, 2, 3, 6, 9, 10, 11 };
    uint64_t r = random_word(seed), a = random_source(seed), b = random_source(seed);
    uint64_t c = random_source(seed);
    uint64_t dst = r & 3 ? r >> 8 & 31 : r & 12 ? 192 + (r >> 8 & 15) : 248;
    uint64_t word = dst << 32 | (r >> 13 & 1) << 46;
    /* Repeats, and the operand going on with them. */
    uint64_t repeat = r >> 14 & 3 ? 0 : (r >> 16 & 3) << 40 | (r >> 18 & 1) << 43;

    switch (r >> 20 & 7) {
    case 0:
        return word | repeat | UINT64_C(1) << 61 | (r >> 21 & 1) << 50 |
               (a & 0x2000 ? 0 : a >> 12 & 1) << 53 | (a & (a >> 12 & 1 ? 0x7ff : 255));
    case 1:
        return word | repeat | UINT64_C(4) << 61 |
               (uint64_t)cat4[r >> 24 & 7] << 53 | (r >> 27 & 1) << 52 | a;
    case 2:
    case 3: {
        uint64_t op = 3 + (r >> 24 & 15) % 7;
        b = b > 255 ? b & 31 : b;
        a = a >> 13 & 1 ? a & 31 : a;
        c = c >> 13 & 1 ? c & 31 : c;
        return word | repeat | UINT64_C(3) << 61 | op << 55 | b << 47 | a | c << 16 |
               (op == 6 || op == 7 ? r >> 28 & 1 : 0) << 42;
    }
    default: {
        uint64_t op = cat2[(r >> 24) % sizeof(cat2)];
        return word | repeat | UINT64_C(2) << 61 | op << 53 | (r >> 32 & 1) << 52 |
               (r >> 33) % 6 << 48 | b << 16 | a | (op < 4 ? r >> 36 & 1 : 0) << 42;
    }
    }
}

static void decoded_program(void)
{
    const uint64_t predt = UINT64_C(13) << 55 | UINT64_C(1) << 49;
    uint64_t seed = 1;
    uint32_t constants[32];
    unsigned ended = 0;

    for (unsigned run = 0; run < 20000; run++) {
        uint64_t code[24];
        uint8_t le[sizeof(code)];
        AdrenoIR3State start, step, fast;

        for (unsigned i = 0; i < 32; i++) {
            constants[i] = i & 1 ? 0x3c003800 + i * 0x7001 : 0x3f000000 + i * 0x54321;
        }
        for (unsigned i = 0; i < 23; i++) {
            code[i] = random_instruction(&seed);
        }
        if (run & 1) {
            code[4] = predt | (uint64_t)(run >> 1 & 1) << 55;
            code[9] = predt | (uint64_t)(run >> 2 & 1) << 55;
            code[14] = predt | UINT64_C(2) << 55;
        }
        code[23] = UINT64_C(6) << 55;
        for (unsigned i = 0; i < sizeof(le); i++) {
            le[i] = code[i / 8] >> (i % 8 * 8);
        }
        adreno_ir3_init(&start, constants, 32, true);
        adreno_ir3_set_cat4_sfu(&start, run & 2);
        start.float_ftz = true;
        start.half_constants = ADRENO_IR3_HALF_CONST_PACKED;
        start.uniform_shared = true;
        CHECK(adreno_ir3_configure_registers(&start, 8, 0));
        for (unsigned i = 0; i < 32; i++) {
            start.r[i] = random_word(&seed);
            start.preamble.shared[i] = random_word(&seed);
        }
        start.predicate[0] = run >> 3 & 1;
        step = fast = start;
        AdrenoIR3Program *program = adreno_ir3_decode(&fast, le, sizeof(le));
        CHECK(program);
        fast.program = program;
        adreno_ir3_run(&step, le, sizeof(le), 100);
        adreno_ir3_run(&fast, le, sizeof(le), 100);
        ended += step.status == ADRENO_IR3_END;
        fast.program = NULL;
        CHECK(!memcmp(&step, &fast, sizeof(step)));
        adreno_ir3_program_free(program);
    }
    CHECK(ended > 1000);
    passed++;
}

/* The same for the lanes of an AdrenoIR3Wide, which also take branches. */
static void wide_program(void)
{
    const uint64_t predt = UINT64_C(13) << 55 | UINT64_C(1) << 49;
    AdrenoIR3Wide *w = aligned_alloc(64, sizeof(*w));
    AdrenoIR3State *alone = calloc(ADRENO_IR3_WIDE, sizeof(*alone));
    uint64_t seed = 2;
    uint32_t constants[32];
    unsigned together = 0;

    CHECK(w && alone);
    for (unsigned run = 0; run < 20000; run++) {
        uint64_t code[24];
        uint8_t le[sizeof(code)];
        AdrenoIR3State start;
        unsigned count = run & 16 ? ADRENO_IR3_WIDE : 1 + run % 13;
        bool ended = true;

        for (unsigned i = 0; i < 32; i++) {
            constants[i] = i & 1 ? 0x3c003800 + i * 0x7001 : 0x3f000000 + i * 0x54321;
        }
        for (unsigned i = 0; i < 23; i++) {
            do {
                code[i] = random_instruction(&seed);
            } while (run & 1 && i < 14 && (code[i] >> 32 & 0xff) == 248);
        }
        if (run & 1) {
            code[4] = predt | (uint64_t)(run >> 1 & 1) << 55;
            code[9] = predt | (uint64_t)(run >> 2 & 1) << 55;
            code[14] = predt | UINT64_C(2) << 55;
        }
        if (run & 2) {
            code[16] = UINT64_C(1) << 55 | (run >> 2 & 1) << 20 | (2 + (run >> 3 & 3));
            code[18] = UINT64_C(2) << 55 | 3;
        }
        code[23] = UINT64_C(6) << 55;
        for (unsigned i = 0; i < sizeof(le); i++) {
            le[i] = code[i / 8] >> (i % 8 * 8);
        }
        adreno_ir3_init(&start, constants, 32, true);
        adreno_ir3_set_cat4_sfu(&start, run & 4);
        start.float_ftz = true;
        start.half_constants = ADRENO_IR3_HALF_CONST_PACKED;
        start.uniform_shared = true;
        CHECK(adreno_ir3_configure_registers(&start, 8, 0));
        AdrenoIR3Program *program = adreno_ir3_decode(&start, le, sizeof(le));
        CHECK(program);
        for (unsigned l = 0; l < count; l++) {
            alone[l] = start;
            for (unsigned i = 0; i < 32; i++) {
                alone[l].r[i] = random_word(&seed);
                alone[l].preamble.shared[i] = random_word(&seed);
            }
            alone[l].predicate[0] = random_word(&seed) >> 9 & 1;
            w->lane[l] = alone[l];
            w->lane[l].program = program;
            adreno_ir3_run(&alone[l], le, sizeof(le), 100);
            ended &= alone[l].status == ADRENO_IR3_END;
        }
        bool ok = adreno_ir3_run_wide(w, count, false, UINT32_MAX, le, sizeof(le), 1000);
        if (!ok) {
            /* Only for a lane that has a fault, where vectors are at all. */
            CHECK(!ended || !together);
            adreno_ir3_program_free(program);
            continue;
        }
        CHECK(ended);
        together++;
        for (unsigned l = 0; l < count; l++) {
            const AdrenoIR3State *s = &w->lane[l];
            CHECK(s->pc == alone[l].pc && s->executed == alone[l].executed);
            CHECK(!memcmp(s->predicate, alone[l].predicate, 4));
            CHECK(!memcmp(s->address, alone[l].address, 4));
            for (unsigned i = 0; i < 32; i++) {
                uint32_t value;
                CHECK(adreno_ir3_reg_read(s, i, false, &value));
                CHECK(value == alone[l].r[i]);
                CHECK(adreno_ir3_reg_read(s, 192 + i, false, &value));
                CHECK(value == alone[l].preamble.shared[i]);
            }
        }
        adreno_ir3_program_free(program);
    }
    printf("wide: %u programs\n", together);
    free(w);
    free(alone);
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
    wave_shuffle_xor();
    scalar_float();
    decoded_program();
    wide_program();
    scalar_fault_atomicity();
    global_native_vectors();
    global_64bit_and_signed_offsets();
    global_half_and_byte_storage();
    global_faults_and_partial_writes();
    bindless_stib_decode();
    bindless_half_buffers();
    bindless_stib_form_matrix();
    printf("IR3 native execution: %u groups passed; original A6xx words, "
           "register results, bounded faults, no renderer claim\n", passed);
    return 0;
}
