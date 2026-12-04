/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * NXP TFA9894 (TFA2 N1A1) synthetic-reference I2C register endpoint.
 *
 * Bound to the TB371FC GENI I2C15 (0x00884000) quad smart-amplifier topology
 * at 0x34..0x37 with active-high TLMM reset GPIOs 115/117/118/116 and the
 * TFA9894_N1A1_I2C_RegisterMap register field contract.
 *
 * Scope is strictly synthetic-reference digital control/status registers:
 * no analog acoustics, speaker excursion/thermal physics, TDM PCM streaming,
 * or CoolFlux DSP firmware execution is claimed.
 */
#include "qemu/osdep.h"
#include "hw/i2c/tfa9894-reference.h"
#include "hw/misc/qcom-sm8250-geni-i2c.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-properties.h"
#include "migration/vmstate.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "qemu/error-report.h"
#include "qemu/log.h"
#include "qemu/module.h"

#define TFA_REG_SYS_CONTROL0   0x00
#define TFA_REG_SYS_CONTROL1   0x01
#define TFA_REG_SYS_CONTROL2   0x02
#define TFA_REG_REVISIONNUMBER 0x03
#define TFA_REG_STATUS_FLAGS0  0x10
#define TFA_REG_STATUS_FLAGS1  0x11
#define TFA_REG_STATUS_FLAGS2  0x12
#define TFA_REG_STATUS_FLAGS3  0x13
#define TFA_REG_STATUS_FLAGS4  0x14
#define TFA_REG_BATTERYVOLTAGE 0x15
#define TFA_REG_TEMPERATURE    0x16
#define TFA_REG_VDDP_VOLTAGE   0x17
#define TFA_REG_AMP_CONFIG     0x52
#define TFA_REG_MTP_STATUS     0xa2
#define TFA_REG_MTP0           0xf0
#define TFA_REG_R25C           0xf5

/* SYS_CONTROL0 (0x00) bitfields */
#define TFA_CTL0_PWDN          UINT16_C(0x0001)
#define TFA_CTL0_I2CR          UINT16_C(0x0002)
#define TFA_CTL0_AMPE          UINT16_C(0x0008)

/* SYS_CONTROL1 (0x01) bitfields */
#define TFA_CTL1_MANSCONF      UINT16_C(0x0004)

/* STATUS_FLAGS0 (0x10) bitfields from TFA9894_N1A1_I2C_RegisterMap */
#define TFA_ST0_VDDS           UINT16_C(0x0001)
#define TFA_ST0_PLLS           UINT16_C(0x0002)
#define TFA_ST0_OTDS           UINT16_C(0x0004)
#define TFA_ST0_OVDS           UINT16_C(0x0008)
#define TFA_ST0_UVDS           UINT16_C(0x0010)
#define TFA_ST0_CLKS           UINT16_C(0x0040)
#define TFA_ST0_SWS            UINT16_C(0x0800)
#define TFA_ST0_AMPS           UINT16_C(0x1000)
#define TFA_ST0_AREFS          UINT16_C(0x2000)

/* STATUS_FLAGS2 (0x12) bitfields */
#define TFA_ST2_OCPOK_MASK     UINT16_C(0x000f)
#define TFA_ST2_MANOPER        UINT16_C(0x0040)

/* STATUS_FLAGS4 (0x14): MANSTATE occupies bits 6:3 */
#define TFA_MANSTATE_SHIFT     3

#define TFA_REG_COUNT          256

enum {
    TFA_IDLE = 0,
    TFA_SEND = 1,
    TFA_RECV = 2,
};

struct TFA9894State {
    I2CSlave parent_obj;
    uint32_t profile;
    bool pin_out;
    bool pin_oe;
    bool in_reset;
    bool wire_out;
    bool wire_oe;
    uint16_t regs[TFA_REG_COUNT];
    bool pointer_valid;
    bool hi_pending;
    uint8_t pointer;
    uint8_t write_hi;
    uint8_t phase;
    uint8_t received;
    uint16_t read_word;
    uint32_t sent;
    uint64_t i2c_tx_count;
    uint64_t i2c_rx_count;
    uint64_t register_writes;
    uint64_t software_resets;
    uint64_t hardware_resets;
};

static bool tfa9894_valid_address(uint8_t addr)
{
    return addr >= TFA9894_BASE_ADDRESS &&
           addr < TFA9894_BASE_ADDRESS + TFA9894_QUAD_COUNT;
}

static uint16_t tfa9894_por_value(unsigned reg)
{
    switch (reg) {
    case TFA_REG_SYS_CONTROL0:
        return TFA_CTL0_PWDN;
    case TFA_REG_SYS_CONTROL1:
        return 0x0000;
    case TFA_REG_SYS_CONTROL2:
        return 0x0800;
    case TFA_REG_REVISIONNUMBER:
        return TFA9894_REVISION;
    case TFA_REG_BATTERYVOLTAGE:
        return 0x02bc;
    case TFA_REG_TEMPERATURE:
        return 0x0019;
    case TFA_REG_VDDP_VOLTAGE:
        return 0x0134;
    case TFA_REG_AMP_CONFIG:
        return 0xb617;
    case TFA_REG_MTP_STATUS:
        return 0x0003;
    case TFA_REG_MTP0:
        return 0x0003;
    case TFA_REG_R25C:
        return TFA9894_R25C_DEFAULT_MOHM;
    default:
        return 0x0000;
    }
}

static bool tfa9894_is_readonly(unsigned reg)
{
    return reg == TFA_REG_REVISIONNUMBER ||
           (reg >= TFA_REG_STATUS_FLAGS0 && reg <= TFA_REG_STATUS_FLAGS4) ||
           reg == TFA_REG_R25C;
}

static uint8_t tfa9894_manstate(const TFA9894State *s)
{
    bool pwdn = (s->regs[TFA_REG_SYS_CONTROL0] & TFA_CTL0_PWDN) != 0;
    bool ampe = (s->regs[TFA_REG_SYS_CONTROL0] & TFA_CTL0_AMPE) != 0;
    bool mansconf = (s->regs[TFA_REG_SYS_CONTROL1] & TFA_CTL1_MANSCONF) != 0;

    if (pwdn) {
        return 0;
    }
    if (!mansconf) {
        return 1;
    }
    if (!ampe) {
        return 6;
    }
    return 9;
}

static uint16_t tfa9894_status_flags0(const TFA9894State *s)
{
    bool pwdn = (s->regs[TFA_REG_SYS_CONTROL0] & TFA_CTL0_PWDN) != 0;
    bool ampe = (s->regs[TFA_REG_SYS_CONTROL0] & TFA_CTL0_AMPE) != 0;
    uint16_t flags = TFA_ST0_VDDS | TFA_ST0_OTDS | TFA_ST0_OVDS |
                     TFA_ST0_UVDS | TFA_ST0_AREFS;

    if (!pwdn) {
        flags |= TFA_ST0_PLLS | TFA_ST0_CLKS;
        if (ampe) {
            flags |= TFA_ST0_SWS | TFA_ST0_AMPS;
        }
    }
    return flags;
}

static uint16_t tfa9894_status_flags2(const TFA9894State *s)
{
    uint16_t flags = TFA_ST2_OCPOK_MASK;

    if (tfa9894_manstate(s) == 9) {
        flags |= TFA_ST2_MANOPER;
    }
    return flags;
}

static uint16_t tfa9894_status_flags4(const TFA9894State *s)
{
    return (uint16_t)tfa9894_manstate(s) << TFA_MANSTATE_SHIFT;
}

static uint16_t tfa9894_read_reg(const TFA9894State *s, uint8_t reg)
{
    switch (reg) {
    case TFA_REG_REVISIONNUMBER:
        return TFA9894_REVISION;
    case TFA_REG_STATUS_FLAGS0:
        return tfa9894_status_flags0(s);
    case TFA_REG_STATUS_FLAGS1:
        return 0x0000;
    case TFA_REG_STATUS_FLAGS2:
        return tfa9894_status_flags2(s);
    case TFA_REG_STATUS_FLAGS3:
        return 0x0000;
    case TFA_REG_STATUS_FLAGS4:
        return tfa9894_status_flags4(s);
    case TFA_REG_R25C:
        return TFA9894_R25C_DEFAULT_MOHM;
    default:
        return s->regs[reg];
    }
}

static void tfa9894_por_registers(TFA9894State *s)
{
    unsigned i;

    for (i = 0; i < TFA_REG_COUNT; i++) {
        s->regs[i] = tfa9894_por_value(i);
    }
}

static void tfa9894_protocol_reset(TFA9894State *s, bool clear_pointer)
{
    if (clear_pointer) {
        s->pointer = 0;
        s->pointer_valid = false;
    }
    s->hi_pending = false;
    s->write_hi = 0;
    s->phase = TFA_IDLE;
    s->received = 0;
    s->read_word = 0;
    s->sent = 0;
}

static void tfa9894_write_reg(TFA9894State *s, uint8_t reg, uint16_t word)
{
    if (reg == TFA_REG_SYS_CONTROL0 && (word & TFA_CTL0_I2CR)) {
        tfa9894_por_registers(s);
        s->software_resets++;
        return;
    }
    if (tfa9894_is_readonly(reg)) {
        return;
    }
    s->regs[reg] = word;
}

static void tfa9894_reset_pin_input(void *opaque, int n, int level)
{
    TFA9894State *s = TFA9894_REFERENCE(opaque);
    bool was_reset = s->in_reset;
    bool now_reset;

    if (n == 0) {
        s->pin_out = !!level;
    } else {
        s->pin_oe = !!level;
    }
    /* Active-high reset pad: undriven TLMM pad pulls low (released). */
    now_reset = s->pin_oe && s->pin_out;
    s->in_reset = now_reset;
    if (now_reset && !was_reset) {
        tfa9894_por_registers(s);
        tfa9894_protocol_reset(s, true);
        s->hardware_resets++;
    } else if (!now_reset && was_reset) {
        tfa9894_por_registers(s);
        tfa9894_protocol_reset(s, true);
    }
}

static bool tfa9894_rx_ready(void *opaque)
{
    TFA9894State *s = TFA9894_REFERENCE(opaque);

    return !s->in_reset && s->phase == TFA_RECV &&
           s->pointer_valid && s->received < 2;
}

static int tfa9894_event(I2CSlave *dev, enum i2c_event event)
{
    TFA9894State *s = TFA9894_REFERENCE(dev);

    switch (event) {
    case I2C_START_SEND:
        if (s->in_reset) {
            return 1;
        }
        s->phase = TFA_SEND;
        s->sent = 0;
        s->received = 0;
        s->read_word = 0;
        s->hi_pending = false;
        s->write_hi = 0;
        return 0;
    case I2C_START_RECV:
        if (s->in_reset || !s->pointer_valid) {
            return 1;
        }
        s->phase = TFA_RECV;
        s->sent = 0;
        s->received = 0;
        s->hi_pending = false;
        s->write_hi = 0;
        s->read_word = tfa9894_read_reg(s, s->pointer);
        return 0;
    case I2C_FINISH:
        tfa9894_protocol_reset(s, false);
        return 0;
    case I2C_NACK:
        return 0;
    default:
        return 1;
    }
}

static int tfa9894_send(I2CSlave *dev, uint8_t byte)
{
    TFA9894State *s = TFA9894_REFERENCE(dev);

    if (s->in_reset || s->phase != TFA_SEND || s->sent >= UINT16_MAX) {
        return 1;
    }
    if (s->sent == 0) {
        s->pointer = byte;
        s->pointer_valid = true;
    } else if (!s->hi_pending) {
        s->write_hi = byte;
        s->hi_pending = true;
    } else {
        uint16_t word = ((uint16_t)s->write_hi << 8) | byte;

        s->hi_pending = false;
        s->write_hi = 0;
        tfa9894_write_reg(s, s->pointer, word);
        s->pointer++;
        s->register_writes++;
    }
    s->sent++;
    s->i2c_tx_count++;
    return 0;
}

static uint8_t tfa9894_recv(I2CSlave *dev)
{
    TFA9894State *s = TFA9894_REFERENCE(dev);
    uint8_t value;

    if (!tfa9894_rx_ready(s)) {
        qemu_log_mask(LOG_GUEST_ERROR, TYPE_TFA9894_REFERENCE
                      ": receive without controller qualification\n");
        return 0xff;
    }
    if (s->received == 0) {
        value = (uint8_t)(s->read_word >> 8);
        s->received = 1;
    } else {
        value = (uint8_t)(s->read_word & 0xff);
        s->received = 2;
        s->pointer++;
        s->read_word = 0;
    }
    s->i2c_rx_count++;
    return value;
}

static void tfa9894_reset(DeviceState *dev)
{
    TFA9894State *s = TFA9894_REFERENCE(dev);

    s->in_reset = s->pin_oe && s->pin_out;
    tfa9894_por_registers(s);
    tfa9894_protocol_reset(s, true);
    s->i2c_tx_count = 0;
    s->i2c_rx_count = 0;
    s->register_writes = 0;
    s->software_resets = 0;
    s->hardware_resets = 0;
}

static int tfa9894_pre_save(void *opaque)
{
    TFA9894State *s = opaque;

    s->wire_out = s->pin_out;
    s->wire_oe = s->pin_oe;
    return 0;
}

static int tfa9894_post_load(void *opaque, int version_id)
{
    TFA9894State *s = opaque;
    I2CBus *bus = I2C_BUS(qdev_get_parent_bus(DEVICE(s)));
    DeviceState *controller = bus->qbus.parent;
    uint8_t addr = I2C_SLAVE(s)->address;
    bool held = object_property_get_bool(OBJECT(controller), "bus-held",
                                         &error_abort);
    bool active_here = held && bus->saved_address == addr;
    unsigned i;

    (void)version_id;
    if (!tfa9894_valid_address(addr) ||
        s->wire_out != s->pin_out || s->wire_oe != s->pin_oe ||
        s->in_reset != (s->pin_oe && s->pin_out) ||
        (s->regs[TFA_REG_SYS_CONTROL0] & TFA_CTL0_I2CR) ||
        s->phase > TFA_RECV || s->received > 2 || s->sent > UINT16_MAX ||
        (!s->pointer_valid && s->pointer != 0) ||
        (!s->hi_pending && s->write_hi != 0)) {
        goto bad;
    }
    for (i = 0; i < TFA_REG_COUNT; i++) {
        if (tfa9894_is_readonly(i) && s->regs[i] != tfa9894_por_value(i)) {
            goto bad;
        }
        if (s->in_reset && s->regs[i] != tfa9894_por_value(i)) {
            goto bad;
        }
    }
    if (s->in_reset &&
        (active_here || s->phase != TFA_IDLE || s->pointer_valid ||
         s->hi_pending || s->sent || s->received || s->read_word)) {
        goto bad;
    }
    if (!active_here) {
        if (s->phase != TFA_IDLE || s->hi_pending || s->sent ||
            s->received || s->read_word) {
            goto bad;
        }
    } else {
        bool reading = object_property_get_bool(OBJECT(controller),
                                                "read-phase", &error_abort);
        if (s->phase != (reading ? TFA_RECV : TFA_SEND)) {
            goto bad;
        }
        if (reading) {
            uint64_t rx_prog = object_property_get_uint(OBJECT(controller),
                                                        "rx-progress",
                                                        &error_abort);
            if (!s->pointer_valid || s->hi_pending || s->sent ||
                s->received != rx_prog ||
                (s->received < 2 &&
                 s->read_word != tfa9894_read_reg(s, s->pointer)) ||
                (s->received == 2 && s->read_word != 0)) {
                goto bad;
            }
        } else {
            uint64_t tx_prog = object_property_get_uint(OBJECT(controller),
                                                        "tx-progress",
                                                        &error_abort);
            bool expect_hi = s->sent >= 2 && (s->sent % 2) == 0;
            if (s->received || s->read_word || s->sent != tx_prog ||
                (s->sent > 0 && !s->pointer_valid) ||
                s->hi_pending != expect_hi) {
                goto bad;
            }
        }
    }
    return 0;

bad:
    error_report(TYPE_TFA9894_REFERENCE ": invalid migration state");
    return -EINVAL;
}

static const VMStateDescription tfa9894_vmstate = {
    .name = TYPE_TFA9894_REFERENCE,
    .version_id = 1,
    .minimum_version_id = 1,
    .pre_save = tfa9894_pre_save,
    .post_load = tfa9894_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(profile, TFA9894State),
        VMSTATE_I2C_SLAVE(parent_obj, TFA9894State),
        VMSTATE_BOOL(wire_out, TFA9894State),
        VMSTATE_BOOL(wire_oe, TFA9894State),
        VMSTATE_BOOL(in_reset, TFA9894State),
        VMSTATE_UINT16_ARRAY(regs, TFA9894State, TFA_REG_COUNT),
        VMSTATE_BOOL(pointer_valid, TFA9894State),
        VMSTATE_BOOL(hi_pending, TFA9894State),
        VMSTATE_UINT8(pointer, TFA9894State),
        VMSTATE_UINT8(write_hi, TFA9894State),
        VMSTATE_UINT8(phase, TFA9894State),
        VMSTATE_UINT8(received, TFA9894State),
        VMSTATE_UINT16(read_word, TFA9894State),
        VMSTATE_UINT32(sent, TFA9894State),
        VMSTATE_UINT64(i2c_tx_count, TFA9894State),
        VMSTATE_UINT64(i2c_rx_count, TFA9894State),
        VMSTATE_UINT64(register_writes, TFA9894State),
        VMSTATE_UINT64(software_resets, TFA9894State),
        VMSTATE_UINT64(hardware_resets, TFA9894State),
        VMSTATE_END_OF_LIST()
    },
};

enum {
    GET_REVISION,
    GET_SYS_CONTROL0,
    GET_SYS_CONTROL1,
    GET_SYS_CONTROL2,
    GET_STATUS_FLAGS0,
    GET_STATUS_FLAGS4,
    GET_MANSTATE,
    GET_R25C_MOHM,
    GET_I2C_TX_COUNT,
    GET_I2C_RX_COUNT,
    GET_REGISTER_WRITES,
    GET_SOFTWARE_RESETS,
    GET_HARDWARE_RESETS,
    GET_SYNTHETIC_ONLY,
    GET_FALSE,
    GET_IN_RESET,
    GET_I2C_READY,
    GET_POWERDOWN,
    GET_AMP_ENABLED,
    GET_CONFIGURED,
};

static void tfa9894_get_uint(Object *obj, Visitor *v, const char *name,
                             void *opaque, Error **errp)
{
    TFA9894State *s = TFA9894_REFERENCE(obj);
    uint64_t value;

    switch ((uintptr_t)opaque) {
    case GET_REVISION:
        value = TFA9894_REVISION;
        break;
    case GET_SYS_CONTROL0:
        value = s->regs[TFA_REG_SYS_CONTROL0];
        break;
    case GET_SYS_CONTROL1:
        value = s->regs[TFA_REG_SYS_CONTROL1];
        break;
    case GET_SYS_CONTROL2:
        value = s->regs[TFA_REG_SYS_CONTROL2];
        break;
    case GET_STATUS_FLAGS0:
        value = tfa9894_status_flags0(s);
        break;
    case GET_STATUS_FLAGS4:
        value = tfa9894_status_flags4(s);
        break;
    case GET_MANSTATE:
        value = tfa9894_manstate(s);
        break;
    case GET_R25C_MOHM:
        value = s->regs[TFA_REG_R25C];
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
    case GET_SOFTWARE_RESETS:
        value = s->software_resets;
        break;
    case GET_HARDWARE_RESETS:
        value = s->hardware_resets;
        break;
    default:
        g_assert_not_reached();
    }
    visit_type_uint64(v, name, &value, errp);
}

static void tfa9894_get_bool(Object *obj, Visitor *v, const char *name,
                             void *opaque, Error **errp)
{
    TFA9894State *s = TFA9894_REFERENCE(obj);
    bool value;

    switch ((uintptr_t)opaque) {
    case GET_SYNTHETIC_ONLY:
        value = true;
        break;
    case GET_FALSE:
        value = false;
        break;
    case GET_IN_RESET:
        value = s->in_reset;
        break;
    case GET_I2C_READY:
        value = !s->in_reset;
        break;
    case GET_POWERDOWN:
        value = (s->regs[TFA_REG_SYS_CONTROL0] & TFA_CTL0_PWDN) != 0;
        break;
    case GET_AMP_ENABLED:
        value = (s->regs[TFA_REG_SYS_CONTROL0] & TFA_CTL0_AMPE) != 0;
        break;
    case GET_CONFIGURED:
        value = (s->regs[TFA_REG_SYS_CONTROL1] & TFA_CTL1_MANSCONF) != 0;
        break;
    default:
        g_assert_not_reached();
    }
    visit_type_bool(v, name, &value, errp);
}

static void tfa9894_init(Object *obj)
{
    static const struct {
        const char *name;
        unsigned id;
    } ints[] = {
        { "revision", GET_REVISION },
        { "sys-control0", GET_SYS_CONTROL0 },
        { "sys-control1", GET_SYS_CONTROL1 },
        { "sys-control2", GET_SYS_CONTROL2 },
        { "status-flags0", GET_STATUS_FLAGS0 },
        { "status-flags4", GET_STATUS_FLAGS4 },
        { "manstate", GET_MANSTATE },
        { "r25c-mohm", GET_R25C_MOHM },
        { "i2c-tx-count", GET_I2C_TX_COUNT },
        { "i2c-rx-count", GET_I2C_RX_COUNT },
        { "register-writes", GET_REGISTER_WRITES },
        { "software-resets", GET_SOFTWARE_RESETS },
        { "hardware-resets", GET_HARDWARE_RESETS },
    }, bools[] = {
        { "synthetic-reference-only", GET_SYNTHETIC_ONLY },
        { "analog-audio-modeled", GET_FALSE },
        { "dsp-firmware-modeled", GET_FALSE },
        { "in-reset", GET_IN_RESET },
        { "i2c-ready", GET_I2C_READY },
        { "powerdown", GET_POWERDOWN },
        { "amp-enabled", GET_AMP_ENABLED },
        { "configured", GET_CONFIGURED },
    };
    unsigned i;

    qdev_init_gpio_in_named(DEVICE(obj), tfa9894_reset_pin_input,
                            "reset-pin", 2);
    for (i = 0; i < ARRAY_SIZE(ints); i++) {
        object_property_add(obj, ints[i].name, "uint64", tfa9894_get_uint,
                            NULL, NULL, (void *)(uintptr_t)ints[i].id);
    }
    for (i = 0; i < ARRAY_SIZE(bools); i++) {
        object_property_add(obj, bools[i].name, "bool", tfa9894_get_bool,
                            NULL, NULL, (void *)(uintptr_t)bools[i].id);
    }
}

static void tfa9894_realize(DeviceState *dev, Error **errp)
{
    TFA9894State *s = TFA9894_REFERENCE(dev);
    BusState *bus = qdev_get_parent_bus(dev);
    uint8_t addr = I2C_SLAVE(s)->address;

    if (!bus || !object_dynamic_cast(OBJECT(bus->parent),
                                     TYPE_QCOM_SM8250_GENI_I2C) ||
        !object_property_get_bool(OBJECT(bus->parent), "tfa9894-reference",
                                  errp)) {
        error_setg(errp, TYPE_TFA9894_REFERENCE
                   ": requires the explicit GENI SE15 TFA9894 reference bus");
        return;
    }
    if (!tfa9894_valid_address(addr)) {
        error_setg(errp, TYPE_TFA9894_REFERENCE
                   ": address must be in 0x34..0x37");
        return;
    }
    s->profile = TFA9894_PROFILE_ID;
    tfa9894_reset(dev);
    qcom_geni_i2c_bind_tfa9894_rx_ready(QCOM_SM8250_GENI_I2C(bus->parent),
                                        addr, tfa9894_rx_ready, s);
}

static void tfa9894_class_init(ObjectClass *klass, const void *data)
{
    I2CSlaveClass *sc = I2C_SLAVE_CLASS(klass);
    DeviceClass *dc = DEVICE_CLASS(klass);

    (void)data;
    dc->user_creatable = false;
    dc->desc = "NXP TFA9894 synthetic-reference I2C register endpoint";
    dc->realize = tfa9894_realize;
    dc->vmsd = &tfa9894_vmstate;
    device_class_set_legacy_reset(dc, tfa9894_reset);
    sc->event = tfa9894_event;
    sc->send = tfa9894_send;
    sc->recv = tfa9894_recv;
}

static const TypeInfo tfa9894_type = {
    .name = TYPE_TFA9894_REFERENCE,
    .parent = TYPE_I2C_SLAVE,
    .instance_size = sizeof(TFA9894State),
    .instance_init = tfa9894_init,
    .class_init = tfa9894_class_init,
};

static void tfa9894_register_types(void)
{
    type_register_static(&tfa9894_type);
}

type_init(tfa9894_register_types)
