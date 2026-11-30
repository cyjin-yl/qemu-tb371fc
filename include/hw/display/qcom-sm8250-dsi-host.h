/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef HW_DISPLAY_QCOM_SM8250_DSI_HOST_H
#define HW_DISPLAY_QCOM_SM8250_DSI_HOST_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define TYPE_QCOM_SM8250_DSI_HOST "qcom-sm8250-dsi-host"
#define QCOM_DSI_HOST_BASE0 UINT64_C(0x0ae94000)
#define QCOM_DSI_HOST_BASE1 UINT64_C(0x0ae96000)
#define QCOM_DSI_HOST_SIZE 0x400u
#define QCOM_DSI_HOST_SID 0x820u
#define QCOM_DSI_HOST_HW_VERSION 0x20040000u
#define QCOM_DSI_HOST_DMA_LIMIT 65536u
#define QCOM_DSI_HOST_IRQ_STATUS 0x51115501u
#define QCOM_DSI_HOST_IRQ_ENABLE (QCOM_DSI_HOST_IRQ_STATUS << 1)
#define QCOM_DSI_HOST_IRQ_DMA_DONE 1u
#define QCOM_DSI_HOST_IRQ_ERROR (1u << 24)

/* These are physical 6G offsets. The older Linux XML offsets require +4. */
enum QcomDsiHostRegister {
    DSIH_HW_VERSION = 0x000, DSIH_CTRL = 0x004,
    DSIH_STATUS = 0x008, DSIH_FIFO_STATUS = 0x00c,
    DSIH_DMA_CTRL = 0x03c, DSIH_DMA_BASE = 0x048,
    DSIH_DMA_LEN = 0x04c, DSIH_ACK_ERROR = 0x068,
    DSIH_READBACK0 = 0x06c, DSIH_TRIGGER_CTRL = 0x084,
    DSIH_DMA_TRIGGER = 0x090, DSIH_MDP_TRIGGER = 0x094,
    DSIH_BTA_TRIGGER = 0x098, DSIH_LANE_STATUS = 0x0a8,
    DSIH_LANE_CTRL = 0x0ac, DSIH_PHY_ERROR = 0x0b4,
    DSIH_TIMEOUT = 0x0c0, DSIH_ERROR_MASK = 0x10c,
    DSIH_INTERRUPT = 0x110, DSIH_RESET = 0x118,
    DSIH_CLOCK_CTRL = 0x11c, DSIH_CLOCK_STATUS = 0x120,
    DSIH_PHY_RESET = 0x12c, DSIH_READBACK_CTRL = 0x1d4,
    DSIH_SCRATCH0 = 0x1f0, DSIH_VERSION = 0x1f4,
    DSIH_CPHY_CTRL = 0x2d8,
};

typedef struct QcomDsiHostPacket {
    uint8_t type, channel;
    uint8_t header_data[2]; /* original wire header data / word count bytes */
    bool long_packet, last;
    const uint8_t *payload;
    size_t length;
} QcomDsiHostPacket;

/* true means a connected TX transport consumed this complete packet at the
 * reference handoff boundary (not a measured serializer-end cycle).
 * A missing/refusing sink must never turn a transport request into DMA_DONE.
 * No response/ACK/BTA or display acceptance is implied by this TX-only API.
 * payload/length describe semantic data; header_data also preserves unused
 * short-packet data bytes so a future wire transport need not invent them. */
typedef bool (*QcomDsiHostPacketSink)(void *opaque,
                                      const QcomDsiHostPacket *packet);

typedef struct QcomDsiHostCore {
    uint32_t reg[QCOM_DSI_HOST_SIZE / 4];
    uint32_t irq_status, irq_enable, ack_clear;
    uint32_t clock_status;
    bool busy, reset_held;
    uint64_t transactions, packets, payload_bytes, failures, cancellations;
    char error[160];
} QcomDsiHostCore;

void qcom_dsi_host_core_reset(QcomDsiHostCore *s);
int qcom_dsi_host_core_read(QcomDsiHostCore *s, uint32_t offset,
                             uint32_t *value);
/* Return 1 for a newly accepted DMA trigger, 0 otherwise, negative on refusal. */
int qcom_dsi_host_core_write(QcomDsiHostCore *s, uint32_t offset,
                              uint32_t value);
bool qcom_dsi_host_core_irq(const QcomDsiHostCore *s);
void qcom_dsi_host_core_cancel(QcomDsiHostCore *s, const char *reason);
void qcom_dsi_host_core_dma_fault(QcomDsiHostCore *s);
/* Validate the complete MSM descriptor chain before delivering any packet.
 * DMA length/alignment, LONG/type agreement, BTA, LAST and truncation are
 * checked. Actual output is delivered through sink, never a canned response. */
int qcom_dsi_host_core_execute(QcomDsiHostCore *s,
                               const uint8_t *bytes, size_t length,
                               QcomDsiHostPacketSink sink, void *opaque);

#ifndef QCOM_DSI_HOST_CORE_ONLY
typedef struct DeviceState DeviceState;
/* Board-only immutable sink binding, before realization. The board must
 * connect a real TX transport; the NT36532 SPI touch model is not one.
 * The synchronous callback must not reenter this host. */
void qcom_dsi_host_set_packet_sink(DeviceState *dev,
                                  QcomDsiHostPacketSink sink, void *opaque);
#endif

#endif
