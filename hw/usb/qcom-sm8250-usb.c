/*
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * Qualcomm SM8250 USB digital reference controller and PHYs.
 *
 * The xHCI host engine is QEMU's existing implementation. Device-role
 * registers, command lifetimes, event DMA, endpoint transfer ownership,
 * QSCRATCH and PHY initialization follow the pinned vendor driver. There is
 * no analog PHY, charger or automatic external USB host. Test host traffic
 * is an explicit input and cannot complete an unowned or inaccessible TRB.
 */
#include "qemu/osdep.h"
#include "hw/usb/qcom-sm8250-usb.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/qdev-clock.h"
#include "hw/core/clock.h"
#include "hw/core/resettable.h"
#include "migration/vmstate.h"
#include "qapi/error.h"
#include "qemu/bswap.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "system/address-spaces.h"
#include "system/dma.h"

#define TYPE_QCOM_USB_HOST_DMA "qcom-sm8250-usb-host-dma"

#define USB_CORE_WORDS (0xd00 / 4)
#define USB_SS_WORDS (0x2000 / 4)
#define USB_HS_WORDS (0x110 / 4)
#define USB_SCRATCH_WORDS (0x200 / 4)
#define USB_ENDPOINTS 32
#define USB_EVENTS 4
#define GSBUSCFG0 0xc100
#define GCTL 0xc110
#define GSTS 0xc118
#define GSNPSID 0xc120
#define GBUSERRLO 0xc130
#define GBUSERRHI 0xc134
#define GPRTBIMAP0 0xc138
#define GPRTBIMAP1 0xc13c
#define GDBGFIFOSPACE 0xc160
#define GDBGLTSSM 0xc164
#define GPRTBIMAP_HS0 0xc180
#define GPRTBIMAP_HS1 0xc184
#define GPRTBIMAP_FS0 0xc188
#define GPRTBIMAP_FS1 0xc18c
#define GUSB2PHYCFG 0xc200
#define GUSB3PIPECTL 0xc2c0
#define DCFG 0xc700
#define DCTL 0xc704
#define DEVTEN 0xc708
#define DSTS 0xc70c
#define DGCMDPAR 0xc710
#define DGCMD 0xc714
#define DALEPENA 0xc720
#define OCFG 0xcc00
#define OCTL 0xcc04
#define OEVT 0xcc08
#define OEVTEN 0xcc0c
#define OSTS 0xcc10
#define CMD_ACTIVE (1u << 10)
#define CMD_IOC (1u << 8)
#define DCTL_RUN (1u << 31)
#define DCTL_RESET (1u << 30)
#define DSTS_HALT (1u << 22)
#define DSTS_IDLE (1u << 23)
#define TRB_HWO 1u
#define TRB_LAST 2u
#define TRB_CHAIN 4u
#define TRB_IOC (1u << 11)
#define QSCRATCH 0xf8800
#define PWR_STATUS 0x58
#define PWR_MASK 0x5c
#define C(s, reg) ((s)->core[((reg) - 0xc100) / 4])
#define SCR(s, reg) ((s)->scratch[(reg) / 4])

#include "hcd-xhci-sysbus.h"

#include "qcom-sm8250-usb-phy-data.inc"

typedef struct DWC3Endpoint {
    uint32_t par[3];
    uint32_t command;
    uint32_t pending_par[3];
    uint32_t config[2];
    uint64_t trb;
    int64_t deadline;
    uint32_t offset;
    uint8_t resource;
    bool configured, allocated, active, stalled;
} DWC3Endpoint;

typedef struct USBEventRing {
    uint64_t address;
    uint32_t size;
    uint32_t count;
    uint32_t write_pos;
} USBEventRing;

typedef struct USBWindow {
    QcomSM8250USBState *s;
    unsigned index;
} USBWindow;

struct QcomSM8250USBState {
    SysBusDevice parent_obj;
    MemoryRegion core_mr;
    IOMMUMemoryRegion host_dma_mr;
    MemoryRegion regions[QCOM_USB_REGIONS];
    USBWindow windows[QCOM_USB_REGIONS];
    DeviceState *xhci;
    MemoryRegion *xhci_mr;
    MemoryRegion *dma_mr;
    AddressSpace dma_as;
    Clock *ref_clk, *core_clk, *aux_clk, *pipe_clk;
    qemu_irq irq[5];
    QEMUTimer *timer;
    uint32_t core[USB_CORE_WORDS];
    uint32_t hs[USB_HS_WORDS];
    uint32_t ss[USB_SS_WORDS];
    uint8_t ss_written[USB_SS_WORDS];
    uint32_t scratch[USB_SCRATCH_WORDS];
    DWC3Endpoint ep[USB_ENDPOINTS];
    USBEventRing event[USB_EVENTS];
    uint64_t command_delay_ns, phy_delay_ns;
    uint32_t instance;
    uint32_t profile_key;
    int64_t reset_deadline, generic_deadline, phy_deadline;
    uint32_t generic_pending;
    uint32_t generic_par;
    uint8_t reset_inputs;
    uint8_t pins;
    /* Retained wire slot for the absent-EUD view; always zero. */
    uint32_t eud;
    bool powered, phy_ready, connected, host_irq;
    bool test_host;
    uint8_t last_packet[4096];
    uint32_t last_packet_size;
    /* Plugged model of a computer, which has no migration support. */
    QcomSM8250USBNotify *notify;
    void *notify_opaque;
    /* What the boot loader left on, until the guest takes it over. */
    bool boot_phy, boot_power;
};

static void usb_schedule(QcomSM8250USBState *s);
static void usb_update_link(QcomSM8250USBState *s);
static void usb_phy_recompute(QcomSM8250USBState *s);
static void usb_update_irq(QcomSM8250USBState *s);

static uint32_t ss_status(QcomSM8250USBState *s)
{
    return s->instance ? 0x814 : 0x1c14;
}
static uint32_t ss_power(QcomSM8250USBState *s)
{
    return s->instance ? 0x840 : 0x1c40;
}
static uint32_t ss_reset(QcomSM8250USBState *s)
{
    return s->instance ? 0x800 : 0x1c00;
}
static uint32_t ss_start(QcomSM8250USBState *s)
{
    return s->instance ? 0x844 : 0x1c44;
}
static uint32_t ss_auto(QcomSM8250USBState *s)
{
    return s->instance ? 0xe08 : 0x1f08;
}

static bool usb_core_ready(QcomSM8250USBState *s)
{
    return !(s->reset_inputs & 1) &&
           (s->boot_power || (s->powered && clock_get(s->core_clk) != 0));
}

static bool usb_device_mode(QcomSM8250USBState *s)
{
    return ((C(s, GCTL) >> 12) & 3) != 1;
}

static void usb_bus_error(QcomSM8250USBState *s, uint64_t address)
{
    C(s, GBUSERRLO) = address;
    C(s, GBUSERRHI) = address >> 32;
    C(s, GSTS) |= 1u << 4;
    qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_SM8250_USB
                  ": DMA fault at 0x%" PRIx64 "\n", address);
}

static bool usb_dma(QcomSM8250USBState *s, uint64_t address,
                    void *buf, size_t len, bool write)
{
    MemTxResult result;
    if (!usb_core_ready(s) || len > UINT64_MAX - address) {
        usb_bus_error(s, address);
        return false;
    }
    result = write ? dma_memory_write(&s->dma_as, address, buf, len,
                                       MEMTXATTRS_UNSPECIFIED) :
                     dma_memory_read(&s->dma_as, address, buf, len,
                                      MEMTXATTRS_UNSPECIFIED);
    if (result != MEMTX_OK) {
        usb_bus_error(s, address);
        return false;
    }
    return true;
}

/*
 * Keep the xHCI RAM-only DMA attributes intact. An IOMMU permission gate
 * qualifies each new transaction before the board's real SMMUv2 stream;
 * an MMIO forwarding window would incorrectly reject xHCI event writes.
 */
static IOMMUTLBEntry usb_host_translate(IOMMUMemoryRegion *iommu, hwaddr addr,
                                      IOMMUAccessFlags flags, int iommu_idx)
{
    QcomSM8250USBState *s = container_of(iommu, QcomSM8250USBState,
                                       host_dma_mr);
    IOMMUTLBEntry entry = {
        .target_as = &s->dma_as,
        .iova = addr & ~0xfffull,
        .translated_addr = addr & ~0xfffull,
        .addr_mask = 0xfff,
        .perm = IOMMU_RW,
    };

    if (usb_device_mode(s) || !usb_core_ready(s)) {
        entry.perm = IOMMU_NONE;
        usb_bus_error(s, addr);
    }
    return entry;
}

static void usb_host_invalidate(QcomSM8250USBState *s)
{
    IOMMUTLBEvent event = {
        .type = IOMMU_NOTIFIER_UNMAP,
        .entry = {
            .target_as = &s->dma_as,
            .addr_mask = UINT64_MAX,
            .perm = IOMMU_NONE,
        },
    };
    memory_region_notify_iommu(&s->host_dma_mr, 0, event);
}

static void usb_event(QcomSM8250USBState *s, unsigned ring, uint32_t value)
{
    USBEventRing *e;
    uint8_t bytes[4];
    uint32_t size;
    if (ring >= USB_EVENTS || !usb_device_mode(s)) {
        return;
    }
    e = &s->event[ring];
    size = e->size & 0xfffc;
    if (!size || (e->address & 3) || e->count > size - 4) {
        qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_SM8250_USB
                      ": event ring %u unavailable or full\n", ring);
        return;
    }
    if (e->write_pos > UINT64_MAX - e->address) {
        usb_bus_error(s, e->address);
        return;
    }
    stl_le_p(bytes, value);
    if (!usb_dma(s, e->address + e->write_pos, bytes, 4, true)) {
        return;
    }
    e->write_pos = (e->write_pos + 4) % size;
    e->count += 4;
    usb_update_irq(s);
}

static void usb_device_event(QcomSM8250USBState *s, unsigned event,
                             unsigned info)
{
    if (C(s, DEVTEN) & (1u << event)) {
        usb_event(s, 0, 1 | (event << 8) | (info << 16));
    }
}

static void usb_ep_event(QcomSM8250USBState *s, unsigned ep, unsigned type,
                         unsigned status, unsigned parameters)
{
    unsigned ring = s->ep[ep].config[1] & 0x1f;
    if (type >= 1 && type <= 3 &&
        !(s->ep[ep].config[1] & (1u << (type + 7)))) {
        return;
    }
    usb_event(s, ring, (ep << 1) | (type << 6) |
                       (status << 12) | (parameters << 16));
}

static void usb_update_irq(QcomSM8250USBState *s)
{
    bool host = s->host_irq && !usb_device_mode(s);
    bool device = false;
    bool otg = (C(s, OEVT) & C(s, OEVTEN)) != 0;
    for (unsigned i = 0; i < USB_EVENTS; i++) {
        device |= usb_device_mode(s) && s->event[i].count &&
                  !(s->event[i].size & (1u << 31));
    }
    /* GSTS interrupt-pending fields are derived, not overflow/error flags. */
    C(s, GSTS) &= ~((1u << 10) | (1u << 7) | (1u << 6) | 3u);
    C(s, GSTS) |= (otg << 10) | (host << 7) | (device << 6) |
                  !usb_device_mode(s);
    qemu_set_irq(s->irq[0], usb_core_ready(s) && (host || device || otg));
    qemu_set_irq(s->irq[1], usb_core_ready(s) &&
                 (SCR(s, PWR_STATUS) & SCR(s, PWR_MASK)));
    qemu_set_irq(s->irq[2], (s->ss[ss_auto(s) / 4] & 3) &&
                 (s->pins & 2));
    qemu_set_irq(s->irq[3], (s->pins & 1) && !(s->hs[0x3c / 4] & 1));
    qemu_set_irq(s->irq[4], 0);
}

static void usb_host_irq(void *opaque, int line, int level)
{
    QcomSM8250USBState *s = opaque;
    s->host_irq = level;
    usb_update_irq(s);
}

static void usb_notify(QcomSM8250USBState *s)
{
    if (s->notify) {
        s->notify(s->notify_opaque);
    }
}

static bool usb_hs_ready(QcomSM8250USBState *s)
{
    return s->boot_phy ||
           (!(s->reset_inputs & 2) &&
           !(s->hs[0x50 / 4] & 2) &&
           (s->hs[0x3c / 4] & 1) &&
           clock_get_hz(s->ref_clk) == 19200000);
}

static void usb_update_link(QcomSM8250USBState *s)
{
    usb_host_invalidate(s);
    bool run = (C(s, DCTL) & DCTL_RUN) && usb_core_ready(s) &&
               s->reset_deadline < 0 && usb_device_mode(s);
    bool plugged = s->notify || (s->pins & 3) == 3;
    bool link = run && plugged && (usb_hs_ready(s) || s->phy_ready);
    bool old = s->connected;
    uint32_t speed = s->phy_ready && ((C(s, DCFG) & 7) == 4) ? 4 : 0;
    C(s, DSTS) = (run ? 0 : DSTS_HALT) | DSTS_IDLE | (1u << 17) |
                 (link ? speed : 5u << 18);
    s->connected = link;
    C(s, OSTS) = (s->pins & 1) ? 2 : 0;
    if (old && !link) {
        usb_device_event(s, 0, 0);
    } else if (!old && link) {
        usb_device_event(s, 2, 0);
    }
    if (old != link) {
        usb_notify(s);
    }
    if (s->xhci_mr) {
        memory_region_set_enabled(s->xhci_mr,
                                  !usb_device_mode(s) && usb_core_ready(s));
    }
    usb_update_irq(s);
}

/*
 * Lenovo 9d8abebf core.h/core.c/debugfs.c and dwc3_pwr_event_handler().
 * GDBGLTSSM reports LINKSTATE in bits 25:22, not DSTS's bits 21:18.
 * These are digital observations, not a copy of another SoC's PIPE/POR word.
 * In particular, permission to suspend the PHY is not a negotiated U3 link.
 */
static uint32_t usb_debug_link_state(QcomSM8250USBState *s)
{
    if (!usb_core_ready(s) || !s->phy_ready ||
        (C(s, GCTL) & (1u << 11)) ||
        (C(s, GUSB3PIPECTL) & (1u << 31))) {
        return 4; /* SS.Disabled: reset, power or required clock is absent. */
    }
    if (usb_device_mode(s)) {
        if (!(C(s, DCTL) & DCTL_RUN) || s->reset_deadline >= 0) {
            return 4;
        }
        if ((s->pins & 3) == 3 && (C(s, DCFG) & 7) == 4) {
            return 0; /* Explicit attached peer in the existing Gen1 model. */
        }
        return 5; /* Rx.Detect; no SuperSpeed peer has established a link. */
    } else {
        XHCIState *xhci = &XHCI_SYSBUS(s->xhci)->xhci;
        XHCIPort *port = &xhci->ports[xhci->numports_2];

        /* The existing xHCI engine owns host link transitions and migration. */
        if (!(port->portsc & (1u << 9))) {
            return 4; /* PORTSC.PP is clear. */
        }
        return (port->portsc & 1) ? (port->portsc >> 5) & 15 : 5;
    }
}

static uint32_t usb_debug_fifo_space(QcomSM8250USBState *s)
{
    uint32_t selector = C(s, GDBGFIFOSPACE);
    unsigned number = selector & 31;
    unsigned type = (selector >> 5) & 15;
    DWC3Endpoint *ep = &s->ep[number];
    unsigned space = 0;

    if (usb_core_ready(s) && usb_device_mode(s) && ep->configured) {
        switch (type) {
        case 0: /* TXFIFO: the physical IN endpoint's configured FIFO. */
            if (number & 1) {
                unsigned fifo = (ep->config[0] >> 17) & 31;
                if (fifo < 16) {
                    space = C(s, 0xc300 + fifo * 4) & 0xffff;
                }
            }
            break;
        case 1: /* All physical OUT endpoints share the modeled RX FIFO. */
            if (!(number & 1)) {
                space = C(s, 0xc380) & 0xffff;
            }
            break;
        case 2: /* One transfer resource per physical endpoint, by design. */
        case 3:
            if ((number & 1) == (type == 2)) {
                space = ep->allocated && !ep->active && ep->deadline < 0 &&
                        (C(s, DALEPENA) & (1u << number));
            }
            break;
        default:
            /* RXINFO/PSTAT/DESCFETCH/EVENT/AUXEVENT have no internal queue:
             * packet, descriptor and event DMA complete synchronously.
             * Zero is the modeled capacity, not a fabricated free slot or
             * a claim about the separate guest-memory GEVNT ring space.
             */
            break;
        }
    }
    return selector | (space << 16);
}

static bool usb_port_map(unsigned reg)
{
    return reg == GPRTBIMAP0 || reg == GPRTBIMAP1 ||
           reg == GPRTBIMAP_HS0 || reg == GPRTBIMAP_HS1 ||
           reg == GPRTBIMAP_FS0 || reg == GPRTBIMAP_FS1;
}

static bool usb_port_map_low(unsigned reg)
{
    return reg == GPRTBIMAP0 || reg == GPRTBIMAP_HS0 ||
           reg == GPRTBIMAP_FS0;
}

static const struct USBPhyInitReg *usb_phy_table(QcomSM8250USBState *s,
                                                size_t *count)
{
    if (s->instance) {
        *count = ARRAY_SIZE(usb_ss1_init);
        return usb_ss1_init;
    }
    *count = ARRAY_SIZE(usb_ss0_init);
    return usb_ss0_init;
}

static bool usb_phy_configuration(QcomSM8250USBState *s)
{
    size_t count;
    const struct USBPhyInitReg *table = usb_phy_table(s, &count);
    if ((s->reset_inputs & 0xc) ||
        clock_get_hz(s->ref_clk) != 19200000 ||
        !clock_get(s->aux_clk) ||
        !(s->ss[ss_power(s) / 4] & 1) ||
        (s->ss[ss_reset(s) / 4] & 1) ||
        (s->ss[ss_start(s) / 4] & 3) != 3) {
        return false;
    }
    if (!s->instance &&
        (!(s->ss[8 / 4] & 1) || (s->ss[4 / 4] & 1) ||
         !(s->ss[0] & 1) || (s->ss[0x1c / 4] & 4))) {
        return false;
    }
    /* The reference PLL profile is source-bound. Lane tuning is retained,
     * but never presented as a measured analog lock or signal quality.
     */
    for (unsigned i = 0; i < count; i++) {
        unsigned off = table[i].offset;
        bool pll = s->instance ? off < 0x200 : off >= 0x1000 && off < 0x1200;
        if (pll && (!s->ss_written[off / 4] ||
                    s->ss[off / 4] != table[i].value)) {
            return false;
        }
    }
    return true;
}

static void usb_phy_recompute(QcomSM8250USBState *s)
{
    bool qualified = usb_phy_configuration(s);
    if (!qualified) {
        s->phy_ready = false;
        s->phy_deadline = -1;
        s->ss[ss_status(s) / 4] = 0x40;
        clock_update_hz(s->pipe_clk, 0);
    } else if (!s->phy_ready && s->phy_deadline < 0) {
        s->phy_deadline = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) +
                          s->phy_delay_ns;
    }
    usb_update_link(s);
    usb_schedule(s);
}

static void usb_clock_changed(void *opaque, ClockEvent event)
{
    QcomSM8250USBState *s = opaque;
    usb_phy_recompute(s);
}

static bool usb_read_trb(QcomSM8250USBState *s, unsigned ep, uint32_t trb[4])
{
    uint8_t data[16];
    DWC3Endpoint *p = &s->ep[ep];
    for (unsigned links = 0; links < 32; links++) {
        if ((p->trb & 15) || !usb_dma(s, p->trb, data, 16, false)) {
            return false;
        }
        for (unsigned i = 0; i < 4; i++) {
            trb[i] = ldl_le_p(data + i * 4);
        }
        if (!(trb[3] & TRB_HWO)) {
            return false;
        }
        unsigned type = (trb[3] >> 4) & 0x3f;
        if (type != 8) {
            return type >= 1 && type <= 5;
        }
        p->trb = ((uint64_t)trb[1] << 32) | trb[0];
        p->offset = 0;
    }
    return false;
}

static void usb_finish_ep_command(QcomSM8250USBState *s, unsigned n)
{
    DWC3Endpoint *p = &s->ep[n];
    unsigned cmd = p->command & 0xf, status = 0;
    uint32_t trb[4];
    p->deadline = -1;
    if (!usb_core_ready(s) || !usb_device_mode(s)) {
        status = 1;
    } else {
        switch (cmd) {
        case 1: /* Set endpoint configuration. */
            if ((p->pending_par[1] & 0x1f) >= USB_EVENTS ||
                !((p->pending_par[0] >> 3) & 0x7ff)) {
                status = 1;
            } else {
                p->config[0] = p->pending_par[0];
                p->config[1] = p->pending_par[1];
                p->configured = true;
            }
            break;
        case 2:
            if ((p->pending_par[0] & 0xffff) != 1) {
                status = 1;
            } else {
                p->allocated = true;
                p->resource = n + 1;
            }
            break;
        case 3:
            p->par[2] = p->stalled ? 1 : 0;
            break;
        case 4:
        case 5:
            if (!p->configured) {
                status = 1;
            } else {
                p->stalled = cmd == 4;
            }
            break;
        case 6:
            if (!p->configured || !p->allocated || p->active ||
                !(C(s, DALEPENA) & (1u << n))) {
                status = 1;
            } else {
                uint64_t previous = p->trb;
                p->trb = ((uint64_t)p->pending_par[0] << 32) |
                          p->pending_par[1];
                p->offset = 0;
                if (!usb_read_trb(s, n, trb)) {
                    status = 1;
                    p->trb = previous;
                } else {
                    p->active = true;
                }
            }
            break;
        case 7:
            if (!p->active || ((p->command >> 16) & 0x7f) != p->resource) {
                status = 1;
            }
            break;
        case 8:
            if (!p->active || ((p->command >> 16) & 0x7f) != p->resource) {
                status = 1;
            } else {
                p->active = false;
                p->offset = 0;
            }
            break;
        case 9:
            if (n != 0) {
                status = 1;
            }
            break;
        default: status = 1;
        }
    }
    p->command &= ~(CMD_ACTIVE | 0x0000f000u);
    p->command |= status << 12;
    if (cmd == 6 && !status) {
        p->command = (p->command & 0x0000ffffu) | (p->resource << 16);
    }
    if (p->command & CMD_IOC) {
        usb_ep_event(s, n, 7, status, (cmd << 8) | p->resource);
    }
    if (!status && (cmd == 4 || cmd == 6)) {
        usb_notify(s);
    }
}

static void dwc3_device_reset(QcomSM8250USBState *s)
{
    memset(s->ep, 0, sizeof(s->ep));
    for (unsigned i = 0; i < USB_ENDPOINTS; i++) {
        s->ep[i].deadline = -1;
    }
    for (unsigned i = 0; i < USB_EVENTS; i++) {
        s->event[i].count = 0;
        s->event[i].write_pos = 0;
    }
    for (unsigned reg = DCFG; reg <= DALEPENA; reg += 4) {
        C(s, reg) = 0;
    }
    s->generic_deadline = -1;
    s->generic_pending = 0;
    s->generic_par = 0;
    s->reset_deadline = -1;
    s->connected = false;
    C(s, DSTS) = DSTS_HALT | DSTS_IDLE | (5u << 18);
}

static void usb_timer(void *opaque)
{
    QcomSM8250USBState *s = opaque;
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    if (s->reset_deadline >= 0 && s->reset_deadline <= now) {
        dwc3_device_reset(s);
    }
    if (s->generic_deadline >= 0 && s->generic_deadline <= now) {
        unsigned cmd = s->generic_pending & 0xff;
        unsigned status = 0;
        if (!usb_core_ready(s) || !usb_device_mode(s)) {
            status = 1;
        } else {
            switch (cmd) {
            case 1: case 2: case 4: case 5:
                break; /* Retained configuration, no fabricated link event. */
            case 9: case 10:
                break; /* The digital FIFOs contain no buffered packet. */
            case 12:
                if ((s->generic_par & 0x1f) >= USB_ENDPOINTS) {
                    status = 1;
                }
                break;
            default: status = 1;
            }
        }
        C(s, DGCMD) = (s->generic_pending & ~(CMD_ACTIVE | 0xf000u)) |
                       (status << 12);
        s->generic_deadline = -1;
        s->generic_pending = 0;
        if (C(s, DGCMD) & CMD_IOC) {
            usb_device_event(s, 10, (cmd << 8) | status);
        }
    }
    for (unsigned i = 0; i < USB_ENDPOINTS; i++) {
        if (s->ep[i].deadline >= 0 && s->ep[i].deadline <= now) {
            usb_finish_ep_command(s, i);
        }
    }
    if (s->phy_deadline >= 0 && s->phy_deadline <= now) {
        s->phy_deadline = -1;
        if (usb_phy_configuration(s)) {
            s->phy_ready = true;
            s->ss[ss_status(s) / 4] = 0;
            clock_update_hz(s->pipe_clk, 125000000);
        }
    }
    usb_update_link(s);
    usb_schedule(s);
}

static void usb_schedule(QcomSM8250USBState *s)
{
    int64_t next = INT64_MAX;
#define NEXT(t) do { if ((t) >= 0) { next = MIN(next, (t)); } } while (0)
    NEXT(s->reset_deadline);
    NEXT(s->generic_deadline);
    NEXT(s->phy_deadline);
    for (unsigned i = 0; i < USB_ENDPOINTS; i++) {
        NEXT(s->ep[i].deadline);
    }
#undef NEXT
    if (next == INT64_MAX) {
        timer_del(s->timer);
    } else {
        timer_mod_ns(s->timer, next);
    }
}

static bool usb_core_reg(unsigned reg, bool write)
{
    if (usb_port_map(reg)) {
        return !write || usb_port_map_low(reg);
    }
    if ((reg >= 0xc140 && reg <= 0xc15c) || reg == GSNPSID ||
        reg == 0xc600 || reg == DSTS || reg == OSTS || reg == GDBGLTSSM) {
        return !write;
    }
    switch (reg) {
    case 0xc100: case 0xc104: case 0xc108: case 0xc10c:
    case GCTL: case 0xc114: case GSTS: case 0xc11c:
    case 0xc124: case 0xc128: case 0xc12c: case 0xc130: case 0xc134:
    case GDBGFIFOSPACE: case 0xc19c: case 0xc60c: case 0xc630:
    case GUSB2PHYCFG: case GUSB3PIPECTL:
    case DCFG: case DCTL: case DEVTEN: case DGCMDPAR:
    case DGCMD: case DALEPENA:
    case OCFG: case OCTL: case OEVT: case OEVTEN:
        return true;
    default:
        return (reg >= 0xc300 && reg < 0xc340) ||
               (reg >= 0xc380 && reg < 0xc390) ||
               (reg >= 0xc400 && reg < 0xc440) ||
               (reg >= 0xc800 && reg < 0xca00);
    }
}

static bool usb_ss_tx_tuning_reg(QcomSM8250USBState *s, unsigned reg)
{
    /* The captured production driver reads UNI or both combo TX lanes
     * before starting PCS, and masks optional tuning writes to six bits.
     * These digital settings do not indicate PHY lock or signal quality.
     */
    if (s->instance) {
        return reg == 0x214 || reg == 0x308 || reg == 0x20c;
    }
    return reg == 0x1214 || reg == 0x1308 || reg == 0x120c ||
           reg == 0x1614 || reg == 0x1708 || reg == 0x160c;
}

static bool usb_ss_reg(QcomSM8250USBState *s, unsigned reg, bool write)
{
    size_t count;
    const struct USBPhyInitReg *table = usb_phy_table(s, &count);
    if (reg == ss_status(s)) {
        return !write;
    }
    if (usb_ss_tx_tuning_reg(s, reg)) {
        return true;
    }
    if (reg == ss_power(s) || reg == ss_reset(s) || reg == ss_start(s) ||
        reg == ss_auto(s) || reg == ss_auto(s) + 0xc ||
        reg == (s->instance ? 0x88c : 0x1c8c)) {
        return true;
    }
    if (!s->instance &&
        (reg == 0 || reg == 4 || reg == 8 || reg == 0xc ||
         reg == 0x10 || reg == 0x1c)) {
        return true;
    }
    for (unsigned i = 0; i < count; i++) {
        if (reg == table[i].offset) {
            return true;
        }
    }
    return false;
}

static bool usb_hs_reg(unsigned reg)
{
    switch (reg) {
    case 0x3c: case 0x40: case 0x50: case 0x54: case 0x58: case 0x5c:
    case 0x60: case 0x64: case 0x6c: case 0x70: case 0x74: case 0x78:
    case 0x94: case 0xa0: case 0xb4:
        return true;
    default: return false;
    }
}

static bool usb_scratch_reg(unsigned reg)
{
    return reg == 8 || reg == 0x10 || reg == 0x28 || reg == 0x30 ||
           reg == PWR_STATUS || reg == PWR_MASK || reg == 0xfc ||
           (reg >= 0x110 && reg < 0x150) || reg == 0x1a4;
}

static MemTxResult usb_bad(USBWindow *w, hwaddr address,
                           unsigned size, bool write)
{
    qemu_log_mask(LOG_UNIMP, TYPE_QCOM_SM8250_USB
                  ": port%u unsupported %s region%u +0x%" HWADDR_PRIx
                  " size%u\n", w->s->instance, write ? "write" : "read",
                  w->index, address, size);
    return MEMTX_ERROR;
}

/*
 * Registers that software polls until a command or reset completes. The
 * timer callback needs the BQL and can run late while a guest polls, so a
 * read of these first finishes what is already due in guest time.
 */
static bool usb_completion_reg(USBWindow *w, unsigned reg)
{
    switch (w->index) {
    case QCOM_USB_HS_PHY:
    case QCOM_USB_EUD:
        return false;
    case QCOM_USB_SS_PHY:
        return reg == ss_status(w->s);
    default:
        return reg == DCTL || reg == DGCMD ||
               (reg >= 0xc800 && reg < 0xca00 && (reg & 15) == 12);
    }
}

static MemTxResult usb_read(void *opaque, hwaddr address, uint64_t *value,
                            unsigned size, MemTxAttrs attrs)
{
    USBWindow *w = opaque;
    QcomSM8250USBState *s = w->s;
    unsigned reg = address;
    *value = 0;
    if (size != 4 || (address & 3)) {
        return usb_bad(w, address, size, false);
    }
    if (usb_completion_reg(w, reg) && timer_pending(s->timer) &&
        timer_expired(s->timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL))) {
        usb_timer(s);
    }
    switch (w->index) {
    case QCOM_USB_HS_PHY:
        if (!usb_hs_reg(reg)) {
            return usb_bad(w, address, size, false);
        }
        *value = s->hs[reg / 4];
        return MEMTX_OK;
    case QCOM_USB_SS_PHY:
        if (!usb_ss_reg(s, reg, false)) {
            return usb_bad(w, address, size, false);
        }
        *value = s->ss[reg / 4];
        return MEMTX_OK;
    case QCOM_USB_EUD:
        *value = s->eud;
        return address ? usb_bad(w, address, size, false) : MEMTX_OK;
    default: break;
    }
    if (reg >= QSCRATCH && reg < QSCRATCH + 0x200) {
        if (!usb_scratch_reg(reg - QSCRATCH)) {
            return usb_bad(w, address, size, false);
        }
        *value = SCR(s, reg - QSCRATCH);
    } else if (!usb_core_reg(reg, false)) {
        return usb_bad(w, address, size, false);
    } else if (reg == GDBGLTSSM) {
        /* Each instance has one SS port. The low four selector bits are
         * the documented port selector for this register, not an endpoint.
         */
        if (C(s, GDBGFIFOSPACE) & 15) {
            return usb_bad(w, address, size, false);
        }
        *value = usb_debug_link_state(s) << 22;
    } else if (reg == GDBGFIFOSPACE) {
        *value = usb_debug_fifo_space(s);
    } else if (usb_port_map(reg)) {
        *value = 0; /* One port, bus instance zero, separately for SS/HS/FS. */
    } else if (reg >= 0xc400 && reg < 0xc440) {
        USBEventRing *e = &s->event[(reg - 0xc400) / 16];
        switch (reg & 15) {
        case 0: *value = (uint32_t)e->address; break;
        case 4: *value = e->address >> 32; break;
        case 8: *value = e->size; break;
        case 12: *value = e->count; break;
        }
    } else if (reg >= 0xc800 && reg < 0xca00) {
        DWC3Endpoint *p = &s->ep[(reg - 0xc800) / 16];
        *value = (reg & 15) == 12 ? p->command : p->par[2 - (reg & 15) / 4];
    } else {
        *value = C(s, reg);
    }
    return MEMTX_OK;
}

static MemTxResult usb_write(void *opaque, hwaddr address, uint64_t value,
                             unsigned size, MemTxAttrs attrs)
{
    USBWindow *w = opaque;
    QcomSM8250USBState *s = w->s;
    unsigned reg = address;
    uint32_t val = value;
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    if (size != 4 || (address & 3)) {
        return usb_bad(w, address, size, true);
    }
    switch (w->index) {
    case QCOM_USB_HS_PHY:
        if (!usb_hs_reg(reg) || val > 255) {
            return usb_bad(w, address, size, true);
        }
        s->hs[reg / 4] = val;
        s->boot_phy = false;
        usb_update_link(s);
        return MEMTX_OK;
    case QCOM_USB_SS_PHY:
        if (!usb_ss_reg(s, reg, true) || val > 255 ||
            (usb_ss_tx_tuning_reg(s, reg) && (val & ~0x3fu))) {
            return usb_bad(w, address, size, true);
        }
        s->ss[reg / 4] = val;
        s->ss_written[reg / 4] = 1;
        usb_phy_recompute(s);
        return MEMTX_OK;
    case QCOM_USB_EUD:
        /* The HS PHY only reads this view; SCM owns mode changes. */
        return usb_bad(w, address, size, true);
    default: break;
    }
    if (reg >= QSCRATCH && reg < QSCRATCH + 0x200) {
        unsigned off = reg - QSCRATCH;
        if (!usb_scratch_reg(off) || off == 0x1a4) {
            return usb_bad(w, address, size, true);
        }
        if (off == PWR_STATUS) {
            SCR(s, off) &= ~val;
        } else {
            SCR(s, off) = val;
        }
        usb_update_irq(s);
        return MEMTX_OK;
    }
    if (!usb_core_reg(reg, true)) {
        return usb_bad(w, address, size, true);
    }
    if (reg == GDBGFIFOSPACE) {
        if ((val & 0xfe00) || ((val >> 5) & 15) > 8) {
            return usb_bad(w, address, size, true);
        }
        /* Space Available is RO. Preserve valid read/modify/write usage. */
        C(s, reg) = val & 0x1ff;
    } else if (usb_port_map(reg)) {
        /* No alternate bus instance or extra port exists in this profile. */
        if (val) {
            return usb_bad(w, address, size, true);
        }
    } else if (reg >= 0xc400 && reg < 0xc440) {
        USBEventRing *e = &s->event[(reg - 0xc400) / 16];
        unsigned field = reg & 15;
        if (field == 12) {
            unsigned ack = val & 0xfffc;
            if ((val & 3) || ack > e->count) {
                return usb_bad(w, address, size, true);
            }
            e->count -= ack;
        } else {
            if (e->count && (field != 8 || ((val ^ e->size) & 0xffff))) {
                return usb_bad(w, address, size, true);
            }
            if (field == 0) {
                if (val & 3) {
                    return usb_bad(w, address, size, true);
                }
                e->address = (e->address & UINT64_C(0xffffffff00000000)) | val;
                e->write_pos = 0;
            } else if (field == 4) {
                e->address = (e->address & UINT64_C(0xffffffff)) |
                             ((uint64_t)val << 32);
                e->write_pos = 0;
            } else {
                if (val & 0x7fff0003u) {
                    return usb_bad(w, address, size, true);
                }
                if ((val & 0xffff) != (e->size & 0xffff)) {
                    e->write_pos = 0;
                }
                e->size = val;
            }
        }
    } else if (reg >= 0xc800 && reg < 0xca00) {
        DWC3Endpoint *p = &s->ep[(reg - 0xc800) / 16];
        if ((reg & 15) == 12) {
            if (p->deadline >= 0) {
                return usb_bad(w, address, size, true);
            }
            p->command = val & ~0xf000u;
            if (val & CMD_ACTIVE) {
                memcpy(p->pending_par, p->par, sizeof(p->par));
                p->deadline = now + s->command_delay_ns;
            }
        } else {
            p->par[2 - (reg & 15) / 4] = val;
        }
    } else if (reg == DCFG) {
        /* This capability profile implements Gen1, not Gen2 or reserved
         * speed encodings. Do not silently downshift them to a ready link.
         */
        if ((val & 7) > 4) {
            return usb_bad(w, address, size, true);
        }
        C(s, reg) = val;
    } else if (reg == DCTL) {
        C(s, reg) = val;
        if (val & DCTL_RESET) {
            s->reset_deadline = now + s->command_delay_ns;
        }
    } else if (reg == DGCMD) {
        if (s->generic_deadline >= 0) {
            return usb_bad(w, address, size, true);
        }
        C(s, reg) = val & ~0xf000u;
        if (val & CMD_ACTIVE) {
            s->generic_pending = val;
            s->generic_par = C(s, DGCMDPAR);
            s->generic_deadline = now + s->command_delay_ns;
        }
    } else if (reg == GCTL) {
        bool previous_host = !usb_device_mode(s);
        C(s, reg) = val;
        if (previous_host != !usb_device_mode(s)) {
            device_cold_reset(s->xhci);
            s->host_irq = false;
            dwc3_device_reset(s);
        }
        if (val & (1u << 11)) {
            device_cold_reset(s->xhci);
            dwc3_device_reset(s);
        }
    } else if (reg == GUSB3PIPECTL) {
        bool old_suspend = C(s, reg) & (1u << 17);
        C(s, reg) = val;
        if (!!old_suspend != !!(val & (1u << 17))) {
            SCR(s, PWR_STATUS) |= 1u << ((val & (1u << 17)) ? 2 : 3);
        }
    } else if (reg == GUSB2PHYCFG) {
        bool old_suspend = C(s, reg) & (1u << 6);
        C(s, reg) = val;
        if (!!old_suspend != !!(val & (1u << 6))) {
            SCR(s, PWR_STATUS) |= 1u << ((val & (1u << 6)) ? 4 : 5);
        }
    } else if (reg == GSTS || reg == OEVT) {
        C(s, reg) &= ~val;
    } else {
        C(s, reg) = val;
    }
    usb_update_link(s);
    usb_schedule(s);
    return MEMTX_OK;
}

static const MemoryRegionOps usb_ops = {
    .read_with_attrs = usb_read,
    .write_with_attrs = usb_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
    .impl = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
};

static void usb_power(void *opaque, int line, int level)
{
    QcomSM8250USBState *s = opaque;
    if (s->boot_power && !level) {
        return;     /* the clock controller's idle level, not a change */
    }
    s->boot_power = false;
    s->powered = level;
    if (!level) {
        dwc3_device_reset(s);
        if (s->xhci && DEVICE(s->xhci)->realized) {
            device_cold_reset(s->xhci);
        }
    }
    usb_update_link(s);
    usb_schedule(s);
}

static void usb_reset_input(void *opaque, int line, int level)
{
    QcomSM8250USBState *s = opaque;
    s->reset_inputs = level ? s->reset_inputs | (1u << line) :
                             s->reset_inputs & ~(1u << line);
    if (level) {
        if (!line) {
            dwc3_device_reset(s);
            if (s->xhci && DEVICE(s->xhci)->realized) {
                device_cold_reset(s->xhci);
            }
        } else if (line == 1) {
            memset(s->hs, 0, sizeof(s->hs));
            s->hs[0x50 / 4] = 2;
            s->boot_phy = false;
        } else {
            memset(s->ss, 0, sizeof(s->ss));
            memset(s->ss_written, 0, sizeof(s->ss_written));
            s->ss[ss_reset(s) / 4] = 1;
            if (!s->instance) {
                s->ss[4 / 4] = 1;
            }
        }
    }
    usb_phy_recompute(s);
}

void qcom_sm8250_usb_bus_reset(QcomSM8250USBState *s)
{
    if (!s->connected) {
        return;
    }
    C(s, DCFG) &= ~(0x7fu << 3);
    /*
     * Endpoint 0 keeps the transfer that waits for the next SETUP packet:
     * drivers start it once and do not start it again after a reset.
     */
    s->ep[0].stalled = s->ep[1].stalled = false;
    for (unsigned i = 2; i < USB_ENDPOINTS; i++) {
        s->ep[i].active = false;
        s->ep[i].offset = 0;
        s->ep[i].stalled = false;
    }
    usb_device_event(s, 1, 0);
    usb_device_event(s, 2, 0);
}

static void usb_pin(void *opaque, int line, int level)
{
    QcomSM8250USBState *s = opaque;
    uint8_t old = s->pins;
    s->pins = level ? s->pins | (1u << line) :
                      s->pins & ~(1u << line);
    if (line == 2 && level && !(old & 4)) {
        qcom_sm8250_usb_bus_reset(s);
    }
    if ((old ^ s->pins) & 1) {
        C(s, OEVT) |= (1u << 8) | ((s->pins & 1) ? 1u << 9 : 0);
    }
    usb_update_link(s);
}

/*
 * One packet of the host, to or from the endpoint's transfer. The caller
 * checked that the endpoint accepts it and read its TRB. False: errp says why.
 */
static bool usb_packet(QcomSM8250USBState *s, unsigned ep, uint32_t trb[4],
                       uint8_t *payload, uint32_t requested, Error **errp)
{
    DWC3Endpoint *p = &s->ep[ep];
    bool in = ep & 1;
    uint64_t address = ((uint64_t)trb[1] << 32) | trb[0];
    uint32_t length = trb[2] & 0xffffff;

    if (p->offset > length || requested > length - p->offset) {
        error_setg(errp, "host packet exceeds the owned TRB buffer");
        return false;
    }
    if (p->offset > UINT64_MAX - address) {
        usb_bus_error(s, address);
        error_setg(errp, "host packet address wraps");
        return false;
    }
    if (!usb_dma(s, address + p->offset, payload, requested, !in)) {
        error_setg(errp, "host packet DMA failed");
        return false;
    }
    p->offset += requested;
    unsigned maxpacket = (p->config[0] >> 3) & 0x7ff;
    bool complete = p->offset == length || (!in && requested < maxpacket);
    if (complete) {
        uint8_t encoded[16];
        trb[2] = (length - p->offset) & 0xffffff;
        trb[3] &= ~TRB_HWO;
        for (unsigned i = 0; i < 4; i++) {
            stl_le_p(encoded + i * 4, trb[i]);
        }
        if (!usb_dma(s, p->trb, encoded, 16, true)) {
            error_setg(errp, "TRB completion write failed");
            return false;
        }
        p->offset = 0;
        if ((trb[3] & TRB_LAST) || !(trb[3] & TRB_CHAIN)) {
            p->active = false;
            usb_ep_event(s, ep, 1, trb[2] ? 2 : 0, p->resource);
        } else {
            if (p->trb > UINT64_MAX - 16) {
                usb_bus_error(s, p->trb);
                p->active = false;
                error_setg(errp, "next TRB address wraps");
                return false;
            }
            p->trb += 16;
            if (trb[3] & TRB_IOC) {
                usb_ep_event(s, ep, 2, 0, p->resource);
            }
        }
    }
    return true;
}

/* Explicit test-host transactions. Reads/writes real guest TRBs and buffers;
 * no completion without controller readiness, a link, ownership and DMA.
 */
static char *usb_get_packet(Object *obj, Error **errp)
{
    QcomSM8250USBState *s = QCOM_SM8250_USB(obj);
    GString *str = g_string_sized_new(s->last_packet_size * 2);
    for (unsigned i = 0; i < s->last_packet_size; i++) {
        g_string_append_printf(str, "%02x", s->last_packet[i]);
    }
    return g_string_free(str, false);
}

static void usb_set_packet(Object *obj, const char *value, Error **errp)
{
    QcomSM8250USBState *s = QCOM_SM8250_USB(obj);
    const char *colon = strchr(value, ':');
    uint8_t payload[4096];
    unsigned ep, requested;
    uint32_t trb[4];
    DWC3Endpoint *p;
    char *end;
    if (!s->test_host || !colon || colon == value) {
        error_setg(errp, "host-packet requires test-host=on and ep:hex or ep:in:length");
        return;
    }
    ep = strtoul(value, &end, 10);
    if (end != colon || ep >= USB_ENDPOINTS) {
        error_setg(errp, "invalid physical endpoint number");
        return;
    }
    bool in = ep & 1;
    const char *data = colon + 1;
    if (in) {
        if (strncmp(data, "in:", 3)) {
            error_setg(errp, "IN transaction requires ep:in:length");
            return;
        }
        unsigned long count = strtoul(data + 3, &end, 10);
        if (end == data + 3 || *end || count > sizeof(payload)) {
            error_setg(errp, "IN length must be 0..4096");
            return;
        }
        requested = count;
    } else {
        size_t len = strlen(data);
        if ((len & 1) || len > sizeof(payload) * 2) {
            error_setg(errp, "OUT packet must contain 0..4096 hex bytes");
            return;
        }
        requested = len / 2;
        for (unsigned i = 0; i < requested; i++) {
            int a = g_ascii_xdigit_value(data[i * 2]);
            int b = g_ascii_xdigit_value(data[i * 2 + 1]);
            if (a < 0 || b < 0) {
                error_setg(errp, "OUT packet contains non-hex bytes");
                return;
            }
            payload[i] = (a << 4) | b;
        }
    }
    p = &s->ep[ep];
    if (!s->connected || !usb_core_ready(s) || !p->active ||
        p->stalled || !(C(s, DALEPENA) & (1u << ep))) {
        error_setg(errp, "endpoint cannot accept a host transaction");
        return;
    }
    if (!usb_read_trb(s, ep, trb)) {
        error_setg(errp, "TRB is inaccessible, unowned or unsupported");
        return;
    }
    if (usb_packet(s, ep, trb, payload, requested, errp)) {
        s->last_packet_size = requested;
        memcpy(s->last_packet, payload, requested);
    }
}

static bool usb_ep_open(QcomSM8250USBState *s, unsigned ep, uint32_t trb[4])
{
    DWC3Endpoint *p = &s->ep[ep];

    return s->connected && usb_core_ready(s) && p->active && !p->stalled &&
           (C(s, DALEPENA) & (1u << ep)) && usb_read_trb(s, ep, trb);
}

void qcom_sm8250_usb_plug(QcomSM8250USBState *s, QcomSM8250USBNotify *notify,
                          void *opaque)
{
    s->notify = notify;
    s->notify_opaque = opaque;
    s->boot_phy = s->boot_power = true;
}

bool qcom_sm8250_usb_connected(QcomSM8250USBState *s)
{
    return s->connected;
}

unsigned qcom_sm8250_usb_max_packet(QcomSM8250USBState *s, unsigned ep)
{
    return MIN((s->ep[ep].config[0] >> 3) & 0x7ff, 1024);
}

bool qcom_sm8250_usb_stalled(QcomSM8250USBState *s, unsigned ep)
{
    return s->ep[ep].stalled;
}

int qcom_sm8250_usb_send(QcomSM8250USBState *s, unsigned ep, const void *data,
                         unsigned size)
{
    uint8_t payload[1024];
    uint32_t trb[4];

    if (s->ep[ep].stalled) {
        return QCOM_USB_STALL;
    }
    if (size > qcom_sm8250_usb_max_packet(s, ep) || !usb_ep_open(s, ep, trb)) {
        return QCOM_USB_NAK;
    }
    memcpy(payload, data, size);
    return usb_packet(s, ep, trb, payload, size, NULL) ? size : QCOM_USB_NAK;
}

int qcom_sm8250_usb_receive(QcomSM8250USBState *s, unsigned ep, void *data)
{
    uint32_t trb[4], size;

    if (s->ep[ep].stalled) {
        return QCOM_USB_STALL;
    }
    if (!usb_ep_open(s, ep, trb)) {
        return QCOM_USB_NAK;
    }
    size = MIN((trb[2] & 0xffffff) - s->ep[ep].offset,
               qcom_sm8250_usb_max_packet(s, ep));
    return usb_packet(s, ep, trb, data, size, NULL) ? size : QCOM_USB_NAK;
}

int qcom_sm8250_usb_setup(QcomSM8250USBState *s, const uint8_t setup[8])
{
    uint32_t trb[4];

    s->ep[0].stalled = s->ep[1].stalled = false;
    if (!usb_ep_open(s, 0, trb) || ((trb[3] >> 4) & 0x3f) != 2) {
        return QCOM_USB_NAK;
    }
    return qcom_sm8250_usb_send(s, 0, setup, 8);
}

void qcom_sm8250_usb_status_stage(QcomSM8250USBState *s, unsigned ep)
{
    if (s->connected && !s->ep[ep].active) {
        usb_ep_event(s, ep, 3, 2, 0);
    }
}

static void usb_reset(Object *obj, ResetType type)
{
    QcomSM8250USBState *s = QCOM_SM8250_USB(obj);
    timer_del(s->timer);
    memset(s->core, 0, sizeof(s->core));
    memset(s->hs, 0, sizeof(s->hs));
    memset(s->ss, 0, sizeof(s->ss));
    memset(s->ss_written, 0, sizeof(s->ss_written));
    memset(s->scratch, 0, sizeof(s->scratch));
    memset(s->event, 0, sizeof(s->event));
    memset(s->last_packet, 0, sizeof(s->last_packet));
    s->last_packet_size = 0;
    s->eud = 0;
    s->host_irq = false;
    s->phy_ready = false;
    s->boot_phy = s->boot_power = s->notify != NULL;
    s->phy_deadline = -1;
    s->hs[0x50 / 4] = 2;
    s->ss[ss_reset(s) / 4] = 1;
    s->ss[ss_status(s) / 4] = 0x40;
    if (!s->instance) {
        s->ss[4 / 4] = 1;
    }
    C(s, GCTL) = 1u << 12;
    /* Explicit, bounded virtual capability profile: USB3 Gen1, 32 physical
     * endpoints, four event buffers, no hibernation or autonomous OTG FSM.
     */
    C(s, GSNPSID) = 0x5533300a;
    C(s, 0xc140) = 0x4020404a;
    C(s, 0xc144) = (4u << 15) | (1u << 24);
    C(s, 0xc14c) = (16u << 18) | (32u << 12) | 5;
    C(s, 0xc15c) = 0x10001000;
    C(s, 0xc600) = 0x1000;
    C(s, 0xc380) = 0x1000;
    C(s, GUSB2PHYCFG) = 1u << 30;
    dwc3_device_reset(s);
    clock_update_hz(s->pipe_clk, 0);
    usb_update_link(s);
}

static int usb_post_load(void *opaque, int version_id)
{
    QcomSM8250USBState *s = opaque;
    if (s->reset_inputs & ~15u || s->pins & ~7u || s->eud != 0 ||
        s->last_packet_size > sizeof(s->last_packet) ||
        s->reset_deadline < -1 || s->generic_deadline < -1 ||
        s->phy_deadline < -1 ||
        (!!(C(s, DCTL) & DCTL_RESET) != (s->reset_deadline >= 0)) ||
        (!!(C(s, DGCMD) & CMD_ACTIVE) != (s->generic_deadline >= 0)) ||
        (s->phy_ready && s->phy_deadline >= 0) ||
        C(s, GSNPSID) != 0x5533300a ||
        C(s, 0xc140) != 0x4020404a ||
        C(s, 0xc144) != ((4u << 15) | (1u << 24)) ||
        C(s, 0xc14c) != ((16u << 18) | (32u << 12) | 5)) {
        return -EINVAL;
    }
    if ((C(s, GDBGFIFOSPACE) & ~0x1ffu) ||
        ((C(s, GDBGFIFOSPACE) >> 5) & 15) > 8 ||
        C(s, GDBGLTSSM) != 0 ||
        C(s, GPRTBIMAP0) || C(s, GPRTBIMAP1) ||
        C(s, GPRTBIMAP_HS0) || C(s, GPRTBIMAP_HS1) ||
        C(s, GPRTBIMAP_FS0) || C(s, GPRTBIMAP_FS1)) {
        qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_SM8250_USB
                      ": invalid migrated debug selector or port map\n");
        return -EINVAL;
    }
    if ((C(s, DCFG) & 7) > 4) {
        qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_SM8250_USB
                      ": unsupported migrated device speed\n");
        return -EINVAL;
    }
    for (unsigned i = 0; i < USB_EVENTS; i++) {
        USBEventRing *e = &s->event[i];
        unsigned size = e->size & 0xfffc;
        if ((e->size & 0x7fff0003u) || (e->address & 3) ||
            (e->count & 3) || (e->write_pos & 3) || e->count > size ||
            (size ? e->write_pos >= size : e->write_pos != 0)) {
            return -EINVAL;
        }
    }
    for (unsigned i = 0; i < USB_ENDPOINTS; i++) {
        DWC3Endpoint *p = &s->ep[i];
        if (p->deadline < -1 ||
            (!!(p->command & CMD_ACTIVE) != (p->deadline >= 0)) ||
            (p->allocated && p->resource != i + 1) ||
            (!p->allocated && p->resource) ||
            (p->active && (!p->allocated || !p->configured || (p->trb & 15))) ||
            (p->configured && ((p->config[1] & 31) >= USB_EVENTS ||
                               !((p->config[0] >> 3) & 0x7ff)))) {
            return -EINVAL;
        }
    }
    for (unsigned i = 0; i < USB_SS_WORDS; i++) {
        if (s->ss_written[i] > 1 || s->ss[i] > 255 ||
            (usb_ss_tx_tuning_reg(s, i * 4) && (s->ss[i] & ~0x3fu)) ||
            ((!usb_ss_reg(s, i * 4, false)) &&
             (s->ss_written[i] || s->ss[i]))) {
            return -EINVAL;
        }
    }
    for (unsigned i = 0; i < USB_HS_WORDS; i++) {
        if ((!usb_hs_reg(i * 4) && s->hs[i]) || s->hs[i] > 255) {
            return -EINVAL;
        }
    }
    if (((s->phy_ready || s->phy_deadline >= 0) &&
         !usb_phy_configuration(s)) ||
        s->ss[ss_status(s) / 4] != (s->phy_ready ? 0 : 0x40)) {
        return -EINVAL;
    }
    /* The input-clock values above have migrated too. Never issue DMA here. */
    clock_set_hz(s->pipe_clk, s->phy_ready ? 125000000 : 0);
    if (s->xhci_mr) {
        memory_region_set_enabled(s->xhci_mr,
                                  !usb_device_mode(s) && usb_core_ready(s));
    }
    usb_update_irq(s);
    usb_schedule(s);
    return 0;
}

static const VMStateDescription vmstate_usb_endpoint = {
    .name = TYPE_QCOM_SM8250_USB "/endpoint",
    .version_id = 1, .minimum_version_id = 1,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_ARRAY(par, DWC3Endpoint, 3),
        VMSTATE_UINT32(command, DWC3Endpoint),
        VMSTATE_UINT32_ARRAY(pending_par, DWC3Endpoint, 3),
        VMSTATE_UINT32_ARRAY(config, DWC3Endpoint, 2),
        VMSTATE_UINT64(trb, DWC3Endpoint),
        VMSTATE_INT64(deadline, DWC3Endpoint),
        VMSTATE_UINT32(offset, DWC3Endpoint),
        VMSTATE_UINT8(resource, DWC3Endpoint),
        VMSTATE_BOOL(configured, DWC3Endpoint),
        VMSTATE_BOOL(allocated, DWC3Endpoint),
        VMSTATE_BOOL(active, DWC3Endpoint),
        VMSTATE_BOOL(stalled, DWC3Endpoint),
        VMSTATE_END_OF_LIST()
    },
};
static const VMStateDescription vmstate_usb_event = {
    .name = TYPE_QCOM_SM8250_USB "/event",
    .version_id = 1, .minimum_version_id = 1,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT64(address, USBEventRing),
        VMSTATE_UINT32(size, USBEventRing),
        VMSTATE_UINT32(count, USBEventRing),
        VMSTATE_UINT32(write_pos, USBEventRing),
        VMSTATE_END_OF_LIST()
    },
};
static const VMStateDescription vmstate_usb = {
    .name = TYPE_QCOM_SM8250_USB,
    .version_id = 1, .minimum_version_id = 1,
    .post_load = usb_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(instance, QcomSM8250USBState),
        VMSTATE_UINT32_EQUAL(profile_key, QcomSM8250USBState),
        VMSTATE_UINT64_EQUAL(command_delay_ns, QcomSM8250USBState),
        VMSTATE_UINT64_EQUAL(phy_delay_ns, QcomSM8250USBState),
        VMSTATE_UINT32_ARRAY(core, QcomSM8250USBState, USB_CORE_WORDS),
        VMSTATE_UINT32_ARRAY(hs, QcomSM8250USBState, USB_HS_WORDS),
        VMSTATE_UINT32_ARRAY(ss, QcomSM8250USBState, USB_SS_WORDS),
        VMSTATE_UINT8_ARRAY(ss_written, QcomSM8250USBState, USB_SS_WORDS),
        VMSTATE_UINT32_ARRAY(scratch, QcomSM8250USBState, USB_SCRATCH_WORDS),
        VMSTATE_STRUCT_ARRAY(ep, QcomSM8250USBState, USB_ENDPOINTS, 1,
                             vmstate_usb_endpoint, DWC3Endpoint),
        VMSTATE_STRUCT_ARRAY(event, QcomSM8250USBState, USB_EVENTS, 1,
                             vmstate_usb_event, USBEventRing),
        VMSTATE_INT64(reset_deadline, QcomSM8250USBState),
        VMSTATE_INT64(generic_deadline, QcomSM8250USBState),
        VMSTATE_INT64(phy_deadline, QcomSM8250USBState),
        VMSTATE_UINT32(generic_pending, QcomSM8250USBState),
        VMSTATE_UINT32(generic_par, QcomSM8250USBState),
        VMSTATE_UINT8(reset_inputs, QcomSM8250USBState),
        VMSTATE_UINT8(pins, QcomSM8250USBState),
        VMSTATE_UINT32(eud, QcomSM8250USBState),
        VMSTATE_BOOL(powered, QcomSM8250USBState),
        VMSTATE_BOOL(phy_ready, QcomSM8250USBState),
        VMSTATE_BOOL(connected, QcomSM8250USBState),
        VMSTATE_BOOL(host_irq, QcomSM8250USBState),
        VMSTATE_UINT8_ARRAY(last_packet, QcomSM8250USBState, 4096),
        VMSTATE_UINT32(last_packet_size, QcomSM8250USBState),
        VMSTATE_CLOCK(ref_clk, QcomSM8250USBState),
        VMSTATE_CLOCK(core_clk, QcomSM8250USBState),
        VMSTATE_CLOCK(aux_clk, QcomSM8250USBState),
        VMSTATE_TIMER_PTR(timer, QcomSM8250USBState),
        VMSTATE_END_OF_LIST()
    },
};

static const Property usb_properties[] = {
    DEFINE_PROP_UINT32("instance", QcomSM8250USBState, instance, 0),
    DEFINE_PROP_BOOL("test-host", QcomSM8250USBState, test_host, false),
    DEFINE_PROP_UINT64("command-delay-ns", QcomSM8250USBState,
                       command_delay_ns, 1000),
    DEFINE_PROP_UINT64("phy-delay-ns", QcomSM8250USBState, phy_delay_ns, 1000),
};

static void usb_realize(DeviceState *dev, Error **errp)
{
    QcomSM8250USBState *s = QCOM_SM8250_USB(dev);
    if (s->instance > 1 || !s->command_delay_ns || !s->phy_delay_ns ||
        s->command_delay_ns > 1000000 || s->phy_delay_ns > 1000000 ||
        !s->dma_mr) {
        error_setg(errp, "USB requires instance 0..1, DMA memory and "
                         "command/PHY delays 1..1000000 ns");
        return;
    }
    s->profile_key = 0x82500000 | s->test_host;
    memory_region_set_size(&s->regions[QCOM_USB_SS_PHY],
                            s->instance ? 0x1000 : 0x2000);
    address_space_init(&s->dma_as, s->dma_mr, TYPE_QCOM_SM8250_USB);
    s->xhci = qdev_new(TYPE_XHCI_SYSBUS);
    object_property_add_child(OBJECT(dev), "host", OBJECT(s->xhci));
    /*
     * The board's Android device tree hands interrupter 2 to the audio DSP
     * (qcom,usb-audio-intr-num), so there are at least three. Only the line
     * of interrupter 0 is known to reach the GIC; the others are not wired.
     */
    qdev_prop_set_uint32(s->xhci, "intrs", 3);
    qdev_prop_set_uint32(s->xhci, "slots", 32);
    qdev_prop_set_uint32(s->xhci, "p2", 1);
    qdev_prop_set_uint32(s->xhci, "p3", 1);
    if (!object_property_set_link(OBJECT(s->xhci), "dma",
                                   OBJECT(&s->host_dma_mr), errp) ||
        !sysbus_realize(SYS_BUS_DEVICE(s->xhci), errp)) {
        return;
    }
    qdev_init_gpio_in_named(dev, usb_host_irq, "host-irq", 1);
    sysbus_connect_irq(SYS_BUS_DEVICE(s->xhci), 0,
                      qdev_get_gpio_in_named(dev, "host-irq", 0));
    s->xhci_mr = sysbus_mmio_get_region(SYS_BUS_DEVICE(s->xhci), 0);
    memory_region_add_subregion_overlap(&s->regions[QCOM_USB_CORE], 0,
                                        s->xhci_mr, 1);
    object_unref(OBJECT(s->xhci));
}

static void usb_init(Object *obj)
{
    QcomSM8250USBState *s = QCOM_SM8250_USB(obj);
    static const uint64_t sizes[] = { 0x100000, 0x110, 0x2000, 4 };
    static const char *names[] = { "core", "hs-phy", "ss-phy", "eud" };

    s->reset_deadline = -1;
    s->generic_deadline = -1;
    s->phy_deadline = -1;
    for (unsigned i = 0; i < USB_ENDPOINTS; i++) {
        s->ep[i].deadline = -1;
    }
    s->timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, usb_timer, s);
    memory_region_init_iommu(&s->host_dma_mr, sizeof(s->host_dma_mr),
                             TYPE_QCOM_USB_HOST_DMA, obj,
                             TYPE_QCOM_SM8250_USB "/host-dma", UINT64_MAX);
    for (unsigned i = 0; i < QCOM_USB_REGIONS; i++) {
        s->windows[i].s = s;
        s->windows[i].index = i;
        g_autofree char *name = g_strdup_printf(TYPE_QCOM_SM8250_USB "/%s",
                                               names[i]);
        if (i == QCOM_USB_CORE) {
            memory_region_init(&s->regions[i], obj, name, sizes[i]);
            memory_region_init_io(&s->core_mr, obj, &usb_ops, &s->windows[i],
                                   name, sizes[i]);
            memory_region_add_subregion(&s->regions[i], 0, &s->core_mr);
        } else {
            memory_region_init_io(&s->regions[i], obj, &usb_ops, &s->windows[i],
                                   name, sizes[i]);
        }
        sysbus_init_mmio(SYS_BUS_DEVICE(obj), &s->regions[i]);
    }
    for (unsigned i = 0; i < ARRAY_SIZE(s->irq); i++) {
        sysbus_init_irq(SYS_BUS_DEVICE(obj), &s->irq[i]);
    }
    qdev_init_gpio_in_named(DEVICE(obj), usb_power, "power", 1);
    qdev_init_gpio_in_named(DEVICE(obj), usb_reset_input, "reset", 4);
    qdev_init_gpio_in_named(DEVICE(obj), usb_pin, "pins", 3);
    s->ref_clk = qdev_init_clock_in(DEVICE(obj), "ref-clk", usb_clock_changed,
                                  s, ClockUpdate);
    s->core_clk = qdev_init_clock_in(DEVICE(obj), "core-clk", usb_clock_changed,
                                   s, ClockUpdate);
    s->aux_clk = qdev_init_clock_in(DEVICE(obj), "aux-clk", usb_clock_changed,
                                  s, ClockUpdate);
    s->pipe_clk = qdev_init_clock_out(DEVICE(obj), "pipe");
    object_property_add_link(obj, "dma-memory", TYPE_MEMORY_REGION,
                              (Object **)&s->dma_mr,
                              qdev_prop_allow_set_link_before_realize,
                              OBJ_PROP_LINK_STRONG);
    object_property_add_str(obj, "host-packet", usb_get_packet, usb_set_packet);
}

static void usb_finalize(Object *obj)
{
    QcomSM8250USBState *s = QCOM_SM8250_USB(obj);
    timer_free(s->timer);
    if (s->dma_as.root) {
        address_space_destroy(&s->dma_as);
    }
}
static void usb_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);
    ResettableClass *rc = RESETTABLE_CLASS(klass);
    dc->desc = "SM8250 USB PHY and DWC3 digital reference controller";
    dc->realize = usb_realize;
    dc->vmsd = &vmstate_usb;
    device_class_set_props(dc, usb_properties);
    rc->phases.hold = usb_reset;
}
static const TypeInfo usb_type = {
    .name = TYPE_QCOM_SM8250_USB,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(QcomSM8250USBState),
    .instance_init = usb_init,
    .instance_finalize = usb_finalize,
    .class_init = usb_class_init,
};
static void usb_host_iommu_class_init(ObjectClass *klass, const void *data)
{
    IOMMUMemoryRegionClass *imrc = IOMMU_MEMORY_REGION_CLASS(klass);
    imrc->translate = usb_host_translate;
}

static const TypeInfo usb_host_iommu_type = {
    .name = TYPE_QCOM_USB_HOST_DMA,
    .parent = TYPE_IOMMU_MEMORY_REGION,
    .class_init = usb_host_iommu_class_init,
};

static void usb_register_types(void)
{
    type_register_static(&usb_type);
    type_register_static(&usb_host_iommu_type);
}
type_init(usb_register_types)
