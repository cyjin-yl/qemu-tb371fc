/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * NXP TFA9894 (TFA2 N1A1) synthetic-reference I2C register endpoint.
 *
 * Models the 8-bit register pointer + 16-bit big-endian I2C register map,
 * active-high hardware reset pin, I2CR self-clearing software reset, and
 * deterministic SYS_CONTROL / STATUS_FLAGS / MANSTATE transitions only.
 * No analog speaker output, TDM audio waveform or CoolFlux DSP firmware
 * execution is modeled.
 */
#ifndef HW_I2C_TFA9894_REFERENCE_H
#define HW_I2C_TFA9894_REFERENCE_H

#include "hw/i2c/i2c.h"
#include "qom/object.h"

#define TYPE_TFA9894_REFERENCE "tfa9894-reference"
OBJECT_DECLARE_SIMPLE_TYPE(TFA9894State, TFA9894_REFERENCE)

#define TFA9894_PROFILE_ID        UINT32_C(0x54463934)
#define TFA9894_QUAD_COUNT        4
#define TFA9894_BASE_ADDRESS      0x34
#define TFA9894_REVISION          UINT16_C(0x1a94)
#define TFA9894_R25C_DEFAULT_MOHM UINT16_C(0x1f40)

#endif
