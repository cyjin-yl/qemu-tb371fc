/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Bounded SM8250 MDSS UBWC configuration reference.
 * Linux v6.12.114 drivers/gpu/drm/msm/msm_mdss.c and the SM8250 DT supply
 * the three configuration writes and the child interrupt summary layout.
 * The masks below delimit source-used fields, not measured silicon masks.
 * Reset-to-zero and register access gating are explicit reference policies.
 * No DPU version, AXI frequency, decoder, frame, DMA or completion is modeled.
 */
#include "qemu/osdep.h"
#include "hw/misc/qcom-sm8250-mdss-ubwc.h"
#include "hw/misc/qcom-mdss-gdsc.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-clock.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/resettable.h"
#include "migration/vmstate.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "qemu/error-report.h"
#include "qemu/log.h"
#include "qemu/module.h"

#define UBWC_CONFIG_WORDS 3
#define UBWC_WINDOWS 4
#define UBWC_INPUT_CLOCKS 2
#define UBWC_CHILD_IRQS 4
#define UBWC_REFERENCE_ID 0x4d554231 /* MUB1 */
#define MDSS_HW_VERSION 0x000
#define MDSS_HW_VERSION_SM8250 0x60000000u
#define MDSS_HW_INTR_STATUS 0x010

typedef struct MdssUbwcConfig {
    uint32_t offset;
    uint32_t mask;
    uint32_t value;
} MdssUbwcConfig;

typedef struct MdssUbwcWindow {
    QcomSm8250MdssUbwcState *state;
    unsigned index;
} MdssUbwcWindow;

struct QcomSm8250MdssUbwcState {
    SysBusDevice parent_obj;
    MemoryRegion container;
    MemoryRegion mmio[UBWC_WINDOWS];
    MemoryRegion hw_version_mmio;
    MdssUbwcWindow window[UBWC_WINDOWS];
    MdssUbwcWindow hw_version_window;
    Clock *input[UBWC_INPUT_CLOCKS];
    DeviceState *mdss_provider;
    qemu_irq irq;
    bool enabled_reference;
    bool hw_version_reference;
    bool hw_version_seen;
    bool ready;

    uint32_t enabled_profile;
    uint32_t reference_identity;
    uint32_t configuration_words;
    uint32_t mapped_bytes;
    uint32_t irq_mask;
    uint64_t physical_base;
    MdssUbwcConfig config[UBWC_CONFIG_WORDS];
    uint8_t power_known;
    uint8_t power_on;
    uint8_t child_level[UBWC_CHILD_IRQS];
};

static const uint32_t ubwc_offsets[UBWC_CONFIG_WORDS] = {
    0x144, 0x150, 0x154,
};
static const uint32_t ubwc_masks[UBWC_CONFIG_WORDS] = {
    0x107f, 0x3, 0x1,
};
static const unsigned ubwc_irq_bits[UBWC_CHILD_IRQS] = { 0, 4, 5, 12 };
static const char *const ubwc_clock_names[UBWC_INPUT_CLOCKS] = {
    "iface", "core",
};

static uint32_t ubwc_child_status(QcomSm8250MdssUbwcState *s)
{
    uint32_t value = 0;
    unsigned i;

    for (i = 0; i < UBWC_CHILD_IRQS; i++) {
        value |= (uint32_t)s->child_level[i] << ubwc_irq_bits[i];
    }
    return value;
}

static bool ubwc_powered(QcomSm8250MdssUbwcState *s)
{
    return s->ready && s->enabled_reference && s->power_known && s->power_on;
}

static bool ubwc_accessible(QcomSm8250MdssUbwcState *s)
{
    return ubwc_powered(s) && clock_get(s->input[0]) && clock_get(s->input[1]);
}

static bool ubwc_irq_level(QcomSm8250MdssUbwcState *s)
{
    return ubwc_powered(s) && ubwc_child_status(s);
}

static void ubwc_publish(QcomSm8250MdssUbwcState *s)
{
    qemu_set_irq(s->irq, ubwc_irq_level(s));
}

static void ubwc_power_known(void *opaque, int index, int level)
{
    QcomSm8250MdssUbwcState *s = opaque;

    s->power_known = !!level;
    ubwc_publish(s);
}

static void ubwc_power_on(void *opaque, int index, int level)
{
    QcomSm8250MdssUbwcState *s = opaque;

    s->power_on = !!level;
    ubwc_publish(s);
}

static void ubwc_child_irq(void *opaque, int index, int level)
{
    QcomSm8250MdssUbwcState *s = opaque;

    s->child_level[index] = !!level;
    ubwc_publish(s);
}

static MemTxResult ubwc_reject(MdssUbwcWindow *w, hwaddr address,
                               unsigned size, bool write, uint64_t value,
                               const char *reason)
{
    hwaddr offset = w->index == UBWC_WINDOWS ? MDSS_HW_VERSION :
                    w->index ? ubwc_offsets[w->index - 1] : MDSS_HW_INTR_STATUS;

    qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_SM8250_MDSS_UBWC
                  ": rejected %s offset=0x%" HWADDR_PRIx
                  " size=%u value=0x%" PRIx64 " reason=%s\n",
                  write ? "write" : "read", offset + address,
                  size, value, reason);
    return MEMTX_ERROR;
}

static const char *ubwc_access_error(QcomSm8250MdssUbwcState *s,
                                     hwaddr address, unsigned size)
{
    if (!s->enabled_reference) {
        return "reference-disabled";
    }
    if (address || size != 4) {
        return "access-shape";
    }
    if (!s->ready || !s->power_known) {
        return "power-unknown";
    }
    if (!s->power_on) {
        return "power-off";
    }
    if (!clock_get(s->input[0]) || !clock_get(s->input[1])) {
        return "clock-off";
    }
    return NULL;
}

static MemTxResult ubwc_read(void *opaque, hwaddr address, uint64_t *value,
                             unsigned size, MemTxAttrs attrs)
{
    MdssUbwcWindow *w = opaque;
    QcomSm8250MdssUbwcState *s = w->state;
    const char *reason = ubwc_access_error(s, address, size);

    *value = 0;
    if (reason) {
        return ubwc_reject(w, address, size, false, 0, reason);
    }
    if (w->index == UBWC_WINDOWS) {
        *value = MDSS_HW_VERSION_SM8250;
    } else {
        *value = w->index ? s->config[w->index - 1].value : ubwc_child_status(s);
    }
    return MEMTX_OK;
}

static MemTxResult ubwc_write(void *opaque, hwaddr address, uint64_t value,
                              unsigned size, MemTxAttrs attrs)
{
    MdssUbwcWindow *w = opaque;
    QcomSm8250MdssUbwcState *s = w->state;
    const char *reason = ubwc_access_error(s, address, size);

    if (reason) {
        return ubwc_reject(w, address, size, true, value, reason);
    }
    if (!w->index || w->index == UBWC_WINDOWS) {
        return ubwc_reject(w, address, size, true, value, "read-only");
    }
    if (value & ~((uint64_t)s->config[w->index - 1].mask)) {
        return ubwc_reject(w, address, size, true, value, "unsupported-bits");
    }
    s->config[w->index - 1].value = value;
    return MEMTX_OK;
}

static const MemoryRegionOps ubwc_ops = {
    .read_with_attrs = ubwc_read,
    .write_with_attrs = ubwc_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    /* Reject the original width in the callback, without low-word writes. */
    .valid = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
    .impl = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
};

static void ubwc_reset_enter(Object *obj, ResetType type)
{
    QcomSm8250MdssUbwcState *s = QCOM_SM8250_MDSS_UBWC(obj);
    unsigned i;

    s->ready = false;
    ubwc_publish(s);
    for (i = 0; i < UBWC_CONFIG_WORDS; i++) {
        s->config[i].value = 0;
    }
    /* All input levels and clocks belong to their suppliers, not this reset. */
}

static void ubwc_reset_hold(Object *obj, ResetType type)
{
    QcomSm8250MdssUbwcState *s = QCOM_SM8250_MDSS_UBWC(obj);

    s->ready = true;
    ubwc_publish(s);
}

static int ubwc_pre_load(void *opaque)
{
    QcomSm8250MdssUbwcState *s = opaque;

    s->ready = false;
    s->hw_version_seen = false;
    ubwc_publish(s);
    return 0;
}

static bool ubwc_provider_matches(QcomSm8250MdssUbwcState *s)
{
    Error *err = NULL;
    bool known, powered;

    if (!s->mdss_provider) {
        return false;
    }
    known = object_property_get_bool(OBJECT(s->mdss_provider),
                                     "domain0.state-known", &err);
    if (err) {
        error_free(err);
        return false;
    }
    powered = object_property_get_bool(OBJECT(s->mdss_provider),
                                       "domain0.powered", &err);
    if (err) {
        error_free(err);
        return false;
    }
    return s->power_known == known && s->power_on == (known && powered);
}

static int ubwc_bad_state(const char *what)
{
    error_report(TYPE_QCOM_SM8250_MDSS_UBWC ": invalid migrated %s", what);
    return -EINVAL;
}

static int ubwc_post_load(void *opaque, int version_id)
{
    QcomSm8250MdssUbwcState *s = opaque;
    unsigned i;

    if (s->hw_version_reference != s->hw_version_seen) {
        return ubwc_bad_state("hw-version-reference");
    }
    if (s->power_known > 1 || s->power_on > 1 ||
        (s->enabled_reference && !ubwc_provider_matches(s))) {
        return ubwc_bad_state("MDSS provider");
    }
    for (i = 0; i < UBWC_INPUT_CLOCKS; i++) {
        Clock *c = s->input[i];

        if (c->multiplier != 1 || c->divider != 1 ||
            (clock_has_source(c) ? clock_get(c) != clock_get(c->source) :
                                  s->enabled_reference || clock_get(c))) {
            return ubwc_bad_state("DISPCC input");
        }
    }
    for (i = 0; i < UBWC_CONFIG_WORDS; i++) {
        if ((s->config[i].value & ~s->config[i].mask) ||
            (!s->enabled_reference && s->config[i].value)) {
            return ubwc_bad_state("configuration");
        }
    }
    for (i = 0; i < UBWC_CHILD_IRQS; i++) {
        if (s->child_level[i] > 1) {
            return ubwc_bad_state("child level");
        }
    }
    s->ready = true;
    ubwc_publish(s);
    return 0;
}

static const VMStateDescription vmstate_ubwc_config = {
    .name = TYPE_QCOM_SM8250_MDSS_UBWC "/configuration",
    .version_id = 1,
    .minimum_version_id = 1,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(offset, MdssUbwcConfig),
        VMSTATE_UINT32_EQUAL(mask, MdssUbwcConfig),
        VMSTATE_UINT32(value, MdssUbwcConfig),
        VMSTATE_END_OF_LIST()
    },
};

static bool ubwc_hw_version_needed(void *opaque)
{
    return QCOM_SM8250_MDSS_UBWC(opaque)->hw_version_reference;
}

static int ubwc_hw_version_post_load(void *opaque, int version_id)
{
    QCOM_SM8250_MDSS_UBWC(opaque)->hw_version_seen = true;
    return 0;
}

static const VMStateDescription vmstate_ubwc_hw_version = {
    .name = TYPE_QCOM_SM8250_MDSS_UBWC "/hw-version",
    .version_id = 1,
    .minimum_version_id = 1,
    .needed = ubwc_hw_version_needed,
    .post_load = ubwc_hw_version_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_END_OF_LIST()
    },
};

static const VMStateDescription vmstate_ubwc = {
    .name = TYPE_QCOM_SM8250_MDSS_UBWC,
    .version_id = 1,
    .minimum_version_id = 1,
    .pre_load = ubwc_pre_load,
    .post_load = ubwc_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(enabled_profile, QcomSm8250MdssUbwcState),
        VMSTATE_UINT32_EQUAL(reference_identity, QcomSm8250MdssUbwcState),
        VMSTATE_UINT32_EQUAL(configuration_words, QcomSm8250MdssUbwcState),
        VMSTATE_UINT32_EQUAL(mapped_bytes, QcomSm8250MdssUbwcState),
        VMSTATE_UINT32_EQUAL(irq_mask, QcomSm8250MdssUbwcState),
        VMSTATE_UINT64_EQUAL(physical_base, QcomSm8250MdssUbwcState),
        VMSTATE_STRUCT_ARRAY(config, QcomSm8250MdssUbwcState,
                             UBWC_CONFIG_WORDS, 0, vmstate_ubwc_config,
                             MdssUbwcConfig),
        VMSTATE_UINT8(power_known, QcomSm8250MdssUbwcState),
        VMSTATE_UINT8(power_on, QcomSm8250MdssUbwcState),
        VMSTATE_UINT8_ARRAY(child_level, QcomSm8250MdssUbwcState,
                            UBWC_CHILD_IRQS),
        VMSTATE_ARRAY_CLOCK(input, QcomSm8250MdssUbwcState, UBWC_INPUT_CLOCKS),
        VMSTATE_END_OF_LIST()
    },
    .subsections = (const VMStateDescription * const []) {
        &vmstate_ubwc_hw_version,
        NULL
    },
};

static void ubwc_bool_get(Object *obj, Visitor *v, const char *name,
                           void *opaque, Error **errp)
{
    bool value = *(uint8_t *)opaque;

    visit_type_bool(v, name, &value, errp);
}

static void ubwc_status_get(Object *obj, Visitor *v, const char *name,
                             void *opaque, Error **errp)
{
    QcomSm8250MdssUbwcState *s = QCOM_SM8250_MDSS_UBWC(obj);
    bool value;

    switch (GPOINTER_TO_UINT(opaque)) {
    case 0: value = ubwc_accessible(s); break;
    case 1: value = ubwc_irq_level(s); break;
    case 2:
        value = s->enabled_reference && s->config[0].value == 0x103e &&
                s->config[1].value == 2 && s->config[2].value == 1;
        break;
    default: g_assert_not_reached();
    }
    visit_type_bool(v, name, &value, errp);
}

static void ubwc_irq_status_get(Object *obj, Visitor *v, const char *name,
                                 void *opaque, Error **errp)
{
    uint32_t value = ubwc_child_status(QCOM_SM8250_MDSS_UBWC(obj));

    visit_type_uint32(v, name, &value, errp);
}

static void ubwc_clock_get(Object *obj, Visitor *v, const char *name,
                            void *opaque, Error **errp)
{
    QcomSm8250MdssUbwcState *s = QCOM_SM8250_MDSS_UBWC(obj);
    uint64_t value = clock_get(s->input[GPOINTER_TO_UINT(opaque)]);

    visit_type_uint64(v, name, &value, errp);
}

static void ubwc_realize(DeviceState *dev, Error **errp)
{
    QcomSm8250MdssUbwcState *s = QCOM_SM8250_MDSS_UBWC(dev);

    if (s->hw_version_reference && !s->enabled_reference) {
        error_setg(errp, TYPE_QCOM_SM8250_MDSS_UBWC
                   ": hw-version-reference requires enabled-reference=on");
        return;
    }
    if (s->enabled_reference && (!s->mdss_provider ||
        !clock_has_source(s->input[0]) || !clock_has_source(s->input[1]))) {
        error_setg(errp, TYPE_QCOM_SM8250_MDSS_UBWC
                   " requires MDSS GDSC and connected DISPCC inputs");
        return;
    }
    if (s->hw_version_reference) {
        s->hw_version_window.state = s;
        s->hw_version_window.index = UBWC_WINDOWS;
        memory_region_init_io(&s->hw_version_mmio, OBJECT(dev), &ubwc_ops,
                              &s->hw_version_window,
                              TYPE_QCOM_SM8250_MDSS_UBWC ".000", 4);
        memory_region_add_subregion(&s->container, MDSS_HW_VERSION,
                                    &s->hw_version_mmio);
        s->mapped_bytes = (UBWC_WINDOWS + 1) * 4;
    }
    s->enabled_profile = s->enabled_reference;
    s->ready = true;
    ubwc_publish(s);
}

static void ubwc_init(Object *obj)
{
    QcomSm8250MdssUbwcState *s = QCOM_SM8250_MDSS_UBWC(obj);
    DeviceState *dev = DEVICE(obj);
    static const char *const metadata[] = {
        "enabled-profile", "reference-identity", "configuration-words",
        "mapped-bytes", "irq-mask",
    };
    uint32_t *values[] = {
        &s->enabled_profile, &s->reference_identity, &s->configuration_words,
        &s->mapped_bytes, &s->irq_mask,
    };
    static const uint32_t initial[] = {
        0, UBWC_REFERENCE_ID, UBWC_CONFIG_WORDS, UBWC_WINDOWS * 4, 0x1031,
    };
    static const char *const statuses[] = {
        "register-accessible", "irq-level", "configuration-matches-sm8250",
    };
    unsigned i;

    s->physical_base = MDSS_UBWC_PHYSICAL_BASE;
    object_property_add_uint64_ptr(obj, "physical-base", &s->physical_base,
                                   OBJ_PROP_FLAG_READ);
    for (i = 0; i < ARRAY_SIZE(values); i++) {
        *values[i] = initial[i];
        object_property_add_uint32_ptr(obj, metadata[i], values[i],
                                       OBJ_PROP_FLAG_READ);
    }
    for (i = 0; i < UBWC_CONFIG_WORDS; i++) {
        g_autofree char *name = g_strdup_printf("reg.%03x", ubwc_offsets[i]);

        s->config[i].offset = ubwc_offsets[i];
        s->config[i].mask = ubwc_masks[i];
        object_property_add_uint32_ptr(obj, name, &s->config[i].value,
                                       OBJ_PROP_FLAG_READ);
    }
    memory_region_init(&s->container, obj, TYPE_QCOM_SM8250_MDSS_UBWC,
                        MDSS_UBWC_RESOURCE_BYTES);
    sysbus_init_mmio(SYS_BUS_DEVICE(s), &s->container);
    sysbus_init_irq(SYS_BUS_DEVICE(s), &s->irq);
    for (i = 0; i < UBWC_WINDOWS; i++) {
        unsigned offset = i ? ubwc_offsets[i - 1] : MDSS_HW_INTR_STATUS;
        g_autofree char *name = g_strdup_printf(TYPE_QCOM_SM8250_MDSS_UBWC
                                               ".%03x", offset);

        s->window[i].state = s;
        s->window[i].index = i;
        memory_region_init_io(&s->mmio[i], obj, &ubwc_ops, &s->window[i], name, 4);
        memory_region_add_subregion(&s->container, offset, &s->mmio[i]);
    }
    for (i = 0; i < UBWC_INPUT_CLOCKS; i++) {
        g_autofree char *name = g_strdup_printf("input.%s.period",
                                               ubwc_clock_names[i]);

        s->input[i] = qdev_init_clock_in(dev, ubwc_clock_names[i], NULL,
                                        NULL, 0);
        object_property_add(obj, name, "uint64", ubwc_clock_get, NULL, NULL,
                            GUINT_TO_POINTER(i));
    }
    object_property_add(obj, "power-known", "bool", ubwc_bool_get,
                        NULL, NULL, &s->power_known);
    object_property_add(obj, "power-on", "bool", ubwc_bool_get,
                        NULL, NULL, &s->power_on);
    object_property_add(obj, "child-level-bits", "uint32", ubwc_irq_status_get,
                        NULL, NULL, NULL);
    for (i = 0; i < ARRAY_SIZE(statuses); i++) {
        object_property_add(obj, statuses[i], "bool", ubwc_status_get,
                            NULL, NULL, GUINT_TO_POINTER(i));
    }
    qdev_init_gpio_in_named(dev, ubwc_power_known, "power-known", 1);
    qdev_init_gpio_in_named(dev, ubwc_power_on, "power-on", 1);
    qdev_init_gpio_in_named(dev, ubwc_child_irq, "child-irq", UBWC_CHILD_IRQS);
}

static const Property ubwc_properties[] = {
    DEFINE_PROP_BOOL("enabled-reference", QcomSm8250MdssUbwcState,
                     enabled_reference, false),
    DEFINE_PROP_BOOL("hw-version-reference", QcomSm8250MdssUbwcState,
                     hw_version_reference, false),
    DEFINE_PROP_LINK("mdss-provider", QcomSm8250MdssUbwcState,
                     mdss_provider, TYPE_QCOM_MDSS_GDSC, DeviceState *),
};

static void ubwc_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);
    ResettableClass *rc = RESETTABLE_CLASS(klass);

    dc->desc = "SM8250 MDSS UBWC configuration and child IRQ reference";
    dc->realize = ubwc_realize;
    dc->vmsd = &vmstate_ubwc;
    device_class_set_props(dc, ubwc_properties);
    rc->phases.enter = ubwc_reset_enter;
    rc->phases.hold = ubwc_reset_hold;
}

static const TypeInfo ubwc_info = {
    .name = TYPE_QCOM_SM8250_MDSS_UBWC,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(QcomSm8250MdssUbwcState),
    .instance_init = ubwc_init,
    .class_init = ubwc_class_init,
};

static void ubwc_register_types(void)
{
    type_register_static(&ubwc_info);
}
type_init(ubwc_register_types)
