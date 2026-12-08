/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Richwave RTC6226 FM radio tuner synthetic-reference I2C register endpoint.
 *
 * Models the Linux/MSM drivers/media/radio/rtc6226/ 8-bit register address +
 * 16-bit big-endian data contract at I2C address 0x64 on SM8250 GENI SE15
 * (0x00884000), supporting standalone operation and full coexistence with quad
 * TFA9894 amplifiers (0x34..0x37) and NB7VPQ904M redriver (0x1c).
 *
 * Scope is strictly synthetic-reference digital control/status registers:
 * no RF demodulation, antenna reception, RDS broadcast frames, or I2S audio
 * streaming is claimed.
 */
#ifndef HW_I2C_RTC6226_REFERENCE_H
#define HW_I2C_RTC6226_REFERENCE_H

#include "hw/i2c/i2c.h"
#include "qom/object.h"

#define TYPE_RTC6226_REFERENCE   "rtc6226-reference"
OBJECT_DECLARE_SIMPLE_TYPE(RTC6226State, RTC6226_REFERENCE)

#define RTC6226_PROFILE_ID       UINT32_C(0x52543632) /* "RT62" */
#define RTC6226_I2C_ADDRESS      0x64
#define RTC6226_FMINT_GPIO       51
#define RTC6226_DEVICE_ID_VALUE  UINT16_C(0x1688)
#define RTC6226_CHIP_ID_VALUE    UINT16_C(0x1120)

#endif /* HW_I2C_RTC6226_REFERENCE_H */
