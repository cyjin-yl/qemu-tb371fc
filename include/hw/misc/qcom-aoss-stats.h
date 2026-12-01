/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef HW_MISC_QCOM_AOSS_STATS_H
#define HW_MISC_QCOM_AOSS_STATS_H

#include "hw/core/sysbus.h"

#define TYPE_QCOM_AOSS_STATS "qcom-aoss-stats"
OBJECT_DECLARE_SIMPLE_TYPE(QcomAossStatsState, QCOM_AOSS_STATS)

enum {
    QCOM_AOSS_STATS_PDC,
    QCOM_AOSS_STATS_RPM,
    QCOM_AOSS_STATS_DDR,
    QCOM_AOSS_STATS_REGIONS,
};

#define QCOM_AOSS_STATS_PDC_BASE UINT64_C(0x0b221200)
#define QCOM_AOSS_STATS_PDC_SIZE 0x60
#define QCOM_AOSS_STATS_RPM_BASE UINT64_C(0x0c3f0048)
#define QCOM_AOSS_STATS_RPM_SIZE 0x60
#define QCOM_AOSS_STATS_DDR_BASE UINT64_C(0x0c3f00b8)
#define QCOM_AOSS_STATS_DDR_SIZE 0x148
#define QCOM_AOSS_STATS_COUNTER_HZ 19200000
#define QCOM_AOSS_STATS_RPM_RECORDS 3
#define QCOM_AOSS_STATS_PDC_UNITS 4

/* Named GPIO input groups. Board code must use actual event producers. */
#define QCOM_AOSS_STATS_PDC_INPUT "pdc-event"
#define QCOM_AOSS_STATS_RPM_INPUT "rpm-state"

/* PDC profiling-unit numbering in the pinned vendor consumer. */
enum {
    QCOM_AOSS_STATS_POWER_DOWN_START,
    QCOM_AOSS_STATS_POWER_UP_END,
    QCOM_AOSS_STATS_POWER_DOWN_END,
    QCOM_AOSS_STATS_POWER_UP_START,
};

#endif
