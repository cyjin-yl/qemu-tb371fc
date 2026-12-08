/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * NXP CTN730 NFC Wireless Charging Transmitter (WLC-Host) synthetic-reference
 * I2C endpoint for the Lenovo TB371FC board.
 *
 * Wire protocol follows the public ChromiumOS EC CTN730 WLC-Host framing
 * (driver/nfc/ctn730.h / ctn730.c):
 *   - Byte 0: [7:6] message_type (0=CMD, 1=RSP, 2=EVT) | [5:0] instruction
 *   - Byte 1: payload length
 *   - Bytes 2..: payload
 *   - Supports both split 2-byte header + N-byte payload I2C reads and single
 *     (2+N)-byte I2C reads, gated by active-high TLMM GPIO111 level IRQ.
 *
 * Board GPIO wiring follows live physical TB371FC Round 7/8 DT verification:
 *   - GENI SE1 (0x00984000, wrapper 0 S1, SPI 602, SMMU SID 0x5a3), addr 0x28
 *   - enable-gpios: TLMM GPIO160 active-high (0x0f1a0000)
 *   - reset-gpios : TLMM GPIO84  active-high (0x0f954000)
 *   - irq         : TLMM GPIO111 active-high level (0x0f96f000)
 *
 * Scope is strictly synthetic-reference digital WLC-Host protocol: no 13.56 MHz
 * RF field, analog coil coupling, power transfer, or Cortex-M0 firmware
 * execution is claimed.
 */
#include "qemu/osdep.h"
#include "hw/i2c/ctn730-reference.h"
#include "hw/misc/qcom-sm8250-geni-i2c.h"
#include "hw/core/irq.h"
#include "migration/vmstate.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "qemu/bswap.h"
#include "qemu/error-report.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "system/runstate.h"

/* Message types (bits [7:6] of byte 0) */
#define CTN730_MT_CMD   0x00
#define CTN730_MT_RSP   0x40
#define CTN730_MT_EVT   0x80

/* WLC-Host instruction codes (bits [5:0] of byte 0) */
#define CTN730_INSTR_RESET           0x00
#define CTN730_INSTR_BIST            0x06
#define CTN730_INSTR_CHG_ENABLE      0x10
#define CTN730_INSTR_CHG_DISABLE     0x11
#define CTN730_INSTR_DEVICE_STATE    0x12
#define CTN730_INSTR_CHARGING_STATE  0x14
#define CTN730_INSTR_CHARGING_INFO   0x15

/* Status codes */
#define CTN730_STATUS_OK             0x00
#define CTN730_STATUS_PARAM_ERR      0x01
#define CTN730_STATUS_STATE_ERR      0x02
#define CTN730_STATUS_VALUE_ERR      0x03
#define CTN730_STATUS_REJECTED       0x04

/* Operating modes */
#define CTN730_MODE_NORMAL           0x00
#define CTN730_MODE_DOWNLOAD         0x01

/* Device & charging event payloads */
#define CTN730_DEV_STATE_DOCKED      0x04
#define CTN730_DEV_STATE_UNDOCKED    0x05
#define CTN730_CHG_STATE_STARTED     0x00
#define CTN730_CHG_STATE_STOPPED     0x02

/* BIST subcommands */
#define CTN730_BIST_RF_ON            0x01
#define CTN730_BIST_RF_OFF           0x02
#define CTN730_BIST_DEV_ACT_TEST     0x04

#define CTN730_QUEUE_DEPTH           4
#define CTN730_MSG_CAP               16
#define CTN730_TX_CAP                32

enum {
    CTN730_PHASE_IDLE = 0,
    CTN730_PHASE_SEND = 1,
    CTN730_PHASE_RECV = 2,
};

struct CTN730State {
    I2CSlave parent_obj;
    qemu_irq irq;
    uint32_t profile;

    /* Live TLMM pad inputs (not serialized directly; validated via wire_*) */
    bool en_out;
    bool en_oe;
    bool rst_out;
    bool rst_oe;
    bool wire_en_out;
    bool wire_en_oe;
    bool wire_rst_out;
    bool wire_rst_oe;
    bool in_reset;
    bool mcu_ready;

    /* Functional WLC-Host state */
    uint8_t mode;
    bool charging_enabled;
    bool pen_docked;
    bool charging_active;
    uint8_t pen_battery_pct;
    uint16_t poll_interval_ms;

    /* Outbound response/event FIFO (up to 4 queued messages x 16B) */
    uint8_t msg_queue[CTN730_QUEUE_DEPTH * CTN730_MSG_CAP];
    uint8_t msg_lens[CTN730_QUEUE_DEPTH];
    uint8_t q_head;
    uint8_t q_count;
    uint8_t cur_offset;

    /* Active I2C transaction buffers */
    uint8_t phase;
    uint8_t tx_buf[CTN730_TX_CAP];
    uint8_t tx_len;

    /* Telemetry counters */
    uint64_t i2c_tx_count;
    uint64_t i2c_rx_count;
    uint64_t commands_processed;
    uint64_t messages_delivered;
    uint64_t software_resets;
    uint64_t hardware_resets;
};

static bool ctn730_compute_enabled(const CTN730State *s)
{
    return s->en_oe && s->en_out;
}

static bool ctn730_compute_reset(const CTN730State *s)
{
    return s->rst_oe && s->rst_out;
}

static bool ctn730_compute_ready(const CTN730State *s)
{
    return ctn730_compute_enabled(s) && !ctn730_compute_reset(s);
}

static bool ctn730_irq_asserted(const CTN730State *s)
{
    return s->mcu_ready && s->q_count > 0;
}

static void ctn730_update_irq(CTN730State *s)
{
    /* Active-high IRQ_TYPE_LEVEL_HIGH on TLMM GPIO111: 1 = pending, 0 = idle. */
    qemu_set_irq(s->irq, ctn730_irq_asserted(s) ? 1 : 0);
}

static void ctn730_queue_clear(CTN730State *s)
{
    memset(s->msg_queue, 0, sizeof(s->msg_queue));
    memset(s->msg_lens, 0, sizeof(s->msg_lens));
    s->q_head = 0;
    s->q_count = 0;
    s->cur_offset = 0;
}

static void ctn730_protocol_clear(CTN730State *s)
{
    s->phase = CTN730_PHASE_IDLE;
    memset(s->tx_buf, 0, sizeof(s->tx_buf));
    s->tx_len = 0;
}

static void ctn730_enqueue_msg(CTN730State *s, uint8_t msg_type, uint8_t instr,
                               const uint8_t *payload, uint8_t len)
{
    unsigned slot;
    uint8_t *dst;

    if (len + 2 > CTN730_MSG_CAP) {
        return;
    }
    if (s->q_count >= CTN730_QUEUE_DEPTH) {
        /* Drop oldest unread message if queue saturates. */
        s->q_head = (s->q_head + 1) % CTN730_QUEUE_DEPTH;
        s->q_count--;
        s->cur_offset = 0;
    }
    slot = (s->q_head + s->q_count) % CTN730_QUEUE_DEPTH;
    dst = &s->msg_queue[slot * CTN730_MSG_CAP];
    memset(dst, 0, CTN730_MSG_CAP);
    dst[0] = (msg_type & 0xc0) | (instr & 0x3f);
    dst[1] = len;
    if (len > 0 && payload) {
        memcpy(dst + 2, payload, len);
    }
    s->msg_lens[slot] = (uint8_t)(len + 2);
    s->q_count++;
    ctn730_update_irq(s);
}

static void ctn730_enqueue_reset_evt(CTN730State *s, uint8_t mode)
{
    if (mode == CTN730_MODE_DOWNLOAD) {
        uint8_t payload[2] = { 0x01, 0x00 }; /* DOWNLOAD_MODE, INTENDED */
        ctn730_enqueue_msg(s, CTN730_MT_EVT, CTN730_INSTR_RESET, payload, 2);
    } else {
        uint8_t payload[3] = {
            0x00, /* NORMAL_MODE */
            (uint8_t)(CTN730_FW_VERSION >> 8),
            (uint8_t)(CTN730_FW_VERSION & 0xff),
        };
        ctn730_enqueue_msg(s, CTN730_MT_EVT, CTN730_INSTR_RESET, payload, 3);
    }
}

static void ctn730_mcu_por(CTN730State *s)
{
    s->mode = CTN730_MODE_NORMAL;
    s->charging_enabled = false;
    s->charging_active = false;
    s->poll_interval_ms = 0;
    ctn730_queue_clear(s);
    ctn730_protocol_clear(s);
}

static void ctn730_sync_ready(CTN730State *s)
{
    bool was_reset = s->in_reset;
    bool now_reset = ctn730_compute_reset(s);
    bool was_ready = s->mcu_ready;
    bool now_ready = ctn730_compute_ready(s);

    s->in_reset = now_reset;
    if (now_reset && !was_reset) {
        s->hardware_resets++;
    }
    s->mcu_ready = now_ready;
    if (was_ready != now_ready) {
        ctn730_mcu_por(s);
        if (now_ready) {
            ctn730_enqueue_reset_evt(s, CTN730_MODE_NORMAL);
        }
    }
    ctn730_update_irq(s);
}

static void ctn730_en_pin_input(void *opaque, int n, int level)
{
    CTN730State *s = CTN730_REFERENCE(opaque);

    if (n == 0) {
        s->en_out = !!level;
    } else {
        s->en_oe = !!level;
    }
    if (runstate_check(RUN_STATE_INMIGRATE)) {
        return;
    }
    ctn730_sync_ready(s);
}

static void ctn730_rst_pin_input(void *opaque, int n, int level)
{
    CTN730State *s = CTN730_REFERENCE(opaque);

    if (n == 0) {
        s->rst_out = !!level;
    } else {
        s->rst_oe = !!level;
    }
    if (runstate_check(RUN_STATE_INMIGRATE)) {
        return;
    }
    ctn730_sync_ready(s);
}

static void ctn730_process_command(CTN730State *s)
{
    uint8_t msg_type, instr, len;
    const uint8_t *payload;
    uint8_t status;

    if (s->tx_len < 2) {
        return;
    }
    msg_type = s->tx_buf[0] & 0xc0;
    instr = s->tx_buf[0] & 0x3f;
    len = s->tx_buf[1];
    if (msg_type != CTN730_MT_CMD || s->tx_len < (unsigned)(len + 2)) {
        status = CTN730_STATUS_PARAM_ERR;
        ctn730_enqueue_msg(s, CTN730_MT_RSP, instr, &status, 1);
        return;
    }
    payload = s->tx_buf + 2;
    s->commands_processed++;

    switch (instr) {
    case CTN730_INSTR_RESET:
        if (len != 1 || payload[0] > CTN730_MODE_DOWNLOAD) {
            status = CTN730_STATUS_PARAM_ERR;
            ctn730_enqueue_msg(s, CTN730_MT_RSP, instr, &status, 1);
            return;
        }
        s->mode = payload[0];
        s->charging_enabled = false;
        s->charging_active = false;
        s->poll_interval_ms = 0;
        s->software_resets++;
        ctn730_queue_clear(s);
        status = CTN730_STATUS_OK;
        ctn730_enqueue_msg(s, CTN730_MT_RSP, instr, &status, 1);
        ctn730_enqueue_reset_evt(s, s->mode);
        break;

    case CTN730_INSTR_CHG_ENABLE:
        if (len != 2) {
            status = CTN730_STATUS_PARAM_ERR;
            ctn730_enqueue_msg(s, CTN730_MT_RSP, instr, &status, 1);
            return;
        }
        if (s->mode != CTN730_MODE_NORMAL) {
            status = CTN730_STATUS_STATE_ERR;
            ctn730_enqueue_msg(s, CTN730_MT_RSP, instr, &status, 1);
            return;
        }
        s->poll_interval_ms = lduw_le_p(payload);
        s->charging_enabled = true;
        status = CTN730_STATUS_OK;
        ctn730_enqueue_msg(s, CTN730_MT_RSP, instr, &status, 1);
        if (s->pen_docked) {
            uint8_t st = CTN730_CHG_STATE_STARTED;
            s->charging_active = true;
            ctn730_enqueue_msg(s, CTN730_MT_EVT, CTN730_INSTR_CHARGING_STATE,
                               &st, 1);
        }
        break;

    case CTN730_INSTR_CHG_DISABLE:
        if (len != 0) {
            status = CTN730_STATUS_PARAM_ERR;
            ctn730_enqueue_msg(s, CTN730_MT_RSP, instr, &status, 1);
            return;
        }
        s->charging_enabled = false;
        s->charging_active = false;
        status = CTN730_STATUS_OK;
        ctn730_enqueue_msg(s, CTN730_MT_RSP, instr, &status, 1);
        break;

    case CTN730_INSTR_CHARGING_INFO: {
        uint8_t rsp[2];
        if (len != 0) {
            rsp[0] = CTN730_STATUS_PARAM_ERR;
            rsp[1] = 0;
        } else if (s->mode != CTN730_MODE_NORMAL || !s->pen_docked) {
            rsp[0] = CTN730_STATUS_STATE_ERR;
            rsp[1] = 0;
        } else {
            rsp[0] = CTN730_STATUS_OK;
            rsp[1] = s->pen_battery_pct;
        }
        ctn730_enqueue_msg(s, CTN730_MT_RSP, instr, rsp, 2);
        break;
    }

    case CTN730_INSTR_BIST:
        if (len != 1) {
            status = CTN730_STATUS_PARAM_ERR;
        } else if (payload[0] == CTN730_BIST_RF_ON ||
                   payload[0] == CTN730_BIST_RF_OFF ||
                   payload[0] == CTN730_BIST_DEV_ACT_TEST) {
            status = CTN730_STATUS_OK;
        } else {
            status = CTN730_STATUS_VALUE_ERR;
        }
        ctn730_enqueue_msg(s, CTN730_MT_RSP, instr, &status, 1);
        break;

    default:
        status = CTN730_STATUS_REJECTED;
        ctn730_enqueue_msg(s, CTN730_MT_RSP, instr, &status, 1);
        break;
    }
}

static bool ctn730_rx_ready(void *opaque)
{
    CTN730State *s = CTN730_REFERENCE(opaque);

    return s->mcu_ready && s->phase == CTN730_PHASE_RECV;
}

static int ctn730_event(I2CSlave *dev, enum i2c_event event)
{
    CTN730State *s = CTN730_REFERENCE(dev);

    switch (event) {
    case I2C_START_SEND:
        if (!s->mcu_ready) {
            return 1;
        }
        s->phase = CTN730_PHASE_SEND;
        s->tx_len = 0;
        memset(s->tx_buf, 0, sizeof(s->tx_buf));
        return 0;
    case I2C_START_RECV:
        if (!s->mcu_ready) {
            return 1;
        }
        if (s->phase == CTN730_PHASE_SEND) {
            ctn730_process_command(s);
        }
        s->phase = CTN730_PHASE_RECV;
        return 0;
    case I2C_FINISH:
        if (s->phase == CTN730_PHASE_SEND) {
            ctn730_process_command(s);
        } else if (s->phase == CTN730_PHASE_RECV && s->q_count > 0) {
            if (s->cur_offset >= s->msg_lens[s->q_head]) {
                memset(&s->msg_queue[s->q_head * CTN730_MSG_CAP], 0,
                       CTN730_MSG_CAP);
                s->msg_lens[s->q_head] = 0;
                s->q_head = (s->q_head + 1) % CTN730_QUEUE_DEPTH;
                s->q_count--;
                s->cur_offset = 0;
                s->messages_delivered++;
                ctn730_update_irq(s);
            }
        }
        ctn730_protocol_clear(s);
        return 0;
    case I2C_NACK:
        return 0;
    default:
        return 1;
    }
}

static int ctn730_send(I2CSlave *dev, uint8_t byte)
{
    CTN730State *s = CTN730_REFERENCE(dev);

    if (!s->mcu_ready || s->phase != CTN730_PHASE_SEND) {
        return 1;
    }
    if (s->tx_len < CTN730_TX_CAP) {
        s->tx_buf[s->tx_len++] = byte;
    }
    s->i2c_tx_count++;
    return 0;
}

static uint8_t ctn730_recv(I2CSlave *dev)
{
    CTN730State *s = CTN730_REFERENCE(dev);
    uint8_t value = 0x00;

    if (!ctn730_rx_ready(s)) {
        qemu_log_mask(LOG_GUEST_ERROR, TYPE_CTN730_REFERENCE
                      ": receive without controller qualification\n");
        return 0xff;
    }
    if (s->q_count > 0 && s->cur_offset < s->msg_lens[s->q_head]) {
        value = s->msg_queue[s->q_head * CTN730_MSG_CAP + s->cur_offset];
        s->cur_offset++;
    }
    s->i2c_rx_count++;
    return value;
}

static void ctn730_reset(DeviceState *dev)
{
    CTN730State *s = CTN730_REFERENCE(dev);

    s->in_reset = ctn730_compute_reset(s);
    s->mcu_ready = ctn730_compute_ready(s);
    s->pen_docked = false;
    s->pen_battery_pct = 75;
    ctn730_mcu_por(s);
    s->i2c_tx_count = 0;
    s->i2c_rx_count = 0;
    s->commands_processed = 0;
    s->messages_delivered = 0;
    s->software_resets = 0;
    s->hardware_resets = 0;
    ctn730_update_irq(s);
}

static int ctn730_pre_save(void *opaque)
{
    CTN730State *s = opaque;

    s->wire_en_out = s->en_out;
    s->wire_en_oe = s->en_oe;
    s->wire_rst_out = s->rst_out;
    s->wire_rst_oe = s->rst_oe;
    return 0;
}

static int ctn730_post_load(void *opaque, int version_id)
{
    CTN730State *s = opaque;
    unsigned i;

    (void)version_id;
    if (I2C_SLAVE(s)->address != CTN730_I2C_ADDRESS ||
        s->wire_en_out != s->en_out || s->wire_en_oe != s->en_oe ||
        s->wire_rst_out != s->rst_out || s->wire_rst_oe != s->rst_oe ||
        s->in_reset != ctn730_compute_reset(s) ||
        s->mcu_ready != ctn730_compute_ready(s) ||
        s->mode > CTN730_MODE_DOWNLOAD ||
        s->pen_battery_pct > 100 ||
        s->q_head >= CTN730_QUEUE_DEPTH ||
        s->q_count > CTN730_QUEUE_DEPTH ||
        s->cur_offset > CTN730_MSG_CAP ||
        s->phase > CTN730_PHASE_RECV ||
        s->tx_len > CTN730_TX_CAP) {
        goto bad;
    }
    for (i = 0; i < CTN730_QUEUE_DEPTH; i++) {
        if (s->msg_lens[i] > CTN730_MSG_CAP) {
            goto bad;
        }
    }
    if (!s->mcu_ready &&
        (s->q_count != 0 || s->charging_enabled || s->charging_active ||
         s->phase != CTN730_PHASE_IDLE)) {
        goto bad;
    }
    ctn730_update_irq(s);
    return 0;

bad:
    error_report(TYPE_CTN730_REFERENCE ": invalid migration state");
    return -EINVAL;
}

static const VMStateDescription ctn730_vmstate = {
    .name = TYPE_CTN730_REFERENCE,
    .version_id = 1,
    .minimum_version_id = 1,
    .pre_save = ctn730_pre_save,
    .post_load = ctn730_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(profile, CTN730State),
        VMSTATE_I2C_SLAVE(parent_obj, CTN730State),
        VMSTATE_BOOL(wire_en_out, CTN730State),
        VMSTATE_BOOL(wire_en_oe, CTN730State),
        VMSTATE_BOOL(wire_rst_out, CTN730State),
        VMSTATE_BOOL(wire_rst_oe, CTN730State),
        VMSTATE_BOOL(in_reset, CTN730State),
        VMSTATE_BOOL(mcu_ready, CTN730State),
        VMSTATE_UINT8(mode, CTN730State),
        VMSTATE_BOOL(charging_enabled, CTN730State),
        VMSTATE_BOOL(pen_docked, CTN730State),
        VMSTATE_BOOL(charging_active, CTN730State),
        VMSTATE_UINT8(pen_battery_pct, CTN730State),
        VMSTATE_UINT16(poll_interval_ms, CTN730State),
        VMSTATE_UINT8_ARRAY(msg_queue, CTN730State,
                            CTN730_QUEUE_DEPTH * CTN730_MSG_CAP),
        VMSTATE_UINT8_ARRAY(msg_lens, CTN730State, CTN730_QUEUE_DEPTH),
        VMSTATE_UINT8(q_head, CTN730State),
        VMSTATE_UINT8(q_count, CTN730State),
        VMSTATE_UINT8(cur_offset, CTN730State),
        VMSTATE_UINT8(phase, CTN730State),
        VMSTATE_UINT8_ARRAY(tx_buf, CTN730State, CTN730_TX_CAP),
        VMSTATE_UINT8(tx_len, CTN730State),
        VMSTATE_UINT64(i2c_tx_count, CTN730State),
        VMSTATE_UINT64(i2c_rx_count, CTN730State),
        VMSTATE_UINT64(commands_processed, CTN730State),
        VMSTATE_UINT64(messages_delivered, CTN730State),
        VMSTATE_UINT64(software_resets, CTN730State),
        VMSTATE_UINT64(hardware_resets, CTN730State),
        VMSTATE_END_OF_LIST()
    },
};

static bool ctn730_get_pen_docked(Object *obj, Error **errp)
{
    (void)errp;
    return CTN730_REFERENCE(obj)->pen_docked;
}

static void ctn730_set_pen_docked(Object *obj, bool value, Error **errp)
{
    CTN730State *s = CTN730_REFERENCE(obj);

    (void)errp;
    if (s->pen_docked == value) {
        return;
    }
    s->pen_docked = value;
    if (!s->mcu_ready || s->mode != CTN730_MODE_NORMAL) {
        s->charging_active = false;
        return;
    }
    if (value) {
        uint8_t dev_evt = CTN730_DEV_STATE_DOCKED;
        ctn730_enqueue_msg(s, CTN730_MT_EVT, CTN730_INSTR_DEVICE_STATE,
                           &dev_evt, 1);
        if (s->charging_enabled) {
            uint8_t chg_evt = CTN730_CHG_STATE_STARTED;
            uint8_t info_evt[5] = { s->pen_battery_pct, 0, 0, 0, 0 };
            s->charging_active = true;
            ctn730_enqueue_msg(s, CTN730_MT_EVT, CTN730_INSTR_CHARGING_STATE,
                               &chg_evt, 1);
            ctn730_enqueue_msg(s, CTN730_MT_EVT, CTN730_INSTR_CHARGING_INFO,
                               info_evt, 5);
        }
    } else {
        uint8_t dev_evt = CTN730_DEV_STATE_UNDOCKED;
        bool was_charging = s->charging_active;
        s->charging_active = false;
        if (was_charging) {
            uint8_t stop_evt = CTN730_CHG_STATE_STOPPED;
            ctn730_enqueue_msg(s, CTN730_MT_EVT, CTN730_INSTR_CHARGING_STATE,
                               &stop_evt, 1);
        }
        ctn730_enqueue_msg(s, CTN730_MT_EVT, CTN730_INSTR_DEVICE_STATE,
                           &dev_evt, 1);
    }
}

static void ctn730_get_pen_battery(Object *obj, Visitor *v, const char *name,
                                   void *opaque, Error **errp)
{
    uint64_t val = CTN730_REFERENCE(obj)->pen_battery_pct;

    (void)opaque;
    visit_type_uint64(v, name, &val, errp);
}

static void ctn730_set_pen_battery(Object *obj, Visitor *v, const char *name,
                                   void *opaque, Error **errp)
{
    CTN730State *s = CTN730_REFERENCE(obj);
    uint64_t val;

    (void)opaque;
    if (!visit_type_uint64(v, name, &val, errp)) {
        return;
    }
    if (val > 100) {
        error_setg(errp, "pen-battery-percent must be 0..100");
        return;
    }
    s->pen_battery_pct = (uint8_t)val;
    if (s->mcu_ready && s->mode == CTN730_MODE_NORMAL &&
        s->pen_docked && s->charging_active) {
        uint8_t info_evt[5] = { s->pen_battery_pct, 0, 0, 0, 0 };
        ctn730_enqueue_msg(s, CTN730_MT_EVT, CTN730_INSTR_CHARGING_INFO,
                           info_evt, 5);
    }
}

enum {
    GET_FW_VERSION,
    GET_MODE,
    GET_POLL_INTERVAL,
    GET_QUEUE_COUNT,
    GET_I2C_TX_COUNT,
    GET_I2C_RX_COUNT,
    GET_COMMANDS_PROCESSED,
    GET_MESSAGES_DELIVERED,
    GET_SOFTWARE_RESETS,
    GET_HARDWARE_RESETS,
    GET_SYNTHETIC_ONLY,
    GET_FALSE,
    GET_IN_RESET,
    GET_MCU_READY,
    GET_CHARGING_ENABLED,
    GET_CHARGING_ACTIVE,
    GET_IRQ_ASSERTED,
};

static void ctn730_get_uint(Object *obj, Visitor *v, const char *name,
                            void *opaque, Error **errp)
{
    CTN730State *s = CTN730_REFERENCE(obj);
    uint64_t value;

    switch ((uintptr_t)opaque) {
    case GET_FW_VERSION: value = CTN730_FW_VERSION; break;
    case GET_MODE: value = s->mode; break;
    case GET_POLL_INTERVAL: value = s->poll_interval_ms; break;
    case GET_QUEUE_COUNT: value = s->q_count; break;
    case GET_I2C_TX_COUNT: value = s->i2c_tx_count; break;
    case GET_I2C_RX_COUNT: value = s->i2c_rx_count; break;
    case GET_COMMANDS_PROCESSED: value = s->commands_processed; break;
    case GET_MESSAGES_DELIVERED: value = s->messages_delivered; break;
    case GET_SOFTWARE_RESETS: value = s->software_resets; break;
    case GET_HARDWARE_RESETS: value = s->hardware_resets; break;
    default: g_assert_not_reached();
    }
    visit_type_uint64(v, name, &value, errp);
}

static void ctn730_get_bool(Object *obj, Visitor *v, const char *name,
                            void *opaque, Error **errp)
{
    CTN730State *s = CTN730_REFERENCE(obj);
    bool value;

    switch ((uintptr_t)opaque) {
    case GET_SYNTHETIC_ONLY: value = true; break;
    case GET_FALSE: value = false; break;
    case GET_IN_RESET: value = s->in_reset; break;
    case GET_MCU_READY: value = s->mcu_ready; break;
    case GET_CHARGING_ENABLED: value = s->charging_enabled; break;
    case GET_CHARGING_ACTIVE: value = s->charging_active; break;
    case GET_IRQ_ASSERTED: value = ctn730_irq_asserted(s); break;
    default: g_assert_not_reached();
    }
    visit_type_bool(v, name, &value, errp);
}

static void ctn730_init(Object *obj)
{
    CTN730State *s = CTN730_REFERENCE(obj);
    static const struct {
        const char *name;
        unsigned id;
    } ints[] = {
        { "fw-version", GET_FW_VERSION },
        { "mode", GET_MODE },
        { "poll-interval-ms", GET_POLL_INTERVAL },
        { "queue-count", GET_QUEUE_COUNT },
        { "i2c-tx-count", GET_I2C_TX_COUNT },
        { "i2c-rx-count", GET_I2C_RX_COUNT },
        { "commands-processed", GET_COMMANDS_PROCESSED },
        { "messages-delivered", GET_MESSAGES_DELIVERED },
        { "software-resets", GET_SOFTWARE_RESETS },
        { "hardware-resets", GET_HARDWARE_RESETS },
    }, bools[] = {
        { "synthetic-reference-only", GET_SYNTHETIC_ONLY },
        { "rf-field-modeled", GET_FALSE },
        { "nfc-firmware-modeled", GET_FALSE },
        { "in-reset", GET_IN_RESET },
        { "mcu-ready", GET_MCU_READY },
        { "charging-enabled", GET_CHARGING_ENABLED },
        { "charging-active", GET_CHARGING_ACTIVE },
        { "irq-asserted", GET_IRQ_ASSERTED },
    };
    unsigned i;

    s->pen_battery_pct = 75;
    qdev_init_gpio_out_named(DEVICE(obj), &s->irq, "irq", 1);
    qdev_init_gpio_in_named(DEVICE(obj), ctn730_en_pin_input,
                            "enable-pin", 2);
    qdev_init_gpio_in_named(DEVICE(obj), ctn730_rst_pin_input,
                            "reset-pin", 2);
    object_property_add_bool(obj, "pen-docked",
                             ctn730_get_pen_docked, ctn730_set_pen_docked);
    object_property_add(obj, "pen-battery-percent", "uint64",
                        ctn730_get_pen_battery, ctn730_set_pen_battery,
                        NULL, NULL);
    for (i = 0; i < ARRAY_SIZE(ints); i++) {
        object_property_add(obj, ints[i].name, "uint64", ctn730_get_uint,
                            NULL, NULL, (void *)(uintptr_t)ints[i].id);
    }
    for (i = 0; i < ARRAY_SIZE(bools); i++) {
        object_property_add(obj, bools[i].name, "bool", ctn730_get_bool,
                            NULL, NULL, (void *)(uintptr_t)bools[i].id);
    }
}

static void ctn730_realize(DeviceState *dev, Error **errp)
{
    CTN730State *s = CTN730_REFERENCE(dev);
    BusState *bus = qdev_get_parent_bus(dev);
    Error *local_err = NULL;
    bool strict_rx = false;
    uint8_t addr = I2C_SLAVE(s)->address;

    if (bus && object_dynamic_cast(OBJECT(bus->parent),
                                   TYPE_QCOM_SM8250_GENI_I2C)) {
        strict_rx = object_property_get_bool(OBJECT(bus->parent),
                                             "ctn730-reference", &local_err);
    }
    if (!strict_rx || local_err) {
        error_free(local_err);
        error_setg(errp, TYPE_CTN730_REFERENCE
                   ": requires the explicit GENI SE1 CTN730 reference bus");
        return;
    }
    if (addr != CTN730_I2C_ADDRESS) {
        error_setg(errp, TYPE_CTN730_REFERENCE ": address must be 0x28");
        return;
    }
    s->profile = CTN730_PROFILE_ID;
    ctn730_reset(dev);
    qcom_geni_i2c_bind_rx_ready(QCOM_SM8250_GENI_I2C(bus->parent),
                                ctn730_rx_ready, s);
}

static void ctn730_class_init(ObjectClass *klass, const void *data)
{
    I2CSlaveClass *sc = I2C_SLAVE_CLASS(klass);
    DeviceClass *dc = DEVICE_CLASS(klass);

    (void)data;
    dc->user_creatable = false;
    dc->desc = "NXP CTN730 synthetic-reference WLC-Host stylus charger endpoint";
    dc->realize = ctn730_realize;
    dc->vmsd = &ctn730_vmstate;
    device_class_set_legacy_reset(dc, ctn730_reset);
    sc->event = ctn730_event;
    sc->send = ctn730_send;
    sc->recv = ctn730_recv;
}

static const TypeInfo ctn730_type = {
    .name = TYPE_CTN730_REFERENCE,
    .parent = TYPE_I2C_SLAVE,
    .instance_size = sizeof(CTN730State),
    .instance_init = ctn730_init,
    .class_init = ctn730_class_init,
};

static void ctn730_register_types(void)
{
    type_register_static(&ctn730_type);
}

type_init(ctn730_register_types)
