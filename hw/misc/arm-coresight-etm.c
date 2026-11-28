/*
 * Restricted ETMv4.2 memory-mapped programming interface.
 *
 * This is a virtual architectural profile, not a measured Kryo/Cortex-A77
 * macrocell. Non-secure non-invasive debug is permanently disabled; Secure
 * state is absent on this board. No trace packets, external outputs, ATB,
 * integration datapath, DMA or IRQ are produced.
 *
 * Authentication does not block register access or hold IDLE high. See
 * Arm IHI 0064H.b 3.5.11, Tables 7-4/7-6 and the register descriptions.
 * The debug and core domains stay powered in this virtual implementation.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#include "qemu/osdep.h"
#include "hw/misc/arm-coresight-etm.h"
#include "hw/core/qdev-properties.h"
#include "migration/vmstate.h"
#include "qemu/log.h"
#include "qemu/module.h"

#define ETM_PROFILE 0x45544d01U
#define ETM_UNLOCK 0xc5acce55U
#define ETM_AUTH_DISABLED 0x08U
#define ETM_CONFIG_MASK 0x000080c0U
#define ETM_VICTLR_MASK 0x007004ffU

enum {
    TRCPRGCTLR = 0x004,
    TRCSTATR = 0x00c,
    TRCCONFIGR = 0x010,
    TRCEVENTCTL0R = 0x020,
    TRCEVENTCTL1R = 0x024,
    TRCSYNCPR = 0x034,
    TRCTRACEIDR = 0x040,
    TRCVICTLR = 0x080,
    TRCIDR0 = 0x1e0,
    TRCOSLAR = 0x300,
    TRCOSLSR = 0x304,
    TRCPDCR = 0x310,
    TRCPDSR = 0x314,
    TRCCLAIMSET = 0xfa0,
    TRCCLAIMCLR = 0xfa4,
    TRCDEVAFF0 = 0xfa8,
    TRCDEVAFF1 = 0xfac,
    TRCLAR = 0xfb0,
    TRCLSR = 0xfb4,
    TRCAUTHSTATUS = 0xfb8,
    TRCDEVARCH = 0xfbc,
    TRCDEVTYPE = 0xfcc,
};

/*
 * v4.2 NUMEVENT=0 means one event, and NUMRSPAIR=0 means the fixed
 * FALSE/TRUE selector pair. Removing those resources requires v4.3.
 * All optional comparators, counters, sequencer and external inputs are absent.
 * IA=64, ContextID=32, VMID=32 with VMIDOPT; one PE, NS EL0/1/2;
 * fixed synchronization period 12; seven-bit trace ID.
 */
static const uint32_t etm_idr[] = {
    0x00000001, 0x4100f420, 0x20001088, 0x02700000,
    0x00000000, 0x00070000, 0x00000000, 0x00000000,
};

struct ArmCoresightETMState {
    SysBusDevice parent_obj;
    MemoryRegion iomem;

    uint32_t profile;
    uint64_t mpidr;
    uint32_t progctl;
    uint32_t config;
    uint32_t event0;
    uint32_t event1;
    uint32_t traceid;
    uint32_t victlr;
    uint32_t claim;
    uint32_t pdcr;
    bool os_locked;
    bool locked;
    bool sticky_pd;
};

static bool etm_enabled(ArmCoresightETMState *s)
{
    return s->progctl && !s->os_locked;
}

static MemTxResult etm_reject(hwaddr offset, unsigned size, bool write)
{
    qemu_log_mask(LOG_GUEST_ERROR,
                  "arm-coresight-etm: rejected %s offset=0x%"
                  HWADDR_PRIx " size=%u\n", write ? "write" : "read",
                  offset, size);
    return MEMTX_ACCESS_ERROR;
}

static MemTxResult etm_read(void *opaque, hwaddr offset, uint64_t *value,
                           unsigned size, MemTxAttrs attrs)
{
    ArmCoresightETMState *s = opaque;

    *value = 0;
    if (size != 4 || (offset & 3) || offset >= 0x1000) {
        return etm_reject(offset, size, false);
    }
    if (offset >= TRCIDR0 && offset < TRCIDR0 + sizeof(etm_idr)) {
        *value = etm_idr[(offset - TRCIDR0) / 4];
        return MEMTX_OK;
    }
    switch (offset) {
    case TRCPRGCTLR:
        *value = s->progctl;
        break;
    case TRCSTATR:
        /*
         * With no pending output, transitions finish synchronously.
         * Enabled: IDLE=0, PMSTABLE=0. Disabled/OS-locked: both are 1.
         * Authentication never substitutes a stuck-IDLE error for denial.
         */
        *value = etm_enabled(s) ? 0 : 3;
        break;
    case TRCCONFIGR:
        *value = 1 | s->config; /* Bit zero is RES1, not an enable bit. */
        break;
    case TRCEVENTCTL0R:
        *value = s->event0;
        break;
    case TRCEVENTCTL1R:
        *value = s->event1;
        break;
    case TRCSYNCPR:
        *value = 12;
        break;
    case TRCTRACEIDR:
        *value = s->traceid;
        break;
    case TRCVICTLR:
        /* No address/PE comparators: SSSTATUS is RES1 (7.3.79). */
        *value = 0x200 | s->victlr;
        break;
    case TRCOSLSR:
        *value = 8 | (s->os_locked ? 2 : 0);
        break;
    case TRCPDCR:
        *value = s->pdcr;
        break;
    case TRCPDSR:
        *value = 1 | (s->sticky_pd ? 2 : 0) | (s->os_locked ? 32 : 0);
        if (!s->locked) {
            s->sticky_pd = false;
        }
        break;
    case TRCCLAIMSET:
        *value = 0xf;
        break;
    case TRCCLAIMCLR:
        *value = s->claim;
        break;
    case TRCDEVAFF0:
        *value = (uint32_t)s->mpidr;
        break;
    case TRCDEVAFF1:
        *value = s->mpidr >> 32;
        break;
    case TRCLSR:
        *value = 1 | (s->locked ? 2 : 0);
        break;
    case TRCAUTHSTATUS:
        *value = ETM_AUTH_DISABLED;
        break;
    case TRCDEVARCH:
        *value = 0x47724a13; /* Arm ETMv4.2 architecture. */
        break;
    case TRCDEVTYPE:
        *value = 0x13;
        break;
    case 0xfd0:
        *value = 4;
        break;
    case 0xfe4:
        *value = 0xb0; /* Virtual part 0, Arm designer family. */
        break;
    case 0xfe8:
        *value = 0x0b;
        break;
    case 0xff0:
        *value = 0x0d;
        break;
    case 0xff4:
        *value = 0x90;
        break;
    case 0xff8:
        *value = 0x05;
        break;
    case 0xffc:
        *value = 0xb1;
        break;
    default:
        /*
         * Tables 7-4/7-6: powered reserved/unimplemented MMIO words are
         * RES0H, including optional resources and reads of WO registers.
         * IDR8..13 are zero: non-speculative instruction trace, no data/
         * conditional keys. IMSPEC, AUX and integration are absent.
         */
        break;
    }
    return MEMTX_OK;
}

static MemTxResult etm_write(void *opaque, hwaddr offset, uint64_t value,
                            unsigned size, MemTxAttrs attrs)
{
    ArmCoresightETMState *s = opaque;
    uint32_t data = value;

    if (size != 4 || (offset & 3) || offset >= 0x1000) {
        return etm_reject(offset, size, true);
    }
    if (offset == TRCLAR) {
        s->locked = data != ETM_UNLOCK;
        return MEMTX_OK;
    }
    /* Table 7-4: even OSLAR writes are ignored while Software Lock is set. */
    if (s->locked) {
        return MEMTX_OK;
    }
    switch (offset) {
    case TRCOSLAR:
        s->os_locked = data & 1;
        break;
    case TRCPDCR:
        /* PU=0 permits removal; this virtual system keeps power supplied. */
        s->pdcr = data & 8;
        break;
    case TRCCLAIMSET:
        s->claim |= data & 0xf;
        break;
    case TRCCLAIMCLR:
        s->claim &= ~(data & 0xf);
        break;
    case TRCPRGCTLR:
        s->progctl = data & 1;
        break;
    default:
        /* Configuration writes may be ignored while enabled/not idle. */
        if (etm_enabled(s)) {
            break;
        }
        switch (offset) {
        case TRCCONFIGR:
            s->config = data & ETM_CONFIG_MASK;
            break;
        case TRCEVENTCTL0R:
            s->event0 = data & 0xff;
            break;
        case TRCEVENTCTL1R:
            s->event1 = data & 1; /* One event, no ATB trigger or stall. */
            break;
        case TRCTRACEIDR:
            s->traceid = data & 0x7f;
            break;
        case TRCVICTLR:
            s->victlr = data & ETM_VICTLR_MASK;
            break;
        default:
            /* RO and reserved writes are ignored, without shadow state. */
            break;
        }
        break;
    }
    return MEMTX_OK;
}

static const MemoryRegionOps etm_ops = {
    .read_with_attrs = etm_read,
    .write_with_attrs = etm_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    /* Deliver malformed requests intact for rejection before any mutation. */
    .valid = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
    .impl = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
};

static void etm_reset(DeviceState *dev)
{
    ArmCoresightETMState *s = ARM_CORESIGHT_ETM(dev);

    s->progctl = 0;
    s->config = 0;
    s->event0 = 0;
    s->event1 = 0;
    s->traceid = 0;
    s->victlr = 0;
    s->claim = 0;
    s->pdcr = 0;
    s->os_locked = true;
    s->locked = true;
    s->sticky_pd = true;
}

static int etm_post_load(void *opaque, int version)
{
    ArmCoresightETMState *s = opaque;

    if (s->progctl > 1 || (s->config & ~ETM_CONFIG_MASK) ||
        s->event0 > 0xff || s->event1 > 1 || s->traceid > 0x7f ||
        (s->victlr & ~ETM_VICTLR_MASK) || s->claim > 0xf ||
        (s->pdcr & ~8U)) {
        return -EINVAL;
    }
    return 0;
}

static const VMStateDescription vmstate_etm = {
    .name = TYPE_ARM_CORESIGHT_ETM,
    .version_id = 1,
    .minimum_version_id = 1,
    .post_load = etm_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(profile, ArmCoresightETMState),
        VMSTATE_UINT64_EQUAL(mpidr, ArmCoresightETMState),
        VMSTATE_UINT32(progctl, ArmCoresightETMState),
        VMSTATE_UINT32(config, ArmCoresightETMState),
        VMSTATE_UINT32(event0, ArmCoresightETMState),
        VMSTATE_UINT32(event1, ArmCoresightETMState),
        VMSTATE_UINT32(traceid, ArmCoresightETMState),
        VMSTATE_UINT32(victlr, ArmCoresightETMState),
        VMSTATE_UINT32(claim, ArmCoresightETMState),
        VMSTATE_UINT32(pdcr, ArmCoresightETMState),
        VMSTATE_BOOL(os_locked, ArmCoresightETMState),
        VMSTATE_BOOL(locked, ArmCoresightETMState),
        VMSTATE_BOOL(sticky_pd, ArmCoresightETMState),
        VMSTATE_END_OF_LIST()
    },
};

static const Property etm_properties[] = {
    DEFINE_PROP_UINT64("mpidr", ArmCoresightETMState, mpidr, 0),
};

static void etm_init(Object *obj)
{
    ArmCoresightETMState *s = ARM_CORESIGHT_ETM(obj);

    s->profile = ETM_PROFILE;
    memory_region_init_io(&s->iomem, obj, &etm_ops, s,
                          TYPE_ARM_CORESIGHT_ETM, 0x1000);
    sysbus_init_mmio(SYS_BUS_DEVICE(s), &s->iomem);
}

static void etm_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);

    dc->desc = "ETMv4.2 interface with fixed disabled authentication";
    dc->user_creatable = false;
    dc->vmsd = &vmstate_etm;
    device_class_set_props(dc, etm_properties);
    device_class_set_legacy_reset(dc, etm_reset);
}

static const TypeInfo etm_info = {
    .name = TYPE_ARM_CORESIGHT_ETM,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(ArmCoresightETMState),
    .instance_init = etm_init,
    .class_init = etm_class_init,
};

static void etm_register_types(void)
{
    type_register_static(&etm_info);
}
type_init(etm_register_types)
