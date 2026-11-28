/*
 * CoreSight Trace Funnel APB control reference (Arm DDI 0314H, chapter 7).
 *
 * This fixed eight-input reference implements the digital control, priority,
 * software-lock and claim registers. No ATB input/output, arbitration, trace
 * delivery or integration datapath is connected. Register state does not
 * establish physical port geometry or successful trace collection.
 *
 * The TB371FC's original DT supplies twenty independent 4-KiB resources and
 * part 0x908 overrides. The r1p0 IDs and DEVID below are the documented Arm
 * reference configuration, not measurements of those physical components.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#include "qemu/osdep.h"
#include "hw/misc/arm-coresight-funnel.h"
#include "migration/vmstate.h"
#include "qemu/log.h"
#include "qemu/module.h"

#define FUNNEL_PROFILE 0x46554e01U
#define FUNNEL_UNLOCK  0xc5acce55U

#define FUNNEL_CTRL     0x000
#define FUNNEL_PRIORITY 0x004
#define FUNNEL_ITCTRL   0xf00
#define FUNNEL_CLAIMSET 0xfa0
#define FUNNEL_CLAIMCLR 0xfa4
#define FUNNEL_LAR      0xfb0
#define FUNNEL_LSR      0xfb4
#define FUNNEL_AUTH     0xfb8
#define FUNNEL_DEVID    0xfc8
#define FUNNEL_DEVTYPE  0xfcc
#define FUNNEL_CTRL_MASK 0xfffU
#define FUNNEL_PRIORITY_MASK 0xffffffU
#define FUNNEL_HOLD_MASK 0xf00U

struct ArmCoresightFunnelState {
    SysBusDevice parent_obj;
    MemoryRegion iomem;

    uint32_t profile;
    uint32_t control;
    uint32_t priority;
    uint32_t claim;
    bool locked;
};

static MemTxResult funnel_reject(hwaddr offset, unsigned size, bool write)
{
    qemu_log_mask(LOG_GUEST_ERROR,
                  "arm-coresight-funnel: rejected %s offset=0x%"
                  HWADDR_PRIx " size=%u\n", write ? "write" : "read",
                  offset, size);
    return MEMTX_ACCESS_ERROR;
}

/* Recognize the integration controls for software-lock write suppression. */
static bool funnel_register(hwaddr offset)
{
    return !(offset & 3) &&
           (offset == FUNNEL_CTRL || offset == FUNNEL_PRIORITY ||
            (offset >= 0xeec && offset <= 0xef8) ||
            (offset >= FUNNEL_ITCTRL && offset <= 0xffc));
}

static MemTxResult funnel_read(void *opaque, hwaddr offset, uint64_t *value,
                              unsigned size, MemTxAttrs attrs)
{
    ArmCoresightFunnelState *s = opaque;

    *value = 0;
    if (size != 4 || !funnel_register(offset)) {
        return funnel_reject(offset, size, false);
    }
    switch (offset) {
    case FUNNEL_CTRL: *value = s->control; break;
    case FUNNEL_PRIORITY: *value = s->priority; break;
    case FUNNEL_CLAIMSET: *value = 0xf; break;
    case FUNNEL_CLAIMCLR: *value = s->claim; break;
    case FUNNEL_LSR: *value = 1 | (s->locked ? 2 : 0); break;
    case FUNNEL_AUTH:
        break; /* CSTF has no local authentication interface (DDI 0314H). */
    case FUNNEL_DEVID: *value = 0x28; break; /* Eight inputs, static priority. */
    case FUNNEL_DEVTYPE: *value = 0x12; break;
    case 0xfd0: *value = 4; break;
    case 0xfe0: *value = 0x08; break;
    case 0xfe4: *value = 0xb9; break;
    case 0xfe8: *value = 0x1b; break; /* DDI 0314H reference revision r1p0. */
    case 0xff0: *value = 0x0d; break;
    case 0xff4: *value = 0x90; break;
    case 0xff8: *value = 0x05; break;
    case 0xffc: *value = 0xb1; break;
    default:
        if (offset < FUNNEL_ITCTRL) {
            return funnel_reject(offset, size, false);
        }
        /*
         * IHI 0029D B2.2/B2.5: absent/reserved management words and WO reads
         * are RAZ. ITCTRL is absent because no integration mode is provided.
         */
        break;
    }
    return MEMTX_OK;
}

static MemTxResult funnel_write(void *opaque, hwaddr offset, uint64_t value,
                               unsigned size, MemTxAttrs attrs)
{
    ArmCoresightFunnelState *s = opaque;
    uint32_t data = value;

    if (size != 4 || !funnel_register(offset)) {
        return funnel_reject(offset, size, true);
    }
    if (offset == FUNNEL_LAR) {
        s->locked = data != FUNNEL_UNLOCK;
        return MEMTX_OK;
    }
    if (s->locked) {
        return MEMTX_OK;
    }
    switch (offset) {
    case FUNNEL_CTRL:
        /* Hold time 0xf is reserved in DDI 0314H Table 7-2. */
        if ((data & FUNNEL_HOLD_MASK) == FUNNEL_HOLD_MASK) {
            return funnel_reject(offset, size, true);
        }
        s->control = data & FUNNEL_CTRL_MASK;
        break;
    case FUNNEL_PRIORITY:
        s->priority = data & FUNNEL_PRIORITY_MASK;
        break;
    case FUNNEL_CLAIMSET:
        s->claim |= data & 0xf;
        break;
    case FUNNEL_CLAIMCLR:
        s->claim &= ~(data & 0xf);
        break;
    default:
        if (offset < FUNNEL_ITCTRL) {
            return funnel_reject(offset, size, true);
        }
        /* Unimplemented management words and RO writes have no effect. */
        break;
    }
    return MEMTX_OK;
}

static const MemoryRegionOps funnel_ops = {
    .read_with_attrs = funnel_read,
    .write_with_attrs = funnel_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    /* Malformed transactions are rejected whole, without split side effects. */
    .valid = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
    .impl = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
};

static void funnel_reset(DeviceState *dev)
{
    ArmCoresightFunnelState *s = ARM_CORESIGHT_FUNNEL(dev);

    s->control = 0x300;
    s->priority = 0xfac688;
    s->claim = 0;
    s->locked = true;
}

static int funnel_post_load(void *opaque, int version)
{
    ArmCoresightFunnelState *s = opaque;

    if ((s->control & ~FUNNEL_CTRL_MASK) ||
        (s->control & FUNNEL_HOLD_MASK) == FUNNEL_HOLD_MASK ||
        (s->priority & ~FUNNEL_PRIORITY_MASK) || s->claim > 0xf) {
        return -EINVAL;
    }
    return 0;
}

static const VMStateDescription vmstate_funnel = {
    .name = TYPE_ARM_CORESIGHT_FUNNEL,
    .version_id = 1,
    .minimum_version_id = 1,
    .post_load = funnel_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(profile, ArmCoresightFunnelState),
        VMSTATE_UINT32(control, ArmCoresightFunnelState),
        VMSTATE_UINT32(priority, ArmCoresightFunnelState),
        VMSTATE_UINT32(claim, ArmCoresightFunnelState),
        VMSTATE_BOOL(locked, ArmCoresightFunnelState),
        VMSTATE_END_OF_LIST()
    },
};

static void funnel_init(Object *obj)
{
    ArmCoresightFunnelState *s = ARM_CORESIGHT_FUNNEL(obj);

    s->profile = FUNNEL_PROFILE;
    memory_region_init_io(&s->iomem, obj, &funnel_ops, s,
                          TYPE_ARM_CORESIGHT_FUNNEL, 0x1000);
    sysbus_init_mmio(SYS_BUS_DEVICE(s), &s->iomem);
}

static void funnel_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);

    dc->desc = "CoreSight eight-input funnel APB control reference";
    dc->user_creatable = false;
    dc->vmsd = &vmstate_funnel;
    device_class_set_legacy_reset(dc, funnel_reset);
}

static const TypeInfo funnel_info = {
    .name = TYPE_ARM_CORESIGHT_FUNNEL,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(ArmCoresightFunnelState),
    .instance_init = funnel_init,
    .class_init = funnel_class_init,
};

static void funnel_register_types(void)
{
    type_register_static(&funnel_info);
}
type_init(funnel_register_types)
