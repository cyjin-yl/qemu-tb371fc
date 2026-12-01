/* SPDX-License-Identifier: GPL-2.0-or-later */
/* All peripheral accesses and IRQ handling are real guest instructions. */
#include <stdint.h>
typedef uint64_t u64;
typedef uint32_t u32;
#define BOX ((volatile struct box *)0x80210000UL)
#define MAGIC 0x5350434f4d495251UL
#define INTID 384U /* Kona DT SPI 352 plus the architectural SPI base 32. */
#define GICD 0x17a00000UL
#define GICR 0x17a60000UL
#define STATUS 0x0188101cUL
#define CLEAR 0x01881024UL
enum { READ = 1, WRITE, ARM, SNAPSHOT, DISARM };
struct box {
    u64 magic, boot_el, boots, request, done, op, address, value;
    u64 width, result, faults, esr, far, elr, access_active, fatal;
    u64 irq_count, irq_iar, irq_status_before, irq_status_after, irq_clear;
    u64 group, gic_pending, gic_active, phase, arg, reads, writes;
    u64 counter, target_intid, irq_elr, reserved;
};
_Static_assert(sizeof(struct box) == 256, "mailbox ABI");
extern u64 access_read(u64 address, u64 width);
extern void access_write(u64 address, u64 value, u64 width);
extern void access_begin(void), access_end(void);
static void barrier(void) { __asm__ volatile("dsb sy; isb" ::: "memory"); }
static u32 read32(u64 addr) { return *(volatile u32 *)addr; }
static void write32(u64 addr, u32 value) { *(volatile u32 *)addr = value; }
static void group_set(u64 value) {
    __asm__ volatile("msr icc_igrpen1_el1, %0; isb" :: "r"(value) : "memory");
}
static void snapshot(void) {
    __asm__ volatile("mrs %0, icc_igrpen1_el1" : "=r"(BOX->group));
    __asm__ volatile("mrs %0, cntpct_el0" : "=r"(BOX->counter));
    BOX->gic_pending = read32(GICD + 0x200 + 4 * (INTID / 32));
    BOX->gic_active = read32(GICD + 0x300 + 4 * (INTID / 32));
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
    return pc + 4; /* Skip exactly the recorded faulting normal load/store. */
}
void probe_irq(u64 pc) {
    u64 iar;
    __asm__ volatile("mrs %0, icc_iar1_el1" : "=r"(iar));
    BOX->irq_iar = iar; BOX->irq_elr = pc;
    if (iar != INTID) { probe_fatal(0x302); }
    BOX->irq_status_before = read32(STATUS);
    write32(CLEAR, BOX->irq_clear);
    barrier();
    BOX->irq_status_after = read32(STATUS);
    /* One controlled handler invocation per ARM command, including a level
     * still asserted by another latched bit. The DT requests rising edges. */
    group_set(0);
    __asm__ volatile("msr icc_eoir1_el1, %0; isb" :: "r"(iar) : "memory");
    barrier(); BOX->irq_count++; barrier();
}
static void gic_setup(void) {
    __asm__ volatile("msr icc_sre_el2, %0; isb; msr icc_sre_el1, %1; isb"
                     :: "r"(9UL), "r"(1UL) : "memory");
    group_set(0);
    write32(GICD, 0x12); /* ARE_NS and Group1NS */
    write32(GICR + 0x14, read32(GICR + 0x14) & ~2U);
    unsigned limit = 1000000;
    while (read32(GICR + 0x14) & 4U) {
        if (!--limit) { probe_fatal(0x303); }
    }
    write32(GICD + 0x180 + 4 * (INTID / 32), 1U << (INTID % 32));
    write32(GICD + 0x80 + 4 * (INTID / 32), 1U << (INTID % 32));
    write32(GICD + 0xc00 + 4 * (INTID / 16), 2U << (2 * (INTID % 16)));
    *(volatile uint8_t *)(GICD + 0x400 + INTID) = 0x80;
    *(volatile u64 *)(GICD + 0x6000 + 8 * INTID) = 0;
    write32(GICD + 0x280 + 4 * (INTID / 32), 1U << (INTID % 32));
    write32(GICD + 0x100 + 4 * (INTID / 32), 1U << (INTID % 32));
    __asm__ volatile("msr icc_sre_el2, %0; isb; msr icc_sre_el1, %1; isb;"
                     "msr icc_pmr_el1, %2; msr icc_ctlr_el1, xzr; isb"
                     :: "r"(9UL), "r"(1UL), "r"(255UL) : "memory");
    barrier();
    __asm__ volatile("msr daifclr, #2; isb" ::: "memory");
}
void probe_main(void) {
    u64 boots = BOX->boots + 1;
    for (unsigned i = 0; i < 32; i++) { ((volatile u64 *)BOX)[i] = 0; }
    BOX->boots = boots;
    __asm__ volatile("mrs %0, CurrentEL" : "=r"(BOX->boot_el));
    if (BOX->boot_el != 8) { probe_fatal(0x300); }
    BOX->target_intid = INTID;
    gic_setup();
    BOX->magic = MAGIC; barrier();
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
                BOX->result = access_read(BOX->address, BOX->width);
                BOX->reads++;
            } else {
                access_write(BOX->address, BOX->value, BOX->width);
                BOX->writes++;
            }
            barrier(); BOX->access_active = 0;
        } else if (BOX->op == ARM) {
            BOX->irq_clear = BOX->value; barrier(); group_set(1);
        } else if (BOX->op == DISARM) {
            group_set(0);
        } else if (BOX->op != SNAPSHOT) {
            probe_fatal(0x305);
        }
        snapshot(); BOX->phase = 2; barrier();
        BOX->done = request; barrier();
    }
}
