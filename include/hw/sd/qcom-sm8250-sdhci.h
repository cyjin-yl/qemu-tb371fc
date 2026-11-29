/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef HW_SD_QCOM_SM8250_SDHCI_H
#define HW_SD_QCOM_SM8250_SDHCI_H

#include "hw/core/clock.h"
#include "hw/sd/sdhci.h"

#define TYPE_QCOM_SM8250_SDHCI "qcom-sm8250-sdhci"
OBJECT_DECLARE_SIMPLE_TYPE(QcomSm8250SdhciState, QCOM_SM8250_SDHCI)

struct QcomSm8250SdhciState {
    SysBusDevice parent_obj;
    SDHCIState sdhci;
    MemoryRegion mmio;
    qemu_irq power_irq;
    Clock *iface_clk;
    Clock *core_clk;
    uint32_t regs[0x400 / sizeof(uint32_t)];
    uint32_t reference_core_version;
    uint8_t requested_power;
    bool requested_1v8;
};

#endif
