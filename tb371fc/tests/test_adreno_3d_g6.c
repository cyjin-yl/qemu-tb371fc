/* SPDX-License-Identifier: MIT */
/*
 * What the shaders and clears of a real compositor need beyond G5. The shader
 * words are from Mesa's ir3 compiler (ir3-disasm text beside them).
 */
#include "hw/display/qcom-adreno-a2d.h"
#include "hw/display/qcom-adreno-ir3.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(c) do { if (!(c)) { \
    fprintf(stderr, "%s:%d: %s\n", __func__, __LINE__, #c); abort(); \
} } while (0)
#define N(a) (sizeof(a) / sizeof(*(a)))
#define W(hi, lo) (UINT64_C(0x##hi) << 32 | UINT64_C(0x##lo))

static uint32_t ubo[24];
#define UBO_VA UINT64_C(0x100000)

static bool ubo_read(void *opaque, uint64_t va, void *data, size_t bytes)
{
    (void)opaque;
    if (va < UBO_VA || bytes > sizeof(ubo) || va - UBO_VA > sizeof(ubo) - bytes) {
        return false;
    }
    memcpy(data, (uint8_t *)ubo + (va - UBO_VA), bytes); /* little-endian host */
    return true;
}

static AdrenoIR3Status resolve(void *opaque, unsigned base, unsigned index,
                               uint64_t *va, uint64_t *bytes)
{
    CHECK(opaque == ubo && base == 0 && index == 2);
    *va = UBO_VA;
    *bytes = sizeof(ubo);
    return ADRENO_IR3_RUNNING;
}

static const AdrenoIR3GlobalOps memory = { .read = ubo_read };

static AdrenoIR3Status run(AdrenoIR3State *s, const uint64_t *code, size_t n)
{
    uint8_t bytes[256];
    for (size_t i = 0; i < n * 8; i++) {
        bytes[i] = code[i / 8] >> (i % 8 * 8);
    }
    return adreno_ir3_run(s, bytes, n * 8, 100);
}

static void preamble(void)
{
    static const uint64_t code[] = {
        W(03820000, 00000007), /* shps #l7 */
        W(02820000, 00000006), /* getone #l7 */
        W(204880f5, 00000010), /* mova1 a1.x, 16 */
        W(c0360403, 00c78100), /* ldc.4.k.imm.base0 c[a1.x], 0, 2 */
        W(c02604c0, 01c78b00), /* ldc.u.offset1.1.imm.base0 r48.x, 1, 2 */
        W(c7060001, 01800180), /* stc.u32 c[1], r48.x, 1 */
        W(14021000, 00000000), /* shpe */
        W(03000000, 00000000), /* end */
    };
    uint32_t constants[32] = { 0 };
    uint8_t valid[32] = { 0 };
    AdrenoIR3State s;

    for (unsigned i = 0; i < N(ubo); i++) {
        ubo[i] = 0x1000 + i;
    }
    adreno_ir3_init(&s, constants, 32, true);
    s.constant_valid = valid;
    CHECK(run(&s, code, N(code)) == ADRENO_IR3_UNSUPPORTED && s.pc == 0);

    adreno_ir3_init(&s, constants, 32, true);
    s.constant_valid = valid;
    s.global_ops = &memory;
    s.preamble = (AdrenoIR3Preamble) {
        .mode = ADRENO_IR3_PREAMBLE_RUN, .constants = constants,
        .constant_valid = valid, .constant_dwords = 32,
        .resolve_ubo = resolve, .opaque = ubo,
    };
    CHECK(run(&s, code, N(code)) == ADRENO_IR3_END);
    for (unsigned i = 0; i < 16; i++) {
        CHECK(valid[16 + i] && constants[16 + i] == ubo[i]);
    }
    CHECK(valid[1] && constants[1] == ubo[5] && !valid[0] && !valid[2]);

    /* The fibers of the draw jump over it. */
    AdrenoIR3State skip;
    adreno_ir3_init(&skip, constants, 32, true);
    skip.preamble.mode = ADRENO_IR3_PREAMBLE_SKIP;
    CHECK(run(&skip, code, N(code)) == ADRENO_IR3_END && skip.executed == 2);
}

static uint32_t half_mul(bool ftz, uint32_t a, uint32_t b, AdrenoIR3Status expect)
{
    /* mul.f hr1.x, hr0.x, hr0.y; end */
    const uint64_t code[] = { W(40600004, 00010000), W(03000000, 00000000) };
    AdrenoIR3State s;
    uint32_t value = 0;

    adreno_ir3_init(&s, NULL, 0, true);
    s.float_ftz = ftz;
    CHECK(adreno_ir3_reg_write(&s, 0, true, a) && adreno_ir3_reg_write(&s, 1, true, b));
    CHECK(run(&s, code, 2) == expect);
    CHECK(adreno_ir3_reg_read(&s, 4, true, &value));
    return value;
}

static void float_controls(void)
{
    /* 2^-8 * 2^-8 is below the smallest normal half, 2^10 * 2^10 above the largest */
    CHECK(half_mul(false, 0x1c00, 0x1c00, ADRENO_IR3_NUMERIC_RANGE) == 0);
    CHECK(half_mul(true, 0x1c00, 0x9c00, ADRENO_IR3_END) == 0x8000);
    CHECK(half_mul(true, 0x0001, 0x7800, ADRENO_IR3_END) == 0);
    CHECK(half_mul(true, 0x6400, 0x6400, ADRENO_IR3_END) == 0x7c00);
    CHECK(half_mul(true, 0x7c00, 0x0000, ADRENO_IR3_END) == 0x7e00);
    CHECK(half_mul(true, 0x7c00, 0xbc00, ADRENO_IR3_END) == 0xfc00);
}

static AdrenoIR3Status sample(void *opaque, AdrenoIR3TexOp op, unsigned base,
                              unsigned tex, unsigned samp, unsigned type,
                              uint32_t u, uint32_t v, uint32_t bias,
                              uint32_t rgba[4])
{
    (void)opaque;
    CHECK(op == ADRENO_IR3_TEX_SAMB && base == 1 && tex == 35 && samp == 160);
    CHECK(type == 0 && u == 0x3f000000 && v == 0x3e800000 && !bias);
    for (unsigned i = 0; i < 4; i++) {
        rgba[i] = 0x3f800000;
    }
    return ADRENO_IR3_RUNNING;
}

static void bindless_a1(void)
{
    static const AdrenoIR3TexOps ops = { .sample_bindless = sample };
    const uint64_t code[] = {
        W(204880f5, 00000119), /* mova1 a1.x, 281: base 1, texture 35 */
        W(a1088f16, f400100d), /* samb.base1 (f16)(xyzw)hr5.z, r1.z, r2.x, s#160, a1.x */
        W(03000000, 00000000),
    };
    AdrenoIR3State s;
    uint32_t value;

    adreno_ir3_init(&s, NULL, 0, true);
    s.tex_ops = &ops;
    adreno_ir3_set_cat5_bindless(&s, true);
    CHECK(adreno_ir3_reg_write(&s, 6, false, 0x3f000000));
    CHECK(adreno_ir3_reg_write(&s, 7, false, 0x3e800000));
    CHECK(adreno_ir3_reg_write(&s, 8, false, 0));
    CHECK(run(&s, code, N(code)) == ADRENO_IR3_END);
    CHECK(adreno_ir3_reg_read(&s, 25, true, &value) && value == 0x3c00);

    /* A sampler of another set than the texture's: one callback has one base. */
    uint64_t other[N(code)];
    memcpy(other, code, sizeof(code));
    other[0] = W(204880f5, 00000118);
    adreno_ir3_init(&s, NULL, 0, true);
    s.tex_ops = &ops;
    adreno_ir3_set_cat5_bindless(&s, true);
    CHECK(run(&s, other, N(other)) == ADRENO_IR3_UNSUPPORTED);
}

/* A 2D fill of one row in a UBWC surface with fast-cleared blocks. */
#define COLOR_VA UINT64_C(0x200000)
#define FLAG_VA UINT64_C(0x300000)
static uint32_t regs[0x10000];
static uint8_t color[4096 * 4], flags[4096];

static bool reg_read(void *opaque, uint32_t reg, uint32_t *value)
{
    (void)opaque;
    *value = regs[reg];
    return true;
}

static uint8_t *gpu(uint64_t va, size_t bytes)
{
    if (va >= COLOR_VA && va - COLOR_VA + bytes <= sizeof(color)) {
        return color + (va - COLOR_VA);
    }
    if (va >= FLAG_VA && va - FLAG_VA + bytes <= sizeof(flags)) {
        return flags + (va - FLAG_VA);
    }
    return NULL;
}

static bool gpu_read(void *opaque, uint64_t va, void *data, size_t bytes,
                     uint32_t access, uint32_t *checked)
{
    uint8_t *p = gpu(va, bytes);
    (void)opaque; (void)access;
    if (p) {
        memcpy(data, p, bytes);
        *checked = ADRENO_SP_CHECKED_READ;
    }
    return p;
}

static bool gpu_write(void *opaque, uint64_t va, const void *data, size_t bytes,
                      uint32_t access, uint32_t *checked, size_t *done)
{
    uint8_t *p = gpu(va, bytes);
    (void)opaque; (void)access;
    if (p) {
        memcpy(p, data, bytes);
        *checked = ADRENO_SP_CHECKED_WRITE;
        *done = bytes;
    }
    return p;
}

static void ubwc_fill(void)
{
    static const AdrenoSPOps ops = {
        .read_reg = reg_read, .read_gpu = gpu_read, .write_gpu = gpu_write,
    };
    AdrenoA2DResult r;

    memset(color, 0xaa, sizeof(color));
    memset(flags, 0xff, sizeof(flags)); /* every block is transparent black */
    regs[0x8c00] = regs[0x8400] = 0x00f00080 | 48 << 8; /* solid, RGBA8 */
    regs[0xacc0] = 48 << 3 | 15 << 12;
    regs[0x8c17] = 48 | 3 << 8 | 1 << 12; /* TILE6_3, FLAGS */
    regs[0x8c18] = COLOR_VA;
    regs[0x8c1a] = 256 >> 6;
    regs[0x8c20] = FLAG_VA;
    regs[0x8c22] = 1; /* 64 bytes for a row of blocks */
    regs[0x8405] = 1 << 16;          /* x 0..15, y 1: a quarter of a block */
    regs[0x8406] = 15 | 1 << 16;
    regs[0x8c2c] = 1; regs[0x8c2d] = 2; regs[0x8c2e] = 3; regs[0x8c2f] = 4;
    CHECK(adreno_a2d_blit(&ops, NULL, &r) == ADRENO_A2D_COMPLETE && r.pixels == 16);
    CHECK(flags[0] == 0 && flags[1] == 0xff);
    unsigned filled = 0, black = 0;
    for (unsigned i = 0; i < 256; i += 4) {
        filled += !memcmp(color + i, "\1\2\3\4", 4);
        black += !memcmp(color + i, "\0\0\0\0", 4);
    }
    CHECK(filled == 16 && black == 48 && color[256] == 0xaa);
}

int main(void)
{
    preamble();
    float_controls();
    bindless_a1();
    ubwc_fill();
    puts("PASS: preamble, float controls, a1.x bindless, 2D fill of UBWC");
    return 0;
}
