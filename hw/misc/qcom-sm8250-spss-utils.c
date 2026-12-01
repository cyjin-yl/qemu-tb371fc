/*
 * SM8250 SPSS utilities: explicit emulation without a Secure Processor.
 * SPDX-License-Identifier: GPL-2.0-only
 *
 * Contract: Lenovo kernel 9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1,
 * drivers/soc/qcom/spss_utils.c and the matching Kona DT. The original
 * production Image independently contains the same no-SPU emulation branch.
 *
 * The three fuse words below are synthetic zero-valued reference inputs.
 * They are not a physical fuse capture, OEM identity, key mode or IAR state.
 * TCSR_SOC_EMULATION_TYPE=1, with bit 2 clear, overrides the temporary fuse
 * selection with SPSS_FW_TYPE_NONE ("nospss") in the unmodified driver.
 *
 * Only the four probe words exist. There is no SPU, PAS/authentication,
 * firmware execution, CMAC, ready event, IRQ, clock, timer or debug-register
 * interpretation. The independent SPSS interrupt-mask device is unchanged.
 */
#include "qemu/osdep.h"
#include "hw/misc/qcom-sm8250-spss-utils.h"
#include "hw/core/qdev-properties.h"
#include "migration/vmstate.h"
#include "qapi/visitor.h"
#include "qemu/error-report.h"
#include "qemu/log.h"
#include "qemu/module.h"

#define SPSS_UTILS_REFERENCE_ID UINT32_C(0x53505531)
#define SPSS_UTILS_VMSTATE_BYTES 64

static const uint64_t reference_bases[QCOM_SPSS_UTILS_REGISTERS] = {
    QCOM_SPSS_UTILS_MODE_BASE,
    QCOM_SPSS_UTILS_IAR_ENABLE_BASE,
    QCOM_SPSS_UTILS_IAR_STATE_BASE,
    QCOM_SPSS_UTILS_EMULATION_BASE,
};

static const uint32_t reference_values[QCOM_SPSS_UTILS_REGISTERS] = {
    0, 0, 0, 1,
};

typedef struct SpssUtilsBank {
    MemoryRegion memory;
    QcomSm8250SpssUtilsState *s;
    unsigned index;
} SpssUtilsBank;

struct QcomSm8250SpssUtilsState {
    SysBusDevice parent_obj;
    SpssUtilsBank bank[QCOM_SPSS_UTILS_REGISTERS];
    bool enabled_reference;

    /* VMState v1: four u32 fields, four u64 bases, four u32 values = 64 B. */
    uint32_t profile;
    uint32_t identity;
    uint32_t register_count;
    uint32_t word_bytes;
    uint64_t physical_base[QCOM_SPSS_UTILS_REGISTERS];
    uint32_t value[QCOM_SPSS_UTILS_REGISTERS];
};

static MemTxResult spss_utils_reject(SpssUtilsBank *bank, hwaddr offset,
                                   unsigned size, bool write,
                                   const char *reason)
{
    qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_SM8250_SPSS_UTILS
                  ": rejected %s word=%u offset=0x%" HWADDR_PRIx
                  " size=%u (%s)\n", write ? "write" : "read",
                  bank->index, offset, size, reason);
    return MEMTX_ERROR;
}

static MemTxResult spss_utils_read(void *opaque, hwaddr offset,
                                 uint64_t *value, unsigned size,
                                 MemTxAttrs attrs)
{
    SpssUtilsBank *bank = opaque;
    QcomSm8250SpssUtilsState *s = bank->s;

    *value = 0;
    if (!s->enabled_reference) {
        return spss_utils_reject(bank, offset, size, false,
                               "reference-disabled");
    }
    if (offset || size != QCOM_SPSS_UTILS_WORD_SIZE) {
        return spss_utils_reject(bank, offset, size, false,
                               "aligned-word-required");
    }
    *value = s->value[bank->index];
    return MEMTX_OK;
}

static MemTxResult spss_utils_write(void *opaque, hwaddr offset,
                                  uint64_t value, unsigned size,
                                  MemTxAttrs attrs)
{
    SpssUtilsBank *bank = opaque;

    return spss_utils_reject(bank, offset, size, true,
                             bank->s->enabled_reference ?
                             "read-only-reference" : "reference-disabled");
}

static const MemoryRegionOps spss_utils_ops = {
    .read_with_attrs = spss_utils_read,
    .write_with_attrs = spss_utils_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
    .impl = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
};

static int spss_utils_post_load(void *opaque, int version_id)
{
    QcomSm8250SpssUtilsState *s = opaque;

    if (s->profile != (uint32_t)s->enabled_reference ||
        s->identity != SPSS_UTILS_REFERENCE_ID ||
        s->register_count != QCOM_SPSS_UTILS_REGISTERS ||
        s->word_bytes != QCOM_SPSS_UTILS_WORD_SIZE ||
        memcmp(s->physical_base, reference_bases, sizeof(reference_bases)) ||
        memcmp(s->value, reference_values, sizeof(reference_values))) {
        error_report(TYPE_QCOM_SM8250_SPSS_UTILS
                     ": incompatible reference profile, layout or values");
        return -EINVAL;
    }
    return 0;
}

static const VMStateDescription vmstate_spss_utils = {
    .name = TYPE_QCOM_SM8250_SPSS_UTILS,
    .version_id = 1,
    .minimum_version_id = 1,
    .post_load = spss_utils_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32(profile, QcomSm8250SpssUtilsState),
        VMSTATE_UINT32(identity, QcomSm8250SpssUtilsState),
        VMSTATE_UINT32(register_count, QcomSm8250SpssUtilsState),
        VMSTATE_UINT32(word_bytes, QcomSm8250SpssUtilsState),
        VMSTATE_UINT64_ARRAY(physical_base, QcomSm8250SpssUtilsState,
                             QCOM_SPSS_UTILS_REGISTERS),
        VMSTATE_UINT32_ARRAY(value, QcomSm8250SpssUtilsState,
                             QCOM_SPSS_UTILS_REGISTERS),
        VMSTATE_END_OF_LIST()
    },
};

enum {
    PROP_PROFILE,
    PROP_IDENTITY,
    PROP_COUNT,
    PROP_WORD_BYTES,
    PROP_MAPPED_BYTES,
    PROP_VMSTATE_BYTES,
    PROP_MODE_WORD,
    PROP_IAR_ENABLE_WORD,
    PROP_IAR_STATE_WORD,
    PROP_EMULATION_WORD,
    PROP_IRQ_COUNT,
    PROP_TIMER_COUNT,
};

static void spss_utils_get_uint(Object *obj, Visitor *v, const char *name,
                               void *opaque, Error **errp)
{
    QcomSm8250SpssUtilsState *s = QCOM_SM8250_SPSS_UTILS(obj);
    uint64_t value = 0;

    switch (GPOINTER_TO_UINT(opaque)) {
    case PROP_PROFILE:
        value = s->profile;
        break;
    case PROP_IDENTITY:
        value = s->identity;
        break;
    case PROP_COUNT:
        value = s->register_count;
        break;
    case PROP_WORD_BYTES:
        value = s->word_bytes;
        break;
    case PROP_MAPPED_BYTES:
        value = QCOM_SPSS_UTILS_REGISTERS * QCOM_SPSS_UTILS_WORD_SIZE;
        break;
    case PROP_VMSTATE_BYTES:
        value = SPSS_UTILS_VMSTATE_BYTES;
        break;
    case PROP_MODE_WORD:
    case PROP_IAR_ENABLE_WORD:
    case PROP_IAR_STATE_WORD:
    case PROP_EMULATION_WORD:
        value = s->value[GPOINTER_TO_UINT(opaque) - PROP_MODE_WORD];
        break;
    case PROP_IRQ_COUNT:
    case PROP_TIMER_COUNT:
        break;
    default:
        g_assert_not_reached();
    }
    visit_type_uint64(v, name, &value, errp);
}

static void spss_utils_get_false(Object *obj, Visitor *v, const char *name,
                                void *opaque, Error **errp)
{
    bool value = false;

    visit_type_bool(v, name, &value, errp);
}

static void spss_utils_realize(DeviceState *dev, Error **errp)
{
    QcomSm8250SpssUtilsState *s = QCOM_SM8250_SPSS_UTILS(dev);

    s->profile = s->enabled_reference;
}

static void spss_utils_init(Object *obj)
{
    QcomSm8250SpssUtilsState *s = QCOM_SM8250_SPSS_UTILS(obj);
    static const char *const bank_names[] = {
        "config-mode", "iar-enable", "iar-state", "emulation-type",
    };
    static const char *const uint_names[] = {
        "enabled-profile", "reference-identity", "register-count",
        "register-bytes", "mapped-bytes", "vmstate-bytes",
        "config-mode-word", "iar-enabled-word", "iar-state-word",
        "emulation-type-word", "irq-output-count", "timer-count",
    };
    static const char *const unsupported_names[] = {
        "secure-processor-present", "physical-fuse-capture",
        "firmware-execution-modeled", "pas-modeled", "cmac-modeled",
        "ready-modeled", "debug-registers-modeled",
    };

    s->identity = SPSS_UTILS_REFERENCE_ID;
    s->register_count = QCOM_SPSS_UTILS_REGISTERS;
    s->word_bytes = QCOM_SPSS_UTILS_WORD_SIZE;
    memcpy(s->physical_base, reference_bases, sizeof(reference_bases));
    memcpy(s->value, reference_values, sizeof(reference_values));
    for (unsigned i = 0; i < QCOM_SPSS_UTILS_REGISTERS; i++) {
        g_autofree char *name =
            g_strdup_printf(TYPE_QCOM_SM8250_SPSS_UTILS ".%s", bank_names[i]);

        s->bank[i].s = s;
        s->bank[i].index = i;
        memory_region_init_io(&s->bank[i].memory, obj, &spss_utils_ops,
                              &s->bank[i], name, QCOM_SPSS_UTILS_WORD_SIZE);
        sysbus_init_mmio(SYS_BUS_DEVICE(s), &s->bank[i].memory);
    }
    for (unsigned i = 0; i < ARRAY_SIZE(uint_names); i++) {
        object_property_add(obj, uint_names[i], "uint64", spss_utils_get_uint,
                            NULL, NULL, GUINT_TO_POINTER(i));
    }
    for (unsigned i = 0; i < ARRAY_SIZE(unsupported_names); i++) {
        object_property_add(obj, unsupported_names[i], "bool",
                            spss_utils_get_false, NULL, NULL, NULL);
    }
}

static const Property spss_utils_properties[] = {
    DEFINE_PROP_BOOL("enabled-reference", QcomSm8250SpssUtilsState,
                     enabled_reference, false),
};

static void spss_utils_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);

    dc->desc = "SPSS utilities probe contract for an absent SPU emulation";
    dc->user_creatable = false;
    dc->realize = spss_utils_realize;
    dc->vmsd = &vmstate_spss_utils;
    device_class_set_props(dc, spss_utils_properties);
}

static const TypeInfo spss_utils_info = {
    .name = TYPE_QCOM_SM8250_SPSS_UTILS,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(QcomSm8250SpssUtilsState),
    .instance_init = spss_utils_init,
    .class_init = spss_utils_class_init,
};

static void spss_utils_register_types(void)
{
    type_register_static(&spss_utils_info);
}
type_init(spss_utils_register_types)
