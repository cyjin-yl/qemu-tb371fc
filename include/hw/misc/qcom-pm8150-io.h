/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef HW_MISC_QCOM_PM8150_IO_H
#define HW_MISC_QCOM_PM8150_IO_H

#include "hw/core/qdev.h"

#define TYPE_QCOM_PM8150_IO "qcom-pm8150-io-reference"
OBJECT_DECLARE_SIMPLE_TYPE(QcomPM8150IOState, QCOM_PM8150_IO)

#define QCOM_PM8150_IO_GPIOS 38
#define QCOM_PM8150_IO_PERIPHERALS 43
#define QCOM_PM8150_IO_IRQS (QCOM_PM8150_IO_PERIPHERALS * 8)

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
