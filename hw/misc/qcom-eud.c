/*
 * Qualcomm EUD digital control reference.
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * Register accesses follow the pinned downstream EUD driver. External host
 * control signals and event requests are explicit GPIO inputs. There is no
 * USB host, UART transport, debug authorization or secure firmware emulation.
 * See tb371fc/docs/eud.md for the source contract and its limits.
 */
#include "qemu/osdep.h"
#include "hw/misc/qcom-eud.h"
#include "hw/core/irq.h"
#include "hw/core/clock.h"
#include "hw/core/qdev-clock.h"
#include "hw/core/resettable.h"
#include "hw/core/smccc-provider.h"
#include "migration/vmstate.h"
#include "qemu/error-report.h"
#include "qemu/log.h"
#include "qemu/module.h"

#define EUD_INT_MASK           0x0024
#define EUD_INT_STATUS         0x0044
#define EUD_CTL_OUT            0x0074
#define EUD_VBUS_CLEAR         0x0080
#define EUD_CHARGER_CLEAR      0x0084
#define EUD_CSR_ENABLE         0x1014
#define EUD_SW_ATTACH          0x1018

#define EUD_INT_RX             BIT(0)
#define EUD_INT_TX             BIT(1)
#define EUD_INT_VBUS           BIT(2)
#define EUD_INT_CHARGER        BIT(3)
#define EUD_INT_SAFE_MODE      BIT(4)
#define EUD_INT_ALL            0x1f
#define EUD_INT_CONTROL        0x1c

#define EUD_SCM_IO_READ32       UINT32_C(0x82000501)
#define EUD_SCM_IO_READ64       UINT32_C(0xc2000501)
#define EUD_SCM_IO_WRITE32      UINT32_C(0x82000502)
#define EUD_SCM_IO_WRITE64      UINT32_C(0xc2000502)

struct QcomEudState {
    SysBusDevice parent_obj;
    MemoryRegion registers;
    MemoryRegion mode_status;
    Clock *ahb_clk;
    qemu_irq irq;

    uint32_t csr_enable;
    uint32_t mode_enable;
    uint32_t interrupt_mask;
    uint32_t interrupt_pending;
    uint32_t vbus_clear;
    uint32_t charger_clear;
    uint32_t sw_attach;
    uint32_t uart_interrupt_enable;
    uint8_t host_signal[QCOM_EUD_HOST_SIGNAL_COUNT];
    uint8_t host_event[QCOM_EUD_HOST_EVENT_COUNT];
};

static void eud_update_irq(QcomEudState *s)
{
    qemu_set_irq(s->irq, clock_get_hz(s->ahb_clk) &&
                 s->csr_enable && s->mode_enable &&
                 (s->interrupt_pending & s->interrupt_mask));
}

static void eud_clock_changed(void *opaque, ClockEvent event)
{
    eud_update_irq(opaque);
}

static MemTxResult eud_reject(hwaddr offset, unsigned size, bool write,
                              const char *reason)
{
    qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_EUD
                  ": rejected %s offset=0x%" HWADDR_PRIx " size=%u (%s)\n",
                  write ? "write" : "read", offset, size, reason);
    return MEMTX_ERROR;
}

static MemTxResult eud_read(void *opaque, hwaddr offset, uint64_t *value,
                            unsigned size, MemTxAttrs attrs)
{
    QcomEudState *s = opaque;

    *value = 0;
    if (size != 4 || (offset & 3)) {
        return eud_reject(offset, size, false, "unaligned-or-width");
    }
    if (!clock_get_hz(s->ahb_clk)) {
        return eud_reject(offset, size, false, "ahb-clock-stopped");
    }
    switch (offset) {
    case EUD_INT_MASK:
        *value = s->interrupt_mask;
        break;
    case EUD_INT_STATUS:
        *value = s->interrupt_pending;
        break;
    case EUD_CTL_OUT:
        *value = (s->host_signal[QCOM_EUD_HOST_VBUS_ATTACH] << 4) |
                 (s->host_signal[QCOM_EUD_HOST_CHARGER_ENABLE] << 6);
        break;
    case EUD_VBUS_CLEAR:
        *value = s->vbus_clear;
        break;
    case EUD_CHARGER_CLEAR:
        *value = s->charger_clear;
        break;
    case EUD_CSR_ENABLE:
        *value = s->csr_enable;
        break;
    case EUD_SW_ATTACH:
        *value = s->sw_attach;
        break;
    default:
        /* No fabricated COM data, transport completion or version registers. */
        return eud_reject(offset, size, false, "register-not-implemented");
    }
    return MEMTX_OK;
}

/*
 * These are the exact commands used by the downstream uart_ops callbacks.
 * Retain the subscription state, but never manufacture a COM RX/TX event.
 * In particular 0xffffffff is the driver's (~TX | ~RX) disable-both command.
 */
static bool eud_uart_command(QcomEudState *s, uint32_t value)
{
    switch (value) {
    case EUD_INT_RX:
    case EUD_INT_TX:
        s->uart_interrupt_enable |= value;
        return true;
    case (uint32_t)~EUD_INT_RX:
        s->uart_interrupt_enable &= ~EUD_INT_RX;
        return true;
    case (uint32_t)~EUD_INT_TX:
        s->uart_interrupt_enable &= ~EUD_INT_TX;
        return true;
    case UINT32_MAX:
        s->uart_interrupt_enable = 0;
        return true;
    default:
        return false;
    }
}

static MemTxResult eud_write(void *opaque, hwaddr offset, uint64_t value,
                             unsigned size, MemTxAttrs attrs)
{
    QcomEudState *s = opaque;

    if (size != 4 || (offset & 3) || value > UINT32_MAX) {
        return eud_reject(offset, size, true, "unaligned-or-width");
    }
    if (!clock_get_hz(s->ahb_clk)) {
        return eud_reject(offset, size, true, "ahb-clock-stopped");
    }
    switch (offset) {
    case EUD_INT_MASK:
        if (value & ~EUD_INT_ALL) {
            return eud_reject(offset, size, true, "reserved-mask-bits");
        }
        s->interrupt_mask = value;
        break;
    case EUD_INT_STATUS:
        if (!eud_uart_command(s, value)) {
            return eud_reject(offset, size, true, "unsupported-uart-command");
        }
        break;
    case EUD_VBUS_CLEAR:
    case EUD_CHARGER_CLEAR:
    case EUD_CSR_ENABLE:
    case EUD_SW_ATTACH:
        if (value & ~UINT32_C(1)) {
            return eud_reject(offset, size, true, "reserved-control-bits");
        }
        if (offset == EUD_CSR_ENABLE) {
            s->csr_enable = value;
        } else if (offset == EUD_VBUS_CLEAR) {
            s->vbus_clear = value;
            if (value) {
                s->interrupt_pending &= ~EUD_INT_VBUS;
            }
        } else if (offset == EUD_CHARGER_CLEAR) {
            s->charger_clear = value;
            if (value) {
                s->interrupt_pending &= ~EUD_INT_CHARGER;
            }
        } else {
            /* The driver's safe-mode pet is a new software attach edge. */
            if (!s->sw_attach && value) {
                s->interrupt_pending &= ~EUD_INT_SAFE_MODE;
            }
            s->sw_attach = value;
        }
        break;
    default:
        return eud_reject(offset, size, true, "read-only-or-unimplemented");
    }
    eud_update_irq(s);
    return MEMTX_OK;
}

static const MemoryRegionOps eud_ops = {
    .read_with_attrs = eud_read,
    .write_with_attrs = eud_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    /* Deliver invalid sizes intact, so an 8-byte access cannot become two. */
    .valid = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
    .impl = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
};

/*
 * The primary HS PHY reads this exact word through its eud_enable_reg
 * resource. This is a shared read-only view, not a second mode owner and
 * not a non-secure write alias for the SCM-managed control.
 */
static MemTxResult eud_mode_read(void *opaque, hwaddr offset, uint64_t *value,
                                 unsigned size, MemTxAttrs attrs)
{
    QcomEudState *s = opaque;

    *value = 0;
    if (offset || size != 4) {
        return eud_reject(offset, size, false, "mode-view-width-or-offset");
    }
    *value = s->mode_enable;
    return MEMTX_OK;
}

static MemTxResult eud_mode_write(void *opaque, hwaddr offset, uint64_t value,
                                  unsigned size, MemTxAttrs attrs)
{
    return eud_reject(offset, size, true, "mode-view-is-read-only");
}

static const MemoryRegionOps eud_mode_ops = {
    .read_with_attrs = eud_mode_read,
    .write_with_attrs = eud_mode_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
    .impl = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
};

static void eud_host_signal(void *opaque, int n, int level)
{
    QcomEudState *s = opaque;

    s->host_signal[n] = !!level;
}

static void eud_host_event(void *opaque, int n, int level)
{
    QcomEudState *s = opaque;

    if (level && !s->host_event[n] &&
        !(n == QCOM_EUD_EVENT_VBUS && s->vbus_clear) &&
        !(n == QCOM_EUD_EVENT_CHARGER && s->charger_clear)) {
        s->interrupt_pending |= BIT(n + 2);
    }
    s->host_event[n] = !!level;
    eud_update_irq(s);
}

static bool eud_info_fn(uint64_t fn)
{
    return fn == UINT32_C(0xc2000601) || fn == UINT32_C(0x82000601) ||
           fn == UINT32_C(0x42000601) || fn == UINT32_C(0x02000601);
}

static bool eud_read_fn(uint64_t fn)
{
    return fn == EUD_SCM_IO_READ32 || fn == EUD_SCM_IO_READ64;
}

static bool eud_write_fn(uint64_t fn)
{
    return fn == EUD_SCM_IO_WRITE32 || fn == EUD_SCM_IO_WRITE64;
}

static void eud_scm_result(uint64_t args[8], int64_t status, uint32_t result)
{
    args[0] = status;
    args[1] = result;
    args[2] = 0;
    args[3] = 0;
}

static bool eud_scm_call(Object *obj, uint64_t args[8], bool aarch64)
{
    QcomEudState *s = QCOM_EUD(obj);
    uint64_t fn = args[0];
    uint64_t address = args[2];
    bool write;

    if (fn > UINT32_MAX || ((fn & BIT(30)) && !aarch64)) {
        return false;
    }
    if (eud_info_fn(fn)) {
        /* Let the board route all other availability queries to other owners. */
        if (!eud_info_fn(address) && !eud_read_fn(address) &&
            !eud_write_fn(address)) {
            return false;
        }
        if (args[1] != 1) {
            eud_scm_result(args, -2, 0);
        } else {
            eud_scm_result(args, 0, 1);
        }
        return true;
    }
    if (!eud_read_fn(fn) && !eud_write_fn(fn)) {
        return false;
    }
    if (address < QCOM_EUD_MODE_BASE ||
        address - QCOM_EUD_MODE_BASE >= QCOM_EUD_MODE_SIZE) {
        return false;
    }

    write = eud_write_fn(fn);
    if (address != QCOM_EUD_MODE_BASE || args[1] != (write ? 2 : 1) ||
        (write && (args[3] > UINT32_MAX || (args[3] & ~UINT64_C(1))))) {
        eud_scm_result(args, -2, 0);
        return true;
    }
    if (write) {
        s->mode_enable = args[3];
        eud_update_irq(s);
        eud_scm_result(args, 0, 0);
    } else {
        eud_scm_result(args, 0, s->mode_enable);
    }
    return true;
}

static void eud_reset_enter(Object *obj, ResetType type)
{
    QcomEudState *s = QCOM_EUD(obj);

    s->csr_enable = 0;
    s->mode_enable = 0;
    s->interrupt_mask = 0;
    s->interrupt_pending = 0;
    s->vbus_clear = 0;
    s->charger_clear = 0;
    s->sw_attach = 0;
    s->uart_interrupt_enable = 0;
    /* External input levels belong to their source; reset does not drive them. */
    eud_update_irq(s);
}

static int eud_post_load(void *opaque, int version_id)
{
    QcomEudState *s = opaque;

    if (s->csr_enable > 1 || s->mode_enable > 1 || s->vbus_clear > 1 ||
        s->charger_clear > 1 || s->sw_attach > 1 ||
        (s->interrupt_mask & ~EUD_INT_ALL) ||
        (s->interrupt_pending & ~EUD_INT_CONTROL) ||
        (s->uart_interrupt_enable & ~(EUD_INT_RX | EUD_INT_TX)) ||
        (s->vbus_clear && (s->interrupt_pending & EUD_INT_VBUS)) ||
        (s->charger_clear && (s->interrupt_pending & EUD_INT_CHARGER))) {
        error_report(TYPE_QCOM_EUD ": invalid migrated control state");
        return -EINVAL;
    }
    for (unsigned i = 0; i < QCOM_EUD_HOST_SIGNAL_COUNT; i++) {
        if (s->host_signal[i] > 1) {
            return -EINVAL;
        }
    }
    for (unsigned i = 0; i < QCOM_EUD_HOST_EVENT_COUNT; i++) {
        if (s->host_event[i] > 1) {
            return -EINVAL;
        }
    }
    eud_update_irq(s);
    return 0;
}

static const VMStateDescription vmstate_eud = {
    .name = TYPE_QCOM_EUD,
    .version_id = 2,
    .minimum_version_id = 2,
    .post_load = eud_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_CLOCK(ahb_clk, QcomEudState),
        VMSTATE_UINT32(csr_enable, QcomEudState),
        VMSTATE_UINT32(mode_enable, QcomEudState),
        VMSTATE_UINT32(interrupt_mask, QcomEudState),
        VMSTATE_UINT32(interrupt_pending, QcomEudState),
        VMSTATE_UINT32(vbus_clear, QcomEudState),
        VMSTATE_UINT32(charger_clear, QcomEudState),
        VMSTATE_UINT32(sw_attach, QcomEudState),
        VMSTATE_UINT32(uart_interrupt_enable, QcomEudState),
        VMSTATE_UINT8_ARRAY(host_signal, QcomEudState,
                           QCOM_EUD_HOST_SIGNAL_COUNT),
        VMSTATE_UINT8_ARRAY(host_event, QcomEudState,
                           QCOM_EUD_HOST_EVENT_COUNT),
        VMSTATE_END_OF_LIST()
    },
};

static void eud_init(Object *obj)
{
    QcomEudState *s = QCOM_EUD(obj);

    s->ahb_clk = qdev_init_clock_in(DEVICE(s), "ahb-clk",
                                   eud_clock_changed, s, ClockUpdate);
    memory_region_init_io(&s->registers, obj, &eud_ops, s,
                          TYPE_QCOM_EUD ".control", QCOM_EUD_SIZE);
    sysbus_init_mmio(SYS_BUS_DEVICE(s), &s->registers);
    memory_region_init_io(&s->mode_status, obj, &eud_mode_ops, s,
                          TYPE_QCOM_EUD ".mode-status", QCOM_EUD_MODE_VIEW_SIZE);
    sysbus_init_mmio(SYS_BUS_DEVICE(s), &s->mode_status);
    sysbus_init_irq(SYS_BUS_DEVICE(s), &s->irq);
    qdev_init_gpio_in_named(DEVICE(s), eud_host_signal, "host-signal",
                            QCOM_EUD_HOST_SIGNAL_COUNT);
    qdev_init_gpio_in_named(DEVICE(s), eud_host_event, "host-event",
                            QCOM_EUD_HOST_EVENT_COUNT);
}

static void eud_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);
    ResettableClass *rc = RESETTABLE_CLASS(klass);
    SmcccProviderClass *sc = SMCCC_PROVIDER_CLASS(klass);

    dc->desc = "Qualcomm EUD digital control and bounded secure IO reference";
    dc->vmsd = &vmstate_eud;
    rc->phases.enter = eud_reset_enter;
    sc->call = eud_scm_call;
}

static const TypeInfo eud_info = {
    .name = TYPE_QCOM_EUD,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(QcomEudState),
    .instance_init = eud_init,
    .class_init = eud_class_init,
    .interfaces = (const InterfaceInfo[]) {
        { TYPE_SMCCC_PROVIDER },
        { }
    },
};

static void eud_register_types(void)
{
    type_register_static(&eud_info);
}
type_init(eud_register_types)
