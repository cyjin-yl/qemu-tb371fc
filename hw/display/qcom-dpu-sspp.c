/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Native SM8250 SSPP linear source fetch.
 *
 * Register encoding: the TB371FC vendor sde_hw_sspp.c and sde_formats.c at
 * android_kernel_lenovo_tb371fc commit 9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1.
 * Pipe bases: the captured qcom,sde-kms qcom,sde-sspp-off property.
 *
 * This is a source-fetch datapath, not an alternate framebuffer. All pixel
 * values come from the caller's DPU DMA address space. No frame, interrupt,
 * DSC readiness or panel response is generated here.
 */
#ifdef QCOM_DPU_SSPP_STANDALONE
#include <stdio.h>
#include <string.h>
#else
#include "qemu/osdep.h"
#endif
#include "hw/display/qcom-dpu-sspp.h"

enum {
    SRC_SIZE = 0x00, SRC_XY = 0x08,
    OUT_SIZE = 0x0c, OUT_XY = 0x10, SRC0_ADDR = 0x14,
    YSTRIDE0 = 0x24, SRC_FORMAT = 0x30, UNPACK = 0x34,
    OP_MODE = 0x38, EXCL_RECT = 0x40, PRE_DOWNSCALE = 0x50,
    DECIMATION = 0xb4, MULTIRECT = 0x170,
};

static int fail(QcomDpuSsppResult *r, const char *error)
{
    snprintf(r->error, sizeof(r->error), "%s", error);
    return -1;
}

static bool valid_base(uint32_t base)
{
    static const uint32_t bases[] = {
        0x5000, 0x7000, 0x9000, 0xb000,
        0x25000, 0x27000, 0x29000, 0x2b000,
    };
    unsigned i;

    for (i = 0; i < sizeof(bases) / sizeof(bases[0]); i++) {
        if (base == bases[i]) {
            return true;
        }
    }
    return false;
}

static int validate_plane(const QcomDpuSsppPlane *p, QcomDpuSsppResult *r)
{
    uint64_t end;
    unsigned i, seen = 0;

    if (!valid_base(p->source_base) || !p->width || !p->height ||
        p->width > 0x3fff || p->height > 0x3fff ||
        p->source_x > 0x3fff || p->source_y > 0x3fff) {
        return fail(r, "invalid SSPP pipe or source rectangle");
    }
    if ((uint32_t)p->source_x + p->width > 0x3fff ||
        (uint32_t)p->source_y + p->height > 0x3fff ||
        p->stride > 0xffff ||
        p->stride < ((uint32_t)p->source_x + p->width) * 4) {
        return fail(r, "SSPP crop exceeds stride or source coordinate range");
    }
    end = (uint64_t)p->buffer_address +
          ((uint64_t)p->source_y + p->height - 1) * p->stride +
          ((uint64_t)p->source_x + p->width) * 4;
    if (end > UINT64_C(0x100000000)) {
        return fail(r, "SSPP source exceeds supported 32-bit IOVA aperture");
    }
    for (i = 0; i < 4; i++) {
        if (p->unpack[i] > 3 || (seen & (1u << p->unpack[i]))) {
            return fail(r, "unsupported SSPP component unpack pattern");
        }
        seen |= 1u << p->unpack[i];
    }
    return 0;
}

int qcom_dpu_sspp_decode(const QcomDpuSsppOps *ops, void *opaque,
                        uint32_t base, QcomDpuSsppPlane *plane,
                        QcomDpuSsppResult *r)
{
    static const uint32_t offsets[] = {
        SRC_SIZE, SRC_XY, OUT_SIZE, OUT_XY, SRC0_ADDR, YSTRIDE0,
        SRC_FORMAT, UNPACK, OP_MODE, EXCL_RECT, PRE_DOWNSCALE,
        DECIMATION, MULTIRECT,
    };
    uint32_t v[sizeof(offsets) / sizeof(offsets[0])];
    QcomDpuSsppPlane p = { 0 };
    unsigned i;

    if (!r) {
        return -1;
    }
    memset(r, 0, sizeof(*r));
    if (!ops || !ops->reg_read32 || !plane || !valid_base(base)) {
        return fail(r, "missing SSPP register interface or invalid pipe base");
    }
    for (i = 0; i < sizeof(offsets) / sizeof(offsets[0]); i++) {
        if (ops->reg_read32(opaque, base + offsets[i], &v[i])) {
            r->fault_address = base + offsets[i];
            return fail(r, "SSPP register read failed");
        }
    }
    /* 8-bit G,B,R,A; four unpacked bytes; tight packing; 4 B/pixel.
     * Only SRCC3_EN may differ. Reject tiled/UBWC, YUV, ROT90, DX,
     * solid fill, additional planes and all unimplemented format bits. */
    if ((v[6] & ~UINT32_C(0x100)) != UINT32_C(0x236ff)) {
        return fail(r, "SSPP format is not supported linear 8-bit RGBA/XRGB");
    }
    /* PE_OVERRIDE is a source-fetch configuration bit. Pixel extension
     * is consumed by a subsequent scaler, which is not implemented here. */
    if (v[8] & ~UINT32_C(0x80006000)) {
        return fail(r, "unsupported SSPP source operation");
    }
    if (v[9] || v[10] || v[11] || v[12]) {
        return fail(r, "SSPP exclusion, pre-downscale, decimation or multirect");
    }
    if (v[0] != v[2]) {
        return fail(r, "SSPP scaling is not implemented");
    }
    p.source_base = base;
    p.width = v[0];
    p.height = v[0] >> 16;
    p.source_x = v[1];
    p.source_y = v[1] >> 16;
    p.output_x = v[3];
    p.output_y = v[3] >> 16;
    p.buffer_address = v[4];
    p.stride = v[5] & 0xffff;
    p.alpha_enabled = (v[6] & 0x100) != 0;
    p.flip_x = (v[8] & (1u << 13)) != 0;
    p.flip_y = (v[8] & (1u << 14)) != 0;
    for (i = 0; i < 4; i++) {
        p.unpack[i] = v[7] >> (i * 8);
    }
    if (validate_plane(&p, r)) {
        return -1;
    }
    *plane = p;
    return 0;
}

typedef struct SsppRectView {
    const QcomDpuSsppOps *ops;
    void *opaque;
    uint32_t base;
    unsigned rectangle;
} SsppRectView;

static int rect_read(void *opaque, uint32_t address, uint32_t *value)
{
    SsppRectView *v = opaque;
    uint32_t off = address - v->base;
    int ret;

    /* The selected rectangle is decoded by the unchanged solo datapath.
     * This is a register-bank selection, not a change to guest registers. */
    if (off == MULTIRECT) {
        *value = 0;
        return 0;
    }
    if (v->rectangle) {
        switch (off) {
        case SRC_SIZE: off = 0x16c; break;
        case SRC_XY: off = 0x168; break;
        case OUT_SIZE: off = 0x160; break;
        case OUT_XY: off = 0x164; break;
        case SRC0_ADDR: off = 0x18; break;
        case SRC_FORMAT: off = 0x174; break;
        case UNPACK: off = 0x178; break;
        case OP_MODE: off = 0x17c; break;
        default: break;
        }
    }
    ret = v->ops->reg_read32(v->opaque, v->base + off, value);
    if (!ret && v->rectangle && off == YSTRIDE0) {
        *value >>= 16;
    }
    return ret;
}

int qcom_dpu_sspp_decode_rect(const QcomDpuSsppOps *ops, void *opaque,
                             uint32_t base, unsigned rectangle,
                             QcomDpuSsppPlane *plane,
                             QcomDpuSsppResult *r)
{
    SsppRectView view = { ops, opaque, base, rectangle };
    const QcomDpuSsppOps selected = { .reg_read32 = rect_read };
    uint32_t mode;

    if (!r) {
        return -1;
    }
    memset(r, 0, sizeof(*r));
    if (!ops || !ops->reg_read32 || !plane || rectangle > 1 ||
        !valid_base(base)) {
        return fail(r, "invalid SSPP rectangle interface");
    }
    if (ops->reg_read32(opaque, base + MULTIRECT, &mode)) {
        r->fault_address = base + MULTIRECT;
        return fail(r, "SSPP multirect register read failed");
    }
    if ((mode & ~3u) || (mode && !(mode & (1u << rectangle))) ||
        (!mode && rectangle)) {
        return fail(r, "SSPP rectangle is inactive or not parallel");
    }
    return qcom_dpu_sspp_decode(&selected, &view, base, plane, r);
}

int qcom_dpu_sspp_read_line(const QcomDpuSsppOps *ops, void *opaque,
                           const QcomDpuSsppPlane *p, uint32_t line,
                           uint8_t *rgba, size_t rgba_bytes,
                           QcomDpuSsppResult *r)
{
    uint64_t row;
    uint32_t x;

    if (!r) {
        return -1;
    }
    memset(r, 0, sizeof(*r));
    if (!ops || !ops->dma_read || !p || !rgba) {
        return fail(r, "missing SSPP DMA interface or output buffer");
    }
    if (validate_plane(p, r)) {
        return -1;
    }
    if (line >= p->height || rgba_bytes < (size_t)p->width * 4) {
        return fail(r, "SSPP line or output buffer is out of range");
    }
    row = (uint64_t)p->buffer_address +
          ((uint64_t)p->source_y +
           (p->flip_y ? p->height - 1 - line : line)) * p->stride;
    for (x = 0; x < p->width; x++) {
        uint8_t source[4], component[4];
        uint64_t address = row +
            ((uint64_t)p->source_x + (p->flip_x ? p->width - 1 - x : x)) * 4;
        size_t n = ops->dma_read(opaque, address, source, sizeof(source));
        unsigned j;

        if (n > sizeof(source)) {
            r->fault_address = address;
            return fail(r, "SSPP DMA callback returned an invalid length");
        }
        r->dma_bytes_read += n;
        if (n != sizeof(source)) {
            r->fault_address = address + n;
            return fail(r, "SSPP source DMA fault");
        }
        for (j = 0; j < 4; j++) {
            component[p->unpack[j]] = source[j];
        }
        rgba[4 * x + 0] = component[2]; /* C2_R_Cr */
        rgba[4 * x + 1] = component[0]; /* C0_G_Y */
        rgba[4 * x + 2] = component[1]; /* C1_B_Cb */
        rgba[4 * x + 3] = p->alpha_enabled ? component[3] : 255;
        r->pixels_read++;
    }
    return 0;
}
