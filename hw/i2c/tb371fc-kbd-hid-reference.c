/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Lenovo TB371FC Keyboard Cover synthetic-reference HID-over-I2C v1.0 endpoint.
 *
 * Implements the digital I2C-HID v1.0 descriptor, boot-keyboard report
 * descriptor, RESET / SET_POWER / GET_REPORT / SET_REPORT command register,
 * output LED report register, attach/detach control, TLMM GPIO114 reset +
 * GPIO108 wake sequencing, and active-low level TLMM GPIO110 interrupt output.
 *
 * Scope is strictly synthetic-reference digital I2C-HID protocol: no physical
 * pogo-pin power delivery, MCU firmware execution, analog touchpad sensing, or
 * host-keyboard passthrough is claimed.
 */
#include "qemu/osdep.h"
#include "hw/i2c/tb371fc-kbd-hid-reference.h"
#include "hw/misc/qcom-sm8250-geni-i2c.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-properties.h"
#include "migration/vmstate.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "qemu/bswap.h"
#include "qemu/error-report.h"
#include "qemu/log.h"
#include "qemu/module.h"

#define KBD_HID_REG_DESC       0x0001
#define KBD_HID_REG_REPORT_DSC 0x0002
#define KBD_HID_REG_INPUT      0x0003
#define KBD_HID_REG_OUTPUT     0x0004
#define KBD_HID_REG_COMMAND    0x0005
#define KBD_HID_REG_DATA       0x0006

#define KBD_HID_OP_RESET       0x01
#define KBD_HID_OP_GET_REPORT  0x02
#define KBD_HID_OP_SET_REPORT  0x03
#define KBD_HID_OP_SET_POWER   0x08

#define KBD_HID_POWER_ON       0x00
#define KBD_HID_POWER_SLEEP    0x01

#define KBD_HID_REPORT_ID      0x01
#define KBD_HID_DESC_LEN       30
#define KBD_HID_INPUT_LEN      11 /* 2-byte len + 1-byte report ID + 8-byte boot kbd */
#define KBD_HID_OUTPUT_LEN     4  /* 2-byte len + 1-byte report ID + 1-byte LEDs */
#define KBD_HID_TX_CAP         32
#define KBD_HID_RX_CAP         80

enum {
    KBD_PHASE_IDLE = 0,
    KBD_PHASE_SEND = 1,
    KBD_PHASE_RECV = 2,
};

enum {
    KBD_READ_INPUT = 0,
    KBD_READ_HID_DESC = 1,
    KBD_READ_REPORT_DESC = 2,
    KBD_READ_DATA = 3,
};

/* Standard USB HID 1.11 Boot Keyboard Report Descriptor with Report ID 1 (65 bytes). */
static const uint8_t kbd_hid_report_desc[65] = {
    0x05, 0x01,       /* Usage Page (Generic Desktop) */
    0x09, 0x06,       /* Usage (Keyboard) */
    0xa1, 0x01,       /* Collection (Application) */
    0x85, 0x01,       /*   Report ID (1) */
    0x05, 0x07,       /*   Usage Page (Keyboard/Keypad) */
    0x19, 0xe0,       /*   Usage Minimum (Left Control) */
    0x29, 0xe7,       /*   Usage Maximum (Right GUI) */
    0x15, 0x00,       /*   Logical Minimum (0) */
    0x25, 0x01,       /*   Logical Maximum (1) */
    0x75, 0x01,       /*   Report Size (1) */
    0x95, 0x08,       /*   Report Count (8) */
    0x81, 0x02,       /*   Input (Data, Var, Abs) -- Modifier byte */
    0x95, 0x01,       /*   Report Count (1) */
    0x75, 0x08,       /*   Report Size (8) */
    0x81, 0x01,       /*   Input (Const) -- Reserved byte */
    0x95, 0x05,       /*   Report Count (5) */
    0x75, 0x01,       /*   Report Size (1) */
    0x05, 0x08,       /*   Usage Page (LEDs) */
    0x19, 0x01,       /*   Usage Minimum (Num Lock) */
    0x29, 0x05,       /*   Usage Maximum (Kana) */
    0x91, 0x02,       /*   Output (Data, Var, Abs) -- LEDs */
    0x95, 0x01,       /*   Report Count (1) */
    0x75, 0x03,       /*   Report Size (3) */
    0x91, 0x01,       /*   Output (Const) -- LED padding */
    0x95, 0x06,       /*   Report Count (6) */
    0x75, 0x08,       /*   Report Size (8) */
    0x15, 0x00,       /*   Logical Minimum (0) */
    0x25, 0x65,       /*   Logical Maximum (101) */
    0x05, 0x07,       /*   Usage Page (Keyboard/Keypad) */
    0x19, 0x00,       /*   Usage Minimum (0) */
    0x29, 0x65,       /*   Usage Maximum (101) */
    0x81, 0x00,       /*   Input (Data, Array) -- 6 Keycodes */
    0xc0,             /* End Collection */
};

struct TB371FCKbdHidState {
    I2CSlave parent_obj;
    qemu_irq irq;
    uint32_t profile;

    bool attached;
    bool reset_out;
    bool reset_oe;
    bool wake_out;
    bool wake_oe;
    bool wire_reset_out;
    bool wire_reset_oe;
    bool wire_wake_out;
    bool wire_wake_oe;
    bool mcu_ready;

    uint8_t power_state;
    uint8_t led_state;
    bool reset_sentinel_pending;
    bool input_report_pending;
    uint8_t input_report[8];
    uint8_t data_report[KBD_HID_INPUT_LEN];
    uint8_t data_report_len;

    uint8_t phase;
    uint8_t read_target;
    uint8_t tx_buf[KBD_HID_TX_CAP];
    uint8_t tx_len;
    uint8_t rx_buf[KBD_HID_RX_CAP];
    uint8_t rx_len;
    uint8_t rx_pos;
    bool rx_consumes_input;

    uint64_t i2c_tx_count;
    uint64_t i2c_rx_count;
    uint64_t software_resets;
    uint64_t hardware_resets;
    uint64_t power_transitions;
    uint64_t reports_delivered;
};

static bool kbd_hid_compute_ready(const TB371FCKbdHidState *s)
{
    /*
     * TB371FC DTS: reset-gpios = <&tlmm 114 GPIO_ACTIVE_LOW>,
     * wake-gpios = <&tlmm 108 GPIO_ACTIVE_HIGH>.
     * Both pads must be driven physically high while cover is attached.
     */
    bool reset_deasserted = s->reset_oe && s->reset_out;
    bool wake_asserted = s->wake_oe && s->wake_out;

    return s->attached && reset_deasserted && wake_asserted;
}

static bool kbd_hid_irq_asserted(const TB371FCKbdHidState *s)
{
    return s->mcu_ready && s->power_state == KBD_HID_POWER_ON &&
           (s->reset_sentinel_pending || s->input_report_pending);
}

static void kbd_hid_update_irq(TB371FCKbdHidState *s)
{
    /* Active-low IRQ_TYPE_LEVEL_LOW on TLMM GPIO110: 0 = asserted, 1 = idle. */
    qemu_set_irq(s->irq, kbd_hid_irq_asserted(s) ? 0 : 1);
}

static void kbd_hid_protocol_clear(TB371FCKbdHidState *s)
{
    s->phase = KBD_PHASE_IDLE;
    s->read_target = KBD_READ_INPUT;
    memset(s->tx_buf, 0, sizeof(s->tx_buf));
    s->tx_len = 0;
    memset(s->rx_buf, 0, sizeof(s->rx_buf));
    s->rx_len = 0;
    s->rx_pos = 0;
    s->rx_consumes_input = false;
}

static void kbd_hid_mcu_por(TB371FCKbdHidState *s)
{
    s->power_state = KBD_HID_POWER_ON;
    s->led_state = 0;
    s->reset_sentinel_pending = false;
    s->input_report_pending = false;
    memset(s->input_report, 0, sizeof(s->input_report));
    memset(s->data_report, 0, sizeof(s->data_report));
    s->data_report_len = 0;
    kbd_hid_protocol_clear(s);
}

static void kbd_hid_sync_ready(TB371FCKbdHidState *s, bool count_hw_reset)
{
    bool was_ready = s->mcu_ready;
    bool now_ready = kbd_hid_compute_ready(s);

    s->mcu_ready = now_ready;
    if (was_ready != now_ready) {
        kbd_hid_mcu_por(s);
        if (now_ready && count_hw_reset) {
            s->hardware_resets++;
        }
    }
    kbd_hid_update_irq(s);
}

static void kbd_hid_fill_hid_descriptor(uint8_t out[KBD_HID_DESC_LEN])
{
    memset(out, 0, KBD_HID_DESC_LEN);
    stw_le_p(out + 0, KBD_HID_DESC_LEN);
    stw_le_p(out + 2, 0x0100); /* bcdVersion 1.00 */
    stw_le_p(out + 4, sizeof(kbd_hid_report_desc));
    stw_le_p(out + 6, KBD_HID_REG_REPORT_DSC);
    stw_le_p(out + 8, KBD_HID_REG_INPUT);
    stw_le_p(out + 10, KBD_HID_INPUT_LEN);
    stw_le_p(out + 12, KBD_HID_REG_OUTPUT);
    stw_le_p(out + 14, KBD_HID_OUTPUT_LEN);
    stw_le_p(out + 16, KBD_HID_REG_COMMAND);
    stw_le_p(out + 18, KBD_HID_REG_DATA);
    stw_le_p(out + 20, TB371FC_KBD_HID_VENDOR_ID);
    stw_le_p(out + 22, TB371FC_KBD_HID_PRODUCT_ID);
    stw_le_p(out + 24, TB371FC_KBD_HID_VERSION_ID);
    /* bytes 26..29 reserved = 0 */
}

static void kbd_hid_prepare_read_buffer(TB371FCKbdHidState *s)
{
    memset(s->rx_buf, 0, sizeof(s->rx_buf));
    s->rx_pos = 0;
    s->rx_consumes_input = false;

    switch (s->read_target) {
    case KBD_READ_HID_DESC:
        kbd_hid_fill_hid_descriptor(s->rx_buf);
        s->rx_len = KBD_HID_DESC_LEN;
        break;
    case KBD_READ_REPORT_DESC:
        memcpy(s->rx_buf, kbd_hid_report_desc, sizeof(kbd_hid_report_desc));
        s->rx_len = sizeof(kbd_hid_report_desc);
        break;
    case KBD_READ_DATA:
        if (s->data_report_len > 0 && s->data_report_len <= KBD_HID_INPUT_LEN) {
            memcpy(s->rx_buf, s->data_report, s->data_report_len);
            s->rx_len = s->data_report_len;
        } else {
            s->rx_len = 2;
        }
        break;
    case KBD_READ_INPUT:
    default:
        s->rx_consumes_input = true;
        if (s->reset_sentinel_pending) {
            /* HID-over-I2C v1.0 RESET completion sentinel: length 0x0000. */
            s->rx_buf[0] = 0x00;
            s->rx_buf[1] = 0x00;
            s->rx_len = 2;
        } else if (s->input_report_pending) {
            stw_le_p(s->rx_buf, KBD_HID_INPUT_LEN);
            s->rx_buf[2] = KBD_HID_REPORT_ID;
            memcpy(s->rx_buf + 3, s->input_report, sizeof(s->input_report));
            s->rx_len = KBD_HID_INPUT_LEN;
        } else {
            s->rx_buf[0] = 0x00;
            s->rx_buf[1] = 0x00;
            s->rx_len = 2;
        }
        break;
    }
}

static void kbd_hid_commit_tx(TB371FCKbdHidState *s)
{
    uint16_t reg;

    if (s->tx_len < 2) {
        return;
    }
    reg = lduw_le_p(s->tx_buf);
    switch (reg) {
    case KBD_HID_REG_DESC:
        s->read_target = KBD_READ_HID_DESC;
        break;
    case KBD_HID_REG_REPORT_DSC:
        s->read_target = KBD_READ_REPORT_DESC;
        break;
    case KBD_HID_REG_INPUT:
        s->read_target = KBD_READ_INPUT;
        break;
    case KBD_HID_REG_DATA:
        s->read_target = KBD_READ_DATA;
        break;
    case KBD_HID_REG_OUTPUT:
        if (s->tx_len >= 6 && lduw_le_p(s->tx_buf + 2) >= 4 &&
            s->tx_buf[4] == KBD_HID_REPORT_ID) {
            s->led_state = s->tx_buf[5] & 0x1f;
        }
        break;
    case KBD_HID_REG_COMMAND:
        if (s->tx_len >= 4) {
            uint8_t cmd_lo = s->tx_buf[2];
            uint8_t cmd_hi = s->tx_buf[3];
            uint8_t opcode = cmd_hi & 0x0f;

            switch (opcode) {
            case KBD_HID_OP_RESET:
                s->power_state = KBD_HID_POWER_ON;
                s->led_state = 0;
                s->input_report_pending = false;
                memset(s->input_report, 0, sizeof(s->input_report));
                s->reset_sentinel_pending = true;
                s->software_resets++;
                kbd_hid_update_irq(s);
                break;
            case KBD_HID_OP_SET_POWER: {
                uint8_t new_power = cmd_lo & 0x03;
                if (new_power <= KBD_HID_POWER_SLEEP &&
                    new_power != s->power_state) {
                    s->power_state = new_power;
                    s->power_transitions++;
                    kbd_hid_update_irq(s);
                }
                break;
            }
            case KBD_HID_OP_GET_REPORT:
                stw_le_p(s->data_report, KBD_HID_INPUT_LEN);
                s->data_report[2] = KBD_HID_REPORT_ID;
                memcpy(s->data_report + 3, s->input_report,
                       sizeof(s->input_report));
                s->data_report_len = KBD_HID_INPUT_LEN;
                s->read_target = KBD_READ_DATA;
                break;
            case KBD_HID_OP_SET_REPORT:
                /* Optional inline data register write: [06 00 len_lo len_hi id led] */
                if (s->tx_len >= 10 && lduw_le_p(s->tx_buf + 4) == KBD_HID_REG_DATA &&
                    s->tx_buf[8] == KBD_HID_REPORT_ID) {
                    s->led_state = s->tx_buf[9] & 0x1f;
                }
                break;
            default:
                break;
            }
        }
        break;
    default:
        s->read_target = KBD_READ_INPUT;
        break;
    }
}

static void kbd_hid_reset_pin_input(void *opaque, int n, int level)
{
    TB371FCKbdHidState *s = TB371FC_KBD_HID_REFERENCE(opaque);

    if (n == 0) {
        s->reset_out = !!level;
    } else {
        s->reset_oe = !!level;
    }
    kbd_hid_sync_ready(s, true);
}

static void kbd_hid_wake_pin_input(void *opaque, int n, int level)
{
    TB371FCKbdHidState *s = TB371FC_KBD_HID_REFERENCE(opaque);

    if (n == 0) {
        s->wake_out = !!level;
    } else {
        s->wake_oe = !!level;
    }
    kbd_hid_sync_ready(s, false);
}

static bool kbd_hid_rx_ready(void *opaque)
{
    TB371FCKbdHidState *s = TB371FC_KBD_HID_REFERENCE(opaque);

    return s->mcu_ready && s->phase == KBD_PHASE_RECV;
}

static int kbd_hid_event(I2CSlave *dev, enum i2c_event event)
{
    TB371FCKbdHidState *s = TB371FC_KBD_HID_REFERENCE(dev);

    switch (event) {
    case I2C_START_SEND:
        if (!s->mcu_ready) {
            return 1;
        }
        s->phase = KBD_PHASE_SEND;
        s->tx_len = 0;
        memset(s->tx_buf, 0, sizeof(s->tx_buf));
        s->read_target = KBD_READ_INPUT;
        return 0;
    case I2C_START_RECV:
        if (!s->mcu_ready) {
            return 1;
        }
        if (s->phase == KBD_PHASE_SEND) {
            kbd_hid_commit_tx(s);
        } else {
            s->read_target = KBD_READ_INPUT;
        }
        s->phase = KBD_PHASE_RECV;
        kbd_hid_prepare_read_buffer(s);
        return 0;
    case I2C_FINISH:
        if (s->phase == KBD_PHASE_SEND) {
            kbd_hid_commit_tx(s);
        } else if (s->phase == KBD_PHASE_RECV && s->rx_consumes_input &&
                   s->rx_pos >= 2) {
            if (s->reset_sentinel_pending) {
                s->reset_sentinel_pending = false;
                kbd_hid_update_irq(s);
            } else if (s->input_report_pending &&
                       s->rx_pos >= KBD_HID_INPUT_LEN) {
                s->input_report_pending = false;
                s->reports_delivered++;
                kbd_hid_update_irq(s);
            }
        }
        kbd_hid_protocol_clear(s);
        return 0;
    case I2C_NACK:
        return 0;
    default:
        return 1;
    }
}

static int kbd_hid_send(I2CSlave *dev, uint8_t byte)
{
    TB371FCKbdHidState *s = TB371FC_KBD_HID_REFERENCE(dev);

    if (!s->mcu_ready || s->phase != KBD_PHASE_SEND) {
        return 1;
    }
    if (s->tx_len < KBD_HID_TX_CAP) {
        s->tx_buf[s->tx_len++] = byte;
    }
    s->i2c_tx_count++;
    return 0;
}

static uint8_t kbd_hid_recv(I2CSlave *dev)
{
    TB371FCKbdHidState *s = TB371FC_KBD_HID_REFERENCE(dev);
    uint8_t value = 0x00;

    if (!kbd_hid_rx_ready(s)) {
        qemu_log_mask(LOG_GUEST_ERROR, TYPE_TB371FC_KBD_HID_REFERENCE
                      ": receive without controller qualification\n");
        return 0xff;
    }
    if (s->rx_pos < s->rx_len) {
        value = s->rx_buf[s->rx_pos];
    }
    if (s->rx_pos < UINT8_MAX) {
        s->rx_pos++;
    }
    s->i2c_rx_count++;
    return value;
}

static void kbd_hid_reset(DeviceState *dev)
{
    TB371FCKbdHidState *s = TB371FC_KBD_HID_REFERENCE(dev);

    s->mcu_ready = kbd_hid_compute_ready(s);
    kbd_hid_mcu_por(s);
    s->i2c_tx_count = 0;
    s->i2c_rx_count = 0;
    s->software_resets = 0;
    s->hardware_resets = 0;
    s->power_transitions = 0;
    s->reports_delivered = 0;
    kbd_hid_update_irq(s);
}

static int kbd_hid_pre_save(void *opaque)
{
    TB371FCKbdHidState *s = opaque;

    s->wire_reset_out = s->reset_out;
    s->wire_reset_oe = s->reset_oe;
    s->wire_wake_out = s->wake_out;
    s->wire_wake_oe = s->wake_oe;
    return 0;
}

static int kbd_hid_post_load(void *opaque, int version_id)
{
    TB371FCKbdHidState *s = opaque;

    (void)version_id;
    if (I2C_SLAVE(s)->address != TB371FC_KBD_HID_I2C_ADDRESS ||
        s->wire_reset_out != s->reset_out || s->wire_reset_oe != s->reset_oe ||
        s->wire_wake_out != s->wake_out || s->wire_wake_oe != s->wake_oe ||
        s->mcu_ready != kbd_hid_compute_ready(s) ||
        s->power_state > KBD_HID_POWER_SLEEP ||
        (s->led_state & ~0x1f) != 0 ||
        s->phase > KBD_PHASE_RECV ||
        s->read_target > KBD_READ_DATA ||
        s->tx_len > KBD_HID_TX_CAP ||
        s->rx_len > KBD_HID_RX_CAP ||
        s->data_report_len > KBD_HID_INPUT_LEN) {
        error_report(TYPE_TB371FC_KBD_HID_REFERENCE ": invalid migration state");
        return -EINVAL;
    }
    kbd_hid_update_irq(s);
    return 0;
}

static const VMStateDescription kbd_hid_vmstate = {
    .name = TYPE_TB371FC_KBD_HID_REFERENCE,
    .version_id = 1,
    .minimum_version_id = 1,
    .pre_save = kbd_hid_pre_save,
    .post_load = kbd_hid_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(profile, TB371FCKbdHidState),
        VMSTATE_I2C_SLAVE(parent_obj, TB371FCKbdHidState),
        VMSTATE_BOOL(attached, TB371FCKbdHidState),
        VMSTATE_BOOL(wire_reset_out, TB371FCKbdHidState),
        VMSTATE_BOOL(wire_reset_oe, TB371FCKbdHidState),
        VMSTATE_BOOL(wire_wake_out, TB371FCKbdHidState),
        VMSTATE_BOOL(wire_wake_oe, TB371FCKbdHidState),
        VMSTATE_BOOL(mcu_ready, TB371FCKbdHidState),
        VMSTATE_UINT8(power_state, TB371FCKbdHidState),
        VMSTATE_UINT8(led_state, TB371FCKbdHidState),
        VMSTATE_BOOL(reset_sentinel_pending, TB371FCKbdHidState),
        VMSTATE_BOOL(input_report_pending, TB371FCKbdHidState),
        VMSTATE_UINT8_ARRAY(input_report, TB371FCKbdHidState, 8),
        VMSTATE_UINT8_ARRAY(data_report, TB371FCKbdHidState, KBD_HID_INPUT_LEN),
        VMSTATE_UINT8(data_report_len, TB371FCKbdHidState),
        VMSTATE_UINT8(phase, TB371FCKbdHidState),
        VMSTATE_UINT8(read_target, TB371FCKbdHidState),
        VMSTATE_UINT8_ARRAY(tx_buf, TB371FCKbdHidState, KBD_HID_TX_CAP),
        VMSTATE_UINT8(tx_len, TB371FCKbdHidState),
        VMSTATE_UINT8_ARRAY(rx_buf, TB371FCKbdHidState, KBD_HID_RX_CAP),
        VMSTATE_UINT8(rx_len, TB371FCKbdHidState),
        VMSTATE_UINT8(rx_pos, TB371FCKbdHidState),
        VMSTATE_BOOL(rx_consumes_input, TB371FCKbdHidState),
        VMSTATE_UINT64(i2c_tx_count, TB371FCKbdHidState),
        VMSTATE_UINT64(i2c_rx_count, TB371FCKbdHidState),
        VMSTATE_UINT64(software_resets, TB371FCKbdHidState),
        VMSTATE_UINT64(hardware_resets, TB371FCKbdHidState),
        VMSTATE_UINT64(power_transitions, TB371FCKbdHidState),
        VMSTATE_UINT64(reports_delivered, TB371FCKbdHidState),
        VMSTATE_END_OF_LIST()
    },
};

static bool kbd_hid_get_attached(Object *obj, Error **errp)
{
    (void)errp;
    return TB371FC_KBD_HID_REFERENCE(obj)->attached;
}

static void kbd_hid_set_attached(Object *obj, bool value, Error **errp)
{
    TB371FCKbdHidState *s = TB371FC_KBD_HID_REFERENCE(obj);

    (void)errp;
    if (s->attached != value) {
        s->attached = value;
        kbd_hid_sync_ready(s, false);
    }
}

static char *kbd_hid_get_inject_report(Object *obj, Error **errp)
{
    TB371FCKbdHidState *s = TB371FC_KBD_HID_REFERENCE(obj);
    GString *str = g_string_sized_new(16);
    unsigned i;

    (void)errp;
    for (i = 0; i < sizeof(s->input_report); i++) {
        g_string_append_printf(str, "%02x", s->input_report[i]);
    }
    return g_string_free(str, false);
}

static void kbd_hid_set_inject_report(Object *obj, const char *value,
                                      Error **errp)
{
    TB371FCKbdHidState *s = TB371FC_KBD_HID_REFERENCE(obj);
    uint8_t bytes[8];
    unsigned i;

    if (!s->mcu_ready || s->power_state != KBD_HID_POWER_ON) {
        error_setg(errp, "keyboard cover is detached or held in reset/sleep");
        return;
    }
    /*
     * A single report slot backs the input register. Do not lose a key
     * transition or let a read of an older snapshot consume a new report.
     * The producer may retry after STOP and consumption of the pending data.
     */
    if (s->input_report_pending || s->reset_sentinel_pending ||
        (s->phase == KBD_PHASE_RECV && s->rx_consumes_input)) {
        error_setg(errp, "keyboard cover input is busy");
        return;
    }
    if (strlen(value) != 16) {
        error_setg(errp, "inject-key-report requires exactly 16 hex chars (8 bytes)");
        return;
    }
    for (i = 0; i < 8; i++) {
        int hi = g_ascii_xdigit_value(value[2 * i]);
        int lo = g_ascii_xdigit_value(value[2 * i + 1]);
        if (hi < 0 || lo < 0) {
            error_setg(errp, "inject-key-report contains non-hex characters");
            return;
        }
        bytes[i] = (uint8_t)((hi << 4) | lo);
    }
    memcpy(s->input_report, bytes, sizeof(bytes));
    s->input_report_pending = true;
    kbd_hid_update_irq(s);
}

enum {
    GET_VENDOR_ID,
    GET_PRODUCT_ID,
    GET_VERSION_ID,
    GET_HID_DESC_LEN,
    GET_REPORT_DESC_LEN,
    GET_POWER_STATE,
    GET_LED_STATE,
    GET_I2C_TX_COUNT,
    GET_I2C_RX_COUNT,
    GET_SOFTWARE_RESETS,
    GET_HARDWARE_RESETS,
    GET_POWER_TRANSITIONS,
    GET_REPORTS_DELIVERED,
    GET_SYNTHETIC_ONLY,
    GET_FALSE,
    GET_MCU_READY,
    GET_IRQ_ASSERTED,
    GET_RESET_SENTINEL_PENDING,
    GET_INPUT_REPORT_PENDING,
};

static void kbd_hid_get_uint(Object *obj, Visitor *v, const char *name,
                             void *opaque, Error **errp)
{
    TB371FCKbdHidState *s = TB371FC_KBD_HID_REFERENCE(obj);
    uint64_t value;

    switch ((uintptr_t)opaque) {
    case GET_VENDOR_ID: value = TB371FC_KBD_HID_VENDOR_ID; break;
    case GET_PRODUCT_ID: value = TB371FC_KBD_HID_PRODUCT_ID; break;
    case GET_VERSION_ID: value = TB371FC_KBD_HID_VERSION_ID; break;
    case GET_HID_DESC_LEN: value = KBD_HID_DESC_LEN; break;
    case GET_REPORT_DESC_LEN: value = sizeof(kbd_hid_report_desc); break;
    case GET_POWER_STATE: value = s->power_state; break;
    case GET_LED_STATE: value = s->led_state; break;
    case GET_I2C_TX_COUNT: value = s->i2c_tx_count; break;
    case GET_I2C_RX_COUNT: value = s->i2c_rx_count; break;
    case GET_SOFTWARE_RESETS: value = s->software_resets; break;
    case GET_HARDWARE_RESETS: value = s->hardware_resets; break;
    case GET_POWER_TRANSITIONS: value = s->power_transitions; break;
    case GET_REPORTS_DELIVERED: value = s->reports_delivered; break;
    default: g_assert_not_reached();
    }
    visit_type_uint64(v, name, &value, errp);
}

static void kbd_hid_get_bool(Object *obj, Visitor *v, const char *name,
                             void *opaque, Error **errp)
{
    TB371FCKbdHidState *s = TB371FC_KBD_HID_REFERENCE(obj);
    bool value;

    switch ((uintptr_t)opaque) {
    case GET_SYNTHETIC_ONLY: value = true; break;
    case GET_FALSE: value = false; break;
    case GET_MCU_READY: value = s->mcu_ready; break;
    case GET_IRQ_ASSERTED: value = kbd_hid_irq_asserted(s); break;
    case GET_RESET_SENTINEL_PENDING: value = s->reset_sentinel_pending; break;
    case GET_INPUT_REPORT_PENDING: value = s->input_report_pending; break;
    default: g_assert_not_reached();
    }
    visit_type_bool(v, name, &value, errp);
}

static void kbd_hid_init(Object *obj)
{
    TB371FCKbdHidState *s = TB371FC_KBD_HID_REFERENCE(obj);
    static const struct {
        const char *name;
        unsigned id;
    } ints[] = {
        { "vendor-id", GET_VENDOR_ID },
        { "product-id", GET_PRODUCT_ID },
        { "version-id", GET_VERSION_ID },
        { "hid-desc-length", GET_HID_DESC_LEN },
        { "report-desc-length", GET_REPORT_DESC_LEN },
        { "power-state", GET_POWER_STATE },
        { "led-state", GET_LED_STATE },
        { "i2c-tx-count", GET_I2C_TX_COUNT },
        { "i2c-rx-count", GET_I2C_RX_COUNT },
        { "software-resets", GET_SOFTWARE_RESETS },
        { "hardware-resets", GET_HARDWARE_RESETS },
        { "power-transitions", GET_POWER_TRANSITIONS },
        { "reports-delivered", GET_REPORTS_DELIVERED },
    }, bools[] = {
        { "synthetic-reference-only", GET_SYNTHETIC_ONLY },
        { "mcu-firmware-modeled", GET_FALSE },
        { "pogo-power-modeled", GET_FALSE },
        { "mcu-ready", GET_MCU_READY },
        { "irq-asserted", GET_IRQ_ASSERTED },
        { "reset-sentinel-pending", GET_RESET_SENTINEL_PENDING },
        { "input-report-pending", GET_INPUT_REPORT_PENDING },
    };
    unsigned i;

    s->attached = true;
    qdev_init_gpio_out_named(DEVICE(obj), &s->irq, "irq", 1);
    qdev_init_gpio_in_named(DEVICE(obj), kbd_hid_reset_pin_input,
                            "reset-pin", 2);
    qdev_init_gpio_in_named(DEVICE(obj), kbd_hid_wake_pin_input,
                            "wake-pin", 2);
    object_property_add_bool(obj, "attached",
                             kbd_hid_get_attached, kbd_hid_set_attached);
    object_property_add_str(obj, "inject-key-report",
                            kbd_hid_get_inject_report,
                            kbd_hid_set_inject_report);
    for (i = 0; i < ARRAY_SIZE(ints); i++) {
        object_property_add(obj, ints[i].name, "uint64", kbd_hid_get_uint,
                            NULL, NULL, (void *)(uintptr_t)ints[i].id);
    }
    for (i = 0; i < ARRAY_SIZE(bools); i++) {
        object_property_add(obj, bools[i].name, "bool", kbd_hid_get_bool,
                            NULL, NULL, (void *)(uintptr_t)bools[i].id);
    }
}

static void kbd_hid_realize(DeviceState *dev, Error **errp)
{
    TB371FCKbdHidState *s = TB371FC_KBD_HID_REFERENCE(dev);
    BusState *bus = qdev_get_parent_bus(dev);
    uint8_t addr = I2C_SLAVE(s)->address;

    if (!bus || !object_dynamic_cast(OBJECT(bus->parent),
                                     TYPE_QCOM_SM8250_GENI_I2C) ||
        !object_property_get_bool(OBJECT(bus->parent), "kbd-hid-reference",
                                  errp)) {
        error_setg(errp, TYPE_TB371FC_KBD_HID_REFERENCE
                   ": requires the explicit GENI SE13 keyboard HID reference bus");
        return;
    }
    if (addr != TB371FC_KBD_HID_I2C_ADDRESS) {
        error_setg(errp, TYPE_TB371FC_KBD_HID_REFERENCE
                   ": address must be 0x60");
        return;
    }
    s->profile = TB371FC_KBD_HID_PROFILE_ID;
    kbd_hid_reset(dev);
    qcom_geni_i2c_bind_rx_ready(QCOM_SM8250_GENI_I2C(bus->parent),
                                kbd_hid_rx_ready, s);
}

static void kbd_hid_class_init(ObjectClass *klass, const void *data)
{
    I2CSlaveClass *sc = I2C_SLAVE_CLASS(klass);
    DeviceClass *dc = DEVICE_CLASS(klass);

    (void)data;
    dc->user_creatable = false;
    dc->desc = "Lenovo TB371FC Keyboard Cover synthetic-reference I2C-HID v1.0 endpoint";
    dc->realize = kbd_hid_realize;
    dc->vmsd = &kbd_hid_vmstate;
    device_class_set_legacy_reset(dc, kbd_hid_reset);
    sc->event = kbd_hid_event;
    sc->send = kbd_hid_send;
    sc->recv = kbd_hid_recv;
}

static const TypeInfo kbd_hid_type = {
    .name = TYPE_TB371FC_KBD_HID_REFERENCE,
    .parent = TYPE_I2C_SLAVE,
    .instance_size = sizeof(TB371FCKbdHidState),
    .instance_init = kbd_hid_init,
    .class_init = kbd_hid_class_init,
};

static void kbd_hid_register_types(void)
{
    type_register_static(&kbd_hid_type);
}

type_init(kbd_hid_register_types)
