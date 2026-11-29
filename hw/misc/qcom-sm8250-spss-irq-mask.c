/* SPDX-License-Identifier: GPL-2.0-only */
/*
 * SM8250 SPSS SP2SOC interrupt-mask write-control reference.
 *
 * The fixed vendor subsys-pil-tz.c mask_scsr_irqs() and original TB371FC DT
 * identify one 32-bit store at 0x01881028. The original kernel performs that
 * store before registering the subsystem or starting secure firmware.
 *
 * This device retains the complete guest-programmed control word. There is
 * no architectural reset value or MMIO readback evidence in this contract.
 * Cold/reset mask_value == 0 is an internal placeholder with written == 0;
 * a guest write of zero is a distinct, known programmed value. The source
 * supplies no silicon reserved-bit mask, so all 32 written bits are retained.
 *
 * Default-off behavior remains the exact original one-word contract.
 * The independent mailbox-reference option adds only fixed Lenovo spcom/PIL
 * RMB leaves. Guest SET writes latch bits; MASK and CLEAR derive a real IRQ.
 * No remote producer, firmware execution, PAS, RPMSG, clock, or timer is modeled.
 * The adjacent QSEE banks retain their own owner.
 */
#include "qemu/osdep.h"
#include "hw/misc/qcom-sm8250-spss-irq-mask.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/irq.h"
#include "hw/core/resettable.h"
#include "migration/vmstate.h"
#include "qapi/visitor.h"
#include "qapi/error.h"
#include "qemu/error-report.h"
#include "qemu/log.h"
#include "qemu/module.h"

#include "qcom-sm8250-spss-irq-mask-data.inc"

#define SPSS_IRQ_MASK_REFERENCE_ID UINT32_C(0x53504d31)
#define SPSS_IRQ_MASK_VMSTATE_BYTES 25
#define SPSS_RMB_REFERENCE_ID UINT32_C(0x524d4231)
#define SPSS_RMB_VMSTATE_BYTES 12

static const hwaddr spss_rmb_bases[QCOM_SPSS_RMB_WORDS] = {
    [QCOM_SPSS_RMB_MASK] = 0x01881028,
    [QCOM_SPSS_RMB_STATUS] = 0x0188101c,
    [QCOM_SPSS_RMB_SET] = 0x01881020,
    [QCOM_SPSS_RMB_CLEAR] = 0x01881024,
    [QCOM_SPSS_RMB_SOC2SP_SET] = 0x01881030,
    [QCOM_SPSS_RMB_ERROR] = 0x0188103c,
    [QCOM_SPSS_RMB_SPARE0] = 0x0188200c,
    [QCOM_SPSS_RMB_SPARE1] = 0x01882010,
    [QCOM_SPSS_RMB_SPARE2] = 0x01882014,
};

hwaddr qcom_sm8250_spss_rmb_base(unsigned index)
{
    g_assert(index < ARRAY_SIZE(spss_rmb_bases));
    return spss_rmb_bases[index];
}

typedef struct SpssRmbWord {
    MemoryRegion iomem;
    QcomSm8250SpssIrqMaskState *owner;
    unsigned index;
} SpssRmbWord;

struct QcomSm8250SpssIrqMaskState {
    SysBusDevice parent_obj;
    MemoryRegion iomem;
    bool enabled_reference;

    /* VMState v1, exactly 25 bytes; written remains an explicitly checked u8. */
    uint32_t reference_profile;
    uint32_t reference_identity;
    uint64_t physical_base;
    uint32_t window_bytes;
    uint32_t mask_value;
    uint8_t written;

    /* Default-off v1 main fields above remain exactly 25 bytes. */
    bool mailbox_reference;
    bool mailbox_received;
    uint32_t mailbox_profile;
    uint32_t sp2soc_pending;
    uint32_t soc2sp_pending;
    qemu_irq mailbox_irq;
    SpssRmbWord words[QCOM_SPSS_RMB_WORDS - 1];
};

enum {
    SPSS_PROP_PROFILE,
    SPSS_PROP_IDENTITY,
    SPSS_PROP_BASE,
    SPSS_PROP_WINDOW_BYTES,
    SPSS_PROP_MASK_VALUE,
    SPSS_PROP_VMSTATE_BYTES,
    SPSS_PROP_REGISTER_COUNT,
    SPSS_PROP_IRQ_COUNT,
    SPSS_PROP_CLOCK_INPUT_COUNT,
    SPSS_PROP_CLOCK_OUTPUT_COUNT,
    SPSS_PROP_TIMER_COUNT,
    SPSS_PROP_MAILBOX_PROFILE,
    SPSS_PROP_SP2SOC_PENDING,
    SPSS_PROP_SOC2SP_PENDING,
};

static MemTxResult spss_reject(hwaddr addr, unsigned size, bool write,
                              const char *reason)
{
    qemu_log_mask(LOG_UNIMP, TYPE_QCOM_SM8250_SPSS_IRQ_MASK
                  ": rejected %s offset=0x%" HWADDR_PRIx
                  " size %u (%s)\n", write ? "write" : "read", addr, size,
                  reason);
    return MEMTX_ERROR;
}

static MemTxResult spss_read(void *opaque, hwaddr addr, uint64_t *value,
                            unsigned size, MemTxAttrs attrs)
{
    *value = 0;
    return spss_reject(addr, size, false, "readback-unimplemented");
}

static void spss_rmb_update(QcomSm8250SpssIrqMaskState *s)
{
    if (s->mailbox_reference) {
        /*
         * An unprogrammed mask is unknown, not an assumed silicon reset
         * value. Remain quiet until software establishes it.
         */
        qemu_set_irq(s->mailbox_irq, s->written &&
                     (s->sp2soc_pending & ~s->mask_value) != 0);
    }
}

static MemTxResult spss_write(void *opaque, hwaddr addr, uint64_t value,
                             unsigned size, MemTxAttrs attrs)
{
    QcomSm8250SpssIrqMaskState *s = opaque;

    if (!s->enabled_reference || addr != 0 || size != 4 ||
        value > UINT32_MAX) {
        return spss_reject(addr, size, true, "disabled-or-invalid-access");
    }

    s->mask_value = value;
    s->written = 1;
    spss_rmb_update(s);
    return MEMTX_OK;
}

static const MemoryRegionOps spss_ops = {
    .read_with_attrs = spss_read,
    .write_with_attrs = spss_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    /* Reject invalid transactions delivered to this callback explicitly. */
    .valid = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
    .impl = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
};

static MemTxResult spss_rmb_reject(SpssRmbWord *word, hwaddr offset,
                                 unsigned size, bool write)
{
    qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_SM8250_SPSS_IRQ_MASK
                  ": RMB rejected %s at 0x%" HWADDR_PRIx
                  " offset=0x%" HWADDR_PRIx " size=%u\n",
                  write ? "write" : "read",
                  spss_rmb_bases[word->index], offset, size);
    return MEMTX_ERROR;
}

static MemTxResult spss_rmb_read(void *opaque, hwaddr offset, uint64_t *value,
                               unsigned size, MemTxAttrs attrs)
{
    SpssRmbWord *word = opaque;
    QcomSm8250SpssIrqMaskState *s = word->owner;

    *value = 0;
    if (!s->mailbox_reference || offset || size != 4) {
        return spss_rmb_reject(word, offset, size, false);
    }
    switch (word->index) {
    case QCOM_SPSS_RMB_STATUS:
        *value = s->sp2soc_pending;
        return MEMTX_OK;
    case QCOM_SPSS_RMB_ERROR:
    case QCOM_SPSS_RMB_SPARE0:
    case QCOM_SPSS_RMB_SPARE1:
    case QCOM_SPSS_RMB_SPARE2:
        /*
         * No external producer has reported an error in this reference.
         * Zero does not prove that PBL or any secure firmware ran.
         */
        return MEMTX_OK;
    default:
        /* SET, CLEAR and MASK have no consumer-backed readback contract. */
        return spss_rmb_reject(word, offset, size, false);
    }
}

static MemTxResult spss_rmb_write(void *opaque, hwaddr offset, uint64_t value,
                                unsigned size, MemTxAttrs attrs)
{
    SpssRmbWord *word = opaque;
    QcomSm8250SpssIrqMaskState *s = word->owner;
    uint32_t allowed;

    if (!s->mailbox_reference || offset || size != 4 ||
        value > UINT32_MAX) {
        return spss_rmb_reject(word, offset, size, true);
    }
    switch (word->index) {
    case QCOM_SPSS_RMB_SET:
    case QCOM_SPSS_RMB_CLEAR:
        allowed = QCOM_SPSS_RMB_SP2SOC_BITS;
        break;
    case QCOM_SPSS_RMB_SOC2SP_SET:
        allowed = QCOM_SPSS_RMB_SOC2SP_BITS;
        break;
    default:
        return spss_rmb_reject(word, offset, size, true);
    }
    if (value & ~allowed) {
        return spss_rmb_reject(word, offset, size, true);
    }

    switch (word->index) {
    case QCOM_SPSS_RMB_SET:
        /* This is the actual guest store on the SP's behalf, not a timer. */
        s->sp2soc_pending |= value;
        break;
    case QCOM_SPSS_RMB_CLEAR:
        s->sp2soc_pending &= ~value;
        break;
    case QCOM_SPSS_RMB_SOC2SP_SET:
        /* There is no SPU consumer or invented remote acknowledgement. */
        s->soc2sp_pending |= value;
        break;
    default:
        g_assert_not_reached();
    }
    spss_rmb_update(s);
    return MEMTX_OK;
}

static const MemoryRegionOps spss_rmb_ops = {
    .read_with_attrs = spss_rmb_read,
    .write_with_attrs = spss_rmb_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
    .impl = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
};

static void spss_reset_enter(Object *obj, ResetType type)
{
    QcomSm8250SpssIrqMaskState *s = QCOM_SM8250_SPSS_IRQ_MASK(obj);

    s->mask_value = 0;
    s->written = 0;
    s->sp2soc_pending = 0;
    s->soc2sp_pending = 0;
}

static void spss_reset_exit(Object *obj, ResetType type)
{
    spss_rmb_update(QCOM_SM8250_SPSS_IRQ_MASK(obj));
}

static int spss_pre_load(void *opaque)
{
    QcomSm8250SpssIrqMaskState *s = opaque;

    s->mailbox_received = false;
    s->sp2soc_pending = 0;
    s->soc2sp_pending = 0;
    return 0;
}

static int spss_post_load(void *opaque, int version_id)
{
    QcomSm8250SpssIrqMaskState *s = opaque;

    if (s->reference_profile != (uint32_t)s->enabled_reference) {
        error_report(TYPE_QCOM_SM8250_SPSS_IRQ_MASK
                     ": migrated profile mismatch");
        return -EINVAL;
    }
    if (s->reference_identity != SPSS_IRQ_MASK_REFERENCE_ID) {
        error_report(TYPE_QCOM_SM8250_SPSS_IRQ_MASK
                     ": migrated identity mismatch");
        return -EINVAL;
    }
    if (s->physical_base != SPSS_IRQ_MASK_BASE ||
        s->window_bytes != SPSS_IRQ_MASK_WINDOW_BYTES) {
        error_report(TYPE_QCOM_SM8250_SPSS_IRQ_MASK
                     ": migrated geometry mismatch");
        return -EINVAL;
    }
    if (s->written > 1) {
        error_report(TYPE_QCOM_SM8250_SPSS_IRQ_MASK
                     ": invalid migrated programmed flag");
        return -EINVAL;
    }
    if (!s->enabled_reference && (s->written || s->mask_value)) {
        error_report(TYPE_QCOM_SM8250_SPSS_IRQ_MASK
                     ": invalid migrated disabled state");
        return -EINVAL;
    }
    if (!s->written && s->mask_value) {
        error_report(TYPE_QCOM_SM8250_SPSS_IRQ_MASK
                     ": invalid migrated unknown mask");
        return -EINVAL;
    }
    if (s->mailbox_reference != s->mailbox_received ||
        s->mailbox_profile != (s->mailbox_reference ?
                                SPSS_RMB_REFERENCE_ID : 0)) {
        error_report(TYPE_QCOM_SM8250_SPSS_IRQ_MASK
                     ": SPCOM mailbox profile mismatch");
        return -EINVAL;
    }
    if ((s->sp2soc_pending & ~QCOM_SPSS_RMB_SP2SOC_BITS) ||
        (s->soc2sp_pending & ~QCOM_SPSS_RMB_SOC2SP_BITS) ||
        (!s->mailbox_reference &&
         (s->sp2soc_pending || s->soc2sp_pending))) {
        error_report(TYPE_QCOM_SM8250_SPSS_IRQ_MASK
                     ": invalid SPCOM mailbox state");
        return -EINVAL;
    }
    spss_rmb_update(s);
    return 0;
}

static bool spss_rmb_needed(void *opaque)
{
    return QCOM_SM8250_SPSS_IRQ_MASK(opaque)->mailbox_reference;
}

static int spss_rmb_loaded(void *opaque, int version_id)
{
    QcomSm8250SpssIrqMaskState *s = opaque;

    if (!s->mailbox_reference || s->mailbox_received) {
        error_report(TYPE_QCOM_SM8250_SPSS_IRQ_MASK
                     ": SPCOM mailbox profile mismatch");
        return -EINVAL;
    }
    s->mailbox_received = true;
    return 0;
}

static const VMStateDescription vmstate_spss_rmb = {
    .name = TYPE_QCOM_SM8250_SPSS_IRQ_MASK "/mailbox",
    .version_id = 1,
    .minimum_version_id = 1,
    .needed = spss_rmb_needed,
    .post_load = spss_rmb_loaded,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(mailbox_profile, QcomSm8250SpssIrqMaskState),
        VMSTATE_UINT32(sp2soc_pending, QcomSm8250SpssIrqMaskState),
        VMSTATE_UINT32(soc2sp_pending, QcomSm8250SpssIrqMaskState),
        VMSTATE_END_OF_LIST()
    },
};

static const VMStateDescription vmstate_spss_irq_mask = {
    .name = TYPE_QCOM_SM8250_SPSS_IRQ_MASK,
    .version_id = 1,
    .minimum_version_id = 1,
    .pre_load = spss_pre_load,
    .post_load = spss_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32(reference_profile, QcomSm8250SpssIrqMaskState),
        VMSTATE_UINT32(reference_identity, QcomSm8250SpssIrqMaskState),
        VMSTATE_UINT64(physical_base, QcomSm8250SpssIrqMaskState),
        VMSTATE_UINT32(window_bytes, QcomSm8250SpssIrqMaskState),
        VMSTATE_UINT32(mask_value, QcomSm8250SpssIrqMaskState),
        VMSTATE_UINT8(written, QcomSm8250SpssIrqMaskState),
        VMSTATE_END_OF_LIST()
    },
    .subsections = (const VMStateDescription * const []) {
        &vmstate_spss_rmb,
        NULL
    },
};

static void spss_uint_get(Object *obj, Visitor *v, const char *name,
                          void *opaque, Error **errp)
{
    QcomSm8250SpssIrqMaskState *s = QCOM_SM8250_SPSS_IRQ_MASK(obj);
    uint64_t value;

    switch (GPOINTER_TO_UINT(opaque)) {
    case SPSS_PROP_PROFILE:
        value = s->reference_profile;
        break;
    case SPSS_PROP_IDENTITY:
        value = s->reference_identity;
        break;
    case SPSS_PROP_BASE:
        value = s->physical_base;
        break;
    case SPSS_PROP_WINDOW_BYTES:
        value = s->window_bytes;
        break;
    case SPSS_PROP_MASK_VALUE:
        value = s->mask_value;
        break;
    case SPSS_PROP_VMSTATE_BYTES:
        value = SPSS_IRQ_MASK_VMSTATE_BYTES +
                (s->mailbox_reference ? SPSS_RMB_VMSTATE_BYTES : 0);
        break;
    case SPSS_PROP_REGISTER_COUNT:
        value = s->mailbox_reference ? QCOM_SPSS_RMB_WORDS : 1;
        break;
    case SPSS_PROP_IRQ_COUNT:
        value = s->mailbox_reference ? 1 : 0;
        break;
    case SPSS_PROP_MAILBOX_PROFILE:
        value = s->mailbox_profile;
        break;
    case SPSS_PROP_SP2SOC_PENDING:
        value = s->sp2soc_pending;
        break;
    case SPSS_PROP_SOC2SP_PENDING:
        value = s->soc2sp_pending;
        break;
    case SPSS_PROP_CLOCK_INPUT_COUNT:
    case SPSS_PROP_CLOCK_OUTPUT_COUNT:
    case SPSS_PROP_TIMER_COUNT:
        value = 0;
        break;
    default:
        g_assert_not_reached();
    }
    visit_type_uint64(v, name, &value, errp);
}

static void spss_bool_get(Object *obj, Visitor *v, const char *name,
                          void *opaque, Error **errp)
{
    QcomSm8250SpssIrqMaskState *s = QCOM_SM8250_SPSS_IRQ_MASK(obj);
    unsigned property = GPOINTER_TO_UINT(opaque);
    bool value = property == 2 ? s->mailbox_reference :
                 property == 1 ? s->written != 0 : false;

    visit_type_bool(v, name, &value, errp);
}

static void spss_realize(DeviceState *dev, Error **errp)
{
    QcomSm8250SpssIrqMaskState *s = QCOM_SM8250_SPSS_IRQ_MASK(dev);

    if (s->mailbox_reference && !s->enabled_reference) {
        error_setg(errp, "SPCOM mailbox requires enabled-reference");
        return;
    }
    s->reference_profile = s->enabled_reference;
    s->mailbox_profile = s->mailbox_reference ? SPSS_RMB_REFERENCE_ID : 0;
    if (s->mailbox_reference) {
        for (unsigned i = 1; i < QCOM_SPSS_RMB_WORDS; i++) {
            SpssRmbWord *word = &s->words[i - 1];
            g_autofree char *name =
                g_strdup_printf(TYPE_QCOM_SM8250_SPSS_IRQ_MASK ".rmb%u", i);

            word->owner = s;
            word->index = i;
            memory_region_init_io(&word->iomem, OBJECT(s), &spss_rmb_ops,
                                  word, name, 4);
            sysbus_init_mmio(SYS_BUS_DEVICE(s), &word->iomem);
        }
        sysbus_init_irq(SYS_BUS_DEVICE(s), &s->mailbox_irq);
    }
}

static void spss_init(Object *obj)
{
    QcomSm8250SpssIrqMaskState *s = QCOM_SM8250_SPSS_IRQ_MASK(obj);
    static const char *const uint_properties[] = {
        "enabled-profile", "reference-identity", "physical-base",
        "window-bytes", "mask-value", "vmstate-bytes", "register-count",
        "irq-output-count", "clock-input-count", "clock-output-count",
        "timer-count", "mailbox-profile", "sp2soc-pending", "soc2sp-pending",
    };
    static const char *const unsupported[] = {
        "readback-supported", "ready-modeled", "firmware-modeled",
        "pas-modeled",
    };
    unsigned i;

    s->reference_identity = SPSS_IRQ_MASK_REFERENCE_ID;
    s->physical_base = SPSS_IRQ_MASK_BASE;
    s->window_bytes = SPSS_IRQ_MASK_WINDOW_BYTES;
    for (i = 0; i < ARRAY_SIZE(uint_properties); i++) {
        object_property_add(obj, uint_properties[i], "uint64", spss_uint_get,
                            NULL, NULL, GUINT_TO_POINTER(i));
    }
    object_property_add(obj, "programmed", "bool", spss_bool_get,
                        NULL, NULL, GUINT_TO_POINTER(1));
    object_property_add(obj, "mask-known", "bool", spss_bool_get,
                        NULL, NULL, GUINT_TO_POINTER(1));
    object_property_add(obj, "mailbox-enabled", "bool", spss_bool_get,
                        NULL, NULL, GUINT_TO_POINTER(2));
    for (i = 0; i < ARRAY_SIZE(unsupported); i++) {
        object_property_add(obj, unsupported[i], "bool", spss_bool_get,
                            NULL, NULL, GUINT_TO_POINTER(0));
    }
    memory_region_init_io(&s->iomem, obj, &spss_ops, s,
                          TYPE_QCOM_SM8250_SPSS_IRQ_MASK ".mask",
                          SPSS_IRQ_MASK_WINDOW_BYTES);
    sysbus_init_mmio(SYS_BUS_DEVICE(s), &s->iomem);
}

static const Property spss_properties[] = {
    DEFINE_PROP_BOOL("enabled-reference", QcomSm8250SpssIrqMaskState,
                     enabled_reference, false),
    DEFINE_PROP_BOOL("mailbox-reference", QcomSm8250SpssIrqMaskState,
                     mailbox_reference, false),
};

static void spss_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);
    ResettableClass *rc = RESETTABLE_CLASS(klass);

    dc->desc = "SM8250 SPSS interrupt-mask write-control reference";
    dc->realize = spss_realize;
    dc->vmsd = &vmstate_spss_irq_mask;
    device_class_set_props(dc, spss_properties);
    rc->phases.enter = spss_reset_enter;
    rc->phases.exit = spss_reset_exit;
}

static const TypeInfo spss_irq_mask_info = {
    .name = TYPE_QCOM_SM8250_SPSS_IRQ_MASK,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(QcomSm8250SpssIrqMaskState),
    .instance_init = spss_init,
    .class_init = spss_class_init,
};

static void spss_irq_mask_register_types(void)
{
    type_register_static(&spss_irq_mask_info);
}
type_init(spss_irq_mask_register_types)
