/* SPDX-License-Identifier: GPL-2.0-only */
/* Freestanding AArch64 guest. The host bounds execution and reads the result. */
#include <stdint.h>

#define REG(addr) (*(volatile uint32_t *)(uintptr_t)(addr))
#define GCC(off) REG(0x00100000 + (off))
#define PHY(off) REG(0x01c06000 + (off))
#define WDT(off) REG(0x17c10000 + (off))
#define XHCI_CONFIG REG(0x0a600078)
#define BOOTS REG(0x80200000)
#define FAILURE REG(0x80200004)

static const struct {
    uint32_t offset, value;
} sequence[] = {
#include "pcie-phy.inc"
};

__asm__(".global _start\n_start: mov x0, #0x80100000\n mov sp, x0\n b boot\n");

static void power(unsigned gdsc, int on)
{
    GCC(gdsc) = !on;
    while ((GCC(gdsc) >> 31) != on) {
        /* Wait for the GDSC transition. */
    }
}

static void rcg(unsigned cmd, unsigned cfg)
{
    GCC(cmd + 4) = cfg;
    GCC(cmd) = 1;
    while (GCC(cmd) & 1) {
        /* Wait for UPDATE to clear. */
    }
}

#define CHECK(cond) do { if (!(cond)) { FAILURE = __LINE__; goto off; } } while (0)

void boot(void)
{
    __asm__ volatile("msr daifset, #15");
    CHECK(!WDT(8) && !WDT(20));
    CHECK(GCC(0x6b004) == 1 && GCC(0xf004) == 1);

    /* RC0 feeds a live PIPE clock back to GCC only after all PHY writes. */
    power(0x6b004, 1);
    rcg(0x6b038, 1);
    rcg(0x6f014, 1);
    GCC(0x52008) = 0x3f;
    GCC(0x8c004) = 1;
    GCC(0x6f02c) = 1;
    CHECK(PHY(0x800) == 1 && PHY(0x814) == 0x40);
    REG(0x01c00040) = 0; /* PARF_PHY_CTRL */
    for (unsigned i = 0; i < sizeof(sequence) / sizeof(sequence[0]); i++) {
        PHY(sequence[i].offset) = sequence[i].value;
    }
    while (PHY(0x814) & 0x40) {
        /* Wait for PCS ready with the PIPE gate open. */
    }

    /* Leave USB1 off so GCC will also publish a low power input on reset. */
    power(0xf004, 1);
    rcg(0xf020, 0);
    GCC(0xf010) = 1;
    CHECK(!(GCC(0xf010) >> 31) && XHCI_CONFIG == 0);
    XHCI_CONFIG = 8;
    CHECK(XHCI_CONFIG == 8);
    GCC(0xf000) = 1; /* USB30_PRIM_BCR */
    GCC(0xf000) = 0;
    CHECK(XHCI_CONFIG == 0);
    XHCI_CONFIG = 4;
    CHECK(XHCI_CONFIG == 4);
    power(0xf004, 0);
    power(0xf004, 1);
    CHECK(XHCI_CONFIG == 0);
    XHCI_CONFIG = 2;
    CHECK(XHCI_CONFIG == 2);

    if (++BOOTS == 1) {
        WDT(16) = 3;
        WDT(20) = 7;
        WDT(8) = 1;
        for (;;) {
            __asm__ volatile("wfi");
        }
    }
off:
    __asm__ volatile("ldr x0, =0x84000008\n smc #0" ::: "x0", "memory");
}
