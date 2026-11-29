/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef HW_I2C_MM8013_H
#define HW_I2C_MM8013_H

#include "hw/i2c/i2c.h"
#include "qom/object.h"

#define TYPE_MM8013_REFERENCE "mm8013-reference"
OBJECT_DECLARE_SIMPLE_TYPE(MM8013State, MM8013_REFERENCE)

#define MM8013_I2C_ADDRESS 0x55

#endif
