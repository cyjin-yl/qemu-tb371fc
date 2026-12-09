/* SPDX-License-Identifier: GPL-2.0-or-later */
/* A bounded digital 6G command engine; no panel or video producer is implied. */
#include "hw/display/qcom-sm8250-dsi-host.h"
#include <errno.h>
#include <stdio.h>
#include <string.h>

#define R(s, off) ((s)->regs[(off) / 4])
#define B(n) (UINT32_C(1) << (n))

/* Only named, source-used words have an owner. Holes remain bus errors. */
const QcomDsiHostRegisterDef qcom_dsi_host_registers[] = {
    {0x000, 0}, {0x004, 0x011001f7}, {0x008, 0x8000001f},
    {0x00c, 0xffff7789}, {0x010, 0x13119333}, {0x020, 0x00007111},
    {0x024, UINT32_MAX}, {0x028, UINT32_MAX}, {0x02c, UINT32_MAX},
    {0x030, UINT32_MAX}, {0x034, UINT32_MAX}, {0x038, UINT32_MAX},
    {0x03c, B(31) | B(28) | B(26)}, {0x040, 0x00f7111f},
    {0x044, 0x0001ffff}, {0x048, UINT32_MAX}, {0x04c, UINT32_MAX},
    {0x058, 0xffff033f}, {0x05c, UINT32_MAX},
    {0x060, 0xffff033f}, {0x064, UINT32_MAX},
    {0x068, UINT32_MAX}, {0x06c, 0}, {0x070, 0}, {0x074, 0}, {0x078, 0},
    {0x084, 0x80001377}, {0x090, 1}, {0x0a8, 0},
    {0x0ac, B(24) | B(28)}, {0x0b0, 7}, {0x0b4, 0x00011111},
    {0x0b8, UINT32_MAX}, {0x0bc, 0x100fffff}, {0x0c0, 0x111},
    /* Mainline writes bit 10 in 0x13ff3fe0. Retain that mask bit; this
     * reference has no invented error source assigned to it. */
    {0x0c4, 0x00003f3f}, {0x0cc, 0x11}, {0x10c, 0x7fffffff},
    {0x110, DSIH_IRQ_STATUS_MASK | DSIH_IRQ_ENABLE_MASK},
    {0x118, 1}, {0x11c, 0x23f}, {0x120, 0x1f7ff}, {0x12c, B(24) | B(0)},
    {0x180, 1}, {0x1b8, 0x001177ff}, {0x1bc, 0xffff033f},
    {0x1d4, 1}, {0x1f0, UINT32_MAX}, {0x1f4, 0},
    {0x2a0, 0xffff3ff1}, {0x2a8, 0x3ff13ff1}, {0x2ac, UINT32_MAX},
    {0x2d8, 1},
};
const size_t qcom_dsi_host_register_count =
    sizeof(qcom_dsi_host_registers) / sizeof(qcom_dsi_host_registers[0]);

static const QcomDsiHostRegisterDef *reg_def(uint32_t offset)
{
    size_t i;
    for (i = 0; i < qcom_dsi_host_register_count; i++) {
        if (qcom_dsi_host_registers[i].offset == offset) {
            return &qcom_dsi_host_registers[i];
        }
    }
    return NULL;
}

static void reason(QcomDsiHost *s, const char *why)
{
    snprintf(s->error, sizeof(s->error), "%s", why);
}

static void discard_transaction(QcomDsiHost *s)
{
    s->phase = DSIH_IDLE;
    s->deadline_ns = -1;
    s->staged_length = 0;
    s->staged_packets = 0;
    s->staged_wire_bytes = 0;
    s->staged_bta = false;
}

bool qcom_dsi_host_accessible(const QcomDsiHost *s)
{
    return s->input.power_known && s->input.power_on && s->input.hz[DSIH_IFACE];
}

static bool link_available(const QcomDsiHost *s)
{
    return qcom_dsi_host_accessible(s) && s->input.phy_ready &&
        s->input.hz[DSIH_BUS] && s->input.hz[DSIH_BYTE] &&
        s->input.hz[DSIH_BYTE_INTF] && s->input.hz[DSIH_ESC] &&
        !(R(s, DSIH_PHY_RESET) & B(0)) && !R(s, DSIH_RESET);
}

static unsigned lanes(const QcomDsiHost *s)
{
    switch ((R(s, DSIH_CTRL) >> 4) & 15) {
    case 1: return 1;
    case 3: return 2;
    case 7: return 3;
    case 15: return 4;
    default: return 0;
    }
}

static uint32_t error_sources(const QcomDsiHost *s)
{
    uint32_t bits = 0;
    if (R(s, DSIH_FIFO) & B(10)) { bits |= B(9); }
    if (R(s, DSIH_TIMEOUT) & B(0)) { bits |= B(6); }
    if (R(s, DSIH_TIMEOUT) & B(4)) { bits |= B(5); }
    if (R(s, DSIH_TIMEOUT) & B(8)) { bits |= B(7); }
    if (R(s, DSIH_PHY_ERR) & B(8)) { bits |= B(23); }
    if (R(s, DSIH_CLK_STATUS) & B(16)) { bits |= B(28); }
    if (R(s, DSIH_STATUS) & B(31)) { bits |= B(8); }
    if (R(s, DSIH_ACK_ERR)) { bits |= B(4); }
    return bits;
}

static void refresh_error(QcomDsiHost *s)
{
    if (error_sources(s) & ~R(s, DSIH_ERR_MASK)) {
        s->irq_status |= DSIH_IRQ_ERROR;
    }
}

bool qcom_dsi_host_irq(QcomDsiHost *s)
{
    refresh_error(s);
    return qcom_dsi_host_accessible(s) &&
        (s->irq_status & (s->irq_enable >> 1));
}

bool qcom_dsi_host_phy_reset(const QcomDsiHost *s)
{
    return !!(R(s, DSIH_PHY_RESET) & B(0));
}

void qcom_dsi_host_reset(QcomDsiHost *s, uint32_t hw_version)
{
    const QcomDsiHostPanelOps *panel_ops = s->panel_ops;
    void *panel_opaque = s->panel_opaque;
    unsigned panel_bank = s->panel_bank;

    memset(s, 0, sizeof(*s));
    s->hw_version = hw_version;
    s->deadline_ns = -1;
    s->panel_ops = panel_ops;
    s->panel_opaque = panel_opaque;
    s->panel_bank = panel_bank;
    /* Reference power-on state. This is not a sampled silicon reset image. */
    R(s, DSIH_ERR_MASK) = 0x7ffffbff;
}

void qcom_dsi_host_bind_panel(QcomDsiHost *s, unsigned bank,
                              const QcomDsiHostPanelOps *ops, void *opaque)
{
    s->panel_bank = bank;
    s->panel_ops = ops;
    s->panel_opaque = opaque;
}

void qcom_dsi_host_set_inputs(QcomDsiHost *s, const QcomDsiHostInputs *in)
{
    bool changed = false;
    unsigned i;
    if (s->phase != DSIH_IDLE) {
        for (i = 0; i < QCOM_DSI_HOST_CLOCKS; i++) {
            /* Pixel clocks do not clock the independent command serializer. */
            if (i != DSIH_PIXEL && s->input.hz[i] != in->hz[i]) {
                changed = true;
            }
        }
    }
    s->input = *in;
    if (s->phase != DSIH_IDLE && (!link_available(s) || changed)) {
        R(s, DSIH_CLK_STATUS) |= B(16);
        if (!in->phy_ready) { R(s, DSIH_PHY_ERR) |= B(8); }
        reason(s, "command aborted by supplier loss or rate change");
        discard_transaction(s);
        refresh_error(s);
    }
}

static uint32_t clock_status(const QcomDsiHost *s)
{
    uint32_t status = R(s, DSIH_CLK_STATUS), gates = R(s, DSIH_CLK_CTRL);
    if (s->input.hz[DSIH_BUS] && (gates & B(1))) { status |= B(0) | B(1); }
    if (s->input.hz[DSIH_IFACE] && (gates & B(0))) { status |= B(2) | B(3); }
    if (s->input.hz[DSIH_BYTE] && (gates & B(3))) { status |= B(4) | B(5); }
    if (s->input.hz[DSIH_BYTE] && (gates & B(4))) { status |= B(6) | B(7); }
    if (s->input.hz[DSIH_ESC] && (gates & B(5))) { status |= B(8); }
    if (s->input.hz[DSIH_PIXEL] && (gates & B(2))) { status |= B(9) | B(10); }
    return status;
}

int qcom_dsi_host_read(QcomDsiHost *s, uint32_t offset, uint32_t *value)
{
    unsigned n;
    if (!reg_def(offset)) { return -ENOENT; }
    if (!qcom_dsi_host_accessible(s)) { return -EACCES; }
    switch (offset) {
    case DSIH_HW_VERSION: *value = s->hw_version; break;
    case DSIH_VERSION: *value = 0x03000000; break;
    case DSIH_STATUS:
        *value = R(s, offset);
        if (s->phase != DSIH_IDLE) { *value |= B(0) | B(1) | B(4); }
        break;
    case DSIH_FIFO:
        *value = R(s, offset);
        if (s->phase == DSIH_IDLE) {
            *value |= B(12) | B(16) | B(20) | B(24) | B(28);
        }
        break;
    case DSIH_INTR:
        refresh_error(s);
        *value = s->irq_status | s->irq_enable;
        break;
    case DSIH_LANE_STATUS:
        n = lanes(s);
        *value = 0;
        if (s->input.phy_ready && !(R(s, DSIH_PHY_RESET) & B(0))) {
            uint32_t live = ((1u << n) - 1) | B(4);
            *value = live << 8; /* No ULPS request is implemented. */
            if (s->phase == DSIH_IDLE) {
                *value |= live;
                if (R(s, DSIH_LANE_CTRL) & B(28)) { *value &= ~B(4); }
            }
        }
        break;
    case DSIH_CLK_STATUS: *value = clock_status(s); break;
    default: *value = R(s, offset); break;
    }
    return 0;
}

static int packet_kind(uint8_t type)
{
    /* The MIPI data-type lists come from Linux include/video/mipi_display.h.
     * Pixel-stream data types belong to the video/MDP producer, not CMD DMA. */
    switch (type) {
    case 0x03: case 0x13: case 0x23: /* generic short write */
    case 0x04: case 0x14: case 0x24: /* generic read */
    case 0x05: case 0x15: case 0x06: /* DCS write/read */
    case 0x07: case 0x08: case 0x16: case 0x37:
    case 0x02: case 0x12: case 0x22: case 0x32:
        return 0;
    case 0x29: case 0x39: case 0x0a: /* generic/DCS long, PPS */
    case 0x09: case 0x19: /* null / blanking packets */
        return 1;
    default:
        return -1;
    }
}

static uint16_t packet_crc(const uint8_t *data, size_t length)
{
    uint16_t crc = 0xffff;
    size_t i;
    unsigned b;
    for (i = 0; i < length; i++) {
        crc ^= data[i];
        for (b = 0; b < 8; b++) {
            crc = (crc >> 1) ^ ((crc & 1) ? 0x8408 : 0);
        }
    }
    return crc;
}

static bool parse_packets(QcomDsiHost *s)
{
    uint32_t p = 0;
    while (p < s->staged_length) {
        uint8_t *h = s->staged + p;
        unsigned type = h[2] & 0x3f;
        unsigned flags = h[3];
        uint32_t payload = h[0] | (uint32_t)h[1] << 8;
        uint32_t size;
        int kind = packet_kind(type);
        bool read = type == 0x04 || type == 0x14 || type == 0x24 || type == 0x06;
        if (kind < 0 || (flags & 0x1f) || !!(flags & 0x40) != kind ||
            (type == 0x39 && !payload) ||
            (read && !(flags & 0x20))) {
            reason(s, "invalid command packet data type or header flags");
            return false;
        }
        if (!kind) { payload = 0; }
        size = (payload + 7) & ~3u;
        if (size > s->staged_length - p ||
            ((flags & 0x80) && size != s->staged_length - p) ||
            (!(flags & 0x80) && size == s->staged_length - p) ||
            ((flags & 0x20) && !(flags & 0x80))) {
            reason(s, "command length or final-packet boundary is invalid");
            return false;
        }
        s->staged_packets++;
        s->staged_wire_bytes += payload + (kind ? 6 : 4);
        s->staged_bta |= !!(flags & 0x20);
        s->staged_last_header = (uint32_t)h[2] | (uint32_t)h[0] << 8 |
                                (uint32_t)h[1] << 16;
        s->staged_last_crc = kind ? packet_crc(h + 4, payload) : 0;
        p += size;
    }
    return p == s->staged_length && s->staged_packets;
}

static bool deadline(QcomDsiHost *s, int64_t now, uint64_t cycles, uint64_t hz)
{
    uint64_t duration;
    if (now < 0 || !hz || cycles > UINT64_MAX / 1000000000u) { return false; }
    duration = cycles * 1000000000u / hz;
    if (cycles * 1000000000u % hz) { duration++; }
    if (!duration) { duration = 1; }
    if (duration > INT64_MAX || now > INT64_MAX - (int64_t)duration) { return false; }
    s->deadline_ns = now + duration;
    return true;
}

static void command_error(QcomDsiHost *s, const char *why)
{
    reason(s, why);
    R(s, DSIH_FIFO) |= B(10);
    discard_transaction(s);
    refresh_error(s);
}

static void start_command(QcomDsiHost *s, int64_t now,
                          const QcomDsiHostOps *ops, void *opaque)
{
    uint32_t len = R(s, DSIH_DMA_LEN), base = R(s, DSIH_DMA_BASE), p;
    uint32_t ctrl = R(s, DSIH_CTRL);
    uint64_t cycles, hz;
    if (s->phase != DSIH_IDLE) {
        R(s, DSIH_STATUS) |= B(31);
        reason(s, "command trigger while the engine is busy");
        refresh_error(s);
        return;
    }
    if (!link_available(s) || (ctrl & 0x105) != 0x105 || !lanes(s) ||
        (R(s, DSIH_CLK_CTRL) & 0x3b) != 0x3b) {
        R(s, DSIH_PHY_ERR) |= B(8);
        reason(s, "command requires active clocks, PHY, lanes and controller");
        refresh_error(s);
        return;
    }
    if ((R(s, DSIH_DMA_CTRL) & (B(31) | B(28))) != B(28) ||
        (R(s, DSIH_TRIG_CTRL) & 7) != 4 || R(s, 0x2d8)) {
        command_error(s, "only independent D-PHY software-triggered memory DMA is supported");
        return;
    }
    if (!len || (len & 3) || (base & 3) || len > QCOM_DSI_HOST_MAX_DMA ||
        (uint64_t)base + len > UINT64_C(0x100000000)) {
        command_error(s, "unaligned, empty, overflowing or excessive command DMA");
        return;
    }
    discard_transaction(s);
    s->staged_length = len;
    s->staged_lp = !!(R(s, DSIH_DMA_CTRL) & B(26));
    if (!ops || !ops->dma_read) {
        s->dma_faults++;
        command_error(s, "DMA address space is unavailable");
        return;
    }
    for (p = 0; p < len;) {
        size_t chunk = len - p > 1024 ? 1024 : len - p;
        size_t got = ops->dma_read(opaque, (uint64_t)base + p, s->staged + p, chunk);
        if (got > chunk) { got = 0; }
        s->dma_bytes += got;
        if (got != chunk) {
            s->dma_faults++;
            command_error(s, "command DMA translation or memory access failed");
            return;
        }
        p += chunk;
    }
    if (!parse_packets(s)) {
        R(s, DSIH_FIFO) |= B(10);
        discard_transaction(s);
        refresh_error(s);
        return;
    }
    if (R(s, DSIH_EOT) & 1) { s->staged_wire_bytes += 4; }
    if (s->staged_lp) {
        /* Driver documents the LP bit rate as half the escape clock. */
        cycles = (uint64_t)s->staged_wire_bytes * 16;
        hz = s->input.hz[DSIH_ESC];
    } else {
        cycles = (s->staged_wire_bytes + lanes(s) - 1) / lanes(s);
        hz = s->input.hz[DSIH_BYTE];
    }
    if (!deadline(s, now, cycles, hz)) {
        command_error(s, "command transmission deadline cannot be represented");
        return;
    }
    s->phase = DSIH_TRANSMIT;
    s->error[0] = 0;
}

void qcom_dsi_host_advance(QcomDsiHost *s, int64_t now)
{
    if (s->phase == DSIH_IDLE || now < s->deadline_ns) { return; }
    if (!link_available(s) || (R(s, DSIH_CTRL) & 0x105) != 0x105 ||
        !lanes(s) || (R(s, DSIH_CLK_CTRL) & 0x3b) != 0x3b) {
        R(s, DSIH_CLK_STATUS) |= B(16);
        reason(s, "command lost its suppliers before completion");
        discard_transaction(s);
        refresh_error(s);
        return;
    }
    if (s->phase == DSIH_TRANSMIT) {
        uint8_t resp[16] = { 0 };
        size_t resp_len = 0;

        s->packets_transmitted += s->staged_packets;
        s->wire_bytes_transmitted += s->staged_wire_bytes;
        s->last_header = s->staged_last_header;
        s->last_crc = s->staged_last_crc;
        if (s->panel_ops && s->panel_ops->packet_tx) {
            resp_len = s->panel_ops->packet_tx(s->panel_opaque, s->panel_bank,
                                               s->staged, s->staged_length,
                                               s->staged_bta, resp);
            if (resp_len > sizeof(resp)) {
                resp_len = sizeof(resp);
            }
        }
        if (s->staged_bta) {
            if (resp_len > 0) {
                unsigned words = (unsigned)((resp_len + 3u) >> 2);
                for (unsigned i = 0; i < 4; i++) {
                    R(s, DSIH_RDBK0 + i * 4) = 0;
                }
                for (unsigned w = 0; w < words; w++) {
                    uint32_t be = ((uint32_t)resp[w * 4] << 24) |
                                  ((uint32_t)resp[w * 4 + 1] << 16) |
                                  ((uint32_t)resp[w * 4 + 2] << 8) |
                                  (uint32_t)resp[w * 4 + 3];
                    R(s, DSIH_RDBK0 + (words - 1 - w) * 4) = be;
                }
                s->completed_transfers++;
                s->irq_status |= DSIH_IRQ_DMA | DSIH_IRQ_BTA;
                discard_transaction(s);
                return;
            }
            uint32_t cycles = R(s, DSIH_LP_TIMER) >> 16;
            /* Explicit reference timeout policy when software leaves zero;
             * neither this interval nor a response is a silicon observation. */
            if (!cycles) { cycles = 1024; }
            s->phase = DSIH_WAIT_BTA;
            if (!deadline(s, s->deadline_ns, cycles, s->input.hz[DSIH_ESC])) {
                command_error(s, "BTA deadline cannot be represented");
                return;
            }
            if (now < s->deadline_ns) { return; }
        } else {
            s->completed_transfers++;
            s->irq_status |= DSIH_IRQ_DMA;
            discard_transaction(s);
            return;
        }
    }
    /* No endpoint is attached. Never synthesize ACK, readback or DMA_DONE. */
    s->bta_timeouts++;
    R(s, DSIH_TIMEOUT) |= B(8);
    reason(s, "BTA timed out: no peripheral response producer is attached");
    discard_transaction(s);
    refresh_error(s);
}

static void software_reset(QcomDsiHost *s)
{
    unsigned i;
    discard_transaction(s);
    s->irq_status = s->ack_clear = 0;
    R(s, DSIH_STATUS) = R(s, DSIH_FIFO) = R(s, DSIH_ACK_ERR) = 0;
    R(s, DSIH_PHY_ERR) = R(s, DSIH_TIMEOUT) = R(s, DSIH_CLK_STATUS) = 0;
    for (i = 0; i < 4; i++) { R(s, DSIH_RDBK0 + i * 4) = 0; }
    R(s, DSIH_RDBK_CTRL) = 0;
    s->error[0] = 0;
    /* Linux programs timing before this reset; configuration is retained. */
}

int qcom_dsi_host_write(QcomDsiHost *s, uint32_t offset, uint32_t value,
                        int64_t now, const QcomDsiHostOps *ops, void *opaque)
{
    const QcomDsiHostRegisterDef *def = reg_def(offset);
    if (!def) { return -ENOENT; }
    if (!qcom_dsi_host_accessible(s)) { return -EACCES; }
    if (!def->write_mask || (value & ~def->write_mask)) { return -EINVAL; }
    switch (offset) {
    case DSIH_STATUS: case DSIH_FIFO: case DSIH_PHY_ERR:
    case DSIH_TIMEOUT: case DSIH_CLK_STATUS:
        /* Linux writes the complete observed word. Read-only busy/empty/
         * carrier fields are derived, not stored, so their writeback cannot
         * clear them or manufacture an event. */
        R(s, offset) &= ~value;
        break;
    case DSIH_ACK_ERR:
        if (value) { s->ack_clear = value & R(s, offset); }
        else { R(s, offset) &= ~s->ack_clear; s->ack_clear = 0; }
        break;
    case DSIH_INTR:
        s->irq_enable = value & DSIH_IRQ_ENABLE_MASK;
        s->irq_status &= ~(value & DSIH_IRQ_STATUS_MASK);
        break;
    case DSIH_TRIG_DMA:
        if (value) { start_command(s, now, ops, opaque); }
        break;
    case DSIH_RESET:
        /* Preserve the pre-machine-profile global-only reset contract.
         * This accepts a controller reset, not a fabricated bus carrier or
         * PHY readiness. The machine profile retains both clock checks. */
        if (value && ((R(s, DSIH_CTRL) & 1) ||
                      (!s->legacy_sw_reset_reference &&
                       (!s->input.hz[DSIH_BUS] ||
                        (R(s, DSIH_CLK_CTRL) & 0x3f) != 0x3f)))) {
            reason(s, "software reset requires disabled controller and running clocks");
            return -EINVAL;
        }
        if (value) { software_reset(s); }
        R(s, offset) = value;
        break;
    case DSIH_PHY_RESET:
        R(s, offset) = value;
        /* Public vendor reset writes BIT(24) | BIT(0). Preserve bit 24,
         * but only the documented reset bit drives the physical reset wire. */
        if (value & B(0)) {
            discard_transaction(s);
            s->irq_status &= ~(DSIH_IRQ_DMA | DSIH_IRQ_BTA);
        }
        break;
    case DSIH_RDBK_CTRL:
        R(s, offset) = value;
        if (value) {
            unsigned i;
            for (i = 0; i < 4; i++) { R(s, DSIH_RDBK0 + i * 4) = 0; }
        }
        break;
    case DSIH_CTRL: {
        uint32_t old = R(s, offset);
        bool abort = s->phase != DSIH_IDLE &&
            ((value & 0x105) != 0x105 || ((old ^ value) & 0xf0));
        R(s, offset) = value;
        if (!(value & 1)) {
            discard_transaction(s);
        } else if (abort) {
            R(s, DSIH_PHY_ERR) |= B(8);
            if (!(value & B(8))) { R(s, DSIH_CLK_STATUS) |= B(16); }
            discard_transaction(s);
            reason(s, "command aborted by controller clock/mode/lane change");
        } else if (value & B(1)) {
            reason(s, "video configuration stored; no DPU video producer is attached");
        }
        break;
    }
    case DSIH_CLK_CTRL:
        R(s, offset) = value;
        if (s->phase != DSIH_IDLE && (value & 0x3b) != 0x3b) {
            R(s, DSIH_CLK_STATUS) |= B(16);
            discard_transaction(s);
            reason(s, "command aborted by internal clock gating");
        }
        break;
    default:
        R(s, offset) = value;
        break;
    }
    refresh_error(s);
    return 0;
}
