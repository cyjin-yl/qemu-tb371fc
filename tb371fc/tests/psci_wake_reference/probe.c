/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Real SMC/TCG probe: no userspace emulation and no mocked PSCI result. */
typedef unsigned long u64;
typedef unsigned int u32;
#define MMIO32(a) (*(volatile u32 *)(u64)(a))
#define GICD 0x17a00000UL
#define GICR 0x17a60000UL
#define GICR_SGI (GICR + 0x10000UL)
#ifndef EXTENDED
#define EXTENDED 0
#endif
#ifndef SCM_PROVIDER
#define SCM_PROVIDER 0
#endif
static u64 call(u64 fn, u64 state)
{
    register u64 x0 __asm__("x0") = fn;
    register u64 x1 __asm__("x1") = state;
    register u64 x2 __asm__("x2") = 0x80080000;
    register u64 x3 __asm__("x3") = 0;
    __asm__ volatile("smc #0" : "+r"(x0), "+r"(x1), "+r"(x2), "+r"(x3)
                     : : "memory", "x4", "x5", "x6", "x7", "x8", "x9",
                         "x10", "x11", "x12", "x13", "x14", "x15",
                         "x16", "x17");
    return x0;
}
static u64 scm_available(u64 query, u64 *available)
{
    register u64 x0 __asm__("x0") = 0xc2000601;
    register u64 x1 __asm__("x1") = 1;
    register u64 x2 __asm__("x2") = query;
    register u64 x3 __asm__("x3") = 0;
    __asm__ volatile("smc #0" : "+r"(x0), "+r"(x1), "+r"(x2), "+r"(x3)
                     : : "memory", "x4", "x5", "x6", "x7", "x8", "x9",
                         "x10", "x11", "x12", "x13", "x14", "x15",
                         "x16", "x17");
    *available = x1;
    return x0;
}
static void text(const char *s)
{
    register u64 x0 __asm__("x0") = 4;
    register const char *x1 __asm__("x1") = s;
    __asm__ volatile("hlt #0xf000" : "+r"(x0), "+r"(x1) : : "memory");
}
__attribute__((noreturn)) static void finish(u64 code)
{
    u64 args[2] = {0x20026, code};
    register u64 x0 __asm__("x0") = 0x20;
    register u64 *x1 __asm__("x1") = args;
    __asm__ volatile("hlt #0xf000" : "+r"(x0), "+r"(x1) : : "memory");
    for (;;) __asm__ volatile("wfi");
}
static void check(int ok, u64 code) { if (!ok) finish(code); }
static u64 counter(void)
{
    u64 v;
    __asm__ volatile("mrs %0, cntpct_el0" : "=r"(v));
    return v;
}
static u64 frequency(void)
{
    u64 v;
    __asm__ volatile("mrs %0, cntfrq_el0" : "=r"(v));
    return v;
}
static u64 timer_status(int hyp)
{
    u64 v;
    if (hyp) __asm__ volatile("mrs %0, cnthp_ctl_el2" : "=r"(v));
    else __asm__ volatile("mrs %0, cntp_ctl_el0" : "=r"(v));
    return v;
}
static void timer_start(int hyp)
{
    u64 v = frequency() / 1000;
    if (hyp) __asm__ volatile("msr cnthp_tval_el2, %0" : : "r"(v) : "memory");
    else __asm__ volatile("msr cntp_tval_el0, %0" : : "r"(v) : "memory");
    v = 1;
    if (hyp) __asm__ volatile("msr cnthp_ctl_el2, %0\nisb" : : "r"(v) : "memory");
    else __asm__ volatile("msr cntp_ctl_el0, %0\nisb" : : "r"(v) : "memory");
}
static void timer_stop(int hyp)
{
    u64 v = 0;
    if (hyp) __asm__ volatile("msr cnthp_ctl_el2, %0\nisb" : : "r"(v) : "memory");
    else __asm__ volatile("msr cntp_ctl_el0, %0\nisb" : : "r"(v) : "memory");
}
static void group1(u64 enabled)
{
    __asm__ volatile("msr icc_igrpen1_el1, %0\ndsb sy\nisb"
                     : : "r"(enabled) : "memory");
}
static u64 group1_enabled(void)
{
    u64 v;
    __asm__ volatile("mrs %0, icc_igrpen1_el1" : "=r"(v));
    return v;
}
static void timer_init(void)
{
    u64 el, hcr, v;
    __asm__ volatile("mrs %0, CurrentEL" : "=r"(el));
    check(el == 8, 80);
    __asm__ volatile("mrs %0, hcr_el2" : "=r"(hcr));
    hcr |= 1UL << 4;
    __asm__ volatile("msr hcr_el2, %0" : : "r"(hcr) : "memory");
    v = 15;
    __asm__ volatile("msr icc_sre_el2, %0\nisb" : : "r"(v) : "memory");
    v = 7;
    __asm__ volatile("msr icc_sre_el1, %0\nisb" : : "r"(v) : "memory");
    MMIO32(GICD) = 0x12;
    MMIO32(GICR + 0x14) &= ~(1U << 1);
    __asm__ volatile("dsb sy\nisb" : : : "memory");
    check(!(MMIO32(GICR + 0x14) & 4), 81);
    MMIO32(GICR_SGI + 0x80) = ~0U;
    MMIO32(GICR_SGI + 0x100) = (1U << 30) | (1U << 26);
    v = 255;
    __asm__ volatile("msr icc_pmr_el1, %0" : : "r"(v) : "memory");
    group1(1);
}
static void acknowledge(int hyp, u64 code)
{
    u64 iar;
    __asm__ volatile("mrs %0, icc_iar1_el1" : "=r"(iar));
    check(iar == (hyp ? 26U : 30U), code);
    timer_stop(hyp);
    __asm__ volatile("msr icc_eoir1_el1, %0\nisb" : : "r"(iar) : "memory");
}
static void powerdown_with_sleeping_gic(void)
{
    const u64 states[2] = {0x40000004, 0x4100c244};
    const u64 functions[2] = {0x84000001, 0xc4000001};
    group1(0);
    MMIO32(GICR + 0x14) |= 2;
    __asm__ volatile("dsb sy\nisb" : : : "memory");
    check(MMIO32(GICR + 0x14) == 6 && group1_enabled() == 0, 82);
    timer_start(0);
    u64 start = counter();
    while (!(timer_status(0) & 4) && counter() - start < frequency())
        __asm__ volatile("yield");
    check(timer_status(0) & 4, 83);
    check(MMIO32(GICR_SGI + 0x200) & (1U << 30), 84);
    text("GIC_SLEEP_PENDING: Group1 disabled, WAKER asleep, timer PPI pending\n");
    for (unsigned i = 0; i < 2; ++i) {
        for (unsigned j = 0; j < 2; ++j) {
            check((u32)call(functions[i], states[j]) ==
                  (EXTENDED ? 0U : 0xfffffffeU), 20 + i*8 + j);
            check(MMIO32(GICR + 0x14) == 6 && group1_enabled() == 0, 40+i*8+j);
            check(MMIO32(GICR_SGI + 0x200) & (1U << 30), 60+i*8+j);
        }
    }
    text(EXTENDED ?
         "RETAINED_WAKE: four real SMC calls, closed GIC and pending preserved\n" :
         "POWERDOWN_REFUSED: default policy preserves GIC state and pending\n");
    MMIO32(GICR + 0x14) &= ~2U;
    __asm__ volatile("dsb sy\nisb" : : : "memory");
    check(MMIO32(GICR + 0x14) == 0, 85);
    group1(1);
    acknowledge(0, 86);
}
static void standby(u64 fn, int hyp, u64 code)
{
    timer_start(hyp);
    check(call(fn, EXTENDED ? 0x40000004 : 0) == 0, code);
    check(timer_status(hyp) & 4, code+1);
    acknowledge(hyp, code+2);
}
void probe_main(void)
{
    const u64 not_supported = (u64)-1;
    u64 available;
    check(call(0x8400000a, 0x84000001) == (EXTENDED ? 2 : 0), 1);
    check(call(0x8400000a, 0xc4000001) == (EXTENDED ? 2 : 0), 2);
    check(call(0x8400000f, 0) == (EXTENDED ? 0 : not_supported), 3);
    check(call(0x8400000f, 1) == not_supported, 4);
    check((u32)call(0xc4000001, 0xb0000000) == 0xfffffffeU, 5);
    if (SCM_PROVIDER) {
        check(scm_available(0x82000601, &available) == 0 && available == 1, 6);
        check(scm_available(0x02001005, &available) == 0 && available == 0, 7);
        check(scm_available(0x02001006, &available) == 0 && available == 0, 8);
    } else {
        check(scm_available(0x82000601, &available) == not_supported, 9);
    }
    timer_init();
    powerdown_with_sleeping_gic();
    standby(0xc4000001, 0, 90);
    standby(0xc4000001, 1, 94);
    standby(0x84000001, 1, 98);
    text("STANDBY_WAKE: physical and hyp timer IRQ delivery PASS\n");
    text("PSCI_SLEEP_CONTRACT_PASS\n");
    finish(0);
}
