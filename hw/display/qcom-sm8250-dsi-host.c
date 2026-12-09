/* SPDX-License-Identifier: GPL-2.0-or-later */
/* SM8250 6G DSI host: real command DMA, clocked serialization and IRQ. */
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

OBJECT_DECLARE_SIMPLE_TYPE(QcomSm8250DsiHostState, QCOM_SM8250_DSI_HOST)

typedef struct DsiHostWindow {
    QcomSm8250DsiHostState *state;
    MemoryRegion mmio;
    uint32_t offset;
} DsiHostWindow;

struct QcomSm8250DsiHostState {
    SysBusDevice parent_obj;
    MemoryRegion container;
    DsiHostWindow windows[64];
    Clock *clock[QCOM_DSI_HOST_CLOCKS];
    MemoryRegion *dma_mr;
    AddressSpace dma;
    QcomDsiHost core;
    qemu_irq irq, phy_reset;
    QEMUTimer *timer;
    Error *migration_blocker;
    uint32_t bank, reference_hw_version;
    bool enabled_reference, ready, dma_initialized, guard_registered;
    bool power_known, power_on, phy_ready;
    bool legacy_sw_reset_reference;
};

static const char *const clock_names[] = {
    "iface", "bus", "byte", "byte-intf", "pixel", "esc",
};

/* Register only when enabled. The global load check sees this even when an
 * incoming old stream has no section for the new device. No section is added
 * to the default machine. load_snapshot's early blocked check additionally
 * precedes disk rollback and machine reset. */
static const VMStateDescription enabled_guard = {
    .name = TYPE_QCOM_SM8250_DSI_HOST "/enabled-unmigratable",
    .version_id = 1,
    .minimum_version_id = 1,
    .unmigratable = true,
    .fields = (const VMStateField[]) { VMSTATE_END_OF_LIST() },
};

static void host_outputs(QcomSm8250DsiHostState *s)
{
    qemu_set_irq(s->irq, s->ready && s->enabled_reference && qcom_dsi_host_irq(&s->core));
    qemu_set_irq(s->phy_reset, s->ready && s->enabled_reference &&
                 qcom_dsi_host_phy_reset(&s->core));
    if (s->ready && s->enabled_reference && s->core.phase != DSIH_IDLE) {
        timer_mod_ns(s->timer, s->core.deadline_ns);
    } else {
        timer_del(s->timer);
    }
}

static void host_inputs(QcomSm8250DsiHostState *s)
{
    QcomDsiHostInputs in = {
        .power_known = s->power_known,
        .power_on = s->power_on,
        .phy_ready = s->phy_ready,
    };
    unsigned i;
    for (i = 0; i < QCOM_DSI_HOST_CLOCKS; i++) {
        in.hz[i] = clock_get_hz(s->clock[i]);
    }
    qcom_dsi_host_set_inputs(&s->core, &in);
    if (s->ready) { host_outputs(s); }
}

static void host_clock_changed(void *opaque, ClockEvent event)
{
    QcomSm8250DsiHostState *s = opaque;
    if (s->ready) { host_inputs(s); }
}

static void host_power_known(void *opaque, int index, int level)
{
    QcomSm8250DsiHostState *s = opaque;
    if (s->power_known == !!level) { return; }
    s->power_known = !!level;
    if (s->ready) { host_inputs(s); }
}

static void host_power_on(void *opaque, int index, int level)
{
    QcomSm8250DsiHostState *s = opaque;
    if (s->power_on == !!level) { return; }
    s->power_on = !!level;
    if (s->ready) { host_inputs(s); }
}

static void host_phy_ready(void *opaque, int index, int level)
{
    QcomSm8250DsiHostState *s = opaque;
    if (s->phy_ready == !!level) { return; }
    s->phy_ready = !!level;
    if (s->ready) { host_inputs(s); }
}

static size_t host_dma_read(void *opaque, uint64_t address, void *data, size_t length)
{
    QcomSm8250DsiHostState *s = opaque;
    if (!s->dma_initialized ||
        address_space_read(&s->dma, address, MEMTXATTRS_UNSPECIFIED,
                           data, length) != MEMTX_OK) {
        return 0;
    }
    return length;
}

static const QcomDsiHostOps host_dma_ops = { .dma_read = host_dma_read };

static void host_timer(void *opaque)
{
    QcomSm8250DsiHostState *s = opaque;
    qcom_dsi_host_advance(&s->core, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL));
    host_outputs(s);
}

static MemTxResult host_access_error(QcomSm8250DsiHostState *s, hwaddr offset,
                                     unsigned size, bool write, int error)
{
    qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_SM8250_DSI_HOST
                  " bank%u rejected %s offset=0x%03" HWADDR_PRIx
                  " size=%u reason=%d\n", s->bank,
                  write ? "write" : "read", offset, size, error);
    return MEMTX_ERROR;
}

static MemTxResult host_read(void *opaque, hwaddr address, uint64_t *value,
                             unsigned size, MemTxAttrs attrs)
{
    DsiHostWindow *w = opaque;
    QcomSm8250DsiHostState *s = w->state;
    uint32_t result = 0;
    int ret;
    *value = 0;
    if (address || size != 4 || !s->ready || !s->enabled_reference) {
        return host_access_error(s, w->offset + address, size, false, -EINVAL);
    }
    qcom_dsi_host_advance(&s->core, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL));
    ret = qcom_dsi_host_read(&s->core, w->offset, &result);
    host_outputs(s);
    if (ret) { return host_access_error(s, w->offset, size, false, ret); }
    *value = result;
    return MEMTX_OK;
}

static MemTxResult host_write(void *opaque, hwaddr address, uint64_t value,
                              unsigned size, MemTxAttrs attrs)
{
    DsiHostWindow *w = opaque;
    QcomSm8250DsiHostState *s = w->state;
    int ret;
    if (address || size != 4 || !s->ready || !s->enabled_reference) {
        return host_access_error(s, w->offset + address, size, true, -EINVAL);
    }
    qcom_dsi_host_advance(&s->core, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL));
    ret = qcom_dsi_host_write(&s->core, w->offset, value,
                              qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL),
                              &host_dma_ops, s);
    host_outputs(s);
    return ret ? host_access_error(s, w->offset, size, true, ret) : MEMTX_OK;
}

static const MemoryRegionOps host_ops = {
    .read_with_attrs = host_read,
    .write_with_attrs = host_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
    .impl = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
};

static void host_reset_core(QcomSm8250DsiHostState *s)
{
    qcom_dsi_host_reset(&s->core, s->reference_hw_version);
    s->core.legacy_sw_reset_reference = s->legacy_sw_reset_reference;
}

static void host_reset_enter(Object *obj, ResetType type)
{
    QcomSm8250DsiHostState *s = QCOM_SM8250_DSI_HOST(obj);
    s->ready = false;
    timer_del(s->timer);
    host_reset_core(s);
    qemu_set_irq(s->irq, 0);
    qemu_set_irq(s->phy_reset, 0);
}

static void host_reset_hold(Object *obj, ResetType type)
{
    QcomSm8250DsiHostState *s = QCOM_SM8250_DSI_HOST(obj);
    s->ready = true;
    host_inputs(s);
}

static void host_release(QcomSm8250DsiHostState *s)
{
    s->ready = false;
    timer_del(s->timer);
    if (s->guard_registered) {
        vmstate_unregister(NULL, &enabled_guard, s);
        s->guard_registered = false;
    }
    if (s->migration_blocker) { migrate_del_blocker(&s->migration_blocker); }
    if (s->dma_initialized) {
        address_space_destroy(&s->dma);
        s->dma_initialized = false;
    }
}

static void host_realize(DeviceState *dev, Error **errp)
{
    QcomSm8250DsiHostState *s = QCOM_SM8250_DSI_HOST(dev);
    unsigned i;
    if (s->bank > 1 || s->reference_hw_version != QCOM_DSI_HOST_REFERENCE_VERSION) {
        error_setg(errp, TYPE_QCOM_SM8250_DSI_HOST
                   " supports banks 0/1 and explicit 6G v2.4.0 reference only");
        return;
    }
    host_reset_core(s);
    if (!s->enabled_reference) {
        s->ready = true;
        return;
    }
    if (!s->dma_mr) {
        error_setg(errp, TYPE_QCOM_SM8250_DSI_HOST " requires an explicit DMA address space");
        return;
    }
    for (i = 0; i < QCOM_DSI_HOST_CLOCKS; i++) {
        if (!clock_has_source(s->clock[i])) {
            error_setg(errp, TYPE_QCOM_SM8250_DSI_HOST " requires connected %s clock", clock_names[i]);
            return;
        }
    }
    error_setg(&s->migration_blocker, TYPE_QCOM_SM8250_DSI_HOST
               " bank%u enabled reference: command/PHY phase migration and snapshots are unsupported",
               s->bank);
    if (migrate_add_blocker(&s->migration_blocker, errp) < 0) { return; }
    if (vmstate_register(NULL, s->bank, &enabled_guard, s) < 0) {
        error_setg(errp, TYPE_QCOM_SM8250_DSI_HOST " cannot register enabled incoming guard");
        host_release(s);
        return;
    }
    s->guard_registered = true;
    address_space_init(&s->dma, s->dma_mr, TYPE_QCOM_SM8250_DSI_HOST ".dma");
    s->dma_initialized = true;
    assert(qcom_dsi_host_register_count <= ARRAY_SIZE(s->windows));
    for (i = 0; i < qcom_dsi_host_register_count; i++) {
        DsiHostWindow *w = &s->windows[i];
        g_autofree char *name = g_strdup_printf(TYPE_QCOM_SM8250_DSI_HOST ".%u.%03x",
                                               s->bank, qcom_dsi_host_registers[i].offset);
        w->state = s;
        w->offset = qcom_dsi_host_registers[i].offset;
        memory_region_init_io(&w->mmio, OBJECT(s), &host_ops, w, name, 4);
        memory_region_add_subregion(&s->container, w->offset, &w->mmio);
    }
    s->ready = true;
    host_inputs(s);
}

static void host_unrealize(DeviceState *dev)
{
    host_release(QCOM_SM8250_DSI_HOST(dev));
}

static char *host_last_error(Object *obj, Error **errp)
{
    return g_strdup(QCOM_SM8250_DSI_HOST(obj)->core.error);
}

static void host_observe(Object *obj, Visitor *v, const char *name,
                          void *opaque, Error **errp)
{
    QcomSm8250DsiHostState *s = QCOM_SM8250_DSI_HOST(obj);
    uint64_t value;
    switch ((uintptr_t)opaque) {
    case 0: value = s->core.phase; break;
    case 1: value = s->phy_ready; break;
    case 2: value = s->power_known; break;
    case 3: value = s->power_on; break;
    default: value = s->core.deadline_ns < 0 ? 0 : s->core.deadline_ns; break;
    }
    visit_type_uint64(v, name, &value, errp);
}

static void host_init(Object *obj)
{
    QcomSm8250DsiHostState *s = QCOM_SM8250_DSI_HOST(obj);
    DeviceState *dev = DEVICE(obj);
    const char *const observations[] = { "phase", "phy-ready", "power-known", "power-on", "deadline-ns" };
    unsigned i;
    memory_region_init(&s->container, obj, TYPE_QCOM_SM8250_DSI_HOST, QCOM_DSI_HOST_SIZE);
    sysbus_init_mmio(SYS_BUS_DEVICE(obj), &s->container);
    sysbus_init_irq(SYS_BUS_DEVICE(obj), &s->irq);
    qdev_init_gpio_out_named(dev, &s->phy_reset, "phy-reset", 1);
    s->timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, host_timer, s);
    for (i = 0; i < QCOM_DSI_HOST_CLOCKS; i++) {
        s->clock[i] = qdev_init_clock_in(dev, clock_names[i], host_clock_changed,
                                        s, ClockUpdate);
    }
    qdev_init_gpio_in_named(dev, host_power_known, "power-known", 1);
    qdev_init_gpio_in_named(dev, host_power_on, "power-on", 1);
    qdev_init_gpio_in_named(dev, host_phy_ready, "phy-ready", 1);
    for (i = 0; i < ARRAY_SIZE(observations); i++) {
        object_property_add(obj, observations[i], "uint64", host_observe,
                             NULL, NULL, (void *)(uintptr_t)i);
    }
    object_property_add_uint64_ptr(obj, "successful-dma-bytes", &s->core.dma_bytes, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "dma-faults", &s->core.dma_faults, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "completed-transfers", &s->core.completed_transfers, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "packets-transmitted", &s->core.packets_transmitted, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "wire-bytes-transmitted", &s->core.wire_bytes_transmitted, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "bta-timeouts", &s->core.bta_timeouts, OBJ_PROP_FLAG_READ);
    object_property_add_uint32_ptr(obj, "last-header", &s->core.last_header, OBJ_PROP_FLAG_READ);
    object_property_add_uint32_ptr(obj, "last-crc16", &s->core.last_crc, OBJ_PROP_FLAG_READ);
    object_property_add_str(obj, "last-error", host_last_error, NULL);
}

static void host_finalize(Object *obj)
{
    QcomSm8250DsiHostState *s = QCOM_SM8250_DSI_HOST(obj);
    host_release(s);
    timer_free(s->timer);
}

static const Property host_properties[] = {
    DEFINE_PROP_BOOL("enabled-reference", QcomSm8250DsiHostState, enabled_reference, false),
    DEFINE_PROP_BOOL("legacy-sw-reset-reference", QcomSm8250DsiHostState,
                     legacy_sw_reset_reference, false),
    DEFINE_PROP_UINT32("bank", QcomSm8250DsiHostState, bank, 0),
    DEFINE_PROP_UINT32("reference-hw-version", QcomSm8250DsiHostState,
                       reference_hw_version, QCOM_DSI_HOST_REFERENCE_VERSION),
    DEFINE_PROP_LINK("dma", QcomSm8250DsiHostState, dma_mr, TYPE_MEMORY_REGION, MemoryRegion *),
};

static void host_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);
    ResettableClass *rc = RESETTABLE_CLASS(oc);
    dc->realize = host_realize;
    dc->unrealize = host_unrealize;
    device_class_set_props(dc, host_properties);
    rc->phases.enter = host_reset_enter;
    rc->phases.hold = host_reset_hold;
}

static const TypeInfo host_type = {
    .name = TYPE_QCOM_SM8250_DSI_HOST,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(QcomSm8250DsiHostState),
    .instance_init = host_init,
    .instance_finalize = host_finalize,
    .class_init = host_class_init,
};

static void host_register(void)
{
    type_register_static(&host_type);
}
type_init(host_register)

void qcom_sm8250_dsi_host_bind_panel(void *host_dev,
                                     const QcomDsiHostPanelOps *ops,
                                     void *opaque)
{
    QcomSm8250DsiHostState *s = QCOM_SM8250_DSI_HOST(host_dev);

    qcom_dsi_host_bind_panel(&s->core, s->bank, ops, opaque);
}
