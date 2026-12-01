/* SPDX-License-Identifier: GPL-2.0-or-later */
#include <stdint.h>
typedef uint64_t u64;
typedef uint32_t u32;
#define CONTROL ((volatile u64 *)0x80200000UL)
#define BOX_BASE 0x80210000UL
#define MAGIC 0x5053434950524f42UL
#define TIMER_INTID 30
#define HYP_INTID 26
#define SGI_INTID 5
#define PRIVATE_MASK ((1U << TIMER_INTID) | (1U << HYP_INTID) | (1U << SGI_INTID))
#define SLEEP 1
#define KEEP_SLEEP 2
#define VHE 4
#define BLOCK_PMR 8
#define DISABLE_TIMER 16
#define ACTIVE_TIMER 32
#define DISABLE_DIST 64
#define PRIORITY_FF 128
#define SEND_SGI (~0UL)
#define HCR_RW (1UL << 31)
#define HCR_HOST (HCR_RW | (1UL << 34) | (1UL << 27))
struct box {
    u64 magic, cpu, boot_el, request, done;
    u64 fid, arg0, arg1, arg2, timer_ticks;
    u64 phase, result, before, after, timer_status, pending, fatal;
    u64 preservation, frequency, flags;
    u64 waker_before, group_before, pmr_before, iar_before, iar_after;
    u64 waker_after, group_after, pmr_after, hcr, pending_after, timer_intid;
    u64 priority_before;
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
static volatile uint8_t *priority(u64 id, u64 irq) {
    return (volatile uint8_t *)(0x17a60000UL + id * 0x20000 + 0x10400 + irq);
}
void probe_fatal(u64 reason) {
    box()->fatal = reason; barrier();
    for (;;) { __asm__ volatile("yield"); }
}
static u64 counter(void) {
    u64 n; __asm__ volatile("mrs %0, cntpct_el0" : "=r"(n)); return n;
}
static void timer_off(void) {
    /* Covers both CNTP and its VHE CNTHP alias without changing HCR. */
    __asm__ volatile("msr cntp_ctl_el0, xzr; msr cnthp_ctl_el2, xzr; isb"
                     ::: "memory");
    *redist(current_cpu(), 0x10280) = PRIVATE_MASK;
    barrier();
}
static void waker(u64 id, int asleep) {
    *redist(id, 0x14) = asleep ? 2 : 0;
    unsigned remaining = 1000000;
    while (!!(*redist(id, 0x14) & 4U) != asleep) {
        if (!--remaining) { probe_fatal(0x401); }
    }
    barrier();
}
static void gic_restore(u64 id, u64 irq) {
    waker(id, 0);
    *priority(id, irq) = 0x80;
    __asm__ volatile("msr icc_pmr_el1, %0; msr icc_igrpen1_el1, %1; isb"
                     :: "r"(255UL), "r"(1UL) : "memory");
}
static void gic_setup(u64 id) {
    if (!id) {
        *(volatile u32 *)0x17a00000UL = 0x12; /* ARE_NS, EnableGrp1NS */
        barrier(); CONTROL[9] = 1; barrier();
    } else {
        while (!CONTROL[9]) { __asm__ volatile("yield"); }
    }
    waker(id, 0);
    *redist(id, 0x10080) = ~0U; /* all private interrupts Group 1 */
    *priority(id, TIMER_INTID) = 0x80;
    *priority(id, HYP_INTID) = 0x80;
    *priority(id, SGI_INTID) = 0x80;
    *redist(id, 0x10100) = PRIVATE_MASK;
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
        u64 hcr = r->flags & VHE ? HCR_HOST : HCR_RW;
        __asm__ volatile("msr hcr_el2, %0; isb" :: "r"(hcr) : "memory");
        __asm__ volatile("mrs %0, hcr_el2" : "=r"(r->hcr));
        u64 irq = r->flags & VHE ? HYP_INTID : TIMER_INTID;
        r->timer_intid = irq;
        r->phase = 0; r->fatal = 0; r->result = 0; r->preservation = 0;
        r->before = counter();
        struct reply result = { 0, 0 };
        if (r->fid == SEND_SGI) {
            /* MPIDR Aff1 is the CPU number; Aff0 is zero on this board. */
            u64 sgi = ((u64)SGI_INTID << 24) | (r->arg0 << 16) | 1;
            __asm__ volatile("msr icc_sgi1r_el1, %0; isb" :: "r"(sgi) : "memory");
        } else {
            *redist(id, 0x10100) = PRIVATE_MASK;
            if (r->flags & DISABLE_TIMER) {
                *redist(id, 0x10180) = 1U << irq;
            }
            if (r->flags & ACTIVE_TIMER) {
                *redist(id, 0x10300) = 1U << irq;
            }
            if (r->flags & DISABLE_DIST) {
                *(volatile u32 *)0x17a00000UL &= ~2U;
            }
            *priority(id, irq) = r->flags & PRIORITY_FF ? 0xff : 0x80;
            if (r->flags & SLEEP) {
                __asm__ volatile("msr icc_igrpen1_el1, xzr; isb" ::: "memory");
                waker(id, 1);
            }
            if (r->flags & BLOCK_PMR) {
                __asm__ volatile("msr icc_pmr_el1, xzr; isb" ::: "memory");
            }
            if (r->timer_ticks) {
                u64 deadline = r->before + r->timer_ticks;
                __asm__ volatile("msr cntp_cval_el0, %0; msr cntp_ctl_el0, %1; isb"
                                 :: "r"(deadline), "r"(1UL) : "memory");
            }
            r->phase = 1; barrier();
            result = psci_call(r->fid, r->arg0,
                             r->arg1 ? r->arg1 : (u64)resume_unexpected, r->arg2);
        }
        r->after = counter();
        __asm__ volatile("mrs %0, cntp_ctl_el0" : "=r"(r->timer_status));
        r->pending = *redist(id, 0x10200);
        r->waker_before = *redist(id, 0x14);
        __asm__ volatile("mrs %0, icc_igrpen1_el1" : "=r"(r->group_before));
        __asm__ volatile("mrs %0, icc_pmr_el1" : "=r"(r->pmr_before));
        r->priority_before = *priority(id, irq);
        __asm__ volatile("mrs %0, icc_iar1_el1" : "=r"(r->iar_before));
        r->iar_after = r->iar_before;
        if ((r->flags & SLEEP) && !(r->flags & KEEP_SLEEP)) {
            /* Guest software, not the model, completes the CPU_PM_EXIT steps. */
            gic_restore(id, irq);
            __asm__ volatile("mrs %0, icc_iar1_el1" : "=r"(r->iar_after));
        }
        r->result = result.result; r->preservation = result.preservation;
        timer_off();
        if (r->iar_after < 1020) {
            __asm__ volatile("msr icc_eoir1_el1, %0; isb"
                             :: "r"(r->iar_after) : "memory");
        }
        r->waker_after = *redist(id, 0x14);
        __asm__ volatile("mrs %0, icc_igrpen1_el1" : "=r"(r->group_after));
        __asm__ volatile("mrs %0, icc_pmr_el1" : "=r"(r->pmr_after));
        r->pending_after = *redist(id, 0x10200);
        r->phase = 2; barrier(); r->done = request; barrier();
    }
}
