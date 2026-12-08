/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Qualcomm SMB1396 (SMB1398_V3) parallel divide-by-2 charge pump
 * synthetic-reference I2C-PMIC endpoint on SM8250 GENI SE16 (0x00888000).
 *
 * Models the public Qualcomm qcom,i2c-pmic 16-bit big-endian register map
 * (drivers/mfd/qcom-i2c-pmic.c), REVID peripheral at 0x0100
 * (drivers/platform/msm/qpnp-revid.c), summary interrupt status at 0x0550
 * for periph-map <0x06 0x26 0x27>, and the PERPH0/PERPH1 DIV2_CP registers
 * from drivers/power/supply/qcom/smb1398-charger.c.
 *
 * Scope is strictly synthetic-reference digital I2C register storage and
 * summary interrupt bookkeeping: no analog switching, voltage/current
 * regulation, flying capacitor, power path, or thermal physics are modeled.
 */
#ifndef HW_I2C_SMB1396_REFERENCE_H
#define HW_I2C_SMB1396_REFERENCE_H

#include "hw/i2c/i2c.h"
#include "qom/object.h"

#define TYPE_SMB1396_REFERENCE      "smb1396-reference"
OBJECT_DECLARE_SIMPLE_TYPE(SMB1396State, SMB1396_REFERENCE)

#define SMB1396_PROFILE_ID          UINT32_C(0x534d3936) /* "SM96" */
#define SMB1396_I2C_ADDRESS         0x34
#define SMB1396_NUM_PERIPHS         3 /* periph-map <0x06 0x26 0x27> */
#define SMB1396_MAX_BULK_BYTES      16

/*
 * Revision identity matching physical Lenovo TB371FC Round 7/8 stock readout
 * (MODEL_NAME=SMB1398_V3, CHIP_VERSION=3, rev4 > 2 in smb1398-charger.c).
 * Subtype is a documented synthetic-reference identifier (no unverified
 * silicon capture is claimed).
 */
#define SMB1396_PMIC_TYPE           0x51
#define SMB1396_REVID_REV4          0x03
#define SMB1396_SYNTHETIC_SUBTYPE   0x23

/* Stock TB371FC DT qcom,div2-cp-min-ilim-ua = <750000> -> 15 * 50 mA */
#define SMB1396_DEFAULT_IIN_DAC     0x0f
#define SMB1396_IIN_STEP_MA         50
#define SMB1396_ICHG_STEP_MA        100
#define SMB1396_DEFAULT_DIV2_CURR   0x07 /* ILIM/IREV/OCP detection enabled */

#endif /* HW_I2C_SMB1396_REFERENCE_H */
