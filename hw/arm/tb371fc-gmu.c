/*
 * Native SM8250 / Adreno A650 Graphics Management Unit.
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * Runs the guest-loaded Cortex-M3 firmware. This device does not parse HFI
 * commands, manufacture HFI replies, or synthesize firmware-ready status.
 * Unimplemented registers return a bus error and identify the access.
 *
 * Register/TCM contract: Lenovo KGSL 4.19 source commit
 * 9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1, drivers/gpu/msm/{kgsl_gmu,
 * adreno_a6xx_gmu,a6xx_reg,kgsl_hfi}.[ch]. Internal register aliases and NVIC
 * routing were checked against the captured a650_gmu.bin (SHA256
 * df79fa8482fcc7587bb239b9c9e2b24bce4729893b990fe3f82b30da8175b01c).
 */

#include "qemu/osdep.h"
#include "hw/core/irq.h"
#include "hw/arm/tb371fc-gmu.h"
#include "hw/arm/arm-smmuv2.h"
#include "hw/arm/armv7m.h"
#include "hw/arm/boot.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/qdev-clock.h"
#include "migration/vmstate.h"
#include "migration/blocker.h"
#include "qapi/error.h"
#include "qemu/atomic.h"
#include "qemu/bitops.h"
#include "qemu/host-utils.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "qemu/units.h"
#include "system/address-spaces.h"
#include "system/cpus.h"
#include "target/arm/cpu.h"
#include "target/arm/internals.h"

#define GMU_REG_BASE                 0x1a800
#define GMU_REG_COUNT                (TB371FC_GMU_HOST_SIZE / 4)
#define GMU_ITCM_REG                 0x1b400
#define GMU_DTCM_REG                 0x1c400
#define GMU_TCM_SIZE                 0x4000
#define GMU_DTCM_ADDR                0x10004000
#define GMU_GPU_PHYS_BASE            0x03d00000
#define GMU_LOCAL_REG_BASE           0x18000000
#define GMU_GPU_REG_BASE             0x44000000
#define GMU_PERIPHERAL_WINDOWS       2
#define GMU_XO_HZ                    19200000

#define GMU_ICACHE_CONFIG            0x1f400
#define GMU_DCACHE_CONFIG            0x1f401
#define GMU_DCACHE_LINE_OP           0x1f402
#define GMU_DCACHE_LINE_STATUS       0x1f403
#define GMU_ICACHE_INVALIDATE        0x1f404
#define GMU_DCACHE_INVALIDATE        0x1f405
#define GMU_ICACHE_STATUS            0x1f409
#define GMU_DCACHE_STATUS            0x1f40a
#define GMU_SYS_BUS_CONFIG           0x1f40f
#define GMU_READ_BUFFER_INVALIDATE   0x1f412
#define GMU_CM3_SYSRESET             0x1f800
#define GMU_CM3_BOOT_CONFIG          0x1f801
#define GMU_CM3_IRQ_SETUP_0          0x1f803
#define GMU_CM3_IRQ_SETUP_1          0x1f804
#define GMU_CM3_IRQ_SETUP_2          0x1f807
#define GMU_CM3_IRQ_SETUP_3          0x1f808
#define GMU_CX_INTR_GEN_EN           0x1f80f
#define GMU_CX_IRQ_BOOT_MODE         0x0003bfe0
#define GMU_CX_IRQ_SETUP_COMPLETE    0x1f
#define GMU_WDOG_BOOT_CONFIG         0x1f811
#define GMU_WDOG_RESET               0x1f812
#define GMU_WDOG_CTRL                0x1f813
#define GMU_WDOG_BARK                0x1f816
#define GMU_WDOG_BITE                0x1f817
#define GMU_CM3_FW_INIT_RESULT       0x1f81c
#define GMU_CM3_CFG                  0x1f82d
#define GMU_ALWAYS_ON_COUNTER_L      0x1f888
#define GMU_ALWAYS_ON_COUNTER_H      0x1f889
#define GMU_SPTPRAC_PWR_CLK_STATUS   0x1f8d0
#define GX_HM_GDSC_POWER_OFF         BIT(6)
#define GX_HM_CLK_OFF                BIT(7)
/* Local descriptive names: the public A6xx map leaves this LM group unnamed. */
#define GMU_LM_CONFIG_FIRST         0x1f966
#define GMU_LM_CONFIG_LAST          0x1f96b
#define GMU_LM_CONFIG_ENABLE        1U
#define GMU_HFI_CTRL_STATUS          0x1f980
#define GMU_GMU2HOST_INTR_SET         0x1f990
#define GMU_GMU2HOST_INTR_CLR         0x1f991
#define GMU_GMU2HOST_INTR_INFO        0x1f992
#define GMU_GMU2HOST_INTR_MASK        0x1f993
#define GMU_HOST2GMU_INTR_SET         0x1f994
#define GMU_HOST2GMU_INTR_CLR         0x1f995
#define GMU_HOST2GMU_INTR_RAW_INFO    0x1f996
#define GMU_HOST2GMU_INTR_EN_0        0x1f997
#define GMU_HOST2GMU_INTR_INFO_0      0x1f99b
#define GMU_AO_HOST_INTERRUPT_CLR    0x23b04
#define GMU_AO_HOST_INTERRUPT_STATUS 0x23b05
#define GMU_AO_HOST_INTERRUPT_MASK   0x23b06
#define GMU_AO_GPU_CX_BUSY_STATUS    0x23b0c
#define GMU_AO_AHB_FENCE_CTRL        0x23b10
#define GMU_AHB_FENCE_RANGE_0        0x23b11
#define GMU_AHB_FENCE_RANGE_1        0x23b12
#define GMU_AHB_FENCE_STATUS         0x23b13
#define GMU_AHB_FENCE_STATUS_CLR     0x23b14
#define GMU_AHB_FENCE_ALLOW          0
#define GMU_AHB_FENCE_MODE_COMMITTED (1U << 4)
#define GMU_AHB_FENCE_A650_RANGE_0   0x80a008a0U

typedef struct GMURegisterWindow {
    MemoryRegion mr;
    TB371FCGMUState *gmu;
    uint32_t first_reg;
} GMURegisterWindow;

struct TB371FCGMUState {
    SysBusDevice parent_obj;
    ARMv7MState armv7m;
    DeviceState *smmu;
    MemoryRegion host;
    MemoryRegion memory;
    MemoryRegion itcm;
    MemoryRegion dtcm;
    MemoryRegion host_itcm;
    MemoryRegion host_dtcm;
    MemoryRegion cache;
    MemoryRegion kernel_memory;
    MemoryRegion user_memory;
    MemoryRegion local_registers[GMU_PERIPHERAL_WINDOWS];
    MemoryRegion gpu_registers[GMU_PERIPHERAL_WINDOWS];
    GMURegisterWindow cx;
    GMURegisterWindow ao;
    Clock *cpuclk;
    Clock *refclk;
    qemu_irq hfi_irq;
    qemu_irq ao_irq;
    qemu_irq incoming_irq[4];
    qemu_irq watchdog_irq;
    QEMUTimer *watchdog;
    uint32_t regs[GMU_REG_COUNT];
    uint64_t reset_releases;
    uint64_t firmware_status_writes;
    uint64_t cache_commands;
    uint64_t unknown_reads;
    uint64_t unknown_writes;
    int64_t counter_epoch_ns;
    int64_t watchdog_epoch_ns;
    bool held_reset;
    bool gpu_busy;
    uint8_t cx_irq_setup;
    /* Board-only configuration; never part of the legacy v2 wire payload. */
    bool rpmh_config_reference;
    Error *migration_blocker;
    bool sptprac_diagnostic;
    bool gx_power_on;
    uint8_t sptprac_known;
    uint8_t sptprac_value;
    uint8_t lm_config_valid;
};

static uint32_t *gmu_reg(TB371FCGMUState *s, uint32_t reg)
{
    assert(reg >= GMU_REG_BASE && reg - GMU_REG_BASE < GMU_REG_COUNT);
    return &s->regs[reg - GMU_REG_BASE];
}

static uint64_t gmu_xo_ticks(int64_t epoch_ns)
{
    int64_t delta = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) - epoch_ns;

    return muldiv64(MAX(delta, 0), GMU_XO_HZ, NANOSECONDS_PER_SECOND);
}

static void gmu_update_irqs(TB371FCGMUState *s)
{
    unsigned int i;
    uint32_t raw = *gmu_reg(s, GMU_HOST2GMU_INTR_RAW_INFO);

    qemu_set_irq(s->hfi_irq, *gmu_reg(s, GMU_GMU2HOST_INTR_INFO) &
                 ~*gmu_reg(s, GMU_GMU2HOST_INTR_MASK));
    qemu_set_irq(s->ao_irq, *gmu_reg(s, GMU_AO_HOST_INTERRUPT_STATUS) &
                 ~*gmu_reg(s, GMU_AO_HOST_INTERRUPT_MASK));
    for (i = 0; i < 4; i++) {
        uint32_t pending = raw & *gmu_reg(s, GMU_HOST2GMU_INTR_EN_0 + i);
        *gmu_reg(s, GMU_HOST2GMU_INTR_INFO_0 + i) = pending;
        qemu_set_irq(s->incoming_irq[i], !s->held_reset && pending &&
                     s->cx_irq_setup == GMU_CX_IRQ_SETUP_COMPLETE);
    }
}

static void gmu_watchdog_schedule(TB371FCGMUState *s)
{
    uint32_t control = *gmu_reg(s, GMU_WDOG_CTRL);
    uint64_t now = gmu_xo_ticks(s->watchdog_epoch_ns);
    uint32_t bark = *gmu_reg(s, GMU_WDOG_BARK);
    uint32_t bite = *gmu_reg(s, GMU_WDOG_BITE);
    uint64_t next = UINT64_MAX;

    timer_del(s->watchdog);
    if (s->held_reset || !(control & 1)) {
        qemu_set_irq(s->watchdog_irq, 0);
        return;
    }
    qemu_set_irq(s->watchdog_irq, bark && now >= bark &&
                 s->cx_irq_setup == GMU_CX_IRQ_SETUP_COMPLETE);
    if (bite && now >= bite) {
        *gmu_reg(s, GMU_AO_HOST_INTERRUPT_STATUS) |= 1;
        gmu_update_irqs(s);
    }
    if (bark && now < bark) {
        next = bark;
    }
    if (bite && now < bite) {
        next = MIN(next, bite);
    }
    if (next != UINT64_MAX) {
        timer_mod(s->watchdog, s->watchdog_epoch_ns +
                  muldiv64(next, NANOSECONDS_PER_SECOND, GMU_XO_HZ) + 1);
    }
}

static void gmu_watchdog_expired(void *opaque)
{
    gmu_watchdog_schedule(opaque);
}

/* Called on the M3 CPU, never by changing the current A-profile CPU state. */
static void gmu_cpu_reset_work(CPUState *cs, run_on_cpu_data data)
{
    TB371FCGMUState *s = data.host_ptr;

    cpu_reset(cs);
    cs->halted = s->held_reset;
    arm_set_cpu_power_state(ARM_CPU(cs), s->held_reset ? PSCI_OFF : PSCI_ON);
    gmu_update_irqs(s);
    gmu_watchdog_schedule(s);
    qemu_log_mask(LOG_GUEST_ERROR,
                  "tb371fc-gmu: CM3 reset %s pc=0x%08x sp=0x%08x\n",
                  s->held_reset ? "asserted" : "released",
                  s->armv7m.cpu->env.regs[15], s->armv7m.cpu->env.regs[13]);
}

static void gmu_set_reset(TB371FCGMUState *s, bool asserted)
{
    if (s->held_reset == asserted) {
        return;
    }
    s->held_reset = asserted;
    if (!asserted) {
        s->reset_releases++;
    }
    async_run_on_cpu(CPU(s->armv7m.cpu), gmu_cpu_reset_work,
                     RUN_ON_CPU_HOST_PTR(s));
}

/* These are configuration or firmware-owned shared registers, not ACKs. */
static bool gmu_shared_register(uint32_t reg)
{
    switch (reg) {
    case GMU_ICACHE_CONFIG:
    case GMU_DCACHE_CONFIG:
    case GMU_DCACHE_LINE_OP:
    case GMU_DCACHE_LINE_STATUS:
    case GMU_ICACHE_INVALIDATE:
    case GMU_DCACHE_INVALIDATE:
    case GMU_ICACHE_STATUS:
    case GMU_DCACHE_STATUS:
    case GMU_SYS_BUS_CONFIG:
    case GMU_READ_BUFFER_INVALIDATE:
    case GMU_CM3_SYSRESET:
    case GMU_CM3_BOOT_CONFIG:
    case GMU_CM3_IRQ_SETUP_0:
    case GMU_CM3_IRQ_SETUP_1:
    case GMU_CM3_IRQ_SETUP_2:
    case GMU_CM3_IRQ_SETUP_3:
    case GMU_CX_INTR_GEN_EN:
    case 0x1f802: /* WFI_CONFIG */
    case GMU_WDOG_BOOT_CONFIG:
    case GMU_WDOG_RESET:
    case GMU_WDOG_CTRL:
    case GMU_WDOG_BARK:
    case GMU_WDOG_BITE:
    case 0x1f81a: /* FW_BUSY */
    case GMU_CM3_FW_INIT_RESULT:
    case GMU_CM3_CFG:
    case 0x1f840: /* POWER_COUNTER_ENABLE */
    case 0x1f841: /* POWER_COUNTER_SELECT_0 */
    case 0x1f842: /* POWER_COUNTER_SELECT_1 */
    case GMU_ALWAYS_ON_COUNTER_L:
    case GMU_ALWAYS_ON_COUNTER_H:
    case 0x1f8c0: /* PWR_COL_INTER_FRAME_CTRL */
    case 0x1f8c1: /* PWR_COL_INTER_FRAME_HYST */
    case 0x1f8c2: /* PWR_COL_SPTPRAC_HYST */
    case 0x1f8c3: /* PWR_COL_KEEPALIVE */
    case 0x1f8e4: /* GPU_NAP_CTRL */
    case 0x1f8e8: /* RPMH_CTRL */
    case 0x1f8e9: /* RPMH_HYST_CTRL */
    case 0x1f8ec: /* RPMH_POWER_STATE, firmware publication */
    case 0x1f8f0: /* CX_FAL_INTF */
    case 0x1f900: /* PWR_COL_CP_MSG */
    case 0x1f901: /* PWR_COL_CP_RESP */
    case 0x1f94d: /* PWR_THRESHOLD */
    case 0x1f957: /* LLM_GLM_SLEEP_CTRL */
    case 0x1f95d: /* ISENSE_CTRL */
    case 0x1f9f0: /* BOOT_KMD_LM_HANDSHAKE */
    case 0x23b03: /* AO_INTERRUPT_EN */
    case GMU_AO_HOST_INTERRUPT_CLR:
    case GMU_AO_HOST_INTERRUPT_STATUS:
    case GMU_AO_HOST_INTERRUPT_MASK:
    case 0x23b09: /* GMU_CGC_MODE_CNTL */
    case 0x23b0a: /* GMU_CGC_DELAY_CNTL */
    case 0x23b0b: /* GMU_CGC_HYST_CNTL */
    case GMU_AO_GPU_CX_BUSY_STATUS:
    case GMU_AO_AHB_FENCE_CTRL:
    case GMU_AHB_FENCE_RANGE_0:
    case GMU_AHB_FENCE_RANGE_1:
    case GMU_AHB_FENCE_STATUS:
    case GMU_AHB_FENCE_STATUS_CLR:
    case 0x23b0e: /* GPU_CX_BUSY_MASK */
    case 0x23b16: /* AO_SPARE_CNTL */
        return true;
    default:
        return (reg >= GMU_LM_CONFIG_FIRST && reg <= GMU_LM_CONFIG_LAST) ||
               (reg >= 0x1f980 && reg <= 0x1f986) ||
               (reg >= 0x1f990 && reg <= 0x1f99e) ||
               (reg >= 0x1f9c5 && reg <= 0x1f9cc);
    }
}

static MemTxResult gmu_unknown(TB371FCGMUState *s, uint32_t reg,
                              bool write, uint64_t value)
{
    uint64_t *count = write ? &s->unknown_writes : &s->unknown_reads;
    bool firmware = current_cpu == CPU(s->armv7m.cpu);

    (*count)++;
    if (*count <= 64 || is_power_of_2(*count)) {
        qemu_log_mask(LOG_UNIMP,
                      "tb371fc-gmu: unsupported %s %s reg=0x%x host=0x%"
                      HWADDR_PRIx " value=0x%" PRIx64 " pc=0x%08x\n",
                      firmware ? "CM3" : "host", write ? "write" : "read",
                      reg, GMU_GPU_PHYS_BASE + (hwaddr)reg * 4, value,
                      s->armv7m.cpu->env.regs[15]);
    }
    return MEMTX_ERROR;
}

/*
 * A6xx GMU_SPTPRAC_PWR_CLK_STATUS, a6xx_gmu.xml. Only bit 6 has a
 * board provider. GDSC drives power before asserting validity and drops
 * validity before withdrawing power. Never reuse other observations
 * across a rail transition, loss of validity or machine reset.
 */
static void gmu_gx_feedback(TB371FCGMUState *s, bool known)
{
    s->sptprac_known = known ? GX_HM_GDSC_POWER_OFF : 0;
    s->sptprac_value = known && !s->gx_power_on ? GX_HM_GDSC_POWER_OFF : 0;
}

static void gmu_gx_power(void *opaque, int n, int level)
{
    TB371FCGMUState *s = opaque;

    if (s->gx_power_on != !!level) {
        s->gx_power_on = !!level;
        gmu_gx_feedback(s, s->sptprac_known & GX_HM_GDSC_POWER_OFF);
    }
}

static void gmu_gx_known(void *opaque, int n, int level)
{
    TB371FCGMUState *s = opaque;

    if (!!(s->sptprac_known & GX_HM_GDSC_POWER_OFF) != !!level) {
        gmu_gx_feedback(s, level);
    }
}

/*
 * Unconnected on the board. Diagnostic lines 0..5 supply the low fields,
 * line 6 supplies GX_HM_CLK_OFF, never the GPUCC GX GMU branch. Even a
 * low input must be explicitly driven. No line overrides GDSC feedback.
 */
static void gmu_sptprac_input(void *opaque, int n, int level)
{
    TB371FCGMUState *s = opaque;
    uint8_t bit = n == 6 ? GX_HM_CLK_OFF : BIT(n);

    if (!s->sptprac_diagnostic || !(s->sptprac_known & GX_HM_GDSC_POWER_OFF)) {
        return;
    }
    s->sptprac_value = (s->sptprac_value & ~bit) | (level ? bit : 0);
    s->sptprac_known |= bit;
}

static MemTxResult gmu_read(void *opaque, hwaddr offset, uint64_t *value,
                            unsigned int size, MemTxAttrs attrs)
{
    GMURegisterWindow *w = opaque;
    TB371FCGMUState *s = w->gmu;
    uint32_t reg = w->first_reg + offset / 4;

    /* Read-only. Keep this out of the writable shared register bank. */
    if (reg == GMU_SPTPRAC_PWR_CLK_STATUS && s->sptprac_known == UINT8_MAX) {
        *value = s->sptprac_value;
        return MEMTX_OK;
    }
    if (!gmu_shared_register(reg)) {
        *value = 0;
        return gmu_unknown(s, reg, false, 0);
    }
    switch (reg) {
    case GMU_LM_CONFIG_FIRST ... GMU_LM_CONFIG_LAST:
        /* No silicon reset values are known: only return established state. */
        if (!(s->lm_config_valid & (1U << (reg - GMU_LM_CONFIG_FIRST)))) {
            *value = 0;
            return gmu_unknown(s, reg, false, 0);
        }
        *value = *gmu_reg(s, reg);
        break;
    case GMU_CM3_IRQ_SETUP_0:
    case GMU_CM3_IRQ_SETUP_1:
    case GMU_CM3_IRQ_SETUP_2:
    case GMU_CM3_IRQ_SETUP_3:
    case GMU_WDOG_BOOT_CONFIG:
    case GMU_READ_BUFFER_INVALIDATE:
    case GMU_AHB_FENCE_RANGE_1:
    case GMU_AHB_FENCE_STATUS_CLR:
        /* No readback contract is established for these setup/clear ports. */
        *value = 0;
        return gmu_unknown(s, reg, false, 0);
    case GMU_ALWAYS_ON_COUNTER_L:
        *value = (uint32_t)gmu_xo_ticks(s->counter_epoch_ns);
        break;
    case GMU_ALWAYS_ON_COUNTER_H:
        *value = gmu_xo_ticks(s->counter_epoch_ns) >> 32;
        break;
    case GMU_AO_GPU_CX_BUSY_STATUS:
        *value = s->gpu_busy ? (1U << 23) : 0;
        break;
    default:
        *value = *gmu_reg(s, reg);
        break;
    }
    return MEMTX_OK;
}

static MemTxResult gmu_cache_maintain(TB371FCGMUState *s, uint32_t reg,
                                    uint32_t command)
{
    uint32_t status;

    if (reg == GMU_READ_BUFFER_INVALIDATE) {
        /*
         * Original InvalidateReadBuffer @0x1f74 writes 1 at @0x1f82,
         * between DSB and DSB/ISB, before the HFI consumer reads queue
         * indices (@0x660e). It has no completion/status read. This
         * coherent model has no separate stale read-buffer contents;
         * order memory before subsequent SMMU-translated queue loads.
         * Do not change a queue index, firmware status, IRQ or ACK.
         */
        if (command != 1) {
            return gmu_unknown(s, reg, true, command);
        }
        smp_mb();
        s->cache_commands++;
        qemu_log_mask(LOG_GUEST_ERROR,
                      "tb371fc-gmu: coherent read-buffer invalidation "
                      "pc=0x%08x\n", s->armv7m.cpu->env.regs[15]);
        return MEMTX_OK;
    }

    switch (reg) {
    case GMU_DCACHE_LINE_OP:
        status = GMU_DCACHE_LINE_STATUS;
        /* GmuDCacheOp: 64 sets in bits [7:2], operations 1 and 3. */
        if (command && ((command & ~0xffU) ||
                        ((command & 3) != 1 && (command & 3) != 3))) {
            return gmu_unknown(s, reg, true, command);
        }
        break;
    case GMU_ICACHE_INVALIDATE:
    case GMU_DCACHE_INVALIDATE:
        status = reg == GMU_ICACHE_INVALIDATE ? GMU_ICACHE_STATUS :
                                                GMU_DCACHE_STATUS;
        /* A650 InvalidateICache / InvalidateDCache issue 3, then clear 0. */
        if (command && command != 3) {
            return gmu_unknown(s, reg, true, command);
        }
        break;
    default:
        g_assert_not_reached();
    }

    *gmu_reg(s, reg) = command;
    *gmu_reg(s, status) = 0;
    if (!command) {
        return MEMTX_OK;
    }

    /*
     * The M3 memory model is coherent: stores and DMA reach the backing RAM,
     * and QEMU invalidates translated code when that RAM is written. There
     * is no separate dirty-line storage to discard. A supported maintenance
     * request therefore completes after all preceding accesses are ordered.
     * Completion is latched per command and cleared by the firmware's 0
     * write. This does not publish FW_INIT_RESULT or advance any HFI queue.
     *
     * Contract checked in the original a650_gmu.bin: InvalidateDCache at
     * 0x1e9c (first real fault at 0x1eb8), InvalidateICache at 0x1f00,
     * GmuDCacheOp at 0x195c. Their completion polls require status bit 0.
     */
    smp_mb();
    s->cache_commands++;
    *gmu_reg(s, status) = 1;
    if (s->cache_commands <= 8 || is_power_of_2(s->cache_commands)) {
        qemu_log_mask(LOG_GUEST_ERROR,
                      "tb371fc-gmu: coherent cache command reg=0x%x "
                      "value=0x%x completed count=%" PRIu64 " pc=0x%08x\n",
                      reg, command, s->cache_commands,
                      s->armv7m.cpu->env.regs[15]);
    }
    return MEMTX_OK;
}

static MemTxResult gmu_irq_configure(TB371FCGMUState *s, uint32_t reg,
                                    uint32_t value)
{
    unsigned int bit;
    uint32_t expected;
    uint8_t previous = s->cx_irq_setup;

    /*
     * a650_gmu.bin @0x1de8 programs this electrical routing mode before
     * enabling NVIC inputs 36..39. Its vector registration proves that HFI
     * uses these four inputs and the watchdog uses input 30. The public
     * vendor header names only CX_INTR_GEN_EN; it does not describe the
     * other four setup ports' individual fields. Consequently we support
     * this mode as a whole, without inventing generic mask/clear semantics.
     * Other modes and unobserved readback semantics remain explicit faults.
     * No pending interrupt, firmware status or HFI response is fabricated.
     */
    switch (reg) {
    case GMU_CX_INTR_GEN_EN:
        if (!value) {
            s->cx_irq_setup = 0;
            *gmu_reg(s, reg) = 0;
            gmu_update_irqs(s);
            gmu_watchdog_schedule(s);
            return MEMTX_OK;
        }
        bit = 0;
        expected = GMU_CX_IRQ_BOOT_MODE;
        break;
    case GMU_CM3_IRQ_SETUP_0:
        bit = 1;
        expected = UINT32_MAX;
        break;
    case GMU_CM3_IRQ_SETUP_1:
        bit = 2;
        expected = UINT32_MAX;
        break;
    case GMU_CM3_IRQ_SETUP_2:
        bit = 3;
        expected = 0x3c07f;
        break;
    case GMU_CM3_IRQ_SETUP_3:
        bit = 4;
        expected = 0;
        break;
    default:
        g_assert_not_reached();
    }
    if (value != expected ||
        (previous == GMU_CX_IRQ_SETUP_COMPLETE &&
         *gmu_reg(s, GMU_HOST2GMU_INTR_RAW_INFO))) {
        /* Reconfiguration while an interrupt is live is not yet modeled. */
        return gmu_unknown(s, reg, true, value);
    }
    *gmu_reg(s, reg) = value;
    s->cx_irq_setup |= 1U << bit;
    if (previous != GMU_CX_IRQ_SETUP_COMPLETE &&
        s->cx_irq_setup == GMU_CX_IRQ_SETUP_COMPLETE) {
        qemu_log_mask(LOG_GUEST_ERROR,
                      "tb371fc-gmu: A650 CX interrupt routing configured "
                      "pc=0x%08x\n", s->armv7m.cpu->env.regs[15]);
    }
    gmu_update_irqs(s);
    gmu_watchdog_schedule(s);
    return MEMTX_OK;
}

static MemTxResult gmu_write(void *opaque, hwaddr offset, uint64_t value,
                             unsigned int size, MemTxAttrs attrs)
{
    GMURegisterWindow *w = opaque;
    TB371FCGMUState *s = w->gmu;
    uint32_t reg = w->first_reg + offset / 4;
    bool firmware = current_cpu == CPU(s->armv7m.cpu);

    if (!gmu_shared_register(reg)) {
        return gmu_unknown(s, reg, true, value);
    }
    switch (reg) {
    case GMU_LM_CONFIG_FIRST ... GMU_LM_CONFIG_LAST:
        /*
         * Original A650 firmware @0x79ec..0x7a6c reads six configuration
         * words, conditionally supplies defaults, and preserves overrides.
         * @0x54da/@0x54e4 set bit 0 of the first two words to start the LM
         * path; @0x5204/@0x520e clear it to stop. Model configuration while
         * disabled only. An enable request still faults without modifying
         * either the stored configuration or its validity. In particular,
         * accepting configuration is not a sample, interrupt or LM ACK.
         * The third word has only an observed zero configuration (@0x7a26).
         */
        if ((reg <= GMU_LM_CONFIG_FIRST + 1 &&
             (value & GMU_LM_CONFIG_ENABLE)) ||
            (reg == GMU_LM_CONFIG_FIRST + 2 && value)) {
            return gmu_unknown(s, reg, true, value);
        }
        *gmu_reg(s, reg) = value;
        s->lm_config_valid |= 1U << (reg - GMU_LM_CONFIG_FIRST);
        qemu_log_mask(LOG_GUEST_ERROR,
                      "tb371fc-gmu: disabled LM configuration reg=0x%x "
                      "value=0x%08x pc=0x%08x\n", reg, (uint32_t)value,
                      s->armv7m.cpu->env.regs[15]);
        return MEMTX_OK;
    case GMU_AO_AHB_FENCE_CTRL:
        /*
         * Vendor adreno.c and a6xx_gmu_suspend() establish 0 as ALLOW.
         * Nonzero modes require actual external AHB transaction gating;
         * do not accept them or synthesize their completion here.
         * Original firmware @0x9214 polls STATUS[4] after a mode write,
         * then clears that bit through STATUS_CLR. An ALLOW request is
         * complete after the already-open model bus is ordered.
         */
        if (value != GMU_AHB_FENCE_ALLOW) {
            return gmu_unknown(s, reg, true, value);
        }
        smp_mb();
        *gmu_reg(s, reg) = GMU_AHB_FENCE_ALLOW;
        *gmu_reg(s, GMU_AHB_FENCE_STATUS) |= GMU_AHB_FENCE_MODE_COMMITTED;
        return MEMTX_OK;
    case GMU_AHB_FENCE_RANGE_0:
        /*
         * a6xx_gmu_fw_start() supplies this exact A650 configuration.
         * Retain it only in ALLOW mode. The range's field units have not
         * been established, so this does not invent address comparisons
         * or silently enable an unimplemented fenced mode.
         */
        if (*gmu_reg(s, GMU_AO_AHB_FENCE_CTRL) != GMU_AHB_FENCE_ALLOW ||
            value != GMU_AHB_FENCE_A650_RANGE_0) {
            return gmu_unknown(s, reg, true, value);
        }
        *gmu_reg(s, reg) = value;
        return MEMTX_OK;
    case GMU_AHB_FENCE_STATUS_CLR:
        /* KMD clears dropped-write bits with 7; firmware clears bit 4. */
        if (value & ~(7U | GMU_AHB_FENCE_MODE_COMMITTED)) {
            return gmu_unknown(s, reg, true, value);
        }
        *gmu_reg(s, GMU_AHB_FENCE_STATUS) &= ~value;
        return MEMTX_OK;
    case GMU_CM3_IRQ_SETUP_0:
    case GMU_CM3_IRQ_SETUP_1:
    case GMU_CM3_IRQ_SETUP_2:
    case GMU_CM3_IRQ_SETUP_3:
    case GMU_CX_INTR_GEN_EN:
        return gmu_irq_configure(s, reg, value);
    case GMU_DCACHE_LINE_OP:
    case GMU_ICACHE_INVALIDATE:
    case GMU_DCACHE_INVALIDATE:
    case GMU_READ_BUFFER_INVALIDATE:
        return gmu_cache_maintain(s, reg, value);
    case GMU_CM3_SYSRESET:
        *gmu_reg(s, reg) = value & 1;
        gmu_set_reset(s, value & 1);
        return MEMTX_OK;
    case GMU_WDOG_BOOT_CONFIG:
        /*
         * Original firmware @0x288e writes zero here before WDOG_CTRL=3.
         * The public register map does not identify this port. It is not
         * established to be a counter: do not return synthesized ticks or
         * reset a running watchdog on this write. Only the observed zero
         * reset configuration while the watchdog is disabled is supported.
         */
        if (value || (*gmu_reg(s, GMU_WDOG_CTRL) & 1)) {
            return gmu_unknown(s, reg, true, value);
        }
        *gmu_reg(s, reg) = 0;
        return MEMTX_OK;
    case GMU_GMU2HOST_INTR_SET:
        *gmu_reg(s, GMU_GMU2HOST_INTR_INFO) |= value;
        break;
    case GMU_GMU2HOST_INTR_CLR:
        *gmu_reg(s, GMU_GMU2HOST_INTR_INFO) &= ~value;
        break;
    case GMU_HOST2GMU_INTR_SET:
        *gmu_reg(s, GMU_HOST2GMU_INTR_RAW_INFO) |= value;
        break;
    case GMU_HOST2GMU_INTR_CLR:
        *gmu_reg(s, GMU_HOST2GMU_INTR_RAW_INFO) &= ~value;
        break;
    case GMU_AO_HOST_INTERRUPT_CLR:
        *gmu_reg(s, GMU_AO_HOST_INTERRUPT_STATUS) &= ~value;
        break;
    case GMU_GMU2HOST_INTR_INFO:
    case GMU_HOST2GMU_INTR_RAW_INFO:
    case GMU_HOST2GMU_INTR_INFO_0 ... GMU_HOST2GMU_INTR_INFO_0 + 3:
    case GMU_AO_HOST_INTERRUPT_STATUS:
    case GMU_AO_GPU_CX_BUSY_STATUS:
    case GMU_AHB_FENCE_RANGE_1:
    case GMU_AHB_FENCE_STATUS:
    case GMU_ALWAYS_ON_COUNTER_L:
    case GMU_ALWAYS_ON_COUNTER_H:
    case GMU_DCACHE_LINE_STATUS:
    case GMU_ICACHE_STATUS:
    case GMU_DCACHE_STATUS:
        return gmu_unknown(s, reg, true, value);
    case GMU_WDOG_RESET:
        if (value & 1) {
            s->watchdog_epoch_ns = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
            qemu_set_irq(s->watchdog_irq, 0);
        }
        gmu_watchdog_schedule(s);
        return MEMTX_OK;
    case GMU_WDOG_CTRL:
    case GMU_WDOG_BARK:
    case GMU_WDOG_BITE:
        *gmu_reg(s, reg) = value;
        gmu_watchdog_schedule(s);
        return MEMTX_OK;
    default:
        *gmu_reg(s, reg) = value;
        break;
    }
    if (firmware && (reg == GMU_CM3_FW_INIT_RESULT ||
                     reg == GMU_HFI_CTRL_STATUS)) {
        s->firmware_status_writes++;
        qemu_log_mask(LOG_GUEST_ERROR,
                      "tb371fc-gmu: firmware status reg=0x%x value=0x%08x "
                      "pc=0x%08x\n", reg, (uint32_t)value,
                      s->armv7m.cpu->env.regs[15]);
    }
    gmu_update_irqs(s);
    return MEMTX_OK;
}

static const MemoryRegionOps gmu_ops = {
    .read_with_attrs = gmu_read,
    .write_with_attrs = gmu_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 4, .max_access_size = 4 },
    .impl = { .min_access_size = 4, .max_access_size = 4 },
};

static void gmu_cpu_sysresetreq(void *opaque, int n, int level)
{
    TB371FCGMUState *s = opaque;

    if (level && !s->held_reset) {
        async_run_on_cpu(CPU(s->armv7m.cpu), gmu_cpu_reset_work,
                         RUN_ON_CPU_HOST_PTR(s));
    }
}

static void gmu_gpu_busy(void *opaque, int n, int level)
{
    TB371FCGMUState *s = opaque;

    s->gpu_busy = level;
}

static void gmu_reset(DeviceState *dev)
{
    TB371FCGMUState *s = TB371FC_GMU(dev);

    memset(s->regs, 0, sizeof(s->regs));
    gmu_gx_feedback(s, s->sptprac_known & GX_HM_GDSC_POWER_OFF);
    s->lm_config_valid = 0;
    /*
     * This model starts with the GPU AHB bus powered and unfenced. It is
     * an explicit initial model configuration, not a sampled silicon
     * reset value. No non-ALLOW transition is accepted by this model.
     */
    *gmu_reg(s, GMU_AO_AHB_FENCE_CTRL) = GMU_AHB_FENCE_ALLOW;
    s->held_reset = true;
    s->gpu_busy = false;
    s->cx_irq_setup = 0;
    s->counter_epoch_ns = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    s->watchdog_epoch_ns = s->counter_epoch_ns;
    *gmu_reg(s, GMU_CM3_SYSRESET) = 1;
    *gmu_reg(s, GMU_CM3_CFG) = 0x4052;
    *gmu_reg(s, GMU_GMU2HOST_INTR_MASK) = UINT32_MAX;
    *gmu_reg(s, GMU_AO_HOST_INTERRUPT_MASK) = UINT32_MAX;
    gmu_update_irqs(s);
    gmu_watchdog_schedule(s);
}

static int gmu_pre_load(void *opaque)
{
    TB371FCGMUState *s = opaque;

    /* Old streams and the default state have no LM validity subsection. */
    s->lm_config_valid = 0;
    return 0;
}

static int gmu_post_load(void *opaque, int version)
{
    TB371FCGMUState *s = opaque;

    if ((s->lm_config_valid & ~0x3fU) ||
        ((s->lm_config_valid & 1) &&
         (*gmu_reg(s, GMU_LM_CONFIG_FIRST) & GMU_LM_CONFIG_ENABLE)) ||
        ((s->lm_config_valid & 2) &&
         (*gmu_reg(s, GMU_LM_CONFIG_FIRST + 1) & GMU_LM_CONFIG_ENABLE)) ||
        ((s->lm_config_valid & 4) &&
         *gmu_reg(s, GMU_LM_CONFIG_FIRST + 2))) {
        return -EINVAL;
    }
    gmu_update_irqs(s);
    return 0;
}

static bool gmu_migration_allowed(void *opaque, Error **errp)
{
    TB371FCGMUState *s = opaque;

    if (s->rpmh_config_reference) {
        error_setg(errp, TYPE_TB371FC_GMU
                   ": gmu-rpmh-config-reference has no migration "
                   "or snapshot contract");
        return false;
    }
    if (s->sptprac_diagnostic) {
        error_setg(errp, TYPE_TB371FC_GMU
                   ": external SPTPRAC observations cannot be migrated");
        return false;
    }
    return true;
}

void tb371fc_gmu_set_rpmh_config_reference(DeviceState *dev, bool enabled)
{
    TB371FCGMUState *s = TB371FC_GMU(dev);

    assert(!dev->realized);
    s->rpmh_config_reference = enabled;
}

static bool gmu_rpmh_config_reference(Object *obj, Error **errp)
{
    return TB371FC_GMU(obj)->rpmh_config_reference;
}

static bool gmu_lm_config_needed(void *opaque)
{
    TB371FCGMUState *s = opaque;

    return s->lm_config_valid != 0;
}

static const VMStateDescription vmstate_gmu_lm_config = {
    .name = TYPE_TB371FC_GMU "/lm-config",
    .version_id = 1,
    .minimum_version_id = 1,
    .needed = gmu_lm_config_needed,
    .fields = (const VMStateField[]) {
        /* The six stored words already reside in the main regs array. */
        VMSTATE_UINT8(lm_config_valid, TB371FCGMUState),
        VMSTATE_END_OF_LIST()
    }
};

static bool gmu_pre_load_with_config(void *opaque, Error **errp)
{
    if (!gmu_migration_allowed(opaque, errp)) {
        return false;
    }
    return gmu_pre_load(opaque) == 0;
}

static const VMStateDescription vmstate_gmu = {
    .name = TYPE_TB371FC_GMU,
    /* Preserve the legacy wire layout when LM state remains unknown. */
    .version_id = 2,
    .minimum_version_id = 2,
    /* Existing section: old streams also pass through this incoming guard. */
    .pre_save_errp = gmu_migration_allowed,
    .pre_load_errp = gmu_pre_load_with_config,
    .post_load = gmu_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_ARRAY(regs, TB371FCGMUState, GMU_REG_COUNT),
        VMSTATE_BOOL(held_reset, TB371FCGMUState),
        VMSTATE_BOOL(gpu_busy, TB371FCGMUState),
        VMSTATE_UINT8(cx_irq_setup, TB371FCGMUState),
        VMSTATE_INT64(counter_epoch_ns, TB371FCGMUState),
        VMSTATE_INT64(watchdog_epoch_ns, TB371FCGMUState),
        VMSTATE_TIMER_PTR(watchdog, TB371FCGMUState),
        VMSTATE_UINT64(reset_releases, TB371FCGMUState),
        VMSTATE_UINT64(firmware_status_writes, TB371FCGMUState),
        VMSTATE_UINT64(cache_commands, TB371FCGMUState),
        VMSTATE_UINT64(unknown_reads, TB371FCGMUState),
        VMSTATE_UINT64(unknown_writes, TB371FCGMUState),
        VMSTATE_END_OF_LIST()
    },
    .subsections = (const VMStateDescription * const []) {
        &vmstate_gmu_lm_config,
        NULL
    }
};

static void gmu_window_init(TB371FCGMUState *s, GMURegisterWindow *w,
                            const char *name, uint32_t first, uint32_t count)
{
    w->gmu = s;
    w->first_reg = first;
    memory_region_init_io(&w->mr, OBJECT(s), &gmu_ops, w, name, count * 4);
    memory_region_add_subregion(&s->host, (first - GMU_REG_BASE) * 4, &w->mr);
}

static void gmu_realize(DeviceState *dev, Error **errp)
{
    static const struct {
        hwaddr offset;
        hwaddr size;
        const char *local_name;
        const char *gpu_name;
    } peripheral_windows[GMU_PERIPHERAL_WINDOWS] = {
        { 0, 0xa0000, "gmu-local-regs", "gmu-gpu-regs" },
        { 0xe0000, 0x10000, "gmu-local-rscc", "gmu-gpu-rscc" },
    };
    TB371FCGMUState *s = TB371FC_GMU(dev);
    DeviceState *m3 = DEVICE(&s->armv7m);
    MemoryRegion *kernel_mr, *user_mr;
    unsigned int i;

    if (!s->smmu || !object_dynamic_cast(OBJECT(s->smmu), TYPE_ARM_SMMUV2)) {
        error_setg(errp, "tb371fc-gmu requires the GPU Arm SMMUv2 link");
        return;
    }
    if (!gmu_migration_allowed(s, &s->migration_blocker)) {
        if (migrate_add_blocker(&s->migration_blocker, errp) < 0) {
            return;
        }
    }
    kernel_mr = arm_smmuv2_get_dma_mr(s->smmu, 5);
    user_mr = arm_smmuv2_get_dma_mr(s->smmu, 4);
    memory_region_init_alias(&s->cache, OBJECT(s), "gmu-cache-sid5",
                             kernel_mr, 0x4000, 0xffc000);
    memory_region_add_subregion(&s->memory, 0x4000, &s->cache);
    memory_region_init_alias(&s->kernel_memory, OBJECT(s), "gmu-kernel-sid5",
                             kernel_mr, 0x60000000, 0x20000000);
    memory_region_add_subregion(&s->memory, 0x60000000, &s->kernel_memory);
    memory_region_init_alias(&s->user_memory, OBJECT(s), "gmu-user-sid4",
                             user_mr, 0x80000000, 0x40000000);
    memory_region_add_subregion(&s->memory, 0x80000000, &s->user_memory);

    /*
     * Native peripheral aliases proven by the captured firmware. In
     * particular, do not expose the GPU SMMU at offset 0xa0000: the M3
     * must not gain an unproven path to rewrite its own DMA permissions.
     * Unmapped holes retain normal bus-fault semantics, including all DRAM.
     */
    for (i = 0; i < ARRAY_SIZE(peripheral_windows); i++) {
        hwaddr off = peripheral_windows[i].offset;

        memory_region_init_alias(&s->local_registers[i], OBJECT(s),
            peripheral_windows[i].local_name, get_system_memory(),
            GMU_GPU_PHYS_BASE + off, peripheral_windows[i].size);
        memory_region_add_subregion(&s->memory, GMU_LOCAL_REG_BASE + off,
                                    &s->local_registers[i]);
        memory_region_init_alias(&s->gpu_registers[i], OBJECT(s),
            peripheral_windows[i].gpu_name, get_system_memory(),
            GMU_GPU_PHYS_BASE + off, peripheral_windows[i].size);
        memory_region_add_subregion(&s->memory, GMU_GPU_REG_BASE + off,
                                    &s->gpu_registers[i]);
    }

    qdev_prop_set_string(m3, "cpu-type", ARM_CPU_TYPE_NAME("cortex-m3"));
    qdev_prop_set_uint32(m3, "num-irq", 64);
    qdev_prop_set_bit(m3, "start-powered-off", true);
    object_property_set_link(OBJECT(m3), "memory", OBJECT(&s->memory),
                              &error_abort);
    qdev_connect_clock_in(m3, "cpuclk", s->cpuclk);
    qdev_connect_clock_in(m3, "refclk", s->refclk);
    if (!sysbus_realize(SYS_BUS_DEVICE(m3), errp)) {
        return;
    }
    for (i = 0; i < 4; i++) {
        /* Captured firmware registers HFI handlers at NVIC 36..39. */
        s->incoming_irq[i] = qdev_get_gpio_in(m3, 36 + i);
    }
    s->watchdog_irq = qdev_get_gpio_in(m3, 30);
    qdev_connect_gpio_out_named(m3, "SYSRESETREQ", 0,
                                qdev_get_gpio_in_named(dev, "sysresetreq", 0));

    /* Register the M-profile reset only; no image is loaded by this helper. */
    armv7m_load_kernel(s->armv7m.cpu, NULL, 0, 0);
}

static void gmu_init(Object *obj)
{
    TB371FCGMUState *s = TB371FC_GMU(obj);
    SysBusDevice *sbd = SYS_BUS_DEVICE(obj);

    object_initialize_child(obj, "armv7m", &s->armv7m, TYPE_ARMV7M);
    memory_region_init(&s->memory, obj, "gmu-address-space", UINT64_C(1) << 32);
    memory_region_init(&s->host, obj, "gmu-host-aperture", TB371FC_GMU_HOST_SIZE);
    memory_region_init_ram(&s->itcm, obj, "gmu-itcm", GMU_TCM_SIZE, &error_fatal);
    memory_region_init_ram(&s->dtcm, obj, "gmu-dtcm", GMU_TCM_SIZE, &error_fatal);
    memory_region_add_subregion(&s->memory, 0, &s->itcm);
    memory_region_add_subregion(&s->memory, GMU_DTCM_ADDR, &s->dtcm);
    memory_region_init_alias(&s->host_itcm, obj, "gmu-host-itcm", &s->itcm,
                             0, GMU_TCM_SIZE);
    memory_region_add_subregion(&s->host,
        (GMU_ITCM_REG - GMU_REG_BASE) * 4, &s->host_itcm);
    memory_region_init_alias(&s->host_dtcm, obj, "gmu-host-dtcm", &s->dtcm,
                             0, GMU_TCM_SIZE);
    memory_region_add_subregion(&s->host,
        (GMU_DTCM_REG - GMU_REG_BASE) * 4, &s->host_dtcm);
    gmu_window_init(s, &s->cx, "gmu-cx-regs", 0x1f400, 0x800);
    gmu_window_init(s, &s->ao, "gmu-ao-regs", 0x23b00, 0x100);
    sysbus_init_mmio(sbd, &s->host);
    sysbus_init_irq(sbd, &s->hfi_irq);
    sysbus_init_irq(sbd, &s->ao_irq);
    qdev_init_gpio_in_named(DEVICE(obj), gmu_cpu_sysresetreq, "sysresetreq", 1);
    qdev_init_gpio_in_named(DEVICE(obj), gmu_gpu_busy, "gpu-busy", 1);
    qdev_init_gpio_in_named(DEVICE(obj), gmu_gx_power, "gx-power-on", 1);
    qdev_init_gpio_in_named(DEVICE(obj), gmu_gx_known, "gx-state-known", 1);
    qdev_init_gpio_in_named(DEVICE(obj), gmu_sptprac_input, "sptprac-input", 7);
    object_property_add_uint8_ptr(obj, "sptprac-known-mask", &s->sptprac_known,
                                  OBJ_PROP_FLAG_READ);
    object_property_add_uint8_ptr(obj, "sptprac-value", &s->sptprac_value,
                                  OBJ_PROP_FLAG_READ);
    s->cpuclk = clock_new(obj, "cpu-clock");
    s->refclk = clock_new(obj, "reference-clock");
    clock_set_hz(s->cpuclk, 200000000);
    clock_set_hz(s->refclk, GMU_XO_HZ);
    s->watchdog = timer_new_ns(QEMU_CLOCK_VIRTUAL, gmu_watchdog_expired, s);
    object_property_add_bool(obj, "rpmh-config-reference",
                             gmu_rpmh_config_reference, NULL);
    object_property_add_uint64_ptr(obj, "reset-releases", &s->reset_releases,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "firmware-status-writes",
                                   &s->firmware_status_writes, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "cache-commands", &s->cache_commands,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "unknown-reads", &s->unknown_reads,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "unknown-writes", &s->unknown_writes,
                                   OBJ_PROP_FLAG_READ);
}

static void gmu_unrealize(DeviceState *dev)
{
    TB371FCGMUState *s = TB371FC_GMU(dev);

    if (s->migration_blocker) {
        migrate_del_blocker(&s->migration_blocker);
    }
}

static void gmu_finalize(Object *obj)
{
    TB371FCGMUState *s = TB371FC_GMU(obj);

    /* Also release a blocker if realization failed after registration. */
    if (s->migration_blocker) {
        migrate_del_blocker(&s->migration_blocker);
    }
    timer_free(s->watchdog);
}

static const Property gmu_properties[] = {
    DEFINE_PROP_BOOL("sptprac-diagnostic", TB371FCGMUState,
                     sptprac_diagnostic, false),
    DEFINE_PROP_LINK("smmu", TB371FCGMUState, smmu, TYPE_ARM_SMMUV2,
                     DeviceState *),
};

static void gmu_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);

    dc->realize = gmu_realize;
    dc->unrealize = gmu_unrealize;
    dc->vmsd = &vmstate_gmu;
    dc->desc = "Native A650 Cortex-M3 Graphics Management Unit";
    device_class_set_legacy_reset(dc, gmu_reset);
    device_class_set_props(dc, gmu_properties);
}

static const TypeInfo gmu_type = {
    .name = TYPE_TB371FC_GMU,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(TB371FCGMUState),
    .instance_init = gmu_init,
    .instance_finalize = gmu_finalize,
    .class_init = gmu_class_init,
};

static void gmu_register_types(void)
{
    type_register_static(&gmu_type);
}

type_init(gmu_register_types)
