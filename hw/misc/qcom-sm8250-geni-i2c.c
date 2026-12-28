/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * SM8250 GENI I2C empty-bus reference controller.
 *
 * Register sequencing and error handling are bound to the complete public
 * GENI I2C consumer/helper/header at revision 98719830 and the original
 * kernel's finite consumer functions. Instance placement comes from the
 * complete original DT. See tb371fc/docs/geni-i2c-reference-policy.json.
 *
 * This is an explicit virtual profile: protocol 3, version 0, sixteen
 * 32-bit FIFO words, idle pulled-up pins, and no attached peripheral.
 * Address commands fail synchronously with CMD_FAILURE | GP_IRQ_1 (NACK).
 * In the original GI21 profile there is no successful payload, electrical timing,
 * DMA guest-memory access, GSI engine, or emulated child response.
 *
 * The consumer submits M_CMD0 before DMA setup. Descriptor writes therefore
 * only retain metadata; they cannot initiate or finish a transfer. DMA FSM
 * reset reports RESET_DONE, never DMA_DONE. The reference consumer's ignored
 * reset wait may expire; no success bit is fabricated to avoid that wait.
 *
 * The explicit data profile adds real I2C FIFO/SE-DMA byte transport and finite
 * clock-derived timing. Its presence is bound by a checked subsection in
 * addition to the numeric profile. Empty-bus GI22 and disabled GI21 retain
 * their default topology contracts; no firmware is executed.
 * The existing UART/HS implementation and migration ABI are independent.
 */
#include "qemu/osdep.h"
#include "hw/i2c/i2c.h"
#include "system/dma.h"
#include "qemu/timer.h"
#include "hw/misc/qcom-sm8250-geni-i2c.h"
#include "hw/core/clock.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-clock.h"
#include "hw/core/qdev-properties.h"
#include "migration/vmstate.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "qemu/error-report.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "system/runstate.h"

#include "qcom-sm8250-geni-i2c-data.inc"

#define BIT32(n) (UINT32_C(1) << (n))
#define M_DONE BIT32(0)
#define M_OVERRUN BIT32(1)
#define M_GP0 BIT32(9)
#define M_RX_WM BIT32(26)
#define M_RX_LAST BIT32(27)
#define M_TX_WM BIT32(30)
#define DMA_DONE BIT32(0)
#define DMA_EOT BIT32(1)
#define DMA_SBE BIT32(2)
#define DATA_PROFILE_ID UINT32_C(0x47493232)
#define KTZ_PROFILE_ID UINT32_C(0x47493235)
#define DIO_PROFILE_ID UINT32_C(0x47493237)
#define PS_PROFILE_ID UINT32_C(0x47493236)
#define TFA_PROFILE_ID UINT32_C(0x47493238)
#define KBD_HID_PROFILE_ID UINT32_C(0x47493239)
#define NB7_PROFILE_ID UINT32_C(0x47493241)
#define SE15_COEXIST_PROFILE_ID UINT32_C(0x47493242)
#define CTN730_PROFILE_ID UINT32_C(0x47493243)
#define SMB1396_PROFILE_ID UINT32_C(0x47493244)
#define PS_STOCK_SEQ_PROFILE_ID UINT32_C(0x47493245)
#define RTC6226_PROFILE_ID UINT32_C(0x47493246)
#define SE15_TFA_RTC_PROFILE_ID UINT32_C(0x47493247)
#define SE15_NB7_RTC_PROFILE_ID UINT32_C(0x47493248)
#define SE15_ALL_PROFILE_ID UINT32_C(0x47493249)
#define M_ILLEGAL BIT32(2)
#define M_FAILURE BIT32(3)
#define M_CANCEL BIT32(4)
#define M_ABORT BIT32(5)
#define M_NACK BIT32(10)
#define DMA_RESET_DONE BIT32(3)
#define M_STATUS_MASK UINT32_C(0x0000043c)
#define M_ENABLE_MASK UINT32_C(0xffc07fff)
#define S_ENABLE_MASK UINT32_C(0x0fc07f3f)
#define DMA_TX_ENABLE_MASK UINT32_C(0x0000400f)
#define DMA_RX_ENABLE_MASK UINT32_C(0x000077ff)
#define PACK_CFG0 UINT32_C(0x0007f8fe)
#define PACK_CFG1 UINT32_C(0x000ffefe)

/*
 * Compact migration order. Unlisted offsets have no storage or readable
 * contents. Status registers occupy explicit slots but are never guest-RW.
 */
enum {
    I_FORCE_DEFAULT, I_OUTPUT_CTRL, I_CGC_CTRL, I_M_CLK_CFG, I_S_CLK_CFG,
    I_CLK_SEL, I_BYTE_GRAN, I_DMA_MODE, I_TX_PACK0, I_TX_PACK1,
    I_TX_LEN, I_RX_LEN, I_SCL_COUNTERS, I_RX_PACK0, I_RX_PACK1,
    I_M_CMD, I_M_STATUS, I_M_EN, I_S_EN, I_TX_WM, I_RX_WM, I_RX_RFR_WM,
    I_DMA_TX_PTR_L, I_DMA_TX_PTR_H, I_DMA_TX_ATTR, I_DMA_TX_LEN,
    I_DMA_TX_STATUS, I_DMA_TX_EN,
    I_DMA_RX_PTR_L, I_DMA_RX_PTR_H, I_DMA_RX_ATTR, I_DMA_RX_LEN,
    I_DMA_RX_STATUS, I_DMA_RX_EN, I_GSI_EVENT_EN, I_IRQ_EN, I_DMA_GENERAL_CFG,
    I_REGISTER_COUNT
};

typedef struct GeniI2CRegister {
    hwaddr offset;
    uint32_t mask;
} GeniI2CRegister;

static const GeniI2CRegister geni_i2c_registers[] = {
    [I_FORCE_DEFAULT] = { 0x020, 0x00000001 },
    [I_OUTPUT_CTRL] = { 0x024, 0x0000007f },
    [I_CGC_CTRL] = { 0x028, 0x0000037f },
    [I_M_CLK_CFG] = { 0x048, 0x0000fff1 },
    [I_S_CLK_CFG] = { 0x04c, 0x0000fff1 },
    [I_CLK_SEL] = { 0x07c, 0x00000007 },
    [I_BYTE_GRAN] = { 0x254, 0x00000000 },
    [I_DMA_MODE] = { 0x258, 0x00000001 },
    [I_TX_PACK0] = { 0x260, 0x000fffff },
    [I_TX_PACK1] = { 0x264, 0x000fffff },
    [I_TX_LEN] = { 0x26c, 0xffffffff },
    [I_RX_LEN] = { 0x270, 0xffffffff },
    [I_SCL_COUNTERS] = { 0x278, 0x3fffffff },
    [I_RX_PACK0] = { 0x284, 0x000fffff },
    [I_RX_PACK1] = { 0x288, 0x000fffff },
    [I_M_CMD] = { 0x600, 0xffffffff },
    [I_M_STATUS] = { 0x610, M_STATUS_MASK },
    [I_M_EN] = { 0x614, M_ENABLE_MASK },
    [I_S_EN] = { 0x644, S_ENABLE_MASK },
    [I_TX_WM] = { 0x80c, 0x0000003f },
    [I_RX_WM] = { 0x810, 0x0000003f },
    [I_RX_RFR_WM] = { 0x814, 0x0000003f },
    [I_DMA_TX_PTR_L] = { 0xc30, 0xffffffff },
    [I_DMA_TX_PTR_H] = { 0xc34, 0xffffffff },
    [I_DMA_TX_ATTR] = { 0xc38, 0x00000001 },
    [I_DMA_TX_LEN] = { 0xc3c, 0xffffffff },
    [I_DMA_TX_STATUS] = { 0xc40, DMA_RESET_DONE },
    [I_DMA_TX_EN] = { 0xc48, DMA_TX_ENABLE_MASK },
    [I_DMA_RX_PTR_L] = { 0xd30, 0xffffffff },
    [I_DMA_RX_PTR_H] = { 0xd34, 0xffffffff },
    [I_DMA_RX_ATTR] = { 0xd38, 0x00000000 },
    [I_DMA_RX_LEN] = { 0xd3c, 0xffffffff },
    [I_DMA_RX_STATUS] = { 0xd40, DMA_RESET_DONE },
    [I_DMA_RX_EN] = { 0xd48, DMA_RX_ENABLE_MASK },
    [I_GSI_EVENT_EN] = { 0xe18, 0x00000000 },
    [I_IRQ_EN] = { 0xe1c, 0x0000000f },
    [I_DMA_GENERAL_CFG] = { 0xe30, 0x000001ff },
};

typedef struct QcomGeniI2CProfile {
    uint32_t enabled;
    uint32_t identity;
    uint32_t instance;
    uint64_t base;
    uint32_t size;
    uint32_t spi;
    uint32_t wrapper;
    uint32_t main_revision;
    uint32_t secondary_revision;
    uint32_t main_config_revision;
    uint32_t secondary_config_revision;
    uint32_t fifo_words;
    uint32_t fifo_bits;
    uint32_t ios_idle;
    uint32_t slave_count;
    /* Local ownership is configuration, never serialized. */
    QcomGeniI2CState *owner;
} QcomGeniI2CProfile;

typedef struct GeniI2CData {
    bool active, held, reading, stretch, dma, tx_armed, rx_armed, rx_last;
    uint8_t address, opcode, tx_byte;
    uint32_t tx_goal, rx_goal, tx_done, rx_done, rx_count;
    uint8_t rx_fifo[64];
    uint64_t tx_address, rx_address;
    int64_t deadline;
    uint64_t byte_ns, tx_payload_bytes, rx_payload_bytes;
    uint64_t dma_read_bytes, dma_write_bytes;
} GeniI2CData;

#define GENI_I2C_MAX_REF_SLAVES 8

/* One optional reference endpoint on this bus, keyed by slave address. */
typedef struct QcomGeniI2CRefSlave {
    uint8_t address;
    QcomGeniI2CRxReady rx_ready;
    void *opaque;
} QcomGeniI2CRefSlave;

struct QcomGeniI2CState {
    SysBusDevice parent_obj;
    MemoryRegion mmio;
    qemu_irq irq;
    Clock *se_clk;
    Clock *m_ahb;
    Clock *s_ahb;
    bool data_reference, data_loaded;
    bool nack_length_reference;
    uint32_t nack_length;
    bool ktz8866_reference;
    bool dio4480_reference;
    bool ps5169_reference;
    bool ps5169_stock_seq;
    bool tfa9894_reference;
    bool kbd_hid_reference;
    bool nb7vpq904m_reference;
    bool ctn730_reference;
    bool smb1396_reference;
    bool rtc6226_reference;
    QcomGeniI2CRxReady rx_ready;
    void *rx_ready_opaque;
    QcomGeniI2CRefSlave ref_slaves[GENI_I2C_MAX_REF_SLAVES];
    unsigned ref_slave_count;
    bool native_se4_topology;
    I2CBus *bus;
    MemoryRegion *dma_mr;
    AddressSpace dma_as;
    QEMUTimer *timer;
    GeniI2CData data;
    bool enabled;
    uint32_t instance_id;
    const QcomGeniI2CInstance *instance;
    uint32_t regs[QCOM_GENI_I2C_REGISTER_COUNT];
    uint32_t tx_fifo[QCOM_GENI_I2C_FIFO_WORDS];
    uint32_t tx_count;
    bool reset_input;
    bool reset_held;
    bool ready;
    bool loading;
    bool profile_seen;
    QcomGeniI2CProfile wire;
    uint8_t reset_wire;
    uint64_t input_periods[3];
    VMChangeStateEntry *vmchange;
};

static void geni_i2c_data_status(QcomGeniI2CState *s);

static bool geni_i2c_bus_available(QcomGeniI2CState *s)
{
    return s->enabled && s->ready && !s->loading &&
           !s->reset_input && !s->reset_held &&
           clock_get(s->m_ahb) != 0 && clock_get(s->s_ahb) != 0;
}

static bool geni_i2c_engine_available(QcomGeniI2CState *s)
{
    return geni_i2c_bus_available(s) && clock_get(s->se_clk) != 0;
}

static bool geni_i2c_irq_level(QcomGeniI2CState *s)
{
    uint32_t gate = s->regs[I_IRQ_EN];

    return geni_i2c_engine_available(s) &&
           (((gate & BIT32(2)) &&
             (s->regs[I_M_STATUS] & s->regs[I_M_EN])) ||
            ((gate & BIT32(1)) &&
             (s->regs[I_DMA_TX_STATUS] & s->regs[I_DMA_TX_EN])) ||
            ((gate & BIT32(0)) &&
             (s->regs[I_DMA_RX_STATUS] & s->regs[I_DMA_RX_EN])));
}

static void geni_i2c_update_irq(QcomGeniI2CState *s)
{
    geni_i2c_data_status(s);
    qemu_set_irq(s->irq, geni_i2c_irq_level(s));
}

static int geni_i2c_register_index(hwaddr offset)
{
    unsigned i;

    for (i = 0; i < ARRAY_SIZE(geni_i2c_registers); i++) {
        if (geni_i2c_registers[i].offset == offset) {
            return i;
        }
    }
    return -1;
}

static bool geni_i2c_format_supported(int index, uint32_t value)
{
    switch (index) {
    case I_BYTE_GRAN:
    case I_DMA_RX_ATTR:
    case I_GSI_EVENT_EN:
        return value == 0;
    case I_TX_PACK0:
    case I_RX_PACK0:
        return value == 0 || value == PACK_CFG0;
    case I_TX_PACK1:
    case I_RX_PACK1:
        return value == 0 || value == PACK_CFG1;
    case I_DMA_TX_ATTR:
        return value <= 1;
    default:
        return true;
    }
}

static MemTxResult geni_i2c_reject(QcomGeniI2CState *s, hwaddr offset,
                                  unsigned size, bool write,
                                  const char *reason)
{
    qemu_log_mask(LOG_UNIMP | LOG_GUEST_ERROR,
                  TYPE_QCOM_SM8250_GENI_I2C
                  ": rejected %s instance=%u offset=0x%" HWADDR_PRIx
                  " size=%u reason=%s\n",
                  write ? "write" : "read", s->instance_id, offset,
                  size, reason);
    return MEMTX_ERROR;
}

static void geni_i2c_clear_fifo(QcomGeniI2CState *s)
{
    memset(s->tx_fifo, 0, sizeof(s->tx_fifo));
    s->tx_count = 0;
}

/* Optional GI22 byte transport. GI21 takes none of these data paths. */
static uint32_t geni_i2c_mask(QcomGeniI2CState *s, unsigned index)
{
    if (s->data_reference) {
        if (index == I_M_STATUS) {
            return M_STATUS_MASK | M_DONE | M_OVERRUN | M_GP0 |
                   M_RX_WM | M_RX_LAST | M_TX_WM;
        }
        if (index == I_DMA_TX_STATUS || index == I_DMA_RX_STATUS) {
            return DMA_RESET_DONE | DMA_DONE | DMA_EOT | DMA_SBE;
        }
    }
    return geni_i2c_registers[index].mask;
}
static void geni_i2c_data_release(QcomGeniI2CState *s)
{
    if (s->bus && i2c_bus_busy(s->bus)) {
        i2c_end_transfer(s->bus);
    }
    s->data.held = false;
    s->data.address = 0;
}
static void geni_i2c_data_status(QcomGeniI2CState *s)
{
    GeniI2CData *d = &s->data;
    if (!s->data_reference) {
        return;
    }
    s->regs[I_M_STATUS] &= ~(M_TX_WM | M_RX_WM | M_RX_LAST);
    if (!d->dma) {
        if (d->active && !d->reading && s->regs[I_TX_WM] &&
            d->tx_done < d->tx_goal && s->tx_count <= s->regs[I_TX_WM]) {
            s->regs[I_M_STATUS] |= M_TX_WM;
        }
        if (d->rx_count && d->rx_count / 4 > s->regs[I_RX_WM]) {
            s->regs[I_M_STATUS] |= M_RX_WM;
        }
        if (d->rx_count && d->rx_last) {
            s->regs[I_M_STATUS] |= M_RX_LAST;
        }
    }
}
static void geni_i2c_data_stop(QcomGeniI2CState *s, uint32_t status)
{
    GeniI2CData *d = &s->data;
    timer_del(s->timer);
    d->deadline = -1;
    d->active = false;
    d->tx_armed = d->rx_armed = false;
    d->tx_byte = 0;
    geni_i2c_clear_fifo(s);
    /* Publish only bytes already received before a terminal FIFO error.
     * Without LAST, a short partial word is invisible yet blocks M_CMD. */
    if (!d->dma) {
        d->rx_last = d->rx_count != 0;
    }
    if (s->data.held) {
        i2c_nack(s->bus);
    }
    geni_i2c_data_release(s);
    s->regs[I_M_STATUS] |= status;
    geni_i2c_update_irq(s);
}
static void geni_i2c_data_clear(QcomGeniI2CState *s)
{
    if (!s->data_reference) {
        return;
    }
    timer_del(s->timer);
    if (s->data.held) {
        i2c_nack(s->bus);
    }
    geni_i2c_data_release(s);
    memset(&s->data, 0, sizeof(s->data));
    s->data.deadline = -1;
}
static bool geni_i2c_data_work(QcomGeniI2CState *s)
{
    GeniI2CData *d = &s->data;
    if (!d->active || !geni_i2c_engine_available(s)) {
        return false;
    }
    if (d->opcode == 4) {
        return true;
    }
    if (d->reading) {
        return d->rx_done == d->rx_goal ||
               (d->dma ? d->rx_armed : d->rx_count < sizeof(d->rx_fifo));
    }
    return d->tx_done == d->tx_goal ||
           (d->dma ? d->tx_armed : s->tx_count != 0);
}
static void geni_i2c_data_schedule(QcomGeniI2CState *s, int64_t base)
{
    GeniI2CData *d = &s->data;
    if (!s->data_reference || s->loading) {
        return;
    }
    if (!geni_i2c_data_work(s)) {
        timer_del(s->timer);
        d->deadline = -1;
    } else if (d->deadline < 0) {
        if (!d->byte_ns || d->byte_ns > INT64_MAX ||
            base > INT64_MAX - (int64_t)d->byte_ns) {
            geni_i2c_data_stop(s, M_FAILURE | M_ILLEGAL);
            return;
        }
        d->deadline = base + d->byte_ns;
        timer_mod(s->timer, d->deadline);
    }
    geni_i2c_update_irq(s);
}
static bool geni_i2c_data_dma(QcomGeniI2CState *s, bool tx, uint8_t *byte)
{
    GeniI2CData *d = &s->data;
    uint64_t base = tx ? d->tx_address : d->rx_address;
    uint32_t done = tx ? d->tx_done : d->rx_done;
    MemTxAttrs attrs = { .memory = true };
    MemTxResult result;
    if (base > UINT64_MAX - done) {
        result = MEMTX_ERROR;
    } else if (tx) {
        result = dma_memory_read(&s->dma_as, base + done, byte, 1, attrs);
    } else {
        result = dma_memory_write(&s->dma_as, base + done, byte, 1, attrs);
    }
    if (result != MEMTX_OK) {
        s->regs[tx ? I_DMA_TX_STATUS : I_DMA_RX_STATUS] |= DMA_SBE;
        geni_i2c_data_stop(s, M_FAILURE | M_GP0);
        return false;
    }
    if (tx) {
        d->dma_read_bytes++;
    } else {
        d->dma_write_bytes++;
    }
    return true;
}

static const QcomGeniI2CRefSlave *geni_i2c_ref_slave(const QcomGeniI2CState *s,
                                                     uint8_t address)
{
    for (unsigned i = 0; i < s->ref_slave_count; i++) {
        if (s->ref_slaves[i].address == address) {
            return &s->ref_slaves[i];
        }
    }
    return NULL;
}

/*
 * Qualify one receive byte. With reference endpoints registered, the byte is
 * only readable from an endpoint that answers for this address; otherwise the
 * single legacy callback applies. No callback at all leaves the bus to the
 * ordinary I2C slave model.
 */
static bool geni_i2c_rx_qualified(const QcomGeniI2CState *s, uint8_t address)
{
    const QcomGeniI2CRefSlave *slave;

    if (!s->ref_slave_count) {
        return !s->rx_ready || s->rx_ready(s->rx_ready_opaque);
    }
    slave = geni_i2c_ref_slave(s, address);
    return slave && slave->rx_ready && slave->rx_ready(slave->opaque);
}

static bool geni_i2c_ref_slaves_bound(const QcomGeniI2CState *s)
{
    for (unsigned i = 0; i < s->ref_slave_count; i++) {
        if (!s->ref_slaves[i].rx_ready) {
            return false;
        }
    }
    return true;
}

static void geni_i2c_data_tick(void *opaque)
{
    QcomGeniI2CState *s = opaque;
    GeniI2CData *d = &s->data;
    int64_t previous = d->deadline;
    uint8_t byte;
    d->deadline = -1;
    if (!geni_i2c_data_work(s)) {
        geni_i2c_update_irq(s);
        return;
    }
    if (d->opcode != 4 && !d->reading && d->tx_done < d->tx_goal) {
        if (d->dma) {
            if (!geni_i2c_data_dma(s, true, &byte)) {
                return;
            }
        } else {
            byte = s->tx_fifo[0] >> (d->tx_byte * 8);
        }
        if (i2c_send(s->bus, byte)) {
            s->nack_length = d->tx_done + 1;
            geni_i2c_data_stop(s, M_FAILURE | M_NACK);
            return;
        }
        d->tx_done++;
        d->tx_payload_bytes++;
        if (!d->dma && (++d->tx_byte == 4 || d->tx_done == d->tx_goal)) {
            s->tx_count--;
            memmove(s->tx_fifo, s->tx_fifo + 1,
                    s->tx_count * sizeof(*s->tx_fifo));
            s->tx_fifo[s->tx_count] = 0;
            d->tx_byte = 0;
        }
    } else if (d->opcode != 4 && d->reading && d->rx_done < d->rx_goal) {
        if (!geni_i2c_rx_qualified(s, d->address)) {
            qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_SM8250_GENI_I2C
                          ": reference RX abort: endpoint unavailable\n");
            geni_i2c_data_stop(s, M_FAILURE | M_GP0);
            return;
        }
        byte = i2c_recv(s->bus);
        if (d->dma) {
            if (!geni_i2c_data_dma(s, false, &byte)) {
                return;
            }
        } else {
            d->rx_fifo[d->rx_count++] = byte;
        }
        d->rx_done++;
        d->rx_payload_bytes++;
    }
    if (d->opcode == 3 && !d->reading && d->tx_done == d->tx_goal) {
        if (i2c_start_recv(s->bus, d->address)) {
            geni_i2c_data_stop(s, M_FAILURE | M_NACK);
            return;
        }
        d->reading = true;
    }
    if (d->opcode == 4 || (d->tx_done == d->tx_goal &&
                           d->rx_done == d->rx_goal)) {
        d->active = false;
        if (d->reading) {
            i2c_nack(s->bus);
        }
        if (!d->stretch) {
            geni_i2c_data_release(s);
        }
        if (d->dma) {
            if (d->tx_goal) {
                s->regs[I_DMA_TX_STATUS] |= DMA_DONE |
                    (s->regs[I_DMA_TX_ATTR] ? DMA_EOT : 0);
            }
            if (d->rx_goal) {
                s->regs[I_DMA_RX_STATUS] |= DMA_DONE | DMA_EOT;
            }
        } else {
            s->regs[I_M_STATUS] |= M_DONE;
            d->rx_last = d->rx_count != 0;
        }
        d->tx_armed = d->rx_armed = false;
        geni_i2c_clear_fifo(s);
        d->tx_byte = 0;
    }
    geni_i2c_data_schedule(s, previous);
}

static void geni_i2c_data_observe(QcomGeniI2CState *s)
{
    int64_t now;
    unsigned limit = 65536;
    if (!s->data_reference || s->loading) {
        return;
    }
    now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    while (limit-- && s->data.deadline >= 0 && s->data.deadline <= now) {
        timer_del(s->timer);
        geni_i2c_data_tick(s);
    }
}

static inline uint32_t geni_i2c_max_rx_goal(const QcomGeniI2CState *s)
{
    if (s->kbd_hid_reference || s->ctn730_reference) {
        return 256;
    }
    if (s->rtc6226_reference) {
        return 32;
    }
    if (s->smb1396_reference) {
        return 16;
    }
    return s->ktz8866_reference ? 1 : 2;
}

static void geni_i2c_data_command(QcomGeniI2CState *s, uint32_t value)
{
    GeniI2CData *d = &s->data;
    unsigned opcode = value >> 27, address = (value >> 9) & 0x7f;
    unsigned divider = (s->regs[I_M_CLK_CFG] >> 4) & 0xfff;
    unsigned cycle = s->regs[I_SCL_COUNTERS] & 0x3ff;
    uint64_t hz = clock_get_hz(s->se_clk), clocks;
    uint32_t tx = (opcode == 1 || opcode == 3) ? s->regs[I_TX_LEN] : 0;
    uint32_t rx = (opcode == 2 || opcode == 3) ? s->regs[I_RX_LEN] : 0;
    if (d->active) {
        s->regs[I_M_STATUS] |= M_OVERRUN;
        geni_i2c_update_irq(s);
        return;
    }
    s->nack_length = 0;
    s->regs[I_M_CMD] = value;
    if (opcode < 1 || opcode > 4 ||
        (value & UINT32_C(0x07ff01fb)) || !address ||
        !(s->regs[I_M_CLK_CFG] & 1) || !divider || !cycle || !hz ||
        tx > UINT16_MAX ||
        ((s->ktz8866_reference || s->dio4480_reference ||
          s->ps5169_reference || s->kbd_hid_reference ||
          s->ctn730_reference || s->smb1396_reference) && !s->rx_ready) ||
        !geni_i2c_ref_slaves_bound(s) ||
        ((opcode == 2 || opcode == 3) &&
         (!rx || rx > geni_i2c_max_rx_goal(s))) || d->rx_count ||
        ((tx || rx) && (s->regs[I_TX_PACK0] != PACK_CFG0 ||
         s->regs[I_TX_PACK1] != PACK_CFG1 ||
         s->regs[I_RX_PACK0] != PACK_CFG0 ||
         s->regs[I_RX_PACK1] != PACK_CFG1))) {
        geni_i2c_data_stop(s, M_FAILURE | M_ILLEGAL);
        return;
    }
    if (d->held && d->address != address) {
        /* QEMU core retains current_devs across repeated START: rescan. */
        geni_i2c_data_release(s);
    }
    if (i2c_start_transfer(s->bus, address, opcode == 2)) {
        geni_i2c_data_stop(s, M_FAILURE | M_NACK);
        return;
    }
    d->active = d->held = true;
    d->reading = opcode == 2;
    d->stretch = (value & 4) != 0;
    d->dma = s->regs[I_DMA_MODE] != 0;
    d->address = address;
    d->opcode = opcode;
    d->tx_goal = tx;
    d->rx_goal = rx;
    d->tx_done = d->rx_done = d->tx_byte = 0;
    d->tx_armed = d->rx_armed = d->rx_last = false;
    d->tx_address = d->rx_address = 0;
    clocks = UINT64_C(9000000000) * divider * cycle;
    d->byte_ns = clocks / hz + (clocks % hz != 0);
    d->byte_ns = MAX(d->byte_ns, UINT64_C(1));
    d->deadline = -1;
    geni_i2c_data_schedule(s, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL));
}

static void geni_i2c_data_arm(QcomGeniI2CState *s, bool tx)
{
    GeniI2CData *d = &s->data;
    unsigned low = tx ? I_DMA_TX_PTR_L : I_DMA_RX_PTR_L;
    uint32_t len = s->regs[tx ? I_DMA_TX_LEN : I_DMA_RX_LEN];
    if (!d->active || !d->dma) {
        return;
    }
    if (len != (tx ? d->tx_goal : d->rx_goal) || !len ||
        (tx ? d->tx_armed : d->rx_armed)) {
        geni_i2c_data_stop(s, M_FAILURE | M_ILLEGAL);
        return;
    }
    if (tx) {
        d->tx_address = s->regs[low] | ((uint64_t)s->regs[low + 1] << 32);
        d->tx_armed = true;
    } else {
        d->rx_address = s->regs[low] | ((uint64_t)s->regs[low + 1] << 32);
        d->rx_armed = true;
    }
}

/*
 * A zero-time address phase is the declared reference policy. The bus has
 * no attached slave, so every supported address command gets NACK. Neither
 * prefilled FIFO data nor a late DMA descriptor can turn it into success.
 */
static void geni_i2c_address_command(QcomGeniI2CState *s, uint32_t value)
{
    uint32_t opcode = value >> 27;
    uint32_t params = value & UINT32_C(0x07ffffff);
    bool supported = opcode >= 1 && opcode <= 4 &&
                     !(params & ~UINT32_C(0x0000fe04));
    bool configured = (s->regs[I_M_CLK_CFG] & 1) &&
                      (s->regs[I_M_CLK_CFG] & UINT32_C(0x0000fff0));

    if (s->data_reference) {
        geni_i2c_data_command(s, value);
        return;
    }
    s->regs[I_M_CMD] = value;
    if (!supported || !configured) {
        s->regs[I_M_STATUS] |= M_FAILURE | M_ILLEGAL;
    } else {
        s->regs[I_M_STATUS] |= M_FAILURE | M_NACK;
    }
    geni_i2c_update_irq(s);
}

static MemTxResult geni_i2c_read(void *opaque, hwaddr offset,
                                uint64_t *value, unsigned size,
                                MemTxAttrs attrs)
{
    QcomGeniI2CState *s = opaque;
    bool se3_write_port = s->instance_id == 3 &&
                          (offset == 0x618 || offset == 0x700);
    int index;

    *value = 0;
    /* SE3 M_IRQ_CLEAR and TX_FIFO pre-reads must not advance a transfer. */
    if (!se3_write_port) {
        geni_i2c_data_observe(s);
    }
    if (size != 4 || (offset & 3)) {
        return geni_i2c_reject(s, offset, size, false, "access-shape");
    }
    if (!geni_i2c_bus_available(s)) {
        return geni_i2c_reject(s, offset, size, false, "bus-unavailable");
    }
    if (se3_write_port) {
        return MEMTX_OK;
    }
    index = geni_i2c_register_index(offset);
    if (index >= 0) {
        *value = s->regs[index];
        return MEMTX_OK;
    }
    if (s->data_reference) {
        GeniI2CData *d = &s->data;
        switch (offset) {
        case 0x040: *value = d->active; return MEMTX_OK;
        case 0x804:
            *value = d->rx_last ? (d->rx_count + 3) / 4 : d->rx_count / 4;
            if (d->rx_last && d->rx_count) {
                *value |= BIT32(31) | ((d->rx_count % 4) << 28);
            }
            return MEMTX_OK;
        case 0xc54: *value = d->tx_done; return MEMTX_OK;
        case 0xd54: *value = d->rx_done; return MEMTX_OK;
        case 0xe40:
            *value = d->active && d->dma ? (d->reading ? 2 : 1) : 0;
            return MEMTX_OK;
        case 0x780:
            if (d->rx_count >= 4 || (d->rx_last && d->rx_count)) {
                unsigned n = MIN(d->rx_count, 4);
                for (unsigned i = 0; i < n; i++) {
                    *value |= (uint32_t)d->rx_fifo[i] << (8 * i);
                }
                d->rx_count -= n;
                memmove(d->rx_fifo, d->rx_fifo + n, d->rx_count);
                memset(d->rx_fifo + d->rx_count, 0, sizeof(d->rx_fifo) - d->rx_count);
                if (!d->rx_count) {
                    d->rx_last = false;
                }
                geni_i2c_data_schedule(s, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL));
                return MEMTX_OK;
            }
            break;
        }
    }
    switch (offset) {
    case 0x000: /* virtual main configuration revision */
    case 0x004: /* virtual secondary configuration revision */
    case 0x040: /* no outstanding sequencer command */
    case 0x064: /* FIFO interface available; no GSI-only advertisement */
    case 0x604: /* command-control requests are self-clearing */
    case 0x630: /* unused secondary sequencer */
    case 0x640: /* no secondary status generated */
    case 0x804: /* RX FIFO empty; no RX_LAST or valid-byte flags */
    case 0xc54: /* no DMA TX payload was transferred */
    case 0xd54: /* no DMA RX payload was transferred */
    case 0xe40: /* no DMA engine active */
        return MEMTX_OK;
    case 0x068:
    case 0x06c:
        *value = QCOM_GENI_I2C_FW_REVISION;
        return MEMTX_OK;
    case 0x800:
        *value = s->tx_count;
        return MEMTX_OK;
    case 0x910:
        /*
         * M_GP_LENGTH. Linux 7.3 reads it after a NACK: 0 means the address
         * was refused, anything else a data byte. Counting the refused byte
         * is inferred from that driver, not measured.
         */
        if (!s->nack_length_reference) {
            return geni_i2c_reject(s, offset, size, false,
                                   "unknown-register");
        }
        *value = s->nack_length;
        return MEMTX_OK;
    case 0x908:
        *value = QCOM_GENI_I2C_IOS_IDLE;
        return MEMTX_OK;
    case 0xe24:
    case 0xe28:
        *value = QCOM_GENI_I2C_HW_PARAM;
        return MEMTX_OK;
    case 0x780:
        return geni_i2c_reject(s, offset, size, false, "rx-fifo-empty");
    default:
        return geni_i2c_reject(s, offset, size, false, "unknown-register");
    }
}

static MemTxResult geni_i2c_write(void *opaque, hwaddr offset,
                                 uint64_t value, unsigned size,
                                 MemTxAttrs attrs)
{
    QcomGeniI2CState *s = opaque;
    uint32_t word = value;
    int index;

    geni_i2c_data_observe(s);

    if (size != 4 || (offset & 3)) {
        return geni_i2c_reject(s, offset, size, true, "access-shape");
    }
    if (!geni_i2c_bus_available(s)) {
        return geni_i2c_reject(s, offset, size, true, "bus-unavailable");
    }
    if ((offset == 0x600 || offset == 0x604 ||
         offset == 0xc58 || offset == 0xd58) &&
        !geni_i2c_engine_available(s)) {
        return geni_i2c_reject(s, offset, size, true, "engine-unavailable");
    }
    index = geni_i2c_register_index(offset);
    if (index >= 0) {
        switch (index) {
        case I_M_STATUS:
        case I_DMA_TX_STATUS:
        case I_DMA_RX_STATUS:
            return geni_i2c_reject(s, offset, size, true, "read-only-status");
        case I_M_CMD:
            geni_i2c_address_command(s, word);
            return MEMTX_OK;
        default:
            if (s->data_reference && s->data.active &&
                index != I_M_EN && index != I_S_EN && index != I_TX_WM &&
                index != I_RX_WM && index != I_RX_RFR_WM && index != I_IRQ_EN &&
                !(index >= I_DMA_TX_PTR_L && index <= I_DMA_RX_EN)) {
                return geni_i2c_reject(s, offset, size, true, "command-active");
            }
            if (s->data_reference && s->data.active &&
                ((s->data.tx_armed && index >= I_DMA_TX_PTR_L && index <= I_DMA_TX_LEN) ||
                 (s->data.rx_armed && index >= I_DMA_RX_PTR_L && index <= I_DMA_RX_LEN))) {
                return geni_i2c_reject(s, offset, size, true, "dma-armed");
            }
            if (!geni_i2c_format_supported(index, word)) {
                return geni_i2c_reject(s, offset, size, true,
                                       "unsupported-format");
            }
            /*
             * In particular SE_IRQ_EN=UINT32_MAX is a source-supported
             * enable-all request; reserved bits do not become state.
             */
            s->regs[index] = word & geni_i2c_mask(s, index);
            if (s->data_reference) {
                if (index == I_DMA_TX_LEN || index == I_DMA_RX_LEN) {
                    geni_i2c_data_arm(s, index == I_DMA_TX_LEN);
                }
                geni_i2c_data_schedule(s, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL));
            }
            geni_i2c_update_irq(s);
            return MEMTX_OK;
        }
    }
    switch (offset) {
    case 0x604:
        if (word != 0 && word != 1 && word != 2 && word != 4) {
            return geni_i2c_reject(s, offset, size, true,
                                   "unsupported-control");
        }
        if (word) {
            if (s->data_reference) {
                geni_i2c_data_stop(s, 0);
                memset(s->data.rx_fifo, 0, sizeof(s->data.rx_fifo));
                s->data.rx_count = 0;
                s->data.rx_last = false;
            }
            geni_i2c_clear_fifo(s);
        }
        if (word == 1) {
            /* Local sequencer disable, without a successful data event. */
            s->regs[I_M_STATUS] = 0;
        } else if (word == 2) {
            s->regs[I_M_STATUS] |= M_ABORT;
        } else if (word == 4) {
            s->regs[I_M_STATUS] |= M_CANCEL;
        }
        break;
    case 0x618:
        s->regs[I_M_STATUS] &= ~(word & geni_i2c_mask(s, I_M_STATUS));
        break;
    case 0x648:
        /* The initialization sequence clears this unused secondary view. */
        break;
    case 0x700:
        if (s->tx_count == QCOM_GENI_I2C_FIFO_WORDS) {
            return geni_i2c_reject(s, offset, size, true, "tx-fifo-full");
        }
        s->tx_fifo[s->tx_count++] = word;
        break;
    case 0xc44:
        s->regs[I_DMA_TX_STATUS] &= ~(word & geni_i2c_mask(s, I_DMA_TX_STATUS));
        break;
    case 0xc4c:
        s->regs[I_DMA_TX_EN] |= word & DMA_TX_ENABLE_MASK;
        break;
    case 0xc50:
        s->regs[I_DMA_TX_EN] &= ~(word & DMA_TX_ENABLE_MASK);
        break;
    case 0xc58:
        if (word != 1) {
            return geni_i2c_reject(s, offset, size, true,
                                   "unsupported-dma-reset");
        }
        if (s->data_reference) {
            geni_i2c_data_stop(s, M_ABORT);
        }
        s->regs[I_DMA_TX_PTR_L] = 0;
        s->regs[I_DMA_TX_PTR_H] = 0;
        s->regs[I_DMA_TX_ATTR] = 0;
        s->regs[I_DMA_TX_LEN] = 0;
        s->regs[I_DMA_TX_STATUS] |= DMA_RESET_DONE;
        break;
    case 0xd44:
        s->regs[I_DMA_RX_STATUS] &= ~(word & geni_i2c_mask(s, I_DMA_RX_STATUS));
        break;
    case 0xd4c:
        s->regs[I_DMA_RX_EN] |= word & DMA_RX_ENABLE_MASK;
        break;
    case 0xd50:
        s->regs[I_DMA_RX_EN] &= ~(word & DMA_RX_ENABLE_MASK);
        break;
    case 0xd58:
        if (word != 1) {
            return geni_i2c_reject(s, offset, size, true,
                                   "unsupported-dma-reset");
        }
        if (s->data_reference) {
            geni_i2c_data_stop(s, M_ABORT);
        }
        s->regs[I_DMA_RX_PTR_L] = 0;
        s->regs[I_DMA_RX_PTR_H] = 0;
        s->regs[I_DMA_RX_ATTR] = 0;
        s->regs[I_DMA_RX_LEN] = 0;
        s->regs[I_DMA_RX_STATUS] |= DMA_RESET_DONE;
        break;
    default:
        return geni_i2c_reject(s, offset, size, true,
                               "read-only-or-unknown-register");
    }
    geni_i2c_data_schedule(s, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL));
    geni_i2c_update_irq(s);
    return MEMTX_OK;
}

/*
 * Preserve a single delivered 1..8-byte MMIO transaction for rejection.
 * Restricting impl to four bytes here would split an eight-byte write.
 * An arbitrary bulk buffer may already be split by the address-space caller;
 * this does not promise atomic rejection of that larger caller operation.
 */
static const MemoryRegionOps geni_i2c_ops = {
    .read_with_attrs = geni_i2c_read,
    .write_with_attrs = geni_i2c_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
    .impl = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
};

static void geni_i2c_clear_functional_state(QcomGeniI2CState *s)
{
    geni_i2c_data_clear(s);
    memset(s->regs, 0, sizeof(s->regs));
    s->nack_length = 0;
    geni_i2c_clear_fifo(s);
}

static void geni_i2c_reset(DeviceState *dev)
{
    QcomGeniI2CState *s = QCOM_SM8250_GENI_I2C(dev);

    geni_i2c_clear_functional_state(s);
    s->reset_held = s->reset_input;
    memory_region_set_enabled(&s->mmio, s->enabled);
    geni_i2c_update_irq(s);
}

static void geni_i2c_clock_changed(void *opaque, ClockEvent event)
{
    QcomGeniI2CState *s = opaque;

    if (s->ready && !s->loading && runstate_is_running()) {
        if (s->data_reference && (s->data.active || s->data.held)) {
            /* No success on lost or changed transport timing. */
            geni_i2c_data_stop(s, M_FAILURE | M_GP0);
        }
        /* Restoring clocks never submits, retries, or finishes a command. */
        geni_i2c_update_irq(s);
    }
}

static void geni_i2c_reset_input(void *opaque, int n, int level)
{
    QcomGeniI2CState *s = opaque;
    bool asserted = !!level;

    s->reset_input = asserted;
    if (s->ready && (s->loading || !runstate_is_running())) {
        /* The provider restores before the consumer validates its wire. */
        return;
    }
    if (asserted && !s->reset_held) {
        geni_i2c_clear_functional_state(s);
    }
    s->reset_held = asserted;
    geni_i2c_update_irq(s);
}

static void geni_i2c_vm_change(void *opaque, bool running, RunState state)
{
    QcomGeniI2CState *s = opaque;

    if (!running || s->loading) {
        return;
    }
    if (s->reset_held != s->reset_input) {
        if (s->reset_input) {
            geni_i2c_clear_functional_state(s);
        }
        s->reset_held = s->reset_input;
    }
    geni_i2c_update_irq(s);
}

static uint32_t geni_i2c_profile_identity(const QcomGeniI2CState *s)
{
    /* Preserve the existing MM8013 GI22 data ABI, independent of topology. */
    if (s->smb1396_reference) {
        return SMB1396_PROFILE_ID;
    }
    if (s->ctn730_reference) {
        return CTN730_PROFILE_ID;
    }
    if (s->kbd_hid_reference) {
        return KBD_HID_PROFILE_ID;
    }
    if (s->tfa9894_reference && s->nb7vpq904m_reference &&
        s->rtc6226_reference) {
        return SE15_ALL_PROFILE_ID;
    }
    if (s->tfa9894_reference && s->rtc6226_reference) {
        return SE15_TFA_RTC_PROFILE_ID;
    }
    if (s->nb7vpq904m_reference && s->rtc6226_reference) {
        return SE15_NB7_RTC_PROFILE_ID;
    }
    if (s->rtc6226_reference) {
        return RTC6226_PROFILE_ID;
    }
    if (s->tfa9894_reference && s->nb7vpq904m_reference) {
        return SE15_COEXIST_PROFILE_ID;
    }
    if (s->nb7vpq904m_reference) {
        return NB7_PROFILE_ID;
    }
    if (s->tfa9894_reference) {
        return TFA_PROFILE_ID;
    }
    if (s->ps5169_reference) {
        return s->ps5169_stock_seq ? PS_STOCK_SEQ_PROFILE_ID : PS_PROFILE_ID;
    }
    if (s->dio4480_reference) {
        return DIO_PROFILE_ID;
    }
    if (s->ktz8866_reference) {
        return KTZ_PROFILE_ID;
    }
    if (s->data_reference) {
        return DATA_PROFILE_ID;
    }
    return s->enabled ? QCOM_GENI_I2C_PROFILE_ID :
                        QCOM_GENI_I2C_LEGACY_PROFILE_ID;
}

static uint32_t geni_i2c_slave_count(const QcomGeniI2CState *s)
{
    if (s->tfa9894_reference || s->nb7vpq904m_reference ||
        s->rtc6226_reference) {
        return (s->tfa9894_reference ? 4 : 0) +
               (s->nb7vpq904m_reference ? 1 : 0) +
               (s->rtc6226_reference ? 1 : 0);
    }
    return s->data_reference ? 1 : 0;
}

static QcomGeniI2CProfile geni_i2c_expected_profile(QcomGeniI2CState *s)
{
    QcomGeniI2CProfile p = {
        .enabled = s->enabled,
        .identity = geni_i2c_profile_identity(s),
        .instance = s->instance_id,
        .base = s->instance->base,
        .size = QCOM_GENI_I2C_WINDOW_BYTES,
        .spi = s->instance->spi,
        .wrapper = s->instance->wrapper,
        .main_revision = QCOM_GENI_I2C_FW_REVISION,
        .secondary_revision = QCOM_GENI_I2C_FW_REVISION,
        .main_config_revision = 0,
        .secondary_config_revision = 0,
        .fifo_words = QCOM_GENI_I2C_FIFO_WORDS,
        .fifo_bits = QCOM_GENI_I2C_FIFO_BITS,
        .ios_idle = QCOM_GENI_I2C_IOS_IDLE,
        .slave_count = geni_i2c_slave_count(s),
        .owner = s,
    };
    return p;
}

static int geni_i2c_profile_post_load(void *opaque, int version_id)
{
    QcomGeniI2CProfile *p = opaque;
    QcomGeniI2CState *s = p->owner;
    QcomGeniI2CProfile e = geni_i2c_expected_profile(s);

    if (p->enabled != e.enabled || p->identity != e.identity ||
        p->instance != e.instance || p->base != e.base ||
        p->size != e.size || p->spi != e.spi || p->wrapper != e.wrapper ||
        p->main_revision != e.main_revision ||
        p->secondary_revision != e.secondary_revision ||
        p->main_config_revision != e.main_config_revision ||
        p->secondary_config_revision != e.secondary_config_revision ||
        p->fifo_words != e.fifo_words || p->fifo_bits != e.fifo_bits ||
        p->ios_idle != e.ios_idle || p->slave_count != e.slave_count) {
        error_report(TYPE_QCOM_SM8250_GENI_I2C ": invalid migration profile");
        return -EINVAL;
    }
    s->profile_seen = true;
    return 0;
}

static const VMStateDescription vmstate_geni_i2c_profile = {
    .name = TYPE_QCOM_SM8250_GENI_I2C "/profile",
    .version_id = 1,
    .minimum_version_id = 1,
    .post_load = geni_i2c_profile_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32(enabled, QcomGeniI2CProfile),
        VMSTATE_UINT32(identity, QcomGeniI2CProfile),
        VMSTATE_UINT32(instance, QcomGeniI2CProfile),
        VMSTATE_UINT64(base, QcomGeniI2CProfile),
        VMSTATE_UINT32(size, QcomGeniI2CProfile),
        VMSTATE_UINT32(spi, QcomGeniI2CProfile),
        VMSTATE_UINT32(wrapper, QcomGeniI2CProfile),
        VMSTATE_UINT32(main_revision, QcomGeniI2CProfile),
        VMSTATE_UINT32(secondary_revision, QcomGeniI2CProfile),
        VMSTATE_UINT32(main_config_revision, QcomGeniI2CProfile),
        VMSTATE_UINT32(secondary_config_revision, QcomGeniI2CProfile),
        VMSTATE_UINT32(fifo_words, QcomGeniI2CProfile),
        VMSTATE_UINT32(fifo_bits, QcomGeniI2CProfile),
        VMSTATE_UINT32(ios_idle, QcomGeniI2CProfile),
        VMSTATE_UINT32(slave_count, QcomGeniI2CProfile),
        VMSTATE_END_OF_LIST()
    },
};

static int geni_i2c_pre_save(void *opaque)
{
    QcomGeniI2CState *s = opaque;

    if (s->loading || s->reset_held != s->reset_input) {
        error_report(TYPE_QCOM_SM8250_GENI_I2C
                     ": cannot save an unvalidated or unsettled reset state");
        return -EINVAL;
    }
    s->wire = geni_i2c_expected_profile(s);
    s->reset_wire = s->reset_held;
    s->input_periods[0] = clock_get(s->se_clk);
    s->input_periods[1] = clock_get(s->m_ahb);
    s->input_periods[2] = clock_get(s->s_ahb);
    return 0;
}

static int geni_i2c_pre_load(void *opaque)
{
    QcomGeniI2CState *s = opaque;

    s->loading = true;
    s->data_loaded = false;
    memset(&s->data, 0, sizeof(s->data));
    s->data.deadline = -1;
    if (s->timer) {
        timer_del(s->timer);
    }
    s->profile_seen = false;
    qemu_set_irq(s->irq, 0);
    return 0;
}

static bool geni_i2c_data_needed(void *opaque)
{
    return QCOM_SM8250_GENI_I2C(opaque)->data_reference;
}

static int geni_i2c_data_loaded(void *opaque, int version_id)
{
    QcomGeniI2CState *s = opaque;
    if (!s->data_reference || s->data_loaded) {
        error_report(TYPE_QCOM_SM8250_GENI_I2C ": invalid data subsection");
        return -EINVAL;
    }
    s->data_loaded = true;
    return 0;
}

static bool geni_i2c_nack_length_needed(void *opaque)
{
    return QCOM_SM8250_GENI_I2C(opaque)->nack_length_reference;
}

/* Only a source with the option sends this; the target must have it too. */
static int geni_i2c_nack_length_post_load(void *opaque, int version_id)
{
    if (!QCOM_SM8250_GENI_I2C(opaque)->nack_length_reference) {
        error_report(TYPE_QCOM_SM8250_GENI_I2C
                     ": migration source has nack-length-reference enabled");
        return -EINVAL;
    }
    return 0;
}

static const VMStateDescription vmstate_geni_i2c_nack_length = {
    .name = TYPE_QCOM_SM8250_GENI_I2C "/nack-length",
    .version_id = 1,
    .minimum_version_id = 1,
    .needed = geni_i2c_nack_length_needed,
    .post_load = geni_i2c_nack_length_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32(nack_length, QcomGeniI2CState),
        VMSTATE_END_OF_LIST()
    },
};

static const VMStateDescription vmstate_geni_i2c_data = {
    .name = TYPE_QCOM_SM8250_GENI_I2C "/data-v1",
    .version_id = 1, .minimum_version_id = 1,
    .needed = geni_i2c_data_needed,
    .post_load = geni_i2c_data_loaded,
    .fields = (const VMStateField[]) {
        VMSTATE_BOOL(data.active, QcomGeniI2CState),
        VMSTATE_BOOL(data.held, QcomGeniI2CState),
        VMSTATE_BOOL(data.reading, QcomGeniI2CState),
        VMSTATE_BOOL(data.stretch, QcomGeniI2CState),
        VMSTATE_BOOL(data.dma, QcomGeniI2CState),
        VMSTATE_BOOL(data.tx_armed, QcomGeniI2CState),
        VMSTATE_BOOL(data.rx_armed, QcomGeniI2CState),
        VMSTATE_BOOL(data.rx_last, QcomGeniI2CState),
        VMSTATE_UINT8(data.address, QcomGeniI2CState),
        VMSTATE_UINT8(data.opcode, QcomGeniI2CState),
        VMSTATE_UINT8(data.tx_byte, QcomGeniI2CState),
        VMSTATE_UINT32(data.tx_goal, QcomGeniI2CState),
        VMSTATE_UINT32(data.rx_goal, QcomGeniI2CState),
        VMSTATE_UINT32(data.tx_done, QcomGeniI2CState),
        VMSTATE_UINT32(data.rx_done, QcomGeniI2CState),
        VMSTATE_UINT32(data.rx_count, QcomGeniI2CState),
        VMSTATE_UINT8_ARRAY(data.rx_fifo, QcomGeniI2CState, 64),
        VMSTATE_UINT64(data.tx_address, QcomGeniI2CState),
        VMSTATE_UINT64(data.rx_address, QcomGeniI2CState),
        VMSTATE_INT64(data.deadline, QcomGeniI2CState),
        VMSTATE_UINT64(data.byte_ns, QcomGeniI2CState),
        VMSTATE_UINT64(data.tx_payload_bytes, QcomGeniI2CState),
        VMSTATE_UINT64(data.rx_payload_bytes, QcomGeniI2CState),
        VMSTATE_UINT64(data.dma_read_bytes, QcomGeniI2CState),
        VMSTATE_UINT64(data.dma_write_bytes, QcomGeniI2CState),
        VMSTATE_END_OF_LIST()
    },
};

static bool geni_i2c_data_valid(QcomGeniI2CState *s)
{
    GeniI2CData *d = &s->data;
    if (s->data_reference != s->data_loaded) {
        return false;
    }
    if (!s->data_reference) {
        return true;
    }
    if (d->deadline < -1 || d->tx_goal > UINT16_MAX ||
        d->rx_goal > UINT16_MAX || d->tx_done > d->tx_goal ||
        d->rx_done > d->rx_goal || d->rx_count > sizeof(d->rx_fifo) ||
        d->rx_count > d->rx_done || d->tx_byte > 3 ||
        (d->tx_byte && (!s->tx_count || d->dma || !d->active)) ||
        d->opcode > 4 ||
        ((d->opcode == 2 || d->opcode == 4) && d->tx_goal) ||
        ((d->opcode == 1 || d->opcode == 4) && d->rx_goal) ||
        (d->rx_last && (!d->rx_count || d->active || d->dma)) ||
        (!d->held && (d->address || s->bus->saved_address != 0xff)) ||
        (d->held && (!d->address || d->address > 127 ||
                    s->bus->saved_address != d->address)) ||
        (!d->active && (d->deadline != -1 || d->tx_armed || d->rx_armed)) ||
        (d->held && !d->active && (!d->stretch ||
         d->tx_done != d->tx_goal || d->rx_done != d->rx_goal)) ||
        (d->dma && (d->rx_count || d->rx_last || d->tx_byte))) {
        return false;
    }
    for (unsigned i = d->rx_count; i < sizeof(d->rx_fifo); i++) {
        if (d->rx_fifo[i]) {
            return false;
        }
    }
    if ((!s->enabled || s->reset_wire) &&
        (d->active || d->held || d->rx_count || d->opcode || d->tx_goal ||
         d->rx_goal || d->tx_done || d->rx_done || d->byte_ns ||
         d->reading || d->stretch || d->dma || d->tx_address || d->rx_address ||
         d->tx_payload_bytes || d->rx_payload_bytes || d->dma_read_bytes ||
         d->dma_write_bytes)) {
        return false;
    }
    if (d->active) {
        int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
        unsigned divider = (s->regs[I_M_CLK_CFG] >> 4) & 0xfff;
        unsigned cycle = s->regs[I_SCL_COUNTERS] & 0x3ff;
        uint64_t hz = clock_get_hz(s->se_clk), clocks;
        if (!d->held || !d->opcode || !divider || !cycle || !hz ||
            !clock_get(s->m_ahb) || !clock_get(s->s_ahb) ||
            d->opcode != (s->regs[I_M_CMD] >> 27) ||
            d->address != ((s->regs[I_M_CMD] >> 9) & 127) ||
            d->stretch != !!(s->regs[I_M_CMD] & 4) ||
            d->dma != !!s->regs[I_DMA_MODE] ||
            !(s->regs[I_M_CLK_CFG] & 1) ||
            (s->regs[I_M_CMD] & UINT32_C(0x07ff01fb)) ||
            ((d->opcode == 1 || d->opcode == 3) &&
             d->tx_goal != s->regs[I_TX_LEN]) ||
            ((d->opcode == 2 || d->opcode == 3) &&
              (d->rx_goal != s->regs[I_RX_LEN] || !d->rx_goal ||
               d->rx_goal > geni_i2c_max_rx_goal(s))) ||
            (d->tx_byte != ((!d->dma && !d->reading && d->tx_done < d->tx_goal) ?
                           d->tx_done % 4 : 0)) ||
            ((d->tx_goal || d->rx_goal) &&
             (s->regs[I_TX_PACK0] != PACK_CFG0 || s->regs[I_TX_PACK1] != PACK_CFG1 ||
              s->regs[I_RX_PACK0] != PACK_CFG0 || s->regs[I_RX_PACK1] != PACK_CFG1)) ||
            (d->opcode == 2 && !d->reading) ||
            ((d->opcode == 1 || d->opcode == 4) && d->reading) ||
            (d->opcode == 3 && d->reading && d->tx_done != d->tx_goal) ||
            (d->tx_armed && (!d->dma || !d->tx_goal ||
             s->regs[I_DMA_TX_LEN] != d->tx_goal ||
             d->tx_address != (s->regs[I_DMA_TX_PTR_L] |
              ((uint64_t)s->regs[I_DMA_TX_PTR_H] << 32)))) ||
            (d->rx_armed && (!d->dma || !d->rx_goal ||
             s->regs[I_DMA_RX_LEN] != d->rx_goal ||
             d->rx_address != (s->regs[I_DMA_RX_PTR_L] |
              ((uint64_t)s->regs[I_DMA_RX_PTR_H] << 32))))) {
            return false;
        }
        clocks = UINT64_C(9000000000) * divider * cycle;
        if (d->byte_ns != MAX(UINT64_C(1), clocks / hz + (clocks % hz != 0)) ||
            (d->deadline > now && (uint64_t)d->deadline - (uint64_t)now > d->byte_ns)) {
            return false;
        }
    }
    return true;
}

static int geni_i2c_post_load(void *opaque, int version_id)
{
    QcomGeniI2CState *s = opaque;
    Clock *clocks[] = { s->se_clk, s->m_ahb, s->s_ahb };
    unsigned i;

    if (!s->profile_seen || s->reset_wire > 1 ||
        s->reset_wire != s->reset_input ||
        s->tx_count > QCOM_GENI_I2C_FIFO_WORDS) {
        goto invalid;
    }
    for (i = 0; i < ARRAY_SIZE(geni_i2c_registers); i++) {
        if ((s->regs[i] & ~geni_i2c_mask(s, i)) ||
            !geni_i2c_format_supported(i, s->regs[i]) ||
            ((!s->enabled || s->reset_wire) && s->regs[i])) {
            goto invalid;
        }
    }
    for (i = 0; i < QCOM_GENI_I2C_FIFO_WORDS; i++) {
        if ((i >= s->tx_count && s->tx_fifo[i]) ||
            ((!s->enabled || s->reset_wire) && s->tx_fifo[i])) {
            goto invalid;
        }
    }
    if ((!s->enabled || s->reset_wire) && s->tx_count) {
        goto invalid;
    }
    for (i = 0; i < ARRAY_SIZE(clocks); i++) {
        /* Shared providers may run even for a disabled/reset controller. */
        if (!clock_has_source(clocks[i]) ||
            s->input_periods[i] != clock_get(clocks[i])) {
            goto invalid;
        }
    }
    if (!geni_i2c_data_valid(s)) {
        goto invalid;
    }
    s->reset_held = s->reset_wire;
    s->loading = false;
    if (s->data_reference) {
        if (geni_i2c_data_work(s) != (s->data.deadline >= 0)) {
            s->loading = true;
            goto invalid;
        }
        if (s->data.deadline >= 0) {
            timer_mod(s->timer, s->data.deadline);
        }
    }
    geni_i2c_update_irq(s);
    return 0;

invalid:
    error_report(TYPE_QCOM_SM8250_GENI_I2C ": invalid migration state");
    return -EINVAL;
}

static const VMStateDescription vmstate_geni_i2c = {
    .name = TYPE_QCOM_SM8250_GENI_I2C,
    .version_id = 1,
    .minimum_version_id = 1,
    .pre_save = geni_i2c_pre_save,
    .pre_load = geni_i2c_pre_load,
    .post_load = geni_i2c_post_load,
    .fields = (const VMStateField[]) {
        /* The 64-byte immutable profile is checked before functional data. */
        VMSTATE_STRUCT(wire, QcomGeniI2CState, 1,
                       vmstate_geni_i2c_profile, QcomGeniI2CProfile),
        VMSTATE_UINT32_ARRAY(regs, QcomGeniI2CState,
                             QCOM_GENI_I2C_REGISTER_COUNT),
        VMSTATE_UINT32_ARRAY(tx_fifo, QcomGeniI2CState,
                             QCOM_GENI_I2C_FIFO_WORDS),
        VMSTATE_UINT32(tx_count, QcomGeniI2CState),
        VMSTATE_UINT8(reset_wire, QcomGeniI2CState),
        VMSTATE_UINT64_ARRAY(input_periods, QcomGeniI2CState, 3),
        VMSTATE_END_OF_LIST()
    },
    .subsections = (const VMStateDescription * const[]) {
        &vmstate_geni_i2c_data, &vmstate_geni_i2c_nack_length, NULL
    },
};

enum {
    GET_IDENTITY, GET_INSTANCE, GET_BASE, GET_SIZE, GET_SPI, GET_WRAPPER,
    GET_MAIN_REVISION, GET_SECONDARY_REVISION, GET_CONFIG_REVISION,
    GET_FIFO_WORDS, GET_FIFO_BITS, GET_IOS_IDLE, GET_TX_COUNT,
    GET_SE_PERIOD, GET_M_PERIOD, GET_S_PERIOD, GET_VMSTATE_BYTES,
    GET_PROFILE_BYTES, GET_ZERO,
    GET_IRQ_LEVEL, GET_RESET_HELD, GET_BUS_AVAILABLE, GET_ENGINE_AVAILABLE,
    GET_FALSE, GET_TRUE, GET_ATTACHED, GET_TX_BYTES, GET_RX_BYTES,
    GET_DMA_READ, GET_DMA_WRITE, GET_ACTIVE, GET_DATA, GET_HELD, GET_READING,
    GET_TX_PROGRESS, GET_RX_PROGRESS,
};

static void geni_i2c_get_uint(Object *obj, Visitor *v, const char *name,
                              void *opaque, Error **errp)
{
    QcomGeniI2CState *s = QCOM_SM8250_GENI_I2C(obj);
    const QcomGeniI2CInstance *instance =
        qcom_geni_i2c_instance_by_id(s->instance_id);
    uint64_t value;

    switch ((uintptr_t)opaque) {
    case GET_IDENTITY: value = geni_i2c_profile_identity(s); break;
    case GET_INSTANCE: value = s->instance_id; break;
    case GET_BASE: value = instance ? instance->base : 0; break;
    case GET_SIZE: value = QCOM_GENI_I2C_WINDOW_BYTES; break;
    case GET_SPI: value = instance ? instance->spi : 0; break;
    case GET_WRAPPER: value = instance ? instance->wrapper : 0; break;
    case GET_MAIN_REVISION:
    case GET_SECONDARY_REVISION: value = QCOM_GENI_I2C_FW_REVISION; break;
    case GET_CONFIG_REVISION:
    case GET_ZERO: value = 0; break;
    case GET_FIFO_WORDS: value = QCOM_GENI_I2C_FIFO_WORDS; break;
    case GET_FIFO_BITS: value = QCOM_GENI_I2C_FIFO_BITS; break;
    case GET_IOS_IDLE: value = QCOM_GENI_I2C_IOS_IDLE; break;
    case GET_TX_PROGRESS: value = s->data.tx_done; break;
    case GET_RX_PROGRESS: value = s->data.rx_done; break;
    case GET_ATTACHED:
        value = geni_i2c_slave_count(s);
        break;
    case GET_TX_BYTES: value = s->data.tx_payload_bytes; break;
    case GET_RX_BYTES: value = s->data.rx_payload_bytes; break;
    case GET_DMA_READ: value = s->data.dma_read_bytes; break;
    case GET_DMA_WRITE: value = s->data.dma_write_bytes; break;
    case GET_TX_COUNT: value = s->tx_count; break;
    case GET_SE_PERIOD: value = clock_get(s->se_clk); break;
    case GET_M_PERIOD: value = clock_get(s->m_ahb); break;
    case GET_S_PERIOD: value = clock_get(s->s_ahb); break;
    case GET_VMSTATE_BYTES: value = QCOM_GENI_I2C_VMSTATE_BYTES; break;
    case GET_PROFILE_BYTES: value = QCOM_GENI_I2C_PROFILE_BYTES; break;
    default: g_assert_not_reached();
    }
    visit_type_uint64(v, name, &value, errp);
}

static void geni_i2c_get_bool(Object *obj, Visitor *v, const char *name,
                              void *opaque, Error **errp)
{
    QcomGeniI2CState *s = QCOM_SM8250_GENI_I2C(obj);
    bool value;

    switch ((uintptr_t)opaque) {
    case GET_IRQ_LEVEL: value = geni_i2c_irq_level(s); break;
    case GET_RESET_HELD: value = s->reset_held; break;
    case GET_BUS_AVAILABLE: value = geni_i2c_bus_available(s); break;
    case GET_ENGINE_AVAILABLE: value = geni_i2c_engine_available(s); break;
    case GET_ACTIVE: value = s->data.active; break;
    case GET_DATA: value = s->data_reference; break;
    case GET_HELD: value = s->data.held; break;
    case GET_READING: value = s->data.reading; break;
    case GET_FALSE: value = false; break;
    case GET_TRUE: value = true; break;
    default: g_assert_not_reached();
    }
    visit_type_bool(v, name, &value, errp);
}

static char *geni_i2c_profile_name(Object *obj, Error **errp)
{
    QcomGeniI2CState *s = QCOM_SM8250_GENI_I2C(obj);

    return g_strdup(s->smb1396_reference ? "smb1396-bus-v1" :
                    s->ctn730_reference ? "ctn730-bus-v1" :
                    s->kbd_hid_reference ? "kbd-hid-bus-v1" :
                    (s->tfa9894_reference && s->nb7vpq904m_reference &&
                     s->rtc6226_reference) ?
                        "se15-tfa9894-nb7vpq904m-rtc6226-bus-v1" :
                    (s->tfa9894_reference && s->rtc6226_reference) ?
                        "se15-tfa9894-rtc6226-bus-v1" :
                    (s->nb7vpq904m_reference && s->rtc6226_reference) ?
                        "se15-nb7vpq904m-rtc6226-bus-v1" :
                    s->rtc6226_reference ? "rtc6226-bus-v1" :
                    (s->tfa9894_reference && s->nb7vpq904m_reference) ?
                        "se15-tfa9894-nb7vpq904m-bus-v1" :
                    s->nb7vpq904m_reference ? "nb7vpq904m-bus-v1" :
                    s->tfa9894_reference ? "tfa9894-bus-v1" :
                    s->ps5169_reference ?
                        (s->ps5169_stock_seq ? "ps5169-stock-seq-bus-v1" :
                                               "ps5169-bus-v1") :
                    s->dio4480_reference ? "dio4480-bus-v1" :
                    s->ktz8866_reference ? "ktz8866-bus-v1" :
                    s->data_reference ? "data-bus-v1" :
                    s->enabled ? "empty-bus-v2" : "disabled");
}

static char *geni_i2c_registers_hex(Object *obj, Error **errp)
{
    QcomGeniI2CState *s = QCOM_SM8250_GENI_I2C(obj);
    GString *str = g_string_sized_new(QCOM_GENI_I2C_REGISTER_COUNT * 8);
    unsigned i;

    for (i = 0; i < QCOM_GENI_I2C_REGISTER_COUNT; i++) {
        g_string_append_printf(str, "%08x", s->regs[i]);
    }
    return g_string_free(str, false);
}

static char *geni_i2c_fifo_hex(Object *obj, Error **errp)
{
    QcomGeniI2CState *s = QCOM_SM8250_GENI_I2C(obj);
    GString *str = g_string_sized_new(QCOM_GENI_I2C_FIFO_WORDS * 8);
    unsigned i;

    for (i = 0; i < QCOM_GENI_I2C_FIFO_WORDS; i++) {
        g_string_append_printf(str, "%08x", s->tx_fifo[i]);
    }
    return g_string_free(str, false);
}

static void geni_i2c_add_pure_properties(Object *obj)
{
    static const struct { const char *name; unsigned id; } ints[] = {
        { "reference-identity", GET_IDENTITY },
        { "instance-id-readonly", GET_INSTANCE },
        { "physical-base", GET_BASE }, { "window-bytes", GET_SIZE },
        { "interrupt-spi", GET_SPI }, { "wrapper-index", GET_WRAPPER },
        { "main-fw-revision", GET_MAIN_REVISION },
        { "secondary-fw-revision", GET_SECONDARY_REVISION },
        { "main-config-revision", GET_CONFIG_REVISION },
        { "secondary-config-revision", GET_CONFIG_REVISION },
        { "fifo-words", GET_FIFO_WORDS }, { "fifo-word-bits", GET_FIFO_BITS },
        { "ios-idle", GET_IOS_IDLE }, { "tx-count", GET_TX_COUNT },
        { "se-clock-period", GET_SE_PERIOD },
        { "m-ahb-clock-period", GET_M_PERIOD },
        { "s-ahb-clock-period", GET_S_PERIOD },
        { "vmstate-bytes", GET_VMSTATE_BYTES },
        { "profile-wire-bytes", GET_PROFILE_BYTES },
        { "tx-progress", GET_TX_PROGRESS }, { "rx-progress", GET_RX_PROGRESS },
        { "attached-slaves", GET_ATTACHED }, { "tx-payload-bytes", GET_TX_BYTES },
        { "rx-payload-bytes", GET_RX_BYTES }, { "dma-read-bytes", GET_DMA_READ },
        { "dma-write-bytes", GET_DMA_WRITE },
    }, bools[] = {
        { "irq-level", GET_IRQ_LEVEL }, { "reset-held", GET_RESET_HELD },
        { "bus-available", GET_BUS_AVAILABLE },
        { "engine-available", GET_ENGINE_AVAILABLE },
        { "bus-held", GET_HELD }, { "read-phase", GET_READING },
        { "command-active", GET_ACTIVE }, { "firmware-executed", GET_FALSE },
        { "physical-state-captured", GET_FALSE },
        { "dma-data-modeled", GET_DATA }, { "address-phase-modeled", GET_TRUE },
    };
    unsigned i;

    object_property_add_str(obj, "profile", geni_i2c_profile_name, NULL);
    object_property_add_str(obj, "registers-hex", geni_i2c_registers_hex, NULL);
    object_property_add_str(obj, "tx-fifo-hex", geni_i2c_fifo_hex, NULL);
    for (i = 0; i < ARRAY_SIZE(ints); i++) {
        object_property_add(obj, ints[i].name, "uint64", geni_i2c_get_uint,
                            NULL, NULL, (void *)(uintptr_t)ints[i].id);
    }
    for (i = 0; i < ARRAY_SIZE(bools); i++) {
        object_property_add(obj, bools[i].name, "bool", geni_i2c_get_bool,
                            NULL, NULL, (void *)(uintptr_t)bools[i].id);
    }
}

static const Property geni_i2c_properties[] = {
    DEFINE_PROP_BOOL("native-se4-topology", QcomGeniI2CState,
                     native_se4_topology, false),
    DEFINE_PROP_BOOL("nack-length-reference", QcomGeniI2CState,
                     nack_length_reference, false),
    DEFINE_PROP_BOOL("data-reference", QcomGeniI2CState, data_reference, false),
    DEFINE_PROP_BOOL("ktz8866-reference", QcomGeniI2CState,
                     ktz8866_reference, false),
    DEFINE_PROP_BOOL("dio4480-reference", QcomGeniI2CState,
                     dio4480_reference, false),
    DEFINE_PROP_BOOL("ps5169-reference", QcomGeniI2CState,
                     ps5169_reference, false),
    DEFINE_PROP_BOOL("ps5169-stock-seq", QcomGeniI2CState,
                     ps5169_stock_seq, false),
    DEFINE_PROP_BOOL("tfa9894-reference", QcomGeniI2CState,
                     tfa9894_reference, false),
    DEFINE_PROP_BOOL("kbd-hid-reference", QcomGeniI2CState,
                     kbd_hid_reference, false),
    DEFINE_PROP_BOOL("nb7vpq904m-reference", QcomGeniI2CState,
                     nb7vpq904m_reference, false),
    DEFINE_PROP_BOOL("ctn730-reference", QcomGeniI2CState,
                     ctn730_reference, false),
    DEFINE_PROP_BOOL("smb1396-reference", QcomGeniI2CState,
                     smb1396_reference, false),
    DEFINE_PROP_BOOL("rtc6226-reference", QcomGeniI2CState,
                     rtc6226_reference, false),
    DEFINE_PROP_LINK("dma-memory", QcomGeniI2CState, dma_mr,
                     TYPE_MEMORY_REGION, MemoryRegion *),
    DEFINE_PROP_BOOL("enabled-reference", QcomGeniI2CState, enabled, false),
    DEFINE_PROP_UINT32("instance-id", QcomGeniI2CState, instance_id, UINT32_MAX),
};

static void geni_i2c_realize(DeviceState *dev, Error **errp)
{
    QcomGeniI2CState *s = QCOM_SM8250_GENI_I2C(dev);

    QEMU_BUILD_BUG_ON(I_REGISTER_COUNT != QCOM_GENI_I2C_REGISTER_COUNT);
    QEMU_BUILD_BUG_ON(ARRAY_SIZE(geni_i2c_registers) !=
                      QCOM_GENI_I2C_REGISTER_COUNT);
    s->instance = qcom_geni_i2c_instance_by_id(s->instance_id);
    if (!s->instance) {
        error_setg(errp, TYPE_QCOM_SM8250_GENI_I2C
                   ": instance-id must name a declared reference instance");
        return;
    }
    if (!clock_has_source(s->se_clk) || !clock_has_source(s->m_ahb) ||
        !clock_has_source(s->s_ahb)) {
        error_setg(errp, TYPE_QCOM_SM8250_GENI_I2C
                   ": explicit SE, M-AHB and S-AHB clock inputs are required");
        return;
    }
    if (s->native_se4_topology && !s->enabled) {
        error_setg(errp, TYPE_QCOM_SM8250_GENI_I2C
                   ": native SE4 topology requires enabled explicit selection");
        return;
    }
    if (s->ps5169_stock_seq && !s->ps5169_reference) {
        error_setg(errp, TYPE_QCOM_SM8250_GENI_I2C
                   ": ps5169-stock-seq requires ps5169-reference=on");
        return;
    }
    bool se15_profile = s->tfa9894_reference || s->nb7vpq904m_reference ||
                        s->rtc6226_reference;
    unsigned byte_profiles = s->ktz8866_reference + s->dio4480_reference +
                             s->ps5169_reference + s->kbd_hid_reference +
                             s->ctn730_reference + s->smb1396_reference +
                             se15_profile;
    if (byte_profiles > 1 || (byte_profiles && !s->data_reference)) {
        error_setg(errp, TYPE_QCOM_SM8250_GENI_I2C
                   ": endpoint reference requires one exclusive byte transport");
        return;
    }
    if (s->data_reference) {
        bool valid_instance = s->smb1396_reference ? s->instance_id == 16 :
            s->ctn730_reference ? s->instance_id == 1 :
            s->kbd_hid_reference ? s->instance_id == 13 :
            se15_profile ? s->instance_id == 15 :
            s->ps5169_reference ? s->instance_id == 9 :
            s->dio4480_reference ? s->instance_id == 19 :
            s->ktz8866_reference ?
            (s->instance_id == 5 || s->instance_id == 11) : s->instance_id == 3;
        if (!s->enabled || !valid_instance || !s->dma_mr) {
            error_setg(errp, TYPE_QCOM_SM8250_GENI_I2C
                       ": data reference requires its enabled SE and explicit DMA space");
            return;
        }
        s->bus = i2c_init_bus(dev, "i2c");
        address_space_init(&s->dma_as, s->dma_mr, TYPE_QCOM_SM8250_GENI_I2C "-dma");
        s->timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, geni_i2c_data_tick, s);
        s->data.deadline = -1;
    }
    s->wire = geni_i2c_expected_profile(s);
    s->ready = true;
    memory_region_set_enabled(&s->mmio, s->enabled);
    s->vmchange = qemu_add_vm_change_state_handler(geni_i2c_vm_change, s);
    geni_i2c_update_irq(s);
}

static void geni_i2c_init(Object *obj)
{
    QcomGeniI2CState *s = QCOM_SM8250_GENI_I2C(obj);

    s->wire.owner = s;
    memory_region_init_io(&s->mmio, obj, &geni_i2c_ops, s,
                          TYPE_QCOM_SM8250_GENI_I2C,
                          QCOM_GENI_I2C_WINDOW_BYTES);
    memory_region_set_enabled(&s->mmio, false);
    sysbus_init_mmio(SYS_BUS_DEVICE(obj), &s->mmio);
    sysbus_init_irq(SYS_BUS_DEVICE(obj), &s->irq);
    s->se_clk = qdev_init_clock_in(DEVICE(obj), "se-clk",
                                  geni_i2c_clock_changed, s, ClockUpdate);
    s->m_ahb = qdev_init_clock_in(DEVICE(obj), "m-ahb",
                                 geni_i2c_clock_changed, s, ClockUpdate);
    s->s_ahb = qdev_init_clock_in(DEVICE(obj), "s-ahb",
                                 geni_i2c_clock_changed, s, ClockUpdate);
    qdev_init_gpio_in_named(DEVICE(obj), geni_i2c_reset_input, "reset", 1);
    geni_i2c_add_pure_properties(obj);
}

static void geni_i2c_finalize(Object *obj)
{
    QcomGeniI2CState *s = QCOM_SM8250_GENI_I2C(obj);

    if (s->timer) {
        timer_free(s->timer);
        address_space_destroy(&s->dma_as);
    }
    if (s->vmchange) {
        qemu_del_vm_change_state_handler(s->vmchange);
    }
}

static void geni_i2c_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);

    dc->desc = "SM8250 GENI I2C optional reference byte transport";
    dc->realize = geni_i2c_realize;
    dc->vmsd = &vmstate_geni_i2c;
    device_class_set_legacy_reset(dc, geni_i2c_reset);
    device_class_set_props(dc, geni_i2c_properties);
}

void qcom_geni_i2c_bind_rx_ready(QcomGeniI2CState *s,
                                QcomGeniI2CRxReady callback, void *opaque)
{
    assert((s->ktz8866_reference || s->dio4480_reference ||
            s->ps5169_reference || s->kbd_hid_reference ||
            s->ctn730_reference || s->smb1396_reference) &&
           callback && !s->rx_ready);
    s->rx_ready = callback;
    s->rx_ready_opaque = opaque;
}

void qcom_geni_i2c_bind_reference_rx_ready(QcomGeniI2CState *s,
                                           uint8_t address,
                                           QcomGeniI2CRxReady callback,
                                           void *opaque)
{
    assert(callback && address);
    assert(s->ref_slave_count < ARRAY_SIZE(s->ref_slaves));
    assert(!geni_i2c_ref_slave(s, address));
    s->ref_slaves[s->ref_slave_count++] = (QcomGeniI2CRefSlave) {
        .address = address,
        .rx_ready = callback,
        .opaque = opaque,
    };
}

void qcom_geni_i2c_bind_tfa9894_rx_ready(QcomGeniI2CState *s,
                                         uint8_t address,
                                         QcomGeniI2CRxReady callback,
                                         void *opaque)
{
    assert(s->tfa9894_reference && address >= 0x34 && address <= 0x37);
    qcom_geni_i2c_bind_reference_rx_ready(s, address, callback, opaque);
}

void qcom_geni_i2c_bind_nb7vpq904m_rx_ready(QcomGeniI2CState *s,
                                            QcomGeniI2CRxReady callback,
                                            void *opaque)
{
    assert(s->nb7vpq904m_reference);
    /* SE15 redriver address, matching the machine's nb7vpq904m node. */
    qcom_geni_i2c_bind_reference_rx_ready(s, 0x1c, callback, opaque);
}

void qcom_geni_i2c_bind_rtc6226_rx_ready(QcomGeniI2CState *s,
                                         QcomGeniI2CRxReady callback,
                                         void *opaque)
{
    assert(s->rtc6226_reference && callback);
    /* SE15 FM tuner address, matching the machine's RTC6226 node. */
    qcom_geni_i2c_bind_reference_rx_ready(s, 0x64, callback, opaque);
}

static const TypeInfo geni_i2c_type = {
    .name = TYPE_QCOM_SM8250_GENI_I2C,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(QcomGeniI2CState),
    .instance_init = geni_i2c_init,
    .instance_finalize = geni_i2c_finalize,
    .class_init = geni_i2c_class_init,
};

static void geni_i2c_register_types(void)
{
    type_register_static(&geni_i2c_type);
}

type_init(geni_i2c_register_types)
