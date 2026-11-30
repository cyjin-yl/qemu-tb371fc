/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * KTZ8866 digital backlight register endpoint.
 *
 * Kinetic KTZ8866-04c, pp. 17, 25, 26, 28: the supported subset is
 * BL_BRT_LSB, BL_BRT_MSB and BL_EN. No LED current, PWM, LCD bias or
 * protection-status response is synthesized. See ktz8866-reference.md.
 */
#include "qemu/osdep.h"
#include "hw/i2c/i2c.h"
#include "hw/misc/qcom-sm8250-geni-i2c.h"
#include "hw/core/qdev-properties.h"
#include "migration/vmstate.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "qemu/error-report.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "qemu/timer.h"

#define TYPE_KTZ8866_REFERENCE "ktz8866-reference"
OBJECT_DECLARE_SIMPLE_TYPE(KTZ8866State, KTZ8866_REFERENCE)
#define KTZ_PROFILE UINT32_C(0x4b543031)
#define KTZ_ADDRESS 0x11
#define KTZ_POWERUP_NS 150000
enum { KTZ_IDLE, KTZ_SEND, KTZ_RECV };

struct KTZ8866State {
    I2CSlave parent_obj;
    uint32_t profile;
    bool vin, pin_out, pin_oe;
    bool wire_vin, wire_out, wire_oe;
    int64_t ready_at;
    uint8_t lsb, msb, enable, pointer, phase;
    uint16_t brightness;
    bool pointer_valid, read_consumed;
    uint32_t sent;
    uint64_t tx_bytes, rx_bytes, register_writes, software_resets;
};

static bool ktz_hwen(KTZ8866State *s)
{
    /* The HWEN pin has a pulldown when TLMM is not driving GPIO54. */
    return s->pin_out && s->pin_oe;
}

static bool ktz_ready(KTZ8866State *s)
{
    return s->vin && ktz_hwen(s) && s->ready_at >= 0 &&
           qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) >= s->ready_at;
}

static bool ktz_register(uint8_t reg)
{
    return reg == 0x04 || reg == 0x05 || reg == 0x08;
}

static void ktz_register_reset(KTZ8866State *s)
{
    s->lsb = 0x07;
    s->msb = 0xff;
    s->enable = 0x3f;
    s->brightness = 2047;
}

static void ktz_protocol_reset(KTZ8866State *s)
{
    s->pointer = 0;
    s->pointer_valid = false;
    s->phase = KTZ_IDLE;
    s->read_consumed = false;
    s->sent = 0;
}

static void ktz_power_reset(KTZ8866State *s)
{
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);

    ktz_register_reset(s);
    ktz_protocol_reset(s);
    s->ready_at = -1;
    if (s->vin && ktz_hwen(s)) {
        if (now < 0 || now > INT64_MAX - KTZ_POWERUP_NS) {
            qemu_log_mask(LOG_GUEST_ERROR, TYPE_KTZ8866_REFERENCE
                          ": startup interval outside virtual time range\n");
            return; /* Fail closed; never shorten the required interval. */
        }
        s->ready_at = now + KTZ_POWERUP_NS;
    }
}

static void ktz_hwen_input(void *opaque, int n, int level)
{
    KTZ8866State *s = opaque;
    bool was_on = s->vin && ktz_hwen(s);
    if (n == 0) {
        s->pin_out = !!level;
    } else {
        s->pin_oe = !!level;
    }
    if (was_on != (s->vin && ktz_hwen(s))) {
        ktz_power_reset(s);
    }
}

static void ktz_vin_input(void *opaque, int n, int level)
{
    KTZ8866State *s = opaque;
    if (s->vin != !!level) {
        s->vin = !!level;
        ktz_power_reset(s);
    }
}

/*
 * QEMU's I2C recv callback has no failure return. The controller checks this
 * before receiving a byte, so a removed supply never produces a fake register
 * value/DONE. Rejection is a reference transport abort, not a slave data-NACK.
 */
static bool ktz_rx_ready(void *opaque)
{
    KTZ8866State *s = opaque;
    return ktz_ready(s) && s->phase == KTZ_RECV && !s->read_consumed &&
           s->pointer_valid && ktz_register(s->pointer);
}

static int ktz_event(I2CSlave *dev, enum i2c_event event)
{
    KTZ8866State *s = KTZ8866_REFERENCE(dev);

    switch (event) {
    case I2C_START_SEND:
        if (!ktz_ready(s)) {
            return 1;
        }
        s->phase = KTZ_SEND;
        s->sent = 0;
        s->read_consumed = false;
        return 0;
    case I2C_START_RECV:
        if (!ktz_ready(s) || !s->pointer_valid ||
            !ktz_register(s->pointer)) {
            return 1;
        }
        s->phase = KTZ_RECV;
        s->sent = 0;
        s->read_consumed = false;
        return 0;
    case I2C_FINISH:
        s->phase = KTZ_IDLE;
        s->sent = 0;
        s->read_consumed = false;
        /* A register-pointer write survives STOP as well as repeated START. */
        return 0;
    case I2C_NACK:
        /* The one-byte read ends with a master NACK; there is no pointer +1. */
        return 0;
    default:
        return 1;
    }
}

static int ktz_send(I2CSlave *dev, uint8_t byte)
{
    KTZ8866State *s = KTZ8866_REFERENCE(dev);

    if (!ktz_ready(s) || s->phase != KTZ_SEND) {
        return 1;
    }
    if (!s->sent) {
        if (!ktz_register(byte)) {
            qemu_log_mask(LOG_UNIMP, TYPE_KTZ8866_REFERENCE
                          ": unsupported register pointer 0x%02x\n", byte);
            return 1;
        }
        s->pointer = byte;
        s->pointer_valid = true;
    } else {
        switch (s->pointer) {
        case 0x04:
            s->lsb = byte & 7; /* Shadow only, until the following MSB write. */
            break;
        case 0x05:
            s->msb = byte;
            s->brightness = ((uint16_t)byte << 3) | s->lsb;
            break;
        case 0x08:
            if (byte & 0x80) {
                ktz_register_reset(s);
                s->software_resets++;
            } else {
                s->enable = byte & 0x7f;
            }
            break;
        default:
            qemu_log_mask(LOG_UNIMP, TYPE_KTZ8866_REFERENCE
                          ": unsupported sequential register 0x%02x\n",
                          s->pointer);
            return 1;
        }
        s->pointer++;
        s->register_writes++;
    }
    /* A data byte is committed when it is ACKed, not deferred until STOP. */
    s->sent++;
    s->tx_bytes++;
    return 0;
}

static uint8_t ktz_recv(I2CSlave *dev)
{
    KTZ8866State *s = KTZ8866_REFERENCE(dev);
    uint8_t value;

    /* This board binds the controller's per-byte preflight before any read. */
    assert(ktz_rx_ready(s));
    value = s->pointer == 0x04 ? s->lsb :
            s->pointer == 0x05 ? s->msb : s->enable;
    s->read_consumed = true;
    s->rx_bytes++;
    return value;
}

static void ktz_reset(DeviceState *dev)
{
    KTZ8866State *s = KTZ8866_REFERENCE(dev);

    /* External providers own VIN and both TLMM pin inputs. */
    ktz_power_reset(s);
    s->tx_bytes = s->rx_bytes = s->register_writes = s->software_resets = 0;
}

static int ktz_pre_save(void *opaque)
{
    KTZ8866State *s = opaque;
    s->wire_vin = s->vin;
    s->wire_out = s->pin_out;
    s->wire_oe = s->pin_oe;
    return 0;
}

static int ktz_post_load(void *opaque, int version)
{
    KTZ8866State *s = opaque;
    I2CBus *bus = I2C_BUS(qdev_get_parent_bus(DEVICE(s)));
    DeviceState *controller = bus->qbus.parent;
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    bool powered = s->vin && ktz_hwen(s);
    bool held = object_property_get_bool(OBJECT(controller), "bus-held",
                                         &error_abort);

    if (I2C_SLAVE(s)->address != KTZ_ADDRESS ||
        s->wire_vin != s->vin || s->wire_out != s->pin_out ||
        s->wire_oe != s->pin_oe || s->lsb > 7 || s->enable > 0x7f ||
        s->brightness > 2047 || (s->brightness >> 3) != s->msb ||
        s->phase > KTZ_RECV || s->sent > UINT16_MAX ||
        (s->sent && s->phase != KTZ_SEND) ||
        (s->read_consumed && s->phase != KTZ_RECV) ||
        (!s->pointer_valid && s->pointer) ||
        (s->pointer_valid && !ktz_register(s->pointer) &&
         s->pointer != 0x06 && s->pointer != 0x09) ||
        now < 0 || s->ready_at < -1 ||
        (s->ready_at > now && s->ready_at - now > KTZ_POWERUP_NS) ||
        (!powered && s->ready_at != -1) ||
        (powered && s->ready_at == -1 &&
         now <= INT64_MAX - KTZ_POWERUP_NS) ||
        (!held && (s->phase != KTZ_IDLE || bus->saved_address != 0xff)) ||
        (held && bus->saved_address != KTZ_ADDRESS)) {
        goto bad;
    }
    if (ktz_ready(s) && held) {
        bool reading = object_property_get_bool(OBJECT(controller),
                                                 "read-phase", &error_abort);
        if (s->phase != (reading ? KTZ_RECV : KTZ_SEND) ||
            (!reading && s->sent != object_property_get_uint(
                OBJECT(controller), "tx-progress", &error_abort)) ||
            (reading && s->read_consumed !=
             (object_property_get_uint(OBJECT(controller), "rx-progress",
                                       &error_abort) == 1))) {
            goto bad;
        }
    }
    if (!ktz_ready(s)) {
        if (s->lsb != 7 || s->msb != 0xff || s->enable != 0x3f ||
            s->brightness != 2047 || s->phase != KTZ_IDLE ||
            s->pointer_valid || s->sent || s->read_consumed) {
            goto bad;
        }
    }
    return 0;
bad:
    error_report(TYPE_KTZ8866_REFERENCE ": invalid state or external inputs");
    return -EINVAL;
}

static const VMStateDescription ktz_vmstate = {
    .name = TYPE_KTZ8866_REFERENCE,
    .version_id = 1,
    .minimum_version_id = 1,
    .pre_save = ktz_pre_save,
    .post_load = ktz_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(profile, KTZ8866State),
        VMSTATE_I2C_SLAVE(parent_obj, KTZ8866State),
        VMSTATE_BOOL(wire_vin, KTZ8866State),
        VMSTATE_BOOL(wire_out, KTZ8866State),
        VMSTATE_BOOL(wire_oe, KTZ8866State),
        VMSTATE_INT64(ready_at, KTZ8866State),
        VMSTATE_UINT8(lsb, KTZ8866State),
        VMSTATE_UINT8(msb, KTZ8866State),
        VMSTATE_UINT8(enable, KTZ8866State),
        VMSTATE_UINT16(brightness, KTZ8866State),
        VMSTATE_UINT8(pointer, KTZ8866State),
        VMSTATE_UINT8(phase, KTZ8866State),
        VMSTATE_BOOL(pointer_valid, KTZ8866State),
        VMSTATE_BOOL(read_consumed, KTZ8866State),
        VMSTATE_UINT32(sent, KTZ8866State),
        VMSTATE_UINT64(tx_bytes, KTZ8866State),
        VMSTATE_UINT64(rx_bytes, KTZ8866State),
        VMSTATE_UINT64(register_writes, KTZ8866State),
        VMSTATE_UINT64(software_resets, KTZ8866State),
        VMSTATE_END_OF_LIST()
    },
};

enum {
    GET_LSB, GET_MSB, GET_ENABLE, GET_BRIGHTNESS, GET_SINKS,
    GET_TX_BYTES, GET_RX_BYTES, GET_WRITES, GET_RESETS,
    GET_VIN, GET_HWEN, GET_READY, GET_BL_ENABLED, GET_FALSE,
};

static void ktz_get_uint(Object *obj, Visitor *v, const char *name,
                         void *opaque, Error **errp)
{
    KTZ8866State *s = KTZ8866_REFERENCE(obj);
    uint64_t value;
    switch ((uintptr_t)opaque) {
    case GET_LSB: value = s->lsb; break;
    case GET_MSB: value = s->msb; break;
    case GET_ENABLE: value = s->enable; break;
    case GET_BRIGHTNESS: value = s->brightness; break;
    case GET_SINKS: value = s->enable & 0x3f; break;
    case GET_TX_BYTES: value = s->tx_bytes; break;
    case GET_RX_BYTES: value = s->rx_bytes; break;
    case GET_WRITES: value = s->register_writes; break;
    case GET_RESETS: value = s->software_resets; break;
    default: g_assert_not_reached();
    }
    visit_type_uint64(v, name, &value, errp);
}

static void ktz_get_bool(Object *obj, Visitor *v, const char *name,
                         void *opaque, Error **errp)
{
    KTZ8866State *s = KTZ8866_REFERENCE(obj);
    bool value;
    switch ((uintptr_t)opaque) {
    case GET_VIN: value = s->vin; break;
    case GET_HWEN: value = ktz_hwen(s); break;
    case GET_READY: value = ktz_ready(s); break;
    case GET_BL_ENABLED: value = (s->enable & 0x40) != 0; break;
    case GET_FALSE: value = false; break;
    default: g_assert_not_reached();
    }
    visit_type_bool(v, name, &value, errp);
}

static void ktz_get_deadline(Object *obj, Visitor *v, const char *name,
                             void *opaque, Error **errp)
{
    int64_t value = KTZ8866_REFERENCE(obj)->ready_at;
    visit_type_int64(v, name, &value, errp);
}

static void ktz_init(Object *obj)
{
    DeviceState *dev = DEVICE(obj);
    static const struct { const char *name; unsigned id; } ints[] = {
        { "brightness-lsb", GET_LSB }, { "brightness-msb", GET_MSB },
        { "enable-register", GET_ENABLE }, { "latched-brightness-code", GET_BRIGHTNESS },
        { "sink-enable-mask", GET_SINKS }, { "tx-bytes", GET_TX_BYTES },
        { "rx-bytes", GET_RX_BYTES }, { "register-writes", GET_WRITES },
        { "software-resets", GET_RESETS },
    }, bools[] = {
        { "vin-present", GET_VIN }, { "hwen-high", GET_HWEN },
        { "i2c-ready", GET_READY }, { "backlight-enable-bit", GET_BL_ENABLED },
        { "analog-output-modeled", GET_FALSE },
    };

    object_property_add(obj, "ready-at-ns", "int64", ktz_get_deadline,
                        NULL, NULL, NULL);
    qdev_init_gpio_in_named(dev, ktz_vin_input, "vin", 1);
    qdev_init_gpio_in_named(dev, ktz_hwen_input, "hwen-pin", 2);
    for (unsigned i = 0; i < ARRAY_SIZE(ints); i++) {
        object_property_add(obj, ints[i].name, "uint64", ktz_get_uint,
                            NULL, NULL, (void *)(uintptr_t)ints[i].id);
    }
    for (unsigned i = 0; i < ARRAY_SIZE(bools); i++) {
        object_property_add(obj, bools[i].name, "bool", ktz_get_bool,
                            NULL, NULL, (void *)(uintptr_t)bools[i].id);
    }
}

static void ktz_realize(DeviceState *dev, Error **errp)
{
    KTZ8866State *s = KTZ8866_REFERENCE(dev);
    BusState *bus = qdev_get_parent_bus(dev);
    if (!bus || !object_dynamic_cast(OBJECT(bus->parent),
                                     TYPE_QCOM_SM8250_GENI_I2C) ||
        !object_property_get_bool(OBJECT(bus->parent), "ktz8866-reference",
                                  errp)) {
        error_setg(errp, TYPE_KTZ8866_REFERENCE
                   ": requires the explicit GENI KTZ8866 reference bus");
        return;
    }
    if (I2C_SLAVE(s)->address != KTZ_ADDRESS) {
        error_setg(errp, TYPE_KTZ8866_REFERENCE ": address must be 0x11");
        return;
    }
    s->profile = KTZ_PROFILE;
    ktz_reset(dev);
    qcom_geni_i2c_bind_rx_ready(QCOM_SM8250_GENI_I2C(bus->parent),
                                ktz_rx_ready, s);
}

static void ktz_class_init(ObjectClass *klass, const void *data)
{
    I2CSlaveClass *sc = I2C_SLAVE_CLASS(klass);
    DeviceClass *dc = DEVICE_CLASS(klass);
    dc->user_creatable = false;
    dc->desc = "KTZ8866 digital brightness and enable reference endpoint";
    dc->realize = ktz_realize;
    dc->vmsd = &ktz_vmstate;
    device_class_set_legacy_reset(dc, ktz_reset);
    sc->event = ktz_event;
    sc->send = ktz_send;
    sc->recv = ktz_recv;
}

static const TypeInfo ktz_type = {
    .name = TYPE_KTZ8866_REFERENCE,
    .parent = TYPE_I2C_SLAVE,
    .instance_size = sizeof(KTZ8866State),
    .instance_init = ktz_init,
    .class_init = ktz_class_init,
};

static void ktz_register_types(void)
{
    type_register_static(&ktz_type);
}
type_init(ktz_register_types)
