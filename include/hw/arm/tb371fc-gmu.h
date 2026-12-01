/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef HW_ARM_TB371FC_GMU_H
#define HW_ARM_TB371FC_GMU_H

#include "hw/core/sysbus.h"

#define TYPE_TB371FC_GMU "tb371fc-gmu"
OBJECT_DECLARE_SIMPLE_TYPE(TB371FCGMUState, TB371FC_GMU)

/*
 * Native SM8250 GMU. Link property "smmu" is the GPU Arm SMMUv2.
 * MMIO 0 is a sparse 0x30000-byte host aperture at 0x03d6a000. Map it
 * with overlap priority 1: its holes must not hide existing GPUCC devices.
 * IRQ 0 is HFI (SPI 304); IRQ 1 is always-on status (SPI 305).
 *
 * Realize after arm_load_kernel(): the embedded Cortex-M3 is not an
 * application CPU and must not receive the A-profile boot_info/reset hook.
 * Guest AHB writes load the TCMs; CM3_SYSRESET releases the real CPU.
 * Firmware owns FW_INIT_RESULT, HFI_CTRL_STATUS and HFI queue responses.
 */
#define TB371FC_GMU_HOST_BASE UINT64_C(0x03d6a000)
#define TB371FC_GMU_HOST_SIZE UINT64_C(0x00030000)

/* Board-only pre-realize guard binding; no independently writable QOM flag. */
void tb371fc_gmu_set_rpmh_config_reference(DeviceState *dev, bool enabled);

#endif
