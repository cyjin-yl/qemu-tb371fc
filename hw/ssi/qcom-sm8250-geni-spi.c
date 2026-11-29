/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * SM8250 QUPv3 wrapper 2 SE0 SPI, finite empty-bus reference.
 *
 * The original DT places this controller at 0x880000, SPI 373. Register,
 * opcode, IRQ and FIFO sequencing come from TB371FC vendor revision
 * 9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1 spi-geni-qcom.c and the
 * drivers/platform/msm/qcom-geni-se.c helper, checked against the original
 * Image. See tb371fc/docs/geni-spi-reference.md for the exact source pins.
 *
 * This is an explicit digital reference, not captured firmware or hardware.
 * There is no peripheral: every normal RX bit samples a reference pull-up.
 * The bounded internal loopback uses actual transmitted bytes. No Novatek
 * identity, memory map, firmware, touch samples or peripheral success exists.
 * SPI has no address ACK; clocking a complete empty-bus transaction is a real
 * controller completion, while the consumer must reject the returned chip ID.
 *
 * Only 8-bit packed FIFO transfers up to the declared 64-byte capacity are
 * implemented. DMA descriptors retain metadata but never access memory or
 * report DMA_DONE. Unsupported DMA returns command failure and slave-bus
 * error; the pinned driver's timeout/cancel path remains available. No GSI
 * events are generated. Unknown MMIO offsets return MEMTX_ERROR.
 */
#include "qemu/osdep.h"
#include "hw/ssi/qcom-sm8250-geni-spi.h"
#include "hw/core/clock.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-clock.h"
#include "migration/vmstate.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "qemu/error-report.h"
#include "qemu/log.h"
#include "qemu/module.h"

#define BIT32(n) (UINT32_C(1) << (n))
#define M_DONE BIT32(0)
#define M_OVERRUN BIT32(1)
#define M_ILLEGAL BIT32(2)
#define M_FAILURE BIT32(3)
#define M_CANCEL BIT32(4)
#define M_ABORT BIT32(5)
#define M_RX_READ_ERROR BIT32(24)
#define M_RX_WATERMARK BIT32(26)
#define M_RX_LAST BIT32(27)
#define M_TX_WRITE_ERROR BIT32(29)
#define M_TX_WATERMARK BIT32(30)
#define M_STATUS_MASK (UINT32_C(0x0000003f) | M_RX_READ_ERROR | \
                       M_RX_WATERMARK | M_RX_LAST | M_TX_WRITE_ERROR | \
                       M_TX_WATERMARK)
#define M_ENABLE_MASK UINT32_C(0xffc07fff)
#define S_ENABLE_MASK UINT32_C(0x0fc07f3f)
#define DMA_SBE BIT32(2)
#define DMA_RESET_DONE BIT32(3)
#define DMA_FLUSH_DONE BIT32(4)
#define DMA_TX_ENABLE_MASK UINT32_C(0x0000400f)
#define DMA_RX_ENABLE_MASK UINT32_C(0x000077ff)
#define PACK0 UINT32_C(0x0007f8fe)
#define PACK1 UINT32_C(0x000ffefe)
#define FRAGMENTATION BIT32(2)

enum {
    R_FORCE, R_OUTPUT, R_CGC, R_M_CLK, R_S_CLK, R_CLK_SEL, R_CFG_START,
    R_CPHA, R_LOOPBACK, R_CPOL, R_CS_INV, R_CS_SEL, R_BYTE_GRAN, R_DMA_MODE,
    R_TRANS_CFG, R_TX_PACK0, R_TX_PACK1, R_WORD_LEN, R_TX_LEN, R_RX_LEN,
    R_PRE_POST_DELAY, R_DELAY, R_RX_PACK0, R_RX_PACK1, R_CFG108, R_CFG109,
    R_M_CMD, R_M_STATUS, R_M_EN, R_S_CMD, R_S_STATUS, R_S_EN,
    R_TX_WM, R_RX_WM, R_RX_RFR,
    R_DMA_TX_PTR_L, R_DMA_TX_PTR_H, R_DMA_TX_ATTR, R_DMA_TX_LEN,
    R_DMA_TX_STATUS, R_DMA_TX_EN,
    R_DMA_RX_PTR_L, R_DMA_RX_PTR_H, R_DMA_RX_ATTR, R_DMA_RX_LEN,
    R_DMA_RX_STATUS, R_DMA_RX_EN, R_GSI_EN, R_IRQ_EN, R_DMA_CFG, R_COUNT,
};

typedef struct GeniSPIRegister {
    hwaddr offset;
    uint32_t mask;
} GeniSPIRegister;

static const GeniSPIRegister registers[R_COUNT] = {
    [R_FORCE] = { 0x020, 0x00000001 },
    [R_OUTPUT] = { 0x024, 0x0000007f },
    [R_CGC] = { 0x028, 0x0000037f },
    [R_M_CLK] = { 0x048, 0x0000fff1 },
    [R_S_CLK] = { 0x04c, 0x0000fff1 },
    [R_CLK_SEL] = { 0x07c, 0x00000007 },
    [R_CFG_START] = { 0x084, 0x00000001 },
    [R_CPHA] = { 0x224, 0x00000001 },
    [R_LOOPBACK] = { 0x22c, 0x00000003 },
    [R_CPOL] = { 0x230, 0x00000004 },
    [R_CS_INV] = { 0x24c, 0x0000000f },
    [R_CS_SEL] = { 0x250, 0x0000000f },
    [R_BYTE_GRAN] = { 0x254, 0x00000003 },
    [R_DMA_MODE] = { 0x258, 0x00000001 },
    [R_TRANS_CFG] = { 0x25c, 0x00000001 },
    [R_TX_PACK0] = { 0x260, 0x000fffff },
    [R_TX_PACK1] = { 0x264, 0x000fffff },
    [R_WORD_LEN] = { 0x268, 0x000003ff },
    [R_TX_LEN] = { 0x26c, 0x00ffffff },
    [R_RX_LEN] = { 0x270, 0x00ffffff },
    [R_PRE_POST_DELAY] = { 0x274, 0xffffffff },
    [R_DELAY] = { 0x278, 0x000fffff },
    [R_RX_PACK0] = { 0x284, 0x000fffff },
    [R_RX_PACK1] = { 0x288, 0x000fffff },
    [R_CFG108] = { 0x2b0, 0x00307712 },
    [R_CFG109] = { 0x2b4, 0x00000001 },
    [R_M_CMD] = { 0x600, 0xffffffff },
    [R_M_STATUS] = { 0x610, M_STATUS_MASK },
    [R_M_EN] = { 0x614, M_ENABLE_MASK },
    [R_S_CMD] = { 0x630, 0xffffffff },
    [R_S_STATUS] = { 0x640, 0x0000003c },
    [R_S_EN] = { 0x644, S_ENABLE_MASK },
    [R_TX_WM] = { 0x80c, 0x0000003f },
    [R_RX_WM] = { 0x810, 0x0000003f },
    [R_RX_RFR] = { 0x814, 0x0000003f },
    [R_DMA_TX_PTR_L] = { 0xc30, 0xffffffff },
    [R_DMA_TX_PTR_H] = { 0xc34, 0xffffffff },
    [R_DMA_TX_ATTR] = { 0xc38, 0x00000001 },
    [R_DMA_TX_LEN] = { 0xc3c, 0xffffffff },
    [R_DMA_TX_STATUS] = { 0xc40, DMA_SBE | DMA_RESET_DONE },
    [R_DMA_TX_EN] = { 0xc48, DMA_TX_ENABLE_MASK },
    [R_DMA_RX_PTR_L] = { 0xd30, 0xffffffff },
    [R_DMA_RX_PTR_H] = { 0xd34, 0xffffffff },
    [R_DMA_RX_ATTR] = { 0xd38, 0x00000000 },
    [R_DMA_RX_LEN] = { 0xd3c, 0xffffffff },
    [R_DMA_RX_STATUS] = { 0xd40, DMA_SBE | DMA_RESET_DONE | DMA_FLUSH_DONE },
    [R_DMA_RX_EN] = { 0xd48, DMA_RX_ENABLE_MASK },
    [R_GSI_EN] = { 0xe18, 0x0000000f },
    [R_IRQ_EN] = { 0xe1c, 0x0000000f },
    [R_DMA_CFG] = { 0xe30, 0x000001ff },
};

struct QcomGeniSPIState {
    SysBusDevice parent_obj;
    MemoryRegion mmio;
    qemu_irq irq;
    Clock *se_clk, *m_ahb, *s_ahb;
    uint32_t profile;
    uint32_t regs[R_COUNT];
    bool ready, loading, reset_input, reset_held;
    uint8_t reset_wire;
    uint64_t input_periods[3];
    bool active, cs_asserted;
    uint8_t selected_cs, opcode;
    uint32_t tx_remaining, rx_expected;
    uint8_t rx_fifo[QCOM_GENI_SPI_FIFO_BYTES];
    uint32_t rx_count, rx_position;
    uint8_t last_tx[QCOM_GENI_SPI_FIFO_BYTES];
    uint32_t last_tx_size;
    uint64_t tx_bytes, rx_bytes, commands, rejected_accesses, dma_rejections;
};

static bool bus_available(QcomGeniSPIState *s)
{
    return s->ready && !s->loading && !s->reset_input && !s->reset_held &&
           clock_get(s->m_ahb) && clock_get(s->s_ahb);
}

static bool engine_available(QcomGeniSPIState *s)
{
    return bus_available(s) && clock_get(s->se_clk);
}

static unsigned rx_words(QcomGeniSPIState *s)
{
    return DIV_ROUND_UP(s->rx_count - s->rx_position, 4);
}

static bool irq_level(QcomGeniSPIState *s)
{
    uint32_t gate = s->regs[R_IRQ_EN];

    return engine_available(s) &&
        (((gate & BIT32(2)) && (s->regs[R_M_STATUS] & s->regs[R_M_EN])) ||
         ((gate & BIT32(3)) && (s->regs[R_S_STATUS] & s->regs[R_S_EN])) ||
         ((gate & BIT32(1)) &&
          (s->regs[R_DMA_TX_STATUS] & s->regs[R_DMA_TX_EN])) ||
         ((gate & BIT32(0)) &&
          (s->regs[R_DMA_RX_STATUS] & s->regs[R_DMA_RX_EN])));
}

static void update_irq(QcomGeniSPIState *s)
{
    /* Watermarks are level conditions; W1C cannot suppress an unserviced FIFO. */
    s->regs[R_M_STATUS] &= ~(M_TX_WATERMARK | M_RX_WATERMARK);
    if (s->active && s->tx_remaining && s->regs[R_TX_WM]) {
        s->regs[R_M_STATUS] |= M_TX_WATERMARK;
    }
    if (rx_words(s) > s->regs[R_RX_WM]) {
        s->regs[R_M_STATUS] |= M_RX_WATERMARK;
    }
    qemu_set_irq(s->irq, irq_level(s));
}

static void flush_transaction(QcomGeniSPIState *s)
{
    s->active = false;
    s->cs_asserted = false;
    s->selected_cs = 0;
    s->opcode = 0;
    s->tx_remaining = 0;
    s->rx_expected = 0;
    memset(s->rx_fifo, 0, sizeof(s->rx_fifo));
    s->rx_count = s->rx_position = 0;
    s->regs[R_M_STATUS] &= ~(M_TX_WATERMARK | M_RX_WATERMARK | M_RX_LAST);
}

static void reset_state(QcomGeniSPIState *s)
{
    memset(s->regs, 0, sizeof(s->regs));
    flush_transaction(s);
    memset(s->last_tx, 0, sizeof(s->last_tx));
    s->last_tx_size = 0;
    s->tx_bytes = s->rx_bytes = s->commands = 0;
    s->rejected_accesses = s->dma_rejections = 0;
    s->reset_held = s->reset_input;
    update_irq(s);
}

static void reset_input(void *opaque, int n, int level)
{
    QcomGeniSPIState *s = opaque;

    s->reset_input = !!level;
    if (s->ready && !s->loading && level) {
        reset_state(s);
    }
    s->reset_held = !!level;
    update_irq(s);
}

static void clock_changed(void *opaque, ClockEvent event)
{
    QcomGeniSPIState *s = opaque;

    if (!s->ready || s->loading) {
        return;
    }
    if (!engine_available(s) && (s->active || s->cs_asserted)) {
        /* An interrupted transfer is cancelled, never completed successfully. */
        flush_transaction(s);
        s->regs[R_M_STATUS] |= M_ABORT | M_FAILURE;
    }
    update_irq(s);
}

static void complete_command(QcomGeniSPIState *s)
{
    s->active = false;
    s->tx_remaining = 0;
    if (!(s->regs[R_M_CMD] & FRAGMENTATION)) {
        s->cs_asserted = false;
    }
    s->regs[R_M_STATUS] |= M_DONE;
    if (s->rx_count != s->rx_position) {
        s->regs[R_M_STATUS] |= M_RX_LAST;
    }
    update_irq(s);
}

static bool format_supported(QcomGeniSPIState *s, uint8_t op)
{
    if (s->regs[R_WORD_LEN] != 4 || s->regs[R_BYTE_GRAN] ||
        s->regs[R_LOOPBACK] > 1 || s->regs[R_CS_SEL] > 3 ||
        !(s->regs[R_M_CLK] & 1) || !(s->regs[R_M_CLK] >> 4)) {
        return false;
    }
    if ((op & 1) && (s->regs[R_TX_PACK0] != PACK0 ||
                    s->regs[R_TX_PACK1] != PACK1)) {
        return false;
    }
    if ((op & 2) && (s->regs[R_RX_PACK0] != PACK0 ||
                    s->regs[R_RX_PACK1] != PACK1)) {
        return false;
    }
    return true;
}

static void command(QcomGeniSPIState *s, uint32_t value)
{
    uint8_t op = value >> 27;
    uint32_t params = value & 0x07ffffff;
    uint32_t tx = (op & 1) ? s->regs[R_TX_LEN] : 0;
    uint32_t rx = (op & 2) ? s->regs[R_RX_LEN] : 0;

    if (s->active || s->rx_count != s->rx_position) {
        s->regs[R_M_STATUS] |= M_OVERRUN | M_FAILURE;
        update_irq(s);
        return;
    }
    s->regs[R_M_CMD] = value;
    s->commands++;
    if (s->regs[R_DMA_MODE] || s->regs[R_GSI_EN]) {
        s->regs[R_M_STATUS] |= M_ILLEGAL | M_FAILURE;
        s->dma_rejections++;
        qemu_log_mask(LOG_UNIMP, TYPE_QCOM_SM8250_GENI_SPI
                      ": DMA/GSI command is not implemented\n");
        update_irq(s);
        return;
    }
    if (params & ~FRAGMENTATION ||
        (s->cs_asserted && s->selected_cs != s->regs[R_CS_SEL])) {
        goto illegal;
    }
    if ((op == 8 || op == 9) && s->regs[R_CS_SEL] <= 3) {
        s->cs_asserted = op == 8;
        s->selected_cs = s->regs[R_CS_SEL];
        s->regs[R_M_STATUS] |= M_DONE;
        update_irq(s);
        return;
    }
    if (op < 1 || op > 3 || !format_supported(s, op) ||
        ((op & 1) && (!tx || tx > QCOM_GENI_SPI_FIFO_BYTES)) ||
        ((op & 2) && (!rx || rx > QCOM_GENI_SPI_FIFO_BYTES)) ||
        (op == 3 && tx != rx)) {
        goto illegal;
    }
    s->opcode = op;
    s->tx_remaining = tx;
    s->rx_expected = rx;
    s->rx_count = s->rx_position = 0;
    memset(s->rx_fifo, 0, sizeof(s->rx_fifo));
    memset(s->last_tx, 0, sizeof(s->last_tx));
    s->last_tx_size = 0;
    s->active = true;
    s->cs_asserted = true;
    s->selected_cs = s->regs[R_CS_SEL];
    if (!tx) {
        /* No slave drives MISO. The explicit reference has a pull-up. */
        memset(s->rx_fifo, 0xff, rx);
        s->rx_count = rx;
        s->rx_bytes += rx;
        complete_command(s);
    } else {
        update_irq(s);
    }
    return;

illegal:
    s->regs[R_M_STATUS] |= M_ILLEGAL | M_FAILURE;
    update_irq(s);
}

static void write_fifo(QcomGeniSPIState *s, uint32_t value)
{
    unsigned bytes;

    if (!s->active || !s->tx_remaining || !engine_available(s)) {
        s->regs[R_M_STATUS] |= M_TX_WRITE_ERROR | M_FAILURE;
        update_irq(s);
        return;
    }
    bytes = MIN(4, s->tx_remaining);
    for (unsigned i = 0; i < bytes; i++) {
        uint8_t byte = value >> (i * 8);

        s->last_tx[s->last_tx_size++] = byte;
        if (s->opcode == 3) {
            s->rx_fifo[s->rx_count++] = s->regs[R_LOOPBACK] ? byte : 0xff;
            s->rx_bytes++;
        }
    }
    s->tx_remaining -= bytes;
    s->tx_bytes += bytes;
    if (!s->tx_remaining) {
        complete_command(s);
    } else {
        update_irq(s);
    }
}

static uint32_t read_fifo(QcomGeniSPIState *s)
{
    uint32_t value = 0;
    unsigned bytes = MIN(4, s->rx_count - s->rx_position);

    if (!bytes) {
        s->regs[R_M_STATUS] |= M_RX_READ_ERROR;
    }
    for (unsigned i = 0; i < bytes; i++) {
        value |= (uint32_t)s->rx_fifo[s->rx_position] << (i * 8);
        s->rx_fifo[s->rx_position++] = 0;
    }
    update_irq(s);
    return value;
}

static int register_index(hwaddr offset)
{
    for (unsigned i = 0; i < R_COUNT; i++) {
        if (registers[i].offset == offset) {
            return i;
        }
    }
    return -1;
}

static MemTxResult reject(QcomGeniSPIState *s, hwaddr offset, bool write)
{
    s->rejected_accesses++;
    qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_SM8250_GENI_SPI
                  ": rejected %s at offset 0x%" HWADDR_PRIx
                  " (ready=%d loading=%d reset=%d m-ahb=%" PRIu64
                  " s-ahb=%" PRIu64 " se=%" PRIu64 ")\n",
                  write ? "write" : "read", offset,
                  s->ready, s->loading, s->reset_input || s->reset_held,
                  clock_get(s->m_ahb), clock_get(s->s_ahb), clock_get(s->se_clk));
    return MEMTX_ERROR;
}

static MemTxResult mmio_read(void *opaque, hwaddr offset, uint64_t *value,
                             unsigned size, MemTxAttrs attrs)
{
    QcomGeniSPIState *s = opaque;
    int reg = register_index(offset);

    *value = 0;
    if (size != 4 || (offset & 3) || !bus_available(s)) {
        return reject(s, offset, false);
    }
    if (reg >= 0) {
        *value = s->regs[reg];
        return MEMTX_OK;
    }
    switch (offset) {
    case 0x000: case 0x004: /* Synthetic configuration revision. */
    case 0x060: case 0x064: /* No opaque firmware; FIFO interface enabled. */
    case 0x604: case 0x634: /* Command controls self-clear. */
    case 0x800:             /* TX is shifted at each FIFO write. */
    case 0xc54: case 0xd54: /* No DMA bytes accepted. */
    case 0xc58: case 0xd58: case 0xd60:
    case 0xe40:             /* DMA engines idle. */
        break;
    case 0x040: *value = s->active ? 1 : 0; break;
    case 0x068: case 0x06c: *value = 0x100; break; /* SPI protocol, rev 0. */
    case 0x780: *value = read_fifo(s); break;
    case 0x804:
        *value = rx_words(s);
        if (*value && !s->active) {
            *value |= BIT32(31) | (uint32_t)(s->rx_count & 3) << 28;
        }
        break;
    case 0x908: *value = 1; break; /* Reference MISO/RX_DATA_IN high. */
    case 0xe24: case 0xe28:
        *value = (32U << 24) | (QCOM_GENI_SPI_FIFO_WORDS << 16);
        break;
    default: return reject(s, offset, false);
    }
    return MEMTX_OK;
}

static MemTxResult mmio_write(void *opaque, hwaddr offset, uint64_t value,
                              unsigned size, MemTxAttrs attrs)
{
    QcomGeniSPIState *s = opaque;
    uint32_t val = value;
    int reg = register_index(offset);

    if (size != 4 || (offset & 3) || !bus_available(s)) {
        return reject(s, offset, true);
    }
    switch (offset) {
    case 0x600:
        if (!engine_available(s)) {
            return reject(s, offset, true);
        }
        command(s, val);
        return MEMTX_OK;
    case 0x700:
        if (!engine_available(s)) {
            return reject(s, offset, true);
        }
        write_fifo(s, val);
        return MEMTX_OK;
    case 0x604:
        if (val & ~7U) {
            return reject(s, offset, true);
        }
        if (val & 7) {
            flush_transaction(s);
            if (val & 2) {
                s->regs[R_M_STATUS] |= M_ABORT;
            } else if (val & 4) {
                s->regs[R_M_STATUS] |= M_CANCEL;
            }
        }
        break;
    case 0x618: s->regs[R_M_STATUS] &= ~val; break;
    case 0x648: s->regs[R_S_STATUS] &= ~val; break;
    case 0xc44: s->regs[R_DMA_TX_STATUS] &= ~val; break;
    case 0xd44: s->regs[R_DMA_RX_STATUS] &= ~val; break;
    case 0xc4c: s->regs[R_DMA_TX_EN] |= val & DMA_TX_ENABLE_MASK; break;
    case 0xc50: s->regs[R_DMA_TX_EN] &= ~val; break;
    case 0xd4c: s->regs[R_DMA_RX_EN] |= val & DMA_RX_ENABLE_MASK; break;
    case 0xd50: s->regs[R_DMA_RX_EN] &= ~val; break;
    case 0xc58: case 0xd58:
        if (val & ~1U) {
            return reject(s, offset, true);
        }
        if (val) {
            s->regs[offset == 0xc58 ? R_DMA_TX_STATUS : R_DMA_RX_STATUS] |=
                DMA_RESET_DONE;
        }
        break;
    case 0xd60:
        if (val & ~1U) {
            return reject(s, offset, true);
        }
        if (val) {
            s->regs[R_DMA_RX_STATUS] |= DMA_FLUSH_DONE;
        }
        break;
    default:
        if (reg < 0 || reg == R_M_STATUS || reg == R_S_STATUS ||
            reg == R_DMA_TX_STATUS || reg == R_DMA_RX_STATUS) {
            return reject(s, offset, true);
        }
        /* A live command owns its format/length. IRQ/WM controls remain RW. */
        if (s->active && reg < R_M_CMD && reg != R_FORCE) {
            s->regs[R_M_STATUS] |= M_OVERRUN | M_FAILURE;
            break;
        }
        s->regs[reg] = val & registers[reg].mask;
        if (reg == R_FORCE && (val & 1) &&
            (s->active || s->cs_asserted)) {
            flush_transaction(s);
            s->regs[R_M_STATUS] |= M_ABORT;
        } else if (reg == R_S_CMD) {
            s->regs[R_S_STATUS] |= M_ILLEGAL | M_FAILURE;
        } else if ((reg == R_DMA_TX_LEN || reg == R_DMA_RX_LEN) && val) {
            s->regs[reg == R_DMA_TX_LEN ? R_DMA_TX_STATUS : R_DMA_RX_STATUS] |=
                DMA_SBE;
            s->regs[R_M_STATUS] |= M_FAILURE;
            s->dma_rejections++;
        }
        break;
    }
    update_irq(s);
    return MEMTX_OK;
}

static const MemoryRegionOps mmio_ops = {
    .read_with_attrs = mmio_read,
    .write_with_attrs = mmio_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 4, .max_access_size = 4, .unaligned = false },
    .impl = { .min_access_size = 4, .max_access_size = 4, .unaligned = false },
};

static int pre_save(void *opaque)
{
    QcomGeniSPIState *s = opaque;

    if (s->loading || s->reset_input != s->reset_held) {
        return -EINVAL;
    }
    if (s->active || s->cs_asserted || s->rx_position != s->rx_count) {
        error_report(TYPE_QCOM_SM8250_GENI_SPI
                     ": cannot migrate an unfinished SPI transaction");
        return -EBUSY;
    }
    s->reset_wire = s->reset_held;
    s->input_periods[0] = clock_get(s->se_clk);
    s->input_periods[1] = clock_get(s->m_ahb);
    s->input_periods[2] = clock_get(s->s_ahb);
    return 0;
}

static int pre_load(void *opaque)
{
    QcomGeniSPIState *s = opaque;

    s->loading = true;
    qemu_set_irq(s->irq, 0);
    return 0;
}

static int post_load(void *opaque, int version_id)
{
    QcomGeniSPIState *s = opaque;
    Clock *clocks[] = { s->se_clk, s->m_ahb, s->s_ahb };

    if (s->reset_wire > 1 || s->reset_wire != s->reset_input ||
        s->active || s->cs_asserted || s->tx_remaining ||
        s->rx_count > QCOM_GENI_SPI_FIFO_BYTES ||
        s->rx_position != s->rx_count ||
        s->rx_expected > QCOM_GENI_SPI_FIFO_BYTES ||
        s->last_tx_size > QCOM_GENI_SPI_FIFO_BYTES ||
        s->selected_cs > 3 || s->opcode > 3) {
        goto invalid;
    }
    if ((s->opcode < 2 && (s->rx_expected || s->rx_count)) ||
        (s->opcode >= 2 && (!s->rx_expected ||
                           s->rx_count != s->rx_expected)) ||
        (s->opcode == 2 && s->last_tx_size) ||
        (s->opcode == 3 && s->last_tx_size != s->rx_count)) {
        goto invalid;
    }
    for (unsigned i = 0; i < R_COUNT; i++) {
        if ((s->regs[i] & ~registers[i].mask) ||
            (s->reset_wire && s->regs[i])) {
            goto invalid;
        }
    }
    if (s->regs[R_M_STATUS] & (M_TX_WATERMARK | M_RX_WATERMARK)) {
        goto invalid;
    }
    for (unsigned i = 0; i < QCOM_GENI_SPI_FIFO_BYTES; i++) {
        if (s->rx_fifo[i] || (i >= s->last_tx_size && s->last_tx[i]) ||
            (s->reset_wire && s->last_tx[i])) {
            goto invalid;
        }
    }
    if (s->reset_wire && (s->opcode || s->selected_cs || s->rx_count ||
        s->rx_expected || s->last_tx_size || s->tx_bytes || s->rx_bytes ||
        s->commands || s->dma_rejections)) {
        goto invalid;
    }
    for (unsigned i = 0; i < ARRAY_SIZE(clocks); i++) {
        if (!clock_has_source(clocks[i]) ||
            s->input_periods[i] != clock_get(clocks[i])) {
            goto invalid;
        }
    }
    s->reset_held = s->reset_wire;
    s->loading = false;
    update_irq(s);
    return 0;
invalid:
    error_report(TYPE_QCOM_SM8250_GENI_SPI ": invalid migration state");
    return -EINVAL;
}

static const VMStateDescription vmstate = {
    .name = TYPE_QCOM_SM8250_GENI_SPI,
    .version_id = 1,
    .minimum_version_id = 1,
    .pre_save = pre_save,
    .pre_load = pre_load,
    .post_load = post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(profile, QcomGeniSPIState),
        VMSTATE_UINT32_ARRAY(regs, QcomGeniSPIState, R_COUNT),
        VMSTATE_BOOL(active, QcomGeniSPIState),
        VMSTATE_BOOL(cs_asserted, QcomGeniSPIState),
        VMSTATE_UINT8(selected_cs, QcomGeniSPIState),
        VMSTATE_UINT8(opcode, QcomGeniSPIState),
        VMSTATE_UINT32(tx_remaining, QcomGeniSPIState),
        VMSTATE_UINT32(rx_expected, QcomGeniSPIState),
        VMSTATE_UINT8_ARRAY(rx_fifo, QcomGeniSPIState, QCOM_GENI_SPI_FIFO_BYTES),
        VMSTATE_UINT32(rx_count, QcomGeniSPIState),
        VMSTATE_UINT32(rx_position, QcomGeniSPIState),
        VMSTATE_UINT8_ARRAY(last_tx, QcomGeniSPIState, QCOM_GENI_SPI_FIFO_BYTES),
        VMSTATE_UINT32(last_tx_size, QcomGeniSPIState),
        VMSTATE_UINT64(tx_bytes, QcomGeniSPIState),
        VMSTATE_UINT64(rx_bytes, QcomGeniSPIState),
        VMSTATE_UINT64(commands, QcomGeniSPIState),
        VMSTATE_UINT64(rejected_accesses, QcomGeniSPIState),
        VMSTATE_UINT64(dma_rejections, QcomGeniSPIState),
        VMSTATE_UINT8(reset_wire, QcomGeniSPIState),
        VMSTATE_UINT64_ARRAY(input_periods, QcomGeniSPIState, 3),
        VMSTATE_END_OF_LIST()
    },
};

enum {
    GET_BASE, GET_IRQ, GET_PROFILE, GET_FIFO_WORDS, GET_SE_PERIOD, GET_M_PERIOD,
    GET_S_PERIOD, GET_TX_BYTES, GET_RX_BYTES, GET_COMMANDS, GET_REJECTED,
    GET_DMA_REJECTED, GET_ZERO, GET_IRQ_LEVEL, GET_ACTIVE, GET_CS,
    GET_BUS, GET_ENGINE, GET_RESET, GET_FALSE,
};

static void get_uint(Object *obj, Visitor *v, const char *name,
                     void *opaque, Error **errp)
{
    QcomGeniSPIState *s = QCOM_SM8250_GENI_SPI(obj);
    uint64_t val;

    switch ((uintptr_t)opaque) {
    case GET_BASE: val = QCOM_GENI_SPI_BASE; break;
    case GET_IRQ: val = QCOM_GENI_SPI_IRQ; break;
    case GET_PROFILE: val = QCOM_GENI_SPI_PROFILE; break;
    case GET_FIFO_WORDS: val = QCOM_GENI_SPI_FIFO_WORDS; break;
    case GET_SE_PERIOD: val = clock_get(s->se_clk); break;
    case GET_M_PERIOD: val = clock_get(s->m_ahb); break;
    case GET_S_PERIOD: val = clock_get(s->s_ahb); break;
    case GET_TX_BYTES: val = s->tx_bytes; break;
    case GET_RX_BYTES: val = s->rx_bytes; break;
    case GET_COMMANDS: val = s->commands; break;
    case GET_REJECTED: val = s->rejected_accesses; break;
    case GET_DMA_REJECTED: val = s->dma_rejections; break;
    case GET_ZERO: val = 0; break;
    default: g_assert_not_reached();
    }
    visit_type_uint64(v, name, &val, errp);
}

static void get_bool(Object *obj, Visitor *v, const char *name,
                     void *opaque, Error **errp)
{
    QcomGeniSPIState *s = QCOM_SM8250_GENI_SPI(obj);
    bool val;

    switch ((uintptr_t)opaque) {
    case GET_IRQ_LEVEL: val = irq_level(s); break;
    case GET_ACTIVE: val = s->active; break;
    case GET_CS: val = s->cs_asserted; break;
    case GET_BUS: val = bus_available(s); break;
    case GET_ENGINE: val = engine_available(s); break;
    case GET_RESET: val = s->reset_held; break;
    case GET_FALSE: val = false; break;
    default: g_assert_not_reached();
    }
    visit_type_bool(v, name, &val, errp);
}

static char *profile_name(Object *obj, Error **errp)
{
    return g_strdup("empty-spi-pullup-v1");
}

static char *last_tx_hex(Object *obj, Error **errp)
{
    QcomGeniSPIState *s = QCOM_SM8250_GENI_SPI(obj);
    GString *str = g_string_sized_new(s->last_tx_size * 2);

    for (unsigned i = 0; i < s->last_tx_size; i++) {
        g_string_append_printf(str, "%02x", s->last_tx[i]);
    }
    return g_string_free(str, false);
}

static void realize(DeviceState *dev, Error **errp)
{
    QcomGeniSPIState *s = QCOM_SM8250_GENI_SPI(dev);

    if (!clock_has_source(s->se_clk) || !clock_has_source(s->m_ahb) ||
        !clock_has_source(s->s_ahb)) {
        error_setg(errp, TYPE_QCOM_SM8250_GENI_SPI
                   ": explicit SE, M-AHB and S-AHB clock sources required");
        return;
    }
    s->ready = true;
    reset_state(s);
}

static void reset(DeviceState *dev)
{
    reset_state(QCOM_SM8250_GENI_SPI(dev));
}

static void instance_init(Object *obj)
{
    QcomGeniSPIState *s = QCOM_SM8250_GENI_SPI(obj);
    static const struct { const char *name; unsigned id; } ints[] = {
        { "physical-base", GET_BASE }, { "interrupt-spi", GET_IRQ },
        { "reference-identity", GET_PROFILE }, { "fifo-words", GET_FIFO_WORDS },
        { "se-clock-period", GET_SE_PERIOD }, { "m-ahb-clock-period", GET_M_PERIOD },
        { "s-ahb-clock-period", GET_S_PERIOD }, { "tx-payload-bytes", GET_TX_BYTES },
        { "rx-payload-bytes", GET_RX_BYTES }, { "commands", GET_COMMANDS },
        { "rejected-accesses", GET_REJECTED }, { "dma-rejections", GET_DMA_REJECTED },
        { "dma-read-bytes", GET_ZERO }, { "dma-write-bytes", GET_ZERO },
        { "attached-peripherals", GET_ZERO },
    }, bools[] = {
        { "irq-level", GET_IRQ_LEVEL }, { "command-active", GET_ACTIVE },
        { "cs-asserted", GET_CS }, { "bus-available", GET_BUS },
        { "engine-available", GET_ENGINE }, { "reset-held", GET_RESET },
        { "physical-state-captured", GET_FALSE }, { "firmware-executed", GET_FALSE },
        { "dma-data-modeled", GET_FALSE },
    };

    s->profile = QCOM_GENI_SPI_PROFILE;
    memory_region_init_io(&s->mmio, obj, &mmio_ops, s,
                          TYPE_QCOM_SM8250_GENI_SPI, QCOM_GENI_SPI_SIZE);
    sysbus_init_mmio(SYS_BUS_DEVICE(obj), &s->mmio);
    sysbus_init_irq(SYS_BUS_DEVICE(obj), &s->irq);
    s->se_clk = qdev_init_clock_in(DEVICE(obj), "se-clk", clock_changed,
                                  s, ClockUpdate);
    s->m_ahb = qdev_init_clock_in(DEVICE(obj), "m-ahb", clock_changed,
                                 s, ClockUpdate);
    s->s_ahb = qdev_init_clock_in(DEVICE(obj), "s-ahb", clock_changed,
                                 s, ClockUpdate);
    qdev_init_gpio_in_named(DEVICE(obj), reset_input, "reset", 1);
    object_property_add_str(obj, "profile", profile_name, NULL);
    object_property_add_str(obj, "last-tx-hex", last_tx_hex, NULL);
    for (unsigned i = 0; i < ARRAY_SIZE(ints); i++) {
        object_property_add(obj, ints[i].name, "uint64", get_uint,
                            NULL, NULL, (void *)(uintptr_t)ints[i].id);
    }
    for (unsigned i = 0; i < ARRAY_SIZE(bools); i++) {
        object_property_add(obj, bools[i].name, "bool", get_bool,
                            NULL, NULL, (void *)(uintptr_t)bools[i].id);
    }
}

static void class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);

    dc->desc = "SM8250 GENI SPI empty-bus digital reference (FIFO, no DMA)";
    dc->realize = realize;
    dc->vmsd = &vmstate;
    dc->user_creatable = false;
    device_class_set_legacy_reset(dc, reset);
}

static const TypeInfo type_info = {
    .name = TYPE_QCOM_SM8250_GENI_SPI,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(QcomGeniSPIState),
    .instance_init = instance_init,
    .class_init = class_init,
};

static void register_types(void)
{
    type_register_static(&type_info);
}
type_init(register_types)
