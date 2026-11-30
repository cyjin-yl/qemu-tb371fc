/* SPDX-License-Identifier: MIT */
#ifndef HW_QCOM_ADRENO_IR3_SPIRV_H
#define HW_QCOM_ADRENO_IR3_SPIRV_H

#include "hw/display/qcom-adreno-ir3.h"

/* A bounded compiler, independent of a Vulkan implementation or session. */
#define ADRENO_IR3_SPIRV_MAX_INSTRUCTIONS 256
#define ADRENO_IR3_SPIRV_CONSTANT_BASE 224
#define ADRENO_IR3_SPIRV_MAX_CONSTANTS 2048

typedef enum AdrenoIR3SpirvCompileStatus {
    ADRENO_IR3_SPIRV_OK,
    ADRENO_IR3_SPIRV_BAD_ARGUMENT,
    ADRENO_IR3_SPIRV_TOO_LARGE,
    ADRENO_IR3_SPIRV_NO_MEMORY,
} AdrenoIR3SpirvCompileStatus;

typedef struct AdrenoIR3SpirvProgram {
    uint32_t *words;
    size_t word_count;
    size_t accepted_prefix_instructions;
    AdrenoIR3Status fault_status;
    size_t fault_index;
    uint64_t fault_instruction;
    uint32_t written_gpr_mask[ADRENO_IR3_GPRS / 32];
} AdrenoIR3SpirvProgram;

/*
 * Compile a straight-line prefix of native little-endian A6xx IR3 words.
 * Supported forms are full 32-bit integer MOV/COV, ADD.U/ADD.S, and XOR.B,
 * with direct GPR, shared-register, constant, or integer-immediate sources.
 * No address/predicate/half register, relative access, saturation, memory,
 * branch, texture, or atomic operation is translated.
 *
 * The SPIR-V 1.3 compute entry is "main", LocalSize=(1,1,1). The owner must
 * dispatch exactly one invocation. Set 0 / binding 0 is a uint32_t storage
 * buffer: [0,192) holds r[], [192,224) is the read-only shared register file,
 * and [224,224+constant_count) is the read-only constant file. Only [0,192)
 * can be written. All runtime source values are loaded from this buffer;
 * only immediate values encoded in the guest instructions become constants.
 * Earlier memory operations and dependencies must be complete before entry.
 *
 * OK reports a completed compilation, not support for every input word.
 * On an unsupported/malformed word k, the result still contains the exact
 * executable prefix [0,k), plus its fault and relative index k. A repeat is
 * preflighted as a whole: none of a faulting instruction is in that prefix.
 * When all input words are supported, fault_status is RUNNING, fault_index
 * is instruction_count, and fault_instruction is zero. An empty prefix has
 * words == NULL and word_count == 0. No guest execution or state commit is
 * performed by this API. The owner commits a prefix only after a successful
 * GPU submission, fence wait, and visibility barrier; it then processes the
 * recorded next boundary without claiming the whole shader completed.
 *
 * out must be fresh or previously destroyed. On a compiler error it is
 * cleared, and no program may be submitted. Caller owns words until destroy.
 */
AdrenoIR3SpirvCompileStatus adreno_ir3_spirv_compile(
    const uint8_t *code_le, size_t instruction_count,
    size_t constant_count, size_t shared_count, AdrenoIR3SpirvProgram *out);

void adreno_ir3_spirv_destroy(AdrenoIR3SpirvProgram *program);

#endif
