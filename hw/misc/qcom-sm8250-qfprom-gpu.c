/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Explicit immutable GPU nvmem cells from the original SM8250 full DT.
 *
 * The original 4.19 qfprom_reg_read() performs byte reads. Its speed_bin cell
 * is the one byte
 * at 0x78419b (the guest nvmem core extracts bits 5..7); isense_slope is the
 * four little-endian bytes at 0x7845c8. No other QFPROM cell is supplied.
 * Neither value is inferred from a DT layout, a successful read, or zero.
 * Legacy enabled mode requires both complete raw values explicitly.
 *
 * Mainline word mode instead requires a complete, explicit 32-bit word at
 * 0x784198. It is mutually exclusive with both legacy values and supplies no
 * slope bytes. Neither unknown bits nor a native value are filled in here.
 * This mode has no migration or snapshot contract; legacy/off keep v1 intact.
 *
 * Two disabled-by-default decode guards preserve wide/unaligned accesses
 * for strict rejection. They do not map backing RAM or a whole fuse bank.
 * This is configuration storage, with no GPU, calibration, power or execution
 * completion. See tb371fc/docs/qfprom-gpu.md for evidence and policy limits.
 */
#include "qemu/osdep.h"
#include "hw/misc/qcom-sm8250-qfprom-gpu.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/resettable.h"
#include "migration/blocker.h"
#include "migration/vmstate.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "qemu/log.h"
#include "qemu/module.h"

struct QcomSm8250QfpromGpuState {
    SysBusDevice parent_obj;
    MemoryRegion speed_iomem;
    MemoryRegion slope_iomem;
    bool enabled;
    bool word_mode;
    char *speed_bin_byte;
    char *speed_bin_word;
    char *isense_slope_word;
    /* Immutable configuration, never writable guest state. */
    uint32_t profile;
    uint8_t speed_bin;
    uint32_t isense_slope;
    uint32_t speed_word;
    Error *migration_blocker;
    /* Word-mode diagnostics only; never part of the legacy v1 wire format. */
    uint64_t word_reads, word_rejected_reads, word_rejected_writes;
};

static bool qfprom_gpu_parse(const char *text, unsigned digits, uint32_t *value)
{
    uint32_t parsed = 0;

    if (!text || strlen(text) != digits + 2 ||
        text[0] != '0' || text[1] != 'x') {
        return false;
    }
    for (unsigned i = 2; i < digits + 2; i++) {
        unsigned digit;

        if (text[i] >= '0' && text[i] <= '9') {
            digit = text[i] - '0';
        } else if (text[i] >= 'a' && text[i] <= 'f') {
            digit = text[i] - 'a' + 10;
        } else {
            return false;
        }
        parsed = (parsed << 4) | digit;
    }
    *value = parsed;
    return true;
}

static void qfprom_gpu_count(uint64_t *value)
{
    if (*value != UINT64_MAX) {
        ++*value;
    }
}

static MemTxResult qfprom_gpu_reject(QcomSm8250QfpromGpuState *s,
                                    const char *cell, hwaddr offset,
                                    unsigned size, bool write)
{
    if (s->word_mode) {
        qfprom_gpu_count(write ? &s->word_rejected_writes :
                                &s->word_rejected_reads);
    }
    qemu_log_mask(LOG_UNIMP | LOG_GUEST_ERROR,
                  TYPE_QCOM_SM8250_QFPROM_GPU
                  ": rejected %s cell=%s offset=0x%" HWADDR_PRIx " size=%u\n",
                  write ? "write" : "read", cell, offset, size);
    return MEMTX_ERROR;
}

static MemTxResult qfprom_gpu_speed_read(void *opaque, hwaddr offset,
                                        uint64_t *value, unsigned size,
                                        MemTxAttrs attrs)
{
    QcomSm8250QfpromGpuState *s = opaque;

    *value = 0;
    if (s->word_mode) {
        if (!s->enabled || size != 4 ||
            offset != QCOM_QFPROM_GPU_SPEED_WORD_OFFSET) {
            return qfprom_gpu_reject(s, "speed-bin-word", offset, size, false);
        }
        *value = s->speed_word;
        qfprom_gpu_count(&s->word_reads);
        return MEMTX_OK;
    }
    if (!s->enabled || size != 1 || offset != QCOM_QFPROM_GPU_SPEED_OFFSET) {
        return qfprom_gpu_reject(s, "speed-bin", offset, size, false);
    }
    *value = s->speed_bin;
    return MEMTX_OK;
}

static MemTxResult qfprom_gpu_speed_write(void *opaque, hwaddr offset,
                                         uint64_t value, unsigned size,
                                         MemTxAttrs attrs)
{
    QcomSm8250QfpromGpuState *s = opaque;

    return qfprom_gpu_reject(s, s->word_mode ? "speed-bin-word" : "speed-bin",
                             offset, size, true);
}

static MemTxResult qfprom_gpu_slope_read(void *opaque, hwaddr offset,
                                        uint64_t *value, unsigned size,
                                        MemTxAttrs attrs)
{
    QcomSm8250QfpromGpuState *s = opaque;

    *value = 0;
    if (s->word_mode || !s->enabled || size != 1 ||
        offset < QCOM_QFPROM_GPU_SLOPE_OFFSET ||
        offset >= QCOM_QFPROM_GPU_SLOPE_OFFSET + 4) {
        return qfprom_gpu_reject(s, "isense-slope", offset, size, false);
    }
    *value = (s->isense_slope >>
              ((offset - QCOM_QFPROM_GPU_SLOPE_OFFSET) * 8)) & 0xff;
    return MEMTX_OK;
}

static MemTxResult qfprom_gpu_slope_write(void *opaque, hwaddr offset,
                                         uint64_t value, unsigned size,
                                         MemTxAttrs attrs)
{
    return qfprom_gpu_reject(opaque, "isense-slope", offset, size, true);
}

static const MemoryRegionOps qfprom_gpu_speed_ops = {
    .read_with_attrs = qfprom_gpu_speed_read,
    .write_with_attrs = qfprom_gpu_speed_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
    .impl = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
};

static const MemoryRegionOps qfprom_gpu_slope_ops = {
    .read_with_attrs = qfprom_gpu_slope_read,
    .write_with_attrs = qfprom_gpu_slope_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
    .impl = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
};

static void qfprom_gpu_reset(Object *obj, ResetType type)
{
    QcomSm8250QfpromGpuState *s = QCOM_SM8250_QFPROM_GPU(obj);

    s->word_reads = 0;
    s->word_rejected_reads = 0;
    s->word_rejected_writes = 0;
    memory_region_set_enabled(&s->speed_iomem, s->enabled);
    memory_region_set_enabled(&s->slope_iomem, s->enabled && !s->word_mode);
}

static bool qfprom_gpu_migration_allowed(void *opaque, Error **errp)
{
    QcomSm8250QfpromGpuState *s = opaque;

    if (s->word_mode) {
        error_setg(errp, TYPE_QCOM_SM8250_QFPROM_GPU
                   ": mainline word migration and snapshots are unsupported");
        return false;
    }
    return true;
}

static const VMStateDescription vmstate_qfprom_gpu = {
    .name = TYPE_QCOM_SM8250_QFPROM_GPU,
    .version_id = 1,
    .minimum_version_id = 1,
    /* This existing section is always present, including legacy/off sources. */
    .pre_save_errp = qfprom_gpu_migration_allowed,
    .pre_load_errp = qfprom_gpu_migration_allowed,
    .fields = (const VMStateField[]) {
        /* Reject mismatches; never replace destination configuration. */
        VMSTATE_UINT32_EQUAL(profile, QcomSm8250QfpromGpuState),
        VMSTATE_UINT8_EQUAL(speed_bin, QcomSm8250QfpromGpuState),
        VMSTATE_UINT32_EQUAL(isense_slope, QcomSm8250QfpromGpuState),
        VMSTATE_END_OF_LIST()
    },
};

static const Property qfprom_gpu_properties[] = {
    DEFINE_PROP_BOOL("enabled", QcomSm8250QfpromGpuState, enabled, false),
    DEFINE_PROP_STRING("speed-bin-byte", QcomSm8250QfpromGpuState,
                       speed_bin_byte),
    DEFINE_PROP_STRING("speed-bin-word", QcomSm8250QfpromGpuState,
                       speed_bin_word),
    DEFINE_PROP_STRING("isense-slope-word", QcomSm8250QfpromGpuState,
                       isense_slope_word),
};

static char *qfprom_gpu_bound_speed(Object *obj, Error **errp)
{
    QcomSm8250QfpromGpuState *s = QCOM_SM8250_QFPROM_GPU(obj);

    return g_strdup(s->enabled && s->speed_bin_byte ?
                     s->speed_bin_byte : "UNBOUND");
}

static char *qfprom_gpu_bound_slope(Object *obj, Error **errp)
{
    QcomSm8250QfpromGpuState *s = QCOM_SM8250_QFPROM_GPU(obj);

    return g_strdup(s->enabled && s->isense_slope_word ?
                     s->isense_slope_word : "UNBOUND");
}

static char *qfprom_gpu_bound_word(Object *obj, Error **errp)
{
    QcomSm8250QfpromGpuState *s = QCOM_SM8250_QFPROM_GPU(obj);

    return g_strdup(s->enabled && s->word_mode ? s->speed_bin_word : "UNBOUND");
}

static bool qfprom_gpu_word_mode(Object *obj, Error **errp)
{
    return QCOM_SM8250_QFPROM_GPU(obj)->word_mode;
}

static void qfprom_gpu_counter(Object *obj, Visitor *v, const char *name,
                               void *opaque, Error **errp)
{
    QcomSm8250QfpromGpuState *s = QCOM_SM8250_QFPROM_GPU(obj);
    uint64_t value;

    switch ((uintptr_t)opaque) {
    case 0: value = s->word_reads; break;
    case 1: value = s->word_rejected_reads; break;
    case 2: value = s->word_rejected_writes; break;
    default: g_assert_not_reached();
    }
    visit_type_uint64(v, name, &value, errp);
}

static void qfprom_gpu_realize(DeviceState *dev, Error **errp)
{
    QcomSm8250QfpromGpuState *s = QCOM_SM8250_QFPROM_GPU(dev);
    uint32_t speed;

    s->word_mode = s->speed_bin_word != NULL;
    if (s->word_mode) {
        if (s->speed_bin_byte || s->isense_slope_word) {
            error_setg(errp, TYPE_QCOM_SM8250_QFPROM_GPU
                       ": speed-bin-word is mutually exclusive with "
                       "speed-bin-byte and isense-slope-word");
            return;
        }
        if (!s->enabled) {
            error_setg(errp, TYPE_QCOM_SM8250_QFPROM_GPU
                       ": speed-bin-word requires enabled=on");
            return;
        }
        if (!qfprom_gpu_parse(s->speed_bin_word, 8, &s->speed_word)) {
            error_setg(errp, TYPE_QCOM_SM8250_QFPROM_GPU
                       ": mainline mode requires explicit speed-bin-word="
                       "0xhhhhhhhh (eight lowercase hex digits); "
                       "no value is bound by default");
            return;
        }
        qfprom_gpu_migration_allowed(s, &s->migration_blocker);
        if (migrate_add_blocker(&s->migration_blocker, errp) < 0) {
            return;
        }
    } else if (s->enabled) {
        if (!qfprom_gpu_parse(s->speed_bin_byte, 2, &speed)) {
            error_setg(errp, TYPE_QCOM_SM8250_QFPROM_GPU
                       ": enabled profile requires explicit speed-bin-byte=0xhh"
                       " (two lowercase hex digits); no value is bound by default");
            return;
        }
        if (!qfprom_gpu_parse(s->isense_slope_word, 8, &s->isense_slope)) {
            error_setg(errp, TYPE_QCOM_SM8250_QFPROM_GPU
                       ": enabled profile requires explicit isense-slope-word="
                       "0xhhhhhhhh (eight lowercase hex digits);"
                       " no value is bound by default");
            return;
        }
        s->speed_bin = speed;
    } else if (s->speed_bin_byte || s->isense_slope_word) {
        error_setg(errp, TYPE_QCOM_SM8250_QFPROM_GPU
                   ": speed-bin-byte and isense-slope-word require enabled=on");
        return;
    }
    s->profile = UINT32_C(0x51474600) | (s->word_mode ? 2 : s->enabled);
    memory_region_set_enabled(&s->speed_iomem, s->enabled);
    memory_region_set_enabled(&s->slope_iomem, s->enabled && !s->word_mode);
}

static void qfprom_gpu_unrealize(DeviceState *dev)
{
    QcomSm8250QfpromGpuState *s = QCOM_SM8250_QFPROM_GPU(dev);

    if (s->migration_blocker) {
        migrate_del_blocker(&s->migration_blocker);
    }
}

static void qfprom_gpu_init(Object *obj)
{
    QcomSm8250QfpromGpuState *s = QCOM_SM8250_QFPROM_GPU(obj);
    static const char *const counters[] = {
        "accepted-word-reads", "rejected-word-reads", "rejected-word-writes",
    };

    memory_region_init_io(&s->speed_iomem, obj, &qfprom_gpu_speed_ops, s,
                          TYPE_QCOM_SM8250_QFPROM_GPU ".speed-bin-guard",
                          QCOM_QFPROM_GPU_GUARD_SIZE);
    memory_region_init_io(&s->slope_iomem, obj, &qfprom_gpu_slope_ops, s,
                          TYPE_QCOM_SM8250_QFPROM_GPU ".isense-slope-guard",
                          QCOM_QFPROM_GPU_GUARD_SIZE);
    memory_region_set_enabled(&s->speed_iomem, false);
    memory_region_set_enabled(&s->slope_iomem, false);
    sysbus_init_mmio(SYS_BUS_DEVICE(obj), &s->speed_iomem);
    sysbus_init_mmio(SYS_BUS_DEVICE(obj), &s->slope_iomem);
    object_property_add_str(obj, "bound-speed-bin-byte",
                            qfprom_gpu_bound_speed, NULL);
    object_property_add_str(obj, "bound-isense-slope-word",
                            qfprom_gpu_bound_slope, NULL);
    object_property_add_str(obj, "bound-speed-bin-word",
                            qfprom_gpu_bound_word, NULL);
    object_property_add_bool(obj, "mainline-word-mode",
                             qfprom_gpu_word_mode, NULL);
    for (unsigned i = 0; i < ARRAY_SIZE(counters); i++) {
        object_property_add(obj, counters[i], "uint64", qfprom_gpu_counter,
                            NULL, NULL, (void *)(uintptr_t)i);
    }
}

static void qfprom_gpu_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);
    ResettableClass *rc = RESETTABLE_CLASS(klass);

    dc->desc = "SM8250 GPU nvmem cells, explicit immutable raw identities";
    dc->realize = qfprom_gpu_realize;
    dc->unrealize = qfprom_gpu_unrealize;
    dc->vmsd = &vmstate_qfprom_gpu;
    device_class_set_props(dc, qfprom_gpu_properties);
    rc->phases.hold = qfprom_gpu_reset;
}

static const TypeInfo qfprom_gpu_type = {
    .name = TYPE_QCOM_SM8250_QFPROM_GPU,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(QcomSm8250QfpromGpuState),
    .instance_init = qfprom_gpu_init,
    .class_init = qfprom_gpu_class_init,
};

static void qfprom_gpu_register_types(void)
{
    type_register_static(&qfprom_gpu_type);
}

type_init(qfprom_gpu_register_types)
