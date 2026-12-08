/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef HW_DISPLAY_QCOM_SM8250_DSI_HOST_H
#define HW_DISPLAY_QCOM_SM8250_DSI_HOST_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define TYPE_QCOM_SM8250_DSI_HOST "qcom-sm8250-dsi-host"
#define QCOM_DSI_HOST_BASE UINT64_C(0x0ae94000)
#define QCOM_DSI_HOST_STRIDE 0x2000u
#define QCOM_DSI_HOST_SIZE 0x400u
#define QCOM_DSI_HOST_REFERENCE_VERSION 0x20040000u
#define QCOM_DSI_HOST_MAX_DMA 65540u
#define QCOM_DSI_HOST_CLOCKS 6u

/* Physical 6G offsets, including the four-byte ordinary-register shift. */
enum QcomDsiHostRegister {
    DSIH_HW_VERSION = 0x000, DSIH_CTRL = 0x004,
    DSIH_STATUS = 0x008, DSIH_FIFO = 0x00c,
    DSIH_DMA_CTRL = 0x03c, DSIH_DMA_BASE = 0x048,
    DSIH_DMA_LEN = 0x04c, DSIH_ACK_ERR = 0x068,
    DSIH_RDBK0 = 0x06c, DSIH_TRIG_CTRL = 0x084,
    DSIH_TRIG_DMA = 0x090, DSIH_LANE_STATUS = 0x0a8,
    DSIH_LANE_CTRL = 0x0ac, DSIH_PHY_ERR = 0x0b4,
    DSIH_LP_TIMER = 0x0b8, DSIH_HS_TIMER = 0x0bc,
    DSIH_TIMEOUT = 0x0c0, DSIH_EOT = 0x0cc,
    DSIH_ERR_MASK = 0x10c, DSIH_INTR = 0x110,
    DSIH_RESET = 0x118, DSIH_CLK_CTRL = 0x11c,
    DSIH_CLK_STATUS = 0x120, DSIH_PHY_RESET = 0x12c,
    DSIH_RDBK_CTRL = 0x1d4, DSIH_LEGACY_PROBE = 0x1f0,
    DSIH_VERSION = 0x1f4,
};

enum QcomDsiHostClock {
    DSIH_IFACE, DSIH_BUS, DSIH_BYTE, DSIH_BYTE_INTF, DSIH_PIXEL, DSIH_ESC,
};

#define DSIH_IRQ_DMA (1u << 0)
#define DSIH_IRQ_MDP (1u << 8)
#define DSIH_IRQ_VIDEO (1u << 16)
#define DSIH_IRQ_BTA (1u << 20)
#define DSIH_IRQ_ERROR (1u << 24)
#define DSIH_IRQ_STATUS_MASK 0x01110101u
#define DSIH_IRQ_ENABLE_MASK (DSIH_IRQ_STATUS_MASK << 1)

typedef struct QcomDsiHostRegisterDef {
    uint16_t offset;
    uint32_t write_mask;
} QcomDsiHostRegisterDef;

extern const QcomDsiHostRegisterDef qcom_dsi_host_registers[];
extern const size_t qcom_dsi_host_register_count;

typedef struct QcomDsiHostInputs {
    uint64_t hz[QCOM_DSI_HOST_CLOCKS];
    bool power_known, power_on, phy_ready;
} QcomDsiHostInputs;

typedef struct QcomDsiHostOps {
    /* Return the exact successfully read byte count, never a host pointer. */
    size_t (*dma_read)(void *opaque, uint64_t address, void *data, size_t length);
} QcomDsiHostOps;

typedef struct QcomDsiHostPanelOps {
    /*
     * Optional attached DSI panel command/PPS/BTA receiver. When NULL
     * (default), no peripheral ACK or readback is ever fabricated.
     * Returning >0 bytes (up to 16) populates RDBK0..3 in Linux msm
     * dsi_cmd_dma_rx() big-endian order and completes BTA without timeout.
     */
    size_t (*packet_tx)(void *opaque, unsigned bank,
                        const uint8_t *staged, size_t staged_len,
                        bool bta_requested, uint8_t response_out[16]);
} QcomDsiHostPanelOps;

typedef enum QcomDsiHostPhase {
    DSIH_IDLE, DSIH_TRANSMIT, DSIH_WAIT_BTA,
} QcomDsiHostPhase;

typedef struct QcomDsiHost {
    uint32_t regs[QCOM_DSI_HOST_SIZE / 4];
    uint32_t hw_version;
    /* Board-selected reset policy; command/PHY qualifications stay strict. */
    bool legacy_sw_reset_reference;
    uint32_t irq_status, irq_enable, ack_clear;
    QcomDsiHostInputs input;
    QcomDsiHostPhase phase;
    int64_t deadline_ns;
    uint32_t staged_length, staged_packets, staged_wire_bytes;
    uint32_t staged_last_header, staged_last_crc;
    bool staged_bta, staged_lp;
    uint8_t staged[QCOM_DSI_HOST_MAX_DMA];
    uint64_t dma_bytes, dma_faults, completed_transfers;
    uint64_t packets_transmitted, wire_bytes_transmitted, bta_timeouts;
    uint32_t last_header, last_crc;
    const QcomDsiHostPanelOps *panel_ops;
    void *panel_opaque;
    unsigned panel_bank;
    char error[112];
} QcomDsiHost;

void qcom_dsi_host_reset(QcomDsiHost *s, uint32_t hw_version);
void qcom_dsi_host_bind_panel(QcomDsiHost *s, unsigned bank,
                              const QcomDsiHostPanelOps *ops, void *opaque);
void qcom_sm8250_dsi_host_bind_panel(void *host_dev,
                                     const QcomDsiHostPanelOps *ops,
                                     void *opaque);
void qcom_dsi_host_set_inputs(QcomDsiHost *s, const QcomDsiHostInputs *in);
bool qcom_dsi_host_accessible(const QcomDsiHost *s);
bool qcom_dsi_host_irq(QcomDsiHost *s);
bool qcom_dsi_host_phy_reset(const QcomDsiHost *s);
int qcom_dsi_host_read(QcomDsiHost *s, uint32_t offset, uint32_t *value);
int qcom_dsi_host_write(QcomDsiHost *s, uint32_t offset, uint32_t value,
                        int64_t now_ns, const QcomDsiHostOps *ops, void *opaque);
void qcom_dsi_host_advance(QcomDsiHost *s, int64_t now_ns);

#endif
