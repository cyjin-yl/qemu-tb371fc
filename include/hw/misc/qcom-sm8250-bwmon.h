/*
 * Qualcomm SM8250 BWMON: explicit QTest-only digital reference.
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#ifndef HW_MISC_QCOM_SM8250_BWMON_H
#define HW_MISC_QCOM_SM8250_BWMON_H

#include "hw/core/sysbus.h"

#define TYPE_QCOM_SM8250_BWMON "qcom-sm8250-bwmon"
OBJECT_DECLARE_SIMPLE_TYPE(QcomSm8250BwmonState, QCOM_SM8250_BWMON)

#define QCOM_SM8250_BWMON_COUNT 2

typedef struct QcomSm8250BwmonRegion {
    hwaddr base;
    uint32_t size;
    uint32_t spi;
    uint32_t layout;
    const char *name;
} QcomSm8250BwmonRegion;

extern const QcomSm8250BwmonRegion
    qcom_sm8250_bwmon_regions[QCOM_SM8250_BWMON_COUNT];

#endif
