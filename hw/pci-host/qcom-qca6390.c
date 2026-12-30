/*
 * QCA6390 enumeration and reset-state MHI/BHI registers.
 * SPDX-License-Identifier: GPL-2.0-only
 *
 * Linux v6.12 drivers/bus/mhi/common.h and drivers/net/wireless/ath/ath11k/
 * {pci,mhi}.c describe the register layout, BAR index and channel count.
 * The aperture size and offsets advertised by this model are a software ABI.
 */
#include "qemu/osdep.h"
#include "hw/pci-host/qcom-sm8250-pcie.h"
#include "hw/pci/pci_device.h"
#include "hw/pci/pcie.h"
#include "qemu/log.h"
#include "qemu/module.h"

OBJECT_DECLARE_SIMPLE_TYPE(Qca6390State, QCOM_QCA6390)

enum {
    MHI_CFG = 0x10, MHI_CHDBOFF = 0x18, MHI_ERDBOFF = 0x20,
    MHI_BHIOFF = 0x28, MHI_CTRL = 0x38, MHI_STATUS = 0x48,
    MHI_CCABAP = 0x58, MHI_ECABAP = 0x60, MHI_CRCBAP = 0x68,
    MHI_CHDB = 0x400, MHI_ERDB = 0x800, BHI = 0x1000,
    BHI_IMGADDR = BHI + 0x08, BHI_IMGSIZE = BHI + 0x10,
    BHI_INTVEC = BHI + 0x20, BHI_STATUS = BHI + 0x2c,
};

typedef struct QcaRegisters {
    uint32_t contexts[6]; /* channel, event and command ring base pairs */
    uint32_t image[3];    /* BHI image address pair and size */
    uint32_t intvec;
} QcaRegisters;

struct Qca6390State {
    PCIDevice parent_obj;
    MemoryRegion bar;
    QcaRegisters regs;
};

static uint32_t *qca_staging(QcaRegisters *regs, hwaddr off)
{
    if (off >= MHI_CCABAP && off <= MHI_CRCBAP + 4) {
        return &regs->contexts[(off - MHI_CCABAP) / 4];
    }
    if (off >= BHI_IMGADDR && off <= BHI_IMGSIZE) {
        return &regs->image[(off - BHI_IMGADDR) / 4];
    }
    return off == BHI_INTVEC ? &regs->intvec : NULL;
}

static MemTxResult qca_read(void *opaque, hwaddr off, uint64_t *value,
                            unsigned size, MemTxAttrs attrs)
{
    Qca6390State *s = opaque;
    uint32_t *reg = qca_staging(&s->regs, off);

    *value = 0;
    if (reg) {
        *value = *reg;
        return MEMTX_OK;
    }
    switch (off) {
    case MHI_CFG:
        *value = 128;
        break;
    case MHI_CHDBOFF:
        *value = MHI_CHDB;
        break;
    case MHI_ERDBOFF:
        *value = MHI_ERDB;
        break;
    case MHI_BHIOFF:
        *value = BHI;
        break;
    case MHI_CTRL:
    case MHI_STATUS:
    case BHI_STATUS:
        break; /* RESET, no READY, no image transfer */
    default:
        qemu_log_mask(LOG_UNIMP, TYPE_QCOM_QCA6390
                      ": unsupported read at 0x%" HWADDR_PRIx "\n", off);
        return MEMTX_ERROR;
    }
    return MEMTX_OK;
}

static MemTxResult qca_write(void *opaque, hwaddr off, uint64_t value,
                             unsigned size, MemTxAttrs attrs)
{
    Qca6390State *s = opaque;
    uint32_t *reg = qca_staging(&s->regs, off);

    if (reg) {
        *reg = value;
        return MEMTX_OK;
    }
    if (off == MHI_CTRL && value == BIT(1)) {
        memset(&s->regs, 0, sizeof(s->regs));
        return MEMTX_OK;
    }
    /* No command, channel, event or image doorbell can issue DMA. */
    qemu_log_mask(LOG_UNIMP, TYPE_QCOM_QCA6390
                  ": unsupported write at 0x%" HWADDR_PRIx "\n", off);
    return MEMTX_ERROR;
}

static const MemoryRegionOps qca_ops = {
    .read_with_attrs = qca_read,
    .write_with_attrs = qca_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 4, .max_access_size = 4 },
    .impl = { .min_access_size = 4, .max_access_size = 4 },
};

static void qca_reset(DeviceState *dev)
{
    Qca6390State *s = QCOM_QCA6390(dev);

    memset(&s->regs, 0, sizeof(s->regs));
}

static void qca_realize(PCIDevice *dev, Error **errp)
{
    Qca6390State *s = QCOM_QCA6390(dev);

    /* The internal bus is private. Guests see a downstream endpoint. */
    if (pcie_cap_init(dev, 0x70, PCI_EXP_TYPE_ENDPOINT, 0, errp) < 0) {
        return;
    }
    memory_region_init_io(&s->bar, OBJECT(dev), &qca_ops, s,
                          "qca6390-bar0", QCOM_SM8250_PCIE_MEM_SIZE);
    pci_register_bar(dev, 0, PCI_BASE_ADDRESS_MEM_TYPE_64, &s->bar);
}

static void qca_class_init(ObjectClass *klass, const void *data)
{
    PCIDeviceClass *pc = PCI_DEVICE_CLASS(klass);
    DeviceClass *dc = DEVICE_CLASS(klass);

    pc->vendor_id = 0x17cb;
    pc->device_id = 0x1101;
    pc->subsystem_vendor_id = 0x17cb;
    pc->subsystem_id = 0x0108;
    pc->class_id = PCI_CLASS_NETWORK_OTHER;
    pc->realize = qca_realize;
    pc->exit = pcie_cap_exit;
    dc->user_creatable = false;
    device_class_set_legacy_reset(dc, qca_reset);
}

static const TypeInfo qca_info = {
    .name = TYPE_QCOM_QCA6390,
    .parent = TYPE_PCI_DEVICE,
    .instance_size = sizeof(Qca6390State),
    .class_init = qca_class_init,
    .interfaces = (const InterfaceInfo[]) {
        { INTERFACE_PCIE_DEVICE },
        { }
    },
};

static void qca_register_types(void)
{
    type_register_static(&qca_info);
}
type_init(qca_register_types)
