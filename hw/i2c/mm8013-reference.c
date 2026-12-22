/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Explicit word endpoint, not a battery simulation. See geni-i2c-mm8013.md. */
#include "qemu/osdep.h"
#include "hw/i2c/i2c.h"
#include "hw/i2c/geni-reference-bus.h"
#include "hw/core/qdev-properties.h"
#include "migration/vmstate.h"
#include "qapi/error.h"
#include "qemu/error-report.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "qemu/cutils.h"

#define TYPE_MM8013_REFERENCE "mm8013-reference"
OBJECT_DECLARE_SIMPLE_TYPE(MM8013State, MM8013_REFERENCE)
#define MM8013_PROFILE UINT32_C(0x4d4d3031)
#define MM8013_ADDRESS 0x55
#define MM8013_WORDS 18
static const uint8_t mm8013_registers[MM8013_WORDS] = {
    0x06, 0x08, 0x0a, 0x0c, 0x0e, 0x12, 0x14, 0x16, 0x18,
    0x1e, 0x2a, 0x2c, 0x30, 0x3c, 0x72, 0x74, 0x76, 0x78,
};
enum { MM_IDLE, MM_SEND, MM_RECV };
struct MM8013State {
    I2CSlave parent_obj;
    char *raw_samples;
    uint32_t profile, configured_mask, wire_mask;
    uint16_t battery_id, wire_battery_id;
    uint16_t configured[MM8013_WORDS], wire_samples[MM8013_WORDS];
    bool charge_present, pointer_valid, batid_selected, failed;
    uint16_t charge_voltage, read_word;
    uint8_t pointer, read_pos, write_buf[3], write_count, phase;
};

static int mm8013_index(uint8_t reg)
{
    for (unsigned i = 0; i < MM8013_WORDS; i++) {
        if (mm8013_registers[i] == reg) {
            return i;
        }
    }
    return -1;
}

static bool mm8013_word(MM8013State *s, uint8_t reg, uint16_t *value)
{
    int index = mm8013_index(reg);
    if (reg == 0 && s->batid_selected) {
        /* 0 is UNKNOWN; another value is the user's, not a measured ID. */
        *value = s->battery_id;
        return true;
    }
    if (reg == 0x30 && s->charge_present) {
        *value = s->charge_voltage;
        return true;
    }
    if (index >= 0 && (s->configured_mask & (1U << index))) {
        *value = s->configured[index];
        return true;
    }
    return false;
}

/* Commit only a complete accepted word at STOP or a repeated START. */
static void mm8013_commit(MM8013State *s)
{
    if (s->phase == MM_SEND && s->write_count == 3 && !s->failed) {
        if (s->pointer == 0) {
            s->batid_selected = true;
        } else {
            s->charge_voltage = s->write_buf[1] | ((uint16_t)s->write_buf[2] << 8);
            s->charge_present = true;
        }
    }
}

static int mm8013_event(I2CSlave *dev, enum i2c_event event)
{
    MM8013State *s = MM8013_REFERENCE(dev);
    switch (event) {
    case I2C_START_SEND:
        mm8013_commit(s);
        s->failed = false;
        s->phase = MM_SEND;
        s->write_count = 0;
        memset(s->write_buf, 0, sizeof(s->write_buf));
        s->read_word = 0;
        s->read_pos = 0;
        return 0;
    case I2C_START_RECV:
        mm8013_commit(s);
        /* recv() cannot NACK, so qualify the selected word at START. */
        if (!s->pointer_valid || !mm8013_word(s, s->pointer, &s->read_word)) {
            qemu_log_mask(LOG_UNIMP, TYPE_MM8013_REFERENCE
                          ": NACK missing word 0x%02x\n", s->pointer);
            return 1;
        }
        s->phase = MM_RECV;
        s->read_pos = s->write_count = 0;
        memset(s->write_buf, 0, sizeof(s->write_buf));
        return 0;
    case I2C_FINISH:
        mm8013_commit(s);
        s->failed = false;
        s->phase = MM_IDLE;
        s->write_count = s->read_pos = 0;
        s->read_word = 0;
        memset(s->write_buf, 0, sizeof(s->write_buf));
        return 0;
    case I2C_NACK:
        if (s->phase == MM_SEND) {
            s->failed = true;
        }
        return 0; /* Master's final read NACK; STOP/repeated START follows. */
    default:
        return 1;
    }
}

static int mm8013_send(I2CSlave *dev, uint8_t byte)
{
    MM8013State *s = MM8013_REFERENCE(dev);
    uint16_t value;
    if (s->phase != MM_SEND || s->write_count >= 3) {
        s->failed = true;
        return 1;
    }
    if (!s->write_count) {
        if (byte != 0 && mm8013_index(byte) < 0) {
            return 1;
        }
        s->pointer = byte;
        s->pointer_valid = true;
    } else if (s->pointer != 0 && s->pointer != 0x30) {
        return 1;
    }
    if (s->write_count == 2) {
        value = s->write_buf[1] | ((uint16_t)byte << 8);
        if (s->pointer == 0 && value != 8) {
            return 1;
        }

    }
    s->write_buf[s->write_count++] = byte;
    return 0;
}

static uint8_t mm8013_recv(I2CSlave *dev)
{
    MM8013State *s = MM8013_REFERENCE(dev);
    if (s->phase != MM_RECV || s->read_pos >= 2) {
        /* Defensive undriven value; GI22 preflights word reads to 1..2 bytes. */
        return 0xff;
    }
    return s->read_word >> (8 * s->read_pos++);
}

static void mm8013_reset(DeviceState *dev)
{
    MM8013State *s = MM8013_REFERENCE(dev);
    int index = mm8013_index(0x30);
    s->charge_present = (s->configured_mask & (1U << index)) != 0;
    s->charge_voltage = s->configured[index];
    s->pointer = 0;
    s->pointer_valid = s->batid_selected = false;
    s->failed = true;
    mm8013_event(I2C_SLAVE(s), I2C_FINISH);
}

static int mm8013_pre_save(void *opaque)
{
    MM8013State *s = opaque;
    s->wire_mask = s->configured_mask;
    memcpy(s->wire_samples, s->configured, sizeof(s->configured));
    return 0;
}

static int mm8013_post_load(void *opaque, int version)
{
    MM8013State *s = opaque;
    I2CBus *bus = I2C_BUS(qdev_get_parent_bus(DEVICE(s)));
    GeniReferenceBusState geni;
    uint16_t expected = 0;

    if (!geni_reference_bus_state(DEVICE(s), &geni)) {
        goto bad;
    }
    if (I2C_SLAVE(s)->address != MM8013_ADDRESS ||
        (bus->saved_address != 0xff && bus->saved_address != MM8013_ADDRESS) ||
        s->wire_mask != s->configured_mask ||
        memcmp(s->wire_samples, s->configured, sizeof(s->configured)) ||
        s->phase > MM_RECV || s->write_count > 3 || s->read_pos > 2 ||
        (s->pointer_valid && s->pointer != 0 && mm8013_index(s->pointer) < 0) ||
        (!s->pointer_valid && s->pointer) ||
        (!s->charge_present && (s->charge_voltage ||
            (s->configured_mask & (1U << mm8013_index(0x30))))) ||
        ((s->phase == MM_IDLE) != (bus->saved_address == 0xff)) ||
        geni.bus_held != (s->phase != MM_IDLE) ||
        (s->phase != MM_IDLE &&
         geni.read_phase != (s->phase == MM_RECV))) {
        goto bad;
    }
    if (s->phase == MM_RECV) {
        if (s->read_pos != geni.rx_progress || !s->pointer_valid ||
            !mm8013_word(s, s->pointer, &expected) ||
            s->read_word != expected || s->write_count) {
            goto bad;
        }
    } else if (s->read_word || s->read_pos) {
        goto bad;
    }
    if ((s->phase == MM_SEND && s->write_count != geni.tx_progress) ||
        (s->phase != MM_SEND && s->write_count)) {
        goto bad;
    }
    if (s->write_count && (!s->pointer_valid ||
        s->write_buf[0] != s->pointer ||
        (s->write_count > 1 && s->pointer != 0 && s->pointer != 0x30) ||
        (s->write_count == 3 && s->pointer == 0 &&
         (s->write_buf[1] != 8 || s->write_buf[2])))) {
        goto bad;
    }
    for (unsigned i = s->write_count; i < sizeof(s->write_buf); i++) {
        if (s->write_buf[i]) {
            goto bad;
        }
    }
    return 0;
bad:
    error_report(TYPE_MM8013_REFERENCE ": invalid migration state or samples");
    return -EINVAL;
}

static bool mm8013_batid_needed(void *opaque)
{
    return ((MM8013State *)opaque)->battery_id != 0;
}

static int mm8013_batid_post_load(void *opaque, int version_id)
{
    MM8013State *s = opaque;

    if (s->wire_battery_id != s->battery_id) {
        error_report(TYPE_MM8013_REFERENCE ": battery ID in raw-samples differs from source");
        return -EINVAL;
    }
    return 0;
}

static int mm8013_batid_pre_save(void *opaque)
{
    MM8013State *s = opaque;

    s->wire_battery_id = s->battery_id;
    return 0;
}

static const VMStateDescription mm8013_batid_vmstate = {
    .name = TYPE_MM8013_REFERENCE "/battery-id",
    .version_id = 1,
    .minimum_version_id = 1,
    .needed = mm8013_batid_needed,
    .pre_save = mm8013_batid_pre_save,
    .post_load = mm8013_batid_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT16(wire_battery_id, MM8013State),
        VMSTATE_END_OF_LIST()
    },
};

static const VMStateDescription mm8013_vmstate = {
    .name = TYPE_MM8013_REFERENCE,
    .version_id = 1, .minimum_version_id = 1,
    .pre_save = mm8013_pre_save, .post_load = mm8013_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(profile, MM8013State),
        VMSTATE_UINT32(wire_mask, MM8013State),
        VMSTATE_UINT16_ARRAY(wire_samples, MM8013State, MM8013_WORDS),
        VMSTATE_I2C_SLAVE(parent_obj, MM8013State),
        VMSTATE_BOOL(charge_present, MM8013State),
        VMSTATE_UINT16(charge_voltage, MM8013State),
        VMSTATE_BOOL(pointer_valid, MM8013State),
        VMSTATE_BOOL(batid_selected, MM8013State),
        VMSTATE_UINT8(pointer, MM8013State),
        VMSTATE_UINT16(read_word, MM8013State),
        VMSTATE_UINT8(read_pos, MM8013State),
        VMSTATE_UINT8_ARRAY(write_buf, MM8013State, 3),
        VMSTATE_UINT8(write_count, MM8013State),
        VMSTATE_UINT8(phase, MM8013State),
        VMSTATE_END_OF_LIST()
    },
    .subsections = (const VMStateDescription * const []) {
        &mm8013_batid_vmstate,
        NULL
    },
};

static void mm8013_realize(DeviceState *dev, Error **errp)
{
    MM8013State *s = MM8013_REFERENCE(dev);
    g_auto(GStrv) entries = NULL;
    BusState *bus = qdev_get_parent_bus(dev);
    if (!bus || !object_dynamic_cast(OBJECT(bus->parent), "qcom-sm8250-geni-i2c")) {
        error_setg(errp, TYPE_MM8013_REFERENCE ": requires the GENI reference bus");
        return;
    }
    if (I2C_SLAVE(s)->address != MM8013_ADDRESS) {
        error_setg(errp, TYPE_MM8013_REFERENCE ": address must be 0x55");
        return;
    }
    if (s->raw_samples && *s->raw_samples) {
        entries = g_strsplit(s->raw_samples, ";", -1);
        for (unsigned i = 0; entries[i]; i++) {
            g_auto(GStrv) pair = g_strsplit(entries[i], "=", -1);
            unsigned reg, value;
            int index;
            if (g_strv_length(pair) != 2 ||
                qemu_strtoui(pair[0], NULL, 16, &reg) || reg > 255 ||
                qemu_strtoui(pair[1], NULL, 16, &value) || value > UINT16_MAX) {
                goto bad_sample;
            }
            if (reg == 0) {
                /* What control 0x0008 returns: the battery ID. */
                if (s->battery_id || value < 0x101 || value > 0x103) {
                    goto bad_sample;
                }
                s->battery_id = value;
                continue;
            }
            if ((index = mm8013_index(reg)) < 0 ||
                (s->configured_mask & (1U << index))) {
                goto bad_sample;
            }
            s->configured_mask |= 1U << index;
            s->configured[index] = value;
        }
    }
    s->profile = MM8013_PROFILE;
    mm8013_reset(dev);
    return;

bad_sample:
    error_setg(errp, TYPE_MM8013_REFERENCE
               ": raw-samples requires unique supported hex reg=word entries");
}

static const Property mm8013_properties[] = {
    DEFINE_PROP_STRING("raw-samples", MM8013State, raw_samples),
};
static void mm8013_class_init(ObjectClass *klass, const void *data)
{
    I2CSlaveClass *sc = I2C_SLAVE_CLASS(klass);
    DeviceClass *dc = DEVICE_CLASS(klass);
    dc->user_creatable = false;
    dc->desc = "MM8013 reference word endpoint with explicit raw samples";
    dc->realize = mm8013_realize;
    dc->vmsd = &mm8013_vmstate;
    device_class_set_legacy_reset(dc, mm8013_reset);
    device_class_set_props(dc, mm8013_properties);
    sc->event = mm8013_event;
    sc->send = mm8013_send;
    sc->recv = mm8013_recv;
}
static const TypeInfo mm8013_type = {
    .name = TYPE_MM8013_REFERENCE, .parent = TYPE_I2C_SLAVE,
    .instance_size = sizeof(MM8013State), .class_init = mm8013_class_init,
};
static void mm8013_register_types(void)
{
    type_register_static(&mm8013_type);
}
type_init(mm8013_register_types)
