/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * ON Semiconductor NB7VPQ904M synthetic-reference I2C register endpoint.
 *
 * Implements the exact Linux 6.12 drivers/usb/typec/mux/nb7vpq904m.c 8-bit
 * register map on SM8250 GENI I2C15 (0x00884000) at address 0x1c:
 *   - 0x00        : GEN_DEV_SET (POR 0xfb: CHIP_EN | OP_MODE=USB | CHNA..D_EN)
 *   - 0x01/3/5/7  : EQ_SETTING_REG(0..3) (CHNA..CHND)
 *   - 0x02/4/6/8  : OUTPUT_COMPRESSION_AND_POL_REG(0..3) (CHNA..CHND)
 *   - 0x09        : AUX_CC_REG (POR 0x02: disconnected/USB safe)
 *   - 0x0a..0x16  : reserved read-only 0x00
 *   - 0x17        : CHIP_VERSION_REG (read-only 0x01)
 *   - 0x18/a/c/e  : FLAT_GAIN_REG(0..3) (CHNA..CHND)
 *   - 0x19/b/d/f  : LOSS_MATCH_REG(0..3) (CHNA..CHND)
 *   - >= 0x20     : out of range (NACK, exceeds regmap max_register 0x1f)
 *
 * Scope is strictly synthetic-reference digital I2C register semantics: no
 * analog USB 3.2 / DisplayPort 1.4 redriver electrical path or AUX PHY is
 * claimed.
 */
#include "qemu/osdep.h"
#include "hw/i2c/nb7vpq904m-reference.h"
#include "hw/misc/qcom-sm8250-geni-i2c.h"
#include "migration/vmstate.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "qemu/error-report.h"
#include "qemu/log.h"
#include "qemu/module.h"

#define NB7_REG_GEN_DEV_SET     0x00
#define NB7_REG_AUX_CC          0x09
#define NB7_REG_CHIP_VERSION    0x17
#define NB7_REG_FLAT_GAIN_BASE  0x18

#define NB7_GEN_DEV_CHIP_EN     UINT8_C(0x01)

enum {
    NB7_IDLE = 0,
    NB7_SEND = 1,
    NB7_RECV = 2,
};

struct NB7VPQ904MState {
    I2CSlave parent_obj;
    uint32_t profile;
    uint8_t regs[NB7VPQ904M_REG_COUNT];
    bool pointer_valid;
    uint8_t pointer;
    uint8_t phase;
    uint8_t received;
    uint32_t sent;
    uint64_t i2c_tx_count;
    uint64_t i2c_rx_count;
    uint64_t register_writes;
};

static bool nb7_is_writable(unsigned reg)
{
    return reg <= NB7_REG_AUX_CC ||
           (reg >= NB7_REG_FLAT_GAIN_BASE && reg < NB7VPQ904M_REG_COUNT);
}

static void nb7_por_registers(NB7VPQ904MState *s)
{
    memset(s->regs, 0, sizeof(s->regs));
    s->regs[NB7_REG_GEN_DEV_SET] = NB7VPQ904M_GEN_DEV_SET_POR;
    s->regs[NB7_REG_AUX_CC] = NB7VPQ904M_AUX_CC_POR;
    s->regs[NB7_REG_CHIP_VERSION] = NB7VPQ904M_CHIP_VERSION;
}

static void nb7_protocol_reset(NB7VPQ904MState *s, bool clear_pointer)
{
    if (clear_pointer) {
        s->pointer = 0;
        s->pointer_valid = false;
    }
    s->phase = NB7_IDLE;
    s->sent = 0;
    s->received = 0;
}

static bool nb7_rx_ready(void *opaque)
{
    NB7VPQ904MState *s = NB7VPQ904M_REFERENCE(opaque);

    return s->phase == NB7_RECV && s->pointer_valid &&
           s->pointer < NB7VPQ904M_REG_COUNT && s->received < 2;
}

static int nb7_event(I2CSlave *dev, enum i2c_event event)
{
    NB7VPQ904MState *s = NB7VPQ904M_REFERENCE(dev);

    switch (event) {
    case I2C_START_SEND:
        s->phase = NB7_SEND;
        s->sent = 0;
        s->received = 0;
        return 0;
    case I2C_START_RECV:
        if (!s->pointer_valid || s->pointer >= NB7VPQ904M_REG_COUNT) {
            return 1;
        }
        s->phase = NB7_RECV;
        s->sent = 0;
        s->received = 0;
        return 0;
    case I2C_FINISH:
        nb7_protocol_reset(s, false);
        return 0;
    case I2C_NACK:
        return 0;
    default:
        return 1;
    }
}

static int nb7_send(I2CSlave *dev, uint8_t byte)
{
    NB7VPQ904MState *s = NB7VPQ904M_REFERENCE(dev);

    if (s->phase != NB7_SEND || s->sent >= UINT16_MAX) {
        return 1;
    }
    if (s->sent == 0) {
        if (byte >= NB7VPQ904M_REG_COUNT) {
            s->pointer = 0;
            s->pointer_valid = false;
            qemu_log_mask(LOG_UNIMP, TYPE_NB7VPQ904M_REFERENCE
                          ": register pointer 0x%02x exceeds max 0x1f\n", byte);
            return 1;
        }
        s->pointer = byte;
        s->pointer_valid = true;
    } else {
        if (!s->pointer_valid || s->pointer >= NB7VPQ904M_REG_COUNT) {
            return 1;
        }
        if (nb7_is_writable(s->pointer)) {
            s->regs[s->pointer] = byte;
            s->register_writes++;
        }
        s->pointer++;
    }
    s->sent++;
    s->i2c_tx_count++;
    return 0;
}

static uint8_t nb7_recv(I2CSlave *dev)
{
    NB7VPQ904MState *s = NB7VPQ904M_REFERENCE(dev);
    uint8_t value;

    if (!nb7_rx_ready(s)) {
        qemu_log_mask(LOG_GUEST_ERROR, TYPE_NB7VPQ904M_REFERENCE
                      ": receive without controller qualification\n");
        return 0xff;
    }
    value = s->regs[s->pointer++];
    s->received++;
    s->i2c_rx_count++;
    return value;
}

static void nb7_reset(DeviceState *dev)
{
    NB7VPQ904MState *s = NB7VPQ904M_REFERENCE(dev);

    nb7_por_registers(s);
    nb7_protocol_reset(s, true);
    s->i2c_tx_count = 0;
    s->i2c_rx_count = 0;
    s->register_writes = 0;
}

static int nb7_post_load(void *opaque, int version_id)
{
    NB7VPQ904MState *s = opaque;
    I2CBus *bus = I2C_BUS(qdev_get_parent_bus(DEVICE(s)));
    DeviceState *controller = bus->qbus.parent;
    uint8_t addr = I2C_SLAVE(s)->address;
    bool held = object_property_get_bool(OBJECT(controller), "bus-held",
                                         &error_abort);
    bool active_here = held && bus->saved_address == addr;
    unsigned i;

    (void)version_id;
    if (addr != NB7VPQ904M_I2C_ADDRESS ||
        s->regs[NB7_REG_CHIP_VERSION] != NB7VPQ904M_CHIP_VERSION ||
        s->phase > NB7_RECV ||
        s->pointer > NB7VPQ904M_REG_COUNT ||
        (!s->pointer_valid && s->pointer != 0) ||
        s->received > 2 ||
        s->sent > UINT16_MAX) {
        goto bad;
    }
    for (i = 0; i < NB7VPQ904M_REG_COUNT; i++) {
        if (i != NB7_REG_CHIP_VERSION && !nb7_is_writable(i) &&
            s->regs[i] != 0) {
            goto bad;
        }
    }
    if (!active_here) {
        if (s->phase != NB7_IDLE || s->sent != 0 || s->received != 0) {
            goto bad;
        }
    } else {
        bool reading = object_property_get_bool(OBJECT(controller),
                                                "read-phase", &error_abort);
        if (s->phase != (reading ? NB7_RECV : NB7_SEND)) {
            goto bad;
        }
        if (reading) {
            uint64_t rx_prog = object_property_get_uint(OBJECT(controller),
                                                        "rx-progress",
                                                        &error_abort);
            if (!s->pointer_valid || s->sent != 0 || s->received != rx_prog) {
                goto bad;
            }
        } else {
            uint64_t tx_prog = object_property_get_uint(OBJECT(controller),
                                                        "tx-progress",
                                                        &error_abort);
            if (s->received != 0 || s->sent != tx_prog ||
                (s->sent > 0 && !s->pointer_valid)) {
                goto bad;
            }
        }
    }
    return 0;

bad:
    error_report(TYPE_NB7VPQ904M_REFERENCE ": invalid migration state");
    return -EINVAL;
}

static const VMStateDescription nb7_vmstate = {
    .name = TYPE_NB7VPQ904M_REFERENCE,
    .version_id = 1,
    .minimum_version_id = 1,
    .post_load = nb7_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(profile, NB7VPQ904MState),
        VMSTATE_I2C_SLAVE(parent_obj, NB7VPQ904MState),
        VMSTATE_UINT8_ARRAY(regs, NB7VPQ904MState, NB7VPQ904M_REG_COUNT),
        VMSTATE_BOOL(pointer_valid, NB7VPQ904MState),
        VMSTATE_UINT8(pointer, NB7VPQ904MState),
        VMSTATE_UINT8(phase, NB7VPQ904MState),
        VMSTATE_UINT8(received, NB7VPQ904MState),
        VMSTATE_UINT32(sent, NB7VPQ904MState),
        VMSTATE_UINT64(i2c_tx_count, NB7VPQ904MState),
        VMSTATE_UINT64(i2c_rx_count, NB7VPQ904MState),
        VMSTATE_UINT64(register_writes, NB7VPQ904MState),
        VMSTATE_END_OF_LIST()
    },
};

enum {
    GET_CHIP_VERSION,
    GET_GEN_DEV_SET,
    GET_OP_MODE,
    GET_CHANNEL_ENABLE_MASK,
    GET_AUX_CC,
    GET_I2C_TX_COUNT,
    GET_I2C_RX_COUNT,
    GET_REGISTER_WRITES,
    GET_SYNTHETIC_ONLY,
    GET_FALSE,
    GET_CHIP_ENABLED,
    GET_TRUE,
};

static void nb7_get_uint(Object *obj, Visitor *v, const char *name,
                         void *opaque, Error **errp)
{
    NB7VPQ904MState *s = NB7VPQ904M_REFERENCE(obj);
    uint64_t value;

    switch ((uintptr_t)opaque) {
    case GET_CHIP_VERSION:
        value = NB7VPQ904M_CHIP_VERSION;
        break;
    case GET_GEN_DEV_SET:
        value = s->regs[NB7_REG_GEN_DEV_SET];
        break;
    case GET_OP_MODE:
        value = (s->regs[NB7_REG_GEN_DEV_SET] >> 1) & 0x07;
        break;
    case GET_CHANNEL_ENABLE_MASK:
        value = (s->regs[NB7_REG_GEN_DEV_SET] >> 4) & 0x0f;
        break;
    case GET_AUX_CC:
        value = s->regs[NB7_REG_AUX_CC];
        break;
    case GET_I2C_TX_COUNT:
        value = s->i2c_tx_count;
        break;
    case GET_I2C_RX_COUNT:
        value = s->i2c_rx_count;
        break;
    case GET_REGISTER_WRITES:
        value = s->register_writes;
        break;
    default:
        g_assert_not_reached();
    }
    visit_type_uint64(v, name, &value, errp);
}

static void nb7_get_bool(Object *obj, Visitor *v, const char *name,
                         void *opaque, Error **errp)
{
    NB7VPQ904MState *s = NB7VPQ904M_REFERENCE(obj);
    bool value;

    switch ((uintptr_t)opaque) {
    case GET_SYNTHETIC_ONLY:
    case GET_TRUE:
        value = true;
        break;
    case GET_FALSE:
        value = false;
        break;
    case GET_CHIP_ENABLED:
        value = (s->regs[NB7_REG_GEN_DEV_SET] & NB7_GEN_DEV_CHIP_EN) != 0;
        break;
    default:
        g_assert_not_reached();
    }
    visit_type_bool(v, name, &value, errp);
}

static char *nb7_registers_hex(Object *obj, Error **errp)
{
    NB7VPQ904MState *s = NB7VPQ904M_REFERENCE(obj);
    GString *str = g_string_sized_new(NB7VPQ904M_REG_COUNT * 2);
    unsigned i;

    (void)errp;
    for (i = 0; i < NB7VPQ904M_REG_COUNT; i++) {
        g_string_append_printf(str, "%02x", s->regs[i]);
    }
    return g_string_free(str, false);
}

static void nb7_init(Object *obj)
{
    static const struct {
        const char *name;
        unsigned id;
    } ints[] = {
        { "chip-version", GET_CHIP_VERSION },
        { "gen-dev-set", GET_GEN_DEV_SET },
        { "op-mode", GET_OP_MODE },
        { "channel-enable-mask", GET_CHANNEL_ENABLE_MASK },
        { "aux-cc", GET_AUX_CC },
        { "i2c-tx-count", GET_I2C_TX_COUNT },
        { "i2c-rx-count", GET_I2C_RX_COUNT },
        { "register-writes", GET_REGISTER_WRITES },
    }, bools[] = {
        { "synthetic-reference-only", GET_SYNTHETIC_ONLY },
        { "analog-signal-modeled", GET_FALSE },
        { "dp-aux-phy-modeled", GET_FALSE },
        { "chip-enabled", GET_CHIP_ENABLED },
        { "i2c-ready", GET_TRUE },
    };
    unsigned i;

    object_property_add_str(obj, "registers-hex", nb7_registers_hex, NULL);
    for (i = 0; i < ARRAY_SIZE(ints); i++) {
        object_property_add(obj, ints[i].name, "uint64", nb7_get_uint,
                            NULL, NULL, (void *)(uintptr_t)ints[i].id);
    }
    for (i = 0; i < ARRAY_SIZE(bools); i++) {
        object_property_add(obj, bools[i].name, "bool", nb7_get_bool,
                            NULL, NULL, (void *)(uintptr_t)bools[i].id);
    }
}

static void nb7_realize(DeviceState *dev, Error **errp)
{
    NB7VPQ904MState *s = NB7VPQ904M_REFERENCE(dev);
    BusState *bus = qdev_get_parent_bus(dev);
    uint8_t addr = I2C_SLAVE(s)->address;

    if (!bus || !object_dynamic_cast(OBJECT(bus->parent),
                                     TYPE_QCOM_SM8250_GENI_I2C) ||
        !object_property_get_bool(OBJECT(bus->parent), "nb7vpq904m-reference",
                                  &error_abort)) {
        error_setg(errp, TYPE_NB7VPQ904M_REFERENCE
                   ": requires the explicit GENI SE15 NB7VPQ904M reference bus");
        return;
    }
    if (addr != NB7VPQ904M_I2C_ADDRESS) {
        error_setg(errp, TYPE_NB7VPQ904M_REFERENCE
                   ": address must be 0x1c");
        return;
    }
    s->profile = NB7VPQ904M_PROFILE_ID;
    nb7_reset(dev);
    qcom_geni_i2c_bind_nb7vpq904m_rx_ready(QCOM_SM8250_GENI_I2C(bus->parent),
                                           nb7_rx_ready, s);
}

static void nb7_class_init(ObjectClass *klass, const void *data)
{
    I2CSlaveClass *sc = I2C_SLAVE_CLASS(klass);
    DeviceClass *dc = DEVICE_CLASS(klass);

    (void)data;
    dc->user_creatable = false;
    dc->desc = "ON Semi NB7VPQ904M synthetic-reference Type-C redriver endpoint";
    dc->realize = nb7_realize;
    dc->vmsd = &nb7_vmstate;
    device_class_set_legacy_reset(dc, nb7_reset);
    sc->event = nb7_event;
    sc->send = nb7_send;
    sc->recv = nb7_recv;
}

static const TypeInfo nb7_type = {
    .name = TYPE_NB7VPQ904M_REFERENCE,
    .parent = TYPE_I2C_SLAVE,
    .instance_size = sizeof(NB7VPQ904MState),
    .instance_init = nb7_init,
    .class_init = nb7_class_init,
};

static void nb7_register_types(void)
{
    type_register_static(&nb7_type);
}

type_init(nb7_register_types)
