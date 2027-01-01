/* SPDX-License-Identifier: MIT */
#ifndef HW_QCOM_ADRENO_TEX_H
#define HW_QCOM_ADRENO_TEX_H

/*
 * Shared A6xx texture descriptor parsing, surface addressing, UBWC fast-clear
 * decoding, and software sampling helpers used by both the 3D rasterizer
 * (qcom-adreno-raster.c) and the compute SP core (qcom-adreno-sp.c).
 *
 * Self-contained C11 + <math.h>: keeps standalone SP/IR3/raster test builds
 * independent of QEMU device headers.
 */

#include "hw/display/qcom-adreno-ir3.h"

#include <math.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

typedef struct AdrenoTexReader {
    bool (*read_gpu)(void *opaque, uint64_t va, void *data, size_t bytes);
    void *opaque;
    uint64_t *fault_address;
    uint64_t *texture_samples;
    uint64_t *texture_bytes_read;
    uint64_t *ubwc_blocks_read;
    uint64_t *ubwc_fast_clears;
    bool allow_driver_state;
    bool allow_ubwc;
    bool allow_g5_mip;
    bool is_fragment_stage;
} AdrenoTexReader;

typedef struct AdrenoTexSurface {
    uint64_t base, flag_base;
    uint32_t pitch, flag_pitch, width, height;
    unsigned fmt, tile_mode;
    bool srgb, ubwc, tile_all;
    bool bgra;
} AdrenoTexSurface;

typedef struct AdrenoTexLevels {
    unsigned miplvls, pitchalign, wrap_s, wrap_t;
    bool mip_linear;
} AdrenoTexLevels;

static inline float adreno_tex_bits_float(uint32_t bits)
{
    float f;
    memcpy(&f, &bits, sizeof(f));
    return f;
}

static inline uint32_t adreno_tex_little_u32(const uint8_t *p)
{
    return p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) |
           ((uint32_t)p[3] << 24);
}

static inline void adreno_tex_ubwc_block_dims(unsigned cpp,
                                              unsigned *bw, unsigned *bh)
{
    *bw = cpp == 16 ? 4u : cpp == 8 ? 8u : 16u;
    *bh = 4u;
}

static inline void adreno_tex_swap_bytes(uint8_t *a, uint8_t *b)
{
    uint8_t byte = *a;
    *a = *b;
    *b = byte;
}

static inline unsigned adreno_tex_tile6_pixel_index(unsigned x, unsigned y)
{
    /* Mesa 25.1.9 fd6_tiled_memcpy.cc: coordinate-interleaved UBWC pixel. */
    return (x & 1u) | ((y & 1u) << 1) | (((x & 2u) >> 1) << 2) |
           (((y & 2u) >> 1) << 3) | (((x & 0x1cu) >> 2) << 4) |
           (((y & 4u) >> 2) << 7);
}

static inline unsigned adreno_tex_tile6_block_index(unsigned x, unsigned y,
                                                    unsigned cpp)
{
    /* Mesa 25.1.9 fd6_tiled_memcpy.cc: XOR bank swizzle within a 4 KiB
     * macrotile. cpp=16 uses the common 8-channel layout; cpp=4 uses the
     * 4-channel layout with x bit 1 folded into the block offset. */
    unsigned index = ((x & 1u) * 7u) ^ ((y & 1u) * 6u) ^
                     (((y >> 1) & 1u) * 3u) ^ ((x >> 1) << 3);
    if (cpp < 16) {
        index ^= x & 2u;
    }
    return index;
}

static inline bool adreno_tex_surface_pixel_offset(unsigned tile_mode,
                                                   uint32_t pitch,
                                                   uint64_t array_pitch,
                                                   unsigned cpp,
                                                   uint32_t x, uint32_t y,
                                                   uint64_t *pixel_off_out,
                                                   uint64_t *block_off_out)
{
    if (tile_mode == 0) {
        uint64_t row_off = (uint64_t)x * cpp;
        uint64_t off = (uint64_t)y * pitch + row_off;
        if (row_off >= pitch || cpp > pitch - row_off ||
            off > array_pitch || cpp > array_pitch - off) {
            return false;
        }
        *pixel_off_out = off;
        if (block_off_out) {
            *block_off_out = off;
        }
        return true;
    }
    /* Mesa fd6_tiled_memcpy.cc: 4x4 storage tiles per 4 KiB macrotile.
     * R8 uses 32x8 tiles and R16F uses 32x4, distinct from UBWC blocks.
     * Callers must exclude split R8G8 surfaces. */
    if (tile_mode != 3 ||
        (cpp != 1 && cpp != 2 && cpp != 4 && cpp != 8 && cpp != 16) ||
        !pitch || (pitch & (cpp == 1 ? 127u : 255u))) {
        return false;
    }
    unsigned bw, bh;
    if (cpp == 1 || cpp == 2) {
        bw = 32;
        bh = 8 / cpp;
    } else {
        adreno_tex_ubwc_block_dims(cpp, &bw, &bh);
    }
    unsigned mt_w = bw * 4u, mt_h = bh * 4u;
    uint32_t mt_stride = pitch / (cpp == 1 ? 128u : 256u);
    uint32_t mt_x = x / mt_w, mt_y = y / mt_h;
    if (mt_x >= mt_stride) {
        return false;
    }
    unsigned bx_mt = (x % mt_w) / bw, by_mt = (y % mt_h) / bh;
    unsigned lx = x % bw, ly = y % bh;
    uint64_t block_off = ((uint64_t)mt_y * mt_stride + mt_x) * 4096u +
                         (uint64_t)adreno_tex_tile6_block_index(bx_mt, by_mt, cpp) * 256u;
    uint64_t pix_off = block_off +
                       (uint64_t)adreno_tex_tile6_pixel_index(lx, ly) * cpp;
    if (block_off > array_pitch || 256u > array_pitch - block_off) {
        return false;
    }
    *pixel_off_out = pix_off;
    if (block_off_out) {
        *block_off_out = block_off;
    }
    return true;
}

static inline unsigned adreno_tex_pixel_bytes(unsigned fmt)
{
    switch (fmt) {
    case 0x02: case 0x03:
        return 1;
    case 0x0f: case 0x17: /* RG8, R16F */
        return 2;
    case 0x30: case 0x45: case 0x46: /* RGBA8, RG16F, RG16UI */
    case 0x36: case 0x37: /* 10_10_10_2 as a texture and as a destination */
        return 4;
    case 0x60: case 0x62: case 0x63:
        return 8;
    case 0x82: case 0x83:
        return 16;
    default:
        return 0;
    }
}

static inline bool adreno_tex_ubwc_fast_clear(uint8_t out[16],
                                              unsigned fmt, uint8_t flag)
{
    if (flag == 0xffu) {
        memset(out, 0, 16);
        return true;
    }
    if (flag == 0xfeu) {
        if (fmt == 0x30 || fmt == 0x36 || fmt == 0x37) {
            /* 1.0 in each channel; not measured for 10_10_10_2 */
            memset(out, 0xff, 4);
        } else if (fmt == 0x43 || fmt == 0x60) {
            memset(out, 0xff, fmt == 0x43 ? 4 : 8);
        } else if (fmt == 0x46 || fmt == 0x63) {
            /* RG16UI and RGBA16UI: 1 in each channel, as RGBA32UI has it */
            for (unsigned c = 0; c < (fmt == 0x46 ? 2 : 4); c++) {
                out[c * 2] = 1;
                out[c * 2 + 1] = 0;
            }
        } else if (fmt == 0x17 || fmt == 0x45 || fmt == 0x62) {
            for (unsigned c = 0; c < adreno_tex_pixel_bytes(fmt) / 2; c++) { /* 1.0 */
                out[c * 2] = 0;
                out[c * 2 + 1] = 0x3c;
            }
        } else if (fmt == 0x4a || fmt == 0x82) {
            uint32_t one = 0x3f800000u;
            for (unsigned c = 0; c < (fmt == 0x4a ? 1 : 4); c++) {
                out[c * 4 + 0] = one & 0xffu;
                out[c * 4 + 1] = (one >> 8) & 0xffu;
                out[c * 4 + 2] = (one >> 16) & 0xffu;
                out[c * 4 + 3] = (one >> 24) & 0xffu;
            }
        } else {
            for (unsigned c = 0; c < 4; c++) {
                out[c * 4 + 0] = 1;
                out[c * 4 + 1] = out[c * 4 + 2] = out[c * 4 + 3] = 0;
            }
        }
        return true;
    }
    return false;
}

static inline double adreno_tex_srgb_to_linear(double c)
{
    return c <= 0.04045 ? c / 12.92 : pow((c + 0.055) / 1.055, 2.4);
}

static inline bool adreno_tex_wrap_coord(unsigned mode, int32_t coord,
                                         int32_t dim, int32_t *out)
{
    switch (mode) {
    case 0: { /* REPEAT */
        int32_t m = coord % dim;
        *out = m < 0 ? m + dim : m;
        return true;
    }
    case 1: /* CLAMP_TO_EDGE */
        *out = coord < 0 ? 0 : (coord >= dim ? dim - 1 : coord);
        return true;
    case 2: { /* MIRROR_REPEAT */
        int32_t period = dim * 2;
        int32_t m = coord % period;
        if (m < 0) {
            m += period;
        }
        *out = m < dim ? m : (period - 1 - m);
        return true;
    }
    case 3: /* CLAMP_TO_BORDER */
        if (coord < 0 || coord >= dim) {
            return false;
        }
        *out = coord;
        return true;
    default:
        *out = coord < 0 ? 0 : (coord >= dim ? dim - 1 : coord);
        return true;
    }
}

/* 10_10_10_2_UNORM: red is in the low bits, with SWAP=WXYZ it is blue. */
static inline void adreno_tex_rgb10a2(const uint8_t raw[4], bool swap_rb,
                                      double out[4])
{
    uint32_t v = adreno_tex_little_u32(raw);

    out[swap_rb ? 2 : 0] = (v & 1023u) / 1023.0;
    out[1] = (v >> 10 & 1023u) / 1023.0;
    out[swap_rb ? 0 : 2] = (v >> 20 & 1023u) / 1023.0;
    out[3] = (v >> 30) / 3.0;
}

static inline float adreno_tex_half_float(uint32_t h)
{
    unsigned exponent = (h >> 10) & 31, fraction = h & 1023;
    float f = exponent == 31 ? (fraction ? NAN : INFINITY) :
              exponent ? ldexpf((float)(1024 + fraction), (int)exponent - 25) :
                         ldexpf((float)fraction, -24);

    return h & 0x8000 ? -f : f;
}

static inline AdrenoIR3Status adreno_tex_fetch_texel(const AdrenoTexReader *r,
                                                     const AdrenoTexSurface *ts,
                                                     uint32_t x, uint32_t y,
                                                     double f_out[4],
                                                     uint32_t u_out[4],
                                                     bool is_int)
{
    unsigned bpp = adreno_tex_pixel_bytes(ts->fmt);
    uint8_t raw[16] = { 0 };
    if (ts->ubwc) {
        unsigned bw, bh;
        adreno_tex_ubwc_block_dims(bpp, &bw, &bh);
        uint64_t flag_off = (uint64_t)(y / bh) * ts->flag_pitch +
                            (uint64_t)(x / bw);
        if (flag_off > UINT64_MAX - ts->flag_base) {
            return ADRENO_IR3_BAD_MEMORY;
        }
        uint64_t flag_va = ts->flag_base + flag_off;
        uint8_t flag = 0;
        if (!r->read_gpu(r->opaque, flag_va, &flag, 1)) {
            if (r->fault_address) {
                *r->fault_address = flag_va;
            }
            return ADRENO_IR3_GLOBAL_FAULT;
        }
        if (r->texture_bytes_read) {
            *r->texture_bytes_read += 1;
        }
        if (r->ubwc_blocks_read) {
            (*r->ubwc_blocks_read)++;
        }
        if (flag == 0xffu || flag == 0xfeu) {
            adreno_tex_ubwc_fast_clear(raw, ts->fmt, flag);
            if (r->ubwc_fast_clears) {
                (*r->ubwc_fast_clears)++;
            }
            goto decode;
        }
        if (flag != 0x00u) {
            /* Compressed, or never written: the address tells which block. */
            if (r->fault_address) {
                *r->fault_address = flag_va;
            }
            return ADRENO_IR3_UNSUPPORTED;
        }
    }
    uint64_t off = 0;
    uint64_t max_bytes = UINT64_MAX - ts->base;
    if (!adreno_tex_surface_pixel_offset(ts->tile_mode, ts->pitch, max_bytes,
                                         bpp, x, y, &off, NULL) ||
        off > UINT64_MAX - ts->base || bpp - 1 > UINT64_MAX - (ts->base + off)) {
        return ADRENO_IR3_BAD_MEMORY;
    }
    if (!r->read_gpu(r->opaque, ts->base + off, raw, bpp)) {
        if (r->fault_address) {
            *r->fault_address = ts->base + off;
        }
        return ADRENO_IR3_GLOBAL_FAULT;
    }
    if (r->texture_bytes_read) {
        *r->texture_bytes_read += bpp;
    }
    if (ts->bgra && ts->fmt == 0x30) {
        adreno_tex_swap_bytes(&raw[0], &raw[2]);
    }
decode:
    if (is_int) {
        if (ts->fmt == 0x83) {
            for (unsigned c = 0; c < 4; c++) {
                u_out[c] = adreno_tex_little_u32(raw + c * 4);
            }
        } else if (ts->fmt == 0x46 || ts->fmt == 0x63) {
            u_out[1] = u_out[2] = 0;
            u_out[3] = 1;
            for (unsigned c = 0; c < bpp / 2; c++) {
                u_out[c] = raw[c * 2] | ((uint32_t)raw[c * 2 + 1] << 8);
            }
        } else if (ts->fmt == 0x30) {
            for (unsigned c = 0; c < 4; c++) {
                u_out[c] = raw[c];
            }
        } else if (ts->fmt == 0x03) {
            u_out[0] = raw[0]; u_out[1] = 0; u_out[2] = 0; u_out[3] = 1;
        } else {
            u_out[0] = raw[0]; u_out[1] = raw[1]; u_out[2] = 0; u_out[3] = 1;
        }
        return ADRENO_IR3_RUNNING;
    }
    if (ts->fmt == 0x30) {
        for (unsigned c = 0; c < 4; c++) {
            double v = raw[c] / 255.0;
            f_out[c] = (ts->srgb && c < 3) ? adreno_tex_srgb_to_linear(v) : v;
        }
    } else if (ts->fmt == 0x36) {
        adreno_tex_rgb10a2(raw, ts->bgra, f_out);
    } else if (ts->fmt == 0x82) {
        for (unsigned c = 0; c < 4; c++) {
            f_out[c] = adreno_tex_bits_float(adreno_tex_little_u32(raw + c * 4));
        }
    } else if (ts->fmt == 0x60) {
        for (unsigned c = 0; c < 4; c++) {
            uint32_t v = raw[c * 2] | ((uint32_t)raw[c * 2 + 1] << 8);
            f_out[c] = v / 65535.0;
        }
    } else if (ts->fmt == 0x17 || ts->fmt == 0x45 || ts->fmt == 0x62) {
        f_out[1] = f_out[2] = 0.0;
        f_out[3] = 1.0;
        for (unsigned c = 0; c < bpp / 2; c++) {
            f_out[c] = adreno_tex_half_float(raw[c * 2] |
                                             ((uint32_t)raw[c * 2 + 1] << 8));
        }
    } else if (ts->fmt == 0x02) {
        /* FMT6_A8_UNORM needs no swizzle in the driver (fdl6_format_swiz()). */
        f_out[0] = f_out[1] = f_out[2] = 0.0;
        f_out[3] = raw[0] / 255.0;
    } else if (ts->fmt == 0x03) {
        f_out[0] = raw[0] / 255.0;
        f_out[1] = 0.0;
        f_out[2] = 0.0;
        f_out[3] = 1.0;
    } else {
        f_out[0] = raw[0] / 255.0;
        f_out[1] = raw[1] / 255.0;
        f_out[2] = 0.0;
        f_out[3] = 1.0;
    }
    return ADRENO_IR3_RUNNING;
}

static inline void adreno_tex_apply_swizzle_f(const uint32_t swiz[4],
                                              const double in[4],
                                              uint32_t out_bits[4])
{
    for (unsigned i = 0; i < 4; i++) {
        double v = swiz[i] < 4 ? in[swiz[i]] : (swiz[i] == 5 ? 1.0 : 0.0);
        float f = (float)v;
        memcpy(&out_bits[i], &f, 4);
    }
}

static inline void adreno_tex_apply_swizzle_u(const uint32_t swiz[4],
                                              const uint32_t in[4],
                                              uint32_t out_u[4])
{
    for (unsigned i = 0; i < 4; i++) {
        out_u[i] = swiz[i] < 4 ? in[swiz[i]] : (swiz[i] == 5 ? 1u : 0u);
    }
}

static inline AdrenoIR3Status adreno_tex_sample_2d_level(const AdrenoTexReader *r,
                                                         const AdrenoTexSurface *ts,
                                                         unsigned filter,
                                                         unsigned wrap_s,
                                                         unsigned wrap_t,
                                                         double u, double v,
                                                         double result[4])
{
    result[0] = result[1] = result[2] = result[3] = 0.0;
    if (filter == 0) { /* NEAREST */
        int32_t ix = (int32_t)floor(u * (double)ts->width);
        int32_t iy = (int32_t)floor(v * (double)ts->height);
        int32_t wx, wy;
        if (adreno_tex_wrap_coord(wrap_s, ix, (int32_t)ts->width, &wx) &&
            adreno_tex_wrap_coord(wrap_t, iy, (int32_t)ts->height, &wy)) {
            uint32_t dummy_u[4];
            return adreno_tex_fetch_texel(r, ts, (uint32_t)wx, (uint32_t)wy,
                                          result, dummy_u, false);
        }
        return ADRENO_IR3_RUNNING;
    }
    /* LINEAR (2x2 bilinear) */
    double fx = u * (double)ts->width - 0.5;
    double fy = v * (double)ts->height - 0.5;
    int32_t x0 = (int32_t)floor(fx), y0 = (int32_t)floor(fy);
    double ax = fx - (double)x0, ay = fy - (double)y0;
    const double weights[4] = {
        (1.0 - ax) * (1.0 - ay), ax * (1.0 - ay),
        (1.0 - ax) * ay,         ax * ay,
    };
    const int32_t ox[4] = { 0, 1, 0, 1 };
    const int32_t oy[4] = { 0, 0, 1, 1 };
    for (unsigned k = 0; k < 4; k++) {
        int32_t wx, wy;
        double tap[4] = { 0, 0, 0, 0 };
        if (adreno_tex_wrap_coord(wrap_s, x0 + ox[k], (int32_t)ts->width, &wx) &&
            adreno_tex_wrap_coord(wrap_t, y0 + oy[k], (int32_t)ts->height, &wy)) {
            uint32_t dummy_u[4];
            AdrenoIR3Status st = adreno_tex_fetch_texel(r, ts, (uint32_t)wx,
                                                        (uint32_t)wy, tap,
                                                        dummy_u, false);
            if (st != ADRENO_IR3_RUNNING) {
                return st;
            }
        }
        for (unsigned c = 0; c < 4; c++) {
            result[c] += weights[k] * tap[c];
        }
    }
    return ADRENO_IR3_RUNNING;
}

static inline uint32_t adreno_tex_align(uint32_t value, uint32_t alignment)
{
    return (value + alignment - 1u) & ~(alignment - 1u);
}

static inline bool adreno_tex_level_linear(const AdrenoTexSurface *base_ts,
                                           unsigned level)
{
    uint32_t width = base_ts->width;

    if (!base_ts->tile_mode || base_ts->tile_all) {
        return !base_ts->tile_mode;
    }
    for (unsigned l = 0; l < level; l++) {
        width = width > 1u ? width >> 1 : 1u;
    }
    /* Mesa fd6: non-TILE_ALL mips narrower than 16 texels are linear. */
    return width < 16u;
}

static inline bool adreno_tex_mip_surface(const AdrenoTexSurface *base_ts,
                                          unsigned pitchalign, unsigned level,
                                          AdrenoTexSurface *out_ts)
{
    *out_ts = *base_ts;
    if (level == 0) {
        return true;
    }
    if (base_ts->ubwc) {
        return false;
    }
    unsigned min_align = 64u << (pitchalign <= 10 ? pitchalign : 10);
    uint64_t off = 0;
    uint32_t w = base_ts->width, h = base_ts->height;
    uint32_t p = base_ts->pitch;
    for (unsigned l = 0; l < level; l++) {
        bool linear = adreno_tex_level_linear(base_ts, l);
        uint64_t slice_height = linear ? h : adreno_tex_align(h, 16u);
        uint64_t sz = slice_height * p;
        if (sz > UINT64_MAX - off) {
            return false;
        }
        off += sz;
        w = w > 1u ? (w >> 1) : 1u;
        h = h > 1u ? (h >> 1) : 1u;
        /* fdl_pitch(): minify the base pitch, then align. Deriving the next
         * pitch from the minified width is wrong for non-power-of-two bases. */
        uint32_t minified_pitch = base_ts->pitch >> (l + 1u);
        p = adreno_tex_align(minified_pitch ? minified_pitch : 1u, min_align);
    }
    if (off > UINT64_MAX - base_ts->base) {
        return false;
    }
    out_ts->base = base_ts->base + off;
    out_ts->width = w;
    out_ts->height = h;
    out_ts->pitch = p;
    out_ts->tile_mode = adreno_tex_level_linear(base_ts, level) ?
                        0u : base_ts->tile_mode;
    return true;
}

static inline AdrenoIR3Status adreno_tex_sample_lod(const AdrenoTexReader *r,
                                                    const AdrenoTexSurface *ts,
                                                    const AdrenoTexLevels *l,
                                                    unsigned filter,
                                                    double lod,
                                                    double u, double v,
                                                    const int32_t offset[2],
                                                    double result[4])
{
    unsigned first = (unsigned)floor(l->mip_linear ? lod : lod + 0.5);
    double part = l->mip_linear ? lod - first : 0;

    first = first > l->miplvls ? l->miplvls : first;
    result[0] = result[1] = result[2] = result[3] = 0;
    for (unsigned i = 0; i < 2; i++) {
        double texel[4], weight = i ? part : 1 - part;
        unsigned level = first + i > l->miplvls ? l->miplvls : first + i;
        AdrenoTexSurface mts;

        if (i && !part) {
            break;
        }
        if (!adreno_tex_mip_surface(ts, l->pitchalign, level, &mts)) {
            return ADRENO_IR3_UNSUPPORTED;
        }
        AdrenoIR3Status st = adreno_tex_sample_2d_level(r, &mts, filter,
            l->wrap_s, l->wrap_t, u + (double)offset[0] / mts.width,
            v + (double)offset[1] / mts.height, texel);
        if (st != ADRENO_IR3_RUNNING) {
            return st;
        }
        for (unsigned c = 0; c < 4; c++) {
            result[c] += weight * texel[c];
        }
    }
    return ADRENO_IR3_RUNNING;
}

static inline AdrenoIR3Status adreno_tex_sample_from_vas(
    const AdrenoTexReader *r,
    AdrenoIR3TexOp op,
    uint64_t desc_va,
    bool has_samp_va,
    uint64_t samp_va,
    unsigned dst_type,
    uint32_t coord0,
    uint32_t coord1,
    uint32_t lod_or_layer,
    const int32_t offset[2],
    const float *gradient,
    uint32_t out_rgba[4])
{
    uint8_t desc_raw[64];
    if (!r->read_gpu(r->opaque, desc_va, desc_raw, sizeof(desc_raw))) {
        if (r->fault_address) {
            *r->fault_address = desc_va;
        }
        return ADRENO_IR3_GLOBAL_FAULT;
    }
    if (r->texture_bytes_read) {
        *r->texture_bytes_read += sizeof(desc_raw);
    }

    uint32_t dw[11];
    for (unsigned i = 0; i < 11; i++) {
        dw[i] = adreno_tex_little_u32(desc_raw + i * 4);
    }
    unsigned tile_mode = dw[0] & 3u;
    bool srgb = ((dw[0] >> 2) & 1u) != 0;
    uint32_t swiz[4] = {
        (dw[0] >> 4) & 7u, (dw[0] >> 7) & 7u,
        (dw[0] >> 10) & 7u, (dw[0] >> 13) & 7u,
    };
    unsigned miplvls = (dw[0] >> 16) & 0xfu;
    unsigned samples = (dw[0] >> 20) & 3u;
    unsigned fmt = (dw[0] >> 22) & 0xffu;
    unsigned swap = (dw[0] >> 30) & 3u;
    uint32_t width = dw[1] & 0x7fffu;
    uint32_t height = (dw[1] >> 15) & 0x7fffu;
    unsigned pitchalign = dw[2] & 0xfu;
    uint32_t pitch = (dw[2] >> 7) & 0x3fffffu;
    unsigned tex_type = (dw[2] >> 29) & 7u;
    bool ubwc = ((dw[3] >> 28) & 1u) != 0;
    bool tile_all = ((dw[3] >> 27) & 1u) != 0;
    uint64_t base = ((uint64_t)(dw[5] & 0x1ffffu) << 32) | (dw[4] & ~UINT32_C(0x1f));
    uint32_t depth = (dw[5] >> 17) & 0x1fffu;
    uint64_t flag_base = ((uint64_t)(dw[8] & 0x1ffffu) << 32) | (dw[7] & ~UINT32_C(0x1f));
    uint32_t flag_pitch = (dw[10] & 0x7fu) << 6;
    unsigned ubwc_bw = 0, ubwc_bh = 0;
    unsigned bpp = adreno_tex_pixel_bytes(fmt);
    if (ubwc) {
        adreno_tex_ubwc_block_dims(bpp, &ubwc_bw, &ubwc_bh);
    }

    /* A buffer: WIDTH and HEIGHT are one element count, the layout is linear. */
    if (tex_type == 4 && r->allow_driver_state) {
        /* FMT6_8_UINT, FMT6_16_UINT and FMT6_32_UINT */
        unsigned bytes = fmt == 5 ? 1 : fmt == 24 ? 2 : fmt == 75 ? 4 : 0;
        /* STARTOFFSETTEXELS: the base is a multiple of 64 bytes. */
        uint64_t va = base + ((uint64_t)coord0 + (dw[2] >> 16 & 63)) * bytes;
        uint32_t value[4] = { 0, 0, 0, 1 };
        uint8_t raw[4] = { 0 };

        if (op != ADRENO_IR3_TEX_ISAM || !bytes || tile_mode || samples || swap ||
            ubwc || miplvls || (dw[2] >> 4 & 0xfff) != 1 ||
            (dst_type != 2 && dst_type != 3) ||
            /* 32 bits through a 16-bit format: isam.v, which is A7xx. */
            (dst_type == 3 && bytes != 4)) {
            return ADRENO_IR3_UNSUPPORTED;
        }
        if (r->texture_samples) {
            (*r->texture_samples)++;
        }
        if (coord0 < (dw[1] & 0x3fffffffu)) { /* else zero, as robust access */
            if (!r->read_gpu(r->opaque, va, raw, bytes)) {
                if (r->fault_address) {
                    *r->fault_address = va;
                }
                return ADRENO_IR3_GLOBAL_FAULT;
            }
            if (r->texture_bytes_read) {
                *r->texture_bytes_read += bytes;
            }
            value[0] = adreno_tex_little_u32(raw);
        }
        adreno_tex_apply_swizzle_u(swiz, value, out_rgba);
        return ADRENO_IR3_RUNNING;
    }

    /* The size and the number of levels are in the descriptor; no texel and
     * no sampler is read, so the format and the layout do not matter. */
    if (op == ADRENO_IR3_TEX_GETSIZE || op == ADRENO_IR3_TEX_GETINFO) {
        bool level_size = op == ADRENO_IR3_TEX_GETSIZE;

        if (tex_type != 1 || !width || !height ||
            (level_size && coord0 > miplvls)) {
            return ADRENO_IR3_UNSUPPORTED;
        }
        if (r->texture_samples) {
            (*r->texture_samples)++;
        }
        if (level_size) {
            /* coord0 is the level (ir3_compiler_nir.c, emit_tex_txs()). */
            out_rgba[0] = width >> coord0 ? width >> coord0 : 1u;
            out_rgba[1] = height >> coord0 ? height >> coord0 : 1u;
            out_rgba[2] = depth >> coord0 ? depth >> coord0 : 1u;
            /* DEPTH itself, of every level (emit_tex_txs(), for arrays). */
            out_rgba[3] = depth;
        } else {
            out_rgba[2] = miplvls; /* the shader adds one (emit_tex_info()) */
        }
        return ADRENO_IR3_RUNNING;
    }

    /* G6 byte textures have no UBWC flags or tiled mip chain here. */
    bool byte_tile = bpp == 1 && r->allow_driver_state && !ubwc && !srgb &&
                     tex_type == 1 && !miplvls && pitch >= width &&
                     !(pitch & 127u);
    /* FMT6_16_FLOAT has one plane, unlike split tiled RG8. */
    bool r16f = fmt == 0x17, uint16 = fmt == 0x46 || fmt == 0x63;
    if (r16f && (tex_type != 1 || miplvls || (tile_mode && (pitch & 255u)))) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    bool tile_ok = (tile_mode == 0) ||
                   (r->allow_ubwc && tile_mode == 3 &&
                    (bpp >= 4 || byte_tile || r16f));
    /* SWAP=WXYZ is BGRA. A tiled surface has no component order of its own. */
    bool bgra = swap == 1 && (fmt == 0x30 || fmt == 0x36) && !tile_mode &&
                r->allow_driver_state;
    if (!tile_ok || samples != 0 || (swap != 0 && !bgra) ||
        /* A6XX_TEX_3D of one level, or A6XX_TEX_2D */
        (op == ADRENO_IR3_TEX_SAM_3D ? tex_type != 3 || miplvls || ubwc || !depth :
         tex_type != 1) ||
        !width || !height || !pitch ||
        (ubwc && (!r->allow_ubwc || tile_mode != 3 || !flag_pitch ||
                  flag_pitch < ((uint64_t)width + ubwc_bw - 1) / ubwc_bw)) ||
        ((r16f || fmt == 0x45) &&
         (!r->allow_driver_state || srgb || pitch < width * bpp ||
          dst_type >= 2)) ||
        /* RG16UI and RGBA16UI have no filter: single texels as U16 or U32. */
        (uint16 && (!r->allow_driver_state || srgb || pitch < width * bpp ||
                    (dst_type != 2 && dst_type != 3) ||
                    (op != ADRENO_IR3_TEX_ISAM && op != ADRENO_IR3_TEX_ISAML))) ||
        (fmt != 0x30 && fmt != 0x82 && fmt != 0x83 && fmt != 0x03 && fmt != 0x0f &&
         !r16f && fmt != 0x45 && !uint16 &&
         /* FMT6_A8_UNORM, FMT6_10_10_10_2_UNORM, FMT6_16_16_16_16_UNORM and
          * FMT6_16_16_16_16_FLOAT */
         ((fmt != 0x60 && fmt != 0x62 && fmt != 0x02 && (fmt != 0x36 || srgb)) ||
          !r->allow_driver_state || dst_type >= 2))) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    for (unsigned i = 0; i < 4; i++) {
        if (swiz[i] > 5) {
            return ADRENO_IR3_UNSUPPORTED;
        }
    }

    AdrenoTexSurface ts = {
        .base = base, .flag_base = flag_base,
        .pitch = pitch, .flag_pitch = flag_pitch,
        .width = width, .height = height,
        .fmt = fmt, .tile_mode = tile_mode,
        .srgb = srgb, .ubwc = ubwc, .tile_all = tile_all, .bgra = bgra,
    };

    if (r->texture_samples) {
        (*r->texture_samples)++;
    }
    bool is_int = (dst_type >= 2); /* U16, U32, S16, S32 */
    if (op == ADRENO_IR3_TEX_ISAML) {
        /* Outside of the levels there are only zeros, as robust access. */
        if (lod_or_layer > miplvls) {
            width = height = 0;
        } else if (lod_or_layer) {
            AdrenoTexSurface level;
            if (!adreno_tex_mip_surface(&ts, pitchalign, lod_or_layer, &level)) {
                return ADRENO_IR3_UNSUPPORTED;
            }
            ts = level;
            width = ts.width;
            height = ts.height;
        }
    }
    if (op == ADRENO_IR3_TEX_ISAM || op == ADRENO_IR3_TEX_ISAML) {
        int32_t ix = (int32_t)coord0, iy = (int32_t)coord1;
        double f_val[4] = { 0, 0, 0, 0 };
        uint32_t u_val[4] = { 0, 0, 0, 0 };
        if (ix >= 0 && iy >= 0 && (uint32_t)ix < width && (uint32_t)iy < height) {
            AdrenoIR3Status st = adreno_tex_fetch_texel(r, &ts, (uint32_t)ix,
                                                        (uint32_t)iy, f_val,
                                                        u_val, is_int);
            if (st != ADRENO_IR3_RUNNING) {
                return st;
            }
        }
        if (is_int) {
            adreno_tex_apply_swizzle_u(swiz, u_val, out_rgba);
        } else {
            adreno_tex_apply_swizzle_f(swiz, f_val, out_rgba);
        }
        return ADRENO_IR3_RUNNING;
    }

    /* SAM / SAML / SAMB / SAM_3D: read 16-byte A6XX_TEX_SAMP descriptor */
    if (!has_samp_va || is_int) {
        return ADRENO_IR3_BAD_MEMORY;
    }
    uint8_t samp_raw[16];
    if (!r->read_gpu(r->opaque, samp_va, samp_raw, sizeof(samp_raw))) {
        if (r->fault_address) {
            *r->fault_address = samp_va;
        }
        return ADRENO_IR3_GLOBAL_FAULT;
    }
    if (r->texture_bytes_read) {
        *r->texture_bytes_read += sizeof(samp_raw);
    }
    uint32_t sdw0 = adreno_tex_little_u32(samp_raw);
    uint32_t sdw1 = adreno_tex_little_u32(samp_raw + 4);
    bool mip_linear = (sdw0 & 1u) != 0;
    unsigned xy_mag = (sdw0 >> 1) & 3u;
    unsigned xy_min = (sdw0 >> 3) & 3u;
    unsigned wrap_s = (sdw0 >> 5) & 7u;
    unsigned wrap_t = (sdw0 >> 8) & 7u;
    /* UNNORM_COORDS: the coordinates count texels, and there is no LOD. */
    bool texels = (sdw1 >> 5) & 1u;
    if (texels && op == ADRENO_IR3_TEX_SAM_3D) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    /*
     * The LOD of SAM and SAMB in a fragment shader comes from the gradient, and
     * so does the choice between the two filters. An anisotropic filter needs
     * it too. Where nothing depends on it, do not make the quad wait.
     */
    bool implicit = (op == ADRENO_IR3_TEX_SAM || op == ADRENO_IR3_TEX_SAMB) &&
                    r->is_fragment_stage && r->allow_driver_state && !texels &&
                    (miplvls || xy_mag != xy_min || xy_min == 2);
    unsigned max_ratio = xy_min == 2 || xy_mag == 2 ?
                         1u << ((sdw0 >> 14) & 7) : 1;
    if (implicit && !gradient) {
        return ADRENO_IR3_WAIT_QUAD;
    }
    /* Without derivatives its footprint is one pixel: the linear filter. */
    xy_mag = xy_mag == 2 ? 1 : xy_mag;
    xy_min = xy_min == 2 ? 1 : xy_min;
    if (xy_mag > 1 || xy_min > 1 || wrap_s > 3 || wrap_t > 3 ||
        max_ratio > 16) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    unsigned filter = op == ADRENO_IR3_TEX_SAML ? xy_min : xy_mag;
    /* The bias goes to a LOD from derivatives, which only fragments have. */
    if (op == ADRENO_IR3_TEX_SAMB && !implicit && (miplvls || xy_min != xy_mag)) {
        return ADRENO_IR3_UNSUPPORTED;
    }

    double u = adreno_tex_bits_float(coord0), v = adreno_tex_bits_float(coord1);
    if (!isfinite(u) || !isfinite(v)) {
        return ADRENO_IR3_NUMERIC_RANGE;
    }
    if (texels) {
        u /= width;
        v /= height;
    }
    double result[4] = { 0, 0, 0, 0 };
    const AdrenoTexLevels levels = {
        .miplvls = miplvls, .pitchalign = pitchalign,
        .wrap_s = wrap_s, .wrap_t = wrap_t, .mip_linear = mip_linear,
    };
    /* SAM outside a fragment starts at LOD zero. Apply sampler and texture
     * clamps without requiring derivatives or waiting for a quad. */
    bool default_lod = op == ADRENO_IR3_TEX_SAM && !r->is_fragment_stage && !texels &&
                       r->allow_g5_mip && (miplvls || xy_mag != xy_min);
    if (implicit || default_lod ||
        (op == ADRENO_IR3_TEX_SAML && miplvls > 0 && r->allow_g5_mip)) {
        double lod = op == ADRENO_IR3_TEX_SAM ? 0 : adreno_tex_bits_float(lod_or_layer);
        double axis[2] = { 0, 0 };
        unsigned taps = 1;
        if (!isfinite(lod)) {
            return ADRENO_IR3_NUMERIC_RANGE;
        }
        if (implicit) {
            double gx = hypot((double)gradient[0] * width,
                              (double)gradient[1] * height);
            double gy = hypot((double)gradient[2] * width,
                              (double)gradient[3] * height);
            const float *major = gradient + (gx < gy ? 2 : 0);
            double longer = gx < gy ? gy : gx, shorter = gx < gy ? gx : gy;
            double ratio = longer >= shorter * max_ratio ? max_ratio :
                                                           longer / shorter;

            if (!isfinite(longer)) {
                return ADRENO_IR3_NUMERIC_RANGE;
            }
            /* Vulkan 1.3, 16.5.8: the taps stand along the longer axis. */
            lod += longer > 0 ? log2(longer / ratio) : -1000;
            if (longer > 1) {
                taps = (unsigned)ceil(ratio - 1e-6);
                axis[0] = major[0];
                axis[1] = major[1];
            }
        }
        uint32_t bias_bits = (sdw0 >> 19) & 0x1fffu;
        int32_t bias = (bias_bits & 0x1000u) ?
                       (int32_t)bias_bits - 0x2000 : (int32_t)bias_bits;
        double min_lod = ((sdw1 >> 20) & 0xfffu) / 256.0;
        double max_lod = ((sdw1 >> 8) & 0xfffu) / 256.0;
        double min_lod_clamp = (dw[6] & 0xfffu) / 256.0;
        if (min_lod > max_lod) {
            return ADRENO_IR3_UNSUPPORTED;
        }
        lod += bias / 256.0;
        if (lod < min_lod) { lod = min_lod; }
        if (lod > max_lod) { lod = max_lod; }
        if (implicit || default_lod) {
            filter = lod > 0 ? xy_min : xy_mag;
        }
        if (lod < min_lod_clamp) { lod = min_lod_clamp; }
        if (lod < 0.0) { lod = 0.0; }
        if (lod > (double)miplvls) { lod = (double)miplvls; }
        for (unsigned i = 0; i < taps; i++) {
            double tap[4], along = (i + 0.5) / taps - 0.5;
            AdrenoIR3Status st = adreno_tex_sample_lod(r, &ts, &levels, filter,
                                                       lod,
                                                       u + along * axis[0],
                                                       v + along * axis[1],
                                                       offset, tap);
            if (st != ADRENO_IR3_RUNNING) {
                return st;
            }
            for (unsigned c = 0; c < 4; c++) {
                result[c] += tap[c] / taps;
            }
        }
    } else if (op == ADRENO_IR3_TEX_SAM_3D) {
        /* The layers of the one level are ARRAY_PITCH apart (fd6_layout.c). */
        uint64_t layer_bytes = (uint64_t)(dw[3] & 0x7fffffu) << 12;
        double w = adreno_tex_bits_float(lod_or_layer) * depth -
                   (filter ? 0.5 : 0.0);
        double w0 = floor(w), part = filter ? w - w0 : 0.0;

        if (((sdw0 >> 11) & 7) > 3) {
            return ADRENO_IR3_UNSUPPORTED;
        }
        if (!isfinite(w) || fabs(w0) > 1e9) {
            return ADRENO_IR3_NUMERIC_RANGE;
        }
        for (unsigned i = 0; i < 1 + filter; i++) {
            double layer[4], weight = i ? part : 1.0 - part;
            AdrenoTexSurface slice = ts;
            int32_t z;

            if (!adreno_tex_wrap_coord((sdw0 >> 11) & 7, (int32_t)w0 + (int32_t)i,
                                       (int32_t)depth, &z)) {
                continue; /* a border of zeros, as in the plane */
            }
            slice.base += layer_bytes * (uint64_t)z;
            AdrenoIR3Status st = adreno_tex_sample_2d_level(r, &slice, filter,
                                                            wrap_s, wrap_t,
                                                            u, v, layer);
            if (st != ADRENO_IR3_RUNNING) {
                return st;
            }
            for (unsigned c = 0; c < 4; c++) {
                result[c] += weight * layer[c];
            }
        }
    } else {
        /* The one level 0, whose texels the offset counts. */
        AdrenoIR3Status st = adreno_tex_sample_2d_level(r, &ts, filter,
            wrap_s, wrap_t, u + (double)offset[0] / width,
            v + (double)offset[1] / height, result);
        if (st != ADRENO_IR3_RUNNING) {
            return st;
        }
    }
    adreno_tex_apply_swizzle_f(swiz, result, out_rgba);
    return ADRENO_IR3_RUNNING;
}


typedef struct AdrenoTexImageWriter {
    bool (*write_gpu)(void *opaque, uint64_t va, const void *data, size_t bytes,
                      size_t *completed);
    void *opaque;
} AdrenoTexImageWriter;

static inline uint32_t adreno_tex_half_narrow(double value)
{
    uint32_t sign = signbit(value) ? 0x8000u : 0u;
    int exponent;

    if (isnan(value)) {
        return sign | 0x7e00u;
    }
    value = fabs(value);
    if (value >= 65520.0) {
        return sign | 0x7c00u;
    }
    if (value < 0x1p-14) {
        return sign | (uint32_t)nearbyint(value * 0x1p24);
    }
    frexp(value, &exponent);
    return sign | (((uint32_t)(exponent + 13) << 10) +
                   (uint32_t)nearbyint(ldexp(value, 11 - exponent)));
}

static inline double adreno_tex_linear_to_srgb(double c)
{
    if (c <= 0.0) {
        return 0.0;
    }
    if (c >= 1.0) {
        return 1.0;
    }
    return c <= 0.0031308 ? c * 12.92 : 1.055 * pow(c, 1.0 / 2.4) - 0.055;
}

static inline uint8_t adreno_tex_f32_to_unorm8(double value)
{
    if (isnan(value) || value <= 0.0) {
        return 0;
    }
    if (value >= 1.0) {
        return 255;
    }
    return (uint8_t)floor(value * 255.0 + 0.5);
}

static inline uint16_t adreno_tex_f32_to_unorm16(double value)
{
    if (isnan(value) || value <= 0.0) {
        return 0;
    }
    if (value >= 1.0) {
        return 65535;
    }
    return (uint16_t)floor(value * 65535.0 + 0.5);
}

static inline AdrenoIR3Status adreno_tex_image_access(
    const AdrenoTexReader *r,
    const AdrenoTexImageWriter *w,
    AdrenoIR3ImageOp op,
    uint64_t desc_va,
    unsigned dims,
    unsigned type,
    unsigned count,
    const uint32_t coord[3],
    uint32_t data[4],
    size_t *bytes_completed,
    bool *fault_write,
    size_t *bytes_transferred)
{
    uint8_t desc_raw[64];
    *bytes_completed = 0;
    *fault_write = false;
    *bytes_transferred = 0;
    if (!r->read_gpu(r->opaque, desc_va, desc_raw, sizeof(desc_raw))) {
        if (r->fault_address) {
            *r->fault_address = desc_va;
        }
        return ADRENO_IR3_GLOBAL_FAULT;
    }
    if (r->texture_bytes_read) {
        *r->texture_bytes_read += sizeof(desc_raw);
    }

    uint32_t dw[11];
    for (unsigned i = 0; i < 11; i++) {
        dw[i] = adreno_tex_little_u32(desc_raw + i * 4);
    }
    unsigned tile_mode = dw[0] & 3u;
    bool srgb = ((dw[0] >> 2) & 1u) != 0;
    uint32_t swiz[4] = {
        (dw[0] >> 4) & 7u, (dw[0] >> 7) & 7u,
        (dw[0] >> 10) & 7u, (dw[0] >> 13) & 7u,
    };
    unsigned samples = (dw[0] >> 20) & 3u;
    unsigned fmt = (dw[0] >> 22) & 0xffu;
    unsigned swap = (dw[0] >> 30) & 3u;
    uint32_t width = dw[1] & 0x7fffu;
    uint32_t height = (dw[1] >> 15) & 0x7fffu;
    uint32_t pitch = (dw[2] >> 7) & 0x3fffffu;
    unsigned tex_type = (dw[2] >> 29) & 7u;
    bool ubwc = ((dw[3] >> 28) & 1u) != 0;
    bool tile_all = ((dw[3] >> 27) & 1u) != 0;
    uint64_t base = ((uint64_t)(dw[5] & 0x1ffffu) << 32) | (dw[4] & ~UINT32_C(0x1f));
    uint32_t depth = (dw[5] >> 17) & 0x1fffu;
    uint64_t flag_base = ((uint64_t)(dw[8] & 0x1ffffu) << 32) | (dw[7] & ~UINT32_C(0x1f));
    uint32_t flag_pitch = (dw[10] & 0x7fu) << 6;

    if (op == ADRENO_IR3_IMAGE_SIZE) {
        if (tex_type == 4) {
            data[0] = dw[1] & 0x3fffffffu;
            data[1] = 1u;
            data[2] = 1u;
        } else if (tex_type == 1 || tex_type == 2 || tex_type == 3) {
            data[0] = width;
            data[1] = height;
            data[2] = depth ? depth : 1u;
        } else {
            return ADRENO_IR3_UNSUPPORTED;
        }
        *bytes_transferred = sizeof(desc_raw);
        return ADRENO_IR3_RUNNING;
    }

    unsigned ubwc_bw = 0, ubwc_bh = 0;
    unsigned bpp = adreno_tex_pixel_bytes(fmt);
    if (ubwc && bpp) {
        adreno_tex_ubwc_block_dims(bpp, &ubwc_bw, &ubwc_bh);
    }
    bool tile_ok = (tile_mode == 0) ||
                   (r->allow_ubwc && tile_mode == 3 && bpp >= 4);
    bool bgra = swap == 1 && fmt == 0x30 && !tile_mode && r->allow_driver_state;
    if (dims != 2 || tex_type != 1 || !bpp || fmt == 0x17 || fmt == 0x36 ||
        fmt == 0x46 || fmt == 0x63 ||
        fmt == 0x37 || !tile_ok || samples != 0 ||
        (srgb && fmt != 0x30) || pitch < width * bpp ||
        (swap != 0 && !bgra) || !width || !height || !pitch ||
        (ubwc && (!r->allow_ubwc || tile_mode != 3 || !flag_pitch ||
                  flag_pitch < ((uint64_t)width + ubwc_bw - 1) / ubwc_bw))) {
        return ADRENO_IR3_UNSUPPORTED;
    }
    for (unsigned i = 0; i < 4; i++) {
        if (swiz[i] > 5) {
            return ADRENO_IR3_UNSUPPORTED;
        }
    }

    AdrenoTexSurface ts = {
        .base = base, .flag_base = flag_base,
        .pitch = pitch, .flag_pitch = flag_pitch,
        .width = width, .height = height,
        .fmt = fmt, .tile_mode = tile_mode,
        .srgb = srgb, .ubwc = ubwc, .tile_all = tile_all, .bgra = bgra,
    };
    bool is_int = (type >= 2); /* U16=2, U32=3, S16=4, S32=5 */
    bool is_half = (type == 0 || type == 2 || type == 4);

    /* Never decode an integer payload as normalized or floating point. */
    if (is_int != (fmt == 0x83) || (is_int && type != 3) ||
        (op == ADRENO_IR3_IMAGE_STORE &&
         count < (fmt == 0x45 ? 2u : bpp >= 4 ? 4u : bpp))) {
        return ADRENO_IR3_UNSUPPORTED;
    }

    if (op == ADRENO_IR3_IMAGE_LOAD) {
        double f_val[4] = { 0, 0, 0, 0 };
        uint32_t u_val[4] = { 0, 0, 0, 0 };
        if (coord[0] < width && coord[1] < height) {
            AdrenoIR3Status st = adreno_tex_fetch_texel(r, &ts, coord[0],
                                                        coord[1], f_val,
                                                        u_val, is_int);
            if (st != ADRENO_IR3_RUNNING) {
                return st;
            }
            *bytes_transferred = bpp;
        }
        uint32_t out_bits[4] = { 0, 0, 0, 0 };
        if (is_int) {
            adreno_tex_apply_swizzle_u(swiz, u_val, out_bits);
            for (unsigned i = 0; i < count; i++) {
                data[i] = is_half ? (out_bits[i] & 0xffffu) : out_bits[i];
            }
        } else {
            adreno_tex_apply_swizzle_f(swiz, f_val, out_bits);
            for (unsigned i = 0; i < count; i++) {
                data[i] = is_half ?
                    adreno_tex_half_narrow(adreno_tex_bits_float(out_bits[i])) :
                    out_bits[i];
            }
        }
        return ADRENO_IR3_RUNNING;
    }

    /* ADRENO_IR3_IMAGE_STORE */
    if (!w || !w->write_gpu) {
        return ADRENO_IR3_GLOBAL_FAULT;
    }
    if (coord[0] >= width || coord[1] >= height) {
        /* Robust out-of-bounds image store is a silent no-op. */
        return ADRENO_IR3_RUNNING;
    }
    double f_in[4] = { 0.0, 0.0, 0.0, 1.0 };
    uint32_t u_in[4] = { 0, 0, 0, 1 };
    for (unsigned i = 0; i < count && i < 4; i++) {
        if (type == 0) { /* F16 */
            f_in[i] = adreno_tex_half_float(data[i] & 0xffffu);
        } else if (type == 1) { /* F32 */
            f_in[i] = adreno_tex_bits_float(data[i]);
        } else {
            u_in[i] = data[i];
        }
    }

    uint8_t raw[16] = { 0 };
    if (fmt == 0x30) {
        for (unsigned c = 0; c < 4; c++) {
            double v = (srgb && c < 3) ? adreno_tex_linear_to_srgb(f_in[c]) : f_in[c];
            raw[c] = adreno_tex_f32_to_unorm8(v);
        }
        if (bgra) {
            adreno_tex_swap_bytes(&raw[0], &raw[2]);
        }
    } else if (fmt == 0x60) {
        for (unsigned c = 0; c < 4; c++) {
            uint16_t v = adreno_tex_f32_to_unorm16(f_in[c]);
            raw[c * 2] = (uint8_t)(v & 0xffu);
            raw[c * 2 + 1] = (uint8_t)(v >> 8);
        }
    } else if (fmt == 0x45 || fmt == 0x62) {
        for (unsigned c = 0; c < bpp / 2; c++) {
            uint32_t h = adreno_tex_half_narrow(f_in[c]);
            raw[c * 2] = (uint8_t)(h & 0xffu);
            raw[c * 2 + 1] = (uint8_t)(h >> 8);
        }
    } else if (fmt == 0x82) {
        for (unsigned c = 0; c < 4; c++) {
            float fv = (float)f_in[c];
            uint32_t bits;
            memcpy(&bits, &fv, 4);
            raw[c * 4 + 0] = (uint8_t)(bits & 0xffu);
            raw[c * 4 + 1] = (uint8_t)((bits >> 8) & 0xffu);
            raw[c * 4 + 2] = (uint8_t)((bits >> 16) & 0xffu);
            raw[c * 4 + 3] = (uint8_t)((bits >> 24) & 0xffu);
        }
    } else if (fmt == 0x83) {
        for (unsigned c = 0; c < 4; c++) {
            uint32_t v = u_in[c];
            raw[c * 4 + 0] = (uint8_t)(v & 0xffu);
            raw[c * 4 + 1] = (uint8_t)((v >> 8) & 0xffu);
            raw[c * 4 + 2] = (uint8_t)((v >> 16) & 0xffu);
            raw[c * 4 + 3] = (uint8_t)((v >> 24) & 0xffu);
        }
    } else if (fmt == 0x02) {
        raw[0] = adreno_tex_f32_to_unorm8(count >= 4 ? f_in[3] : f_in[0]);
    } else if (fmt == 0x03 || fmt == 0x0f) {
        for (unsigned c = 0; c < bpp; c++) {
            raw[c] = adreno_tex_f32_to_unorm8(f_in[c]);
        }
    } else {
        return ADRENO_IR3_UNSUPPORTED;
    }

    uint64_t off = 0, block_off = 0;
    uint64_t max_bytes = UINT64_MAX - ts.base;
    if (!adreno_tex_surface_pixel_offset(ts.tile_mode, ts.pitch, max_bytes,
                                         bpp, coord[0], coord[1], &off,
                                         &block_off) ||
        off > UINT64_MAX - ts.base || bpp - 1 > UINT64_MAX - (ts.base + off)) {
        return ADRENO_IR3_BAD_MEMORY;
    }

    if (ts.ubwc) {
        uint64_t flag_off = (uint64_t)(coord[1] / ubwc_bh) * ts.flag_pitch +
                            (uint64_t)(coord[0] / ubwc_bw);
        if (flag_off > UINT64_MAX - ts.flag_base) {
            return ADRENO_IR3_BAD_MEMORY;
        }
        uint64_t flag_va = ts.flag_base + flag_off;
        uint8_t flag = 0;
        if (!r->read_gpu(r->opaque, flag_va, &flag, 1)) {
            if (r->fault_address) {
                *r->fault_address = flag_va;
            }
            return ADRENO_IR3_GLOBAL_FAULT;
        }
        size_t filled = 0;
        if (flag == 0xffu || flag == 0xfeu) {
            uint8_t fill_px[16] = { 0 }, block[256];
            adreno_tex_ubwc_fast_clear(fill_px, ts.fmt, flag);
            for (unsigned p = 0; p < 256u; p += bpp) {
                memcpy(block + p, fill_px, bpp);
            }
            size_t done = 0;
            uint64_t blk_va = ts.base + block_off;
            if (!w->write_gpu(w->opaque, blk_va, block, sizeof(block), &done) ||
                done != sizeof(block)) {
                *bytes_completed = done;
                *fault_write = true;
                if (r->fault_address) {
                    *r->fault_address = done < sizeof(block) ? blk_va + done : blk_va;
                }
                return ADRENO_IR3_GLOBAL_FAULT;
            }
            filled = sizeof(block);
        }
        /*
         * Any other flag was not written by this model: nobody initialized it,
         * and the block's texels are undefined until they are stored. A load
         * of them still fails. The renderer treats its targets the same way.
         */
        if (flag) {
            uint8_t zero_flag = 0;
            size_t done = 0;
            if (!w->write_gpu(w->opaque, flag_va, &zero_flag, 1, &done) ||
                done != 1) {
                *bytes_completed = filled + done;
                *fault_write = true;
                if (r->fault_address) {
                    *r->fault_address = flag_va;
                }
                return ADRENO_IR3_GLOBAL_FAULT;
            }
            *bytes_transferred = filled + 1;
        }
    }

    size_t done = 0;
    uint64_t pix_va = ts.base + off;
    if (!w->write_gpu(w->opaque, pix_va, raw, bpp, &done) || done != bpp) {
        *bytes_completed = *bytes_transferred + done;
        *fault_write = true;
        if (r->fault_address) {
            *r->fault_address = done < bpp ? pix_va + done : pix_va;
        }
        return ADRENO_IR3_GLOBAL_FAULT;
    }
    *bytes_transferred += bpp;
    return ADRENO_IR3_RUNNING;
}

#endif
