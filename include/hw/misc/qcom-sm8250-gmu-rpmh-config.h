/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef HW_MISC_QCOM_SM8250_GMU_RPMH_CONFIG_H
#define HW_MISC_QCOM_SM8250_GMU_RPMH_CONFIG_H

#include "hw/core/sysbus.h"

#define TYPE_QCOM_SM8250_GMU_RPMH_CONFIG "qcom-sm8250-gmu-rpmh-config"
OBJECT_DECLARE_SIMPLE_TYPE(QcomSm8250GmuRpmhConfigState,
                           QCOM_SM8250_GMU_RPMH_CONFIG)

enum {
    QCOM_GMU_RPMH_RSCC,
    QCOM_GMU_RPMH_PDC,
    QCOM_GMU_RPMH_WINDOWS,
};

#define QCOM_GMU_RPMH_RSCC_BASE UINT64_C(0x03de0000)
#define QCOM_GMU_RPMH_PDC_BASE UINT64_C(0x0b290000)
#define QCOM_GMU_RPMH_WINDOW_SIZE UINT64_C(0x10000)
#define QCOM_GMU_RPMH_CONFIG_WORDS 19
#define QCOM_GMU_RPMH_REFERENCE_ID UINT64_C(0x47524331)

/*
 * Board-created only with gmu-rpmh-config-reference=on. The existing GMU
 * VMState section must guard both incoming and outgoing migration first.
 * These are configuration records, not a running RSCC/PDC sequencer.
 */
#endif
