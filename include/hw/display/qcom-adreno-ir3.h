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
    ADRENO_IR3_WAIT_QUAD,       /* A derivative, see adreno_ir3_release_quad(). */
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

typedef enum AdrenoIR3ImageOp {
    ADRENO_IR3_IMAGE_LOAD,
    ADRENO_IR3_IMAGE_STORE,
    ADRENO_IR3_IMAGE_SIZE,
} AdrenoIR3ImageOp;

typedef struct AdrenoIR3IboOps {
    /*
     * Resolve a bindless, untyped buffer access through a real descriptor.
     * byte_offset and bytes are instruction-sized, not descriptor texels;
     * component_bytes is the size of one loaded or stored component.
     * On success address is the GPU VA to pass to global_ops. On failure it
     * identifies the failed descriptor/data access, with data_access
     * distinguishing descriptor reads from the buffer itself. No data moves
     * in this callback; descriptor translation/permissions belong to its owner.
     */
    AdrenoIR3Status (*resolve)(void *opaque, unsigned base_slot,
        unsigned descriptor_index, uint64_t byte_offset,
        size_t component_bytes, size_t bytes,
        uint64_t *address, bool *data_access);
    /*
     * Optional A6xx bindless typed image access (LDIB.B.typed / STIB.B.typed)
     * and RESINFO.B. NULL fails closed with ADRENO_IR3_UNSUPPORTED.
     */
    AdrenoIR3Status (*image_access)(void *opaque, AdrenoIR3ImageOp op,
        unsigned base_slot, unsigned descriptor_index,
        unsigned dims, unsigned type, unsigned count,
        const uint32_t coord[3], uint32_t data[4], uint64_t *fault_address,
        size_t *bytes_completed, bool *fault_write, size_t *bytes_transferred);
} AdrenoIR3IboOps;

/* What SHPS, GETONE and SHPE do. The hardware runs a preamble once, before the waves. */
typedef enum AdrenoIR3PreambleMode {
    ADRENO_IR3_PREAMBLE_NONE,   /* No owner said: refuse. */
    ADRENO_IR3_PREAMBLE_RUN,    /* One fiber runs it; SHPE ends the program. */
    ADRENO_IR3_PREAMBLE_SKIP,   /* It has run: SHPS jumps to its target. */
} AdrenoIR3PreambleMode;

typedef struct AdrenoIR3Preamble {
    AdrenoIR3PreambleMode mode;
    /* The constant file of this stage, which LDC.K writes (mode RUN only). */
    uint32_t *constants;
    uint8_t *constant_valid;
    size_t constant_dwords;
    /* r48.x to r55.w, in a preamble or with uniform_shared. */
    uint32_t shared[ADRENO_IR3_SHARED_DWORDS];
    /* GPU VA of a bindless UBO and its bytes, for LDC and LDC.K in any mode. */
    AdrenoIR3Status (*resolve_ubo)(void *opaque, unsigned base_slot,
                                   unsigned index, uint64_t *va, uint64_t *bytes);
    void *opaque;
} AdrenoIR3Preamble;

/* One linked scalar varying at the three vertices of the current triangle. */
typedef struct AdrenoIR3Varying {
    uint32_t vertex[3]; /* IEEE binary32 VS outputs, before interpolation. */
} AdrenoIR3Varying;

typedef enum AdrenoIR3TexOp {
    ADRENO_IR3_TEX_ISAM = 0,
    ADRENO_IR3_TEX_ISAML = 1, /* lod_or_layer is the level, an integer */
    ADRENO_IR3_TEX_SAM = 3,
    ADRENO_IR3_TEX_SAMB = 4, /* lod_or_layer is the bias */
    ADRENO_IR3_TEX_SAML = 5,
    ADRENO_IR3_TEX_GETSIZE = 10,
    ADRENO_IR3_TEX_GETINFO = 13, /* only .z: the last level's number */
    /* Not an opcode: SAM with .3d, the third coordinate instead of the LOD. */
    ADRENO_IR3_TEX_SAM_3D = 32,
} AdrenoIR3TexOp;

/*
 * GRADIENT is du/dx, dv/dx, du/dy and dv/dy of the two coordinates, or NULL. A
 * callback that needs it for the LOD of SAM or SAMB returns WAIT_QUAD when it
 * is NULL, and is called again with it by adreno_ir3_release_texture().
 */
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
                              const int32_t offset[2], /* texels, for .o */
                              const float *gradient,
                              uint32_t out_rgba[4]);
    /* Optional A6xx bindless texture callback (SP_BINDLESS_BASE[base_slot]). */
    AdrenoIR3Status (*sample_bindless)(void *opaque, AdrenoIR3TexOp op,
                                       unsigned base_slot,
                                       unsigned tex_idx, unsigned samp_idx,
                                       unsigned dst_type,
                                       uint32_t coord0, uint32_t coord1,
                                       uint32_t lod_or_layer,
                                       const int32_t offset[2],
                                       const float *gradient,
                                       uint32_t out_rgba[4]);
} AdrenoIR3TexOps;

/* SP_MODE_CNTL.CONSTANT_DEMOTION_ENABLE: what a half constant source reads. */
typedef enum AdrenoIR3HalfConstants {
    ADRENO_IR3_HALF_CONST_UNKNOWN,  /* No owner said: refuse. */
    ADRENO_IR3_HALF_CONST_PACKED,   /* hc0.y is the upper half of c0.x. */
    ADRENO_IR3_HALF_CONST_DEMOTED,  /* hc0.y is c0.y, converted to 16 bits. */
} AdrenoIR3HalfConstants;

/* Old values of the registers that the instruction in progress has written. */
typedef struct AdrenoIR3Undo AdrenoIR3Undo;

typedef struct AdrenoIR3Program AdrenoIR3Program;

typedef struct AdrenoIR3State {
    uint32_t r[ADRENO_IR3_GPRS];
    uint16_t h[ADRENO_IR3_GPRS]; /* Used only with merged_regs == false. */
    AdrenoIR3Undo *undo; /* Set only while adreno_ir3_step() runs. */
    /*
     * A lane of an AdrenoIR3Wide: its r0.x there, and the other registers each
     * ADRENO_IR3_WIDE further on. Then r and preamble.shared are not in use.
     */
    uint32_t *wide;
    /* The decoded form of the code that runs, or NULL. */
    const AdrenoIR3Program *program;
    uint16_t address[2];
    uint8_t predicate[4];
    /* PREDT and PREDF: 0 none, 1 run where the mask is set, 2 where it is not. */
    uint8_t predication;
    bool predication_mask;
    const uint32_t *constants;
    size_t constant_dwords;
    /*
     * Optional shared constant window inside the 2048-DWORD constant file.
     * It is readable independently of the ordinary constant_dwords bound.
     */
    size_t shared_const_base;
    size_t shared_const_dwords;
    /* NULL: all supplied DWORDs are valid; otherwise one validity byte each. */
    const uint8_t *constant_valid;
    AdrenoIR3HalfConstants half_constants;
    /*
     * Denormals are zeros, infinities and NaNs exist: what Mesa states for a
     * driver's A6xx (tu_device.cc, shaderDenormFlushToZeroFloat16 and 32,
     * shaderSignedZeroInfNanPreserve). False refuses all of them.
     */
    bool float_ftz;
    AdrenoIR3Preamble preamble;
    const AdrenoIR3Varying *varyings;
    const uint8_t *varying_valid;
    size_t varying_count;
    bool varying_inputs_released;
    uint64_t varying_components_read;
    /* Per-wave bank; per-fiber steps may read it but cannot write it directly. */
    const uint32_t *shared_registers;
    size_t shared_register_dwords;
    /* Instead: preamble.shared is this fiber's copy of wave-uniform values. */
    bool uniform_shared;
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
    const float *gradient; /* Set only while adreno_ir3_release_texture() runs. */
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
    bool group_scalar; /* Whole-group uniform issue, no lane shuffle. */
    uint64_t scalar_instruction;
    bool killed;
    /* The fiber has neighbours: DSXPP, DSYPP and textures with levels stop
     * with WAIT_QUAD. */
    bool enable_quad;
    bool helper; /* It computes for a neighbour only: a kill does not end it. */
    /* Per-fiber scalar limits; shared and special registers are separate. */
    unsigned full_reg_count, half_reg_count;
} AdrenoIR3State;

/*
 * Fibers that run the same program together: an instruction is done for all
 * of them before the next. The registers lie by register, then by lane; the
 * shared ones follow the others.
 */
#define ADRENO_IR3_WIDE 16
typedef struct AdrenoIR3Wide {
    _Alignas(64) uint32_t r[ADRENO_IR3_GPRS + ADRENO_IR3_SHARED_DWORDS][ADRENO_IR3_WIDE];
    AdrenoIR3State lane[ADRENO_IR3_WIDE];
} AdrenoIR3Wide;

void adreno_ir3_init(AdrenoIR3State *s, const uint32_t *constants,
                     size_t constant_dwords, bool merged_regs);
/*
 * Authorize a shared constant window [base, base + dwords) in addition to the
 * ordinary constant_dwords bound. The window must lie inside the 2048-DWORD
 * constant file; an out-of-range request authorizes nothing.
 */
void adreno_ir3_set_shared_constants(AdrenoIR3State *s, size_t base,
                                     size_t dwords);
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
 * The four fibers of a 2x2 quad wait at the same DSXPP.1 or DSYPP.1. lane[i]
 * is the pixel whose x is odd for bit 0 of i, and whose y is for bit 1. Each
 * gets the difference along its own row or column, and goes on. NULL is a
 * pixel that went another way: its neighbour gets 0. The hardware's result
 * for that is not established, and the graphics APIs leave it undefined.
 */
AdrenoIR3Status adreno_ir3_release_quad(AdrenoIR3State *const lane[4]);
/* The waiting instruction is SAM or SAMB, which needs a gradient for its LOD. */
bool adreno_ir3_waits_for_texture(const AdrenoIR3State *s);
/*
 * The same for SAM and SAMB. A lane that is not there, because its pixel took
 * another way, is NULL; a direction without two lanes has the gradient zero.
 */
AdrenoIR3Status adreno_ir3_release_texture(AdrenoIR3State *const lane[4]);
/*
 * Bind linked VS outputs for BARY.F (computed in binary32, then narrowed for
 * a half destination). The caller owns the arrays.
 * BARY.F source 2 selects a full-register I/J pair: weights of vertices 1/2;
 * vertex 0 has weight 1-I-J. For smooth interpolation the rasterizer supplies
 * normalized perspective-correct weights, so this core does not divide by W.
 * NULL validity means every bound slot is initialized. This binding supplies
 * values, never precomputed fragment colors. Bind before executing the fiber.
 * FLAT.B reads vertex 0: the owner of a flat slot puts the provoking vertex's
 * value into all three. Current scope excludes dynamic input-slot addressing,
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
 * A single THREAD64 wave, or all live fibers of an opted-in group, wait at one
 * shared-register instruction. U16/U32 cat1 moves take shared registers,
 * constants, immediates or direct GPRs proven identical across live fibers.
 * Same-width integer cat2 takes shared, constant or immediate sources.
 * Neither uses relative addressing.
 * Evaluate once against a staged bank, then commit and advance live fibers.
 * Failure changes no bank, register, PC or execution counter. The owner must
 * pass the full bound count including END fibers and charge only waiting
 * fibers for the instruction. Groups may have up to 1024
 * fibers. SHFL.XOR needs a single THREAD64 wave and an active partner for
 * each fiber.
 */
AdrenoIR3Status adreno_ir3_release_scalar(AdrenoIR3State *fibers, size_t count,
    uint32_t *shared_registers, size_t shared_dwords);
bool adreno_ir3_reg_read(const AdrenoIR3State *s, unsigned reg,
                         bool half, uint32_t *value);
bool adreno_ir3_reg_write(AdrenoIR3State *s, unsigned reg,
                          bool half, uint32_t value);
AdrenoIR3Status adreno_ir3_step(AdrenoIR3State *s, uint64_t instruction,
                               size_t instruction_count);
/* Both the preamble and the main program still start at PC zero. */
bool adreno_ir3_has_preamble(const uint8_t *code_le, size_t code_bytes);
/*
 * Decode CODE once for many fibers that are configured as S is; each may then
 * have it as its program. The results are the same, only faster. It refers to
 * CODE, and holds the values that the constants of S have now. NULL when S is
 * not of a kind that this is for.
 */
AdrenoIR3Program *adreno_ir3_decode(const AdrenoIR3State *s,
                                    const uint8_t *code_le, size_t code_bytes);
void adreno_ir3_program_free(AdrenoIR3Program *program);
AdrenoIR3Status adreno_ir3_run(AdrenoIR3State *s, const uint8_t *code_le,
                              size_t code_bytes, uint64_t instruction_budget);
/*
 * Run the first COUNT lanes, which have been set up for the same program, to
 * the end. With QUADS each four lanes are those of adreno_ir3_release_quad().
 * A killed lane goes on for its neighbours until all the WANTED ones are
 * killed; its executed is what it was. False when anything stands in the way:
 * a fault, neighbours that take different ways to a derivative, more than
 * BUDGET instructions. Then nothing of the lanes is of use, and the caller
 * runs the fibers by themselves. So this is for programs without stores.
 */
bool adreno_ir3_run_wide(AdrenoIR3Wide *w, unsigned count, bool quads,
                         uint32_t wanted, const uint8_t *code_le,
                         size_t code_bytes, uint64_t budget);
/*
 * The storage buffer that a 64-byte texture descriptor describes: for
 * AdrenoIR3IboOps.resolve. ADDRESS is that of BYTE_OFFSET in it.
 */
AdrenoIR3Status adreno_ir3_buffer_descriptor(const uint8_t raw[64],
    uint64_t byte_offset, size_t component_bytes, size_t bytes,
    uint64_t *address, bool *data_access);
const char *adreno_ir3_status_name(AdrenoIR3Status status);

/*
 * Synchronous per-fiber cat0/1/2/3 execution and 32-bit STL with actual A6xx
 * encodings, plus A6xx LDG/STG and LDG.A/STG.A through global_ops (1..4
 * components; 16/32-bit loads and 8/16/32-bit stores). Bindless immediate-index
 * STIB.B untyped 1D U32 stores resolve through ibo_ops and use the same real
 * global write callback. LDC.K with immediates copies a bindless UBO to the
 * constant file, only in a preamble. Optional image callbacks implement
 * immediate-index 2D typed LDIB/STIB and RESINFO. U8/U8_32 load extension
 * remains unsupported. BAR.G yields
 * until all explicitly bound workgroup fibers arrive; the caller drives this
 * single-threaded scheduler interface. Texture instructions require tex_ops.
 * No atomics, arbitrary shared writes, rasterization or draw completion is
 * supplied here. Supported scalar operations yield WAIT_SCALAR without
 * advancing until the bound owner releases them.
 * STL validates its whole vector before writing caller-owned local storage.
 * Global stores retain real DMA side effects on failure. Failed global loads
 * leave all destination registers unchanged; global_fault_address identifies
 * the requested load start or the first byte after a committed store prefix.
 * Floating ALU operands/results are currently limited to finite normal
 * numbers and signed zero. Unimplemented forms stop at the offending PC;
 * a failed instruction commits no register or control-flow changes.
 */
#endif
