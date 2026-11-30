#!/usr/bin/env python3
"""Execute production DSI core against source-derived register/DMA vectors.

This is a standalone, single-compiler test; it does not need a QEMU build.
DSI_HOST_SANITIZERS=address,undefined enables both sanitizer runtimes.
"""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]

HARNESS = r"""
#include "hw/display/qcom-sm8250-dsi-host.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define B(n) (1u << (n))
#define REG(s, o) ((s).reg[(o) / 4])
#define WRITE(s, o, v) assert(qcom_dsi_host_core_write(&(s), (o), (v)) == 0)

typedef struct Capture {
    unsigned count, reject_at;
    unsigned type[8], channel[8], len[8], raw0[8], raw1[8], first[8];
} Capture;

static bool capture(void *opaque, const QcomDsiHostPacket *p)
{
    Capture *c = opaque;
    unsigned n = c->count++;
    assert(n < 8);
    c->type[n] = p->type;
    c->channel[n] = p->channel;
    c->len[n] = p->length;
    c->raw0[n] = p->header_data[0];
    c->raw1[n] = p->header_data[1];
    c->first[n] = p->length ? p->payload[0] : 0;
    return c->reject_at == 0 || c->count != c->reject_at;
}

static uint32_t readreg(QcomDsiHostCore *s, unsigned offset)
{
    uint32_t v = 0xdeadc0de;
    assert(qcom_dsi_host_core_read(s, offset, &v) == 0);
    return v;
}

static void setup(QcomDsiHostCore *s, unsigned len)
{
    qcom_dsi_host_core_reset(s);
    /* Physical 6G offsets, SW DMA trigger=4, embedded+LP, all four lanes. */
    assert(qcom_dsi_host_core_write(s, DSIH_CTRL, 0x1f5) == 0);
    assert(qcom_dsi_host_core_write(s, DSIH_CLOCK_CTRL, 0x23f) == 0);
    assert(qcom_dsi_host_core_write(s, DSIH_TRIGGER_CTRL, 0x44) == 0);
    assert(qcom_dsi_host_core_write(s, DSIH_DMA_CTRL, 0x14000000) == 0);
    assert(qcom_dsi_host_core_write(s, DSIH_DMA_BASE, 0x4000) == 0);
    assert(qcom_dsi_host_core_write(s, DSIH_DMA_LEN, len) == 0);
}

static void start(QcomDsiHostCore *s)
{
    assert(qcom_dsi_host_core_write(s, DSIH_DMA_TRIGGER, 1) == 1);
    assert(s->busy);
    assert(readreg(s, DSIH_STATUS) & 3);
    assert(!(readreg(s, DSIH_INTERRUPT) & 1));
}

static const uint8_t dcs[] = { 0x11, 0x00, 0x05, 0x80 };
static const uint8_t chain[] = {
    0x11, 0x00, 0x05, 0x00,
    0x03, 0x00, 0x79, 0xc0, 0xb0, 0x01, 0x02, 0xff
};

static void identity(void)
{
    QcomDsiHostCore s;
    uint32_t v;
    qcom_dsi_host_core_reset(&s);
    assert(readreg(&s, 0x1f0) == 0);
    assert(readreg(&s, 0x1f4) == 0x03000000);
    assert(readreg(&s, 0) == 0x20040000);
    WRITE(s, DSIH_SCRATCH0, 0xa55a);
    assert(readreg(&s, DSIH_SCRATCH0) == 0xa55a);
    assert(qcom_dsi_host_core_read(&s, 0x13c, &v) < 0);
    assert(qcom_dsi_host_core_read(&s, 0x401, &v) < 0);
    assert(qcom_dsi_host_core_write(&s, DSIH_HW_VERSION, 1) < 0);
    assert(qcom_dsi_host_core_read(&s, DSIH_LANE_STATUS, &v) < 0);
    assert(readreg(&s, DSIH_STATUS) == 0);
    assert(readreg(&s, DSIH_FIFO_STATUS) == 0x11111000);
}

static void one_packet(void)
{
    QcomDsiHostCore s;
    Capture c = { 0 };
    setup(&s, sizeof(dcs));
    WRITE(s, DSIH_INTERRUPT, B(1));
    start(&s);
    assert(!qcom_dsi_host_core_irq(&s));
    assert(qcom_dsi_host_core_execute(&s, dcs, sizeof(dcs), capture, &c) == 0);
    assert(!s.busy && s.transactions == 1 && s.packets == 1);
    assert(c.count == 1 && c.type[0] == 5 && c.channel[0] == 0);
    assert(c.len[0] == 1 && c.first[0] == 0x11 && c.raw1[0] == 0);
    assert(s.payload_bytes == 1 && qcom_dsi_host_core_irq(&s));
    assert(readreg(&s, DSIH_INTERRUPT) == 3);
    WRITE(s, DSIH_INTERRUPT, 0); /* disable does not acknowledge status */
    assert(readreg(&s, DSIH_INTERRUPT) == 1 && !qcom_dsi_host_core_irq(&s));
    WRITE(s, DSIH_INTERRUPT, B(1));
    assert(qcom_dsi_host_core_irq(&s));
    /* Linux's ISR writes the full value: W1C status, preserve adjacent enable. */
    WRITE(s, DSIH_INTERRUPT, readreg(&s, DSIH_INTERRUPT));
    assert(readreg(&s, DSIH_INTERRUPT) == 2);
    assert(!qcom_dsi_host_core_irq(&s));
}

static void chained_packets(void)
{
    QcomDsiHostCore s;
    Capture c = { 0 };
    uint8_t bytes[sizeof(chain)];
    memcpy(bytes, chain, sizeof(chain));
    bytes[11] = 0x5a; /* alignment is not wire payload; value is immaterial */
    setup(&s, sizeof(bytes));
    start(&s);
    assert(!qcom_dsi_host_core_execute(&s, bytes, sizeof(bytes), capture, &c));
    assert(c.count == 2 && c.len[0] == 1 && c.len[1] == 3);
    assert(c.type[1] == 0x39 && c.channel[1] == 1 && c.first[1] == 0xb0);
    assert(c.raw0[1] == 3 && s.packets == 2 && s.payload_bytes == 4);
    assert(s.transactions == 1 && (readreg(&s, DSIH_INTERRUPT) & 1));
}

static void absent_transport(void)
{
    QcomDsiHostCore s;
    setup(&s, sizeof(dcs));
    start(&s);
    assert(qcom_dsi_host_core_execute(&s, dcs, sizeof(dcs), NULL, NULL) < 0);
    assert(!s.busy && s.failures == 1 && !s.transactions && !s.packets);
    assert(!(readreg(&s, DSIH_INTERRUPT) & 1));
    assert(!(readreg(&s, DSIH_TIMEOUT) & 0x111));
    /* Missing model transport is not a claim of a physical panel timeout. */
}

static void refusing_transport(void)
{
    QcomDsiHostCore s;
    Capture c = { .reject_at = 2 };
    setup(&s, sizeof(chain));
    start(&s);
    assert(qcom_dsi_host_core_execute(&s, chain, sizeof(chain), capture, &c) < 0);
    assert(c.count == 2 && s.packets == 1 && s.payload_bytes == 1);
    assert(!s.transactions && s.failures == 1 && !s.busy);
    assert(!(readreg(&s, DSIH_INTERRUPT) & 1));
}

static void malformed_packets(void)
{
    static const struct { size_t len; uint8_t bytes[12]; } bad[] = {
        { 4, { 0x11, 0, 0x05, 0x00 } }, /* no LAST */
        { 8, { 0x11, 0, 0x05, 0x80, 0x29, 0, 0x05, 0x80 } }, /* early LAST */
        { 8, { 5, 0, 0x39, 0xc0, 1, 2, 3, 4 } }, /* truncated payload */
        { 8, { 1, 0, 0x05, 0xc0, 0x11, 0xff, 0xff, 0xff } }, /* false LONG */
        { 4, { 1, 0, 0x39, 0x80 } }, /* missing LONG */
        { 4, { 0x11, 0, 0x05, 0xa0 } }, /* BTA */
        { 4, { 0x0a, 0, 0x06, 0x80 } }, /* read without BTA */
        { 4, { 0x11, 0, 0x05, 0x81 } }, /* reserved header flag */
        { 4, { 0, 0, 0x3f, 0x80 } }, /* unknown data type */
        { 4, { 0, 0, 0x39, 0xc0 } }, /* empty DCS long */
        { 4, { 0xff, 0xff, 0x39, 0xc0 } }, /* huge count, short buffer */
        { 8, { 0x11, 0, 0x05, 0, 0, 0, 0x3f, 0x80 } }, /* bad late header */
    };
    size_t i;
    for (i = 0; i < sizeof(bad) / sizeof(bad[0]); i++) {
        QcomDsiHostCore s;
        Capture c = { 0 };
        setup(&s, bad[i].len);
        start(&s);
        assert(qcom_dsi_host_core_execute(&s, bad[i].bytes, bad[i].len, capture, &c) < 0);
        assert(!c.count && !s.packets && !s.transactions && s.failures == 1);
        assert(!s.busy && !(readreg(&s, DSIH_INTERRUPT) & 1));
    }
}

static void dma_bounds(void)
{
    QcomDsiHostCore s;
    Capture c = { 0 };
    setup(&s, 4);
    WRITE(s, DSIH_DMA_BASE, 0x4001);
    assert(qcom_dsi_host_core_write(&s, DSIH_DMA_TRIGGER, 1) < 0);
    WRITE(s, DSIH_DMA_BASE, 0xfffffffc);
    WRITE(s, DSIH_DMA_LEN, 8);
    assert(qcom_dsi_host_core_write(&s, DSIH_DMA_TRIGGER, 1) < 0);
    WRITE(s, DSIH_DMA_BASE, 0x4000);
    WRITE(s, DSIH_DMA_LEN, 65540);
    assert(qcom_dsi_host_core_write(&s, DSIH_DMA_TRIGGER, 1) < 0);
    WRITE(s, DSIH_DMA_LEN, 0);
    assert(qcom_dsi_host_core_write(&s, DSIH_DMA_TRIGGER, 1) < 0);
    WRITE(s, DSIH_DMA_LEN, 3);
    assert(qcom_dsi_host_core_write(&s, DSIH_DMA_TRIGGER, 1) < 0);
    WRITE(s, DSIH_DMA_LEN, 4);
    start(&s);
    assert(qcom_dsi_host_core_execute(&s, dcs, 3, capture, &c) < 0);
    assert(!c.count && !s.transactions && !s.busy);
}

static void maximum_buffer(void)
{
    QcomDsiHostCore s;
    Capture c = { 0 };
    uint8_t *bytes = calloc(1, QCOM_DSI_HOST_DMA_LIMIT);
    assert(bytes);
    bytes[0] = 0xfa;
    bytes[1] = 0xff; /* 65530 payload + 4 header + 2 alignment */
    bytes[2] = 0x29;
    bytes[3] = 0xc0;
    setup(&s, QCOM_DSI_HOST_DMA_LIMIT);
    start(&s);
    assert(!qcom_dsi_host_core_execute(&s, bytes, QCOM_DSI_HOST_DMA_LIMIT, capture, &c));
    assert(s.transactions == 1 && s.payload_bytes == 65530 && c.count == 1);
    free(bytes);
}

static void reset_boundary(void)
{
    QcomDsiHostCore s;
    Capture c = { 0 };
    setup(&s, sizeof(dcs));
    WRITE(s, DSIH_SCRATCH0, 0x1234);
    WRITE(s, DSIH_INTERRUPT, B(1) | B(25));
    start(&s);
    WRITE(s, DSIH_CTRL, 0x1f4); /* Linux clears bit0, retains command enable */
    assert(!s.busy && s.cancellations == 1);
    WRITE(s, DSIH_RESET, 1);
    assert(s.reset_held && !qcom_dsi_host_core_irq(&s));
    assert(readreg(&s, DSIH_DMA_BASE) == 0x4000);
    assert(readreg(&s, DSIH_SCRATCH0) == 0x1234);
    assert(readreg(&s, DSIH_INTERRUPT) == (B(1) | B(25)));
    assert(qcom_dsi_host_core_write(&s, DSIH_DMA_TRIGGER, 1) < 0);
    assert(qcom_dsi_host_core_write(&s, DSIH_DMA_BASE, 0x8000) < 0);
    WRITE(s, DSIH_RESET, 0);
    WRITE(s, DSIH_CTRL, 0x1f5);
    assert(qcom_dsi_host_core_write(&s, DSIH_RESET, 1) < 0);
    start(&s);
    WRITE(s, DSIH_PHY_RESET, 0x01000001);
    assert(!s.busy);
    assert(qcom_dsi_host_core_write(&s, DSIH_DMA_TRIGGER, 1) < 0);
    assert(qcom_dsi_host_core_execute(&s, dcs, sizeof(dcs), capture, &c) < 0);
    assert(!c.count && !(readreg(&s, DSIH_INTERRUPT) & 1));
    WRITE(s, DSIH_PHY_RESET, 0);
    start(&s);
}

static void lane_disable(void)
{
    const uint32_t disabled[] = { 0x1f4, 0x1f1, 0x0f5, 0x105 };
    size_t i;
    for (i = 0; i < sizeof(disabled) / sizeof(disabled[0]); i++) {
        QcomDsiHostCore s;
        Capture c = { 0 };
        setup(&s, sizeof(dcs));
        start(&s);
        WRITE(s, DSIH_CTRL, disabled[i]);
        assert(!s.busy && s.cancellations == 1);
        assert(qcom_dsi_host_core_execute(&s, dcs, sizeof(dcs), capture, &c) < 0);
        assert(!c.count && !(readreg(&s, DSIH_INTERRUPT) & 1));
    }
}

static void irq_masks(void)
{
    QcomDsiHostCore s;
    setup(&s, 4);
    WRITE(s, DSIH_INTERRUPT, B(25));
    start(&s);
    qcom_dsi_host_core_dma_fault(&s);
    assert(readreg(&s, DSIH_FIFO_STATUS) & B(10));
    assert(!(readreg(&s, DSIH_INTERRUPT) & B(24)));
    assert(!qcom_dsi_host_core_irq(&s));
    /* ERR_MASK=1 suppresses; INTR adjacent enable=1 enables. */
    WRITE(s, DSIH_ERROR_MASK, readreg(&s, DSIH_ERROR_MASK) & ~B(9));
    assert(readreg(&s, DSIH_INTERRUPT) & B(24));
    assert(qcom_dsi_host_core_irq(&s));
    WRITE(s, DSIH_INTERRUPT, readreg(&s, DSIH_INTERRUPT));
    assert(qcom_dsi_host_core_irq(&s)); /* uncleared leaf reasserts summary */
    WRITE(s, DSIH_FIFO_STATUS, readreg(&s, DSIH_FIFO_STATUS));
    assert(!qcom_dsi_host_core_irq(&s));
    assert(!(readreg(&s, DSIH_INTERRUPT) & 1));
    assert(s.failures == 1 && !s.transactions);
}

static void ack_clear(void)
{
    QcomDsiHostCore s;
    setup(&s, 4);
    /* A direct leaf fixture stands for future RX hardware, not fabricated RX. */
    REG(s, DSIH_ACK_ERROR) = B(16) | B(20);
    WRITE(s, DSIH_ERROR_MASK, 0);
    WRITE(s, DSIH_INTERRUPT, B(25));
    assert(qcom_dsi_host_core_irq(&s));
    WRITE(s, DSIH_ACK_ERROR, B(16));
    assert(readreg(&s, DSIH_ACK_ERROR) == (B(16) | B(20)));
    WRITE(s, DSIH_ACK_ERROR, 0);
    assert(readreg(&s, DSIH_ACK_ERROR) == B(20));
    assert(qcom_dsi_host_core_irq(&s));
    WRITE(s, DSIH_ACK_ERROR, B(20));
    WRITE(s, DSIH_ACK_ERROR, 0);
    assert(!readreg(&s, DSIH_ACK_ERROR) && !qcom_dsi_host_core_irq(&s));
}

static void unsupported_mode(void)
{
    QcomDsiHostCore s;
    setup(&s, 4);
    WRITE(s, DSIH_DMA_CTRL, 0x94000000); /* broadcast */
    assert(qcom_dsi_host_core_write(&s, DSIH_DMA_TRIGGER, 1) < 0);
    WRITE(s, DSIH_DMA_CTRL, 0x04000000); /* nonembedded */
    assert(qcom_dsi_host_core_write(&s, DSIH_DMA_TRIGGER, 1) < 0);
    WRITE(s, DSIH_DMA_CTRL, 0x14000000);
    WRITE(s, DSIH_CPHY_CTRL, 1);
    assert(qcom_dsi_host_core_write(&s, DSIH_DMA_TRIGGER, 1) < 0);
    WRITE(s, DSIH_CPHY_CTRL, 0);
    WRITE(s, DSIH_TRIGGER_CTRL, 1);
    assert(qcom_dsi_host_core_write(&s, DSIH_DMA_TRIGGER, 1) < 0);
    assert(qcom_dsi_host_core_write(&s, DSIH_BTA_TRIGGER, 1) < 0);
    assert(qcom_dsi_host_core_write(&s, DSIH_MDP_TRIGGER, 1) < 0);
    assert(!s.busy && !s.transactions);
}

static void busy_configuration(void)
{
    QcomDsiHostCore s;
    setup(&s, 4);
    start(&s);
    assert(qcom_dsi_host_core_write(&s, DSIH_DMA_TRIGGER, 1) < 0);
    assert(qcom_dsi_host_core_write(&s, DSIH_DMA_BASE, 0x8000) < 0);
    assert(qcom_dsi_host_core_write(&s, DSIH_DMA_LEN, 8) < 0);
    assert(readreg(&s, DSIH_DMA_BASE) == 0x4000 && readreg(&s, DSIH_DMA_LEN) == 4);
    qcom_dsi_host_core_cancel(&s, "supplier loss fixture");
    assert(!s.busy && s.cancellations == 1);
}

static void short_header_bytes(void)
{
    QcomDsiHostCore s;
    Capture c = { 0 };
    uint8_t bytes[] = { 0xaa, 0xbb, 0xc3, 0x80 }; /* VC3 generic zero */
    setup(&s, sizeof(bytes));
    start(&s);
    assert(!qcom_dsi_host_core_execute(&s, bytes, sizeof(bytes), capture, &c));
    assert(c.count == 1 && c.channel[0] == 3 && c.len[0] == 0);
    assert(c.raw0[0] == 0xaa && c.raw1[0] == 0xbb);
}

struct Test { const char *name; void (*run)(void); };
static const struct Test tests[] = {
    {"identity", identity}, {"one_packet", one_packet},
    {"chained_packets", chained_packets}, {"absent_transport", absent_transport},
    {"refusing_transport", refusing_transport}, {"malformed_packets", malformed_packets},
    {"dma_bounds", dma_bounds}, {"maximum_buffer", maximum_buffer},
    {"reset_boundary", reset_boundary}, {"lane_disable", lane_disable},
    {"irq_masks", irq_masks}, {"ack_clear", ack_clear},
    {"unsupported_mode", unsupported_mode}, {"busy_configuration", busy_configuration},
    {"short_header_bytes", short_header_bytes},
};

int main(int argc, char **argv)
{
    size_t i;
    assert(argc == 2);
    for (i = 0; i < sizeof(tests) / sizeof(tests[0]); i++) {
        if (!strcmp(argv[1], tests[i].name)) {
            tests[i].run();
            printf("PASS %s\n", tests[i].name);
            return 0;
        }
    }
    return 2;
}
"""


class DsiHostCoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="tb371fc-dsi-core-")
        cls.addClassCleanup(cls.temp.cleanup)
        path = Path(cls.temp.name)
        harness = path / "harness.c"
        harness.write_text(HARNESS)
        cls.binary = path / "test-dsi-host"
        command = [
            os.environ.get("CC", "cc"), "-std=c11", "-O1", "-g",
            "-Wall", "-Wextra", "-Werror", "-DQCOM_DSI_HOST_CORE_ONLY",
            "-I", str(ROOT / "include"),
            str(ROOT / "hw/display/qcom-sm8250-dsi-host-core.c"), str(harness),
            "-o", str(cls.binary),
        ]
        sanitizers = os.environ.get("DSI_HOST_SANITIZERS", "undefined")
        if sanitizers:
            command += ["-fsanitize=" + sanitizers, "-fno-sanitize-recover=all",
                        "-fno-omit-frame-pointer"]
        subprocess.run(command, check=True, capture_output=True, text=True, timeout=60)

    def run_case(self, name):
        result = subprocess.run(
            [str(self.binary), name], capture_output=True, text=True, timeout=10
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.strip(), "PASS " + name)


def add_case(name):
    def test(self):
        self.run_case(name)
    test.__name__ = "test_" + name
    setattr(DsiHostCoreTests, test.__name__, test)


for case in (
    "identity", "one_packet", "chained_packets", "absent_transport",
    "refusing_transport", "malformed_packets", "dma_bounds", "maximum_buffer",
    "reset_boundary", "lane_disable", "irq_masks", "ack_clear",
    "unsupported_mode", "busy_configuration", "short_header_bytes",
):
    add_case(case)

if __name__ == "__main__":
    unittest.main(verbosity=2)
