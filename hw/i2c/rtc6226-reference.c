/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Richwave RTC6226 FM radio tuner synthetic-reference I2C register endpoint.
 *
 * Bound to SM8250 GENI SE15 (0x00884000) at 7-bit address 0x64, matching the
 * live physical TB371FC stock DT/driver binding alongside quad TFA9894
 * (0x34..0x37) and optional NB7VPQ904M (0x1c).
 *
 * Wire contract (drivers/media/radio/rtc6226/radio-rtc6226-i2c.c):
 *   - Write: [reg_addr, data_hi, data_lo] (8-bit address + 16-bit big-endian)
 *   - Read:  [reg_addr] followed by 2*N big-endian bytes with auto-increment
 *            register pointer (supports both single-reg 2B reads and
 *            rtc6226_get_all_registers() 32B burst reads from 0x00..0x0f).
 *
 * Non-claims: no RF demodulation, antenna reception, RDS frames, or I2S PCM.
 */
#include "qemu/osdep.h"
#include "hw/i2c/geni-reference-bus.h"
#include "hw/i2c/rtc6226-reference.h"
#include "hw/core/irq.h"
#include "hw/misc/qcom-sm8250-geni-i2c.h"
#include "migration/vmstate.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "qemu/error-report.h"
#include "qemu/log.h"
#include "qemu/module.h"

#define RTC_REG_DEVICEID      0x00
#define RTC_REG_CHIPID        0x01
#define RTC_REG_MPXCFG        0x02
#define RTC_REG_CHANNEL       0x03
#define RTC_REG_SYSCFG        0x04
#define RTC_REG_SEEKCFG1      0x05
#define RTC_REG_POWERCFG      0x06
#define RTC_REG_PADCFG        0x07
#define RTC_REG_BANKCFG       0x08
#define RTC_REG_SEEKCFG2      0x09
#define RTC_REG_STATUS        0x0a
#define RTC_REG_RSSI          0x0b
#define RTC_REG_BA_DATA       0x0c
#define RTC_REG_BB_DATA       0x0d
#define RTC_REG_BC_DATA       0x0e
#define RTC_REG_BD_DATA       0x0f
#define RTC_REG_AUDIOCFG      0x12
#define RTC_REG_RADIOCFG      0x13
#define RTC_REG_RADIOSEEKCFG1 0x14
#define RTC_REG_RADIOSEEKCFG2 0x15
#define RTC_REG_I2SCFG        0x1c
#define RTC_REG_PATCH_40      0x40
#define RTC_REG_PATCH_8E      0x8e

#define RTC_WAKE_RESET_MAGIC  UINT16_C(0x16aa)
#define RTC_WAKE_BOOT_MAGIC   UINT16_C(0x96aa)

#define RTC_MPX_MONO          UINT16_C(0x2000)
#define RTC_CH_TUNE           UINT16_C(0x8000)
#define RTC_CH_MASK           UINT16_C(0x7fff)
#define RTC_SEEK_ENABLE       UINT16_C(0x8000)
#define RTC_SEEK_UP           UINT16_C(0x4000)
#define RTC_PWR_ENABLE        UINT16_C(0x8000)
#define RTC_PWR_DISABLE       UINT16_C(0x4000)

#define RTC_STATUS_STD        UINT16_C(0x4000)
#define RTC_STATUS_SI         UINT16_C(0x0400)
#define RTC_SYNTHETIC_RSSI    UINT16_C(0x0048)

#define RTC_REG_COUNT         256

enum {
    RTC_IDLE = 0,
    RTC_SEND = 1,
    RTC_RECV = 2,
};

struct RTC6226State {
    I2CSlave parent_obj;
    uint32_t profile;
    bool core_enabled;
    bool std_latched;
    bool tuned;
    uint16_t tuned_channel;
    uint16_t regs[RTC_REG_COUNT];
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
    uint64_t soft_resets;
    uint64_t wakeups;
    uint64_t tune_count;
    uint64_t seek_count;
    qemu_irq fmint;
    bool fmint_pending;
    uint64_t fmint_count;
};

static bool rtc_powered(const RTC6226State *s)
{
    return s->core_enabled &&
           (s->regs[RTC_REG_POWERCFG] & RTC_PWR_ENABLE) != 0 &&
           (s->regs[RTC_REG_POWERCFG] & RTC_PWR_DISABLE) == 0;
}

static void rtc_update_fmint(RTC6226State *s)
{
    qemu_set_irq(s->fmint, !s->fmint_pending);
}

static void rtc_load_por(RTC6226State *s)
{
    memset(s->regs, 0, sizeof(s->regs));
    s->regs[RTC_REG_DEVICEID] = RTC6226_DEVICE_ID_VALUE;
    s->regs[RTC_REG_CHIPID] = RTC6226_CHIP_ID_VALUE;
    s->regs[RTC_REG_POWERCFG] = RTC_PWR_DISABLE;
    s->core_enabled = false;
    s->std_latched = false;
    s->tuned = false;
    s->tuned_channel = 0;
    s->fmint_pending = false;
    rtc_update_fmint(s);
}

static uint16_t rtc_read_register(const RTC6226State *s, uint8_t reg)
{
    switch (reg) {
    case RTC_REG_DEVICEID:
        return RTC6226_DEVICE_ID_VALUE;
    case RTC_REG_CHIPID:
        return RTC6226_CHIP_ID_VALUE;
    case RTC_REG_STATUS: {
        uint16_t st = 0;
        if (s->std_latched) {
            st |= RTC_STATUS_STD;
        }
        if (rtc_powered(s) && s->tuned &&
            (s->regs[RTC_REG_MPXCFG] & RTC_MPX_MONO) == 0) {
            st |= RTC_STATUS_SI;
        }
        return st;
    }
    case RTC_REG_RSSI:
        return (rtc_powered(s) && s->tuned) ? RTC_SYNTHETIC_RSSI : 0x0000;
    case RTC_REG_BA_DATA:
    case RTC_REG_BB_DATA:
    case RTC_REG_BC_DATA:
    case RTC_REG_BD_DATA:
        return 0x0000;
    default:
        return s->regs[reg];
    }
}

static bool rtc_is_readonly(uint8_t reg)
{
    return reg == RTC_REG_CHIPID ||
           (reg >= RTC_REG_STATUS && reg <= RTC_REG_BD_DATA);
}

static void rtc_write_register(RTC6226State *s, uint8_t reg, uint16_t val)
{
    s->register_writes++;

    if (reg == RTC_REG_DEVICEID) {
        if (val == RTC_WAKE_RESET_MAGIC) {
            rtc_load_por(s);
            s->soft_resets++;
        } else if (val == RTC_WAKE_BOOT_MAGIC) {
            s->core_enabled = true;
            s->wakeups++;
        }
        return;
    }
    if (rtc_is_readonly(reg)) {
        return;
    }

    if (reg == RTC_REG_POWERCFG) {
        if (val & RTC_PWR_DISABLE) {
            val &= (uint16_t)~RTC_PWR_ENABLE;
            s->std_latched = false;
            s->tuned = false;
            s->fmint_pending = false;
            rtc_update_fmint(s);
        } else if (val & RTC_PWR_ENABLE) {
            val &= (uint16_t)~RTC_PWR_DISABLE;
        }
        s->regs[reg] = val;
        return;
    }

    if (reg == RTC_REG_CHANNEL) {
        s->regs[reg] = val;
        if (val & RTC_CH_TUNE) {
            if (rtc_powered(s)) {
                s->tuned_channel = val & RTC_CH_MASK;
                s->tuned = true;
                s->std_latched = true;
                s->tune_count++;
                if (!s->fmint_pending) {
                    s->fmint_count++;
                }
                s->fmint_pending = true;
            }
        } else {
            s->std_latched = false;
            s->fmint_pending = false;
        }
        rtc_update_fmint(s);
        return;
    }

    if (reg == RTC_REG_SEEKCFG1) {
        s->regs[reg] = val;
        if (val & RTC_SEEK_ENABLE) {
            if (rtc_powered(s)) {
                uint16_t ch = s->tuned_channel;
                if (val & RTC_SEEK_UP) {
                    ch = (uint16_t)((ch + 1u) & RTC_CH_MASK);
                } else {
                    ch = ch ? (uint16_t)(ch - 1u) : 0u;
                }
                s->tuned_channel = ch;
                s->regs[RTC_REG_CHANNEL] =
                    (uint16_t)((s->regs[RTC_REG_CHANNEL] & ~RTC_CH_MASK) | ch);
                s->tuned = true;
                s->std_latched = true;
                s->seek_count++;
                if (!s->fmint_pending) {
                    s->fmint_count++;
                }
                s->fmint_pending = true;
            }
        } else {
            s->std_latched = false;
            s->fmint_pending = false;
        }
        rtc_update_fmint(s);
        return;
    }

    s->regs[reg] = val;
}

static bool rtc_rx_ready(void *opaque)
{
    RTC6226State *s = opaque;

    return s->phase == RTC_RECV && s->pointer_valid;
}

static int rtc_event(I2CSlave *i2c, enum i2c_event event)
{
    RTC6226State *s = RTC6226_REFERENCE(i2c);

    switch (event) {
    case I2C_START_SEND:
        s->phase = RTC_SEND;
        s->received = 0;
        s->hi_pending = false;
        s->sent = 0;
        return 0;
    case I2C_START_RECV:
        if (!s->pointer_valid) {
            s->phase = RTC_IDLE;
            return -1;
        }
        s->phase = RTC_RECV;
        s->sent = 0;
        s->read_word = rtc_read_register(s, s->pointer);
        return 0;
    case I2C_FINISH:
    case I2C_NACK:
        s->phase = RTC_IDLE;
        s->received = 0;
        s->hi_pending = false;
        s->sent = 0;
        return 0;
    default:
        return -1;
    }
}

static int rtc_send(I2CSlave *i2c, uint8_t data)
{
    RTC6226State *s = RTC6226_REFERENCE(i2c);

    if (s->phase != RTC_SEND) {
        return -1;
    }
    s->i2c_tx_count++;
    if (s->received == 0) {
        s->pointer = data;
        s->pointer_valid = true;
        s->hi_pending = false;
        s->received = 1;
        s->sent++;
        return 0;
    }
    if (!s->hi_pending) {
        s->write_hi = data;
        s->hi_pending = true;
        s->received = 2;
        s->sent++;
        return 0;
    }
    rtc_write_register(s, s->pointer,
                       (uint16_t)(((uint16_t)s->write_hi << 8) | data));
    s->pointer = (uint8_t)(s->pointer + 1u);
    s->hi_pending = false;
    s->received = 1;
    s->sent++;
    return 0;
}

static uint8_t rtc_recv(I2CSlave *i2c)
{
    RTC6226State *s = RTC6226_REFERENCE(i2c);
    uint8_t byte;

    if (!rtc_rx_ready(s)) {
        qemu_log_mask(LOG_GUEST_ERROR, TYPE_RTC6226_REFERENCE
                      ": unexpected receive byte\n");
        return 0xff;
    }
    if ((s->sent & 1u) == 0) {
        s->read_word = rtc_read_register(s, s->pointer);
        byte = (uint8_t)(s->read_word >> 8);
    } else {
        byte = (uint8_t)(s->read_word & 0xffu);
        s->pointer = (uint8_t)(s->pointer + 1u);
    }
    s->sent++;
    s->i2c_rx_count++;
    return byte;
}

static void rtc_reset(DeviceState *dev)
{
    RTC6226State *s = RTC6226_REFERENCE(dev);

    rtc_load_por(s);
    s->pointer_valid = false;
    s->hi_pending = false;
    s->pointer = 0;
    s->write_hi = 0;
    s->phase = RTC_IDLE;
    s->received = 0;
    s->read_word = 0;
    s->sent = 0;
}

static int rtc_post_load(void *opaque, int version_id)
{
    RTC6226State *s = opaque;
    BusState *bus = qdev_get_parent_bus(DEVICE(s));
    GeniReferenceBusState geni;
    Error *local_err = NULL;

    (void)version_id;
    if (!geni_reference_bus_state(DEVICE(s), &geni) ||
        s->profile != RTC6226_PROFILE_ID ||
        I2C_SLAVE(s)->address != RTC6226_I2C_ADDRESS ||
        s->phase > RTC_RECV || s->received > 2 ||
        (s->phase == RTC_RECV && !s->pointer_valid)) {
        goto bad;
    }
    if (!bus || !bus->parent ||
        !object_dynamic_cast(OBJECT(bus->parent), TYPE_QCOM_SM8250_GENI_I2C) ||
        !object_property_get_bool(OBJECT(bus->parent), "rtc6226-reference",
                                  &local_err)) {
        error_free(local_err);
        error_report(TYPE_RTC6226_REFERENCE
                     ": parent GENI I2C bus missing rtc6226-reference");
        return -EINVAL;
    }
    if (!geni.bus_held) {
        if (s->phase != RTC_IDLE || I2C_BUS(bus)->saved_address != 0xff ||
            s->sent != 0 || s->received != 0 || s->hi_pending) {
            goto bad;
        }
    } else {
        if (I2C_BUS(bus)->saved_address != RTC6226_I2C_ADDRESS ||
            s->phase != (geni.read_phase ? RTC_RECV : RTC_SEND) ||
            s->sent != (geni.read_phase ? geni.rx_progress :
                                          geni.tx_progress)) {
            goto bad;
        }
    }
    if (s->phase == RTC_SEND) {
        if ((s->sent == 0 && (s->received != 0 || s->hi_pending)) ||
            ((s->sent & 1u) && (s->received != 1 || s->hi_pending)) ||
            (!(s->sent & 1u) && s->sent &&
             (s->received != 2 || !s->hi_pending))) {
            goto bad;
        }
    }
    if (s->phase == RTC_RECV && s->hi_pending) {
        goto bad;
    }
    rtc_update_fmint(s);
    return 0;
bad:
    error_report(TYPE_RTC6226_REFERENCE ": invalid migration state");
    return -EINVAL;
}

static const VMStateDescription rtc_vmstate = {
    .name = TYPE_RTC6226_REFERENCE,
    .version_id = 1,
    .minimum_version_id = 1,
    .post_load = rtc_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_I2C_SLAVE(parent_obj, RTC6226State),
        VMSTATE_UINT32(profile, RTC6226State),
        VMSTATE_BOOL(core_enabled, RTC6226State),
        VMSTATE_BOOL(std_latched, RTC6226State),
        VMSTATE_BOOL(tuned, RTC6226State),
        VMSTATE_UINT16(tuned_channel, RTC6226State),
        VMSTATE_UINT16_ARRAY(regs, RTC6226State, RTC_REG_COUNT),
        VMSTATE_BOOL(pointer_valid, RTC6226State),
        VMSTATE_BOOL(hi_pending, RTC6226State),
        VMSTATE_UINT8(pointer, RTC6226State),
        VMSTATE_UINT8(write_hi, RTC6226State),
        VMSTATE_UINT8(phase, RTC6226State),
        VMSTATE_UINT8(received, RTC6226State),
        VMSTATE_UINT16(read_word, RTC6226State),
        VMSTATE_UINT32(sent, RTC6226State),
        VMSTATE_UINT64(i2c_tx_count, RTC6226State),
        VMSTATE_UINT64(i2c_rx_count, RTC6226State),
        VMSTATE_UINT64(register_writes, RTC6226State),
        VMSTATE_UINT64(soft_resets, RTC6226State),
        VMSTATE_UINT64(wakeups, RTC6226State),
        VMSTATE_UINT64(tune_count, RTC6226State),
        VMSTATE_UINT64(seek_count, RTC6226State),
        VMSTATE_BOOL(fmint_pending, RTC6226State),
        VMSTATE_UINT64(fmint_count, RTC6226State),
        VMSTATE_END_OF_LIST()
    },
};

enum {
    GET_DEVICE_ID,
    GET_CHIP_ID,
    GET_TUNED_CHANNEL,
    GET_STATUS_REG,
    GET_RSSI_REG,
    GET_I2C_TX_COUNT,
    GET_I2C_RX_COUNT,
    GET_REGISTER_WRITES,
    GET_SOFT_RESETS,
    GET_WAKEUPS,
    GET_TUNE_COUNT,
    GET_SEEK_COUNT,
    GET_FMINT_COUNT,
    GET_TRANSFER_PROGRESS,
    GET_SYNTHETIC_ONLY,
    GET_FALSE,
    GET_CORE_ENABLED,
    GET_POWERED,
    GET_TUNED,
    GET_FMINT_ASSERTED,
    GET_TRUE,
};

static void rtc_get_uint(Object *obj, Visitor *v, const char *name,
                         void *opaque, Error **errp)
{
    RTC6226State *s = RTC6226_REFERENCE(obj);
    uint64_t val = 0;

    switch ((uintptr_t)opaque) {
    case GET_DEVICE_ID:
        val = RTC6226_DEVICE_ID_VALUE;
        break;
    case GET_CHIP_ID:
        val = RTC6226_CHIP_ID_VALUE;
        break;
    case GET_TUNED_CHANNEL:
        val = s->tuned_channel;
        break;
    case GET_STATUS_REG:
        val = rtc_read_register(s, RTC_REG_STATUS);
        break;
    case GET_RSSI_REG:
        val = rtc_read_register(s, RTC_REG_RSSI);
        break;
    case GET_I2C_TX_COUNT:
        val = s->i2c_tx_count;
        break;
    case GET_I2C_RX_COUNT:
        val = s->i2c_rx_count;
        break;
    case GET_REGISTER_WRITES:
        val = s->register_writes;
        break;
    case GET_SOFT_RESETS:
        val = s->soft_resets;
        break;
    case GET_WAKEUPS:
        val = s->wakeups;
        break;
    case GET_TUNE_COUNT:
        val = s->tune_count;
        break;
    case GET_SEEK_COUNT:
        val = s->seek_count;
        break;
    case GET_FMINT_COUNT:
        val = s->fmint_count;
        break;
    case GET_TRANSFER_PROGRESS:
        val = s->sent;
        break;
    default:
        g_assert_not_reached();
    }
    visit_type_uint64(v, name, &val, errp);
}

static void rtc_get_bool(Object *obj, Visitor *v, const char *name,
                         void *opaque, Error **errp)
{
    RTC6226State *s = RTC6226_REFERENCE(obj);
    bool val = false;

    switch ((uintptr_t)opaque) {
    case GET_SYNTHETIC_ONLY:
    case GET_TRUE:
        val = true;
        break;
    case GET_FALSE:
        val = false;
        break;
    case GET_CORE_ENABLED:
        val = s->core_enabled;
        break;
    case GET_POWERED:
        val = rtc_powered(s);
        break;
    case GET_TUNED:
        val = s->tuned;
        break;
    case GET_FMINT_ASSERTED:
        val = s->fmint_pending;
        break;
    default:
        g_assert_not_reached();
    }
    visit_type_bool(v, name, &val, errp);
}

static void rtc_init(Object *obj)
{
    RTC6226State *s = RTC6226_REFERENCE(obj);
    static const struct {
        const char *name;
        unsigned id;
    } ints[] = {
        { "device-id", GET_DEVICE_ID },
        { "chip-id", GET_CHIP_ID },
        { "tuned-channel", GET_TUNED_CHANNEL },
        { "status-reg", GET_STATUS_REG },
        { "rssi-reg", GET_RSSI_REG },
        { "i2c-tx-count", GET_I2C_TX_COUNT },
        { "i2c-rx-count", GET_I2C_RX_COUNT },
        { "register-writes", GET_REGISTER_WRITES },
        { "soft-resets", GET_SOFT_RESETS },
        { "wakeups", GET_WAKEUPS },
        { "tune-count", GET_TUNE_COUNT },
        { "seek-count", GET_SEEK_COUNT },
        { "fmint-count", GET_FMINT_COUNT },
        { "transfer-progress", GET_TRANSFER_PROGRESS },
    }, bools[] = {
        { "synthetic-reference-only", GET_SYNTHETIC_ONLY },
        { "rf-demodulation-modeled", GET_FALSE },
        { "rds-broadcast-modeled", GET_FALSE },
        { "i2s-audio-modeled", GET_FALSE },
        { "core-enabled", GET_CORE_ENABLED },
        { "powered", GET_POWERED },
        { "tuned", GET_TUNED },
        { "fmint-asserted", GET_FMINT_ASSERTED },
        { "i2c-ready", GET_TRUE },
    };
    unsigned i;

    qdev_init_gpio_out_named(DEVICE(obj), &s->fmint, "fmint", 1);
    for (i = 0; i < ARRAY_SIZE(ints); i++) {
        object_property_add(obj, ints[i].name, "uint64", rtc_get_uint,
                            NULL, NULL, (void *)(uintptr_t)ints[i].id);
    }
    for (i = 0; i < ARRAY_SIZE(bools); i++) {
        object_property_add(obj, bools[i].name, "bool", rtc_get_bool,
                            NULL, NULL, (void *)(uintptr_t)bools[i].id);
    }
}

static void rtc_realize(DeviceState *dev, Error **errp)
{
    RTC6226State *s = RTC6226_REFERENCE(dev);
    BusState *bus = qdev_get_parent_bus(dev);
    uint8_t addr = I2C_SLAVE(s)->address;

    if (!bus || !object_dynamic_cast(OBJECT(bus->parent),
                                     TYPE_QCOM_SM8250_GENI_I2C) ||
        !object_property_get_bool(OBJECT(bus->parent), "rtc6226-reference",
                                  &error_abort)) {
        error_setg(errp, TYPE_RTC6226_REFERENCE
                   ": requires the explicit GENI SE15 RTC6226 reference bus");
        return;
    }
    if (addr != RTC6226_I2C_ADDRESS) {
        error_setg(errp, TYPE_RTC6226_REFERENCE ": address must be 0x64");
        return;
    }
    s->profile = RTC6226_PROFILE_ID;
    rtc_reset(dev);
    qcom_geni_i2c_bind_rtc6226_rx_ready(QCOM_SM8250_GENI_I2C(bus->parent),
                                        rtc_rx_ready, s);
}

static void rtc_class_init(ObjectClass *klass, const void *data)
{
    I2CSlaveClass *sc = I2C_SLAVE_CLASS(klass);
    DeviceClass *dc = DEVICE_CLASS(klass);

    (void)data;
    dc->user_creatable = false;
    dc->desc = "Richwave RTC6226 synthetic-reference FM radio tuner endpoint";
    dc->realize = rtc_realize;
    dc->vmsd = &rtc_vmstate;
    device_class_set_legacy_reset(dc, rtc_reset);
    sc->event = rtc_event;
    sc->send = rtc_send;
    sc->recv = rtc_recv;
}

static const TypeInfo rtc_type = {
    .name = TYPE_RTC6226_REFERENCE,
    .parent = TYPE_I2C_SLAVE,
    .instance_size = sizeof(RTC6226State),
    .instance_init = rtc_init,
    .class_init = rtc_class_init,
};

static void rtc_register_types(void)
{
    type_register_static(&rtc_type);
}

type_init(rtc_register_types)
