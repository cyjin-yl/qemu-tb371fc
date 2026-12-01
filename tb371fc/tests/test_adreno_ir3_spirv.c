/* SPDX-License-Identifier: MIT */
/*
 * Fixed A6xx words checked with Mesa 25.1.9 ir3-disasm (-c 0x06050002).
 * This test validates compiler boundaries and exports modules for spirv-val.
 * It does not execute SPIR-V or claim host-GPU execution; that is tested by
 * the Vulkan worker with runtime guest data and explicit fence visibility.
 */
#include "hw/display/qcom-adreno-ir3-spirv.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(c) do { if (!(c)) { \
    fprintf(stderr, "%s:%d: %s\n", __func__, __LINE__, #c); abort(); \
} } while (0)
#define END UINT64_C(0x0300000000000000)

static const char *output_directory;
static unsigned passed;

static AdrenoIR3SpirvProgram compile(const uint64_t *code, size_t count,
                                    size_t constants, size_t shared)
{
    uint8_t bytes[ADRENO_IR3_SPIRV_MAX_INSTRUCTIONS * 8 + 1];
    AdrenoIR3SpirvProgram program;
    CHECK(count <= ADRENO_IR3_SPIRV_MAX_INSTRUCTIONS);
    for (size_t i = 0; i < count; i++) {
        for (unsigned j = 0; j < 8; j++) {
            bytes[1 + 8 * i + j] = code[i] >> (8 * j);
        }
    }
    /* Deliberately unaligned input: the external wire protocol is bytes. */
    CHECK(adreno_ir3_spirv_compile(bytes + 1, count, constants, shared,
                                   &program) == ADRENO_IR3_SPIRV_OK);
    return program;
}

static unsigned operations(const AdrenoIR3SpirvProgram *program, unsigned op)
{
    CHECK(program->word_count >= 5);
    CHECK(program->words[0] == 0x07230203);
    CHECK(program->words[1] == 0x00010300);
    unsigned count = 0;
    for (size_t i = 5; i < program->word_count;) {
        size_t words = program->words[i] >> 16;
        CHECK(words && words <= program->word_count - i);
        count += (program->words[i] & 0xffff) == op;
        i += words;
    }
    return count;
}

static void write_module(const AdrenoIR3SpirvProgram *program, const char *name)
{
    if (!output_directory) {
        return;
    }
    char path[1024];
    int length = snprintf(path, sizeof(path), "%s/%s.spv", output_directory, name);
    CHECK(length > 0 && (size_t)length < sizeof(path));
    FILE *file = fopen(path, "wb");
    CHECK(file);
    for (size_t i = 0; i < program->word_count; i++) {
        uint32_t word = program->words[i];
        uint8_t bytes[] = { word, word >> 8, word >> 16, word >> 24 };
        CHECK(fwrite(bytes, 1, 4, file) == 4);
    }
    CHECK(fclose(file) == 0);
}

static void same_module(const AdrenoIR3SpirvProgram *a,
                        const AdrenoIR3SpirvProgram *b)
{
    CHECK(a->word_count == b->word_count);
    CHECK(!memcmp(a->words, b->words, a->word_count * sizeof(uint32_t)));
    CHECK(!memcmp(a->written_gpr_mask, b->written_gpr_mask,
                  sizeof(a->written_gpr_mask)));
}

static void runtime_arithmetic_prefix(void)
{
    /* The two operands were loaded by native LDG into r8.y/r8.z. */
    const uint64_t code[] = {
        UINT64_C(0x4210002300220021), /* add.u r8.w,r8.y,r8.z */
        UINT64_C(0x43f0002200220021), /* xor.b r8.z,r8.y,r8.z */
        UINT64_C(0x200cc02100000023), /* mov.u32u32 r8.y,r8.w */
        END,
    };
    AdrenoIR3SpirvProgram p = compile(code, 4, 0, 0);
    CHECK(p.accepted_prefix_instructions == 3);
    CHECK(p.fault_status == ADRENO_IR3_UNSUPPORTED);
    CHECK(p.fault_index == 3 && p.fault_instruction == END);
    CHECK(operations(&p, 128) == 1); /* Actual OpIAdd. */
    CHECK(operations(&p, 198) == 1); /* Actual OpBitwiseXor. */
    CHECK(operations(&p, 61) == 5);  /* Both ALUs read runtime sources. */
    CHECK(operations(&p, 62) == 3);
    CHECK(p.written_gpr_mask[1] == 0xe); /* r8.y/z/w only. */
    for (unsigned i = 0; i < ADRENO_IR3_GPRS / 32; i++) {
        if (i != 1) {
            CHECK(p.written_gpr_mask[i] == 0);
        }
    }
    AdrenoIR3SpirvProgram prefix = compile(code, 3, 0, 0);
    CHECK(prefix.fault_status == ADRENO_IR3_RUNNING);
    CHECK(prefix.fault_index == 3 && prefix.fault_instruction == 0);
    same_module(&p, &prefix);
    write_module(&p, "runtime-alu");
    adreno_ir3_spirv_destroy(&prefix);
    adreno_ir3_spirv_destroy(&p);
    passed++;
}

static void repeat_is_one_instruction(void)
{
    const uint64_t valid[] = {
        UINT64_C(0x42180a0800040000), /* (rpt2)add.u r2.x,(r)r0.x,(r)r1.x */
    };
    AdrenoIR3SpirvProgram p = compile(valid, 1, 0, 0);
    CHECK(p.accepted_prefix_instructions == 1);
    CHECK(p.fault_status == ADRENO_IR3_RUNNING);
    CHECK(operations(&p, 128) == 3);
    CHECK(p.written_gpr_mask[0] == 0x700);
    write_module(&p, "repeat-alu");
    adreno_ir3_spirv_destroy(&p);

    const uint64_t prefix[] = { UINT64_C(0x204cc00011223344) };
    AdrenoIR3SpirvProgram expected = compile(prefix, 1, 0, 0);
    const uint64_t bad_destination[] = {
        prefix[0],
        /* Last destination r48.x is read-only, first two would be valid. */
        UINT64_C(0x42180abe00040000),
    };
    p = compile(bad_destination, 2, 0, 32);
    CHECK(p.accepted_prefix_instructions == 1);
    CHECK(p.fault_index == 1 && p.fault_status == ADRENO_IR3_BAD_REGISTER);
    CHECK(p.fault_instruction == bad_destination[1]);
    CHECK(operations(&p, 128) == 0 && operations(&p, 62) == 1);
    same_module(&p, &expected);
    write_module(&p, "prefix-before-bad-repeat");
    adreno_ir3_spirv_destroy(&p);

    const uint64_t bad_source[] = {
        prefix[0],
        /* Repeat's second source r48.x is not supplied by this context. */
        UINT64_C(0x42100908000400bf),
    };
    p = compile(bad_source, 2, 0, 0);
    CHECK(p.accepted_prefix_instructions == 1);
    CHECK(p.fault_index == 1 && p.fault_status == ADRENO_IR3_BAD_REGISTER);
    same_module(&p, &expected);
    adreno_ir3_spirv_destroy(&p);
    adreno_ir3_spirv_destroy(&expected);
    passed++;
}

static void readonly_sources_and_signed_add(void)
{
    const uint64_t code[] = {
        UINT64_C(0x202cc00000000000), /* mov.u32u32 r0.x,c0.x */
        UINT64_C(0x200cc001000000c0), /* mov.u32u32 r0.y,r48.x */
        UINT64_C(0x4230000200010000), /* add.s r0.z,r0.x,r0.y */
        UINT64_C(0x4210000327ff0002), /* add.u r0.w,r0.z,-1 */
    };
    AdrenoIR3SpirvProgram p = compile(code, 4, 1, 1);
    CHECK(p.accepted_prefix_instructions == 4);
    CHECK(p.fault_status == ADRENO_IR3_RUNNING);
    CHECK(operations(&p, 128) == 2);
    CHECK(operations(&p, 61) == 5 && operations(&p, 62) == 4);
    CHECK(p.written_gpr_mask[0] == 15);
    write_module(&p, "readonly-sources");
    adreno_ir3_spirv_destroy(&p);

    p = compile(code, 4, 0, 1);
    CHECK(p.accepted_prefix_instructions == 0 && !p.words && !p.word_count);
    CHECK(p.fault_status == ADRENO_IR3_BAD_CONSTANT && p.fault_index == 0);
    adreno_ir3_spirv_destroy(&p);
    p = compile(code, 4, 1, 0);
    CHECK(p.accepted_prefix_instructions == 1);
    CHECK(p.fault_status == ADRENO_IR3_BAD_REGISTER && p.fault_index == 1);
    adreno_ir3_spirv_destroy(&p);
    passed++;
}

static void unsupported_state_is_never_flattened(void)
{
    const uint64_t words[] = {
        UINT64_C(0xc006002102808001), /* ldg.u32: owned by SMMU CPU path. */
        UINT64_C(0xc0c60d0002800042), /* stg.u32: cannot bypass DMA. */
        UINT64_C(0x205100050000ffff), /* mov.s16s16: half file. */
        UINT64_C(0x2024400000000020), /* mov.f32f32: float form. */
        UINT64_C(0x2015600400000c11), /* Relative constant / a0.x. */
        UINT64_C(0x42380c0100040001), /* Saturated add. */
        UINT64_C(0x200cc0f800000000), /* Predicate destination p0.x. */
        UINT64_C(0x200cc000000000f4), /* Address/special source a0.x. */
        UINT64_C(0x200cc0c000000000), /* Shared destination r48.x. */
        END,
    };
    for (size_t i = 0; i < sizeof(words) / sizeof(words[0]); i++) {
        AdrenoIR3SpirvProgram p = compile(words + i, 1, 2048, 32);
        CHECK(p.accepted_prefix_instructions == 0 && !p.words && !p.word_count);
        CHECK(p.fault_status != ADRENO_IR3_RUNNING);
        CHECK(p.fault_index == 0 && p.fault_instruction == words[i]);
        for (unsigned j = 0; j < ADRENO_IR3_GPRS / 32; j++) {
            CHECK(p.written_gpr_mask[j] == 0);
        }
        adreno_ir3_spirv_destroy(&p);
    }
    passed++;
}

static void api_bounds(void)
{
    AdrenoIR3SpirvProgram p;
    CHECK(adreno_ir3_spirv_compile(NULL, 0, 0, 0, &p) == ADRENO_IR3_SPIRV_OK);
    CHECK(p.fault_status == ADRENO_IR3_RUNNING && !p.words && !p.word_count);
    adreno_ir3_spirv_destroy(&p);
    CHECK(adreno_ir3_spirv_compile(NULL, 1, 0, 0, &p) ==
          ADRENO_IR3_SPIRV_BAD_ARGUMENT);
    uint8_t bytes[8] = {0};
    CHECK(adreno_ir3_spirv_compile(bytes, 257, 0, 0, &p) ==
          ADRENO_IR3_SPIRV_TOO_LARGE);
    CHECK(adreno_ir3_spirv_compile(bytes, 1, 2049, 0, &p) ==
          ADRENO_IR3_SPIRV_BAD_ARGUMENT);
    CHECK(adreno_ir3_spirv_compile(bytes, 1, 0, 33, &p) ==
          ADRENO_IR3_SPIRV_BAD_ARGUMENT);
    CHECK(adreno_ir3_spirv_compile(bytes, 1, 0, 0, NULL) ==
          ADRENO_IR3_SPIRV_BAD_ARGUMENT);
    CHECK(!p.words && !p.word_count && !p.accepted_prefix_instructions);
    adreno_ir3_spirv_destroy(&p);
    adreno_ir3_spirv_destroy(NULL);
    passed++;
}

int main(int argc, char **argv)
{
    CHECK(argc <= 2);
    output_directory = argc == 2 ? argv[1] : NULL;
    runtime_arithmetic_prefix();
    repeat_is_one_instruction();
    readonly_sources_and_signed_add();
    unsupported_state_is_never_flattened();
    api_bounds();
    printf("IR3 SPIR-V compiler: %u groups passed; no GPU execution claimed\n", passed);
    return 0;
}
