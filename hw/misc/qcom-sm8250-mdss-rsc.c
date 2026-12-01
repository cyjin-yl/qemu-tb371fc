/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * SM8250 display RSC: bounded CLK-state mode-2 handshake.
 *
 * tem423/android_kernel_lenovo_tb371fc, commit
 * 9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1:
 * techpack/display/msm/sde_rsc_hw{,_v3}.c and kona-sde.dtsi.
 * The driver supplies the force-busy -> force-idle and manual-wake sequence.
 * Digital request/feedback transitions and the optional awake handoff are
 * declared virtual-platform policy; no physical reset/latency is claimed.
 */
#include "qemu/osdep.h"
#include "hw/misc/qcom-sm8250-mdss-rsc.h"
#include "hw/misc/qcom-mdss-gdsc.h"
#include "hw/misc/qcom-sm8250-dispcc.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-clock.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/resettable.h"
#include "migration/vmstate.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "qemu/bitops.h"
#include "qemu/error-report.h"
#include "qemu/log.h"
#include "qemu/module.h"

#define RSC_IDENTITY 0x52534332 /* RSC2, reference identity, not hardware ID */
#define RSC_CLOCKS 2
#define RSC_REGS 9
#define RSC_COLLAPSED BIT(12)
#define RSC_CTRL_ENABLE BIT(0)
#define RSC_CTRL_MODE2 BIT(3)
#define RSC_FORCE_BUSY (BIT(0) | BIT(1))
#define RSC_FORCE_IDLE (BIT(0) | BIT(9))
#define RSC_SOLVER_ENABLE (BIT(0) | BIT(8))

enum RscPhase {
    RSC_UNKNOWN, RSC_AWAKE, RSC_ENTRY_ARMED, RSC_BUSY_ASSERTED,
    RSC_COLLAPSING, RSC_ASLEEP, RSC_WAKING,
};
enum RscRegister {
    R_MODES, R_CTRL, R_OVERRIDE, R_POWER, R_OVERRIDE2,
    R_F0_LO, R_F0_HI, R_F1_LO, R_F1_HI,
};

typedef struct RscRegisterDesc {
    uint8_t resource;
    uint32_t offset;
} RscRegisterDesc;

static const RscRegisterDesc rsc_registers[RSC_REGS] = {
    { 0, 0xc20 }, { 1, 0x000 }, { 1, 0x004 }, { 1, 0x024 },
    { 1, 0x040 }, { 1, 0x2020 }, { 1, 0x2024 },
    { 1, 0x3020 }, { 1, 0x3024 },
};
static const char *const rsc_clock_names[RSC_CLOCKS] = { "iface", "gdsc" };

typedef struct RscWindow {
    QcomSm8250MdssRscState *state;
    unsigned index;
} RscWindow;

struct QcomSm8250MdssRscState {
    SysBusDevice parent_obj;
    MemoryRegion container[2];
    MemoryRegion mmio[RSC_REGS];
    RscWindow window[RSC_REGS];
    Clock *input[RSC_CLOCKS];
    DeviceState *mdss_provider;
    DeviceState *dispcc_provider;
    qemu_irq request_known;
    qemu_irq request;
    bool enabled_reference;
    bool boot_handoff_awake;
    bool ready;

    uint32_t enabled_profile;
    uint32_t handoff_profile;
    uint32_t reference_identity;
    uint32_t mapped_bytes;
    uint64_t physical_base[2];
    uint32_t reg[RSC_REGS];
    uint32_t phase;
    uint8_t wake_written;
    uint8_t power_known;
    uint8_t power_on;
    uint8_t reset_asserted;
    uint8_t handoff_lost;
};

static bool rsc_request_known(QcomSm8250MdssRscState *s)
{
    return s->enabled_reference && s->phase != RSC_UNKNOWN;
}

static bool rsc_request(QcomSm8250MdssRscState *s)
{
    return rsc_request_known(s) && s->phase != RSC_COLLAPSING &&
           s->phase != RSC_ASLEEP;
}

static bool rsc_clocks_running(QcomSm8250MdssRscState *s)
{
    return clock_get(s->input[0]) && clock_get(s->input[1]);
}

/* Feedback never re-publishes a request: the two directed edges cannot loop. */
static void rsc_feedback(QcomSm8250MdssRscState *s)
{
    if (!s->ready) {
        return;
    }
    if (s->phase == RSC_WAKING || s->phase == RSC_AWAKE) {
        s->phase = s->power_known && s->power_on ? RSC_AWAKE : RSC_WAKING;
    } else if (s->phase == RSC_COLLAPSING || s->phase == RSC_ASLEEP) {
        s->phase = s->power_known && !s->power_on ?
                   RSC_ASLEEP : RSC_COLLAPSING;
    }
}

static void rsc_power_known(void *opaque, int index, int level)
{
    QcomSm8250MdssRscState *s = opaque;

    s->power_known = !!level;
    rsc_feedback(s);
}

static void rsc_power_on(void *opaque, int index, int level)
{
    QcomSm8250MdssRscState *s = opaque;

    s->power_on = !!level;
    rsc_feedback(s);
}

static void rsc_publish(QcomSm8250MdssRscState *s)
{
    if (!s->ready || !s->enabled_reference) {
        return;
    }
    if (rsc_request_known(s)) {
        qemu_set_irq(s->request, rsc_request(s));
        qemu_set_irq(s->request_known, 1);
    } else {
        qemu_set_irq(s->request_known, 0);
        qemu_set_irq(s->request, 0);
    }
}

/*
 * RSCC_BCR is a block reset, not another firmware handoff. The bounded model
 * cannot reconstruct reset sequencer state from later manual-wake writes.
 * Keep that loss sticky until a whole-machine reference initialization.
 */
static void rsc_block_reset(void *opaque, int index, int level)
{
    QcomSm8250MdssRscState *s = opaque;

    s->reset_asserted = !!level;
    if (!s->enabled_reference || !level) {
        return;
    }
    memset(s->reg, 0, sizeof(s->reg));
    s->wake_written = 0;
    s->handoff_lost = 1;
    s->phase = RSC_UNKNOWN;
    rsc_publish(s);
}

static MemTxResult rsc_reject(RscWindow *w, hwaddr address, unsigned size,
                              bool write, uint64_t value, const char *reason)
{
    const RscRegisterDesc *r = &rsc_registers[w->index];

    qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_SM8250_MDSS_RSC
                  ": rejected %s resource=%u offset=0x%" HWADDR_PRIx
                  " size=%u value=0x%" PRIx64 " reason=%s\n",
                  write ? "write" : "read", r->resource,
                  r->offset + address, size, value, reason);
    return MEMTX_ERROR;
}

static const char *rsc_access_error(QcomSm8250MdssRscState *s,
                                    hwaddr address, unsigned size)
{
    if (!s->enabled_reference) {
        return "reference-disabled";
    }
    if (address || size != 4) {
        return "access-shape";
    }
    if (s->reset_asserted) {
        return "reset-asserted";
    }
    if (!s->ready || !rsc_clocks_running(s)) {
        return "clock-off";
    }
    return NULL;
}

static MemTxResult rsc_read(void *opaque, hwaddr address, uint64_t *value,
                            unsigned size, MemTxAttrs attrs)
{
    RscWindow *w = opaque;
    QcomSm8250MdssRscState *s = w->state;
    const char *reason = rsc_access_error(s, address, size);

    *value = 0;
    if (!reason && w->index == R_POWER && !s->power_known) {
        reason = "power-feedback-unknown";
    }
    if (reason) {
        return rsc_reject(w, address, size, false, 0, reason);
    }
    *value = w->index == R_POWER ?
             (s->power_on ? 0 : RSC_COLLAPSED) : s->reg[w->index];
    return MEMTX_OK;
}

static const char *rsc_control(QcomSm8250MdssRscState *s, uint32_t value)
{
    uint32_t old = s->reg[R_CTRL];

    if (value & ~(RSC_CTRL_ENABLE | RSC_CTRL_MODE2)) {
        return "unsupported-bits";
    }
    if (value == old) {
        return NULL;
    }
    if (s->handoff_lost) {
        return "reset-state-unknown";
    }
    if (value == (RSC_CTRL_ENABLE | RSC_CTRL_MODE2)) {
        if (s->phase != RSC_AWAKE || !s->power_known || !s->power_on ||
            s->reg[R_MODES] != 7 || s->reg[R_F0_LO] != UINT32_MAX ||
            s->reg[R_F0_HI] != UINT32_MAX) {
            return "mode2-entry-order";
        }
        s->phase = RSC_ENTRY_ARMED;
        s->wake_written = 0;
    } else if (value == RSC_CTRL_ENABLE &&
               ((old & RSC_CTRL_MODE2) || s->phase == RSC_UNKNOWN)) {
        if (s->wake_written != 3 ||
            (s->reg[R_OVERRIDE] & RSC_SOLVER_ENABLE)) {
            return "manual-wake-order";
        }
        s->phase = RSC_WAKING;
    } else {
        return "unsupported-control-transition";
    }
    s->reg[R_CTRL] = value;
    rsc_publish(s);
    rsc_feedback(s);
    return NULL;
}

static const char *rsc_override(QcomSm8250MdssRscState *s, uint32_t value)
{
    if (value == RSC_FORCE_BUSY) {
        if (s->phase != RSC_ENTRY_ARMED && s->phase != RSC_BUSY_ASSERTED) {
            return "force-busy-order";
        }
        s->phase = RSC_BUSY_ASSERTED;
    } else if (value == RSC_FORCE_IDLE) {
        if (s->phase != RSC_BUSY_ASSERTED || s->reg[R_OVERRIDE2] ||
            !s->power_known || !s->power_on) {
            return "force-idle-order";
        }
        s->phase = RSC_COLLAPSING;
    } else if (value == 0) {
        /* The driver's failed-entry recovery may cancel a busy handshake. */
        if (s->phase == RSC_BUSY_ASSERTED) {
            s->phase = RSC_ENTRY_ARMED;
        }
    } else if (value == BIT(8) || value == RSC_SOLVER_ENABLE) {
        if (s->phase == RSC_ENTRY_ARMED || s->phase == RSC_BUSY_ASSERTED ||
            (s->phase == RSC_COLLAPSING && value)) {
            return "solver-override-order";
        }
    } else {
        return "unsupported-override";
    }
    s->reg[R_OVERRIDE] = value;
    rsc_publish(s);
    rsc_feedback(s);
    return NULL;
}

static MemTxResult rsc_write(void *opaque, hwaddr address, uint64_t value,
                             unsigned size, MemTxAttrs attrs)
{
    RscWindow *w = opaque;
    QcomSm8250MdssRscState *s = w->state;
    const char *reason = rsc_access_error(s, address, size);
    bool handled = false;

    if (reason) {
        return rsc_reject(w, address, size, true, value, reason);
    }
    switch (w->index) {
    case R_MODES:
        if (value != 0 && value != 3 && value != 7) {
            reason = "unsupported-modes";
        } else if (value != 7 && (s->phase == RSC_ENTRY_ARMED ||
                   s->phase == RSC_BUSY_ASSERTED ||
                   s->phase == RSC_COLLAPSING || s->phase == RSC_ASLEEP)) {
            reason = "mode2-entry-order";
        }
        break;
    case R_CTRL:
        reason = rsc_control(s, value);
        handled = true;
        break;
    case R_OVERRIDE:
        reason = rsc_override(s, value);
        handled = true;
        break;
    case R_POWER:
        reason = "read-only";
        break;
    case R_OVERRIDE2:
        if (value) {
            reason = "vsync-solver-not-modeled";
        }
        break;
    case R_F0_LO:
    case R_F0_HI:
        if (s->phase == RSC_ENTRY_ARMED || s->phase == RSC_BUSY_ASSERTED ||
            s->phase == RSC_COLLAPSING || s->phase == RSC_ASLEEP) {
            reason = "entry-timer-busy";
        }
        break;
    case R_F1_LO:
    case R_F1_HI:
        if (value) {
            reason = "timed-wake-not-modeled";
        } else {
            s->wake_written |= 1U << (w->index - R_F1_LO);
        }
        break;
    default:
        g_assert_not_reached();
    }
    if (reason) {
        return rsc_reject(w, address, size, true, value, reason);
    }
    if (!handled) {
        s->reg[w->index] = value;
    }
    return MEMTX_OK;
}

static const MemoryRegionOps rsc_ops = {
    .read_with_attrs = rsc_read,
    .write_with_attrs = rsc_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
    .impl = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
};

static void rsc_reset_enter(Object *obj, ResetType type)
{
    QcomSm8250MdssRscState *s = QCOM_SM8250_MDSS_RSC(obj);

    s->ready = false;
    memset(s->reg, 0, sizeof(s->reg));
    s->wake_written = 0;
    s->reset_asserted = 0;
    s->handoff_lost = 0;
    s->phase = RSC_UNKNOWN;
    if (s->enabled_reference && s->boot_handoff_awake) {
        /* Explicit handoff: retain a wake request even while clocks are off. */
        s->phase = RSC_WAKING;
        s->reg[R_MODES] = 3;
        s->reg[R_CTRL] = RSC_CTRL_ENABLE;
        s->reg[R_OVERRIDE] = BIT(8);
        s->reg[R_F0_LO] = UINT32_MAX;
        s->reg[R_F0_HI] = UINT32_MAX;
    }
    /* Clock and GDSC input levels are supplier-owned. */
}

static void rsc_reset_hold(Object *obj, ResetType type)
{
    QcomSm8250MdssRscState *s = QCOM_SM8250_MDSS_RSC(obj);

    s->ready = true;
    rsc_publish(s);
    rsc_feedback(s);
}

static bool rsc_needed(void *opaque)
{
    return QCOM_SM8250_MDSS_RSC(opaque)->enabled_reference;
}

static int rsc_pre_load(void *opaque)
{
    QcomSm8250MdssRscState *s = opaque;

    /* The GDSC has already restored its wire inputs; never overwrite them. */
    s->ready = false;
    return 0;
}

static int rsc_bad_state(const char *what)
{
    error_report(TYPE_QCOM_SM8250_MDSS_RSC ": invalid migrated %s", what);
    return -EINVAL;
}

static bool rsc_provider_matches(QcomSm8250MdssRscState *s)
{
    Object *p = OBJECT(s->mdss_provider);
    bool known, on, request_known, request;

    if (!p) {
        return false;
    }
    known = object_property_get_bool(p, "domain0.state-known", &error_abort);
    on = object_property_get_bool(p, "domain0.powered", &error_abort);
    request_known = object_property_get_bool(p, "domain0.hw-request-known",
                                              &error_abort);
    request = object_property_get_bool(p, "domain0.hw-request", &error_abort);
    return s->power_known == known && s->power_on == (known && on) &&
           request_known == rsc_request_known(s) && request == rsc_request(s);
}

static bool rsc_state_valid(QcomSm8250MdssRscState *s)
{
    uint32_t ov = s->reg[R_OVERRIDE];
    unsigned i;

    if (s->reset_asserted > 1 || s->handoff_lost > 1 ||
        (s->reset_asserted && !s->handoff_lost) ||
        (s->handoff_lost && s->phase != RSC_UNKNOWN)) {
        return false;
    }
    if (s->reset_asserted) {
        if (s->wake_written) {
            return false;
        }
        for (i = 0; i < RSC_REGS; i++) {
            if (s->reg[i]) {
                return false;
            }
        }
    }
    if (s->phase > RSC_WAKING || s->wake_written > 3 ||
        s->power_known > 1 || s->power_on > 1 ||
        s->reg[R_POWER] || s->reg[R_OVERRIDE2] ||
        s->reg[R_F1_LO] || s->reg[R_F1_HI] ||
        (s->reg[R_MODES] != 0 && s->reg[R_MODES] != 3 &&
         s->reg[R_MODES] != 7)) {
        return false;
    }
    switch (s->phase) {
    case RSC_UNKNOWN:
        return (!s->boot_handoff_awake || s->handoff_lost) &&
               !s->reg[R_CTRL] &&
               (ov == 0 || ov == BIT(8) || ov == RSC_SOLVER_ENABLE);
    case RSC_AWAKE:
    case RSC_WAKING:
        return s->reg[R_CTRL] == RSC_CTRL_ENABLE &&
               (ov == 0 || ov == BIT(8) || ov == RSC_SOLVER_ENABLE) &&
               ((s->phase == RSC_AWAKE) ==
                (s->power_known && s->power_on));
    case RSC_ENTRY_ARMED:
    case RSC_BUSY_ASSERTED:
    case RSC_COLLAPSING:
    case RSC_ASLEEP:
        if (s->reg[R_CTRL] != (RSC_CTRL_ENABLE | RSC_CTRL_MODE2) ||
            s->reg[R_MODES] != 7 || s->reg[R_F0_LO] != UINT32_MAX ||
            s->reg[R_F0_HI] != UINT32_MAX) {
            return false;
        }
        if (s->phase == RSC_ENTRY_ARMED) {
            return ov == 0 || ov == BIT(8) || ov == RSC_SOLVER_ENABLE;
        }
        if (s->phase == RSC_BUSY_ASSERTED) {
            return ov == RSC_FORCE_BUSY;
        }
        return (ov == RSC_FORCE_IDLE || ov == 0 || ov == BIT(8) ||
                ov == RSC_SOLVER_ENABLE) &&
               ((s->phase == RSC_ASLEEP) ==
                (s->power_known && !s->power_on));
    default:
        return false;
    }
}

static int rsc_post_load(void *opaque, int version_id)
{
    QcomSm8250MdssRscState *s = opaque;
    unsigned i;

    if (!s->dispcc_provider ||
        s->reset_asserted != !!(object_property_get_uint(
            OBJECT(s->dispcc_provider), "reg.4000", &error_abort) & 1)) {
        return rsc_bad_state("DISPCC RSCC reset input");
    }
    if (s->physical_base[0] != MDSS_RSC_DRV_BASE ||
        s->physical_base[1] != MDSS_RSC_WRAPPER_BASE ||
        !rsc_state_valid(s) || !rsc_provider_matches(s)) {
        return rsc_bad_state("state or MDSS request/feedback");
    }
    for (i = 0; i < RSC_CLOCKS; i++) {
        Clock *c = s->input[i];

        if (!clock_has_source(c) || c->multiplier != 1 || c->divider != 1 ||
            clock_get(c) != clock_get(c->source)) {
            return rsc_bad_state("DISPCC input");
        }
    }
    s->ready = true;
    /* Validate first; this only replays the already-equal provider inputs. */
    rsc_publish(s);
    return 0;
}

static const VMStateDescription vmstate_rsc = {
    .name = TYPE_QCOM_SM8250_MDSS_RSC,
    .version_id = 2,
    .minimum_version_id = 2,
    .needed = rsc_needed,
    .pre_load = rsc_pre_load,
    .post_load = rsc_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(enabled_profile, QcomSm8250MdssRscState),
        VMSTATE_UINT32_EQUAL(handoff_profile, QcomSm8250MdssRscState),
        VMSTATE_UINT32_EQUAL(reference_identity, QcomSm8250MdssRscState),
        VMSTATE_UINT32_EQUAL(mapped_bytes, QcomSm8250MdssRscState),
        VMSTATE_UINT64_ARRAY(physical_base, QcomSm8250MdssRscState, 2),
        VMSTATE_UINT32_ARRAY(reg, QcomSm8250MdssRscState, RSC_REGS),
        VMSTATE_UINT32(phase, QcomSm8250MdssRscState),
        VMSTATE_UINT8(wake_written, QcomSm8250MdssRscState),
        VMSTATE_UINT8(power_known, QcomSm8250MdssRscState),
        VMSTATE_UINT8(power_on, QcomSm8250MdssRscState),
        VMSTATE_UINT8(reset_asserted, QcomSm8250MdssRscState),
        VMSTATE_UINT8(handoff_lost, QcomSm8250MdssRscState),
        VMSTATE_ARRAY_CLOCK(input, QcomSm8250MdssRscState, RSC_CLOCKS),
        VMSTATE_END_OF_LIST()
    },
};

static void rsc_bool_get(Object *obj, Visitor *v, const char *name,
                         void *opaque, Error **errp)
{
    QcomSm8250MdssRscState *s = QCOM_SM8250_MDSS_RSC(obj);
    bool value;

    switch (GPOINTER_TO_UINT(opaque)) {
    case 0: value = s->power_known; break;
    case 1: value = s->power_on; break;
    case 2: value = rsc_request_known(s); break;
    case 3: value = rsc_request(s); break;
    case 4: value = s->ready && s->enabled_reference &&
                    !s->reset_asserted && rsc_clocks_running(s); break;
    case 5: value = s->reset_asserted; break;
    case 6: value = s->handoff_lost; break;
    default: g_assert_not_reached();
    }
    visit_type_bool(v, name, &value, errp);
}

static void rsc_clock_get(Object *obj, Visitor *v, const char *name,
                          void *opaque, Error **errp)
{
    QcomSm8250MdssRscState *s = QCOM_SM8250_MDSS_RSC(obj);
    uint64_t value = clock_get(s->input[GPOINTER_TO_UINT(opaque)]);

    visit_type_uint64(v, name, &value, errp);
}

static void rsc_realize(DeviceState *dev, Error **errp)
{
    QcomSm8250MdssRscState *s = QCOM_SM8250_MDSS_RSC(dev);

    if (s->boot_handoff_awake && !s->enabled_reference) {
        error_setg(errp, TYPE_QCOM_SM8250_MDSS_RSC
                   ": boot-handoff-awake requires enabled-reference");
        return;
    }
    if (s->enabled_reference) {
        if (!s->mdss_provider || !s->dispcc_provider ||
            !clock_has_source(s->input[0]) ||
            !clock_has_source(s->input[1])) {
            error_setg(errp, TYPE_QCOM_SM8250_MDSS_RSC
                       " requires MDSS GDSC and DISPCC clock/reset inputs");
            return;
        }
        if (!qcom_mdss_gdsc_bind_rsc_reference(s->mdss_provider, errp)) {
            return;
        }
    }
    s->enabled_profile = s->enabled_reference;
    s->handoff_profile = s->boot_handoff_awake;
    rsc_reset_enter(OBJECT(s), RESET_TYPE_COLD);
    rsc_reset_hold(OBJECT(s), RESET_TYPE_COLD);
}

static void rsc_init(Object *obj)
{
    QcomSm8250MdssRscState *s = QCOM_SM8250_MDSS_RSC(obj);
    DeviceState *dev = DEVICE(obj);
    static const char *const bools[] = {
        "power-known", "power-on", "request-known", "request-on",
        "register-accessible", "reset-asserted", "handoff-lost",
    };
    unsigned i;

    s->reference_identity = RSC_IDENTITY;
    s->mapped_bytes = RSC_REGS * 4;
    s->physical_base[0] = MDSS_RSC_DRV_BASE;
    s->physical_base[1] = MDSS_RSC_WRAPPER_BASE;
    object_property_add_uint32_ptr(obj, "enabled-profile", &s->enabled_profile,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint32_ptr(obj, "handoff-profile", &s->handoff_profile,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint32_ptr(obj, "reference-identity",
                                   &s->reference_identity, OBJ_PROP_FLAG_READ);
    object_property_add_uint32_ptr(obj, "mapped-bytes", &s->mapped_bytes,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint32_ptr(obj, "phase", &s->phase, OBJ_PROP_FLAG_READ);
    for (i = 0; i < ARRAY_SIZE(bools); i++) {
        object_property_add(obj, bools[i], "bool", rsc_bool_get, NULL, NULL,
                            GUINT_TO_POINTER(i));
    }
    for (i = 0; i < 2; i++) {
        g_autofree char *name = g_strdup_printf(TYPE_QCOM_SM8250_MDSS_RSC
                                               ".resource%u", i);

        memory_region_init(&s->container[i], obj, name,
            i ? MDSS_RSC_WRAPPER_BYTES : MDSS_RSC_DRV_BYTES);
        sysbus_init_mmio(SYS_BUS_DEVICE(s), &s->container[i]);
    }
    for (i = 0; i < RSC_REGS; i++) {
        const RscRegisterDesc *r = &rsc_registers[i];
        g_autofree char *name = g_strdup_printf("reg.%u.%04x",
                                               r->resource, r->offset);

        s->window[i].state = s;
        s->window[i].index = i;
        memory_region_init_io(&s->mmio[i], obj, &rsc_ops, &s->window[i],
                              name, 4);
        memory_region_add_subregion(&s->container[r->resource], r->offset,
                                    &s->mmio[i]);
        if (i != R_POWER) {
            object_property_add_uint32_ptr(obj, name, &s->reg[i],
                                           OBJ_PROP_FLAG_READ);
        }
    }
    for (i = 0; i < RSC_CLOCKS; i++) {
        g_autofree char *name = g_strdup_printf("input.%s.period",
                                               rsc_clock_names[i]);

        s->input[i] = qdev_init_clock_in(dev, rsc_clock_names[i], NULL, NULL, 0);
        object_property_add(obj, name, "uint64", rsc_clock_get, NULL, NULL,
                            GUINT_TO_POINTER(i));
    }
    qdev_init_gpio_in_named(dev, rsc_block_reset, "reset", 1);
    qdev_init_gpio_in_named(dev, rsc_power_known, "power-known", 1);
    qdev_init_gpio_in_named(dev, rsc_power_on, "power-on", 1);
    qdev_init_gpio_out_named(dev, &s->request_known, "hw-request-known", 1);
    qdev_init_gpio_out_named(dev, &s->request, "hw-request", 1);
}

static const Property rsc_properties[] = {
    DEFINE_PROP_BOOL("enabled-reference", QcomSm8250MdssRscState,
                     enabled_reference, false),
    DEFINE_PROP_BOOL("boot-handoff-awake", QcomSm8250MdssRscState,
                     boot_handoff_awake, false),
    DEFINE_PROP_LINK("mdss-provider", QcomSm8250MdssRscState, mdss_provider,
                     TYPE_QCOM_MDSS_GDSC, DeviceState *),
    DEFINE_PROP_LINK("dispcc-provider", QcomSm8250MdssRscState, dispcc_provider,
                     TYPE_QCOM_SM8250_DISPCC, DeviceState *),
};

static void rsc_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);
    ResettableClass *rc = RESETTABLE_CLASS(klass);

    dc->desc = "SM8250 MDSS RSC explicit CLK mode-2 handshake";
    dc->realize = rsc_realize;
    dc->vmsd = &vmstate_rsc;
    device_class_set_props(dc, rsc_properties);
    rc->phases.enter = rsc_reset_enter;
    rc->phases.hold = rsc_reset_hold;
}

static const TypeInfo rsc_info = {
    .name = TYPE_QCOM_SM8250_MDSS_RSC,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(QcomSm8250MdssRscState),
    .instance_init = rsc_init,
    .class_init = rsc_class_init,
};

static void rsc_register_types(void)
{
    type_register_static(&rsc_info);
}
type_init(rsc_register_types)
