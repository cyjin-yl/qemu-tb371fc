/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Clocked SM8250 DSI v2.4 step-0 controller reference.
 * This adapter fetches MSM DMA descriptors through the board's SMMU space.
 * No panel, analog PHY readiness, video output, read response or ACK is faked.
 */
#include "qemu/osdep.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "hw/core/clock.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-clock.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/resettable.h"
#include "hw/core/sysbus.h"
#include "hw/display/qcom-sm8250-dsi-host.h"
#include "migration/blocker.h"
#include "migration/vmstate.h"
#include "system/address-spaces.h"

OBJECT_DECLARE_SIMPLE_TYPE(QcomDsiHostState, QCOM_SM8250_DSI_HOST)

struct QcomDsiHostState {
    SysBusDevice parent_obj;
    MemoryRegion mmio;
    QcomDsiHostCore core;
    Clock *input[4];
    MemoryRegion *dma_mr;
    AddressSpace dma;
    DeviceState *power_provider, *irq_parent;
    qemu_irq irq, phy_reset;
    QEMUTimer *timer;
    Error *migration_blocker;
    QcomDsiHostPacketSink sink;
    void *sink_opaque;
    uint8_t *snapshot;
    size_t snapshot_len;
    uint64_t dma_bytes, dma_faults;
    uint32_t profile, identity;
    bool enabled_reference, ready, power_known, power_on;
    bool external_reset, phy_ready, dma_initialized;
};

static const char *const clocks[] = { "iface", "byte", "pixel", "esc" };

static bool dsi_powered(QcomDsiHostState *s)
{
    return s->ready && s->enabled_reference && s->power_known &&
           s->power_on && !s->external_reset;
}

static void dsi_irq(QcomDsiHostState *s)
{
    qemu_set_irq(s->irq, dsi_powered(s) &&
                 qcom_dsi_host_core_irq(&s->core));
}

static void dsi_discard(QcomDsiHostState *s)
{
    timer_del(s->timer);
    g_clear_pointer(&s->snapshot, g_free);
    s->snapshot_len = 0;
}

static void dsi_cancel(QcomDsiHostState *s, const char *why)
{
    dsi_discard(s);
    qcom_dsi_host_core_cancel(&s->core, why);
    dsi_irq(s);
}

static void dsi_error(QcomDsiHostState *s, const char *where)
{
    qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_SM8250_DSI_HOST
                  ": %s: %s\n", where, s->core.error);
}

static const char *dsi_access_error(QcomDsiHostState *s, hwaddr address,
                                   unsigned size)
{
    if (!s->enabled_reference) { return "reference-disabled"; }
    if (size != 4 || (address & 3)) { return "access-shape"; }
    if (!s->ready || !s->power_known) { return "power-unknown"; }
    if (!s->power_on) { return "power-off"; }
    if (s->external_reset) { return "controller-block-reset"; }
    if (!clock_get(s->input[0])) { return "iface-clock-off"; }
    return NULL;
}

static const char *dsi_tx_error(QcomDsiHostState *s)
{
    uint32_t gates = s->core.reg[DSIH_CLOCK_CTRL / 4];
    bool lp = s->core.reg[DSIH_DMA_CTRL / 4] & (1u << 26);

    if (!dsi_powered(s)) { return "TX supply unavailable"; }
    if (!s->phy_ready || (s->core.reg[DSIH_PHY_RESET / 4] & 1)) {
        return "physical DSI TX readiness is not established";
    }
    if (!clock_get(s->input[0]) || !clock_get(s->input[1]) ||
        !clock_get(s->input[2]) || (lp && !clock_get(s->input[3]))) {
        return "required external command clock is stopped";
    }
    /* This bounded command profile requires the documented local gates.
     * CLK_CTRL cannot start a stopped external PLL or declare analog ready. */
    if ((gates & 0x1f) != 0x1f || (lp && !(gates & (1u << 5)))) {
        return "required local command clock gate is disabled";
    }
    if (!s->sink) { return "no modeled DSI TX transport is connected"; }
    return NULL;
}

static void dsi_clock_status(QcomDsiHostState *s)
{
    uint32_t gates = s->core.reg[DSIH_CLOCK_CTRL / 4];
    uint32_t active = 0;

    if (dsi_powered(s)) {
        if (clock_get(s->input[0]) && (gates & 1)) { active |= 1u << 2; }
        if (clock_get(s->input[1]) && (gates & (1u << 4))) { active |= 1u << 6; }
        if (clock_get(s->input[3]) && (gates & (1u << 5))) { active |= 1u << 8; }
        if (clock_get(s->input[2]) && (gates & (1u << 2))) { active |= 1u << 9; }
    }
    /* Only sourced AON clock domains above are modeled. No dynamic clock,
     * lane stop state, PLL lock or video running flag is synthesized. */
    s->core.clock_status = active;
}

static void dsi_tick(void *opaque)
{
    QcomDsiHostState *s = opaque;
    const char *why = dsi_tx_error(s);

    if (!s->core.busy) {
        dsi_discard(s);
        return;
    }
    if (why) {
        dsi_cancel(s, why);
        dsi_error(s, "DMA canceled");
        return;
    }
    if (qcom_dsi_host_core_execute(&s->core, s->snapshot, s->snapshot_len,
                                    s->sink, s->sink_opaque)) {
        dsi_error(s, "DMA descriptor/transport failure");
    }
    dsi_discard(s);
    dsi_irq(s);
}

static int dsi_start(QcomDsiHostState *s)
{
    const char *why = dsi_tx_error(s);
    uint32_t base = s->core.reg[DSIH_DMA_BASE / 4];
    size_t length = s->core.reg[DSIH_DMA_LEN / 4];
    Clock *clock = s->input[s->core.reg[DSIH_DMA_CTRL / 4] & (1u << 26) ? 3 : 1];
    uint64_t delay;
    int64_t now;

    if (why) {
        dsi_cancel(s, why);
        s->core.failures++;
        return -1;
    }
    s->snapshot = g_try_malloc(length);
    if (!s->snapshot) {
        dsi_cancel(s, "bounded command snapshot allocation failed");
        s->core.failures++;
        return -1;
    }
    s->snapshot_len = length;
    /* DMA must use the MDSS IOVA space at SID 0x820. No physical fallback.
     * A complete snapshot is required before any packet reaches a transport. */
    if (address_space_read(&s->dma, base, MEMTXATTRS_UNSPECIFIED,
                           s->snapshot, length) != MEMTX_OK) {
        s->dma_faults++;
        qcom_dsi_host_core_dma_fault(&s->core);
        dsi_discard(s);
        dsi_irq(s);
        return 0; /* the submitted DMA failed asynchronously at its bus */
    }
    s->dma_bytes += length;
    /* A clock-derived dispatch quantum makes cancellation observable. This
     * is an explicit digital reference policy, not measured wire timing.
     * The transport callback still must consume every complete packet;
     * elapsed time alone never asserts DMA_DONE. */
    delay = clock_ticks_to_ns(clock, length);
    now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    if (!delay) {
        delay = 1;
    }
    if (delay > INT64_MAX - now) {
        dsi_cancel(s, "command dispatch time is outside the virtual clock");
        s->core.failures++;
        return -1;
    }
    timer_mod_ns(s->timer, now + delay);
    return 0;
}

static MemTxResult dsi_reject(QcomDsiHostState *s, hwaddr address,
                               unsigned size, bool write, uint64_t value,
                               const char *reason)
{
    qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_SM8250_DSI_HOST
                  ": rejected %s offset=0x%" HWADDR_PRIx
                  " size=%u value=0x%" PRIx64 " reason=%s\n",
                  write ? "write" : "read", address, size, value, reason);
    return MEMTX_ERROR;
}

static MemTxResult dsi_read(void *opaque, hwaddr address, uint64_t *value,
                             unsigned size, MemTxAttrs attrs)
{
    QcomDsiHostState *s = opaque;
    const char *why = dsi_access_error(s, address, size);
    uint32_t v;

    *value = 0;
    if (why) { return dsi_reject(s, address, size, false, 0, why); }
    dsi_clock_status(s);
    if (qcom_dsi_host_core_read(&s->core, address, &v)) {
        return dsi_reject(s, address, size, false, 0, s->core.error);
    }
    *value = v;
    return MEMTX_OK;
}

static MemTxResult dsi_write(void *opaque, hwaddr address, uint64_t value,
                              unsigned size, MemTxAttrs attrs)
{
    QcomDsiHostState *s = opaque;
    const char *why = dsi_access_error(s, address, size);
    int rc;

    if (why) { return dsi_reject(s, address, size, true, value, why); }
    rc = qcom_dsi_host_core_write(&s->core, address, value);
    if (rc < 0) {
        return dsi_reject(s, address, size, true, value, s->core.error);
    }
    if (address == DSIH_PHY_RESET) {
        qemu_set_irq(s->phy_reset, s->core.reg[DSIH_PHY_RESET / 4] & 1);
    }
    if (!s->core.busy) {
        dsi_discard(s);
    } else if (!rc && address == DSIH_CLOCK_CTRL && dsi_tx_error(s)) {
        dsi_cancel(s, "local command clock gate changed during DMA");
    }
    if (rc == 1 && dsi_start(s)) {
        return dsi_reject(s, address, size, true, value, s->core.error);
    }
    dsi_irq(s);
    return MEMTX_OK;
}

static const MemoryRegionOps dsi_ops = {
    .read_with_attrs = dsi_read,
    .write_with_attrs = dsi_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
    .impl = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
};

static void dsi_clock_changed(void *opaque, ClockEvent event)
{
    QcomDsiHostState *s = opaque;
    if (s->core.busy) {
        dsi_cancel(s, "external clock changed during DMA");
    }
}

static void dsi_power_known(void *opaque, int index, int level)
{
    QcomDsiHostState *s = opaque;
    if (s->power_known != !!level) {
        s->power_known = !!level;
        if (s->core.busy) { dsi_cancel(s, "power knowledge changed during DMA"); }
        dsi_irq(s);
    }
}

static void dsi_power_on(void *opaque, int index, int level)
{
    QcomDsiHostState *s = opaque;
    if (s->power_on != !!level) {
        s->power_on = !!level;
        if (s->core.busy) { dsi_cancel(s, "power supply changed during DMA"); }
        dsi_irq(s);
    }
}

static void dsi_phy_ready(void *opaque, int index, int level)
{
    QcomDsiHostState *s = opaque;
    if (s->phy_ready != !!level) {
        s->phy_ready = !!level;
        if (s->core.busy) { dsi_cancel(s, "physical TX readiness changed during DMA"); }
    }
}

static void dsi_block_reset(void *opaque, int index, int level)
{
    QcomDsiHostState *s = opaque;
    if (s->external_reset != !!level) {
        s->external_reset = !!level;
        if (level) {
            dsi_discard(s);
            qcom_dsi_host_core_reset(&s->core);
            qemu_set_irq(s->phy_reset, 0);
        }
        dsi_irq(s);
    }
}

static bool dsi_migration_allowed(void *opaque, Error **errp)
{
    QcomDsiHostState *s = opaque;
    if (s->enabled_reference) {
        error_setg(errp, "DSI host: enabled-reference migration and snapshots "
                   "are unsupported; DMA, transport and IRQ state cannot be discarded");
        return false;
    }
    return true;
}

static bool dsi_migration_needed(void *opaque)
{
    return ((QcomDsiHostState *)opaque)->enabled_reference;
}

static const VMStateDescription vmstate_dsi = {
    .name = TYPE_QCOM_SM8250_DSI_HOST,
    .version_id = 1,
    .minimum_version_id = 1,
    .needed = dsi_migration_needed,
    .pre_save_errp = dsi_migration_allowed,
    .pre_load_errp = dsi_migration_allowed,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(profile, QcomDsiHostState),
        VMSTATE_UINT32_EQUAL(identity, QcomDsiHostState),
        VMSTATE_END_OF_LIST()
    },
};

static void dsi_reset_enter(Object *obj, ResetType type)
{
    QcomDsiHostState *s = QCOM_SM8250_DSI_HOST(obj);
    s->ready = false;
    dsi_discard(s);
    qcom_dsi_host_core_reset(&s->core);
    s->dma_bytes = s->dma_faults = 0;
    qemu_set_irq(s->phy_reset, 0);
    dsi_irq(s);
}

static void dsi_reset_hold(Object *obj, ResetType type)
{
    QcomDsiHostState *s = QCOM_SM8250_DSI_HOST(obj);
    s->ready = true;
    dsi_irq(s);
}

void qcom_dsi_host_set_packet_sink(DeviceState *dev,
                                  QcomDsiHostPacketSink sink, void *opaque)
{
    QcomDsiHostState *s = QCOM_SM8250_DSI_HOST(dev);
    assert(!dev->realized);
    s->sink = sink;
    s->sink_opaque = opaque;
}

static void dsi_realize(DeviceState *dev, Error **errp)
{
    QcomDsiHostState *s = QCOM_SM8250_DSI_HOST(dev);
    DeviceState *providers[] = { s->power_provider, s->irq_parent };
    unsigned i;

    s->profile = s->enabled_reference;
    if (!s->enabled_reference) {
        s->ready = true;
        return;
    }
    if (!s->dma_mr || !s->power_provider || !s->irq_parent) {
        error_setg(errp, TYPE_QCOM_SM8250_DSI_HOST
                   " requires SID DMA, MDSS power and IRQ parent links");
        return;
    }
    for (i = 0; i < ARRAY_SIZE(providers); i++) {
        Error *local_err = NULL;
        if (!object_property_get_bool(OBJECT(providers[i]),
                                       "enabled-reference", &local_err)) {
            if (local_err) { error_propagate(errp, local_err); }
            else { error_setg(errp, "DSI host requires enabled reference suppliers"); }
            return;
        }
    }
    for (i = 0; i < ARRAY_SIZE(clocks); i++) {
        if (!clock_has_source(s->input[i])) {
            error_setg(errp, TYPE_QCOM_SM8250_DSI_HOST
                       " requires connected %s", clocks[i]);
            return;
        }
    }
    /* The board must also bind the MDSS provider's incoming-stream guard.
     * It rejects old streams without this device's VMState section. */
    dsi_migration_allowed(s, &s->migration_blocker);
    if (migrate_add_blocker(&s->migration_blocker, errp) < 0) { return; }
    address_space_init(&s->dma, s->dma_mr, TYPE_QCOM_SM8250_DSI_HOST ".sid-820");
    s->dma_initialized = true;
    s->ready = true;
    dsi_irq(s);
}

static void dsi_unrealize(DeviceState *dev)
{
    QcomDsiHostState *s = QCOM_SM8250_DSI_HOST(dev);
    s->ready = false;
    dsi_discard(s);
    dsi_irq(s);
    if (s->dma_initialized) {
        address_space_destroy(&s->dma);
        s->dma_initialized = false;
    }
    if (s->migration_blocker) { migrate_del_blocker(&s->migration_blocker); }
}

static char *dsi_last_error(Object *obj, Error **errp)
{
    return g_strdup(QCOM_SM8250_DSI_HOST(obj)->core.error);
}

static void dsi_busy(Object *obj, Visitor *v, const char *name,
                      void *opaque, Error **errp)
{
    bool value = QCOM_SM8250_DSI_HOST(obj)->core.busy;
    visit_type_bool(v, name, &value, errp);
}

static void dsi_has_transport(Object *obj, Visitor *v, const char *name,
                               void *opaque, Error **errp)
{
    bool value = QCOM_SM8250_DSI_HOST(obj)->sink != NULL;
    visit_type_bool(v, name, &value, errp);
}

static void dsi_is_phy_ready(Object *obj, Visitor *v, const char *name,
                              void *opaque, Error **errp)
{
    bool value = QCOM_SM8250_DSI_HOST(obj)->phy_ready;
    visit_type_bool(v, name, &value, errp);
}

static void dsi_init(Object *obj)
{
    QcomDsiHostState *s = QCOM_SM8250_DSI_HOST(obj);
    DeviceState *dev = DEVICE(obj);
    unsigned i;

    s->identity = 0x44534831; /* DSH1: bounded clocked command DMA */
    qcom_dsi_host_core_reset(&s->core);
    s->timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, dsi_tick, s);
    for (i = 0; i < ARRAY_SIZE(clocks); i++) {
        s->input[i] = qdev_init_clock_in(dev, clocks[i], dsi_clock_changed,
                                        s, ClockUpdate);
    }
    memory_region_init_io(&s->mmio, obj, &dsi_ops, s,
                           TYPE_QCOM_SM8250_DSI_HOST, QCOM_DSI_HOST_SIZE);
    sysbus_init_mmio(SYS_BUS_DEVICE(dev), &s->mmio);
    sysbus_init_irq(SYS_BUS_DEVICE(dev), &s->irq);
    qdev_init_gpio_out_named(dev, &s->phy_reset, "phy-reset", 1);
    qdev_init_gpio_in_named(dev, dsi_power_known, "power-known", 1);
    qdev_init_gpio_in_named(dev, dsi_power_on, "power-on", 1);
    qdev_init_gpio_in_named(dev, dsi_block_reset, "reset", 1);
    qdev_init_gpio_in_named(dev, dsi_phy_ready, "phy-ready", 1);
    object_property_add_uint64_ptr(obj, "transactions", &s->core.transactions, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "packets", &s->core.packets, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "payload-bytes", &s->core.payload_bytes, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "failures", &s->core.failures, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "cancellations", &s->core.cancellations, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "successful-dma-bytes", &s->dma_bytes, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "dma-faults", &s->dma_faults, OBJ_PROP_FLAG_READ);
    object_property_add_str(obj, "last-error", dsi_last_error, NULL);
    object_property_add(obj, "busy", "bool", dsi_busy, NULL, NULL, NULL);
    object_property_add(obj, "transport-bound", "bool", dsi_has_transport, NULL, NULL, NULL);
    object_property_add(obj, "phy-ready", "bool", dsi_is_phy_ready, NULL, NULL, NULL);
}

static void dsi_finalize(Object *obj)
{
    QcomDsiHostState *s = QCOM_SM8250_DSI_HOST(obj);
    timer_free(s->timer);
    g_free(s->snapshot);
}

static const Property dsi_properties[] = {
    DEFINE_PROP_BOOL("enabled-reference", QcomDsiHostState, enabled_reference, false),
    DEFINE_PROP_LINK("dma", QcomDsiHostState, dma_mr, TYPE_MEMORY_REGION, MemoryRegion *),
    DEFINE_PROP_LINK("mdss-provider", QcomDsiHostState, power_provider, TYPE_DEVICE, DeviceState *),
    DEFINE_PROP_LINK("irq-parent", QcomDsiHostState, irq_parent, TYPE_DEVICE, DeviceState *),
};

static void dsi_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);
    ResettableClass *rc = RESETTABLE_CLASS(klass);
    dc->desc = "SM8250 DSI v2.4 digital command host reference";
    dc->realize = dsi_realize;
    dc->unrealize = dsi_unrealize;
    dc->vmsd = &vmstate_dsi;
    dc->user_creatable = false;
    set_bit(DEVICE_CATEGORY_DISPLAY, dc->categories);
    device_class_set_props(dc, dsi_properties);
    rc->phases.enter = dsi_reset_enter;
    rc->phases.hold = dsi_reset_hold;
}

static const TypeInfo dsi_info = {
    .name = TYPE_QCOM_SM8250_DSI_HOST,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(QcomDsiHostState),
    .instance_init = dsi_init,
    .instance_finalize = dsi_finalize,
    .class_init = dsi_class_init,
};

static void dsi_register_types(void)
{
    type_register_static(&dsi_info);
}
type_init(dsi_register_types)
