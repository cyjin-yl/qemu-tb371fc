/*
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * TB371FC paravirt-pcie=on with reims-graphics-pci: its BARs placed in the
 * windows macOS 27.3's IOPCIConfigurator allocates from on this lane, which
 * reports both as plain memory ranges (AppleVirtualPlatformPCIE::configure,
 * addBridgeMemoryRange), with no firmware placing them first. BAR 2, 64-bit
 * prefetchable and 1 GiB, can only take the whole 1 GiB window; BARs 0 and 4
 * go in the 256 MiB window (their order there is the guest's choice). The
 * device must answer through BAR 0 (its registers) and BAR 2 (its region);
 * BAR 4, its doorbell pages, is placed and sized only: a write there rings.
 *
 * Built only where the reims-vgpu library is (CONFIG_REIMS_GRAPHICS_PCI).
 */
#include "qemu/osdep.h"
#include "libqtest.h"
#include "hw/pci/pci_regs.h"

#define ECAM          UINT64_C(0x6c000000)
#define SMALL_WINDOW  UINT64_C(0x70000000)
#define BIG_WINDOW    UINT64_C(0xc0000000)
#define SLOT          1
#define CFG           (ECAM + (SLOT << 15))
#define BAR0          SMALL_WINDOW
#define BAR4          (SMALL_WINDOW + 0x400000)
#define BAR2          BIG_WINDOW

/* reims-vgpu's register map (reims-vgpu-graphics wire.rs) */
#define REG_MAGIC         0x000
#define REG_VERSION       0x004
#define REG_REGION_LO     0x014
#define REG_REGION_HI     0x018
#define MAGIC             0x58464752 /* "RGFX" */

/* Size a BAR the way a PCI configurator does: all ones, read back, restore. */
static uint64_t bar_size(QTestState *s, unsigned bar, bool is64)
{
    uint64_t reg = CFG + PCI_BASE_ADDRESS_0 + 4 * bar;
    uint64_t mask;

    qtest_writel(s, reg, 0xffffffff);
    mask = qtest_readl(s, reg) & ~0xfULL;
    if (is64) {
        qtest_writel(s, reg + 4, 0xffffffff);
        mask |= (uint64_t)qtest_readl(s, reg + 4) << 32;
        qtest_writel(s, reg + 4, 0);
    } else {
        mask |= ~0ULL << 32;
    }
    qtest_writel(s, reg, 0);
    return ~mask + 1;
}

static void bars_as_macos_lays_them_out(void)
{
    QTestState *s = qtest_init("-machine tb371fc,ufs-enabled=off,"
                               "paravirt-pcie=on -m 1G -smp 8 "
                               "-device reims-graphics-pci,addr=0x1.0 "
                               "-display none -serial null");
    uint32_t bar2;

    g_assert_cmphex(qtest_readw(s, CFG + PCI_VENDOR_ID), ==, 0x1234);
    g_assert_cmphex(qtest_readw(s, CFG + PCI_DEVICE_ID), ==, 0x5247);

    /* BAR 2 is 64-bit and prefetchable: the type IOPCIConfigurator reads. */
    bar2 = qtest_readl(s, CFG + PCI_BASE_ADDRESS_2);
    g_assert_cmphex(bar2 & 0xf, ==, PCI_BASE_ADDRESS_MEM_TYPE_64 |
                                    PCI_BASE_ADDRESS_MEM_PREFETCH);
    g_assert_cmphex(bar_size(s, 0, false), ==, 0x1000);
    g_assert_cmphex(bar_size(s, 2, true), ==, 0x40000000);
    g_assert_cmphex(bar_size(s, 4, false), ==, 0x400000);

    qtest_writel(s, CFG + PCI_BASE_ADDRESS_0, BAR0);
    qtest_writel(s, CFG + PCI_BASE_ADDRESS_2, (uint32_t)BAR2);
    qtest_writel(s, CFG + PCI_BASE_ADDRESS_3, 0);
    qtest_writel(s, CFG + PCI_BASE_ADDRESS_4, BAR4);
    qtest_writew(s, CFG + PCI_COMMAND,
                 PCI_COMMAND_MEMORY | PCI_COMMAND_MASTER);

    /* Registers through BAR 0 in the small window. */
    g_assert_cmphex(qtest_readl(s, BAR0 + REG_MAGIC), ==, MAGIC);
    g_assert_cmpuint(qtest_readl(s, BAR0 + REG_VERSION), >=, 1);
    g_assert_cmphex((uint64_t)qtest_readl(s, BAR0 + REG_REGION_HI) << 32 |
                    qtest_readl(s, BAR0 + REG_REGION_LO), ==, 0x40000000);

    /* The region through BAR 2, which fills the 1 GiB window: RAM-backed. */
    qtest_writeq(s, BAR2, 0x0123456789abcdefULL);
    g_assert_cmphex(qtest_readq(s, BAR2), ==, 0x0123456789abcdefULL);
    qtest_writeq(s, BAR2 + 0x3ffffff8, 0xfedcba9876543210ULL);
    g_assert_cmphex(qtest_readq(s, BAR2 + 0x3ffffff8), ==,
                    0xfedcba9876543210ULL);

    qtest_quit(s);
}

int main(int argc, char **argv)
{
    g_test_init(&argc, &argv, NULL);
    /* No host window per display: the test needs no display server. */
    g_setenv("REIMS_VGPU_WINDOW", "0", true);
    qtest_add_func("/tb371fc/reims-graphics/bars", bars_as_macos_lays_them_out);
    return g_test_run();
}
