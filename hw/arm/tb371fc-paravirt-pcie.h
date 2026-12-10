/*
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * TB371FC opt-in paravirtual PCIe lane: a generic ECAM host (GPEX) and a
 * GICv2m MSI frame, laid out for QEMU-only paravirtual devices. The SM8250
 * has no such host; the tablet never sees it.
 */
#ifndef HW_ARM_TB371FC_PARAVIRT_PCIE_H
#define HW_ARM_TB371FC_PARAVIRT_PCIE_H

#include "hw/core/sysbus.h"

/*
 * Below 4 GiB, in a span the SM8250 address map leaves unassigned between
 * PCIe0/PCIe2 (0x60000000-0x67ffffff) and DDR (0x80000000).
 */
#define TB371FC_PV_PCIE_ECAM_BASE      UINT64_C(0x6c000000)
#define TB371FC_PV_PCIE_ECAM_SIZE      UINT64_C(0x01000000) /* buses 0-15 */
#define TB371FC_PV_PCIE_V2M_BASE       UINT64_C(0x6fff0000)
#define TB371FC_PV_PCIE_V2M_SIZE       UINT64_C(0x00001000)
#define TB371FC_PV_PCIE_MMIO_BASE      UINT64_C(0x70000000)
#define TB371FC_PV_PCIE_MMIO_SIZE      UINT64_C(0x10000000)
/*
 * A second 32-bit window over the same PCI memory space for a 1 GiB BAR:
 * macOS lays every BAR out below 4 GiB, and reims-graphics-pci's BAR 2 is
 * 1 GiB. It is free only while guest RAM ends at or below it.
 */
#define TB371FC_PV_PCIE_MMIO_BIG_BASE  UINT64_C(0xc0000000)
#define TB371FC_PV_PCIE_MMIO_BIG_SIZE  UINT64_C(0x40000000)

/*
 * SPIs above every SPI the upstream SM8250 DT and this machine wire (the
 * highest is the PDC's 727), inside the GIC's 960.
 */
#define TB371FC_PV_PCIE_INTX_SPI       892 /* INTA-INTD: 892-895 */
#define TB371FC_PV_PCIE_MSI_SPI        896
#define TB371FC_PV_PCIE_MSI_SPIS       64  /* 896-959 */

/* Create the host and the MSI frame and wire them to the GIC's SPIs. */
DeviceState *tb371fc_paravirt_pcie_create(DeviceState *gic);

/* Describe them in the machine's FDT, beside the GIC at gic_phandle. */
void tb371fc_paravirt_pcie_fdt(void *fdt, uint32_t gic_phandle);

#endif
