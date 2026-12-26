/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * SM8250 DP host finite control reference, with an explicitly absent peer.
 * No AUX transaction, link training, HPD event, PHY-ready or video is invented.
 */
#include "qemu/osdep.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "hw/core/clock.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-clock.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/resettable.h"
#include "hw/core/sysbus.h"
#include "hw/display/qcom-sm8250-dp-host.h"
#include "migration/blocker.h"
#include "migration/vmstate.h"

OBJECT_DECLARE_SIMPLE_TYPE(QcomDpHostState, QCOM_SM8250_DP_HOST)

#define DP_PHY_CTRL_SW_RESET_PLL BIT(0)
#define DP_PHY_CTRL_SW_RESET     BIT(2)

typedef struct DpHostWindow {
    QcomDpHostState *state;
    unsigned index;
} DpHostWindow;

struct QcomDpHostState {
    SysBusDevice parent_obj;
    MemoryRegion mmio[2];
    DpHostWindow window[2];
    QcomDpHostCore core;
    Clock *input[2];
    DeviceState *power_provider, *irq_parent;
    qemu_irq irq, phy_reset;
    Error *migration_blocker;
    uint64_t rejected_accesses;
    uint32_t profile, identity, phy_ctrl, aux_trans_ctrl;
    bool enabled_reference, hw_version_reference, aux_timeout_reference;
    bool ready, power_known, power_on;
};

static const char *const clocks[] = { "iface", "aux" };

static bool dp_powered(const QcomDpHostState *s)
{
    return s->ready && s->enabled_reference && s->power_known && s->power_on;
}

static bool dp_irq_level(const QcomDpHostState *s)
{
    return dp_powered(s) && qcom_dp_host_core_irq(&s->core);
}

static void dp_publish(QcomDpHostState *s)
{
    qemu_set_irq(s->irq, dp_irq_level(s));
}

static const char *dp_access_error(QcomDpHostState *s, hwaddr address,
                                   unsigned size)
{
    if (!s->enabled_reference) {
        return "reference-disabled";
    }
    if (size != 4 || (address & 3)) {
        return "access-shape";
    }
    if (!s->ready || !s->power_known) {
        return "power-unknown";
    }
    if (!s->power_on) {
        return "power-off";
    }
    if (!clock_get(s->input[0])) {
        return "iface-clock-off";
    }
    if (!clock_get(s->input[1])) {
        return "aux-clock-off";
    }
    return NULL;
}

static MemTxResult dp_reject(QcomDpHostState *s, uint32_t offset,
                             unsigned size, bool write, uint64_t value,
                             const char *reason)
{
    /* reason can point into core.error: copy only independent diagnostics. */
    if (reason != s->core.error) {
        snprintf(s->core.error, sizeof(s->core.error), "%s", reason);
    }
    s->rejected_accesses++;
    qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_SM8250_DP_HOST
                  ": rejected %s offset=0x%x size=%u value=0x%" PRIx64
                  " reason=%s\n", write ? "write" : "read",
                  offset, size, value, s->core.error);
    return MEMTX_ERROR;
}

static MemTxResult dp_read(void *opaque, hwaddr address, uint64_t *value,
                           unsigned size, MemTxAttrs attrs)
{
    DpHostWindow *w = opaque;
    QcomDpHostState *s = w->state;
    uint32_t offset = w->index * QCOM_DP_HOST_WINDOW_SIZE + address;
    const char *why = dp_access_error(s, address, size);
    uint32_t result;

    *value = 0;
    if (why) {
        return dp_reject(s, offset, size, false, 0, why);
    }
    if (s->hw_version_reference && offset == 0) {
        s->core.accepted_reads++;
        *value = QCOM_DP_HOST_HW_VERSION_SM8250;
        return MEMTX_OK;
    }
    if (s->hw_version_reference && offset == 0x14) {
        s->core.accepted_reads++;
        *value = s->phy_ctrl;
        return MEMTX_OK;
    }
    if (s->aux_timeout_reference) {
        if (offset == 0x234 || offset == 0x24c || offset == 0x2bc) {
            s->core.accepted_reads++;
            *value = 0;
            return MEMTX_OK;
        }
        if (offset == 0x238) {
            s->core.accepted_reads++;
            *value = s->aux_trans_ctrl;
            return MEMTX_OK;
        }
    }
    if (qcom_dp_host_core_read(&s->core, offset, &result)) {
        return dp_reject(s, offset, size, false, 0, s->core.error);
    }
    *value = result;
    return MEMTX_OK;
}

static MemTxResult dp_write(void *opaque, hwaddr address, uint64_t value,
                            unsigned size, MemTxAttrs attrs)
{
    DpHostWindow *w = opaque;
    QcomDpHostState *s = w->state;
    uint32_t offset = w->index * QCOM_DP_HOST_WINDOW_SIZE + address;
    const char *why = dp_access_error(s, address, size);

    if (why) {
        return dp_reject(s, offset, size, true, value, why);
    }
    if (s->hw_version_reference && offset == 0) {
        return dp_reject(s, offset, size, true, value,
                         "HW_VERSION register is read-only");
    }
    if (s->hw_version_reference && offset == 0x14) {
        if (s->core.sw_reset & 1) {
            return dp_reject(s, offset, size, true, value,
                             "controller reset held");
        }
        if (value & ~(DP_PHY_CTRL_SW_RESET_PLL | DP_PHY_CTRL_SW_RESET)) {
            return dp_reject(s, offset, size, true, value,
                             "unsupported PHY control bits");
        }
        if (value && !qemu_irq_is_connected(s->phy_reset)) {
            return dp_reject(s, offset, size, true, value,
                             "PHY reset not connected");
        }
        /* Either control holds the shared digital lock sequence in reset. */
        qemu_set_irq(s->phy_reset, value != 0);
        s->phy_ctrl = value;
        s->core.accepted_writes++;
        return MEMTX_OK;
    }
    if (s->aux_timeout_reference &&
        (offset == 0x234 || offset == 0x238 || offset == 0x24c)) {
        if (s->core.sw_reset & 1) {
            return dp_reject(s, offset, size, true, value,
                             "controller reset held");
        }
        if (offset == 0x238) {
            s->aux_trans_ctrl = value & ~(1u << 9);
            s->core.accepted_writes++;
            if (value & (1u << 9)) {
                s->core.aux_go_attempts++;
                /* No DisplayPort sink is attached: signal real AUX timeout
                 * (DP_INTR_TIMEOUT = BIT(9)) without fabricating sink data. */
                if ((s->core.aux_control & 3u) == 1u) {
                    s->core.irq_pending[0] |= (1u << 9);
                    dp_publish(s);
                }
            }
            return MEMTX_OK;
        }
        s->core.accepted_writes++;
        return MEMTX_OK;
    }
    if (s->aux_timeout_reference && offset == 0x2bc) {
        return dp_reject(s, offset, size, true, value,
                         "PHY AUX interrupt status is read-only");
    }
    if (qcom_dp_host_core_write(&s->core, offset, value)) {
        return dp_reject(s, offset, size, true, value, s->core.error);
    }
    dp_publish(s);
    return MEMTX_OK;
}

static const MemoryRegionOps dp_ops = {
    .read_with_attrs = dp_read,
    .write_with_attrs = dp_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
    .impl = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
};

static void dp_clock_changed(void *opaque, ClockEvent event)
{
    /* There is no in-flight transport or timer to finish on a clock change.
     * Register access uses the actual clock inputs; pending IRQ is latched. */
    dp_publish(opaque);
}

static void dp_power_known(void *opaque, int index, int level)
{
    QcomDpHostState *s = opaque;
    s->power_known = !!level;
    dp_publish(s);
}

static void dp_power_on(void *opaque, int index, int level)
{
    QcomDpHostState *s = opaque;
    s->power_on = !!level;
    dp_publish(s);
}

static bool dp_migration_allowed(void *opaque, Error **errp)
{
    QcomDpHostState *s = opaque;

    if (s->enabled_reference) {
        error_setg(errp, "DP host: enabled-reference migration and snapshots "
                   "are unsupported; host control and IRQ state cannot be discarded");
        return false;
    }
    return true;
}

static bool dp_migration_needed(void *opaque)
{
    return ((QcomDpHostState *)opaque)->enabled_reference;
}

static const VMStateDescription vmstate_dp_host = {
    .name = TYPE_QCOM_SM8250_DP_HOST,
    .version_id = 1,
    .minimum_version_id = 1,
    .needed = dp_migration_needed,
    .pre_save_errp = dp_migration_allowed,
    .pre_load_errp = dp_migration_allowed,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(profile, QcomDpHostState),
        VMSTATE_UINT32_EQUAL(identity, QcomDpHostState),
        VMSTATE_END_OF_LIST()
    },
};

static void dp_reset_enter(Object *obj, ResetType type)
{
    QcomDpHostState *s = QCOM_SM8250_DP_HOST(obj);
    s->ready = false;
    qcom_dp_host_core_reset(&s->core);
    s->phy_ctrl = 0;
    s->aux_trans_ctrl = 0;
    s->rejected_accesses = 0;
    dp_publish(s);
}

static void dp_reset_hold(Object *obj, ResetType type)
{
    QcomDpHostState *s = QCOM_SM8250_DP_HOST(obj);
    /* External provider inputs remain owned by their suppliers. */
    qemu_irq_lower(s->phy_reset);
    s->ready = true;
    dp_publish(s);
}

static void dp_realize(DeviceState *dev, Error **errp)
{
    QcomDpHostState *s = QCOM_SM8250_DP_HOST(dev);
    DeviceState *providers[] = { s->power_provider, s->irq_parent };
    unsigned i;

    if ((s->hw_version_reference || s->aux_timeout_reference) &&
        !s->enabled_reference) {
        error_setg(errp, TYPE_QCOM_SM8250_DP_HOST
                   ": hw-version-reference and aux-timeout-reference require enabled-reference=on");
        return;
    }
    s->profile = (s->enabled_reference ? 1u : 0u) |
                 (s->hw_version_reference ? 2u : 0u) |
                 (s->aux_timeout_reference ? 4u : 0u);
    if (!s->enabled_reference) {
        s->ready = true;
        return;
    }
    if (!s->power_provider || !s->irq_parent) {
        error_setg(errp, TYPE_QCOM_SM8250_DP_HOST
                   " requires MDSS power and IRQ parent links");
        return;
    }
    for (i = 0; i < ARRAY_SIZE(providers); i++) {
        Error *local_err = NULL;
        if (!object_property_get_bool(OBJECT(providers[i]),
                                      "enabled-reference", &local_err)) {
            if (local_err) {
                error_propagate(errp, local_err);
            } else {
                error_setg(errp, "DP host requires enabled reference suppliers");
            }
            return;
        }
    }
    for (i = 0; i < ARRAY_SIZE(clocks); i++) {
        if (!clock_has_source(s->input[i])) {
            error_setg(errp, TYPE_QCOM_SM8250_DP_HOST
                       " requires connected %s", clocks[i]);
            return;
        }
    }
    /* The board separately binds the MDSS provider incoming-stream guard.
     * That guard catches old streams with no DP host section at all. */
    dp_migration_allowed(s, &s->migration_blocker);
    if (migrate_add_blocker(&s->migration_blocker, errp) < 0) {
        return;
    }
    s->ready = true;
    dp_publish(s);
}

static void dp_unrealize(DeviceState *dev)
{
    QcomDpHostState *s = QCOM_SM8250_DP_HOST(dev);
    s->ready = false;
    qemu_irq_lower(s->phy_reset);
    dp_publish(s);
    if (s->migration_blocker) {
        migrate_del_blocker(&s->migration_blocker);
    }
}

enum {
    Q_IDENTITY, Q_IFACE_HZ, Q_AUX_HZ, Q_SW_RESET, Q_IRQ1_PENDING, Q_IRQ1_ENABLE,
    Q_IRQ2_PENDING, Q_IRQ2_ENABLE, Q_HPD_CONTROL, Q_HPD_PENDING, Q_HPD_STATE,
    Q_HPD_MASK, Q_HPD_REFTIMER, Q_AUX_CONTROL, Q_TIMEOUT, Q_AUX_LIMITS,
};

static void dp_get_number(Object *obj, Visitor *v, const char *name,
                           void *opaque, Error **errp)
{
    QcomDpHostState *s = QCOM_SM8250_DP_HOST(obj);
    QcomDpHostCore *c = &s->core;
    uint64_t value = 0;

    switch ((uintptr_t)opaque) {
    case Q_IDENTITY:      value = s->identity; break;
    case Q_IFACE_HZ:      value = clock_get_hz(s->input[0]); break;
    case Q_AUX_HZ:        value = clock_get_hz(s->input[1]); break;
    case Q_SW_RESET:      value = c->sw_reset; break;
    case Q_IRQ1_PENDING:  value = c->irq_pending[0]; break;
    case Q_IRQ1_ENABLE:   value = c->irq_enable[0]; break;
    case Q_IRQ2_PENDING:  value = c->irq_pending[1]; break;
    case Q_IRQ2_ENABLE:   value = c->irq_enable[1]; break;
    case Q_HPD_CONTROL:   value = c->hpd_control; break;
    case Q_HPD_PENDING:   value = c->hpd_pending; break;
    case Q_HPD_STATE:     value = c->hpd_state; break;
    case Q_HPD_MASK:      value = c->hpd_mask; break;
    case Q_HPD_REFTIMER:  value = c->hpd_reftimer; break;
    case Q_AUX_CONTROL:   value = c->aux_control; break;
    case Q_TIMEOUT:       value = c->timeout_count; break;
    case Q_AUX_LIMITS:    value = c->aux_limits; break;
    }
    visit_type_uint64(v, name, &value, errp);
}

enum { B_POWER_KNOWN, B_POWER_ON, B_IRQ, B_UNBOUND };

static void dp_get_bool(Object *obj, Visitor *v, const char *name,
                        void *opaque, Error **errp)
{
    QcomDpHostState *s = QCOM_SM8250_DP_HOST(obj);
    bool value = false;

    switch ((uintptr_t)opaque) {
    case B_POWER_KNOWN: value = s->power_known; break;
    case B_POWER_ON:    value = s->power_on; break;
    case B_IRQ:         value = dp_irq_level(s); break;
    case B_UNBOUND:     break;
    }
    visit_type_bool(v, name, &value, errp);
}

static char *dp_last_error(Object *obj, Error **errp)
{
    return g_strdup(QCOM_SM8250_DP_HOST(obj)->core.error);
}

static void dp_init(Object *obj)
{
    QcomDpHostState *s = QCOM_SM8250_DP_HOST(obj);
    DeviceState *dev = DEVICE(obj);
    static const char *const numbers[] = {
        "reference-identity", "iface-hz", "aux-hz", "sw-reset",
        "irq1-pending", "irq1-enable", "irq2-pending", "irq2-enable",
        "hpd-control", "hpd-pending", "hpd-state", "hpd-mask",
        "hpd-reftimer", "aux-control", "timeout-count", "aux-limits",
    };
    static const struct { const char *name; unsigned field; } booleans[] = {
        { "power-known", B_POWER_KNOWN }, { "power-on", B_POWER_ON },
        { "irq-level", B_IRQ }, { "hpd-source-bound", B_UNBOUND },
        { "aux-transport-bound", B_UNBOUND },
    };
    unsigned i;

    s->identity = QCOM_DP_HOST_REFERENCE_IDENTITY;
    qcom_dp_host_core_reset(&s->core);
    s->phy_ctrl = 0;
    s->aux_trans_ctrl = 0;
    for (i = 0; i < ARRAY_SIZE(clocks); i++) {
        s->input[i] = qdev_init_clock_in(dev, clocks[i], dp_clock_changed,
                                        s, ClockUpdate);
        s->window[i] = (DpHostWindow) { s, i };
        memory_region_init_io(&s->mmio[i], obj, &dp_ops, &s->window[i],
                               i ? TYPE_QCOM_SM8250_DP_HOST ".aux" :
                                   TYPE_QCOM_SM8250_DP_HOST ".ahb",
                               QCOM_DP_HOST_WINDOW_SIZE);
        sysbus_init_mmio(SYS_BUS_DEVICE(dev), &s->mmio[i]);
    }
    sysbus_init_irq(SYS_BUS_DEVICE(dev), &s->irq);
    qdev_init_gpio_out_named(dev, &s->phy_reset, "phy-reset", 1);
    qdev_init_gpio_in_named(dev, dp_power_known, "power-known", 1);
    qdev_init_gpio_in_named(dev, dp_power_on, "power-on", 1);
    for (i = 0; i < ARRAY_SIZE(numbers); i++) {
        object_property_add(obj, numbers[i], "uint64", dp_get_number,
                            NULL, NULL, (void *)(uintptr_t)i);
    }
    for (i = 0; i < ARRAY_SIZE(booleans); i++) {
        object_property_add(obj, booleans[i].name, "bool", dp_get_bool,
                            NULL, NULL, (void *)(uintptr_t)booleans[i].field);
    }
    object_property_add_uint64_ptr(obj, "accepted-reads",
        &s->core.accepted_reads, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "accepted-writes",
        &s->core.accepted_writes, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "software-resets",
        &s->core.software_resets, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "aux-resets",
        &s->core.aux_resets, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "aux-go-attempts",
        &s->core.aux_go_attempts, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "rejected-accesses",
        &s->rejected_accesses, OBJ_PROP_FLAG_READ);
    object_property_add_str(obj, "last-error", dp_last_error, NULL);
}

static const Property dp_properties[] = {
    DEFINE_PROP_BOOL("enabled-reference", QcomDpHostState, enabled_reference, false),
    DEFINE_PROP_BOOL("hw-version-reference", QcomDpHostState, hw_version_reference, false),
    DEFINE_PROP_BOOL("aux-timeout-reference", QcomDpHostState, aux_timeout_reference, false),
    DEFINE_PROP_LINK("mdss-provider", QcomDpHostState, power_provider, TYPE_DEVICE, DeviceState *),
    DEFINE_PROP_LINK("irq-parent", QcomDpHostState, irq_parent, TYPE_DEVICE, DeviceState *),
};

static void dp_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);
    ResettableClass *rc = RESETTABLE_CLASS(klass);

    dc->desc = "SM8250 DP host finite control reference without a peer";
    dc->realize = dp_realize;
    dc->unrealize = dp_unrealize;
    dc->vmsd = &vmstate_dp_host;
    dc->user_creatable = false;
    set_bit(DEVICE_CATEGORY_DISPLAY, dc->categories);
    device_class_set_props(dc, dp_properties);
    rc->phases.enter = dp_reset_enter;
    rc->phases.hold = dp_reset_hold;
}

static const TypeInfo dp_info = {
    .name = TYPE_QCOM_SM8250_DP_HOST,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(QcomDpHostState),
    .instance_init = dp_init,
    .class_init = dp_class_init,
};

static void dp_register_types(void)
{
    type_register_static(&dp_info);
}
type_init(dp_register_types)
