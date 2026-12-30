/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef HW_USB_QCOM_SM8250_USB_H
#define HW_USB_QCOM_SM8250_USB_H

#include "hw/core/sysbus.h"

#define TYPE_QCOM_SM8250_USB "qcom-sm8250-usb"
OBJECT_DECLARE_SIMPLE_TYPE(QcomSM8250USBState, QCOM_SM8250_USB)

enum {
    QCOM_USB_CORE, QCOM_USB_HS_PHY, QCOM_USB_SS_PHY, QCOM_USB_EUD,
    QCOM_USB_REGIONS
};

/*
 * The other end of the cable, for a model of a USB host
 * (qcom-sm8250-usb-computer.c). Endpoint numbers are physical: OUT is even,
 * IN is odd. A packet takes at most one maximum packet size.
 */
enum { QCOM_USB_NAK = -1, QCOM_USB_STALL = -2 };
typedef void QcomSM8250USBNotify(void *opaque);

/*
 * Plug the computer in, before the machine's reset. notify runs after the
 * link changed, a transfer started or an endpoint stalled. The high-speed
 * PHY and the port's power are then as the boot loader leaves them, until the
 * guest takes them over.
 */
void qcom_sm8250_usb_plug(QcomSM8250USBState *s, QcomSM8250USBNotify *notify,
                          void *opaque);
bool qcom_sm8250_usb_connected(QcomSM8250USBState *s);
void qcom_sm8250_usb_bus_reset(QcomSM8250USBState *s);
unsigned qcom_sm8250_usb_max_packet(QcomSM8250USBState *s, unsigned ep);
bool qcom_sm8250_usb_stalled(QcomSM8250USBState *s, unsigned ep);
/* The number of bytes, QCOM_USB_NAK or QCOM_USB_STALL. */
int qcom_sm8250_usb_send(QcomSM8250USBState *s, unsigned ep, const void *data,
                         unsigned size);
int qcom_sm8250_usb_receive(QcomSM8250USBState *s, unsigned ep, void *data);
/* A SETUP packet; it ends a stall of endpoint 0. */
int qcom_sm8250_usb_setup(QcomSM8250USBState *s, const uint8_t setup[8]);
/* The host asked for the status stage and found no transfer. */
void qcom_sm8250_usb_status_stage(QcomSM8250USBState *s, unsigned ep);

#endif
