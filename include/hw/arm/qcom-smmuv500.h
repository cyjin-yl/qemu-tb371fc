/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef HW_ARM_QCOM_SMMUV500_H
#define HW_ARM_QCOM_SMMUV500_H

#include "hw/core/sysbus.h"

#define TYPE_QCOM_SMMUV500 "qcom-smmuv500"
OBJECT_DECLARE_SIMPLE_TYPE(QcomSmmuv500State, QCOM_SMMUV500)

/* Original TB371FC DT geometry; separate from architectural apertures. */
#define QCOM_SMMUV500_TCU_BASE UINT64_C(0x15182000)
#define QCOM_SMMUV500_KGSL_TCU_BASE UINT64_C(0x03dc2000)
#define QCOM_SMMUV500_QTEST_CACHE_BASE UINT64_C(0x51000000)
/* 0x52000000 and 0x53000000 belong to the legacy TBU DMA witnesses. */
#define QCOM_SMMUV500_KGSL_QTEST_CACHE_BASE UINT64_C(0x54000000)

/* Select the board's fixed two-TBU KGSL geometry before device realization. */
void qcom_smmuv500_set_kgsl_layout(DeviceState *dev);

#endif
