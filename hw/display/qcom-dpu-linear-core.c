/* SPDX-License-Identifier: GPL-2.0-or-later */
/* SM8250 programmed video datapath. See tb371fc/docs/dpu-linear-reference.md for the
 * fixed public driver references and intentionally unsupported stages. */
#ifdef QCOM_DPU_LINEAR_STANDALONE
#include <stdio.h>
#include <string.h>
#else
#include "qemu/osdep.h"
#endif
#include "hw/display/qcom-dpu-linear.h"

#define DPU_BIT(n) (UINT32_C(1) << (n))
#define R(a, off) ((a)[(off) / 4])
#define PIPE_FLUSH (DPU_BIT(0) | DPU_BIT(1) | DPU_BIT(2) | DPU_BIT(18) | DPU_BIT(11) | \
                    DPU_BIT(12) | DPU_BIT(24) | DPU_BIT(25))
#define LM_FLUSH (DPU_BIT(6) | DPU_BIT(7) | DPU_BIT(8) | DPU_BIT(9) | DPU_BIT(10) | DPU_BIT(20))
#define SUPPORTED_FLUSH (PIPE_FLUSH | LM_FLUSH | DPU_BIT(17) | DPU_BIT(31) | DPU_BIT(23))

static const uint32_t pipe_bases[] = {
    0x5000, 0x7000, 0x9000, 0xb000, 0x25000, 0x27000, 0x29000, 0x2b000,
};
static const unsigned pipe_flush[] = { 0, 1, 2, 18, 11, 12, 24, 25 };
static const unsigned lm_flush[] = { 6, 7, 8, 9, 10, 20 };
static const unsigned ctl_irq[] = { 9, 10, 11, 12, 13, 23 };

/* SM8250 DPU 6.0 VBIF XIN IDs, per pipe: VIG0..3 then DMA0..3 (dpu_6_0_sm8250.h). */
static const uint8_t pipe_xin[8] = { 0, 4, 8, 12, 1, 5, 9, 13 };

const QcomDpuLinearWindow qcom_dpu_linear_windows[] = {
    { 0, 4 }, { 0x1000, 0x494 },
    { 0x2000, 0x1e0 }, { 0x2200, 0x1e0 }, { 0x2400, 0x1e0 },
    { 0x2600, 0x1e0 }, { 0x2800, 0x1e0 }, { 0x2a00, 0x1e0 },
    { 0x5000, 0x1f8 }, { 0x7000, 0x1f8 }, { 0x9000, 0x1f8 },
    { 0xb000, 0x1f8 }, { 0x25000, 0x1f8 }, { 0x27000, 0x1f8 },
    { 0x29000, 0x1f8 }, { 0x2b000, 0x1f8 },
    { 0x45000, 0x320 }, { 0x46000, 0x320 }, { 0x47000, 0x320 },
    { 0x48000, 0x320 }, { 0x49000, 0x320 }, { 0x4a000, 0x320 },
    { 0x6b000, 0x280 }, { 0x6b800, 0x2c0 },
    { 0x6c000, 0x2c0 }, { 0x6c800, 0x280 },
    { 0x6e800, 0xc }, { 0x6e900, 0xc },
    { 0x71000, 0xd4 }, { 0x71800, 0xd4 }, { 0x72000, 0xd4 },
    { 0x72800, 0xd4 }, { 0x73000, 0xd4 }, { 0x73800, 0xd4 },
    { 0x84000, 8 }, { 0x84100, 8 }, { 0x84200, 8 },
};
const size_t qcom_dpu_linear_window_count =
    sizeof(qcom_dpu_linear_windows) / sizeof(qcom_dpu_linear_windows[0]);

/* SM8250 DPU 6.0 DSC_0..DSC_3 (MDP +0x80000..0x80c00 -> MDSS +0x81000..0x81c00)
 * and DSC_CTL(0..3) pingpong mux (MDSS +0x82800..0x8280f). Opt-in only. */
const QcomDpuLinearWindow qcom_dpu_dsc_windows[] = {
    { 0x81000, 0x140 }, { 0x81400, 0x140 },
    { 0x81800, 0x140 }, { 0x81c00, 0x140 },
    { 0x82800, 0x10 },
};
const size_t qcom_dpu_dsc_window_count =
    sizeof(qcom_dpu_dsc_windows) / sizeof(qcom_dpu_dsc_windows[0]);

enum Block { TOP, CTL, SSPP, LM, INTF, INTF_TEAR, PP, MERGE, DSC, DSC_CTL, INVALID };

static int fail(QcomDpuLinear *s, const char *why)
{
    snprintf(s->error, sizeof(s->error), "%s", why);
    return -1;
}

static enum Block locate(uint32_t addr, unsigned *index, uint32_t *off)
{
    unsigned i;

    if (addr & 3) {
        return INVALID;
    }
    if (addr >= 0x1000 && addr < 0x1494) {
        *index = 0; *off = addr - 0x1000;
        return TOP;
    }
    for (i = 0; i < 6; i++) {
        if (addr >= 0x2000 + 0x200 * i && addr < 0x21e0 + 0x200 * i) {
            *index = i; *off = addr - 0x2000 - 0x200 * i;
            return CTL;
        }
        if (addr >= 0x45000 + 0x1000 * i && addr < 0x45320 + 0x1000 * i) {
            *index = i; *off = addr - 0x45000 - 0x1000 * i;
            return LM;
        }
        if (addr >= 0x71000 + 0x800 * i && addr < 0x710d4 + 0x800 * i) {
            *index = i; *off = addr - 0x71000 - 0x800 * i;
            return PP;
        }
    }
    for (i = 0; i < 8; i++) {
        if (addr >= pipe_bases[i] && addr < pipe_bases[i] + 0x1f8) {
            *index = i; *off = addr - pipe_bases[i];
            return SSPP;
        }
    }
    for (i = 0; i < 4; i++) {
        if (addr >= 0x6b000 + 0x800 * i && addr < 0x6b2c0 + 0x800 * i) {
            *index = i; *off = addr - 0x6b000 - 0x800 * i;
            return INTF;
        }
    }
    for (i = 0; i < 2; i++) {
        if (addr >= 0x6e800 + 0x100 * i && addr < 0x6e80c + 0x100 * i) {
            *index = i; *off = addr - 0x6e800 - 0x100 * i;
            return INTF_TEAR;
        }
    }
    for (i = 0; i < 3; i++) {
        if (addr >= 0x84000 + 0x100 * i && addr < 0x84008 + 0x100 * i) {
            *index = i; *off = addr - 0x84000 - 0x100 * i;
            return MERGE;
        }
    }
    for (i = 0; i < QCOM_DPU_DSC_COUNT; i++) {
        if (addr >= 0x81000 + 0x400 * i && addr < 0x81140 + 0x400 * i) {
            *index = i; *off = addr - 0x81000 - 0x400 * i;
            return DSC;
        }
    }
    if (addr >= 0x82800 && addr < 0x82810) {
        *index = (addr - 0x82800) / 4;
        *off = 0;
        return DSC_CTL;
    }
    return INVALID;
}

static uint32_t *bank(QcomDpuLinearBank *b, enum Block block, unsigned i)
{
    switch (block) {
    case TOP: return b->top;
    case CTL: return b->ctl[i];
    case SSPP: return b->sspp[i];
    case LM: return b->lm[i];
    case INTF: return b->intf[i];
    case PP: return b->pp[i];
    case MERGE: return b->merge[i];
    case DSC: return b->dsc[i];
    case DSC_CTL: return &b->dsc_ctl[i];
    default: return NULL;
    }
}

static bool defined(enum Block b, uint32_t off)
{
    switch (b) {
    case TOP:
        return (off <= 0x2c) ||
               off == 0x2ac || off == 0x2b4 || off == 0x2bc || off == 0x2c4 ||
               off == 0x2f4 || off == 0x2f8 || off == 0x3f0;
    case CTL:
        return off <= 0x1c || off == 0x24 || off == 0x30 ||
               (off >= 0x40 && off <= 0x54) ||
               (off >= 0x70 && off <= 0x84) ||
               (off >= 0xa0 && off <= 0xb4) || off == 0xd0 ||
               off == 0xe4 || off == 0xe8 || off == 0xec ||
               off == 0xf4 || off == 0xf8 || off == 0xfc ||
               off == 0x100 || off == 0x104 || off == 0x108 ||
               off == 0x110 || off == 0x114 || off == 0x128;
    case SSPP:
        return (off <= 0x50 && off != 4 && off != 0x2c && off != 0x4c) ||
               (off >= 0x60 && off <= 0x78) || off == 0xb4 ||
               (off >= 0x100 && off <= 0x108) ||
               (off >= 0x110 && off <= 0x118) ||
               (off >= 0x120 && off <= 0x128) ||
               (off >= 0x130 && off <= 0x13c) ||
               (off >= 0x150 && off <= 0x188 && off != 0x15c) ||
               off == 0x1b4 || off == 0x1b8 || off == 0x1f0 || off == 0x1f4;
    case LM:
        return off == 0 || off == 4 || off == 8 || off == 0x10 ||
               (off >= 0x20 && off <= 0x114 &&
                ((off - 0x20) % 0x18 == 0 || (off - 0x20) % 0x18 == 4));
    case INTF:
        return off <= 0x50 || off == 0x60 || off == 0x64 || off == 0x68 ||
               off == 0x84 || off == 0x90 ||
               off == 0xa8 || off == 0xac || off == 0xb0 ||
               off == 0x100 || off == 0x170 ||
               off == 0x1c0 || off == 0x1c4 || off == 0x1c8 ||
               off == 0x25c || off == 0x26c;
    case INTF_TEAR:
        return off == 0x00 || off == 0x04 || off == 0x08;
    case PP:
        return off == 0 || off == 0x30 || off == 0x34 || off == 0xa0 ||
               off == 0xac || off == 0xc8;
    case MERGE: return off == 0 || off == 4;
    case DSC: return off <= 0x124;
    case DSC_CTL: return off == 0;
    default: return false;
    }
}

void qcom_dpu_linear_reset(QcomDpuLinear *s)
{
    bool dsc = s->dsc_enabled;
    unsigned i;

    memset(s, 0, sizeof(*s));
    s->dsc_enabled = dsc;
    for (i = 0; i < QCOM_DPU_DSC_COUNT; i++) {
        s->shadow.dsc_ctl[i] = 0xfu;
        s->queued.dsc_ctl[i] = 0xfu;
        s->active.dsc_ctl[i] = 0xfu;
    }
}

void qcom_dpu_linear_set_dsc(QcomDpuLinear *s, bool enabled)
{
    s->dsc_enabled = enabled;
}

bool qcom_dpu_linear_irq(const QcomDpuLinear *s)
{
    unsigned i;
    if ((s->irq_enable[0] & s->irq_status[0]) ||
        (s->irq_enable[1] & s->irq_status[1]) ||
        (s->irq_enable[2] & s->irq_status[2])) {
        return true;
    }
    for (i = 0; i < 4; i++) {
        if (s->intf_irq_enable[i] & s->intf_irq_status[i]) {
            return true;
        }
    }
    for (i = 0; i < 2; i++) {
        if (s->tear_irq_enable[i] & s->tear_irq_status[i]) {
            return true;
        }
    }
    return false;
}

int qcom_dpu_linear_read(QcomDpuLinear *s, uint32_t address, uint32_t *value)
{
    unsigned i = 0;
    uint32_t off = 0;
    enum Block b;

    if (!address) {
        *value = QCOM_DPU_LINEAR_REV;
        return 0;
    }
    b = locate(address, &i, &off);
    if (!defined(b, off) || (!s->dsc_enabled && (b == DSC || b == DSC_CTL))) {
        return fail(s, "undefined DPU register");
    }
    if (b == TOP) {
        switch (off) {
        case 0x00: *value = QCOM_DPU_LINEAR_REV; return 0;
        case 0x08: *value = s->irq_enable[1]; return 0;
        case 0x0c: *value = s->irq_status[1]; return 0;
        case 0x10: *value = s->irq_enable[0]; return 0;
        case 0x14: *value = s->irq_status[0]; return 0;
        case 0x1c: *value = s->irq_enable[2]; return 0;
        case 0x20: *value = s->irq_status[2]; return 0;
        case 0x18: case 0x24: case 0x2c: *value = 0; return 0;
        }
    }
    if (b == CTL) {
        if (off == 0x18) { *value = s->flush[i]; return 0; }
        if (off == 0x1c) { *value = !!(s->start_mask & DPU_BIT(i)); return 0; }
    }
    if (b == INTF) {
        if (off == 0xac) { *value = s->frames[i]; return 0; }
        if (off == 0x1c0) { *value = s->intf_irq_enable[i]; return 0; }
        if (off == 0x1c4) { *value = s->intf_irq_status[i]; return 0; }
        if (off == 0x1c8) { *value = 0; return 0; }
        if (off == 0x26c) { *value = !!(s->enabled_intfs & DPU_BIT(i)); return 0; }
    }
    if (b == INTF_TEAR) {
        if (off == 0x00) { *value = s->tear_irq_enable[i]; return 0; }
        if (off == 0x04) { *value = s->tear_irq_status[i]; return 0; }
        *value = 0;
        return 0;
    }
    *value = R(bank(&s->shadow, b, i), off);
    return 0;
}

static void queue_flush(QcomDpuLinear *s, unsigned c, uint32_t bits)
{
    unsigned i;

    for (i = 0; i < 8; i++) {
        if (bits & DPU_BIT(pipe_flush[i])) {
            memcpy(s->queued.sspp[i], s->shadow.sspp[i], sizeof(s->queued.sspp[i]));
        }
    }
    for (i = 0; i < 6; i++) {
        if (bits & DPU_BIT(lm_flush[i])) {
            memcpy(s->queued.lm[i], s->shadow.lm[i], sizeof(s->queued.lm[i]));
        }
    }
    if (bits & DPU_BIT(17)) {
        memcpy(s->queued.ctl[c], s->shadow.ctl[c], sizeof(s->queued.ctl[c]));
    }
    if (bits & DPU_BIT(31)) {
        uint32_t mask = R(s->shadow.ctl[c], 0x110);
        for (i = 0; i < 4; i++) {
            if (mask & DPU_BIT(i)) {
                memcpy(s->queued.intf[i], s->shadow.intf[i], sizeof(s->queued.intf[i]));
            }
        }
    }
    if (s->dsc_enabled && (bits & DPU_BIT(22))) {
        uint32_t mask = R(s->shadow.ctl[c], 0x104);
        for (i = 0; i < QCOM_DPU_DSC_COUNT; i++) {
            if (mask & DPU_BIT(i)) {
                memcpy(s->queued.dsc[i], s->shadow.dsc[i], sizeof(s->queued.dsc[i]));
                s->queued.dsc_ctl[i] = s->shadow.dsc_ctl[i];
            }
        }
    }
    s->flush[c] |= bits;
}

int qcom_dpu_linear_write(QcomDpuLinear *s, uint32_t address, uint32_t value)
{
    unsigned i = 0, j;
    uint32_t off = 0;
    enum Block b = locate(address, &i, &off);

    if (!address || !defined(b, off) ||
        (!s->dsc_enabled && (b == DSC || b == DSC_CTL))) {
        return fail(s, "undefined or read-only DPU register");
    }
    if (b == TOP) {
        switch (off) {
        case 0x00: return fail(s, "read-only DPU register");
        case 0x08: s->irq_enable[1] = value; return 0;
        case 0x10: s->irq_enable[0] = value; return 0;
        case 0x1c: s->irq_enable[2] = value; return 0;
        case 0x18: s->irq_status[0] &= ~value; return 0;
        case 0x24: s->irq_status[2] &= ~value; return 0;
        case 0x2c: s->irq_status[1] &= ~value; return 0;
        case 0x0c: case 0x14: case 0x20:
            return fail(s, "read-only DPU interrupt status");
        }
        R(s->queued.top, off) = R(s->active.top, off) = value;
    } else if (b == CTL) {
        bool dsc_ctl_reg = s->dsc_enabled && (off == 0xe8 || off == 0x104);
        if (dsc_ctl_reg) {
            if (value & ~0xfu) {
                return fail(s, "invalid SM8250 DSC bitmask (only DSC_0..DSC_3 exist)");
            }
        } else if ((off == 0x14 && value) ||
                   ((off == 0xe4 || off == 0xe8 || off == 0xec || off == 0xf8 ||
                     off == 0x100 || off == 0x104 || off == 0x108 ||
                     off == 0x114 || off == 0x128) && value)) {
            return fail(s, "DPU command mode, DSC, merge3D, WB or CDM is unsupported");
        }
        if ((off == 0xf4 || off == 0x110) && (value & ~6u)) {
            return fail(s, "only DSI video interfaces 1 and 2 are implemented");
        }
        if (off == 0x18) {
            uint32_t allowed = SUPPORTED_FLUSH | (s->dsc_enabled ? DPU_BIT(22) : 0u);
            if (value & ~allowed) {
                return fail(s, "unsupported DPU flush block");
            }
            queue_flush(s, i, value);
            return 0;
        }
        if (off == 0x1c) {
            if (value & ~1u) {
                return fail(s, "invalid CTL_START bits");
            }
            if (value) { s->start_mask |= DPU_BIT(i); }
            return 0;
        }
        if (off == 0x30) {
            if (value & ~1u) {
                return fail(s, "invalid CTL_SW_RESET bits");
            }
            if (value) {
                s->enabled_intfs &= ~R(s->active.ctl[i], 0xf4);
                memset(s->shadow.ctl[i], 0, sizeof(s->shadow.ctl[i]));
                memset(s->queued.ctl[i], 0, sizeof(s->queued.ctl[i]));
                memset(s->active.ctl[i], 0, sizeof(s->active.ctl[i]));
                s->flush[i] = 0;
                s->start_mask &= ~DPU_BIT(i);
                s->irq_status[1] &= ~DPU_BIT(ctl_irq[i]);
            }
            return 0;
        }
    } else if (b == SSPP) {
        if ((off == 0x170 && (value & ~3u)) ||
            ((off == 0x40 || off == 0x50 || off == 0xb4) && value)) {
            return fail(s, "unsupported SSPP time-multiplex, exclusion or decimation");
        }
        if (off == 0x138) {
            if (value == UINT32_C(0x80000000)) {
                return 0; /* W1C UBWC error clear bit */
            }
            return fail(s, "unimplemented SSPP status register");
        }
        if (off == 0x70) {
            return fail(s, "unimplemented SSPP status register");
        }
    } else if (b == INTF) {
        if (off == 0xac || off == 0xb0 || off == 0x1c4 || off == 0x26c) {
            return fail(s, "read-only INTF counter or status");
        }
        if (off == 0x1c0) { s->intf_irq_enable[i] = value; return 0; }
        if (off == 0x1c8) { s->intf_irq_status[i] &= ~value; return 0; }
        if ((off == 0x84 || off == 0x100) && value) {
            return fail(s, "DSI command trigger and test patterns are unsupported");
        }
        if (off == 0) {
            if ((value & ~1u) || (value && i != 1 && i != 2)) {
                return fail(s, "unsupported video timing engine");
            }
            s->enabled_intfs = (s->enabled_intfs & ~DPU_BIT(i)) | (value << i);
        }
    } else if (b == INTF_TEAR) {
        if (off == 0x00) { s->tear_irq_enable[i] = value; return 0; }
        if (off == 0x08) { s->tear_irq_status[i] &= ~value; return 0; }
        return fail(s, "read-only INTF tear interrupt status");
    } else if (b == PP || b == MERGE) {
        if (b == PP && s->dsc_enabled &&
            ((off == 0xa0 && value <= 1u) ||
             (off == 0xc8 && !(value & ~DPU_BIT(18))))) {
            R(bank(&s->shadow, b, i), off) = value;
            R(bank(&s->queued, b, i), off) = value;
            R(bank(&s->active, b, i), off) = value;
            return 0;
        }
        if (value) {
            return fail(s, "DSC, command tear-check, FBC and merge3D are unsupported");
        }
        /* Explicit disable controls, never a fabricated completion. */
        R(bank(&s->active, b, i), off) = R(bank(&s->queued, b, i), off) = 0;
    } else if (b == DSC_CTL) {
        if (value != 0xfu && value >= 6u) {
            return fail(s, "invalid DSC pingpong mux selection");
        }
    }
    R(bank(&s->shadow, b, i), off) = value;
    /* Interface enable is an immediate control, not a shadowed mode word. */
    if (b == INTF && !off) {
        for (j = 0; j < 4; j++) {
            s->active.intf[j][0] = s->queued.intf[j][0] =
                !!(s->enabled_intfs & DPU_BIT(j));
        }
    }
    return 0;
}

static uint32_t layer_off(unsigned lm)
{
    return lm == 5 ? 0x24 : lm * 4;
}

int qcom_dpu_linear_layout(QcomDpuLinear *s, QcomDpuLinearLayout *l)
{
    const QcomDpuLinearBank *b = &s->queued;
    unsigned slot = 0, intf, c;

    memset(l, 0, sizeof(*l));
    if (!s->enabled_intfs || (s->enabled_intfs & ~6u)) {
        return fail(s, "no supported enabled DPU timing engine");
    }
    for (intf = 1; intf <= 2; intf++) {
        const uint32_t *r = b->intf[intf];
        uint32_t ht, vt, h0, h1, v0, v1, w, h, lm, lm_w, lm_h, ctrl = 6;
        uint32_t cfg2_mask = DPU_BIT(4) |
            (s->dsc_enabled ? (DPU_BIT(0) | DPU_BIT(12)) : 0u);
        uint32_t dsc_active = 0;
        bool intf_dsc = false;
        unsigned dsc_id = QCOM_DPU_DSC_COUNT;
        uint16_t slice_w = 0, slice_h = 0, bpp_x16 = 0, chunk_size = 0;
        if (!(s->enabled_intfs & DPU_BIT(intf))) {
            continue;
        }
        ht = R(r, 8) >> 16;
        if (!ht || !R(r, 0xc) || R(r, 0xc) % ht) {
            return fail(s, "invalid integral INTF video period");
        }
        vt = R(r, 0xc) / ht;
        h0 = R(r, 0x3c) & 0xffff; h1 = R(r, 0x3c) >> 16;
        v0 = R(r, 0x1c); v1 = R(r, 0x24);
        if (R(r, 4) & ~DPU_BIT(31) || (R(r, 0x60) & ~cfg2_mask) ||
            R(r, 0x10) || R(r, 0x18) || R(r, 0x20) || R(r, 0x28) ||
            R(r, 0x2c) || R(r, 0x30) || R(r, 0x34) || R(r, 0x38) ||
            R(r, 0x40) || R(r, 0x4c) || R(r, 0x68) ||
            R(r, 0x84) || R(r, 0x100)) {
            return fail(s, "interlace, active-area resampling, widebus or DSC is unsupported");
        }
        if (h1 < h0 || h1 >= ht || v1 < v0 || v1 >= R(r, 0xc) ||
            v0 % ht || ((uint64_t)v1 + 1 - v0) % ht ||
            (R(r, 8) & 0xffff) > h0 || R(r, 0x14) > v0 ||
            R(r, 0x90) != 0x213f) {
            return fail(s, "inconsistent RGB888 video timing");
        }
        w = h1 - h0 + 1; h = (v1 + 1 - v0) / ht;
        if (R(r, 0x60) & DPU_BIT(4)) {
            bool wide = s->dsc_enabled && (R(r, 0x60) & DPU_BIT(0));
            uint32_t wide_hctl = ((h0 + (w >> 1) - 1) << 16) | h0;
            if (R(r, 0x64) != R(r, 0x3c) && !(wide && (w >= 2) && R(r, 0x64) == wide_hctl)) {
                return fail(s, "inconsistent RGB888 video timing");
            }
        }
        lm = R(r, 0x25c);
        if (lm >= 6 || !h || h > QCOM_DPU_LINEAR_MAX_DIM) {
            return fail(s, "INTF pingpong/mixer selection or dimensions disagree");
        }
        lm_w = R(b->lm[lm], 4) & 0xffff;
        lm_h = R(b->lm[lm], 4) >> 16;
        for (c = 0; c < 6; c++) {
            if (R(b->ctl[c], 0xf4) & DPU_BIT(intf)) {
                if (ctrl != 6 || R(b->ctl[c], 0x14) ||
                    (!s->dsc_enabled && R(b->ctl[c], 0xe8)) ||
                    R(b->ctl[c], 0xe4) || R(b->ctl[c], 0xec) || R(b->ctl[c], 0xf8)) {
                    return fail(s, "ambiguous or unsupported CTL routing");
                }
                ctrl = c;
            }
        }
        if (ctrl == 6) {
            return fail(s, "INTF has no flushed CTL route");
        }
        dsc_active = s->dsc_enabled ? R(b->ctl[ctrl], 0xe8) : 0u;
        if (dsc_active) {
            unsigned d, matches = 0;
            uint32_t cmode, enc, pic, sl, chk, pic_w, pic_h, bpp, bytes_line, pclk_c, pclk_w;
            bool wide = (R(r, 0x60) & DPU_BIT(0)) != 0;
            for (d = 0; d < QCOM_DPU_DSC_COUNT; d++) {
                if ((dsc_active & DPU_BIT(d)) && b->dsc_ctl[d] == lm) {
                    dsc_id = d;
                    matches++;
                }
            }
            if (matches != 1 || R(b->pp[lm], 0xa0) != 1u || lm_h != h ||
                !lm_w || lm_w > QCOM_DPU_LINEAR_MAX_DIM) {
                return fail(s, "invalid DPU DSC pingpong/mixer binding");
            }
            cmode = R(b->dsc[dsc_id], 0x000);
            enc = R(b->dsc[dsc_id], 0x004);
            pic = R(b->dsc[dsc_id], 0x008);
            sl = R(b->dsc[dsc_id], 0x00c);
            chk = R(b->dsc[dsc_id], 0x010) >> 16;
            pic_w = pic >> 16;
            pic_h = pic & 0xffff;
            slice_w = (uint16_t)(sl >> 16);
            slice_h = (uint16_t)(sl & 0xffff);
            bpp_x16 = (uint16_t)((enc >> 8) & 0x3ffu);
            bpp = bpp_x16 >> 4;
            if (!(cmode & DPU_BIT(2)) || !(enc & DPU_BIT(1)) ||
                pic_h != h || !slice_h || (pic_h % slice_h) != 0 ||
                !slice_w || (lm_w % slice_w) != 0 ||
                (pic_w != lm_w && pic_w != lm_w * 2) ||
                bpp_x16 < 0x60u || (bpp_x16 & 0xfu) != 0 ||
                chk != (slice_w * bpp + 7u) / 8u) {
                return fail(s, "inconsistent DPU DSC 1.1 slice or picture parameters");
            }
            bytes_line = (lm_w / slice_w) * chk;
            pclk_c = (bytes_line + 2u) / 3u;
            pclk_w = (pclk_c + 1u) / 2u;
            if (w != lm_w && w != pclk_c && !(wide && w == pclk_w)) {
                return fail(s, "INTF compressed timing width disagrees with DSC parameters");
            }
            chunk_size = (uint16_t)chk;
            intf_dsc = true;
        } else {
            if (w > QCOM_DPU_LINEAR_MAX_DIM || lm_w != w || lm_h != h) {
                return fail(s, "INTF pingpong/mixer selection or dimensions disagree");
            }
        }
        if (slot && (ht != l->htotal || vt != l->vtotal || h != l->height ||
                     lm == l->mixers[0] || !(R(b->lm[lm], 0) & DPU_BIT(31)) ||
                     intf_dsc != l->dsc_active)) {
            return fail(s, "dual video mixers require matched timing and right-mixer selection");
        }
        if (slot && intf_dsc) {
            if (dsc_id == l->dsc_blocks[0] ||
                slice_w != l->dsc_slice_width || slice_h != l->dsc_slice_height ||
                bpp_x16 != l->dsc_bpp_x16 || chunk_size != l->dsc_chunk_size ||
                !(R(b->dsc[l->dsc_blocks[0]], 0x000) & DPU_BIT(0)) ||
                !(R(b->dsc[dsc_id], 0x000) & DPU_BIT(0))) {
                return fail(s, "dual DSC split-panel configuration mismatch");
            }
        }
        if (!slot && (R(b->lm[lm], 0) & DPU_BIT(31))) {
            return fail(s, "first video mixer cannot be the right half");
        }
        l->half_width[slot] = lm_w; l->mixers[slot] = lm;
        l->controllers[slot] = ctrl; l->width += lm_w; l->height = h;
        l->htotal = ht; l->vtotal = vt; l->frame_pixels = R(r, 0xc);
        l->interfaces |= DPU_BIT(intf);
        if (intf_dsc) {
            l->dsc_active = true;
            l->dsc_blocks[slot] = (uint8_t)dsc_id;
            l->dsc_slice_width = slice_w;
            l->dsc_slice_height = slice_h;
            l->dsc_bpp_x16 = bpp_x16;
            l->dsc_chunk_size = chunk_size;
        }
        slot++;
    }
    if (l->width > QCOM_DPU_LINEAR_MAX_DIM) {
        return fail(s, "composed video width exceeds bounded aperture");
    }
    if (slot == 2 && !(R(b->top, 0x2f4) & 1)) {
        return fail(s, "dual video timing requires programmed split-display enable");
    }
    return 0;
}

void qcom_dpu_linear_latch(QcomDpuLinear *s)
{
    unsigned c;
    s->active = s->queued;
    for (c = 0; c < 6; c++) {
        s->flush[c] = 0;
        if (s->start_mask & DPU_BIT(c)) {
            s->irq_status[1] |= DPU_BIT(ctl_irq[c]);
        }
    }
    s->start_mask = 0;
}

static int active_read(void *opaque, uint32_t address, uint32_t *value)
{
    QcomDpuLinear *s = opaque;
    unsigned i = 0;
    uint32_t off = 0;
    enum Block b = locate(address, &i, &off);
    if (b != SSPP || !defined(b, off)) {
        return -1;
    }
    *value = R(s->active.sspp[i], off);
    return 0;
}

static unsigned stage(const uint32_t *ctl, unsigned lm, unsigned p, unsigned rect)
{
    static const unsigned shifts[] = { 0, 3, 6, 26, 18, 21 };
    static const unsigned exts[] = { 0, 2, 4, 6, 16, 18 };
    uint32_t v;
    if (rect) {
        v = p < 4 ? R(ctl, 0xa0 + lm * 4) >> (p * 4) :
            R(ctl, 0x70 + lm * 4) >> (8 + (p - 4) * 4);
        return v & 15;
    }
    if (p >= 6) {
        return (R(ctl, 0x70 + lm * 4) >> ((p - 6) * 4)) & 15;
    }
    v = (R(ctl, layer_off(lm)) >> shifts[p]) & 7;
    return v | (((R(ctl, 0x40 + lm * 4) >> exts[p]) & 1) << 3);
}

static unsigned alpha(unsigned selector, unsigned fc, unsigned bc,
                      unsigned fp, unsigned bp)
{
    switch (selector) {
    case 0: return fc;
    case 1: return bc;
    case 2: return fp;
    default: return bp;
    }
}

static int composite(QcomDpuLinear *s, const uint32_t *lm, unsigned st,
                     uint8_t *dst, const uint8_t *src)
{
    unsigned j, fa, ba;
    uint32_t op, ca;
    if (!st) {
        memcpy(dst, src, 4);
        return 0;
    }
    op = R(lm, 0x20 + (st - 1) * 0x18);
    ca = R(lm, 0x24 + (st - 1) * 0x18);
    if ((op & ~0x707u) || (ca & ~0x00ff00ffu)) {
        return fail(s, "modulated alpha, color key or unsupported LM blend bits");
    }
    fa = alpha(op & 3, ca >> 16, ca & 255, src[3], dst[3]);
    ba = alpha((op >> 8) & 3, ca >> 16, ca & 255, src[3], dst[3]);
    if (op & DPU_BIT(2)) { fa = 255 - fa; }
    if (op & DPU_BIT(10)) { ba = 255 - ba; }
    for (j = 0; j < 3; j++) {
        unsigned v = (src[j] * fa + dst[j] * ba + 127) / 255;
        dst[j] = v > 255 ? 255 : v;
    }
    if (R(lm, 0) & DPU_BIT(st)) {
        dst[3] = src[3];
    }
    return 0;
}

int qcom_dpu_linear_render(QcomDpuLinear *s, const QcomDpuSsppOps *dma,
                           void *opaque, const QcomDpuLinearLayout *l,
                           uint8_t *rgba, size_t length,
                           QcomDpuSsppResult *r)
{
    const QcomDpuSsppOps decode_ops = { .reg_read32 = active_read };
    QcomDpuSsppPlane planes[16];
    bool decoded[16] = { false };
    uint8_t line[QCOM_DPU_LINEAR_MAX_DIM * 4];
    unsigned half, p, rect, st, y, x, origin = 0;

    if (!r) {
        return fail(s, "missing DPU result storage");
    }
    memset(r, 0, sizeof(*r));
    if (!l || !dma || !dma->dma_read || !rgba || !l->width || !l->height ||
        l->width > QCOM_DPU_LINEAR_MAX_DIM || l->height > QCOM_DPU_LINEAR_MAX_DIM ||
        (l->interfaces != 2 && l->interfaces != 4 && l->interfaces != 6) ||
        l->mixers[0] >= 6 || l->controllers[0] >= 6 ||
        !l->half_width[0] || l->half_width[0] > l->width ||
        (l->interfaces == 6 ?
            (l->mixers[1] >= 6 || l->controllers[1] >= 6 ||
             !l->half_width[1] || l->half_width[1] != l->width - l->half_width[0]) :
            l->half_width[0] != l->width) ||
        length < (size_t)l->width * l->height * 4) {
        return fail(s, "invalid DPU video output buffer");
    }
    for (half = 0; half < (l->interfaces == 6 ? 2u : 1u); half++) {
        unsigned li = l->mixers[half], ci = l->controllers[half];
        const uint32_t *lm = s->active.lm[li], *ctl = s->active.ctl[ci];
        uint8_t border[4];
        /* Reject RGB/cursor/unknown stage fields instead of silently dropping
         * their contribution to the frame. Two spatial source-split members
         * may share a stage, but overlapping members remain unsupported. */
        if ((R(ctl, layer_off(li)) & ~(UINT32_C(0x1ff) | (7u << 26) |
                (7u << 18) | (7u << 21) | DPU_BIT(24))) ||
            (R(ctl, 0x40 + li * 4) & ~UINT32_C(0x00050055)) ||
            (R(ctl, 0x70 + li * 4) & ~UINT32_C(0x00ffffff)) ||
            (R(ctl, 0xa0 + li * 4) & ~UINT32_C(0xffff)) ||
            (R(lm, 0) & ~UINT32_C(0x80000fff))) {
            return fail(s, "unsupported LM source or operation bits");
        }
        border[0] = (R(lm, 0x10) & 0xfff) >> 4;
        border[1] = (R(lm, 8) & 0xfff) >> 4;
        border[2] = ((R(lm, 8) >> 16) & 0xfff) >> 4;
        border[3] = ((R(lm, 0x10) >> 16) & 0xfff) >> 4;
        if (!(R(ctl, layer_off(li)) & DPU_BIT(24))) {
            return fail(s, "LM requires defined border output for uncovered pixels");
        }
        for (y = 0; y < l->height; y++) {
            for (x = 0; x < l->half_width[half]; x++) {
                memcpy(rgba + ((size_t)y * l->width + origin + x) * 4, border, 4);
            }
        }
        for (st = 0; st < 12; st++) {
            int previous[2] = { -1, -1 };
            unsigned count = 0;
            for (p = 0; p < 8; p++) {
                for (rect = 0; rect < 2; rect++) {
                    unsigned n = p * 2 + rect;
                    QcomDpuSsppResult result;
                    QcomDpuSsppPlane *pl = &planes[n];
                    unsigned v = stage(ctl, li, p, rect);
                    if (v > 12) {
                        return fail(s, "invalid LM stage number");
                    }
                    if (v != st + 1) {
                        continue;
                    }
                    if (s->vbif_halt_ctrl0 & DPU_BIT(pipe_xin[p])) {
                        return fail(s, "VBIF XIN halted for active SSPP");
                    }
                    if (!decoded[n]) {
                        if (qcom_dpu_sspp_decode_rect(&decode_ops, s,
                                pipe_bases[p], rect, pl, &result)) {
                            *r = result;
                            return fail(s, result.error);
                        }
                        decoded[n] = true;
                    }
                    if (pl->width > QCOM_DPU_LINEAR_MAX_DIM ||
                        (uint32_t)pl->output_x + pl->width > l->width ||
                        (uint32_t)pl->output_y + pl->height > l->height || count == 2) {
                        return fail(s, "source split exceeds video bounds or stage capacity");
                    }
                    if (count) {
                        QcomDpuSsppPlane *prev = &planes[previous[0]];
                        if (pl->output_x < (uint32_t)prev->output_x + prev->width &&
                            prev->output_x < (uint32_t)pl->output_x + pl->width &&
                            pl->output_y < (uint32_t)prev->output_y + prev->height &&
                            prev->output_y < (uint32_t)pl->output_y + pl->height) {
                            return fail(s, "overlapping source-split members are unsupported");
                        }
                    }
                    previous[count++] = n;
                    for (y = 0; y < pl->height; y++) {
                        unsigned x0 = pl->output_x > origin ? pl->output_x : origin;
                        unsigned x1 = pl->output_x + pl->width;
                        if (x1 > origin + l->half_width[half]) {
                            x1 = origin + l->half_width[half];
                        }
                        if (x0 >= x1) { continue; }
                        if (qcom_dpu_sspp_read_line(dma, opaque, pl, y,
                                line, sizeof(line), &result)) {
                            r->dma_bytes_read += result.dma_bytes_read;
                            r->fault_address = result.fault_address;
                            snprintf(r->error, sizeof(r->error), "%s", result.error);
                            return fail(s, result.error);
                        }
                        r->dma_bytes_read += result.dma_bytes_read;
                        r->pixels_read += result.pixels_read;
                        for (x = x0; x < x1; x++) {
                            uint8_t *dst = rgba +
                                ((size_t)(y + pl->output_y) * l->width + x) * 4;
                            if (composite(s, lm, st, dst,
                                          line + (x - pl->output_x) * 4)) {
                                return -1;
                            }
                        }
                    }
                }
            }
        }
        origin += l->half_width[half];
    }
    return 0;
}

void qcom_dpu_linear_boundary(QcomDpuLinear *s, uint8_t interfaces, bool fetch_ok)
{
    unsigned i;
    for (i = 1; i <= 2; i++) {
        if (!(interfaces & DPU_BIT(i))) { continue; }
        if (R(s->active.intf[i], 0xa8) & 1) { s->frames[i]++; }
        s->irq_status[0] |= DPU_BIT(25 + i * 2);
        if (!fetch_ok) { s->irq_status[0] |= DPU_BIT(24 + i * 2); }
    }
}

int qcom_dpu_vbif_read(QcomDpuLinear *s, uint32_t offset, uint32_t *value)
{
    if (offset & 3) {
        return fail(s, "unaligned VBIF register");
    }
    if (offset == 0x0008 || offset == 0x000c) {
        *value = s->vbif_clk_force[(offset - 0x0008) / 4];
        return 0;
    }
    if (offset >= 0x00b0 && offset <= 0x00b8) {
        *value = s->vbif_in_rd_lim[(offset - 0x00b0) / 4];
        return 0;
    }
    if (offset >= 0x00c0 && offset <= 0x00c8) {
        *value = s->vbif_in_wr_lim[(offset - 0x00c0) / 4];
        return 0;
    }
    if (offset == 0x0160 || offset == 0x0164) {
        *value = s->vbif_amemtype[(offset - 0x0160) / 4];
        return 0;
    }
    if (offset == 0x0190 || offset == 0x0194 || offset == 0x019c) {
        *value = 0;
        return 0;
    }
    if (offset == 0x0200 || offset == 0x0204) {
        *value = s->vbif_halt_ctrl0;
        return 0;
    }
    if (offset >= 0x0550 && offset < 0x0590) {
        *value = s->vbif_qos_rp_remap[(offset - 0x0550) / 4];
        return 0;
    }
    if (offset >= 0x0590 && offset < 0x05d0) {
        *value = s->vbif_qos_lvl_remap[(offset - 0x0590) / 4];
        return 0;
    }
    return fail(s, "undefined VBIF register");
}

int qcom_dpu_vbif_write(QcomDpuLinear *s, uint32_t offset, uint32_t value)
{
    if (offset & 3) {
        return fail(s, "unaligned VBIF register");
    }
    if (offset == 0x0008 || offset == 0x000c) {
        s->vbif_clk_force[(offset - 0x0008) / 4] = value;
        return 0;
    }
    if (offset >= 0x00b0 && offset <= 0x00b8) {
        s->vbif_in_rd_lim[(offset - 0x00b0) / 4] = value;
        return 0;
    }
    if (offset >= 0x00c0 && offset <= 0x00c8) {
        s->vbif_in_wr_lim[(offset - 0x00c0) / 4] = value;
        return 0;
    }
    if (offset == 0x0160 || offset == 0x0164) {
        s->vbif_amemtype[(offset - 0x0160) / 4] = value;
        return 0;
    }
    if (offset == 0x019c) {
        return 0;
    }
    if (offset == 0x0200) {
        s->vbif_halt_ctrl0 = value;
        return 0;
    }
    if (offset >= 0x0550 && offset < 0x0590) {
        s->vbif_qos_rp_remap[(offset - 0x0550) / 4] = value;
        return 0;
    }
    if (offset >= 0x0590 && offset < 0x05d0) {
        s->vbif_qos_lvl_remap[(offset - 0x0590) / 4] = value;
        return 0;
    }
    return fail(s, "undefined or read-only VBIF register");
}
