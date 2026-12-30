/*
 * SM8250 SDCC2: existing SDHCI engine plus the MCI-removed MSM interface.
 * SPDX-License-Identifier: GPL-2.0-only
 *
 * Contract: Lenovo kernel 9d8abebf, sdhci-msm.c and kona.dtsi. The reference
 * board has no SD card. Power requests are acknowledged by guest software;
 * neither a request nor an acknowledgement inserts a card. DLL registers
 * retain digital configuration, but this device does not claim analog lock.
 */
#include "qemu/osdep.h"
#include "hw/sd/qcom-sm8250-sdhci.h"
#include "hw/core/clock.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-clock.h"
#include "hw/core/qdev-properties.h"
#include "migration/vmstate.h"
#include "qapi/error.h"
#include "qemu/bitops.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "sdhci-internal.h"

/* An explicit reference personality, not a captured silicon revision. */
#define REFERENCE_CORE_VERSION UINT32_C(0x10000071)
/* QEMU's implemented v3 ADMA2/SDMA, 64-bit bus, four-bit removable slot. */
#define REFERENCE_CAPS UINT32_C(0x116834b4)
/* sdhci_msm_probe enables host 8-bit capability even on four-bit slots. */
#define CAPS_OVERRIDE (BIT(18) | BIT(25) | BIT(26) | BIT(28))
#define BUS_OFF BIT(0)
#define BUS_ON BIT(1)
#define IO_LOW BIT(2)
#define IO_HIGH BIT(3)
#define PWR_BUS_MASK (BUS_OFF | BUS_ON)
#define PWR_IO_MASK (IO_LOW | IO_HIGH)
#define PWR_ALL (PWR_BUS_MASK | PWR_IO_MASK)
#define VENDOR_SPEC 0x20c
#define VENDOR_FUNC2 0x210
#define VENDOR_CAPS 0x21c
#define PWR_STATUS 0x240
#define PWR_MASK 0x244
#define PWR_CLEAR 0x248
#define PWR_CTL 0x24c
#define FUNC2_RESET_REQ BIT(21)
#define SDCC_HOSTCTL2_MASK UINT16_C(0x80ff)

typedef struct MsmRegister {
    uint16_t offset;
    uint32_t writable;
    uint32_t reset;
} MsmRegister;

/* Only defined v5 registers, not a RAM or catch-all RAZ vendor aperture. */
static const MsmRegister msm_registers[] = {
    { 0x200, 0x67ffffff, 0 },      /* DLL_CONFIG: HSR low16, phase, clock/reset */
    { 0x208, 0, 0 },               /* DLL_STATUS: no analog lock/calibration */
    { VENDOR_SPEC, 0x003d8bde, 0xa1c },
    { VENDOR_FUNC2, BIT(20) | BIT(21) | BIT(25), 0 },
    { 0x214, 0, 0 },               /* ADMA error address, low */
    { 0x218, 0, 0 },               /* ADMA error address, high */
    { VENDOR_CAPS, UINT32_MAX, REFERENCE_CAPS },
    { 0x224, BIT(0) | BIT(1) | BIT(6), 0 }, /* DDR_200_CFG */
    { PWR_STATUS, 0, 0 },
    { PWR_MASK, PWR_ALL, 0 },
    { PWR_CLEAR, PWR_ALL, 0 },
    { PWR_CTL, PWR_ALL, 0 },
    { 0x250, BIT(3) | BIT(10) | BIT(13) | BIT(14), BIT(14) },
    { 0x254, BIT(0) | (0xff << 10) | BIT(18) | BIT(21), 0 },
    { 0x258, BIT(1) | BIT(4), 0x10 }, /* DLL_CONFIG3 */
    /* Full HSR words where the source does not define a narrower field. */
    { 0x25c, UINT32_MAX, 0x80040873 }, /* DDR_CONFIG */
    { 0x308, 0, 0 },               /* MCI_FIFO_CNT */
    { 0x318, 0, REFERENCE_CORE_VERSION },
    { 0x320, 0, BIT(29) },         /* GENERICS: switchable signaling voltage */
    { 0x324, 0, 0 },               /* MCI_STATUS */
    { 0x328, 0, 0 },               /* IP_CATALOG: optional debug IP absent */
    { 0x32c, BIT(31) | 0x7f, 0 }, /* TESTBUS selector, no debug instrumentation */
    { 0x358, 0, 0 },               /* unimplemented testbus data is unavailable */
    { 0x35c, 0, 0 },               /* MCI_DATA_CNT */
    { 0x388, UINT32_MAX, 0x10800 }, /* DLL_USR_CTL, full HSR word */
};

struct QcomSm8250SdhciState {
    SDHCIState parent_obj;
    MemoryRegion vendor;
    const MemoryRegionOps *generic_ops;
    Clock *clocks[QCOM_SDCC2_CLOCKS];
    qemu_irq power_irq;
    qemu_irq card_present;
    uint32_t profile;
    uint32_t regs[ARRAY_SIZE(msm_registers)];
    uint8_t gates;
    bool reset_asserted;
    bool loading;
};

struct QcomSm8250SdhciClass {
    DeviceClass parent_class;
    DeviceRealize parent_realize;
    DeviceReset parent_reset;
};

static int msm_index(hwaddr offset)
{
    for (size_t i = 0; i < ARRAY_SIZE(msm_registers); i++) {
        if (msm_registers[i].offset == offset) {
            return i;
        }
    }
    return -1;
}

static uint32_t *msm_reg(QcomSm8250SdhciState *s, hwaddr offset)
{
    int i = msm_index(offset);

    assert(i >= 0);
    return &s->regs[i];
}

static bool msm_core_running(QcomSm8250SdhciState *s)
{
    return !s->reset_asserted && (s->gates & BIT(QCOM_SDCC2_CORE)) &&
           clock_get_hz(s->clocks[QCOM_SDCC2_CORE]) != 0;
}

static bool msm_accessible(QcomSm8250SdhciState *s)
{
    /* The AHB branch has no known parent rate; its real gate is sufficient. */
    return !s->reset_asserted && (s->gates & BIT(QCOM_SDCC2_IFACE));
}

static void msm_hc_irq(SDHCIState *h)
{
    /* Same latched and wakeup conditions as generic SDHCI's slot interrupt. */
    qemu_set_irq(h->irq, (h->norintsts & h->norintsigen) ||
                          (h->errintsts & h->errintsigen) ||
                ((h->norintsts & SDHC_NIS_INSERT) &&
                 (h->wakcon & SDHC_WKUP_ON_INS)) ||
                ((h->norintsts & SDHC_NIS_REMOVE) &&
                 (h->wakcon & SDHC_WKUP_ON_RMV)));
}

static void msm_sync(QcomSm8250SdhciState *s)
{
    SDHCIState *h = &s->parent_obj;

    if (s->loading || !DEVICE(s)->realized) {
        return;
    }
    if (msm_core_running(s) && (h->clkcon & SDHC_CLOCK_INT_EN)) {
        h->clkcon |= SDHC_CLOCK_INT_STABLE;
    } else {
        h->clkcon &= ~SDHC_CLOCK_INT_STABLE;
    }
    if (!SDHC_CLOCK_IS_ON(h->clkcon)) {
        if (timer_pending(h->transfer_timer) ||
            (h->prnsts & (SDHC_DOING_READ | SDHC_DOING_WRITE))) {
            /* A stopped producer cannot continue a pending DMA callback. */
            timer_del(h->transfer_timer);
            h->prnsts &= ~(SDHC_SPACE_AVAILABLE | SDHC_DATA_AVAILABLE |
                           SDHC_DOING_READ | SDHC_DOING_WRITE |
                           SDHC_DATA_INHIBIT | SDHC_DAT_LINE_ACTIVE);
            h->data_count = 0;
            h->stopped_state = 0;
            if (h->errintstsen & BIT(4)) { /* standard data timeout */
                h->errintsts |= BIT(4);
                h->norintsts |= SDHC_NIS_ERR;
            }
            msm_hc_irq(h);
        }
    }
    qemu_set_irq(s->power_irq,
                 !!(*msm_reg(s, PWR_STATUS) & *msm_reg(s, PWR_MASK)));
    qemu_set_irq(s->card_present, sdbus_get_inserted(&h->sdbus));
}

static void msm_request(QcomSm8250SdhciState *s, uint32_t request)
{
    uint32_t domain = request & PWR_BUS_MASK ? PWR_BUS_MASK : PWR_IO_MASK;

    *msm_reg(s, PWR_STATUS) = (*msm_reg(s, PWR_STATUS) & ~domain) | request;
    /* The request does not acknowledge its own success. */
    *msm_reg(s, PWR_CTL) &= ~domain;
}

static MemTxResult msm_bad(hwaddr off, bool write)
{
    qemu_log_mask(LOG_GUEST_ERROR,
                  TYPE_QCOM_SM8250_SDHCI ": invalid %s @0x%" HWADDR_PRIx "\n",
                  write ? "write" : "read", off);
    return MEMTX_ERROR;
}

static bool msm_size_ok(hwaddr off, unsigned size)
{
    return (size == 1 || size == 2 || size == 4) && !(off & (size - 1)) &&
           (off & 3) + size <= 4;
}

static bool msm_standard_reg(hwaddr off)
{
    return (off & ~3) <= 0x5c || (off & ~3) == SDHC_SLOT_INT_STATUS;
}

static MemTxResult msm_standard_read(void *opaque, hwaddr off, uint64_t *v,
                                     unsigned size, MemTxAttrs attrs)
{
    QcomSm8250SdhciState *s = opaque;

    *v = 0;
    if (!msm_size_ok(off, size) || !msm_standard_reg(off) ||
        !msm_accessible(s)) {
        return msm_bad(off, false);
    }
    msm_sync(s);
    if ((off & ~3) == SDHC_BDATA &&
        (!msm_core_running(s) || !sdbus_get_inserted(&s->parent_obj.sdbus))) {
        return msm_bad(off, false);
    }
    if ((off & ~3) == SDHC_FEAER) {
        return MEMTX_OK; /* Standard force-event write strobes. */
    }
    *v = s->generic_ops->read(&s->parent_obj, off, size);
    return MEMTX_OK;
}

static MemTxResult msm_standard_write(void *opaque, hwaddr off, uint64_t v,
                                      unsigned size, MemTxAttrs attrs)
{
    QcomSm8250SdhciState *s = opaque;
    SDHCIState *h = &s->parent_obj;
    uint8_t old_power = h->pwrcon;
    uint16_t old_hostctl2 = h->hostctl2;
    unsigned shift = (off & 3) * 8;
    uint32_t mask, value;
    uint16_t no_media_blksize = 0;
    bool no_media_data = false, no_media_data_issued = false;

    if (!msm_size_ok(off, size) || !msm_standard_reg(off) ||
        !msm_accessible(s)) {
        return msm_bad(off, true);
    }
    mask = MAKE_64BIT_MASK(shift, size * 8);
    value = v << shift;
    msm_sync(s);
    if ((off & ~3) == SDHC_BDATA &&
        (!msm_core_running(s) || !sdbus_get_inserted(&h->sdbus))) {
        return msm_bad(off, true);
    }
    if ((off & ~3) == SDHC_SYSAD &&
        (!msm_core_running(s) || !sdbus_get_inserted(&h->sdbus))) {
        /* Address configuration is legal; absence cannot trigger SDMA. */
        h->sdmasysad = (h->sdmasysad & ~mask) | value;
        return MEMTX_OK;
    }
    if ((off & ~3) == SDHC_TRNMOD && (mask & 0xff000000) &&
        !sdbus_get_inserted(&h->sdbus)) {
        uint16_t command = (h->cmdreg & ~(mask >> 16)) | (value >> 16);

        if ((command & (SDHC_CMD_DATA_PRESENT | SDHC_CMD_RESPONSE)) ==
            SDHC_CMD_DATA_PRESENT && (h->blksize & 0xfff)) {
            /*
             * A no-response command may be clocked, but an empty slot has
             * no data producer. Reuse generic command/register handling
             * with its data engine suppressed; retain the guest's block
             * size and report a data timeout, never a completed transfer.
             * Valid no-card state cannot have a pending data callback.
             */
            if (timer_pending(h->transfer_timer)) {
                return msm_bad(off, true);
            }
            no_media_data = true;
            no_media_blksize = h->blksize;
            no_media_data_issued = SDHC_CLOCK_IS_ON(h->clkcon) &&
                !(h->prnsts & SDHC_DATA_INHIBIT) && !h->stopped_state;
            h->blksize = 0;
        }
    }
    s->generic_ops->write(h, off, v, size);
    if (no_media_data) {
        h->blksize = no_media_blksize;
        if (no_media_data_issued && (h->errintstsen & BIT(4))) {
            h->errintsts |= BIT(4); /* standard data timeout */
            h->norintsts |= SDHC_NIS_ERR;
            msm_hc_irq(h);
        }
    }

    if ((off & ~3) == SDHC_HOSTCTL && (mask & 0xff00)) {
        /* MSM keeps the requested value while the guest handles PWRCTL. */
        h->pwrcon = (value >> 8) & 0xf;
        if ((old_power ^ h->pwrcon) & SDHC_POWER_ON) {
            msm_request(s, h->pwrcon & SDHC_POWER_ON ? BUS_ON : BUS_OFF);
        }
    }
    if ((off & ~3) == SDHC_ACMD12ERRSTS) {
        /* No analog tuning result is manufactured by selecting a clock. */
        h->hostctl2 &= SDCC_HOSTCTL2_MASK &
                       ~R_SDHC_HOSTCTL2_SAMPLING_CLKSEL_MASK;
        if ((old_hostctl2 ^ h->hostctl2) & R_SDHC_HOSTCTL2_V18_ENA_MASK) {
            msm_request(s, h->hostctl2 & R_SDHC_HOSTCTL2_V18_ENA_MASK ?
                        IO_LOW : IO_HIGH);
        }
    }
    if ((off & ~3) == SDHC_CLKCON && (mask & 0xff000000)) {
        uint8_t reset = value >> 24;

        if ((reset & 7) == (SDHC_RESET_CMD | SDHC_RESET_DATA)) {
            s->generic_ops->write(h, SDHC_SWRST, SDHC_RESET_CMD, 1);
            s->generic_ops->write(h, SDHC_SWRST, SDHC_RESET_DATA, 1);
        }
        if (reset & SDHC_RESET_ALL) {
            if (reset != SDHC_RESET_ALL) {
                s->generic_ops->write(h, SDHC_SWRST, SDHC_RESET_ALL, 1);
            }
            if (old_power & SDHC_POWER_ON) {
                msm_request(s, BUS_OFF);
            }
            qemu_set_irq(h->irq, 0);
        }
    }
    msm_sync(s);
    return MEMTX_OK;
}

static bool msm_caps_valid(uint32_t value)
{
    return (value & ~CAPS_OVERRIDE) == (REFERENCE_CAPS & ~CAPS_OVERRIDE);
}

static MemTxResult msm_vendor_read(void *opaque, hwaddr offset, uint64_t *v,
                                   unsigned size, MemTxAttrs attrs)
{
    QcomSm8250SdhciState *s = opaque;
    hwaddr off = offset + QCOM_SM8250_SDCC2_STANDARD_SIZE;
    int i = msm_index(off & ~3);
    uint32_t value;

    *v = 0;
    if (i < 0 || !msm_size_ok(off, size) || !msm_accessible(s)) {
        return msm_bad(off, false);
    }
    msm_sync(s);
    value = s->regs[i];
    if ((off & ~3) == 0x214 && s->parent_obj.admaerr) {
        value = s->parent_obj.admasysaddr;
    } else if ((off & ~3) == 0x218 && s->parent_obj.admaerr) {
        value = s->parent_obj.admasysaddr >> 32;
    }
    *v = (value >> ((off & 3) * 8)) & MAKE_64BIT_MASK(0, size * 8);
    return MEMTX_OK;
}

static MemTxResult msm_vendor_write(void *opaque, hwaddr offset, uint64_t v,
                                    unsigned size, MemTxAttrs attrs)
{
    QcomSm8250SdhciState *s = opaque;
    SDHCIState *h = &s->parent_obj;
    hwaddr off = offset + QCOM_SM8250_SDCC2_STANDARD_SIZE;
    int i = msm_index(off & ~3);
    uint32_t value, mask;

    if (i < 0 || !msm_size_ok(off, size) || !msm_accessible(s) ||
        !msm_registers[i].writable) {
        return msm_bad(off, true);
    }
    mask = MAKE_64BIT_MASK((off & 3) * 8, size * 8);
    value = (s->regs[i] & ~mask) | ((uint32_t)v << ((off & 3) * 8));
    if ((value & ~msm_registers[i].writable) !=
        (msm_registers[i].reset & ~msm_registers[i].writable) ||
        ((off & ~3) == VENDOR_CAPS && !msm_caps_valid(value))) {
        return msm_bad(off, true);
    }
    switch (off & ~3) {
    case PWR_CLEAR:
        *msm_reg(s, PWR_STATUS) &= ~value;
        break;
    case VENDOR_CAPS:
        s->regs[i] = value;
        h->capareg = (h->capareg & UINT64_C(0xffffffff00000000)) | value;
        break;
    case VENDOR_FUNC2:
        /* Digital host reset strobe; no media or DLL calibration result. */
        if (value & FUNC2_RESET_REQ) {
            uint8_t old_power = h->pwrcon;

            s->generic_ops->write(h, SDHC_SWRST, SDHC_RESET_ALL, 1);
            if (old_power & SDHC_POWER_ON) {
                msm_request(s, BUS_OFF);
            }
            qemu_set_irq(h->irq, 0);
        }
        s->regs[i] = value & ~FUNC2_RESET_REQ;
        break;
    default:
        s->regs[i] = value;
        break;
    }
    msm_sync(s);
    return MEMTX_OK;
}

static const MemoryRegionOps msm_standard_ops = {
    .read_with_attrs = msm_standard_read,
    .write_with_attrs = msm_standard_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 4, .unaligned = true },
    .impl = { .min_access_size = 1, .max_access_size = 4, .unaligned = true },
};

static const MemoryRegionOps msm_vendor_ops = {
    .read_with_attrs = msm_vendor_read,
    .write_with_attrs = msm_vendor_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 4, .unaligned = true },
    .impl = { .min_access_size = 1, .max_access_size = 4, .unaligned = true },
};

static void msm_reset(DeviceState *dev)
{
    QcomSm8250SdhciState *s = QCOM_SM8250_SDHCI(dev);
    QcomSm8250SdhciClass *k = QCOM_SM8250_SDHCI_GET_CLASS(s);

    k->parent_reset(dev);
    for (size_t i = 0; i < ARRAY_SIZE(msm_registers); i++) {
        s->regs[i] = msm_registers[i].reset;
    }
    s->parent_obj.capareg = REFERENCE_CAPS;
    qemu_set_irq(s->parent_obj.irq, 0);
    msm_sync(s);
}

static void msm_gate(void *opaque, int n, int level)
{
    QcomSm8250SdhciState *s = opaque;

    s->gates = deposit32(s->gates, n, 1, !!level);
    msm_sync(s);
}

static void msm_clock(void *opaque, ClockEvent event)
{
    msm_sync(opaque);
}

static void msm_reset_input(void *opaque, int n, int level)
{
    QcomSm8250SdhciState *s = opaque;

    if (level && !s->reset_asserted && DEVICE(s)->realized && !s->loading) {
        msm_reset(DEVICE(s));
    }
    s->reset_asserted = !!level;
    msm_sync(s);
}

static int msm_pre_load(void *opaque)
{
    QcomSm8250SdhciState *s = opaque;

    s->loading = true;
    return 0;
}

static bool msm_standard_reset_clean(SDHCIState *h)
{
    /* Generic power-on reset clears these writable fields, not FIFO bytes. */
    return !(h->sdmasysad || h->blksize || h->blkcnt || h->argument ||
             h->trnmod || h->cmdreg || h->rspreg[0] || h->rspreg[1] ||
             h->rspreg[2] || h->rspreg[3] || h->hostctl1 || h->pwrcon ||
             h->blkgap || h->wakcon || h->clkcon || h->timeoutcon ||
             h->admaerr || h->norintsts || h->errintsts ||
             h->norintstsen || h->errintstsen || h->norintsigen ||
             h->errintsigen || h->acmd12errsts || h->hostctl2 ||
             h->admasysaddr || h->data_count || h->stopped_state);
}

static int msm_post_load(void *opaque, int version_id)
{
    QcomSm8250SdhciState *s = opaque;
    SDHCIState *h = &s->parent_obj;

    for (size_t i = 0; i < ARRAY_SIZE(msm_registers); i++) {
        uint32_t ro = ~msm_registers[i].writable;

        if (msm_registers[i].offset == PWR_STATUS) {
            ro = ~(uint32_t)PWR_ALL;
        }
        if ((s->regs[i] & ro) != (msm_registers[i].reset & ro) ||
            (s->reset_asserted && s->regs[i] != msm_registers[i].reset)) {
            return -EINVAL;
        }
    }
    if (s->gates & ~3 || !msm_caps_valid(*msm_reg(s, VENDOR_CAPS)) ||
        *msm_reg(s, PWR_CLEAR) ||
        (*msm_reg(s, VENDOR_FUNC2) & FUNC2_RESET_REQ) ||
        ((*msm_reg(s, PWR_STATUS) & PWR_BUS_MASK) == PWR_BUS_MASK) ||
        ((*msm_reg(s, PWR_STATUS) & PWR_IO_MASK) == PWR_IO_MASK) ||
        h->pwrcon & ~0xf || h->hostctl2 & ~SDCC_HOSTCTL2_MASK ||
        (h->hostctl2 & R_SDHC_HOSTCTL2_SAMPLING_CLKSEL_MASK) ||
        (!!(h->prnsts & SDHC_CARD_PRESENT) != sdbus_get_inserted(&h->sdbus)) ||
        h->pending_insert_state || h->buf_maxsz != 512 ||
        h->data_count >= h->buf_maxsz ||
        (h->blksize & 0xfff) > h->buf_maxsz || h->stopped_state > 2 ||
        (!sdbus_get_inserted(&h->sdbus) &&
         (h->data_count || h->stopped_state ||
          timer_pending(h->insert_timer) || timer_pending(h->transfer_timer) ||
          (h->prnsts & (SDHC_CMD_INHIBIT | SDHC_SPACE_AVAILABLE |
                       SDHC_DATA_AVAILABLE |
                       SDHC_DOING_READ | SDHC_DOING_WRITE |
                       SDHC_DATA_INHIBIT | SDHC_DAT_LINE_ACTIVE)))) ||
        ((h->clkcon & SDHC_CLOCK_INT_STABLE) &&
         (!(h->clkcon & SDHC_CLOCK_INT_EN) || !msm_core_running(s))) ||
        (s->reset_asserted && !msm_standard_reset_clean(h))) {
        return -EINVAL;
    }
    h->capareg = *msm_reg(s, VENDOR_CAPS);
    s->loading = false;
    /* Re-drive the generic latched HC interrupt and the separate power IRQ. */
    msm_hc_irq(h);
    msm_sync(s);
    return 0;
}

static const VMStateDescription msm_vmstate = {
    .name = TYPE_QCOM_SM8250_SDHCI,
    .version_id = 1,
    .minimum_version_id = 1,
    .pre_load = msm_pre_load,
    .post_load = msm_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(profile, QcomSm8250SdhciState),
        VMSTATE_UINT32_ARRAY(regs, QcomSm8250SdhciState,
                             ARRAY_SIZE(msm_registers)),
        VMSTATE_UINT8(gates, QcomSm8250SdhciState),
        VMSTATE_BOOL(reset_asserted, QcomSm8250SdhciState),
        VMSTATE_ARRAY_CLOCK(clocks, QcomSm8250SdhciState, QCOM_SDCC2_CLOCKS),
        VMSTATE_STRUCT(parent_obj, QcomSm8250SdhciState, 1,
                        sdhci_vmstate, SDHCIState),
        /* Generic v1 state predates Host Control 2. */
        VMSTATE_UINT16(parent_obj.hostctl2, QcomSm8250SdhciState),
        VMSTATE_END_OF_LIST()
    },
};

static void msm_realize(DeviceState *dev, Error **errp)
{
    ERRP_GUARD();
    QcomSm8250SdhciState *s = QCOM_SM8250_SDHCI(dev);
    QcomSm8250SdhciClass *k = QCOM_SM8250_SDHCI_GET_CLASS(s);
    SDHCIState *h = &s->parent_obj;

    if (h->capareg != REFERENCE_CAPS || h->sd_spec_version != 3 ||
        h->uhs_mode != UHS_I || h->pending_insert_quirk) {
        error_setg(errp, TYPE_QCOM_SM8250_SDHCI ": incompatible reference profile");
        return;
    }
    k->parent_realize(dev, errp);
    if (*errp) {
        return;
    }
    /* Parent realize installs the standard bank and HC IRQ first. */
    sysbus_init_mmio(SYS_BUS_DEVICE(s), &s->vendor);
    sysbus_init_irq(SYS_BUS_DEVICE(s), &s->power_irq);
}

static void msm_init(Object *obj)
{
    QcomSm8250SdhciState *s = QCOM_SM8250_SDHCI(obj);
    SDHCIState *h = &s->parent_obj;
    DeviceState *dev = DEVICE(obj);
    static const char *const names[] = { "iface-clk", "core-clk" };

    s->profile = 0x82500201;
    s->generic_ops = h->io_ops;
    h->io_ops = &msm_standard_ops;
    qdev_prop_set_uint8(dev, "sd-spec-version", 3);
    qdev_prop_set_uint8(dev, "uhs", UHS_I);
    qdev_prop_set_uint64(dev, "capareg", REFERENCE_CAPS);
    memory_region_init_io(&s->vendor, obj, &msm_vendor_ops, s,
                          "sdcc2-vendor", QCOM_SM8250_SDCC2_VENDOR_SIZE);
    for (unsigned i = 0; i < QCOM_SDCC2_CLOCKS; i++) {
        s->clocks[i] = qdev_init_clock_in(dev, names[i], msm_clock,
                                         s, ClockUpdate);
    }
    qdev_init_gpio_in_named(dev, msm_gate, "gate", QCOM_SDCC2_CLOCKS);
    qdev_init_gpio_in_named(dev, msm_reset_input, "reset", 1);
    qdev_init_gpio_out_named(dev, &s->card_present, "card-present", 1);
    for (size_t i = 0; i < ARRAY_SIZE(msm_registers); i++) {
        s->regs[i] = msm_registers[i].reset;
    }
}

static void msm_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);
    QcomSm8250SdhciClass *k = QCOM_SM8250_SDHCI_CLASS(klass);

    device_class_set_parent_realize(dc, msm_realize, &k->parent_realize);
    k->parent_reset = dc->legacy_reset;
    device_class_set_legacy_reset(dc, msm_reset);
    dc->vmsd = &msm_vmstate;
    dc->user_creatable = false;
    dc->desc = "SM8250 SDCC2 digital reference controller";
}

static const TypeInfo msm_type_info = {
    .name = TYPE_QCOM_SM8250_SDHCI,
    .parent = TYPE_SYSBUS_SDHCI,
    .instance_size = sizeof(QcomSm8250SdhciState),
    .class_size = sizeof(QcomSm8250SdhciClass),
    .instance_init = msm_init,
    .class_init = msm_class_init,
};

static void msm_register_types(void)
{
    type_register_static(&msm_type_info);
}
type_init(msm_register_types)
