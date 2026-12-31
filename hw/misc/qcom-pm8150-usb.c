/*
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * PM8150 RTC and PM8150B USB digital reference peripherals.
 * Register contract: Lenovo kernel 9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1,
 * rtc-pm8xxx.c, qcom-spmi-adc5.c, smb5-reg.h and qpnp-pdphy.c.
 * Type-C VBUS detection: Linux v6.12.114 qcom_pmic_typec_port.c.
 *
 * Explicit reference state, not captured silicon reset values. No voltage,
 * temperature, battery capacity, PD partner or wall-clock calibration is
 * invented. ADC codes and external pins must be supplied by a test fixture.
 */
#include "qemu/osdep.h"
#include "hw/misc/qcom-pm8150-usb.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/resettable.h"
#include "migration/vmstate.h"
#include "qapi/error.h"
#include "qemu/bswap.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "qemu/cutils.h"
#include "system/rtc.h"
#include "system/system.h"

#define TYPEC_SM_VBUS_VSAFE5V (1u << 5)
#define TYPEC_SM_VBUS_VSAFE0V (1u << 6)
#define TYPEC_VBUS_DETECT (1u << 5)

enum {
    P_RTC, P_ALARM, P_CHGR, P_DCDC, P_BATIF, P_USB, P_DC, P_TYPEC,
    P_MISC, P_PD, P_ADC_B, P_ADC_CAL, P_ADC_A, P_ADC_L, P_PBS,
};
const QcomPM8150USBPeripheral
qcom_pm8150_usb_peripherals[QCOM_PM8150_USB_PERIPHERALS] = {
    { 0x060, 0x00 }, { 0x061, 0x02 },
    { 0x210, 0xdf }, { 0x211, 0xf7 }, { 0x212, 0xfd },
    { 0x213, 0xff }, { 0x214, 0xfe }, { 0x215, 0xff },
    { 0x216, 0xdf }, { 0x217, 0xff },
    { 0x231, 0x01 }, { 0x237, 0x00 },
    { 0x031, 0x01 }, { 0x431, 0x01 }, { 0x275, 0x10 },
};

typedef struct PMICIRQ {
    uint8_t raw, type, high, low, enabled, latched;
} PMICIRQ;

struct QcomPM8150USBState {
    DeviceState parent_obj;
    qemu_irq irqs[QCOM_PM8150_USB_IRQS];
    qemu_irq usb_state[2];
    QEMUTimer *timer;
    QEMUTimer *rtc_timer;
    PMICIRQ irq[QCOM_PM8150_USB_PERIPHERALS];
    uint8_t regs[QCOM_PM8150_USB_PERIPHERALS][256];
    uint16_t samples[3][256];
    uint16_t expected_samples[3][256];
    char *sample_spec;
    uint32_t rtc_epoch;
    uint32_t rtc_seconds;
    int64_t rtc_base_ns;
    int64_t rtc_base_vmstate_ns;
    uint32_t rtc_initial_seconds;
    QEMUClockType rtc_clock_type;
    bool rtc_use_qemu_time;
    bool rtc_initialized;
    int64_t alarm_deadline;
    int64_t adc_deadline[3];
    int64_t pd_deadline;
    int64_t apsd_deadline;
    int64_t aicl_deadline;
    int64_t watchdog_base;
    uint64_t command_delay_ns;
    uint64_t adc_delay_ns;
    uint8_t adc_channel[3];
    uint8_t adc_pending[3];
    uint8_t pd_command;
    uint8_t pd_tx_size;
    uint8_t pd_tx[30];
    uint8_t pins;
    uint8_t watchdog_stage;
    uint8_t bc12_result;
    uint8_t charge_current;
    uint8_t float_voltage;
    bool test_pins;
    uint32_t profile_key;
    bool pd_acknowledged;
    bool pulse_skip;
};

static void pmic_schedule(QcomPM8150USBState *s);

static int adc_slot(unsigned index)
{
    switch (index) {
    case P_ADC_B: return 0;
    case P_ADC_A: return 1;
    case P_ADC_L: return 2;
    default: return -1;
    }
}

static unsigned adc_index(unsigned slot)
{
    static const unsigned indices[] = { P_ADC_B, P_ADC_A, P_ADC_L };
    return indices[slot];
}

static uint8_t pmic_level(const PMICIRQ *p)
{
    return ~p->type & ((p->raw & p->high) | (~p->raw & p->low));
}

static void pmic_irq_update(QcomPM8150USBState *s, unsigned index)
{
    PMICIRQ *p = &s->irq[index];
    uint8_t mask = qcom_pm8150_usb_peripherals[index].irq_mask;

    p->latched |= pmic_level(p) & mask;
    for (unsigned bit = 0; bit < 8; bit++) {
        qemu_set_irq(s->irqs[index * 8 + bit],
                     (p->latched & p->enabled & mask) >> bit & 1);
    }
}

static void pmic_irq_raw(QcomPM8150USBState *s, unsigned index, uint8_t raw)
{
    PMICIRQ *p = &s->irq[index];
    uint8_t rising = ~p->raw & raw, falling = p->raw & ~raw;

    p->raw = raw & qcom_pm8150_usb_peripherals[index].irq_mask;
    p->latched |= p->type & ((rising & p->high) | (falling & p->low));
    pmic_irq_update(s, index);
}

static void pmic_pulse(QcomPM8150USBState *s, unsigned index, uint8_t bits)
{
    uint8_t raw = s->irq[index].raw;
    pmic_irq_raw(s, index, raw & ~bits);
    pmic_irq_raw(s, index, raw | bits);
    pmic_irq_raw(s, index, raw & ~bits);
}

static uint32_t rtc_now(QcomPM8150USBState *s)
{
    uint64_t ticks = 0;
    if (s->regs[P_RTC][0x46] & 0x80) {
        ticks = MAX(INT64_C(0),
                    qemu_clock_get_ns(s->rtc_clock_type) - s->rtc_base_ns) /
                NANOSECONDS_PER_SECOND;
    }
    return s->rtc_seconds + ticks;
}

static void rtc_sync(QcomPM8150USBState *s)
{
    int64_t now = qemu_clock_get_ns(s->rtc_clock_type);
    if (s->regs[P_RTC][0x46] & 0x80) {
        int64_t elapsed = MAX(INT64_C(0), now - s->rtc_base_ns);
        s->rtc_seconds += elapsed / NANOSECONDS_PER_SECOND;
        s->rtc_base_ns += elapsed / NANOSECONDS_PER_SECOND *
                          NANOSECONDS_PER_SECOND;
    } else {
        s->rtc_base_ns = now;
    }
}

static void rtc_schedule_alarm(QcomPM8150USBState *s)
{
    timer_del(s->rtc_timer);
    s->alarm_deadline = -1;
    if ((s->regs[P_RTC][0x46] & s->regs[P_ALARM][0x46] & 0x80) &&
        !(s->irq[P_ALARM].raw & 2)) {
        uint32_t alarm = ldl_le_p(&s->regs[P_ALARM][0x40]);
        uint32_t delta = alarm - rtc_now(s);
        int64_t now = qemu_clock_get_ns(s->rtc_clock_type);
        int64_t phase = MAX(INT64_C(0), now - s->rtc_base_ns) %
                        NANOSECONDS_PER_SECOND;
        s->alarm_deadline = now + (uint64_t)delta * NANOSECONDS_PER_SECOND -
                            (delta ? phase : 0);
        timer_mod_ns(s->rtc_timer, s->alarm_deadline);
    }
}

static void rtc_alarm(void *opaque)
{
    QcomPM8150USBState *s = opaque;

    s->alarm_deadline = -1;
    pmic_irq_raw(s, P_ALARM, s->irq[P_ALARM].raw | 2);
}

static bool rtc_alarm_due(QcomPM8150USBState *s, int64_t now)
{
    return s->alarm_deadline >= 0 && s->alarm_deadline <= now &&
           (s->regs[P_RTC][0x46] & s->regs[P_ALARM][0x46] & 0x80) &&
           !(s->irq[P_ALARM].raw & 2);
}

static void rtc_resume_alarm(QcomPM8150USBState *s, bool same_clock_origin)
{
    int64_t now = qemu_clock_get_ns(s->rtc_clock_type);

    /* A pending comparison that expired during reset/migration is due now,
     * not on the next 32-bit rollover. A migrated host monotonic clock has
     * a new origin; its counter phase is rebased instead of using that date.
     */
    if ((s->irq[P_ALARM].raw & 2) ||
        (same_clock_origin && rtc_alarm_due(s, now))) {
        /* Replay the output after the parent arbiter has finished restoring
         * its latch and mask. Reasserting an already-set raw bit makes no
         * new edge; it only republishes the saved peripheral latch.
         */
        s->alarm_deadline = (s->irq[P_ALARM].raw & 2) ? -1 : now;
        timer_mod_ns(s->rtc_timer, now);
    } else {
        rtc_schedule_alarm(s);
    }
}

/* Sparse register permissions, from the pinned SMB5 register header.
 * Configuration bytes are retained; measured analog quantities are absent.
 */
static bool smb_reg(unsigned index, unsigned reg, bool write)
{
    static const uint8_t chgr_rw[] = {
        0x42, 0x43, 0x51, 0x61, 0x67, 0x68, 0x69, 0x6a, 0x6b, 0x6c,
        0x70, 0x72, 0x7d, 0x7e, 0x7f, 0x90, 0x92, 0x93,
        0x94, 0x95, 0x96, 0x97, 0x98, 0x99, 0x9a, 0x9b,
        0x9c, 0x9d, 0x9e, 0x9f, 0xa0, 0xa1, 0xa2, 0xc0,
    };
    static const uint8_t dcdc_rw[] = { 0x40, 0x50, 0x52, 0x53, 0x56,
                                     0x8c, 0xc4 };
    static const uint8_t batif_rw[] = { 0x40, 0x82, 0x86 };
    static const uint8_t usb_rw[] = {
        0x40, 0x41, 0x42, 0x43, 0x44, 0x45, 0x58, 0x5b,
        0x62, 0x63, 0x65, 0x66, 0x70, 0x80, 0x81, 0x84, 0xc0,
    };
    static const uint8_t dc_rw[] = { 0x40, 0x45, 0x65 };
    static const uint8_t typec_rw[] = {
        0x44, 0x46, 0x48, 0x4a, 0x4c, 0x4e, 0x50, 0x52,
        0x5e, 0x60, 0x62, 0x6a, 0x70, 0x73,
    };
    static const uint8_t misc_rw[] = {
        0x43, 0x44, 0x48, 0x51, 0x53, 0x61, 0x70, 0x90,
        0xa0, 0xa1, 0xbc, 0xbd,
    };
    /* PM_HW_MODULE_CHARGER=2 in Qualcomm PmicLib hw_module_type.h.
     * SMB5 scans the type of every charger child when locating optional SDAM.
     * This is the declared reference module class, not a captured revision.
     */
    if (!write && reg == 4 && index >= P_CHGR && index <= P_MISC) {
        return true;
    }
    const uint8_t *list = NULL;
    size_t len = 0;
#define REGLIST(name) do { list = name; len = ARRAY_SIZE(name); } while (0)
    switch (index) {
    case P_CHGR:
        REGLIST(chgr_rw);
        if (!write && (reg == 6 || reg == 7 || reg == 0xb || reg == 0xd)) {
            return true;
        }
        break;
    case P_DCDC:
        REGLIST(dcdc_rw);
        if (!write && (reg == 6 || reg == 7 || reg == 8 ||
                       reg == 0xa || reg == 0xb)) {
            return true;
        }
        break;
    case P_BATIF: REGLIST(batif_rw); break;
    case P_USB:
        REGLIST(usb_rw);
        if (!write && reg >= 7 && reg <= 9) {
            return true;
        }
        break;
    case P_DC: REGLIST(dc_rw); break;
    case P_TYPEC:
        REGLIST(typec_rw);
        if (!write && (reg == 6 || reg == 8 || reg == 9 || reg == 0xa ||
                       reg == 0xb || reg == 0xd || reg == 0xf)) {
            return true;
        }
        break;
    case P_MISC:
        REGLIST(misc_rw);
        if (!write && reg >= 6 && reg <= 0xa) {
            return true;
        }
        break;
    default: return false;
    }
#undef REGLIST
    return memchr(list, reg, len) != NULL;
}

static bool pmic_reg(unsigned index, unsigned reg, bool write)
{
    if (index >= QCOM_PM8150_USB_PERIPHERALS || reg > 255) {
        return false;
    }
    if (qcom_pm8150_usb_peripherals[index].irq_mask) {
        if (reg >= 0x11 && reg <= 0x16) {
            return true;
        }
        if (!write && (reg == 0x10 || reg == 0x18 || reg == 0x19)) {
            return true;
        }
    }
    switch (index) {
    case P_RTC:
        return (reg >= 0x40 && reg <= 0x43) || reg == 0x46 ||
               (!write && reg >= 0x48 && reg <= 0x4b);
    case P_ALARM:
        return (reg >= 0x40 && reg <= 0x43) || reg == 0x46 || reg == 0x48;
    case P_PD:
        return reg == 0x40 || reg == 0x42 || reg == 0x44 || reg == 0x46 ||
               reg == 0x4b || reg == 0x4c || reg == 0x4e ||
               (reg >= 0x60 && reg < 0x7e) ||
               (!write && (reg == 0x48 || reg == 0x4a ||
                           (reg >= 0x80 && reg < 0x9e)));
    case P_ADC_B:
    case P_ADC_A:
    case P_ADC_L:
        return (reg >= 0x42 && reg <= 0x47) ||
               (!write && (reg == 8 || reg == 9 || reg == 0xf ||
                           (reg >= 0x50 && reg <= 0x53)));
    case P_ADC_CAL: return reg == 0x44;
    default: return smb_reg(index, reg, write);
    }
}

bool qcom_pm8150_usb_writable(unsigned index, unsigned offset)
{
    return pmic_reg(index, offset, true);
}

bool qcom_pm8150_usb_read(QcomPM8150USBState *s, unsigned index,
                         unsigned offset, uint8_t *value)
{
    PMICIRQ *p;
    if (!pmic_reg(index, offset, false)) {
        return false;
    }
    p = &s->irq[index];
    switch (offset) {
    case 0x10: *value = p->raw; return true;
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
    if (index == P_RTC && offset >= 0x48 && offset <= 0x4b) {
        *value = rtc_now(s) >> ((offset - 0x48) * 8);
    } else {
        *value = s->regs[index][offset];
    }
    return true;
}

/* STATUS1 is already migrated in v1. A termination event is latched only
 * for the current charge session, never inferred from voltage or time. */
static uint8_t pmic_charge_state(QcomPM8150USBState *s, bool terminated)
{
    if (!(s->regs[P_CHGR][0x42] & 1)) {
        return 7;
    }
    if (s->regs[P_CHGR][0x43] & 1) {
        return 6;
    }
    return terminated && s->test_pins && (s->pins & 0x11) == 0x11 &&
           !(s->regs[P_USB][0x40] & 1) ? 5 : 0;
}

static void pmic_update_charge_state(QcomPM8150USBState *s, bool terminated)
{
    uint8_t state = pmic_charge_state(s, terminated);

    if (state != s->regs[P_CHGR][6]) {
        s->regs[P_CHGR][6] = state;
        pmic_pulse(s, P_CHGR, 1u << 1); /* chg-state-change */
    }
}

/* External digital pins: VBUS, attached CC, peer-source, orientation,
 * battery-presence, DC-presence. PD GoodCRC and hard-reset are events.
 */
static void pmic_inputs(QcomPM8150USBState *s)
{
    bool vbus = s->pins & 1;
    bool attached = (s->pins & 2) && !(s->regs[P_TYPEC][0x44] & 1);
    bool sink = s->pins & 4;
    uint8_t old_attach = s->regs[P_TYPEC][0xb] & 1;
    uint8_t old_vbus = s->irq[P_USB].raw & 0x10;
    bool suspended = s->regs[P_USB][0x40] & 1;

    s->regs[P_TYPEC][6] = attached && sink ? 8 : 0;
    s->regs[P_TYPEC][8] = attached && !sink ? 8 : 0;
    s->regs[P_TYPEC][9] = attached ? 0x20 : 0;
    s->regs[P_TYPEC][0xa] = (vbus || (s->regs[P_DCDC][0x40] & 1)) ?
        TYPEC_SM_VBUS_VSAFE5V : TYPEC_SM_VBUS_VSAFE0V;
    s->regs[P_TYPEC][0xb] = (attached ?
        9 | (sink ? 0 : 0x40) | ((s->pins & 8) ? 2 : 0) : 0) |
        (vbus ? TYPEC_VBUS_DETECT : 0);
    pmic_irq_raw(s, P_USB, vbus ? 0x10 : 0);
    pmic_irq_raw(s, P_PBS, s->pulse_skip ? 0x10 : 0);
    pmic_irq_raw(s, P_DC, (s->pins & 0x20) ? 0x10 : 0);
    pmic_irq_raw(s, P_BATIF, (s->pins & 0x10) ? 0 : 0x30);
    s->regs[P_DCDC][0xb] = (suspended ? 0x40 : 0) |
                          (vbus && !suspended ? 0x11 : 0) |
                          ((s->pins & 0x20) ? 9 : 0);
    pmic_update_charge_state(s, s->regs[P_CHGR][6] == 5);
    if (old_attach != attached) {
        pmic_pulse(s, P_TYPEC, 0x24);
    }
    if (!!old_vbus != vbus) {
        pmic_pulse(s, P_TYPEC, 0x10);
    }
    qemu_set_irq(s->usb_state[0], vbus);
    qemu_set_irq(s->usb_state[1], attached && sink);
    if (!vbus) {
        s->regs[P_USB][7] = 0;
        s->regs[P_USB][8] = 0;
        s->regs[P_DCDC][6] = 0;
        s->regs[P_DCDC][7] = 0;
        s->regs[P_DCDC][8] = 0;
        s->watchdog_base = -1;
        s->watchdog_stage = 0;
    }
}

static void pmic_termination_event(void *opaque, int line, int level)
{
    QcomPM8150USBState *s = opaque;

    pmic_update_charge_state(s, level);
}

static void pmic_test_pin(void *opaque, int line, int level)
{
    QcomPM8150USBState *s = opaque;
    uint8_t old = s->pins;
    s->pins = level ? s->pins | (1u << line) : s->pins & ~(1u << line);
    if (line == 6 && level && !(old & 0x40) && s->pd_deadline >= 0 &&
        (s->pd_command & 1)) {
        s->pd_acknowledged = true;
    } else if (line == 7 && level && !(old & 0x80) &&
               (s->regs[P_PD][0x46] & 1) &&
               (s->regs[P_PD][0x4c] & 0x20)) {
        pmic_pulse(s, P_PD, 2);
    }
    pmic_inputs(s);
    if ((s->pins & 1) && (s->regs[P_MISC][0x51] & 2) &&
        s->watchdog_base < 0) {
        s->watchdog_base = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    }
    pmic_schedule(s);
}

static void pmic_pulse_skip_pin(void *opaque, int line, int level)
{
    QcomPM8150USBState *s = opaque;
    s->pulse_skip = level;
    pmic_irq_raw(s, P_PBS, level ? 0x10 : 0);
}

static void pmic_pd_finish(QcomPM8150USBState *s)
{
    uint8_t irq;
    if (!(s->regs[P_PD][0x46] & 1)) {
        irq = 0x20;
    } else if (s->pd_command & 2) {
        /* Signal transmit has no GoodCRC acknowledgement. */
        irq = (s->pins & 2) ? 1 : 0x10;
    } else if (s->pd_acknowledged && (s->pins & 2)) {
        irq = 4;
    } else {
        irq = 0x10;
    }
    s->pd_deadline = -1;
    s->regs[P_PD][0x44] &= ~3u;
    s->pd_command = 0;
    s->pd_acknowledged = false;
    pmic_pulse(s, P_PD, irq);
}

static int64_t watchdog_deadline(QcomPM8150USBState *s)
{
    uint8_t cfg = s->regs[P_MISC][0x53];
    int64_t delay;
    if (s->watchdog_base < 0 || s->watchdog_stage >= 3 ||
        !(s->regs[P_MISC][0x51] & 2) || !(s->pins & 1)) {
        return -1;
    }
    if (!s->watchdog_stage) {
        delay = INT64_C(62500000) << ((cfg >> 4) & 7);
    } else {
        delay = (INT64_C(16) << ((cfg >> 2) & 3)) * NANOSECONDS_PER_SECOND;
        if (s->watchdog_stage == 2) {
            delay += (INT64_C(1) << (cfg & 3)) * NANOSECONDS_PER_SECOND;
        }
    }
    return s->watchdog_base + delay;
}

static void pmic_timer(void *opaque)
{
    QcomPM8150USBState *s = opaque;
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL), wd;

    for (unsigned slot = 0; slot < 3; slot++) {
        if (s->adc_deadline[slot] >= 0 && s->adc_deadline[slot] <= now) {
            unsigned i = adc_index(slot);
            uint16_t sample = s->samples[slot][s->adc_channel[slot]];
            s->adc_deadline[slot] = -1;
            s->adc_pending[slot] = 0;
            s->regs[i][0x47] = 0;
            s->regs[i][8] = 1;
            stw_le_p(&s->regs[i][0x50], sample);
            stw_le_p(&s->regs[i][0x52], 0x8000);
            pmic_irq_raw(s, i, 1);
        }
    }
    if (s->pd_deadline >= 0 && s->pd_deadline <= now) {
        pmic_pd_finish(s);
    }
    if (s->apsd_deadline >= 0 && s->apsd_deadline <= now) {
        s->apsd_deadline = -1;
        s->regs[P_USB][0x41] &= ~1u;
        if ((s->pins & 1) && s->bc12_result) {
            s->regs[P_USB][7] = 1;
            s->regs[P_USB][8] = s->bc12_result;
            pmic_pulse(s, P_USB, 0x40);
        }
    }
    if (s->aicl_deadline >= 0 && s->aicl_deadline <= now) {
        s->aicl_deadline = -1;
        s->regs[P_MISC][0x44] = 0;
        /* No analog ICL measurement: report failure, never invented current. */
        pmic_pulse(s, P_MISC, 4);
    }
    wd = watchdog_deadline(s);
    if (wd >= 0 && wd <= now) {
        if (!s->watchdog_stage) {
            pmic_pulse(s, P_MISC, 1);
        } else if (s->watchdog_stage == 1 &&
                   (s->regs[P_MISC][0x51] & 0x40)) {
            pmic_pulse(s, P_MISC, 2);
        } else if (s->watchdog_stage == 2 &&
                   (s->regs[P_MISC][0x53] & 0x80)) {
            s->regs[P_CHGR][0x42] &= ~1u;
            pmic_inputs(s);
        }
        s->watchdog_stage++;
    }
    pmic_schedule(s);
}

static void pmic_schedule(QcomPM8150USBState *s)
{
    int64_t next = INT64_MAX, wd = watchdog_deadline(s);
#define NEXT(t) do { if ((t) >= 0) { next = MIN(next, (t)); } } while (0)
    for (unsigned i = 0; i < 3; i++) {
        NEXT(s->adc_deadline[i]);
    }
    NEXT(s->pd_deadline);
    NEXT(s->apsd_deadline);
    NEXT(s->aicl_deadline);
    NEXT(wd);
#undef NEXT
    if (next == INT64_MAX) {
        timer_del(s->timer);
    } else {
        timer_mod_ns(s->timer, next);
    }
}

static void pmic_write_byte(QcomPM8150USBState *s, unsigned index,
                            unsigned reg, uint8_t val)
{
    PMICIRQ *p = &s->irq[index];
    uint8_t mask = qcom_pm8150_usb_peripherals[index].irq_mask;
    int slot = adc_slot(index);
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);

    if (reg >= 0x11 && reg <= 0x16) {
        val &= mask;
        switch (reg) {
        case 0x11: p->type = val; break;
        case 0x12: p->high = val; break;
        case 0x13: p->low = val; break;
        case 0x14: p->latched &= ~val; break;
        case 0x15: p->enabled |= val; break;
        case 0x16: p->enabled &= ~val; break;
        }
        pmic_irq_update(s, index);
        return;
    }
    if (index == P_RTC) {
        now = qemu_clock_get_ns(s->rtc_clock_type);
        if (reg == 0x46) {
            rtc_sync(s);
            if (!(s->regs[P_RTC][0x46] & 0x80)) {
                s->rtc_base_ns = now;
            }
            s->regs[index][reg] = val & 0x80;
        } else if (!(s->regs[P_RTC][0x46] & 0x80)) {
            s->regs[index][reg] = val;
            /* The documented programming sequence commits with byte zero. */
            if (reg == 0x40) {
                s->rtc_seconds = ldl_le_p(&s->regs[P_RTC][0x40]);
                s->rtc_base_ns = now;
            }
        }
        rtc_schedule_alarm(s);
        return;
    }
    if (index == P_ALARM) {
        if (reg == 0x48) {
            if (val & 1) {
                pmic_irq_raw(s, P_ALARM, 0);
            }
            s->regs[index][reg] = 0;
        } else {
            s->regs[index][reg] = reg == 0x46 ? val & 0x80 : val;
        }
        rtc_schedule_alarm(s);
        return;
    }
    if (slot >= 0) {
        if (reg == 0x47) {
            if ((val & 0x80) && (s->regs[index][0x46] & 0x80) &&
                s->adc_deadline[slot] < 0) {
                s->adc_channel[slot] = s->regs[index][0x44];
                s->adc_pending[slot] = 1;
                s->adc_deadline[slot] = now + s->adc_delay_ns;
                s->regs[index][8] = 2;
                s->regs[index][reg] = 0x80;
                pmic_irq_raw(s, index, 0);
            }
            return;
        }
        s->regs[index][reg] = val;
        if (reg == 0x46 && !(val & 0x80)) {
            s->adc_deadline[slot] = -1;
            s->adc_pending[slot] = 0;
            s->regs[index][8] = 0;
            s->regs[index][0x47] = 0;
            pmic_irq_raw(s, index, 0);
        }
        return;
    }
    if (index == P_PD) {
        if (reg == 0x44 && (val & 3)) {
            if (s->pd_deadline >= 0 || s->regs[P_PD][0x4b] ||
                !(s->regs[P_PD][0x46] & 1) ||
                (val & 3) == 3 || s->regs[P_PD][0x42] >= 30) {
                pmic_pulse(s, P_PD, 0x20);
                return;
            }
            s->pd_command = val;
            s->pd_tx_size = s->regs[P_PD][0x42] + 1;
            memcpy(s->pd_tx, &s->regs[P_PD][0x60], sizeof(s->pd_tx));
            s->pd_acknowledged = false;
            s->pd_deadline = now + s->command_delay_ns;
        } else if (reg == 0x44 && !val) {
            s->pd_deadline = -1;
            s->pd_command = 0;
            s->pd_acknowledged = false;
        } else if (reg == 0x46) {
            val &= 1;
            if (!val && s->pd_deadline >= 0) {
                s->pd_deadline = -1;
                s->pd_command = 0;
                s->pd_acknowledged = false;
                s->regs[P_PD][0x44] &= ~3u;
                pmic_pulse(s, P_PD, 0x20);
            }
        } else if (reg == 0x4b) {
            val &= 1;
            if (!val) {
                s->regs[P_PD][0x48] = 0;
            }
        }
        s->regs[index][reg] = val;
        return;
    }
    s->regs[index][reg] = val;
    if (index == P_USB && reg == 0x41 && (val & 1)) {
        s->regs[P_USB][7] = 0;
        s->regs[P_USB][8] = 0;
        s->apsd_deadline = now + s->command_delay_ns;
    } else if (index == P_MISC && reg == 0x44 && (val & 3)) {
        s->aicl_deadline = now + s->command_delay_ns;
    } else if (index == P_MISC && reg == 0x43 && (val & 1)) {
        s->regs[P_MISC][reg] = 0;
        s->watchdog_stage = 0;
        s->watchdog_base = (s->pins & 1) ? now : -1;
    } else if (index == P_MISC && (reg == 0x51 || reg == 0x53)) {
        s->watchdog_stage = 0;
        s->watchdog_base = (s->pins & 1) && (s->regs[P_MISC][0x51] & 2) ?
                           now : -1;
    }
}

void qcom_pm8150_usb_write(QcomPM8150USBState *s, unsigned index,
                          unsigned offset, const uint8_t *data, unsigned len)
{
    for (unsigned i = 0; i < len; i++) {
        g_assert(pmic_reg(index, offset + i, true));
        pmic_write_byte(s, index, offset + i, data[i]);
    }
    pmic_inputs(s);
    pmic_schedule(s);
}

static char *pmic_get_rx_packet(Object *obj, Error **errp)
{
    QcomPM8150USBState *s = QCOM_PM8150_USB(obj);
    GString *str = g_string_new(NULL);
    if (s->regs[P_PD][0x4b]) {
        unsigned len = MIN(30, s->regs[P_PD][0x48] + 1);
        g_string_append_printf(str, "%u:", s->regs[P_PD][0x4a] & 7);
        for (unsigned i = 0; i < len; i++) {
            g_string_append_printf(str, "%02x", s->regs[P_PD][0x80 + i]);
        }
    }
    return g_string_free(str, false);
}

static void pmic_set_rx_packet(Object *obj, const char *value, Error **errp)
{
    QcomPM8150USBState *s = QCOM_PM8150_USB(obj);
    uint8_t data[30];
    size_t len = strlen(value);
    unsigned frame;
    if (!s->test_pins || len < 6 || len > 62 || value[1] != ':' ||
        value[0] < '0' || value[0] > '4' || (len & 1)) {
        error_setg(errp, "rx-packet requires test-pins=on and frame:2..30 hex bytes");
        return;
    }
    frame = value[0] - '0';
    len = (len - 2) / 2;
    for (unsigned i = 0; i < len; i++) {
        int a = g_ascii_xdigit_value(value[2 + 2 * i]);
        int b = g_ascii_xdigit_value(value[3 + 2 * i]);
        if (a < 0 || b < 0) {
            error_setg(errp, "rx-packet contains a non-hexadecimal byte");
            return;
        }
        data[i] = (a << 4) | b;
    }
    if (!(s->regs[P_PD][0x46] & 1) ||
        !(s->regs[P_PD][0x4c] & (1u << frame))) {
        error_setg(errp, "PD receiver disabled or frame filtered");
        return;
    }
    if (s->regs[P_PD][0x4b]) {
        pmic_pulse(s, P_PD, 0x40);
        error_setg(errp, "PD receive buffer is still owned by software");
        return;
    }
    memset(&s->regs[P_PD][0x80], 0, 30);
    memcpy(&s->regs[P_PD][0x80], data, len);
    s->regs[P_PD][0x48] = len - 1;
    s->regs[P_PD][0x4a] = frame;
    s->regs[P_PD][0x4b] = 1;
    pmic_pulse(s, P_PD, 8);
    if (s->pd_deadline >= 0) {
        s->pd_deadline = -1;
        s->pd_command = 0;
        s->pd_acknowledged = false;
        s->regs[P_PD][0x44] &= ~3u;
        pmic_pulse(s, P_PD, 0x20);
    }
    pmic_schedule(s);
}

static void pmic_reset(Object *obj, ResetType type)
{
    QcomPM8150USBState *s = QCOM_PM8150_USB(obj);
    uint8_t rtc_regs[2][256];
    PMICIRQ alarm_irq;
    bool retain_rtc = s->rtc_use_qemu_time && s->rtc_initialized;

    /* AP reset does not remove power from the battery-backed RTC domain. */
    if (retain_rtc) {
        memcpy(rtc_regs, s->regs, sizeof(rtc_regs));
        alarm_irq = s->irq[P_ALARM];
    }
    timer_del(s->timer);
    timer_del(s->rtc_timer);
    memset(s->regs, 0, sizeof(s->regs));
    memset(s->irq, 0, sizeof(s->irq));
    for (unsigned i = P_CHGR; i <= P_MISC; i++) {
        s->regs[i][4] = 2;
    }
    /* The limits that a boot loader leaves; 0 unless the user names them. */
    s->regs[P_CHGR][0x61] = s->charge_current;
    s->regs[P_CHGR][0x70] = s->float_voltage;
    if (retain_rtc) {
        memcpy(s->regs, rtc_regs, sizeof(rtc_regs));
        s->irq[P_ALARM] = alarm_irq;
    } else {
        s->rtc_seconds = s->rtc_initial_seconds;
        s->rtc_base_ns = qemu_clock_get_ns(s->rtc_clock_type);
        s->regs[P_RTC][0x46] = s->rtc_use_qemu_time ? 0x80 : 0;
    }
    s->rtc_initialized = true;
    if (!retain_rtc) {
        s->alarm_deadline = -1;
    }
    s->pd_deadline = -1;
    s->apsd_deadline = -1;
    s->aicl_deadline = -1;
    s->watchdog_base = -1;
    s->watchdog_stage = 0;
    s->pd_command = 0;
    s->pd_tx_size = 0;
    s->pd_acknowledged = false;
    memset(s->pd_tx, 0, sizeof(s->pd_tx));
    memset(s->adc_channel, 0, sizeof(s->adc_channel));
    memset(s->adc_pending, 0, sizeof(s->adc_pending));
    for (unsigned i = 0; i < 3; i++) {
        unsigned index = adc_index(i);
        s->adc_deadline[i] = -1;
        stw_le_p(&s->regs[index][0x50], 0x8000);
        stw_le_p(&s->regs[index][0x52], 0x8000);
    }
    pmic_inputs(s);
    for (unsigned i = 0; i < QCOM_PM8150_USB_PERIPHERALS; i++) {
        pmic_irq_update(s, i);
    }
    rtc_resume_alarm(s, true);
}

static int pmic_pre_save(void *opaque)
{
    QcomPM8150USBState *s = opaque;

    /* Fold whole seconds before rebasing onto another host's uptime. */
    rtc_sync(s);
    s->rtc_base_vmstate_ns = s->rtc_base_ns;
    if (s->rtc_clock_type == QEMU_CLOCK_REALTIME) {
        int64_t now = qemu_clock_get_ns(QEMU_CLOCK_REALTIME);

        /* Preserve a comparison that is due but not yet dispatched. The
         * destination has a different monotonic clock origin.
         */
        if (rtc_alarm_due(s, now)) {
            timer_del(s->rtc_timer);
            rtc_alarm(s);
        }
        /* Host monotonic origins need not agree on the destination. */
        s->rtc_base_vmstate_ns += qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) - now;
    }
    return 0;
}

static int pmic_post_load(void *opaque, int version_id)
{
    QcomPM8150USBState *s = opaque;

    s->rtc_base_ns = s->rtc_base_vmstate_ns;
    if (s->rtc_clock_type == QEMU_CLOCK_REALTIME) {
        int64_t offset = qemu_clock_get_ns(QEMU_CLOCK_REALTIME) -
                         qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);

        if ((offset > 0 && s->rtc_base_ns > INT64_MAX - offset) ||
            (offset < 0 && s->rtc_base_ns < INT64_MIN - offset)) {
            return -EINVAL;
        }
        s->rtc_base_ns += offset;
    }
    if (memcmp(s->samples, s->expected_samples, sizeof(s->samples)) ||
        s->regs[P_CHGR][6] != pmic_charge_state(s, s->regs[P_CHGR][6] == 5) ||
        s->rtc_base_ns < (s->rtc_clock_type == QEMU_CLOCK_REALTIME ?
                          -NANOSECONDS_PER_SECOND : 0) ||
        s->alarm_deadline < -1 ||
        s->pd_deadline < -1 || s->apsd_deadline < -1 ||
        s->aicl_deadline < -1 || s->watchdog_base < -1 ||
        s->watchdog_stage > 3 || s->pd_tx_size > 30 ||
        (!!s->pd_command != (s->pd_deadline >= 0)) ||
        (s->pd_deadline >= 0 &&
         (((s->pd_command & 3) != 1 && (s->pd_command & 3) != 2) ||
          !(s->regs[P_PD][0x46] & 1) || !s->pd_tx_size)) ||
        (s->pd_deadline < 0 && s->pd_acknowledged) ||
        (s->regs[P_RTC][0x46] & ~0x80) ||
        (s->regs[P_ALARM][0x46] & ~0x80) ||
        s->regs[P_ALARM][0x48] ||
        s->regs[P_PD][0x4b] > 1 || s->regs[P_PD][0x46] > 1) {
        return -EINVAL;
    }
    for (unsigned i = 0; i < 3; i++) {
        unsigned index = adc_index(i);
        if (s->adc_deadline[i] < -1 || s->adc_pending[i] > 1 ||
            (s->adc_pending[i] != (s->adc_deadline[i] >= 0)) ||
            (s->adc_pending[i] &&
             (!(s->regs[index][0x46] & 0x80) || s->regs[index][8] != 2))) {
            return -EINVAL;
        }
    }
    for (unsigned i = 0; i < QCOM_PM8150_USB_PERIPHERALS; i++) {
        if (i >= P_CHGR && i <= P_MISC && s->regs[i][4] != 2) {
            return -EINVAL;
        }
        PMICIRQ *p = &s->irq[i];
        uint8_t mask = qcom_pm8150_usb_peripherals[i].irq_mask;
        if ((p->raw | p->type | p->high | p->low | p->enabled | p->latched) &
            ~mask) {
            return -EINVAL;
        }
        for (unsigned reg = 0; reg < 256; reg++) {
            if (!pmic_reg(i, reg, false) && s->regs[i][reg]) {
                return -EINVAL;
            }
        }
        pmic_irq_update(s, i);
    }
    /* V1 also carries the external pins. Older V1 senders did not populate
     * this cached bit. Derive only VBUS detection, without generating a new
     * attach/VBUS edge or changing any other migrated register/IRQ state.
     */
    s->regs[P_TYPEC][0xa] = ((s->pins & 1) || (s->regs[P_DCDC][0x40] & 1)) ?
        TYPEC_SM_VBUS_VSAFE5V : TYPEC_SM_VBUS_VSAFE0V;
    s->regs[P_TYPEC][0xb] =
        (s->regs[P_TYPEC][0xb] & ~TYPEC_VBUS_DETECT) |
        ((s->pins & 1) ? TYPEC_VBUS_DETECT : 0);
    qemu_set_irq(s->usb_state[0], s->pins & 1);
    qemu_set_irq(s->usb_state[1], (s->pins & 6) == 6 &&
                 !(s->regs[P_TYPEC][0x44] & 1));
    rtc_resume_alarm(s, s->rtc_clock_type != QEMU_CLOCK_REALTIME);
    pmic_schedule(s);
    return 0;
}

static const VMStateDescription vmstate_pmic_irq = {
    .name = TYPE_QCOM_PM8150_USB "/irq",
    .version_id = 1, .minimum_version_id = 1,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT8(raw, PMICIRQ), VMSTATE_UINT8(type, PMICIRQ),
        VMSTATE_UINT8(high, PMICIRQ), VMSTATE_UINT8(low, PMICIRQ),
        VMSTATE_UINT8(enabled, PMICIRQ), VMSTATE_UINT8(latched, PMICIRQ),
        VMSTATE_END_OF_LIST()
    },
};

static bool pmic_limits_needed(void *opaque)
{
    QcomPM8150USBState *s = opaque;

    return s->charge_current || s->float_voltage;
}

static const VMStateDescription vmstate_pmic_limits = {
    .name = TYPE_QCOM_PM8150_USB "/limits",
    .version_id = 1, .minimum_version_id = 1,
    .needed = pmic_limits_needed,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT8_EQUAL(charge_current, QcomPM8150USBState),
        VMSTATE_UINT8_EQUAL(float_voltage, QcomPM8150USBState),
        VMSTATE_END_OF_LIST()
    }
};

static const VMStateDescription vmstate_pmic = {
    .name = TYPE_QCOM_PM8150_USB,
    .version_id = 1, .minimum_version_id = 1,
    .pre_save = pmic_pre_save,
    .post_load = pmic_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(rtc_epoch, QcomPM8150USBState),
        VMSTATE_UINT64_EQUAL(command_delay_ns, QcomPM8150USBState),
        VMSTATE_UINT64_EQUAL(adc_delay_ns, QcomPM8150USBState),
        VMSTATE_UINT32_EQUAL(profile_key, QcomPM8150USBState),
        VMSTATE_UINT8_EQUAL(bc12_result, QcomPM8150USBState),
        VMSTATE_UINT16_2DARRAY(samples, QcomPM8150USBState, 3, 256),
        VMSTATE_UINT8_2DARRAY(regs, QcomPM8150USBState,
                             QCOM_PM8150_USB_PERIPHERALS, 256),
        VMSTATE_STRUCT_ARRAY(irq, QcomPM8150USBState,
            QCOM_PM8150_USB_PERIPHERALS, 1, vmstate_pmic_irq, PMICIRQ),
        VMSTATE_UINT32(rtc_seconds, QcomPM8150USBState),
        VMSTATE_INT64(rtc_base_vmstate_ns, QcomPM8150USBState),
        VMSTATE_INT64(alarm_deadline, QcomPM8150USBState),
        VMSTATE_INT64_ARRAY(adc_deadline, QcomPM8150USBState, 3),
        VMSTATE_INT64(pd_deadline, QcomPM8150USBState),
        VMSTATE_INT64(apsd_deadline, QcomPM8150USBState),
        VMSTATE_INT64(aicl_deadline, QcomPM8150USBState),
        VMSTATE_INT64(watchdog_base, QcomPM8150USBState),
        VMSTATE_UINT8_ARRAY(adc_channel, QcomPM8150USBState, 3),
        VMSTATE_UINT8_ARRAY(adc_pending, QcomPM8150USBState, 3),
        VMSTATE_UINT8(pd_command, QcomPM8150USBState),
        VMSTATE_UINT8(pd_tx_size, QcomPM8150USBState),
        VMSTATE_UINT8_ARRAY(pd_tx, QcomPM8150USBState, 30),
        VMSTATE_UINT8(pins, QcomPM8150USBState),
        VMSTATE_UINT8(watchdog_stage, QcomPM8150USBState),
        VMSTATE_BOOL(pd_acknowledged, QcomPM8150USBState),
        VMSTATE_BOOL(pulse_skip, QcomPM8150USBState),
        VMSTATE_TIMER_PTR(timer, QcomPM8150USBState),
        VMSTATE_END_OF_LIST()
    },
    .subsections = (const VMStateDescription * const []) {
        &vmstate_pmic_limits, NULL
    },
};

static const Property pmic_properties[] = {
    DEFINE_PROP_UINT32("rtc-epoch", QcomPM8150USBState, rtc_epoch, 0),
    DEFINE_PROP_BOOL("rtc-use-qemu-time", QcomPM8150USBState,
                     rtc_use_qemu_time, false),
    DEFINE_PROP_UINT64("command-delay-ns", QcomPM8150USBState,
                       command_delay_ns, 100000),
    DEFINE_PROP_UINT64("adc-delay-ns", QcomPM8150USBState, adc_delay_ns, 100000),
    DEFINE_PROP_BOOL("test-pins", QcomPM8150USBState, test_pins, false),
    DEFINE_PROP_UINT8("bc12-result", QcomPM8150USBState, bc12_result, 0),
    DEFINE_PROP_UINT8("charge-current", QcomPM8150USBState, charge_current, 0),
    DEFINE_PROP_UINT8("float-voltage", QcomPM8150USBState, float_voltage, 0),
    DEFINE_PROP_STRING("adc-samples", QcomPM8150USBState, sample_spec),
};

static void pmic_realize(DeviceState *dev, Error **errp)
{
    QcomPM8150USBState *s = QCOM_PM8150_USB(dev);
    if (!s->command_delay_ns || s->command_delay_ns > 10000000 ||
        !s->adc_delay_ns || s->adc_delay_ns > 10000000 ||
        (s->bc12_result & ~0x7f) ||
        (s->bc12_result && !s->test_pins)) {
        error_setg(errp, "PMIC delays must be 1..10000000 ns; "
                         "BC1.2 result requires test-pins=on");
        return;
    }
    for (unsigned slot = 0; slot < 3; slot++) {
        for (unsigned ch = 0; ch < 256; ch++) {
            s->samples[slot][ch] = 0x8000;
        }
    }
    if (s->sample_spec && *s->sample_spec) {
        g_auto(GStrv) entries = g_strsplit(s->sample_spec, ",", -1);
        bool used[3][256] = { false };
        for (unsigned n = 0; entries[n]; n++) {
            unsigned sid, channel, value;
            char trailing;
            if (sscanf(entries[n], "%x:%x:%x%c",
                       &sid, &channel, &value, &trailing) != 3 ||
                (sid != 0 && sid != 2 && sid != 4) || channel > 255 ||
                value > 65535) {
                error_setg(errp, "adc-samples expects unique hex SID:channel:code");
                return;
            }
            unsigned slot = sid == 2 ? 0 : sid == 0 ? 1 : 2;
            if (used[slot][channel]) {
                error_setg(errp, "duplicate ADC sample");
                return;
            }
            used[slot][channel] = true;
            s->samples[slot][channel] = value;
        }
    }
    s->rtc_clock_type = s->rtc_use_qemu_time ? rtc_clock : QEMU_CLOCK_VIRTUAL;
    s->rtc_initial_seconds = s->rtc_epoch;
    if (s->rtc_use_qemu_time) {
        struct tm tm;
        int64_t initial;

        if (s->rtc_epoch) {
            error_setg(errp, "rtc-epoch conflicts with rtc-use-qemu-time=on");
            return;
        }
        qemu_get_timedate(&tm, 0);
        initial = mktimegm(&tm);
        if (initial < 0 || initial > UINT32_MAX) {
            error_setg(errp, "PM8150 RTC base must fit unsigned 32-bit seconds");
            return;
        }
        s->rtc_initial_seconds = initial;
    }
    s->rtc_timer = timer_new_ns(s->rtc_clock_type, rtc_alarm, s);
    s->profile_key = 0x81500000u | s->test_pins |
                     (s->rtc_use_qemu_time ? 2u | (s->rtc_clock_type << 2) : 0);
    memcpy(s->expected_samples, s->samples, sizeof(s->samples));
    if (s->test_pins) {
        qdev_init_gpio_in_named(dev, pmic_test_pin, "pins", 8);
        qdev_init_gpio_in_named(dev, pmic_termination_event,
                                "charge-terminated", 1);
        qdev_init_gpio_in_named(dev, pmic_pulse_skip_pin, "pulse-skip", 1);
    }
    /* This non-bus child is not in the machine's SysBus reset traversal. */
    pmic_reset(OBJECT(dev), RESET_TYPE_COLD);
}

static void pmic_init(Object *obj)
{
    QcomPM8150USBState *s = QCOM_PM8150_USB(obj);
    s->timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, pmic_timer, s);
    qdev_init_gpio_out_named(DEVICE(obj), s->irqs, "irq",
                             QCOM_PM8150_USB_IRQS);
    qdev_init_gpio_out_named(DEVICE(obj), s->usb_state, "usb-state", 2);
    object_property_add_str(obj, "rx-packet", pmic_get_rx_packet,
                            pmic_set_rx_packet);
}

static void pmic_finalize(Object *obj)
{
    QcomPM8150USBState *s = QCOM_PM8150_USB(obj);

    timer_free(s->timer);
    if (s->rtc_timer) {
        timer_free(s->rtc_timer);
    }
}

static void pmic_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);
    ResettableClass *rc = RESETTABLE_CLASS(klass);
    dc->desc = "PM8150 RTC and PM8150B USB digital reference peripherals";
    dc->realize = pmic_realize;
    dc->vmsd = &vmstate_pmic;
    device_class_set_props(dc, pmic_properties);
    rc->phases.hold = pmic_reset;
}

static const TypeInfo pmic_type = {
    .name = TYPE_QCOM_PM8150_USB,
    .parent = TYPE_DEVICE,
    .instance_size = sizeof(QcomPM8150USBState),
    .instance_init = pmic_init,
    .instance_finalize = pmic_finalize,
    .class_init = pmic_class_init,
};

static void pmic_register_types(void)
{
    type_register_static(&pmic_type);
}
type_init(pmic_register_types)
