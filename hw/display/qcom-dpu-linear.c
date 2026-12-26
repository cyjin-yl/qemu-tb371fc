/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Clocked SM8250 DPU video stream adapter. This is not a DSI panel model. */
#include "qemu/osdep.h"
#include "qemu/bswap.h"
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
#include "hw/display/qcom-dpu-linear.h"
#include "hw/misc/qcom-mdss-gdsc.h"
#include "migration/blocker.h"
#include "migration/vmstate.h"
#include "system/address-spaces.h"
#include "ui/console.h"

#define TYPE_QCOM_DPU_LINEAR QCOM_DPU_LINEAR_TYPE
OBJECT_DECLARE_SIMPLE_TYPE(QcomDpuLinearState, QCOM_DPU_LINEAR)

typedef struct DpuWindow {
    QcomDpuLinearState *state;
    MemoryRegion mmio;
    uint32_t offset;
} DpuWindow;

struct QcomDpuLinearState {
    SysBusDevice parent_obj;
    MemoryRegion container;
    MemoryRegion vbif_mmio;
    DpuWindow *windows;
    DpuWindow *dsc_windows;
    bool dsc_windows_mapped;
    QcomDpuLinear core;
    QcomDpuLinearLayout layout;
    Clock *input[4];
    MemoryRegion *dma_mr;
    AddressSpace dma;
    bool dma_initialized;
    DeviceState *power_provider, *irq_parent;
    qemu_irq irq;
    QEMUTimer *timer;
    Error *migration_blocker;
    QemuConsole *con;
    uint8_t *frame;
    uint32_t frame_width, frame_height;
    uint64_t frames_rendered, underruns, dma_bytes, dma_faults;
    int64_t phase_start, frame_period;
    bool enabled_reference, dsc_reference, ready, power_known, power_on, dirty;
    uint32_t profile, identity;
};

static const char *const clocks[] = { "iface", "core", "pixel0", "pixel1" };

static bool dpu_powered(QcomDpuLinearState *s)
{
    return s->ready && s->enabled_reference && s->power_known && s->power_on;
}

static bool dpu_accessible(QcomDpuLinearState *s)
{
    return dpu_powered(s) && clock_get(s->input[0]) && clock_get(s->input[1]);
}

static void dpu_irq(QcomDpuLinearState *s)
{
    qemu_set_irq(s->irq, dpu_powered(s) && qcom_dpu_linear_irq(&s->core));
}

static void dpu_error(QcomDpuLinearState *s, const char *where)
{
    qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_DPU_LINEAR
                  ": %s: %s\n", where, s->core.error);
}

static Clock *dpu_pixel_clock(QcomDpuLinearState *s)
{
    return s->layout.interfaces & 2 ? s->input[2] : s->input[3];
}

static void dpu_schedule(QcomDpuLinearState *s, bool restart)
{
    QcomDpuLinearLayout layout;
    uint64_t period;
    int64_t now;

    if (!s->timer) {
        return;
    }
    if (!dpu_accessible(s) || !s->core.enabled_intfs ||
        qcom_dpu_linear_layout(&s->core, &layout)) {
        timer_del(s->timer);
        s->frame_period = 0;
        return;
    }
    if (!clock_get(s->input[layout.interfaces & 2 ? 2 : 3]) ||
        (layout.interfaces == 6 &&
         clock_get(s->input[2]) != clock_get(s->input[3]))) {
        timer_del(s->timer);
        s->frame_period = 0;
        return;
    }
    if (!restart && timer_pending(s->timer)) {
        return;
    }
    s->layout = layout;
    period = clock_ticks_to_ns(dpu_pixel_clock(s), s->layout.frame_pixels);
    now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    if (!period || period > INT64_MAX - now) {
        timer_del(s->timer);
        s->frame_period = 0;
        return;
    }
    /* A supplier change aborts the partial frame and starts a fresh period.
     * No completed frame, DMA or interrupt is invented during that gap. */
    s->frame_period = period;
    s->phase_start = now;
    timer_mod_ns(s->timer, now + period);
}

static size_t dpu_dma_read(void *opaque, uint64_t address, void *data, size_t len)
{
    QcomDpuLinearState *s = opaque;

    if (!dpu_accessible(s) || address > UINT32_MAX ||
        len > UINT64_C(0x100000000) - address) {
        return 0;
    }
    /* The board link is arm_smmuv2_get_dma_mr(apps_smmu, 0x820).
     * Never fall back to physical system memory when translation faults. */
    if (address_space_read(&s->dma, address, MEMTXATTRS_UNSPECIFIED,
                           data, len) != MEMTX_OK) {
        s->dma_faults++;
        return 0;
    }
    s->dma_bytes += len;
    return len;
}

static void dpu_tick(void *opaque)
{
    QcomDpuLinearState *s = opaque;
    const QcomDpuSsppOps dma = { .dma_read = dpu_dma_read };
    QcomDpuSsppResult result;
    QcomDpuLinearLayout layout;
    uint8_t *next;
    size_t bytes;
    bool ok;

    if (!dpu_accessible(s) || qcom_dpu_linear_layout(&s->core, &layout)) {
        s->frame_period = 0;
        return;
    }
    s->layout = layout;
    if (!clock_get(dpu_pixel_clock(s)) ||
        (layout.interfaces == 6 && clock_get(s->input[2]) != clock_get(s->input[3]))) {
        s->frame_period = 0;
        return;
    }
    qcom_dpu_linear_latch(&s->core);
    bytes = (size_t)layout.width * layout.height * 4;
    next = g_try_malloc(bytes);
    ok = next && !qcom_dpu_linear_render(&s->core, &dma, s, &layout,
                                         next, bytes, &result);
    if (ok) {
        g_free(s->frame);
        s->frame = next;
        s->frame_width = layout.width;
        s->frame_height = layout.height;
        s->dirty = true;
        s->frames_rendered++;
        s->core.error[0] = 0;
    } else {
        g_free(next);
        if (!next) {
            snprintf(s->core.error, sizeof(s->core.error), "video output allocation failed");
        }
        dpu_error(s, "video underrun");
        s->underruns++;
    }
    qcom_dpu_linear_boundary(&s->core, layout.interfaces, ok);
    dpu_irq(s);
    dpu_schedule(s, true);
}

static void dpu_clock_changed(void *opaque, ClockEvent event)
{
    QcomDpuLinearState *s = opaque;
    dpu_schedule(s, true);
}

static void dpu_power_known(void *opaque, int index, int level)
{
    QcomDpuLinearState *s = opaque;
    if (s->power_known == !!level) {
        return;
    }
    s->power_known = !!level;
    dpu_irq(s);
    dpu_schedule(s, true);
}

static void dpu_power_on(void *opaque, int index, int level)
{
    QcomDpuLinearState *s = opaque;
    if (s->power_on == !!level) {
        return;
    }
    s->power_on = !!level;
    dpu_irq(s);
    dpu_schedule(s, true);
}

static MemTxResult dpu_reject(DpuWindow *w, hwaddr address, unsigned size,
                              bool write, uint64_t value, const char *reason)
{
    qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_DPU_LINEAR
                  ": rejected %s offset=0x%" HWADDR_PRIx
                  " size=%u value=0x%" PRIx64 " reason=%s\n",
                  write ? "write" : "read", w->offset + address,
                  size, value, reason);
    return MEMTX_ERROR;
}

static const char *dpu_access_error(QcomDpuLinearState *s, hwaddr address,
                                   unsigned size)
{
    if (!s->enabled_reference) { return "reference-disabled"; }
    if (size != 4 || (address & 3)) { return "access-shape"; }
    if (!s->ready || !s->power_known) { return "power-unknown"; }
    if (!s->power_on) { return "power-off"; }
    if (!clock_get(s->input[0]) || !clock_get(s->input[1])) { return "clock-off"; }
    return NULL;
}

static MemTxResult dpu_read(void *opaque, hwaddr address, uint64_t *value,
                            unsigned size, MemTxAttrs attrs)
{
    DpuWindow *w = opaque;
    QcomDpuLinearState *s = w->state;
    uint32_t offset = w->offset + address, v;
    const char *error = dpu_access_error(s, address, size);

    *value = 0;
    if (error) { return dpu_reject(w, address, size, false, 0, error); }
    if (qcom_dpu_linear_read(&s->core, offset, &v)) {
        return dpu_reject(w, address, size, false, 0, s->core.error);
    }
    /* The line counter is derived from the selected physical pixel clock. */
    if ((offset == 0x6b8b0 || offset == 0x6c0b0) && s->frame_period) {
        unsigned intf = offset == 0x6b8b0 ? 1 : 2;
        int64_t elapsed = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) - s->phase_start;
        if ((s->core.enabled_intfs & (1u << intf)) && elapsed >= 0 &&
            (s->core.active.intf[intf][0xa8 / 4] & 2)) {
            uint64_t pixels = clock_ns_to_ticks(s->input[intf + 1], elapsed);
            v = s->layout.htotal ? (pixels / s->layout.htotal) % s->layout.vtotal : 0;
        }
    }
    *value = v;
    return MEMTX_OK;
}

static MemTxResult dpu_write(void *opaque, hwaddr address, uint64_t value,
                             unsigned size, MemTxAttrs attrs)
{
    DpuWindow *w = opaque;
    QcomDpuLinearState *s = w->state;
    uint8_t enabled = s->core.enabled_intfs;
    const char *error = dpu_access_error(s, address, size);

    if (error) { return dpu_reject(w, address, size, true, value, error); }
    if (qcom_dpu_linear_write(&s->core, w->offset + address, value)) {
        return dpu_reject(w, address, size, true, value, s->core.error);
    }
    dpu_irq(s);
    dpu_schedule(s, enabled != s->core.enabled_intfs);
    return MEMTX_OK;
}

static const MemoryRegionOps dpu_ops = {
    .read_with_attrs = dpu_read,
    .write_with_attrs = dpu_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
    .impl = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
};


static MemTxResult dpu_vbif_read(void *opaque, hwaddr address, uint64_t *value,
                                 unsigned size, MemTxAttrs attrs)
{
    QcomDpuLinearState *s = opaque;
    uint32_t v = 0;
    const char *error = dpu_access_error(s, address, size);

    *value = 0;
    if (error) {
        qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_DPU_LINEAR
                      ": rejected vbif read offset=0x%" HWADDR_PRIx
                      " size=%u reason=%s\n", address, size, error);
        return MEMTX_ERROR;
    }
    if (qcom_dpu_vbif_read(&s->core, address, &v)) {
        qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_DPU_LINEAR
                      ": rejected vbif read offset=0x%" HWADDR_PRIx
                      " size=%u reason=%s\n", address, size, s->core.error);
        return MEMTX_ERROR;
    }
    *value = v;
    return MEMTX_OK;
}

static MemTxResult dpu_vbif_write(void *opaque, hwaddr address, uint64_t value,
                                  unsigned size, MemTxAttrs attrs)
{
    QcomDpuLinearState *s = opaque;
    const char *error = dpu_access_error(s, address, size);

    if (error) {
        qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_DPU_LINEAR
                      ": rejected vbif write offset=0x%" HWADDR_PRIx
                      " size=%u value=0x%" PRIx64 " reason=%s\n",
                      address, size, value, error);
        return MEMTX_ERROR;
    }
    if (qcom_dpu_vbif_write(&s->core, address, value)) {
        qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_DPU_LINEAR
                      ": rejected vbif write offset=0x%" HWADDR_PRIx
                      " size=%u value=0x%" PRIx64 " reason=%s\n",
                      address, size, value, s->core.error);
        return MEMTX_ERROR;
    }
    return MEMTX_OK;
}

static const MemoryRegionOps dpu_vbif_ops = {
    .read_with_attrs = dpu_vbif_read,
    .write_with_attrs = dpu_vbif_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
    .impl = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
};

static void dpu_invalidate(void *opaque)
{
    QcomDpuLinearState *s = opaque;
    s->dirty = true;
}

static bool dpu_update(void *opaque)
{
    QcomDpuLinearState *s = opaque;
    DisplaySurface *surface;
    unsigned x, y;

    if (!s->dirty) { return true; }
    if (!s->frame) {
        surface = qemu_console_surface(s->con);
        memset(surface_data(surface), 0,
               (size_t)surface_stride(surface) * surface_height(surface));
        qemu_console_update(s->con, 0, 0,
                            surface_width(surface), surface_height(surface));
        s->dirty = false;
        return true;
    }
    qemu_console_resize(s->con, s->frame_width, s->frame_height);
    surface = qemu_console_surface(s->con);
    for (y = 0; y < s->frame_height; y++) {
        uint8_t *dst = surface_data(surface) + (size_t)y * surface_stride(surface);
        const uint8_t *src = s->frame + (size_t)y * s->frame_width * 4;
        for (x = 0; x < s->frame_width; x++, src += 4, dst += 4) {
            stl_he_p(dst, (uint32_t)src[0] << 16 | (uint32_t)src[1] << 8 | src[2]);
        }
    }
    qemu_console_update(s->con, 0, 0, s->frame_width, s->frame_height);
    s->dirty = false;
    return true;
}

static const GraphicHwOps dpu_graphic_ops = {
    .invalidate = dpu_invalidate,
    .gfx_update = dpu_update,
};

static bool dpu_migration_allowed(void *opaque, Error **errp)
{
    QcomDpuLinearState *s = opaque;
    if (s->enabled_reference) {
        error_setg(errp, "DPU linear video: enabled-profile migration and snapshots "
                   "are unsupported; scanout, IRQ and frame phase must not be discarded");
        return false;
    }
    return true;
}

static bool dpu_migration_needed(void *opaque)
{
    return ((QcomDpuLinearState *)opaque)->enabled_reference;
}

static const VMStateDescription vmstate_dpu = {
    .name = TYPE_QCOM_DPU_LINEAR,
    .version_id = 1,
    .minimum_version_id = 1,
    .needed = dpu_migration_needed,
    .pre_save_errp = dpu_migration_allowed,
    .pre_load_errp = dpu_migration_allowed,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(profile, QcomDpuLinearState),
        VMSTATE_UINT32_EQUAL(identity, QcomDpuLinearState),
        VMSTATE_END_OF_LIST()
    },
};

static void dpu_reset_enter(Object *obj, ResetType type)
{
    QcomDpuLinearState *s = QCOM_DPU_LINEAR(obj);
    s->ready = false;
    timer_del(s->timer);
    s->frame_period = 0;
    qcom_dpu_linear_reset(&s->core);
    g_clear_pointer(&s->frame, g_free);
    s->frame_width = s->frame_height = 0;
    s->dirty = true;
    s->frames_rendered = s->underruns = s->dma_bytes = s->dma_faults = 0;
    dpu_irq(s);
}

static void dpu_reset_hold(Object *obj, ResetType type)
{
    QcomDpuLinearState *s = QCOM_DPU_LINEAR(obj);
    s->ready = true;
    dpu_irq(s);
    dpu_schedule(s, true);
}

static void dpu_realize(DeviceState *dev, Error **errp)
{
    QcomDpuLinearState *s = QCOM_DPU_LINEAR(dev);
    Error *local_err = NULL;
    unsigned i;

    s->profile = (s->enabled_reference ? 1u : 0u) |
                 (s->dsc_reference ? 2u : 0u);
    s->identity = s->dsc_reference ? 0x44505632u : 0x44505631u;
    if (s->dsc_reference && !s->enabled_reference) {
        error_setg(errp, TYPE_QCOM_DPU_LINEAR
                   " dsc-reference requires enabled-reference=on");
        return;
    }
    qcom_dpu_linear_set_dsc(&s->core, s->dsc_reference);
    if (!s->enabled_reference) {
        s->ready = true;
        return;
    }
    if (!s->dma_mr || !s->power_provider || !s->irq_parent) {
        error_setg(errp, TYPE_QCOM_DPU_LINEAR " requires SID DMA, MDSS power and IRQ parent links");
        return;
    }
    if (!object_property_get_bool(OBJECT(s->irq_parent), "enabled-reference", &local_err)) {
        if (local_err) {
            error_propagate(errp, local_err);
        } else {
            error_setg(errp, "DPU linear video requires the enabled MDSS IRQ aggregator");
        }
        return;
    }
    for (i = 0; i < 4; i++) {
        if (!clock_has_source(s->input[i])) {
            error_setg(errp, TYPE_QCOM_DPU_LINEAR " requires connected %s", clocks[i]);
            return;
        }
    }
    if (!qcom_mdss_gdsc_bind_dpu_reference(s->power_provider, errp)) {
        return;
    }
    dpu_migration_allowed(s, &s->migration_blocker);
    if (migrate_add_blocker(&s->migration_blocker, errp) < 0) { return; }
    if (s->dsc_reference) {
        s->dsc_windows = g_new0(DpuWindow, qcom_dpu_dsc_window_count);
        for (i = 0; i < qcom_dpu_dsc_window_count; i++) {
            DpuWindow *w = &s->dsc_windows[i];
            g_autofree char *name = g_strdup_printf(
                TYPE_QCOM_DPU_LINEAR ".dsc.%05x", qcom_dpu_dsc_windows[i].offset);
            w->state = s;
            w->offset = qcom_dpu_dsc_windows[i].offset;
            memory_region_init_io(&w->mmio, OBJECT(s), &dpu_ops, w, name,
                                  qcom_dpu_dsc_windows[i].size);
            memory_region_add_subregion(&s->container, w->offset - 0x1000,
                                        &w->mmio);
        }
        s->dsc_windows_mapped = true;
    }
    address_space_init(&s->dma, s->dma_mr, TYPE_QCOM_DPU_LINEAR ".sid-820");
    s->dma_initialized = true;
    s->con = qemu_graphic_console_create(dev, 0, &dpu_graphic_ops, s);
    s->ready = true;
    dpu_irq(s);
}

static void dpu_unrealize(DeviceState *dev)
{
    QcomDpuLinearState *s = QCOM_DPU_LINEAR(dev);
    s->ready = false;
    timer_del(s->timer);
    if (s->con) { qemu_graphic_console_close(s->con); s->con = NULL; }
    if (s->dma_initialized) { address_space_destroy(&s->dma); s->dma_initialized = false; }
    if (s->migration_blocker) { migrate_del_blocker(&s->migration_blocker); }
    g_clear_pointer(&s->frame, g_free);
}

static char *dpu_last_error(Object *obj, Error **errp)
{
    return g_strdup(QCOM_DPU_LINEAR(obj)->core.error);
}

static void dpu_bool_prop(Object *obj, Visitor *v, const char *name,
                          void *opaque, Error **errp)
{
    QcomDpuLinearState *s = QCOM_DPU_LINEAR(obj);
    bool value;

    switch ((uintptr_t)opaque) {
    case 0: value = s->frame != NULL; break;
    case 1: value = s->layout.dsc_active; break;
    case 2: value = false; break; /* dsc-bitstream-encoded non-claim */
    default: g_assert_not_reached();
    }
    visit_type_bool(v, name, &value, errp);
}

static void dpu_dsc_uint_prop(Object *obj, Visitor *v, const char *name,
                              void *opaque, Error **errp)
{
    QcomDpuLinearState *s = QCOM_DPU_LINEAR(obj);
    uint64_t value;

    switch ((uintptr_t)opaque) {
    case 0: value = s->layout.dsc_slice_width; break;
    case 1: value = s->layout.dsc_slice_height; break;
    case 2: value = s->layout.dsc_bpp_x16; break;
    case 3: value = s->layout.dsc_chunk_size; break;
    default: g_assert_not_reached();
    }
    visit_type_uint64(v, name, &value, errp);
}

static void dpu_init(Object *obj)
{
    QcomDpuLinearState *s = QCOM_DPU_LINEAR(obj);
    DeviceState *dev = DEVICE(obj);
    size_t i;

    s->identity = 0x44505631; /* DPV1: bounded programmed video stream */
    s->timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, dpu_tick, s);
    for (i = 0; i < 4; i++) {
        s->input[i] = qdev_init_clock_in(dev, clocks[i], dpu_clock_changed, s, ClockUpdate);
    }
    memory_region_init(&s->container, obj, TYPE_QCOM_DPU_LINEAR ".mdp", 0x8f000);
    s->windows = g_new0(DpuWindow, qcom_dpu_linear_window_count);
    for (i = 0; i < qcom_dpu_linear_window_count; i++) {
        DpuWindow *w = &s->windows[i];
        g_autofree char *name = g_strdup_printf(TYPE_QCOM_DPU_LINEAR ".%05x",
                                               qcom_dpu_linear_windows[i].offset);
        w->state = s;
        w->offset = qcom_dpu_linear_windows[i].offset;
        memory_region_init_io(&w->mmio, obj, &dpu_ops, w, name,
                              qcom_dpu_linear_windows[i].size);
        if (!w->offset) {
            sysbus_init_mmio(SYS_BUS_DEVICE(dev), &w->mmio);
        } else {
            memory_region_add_subregion(&s->container, w->offset - 0x1000, &w->mmio);
        }
    }
    sysbus_init_mmio(SYS_BUS_DEVICE(dev), &s->container);
    memory_region_init_io(&s->vbif_mmio, obj, &dpu_vbif_ops, s,
                          TYPE_QCOM_DPU_LINEAR ".vbif", QCOM_DPU_VBIF_SIZE);
    sysbus_init_mmio(SYS_BUS_DEVICE(dev), &s->vbif_mmio);
    sysbus_init_irq(SYS_BUS_DEVICE(dev), &s->irq);
    qdev_init_gpio_in_named(dev, dpu_power_known, "power-known", 1);
    qdev_init_gpio_in_named(dev, dpu_power_on, "power-on", 1);
    object_property_add_uint64_ptr(obj, "frames-rendered", &s->frames_rendered,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "underruns", &s->underruns,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "successful-dma-bytes", &s->dma_bytes,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "dma-faults", &s->dma_faults,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint32_ptr(obj, "frame-width", &s->frame_width,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint32_ptr(obj, "frame-height", &s->frame_height,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_str(obj, "last-error", dpu_last_error, NULL);
    object_property_add(obj, "has-complete-frame", "bool", dpu_bool_prop,
                         NULL, NULL, (void *)(uintptr_t)0);
    object_property_add(obj, "dsc-active", "bool", dpu_bool_prop,
                         NULL, NULL, (void *)(uintptr_t)1);
    object_property_add(obj, "dsc-bitstream-encoded", "bool", dpu_bool_prop,
                         NULL, NULL, (void *)(uintptr_t)2);
    object_property_add(obj, "dsc-slice-width", "uint64", dpu_dsc_uint_prop,
                         NULL, NULL, (void *)(uintptr_t)0);
    object_property_add(obj, "dsc-slice-height", "uint64", dpu_dsc_uint_prop,
                         NULL, NULL, (void *)(uintptr_t)1);
    object_property_add(obj, "dsc-bpp-x16", "uint64", dpu_dsc_uint_prop,
                         NULL, NULL, (void *)(uintptr_t)2);
    object_property_add(obj, "dsc-chunk-size", "uint64", dpu_dsc_uint_prop,
                         NULL, NULL, (void *)(uintptr_t)3);
}

static void dpu_finalize(Object *obj)
{
    QcomDpuLinearState *s = QCOM_DPU_LINEAR(obj);
    size_t i;
    timer_free(s->timer);
    if (s->dsc_windows_mapped) {
        for (i = 0; i < qcom_dpu_dsc_window_count; i++) {
            memory_region_del_subregion(&s->container, &s->dsc_windows[i].mmio);
            object_unparent(OBJECT(&s->dsc_windows[i].mmio));
        }
        g_clear_pointer(&s->dsc_windows, g_free);
        s->dsc_windows_mapped = false;
    }
    for (i = 0; i < qcom_dpu_linear_window_count; i++) {
        if (s->windows[i].offset) {
            memory_region_del_subregion(&s->container, &s->windows[i].mmio);
        }
        object_unparent(OBJECT(&s->windows[i].mmio));
    }
    g_free(s->windows);
}

static const Property dpu_properties[] = {
    DEFINE_PROP_BOOL("enabled-reference", QcomDpuLinearState, enabled_reference, false),
    DEFINE_PROP_BOOL("dsc-reference", QcomDpuLinearState, dsc_reference, false),
    DEFINE_PROP_LINK("dma", QcomDpuLinearState, dma_mr, TYPE_MEMORY_REGION, MemoryRegion *),
    DEFINE_PROP_LINK("mdss-provider", QcomDpuLinearState, power_provider, TYPE_DEVICE, DeviceState *),
    DEFINE_PROP_LINK("irq-parent", QcomDpuLinearState, irq_parent, TYPE_DEVICE, DeviceState *),
};

static void dpu_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);
    ResettableClass *rc = RESETTABLE_CLASS(klass);
    dc->desc = "SM8250 programmed linear DPU video stream (no DSC or DSI panel)";
    dc->realize = dpu_realize;
    dc->unrealize = dpu_unrealize;
    dc->vmsd = &vmstate_dpu;
    dc->user_creatable = false;
    set_bit(DEVICE_CATEGORY_DISPLAY, dc->categories);
    device_class_set_props(dc, dpu_properties);
    rc->phases.enter = dpu_reset_enter;
    rc->phases.hold = dpu_reset_hold;
}

static const TypeInfo dpu_info = {
    .name = TYPE_QCOM_DPU_LINEAR,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(QcomDpuLinearState),
    .instance_init = dpu_init,
    .instance_finalize = dpu_finalize,
    .class_init = dpu_class_init,
};

static void dpu_register_types(void)
{
    type_register_static(&dpu_info);
}
type_init(dpu_register_types)
