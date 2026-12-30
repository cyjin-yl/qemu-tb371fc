/*
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * Explicit SPMI PMIC5 ADC5 (qcom,spmi-adc5, vadc@3100) digital/calibration
 * reference model for Lenovo TB371FC (PM8150 SID 0, PM8150B SID 2 + 0x237
 * calibration control, PM8150L SID 4).
 *
 * Register contract aligns with mainline Linux 6.12
 * drivers/iio/adc/qcom-spmi-adc5.c and drivers/iio/adc/qcom-vadc-common.c,
 * scoped to the read-only TB371FC DeviceTree channel inventory.
 *
 * All returned 16-bit codes are deterministic synthetic-reference values for
 * software calibration and thermal/IIO driver contract verification; they are
 * NOT physical silicon voltage, current or temperature measurements.
 */
#include "qemu/osdep.h"
#include "hw/misc/qcom-spmi-adc5.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/resettable.h"
#include "migration/vmstate.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "qemu/bswap.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "qemu/timer.h"

enum {
    ADC5_P_PM8150B = 0, /* PPID 0x231, APID 16, SID 2 */
    ADC5_P_CAL_B   = 1, /* PPID 0x237, APID 17, SID 2 cal control */
    ADC5_P_PM8150  = 2, /* PPID 0x031, APID 18, SID 0 */
    ADC5_P_PM8150L = 3, /* PPID 0x431, APID 19, SID 4 */
};

enum {
    ADC5_SLOT_PM8150B = 0,
    ADC5_SLOT_PM8150  = 1,
    ADC5_SLOT_PM8150L = 2,
};

#define ADC5_USR_REVISION1        0x00
#define ADC5_USR_REVISION2        0x01
#define ADC5_PERPH_TYPE           0x04
#define ADC5_PERPH_SUBTYPE        0x05
#define ADC5_USR_STATUS1          0x08
#define ADC5_USR_STATUS1_EOC      0x01u
#define ADC5_USR_STATUS1_REQ_STS  0x02u
#define ADC5_USR_STATUS2          0x09
#define ADC5_USR_STATUS2_BUSY_SEQ 0x20u
#define ADC5_USR_IBAT_MEAS        0x0f

#define ADC5_INT_RT_STS           0x10
#define ADC5_INT_SET_TYPE         0x11
#define ADC5_INT_POL_HIGH         0x12
#define ADC5_INT_POL_LOW          0x13
#define ADC5_INT_LATCHED_CLR      0x14
#define ADC5_INT_EN_SET           0x15
#define ADC5_INT_EN_CLR           0x16
#define ADC5_INT_LATCHED_STS      0x18
#define ADC5_INT_PENDING_STS      0x19

#define ADC5_USR_DIG_PARAM        0x42
#define ADC5_USR_FAST_AVG_CTL     0x43
#define ADC5_USR_CH_SEL_CTL       0x44
#define ADC5_USR_DELAY_CTL        0x45
#define ADC5_USR_EN_CTL1          0x46
#define ADC5_USR_EN_CTL1_EN       0x80u
#define ADC5_USR_CONV_REQ         0x47
#define ADC5_USR_CONV_REQ_REQ     0x80u
#define ADC5_USR_DATA0            0x50
#define ADC5_USR_DATA1            0x51
#define ADC5_USR_IBAT_DATA0       0x52
#define ADC5_USR_IBAT_DATA1       0x53
#define ADC5_USR_DATA_CHECK       0x8000u

#define ADC5_DIG_REV_MINOR        0x03u
#define ADC5_DIG_REV_MAJOR        0x05u
#define ADC5_TYPE_ADC             0x08u
#define ADC5_SUBTYPE_ADC5_USR     0x09u
#define ADC5_SUBTYPE_ADC5_CAL     0x0au

/*
 * Deterministic synthetic-reference 16-bit codes under ADC5 full-scale
 * 0x70e4 = 1,875,000 uV (qcom-vadc-common.c). Never claimed as silicon capture.
 */
#define ADC5_CODE_ZERO            0x0000u /* 0 uV (REF_GND / unattached rail) */
#define ADC5_CODE_1P25VREF        0x4b43u /* 1,250,021 uV (~1.250 V ref) */
#define ADC5_CODE_VREF_VADC       0x70e4u /* 1,875,000 uV (1.875 V 1:1 ref) */
#define ADC5_CODE_VREF_DIV3       0x25a1u /* 1,874,934 uV (1.875 V 1:3 ref) */
#define ADC5_CODE_DIE_TEMP        0x24bfu /* 610,315 uV -> 32,007 mdegC */
#define ADC5_CODE_THERM_25C       0x3872u /* 937,500 uV -> 25,000 mdegC (100K_PU) */
#define ADC5_CODE_CHG_TEMP_30C    0x53b1u /* 1,390,030 uV -> 29,993 mdegC */
#define ADC5_CODE_SMB1390_THERM   0x5399u /* 1,388,473 uV nominal SMB therm */
#define ADC5_CODE_VPH_PWR_3P8V    0x4c44u /* 3,800,085 uV (1:3 VPH_PWR) */
#define ADC5_CODE_VCOIN_3P0V      0x3c35u /* 2,999,934 uV (1:3 VCOIN) */

/* Measured live EE0 conversions from the clean-room handoff slice. */
#define ADC5_CAPTURED_CODE_DIE_TEMP 0x251fu /* 9,503 raw */
#define ADC5_CAPTURED_CODE_VPH_PWR  0x5018u /* 20,504 raw */

typedef struct Adc5ChannelEntry {
    uint8_t channel;
    uint16_t code;
} Adc5ChannelEntry;

/* PM8150B (SID 2, PPID 0x231): TB371FC DT channels + standard VREF channels. */
static const Adc5ChannelEntry adc5_pm8150b_channels[] = {
    { 0x00, ADC5_CODE_ZERO },          /* ref_gnd */
    { 0x01, ADC5_CODE_1P25VREF },      /* vref_1p25 */
    { 0x02, ADC5_CODE_VREF_VADC },     /* vref_vadc */
    { 0x06, ADC5_CODE_DIE_TEMP },      /* die_temp (pm8150b-thermal) */
    { 0x07, ADC5_CODE_ZERO },          /* usb_in_i_uv */
    { 0x08, ADC5_CODE_ZERO },          /* usb_in_v_div_16 */
    { 0x09, ADC5_CODE_CHG_TEMP_30C },  /* chg_temp */
    { 0x0e, ADC5_CODE_SMB1390_THERM }, /* smb1390_therm */
    { 0x1e, ADC5_CODE_ZERO },          /* chg_mid */
    { 0x4b, ADC5_CODE_THERM_25C },     /* bat_id (100K_PU) */
    { 0x4e, ADC5_CODE_THERM_25C },     /* smb1355_therm (100K_PU) */
    { 0x4f, ADC5_CODE_THERM_25C },     /* conn_therm (100K_PU) */
    { 0x82, ADC5_CODE_VREF_DIV3 },     /* vref_vadc_div_3 */
    { 0x83, ADC5_CODE_VPH_PWR_3P8V },  /* vph_pwr */
    { 0x99, ADC5_CODE_ZERO },          /* chg_sbux */
};

/* PM8150 (SID 0, PPID 0x031): TB371FC DT channels + standard VREF channels. */
static const Adc5ChannelEntry adc5_pm8150_channels[] = {
    { 0x00, ADC5_CODE_ZERO },          /* ref_gnd */
    { 0x01, ADC5_CODE_1P25VREF },      /* vref_1p25 */
    { 0x02, ADC5_CODE_VREF_VADC },     /* vref_vadc */
    { 0x06, ADC5_CODE_DIE_TEMP },      /* die_temp (pm8150-thermal) */
    { 0x4c, ADC5_CODE_THERM_25C },     /* xo_therm (100K_PU) */
    { 0x4d, ADC5_CODE_THERM_25C },     /* skin_therm (100K_PU) */
    { 0x4e, ADC5_CODE_THERM_25C },     /* pa_therm1 (100K_PU) */
    { 0x82, ADC5_CODE_VREF_DIV3 },     /* vref_vadc_div_3 */
    { 0x83, ADC5_CODE_VPH_PWR_3P8V },  /* vph_pwr */
    { 0x85, ADC5_CODE_VCOIN_3P0V },    /* vcoin */
};

/* PM8150L (SID 4, PPID 0x431): TB371FC DT channels + standard VREF channels. */
static const Adc5ChannelEntry adc5_pm8150l_channels[] = {
    { 0x00, ADC5_CODE_ZERO },          /* ref_gnd */
    { 0x01, ADC5_CODE_1P25VREF },      /* vref_1p25 */
    { 0x02, ADC5_CODE_VREF_VADC },     /* vref_vadc */
    { 0x06, ADC5_CODE_DIE_TEMP },      /* die_temp (pm8150l-thermal) */
    { 0x4d, ADC5_CODE_THERM_25C },     /* camera_flash_therm (100K_PU) */
    { 0x4e, ADC5_CODE_THERM_25C },     /* skin_msm_therm (100K_PU) */
    { 0x4f, ADC5_CODE_THERM_25C },     /* pa_therm2 (100K_PU) */
    { 0x82, ADC5_CODE_VREF_DIV3 },     /* vref_vadc_div_3 */
    { 0x83, ADC5_CODE_VPH_PWR_3P8V },  /* vph_pwr */
};

typedef struct Adc5PeripheralIrq {
    uint8_t raw;
    uint8_t type;
    uint8_t high;
    uint8_t low;
    uint8_t enabled;
    uint8_t latched;
} Adc5PeripheralIrq;

struct QcomSpmiAdc5State {
    DeviceState parent_obj;
    qemu_irq irqs[QCOM_SPMI_ADC5_IRQS];
    QEMUTimer *timer;
    uint32_t profile_id;
    bool captured_slice_reference;
    uint64_t adc_delay_ns;
    Adc5PeripheralIrq irq[QCOM_SPMI_ADC5_PERIPHERALS];
    uint8_t regs[QCOM_SPMI_ADC5_PERIPHERALS][256];
    int64_t adc_deadline[QCOM_SPMI_ADC5_SLOTS];
    uint8_t adc_channel[QCOM_SPMI_ADC5_SLOTS];
    uint8_t adc_pending[QCOM_SPMI_ADC5_SLOTS];
    uint32_t conv_count[QCOM_SPMI_ADC5_SLOTS];
};

static int adc5_slot_from_index(unsigned index)
{
    switch (index) {
    case ADC5_P_PM8150B:
        return ADC5_SLOT_PM8150B;
    case ADC5_P_PM8150:
        return ADC5_SLOT_PM8150;
    case ADC5_P_PM8150L:
        return ADC5_SLOT_PM8150L;
    default:
        return -1;
    }
}

static unsigned adc5_index_from_slot(unsigned slot)
{
    static const unsigned indices[QCOM_SPMI_ADC5_SLOTS] = {
        ADC5_P_PM8150B,
        ADC5_P_PM8150,
        ADC5_P_PM8150L,
    };
    g_assert(slot < QCOM_SPMI_ADC5_SLOTS);
    return indices[slot];
}

static uint8_t adc5_irq_mask(unsigned index)
{
    return index == ADC5_P_CAL_B ? 0u : 0x01u;
}

static bool adc5_channel_lookup(const QcomSpmiAdc5State *s, unsigned slot,
                                uint8_t channel, uint16_t *code)
{
    const Adc5ChannelEntry *table = NULL;
    size_t count = 0;

    switch (slot) {
    case ADC5_SLOT_PM8150B:
        table = adc5_pm8150b_channels;
        count = ARRAY_SIZE(adc5_pm8150b_channels);
        break;
    case ADC5_SLOT_PM8150:
        table = adc5_pm8150_channels;
        count = ARRAY_SIZE(adc5_pm8150_channels);
        break;
    case ADC5_SLOT_PM8150L:
        table = adc5_pm8150l_channels;
        count = ARRAY_SIZE(adc5_pm8150l_channels);
        break;
    default:
        return false;
    }

    for (size_t i = 0; i < count; i++) {
        if (table[i].channel == channel) {
            if (code) {
                if (s->captured_slice_reference && channel == 0x06) {
                    *code = ADC5_CAPTURED_CODE_DIE_TEMP;
                } else if (s->captured_slice_reference &&
                           channel == 0x83) {
                    *code = ADC5_CAPTURED_CODE_VPH_PWR;
                } else {
                    *code = table[i].code;
                }
            }
            return true;
        }
    }
    return false;
}

static void adc5_irq_update(QcomSpmiAdc5State *s, unsigned index)
{
    Adc5PeripheralIrq *p = &s->irq[index];
    uint8_t mask = adc5_irq_mask(index);

    p->latched |= ~p->type & ((p->raw & p->high) | (~p->raw & p->low)) & mask;
    for (unsigned bit = 0; bit < 8; bit++) {
        qemu_set_irq(s->irqs[index * 8 + bit],
                     (p->latched & p->enabled & mask) >> bit & 1);
    }
}

static void adc5_irq_raw(QcomSpmiAdc5State *s, unsigned index, uint8_t raw)
{
    Adc5PeripheralIrq *p = &s->irq[index];
    uint8_t mask = adc5_irq_mask(index);
    uint8_t next = raw & mask;
    uint8_t rising = ~p->raw & next;
    uint8_t falling = p->raw & ~next;

    p->raw = next;
    p->latched |= p->type & ((rising & p->high) | (falling & p->low));
    adc5_irq_update(s, index);
}

static void adc5_schedule(QcomSpmiAdc5State *s)
{
    int64_t next = INT64_MAX;

    for (unsigned slot = 0; slot < QCOM_SPMI_ADC5_SLOTS; slot++) {
        if (s->adc_pending[slot] && s->adc_deadline[slot] >= 0) {
            next = MIN(next, s->adc_deadline[slot]);
        }
    }
    if (next == INT64_MAX) {
        timer_del(s->timer);
    } else {
        timer_mod_ns(s->timer, next);
    }
}

static void adc5_complete_slot(QcomSpmiAdc5State *s, unsigned slot)
{
    unsigned index = adc5_index_from_slot(slot);
    uint16_t code = ADC5_USR_DATA_CHECK;
    bool ok = adc5_channel_lookup(s, slot, s->adc_channel[slot], &code);

    g_assert(ok);
    s->adc_pending[slot] = 0;
    s->adc_deadline[slot] = -1;
    s->regs[index][ADC5_USR_STATUS1] = ADC5_USR_STATUS1_EOC;
    s->regs[index][ADC5_USR_STATUS2] = 0;
    s->regs[index][ADC5_USR_CONV_REQ] = 0;
    stw_le_p(&s->regs[index][ADC5_USR_DATA0], code);
    s->conv_count[slot]++;
    adc5_irq_raw(s, index, 1);
}

static void adc5_settle_due(QcomSpmiAdc5State *s)
{
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    bool changed = false;

    for (unsigned slot = 0; slot < QCOM_SPMI_ADC5_SLOTS; slot++) {
        if (s->adc_pending[slot] && s->adc_deadline[slot] >= 0 &&
            s->adc_deadline[slot] <= now) {
            adc5_complete_slot(s, slot);
            changed = true;
        }
    }
    if (changed) {
        adc5_schedule(s);
    }
}

static void adc5_timer(void *opaque)
{
    QcomSpmiAdc5State *s = opaque;

    adc5_settle_due(s);
    adc5_schedule(s);
}

static bool adc5_reg_field_valid(const QcomSpmiAdc5State *s, unsigned index,
                                 unsigned reg, uint8_t val)
{
    int slot = adc5_slot_from_index(index);
    uint8_t mask = adc5_irq_mask(index);

    if (index == ADC5_P_CAL_B) {
        return reg == 0x44 && !(val & ~0x80u);
    }
    if (slot < 0) {
        return false;
    }
    if (reg >= ADC5_INT_SET_TYPE && reg <= ADC5_INT_EN_CLR) {
        return !(val & ~mask);
    }
    switch (reg) {
    case ADC5_USR_DIG_PARAM:
        return !(val & ~0x7cu) &&
               (((val >> 4) & 0x3u) <= 2u) &&
               (((val >> 2) & 0x3u) <= 2u);
    case ADC5_USR_FAST_AVG_CTL:
        return !(val & 0x78u) && ((val & 0x7u) <= 4u);
    case ADC5_USR_CH_SEL_CTL:
        return adc5_channel_lookup(s, (unsigned)slot, val, NULL);
    case ADC5_USR_DELAY_CTL:
        return !(val & ~0x0fu);
    case ADC5_USR_EN_CTL1:
        return !(val & ~ADC5_USR_EN_CTL1_EN);
    case ADC5_USR_CONV_REQ:
        return !(val & ~ADC5_USR_CONV_REQ_REQ);
    default:
        return false;
    }
}

bool qcom_spmi_adc5_read(QcomSpmiAdc5State *s, unsigned index,
                         unsigned offset, uint8_t *value)
{
    Adc5PeripheralIrq *p;

    if (index >= QCOM_SPMI_ADC5_PERIPHERALS || offset >= 256) {
        return false;
    }
    if (index == ADC5_P_CAL_B) {
        switch (offset) {
        case ADC5_USR_REVISION1:
            *value = 0x00;
            return true;
        case ADC5_USR_REVISION2:
            *value = 0x01;
            return true;
        case ADC5_PERPH_TYPE:
            *value = ADC5_TYPE_ADC;
            return true;
        case ADC5_PERPH_SUBTYPE:
            *value = ADC5_SUBTYPE_ADC5_CAL;
            return true;
        case 0x44:
            *value = s->regs[index][0x44];
            return true;
        default:
            return false;
        }
    }

    switch (offset) {
    case ADC5_USR_STATUS1:
    case ADC5_USR_STATUS2:
    case ADC5_INT_RT_STS:
    case ADC5_INT_LATCHED_STS:
    case ADC5_INT_PENDING_STS:
    case ADC5_USR_CONV_REQ:
    case ADC5_USR_DATA0:
    case ADC5_USR_DATA1:
        adc5_settle_due(s);
        break;
    default:
        break;
    }

    p = &s->irq[index];
    switch (offset) {
    case ADC5_USR_REVISION1:
        if (s->captured_slice_reference) {
            *value = index == ADC5_P_PM8150B ? 0x00 : 0x01;
        } else {
            *value = ADC5_DIG_REV_MINOR;
        }
        return true;
    case ADC5_USR_REVISION2:
        if (s->captured_slice_reference) {
            *value = index == ADC5_P_PM8150B ? 0x01 : 0x02;
        } else {
            *value = ADC5_DIG_REV_MAJOR;
        }
        return true;
    case ADC5_PERPH_TYPE:
        *value = ADC5_TYPE_ADC;
        return true;
    case ADC5_PERPH_SUBTYPE:
        if (s->captured_slice_reference) {
            *value = index == ADC5_P_PM8150B ? 0x28 : 0x30;
        } else {
            *value = ADC5_SUBTYPE_ADC5_USR;
        }
        return true;
    case ADC5_USR_STATUS1:
    case ADC5_USR_STATUS2:
    case ADC5_USR_DIG_PARAM:
    case ADC5_USR_FAST_AVG_CTL:
    case ADC5_USR_CH_SEL_CTL:
    case ADC5_USR_DELAY_CTL:
    case ADC5_USR_EN_CTL1:
    case ADC5_USR_CONV_REQ:
    case ADC5_USR_DATA0:
    case ADC5_USR_DATA1:
    case ADC5_USR_IBAT_DATA0:
    case ADC5_USR_IBAT_DATA1:
        *value = s->regs[index][offset];
        return true;
    case ADC5_USR_IBAT_MEAS:
        *value = 0x00;
        return true;
    case ADC5_INT_RT_STS:
        *value = p->raw;
        return true;
    case ADC5_INT_SET_TYPE:
        *value = p->type;
        return true;
    case ADC5_INT_POL_HIGH:
        *value = p->high;
        return true;
    case ADC5_INT_POL_LOW:
        *value = p->low;
        return true;
    case ADC5_INT_LATCHED_CLR:
        *value = 0x00;
        return true;
    case ADC5_INT_EN_SET:
    case ADC5_INT_EN_CLR:
        *value = p->enabled;
        return true;
    case ADC5_INT_LATCHED_STS:
        *value = p->latched;
        return true;
    case ADC5_INT_PENDING_STS:
        *value = p->latched & p->enabled;
        return true;
    default:
        return false;
    }
}

bool qcom_spmi_adc5_can_write(QcomSpmiAdc5State *s, unsigned index,
                              unsigned offset, const uint8_t *data,
                              unsigned length)
{
    int slot = adc5_slot_from_index(index);
    uint8_t eff_ch;
    uint8_t eff_en;

    if (index >= QCOM_SPMI_ADC5_PERIPHERALS || !length || length > 8 ||
        offset >= 256 || length > 256 - offset) {
        return false;
    }
    if (index == ADC5_P_CAL_B) {
        return length == 1 && adc5_reg_field_valid(s, index, offset, data[0]);
    }
    if (slot < 0) {
        return false;
    }

    eff_ch = s->regs[index][ADC5_USR_CH_SEL_CTL];
    eff_en = s->regs[index][ADC5_USR_EN_CTL1];
    for (unsigned i = 0; i < length; i++) {
        unsigned reg = offset + i;
        uint8_t val = data[i];

        if (!adc5_reg_field_valid(s, index, reg, val)) {
            qemu_log_mask(LOG_UNIMP, TYPE_QCOM_SPMI_ADC5
                          ": rejected write index %u reg 0x%02x val 0x%02x\n",
                          index, reg, val);
            return false;
        }
        if (reg == ADC5_USR_CH_SEL_CTL) {
            eff_ch = val;
        } else if (reg == ADC5_USR_EN_CTL1) {
            eff_en = val;
        } else if (reg == ADC5_USR_CONV_REQ && (val & ADC5_USR_CONV_REQ_REQ) &&
                   (eff_en & ADC5_USR_EN_CTL1_EN) &&
                   !adc5_channel_lookup(s, (unsigned)slot, eff_ch, NULL)) {
            return false;
        }
    }
    return true;
}

void qcom_spmi_adc5_write(QcomSpmiAdc5State *s, unsigned index,
                          unsigned offset, const uint8_t *data,
                          unsigned length)
{
    Adc5PeripheralIrq *p = &s->irq[index];
    int slot = adc5_slot_from_index(index);
    int64_t now;

    adc5_settle_due(s);
    g_assert(qcom_spmi_adc5_can_write(s, index, offset, data, length));
    if (index == ADC5_P_CAL_B) {
        s->regs[index][0x44] = data[0];
        return;
    }

    now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    for (unsigned i = 0; i < length; i++) {
        unsigned reg = offset + i;
        uint8_t val = data[i];

        if (reg >= ADC5_INT_SET_TYPE && reg <= ADC5_INT_EN_CLR) {
            switch (reg) {
            case ADC5_INT_SET_TYPE:
                p->type = val;
                break;
            case ADC5_INT_POL_HIGH:
                p->high = val;
                break;
            case ADC5_INT_POL_LOW:
                p->low = val;
                break;
            case ADC5_INT_LATCHED_CLR:
                p->latched &= ~val;
                break;
            case ADC5_INT_EN_SET:
                p->enabled |= val;
                break;
            case ADC5_INT_EN_CLR:
                p->enabled &= ~val;
                break;
            default:
                g_assert_not_reached();
            }
            adc5_irq_update(s, index);
            continue;
        }

        if (reg == ADC5_USR_CONV_REQ) {
            if ((val & ADC5_USR_CONV_REQ_REQ) &&
                (s->regs[index][ADC5_USR_EN_CTL1] & ADC5_USR_EN_CTL1_EN) &&
                !s->adc_pending[slot]) {
                s->adc_channel[slot] = s->regs[index][ADC5_USR_CH_SEL_CTL];
                s->adc_pending[slot] = 1;
                s->adc_deadline[slot] = now + (int64_t)s->adc_delay_ns;
                s->regs[index][ADC5_USR_STATUS1] = ADC5_USR_STATUS1_REQ_STS;
                s->regs[index][ADC5_USR_STATUS2] = ADC5_USR_STATUS2_BUSY_SEQ;
                s->regs[index][ADC5_USR_CONV_REQ] = ADC5_USR_CONV_REQ_REQ;
                adc5_irq_raw(s, index, 0);
            }
            continue;
        }

        s->regs[index][reg] = val;
        if (reg == ADC5_USR_EN_CTL1 && !(val & ADC5_USR_EN_CTL1_EN)) {
            s->adc_pending[slot] = 0;
            s->adc_deadline[slot] = -1;
            s->regs[index][ADC5_USR_STATUS1] = 0;
            s->regs[index][ADC5_USR_STATUS2] = 0;
            s->regs[index][ADC5_USR_CONV_REQ] = 0;
            stw_le_p(&s->regs[index][ADC5_USR_DATA0], ADC5_USR_DATA_CHECK);
            adc5_irq_raw(s, index, 0);
        }
    }
    adc5_schedule(s);
}

static void adc5_reset(Object *obj, ResetType type)
{
    QcomSpmiAdc5State *s = QCOM_SPMI_ADC5(obj);

    (void)type;
    timer_del(s->timer);
    memset(s->irq, 0, sizeof(s->irq));
    memset(s->regs, 0, sizeof(s->regs));
    memset(s->adc_channel, 0, sizeof(s->adc_channel));
    memset(s->adc_pending, 0, sizeof(s->adc_pending));
    memset(s->conv_count, 0, sizeof(s->conv_count));
    for (unsigned slot = 0; slot < QCOM_SPMI_ADC5_SLOTS; slot++) {
        unsigned index = adc5_index_from_slot(slot);

        s->adc_deadline[slot] = -1;
        stw_le_p(&s->regs[index][ADC5_USR_DATA0], ADC5_USR_DATA_CHECK);
        stw_le_p(&s->regs[index][ADC5_USR_IBAT_DATA0], ADC5_USR_DATA_CHECK);
    }
    for (unsigned i = 0; i < QCOM_SPMI_ADC5_PERIPHERALS; i++) {
        adc5_irq_update(s, i);
    }
}

static bool adc5_reg_stored_nonzero_allowed(unsigned reg)
{
    return reg == ADC5_USR_STATUS1 || reg == ADC5_USR_STATUS2 ||
           (reg >= ADC5_USR_DIG_PARAM && reg <= ADC5_USR_CONV_REQ) ||
           (reg >= ADC5_USR_DATA0 && reg <= ADC5_USR_IBAT_DATA1);
}

static int adc5_post_load(void *opaque, int version_id)
{
    QcomSpmiAdc5State *s = opaque;

    (void)version_id;
    if (s->irq[ADC5_P_CAL_B].raw || s->irq[ADC5_P_CAL_B].type ||
        s->irq[ADC5_P_CAL_B].high || s->irq[ADC5_P_CAL_B].low ||
        s->irq[ADC5_P_CAL_B].enabled || s->irq[ADC5_P_CAL_B].latched) {
        return -EINVAL;
    }
    for (unsigned r = 0; r < 256; r++) {
        if (r == 0x44) {
            if (s->regs[ADC5_P_CAL_B][r] & ~0x80u) {
                return -EINVAL;
            }
        } else if (s->regs[ADC5_P_CAL_B][r] != 0) {
            return -EINVAL;
        }
    }

    for (unsigned slot = 0; slot < QCOM_SPMI_ADC5_SLOTS; slot++) {
        unsigned index = adc5_index_from_slot(slot);
        const Adc5PeripheralIrq *p = &s->irq[index];
        const uint8_t *regs = s->regs[index];

        if ((p->raw & ~0x01u) || (p->type & ~0x01u) ||
            (p->high & ~0x01u) || (p->low & ~0x01u) ||
            (p->enabled & ~0x01u) || (p->latched & ~0x01u)) {
            return -EINVAL;
        }
        if (s->adc_pending[slot] > 1 ||
            (s->adc_pending[slot] != 0) != (s->adc_deadline[slot] >= 0) ||
            (!s->adc_pending[slot] && s->adc_deadline[slot] != -1)) {
            return -EINVAL;
        }
        if (!adc5_channel_lookup(s, slot, s->adc_channel[slot], NULL) ||
            !adc5_reg_field_valid(s, index, ADC5_USR_DIG_PARAM,
                                  regs[ADC5_USR_DIG_PARAM]) ||
            !adc5_reg_field_valid(s, index, ADC5_USR_FAST_AVG_CTL,
                                  regs[ADC5_USR_FAST_AVG_CTL]) ||
            !adc5_reg_field_valid(s, index, ADC5_USR_CH_SEL_CTL,
                                  regs[ADC5_USR_CH_SEL_CTL]) ||
            !adc5_reg_field_valid(s, index, ADC5_USR_DELAY_CTL,
                                  regs[ADC5_USR_DELAY_CTL]) ||
            !adc5_reg_field_valid(s, index, ADC5_USR_EN_CTL1,
                                  regs[ADC5_USR_EN_CTL1]) ||
            !adc5_reg_field_valid(s, index, ADC5_USR_CONV_REQ,
                                  regs[ADC5_USR_CONV_REQ])) {
            return -EINVAL;
        }
        if (lduw_le_p(&regs[ADC5_USR_IBAT_DATA0]) != ADC5_USR_DATA_CHECK) {
            return -EINVAL;
        }
        if (s->adc_pending[slot]) {
            if (!(regs[ADC5_USR_EN_CTL1] & ADC5_USR_EN_CTL1_EN) ||
                regs[ADC5_USR_STATUS1] != ADC5_USR_STATUS1_REQ_STS ||
                regs[ADC5_USR_STATUS2] != ADC5_USR_STATUS2_BUSY_SEQ ||
                regs[ADC5_USR_CONV_REQ] != ADC5_USR_CONV_REQ_REQ ||
                p->raw != 0) {
                return -EINVAL;
            }
        } else {
            if (regs[ADC5_USR_STATUS2] != 0 ||
                regs[ADC5_USR_CONV_REQ] != 0 ||
                regs[ADC5_USR_STATUS1] > ADC5_USR_STATUS1_EOC ||
                p->raw != regs[ADC5_USR_STATUS1]) {
                return -EINVAL;
            }
            if (!(regs[ADC5_USR_EN_CTL1] & ADC5_USR_EN_CTL1_EN) &&
                (regs[ADC5_USR_STATUS1] != 0 ||
                 lduw_le_p(&regs[ADC5_USR_DATA0]) != ADC5_USR_DATA_CHECK)) {
                return -EINVAL;
            }
        }
        for (unsigned r = 0; r < 256; r++) {
            if (!adc5_reg_stored_nonzero_allowed(r) && regs[r] != 0) {
                return -EINVAL;
            }
        }
    }

    adc5_schedule(s);
    for (unsigned i = 0; i < QCOM_SPMI_ADC5_PERIPHERALS; i++) {
        adc5_irq_update(s, i);
    }
    return 0;
}

static const VMStateDescription vmstate_spmi_adc5_irq = {
    .name = TYPE_QCOM_SPMI_ADC5 "/irq",
    .version_id = 1,
    .minimum_version_id = 1,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT8(raw, Adc5PeripheralIrq),
        VMSTATE_UINT8(type, Adc5PeripheralIrq),
        VMSTATE_UINT8(high, Adc5PeripheralIrq),
        VMSTATE_UINT8(low, Adc5PeripheralIrq),
        VMSTATE_UINT8(enabled, Adc5PeripheralIrq),
        VMSTATE_UINT8(latched, Adc5PeripheralIrq),
        VMSTATE_END_OF_LIST()
    },
};

static const VMStateDescription vmstate_spmi_adc5 = {
    .name = TYPE_QCOM_SPMI_ADC5,
    .version_id = 1,
    .minimum_version_id = 1,
    .post_load = adc5_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(profile_id, QcomSpmiAdc5State),
        VMSTATE_UINT64_EQUAL(adc_delay_ns, QcomSpmiAdc5State),
        VMSTATE_STRUCT_ARRAY(irq, QcomSpmiAdc5State,
                             QCOM_SPMI_ADC5_PERIPHERALS, 1,
                             vmstate_spmi_adc5_irq, Adc5PeripheralIrq),
        VMSTATE_UINT8_2DARRAY(regs, QcomSpmiAdc5State,
                              QCOM_SPMI_ADC5_PERIPHERALS, 256),
        VMSTATE_INT64_ARRAY(adc_deadline, QcomSpmiAdc5State,
                            QCOM_SPMI_ADC5_SLOTS),
        VMSTATE_UINT8_ARRAY(adc_channel, QcomSpmiAdc5State,
                            QCOM_SPMI_ADC5_SLOTS),
        VMSTATE_UINT8_ARRAY(adc_pending, QcomSpmiAdc5State,
                            QCOM_SPMI_ADC5_SLOTS),
        VMSTATE_UINT32_ARRAY(conv_count, QcomSpmiAdc5State,
                             QCOM_SPMI_ADC5_SLOTS),
        VMSTATE_TIMER_PTR(timer, QcomSpmiAdc5State),
        VMSTATE_END_OF_LIST()
    },
};

static const Property adc5_properties[] = {
    DEFINE_PROP_UINT64("adc-delay-ns", QcomSpmiAdc5State,
                       adc_delay_ns, 100000),
    DEFINE_PROP_BOOL("captured-slice-reference", QcomSpmiAdc5State,
                     captured_slice_reference, false),
};

static void adc5_get_profile_id(Object *obj, Visitor *v, const char *name,
                                void *opaque, Error **errp)
{
    uint32_t value = QCOM_SPMI_ADC5(obj)->profile_id;

    (void)opaque;
    visit_type_uint32(v, name, &value, errp);
}

static bool adc5_get_synthetic_bool(Object *obj, Error **errp)
{
    (void)errp;
    return !QCOM_SPMI_ADC5(obj)->captured_slice_reference;
}

static void adc5_get_conv_count(Object *obj, Visitor *v, const char *name,
                                void *opaque, Error **errp)
{
    QcomSpmiAdc5State *s = QCOM_SPMI_ADC5(obj);
    unsigned slot = (uintptr_t)opaque;
    uint32_t value = s->conv_count[slot];

    visit_type_uint32(v, name, &value, errp);
}

static void adc5_realize(DeviceState *dev, Error **errp)
{
    QcomSpmiAdc5State *s = QCOM_SPMI_ADC5(dev);

    if (!s->adc_delay_ns || s->adc_delay_ns > 1000000000u) {
        error_setg(errp, TYPE_QCOM_SPMI_ADC5
                   " requires adc-delay-ns 1..1000000000");
        return;
    }
    s->profile_id = s->captured_slice_reference ?
                    QCOM_SPMI_ADC5_CAPTURED_PROFILE_ID :
                    QCOM_SPMI_ADC5_PROFILE_ID;
}

static void adc5_init(Object *obj)
{
    QcomSpmiAdc5State *s = QCOM_SPMI_ADC5(obj);

    s->profile_id = QCOM_SPMI_ADC5_PROFILE_ID;
    s->timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, adc5_timer, s);
    qdev_init_gpio_out_named(DEVICE(obj), s->irqs, "irq", QCOM_SPMI_ADC5_IRQS);
}

static void adc5_finalize(Object *obj)
{
    timer_free(QCOM_SPMI_ADC5(obj)->timer);
}

static void adc5_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);
    ResettableClass *rc = RESETTABLE_CLASS(klass);

    (void)data;
    dc->desc = "Qualcomm SPMI PMIC5 ADC5 explicit synthetic-reference model";
    dc->realize = adc5_realize;
    dc->vmsd = &vmstate_spmi_adc5;
    device_class_set_props(dc, adc5_properties);
    rc->phases.hold = adc5_reset;

    object_class_property_add(klass, "profile-id", "uint32",
                              adc5_get_profile_id, NULL, NULL, NULL);
    object_class_property_add_bool(klass, "synthetic-reference-only",
                                   adc5_get_synthetic_bool, NULL);
    object_class_property_add(klass, "pm8150b-conversions", "uint32",
                              adc5_get_conv_count, NULL, NULL,
                              (void *)(uintptr_t)ADC5_SLOT_PM8150B);
    object_class_property_add(klass, "pm8150-conversions", "uint32",
                              adc5_get_conv_count, NULL, NULL,
                              (void *)(uintptr_t)ADC5_SLOT_PM8150);
    object_class_property_add(klass, "pm8150l-conversions", "uint32",
                              adc5_get_conv_count, NULL, NULL,
                              (void *)(uintptr_t)ADC5_SLOT_PM8150L);
}

static const TypeInfo adc5_type = {
    .name = TYPE_QCOM_SPMI_ADC5,
    .parent = TYPE_DEVICE,
    .instance_size = sizeof(QcomSpmiAdc5State),
    .instance_init = adc5_init,
    .instance_finalize = adc5_finalize,
    .class_init = adc5_class_init,
};

static void adc5_register_types(void)
{
    type_register_static(&adc5_type);
}

type_init(adc5_register_types)
