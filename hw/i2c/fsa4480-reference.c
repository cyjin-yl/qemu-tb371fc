/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * DIO4480 USB2/SBU digital register endpoint for the TB371FC reference board.
 * Register values and routing encodings: DIO4480 Rev. 1.2, pp. 12-18.
 * The 0xf1 identity is intentionally not the ONsemi FSA4480 0x09 identity.
 * No analog signal, jack detection, moisture or overvoltage is synthesized.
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

#define TYPE_DIO4480_REFERENCE "dio4480-reference"
OBJECT_DECLARE_SIMPLE_TYPE(DIO4480State, DIO4480_REFERENCE)
#define DIO_PROFILE UINT32_C(0x44494f31)
#define DIO_ADDRESS 0x42
#define DIO_DEVICE_ID 0xf1
enum { DIO_IDLE, DIO_SEND, DIO_RECV };

struct DIO4480State {
    I2CSlave parent_obj;
    uint32_t profile;
    bool firmware_powered;
    uint8_t regs[0x20];
    uint8_t pointer, phase;
    bool pointer_valid;
    uint32_t sent, received;
    uint64_t tx_bytes, rx_bytes, register_writes, software_resets;
};

static bool dio_register(uint8_t reg)
{
    return reg == 0 || (reg >= 4 && reg <= 0x10) ||
           reg == 0x12 || reg == 0x1e;
}

static void dio_register_reset(DIO4480State *s)
{
    memset(s->regs, 0, sizeof(s->regs));
    s->regs[0] = DIO_DEVICE_ID;
    s->regs[4] = 0x98;
    s->regs[5] = 0x18;
    for (unsigned i = 8; i <= 0x0c; i++) {
        s->regs[i] = 1;
    }
}

static uint8_t dio_status0(DIO4480State *s)
{
    uint8_t en = s->regs[4], sel = s->regs[5], status = 0;
    if (!(en & 0x80)) {
        return 0;
    }
    if (en & 0x10) {
        status |= (sel & 0x10) ? 1 : 2;
    }
    if (en & 0x08) {
        status |= ((sel & 0x08) ? 1 : 2) << 2;
    }
    return status;
}

static uint8_t dio_status1(DIO4480State *s)
{
    uint8_t en = s->regs[4], sel = s->regs[5], status = 0;
    if (!(en & 0x80)) {
        return 0;
    }
    for (unsigned pin = 0; pin < 2; pin++) {
        bool h1 = (en & 0x40) && !!(sel & 0x40) == !!pin;
        bool h2 = (en & 0x20) && !(sel & 0x20) == !!pin;
        uint8_t route = h1 && h2 ? 5 : h1 ? 3 : h2 ? 4 : 0;
        status |= route << (pin * 3);
    }
    return status;
}

static bool dio_rx_ready(void *opaque)
{
    DIO4480State *s = opaque;
    return s->firmware_powered && s->phase == DIO_RECV &&
           s->pointer_valid && dio_register(s->pointer);
}

static int dio_event(I2CSlave *dev, enum i2c_event event)
{
    DIO4480State *s = DIO4480_REFERENCE(dev);
    switch (event) {
    case I2C_START_SEND:
        if (!s->firmware_powered) {
            return 1;
        }
        s->phase = DIO_SEND;
        s->sent = s->received = 0;
        return 0;
    case I2C_START_RECV:
        if (!s->firmware_powered || !s->pointer_valid ||
            !dio_register(s->pointer)) {
            return 1;
        }
        s->phase = DIO_RECV;
        s->sent = s->received = 0;
        return 0;
    case I2C_FINISH:
        s->phase = DIO_IDLE;
        s->sent = s->received = 0;
        return 0;
    case I2C_NACK:
        return 0;
    default:
        return 1;
    }
}

static bool dio_value_supported(unsigned reg, uint8_t value)
{
    if (reg == 4) {
        return !(value & 7); /* Audio/SENSE paths are not modeled. */
    }
    if (reg == 5) {
        return !(value & 0x87);
    }
    if (reg >= 8 && reg <= 0x0c) {
        /* Raw timing latch only. MIC=0 is not a valid DIO timing setting;
         * Linux's FSA4480 probe writes it with slow turn-on disabled.
         * No analog timing is modeled, and QOM exposes this distinction.
         */
        return value <= 250;
    }
    if (reg >= 0x0d && reg <= 0x10) {
        return true;
    }
    if (reg == 0x12) {
        return value == 0; /* No made-up automatic detection result. */
    }
    return reg == 0x1e && !(value & ~1);
}

static bool dio_routes_supported(uint8_t enable, uint8_t select)
{
    /* L/R selections can be latched while disabled, but never activated. */
    return !(enable & 0x80) || !(enable & ~select & 0x18);
}

static int dio_send(I2CSlave *dev, uint8_t byte)
{
    DIO4480State *s = DIO4480_REFERENCE(dev);
    if (!s->firmware_powered || s->phase != DIO_SEND) {
        return 1;
    }
    if (!s->sent) {
        if (!dio_register(byte)) {
            goto unsupported;
        }
        s->pointer = byte;
        s->pointer_valid = true;
    } else {
        if (!dio_value_supported(s->pointer, byte)) {
            goto unsupported;
        }
        if ((s->pointer == 4 && !dio_routes_supported(byte, s->regs[5])) ||
            (s->pointer == 5 && !dio_routes_supported(s->regs[4], byte))) {
            goto unsupported;
        }
        if (s->pointer == 0x0a && byte == 0) {
            qemu_log_mask(LOG_UNIMP, TYPE_DIO4480_REFERENCE
                          ": latched MIC slow=0; invalid DIO analog timing,"
                          " analog timing is not modeled\n");
        }
        if (s->pointer == 0x1e) {
            if (byte & 1) {
                dio_register_reset(s);
                s->software_resets++;
            }
        } else {
            s->regs[s->pointer] = byte;
        }
        s->pointer++;
        s->register_writes++;
    }
    s->sent++;
    s->tx_bytes++;
    return 0;
unsupported:
    qemu_log_mask(LOG_UNIMP, TYPE_DIO4480_REFERENCE
                  ": rejected pointer/value 0x%02x at register 0x%02x\n",
                  byte, s->sent ? s->pointer : byte);
    return 1;
}

static uint8_t dio_recv(I2CSlave *dev)
{
    DIO4480State *s = DIO4480_REFERENCE(dev);
    uint8_t value;
    /* GENI checks this before i2c_recv(), which cannot return an error. */
    assert(dio_rx_ready(s));
    value = s->pointer == 6 ? dio_status0(s) :
            s->pointer == 7 ? dio_status1(s) : s->regs[s->pointer];
    s->pointer++;
    s->received++;
    s->rx_bytes++;
    return value;
}

static void dio_reset(DeviceState *dev)
{
    DIO4480State *s = DIO4480_REFERENCE(dev);
    dio_register_reset(s);
    s->pointer = s->phase = 0;
    s->pointer_valid = false;
    s->sent = s->received = 0;
    s->tx_bytes = s->rx_bytes = s->register_writes = s->software_resets = 0;
}

static int dio_post_load(void *opaque, int version)
{
    DIO4480State *s = opaque;
    I2CBus *bus = I2C_BUS(qdev_get_parent_bus(DEVICE(s)));
    DeviceState *controller = bus->qbus.parent;
    bool held = object_property_get_bool(OBJECT(controller), "bus-held", &error_abort);
    if (s->regs[0] != DIO_DEVICE_ID || s->pointer > 0x1f ||
        !dio_routes_supported(s->regs[4], s->regs[5]) ||
        s->regs[0x1e] != 0 || s->phase > DIO_RECV ||
        s->sent > UINT16_MAX || s->received > 2 ||
        (s->sent && s->phase != DIO_SEND) ||
        (s->received && s->phase != DIO_RECV) ||
        (!s->pointer_valid && s->pointer) ||
        I2C_SLAVE(s)->address != DIO_ADDRESS ||
        (!held && (s->phase != DIO_IDLE || bus->saved_address != 0xff)) ||
        (held && (!s->firmware_powered || bus->saved_address != DIO_ADDRESS))) {
        goto bad;
    }
    for (unsigned i = 1; i < ARRAY_SIZE(s->regs); i++) {
        if (dio_value_supported(i, s->regs[i])) {
            continue;
        }
        if (s->regs[i] != 0 || i == 4 || i == 5 || (i >= 8 && i <= 0x0c)) {
            goto bad;
        }
    }
    if (held) {
        bool reading = object_property_get_bool(OBJECT(controller), "read-phase", &error_abort);
        const char *progress = reading ? "rx-progress" : "tx-progress";
        if (s->phase != (reading ? DIO_RECV : DIO_SEND) ||
            (reading ? s->received : s->sent) !=
            object_property_get_uint(OBJECT(controller), progress, &error_abort)) {
            goto bad;
        }
    }
    return 0;
bad:
    error_report(TYPE_DIO4480_REFERENCE ": invalid digital or bus state");
    return -EINVAL;
}

static const VMStateDescription dio_vmstate = {
    .name = TYPE_DIO4480_REFERENCE,
    .version_id = 1,
    .minimum_version_id = 1,
    .post_load = dio_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(profile, DIO4480State),
        VMSTATE_I2C_SLAVE(parent_obj, DIO4480State),
        VMSTATE_UINT8_ARRAY(regs, DIO4480State, 0x20),
        VMSTATE_UINT8(pointer, DIO4480State),
        VMSTATE_UINT8(phase, DIO4480State),
        VMSTATE_BOOL(pointer_valid, DIO4480State),
        VMSTATE_UINT32(sent, DIO4480State),
        VMSTATE_UINT32(received, DIO4480State),
        VMSTATE_UINT64(tx_bytes, DIO4480State),
        VMSTATE_UINT64(rx_bytes, DIO4480State),
        VMSTATE_UINT64(register_writes, DIO4480State),
        VMSTATE_UINT64(software_resets, DIO4480State),
        VMSTATE_END_OF_LIST()
    },
};

enum { GET_ID, GET_ENABLE, GET_SELECT, GET_STATUS0, GET_STATUS1,
       GET_TX, GET_RX, GET_WRITES, GET_RESETS };

static void dio_get_uint(Object *obj, Visitor *v, const char *name,
                         void *opaque, Error **errp)
{
    DIO4480State *s = DIO4480_REFERENCE(obj);
    uint64_t value;
    switch ((uintptr_t)opaque) {
    case GET_ID: value = s->regs[0]; break;
    case GET_ENABLE: value = s->regs[4]; break;
    case GET_SELECT: value = s->regs[5]; break;
    case GET_STATUS0: value = dio_status0(s); break;
    case GET_STATUS1: value = dio_status1(s); break;
    case GET_TX: value = s->tx_bytes; break;
    case GET_RX: value = s->rx_bytes; break;
    case GET_WRITES: value = s->register_writes; break;
    case GET_RESETS: value = s->software_resets; break;
    default: g_assert_not_reached();
    }
    visit_type_uint64(v, name, &value, errp);
}

static bool dio_false(Object *obj, Error **errp)
{
    return false;
}

static bool dio_mic_slow_valid(Object *obj, Error **errp)
{
    DIO4480State *s = DIO4480_REFERENCE(obj);
    return s->regs[0x0a] >= 1 && s->regs[0x0a] <= 250;
}

static void dio_init(Object *obj)
{
    static const struct { const char *name; unsigned id; } props[] = {
        { "device-id", GET_ID }, { "enable-register", GET_ENABLE },
        { "select-register", GET_SELECT }, { "switch-status0", GET_STATUS0 },
        { "switch-status1", GET_STATUS1 }, { "tx-bytes", GET_TX },
        { "rx-bytes", GET_RX }, { "register-writes", GET_WRITES },
        { "software-resets", GET_RESETS },
    };
    for (unsigned i = 0; i < ARRAY_SIZE(props); i++) {
        object_property_add(obj, props[i].name, "uint64", dio_get_uint,
                            NULL, NULL, (void *)(uintptr_t)props[i].id);
    }
    object_property_add_bool(obj, "analog-output-modeled", dio_false, NULL);
    object_property_add_bool(obj, "analog-timing-modeled", dio_false, NULL);
    object_property_add_bool(obj, "automatic-detection-modeled", dio_false, NULL);
    object_property_add_bool(obj, "mic-slow-setting-valid", dio_mic_slow_valid, NULL);
}

static void dio_realize(DeviceState *dev, Error **errp)
{
    DIO4480State *s = DIO4480_REFERENCE(dev);
    BusState *bus = qdev_get_parent_bus(dev);
    if (!bus || !object_dynamic_cast(OBJECT(bus->parent), TYPE_QCOM_SM8250_GENI_I2C) ||
        !object_property_get_bool(OBJECT(bus->parent), "dio4480-reference", errp) ||
        I2C_SLAVE(s)->address != DIO_ADDRESS) {
        error_setg(errp, TYPE_DIO4480_REFERENCE
                   ": requires the explicit GENI SE19 bus and address 0x42");
        return;
    }
    /* Equality also binds the destination's explicit power handoff. */
    s->profile = DIO_PROFILE ^ (s->firmware_powered ? UINT32_C(0x80000000) : 0);
    dio_reset(dev);
    qcom_geni_i2c_bind_rx_ready(QCOM_SM8250_GENI_I2C(bus->parent), dio_rx_ready, s);
}

static const Property dio_properties[] = {
    DEFINE_PROP_BOOL("firmware-powered", DIO4480State, firmware_powered, false),
};

static void dio_class_init(ObjectClass *klass, const void *data)
{
    I2CSlaveClass *sc = I2C_SLAVE_CLASS(klass);
    DeviceClass *dc = DEVICE_CLASS(klass);
    dc->user_creatable = false;
    dc->desc = "DIO4480 USB2/SBU digital switch reference endpoint";
    dc->realize = dio_realize;
    dc->vmsd = &dio_vmstate;
    device_class_set_props(dc, dio_properties);
    device_class_set_legacy_reset(dc, dio_reset);
    sc->event = dio_event;
    sc->send = dio_send;
    sc->recv = dio_recv;
}

static const TypeInfo dio_type = {
    .name = TYPE_DIO4480_REFERENCE,
    .parent = TYPE_I2C_SLAVE,
    .instance_size = sizeof(DIO4480State),
    .instance_init = dio_init,
    .class_init = dio_class_init,
};

static void dio_register_types(void)
{
    type_register_static(&dio_type);
}
type_init(dio_register_types)
