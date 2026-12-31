/*
 * Qualcomm SM8250 RC0 digital initialization, empty by default.
 * SPDX-License-Identifier: GPL-2.0-only
 *
 * Contract: Lenovo kernel 9d8abebf, pci-msm.c and kona-pcie.dtsi. The PHY
 * whitelist covers that RC0 sequence. A bounded digital initialization event
 * supplies the 125 MHz QMP PIPE interface specified by Linux v6.12. This is
 * not an analog calibration, PCIe endpoint, Wi-Fi or secure firmware model.
 *
 * The existing DesignWare model forces link-up on several status reads and
 * cannot represent this absent-endpoint configuration without changing its
 * shared behavior. Link status here requires a trained PHY and a child.
 */
#include "qemu/osdep.h"
#include "hw/pci-host/qcom-sm8250-pcie.h"
#include "hw/core/clock.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-clock.h"
#include "hw/core/resettable.h"
#include "migration/vmstate.h"
#include "hw/core/qdev-properties.h"
#include "hw/pci/msi.h"
#include "hw/pci/pci.h"
#include "hw/pci/pci_device.h"
#include "hw/pci/pci_host.h"
#include "migration/blocker.h"
#include "qapi/error.h"
#include "qemu/cutils.h"
#include "qemu/log.h"
#include "system/qtest.h"
#include "qemu/module.h"
#include "qemu/timer.h"

#define PHY_RESET 0x800
#define PHY_STATUS 0x814
#define PHY_POWER 0x840
#define PHY_START 0x844
#define PHY_NOT_READY BIT(6)
#define PHY_DELAY_NS 1000000
#define PHY_PIPE_HZ 125000000
#define IATU_WINDOWS 8
#define IATU_WORDS 7
#define LTSSM_ENABLE BIT(8)
#define LTSSM_DETECT_QUIET 0
#define LTSSM_DISABLED 0x19
#define LTSSM_L0 0x11
#define CFG0_HOST_TYPE "tb371fc-rc0-host"
#define CFG0_TEST_TYPE "tb371fc-rc0-config-test-endpoint"
#define CFG0_TEST_ID 0x8250
#define DBI_BUS_NUMBERS 0x018
#define DBI_BUS_NUMBERS_MASK UINT32_C(0x00ffffff)
/* DesignWare's MSI receiver: address pair; enable, mask and W1C status of vectors 0-31. */
#define DBI_MSI 0x820
enum { MSI_LOW, MSI_HIGH, MSI_ENABLE, MSI_MASK, MSI_STATUS, MSI_WORDS };
#define IRQ_MASK UINT32_C(0x7ffffffe)

typedef struct PciePhyRegister {
    uint16_t offset;
    uint8_t reference_value;
} PciePhyRegister;

#include "qcom-sm8250-pcie-phy.inc"

typedef struct PcieRegister {
    uint16_t offset;
    uint32_t writable;
    uint32_t reset;
} PcieRegister;

/* Full-width scalar fields stay full-width where the source gives no mask. */
static const PcieRegister parf_registers[] = {
    { 0x000, UINT32_MAX, 0 },          /* SYS_CTRL */
    { 0x020, BIT(5), 0 },             /* PM_CTRL */
    { 0x024, 0, 0 },                  /* PM_STTS: no low-power transition */
    { 0x040, BIT(0), 1 },             /* PHY_CTRL: PHY held down */
    { 0x174, BIT(4), 0 },             /* MHI_CLOCK_RESET_CTRL */
    { 0x1a8, UINT32_MAX, 0 },          /* AXI_MSTR_WR_ADDR_HALT */
    { 0x1b0, LTSSM_ENABLE, 0 },        /* LTSSM control; state is derived */
    { 0x224, 0, 0 },                  /* INT_ALL_STATUS */
    { 0x228, IRQ_MASK, 0 },            /* INT_ALL_CLEAR: W1C */
    { 0x22c, IRQ_MASK, 0 },            /* INT_ALL_MASK */
    { 0x230, 0, 0 },                  /* STATUS: flush acknowledgement */
    { 0x2b0, BIT(1) | BIT(3), 0 },     /* CLKREQ_OVERRIDE */
    { 0x350, UINT32_MAX, 0 },          /* DBI_BASE_ADDR */
    { 0x358, UINT32_MAX, 0 },          /* SLV_ADDR_SPACE_SIZE */
    { 0x1000, 7, 0 },                 /* DEVICE_TYPE: RC is 4 */
};

/* Supported root identity from the pinned pci-msm-rc driver, a reference ID. */
static const PcieRegister dbi_registers[] = {
    { 0x000, 0, 0x010817cb },          /* VID/DID, PCI writes ignored */
    { 0x004, 0x000007ff, 0 },         /* COMMAND; no DMA without an EP */
    { 0x008, 0, 0x06040000 },         /* PCI bridge class */
    { 0x00c, 0x0000ffff, 0x00010000 }, /* header type 1 */
    { 0x034, 0, 0x70 },              /* PCIe capability pointer */
    { 0x070, 0, 0x00420010 },         /* v2 root port, no next capability */
    { 0x078, 0x00007fff, 0 },         /* device control/status */
    { 0x080, 0x0000ffff, 0 },         /* link control; DLL derived on read */
    { 0x098, 0x0000ffff, 0 },         /* device control 2 */
    { 0x0a0, 0x0000ffff, 3 },         /* target link speed: Gen3 */
    { 0x154, UINT32_MAX, 0 },         /* Gen3 preset, guarded by RO_WR_EN */
    { 0x710, UINT32_MAX, 0 },         /* port link control; no forced UP */
    { 0x72c, 0, 0 },                 /* PHY debug: link-up bit stays zero */
    { 0x80c, UINT32_MAX, 0 },         /* Gen2 control */
    { 0x890, UINT32_MAX, 0 },         /* Gen3 related */
    { 0x8a8, UINT32_MAX, 0 },         /* Gen3 EQ control */
    { 0x8bc, BIT(0), 0 },            /* DBI RO write enable */
};

/*
 * What Linux writes and Android's driver leaves alone: the bases of DBI and
 * iATU, which have to be where they are, and the table that gives a bus
 * number its stream of the SMMU. The model's endpoint has no SMMU behind it,
 * so the table is only kept. A second array keeps the migration format.
 */
#define PARF_DBI_BASE        0x350
#define PARF_SID_CONFIG      0x2c00
#define PARF_SID_TABLE       0x2000
#define PARF_SID_WORDS       256
static const struct {
    uint16_t offset;
    uint32_t value, reset;         /* the only value other than 0 */
} parf_bases[] = {
    { 0x354, 0, 0 },                  /* DBI_BASE_ADDR_HI */
    { 0x35c, 0x80000000, 0 },         /* SLV_ADDR_SPACE_SIZE_HI */
    { 0x634, 0x60001000, 0 },         /* ATU_BASE_ADDR */
    { 0x638, 0, 0 },                  /* ATU_BASE_ADDR_HI */
    { PARF_SID_CONFIG, 1, 1 },        /* BDF_TO_SID_CFG: bypass */
};

enum { PARF, PHY, DBI, ELBI, IATU, CONF, ECAM, PCIE_BANKS };

typedef struct PcieBank {
    MemoryRegion memory;
    QcomSm8250PcieState *s;
    unsigned index;
} PcieBank;

struct QcomSm8250PcieState {
    SysBusDevice parent_obj;
    PcieBank bank[PCIE_BANKS];
    Clock *clocks[QCOM_PCIE_CLOCKS];
    Clock *pipe_out;
    qemu_irq irq, msi_irq;
    QEMUTimer *timer;
    uint32_t profile;
    uint32_t parf[ARRAY_SIZE(parf_registers)];
    uint32_t dbi[ARRAY_SIZE(dbi_registers)];
    uint32_t parf_base[ARRAY_SIZE(parf_bases)];
    uint32_t sid_table[PARF_SID_WORDS];
    uint32_t iatu[IATU_WINDOWS * IATU_WORDS];
    uint32_t bus_numbers;
    uint32_t msi[MSI_WORDS];
    bool cfg0_test;
    bool qca6390;
    uint32_t mem_window;
    MemoryRegion outbound, outbound_window;
    PCIDevice *cfg0_endpoint;
    MemoryRegion cfg0_mem, cfg0_io;
    Error *cfg0_migration_blocker;
    uint8_t phy[ARRAY_SIZE(pcie_phy_registers)];
    uint8_t seen[ARRAY_SIZE(pcie_phy_registers)];
    uint8_t gates;
    bool power;
    bool core_reset;
    bool phy_reset;
    bool perst_n;
    bool digital_ready;
    bool flush_complete;
    int64_t deadline;
    bool updating;
    bool update_pending;
    bool loading;
};

static int register_index(const PcieRegister *table, size_t count, hwaddr off)
{
    for (size_t i = 0; i < count; i++) {
        if (table[i].offset == off) {
            return i;
        }
    }
    return -1;
}

static int phy_index(hwaddr off)
{
    for (size_t i = 0; i < ARRAY_SIZE(pcie_phy_registers); i++) {
        if (pcie_phy_registers[i].offset == off) {
            return i;
        }
    }
    return -1;
}

static uint32_t *parf_extra(QcomSm8250PcieState *s, hwaddr off)
{
    if (off >= PARF_SID_TABLE && off < PARF_SID_TABLE + PARF_SID_WORDS * 4 &&
        !(off & 3)) {
        return &s->sid_table[(off - PARF_SID_TABLE) / 4];
    }
    for (size_t i = 0; i < ARRAY_SIZE(parf_bases); i++) {
        if (parf_bases[i].offset == off) {
            return &s->parf_base[i];
        }
    }
    return NULL;
}

static bool parf_extra_valid(hwaddr off, uint32_t v)
{
    for (size_t i = 0; i < ARRAY_SIZE(parf_bases); i++) {
        if (parf_bases[i].offset == off) {
            return v == 0 || v == parf_bases[i].value;
        }
    }
    return true;
}

static bool parf_extra_is_reset(QcomSm8250PcieState *s)
{
    for (size_t i = 0; i < ARRAY_SIZE(parf_bases); i++) {
        if (s->parf_base[i] != parf_bases[i].reset) {
            return false;
        }
    }
    return buffer_is_zero(s->sid_table, sizeof(s->sid_table));
}

static void clear_parf_extra(QcomSm8250PcieState *s)
{
    for (size_t i = 0; i < ARRAY_SIZE(parf_bases); i++) {
        s->parf_base[i] = parf_bases[i].reset;
    }
    memset(s->sid_table, 0, sizeof(s->sid_table));
}

static uint32_t parf_value(QcomSm8250PcieState *s, hwaddr off)
{
    int i = register_index(parf_registers, ARRAY_SIZE(parf_registers), off);

    assert(i >= 0);
    return s->parf[i];
}

static uint8_t phy_value(QcomSm8250PcieState *s, hwaddr off)
{
    int i = phy_index(off);

    assert(i >= 0);
    return s->phy[i];
}

static unsigned phy_mask(hwaddr off)
{
    return off == PHY_RESET ? 1 :
           (off == PHY_POWER || off == PHY_START) ? 3 : 0xff;
}

static bool core_access(QcomSm8250PcieState *s)
{
    /* An unknown parent rate must not be mistaken for a closed local gate. */
    return s->power && !s->core_reset && (s->gates & BIT(QCOM_PCIE_CFG));
}

static bool phy_eligible(QcomSm8250PcieState *s)
{
    const unsigned required = BIT(QCOM_PCIE_CFG) | BIT(QCOM_PCIE_AUX) |
                              BIT(QCOM_PCIE_REF) | BIT(QCOM_PCIE_REFGEN);

    if (!s->power || s->core_reset || s->phy_reset ||
        (s->gates & required) != required ||
        !clock_get_hz(s->clocks[QCOM_PCIE_REF]) ||
        !clock_get_hz(s->clocks[QCOM_PCIE_AUX]) ||
        !clock_get_hz(s->clocks[QCOM_PCIE_REFGEN]) ||
        (parf_value(s, 0x040) & 1) || phy_value(s, PHY_RESET) ||
        phy_value(s, PHY_POWER) != 3 || phy_value(s, PHY_START) != 3) {
        return false;
    }
    for (size_t i = 0; i < ARRAY_SIZE(s->seen); i++) {
        /* Android's sequence has it, Linux 7.3's has not and links as well. */
        if (!s->seen[i] && pcie_phy_registers[i].offset != 0x574) {
            return false;
        }
    }
    return true;
}

static bool pcs_ready(QcomSm8250PcieState *s)
{
    return s->digital_ready && (s->gates & BIT(QCOM_PCIE_PIPE)) &&
           clock_get_hz(s->clocks[QCOM_PCIE_PIPE]);
}

static unsigned ltssm(QcomSm8250PcieState *s)
{
    const unsigned data_gates = BIT(QCOM_PCIE_MSTR) | BIT(QCOM_PCIE_SLV) |
                                BIT(QCOM_PCIE_SLV_Q2A);

    return core_access(s) && pcs_ready(s) && s->perst_n &&
           (s->gates & data_gates) == data_gates &&
           (parf_value(s, 0x1b0) & LTSSM_ENABLE) ?
           (s->cfg0_endpoint ? LTSSM_L0 : LTSSM_DETECT_QUIET) :
           LTSSM_DISABLED;
}

static uint32_t dbi_value(QcomSm8250PcieState *s, hwaddr off)
{
    return s->dbi[register_index(dbi_registers, ARRAY_SIZE(dbi_registers), off)];
}

/* The part of the RC0 MEM aperture that the bridge and one iATU window pass on.
 * Only identity mappings are implemented. */
static bool outbound_range(QcomSm8250PcieState *s, uint32_t *first, uint32_t *last)
{
    uint32_t base = (s->mem_window & 0xfff0) << 16;
    uint32_t limit = (s->mem_window & 0xfff00000) | 0xfffff;

    if (ltssm(s) != LTSSM_L0 || !(dbi_value(s, 4) & PCI_COMMAND_MEMORY)) {
        return false;
    }
    for (unsigned i = 0; i < IATU_WINDOWS; i++) {
        const uint32_t *v = &s->iatu[i * IATU_WORDS];

        if ((v[1] & BIT(31)) && v[0] == 0) {
            *first = MAX(base, v[2]);
            *last = MIN(limit, v[4]);
            return *first < *last;
        }
    }
    return false;
}

static void update_outbound(QcomSm8250PcieState *s)
{
    uint32_t first = 0, last = 0;
    bool on = outbound_range(s, &first, &last);

    memory_region_transaction_begin();
    memory_region_set_enabled(&s->outbound_window, on);
    if (on) {
        memory_region_set_size(&s->outbound_window, last - first + 1);
        memory_region_set_alias_offset(&s->outbound_window, first);
        memory_region_set_address(&s->outbound_window,
                                  first - QCOM_SM8250_PCIE_MEM_BASE);
    }
    memory_region_transaction_commit();
}

static void clear_msi(QcomSm8250PcieState *s)
{
    memset(s->msi, 0, sizeof(s->msi));
    s->msi[MSI_MASK] = UINT32_MAX;
}

static bool msi_is_reset(QcomSm8250PcieState *s)
{
    return !s->msi[MSI_LOW] && !s->msi[MSI_HIGH] && !s->msi[MSI_ENABLE] &&
           s->msi[MSI_MASK] == UINT32_MAX && !s->msi[MSI_STATUS];
}

static void update_msi(QcomSm8250PcieState *s)
{
    qemu_set_irq(s->msi_irq, !!(s->msi[MSI_STATUS] & s->msi[MSI_ENABLE] &
                                ~s->msi[MSI_MASK]));
}

/* The receiver takes the endpoint's writes to one address; they reach no memory. */
static void receive_msi(PCIDevice *dev, MSIMessage msg)
{
    Object *host = OBJECT(qdev_get_parent_bus(DEVICE(dev))->parent);
    QcomSm8250PcieState *s = QCOM_SM8250_PCIE(host->parent);
    uint64_t address = s->msi[MSI_LOW] | (uint64_t)s->msi[MSI_HIGH] << 32;

    /* An MSI is a write by the endpoint, which must be allowed to write. */
    if (!(pci_get_word(dev->config + PCI_COMMAND) & PCI_COMMAND_MASTER)) {
        return;
    }
    if (address && msg.address == address && msg.data < 32) {
        if (s->msi[MSI_ENABLE] & BIT(msg.data)) {
            s->msi[MSI_STATUS] |= BIT(msg.data);
            update_msi(s);
        }
        return;
    }
    qemu_log_mask(LOG_UNIMP, TYPE_QCOM_SM8250_PCIE
                  ": MSI to 0x%" PRIx64 " is not for the root complex\n", msg.address);
}

static void pcie_update_once(QcomSm8250PcieState *s)
{
    int64_t now;

    now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    if (!phy_eligible(s)) {
        s->digital_ready = false;
        s->deadline = -1;
    } else if (s->deadline >= 0 && s->deadline <= now) {
        s->digital_ready = true;
        s->deadline = -1;
    } else if (!s->digital_ready && s->deadline < 0 &&
               now <= INT64_MAX - PHY_DELAY_NS) {
        s->deadline = now + PHY_DELAY_NS;
    }
    /* An unrepresentable complete delay fails closed, never wraps to READY. */
    /* The consumer PIPE gate cannot be a prerequisite for its own parent. */
    clock_update_hz(s->pipe_out, s->digital_ready ? PHY_PIPE_HZ : 0);
    if (s->deadline >= 0) {
        timer_mod(s->timer, s->deadline);
    } else {
        timer_del(s->timer);
    }
    if (s->qca6390 && s->cfg0_endpoint) {
        update_outbound(s);
    }
    /* No interrupt sources of the core itself are implemented. */
    qemu_set_irq(s->irq, 0);
    update_msi(s);
}

static void pcie_update(QcomSm8250PcieState *s)
{
    if (s->loading) {
        return;
    }
    if (s->updating) {
        s->update_pending = true;
        return;
    }
    s->updating = true;
    /* Publishing PIPE may synchronously complete a GCC power/clock event.
     * Re-evaluate the resulting inputs instead of leaving the old output on.
     * The finite board graph normally settles in two or three passes.
     */
    for (unsigned pass = 0; pass < QCOM_PCIE_CLOCKS + 2; pass++) {
        s->update_pending = false;
        pcie_update_once(s);
        if (!s->update_pending) {
            break;
        }
    }
    if (s->update_pending) {
        qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_SM8250_PCIE
                      ": clock feedback did not settle; stopping PHY\n");
        s->digital_ready = false;
        s->deadline = -1;
        timer_del(s->timer);
        clock_update_hz(s->pipe_out, 0);
    }
    s->update_pending = false;
    s->updating = false;
}

static void pcie_timer(void *opaque)
{
    pcie_update(opaque);
}

static void pcie_clock(void *opaque, ClockEvent event)
{
    pcie_update(opaque);
}

/*
 * @reset_endpoint: also reset the CFG0 endpoint. This must only be done
 * outside of a reset phase: reached from the resettable enter handler, the
 * endpoint is already part of this device's subtree and the reset tree walk
 * has reset it on its own. A top-level pci_device_reset() there would re-enter
 * resettable_assert_reset() and trip its !enter_phase_in_progress assertion.
 */
static void clear_core(QcomSm8250PcieState *s, bool reset_endpoint)
{
    s->bus_numbers = 0;
    clear_msi(s);
    clear_parf_extra(s);
    s->mem_window = 0;
    if (reset_endpoint && s->cfg0_endpoint) {
        pci_device_reset(s->cfg0_endpoint);
    }
    for (size_t i = 0; i < ARRAY_SIZE(s->parf); i++) {
        s->parf[i] = parf_registers[i].reset;
    }
    for (size_t i = 0; i < ARRAY_SIZE(s->dbi); i++) {
        s->dbi[i] = dbi_registers[i].reset;
    }
    memset(s->iatu, 0, sizeof(s->iatu));
    s->flush_complete = false;
}

static void clear_phy(QcomSm8250PcieState *s)
{
    memset(s->phy, 0, sizeof(s->phy));
    memset(s->seen, 0, sizeof(s->seen));
    s->phy[phy_index(PHY_RESET)] = 1;
    s->digital_ready = false;
    s->deadline = -1;
}

static bool core_is_reset(QcomSm8250PcieState *s)
{
    if (s->bus_numbers || !msi_is_reset(s) || !parf_extra_is_reset(s)) {
        return false;
    }
    for (size_t i = 0; i < ARRAY_SIZE(s->parf); i++) {
        if (s->parf[i] != parf_registers[i].reset) {
            return false;
        }
    }
    for (size_t i = 0; i < ARRAY_SIZE(s->dbi); i++) {
        if (s->dbi[i] != dbi_registers[i].reset) {
            return false;
        }
    }
    for (size_t i = 0; i < ARRAY_SIZE(s->iatu); i++) {
        if (s->iatu[i]) {
            return false;
        }
    }
    return !s->flush_complete;
}

static bool phy_is_reset(QcomSm8250PcieState *s)
{
    for (size_t i = 0; i < ARRAY_SIZE(s->phy); i++) {
        unsigned reset = pcie_phy_registers[i].offset == PHY_RESET ? 1 : 0;

        if (s->seen[i] || s->phy[i] != reset) {
            return false;
        }
    }
    return !s->digital_ready && s->deadline == -1;
}

static void pcie_power(void *opaque, int n, int level)
{
    QcomSm8250PcieState *s = opaque;
    bool on = !!level;

    if (s->power && !on && !s->loading) {
        clear_core(s, true);
        clear_phy(s);
    }
    s->power = on;
    pcie_update(s);
}

static void pcie_core_reset(void *opaque, int n, int level)
{
    QcomSm8250PcieState *s = opaque;

    if (level && !s->core_reset && !s->loading) {
        clear_core(s, true);
    }
    s->core_reset = !!level;
    pcie_update(s);
}

static void pcie_phy_reset(void *opaque, int n, int level)
{
    QcomSm8250PcieState *s = opaque;

    if (level && !s->phy_reset && !s->loading) {
        clear_phy(s);
    }
    s->phy_reset = !!level;
    pcie_update(s);
}

static void pcie_perst(void *opaque, int n, int level)
{
    QcomSm8250PcieState *s = opaque;

    if (!level && s->perst_n && s->cfg0_endpoint) {
        pci_device_reset(s->cfg0_endpoint);
    }
    s->perst_n = !!level;
    pcie_update(s);
}

static void pcie_gate(void *opaque, int n, int level)
{
    QcomSm8250PcieState *s = opaque;

    s->gates = (s->gates & ~BIT(n)) | (level ? BIT(n) : 0);
    pcie_update(s);
}

static MemTxResult invalid_access(PcieBank *b, hwaddr off, bool write)
{
    static const char *const names[] = {
        "PARF", "PHY", "DBI", "ELBI", "iATU", "CONF", "ECAM",
    };

    qemu_log_mask(LOG_GUEST_ERROR,
                  TYPE_QCOM_SM8250_PCIE ": rejected %s %s at 0x%" HWADDR_PRIx
                  " (unknown, reserved, gated or invalid access)\n",
                  names[b->index], write ? "write" : "read", off);
    return MEMTX_ERROR;
}

static bool access_width(PcieBank *b, hwaddr off, unsigned size)
{
    bool config = b->index == DBI || b->index == CONF || b->index == ECAM;

    return config ? (size == 1 || size == 2 || size == 4) &&
                    !(off & (size - 1)) && (off & 3) + size <= 4 :
                    size == 4 && !(off & 3);
}

static bool iatu_valid(QcomSm8250PcieState *s, const uint32_t *v)
{
    if (v[0] & ~0x1f || v[1] & ~BIT(31)) {
        return false;
    }
    if (!(v[1] & BIT(31))) {
        return true; /* explicit staging, not an active address translation */
    }
    if (s->qca6390 && v[0] == 0) {
        return v[2] >= QCOM_SM8250_PCIE_MEM_BASE && !v[3] &&
               v[4] < QCOM_SM8250_PCIE_MEM_BASE + QCOM_SM8250_PCIE_MEM_SIZE &&
               v[4] > v[2] && !(v[2] & 0xfff) && (v[4] & 0xfff) == 0xfff &&
               v[5] == v[2] && !v[6];
    }
    return (v[0] == 4 || v[0] == 5) && v[3] == 0 &&
           v[2] >= QCOM_SM8250_PCIE_CONF_BASE &&
           v[4] < QCOM_SM8250_PCIE_CONF_BASE + QCOM_SM8250_PCIE_CONF_SIZE &&
           v[4] >= v[2] && !(v[2] & 0xfff) && (v[4] & 0xfff) == 0xfff &&
           !(v[5] & 0xfff);
}

static bool cfg0_address(QcomSm8250PcieState *s, hwaddr off,
                         unsigned size, uint32_t *cfg)
{
    uint64_t addr = QCOM_SM8250_PCIE_CONF_BASE + off;
    unsigned secondary = (s->bus_numbers >> 8) & 0xff;
    unsigned subordinate = (s->bus_numbers >> 16) & 0xff;

    if (!s->cfg0_endpoint || ltssm(s) != LTSSM_L0 ||
        !secondary || subordinate < secondary ||
        (s->qca6390 && (s->bus_numbers & 0xffff) != 0x0100)) {
        return false;
    }
    for (unsigned i = 0; i < IATU_WINDOWS; ++i) {
        const uint32_t *v = &s->iatu[i * IATU_WORDS];

        if (!(v[1] & BIT(31)) || addr < v[2] || addr + size - 1 > v[4]) {
            continue;
        }
        /* First matching outbound window owns the transaction. Linux v6.12
         * pcie-designware-host.c programs BDF in target bits [31:16].
         * The isolated endpoint is fixed at device 0, function 0. */
        if (v[0] != 4 || v[5] != secondary << 24 || v[6] ||
            addr - v[2] + size > PCIE_CONFIG_SPACE_SIZE) {
            return false;
        }
        *cfg = addr - v[2];
        return true;
    }
    return false;
}

/* Do not expose DBI implementation registers or iATU as other functions. */
static int ecam_bank(hwaddr off)
{
    if (off < PCIE_CONFIG_SPACE_SIZE) {
        return DBI;
    }
    if (off >= 0x100000 && off < 0x100000 + PCIE_CONFIG_SPACE_SIZE) {
        return CONF;
    }
    return -1;
}

static MemTxResult pcie_read(void *opaque, hwaddr off, uint64_t *value,
                             unsigned size, MemTxAttrs attrs)
{
    PcieBank *b = opaque;
    QcomSm8250PcieState *s = b->s;
    uint32_t v = 0;
    int bank = b->index == ECAM ? ecam_bank(off) : b->index;
    hwaddr word;
    int i;

    *value = 0;
    pcie_update(s);
    if (!access_width(b, off, size) || !core_access(s)) {
        return invalid_access(b, off, false);
    }
    if (b->index == ECAM) {
        off &= PCIE_CONFIG_SPACE_SIZE - 1;
    }
    word = off & ~3ULL;
    switch (bank) {
    case -1:
        v = UINT32_MAX;
        break;
    case PARF:
        if (parf_extra(s, off)) {
            v = *parf_extra(s, off);
            break;
        }
        i = register_index(parf_registers, ARRAY_SIZE(parf_registers), off);
        if (i < 0) {
            return invalid_access(b, off, false);
        }
        v = s->parf[i];
        if (off == 0x1b0) {
            v |= ltssm(s);
        } else if (off == 0x230) {
            v = s->flush_complete ? BIT(8) : 0;
        }
        break;
    case PHY:
        if (s->phy_reset) {
            return invalid_access(b, off, false);
        }
        if (off == PHY_STATUS) {
            v = pcs_ready(s) ? 0 : PHY_NOT_READY;
            break;
        }
        i = phy_index(off);
        if (i < 0) {
            return invalid_access(b, off, false);
        }
        /* POWER_DOWN_CONTROL's immediate readback remains valid at zero. */
        v = s->phy[i];
        break;
    case DBI:
        if (s->qca6390 && word == PCI_MEMORY_BASE) {
            v = s->mem_window;
            break;
        }
        if (word >= DBI_MSI && word < DBI_MSI + sizeof(s->msi) && b->index != ECAM) {
            v = s->msi[(word - DBI_MSI) / 4];
            break;
        }
        if (word == DBI_BUS_NUMBERS) {
            v = s->bus_numbers;
            break;
        }
        i = register_index(dbi_registers, ARRAY_SIZE(dbi_registers), word);
        if (b->index == ECAM && (i < 0 || word >= PCI_CONFIG_SPACE_SIZE)) {
            break; /* Unimplemented PCI config fields are hardwired zero. */
        }
        if (i < 0) {
            return invalid_access(b, off, false);
        }
        v = s->dbi[i];
        if (s->qca6390 && word == PCI_COMMAND) {
            v |= PCI_STATUS_CAP_LIST << 16;
        }
        if (ltssm(s) == LTSSM_L0) {
            v |= word == 0x72c ? BIT(4) : word == 0x80 ? BIT(29) : 0;
        }
        break;
    case ELBI:
        if (off != 4 && off != 8) {
            return invalid_access(b, off, false);
        }
        v = off == 8 ? ltssm(s) << 12 : 0;
        break;
    case IATU:
        if ((off & 0x1ff) / 4 >= IATU_WORDS) {
            return invalid_access(b, off, false);
        }
        v = s->iatu[(off / 0x200) * IATU_WORDS + (off & 0x1ff) / 4];
        break;
    case CONF: {
        uint32_t cfg;

        if (cfg0_address(s, off, size, &cfg)) {
            *value = pci_host_config_read_common(s->cfg0_endpoint, cfg,
                                                  pci_config_size(s->cfg0_endpoint),
                                                  size);
            return MEMTX_OK;
        }
        v = UINT32_MAX;
        break;
    }
    default:
        g_assert_not_reached();
    }
    *value = (v >> ((off & 3) * 8)) &
             (size == 4 ? UINT32_MAX : (1U << (size * 8)) - 1);
    return MEMTX_OK;
}

static MemTxResult pcie_write(void *opaque, hwaddr off, uint64_t value,
                              unsigned size, MemTxAttrs attrs)
{
    PcieBank *b = opaque;
    QcomSm8250PcieState *s = b->s;
    uint32_t v = value;
    int bank = b->index == ECAM ? ecam_bank(off) : b->index;
    hwaddr word;
    int i;

    pcie_update(s);
    if (!access_width(b, off, size) || !core_access(s)) {
        return invalid_access(b, off, true);
    }
    if (b->index == ECAM) {
        off &= PCIE_CONFIG_SPACE_SIZE - 1;
    }
    word = off & ~3ULL;
    switch (bank) {
    case -1:
        break;
    case PARF:
        if (parf_extra(s, off)) {
            if (!parf_extra_valid(off, v)) {
                return invalid_access(b, off, true);
            }
            *parf_extra(s, off) = v;
            break;
        }
        i = register_index(parf_registers, ARRAY_SIZE(parf_registers), off);
        if (i < 0 || !parf_registers[i].writable) {
            return invalid_access(b, off, true);
        }
        if (off == 0x1b0) {
            /* Read-only LTSSM state can accompany a normal RMW write. */
            if (v & ~(LTSSM_ENABLE | BIT(10) | 0x3f)) {
                return invalid_access(b, off, true);
            }
            if (v & BIT(10)) {
                s->flush_complete = true; /* no outstanding TLPs */
            }
            v &= LTSSM_ENABLE;
        }
        if ((v & ~parf_registers[i].writable) ||
            (off == 0x1000 && v != 0 && v != 4) ||
            (off == PARF_DBI_BASE && v != 0 && v != 0x60000000) ||
            (off == 0x358 && v != 0 && v != 0x4000000)) {
            return invalid_access(b, off, true);
        }
        if (off == 0x228) {
            break; /* no pending source */
        }
        s->parf[i] = v;
        break;
    case PHY:
        i = phy_index(off);
        if (s->phy_reset || i < 0 || (v & ~phy_mask(off))) {
            return invalid_access(b, off, true);
        }
        s->phy[i] = v;
        s->seen[i] = 1;
        break;
    case DBI: {
        uint32_t mask = (size == 4 ? UINT32_MAX :
                         (1U << (size * 8)) - 1) << ((off & 3) * 8);
        uint32_t supplied = v << ((off & 3) * 8);

        if (s->qca6390 && word == PCI_MEMORY_BASE) {
            mask &= 0xfff0fff0;
            s->mem_window = (s->mem_window & ~mask) | (supplied & mask);
            break;
        }
        if (word >= DBI_MSI && word < DBI_MSI + sizeof(s->msi) && b->index != ECAM) {
            unsigned reg = (word - DBI_MSI) / 4;

            if (reg == MSI_STATUS) {
                s->msi[reg] &= ~(supplied & mask);
            } else {
                s->msi[reg] = (s->msi[reg] & ~mask) | (supplied & mask);
            }
            break;
        }
        if (word == DBI_BUS_NUMBERS) {
            /* Type 1 bus-number bytes are RW; the PCIe latency byte is RO 0. */
            mask &= DBI_BUS_NUMBERS_MASK;
            s->bus_numbers = (s->bus_numbers & ~mask) | (supplied & mask);
            break;
        }

        i = register_index(dbi_registers, ARRAY_SIZE(dbi_registers), word);
        if (b->index == ECAM && (i < 0 || word >= PCI_CONFIG_SPACE_SIZE)) {
            break;
        }
        if (i < 0) {
            return invalid_access(b, off, true);
        }
        if (!dbi_registers[i].writable) {
            /* PCI config RO fields ignore writes. The vendor writes VID/DID. */
            if (word < 0x100) {
                break;
            }
            return invalid_access(b, off, true);
        }
        if (word == 0x154 &&
            !(s->dbi[register_index(dbi_registers,
                                   ARRAY_SIZE(dbi_registers), 0x8bc)] & 1)) {
            return invalid_access(b, off, true);
        }
        if (word >= 0x100 && (supplied & ~dbi_registers[i].writable)) {
            return invalid_access(b, off, true);
        }
        mask &= dbi_registers[i].writable;
        s->dbi[i] = (s->dbi[i] & ~mask) | (supplied & mask);
        break;
    }
    case ELBI:
        /* ELBI_SYS_CTRL is unused in the fixed path; only its reset zero. */
        if (off != 4 || v != 0) {
            return invalid_access(b, off, true);
        }
        break;
    case IATU: {
        uint32_t copy[IATU_WORDS];
        unsigned reg = (off & 0x1ff) / 4;
        uint32_t *target = &s->iatu[(off / 0x200) * IATU_WORDS];

        if (reg >= IATU_WORDS ||
            ((target[1] & BIT(31)) && (reg != 1 || v != 0))) {
            return invalid_access(b, off, true);
        }
        memcpy(copy, target, sizeof(copy));
        copy[reg] = v;
        if (!iatu_valid(s, copy)) {
            return invalid_access(b, off, true);
        }
        memcpy(target, copy, sizeof(copy));
        break;
    }
    case CONF: {
        uint32_t cfg;

        if (cfg0_address(s, off, size, &cfg)) {
            pci_host_config_write_common(s->cfg0_endpoint, cfg,
                                          pci_config_size(s->cfg0_endpoint),
                                          v, size);
        }
        break;
    }
    default:
        g_assert_not_reached();
    }
    pcie_update(s);
    return MEMTX_OK;
}

static const MemoryRegionOps pcie_ops = {
    .read_with_attrs = pcie_read,
    .write_with_attrs = pcie_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 4, .unaligned = true },
    .impl = { .min_access_size = 1, .max_access_size = 4, .unaligned = true },
};

static void pcie_reset(Object *obj, ResetType type)
{
    QcomSm8250PcieState *s = QCOM_SM8250_PCIE(obj);

    /*
     * Runs as the resettable enter handler, so this device's whole subtree
     * (including the CFG0 test endpoint) is already being reset here; only
     * the register state is ours to clear.
     */
    clear_core(s, false);
    clear_phy(s);
    timer_del(s->timer);
}

static void pcie_reset_hold(Object *obj, ResetType type)
{
    /*
     * Dropping PIPE synchronously updates GCC, which drives other devices'
     * power and reset inputs. USB can cold-reset xHCI from those callbacks,
     * so publish the clock and IRQ only after reset enter has finished.
     */
    pcie_update(QCOM_SM8250_PCIE(obj));
}

static int pcie_pre_load(void *opaque)
{
    QcomSm8250PcieState *s = opaque;

    s->loading = true;
    s->bus_numbers = 0; /* Legacy streams do not carry the extensions. */
    clear_msi(s);
    clear_parf_extra(s);
    timer_del(s->timer);
    return 0;
}

static int pcie_post_load(void *opaque, int version_id)
{
    QcomSm8250PcieState *s = opaque;

    if ((s->bus_numbers & ~DBI_BUS_NUMBERS_MASK) ||
        (!s->power && (!core_is_reset(s) || !phy_is_reset(s))) ||
        (s->core_reset && !core_is_reset(s)) ||
        (s->phy_reset && !phy_is_reset(s))) {
        return -EINVAL;
    }

    for (size_t i = 0; i < ARRAY_SIZE(s->parf); i++) {
        if (s->parf[i] & ~parf_registers[i].writable) {
            return -EINVAL;
        }
    }
    for (size_t i = 0; i < ARRAY_SIZE(parf_bases); i++) {
        if (!parf_extra_valid(parf_bases[i].offset, s->parf_base[i])) {
            return -EINVAL;
        }
    }
    if ((parf_value(s, PARF_DBI_BASE) &&
         parf_value(s, PARF_DBI_BASE) != 0x60000000) ||
        (parf_value(s, 0x358) && parf_value(s, 0x358) != 0x4000000) ||
        (parf_value(s, 0x1000) && parf_value(s, 0x1000) != 4) ||
        parf_value(s, 0x228)) {
        return -EINVAL;
    }
    for (size_t i = 0; i < ARRAY_SIZE(s->dbi); i++) {
        uint32_t ro = ~dbi_registers[i].writable;

        if ((s->dbi[i] & ro) != (dbi_registers[i].reset & ro)) {
            return -EINVAL;
        }
    }
    for (size_t i = 0; i < ARRAY_SIZE(s->phy); i++) {
        unsigned mask = phy_mask(pcie_phy_registers[i].offset);
        unsigned reset = pcie_phy_registers[i].offset == PHY_RESET ? 1 : 0;

        if ((s->phy[i] & ~mask) || s->seen[i] > 1 ||
            (!s->seen[i] && s->phy[i] != reset)) {
            return -EINVAL;
        }
    }
    for (unsigned i = 0; i < IATU_WINDOWS; i++) {
        if (!iatu_valid(s, &s->iatu[i * IATU_WORDS])) {
            return -EINVAL;
        }
    }
    if (s->deadline < -1 || (s->digital_ready && s->deadline != -1) ||
        ((s->digital_ready || s->deadline >= 0) && !phy_eligible(s)) ||
        (phy_eligible(s) && !s->digital_ready && s->deadline < 0 &&
         qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) <= INT64_MAX - PHY_DELAY_NS)) {
        return -EINVAL;
    }
    /* Inputs migrate separately from GCC. Restore output without callbacks. */
    clock_set_hz(s->pipe_out, s->digital_ready ? PHY_PIPE_HZ : 0);
    if (s->deadline >= 0) {
        timer_mod(s->timer, s->deadline);
    }
    qemu_set_irq(s->irq, 0);
    update_msi(s);
    s->loading = false;
    return 0;
}

static bool pcie_bus_numbers_needed(void *opaque)
{
    QcomSm8250PcieState *s = opaque;

    return s->bus_numbers != 0;
}

/* Preserve the v1 base payload and accept old streams with reset bus numbers. */
static const VMStateDescription vmstate_pcie_bus_numbers = {
    .name = TYPE_QCOM_SM8250_PCIE "/bus-numbers",
    .version_id = 1,
    .minimum_version_id = 1,
    .needed = pcie_bus_numbers_needed,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32(bus_numbers, QcomSm8250PcieState),
        VMSTATE_END_OF_LIST()
    },
};

static bool pcie_msi_needed(void *opaque)
{
    return !msi_is_reset(opaque);
}

static const VMStateDescription vmstate_pcie_msi = {
    .name = TYPE_QCOM_SM8250_PCIE "/msi",
    .version_id = 1,
    .minimum_version_id = 1,
    .needed = pcie_msi_needed,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_ARRAY(msi, QcomSm8250PcieState, MSI_WORDS),
        VMSTATE_END_OF_LIST()
    },
};

static bool pcie_parf_extra_needed(void *opaque)
{
    return !parf_extra_is_reset(opaque);
}

static const VMStateDescription vmstate_pcie_parf_extra = {
    .name = TYPE_QCOM_SM8250_PCIE "/parf-bases",
    .version_id = 1,
    .minimum_version_id = 1,
    .needed = pcie_parf_extra_needed,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_ARRAY(parf_base, QcomSm8250PcieState,
                             ARRAY_SIZE(parf_bases)),
        VMSTATE_UINT32_ARRAY(sid_table, QcomSm8250PcieState, PARF_SID_WORDS),
        VMSTATE_END_OF_LIST()
    },
};

static const VMStateDescription vmstate_pcie = {
    .name = TYPE_QCOM_SM8250_PCIE,
    .version_id = 1,
    .minimum_version_id = 1,
    .pre_load = pcie_pre_load,
    .post_load = pcie_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(profile, QcomSm8250PcieState),
        VMSTATE_UINT32_ARRAY(parf, QcomSm8250PcieState,
                             ARRAY_SIZE(parf_registers)),
        VMSTATE_UINT32_ARRAY(dbi, QcomSm8250PcieState,
                             ARRAY_SIZE(dbi_registers)),
        VMSTATE_UINT32_ARRAY(iatu, QcomSm8250PcieState,
                             IATU_WINDOWS * IATU_WORDS),
        VMSTATE_UINT8_ARRAY(phy, QcomSm8250PcieState,
                            ARRAY_SIZE(pcie_phy_registers)),
        VMSTATE_UINT8_ARRAY(seen, QcomSm8250PcieState,
                            ARRAY_SIZE(pcie_phy_registers)),
        VMSTATE_UINT8(gates, QcomSm8250PcieState),
        VMSTATE_BOOL(power, QcomSm8250PcieState),
        VMSTATE_BOOL(core_reset, QcomSm8250PcieState),
        VMSTATE_BOOL(phy_reset, QcomSm8250PcieState),
        VMSTATE_BOOL(perst_n, QcomSm8250PcieState),
        VMSTATE_BOOL(digital_ready, QcomSm8250PcieState),
        VMSTATE_BOOL(flush_complete, QcomSm8250PcieState),
        VMSTATE_INT64(deadline, QcomSm8250PcieState),
        VMSTATE_ARRAY_CLOCK(clocks, QcomSm8250PcieState, QCOM_PCIE_CLOCKS),
        VMSTATE_END_OF_LIST()
    },
    .subsections = (const VMStateDescription * const []) {
        &vmstate_pcie_bus_numbers,
        &vmstate_pcie_msi,
        &vmstate_pcie_parf_extra,
        NULL,
    },
};

static void pcie_init(Object *obj)
{
    QcomSm8250PcieState *s = QCOM_SM8250_PCIE(obj);
    DeviceState *dev = DEVICE(obj);
    static const char *const bank_names[] = {
        "parf", "phy", "dbi", "elbi", "iatu", "conf",
    };
    static const uint64_t bank_sizes[] = {
        QCOM_SM8250_PCIE_PARF_SIZE, QCOM_SM8250_PCIE_PHY_SIZE,
        QCOM_SM8250_PCIE_DBI_SIZE, QCOM_SM8250_PCIE_ELBI_SIZE,
        QCOM_SM8250_PCIE_IATU_SIZE, QCOM_SM8250_PCIE_CONF_SIZE,
    };
    static const char *const clock_names[] = {
        "cfg-clk", "aux-clk", "mstr-clk", "slv-clk", "slv-q2a-clk",
        "ref-clk", "refgen-clk", "pipe-clk",
    };

    s->profile = 0x82500001;
    s->deadline = -1;
    s->timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, pcie_timer, s);
    for (unsigned i = 0; i < ECAM; i++) {
        s->bank[i].s = s;
        s->bank[i].index = i;
        memory_region_init_io(&s->bank[i].memory, obj, &pcie_ops, &s->bank[i],
                              bank_names[i], bank_sizes[i]);
        sysbus_init_mmio(SYS_BUS_DEVICE(s), &s->bank[i].memory);
    }
    sysbus_init_irq(SYS_BUS_DEVICE(s), &s->irq);
    sysbus_init_irq(SYS_BUS_DEVICE(s), &s->msi_irq);
    for (unsigned i = 0; i < QCOM_PCIE_CLOCKS; i++) {
        s->clocks[i] = qdev_init_clock_in(dev, clock_names[i], pcie_clock,
                                         s, ClockUpdate);
    }
    s->pipe_out = qdev_init_clock_out(dev, "phy-pipe-clk");
    qdev_init_gpio_in_named(dev, pcie_gate, "gate", QCOM_PCIE_CLOCKS);
    qdev_init_gpio_in_named(dev, pcie_power, "power", 1);
    qdev_init_gpio_in_named(dev, pcie_core_reset, "core-reset", 1);
    qdev_init_gpio_in_named(dev, pcie_phy_reset, "phy-reset", 1);
    qdev_init_gpio_in_named(dev, pcie_perst, "perst-n", 1);
    clear_core(s, false);
    clear_phy(s);
}

static void cfg0_endpoint_class_init(ObjectClass *klass, const void *data)
{
    PCIDeviceClass *pc = PCI_DEVICE_CLASS(klass);

    pc->vendor_id = 0x1234; /* QEMU test identity, not the physical WLAN. */
    pc->device_id = CFG0_TEST_ID;
    pc->class_id = 0xff00;
    DEVICE_CLASS(klass)->user_creatable = false;
}

static const TypeInfo cfg0_endpoint_info = {
    .name = CFG0_TEST_TYPE,
    .parent = TYPE_PCI_DEVICE,
    .class_init = cfg0_endpoint_class_init,
    .interfaces = (const InterfaceInfo[]) {
        { INTERFACE_PCIE_DEVICE },
        { }
    },
};

static const TypeInfo cfg0_host_info = {
    .name = CFG0_HOST_TYPE,
    .parent = TYPE_PCI_HOST_BRIDGE,
};

static void pcie_realize(DeviceState *dev, Error **errp)
{
    QcomSm8250PcieState *s = QCOM_SM8250_PCIE(dev);
    DeviceState *host_dev;
    PCIHostState *host;
    PCIDevice *ep;

    if (!s->cfg0_test && !s->qca6390) {
        return;
    }
    if (s->qca6390 && s->cfg0_test) {
        error_setg(errp, "QCA6390 and CFG0 test endpoint are mutually exclusive");
        return;
    }
    if (s->cfg0_test && !qtest_enabled()) {
        error_setg(errp, "native CFG0 test endpoint requires qtest");
        return;
    }
    error_setg(&s->cfg0_migration_blocker, "TB371FC native %s cannot migrate",
               s->qca6390 ? "QCA6390" : "CFG0 test endpoint");
    if (migrate_add_blocker(&s->cfg0_migration_blocker, errp) < 0) {
        return;
    }
    memory_region_init(&s->cfg0_mem, OBJECT(dev), "cfg0-mem", UINT64_MAX);
    memory_region_init(&s->cfg0_io, OBJECT(dev), "cfg0-io", 0x10000);
    host_dev = qdev_new(CFG0_HOST_TYPE);
    host = PCI_HOST_BRIDGE(host_dev);
    object_property_add_child(OBJECT(dev), "cfg0-host", OBJECT(host));
    host->bus = pci_register_root_bus(host_dev, "cfg0", NULL, NULL, NULL,
                                      &s->cfg0_mem, &s->cfg0_io, 0, 0,
                                      TYPE_PCIE_BUS);
    if (!sysbus_realize_and_unref(SYS_BUS_DEVICE(host_dev), errp)) {
        migrate_del_blocker(&s->cfg0_migration_blocker);
        return;
    }
    msi_nonbroken = true; /* receive_msi() is the interrupt controller */
    ep = pci_new(PCI_DEVFN(0, 0), s->qca6390 ? TYPE_QCOM_QCA6390 : CFG0_TEST_TYPE);
    if (!pci_realize_and_unref(ep, host->bus, errp)) {
        migrate_del_blocker(&s->cfg0_migration_blocker);
        return;
    }
    if (s->qca6390) {
        PcieBank *b = &s->bank[ECAM];

        b->s = s;
        b->index = ECAM;
        memory_region_init_io(&b->memory, OBJECT(dev), &pcie_ops, b,
                              "rc0-ecam", QCOM_SM8250_PCIE_ECAM_SIZE);
        sysbus_init_mmio(SYS_BUS_DEVICE(dev), &b->memory);
        ep->msi_trigger = receive_msi;
        memory_region_init(&s->outbound, OBJECT(dev), "rc0-mem",
                           QCOM_SM8250_PCIE_MEM_SIZE);
        memory_region_init_alias(&s->outbound_window, OBJECT(dev), "rc0-mem-window",
                                 &s->cfg0_mem, QCOM_SM8250_PCIE_MEM_BASE,
                                 QCOM_SM8250_PCIE_MEM_SIZE);
        memory_region_set_enabled(&s->outbound_window, false);
        memory_region_add_subregion(&s->outbound, 0, &s->outbound_window);
        sysbus_init_mmio(SYS_BUS_DEVICE(dev), &s->outbound);
    }
    s->cfg0_endpoint = ep;
}

static void pcie_finalize(Object *obj)
{
    QcomSm8250PcieState *s = QCOM_SM8250_PCIE(obj);

    if (s->cfg0_migration_blocker) {
        migrate_del_blocker(&s->cfg0_migration_blocker);
    }
    timer_free(s->timer);
}

static const Property pcie_properties[] = {
    DEFINE_PROP_BOOL("qca6390", QcomSm8250PcieState, qca6390, false),
    DEFINE_PROP_BOOL("cfg0-test-endpoint", QcomSm8250PcieState, cfg0_test, false),
};

static void pcie_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);
    ResettableClass *rc = RESETTABLE_CLASS(klass);

    dc->desc = "SM8250 RC0 digital initialization with optional endpoint";
    dc->vmsd = &vmstate_pcie;
    dc->realize = pcie_realize;
    device_class_set_props(dc, pcie_properties);
    rc->phases.enter = pcie_reset;
    rc->phases.hold = pcie_reset_hold;
}

static const TypeInfo pcie_info = {
    .name = TYPE_QCOM_SM8250_PCIE,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(QcomSm8250PcieState),
    .instance_init = pcie_init,
    .instance_finalize = pcie_finalize,
    .class_init = pcie_class_init,
};

static void pcie_register_types(void)
{
    type_register_static(&cfg0_host_info);
    type_register_static(&cfg0_endpoint_info);
    type_register_static(&pcie_info);
}
type_init(pcie_register_types)
