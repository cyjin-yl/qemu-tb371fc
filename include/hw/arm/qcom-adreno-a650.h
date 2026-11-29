/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef HW_ARM_QCOM_ADRENO_A650_H
#define HW_ARM_QCOM_ADRENO_A650_H

#include "hw/core/sysbus.h"

#define TYPE_QCOM_ADRENO_A650 "qcom-adreno-a650"
OBJECT_DECLARE_SIMPLE_TYPE(QcomAdrenoA650State, QCOM_ADRENO_A650)

/* Native GX register file; GPU virtual memory is always translated by SID 0. */
#define QCOM_ADRENO_A650_BASE UINT64_C(0x03d00000)
#define QCOM_ADRENO_A650_SIZE UINT64_C(0x00040000)

/* Links: smmu (ARM_SMMUV2), cp-aperture (QCOM_ADRENO_SMMU).
 * MMIO 0 is the native GX window; IRQ 0 is SPI 300. GPIO output "busy"
 * reports real command execution or a fault that has blocked the engine.
 */

#endif
