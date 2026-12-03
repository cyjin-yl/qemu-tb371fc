/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Freestanding AArch64 Linux EL0 probe. It prints one JSON line holding
 * AT_HWCAP/AT_HWCAP2, the ID registers Linux emulates for EL0 MRS, and
 * a counter-rate sample: two CNTVCT_EL0 reads ~200 ms apart, each taken
 * between two CLOCK_MONOTONIC reads whose midpoint stands for its time. The same binary runs on the tablet and
 * under qemu-aarch64, so both observations come from identical code.
 */
typedef unsigned long u64;
#define R(name) ({ u64 v; __asm__ volatile("isb\n mrs %0, " #name : "=r"(v) :: "memory"); v; })
static char out[2048];
static int n;

static void s(const char *t)
{
    while (*t) {
        out[n++] = *t++;
    }
}

static void kv(const char *k, u64 v)
{
    s("\"");
    s(k);
    s("\":\"0x");
    for (int i = 60; i >= 0; i -= 4) {
        out[n++] = "0123456789abcdef"[(v >> i) & 15];
    }
    s("\",");
}

static long sys3(long nr, long a, long b, long c)
{
    register long x8 __asm__("x8") = nr, x0 __asm__("x0") = a;
    register long x1 __asm__("x1") = b, x2 __asm__("x2") = c;
    __asm__ volatile("svc 0" : "+r"(x0) : "r"(x8), "r"(x1), "r"(x2) : "memory");
    return x0;
}

static u64 monotonic_ns(void)
{
    long ts[2];
    sys3(113 /* clock_gettime */, 1 /* CLOCK_MONOTONIC */, (long)ts, 0);
    return (u64)ts[0] * 1000000000UL + (u64)ts[1];
}

void entry(u64 *sp)
{
    u64 argc = sp[0], *p = sp + 1 + argc + 1, hw = 0, hw2 = 0;
    u64 a0, c0, b0, a1, c1, b1;

    while (*p) {
        p++;
    }
    for (p++; p[0]; p += 2) {
        if (p[0] == 16) {
            hw = p[1];
        }
        if (p[0] == 26) {
            hw2 = p[1];
        }
    }
    s("{");
    kv("hwcap", hw);
    kv("hwcap2", hw2);
    kv("midr", R(midr_el1));
    kv("mpidr", R(mpidr_el1));
    kv("revidr", R(revidr_el1));
    kv("isar0", R(id_aa64isar0_el1));
    kv("isar1", R(id_aa64isar1_el1));
    kv("pfr0", R(id_aa64pfr0_el1));
    kv("pfr1", R(id_aa64pfr1_el1));
    kv("mmfr0", R(id_aa64mmfr0_el1));
    kv("mmfr1", R(id_aa64mmfr1_el1));
    kv("mmfr2", R(id_aa64mmfr2_el1));
    kv("dfr0", R(id_aa64dfr0_el1));
    kv("ctr", R(ctr_el0));
    kv("dczid", R(dczid_el0));
    kv("cntfrq", R(cntfrq_el0));
    for (int warm = 0; warm < 2; warm++) {
        /* The second pass runs translated code, so the brackets stay narrow. */
        a0 = monotonic_ns();
        c0 = R(cntvct_el0);
    }
    b0 = monotonic_ns();
    do {
        a1 = monotonic_ns();
    } while (a1 - b0 < 200000000UL);
    c1 = R(cntvct_el0);
    b1 = monotonic_ns();
    kv("rate_ticks", c1 - c0);
    /* Twice the interval between the midpoints; the bracket widths bound it. */
    kv("rate_2ns", (a1 + b1) - (a0 + b0));
    kv("bracket_ns", (b0 - a0) + (b1 - a1));
    out[n - 1] = '}';
    out[n++] = '\n';
    sys3(64 /* write */, 1, (long)out, n);
    sys3(93 /* exit */, 0, 0, 0);
}

__asm__(".globl _start\n_start: mov x0, sp\n b entry\n");
