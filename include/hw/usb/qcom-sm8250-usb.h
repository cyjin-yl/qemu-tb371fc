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

#endif
