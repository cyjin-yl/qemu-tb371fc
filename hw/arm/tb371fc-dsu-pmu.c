/*
 * TB371FC opt-in, AArch64 synthetic DSU PMU profiles.
 *
 * The captured DT connects all eight CPUs to one DSU and GIC SPI 50.
 * The original cycle-only profile reports N=0 and a 1 GHz cycle counter.
 * The separate CPU_CYCLES profile adds six 32-bit event slots and an
 * explicitly configured virtual frequency. Both use this one device owner.
 * It does not model physical A77/DSU cache events or silicon clock timing.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-properties.h"
#include "migration/vmstate.h"
#include "tb371fc-dsu-pmu.h"
#include "target/arm/cpregs.h"
#include "target/arm/internals.h"

#define DSU_CPUS 8
#define DSU_PROFILE UINT32_C(0x44535501)
#define DSU_EVENTS_PROFILE UINT32_C(0x44535502)
#define DSU_PMCR_FIXED UINT32_C(0x51000040) /* synthetic QEMU, N=0, RES1 */
#define DSU_CYCLE UINT32_C(0x80000000)
#define DSU_EVENTS 6
#define DSU_EVENT_MASK UINT32_C(0xa000ffff)
#define DSU_MAX_HZ UINT64_C(1000000000)
#define DSU_EL1_WRITE_ENABLE (UINT64_C(1) << 12)

struct Tb371fcDsuPmuState {
    SysBusDevice parent_obj;
    bool enabled;
    bool cpu_cycles_events;
    bool events_received;
    uint32_t profile_id;
    uint32_t control;
    uint32_t counter_enable;
    uint32_t interrupt_enable;
    uint32_t overflow;
    uint32_t selector;
    uint64_t cycle_count;
    uint64_t frequency_hz;
    uint64_t fraction;
    uint32_t event_count[DSU_EVENTS];
    uint32_t event_type[DSU_EVENTS];
    int64_t last_ns;
    uint64_t actlr_el2[DSU_CPUS];
    QEMUTimer *timer;
    qemu_irq irq;
};

static Tb371fcDsuPmuState *dsu_from_cpu(CPUARMState *env)
{
    return TB371FC_DSU_PMU(object_property_get_link(
        OBJECT(env_archcpu(env)), "tb371fc-dsu-pmu", &error_abort));
}

static unsigned dsu_cpu_index(CPUARMState *env)
{
    unsigned index = CPU(env_archcpu(env))->cpu_index;

    assert(index < DSU_CPUS);
    return index;
}

static uint32_t dsu_counter_mask(Tb371fcDsuPmuState *s)
{
    return DSU_CYCLE | (s->cpu_cycles_events ? (1U << DSU_EVENTS) - 1 : 0);
}

static bool dsu_event_counts(Tb371fcDsuPmuState *s, unsigned i)
{
    uint32_t type = s->event_type[i];

    /* The explicit virtual reference classifies its ticks as Non-secure. */
    return s->cpu_cycles_events && (type & 0xffff) == 0x11 &&
           ((type >> 29) & 1) == ((type >> 31) & 1);
}

static uint64_t dsu_ticks(uint64_t elapsed, uint64_t hz, uint64_t fraction,
                          uint64_t *next_fraction)
{
    uint64_t tail = (elapsed % DSU_MAX_HZ) * hz + fraction;

    /* elapsed <= INT64_MAX and hz <= 1 GHz keep both products in uint64. */
    *next_fraction = tail % DSU_MAX_HZ;
    return (elapsed / DSU_MAX_HZ) * hz + tail / DSU_MAX_HZ;
}

static void dsu_sync(Tb371fcDsuPmuState *s)
{
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    uint64_t ticks;

    assert(now >= s->last_ns);
    ticks = dsu_ticks(now - s->last_ns, s->frequency_hz, s->fraction,
                      &s->fraction);
    s->last_ns = now;
    if (!s->enabled || !(s->control & 1)) {
        return;
    }
    if (s->counter_enable & DSU_CYCLE) {
        uint64_t before = s->cycle_count;

        s->cycle_count += ticks;
        if (s->cycle_count < before) {
            s->overflow |= DSU_CYCLE;
        }
    }
    for (unsigned i = 0; i < DSU_EVENTS; i++) {
        if ((s->counter_enable & (1U << i)) && dsu_event_counts(s, i)) {
            uint64_t total = s->event_count[i] + ticks;

            if (total > UINT32_MAX) {
                s->overflow |= 1U << i;
            }
            s->event_count[i] = total;
        }
    }
}

static void dsu_update(Tb371fcDsuPmuState *s)
{
    int64_t now = s->last_ns;
    uint64_t distance = UINT64_MAX, available, unused, delay, whole;
    int64_t tail;

    qemu_set_irq(s->irq, s->enabled &&
                 !!(s->overflow & s->interrupt_enable & dsu_counter_mask(s)));
    timer_del(s->timer);
    if (!s->enabled || !(s->control & 1)) {
        return;
    }
    if ((s->counter_enable & ~s->overflow & DSU_CYCLE) && s->cycle_count) {
        distance = -s->cycle_count;
    }
    for (unsigned i = 0; i < DSU_EVENTS; i++) {
        if ((s->counter_enable & ~s->overflow & (1U << i)) &&
            dsu_event_counts(s, i)) {
            distance = MIN(distance, (UINT64_C(1) << 32) - s->event_count[i]);
        }
    }
    available = INT64_MAX - now;
    if (distance == UINT64_MAX ||
        distance > dsu_ticks(available, s->frequency_hz, s->fraction, &unused)) {
        return;
    }
    /* ceil((distance * 1e9 - fraction) / hz), without an overflowing product. */
    whole = (distance / s->frequency_hz) * DSU_MAX_HZ;
    tail = (int64_t)((distance % s->frequency_hz) * DSU_MAX_HZ) -
           (int64_t)s->fraction;
    if (tail < 0) {
        delay = whole - ((uint64_t)-tail / s->frequency_hz);
    } else {
        delay = whole + ((uint64_t)tail + s->frequency_hz - 1) /
                        s->frequency_hz;
    }
    assert(delay > 0 && delay <= available);
    timer_mod(s->timer, now + delay);
}

static void dsu_timer(void *opaque)
{
    Tb371fcDsuPmuState *s = opaque;

    dsu_sync(s);
    dsu_update(s);
}

static CPAccessResult dsu_access(CPUARMState *env, const ARMCPRegInfo *ri,
                                bool isread)
{
    Tb371fcDsuPmuState *s = dsu_from_cpu(env);
    bool ceid = ri->crm == 6 && (ri->opc2 == 4 || ri->opc2 == 5);

    if (!isread && !(s->cpu_cycles_events && ceid) &&
        arm_current_el(env) == 1 && arm_is_el2_enabled(env) &&
        !(s->actlr_el2[dsu_cpu_index(env)] & DSU_EL1_WRITE_ENABLE)) {
        return CP_ACCESS_TRAP_EL2;
    }
    return CP_ACCESS_OK;
}

static uint64_t dsu_read(CPUARMState *env, const ARMCPRegInfo *ri)
{
    Tb371fcDsuPmuState *s = dsu_from_cpu(env);

    dsu_sync(s);
    dsu_update(s);
    if (ri->crm == 5) {
        switch (ri->opc2) {
        case 0:
            return DSU_PMCR_FIXED | s->control |
                   (s->cpu_cycles_events ? DSU_EVENTS << 11 : 0);
        case 1:
        case 2: return s->counter_enable;
        case 3:
        case 4: return s->overflow;
        case 5: return s->selector;
        case 6:
        case 7: return s->interrupt_enable;
        }
    } else if (ri->crm == 6 && ri->opc2 == 0) {
        return s->cycle_count;
    } else if (s->cpu_cycles_events && ri->crm == 6) {
        switch (ri->opc2) {
        case 1:
            return s->selector < DSU_EVENTS ? s->event_type[s->selector] : 0;
        case 2:
            return s->selector < DSU_EVENTS ? s->event_count[s->selector] : 0;
        case 4:
            return 1U << 17; /* CPU_CYCLES is the only implemented event. */
        }
    }
    /* N=0: all selected event counters/types and both CEID bitmaps are RAZ. */
    return 0;
}

static void dsu_write(CPUARMState *env, const ARMCPRegInfo *ri, uint64_t value)
{
    Tb371fcDsuPmuState *s = dsu_from_cpu(env);
    uint32_t bits = value & dsu_counter_mask(s);

    dsu_sync(s);
    if (ri->crm == 5) {
        switch (ri->opc2) {
        case 0:
            s->control = value & 1;
            if (value & 2) {
                memset(s->event_count, 0, sizeof(s->event_count));
            }
            if (value & 4) {
                s->cycle_count = 0;
            }
            /* Neither P nor C clears the sticky overflow status. */
            break;
        case 1: s->counter_enable |= bits; break;
        case 2: s->counter_enable &= ~bits; break;
        case 3: s->overflow |= bits; break;
        case 4: s->overflow &= ~bits; break;
        case 5: s->selector = value & 31; break;
        case 6: s->interrupt_enable |= bits; break;
        case 7: s->interrupt_enable &= ~bits; break;
        }
    } else if (ri->crm == 6 && ri->opc2 == 0) {
        s->cycle_count = value;
    } else if (s->cpu_cycles_events && ri->crm == 6 &&
               s->selector < DSU_EVENTS) {
        if (ri->opc2 == 1) {
            s->event_type[s->selector] = value & DSU_EVENT_MASK;
        } else if (ri->opc2 == 2) {
            s->event_count[s->selector] = value;
        }
    }
    /* Out-of-range selectors and full-profile CEID writes are ignored. */
    dsu_update(s);
}

static uint64_t dsu_actlr_read(CPUARMState *env, const ARMCPRegInfo *ri)
{
    return dsu_from_cpu(env)->actlr_el2[dsu_cpu_index(env)];
}

static void dsu_actlr_write(CPUARMState *env, const ARMCPRegInfo *ri,
                            uint64_t value)
{
    dsu_from_cpu(env)->actlr_el2[dsu_cpu_index(env)] =
        value & DSU_EL1_WRITE_ENABLE;
}

static void dsu_actlr_reset(CPUARMState *env, const ARMCPRegInfo *ri)
{
    /*
     * Direct-kernel handoff grants EL1 PMU writes. A CPU reset only restores
     * that CPU's access gate; it must never reset the cluster's counters.
     */
    dsu_from_cpu(env)->actlr_el2[dsu_cpu_index(env)] = DSU_EL1_WRITE_ENABLE;
}

#define DSU_REG(NAME, CRM, OP2) \
    { .name = NAME, .state = ARM_CP_STATE_AA64, \
      .opc0 = 3, .opc1 = 0, .crn = 15, .crm = CRM, .opc2 = OP2, \
      .access = PL1_RW, .type = ARM_CP_IO | ARM_CP_NO_RAW, \
      .accessfn = dsu_access, .readfn = dsu_read, .writefn = dsu_write }

static const ARMCPRegInfo dsu_regs[] = {
    DSU_REG("CLUSTERPMCR_EL1", 5, 0),
    DSU_REG("CLUSTERPMCNTENSET_EL1", 5, 1),
    DSU_REG("CLUSTERPMCNTENCLR_EL1", 5, 2),
    DSU_REG("CLUSTERPMOVSSET_EL1", 5, 3),
    DSU_REG("CLUSTERPMOVSCLR_EL1", 5, 4),
    DSU_REG("CLUSTERPMSELR_EL1", 5, 5),
    DSU_REG("CLUSTERPMINTENSET_EL1", 5, 6),
    DSU_REG("CLUSTERPMINTENCLR_EL1", 5, 7),
    DSU_REG("CLUSTERPMCCNTR_EL1", 6, 0),
    DSU_REG("CLUSTERPMXEVTYPER_EL1", 6, 1),
    DSU_REG("CLUSTERPMXEVCNTR_EL1", 6, 2),
    { .name = "CLUSTERPMCEID0_EL1", .state = ARM_CP_STATE_AA64,
      .opc0 = 3, .opc1 = 0, .crn = 15, .crm = 6, .opc2 = 4,
      .access = PL1_R, .type = ARM_CP_CONST, .resetvalue = 0 },
    { .name = "CLUSTERPMCEID1_EL1", .state = ARM_CP_STATE_AA64,
      .opc0 = 3, .opc1 = 0, .crn = 15, .crm = 6, .opc2 = 5,
      .access = PL1_R, .type = ARM_CP_CONST, .resetvalue = 0 },
    /*
     * Upstream ACTLR_EL2/HACTLR is RAZ/WI on this board. Override only the
     * DSU gate, leaving every other bit RAZ/WI. EL3 is absent on TB371FC.
     * CPU realization already added the old constant ACTLR migration slots.
     * Keep those slots canonically zero; the device owns the live access gates.
     */
    { .name = "ACTLR_EL2", .state = ARM_CP_STATE_BOTH,
      .opc0 = 3, .opc1 = 4, .crn = 1, .crm = 0, .opc2 = 1,
      .access = PL2_RW, .type = ARM_CP_IO | ARM_CP_OVERRIDE,
      .readfn = dsu_actlr_read, .writefn = dsu_actlr_write,
      .raw_readfn = arm_cp_read_zero, .raw_writefn = arm_cp_write_ignore,
      .resetfn = dsu_actlr_reset },
};

static const ARMCPRegInfo dsu_event_ceid_regs[] = {
    /* DSU TRM B3.16/B3.17: RO(WI), without the ACTLR write enable gate. */
    { .name = "CLUSTERPMCEID0_EL1", .state = ARM_CP_STATE_AA64,
      .opc0 = 3, .opc1 = 0, .crn = 15, .crm = 6, .opc2 = 4,
      .access = PL1_RW, .type = ARM_CP_IO | ARM_CP_NO_RAW | ARM_CP_OVERRIDE,
      .accessfn = dsu_access, .readfn = dsu_read, .writefn = dsu_write },
    { .name = "CLUSTERPMCEID1_EL1", .state = ARM_CP_STATE_AA64,
      .opc0 = 3, .opc1 = 0, .crn = 15, .crm = 6, .opc2 = 5,
      .access = PL1_RW, .type = ARM_CP_IO | ARM_CP_NO_RAW | ARM_CP_OVERRIDE,
      .accessfn = dsu_access, .readfn = dsu_read, .writefn = dsu_write },
};

void tb371fc_dsu_pmu_attach_cpu(DeviceState *dev, ARMCPU *cpu)
{
    Tb371fcDsuPmuState *s = TB371FC_DSU_PMU(dev);
    unsigned index = CPU(cpu)->cpu_index;

    if (!s->enabled) {
        return;
    }
    assert(index < DSU_CPUS && !arm_feature(&cpu->env, ARM_FEATURE_EL3));
    object_property_add_const_link(OBJECT(cpu), "tb371fc-dsu-pmu", OBJECT(s));
    s->actlr_el2[index] = DSU_EL1_WRITE_ENABLE;
    define_arm_cp_regs(cpu, dsu_regs);
    if (s->cpu_cycles_events) {
        define_arm_cp_regs(cpu, dsu_event_ceid_regs);
    }
}

static void dsu_reset(DeviceState *dev)
{
    Tb371fcDsuPmuState *s = TB371FC_DSU_PMU(dev);

    s->control = 0;
    s->counter_enable = 0;
    s->interrupt_enable = 0;
    s->overflow = 0;
    s->selector = 0;
    s->cycle_count = 0;
    s->fraction = 0;
    memset(s->event_count, 0, sizeof(s->event_count));
    memset(s->event_type, 0, sizeof(s->event_type));
    s->last_ns = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    for (unsigned i = 0; i < DSU_CPUS; i++) {
        s->actlr_el2[i] = s->enabled ? DSU_EL1_WRITE_ENABLE : 0;
    }
    dsu_update(s);
}

static int dsu_pre_save(void *opaque)
{
    dsu_sync(opaque);
    dsu_update(opaque);
    return 0;
}

static int dsu_post_load(void *opaque, int version)
{
    Tb371fcDsuPmuState *s = opaque;

    if (s->control > 1 || s->selector > 31 ||
        ((s->counter_enable | s->interrupt_enable | s->overflow) &
         ~dsu_counter_mask(s)) ||
        s->cpu_cycles_events != s->events_received) {
        return -EINVAL;
    }
    if (!s->enabled && (s->control || s->selector || s->counter_enable ||
                        s->interrupt_enable || s->overflow || s->cycle_count)) {
        return -EINVAL;
    }
    for (unsigned i = 0; i < DSU_CPUS; i++) {
        if ((s->actlr_el2[i] & ~DSU_EL1_WRITE_ENABLE) ||
            (!s->enabled && s->actlr_el2[i])) {
            return -EINVAL;
        }
    }
    /* pre_save materialized the counter; migration downtime is not cycles. */
    s->last_ns = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    dsu_update(s);
    return 0;
}

static int dsu_pre_load(void *opaque)
{
    Tb371fcDsuPmuState *s = opaque;

    timer_del(s->timer);
    qemu_set_irq(s->irq, 0);
    s->events_received = false;
    s->fraction = 0;
    memset(s->event_count, 0, sizeof(s->event_count));
    memset(s->event_type, 0, sizeof(s->event_type));
    return 0;
}

static bool dsu_events_needed(void *opaque)
{
    return TB371FC_DSU_PMU(opaque)->cpu_cycles_events;
}

static int dsu_events_loaded(void *opaque, int version)
{
    Tb371fcDsuPmuState *s = opaque;

    if (!s->cpu_cycles_events || s->events_received ||
        s->fraction >= DSU_MAX_HZ) {
        return -EINVAL;
    }
    for (unsigned i = 0; i < DSU_EVENTS; i++) {
        if (s->event_type[i] & ~DSU_EVENT_MASK) {
            return -EINVAL;
        }
    }
    s->events_received = true;
    return 0;
}

static const VMStateDescription vmstate_dsu_events = {
    .name = TYPE_TB371FC_DSU_PMU "/cpu-cycles-events",
    .version_id = 1,
    .minimum_version_id = 1,
    .needed = dsu_events_needed,
    .post_load = dsu_events_loaded,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT64_EQUAL(frequency_hz, Tb371fcDsuPmuState),
        VMSTATE_UINT64(fraction, Tb371fcDsuPmuState),
        VMSTATE_UINT32_ARRAY(event_count, Tb371fcDsuPmuState, DSU_EVENTS),
        VMSTATE_UINT32_ARRAY(event_type, Tb371fcDsuPmuState, DSU_EVENTS),
        VMSTATE_END_OF_LIST()
    },
};

static const VMStateDescription vmstate_dsu = {
    .name = TYPE_TB371FC_DSU_PMU,
    .version_id = 1,
    .minimum_version_id = 1,
    .pre_save = dsu_pre_save,
    .pre_load = dsu_pre_load,
    .post_load = dsu_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(profile_id, Tb371fcDsuPmuState),
        VMSTATE_UINT32(control, Tb371fcDsuPmuState),
        VMSTATE_UINT32(counter_enable, Tb371fcDsuPmuState),
        VMSTATE_UINT32(interrupt_enable, Tb371fcDsuPmuState),
        VMSTATE_UINT32(overflow, Tb371fcDsuPmuState),
        VMSTATE_UINT32(selector, Tb371fcDsuPmuState),
        VMSTATE_UINT64(cycle_count, Tb371fcDsuPmuState),
        VMSTATE_UINT64_ARRAY(actlr_el2, Tb371fcDsuPmuState, DSU_CPUS),
        VMSTATE_END_OF_LIST()
    },
    .subsections = (const VMStateDescription *const []) {
        &vmstate_dsu_events,
        NULL
    },
};

static void dsu_realize(DeviceState *dev, Error **errp)
{
    Tb371fcDsuPmuState *s = TB371FC_DSU_PMU(dev);

    if (!s->frequency_hz || s->frequency_hz > DSU_MAX_HZ ||
        (s->cpu_cycles_events && !s->enabled) ||
        (!s->cpu_cycles_events && s->frequency_hz != DSU_MAX_HZ)) {
        error_setg(errp, "DSU CPU_CYCLES requires an enabled profile and "
                   "1..1000000000 Hz; cycle-only remains fixed at 1 GHz");
        return;
    }
    s->profile_id = !s->enabled ? 0 :
                    s->cpu_cycles_events ? DSU_EVENTS_PROFILE : DSU_PROFILE;
}

static void dsu_get(Object *obj, Visitor *v, const char *name, void *opaque,
                    Error **errp)
{
    Tb371fcDsuPmuState *s = TB371FC_DSU_PMU(obj);
    uint64_t value;

    /* Pure observation: do not refresh timers, counters or IRQs here. */
    if (!strcmp(name, "profile-id")) {
        value = s->profile_id;
    } else if (!strcmp(name, "frequency-hz")) {
        value = s->enabled ? s->frequency_hz : 0;
    } else if (!strcmp(name, "programmable-counters")) {
        value = s->cpu_cycles_events ? DSU_EVENTS : 0;
    } else if (!strcmp(name, "fraction")) {
        value = s->fraction;
    } else if (!strncmp(name, "event", 5)) {
        unsigned i = name[5] - '0';

        assert(i < DSU_EVENTS);
        value = !strcmp(name + 6, "-count") ?
                s->event_count[i] : s->event_type[i];
    } else if (!strcmp(name, "cycle-count")) {
        value = s->cycle_count;
    } else if (!strcmp(name, "control")) {
        value = s->control;
    } else if (!strcmp(name, "counter-enable")) {
        value = s->counter_enable;
    } else if (!strcmp(name, "interrupt-enable")) {
        value = s->interrupt_enable;
    } else {
        value = s->overflow;
    }
    visit_type_uint64(v, name, &value, errp);
}

static void dsu_init(Object *obj)
{
    Tb371fcDsuPmuState *s = TB371FC_DSU_PMU(obj);
    const char *names[] = {
        "profile-id", "frequency-hz", "cycle-count", "control",
        "counter-enable", "interrupt-enable", "overflow",
        "programmable-counters", "fraction",
    };

    s->timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, dsu_timer, s);
    sysbus_init_irq(SYS_BUS_DEVICE(obj), &s->irq);
    for (unsigned i = 0; i < ARRAY_SIZE(names); i++) {
        object_property_add(obj, names[i], "uint64", dsu_get, NULL, NULL, NULL);
    }
    for (unsigned i = 0; i < DSU_EVENTS; i++) {
        g_autofree char *count = g_strdup_printf("event%u-count", i);
        g_autofree char *type = g_strdup_printf("event%u-type", i);

        object_property_add(obj, count, "uint64", dsu_get, NULL, NULL, NULL);
        object_property_add(obj, type, "uint64", dsu_get, NULL, NULL, NULL);
    }
}

static void dsu_finalize(Object *obj)
{
    timer_free(TB371FC_DSU_PMU(obj)->timer);
}

static const Property dsu_properties[] = {
    DEFINE_PROP_BOOL("enabled", Tb371fcDsuPmuState, enabled, false),
    DEFINE_PROP_BOOL("cpu-cycles-events", Tb371fcDsuPmuState,
                     cpu_cycles_events, false),
    DEFINE_PROP_UINT64("reference-frequency-hz", Tb371fcDsuPmuState,
                       frequency_hz, DSU_MAX_HZ),
};

static void dsu_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);

    dc->realize = dsu_realize;
    device_class_set_legacy_reset(dc, dsu_reset);
    dc->vmsd = &vmstate_dsu;
    dc->user_creatable = false;
    device_class_set_props(dc, dsu_properties);
}

static const TypeInfo dsu_type = {
    .name = TYPE_TB371FC_DSU_PMU,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(Tb371fcDsuPmuState),
    .instance_init = dsu_init,
    .instance_finalize = dsu_finalize,
    .class_init = dsu_class_init,
};

static void dsu_register_types(void)
{
    type_register_static(&dsu_type);
}
type_init(dsu_register_types)
