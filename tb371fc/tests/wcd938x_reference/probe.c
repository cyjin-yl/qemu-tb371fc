/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Bare-metal guest for wcd938x-reference. For each audio address of the
 * real-device DT it stores ESR, FAR and the value read;
 * test_wcd938x_reference.py judges them.
 * It starts through ../scm_mem_assign/start.S.
 */
typedef unsigned long u64;
typedef unsigned int u32;

#define RESULT ((volatile u64 *)0x80200000UL)

/*
 * Audio addresses of the captured DT and of the mainline sm8250 LPASS
 * nodes. None of them is mapped by the model, with or without the
 * wcd938x-reference placeholder.
 */
static const u32 registers[] = {
    0x17300000, /* /soc/qcom,lpass@17300000 */
    0x03200000, /* rx-macro@3200000 */
    0x03210000, /* mainline RX SoundWire master soundwire@3210000 */
    0x03220000, /* tx-macro@3220000 */
    0x03230000, /* mainline TX SoundWire master soundwire@3230000 */
    0x03240000, /* wsa-macro@3240000 */
    0x03250000, /* mainline WSA SoundWire master soundwire@3250000 */
    0x03370000, /* va-macro@3370000 */
    0x033c0000, /* lpi_pinctrl@33c0000 */
};

void second_main(void)
{
}

static void access(u32 address, int write, volatile u64 *out)
{
    u64 esr, far;
    u32 value = 0;

    __asm__ volatile("msr tpidr_el1, xzr\nmsr tpidr_el0, xzr");
    if (write) {
        __asm__ volatile("str wzr, [%0]" : : "r"((u64)address) : "memory");
    } else {
        __asm__ volatile("ldr %w0, [%1]" : "+r"(value)
                         : "r"((u64)address) : "memory");
    }
    __asm__ volatile("dsb sy\nmrs %0, tpidr_el1\nmrs %1, tpidr_el0"
                     : "=r"(esr), "=r"(far));
    out[0] = esr;
    out[1] = far;
    out[2] = value;
}

void probe_main(void)
{
    volatile u64 *out = RESULT + 1;
    register u64 x0 __asm__("x0") = 0x84000008;     /* PSCI SYSTEM_OFF */

    for (unsigned i = 0; i < sizeof(registers) / sizeof(*registers); i++) {
        access(registers[i], 0, out);
        access(registers[i], 1, out + 3);
        out += 6;
    }
    RESULT[0] = 0x600d;
    __asm__ volatile("dsb sy\nsmc #0" : "+r"(x0) : : "memory", "x1", "x2",
                     "x3", "x4", "x5", "x6", "x7", "x8", "x9", "x10", "x11",
                     "x12", "x13", "x14", "x15", "x16", "x17");
}
