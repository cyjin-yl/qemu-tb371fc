/*
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * TB371FC opt-in paravirtual PCIe lane (paravirt-pcie=on).
 *
 * The lane exists so that QEMU-only paravirtual devices (first
 * reims-graphics-pci, the Metal reference lane of Route A's M1) can reach a
 * guest on the tb371fc machine. The SM8250's own PCIe0 model stays as it is:
 * a faithful RC0 with no endpoint. This lane is not SM8250 hardware and the
 * tablet never has it.
 *
 * Its shape is QEMU vmapple's, which is Virtualization.framework's: a GPEX
 * ECAM host with INTx on four SPIs, and an arm-gicv2m frame whose
 * MSI_SETSPI_NS turns an MSI write into an SPI. macOS 27.3 drives that pair
 * with its own AppleVirtualPlatformPCIE and
 * AppleVirtualPlatformPCIEMSIController (VirtualMac2,1 kernelcache); the frame works beside a GICv3, where QEMU's
 * GICv3 offers no message-based SPIs (GICD_TYPER.MBIS == 0) and an ITS would
 * need LPIs the tb371fc GIC does not enable.
 *
 * Two 32-bit windows map the same PCI memory space 1:1: 256 MiB below DDR
 * for small BARs, and 1 GiB from 0xc0000000 for one 1 GiB BAR, which macOS
 * places below 4 GiB. The machine refuses the lane where RAM reaches the
 * second window.
 */
#include "qemu/osdep.h"
#include "qapi/error.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-properties.h"
#include "hw/pci/pci.h"
#include "hw/pci/pcie_host.h"
#include "hw/pci-host/gpex.h"
#include "system/address-spaces.h"
#include "system/device_tree.h"
#include "tb371fc-paravirt-pcie.h"

#define GIC_FDT_SPI           0
#define GIC_FDT_LEVEL_HI      4

/* Map size bytes of region, from offset, at base in system memory. */
static void map_alias(DeviceState *host, MemoryRegion *region, const char *name,
                      hwaddr offset, hwaddr base, hwaddr size)
{
    MemoryRegion *alias = g_new0(MemoryRegion, 1);

    memory_region_init_alias(alias, OBJECT(host), name, region, offset, size);
    memory_region_add_subregion(get_system_memory(), base, alias);
}

DeviceState *tb371fc_paravirt_pcie_create(DeviceState *gic)
{
    DeviceState *v2m = qdev_new("arm-gicv2m");
    DeviceState *host = qdev_new(TYPE_GPEX_HOST);
    MemoryRegion *ecam, *mmio;

    qdev_prop_set_uint32(v2m, "base-spi", TB371FC_PV_PCIE_MSI_SPI);
    qdev_prop_set_uint32(v2m, "num-spi", TB371FC_PV_PCIE_MSI_SPIS);
    /* MSI_TYPER bit 31, which macOS asserts and Linux ignores. */
    qdev_prop_set_bit(v2m, "x-macos-compat", true);
    sysbus_realize_and_unref(SYS_BUS_DEVICE(v2m), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(v2m), 0, TB371FC_PV_PCIE_V2M_BASE);
    for (unsigned int i = 0; i < TB371FC_PV_PCIE_MSI_SPIS; i++) {
        sysbus_connect_irq(SYS_BUS_DEVICE(v2m), i,
                           qdev_get_gpio_in(gic, TB371FC_PV_PCIE_MSI_SPI + i));
    }

    qdev_prop_set_uint32(host, "num-irqs", PCI_NUM_PINS);
    sysbus_realize_and_unref(SYS_BUS_DEVICE(host), &error_fatal);
    ecam = sysbus_mmio_get_region(SYS_BUS_DEVICE(host), 0);
    mmio = sysbus_mmio_get_region(SYS_BUS_DEVICE(host), 1);
    map_alias(host, ecam, "tb371fc.pv-pcie-ecam", 0,
              TB371FC_PV_PCIE_ECAM_BASE, TB371FC_PV_PCIE_ECAM_SIZE);
    /* PCI memory addresses equal CPU addresses in both windows. */
    map_alias(host, mmio, "tb371fc.pv-pcie-mmio", TB371FC_PV_PCIE_MMIO_BASE,
              TB371FC_PV_PCIE_MMIO_BASE, TB371FC_PV_PCIE_MMIO_SIZE);
    map_alias(host, mmio, "tb371fc.pv-pcie-mmio-big",
              TB371FC_PV_PCIE_MMIO_BIG_BASE, TB371FC_PV_PCIE_MMIO_BIG_BASE,
              TB371FC_PV_PCIE_MMIO_BIG_SIZE);
    for (unsigned int i = 0; i < PCI_NUM_PINS; i++) {
        sysbus_connect_irq(SYS_BUS_DEVICE(host), i,
                           qdev_get_gpio_in(gic, TB371FC_PV_PCIE_INTX_SPI + i));
        gpex_set_irq_num(GPEX_HOST(host), i, TB371FC_PV_PCIE_INTX_SPI + i);
    }
    return host;
}

void tb371fc_paravirt_pcie_fdt(void *fdt, uint32_t gic_phandle)
{
    g_autofree char *v2m = g_strdup_printf("/v2m@%" PRIx64,
                                           TB371FC_PV_PCIE_V2M_BASE);
    g_autofree char *node = g_strdup_printf("/pcie@%" PRIx64,
                                            TB371FC_PV_PCIE_ECAM_BASE);
    uint32_t msi_phandle = qemu_fdt_alloc_phandle(fdt);
    /* 4 slots x 4 pins; the GIC node has no address cells. */
    uint32_t map[4 * 4 * 8];
    uint32_t *m = map;

    qemu_fdt_add_subnode(fdt, v2m);
    qemu_fdt_setprop_string(fdt, v2m, "compatible", "arm,gic-v2m-frame");
    qemu_fdt_setprop(fdt, v2m, "msi-controller", NULL, 0);
    qemu_fdt_setprop_sized_cells(fdt, v2m, "reg",
                                 2, TB371FC_PV_PCIE_V2M_BASE,
                                 2, TB371FC_PV_PCIE_V2M_SIZE);
    qemu_fdt_setprop_cell(fdt, v2m, "phandle", msi_phandle);
    qemu_fdt_setprop_string(fdt, v2m, "qemu,model-note",
                            "QEMU-only paravirtual lane; not SM8250 hardware");

    qemu_fdt_add_subnode(fdt, node);
    qemu_fdt_setprop_string(fdt, node, "compatible", "pci-host-ecam-generic");
    qemu_fdt_setprop_string(fdt, node, "device_type", "pci");
    qemu_fdt_setprop_cell(fdt, node, "#address-cells", 3);
    qemu_fdt_setprop_cell(fdt, node, "#size-cells", 2);
    qemu_fdt_setprop_cell(fdt, node, "#interrupt-cells", 1);
    qemu_fdt_setprop_cell(fdt, node, "linux,pci-domain", 1);
    qemu_fdt_setprop_cells(fdt, node, "bus-range", 0,
                           TB371FC_PV_PCIE_ECAM_SIZE / PCIE_MMCFG_SIZE_MIN - 1);
    qemu_fdt_setprop(fdt, node, "dma-coherent", NULL, 0);
    qemu_fdt_setprop_cell(fdt, node, "msi-parent", msi_phandle);
    qemu_fdt_setprop_sized_cells(fdt, node, "reg",
                                 2, TB371FC_PV_PCIE_ECAM_BASE,
                                 2, TB371FC_PV_PCIE_ECAM_SIZE);
    qemu_fdt_setprop_sized_cells(fdt, node, "ranges",
                                 1, FDT_PCI_RANGE_MMIO,
                                 2, TB371FC_PV_PCIE_MMIO_BASE,
                                 2, TB371FC_PV_PCIE_MMIO_BASE,
                                 2, TB371FC_PV_PCIE_MMIO_SIZE,
                                 1, FDT_PCI_RANGE_MMIO,
                                 2, TB371FC_PV_PCIE_MMIO_BIG_BASE,
                                 2, TB371FC_PV_PCIE_MMIO_BIG_BASE,
                                 2, TB371FC_PV_PCIE_MMIO_BIG_SIZE);
    for (unsigned int slot = 0; slot < 4; slot++) {
        for (unsigned int pin = 0; pin < PCI_NUM_PINS; pin++) {
            uint32_t entry[] = {
                PCI_DEVFN(slot, 0) << 8, 0, 0, pin + 1,
                gic_phandle, GIC_FDT_SPI,
                TB371FC_PV_PCIE_INTX_SPI + (pin + slot) % PCI_NUM_PINS,
                GIC_FDT_LEVEL_HI,
            };

            for (unsigned int i = 0; i < ARRAY_SIZE(entry); i++) {
                *m++ = cpu_to_be32(entry[i]);
            }
        }
    }
    qemu_fdt_setprop(fdt, node, "interrupt-map", map, sizeof(map));
    qemu_fdt_setprop_cells(fdt, node, "interrupt-map-mask",
                           PCI_DEVFN(3, 0) << 8, 0, 0, 7);
    qemu_fdt_setprop_string(fdt, node, "qemu,model-note",
                            "QEMU-only paravirtual lane; not SM8250 hardware");
}
