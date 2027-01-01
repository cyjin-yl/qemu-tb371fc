/*
 * Native Adreno A650 command processor front end.
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * Register addresses and packet semantics follow the captured KGSL 4.19
 * driver and Mesa's A6xx register descriptions. The SQE runs guest firmware;
 * this device performs actual ring and memory transactions through the GPU
 * SMMU. It is not a completed graphics pipeline: unsupported pipeline work
 * and secure transfers fault, without emitting a completion or timestamp.
 */
#include "qemu/osdep.h"
#include "qemu/rcu.h"
#include "qemu/thread.h"
#include "qemu/atomic.h"
#include "qapi/error.h"
#include "qemu/bswap.h"
#include "qemu/bitops.h"
#include "qemu/atomic.h"
#include "qemu/error-report.h"
#include "qemu/log.h"
#include "qemu/main-loop.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "migration/vmstate.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-properties.h"
#include "hw/arm/arm-smmuv2.h"
#include "hw/arm/qcom-adreno-a650.h"
#include "hw/arm/qcom-adreno-smmu.h"
#include "hw/arm/qcom-adreno-sqe.h"
#include "hw/display/qcom-adreno-sp.h"
#include "hw/display/qcom-adreno-raster.h"
#include "hw/display/qcom-adreno-a2d.h"
#include "hw/display/qcom-adreno-vulkan.h"
#include "system/address-spaces.h"
#include "system/qtest.h"
#include "system/runstate.h"
#include "trace.h"

#define GPU_REG_COUNT (QCOM_ADRENO_A650_SIZE / 4)
#define SQE_RUN_BUDGET 4096
#define SQE_RUN_DELAY_NS 1000
#define A650_PROTECT_COUNT 48
#define A650_SP_MAX_FIBERS 1024
#define A650_SP_LOCAL_BYTES 32768
#define A650_SP_SHADER_BYTES (1024 * 1024)
/* Model bound covering the HLSQ CONSTLEN field, not a physical SRAM size. */
#define A650_STAGE_CONSTANT_DWORDS 4096

typedef struct AdrenoStageConstants {
    uint32_t value[A650_STAGE_CONSTANT_DWORDS];
    uint8_t valid[A650_STAGE_CONSTANT_DWORDS];
    uint32_t next, remaining;
} AdrenoStageConstants;

enum AdrenoPipelinePhase {
    PIPELINE_IDLE,
    PIPELINE_ARMED,
    PIPELINE_STARTED,
    PIPELINE_HLSQ,
    PIPELINE_COMPLETE,
    PIPELINE_HLSQ_DONE,
    PIPELINE_PC_DONE,
};

enum {
    RBBM_INT_0_CMD = 0x0036,
    RBBM_INT_CLEAR_CMD = 0x0037,
    RBBM_INT_0_MASK = 0x0038,
    RBBM_SW_RESET_CMD = 0x0043,
    RBBM_INT_0_STATUS = 0x0201,
    RBBM_STATUS = 0x0210,
    RBBM_STATUS1 = 0x0211,
    RBBM_STATUS2 = 0x0212,
    RBBM_STATUS3 = 0x0213,
    CP_RB_BASE = 0x0800,
    CP_RB_BASE_HI = 0x0801,
    CP_RB_CNTL = 0x0802,
    CP_RB_RPTR_ADDR = 0x0804,
    CP_RB_RPTR_ADDR_HI = 0x0805,
    CP_RB_RPTR = 0x0806,
    CP_RB_WPTR = 0x0807,
    CP_SQE_CNTL = 0x0808,
    CP_CP2GMU_STATUS = 0x0812,
    CP_HW_FAULT = 0x0821,
    CP_INTERRUPT_STATUS = 0x0823,
    CP_PROTECT_STATUS = 0x0824,
    CP_STATUS_1 = 0x0825,
    CP_SQE_INSTR_BASE = 0x0830,
    CP_SQE_INSTR_BASE_HI = 0x0831,
    CP_MISC_CNTL = 0x0840,
    CP_APRIV_CNTL = 0x0844,
    CP_PROTECT_CNTL = 0x084f,
    CP_PROTECT_REG = 0x0850,
    CP_SCRATCH_REG = 0x0883,
    CP_SQE_STAT_ADDR = 0x0908,
    CP_SQE_STAT_DATA = 0x0909,
    CP_IB1_BASE = 0x0928,
    CP_IB1_BASE_HI = 0x0929,
    CP_IB1_REM_SIZE = 0x092a,
    CP_IB2_BASE = 0x092b,
    CP_IB2_BASE_HI = 0x092c,
    CP_IB2_REM_SIZE = 0x092d,
    CP_ALWAYS_ON_COUNTER_LO = 0x0980,
    CP_ALWAYS_ON_COUNTER_HI = 0x0981,
    PC_DRAW_INITIATOR = 0x9e0b,
    PC_DRAW_CMD = 0x9840,
    PC_DISPATCH_CMD = 0x9841,
    PC_EVENT_CMD = 0x9842,
    PC_MARKER = 0x9880,
    SP_MODE_CNTL = 0xab00,
    HLSQ_LOAD_STATE_GEOM_CMD = 0xb820,
    HLSQ_LOAD_STATE_GEOM_ADDR = 0xb821,
    HLSQ_LOAD_STATE_GEOM_DATA = 0xb823,
    SP_PS_CONFIG = 0xab04,
    SP_PS_TEXMEMOBJ_BASE = 0xa9e4,
    HLSQ_LOAD_STATE_FRAG_CMD = 0xb9a0,
    HLSQ_LOAD_STATE_FRAG_ADDR = 0xb9a1,
    HLSQ_LOAD_STATE_FRAG_DATA = 0xb9a3,
    HLSQ_DRAW_CMD = 0xbb00,
    HLSQ_DISPATCH_CMD = 0xbb01,
    HLSQ_EVENT_CMD = 0xbb02,
    CP_EVENT_START = 0xd600,
    CP_EVENT_END = 0xd601,
    CP_2D_EVENT_START = 0xd700,
    CP_2D_EVENT_END = 0xd701,
    HLSQ_2D_EVENT_CMD = 0xbd80,
    PC_2D_EVENT_CMD = 0x9c00,
    SP_CS_BOOLEAN_CF_MASK = 0xa9b2,
    SP_CS_PVT_MEM_PARAM = 0xa9b6,
    SP_CS_PVT_MEM_BASE = 0xa9b7,
    SP_CS_PVT_MEM_SIZE = 0xa9b9,
    SP_CS_TSIZE = 0xa9ba,
    SP_CS_PVT_MEM_STACK_OFFSET = 0xa9bd,
    SP_CS_USIZE = 0xaa00,
    SP_UPDATE_CNTL = 0xbb08,
    HLSQ_SHARED_CONSTS = 0xbb11,
};

/* Mesa a6xx.xml: one bit per kind of queued CP_LOAD_STATE6 load. */
#define SP_UPDATE_CNTL_MASK 0xfffff
#define SP_UPDATE_CNTL_CS_STATE BIT(5)

#define CP_SQE_ENABLE BIT(0)
#define CP_SQE_HALT BIT(1)
#define CP_RB_NO_UPDATE BIT(27)
#define CP_INT_UCODE_ERROR BIT(1)
#define CP_INT_HW_FAULT BIT(2)
#define CP_INT_PROTECT_ERROR BIT(4)
#define CP_INT_AHB_ERROR BIT(5)
#define RBBM_GBIF_HALT 0x0016
#define RBBM_NC_MODE_CNTL 0x0534
#define UCHE_UNKNOWN_0E12 0x0e12
#define GBIF_HALT 0x3c45
#define RBBM_CP_HW_ERROR BIT(9)
#define RBBM_CP_CACHE_FLUSH_TS BIT(20)
#define CP_INTERRUPT_CMD_MASK 0xe100
#define CP_APRIV_ICACHE BIT(0)
#define CP_APRIV_RBFETCH BIT(1)
#define CP_APRIV_RBPRIVLEVEL BIT(2)
#define CP_APRIV_RBRPWB BIT(3)

/* A6XX_PIPE_REG, Mesa adreno_pipe_regs.xml (DWORDs, not CPU MMIO). */
#define PIPE_EVENT_CMD 0xe7
#define PIPE_EVENT_TS_ADDR 0xe8
#define PIPE_EVENT_TS_CTRL 0xea
#define PIPE_EVENT_TS_DATA 0xeb
#define PIPE_EVENT_TYPE_MASK 3
#define PIPE_EVENT_TS_WRITE BIT(2)
#define PIPE_EVENT_FLUSH_DECR BIT(3)
/* ET01 hypothesis/policy, not a measured hardware encoding. */
#define PIPE_EVENT_TS_DECR BIT(4)
#define CP_SQE_STAT_EVENT_TS 0x2a
#define EVENT_TS_PROFILE_ET01 0x45543031u
#define IB_SUBMIT_PROFILE_IB01 0x49423031u
#define PIPE_EVENT_TS_INTERRUPT BIT(2)
#define PIPE_EVENT_TS_CACHE_FLUSH (1 << 8)
#define PIPE_EVENT_TS_CCU_FLUSH_DEPTH (4 << 8)
#define PIPE_EVENT_TS_CCU_FLUSH_COLOR (5 << 8)
#define PIPE_EVENT_TS_ALL_FIELDS 0xf

#define ADRENO_WRITE_PAGES 64u

struct QcomAdrenoA650State {
    SysBusDevice parent_obj;
    DeviceState *smmu;
    DeviceState *aperture;
    MemoryRegion mmio;
    AddressSpace *dma_as;
    QcomAdrenoSqe *sqe;
    QEMUTimer *run_timer;
    /*
     * The command processor's own thread. It holds the BQL except while a
     * draw, a dispatch or a blit runs (executing), so that processors, timers
     * and the watchdog go on meanwhile as they do beside a real GPU.
     */
    QemuThread cp_thread;
    QemuCond cp_work_cond, cp_idle_cond; /* with the BQL */
    VMChangeStateEntry *cp_vm_state;
    bool cp_started, cp_shutdown, cp_pending, cp_running, executing;
    qemu_irq irq;
    qemu_irq busy_irq;
    uint32_t regs[GPU_REG_COUNT];
    bool started;
    bool faulted;
    bool busy;
    bool base_changed;
    bool dma_faulted;
    int64_t counter_epoch_ns;
    uint64_t ring_words;
    uint64_t dma_faults;
    uint64_t unknown_reads;
    uint64_t unknown_writes;
    uint64_t firmware_steps;
    uint64_t firmware_pc;
    uint64_t firmware_instruction;
    uint64_t event_ts_writes;
    uint32_t event_ts_pending;
    bool event_ts_reference;
    uint32_t event_ts_profile;
    bool event_ts_subsection_loaded;
    bool ib_submit_reference;
    uint32_t ib_submit_profile;
    bool ib_submit_subsection_loaded;
    AdrenoIR3State *sp_fibers;
    uint8_t *sp_local;
    uint32_t sp_shared[ADRENO_IR3_SHARED_DWORDS];
    uint8_t *sp_shader;
    size_t sp_shader_bytes;
    uint64_t sp_shader_va;
    uint64_t fs_tex_va; /* bound texture descriptors of the last load, or 0 */
    bool sp_state_used;
    AdrenoStageConstants stage_constants[3]; /* VS, FS, CS */
    uint8_t pipeline_phase;
    uint8_t event_state_id;
    uint8_t event_type;
    uint8_t event_code;
    uint32_t event_cmd;
    uint32_t event_ts[4]; /* ADDR lo/hi, CTRL, DATA: supplied seqno only. */
    uint8_t event_ts_valid;
    uint64_t cache_events;
    uint32_t cache_flush_pending;
    /*
     * One in-flight front-end descriptor is sufficient for the supported
     * synchronous pipeline. Its three words remain separate from ordinary
     * register writes until PC_DRAW_CMD consumes the complete descriptor.
     * A second outstanding draw or any other tagged port is unsupported.
     */
    uint32_t frontend_draw[3];
    uint32_t frontend_draw_words;
    uint32_t frontend_sequence;
    bool frontend_draw_published;
    uint64_t frontend_issued, frontend_skipped, context_rollovers;
    AdrenoSPResult sp_result;
    char *sp_backend;
    char *vulkan_socket;
    bool use_vulkan;
    AdrenoVulkanClient vulkan;
    uint64_t sp_dispatches;
    uint64_t sp_invocations;
    uint64_t sp_instructions;
    uint64_t sp_faults;
    uint64_t sp_global_bytes_read;
    uint64_t sp_global_bytes_written;
    AdrenoRasterResult raster_result;
    bool extended_3d_g1;
    bool extended_3d_g2;
    bool extended_3d_g3;
    bool extended_3d_g4;
    bool extended_3d_g5;
    bool extended_3d_g6;
    /* CP_BLIT: 0 idle, then START, HLSQ, PC (done), HLSQ and PC context done */
    uint8_t blit_phase, blit_state_id;
    uint64_t a2d_blits, a2d_pixels, a2d_faults;
    uint32_t g1_profile;
    bool g1_subsection_loaded;
    uint32_t g2_profile;
    bool g2_subsection_loaded;
    uint32_t g3_profile;
    bool g3_subsection_loaded;
    uint32_t g4_profile;
    bool g4_subsection_loaded;
    uint32_t g5_profile;
    uint32_t g6_profile;
    bool g6_subsection_loaded;
    bool g5_subsection_loaded;
    uint64_t raster_draws;
    uint64_t raster_fragments;
    uint64_t raster_fragments_attempted;
    uint64_t raster_instructions;
    uint64_t raster_color_bytes;
    uint64_t raster_faults;
    uint64_t raster_triangles_culled;
    uint64_t raster_instances;
    uint64_t raster_indices_fetched;
    uint64_t raster_depth_failed;
    uint64_t raster_stencil_failed;
    uint64_t raster_depth_bytes;
    uint64_t raster_stencil_bytes;
    uint64_t raster_texture_samples;
    uint64_t raster_texture_bytes;
    uint64_t raster_ubwc_blocks_written;
    uint64_t raster_ubwc_blocks_read;
    uint64_t raster_ubwc_fast_clears;
    uint64_t raster_fragments_killed;
    uint64_t raster_bindless_samples;
    uint64_t raster_depth_exports;
    /* Persistent host worker pool for parallel 16-row raster bands. */
    uint64_t dma_tlb_gen;
    /* Pages of RAM that this draw or blit writes, mapped until its end. */
    struct {
        uint64_t va;
        uint8_t *host;
    } write_page[ADRENO_WRITE_PAGES];
    QemuMutex pool_lock;
    QemuCond pool_work_cond;
    QemuCond pool_done_cond;
    QemuThread *pool_threads;
    unsigned pool_size;
    bool pool_shutdown;
    uint64_t pool_gen;
    unsigned pool_count;
    unsigned pool_next;
    unsigned pool_done;
    void (*pool_fn)(void *ctx, unsigned index);
    void *pool_ctx;
};

static void adreno_write_page_release(QcomAdrenoA650State *s, unsigned slot)
{
    if (s->write_page[slot].host) {
        arm_smmuv2_release_ram(s->smmu, s->write_page[slot].host, true);
        s->write_page[slot].host = NULL;
    }
}

static void adreno_execute_begin(QcomAdrenoA650State *s)
{
    s->executing = true;
    bql_unlock();
}

static void adreno_execute_end(QcomAdrenoA650State *s)
{
    for (unsigned i = 0; i < ADRENO_WRITE_PAGES; i++) {
        adreno_write_page_release(s, i);
    }
    bql_lock();
    s->executing = false;
    qemu_cond_broadcast(&s->cp_idle_cond);
}

/* For whoever changes state that a running draw reads. The BQL is held. */
static void adreno_wait_executed(QcomAdrenoA650State *s)
{
    while (s->executing) {
        qemu_cond_wait_bql(&s->cp_idle_cond);
    }
}

static uint64_t adreno_pair(QcomAdrenoA650State *s, unsigned reg)
{
    return s->regs[reg] | ((uint64_t)s->regs[reg + 1] << 32);
}

static bool adreno_enabled(QcomAdrenoA650State *s)
{
    return (s->regs[CP_SQE_CNTL] & (CP_SQE_ENABLE | CP_SQE_HALT)) ==
           CP_SQE_ENABLE && !(s->regs[RBBM_SW_RESET_CMD] & 1);
}

static bool adreno_constants_pending(QcomAdrenoA650State *s)
{
    return s->stage_constants[0].remaining || s->stage_constants[1].remaining ||
           s->stage_constants[2].remaining;
}

static void adreno_sync_cache_flush_pending(QcomAdrenoA650State *s)
{
    s->cache_flush_pending = s->sqe ?
        qcom_adreno_sqe_cache_flush_pending(s->sqe) : 0;
}

static void adreno_update_irq(QcomAdrenoA650State *s)
{
    qemu_set_irq(s->irq, !!(s->regs[RBBM_INT_0_STATUS] &
                           s->regs[RBBM_INT_0_MASK]));
}

static void adreno_busy(QcomAdrenoA650State *s, bool busy)
{
    s->busy = busy;
    qemu_set_irq(s->busy_irq, busy);
}

static void adreno_schedule(QcomAdrenoA650State *s)
{
    if (adreno_enabled(s) && s->started && !s->faulted) {
        timer_mod(s->run_timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) +
                  SQE_RUN_DELAY_NS);
    }
}

static void adreno_fault(QcomAdrenoA650State *s, uint32_t status,
                         const char *reason)
{
    s->regs[CP_INTERRUPT_STATUS] |= status;
    s->regs[RBBM_INT_0_STATUS] |= RBBM_CP_HW_ERROR;
    s->faulted = true;
    timer_del(s->run_timer);
    /* An engine stopped by a fault is not a successfully completed engine. */
    adreno_busy(s, true);
    adreno_update_irq(s);
    qemu_log_mask(LOG_GUEST_ERROR,
                  "adreno-a650: CP fault pc=0x%x insn=0x%08x: %s\n",
                  qcom_adreno_sqe_pc(s->sqe),
                  qcom_adreno_sqe_instruction(s->sqe), reason);
}

static int adreno_dma_read(QcomAdrenoA650State *s, uint64_t address,
                           bool privileged, uint32_t *value)
{
    uint32_t data = 0;
    MemTxAttrs attrs = { .secure = false, .user = !privileged };
    MemTxResult r;

    if (address & 3) {
        r = MEMTX_ERROR;
    } else {
        r = address_space_read(s->dma_as, address, attrs, &data, sizeof(data));
    }
    if (r != MEMTX_OK) {
        s->dma_faults++;
        s->dma_faulted = true;
        return -1;
    }
    *value = le32_to_cpu(data);
    return 0;
}

static int adreno_dma_write(QcomAdrenoA650State *s, uint64_t address,
                            bool privileged, uint32_t value)
{
    uint32_t data = cpu_to_le32(value);
    MemTxAttrs attrs = { .secure = false, .user = !privileged };
    MemTxResult r;

    if (address & 3) {
        r = MEMTX_ERROR;
    } else {
        r = address_space_write(s->dma_as, address, attrs, &data, sizeof(data));
    }
    if (r != MEMTX_OK) {
        s->dma_faults++;
        s->dma_faulted = true;
        return -1;
    }
    return 0;
}

static bool adreno_rb_privileged(QcomAdrenoA650State *s)
{
    /* APRIV's RBPRIVLEVEL applies to commands in the privileged ring, not IBs. */
    return (s->regs[CP_APRIV_CNTL] & CP_APRIV_RBPRIVLEVEL) &&
           qcom_adreno_sqe_control(s->sqe, 0x054) == 0;
}

static int adreno_instruction_read(void *opaque, uint64_t addr, uint32_t *val)
{
    QcomAdrenoA650State *s = opaque;

    return adreno_dma_read(s, addr,
                           s->regs[CP_APRIV_CNTL] & CP_APRIV_ICACHE, val);
}

static int adreno_memory_read(void *opaque, uint64_t addr, uint32_t *val)
{
    QcomAdrenoA650State *s = opaque;

    return adreno_dma_read(s, addr, adreno_rb_privileged(s), val);
}

static int adreno_memory_write(void *opaque, uint64_t addr, uint32_t val)
{
    QcomAdrenoA650State *s = opaque;

    return adreno_dma_write(s, addr, adreno_rb_privileged(s), val);
}

static bool adreno_ring_mask(QcomAdrenoA650State *s, uint32_t *mask)
{
    unsigned log_quadwords = s->regs[CP_RB_CNTL] & 0x3f;

    /* BUFSZ is log2(quadwords); the documented driver uses 12 => 8192 DWORD. */
    if (log_quadwords > 30) {
        return false;
    }
    *mask = (UINT32_C(1) << (log_quadwords + 1)) - 1;
    return true;
}

static int adreno_fifo_read(void *opaque, bool peek, uint32_t *value)
{
    QcomAdrenoA650State *s = opaque;
    uint32_t mask, rptr = s->regs[CP_RB_RPTR];
    uint64_t base = adreno_pair(s, CP_RB_BASE);

    if (!adreno_ring_mask(s, &mask) || (rptr & ~mask) ||
        (s->regs[CP_RB_WPTR] & ~mask) || (base & 7) ||
        base > UINT64_MAX - (uint64_t)rptr * 4) {
        return -1;
    }
    if (rptr == s->regs[CP_RB_WPTR]) {
        return 0;
    }
    if (adreno_dma_read(s, base + (uint64_t)rptr * 4,
                        s->regs[CP_APRIV_CNTL] & CP_APRIV_RBFETCH, value)) {
        return -1;
    }
    if (!peek) {
        uint32_t next = (rptr + 1) & mask;

        s->regs[CP_RB_RPTR] = next;
        s->ring_words++;
        /*
         * This is consumed input, not a rendering fence. A650 APRIV relies
         * on RPTR writeback with the captured RB_CNTL=0x20c (bit31 is clear).
         * Synchronous fetching needs no delayed writeback queue; publish the
         * actual pointer after consumption, unless NO_UPDATE forbids it.
         */
        if (!(s->regs[CP_RB_CNTL] & CP_RB_NO_UPDATE) &&
            adreno_dma_write(s, adreno_pair(s, CP_RB_RPTR_ADDR),
                             s->regs[CP_APRIV_CNTL] & CP_APRIV_RBRPWB, next)) {
            return -1;
        }
    }
    return 1;
}

/*
 * Explicit configuration state, not a catch-all MMIO success path. Engine
 * commands, completion/status registers and undocumented addresses are not
 * accepted here. These values are available for subsequent native pipeline
 * implementations; no draw, cache operation or fence follows from storage.
 */
static uint32_t adreno_raster_caps(const QcomAdrenoA650State *s)
{
    if (s->extended_3d_g6) {
        return ADRENO_RASTER_CAP_G6_ALL;
    }
    if (s->extended_3d_g5) {
        return ADRENO_RASTER_CAP_G5_ALL;
    }
    if (s->extended_3d_g4) {
        return ADRENO_RASTER_CAP_G4_ALL;
    }
    if (s->extended_3d_g3) {
        return ADRENO_RASTER_CAP_G3_ALL;
    }
    if (s->extended_3d_g2) {
        return ADRENO_RASTER_CAP_G2_ALL;
    }
    return s->extended_3d_g1 ? ADRENO_RASTER_CAP_G1_ALL : 0;
}

/*
 * Compute state that a driver programs for every job and that only a shader
 * using the feature consumes: the interpreter has no private-memory, sampler
 * or non-bindless UAV instructions and faults on them. Bits outside Mesa's
 * a6xx.xml fields, and the features with no such instruction to fault on
 * (boolean branch mask), are refused when written.
 */
static bool adreno_compute_state_mask(uint32_t reg, uint32_t *mask)
{
    switch (reg) {
    case SP_CS_BOOLEAN_CF_MASK:
        *mask = 0;
        return true;
    case SP_MODE_CNTL: /* demotion, ISAM mode, shared constants enable */
        *mask = 0xf;
        return true;
    case HLSQ_SHARED_CONSTS: /* shared constants enable in c504..c511 */
        *mask = 1;
        return true;
    case SP_CS_PVT_MEM_PARAM: /* MEMSIZEPERITEM, HWSTACKSIZEPERTHREAD */
        *mask = 0xff0000ff;
        return true;
    case SP_CS_PVT_MEM_BASE: /* 32-byte aligned */
        *mask = 0xffffffe0;
        return true;
    case SP_CS_PVT_MEM_BASE + 1:
        *mask = 0xffffffff;
        return true;
    case SP_CS_PVT_MEM_SIZE: /* TOTALPVTMEMSIZE, PERWAVEMEMLAYOUT */
        *mask = 0x8003ffff;
        return true;
    case SP_CS_TSIZE:
        *mask = 0xff;
        return true;
    case SP_CS_PVT_MEM_STACK_OFFSET:
        *mask = 0x7ffff;
        return true;
    case SP_CS_USIZE:
        *mask = 0x7f;
        return true;
    default:
        return false;
    }
}

/*
 * Registers that Linux's a6xx_hw_init() writes once and that this model only
 * stores: clock gating, 64-bit address mode, the secure range, GBIF QoS and
 * the two halt requests. No effect of any of them is modelled. A halt request
 * would need an acknowledge that does not exist here, so only its release (0)
 * is accepted.
 */
static bool adreno_storage_only_register(uint32_t reg)
{
    switch (reg) {
    case 0x0011: /* RBBM_GBIF_CLIENT_QOS_CNTL */
    case RBBM_GBIF_HALT:
    case 0x00ae: /* RBBM_CLOCK_CNTL */
    case 0x0100: /* RBBM_CLOCK_HYST_RB_CCU0 */
    case 0x0104 ... 0x010b: /* RBBM_CLOCK_* RAC, TSE_RAS_RBBM, CNTL_UCHE */
    case 0x010f ... 0x011d: /* RBBM_CLOCK_* UCHE, VFD, GPC, HLSQ, GMU_GX */
    case 0x0120 ... 0x0122: /* RBBM_CLOCK_* TEX_FCHE */
    case 0x0533: /* RBBM_ISDB_CNT */
    case 0x0e00: /* UCHE_ADDR_MODE_CNTL */
    case 0x3c03 ... 0x3c06: /* GBIF_QSB_SIDE0..3 */
    case GBIF_HALT:
    case 0x8601: /* GRAS_ADDR_MODE_CNTL */
    case 0x8e05: /* RB_ADDR_MODE_CNTL */
    case 0x9601: /* VPC_ADDR_MODE_CNTL */
    case 0x9e01: /* PC_ADDR_MODE_CNTL */
    case 0xa601: /* VFD_ADDR_MODE_CNTL */
    case 0xae01: /* SP_ADDR_MODE_CNTL */
    case 0xb601: /* TPL1_ADDR_MODE_CNTL */
    case 0xbe05: /* HLSQ_ADDR_MODE_CNTL */
    case 0xf800 ... 0xf803: /* RBBM_SECVID_TSB_* */
    case 0xf810: /* RBBM_SECVID_TSB_ADDR_MODE_CNTL */
        return true;
    default:
        /* SP0, TP0 and RB0 clock gating: every fourth register */
        return reg >= 0x00b0 && reg <= 0x00f8 && !(reg & 3);
    }
}

static bool adreno_config_register(const QcomAdrenoA650State *s, uint32_t reg)
{
    uint32_t mask;

    if (adreno_storage_only_register(reg)) {
        return true;
    }
    if (adreno_compute_state_mask(reg, &mask)) {
        return true;
    }
    if ((reg >= CP_PROTECT_REG && reg < CP_PROTECT_REG + A650_PROTECT_COUNT) ||
        (reg >= CP_SCRATCH_REG && reg < CP_SCRATCH_REG + 8) ||
        (reg >= 0x08a1 && reg <= 0x08a8) ||
        (reg >= 0x08d0 && reg <= 0x08dd) ||
        (reg >= 0x0e05 && reg <= 0x0e0e) ||
        (reg >= 0xb608 && reg <= 0xb60c) ||
        (reg >= ADRENO_SP_CS_BINDLESS_BASE &&
         reg < ADRENO_SP_CS_BINDLESS_BASE + 2 * 5) ||
        (reg >= ADRENO_SP_HLSQ_CS_BINDLESS_BASE &&
         reg < ADRENO_SP_HLSQ_CS_BINDLESS_BASE + 2 * 5) ||
        (reg >= ADRENO_SP_HLSQ_NDRANGE0 && reg <= ADRENO_SP_HLSQ_GROUP_X + 2)) {
        return true;
    }
    switch (reg) {
    case 0x0018: /* RBBM_GPR0_CNTL */
    case 0x001f: /* RBBM_INTERFACE_HANG_INT_CNTL */
    case 0x0042: /* RBBM_SP_HYST_CNT */
    case 0x0044: /* RBBM_RAC_THRESHOLD_CNT */
    case 0x0050: /* RBBM_BLOCK_GX_RETENTION_CNTL */
    case 0x0500: /* RBBM_PERFCTR_CNTL */
    case 0x050b: /* RBBM_PERFCTR_GPU_BUSY_MASKED */
    case CP_MISC_CNTL:
    case 0x0841: /* CP_CHICKEN_DBG */
    case 0x0842: /* CP_ADDR_MODE_CNTL */
    case 0x0843: /* CP_DBG_ECO_CNTL */
    case CP_APRIV_CNTL:
    case CP_PROTECT_CNTL:
    case 0x08c1: /* CP_ROQ_THRESHOLDS_1 */
    case 0x08c2: /* CP_ROQ_THRESHOLDS_2 */
    case 0x08c3: /* CP_MEM_POOL_SIZE */
    case 0x098d: /* CP_AHB_CNTL */
    case 0x0c01: /* VSC_ADDR_MODE_CNTL */
    case 0x0e01: /* UCHE_MODE_CNTL */
    case 0x0e17: /* UCHE_CACHE_WAYS */
    case 0x0e18: /* UCHE_FILTER_CNTL */
    case 0x0e19: /* UCHE_CLIENT_PF */
    case 0x0e3a: /* UCHE_GBIF_GX_CONFIG */
    case 0x8e08: /* RB_NC_MODE_CNTL */
    case 0x8e50: /* RB_CONTEXT_SWITCH_GMEM_SAVE_RESTORE */
    case 0x9e00: /* PC_DBG_ECO_CNTL */
    case 0xae02: /* SP_NC_MODE_CNTL */
    case 0xb604: /* TPL1_NC_MODE_CNTL */
    case ADRENO_SP_CS_CTRL0:
    case ADRENO_SP_CS_CTRL1:
    case ADRENO_SP_CS_FIRST_EXEC:
    case ADRENO_SP_CS_OBJ_START:
    case ADRENO_SP_CS_OBJ_START + 1:
    case ADRENO_SP_CS_CONFIG:
    case ADRENO_SP_CS_INSTRLEN:
    case ADRENO_SP_HLSQ_CS_CNTL:
    case HLSQ_LOAD_STATE_GEOM_ADDR:
    case HLSQ_LOAD_STATE_GEOM_ADDR + 1:
    case HLSQ_LOAD_STATE_FRAG_ADDR:
    case HLSQ_LOAD_STATE_FRAG_ADDR + 1:
    case PC_MARKER:
        return true;
    case ADRENO_SP_CS_SAMPLER_BASE:
    case ADRENO_SP_CS_SAMPLER_BASE + 1:
    case ADRENO_SP_CS_TEXMEMOBJ_BASE:
    case ADRENO_SP_CS_TEXMEMOBJ_BASE + 1:
        return s->extended_3d_g6;
    default: {
        uint32_t caps = adreno_raster_caps(s);

        return adreno_raster_register_known_caps(reg, caps) ||
               ((caps & ADRENO_RASTER_CAP_DRIVER_STATE) &&
                adreno_a2d_register_known(reg));
    }
    }
}

static int adreno_unknown(QcomAdrenoA650State *s, uint32_t reg,
                          bool write, uint32_t value)
{
    uint64_t *count = write ? &s->unknown_writes : &s->unknown_reads;

    (*count)++;
    if (*count <= 16 || is_power_of_2(*count)) {
        qemu_log_mask(LOG_UNIMP,
                      "adreno-a650: unsupported %s reg=0x%x value=0x%08x\n",
                      write ? "write" : "read", reg, value);
    }
    return -1;
}

static uint64_t adreno_xo_ticks(QcomAdrenoA650State *s)
{
    int64_t elapsed = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) -
                      s->counter_epoch_ns;

    return muldiv64(MAX(elapsed, 0), 19200000, NANOSECONDS_PER_SECOND);
}

static int adreno_register_read(QcomAdrenoA650State *s, uint32_t reg,
                                uint32_t *value)
{
    if (reg >= GPU_REG_COUNT) {
        return -1;
    }
    switch (reg) {
    /*
     * CP_CP2GMU_STATUS: layout defined by the microcode (Mesa a6xx.xml;
     * bit 0 IFPC). Only the SQE writes it (adreno_gpu_write); the host
     * reads it and its writes are rejected so a guest cannot forge the
     * status the GMU sees. No GMU-side effect is modeled.
     */
    case CP_CP2GMU_STATUS:
    case RBBM_INT_0_STATUS:
    case RBBM_INT_0_MASK:
    case RBBM_SW_RESET_CMD:
    case CP_RB_BASE:
    case CP_RB_BASE_HI:
    case CP_RB_CNTL:
    case CP_RB_RPTR_ADDR:
    case CP_RB_RPTR_ADDR_HI:
    case CP_RB_RPTR:
    case CP_RB_WPTR:
    case CP_SQE_CNTL:
    case CP_SQE_INSTR_BASE:
    case CP_SQE_INSTR_BASE_HI:
    case CP_HW_FAULT:
    case CP_INTERRUPT_STATUS:
    case CP_PROTECT_STATUS:
    /* Read by the UniXNU driver's log; reset value 0 is not a measurement. */
    case UCHE_UNKNOWN_0E12:
    case RBBM_NC_MODE_CNTL:
        *value = s->regs[reg];
        return 0;
    case RBBM_STATUS:
        *value = s->busy ? BIT(2) | BIT(23) : 0;
        return 0;
    case RBBM_STATUS1:
    case RBBM_STATUS2:
        /* Supported shader/raster work runs synchronously; no work is queued. */
        if (adreno_constants_pending(s)) {
            /* The busy bit mapping for a stalled HLSQ load is not established. */
            return adreno_unknown(s, reg, false, 0);
        }
        *value = 0;
        return 0;
    case RBBM_STATUS3:
        *value = s->dma_faulted ? BIT(24) : 0;
        return 0;
    case CP_IB1_BASE ... CP_IB1_REM_SIZE:
        *value = qcom_adreno_sqe_control(s->sqe, 0x010 + reg - CP_IB1_BASE);
        return 0;
    case CP_IB2_BASE ... CP_IB2_REM_SIZE:
        *value = qcom_adreno_sqe_control(s->sqe, 0x014 + reg - CP_IB2_BASE);
        return 0;
    case CP_ALWAYS_ON_COUNTER_LO:
        *value = adreno_xo_ticks(s);
        return 0;
    case CP_ALWAYS_ON_COUNTER_HI:
        *value = adreno_xo_ticks(s) >> 32;
        return 0;
    default:
        if (adreno_config_register(s, reg)) {
            *value = s->regs[reg];
            return 0;
        }
        return adreno_unknown(s, reg, false, 0);
    }
}

static void adreno_reset(DeviceState *dev);
static int adreno_sp_load_shader(QcomAdrenoA650State *s, uint32_t command);
static int adreno_load_state(QcomAdrenoA650State *s, uint32_t reg,
                             uint32_t command);
static int adreno_load_constant_word(QcomAdrenoA650State *s, uint32_t reg,
                                     uint32_t value);
static int adreno_sp_dispatch(QcomAdrenoA650State *s);
static int adreno_raster_dispatch(QcomAdrenoA650State *s);
static int adreno_blit_event(QcomAdrenoA650State *s, uint32_t reg, uint32_t value);

static bool adreno_cache_event(uint32_t event)
{
    switch (event) {
    case 0x18: /* PC_CCU_INVALIDATE_DEPTH */
    case 0x19: /* PC_CCU_INVALIDATE_COLOR */
    case 0x1c: /* PC_CCU_FLUSH_DEPTH_TS */
    case 0x1d: /* PC_CCU_FLUSH_COLOR_TS */
    case 0x04: /* CACHE_FLUSH_TS */
    case 0x31: /* CACHE_INVALIDATE */
        return true;
    default:
        return false;
    }
}

/*
 * The event that a timestamp source belongs to, or 0. Only CACHE_FLUSH_TS has
 * its interrupt here; the CCU flushes write their value and nothing more.
 */
static uint32_t adreno_event_ts_code(uint32_t ctrl)
{
    switch (ctrl) {
    case PIPE_EVENT_TS_CACHE_FLUSH:
    case PIPE_EVENT_TS_CACHE_FLUSH | PIPE_EVENT_TS_INTERRUPT:
        return 0x04;
    case PIPE_EVENT_TS_CCU_FLUSH_DEPTH:
        return 0x1c;
    case PIPE_EVENT_TS_CCU_FLUSH_COLOR:
        return 0x1d;
    default:
        return 0;
    }
}

static bool adreno_event_ts_ready(QcomAdrenoA650State *s)
{
    return s->event_ts_valid == PIPE_EVENT_TS_ALL_FIELDS &&
           (s->event_ts[0] & 3) == 0 &&
           adreno_event_ts_code(s->event_ts[2]) &&
           !s->frontend_draw_words && !adreno_constants_pending(s) &&
           !s->faulted && !s->dma_faulted;
}

static int adreno_event_ts_complete(QcomAdrenoA650State *s)
{
    bool decrement = s->event_cmd & PIPE_EVENT_FLUSH_DECR;
    bool retire = s->event_cmd & PIPE_EVENT_TS_DECR;
    uint64_t address = s->event_ts[0] | ((uint64_t)s->event_ts[1] << 32);

    /* Validate before any externally visible write or counter retirement. */
    if (!adreno_event_ts_ready(s) ||
        s->event_code != adreno_event_ts_code(s->event_ts[2]) ||
        (decrement && !qcom_adreno_sqe_cache_flush_pending(s->sqe)) ||
        (retire && (!s->event_ts_reference ||
                    !qcom_adreno_sqe_control(s->sqe, 0x03b)))) {
        return -1;
    }
    /* Supported SYS-memory shader/raster/NRT writes finish synchronously. */
    smp_mb();
    if (adreno_dma_write(s, address, adreno_rb_privileged(s), s->event_ts[3])) {
        return -1;
    }
    s->event_ts_writes++;
    if (decrement && qcom_adreno_sqe_cache_flush_complete(s->sqe)) {
        return -1;
    }
    if (retire && qcom_adreno_sqe_event_ts_complete(s->sqe)) {
        return -1;
    }
    if (s->event_ts[2] & PIPE_EVENT_TS_INTERRUPT) {
        s->regs[RBBM_INT_0_STATUS] |= RBBM_CP_CACHE_FLUSH_TS;
        adreno_update_irq(s);
    }
    return 0;
}

static int adreno_register_write(QcomAdrenoA650State *s, uint32_t reg,
                                 uint32_t value)
{
    uint32_t mask;

    if (reg >= GPU_REG_COUNT) {
        return -1;
    }
    if ((reg == CP_EVENT_START && s->event_type == 2) ||
        reg == HLSQ_DRAW_CMD || reg == PC_DRAW_CMD) {
        trace_adreno_a650_draw_write(reg, value, s->pipeline_phase,
                                     s->event_state_id, s->regs[0x8822]);
    }
    switch (reg) {
    case RBBM_INT_0_CMD:
        /* Captured CP_INTERRUPT handler writes exactly these native bits. */
        if (value & ~CP_INTERRUPT_CMD_MASK) {
            return adreno_unknown(s, reg, true, value);
        }
        s->regs[RBBM_INT_0_STATUS] |= value;
        adreno_update_irq(s);
        return 0;
    case RBBM_INT_CLEAR_CMD:
        s->regs[RBBM_INT_0_STATUS] &= ~value;
        adreno_update_irq(s);
        return 0;
    case RBBM_INT_0_MASK:
        s->regs[reg] = value;
        adreno_update_irq(s);
        return 0;
    case RBBM_GBIF_HALT:
    case GBIF_HALT:
        if (value) {
            return adreno_unknown(s, reg, true, value);
        }
        s->regs[reg] = value;
        return 0;
    case RBBM_SW_RESET_CMD:
        if (value & ~1U) {
            return adreno_unknown(s, reg, true, value);
        }
        if (value & 1) {
            adreno_reset(DEVICE(s));
        }
        s->regs[reg] = value;
        return 0;
    case CP_SQE_CNTL:
        if (value & ~(CP_SQE_ENABLE | CP_SQE_HALT)) {
            return adreno_unknown(s, reg, true, value);
        }
        s->regs[reg] = value;
        if (!adreno_enabled(s)) {
            timer_del(s->run_timer);
            return 0;
        }
        if (!s->started || s->base_changed) {
            qcom_adreno_sqe_start(s->sqe, adreno_pair(s, CP_SQE_INSTR_BASE));
            s->started = true;
            s->base_changed = false;
        }
        adreno_busy(s, true);
        adreno_schedule(s);
        return 0;
    case CP_SQE_INSTR_BASE:
    case CP_SQE_INSTR_BASE_HI:
        if (s->started && adreno_enabled(s)) {
            return adreno_unknown(s, reg, true, value);
        }
        s->regs[reg] = value;
        s->base_changed = true;
        return 0;
    case SP_UPDATE_CNTL:
        /*
         * Drops queued CP_LOAD_STATE6 loads. The only load this model keeps
         * is the compute program, which adreno_sp_dispatch() checks against
         * SP_CS_BASE before executing.
         * Constants are not in Mesa's list of affected state, and bindless
         * descriptors are read from memory on every use. A load whose data
         * words are still arriving has no defined result.
         */
        if ((value & ~SP_UPDATE_CNTL_MASK) || adreno_constants_pending(s)) {
            return adreno_unknown(s, reg, true, value);
        }
        if (value & SP_UPDATE_CNTL_CS_STATE) {
            g_clear_pointer(&s->sp_shader, g_free);
            s->sp_shader_bytes = 0;
        }
        return 0;
    case HLSQ_LOAD_STATE_GEOM_CMD:
    case HLSQ_LOAD_STATE_FRAG_CMD:
        return adreno_load_state(s, reg, value);
    case HLSQ_LOAD_STATE_GEOM_DATA:
    case HLSQ_LOAD_STATE_FRAG_DATA:
        return adreno_load_constant_word(s, reg, value);
    case CP_2D_EVENT_START:
    case CP_2D_EVENT_END:
    case HLSQ_2D_EVENT_CMD:
    case PC_2D_EVENT_CMD:
        return adreno_blit_event(s, reg, value);
    case CP_EVENT_START:
        if (s->pipeline_phase != PIPELINE_ARMED || (value & ~0xffU) ||
            ((s->event_cmd & PIPE_EVENT_TS_WRITE) &&
             !adreno_event_ts_ready(s))) {
            return adreno_unknown(s, reg, true, value);
        }
        s->event_state_id = value;
        s->pipeline_phase = PIPELINE_STARTED;
        s->regs[reg] = value;
        return 0;
    case HLSQ_DRAW_CMD:
    case HLSQ_DISPATCH_CMD:
        if (s->pipeline_phase != PIPELINE_STARTED ||
            s->event_type != (reg == HLSQ_DISPATCH_CMD ? 3 : 2) ||
            value != s->event_state_id) {
            return adreno_unknown(s, reg, true, value);
        }
        s->pipeline_phase = PIPELINE_HLSQ;
        s->regs[reg] = value;
        return 0;
    case PC_DRAW_CMD:
    case PC_DISPATCH_CMD:
        if (s->pipeline_phase != PIPELINE_HLSQ ||
            s->event_type != (reg == PC_DISPATCH_CMD ? 3 : 2) ||
            value != s->event_state_id) {
            return adreno_unknown(s, reg, true, value);
        }
        s->regs[reg] = value;
        if (reg == PC_DRAW_CMD && s->frontend_draw_words) {
            if (s->frontend_draw_words != 3 || !s->frontend_draw_published) {
                return adreno_unknown(s, reg, true, value);
            }
            for (unsigned i = 0; i < 3; i++) {
                s->regs[PC_DRAW_INITIATOR + i] = s->frontend_draw[i];
            }
        }
        if (reg == PC_DISPATCH_CMD ? adreno_sp_dispatch(s) :
                                    adreno_raster_dispatch(s)) {
            return -1;
        }
        if (reg == PC_DRAW_CMD) {
            s->frontend_draw_words = 0;
            s->frontend_draw_published = false;
        }
        s->pipeline_phase = PIPELINE_COMPLETE;
        return 0;
    case HLSQ_EVENT_CMD:
        if (s->event_type == 1 && s->pipeline_phase == PIPELINE_STARTED &&
            value == ((uint32_t)s->event_state_id << 16 | (value & 0x7f)) &&
            (!(s->event_cmd & PIPE_EVENT_TS_WRITE) ||
             (value & 0x7f) == adreno_event_ts_code(s->event_ts[2])) &&
            (adreno_cache_event(value & 0x7f) || (value & 0x7f) == 0x3f)) {
            s->event_code = value & 0x7f;
            s->pipeline_phase = PIPELINE_HLSQ;
        } else if (s->pipeline_phase == PIPELINE_COMPLETE &&
                   value == ((uint32_t)s->event_state_id << 16 | 5)) {
            s->pipeline_phase = PIPELINE_HLSQ_DONE;
        } else {
            return adreno_unknown(s, reg, true, value);
        }
        s->regs[reg] = value;
        return 0;
    case PC_EVENT_CMD:
        if (s->event_type == 1 && s->pipeline_phase == PIPELINE_HLSQ &&
            value == ((uint32_t)s->event_state_id << 16 | s->event_code) &&
            !s->faulted && !s->dma_faulted) {
            if (s->event_code == 0x3f) {
                /*
                 * LABEL rolls the register context (Mesa's FD_LABEL
                 * instrlen workaround), not a cache flush. Supported work
                 * executes synchronously, so both context views contain the
                 * same preceding writes after this ordered event. Do not
                 * alter configuration or consume a pending draw descriptor.
                 */
                /* The matched CONTEXT_DONE/END below performs the roll. */
            } else {
                /*
                 * Supported SYS-memory work is synchronous/coherent: there
                 * are no dirty CCU lines or pending raster writes. A TS
                 * event writes its supplied seqno through the same SMMU;
                 * completion is never inferred from ring consumption.
                 */
                if ((s->event_cmd & PIPE_EVENT_TS_WRITE) &&
                    adreno_event_ts_complete(s)) {
                    return -1;
                }
                smp_mb();
                s->cache_events++;
            }
            s->pipeline_phase = PIPELINE_COMPLETE;
        } else if (s->pipeline_phase == PIPELINE_HLSQ_DONE &&
                   value == ((uint32_t)s->event_state_id << 16 | 5)) {
            s->pipeline_phase = PIPELINE_PC_DONE;
        } else {
            return adreno_unknown(s, reg, true, value);
        }
        s->regs[reg] = value;
        return 0;
    case CP_EVENT_END:
        if (s->pipeline_phase != PIPELINE_PC_DONE ||
            value != s->event_state_id) {
            return adreno_unknown(s, reg, true, value);
        }
        if (s->event_type == 1 && s->event_code == 0x3f) {
            s->context_rollovers++;
        }
        s->pipeline_phase = PIPELINE_IDLE;
        s->event_ts_valid = 0;
        s->regs[reg] = value;
        return 0;
    case CP_RB_WPTR:
        if (!adreno_ring_mask(s, &mask) || (value & ~mask)) {
            adreno_fault(s, CP_INT_HW_FAULT, "ring write pointer outside BUFSZ");
            return -1;
        }
        s->regs[reg] = value;
        if (value != s->regs[CP_RB_RPTR]) {
            adreno_busy(s, true);
            adreno_schedule(s);
        }
        return 0;
    case CP_RB_RPTR:
        if (adreno_enabled(s) || !adreno_ring_mask(s, &mask) ||
            (value & ~mask)) {
            return adreno_unknown(s, reg, true, value);
        }
        s->regs[reg] = value;
        return 0;
    case CP_RB_BASE:
    case CP_RB_BASE_HI:
    case CP_RB_CNTL:
    case CP_RB_RPTR_ADDR:
    case CP_RB_RPTR_ADDR_HI:
        if (s->started && adreno_enabled(s)) {
            return adreno_unknown(s, reg, true, value);
        }
        s->regs[reg] = value;
        return 0;
    default:
        if (adreno_compute_state_mask(reg, &mask) && (value & ~mask)) {
            return adreno_unknown(s, reg, true, value);
        }
        if (adreno_config_register(s, reg)) {
            s->regs[reg] = value;
            return 0;
        }
        return adreno_unknown(s, reg, true, value);
    }
}

static int adreno_cp_smmu(QcomAdrenoA650State *s, uint32_t reg,
                         bool write, uint32_t *value)
{
    uint32_t cb;
    uint64_t data = 0;
    MemTxResult result;

    /* Global SMMU registers are never exposed through the selected CP bank. */
    if (reg < 0x2a000 || reg >= 0x2c000) {
        return -1;
    }
    cb = (reg - 0x2a000) >> 10;
    if (cb != qcom_adreno_smmu_context_bank(s->aperture)) {
        return -1;
    }
    if (write) {
        result = qcom_adreno_smmu_cp_write(s->aperture, 0,
                                          (reg & 0x3ff) * 4, 4, *value);
    } else {
        result = qcom_adreno_smmu_cp_read(s->aperture, 0,
                                         (reg & 0x3ff) * 4, 4, &data);
        if (result == MEMTX_OK) {
            *value = data;
        }
    }
    return result == MEMTX_OK ? 0 : -1;
}

static int adreno_gpu_read(void *opaque, uint32_t reg, uint32_t *value)
{
    QcomAdrenoA650State *s = opaque;
    uint32_t data;
    MemTxAttrs attrs = { .secure = false, .user = false };

    if (reg >= 0x28000 && reg < 0x2c000) {
        return adreno_cp_smmu(s, reg, false, value);
    }
    if (s->event_ts_reference && reg == CP_SQE_STAT_DATA) {
        /*
         * ET01 returns a whole zero word as an explicit synchronous model
         * policy. The fixed public image uses bits 15:12 at index 0x2a;
         * neither that hardware field nor the other 28 bits is established.
         * Host MMIO and other indices remain unsupported.
         */
        if (s->regs[CP_SQE_STAT_ADDR] != CP_SQE_STAT_EVENT_TS) {
            return adreno_unknown(s, reg, false, 0);
        }
        *value = 0;
        return 0;
    }
    if (reg < GPU_REG_COUNT) {
        return adreno_register_read(s, reg, value);
    }
    /* Bounded native peripheral fabric: GMU/GPUCC/RSCC, never DRAM. */
    if (reg >= 0x40000 ||
        address_space_read(&address_space_memory,
            QCOM_ADRENO_A650_BASE + (uint64_t)reg * 4,
            attrs, &data, sizeof(data)) != MEMTX_OK) {
        return -1;
    }
    *value = le32_to_cpu(data);
    return 0;
}

static int adreno_gpu_write(void *opaque, uint32_t reg, uint32_t value)
{
    QcomAdrenoA650State *s = opaque;
    uint32_t data = cpu_to_le32(value);
    MemTxAttrs attrs = { .secure = false, .user = false };

    if (reg >= 0x28000 && reg < 0x2c000) {
        return adreno_cp_smmu(s, reg, true, &value);
    }
    if (s->event_ts_reference && reg == CP_SQE_STAT_ADDR) {
        if (value != CP_SQE_STAT_EVENT_TS) {
            return adreno_unknown(s, reg, true, value);
        }
        s->regs[reg] = value;
        return 0;
    }
    if (reg == CP_CP2GMU_STATUS) {
        /* SQE-owned status; host MMIO writes reach adreno_unknown(). */
        s->regs[reg] = value;
        return 0;
    }
    /*
     * The A650 SQE takes the CP_BLIT state ID from bits 19:12 of r19.
     * START, CONTEXT_DONE and END mask it to a byte, but BLIT_OP_SCALE_2D
     * carries the entire r19 >> 12 above the event byte. Only strip the
     * extra bits on a matching SQE write. MMIO and the ordered event
     * validator still require the canonical eight-bit state ID.
     */
    if ((reg == HLSQ_2D_EVENT_CMD || reg == PC_2D_EVENT_CMD) &&
        (value & 0xff) == 0x2a &&
        (value >> 8) == (qcom_adreno_sqe_gpr(s->sqe, 19) >> 12)) {
        value &= 0xffff;
    }
    if (reg < GPU_REG_COUNT) {
        return adreno_register_write(s, reg, value);
    }
    if (reg >= 0x40000 ||
        address_space_write(&address_space_memory,
            QCOM_ADRENO_A650_BASE + (uint64_t)reg * 4,
            attrs, &data, sizeof(data)) != MEMTX_OK) {
        return -1;
    }
    return 0;
}

static int adreno_gpu_frontend_write(void *opaque, uint32_t reg, uint32_t value)
{
    QcomAdrenoA650State *s = opaque;

    if (s->faulted || s->dma_faulted || s->frontend_draw_words >= 3 ||
        reg != PC_DRAW_INITIATOR + s->frontend_draw_words) {
        return adreno_unknown(s, reg, true, value);
    }
    s->frontend_draw[s->frontend_draw_words++] = value;
    s->sp_state_used = true;
    return 0;
}

static int adreno_gpu_draw_control(void *opaque, uint32_t value)
{
    QcomAdrenoA650State *s = opaque;

    if (s->faulted || s->dma_faulted) {
        return -1;
    }
    /*
     * The firmware's preemption save/restore is an inverse pair: it saves
     * successive draw-sequence deltas, then restores each delta D as 0x30
     * followed by D-1 skipped entries, in <=255-entry batches (N<<8)|0x20.
     * Publishing is separate from executing or completing the queued draw.
     */
    if (value == 0x30 && s->frontend_draw_words == 3 &&
        !s->frontend_draw_published && s->pipeline_phase == PIPELINE_IDLE) {
        s->frontend_sequence++;
        s->frontend_issued++;
        s->frontend_draw_published = true;
        return 0;
    }
    if ((value & ~0xff00u) == 0x20) {
        unsigned count = (value >> 8) & 0xff;
        count = count ? count : 1;
        s->frontend_sequence += count;
        s->frontend_skipped += count;
        s->sp_state_used = true;
        return 0;
    }
    /* Preemption reset (0x40), malformed batches and partial draws fault. */
    return adreno_unknown(s, 0x05c, true, value);
}

static int adreno_gpu_user_write(void *opaque, uint32_t reg, uint32_t value)
{
    QcomAdrenoA650State *s = opaque;
    uint32_t ctl = s->regs[CP_PROTECT_CNTL];
    unsigned i;

    if (ctl & 1) {
        for (i = 0; i < A650_PROTECT_COUNT; i++) {
            uint32_t span = s->regs[CP_PROTECT_REG + i];
            uint32_t first = span & 0x3ffff;
            uint32_t last = first + ((span >> 18) & 0x1fff);

            if (i == A650_PROTECT_COUNT - 1 && (ctl & BIT(3))) {
                last = UINT32_MAX;
            }
            /* Bit31 controls read protection; every span blocks user writes. */
            if (reg >= first && reg <= last) {
                s->regs[CP_PROTECT_STATUS] = reg & 0x3ffff;
                if (ctl & BIT(1)) {
                    adreno_fault(s, CP_INT_PROTECT_ERROR,
                                  "CP_PROTECT denied an application write");
                }
                return -1;
            }
        }
    }
    return adreno_gpu_write(opaque, reg, value);
}


static bool adreno_sp_read_reg(void *opaque, uint32_t reg, uint32_t *value)
{
    return adreno_register_read(opaque, reg, value) == 0;
}

#define ADRENO_DMA_TLB_SIZE 256u
#define ADRENO_DMA_TLB_MASK (ADRENO_DMA_TLB_SIZE - 1u)

typedef struct AdrenoDmaTlbEntry {
    const QcomAdrenoA650State *owner;
    uint64_t gen;
    uint64_t page_va;
    uint8_t *host;
} AdrenoDmaTlbEntry;

static __thread AdrenoDmaTlbEntry adreno_rd_tlb[ADRENO_DMA_TLB_SIZE];

static uint8_t *adreno_probe_ram(void *opaque, uint64_t page, bool write,
                                 const uint8_t *tables[4])
{
    QcomAdrenoA650State *s = opaque;
    MemTxAttrs attrs = { .secure = false, .user = true };

    return arm_smmuv2_probe_ram(s->smmu, 0, page, write, attrs, tables);
}

static void adreno_release_ram(void *opaque, uint8_t *host, bool committed)
{
    QcomAdrenoA650State *s = opaque;
    arm_smmuv2_release_ram(s->smmu, host, committed);
}

/* Cache only ordinary RAM. A miss must not raise a speculative DMA fault. */
static uint8_t *adreno_read_page(QcomAdrenoA650State *s, uint64_t address,
                                size_t bytes)
{
    uint64_t page = address & ~UINT64_C(4095);
    const uint8_t *tables[4];
    AdrenoDmaTlbEntry *e = &adreno_rd_tlb[(page >> 12) & ADRENO_DMA_TLB_MASK];
    uint8_t *host;

    if (!bytes || bytes > 4096 - (address & 4095)) {
        return NULL;
    }
    if (e->owner == s && e->gen == qatomic_read(&s->dma_tlb_gen) &&
        e->page_va == page) {
        return e->host + (address & 4095);
    }
    host = adreno_probe_ram(s, page, false, tables);
    if (!host) {
        return NULL;
    }
    e->owner = s;
    e->gen = qatomic_read(&s->dma_tlb_gen);
    e->page_va = page;
    e->host = host;
    return host + (address & 4095);
}

static bool adreno_sp_read_gpu(void *opaque, uint64_t address, void *data,
                               size_t bytes, AdrenoSPAccessIntent intent,
                               uint32_t *checked_permissions)
{
    QcomAdrenoA650State *s = opaque;
    MemTxAttrs attrs = { .secure = false, .user = true };

    *checked_permissions = 0;
    if ((intent != ADRENO_SP_SHADER_FETCH && intent != ADRENO_SP_DATA_READ) ||
        address > UINT64_MAX - bytes) {
        return false;
    }
    if (intent == ADRENO_SP_DATA_READ) {
        uint8_t *host = adreno_read_page(s, address, bytes);
        if (host) {
            memcpy(data, host, bytes);
            *checked_permissions = ADRENO_SP_CHECKED_READ;
            return true;
        }
    }
    if (address_space_read(s->dma_as, address, attrs, data, bytes) != MEMTX_OK) {
        s->dma_faults++;
        s->dma_faulted = true;
        return false;
    }
    *checked_permissions = ADRENO_SP_CHECKED_READ;
    /*
     * LOAD_STATE fills real instruction storage. Revalidate the current DMA
     * mapping before execution; the SMMU does not yet expose an XN intent.
     * Self-modified cached programs require a cache protocol not implemented
     * here. Reject changes within the loaded prefix; bytes beyond a shorter
     * preload (a cache preload may cover less than SP_CS_INSTR_SIZE) come
     * from this fetch. Executing stale or unchecked code is never allowed.
     */
    if (intent == ADRENO_SP_SHADER_FETCH && s->sp_shader &&
        address == s->sp_shader_va) {
        size_t loaded = MIN(bytes, s->sp_shader_bytes);

        if (memcmp(data, s->sp_shader, loaded)) {
            qemu_log_mask(LOG_GUEST_ERROR,
                          "adreno-a650: shader changed after LOAD_STATE\n");
            return false;
        }
    }
    return true;
}

/*
 * Like adreno_read_page(). Only for the submitting thread while it executes:
 * adreno_execute_end() tells the rest of the machine what was written.
 */
static uint8_t *adreno_write_page(QcomAdrenoA650State *s, uint64_t address)
{
    uint64_t page = address & ~UINT64_C(4095);
    unsigned slot = (page >> 12) % ADRENO_WRITE_PAGES;
    const uint8_t *tables[4];

    if (!s->write_page[slot].host || s->write_page[slot].va != page) {
        adreno_write_page_release(s, slot);
        s->write_page[slot].va = page;
        s->write_page[slot].host = adreno_probe_ram(s, page, true, tables);
        if (!s->write_page[slot].host) {
            return NULL;
        }
    }
    return s->write_page[slot].host + (address & 4095);
}

static bool adreno_sp_write_gpu(void *opaque, uint64_t address,
                                const void *data, size_t bytes,
                                AdrenoSPAccessIntent intent,
                                uint32_t *checked_permissions,
                                size_t *bytes_completed)
{
    QcomAdrenoA650State *s = opaque;
    MemTxAttrs attrs = { .secure = false, .user = true };
    const uint8_t *p = data;

    *checked_permissions = 0;
    *bytes_completed = 0;
    if (intent != ADRENO_SP_DATA_WRITE || address > UINT64_MAX - bytes) {
        return false;
    }
    /* Stop at the first failing page. A failed transaction has already
     * latched its syndrome and must never be retried byte by byte. */
    while (bytes) {
        size_t n = MIN(bytes, 4096 - (address & 4095));
        uint8_t *host = adreno_write_page(s, address);
        if (host) {
            memcpy(host, p, n);
        } else if (address_space_write(s->dma_as, address, attrs, p, n) != MEMTX_OK) {
            s->dma_faults++;
            s->dma_faulted = true;
            return false;
        }
        *bytes_completed += n;
        *checked_permissions = ADRENO_SP_CHECKED_WRITE;
        bytes -= n;
        p += n;
        address += n;
    }
    return true;
}

static void *adreno_raster_worker(void *opaque)
{
    QcomAdrenoA650State *s = opaque;
    uint64_t seen_gen = 0;

    rcu_register_thread();
    qemu_mutex_lock(&s->pool_lock);
    for (;;) {
        while (!s->pool_shutdown && s->pool_gen == seen_gen) {
            qemu_cond_wait(&s->pool_work_cond, &s->pool_lock);
        }
        if (s->pool_shutdown) {
            break;
        }
        seen_gen = s->pool_gen;
        void (*fn)(void *, unsigned) = s->pool_fn;
        void *ctx = s->pool_ctx;
        unsigned count = s->pool_count;
        qemu_mutex_unlock(&s->pool_lock);

        for (;;) {
            unsigned idx = qatomic_fetch_inc(&s->pool_next);
            if (idx >= count) {
                break;
            }
            fn(ctx, idx);
        }

        qemu_mutex_lock(&s->pool_lock);
        s->pool_done++;
        if (s->pool_done == s->pool_size) {
            qemu_cond_signal(&s->pool_done_cond);
        }
    }
    qemu_mutex_unlock(&s->pool_lock);
    rcu_unregister_thread();
    return NULL;
}

static void adreno_sp_parallel_for(void *opaque, unsigned count,
                                   void (*fn)(void *ctx, unsigned index),
                                   void *ctx)
{
    QcomAdrenoA650State *s = opaque;
    unsigned workers;

    if (count <= 1) {
        if (count == 1) {
            fn(ctx, 0);
        }
        return;
    }
    if (!s->pool_threads) {
        unsigned ncpu = g_get_num_processors();
        workers = ncpu > 1 ? (ncpu > 8 ? 8 : ncpu) - 1 : 0;
        if (workers > 0) {
            s->pool_size = workers;
            s->pool_threads = g_new0(QemuThread, workers);
            for (unsigned i = 0; i < workers; i++) {
                char name[32];
                snprintf(name, sizeof(name), "adreno-r%u", i);
                qemu_thread_create(&s->pool_threads[i], name,
                                   adreno_raster_worker, s,
                                   QEMU_THREAD_JOINABLE);
            }
        }
    }
    if (!s->pool_size) {
        for (unsigned i = 0; i < count; i++) {
            fn(ctx, i);
        }
        return;
    }

    qatomic_set(&s->dma_tlb_gen, s->dma_tlb_gen + 1);
    qemu_mutex_lock(&s->pool_lock);
    s->pool_fn = fn;
    s->pool_ctx = ctx;
    s->pool_count = count;
    qatomic_set(&s->pool_next, 0);
    s->pool_done = 0;
    s->pool_gen++;
    qemu_cond_broadcast(&s->pool_work_cond);
    qemu_mutex_unlock(&s->pool_lock);

    /* Caller also steals chunks so all N cores stay busy. */
    for (;;) {
        unsigned idx = qatomic_fetch_inc(&s->pool_next);
        if (idx >= count) {
            break;
        }
        fn(ctx, idx);
    }

    qemu_mutex_lock(&s->pool_lock);
    while (s->pool_done < s->pool_size) {
        qemu_cond_wait(&s->pool_done_cond, &s->pool_lock);
    }
    qemu_mutex_unlock(&s->pool_lock);
    qatomic_set(&s->dma_tlb_gen, s->dma_tlb_gen + 1);
}

static bool adreno_sp_acquire(void *opaque, const AdrenoSPConfig *config,
                              const uint32_t group[3],
                              AdrenoSPGroupStorage *storage)
{
    QcomAdrenoA650State *s = opaque;

    if (config->local_invocations > A650_SP_MAX_FIBERS ||
        config->shared_bytes > A650_SP_LOCAL_BYTES) {
        return false;
    }
    /*
     * A bounded serial execution unit owns persistent storage. Logical
     * workgroups are not incorrectly identified with the physical SP cores.
     * In particular, dispatching six groups proves no whole-GPU security wipe.
     */
    s->sp_state_used = true;
    *storage = (AdrenoSPGroupStorage) {
        .fibers = s->sp_fibers,
        .fiber_capacity = A650_SP_MAX_FIBERS,
        .local_memory = s->sp_local,
        .local_capacity = A650_SP_LOCAL_BYTES,
        .shared_registers = s->sp_shared,
        .shared_register_capacity = ADRENO_IR3_SHARED_DWORDS,
    };
    /* The Vulkan executor knows no validity map: it gets no constants. */
    if (!s->use_vulkan) {
        const AdrenoStageConstants *c = &s->stage_constants[2];

        storage->constants = c->value;
        storage->constant_dwords = A650_STAGE_CONSTANT_DWORDS;
        storage->constant_valid = c->valid;
    }
    /* SP_MODE_CNTL resets to 0; an explicit zero selects packed constants too. */
    storage->half_constants = s->regs[SP_MODE_CNTL] & 1 ?
        ADRENO_IR3_HALF_CONST_DEMOTED : ADRENO_IR3_HALF_CONST_PACKED;
    return true;
}

static void adreno_sp_finish(void *opaque, const uint32_t group[3],
                             const AdrenoSPGroupStorage *storage, bool completed)
{
    /* Caller-owned registers and local RAM remain intact on success or fault. */
}

static bool adreno_shader_constants(void *opaque, unsigned state_block,
    const uint32_t **values, const uint8_t **valid, size_t *capacity)
{
    QcomAdrenoA650State *s = opaque;
    unsigned stage;

    if (state_block != 8 && state_block != 12 && state_block != 13) {
        return false;
    }
    stage = state_block == 8 ? 0 : state_block - 11;
    if (s->stage_constants[stage].remaining) {
        return false;
    }
    *values = s->stage_constants[stage].value;
    *valid = s->stage_constants[stage].valid;
    *capacity = A650_STAGE_CONSTANT_DWORDS;
    return true;
}

static bool adreno_sp_shared_consts_enabled(void *opaque)
{
    QcomAdrenoA650State *s = opaque;

    return s->regs[HLSQ_SHARED_CONSTS] & 1;
}

static const AdrenoSPOps adreno_sp_ops = {
    .read_reg = adreno_sp_read_reg,
    .shared_consts_enabled = adreno_sp_shared_consts_enabled,
    .read_gpu = adreno_sp_read_gpu,
    .write_gpu = adreno_sp_write_gpu,
    .acquire_workgroup = adreno_sp_acquire,
    .finish_workgroup = adreno_sp_finish,
    .shader_constants = adreno_shader_constants,
    .release_ram = adreno_release_ram,
    .probe_ram = adreno_probe_ram,
    .parallel_for = adreno_sp_parallel_for,
};

static int adreno_load_constant_word(QcomAdrenoA650State *s, uint32_t reg,
                                     uint32_t value)
{
    /* FS and CS loads share the port; only one of them can be open. */
    AdrenoStageConstants *c = &s->stage_constants[
        reg != HLSQ_LOAD_STATE_FRAG_DATA ? 0 :
        s->stage_constants[2].remaining ? 2 : 1];

    if (!c->remaining || s->faulted || s->dma_faulted) {
        return adreno_unknown(s, reg, true, value);
    }
    c->value[c->next] = value;
    c->valid[c->next++] = 1;
    c->remaining--;
    return 0;
}

static int adreno_load_state(QcomAdrenoA650State *s, uint32_t reg,
                             uint32_t command)
{
    unsigned type = (command >> 14) & 3;
    unsigned source = (command >> 16) & 3;
    unsigned block = (command >> 18) & 15;
    unsigned stage = reg == HLSQ_LOAD_STATE_FRAG_CMD;
    uint32_t first = (command & 0x3fff) * 4;
    uint32_t count = (command >> 22) * 4;
    bool compute = stage && block == 13;
    AdrenoStageConstants *c = &s->stage_constants[compute ? 2 : stage];
    uint64_t address = adreno_pair(s, reg + 1);

    if (s->faulted || s->dma_faulted || (stage ?
        s->stage_constants[1].remaining || s->stage_constants[2].remaining :
        s->stage_constants[0].remaining)) {
        return adreno_unknown(s, reg, true, command);
    }
    /*
     * SS6_BINDLESS is the descriptor-cache prefetch Mesa emits in pipeline
     * bind state. This model has no descriptor cache: descriptors are read
     * from guest memory on every use, so the prefetch changes no descriptor
     * or result. Validate the request (existing block, DST_OFF 0, a set index
     * in the five bindless bases) and record it as consumed state.
     */
    if (stage && source == 1) {
        unsigned dst_off = command & 0x3fff;
        unsigned units = command >> 22;
        unsigned base = (address >> 28) & 0xf;

        if (block == 6 || block == 7 || dst_off || !units ||
            (address >> 32) || base >= 5) {
            return adreno_unknown(s, reg, true, command);
        }
        s->regs[reg] = command;
        s->sp_state_used = true;
        adreno_busy(s, true);
        return 0;
    }
    if (stage && type == 0) {
        return adreno_sp_load_shader(s, command);
    }
    /*
     * SB6_FS_TEX, ST6_CONSTANTS, SS6_INDIRECT: texture descriptors that are not
     * bindless. The raster model reads them from SP_PS_TEXMEMOBJ_BASE, so the
     * load is a fill of the cache; a draw checks that both are one table.
     */
    if (s->extended_3d_g6 && stage && block == 4 && type == 1 && source == 2 &&
        !first && count && !(address & 63) && address &&
        address <= UINT64_MAX - (uint64_t)count * 16) {
        for (unsigned i = 0; i < count / 4; i++) {
            uint32_t word;
            if (adreno_dma_read(s, address + i * 64, false, &word)) {
                return -1;
            }
        }
        s->fs_tex_va = address;
        s->sp_state_used = true;
        s->regs[reg] = command;
        return 0;
    }
    /*
     * HLSQ_SHARED_CONSTS maps the separate shared constant pool to
     * c504..c511. Mesa fills it through CP_LOAD_STATE6_FRAG with SS6_DIRECT,
     * SB6_UAV and ST6_UBO/ST6_UAV; DST_OFF and NUM_UNIT count DWORDs.
     */
    if (stage && source == 0 && block == 14 &&
        (type == 2 || type == 3) && (s->regs[HLSQ_SHARED_CONSTS] & 1)) {
        unsigned offset = command & 0x3fff;
        unsigned units = command >> 22;

        if (!units || offset > ADRENO_SP_SHARED_CONST_DWORDS ||
            units > ADRENO_SP_SHARED_CONST_DWORDS - offset) {
            return adreno_unknown(s, reg, true, command);
        }
        c = &s->stage_constants[2];
        c->next = ADRENO_SP_SHARED_CONST_BASE_DWORD + offset;
        c->remaining = units;
        s->regs[reg] = command;
        s->sp_state_used = true;
        adreno_busy(s, true);
        return 0;
    }
    /* Mesa adreno_pm4.xml: ST6_CONSTANTS, direct/indirect VS, FS or CS vec4s. */
    if (type != 1 || (block != (stage ? 12 : 8) && !compute) ||
        (source != 0 && source != 2) || !count ||
        first >= A650_STAGE_CONSTANT_DWORDS ||
        count > A650_STAGE_CONSTANT_DWORDS - first ||
        /* Ordinary CS uploads must never populate the shared pool. */
        (compute && first < ADRENO_SP_SHARED_CONST_BASE_DWORD +
                            ADRENO_SP_SHARED_CONST_DWORDS &&
         first + count > ADRENO_SP_SHARED_CONST_BASE_DWORD) ||
        /* fd6_const.cc's indirect subset uses four-vec4 aligned ranges. */
        (source == 2 && ((first & 15) || (count & 15) || (address & 15) ||
                        address > UINT64_MAX - (uint64_t)count * 4))) {
        return adreno_unknown(s, reg, true, command);
    }
    c->next = first;
    c->remaining = count;
    s->regs[reg] = command;
    s->sp_state_used = true;
    adreno_busy(s, true);
    if (source == 2) {
        /* Keep the actually loaded prefix if a later GPU-VA read faults. */
        while (c->remaining) {
            uint32_t word;
            if (adreno_dma_read(s, address, false, &word)) {
                return -1;
            }
            c->value[c->next] = word;
            c->valid[c->next++] = 1;
            c->remaining--;
            address += 4;
        }
    }
    return 0;
}

static int adreno_sp_load_shader(QcomAdrenoA650State *s, uint32_t command)
{
    unsigned offset = command & 0x3fff;
    unsigned type = (command >> 14) & 3;
    unsigned source = (command >> 16) & 3;
    unsigned block = (command >> 18) & 15;
    size_t bytes = (size_t)(command >> 22) * 128;
    uint64_t address = adreno_pair(s, HLSQ_LOAD_STATE_FRAG_ADDR);
    MemTxAttrs attrs = { .secure = false, .user = true };
    uint8_t *program;

    /* Native CS_SHADER, ST6_SHADER, SS6_INDIRECT, destination instruction 0. */
    if (offset || type || source != 2 || block != 13 || !bytes ||
        bytes > A650_SP_SHADER_BYTES || (address & 15) ||
        address > UINT64_MAX - bytes) {
        return adreno_unknown(s, HLSQ_LOAD_STATE_FRAG_CMD, true, command);
    }
    program = g_try_malloc(bytes);
    if (!program) {
        return -1;
    }
    if (address_space_read(s->dma_as, address, attrs, program, bytes) != MEMTX_OK) {
        g_free(program);
        s->dma_faults++;
        s->dma_faulted = true;
        return -1;
    }
    g_free(s->sp_shader);
    s->sp_shader = program;
    s->sp_shader_bytes = bytes;
    s->sp_shader_va = address;
    s->sp_state_used = true;
    s->regs[HLSQ_LOAD_STATE_FRAG_CMD] = command;
    return 0;
}

static AdrenoSPStatus adreno_vulkan_group(void *opaque,
    const AdrenoSPConfig *config, AdrenoSPGroupStorage *storage,
    const uint8_t *shader, uint64_t *budget, AdrenoSPResult *result)
{
    QcomAdrenoA650State *s = opaque;
    return adreno_vulkan_execute_group(&s->vulkan, config, storage,
                                       shader, budget, result);
}

static int adreno_sp_dispatch(QcomAdrenoA650State *s)
{
    static const AdrenoSPLimits default_limits = ADRENO_SP_DEFAULT_LIMITS;
    static const AdrenoSPLimits extended_limits = {
        1024 * 1024, 262144, 16 * 1024 * 1024, UINT64_C(4096000000), true
    };
    const AdrenoSPLimits *limits = s->extended_3d_g6 ?
                                   &extended_limits : &default_limits;
    AdrenoSPStatus status;
    g_autofree char *message = NULL;

    if (s->faulted || s->dma_faulted || adreno_constants_pending(s)) {
        return -1;
    }
    /*
     * A dispatch always fetches the program from SP_CS_BASE, with or without
     * a load. The loaded copy is only compared: the bytes in
     * adreno_sp_read_gpu(), the address here. Which program silicon runs if
     * the addresses differ is not known, so that is refused.
     */
    if (s->sp_shader &&
        s->sp_shader_va != adreno_pair(s, ADRENO_SP_CS_OBJ_START)) {
        s->sp_faults++;
        message = g_strdup_printf("SP program load at 0x%" PRIx64
                                  " is not SP_CS_BASE 0x%" PRIx64,
                                  s->sp_shader_va,
                                  adreno_pair(s, ADRENO_SP_CS_OBJ_START));
        adreno_fault(s, CP_INT_HW_FAULT, message);
        return -1;
    }
    AdrenoSPOps ops = adreno_sp_ops;
    if (s->use_vulkan) {
        ops.execute_workgroup = adreno_vulkan_group;
    }
    adreno_busy(s, true);
    adreno_execute_begin(s);
    status = adreno_sp_compute_dispatch(&ops, s, limits, &s->sp_result);
    adreno_execute_end(s);
    s->sp_instructions += s->sp_result.instructions;
    s->sp_global_bytes_read += s->sp_result.global_bytes_read;
    s->sp_global_bytes_written += s->sp_result.global_bytes_written;
    if (status != ADRENO_SP_COMPLETE) {
        s->sp_faults++;
        if (status == ADRENO_SP_BACKEND_FAULT) {
            qemu_log_mask(LOG_GUEST_ERROR, "adreno-a650: Vulkan backend: %s\n",
                          s->vulkan.error);
        }
        message = g_strdup_printf("SP %s: reg=0x%x va=0x%" PRIx64
                                  " pc=0x%" PRIx64 " instruction=0x%" PRIx64,
                                  adreno_sp_status_name(status),
                                  s->sp_result.fault_register,
                                  s->sp_result.fault_address,
                                  s->sp_result.fault_pc,
                                  s->sp_result.fault_instruction);
        adreno_fault(s, s->dma_faulted ? CP_INT_AHB_ERROR : CP_INT_HW_FAULT,
                      message);
        return -1;
    }
    s->sp_dispatches++;
    s->sp_invocations += s->sp_result.invocations_completed;
    /* Compute completion is not an interrupt, rendering fence or secure ACK. */
    return 0;
}


static int adreno_raster_dispatch(QcomAdrenoA650State *s)
{
    AdrenoRasterLimits limits = ADRENO_RASTER_DEFAULT_LIMITS;
    AdrenoRasterStatus status;
    g_autofree char *message = NULL;

    if (s->faulted || s->dma_faulted || adreno_constants_pending(s)) {
        return -1;
    }
    if (s->fs_tex_va && (s->regs[SP_PS_CONFIG] >> 9 & 0xff) &&
        s->fs_tex_va != adreno_pair(s, SP_PS_TEXMEMOBJ_BASE)) {
        return adreno_unknown(s, SP_PS_TEXMEMOBJ_BASE, false, s->fs_tex_va);
    }
    if (s->extended_3d_g6) {
        /* Allow a 1024 x 1024 draw averaging 8192 instructions per pixel. */
        limits.instruction_budget = UINT64_C(8192) * 1024 * 1024;
    }
    adreno_busy(s, true);
    adreno_execute_begin(s);
    status = adreno_raster_draw_caps(&adreno_sp_ops, s, &limits,
                                     adreno_raster_caps(s),
                                     &s->raster_result);
    adreno_execute_end(s);
    s->raster_instructions += s->raster_result.instructions;
    s->raster_color_bytes += s->raster_result.color_bytes_written;
    s->raster_triangles_culled += s->raster_result.triangles_culled;
    s->raster_instances += s->raster_result.instances_completed;
    s->raster_indices_fetched += s->raster_result.indices_fetched;
    s->raster_depth_failed += s->raster_result.fragments_depth_failed;
    s->raster_stencil_failed += s->raster_result.fragments_stencil_failed;
    s->raster_depth_bytes += s->raster_result.depth_bytes_written;
    s->raster_stencil_bytes += s->raster_result.stencil_bytes_written;
    s->raster_texture_samples += s->raster_result.texture_samples;
    s->raster_texture_bytes += s->raster_result.texture_bytes_read;
    s->raster_ubwc_blocks_written += s->raster_result.ubwc_blocks_written;
    s->raster_ubwc_blocks_read += s->raster_result.ubwc_blocks_read;
    s->raster_ubwc_fast_clears += s->raster_result.ubwc_fast_clears;
    s->raster_fragments_killed += s->raster_result.fragments_killed;
    s->raster_bindless_samples += s->raster_result.bindless_samples;
    s->raster_depth_exports += s->raster_result.depth_exports;
    s->raster_fragments_attempted += s->raster_result.fragments_attempted;
    if (status != ADRENO_RASTER_COMPLETE) {
        s->raster_faults++;
        message = g_strdup_printf("raster %s: stage=%u reg=0x%x value=0x%x "
                                  "va=0x%" PRIx64 " pc=0x%" PRIx64
                                  " op=0x%" PRIx64 " ir3=%u "
                                  "tex=%08x:%08x:%08x:%08x:%08x:%08x",
                                  adreno_raster_status_name(status),
                                  (unsigned)s->raster_result.stage,
                                  s->raster_result.fault_register,
                                  s->raster_result.fault_register_value,
                                  s->raster_result.fault_address,
                                  s->raster_result.fault_pc,
                                  s->raster_result.fault_instruction,
                                  (unsigned)s->raster_result.ir3_status,
                                  s->raster_result.fault_descriptor[0],
                                  s->raster_result.fault_descriptor[1],
                                  s->raster_result.fault_descriptor[2],
                                  s->raster_result.fault_descriptor[3],
                                  s->raster_result.fault_descriptor[4],
                                  s->raster_result.fault_descriptor[5]);
        adreno_fault(s, s->dma_faulted ? CP_INT_AHB_ERROR : CP_INT_HW_FAULT,
                      message);
        return -1;
    }
    s->raster_draws++;
    s->raster_fragments += s->raster_result.fragments_completed;
    /* Native raster bytes are not DPU scanout or a display completion. */
    return 0;
}

static int adreno_a2d_dispatch(QcomAdrenoA650State *s)
{
    static const char *const names[] = {
        "complete", "register-fault", "unsupported-state", "memory-fault"
    };
    g_autofree char *message = NULL;
    AdrenoA2DResult r;
    AdrenoA2DStatus status;

    if (s->faulted || s->dma_faulted) {
        return -1;
    }
    adreno_execute_begin(s);
    status = adreno_a2d_blit(&adreno_sp_ops, s, &r);
    adreno_execute_end(s);
    s->a2d_pixels += r.pixels;
    if (status != ADRENO_A2D_COMPLETE) {
        s->a2d_faults++;
        message = g_strdup_printf("2D blit %s: reg=0x%x value=0x%x va=0x%" PRIx64,
                                  names[status], r.fault_register,
                                  r.fault_register_value, r.fault_address);
        adreno_fault(s, s->dma_faulted ? CP_INT_AHB_ERROR : CP_INT_HW_FAULT,
                      message);
        return -1;
    }
    s->a2d_blits++;
    return 0;
}

/*
 * The unchanged SQE runs CP_BLIT as CP_2D_EVENT_START, then BLIT_OP_SCALE_2D
 * and CONTEXT_DONE_2D to HLSQ and PC each, then CP_2D_EVENT_END. Accept that
 * order only; the blit executes at the PC event and is complete there.
 */
static int adreno_blit_event(QcomAdrenoA650State *s, uint32_t reg, uint32_t value)
{
    static const struct { uint32_t reg, event; } order[] = {
        { CP_2D_EVENT_START, 0 }, { HLSQ_2D_EVENT_CMD, 0x2a },
        { PC_2D_EVENT_CMD, 0x2a }, { HLSQ_2D_EVENT_CMD, 0x2b },
        { PC_2D_EVENT_CMD, 0x2b }, { CP_2D_EVENT_END, 0 },
    };

    uint32_t state = reg == CP_2D_EVENT_START || reg == CP_2D_EVENT_END ?
                     value : value >> 8;

    if (reg == CP_2D_EVENT_START) {
        s->blit_state_id = value;
    }
    if (!s->extended_3d_g6 || s->pipeline_phase != PIPELINE_IDLE ||
        s->faulted || s->dma_faulted || order[s->blit_phase].reg != reg ||
        value & ~UINT32_C(0xffff) || state != s->blit_state_id ||
        (reg != CP_2D_EVENT_START && reg != CP_2D_EVENT_END &&
         (value & 0xff) != order[s->blit_phase].event)) {
        return adreno_unknown(s, reg, true, value);
    }
    if (s->blit_phase == 2 && adreno_a2d_dispatch(s)) {
        return -1;
    }
    s->blit_phase = (s->blit_phase + 1) % ARRAY_SIZE(order);
    return 0;
}

static int adreno_pipe_write(void *opaque, uint32_t reg, uint32_t value)
{
    QcomAdrenoA650State *s = opaque;
    unsigned type = value & PIPE_EVENT_TYPE_MASK;

    if (reg == PIPE_EVENT_CMD && type == 2) {
        trace_adreno_a650_draw_write(reg, value, s->pipeline_phase,
                                     s->event_state_id, s->regs[0x8822]);
    }
    if (reg == PIPE_EVENT_CMD && type &&
        !(value & ~(PIPE_EVENT_TYPE_MASK | PIPE_EVENT_TS_WRITE |
                    PIPE_EVENT_FLUSH_DECR | PIPE_EVENT_TS_DECR)) &&
        (!(value & PIPE_EVENT_TS_DECR) || s->event_ts_reference) &&
        (value == type || (type == 1 && (value & PIPE_EVENT_TS_WRITE))) &&
        s->pipeline_phase == PIPELINE_IDLE && !s->faulted && !s->dma_faulted) {
        s->event_type = type;
        s->event_code = 0;
        s->event_cmd = value;
        s->event_ts_valid = 0;
        memset(s->event_ts, 0, sizeof(s->event_ts));
        s->pipeline_phase = PIPELINE_ARMED;
        s->sp_state_used = true;
        return 0;
    }
    if (reg >= PIPE_EVENT_TS_ADDR && reg <= PIPE_EVENT_TS_DATA &&
        s->pipeline_phase == PIPELINE_ARMED &&
        (s->event_cmd & PIPE_EVENT_TS_WRITE) &&
        !s->faulted && !s->dma_faulted) {
        /* TIMESTAMP (bit 1) and other event sources remain unsupported. */
        if (reg == PIPE_EVENT_TS_CTRL && !adreno_event_ts_code(value)) {
            return adreno_unknown(s, reg, true, value);
        }
        s->event_ts[reg - PIPE_EVENT_TS_ADDR] = value;
        s->event_ts_valid |= 1u << (reg - PIPE_EVENT_TS_ADDR);
        return 0;
    }
    if ((reg == 0x80 || reg == 0x81 || reg == 0x82 || reg == 0x84) &&
        s->pipeline_phase == PIPELINE_IDLE && !s->faulted && !s->dma_faulted) {
        return 0;
    }
    /* Unsupported events, timestamps or draw states never emit a completion. */
    return adreno_unknown(s, reg, true, value);
}

static int adreno_secure_mode(void *opaque, uint32_t mode)
{
    /*
     * SETSECURE asks the zap shader to switch secure mode. This board has no
     * authenticated zap shader (no PAS 13 load exists), so no switch takes
     * place and the SQE does not skip: the firmware's own failure path runs.
     * That is what the tablet does before its zap load: its SQE startup asks
     * for mode 2, and CP_ME_INIT and CP_MEM_WRITE then execute (UniXNU's
     * GpuProbe mode 9, run on the TB371FC on 2026-10-24).
     */
    (void)opaque;
    (void)mode;
    return 0;
}

static const QcomAdrenoSqeOps adreno_sqe_ops = {
    .instr_read32 = adreno_instruction_read,
    .mem_read32 = adreno_memory_read,
    .mem_write32 = adreno_memory_write,
    .gpu_read32 = adreno_gpu_read,
    .gpu_write32 = adreno_gpu_write,
    .gpu_frontend_write32 = adreno_gpu_frontend_write,
    .gpu_draw_control32 = adreno_gpu_draw_control,
    .gpu_user_write32 = adreno_gpu_user_write,
    .fifo_read32 = adreno_fifo_read,
    .pipe_write32 = adreno_pipe_write,
    .secure_mode = adreno_secure_mode,
};

static void adreno_run(QcomAdrenoA650State *s)
{
    qatomic_set(&s->dma_tlb_gen, s->dma_tlb_gen + 1);
    QcomAdrenoSqeResult result;
    uint64_t raster_faults = s->raster_faults;
    uint64_t a2d_faults = s->a2d_faults;

    if (!adreno_enabled(s) || !s->started || s->faulted) {
        return;
    }
    result = qcom_adreno_sqe_run(s->sqe, SQE_RUN_BUDGET);
    adreno_sync_cache_flush_pending(s);
    s->firmware_steps = qcom_adreno_sqe_steps(s->sqe);
    s->firmware_pc = qcom_adreno_sqe_pc(s->sqe);
    s->event_ts_pending = qcom_adreno_sqe_control(s->sqe, 0x03b);
    s->firmware_instruction = qcom_adreno_sqe_instruction(s->sqe);
    switch (result) {
    case QCOM_ADRENO_SQE_FAULT:
        /* A rejected draw or blit already raised its precise CP interrupt.
         * The failed PC_DRAW_CMD or PC_2D_EVENT_CMD write stops the SQE. */
        if (s->raster_faults != raster_faults || s->a2d_faults != a2d_faults) {
            return;
        }
        adreno_fault(s, s->dma_faulted ? CP_INT_AHB_ERROR : CP_INT_UCODE_ERROR,
                      qcom_adreno_sqe_fault(s->sqe));
        return;
    case QCOM_ADRENO_SQE_RUNNABLE:
        adreno_busy(s, true);
        adreno_schedule(s);
        return;
    case QCOM_ADRENO_SQE_WAIT_INPUT:
        adreno_busy(s, s->pipeline_phase != PIPELINE_IDLE ||
                       s->frontend_draw_words ||
                       adreno_constants_pending(s) ||
                       s->regs[CP_RB_RPTR] != s->regs[CP_RB_WPTR]);
        /* The producer's next WPTR write wakes the actual input front end. */
        return;
    case QCOM_ADRENO_SQE_HALTED:
        return;
    }
}

static void *adreno_cp_thread(void *opaque)
{
    QcomAdrenoA650State *s = opaque;

    rcu_register_thread();
    bql_lock();
    while (!s->cp_shutdown) {
        if (!s->cp_pending || !runstate_is_running()) {
            qemu_cond_wait_bql(&s->cp_work_cond);
            continue;
        }
        s->cp_pending = false;
        s->cp_running = true;
        adreno_run(s);
        s->cp_running = false;
        qemu_cond_broadcast(&s->cp_idle_cond);
    }
    bql_unlock();
    rcu_unregister_thread();
    return NULL;
}

static void adreno_run_timer(void *opaque)
{
    QcomAdrenoA650State *s = opaque;

    if (qtest_enabled()) {
        /* clock_step answers when the work of that time is done. */
        adreno_run(s);
        return;
    }
    s->cp_pending = true;
    if (!s->cp_started) {
        s->cp_started = true;
        qemu_thread_create(&s->cp_thread, "adreno-cp", adreno_cp_thread, s,
                           QEMU_THREAD_JOINABLE);
    }
    qemu_cond_signal(&s->cp_work_cond);
}

/* A stopped machine must not change: let the command processor finish. */
static void adreno_vm_state_change(void *opaque, bool running, RunState state)
{
    QcomAdrenoA650State *s = opaque;

    if (running) {
        qemu_cond_signal(&s->cp_work_cond);
        return;
    }
    while (s->cp_running) {
        qemu_cond_wait_bql(&s->cp_idle_cond);
    }
}

static MemTxResult adreno_mmio_read(void *opaque, hwaddr offset,
                                   uint64_t *value, unsigned size,
                                   MemTxAttrs attrs)
{
    uint32_t word = 0;
    int ret = adreno_register_read(opaque, offset / 4, &word);

    *value = word;
    return ret ? MEMTX_ERROR : MEMTX_OK;
}

static MemTxResult adreno_mmio_write(void *opaque, hwaddr offset,
                                    uint64_t value, unsigned size,
                                    MemTxAttrs attrs)
{
    /* A draw reads none of these three; everything else waits for its end. */
    if (offset / 4 != CP_RB_WPTR && offset / 4 != RBBM_INT_CLEAR_CMD &&
        offset / 4 != RBBM_INT_0_MASK) {
        adreno_wait_executed(opaque);
    }
    return adreno_register_write(opaque, offset / 4, value) ?
           MEMTX_ERROR : MEMTX_OK;
}

static const MemoryRegionOps adreno_mmio_ops = {
    .read_with_attrs = adreno_mmio_read,
    .write_with_attrs = adreno_mmio_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 4, .max_access_size = 4 },
    .impl = { .min_access_size = 4, .max_access_size = 4 },
};

static void adreno_reset(DeviceState *dev)
{
    QcomAdrenoA650State *s = QCOM_ADRENO_A650(dev);

    adreno_wait_executed(s);
    timer_del(s->run_timer);
    s->cp_pending = false;
    if (s->sqe) {
        qcom_adreno_sqe_reset(s->sqe);
    }
    adreno_sync_cache_flush_pending(s);
    memset(s->regs, 0, sizeof(s->regs));
    s->regs[CP_SQE_CNTL] = CP_SQE_ENABLE | CP_SQE_HALT;
    s->started = s->faulted = s->base_changed = s->dma_faulted = false;
    s->pipeline_phase = PIPELINE_IDLE;
    s->blit_phase = s->blit_state_id = 0;
    s->event_state_id = 0;
    s->event_type = s->event_code = 0;
    s->event_cmd = s->event_ts_valid = 0;
    memset(s->event_ts, 0, sizeof(s->event_ts));
    s->frontend_draw_words = 0;
    s->frontend_sequence = 0;
    s->frontend_draw_published = false;
    memset(s->frontend_draw, 0, sizeof(s->frontend_draw));
    g_clear_pointer(&s->sp_shader, g_free);
    s->sp_shader_bytes = 0;
    for (unsigned i = 0; i < ARRAY_SIZE(s->stage_constants); i++) {
        s->stage_constants[i].next = s->stage_constants[i].remaining = 0;
        /* Reset retention is unproven: require explicit loads again. This
         * invalidates our knowledge, without inventing a zero-filled SRAM. */
        memset(s->stage_constants[i].valid, 0,
               sizeof(s->stage_constants[i].valid));
    }
    /* A CP reset must not masquerade as a shader-register/local-RAM wipe. */
    s->counter_epoch_ns = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    s->firmware_pc = s->firmware_instruction = s->firmware_steps = 0;
    s->event_ts_writes = s->event_ts_pending = 0;
    adreno_busy(s, false);
    adreno_update_irq(s);
}

static int adreno_pre_save(void *opaque)
{
    QcomAdrenoA650State *s = opaque;

    if (s->use_vulkan) {
        error_report("adreno-a650: external Vulkan session migration is unsupported");
        return -EINVAL;
    }
    if (s->started || s->sp_state_used) {
        error_report("adreno-a650: active SQE/SP migration requires native "
                     "state serialization, which is not implemented");
        return -EINVAL;
    }
    return 0;
}

static int adreno_pre_load(void *opaque)
{
    QcomAdrenoA650State *s = opaque;

    s->g1_subsection_loaded = false;
    s->g2_subsection_loaded = false;
    s->g3_subsection_loaded = false;
    s->g4_subsection_loaded = false;
    s->g5_subsection_loaded = false;
    s->g6_subsection_loaded = false;
    s->event_ts_subsection_loaded = false;
    s->ib_submit_subsection_loaded = false;
    return 0;
}

static int adreno_post_load(void *opaque, int version)
{
    QcomAdrenoA650State *s = opaque;

    (void)version;
    if (s->started) {
        return -EINVAL;
    }
    if (s->extended_3d_g1 != s->g1_subsection_loaded) {
        error_report("adreno-a650: extended-3d-g1 profile mismatch on migration");
        return -EINVAL;
    }
    if (s->extended_3d_g2 != s->g2_subsection_loaded) {
        error_report("adreno-a650: extended-3d-g2 profile mismatch on migration");
        return -EINVAL;
    }
    if (s->extended_3d_g3 != s->g3_subsection_loaded) {
        error_report("adreno-a650: extended-3d-g3 profile mismatch on migration");
        return -EINVAL;
    }
    if (s->extended_3d_g4 != s->g4_subsection_loaded) {
        error_report("adreno-a650: extended-3d-g4 profile mismatch on migration");
        return -EINVAL;
    }
    if (s->extended_3d_g5 != s->g5_subsection_loaded) {
        error_report("adreno-a650: extended-3d-g5 profile mismatch on migration");
        return -EINVAL;
    }
    if (s->extended_3d_g6 != s->g6_subsection_loaded) {
        error_report("adreno-a650: extended-3d-g6 profile mismatch on migration");
        return -EINVAL;
    }
    if (s->event_ts_reference != s->event_ts_subsection_loaded) {
        error_report("adreno-a650: event-ts-reference profile mismatch on migration");
        return -EINVAL;
    }
    if (s->ib_submit_reference != s->ib_submit_subsection_loaded) {
        error_report("adreno-a650: ib-submit-reference profile mismatch on migration");
        return -EINVAL;
    }
    qcom_adreno_sqe_reset(s->sqe);
    adreno_sync_cache_flush_pending(s);
    s->event_ts_writes = s->event_ts_pending = 0;
    adreno_update_irq(s);
    qemu_set_irq(s->busy_irq, s->busy);
    return 0;
}

static bool adreno_3d_g1_needed(void *opaque)
{
    return ((QcomAdrenoA650State *)opaque)->extended_3d_g1;
}

static int adreno_3d_g1_post_load(void *opaque, int version_id)
{
    QcomAdrenoA650State *s = opaque;

    (void)version_id;
    if (!s->extended_3d_g1 || s->g1_profile != 0x41364731u) {
        error_report("adreno-a650: extended-3d-g1 profile mismatch on migration");
        return -EINVAL;
    }
    s->g1_subsection_loaded = true;
    return 0;
}

static const VMStateDescription vmstate_adreno_3d_g1 = {
    .name = TYPE_QCOM_ADRENO_A650 "/3d-g1",
    .version_id = 1,
    .minimum_version_id = 1,
    .needed = adreno_3d_g1_needed,
    .post_load = adreno_3d_g1_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32(g1_profile, QcomAdrenoA650State),
        VMSTATE_END_OF_LIST()
    },
};

static bool adreno_3d_g2_needed(void *opaque)
{
    return ((QcomAdrenoA650State *)opaque)->extended_3d_g2;
}

static int adreno_3d_g2_post_load(void *opaque, int version_id)
{
    QcomAdrenoA650State *s = opaque;

    (void)version_id;
    if (!s->extended_3d_g2 || s->g2_profile != 0x41364732u) {
        error_report("adreno-a650: extended-3d-g2 profile mismatch on migration");
        return -EINVAL;
    }
    s->g2_subsection_loaded = true;
    return 0;
}

static const VMStateDescription vmstate_adreno_3d_g2 = {
    .name = TYPE_QCOM_ADRENO_A650 "/3d-g2",
    .version_id = 1,
    .minimum_version_id = 1,
    .needed = adreno_3d_g2_needed,
    .post_load = adreno_3d_g2_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32(g2_profile, QcomAdrenoA650State),
        VMSTATE_END_OF_LIST()
    },
};

static bool adreno_3d_g3_needed(void *opaque)
{
    return ((QcomAdrenoA650State *)opaque)->extended_3d_g3;
}

static int adreno_3d_g3_post_load(void *opaque, int version_id)
{
    QcomAdrenoA650State *s = opaque;

    (void)version_id;
    if (!s->extended_3d_g3 || s->g3_profile != 0x41364733u) {
        error_report("adreno-a650: extended-3d-g3 profile mismatch on migration");
        return -EINVAL;
    }
    s->g3_subsection_loaded = true;
    return 0;
}

static const VMStateDescription vmstate_adreno_3d_g3 = {
    .name = TYPE_QCOM_ADRENO_A650 "/3d-g3",
    .version_id = 1,
    .minimum_version_id = 1,
    .needed = adreno_3d_g3_needed,
    .post_load = adreno_3d_g3_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32(g3_profile, QcomAdrenoA650State),
        VMSTATE_END_OF_LIST()
    },
};

static bool adreno_3d_g4_needed(void *opaque)
{
    return ((QcomAdrenoA650State *)opaque)->extended_3d_g4;
}

static int adreno_3d_g4_post_load(void *opaque, int version_id)
{
    QcomAdrenoA650State *s = opaque;

    (void)version_id;
    if (!s->extended_3d_g4 || s->g4_profile != 0x41364734u) {
        error_report("adreno-a650: extended-3d-g4 profile mismatch on migration");
        return -EINVAL;
    }
    s->g4_subsection_loaded = true;
    return 0;
}

static const VMStateDescription vmstate_adreno_3d_g4 = {
    .name = TYPE_QCOM_ADRENO_A650 "/3d-g4",
    .version_id = 1,
    .minimum_version_id = 1,
    .needed = adreno_3d_g4_needed,
    .post_load = adreno_3d_g4_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32(g4_profile, QcomAdrenoA650State),
        VMSTATE_END_OF_LIST()
    },
};

static bool adreno_3d_g5_needed(void *opaque)
{
    return ((QcomAdrenoA650State *)opaque)->extended_3d_g5;
}

static int adreno_3d_g5_post_load(void *opaque, int version_id)
{
    QcomAdrenoA650State *s = opaque;

    (void)version_id;
    if (!s->extended_3d_g5 || s->g5_profile != 0x41364735u) {
        error_report("adreno-a650: extended-3d-g5 profile mismatch on migration");
        return -EINVAL;
    }
    s->g5_subsection_loaded = true;
    return 0;
}

static const VMStateDescription vmstate_adreno_3d_g5 = {
    .name = TYPE_QCOM_ADRENO_A650 "/3d-g5",
    .version_id = 1,
    .minimum_version_id = 1,
    .needed = adreno_3d_g5_needed,
    .post_load = adreno_3d_g5_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32(g5_profile, QcomAdrenoA650State),
        VMSTATE_END_OF_LIST()
    },
};

static bool adreno_3d_g6_needed(void *opaque)
{
    return ((QcomAdrenoA650State *)opaque)->extended_3d_g6;
}

static int adreno_3d_g6_post_load(void *opaque, int version_id)
{
    QcomAdrenoA650State *s = opaque;

    (void)version_id;
    if (!s->extended_3d_g6 || s->g6_profile != 0x41364736u) {
        error_report("adreno-a650: extended-3d-g6 profile mismatch on migration");
        return -EINVAL;
    }
    s->g6_subsection_loaded = true;
    return 0;
}

static const VMStateDescription vmstate_adreno_3d_g6 = {
    .name = TYPE_QCOM_ADRENO_A650 "/3d-g6",
    .version_id = 1,
    .minimum_version_id = 1,
    .needed = adreno_3d_g6_needed,
    .post_load = adreno_3d_g6_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32(g6_profile, QcomAdrenoA650State),
        VMSTATE_UINT8(blit_phase, QcomAdrenoA650State),
        VMSTATE_UINT8(blit_state_id, QcomAdrenoA650State),
        VMSTATE_END_OF_LIST()
    },
};

static bool adreno_event_ts_needed(void *opaque)
{
    return ((QcomAdrenoA650State *)opaque)->event_ts_reference;
}

static int adreno_event_ts_post_load(void *opaque, int version_id)
{
    QcomAdrenoA650State *s = opaque;

    (void)version_id;
    if (!s->event_ts_reference || s->event_ts_profile != EVENT_TS_PROFILE_ET01) {
        error_report("adreno-a650: event-ts-reference profile mismatch on migration");
        return -EINVAL;
    }
    s->event_ts_subsection_loaded = true;
    return 0;
}

static const VMStateDescription vmstate_adreno_event_ts = {
    .name = TYPE_QCOM_ADRENO_A650 "/event-ts-reference",
    .version_id = 1,
    .minimum_version_id = 1,
    .needed = adreno_event_ts_needed,
    .post_load = adreno_event_ts_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(event_ts_profile, QcomAdrenoA650State),
        VMSTATE_END_OF_LIST()
    },
};

static bool adreno_ib_submit_needed(void *opaque)
{
    return ((QcomAdrenoA650State *)opaque)->ib_submit_reference;
}

static int adreno_ib_submit_post_load(void *opaque, int version_id)
{
    ((QcomAdrenoA650State *)opaque)->ib_submit_subsection_loaded = true;
    return 0;
}

static const VMStateDescription vmstate_adreno_ib_submit = {
    .name = TYPE_QCOM_ADRENO_A650 "/ib-submit-reference",
    .version_id = 1,
    .minimum_version_id = 1,
    .needed = adreno_ib_submit_needed,
    .post_load = adreno_ib_submit_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(ib_submit_profile, QcomAdrenoA650State),
        VMSTATE_END_OF_LIST()
    },
};

static const VMStateDescription vmstate_adreno = {
    .name = TYPE_QCOM_ADRENO_A650,
    .version_id = 1,
    .minimum_version_id = 1,
    .pre_save = adreno_pre_save,
    .pre_load = adreno_pre_load,
    .post_load = adreno_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_ARRAY(regs, QcomAdrenoA650State, GPU_REG_COUNT),
        VMSTATE_BOOL(started, QcomAdrenoA650State),
        VMSTATE_BOOL(faulted, QcomAdrenoA650State),
        VMSTATE_BOOL(busy, QcomAdrenoA650State),
        VMSTATE_BOOL(base_changed, QcomAdrenoA650State),
        VMSTATE_BOOL(dma_faulted, QcomAdrenoA650State),
        VMSTATE_INT64(counter_epoch_ns, QcomAdrenoA650State),
        VMSTATE_UINT64(ring_words, QcomAdrenoA650State),
        VMSTATE_UINT64(dma_faults, QcomAdrenoA650State),
        VMSTATE_UINT64(unknown_reads, QcomAdrenoA650State),
        VMSTATE_UINT64(unknown_writes, QcomAdrenoA650State),
        VMSTATE_END_OF_LIST()
    },
    .subsections = (const VMStateDescription *const[]) {
        &vmstate_adreno_3d_g1,
        &vmstate_adreno_3d_g2,
        &vmstate_adreno_3d_g3,
        &vmstate_adreno_3d_g4,
        &vmstate_adreno_3d_g5,
        &vmstate_adreno_3d_g6,
        &vmstate_adreno_event_ts,
        &vmstate_adreno_ib_submit,
        NULL
    },
};

static void adreno_realize(DeviceState *dev, Error **errp)
{
    QcomAdrenoA650State *s = QCOM_ADRENO_A650(dev);
    QcomAdrenoSqeOps ops = adreno_sqe_ops;

    if (!s->smmu || !s->smmu->realized ||
        !s->aperture || !s->aperture->realized) {
        error_setg(errp, "adreno-a650 requires realized GPU SMMU and CP aperture");
        return;
    }
    const char *backend = s->sp_backend ? s->sp_backend : "cpu";
    if (strcmp(backend, "cpu") || s->vulkan_socket) {
        error_setg(errp, "adreno-a650 requires sp-backend=cpu; host graphics "
                   "forwarding and vulkan-socket are disabled");
        return;
    }
    s->use_vulkan = false;
    s->g1_profile = s->extended_3d_g1 ? 0x41364731u : 0u; /* "A6G1" */
    s->g2_profile = s->extended_3d_g2 ? 0x41364732u : 0u; /* "A6G2" */
    s->g3_profile = s->extended_3d_g3 ? 0x41364733u : 0u; /* "A6G3" */
    s->g4_profile = s->extended_3d_g4 ? 0x41364734u : 0u; /* "A6G4" */
    s->g5_profile = s->extended_3d_g5 ? 0x41364735u : 0u; /* "A6G5" */
    s->g6_profile = s->extended_3d_g6 ? 0x41364736u : 0u; /* "A6G6" */
    s->sp_fibers = g_new0(AdrenoIR3State, A650_SP_MAX_FIBERS);
    s->sp_local = g_malloc0(A650_SP_LOCAL_BYTES);
    s->dma_as = arm_smmuv2_get_dma_as(s->smmu, 0);
    s->event_ts_profile = s->event_ts_reference ? EVENT_TS_PROFILE_ET01 : 0;
    ops.event_ts_reference = s->event_ts_reference;
    s->ib_submit_profile = s->ib_submit_reference ? IB_SUBMIT_PROFILE_IB01 : 0;
    ops.ib_submit_reference = s->ib_submit_reference;
    s->sqe = qcom_adreno_sqe_new(&ops, s);
    if (!s->sqe) {
        error_setg(errp, "cannot allocate A650 SQE state");
        return;
    }
    s->cp_vm_state = qemu_add_vm_change_state_handler(adreno_vm_state_change, s);
}

static void adreno_init(Object *obj)
{
    QcomAdrenoA650State *s = QCOM_ADRENO_A650(obj);
    SysBusDevice *sbd = SYS_BUS_DEVICE(obj);

    s->sp_backend = g_strdup("cpu");
    adreno_vulkan_client_init(&s->vulkan, NULL);
    memory_region_init_io(&s->mmio, obj, &adreno_mmio_ops, s,
                          "adreno-a650-gx", QCOM_ADRENO_A650_SIZE);
    sysbus_init_mmio(sbd, &s->mmio);
    sysbus_init_irq(sbd, &s->irq);
    qdev_init_gpio_out_named(DEVICE(obj), &s->busy_irq, "busy", 1);
    s->run_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, adreno_run_timer, s);
    qemu_cond_init(&s->cp_work_cond);
    qemu_cond_init(&s->cp_idle_cond);
    qemu_mutex_init(&s->pool_lock);
    qemu_cond_init(&s->pool_work_cond);
    qemu_cond_init(&s->pool_done_cond);
    object_property_add_uint64_ptr(obj, "ring-words", &s->ring_words,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "dma-faults", &s->dma_faults,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "firmware-steps", &s->firmware_steps,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "firmware-pc", &s->firmware_pc,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "firmware-instruction",
                                   &s->firmware_instruction, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "event-ts-writes", &s->event_ts_writes,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint32_ptr(obj, "event-ts-pending",
                                   &s->event_ts_pending, OBJ_PROP_FLAG_READ);
    object_property_add_uint32_ptr(obj, "event-ts-policy",
                                   &s->event_ts_profile, OBJ_PROP_FLAG_READ);
    object_property_add_uint32_ptr(obj, "ib-submit-policy",
                                   &s->ib_submit_profile, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "unknown-reads", &s->unknown_reads,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "unknown-writes", &s->unknown_writes,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "cache-events", &s->cache_events,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint32_ptr(obj, "cache-flush-pending",
                                   &s->cache_flush_pending,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "context-rollovers",
                                   &s->context_rollovers, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "frontend-issued-draws",
                                   &s->frontend_issued, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "frontend-skipped-draws",
                                   &s->frontend_skipped, OBJ_PROP_FLAG_READ);
    object_property_add_uint32_ptr(obj, "frontend-sequence",
                                   &s->frontend_sequence, OBJ_PROP_FLAG_READ);
    object_property_add_uint32_ptr(obj, "frontend-draw-words",
                                   &s->frontend_draw_words, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "sp-dispatches", &s->sp_dispatches,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "sp-invocations", &s->sp_invocations,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "sp-instructions", &s->sp_instructions,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "sp-faults", &s->sp_faults,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "sp-global-bytes-read",
                                   &s->sp_global_bytes_read, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "sp-global-bytes-written",
                                   &s->sp_global_bytes_written, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "sp-vulkan-blocks", &s->vulkan.blocks,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "sp-vulkan-instructions",
                                   &s->vulkan.instructions, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "sp-vulkan-memory-instructions",
                                   &s->vulkan.memory_instructions, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "sp-vulkan-failures", &s->vulkan.failures,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint32_ptr(obj, "sp-vulkan-vendor", &s->vulkan.vendor_id,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint32_ptr(obj, "sp-vulkan-device", &s->vulkan.device_id,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint32_ptr(obj, "sp-vulkan-device-type", &s->vulkan.device_type,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "raster-draws", &s->raster_draws,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "raster-fragments", &s->raster_fragments,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "raster-fragments-attempted",
                                   &s->raster_fragments_attempted,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "raster-fault-pc",
                                   &s->raster_result.fault_pc, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "raster-fault-instruction",
                                   &s->raster_result.fault_instruction,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "raster-instructions",
                                   &s->raster_instructions, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "raster-color-bytes",
                                   &s->raster_color_bytes, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "raster-faults", &s->raster_faults,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "raster-triangles-culled",
                                   &s->raster_triangles_culled,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "raster-instances",
                                   &s->raster_instances,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "raster-indices-fetched",
                                   &s->raster_indices_fetched,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "raster-depth-failed",
                                   &s->raster_depth_failed,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "raster-stencil-failed",
                                   &s->raster_stencil_failed,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "raster-depth-bytes",
                                   &s->raster_depth_bytes,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "raster-stencil-bytes",
                                   &s->raster_stencil_bytes,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "raster-texture-samples",
                                   &s->raster_texture_samples,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "raster-texture-bytes-read",
                                   &s->raster_texture_bytes,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "raster-ubwc-blocks-written",
                                   &s->raster_ubwc_blocks_written,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "raster-ubwc-blocks-read",
                                   &s->raster_ubwc_blocks_read,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "raster-ubwc-fast-clears",
                                   &s->raster_ubwc_fast_clears,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "raster-fragments-killed",
                                   &s->raster_fragments_killed,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "raster-bindless-samples",
                                   &s->raster_bindless_samples,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "raster-depth-exports",
                                   &s->raster_depth_exports,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "a2d-blits",
                                   &s->a2d_blits,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "a2d-pixels",
                                   &s->a2d_pixels,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "a2d-faults",
                                   &s->a2d_faults,
                                   OBJ_PROP_FLAG_READ);
}

static void adreno_finalize(Object *obj)
{
    QcomAdrenoA650State *s = QCOM_ADRENO_A650(obj);

    if (s->cp_vm_state) {
        qemu_del_vm_change_state_handler(s->cp_vm_state);
    }
    if (s->cp_started) {
        s->cp_shutdown = true;
        qemu_cond_signal(&s->cp_work_cond);
        bql_unlock();
        qemu_thread_join(&s->cp_thread);
        bql_lock();
    }
    qemu_cond_destroy(&s->cp_work_cond);
    qemu_cond_destroy(&s->cp_idle_cond);
    if (s->pool_threads) {
        qemu_mutex_lock(&s->pool_lock);
        s->pool_shutdown = true;
        qemu_cond_broadcast(&s->pool_work_cond);
        qemu_mutex_unlock(&s->pool_lock);
        for (unsigned i = 0; i < s->pool_size; i++) {
            qemu_thread_join(&s->pool_threads[i]);
        }
        g_free(s->pool_threads);
        s->pool_threads = NULL;
    }
    qemu_cond_destroy(&s->pool_done_cond);
    qemu_cond_destroy(&s->pool_work_cond);
    qemu_mutex_destroy(&s->pool_lock);
    adreno_vulkan_client_close(&s->vulkan);
    qcom_adreno_sqe_free(s->sqe);
    g_free(s->sp_fibers);
    g_free(s->sp_local);
    g_free(s->sp_shader);
    timer_free(s->run_timer);
}

static const Property adreno_props[] = {
    DEFINE_PROP_BOOL("event-ts-reference", QcomAdrenoA650State,
                     event_ts_reference, false),
    DEFINE_PROP_BOOL("ib-submit-reference", QcomAdrenoA650State,
                     ib_submit_reference, false),
    DEFINE_PROP_STRING("sp-backend", QcomAdrenoA650State, sp_backend),
    DEFINE_PROP_STRING("vulkan-socket", QcomAdrenoA650State, vulkan_socket),
    DEFINE_PROP_BOOL("extended-3d-g1", QcomAdrenoA650State,
                     extended_3d_g1, false),
    DEFINE_PROP_BOOL("extended-3d-g2", QcomAdrenoA650State,
                     extended_3d_g2, false),
    DEFINE_PROP_BOOL("extended-3d-g3", QcomAdrenoA650State,
                     extended_3d_g3, false),
    DEFINE_PROP_BOOL("extended-3d-g4", QcomAdrenoA650State,
                     extended_3d_g4, false),
    DEFINE_PROP_BOOL("extended-3d-g5", QcomAdrenoA650State,
                     extended_3d_g5, false),
    DEFINE_PROP_BOOL("extended-3d-g6", QcomAdrenoA650State,
                     extended_3d_g6, false),
    DEFINE_PROP_LINK("smmu", QcomAdrenoA650State, smmu,
                     TYPE_ARM_SMMUV2, DeviceState *),
    DEFINE_PROP_LINK("cp-aperture", QcomAdrenoA650State, aperture,
                     TYPE_QCOM_ADRENO_SMMU, DeviceState *),
};

static void adreno_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);

    dc->realize = adreno_realize;
    dc->vmsd = &vmstate_adreno;
    dc->desc = "Native Adreno A650 SQE command processor";
    device_class_set_legacy_reset(dc, adreno_reset);
    device_class_set_props(dc, adreno_props);
}

static const TypeInfo adreno_info = {
    .name = TYPE_QCOM_ADRENO_A650,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(QcomAdrenoA650State),
    .instance_init = adreno_init,
    .instance_finalize = adreno_finalize,
    .class_init = adreno_class_init,
};

static void adreno_register_types(void)
{
    type_register_static(&adreno_info);
}

type_init(adreno_register_types)
