/*
 * SPDX-License-Identifier: GPL-2.0-or-later
 * QTest-only QCE/BAM SHA256 (QS01) and HMAC-SHA256 (QH01) references.
 */
#ifndef HW_MISC_QCOM_SM8250_QCE_BAM_SHA256_H
#define HW_MISC_QCOM_SM8250_QCE_BAM_SHA256_H

#include "hw/core/sysbus.h"

#define TYPE_QCOM_SM8250_QCE_BAM_SHA256 "qcom-sm8250-qce-bam-sha256"
OBJECT_DECLARE_SIMPLE_TYPE(QcomSm8250QceBamSha256State,
                          QCOM_SM8250_QCE_BAM_SHA256)

#endif
