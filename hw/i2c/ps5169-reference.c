/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * PS5169 digital register endpoint for the explicit TB371FC reference bus.
 *
 * Register addresses and masks follow the Linux PS5169 v3 driver and the
 * TB371FC R207 diagnostic. The board's power wiring and reset register image
 * are unknown. A caller must supply an explicit 256-byte handoff fixture and
 * select firmware-powered=on before any transaction can acknowledge.
 * This model has no USB, DP, AUX electrical or link-training behavior.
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

#define TYPE_PS5169_REFERENCE "ps5169-reference"
OBJECT_DECLARE_SIMPLE_TYPE(PS5169State, PS5169_REFERENCE)
#define PS_PROFILE UINT32_C(0x50533031)
#define PS_STOCK_SEQ_PROFILE UINT32_C(0x50533032)
#define PS_ADDRESS 0x28
enum { PS_IDLE, PS_SEND, PS_RECV };

struct PS5169State {
    I2CSlave parent_obj;
    char *handoff_file;
    bool firmware_powered;
    bool stock_seq_profile;
    bool loaded, powered, pointer_valid;
    uint8_t seed[256], regs[256], wire_seed[256];
    bool wire_loaded, wire_initial_power;
    uint32_t profile;
    uint8_t pointer, phase, sent, received;
    uint64_t tx_bytes, rx_bytes, register_writes, software_resets;
};

static uint32_t ps_expected_profile(const PS5169State *s)
{
    return s->stock_seq_profile ? PS_STOCK_SEQ_PROFILE : PS_PROFILE;
}

static bool ps_writable(const PS5169State *s, unsigned reg)
{
    switch (reg) {
    case 0x40: /* route */
    case 0x50: case 0x51: case 0x52: case 0x54: /* EQ */
    case 0x5c: case 0x5d: case 0x5e: /* gain/EQ */
    case 0x77: case 0x78: /* EQ */
    case 0x8d: case 0x90: /* LFPS */
    case 0x9f: case 0xa0: case 0xa1: /* AUX polarity/monitor and HPD */
        return true;
    case 0x04: /* TB371FC Round 8 base idle config (0x44) */
    case 0x55 ... 0x5b: /* Round 8 EQ/gain clear tuning */
    case 0x5f ... 0x61: /* Round 8 misc/gain/bias tuning */
    case 0x65 ... 0x67: /* Round 8 bias tuning */
    case 0x75: /* Round 8 EQ bias tuning (0x0c) */
    case 0x9d: /* Round 8 I2C soft reset (0x80 -> 0x00) */
        return s->stock_seq_profile;
    default:
        return false;
    }
}

static bool ps_readable(const PS5169State *s, unsigned reg)
{
    return ps_writable(s, reg) || (reg >= 0xac && reg <= 0xaf);
}

static void ps_protocol_reset(PS5169State *s)
{
    s->phase = PS_IDLE;
    s->pointer = 0;
    s->pointer_valid = false;
    s->sent = s->received = 0;
}

static bool ps_ready(PS5169State *s)
{
    return s->loaded && s->powered;
}

static void ps_power(void *opaque, int n, int level)
{
    PS5169State *s = opaque;
    bool powered = level && s->loaded;

    if (level && !s->loaded) {
        qemu_log_mask(LOG_GUEST_ERROR, TYPE_PS5169_REFERENCE
                      ": power request without an explicit handoff fixture\n");
    }
    if (powered != s->powered) {
        s->powered = powered;
        ps_protocol_reset(s);
        if (powered) {
            /* A new explicit virtual handoff, not a silicon reset value. */
            memcpy(s->regs, s->seed, sizeof(s->regs));
        } else {
            memset(s->regs, 0, sizeof(s->regs));
        }
    }
}

/* QEMU I2C recv has no error return; qualify each byte before the callback. */
static bool ps_rx_ready(void *opaque)
{
    PS5169State *s = opaque;

    return ps_ready(s) && s->phase == PS_RECV && s->pointer_valid &&
           s->received < 2 && ps_readable(s, s->pointer);
}

static int ps_event(I2CSlave *dev, enum i2c_event event)
{
    PS5169State *s = PS5169_REFERENCE(dev);

    switch (event) {
    case I2C_START_SEND:
        if (!ps_ready(s)) {
            return 1;
        }
        s->phase = PS_SEND;
        s->sent = s->received = 0;
        s->pointer_valid = false;
        return 0;
    case I2C_START_RECV:
        if (!ps_ready(s) || !s->pointer_valid ||
            !ps_readable(s, s->pointer)) {
            return 1;
        }
        s->phase = PS_RECV;
        s->sent = s->received = 0;
        return 0;
    case I2C_FINISH:
        s->phase = PS_IDLE;
        s->sent = s->received = 0;
        /* The register pointer survives STOP as well as repeated START. */
        return 0;
    case I2C_NACK:
        return 0;
    default:
        return 1;
    }
}

static int ps_send(I2CSlave *dev, uint8_t byte)
{
    PS5169State *s = PS5169_REFERENCE(dev);

    if (!ps_ready(s) || s->phase != PS_SEND || s->sent >= 2) {
        return 1;
    }
    if (!s->sent) {
        if (!ps_readable(s, byte)) {
            qemu_log_mask(LOG_UNIMP, TYPE_PS5169_REFERENCE
                          ": unsupported register pointer 0x%02x\n", byte);
            return 1;
        }
        s->pointer = byte;
        s->pointer_valid = true;
    } else {
        if (!s->pointer_valid || !ps_writable(s, s->pointer)) {
            return 1;
        }
        if (s->stock_seq_profile && s->pointer == 0x9d && (byte & 0x80)) {
            /*
             * Round 8 stock soft reset restores explicit handoff baseline
             * (preserving RO 0xac..0xaf) rather than inventing silicon POR.
             */
            memcpy(s->regs, s->seed, sizeof(s->regs));
            s->software_resets++;
        }
        s->regs[s->pointer] = byte;
        s->register_writes++;
    }
    s->sent++;
    s->tx_bytes++;
    return 0;
}

static uint8_t ps_recv(I2CSlave *dev)
{
    PS5169State *s = PS5169_REFERENCE(dev);
    uint8_t byte;

    if (!ps_rx_ready(s)) {
        qemu_log_mask(LOG_GUEST_ERROR, TYPE_PS5169_REFERENCE
                      ": receive without controller qualification\n");
        return 0xff;
    }
    byte = s->regs[s->pointer++];
    s->received++;
    s->rx_bytes++;
    return byte;
}

static void ps_reset(DeviceState *dev)
{
    /* Machine/controller reset does not assert an unknown physical reset pin. */
    ps_protocol_reset(PS5169_REFERENCE(dev));
}

static int ps_pre_save(void *opaque)
{
    PS5169State *s = opaque;

    s->profile = ps_expected_profile(s);
    s->wire_loaded = s->loaded;
    s->wire_initial_power = s->firmware_powered;
    memcpy(s->wire_seed, s->seed, sizeof(s->seed));
    return 0;
}

static int ps_pre_load(void *opaque)
{
    PS5169State *s = opaque;

    s->software_resets = 0;
    return 0;
}

static int ps_post_load(void *opaque, int version_id)
{
    PS5169State *s = opaque;

    if (s->profile != ps_expected_profile(s) || s->wire_loaded != s->loaded ||
        s->wire_initial_power != s->firmware_powered ||
        memcmp(s->wire_seed, s->seed, sizeof(s->seed)) ||
        (s->powered && !s->loaded) || s->phase > PS_RECV ||
        s->sent > 2 || s->received > 2 ||
        (s->phase != PS_SEND && s->sent) ||
        (s->phase != PS_RECV && s->received) ||
        (!s->powered && (s->phase != PS_IDLE || s->pointer_valid))) {
        goto invalid;
    }
    for (unsigned i = 0; i < sizeof(s->regs); i++) {
        if ((!s->powered && s->regs[i]) ||
            (s->powered && !ps_writable(s, i) && s->regs[i] != s->seed[i])) {
            goto invalid;
        }
    }
    return 0;
invalid:
    error_report(TYPE_PS5169_REFERENCE ": incompatible fixture or invalid state");
    return -EINVAL;
}

static bool ps_stock_seq_needed(void *opaque)
{
    return ((PS5169State *)opaque)->stock_seq_profile;
}

static int ps_stock_seq_post_load(void *opaque, int version_id)
{
    PS5169State *s = opaque;

    if (!s->stock_seq_profile) {
        error_report(TYPE_PS5169_REFERENCE
                     ": incompatible fixture or invalid state");
        return -EINVAL;
    }
    return 0;
}

static const VMStateDescription ps_stock_seq_vmstate = {
    .name = TYPE_PS5169_REFERENCE "/stock-seq",
    .version_id = 1,
    .minimum_version_id = 1,
    .needed = ps_stock_seq_needed,
    .post_load = ps_stock_seq_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT64(software_resets, PS5169State),
        VMSTATE_END_OF_LIST()
    },
};

static const VMStateDescription ps_vmstate = {
    .name = TYPE_PS5169_REFERENCE,
    .version_id = 1,
    .minimum_version_id = 1,
    .pre_save = ps_pre_save,
    .pre_load = ps_pre_load,
    .post_load = ps_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_I2C_SLAVE(parent_obj, PS5169State),
        VMSTATE_UINT32(profile, PS5169State),
        VMSTATE_BOOL(wire_loaded, PS5169State),
        VMSTATE_BOOL(wire_initial_power, PS5169State),
        VMSTATE_UINT8_ARRAY(wire_seed, PS5169State, 256),
        VMSTATE_BOOL(powered, PS5169State),
        VMSTATE_UINT8_ARRAY(regs, PS5169State, 256),
        VMSTATE_BOOL(pointer_valid, PS5169State),
        VMSTATE_UINT8(pointer, PS5169State),
        VMSTATE_UINT8(phase, PS5169State),
        VMSTATE_UINT8(sent, PS5169State),
        VMSTATE_UINT8(received, PS5169State),
        VMSTATE_UINT64(tx_bytes, PS5169State),
        VMSTATE_UINT64(rx_bytes, PS5169State),
        VMSTATE_UINT64(register_writes, PS5169State),
        VMSTATE_END_OF_LIST()
    },
    .subsections = (const VMStateDescription * const []) {
        &ps_stock_seq_vmstate,
        NULL
    },
};

enum { GET_ROUTE, GET_AUX_POLARITY, GET_AUX_MONITOR, GET_HPD,
       GET_ID, GET_REVISION, GET_TX, GET_RX, GET_WRITES,
       GET_SOFT_RESET_REG, GET_SW_RESETS, GET_PROFILE,
       GET_POWER, GET_LOADED, GET_READY, GET_SOFT_RESET_ASSERTED, GET_FALSE };

static void ps_get_uint(Object *obj, Visitor *v, const char *name,
                        void *opaque, Error **errp)
{
    PS5169State *s = PS5169_REFERENCE(obj);
    uint64_t value;

    switch ((uintptr_t)opaque) {
    case GET_ROUTE: value = s->regs[0x40]; break;
    case GET_AUX_POLARITY: value = s->regs[0x9f]; break;
    case GET_AUX_MONITOR: value = s->regs[0xa0]; break;
    case GET_HPD: value = s->regs[0xa1]; break;
    case GET_ID: value = s->regs[0xac] | (s->regs[0xad] << 8); break;
    case GET_REVISION: value = s->regs[0xae] | (s->regs[0xaf] << 8); break;
    case GET_TX: value = s->tx_bytes; break;
    case GET_RX: value = s->rx_bytes; break;
    case GET_WRITES: value = s->register_writes; break;
    case GET_SOFT_RESET_REG: value = s->regs[0x9d]; break;
    case GET_SW_RESETS: value = s->software_resets; break;
    case GET_PROFILE: value = ps_expected_profile(s); break;
    default: g_assert_not_reached();
    }
    visit_type_uint64(v, name, &value, errp);
}

static void ps_get_bool(Object *obj, Visitor *v, const char *name,
                        void *opaque, Error **errp)
{
    PS5169State *s = PS5169_REFERENCE(obj);
    bool value;

    switch ((uintptr_t)opaque) {
    case GET_POWER: value = s->powered; break;
    case GET_LOADED: value = s->loaded; break;
    case GET_READY: value = ps_ready(s); break;
    case GET_SOFT_RESET_ASSERTED:
        value = s->stock_seq_profile && s->powered && (s->regs[0x9d] & 0x80);
        break;
    case GET_FALSE: value = false; break;
    default: g_assert_not_reached();
    }
    visit_type_bool(v, name, &value, errp);
}

static char *ps_registers(Object *obj, Error **errp)
{
    PS5169State *s = PS5169_REFERENCE(obj);
    GString *str = g_string_sized_new(512);

    for (unsigned i = 0; i < sizeof(s->regs); i++) {
        g_string_append_printf(str, "%02x", s->regs[i]);
    }
    return g_string_free(str, false);
}

static void ps_init(Object *obj)
{
    static const struct { const char *name; unsigned id; } ints[] = {
        { "route-register", GET_ROUTE }, { "aux-polarity", GET_AUX_POLARITY },
        { "aux-monitor", GET_AUX_MONITOR }, { "hpd-register", GET_HPD },
        { "chip-id", GET_ID }, { "reference-revision", GET_REVISION },
        { "tx-bytes", GET_TX }, { "rx-bytes", GET_RX },
        { "register-writes", GET_WRITES },
        { "soft-reset-register", GET_SOFT_RESET_REG },
        { "software-resets", GET_SW_RESETS },
        { "reference-identity", GET_PROFILE },
    };
    static const struct { const char *name; unsigned id; } bools[] = {
        { "powered", GET_POWER }, { "handoff-loaded", GET_LOADED },
        { "i2c-ready", GET_READY },
        { "soft-reset-asserted", GET_SOFT_RESET_ASSERTED },
        { "analog-output-modeled", GET_FALSE },
    };

    qdev_init_gpio_in_named(DEVICE(obj), ps_power, "reference-power", 1);
    object_property_add_str(obj, "registers-hex", ps_registers, NULL);
    for (unsigned i = 0; i < ARRAY_SIZE(ints); i++) {
        object_property_add(obj, ints[i].name, "uint64", ps_get_uint,
                            NULL, NULL, (void *)(uintptr_t)ints[i].id);
    }
    for (unsigned i = 0; i < ARRAY_SIZE(bools); i++) {
        object_property_add(obj, bools[i].name, "bool", ps_get_bool,
                            NULL, NULL, (void *)(uintptr_t)bools[i].id);
    }
}

static void ps_realize(DeviceState *dev, Error **errp)
{
    PS5169State *s = PS5169_REFERENCE(dev);
    BusState *bus = qdev_get_parent_bus(dev);
    g_autofree char *bytes = NULL;
    gsize size = 0;
    g_autoptr(GError) error = NULL;

    Error *local_err = NULL;
    bool bus_stock_seq;

    if (!bus || !object_dynamic_cast(OBJECT(bus->parent),
                                     TYPE_QCOM_SM8250_GENI_I2C) ||
        !object_property_get_bool(OBJECT(bus->parent), "ps5169-reference",
                                  &local_err)) {
        error_free(local_err);
        error_setg(errp, TYPE_PS5169_REFERENCE
                   ": requires the explicit GENI PS5169 reference bus");
        return;
    }
    bus_stock_seq = object_property_get_bool(OBJECT(bus->parent),
                                             "ps5169-stock-seq", &local_err);
    if (local_err || s->stock_seq_profile != bus_stock_seq) {
        error_free(local_err);
        error_setg(errp, TYPE_PS5169_REFERENCE
                   ": stock-seq-profile must match bus ps5169-stock-seq");
        return;
    }
    if (I2C_SLAVE(s)->address != PS_ADDRESS) {
        error_setg(errp, TYPE_PS5169_REFERENCE ": address must be 0x28");
        return;
    }
    if (s->handoff_file) {
        if (!g_file_get_contents(s->handoff_file, &bytes, &size, &error)) {
            error_setg(errp, TYPE_PS5169_REFERENCE ": cannot read handoff: %s",
                       error->message);
            return;
        }
        if (size != sizeof(s->seed) ||
            (uint8_t)bytes[0xac] != 0x87 || (uint8_t)bytes[0xad] != 0x69) {
            error_setg(errp, TYPE_PS5169_REFERENCE
                       ": handoff must contain 256 bytes and ID 0x6987");
            return;
        }
        memcpy(s->seed, bytes, sizeof(s->seed));
        s->loaded = true;
    }
    if (s->firmware_powered && !s->loaded) {
        error_setg(errp, TYPE_PS5169_REFERENCE
                   ": firmware-powered requires an explicit handoff-file");
        return;
    }
    s->profile = ps_expected_profile(s);
    s->software_resets = 0;
    ps_reset(dev);
    ps_power(s, 0, s->firmware_powered);
    qcom_geni_i2c_bind_rx_ready(QCOM_SM8250_GENI_I2C(bus->parent),
                                ps_rx_ready, s);
}

static const Property ps_properties[] = {
    DEFINE_PROP_STRING("handoff-file", PS5169State, handoff_file),
    DEFINE_PROP_BOOL("firmware-powered", PS5169State, firmware_powered, false),
    DEFINE_PROP_BOOL("stock-seq-profile", PS5169State, stock_seq_profile, false),
};

static void ps_class_init(ObjectClass *klass, const void *data)
{
    I2CSlaveClass *sc = I2C_SLAVE_CLASS(klass);
    DeviceClass *dc = DEVICE_CLASS(klass);

    dc->user_creatable = false;
    dc->desc = "PS5169 explicit digital handoff register endpoint";
    dc->realize = ps_realize;
    dc->vmsd = &ps_vmstate;
    device_class_set_props(dc, ps_properties);
    device_class_set_legacy_reset(dc, ps_reset);
    sc->event = ps_event;
    sc->send = ps_send;
    sc->recv = ps_recv;
}

static const TypeInfo ps_type = {
    .name = TYPE_PS5169_REFERENCE,
    .parent = TYPE_I2C_SLAVE,
    .instance_size = sizeof(PS5169State),
    .instance_init = ps_init,
    .class_init = ps_class_init,
};

static void ps_register_types(void)
{
    type_register_static(&ps_type);
}
type_init(ps_register_types)
