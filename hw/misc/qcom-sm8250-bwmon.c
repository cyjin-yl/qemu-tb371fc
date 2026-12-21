/*
 * Qualcomm SM8250 BWMON v4/v5 finite raw-counter reference.
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * Linux v6.12.114 drivers/soc/qcom/icc-bwmon.c defines the supported offsets,
 * fields and software sequence. BR01 is an explicit reference policy for
 * otherwise unspecified counting, clearing and timing boundaries; it is not
 * a silicon revision, a bandwidth measurement or a Linux probe qualification.
 * The separate control-plane mode accepts the same register protocol without
 * a traffic source. Its windows remain unaccounted; reference input is refused.
 * See tb371fc/docs/bwmon-reference.md.
 */
#include "qemu/osdep.h"
#include "hw/misc/qcom-sm8250-bwmon.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-properties.h"
#include "migration/vmstate.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "qemu/error-report.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "system/qtest.h"

#define BR01 UINT32_C(0x42523031)
#define REFERENCE_TIMER_HZ 19200000U
#define MAX_COUNT 4095U
#define SUPPORTED_ZONES 0xaU
#define LINUX_ACTIONS UINT32_C(0x95250901)

const QcomSm8250BwmonRegion
qcom_sm8250_bwmon_regions[QCOM_SM8250_BWMON_COUNT] = {
    { 0x090b6400, 0x600, 581, 4, "cpu" },
    { 0x09091000, 0x1000, 81, 5, "llcc" },
};

enum BwmonRegister {
    R_GLOBAL_CLEAR,
    R_GLOBAL_ENABLE,
    R_STATUS,
    R_IRQ_CLEAR,
    R_IRQ_ENABLE,
    R_ENABLE,
    R_CLEAR,
    R_WINDOW,
    R_HIGH,
    R_MEDIUM,
    R_LOW,
    R_ACTIONS,
    R_COUNT_THRESHOLD,
    R_MAX0,
    R_MAX1,
    R_MAX2,
    R_MAX3,
    R_COUNT,
};

enum ReferenceFault {
    FAULT_NONE,
    FAULT_THRESHOLD_EQUAL,
    FAULT_UNUSED_ZONE,
    FAULT_ZONE_COUNT,
    FAULT_TIME,
};

struct QcomSm8250BwmonState {
    SysBusDevice parent_obj;
    MemoryRegion mmio;
    qemu_irq irq;
    QEMUTimer *timer;
    bool enabled_reference;
    bool control_plane;
    uint32_t instance_id;

    /* Destination configuration identity precedes every mutable wire field. */
    uint32_t profile_marker, reference_identity, layout;
    uint64_t physical_base;
    uint32_t aperture_size, timer_hz;

    bool ready;
    uint32_t enable, irq_enable, irq_pending;
    uint32_t global_enable, global_pending;
    uint32_t counter_clear_hold, irq_clear_hold;
    uint32_t sample_window, high, medium, low, actions, count_threshold;
    uint32_t zone_max[4], zone_count[4];
    uint32_t window_count;
    uint32_t reference_fault;
    bool timer_pending;
    int64_t deadline_ns, last_sample_ns;
    uint64_t input_events, sample_windows, unaccounted_windows;
};

static int register_at(const QcomSm8250BwmonState *s, hwaddr offset)
{
    static const uint16_t v4[R_COUNT] = {
        0x008, 0x00c, 0x100, 0x108, 0x10c, 0x2a0, 0x2a4, 0x2a8,
        0x2ac, 0x2b0, 0x2b4, 0x2b8, 0x2bc, 0x2e0, 0x2e4, 0x2e8, 0x2ec,
    };
    static const uint16_t v5[R_COUNT] = {
        UINT16_MAX, UINT16_MAX, 0x000, 0x008, 0x00c, 0x010, 0x014, 0x020,
        0x024, 0x028, 0x02c, 0x030, 0x034, 0x044, 0x048, 0x04c, 0x050,
    };
    const uint16_t *map = s->layout == 4 ? v4 : v5;
    unsigned i;

    for (i = 0; i < R_COUNT; i++) {
        if (map[i] != UINT16_MAX && map[i] == offset) {
            return i;
        }
    }
    return -1;
}

static unsigned irq_shift(const QcomSm8250BwmonState *s)
{
    return s->layout == 4 ? 4 : 0;
}

static uint32_t window_mask(const QcomSm8250BwmonState *s)
{
    return s->layout == 4 ? 0xffffff : 0xfffff;
}

static bool configured(const QcomSm8250BwmonState *s)
{
    unsigned zone1 = (s->count_threshold >> 8) & 0xff;
    unsigned zone3 = s->count_threshold >> 24;

    /*
     * The driver initially programs HIGH == MEDIUM == 50, LOW == 0.
     * Equal programmed thresholds are valid. Only an equal sample is outside
     * BR01's non-boundary input domain.
     */
    return s->sample_window && s->low <= s->medium &&
           s->medium <= s->high && s->actions == LINUX_ACTIONS &&
           (s->count_threshold & 0x00ff00ff) == 0x00ff00ff &&
           zone1 && zone1 < 0xff && zone3 && zone3 < 0xff;
}

static bool bwmon_enabled(const QcomSm8250BwmonState *s)
{
    return s->enabled_reference || s->control_plane;
}

static bool irq_level(const QcomSm8250BwmonState *s)
{
    return s->ready && bwmon_enabled(s) &&
           (s->layout == 4 ? s->global_enable && s->global_pending :
                            (s->irq_pending & s->irq_enable) != 0);
}

static void update_irq(QcomSm8250BwmonState *s)
{
    /*
     * BR01's v4 latch is independent of its output gate. Clearing it while a
     * masked-in local source remains high re-latches it. Clearing the local
     * source alone cannot acknowledge the separate global latch.
     */
    if (s->ready && s->layout == 4 && (s->irq_pending & s->irq_enable)) {
        s->global_pending = 1;
    }
    qemu_set_irq(s->irq, irq_level(s));
}

static void stop_window(QcomSm8250BwmonState *s)
{
    timer_del(s->timer);
    s->timer_pending = false;
    s->deadline_ns = 0;
    s->window_count = 0;
}

static bool next_deadline(const QcomSm8250BwmonState *s, int64_t now,
                          int64_t *deadline)
{
    uint64_t ns = ((uint64_t)s->sample_window * NANOSECONDS_PER_SECOND +
                   REFERENCE_TIMER_HZ - 1) / REFERENCE_TIMER_HZ;

    if (now < 0 || !ns || ns > INT64_MAX - now) {
        return false;
    }
    *deadline = now + ns;
    return true;
}

static void reference_fault(QcomSm8250BwmonState *s, unsigned fault)
{
    s->reference_fault = fault;
    s->enable = 0;
    stop_window(s);
    qemu_log_mask(LOG_GUEST_ERROR,
                  TYPE_QCOM_SM8250_BWMON
                  ": %s BR01 unsupported sample, reference-fault=%u\n",
                  qcom_sm8250_bwmon_regions[s->instance_id].name, fault);
}

static void sample_window(void *opaque)
{
    QcomSm8250BwmonState *s = opaque;
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    uint32_t count = s->window_count;
    unsigned zone, i, action, limit;
    int64_t deadline;

    if (!s->ready || !s->timer_pending) {
        return;
    }
    s->timer_pending = false;
    s->deadline_ns = 0;
    s->window_count = 0;
    if (!count) {
        /* No input is unknown, not an observed zero-bandwidth window. */
        if (s->unaccounted_windows == UINT64_MAX) {
            reference_fault(s, FAULT_TIME);
            return;
        }
        s->unaccounted_windows++;
    } else {
        if (count == s->low || count == s->medium || count == s->high) {
            reference_fault(s, FAULT_THRESHOLD_EQUAL);
            return;
        }
        zone = count < s->low ? 0 : count < s->medium ? 1 :
               count < s->high ? 2 : 3;
        if (zone != 1 && zone != 3) {
            reference_fault(s, FAULT_UNUSED_ZONE);
            return;
        }
        if (s->zone_count[zone] == 0xff) {
            reference_fault(s, FAULT_ZONE_COUNT);
            return;
        }
        if (s->sample_windows == UINT64_MAX) {
            reference_fault(s, FAULT_TIME);
            return;
        }
        action = (s->actions >> (zone * 8)) & 0xff;
        for (i = 0; i < 4; i++) {
            switch ((action >> (i * 2)) & 3) {
            case 1:
                s->zone_count[i] = 0;
                break;
            case 2:
                s->zone_count[i]++;
                break;
            default:
                break;
            }
        }
        /* MAX is retained across windows until an explicit counter clear. */
        s->zone_max[zone] = MAX(s->zone_max[zone], count);
        s->sample_windows++;
        s->last_sample_ns = now;
        limit = (s->count_threshold >> (zone * 8)) & 0xff;
        if (s->zone_count[zone] >= limit) {
            s->irq_pending |= 1U << zone;
        }
        update_irq(s);
    }
    /*
     * A delayed callback commits one supplied window. Do not backfill old
     * windows with fabricated traffic; the next window starts at actual now.
     */
    if (!next_deadline(s, now, &deadline)) {
        reference_fault(s, FAULT_TIME);
        return;
    }
    s->timer_pending = true;
    s->deadline_ns = deadline;
    timer_mod_ns(s->timer, deadline);
}

static MemTxResult reject_access(QcomSm8250BwmonState *s, hwaddr offset,
                                  uint64_t value, unsigned size, bool write,
                                  const char *reason)
{
    qemu_log_mask(LOG_GUEST_ERROR,
                  TYPE_QCOM_SM8250_BWMON
                  ": %s %s %s+0x%" HWADDR_PRIx " size=%u value=0x%" PRIx64 "\n",
                  reason, write ? "write" : "read",
                  qcom_sm8250_bwmon_regions[s->instance_id].name,
                  offset, size, value);
    return MEMTX_ERROR;
}

static MemTxResult bwmon_read(void *opaque, hwaddr offset, uint64_t *value,
                               unsigned size, MemTxAttrs attrs)
{
    QcomSm8250BwmonState *s = opaque;
    int reg = register_at(s, offset);

    *value = 0;
    if (!s->ready || !bwmon_enabled(s)) {
        return reject_access(s, offset, 0, size, false, "reference disabled");
    }
    if (size != 4 || (offset & 3) || reg < 0) {
        return reject_access(s, offset, 0, size, false, "unsupported register");
    }
    if (reg >= R_MAX0) {
        *value = s->zone_max[reg - R_MAX0];
        return MEMTX_OK;
    }
    switch (reg) {
    case R_GLOBAL_ENABLE: *value = s->global_enable; break;
    case R_STATUS: *value = s->irq_pending << irq_shift(s); break;
    case R_IRQ_ENABLE: *value = s->irq_enable << irq_shift(s); break;
    case R_ENABLE: *value = s->enable; break;
    case R_WINDOW: *value = s->sample_window; break;
    case R_HIGH: *value = s->high; break;
    case R_MEDIUM: *value = s->medium; break;
    case R_LOW: *value = s->low; break;
    case R_ACTIONS: *value = s->actions; break;
    case R_COUNT_THRESHOLD: *value = s->count_threshold; break;
    default:
        return reject_access(s, offset, 0, size, false,
                             "write-only clear register");
    }
    return MEMTX_OK;
}

static MemTxResult bwmon_write(void *opaque, hwaddr offset, uint64_t value,
                                unsigned size, MemTxAttrs attrs)
{
    QcomSm8250BwmonState *s = opaque;
    uint32_t mask, logical;
    int64_t deadline;
    int reg = register_at(s, offset);

    if (!s->ready || !bwmon_enabled(s)) {
        return reject_access(s, offset, value, size, true, "reference disabled");
    }
    if (size != 4 || (offset & 3) || reg < 0 || value > UINT32_MAX) {
        return reject_access(s, offset, value, size, true, "unsupported register");
    }
    if (reg == R_STATUS || reg >= R_MAX0) {
        return reject_access(s, offset, value, size, true, "read-only register");
    }
    switch (reg) {
    case R_GLOBAL_CLEAR:
    case R_GLOBAL_ENABLE:
    case R_ENABLE:
        mask = 1;
        break;
    case R_IRQ_CLEAR:
    case R_IRQ_ENABLE:
        mask = SUPPORTED_ZONES << irq_shift(s);
        break;
    case R_CLEAR:
        mask = 3;
        break;
    case R_WINDOW:
        mask = window_mask(s);
        break;
    case R_HIGH:
    case R_MEDIUM:
    case R_LOW:
        mask = MAX_COUNT;
        break;
    default:
        mask = UINT32_MAX;
        break;
    }
    if (value & ~mask) {
        return reject_access(s, offset, value, size, true, "unsupported bits");
    }
    if ((reg == R_CLEAR || reg == R_IRQ_CLEAR ||
         (reg >= R_WINDOW && reg <= R_COUNT_THRESHOLD)) && s->enable) {
        return reject_access(s, offset, value, size, true,
                             "BR01 requires monitor disabled for reprogramming");
    }
    if (reg == R_CLEAR && value == 2) {
        return reject_access(s, offset, value, size, true,
                             "CLEAR_ALL requires CLEAR");
    }
    switch (reg) {
    case R_GLOBAL_CLEAR:
        if (value) {
            s->global_pending = 0;
        }
        break;
    case R_GLOBAL_ENABLE:
        s->global_enable = value;
        break;
    case R_IRQ_CLEAR:
        logical = value >> irq_shift(s);
        s->irq_pending &= ~logical;
        s->irq_clear_hold = s->layout == 5 ? logical : 0;
        break;
    case R_IRQ_ENABLE:
        s->irq_enable = value >> irq_shift(s);
        break;
    case R_ENABLE:
        if (!value) {
            s->enable = 0;
            /* Discard only an incomplete window; retain MAX/counts and IRQs. */
            stop_window(s);
            break;
        }
        if (s->enable) {
            break;
        }
        if (!configured(s) || s->counter_clear_hold || s->irq_clear_hold ||
            s->reference_fault ||
            !next_deadline(s, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL), &deadline)) {
            return reject_access(s, offset, value, size, true,
                                 "incomplete BR01 configuration or clear/fault");
        }
        s->enable = 1;
        s->timer_pending = true;
        s->deadline_ns = deadline;
        s->window_count = 0;
        timer_mod_ns(s->timer, deadline);
        break;
    case R_CLEAR:
        if (value) {
            /*
             * CLEAR and CLEAR|CLEAR_ALL have the same projection on this
             * finite counter set. Neither acknowledges a local/global IRQ.
             * Unimplemented counter banks are not inferred from CLEAR_ALL.
             */
            memset(s->zone_count, 0, sizeof(s->zone_count));
            memset(s->zone_max, 0, sizeof(s->zone_max));
            s->window_count = 0;
        }
        s->counter_clear_hold = s->layout == 5 ? value : 0;
        break;
    case R_WINDOW: s->sample_window = value; break;
    case R_HIGH: s->high = value; break;
    case R_MEDIUM: s->medium = value; break;
    case R_LOW: s->low = value; break;
    case R_ACTIONS: s->actions = value; break;
    case R_COUNT_THRESHOLD: s->count_threshold = value; break;
    default:
        g_assert_not_reached();
    }
    update_irq(s);
    return MEMTX_OK;
}

static const MemoryRegionOps bwmon_ops = {
    .read_with_attrs = bwmon_read,
    .write_with_attrs = bwmon_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    /* BR01 accepts only whole aligned DWORD accesses. Advertise the 4..8
     * byte range and unaligned delivery so the core passes an 8-byte or
     * unaligned access to bwmon_write/bwmon_read in one piece, where the
     * size/offset checks reject it; with a 4-byte max the core would split
     * an 8-byte access into two accepted 4-byte halves.
     */
    .valid = { .min_access_size = 4, .max_access_size = 8, .unaligned = true },
    .impl = { .min_access_size = 4, .max_access_size = 8, .unaligned = true },
};

static void bwmon_reset_enter(Object *obj, ResetType type)
{
    QcomSm8250BwmonState *s = QCOM_SM8250_BWMON(obj);

    stop_window(s);
    s->enable = s->irq_enable = s->irq_pending = 0;
    s->global_enable = s->global_pending = 0;
    s->counter_clear_hold = s->irq_clear_hold = 0;
    s->sample_window = s->high = s->medium = s->low = 0;
    s->actions = s->count_threshold = 0;
    memset(s->zone_max, 0, sizeof(s->zone_max));
    memset(s->zone_count, 0, sizeof(s->zone_count));
    s->reference_fault = FAULT_NONE;
    s->last_sample_ns = -1;
    s->input_events = s->sample_windows = s->unaccounted_windows = 0;
}

static void bwmon_reset_hold(Object *obj, ResetType type)
{
    QcomSm8250BwmonState *s = QCOM_SM8250_BWMON(obj);

    s->ready = true;
    update_irq(s);
}

static int bwmon_pre_load(void *opaque)
{
    QcomSm8250BwmonState *s = opaque;

    s->ready = false;
    timer_del(s->timer);
    return 0;
}

static int bwmon_post_load(void *opaque, int version_id)
{
    QcomSm8250BwmonState *s = opaque;
    unsigned i;

    if (s->enable > 1 || s->global_enable > 1 || s->global_pending > 1 ||
        (s->irq_enable & ~SUPPORTED_ZONES) ||
        (s->irq_pending & ~SUPPORTED_ZONES) ||
        (s->irq_clear_hold & ~SUPPORTED_ZONES) ||
        (s->counter_clear_hold != 0 && s->counter_clear_hold != 1 &&
         s->counter_clear_hold != 3) ||
        (s->sample_window & ~window_mask(s)) ||
        s->high > MAX_COUNT || s->medium > MAX_COUNT || s->low > MAX_COUNT ||
        s->window_count > MAX_COUNT || s->reference_fault > FAULT_TIME ||
        (s->layout == 4 && (s->counter_clear_hold || s->irq_clear_hold)) ||
        (s->layout == 5 && (s->global_enable || s->global_pending)) ||
        (s->irq_pending & s->irq_clear_hold) ||
        (s->timer_pending != (bool)s->enable) ||
        (s->timer_pending && (!configured(s) || s->reference_fault ||
                             s->counter_clear_hold || s->irq_clear_hold ||
                             s->deadline_ns <= 0)) ||
        (!s->timer_pending && (s->deadline_ns || s->window_count)) ||
        (s->sample_windows && s->last_sample_ns < 0) ||
        (!s->sample_windows && s->last_sample_ns != -1) ||
        s->sample_windows > s->input_events ||
        (s->layout == 4 && (s->irq_pending & s->irq_enable) &&
         !s->global_pending)) {
        error_report(TYPE_QCOM_SM8250_BWMON ": invalid migrated BR01 state");
        return -EINVAL;
    }
    for (i = 0; i < 4; i++) {
        if (s->zone_max[i] > MAX_COUNT || s->zone_count[i] > 0xff ||
            ((i == 0 || i == 2) && (s->zone_max[i] || s->zone_count[i]))) {
            error_report(TYPE_QCOM_SM8250_BWMON ": invalid migrated zone state");
            return -EINVAL;
        }
    }
    if (!bwmon_enabled(s) &&
        (s->enable || s->irq_enable || s->irq_pending || s->global_enable ||
         s->global_pending || s->counter_clear_hold || s->irq_clear_hold ||
         s->sample_window || s->high || s->medium || s->low || s->actions ||
         s->count_threshold || s->reference_fault || s->input_events ||
         s->sample_windows || s->unaccounted_windows ||
         s->zone_max[1] || s->zone_max[3] ||
         s->zone_count[1] || s->zone_count[3])) {
        error_report(TYPE_QCOM_SM8250_BWMON ": migrated disabled reference state");
        return -EINVAL;
    }
    if (s->control_plane &&
        (s->window_count || s->input_events || s->sample_windows ||
         s->irq_pending || s->global_pending ||
         (s->reference_fault && s->reference_fault != FAULT_TIME) ||
         s->zone_max[0] || s->zone_max[1] ||
         s->zone_max[2] || s->zone_max[3] ||
         s->zone_count[0] || s->zone_count[1] ||
         s->zone_count[2] || s->zone_count[3])) {
        error_report(TYPE_QCOM_SM8250_BWMON
                     ": migrated control-plane state contains reference samples");
        return -EINVAL;
    }
    /*
     * Do not consume input, commit a sample, clear a fault/IRQ or move the
     * saved deadline. Re-publish only the already validated state.
     */
    s->ready = true;
    qemu_set_irq(s->irq, irq_level(s));
    if (s->timer_pending) {
        timer_mod_ns(s->timer, s->deadline_ns);
    }
    return 0;
}

static const VMStateDescription vmstate_bwmon = {
    .name = TYPE_QCOM_SM8250_BWMON,
    .version_id = 1,
    .minimum_version_id = 1,
    .pre_load = bwmon_pre_load,
    .post_load = bwmon_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(profile_marker, QcomSm8250BwmonState),
        VMSTATE_UINT32_EQUAL(reference_identity, QcomSm8250BwmonState),
        VMSTATE_UINT32_EQUAL(instance_id, QcomSm8250BwmonState),
        VMSTATE_UINT32_EQUAL(layout, QcomSm8250BwmonState),
        VMSTATE_UINT64_EQUAL(physical_base, QcomSm8250BwmonState),
        VMSTATE_UINT32_EQUAL(aperture_size, QcomSm8250BwmonState),
        VMSTATE_UINT32_EQUAL(timer_hz, QcomSm8250BwmonState),
        VMSTATE_UINT32(enable, QcomSm8250BwmonState),
        VMSTATE_UINT32(irq_enable, QcomSm8250BwmonState),
        VMSTATE_UINT32(irq_pending, QcomSm8250BwmonState),
        VMSTATE_UINT32(global_enable, QcomSm8250BwmonState),
        VMSTATE_UINT32(global_pending, QcomSm8250BwmonState),
        VMSTATE_UINT32(counter_clear_hold, QcomSm8250BwmonState),
        VMSTATE_UINT32(irq_clear_hold, QcomSm8250BwmonState),
        VMSTATE_UINT32(sample_window, QcomSm8250BwmonState),
        VMSTATE_UINT32(high, QcomSm8250BwmonState),
        VMSTATE_UINT32(medium, QcomSm8250BwmonState),
        VMSTATE_UINT32(low, QcomSm8250BwmonState),
        VMSTATE_UINT32(actions, QcomSm8250BwmonState),
        VMSTATE_UINT32(count_threshold, QcomSm8250BwmonState),
        VMSTATE_UINT32_ARRAY(zone_max, QcomSm8250BwmonState, 4),
        VMSTATE_UINT32_ARRAY(zone_count, QcomSm8250BwmonState, 4),
        VMSTATE_UINT32(window_count, QcomSm8250BwmonState),
        VMSTATE_UINT32(reference_fault, QcomSm8250BwmonState),
        VMSTATE_BOOL(timer_pending, QcomSm8250BwmonState),
        VMSTATE_INT64(deadline_ns, QcomSm8250BwmonState),
        VMSTATE_INT64(last_sample_ns, QcomSm8250BwmonState),
        VMSTATE_UINT64(input_events, QcomSm8250BwmonState),
        VMSTATE_UINT64(sample_windows, QcomSm8250BwmonState),
        VMSTATE_UINT64(unaccounted_windows, QcomSm8250BwmonState),
        VMSTATE_END_OF_LIST()
    },
};

enum Observation {
    O_BASE, O_SIZE, O_LAYOUT, O_IDENTITY, O_TIMER_HZ, O_SPI,
    O_IRQ, O_GLOBAL_PENDING, O_COUNTER_CLEAR, O_IRQ_CLEAR, O_WINDOW_COUNT,
    O_FAULT, O_PENDING, O_DEADLINE, O_LAST_SAMPLE, O_INPUTS, O_SAMPLES,
    O_UNACCOUNTED, O_ZONE_COUNT = 32,
};

static void observation_get(Object *obj, Visitor *v, const char *name,
                            void *opaque, Error **errp)
{
    QcomSm8250BwmonState *s = QCOM_SM8250_BWMON(obj);
    unsigned key = GPOINTER_TO_UINT(opaque);
    uint64_t value;
    int64_t signed_value;

    if (key >= O_ZONE_COUNT) {
        value = s->zone_count[key - O_ZONE_COUNT];
    } else {
        switch (key) {
        case O_BASE: value = s->physical_base; break;
        case O_SIZE: value = s->aperture_size; break;
        case O_LAYOUT: value = s->layout; break;
        case O_IDENTITY: value = s->reference_identity; break;
        case O_TIMER_HZ: value = s->timer_hz; break;
        case O_SPI: value = qcom_sm8250_bwmon_regions[s->instance_id].spi; break;
        case O_IRQ: value = irq_level(s); break;
        case O_GLOBAL_PENDING: value = s->global_pending; break;
        case O_COUNTER_CLEAR: value = s->counter_clear_hold; break;
        case O_IRQ_CLEAR: value = s->irq_clear_hold; break;
        case O_WINDOW_COUNT: value = s->window_count; break;
        case O_FAULT: value = s->reference_fault; break;
        case O_PENDING: value = s->timer_pending; break;
        case O_DEADLINE:
            signed_value = s->deadline_ns;
            goto signed_result;
        case O_LAST_SAMPLE:
            signed_value = s->last_sample_ns;
            goto signed_result;
        case O_INPUTS: value = s->input_events; break;
        case O_SAMPLES: value = s->sample_windows; break;
        case O_UNACCOUNTED: value = s->unaccounted_windows; break;
        default:
            g_assert_not_reached();
        }
    }
    visit_type_uint64(v, name, &value, errp);
    return;
signed_result:
    visit_type_int64(v, name, &signed_value, errp);
}

static void add_reference_count(Object *obj, Visitor *v, const char *name,
                                void *opaque, Error **errp)
{
    QcomSm8250BwmonState *s = QCOM_SM8250_BWMON(obj);
    uint32_t count;
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);

    if (!visit_type_uint32(v, name, &count, errp)) {
        return;
    }
    if (!qtest_enabled() || !s->ready || !s->enabled_reference ||
        !s->timer_pending || s->reference_fault || now >= s->deadline_ns) {
        error_setg(errp, TYPE_QCOM_SM8250_BWMON
                   ": reference-add-count requires an active QTest BR01 window");
        return;
    }
    if (!count || count > MAX_COUNT || count > MAX_COUNT - s->window_count ||
        s->input_events == UINT64_MAX) {
        error_setg(errp, TYPE_QCOM_SM8250_BWMON
                   ": reference-add-count must keep the raw sum in 1..4095");
        return;
    }
    s->window_count += count;
    s->input_events++;
}

static void bwmon_realize(DeviceState *dev, Error **errp)
{
    QcomSm8250BwmonState *s = QCOM_SM8250_BWMON(dev);
    const QcomSm8250BwmonRegion *region;

    if (s->instance_id >= QCOM_SM8250_BWMON_COUNT) {
        error_setg(errp, TYPE_QCOM_SM8250_BWMON ": instance-id must be 0 or 1");
        return;
    }
    if (s->enabled_reference && s->control_plane) {
        error_setg(errp, TYPE_QCOM_SM8250_BWMON
                   ": BR01 reference and control-plane modes are mutually exclusive");
        return;
    }
    if (s->enabled_reference && !qtest_enabled()) {
        error_setg(errp, TYPE_QCOM_SM8250_BWMON
                   ": BR01 requires QTest; real CPU/LLCC traffic is unaccounted");
        return;
    }
    region = &qcom_sm8250_bwmon_regions[s->instance_id];
    /* Preserve BR01's existing 0/off and 1/reference migration identities. */
    s->profile_marker = s->control_plane ? 2 : s->enabled_reference;
    s->reference_identity = BR01;
    s->layout = region->layout;
    s->physical_base = region->base;
    s->aperture_size = region->size;
    s->timer_hz = REFERENCE_TIMER_HZ;
    memory_region_init_io(&s->mmio, OBJECT(s), &bwmon_ops, s,
                          TYPE_QCOM_SM8250_BWMON, region->size);
    sysbus_init_mmio(SYS_BUS_DEVICE(s), &s->mmio);
    s->ready = true;
    bwmon_reset_enter(OBJECT(s), RESET_TYPE_COLD);
}

static void bwmon_unrealize(DeviceState *dev)
{
    QcomSm8250BwmonState *s = QCOM_SM8250_BWMON(dev);

    s->ready = false;
    timer_del(s->timer);
    qemu_set_irq(s->irq, 0);
}

static void bwmon_init(Object *obj)
{
    QcomSm8250BwmonState *s = QCOM_SM8250_BWMON(obj);
    static const char *const names[] = {
        "physical-base", "aperture-size", "layout", "reference-identity",
        "nominal-timer-hz", "spi", "irq-level", "global-pending",
        "counter-clear-held", "irq-clear-held", "window-raw-count",
        "reference-fault", "window-pending", "deadline-ns", "last-sample-ns",
        "input-events", "sample-windows", "unaccounted-windows",
    };
    unsigned i;

    s->timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, sample_window, s);
    s->last_sample_ns = -1;
    sysbus_init_irq(SYS_BUS_DEVICE(s), &s->irq);
    for (i = 0; i < ARRAY_SIZE(names); i++) {
        object_property_add(obj, names[i],
                            i == O_DEADLINE || i == O_LAST_SAMPLE ?
                            "int64" : "uint64",
                            observation_get, NULL, NULL, GUINT_TO_POINTER(i));
    }
    for (i = 0; i < 4; i++) {
        g_autofree char *name = g_strdup_printf("zone%u-count", i);

        object_property_add(obj, name, "uint64", observation_get, NULL, NULL,
                            GUINT_TO_POINTER(O_ZONE_COUNT + i));
    }
    object_property_add(obj, "reference-add-count", "uint32", NULL,
                        add_reference_count, NULL, NULL);
}

static void bwmon_finalize(Object *obj)
{
    QcomSm8250BwmonState *s = QCOM_SM8250_BWMON(obj);

    timer_free(s->timer);
}

static const Property bwmon_properties[] = {
    DEFINE_PROP_BOOL("enabled-reference", QcomSm8250BwmonState,
                     enabled_reference, false),
    DEFINE_PROP_BOOL("control-plane", QcomSm8250BwmonState,
                     control_plane, false),
    DEFINE_PROP_UINT32("instance-id", QcomSm8250BwmonState, instance_id, 0),
};

static void bwmon_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);
    ResettableClass *rc = RESETTABLE_CLASS(klass);

    dc->desc = "SM8250 BWMON v4/v5 control plane and QTest-only BR01 reference";
    dc->realize = bwmon_realize;
    dc->unrealize = bwmon_unrealize;
    dc->vmsd = &vmstate_bwmon;
    dc->user_creatable = false;
    device_class_set_props(dc, bwmon_properties);
    rc->phases.enter = bwmon_reset_enter;
    rc->phases.hold = bwmon_reset_hold;
}

static const TypeInfo bwmon_type = {
    .name = TYPE_QCOM_SM8250_BWMON,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(QcomSm8250BwmonState),
    .instance_init = bwmon_init,
    .instance_finalize = bwmon_finalize,
    .class_init = bwmon_class_init,
};

static void bwmon_register_types(void)
{
    type_register_static(&bwmon_type);
}
type_init(bwmon_register_types)
