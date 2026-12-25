/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef HW_DISPLAY_QCOM_SM8250_DP_HOST_H
#define HW_DISPLAY_QCOM_SM8250_DP_HOST_H

#include "hw/display/qcom-sm8250-dp-host-core.h"

#define TYPE_QCOM_SM8250_DP_HOST "qcom-sm8250-dp-host"
#define QCOM_DP_HOST_AHB_BASE UINT64_C(0x0ae90000)
#define QCOM_DP_HOST_AUX_BASE UINT64_C(0x0ae90200)
#define QCOM_DP_HOST_REFERENCE_IDENTITY 0x44504831u /* DPH1: no peer/transport */
#define QCOM_DP_HOST_HW_VERSION_SM8250 0x10020000u /* DP_HW_VERSION_1_2 */

/*
 * Two finite MMIO windows, iface/aux Clock inputs, power-known/power-on
 * provider inputs, and one level IRQ to MDSS child input 3 (hardware bit 12).
 * No HPD source, AUX transport, PHY ready, link, or pixel interface exists.
 * The board binds an independent MDSS incoming-stream guard when enabled.
 */
#endif
