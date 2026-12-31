/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * TLB maintenance between CPUs: after TLBI ...IS and DSB no CPU may use the
 * old translation any more, for reads, writes and code.  Pages have 16 KiB,
 * which is larger than QEMU's own TLB pages.  And a lock that the CPUs wait
 * for in WFE.
 */
#include <stdint.h>

#define PAGE        16384
#define PAGES       48
#define CPUS        4
#define ROUNDS      6000
#define TURNS       50000
#define POISON      0xdeaddeadull
#define HIGH        0xfffffff000000000ull   /* first address of TTBR1 */
#define AREA        0x200000000ull          /* the test pages, in both halves */

typedef uint64_t Table[PAGE / 8] __attribute__((aligned(PAGE)));

Table table0, other0, table1;               /* TTBR0 twice, TTBR1 */
static Table low3, otherlow3, high3;        /* their pages at AREA */
static uint64_t frames[2][2][PAGES][PAGE / 8] __attribute__((aligned(PAGE)));
static uint32_t code[2][PAGE / 4] __attribute__((aligned(PAGE)));
uint8_t stacks[CPUS][PAGE] __attribute__((aligned(16)));
static volatile uint64_t seen[CPUS], started, stop;

/* T0SZ and T1SZ 28, TG0 and TG1 16 KiB, shareable write-back walks, 40 bits */
const uint64_t tcr_value = 28 | 1ull << 8 | 1ull << 10 | 3ull << 12 |
                           2ull << 14 | 28ull << 16 | 1ull << 24 |
                           1ull << 26 | 3ull << 28 | 1ull << 30 | 2ull << 32 |
                           1ull << 36;

void secondary_start(void);

static void put(const char *s)
{
    while (*s) {
        *(volatile uint32_t *)0x9000000 = *s++;
    }
}

static void put_hex(uint64_t v)
{
    for (int i = 60; i >= 0; i -= 4) {
        char c[2] = { "0123456789abcdef"[v >> i & 15], 0 };
        put(c);
    }
    put("\n");
}

static int64_t psci(uint64_t fn, uint64_t a, uint64_t b, uint64_t c)
{
    register uint64_t x0 asm("x0") = fn, x1 asm("x1") = a, x2 asm("x2") = b,
                      x3 asm("x3") = c;
    asm volatile("hvc #0" : "+r"(x0) : "r"(x1), "r"(x2), "r"(x3) : "memory");
    return x0;
}

static void finish(const char *what)
{
    put(what);
    put("\n");
    psci(0x84000008, 0, 0, 0);
    for (;;) {
    }
}

void unexpected(uint64_t esr, uint64_t elr, uint64_t far)
{
    put("esr elr far\n");
    put_hex(esr);
    put_hex(elr);
    put_hex(far);
    finish("FAIL: exception");
}

/* Normal inner shareable page; non-global in the lower half. */
static uint64_t page(const void *frame, int global)
{
    return (uint64_t)frame | 3 | 1 << 2 | 3 << 8 | 1 << 10 | !global << 11;
}

void make_tables(void)
{
    uint64_t *top[3] = { table0, other0, table1 };
    uint64_t *leaf[3] = { low3, otherlow3, high3 };

    for (int t = 0; t < 3; t++) {
        /* 32 MiB blocks: the UART as device, the first 128 MiB of RAM */
        top[t][0x8000000 >> 25] = 0x8000000 | 1 | 1 << 10;
        for (uint64_t a = 0x40000000; a < 0x48000000; a += 1 << 25) {
            top[t][a >> 25] = a | 1 | 1 << 2 | 3 << 8 | 1 << 10;
        }
        top[t][AREA >> 25] = (uint64_t)leaf[t] | 3;
    }
    for (int i = 0; i < PAGES; i++) {
        low3[i] = page(frames[0][0][i], 0);
        otherlow3[i] = page(frames[0][1][i], 0);
        high3[i] = page(frames[1][0][i], 1);
    }
    for (int i = 0; i < 2; i++) {
        for (int j = 0; j < PAGE / 4; j += 2) {
            code[i][j] = 0x52800000 | (i + 1) << 5;     /* mov w0, #i + 1 */
            code[i][j + 1] = 0xd65f03c0;                /* ret */
        }
    }
}

static void dsb(void)
{
    asm volatile("dsb ish" ::: "memory");
}

static void set_ttbr0(const uint64_t *table, uint64_t asid)
{
    asm volatile("msr ttbr0_el1, %0; isb" :: "r"((uint64_t)table | asid << 48)
                 : "memory");
}

/* Word @word of the 4 KiB quarter @q of test page @i */
static volatile uint64_t *test_page(int high, int i, int q, int word)
{
    return (volatile uint64_t *)((high ? HIGH : 0) + AREA +
                                 i * PAGE + q * 4096) + word;
}

/* All CPUs take turns through a ticket lock, and wait for it in WFE. */
static void take_turns(void)
{
    static uint32_t next, serving;
    static uint64_t counter, together;

    __atomic_fetch_add(&together, 1, __ATOMIC_SEQ_CST);
    while (__atomic_load_n(&together, __ATOMIC_ACQUIRE) < CPUS) {
    }
    for (int n = 0; n < TURNS; n++) {
        uint32_t ticket = __atomic_fetch_add(&next, 1, __ATOMIC_ACQ_REL), now;

        for (;;) {
            asm volatile("ldaxr %w0, %1" : "=r"(now) : "Q"(serving) : "memory");
            if (now == ticket) {
                asm volatile("clrex");
                break;
            }
            asm volatile("wfe");
        }
        uint64_t old = *(volatile uint64_t *)&counter;
        for (int i = n & 63; i; i--) {
            asm volatile("nop");
        }
        *(volatile uint64_t *)&counter = old + 1;
        /* The store takes the exclusive monitors, which wakes the others. */
        __atomic_store_n(&serving, ticket + 1, __ATOMIC_RELEASE);
    }
    __atomic_fetch_add(&together, 1, __ATOMIC_SEQ_CST);
    while (__atomic_load_n(&together, __ATOMIC_ACQUIRE) < 2 * CPUS) {
    }
    if (counter != (uint64_t)CPUS * TURNS) {
        finish("FAIL: two CPUs had the lock");
    }
}

/* The other CPUs use all pages without a pause. */
static void observe(int cpu)
{
    uint64_t n = 0;

    __atomic_fetch_add(&started, 1, __ATOMIC_SEQ_CST);
    while (!stop) {
        for (int high = 0; high < 2; high++) {
            for (int i = 0; i < PAGES; i++) {
                int q = (n + i) & 3;

                if (*test_page(high, i, q, 0) == POISON) {
                    finish("FAIL: read through an old translation");
                }
                *test_page(high, i, q, cpu) = n;
            }
        }
        n++;
        seen[cpu] = n;
        /* An own ASID for the same table now and then */
        if (!(n & 7)) {
            set_ttbr0(table0, n & 8 ? 3 : 1);
        }
    }
    __atomic_fetch_sub(&started, 1, __ATOMIC_SEQ_CST);
}

static void one_cpu(void)
{
    uint64_t *leaf = &low3[PAGES];
    int (*fn)(void) = (int (*)(void))(AREA + PAGES * PAGE + 3 * 4096);

    for (int k = 0; k < 2; k++) {
        for (int i = 0; i < PAGES; i++) {
            for (int q = 0; q < 4; q++) {
                frames[0][k][i][q * 512] = 1 + k;
            }
        }
    }
    dsb();
    for (int n = 0; n < 8; n++) {
        int k = n & 1;

        set_ttbr0(k ? other0 : table0, 1 + k);
        for (int i = 0; i < PAGES; i++) {
            if (*test_page(0, i, i & 3, 0) != 1u + k) {
                finish("FAIL: page of another ASID");
            }
        }
    }
    set_ttbr0(table0, 1);

    /* Code, and the four kinds of invalidation */
    for (int n = 0; n < 16; n++) {
        *leaf = page(code[n & 1], 0);
        dsb();
        switch (n >> 1 & 3) {
        case 0:
            asm volatile("tlbi vaae1is, %0" :: "r"((uint64_t)fn >> 12 & ~3ull));
            break;
        case 1:
            asm volatile("tlbi aside1, %0" :: "r"(1ull << 48));
            break;
        case 2:
            asm volatile("tlbi vae1, %0" ::
                         "r"(((uint64_t)fn >> 12 & ~3ull) | 1ull << 48));
            break;
        case 3:
            asm volatile("tlbi vmalle1");
            break;
        }
        dsb();
        asm volatile("isb");
        if (fn() != 1 + (n & 1)) {
            finish("FAIL: code through an old translation");
        }
    }
}

static void move_pages(void)
{
    static uint64_t old_words[PAGES][4][CPUS];
    int now[2] = { 0, 0 };

    for (int r = 0; r < ROUNDS; r++) {
        int kind = r & 3, high = kind != 2, k;
        int first = kind ? 0 : r / 4 % PAGES;
        int last = kind ? PAGES : first + 1;
        uint64_t *leaf = high ? high3 : low3;

        k = now[high];
        /* A single page moves away and back. */
        for (int back = 0; back < (kind ? 1 : 2); back++, k ^= 1) {
            for (int i = first; i < last; i++) {
                for (int q = 0; q < 4; q++) {
                    frames[high][!k][i][q * 512] = r;
                }
            }
            dsb();
            for (int i = first; i < last; i++) {
                leaf[i] = page(frames[high][!k][i], high);
            }
            dsb();
            if (kind == 2) {
                asm volatile("tlbi aside1is, %0" :: "r"(1ull << 48));
                asm volatile("tlbi aside1is, %0" :: "r"(3ull << 48));
            } else if (kind == 3) {
                asm volatile("tlbi vmalle1is");
            } else {
                for (int i = first; i < last; i++) {
                    uint64_t va = (uint64_t)test_page(1, i, 0, 0);
                    asm volatile("tlbi vaae1is, %0" ::
                                 "r"(va >> 12 & 0xfffffffffffull));
                }
            }
            dsb();
            asm volatile("isb");
            /* From here on nobody may read or write the old frames. */
            for (int i = first; i < last; i++) {
                for (int q = 0; q < 4; q++) {
                    volatile uint64_t *w = &frames[high][k][i][q * 512];

                    w[0] = POISON;
                    for (int c = 1; c < CPUS; c++) {
                        old_words[i][q][c] = w[c];
                    }
                }
            }
            dsb();
            for (int wait = 0; wait < 300; wait++) {
                asm volatile("yield");
            }
            for (int i = first; i < last; i++) {
                for (int q = 0; q < 4; q++) {
                    volatile uint64_t *w = &frames[high][k][i][q * 512];

                    for (int c = 1; c < CPUS; c++) {
                        if (old_words[i][q][c] != w[c]) {
                            finish("FAIL: write through an old translation");
                        }
                    }
                }
            }
        }
        now[high] = k;
    }
}

void probe_main(int cpu)
{
    if (cpu) {
        take_turns();
        observe(cpu);
        return;
    }
    one_cpu();
    for (int c = 1; c < CPUS; c++) {
        if (psci(0xc4000003, c, (uint64_t)secondary_start, c)) {
            finish("FAIL: CPU_ON");
        }
    }
    take_turns();
    while (started != CPUS - 1) {
    }
    move_pages();
    stop = 1;
    while (started) {
    }
    for (int c = 1; c < CPUS; c++) {
        if (seen[c] < 10) {
            finish("FAIL: an observer did not run");
        }
    }
    finish("PASS");
}
