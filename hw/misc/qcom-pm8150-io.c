/*
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * Explicit PM8150-family digital GPIO, PON and thermal-alarm reference.
 * The register protocol follows Linux pinctrl-spmi-gpio.c,
 * pm8941-pwrkey.c, qcom-pon.c and qcom-spmi-temp-alarm.c. APIDs, GPIO MV
 * subtype, revision and reset configuration are reference choices, not a
 * physical silicon register capture.
 *
 * Inputs are external digital wires. Pull configuration resolves an
 * otherwise unconnected GPIO; a floating input deterministically reads low.
 * No physical button events, temperature, ADC code or analog mux waveform is
 * synthesized. By default, PON reset/power-control bytes do not cause a host
 * reset or shutdown; only explicit pon-pshold-reference=on enables the
 * primary P_PON_A (0x008) digital S2 reset/shutdown policy on a falling
 * ps-hold-in edge. Explicit volume-up-handoff-reference=on seeds PM8150
 * GPIO6 (PPID 0x0c5) to its TB371FC DT active-low pull-up input configuration
 * for observer-only SPMI clients. Unsupported alternate functions, analog mode
 * and unsupported S2 reset codes are rejected without silent fabrication.
 */
#include "qemu/osdep.h"
#include "hw/misc/qcom-pm8150-io.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/resettable.h"
#include "migration/vmstate.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "system/runstate.h"

enum {
    P_PON_A = QCOM_PM8150_IO_GPIOS,
    P_PON_D,
    P_TEMP_A,
    P_TEMP_B,
    P_TEMP_L,
};

enum {
    PON_S2_WARM_RESET       = 0x01,
    PON_S2_SHUTDOWN         = 0x04,
    PON_S2_DVDD_SHUTDOWN    = 0x05,
    PON_S2_HARD_RESET       = 0x07,
    PON_S2_DVDD_HARD_RESET  = 0x08,
};

/* Mainline DT pin numbers, including the driver's reserved pin indices. */
const uint16_t qcom_pm8150_io_ppids[QCOM_PM8150_IO_PERIPHERALS] = {
    0x0c0, 0x0c1, 0x0c2, 0x0c3, 0x0c4,
    0x0c5, 0x0c6, 0x0c7, 0x0c8, 0x0c9,
    0x2c0, 0x2c1, 0x2c2, 0x2c3, 0x2c4, 0x2c5,
    0x2c6, 0x2c7, 0x2c8, 0x2c9, 0x2ca, 0x2cb,
    0x4c0, 0x4c1, 0x4c2, 0x4c3, 0x4c4, 0x4c5,
    0x4c6, 0x4c7, 0x4c8, 0x4c9, 0x4ca, 0x4cb,
    0xac0, 0xac1, 0xac2, 0xac3,
    0x008, 0xa08, 0x024, 0x224, 0x424,
};

typedef struct PMICDigitalIRQ {
    uint8_t raw, type, high, low, enabled, latched;
} PMICDigitalIRQ;

struct QcomPM8150IOState {
    DeviceState parent_obj;
    qemu_irq irqs[QCOM_PM8150_IO_IRQS];
    qemu_irq output[QCOM_PM8150_IO_GPIOS];
    qemu_irq output_enable[QCOM_PM8150_IO_GPIOS];
    PMICDigitalIRQ irq[QCOM_PM8150_IO_PERIPHERALS];
    uint8_t regs[QCOM_PM8150_IO_PERIPHERALS][256];
    uint8_t input[QCOM_PM8150_IO_GPIOS];
    uint8_t input_connected[QCOM_PM8150_IO_GPIOS];
    uint8_t pon_input[2];
    uint8_t thermal_state[3];
    uint8_t thermal_alarm[3];
    int64_t pon_deadline[4];
    QEMUTimer *timer;
    bool pon_pshold_reference;
    bool volume_up_handoff_reference;
    bool captured_slice_reference;
    bool retain_soft_rb_spare;
    uint32_t migrated_profile_id;
    uint8_t pshold_level;
    uint8_t pshold_connected;
    uint32_t pshold_reset_count;
    uint32_t pshold_shutdown_count;
    uint32_t pshold_rejected_count;
};

static uint32_t io_expected_profile_id(const QcomPM8150IOState *s)
{
    return QCOM_PM8150_IO_PROFILE_BASE |
           (s->pon_pshold_reference ? 1u : 0u) |
           (s->volume_up_handoff_reference ? 2u : 0u) |
           (s->captured_slice_reference ? 4u : 0u);
}

static uint8_t io_irq_mask(unsigned index)
{
    return index == P_PON_A || index == P_PON_D ? 3 : 1;
}

static void io_irq_update(QcomPM8150IOState *s, unsigned index)
{
    PMICDigitalIRQ *p = &s->irq[index];
    uint8_t mask = io_irq_mask(index);

    p->latched |= ~p->type & ((p->raw & p->high) | (~p->raw & p->low)) & mask;
    for (unsigned bit = 0; bit < 8; bit++) {
        qemu_set_irq(s->irqs[index * 8 + bit],
                     (p->latched & p->enabled & mask) >> bit & 1);
    }
}

static void io_irq_raw(QcomPM8150IOState *s, unsigned index, uint8_t raw)
{
    PMICDigitalIRQ *p = &s->irq[index];
    uint8_t rising = ~p->raw & raw, falling = p->raw & ~raw;

    p->raw = raw & io_irq_mask(index);
    p->latched |= p->type & ((rising & p->high) | (falling & p->low));
    io_irq_update(s, index);
}

static bool io_gpio_driving(QcomPM8150IOState *s, unsigned index)
{
    const uint8_t *r = s->regs[index];
    unsigned mode = r[0x40];
    unsigned buffer = r[0x45] >> 4;
    bool value = r[0x44] & 0x80;

    /* Strength zero is the Linux binding's digital no-drive setting. */
    return (r[0x46] & 0x80) && (r[0x45] & 3) &&
           (mode == 1 || mode == 2) &&
           (buffer == 0 || (buffer == 1 && !value) || (buffer == 2 && value));
}

static uint8_t io_gpio_raw(QcomPM8150IOState *s, unsigned index)
{
    const uint8_t *r = s->regs[index];

    if (!(r[0x46] & 0x80) || r[0x40] == 1) {
        return 0; /* Disabled input buffer. */
    }
    if (io_gpio_driving(s, index)) {
        return !!(r[0x44] & 0x80);
    }
    return s->input_connected[index] ? s->input[index] : r[0x42] < 4;
}

static void io_gpio_update(QcomPM8150IOState *s, unsigned index)
{
    qemu_set_irq(s->output[index], !!(s->regs[index][0x44] & 0x80));
    qemu_set_irq(s->output_enable[index], io_gpio_driving(s, index));
    io_irq_raw(s, index, io_gpio_raw(s, index));
}

static void io_gpio_input(void *opaque, int line, int level)
{
    QcomPM8150IOState *s = opaque;

    s->input[line] = !!level;
    s->input_connected[line] = 1;
    io_gpio_update(s, line);
}

static void io_schedule(QcomPM8150IOState *s)
{
    int64_t next = INT64_MAX;

    for (unsigned i = 0; i < ARRAY_SIZE(s->pon_deadline); i++) {
        if (s->pon_deadline[i] >= 0) {
            next = MIN(next, s->pon_deadline[i]);
        }
    }
    if (next == INT64_MAX) {
        timer_del(s->timer);
    } else {
        timer_mod_ns(s->timer, next);
    }
}

static void io_timer(void *opaque)
{
    QcomPM8150IOState *s = opaque;
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);

    for (unsigned line = 0; line < ARRAY_SIZE(s->pon_deadline); line++) {
        unsigned group = line / 2, index = P_PON_A + group;
        uint8_t bit = 1u << (line % 2);

        if (s->pon_deadline[line] >= 0 && s->pon_deadline[line] <= now) {
            s->pon_deadline[line] = -1;
            io_irq_raw(s, index, (s->irq[index].raw & ~bit) |
                       (s->pon_input[group] & bit));
        }
    }
    io_schedule(s);
}

static void io_pon_input(void *opaque, int line, int level)
{
    QcomPM8150IOState *s = opaque;
    unsigned group = line / 2, index = P_PON_A + group;
    uint8_t bit = 1u << (line % 2);
    bool previous = s->pon_input[group] & bit;

    io_timer(s);
    if (previous == !!level) {
        return;
    }
    s->pon_input[group] = level ? s->pon_input[group] | bit :
                                  s->pon_input[group] & ~bit;
    if ((s->pon_input[group] & bit) == (s->irq[index].raw & bit)) {
        s->pon_deadline[line] = -1;
    } else {
        /* GEN2 debounce: 2^DBC_CTL ticks of the 16384 Hz digital clock. */
        uint64_t ticks = UINT64_C(1) << s->regs[index][0x71];
        s->pon_deadline[line] = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) +
                               (ticks * NANOSECONDS_PER_SECOND + 16383) / 16384;
    }
    io_schedule(s);
}

static void io_thermal_input(void *opaque, int line, int level)
{
    QcomPM8150IOState *s = opaque;
    unsigned group = line / 3;
    uint8_t bit = 1u << (line % 3);

    s->thermal_state[group] = level ? s->thermal_state[group] | bit :
                                      s->thermal_state[group] & ~bit;
}

static void io_thermal_alarm_input(void *opaque, int line, int level)
{
    QcomPM8150IOState *s = opaque;
    unsigned index = P_TEMP_A + line;

    /* The external alarm wire is independent of the digital status field. */
    s->thermal_alarm[line] = !!level;
    io_irq_raw(s, index, s->thermal_alarm[line] &&
               !!(s->regs[index][0x46] & 0x80));
}

static void io_pshold_input(void *opaque, int line, int level)
{
    QcomPM8150IOState *s = opaque;
    uint8_t next = !!level;
    uint8_t s2_type;
    bool falling;

    g_assert(line == 0);
    if (runstate_check(RUN_STATE_INMIGRATE) ||
        runstate_check(RUN_STATE_RESTORE_VM)) {
        s->pshold_connected = 1;
        s->pshold_level = next;
        return;
    }
    falling = s->pshold_connected && s->pshold_level && !next;
    s->pshold_connected = 1;
    s->pshold_level = next;
    if (!falling || !s->pon_pshold_reference) {
        return;
    }
    /*
     * Only primary PM8150 PON (P_PON_A, 0x008) owns qcom,system-reset on
     * TB371FC. Secondary PM8009 PON (P_PON_D, 0xa08) never drives system
     * reset or shutdown.
     */
    if (!(s->regs[P_PON_A][QCOM_PM8150_PON_PS_HOLD_RST_CTL2] &
          QCOM_PM8150_PON_S2_RESET_EN)) {
        return;
    }
    s2_type = s->regs[P_PON_A][QCOM_PM8150_PON_PS_HOLD_RST_CTL] & 0x0fu;
    switch (s2_type) {
    case PON_S2_WARM_RESET:
    case PON_S2_HARD_RESET:
        s->retain_soft_rb_spare = true;
        s->pshold_reset_count++;
        qemu_system_reset_request(SHUTDOWN_CAUSE_GUEST_RESET);
        break;
    case PON_S2_DVDD_HARD_RESET:
        s->retain_soft_rb_spare = false;
        s->pshold_reset_count++;
        qemu_system_reset_request(SHUTDOWN_CAUSE_GUEST_RESET);
        break;
    case PON_S2_SHUTDOWN:
    case PON_S2_DVDD_SHUTDOWN:
        s->retain_soft_rb_spare = false;
        s->pshold_shutdown_count++;
        qemu_system_shutdown_request(SHUTDOWN_CAUSE_GUEST_SHUTDOWN);
        break;
    default:
        s->retain_soft_rb_spare = false;
        s->pshold_rejected_count++;
        qemu_log_mask(LOG_UNIMP,
                      TYPE_QCOM_PM8150_IO ": unsupported P_PON_A PS_HOLD "
                      "S2 reset type 0x%x\n", s2_type);
        break;
    }
}

static bool io_reg_writable(unsigned index, unsigned reg, uint8_t value)
{
    uint8_t mask = io_irq_mask(index);

    if (reg >= 0x11 && reg <= 0x16) {
        return !(value & ~mask);
    }
    if (index < QCOM_PM8150_IO_GPIOS) {
        switch (reg) {
        case 0x40: return value <= 2; /* No analog passthrough. */
        case 0x41: return value <= 1; /* Explicit MV, two voltage sources. */
        case 0x42: return value <= 5;
        case 0x43: return value == 0; /* No DTEST source. */
        case 0x44: return !(value & ~0x80u); /* Normal GPIO only. */
        case 0x45: return !(value & ~0x33u) && (value >> 4) <= 2;
        case 0x46: return !(value & ~0x80u);
        case 0x4a: return value == 0;
        default: return false;
        }
    }
    if (index == P_PON_A || index == P_PON_D) {
        switch (reg) {
        case QCOM_PM8150_PON_PS_HOLD_RST_CTL:  return !(value & ~0x0fu);
        case QCOM_PM8150_PON_PS_HOLD_RST_CTL2: return !(value & ~0x80u);
        case 0x70: return !(value & ~3u);
        case 0x71: return !(value & ~0x0fu);
        case QCOM_PM8150_PON_SOFT_RB_SPARE:    return true;
        default: return false;
        }
    }
    return reg == 0x40 ? !(value & ~0x4bu) :
           reg == 0x46 && !(value & ~0x80u);
}

bool qcom_pm8150_io_read(QcomPM8150IOState *s, unsigned index,
                         unsigned offset, uint8_t *value)
{
    PMICDigitalIRQ *p;

    if (index >= QCOM_PM8150_IO_PERIPHERALS || offset >= 256) {
        return false;
    }
    if ((index == P_PON_A || index == P_PON_D) && offset == 0x10) {
        io_timer(s); /* Settle a due debounce before an RT status read. */
    }
    p = &s->irq[index];
    switch (offset) {
    case 0x10:
        *value = p->raw;
        if (s->captured_slice_reference && index == P_PON_A) {
            /* Measured handover RT_STS 0x04; key bits 0/1 stay live. */
            *value |= 0x04;
        }
        return true;
    case 0x11: *value = p->type; return true;
    case 0x12: *value = p->high; return true;
    case 0x13: *value = p->low; return true;
    case 0x14: *value = 0; return true;
    case 0x15:
    case 0x16: *value = p->enabled; return true;
    case 0x18: *value = p->latched; return true;
    case 0x19: *value = p->latched & p->enabled; return true;
    default: break;
    }
    if (index < QCOM_PM8150_IO_GPIOS && (offset == 4 || offset == 5)) {
        *value = offset == 4 ? 0x10 : 0x11; /* GPIO, reference MV subtype. */
    } else if (s->captured_slice_reference &&
               index == QCOM_PM8150_IO_GPIO6_INDEX &&
               (offset == 0 || offset == 1)) {
        /* Measured GPIO6 revision bytes 0x02 / 0x01. */
        *value = offset == 0 ? 0x02 : 0x01;
    } else if (index == P_PON_A || index == P_PON_D) {
        if (offset == 0 && s->captured_slice_reference &&
            index == P_PON_A) {
            *value = 0x00; /* Measured PON REV1. */
        } else if (offset == 1) {
            *value = (s->captured_slice_reference && index == P_PON_A) ?
                     0x11 : 1;
        } else if (offset == 4) {
            *value = (s->captured_slice_reference && index == P_PON_A) ?
                     0x01 : 8;
        } else if (offset == 5) {
            *value = index == P_PON_A ? 4 : 5;
        } else if (io_reg_writable(index, offset, 0)) {
            *value = s->regs[index][offset];
        } else {
            return false;
        }
    } else if (index >= P_TEMP_A && offset <= 8) {
        switch (offset) {
        case 0: *value = 0; break;
        case 1: *value = 1; break;
        case 4: *value = 9; break;
        case 5: *value = 9; break;
        case 8: *value = s->thermal_state[index - P_TEMP_A] << 4; break;
        default: return false;
        }
    } else if (io_reg_writable(index, offset, 0)) {
        *value = s->regs[index][offset];
    } else {
        return false;
    }
    return true;
}

bool qcom_pm8150_io_can_write(QcomPM8150IOState *s, unsigned index,
                              unsigned offset, const uint8_t *data,
                              unsigned length)
{
    if (index >= QCOM_PM8150_IO_PERIPHERALS || !length || length > 8 ||
        offset >= 256 || length > 256 - offset) {
        return false;
    }
    for (unsigned i = 0; i < length; i++) {
        if (!io_reg_writable(index, offset + i, data[i])) {
            return false;
        }
    }
    return true;
}

void qcom_pm8150_io_write(QcomPM8150IOState *s, unsigned index,
                          unsigned offset, const uint8_t *data,
                          unsigned length)
{
    PMICDigitalIRQ *p = &s->irq[index];

    g_assert(qcom_pm8150_io_can_write(s, index, offset, data, length));
    for (unsigned i = 0; i < length; i++) {
        uint8_t value = data[i];
        unsigned reg = offset + i;

        switch (reg) {
        case 0x11: p->type = value; break;
        case 0x12: p->high = value; break;
        case 0x13: p->low = value; break;
        case 0x14: p->latched &= ~value; break;
        case 0x15: p->enabled |= value; break;
        case 0x16: p->enabled &= ~value; break;
        default: s->regs[index][reg] = value; break;
        }
    }
    if (index < QCOM_PM8150_IO_GPIOS) {
        io_gpio_update(s, index);
    } else if (index >= P_TEMP_A) {
        io_irq_raw(s, index, s->thermal_alarm[index - P_TEMP_A] &&
                   !!(s->regs[index][0x46] & 0x80));
    } else {
        io_irq_update(s, index);
    }
}

static void io_reset(Object *obj, ResetType type)
{
    QcomPM8150IOState *s = QCOM_PM8150_IO(obj);
    uint8_t pon_a_spare = s->regs[P_PON_A][QCOM_PM8150_PON_SOFT_RB_SPARE];
    uint8_t pon_d_spare = s->regs[P_PON_D][QCOM_PM8150_PON_SOFT_RB_SPARE];

    (void)type;
    timer_del(s->timer);
    memset(s->regs, 0, sizeof(s->regs));
    memset(s->irq, 0, sizeof(s->irq));
    if (s->retain_soft_rb_spare) {
        s->regs[P_PON_A][QCOM_PM8150_PON_SOFT_RB_SPARE] = pon_a_spare;
        s->regs[P_PON_D][QCOM_PM8150_PON_SOFT_RB_SPARE] = pon_d_spare;
        s->retain_soft_rb_spare = false;
    }
    for (unsigned i = 0; i < QCOM_PM8150_IO_GPIOS; i++) {
        if ((s->volume_up_handoff_reference ||
             s->captured_slice_reference) &&
            i == QCOM_PM8150_IO_GPIO6_INDEX) {
            /*
             * TB371FC DT key_vol_up_default on PM8150 gpio6 (PPID 0x0c5):
             * normal digital input, VIN1 (power-source = <1>), internal
             * pull-up (0x42 = 0), master input-enable (0x46 = 0x80).
             */
            s->regs[i][0x40] = 0x00;
            s->regs[i][0x41] = 0x01;
            s->regs[i][0x42] = 0x00;
            s->regs[i][0x44] = 0x00;
            s->regs[i][0x45] = 0x01;
            s->regs[i][0x46] = 0x80;
        } else {
            s->regs[i][0x42] = 5; /* No pull. */
            s->regs[i][0x45] = 1; /* Low digital drive strength. */
        }
        io_gpio_update(s, i);
    }
    for (unsigned i = 0; i < ARRAY_SIZE(s->pon_deadline); i++) {
        s->pon_deadline[i] = -1;
    }
    for (unsigned i = P_PON_A; i < QCOM_PM8150_IO_PERIPHERALS; i++) {
        /* External wires survive reset; IRQ routing/configuration does not. */
        s->irq[i].raw = i < P_TEMP_A ? s->pon_input[i - P_PON_A] : 0;
        io_irq_update(s, i);
    }
}

static int io_pre_save(void *opaque)
{
    QcomPM8150IOState *s = opaque;

    s->migrated_profile_id = io_expected_profile_id(s);
    return 0;
}

static int io_pre_load(void *opaque)
{
    QcomPM8150IOState *s = opaque;

    s->migrated_profile_id = 0;
    s->pshold_level = 0;
    s->pshold_connected = 0;
    s->pshold_reset_count = 0;
    s->pshold_shutdown_count = 0;
    s->pshold_rejected_count = 0;
    s->retain_soft_rb_spare = false;
    return 0;
}

static int io_post_load(void *opaque, int version_id)
{
    QcomPM8150IOState *s = opaque;

    if (version_id < 2) {
        if (s->pon_pshold_reference || s->volume_up_handoff_reference) {
            return -EINVAL;
        }
    } else {
        if (s->migrated_profile_id != io_expected_profile_id(s)) {
            return -EINVAL;
        }
        if (s->pshold_level > 1 || s->pshold_connected > 1 ||
            (!s->pshold_connected && s->pshold_level)) {
            return -EINVAL;
        }
        if (!s->pon_pshold_reference &&
            (s->pshold_reset_count || s->pshold_shutdown_count ||
             s->pshold_rejected_count)) {
            return -EINVAL;
        }
    }
    s->retain_soft_rb_spare = false;

    for (unsigned i = 0; i < QCOM_PM8150_IO_PERIPHERALS; i++) {
        PMICDigitalIRQ *p = &s->irq[i];
        uint8_t mask = io_irq_mask(i);

        if ((p->raw | p->type | p->high | p->low | p->enabled | p->latched) &
            ~mask) {
            return -EINVAL;
        }
        for (unsigned r = 0; r < 256; r++) {
            if (r >= 0x11 && r <= 0x16) {
                if (s->regs[i][r]) {
                    return -EINVAL;
                }
            } else if (!io_reg_writable(i, r, s->regs[i][r]) && s->regs[i][r]) {
                return -EINVAL;
            }
        }
    }
    for (unsigned i = 0; i < QCOM_PM8150_IO_GPIOS; i++) {
        if (s->input[i] > 1 || s->input_connected[i] > 1 ||
            s->irq[i].raw != io_gpio_raw(s, i)) {
            return -EINVAL;
        }
    }
    for (unsigned i = 0; i < 3; i++) {
        if (s->thermal_state[i] > 7 || s->thermal_alarm[i] > 1 ||
            s->irq[P_TEMP_A + i].raw !=
            (s->thermal_alarm[i] &&
             !!(s->regs[P_TEMP_A + i][0x46] & 0x80))) {
            return -EINVAL;
        }
    }
    for (unsigned i = 0; i < ARRAY_SIZE(s->pon_deadline); i++) {
        unsigned group = i / 2;
        uint8_t bit = 1u << (i % 2);
        bool different = (s->pon_input[group] ^ s->irq[P_PON_A + group].raw) & bit;

        if (s->pon_input[group] & ~3u || s->pon_deadline[i] < -1 ||
            different != (s->pon_deadline[i] >= 0)) {
            return -EINVAL;
        }
    }
    for (unsigned i = 0; i < QCOM_PM8150_IO_GPIOS; i++) {
        io_gpio_update(s, i);
    }
    for (unsigned i = P_PON_A; i < QCOM_PM8150_IO_PERIPHERALS; i++) {
        io_irq_update(s, i);
    }
    io_schedule(s);
    return 0;
}

static const VMStateDescription vmstate_io_irq = {
    .name = TYPE_QCOM_PM8150_IO "/irq",
    .version_id = 1,
    .minimum_version_id = 1,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT8(raw, PMICDigitalIRQ),
        VMSTATE_UINT8(type, PMICDigitalIRQ),
        VMSTATE_UINT8(high, PMICDigitalIRQ),
        VMSTATE_UINT8(low, PMICDigitalIRQ),
        VMSTATE_UINT8(enabled, PMICDigitalIRQ),
        VMSTATE_UINT8(latched, PMICDigitalIRQ),
        VMSTATE_END_OF_LIST()
    },
};

static const VMStateDescription vmstate_io = {
    .name = TYPE_QCOM_PM8150_IO,
    .version_id = 2,
    .minimum_version_id = 1,
    .pre_save = io_pre_save,
    .pre_load = io_pre_load,
    .post_load = io_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_STRUCT_ARRAY(irq, QcomPM8150IOState, QCOM_PM8150_IO_PERIPHERALS,
                             1, vmstate_io_irq, PMICDigitalIRQ),
        VMSTATE_UINT8_2DARRAY(regs, QcomPM8150IOState,
                             QCOM_PM8150_IO_PERIPHERALS, 256),
        VMSTATE_UINT8_ARRAY(input, QcomPM8150IOState, QCOM_PM8150_IO_GPIOS),
        VMSTATE_UINT8_ARRAY(input_connected, QcomPM8150IOState,
                            QCOM_PM8150_IO_GPIOS),
        VMSTATE_UINT8_ARRAY(pon_input, QcomPM8150IOState, 2),
        VMSTATE_UINT8_ARRAY(thermal_state, QcomPM8150IOState, 3),
        VMSTATE_UINT8_ARRAY(thermal_alarm, QcomPM8150IOState, 3),
        VMSTATE_INT64_ARRAY(pon_deadline, QcomPM8150IOState, 4),
        VMSTATE_TIMER_PTR(timer, QcomPM8150IOState),
        VMSTATE_UINT32_V(migrated_profile_id, QcomPM8150IOState, 2),
        VMSTATE_UINT8_V(pshold_level, QcomPM8150IOState, 2),
        VMSTATE_UINT8_V(pshold_connected, QcomPM8150IOState, 2),
        VMSTATE_UINT32_V(pshold_reset_count, QcomPM8150IOState, 2),
        VMSTATE_UINT32_V(pshold_shutdown_count, QcomPM8150IOState, 2),
        VMSTATE_UINT32_V(pshold_rejected_count, QcomPM8150IOState, 2),
        VMSTATE_END_OF_LIST()
    },
};

static bool io_get_pshold_level(Object *obj, Error **errp)
{
    (void)errp;
    return !!QCOM_PM8150_IO(obj)->pshold_level;
}

static bool io_get_pshold_connected(Object *obj, Error **errp)
{
    (void)errp;
    return !!QCOM_PM8150_IO(obj)->pshold_connected;
}

enum {
    IO_PROP_PROFILE_ID,
    IO_PROP_PSHOLD_RESET_COUNT,
    IO_PROP_PSHOLD_SHUTDOWN_COUNT,
    IO_PROP_PSHOLD_REJECTED_COUNT,
    IO_PROP_PON_A_SOFT_RB_SPARE,
    IO_PROP_PON_D_SOFT_RB_SPARE,
};

static void io_uint32_get(Object *obj, Visitor *v, const char *name,
                          void *opaque, Error **errp)
{
    const QcomPM8150IOState *s = QCOM_PM8150_IO(obj);
    uint32_t value = 0;

    switch (GPOINTER_TO_UINT(opaque)) {
    case IO_PROP_PROFILE_ID:
        value = io_expected_profile_id(s);
        break;
    case IO_PROP_PSHOLD_RESET_COUNT:
        value = s->pshold_reset_count;
        break;
    case IO_PROP_PSHOLD_SHUTDOWN_COUNT:
        value = s->pshold_shutdown_count;
        break;
    case IO_PROP_PSHOLD_REJECTED_COUNT:
        value = s->pshold_rejected_count;
        break;
    case IO_PROP_PON_A_SOFT_RB_SPARE:
        value = s->regs[P_PON_A][QCOM_PM8150_PON_SOFT_RB_SPARE];
        break;
    case IO_PROP_PON_D_SOFT_RB_SPARE:
        value = s->regs[P_PON_D][QCOM_PM8150_PON_SOFT_RB_SPARE];
        break;
    default:
        g_assert_not_reached();
    }
    visit_type_uint32(v, name, &value, errp);
}

static void io_realize(DeviceState *dev, Error **errp)
{
    QcomPM8150IOState *s = QCOM_PM8150_IO(dev);

    (void)errp;
    s->migrated_profile_id = io_expected_profile_id(s);
}

/*
 * The tablet's keys as wires that a person at the monitor can move, for example
 * qom-set /machine/spmi/io power-key true. Same path as the input lines.
 */
static bool io_get_power_key(Object *obj, Error **errp)
{
    return QCOM_PM8150_IO(obj)->pon_input[0] & 1;
}

static void io_set_power_key(Object *obj, bool value, Error **errp)
{
    io_pon_input(QCOM_PM8150_IO(obj), 0, value);
}

static bool io_get_volume_down_key(Object *obj, Error **errp)
{
    return QCOM_PM8150_IO(obj)->pon_input[0] & 2;
}

static void io_set_volume_down_key(Object *obj, bool value, Error **errp)
{
    io_pon_input(QCOM_PM8150_IO(obj), 1, value);
}

static bool io_get_volume_up_key(Object *obj, Error **errp)
{
    QcomPM8150IOState *s = QCOM_PM8150_IO(obj);

    return s->input_connected[QCOM_PM8150_IO_GPIO6_INDEX] &&
           !s->input[QCOM_PM8150_IO_GPIO6_INDEX];
}

static void io_set_volume_up_key(Object *obj, bool value, Error **errp)
{
    io_gpio_input(QCOM_PM8150_IO(obj), QCOM_PM8150_IO_GPIO6_INDEX, !value);
}

static void io_init(Object *obj)
{
    QcomPM8150IOState *s = QCOM_PM8150_IO(obj);
    DeviceState *dev = DEVICE(obj);

    s->timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, io_timer, s);
    qdev_init_gpio_out_named(dev, s->irqs, "irq", QCOM_PM8150_IO_IRQS);
    qdev_init_gpio_out_named(dev, s->output, "gpio-out", QCOM_PM8150_IO_GPIOS);
    qdev_init_gpio_out_named(dev, s->output_enable, "gpio-oe",
                            QCOM_PM8150_IO_GPIOS);
    qdev_init_gpio_in_named(dev, io_gpio_input, "gpio-in", QCOM_PM8150_IO_GPIOS);
    qdev_init_gpio_in_named(dev, io_pon_input, "pon-in", 4);
    qdev_init_gpio_in_named(dev, io_thermal_input, "thermal-state", 9);
    qdev_init_gpio_in_named(dev, io_thermal_alarm_input, "thermal-alarm-in", 3);
    qdev_init_gpio_in_named(dev, io_pshold_input, "ps-hold-in", 1);
}

static void io_finalize(Object *obj)
{
    timer_free(QCOM_PM8150_IO(obj)->timer);
}

static const Property io_properties[] = {
    DEFINE_PROP_BOOL("pon-pshold-reference", QcomPM8150IOState,
                     pon_pshold_reference, false),
    DEFINE_PROP_BOOL("volume-up-handoff-reference", QcomPM8150IOState,
                     volume_up_handoff_reference, false),
    DEFINE_PROP_BOOL("captured-slice-reference", QcomPM8150IOState,
                     captured_slice_reference, false),
};

static void io_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);
    ResettableClass *rc = RESETTABLE_CLASS(klass);

    dc->desc = "PM8150-family digital GPIO/PON/thermal reference peripherals";
    dc->realize = io_realize;
    dc->vmsd = &vmstate_io;
    device_class_set_props(dc, io_properties);
    rc->phases.hold = io_reset;

    object_class_property_add_bool(klass, "pshold-level",
                                   io_get_pshold_level, NULL);
    object_class_property_add_bool(klass, "pshold-connected",
                                   io_get_pshold_connected, NULL);
    object_class_property_add(klass, "profile-id", "uint32",
                              io_uint32_get, NULL, NULL,
                              GUINT_TO_POINTER(IO_PROP_PROFILE_ID));
    object_class_property_add(klass, "pshold-reset-count", "uint32",
                              io_uint32_get, NULL, NULL,
                              GUINT_TO_POINTER(IO_PROP_PSHOLD_RESET_COUNT));
    object_class_property_add(klass, "pshold-shutdown-count", "uint32",
                              io_uint32_get, NULL, NULL,
                              GUINT_TO_POINTER(IO_PROP_PSHOLD_SHUTDOWN_COUNT));
    object_class_property_add(klass, "pshold-rejected-count", "uint32",
                              io_uint32_get, NULL, NULL,
                              GUINT_TO_POINTER(IO_PROP_PSHOLD_REJECTED_COUNT));
    object_class_property_add_bool(klass, "power-key", io_get_power_key,
                                   io_set_power_key);
    object_class_property_add_bool(klass, "volume-down-key",
                                   io_get_volume_down_key,
                                   io_set_volume_down_key);
    object_class_property_add_bool(klass, "volume-up-key",
                                   io_get_volume_up_key, io_set_volume_up_key);
    object_class_property_add(klass, "pon-a-soft-rb-spare", "uint32",
                              io_uint32_get, NULL, NULL,
                              GUINT_TO_POINTER(IO_PROP_PON_A_SOFT_RB_SPARE));
    object_class_property_add(klass, "pon-d-soft-rb-spare", "uint32",
                              io_uint32_get, NULL, NULL,
                              GUINT_TO_POINTER(IO_PROP_PON_D_SOFT_RB_SPARE));
}

static const TypeInfo io_type = {
    .name = TYPE_QCOM_PM8150_IO,
    .parent = TYPE_DEVICE,
    .instance_size = sizeof(QcomPM8150IOState),
    .instance_init = io_init,
    .instance_finalize = io_finalize,
    .class_init = io_class_init,
};

static void io_register_types(void)
{
    type_register_static(&io_type);
}

type_init(io_register_types)
