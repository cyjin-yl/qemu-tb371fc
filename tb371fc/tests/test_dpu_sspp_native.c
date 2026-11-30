/* SPDX-License-Identifier: GPL-2.0-or-later */
#include "hw/display/qcom-dpu-sspp.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

typedef struct Fixture {
    uint32_t reg[0x200 / 4];
    uint8_t memory[80];
    uint64_t dma_end;
    unsigned reads;
    bool deny_register;
} Fixture;

static int read_reg(void *opaque, uint32_t offset, uint32_t *value)
{
    Fixture *f = opaque;
    if (f->deny_register || offset < 0x25000 || offset >= 0x25200 ||
        (offset & 3)) {
        return -1;
    }
    *value = f->reg[(offset - 0x25000) / 4];
    return 0;
}

static size_t read_dma(void *opaque, uint64_t address, void *data, size_t size)
{
    Fixture *f = opaque;
    f->reads++;
    if (address < 0x1000 || address >= f->dma_end) {
        return 0;
    }
    if (size > f->dma_end - address) {
        size = f->dma_end - address;
    }
    memcpy(data, f->memory + address - 0x1000, size);
    return size;
}

static const QcomDpuSsppOps ops = { read_reg, read_dma };

static void setup(Fixture *f)
{
    static const uint8_t pixels[80] = {
        1,2,3,4, 5,6,7,8, 9,10,11,12, 13,14,15,16, 0xee,0xee,0xee,0xee,
        17,18,19,20, 21,22,23,24, 25,26,27,28, 29,30,31,32, 0xee,0xee,0xee,0xee,
        33,34,35,36, 37,38,39,40, 41,42,43,44, 45,46,47,48, 0xee,0xee,0xee,0xee,
        49,50,51,52, 53,54,55,56, 57,58,59,60, 61,62,63,64, 0xee,0xee,0xee,0xee,
    };
    memset(f, 0, sizeof(*f));
    memcpy(f->memory, pixels, sizeof(pixels));
    f->dma_end = 0x1050;
    f->reg[0x00 / 4] = 0x00020002; /* two rows, two pixels */
    f->reg[0x08 / 4] = 0x00010001; /* source crop (1,1) */
    f->reg[0x0c / 4] = 0x00020002;
    f->reg[0x10 / 4] = 0x00030005; /* retain destination (5,3) */
    f->reg[0x14 / 4] = 0x1000;
    f->reg[0x24 / 4] = 20; /* four pixels plus padding */
    f->reg[0x30 / 4] = 0x237ff;
    f->reg[0x34 / 4] = 0x03010002; /* native ABGR8888, memory RGBA */
    f->reg[0x38 / 4] = 0x80000000;
}

static void test_native_pixels(void)
{
    Fixture f;
    QcomDpuSsppPlane p;
    QcomDpuSsppResult r;
    uint8_t out[16];
    const uint8_t expected[] = { 21,22,23,24,25,26,27,28,37,38,39,40,41,42,43,44 };

    setup(&f);
    assert(qcom_dpu_sspp_decode(&ops, &f, 0x25000, &p, &r) == 0);
    assert(p.output_x == 5 && p.output_y == 3);
    assert(qcom_dpu_sspp_read_line(&ops, &f, &p, 0, out, 8, &r) == 0);
    assert(r.pixels_read == 2 && r.dma_bytes_read == 8);
    assert(qcom_dpu_sspp_read_line(&ops, &f, &p, 1, out + 8, 8, &r) == 0);
    assert(memcmp(out, expected, sizeof(expected)) == 0);
    assert(f.reads == 4);
    /* A subsequent source update must be fetched, never cached test pixels. */
    f.memory[24] = 201;
    assert(qcom_dpu_sspp_read_line(&ops, &f, &p, 0, out, 8, &r) == 0);
    assert(out[0] == 201);
    puts("PASS native linear crop, stride, component unpack and live DMA");
}

static void test_flip_and_xrgb(void)
{
    Fixture f;
    QcomDpuSsppPlane p;
    QcomDpuSsppResult r;
    uint8_t out[8];
    const uint8_t expected[] = { 43,42,41,255,39,38,37,255 };

    setup(&f);
    f.reg[0x30 / 4] = 0x236ff;
    f.reg[0x34 / 4] = 0x03020001; /* native XRGB8888, memory BGRA */
    f.reg[0x38 / 4] |= 0x6000;
    assert(qcom_dpu_sspp_decode(&ops, &f, 0x25000, &p, &r) == 0);
    assert(qcom_dpu_sspp_read_line(&ops, &f, &p, 0, out, 8, &r) == 0);
    assert(memcmp(out, expected, sizeof(out)) == 0);
    puts("PASS native XRGB channel mapping, alpha and both source flips");
}

static void test_faults(void)
{
    Fixture f;
    QcomDpuSsppPlane p, unchanged;
    QcomDpuSsppResult r;
    uint8_t out[8];
    static const struct { unsigned offset; uint32_t value; } bad[] = {
        { 0x30, 0x800237ff }, /* compressed format */
        { 0x30, 0x237ff | 0x800 }, /* rotation */
        { 0x30, 0x237ff | 0x8000 }, /* YUV */
        { 0x38, 0x80000001 }, /* BWC */
        { 0x0c, 0x00020003 }, /* scaling */
        { 0x170, 1 }, /* multirect */
        { 0xb4, 1 }, /* decimation */
        { 0x24, 8 }, /* crop does not fit row */
        { 0x34, 0x03010102 }, /* duplicated component */
        { 0x14, 0xfffffff0 }, /* source IOVA wrap */
    };
    unsigned i;

    memset(&unchanged, 0xa5, sizeof(unchanged));
    for (i = 0; i < sizeof(bad) / sizeof(bad[0]); i++) {
        setup(&f);
        p = unchanged;
        f.reg[bad[i].offset / 4] = bad[i].value;
        assert(qcom_dpu_sspp_decode(&ops, &f, 0x25000, &p, &r) < 0);
        assert(memcmp(&p, &unchanged, sizeof(p)) == 0);
        assert(f.reads == 0 && r.error[0]);
    }
    setup(&f);
    f.deny_register = true;
    assert(qcom_dpu_sspp_decode(&ops, &f, 0x25000, &p, &r) < 0);
    assert(r.fault_address == 0x25000);
    f.deny_register = false;
    assert(qcom_dpu_sspp_decode(&ops, &f, 0x25000, &p, &r) == 0);
    f.dma_end = 0x1032; /* second row: one whole pixel then two bytes */
    memset(out, 0xa5, sizeof(out));
    assert(qcom_dpu_sspp_read_line(&ops, &f, &p, 1, out, 8, &r) < 0);
    assert(r.pixels_read == 1 && r.dma_bytes_read == 6);
    assert(r.fault_address == 0x1032);
    assert(out[0] == 37 && out[3] == 40);
    assert(out[4] == 0xa5 && out[7] == 0xa5);
    f.reads = 0;
    assert(qcom_dpu_sspp_read_line(&ops, &f, &p, 2, out, 8, &r) < 0);
    assert(qcom_dpu_sspp_read_line(&ops, &f, &p, 0, out, 7, &r) < 0);
    assert(f.reads == 0);
    puts("PASS unsupported states, register faults, partial DMA and bounds");
}

int main(void)
{
    test_native_pixels();
    test_flip_and_xrgb();
    test_faults();
    return 0;
}
