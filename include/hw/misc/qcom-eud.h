/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef HW_MISC_QCOM_EUD_H
#define HW_MISC_QCOM_EUD_H

#include "hw/core/sysbus.h"

#define TYPE_QCOM_EUD "qcom-eud"
OBJECT_DECLARE_SIMPLE_TYPE(QcomEudState, QCOM_EUD)

#define QCOM_EUD_BASE          UINT64_C(0x088e0000)
#define QCOM_EUD_SIZE          0x2000
#define QCOM_EUD_MODE_BASE     UINT64_C(0x088e2000)
#define QCOM_EUD_MODE_SIZE     0x1000
#define QCOM_EUD_MODE_VIEW_SIZE 4

/* Optional external control source; an unconnected board has no host events. */
enum {
    QCOM_EUD_HOST_VBUS_ATTACH,
    QCOM_EUD_HOST_CHARGER_ENABLE,
    QCOM_EUD_HOST_SIGNAL_COUNT,
};

enum {
    QCOM_EUD_EVENT_VBUS,
    QCOM_EUD_EVENT_CHARGER,
    QCOM_EUD_EVENT_SAFE_MODE,
    QCOM_EUD_HOST_EVENT_COUNT,
};

#endif
