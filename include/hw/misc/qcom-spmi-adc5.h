/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef HW_MISC_QCOM_SPMI_ADC5_H
#define HW_MISC_QCOM_SPMI_ADC5_H

#include "hw/core/qdev.h"

#define TYPE_QCOM_SPMI_ADC5 "qcom-spmi-adc5-reference"
OBJECT_DECLARE_SIMPLE_TYPE(QcomSpmiAdc5State, QCOM_SPMI_ADC5)

#define QCOM_SPMI_ADC5_PERIPHERALS 4
#define QCOM_SPMI_ADC5_SLOTS       3
#define QCOM_SPMI_ADC5_IRQS        (QCOM_SPMI_ADC5_PERIPHERALS * 8)
#define QCOM_SPMI_ADC5_PM8150B_INDEX 0
#define QCOM_SPMI_ADC5_CAL_B_INDEX   1
#define QCOM_SPMI_ADC5_PM8150_INDEX  2
#define QCOM_SPMI_ADC5_PM8150L_INDEX 3
#define QCOM_SPMI_ADC5_PROFILE_ID          0x41444335u
#define QCOM_SPMI_ADC5_CAPTURED_PROFILE_ID 0xc1444335u

bool qcom_spmi_adc5_read(QcomSpmiAdc5State *s, unsigned index,
                         unsigned offset, uint8_t *value);
bool qcom_spmi_adc5_can_write(QcomSpmiAdc5State *s, unsigned index,
                              unsigned offset, const uint8_t *data,
                              unsigned length);
void qcom_spmi_adc5_write(QcomSpmiAdc5State *s, unsigned index,
                          unsigned offset, const uint8_t *data,
                          unsigned length);

#endif
