/*
 * SM8250 PM statistics reference: PDC profiling, RPM records, empty DDR set.
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * Consumer layouts: tem423/android_kernel_lenovo_tb371fc at
 * 9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1, drivers/soc/qcom/
 * {rpmh_master_stat.c,rpm_stats.c,ddr_stats.c}, and kona-pm.dtsi.
 *
 * The RPM/DDR addresses follow the existing explicit reference offsets.
 * No firmware, physical mode names, frequencies, or past sleep is invented.
 * Native inputs remain unconnected until a real model event producer exists.
 */
#include "qemu/osdep.h"
#include "hw/misc/qcom-aoss-stats.h"
#include "hw/core/qdev-properties.h"
#include "migration/vmstate.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "qemu/bswap.h"
#include "qemu/error-report.h"
#include "qemu/host-utils.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "qemu/timer.h"

#define ATS_ABI UINT32_C(0x41535431)
#define ATS_DDR_MAGIC UINT32_C(0xa1157a75)
#define ATS_PDC_STRIDE 0x14
#define ATS_RPM_STRIDE 0x20

typedef struct AossStatsConfig {
    uint32_t abi;
    uint32_t profile;
    uint32_t counter_hz;
    uint32_t rpm_records;
    uint32_t ddr_entries;
    uint32_t tag_known_mask;
    uint32_t tag[QCOM_AOSS_STATS_RPM_RECORDS];
    uint64_t base[QCOM_AOSS_STATS_REGIONS];
    uint32_t size[QCOM_AOSS_STATS_REGIONS];
} AossStatsConfig;

typedef struct AossStatsRegion {
    QcomAossStatsState *device;
    unsigned index;
} AossStatsRegion;

struct QcomAossStatsState {
    SysBusDevice parent_obj;
    MemoryRegion mmio[QCOM_AOSS_STATS_REGIONS];
    AossStatsRegion region[QCOM_AOSS_STATS_REGIONS];
    bool enabled_reference;
    uint32_t counter_hz;
    char *tag_text[QCOM_AOSS_STATS_RPM_RECORDS];

    AossStatsConfig expected;
    AossStatsConfig config;
    uint32_t pdc_valid[QCOM_AOSS_STATS_PDC_UNITS];
    uint64_t pdc_ticks[QCOM_AOSS_STATS_PDC_UNITS];
    uint8_t pdc_level[QCOM_AOSS_STATS_PDC_UNITS];
    uint32_t rpm_count[QCOM_AOSS_STATS_RPM_RECORDS];
    uint64_t rpm_entered[QCOM_AOSS_STATS_RPM_RECORDS];
    uint64_t rpm_exited[QCOM_AOSS_STATS_RPM_RECORDS];
    uint64_t rpm_accumulated[QCOM_AOSS_STATS_RPM_RECORDS];
    uint8_t rpm_active[QCOM_AOSS_STATS_RPM_RECORDS];
    uint64_t event_ticks;
};

static const uint64_t ats_base[] = {
    QCOM_AOSS_STATS_PDC_BASE, QCOM_AOSS_STATS_RPM_BASE,
    QCOM_AOSS_STATS_DDR_BASE,
};

static const uint32_t ats_size[] = {
    QCOM_AOSS_STATS_PDC_SIZE, QCOM_AOSS_STATS_RPM_SIZE,
    QCOM_AOSS_STATS_DDR_SIZE,
};

static uint64_t ats_counter(QcomAossStatsState *s)
{
    int64_t ns = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);

    assert(ns >= 0);
    return muldiv64(ns, s->counter_hz, NANOSECONDS_PER_SECOND);
}

static bool ats_event_time(QcomAossStatsState *s, uint64_t *ticks)
{
    *ticks = ats_counter(s);
    if (*ticks < s->event_ticks) {
        qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_AOSS_STATS
                      ": rejected event with backward reference clock\n");
        return false;
    }
    s->event_ticks = *ticks;
    return true;
}

static void ats_pdc_event(void *opaque, int unit, int level)
{
    QcomAossStatsState *s = opaque;
    uint64_t ticks;

    assert(unit >= 0 && unit < QCOM_AOSS_STATS_PDC_UNITS);
    if (!s->enabled_reference || s->pdc_level[unit] == !!level) {
        return;
    }
    if (level) {
        if (!ats_event_time(s, &ticks)) {
            return;
        }
        s->pdc_ticks[unit] = ticks;
        s->pdc_valid[unit] = 1;
    }
    s->pdc_level[unit] = !!level;
}

static void ats_rpm_state(void *opaque, int record, int level)
{
    QcomAossStatsState *s = opaque;
    uint64_t ticks, duration;

    assert(record >= 0 && record < QCOM_AOSS_STATS_RPM_RECORDS);
    if (!s->enabled_reference || s->rpm_active[record] == !!level) {
        return;
    }
    if (!ats_event_time(s, &ticks)) {
        return;
    }
    if (level) {
        if (s->rpm_count[record] != UINT32_MAX) {
            s->rpm_count[record]++;
        }
        s->rpm_entered[record] = ticks;
    } else {
        duration = ticks - s->rpm_entered[record];
        /* Disjoint intervals cannot exceed the absolute reference time. */
        assert(duration <= UINT64_MAX - s->rpm_accumulated[record]);
        s->rpm_exited[record] = ticks;
        s->rpm_accumulated[record] += duration;
    }
    s->rpm_active[record] = !!level;
}

static MemTxResult ats_reject(AossStatsRegion *r, hwaddr addr, unsigned size,
                              bool write, const char *reason)
{
    qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_AOSS_STATS
                  ": rejected %s region=%u offset=0x%" HWADDR_PRIx
                  " size=%u (%s)\n", write ? "write" : "read",
                  r->index, addr, size, reason);
    return MEMTX_ERROR;
}

static MemTxResult ats_read(void *opaque, hwaddr addr, uint64_t *value,
                            unsigned size, MemTxAttrs attrs)
{
    AossStatsRegion *r = opaque;
    QcomAossStatsState *s = r->device;
    uint8_t data[QCOM_AOSS_STATS_RPM_SIZE] = { 0 };
    unsigned unit, offset, i;

    *value = 0;
    if (!s->enabled_reference) {
        return ats_reject(r, addr, size, false, "reference-disabled");
    }
    if (!is_power_of_2(size) || size > 8 ||
        addr >= ats_size[r->index] || size > ats_size[r->index] - addr) {
        return ats_reject(r, addr, size, false, "invalid-access");
    }
    if (r->index == QCOM_AOSS_STATS_PDC) {
        unit = addr / ATS_PDC_STRIDE;
        offset = addr % ATS_PDC_STRIDE;
        if (size != 4 || (addr & 3) ||
            unit >= QCOM_AOSS_STATS_PDC_UNITS || offset > 8) {
            return ats_reject(r, addr, size, false,
                              "unsupported-profile-register");
        }
        switch (offset) {
        case 0:
            *value = s->pdc_valid[unit];
            break;
        case 4:
            *value = (uint32_t)s->pdc_ticks[unit];
            break;
        case 8:
            *value = s->pdc_ticks[unit] >> 32;
            break;
        default:
            g_assert_not_reached();
        }
        return MEMTX_OK;
    }
    if (r->index == QCOM_AOSS_STATS_RPM) {
        for (i = 0; i < QCOM_AOSS_STATS_RPM_RECORDS; i++) {
            offset = i * ATS_RPM_STRIDE;
            stl_le_p(data + offset, s->expected.tag[i]);
            stl_le_p(data + offset + 4, s->rpm_count[i]);
            stq_le_p(data + offset + 8, s->rpm_entered[i]);
            stq_le_p(data + offset + 16, s->rpm_exited[i]);
            stq_le_p(data + offset + 24, s->rpm_accumulated[i]);
        }
    } else {
        /* No identified frequency/mode entries are supplied by this profile. */
        if (addr >= 8 || size > 8 - addr) {
            return ats_reject(r, addr, size, false, "absent-ddr-entry");
        }
        stl_le_p(data, ATS_DDR_MAGIC);
    }
    for (i = 0; i < size; i++) {
        *value |= (uint64_t)data[addr + i] << (i * 8);
    }
    return MEMTX_OK;
}

static MemTxResult ats_write(void *opaque, hwaddr addr, uint64_t value,
                             unsigned size, MemTxAttrs attrs)
{
    return ats_reject(opaque, addr, size, true, "read-only-records");
}

static const MemoryRegionOps ats_ops = {
    .read_with_attrs = ats_read,
    .write_with_attrs = ats_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
    .impl = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
};

static void ats_reset(DeviceState *dev)
{
    QcomAossStatsState *s = QCOM_AOSS_STATS(dev);

    memset(s->pdc_valid, 0, sizeof(s->pdc_valid));
    memset(s->pdc_ticks, 0, sizeof(s->pdc_ticks));
    memset(s->pdc_level, 0, sizeof(s->pdc_level));
    memset(s->rpm_count, 0, sizeof(s->rpm_count));
    memset(s->rpm_entered, 0, sizeof(s->rpm_entered));
    memset(s->rpm_exited, 0, sizeof(s->rpm_exited));
    memset(s->rpm_accumulated, 0, sizeof(s->rpm_accumulated));
    memset(s->rpm_active, 0, sizeof(s->rpm_active));
    s->event_ticks = 0;
}

static bool ats_config_matches(QcomAossStatsState *s)
{
    AossStatsConfig *a = &s->config, *b = &s->expected;
    unsigned i;

    if (a->abi != b->abi || a->profile != b->profile ||
        a->counter_hz != b->counter_hz || a->rpm_records != b->rpm_records ||
        a->ddr_entries != b->ddr_entries ||
        a->tag_known_mask != b->tag_known_mask) {
        return false;
    }
    for (i = 0; i < QCOM_AOSS_STATS_RPM_RECORDS; i++) {
        if (a->tag[i] != b->tag[i]) {
            return false;
        }
    }
    for (i = 0; i < QCOM_AOSS_STATS_REGIONS; i++) {
        if (a->base[i] != b->base[i] || a->size[i] != b->size[i]) {
            return false;
        }
    }
    return true;
}

static bool ats_state_valid(QcomAossStatsState *s)
{
    unsigned i;
    uint64_t max_ticks = muldiv64(INT64_MAX, s->counter_hz,
                                  NANOSECONDS_PER_SECOND);

    if (s->event_ticks > max_ticks ||
        (!s->enabled_reference && s->event_ticks)) {
        return false;
    }
    for (i = 0; i < QCOM_AOSS_STATS_PDC_UNITS; i++) {
        if (s->pdc_valid[i] > 1 || s->pdc_level[i] > 1 ||
            s->pdc_ticks[i] > s->event_ticks ||
            (!s->pdc_valid[i] && (s->pdc_ticks[i] || s->pdc_level[i])) ||
            (!s->enabled_reference && s->pdc_valid[i])) {
            return false;
        }
    }
    for (i = 0; i < QCOM_AOSS_STATS_RPM_RECORDS; i++) {
        if (s->rpm_active[i] > 1 ||
            s->rpm_entered[i] > s->event_ticks ||
            s->rpm_exited[i] > s->event_ticks ||
            s->rpm_accumulated[i] > s->rpm_exited[i] ||
            (!s->rpm_count[i] && (s->rpm_active[i] || s->rpm_entered[i] ||
                                  s->rpm_exited[i] || s->rpm_accumulated[i])) ||
            (!s->enabled_reference && s->rpm_count[i])) {
            return false;
        }
        if (s->rpm_active[i] ? s->rpm_exited[i] > s->rpm_entered[i] :
                              s->rpm_entered[i] > s->rpm_exited[i]) {
            return false;
        }
    }
    return true;
}

static int ats_validate(QcomAossStatsState *s)
{
    if (!ats_config_matches(s)) {
        error_report(TYPE_QCOM_AOSS_STATS ": migration reference mismatch");
        return -EINVAL;
    }
    if (!ats_state_valid(s)) {
        error_report(TYPE_QCOM_AOSS_STATS ": invalid migrated event state");
        return -EINVAL;
    }
    return 0;
}

static int ats_pre_save(void *opaque)
{
    return ats_validate(opaque);
}

static int ats_post_load(void *opaque, int version_id)
{
    return ats_validate(opaque);
}

static const VMStateDescription vmstate_ats_config = {
    .name = TYPE_QCOM_AOSS_STATS "/config",
    .version_id = 1,
    .minimum_version_id = 1,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32(abi, AossStatsConfig),
        VMSTATE_UINT32(profile, AossStatsConfig),
        VMSTATE_UINT32(counter_hz, AossStatsConfig),
        VMSTATE_UINT32(rpm_records, AossStatsConfig),
        VMSTATE_UINT32(ddr_entries, AossStatsConfig),
        VMSTATE_UINT32(tag_known_mask, AossStatsConfig),
        VMSTATE_UINT32_ARRAY(tag, AossStatsConfig, 3),
        VMSTATE_UINT64_ARRAY(base, AossStatsConfig, 3),
        VMSTATE_UINT32_ARRAY(size, AossStatsConfig, 3),
        VMSTATE_END_OF_LIST(),
    },
};

static const VMStateDescription vmstate_ats = {
    .name = TYPE_QCOM_AOSS_STATS,
    .version_id = 1,
    .minimum_version_id = 1,
    .pre_save = ats_pre_save,
    .post_load = ats_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_STRUCT(config, QcomAossStatsState, 1,
                       vmstate_ats_config, AossStatsConfig),
        VMSTATE_UINT32_ARRAY(pdc_valid, QcomAossStatsState, 4),
        VMSTATE_UINT64_ARRAY(pdc_ticks, QcomAossStatsState, 4),
        VMSTATE_UINT8_ARRAY(pdc_level, QcomAossStatsState, 4),
        VMSTATE_UINT32_ARRAY(rpm_count, QcomAossStatsState, 3),
        VMSTATE_UINT64_ARRAY(rpm_entered, QcomAossStatsState, 3),
        VMSTATE_UINT64_ARRAY(rpm_exited, QcomAossStatsState, 3),
        VMSTATE_UINT64_ARRAY(rpm_accumulated, QcomAossStatsState, 3),
        VMSTATE_UINT8_ARRAY(rpm_active, QcomAossStatsState, 3),
        VMSTATE_UINT64(event_ticks, QcomAossStatsState),
        VMSTATE_END_OF_LIST(),
    },
};

static void ats_counter_get(Object *obj, Visitor *v, const char *name,
                            void *opaque, Error **errp)
{
    uint64_t ticks = ats_counter(QCOM_AOSS_STATS(obj));

    visit_type_uint64(v, name, &ticks, errp);
}

static void ats_realize(DeviceState *dev, Error **errp)
{
    QcomAossStatsState *s = QCOM_AOSS_STATS(dev);
    AossStatsConfig *c = &s->expected;
    unsigned i, j;

    if (!s->counter_hz || s->counter_hz > NANOSECONDS_PER_SECOND) {
        error_setg(errp, TYPE_QCOM_AOSS_STATS
                   ": counter-frequency must be in 1..1000000000 Hz");
        return;
    }
    memset(c, 0, sizeof(*c));
    c->abi = ATS_ABI;
    c->profile = s->enabled_reference;
    c->counter_hz = s->counter_hz;
    c->rpm_records = QCOM_AOSS_STATS_RPM_RECORDS;
    for (i = 0; i < QCOM_AOSS_STATS_RPM_RECORDS; i++) {
        if (!s->tag_text[i]) {
            continue;
        }
        if (strlen(s->tag_text[i]) != 4) {
            error_setg(errp, TYPE_QCOM_AOSS_STATS
                       ": rpm%u-type must contain exactly four printable "
                       "ASCII bytes", i);
            return;
        }
        for (j = 0; j < 4; j++) {
            unsigned char ch = s->tag_text[i][j];

            if (ch < 0x20 || ch > 0x7e) {
                error_setg(errp, TYPE_QCOM_AOSS_STATS
                           ": rpm%u-type must contain exactly four printable "
                           "ASCII bytes", i);
                return;
            }
            c->tag[i] |= (uint32_t)ch << (j * 8);
        }
        c->tag_known_mask |= 1U << i;
    }
    for (i = 0; i < QCOM_AOSS_STATS_REGIONS; i++) {
        c->base[i] = ats_base[i];
        c->size[i] = ats_size[i];
    }
    s->config = s->expected;
}

static void ats_init(Object *obj)
{
    QcomAossStatsState *s = QCOM_AOSS_STATS(obj);
    unsigned i;

    for (i = 0; i < QCOM_AOSS_STATS_REGIONS; i++) {
        g_autofree char *name = g_strdup_printf(TYPE_QCOM_AOSS_STATS ".%u", i);

        s->region[i].device = s;
        s->region[i].index = i;
        memory_region_init_io(&s->mmio[i], obj, &ats_ops, &s->region[i],
                              name, ats_size[i]);
        sysbus_init_mmio(SYS_BUS_DEVICE(s), &s->mmio[i]);
    }
    qdev_init_gpio_in_named(DEVICE(s), ats_pdc_event,
                            QCOM_AOSS_STATS_PDC_INPUT, QCOM_AOSS_STATS_PDC_UNITS);
    qdev_init_gpio_in_named(DEVICE(s), ats_rpm_state,
                            QCOM_AOSS_STATS_RPM_INPUT, QCOM_AOSS_STATS_RPM_RECORDS);
    object_property_add_uint32_ptr(obj, "reference-identity",
                                    &s->expected.abi, OBJ_PROP_FLAG_READ);
    object_property_add_uint32_ptr(obj, "enabled-profile",
                                    &s->expected.profile, OBJ_PROP_FLAG_READ);
    object_property_add_uint32_ptr(obj, "rpm-type-known-mask",
                                    &s->expected.tag_known_mask, OBJ_PROP_FLAG_READ);
    object_property_add_uint32_ptr(obj, "rpm-record-count",
                                    &s->expected.rpm_records, OBJ_PROP_FLAG_READ);
    object_property_add_uint32_ptr(obj, "ddr-entry-count",
                                    &s->expected.ddr_entries, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "last-event-ticks",
                                    &s->event_ticks, OBJ_PROP_FLAG_READ);
    object_property_add(obj, "counter-ticks", "uint64", ats_counter_get,
                        NULL, NULL, NULL);
}

static const Property ats_properties[] = {
    DEFINE_PROP_BOOL("enabled-reference", QcomAossStatsState,
                     enabled_reference, false),
    DEFINE_PROP_UINT32("counter-frequency", QcomAossStatsState,
                       counter_hz, QCOM_AOSS_STATS_COUNTER_HZ),
    DEFINE_PROP_STRING("rpm0-type", QcomAossStatsState, tag_text[0]),
    DEFINE_PROP_STRING("rpm1-type", QcomAossStatsState, tag_text[1]),
    DEFINE_PROP_STRING("rpm2-type", QcomAossStatsState, tag_text[2]),
};

static void ats_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);

    dc->desc = "SM8250 PM statistics digital reference";
    dc->realize = ats_realize;
    dc->vmsd = &vmstate_ats;
    device_class_set_props(dc, ats_properties);
    device_class_set_legacy_reset(dc, ats_reset);
}

static const TypeInfo ats_type = {
    .name = TYPE_QCOM_AOSS_STATS,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(QcomAossStatsState),
    .instance_init = ats_init,
    .class_init = ats_class_init,
};

static void ats_register_types(void)
{
    type_register_static(&ats_type);
}

type_init(ats_register_types)
