/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * DIO4480 finite digital I2C reference endpoint.
 *
 * DIOO DIO4480 Rev 1.0, register tables and I2C protocol, pp. 15-26.
 * Only identification and the controls used by Linux fsa4480 are modeled.
 * No analog switch, protection, cable, Type-C partner or PHY state is inferred.
 * See tb371fc/docs/dio4480-reference.md for the explicit reference policies.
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
#define DIO_PROFILE UINT32_C(0x44493031)
#define DIO_ADDRESS 0x42
#define DIO_REGISTER_COUNT 0x11

enum { DIO_IDLE, DIO_SEND, DIO_RECV };

struct DIO4480State {
    I2CSlave parent_obj;
    uint32_t profile;
    bool vcc, enn;
    bool wire_vcc, wire_enn;
    uint8_t regs[DIO_REGISTER_COUNT];
    uint8_t pointer, phase;
    bool pointer_valid, read_advance, read_nacked, power_aborted;
    uint32_t sent, received;
    uint64_t tx_bytes, rx_bytes, register_writes;
    uint64_t address_nacks, rejected_writes, rx_aborts, power_resets;
};

static bool dio_register(unsigned reg)
{
    return reg == 0x00 || reg == 0x04 || reg == 0x05 ||
           (reg >= 0x08 && reg <= 0x10);
}

static void dio_register_defaults(uint8_t *regs)
{
    memset(regs, 0, DIO_REGISTER_COUNT);
    regs[0x00] = 0xf1;
    regs[0x04] = 0x98;
    regs[0x05] = 0x18;
    for (unsigned i = 0x08; i <= 0x0c; i++) {
        regs[i] = 0x01;
    }
}

static void dio_protocol_reset(DIO4480State *s)
{
    s->pointer = 0;
    s->pointer_valid = false;
    s->phase = DIO_IDLE;
    s->read_advance = s->read_nacked = s->power_aborted = false;
    s->sent = s->received = 0;
}

static void dio_vcc_input(void *opaque, int n, int level)
{
    DIO4480State *s = opaque;

    if (s->vcc != !!level) {
        bool interrupted = s->power_aborted || s->phase != DIO_IDLE;

        s->vcc = !!level;
        /* Digital reference POR convention, not an analog ramp/retention model. */
        dio_register_defaults(s->regs);
        dio_protocol_reset(s);
        s->power_aborted = interrupted;
        s->power_resets++;
    }
}

static void dio_enn_input(void *opaque, int n, int level)
{
    DIO4480State *s = opaque;

    /* In this reference, ENN does not gate I2C or reset the digital bank. */
    s->enn = !!level;
}

static bool dio_can_recv(DIO4480State *s)
{
    unsigned next = s->pointer + (s->read_advance ? 1 : 0);

    return s->vcc && s->phase == DIO_RECV && !s->read_nacked &&
           s->pointer_valid && dio_register(next);
}

static bool dio_rx_ready(void *opaque)
{
    DIO4480State *s = opaque;
    bool ready = dio_can_recv(s);

    if (!ready) {
        s->rx_aborts++;
        qemu_log_mask(LOG_UNIMP, TYPE_DIO4480_REFERENCE
                      ": reference RX abort (power/phase/unsupported register)\n");
    }
    /* QEMU recv cannot return an error: this is not a slave data-NACK. */
    return ready;
}

static int dio_event(I2CSlave *dev, enum i2c_event event)
{
    DIO4480State *s = DIO4480_REFERENCE(dev);

    switch (event) {
    case I2C_START_SEND:
        if (!s->vcc) {
            s->address_nacks++;
            return 1;
        }
        /* A fresh START_WRITE is a new boundary after VCC restoration. */
        s->power_aborted = false;
        s->phase = DIO_SEND;
        s->sent = s->received = 0;
        s->read_advance = s->read_nacked = false;
        return 0;
    case I2C_START_RECV:
        if (!s->vcc || s->power_aborted || !s->pointer_valid ||
            !dio_register(s->pointer)) {
            s->address_nacks++;
            return 1;
        }
        s->phase = DIO_RECV;
        s->sent = s->received = 0;
        s->read_advance = s->read_nacked = false;
        return 0;
    case I2C_NACK:
        if (s->phase == DIO_RECV) {
            /* Explicit reference policy: retain the last delivered address. */
            s->read_advance = false;
            s->read_nacked = true;
        }
        return 0;
    case I2C_FINISH:
        s->power_aborted = false;
        s->phase = DIO_IDLE;
        s->sent = s->received = 0;
        s->read_advance = s->read_nacked = false;
        /* STOP preserves the register pointer and all committed controls. */
        return 0;
    default:
        return 1;
    }
}

static int dio_send(I2CSlave *dev, uint8_t byte)
{
    DIO4480State *s = DIO4480_REFERENCE(dev);

    if (!s->vcc || s->phase != DIO_SEND) {
        goto reject;
    }
    if (!s->sent) {
        if (!dio_register(byte)) {
            qemu_log_mask(LOG_UNIMP, TYPE_DIO4480_REFERENCE
                          ": unsupported register pointer 0x%02x\n", byte);
            goto reject;
        }
        s->pointer = byte;
        s->pointer_valid = true;
    } else {
        if (!dio_register(s->pointer) || s->pointer == 0x00 ||
            (s->pointer == 0x05 && (byte & 0x80))) {
            qemu_log_mask(LOG_UNIMP, TYPE_DIO4480_REFERENCE
                          ": unsupported write 0x%02x=0x%02x\n",
                          s->pointer, byte);
            goto reject;
        }
        /* Every accepted data byte commits before a later byte can fail. */
        s->regs[s->pointer] = byte;
        s->pointer++;
        s->register_writes++;
    }
    s->sent++;
    s->tx_bytes++;
    return 0;
reject:
    /* Reserved/unsupported writes use a declared reference refusal policy. */
    s->rejected_writes++;
    return 1;
}

static uint8_t dio_recv(I2CSlave *dev)
{
    DIO4480State *s = DIO4480_REFERENCE(dev);
    uint8_t value;

    assert(dio_can_recv(s));
    if (s->read_advance) {
        s->pointer++;
    }
    value = s->regs[s->pointer];
    s->read_advance = true;
    s->received++;
    s->rx_bytes++;
    return value;
}

static void dio_reset(DeviceState *dev)
{
    DIO4480State *s = DIO4480_REFERENCE(dev);

    /* A CPU/QUP/system reset is not removal of the external reference VCC. */
    dio_protocol_reset(s);
}

static int dio_pre_save(void *opaque)
{
    DIO4480State *s = opaque;

    s->wire_vcc = s->vcc;
    s->wire_enn = s->enn;
    return 0;
}

static bool dio_progress_valid(DIO4480State *s)
{
    unsigned count, first;

    if (s->phase == DIO_SEND && s->sent) {
        count = s->sent - 1; /* The first accepted byte was the pointer. */
        if (!count) {
            return dio_register(s->pointer);
        }
        if (count > s->pointer) {
            return false;
        }
        first = s->pointer - count;
        for (unsigned reg = first; reg < s->pointer; reg++) {
            if (!dio_register(reg) || reg == 0) {
                return false;
            }
        }
    } else if (s->phase == DIO_RECV && s->received) {
        count = s->received;
        if (count > (unsigned)s->pointer + 1) {
            return false;
        }
        first = (unsigned)s->pointer + 1 - count;
        for (unsigned reg = first; reg <= s->pointer; reg++) {
            if (!dio_register(reg)) {
                return false;
            }
        }
    }
    return true;
}

static int dio_post_load(void *opaque, int version)
{
    DIO4480State *s = opaque;
    I2CBus *bus = I2C_BUS(qdev_get_parent_bus(DEVICE(s)));
    DeviceState *controller = bus->qbus.parent;
    bool held = object_property_get_bool(OBJECT(controller), "bus-held",
                                         &error_abort);
    bool active = object_property_get_bool(OBJECT(controller), "command-active",
                                           &error_abort);
    uint8_t defaults[DIO_REGISTER_COUNT];

    dio_register_defaults(defaults);
    if (I2C_SLAVE(s)->address != DIO_ADDRESS ||
        s->wire_vcc != s->vcc || s->wire_enn != s->enn ||
        s->regs[0] != 0xf1 || (s->regs[5] & 0x80) ||
        s->phase > DIO_RECV || s->sent > UINT16_MAX ||
        s->received > UINT16_MAX || !dio_progress_valid(s) ||
        (s->sent && s->phase != DIO_SEND) ||
        (s->received && s->phase != DIO_RECV) ||
        ((s->read_advance || s->read_nacked) && s->phase != DIO_RECV) ||
        (s->read_advance && (!s->received || s->read_nacked)) ||
        (!s->pointer_valid && s->pointer) ||
        (s->pointer_valid && !dio_register(s->pointer) &&
         s->pointer != 0x06 && s->pointer != 0x11) ||
        (!held && (s->phase != DIO_IDLE || bus->saved_address != 0xff)) ||
        (held && bus->saved_address != DIO_ADDRESS) ||
        (s->power_aborted && !held) ||
        (held && !s->vcc && !s->power_aborted)) {
        goto bad;
    }
    for (unsigned i = 0; i < DIO_REGISTER_COUNT; i++) {
        if (!dio_register(i) && s->regs[i]) {
            goto bad;
        }
    }
    if (!s->vcc || s->power_aborted) {
        if (memcmp(s->regs, defaults, sizeof(defaults)) ||
            s->phase != DIO_IDLE || s->pointer_valid || s->sent ||
            s->received || s->read_advance || s->read_nacked) {
            goto bad;
        }
    } else if (held) {
        bool reading = object_property_get_bool(OBJECT(controller),
                                                 "read-phase", &error_abort);
        if (s->phase != (reading ? DIO_RECV : DIO_SEND)) {
            goto bad;
        }
        if (reading) {
            uint64_t received = object_property_get_uint(OBJECT(controller),
                                                         "rx-progress", &error_abort);
            if (!s->pointer_valid || !dio_register(s->pointer) ||
                s->received != received || s->read_nacked == active ||
                s->read_advance != (active && received != 0)) {
                goto bad;
            }
        } else if (s->sent != object_property_get_uint(OBJECT(controller),
                                                       "tx-progress", &error_abort) ||
                   (s->sent && !s->pointer_valid)) {
            goto bad;
        }
    }
    return 0;
bad:
    error_report(TYPE_DIO4480_REFERENCE ": invalid state or external inputs");
    return -EINVAL;
}

static const VMStateDescription dio_vmstate = {
    .name = TYPE_DIO4480_REFERENCE,
    .version_id = 1,
    .minimum_version_id = 1,
    .pre_save = dio_pre_save,
    .post_load = dio_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(profile, DIO4480State),
        VMSTATE_I2C_SLAVE(parent_obj, DIO4480State),
        VMSTATE_BOOL(wire_vcc, DIO4480State),
        VMSTATE_BOOL(wire_enn, DIO4480State),
        VMSTATE_UINT8_ARRAY(regs, DIO4480State, DIO_REGISTER_COUNT),
        VMSTATE_UINT8(pointer, DIO4480State),
        VMSTATE_UINT8(phase, DIO4480State),
        VMSTATE_BOOL(pointer_valid, DIO4480State),
        VMSTATE_BOOL(read_advance, DIO4480State),
        VMSTATE_BOOL(read_nacked, DIO4480State),
        VMSTATE_BOOL(power_aborted, DIO4480State),
        VMSTATE_UINT32(sent, DIO4480State),
        VMSTATE_UINT32(received, DIO4480State),
        VMSTATE_UINT64(tx_bytes, DIO4480State),
        VMSTATE_UINT64(rx_bytes, DIO4480State),
        VMSTATE_UINT64(register_writes, DIO4480State),
        VMSTATE_UINT64(address_nacks, DIO4480State),
        VMSTATE_UINT64(rejected_writes, DIO4480State),
        VMSTATE_UINT64(rx_aborts, DIO4480State),
        VMSTATE_UINT64(power_resets, DIO4480State),
        VMSTATE_END_OF_LIST()
    },
};

enum {
    GET_ID, GET_ENABLE, GET_SELECT, GET_POINTER, GET_TX_BYTES, GET_RX_BYTES,
    GET_WRITES, GET_ADDRESS_NACKS, GET_REJECTED_WRITES, GET_RX_ABORTS,
    GET_POWER_RESETS, GET_VCC, GET_ENN, GET_POINTER_VALID, GET_POWER_ABORTED,
    GET_FALSE,
};

static void dio_get_uint(Object *obj, Visitor *v, const char *name,
                         void *opaque, Error **errp)
{
    DIO4480State *s = DIO4480_REFERENCE(obj);
    uint64_t value;

    switch ((uintptr_t)opaque) {
    case GET_ID: value = s->regs[0]; break;
    case GET_ENABLE: value = s->regs[4]; break;
    case GET_SELECT: value = s->regs[5]; break;
    case GET_POINTER: value = s->pointer; break;
    case GET_TX_BYTES: value = s->tx_bytes; break;
    case GET_RX_BYTES: value = s->rx_bytes; break;
    case GET_WRITES: value = s->register_writes; break;
    case GET_ADDRESS_NACKS: value = s->address_nacks; break;
    case GET_REJECTED_WRITES: value = s->rejected_writes; break;
    case GET_RX_ABORTS: value = s->rx_aborts; break;
    case GET_POWER_RESETS: value = s->power_resets; break;
    default: g_assert_not_reached();
    }
    visit_type_uint64(v, name, &value, errp);
}

static void dio_get_bool(Object *obj, Visitor *v, const char *name,
                         void *opaque, Error **errp)
{
    DIO4480State *s = DIO4480_REFERENCE(obj);
    bool value;

    switch ((uintptr_t)opaque) {
    case GET_VCC: value = s->vcc; break;
    case GET_ENN: value = s->enn; break;
    case GET_POINTER_VALID: value = s->pointer_valid; break;
    case GET_POWER_ABORTED: value = s->power_aborted; break;
    case GET_FALSE: value = false; break;
    default: g_assert_not_reached();
    }
    visit_type_bool(v, name, &value, errp);
}

static char *dio_timing_hex(Object *obj, Error **errp)
{
    DIO4480State *s = DIO4480_REFERENCE(obj);

    return g_strdup_printf("%02x%02x%02x%02x%02x%02x%02x%02x%02x",
        s->regs[8], s->regs[9], s->regs[10], s->regs[11], s->regs[12],
        s->regs[13], s->regs[14], s->regs[15], s->regs[16]);
}

static void dio_init(Object *obj)
{
    DeviceState *dev = DEVICE(obj);
    static const struct { const char *name; unsigned id; } ints[] = {
        { "device-id", GET_ID }, { "switch-enable-register", GET_ENABLE },
        { "switch-select-register", GET_SELECT }, { "register-pointer", GET_POINTER },
        { "tx-bytes", GET_TX_BYTES }, { "rx-bytes", GET_RX_BYTES },
        { "register-writes", GET_WRITES }, { "address-nacks", GET_ADDRESS_NACKS },
        { "rejected-writes", GET_REJECTED_WRITES }, { "rx-aborts", GET_RX_ABORTS },
        { "power-resets", GET_POWER_RESETS },
    }, bools[] = {
        { "vcc-present", GET_VCC }, { "enn-high", GET_ENN },
        { "i2c-powered", GET_VCC }, { "pointer-valid", GET_POINTER_VALID },
        { "transfer-power-aborted", GET_POWER_ABORTED },
        { "analog-output-modeled", GET_FALSE },
    };

    qdev_init_gpio_in_named(dev, dio_vcc_input, "vcc", 1);
    qdev_init_gpio_in_named(dev, dio_enn_input, "enn", 1);
    object_property_add_str(obj, "timing-registers-hex", dio_timing_hex, NULL);
    for (unsigned i = 0; i < ARRAY_SIZE(ints); i++) {
        object_property_add(obj, ints[i].name, "uint64", dio_get_uint,
                            NULL, NULL, (void *)(uintptr_t)ints[i].id);
    }
    for (unsigned i = 0; i < ARRAY_SIZE(bools); i++) {
        object_property_add(obj, bools[i].name, "bool", dio_get_bool,
                            NULL, NULL, (void *)(uintptr_t)bools[i].id);
    }
}

static void dio_realize(DeviceState *dev, Error **errp)
{
    DIO4480State *s = DIO4480_REFERENCE(dev);
    BusState *bus = qdev_get_parent_bus(dev);

    if (!bus || !object_dynamic_cast(OBJECT(bus->parent),
                                     TYPE_QCOM_SM8250_GENI_I2C) ||
        !object_property_get_bool(OBJECT(bus->parent), "dio4480-reference", errp)) {
        error_setg(errp, TYPE_DIO4480_REFERENCE
                   ": requires the explicit GENI DIO4480 reference bus");
        return;
    }
    if (I2C_SLAVE(s)->address != DIO_ADDRESS) {
        error_setg(errp, TYPE_DIO4480_REFERENCE ": address must be 0x42");
        return;
    }
    s->profile = DIO_PROFILE;
    dio_register_defaults(s->regs);
    dio_protocol_reset(s);
    qcom_geni_i2c_bind_rx_ready(QCOM_SM8250_GENI_I2C(bus->parent), dio_rx_ready, s);
}

static void dio_class_init(ObjectClass *klass, const void *data)
{
    I2CSlaveClass *sc = I2C_SLAVE_CLASS(klass);
    DeviceClass *dc = DEVICE_CLASS(klass);

    dc->user_creatable = false;
    dc->desc = "DIO4480 finite digital I2C reference endpoint";
    dc->realize = dio_realize;
    dc->vmsd = &dio_vmstate;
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
