/* SPDX-License-Identifier: MIT */
/*
 * What the shaders and clears of a real compositor need beyond G5. The shader
 * words are from Mesa's ir3 compiler (ir3-disasm text beside them).
 */
#include "hw/display/qcom-adreno-a2d.h"
#include "hw/display/qcom-adreno-ir3.h"
#include <inttypes.h>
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


static uint64_t bound_ubo_va;
static uint64_t bound_ubo_bytes;
static uint64_t bound_read_limit;
static unsigned bound_read_calls;

static bool bound_ubo_read(void *opaque, uint64_t va, void *data, size_t bytes)
{
    (void)opaque;
    bound_read_calls++;
    CHECK(va >= bound_ubo_va && bytes <= bound_read_limit &&
          va - bound_ubo_va <= bound_read_limit - bytes);
    memcpy(data, (uint8_t *)ubo + (va - bound_ubo_va), bytes);
    return true;
}

static AdrenoIR3Status bound_resolve(void *opaque, unsigned base, unsigned index,
                                     uint64_t *va, uint64_t *bytes)
{
    CHECK(opaque == ubo && base == 0 && index == 2);
    *va = bound_ubo_va;
    *bytes = bound_ubo_bytes;
    return ADRENO_IR3_RUNNING;
}

/*
 * Adreno A6xx bounds-checks ldc / ldc.k against the UBO descriptor size and
 * zero-fills past the end without reading beyond va + bytes (Mesa preamble
 * UBO copies intentionally round up to 4-vec4 / 64-byte blocks).
 */
static void ldc_ubo_bounds(void)
{
    static const AdrenoIR3GlobalOps strict_mem = { .read = bound_ubo_read };
    static const uint64_t code[] = {
        W(03820000, 00000007), /* shps #l7 */
        W(02820000, 00000006), /* getone #l7 */
        W(204880f5, 00000010), /* mova1 a1.x, 16 */
        W(c0360403, 00c78100), /* ldc.4.k.imm.base0 c[a1.x], 0, 2 (64B) */
        W(c02604c0, 01c78b00), /* ldc.u.offset1.1.imm.base0 r48.x, 1, 2 (at +16B) */
        W(c7060001, 01800180), /* stc.u32 c[1], r48.x, 1 */
        W(14021000, 00000000), /* shpe */
        W(03000000, 00000000), /* end */
    };
    static const uint64_t partial_ldc[] = {
        /* ldc.u.4.imm.base0 r0.x, 0, 2 (16B from 8B UBO) */
        W(c0260400, 00c7b100),
        W(03000000, 00000000),
    };
    uint32_t constants[32];
    uint8_t valid[32];
    AdrenoIR3State s;
    uint32_t v;

    for (unsigned i = 0; i < N(ubo); i++) {
        ubo[i] = 0x2000 + i;
    }

    /* 16-byte UBO: ldc.4.k reads 16B and zero-fills 48B; ldc.u at +16B reads 0B. */
    memset(constants, 0xaa, sizeof(constants));
    memset(valid, 0, sizeof(valid));
    bound_ubo_va = UBO_VA;
    bound_ubo_bytes = 16;
    bound_read_limit = 16;
    bound_read_calls = 0;
    adreno_ir3_init(&s, constants, 32, true);
    s.constant_valid = valid;
    s.global_ops = &strict_mem;
    s.preamble = (AdrenoIR3Preamble) {
        .mode = ADRENO_IR3_PREAMBLE_RUN, .constants = constants,
        .constant_valid = valid, .constant_dwords = 32,
        .resolve_ubo = bound_resolve, .opaque = ubo,
    };
    CHECK(run(&s, code, N(code)) == ADRENO_IR3_END);
    CHECK(bound_read_calls == 1 && s.global_bytes_read == 16);
    for (unsigned i = 0; i < 4; i++) {
        CHECK(valid[16 + i] && constants[16 + i] == ubo[i]);
    }
    for (unsigned i = 4; i < 16; i++) {
        CHECK(valid[16 + i] && constants[16 + i] == 0);
    }
    CHECK(valid[1] && constants[1] == 0);

    /* 8-byte UBO with 4-dword ldc.u: 2 dwords copied, 2 dwords zero-filled. */
    bound_ubo_bytes = 8;
    bound_read_limit = 8;
    bound_read_calls = 0;
    adreno_ir3_init(&s, NULL, 0, true);
    s.global_ops = &strict_mem;
    s.preamble.resolve_ubo = bound_resolve;
    s.preamble.opaque = ubo;
    CHECK(run(&s, partial_ldc, N(partial_ldc)) == ADRENO_IR3_END);
    CHECK(bound_read_calls == 1 && s.global_bytes_read == 8);
    CHECK(adreno_ir3_reg_read(&s, 0, false, &v) && v == ubo[0]);
    CHECK(adreno_ir3_reg_read(&s, 1, false, &v) && v == ubo[1]);
    CHECK(adreno_ir3_reg_read(&s, 2, false, &v) && v == 0);
    CHECK(adreno_ir3_reg_read(&s, 3, false, &v) && v == 0);

    /* Address overflow past UINT64_MAX still fails closed as BAD_MEMORY. */
    bound_ubo_va = UINT64_MAX - 7;
    bound_ubo_bytes = 16;
    bound_read_limit = 0;
    adreno_ir3_init(&s, NULL, 0, true);
    s.global_ops = &strict_mem;
    s.preamble.resolve_ubo = bound_resolve;
    s.preamble.opaque = ubo;
    CHECK(run(&s, partial_ldc, N(partial_ldc)) == ADRENO_IR3_BAD_MEMORY);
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
                              const int32_t offset[2], const float *gradient,
                              uint32_t rgba[4])
{
    (void)opaque;
    (void)gradient;
    CHECK(op == ADRENO_IR3_TEX_SAMB && base == 1 && tex == 35 && samp == 160);
    CHECK(type == 0 && u == 0x3f000000 && v == 0x3e800000 && !bias && !offset[0] && !offset[1]);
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
/* swz, gat and sct read everything before they write */
static void multi_moves(void)
{
    static const struct { uint64_t code; uint8_t from[4]; } cases[] = {
        /* swz.u32u32 r0.x, r0.y, r0.y, r0.x */
        { W(240cc000, 00010001), { 1, 0, 2, 3 } },
        /* gat.u32u32 r0.x, r0.w, r0.z, r0.y, r0.x */
        { W(240cc100, 00010203), { 3, 2, 1, 0 } },
        /* sct.u32u32 r0.y, r0.z, r0.w, r0.x, r0.x */
        { W(240cc201, 00030200), { 3, 0, 1, 2 } },
    };

    for (size_t c = 0; c < N(cases); c++) {
        AdrenoIR3State s;
        const uint64_t code[] = { cases[c].code, W(03000000, 00000000) };
        adreno_ir3_init(&s, NULL, 0, true);
        for (unsigned i = 0; i < 4; i++) {
            CHECK(adreno_ir3_reg_write(&s, i, false, 100 + i));
        }
        CHECK(run(&s, code, N(code)) == ADRENO_IR3_END);
        for (unsigned i = 0; i < 4; i++) {
            uint32_t v;
            CHECK(adreno_ir3_reg_read(&s, i, false, &v));
            CHECK(v == 100u + cases[c].from[i]);
        }
    }
}

/* One instruction, with r0.x to r1.w (and so hr0.x to hr3.w) set. */
static void single_operations(void)
{
    static const struct { uint64_t code; uint32_t r[8]; unsigned dst; uint32_t want; } cases[] = {
        /* cov.u32u8 hr2.x, r0.x */
        { W(200d8008, 00000000), { 0x12345689 }, 4, 0x89 },
        /* cov.u8s16 hr2.x, hr0.x */
        { W(20190008, 00000000), { 0x89 }, 4, 0xff89 },
        /* cov.u8s32 r1.w, hr0.x */
        { W(20194007, 00000000), { 0x89 }, 7, 0xffffff89 },
        /* add.f r1.w, (pi), (neg)r0.x */
        { W(40180007, 40002805), { 0x40490fdb }, 7, 0 },
        /* madsh.m16 r1.w, r0.x, r0.y, r0.z */
        { W(61808007, 00020000), { 0x50003, 0x70002, 9 }, 7, (3 * 7 << 16) + 9 },
        /* shrm r1.w, 4, r0.x, r0.y */
        { W(64000407, 00013004), { 0xabcd, 0xff }, 7, 0xbc },
        /* shrg r1.w, 16, r0.x, r0.y */
        { W(65000407, 00013010), { 0xabcd1234, 0x50000 }, 7, 0x5abcd },
        /* andg r1.w, r0.x, r0.y, r0.z */
        { W(66008407, 00022000), { 0xff0, 0x1234, 1 << 31 }, 7, 0x80000230 },
        /* fence.g.l.r.w */
        { W(e0fa0000, 00000000), { 77 }, 0, 77 },
    };

    for (size_t c = 0; c < N(cases); c++) {
        const uint64_t code[] = { cases[c].code, W(03000000, 00000000) };
        AdrenoIR3State s;
        uint32_t v = 0;

        adreno_ir3_init(&s, NULL, 0, true);
        for (unsigned i = 0; i < 8; i++) {
            CHECK(adreno_ir3_reg_write(&s, i, false, cases[c].r[i]));
        }
        CHECK(run(&s, code, N(code)) == ADRENO_IR3_END);
        CHECK(adreno_ir3_reg_read(&s, cases[c].dst, false, &v));
        if (v != cases[c].want) {
            fprintf(stderr, "case %zu: %x\n", c, v);
        }
        CHECK(v == cases[c].want);
    }
}

/* predt, mov 1; predf, mov 2; prede: a fiber takes one of the two. */
static void predication(void)
{
    const uint64_t code[] = {
        W(06820000, 00000000), W(204cc001, 00000001),
        W(07020000, 00000000), W(204cc002, 00000002),
        W(07820000, 00000000), W(204cc003, 00000003),
        W(03000000, 00000000),
    };

    for (unsigned p = 0; p < 2; p++) {
        AdrenoIR3State s;
        uint32_t v;
        adreno_ir3_init(&s, NULL, 0, true);
        s.predicate[0] = p;
        CHECK(run(&s, code, N(code)) == ADRENO_IR3_END);
        CHECK(adreno_ir3_reg_read(&s, 1, false, &v) && v == (p ? 1 : 0));
        CHECK(adreno_ir3_reg_read(&s, 2, false, &v) && v == (p ? 0 : 2));
        CHECK(adreno_ir3_reg_read(&s, 3, false, &v) && v == 3);
    }
}

/* dsxpp and dsypp of x + 10 * y^2 at the pixels (0..1, 0..1) */
static void derivatives(void)
{
    const uint64_t code[] = {
        W(a6001101, 00000001), W(a6201101, 00000001), /* dsxpp.1(.p) r0.y, r0.x */
        W(a6401102, 00000001), W(a6601102, 00000001), /* dsypp.1(.p) r0.z, r0.x */
        W(03000000, 00000000),
    };
    static const float value[] = { 1, 3, 11, 15 };
    AdrenoIR3State s[4], *lane[4];

    for (unsigned i = 0; i < 4; i++) {
        uint32_t bits;
        lane[i] = &s[i];
        memcpy(&bits, &value[i], 4);
        adreno_ir3_init(&s[i], NULL, 0, true);
        s[i].enable_quad = true;
        CHECK(adreno_ir3_reg_write(&s[i], 0, false, bits));
    }
    for (unsigned n = 0; n < 3; n++) {
        for (unsigned i = 0; i < 4; i++) {
            CHECK(run(&s[i], code, N(code)) ==
                  (n < 2 ? ADRENO_IR3_WAIT_QUAD : ADRENO_IR3_END));
        }
        CHECK(n == 2 || adreno_ir3_release_quad(lane) == ADRENO_IR3_RUNNING);
    }
    for (unsigned i = 0; i < 4; i++) {
        float d[2];
        for (unsigned n = 0; n < 2; n++) {
            uint32_t bits;
            CHECK(adreno_ir3_reg_read(&s[i], 1 + n, false, &bits));
            memcpy(&d[n], &bits, 4);
        }
        CHECK(d[0] == (i < 2 ? 2 : 4) && d[1] == (i & 1 ? 12 : 10));
    }

    /* The last pixel went another way: its neighbours have no difference. */
    for (unsigned i = 0; i < 3; i++) {
        uint32_t bits;
        memcpy(&bits, &value[i], 4);
        adreno_ir3_init(&s[i], NULL, 0, true);
        s[i].enable_quad = true;
        CHECK(adreno_ir3_reg_write(&s[i], 0, false, bits));
        CHECK(run(&s[i], code, N(code)) == ADRENO_IR3_WAIT_QUAD);
    }
    lane[3] = NULL;
    CHECK(adreno_ir3_release_quad(lane) == ADRENO_IR3_RUNNING);
    for (unsigned i = 0; i < 3; i++) {
        uint32_t bits;
        float d;
        CHECK(adreno_ir3_reg_read(&s[i], 1, false, &bits));
        memcpy(&d, &bits, 4);
        CHECK(d == (i < 2 ? 2 : 0));
    }
}

/* The decoded program does what the single steps do, and fails as they do. */
static void decoded_program(void)
{
    static uint32_t constants[64];
    static uint8_t valid[64];
    uint64_t seed = 1, kept[4] = { 0 }, failed = 0;

#define NEXT() (seed ^= seed << 13, seed ^= seed >> 7, seed ^= seed << 17)
    for (unsigned i = 0; i < 64; i++) {
        constants[i] = i & 1 ? NEXT() : 0x3f000000 + i * 0x31234;
        valid[i] = i != 13;
    }
    for (unsigned n = 0; n < 400000; n++) {
        AdrenoIR3State a, b;
        uint64_t code[4];
        uint8_t bytes[sizeof(code)];

        for (unsigned i = 0; i < 4; i++) {
            uint64_t w = NEXT();
            unsigned category = i == 1 ? n & 3 : i == 3 ? 0 : (n >> 2) & 3;
            w = (w & ~(UINT64_C(7) << 61)) | (uint64_t)category << 61;
            /* Mostly things that exist: low registers and constants. */
            if (NEXT() >> 40 & 15) {
                static const uint16_t mode[] = { 0, 0, 0, 0x1000, 0x1000, 0x2000, 0x2800, 0x800 };
                uint32_t low = 0;

                for (unsigned k = 0; k < 2; k++) {
                    uint32_t v = NEXT() >> 20;
                    uint32_t m = mode[v >> 20 & 7];
                    low |= ((v & 0xc007) | (v >> 4 & (m ? 0x38 : 0x18)) | m) << (16 * k);
                }
                w &= ~(UINT64_C(0xe0) << 32);
                if (category == 1) {
                    w &= ~(UINT64_C(3) << 57 | UINT64_C(1) << 42 | UINT64_C(1) << 49 |
                           UINT64_C(4) << 46 | UINT64_C(4) << 50);
                    w = w >> 53 & 2 ? w : (w & ~UINT64_C(0xffffffff)) | (low & 0x3f);
                } else if (category == 2) {
                    w = (w & ~(UINT64_C(0xffffffff) | UINT64_C(1) << 47)) | low;
                    w &= ~((NEXT() >> 40 & 3 ? UINT64_C(1) : 0) << 42);
                } else if (category == 3) {
                    w = (w & ~(UINT64_C(0xffffffff) | UINT64_C(0x60) << 47)) |
                        (low & 0xd7ffd7ff) | (w & 0x20008000);
                    w &= ~((NEXT() >> 40 & 3 ? UINT64_C(1) : 0) << 42);
                }
            }
            if (!category) {
                w = i == 3 ? W(03000000, 00000000) :
                    W(00800000, 00000000) | (w & (UINT64_C(7) << 52)) |
                    (NEXT() >> 40 & 1);
            }
            code[i] = w;
        }
        for (unsigned i = 0; i < sizeof(code); i++) {
            bytes[i] = code[i / 8] >> (i % 8 * 8);
        }
        adreno_ir3_init(&a, constants, 60, true);
        a.float_ftz = true;
        a.uniform_shared = true;
        a.constant_valid = valid;
        a.half_constants = n & 1 ? ADRENO_IR3_HALF_CONST_PACKED :
                                   ADRENO_IR3_HALF_CONST_DEMOTED;
        CHECK(adreno_ir3_configure_registers(&a, 12, 0));
        for (unsigned i = 0; i < 48; i++) {
            uint32_t v = NEXT() >> 20;
            a.r[i] = i & 1 ? v : 0x3f800000 + (v & 0x80ffffff);
        }
        a.predicate[0] = n >> 1 & 1;
        b = a;
        b.program = adreno_ir3_decode(&b, bytes, sizeof(bytes));
        CHECK(b.program);
        for (unsigned i = 0; i < 9 && a.status == ADRENO_IR3_RUNNING; i++) {
            if (a.pc >= 4) {
                break;
            }
            adreno_ir3_step(&a, code[a.pc], 4);
        }
        CHECK(adreno_ir3_run(&b, bytes, sizeof(bytes), a.executed +
                             (a.status != ADRENO_IR3_RUNNING)) ==
              (a.status == ADRENO_IR3_RUNNING ? ADRENO_IR3_BUDGET : a.status));
        adreno_ir3_program_free((AdrenoIR3Program *)b.program);
        b.program = NULL;
        kept[n & 3] += a.status == ADRENO_IR3_END;
        failed += a.status > ADRENO_IR3_END;
        b.status = a.status;
        if (memcmp(&a, &b, sizeof(a))) {
            fprintf(stderr, "%u: %" PRIx64 " %" PRIx64 " %" PRIx64 "\n", n,
                    code[0], code[1], code[2]);
        }
        CHECK(!memcmp(&a, &b, sizeof(a)));
    }
    for (unsigned i = 0; i < 4; i++) {
        CHECK(kept[i] > 3000);
    }
    CHECK(failed > 5000);
}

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

static void tiled_r8(void)
{
    static const AdrenoSPOps ops = {
        .read_reg = reg_read, .read_gpu = gpu_read, .write_gpu = gpu_write,
    };
    AdrenoA2DResult r;
    uint64_t off, block;

    memset(regs, 0, sizeof(regs));
    memset(color, 0xcc, sizeof(color));
    regs[0x8c00] = regs[0x8400] = 0x05f00080 | 5 << 8; /* R8_UINT */
    regs[0xacc0] = 5 << 3 | 15 << 12;
    regs[0x8c17] = 5 | 3 << 8;
    regs[0x8c18] = COLOR_VA;
    regs[0x8c1a] = 2;
    regs[0x8c2c] = 0x59;
    regs[0x8405] = 31 | 31 << 16;
    regs[0x8406] = 32 | 32 << 16;
    CHECK(adreno_a2d_blit(&ops, NULL, &r) == ADRENO_A2D_COMPLETE);
    CHECK(r.pixels == 4 && r.bytes_written == 4);
    /* Across a 32x8 tile and a 128x32 macrotile boundary. */
    for (unsigned i = 0; i < sizeof(color); i++) {
        bool hit = i == 5 * 256 + 255 || i == 2 * 256 + 138 ||
                   i == 4096 + 117 || i == 4096 + 7 * 256;
        CHECK(color[i] == (hit ? 0x59 : 0xcc));
    }
    regs[0x8c1a] = 1;
    CHECK(adreno_a2d_blit(&ops, NULL, &r) == ADRENO_A2D_UNSUPPORTED_STATE);
    CHECK(r.fault_register == 0x8c1a && !r.bytes_written);
    regs[0x8c1a] = 2;
    regs[0x8c17] |= 1 << 12;
    CHECK(adreno_a2d_blit(&ops, NULL, &r) == ADRENO_A2D_UNSUPPORTED_STATE);
    CHECK(r.fault_register == 0x8c17 && !r.bytes_written);

    CHECK(adreno_surface_pixel_offset(3, 256, sizeof(color), 1, 128, 32,
                                      &off, &block));
    CHECK(block == 12288 && off == block);
    CHECK(!adreno_surface_pixel_offset(3, 128, sizeof(color), 1, 128, 0,
                                       &off, NULL));
    CHECK(!adreno_surface_pixel_offset(3, 128, 4096 + 255, 1, 0, 32,
                                       &off, NULL));
    /* R16F, last pixel of the first 32x4 tile and adjacent tiles. */
    CHECK(adreno_surface_pixel_offset(3, 256, sizeof(color), 2, 31, 3,
                                      &off, &block));
    CHECK(block == 0 && off == 254);
    CHECK(adreno_surface_pixel_offset(3, 256, sizeof(color), 2, 32, 0,
                                      &off, &block));
    CHECK(block == 7 * 256 && off == block);
    CHECK(adreno_surface_pixel_offset(3, 256, sizeof(color), 2, 0, 16,
                                      &off, &block));
    CHECK(block == 4096 && off == block);
    CHECK(!adreno_surface_pixel_offset(3, 128, sizeof(color), 2, 0, 0,
                                       &off, NULL));
    CHECK(!adreno_surface_pixel_offset(3, 256, sizeof(color), 2, 128, 0,
                                       &off, NULL));
    CHECK(!adreno_surface_pixel_offset(3, 256, 4096 + 255, 2, 0, 16,
                                       &off, NULL));
    regs[0x8c00] = regs[0x8400] = 0x00f00080 | 15 << 8; /* RG8 */
    regs[0x8c17] = 15 | 3 << 8;
    regs[0x8c1a] = 4;
    CHECK(adreno_a2d_blit(&ops, NULL, &r) == ADRENO_A2D_UNSUPPORTED_STATE);
    CHECK(r.fault_register == 0x8c17 && !r.bytes_written);
    memset(regs, 0, sizeof(regs));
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

    /* The same with a scissor: x 4..5 only, corners inclusive. */
    regs[0x8c00] = regs[0x8400] |= 1 << 16;
    regs[0x840a] = 4;
    regs[0x840b] = 5 | 99 << 16;
    CHECK(adreno_a2d_blit(&ops, NULL, &r) == ADRENO_A2D_COMPLETE && r.pixels == 2);

    /* RGBA16F: blocks of 8x4. The second one of the second row is written. */
    memset(color, 0xaa, sizeof(color));
    memset(flags, 0xfe, sizeof(flags)); /* every block is 1.0 */
    regs[0x8c00] = regs[0x8400] = 0x03f00080 | 98 << 8;
    regs[0xacc0] = 98 << 3 | 15 << 12;
    regs[0x8c17] = 98 | 3 << 8 | 1 << 12;
    regs[0x8405] = 8 | 4 << 16;
    regs[0x8406] = 9 | 4 << 16;
    CHECK(adreno_a2d_blit(&ops, NULL, &r) == ADRENO_A2D_COMPLETE && r.pixels == 2);
    CHECK(flags[0] == 0xfe && flags[65] == 0 && flags[64] == 0xfe);
    CHECK(!memcmp(color + 256, "\1\0\2\0\3\0\4\0\1\0\2\0\3\0\4\0\0\x3c", 18));
    CHECK(color[255] == 0xaa && color[512] == 0xaa);

    /* RG16F: x=15..16 crosses 16x4 blocks, the second at physical block 7. */
    memset(color, 0xaa, sizeof(color));
    memset(flags, 0xfe, sizeof(flags));
    regs[0x8c00] = regs[0x8400] = 0x03f00080 | 69 << 8;
    regs[0xacc0] = 69 << 3 | 15 << 12;
    regs[0x8c17] = 69 | 3 << 8 | 1 << 12;
    regs[0x8405] = 15;
    regs[0x8406] = 16;
    regs[0x8c2c] = 0xb800;
    regs[0x8c2d] = 0x3400;
    CHECK(adreno_a2d_blit(&ops, NULL, &r) == ADRENO_A2D_COMPLETE && r.pixels == 2);
    CHECK(flags[0] == 0 && flags[1] == 0 && flags[2] == 0xfe);
    CHECK(!memcmp(color + 53 * 4, "\0\xb8\0\x34", 4));
    CHECK(!memcmp(color + 7 * 256, "\0\xb8\0\x34\0\x3c\0\x3c", 8));
    CHECK(color[256] == 0xaa && color[8 * 256] == 0xaa);
    flags[0] = 0x05;
    /* Never initialized: the pixels beside the drawn one stay undefined. */
    CHECK(adreno_a2d_blit(&ops, NULL, &r) == ADRENO_A2D_COMPLETE);
    CHECK(r.pixels == 2 && flags[0] == 0 && color[256] == 0xaa);
    regs[0x8c17] |= 1 << 10;
    CHECK(adreno_a2d_blit(&ops, NULL, &r) == ADRENO_A2D_UNSUPPORTED_STATE);

    /* The same two pixels as RG16UI: macOS's WindowServer copies so. One is the integer. */
    memset(color, 0xaa, sizeof(color));
    memset(flags, 0xfe, sizeof(flags));
    regs[0x8c00] = regs[0x8400] = 0x06f00080 | 70 << 8;
    regs[0xacc0] = 70 << 3 | 15 << 12;
    regs[0x8c17] = 70 | 3 << 8 | 1 << 12;
    regs[0x8c2c] = 0x1234;
    regs[0x8c2d] = 7;
    CHECK(adreno_a2d_blit(&ops, NULL, &r) == ADRENO_A2D_COMPLETE && r.pixels == 2);
    CHECK(flags[0] == 0 && flags[1] == 0 && flags[2] == 0xfe);
    CHECK(!memcmp(color + 53 * 4, "\x34\x12\7\0", 4));
    CHECK(!memcmp(color + 7 * 256, "\x34\x12\7\0\1\0\1\0", 8));

    /* RGBA16_UNORM (0x60): 0xfe fast-clear fills 8 bytes of 0xff (1.0). */
    uint8_t unorm_fc[16];
    memset(unorm_fc, 0x55, sizeof(unorm_fc));
    CHECK(adreno_ubwc_fast_clear(unorm_fc, 0x60, 0xfe));
    for (unsigned i = 0; i < 8; i++) {
        CHECK(unorm_fc[i] == 0xff);
    }
}

/* 4x2 BGRA8 texels to 2x1 RGBA8, bilinear: means of 2x2 texels. */
static void filtered_copy(void)
{
    static const AdrenoSPOps ops = {
        .read_reg = reg_read, .read_gpu = gpu_read, .write_gpu = gpu_write,
    };
    AdrenoA2DResult r;

    memset(regs, 0, sizeof(regs));
    memset(color, 0, sizeof(color));
    for (unsigned y = 0; y < 2; y++) {
        for (unsigned x = 0; x < 4; x++) {
            uint8_t *t = color + y * 64 + x * 4;
            t[0] = 10 * x;       /* blue */
            t[1] = 100 * y;      /* green */
            t[2] = x == 0 ? 255 : 0;
            t[3] = 200;
        }
    }
    regs[0x8c00] = regs[0x8400] = 0x00f00000 | 48 << 8;
    regs[0xacc0] = 48 << 3 | 15 << 12;
    regs[0x8c17] = 48;
    regs[0x8c18] = COLOR_VA + 1024;
    regs[0x8c1a] = 1;
    regs[0x8406] = 1;                       /* x 0..1, y 0 */
    regs[0xb4c0] = 48 | 1 << 10 | 0x510000; /* BGRA, FILTER */
    regs[0xb4c1] = 4 | 2 << 15;
    regs[0xb4c2] = COLOR_VA;
    regs[0xb4c4] = 1 << 9;
    regs[0x8402] = 3 << 8;
    regs[0x8404] = 1 << 8;
    CHECK(adreno_a2d_blit(&ops, NULL, &r) == ADRENO_A2D_COMPLETE && r.pixels == 2);
    CHECK(!memcmp(color + 1024, "\x80\x32\x05\xc8\x00\x32\x19\xc8", 8));

    /* sRGB: the mean of linear light, but alpha as it is. */
    regs[0x8c00] = regs[0x8400] |= 1 << 24;
    regs[0x8c17] |= 1 << 13;
    regs[0xb4c0] |= 1 << 13;
    CHECK(adreno_a2d_blit(&ops, NULL, &r) == ADRENO_A2D_COMPLETE);
    CHECK(color[1024] == 188 && color[1027] == 200);

    /* A copy to 10_10_10_2: the shader side of it is RGBA16F. */
    memset(regs, 0, sizeof(regs));
    memcpy(color, "\x01\x23\x45\x67\x89\xab\xcd\xef", 8);
    regs[0x8c00] = regs[0x8400] = 0x00f00000 | 55 << 8 | 3 << 24;
    regs[0xacc0] = 98 << 3 | 15 << 12;
    regs[0x8c17] = 55;
    regs[0x8c18] = COLOR_VA + 1024;
    regs[0x8c1a] = 1;
    regs[0x8406] = 1;
    regs[0xb4c0] = 54 | 0x500000;
    regs[0xb4c1] = 2 | 1 << 15;
    regs[0xb4c2] = COLOR_VA;
    regs[0xb4c4] = 1 << 9;
    regs[0x8402] = 1 << 8;
    CHECK(adreno_a2d_blit(&ops, NULL, &r) == ADRENO_A2D_COMPLETE && r.pixels == 2);
    CHECK(!memcmp(color + 1024, color, 8));
    /* BGR10A2 in memory to a tiled RGB10A2 with flags: red and blue change. */
    memset(flags, 0xff, sizeof(flags));
    memcpy(color, "\x01\x08\xf0\xbf\xff\x03\x00\x00", 8); /* 1,2,1023,2; 1023,0,0,0 */
    regs[0xb4c0] |= 1 << 10;
    regs[0x8c17] = 55 | 3 << 8 | 1 << 12;
    regs[0x8c1a] = 256 >> 6;
    regs[0x8c20] = FLAG_VA;
    regs[0x8c22] = 1;
    CHECK(adreno_a2d_blit(&ops, NULL, &r) == ADRENO_A2D_COMPLETE && r.pixels == 2);
    CHECK(!memcmp(color + 1024, "\xff\x0b\x10\x80\x00\x00\xf0\x3f\0\0\0\0", 12));
    CHECK(!flags[0] && flags[1] == 0xff);
    regs[0xacc0] = 55 << 3 | 15 << 12;
    CHECK(adreno_a2d_blit(&ops, NULL, &r) == ADRENO_A2D_UNSUPPORTED_STATE &&
          r.fault_register == 0xacc0);

    /* RGBA32F to RGBA16F, both with flags: one texel, then a cleared block. */
    static const float in[4] = { 1.0f, -0.5f, 65536.0f, 1.0f / 3 };
    memset(regs, 0, sizeof(regs));
    memset(color, 0, sizeof(color));
    memset(flags, 0xff, sizeof(flags));
    memcpy(color, in, 16);
    flags[128] = 0;     /* the source's first block has data ... */
    flags[129] = 0xfe;  /* ... and the next one is 1.0 */
    regs[0x8c00] = regs[0x8400] = 0x00f00000 | 98 << 8 | 3 << 24;
    regs[0xacc0] = 98 << 3 | 15 << 12;
    regs[0x8c17] = 98 | 3 << 8 | 1 << 12;
    regs[0x8c18] = COLOR_VA + 1024;
    regs[0x8c1a] = 512 >> 6;
    regs[0x8c20] = FLAG_VA;
    regs[0x8c22] = 1;
    regs[0x8406] = 4;                       /* x 0..4, y 0 */
    regs[0xb4c0] = 130 | 3 << 8 | 1 << 12 | 0x500000;
    regs[0xb4c1] = 8 | 1 << 15;
    regs[0xb4c2] = COLOR_VA;
    regs[0xb4c4] = (512 >> 6) << 9;
    regs[0xb4ca] = FLAG_VA + 128;
    regs[0xb4cc] = 1;
    regs[0x8402] = 4 << 8;
    CHECK(adreno_a2d_blit(&ops, NULL, &r) == ADRENO_A2D_COMPLETE && r.pixels == 5);
    CHECK(!memcmp(color + 1024, "\x00\x3c\x00\xb8\x00\x7c\x55\x35", 8));
    uint64_t off;
    CHECK(adreno_surface_pixel_offset(3, 512, UINT64_MAX, 8, 4, 0, &off, NULL));
    CHECK(!memcmp(color + 1024 + off, "\0\x3c\0\x3c\0\x3c\0\x3c", 8));
    CHECK(!flags[0] && flags[128] == 0 && flags[129] == 0xfe);
    regs[0xb4c0] |= 1 << 16;
    CHECK(adreno_a2d_blit(&ops, NULL, &r) == ADRENO_A2D_UNSUPPORTED_STATE);
}

int main(void)
{
    filtered_copy();
    multi_moves();
    single_operations();
    predication();
    derivatives();
    decoded_program();
    preamble();
    ldc_ubo_bounds();
    float_controls();
    bindless_a1();
    tiled_r8();
    ubwc_fill();
    puts("PASS: preamble, float controls, a1.x bindless, 2D fill of UBWC, also RGBA16F, filtered 2D copy, 2D copy to RGB10A2, RGBA32F to RGBA16F");
    return 0;
}
