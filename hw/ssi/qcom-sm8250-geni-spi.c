/*
 * SM8250 QUPv3 wrapper 2, GENI SPI SE0 digital reference controller.
 * SPDX-License-Identifier: GPL-2.0-only
 *
 * Consumer/helper: Lenovo 9d8abebf, spi-geni-qcom.c and
 * drivers/platform/msm/qcom-geni-se.c. Reuses QEMU's SSI bus, DMA address
 * spaces and GENI FIFO/IRQ conventions used by the existing UART/I2C models.
 * The board attaches no SSI peer: ssi_transfer() therefore samples zero.
 * This is an explicit digital profile, not a Novatek or firmware model.
 */
#include "qemu/osdep.h"
#include "hw/ssi/qcom-sm8250-geni-spi.h"
#include "hw/ssi/ssi.h"
#include "hw/core/clock.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-clock.h"
#include "hw/core/qdev-properties.h"
#include "migration/vmstate.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "qemu/error-report.h"
#include "qemu/host-utils.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "system/dma.h"

#define B(n) (UINT32_C(1) << (n))
#define M_DONE B(0)
#define M_OVERRUN B(1)
#define M_ILLEGAL B(2)
#define M_FAILURE B(3)
#define M_CANCEL B(4)
#define M_ABORT B(5)
#define M_RX_ERR B(24)
#define M_RX_WM B(26)
#define M_RX_LAST B(27)
#define M_TX_ERR B(29)
#define M_TX_WM B(30)
#define M_SECONDARY B(31)
#define M_MASK UINT32_C(0xffc07fff)
#define S_MASK UINT32_C(0x0fc07f3f)
#define DMA_DONE B(0)
#define DMA_EOT B(1)
#define DMA_SBE B(2)
#define DMA_RESET B(3)
#define DMA_CANCEL B(14)
#define DMA_TX_MASK UINT32_C(0x400f)
#define DMA_RX_MASK UINT32_C(0x77ff)
#define PROFILE_FW UINT32_C(0x00000100)
#define PROFILE_HW UINT32_C(0x20100000)
#define DATA_OP(op) ((op) >= 1 && (op) <= 3)
#define HAS_TX(op) ((op) == 1 || (op) == 3)
#define HAS_RX(op) ((op) == 2 || (op) == 3)
#define FRAGMENT B(2)

enum {
    R_FORCE, R_OUTPUT, R_CGC, R_M_CLK, R_S_CLK, R_CLK_SEL, R_CFG_START,
    R_CPHA, R_LOOP, R_CPOL, R_CS_INV, R_CS_SEL, R_BYTE_GRAN, R_DMA_MODE,
    R_TRANS_CFG, R_TX_PACK0, R_TX_PACK1, R_WORD_LEN, R_TX_LEN, R_RX_LEN,
    R_PRE_POST_DELAY, R_DELAY, R_RX_PACK0, R_RX_PACK1, R_CFG108, R_CFG109,
    R_M_CMD, R_M_STATUS, R_M_EN, R_S_CMD, R_S_STATUS, R_S_EN,
    R_TX_WM, R_RX_WM, R_RX_RFR,
    R_TX_PTR_L, R_TX_PTR_H, R_TX_ATTR, R_TX_DMA_LEN, R_TX_STATUS, R_TX_EN,
    R_RX_PTR_L, R_RX_PTR_H, R_RX_ATTR, R_RX_DMA_LEN, R_RX_STATUS, R_RX_EN,
    R_EVENT_EN, R_IRQ_EN, R_DMA_CFG, R_COUNT,
};

typedef struct SpiRegister {
    uint16_t offset;
    uint32_t mask;
} SpiRegister;

static const SpiRegister spi_registers[R_COUNT] = {
    [R_FORCE] = { 0x020, 1 }, [R_OUTPUT] = { 0x024, 0x7f },
    [R_CGC] = { 0x028, 0x37f },
    [R_M_CLK] = { 0x048, 0xfff1 }, [R_S_CLK] = { 0x04c, 0xfff1 },
    [R_CLK_SEL] = { 0x07c, 7 }, [R_CFG_START] = { 0x084, 1 },
    [R_CPHA] = { 0x224, 1 }, [R_LOOP] = { 0x22c, 1 },
    [R_CPOL] = { 0x230, 4 }, [R_CS_INV] = { 0x24c, 0xf },
    [R_CS_SEL] = { 0x250, 0xf }, [R_BYTE_GRAN] = { 0x254, 3 },
    [R_DMA_MODE] = { 0x258, 1 }, [R_TRANS_CFG] = { 0x25c, 1 },
    [R_TX_PACK0] = { 0x260, 0xfffff },
    [R_TX_PACK1] = { 0x264, 0xfffff },
    [R_WORD_LEN] = { 0x268, 0x3ff },
    [R_TX_LEN] = { 0x26c, 0xffffff },
    [R_RX_LEN] = { 0x270, 0xffffff },
    [R_PRE_POST_DELAY] = { 0x274, UINT32_MAX },
    [R_DELAY] = { 0x278, 0xfffff },
    [R_RX_PACK0] = { 0x284, 0xfffff },
    [R_RX_PACK1] = { 0x288, 0xfffff },
    [R_CFG108] = { 0x2b0, 0x307712 }, [R_CFG109] = { 0x2b4, 1 },
    [R_M_CMD] = { 0x600, UINT32_MAX },
    [R_M_STATUS] = { 0x610, M_MASK }, [R_M_EN] = { 0x614, M_MASK },
    [R_S_CMD] = { 0x630, UINT32_MAX },
    [R_S_STATUS] = { 0x640, S_MASK }, [R_S_EN] = { 0x644, S_MASK },
    [R_TX_WM] = { 0x80c, 0x3f }, [R_RX_WM] = { 0x810, 0x3f },
    [R_RX_RFR] = { 0x814, 0x3f },
    [R_TX_PTR_L] = { 0xc30, UINT32_MAX },
    [R_TX_PTR_H] = { 0xc34, UINT32_MAX }, [R_TX_ATTR] = { 0xc38, 1 },
    [R_TX_DMA_LEN] = { 0xc3c, UINT32_MAX },
    [R_TX_STATUS] = { 0xc40, DMA_TX_MASK },
    [R_TX_EN] = { 0xc48, DMA_TX_MASK },
    [R_RX_PTR_L] = { 0xd30, UINT32_MAX },
    [R_RX_PTR_H] = { 0xd34, UINT32_MAX }, [R_RX_ATTR] = { 0xd38, 0 },
    [R_RX_DMA_LEN] = { 0xd3c, UINT32_MAX },
    [R_RX_STATUS] = { 0xd40, DMA_RX_MASK },
    [R_RX_EN] = { 0xd48, DMA_RX_MASK },
    [R_EVENT_EN] = { 0xe18, 0 }, [R_IRQ_EN] = { 0xe1c, 0xf },
    [R_DMA_CFG] = { 0xe30, 0x1ff },
};

struct QcomGeniSpiState {
    SysBusDevice parent_obj;
    MemoryRegion mmio;
    MemoryRegion wrapper_version;
    MemoryRegion *dma_mr;
    AddressSpace dma_as;
    SSIBus *bus;
    Clock *clocks[QCOM_GENI_SPI_CLOCKS];
    QEMUTimer *timer;
    qemu_irq irq;
    qemu_irq cs[4];
    uint32_t profile;
    uint32_t regs[R_COUNT];
    uint32_t tx_fifo[QCOM_GENI_SPI_FIFO_WORDS];
    uint32_t rx_fifo[QCOM_GENI_SPI_FIFO_WORDS];
    uint32_t tx_count, rx_count, tx_done, rx_done;
    uint32_t rx_last_bytes;
    int64_t deadline;
    bool active, cs_active, rx_last, tx_armed, rx_armed;
    bool reset_held, loading, realized;
};

static unsigned spi_opcode(QcomGeniSpiState *s)
{
    return s->regs[R_M_CMD] >> 27;
}

static unsigned spi_bpw(QcomGeniSpiState *s)
{
    return s->regs[R_WORD_LEN] + 4;
}

static bool spi_bus_on(QcomGeniSpiState *s)
{
    return s->realized && !s->loading && !s->reset_held &&
           clock_get(s->clocks[QCOM_GENI_SPI_M_AHB]) &&
           clock_get(s->clocks[QCOM_GENI_SPI_S_AHB]);
}

static bool spi_engine_on(QcomGeniSpiState *s)
{
    return spi_bus_on(s) && clock_get_hz(s->clocks[QCOM_GENI_SPI_SE]) &&
           (s->regs[R_M_CLK] & 1) && (s->regs[R_M_CLK] >> 4);
}

static uint32_t spi_watermarks(QcomGeniSpiState *s)
{
    uint32_t status = 0;

    if (!s->regs[R_DMA_MODE]) {
        if (s->active && HAS_TX(spi_opcode(s)) &&
            s->tx_done < s->regs[R_TX_LEN] && s->regs[R_TX_WM] &&
            s->tx_count <= s->regs[R_TX_WM]) {
            status |= M_TX_WM;
        }
        if (s->rx_count > s->regs[R_RX_WM]) {
            status |= M_RX_WM;
        }
    }
    return status;
}

/*
 * The engine latches a watermark: filling or draining the FIFO does not
 * take the bit away, only a clear once the condition is gone does. Call
 * this before an access that can end the condition. A driver that clears
 * first and fills afterwards then sees a stale bit and overruns the FIFO,
 * as on the board; Linux acknowledges last for this reason.
 */
static void spi_latch_watermarks(QcomGeniSpiState *s)
{
    s->regs[R_M_STATUS] |= spi_watermarks(s);
}

static uint32_t spi_m_status(QcomGeniSpiState *s)
{
    uint32_t status = s->regs[R_M_STATUS] | spi_watermarks(s);

    if (s->regs[R_S_STATUS] & s->regs[R_S_EN]) {
        status |= M_SECONDARY;
    }
    return status;
}

static bool spi_irq_level(QcomGeniSpiState *s)
{
    uint32_t en = s->regs[R_IRQ_EN];

    return spi_bus_on(s) && clock_get(s->clocks[QCOM_GENI_SPI_SE]) &&
           (((en & B(2)) && (spi_m_status(s) & s->regs[R_M_EN])) ||
            ((en & B(3)) && (s->regs[R_S_STATUS] & s->regs[R_S_EN])) ||
            ((en & B(1)) && (s->regs[R_TX_STATUS] & s->regs[R_TX_EN])) ||
            ((en & B(0)) && (s->regs[R_RX_STATUS] & s->regs[R_RX_EN])));
}

static void spi_outputs(QcomGeniSpiState *s)
{
    for (unsigned i = 0; i < 4; i++) {
        bool selected = s->cs_active && s->regs[R_CS_SEL] == i;
        bool inverted = (s->regs[R_CS_INV] & B(i)) != 0;

        qemu_set_irq(s->cs[i], selected ? inverted : !inverted);
    }
    qemu_set_irq(s->irq, spi_irq_level(s));
}

/* Canonical byte-word packing emitted by the fixed vendor helper. */
static bool spi_format_ok(QcomGeniSpiState *s)
{
    unsigned bpw = spi_bpw(s), count, byte, vector = 0;
    uint32_t cfg[4] = { 0 };

    if (bpw != 8 && bpw != 16 && bpw != 32) {
        return false;
    }
    count = 32 / bpw;
    for (unsigned word = 0; word < count; word++) {
        for (byte = 0; byte < bpw / 8; byte++) {
            unsigned start = word * bpw + bpw - 1 - byte * 8;

            cfg[vector++] = (start << 5) | B(4) | (7 << 1);
        }
    }
    cfg[3] |= 1;
    return s->regs[R_BYTE_GRAN] == (bpw >> 4) &&
           s->regs[R_TX_PACK0] == (cfg[0] | (cfg[1] << 10)) &&
           s->regs[R_TX_PACK1] == (cfg[2] | (cfg[3] << 10)) &&
           s->regs[R_RX_PACK0] == s->regs[R_TX_PACK0] &&
           s->regs[R_RX_PACK1] == s->regs[R_TX_PACK1];
}

static void spi_unschedule(QcomGeniSpiState *s)
{
    timer_del(s->timer);
    s->deadline = -1;
}

static unsigned spi_work_words(QcomGeniSpiState *s)
{
    unsigned op = spi_opcode(s), n;

    if (!s->active || !spi_engine_on(s)) {
        return 0;
    }
    if (op == 8 || op == 9) {
        return 1;
    }
    n = 32 / spi_bpw(s);
    if (HAS_TX(op)) {
        n = MIN(n, s->regs[R_TX_LEN] - s->tx_done);
        if (s->regs[R_DMA_MODE] ? !s->tx_armed : !s->tx_count) {
            return 0;
        }
    }
    if (HAS_RX(op)) {
        n = MIN(n, s->regs[R_RX_LEN] - s->rx_done);
        if (s->regs[R_DMA_MODE] ? !s->rx_armed :
            s->rx_count == QCOM_GENI_SPI_FIFO_WORDS) {
            return 0;
        }
    }
    return n;
}

static void spi_schedule(QcomGeniSpiState *s)
{
    uint64_t cycles, hz;
    __uint128_t ns;
    unsigned n = spi_work_words(s);
    int64_t now;

    if (!n) {
        spi_unschedule(s);
    } else if (!timer_pending(s->timer)) {
        /* A digital FIFO-word quantum, not an analog edge/calibration model. */
        cycles = (uint64_t)n * (spi_bpw(s) + (s->regs[R_DELAY] & 0x3ff));
        if (!s->tx_done && !s->rx_done) {
            cycles += (s->regs[R_DELAY] >> 10) & 0x3ff;
            if (s->regs[R_M_CMD] & B(0)) {
                cycles += s->regs[R_PRE_POST_DELAY];
            }
        }
        if ((s->regs[R_M_CMD] & B(4)) &&
            (!HAS_TX(spi_opcode(s)) || s->tx_done + n == s->regs[R_TX_LEN]) &&
            (!HAS_RX(spi_opcode(s)) || s->rx_done + n == s->regs[R_RX_LEN])) {
            cycles += s->regs[R_PRE_POST_DELAY];
        }
        cycles *= s->regs[R_M_CLK] >> 4;
        hz = clock_get_hz(s->clocks[QCOM_GENI_SPI_SE]);
        ns = ((__uint128_t)cycles * NANOSECONDS_PER_SECOND + hz - 1) / hz;
        ns = MAX(ns, 1);
        now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
        if (ns <= INT64_MAX && now <= INT64_MAX - (int64_t)ns) {
            s->deadline = now + ns;
            timer_mod(s->timer, s->deadline);
            if (DATA_OP(spi_opcode(s)) || spi_opcode(s) == 8) {
                s->cs_active = true;
            }
        }
        /* No representable future deadline: remain stalled, never complete. */
    }
    spi_outputs(s);
}

static void spi_stop(QcomGeniSpiState *s, uint32_t event, bool flush)
{
    s->active = false;
    s->cs_active = false;
    s->tx_armed = s->rx_armed = false;
    spi_unschedule(s);
    s->regs[R_M_STATUS] |= event;
    if (flush) {
        memset(s->tx_fifo, 0, sizeof(s->tx_fifo));
        memset(s->rx_fifo, 0, sizeof(s->rx_fifo));
        s->tx_count = s->rx_count = 0;
        s->rx_last = false;
        s->rx_last_bytes = 0;
    }
    spi_outputs(s);
}

static bool spi_dma_access(QcomGeniSpiState *s, bool read,
                           uint8_t data[4], unsigned len)
{
    unsigned low = read ? R_TX_PTR_L : R_RX_PTR_L;
    uint64_t base = s->regs[low] | ((uint64_t)s->regs[low + 1] << 32);
    uint64_t done = (read ? s->tx_done : s->rx_done) * (spi_bpw(s) / 8);
    MemTxAttrs attrs = { .memory = true };
    MemTxResult result;

    if (base > UINT64_MAX - done || base + done > UINT64_MAX - (len - 1)) {
        result = MEMTX_ERROR;
    } else if (read) {
        result = dma_memory_read(&s->dma_as, base + done, data, len, attrs);
    } else {
        result = dma_memory_write(&s->dma_as, base + done, data, len, attrs);
    }
    if (result != MEMTX_OK) {
        s->regs[read ? R_TX_STATUS : R_RX_STATUS] |= DMA_SBE;
        spi_stop(s, M_FAILURE, false);
        return false;
    }
    return true;
}

static uint32_t spi_fifo_pop(uint32_t *fifo, uint32_t *count)
{
    uint32_t value = fifo[0];

    (*count)--;
    memmove(fifo, fifo + 1, *count * sizeof(*fifo));
    fifo[*count] = 0;
    return value;
}

static void spi_tick(void *opaque)
{
    QcomGeniSpiState *s = opaque;
    unsigned op = spi_opcode(s), n = spi_work_words(s), bpw = spi_bpw(s);
    unsigned bytes = n * bpw / 8;
    uint8_t data[4] = { 0 };
    uint32_t tx = 0, rx = 0, mask;

    s->deadline = -1;
    if (!n) {
        spi_outputs(s);
        return;
    }
    if (op == 8 || op == 9) {
        s->active = false;
        s->cs_active = op == 8;
        s->regs[R_M_STATUS] |= M_DONE;
        spi_outputs(s);
        return;
    }
    mask = bpw == 32 ? UINT32_MAX : (B(bpw) - 1);
    if (HAS_TX(op)) {
        if (s->regs[R_DMA_MODE]) {
            if (!spi_dma_access(s, true, data, bytes)) {
                return;
            }
            tx = ldl_le_p(data);
        } else {
            tx = spi_fifo_pop(s->tx_fifo, &s->tx_count);
        }
    }
    s->cs_active = true;
    spi_outputs(s);
    for (unsigned i = 0; i < n; i++) {
        uint32_t word = (tx >> (i * bpw)) & mask;
        uint32_t sample = s->regs[R_LOOP] ? word : ssi_transfer(s->bus, word);

        rx |= (sample & mask) << (i * bpw);
    }
    if (HAS_RX(op)) {
        if (s->regs[R_DMA_MODE]) {
            stl_le_p(data, rx);
            if (!spi_dma_access(s, false, data, bytes)) {
                return;
            }
        } else {
            s->rx_fifo[s->rx_count++] = rx;
        }
        s->rx_done += n;
    }
    if (HAS_TX(op)) {
        s->tx_done += n;
    }
    if ((!HAS_TX(op) || s->tx_done == s->regs[R_TX_LEN]) &&
        (!HAS_RX(op) || s->rx_done == s->regs[R_RX_LEN])) {
        s->active = false;
        s->cs_active = (s->regs[R_M_CMD] & FRAGMENT) != 0;
        s->regs[R_M_STATUS] |= M_DONE;
        if (s->regs[R_DMA_MODE]) {
            if (HAS_TX(op)) {
                s->regs[R_TX_STATUS] |= DMA_DONE |
                    (s->regs[R_TX_ATTR] ? DMA_EOT : 0);
            }
            if (HAS_RX(op)) {
                s->regs[R_RX_STATUS] |= DMA_DONE | DMA_EOT;
            }
            s->tx_armed = s->rx_armed = false;
        } else if (HAS_RX(op)) {
            s->rx_last = true;
            s->rx_last_bytes = bytes;
            s->regs[R_M_STATUS] |= M_RX_LAST;
        }
    } else if (s->regs[R_TRANS_CFG] & 1) {
        s->cs_active = false;
    }
    spi_schedule(s);
}

static void spi_command(QcomGeniSpiState *s, uint32_t value)
{
    unsigned op = value >> 27;

    if (s->active) {
        s->regs[R_M_STATUS] |= M_OVERRUN;
    } else if ((value & 0x07ffffff & ~(B(0) | FRAGMENT | B(4))) ||
               (!DATA_OP(op) && op != 8 && op != 9) ||
               s->regs[R_CS_SEL] >= 4 ||
               (DATA_OP(op) && (!spi_format_ok(s) ||
                (HAS_TX(op) && !s->regs[R_TX_LEN]) ||
                (HAS_RX(op) && !s->regs[R_RX_LEN]) ||
                (op == 3 && s->regs[R_TX_LEN] != s->regs[R_RX_LEN])))) {
        s->regs[R_M_STATUS] |= M_ILLEGAL;
    } else if (s->rx_count || s->tx_armed || s->rx_armed) {
        s->regs[R_M_STATUS] |= M_FAILURE;
    } else {
        s->regs[R_M_CMD] = value;
        s->tx_done = s->rx_done = 0;
        s->active = true;
        s->rx_last = false;
        s->rx_last_bytes = 0;
        s->regs[R_M_STATUS] &= ~(M_DONE | M_CANCEL | M_ABORT | M_RX_LAST);
    }
    spi_schedule(s);
}

static int spi_index(hwaddr offset)
{
    for (unsigned i = 0; i < R_COUNT; i++) {
        if (spi_registers[i].offset == offset) {
            return i;
        }
    }
    return -1;
}

static MemTxResult spi_bad(hwaddr offset, bool write)
{
    qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_SM8250_GENI_SPI
                  ": rejected %s at 0x%" HWADDR_PRIx "\n",
                  write ? "write" : "read", offset);
    return MEMTX_ERROR;
}

static MemTxResult spi_read(void *opaque, hwaddr offset, uint64_t *value,
                           unsigned size, MemTxAttrs attrs)
{
    QcomGeniSpiState *s = opaque;
    int index = spi_index(offset);

    *value = 0;
    if (size != 4 || (offset & 3) || !spi_bus_on(s)) {
        return spi_bad(offset, false);
    }
    switch (offset) {
    case 0x000: case 0x004: /* No firmware configuration revision claimed. */
    case 0x064: /* FIFO interface present; no GSI engine selected. */
    case 0x604: case 0x618: case 0x634: case 0x648:
    case 0xc44: case 0xc58: case 0xd44: case 0xd58: case 0xd60:
    case 0x908: case 0x910: case 0x914:
        return MEMTX_OK;
    case 0x040: *value = s->active ? 1 : 0; return MEMTX_OK;
    case 0x060: *value = spi_engine_on(s) ? 1 : 0; return MEMTX_OK;
    case 0x068: case 0x06c: *value = PROFILE_FW; return MEMTX_OK;
    case 0x610: *value = spi_m_status(s); return MEMTX_OK;
    case 0x780:
        if (s->rx_count) {
            spi_latch_watermarks(s);
            *value = spi_fifo_pop(s->rx_fifo, &s->rx_count);
            if (!s->rx_count) {
                s->rx_last = false;
                s->rx_last_bytes = 0;
            }
        } else {
            s->regs[R_M_STATUS] |= M_RX_ERR;
        }
        spi_schedule(s);
        return MEMTX_OK;
    case 0x800: *value = s->tx_count; return MEMTX_OK;
    case 0x804:
        *value = s->rx_count;
        if (s->rx_last && s->rx_count) {
            *value |= B(31) | (s->rx_last_bytes << 28);
        }
        return MEMTX_OK;
    case 0xc54:
        *value = s->tx_armed ? s->regs[R_TX_DMA_LEN] -
            s->tx_done * (spi_bpw(s) / 8) : 0;
        return MEMTX_OK;
    case 0xd54:
        *value = s->rx_armed ? s->regs[R_RX_DMA_LEN] -
            s->rx_done * (spi_bpw(s) / 8) : 0;
        return MEMTX_OK;
    case 0xe24: case 0xe28: *value = PROFILE_HW; return MEMTX_OK;
    case 0xe40:
        *value = (s->tx_armed ? 1 : 0) | (s->rx_armed ? 2 : 0);
        return MEMTX_OK;
    case 0xc4c: case 0xc50: *value = s->regs[R_TX_EN]; return MEMTX_OK;
    case 0xd4c: case 0xd50: *value = s->regs[R_RX_EN]; return MEMTX_OK;
    default:
        if (index >= 0) {
            *value = s->regs[index];
            return MEMTX_OK;
        }
        return spi_bad(offset, false);
    }
}

static bool spi_dma_program(QcomGeniSpiState *s, bool tx, uint32_t length)
{
    unsigned lenreg = tx ? R_TX_DMA_LEN : R_RX_DMA_LEN;
    unsigned total = tx ? R_TX_LEN : R_RX_LEN;
    unsigned ptr = tx ? R_TX_PTR_L : R_RX_PTR_L;
    unsigned status = tx ? R_TX_STATUS : R_RX_STATUS;
    uint64_t base = s->regs[ptr] | ((uint64_t)s->regs[ptr + 1] << 32);

    if (!s->active || !s->regs[R_DMA_MODE] ||
        (tx ? !HAS_TX(spi_opcode(s)) || s->tx_armed :
              !HAS_RX(spi_opcode(s)) || s->rx_armed)) {
        return false;
    }
    s->regs[lenreg] = length;
    if (!length || length != s->regs[total] * (spi_bpw(s) / 8) ||
        base > UINT64_MAX - (length - 1)) {
        s->regs[status] |= DMA_SBE;
        spi_stop(s, M_FAILURE, false);
    } else if (tx) {
        s->tx_armed = true;
    } else {
        s->rx_armed = true;
    }
    return true;
}

static MemTxResult spi_write(void *opaque, hwaddr offset, uint64_t value,
                            unsigned size, MemTxAttrs attrs)
{
    QcomGeniSpiState *s = opaque;
    uint32_t v = value;
    int i = spi_index(offset);

    if (size != 4 || (offset & 3) || !spi_bus_on(s)) {
        return spi_bad(offset, true);
    }
    switch (offset) {
    case 0x600: spi_command(s, v); return MEMTX_OK;
    case 0x604:
        if (!v || (v & ~7U) || (v & (v - 1))) {
            return spi_bad(offset, true);
        }
        if (v & (B(1) | B(2))) {
            if (s->tx_armed) {
                s->regs[R_TX_STATUS] |= DMA_CANCEL;
            }
            if (s->rx_armed) {
                s->regs[R_RX_STATUS] |= DMA_CANCEL;
            }
        }
        spi_stop(s, v == B(2) ? M_CANCEL : v == B(1) ? M_ABORT : 0, true);
        return MEMTX_OK;
    case 0x630:
        s->regs[R_S_CMD] = v;
        s->regs[R_S_STATUS] |= M_ILLEGAL;
        break;
    case 0x634:
        if (!v || (v & ~7U) || (v & (v - 1))) {
            return spi_bad(offset, true);
        }
        s->regs[R_S_STATUS] |= v == B(2) ? M_CANCEL : v == B(1) ? M_ABORT : 0;
        break;
    case 0x618: s->regs[R_M_STATUS] &= ~v; break;
    case 0x648: s->regs[R_S_STATUS] &= ~v; break;
    case 0xc44: s->regs[R_TX_STATUS] &= ~v; break;
    case 0xd44: s->regs[R_RX_STATUS] &= ~v; break;
    case 0xc4c: case 0xc50: case 0xd4c: case 0xd50: {
        unsigned en = offset < 0xd00 ? R_TX_EN : R_RX_EN;

        if (v & ~spi_registers[en].mask) {
            return spi_bad(offset, true);
        }
        if ((offset & 0xff) == 0x4c) {
            s->regs[en] |= v;
        } else {
            s->regs[en] &= ~v;
        }
        break;
    }
    case 0xc58: case 0xd58:
        if (v != 1) {
            return spi_bad(offset, true);
        }
        if (offset == 0xc58) {
            s->tx_armed = false;
            s->regs[R_TX_STATUS] = DMA_RESET;
        } else {
            s->rx_armed = false;
            s->regs[R_RX_STATUS] = DMA_RESET;
        }
        break;
    case 0xd60:
        if (v != 1) {
            return spi_bad(offset, true);
        }
        s->rx_armed = false;
        s->regs[R_RX_STATUS] |= B(4);
        break;
    case 0x700:
        if (s->regs[R_DMA_MODE]) {
            return spi_bad(offset, true);
        }
        spi_latch_watermarks(s);
        if (s->tx_count == QCOM_GENI_SPI_FIFO_WORDS) {
            s->regs[R_M_STATUS] |= M_TX_ERR;
        } else {
            s->tx_fifo[s->tx_count++] = v;
        }
        break;
    case 0xc3c: case 0xd3c:
        if (!spi_dma_program(s, offset == 0xc3c, v)) {
            return spi_bad(offset, true);
        }
        break;
    case 0x610: case 0x640: case 0xc40: case 0xd40:
        return spi_bad(offset, true);
    default:
        if (i < 0) {
            return spi_bad(offset, true);
        }
        /* These field registers are masked by hardware. The fixed helper
         * writes all-ones IRQ_EN and an initial signed -2 RX_RFR watermark. */
        if (i == R_IRQ_EN || i == R_TX_WM || i == R_RX_WM || i == R_RX_RFR) {
            v &= spi_registers[i].mask;
        } else if (v & ~spi_registers[i].mask) {
            return spi_bad(offset, true);
        }
        if (s->active && i <= R_CFG109 && i != R_M_CLK) {
            return spi_bad(offset, true);
        }
        if (((i >= R_TX_PTR_L && i <= R_TX_ATTR) && s->tx_armed) ||
            ((i >= R_RX_PTR_L && i <= R_RX_ATTR) && s->rx_armed)) {
            return spi_bad(offset, true);
        }
        if (i == R_M_CLK) {
            spi_unschedule(s);
        }
        if (i == R_TX_WM || i == R_RX_WM) {
            spi_latch_watermarks(s);
        }
        s->regs[i] = v;
        if (i == R_FORCE && v) {
            s->cs_active = false;
        }
        break;
    }
    spi_schedule(s);
    return MEMTX_OK;
}

static const MemoryRegionOps spi_ops = {
    .read_with_attrs = spi_read,
    .write_with_attrs = spi_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
    .impl = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
};

/* The fixed platform helper's only wrapper-common MMIO is HW_VER at +4.
 * Follow the existing HS UART's bounded, AHB-qualified version view. The
 * separate wrapper address remains readable with the SE clock stopped. */
static MemTxResult spi_wrapper_read(void *opaque, hwaddr offset,
                                   uint64_t *value, unsigned size,
                                   MemTxAttrs attrs)
{
    QcomGeniSpiState *s = opaque;

    *value = 0;
    if (offset || size != 4 || !spi_bus_on(s)) {
        qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_SM8250_GENI_SPI
                      ": rejected wrapper read offset=0x%" HWADDR_PRIx
                      " size=%u\n", offset, size);
        return MEMTX_ERROR;
    }
    *value = QCOM_GENI_SPI_WRAPPER_VERSION;
    return MEMTX_OK;
}

static MemTxResult spi_wrapper_write(void *opaque, hwaddr offset,
                                    uint64_t value, unsigned size,
                                    MemTxAttrs attrs)
{
    qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_SM8250_GENI_SPI
                  ": rejected wrapper write offset=0x%" HWADDR_PRIx
                  " size=%u\n", offset, size);
    return MEMTX_ERROR;
}

static const MemoryRegionOps spi_wrapper_ops = {
    .read_with_attrs = spi_wrapper_read,
    .write_with_attrs = spi_wrapper_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
    .impl = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
};

static void spi_clear(QcomGeniSpiState *s)
{
    spi_unschedule(s);
    memset(s->regs, 0, sizeof(s->regs));
    memset(s->tx_fifo, 0, sizeof(s->tx_fifo));
    memset(s->rx_fifo, 0, sizeof(s->rx_fifo));
    s->tx_count = s->rx_count = s->tx_done = s->rx_done = 0;
    s->rx_last_bytes = 0;
    s->active = s->cs_active = s->rx_last = s->tx_armed = s->rx_armed = false;
    spi_outputs(s);
}

static void spi_reset(DeviceState *dev)
{
    spi_clear(QCOM_SM8250_GENI_SPI(dev));
}

static void spi_reset_input(void *opaque, int n, int level)
{
    QcomGeniSpiState *s = opaque;

    s->reset_held = level;
    if (level) {
        spi_clear(s);
    } else {
        spi_schedule(s);
    }
}

static void spi_clock(void *opaque, ClockEvent event)
{
    QcomGeniSpiState *s = opaque;

    if (!s->realized || s->loading) {
        return;
    }
    /* No partial analog word is committed across a stopped/changed clock. */
    spi_unschedule(s);
    spi_schedule(s);
}

static int spi_pre_load(void *opaque)
{
    QcomGeniSpiState *s = opaque;

    s->loading = true;
    spi_unschedule(s);
    return 0;
}

static int spi_post_load(void *opaque, int version_id)
{
    QcomGeniSpiState *s = opaque;
    unsigned op = spi_opcode(s), bpw = spi_bpw(s);

    if (s->profile != QCOM_GENI_SPI_PROFILE ||
        s->tx_count > QCOM_GENI_SPI_FIFO_WORDS ||
        s->rx_count > QCOM_GENI_SPI_FIFO_WORDS ||
        s->tx_done > 0xffffff || s->rx_done > 0xffffff ||
        s->rx_last_bytes > 4 ||
        (s->rx_last != (s->rx_last_bytes != 0)) ||
        (s->rx_last && (!s->rx_count || s->active)) ||
        (s->cs_active && s->regs[R_CS_SEL] >= 4) || s->deadline < -1 ||
        (timer_pending(s->timer) != (s->deadline >= 0)) ||
        (timer_pending(s->timer) && timer_expire_time_ns(s->timer) != s->deadline)) {
        goto invalid;
    }
    for (unsigned i = 0; i < R_COUNT; i++) {
        if ((s->regs[i] & ~spi_registers[i].mask) ||
            (s->reset_held && s->regs[i])) {
            goto invalid;
        }
    }
    if (s->regs[R_M_STATUS] & M_SECONDARY) {
        goto invalid;
    }
    for (unsigned i = 0; i < QCOM_GENI_SPI_FIFO_WORDS; i++) {
        if ((i >= s->tx_count && s->tx_fifo[i]) ||
            (i >= s->rx_count && s->rx_fifo[i])) {
            goto invalid;
        }
    }
    if (s->reset_held && (s->active || s->cs_active || s->tx_count ||
        s->rx_count || s->tx_done || s->rx_done || s->rx_last ||
        s->tx_armed || s->rx_armed || s->deadline != -1)) {
        goto invalid;
    }
    if (s->active && ((!DATA_OP(op) && op != 8 && op != 9) ||
        s->regs[R_CS_SEL] >= 4 ||
        (!HAS_TX(op) && s->tx_done) || (!HAS_RX(op) && s->rx_done) ||
        (s->regs[R_M_CMD] & 0x07ffffff & ~(B(0) | FRAGMENT | B(4))) ||
        (DATA_OP(op) && (!spi_format_ok(s) ||
         (HAS_TX(op) && s->tx_done >= s->regs[R_TX_LEN]) ||
         (HAS_RX(op) && s->rx_done >= s->regs[R_RX_LEN]) ||
         (op == 3 && (s->regs[R_TX_LEN] != s->regs[R_RX_LEN] ||
                     s->tx_done != s->rx_done)))))) {
        goto invalid;
    }
    if ((s->tx_armed || s->rx_armed) &&
        (!s->active || !s->regs[R_DMA_MODE] || !spi_format_ok(s))) {
        goto invalid;
    }
    for (unsigned tx = 0; tx < 2; tx++) {
        bool armed = tx ? s->tx_armed : s->rx_armed;
        unsigned ptr = tx ? R_TX_PTR_L : R_RX_PTR_L;
        unsigned len = tx ? R_TX_DMA_LEN : R_RX_DMA_LEN;
        unsigned total = tx ? R_TX_LEN : R_RX_LEN;
        uint64_t base = s->regs[ptr] | ((uint64_t)s->regs[ptr + 1] << 32);

        if (armed && ((tx ? !HAS_TX(op) : !HAS_RX(op)) ||
            !s->regs[len] || s->regs[len] != s->regs[total] * (bpw / 8) ||
            base > UINT64_MAX - (s->regs[len] - 1))) {
            goto invalid;
        }
    }
    s->loading = false;
    if (timer_pending(s->timer) && !spi_work_words(s)) {
        goto invalid;
    }
    if (!s->active && s->deadline != -1) {
        goto invalid;
    }
    spi_schedule(s);
    return 0;
invalid:
    s->loading = true;
    spi_unschedule(s);
    error_report(TYPE_QCOM_SM8250_GENI_SPI ": invalid incoming state");
    return -EINVAL;
}

static const VMStateDescription spi_vmstate = {
    .name = TYPE_QCOM_SM8250_GENI_SPI,
    .version_id = 1,
    .minimum_version_id = 1,
    .pre_load = spi_pre_load,
    .post_load = spi_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(profile, QcomGeniSpiState),
        VMSTATE_UINT32_ARRAY(regs, QcomGeniSpiState, R_COUNT),
        VMSTATE_UINT32_ARRAY(tx_fifo, QcomGeniSpiState, QCOM_GENI_SPI_FIFO_WORDS),
        VMSTATE_UINT32_ARRAY(rx_fifo, QcomGeniSpiState, QCOM_GENI_SPI_FIFO_WORDS),
        VMSTATE_UINT32(tx_count, QcomGeniSpiState),
        VMSTATE_UINT32(rx_count, QcomGeniSpiState),
        VMSTATE_UINT32(tx_done, QcomGeniSpiState),
        VMSTATE_UINT32(rx_done, QcomGeniSpiState),
        VMSTATE_UINT32(rx_last_bytes, QcomGeniSpiState),
        VMSTATE_BOOL(active, QcomGeniSpiState),
        VMSTATE_BOOL(cs_active, QcomGeniSpiState),
        VMSTATE_BOOL(rx_last, QcomGeniSpiState),
        VMSTATE_BOOL(tx_armed, QcomGeniSpiState),
        VMSTATE_BOOL(rx_armed, QcomGeniSpiState),
        VMSTATE_BOOL(reset_held, QcomGeniSpiState),
        VMSTATE_INT64(deadline, QcomGeniSpiState),
        VMSTATE_CLOCK(clocks[0], QcomGeniSpiState),
        VMSTATE_CLOCK(clocks[1], QcomGeniSpiState),
        VMSTATE_CLOCK(clocks[2], QcomGeniSpiState),
        VMSTATE_TIMER_PTR(timer, QcomGeniSpiState),
        VMSTATE_END_OF_LIST()
    },
};

static void spi_bool(Object *obj, Visitor *v, const char *name,
                     void *opaque, Error **errp)
{
    QcomGeniSpiState *s = QCOM_SM8250_GENI_SPI(obj);
    bool value;

    switch ((uintptr_t)opaque) {
    case 0: value = spi_irq_level(s); break;
    case 1: value = spi_bus_on(s); break;
    case 2: value = spi_engine_on(s); break;
    case 3: value = s->active; break;
    case 4: value = s->cs_active; break;
    default: g_assert_not_reached();
    }
    visit_type_bool(v, name, &value, errp);
}

static const Property spi_properties[] = {
    DEFINE_PROP_LINK("dma-memory", QcomGeniSpiState, dma_mr,
                     TYPE_MEMORY_REGION, MemoryRegion *),
};

static void spi_realize(DeviceState *dev, Error **errp)
{
    QcomGeniSpiState *s = QCOM_SM8250_GENI_SPI(dev);

    if (!s->dma_mr) {
        error_setg(errp, TYPE_QCOM_SM8250_GENI_SPI ": explicit DMA space required");
        return;
    }
    for (unsigned i = 0; i < QCOM_GENI_SPI_CLOCKS; i++) {
        if (!clock_has_source(s->clocks[i])) {
            error_setg(errp, TYPE_QCOM_SM8250_GENI_SPI ": explicit clocks required");
            return;
        }
    }
    address_space_init(&s->dma_as, s->dma_mr, TYPE_QCOM_SM8250_GENI_SPI "-dma");
    s->realized = true;
    spi_clear(s);
}

static void spi_init(Object *obj)
{
    QcomGeniSpiState *s = QCOM_SM8250_GENI_SPI(obj);
    static const char *const clocks[] = { "se-clk", "m-ahb", "s-ahb" };
    static const char *const props[] = {
        "irq-level", "bus-available", "engine-available", "command-active",
        "cs-active",
    };

    s->profile = QCOM_GENI_SPI_PROFILE;
    s->deadline = -1;
    s->timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, spi_tick, s);
    s->bus = ssi_create_bus(DEVICE(obj), "spi");
    memory_region_init_io(&s->mmio, obj, &spi_ops, s,
                          TYPE_QCOM_SM8250_GENI_SPI, QCOM_GENI_SPI_SIZE);
    sysbus_init_mmio(SYS_BUS_DEVICE(obj), &s->mmio);
    memory_region_init_io(&s->wrapper_version, obj, &spi_wrapper_ops, s,
                          TYPE_QCOM_SM8250_GENI_SPI "/wrapper-version",
                          QCOM_GENI_SPI_WRAPPER_WINDOW_BYTES);
    sysbus_init_mmio(SYS_BUS_DEVICE(obj), &s->wrapper_version);
    sysbus_init_irq(SYS_BUS_DEVICE(obj), &s->irq);
    qdev_init_gpio_out_named(DEVICE(obj), s->cs, "cs", 4);
    qdev_init_gpio_in_named(DEVICE(obj), spi_reset_input, "reset", 1);
    for (unsigned i = 0; i < ARRAY_SIZE(clocks); i++) {
        s->clocks[i] = qdev_init_clock_in(DEVICE(obj), clocks[i], spi_clock,
                                         s, ClockUpdate);
    }
    for (unsigned i = 0; i < ARRAY_SIZE(props); i++) {
        object_property_add(obj, props[i], "bool", spi_bool, NULL, NULL,
                            (void *)(uintptr_t)i);
    }
}

static void spi_finalize(Object *obj)
{
    QcomGeniSpiState *s = QCOM_SM8250_GENI_SPI(obj);

    timer_free(s->timer);
    if (s->realized) {
        address_space_destroy(&s->dma_as);
    }
}

static void spi_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);

    dc->realize = spi_realize;
    dc->vmsd = &spi_vmstate;
    dc->user_creatable = false;
    dc->desc = "SM8250 GENI SPI FIFO and DMA digital reference master";
    device_class_set_legacy_reset(dc, spi_reset);
    device_class_set_props(dc, spi_properties);
}

static const TypeInfo spi_info = {
    .name = TYPE_QCOM_SM8250_GENI_SPI,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(QcomGeniSpiState),
    .instance_init = spi_init,
    .instance_finalize = spi_finalize,
    .class_init = spi_class_init,
};

static void spi_register_types(void)
{
    type_register_static(&spi_info);
}
type_init(spi_register_types)
