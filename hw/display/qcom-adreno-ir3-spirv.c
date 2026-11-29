/* SPDX-License-Identifier: MIT */
/*
 * Native A6xx IR3 integer prefixes translated to Vulkan SPIR-V.
 *
 * IR3 encodings: Mesa 25.1.9 src/freedreno/isa/ir3-cat1.xml,
 * ir3-cat2.xml and ir3-common.xml. SPIR-V enumerants and layout:
 * https://registry.khronos.org/SPIR-V/specs/unified1/SPIRV.html
 * https://github.com/KhronosGroup/SPIRV-Headers/blob/main/include/spirv/
 * unified1/spirv.core.grammar.json
 *
 * No interpreter, host arithmetic evaluation, guest memory access, or Vulkan
 * fallback is supplied here. Each accepted operation becomes an actual
 * storage-buffer load/store and, for ADD/XOR, an integer SPIR-V operation.
 */
#include "hw/display/qcom-adreno-ir3-spirv.h"

#include <stdlib.h>
#include <string.h>

enum {
    OP_MEMORY_MODEL = 14, OP_ENTRY_POINT = 15, OP_EXECUTION_MODE = 16,
    OP_CAPABILITY = 17, OP_TYPE_VOID = 19, OP_TYPE_INT = 21,
    OP_TYPE_RUNTIME_ARRAY = 29, OP_TYPE_STRUCT = 30, OP_TYPE_POINTER = 32,
    OP_TYPE_FUNCTION = 33, OP_CONSTANT = 43, OP_FUNCTION = 54,
    OP_FUNCTION_END = 56, OP_VARIABLE = 59, OP_LOAD = 61, OP_STORE = 62,
    OP_ACCESS_CHAIN = 65, OP_DECORATE = 71, OP_MEMBER_DECORATE = 72,
    OP_IADD = 128, OP_BITWISE_XOR = 198, OP_LABEL = 248, OP_RETURN = 253,
};

enum {
    ID_VOID = 1, ID_U32, ID_RUNTIME_ARRAY, ID_BLOCK, ID_BLOCK_POINTER,
    ID_WORD_POINTER, ID_FUNCTION_TYPE, ID_BUFFER, ID_MAIN, ID_LABEL,
};

enum { MOV, ADD, XOR };

typedef struct Source {
    uint32_t value;             /* Immediate bits or SSBO word index. */
    bool immediate;
} Source;

typedef struct Decoded {
    unsigned operation, repeat;
    Source a[4], b[4];
    unsigned destination[4];
} Decoded;

typedef struct Words {
    uint32_t *data;
    size_t count, capacity;
    bool failed;
} Words;

typedef struct Constant {
    uint32_t value, id;
} Constant;

typedef struct Builder {
    Words constants, body;
    Constant *pool;
    size_t pool_count, pool_capacity;
    uint32_t next_id;
    bool failed;
} Builder;

static uint32_t field(uint64_t word, unsigned low, unsigned bits)
{
    return (word >> low) & ((UINT64_C(1) << bits) - 1);
}

static uint64_t read_le64(const uint8_t *bytes)
{
    uint64_t word = 0;
    for (unsigned i = 0; i < 8; i++) {
        word |= (uint64_t)bytes[i] << (8 * i);
    }
    return word;
}

static AdrenoIR3Status register_source(unsigned reg, size_t shared_count,
                                       Source *source)
{
    if (reg < ADRENO_IR3_GPRS ||
        (reg >= ADRENO_IR3_SHARED_BASE &&
         reg - ADRENO_IR3_SHARED_BASE < shared_count)) {
        *source = (Source){ .value = reg };
        return ADRENO_IR3_RUNNING;
    }
    return ADRENO_IR3_BAD_REGISTER;
}

static AdrenoIR3Status constant_source(unsigned index, size_t constant_count,
                                       Source *source)
{
    if (index >= constant_count || index >= ADRENO_IR3_SPIRV_MAX_CONSTANTS) {
        return ADRENO_IR3_BAD_CONSTANT;
    }
    *source = (Source){ .value = ADRENO_IR3_SPIRV_CONSTANT_BASE + index };
    return ADRENO_IR3_RUNNING;
}

static AdrenoIR3Status decode_cat1(uint64_t word, size_t constants,
                                  size_t shared, Decoded *decoded)
{
    unsigned from = field(word, 50, 3), to = field(word, 46, 3);
    unsigned form = field(word, 53, 2);
    uint32_t encoded = (uint32_t)word;

    if ((from != 3 && from != 5) || (to != 3 && to != 5) ||
        field(word, 57, 2) || field(word, 42, 1) ||
        field(word, 49, 1) || field(word, 45, 1) ||
        field(word, 55, 2) || form == 3) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    decoded->operation = MOV;
    decoded->repeat = field(word, 40, 2);
    for (unsigned i = 0; i <= decoded->repeat; i++) {
        unsigned increment = field(word, 43, 1) ? i : 0;
        AdrenoIR3Status status;
        if (form == 2) {
            decoded->a[i] = (Source){ .value = encoded, .immediate = true };
            status = ADRENO_IR3_RUNNING;
        } else if (form == 1) {
            if (encoded & ~UINT32_C(0x7ff)) {
                return ADRENO_IR3_BAD_ENCODING;
            }
            status = constant_source(encoded + increment, constants,
                                      &decoded->a[i]);
        } else {
            if (encoded & 0x800) {
                return ADRENO_IR3_UNSUPPORTED;
            }
            if (encoded & ~UINT32_C(0x4ff)) {
                return ADRENO_IR3_BAD_ENCODING;
            }
            status = register_source((encoded & 255) + increment, shared,
                                      &decoded->a[i]);
        }
        if (status != ADRENO_IR3_RUNNING) {
            return status;
        }
        decoded->destination[i] = field(word, 32, 8) + i;
        if (decoded->destination[i] >= ADRENO_IR3_GPRS) {
            return ADRENO_IR3_BAD_REGISTER;
        }
    }
    return ADRENO_IR3_RUNNING;
}

static AdrenoIR3Status decode_multisrc(uint16_t encoded, unsigned increment,
                                      size_t constants, size_t shared,
                                      Source *source)
{
    unsigned mode = (encoded >> 11) & 7;
    if (encoded >> 14) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    switch (mode) {
    case 0:
        if (encoded & 0x300) {
            return ADRENO_IR3_BAD_ENCODING;
        }
        return register_source((encoded & 255) + increment, shared, source);
    case 2:
    case 6:
        return constant_source((encoded & 0x7ff) + increment, constants, source);
    case 4: {
        uint32_t value = encoded & 0x7ff;
        if (value & 0x400) {
            value |= UINT32_C(0xfffff800);
        }
        *source = (Source){ .value = value, .immediate = true };
        return ADRENO_IR3_RUNNING;
    }
    case 1: /* Relative sources use the architectural half address register. */
    case 5: /* Floating-point immediate table. */
        return ADRENO_IR3_UNSUPPORTED;
    default:
        return ADRENO_IR3_BAD_ENCODING;
    }
}

static AdrenoIR3Status decode_cat2(uint64_t word, size_t constants,
                                  size_t shared, Decoded *decoded)
{
    unsigned op = field(word, 53, 6);
    if ((op != 16 && op != 17 && op != 31) ||
        !field(word, 52, 1) || field(word, 46, 1) ||
        field(word, 42, 1) || field(word, 45, 1) || field(word, 47, 1)) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    decoded->operation = op == 31 ? XOR : ADD;
    decoded->repeat = field(word, 40, 2);
    for (unsigned i = 0; i <= decoded->repeat; i++) {
        AdrenoIR3Status status = decode_multisrc(
            (uint16_t)word, field(word, 43, 1) ? i : 0,
            constants, shared, &decoded->a[i]);
        if (status != ADRENO_IR3_RUNNING) {
            return status;
        }
        status = decode_multisrc(
            (uint16_t)(word >> 16), field(word, 51, 1) ? i : 0,
            constants, shared, &decoded->b[i]);
        if (status != ADRENO_IR3_RUNNING) {
            return status;
        }
        decoded->destination[i] = field(word, 32, 8) + i;
        if (decoded->destination[i] >= ADRENO_IR3_GPRS) {
            return ADRENO_IR3_BAD_REGISTER;
        }
    }
    return ADRENO_IR3_RUNNING;
}

static AdrenoIR3Status decode(uint64_t word, size_t constants, size_t shared,
                             Decoded *decoded)
{
    switch (word >> 61) {
    case 1: return decode_cat1(word, constants, shared, decoded);
    case 2: return decode_cat2(word, constants, shared, decoded);
    default: return ADRENO_IR3_UNSUPPORTED;
    }
}

static void append(Words *words, const uint32_t *data, size_t count)
{
    if (words->failed) {
        return;
    }
    if (count > SIZE_MAX - words->count ||
        words->count + count > SIZE_MAX / sizeof(uint32_t)) {
        words->failed = true;
        return;
    }
    size_t need = words->count + count;
    if (need > words->capacity) {
        size_t capacity = words->capacity ? words->capacity : 128;
        while (capacity < need) {
            if (capacity > SIZE_MAX / 2 / sizeof(uint32_t)) {
                capacity = need;
                break;
            }
            capacity *= 2;
        }
        uint32_t *next = realloc(words->data, capacity * sizeof(uint32_t));
        if (!next) {
            words->failed = true;
            return;
        }
        words->data = next;
        words->capacity = capacity;
    }
    if (count) {
        memcpy(words->data + words->count, data, count * sizeof(uint32_t));
    }
    words->count = need;
}

static void instruction(Words *words, unsigned op,
                         const uint32_t *operands, size_t count)
{
    uint32_t header = (uint32_t)((count + 1) << 16) | op;
    append(words, &header, 1);
    append(words, operands, count);
}

#define EMIT(words, op, ...) do {                                      \
    const uint32_t operands_[] = { __VA_ARGS__ };                       \
    instruction((words), (op), operands_,                              \
                sizeof(operands_) / sizeof(operands_[0]));              \
} while (0)

static uint32_t constant(Builder *builder, uint32_t value)
{
    for (size_t i = 0; i < builder->pool_count; i++) {
        if (builder->pool[i].value == value) {
            return builder->pool[i].id;
        }
    }
    if (builder->pool_count == builder->pool_capacity) {
        size_t capacity = builder->pool_capacity ? builder->pool_capacity * 2 : 32;
        Constant *pool = realloc(builder->pool, capacity * sizeof(*pool));
        if (!pool) {
            builder->failed = true;
            return 0;
        }
        builder->pool = pool;
        builder->pool_capacity = capacity;
    }
    uint32_t id = builder->next_id++;
    builder->pool[builder->pool_count++] = (Constant){ value, id };
    EMIT(&builder->constants, OP_CONSTANT, ID_U32, id, value);
    return id;
}

static uint32_t word_pointer(Builder *builder, uint32_t index)
{
    uint32_t zero = constant(builder, 0);
    uint32_t index_id = constant(builder, index);
    uint32_t pointer = builder->next_id++;
    EMIT(&builder->body, OP_ACCESS_CHAIN, ID_WORD_POINTER, pointer,
         ID_BUFFER, zero, index_id);
    return pointer;
}

static uint32_t source_value(Builder *builder, Source source)
{
    if (source.immediate) {
        return constant(builder, source.value);
    }
    uint32_t pointer = word_pointer(builder, source.value);
    uint32_t value = builder->next_id++;
    EMIT(&builder->body, OP_LOAD, ID_U32, value, pointer);
    return value;
}

static void emit_decoded(Builder *builder, const Decoded *decoded,
                         uint32_t *written_gpr_mask)
{
    for (unsigned i = 0; i <= decoded->repeat; i++) {
        uint32_t value = source_value(builder, decoded->a[i]);
        if (decoded->operation != MOV) {
            uint32_t b = source_value(builder, decoded->b[i]);
            uint32_t result = builder->next_id++;
            unsigned op = decoded->operation == XOR ? OP_BITWISE_XOR : OP_IADD;
            /* ADD.U and non-saturating ADD.S both wrap modulo 2^32. */
            EMIT(&builder->body, op, ID_U32, result, value, b);
            value = result;
        }
        unsigned destination = decoded->destination[i];
        uint32_t pointer = word_pointer(builder, destination);
        EMIT(&builder->body, OP_STORE, pointer, value);
        written_gpr_mask[destination / 32] |= UINT32_C(1) << (destination % 32);
    }
}

static void module_prefix(Words *module, uint32_t bound)
{
    const uint32_t header[] = { 0x07230203, 0x00010300, 0, bound, 0 };
    append(module, header, 5);
    EMIT(module, OP_CAPABILITY, 1);                    /* Shader */
    EMIT(module, OP_MEMORY_MODEL, 0, 1);               /* Logical, GLSL450 */
    EMIT(module, OP_ENTRY_POINT, 5, ID_MAIN, 0x6e69616d, 0); /* GLCompute */
    EMIT(module, OP_EXECUTION_MODE, ID_MAIN, 17, 1, 1, 1); /* LocalSize */
    EMIT(module, OP_DECORATE, ID_RUNTIME_ARRAY, 6, 4); /* ArrayStride */
    EMIT(module, OP_MEMBER_DECORATE, ID_BLOCK, 0, 35, 0); /* Offset */
    EMIT(module, OP_DECORATE, ID_BLOCK, 2);             /* Block */
    EMIT(module, OP_DECORATE, ID_BUFFER, 34, 0);        /* DescriptorSet */
    EMIT(module, OP_DECORATE, ID_BUFFER, 33, 0);        /* Binding */
    EMIT(module, OP_TYPE_VOID, ID_VOID);
    EMIT(module, OP_TYPE_INT, ID_U32, 32, 0);
    EMIT(module, OP_TYPE_RUNTIME_ARRAY, ID_RUNTIME_ARRAY, ID_U32);
    EMIT(module, OP_TYPE_STRUCT, ID_BLOCK, ID_RUNTIME_ARRAY);
    EMIT(module, OP_TYPE_POINTER, ID_BLOCK_POINTER, 12, ID_BLOCK); /* StorageBuffer */
    EMIT(module, OP_TYPE_POINTER, ID_WORD_POINTER, 12, ID_U32);
    EMIT(module, OP_TYPE_FUNCTION, ID_FUNCTION_TYPE, ID_VOID);
}

AdrenoIR3SpirvCompileStatus adreno_ir3_spirv_compile(
    const uint8_t *code_le, size_t instruction_count,
    size_t constant_count, size_t shared_count, AdrenoIR3SpirvProgram *out)
{
    if (!out) {
        return ADRENO_IR3_SPIRV_BAD_ARGUMENT;
    }
    memset(out, 0, sizeof(*out));
    if ((!code_le && instruction_count) ||
        constant_count > ADRENO_IR3_SPIRV_MAX_CONSTANTS ||
        shared_count > ADRENO_IR3_SHARED_DWORDS) {
        return ADRENO_IR3_SPIRV_BAD_ARGUMENT;
    }
    if (instruction_count > ADRENO_IR3_SPIRV_MAX_INSTRUCTIONS) {
        return ADRENO_IR3_SPIRV_TOO_LARGE;
    }

    Builder builder = { .next_id = ID_LABEL + 1 };
    Words module = {0};
    out->fault_status = ADRENO_IR3_RUNNING;
    out->fault_index = instruction_count;
    for (size_t i = 0; i < instruction_count; i++) {
        uint64_t word = read_le64(code_le + 8 * i);
        Decoded decoded = {0};
        AdrenoIR3Status status = decode(word, constant_count, shared_count, &decoded);
        if (status != ADRENO_IR3_RUNNING) {
            out->fault_status = status;
            out->fault_index = i;
            out->fault_instruction = word;
            break;
        }
        /* Validate every repeat component before emitting any part of it. */
        emit_decoded(&builder, &decoded, out->written_gpr_mask);
        out->accepted_prefix_instructions++;
    }
    if (out->accepted_prefix_instructions) {
        module_prefix(&module, builder.next_id);
        append(&module, builder.constants.data, builder.constants.count);
        EMIT(&module, OP_VARIABLE, ID_BLOCK_POINTER, ID_BUFFER, 12);
        EMIT(&module, OP_FUNCTION, ID_VOID, ID_MAIN, 0, ID_FUNCTION_TYPE);
        EMIT(&module, OP_LABEL, ID_LABEL);
        append(&module, builder.body.data, builder.body.count);
        instruction(&module, OP_RETURN, NULL, 0);
        instruction(&module, OP_FUNCTION_END, NULL, 0);
    }
    bool failed = builder.failed || builder.constants.failed ||
                  builder.body.failed || module.failed;
    free(builder.pool);
    free(builder.constants.data);
    free(builder.body.data);
    if (failed) {
        free(module.data);
        memset(out, 0, sizeof(*out));
        return ADRENO_IR3_SPIRV_NO_MEMORY;
    }
    out->words = module.data;
    out->word_count = module.count;
    return ADRENO_IR3_SPIRV_OK;
}

void adreno_ir3_spirv_destroy(AdrenoIR3SpirvProgram *program)
{
    if (program) {
        free(program->words);
        memset(program, 0, sizeof(*program));
    }
}
