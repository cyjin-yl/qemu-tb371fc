/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef HW_QCOM_SM8250_SPSS_GLINK_H
#define HW_QCOM_SM8250_SPSS_GLINK_H

#include "hw/core/sysbus.h"
#include "qom/object.h"

#define TYPE_QCOM_SM8250_SPSS_GLINK "qcom-sm8250-spss-glink"
OBJECT_DECLARE_SIMPLE_TYPE(QcomSm8250SpssGlinkState, QCOM_SM8250_SPSS_GLINK)

#define QCOM_SPSS_GLINK_ADDR_BASE UINT64_C(0x01885008)
#define QCOM_SPSS_GLINK_SIZE_BASE UINT64_C(0x01885010)
#define QCOM_SPSS_GLINK_TX_BASE   UINT64_C(0x0188501c)

#endif
