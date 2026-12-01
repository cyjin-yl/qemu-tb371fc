/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Independent guest: shared FIFO memory and real GIC state, no remote peer. */
#include <stdint.h>
typedef uint64_t u64;
typedef uint32_t u32;
#define BOX ((volatile struct box *)0x80210000UL)
#define MAGIC 0x474c494e4b4e4f50UL
#define GICD 0x17a00000UL
#define GICR 0x17a60000UL
#define FIRST_INTID 380U /* Kona QSEE SPI 348/349 plus 32. */
#define IRQ_BITS 0x30000000U
#define SEND 0x0188501cUL
#define CFG_BYTES 0x1018UL
#define FIFO_BYTES 0x800UL
#define VERSION_WORD 0x0000000100010000UL
enum { READ = 1, WRITE, SNAPSHOT, INIT_CFG, POST_VERSION, IAR };
struct box {
    u64 magic, boot_el, boots, request, done, op, address, value;
    u64 width, result, faults, esr, far, elr, access_active, fatal;
    u64 irq_count, irq_iar, group, gic_pending, gic_active, phase;
    u64 counter, reads, writes, cfg_pa, tx_tail, tx_head, tx_size;
    u64 rx_tail, rx_head, rx_size, tx_word, tx_other_nonzero;
    u64 rx_nonzero, guard_bad, gic_enabled, gic_group, pmr, gic_control;
    u64 reserved[24];
};
_Static_assert(sizeof(struct box) == 512, "mailbox ABI");
extern u64 access_read(u64 address, u64 width);
extern void access_write(u64 address, u64 value, u64 width);
extern void access_begin(void), access_end(void);
static void barrier(void) { __asm__ volatile("dsb sy; isb" ::: "memory"); }
static u32 read32(u64 addr) { return *(volatile u32 *)addr; }
static void write32(u64 addr, u32 value) { *(volatile u32 *)addr = value; }
static void group_set(u64 value) {
    __asm__ volatile("msr icc_igrpen1_el1, %0; isb" :: "r"(value) : "memory");
}
void probe_fatal(u64 reason) {
    BOX->fatal = reason; barrier();
    for (;;) { __asm__ volatile("yield"); }
}
u64 probe_sync(u64 esr, u64 far, u64 pc) {
    if (!BOX->access_active || pc < (u64)access_begin ||
        pc >= (u64)access_end || far != BOX->address ||
        (esr >> 26) != 0x25 || (esr & 63) != 0x10) {
        BOX->esr = esr; BOX->far = far; BOX->elr = pc;
        probe_fatal(0x301);
    }
    BOX->faults++; BOX->esr = esr; BOX->far = far; BOX->elr = pc;
    return pc + 4;
}
void probe_irq(u64 pc) {
    u64 iar;
    (void)pc;
    __asm__ volatile("mrs %0, icc_iar1_el1" : "=r"(iar));
    BOX->irq_iar = iar; BOX->irq_count++;
    group_set(0);
    if (iar < 1020) {
        __asm__ volatile("msr icc_eoir1_el1, %0; isb" :: "r"(iar) : "memory");
    }
    probe_fatal(0x302); /* No SPU is present to produce an inbound interrupt. */
}
static void inspect_cfg(void) {
    if (!BOX->cfg_pa) { return; }
    volatile u32 *cfg = (volatile u32 *)BOX->cfg_pa;
    volatile uint8_t *bytes = (volatile uint8_t *)BOX->cfg_pa;
    BOX->tx_tail = cfg[0]; BOX->tx_head = cfg[1]; BOX->tx_size = cfg[2];
    BOX->rx_tail = cfg[3]; BOX->rx_head = cfg[4]; BOX->rx_size = cfg[5];
    BOX->tx_word = *(volatile u64 *)(BOX->cfg_pa + 24);
    u64 tx_other = 0, rx = 0, guard = 0;
    for (unsigned i = 8; i < FIFO_BYTES; i++) { tx_other += bytes[24 + i] != 0; }
    for (unsigned i = 0; i < FIFO_BYTES; i++) { rx += bytes[24 + FIFO_BYTES + i] != 0; }
    for (unsigned i = 0; i < 64; i++) {
        guard += bytes[(int)i - 64] != 0xa5;
        guard += bytes[CFG_BYTES + i] != 0x5a;
    }
    BOX->tx_other_nonzero = tx_other; BOX->rx_nonzero = rx;
    BOX->guard_bad = guard;
}
static void snapshot(void) {
    __asm__ volatile("mrs %0, icc_igrpen1_el1" : "=r"(BOX->group));
    __asm__ volatile("mrs %0, cntpct_el0" : "=r"(BOX->counter));
    __asm__ volatile("mrs %0, icc_pmr_el1" : "=r"(BOX->pmr));
    BOX->gic_pending = read32(GICD + 0x200 + 4 * (FIRST_INTID / 32));
    BOX->gic_active = read32(GICD + 0x300 + 4 * (FIRST_INTID / 32));
    BOX->gic_enabled = read32(GICD + 0x100 + 4 * (FIRST_INTID / 32));
    BOX->gic_group = read32(GICD + 0x80 + 4 * (FIRST_INTID / 32));
    BOX->gic_control = read32(GICD);
    inspect_cfg();
}
static void init_cfg(u64 address) {
    if ((address & 7) || address < 0x80800040UL ||
        address + CFG_BYTES + 64 > 0x81000000UL) { probe_fatal(0x306); }
    volatile uint8_t *p = (volatile uint8_t *)address;
    for (unsigned i = 0; i < CFG_BYTES; i++) { p[i] = 0; }
    for (unsigned i = 0; i < 64; i++) {
        p[(int)i - 64] = 0xa5; p[CFG_BYTES + i] = 0x5a;
    }
    volatile u32 *cfg = (volatile u32 *)address;
    cfg[2] = FIFO_BYTES; cfg[5] = FIFO_BYTES;
    BOX->cfg_pa = address; barrier();
}
static void post_version(void) {
    if (!BOX->cfg_pa) { probe_fatal(0x307); }
    *(volatile u64 *)(BOX->cfg_pa + 24) = VERSION_WORD;
    barrier();
    ((volatile u32 *)BOX->cfg_pa)[1] = 8;
    barrier();
    write32(SEND, 1); /* DT mailbox channel 0: BIT(0), no remote completion. */
    barrier();
}
static void gic_setup(void) {
    __asm__ volatile("msr icc_sre_el2, %0; isb; msr icc_sre_el1, %1; isb"
                     :: "r"(9UL), "r"(1UL) : "memory");
    group_set(0); write32(GICD, 0x12);
    write32(GICR + 0x14, read32(GICR + 0x14) & ~2U);
    unsigned limit = 1000000;
    while (read32(GICR + 0x14) & 4U) {
        if (!--limit) { probe_fatal(0x303); }
    }
    write32(GICD + 0x180 + 4 * (FIRST_INTID / 32), IRQ_BITS);
    write32(GICD + 0x80 + 4 * (FIRST_INTID / 32), IRQ_BITS);
    write32(GICD + 0xc00 + 4 * (FIRST_INTID / 16), 0); /* Level high, DT. */
    for (unsigned id = FIRST_INTID; id < FIRST_INTID + 2; id++) {
        *(volatile uint8_t *)(GICD + 0x400 + id) = 0x80;
        *(volatile u64 *)(GICD + 0x6000 + 8 * id) = 0;
    }
    write32(GICD + 0x280 + 4 * (FIRST_INTID / 32), IRQ_BITS);
    write32(GICD + 0x100 + 4 * (FIRST_INTID / 32), IRQ_BITS);
    /* 0xf0 is exact with 4-8 priority bits; IRQ priority 0x80 stays unmasked. */
    __asm__ volatile("msr icc_pmr_el1, %0; msr icc_ctlr_el1, xzr; isb"
                     :: "r"(0xf0UL) : "memory");
    group_set(1); barrier();
    __asm__ volatile("msr daifclr, #2; isb" ::: "memory");
}
void probe_main(void) {
    u64 boots = BOX->boots + 1;
    for (unsigned i = 0; i < 64; i++) { ((volatile u64 *)BOX)[i] = 0; }
    BOX->boots = boots;
    __asm__ volatile("mrs %0, CurrentEL" : "=r"(BOX->boot_el));
    if (BOX->boot_el != 8) { probe_fatal(0x300); }
    gic_setup(); BOX->magic = MAGIC; barrier();
    u64 previous = 0;
    for (;;) {
        u64 request = BOX->request;
        if (!request || request == previous) { __asm__ volatile("yield"); continue; }
        previous = request;
        BOX->phase = 1; BOX->result = 0; BOX->faults = 0;
        BOX->esr = BOX->far = BOX->elr = 0;
        if (BOX->op == READ || BOX->op == WRITE) {
            if (BOX->width != 1 && BOX->width != 2 &&
                BOX->width != 4 && BOX->width != 8) { probe_fatal(0x304); }
            BOX->access_active = 1; barrier();
            if (BOX->op == READ) {
                BOX->result = access_read(BOX->address, BOX->width); BOX->reads++;
            } else {
                access_write(BOX->address, BOX->value, BOX->width); BOX->writes++;
            }
            barrier(); BOX->access_active = 0;
        } else if (BOX->op == INIT_CFG) {
            init_cfg(BOX->address);
        } else if (BOX->op == POST_VERSION) {
            post_version();
        } else if (BOX->op == IAR) {
            __asm__ volatile("mrs %0, icc_iar1_el1" : "=r"(BOX->result));
        } else if (BOX->op != SNAPSHOT) {
            probe_fatal(0x305);
        }
        snapshot(); BOX->phase = 2; barrier(); BOX->done = request; barrier();
    }
}
