/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Qualcomm SMB1396 (SMB1398_V3) parallel divide-by-2 charge pump
 * synthetic-reference I2C-PMIC endpoint for SM8250 GENI SE16 (0x00888000).
 *
 * Uses the Qualcomm qcom,i2c-pmic 16-bit big-endian register pointer protocol
 * ([addr_hi, addr_lo] followed by 8-bit register values, auto-incrementing on
 * bulk reads/writes up to 16 data bytes). Physical TB371FC binds this device
 * at 7-0034 with qcom,periph-map = <0x06 0x26 0x27> and active-low summary
 * interrupt routed to PM8150B GPIO 6.
 *
 * Non-claims: synthetic-reference digital register behavior only. No analog
 * power conversion, current/voltage loops, flying-capacitor switching, or
 * thermal dissipation physics are modeled.
 */
#include "qemu/osdep.h"
#include "hw/i2c/smb1396-reference.h"
#include "hw/misc/qcom-sm8250-geni-i2c.h"
#include "hw/core/irq.h"
#include "migration/vmstate.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "qemu/error-report.h"
#include "qemu/log.h"
#include "qemu/module.h"

enum {
    SMB_IDLE = 0,
    SMB_SEND = 1,
    SMB_RECV = 2,
};

/* Summary interrupt status register (drivers/mfd/qcom-i2c-pmic.c). */
#define SMB_I2C_INTR_STATUS0        0x0550

/* REVID peripheral (0x0100) offsets (drivers/platform/msm/qpnp-revid.c). */
#define SMB_REVID_BASE              0x0100
#define SMB_REVID_REV1              0x0100
#define SMB_REVID_REV2              0x0101
#define SMB_REVID_REV3              0x0102
#define SMB_REVID_REV4              0x0103
#define SMB_REVID_TYPE              0x0104
#define SMB_REVID_SUBTYPE           0x0105
#define SMB_REVID_STATUS1           0x0108
#define SMB_REVID_SPARE_0           0x0160
#define SMB_REVID_TP_REV            0x01f1
#define SMB_REVID_FAB_ID            0x01f2

/* Standard per-peripheral interrupt offsets (0x06xx, 0x26xx, 0x27xx). */
#define SMB_INT_RT_STS              0x10
#define SMB_INT_SET_TYPE            0x11
#define SMB_INT_POL_HIGH            0x12
#define SMB_INT_POL_LOW             0x13
#define SMB_INT_LATCHED_CLR         0x14
#define SMB_INT_EN_SET              0x15
#define SMB_INT_EN_CLR              0x16
#define SMB_INT_LATCHED_STS         0x18
#define SMB_INT_PENDING_STS         0x19
#define SMB_INT_MID_SEL             0x1a
#define SMB_INT_PRIORITY            0x1b
#define SMB_INT_TEST                0xe0
#define SMB_INT_TEST_VAL            0xe1

#define SMB_INT_TEST_MODE_EN        0x80

/* PERPH0 (0x26xx) RO status registers (smb1398-charger.c). */
#define SMB_INPUT_STATUS_REG        0x2609
#define SMB_MODE_STATUS_REG         0x2641
#define SMB_SW_OFF_WIN_STATUS_REG   0x2642
#define SMB_SW_OFF_VIN_STATUS_REG   0x2643
#define SMB_SW_OFF_FAULT_REG        0x2644
#define SMB_BUCK_CC_CV_STATE_REG    0x2645
#define SMB_IIN_REGULATION_REG      0x2646

/* MODE_STATUS_REG bits */
#define SMB_MODE_SMB_EN             (1u << 7)
#define SMB_MODE_PRE_EN_DCDC        (1u << 6)
#define SMB_MODE_DIV2_EN_SLAVE      (1u << 5)
#define SMB_MODE_DIV2_EN            (1u << 3)
#define SMB_MODE_BUCK_EN            (1u << 2)
#define SMB_MODE_CFLY_SS_DONE       (1u << 1)
#define SMB_MODE_DCDC_EN            (1u << 0)

/* Compact indices for writable PERPH0/PERPH1 configuration registers. */
enum {
    CFG_USB_WLS_SUSPEND = 0, /* 0x2630 */
    CFG_SL_SWITCH_EN,        /* 0x2631 */
    CFG_DIV2_3LVL_CTRL,      /* 0x2632 */
    CFG_MISC_CFG0,           /* 0x2634 */
    CFG_MISC_CFG1,           /* 0x2635 */
    CFG_MISC_CFG2,           /* 0x2636 */
    CFG_NOLOCK_SPARE,        /* 0x2637 */
    CFG_SMB_EN_TRIGGER,      /* 0x2639 */
    CFG_DIV2_SLAVE,          /* 0x2652 */
    CFG_DIV2_LCM_CFG,        /* 0x2653 */
    CFG_DIV2_CURRENT,        /* 0x2655 */
    CFG_DIV2_PROTECTION,     /* 0x2656 */
    CFG_OVLO_REF,            /* 0x265b */
    CFG_DIV2_MODE_CFG,       /* 0x265c */
    CFG_LCM_EXIT_CTRL,       /* 0x265d */
    CFG_ICHG_SS_DAC,         /* 0x2660 */
    CFG_VOUT_DAC,            /* 0x2663 */
    CFG_VOUT_SS_DAC,         /* 0x2666 */
    CFG_IIN_SS_DAC,          /* 0x2669 */
    CFG_DIV2_REF_CFG,        /* 0x2671 */
    CFG_SDCDC,               /* 0x267a */
    CFG_SOVP_CFG0,           /* 0x2680 */
    CFG_SSUPPLY_CFG0,        /* 0x2682 */
    CFG_SSUPLY_TEMP_CTRL,    /* 0x2683 */
    CFG_PERPH1_LOCK_SPARE,   /* 0x27c3 */
    SMB_CFG_COUNT,
};

typedef struct SmbCfgDesc {
    uint16_t addr;
    uint8_t mask;
    uint8_t por;
} SmbCfgDesc;

static const SmbCfgDesc smb_cfg_table[SMB_CFG_COUNT] = {
    [CFG_USB_WLS_SUSPEND]   = { 0x2630, 0x03, 0x00 },
    [CFG_SL_SWITCH_EN]      = { 0x2631, 0x03, 0x00 },
    [CFG_DIV2_3LVL_CTRL]    = { 0x2632, 0xff, 0x00 },
    [CFG_MISC_CFG0]         = { 0x2634, 0xff, 0x00 },
    [CFG_MISC_CFG1]         = { 0x2635, 0xff, 0x00 },
    [CFG_MISC_CFG2]         = { 0x2636, 0xff, 0x00 },
    [CFG_NOLOCK_SPARE]      = { 0x2637, 0xff, 0x00 },
    [CFG_SMB_EN_TRIGGER]    = { 0x2639, 0x03, 0x00 },
    [CFG_DIV2_SLAVE]        = { 0x2652, 0xff, 0x00 },
    [CFG_DIV2_LCM_CFG]      = { 0x2653, 0x3f, 0x00 },
    [CFG_DIV2_CURRENT]      = { 0x2655, 0x07, SMB1396_DEFAULT_DIV2_CURR },
    [CFG_DIV2_PROTECTION]   = { 0x2656, 0xff, 0x00 },
    [CFG_OVLO_REF]          = { 0x265b, 0xff, 0x00 },
    [CFG_DIV2_MODE_CFG]     = { 0x265c, 0xff, 0x00 },
    [CFG_LCM_EXIT_CTRL]     = { 0x265d, 0xff, 0x00 },
    [CFG_ICHG_SS_DAC]       = { 0x2660, 0x3f, 0x00 },
    [CFG_VOUT_DAC]          = { 0x2663, 0xff, 0x00 },
    [CFG_VOUT_SS_DAC]       = { 0x2666, 0x3f, 0x00 },
    [CFG_IIN_SS_DAC]        = { 0x2669, 0x7f, SMB1396_DEFAULT_IIN_DAC },
    [CFG_DIV2_REF_CFG]      = { 0x2671, 0xff, 0x00 },
    [CFG_SDCDC]             = { 0x267a, 0xff, 0x00 },
    [CFG_SOVP_CFG0]         = { 0x2680, 0xff, 0x00 },
    [CFG_SSUPPLY_CFG0]      = { 0x2682, 0xff, 0x00 },
    [CFG_SSUPLY_TEMP_CTRL]  = { 0x2683, 0xff, 0x00 },
    [CFG_PERPH1_LOCK_SPARE] = { 0x27c3, 0xff, 0x00 },
};

static const uint8_t smb_periph_pages[SMB1396_NUM_PERIPHS] = {
    0x06, /* slot 0: MISC / I2C-PMIC */
    0x26, /* slot 1: PERPH0 (DIV2_CP) */
    0x27, /* slot 2: PERPH1 (DIV2_CP_2) */
};

static const uint8_t smb_periph_types[SMB1396_NUM_PERIPHS] = {
    0x09, /* MISC synthetic type */
    0x26, /* DIV2_CP PERPH0 synthetic type */
    0x27, /* DIV2_CP PERPH1 synthetic type */
};

struct SMB1396State {
    I2CSlave parent_obj;

    qemu_irq irq_n; /* active-low summary IRQ (physical PM8150B GPIO 6) */

    uint32_t profile;
    uint8_t address_wire;

    /* I2C 16-bit big-endian framing state */
    uint8_t phase;
    uint8_t addr_bytes;
    uint8_t pending_hi;
    bool pointer_valid;
    uint16_t pointer;
    uint8_t sent;
    uint8_t received;

    /* Synthetic input presence & per-peripheral IRQ state */
    bool usb_in_present;
    bool wls_in_present;
    uint8_t ext_rt_sts[SMB1396_NUM_PERIPHS];
    uint8_t prev_rt_sts[SMB1396_NUM_PERIPHS];
    uint8_t int_set_type[SMB1396_NUM_PERIPHS];
    uint8_t int_pol_high[SMB1396_NUM_PERIPHS];
    uint8_t int_pol_low[SMB1396_NUM_PERIPHS];
    uint8_t int_en[SMB1396_NUM_PERIPHS];
    uint8_t int_latched[SMB1396_NUM_PERIPHS];
    uint8_t int_mid_sel[SMB1396_NUM_PERIPHS];
    uint8_t int_priority[SMB1396_NUM_PERIPHS];
    uint8_t int_test[SMB1396_NUM_PERIPHS];
    uint8_t int_test_val[SMB1396_NUM_PERIPHS];

    /* Writable DIV2_CP configuration storage */
    uint8_t cfg[SMB_CFG_COUNT];

    /* Diagnostic counters */
    uint64_t tx_bytes;
    uint64_t rx_bytes;
    uint64_t register_writes;
    uint64_t irq_assertions;
    bool irq_asserted;
};

static int smb_periph_index(uint8_t page)
{
    for (int i = 0; i < SMB1396_NUM_PERIPHS; i++) {
        if (smb_periph_pages[i] == page) {
            return i;
        }
    }
    return -1;
}

static int smb_cfg_index(uint16_t addr)
{
    for (int i = 0; i < SMB_CFG_COUNT; i++) {
        if (smb_cfg_table[i].addr == addr) {
            return i;
        }
    }
    return -1;
}

static uint8_t smb_rt_sts(const SMB1396State *s, int p)
{
    if (s->int_test[p] & SMB_INT_TEST_MODE_EN) {
        return s->int_test_val[p];
    }
    return s->ext_rt_sts[p];
}

static uint8_t smb_summary_status(const SMB1396State *s)
{
    uint8_t summary = 0;

    for (int i = 0; i < SMB1396_NUM_PERIPHS; i++) {
        if (s->int_latched[i] & s->int_en[i]) {
            summary |= (uint8_t)(1u << i);
        }
    }
    return summary;
}

static void smb_update_irq_line(SMB1396State *s, bool count_edge)
{
    bool asserted = smb_summary_status(s) != 0;

    if (count_edge && asserted && !s->irq_asserted) {
        s->irq_assertions++;
    }
    s->irq_asserted = asserted;
    /* Active-low summary IRQ: 0 when asserted, 1 when idle. */
    qemu_set_irq(s->irq_n, asserted ? 0 : 1);
}

static void smb_eval_irqs(SMB1396State *s)
{
    for (int i = 0; i < SMB1396_NUM_PERIPHS; i++) {
        uint8_t cur = smb_rt_sts(s, i);
        uint8_t prev = s->prev_rt_sts[i];
        uint8_t rise = cur & (uint8_t)~prev;
        uint8_t fall = (uint8_t)~cur & prev;
        uint8_t edge = s->int_set_type[i];
        uint8_t level = (uint8_t)~edge;
        uint8_t trig = (edge & ((rise & s->int_pol_high[i]) |
                                (fall & s->int_pol_low[i]))) |
                       (level & ((cur & s->int_pol_high[i]) |
                                 ((uint8_t)~cur & s->int_pol_low[i])));

        s->int_latched[i] |= trig;
        s->prev_rt_sts[i] = cur;
    }
    smb_update_irq_line(s, true);
}

static uint8_t smb_mode_status(const SMB1396State *s)
{
    uint8_t susp = s->cfg[CFG_USB_WLS_SUSPEND];
    uint8_t sw = s->cfg[CFG_SL_SWITCH_EN];
    uint8_t ctrl = s->cfg[CFG_DIV2_3LVL_CTRL];
    bool usb_ok = s->usb_in_present && !(susp & 0x01);
    bool wls_ok = s->wls_in_present && !(susp & 0x02);
    uint8_t p0_rt = smb_rt_sts(s, 1);
    uint8_t p1_rt = smb_rt_sts(s, 2);
    bool blocked = (p0_rt != 0) || ((p1_rt & 0xc0) != 0);
    bool div2 = (ctrl & 0x04) != 0;
    bool buck = (ctrl & 0x02) != 0;
    uint8_t val = 0;

    if (!(sw & 0x01) || !(usb_ok || wls_ok) || blocked || !(div2 || buck)) {
        return 0;
    }
    val = SMB_MODE_SMB_EN | SMB_MODE_PRE_EN_DCDC | SMB_MODE_DCDC_EN;
    if (div2) {
        val |= SMB_MODE_DIV2_EN | SMB_MODE_CFLY_SS_DONE;
        if (sw & 0x02) {
            val |= SMB_MODE_DIV2_EN_SLAVE;
        }
    } else {
        val |= SMB_MODE_BUCK_EN;
    }
    return val;
}

static bool smb_is_int_reg_readable(uint8_t off)
{
    switch (off) {
    case SMB_INT_RT_STS:
    case SMB_INT_SET_TYPE:
    case SMB_INT_POL_HIGH:
    case SMB_INT_POL_LOW:
    case SMB_INT_LATCHED_CLR:
    case SMB_INT_EN_SET:
    case SMB_INT_EN_CLR:
    case SMB_INT_LATCHED_STS:
    case SMB_INT_PENDING_STS:
    case SMB_INT_MID_SEL:
    case SMB_INT_PRIORITY:
    case SMB_INT_TEST:
    case SMB_INT_TEST_VAL:
        return true;
    default:
        return false;
    }
}

static bool smb_is_int_reg_writable(uint8_t off)
{
    switch (off) {
    case SMB_INT_SET_TYPE:
    case SMB_INT_POL_HIGH:
    case SMB_INT_POL_LOW:
    case SMB_INT_LATCHED_CLR:
    case SMB_INT_EN_SET:
    case SMB_INT_EN_CLR:
    case SMB_INT_MID_SEL:
    case SMB_INT_PRIORITY:
    case SMB_INT_TEST:
    case SMB_INT_TEST_VAL:
        return true;
    default:
        return false;
    }
}

static bool smb_readable(uint16_t addr)
{
    uint8_t page = addr >> 8;
    uint8_t off = addr & 0xff;
    int p;

    if (addr == SMB_I2C_INTR_STATUS0) {
        return true;
    }
    if (page == (SMB_REVID_BASE >> 8)) {
        switch (addr) {
        case SMB_REVID_REV1 ... SMB_REVID_SUBTYPE:
        case SMB_REVID_STATUS1:
        case SMB_REVID_SPARE_0:
        case SMB_REVID_TP_REV:
        case SMB_REVID_FAB_ID:
            return true;
        default:
            return false;
        }
    }
    p = smb_periph_index(page);
    if (p >= 0) {
        if (off <= 0x05 || smb_is_int_reg_readable(off)) {
            return true;
        }
    }
    switch (addr) {
    case SMB_INPUT_STATUS_REG:
    case SMB_MODE_STATUS_REG:
    case SMB_SW_OFF_WIN_STATUS_REG:
    case SMB_SW_OFF_VIN_STATUS_REG:
    case SMB_SW_OFF_FAULT_REG:
    case SMB_BUCK_CC_CV_STATE_REG:
    case SMB_IIN_REGULATION_REG:
        return true;
    default:
        return smb_cfg_index(addr) >= 0;
    }
}

static bool smb_writable(uint16_t addr)
{
    uint8_t page = addr >> 8;
    uint8_t off = addr & 0xff;

    if (smb_periph_index(page) >= 0 && smb_is_int_reg_writable(off)) {
        return true;
    }
    return smb_cfg_index(addr) >= 0;
}

static uint8_t smb_read_reg(const SMB1396State *s, uint16_t addr)
{
    uint8_t page = addr >> 8;
    uint8_t off = addr & 0xff;
    int idx;

    if (addr == SMB_I2C_INTR_STATUS0) {
        return smb_summary_status(s);
    }
    if (page == (SMB_REVID_BASE >> 8)) {
        switch (addr) {
        case SMB_REVID_REV4:
            return SMB1396_REVID_REV4;
        case SMB_REVID_TYPE:
            return SMB1396_PMIC_TYPE;
        case SMB_REVID_SUBTYPE:
            return SMB1396_SYNTHETIC_SUBTYPE;
        default:
            return 0x00;
        }
    }
    idx = smb_periph_index(page);
    if (idx >= 0) {
        switch (off) {
        case 0x00 ... 0x02:
            return 0x00;
        case 0x03: /* PERPHx_REVISION4 */
            return SMB1396_REVID_REV4;
        case 0x04: /* PERPH_TYPE */
            return smb_periph_types[idx];
        case 0x05: /* PERPH_SUBTYPE */
            return 0x01;
        case SMB_INT_RT_STS:
            return smb_rt_sts(s, idx);
        case SMB_INT_SET_TYPE:
            return s->int_set_type[idx];
        case SMB_INT_POL_HIGH:
            return s->int_pol_high[idx];
        case SMB_INT_POL_LOW:
            return s->int_pol_low[idx];
        case SMB_INT_LATCHED_CLR:
        case SMB_INT_EN_CLR:
            return 0x00;
        case SMB_INT_EN_SET:
            return s->int_en[idx];
        case SMB_INT_LATCHED_STS:
            return s->int_latched[idx];
        case SMB_INT_PENDING_STS:
            return s->int_latched[idx] & s->int_en[idx];
        case SMB_INT_MID_SEL:
            return s->int_mid_sel[idx];
        case SMB_INT_PRIORITY:
            return s->int_priority[idx];
        case SMB_INT_TEST:
            return s->int_test[idx];
        case SMB_INT_TEST_VAL:
            return s->int_test_val[idx];
        default:
            break;
        }
    }
    switch (addr) {
    case SMB_INPUT_STATUS_REG:
        return (s->usb_in_present ? 0x02 : 0x00) |
               (s->wls_in_present ? 0x01 : 0x00);
    case SMB_MODE_STATUS_REG:
        return smb_mode_status(s);
    case SMB_SW_OFF_WIN_STATUS_REG:
        return (smb_rt_sts(s, 2) >> 6) & 0x03;
    case SMB_SW_OFF_VIN_STATUS_REG:
        return (smb_rt_sts(s, 1) >> 4) & 0x0f;
    case SMB_SW_OFF_FAULT_REG: {
        uint8_t rt = smb_rt_sts(s, 1);
        /* Map PERPH0 RT[3..0] onto SWITCHER_OFF_FAULT bits [2,4,1,0]. */
        return ((rt & 0x01) ? 0x01 : 0x00) | /* CFLY_HARD_FAULT_LATCH */
               ((rt & 0x02) ? 0x02 : 0x00) | /* TEMP_SHDWN */
               ((rt & 0x08) ? 0x04 : 0x00) | /* DIV2_IREV_LATCH */
               ((rt & 0x04) ? 0x10 : 0x00);  /* VOUT_UV_LATCH */
    }
    case SMB_BUCK_CC_CV_STATE_REG:
        return 0x00;
    case SMB_IIN_REGULATION_REG:
        return (smb_rt_sts(s, 2) & 0x20) ? 0x01 : 0x00;
    default:
        idx = smb_cfg_index(addr);
        return idx >= 0 ? s->cfg[idx] : 0xff;
    }
}

static void smb_write_reg(SMB1396State *s, uint16_t addr, uint8_t value)
{
    uint8_t page = addr >> 8;
    uint8_t off = addr & 0xff;
    int idx = smb_periph_index(page);

    if (idx >= 0 && smb_is_int_reg_writable(off)) {
        switch (off) {
        case SMB_INT_SET_TYPE:
            s->int_set_type[idx] = value;
            break;
        case SMB_INT_POL_HIGH:
            s->int_pol_high[idx] = value;
            break;
        case SMB_INT_POL_LOW:
            s->int_pol_low[idx] = value;
            break;
        case SMB_INT_LATCHED_CLR:
            s->int_latched[idx] &= (uint8_t)~value;
            break;
        case SMB_INT_EN_SET:
            s->int_en[idx] |= value;
            break;
        case SMB_INT_EN_CLR:
            s->int_en[idx] &= (uint8_t)~value;
            break;
        case SMB_INT_MID_SEL:
            s->int_mid_sel[idx] = value & 0x03;
            break;
        case SMB_INT_PRIORITY:
            s->int_priority[idx] = value & 0x01;
            break;
        case SMB_INT_TEST:
            s->int_test[idx] = value & SMB_INT_TEST_MODE_EN;
            break;
        case SMB_INT_TEST_VAL:
            s->int_test_val[idx] = value;
            break;
        default:
            g_assert_not_reached();
        }
        smb_eval_irqs(s);
        return;
    }
    idx = smb_cfg_index(addr);
    if (idx >= 0) {
        s->cfg[idx] = value & smb_cfg_table[idx].mask;
    }
}

static void smb_protocol_reset(SMB1396State *s)
{
    s->phase = SMB_IDLE;
    s->addr_bytes = 0;
    s->pending_hi = 0;
    s->pointer_valid = false;
    s->pointer = 0;
    s->sent = 0;
    s->received = 0;
}

static void smb_reset_defaults(SMB1396State *s)
{
    smb_protocol_reset(s);
    s->usb_in_present = false;
    s->wls_in_present = false;
    for (int i = 0; i < SMB1396_NUM_PERIPHS; i++) {
        s->ext_rt_sts[i] = 0;
        s->prev_rt_sts[i] = 0;
        s->int_set_type[i] = 0xff; /* rising-edge default */
        s->int_pol_high[i] = 0xff;
        s->int_pol_low[i] = 0x00;
        s->int_en[i] = 0x00;
        s->int_latched[i] = 0x00;
        s->int_mid_sel[i] = 0x00;
        s->int_priority[i] = 0x00;
        s->int_test[i] = 0x00;
        s->int_test_val[i] = 0x00;
    }
    for (int i = 0; i < SMB_CFG_COUNT; i++) {
        s->cfg[i] = smb_cfg_table[i].por;
    }
    s->irq_asserted = false;
    smb_update_irq_line(s, false);
}

static bool smb_rx_ready(void *opaque)
{
    SMB1396State *s = opaque;

    return s->phase == SMB_RECV && s->pointer_valid &&
           s->received < SMB1396_MAX_BULK_BYTES && smb_readable(s->pointer);
}

static int smb_event(I2CSlave *dev, enum i2c_event event)
{
    SMB1396State *s = SMB1396_REFERENCE(dev);

    switch (event) {
    case I2C_START_SEND:
        s->phase = SMB_SEND;
        s->addr_bytes = 0;
        s->pending_hi = 0;
        s->pointer_valid = false;
        s->sent = 0;
        s->received = 0;
        return 0;
    case I2C_START_RECV:
        if (!s->pointer_valid || !smb_readable(s->pointer)) {
            return 1;
        }
        s->phase = SMB_RECV;
        s->sent = 0;
        s->received = 0;
        return 0;
    case I2C_FINISH:
        s->phase = SMB_IDLE;
        s->addr_bytes = 0;
        s->pending_hi = 0;
        s->sent = 0;
        s->received = 0;
        /* Keep pointer_valid and pointer across STOP for split read. */
        return 0;
    case I2C_NACK:
        return 0;
    default:
        return 1;
    }
}

static int smb_send(I2CSlave *dev, uint8_t byte)
{
    SMB1396State *s = SMB1396_REFERENCE(dev);

    if (s->phase != SMB_SEND || s->sent >= 2 + SMB1396_MAX_BULK_BYTES) {
        return 1;
    }
    if (s->addr_bytes == 0) {
        s->pending_hi = byte;
        s->addr_bytes = 1;
    } else if (s->addr_bytes == 1) {
        uint16_t reg = ((uint16_t)s->pending_hi << 8) | byte;
        if (!smb_readable(reg)) {
            qemu_log_mask(LOG_UNIMP, TYPE_SMB1396_REFERENCE
                          ": unsupported 16-bit register pointer 0x%04x\n",
                          reg);
            return 1;
        }
        s->pointer = reg;
        s->pointer_valid = true;
        s->addr_bytes = 2;
    } else {
        if (!s->pointer_valid || !smb_writable(s->pointer)) {
            qemu_log_mask(LOG_GUEST_ERROR, TYPE_SMB1396_REFERENCE
                          ": write to read-only or unsupported reg 0x%04x\n",
                          s->pointer);
            return 1;
        }
        smb_write_reg(s, s->pointer, byte);
        s->pointer++;
        s->register_writes++;
    }
    s->sent++;
    s->tx_bytes++;
    return 0;
}

static uint8_t smb_recv(I2CSlave *dev)
{
    SMB1396State *s = SMB1396_REFERENCE(dev);
    uint8_t byte;

    if (!smb_rx_ready(s)) {
        qemu_log_mask(LOG_GUEST_ERROR, TYPE_SMB1396_REFERENCE
                      ": receive without controller qualification\n");
        return 0xff;
    }
    byte = smb_read_reg(s, s->pointer);
    s->pointer++;
    s->received++;
    s->rx_bytes++;
    return byte;
}

static void smb_reset(DeviceState *dev)
{
    SMB1396State *s = SMB1396_REFERENCE(dev);

    smb_reset_defaults(s);
    s->tx_bytes = 0;
    s->rx_bytes = 0;
    s->register_writes = 0;
    s->irq_assertions = 0;
}

static int smb_pre_save(void *opaque)
{
    SMB1396State *s = opaque;

    s->profile = SMB1396_PROFILE_ID;
    s->address_wire = I2C_SLAVE(s)->address;
    return 0;
}

static int smb_post_load(void *opaque, int version_id)
{
    SMB1396State *s = opaque;

    if (s->profile != SMB1396_PROFILE_ID ||
        s->address_wire != SMB1396_I2C_ADDRESS ||
        I2C_SLAVE(s)->address != SMB1396_I2C_ADDRESS ||
        s->phase > SMB_RECV ||
        s->addr_bytes > 2 ||
        s->sent > 2 + SMB1396_MAX_BULK_BYTES ||
        s->received > SMB1396_MAX_BULK_BYTES ||
        (s->phase != SMB_SEND && (s->sent || s->addr_bytes)) ||
        (s->phase != SMB_RECV && s->received) ||
        (s->phase == SMB_SEND && s->sent < s->addr_bytes)) {
        goto invalid;
    }
    for (int i = 0; i < SMB1396_NUM_PERIPHS; i++) {
        if ((s->int_mid_sel[i] & ~0x03u) ||
            (s->int_priority[i] & ~0x01u) ||
            (s->int_test[i] & ~SMB_INT_TEST_MODE_EN)) {
            goto invalid;
        }
    }
    for (int i = 0; i < SMB_CFG_COUNT; i++) {
        if (s->cfg[i] & ~smb_cfg_table[i].mask) {
            goto invalid;
        }
    }
    if (s->irq_asserted != (smb_summary_status(s) != 0)) {
        goto invalid;
    }
    smb_update_irq_line(s, false);
    return 0;

invalid:
    error_report(TYPE_SMB1396_REFERENCE ": incompatible profile or invalid state");
    return -EINVAL;
}

static const VMStateDescription smb_vmstate = {
    .name = TYPE_SMB1396_REFERENCE,
    .version_id = 1,
    .minimum_version_id = 1,
    .pre_save = smb_pre_save,
    .post_load = smb_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_I2C_SLAVE(parent_obj, SMB1396State),
        VMSTATE_UINT32(profile, SMB1396State),
        VMSTATE_UINT8(address_wire, SMB1396State),
        VMSTATE_UINT8(phase, SMB1396State),
        VMSTATE_UINT8(addr_bytes, SMB1396State),
        VMSTATE_UINT8(pending_hi, SMB1396State),
        VMSTATE_BOOL(pointer_valid, SMB1396State),
        VMSTATE_UINT16(pointer, SMB1396State),
        VMSTATE_UINT8(sent, SMB1396State),
        VMSTATE_UINT8(received, SMB1396State),
        VMSTATE_BOOL(usb_in_present, SMB1396State),
        VMSTATE_BOOL(wls_in_present, SMB1396State),
        VMSTATE_UINT8_ARRAY(ext_rt_sts, SMB1396State, SMB1396_NUM_PERIPHS),
        VMSTATE_UINT8_ARRAY(prev_rt_sts, SMB1396State, SMB1396_NUM_PERIPHS),
        VMSTATE_UINT8_ARRAY(int_set_type, SMB1396State, SMB1396_NUM_PERIPHS),
        VMSTATE_UINT8_ARRAY(int_pol_high, SMB1396State, SMB1396_NUM_PERIPHS),
        VMSTATE_UINT8_ARRAY(int_pol_low, SMB1396State, SMB1396_NUM_PERIPHS),
        VMSTATE_UINT8_ARRAY(int_en, SMB1396State, SMB1396_NUM_PERIPHS),
        VMSTATE_UINT8_ARRAY(int_latched, SMB1396State, SMB1396_NUM_PERIPHS),
        VMSTATE_UINT8_ARRAY(int_mid_sel, SMB1396State, SMB1396_NUM_PERIPHS),
        VMSTATE_UINT8_ARRAY(int_priority, SMB1396State, SMB1396_NUM_PERIPHS),
        VMSTATE_UINT8_ARRAY(int_test, SMB1396State, SMB1396_NUM_PERIPHS),
        VMSTATE_UINT8_ARRAY(int_test_val, SMB1396State, SMB1396_NUM_PERIPHS),
        VMSTATE_UINT8_ARRAY(cfg, SMB1396State, SMB_CFG_COUNT),
        VMSTATE_UINT64(tx_bytes, SMB1396State),
        VMSTATE_UINT64(rx_bytes, SMB1396State),
        VMSTATE_UINT64(register_writes, SMB1396State),
        VMSTATE_UINT64(irq_assertions, SMB1396State),
        VMSTATE_BOOL(irq_asserted, SMB1396State),
        VMSTATE_END_OF_LIST()
    },
};

enum {
    GET_CHIP_VERSION,
    GET_SUMMARY_IRQ,
    GET_MODE_STATUS,
    GET_IIN_MA,
    GET_ICHG_MA,
    GET_TX,
    GET_RX,
    GET_WRITES,
    GET_IRQ_ASSERTIONS,
    GET_PROFILE,
    RT_MISC,
    RT_PERPH0,
    RT_PERPH1,
};

enum {
    BOOL_USB_IN,
    BOOL_WLS_IN,
    BOOL_SWITCHER_ACTIVE,
    BOOL_IRQ_ASSERTED,
    BOOL_TRUE,
    BOOL_FALSE,
};

static void smb_get_uint(Object *obj, Visitor *v, const char *name,
                         void *opaque, Error **errp)
{
    SMB1396State *s = SMB1396_REFERENCE(obj);
    uint64_t val;

    switch ((uintptr_t)opaque) {
    case GET_CHIP_VERSION:
        val = SMB1396_REVID_REV4;
        break;
    case GET_SUMMARY_IRQ:
        val = smb_summary_status(s);
        break;
    case GET_MODE_STATUS:
        val = smb_mode_status(s);
        break;
    case GET_IIN_MA:
        val = (uint64_t)s->cfg[CFG_IIN_SS_DAC] * SMB1396_IIN_STEP_MA;
        break;
    case GET_ICHG_MA:
        val = (uint64_t)s->cfg[CFG_ICHG_SS_DAC] * SMB1396_ICHG_STEP_MA;
        break;
    case GET_TX:
        val = s->tx_bytes;
        break;
    case GET_RX:
        val = s->rx_bytes;
        break;
    case GET_WRITES:
        val = s->register_writes;
        break;
    case GET_IRQ_ASSERTIONS:
        val = s->irq_assertions;
        break;
    case GET_PROFILE:
        val = SMB1396_PROFILE_ID;
        break;
    case RT_MISC:
        val = s->ext_rt_sts[0];
        break;
    case RT_PERPH0:
        val = s->ext_rt_sts[1];
        break;
    case RT_PERPH1:
        val = s->ext_rt_sts[2];
        break;
    default:
        g_assert_not_reached();
    }
    visit_type_uint64(v, name, &val, errp);
}

static void smb_set_rt(Object *obj, Visitor *v, const char *name,
                       void *opaque, Error **errp)
{
    SMB1396State *s = SMB1396_REFERENCE(obj);
    uint64_t val = 0;
    int slot;

    if (!visit_type_uint64(v, name, &val, errp)) {
        return;
    }
    if (val > 0xff) {
        error_setg(errp, "%s must be in range 0..255", name);
        return;
    }
    slot = (int)((uintptr_t)opaque - RT_MISC);
    s->ext_rt_sts[slot] = (uint8_t)val;
    smb_eval_irqs(s);
}

static void smb_get_bool(Object *obj, Visitor *v, const char *name,
                         void *opaque, Error **errp)
{
    SMB1396State *s = SMB1396_REFERENCE(obj);
    bool val;

    switch ((uintptr_t)opaque) {
    case BOOL_USB_IN:
        val = s->usb_in_present;
        break;
    case BOOL_WLS_IN:
        val = s->wls_in_present;
        break;
    case BOOL_SWITCHER_ACTIVE:
        val = (smb_mode_status(s) & SMB_MODE_DCDC_EN) != 0;
        break;
    case BOOL_IRQ_ASSERTED:
        val = s->irq_asserted;
        break;
    case BOOL_TRUE:
        val = true;
        break;
    case BOOL_FALSE:
        val = false;
        break;
    default:
        g_assert_not_reached();
    }
    visit_type_bool(v, name, &val, errp);
}

static void smb_set_bool(Object *obj, Visitor *v, const char *name,
                         void *opaque, Error **errp)
{
    SMB1396State *s = SMB1396_REFERENCE(obj);
    bool val = false;

    if (!visit_type_bool(v, name, &val, errp)) {
        return;
    }
    switch ((uintptr_t)opaque) {
    case BOOL_USB_IN:
        s->usb_in_present = val;
        break;
    case BOOL_WLS_IN:
        s->wls_in_present = val;
        break;
    default:
        g_assert_not_reached();
    }
}

static char *smb_get_model_name(Object *obj, Error **errp)
{
    return g_strdup("SMB1398_V3");
}

static void smb_init(Object *obj)
{
    static const struct {
        const char *name;
        unsigned id;
        bool writable;
    } ints[] = {
        { "reference-identity", GET_PROFILE, false },
        { "chip-version", GET_CHIP_VERSION, false },
        { "summary-irq-status", GET_SUMMARY_IRQ, false },
        { "mode-status", GET_MODE_STATUS, false },
        { "iin-limit-ma", GET_IIN_MA, false },
        { "ichg-target-ma", GET_ICHG_MA, false },
        { "tx-bytes", GET_TX, false },
        { "rx-bytes", GET_RX, false },
        { "register-writes", GET_WRITES, false },
        { "irq-assertions", GET_IRQ_ASSERTIONS, false },
        { "misc-rt-sts", RT_MISC, true },
        { "perph0-rt-sts", RT_PERPH0, true },
        { "perph1-rt-sts", RT_PERPH1, true },
    };
    static const struct {
        const char *name;
        unsigned id;
        bool writable;
    } bools[] = {
        { "usb-in-present", BOOL_USB_IN, true },
        { "wls-in-present", BOOL_WLS_IN, true },
        { "switcher-active", BOOL_SWITCHER_ACTIVE, false },
        { "irq-asserted", BOOL_IRQ_ASSERTED, false },
        { "synthetic-reference-only", BOOL_TRUE, false },
        { "analog-power-modeled", BOOL_FALSE, false },
        { "thermal-physics-modeled", BOOL_FALSE, false },
    };
    SMB1396State *s = SMB1396_REFERENCE(obj);

    qdev_init_gpio_out_named(DEVICE(obj), &s->irq_n, "irq-n", 1);
    object_property_add_str(obj, "model-name", smb_get_model_name, NULL);
    for (unsigned i = 0; i < ARRAY_SIZE(ints); i++) {
        object_property_add(obj, ints[i].name, "uint64", smb_get_uint,
                            ints[i].writable ? smb_set_rt : NULL, NULL,
                            (void *)(uintptr_t)ints[i].id);
    }
    for (unsigned i = 0; i < ARRAY_SIZE(bools); i++) {
        object_property_add(obj, bools[i].name, "bool", smb_get_bool,
                            bools[i].writable ? smb_set_bool : NULL, NULL,
                            (void *)(uintptr_t)bools[i].id);
    }
}

static void smb_realize(DeviceState *dev, Error **errp)
{
    SMB1396State *s = SMB1396_REFERENCE(dev);
    BusState *bus = qdev_get_parent_bus(dev);
    Error *local_err = NULL;

    if (!bus || !object_dynamic_cast(OBJECT(bus->parent),
                                     TYPE_QCOM_SM8250_GENI_I2C) ||
        !object_property_get_bool(OBJECT(bus->parent), "smb1396-reference",
                                  &local_err)) {
        error_free(local_err);
        error_setg(errp, TYPE_SMB1396_REFERENCE
                   ": requires the explicit GENI SE16 SMB1396 reference bus");
        return;
    }
    if (I2C_SLAVE(s)->address != SMB1396_I2C_ADDRESS) {
        error_setg(errp, TYPE_SMB1396_REFERENCE ": address must be 0x34");
        return;
    }
    s->profile = SMB1396_PROFILE_ID;
    s->address_wire = SMB1396_I2C_ADDRESS;
    smb_reset(dev);
    qcom_geni_i2c_bind_rx_ready(QCOM_SM8250_GENI_I2C(bus->parent),
                                smb_rx_ready, s);
}

static void smb_class_init(ObjectClass *klass, const void *data)
{
    I2CSlaveClass *sc = I2C_SLAVE_CLASS(klass);
    DeviceClass *dc = DEVICE_CLASS(klass);

    dc->user_creatable = false;
    dc->desc = "Qualcomm SMB1396 (SMB1398_V3) synthetic-reference I2C-PMIC";
    dc->realize = smb_realize;
    dc->vmsd = &smb_vmstate;
    device_class_set_legacy_reset(dc, smb_reset);
    sc->event = smb_event;
    sc->send = smb_send;
    sc->recv = smb_recv;
}

static const TypeInfo smb_type = {
    .name = TYPE_SMB1396_REFERENCE,
    .parent = TYPE_I2C_SLAVE,
    .instance_size = sizeof(SMB1396State),
    .instance_init = smb_init,
    .class_init = smb_class_init,
};

static void smb_register_types(void)
{
    type_register_static(&smb_type);
}
type_init(smb_register_types)
