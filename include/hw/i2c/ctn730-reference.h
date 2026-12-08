/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * NXP CTN730 NFC Wireless Charging Transmitter (WLC-Host) synthetic-reference
 * I2C endpoint for the Lenovo TB371FC board.
 *
 * Bound to SM8250 GENI I2C1 (SE1, 0x00984000) address 0x28 matching the live
 * physical TB371FC (`0-0028` / `/soc/i2c@984000/ctn730@28`) with TLMM:
 *   - enable-gpios = <&tlmm 160 GPIO_ACTIVE_HIGH>  (0x0f1a0000)
 *   - reset-gpios  = <&tlmm 84  GPIO_ACTIVE_HIGH>  (0x0f954000)
 *   - interrupts   = <111 IRQ_TYPE_LEVEL_HIGH>     (0x0f96f000)
 *
 * Scope is strictly synthetic-reference digital WLC-Host I2C framing: no
 * 13.56 MHz RF field, NFC analog coil coupling, inductive power transfer, or
 * Cortex-M0 firmware execution is modeled.
 */
#ifndef HW_I2C_CTN730_REFERENCE_H
#define HW_I2C_CTN730_REFERENCE_H

#include "hw/i2c/i2c.h"
#include "qom/object.h"

#define TYPE_CTN730_REFERENCE   "ctn730-reference"
OBJECT_DECLARE_SIMPLE_TYPE(CTN730State, CTN730_REFERENCE)

#define CTN730_PROFILE_ID       UINT32_C(0x43544e37) /* "CTN7" */
#define CTN730_I2C_ADDRESS      0x28
#define CTN730_FW_VERSION       UINT16_C(0x0100)
#define CTN730_ENABLE_GPIO      160
#define CTN730_RESET_GPIO       84
#define CTN730_IRQ_GPIO         111

#endif /* HW_I2C_CTN730_REFERENCE_H */
