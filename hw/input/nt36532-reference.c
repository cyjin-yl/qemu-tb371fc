/*
 * NT36532 SPI touch-report reference endpoint.
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * Wire format follows Lenovo's nt36532 driver at 9d8abebf. This explicit
 * reference device supplies host-generated touch reports. It does not execute
 * controller firmware, implement its CRC engine, or report firmware booted.
 */
#include "qemu/osdep.h"
#include "hw/ssi/ssi.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-properties.h"
#include "migration/vmstate.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "ui/input.h"

#define TYPE_NT36532_REFERENCE "nt36532-reference"
OBJECT_DECLARE_SIMPLE_TYPE(NT36532State, NT36532_REFERENCE)

#define EVENT_BASE 0x125800
#define EVENT_BYTES 108
#define TRIM_BASE 0x1fb104
#define SINGLE_CHIP 0x1fb12c
#define SW_RESET 0x1fb43e
#define ENGINE_RESET 0x7fff80
#define BOOT_READY 0x1fb50d
#define ADDR_LIMIT 0x800000
#define SRAM_BYTES 0x120000

struct NT36532State {
    SSIPeripheral parent_obj;
    QemuInputHandlerState *input;
    qemu_irq irq;
    uint32_t width, height, profile;
    uint32_t page, address, transferred, page_tmp;
    uint32_t x, y;
    uint64_t sequence, read_sequence;
    uint8_t command, phase, last_reset;
    uint8_t report[EVENT_BYTES], snapshot[EVENT_BYTES];
    uint8_t sram[SRAM_BYTES];
    bool down, dirty, pending, event_read;
    bool reset_level, reset_oe, reset_held;
    bool sleeping, boot_requested;
};

static void nt36532_update_irq(NT36532State *s)
{
    /* The fixed driver uses IRQ_TYPE_EDGE_RISING, not its GPIO DT flags. */
    qemu_set_irq(s->irq, s->pending && !s->reset_held && !s->sleeping);
}

static void nt36532_clear_contact(NT36532State *s)
{
    s->pending = s->down = s->dirty = false;
    memset(s->report, 0, sizeof(s->report));
    memset(s->snapshot, 0, sizeof(s->snapshot));
}

static void nt36532_clear(NT36532State *s, bool power_on)
{
    s->page = s->address = s->transferred = s->page_tmp = 0;
    s->command = s->phase = 0;
    s->sequence = s->read_sequence = 0;
    s->event_read = s->sleeping = s->boot_requested = false;
    s->x = s->y = 0;
    nt36532_clear_contact(s);
    if (power_on) {
        memset(s->sram, 0, sizeof(s->sram));
        s->last_reset = 0;
    }
    nt36532_update_irq(s);
}

static void nt36532_gpio(void *opaque, int n, int level)
{
    NT36532State *s = opaque;
    bool held;

    if (n == 0) {
        s->reset_level = !!level;
    } else {
        s->reset_oe = !!level;
    }
    held = s->reset_oe && !s->reset_level;
    if (held && !s->reset_held) {
        nt36532_clear(s, true);
    }
    s->reset_held = held;
    nt36532_update_irq(s);
}

static uint8_t nt36532_read(NT36532State *s, uint32_t address)
{
    /* Read from a tablet on 2026-12-31. */
    static const uint8_t trim[] = { 0x20, 0x00, 0x00, 0x32, 0x65, 0x03 };

    if (address >= TRIM_BASE && address < TRIM_BASE + sizeof(trim)) {
        return trim[address - TRIM_BASE];
    }
    if (address == SINGLE_CHIP) {
        return 0;    /* The tablet has two chips in cascade. */
    }
    if (address >= EVENT_BASE && address < EVENT_BASE + EVENT_BYTES) {
        unsigned offset = address - EVENT_BASE;

        /* 0x60..0x65 are FW reset status when read as registers, but overlap
         * the long report stream. Only a read beginning at the event base
         * is a touch packet. Never turn pressure into RESET_STATE_NORMAL.
         */
        return s->event_read ? s->snapshot[offset] : 0;
    }
    if (address == SW_RESET) {
        return s->last_reset;
    }
    if (address == BOOT_READY) {
        return s->boot_requested;
    }
    if (address >= 0x1fb500 && address < 0x1fb53b) {
        /* No hardware CRC completion or successful firmware checksum. */
        return 0;
    }
    if (address < SRAM_BYTES) {
        return s->sram[address];
    }
    qemu_log_mask(LOG_UNIMP, TYPE_NT36532_REFERENCE
                  ": unimplemented XDATA read 0x%06x\n", address);
    return 0xff;
}

static void nt36532_write(NT36532State *s, uint32_t address, uint8_t value)
{
    if ((address >= TRIM_BASE && address < TRIM_BASE + 6) ||
        address == SINGLE_CHIP) {
        /* The vendor identification sequence writes zero before reading ID.
         * Those writes cannot alter the fixed reference ROM identity.
         */
        return;
    }
    if ((address == SW_RESET &&
         (value == 0x55 || value == 0xaa || value == 0x69)) ||
        (address == ENGINE_RESET && value == 0x5a)) {
        /* Preserve the live transaction cursor until chip select releases. */
        s->last_reset = value;
        s->sleeping = s->boot_requested = false;
        nt36532_clear_contact(s);
        nt36532_update_irq(s);
        return;
    }
    if (address == BOOT_READY && value <= 1) {
        s->boot_requested = value;
        return;
    }
    if (address == EVENT_BASE + 0x50 && (value == 0x11 || value == 0x13)) {
        s->sleeping = true;
        nt36532_clear_contact(s);
        nt36532_update_irq(s);
        return;
    }
    if (address < SRAM_BYTES) {
        s->sram[address] = value;
        return;
    }
    /* In particular, a firmware host command or CRC bank write does not
     * manufacture a successful command acknowledgement or firmware state.
     */
    qemu_log_mask(LOG_UNIMP, TYPE_NT36532_REFERENCE
                  ": unimplemented XDATA write 0x%06x = 0x%02x\n",
                  address, value);
}

static uint32_t nt36532_transfer(SSIPeripheral *dev, uint32_t value)
{
    NT36532State *s = NT36532_REFERENCE(dev);
    uint8_t byte = value;

    if (s->reset_held || value > UINT8_MAX) {
        return 0;
    }
    if (!s->phase) {
        s->command = byte;
        s->phase = 1;
        s->transferred = 0;
        s->address = s->page | (byte & 0x7f);
        s->event_read = !(byte & 0x80) && s->address == EVENT_BASE;
        if (s->event_read) {
            memcpy(s->snapshot, s->report, EVENT_BYTES);
            s->read_sequence = s->sequence;
        }
        return 0;
    }
    if (s->command == 0xff) {
        if (s->phase == 1) {
            s->page_tmp = (uint32_t)byte << 15;
        } else if (s->phase == 2) {
            s->page_tmp |= (uint32_t)byte << 7;
        }
        s->phase = MIN(s->phase + 1, 4);
        return 0;
    }
    if (!(s->command & 0x80) && s->phase == 1) {
        s->phase = 2; /* The driver discards exactly one read dummy byte. */
        return 0;
    }
    if (s->address >= ADDR_LIMIT) {
        return 0xff; /* No wrapping an overlong transfer into low SRAM. */
    }
    if (s->command & 0x80) {
        nt36532_write(s, s->address, byte);
        byte = 0;
    } else {
        byte = nt36532_read(s, s->address);
    }
    s->address++;
    s->transferred++;
    return byte;
}

static void nt36532_publish(NT36532State *s);

/* Keep one unread contact transition and the latest host state. Both the
 * packet and the host coordinates/button already migrate in VMState v1.
 */
static bool nt36532_deferred(const NT36532State *s)
{
    return s->pending && s->down != (s->report[0] != 0);
}

static int nt36532_cs(SSIPeripheral *dev, bool high)
{
    NT36532State *s = NT36532_REFERENCE(dev);

    if (high && !s->reset_held) {
        if (s->command == 0xff && s->phase == 3) {
            s->page = s->page_tmp;
        }
        if (s->event_read && s->transferred >= EVENT_BYTES) {
            if (s->read_sequence == s->sequence) {
                if (!s->dirty && nt36532_deferred(s)) {
                    nt36532_publish(s);
                } else {
                    s->pending = false;
                }
            }
            if (s->pending) {
                /* A deferred transition or a new frame needs a fresh edge. */
                qemu_set_irq(s->irq, 0);
            }
            nt36532_update_irq(s);
        }
    }
    s->phase = s->command = 0;
    s->transferred = 0;
    s->event_read = false;
    return 0;
}

static void nt36532_input_event(DeviceState *dev, QemuConsole *src,
                                QemuInputEvent *evt)
{
    NT36532State *s = NT36532_REFERENCE(dev);

    if (s->reset_held || s->sleeping) {
        return;
    }
    if (evt->type == INPUT_EVENT_KIND_ABS) {
        unsigned axis = evt->abs.axis;
        int value = CLAMP(evt->abs.value, INPUT_EVENT_ABS_MIN,
                          INPUT_EVENT_ABS_MAX);

        if (axis == INPUT_AXIS_X) {
            s->x = qemu_input_scale_axis(value, INPUT_EVENT_ABS_MIN,
                       INPUT_EVENT_ABS_MAX, 0, s->width * 10);
        } else if (axis == INPUT_AXIS_Y) {
            s->y = qemu_input_scale_axis(value, INPUT_EVENT_ABS_MIN,
                       INPUT_EVENT_ABS_MAX, 0, s->height * 10);
        } else {
            return;
        }
        s->dirty = true;
    } else if (evt->type == INPUT_EVENT_KIND_BTN &&
               evt->btn.button == INPUT_BUTTON_LEFT) {
        s->down = evt->btn.down;
        s->dirty = true;
    }
}

static void nt36532_publish(NT36532State *s)
{
    uint8_t checksum = 0;

    memset(s->report, 0, sizeof(s->report));
    if (s->down) {
        s->report[0] = (1 << 3) | 2; /* Contact 1, down/moving. */
        s->report[1] = s->x >> 8;
        s->report[2] = s->x;
        s->report[3] = s->y >> 8;
        s->report[4] = s->y;
        s->report[5] = 1;
        s->report[98] = 1;
    }
    for (unsigned i = 0; i < 64; i++) {
        checksum += s->report[i];
    }
    s->report[64] = -checksum;
    /* Driver point_data[66]: 0xff releases the pen, 0 is an unknown ID. */
    s->report[65] = 0xff;
    s->report[78] = 1; /* Two's complement checksum for the 14-byte pen field. */
    s->sequence++;
    s->pending = true;
}

static void nt36532_input_sync(DeviceState *dev)
{
    NT36532State *s = NT36532_REFERENCE(dev);

    if (!s->dirty || s->reset_held || s->sleeping) {
        return;
    }
    s->dirty = false;
    /* Hover must not occupy the slot before the first press. */
    if (nt36532_deferred(s) || (!s->down && !s->report[0])) {
        return;
    }
    nt36532_publish(s);
    nt36532_update_irq(s);
}

static const QemuInputHandler nt36532_input = {
    .name = "NT36532 reference touchscreen",
    .mask = INPUT_EVENT_MASK_ABS | INPUT_EVENT_MASK_BTN,
    .event = nt36532_input_event,
    .sync = nt36532_input_sync,
};

static void nt36532_reset(DeviceState *dev)
{
    NT36532State *s = NT36532_REFERENCE(dev);

    nt36532_clear(s, true);
    s->reset_held = s->reset_oe && !s->reset_level;
    nt36532_update_irq(s);
}

static int nt36532_post_load(void *opaque, int version_id)
{
    NT36532State *s = opaque;

    if (s->page >= ADDR_LIMIT || (s->page & 0x7f) ||
        s->page_tmp >= ADDR_LIMIT || (s->page_tmp & 0x7f) ||
        s->address > ADDR_LIMIT || s->transferred > ADDR_LIMIT ||
        s->phase > 4 || s->x > s->width * 10 || s->y > s->height * 10 ||
        s->reset_held != (s->reset_oe && !s->reset_level) ||
        (s->event_read && ((s->command & 0x80) ||
         s->address != EVENT_BASE + s->transferred))) {
        return -EINVAL;
    }
    if (s->sleeping) {
        /* Older senders could retain a pre-sleep contact. */
        nt36532_clear_contact(s);
    }
    nt36532_update_irq(s);
    return 0;
}

static const VMStateDescription vmstate_nt36532 = {
    .name = TYPE_NT36532_REFERENCE,
    .version_id = 1,
    .minimum_version_id = 1,
    .post_load = nt36532_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_SSI_PERIPHERAL(parent_obj, NT36532State),
        VMSTATE_UINT32_EQUAL(profile, NT36532State),
        VMSTATE_UINT32_EQUAL(width, NT36532State),
        VMSTATE_UINT32_EQUAL(height, NT36532State),
        VMSTATE_UINT32(page, NT36532State),
        VMSTATE_UINT32(address, NT36532State),
        VMSTATE_UINT32(transferred, NT36532State),
        VMSTATE_UINT32(page_tmp, NT36532State),
        VMSTATE_UINT32(x, NT36532State),
        VMSTATE_UINT32(y, NT36532State),
        VMSTATE_UINT64(sequence, NT36532State),
        VMSTATE_UINT64(read_sequence, NT36532State),
        VMSTATE_UINT8(command, NT36532State),
        VMSTATE_UINT8(phase, NT36532State),
        VMSTATE_UINT8(last_reset, NT36532State),
        VMSTATE_UINT8_ARRAY(report, NT36532State, EVENT_BYTES),
        VMSTATE_UINT8_ARRAY(snapshot, NT36532State, EVENT_BYTES),
        VMSTATE_UINT8_ARRAY(sram, NT36532State, SRAM_BYTES),
        VMSTATE_BOOL(down, NT36532State),
        VMSTATE_BOOL(dirty, NT36532State),
        VMSTATE_BOOL(pending, NT36532State),
        VMSTATE_BOOL(event_read, NT36532State),
        VMSTATE_BOOL(reset_level, NT36532State),
        VMSTATE_BOOL(reset_oe, NT36532State),
        VMSTATE_BOOL(reset_held, NT36532State),
        VMSTATE_BOOL(sleeping, NT36532State),
        VMSTATE_BOOL(boot_requested, NT36532State),
        VMSTATE_END_OF_LIST()
    },
};

static void nt36532_bool(Object *obj, Visitor *v, const char *name,
                        void *opaque, Error **errp)
{
    NT36532State *s = NT36532_REFERENCE(obj);
    bool value = !strcmp(name, "report-pending") ? s->pending :
                 !strcmp(name, "reset-held") ? s->reset_held : false;

    visit_type_bool(v, name, &value, errp);
}

static void nt36532_realize(SSIPeripheral *dev, Error **errp)
{
    NT36532State *s = NT36532_REFERENCE(dev);

    if (!s->width || !s->height || s->width > 6553 || s->height > 6553) {
        error_setg(errp, TYPE_NT36532_REFERENCE ": dimensions must be 1..6553");
        return;
    }
    s->input = qemu_input_handler_register(DEVICE(dev), &nt36532_input);
    nt36532_reset(DEVICE(dev));
    qemu_input_handler_activate(s->input);
}

static void nt36532_unrealize(DeviceState *dev)
{
    NT36532State *s = NT36532_REFERENCE(dev);

    if (s->input) {
        qemu_input_handler_unregister(s->input);
        s->input = NULL;
    }
}

static void nt36532_init(Object *obj)
{
    NT36532State *s = NT36532_REFERENCE(obj);

    s->profile = 1;
    s->parent_obj.cs = true;
    qdev_init_gpio_out_named(DEVICE(obj), &s->irq, "irq", 1);
    /* Separate data/OE inputs preserve a floating reset pad. */
    qdev_init_gpio_in_named(DEVICE(obj), nt36532_gpio, "reset-pin", 2);
    object_property_add(obj, "report-pending", "bool", nt36532_bool,
                        NULL, NULL, NULL);
    object_property_add(obj, "reset-held", "bool", nt36532_bool,
                        NULL, NULL, NULL);
    object_property_add(obj, "firmware-executed", "bool", nt36532_bool,
                        NULL, NULL, NULL);
}

static const Property nt36532_properties[] = {
    DEFINE_PROP_UINT32("width", NT36532State, width, 1840),
    DEFINE_PROP_UINT32("height", NT36532State, height, 2944),
};

static void nt36532_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);
    SSIPeripheralClass *sc = SSI_PERIPHERAL_CLASS(klass);

    sc->realize = nt36532_realize;
    sc->transfer = nt36532_transfer;
    sc->set_cs = nt36532_cs;
    sc->cs_polarity = SSI_CS_LOW;
    dc->unrealize = nt36532_unrealize;
    dc->vmsd = &vmstate_nt36532;
    dc->desc = "NT36532 SPI touch-report reference (no firmware execution)";
    dc->user_creatable = false;
    device_class_set_props(dc, nt36532_properties);
    device_class_set_legacy_reset(dc, nt36532_reset);
}

static const TypeInfo nt36532_info = {
    .name = TYPE_NT36532_REFERENCE,
    .parent = TYPE_SSI_PERIPHERAL,
    .instance_size = sizeof(NT36532State),
    .instance_init = nt36532_init,
    .class_init = nt36532_class_init,
};

static void nt36532_register_types(void)
{
    type_register_static(&nt36532_info);
}
type_init(nt36532_register_types)
