/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * SM8250 DSI v2.4 step-0 digital reference, physical (6G-shifted) offsets.
 * Protocol sources: Linux v6.12.114 dsi_host.c/dsi.xml and Qualcomm's
 * dsi_ctrl_hw_cmn.c at OnePlusOSS commit 98719830b0de5584f5588bbe9f4c8304d97a64c6.
 * This core performs register and TX descriptor work, not analog PHY or pixels.
 */
#include "hw/display/qcom-sm8250-dsi-host.h"
#include <errno.h>
#include <stdio.h>
#include <string.h>

#define B(n) (UINT32_C(1) << (n))
#define R(s, r) ((s)->reg[(r) / 4])
#define FIFO_ERRORS (B(0) | B(3) | B(7) | B(10) | B(14) | B(18) | B(19) | \
                     B(22) | B(23) | B(26) | B(27) | B(30) | B(31))
#define FIFO_EMPTY (B(12) | B(16) | B(20) | B(24) | B(28))
#define ACK_ERRORS (UINT32_C(0xffff) | B(16) | B(17) | B(20) | B(23) | B(24))
#define TIMEOUT_ERRORS (B(0) | B(4) | B(8))
#define PHY_ERRORS (B(0) | B(4) | B(8) | B(12) | B(16))

typedef struct DsiConfigWord {
    uint16_t offset;
    uint32_t mask;
} DsiConfigWord;

/* Named configuration storage only. Trigger/status words have separate logic.
 * Accepting a video/DSC configuration does not execute that unsupported path. */
static const DsiConfigWord config[] = {
    { DSIH_CTRL, B(24) | B(20) | 0x1f7 },
    { 0x010, B(28) | B(25) | B(24) | B(20) | B(16) |
               B(15) | B(12) | 0x333 },
    { 0x014, UINT32_MAX }, { 0x018, UINT32_MAX }, { 0x01c, UINT32_MAX },
    { 0x020, 0x7111 },
    { 0x024, UINT32_MAX }, { 0x028, UINT32_MAX }, { 0x02c, UINT32_MAX },
    { 0x030, UINT32_MAX }, { 0x034, UINT32_MAX }, { 0x038, UINT32_MAX },
    { DSIH_DMA_CTRL, 0xf5000000 },
    { 0x040, 0x00f7111f }, { 0x044, 0x1ffff },
    { DSIH_DMA_BASE, UINT32_MAX }, { DSIH_DMA_LEN, 0x00ffffff },
    { 0x050, 0x001100ff }, { 0x054, UINT32_MAX },
    { 0x058, 0xffff033f }, { 0x05c, UINT32_MAX },
    { 0x060, 0xffff033f }, { 0x064, UINT32_MAX },
    { DSIH_TRIGGER_CTRL, 0x80001377 },
    { DSIH_LANE_CTRL, B(28) | B(24) }, { 0x0b0, 0x7777 },
    { 0x0b8, UINT32_MAX }, { 0x0bc, 0x100fffff },
    { 0x0c4, 0x3f3f }, { 0x0cc, 0x11 },
    { DSIH_ERROR_MASK, UINT32_MAX },
    { DSIH_CLOCK_CTRL, 0x00300b3f },
    { 0x180, 1 }, { 0x1b8, 0x001177ff },
    { 0x1bc, 0xffff033f }, { 0x1c0, UINT32_MAX },
    { DSIH_SCRATCH0, UINT32_MAX }, { 0x1f8, UINT32_MAX },
    { 0x1fc, UINT32_MAX },
    { 0x2a0, 0xffff3ff1 }, { 0x2a8, 0x3ff13ff1 },
    { 0x2ac, UINT32_MAX }, { DSIH_CPHY_CTRL, 1 },
};

static int fail(QcomDsiHostCore *s, const char *reason, int code)
{
    snprintf(s->error, sizeof(s->error), "%s", reason);
    return -code;
}

static const DsiConfigWord *word(uint32_t offset)
{
    size_t i;
    for (i = 0; i < sizeof(config) / sizeof(config[0]); i++) {
        if (config[i].offset == offset) {
            return &config[i];
        }
    }
    return NULL;
}

static bool error_pending(const QcomDsiHostCore *s)
{
    uint32_t mask = R(s, DSIH_ERROR_MASK);
    uint32_t ack = R(s, DSIH_ACK_ERROR);
    uint32_t fifo = R(s, DSIH_FIFO_STATUS);
    uint32_t phy = R(s, DSIH_PHY_ERROR);
    uint32_t timeout = R(s, DSIH_TIMEOUT);
    uint32_t sources = 0;

    sources |= (ack & B(16)) ? B(0) : 0;
    sources |= (ack & B(17)) ? B(1) : 0;
    sources |= (ack & B(20)) ? B(2) : 0;
    sources |= (ack & B(23)) ? B(3) : 0;
    sources |= (ack & B(24)) ? B(4) : 0;
    sources |= (timeout & B(4)) ? B(5) : 0;
    sources |= (timeout & B(0)) ? B(6) : 0;
    sources |= (timeout & B(8)) ? B(7) : 0;
    sources |= (R(s, DSIH_STATUS) & B(31)) ? B(8) : 0;
    sources |= (fifo & B(10)) ? B(9) : 0;
    sources |= (fifo & B(7)) ? B(11) : 0;
    sources |= (fifo & B(18)) ? B(16) : 0;
    sources |= (fifo & B(22)) ? B(17) : 0;
    sources |= (fifo & B(26)) ? B(18) : 0;
    sources |= (fifo & B(30)) ? B(19) : 0;
    sources |= (phy & B(0)) ? B(21) : 0;
    sources |= (phy & B(4)) ? B(22) : 0;
    sources |= (phy & B(8)) ? B(23) : 0;
    sources |= (phy & B(12)) ? B(24) : 0;
    sources |= (phy & B(16)) ? B(25) : 0;
    sources |= (fifo & B(19)) ? B(26) : 0;
    sources |= (fifo & B(23)) ? B(27) : 0;
    sources |= (R(s, DSIH_CLOCK_STATUS) & B(16)) ? B(28) : 0;
    sources |= (fifo & B(27)) ? B(29) : 0;
    sources |= (fifo & B(31)) ? B(30) : 0;
    return (sources & ~mask) != 0;
}

static uint32_t interrupt_value(const QcomDsiHostCore *s)
{
    return s->irq_status | s->irq_enable |
        (error_pending(s) ? QCOM_DSI_HOST_IRQ_ERROR : 0);
}

bool qcom_dsi_host_core_irq(const QcomDsiHostCore *s)
{
    uint32_t pending = interrupt_value(s) & QCOM_DSI_HOST_IRQ_STATUS;
    return !s->reset_held && !!(pending & (s->irq_enable >> 1));
}

void qcom_dsi_host_core_reset(QcomDsiHostCore *s)
{
    /* Explicit reference cold image, not a claim about silicon reset dumps. */
    memset(s, 0, sizeof(*s));
    R(s, DSIH_ERROR_MASK) = 0x7fff3bff;
}

void qcom_dsi_host_core_cancel(QcomDsiHostCore *s, const char *reason)
{
    if (s->busy) {
        s->cancellations++;
    }
    s->busy = false;
    snprintf(s->error, sizeof(s->error), "%s", reason);
}

static void soft_reset(QcomDsiHostCore *s)
{
    qcom_dsi_host_core_cancel(s, "controller soft reset");
    s->irq_status = 0;
    s->ack_clear = 0;
    R(s, DSIH_STATUS) = R(s, DSIH_FIFO_STATUS) = 0;
    R(s, DSIH_ACK_ERROR) = R(s, DSIH_PHY_ERROR) = 0;
    R(s, DSIH_TIMEOUT) = R(s, DSIH_CLOCK_STATUS) = 0;
    memset(&R(s, DSIH_READBACK0), 0, 4 * sizeof(uint32_t));
    R(s, DSIH_READBACK_CTRL) = 0;
    /* Qualcomm saves/restores CTRL and clocks around reset, without rewriting
     * the configured timings, DMA registers or interrupt masks. Retain them. */
}

int qcom_dsi_host_core_read(QcomDsiHostCore *s, uint32_t offset,
                            uint32_t *value)
{
    if (!value || offset >= QCOM_DSI_HOST_SIZE || (offset & 3)) {
        return fail(s, "unaligned or out-of-range register read", EINVAL);
    }
    if (word(offset)) {
        *value = R(s, offset);
        return 0;
    }
    switch (offset) {
    case DSIH_HW_VERSION:
        *value = QCOM_DSI_HOST_HW_VERSION;
        return 0;
    case DSIH_VERSION:
        *value = 0x03000000;
        return 0;
    case DSIH_STATUS:
        *value = R(s, offset) | (s->busy ? 3 : 0);
        return 0;
    case DSIH_FIFO_STATUS:
        *value = R(s, offset) | (s->busy ? 0 : FIFO_EMPTY);
        return 0;
    case DSIH_INTERRUPT:
        *value = interrupt_value(s);
        return 0;
    case DSIH_RESET:
        *value = s->reset_held;
        return 0;
    case DSIH_CLOCK_STATUS:
        *value = R(s, offset) | s->clock_status;
        return 0;
    case DSIH_PHY_RESET:
    case DSIH_ACK_ERROR:
    case DSIH_PHY_ERROR:
    case DSIH_TIMEOUT:
    case DSIH_READBACK0:
    case DSIH_READBACK0 + 4:
    case DSIH_READBACK0 + 8:
    case DSIH_READBACK0 + 12:
    case DSIH_READBACK_CTRL:
        *value = R(s, offset);
        return 0;
    case DSIH_DMA_TRIGGER:
        *value = 0; /* software pulse, not a completion indicator */
        return 0;
    case DSIH_LANE_STATUS:
        return fail(s, "PHY lane stop/ULPS state is not modeled", ENOTSUP);
    default:
        return fail(s, "unmodeled controller register read", ENOTSUP);
    }
}

static int begin(QcomDsiHostCore *s)
{
    uint32_t ctrl = R(s, DSIH_CTRL);
    uint32_t mode = R(s, DSIH_DMA_CTRL);
    uint32_t length = R(s, DSIH_DMA_LEN);

    if (s->reset_held || (R(s, DSIH_PHY_RESET) & 1) || s->busy) {
        return fail(s, "DMA during reset or another transaction", EBUSY);
    }
    if ((ctrl & 5) != 5 || !(ctrl & B(8)) || !(ctrl & 0xf0)) {
        return fail(s, "DMA requires enabled controller, command and lanes", EINVAL);
    }
    if (!(mode & B(28)) || (mode & ~(B(28) | B(26)))) {
        return fail(s, "only nonbroadcast embedded command DMA is modeled", ENOTSUP);
    }
    if ((R(s, DSIH_TRIGGER_CTRL) & 7) != 4) {
        return fail(s, "only the software DMA trigger is modeled", ENOTSUP);
    }
    if (R(s, DSIH_CPHY_CTRL)) {
        return fail(s, "CPHY transmission is not modeled", ENOTSUP);
    }
    if ((R(s, DSIH_DMA_BASE) & 3) || !length || (length & 3) ||
        length > QCOM_DSI_HOST_DMA_LIMIT ||
        (uint64_t)R(s, DSIH_DMA_BASE) + length > UINT64_C(0x100000000)) {
        return fail(s, "DMA address/length exceeds the bounded aligned profile", EINVAL);
    }
    s->busy = true;
    s->error[0] = 0;
    return 1;
}

int qcom_dsi_host_core_write(QcomDsiHostCore *s, uint32_t offset,
                             uint32_t value)
{
    const DsiConfigWord *w;
    if (offset >= QCOM_DSI_HOST_SIZE || (offset & 3)) {
        return fail(s, "unaligned or out-of-range register write", EINVAL);
    }
    if (s->reset_held && offset != DSIH_RESET &&
        offset != DSIH_CLOCK_CTRL && offset != DSIH_CTRL) {
        return fail(s, "register write while controller reset is held", EBUSY);
    }
    w = word(offset);
    if (w) {
        if (value & ~w->mask) {
            return fail(s, "unmodeled configuration bits", ENOTSUP);
        }
        if (s->busy && offset != DSIH_CTRL && offset != DSIH_ERROR_MASK &&
            offset != DSIH_CLOCK_CTRL) {
            return fail(s, "configuration changed during command DMA", EBUSY);
        }
        R(s, offset) = value;
        if (offset == DSIH_CTRL && ((value & 5) != 5 ||
            !(value & B(8)) || !(value & 0xf0))) {
            qcom_dsi_host_core_cancel(s, "controller, command engine or TX lanes disabled");
        }
        return 0;
    }
    switch (offset) {
    case DSIH_INTERRUPT:
        if (value & ~(QCOM_DSI_HOST_IRQ_STATUS | QCOM_DSI_HOST_IRQ_ENABLE)) {
            return fail(s, "unmodeled interrupt-control bits", ENOTSUP);
        }
        s->irq_enable = value & QCOM_DSI_HOST_IRQ_ENABLE;
        s->irq_status &= ~(value & QCOM_DSI_HOST_IRQ_STATUS);
        return 0;
    case DSIH_RESET:
        if (value > 1 || (value && (R(s, DSIH_CTRL) & 1))) {
            return fail(s, "soft reset requires the controller disabled", EINVAL);
        }
        if (value) {
            soft_reset(s);
        }
        s->reset_held = value;
        return 0;
    case DSIH_PHY_RESET:
        if (value & ~(B(24) | 1)) {
            return fail(s, "unmodeled PHY reset bits", ENOTSUP);
        }
        R(s, offset) = value;
        if (value & 1) {
            qcom_dsi_host_core_cancel(s, "PHY software reset asserted");
        }
        return 0;
    case DSIH_STATUS:
        R(s, offset) &= ~(value & B(31));
        return 0;
    case DSIH_FIFO_STATUS:
        R(s, offset) &= ~(value & FIFO_ERRORS);
        return 0;
    case DSIH_PHY_ERROR:
        R(s, offset) &= ~(value & PHY_ERRORS);
        return 0;
    case DSIH_TIMEOUT:
        R(s, offset) &= ~(value & TIMEOUT_ERRORS);
        return 0;
    case DSIH_CLOCK_STATUS:
        R(s, offset) &= ~(value & B(16));
        return 0;
    case DSIH_ACK_ERROR:
        /* Qualcomm requires an additional zero write to complete the clear. */
        if (value) {
            s->ack_clear = value & ACK_ERRORS;
        } else {
            R(s, offset) &= ~s->ack_clear;
            s->ack_clear = 0;
        }
        return 0;
    case DSIH_READBACK_CTRL:
        if (value & ~1u) {
            return fail(s, "unmodeled readback-control bits", ENOTSUP);
        }
        if (value & 1) {
            memset(&R(s, DSIH_READBACK0), 0, 4 * sizeof(uint32_t));
        }
        R(s, offset) = value;
        return 0;
    case DSIH_DMA_TRIGGER:
        if (value > 1) {
            return fail(s, "unmodeled DMA trigger bits", ENOTSUP);
        }
        return value ? begin(s) : 0;
    case DSIH_MDP_TRIGGER:
    case DSIH_BTA_TRIGGER:
        return fail(s, "MDP streaming and standalone BTA are not modeled", ENOTSUP);
    default:
        return fail(s, "read-only or unmodeled controller register write", ENOTSUP);
    }
}

static int short_length(unsigned type)
{
    switch (type) {
    case 0x03: return 0;                 /* generic short, no parameter */
    case 0x13: case 0x05: return 1;     /* generic one / DCS command */
    case 0x23: case 0x15: return 2;     /* generic two / DCS parameter */
    case 0x01: case 0x11: case 0x21: case 0x31:
    case 0x02: case 0x12: case 0x22: case 0x32:
    case 0x07: case 0x08: case 0x16: case 0x37:
        return 2; /* preserve the two wire data bytes for the endpoint */
    default: return -1;
    }
}

static bool is_long(unsigned type)
{
    switch (type) {
    case 0x09: case 0x19: case 0x29: case 0x39: case 0x0a: case 0x0b:
    case 0x0c: case 0x1c: case 0x2c: case 0x0d: case 0x1d:
    case 0x3d: case 0x0e: case 0x1e: case 0x2e: case 0x3e:
        return true;
    default:
        return false;
    }
}

static int decode(QcomDsiHostCore *s, const uint8_t *data, size_t length,
                  size_t pos, QcomDsiHostPacket *packet, size_t *next)
{
    uint8_t flags, type;
    size_t payload, end;
    int short_bytes;

    if (pos > length || length - pos < 4) {
        return fail(s, "truncated MSM packet header", EINVAL);
    }
    type = data[pos + 2] & 0x3f;
    flags = data[pos + 3];
    if ((flags & 0x1f) || (flags & 0x20) ||
        type == 0x04 || type == 0x14 || type == 0x24 || type == 0x06) {
        return fail(s, "reserved header flags or unsupported BTA/read packet", ENOTSUP);
    }
    packet->type = type;
    packet->header_data[0] = data[pos];
    packet->header_data[1] = data[pos + 1];
    packet->channel = data[pos + 2] >> 6;
    packet->last = !!(flags & 0x80);
    packet->long_packet = !!(flags & 0x40);
    short_bytes = short_length(type);
    if (packet->long_packet) {
        if (!is_long(type)) {
            return fail(s, "LONG flag disagrees with MIPI data type", EINVAL);
        }
        payload = (size_t)data[pos] | (size_t)data[pos + 1] << 8;
        if (payload > length - pos - 4 || (type == 0x39 && !payload)) {
            return fail(s, "truncated or empty DCS long payload", EINVAL);
        }
        packet->payload = data + pos + 4;
        packet->length = payload;
        end = pos + 4 + payload;
        *next = (end + 3) & ~(size_t)3;
        if (*next > length) {
            return fail(s, "truncated packet alignment", EINVAL);
        }
        /* Drivers pad with ff, but padding bytes are not transmitted and
         * their values are not an established hardware constraint. */
    } else {
        if (short_bytes < 0 || is_long(type)) {
            return fail(s, "unsupported short type or missing LONG flag", EINVAL);
        }
        packet->payload = data + pos;
        packet->length = short_bytes;
        *next = pos + 4;
    }
    if (packet->last != (*next == length)) {
        return fail(s, "LAST marker does not terminate the exact DMA buffer", EINVAL);
    }
    return 0;
}

void qcom_dsi_host_core_dma_fault(QcomDsiHostCore *s)
{
    /* A model-level DMA fetch failure is reported as FIFO starvation. This
     * source-supported error bit assignment is an explicit reference policy. */
    R(s, DSIH_FIFO_STATUS) |= B(10);
    s->busy = false;
    s->failures++;
    fail(s, "translated DMA read failed; no packet delivered", EIO);
}

int qcom_dsi_host_core_execute(QcomDsiHostCore *s,
                               const uint8_t *bytes, size_t length,
                               QcomDsiHostPacketSink sink, void *opaque)
{
    QcomDsiHostPacket packet;
    size_t pos = 0, next = 0;
    int rc;

    if (!s->busy) {
        return fail(s, "no active DMA transaction", EINVAL);
    }
    if (!bytes || length != R(s, DSIH_DMA_LEN) ||
        length > QCOM_DSI_HOST_DMA_LIMIT || !length || (length & 3)) {
        rc = fail(s, "DMA snapshot length does not match accepted request", EINVAL);
        goto failed;
    }
    /* Whole-buffer validation prevents an invalid late descriptor from
     * silently turning a partial input into a fully acknowledged command. */
    while (pos < length) {
        rc = decode(s, bytes, length, pos, &packet, &next);
        if (rc) {
            goto failed;
        }
        pos = next;
    }
    if (!sink) {
        rc = fail(s, "no modeled DSI TX transport is connected", ENODEV);
        goto failed;
    }
    for (pos = 0; pos < length; pos = next) {
        rc = decode(s, bytes, length, pos, &packet, &next);
        if (rc) {
            goto failed;
        }
        if (!sink(opaque, &packet)) {
            rc = fail(s, "DSI TX transport did not consume an actual packet", EIO);
            goto failed;
        }
        s->packets++;
        s->payload_bytes += packet.length;
    }
    s->busy = false;
    s->transactions++;
    s->irq_status |= QCOM_DSI_HOST_IRQ_DMA_DONE;
    s->error[0] = 0;
    return 0;
failed:
    s->busy = false;
    s->failures++;
    return rc;
}
