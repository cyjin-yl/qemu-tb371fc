/* SPDX-License-Identifier: GPL-2.0-only */
/*
 * SM8250 global clock controller: software-visible register state and gates.
 * Register evidence: Linux v6.12.114 drivers/clk/qcom/gcc-sm8250.c,
 * clk-alpha-pll.c, clk-rcg2.c, clk-branch.c, gdsc.c, reset.c; the pinned
 * official Kona source supplies CPUSS topology and USB PHY pipe muxes.
 * See tb371fc/docs/gcc-sm8250.md for evidence, assumptions and limitations.
 * This implements neither analog PLLs nor undocumented Qualcomm firmware.
 */
#include "qemu/osdep.h"
#include "hw/misc/qcom-sm8250-gcc.h"
#include "hw/core/qdev-clock.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/irq.h"
#include "migration/vmstate.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "system/qtest.h"
#include "qemu/error-report.h"
#include "qemu/log.h"
#include "qemu/module.h"

#define PLL_OUTCTRL       BIT(0)
#define PLL_RESET_N       BIT(2)
#define PLL_OFFLINE_REQ   BIT(7)
#define PLL_FSM_EN        BIT(20)
#define PLL_FSM_RESET     BIT(21)
#define PLL_UPDATE        BIT(22)
#define PLL_OFFLINE_ACK   BIT(28)
#define PLL_ACK           BIT(29)
#define PLL_ACTIVE        BIT(30)
#define PLL_LOCK          BIT(31)
#define RCG_UPDATE        BIT(0)
#define RCG_ROOT_EN       BIT(1)
#define RCG_ROOT_OFF      BIT(31)
#define CBCR_OFF          BIT(31)
#define GPU_MEMNOC_GFX_CBCR 0x7100c
#define GPU_SNOC_DVM_GFX_CBCR 0x71018
#define GDSC_COLLAPSE     BIT(0)
#define GDSC_HW_CONTROL   BIT(1)
#define GDSC_RETAIN_FF    BIT(11)
#define GDSC_ON           BIT(31)
#define VIDEO_AXI0_CLK   197
#define VIDEO_AXI0_CBCR  0xb024

/* Ordering delays, in virtual ns; not measured silicon timing. */
#define PLL_LOCK_NS       5000
#define PLL_LATCH_NS      1000
#define RCG_UPDATE_NS     1000
#define GDSC_TRANSITION_NS 3000

typedef enum GccClockKind {
    GCC_NONE, GCC_PLL, GCC_POSTDIV, GCC_RCG, GCC_DIV, GCC_BRANCH, GCC_MUX,
} GccClockKind;

typedef struct GccClockDesc {
    const char *name;
    GccClockKind kind;
    uint32_t reg, enable_reg, enable_mask;
    int16_t parent;
    uint8_t mnd_width, hid_width;
    uint32_t hwcg_reg, hwcg_mask;
    int16_t parents[8];
    int16_t external;
} GccClockDesc;

typedef struct GccResetDesc {
    uint32_t reg, mask;
} GccResetDesc;

typedef struct GccPowerDesc {
    uint32_t reg;
} GccPowerDesc;

typedef struct GccRegisterDesc {
    uint32_t reg, write_mask, status_mask;
} GccRegisterDesc;

#include "qcom-sm8250-gcc-data.inc"

#define REG(s, off) ((s)->regs[(off) / 4])

static const GccRegisterDesc *gcc_find_register(hwaddr address)
{
    size_t lo = 0, hi = ARRAY_SIZE(gcc_registers);

    while (lo < hi) {
        size_t mid = lo + (hi - lo) / 2;
        if (gcc_registers[mid].reg < address) {
            lo = mid + 1;
        } else {
            hi = mid;
        }
    }
    return lo < ARRAY_SIZE(gcc_registers) &&
           gcc_registers[lo].reg == address ? &gcc_registers[lo] : NULL;
}

static bool gcc_branch_requested(QcomSm8250GccState *s, unsigned id)
{
    const GccClockDesc *d = &gcc_clocks[id];
    bool requested = (REG(s, d->enable_reg) & d->enable_mask) ||
                     s->remote_vote[id];

    /* HWCG is an explicit consumer request, not an always-running clock. */
    if (d->hwcg_mask && (REG(s, d->hwcg_reg) & d->hwcg_mask)) {
        requested &= s->hw_request[id];
    }
    return requested;
}

static void gcc_compute_demand(QcomSm8250GccState *s, bool *demand)
{
    unsigned i, pass;
    bool changed;

    memset(demand, 0, sizeof(bool) * GCC_CLOCKS);
    for (i = 0; i < GCC_CLOCKS; i++) {
        const GccClockDesc *d = &gcc_clocks[i];
        if (d->kind == GCC_BRANCH) {
            demand[i] = gcc_branch_requested(s, i);
        } else if (d->kind == GCC_RCG) {
            demand[i] = REG(s, d->reg) & RCG_ROOT_EN;
        }
    }
    /* Descriptors form a DAG; bounded iteration also tolerates table order. */
    for (pass = 0; pass < GCC_CLOCKS; pass++) {
        changed = false;
        for (i = 0; i < GCC_CLOCKS; i++) {
            const GccClockDesc *d = &gcc_clocks[i];
            if (demand[i] && d->kind != GCC_RCG && d->parent >= 0 &&
                !demand[d->parent]) {
                demand[d->parent] = true;
                changed = true;
            }
        }
        if (!changed) {
            break;
        }
    }
}

static bool gcc_rcg_valid(const GccClockDesc *d, uint32_t cfg,
                          uint32_t m, uint32_t n, uint32_t den)
{
    unsigned mode = (cfg >> 12) & 3;
    uint32_t mask = (1U << d->mnd_width) - 1;
    uint32_t numerator = m & mask;
    uint32_t denominator = ((~n) & mask) + numerator;

    if (d->parents[(cfg >> 8) & 7] == -127 || (mode && mode != 2)) {
        return false;
    }
    if (!mode) {
        return true;
    }
    /* M/N dual-edge programming follows clk_rcg2_configure(). */
    return d->mnd_width && numerator && denominator &&
           numerator <= denominator && denominator <= mask &&
           ((~den) & mask) >= numerator &&
           ((~den) & mask) <= 2 * (denominator - numerator);
}

static uint64_t gcc_rate(QcomSm8250GccState *s, int id,
                         const bool *demand, unsigned depth)
{
    const GccClockDesc *d;
    uint32_t cfg, div, mode, mask, n;
    uint64_t parent;

    if (id < 0) {
        switch (id) {
        case -1: return clock_get_hz(s->xo);
        case -2: return clock_get_hz(s->sleep);
        case -3: return clock_get_hz(s->audio);
        case -5: return clock_get_hz(s->test);
        default: return 0;
        }
    }
    if (id >= GCC_CLOCKS || depth > GCC_CLOCKS) {
        return 0;
    }
    d = &gcc_clocks[id];
    switch (d->kind) {
    case GCC_PLL:
        if (!s->pll_locked[id]) {
            return 0;
        }
        if ((REG(s, d->reg + 0xc) & 7) != 7 ||
            (!(REG(s, d->reg) & PLL_FSM_EN) &&
             !(REG(s, d->reg) & PLL_OUTCTRL))) {
            return 0;
        }
        return clock_get_hz(s->xo) *
               (((uint64_t)s->active_m[id] << 16) + s->active_n[id]) /
               65536;
    case GCC_POSTDIV:
        div = (REG(s, d->reg) >> d->mnd_width) &
              ((1U << d->hid_width) - 1);
        /* Only field=1 / divide2 is documented for GPLL0_OUT_EVEN. */
        return div == 1 ? gcc_rate(s, d->parent, demand, depth + 1) / 2 : 0;
    case GCC_DIV:
        div = ((REG(s, d->reg) >> d->mnd_width) &
               ((1U << d->hid_width) - 1)) + 1;
        return gcc_rate(s, d->parent, demand, depth + 1) / div;
    case GCC_RCG:
        if (!demand[id]) {
            return 0;
        }
        cfg = s->active_cfg[id];
        if (!gcc_rcg_valid(d, cfg, s->active_m[id], s->active_n[id],
                           s->active_d[id])) {
            return 0;
        }
        parent = gcc_rate(s, d->parents[(cfg >> 8) & 7], demand, depth + 1);
        div = cfg & ((1U << d->hid_width) - 1);
        if (div) {
            parent = parent * 2 / (div + 1);
        }
        mode = (cfg >> 12) & 3;
        if (mode) {
            mask = (1U << d->mnd_width) - 1;
            n = ((~s->active_n[id]) & mask) + (s->active_m[id] & mask);
            parent = parent * (s->active_m[id] & mask) / n;
        }
        return parent;
    case GCC_MUX: {
        unsigned selector = (REG(s, d->reg) >> d->mnd_width) &
                            ((1U << d->hid_width) - 1);
        int parent_id = d->parents[selector];

        /* -4 is this mux's preserved external PHY input; -5 is test. */
        if (parent_id == -4) {
            return clock_get_hz(s->external[d->external]);
        }
        return gcc_rate(s, parent_id, demand, depth + 1);
    }
    case GCC_BRANCH:
        if (!demand[id]) {
            return 0;
        }
        /* USB branches retain an input slot but consume their real mux. */
        if (d->external >= 0 && d->parent < 0) {
            return clock_get_hz(s->external[d->external]);
        }
        return gcc_rate(s, d->parent, demand, depth + 1);
    default:
        return 0;
    }
}

/*
 * The generated Kona category has no CCF parent/rate dependency. Its driver
 * polls the gate status independently of its (unavailable) numeric rate.
 * With no modeled fabric source, assume the digital gate can open. This
 * does not create a Clock frequency or model fabric activity/bandwidth.
 * A connected source still supplies the ordinary running/stopped status.
 */
static bool gcc_branch_off(QcomSm8250GccState *s, unsigned id,
                           const bool *demand)
{
    const GccClockDesc *d = &gcc_clocks[id];

    if ((s->parentless_gate_reference || d->reg == GPU_MEMNOC_GFX_CBCR ||
         d->reg == GPU_SNOC_DVM_GFX_CBCR) &&
        gcc_parentless[id] && d->external >= 0 && d->parent == -4 &&
        !clock_has_source(s->external[d->external])) {
        return !gcc_branch_requested(s, id);
    }
    return !gcc_rate(s, id, demand, 0);
}

/*
 * Optional observations, not silicon reset defaults or a fabricated carrier.
 * A successful whole-register write observes both the local gate request and
 * ARES.  An unrequested gate is known closed; an open request needs the existing
 * explicit parentless policy or an actual connected Clock source.
 */
static void gcc_video_axi0_publish_known(QcomSm8250GccState *s)
{
    const GccClockDesc *d = &gcc_clocks[VIDEO_AXI0_CLK];
    bool observed = s->venus_hfi_observation &&
                    !s->venus_observation_loading &&
                    s->video_axi0_observed == 1;
    bool gate_known = observed &&
        (!gcc_branch_requested(s, VIDEO_AXI0_CLK) ||
         s->parentless_gate_reference ||
         clock_has_source(s->external[d->external]));

    qemu_set_irq(s->video_axi0_reset_known_out, observed);
    qemu_set_irq(s->video_axi0_gate_known_out, gate_known);
}

static bool gcc_pll_wanted(QcomSm8250GccState *s, unsigned id)
{
    const GccClockDesc *d = &gcc_clocks[id];
    uint32_t mode = REG(s, d->reg);

    if (mode & (PLL_OFFLINE_REQ | PLL_FSM_RESET)) {
        return false;
    }
    if (mode & PLL_FSM_EN) {
        return (REG(s, d->enable_reg) & d->enable_mask) || s->remote_vote[id];
    }
    return (mode & PLL_RESET_N) && REG(s, d->reg + 0x38) == 1;
}

static bool gcc_pll_valid(QcomSm8250GccState *s, const GccClockDesc *d)
{
    uint64_t hz = clock_get_hz(s->xo) *
                  (((uint64_t)REG(s, d->reg + 4) << 16) +
                   REG(s, d->reg + 0x40)) / 65536;

    /* Kona's vendor lucid_vco table bounds, not an analog lock simulation. */
    return hz >= 249600000 && hz <= 2000000000;
}

static void gcc_update_once(QcomSm8250GccState *s)
{
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    int64_t next = INT64_MAX;
    bool demand[GCC_CLOCKS];
    unsigned i;

    for (i = 0; i < GCC_CLOCKS; i++) {
        const GccClockDesc *d = &gcc_clocks[i];
        int64_t *deadline = &s->clock_deadline[i];
        if (d->kind == GCC_PLL) {
            bool wanted = gcc_pll_wanted(s, i) && clock_get_hz(s->xo);
            bool latch = REG(s, d->reg) & PLL_UPDATE;
            int64_t *latch_deadline = &s->pll_latch_deadline[i];

            /* Lucid permits programming/latching while the output is off. */
            if (!latch || !gcc_pll_valid(s, d)) {
                s->pll_ack[i] = false;
                *latch_deadline = -1;
            } else if (!s->pll_ack[i]) {
                if (*latch_deadline < 0) {
                    *latch_deadline = now + PLL_LATCH_NS;
                } else if (now >= *latch_deadline) {
                    s->active_m[i] = REG(s, d->reg + 4);
                    s->active_n[i] = REG(s, d->reg + 0x40);
                    s->pll_ack[i] = true;
                    *latch_deadline = -1;
                }
            }
            if (*latch_deadline >= 0) {
                next = MIN(next, *latch_deadline);
            }
            if (!wanted) {
                s->pll_locked[i] = false;
                *deadline = -1;
            } else if (!s->pll_locked[i]) {
                if (!gcc_pll_valid(s, d)) {
                    *deadline = -1;
                } else if (*deadline < 0) {
                    *deadline = now + PLL_LOCK_NS;
                } else if (now >= *deadline) {
                    s->active_m[i] = REG(s, d->reg + 4);
                    s->active_n[i] = REG(s, d->reg + 0x40);
                    s->pll_locked[i] = true;
                    *deadline = -1;
                }
            } else {
                *deadline = -1;
            }
        } else if (d->kind == GCC_RCG) {
            uint32_t r = d->reg;
            if (!(REG(s, r) & RCG_UPDATE)) {
                *deadline = -1;
            } else if (clock_get_hz(s->xo) &&
                       gcc_rcg_valid(d, REG(s, r + 4), REG(s, r + 8),
                                     REG(s, r + 12), REG(s, r + 16))) {
                if (*deadline < 0) {
                    *deadline = now + RCG_UPDATE_NS;
                } else if (now >= *deadline) {
                    s->active_cfg[i] = REG(s, r + 4);
                    if (d->mnd_width) {
                        s->active_m[i] = REG(s, r + 8);
                        s->active_n[i] = REG(s, r + 12);
                        s->active_d[i] = REG(s, r + 16);
                    }
                    REG(s, r) &= ~RCG_UPDATE;
                    *deadline = -1;
                }
            } else {
                *deadline = -1;
            }
        }
        if (*deadline >= 0) {
            next = MIN(next, *deadline);
        }
    }
    for (i = 0; i < GCC_POWER_DOMAINS; i++) {
        uint32_t value = REG(s, gcc_power[i].reg);
        bool wanted = !(value & GDSC_COLLAPSE);
        int64_t *deadline = &s->power_deadline[i];

        if (wanted == s->power_on[i] || !clock_get_hz(s->xo) ||
            (value & GDSC_HW_CONTROL)) {
            *deadline = -1;
        } else if (*deadline < 0) {
            *deadline = now + GDSC_TRANSITION_NS;
        } else if (now >= *deadline) {
            s->power_on[i] = wanted;
            *deadline = -1;
        }
        if (*deadline >= 0) {
            next = MIN(next, *deadline);
        }
        /* Publish retention before the associated power transition. */
        qemu_set_irq(s->retention_out[i], !!(value & GDSC_RETAIN_FF));
        qemu_set_irq(s->power_out[i], s->power_on[i]);
    }
    for (i = 0; i < GCC_RESETS; i++) {
        qemu_set_irq(s->reset_out[i], !!(REG(s, gcc_resets[i].reg) &
                                      gcc_resets[i].mask));
    }
    gcc_compute_demand(s, demand);
    for (i = 0; i < GCC_CLOCKS; i++) {
        if (s->clocks[i]) {
            clock_update(s->clocks[i],
                         CLOCK_PERIOD_FROM_HZ(gcc_rate(s, i, demand, 0)));
        }
    }
    for (i = 0; i < GCC_CLOCKS; i++) {
        qemu_set_irq(s->branch_open_out[i],
                     gcc_clocks[i].kind == GCC_BRANCH &&
                     !gcc_branch_off(s, i, demand));
    }
    gcc_video_axi0_publish_known(s);
    if (next < INT64_MAX) {
        timer_mod_ns(s->timer, next);
    } else {
        timer_del(s->timer);
    }
}

static void gcc_update(QcomSm8250GccState *s)
{
    unsigned pass;

    if (!s->ready) {
        return;
    }
    if (s->updating) {
        s->update_pending = true;
        return;
    }
    s->updating = true;
    /*
     * A branch output can stop a PHY which then stops our external parent.
     * Settle that feedback without recursion or publishing stale PIPE rates.
     */
    for (pass = 0; pass < GCC_CLOCKS; pass++) {
        s->update_pending = false;
        gcc_update_once(s);
        if (!s->update_pending) {
            break;
        }
    }
    s->updating = false;
    if (s->update_pending) {
        int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);

        /* Do not wrap or repeatedly schedule a saturated virtual tick. */
        if (now < INT64_MAX) {
            timer_mod_ns(s->timer, now + 1);
        } else {
            timer_del(s->timer);
        }
    }
}

static MemTxResult gcc_read(void *opaque, hwaddr address, uint64_t *value,
                            unsigned size, MemTxAttrs attrs)
{
    QcomSm8250GccState *s = opaque;
    const GccRegisterDesc *reg = gcc_find_register(address);
    bool demand[GCC_CLOCKS];
    unsigned i;
    uint32_t result;

    if (!reg) {
        qemu_log_mask(LOG_UNIMP, TYPE_QCOM_SM8250_GCC
                      ": unsupported read at 0x%" HWADDR_PRIx "\n", address);
        *value = 0;
        return MEMTX_ERROR;
    }
    gcc_update(s);
    result = REG(s, address);
    gcc_compute_demand(s, demand);
    for (i = 0; i < GCC_CLOCKS; i++) {
        const GccClockDesc *d = &gcc_clocks[i];
        if (d->kind == GCC_PLL) {
            if (address == d->reg) {
                if (s->pll_locked[i]) {
                    result |= PLL_LOCK;
                    if (REG(s, d->reg) & PLL_FSM_EN) {
                        result |= PLL_ACTIVE | PLL_OUTCTRL;
                    }
                }
                if (s->pll_ack[i]) {
                    result |= PLL_ACK;
                }
                if (result & PLL_OFFLINE_REQ) {
                    result |= PLL_OFFLINE_ACK;
                }
            } else if (address == d->reg + 0x30 && s->pll_locked[i]) {
                result |= BIT(27);
            } else if (address == d->reg + 0x38 &&
                       s->pll_locked[i] && (REG(s, d->reg) & PLL_FSM_EN)) {
                result = 1;
            }
        } else if (d->kind == GCC_RCG && address == d->reg) {
            if (!gcc_rate(s, i, demand, 0)) {
                result |= RCG_ROOT_OFF;
            }
            if (s->active_cfg[i] != REG(s, d->reg + 4)) {
                result |= BIT(4);
            }
            if (d->mnd_width) {
                if (s->active_n[i] != REG(s, d->reg + 12)) {
                    result |= BIT(5);
                }
                if (s->active_m[i] != REG(s, d->reg + 8)) {
                    result |= BIT(6);
                }
                if (s->active_d[i] != REG(s, d->reg + 16)) {
                    result |= BIT(7);
                }
            }
        } else if (d->kind == GCC_BRANCH && address == d->reg) {
            if (gcc_branch_off(s, i, demand)) {
                result |= CBCR_OFF;
            }
        }
    }
    for (i = 0; i < GCC_POWER_DOMAINS; i++) {
        if (address == gcc_power[i].reg && s->power_on[i]) {
            result |= GDSC_ON;
        }
    }
    *value = result;
    return MEMTX_OK;
}

static MemTxResult gcc_write(void *opaque, hwaddr address, uint64_t value,
                             unsigned size, MemTxAttrs attrs)
{
    QcomSm8250GccState *s = opaque;
    const GccRegisterDesc *reg = gcc_find_register(address);
    uint32_t bits = value;
    unsigned i;

    if (!reg || (bits & ~(reg->write_mask | reg->status_mask))) {
        qemu_log_mask(LOG_UNIMP, TYPE_QCOM_SM8250_GCC
                      ": unsupported write 0x%08x at 0x%" HWADDR_PRIx "\n",
                      bits, address);
        return MEMTX_ERROR;
    }
    for (i = 0; i < GCC_POWER_DOMAINS; i++) {
        if (address == gcc_power[i].reg && (bits & GDSC_HW_CONTROL)) {
            qemu_log_mask(LOG_UNIMP, TYPE_QCOM_SM8250_GCC
                          ": GDSC hardware power control is not implemented\n");
            return MEMTX_ERROR;
        }
    }
    for (i = 0; i < GCC_CLOCKS; i++) {
        const GccClockDesc *d = &gcc_clocks[i];
        if (d->kind == GCC_PLL && address == d->reg + 0xc &&
            (bits & 7) != 0 && (bits & 7) != 7) {
            qemu_log_mask(LOG_UNIMP, TYPE_QCOM_SM8250_GCC
                          ": independently gated Lucid outputs not modelled\n");
            return MEMTX_ERROR;
        }
    }
    if (s->venus_hfi_observation && address == VIDEO_AXI0_CBCR) {
        /* Publish first evidence after the existing level/Clock outputs. */
        s->video_axi0_observed = 1;
    }
    REG(s, address) = (REG(s, address) & ~reg->write_mask) |
                      (bits & reg->write_mask);
    for (i = 0; i < GCC_CLOCKS; i++) {
        const GccClockDesc *d = &gcc_clocks[i];
        if (d->kind == GCC_RCG && address == d->reg &&
            (bits & RCG_UPDATE) &&
            !gcc_rcg_valid(d, REG(s, address + 4), REG(s, address + 8),
                           REG(s, address + 12), REG(s, address + 16))) {
            qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_SM8250_GCC
                          ": invalid RCG programming for %s; UPDATE pending\n",
                          d->name);
        } else if (d->kind == GCC_PLL && address == d->reg &&
                   (bits & PLL_UPDATE) && !gcc_pll_valid(s, d)) {
            qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_SM8250_GCC
                          ": invalid PLL programming for %s; no latch ACK\n",
                          d->name);
        }
    }
    if (address == 0x4d110 || address == 0x71028) {
        qemu_log_mask(LOG_UNIMP, TYPE_QCOM_SM8250_GCC
                      ": GPU/NPU active-request routing retained; consumers"
                      " are not modelled\n");
    }
    gcc_update(s);
    return MEMTX_OK;
}

static const MemoryRegionOps gcc_ops = {
    .read_with_attrs = gcc_read,
    .write_with_attrs = gcc_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 4, .max_access_size = 4,
               .unaligned = false },
    .impl = { .min_access_size = 4, .max_access_size = 4 },
};

static void gcc_timer(void *opaque)
{
    gcc_update(opaque);
}

static void gcc_clock_changed(void *opaque, ClockEvent event)
{
    gcc_update(opaque);
}

static void gcc_remote_vote(void *opaque, int n, int level)
{
    QcomSm8250GccState *s = opaque;
    if (gcc_clocks[n].kind != GCC_PLL && gcc_clocks[n].kind != GCC_BRANCH) {
        qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_SM8250_GCC
                      ": remote vote on non-votable clock %d\n", n);
        return;
    }
    s->remote_vote[n] = level;
    gcc_update(s);
}

static void gcc_hw_request(void *opaque, int n, int level)
{
    QcomSm8250GccState *s = opaque;
    s->hw_request[n] = level;
    gcc_update(s);
}

static void gcc_reset(DeviceState *dev)
{
    QcomSm8250GccState *s = QCOM_SM8250_GCC(dev);
    unsigned i;

    s->ready = false;
    s->venus_observation_loading = false;
    s->video_axi0_observed = 0;
    gcc_video_axi0_publish_known(s);
    timer_del(s->timer);
    memset(s->regs, 0, sizeof(s->regs));
    memset(s->active_cfg, 0, sizeof(s->active_cfg));
    memset(s->active_m, 0, sizeof(s->active_m));
    memset(s->active_n, 0, sizeof(s->active_n));
    memset(s->active_d, 0, sizeof(s->active_d));
    memset(s->pll_locked, 0, sizeof(s->pll_locked));
    memset(s->pll_ack, 0, sizeof(s->pll_ack));
    memset(s->power_on, 0, sizeof(s->power_on));
    /* Inputs (remote-vote/hw-request and parent clocks) belong to providers. */
    for (i = 0; i < GCC_CLOCKS; i++) {
        s->clock_deadline[i] = -1;
    }
    for (i = 0; i < ARRAY_SIZE(s->pll_latch_deadline); i++) {
        s->pll_latch_deadline[i] = -1;
    }
    for (i = 0; i < GCC_POWER_DOMAINS; i++) {
        s->power_deadline[i] = -1;
        REG(s, gcc_power[i].reg) = GDSC_COLLAPSE;
    }
    if (s->boot_configured) {
        /* Explicit Linux-entry firmware assumption; not a silicon POR dump. */
        REG(s, 0) = PLL_FSM_EN | PLL_RESET_N;
        REG(s, 4) = 31;
        REG(s, 0x40) = 0x4000;
        REG(s, 0xc) = 0x107; /* 600 MHz main, 300 MHz even at 19.2 MHz XO */
        REG(s, 0x52018) = BIT(0);
        s->active_m[0] = 31;
        s->active_n[0] = 0x4000;
        s->pll_locked[0] = clock_get_hz(s->xo) != 0;
        /* Console at 0xa90000: wrapper 1 SE4, not wrapper 2. */
        REG(s, 0x184d4) = (6 << 8) | (2 << 12) | 1;
        REG(s, 0x184d8) = 384;
        REG(s, 0x184dc) = (~(15625 - 384)) & 0xffff;
        REG(s, 0x184e0) = (~15625) & 0xffff;
        s->active_cfg[114] = REG(s, 0x184d4);
        s->active_m[114] = REG(s, 0x184d8);
        s->active_n[114] = REG(s, 0x184dc);
        s->active_d[114] = REG(s, 0x184e0);
        REG(s, 0x52008) = BIT(26) | BIT(20) | BIT(21);
    }
    if (s->ufs_qref_handoff) {
        /* Explicit inferred firmware handoff; subsequent writes stay real. */
        REG(s, 0x8c000) = BIT(0);
    }
    s->ready = true;
    s->updating = false;
    s->update_pending = false;
    gcc_update(s);
}

static int gcc_pre_save(void *opaque)
{
    QcomSm8250GccState *s = opaque;

    if (s->pcie_selection_profile > 2) {
        error_report(TYPE_QCOM_SM8250_GCC ": invalid PCIe selection profile");
        return -EINVAL;
    }
    s->migrated_venus_hfi_observation = s->venus_hfi_observation;
    s->migrated_pcie_selection_profile = s->pcie_selection_profile;
    s->migrated_sdcc2_reference_profile = s->sdcc2_reference_profile;
    s->migrated_parentless_profile = s->parentless_gate_reference;
    s->migrated_ufs_qref_handoff = s->ufs_qref_handoff;
    return 0;
}

static int gcc_pre_load(void *opaque)
{
    QcomSm8250GccState *s = opaque;

    s->venus_observation_loading = true;
    s->migrated_venus_hfi_observation = 0;
    s->video_axi0_observed = 0;
    gcc_video_axi0_publish_known(s);
    s->migrated_parentless_profile = 0;
    s->migrated_ufs_qref_handoff = 0;
    /* Older off-profile streams lack the optional selection subsection. */
    s->migrated_pcie_selection_profile = 0;
    s->migrated_sdcc2_reference_profile = 0;
    return 0;
}

static int gcc_post_load(void *opaque, int version)
{
    QcomSm8250GccState *s = opaque;
    size_t i;
    unsigned reg_index = 0;

    if (s->migrated_venus_hfi_observation != s->venus_hfi_observation ||
        s->video_axi0_observed > 1 ||
        (!s->venus_hfi_observation && s->video_axi0_observed)) {
        error_report(TYPE_QCOM_SM8250_GCC
                     ": Venus observation profile/state differs in migration");
        return -EINVAL;
    }
    if (s->migrated_parentless_profile != s->parentless_gate_reference) {
        error_report(TYPE_QCOM_SM8250_GCC
                     ": parentless gate profile differs in migration");
        return -EINVAL;
    }
    if (s->migrated_ufs_qref_handoff != s->ufs_qref_handoff) {
        error_report(TYPE_QCOM_SM8250_GCC
                     ": ufs-qref-handoff profile mismatch");
        return -EINVAL;
    }
    if (s->pcie_selection_profile > 2 ||
        s->migrated_pcie_selection_profile != s->pcie_selection_profile) {
        error_report(TYPE_QCOM_SM8250_GCC
                     ": PCIe selection profile mismatch");
        return -EINVAL;
    }
    if (s->migrated_sdcc2_reference_profile != s->sdcc2_reference_profile) {
        error_report(TYPE_QCOM_SM8250_GCC
                     ": SDCC2 reference profile mismatch");
        return -EINVAL;
    }
    /* Reject corrupt or reserved state on incoming migration. */
    for (i = 0; i < GCC_REGISTER_WORDS; i++) {
        if (reg_index < ARRAY_SIZE(gcc_registers) &&
            gcc_registers[reg_index].reg == i * 4) {
            if (s->regs[i] & ~gcc_registers[reg_index].write_mask) {
                return -EINVAL;
            }
            reg_index++;
        } else if (s->regs[i]) {
            return -EINVAL;
        }
    }
    for (i = 0; i < GCC_CLOCKS; i++) {
        const GccClockDesc *d = &gcc_clocks[i];
        if (s->clock_deadline[i] < -1 ||
            (d->kind != GCC_PLL && d->kind != GCC_RCG &&
             s->clock_deadline[i] != -1) ||
            (d->kind == GCC_RCG &&
             !gcc_rcg_valid(d, s->active_cfg[i], s->active_m[i],
                            s->active_n[i], s->active_d[i]))) {
            return -EINVAL;
        }
        if (d->kind == GCC_RCG) {
            uint32_t mask = (1U << d->mnd_width) - 1;
            const GccRegisterDesc *cfg = gcc_find_register(d->reg + 4);
            if ((s->active_cfg[i] & ~cfg->write_mask) ||
                ((s->active_m[i] | s->active_n[i] | s->active_d[i]) &
                 ~mask)) {
                return -EINVAL;
            }
        } else if (d->kind == GCC_PLL) {
            if (s->active_cfg[i] || s->active_d[i] ||
                s->active_m[i] > 0xffff || s->active_n[i] > 0xffff) {
                return -EINVAL;
            }
        } else if (s->active_cfg[i] || s->active_m[i] ||
                   s->active_n[i] || s->active_d[i]) {
            return -EINVAL;
        }
    }
    for (i = 0; i < ARRAY_SIZE(s->pll_latch_deadline); i++) {
        if (s->pll_latch_deadline[i] < -1 ||
            (i == 1 && (s->pll_latch_deadline[i] != -1 ||
                        s->pll_locked[i] || s->pll_ack[i]))) {
            return -EINVAL;
        }
    }
    for (i = 0; i < GCC_POWER_DOMAINS; i++) {
        if (s->power_deadline[i] < -1 ||
            (REG(s, gcc_power[i].reg) & GDSC_HW_CONTROL)) {
            return -EINVAL;
        }
    }
    s->ready = true;
    s->updating = false;
    s->update_pending = false;
    s->venus_observation_loading = false;
    gcc_update(s);
    return 0;
}

static bool gcc_parentless_needed(void *opaque)
{
    return QCOM_SM8250_GCC(opaque)->parentless_gate_reference;
}

static const VMStateDescription vmstate_gcc_parentless = {
    .name = TYPE_QCOM_SM8250_GCC "/parentless-gate-reference",
    .version_id = 1,
    .minimum_version_id = 1,
    .needed = gcc_parentless_needed,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32(migrated_parentless_profile, QcomSm8250GccState),
        VMSTATE_END_OF_LIST()
    },
};

static bool gcc_ufs_qref_handoff_needed(void *opaque)
{
    return QCOM_SM8250_GCC(opaque)->ufs_qref_handoff;
}

static const VMStateDescription vmstate_gcc_ufs_qref_handoff = {
    .name = TYPE_QCOM_SM8250_GCC "/ufs-qref-handoff",
    .version_id = 1,
    .minimum_version_id = 1,
    .needed = gcc_ufs_qref_handoff_needed,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32(migrated_ufs_qref_handoff, QcomSm8250GccState),
        VMSTATE_END_OF_LIST()
    },
};

static bool gcc_pcie_selection_needed(void *opaque)
{
    return QCOM_SM8250_GCC(opaque)->pcie_selection_profile != 0;
}

static const VMStateDescription vmstate_gcc_pcie_selection = {
    .name = TYPE_QCOM_SM8250_GCC "/pcie-selection-profile",
    .version_id = 1,
    .minimum_version_id = 1,
    .needed = gcc_pcie_selection_needed,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32(migrated_pcie_selection_profile, QcomSm8250GccState),
        VMSTATE_END_OF_LIST()
    },
};

static bool gcc_sdcc2_reference_needed(void *opaque)
{
    return QCOM_SM8250_GCC(opaque)->sdcc2_reference_profile;
}

static const VMStateDescription vmstate_gcc_sdcc2_reference = {
    .name = TYPE_QCOM_SM8250_GCC "/sdcc2-reference-profile",
    .version_id = 1,
    .minimum_version_id = 1,
    .needed = gcc_sdcc2_reference_needed,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32(migrated_sdcc2_reference_profile, QcomSm8250GccState),
        VMSTATE_END_OF_LIST()
    },
};

static bool gcc_venus_observation_needed(void *opaque)
{
    return QCOM_SM8250_GCC(opaque)->venus_hfi_observation;
}

static const VMStateDescription vmstate_gcc_venus_observation = {
    .name = TYPE_QCOM_SM8250_GCC "/venus-hfi-observation",
    .version_id = 1,
    .minimum_version_id = 1,
    .needed = gcc_venus_observation_needed,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32(migrated_venus_hfi_observation, QcomSm8250GccState),
        VMSTATE_UINT32(video_axi0_observed, QcomSm8250GccState),
        VMSTATE_END_OF_LIST()
    },
};

static const VMStateDescription vmstate_gcc = {
    .name = TYPE_QCOM_SM8250_GCC,
    /*
     * v1 had 84 external inputs; v2 corrected CPUSS and retained 83.
     * v3 keeps those 83 slots/names but adds the shared USB mux test input.
     * v4 binds the corrected WRAP1 console wiring and firmware clock seed.
     * The payload is unchanged, but old WRAP2 streams are incompatible,
     * including boards with the PSCI reference profile disabled.
     * Reject older streams before decoding their clock state.
     */
    .version_id = 4,
    .minimum_version_id = 4,
    .pre_save = gcc_pre_save,
    .pre_load = gcc_pre_load,
    .post_load = gcc_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_ARRAY(regs, QcomSm8250GccState, GCC_REGISTER_WORDS),
        VMSTATE_UINT32_ARRAY(active_cfg, QcomSm8250GccState, GCC_CLOCKS),
        VMSTATE_UINT32_ARRAY(active_m, QcomSm8250GccState, GCC_CLOCKS),
        VMSTATE_UINT32_ARRAY(active_n, QcomSm8250GccState, GCC_CLOCKS),
        VMSTATE_UINT32_ARRAY(active_d, QcomSm8250GccState, GCC_CLOCKS),
        VMSTATE_INT64_ARRAY(clock_deadline, QcomSm8250GccState, GCC_CLOCKS),
        VMSTATE_INT64_ARRAY(power_deadline, QcomSm8250GccState,
                            GCC_POWER_DOMAINS),
        VMSTATE_INT64_ARRAY(pll_latch_deadline, QcomSm8250GccState, 4),
        VMSTATE_BOOL_ARRAY(pll_locked, QcomSm8250GccState, 4),
        VMSTATE_BOOL_ARRAY(pll_ack, QcomSm8250GccState, 4),
        VMSTATE_BOOL_ARRAY(power_on, QcomSm8250GccState, GCC_POWER_DOMAINS),
        VMSTATE_BOOL_ARRAY(remote_vote, QcomSm8250GccState, GCC_CLOCKS),
        VMSTATE_BOOL_ARRAY(hw_request, QcomSm8250GccState, GCC_CLOCKS),
        VMSTATE_CLOCK(xo, QcomSm8250GccState),
        VMSTATE_CLOCK(sleep, QcomSm8250GccState),
        VMSTATE_CLOCK(audio, QcomSm8250GccState),
        VMSTATE_CLOCK(test, QcomSm8250GccState),
        VMSTATE_ARRAY_CLOCK(external, QcomSm8250GccState,
                             GCC_EXTERNAL_PARENTS),
        VMSTATE_END_OF_LIST()
    },
    .subsections = (const VMStateDescription * const []) {
        &vmstate_gcc_parentless,
        &vmstate_gcc_ufs_qref_handoff,
        &vmstate_gcc_pcie_selection,
        &vmstate_gcc_sdcc2_reference,
        &vmstate_gcc_venus_observation,
        NULL
    },
};

/*
 * Explicit synthetic providers for compiled QTest coverage. Normal TCG
 * exposes only the real Clock inputs; it has none of these fixture knobs.
 * Setters alter inputs, never the mux/branch outputs, and cannot override
 * a real connected provider.
 */
static void gcc_fixture_clock_get(Object *obj, Visitor *v, const char *name,
                                  void *opaque, Error **errp)
{
    Clock *input = opaque;
    uint32_t hz = clock_get_hz(input);

    visit_type_uint32(v, name, &hz, errp);
}

static void gcc_fixture_clock_set(Object *obj, Visitor *v, const char *name,
                                  void *opaque, Error **errp)
{
    QcomSm8250GccState *s = QCOM_SM8250_GCC(obj);
    Clock *input = opaque;
    uint32_t hz;

    if (!visit_type_uint32(v, name, &hz, errp)) {
        return;
    }
    if (clock_has_source(input)) {
        error_setg(errp, "%s cannot override a connected clock source", name);
        return;
    }
    clock_set_hz(input, hz);
    gcc_update(s);
}

static void gcc_init(Object *obj)
{
    QcomSm8250GccState *s = QCOM_SM8250_GCC(obj);
    DeviceState *dev = DEVICE(obj);
    unsigned i, count = 0;

    memory_region_init_io(&s->iomem, obj, &gcc_ops, s,
                          TYPE_QCOM_SM8250_GCC, SM8250_GCC_MMIO_SIZE);
    sysbus_init_mmio(SYS_BUS_DEVICE(s), &s->iomem);
    qdev_init_gpio_out_named(dev, s->reset_out, "reset", GCC_RESETS);
    qdev_init_gpio_out_named(dev, s->power_out, "power", GCC_POWER_DOMAINS);
    qdev_init_gpio_out_named(dev, s->retention_out, "retain-regs",
                            GCC_POWER_DOMAINS);
    qdev_init_gpio_out_named(dev, s->branch_open_out, "branch-open", GCC_CLOCKS);
    qdev_init_gpio_out_named(dev, &s->video_axi0_gate_known_out,
                            "video-axi0-gate-known", 1);
    qdev_init_gpio_out_named(dev, &s->video_axi0_reset_known_out,
                            "video-axi0-reset-known", 1);
    qdev_init_gpio_in_named(dev, gcc_remote_vote, "remote-vote", GCC_CLOCKS);
    qdev_init_gpio_in_named(dev, gcc_hw_request, "hw-request", GCC_CLOCKS);
    s->xo = qdev_init_clock_in(dev, "xo", gcc_clock_changed, s, ClockUpdate);
    s->sleep = qdev_init_clock_in(dev, "sleep", gcc_clock_changed, s,
                                 ClockUpdate);
    s->audio = qdev_init_clock_in(dev, "audio", gcc_clock_changed, s,
                                 ClockUpdate);
    s->test = qdev_init_clock_in(dev, "core_bi_pll_test_se",
                                gcc_clock_changed, s, ClockUpdate);
    for (i = 0; i < GCC_CLOCKS; i++) {
        const GccClockDesc *d = &gcc_clocks[i];
        if (d->name) {
            s->clocks[i] = qdev_init_clock_out(dev, d->name);
        }
        if (d->kind == GCC_BRANCH && d->external >= 0) {
            g_autofree char *name = g_strdup_printf("%s_parent", d->name);
            s->external[d->external] = qdev_init_clock_in(dev, name,
                                            gcc_clock_changed, s, ClockUpdate);
            count++;
        }
    }
    assert(count == GCC_EXTERNAL_PARENTS);
    if (qtest_enabled()) {
        object_property_add(obj, "qtest-usb3-primary-phy-hz", "uint32",
                            gcc_fixture_clock_get, gcc_fixture_clock_set,
                            NULL, qdev_get_clock_in(dev,
                                "gcc_usb3_prim_phy_pipe_clk_parent"));
        object_property_add(obj, "qtest-usb3-secondary-phy-hz", "uint32",
                            gcc_fixture_clock_get, gcc_fixture_clock_set,
                            NULL, qdev_get_clock_in(dev,
                                "gcc_usb3_sec_phy_pipe_clk_parent"));
        object_property_add(obj, "qtest-core-bi-pll-test-hz", "uint32",
                            gcc_fixture_clock_get, gcc_fixture_clock_set,
                            NULL, s->test);
    }
    s->timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, gcc_timer, s);
}

static void gcc_finalize(Object *obj)
{
    QcomSm8250GccState *s = QCOM_SM8250_GCC(obj);
    timer_free(s->timer);
}

static const Property gcc_properties[] = {
    DEFINE_PROP_BOOL("boot-configured", QcomSm8250GccState,
                     boot_configured, false),
    DEFINE_PROP_BOOL("venus-hfi-observation", QcomSm8250GccState,
                     venus_hfi_observation, false),
    DEFINE_PROP_BOOL("parentless-gate-reference", QcomSm8250GccState,
                     parentless_gate_reference, false),
    DEFINE_PROP_BOOL("ufs-qref-handoff", QcomSm8250GccState,
                     ufs_qref_handoff, false),
    DEFINE_PROP_BOOL("sdcc2-reference-profile", QcomSm8250GccState,
                     sdcc2_reference_profile, false),
    DEFINE_PROP_UINT32("pcie-selection-profile", QcomSm8250GccState,
                       pcie_selection_profile, 0),
};

static void gcc_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);
    dc->desc = "Qualcomm SM8250 GCC register and clock-gate model";
    dc->vmsd = &vmstate_gcc;
    device_class_set_props(dc, gcc_properties);
    device_class_set_legacy_reset(dc, gcc_reset);
}

static const TypeInfo gcc_info = {
    .name = TYPE_QCOM_SM8250_GCC,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(QcomSm8250GccState),
    .instance_init = gcc_init,
    .instance_finalize = gcc_finalize,
    .class_init = gcc_class_init,
};

static void gcc_register_types(void)
{
    type_register_static(&gcc_info);
}
type_init(gcc_register_types)
