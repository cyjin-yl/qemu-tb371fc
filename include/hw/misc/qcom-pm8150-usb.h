/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef HW_MISC_QCOM_PM8150_USB_H
#define HW_MISC_QCOM_PM8150_USB_H

#include "hw/core/qdev.h"

#define TYPE_QCOM_PM8150_USB "qcom-pm8150-usb"
OBJECT_DECLARE_SIMPLE_TYPE(QcomPM8150USBState, QCOM_PM8150_USB)

#define QCOM_PM8150_USB_PERIPHERALS 15
#define QCOM_PM8150_USB_IRQS (QCOM_PM8150_USB_PERIPHERALS * 8)

typedef struct QcomPM8150USBPeripheral {
    uint16_t ppid;
    uint8_t irq_mask;
} QcomPM8150USBPeripheral;

extern const QcomPM8150USBPeripheral
    qcom_pm8150_usb_peripherals[QCOM_PM8150_USB_PERIPHERALS];

bool qcom_pm8150_usb_read(QcomPM8150USBState *s, unsigned index,
                         unsigned offset, uint8_t *value);
bool qcom_pm8150_usb_writable(unsigned index, unsigned offset);
void qcom_pm8150_usb_write(QcomPM8150USBState *s, unsigned index,
                          unsigned offset, const uint8_t *data, unsigned len);

#endif
