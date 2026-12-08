/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * ON Semiconductor NB7VPQ904M USB Type-C / DP Alt Mode linear redriver
 * synthetic-reference I2C register endpoint.
 *
 * Models the Linux 6.12 drivers/usb/typec/mux/nb7vpq904m.c 8-bit register map
 * (0x00..0x1f) at I2C address 0x1c on SM8250 GENI SE15 (0x00884000), supporting
 * both standalone SE15 operation and coexistence with the quad TFA9894 smart
 * audio amplifiers (0x34..0x37).
 *
 * Scope is strictly synthetic-reference digital I2C register storage: no
 * high-speed USB/DP analog equalization, eye diagram, AUX PHY signaling, or
 * cable orientation detection is modeled.
 */
#ifndef HW_I2C_NB7VPQ904M_REFERENCE_H
#define HW_I2C_NB7VPQ904M_REFERENCE_H

#include "hw/i2c/i2c.h"
#include "qom/object.h"

#define TYPE_NB7VPQ904M_REFERENCE   "nb7vpq904m-reference"
OBJECT_DECLARE_SIMPLE_TYPE(NB7VPQ904MState, NB7VPQ904M_REFERENCE)

#define NB7VPQ904M_PROFILE_ID       UINT32_C(0x4e423739) /* "NB79" */
#define NB7VPQ904M_I2C_ADDRESS      0x1c
#define NB7VPQ904M_REG_COUNT        0x20 /* max_register = 0x1f */
#define NB7VPQ904M_CHIP_VERSION     0x01
#define NB7VPQ904M_GEN_DEV_SET_POR  0xfb
#define NB7VPQ904M_AUX_CC_POR       0x02

#endif /* HW_I2C_NB7VPQ904M_REFERENCE_H */
