/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Normal guest operations only. The host writes commands to mailbox RAM. */
#include <stdint.h>
typedef uint64_t u64;
typedef uint32_t u32;
#define CONTROL ((volatile u64 *)0x80200000UL)
#define BOX_BASE 0x80210000UL
#define MAGIC 0x5053434957414b45UL
#define SGI 1U
#define SGI_BIT (1U << SGI)
#define TARGET 7UL
enum { SLEEP = 1, SEND, AFFINITY, OFF, ON };
struct box {
    u64 magic, cpu, boot_el, request, done, op, arg, fid;
    u64 phase, result, preservation, waker_before, waker_after;
    u64 group_before, group_after, pending_before, pending_after;
    u64 iar, pending_eoi, active_eoi, boots, context, affinity;
    u64 sends, fatal, frequency, bootstrap, boot_pending, timing;
    u64 sgi_value, return_pc, reserved;
};
_Static_assert(sizeof(struct box) == 256, "mailbox ABI");
struct reply { u64 result, preservation; };
extern struct reply psci_call(u64, u64, u64, u64);
extern void secondary_entry(void), resume_unexpected(void), psci_return(void);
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
static u64 group(void) {
    u64 n; __asm__ volatile("mrs %0, icc_igrpen1_el1" : "=r"(n)); return n;
}
static void group_set(u64 value) {
    __asm__ volatile("msr icc_igrpen1_el1, %0; isb" :: "r"(value) : "memory");
}
static void waker_set(u64 id, int asleep) {
    volatile u32 *w = redist(id, 0x14);
    *w = asleep ? (*w | 2U) : (*w & ~2U);
    barrier();
    unsigned limit = 1000000;
    while (!!(*w & 4U) != !!asleep) {
        if (!--limit) { probe_fatal(0x402); }
    }
}
static void gic_setup(u64 id) {
    if (!id) {
        *(volatile u32 *)0x17a00000UL = 0x12; /* ARE_NS, EnableGrp1NS */
        barrier(); CONTROL[0] = 1; barrier();
    } else {
        while (!CONTROL[0]) { __asm__ volatile("yield"); }
    }
    waker_set(id, 0);
    *redist(id, 0x10180) = ~0U;
    *redist(id, 0x10080) = ~0U;
    *redist(id, 0x10280) = SGI_BIT;
    *(volatile uint8_t *)(0x17a60000UL + id * 0x20000 + 0x10400 + SGI) = 0x80;
    *redist(id, 0x10100) = SGI_BIT;
    __asm__ volatile("msr icc_sre_el2, %0; isb; msr icc_sre_el1, %1; isb;"
                     "msr icc_pmr_el1, %2; msr icc_ctlr_el1, xzr; isb"
                     :: "r"(9UL), "r"(1UL), "r"(255UL) : "memory");
    group_set(1);
    barrier();
}
static void quiesce(volatile struct box *r, u64 id) {
    group_set(0);
    barrier();
    waker_set(id, 1);
    r->waker_before = *redist(id, 0x14);
    r->group_before = group();
    r->phase = 1;
    barrier();
}
static void suspend(volatile struct box *r, u64 id) {
    quiesce(r, id);
    if (r->timing) {
        /* Already-pending is established by an actual SGI from CPU0. */
        while (!(*redist(id, 0x10200) & SGI_BIT)) { __asm__ volatile("yield"); }
    }
    r->pending_before = *redist(id, 0x10200);
    r->phase = 2;
    barrier();
    struct reply reply = psci_call(r->fid, r->arg,
                                  (u64)resume_unexpected, 0x123456789abcdef0UL);
    r->result = reply.result;
    r->preservation = reply.preservation;
    r->pending_after = *redist(id, 0x10200);
    r->waker_after = *redist(id, 0x14);
    r->group_after = group();
    r->phase = 3;
    barrier();
    /* Only guest code restores the interface and acknowledges the SGI. */
    waker_set(id, 0);
    group_set(1);
    barrier();
    u64 iar;
    __asm__ volatile("mrs %0, icc_iar1_el1" : "=r"(iar));
    r->iar = iar;
    __asm__ volatile("msr icc_eoir1_el1, %0; isb" :: "r"(iar) : "memory");
    barrier();
    r->pending_eoi = *redist(id, 0x10200);
    r->active_eoi = *redist(id, 0x10300);
}
void probe_main(u64 id) {
    volatile struct box *r = box();
    volatile u64 *words = (volatile u64 *)r;
    u64 boots = r->boots + 1;
    for (unsigned i = 0; i < 32; i++) { words[i] = 0; }
    r->cpu = id; r->context = id; r->boots = boots;
    r->return_pc = (u64)psci_return;
    __asm__ volatile("mrs %0, CurrentEL" : "=r"(r->boot_el));
    __asm__ volatile("mrs %0, cntfrq_el0" : "=r"(r->frequency));
    if ((id != 0 && id != TARGET) || r->boot_el != 8) { probe_fatal(0x400); }
    r->boot_pending = *redist(id, 0x10200);
    gic_setup(id);
    if (!id) {
        r->bootstrap = psci_call(0xc4000003, TARGET << 8,
                                (u64)secondary_entry, TARGET).result;
    }
    r->magic = MAGIC;
    barrier();
    u64 previous = 0;
    for (;;) {
        u64 request = r->request;
        if (!request || request == previous) { __asm__ volatile("yield"); continue; }
        previous = request;
        r->phase = 0; r->result = 0; r->preservation = 0;
        if (r->op == SLEEP) {
            if (id != TARGET) { probe_fatal(0x410); }
            suspend(r, id);
        } else if (r->op == SEND) {
            u64 mpidr = r->arg;
            u64 value = ((mpidr >> 32) & 255) << 48 |
                        ((mpidr >> 16) & 255) << 32 |
                        (u64)SGI << 24 | ((mpidr >> 8) & 255) << 16 |
                        1UL << (mpidr & 255);
            r->sgi_value = value;
            __asm__ volatile("dsb sy; msr icc_sgi1r_el1, %0; isb"
                             :: "r"(value) : "memory");
            r->sends++;
        } else if (r->op == AFFINITY) {
            r->affinity = psci_call(0xc4000004, TARGET << 8, 0, 0).result;
            r->result = r->affinity;
        } else if (r->op == OFF) {
            quiesce(r, id);
            r->phase = 2; barrier();
            psci_call(0x84000002, 0, 0, 0);
            probe_fatal(0x601);
        } else if (r->op == ON) {
            r->result = psci_call(0xc4000003, TARGET << 8,
                                 (u64)secondary_entry, TARGET).result;
        } else {
            probe_fatal(0x403);
        }
        r->phase = 4; barrier(); r->done = request; barrier();
    }
}
