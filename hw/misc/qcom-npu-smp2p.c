/*
 * SPDX-License-Identifier: GPL-2.0-or-later
 * NPU SMP2P digital peer and powered core-identification aperture.
 *
 * Transport/allocator contract: tem423/android_kernel_lenovo_tb371fc at
 * 9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1, drivers/soc/qcom/{smem,smp2p}.c
 * and drivers/media/platform/msm/npu/{npu_dev,npu_mgr}.c. IDs/geometry are
 * from the original live DT; the partition layout and virtual revision are
 * explicit reference choices. This does not execute NPU firmware or a PAS
 * operation, manufacture firmware-ready/stop acknowledgements, or echo an
 * application's state bits. See tb371fc/docs/npu-smp2p-reference.md.
 */
#include "qemu/osdep.h"
#include "hw/misc/qcom-npu-smp2p.h"
#include "hw/misc/qcom-smem-handoff.h"
#include "hw/misc/qcom-ipcc.h"
#include "hw/core/qdev-clock.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/resettable.h"
#include "migration/vmstate.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "qemu/bswap.h"
#include "qemu/error-report.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "system/memory.h"
#include "system/qtest.h"

#define NPU_IPCC_CLIENT 7
#define APPS_IPCC_CLIENT 8
#define SMP2P_SIGNAL 2
#define SMP2P_FEATURE_SSR_ACK 1
#define SMP2P_RESTART_DONE 1
#define SMP2P_RESTART_ACK 2
#define PART_HEADER 32
#define ENTRY_HEADER 16
#define SMP2P_HEADER 20
#define SMP2P_ENTRIES 16
#define SMP2P_ENTRY_BYTES 20
#define SMEM_RAM_OFFSET (QCOM_SMEM_BASE - QCOM_SMEM_RAM_BASE)

struct QcomNpuSmp2pState {
    SysBusDevice parent_obj;
    MemoryRegion core_version_mmio;
    MemoryRegion *ram;
    DeviceState *ipcc;
    Clock *core_clock;
    bool enabled_reference;
    bool power_known;
    bool power_on;
    uint32_t profile;
    uint32_t reference_version;
    bool protocol_open;
    uint32_t outbound_state;
    uint64_t kicks;
    uint64_t valid_kicks;
    uint64_t notifications;
    uint64_t revision_reads;
    uint64_t revision_rejects;
};

static uint8_t *npu_smem(QcomNpuSmp2pState *s)
{
    return memory_region_get_ram_ptr(s->ram) + SMEM_RAM_OFFSET;
}

/*
 * Validate the fixed reference partition before following guest-controlled
 * heap entries. No offset, pointer, length or migrated cache is trusted.
 * qcom_smem_alloc_private() puts the SMP2P items on the uncached list.
 */
static bool npu_items(QcomNpuSmp2pState *s, uint8_t **in, uint8_t **out)
{
    uint8_t *smem = npu_smem(s);
    uint8_t *toc = smem + QCOM_SMEM_PTABLE_OFFSET;
    uint8_t *pe = toc + 32 + 48;
    uint8_t *info = pe + 48;
    uint8_t *part = smem + QCOM_NPU_SMEM_PART_OFFSET;
    uint32_t free, cached, cursor;
    bool seen[QCOM_NPU_SMEM_ITEMS] = { false };

    *in = *out = NULL;
    if (ldl_le_p(smem + 0x5c) != 12U << 16 ||
        ldl_le_p(smem + 0xc0) != 1 || ldl_le_p(smem + 0xcc) ||
        memcmp(toc, "$TOC", 4) || ldl_le_p(toc + 4) != 1 ||
        ldl_le_p(toc + 8) != 2 ||
        ldl_le_p(pe) != QCOM_NPU_SMEM_PART_OFFSET ||
        ldl_le_p(pe + 4) != QCOM_NPU_SMEM_PART_SIZE ||
        ldl_le_p(pe + 8) || lduw_le_p(pe + 12) != 0 ||
        lduw_le_p(pe + 14) != QCOM_NPU_SMEM_HOST ||
        ldl_le_p(pe + 16) != 64 ||
        memcmp(info, "SIII", 4) || ldl_le_p(info + 4) != QCOM_SMEM_SIZE ||
        (uint32_t)ldl_le_p(info + 8) != (uint32_t)QCOM_SMEM_BASE ||
        lduw_le_p(info + 16) != QCOM_NPU_SMEM_ITEMS ||
        memcmp(part, "$PRT", 4) || lduw_le_p(part + 4) != 0 ||
        lduw_le_p(part + 6) != QCOM_NPU_SMEM_HOST ||
        ldl_le_p(part + 8) != QCOM_NPU_SMEM_PART_SIZE) {
        return false;
    }
    free = ldl_le_p(part + 12);
    cached = ldl_le_p(part + 16);
    if (free < PART_HEADER || free > cached ||
        cached > QCOM_NPU_SMEM_PART_SIZE || (free & 7)) {
        return false;
    }
    for (cursor = PART_HEADER; cursor < free; ) {
        uint8_t *e = part + cursor;
        uint32_t size;
        uint16_t item, padding;

        if (free - cursor < ENTRY_HEADER) {
            return false;
        }
        item = lduw_le_p(e + 2);
        size = ldl_le_p(e + 4);
        padding = lduw_le_p(e + 8);
        if (lduw_le_p(e) != 0xa5a5 || item >= QCOM_NPU_SMEM_ITEMS ||
            seen[item] || lduw_le_p(e + 10) || ldl_le_p(e + 12) ||
            !size || (size & 7) || padding >= 8 || padding >= size ||
            size > free - cursor - ENTRY_HEADER) {
            return false;
        }
        seen[item] = true;
        if (item == QCOM_NPU_SMEM_INBOUND || item == QCOM_NPU_SMEM_OUTBOUND) {
            if (size - padding != QCOM_NPU_SMP2P_BYTES) {
                return false;
            }
            if (item == QCOM_NPU_SMEM_INBOUND) {
                *in = e + ENTRY_HEADER;
            } else {
                *out = e + ENTRY_HEADER;
            }
        }
        cursor += ENTRY_HEADER + size;
    }
    return *in != NULL;
}

static bool npu_smp2p_header(const uint8_t *item, bool inbound)
{
    return ldl_le_p(item) == QCOM_NPU_SMP2P_MAGIC && item[4] == 1 &&
           lduw_le_p(item + 8) == (inbound ? QCOM_NPU_SMEM_HOST : 0) &&
           lduw_le_p(item + 10) == (inbound ? 0 : QCOM_NPU_SMEM_HOST) &&
           lduw_le_p(item + 12) == SMP2P_ENTRIES &&
           lduw_le_p(item + 14) <= SMP2P_ENTRIES;
}

static void npu_dirty(QcomNpuSmp2pState *s, uint8_t *address, unsigned size)
{
    memory_region_set_dirty(s->ram, SMEM_RAM_OFFSET + address - npu_smem(s),
                             size);
}

static void npu_notify(QcomNpuSmp2pState *s)
{
    if (qcom_ipcc_receive(s->ipcc, NPU_IPCC_CLIENT, SMP2P_SIGNAL)) {
        if (s->notifications != UINT64_MAX) {
            s->notifications++;
        }
    }
}

static void npu_kick(void *opaque, uint16_t sender, uint16_t recipient,
                      uint16_t signal)
{
    QcomNpuSmp2pState *s = opaque;
    uint8_t *in, *out;
    uint32_t features, flags, previous_features, previous_flags;
    bool first;

    if (!s->enabled_reference || sender != APPS_IPCC_CLIENT ||
        recipient != NPU_IPCC_CLIENT || signal != SMP2P_SIGNAL) {
        qemu_log_mask(LOG_UNIMP, TYPE_QCOM_NPU_SMP2P
                      ": unsupported IPCC %u -> %u:%u; no reply\n",
                      sender, recipient, signal);
        return;
    }
    if (s->kicks != UINT64_MAX) {
        s->kicks++;
    }
    if (!npu_items(s, &in, &out) || !out ||
        !npu_smp2p_header(in, true) || !npu_smp2p_header(out, false)) {
        qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_NPU_SMP2P
                      ": invalid or absent SMP2P heap/item; no reply\n");
        return;
    }
    if (s->valid_kicks != UINT64_MAX) {
        s->valid_kicks++;
    }
    first = !s->protocol_open;
    s->protocol_open = true;
    previous_features = ldl_le_p(in + 4) >> 8;
    features = (ldl_le_p(out + 4) >> 8) & SMP2P_FEATURE_SSR_ACK;
    previous_flags = ldl_le_p(in + 16);
    flags = previous_flags & SMP2P_RESTART_DONE;
    if (features && (ldl_le_p(out + 16) & SMP2P_RESTART_DONE)) {
        flags |= SMP2P_RESTART_ACK;
    }
    stl_le_p(in + 4, 1 | (features << 8));
    stl_le_p(in + 16, flags);
    npu_dirty(s, in + 4, 16);
    s->outbound_state = 0;
    for (unsigned i = 0; i < lduw_le_p(out + 14); i++) {
        const uint8_t *entry = out + SMP2P_HEADER + SMP2P_ENTRY_BYTES * i;
        static const char master[16] = "master-kernel";

        if (!memcmp(entry, master, sizeof(master))) {
            s->outbound_state = ldl_le_p(entry + 16);
        }
    }
    /* State bit zero is force-stop, not a request for a fabricated FW ACK. */
    if (first || features != previous_features || flags != previous_flags) {
        npu_notify(s);
    }
}

static MemTxResult npu_version_read(void *opaque, hwaddr offset,
                                    uint64_t *value, unsigned size,
                                    MemTxAttrs attrs)
{
    QcomNpuSmp2pState *s = opaque;

    *value = 0;
    if (!s->enabled_reference || offset || size != 4 ||
        !s->power_known || !s->power_on || !clock_get_hz(s->core_clock)) {
        if (s->revision_rejects != UINT64_MAX) {
            s->revision_rejects++;
        }
        qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_NPU_SMP2P
                      ": core revision access while disabled/unpowered/unclocked\n");
        return MEMTX_ERROR;
    }
    if (s->revision_reads != UINT64_MAX) {
        s->revision_reads++;
    }
    *value = s->reference_version;
    return MEMTX_OK;
}

static MemTxResult npu_version_write(void *opaque, hwaddr offset,
                                     uint64_t value, unsigned size,
                                     MemTxAttrs attrs)
{
    qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_NPU_SMP2P
                  ": core revision is read-only\n");
    return MEMTX_ERROR;
}

static const MemoryRegionOps npu_version_ops = {
    .read_with_attrs = npu_version_read,
    .write_with_attrs = npu_version_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 4, .max_access_size = 4, .unaligned = false },
    .impl = { .min_access_size = 4, .max_access_size = 4, .unaligned = false },
};

static void npu_power_known(void *opaque, int n, int level)
{
    QCOM_NPU_SMP2P(opaque)->power_known = !!level;
}

static void npu_power_on(void *opaque, int n, int level)
{
    QCOM_NPU_SMP2P(opaque)->power_on = !!level;
}

enum { Q_KICKS, Q_VALID, Q_NOTIFICATIONS, Q_OPEN, Q_OUTBOUND, Q_READS,
       Q_REJECTS };

static void npu_get(Object *obj, Visitor *v, const char *name,
                     void *opaque, Error **errp)
{
    QcomNpuSmp2pState *s = QCOM_NPU_SMP2P(obj);
    uint64_t value;

    switch (GPOINTER_TO_UINT(opaque)) {
    case Q_KICKS: value = s->kicks; break;
    case Q_VALID: value = s->valid_kicks; break;
    case Q_NOTIFICATIONS: value = s->notifications; break;
    case Q_OPEN:
        visit_type_bool(v, name, &s->protocol_open, errp);
        return;
    case Q_OUTBOUND: value = s->outbound_state; break;
    case Q_READS: value = s->revision_reads; break;
    case Q_REJECTS: value = s->revision_rejects; break;
    default: g_assert_not_reached();
    }
    visit_type_uint64(v, name, &value, errp);
}

/* Test-only external remote changes exercise the same RAM + IPCC path. */
static void npu_test_remote(Object *obj, Visitor *v, const char *name,
                             void *opaque, Error **errp)
{
    QcomNpuSmp2pState *s = QCOM_NPU_SMP2P(obj);
    uint32_t value, old;
    uint8_t *in, *out, *field;
    bool restart = GPOINTER_TO_UINT(opaque);

    if (!visit_type_uint32(v, name, &value, errp)) {
        return;
    }
    if (!s->enabled_reference || (restart && value > 1) ||
        !npu_items(s, &in, &out) || !npu_smp2p_header(in, true) ||
        lduw_le_p(in + 14) != 1 ||
        memcmp(in + 20, "slave-kernel", sizeof("slave-kernel"))) {
        error_setg(errp, "NPU remote injection requires the intact reference item");
        return;
    }
    field = in + (restart ? 16 : 36);
    old = ldl_le_p(field);
    if (restart) {
        value = (old & SMP2P_RESTART_ACK) | value;
    }
    stl_le_p(field, value);
    npu_dirty(s, field, 4);
    if (s->protocol_open && value != old) {
        npu_notify(s);
    }
}

static void npu_reset(Object *obj, ResetType type)
{
    QcomNpuSmp2pState *s = QCOM_NPU_SMP2P(obj);

    s->protocol_open = false;
    s->outbound_state = 0;
    s->kicks = s->valid_kicks = s->notifications = 0;
    s->revision_reads = s->revision_rejects = 0;
    /* RAM comes from the reset loader; GPIO and clock inputs are providers'. */
}

static int npu_post_load(void *opaque, int version_id)
{
    QcomNpuSmp2pState *s = opaque;

    if (s->valid_kicks > s->kicks ||
        (s->protocol_open && !s->valid_kicks) ||
        (!s->enabled_reference && (s->protocol_open || s->outbound_state ||
                                   s->kicks || s->valid_kicks ||
                                   s->notifications || s->revision_reads))) {
        error_report(TYPE_QCOM_NPU_SMP2P ": inconsistent migrated peer state");
        return -EINVAL;
    }
    return 0;
}

static const VMStateDescription vmstate_npu = {
    .name = TYPE_QCOM_NPU_SMP2P,
    .version_id = 1,
    .minimum_version_id = 1,
    .post_load = npu_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(profile, QcomNpuSmp2pState),
        VMSTATE_UINT32_EQUAL(reference_version, QcomNpuSmp2pState),
        VMSTATE_BOOL(power_known, QcomNpuSmp2pState),
        VMSTATE_BOOL(power_on, QcomNpuSmp2pState),
        VMSTATE_CLOCK(core_clock, QcomNpuSmp2pState),
        VMSTATE_BOOL(protocol_open, QcomNpuSmp2pState),
        VMSTATE_UINT32(outbound_state, QcomNpuSmp2pState),
        VMSTATE_UINT64(kicks, QcomNpuSmp2pState),
        VMSTATE_UINT64(valid_kicks, QcomNpuSmp2pState),
        VMSTATE_UINT64(notifications, QcomNpuSmp2pState),
        VMSTATE_UINT64(revision_reads, QcomNpuSmp2pState),
        VMSTATE_UINT64(revision_rejects, QcomNpuSmp2pState),
        VMSTATE_END_OF_LIST()
    },
};

static void npu_realize(DeviceState *dev, Error **errp)
{
    QcomNpuSmp2pState *s = QCOM_NPU_SMP2P(dev);

    s->profile = s->enabled_reference;
    if (!s->enabled_reference) {
        return;
    }
    if (!s->ipcc || !s->ram || !memory_region_is_ram(s->ram) ||
        memory_region_is_rom(s->ram) ||
        memory_region_size(s->ram) < SMEM_RAM_OFFSET + QCOM_SMEM_SIZE) {
        error_setg(errp, TYPE_QCOM_NPU_SMP2P ": requires ordinary SMEM RAM and IPCC");
        return;
    }
    qcom_ipcc_add_peer(s->ipcc, NPU_IPCC_CLIENT, npu_kick, s, errp);
}

static void npu_init(Object *obj)
{
    QcomNpuSmp2pState *s = QCOM_NPU_SMP2P(obj);
    static const char *const names[] = {
        "doorbell-count", "valid-kick-count", "notification-count",
        "protocol-open", "outbound-state", "revision-read-count",
        "revision-reject-count",
    };

    memory_region_init_io(&s->core_version_mmio, obj, &npu_version_ops, s,
                           TYPE_QCOM_NPU_SMP2P ".revision", 4);
    sysbus_init_mmio(SYS_BUS_DEVICE(s), &s->core_version_mmio);
    s->core_clock = qdev_init_clock_in(DEVICE(s), "core", NULL, NULL, 0);
    qdev_init_gpio_in_named(DEVICE(s), npu_power_known, "power-known", 1);
    qdev_init_gpio_in_named(DEVICE(s), npu_power_on, "power-on", 1);
    for (unsigned i = 0; i < ARRAY_SIZE(names); i++) {
        object_property_add(obj, names[i], i == Q_OPEN ? "bool" : "uint64",
                             npu_get, NULL, NULL, GUINT_TO_POINTER(i));
    }
    if (qtest_enabled()) {
        object_property_add(obj, "qtest-remote-state", "uint32", NULL,
                             npu_test_remote, NULL, GUINT_TO_POINTER(0));
        object_property_add(obj, "qtest-remote-restart", "uint32", NULL,
                             npu_test_remote, NULL, GUINT_TO_POINTER(1));
    }
}

static const Property npu_properties[] = {
    DEFINE_PROP_BOOL("enabled-reference", QcomNpuSmp2pState,
                     enabled_reference, false),
    DEFINE_PROP_UINT32("reference-version", QcomNpuSmp2pState,
                       reference_version, 0),
    DEFINE_PROP_LINK("ram", QcomNpuSmp2pState, ram,
                     TYPE_MEMORY_REGION, MemoryRegion *),
    DEFINE_PROP_LINK("ipcc", QcomNpuSmp2pState, ipcc,
                     TYPE_QCOM_IPCC, DeviceState *),
};

static void npu_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);
    ResettableClass *rc = RESETTABLE_CLASS(klass);

    dc->desc = "Explicit NPU SMP2P transport and probe reference";
    dc->realize = npu_realize;
    dc->vmsd = &vmstate_npu;
    dc->user_creatable = false;
    device_class_set_props(dc, npu_properties);
    rc->phases.enter = npu_reset;
}

static const TypeInfo npu_info = {
    .name = TYPE_QCOM_NPU_SMP2P,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(QcomNpuSmp2pState),
    .instance_init = npu_init,
    .class_init = npu_class_init,
};

static void npu_register_types(void)
{
    type_register_static(&npu_info);
}
type_init(npu_register_types)
