/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef HW_MISC_QCOM_SM8250_MDSS_RSC_H
#define HW_MISC_QCOM_SM8250_MDSS_RSC_H

#include "hw/core/sysbus.h"

#define TYPE_QCOM_SM8250_MDSS_RSC "qcom-sm8250-mdss-rsc"
OBJECT_DECLARE_SIMPLE_TYPE(QcomSm8250MdssRscState, QCOM_SM8250_MDSS_RSC)

#define MDSS_RSC_DRV_BASE UINT64_C(0x0af20000)
#define MDSS_RSC_WRAPPER_BASE UINT64_C(0x0af30000)
#define MDSS_RSC_DRV_BYTES 0x3c50
#define MDSS_RSC_WRAPPER_BYTES 0x3fd4

/*
 * Explicit CLK-state forced mode-2 reference, disabled by default. The
 * optional boot-handoff-awake property describes a firmware handoff, not a
 * measured silicon reset value. Request outputs drive the real MDSS GDSC;
 * power-known/on are feedback from that provider. No frame/VSync events,
 * sequencer bytecode, timer deadlines or register-ID values are invented.
 */
#endif
