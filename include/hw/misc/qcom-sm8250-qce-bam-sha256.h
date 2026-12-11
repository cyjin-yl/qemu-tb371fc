/*
 * SPDX-License-Identifier: GPL-2.0-or-later
 * Independent QTest-only QCE/BAM single-shot SHA256 reference (QS01).
 */
#ifndef HW_MISC_QCOM_SM8250_QCE_BAM_SHA256_H
#define HW_MISC_QCOM_SM8250_QCE_BAM_SHA256_H

#include "hw/core/sysbus.h"

#define TYPE_QCOM_SM8250_QCE_BAM_SHA256 "qcom-sm8250-qce-bam-sha256"
OBJECT_DECLARE_SIMPLE_TYPE(QcomSm8250QceBamSha256State,
                          QCOM_SM8250_QCE_BAM_SHA256)

#endif
