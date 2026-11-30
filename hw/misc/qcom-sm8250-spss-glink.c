/* SPDX-License-Identifier: GPL-2.0-only */
/*
 * Historical standalone GLINK reference, retained for source provenance only.
 * This file is not built or registered by the current machine. The active
 * provider is qcom-sm8250-spss-irq-mask with spss-glink-reference=on; see
 * tb371fc/docs/spss-glink.md. Do not restore this second register owner.
 */
/*
 * SM8250 APSS-to-SPSS GLINK descriptor registers and outbound notification.
 *
 * Lenovo qcom_glink_spss.c publishes a 64-bit SMEM physical address and a
 * 32-bit length. qcom-apcs-ipc-mailbox.c then writes BIT(channel) to the
 * outbound SPCS doorbell. Keep those guest-produced values; do not consume
 * the FIFO or manufacture the missing SP peer's response.
 */
#include "qemu/osdep.h"
#include "hw/misc/qcom-sm8250-spss-glink.h"
#include "migration/vmstate.h"
#include "qapi/visitor.h"
#include "qemu/log.h"
#include "qemu/module.h"

enum {
    SPSS_GLINK_ADDR,
    SPSS_GLINK_SIZE,
    SPSS_GLINK_TX,
    SPSS_GLINK_REGIONS,
};

typedef struct SpssGlinkRegister {
    MemoryRegion iomem;
    QcomSm8250SpssGlinkState *owner;
    unsigned index;
} SpssGlinkRegister;

struct QcomSm8250SpssGlinkState {
    SysBusDevice parent_obj;
    SpssGlinkRegister regs[SPSS_GLINK_REGIONS];
    uint64_t descriptor_addr;
    uint32_t descriptor_size;
    uint32_t tx_pending;
};

static MemTxResult spss_glink_bad_access(SpssGlinkRegister *reg,
                                       hwaddr offset, unsigned size,
                                       bool write)
{
    qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_SM8250_SPSS_GLINK
                  ": unsupported %s register=%u offset=0x%" HWADDR_PRIx
                  " size=%u\n", write ? "write" : "read",
                  reg->index, offset, size);
    return MEMTX_ERROR;
}

static MemTxResult spss_glink_read(void *opaque, hwaddr offset,
                                 uint64_t *value, unsigned size,
                                 MemTxAttrs attrs)
{
    SpssGlinkRegister *reg = opaque;
    QcomSm8250SpssGlinkState *s = reg->owner;

    *value = 0;
    if (!offset && reg->index == SPSS_GLINK_ADDR && size == 8) {
        *value = s->descriptor_addr;
        return MEMTX_OK;
    }
    if (!offset && reg->index == SPSS_GLINK_SIZE && size == 4) {
        *value = s->descriptor_size;
        return MEMTX_OK;
    }
    /* The outbound doorbell has no source-backed MMIO readback operation. */
    return spss_glink_bad_access(reg, offset, size, false);
}

static MemTxResult spss_glink_write(void *opaque, hwaddr offset,
                                  uint64_t value, unsigned size,
                                  MemTxAttrs attrs)
{
    SpssGlinkRegister *reg = opaque;
    QcomSm8250SpssGlinkState *s = reg->owner;

    if (!offset && reg->index == SPSS_GLINK_ADDR && size == 8) {
        s->descriptor_addr = value;
        return MEMTX_OK;
    }
    if (!offset && reg->index == SPSS_GLINK_SIZE && size == 4) {
        s->descriptor_size = value;
        return MEMTX_OK;
    }
    if (!offset && reg->index == SPSS_GLINK_TX && size == 4) {
        /*
         * This is an APSS request to the SP. With no SP consumer, pending
         * bits remain set until reset. Do not signal the APSS QSEE RX IRQ.
         */
        s->tx_pending |= value;
        return MEMTX_OK;
    }
    return spss_glink_bad_access(reg, offset, size, true);
}

static const MemoryRegionOps spss_glink_ops = {
    .read_with_attrs = spss_glink_read,
    .write_with_attrs = spss_glink_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
    .impl = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
};

static void spss_glink_reset(DeviceState *dev)
{
    QcomSm8250SpssGlinkState *s = QCOM_SM8250_SPSS_GLINK(dev);

    s->descriptor_addr = 0;
    s->descriptor_size = 0;
    s->tx_pending = 0;
}

static const VMStateDescription vmstate_spss_glink = {
    .name = TYPE_QCOM_SM8250_SPSS_GLINK,
    .version_id = 1,
    .minimum_version_id = 1,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT64(descriptor_addr, QcomSm8250SpssGlinkState),
        VMSTATE_UINT32(descriptor_size, QcomSm8250SpssGlinkState),
        VMSTATE_UINT32(tx_pending, QcomSm8250SpssGlinkState),
        VMSTATE_END_OF_LIST()
    },
};

static void spss_glink_tx_pending_get(Object *obj, Visitor *v,
                                    const char *name, void *opaque,
                                    Error **errp)
{
    QcomSm8250SpssGlinkState *s = QCOM_SM8250_SPSS_GLINK(obj);
    uint32_t pending = s->tx_pending;

    visit_type_uint32(v, name, &pending, errp);
}

static void spss_glink_init(Object *obj)
{
    QcomSm8250SpssGlinkState *s = QCOM_SM8250_SPSS_GLINK(obj);
    static const char *const names[] = { "addr", "size", "tx" };

    for (unsigned i = 0; i < SPSS_GLINK_REGIONS; i++) {
        SpssGlinkRegister *reg = &s->regs[i];
        g_autofree char *name =
            g_strdup_printf(TYPE_QCOM_SM8250_SPSS_GLINK ".%s", names[i]);

        reg->owner = s;
        reg->index = i;
        memory_region_init_io(&reg->iomem, obj, &spss_glink_ops, reg,
                              name, i == SPSS_GLINK_ADDR ? 8 : 4);
        sysbus_init_mmio(SYS_BUS_DEVICE(s), &reg->iomem);
    }
    object_property_add(obj, "tx-pending", "uint32",
                        spss_glink_tx_pending_get, NULL, NULL, NULL);
}

static void spss_glink_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);

    dc->desc = "SM8250 SPSS GLINK descriptor and outbound notification latches";
    dc->vmsd = &vmstate_spss_glink;
    device_class_set_legacy_reset(dc, spss_glink_reset);
}

static const TypeInfo spss_glink_info = {
    .name = TYPE_QCOM_SM8250_SPSS_GLINK,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(QcomSm8250SpssGlinkState),
    .instance_init = spss_glink_init,
    .class_init = spss_glink_class_init,
};

static void spss_glink_register_types(void)
{
    type_register_static(&spss_glink_info);
}
type_init(spss_glink_register_types)
