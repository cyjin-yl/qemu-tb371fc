/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Bare-metal guest for the SCM memory assignment reference. It passes the
 * buffers in the layout of Linux's qcom_scm_assign_mem() and stores what it
 * sees at RESULT; test_scm_mem_assign.py reads that and judges it.
 */
typedef unsigned long u64;
typedef unsigned int u32;

#define RESULT      ((volatile u64 *)0x80200000UL)
#define SHARED      ((volatile u64 *)0x80210000UL)
#define BUFFER      0x80220000UL
#define HEAP        0x84000000UL
#define HEAP_SIZE   0x800000UL
#define PATTERN     0x1122334455667788UL

#define HLOS        3
#define LPASS       0x16
#define ADSP_HEAP   0x25
#define RWX         7
#define READ        4

/* Case selected at build time: 0 main, 1 warm reset, 2 migration. */
#ifndef MODE
#define MODE 0
#endif

extern void second_cpu(void);

static u64 smc(u64 fn, u64 a1, u64 a2, u64 a3, u64 a4, u64 a5, u64 *r1)
{
    register u64 x0 __asm__("x0") = fn;
    register u64 x1 __asm__("x1") = a1;
    register u64 x2 __asm__("x2") = a2;
    register u64 x3 __asm__("x3") = a3;
    register u64 x4 __asm__("x4") = a4;
    register u64 x5 __asm__("x5") = a5;

    __asm__ volatile("smc #0" : "+r"(x0), "+r"(x1), "+r"(x2), "+r"(x3),
                     "+r"(x4), "+r"(x5) : : "memory", "x6", "x7", "x8", "x9",
                     "x10", "x11", "x12", "x13", "x14", "x15", "x16", "x17");
    if (r1) {
        *r1 = x1;
    }
    return x0;
}

/* Up to two source owners and two new owners; a VMID of 0 is "none". */
static u64 assign(u64 addr, u64 size, u32 src0, u32 src1,
                  u32 vm0, u32 perm0, u32 vm1, u32 perm1)
{
    volatile u32 *src = (volatile u32 *)BUFFER;
    volatile u64 *mem = (volatile u64 *)(BUFFER + 64);
    volatile u32 *dest = (volatile u32 *)(BUFFER + 128);
    volatile u64 *extra = (volatile u64 *)(BUFFER + 256);

    for (int i = 0; i < 12; i++) {
        dest[i] = 0;
    }
    src[0] = src0;
    src[1] = src1;
    mem[0] = addr;
    mem[1] = size;
    dest[0] = vm0;
    dest[1] = perm0;
    dest[6] = vm1;
    dest[7] = perm1;
    extra[0] = src1 ? 8 : 4;
    extra[1] = BUFFER + 128;
    extra[2] = vm1 ? 48 : 24;
    extra[3] = 0;
    return smc(0x42000c16, 0x1117, BUFFER + 64, 16, BUFFER, BUFFER + 256, 0);
}

static void clear_fault(void)
{
    __asm__ volatile("msr tpidr_el1, xzr\nmsr tpidr_el0, xzr");
}

static void save_fault(volatile u64 *out)
{
    u64 esr, far;

    __asm__ volatile("dsb sy\nmrs %0, tpidr_el1\nmrs %1, tpidr_el0"
                     : "=r"(esr), "=r"(far));
    out[0] = esr;
    out[1] = far;
}

static void load(u64 addr, volatile u64 *out)
{
    u64 value = 0;

    clear_fault();
    __asm__ volatile("ldr %0, [%1]" : "+r"(value) : "r"(addr) : "memory");
    save_fault(out);
    out[2] = value;
}

static void store(u64 addr, volatile u64 *out)
{
    clear_fault();
    __asm__ volatile("str xzr, [%0]" : : "r"(addr) : "memory");
    save_fault(out);
}

static void second_wait(u64 step)
{
    while (SHARED[1] < step) {
        __asm__ volatile("yield" : : : "memory");
    }
}

/* CPU1 fills its TLB before the pages go away, then touches them again. */
void second_main(void)
{
    load(HEAP + 0x5000, RESULT + 32);
    __asm__ volatile("dsb sy");
    SHARED[0] = 1;
    second_wait(1);
    load(HEAP + 0x5000, RESULT + 36);
    __asm__ volatile("dsb sy");
    SHARED[0] = 2;
}

__attribute__((noreturn)) static void off(void)
{
    RESULT[0] = 0x600d;
    __asm__ volatile("dsb sy");
    smc(0x84000008, 0, 0, 0, 0, 0, 0);
    for (;;) {
    }
}

static u64 give_away(void)
{
    return assign(HEAP, HEAP_SIZE, HLOS, 0, LPASS, RWX, ADSP_HEAP, RWX);
}

void probe_main(void)
{
    volatile u64 *r = RESULT;
    u64 available = 0;

    if (MODE == 1 && SHARED[2] == PATTERN) {
        /* Second boot: the reset gave every page back to Linux. */
        load(HEAP, r + 8);
        r[2] = give_away();
        off();
    }
    *(volatile u64 *)HEAP = PATTERN;
    *(volatile u64 *)(HEAP + 0x5000) = PATTERN;
    *(volatile u64 *)(HEAP - 8) = PATTERN;
    *(volatile u64 *)(HEAP + HEAP_SIZE) = PATTERN;
    if (MODE == 1) {
        SHARED[2] = PATTERN;
        r[1] = give_away();
        load(HEAP, r + 4);
        smc(0x84000009, 0, 0, 0, 0, 0, 0);
    }
    if (MODE == 2) {
        u64 now, end, hz;

        r[1] = give_away();
        r[0] = 1;
        __asm__ volatile("mrs %0, cntfrq_el0\nmrs %1, cntpct_el0"
                         : "=r"(hz), "=r"(end));
        end += 3 * hz;
        do {
            __asm__ volatile("isb\nmrs %0, cntpct_el0" : "=r"(now));
        } while (now < end);
        load(HEAP, r + 4);
        r[2] = assign(HEAP, HEAP_SIZE, LPASS, ADSP_HEAP, HLOS, RWX, 0, 0);
        load(HEAP, r + 8);
        off();
    }

    /* IS_CALL_AVAIL(MP, ASSIGN) */
    r[1] = smc(0xc2000601, 1, 0x02000c16, 0, 0, 0, &available);
    r[2] = available;

    smc(0xc4000003, 0x100, (u64)second_cpu, 0, 0, 0, 0);
    while (SHARED[0] < 1) {
    }
    r[3] = give_away();
    __asm__ volatile("dsb sy");
    SHARED[1] = 1;
    while (SHARED[0] < 2) {
    }

    load(HEAP, r + 4);
    store(HEAP + HEAP_SIZE - 8, r + 7);
    clear_fault();
    /* What clear_page() uses: the first touch of a freshly allocated page. */
    __asm__ volatile("dc zva, %0" : : "r"(HEAP + 0x1000) : "memory");
    save_fault(r + 9);
    clear_fault();
    /* What a spinlock uses. */
    __asm__ volatile(".arch_extension lse\nldaddal %0, %0, [%1]"
                     : : "r"(0UL), "r"(HEAP + 0x2000) : "memory");
    save_fault(r + 11);
    /* The pages just outside stay ordinary memory. */
    load(HEAP - 8, r + 13);
    load(HEAP + HEAP_SIZE, r + 16);
    /* Linux is not the owner any more, so it cannot give them away again. */
    r[19] = give_away();

    /* Take one page back: only that page is usable, with its old content. */
    r[20] = assign(HEAP, 0x1000, LPASS, ADSP_HEAP, HLOS, RWX, 0, 0);
    load(HEAP, r + 21);
    load(HEAP + 0x1000, r + 24);
    /* Shared read-only: reads work, writes do not. */
    r[27] = assign(HEAP, 0x1000, HLOS, 0, HLOS, READ, LPASS, 6);
    load(HEAP, r + 28);
    store(HEAP, r + 40);
    off();
}
