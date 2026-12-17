/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Run UniXNU's NativeAdreno A6XX bring-up on the host and print what it gives
 * the GPU, as JSON: the register writes of NativeAdrenoRing::attach and
 * NativeAdrenoCpInit::run (generation 6), the ring words up to WPTR and the
 * interrupt mask NativeAdrenoIrq programs for A6XX. Nothing is modeled here:
 * MMIO writes are recorded, CP_RB_RPTR reads 0 and CP_SQE_INSTR_BASE reads
 * back the value hw init wrote (sqe_base_programmed, as a6xx_hw_init orders
 * it). The IOVAs are the ones test_adreno_a650_native_ring_fence.py maps.
 */
#include "NativeAdrenoCpInit.h"
#include "NativeAdrenoIrq.h"
#include <cstdio>

enum : uint64_t { RingIova = 0x10000, FenceIova = 0x20000, SqeIova = 0x1000 };
static uint32_t regs[0x1000], writes[64][2];
static unsigned write_count;

static int write32(void *, uint32_t reg, uint32_t value)
{
    if (write_count == 64 || reg >= 0x1000) return -1;
    writes[write_count][0] = reg;
    writes[write_count++][1] = value;
    regs[reg] = value;
    return 0;
}
static int read32(void *, uint32_t reg, uint32_t *value)
{
    if (reg >= 0x1000) return -1;
    *value = reg == 0x0806 ? 0 : regs[reg];
    return 0;
}
static int barrier(void *) { return 0; }
static int publish(void *, const volatile uint32_t *, size_t) { return 0; }
static int acquire(void *, volatile uint32_t *, size_t) { return 0; }

alignas(8192) static uint32_t ring[2048];
alignas(64) static uint32_t fence[64];

static void print_writes(const char *name, unsigned from, unsigned to)
{
    std::printf("  \"%s\": [", name);
    for (unsigned i = from; i < to; i++)
        std::printf("%s[%u, %u]", i == from ? "" : ", ", writes[i][0], writes[i][1]);
    std::printf("],\n");
}

int main()
{
    NativeAdrenoRingIo io{};
    io.write32 = write32;
    io.read32 = read32;
    io.barrier = barrier;
    NativeAdrenoRingCache cache{nullptr, publish, acquire};
    NativeAdrenoRing rb;
    regs[0x0830] = (uint32_t)SqeIova;
    if (rb.setGeneration(6) ||
        rb.attach(&io, &cache, ring, sizeof ring, RingIova, fence, sizeof fence, FenceIova))
        return 1;
    const unsigned attached = write_count;
    NativeAdrenoCpInit init;
    NativeAdrenoCpInitConfig config{};
    config.sqe_iova = SqeIova;
    config.sqe_base_programmed = 1;
    config.generation = 6;
    uint32_t value = 0;
    if (init.run(&io, &rb, &config, &value) || value != 1) return 1;
    const uint32_t wptr = regs[0x0807];
    std::printf("{\n  \"ring_iova\": %u, \"fence_iova\": %u, \"sqe_iova\": %u, \"fence\": %u,\n",
                (unsigned)RingIova, (unsigned)FenceIova, (unsigned)SqeIova, value);
    print_writes("attach_writes", 0, attached);
    print_writes("cp_init_writes", attached, write_count);
    std::printf("  \"rbbm_int_0_mask\": %u,\n  \"ring\": [", NativeAdrenoIrq::maskA6xx());
    for (uint32_t i = 0; i < wptr; i++) std::printf("%s%u", i ? ", " : "", ring[i]);
    std::printf("]\n}\n");
    return 0;
}
