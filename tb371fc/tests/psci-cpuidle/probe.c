/* SPDX-License-Identifier: GPL-2.0-or-later */
#include <stdint.h>
typedef uint64_t u64;
typedef uint32_t u32;
#define CONTROL ((volatile u64 *)0x80200000UL)
#define BOX_BASE 0x80210000UL
#define MAGIC 0x5053434950524f42UL
#define TIMER_INTID 30
struct box {
    u64 magic, cpu, boot_el, request, done;
    u64 fid, arg0, arg1, arg2, timer_ticks;
    u64 phase, result, before, after, timer_status, pending, fatal;
    u64 preservation, frequency, reserved[13];
};
_Static_assert(sizeof(struct box) == 256, "mailbox ABI");
struct reply { u64 result, preservation; };
extern struct reply psci_call(u64, u64, u64, u64);
extern void secondary_entry(void), resume_unexpected(void);
static void barrier(void) { __asm__ volatile("dsb sy; isb" ::: "memory"); }
static u64 current_cpu(void) {
    u64 n; __asm__ volatile("mrs %0, tpidr_el0" : "=r"(n)); return n;
}
static volatile struct box *box(void) {
    return (volatile struct box *)(BOX_BASE + current_cpu() * 0x1000);
}
static volatile u32 *redist(u64 id, u64 off) {
    return (volatile u32 *)(0x17a60000UL + id * 0x20000 + off);
}
void probe_fatal(u64 reason) {
    box()->fatal = reason; barrier();
    for (;;) { __asm__ volatile("yield"); }
}
static u64 counter(void) {
    u64 n; __asm__ volatile("mrs %0, cntpct_el0" : "=r"(n)); return n;
}
static void timer_off(void) {
    __asm__ volatile("msr cntp_ctl_el0, xzr; isb" ::: "memory");
    *redist(current_cpu(), 0x10280) = 1U << TIMER_INTID;
    barrier();
}
static void gic_setup(u64 id) {
    if (!id) {
        *(volatile u32 *)0x17a00000UL = 0x12; /* ARE_NS, EnableGrp1NS */
        barrier(); CONTROL[9] = 1; barrier();
    } else {
        while (!CONTROL[9]) { __asm__ volatile("yield"); }
    }
    *redist(id, 0x14) &= ~2U;
    unsigned remaining = 1000000;
    while (*redist(id, 0x14) & 4U) {
        if (!--remaining) { probe_fatal(0x401); }
    }
    *redist(id, 0x10080) = ~0U; /* all private interrupts Group 1 */
    *(volatile uint8_t *)(0x17a60000UL + id * 0x20000 +
                         0x10400 + TIMER_INTID) = 0x80;
    *redist(id, 0x10100) = 1U << TIMER_INTID;
    __asm__ volatile("msr icc_sre_el2, %0; isb; msr icc_sre_el1, %1; isb;"
                     "msr icc_pmr_el1, %2; msr icc_igrpen1_el1, %1; isb"
                     :: "r"(9UL), "r"(1UL), "r"(255UL) : "memory");
    timer_off();
}
void probe_main(u64 id) {
    volatile struct box *r = box();
    volatile u64 *words = (volatile u64 *)r;
    for (unsigned i = 0; i < 32; i++) { words[i] = 0; }
    r->cpu = id;
    __asm__ volatile("mrs %0, CurrentEL" : "=r"(r->boot_el));
    __asm__ volatile("mrs %0, cntfrq_el0" : "=r"(r->frequency));
    if (id >= 8 || r->boot_el != 8) { probe_fatal(0x400); }
    if (!id) {
        for (unsigned i = 1; i < 8; i++) {
            CONTROL[i] = psci_call(0xc4000003, (u64)i << 8,
                                  (u64)secondary_entry, i).result;
        }
        barrier(); CONTROL[0] = 1; barrier();
    }
    gic_setup(id);
    r->magic = MAGIC; barrier();
    u64 previous = 0;
    for (;;) {
        u64 request = r->request;
        if (!request || request == previous) {
            __asm__ volatile("yield"); continue;
        }
        previous = request;
        timer_off();
        r->phase = 0; r->fatal = 0; r->result = 0; r->preservation = 0;
        r->before = counter();
        if (r->timer_ticks) {
            u64 deadline = r->before + r->timer_ticks;
            __asm__ volatile("msr cntp_cval_el0, %0; msr cntp_ctl_el0, %1; isb"
                             :: "r"(deadline), "r"(1UL) : "memory");
        }
        r->phase = 1; barrier();
        struct reply result = psci_call(r->fid, r->arg0,
                             r->arg1 ? r->arg1 : (u64)resume_unexpected, r->arg2);
        r->after = counter();
        __asm__ volatile("mrs %0, cntp_ctl_el0" : "=r"(r->timer_status));
        r->pending = *redist(id, 0x10200);
        r->result = result.result; r->preservation = result.preservation;
        timer_off();
        r->phase = 2; barrier(); r->done = request; barrier();
    }
}
