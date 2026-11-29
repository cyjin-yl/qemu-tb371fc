/* SPDX-License-Identifier: GPL-2.0-only */
/*
 * Explicit SM8250 PCIe empty-port digital reference.
 *
 * Register consumer: Lenovo kernel 9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1,
 * drivers/pci/controller/pci-msm.c. PHY programming profiles and apertures:
 * the unchanged captured TB371FC DT, recorded in pcie-captured-inputs.json.
 *
 * This is a bounded control-path model, not an endpoint, analog PHY, PCI
 * configuration bus, DMA engine or interrupt producer. A complete captured
 * PHY program can qualify a digital reference clock; link-up remains false.
 * DBI ID matches QEMU's existing virtual DesignWare root (abcd:16c3), not a
 * measured tablet identity. Unknown registers and unsupported accesses fail.
 */
#include "qemu/osdep.h"
#include "hw/misc/qcom-sm8250-pcie-empty.h"
#include "hw/core/clock.h"
#include "hw/core/qdev-clock.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/resettable.h"
#include "migration/vmstate.h"
#include "qapi/error.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "qemu/timer.h"

#define PHY_MAX 136
#define PARF_COUNT 14
#define DBI_COUNT 9
#define QUALIFY_NS 1000
#define PHY_NOT_READY BIT(6)

typedef struct PciePhyWrite {
    uint16_t offset;
    uint8_t value;
} PciePhyWrite;

#include "qcom-sm8250-pcie-empty-data.inc"

typedef struct PcieReg {
    uint16_t offset;
    uint32_t mask;
} PcieReg;

static const PcieReg parf_regs[PARF_COUNT] = {
    { 0x000, 0x365e },       /* SYS_CTRL: the captured enable fields */
    { 0x020, BIT(5) },       /* PM_CTRL */
    { 0x040, BIT(0) },       /* PHY_CTRL */
    { 0x174, BIT(4) },       /* MHI_CLOCK_RESET_CTRL */
    { 0x1a8, UINT32_MAX },   /* AXI_MSTR_WR_ADDR_HALT, configuration only */
    { 0x1b0, BIT(8) | BIT(10) | BIT(11) }, /* LTSSM */
    { 0x224, 0 },           /* INT_ALL_STATUS, no interrupt source */
    { 0x228, UINT32_MAX },   /* INT_ALL_CLEAR, W1C */
    { 0x22c, UINT32_MAX },   /* INT_ALL_MASK */
    { 0x230, 0 },           /* STATUS, no fabricated completion */
    { 0x2b0, BIT(1) | BIT(3) }, /* CLKREQ_OVERRIDE */
    { 0x350, 0 },           /* DBI_BASE_ADDR, fixed at captured zero */
    { 0x358, UINT32_MAX },   /* SLV_ADDR_SPACE_SIZE, no outbound mapping */
    { 0x1000, 7 },          /* DEVICE_TYPE, only reset/RC supported */
};

static const PcieReg dbi_regs[DBI_COUNT] = {
    { 0x000, 0 },           /* QEMU virtual root identity, RO */
    { 0x078, 0xffff },      /* Device Control; upper Status stays zero */
    { 0x080, 0xffff },      /* Link Control; no negotiated link status */
    { 0x0a0, 0x000f },      /* Link Control 2 target speed */
    { 0x154, UINT32_MAX },  /* Vendor preset, protected by DBI_RO_WR_EN */
    { 0x80c, 0x21f00 },     /* GEN2_CTRL: FTS and speed-change request */
    { 0x890, BIT(0) },      /* GEN3_RELATED */
    { 0x8a8, BIT(5) },      /* GEN3_EQ_CONTROL */
    { 0x8bc, BIT(0) },      /* DBI_RO_WR_EN */
};

typedef struct PcieWindow {
    QcomSM8250PCIeEmptyState *state;
    unsigned kind;
} PcieWindow;

struct QcomSM8250PCIeEmptyState {
    SysBusDevice parent_obj;
    MemoryRegion regions[4];
    PcieWindow windows[4];
    Clock *iface, *aux, *ref, *refgen, *pipe_in, *pipe_out;
    QEMUTimer *timer;
    uint32_t port, migrated_port;
    uint32_t parf[PARF_COUNT], dbi[DBI_COUNT], elbi_control;
    uint32_t phy[PHY_MAX];
    uint8_t written[PHY_MAX];
    int64_t deadline;
    bool core_reset, phy_reset, powered, ready, updating;
};

static const PciePhyWrite *pcie_phy_profile(QcomSM8250PCIeEmptyState *s,
                                         unsigned *count)
{
    if (s->port == 0) {
        *count = ARRAY_SIZE(pcie_phy0);
        return pcie_phy0;
    }
    *count = ARRAY_SIZE(pcie_phy1);
    return pcie_phy1;
}

static int pcie_phy_index(QcomSM8250PCIeEmptyState *s, hwaddr addr)
{
    unsigned count;
    const PciePhyWrite *profile = pcie_phy_profile(s, &count);
    for (unsigned i = 0; i < count; i++) {
        if (profile[i].offset == addr) {
            return i;
        }
    }
    return -1;
}

static int pcie_reg_index(const PcieReg *regs, unsigned count, hwaddr addr)
{
    for (unsigned i = 0; i < count; i++) {
        if (regs[i].offset == addr) {
            return i;
        }
    }
    return -1;
}

static bool pcie_can_qualify(QcomSM8250PCIeEmptyState *s)
{
    unsigned count;
    const PciePhyWrite *profile = pcie_phy_profile(s, &count);
    if (!s->powered || s->core_reset || s->phy_reset ||
        !clock_get(s->ref) || !clock_get(s->aux) || !clock_get(s->refgen)) {
        return false;
    }
    for (unsigned i = 0; i < count; i++) {
        if (!s->written[i] || s->phy[i] != profile[i].value) {
            return false;
        }
    }
    return true;
}

static void pcie_update(QcomSM8250PCIeEmptyState *s)
{
    if (s->updating) {
        return;
    }
    s->updating = true;
    if (!pcie_can_qualify(s)) {
        s->ready = false;
        s->deadline = -1;
        timer_del(s->timer);
    } else if (!s->ready && s->deadline < 0) {
        /* Digital ordering delay, not an analog lock-time measurement. */
        s->deadline = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + QUALIFY_NS;
        timer_mod(s->timer, s->deadline);
    }
    /*
     * An explicit XO-period carrier represents availability only. It does not
     * assert a physical PIPE frequency or a trained/negotiated link.
     */
    clock_update(s->pipe_out, s->ready ? clock_get(s->ref) : 0);
    s->updating = false;
}

static void pcie_timer(void *opaque)
{
    QcomSM8250PCIeEmptyState *s = opaque;
    s->deadline = -1;
    s->ready = pcie_can_qualify(s);
    pcie_update(s);
}

static void pcie_clock(void *opaque, ClockEvent event)
{
    pcie_update(opaque);
}

static void pcie_clear_core(QcomSM8250PCIeEmptyState *s)
{
    memset(s->parf, 0, sizeof(s->parf));
    memset(s->dbi, 0, sizeof(s->dbi));
    s->parf[1] = BIT(5);
    s->parf[2] = BIT(0);
    s->elbi_control = 0;
}

static void pcie_clear_phy(QcomSM8250PCIeEmptyState *s)
{
    memset(s->phy, 0, sizeof(s->phy));
    memset(s->written, 0, sizeof(s->written));
}

static void pcie_reset_line(void *opaque, int n, int level)
{
    QcomSM8250PCIeEmptyState *s = opaque;
    if (n == 0) {
        s->core_reset = !!level;
        if (level) {
            pcie_clear_core(s);
        }
    } else {
        s->phy_reset = !!level;
        if (level) {
            pcie_clear_phy(s);
        }
    }
    pcie_update(s);
}

static void pcie_power_line(void *opaque, int n, int level)
{
    QcomSM8250PCIeEmptyState *s = opaque;
    s->powered = !!level;
    if (!level) {
        pcie_clear_core(s);
        pcie_clear_phy(s);
    }
    pcie_update(s);
}

static MemTxResult pcie_bad(PcieWindow *w, hwaddr addr, unsigned size, bool write)
{
    qemu_log_mask(LOG_UNIMP, TYPE_QCOM_SM8250_PCIE_EMPTY
                  ": port%u region%u unsupported %s +0x%" HWADDR_PRIx
                  " size%u\n", w->state->port, w->kind,
                  write ? "write" : "read", addr, size);
    return MEMTX_ERROR;
}

static bool pcie_access(QcomSM8250PCIeEmptyState *s, unsigned size, hwaddr addr)
{
    return size == 4 && !(addr & 3) && s->powered &&
           !s->core_reset && clock_get(s->iface);
}

static MemTxResult pcie_read(void *opaque, hwaddr addr, uint64_t *value,
                            unsigned size, MemTxAttrs attrs)
{
    PcieWindow *w = opaque;
    QcomSM8250PCIeEmptyState *s = w->state;
    int i;
    *value = 0;
    if (!pcie_access(s, size, addr)) {
        return pcie_bad(w, addr, size, false);
    }
    switch (w->kind) {
    case 0:
        i = pcie_reg_index(parf_regs, PARF_COUNT, addr);
        if (i < 0) {
            return pcie_bad(w, addr, size, false);
        }
        *value = s->parf[i];
        break;
    case 1:
        if (addr == (s->port ? 0xa14 : 0x814)) {
            *value = s->ready && clock_get(s->pipe_in) ? 0 : PHY_NOT_READY;
            break;
        }
        i = pcie_phy_index(s, addr);
        if (i < 0) {
            return pcie_bad(w, addr, size, false);
        }
        *value = s->phy[i];
        break;
    case 2:
        i = pcie_reg_index(dbi_regs, DBI_COUNT, addr);
        if (i < 0) {
            return pcie_bad(w, addr, size, false);
        }
        *value = addr ? s->dbi[i] : UINT32_C(0xabcd16c3);
        break;
    case 3:
        if (addr == 4) {
            *value = s->elbi_control;
        } else if (addr != 8) {
            return pcie_bad(w, addr, size, false);
        }
        /* SYS_STTS: Detect.Quiet, XMLH_LINK_UP=0, no endpoint attached. */
        break;
    default:
        g_assert_not_reached();
    }
    return MEMTX_OK;
}

static MemTxResult pcie_write(void *opaque, hwaddr addr, uint64_t value,
                             unsigned size, MemTxAttrs attrs)
{
    PcieWindow *w = opaque;
    QcomSM8250PCIeEmptyState *s = w->state;
    int i;
    if (!pcie_access(s, size, addr)) {
        return pcie_bad(w, addr, size, true);
    }
    switch (w->kind) {
    case 0:
        i = pcie_reg_index(parf_regs, PARF_COUNT, addr);
        if (i < 0 || value & ~((uint64_t)parf_regs[i].mask)) {
            return pcie_bad(w, addr, size, true);
        }
        if (addr == 0x224 || addr == 0x230 ||
            (addr == 0x1000 && value != 0 && value != 4)) {
            return pcie_bad(w, addr, size, true);
        }
        if (addr != 0x228) {
            s->parf[i] = value;
        }
        break;
    case 1:
        i = pcie_phy_index(s, addr);
        if (s->phy_reset || i < 0 || value > UINT8_MAX) {
            return pcie_bad(w, addr, size, true);
        }
        s->phy[i] = value;
        s->written[i] = 1;
        pcie_update(s);
        break;
    case 2:
        i = pcie_reg_index(dbi_regs, DBI_COUNT, addr);
        if (i < 0) {
            return pcie_bad(w, addr, size, true);
        }
        if (addr == 0) {
            /*
             * The pinned driver RMWs DBI offset zero while setting its EQ
             * control. PCI vendor/device IDs remain RO, as in a real config
             * header; accepting that write must not change the identity.
             */
            break;
        }
        if (value & ~((uint64_t)dbi_regs[i].mask) ||
            (addr == 0x154 && !(s->dbi[8] & 1))) {
            return pcie_bad(w, addr, size, true);
        }
        s->dbi[i] = value;
        break;
    case 3:
        if (addr != 4 || value & ~UINT64_C(1)) {
            return pcie_bad(w, addr, size, true);
        }
        s->elbi_control = value;
        break;
    default:
        g_assert_not_reached();
    }
    return MEMTX_OK;
}

static const MemoryRegionOps pcie_ops = {
    .read_with_attrs = pcie_read,
    .write_with_attrs = pcie_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
    .impl = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
};

static void pcie_reset(Object *obj, ResetType type)
{
    QcomSM8250PCIeEmptyState *s = QCOM_SM8250_PCIE_EMPTY(obj);
    pcie_clear_core(s);
    pcie_clear_phy(s);
    pcie_update(s);
}

static int pcie_pre_save(void *opaque)
{
    QcomSM8250PCIeEmptyState *s = opaque;
    s->migrated_port = s->port;
    return 0;
}

static int pcie_post_load(void *opaque, int version_id)
{
    QcomSM8250PCIeEmptyState *s = opaque;
    unsigned count;
    pcie_phy_profile(s, &count);
    if (s->migrated_port != s->port || s->deadline < -1 ||
        s->elbi_control > 1 || (s->ready && s->deadline != -1) ||
        (s->ready && !pcie_can_qualify(s))) {
        return -EINVAL;
    }
    for (unsigned i = 0; i < PHY_MAX; i++) {
        if (s->written[i] > 1 || s->phy[i] > UINT8_MAX ||
            (!s->written[i] && s->phy[i]) ||
            ((!s->powered || s->phy_reset || i >= count) &&
             (s->written[i] || s->phy[i]))) {
            return -EINVAL;
        }
    }
    for (unsigned i = 0; i < PARF_COUNT; i++) {
        uint32_t reset_value = i == 1 ? BIT(5) : i == 2 ? BIT(0) : 0;
        if ((s->parf[i] & ~parf_regs[i].mask) ||
            ((!s->powered || s->core_reset) && s->parf[i] != reset_value)) {
            return -EINVAL;
        }
    }
    if (s->parf[7] || (s->parf[13] != 0 && s->parf[13] != 4)) {
        return -EINVAL;
    }
    for (unsigned i = 0; i < DBI_COUNT; i++) {
        if ((s->dbi[i] & ~dbi_regs[i].mask) ||
            ((!s->powered || s->core_reset) && s->dbi[i])) {
            return -EINVAL;
        }
    }
    if ((!s->powered || s->core_reset) && s->elbi_control) {
        return -EINVAL;
    }
    if (pcie_can_qualify(s) && !s->ready && s->deadline < 0) {
        return -EINVAL;
    }
    timer_del(s->timer);
    if (s->deadline >= 0) {
        if (!pcie_can_qualify(s)) {
            return -EINVAL;
        }
        timer_mod(s->timer, s->deadline);
    }
    pcie_update(s);
    return 0;
}

static const VMStateDescription vmstate_pcie_empty = {
    .name = TYPE_QCOM_SM8250_PCIE_EMPTY,
    .version_id = 1,
    .minimum_version_id = 1,
    .pre_save = pcie_pre_save,
    .post_load = pcie_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32(migrated_port, QcomSM8250PCIeEmptyState),
        VMSTATE_UINT32_ARRAY(parf, QcomSM8250PCIeEmptyState, PARF_COUNT),
        VMSTATE_UINT32_ARRAY(dbi, QcomSM8250PCIeEmptyState, DBI_COUNT),
        VMSTATE_UINT32(elbi_control, QcomSM8250PCIeEmptyState),
        VMSTATE_UINT32_ARRAY(phy, QcomSM8250PCIeEmptyState, PHY_MAX),
        VMSTATE_UINT8_ARRAY(written, QcomSM8250PCIeEmptyState, PHY_MAX),
        VMSTATE_INT64(deadline, QcomSM8250PCIeEmptyState),
        VMSTATE_BOOL(core_reset, QcomSM8250PCIeEmptyState),
        VMSTATE_BOOL(phy_reset, QcomSM8250PCIeEmptyState),
        VMSTATE_BOOL(powered, QcomSM8250PCIeEmptyState),
        VMSTATE_BOOL(ready, QcomSM8250PCIeEmptyState),
        VMSTATE_CLOCK(iface, QcomSM8250PCIeEmptyState),
        VMSTATE_CLOCK(aux, QcomSM8250PCIeEmptyState),
        VMSTATE_CLOCK(ref, QcomSM8250PCIeEmptyState),
        VMSTATE_CLOCK(refgen, QcomSM8250PCIeEmptyState),
        VMSTATE_CLOCK(pipe_in, QcomSM8250PCIeEmptyState),
        VMSTATE_END_OF_LIST()
    },
};

static const Property pcie_properties[] = {
    DEFINE_PROP_UINT32("port-index", QcomSM8250PCIeEmptyState, port, 0),
};

static bool pcie_ready_get(Object *obj, Error **errp)
{
    return QCOM_SM8250_PCIE_EMPTY(obj)->ready;
}

static bool pcie_link_get(Object *obj, Error **errp)
{
    return false;
}

static void pcie_realize(DeviceState *dev, Error **errp)
{
    QcomSM8250PCIeEmptyState *s = QCOM_SM8250_PCIE_EMPTY(dev);
    static const char *names[] = { "parf", "phy", "dbi", "elbi" };
    hwaddr sizes[] = { 0x3000, s->port ? 0x2000 : 0x1000, 0xf1d, 0xa8 };
    if (s->port > 1) {
        error_setg(errp, "PCIe empty reference supports captured ports 0 and 1");
        return;
    }
    for (unsigned i = 0; i < ARRAY_SIZE(names); i++) {
        g_autofree char *name = g_strdup_printf(TYPE_QCOM_SM8250_PCIE_EMPTY
                                               "/%s", names[i]);
        s->windows[i].state = s;
        s->windows[i].kind = i;
        memory_region_init_io(&s->regions[i], OBJECT(dev), &pcie_ops,
                              &s->windows[i], name, sizes[i]);
        sysbus_init_mmio(SYS_BUS_DEVICE(dev), &s->regions[i]);
    }
    pcie_clear_core(s);
    pcie_update(s);
}

static void pcie_init(Object *obj)
{
    QcomSM8250PCIeEmptyState *s = QCOM_SM8250_PCIE_EMPTY(obj);
    DeviceState *dev = DEVICE(obj);
    s->deadline = -1;
    s->timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, pcie_timer, s);
    s->pipe_out = qdev_init_clock_out(dev, "pipe-source");
    s->iface = qdev_init_clock_in(dev, "iface", pcie_clock, s, ClockUpdate);
    s->aux = qdev_init_clock_in(dev, "aux", pcie_clock, s, ClockUpdate);
    s->ref = qdev_init_clock_in(dev, "ref", pcie_clock, s, ClockUpdate);
    s->refgen = qdev_init_clock_in(dev, "refgen", pcie_clock, s, ClockUpdate);
    s->pipe_in = qdev_init_clock_in(dev, "pipe", pcie_clock, s, ClockUpdate);
    qdev_init_gpio_in_named(dev, pcie_reset_line, "reset", 2);
    qdev_init_gpio_in_named(dev, pcie_power_line, "power", 1);
    object_property_add_bool(obj, "phy-qualified", pcie_ready_get, NULL);
    object_property_add_bool(obj, "link-up", pcie_link_get, NULL);
}

static void pcie_finalize(Object *obj)
{
    QcomSM8250PCIeEmptyState *s = QCOM_SM8250_PCIE_EMPTY(obj);
    timer_free(s->timer);
}

static void pcie_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);
    ResettableClass *rc = RESETTABLE_CLASS(klass);
    dc->desc = "SM8250 bounded PCIe controller/PHY reference with empty ports";
    dc->realize = pcie_realize;
    dc->vmsd = &vmstate_pcie_empty;
    device_class_set_props(dc, pcie_properties);
    rc->phases.hold = pcie_reset;
}

static const TypeInfo pcie_info = {
    .name = TYPE_QCOM_SM8250_PCIE_EMPTY,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(QcomSM8250PCIeEmptyState),
    .instance_init = pcie_init,
    .instance_finalize = pcie_finalize,
    .class_init = pcie_class_init,
};

static void pcie_register_types(void)
{
    type_register_static(&pcie_info);
}

type_init(pcie_register_types)
