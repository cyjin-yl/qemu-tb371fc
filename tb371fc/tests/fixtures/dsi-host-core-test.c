/* SPDX-License-Identifier: GPL-2.0-or-later */
#include "hw/display/qcom-sm8250-dsi-host.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

static QcomDsiHost host, other;
static uint8_t memory[QCOM_DSI_HOST_MAX_DMA];
static bool fail_dma;
static unsigned reads, checks;
static const uint8_t short_packet[] = { 0x11, 0, 0x05, 0x80 };
static const uint8_t long_packet[] = { 3, 0, 0x39, 0xc0, 0x51, 0xab, 0xcd, 0xff };
static const uint8_t read_packet[] = { 0x0a, 0, 0x06, 0xa0 };

static size_t dma(void *opaque, uint64_t address, void *data, size_t length)
{
    reads++;
    if (fail_dma || address < 0x100000 ||
        address + length > 0x100000 + sizeof(memory)) { return 0; }
    memcpy(data, memory + address - 0x100000, length);
    return length;
}
static const QcomDsiHostOps ops = { .dma_read = dma };

static void write_reg(QcomDsiHost *s, unsigned offset, uint32_t value, int64_t now)
{
    assert(qcom_dsi_host_write(s, offset, value, now, &ops, NULL) == 0);
}
static uint32_t read_reg(QcomDsiHost *s, unsigned offset)
{
    uint32_t value;
    assert(qcom_dsi_host_read(s, offset, &value) == 0);
    return value;
}
static void done(const char *name)
{
    printf("PASS %s\n", name);
    checks++;
}

static void setup(QcomDsiHost *s)
{
    QcomDsiHostInputs in = { .hz = { 19200000, 19200000, 19200000,
        19200000, 19200000, 19200000 }, .power_known = true,
        .power_on = true, .phy_ready = true };
    qcom_dsi_host_reset(s, QCOM_DSI_HOST_REFERENCE_VERSION);
    qcom_dsi_host_set_inputs(s, &in);
    write_reg(s, DSIH_CLK_CTRL, 0x3f, 0);
    write_reg(s, DSIH_CTRL, 0x1f5, 0);
    write_reg(s, DSIH_DMA_CTRL, 0x14000000, 0);
    write_reg(s, DSIH_TRIG_CTRL, 4, 0);
    write_reg(s, DSIH_DMA_BASE, 0x100000, 0);
    write_reg(s, DSIH_ERR_MASK, 0, 0);
    fail_dma = false;
    reads = 0;
}

static void start(QcomDsiHost *s, const uint8_t *packet, size_t length, int64_t now)
{
    memcpy(memory, packet, length);
    write_reg(s, DSIH_DMA_LEN, length, now);
    write_reg(s, DSIH_TRIG_DMA, 1, now);
}

int main(void)
{
    uint32_t value;
    int64_t end;
    QcomDsiHostInputs in;
    setup(&host);
    assert(read_reg(&host, DSIH_LEGACY_PROBE) == 0);
    assert(read_reg(&host, DSIH_VERSION) == 0x03000000);
    assert(read_reg(&host, DSIH_HW_VERSION) == 0x20040000);
    assert(qcom_dsi_host_read(&host, 0x14, &value) < 0);
    assert(qcom_dsi_host_write(&host, DSIH_HW_VERSION, 0, 0, &ops, NULL) < 0);
    assert(qcom_dsi_host_write(&host, DSIH_CTRL, 0x800001f5, 0, &ops, NULL) < 0);
    assert(read_reg(&host, DSIH_CTRL) == 0x1f5);
    done("6g-shift-reference-version-holes-and-atomic-reserved-write");

    write_reg(&host, DSIH_ERR_MASK, 0x13ff3fe0, 0);
    assert(read_reg(&host, DSIH_ERR_MASK) == 0x13ff3fe0);
    assert(!qcom_dsi_host_irq(&host));
    write_reg(&host, DSIH_ERR_MASK, 0, 0);
    done("native-linux-error-mask-initialization-is-accepted-without-events");

    start(&host, short_packet, sizeof(short_packet), 100);
    assert(reads == 1 && host.dma_bytes == 4 && host.phase == DSIH_TRANSMIT);
    assert(host.deadline_ns == 3434); /* 64 escape cycles at 19.2 MHz. */
    assert(read_reg(&host, DSIH_STATUS) == 0x13);
    qcom_dsi_host_advance(&host, 3433);
    assert(!(read_reg(&host, DSIH_INTR) & DSIH_IRQ_DMA));
    qcom_dsi_host_advance(&host, 3434);
    assert(read_reg(&host, DSIH_INTR) == DSIH_IRQ_DMA);
    assert(host.completed_transfers == 1 && host.packets_transmitted == 1);
    assert(host.wire_bytes_transmitted == 4 && host.last_header == 0x1105);
    done("real-dma-fetch-short-packet-and-last-nanosecond-completion");

    assert(!qcom_dsi_host_irq(&host));
    write_reg(&host, DSIH_INTR, 2, 3434);
    assert(qcom_dsi_host_irq(&host));
    write_reg(&host, DSIH_INTR, 3, 3434);
    assert(!qcom_dsi_host_irq(&host) && read_reg(&host, DSIH_INTR) == 2);
    done("masked-pending-dma-irq-enable-and-mixed-w1c");

    start(&host, long_packet, sizeof(long_packet), 10000);
    assert(host.deadline_ns == 17500); /* nine wire bytes; DMA padding excluded. */
    write_reg(&host, DSIH_DMA_BASE, 0x180000, 10000);
    memset(memory, 0, sizeof(long_packet));
    qcom_dsi_host_advance(&host, 17500);
    assert(host.completed_transfers == 2 && host.dma_bytes == 12);
    assert(host.last_header == 0x339 && host.last_crc != 0);
    assert(host.wire_bytes_transmitted == 13);
    done("long-payload-snapshot-padding-and-descriptor-rewrite-isolation");

    setup(&host);
    start(&host, short_packet, sizeof(short_packet), 0);
    end = host.deadline_ns;
    write_reg(&host, DSIH_TRIG_DMA, 1, 1);
    assert(reads == 1 && host.deadline_ns == end && host.phase == DSIH_TRANSMIT);
    assert(read_reg(&host, DSIH_STATUS) & 0x80000000u);
    qcom_dsi_host_advance(&host, end);
    assert(host.completed_transfers == 1);
    done("busy-retrigger-records-contention-without-second-dma");

    setup(&host);
    write_reg(&host, DSIH_INTR, 0x02000000, 0);
    fail_dma = true;
    start(&host, short_packet, sizeof(short_packet), 0);
    assert(host.dma_faults == 1 && host.dma_bytes == 0);
    assert(!host.completed_transfers && !host.packets_transmitted);
    assert(read_reg(&host, DSIH_FIFO) & (1 << 10));
    assert(qcom_dsi_host_irq(&host) && (read_reg(&host, DSIH_INTR) & DSIH_IRQ_ERROR));
    write_reg(&host, DSIH_INTR, 0x03000000, 0);
    assert(qcom_dsi_host_irq(&host)); /* Underlying sticky error remains. */
    write_reg(&host, DSIH_FIFO, read_reg(&host, DSIH_FIFO), 0);
    write_reg(&host, DSIH_INTR, 0x03000000, 0);
    assert(!qcom_dsi_host_irq(&host));
    done("dma-fault-no-completion-sticky-error-source-and-w1c-order");

    setup(&host);
    write_reg(&host, DSIH_ERR_MASK, 1 << 9, 0);
    write_reg(&host, DSIH_INTR, 0x02000000, 0);
    fail_dma = true;
    start(&host, short_packet, sizeof(short_packet), 0);
    assert(!qcom_dsi_host_irq(&host));
    write_reg(&host, DSIH_ERR_MASK, 0, 0);
    assert(qcom_dsi_host_irq(&host));
    done("error-mask-active-high-pending-source-unmask");

    setup(&host);
    memcpy(memory, long_packet, sizeof(long_packet));
    memory[0] = 9;
    write_reg(&host, DSIH_DMA_LEN, 8, 0);
    write_reg(&host, DSIH_TRIG_DMA, 1, 0);
    assert(host.dma_bytes == 8 && host.phase == DSIH_IDLE);
    assert(!host.packets_transmitted && !host.completed_transfers);
    done("overrunning-packet-word-count-cannot-become-transmitted-data");

    setup(&host);
    write_reg(&host, DSIH_DMA_BASE, 0xfffffffc, 0);
    write_reg(&host, DSIH_DMA_LEN, 8, 0);
    write_reg(&host, DSIH_TRIG_DMA, 1, 0);
    assert(reads == 0 && host.phase == DSIH_IDLE);
    write_reg(&host, DSIH_DMA_BASE, 0x100001, 0);
    write_reg(&host, DSIH_TRIG_DMA, 1, 0);
    assert(reads == 0);
    done("dma-address-overflow-and-unaligned-base-rejected-before-fetch");

    setup(&host);
    write_reg(&host, DSIH_INTR, 0x02000002, 0);
    start(&host, read_packet, sizeof(read_packet), 0);
    end = host.deadline_ns;
    qcom_dsi_host_advance(&host, end);
    assert(host.phase == DSIH_WAIT_BTA && host.packets_transmitted == 1);
    assert(!(read_reg(&host, DSIH_INTR) & (DSIH_IRQ_DMA | DSIH_IRQ_BTA)));
    end = host.deadline_ns;
    qcom_dsi_host_advance(&host, end - 1);
    assert(host.bta_timeouts == 0);
    qcom_dsi_host_advance(&host, end);
    assert(host.bta_timeouts == 1 && host.completed_transfers == 0);
    assert(read_reg(&host, DSIH_TIMEOUT) == 0x100 && qcom_dsi_host_irq(&host));
    assert(read_reg(&host, DSIH_RDBK0) == 0 && read_reg(&host, DSIH_RDBK0 + 12) == 0);
    done("no-endpoint-bta-timeout-without-ack-readback-or-dma-done");

    setup(&host);
    write_reg(&host, 0x024, 0x12340056, 0);
    start(&host, long_packet, sizeof(long_packet), 0);
    write_reg(&host, DSIH_CTRL, 0x1f4, 1);
    write_reg(&host, DSIH_RESET, 1, 1);
    assert(read_reg(&host, 0x024) == 0x12340056);
    write_reg(&host, DSIH_RESET, 0, 20000001);
    qcom_dsi_host_advance(&host, 30000000);
    assert(host.phase == DSIH_IDLE && !host.completed_transfers);
    assert(read_reg(&host, DSIH_INTR) == 0);
    done("software-reset-cancels-engine-and-retains-earlier-timing");

    setup(&host);
    assert(qcom_dsi_host_write(&host, DSIH_RESET, 1, 0, &ops, NULL) < 0);
    write_reg(&host, DSIH_CTRL, 0x1f4, 0);
    write_reg(&host, DSIH_CLK_CTRL, 0, 0);
    assert(qcom_dsi_host_write(&host, DSIH_RESET, 1, 0, &ops, NULL) < 0);
    done("invalid-running-or-unclocked-software-reset-does-not-succeed");

    setup(&host);
    start(&host, long_packet, sizeof(long_packet), 0);
    in = host.input;
    qcom_dsi_host_set_inputs(&host, &in);
    assert(host.phase == DSIH_TRANSMIT && host.deadline_ns == 7500);
    in.hz[DSIH_BYTE] = 0;
    qcom_dsi_host_set_inputs(&host, &in);
    qcom_dsi_host_advance(&host, 100000);
    assert(!host.completed_transfers && host.phase == DSIH_IDLE);
    assert(read_reg(&host, DSIH_CLK_STATUS) & (1 << 16));
    write_reg(&host, DSIH_CLK_STATUS, read_reg(&host, DSIH_CLK_STATUS), 100000);
    assert(!(read_reg(&host, DSIH_CLK_STATUS) & (1 << 16)));
    done("same-input-publication-keeps-deadline-clock-loss-cancels-with-error");

    {
        const uint32_t changes[] = { 0x0f5, 0x1f1, 0x175 };
        unsigned i;
        for (i = 0; i < sizeof(changes) / sizeof(changes[0]); i++) {
            setup(&host);
            start(&host, long_packet, sizeof(long_packet), 0);
            write_reg(&host, DSIH_CTRL, changes[i], 1);
            qcom_dsi_host_advance(&host, 100000);
            assert(host.phase == DSIH_IDLE && !host.completed_transfers);
            assert(!host.packets_transmitted);
            assert(!(read_reg(&host, DSIH_INTR) & DSIH_IRQ_DMA));
            assert(read_reg(&host, DSIH_PHY_ERR) & (1 << 8));
        }
    }
    done("mid-command-clock-enable-command-mode-and-lane-changes-cancel");

    setup(&host);
    start(&host, short_packet, sizeof(short_packet), 0);
    write_reg(&host, DSIH_PHY_RESET, 1, 1);
    assert(qcom_dsi_host_phy_reset(&host) && host.phase == DSIH_IDLE);
    write_reg(&host, DSIH_PHY_RESET, 0, 1000001);
    assert(!qcom_dsi_host_phy_reset(&host));
    qcom_dsi_host_advance(&host, 2000000);
    assert(host.completed_transfers == 0);
    done("phy-reset-output-is-distinct-and-cancels-pending-command");

    setup(&host);
    write_reg(&host, DSIH_DMA_CTRL, 0x10000000, 0);
    start(&host, long_packet, sizeof(long_packet), 0);
    assert(host.deadline_ns == 157); /* ceil(9 / 4) byte cycles. */
    qcom_dsi_host_advance(&host, 156);
    assert(host.completed_transfers == 0);
    qcom_dsi_host_advance(&host, 157);
    assert(host.completed_transfers == 1);
    done("high-speed-serializer-uses-byte-carrier-and-active-lane-count");

    setup(&host); setup(&other);
    start(&host, long_packet, sizeof(long_packet), 0);
    assert(read_reg(&other, DSIH_STATUS) == 0 && other.dma_bytes == 0);
    qcom_dsi_host_advance(&host, 7500);
    assert(host.completed_transfers == 1 && other.completed_transfers == 0);
    done("two-host-banks-have-independent-engine-and-interrupt-state");

    setup(&host);
    write_reg(&host, DSIH_CTRL, 0x1f7, 0);
    qcom_dsi_host_advance(&host, 1000000000);
    assert(!(read_reg(&host, DSIH_STATUS) & 8));
    assert(!(read_reg(&host, DSIH_INTR) & (DSIH_IRQ_VIDEO | DSIH_IRQ_MDP)));
    assert(host.completed_transfers == 0 && host.packets_transmitted == 0);
    done("video-enable-without-a-producer-cannot-invent-frames-or-interrupts");

    assert(checks == 19);
    printf("{\"passed\":true,\"checks\":%u}\n", checks);
    return 0;
}
