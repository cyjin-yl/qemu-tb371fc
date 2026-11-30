/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef HW_QCOM_SM8250_SPSS_IRQ_MASK_H
#define HW_QCOM_SM8250_SPSS_IRQ_MASK_H

#include "hw/core/sysbus.h"
#include "qom/object.h"

#define TYPE_QCOM_SM8250_SPSS_IRQ_MASK "qcom-sm8250-spss-irq-mask"
OBJECT_DECLARE_SIMPLE_TYPE(QcomSm8250SpssIrqMaskState,
                          QCOM_SM8250_SPSS_IRQ_MASK)

/*
 * Exact source-consumed RMB leaves. The mask remains region 0 and keeps its
 * original write-only contract. Other RMB regions require mailbox-reference.
 */
#define QCOM_SPSS_RMB_WORDS 9
#define QCOM_SPSS_RMB_SP2SOC_BITS UINT32_C(0x03000000)
#define QCOM_SPSS_RMB_SOC2SP_BITS UINT32_C(0x00000001)

enum {
    QCOM_SPSS_RMB_MASK,
    QCOM_SPSS_RMB_STATUS,
    QCOM_SPSS_RMB_SET,
    QCOM_SPSS_RMB_CLEAR,
    QCOM_SPSS_RMB_SOC2SP_SET,
    QCOM_SPSS_RMB_ERROR,
    QCOM_SPSS_RMB_SPARE0,
    QCOM_SPSS_RMB_SPARE1,
    QCOM_SPSS_RMB_SPARE2,
};

hwaddr qcom_sm8250_spss_rmb_base(unsigned index);

/* Separate opt-in GLINK advertisement and outbound notification leaves. */
#define QCOM_SPSS_GLINK_REGISTERS 3
enum {
    QCOM_SPSS_GLINK_ADDRESS,
    QCOM_SPSS_GLINK_SIZE,
    QCOM_SPSS_GLINK_SEND,
};

hwaddr qcom_sm8250_spss_glink_base(unsigned index);
unsigned qcom_sm8250_spss_glink_region(DeviceState *dev, unsigned index);

#endif
