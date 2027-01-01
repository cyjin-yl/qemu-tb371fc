/* SPDX-License-Identifier: MIT */
/*
 * A650 2D engine (CP_BLIT). Register contract: Mesa a6xx.xml and turnip's
 * r2d_* functions in tu_clear_blit.cc. No host graphics API is used.
 */
#include "hw/display/qcom-adreno-a2d.h"

#include <math.h>
#include <string.h>

#define RB_BLT_CNTL 0x8c00
#define RB_PIXEL_CNTL 0x8c01
#define RB_DEST_INFO 0x8c17
#define RB_DEST_BASE 0x8c18
#define RB_DEST_PITCH 0x8c1a
#define RB_DEST_FLAG_BASE 0x8c20
#define RB_CLEAR_COLOR 0x8c2c
#define GRAS_BLT_CNTL 0x8400
#define GRAS_SRC_XMIN 0x8401
#define GRAS_SRC_YMIN 0x8403
#define GRAS_DEST_TL 0x8405
#define GRAS_SCISSOR_TL 0x840a
#define SP_OUTPUT_INFO 0xacc0
#define TP_SRC_INFO 0xb4c0
#define TP_SRC_SIZE 0xb4c1
#define TP_SRC_BASE 0xb4c2
#define TP_SRC_PITCH 0xb4c4
#define TP_SRC_FLAG_BASE 0xb4ca

enum { SOLID = 1 << 7, SCISSOR = 1 << 16, FLAGS = 1 << 12,
       FILTER = 1 << 16, SRGB = 1 << 13 };

/* a6xx_2d_ifmt */
enum { IFMT_UNORM8, IFMT_UNORM8_SRGB, IFMT_SNORM8, IFMT_FLOAT16, IFMT_FLOAT32,
       IFMT_INT8, IFMT_INT16, IFMT_INT32 };

typedef enum { COPY, RAW, UNORM, SNORM, FLOAT } Kind;
typedef struct Format {
    uint8_t id, components, bits, kind; /* bits 10: 10_10_10_2 */
} Format;

static const Format formats[] = {
    { 2, 1, 8, COPY }, /* A8: which clear component it takes is not known */
    { 3, 1, 8, UNORM }, { 4, 1, 8, SNORM }, { 5, 1, 8, RAW }, { 6, 1, 8, RAW },
    { 15, 2, 8, UNORM }, { 16, 2, 8, SNORM }, { 17, 2, 8, RAW }, { 18, 2, 8, RAW },
    { 21, 1, 16, UNORM }, { 22, 1, 16, SNORM }, { 23, 1, 16, FLOAT },
    { 24, 1, 16, RAW }, { 25, 1, 16, RAW },
    { 48, 4, 8, UNORM }, { 50, 4, 8, SNORM }, { 51, 4, 8, RAW }, { 52, 4, 8, RAW },
    { 54, 4, 10, UNORM }, { 55, 4, 10, UNORM },
    { 67, 2, 16, UNORM }, { 68, 2, 16, SNORM }, { 69, 2, 16, FLOAT },
    { 70, 2, 16, RAW }, { 71, 2, 16, RAW },
    { 74, 1, 32, FLOAT }, { 75, 1, 32, RAW }, { 76, 1, 32, RAW },
    { 96, 4, 16, UNORM }, { 97, 4, 16, SNORM }, { 98, 4, 16, FLOAT },
    { 99, 4, 16, RAW }, { 100, 4, 16, RAW },
    { 103, 2, 32, FLOAT }, { 104, 2, 32, RAW }, { 105, 2, 32, RAW },
    { 130, 4, 32, FLOAT }, { 131, 4, 32, RAW }, { 132, 4, 32, RAW },
};

bool adreno_a2d_register_known(uint32_t reg)
{
    return (reg >= 0x8400 && reg <= 0x8406) || reg == 0x840a || reg == 0x840b ||
           reg == RB_BLT_CNTL || reg == RB_PIXEL_CNTL ||
           (reg >= RB_DEST_INFO && reg <= 0x8c22) ||
           (reg >= RB_CLEAR_COLOR && reg <= 0x8c2f) ||
           reg == SP_OUTPUT_INFO ||
           (reg >= TP_SRC_INFO && reg <= 0xb4cc);
}

static const Format *find_format(unsigned id)
{
    for (size_t i = 0; i < sizeof(formats) / sizeof(formats[0]); i++) {
        if (formats[i].id == id) {
            return &formats[i];
        }
    }
    return NULL;
}

/* The texel of a fast-clear flag (adreno_ubwc_fast_clear) for these. */
static bool fast_clear_known(unsigned id)
{
    switch (id) {
    case 48: case 55:
    case 67: case 69: case 70: /* RG16 */
    case 74: case 75: /* R32 */
    case 96: case 98: case 99: /* RGBA16 */
    case 130: case 131: /* RGBA32 */
        return true;
    default:
        return false;
    }
}

/* 10_10_10_2 has one code for textures and one for destinations. */
static bool same_texel(unsigned a, unsigned b)
{
    return a == b || (a == 54 && b == 55);
}

/* RGBA16F shown as RGBA8: clamped to 0..1 and rounded, an unscaled copy only. */
static bool narrows(unsigned from, unsigned to)
{
    return from == 98 && to == 48;
}

/* RGBA32F to RGBA16F, with or without tiles and flags; unscaled only. */
static bool halves(unsigned from, unsigned to)
{
    return from == 130 && to == 98;
}

static unsigned format_bytes(const Format *f)
{
    return f->bits == 10 ? 4 : f->components * f->bits / 8;
}

/* Component order of a6xx color swaps for formats with four components. */
static const uint8_t swaps[4][4] = {
    { 0, 1, 2, 3 }, { 2, 1, 0, 3 }, { 3, 0, 1, 2 }, { 3, 2, 1, 0 },
};

static double half_to_double(uint32_t h)
{
    int e = (h >> 10) & 31, m = h & 1023;
    double v = e == 31 ? (m ? NAN : INFINITY) :
               e ? ldexp(1024 + m, e - 25) : ldexp(m, -24);
    return h & 0x8000 ? -v : v;
}

/* To the nearest, ties to even: how the 2D engine rounds is not measured. */
static uint16_t float_to_half(const uint8_t *le)
{
    uint32_t v = le[0] | le[1] << 8 | le[2] << 16 | (uint32_t)le[3] << 24;
    uint32_t sign = v >> 16 & 0x8000, m = v & 0x7fffff, shift = 13, half, rest;
    int e = (int)(v >> 23 & 255) - 112;

    if (e == 255 - 112) {
        return sign | 0x7c00 | (m ? 0x200 | m >> 13 : 0);
    }
    if (e >= 31) {
        return sign | 0x7c00;
    }
    if (e <= 0) {
        if (e < -10) {
            return sign;
        }
        m |= 0x800000;
        shift = 14 - e;
        e = 0;
    }
    half = (uint32_t)e << 10 | m >> shift;
    rest = m & ((UINT32_C(1) << shift) - 1);
    half += rest > (UINT32_C(1) << (shift - 1)) ||
            (rest == (UINT32_C(1) << (shift - 1)) && (half & 1));
    return sign | half;
}

/* One texel of the clear color, false when the conversion is not modelled. */
static bool solid_texel(const uint32_t color[4], unsigned ifmt, const Format *f,
                        unsigned swap, uint8_t *out)
{
    static const uint8_t ifmt_bits[] = { 8, 8, 8, 16, 32, 8, 16, 32 };
    bool floats = ifmt == IFMT_FLOAT16 || ifmt == IFMT_FLOAT32;
    uint32_t packed = 0;

    for (unsigned i = 0; i < f->components; i++) {
        unsigned c = f->components == 4 ? swaps[swap][i] : i;
        uint32_t v = color[c];
        unsigned bits = f->bits == 10 ? (i == 3 ? 2 : 10) : f->bits;

        if (floats && (f->kind != FLOAT || ifmt_bits[ifmt] != bits)) {
            float n;
            double d;
            memcpy(&n, &v, 4);
            d = ifmt == IFMT_FLOAT16 ? half_to_double(v) : n;
            if (f->kind != UNORM || !isfinite(d)) {
                return false;
            }
            d = d < 0 ? 0 : d > 1 ? 1 : d;
            v = (uint32_t)floor(d * ((UINT32_C(1) << bits) - 1) + 0.5);
        } else if (ifmt_bits[ifmt] != bits) {
            return false;
        }
        if (f->bits == 10) {
            packed |= (v & ((1u << bits) - 1)) << (i * 10);
        } else {
            for (unsigned b = 0; b < bits / 8; b++) {
                out[i * bits / 8 + b] = v >> (b * 8);
            }
        }
    }
    if (f->bits == 10) {
        for (unsigned b = 0; b < 4; b++) {
            out[b] = packed >> (b * 8);
        }
    }
    return true;
}

typedef struct Surface {
    uint64_t base, array_pitch;
    uint32_t pitch;
    unsigned tile;
    /* UBWC: one flag byte for each block of 256 bytes, 0 when it has data. */
    bool flags, block_valid;
    uint64_t flag_base, flag_array_pitch;
    uint32_t flag_pitch, block_x, block_y;
    uint8_t flag, clear[16];
} Surface;

/*
 * The flag of the block around a pixel. A block that will be written gets its
 * data first if it was only a flag. False: *address could not be accessed.
 */
static bool ubwc_block(const AdrenoSPOps *ops, void *opaque, Surface *s,
                       const Format *f, unsigned cpp, uint32_t x, uint32_t y,
                       bool write, uint64_t *address)
{
    uint32_t bx = x / (cpp == 16 ? 4 : cpp == 8 ? 8 : 16), by = y / 4, checked = 0;
    uint64_t at = (uint64_t)by * s->flag_pitch + bx, off, block;
    uint8_t data[256], zero = 0;
    size_t done = 0;

    if (s->block_valid && bx == s->block_x && by == s->block_y) {
        return true;
    }
    *address = s->flag_base + at;
    if (bx >= s->flag_pitch || (s->flag_array_pitch && at >= s->flag_array_pitch) ||
        !ops->read_gpu(opaque, s->flag_base + at, &s->flag, 1,
                       ADRENO_SP_DATA_READ, &checked) ||
        !(checked & ADRENO_SP_CHECKED_READ)) {
        return false;
    }
    /*
     * Real compression is not modelled: nothing here writes such a flag. A
     * destination has one in memory that no one initialized: its pixels are
     * undefined, and stay the bytes that lie there.
     */
    bool known = !s->flag || adreno_ubwc_fast_clear(s->clear, f->id, s->flag);
    if (!known && !write) {
        return false;
    }
    if (write && !known) {
        if (!ops->write_gpu(opaque, s->flag_base + at, &zero, 1,
                            ADRENO_SP_DATA_WRITE, &checked, &done)) {
            return false;
        }
        s->flag = 0;
    }
    if (write && s->flag) {
        for (unsigned i = 0; i < sizeof(data); i += cpp) {
            memcpy(data + i, s->clear, cpp);
        }
        if (!adreno_surface_pixel_offset(s->tile, s->pitch, s->array_pitch,
                                         cpp, x, y, &off, &block)) {
            return false;
        }
        *address = s->base + block;
        if (!ops->write_gpu(opaque, s->base + block, data, sizeof(data),
                            ADRENO_SP_DATA_WRITE, &checked, &done) ||
            !(checked & ADRENO_SP_CHECKED_WRITE)) {
            return false;
        }
        *address = s->flag_base + at;
        if (!ops->write_gpu(opaque, s->flag_base + at, &zero, 1,
                            ADRENO_SP_DATA_WRITE, &checked, &done)) {
            return false;
        }
        s->flag = 0;
    }
    s->block_valid = true;
    s->block_x = bx;
    s->block_y = by;
    return true;
}

static double srgb_to_linear(double v)
{
    return v <= 0.04045 ? v / 12.92 : pow((v + 0.055) / 1.055, 2.4);
}

static double linear_to_srgb(double v)
{
    return v <= 0.0031308 ? v * 12.92 : 1.055 * pow(v, 1 / 2.4) - 0.055;
}

/*
 * One pixel of a bilinear copy of 8-bit UNORM texels. X and Y are the place in
 * the source in 1/256 texel, relative to the centre of the first one; outside
 * of the source the edge is repeated. The halving that makes mipmaps is the
 * mean of four texels. How the hardware rounds a value half-way between two
 * is not measured; here it goes up.
 */
static bool filtered_texel(const AdrenoSPOps *ops, void *opaque, const Surface *s,
                           const Format *f, const uint8_t *from, const uint8_t *to,
                           bool srgb, uint32_t size, int64_t x, int64_t y,
                           uint8_t *out, uint64_t *address)
{
    int32_t w = size & 0x7fff, h = size >> 15 & 0x7fff;
    double sum[4] = { 0 };

    for (unsigned k = 0; k < 4; k++) {
        double weight = (k & 1 ? x & 255 : 256 - (x & 255)) *
                        (k & 2 ? y & 255 : 256 - (y & 255)) / 65536.0;
        int64_t tx = (x >> 8) + (k & 1), ty = (y >> 8) + (k >> 1);
        uint32_t checked = 0;
        uint8_t texel[4];
        uint64_t off;

        if (!weight) {
            continue;
        }
        tx = tx < 0 ? 0 : tx >= w ? w - 1 : tx;
        ty = ty < 0 ? 0 : ty >= h ? h - 1 : ty;
        *address = s->base;
        if (!adreno_surface_pixel_offset(s->tile, s->pitch, s->array_pitch,
                                         f->components, tx, ty, &off, NULL)) {
            return false;
        }
        *address = s->base + off;
        if (!ops->read_gpu(opaque, s->base + off, texel, f->components,
                           ADRENO_SP_DATA_READ, &checked) ||
            !(checked & ADRENO_SP_CHECKED_READ)) {
            return false;
        }
        for (unsigned c = 0; c < f->components; c++) {
            unsigned channel = f->components == 4 ? from[c] : c;
            double v = texel[c] / 255.0;
            sum[channel] += weight * (srgb && channel < 3 ? srgb_to_linear(v) : v);
        }
    }
    for (unsigned c = 0; c < f->components; c++) {
        unsigned channel = f->components == 4 ? to[c] : c;
        double v = sum[channel];
        v = srgb && channel < 3 ? linear_to_srgb(v) : v;
        out[c] = (uint8_t)floor(v * 255 + 0.5 + 1e-9);
    }
    return true;
}

AdrenoA2DStatus adreno_a2d_blit(const AdrenoSPOps *ops, void *opaque,
                                AdrenoA2DResult *r)
{
    uint32_t blt, v, lo, hi, dinfo, sinfo = 0, tl, br, color[4], src[4], size = 0;
    Surface d = { 0 }, s = { 0 };
    uint8_t texel[16], row[4096];

    memset(r, 0, sizeof(*r));
#define READ(reg, dst) do { \
        if (!ops->read_reg(opaque, (reg), &(dst))) { \
            r->fault_register = (reg); \
            return ADRENO_A2D_REGISTER_FAULT; \
        } \
    } while (0)
#define REFUSE(reg, value) do { \
        r->fault_register = (reg); r->fault_register_value = (value); \
        return ADRENO_A2D_UNSUPPORTED_STATE; \
    } while (0)

    READ(RB_BLT_CNTL, blt);
    READ(GRAS_BLT_CNTL, v);
    if (v != blt) {
        REFUSE(GRAS_BLT_CNTL, v);
    }
    /* No rotation, D24S8, partial mask or raster mode; UNK bits stay clear. */
    if ((blt & ~UINT32_C(0x0701ff80)) != 0x00f00000) {
        REFUSE(RB_BLT_CNTL, blt);
    }
    READ(RB_PIXEL_CNTL, v);
    if (v) {
        REFUSE(RB_PIXEL_CNTL, v);
    }
    READ(RB_DEST_INFO, dinfo);
    const Format *f = find_format(dinfo & 0xff);
    d.tile = dinfo >> 8 & 3;
    unsigned dswap = dinfo >> 10 & 3;
    /* SAMPLES and unknown bits are refused; SRGB (13) follows ifmt. */
    if (!f || (dinfo & ~UINT32_C(0x3fff)) || (d.tile && d.tile != 3) ||
        (dswap && f->components != 4) || (blt >> 8 & 0xff) != f->id) {
        REFUSE(RB_DEST_INFO, dinfo);
    }
    unsigned ifmt = blt >> 24 & 7, cpp = format_bytes(f);
    /* Two-byte A2D formats include split R8G8, unlike raster R16F. */
    if ((d.tile && cpp == 2) || !!(dinfo & SRGB) != (ifmt == IFMT_UNORM8_SRGB) ||
        (f->id == 69 && (dinfo & SRGB))) {
        REFUSE(RB_DEST_INFO, dinfo);
    }
    READ(SP_OUTPUT_INFO, v);
    /* The shader side of a 10_10_10_2 destination is RGBA16F, as in Mesa. */
    if ((v >> 3 & 0xff) != (f->id == 55 ? 98 : f->id) || (v >> 12 & 15) != 15) {
        REFUSE(SP_OUTPUT_INFO, v);
    }
    READ(RB_DEST_BASE, lo);
    READ(RB_DEST_BASE + 1, hi);
    d.base = lo | (uint64_t)hi << 32;
    READ(RB_DEST_PITCH, v);
    d.pitch = (v & 0xffff) << 6;
#define READ_FLAGS(surface, fmt, info_reg, info, first) do { \
        if ((info) & FLAGS) { \
            /* Fast-clear texels are known for these formats without swap. */ \
            if ((surface).tile != 3 || ((info) >> 10 & 3) || \
                !fast_clear_known((fmt)->id)) { \
                REFUSE((info_reg), (info)); \
            } \
            READ((first), lo); \
            READ((first) + 1, hi); \
            (surface).flag_base = lo | (uint64_t)hi << 32; \
            READ((first) + 2, v); \
            (surface).flag_pitch = (v & 0x7ff) << 6; \
            (surface).flag_array_pitch = (uint64_t)(v >> 11 & 0x3ffff) << 9; \
            (surface).flags = true; \
        } \
    } while (0)
    READ_FLAGS(d, f, RB_DEST_INFO, dinfo, RB_DEST_FLAG_BASE);
    READ(GRAS_DEST_TL, tl);
    READ(GRAS_DEST_TL + 1, br);
    uint32_t x0 = tl & 0x3fff, y0 = tl >> 16 & 0x3fff;
    uint32_t x1 = br & 0x3fff, y1 = br >> 16 & 0x3fff;
    if (x1 < x0 || y1 < y0) {
        REFUSE(GRAS_DEST_TL + 1, br);
    }
    /* What is drawn of it. The corners of a scissor are inclusive too. */
    uint32_t left = x0, top = y0, right = x1, bottom = y1;
    if (blt & SCISSOR) {
        READ(GRAS_SCISSOR_TL, tl);
        READ(GRAS_SCISSOR_TL + 1, br);
        left = left > (tl & 0x3fff) ? left : tl & 0x3fff;
        top = top > (tl >> 16 & 0x3fff) ? top : tl >> 16 & 0x3fff;
        right = right < (br & 0x3fff) ? right : br & 0x3fff;
        bottom = bottom < (br >> 16 & 0x3fff) ? bottom : br >> 16 & 0x3fff;
    }
    d.array_pitch = UINT64_MAX - d.base;
    const Format *sf = f; /* How the source's texels lie in memory. */

    if (blt & SOLID) {
        for (unsigned i = 0; i < 4; i++) {
            READ(RB_CLEAR_COLOR + i, color[i]);
        }
        if (f->kind == COPY || !solid_texel(color, ifmt, f, dswap, texel)) {
            REFUSE(RB_BLT_CNTL, blt);
        }
    } else {
        READ(TP_SRC_INFO, sinfo);
        s.tile = sinfo >> 8 & 3;
        /* Mesa sets UNK20 and UNK22 on every copy. */
        if ((sinfo & ~UINT32_C(0x13fff)) != 0x00500000 ||
            (s.tile && (s.tile != 3 || cpp == 2)) ||
            (!same_texel(sinfo & 0xff, f->id) &&
             (!halves(sinfo & 0xff, f->id) || (sinfo & (FILTER | SRGB))) &&
             (!narrows(sinfo & 0xff, f->id) || s.tile || d.tile ||
              (sinfo & (FILTER | FLAGS | SRGB)))) ||
            (sinfo & 0x2000) != (dinfo & 0x2000)) {
            REFUSE(TP_SRC_INFO, sinfo);
        }
        if ((sinfo >> 10 & 3) != dswap && f->bits != 8 &&
            (f->bits != 10 || (sinfo >> 10 & 3) > 1 || dswap > 1)) {
            REFUSE(TP_SRC_INFO, sinfo);
        }
        if ((sinfo >> 10 & 3) && f->components != 4) {
            REFUSE(TP_SRC_INFO, sinfo);
        }
        if ((sinfo & FILTER) &&
            (f->kind != UNORM || f->bits != 8 || (sinfo & FLAGS))) {
            REFUSE(TP_SRC_INFO, sinfo);
        }
        READ(TP_SRC_SIZE, size);
        READ(TP_SRC_BASE, lo);
        READ(TP_SRC_BASE + 1, hi);
        s.base = lo | (uint64_t)hi << 32;
        s.array_pitch = UINT64_MAX - s.base;
        READ(TP_SRC_PITCH, v);
        s.pitch = (v >> 9 & 0x7fff) << 6;
        if (halves(sinfo & 0xff, f->id)) {
            sf = find_format(sinfo & 0xff);
        }
        READ_FLAGS(s, sf, TP_SRC_INFO, sinfo, TP_SRC_FLAG_BASE);
        for (unsigned i = 0; i < 4; i++) {
            READ(GRAS_SRC_XMIN + i, src[i]);
            if (src[i] & 0xfe0000ff) { /* whole, non-negative texels */
                REFUSE(GRAS_SRC_XMIN + i, src[i]);
            }
            src[i] >>= 8;
        }
        if (src[1] < src[0] || src[3] < src[2]) {
            REFUSE(GRAS_SRC_XMIN + 1, src[1] << 8);
        }
        if (!(sinfo & FILTER) && src[1] - src[0] != x1 - x0) { /* no scaling, no mirroring */
            REFUSE(GRAS_SRC_XMIN + 1, src[1] << 8);
        }
        if (!(sinfo & FILTER) && src[3] - src[2] != y1 - y0) {
            REFUSE(GRAS_SRC_YMIN + 1, src[3] << 8);
        }
        if (src[1] >= (size & 0x7fff) || src[3] >= (size >> 15 & 0x7fff)) {
            REFUSE(TP_SRC_SIZE, size); /* clamped texels are not modelled */
        }
    }

    const uint8_t *from = swaps[sinfo >> 10 & 3], *to = swaps[dswap];
    bool permute = !(blt & SOLID) && (sinfo >> 10 & 3) != dswap;
    bool filter = !(blt & SOLID) && (sinfo & FILTER);
    bool linear = !d.tile && !s.tile && !filter;
    bool narrow = !(blt & SOLID) && narrows(sinfo & 0xff, f->id);
    unsigned scpp = narrow ? 8 : format_bytes(sf);
    unsigned chunk = linear ? sizeof(row) / scpp : 1;
    for (uint32_t y = top; y <= bottom; y++) {
        for (uint32_t x = left; x <= right;) {
            unsigned n = right - x + 1 < chunk ? right - x + 1 : chunk;
            uint64_t off;
            uint32_t checked = 0;
            size_t done = 0;

            if (blt & SOLID) {
                for (unsigned i = 0; i < n; i++) {
                    memcpy(row + i * cpp, texel, cpp);
                }
            } else if (filter) {
                /* The centre of the pixel, in the source: 1/256 texel. */
                int64_t w = x1 - x0 + 1, h = y1 - y0 + 1;
                int64_t u = (2 * (int64_t)(x - x0) + 1) * 128 *
                            (src[1] - src[0] + 1) / w + src[0] * 256 - 128;
                int64_t t = (2 * (int64_t)(y - y0) + 1) * 128 *
                            (src[3] - src[2] + 1) / h + src[2] * 256 - 128;

                if (!filtered_texel(ops, opaque, &s, f, from, to, sinfo & SRGB,
                                    size, u, t, row, &r->fault_address)) {
                    return ADRENO_A2D_MEMORY_FAULT;
                }
            } else {
                if (!adreno_surface_pixel_offset(s.tile, s.pitch, s.array_pitch,
                        scpp, x - x0 + src[0], y - y0 + src[2], &off, NULL)) {
                    REFUSE(TP_SRC_PITCH, s.pitch);
                }
                if (s.flags && !ubwc_block(ops, opaque, &s, sf, scpp, x - x0 + src[0],
                                           y - y0 + src[2], false,
                                           &r->fault_address)) {
                    return ADRENO_A2D_MEMORY_FAULT;
                }
                if (s.flags && s.flag) {
                    memcpy(row, s.clear, scpp);
                } else if (!ops->read_gpu(opaque, s.base + off, row, n * scpp,
                                          ADRENO_SP_DATA_READ, &checked) ||
                           !(checked & ADRENO_SP_CHECKED_READ)) {
                    r->fault_address = s.base + off;
                    return ADRENO_A2D_MEMORY_FAULT;
                }
                for (unsigned i = 0; sf != f && i < n * 4; i++) {
                    uint16_t h = float_to_half(row + i * 4);

                    row[i * 2] = h;
                    row[i * 2 + 1] = h >> 8;
                }
                for (unsigned i = 0; narrow && i < n * 4; i++) {
                    double h = half_to_double(row[i * 2] | row[i * 2 + 1] << 8);

                    row[i] = h > 0 ? (uint8_t)((h < 1 ? h : 1) * 255 + 0.5) : 0;
                }
                for (unsigned i = 0; permute && f->bits == 10 && i < n; i++) {
                    /* WZYX to WXYZ or back: the two outer 10-bit fields. */
                    uint8_t *p = row + i * 4;
                    uint32_t t = p[0] | p[1] << 8 | p[2] << 16 | (uint32_t)p[3] << 24;

                    t = (t & 0xc00ffc00) | (t >> 20 & 1023) | (t & 1023) << 20;
                    for (unsigned b = 0; b < 4; b++) {
                        p[b] = t >> (b * 8);
                    }
                }
                for (unsigned i = 0; permute && f->bits == 8 && i < n; i++) {
                    uint8_t rgba[4];
                    for (unsigned c = 0; c < 4; c++) {
                        rgba[from[c]] = row[i * 4 + c];
                    }
                    for (unsigned c = 0; c < 4; c++) {
                        row[i * 4 + c] = rgba[to[c]];
                    }
                }
            }
            if (!adreno_surface_pixel_offset(d.tile, d.pitch, d.array_pitch,
                                             cpp, x, y, &off, NULL)) {
                REFUSE(RB_DEST_PITCH, d.pitch >> 6);
            }
            if (d.flags && !ubwc_block(ops, opaque, &d, f, cpp, x, y, true,
                                       &r->fault_address)) {
                return ADRENO_A2D_MEMORY_FAULT;
            }
            checked = 0;
            bool ok = ops->write_gpu(opaque, d.base + off, row, n * cpp,
                                     ADRENO_SP_DATA_WRITE, &checked, &done) &&
                      (checked & ADRENO_SP_CHECKED_WRITE);
            r->bytes_written += done;
            if (!ok) {
                r->fault_address = d.base + off;
                return ADRENO_A2D_MEMORY_FAULT;
            }
            r->pixels += n;
            x += n;
        }
    }
    return ADRENO_A2D_COMPLETE;
#undef READ_FLAGS
#undef READ
#undef REFUSE
}
