/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef HW_ARM_TB371FC_TPM_H
#define HW_ARM_TB371FC_TPM_H

#include "hw/core/qdev.h"

void tb371fc_tpm_create(Object *machine, DeviceState *gic);
void tb371fc_tpm_fdt(void *fdt);

#endif
