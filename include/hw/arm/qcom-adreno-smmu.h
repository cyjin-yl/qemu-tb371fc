/*
 * Qualcomm Adreno CP access to SMMU context-bank registers.
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#ifndef HW_ARM_QCOM_ADRENO_SMMU_H
#define HW_ARM_QCOM_ADRENO_SMMU_H

#include "hw/core/qdev.h"
#include "system/memory.h"

#define TYPE_QCOM_ADRENO_SMMU "qcom-adreno-smmu"
OBJECT_DECLARE_SIMPLE_TYPE(QcomAdrenoSMMUState, QCOM_ADRENO_SMMU)

/*
 * CP-side register transactions, under the BQL. Only the context-bank window
 * selected by the validated SCM request is reachable. These are not GPU DMA
 * transactions; command/data fetches still use the SMMU's translating SID AS.
 */
MemTxResult qcom_adreno_smmu_cp_read(DeviceState *dev, unsigned aperture,
                                    hwaddr offset, unsigned size,
                                    uint64_t *value);
MemTxResult qcom_adreno_smmu_cp_write(DeviceState *dev, unsigned aperture,
                                     hwaddr offset, unsigned size,
                                     uint64_t value);
uint32_t qcom_adreno_smmu_context_bank(DeviceState *dev);

#endif
