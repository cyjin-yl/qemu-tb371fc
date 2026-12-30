/* SPDX-License-Identifier: MIT */
#ifndef HW_QCOM_ADRENO_SP_H
#define HW_QCOM_ADRENO_SP_H

#include "hw/display/qcom-adreno-ir3.h"

enum AdrenoSPRegister {
    ADRENO_SP_CS_CTRL0 = 0xa9b0,
    ADRENO_SP_CS_CTRL1 = 0xa9b1,
    ADRENO_SP_CS_FIRST_EXEC = 0xa9b3,
    ADRENO_SP_CS_OBJ_START = 0xa9b4,
    ADRENO_SP_CS_CONFIG = 0xa9bb,
    ADRENO_SP_CS_INSTRLEN = 0xa9bc,
    ADRENO_SP_CS_SAMPLER_BASE = 0xa9e2,
    ADRENO_SP_CS_TEXMEMOBJ_BASE = 0xa9e6,
    ADRENO_SP_CS_BINDLESS_BASE = 0xa9e8,
    ADRENO_SP_HLSQ_CS_BINDLESS_BASE = 0xb9c0, /* A6xx mirror of the above. */
    ADRENO_SP_HLSQ_CS_CNTL = 0xb987,
    ADRENO_SP_HLSQ_NDRANGE0 = 0xb990,
    ADRENO_SP_HLSQ_CS_CNTL0 = 0xb997,
    ADRENO_SP_HLSQ_CS_CNTL1 = 0xb998,
    ADRENO_SP_HLSQ_GROUP_X = 0xb999,
};

/* HLSQ_SHARED_CONSTS reserves c504..c511, DWORDs 2016..2047. */
#define ADRENO_SP_SHARED_CONST_BASE_DWORD 2016
#define ADRENO_SP_SHARED_CONST_DWORDS 32

typedef enum AdrenoSPStatus {
    ADRENO_SP_COMPLETE,
    ADRENO_SP_BAD_ARGUMENT,
    ADRENO_SP_REGISTER_FAULT,
    ADRENO_SP_BAD_CONFIG,
    ADRENO_SP_UNSUPPORTED_CONFIG,
    ADRENO_SP_RESOURCE_LIMIT,
    ADRENO_SP_SHADER_FETCH_FAULT,
    ADRENO_SP_STORAGE_FAULT,
    ADRENO_SP_IR3_FAULT,
    ADRENO_SP_BARRIER_FAULT,
    ADRENO_SP_BACKEND_FAULT,
} AdrenoSPStatus;

typedef enum AdrenoSPAccessIntent {
    ADRENO_SP_SHADER_FETCH,
    ADRENO_SP_DATA_READ,
    ADRENO_SP_DATA_WRITE,
} AdrenoSPAccessIntent;

enum AdrenoSPCheckedPermission {
    ADRENO_SP_CHECKED_READ = 1,
    ADRENO_SP_CHECKED_EXECUTE = 2,
    ADRENO_SP_CHECKED_WRITE = 4,
};

typedef struct AdrenoSPConfig {
    uint64_t shader_va;
    size_t shader_bytes;
    uint32_t local_size[3], global_size[3], global_offset[3], group_count[3];
    uint32_t local_invocations, shared_bytes, constant_dwords;
    uint32_t sp_ctrl0, sp_ctrl1, sp_config, hlsq_ctrl, hlsq_ctrl1;
    uint8_t dimensions;
    uint8_t group_id_reg, group_size_reg, group_offset_reg;
    uint8_t local_id_reg, linear_local_id_reg;
    bool merged_regs;
    /* HLSQ_SHARED_CONSTS maps c504..c511 to shared constant storage. */
    bool shared_consts;
    uint64_t workgroups, invocations;
} AdrenoSPConfig;

typedef struct AdrenoSPGroupStorage {
    /* All storage is caller-owned and remains valid until finish_workgroup. */
    AdrenoIR3State *fibers;
    size_t fiber_capacity;
    uint8_t *local_memory;
    size_t local_capacity;
    /* HLSQ input bank shared by every invocation in the group. */
    uint32_t *shared_registers;
    size_t shared_register_capacity;
    const uint32_t *constants;
    size_t constant_dwords;
    /* NULL: every constant above was loaded; otherwise one byte for each. */
    const uint8_t *constant_valid;
    AdrenoIR3HalfConstants half_constants;
} AdrenoSPGroupStorage;

struct AdrenoSPResult;

typedef struct AdrenoSPOps {
    /* Register offsets are DWORD indices, not byte addresses. */
    bool (*read_reg)(void *opaque, uint32_t reg, uint32_t *value);
    /*
     * Optional: true when HLSQ_SHARED_CONSTS.ENABLE maps c504..c511 to the
     * shared constant pool that CP_LOAD_STATE6_FRAG ST6_UBO/ST6_UAV, SB6_UAV
     * fills. NULL means the feature is disabled.
     */
    bool (*shared_consts_enabled)(void *opaque);
    /*
     * Must translate the guest GPU VA and enforce the real DMA read policy.
     * SHADER_FETCH is an intent, not proof of an XN check. Report only checks
     * actually performed. READ is required; EXECUTE remains separately visible.
     */
    bool (*read_gpu)(void *opaque, uint64_t gpu_va, void *data, size_t bytes,
                     AdrenoSPAccessIntent intent, uint32_t *checked_permissions);
    /*
     * Byte-addressed GPU VA writes, including unaligned/8/16-bit stores.
     * Enforce real DMA write permissions without read-modify-write. Return
     * the exact committed prefix on failure; it must not be rolled back.
     * Missing support faults at STG, without affecting shaders that do not
     * store globally. Report CHECKED_WRITE only when actually checked.
     */
    bool (*write_gpu)(void *opaque, uint64_t gpu_va, const void *data, size_t bytes,
                      AdrenoSPAccessIntent intent, uint32_t *checked_permissions,
                      size_t *bytes_completed);
    /*
     * Provides persistent per-workgroup storage, with explicit capacity.
     * No mapping from workgroups to physical SP cores is assumed by this core.
     * Existing local RAM and r/h registers are retained, then system inputs are
     * populated. The owner initializes fresh storage and determines its lifetime.
     */
    bool (*acquire_workgroup)(void *opaque, const AdrenoSPConfig *config,
                              const uint32_t group[3], AdrenoSPGroupStorage *out);
    /* Paired with every successful acquire, including faults and partial writes. */
    void (*finish_workgroup)(void *opaque, const uint32_t group[3],
                             const AdrenoSPGroupStorage *storage, bool completed);
    /*
     * Optional strict executor. NULL selects the native CPU implementation.
     * A selected external executor must never fall back silently. Memory
     * callbacks installed in each fiber remain authoritative for guest DMA.
     */
    AdrenoSPStatus (*execute_workgroup)(void *opaque,
        const AdrenoSPConfig *config, AdrenoSPGroupStorage *storage,
        const uint8_t *shader, uint64_t *budget, struct AdrenoSPResult *result);
    /*
     * Native HLSQ constant storage, indexed by CP_LOAD_STATE6 state block
     * (8 = VS, 12 = FS, 13 = CS). Each validity byte describes one initialized DWORD;
     * uninitialized holes must never become implicit zero constants. Storage
     * remains owned by the device and stable for the synchronous draw.
     */
    bool (*shader_constants)(void *opaque, unsigned state_block,
        const uint32_t **values, const uint8_t **valid, size_t *capacity);
    /*
     * Optional parallel work dispatcher (NULL runs sequentially on the caller).
     * Must invoke fn(ctx, i) for every i in [0, count) and join before returning.
     * Workers only call probe_ram. Ordinary GPU callbacks stay on the caller.
     */
    void (*parallel_for)(void *opaque, unsigned count,
                         void (*fn)(void *ctx, unsigned index), void *ctx);
    /*
     * Optional, side-effect-free 4 KiB RAM lookup. Storage stays stable until
     * the caller commits the batch. Return NULL for anything requiring real
     * DMA. Report the backing pages of translation tables in tables[] so a
     * render target cannot silently modify a later translation.
     */
    uint8_t *(*probe_ram)(void *opaque, uint64_t page, bool write,
                          const uint8_t *tables[4]);
    /* Called on the submitting thread for every successful write probe. */
    void (*release_ram)(void *opaque, uint8_t *host, bool committed);
} AdrenoSPOps;

typedef struct AdrenoSPLimits {
    size_t max_shader_bytes;
    uint64_t max_workgroups;
    uint64_t max_invocations;
    uint64_t instruction_budget;
    /* Permit uniform scalar issue across a whole group on G6. */
    bool group_scalar;
} AdrenoSPLimits;

#define ADRENO_SP_DEFAULT_LIMITS \
    { 1024 * 1024, 4096, 1024 * 1024, 10000000, false }

typedef struct AdrenoSPResult {
    AdrenoSPStatus status;
    AdrenoSPConfig config;
    uint32_t fault_register;
    uint64_t fault_address, fault_pc, fault_instruction;
    uint32_t fault_group[3], fault_fiber;
    AdrenoIR3Status ir3_status;
    uint64_t groups_started, groups_completed;
    uint64_t invocations_started, invocations_completed;
    uint64_t instructions, barriers, local_stores, local_bytes_written;
    uint64_t scalar_instructions; /* One committed issue per supported wave. */
    uint64_t local_redirected_stores;
    uint64_t global_loads, global_stores, global_bytes_read, global_bytes_written;
    uint64_t texture_samples, texture_bytes_read;
    size_t fault_bytes_completed;
    bool fault_write;
    uint32_t shader_permissions_checked;
} AdrenoSPResult;

/*
 * Synchronous compute only. The device validates EVENT/START/HLSQ/PC ordering
 * before calling this function and owns subsequent interrupt/event delivery.
 * COMPLETE requires every invocation to reach END. Unsupported instructions,
 * divergent barriers, DMA faults and exhausted budgets never report completion.
 * No firmware files, PIL authentication or SETSECURE policy are handled here.
 * Shared writes require converged scalar issue with scalar-thread mode off.
 * A single THREAD64 wave is the default. G6 can opt into whole-group
 * rendezvous for the integer cat1 and cat2 subset in adreno_ir3_release_scalar.
 * Other shared writes fail explicitly; this is not a general SIMT scheduler.
 * LDIB and STIB support immediate bindless 1D U16/U32 access through plain R16/R32_UINT
 * BUFFER descriptors; descriptor/data reads and writes use the owner's DMA.
 * CTRL0 full/half vec4 footprints constrain every fiber and its system inputs;
 * merged half-register capacity derives from the full footprint.
 */
AdrenoSPStatus adreno_sp_compute_dispatch(const AdrenoSPOps *ops, void *opaque,
                                           const AdrenoSPLimits *limits,
                                           AdrenoSPResult *result);
const char *adreno_sp_status_name(AdrenoSPStatus status);

#endif
