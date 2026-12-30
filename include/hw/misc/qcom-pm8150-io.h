/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef HW_MISC_QCOM_PM8150_IO_H
#define HW_MISC_QCOM_PM8150_IO_H

#include "hw/core/qdev.h"

#define TYPE_QCOM_PM8150_IO "qcom-pm8150-io-reference"
OBJECT_DECLARE_SIMPLE_TYPE(QcomPM8150IOState, QCOM_PM8150_IO)

#define QCOM_PM8150_IO_GPIOS 38
#define QCOM_PM8150_IO_PERIPHERALS 43
#define QCOM_PM8150_IO_IRQS (QCOM_PM8150_IO_PERIPHERALS * 8)

/* PM8150 GPIO6 (1-based DT pin 6 -> index 5, PPID 0x0c5) is Volume Up. */
#define QCOM_PM8150_IO_GPIO6_INDEX 5
#define QCOM_PM8150_IO_PON_A_INDEX QCOM_PM8150_IO_GPIOS
#define QCOM_PM8150_IO_PROFILE_BASE 0x50494f32u

#define QCOM_PM8150_PON_PS_HOLD_RST_CTL  0x5a
#define QCOM_PM8150_PON_PS_HOLD_RST_CTL2 0x5b
#define QCOM_PM8150_PON_SOFT_RB_SPARE    0x8f
#define QCOM_PM8150_PON_S2_RESET_EN      0x80

extern const uint16_t qcom_pm8150_io_ppids[QCOM_PM8150_IO_PERIPHERALS];

bool qcom_pm8150_io_read(QcomPM8150IOState *s, unsigned index,
                         unsigned offset, uint8_t *value);
bool qcom_pm8150_io_can_write(QcomPM8150IOState *s, unsigned index,
                              unsigned offset, const uint8_t *data,
                              unsigned length);
void qcom_pm8150_io_write(QcomPM8150IOState *s, unsigned index,
                          unsigned offset, const uint8_t *data,
                          unsigned length);

#endif
