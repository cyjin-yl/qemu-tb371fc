/*
 * SPDX-License-Identifier: GPL-2.0-or-later
 * QTest-only QS01/QH01 and independent bounded native-hash QN01 reference.
 */
#ifndef HW_MISC_QCOM_SM8250_QCE_BAM_SHA256_H
#define HW_MISC_QCOM_SM8250_QCE_BAM_SHA256_H

#include "hw/core/sysbus.h"

#define TYPE_QCOM_SM8250_QCE_BAM_SHA256 "qcom-sm8250-qce-bam-sha256"
OBJECT_DECLARE_SIMPLE_TYPE(QcomSm8250QceBamSha256State,
                          QCOM_SM8250_QCE_BAM_SHA256)

#endif
