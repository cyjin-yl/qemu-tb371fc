/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Mitsumi MM8013 digital reference profile for the unmodified TB371FC driver.
 *
 * Battery ID 0x0101 and little-endian SMBus words are source-declared; the
 * telemetry below is synthetic, not a captured battery or an analog model.
 * See tb371fc/docs/mm8013-reference.md for the pinned driver/Image evidence.
 */
#include "qemu/osdep.h"
#include "hw/i2c/mm8013.h"
#include "migration/vmstate.h"
#include "qapi/error.h"
#include "qemu/log.h"
#include "qemu/module.h"

enum {
    MM_IDLE,
    MM_SEND,
    MM_RECV,
    MM_REJECT,
};

struct MM8013State {
    I2CSlave parent_obj;
    uint16_t control_response;
    uint16_t charge_voltage;
    uint16_t pending_word;
    uint16_t read_word;
    uint8_t phase;
    uint8_t command;
    uint8_t tx_count;
    uint8_t rx_count;
};

static bool mm8013_read_word(MM8013State *s, uint8_t command, uint16_t *word)
{
    switch (command) {
    case 0x00: *word = s->control_response; return true;
    case 0x06: *word = 2981; return true;   /* 25.0 C, decikelvin */
    case 0x08: *word = 3800; return true;   /* mV */
    case 0x0a: *word = 0; return true;      /* no reference alarm flags */
    case 0x0c: *word = 2000; return true;   /* nominal remaining mAh */
    case 0x0e:                            /* upstream full capacity */
    case 0x12: *word = 4000; return true;   /* original Image full capacity */
    case 0x14: *word = 0; return true;      /* signed mA, no current */
    case 0x16:                            /* minutes to empty */
    case 0x18: *word = 0xffff; return true; /* minutes to full: unavailable */
    case 0x1e: *word = 0; return true;      /* maximum load current */
    case 0x2a: *word = 0; return true;      /* cycle count */
    case 0x2c: *word = 50; return true;     /* percent state of charge */
    case 0x2e: *word = 100; return true;    /* percent state of health */
    case 0x30: *word = s->charge_voltage; return true; /* digital mV latch */
    case 0x3c: *word = 4000; return true;   /* design mAh */
    default: return false;
    }
}

static void mm8013_clear_transaction(MM8013State *s)
{
    s->phase = MM_IDLE;
    s->command = 0;
    s->tx_count = 0;
    s->rx_count = 0;
    s->pending_word = 0;
    s->read_word = 0;
}

static int mm8013_nack(MM8013State *s, const char *reason)
{
    qemu_log_mask(LOG_GUEST_ERROR, TYPE_MM8013_REFERENCE
                  ": NACK command=0x%02x bytes=%u: %s\n",
                  s->command, s->tx_count, reason);
    s->phase = MM_REJECT;
    return 1;
}

static int mm8013_send(I2CSlave *i2c, uint8_t byte)
{
    MM8013State *s = MM8013_REFERENCE(i2c);
    uint16_t ignored;

    if (s->phase != MM_SEND) {
        return mm8013_nack(s, "not in a write transaction");
    }
    if (!s->tx_count) {
        s->command = byte;
        if (!mm8013_read_word(s, byte, &ignored)) {
            return mm8013_nack(s, "unsupported command");
        }
    } else if (s->tx_count == 1) {
        if (s->command != 0x00 && s->command != 0x30) {
            return mm8013_nack(s, "read-only register");
        }
        s->pending_word = byte;
    } else if (s->tx_count == 2) {
        s->pending_word |= (uint16_t)byte << 8;
        if (s->command == 0x00 && s->pending_word != 0x0008) {
            return mm8013_nack(s, "unsupported control subcommand");
        }
    } else {
        /* The previously staged word has not been committed. */
        return mm8013_nack(s, "write exceeds one SMBus word");
    }
    s->tx_count++;
    return 0;
}

static uint8_t mm8013_recv(I2CSlave *i2c)
{
    MM8013State *s = MM8013_REFERENCE(i2c);

    if (s->phase != MM_RECV || s->rx_count == 2) {
        /* I2CSlave.recv cannot NACK a master-generated read clock. */
        return 0xff;
    }
    return s->read_word >> (8 * s->rx_count++);
}

static int mm8013_event(I2CSlave *i2c, enum i2c_event event)
{
    MM8013State *s = MM8013_REFERENCE(i2c);

    switch (event) {
    case I2C_START_SEND:
        /* Repeated write START also discards an incomplete prior write. */
        mm8013_clear_transaction(s);
        s->phase = MM_SEND;
        return 0;
    case I2C_START_RECV:
        /* SMBus Read Word: command byte, repeated START, low/high bytes. */
        if (s->phase != MM_SEND || s->tx_count != 1 ||
            !mm8013_read_word(s, s->command, &s->read_word)) {
            return mm8013_nack(s, "read requires a command-only write");
        }
        s->phase = MM_RECV;
        s->rx_count = 0;
        return 0;
    case I2C_FINISH:
        if (s->phase == MM_SEND && s->tx_count == 3) {
            if (s->command == 0x00) {
                s->control_response = 0x0101;
            } else {
                assert(s->command == 0x30);
                s->charge_voltage = s->pending_word;
            }
        }
        mm8013_clear_transaction(s);
        return 0;
    case I2C_NACK:
        /* Read termination or controller abort must not commit a write. */
        mm8013_clear_transaction(s);
        return 0;
    default:
        return mm8013_nack(s, "unsupported I2C event");
    }
}

static int mm8013_pre_save(void *opaque)
{
    MM8013State *s = opaque;

    /* The owning GENI FIFO profile also rejects migration mid-transaction. */
    return s->phase == MM_IDLE ? 0 : -EBUSY;
}

static int mm8013_post_load(void *opaque, int version_id)
{
    MM8013State *s = opaque;

    if (s->parent_obj.address != MM8013_I2C_ADDRESS ||
        (s->control_response != 0 && s->control_response != 0x0101)) {
        return -EINVAL;
    }
    mm8013_clear_transaction(s);
    return 0;
}

static const VMStateDescription vmstate_mm8013 = {
    .name = TYPE_MM8013_REFERENCE,
    .version_id = 1,
    .minimum_version_id = 1,
    .pre_save = mm8013_pre_save,
    .post_load = mm8013_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_I2C_SLAVE(parent_obj, MM8013State),
        VMSTATE_UINT16(control_response, MM8013State),
        VMSTATE_UINT16(charge_voltage, MM8013State),
        VMSTATE_END_OF_LIST()
    },
};

static void mm8013_reset(DeviceState *dev)
{
    MM8013State *s = MM8013_REFERENCE(dev);

    mm8013_clear_transaction(s);
    s->control_response = 0;
    s->charge_voltage = 4200;
}

static void mm8013_realize(DeviceState *dev, Error **errp)
{
    if (I2C_SLAVE(dev)->address != MM8013_I2C_ADDRESS) {
        error_setg(errp, TYPE_MM8013_REFERENCE ": address must be 0x55");
        return;
    }
    mm8013_reset(dev);
}

static void mm8013_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);
    I2CSlaveClass *ic = I2C_SLAVE_CLASS(klass);

    dc->desc = "MM8013 synthetic battery reference (no analog battery)";
    dc->realize = mm8013_realize;
    dc->vmsd = &vmstate_mm8013;
    device_class_set_legacy_reset(dc, mm8013_reset);
    ic->event = mm8013_event;
    ic->send = mm8013_send;
    ic->recv = mm8013_recv;
}

static const TypeInfo mm8013_info = {
    .name = TYPE_MM8013_REFERENCE,
    .parent = TYPE_I2C_SLAVE,
    .instance_size = sizeof(MM8013State),
    .class_init = mm8013_class_init,
};

static void mm8013_register_types(void)
{
    type_register_static(&mm8013_info);
}

type_init(mm8013_register_types)
