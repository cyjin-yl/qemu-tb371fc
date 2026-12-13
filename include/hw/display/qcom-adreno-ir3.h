/* SPDX-License-Identifier: MIT */
#ifndef HW_QCOM_ADRENO_IR3_H
#define HW_QCOM_ADRENO_IR3_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* A6xx per-fiber registers and the r48-r55 wave-shared register bank. */
#define ADRENO_IR3_GPRS 192
#define ADRENO_IR3_SHARED_BASE 192
#define ADRENO_IR3_SHARED_DWORDS 32

typedef enum AdrenoIR3Status {
    ADRENO_IR3_RUNNING,
    ADRENO_IR3_END,
    ADRENO_IR3_UNSUPPORTED,
    ADRENO_IR3_BAD_ENCODING,
    ADRENO_IR3_BAD_REGISTER,
    ADRENO_IR3_BAD_CONSTANT,
    ADRENO_IR3_BAD_BRANCH,
    ADRENO_IR3_NUMERIC_RANGE,
    ADRENO_IR3_BUDGET,
    ADRENO_IR3_BAD_MEMORY,
    ADRENO_IR3_WAIT_BARRIER,
    ADRENO_IR3_GLOBAL_FAULT,
    ADRENO_IR3_BACKEND_FAULT,
    ADRENO_IR3_WAIT_SCALAR,
} AdrenoIR3Status;

typedef struct AdrenoIR3GlobalOps {
    /* GPU virtual addresses; the owner performs translation and permissions. */
    bool (*read)(void *opaque, uint64_t va, void *data, size_t bytes);
    /*
     * Report the actual committed prefix, including on failure. A successful
     * transaction must report bytes_completed == bytes. No alignment or read
     * permission is implied by a store, and the core does not roll back DMA.
     */
    bool (*write)(void *opaque, uint64_t va, const void *data, size_t bytes,
                  size_t *bytes_completed);
} AdrenoIR3GlobalOps;

typedef struct AdrenoIR3IboOps {
    /*
     * Resolve a bindless, untyped buffer store through a real descriptor.
     * byte_offset and bytes are instruction-sized, not descriptor texels.
     * On success address is the GPU VA to pass to global_ops.write. On
     * failure it identifies the failed descriptor/data access, with write
     * distinguishing descriptor reads from output writes. No data is written
     * by this callback; descriptor translation/permissions belong to its owner.
     */
    AdrenoIR3Status (*resolve_store)(void *opaque, unsigned base_slot,
        unsigned descriptor_index, uint64_t byte_offset, size_t bytes,
        uint64_t *address, bool *write);
    /*
     * Optional bindless buffer load resolver. Both descriptor and payload
     * access are reads. It resolves a plain R32_UINT view; the core supplies
     * the U16/U32 instruction's byte offset/size and performs the payload read.
     * The full32 coordinate uses two/four-byte instruction units independent
     * of the R32 descriptor texels. Only a complete payload read commits GPRs.
     * No payload is read here. Failure address identifies the descriptor or
     * data request, not a fabricated byte prefix. Missing callback is a fault.
     * Existing store-only owners do not gain load support implicitly.
     */
    AdrenoIR3Status (*resolve_load)(void *opaque, unsigned base_slot,
        unsigned descriptor_index, uint64_t byte_offset, size_t bytes,
        uint64_t *address);
} AdrenoIR3IboOps;

/* One linked scalar varying at the three vertices of the current triangle. */
typedef struct AdrenoIR3Varying {
    uint32_t vertex[3]; /* IEEE binary32 VS outputs, before interpolation. */
} AdrenoIR3Varying;

typedef enum AdrenoIR3TexOp {
    ADRENO_IR3_TEX_ISAM = 0,
    ADRENO_IR3_TEX_SAM = 3,
    ADRENO_IR3_TEX_SAML = 5,
    ADRENO_IR3_TEX_GETSIZE = 10,
} AdrenoIR3TexOp;

typedef struct AdrenoIR3TexOps {
    /*
     * Optional direct 2D texture callback (NULL by default so strict negative
     * tests reject cat5). Reads descriptors & texels through owner's GPU-VA
     * SMMU policy and returns 4 RGBA components (binary32 float or u32/s32).
     */
    AdrenoIR3Status (*sample)(void *opaque, AdrenoIR3TexOp op,
                              unsigned tex_id, unsigned samp_id,
                              unsigned dst_type,
                              uint32_t coord0, uint32_t coord1,
                              uint32_t lod_or_layer,
                              uint32_t out_rgba[4]);
    /* Optional A6xx bindless texture callback (SP_BINDLESS_BASE[base_slot]). */
    AdrenoIR3Status (*sample_bindless)(void *opaque, AdrenoIR3TexOp op,
                                       unsigned base_slot,
                                       unsigned tex_idx, unsigned samp_idx,
                                       unsigned dst_type,
                                       uint32_t coord0, uint32_t coord1,
                                       uint32_t lod_or_layer,
                                       uint32_t out_rgba[4]);
} AdrenoIR3TexOps;

typedef struct AdrenoIR3State {
    uint32_t r[ADRENO_IR3_GPRS];
    uint16_t h[ADRENO_IR3_GPRS]; /* Used only with merged_regs == false. */
    uint16_t address[2];
    uint8_t predicate[4];
    const uint32_t *constants;
    size_t constant_dwords;
    /* NULL: all supplied DWORDs are valid; otherwise one validity byte each. */
    const uint8_t *constant_valid;
    const AdrenoIR3Varying *varyings;
    const uint8_t *varying_valid;
    size_t varying_count;
    bool varying_inputs_released;
    uint64_t varying_components_read;
    /* Per-wave bank; per-fiber steps may read it but cannot write it directly. */
    const uint32_t *shared_registers;
    size_t shared_register_dwords;
    uint8_t *local_memory;      /* Caller-owned workgroup storage, byte addressed. */
    size_t local_bytes;
    uint32_t local_access_limit; /* From SP_CS_CTRL_REG1; zero means strict bounds. */
    struct AdrenoIR3State *workgroup;
    size_t workgroup_fibers;
    uint64_t barrier_pc;
    uint64_t barrier_generation;
    uint64_t local_store_instructions;
    uint64_t local_bytes_written;
    uint64_t local_redirected_stores;
    const AdrenoIR3GlobalOps *global_ops;
    void *global_opaque;
    const AdrenoIR3IboOps *ibo_ops;
    void *ibo_opaque;
    const AdrenoIR3TexOps *tex_ops;
    void *tex_opaque;
    uint64_t tex_instructions;
    uint64_t global_load_instructions, global_store_instructions;
    uint64_t global_bytes_read, global_bytes_written;
    uint64_t global_fault_address;
    size_t global_fault_bytes_completed;
    bool global_fault_write;
    uint64_t pc;                /* Instruction index, not byte offset. */
    uint64_t executed;
    uint64_t fault_instruction;
    AdrenoIR3Status status;
    bool merged_regs;
    bool enable_cat4_sfu;
    bool enable_cat0_kill;
    bool enable_cat5_bindless;
    bool enable_scalar_alu;
    uint64_t scalar_instruction;
    bool killed;
    /* Per-fiber scalar limits; shared and special registers are separate. */
    unsigned full_reg_count, half_reg_count;
} AdrenoIR3State;

void adreno_ir3_init(AdrenoIR3State *s, const uint32_t *constants,
                     size_t constant_dwords, bool merged_regs);
void adreno_ir3_set_cat4_sfu(AdrenoIR3State *s, bool enabled);
void adreno_ir3_set_cat0_kill(AdrenoIR3State *s, bool enabled);
void adreno_ir3_set_cat5_bindless(AdrenoIR3State *s, bool enabled);
/* Enable rendezvous, not per-fiber shared writes. See release_scalar(). */
void adreno_ir3_set_scalar_alu(AdrenoIR3State *s, bool enabled);
/*
 * SP_*_CTRL_REG0 footprints count vec4 registers, not last register indices.
 * Configure before execution and before writing VFD/system inputs through
 * adreno_ir3_reg_write(). Merged half registers use twice the full scalar
 * capacity; half_vec4 is ignored in that mode. Shared r48-r55 and a0/p0 do
 * not consume this per-fiber allocation. Limits above the implemented GPR
 * range fail without changing state. init() preserves the full standalone
 * capacity until the owner explicitly supplies the hardware configuration.
 */
bool adreno_ir3_configure_registers(AdrenoIR3State *s, unsigned full_vec4,
                                   unsigned half_vec4);
/*
 * Bind linked VS outputs for full-precision BARY.F. The caller owns the arrays.
 * BARY.F source 2 selects a full-register I/J pair: weights of vertices 1/2;
 * vertex 0 has weight 1-I-J. For smooth interpolation the rasterizer supplies
 * normalized perspective-correct weights, so this core does not divide by W.
 * NULL validity means every bound slot is initialized. This binding supplies
 * values, never precomputed fragment colors. Bind before executing the fiber.
 * Current scope excludes half BARY.F, FLAT.B, dynamic input-slot addressing,
 * source-pair repeat, and dummy release reads without linked varying storage.
 */
bool adreno_ir3_bind_varyings(AdrenoIR3State *s,
                              const AdrenoIR3Varying *varyings,
                              const uint8_t *valid, size_t count);

/* Bind every initialized fiber before execution; a subset cannot release bar. */
bool adreno_ir3_bind_workgroup(AdrenoIR3State *fibers, size_t count,
                               uint8_t *local_memory, size_t local_bytes);
/* Current scope: CONSTANTRAMMODE=0 and documented A6xx shared-size addressing. */
bool adreno_ir3_configure_shared(AdrenoIR3State *fiber, uint32_t sp_cs_ctrl_reg1);
/* Returns false until every bound fiber reaches the same barrier generation. */
bool adreno_ir3_release_barrier(AdrenoIR3State *fiber);
/*
 * A single THREAD64 wave only, with all bound fibers waiting at the same
 * full32 integer cat2 shared-register instruction. Inputs must be shared,
 * constant or immediate; no relative addressing or vector-to-scalar moves.
 * Evaluate once against a staged bank, then commit and advance every fiber.
 * Failure changes no bank, register, PC or execution counter. The owner must
 * reject partial/divergent rendezvous (not all bound active fibers arrived)
 * and account for count logical instructions. A wave may contain 1..64 fibers.
 */
AdrenoIR3Status adreno_ir3_release_scalar(AdrenoIR3State *fibers, size_t count,
    uint32_t *shared_registers, size_t shared_dwords);
bool adreno_ir3_reg_read(const AdrenoIR3State *s, unsigned reg,
                         bool half, uint32_t *value);
bool adreno_ir3_reg_write(AdrenoIR3State *s, unsigned reg,
                          bool half, uint32_t value);
AdrenoIR3Status adreno_ir3_step(AdrenoIR3State *s, uint64_t instruction,
                               size_t instruction_count);
AdrenoIR3Status adreno_ir3_run(AdrenoIR3State *s, const uint8_t *code_le,
                              size_t code_bytes, uint64_t instruction_budget);
const char *adreno_ir3_status_name(AdrenoIR3Status status);

/*
 * Normal cat3 SEL.B16 selects raw half bits using a nonzero half condition.
 * All three sources and the destination must be ordinary half GPRs, without
 * SAT, DST_CONV, modifiers or non-GPR modes. LAST and repeat/SRC_R are accepted
 * within the ordinary bank. Both arms are read; per-operand allocation checks,
 * merged-half preservation and the existing staged instruction commit apply.
 *
 * Full-source MULL.U multiplies the low 16 bits of each input. Normal cat3
 * MADSH.M16 adds src3 to the low16(src1) * high16(src2) product shifted by 16,
 * retaining the low 32 bits. Its new subset requires ordinary full GPRs,
 * no SAT/DST_CONV/modifiers, and repeat spans inside ordinary GPRs. Existing
 * per-operand allocation checks and staged commit remain in use; LAST is only
 * a hint. Other modes and special/shared operands are refused.
 * Existing MULL half-result conversion and scalar scheduling are unchanged.
 *
 * Alternate cat3 SHRM/SHLM/SHRG/SHLG/ANDG support ordinary full32 GPRs
 * for all three sources and the destination, including LAST and repeat/SRC_R
 * within that bank. Shifts use the low five bits; ANDG uses the complete mask.
 * Half, DST_CONV, source modifiers, non-GPR and special/shared forms remain
 * unsupported. These opcodes use the separate bit13 alternate encoding.
 *
 * CLZ.S supports ordinary full32 GPR inputs and outputs, including LAST and
 * repeat/SRC_R within the ordinary bank. Zero and -1 return UINT32_MAX;
 * other inputs count leading bits equal to the sign bit. Half, DST_CONV,
 * source modifiers, constant/immediate/relative and special/shared forms
 * remain unsupported, before any scalar request or register commit.
 *
 * COV.u8s16/u8s32 sign-extends the low source byte. Normal ordinary-GPR
 * form uses a half source and half/full destination, with LAST/repeat/SRC_R.
 * Its canonical immediate form accepts only 0..255, with repeat/SRC_R,
 * destination-relative and rounding fields zero, and an ordinary destination.
 * Constant, relative and special/shared-register forms of those two pairs
 * remain unsupported. Existing conversion forms are unchanged.
 *
 * Synchronous per-fiber cat0/1/2/3 execution and 32-bit STL/LDL with actual A6xx
 * encodings, plus A6xx LDG/STG and LDG.A/STG.A through global_ops (1..4
 * components; 16/32-bit loads and 8/16/32-bit stores). Bindless immediate-index
 * STIB.B untyped 1D U16/U32 stores resolve through ibo_ops and use the same
 * real global write callback. U16 reads ordinary half GPRs and uses two-byte
 * coordinate units; U32 keeps its existing full/shared sources and four-byte
 * units. Coordinates are full32 for both. The complete payload is checked
 * before descriptor access, but a later DMA fault retains its actual byte
 * prefix without halfword rounding or rollback. Typed/image, indirect-index
 * and immediate-offset
 * STIB forms remain unsupported. Immediate-index LDIB.B untyped 1D U16/U32
 * uses the existing plain R32 load view. It captures the full coordinate and
 * checks the complete ordinary half/full destination footprint before DMA.
 * One whole payload read precedes all GPR writes; failed reads have no exact
 * read-prefix count and commit no destinations. U8/U8_32 load extension
 * remains unsupported. BAR.G yields
 * until all explicitly bound workgroup fibers arrive; the caller drives this
 * single-threaded scheduler interface. No other atomic forms, texture operations,
 * arbitrary shared-register writes, rasterization or draw completion is
 * supplied here. Supported scalar cat2 operations yield WAIT_SCALAR without
 * advancing; only the explicitly bound single-wave owner can release them.
 * STL validates its whole vector before writing caller-owned local storage.
 * LDL.{f32,u32,s32} reads 1..4 raw DWORDs from that storage using a signed
 * byte offset. It checks the whole destination footprint and memory range
 * before committing registers, including when its destination aliases the
 * address. It performs no global DMA and leaves local memory unchanged.
 * Local ATOMIC.ADD.untyped.1d.u32.1 accepts two ordinary full GPR sources
 * and one ordinary full GPR destination. It validates the entire DWORD
 * against backing storage and any configured limit, without redirecting an
 * out-of-limit address. It returns the old bits and stores the uint32 sum;
 * aliases use the original address/addend. One synchronous interpreter step
 * owns the RMW; this adds no parallel-host or physical-SP atomicity claim,
 * global DMA, scheduler state, or store counters. Preflight failure changes
 * neither local bytes nor registers; earlier committed instructions remain.
 * Global stores retain real DMA side effects on failure. Failed global loads
 * leave all destination registers unchanged; global_fault_address identifies
 * the requested load start or the first byte after a committed store prefix.
 * Floating ALU operands/results are currently limited to finite normal
 * numbers and signed zero. Unimplemented forms stop at the offending PC;
 * a failed instruction commits no register or control-flow changes.
 */
#endif
