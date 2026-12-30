/*
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * A computer at the other end of the tablet's USB cable.
 *
 * The SM8250 controller model has the device role but no host. This is one:
 * it resets the bus, reads the descriptors, chooses the configuration and
 * then uses two functions if the guest offers them, as Linux's cdc_acm and
 * cdc_ether do: a CDC-ACM serial port (chardev) and a CDC-ECM network card
 * (netdev). It only sends tokens; each byte comes from or goes to a transfer
 * that the guest's driver started. High speed only, no error injection.
 */
#include "qemu/osdep.h"
#include "chardev/char-fe.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/qdev-properties-system.h"
#include "hw/core/irq.h"
#include "hw/usb/qcom-sm8250-usb.h"
#include "migration/vmstate.h"
#include "net/net.h"
#include "qapi/error.h"
#include "qemu/bswap.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "qemu/timer.h"

#define TYPE_USB_COMPUTER "qcom-sm8250-usb-computer"
OBJECT_DECLARE_SIMPLE_TYPE(USBComputer, USB_COMPUTER)

#define CONFIG_BYTES 1024
#define FRAME_BYTES 2048

typedef enum Step {
    STEP_DEVICE, STEP_ADDRESS, STEP_CONFIG_HEAD, STEP_CONFIG,
    STEP_CHOOSE, STEP_LINE, STEP_DTR, STEP_ETHERNET, STEP_FILTER, STEP_DONE,
} Step;

typedef enum Stage { STAGE_SETUP, STAGE_DATA, STAGE_STATUS } Stage;

struct USBComputer {
    DeviceState parent_obj;
    CharFrontend chr;
    NICConf conf;
    NICState *nic;
    QcomSM8250USBState *usb;
    QEMUBH *bh;
    QEMUTimer *timer;

    bool present, told;
    Step step;
    Stage stage;
    uint8_t setup[8];
    uint8_t control[CONFIG_BYTES];
    unsigned done;

    /* From the configuration; endpoints are physical, 0 is none. */
    unsigned acm_control, acm_in, acm_out;
    unsigned ecm_data, ecm_setting, ecm_in, ecm_out;
    unsigned ecm_control;
    bool serial, ethernet;

    uint8_t typed[512];
    unsigned typed_size;
    uint8_t to_guest[FRAME_BYTES], from_guest[FRAME_BYTES];
    unsigned to_size, to_sent, from_size;
    bool to_pending;
};

static void computer_fail(USBComputer *c, const char *why)
{
    qemu_log_mask(LOG_GUEST_ERROR, TYPE_USB_COMPUTER
                  ": enumeration step %d: %s\n", c->step, why);
    c->present = false;
}

/* Interfaces and endpoints of a CDC-ACM and of a CDC-ECM function. */
static void computer_read_config(USBComputer *c)
{
    const uint8_t *d = c->control;
    unsigned total = c->done, number = 0, setting = 0, class = 0;
    bool acm = false, ecm = false;

    c->acm_in = c->acm_out = c->ecm_in = c->ecm_out = 0;
    for (unsigned at = 0; at + 2 <= total && d[at] >= 2 &&
                          at + d[at] <= total; at += d[at]) {
        const uint8_t *p = d + at;
        if (p[1] == 4 && p[0] >= 9) {
            number = p[2];
            setting = p[3];
            class = p[5];
            if (class == 2) {
                acm = p[6] == 2;
                ecm = p[6] == 6;
                if (acm) {
                    c->acm_control = number;
                } else if (ecm) {
                    c->ecm_control = number;
                }
            }
        } else if (p[1] == 5 && p[0] >= 7 && class == 10 && (p[3] & 3) == 2) {
            unsigned ep = (p[2] & 15) * 2 + (p[2] >> 7);
            if (acm) {
                *(ep & 1 ? &c->acm_in : &c->acm_out) = ep;
            } else if (ecm) {
                *(ep & 1 ? &c->ecm_in : &c->ecm_out) = ep;
                c->ecm_data = number;
                c->ecm_setting = setting;
            }
        }
    }
}

/* The request of this step, or false to leave the step out. */
static bool computer_request(USBComputer *c)
{
    static const uint8_t line[7] = { 0x00, 0xc2, 0x01, 0x00, 0, 0, 8 };
    uint8_t type = 0, request = 0;
    uint16_t value = 0, index = 0, size = 0;

    switch (c->step) {
    case STEP_DEVICE:
        type = 0x80; request = 6; value = 0x100; size = 18;
        break;
    case STEP_ADDRESS:
        request = 5; value = 5;
        break;
    case STEP_CONFIG_HEAD:
        type = 0x80; request = 6; value = 0x200; size = 9;
        break;
    case STEP_CONFIG:
        type = 0x80; request = 6; value = 0x200;
        size = lduw_le_p(c->control + 2);
        break;
    case STEP_CHOOSE:
        request = 9; value = c->control[5];
        break;
    case STEP_LINE:
        if (!c->acm_in || !c->acm_out) {
            return false;
        }
        type = 0x21; request = 0x20; index = c->acm_control; size = 7;
        memcpy(c->control, line, sizeof(line));
        break;
    case STEP_DTR:
        if (!c->acm_in || !c->acm_out) {
            return false;
        }
        type = 0x21; request = 0x22; value = 3; index = c->acm_control;
        break;
    case STEP_ETHERNET:
        if (!c->ecm_in || !c->ecm_out) {
            return false;
        }
        type = 1; request = 11; value = c->ecm_setting; index = c->ecm_data;
        break;
    case STEP_FILTER:
        if (!c->ecm_in || !c->ecm_out) {
            return false;
        }
        type = 0x21; request = 0x43; value = 0xe; index = c->ecm_control;
        break;
    default:
        return false;
    }
    c->setup[0] = type;
    c->setup[1] = request;
    stw_le_p(c->setup + 2, value);
    stw_le_p(c->setup + 4, index);
    stw_le_p(c->setup + 6, size);
    c->stage = STAGE_SETUP;
    c->done = 0;
    c->told = false;
    return true;
}

static void computer_next(USBComputer *c)
{
    while (++c->step < STEP_DONE && !computer_request(c)) {
    }
}

static void computer_answer(USBComputer *c, bool stalled)
{
    if (stalled && c->step < STEP_LINE) {
        computer_fail(c, "stalled");
        return;
    }
    switch (c->step) {
    case STEP_DEVICE:
        if (c->done < 18 || c->control[1] != 1) {
            computer_fail(c, "bad device descriptor");
            return;
        }
        break;
    case STEP_CONFIG_HEAD:
        if (c->done < 9 || c->control[1] != 2 ||
            lduw_le_p(c->control + 2) < 9 ||
            lduw_le_p(c->control + 2) > CONFIG_BYTES) {
            computer_fail(c, "bad configuration descriptor");
            return;
        }
        break;
    case STEP_CONFIG:
        if (c->done != lduw_le_p(c->control + 2)) {
            computer_fail(c, "short configuration descriptor");
            return;
        }
        computer_read_config(c);
        break;
    case STEP_DTR:
        c->serial = !stalled;
        break;
    case STEP_ETHERNET:
        c->ethernet = !stalled;
        break;
    default:
        break;
    }
    computer_next(c);
}

/* One step of the control transfer; false: nothing moves until the guest does. */
static bool computer_control(USBComputer *c)
{
    unsigned size = lduw_le_p(c->setup + 6);
    bool in = c->setup[0] & 0x80;
    int n;

    switch (c->stage) {
    case STAGE_SETUP:
        if (qcom_sm8250_usb_setup(c->usb, c->setup) != 8) {
            return false;
        }
        c->stage = size ? STAGE_DATA : STAGE_STATUS;
        return true;
    case STAGE_DATA: {
        unsigned max = qcom_sm8250_usb_max_packet(c->usb, in);
        if (in) {
            uint8_t packet[1024];
            n = qcom_sm8250_usb_receive(c->usb, 1, packet);
            if (n > 0) {
                unsigned part = MIN(n, size - c->done);
                memcpy(c->control + c->done, packet, part);
                n = part;
            }
        } else {
            n = qcom_sm8250_usb_send(c->usb, 0, c->control + c->done,
                                     MIN(max, size - c->done));
        }
        if (n == QCOM_USB_STALL ||
            (n < 0 && qcom_sm8250_usb_stalled(c->usb, 0))) {
            computer_answer(c, true);
            return c->present;
        }
        if (n < 0) {
            return false;
        }
        c->done += n;
        if (c->done == size || (in && n < max)) {
            c->stage = STAGE_STATUS;
        }
        return true;
    }
    default: {
        /* The status stage goes against the data stage's direction. */
        unsigned ep = in && size ? 0 : 1;
        uint8_t none[1024];
        if (qcom_sm8250_usb_stalled(c->usb, 0) ||
            qcom_sm8250_usb_stalled(c->usb, 1)) {
            computer_answer(c, true);
            return c->present;
        }
        if (!c->told) {
            c->told = true;
            qcom_sm8250_usb_status_stage(c->usb, ep);
        }
        n = ep ? qcom_sm8250_usb_receive(c->usb, 1, none) :
                 qcom_sm8250_usb_send(c->usb, 0, none, 0);
        if (n < 0) {
            return false;
        }
        computer_answer(c, false);
        return c->present;
    }
    }
}

static bool computer_serial(USBComputer *c)
{
    uint8_t packet[1024];
    bool moved = false;
    int n = qcom_sm8250_usb_receive(c->usb, c->acm_in, packet);

    if (n >= 0) {
        qemu_chr_fe_write_all(&c->chr, packet, n);
        moved = true;
    }
    if (c->typed_size && qcom_sm8250_usb_send(c->usb, c->acm_out, c->typed,
                                              c->typed_size) >= 0) {
        c->typed_size = 0;
        qemu_chr_fe_accept_input(&c->chr);
        moved = true;
    }
    return moved;
}

static bool computer_ethernet(USBComputer *c)
{
    uint8_t packet[1024];
    bool moved = false;
    unsigned max = qcom_sm8250_usb_max_packet(c->usb, c->ecm_in);
    int n = qcom_sm8250_usb_receive(c->usb, c->ecm_in, packet);

    if (n >= 0) {
        if (c->from_size + n <= FRAME_BYTES) {
            memcpy(c->from_guest + c->from_size, packet, n);
        }
        c->from_size += n;
        if (n < max) {      /* a short packet ends the frame */
            if (c->from_size >= 14 && c->from_size <= 1514 + 1) {
                qemu_send_packet(qemu_get_queue(c->nic), c->from_guest,
                                 c->from_size);
            }
            c->from_size = 0;
        }
        moved = true;
    }
    if (c->to_pending) {
        max = qcom_sm8250_usb_max_packet(c->usb, c->ecm_out);
        n = qcom_sm8250_usb_send(c->usb, c->ecm_out, c->to_guest + c->to_sent,
                                 MIN(max, c->to_size - c->to_sent));
        if (n >= 0) {
            c->to_sent += n;
            if (n < max) {
                c->to_pending = false;
                qemu_flush_queued_packets(qemu_get_queue(c->nic));
            }
            moved = true;
        }
    }
    return moved;
}

static void computer_run(void *opaque)
{
    USBComputer *c = opaque;

    for (unsigned budget = 64; c->present; budget--) {
        bool moved = c->step < STEP_DONE && computer_control(c);
        if (c->present && c->serial) {
            moved |= computer_serial(c);
        }
        if (c->present && c->ethernet && c->nic) {
            moved |= computer_ethernet(c);
        }
        if (!moved) {
            return;
        }
        if (!budget) {
            qemu_bh_schedule(c->bh);    /* others need the lock too */
            return;
        }
    }
}

/* The controller tells that something changed; it is in the middle of it. */
static void computer_notify(void *opaque)
{
    USBComputer *c = opaque;

    if (!qcom_sm8250_usb_connected(c->usb)) {
        c->present = c->serial = c->ethernet = false;
        timer_del(c->timer);
    } else if (!c->present && !timer_pending(c->timer)) {
        /* A hub's debounce time before the first reset. */
        timer_mod(c->timer, qemu_clock_get_ms(QEMU_CLOCK_VIRTUAL) + 100);
    } else {
        qemu_bh_schedule(c->bh);
    }
}

static void computer_attach(void *opaque)
{
    USBComputer *c = opaque;

    if (!qcom_sm8250_usb_connected(c->usb)) {
        return;
    }
    c->serial = c->ethernet = false;
    c->from_size = 0;
    c->to_pending = false;
    qcom_sm8250_usb_bus_reset(c->usb);
    c->present = true;
    c->step = STEP_DEVICE;
    computer_request(c);
    qemu_bh_schedule(c->bh);
}

static int computer_can_type(void *opaque)
{
    USBComputer *c = opaque;
    return c->serial && !c->typed_size ? sizeof(c->typed) - 1 : 0;
}

static void computer_type(void *opaque, const uint8_t *data, int size)
{
    USBComputer *c = opaque;
    memcpy(c->typed, data, size);
    c->typed_size = size;
    qemu_bh_schedule(c->bh);
}

static ssize_t computer_frame(NetClientState *nc, const uint8_t *data,
                              size_t size)
{
    USBComputer *c = qemu_get_nic_opaque(nc);

    if (!c->ethernet || size > 1514) {
        return size;
    }
    if (c->to_pending) {
        return 0;
    }
    memcpy(c->to_guest, data, size);
    c->to_size = size;
    c->to_sent = 0;
    c->to_pending = true;
    qemu_bh_schedule(c->bh);
    return size;
}

static NetClientInfo computer_net = {
    .type = NET_CLIENT_DRIVER_NIC,
    .size = sizeof(NICState),
    .receive = computer_frame,
};

/* VBUS, cable and power role at the charger, where the board has these pins. */
static void computer_power(void)
{
    Object *pmic = object_resolve_path("/machine/spmi/usb", NULL);

    if (pmic && object_property_get_bool(pmic, "test-pins", NULL)) {
        for (unsigned i = 0; i < 3; i++) {
            qemu_set_irq(qdev_get_gpio_in_named(DEVICE(pmic), "pins", i), 1);
        }
    }
}

static void computer_realize(DeviceState *dev, Error **errp)
{
    USBComputer *c = USB_COMPUTER(dev);
    Object *port = object_resolve_path("/machine/usb0", NULL);

    if (!port || !object_dynamic_cast(port, TYPE_QCOM_SM8250_USB)) {
        error_setg(errp, "the machine has no SM8250 USB port "
                         "(tb371fc: usb-reference=on)");
        return;
    }
    c->usb = QCOM_SM8250_USB(port);
    c->bh = qemu_bh_new_guarded(computer_run, c, &dev->mem_reentrancy_guard);
    c->timer = timer_new_ms(QEMU_CLOCK_VIRTUAL, computer_attach, c);
    qemu_chr_fe_set_handlers(&c->chr, computer_can_type, computer_type, NULL,
                             NULL, c, NULL, true);
    if (c->conf.peers.ncs[0]) {
        qemu_macaddr_default_if_unset(&c->conf.macaddr);
        c->nic = qemu_new_nic(&computer_net, &c->conf, TYPE_USB_COMPUTER,
                              dev->id, &dev->mem_reentrancy_guard, c);
    }
    qcom_sm8250_usb_plug(c->usb, computer_notify, c);
    computer_power();
}

static const Property computer_properties[] = {
    DEFINE_PROP_CHR("chardev", USBComputer, chr),
    DEFINE_NIC_PROPERTIES(USBComputer, conf),
};

static const VMStateDescription vmstate_computer = {
    .name = TYPE_USB_COMPUTER,
    .unmigratable = 1,
};

static void computer_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);

    dc->desc = "Computer at the other end of the tablet's USB cable";
    dc->realize = computer_realize;
    dc->vmsd = &vmstate_computer;
    dc->hotpluggable = false;
    dc->user_creatable = true;
    device_class_set_props(dc, computer_properties);
    set_bit(DEVICE_CATEGORY_USB, dc->categories);
}

static const TypeInfo computer_info = {
    .name = TYPE_USB_COMPUTER,
    .parent = TYPE_DEVICE,
    .instance_size = sizeof(USBComputer),
    .class_init = computer_class_init,
};

static void computer_register_types(void)
{
    type_register_static(&computer_info);
}
type_init(computer_register_types)
