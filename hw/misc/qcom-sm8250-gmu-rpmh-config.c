/*
 * Explicit A650 mainline RPMh initialization configuration reference.
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * Contract: Linux v6.12.114 a6xx_gmu_rpmh_init() A650/pdc_in_aop branch.
 * Accept only its 17 RSCC and two PDC exact writes. This does not execute
 * sequence words, publish ACK/busy/ready, or drive GMU/IRQ/DMA/clock state.
 * All guest reads fail: this limited reference supplies no read contract;
 * it does not claim that the corresponding silicon registers are write-only.
 */
#include "qemu/osdep.h"
#include "hw/misc/qcom-sm8250-gmu-rpmh-config.h"
#include "qapi/error.h"
#include "qemu/log.h"
#include "qemu/module.h"

typedef struct GmuRpmhWindow {
    QcomSm8250GmuRpmhConfigState *state;
    unsigned index;
} GmuRpmhWindow;

struct QcomSm8250GmuRpmhConfigState {
    SysBusDevice parent_obj;
    MemoryRegion iomem[QCOM_GMU_RPMH_WINDOWS];
    GmuRpmhWindow windows[QCOM_GMU_RPMH_WINDOWS];
    uint32_t words[QCOM_GMU_RPMH_CONFIG_WORDS];
    uint64_t valid_write_mask;
    uint64_t reference_identity;
    uint64_t accepted_writes;
    uint64_t rejected_reads;
    uint64_t rejected_writes;
};

typedef struct GmuRpmhWrite {
    unsigned window;
    uint32_t offset;
    uint32_t value;
} GmuRpmhWrite;

/*
 * This order is the QOM valid-mask bit and words-hex order, including zero
 * writes. It follows the actual A650 initializer, not sorted MMIO addresses.
 * STATUS0 accepts only bit 24's configuration write; bit 16 ACK is excluded.
 */
static const GmuRpmhWrite writes[QCOM_GMU_RPMH_CONFIG_WORDS] = {
    { QCOM_GMU_RPMH_RSCC, 0x010, 0x01000000 },
    { QCOM_GMU_RPMH_RSCC, 0x02c, 0x00000001 },
    { QCOM_GMU_RPMH_RSCC, 0x038, 0x00000000 },
    { QCOM_GMU_RPMH_RSCC, 0x034, 0x00000000 },
    { QCOM_GMU_RPMH_RSCC, 0x040, 0x00000000 },
    { QCOM_GMU_RPMH_RSCC, 0x03c, 0x00000000 },
    { QCOM_GMU_RPMH_RSCC, 0x048, 0x80000000 },
    { QCOM_GMU_RPMH_RSCC, 0x044, 0x00000000 },
    { QCOM_GMU_RPMH_RSCC, 0x400, 0x00000000 },
    { QCOM_GMU_RPMH_RSCC, 0x020, 0x00004520 },
    { QCOM_GMU_RPMH_RSCC, 0x024, 0x00004510 },
    { QCOM_GMU_RPMH_RSCC, 0x028, 0x00004514 },
    { QCOM_GMU_RPMH_RSCC, 0x600, 0xeaaae5a0 },
    { QCOM_GMU_RPMH_RSCC, 0x604, 0xe1a1ebab },
    { QCOM_GMU_RPMH_RSCC, 0x608, 0xa2e0a581 },
    { QCOM_GMU_RPMH_RSCC, 0x60c, 0xecac82e2 },
    { QCOM_GMU_RPMH_RSCC, 0x610, 0x0020edad },
    { QCOM_GMU_RPMH_PDC,  0x4520, 0x00000000 },
    { QCOM_GMU_RPMH_PDC,  0x4500, 0x80000001 },
};

static void count_access(uint64_t *counter)
{
    if (*counter != UINT64_MAX) {
        (*counter)++;
    }
}

static MemTxResult config_reject(GmuRpmhWindow *w, hwaddr addr,
                                 unsigned size, bool is_write)
{
    QcomSm8250GmuRpmhConfigState *s = w->state;

    count_access(is_write ? &s->rejected_writes : &s->rejected_reads);
    qemu_log_mask(LOG_GUEST_ERROR,
                  TYPE_QCOM_SM8250_GMU_RPMH_CONFIG
                  ": unsupported %s window=%u offset=0x%" HWADDR_PRIx
                  " size=%u\n",
                  is_write ? "write" : "read", w->index, addr, size);
    return MEMTX_ERROR;
}

static MemTxResult config_read(void *opaque, hwaddr addr, uint64_t *data,
                               unsigned size, MemTxAttrs attrs)
{
    GmuRpmhWindow *w = opaque;

    *data = 0; /* Ignored on MEMTX_ERROR; never a successful status read. */
    return config_reject(w, addr, size, false);
}

static MemTxResult config_write(void *opaque, hwaddr addr, uint64_t data,
                                unsigned size, MemTxAttrs attrs)
{
    GmuRpmhWindow *w = opaque;
    QcomSm8250GmuRpmhConfigState *s = w->state;
    unsigned i;

    /*
     * Validate the complete transaction before touching any latch.
     * The ops below deliberately deliver 8-byte and unaligned transactions
     * intact, rather than splitting them into potentially valid word writes.
     */
    if (size != 4 || (addr & 3)) {
        return config_reject(w, addr, size, true);
    }
    for (i = 0; i < ARRAY_SIZE(writes); i++) {
        if (writes[i].window == w->index && writes[i].offset == addr &&
            writes[i].value == data) {
            s->words[i] = data;
            s->valid_write_mask |= UINT64_C(1) << i;
            count_access(&s->accepted_writes);
            return MEMTX_OK;
        }
    }
    return config_reject(w, addr, size, true);
}

static const MemoryRegionOps config_ops = {
    .read_with_attrs = config_read,
    .write_with_attrs = config_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = {
        .min_access_size = 1,
        .max_access_size = 8,
        .unaligned = true,
    },
    .impl = {
        .min_access_size = 1,
        .max_access_size = 8,
        .unaligned = true,
    },
};

static bool reference_enabled(Object *obj, Error **errp)
{
    return true;
}

static bool execution_not_modeled(Object *obj, Error **errp)
{
    return false;
}

static char *latched_words(Object *obj, Error **errp)
{
    QcomSm8250GmuRpmhConfigState *s = QCOM_SM8250_GMU_RPMH_CONFIG(obj);
    GString *str = g_string_sized_new(QCOM_GMU_RPMH_CONFIG_WORDS * 8);
    unsigned i;

    for (i = 0; i < ARRAY_SIZE(s->words); i++) {
        g_string_append_printf(str, "%08x", s->words[i]);
    }
    return g_string_free(str, false);
}

static void config_reset(DeviceState *dev)
{
    QcomSm8250GmuRpmhConfigState *s = QCOM_SM8250_GMU_RPMH_CONFIG(dev);

    memset(s->words, 0, sizeof(s->words));
    s->valid_write_mask = 0;
    s->accepted_writes = 0;
    s->rejected_reads = 0;
    s->rejected_writes = 0;
}

static void config_init(Object *obj)
{
    QcomSm8250GmuRpmhConfigState *s = QCOM_SM8250_GMU_RPMH_CONFIG(obj);
    static const char *const names[] = { "rscc-config", "pdc-config" };
    unsigned i;

    s->reference_identity = QCOM_GMU_RPMH_REFERENCE_ID;
    for (i = 0; i < QCOM_GMU_RPMH_WINDOWS; i++) {
        s->windows[i].state = s;
        s->windows[i].index = i;
        memory_region_init_io(&s->iomem[i], obj, &config_ops, &s->windows[i],
                              names[i], QCOM_GMU_RPMH_WINDOW_SIZE);
        sysbus_init_mmio(SYS_BUS_DEVICE(obj), &s->iomem[i]);
    }
    object_property_add_bool(obj, "enabled-reference", reference_enabled, NULL);
    object_property_add_bool(obj, "sequencer-execution-modeled",
                             execution_not_modeled, NULL);
    object_property_add_bool(obj, "ack-source-bound",
                             execution_not_modeled, NULL);
    object_property_add_uint64_ptr(obj, "reference-identity",
                                   &s->reference_identity, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "valid-write-mask",
                                   &s->valid_write_mask, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "accepted-writes",
                                   &s->accepted_writes, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "rejected-reads",
                                   &s->rejected_reads, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "rejected-writes",
                                   &s->rejected_writes, OBJ_PROP_FLAG_READ);
    object_property_add_str(obj, "latched-config-words-hex", latched_words, NULL);
}

static void config_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);

    dc->desc = "A650 exact RPMh configuration writes (no sequencer execution)";
    dc->user_creatable = false;
    dc->hotpluggable = false;
    device_class_set_legacy_reset(dc, config_reset);
    /*
     * No section: the existing, always-present GMU v2 section rejects loads
     * and saves for this explicit profile, including genuine old sources.
     */
}

static const TypeInfo config_type = {
    .name = TYPE_QCOM_SM8250_GMU_RPMH_CONFIG,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(QcomSm8250GmuRpmhConfigState),
    .instance_init = config_init,
    .class_init = config_class_init,
};

static void config_register_types(void)
{
    type_register_static(&config_type);
}

type_init(config_register_types)
