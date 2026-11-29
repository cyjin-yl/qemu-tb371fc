/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef HW_MISC_QCOM_NPU_SMP2P_H
#define HW_MISC_QCOM_NPU_SMP2P_H

#include "hw/core/sysbus.h"

#define TYPE_QCOM_NPU_SMP2P "qcom-npu-smp2p"
OBJECT_DECLARE_SIMPLE_TYPE(QcomNpuSmp2pState, QCOM_NPU_SMP2P)
#define QCOM_NPU_CORE_VERSION_BASE UINT64_C(0x099f0000)

#endif
