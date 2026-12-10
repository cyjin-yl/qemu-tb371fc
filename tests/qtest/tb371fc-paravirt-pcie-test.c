/*
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * TB371FC paravirt-pcie=on: QEMU's edu device on the lane's GPEX host,
 * driven through ECAM. An MSI written to the GICv2m frame's MSI_SETSPI_NS
 * must make its SPI pending in the board's GICv3, and INTx must reach the
 * SPI the FDT's interrupt-map names, through the BAR in the 1 GiB window.
 */
#include "qemu/osdep.h"
#include "libqtest.h"
#include "hw/pci/pci_regs.h"

#define GICD          UINT64_C(0x17a00000)
#define ECAM          UINT64_C(0x6c000000)
#define V2M           UINT64_C(0x6fff0000)
#define BIG_WINDOW    UINT64_C(0xc0000000)
#define EDU_SLOT      2
#define EDU_CFG       (ECAM + (EDU_SLOT << 15))
#define INTX_SPI      892
#define MSI_SPI       896
#define MSI_SPIS      64

static QTestState *start(void)
{
    return qtest_init("-machine tb371fc,ufs-enabled=off,paravirt-pcie=on "
                      "-m 1G -smp 8 -device edu,addr=0x2.0 "
                      "-display none -serial null");
}

/* Enable an SPI in group 1 with the given trigger (2: edge, 0: level). */
static void gic_spi(QTestState *s, unsigned spi, unsigned trigger)
{
    unsigned id = spi + 32;
    uint64_t cfg = GICD + 0xc00 + (id / 16) * 4;
    uint32_t shift = (id % 16) * 2;

    qtest_writel(s, cfg, (qtest_readl(s, cfg) & ~(3U << shift)) |
                         (trigger << shift));
    qtest_writel(s, GICD + 0x80 + (id / 32) * 4,
                 qtest_readl(s, GICD + 0x80 + (id / 32) * 4) |
                 1U << (id % 32));
    qtest_writel(s, GICD + 0x100 + (id / 32) * 4, 1U << (id % 32));
    qtest_writel(s, GICD, qtest_readl(s, GICD) | 3);
}

static bool gic_pending(QTestState *s, unsigned spi)
{
    unsigned id = spi + 32;

    return qtest_readl(s, GICD + 0x200 + (id / 32) * 4) & (1U << (id % 32));
}

/* Check edu's identity in ECAM, place BAR 0 and enable memory and DMA. */
static void edu_setup(QTestState *s)
{
    g_assert_cmphex(qtest_readw(s, EDU_CFG + PCI_VENDOR_ID), ==, 0x1234);
    g_assert_cmphex(qtest_readw(s, EDU_CFG + PCI_DEVICE_ID), ==, 0x11e8);
    qtest_writel(s, EDU_CFG + PCI_BASE_ADDRESS_0, BIG_WINDOW);
    qtest_writew(s, EDU_CFG + PCI_COMMAND,
                 PCI_COMMAND_MEMORY | PCI_COMMAND_MASTER);
    g_assert_cmphex(qtest_readl(s, BIG_WINDOW), ==, 0x010000ed);
}

static uint64_t edu_msi_cap(QTestState *s)
{
    uint8_t cap = qtest_readb(s, EDU_CFG + PCI_CAPABILITY_LIST);

    while (cap) {
        if (qtest_readb(s, EDU_CFG + cap) == PCI_CAP_ID_MSI) {
            return EDU_CFG + cap;
        }
        cap = qtest_readb(s, EDU_CFG + cap + 1);
    }
    g_assert_not_reached();
}

static void msi_reaches_gic(void)
{
    QTestState *s = start();
    uint64_t msi;
    unsigned spi = MSI_SPI + 5;

    /*
     * MSI_TYPER: first INTID in bits 25:16, count in bits 9:0, and bit 31,
     * which macOS's MSI controller asserts.
     */
    g_assert_cmphex(qtest_readl(s, V2M + 0x008), ==,
                    1u << 31 | (uint32_t)(MSI_SPI + 32) << 16 | MSI_SPIS);
    edu_setup(s);
    gic_spi(s, spi, 2);
    msi = edu_msi_cap(s);
    g_assert_true(qtest_readw(s, msi + PCI_MSI_FLAGS) & PCI_MSI_FLAGS_64BIT);
    qtest_writel(s, msi + PCI_MSI_ADDRESS_LO, V2M + 0x040);
    qtest_writel(s, msi + PCI_MSI_ADDRESS_HI, 0);
    qtest_writew(s, msi + PCI_MSI_DATA_64, spi + 32);
    qtest_writew(s, msi + PCI_MSI_FLAGS,
                 qtest_readw(s, msi + PCI_MSI_FLAGS) | PCI_MSI_FLAGS_ENABLE);
    g_assert_false(gic_pending(s, spi));
    qtest_writel(s, BIG_WINDOW + 0x60, 1);
    g_assert_true(gic_pending(s, spi));
    g_assert_false(gic_pending(s, INTX_SPI + EDU_SLOT));
    qtest_quit(s);
}

static void intx_follows_swizzle(void)
{
    QTestState *s = start();
    /* INTA of slot 2 swizzles to the third line, as the interrupt-map says. */
    unsigned spi = INTX_SPI + EDU_SLOT % 4;

    edu_setup(s);
    gic_spi(s, spi, 0);
    g_assert_false(gic_pending(s, spi));
    qtest_writel(s, BIG_WINDOW + 0x60, 1);
    g_assert_true(gic_pending(s, spi));
    qtest_writel(s, BIG_WINDOW + 0x64, 1);
    g_assert_false(gic_pending(s, spi));
    qtest_quit(s);
}

int main(int argc, char **argv)
{
    g_test_init(&argc, &argv, NULL);
    qtest_add_func("/tb371fc/paravirt-pcie/msi", msi_reaches_gic);
    qtest_add_func("/tb371fc/paravirt-pcie/intx", intx_follows_swizzle);
    return g_test_run();
}
