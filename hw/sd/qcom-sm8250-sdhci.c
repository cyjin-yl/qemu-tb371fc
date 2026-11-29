/*
 * SM8250 SDHC2 v5 register layout and power interrupt controller.
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * The command, FIFO, DMA, card and host interrupt paths are QEMU's SDHCI
 * implementation.  This device adds the documented Qualcomm v5 register
 * layout.  It is an explicit digital reference profile, not a measured
 * SDHC revision or analogue DLL model.  No card is created by the board.
 */
#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-clock.h"
#include "hw/core/qdev-properties.h"
#include "hw/sd/qcom-sm8250-sdhci.h"
#include "migration/vmstate.h"
#include "sdhci-internal.h"

#define DLL_CONFIG          0x200
#define DLL_STATUS          0x208
#define VENDOR_SPEC         0x20c
#define VENDOR_FUNC2        0x210
#define ADMA_ERR_ADDR0      0x214
#define ADMA_ERR_ADDR1      0x218
#define VENDOR_CAP0         0x21c
#define DDR_200_CFG         0x224
#define PWR_STATUS          0x240
#define PWR_MASK            0x244
#define PWR_CLEAR           0x248
#define PWR_CTL             0x24c
#define VENDOR_SPEC3        0x250
#define DLL_CONFIG2         0x254
#define DLL_CONFIG3         0x258
#define DDR_CONFIG          0x25c
#define MCI_FIFO_CNT        0x308
#define MCI_VERSION         0x318
#define MCI_GENERICS        0x320
#define MCI_STATUS          0x324
#define IP_CATALOG          0x328
#define TESTBUS_CONFIG      0x32c
#define SDCC_DEBUG          0x358
#define MCI_DATA_CNT        0x35c
#define DLL_USR_CTL         0x388

#define BUS_OFF             BIT(0)
#define BUS_ON              BIT(1)
#define IO_LOW              BIT(2)
#define IO_HIGH             BIT(3)
#define PWR_BITS            0xf
#define DLL_EN              BIT(16)
#define DLL_PDN             BIT(29)
#define DLL_RST             BIT(30)
#define DLL_LOCK            BIT(7)
#define DDR_DLL_LOCK        BIT(11)
#define HC_SW_RST_REQ       BIT(21)
#define HOSTCTL2_1V8        BIT(3)

static void qcom_sdhci_power_update(QcomSm8250SdhciState *s)
{
    qemu_set_irq(s->power_irq,
                 !!(s->regs[PWR_STATUS / 4] & s->regs[PWR_MASK / 4]));
}

static uint32_t qcom_sdhci_dll_status(QcomSm8250SdhciState *s)
{
    uint32_t cfg = s->regs[DLL_CONFIG / 4];
    bool locked = (cfg & DLL_EN) && !(cfg & (DLL_PDN | DLL_RST)) &&
                  clock_get_hz(s->core_clk);

    /* Digital lock follows its actual input and enable/reset state. */
    if (!locked) {
        return 0;
    }
    return DLL_LOCK | ((s->regs[DDR_200_CFG / 4] & BIT(0)) ? DDR_DLL_LOCK : 0);
}

static bool qcom_sdhci_vendor_rw(hwaddr addr)
{
    switch (addr) {
    case DLL_CONFIG:
    case VENDOR_SPEC:
    case VENDOR_FUNC2:
    case VENDOR_CAP0:
    case DDR_200_CFG:
    case VENDOR_SPEC3:
    case DLL_CONFIG2:
    case DLL_CONFIG3:
    case DDR_CONFIG:
    case TESTBUS_CONFIG:
    case DLL_USR_CTL:
        return true;
    default:
        return false;
    }
}

static bool qcom_sdhci_accepts(void *opaque, hwaddr addr, unsigned size,
                             bool is_write, MemTxAttrs attrs)
{
    if (addr < SDHC_REGISTERS_MAP_SIZE) {
        return (size == 1 || size == 2 || size == 4) &&
               !(addr & (size - 1)) && addr + size <= SDHC_REGISTERS_MAP_SIZE;
    }
    /* Both the vendor 4.19 and upstream drivers use byte power accesses. */
    if (addr == PWR_STATUS || addr == PWR_MASK ||
        addr == PWR_CLEAR || addr == PWR_CTL) {
        return (size == 1 || size == 4) &&
               (!is_write || addr != PWR_STATUS);
    }
    if (size != 4 || (addr & 3)) {
        return false;
    }
    if (qcom_sdhci_vendor_rw(addr)) {
        return true;
    }
    switch (addr) {
    case DLL_STATUS:
    case ADMA_ERR_ADDR0:
    case ADMA_ERR_ADDR1:
    case MCI_FIFO_CNT:
    case MCI_VERSION:
    case MCI_GENERICS:
    case MCI_STATUS:
    case IP_CATALOG:
    case SDCC_DEBUG:
    case MCI_DATA_CNT:
        return !is_write;
    default:
        return false;
    }
}

static MemTxResult qcom_sdhci_read(void *opaque, hwaddr addr, uint64_t *value,
                                 unsigned size, MemTxAttrs attrs)
{
    QcomSm8250SdhciState *s = opaque;

    if (addr < SDHC_REGISTERS_MAP_SIZE) {
        return memory_region_dispatch_read(&s->sdhci.iomem, addr, value,
                                            size_memop(size) | MO_LE, attrs);
    }
    switch (addr) {
    case DLL_STATUS:
        *value = qcom_sdhci_dll_status(s);
        break;
    case MCI_VERSION:
        *value = s->reference_core_version;
        break;
    case MCI_GENERICS:
        *value = BIT(29); /* switchable I/O signalling voltage */
        break;
    case MCI_DATA_CNT:
        *value = s->sdhci.data_count;
        break;
    case MCI_FIFO_CNT:
    case MCI_STATUS:
    case IP_CATALOG:
    case SDCC_DEBUG:
    case ADMA_ERR_ADDR0:
    case ADMA_ERR_ADDR1:
    case PWR_CLEAR:
        *value = 0;
        break;
    default:
        *value = s->regs[addr / 4];
        break;
    }
    return MEMTX_OK;
}

static MemTxResult qcom_sdhci_write(void *opaque, hwaddr addr, uint64_t value,
                                  unsigned size, MemTxAttrs attrs)
{
    QcomSm8250SdhciState *s = opaque;
    uint32_t val = value;

    if (addr < SDHC_REGISTERS_MAP_SIZE) {
        uint8_t old_power = s->requested_power;
        bool old_1v8 = s->requested_1v8;
        MemTxResult ret = memory_region_dispatch_write(&s->sdhci.iomem,
                              addr, value, size_memop(size) | MO_LE, attrs);

        if (ret != MEMTX_OK) {
            return ret;
        }
        /*
         * The Qualcomm power request goes to the PMIC even with no card.
         * Generic SDHCI filters its own POWER_ON in that case; using the
         * filtered value here would lose the request and deadlock the
         * vendor driver's power completion wait.
         */
        if (addr <= SDHC_PWRCON && addr + size > SDHC_PWRCON) {
            s->requested_power = (value >> (8 * (SDHC_PWRCON - addr))) & 0xf;
        }
        if (addr <= 0x3e && addr + size > 0x3e) {
            s->requested_1v8 = !!((value >> (8 * (0x3e - addr))) & HOSTCTL2_1V8);
        }
        if (addr <= 0x2f && addr + size > 0x2f &&
            ((value >> (8 * (0x2f - addr))) & BIT(0))) {
            s->requested_power = 0;
            s->requested_1v8 = false;
        }
        if ((old_power ^ s->requested_power) & SDHC_POWER_ON) {
            s->regs[PWR_STATUS / 4] |= (s->requested_power & SDHC_POWER_ON) ?
                                       BUS_ON : BUS_OFF;
        }
        if (old_1v8 != s->requested_1v8) {
            s->regs[PWR_STATUS / 4] |= s->requested_1v8 ?
                                       IO_LOW : IO_HIGH;
        }
        qcom_sdhci_power_update(s);
        return MEMTX_OK;
    }
    switch (addr) {
    case PWR_MASK:
        s->regs[addr / 4] = val & PWR_BITS;
        qcom_sdhci_power_update(s);
        break;
    case PWR_CLEAR:
        s->regs[PWR_STATUS / 4] &= ~(val & PWR_BITS);
        qcom_sdhci_power_update(s);
        break;
    case PWR_CTL:
        /* ACK results do not clear pending status; CLEAR is independently W1C. */
        s->regs[addr / 4] = val & PWR_BITS;
        break;
    case VENDOR_FUNC2:
        s->regs[addr / 4] = val & ~HC_SW_RST_REQ;
        break;
    case VENDOR_CAP0:
        s->regs[addr / 4] = val;
        s->sdhci.capareg = (s->sdhci.capareg & ~UINT64_C(0xffffffff)) | val;
        break;
    default:
        s->regs[addr / 4] = val;
        break;
    }
    return MEMTX_OK;
}

static const MemoryRegionOps qcom_sdhci_ops = {
    .read_with_attrs = qcom_sdhci_read,
    .write_with_attrs = qcom_sdhci_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = {
        .min_access_size = 1,
        .max_access_size = 4,
        .unaligned = false,
        .accepts = qcom_sdhci_accepts,
    },
    .impl = { .min_access_size = 1, .max_access_size = 4 },
};

static void qcom_sdhci_reset(DeviceState *dev)
{
    QcomSm8250SdhciState *s = QCOM_SM8250_SDHCI(dev);

    memset(s->regs, 0, sizeof(s->regs));
    s->regs[VENDOR_SPEC / 4] = 0xa1c;
    s->regs[DLL_CONFIG / 4] = DLL_PDN;
    s->regs[DLL_CONFIG3 / 4] = 0x10;
    s->regs[DLL_USR_CTL / 4] = 0x10800;
    s->regs[DDR_CONFIG / 4] = 0x80040873;
    s->regs[VENDOR_CAP0 / 4] = SDHC_CAPAB_REG_DEFAULT;
    s->sdhci.capareg = SDHC_CAPAB_REG_DEFAULT;
    s->requested_power = 0;
    s->requested_1v8 = false;
    qcom_sdhci_power_update(s);
}

static int qcom_sdhci_post_load(void *opaque, int version_id)
{
    QcomSm8250SdhciState *s = opaque;

    if ((s->regs[PWR_STATUS / 4] | s->regs[PWR_MASK / 4] |
         s->regs[PWR_CTL / 4] | s->requested_power) & ~PWR_BITS) {
        return -EINVAL;
    }
    s->sdhci.capareg = (s->sdhci.capareg & ~UINT64_C(0xffffffff)) |
                       s->regs[VENDOR_CAP0 / 4];
    qcom_sdhci_power_update(s);
    return 0;
}

static const VMStateDescription vmstate_qcom_sdhci = {
    .name = TYPE_QCOM_SM8250_SDHCI,
    .version_id = 1,
    .minimum_version_id = 1,
    .post_load = qcom_sdhci_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_ARRAY(regs, QcomSm8250SdhciState, 0x400 / 4),
        VMSTATE_UINT8(requested_power, QcomSm8250SdhciState),
        VMSTATE_BOOL(requested_1v8, QcomSm8250SdhciState),
        VMSTATE_END_OF_LIST(),
    },
};

static void qcom_sdhci_realize(DeviceState *dev, Error **errp)
{
    QcomSm8250SdhciState *s = QCOM_SM8250_SDHCI(dev);
    SysBusDevice *sbd = SYS_BUS_DEVICE(dev);

    if (!sysbus_realize(SYS_BUS_DEVICE(&s->sdhci), errp)) {
        return;
    }
    memory_region_init_io(&s->mmio, OBJECT(s), &qcom_sdhci_ops, s,
                           TYPE_QCOM_SM8250_SDHCI, 0x1000);
    sysbus_init_mmio(sbd, &s->mmio);
    sysbus_pass_irq(sbd, SYS_BUS_DEVICE(&s->sdhci));
    sysbus_init_irq(sbd, &s->power_irq);
}

static void qcom_sdhci_init(Object *obj)
{
    QcomSm8250SdhciState *s = QCOM_SM8250_SDHCI(obj);

    object_initialize_child(obj, "sdhci", &s->sdhci, TYPE_SYSBUS_SDHCI);
    qdev_prop_set_uint8(DEVICE(&s->sdhci), "sd-spec-version", 3);
    qdev_prop_set_uint8(DEVICE(&s->sdhci), "uhs", UHS_I);
    s->iface_clk = qdev_init_clock_in(DEVICE(s), "iface-clk", NULL, NULL, 0);
    s->core_clk = qdev_init_clock_in(DEVICE(s), "core-clk", NULL, NULL, 0);
}

static const Property qcom_sdhci_properties[] = {
    DEFINE_PROP_UINT32("reference-core-version", QcomSm8250SdhciState,
                       reference_core_version, 0x10000034),
};

static void qcom_sdhci_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);

    dc->desc = "SM8250 SDHC2 digital reference controller";
    dc->realize = qcom_sdhci_realize;
    device_class_set_legacy_reset(dc, qcom_sdhci_reset);
    device_class_set_props(dc, qcom_sdhci_properties);
    dc->vmsd = &vmstate_qcom_sdhci;
}

static const TypeInfo qcom_sdhci_info = {
    .name = TYPE_QCOM_SM8250_SDHCI,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(QcomSm8250SdhciState),
    .instance_init = qcom_sdhci_init,
    .class_init = qcom_sdhci_class_init,
};

static void qcom_sdhci_register_types(void)
{
    type_register_static(&qcom_sdhci_info);
}
type_init(qcom_sdhci_register_types)
