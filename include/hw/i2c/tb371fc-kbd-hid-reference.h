/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Lenovo TB371FC Keyboard Cover synthetic-reference HID-over-I2C v1.0 endpoint.
 *
 * Bound to GENI I2C13 (0x00a94000) address 0x60 with active-low TLMM reset
 * GPIO114 (0x0f972000), active-high TLMM wake GPIO108 (0x0f96c000), and
 * active-low level TLMM IRQ GPIO110 (0x0f96e000).
 */
#ifndef HW_I2C_TB371FC_KBD_HID_REFERENCE_H
#define HW_I2C_TB371FC_KBD_HID_REFERENCE_H

#include "hw/i2c/i2c.h"
#include "qom/object.h"

#define TYPE_TB371FC_KBD_HID_REFERENCE "tb371fc-kbd-hid-reference"
OBJECT_DECLARE_SIMPLE_TYPE(TB371FCKbdHidState, TB371FC_KBD_HID_REFERENCE)

#define TB371FC_KBD_HID_I2C_ADDRESS    0x60
#define TB371FC_KBD_HID_PROFILE_ID     UINT32_C(0x4b424448) /* "KBDH" */
#define TB371FC_KBD_HID_VENDOR_ID      0x17ef
#define TB371FC_KBD_HID_PRODUCT_ID     0x6175
#define TB371FC_KBD_HID_VERSION_ID     0x0100
#define TB371FC_KBD_HID_DESCR_ADDR     0x0001
#define TB371FC_KBD_HID_RESET_GPIO     114
#define TB371FC_KBD_HID_WAKE_GPIO      108
#define TB371FC_KBD_HID_IRQ_GPIO       110

#endif /* HW_I2C_TB371FC_KBD_HID_REFERENCE_H */
