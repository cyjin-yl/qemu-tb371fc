/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Finite SM8250/IRIS2 HFI transport/reference component.
 *
 * Primary consumer: Linux 85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e,
 * drivers/media/platform/qcom/venus/{hfi_venus,hfi_cmds,hfi_msgs,core}.c.
 * See tb371fc/docs/venus-hfi-reference.md for source identities and limits.
 *
 * A board may explicitly wire the backend-free reference. This component is
 * not a Venus CPU, PAS9 service, firmware loader or codec.
 * Production has no backend attachment or ready/authentication property.
 */
#include "qemu/osdep.h"
#include "hw/misc/qcom-venus-hfi.h"
#include "hw/arm/arm-smmuv2.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-clock.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/resettable.h"
#include "migration/vmstate.h"
#include "qapi/error.h"
#include "qemu/bswap.h"
#include "qemu/main-loop.h"
#include "qemu/module.h"
#include "system/dma.h"

#define VHF_DMA_LIMIT       UINT32_C(0xdfffffff)
#define VHF_CFG_UC_ADDR     (1u << 0)
#define VHF_CFG_UC_SIZE     (1u << 1)
#define VHF_CFG_QT_ADDR     (1u << 2)
#define VHF_CFG_QT_INFO     (1u << 3)
#define VHF_CFG_SFR         (1u << 4)
#define VHF_CFG_REQUIRED    0x0fu
#define VHF_Q_READ          48u
#define VHF_Q_WRITE         52u
#define VHF_Q_RX_REQ        32u
#define VHF_Q_TX_REQ        36u
#define VHF_CMD_INIT        0x10001u
#define VHF_CMD_PC_PREP     0x10002u
#define VHF_CMD_SET         0x10005u
#define VHF_CMD_GET         0x10006u
#define VHF_MSG_INIT        0x20001u
#define VHF_MSG_PC_PREP     0x20002u
#define VHF_MSG_PROPERTY    0x2000au
#define VHF_STATUS_INIT     (1u << 0)
#define VHF_STATUS_PC_READY (1u << 8)
#define VHF_STATUS_IDLE     (1u << 30)

typedef struct VhfQueueView {
    uint32_t read, write, rx_req, tx_req;
} VhfQueueView;

static bool vhf_available(const QcomVenusHfiState *s)
{
    return s->enabled_reference && s->power_known && s->power_on &&
           s->bus_known && s->bus_open && s->reset_known && !s->reset_held &&
           s->core_clk && clock_has_source(s->core_clk) &&
           clock_get_hz(s->core_clk);
}

/*
 * A token represents only work already notified by a real doorbell. Losing an
 * external availability observation freezes it; reset/fault/unrealize erase it.
 * A full MSG ring does not retain a continuation token: its existing tx_req
 * handshake, not a polling BH, must supply the retry.
 */
static void vhf_cancel_continuation(QcomVenusHfiState *s)
{
    if (s->continuation_bh) {
        qemu_bh_cancel(s->continuation_bh);
    }
    s->continuation_pending = false;
}

static void vhf_update_continuation(QcomVenusHfiState *s)
{
    if (!s->continuation_bh) {
        return;
    }
    if (s->continuation_pending && vhf_available(s) &&
        s->phase == VHF_RUNNING && s->table_valid && s->backend_admitted) {
        qemu_bh_schedule(s->continuation_bh);
    } else {
        /* Keep the token across unknown/off; this performs no DMA. */
        qemu_bh_cancel(s->continuation_bh);
    }
}

static void vhf_update_irq(QcomVenusHfiState *s)
{
    qemu_set_irq(s->irq, vhf_available(s) && s->irq_mask_known &&
                 (s->irq_pending & ~s->irq_mask & VHF_IRQ_MASK));
}

static bool vhf_fail(QcomVenusHfiState *s, QcomVenusHfiFault fault)
{
    if (s->fault == VHF_FAULT_NONE) {
        s->fault = fault;
    }
    s->phase = VHF_FAULT;
    vhf_cancel_continuation(s);
    s->idle_observed = false;
    s->pc_prep_accepted = false;
    s->pc_ready = false;
    /*
     * Preserve an earlier published message's pending source. This failure
     * creates no new IRQ and never invents a firmware watchdog.
     */
    vhf_update_irq(s);
    return false;
}

static bool vhf_range(uint32_t address, size_t bytes)
{
    return bytes && address <= VHF_DMA_LIMIT &&
           bytes - 1 <= (uint64_t)VHF_DMA_LIMIT - address;
}

static bool vhf_read_dma(QcomVenusHfiState *s, uint32_t address,
                         void *data, size_t bytes)
{
    const MemTxAttrs attrs = { .memory = 1 };

    /*
     * Caller holds the normal BQL. The side-effect-free query prevents the
     * architectural bypass cases; it does not replace the real DMA below.
     */
    if (!vhf_range(address, bytes) ||
        !arm_smmuv2_dma_translation_enabled(s->smmu, s->reference_sid) ||
        dma_memory_read(s->dma_as, address, data, bytes, attrs) != MEMTX_OK) {
        return vhf_fail(s, VHF_FAULT_DMA_READ);
    }
    s->dma_reads++;
    s->dma_read_bytes += bytes;
    return true;
}

static bool vhf_write_dma(QcomVenusHfiState *s, uint32_t address,
                          const void *data, size_t bytes)
{
    const MemTxAttrs attrs = { .memory = 1 };

    if (!vhf_range(address, bytes) ||
        !arm_smmuv2_dma_translation_enabled(s->smmu, s->reference_sid) ||
        dma_memory_write(s->dma_as, address, data, bytes, attrs) != MEMTX_OK) {
        return vhf_fail(s, VHF_FAULT_DMA_WRITE);
    }
    s->dma_writes++;
    s->dma_write_bytes += bytes;
    return true;
}

static bool vhf_write_word(QcomVenusHfiState *s, uint32_t address,
                           uint32_t value)
{
    uint8_t data[4];

    stl_le_p(data, value);
    return vhf_write_dma(s, address, data, sizeof(data));
}

static bool vhf_decode_header(QcomVenusHfiState *s, unsigned index,
                               const uint8_t *raw, VhfQueueView *view,
                               bool initial)
{
    QcomVenusHfiQueue *queue = &s->queues[index];
    uint32_t base = ldl_le_p(raw + 4);
    uint32_t type = ldl_le_p(raw + 8);
    uint32_t words = ldl_le_p(raw + 12);

    view->rx_req = ldl_le_p(raw + VHF_Q_RX_REQ);
    view->tx_req = ldl_le_p(raw + VHF_Q_TX_REQ);
    view->read = ldl_le_p(raw + VHF_Q_READ);
    view->write = ldl_le_p(raw + VHF_Q_WRITE);
    if (ldl_le_p(raw) != 1 || type != (0x01010000u | index) ||
        words != VHF_RING_WORDS || ldl_le_p(raw + 16) != 0 ||
        ldl_le_p(raw + 24) != 1 || ldl_le_p(raw + 28) != 1 ||
        view->rx_req > 1 || view->tx_req > 1 ||
        ldl_le_p(raw + 40) != 0 || ldl_le_p(raw + 44) != 0 ||
        view->read >= words || view->write >= words ||
        (base & 3) || !vhf_range(base, VHF_RING_BYTES)) {
        return vhf_fail(s, VHF_FAULT_QUEUE);
    }
    /*
     * pkt_drop_cnt is not assigned by venus_set_qhdr_defaults().
     * It is not an admission value in this transport reference.
     * Indices may be nonzero on an ordinary interface resume.
     */
    if (initial) {
        uint64_t expected = (uint64_t)s->qt_addr + VHF_TABLE_BYTES +
                            (uint64_t)index * VHF_RING_BYTES;

        if (expected > UINT32_MAX || base != expected) {
            return vhf_fail(s, VHF_FAULT_QUEUE);
        }
        queue->header = s->qt_addr + 24 + index * VHF_HEADER_BYTES;
        queue->base = base;
        queue->words = words;
        queue->type = type;
        queue->device_index = index == 0 ? view->read : view->write;
    } else if (base != queue->base || words != queue->words ||
               type != queue->type ||
               (index == 0 ? view->read : view->write) != queue->device_index) {
        return vhf_fail(s, VHF_FAULT_QUEUE);
    }
    return true;
}

static bool vhf_read_header(QcomVenusHfiState *s, unsigned index,
                             VhfQueueView *view)
{
    uint8_t raw[VHF_HEADER_BYTES];

    return vhf_read_dma(s, s->queues[index].header, raw, sizeof(raw)) &&
           vhf_decode_header(s, index, raw, view, false);
}

static bool vhf_validate_table(QcomVenusHfiState *s)
{
    uint8_t raw[VHF_TABLE_BYTES], sfr_size[4];
    VhfQueueView view;
    unsigned i;

    if ((s->config_valid & VHF_CFG_REQUIRED) != VHF_CFG_REQUIRED ||
        s->uc_addr != s->qt_addr || s->uc_size != 0x300000 ||
        s->qt_info != 1 || (s->qt_addr & 0xfff) ||
        !vhf_range(s->qt_addr, VHF_TABLE_BYTES + 3u * VHF_RING_BYTES)) {
        return vhf_fail(s, VHF_FAULT_CONFIG);
    }
    if (!vhf_read_dma(s, s->qt_addr, raw, sizeof(raw))) {
        return false;
    }
    if (ldl_le_p(raw) != 0 || ldl_le_p(raw + 4) != VHF_TABLE_BYTES ||
        ldl_le_p(raw + 8) != 24 || ldl_le_p(raw + 12) != VHF_HEADER_BYTES ||
        ldl_le_p(raw + 16) != VHF_QUEUE_COUNT ||
        ldl_le_p(raw + 20) != VHF_QUEUE_COUNT) {
        return vhf_fail(s, VHF_FAULT_QUEUE);
    }
    for (i = 0; i < VHF_QUEUE_COUNT; i++) {
        if (!vhf_decode_header(s, i, raw + 24 + i * VHF_HEADER_BYTES,
                               &view, true)) {
            return false;
        }
    }
    if ((s->config_valid & VHF_CFG_SFR) && s->sfr_addr) {
        if ((s->sfr_addr & 0xfff) || !vhf_range(s->sfr_addr, 4096)) {
            return vhf_fail(s, VHF_FAULT_CONFIG);
        }
        if (!vhf_read_dma(s, s->sfr_addr, sfr_size, sizeof(sfr_size))) {
            return false;
        }
        if (ldl_le_p(sfr_size) != 4096) {
            return vhf_fail(s, VHF_FAULT_QUEUE);
        }
    }
    /*
     * UC_REGION_SIZE is a Linux advertised span, not a DMA allocation.
     * Only table/header bytes were read here. Each actual ring/SFR access
     * must still translate and return MEMTX_OK independently.
     */
    s->table_valid = true;
    return true;
}

static uint32_t vhf_used(const QcomVenusHfiQueue *queue,
                         const VhfQueueView *view)
{
    return view->write >= view->read ? view->write - view->read :
           queue->words - view->read + view->write;
}

static bool vhf_ring_read(QcomVenusHfiState *s, unsigned index,
                           uint32_t start, void *data, uint32_t bytes)
{
    const QcomVenusHfiQueue *q = &s->queues[index];
    uint32_t first = MIN(bytes, (q->words - start) * 4u);

    if (!vhf_read_dma(s, q->base + start * 4, data, first)) {
        return false;
    }
    return first == bytes ||
           vhf_read_dma(s, q->base, (uint8_t *)data + first, bytes - first);
}

static bool vhf_ring_write(QcomVenusHfiState *s, unsigned index,
                            uint32_t start, const void *data, uint32_t bytes)
{
    const QcomVenusHfiQueue *q = &s->queues[index];
    uint32_t first = MIN(bytes, (q->words - start) * 4u);

    if (!vhf_write_dma(s, q->base + start * 4, data, first)) {
        return false;
    }
    /*
     * The first segment remains real RAM if the second segment faults.
     * Neither a rollback nor an index/IRQ publication is performed.
     */
    return first == bytes ||
           vhf_write_dma(s, q->base, (const uint8_t *)data + first,
                         bytes - first);
}

static bool vhf_command_valid(const uint8_t *p, uint32_t bytes)
{
    uint32_t type = ldl_le_p(p + 4);

    switch (type) {
    case VHF_CMD_INIT:
        return bytes == 12 && ldl_le_p(p + 8) == 1;
    case VHF_CMD_PC_PREP:
        return bytes == 8;
    case VHF_CMD_GET:
        return bytes == 16 && ldl_le_p(p + 8) == 1 &&
               ldl_le_p(p + 12) == 6;
    case VHF_CMD_SET:
        if (bytes < 20 || ldl_le_p(p + 8) != 1) {
            return false;
        }
        if (ldl_le_p(p + 12) == 1) {
            return bytes == 24 && ldl_le_p(p + 20) == 1;
        }
        return bytes == 20 && ldl_le_p(p + 12) == 5 &&
               ldl_le_p(p + 16) <= 1;
    default:
        return false;
    }
}

static bool vhf_response_valid(QcomVenusHfiState *s)
{
    const uint8_t *p = s->response;
    uint32_t bytes = s->response_bytes, type;

    if (!bytes) {
        /* IMAGE_VERSION/SET may have no response; do not invent a version. */
        return s->pending_command_type == VHF_CMD_GET ||
               s->pending_command_type == VHF_CMD_SET;
    }
    if (bytes < 8 || bytes > VHF_RESPONSE_MAX || (bytes & 3) ||
        ldl_le_p(p) != bytes) {
        return false;
    }
    type = ldl_le_p(p + 4);
    switch (s->pending_command_type) {
    case VHF_CMD_INIT:
        return type == VHF_MSG_INIT && bytes >= 16 &&
               (ldl_le_p(p + 8) != 0 ||
                (bytes > 16 && ldl_le_p(p + 12) != 0));
    case VHF_CMD_PC_PREP:
        return type == VHF_MSG_PC_PREP && bytes == 12;
    case VHF_CMD_GET:
        return type == VHF_MSG_PROPERTY && bytes == 144 &&
               ldl_le_p(p + 8) == 1 && ldl_le_p(p + 12) == 6;
    default:
        return false;
    }
}

static bool vhf_prepare_command(QcomVenusHfiState *s,
                                 const VhfQueueView *cmd)
{
    uint8_t length[4], packet[VHF_COMMAND_MAX];
    uint32_t bytes, words, type;

    if (!vhf_ring_read(s, 0, cmd->read, length, sizeof(length))) {
        return false;
    }
    bytes = ldl_le_p(length);
    if (bytes < 8 || bytes > VHF_COMMAND_MAX || (bytes & 3) ||
        bytes / 4 > vhf_used(&s->queues[0], cmd)) {
        return vhf_fail(s, VHF_FAULT_PACKET);
    }
    if (!vhf_ring_read(s, 0, cmd->read, packet, bytes)) {
        return false;
    }
    if (ldl_le_p(packet) != bytes || !vhf_command_valid(packet, bytes)) {
        return vhf_fail(s, VHF_FAULT_PACKET);
    }
    type = ldl_le_p(packet + 4);
    if (!s->backend_admitted || !s->backend ||
        (type == VHF_CMD_PC_PREP && !s->core_initialized)) {
        return vhf_fail(s, VHF_FAULT_BACKEND);
    }
    words = bytes / 4;
    s->pending_command_type = type;
    s->pending_read = cmd->read;
    s->pending_next = (cmd->read + words) % s->queues[0].words;
    s->response_bytes = 0;
    memset(s->response, 0, sizeof(s->response));
    if (!s->backend->command(s->backend_opaque, packet, bytes, s->response,
                             &s->response_bytes) ||
        !vhf_response_valid(s)) {
        return vhf_fail(s, VHF_FAULT_BACKEND);
    }
    s->pending_reply = true;
    return true;
}

/* 1: consumed/published; 0: MSG full, pending preserved; -1: fault. */
static int vhf_publish_pending(QcomVenusHfiState *s)
{
    VhfQueueView cmd, msg = { 0 };
    uint32_t words = s->response_bytes / 4, next, command_words;

    if (!vhf_read_header(s, 0, &cmd) || cmd.read != s->pending_read) {
        vhf_fail(s, s->fault == VHF_FAULT_NONE ? VHF_FAULT_QUEUE : s->fault);
        return -1;
    }
    command_words = (s->pending_next + s->queues[0].words -
                     s->pending_read) % s->queues[0].words;
    if (!command_words || command_words > vhf_used(&s->queues[0], &cmd)) {
        vhf_fail(s, VHF_FAULT_QUEUE);
        return -1;
    }
    if (words) {
        if (!vhf_read_header(s, 1, &msg)) {
            return -1;
        }
        if (s->queues[1].words - vhf_used(&s->queues[1], &msg) <= words) {
            /*
             * Linux only sends the retry softint after a MSG read if tx_req
             * was set. Keep one dword empty; retain this response/backend
             * result without advancing CMD read_idx or calling it again.
             */
            if (!msg.tx_req &&
                !vhf_write_word(s, s->queues[1].header + VHF_Q_TX_REQ, 1)) {
                return -1;
            }
            return 0;
        }
        if (msg.tx_req &&
            !vhf_write_word(s, s->queues[1].header + VHF_Q_TX_REQ, 0)) {
            return -1;
        }
    }

    /*
     * Commit CMD consumption first. A later output fault cannot roll it back.
     * This guarantees a failed CMD-index write cannot expose a successful
     * response. Further handling is terminal until reset after any fault.
     */
    if (!vhf_write_word(s, s->queues[0].header + VHF_Q_READ, s->pending_next)) {
        return -1;
    }
    s->queues[0].device_index = s->pending_next;
    s->commands_consumed++;
    if (s->pending_command_type != VHF_CMD_PC_PREP) {
        s->pc_prep_accepted = false;
    }
    if (!vhf_write_word(s, s->queues[0].header + VHF_Q_RX_REQ,
                         s->pending_next == cmd.write)) {
        return -1;
    }
    if (words) {
        if (!vhf_ring_write(s, 1, msg.write, s->response, s->response_bytes)) {
            return -1;
        }
        next = (msg.write + words) % s->queues[1].words;
        /*
         * Last successful DMA is the publication of write_idx. QEMU's
         * ordinary AddressSpace writes above complete before this callback
         * may assert IRQ; the IRQ sink can inspect the full real RAM packet.
         */
        if (!vhf_write_word(s, s->queues[1].header + VHF_Q_WRITE, next)) {
            return -1;
        }
        s->queues[1].device_index = next;
        s->responses_published++;
        if (s->pending_command_type == VHF_CMD_INIT &&
            ldl_le_p(s->response + 8) == 0) {
            s->core_initialized = true;
        }
        if (s->pending_command_type == VHF_CMD_PC_PREP) {
            s->pc_prep_accepted = ldl_le_p(s->response + 8) == 0;
        }
        /* Host-owned rx_req asks for notification; polling needs none. */
        if (msg.rx_req) {
            s->irq_pending |= VHF_IRQ_MESSAGE;
        }
    }
    s->pending_reply = false;
    s->response_bytes = 0;
    vhf_update_irq(s);
    return 1;
}

static bool vhf_process_batch(QcomVenusHfiState *s)
{
    VhfQueueView cmd;
    unsigned consumed;

    if (!vhf_available(s) || s->phase != VHF_RUNNING ||
        !s->table_valid || !s->backend_admitted) {
        return false;
    }
    s->idle_observed = false;
    s->pc_ready = false;
    for (consumed = 0; consumed < VHF_DOORBELL_BUDGET; consumed++) {
        int result;

        if (!s->pending_reply) {
            if (!vhf_read_header(s, 0, &cmd)) {
                return false;
            }
            if (cmd.read == cmd.write) {
                return vhf_write_word(s, s->queues[0].header + VHF_Q_RX_REQ, 1);
            }
            if (!vhf_prepare_command(s, &cmd)) {
                return false;
            }
        }
        result = vhf_publish_pending(s);
        if (result <= 0) {
            return result == 0;
        }
    }
    if (!vhf_read_header(s, 0, &cmd)) {
        return false;
    }
    if (cmd.read != cmd.write) {
        s->budget_yields++;
        /*
         * Yield this already-notified work to the main AioContext. The next
         * BH poll, not a status read or an invented host doorbell, continues
         * with another bounded batch. A real doorbell may coalesce it first.
         */
        if (!vhf_write_word(s, s->queues[0].header + VHF_Q_RX_REQ, 1)) {
            return false;
        }
        s->continuation_pending = true;
        vhf_update_continuation(s);
    }
    return true;
}

static bool vhf_doorbell(QcomVenusHfiState *s)
{
    /* One notification must not also leave an older scheduled batch behind. */
    vhf_cancel_continuation(s);
    return vhf_process_batch(s);
}

static void vhf_continue(void *opaque)
{
    QcomVenusHfiState *s = opaque;

    if (!s->continuation_pending || !vhf_available(s)) {
        return;
    }
    vhf_cancel_continuation(s);
    /* A later error is terminal; it creates no ready, ACK or new IRQ. */
    vhf_process_batch(s);
}

static bool vhf_observe_idle(QcomVenusHfiState *s)
{
    VhfQueueView cmd, msg;

    s->idle_observed = false;
    s->pc_ready = false;
    if (!s->table_valid || !s->status_known) {
        return false;
    }
    if (!s->core_initialized || !s->backend_admitted || !s->backend ||
        s->pending_reply) {
        return true;
    }
    if (!vhf_read_header(s, 0, &cmd) || !vhf_read_header(s, 1, &msg)) {
        return false;
    }
    s->idle_observed = cmd.read == cmd.write && msg.read == msg.write &&
                       s->backend->idle(s->backend_opaque);
    s->pc_ready = s->pc_prep_accepted && s->idle_observed;
    return true;
}

static MemTxResult vhf_read(void *opaque, hwaddr offset, uint64_t *value,
                            unsigned size, MemTxAttrs attrs)
{
    QcomVenusHfiState *s = opaque;

    *value = 0;
    if (size != 4 || (offset & 3) || !vhf_available(s)) {
        return MEMTX_ERROR;
    }
    switch (offset) {
    case VHF_QT_INFO:
        if (!(s->config_valid & VHF_CFG_QT_INFO)) {
            return MEMTX_ERROR;
        }
        *value = s->qt_info;
        break;
    case VHF_QT_ADDR:
        if (!(s->config_valid & VHF_CFG_QT_ADDR)) {
            return MEMTX_ERROR;
        }
        *value = s->qt_addr;
        break;
    case VHF_UC_ADDR:
        if (!(s->config_valid & VHF_CFG_UC_ADDR)) {
            return MEMTX_ERROR;
        }
        *value = s->uc_addr;
        break;
    case VHF_UC_SIZE:
        if (!(s->config_valid & VHF_CFG_UC_SIZE)) {
            return MEMTX_ERROR;
        }
        *value = s->uc_size;
        break;
    case VHF_SFR_ADDR:
        if (!(s->config_valid & VHF_CFG_SFR)) {
            return MEMTX_ERROR;
        }
        *value = s->sfr_addr;
        break;
    case VHF_HW_VERSION:
        if (!s->hw_version_known) {
            return MEMTX_ERROR;
        }
        *value = s->hw_version;
        break;
    case VHF_IRQ_ENABLE_MASK:
        if (!s->irq_mask_known) {
            return MEMTX_ERROR;
        }
        *value = s->irq_mask;
        break;
    case VHF_IRQ_STATUS:
        *value = s->irq_pending;
        break;
    case VHF_CTRL_STATUS:
        if (!s->status_known || !s->table_valid || s->phase == VHF_FAULT) {
            return MEMTX_ERROR;
        }
        if (s->phase == VHF_WAIT_BACKEND) {
            /* An initiated interface with no backend has not completed. */
            break;
        }
        if (!vhf_observe_idle(s)) {
            return MEMTX_ERROR;
        }
        *value = VHF_STATUS_INIT |
                 (s->idle_observed ? VHF_STATUS_IDLE : 0) |
                 (s->pc_ready ? VHF_STATUS_PC_READY : 0);
        break;
    case VHF_CPU_STATUS:
        if (!s->backend_admitted || !s->status_known || !s->table_valid ||
            s->phase == VHF_FAULT || !vhf_observe_idle(s)) {
            return MEMTX_ERROR;
        }
        *value = s->idle_observed ? 1 : 0;
        break;
    case VHF_AON_LPI_STAT:
        if (s->aon_control != 1) {
            return MEMTX_ERROR;
        }
        *value = s->aon_ack ? 1 : 0;
        break;
    case VHF_DEBUG_LPI_STAT:
        /*
         * The primary host only requires the released value after 7 -> 0.
         * No silicon reset or intermediate status encoding is invented.
         */
        if (s->phase != VHF_SUSPENDED || s->debug_control != 0) {
            return MEMTX_ERROR;
        }
        break;
    default:
        return MEMTX_ERROR;
    }
    return MEMTX_OK;
}

static bool vhf_configurable(const QcomVenusHfiState *s)
{
    return s->phase == VHF_RESET || s->phase == VHF_WAIT_BACKEND ||
           s->phase == VHF_SUSPENDED;
}

static MemTxResult vhf_write(void *opaque, hwaddr offset, uint64_t value,
                             unsigned size, MemTxAttrs attrs)
{
    QcomVenusHfiState *s = opaque;
    uint32_t v = value;

    if (size != 4 || (offset & 3) || value > UINT32_MAX || !vhf_available(s)) {
        return MEMTX_ERROR;
    }
    switch (offset) {
    case VHF_QT_INFO:
    case VHF_QT_ADDR:
    case VHF_UC_ADDR:
    case VHF_UC_SIZE:
    case VHF_SFR_ADDR:
        if (!vhf_configurable(s)) {
            return MEMTX_ERROR;
        }
        if (offset == VHF_QT_INFO) {
            s->qt_info = v;
            s->config_valid |= VHF_CFG_QT_INFO;
        } else if (offset == VHF_QT_ADDR) {
            s->qt_addr = v;
            s->config_valid |= VHF_CFG_QT_ADDR;
        } else if (offset == VHF_UC_ADDR) {
            s->uc_addr = v;
            s->config_valid |= VHF_CFG_UC_ADDR;
        } else if (offset == VHF_UC_SIZE) {
            s->uc_size = v;
            s->config_valid |= VHF_CFG_UC_SIZE;
        } else {
            s->sfr_addr = v;
            s->config_valid |= VHF_CFG_SFR;
        }
        s->table_valid = false;
        /* A new configuration has not been validated by CTRL_INIT yet. */
        s->status_known = false;
        s->idle_observed = false;
        s->pc_ready = false;
        break;
    case VHF_PRESET:
        if (v || !vhf_configurable(s)) {
            return MEMTX_ERROR;
        }
        break;
    case VHF_IRQ_ENABLE_MASK:
        /*
         * A host RMW may retain unknown/reserved bits from an explicitly
         * supplied known initial mask. Only the two sourced IRQ bits change.
         */
        if ((s->irq_mask_known && ((v ^ s->irq_mask) & ~VHF_IRQ_MASK)) ||
            (!s->irq_mask_known && (v & ~VHF_IRQ_MASK))) {
            return MEMTX_ERROR;
        }
        s->irq_mask = v;
        s->irq_mask_known = true;
        vhf_update_irq(s);
        break;
    case VHF_A2H_CLEAR:
        if (v != 1) {
            return MEMTX_ERROR;
        }
        s->irq_pending &= ~VHF_IRQ_MESSAGE;
        vhf_update_irq(s);
        break;
    case VHF_CTRL_INIT:
        if (v != 1 || !vhf_configurable(s)) {
            return MEMTX_ERROR;
        }
        vhf_cancel_continuation(s);
        s->status_known = true;
        if (!vhf_validate_table(s)) {
            return MEMTX_ERROR;
        }
        s->idle_observed = false;
        s->pc_prep_accepted = false;
        s->pc_ready = false;
        s->aon_ack = false;
        s->aon_control = 0;
        s->debug_requested = false;
        s->phase = s->backend_admitted ? VHF_RUNNING : VHF_WAIT_BACKEND;
        break;
    case VHF_H2X_ENABLE:
        if (v > 1 || !s->status_known || s->phase == VHF_FAULT) {
            return MEMTX_ERROR;
        }
        /* Do not invent an A2H IRQ dependency from the H2X register name. */
        s->h2x_enable = v;
        break;
    case VHF_H2A_DOORBELL:
        if (v != 1 || !vhf_doorbell(s)) {
            return MEMTX_ERROR;
        }
        break;
    case VHF_X2RPMH:
        if (v == 0 && s->phase == VHF_RUNNING) {
            s->x2rpmh = 0;
        } else if (v == 3 && s->phase == VHF_RUNNING &&
                   vhf_observe_idle(s) && s->pc_ready) {
            s->x2rpmh = 3;
            s->phase = VHF_QUIESCING;
            vhf_cancel_continuation(s);
        } else {
            return MEMTX_ERROR;
        }
        break;
    case VHF_AON_LPI_CTRL:
        if (v != 1 || s->phase != VHF_QUIESCING || s->x2rpmh != 3 ||
            !vhf_observe_idle(s) || !s->pc_ready) {
            return MEMTX_ERROR;
        }
        s->aon_control = 1;
        s->aon_ack = true;
        break;
    case VHF_DEBUG_LPI_CTRL:
        if (s->phase != VHF_QUIESCING || !s->aon_ack) {
            return MEMTX_ERROR;
        }
        if (v == 7) {
            s->debug_control = 7;
            s->debug_requested = true;
        } else if (v == 0 && s->debug_requested &&
                   vhf_observe_idle(s) && s->pc_ready) {
            s->debug_control = 0;
            s->phase = VHF_SUSPENDED;
        } else {
            return MEMTX_ERROR;
        }
        break;
    default:
        /* Includes WRAPPER_INTR_CLEAR: IRIS2 does not use that old path. */
        return MEMTX_ERROR;
    }
    return MEMTX_OK;
}

static const MemoryRegionOps vhf_ops = {
    .read_with_attrs = vhf_read,
    .write_with_attrs = vhf_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 4,
    .valid.max_access_size = 4,
    .valid.unaligned = false,
    .impl.min_access_size = 4,
    .impl.max_access_size = 4,
};

static void vhf_reset_hold(Object *obj, ResetType type)
{
    QcomVenusHfiState *s = QCOM_VENUS_HFI(obj);

    /*
     * Empty reference epoch, not an asserted silicon POR image. No DMA is
     * performed, so every guest byte and previously committed index remains.
     * Backend admission, known mask/version values and pending replies are
     * discarded; reset itself neither drains nor replays guest commands.
     * External clock/power/reset input observations are not rewritten here.
     */
    vhf_cancel_continuation(s);
    s->phase = VHF_RESET;
    s->fault = VHF_FAULT_NONE;
    s->config_valid = 0;
    s->uc_addr = s->uc_size = s->qt_addr = s->qt_info = s->sfr_addr = 0;
    s->irq_pending = s->irq_mask = 0;
    s->irq_mask_known = false;
    s->hw_version = 0;
    s->hw_version_known = false;
    s->status_known = s->table_valid = s->core_initialized = false;
    s->h2x_enable = s->x2rpmh = s->aon_control = s->debug_control = 0;
    s->idle_observed = s->pc_prep_accepted = s->pc_ready = false;
    s->aon_ack = s->debug_requested = false;
    memset(s->queues, 0, sizeof(s->queues));
    s->pending_reply = false;
    s->pending_command_type = s->pending_read = s->pending_next = 0;
    s->response_bytes = 0;
    memset(s->response, 0, sizeof(s->response));
    s->backend = NULL;
    s->backend_opaque = NULL;
    s->backend_admitted = false;
    s->dma_reads = s->dma_writes = 0;
    s->dma_read_bytes = s->dma_write_bytes = 0;
    s->commands_consumed = s->responses_published = s->budget_yields = 0;
    vhf_update_irq(s);
}

static void vhf_gpio(void *opaque, int line, int level)
{
    QcomVenusHfiState *s = opaque;
    bool asserted = s->reset_known && s->reset_held;

    switch (line) {
    case 0: s->power_known = !!level; break;
    case 1: s->power_on = !!level; break;
    case 2: s->bus_known = !!level; break;
    case 3: s->bus_open = !!level; break;
    case 4: s->reset_known = !!level; break;
    case 5: s->reset_held = !!level; break;
    default: g_assert_not_reached();
    }
    if (!asserted && s->reset_known && s->reset_held) {
        vhf_reset_hold(OBJECT(s), RESET_TYPE_COLD);
    } else {
        /*
         * Unknown/off is an access/IRQ barrier, not invented regulator
         * retention/reset behavior. Already-notified work is frozen; known
         * availability may schedule it again, but performs no DMA here.
         * An asserted reset separately forgets it.
         */
        vhf_update_irq(s);
    }
    vhf_update_continuation(s);
}

static void vhf_clock_changed(void *opaque, ClockEvent event)
{
    QcomVenusHfiState *s = opaque;

    vhf_update_irq(s);
    vhf_update_continuation(s);
}

static void vhf_realize(DeviceState *dev, Error **errp)
{
    QcomVenusHfiState *s = QCOM_VENUS_HFI(dev);

    if (!s->enabled_reference) {
        if (s->reference_sid != UINT32_MAX || s->smmu) {
            error_setg(errp, TYPE_QCOM_VENUS_HFI
                       ": SID/SMMU require enabled-reference");
        }
        return;
    }
    if (!s->smmu ||
        (s->reference_sid != 0x2100 && s->reference_sid != 0x2500)) {
        error_setg(errp, TYPE_QCOM_VENUS_HFI
                   ": require apps SMMUv2 and an explicit DT-matched SID");
        return;
    }
    s->dma_as = arm_smmuv2_get_dma_as(s->smmu, s->reference_sid);
    s->continuation_bh = qemu_bh_new_guarded(vhf_continue, s,
                                           &dev->mem_reentrancy_guard);
    memory_region_set_enabled(&s->mmio, true);
}

static void vhf_unrealize(DeviceState *dev)
{
    QcomVenusHfiState *s = QCOM_VENUS_HFI(dev);

    /* End the reference epoch without touching any guest byte. */
    vhf_reset_hold(OBJECT(s), RESET_TYPE_COLD);
    if (s->continuation_bh) {
        qemu_bh_delete(s->continuation_bh);
        s->continuation_bh = NULL;
    }
    memory_region_set_enabled(&s->mmio, false);
}

/* No unspecified wire format or replay-on-load behavior in this slice. */
static const VMStateDescription vmstate_vhf = {
    .name = TYPE_QCOM_VENUS_HFI,
    .unmigratable = true,
};

static void vhf_init(Object *obj)
{
    QcomVenusHfiState *s = QCOM_VENUS_HFI(obj);
    DeviceState *dev = DEVICE(obj);

    memory_region_init_io(&s->mmio, obj, &vhf_ops, s, TYPE_QCOM_VENUS_HFI,
                          VHF_MMIO_SIZE);
    memory_region_set_enabled(&s->mmio, false);
    sysbus_init_mmio(SYS_BUS_DEVICE(obj), &s->mmio);
    sysbus_init_irq(SYS_BUS_DEVICE(obj), &s->irq);
    /*
     * inputs[0..5]: power-known, power-on, iface-gate-known, iface-gate-open,
     * reset-known, reset-asserted. A gate input is not a numeric carrier.
     */
    qdev_init_gpio_in_named(dev, vhf_gpio, "inputs", 6);
    s->core_clk = qdev_init_clock_in(dev, "core", vhf_clock_changed, s,
                                     ClockUpdate);
}

static const Property vhf_properties[] = {
    DEFINE_PROP_BOOL("enabled-reference", QcomVenusHfiState,
                     enabled_reference, false),
    DEFINE_PROP_UINT32("reference-sid", QcomVenusHfiState,
                       reference_sid, UINT32_MAX),
    DEFINE_PROP_LINK("smmu", QcomVenusHfiState, smmu,
                    TYPE_ARM_SMMUV2, DeviceState *),
};

static void vhf_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);
    ResettableClass *rc = RESETTABLE_CLASS(oc);

    dc->desc = "Isolated IRIS2 HFI translating transport reference";
    dc->realize = vhf_realize;
    dc->unrealize = vhf_unrealize;
    dc->user_creatable = false;
    dc->vmsd = &vmstate_vhf;
    device_class_set_props(dc, vhf_properties);
    rc->phases.hold = vhf_reset_hold;
}

static const TypeInfo vhf_info = {
    .name = TYPE_QCOM_VENUS_HFI,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(QcomVenusHfiState),
    .instance_init = vhf_init,
    .class_init = vhf_class_init,
};

static void vhf_register_types(void)
{
    type_register_static(&vhf_info);
}
type_init(vhf_register_types)
