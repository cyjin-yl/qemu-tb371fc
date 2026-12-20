/*
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * QS01/QH01 remain default-off, QTest-only BAM requests. QN01 is a separate
 * default-off normal-TCG-capable, bounded SHA256/HMAC-SHA256 reference policy.
 * Register/descriptor/result consumers: Linux v6.12.114 qce/{common,sha,dma}
 * and drivers/dma/qcom/bam_dma.c. See qce-bam-sha256-reference.md for the
 * explicit policy fields and exclusions. This is not a silicon identity.
 *
 * The cold-control v1 device and wire format are deliberately untouched.
 * Doorbells only publish tails. GO reads real translated guest descriptors
 * and bytes, computes a digest, and writes a result before reporting completion.
 */
#include "qemu/osdep.h"
#include "hw/misc/qcom-sm8250-qce-bam-sha256.h"
#include "hw/misc/qcom-sm8250-qce-bam.h"
#include "hw/arm/arm-smmuv2.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/resettable.h"
#include "migration/vmstate.h"
#include "crypto/hash.h"
#include "crypto/hmac.h"
#include "qapi/error.h"
#include "qemu/bswap.h"
#include "qemu/error-report.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "system/dma.h"
#include "system/qtest.h"
#include "trace.h"

#define QS_ABI UINT32_C(0x51533031)
#define QH_PROFILE UINT32_C(0x51483031)
#define QN_PROFILE UINT32_C(0x514e3031)
#define QH_AUTH_CFG UINT32_C(0x00030241)
#define QH_KEY_WORDS 16
#define QH_KEY_WRITTEN UINT32_C(0xffff)
#define QS_VERSION UINT32_C(0x05030001)
#define QS_QCE UINT32_C(0x36000)
#define QS_MAX_BYTES 65536
#define QS_MAX_DESCS 64
#define QS_DUMP_BYTES 128
#define QS_FIFO_MAX 32760
#define QS_IRQ_BITS UINT32_C(0x31)
#define QS_EE_BITS UINT32_C(0x30)
#define QS_CFG_BE UINT32_C(0x000e004b)
#define QS_CFG_LE UINT32_C(0x000e024b)
#define QS_AUTH_CFG UINT32_C(0x00030201)
#define QS_PROGRAMMED UINT32_C(0x1ffff)
#define QS_DONE UINT32_C(2)
#define QS_AXI_ERROR UINT32_C(0x4000)
#define QS_SW_ERROR UINT32_C(1)
#define QS_DESC_INT UINT16_C(0x8000)
#define QS_DESC_EOT UINT16_C(0x4000)

enum {
    QS_STATUS = 0x100, QS_STATUS2 = 0x104, QS_ENGINES = 0x108,
    QS_SEGMENT = 0x110, QS_GO = 0x120,
    QS_ENCR_CFG = 0x200, QS_AUTH = 0x300, QS_AUTH_SIZE = 0x304,
    QS_AUTH_START = 0x308, QS_AUTH_IV = 0x310, QS_BYTECOUNT = 0x390,
    QS_CONFIG = 0x400, QH_AUTH_KEY = 0x3040,
    QS_P_CTRL = 0, QS_P_RESET = 4, QS_P_IRQ_STATUS = 0x10,
    QS_P_IRQ_CLEAR = 0x14, QS_P_IRQ_ENABLE = 0x18,
    QS_P_HEAD = 0x800, QS_P_EVENT = 0x818, QS_P_DESC = 0x81c,
    QS_P_FIFO = 0x820, QS_P_DESC_HIGH = 0x914,
};

typedef struct QsPipe {
    uint32_t control;
    uint32_t reset;
    uint32_t irq_enable;
    uint32_t irq_status;
    uint32_t descriptor;
    uint32_t fifo_bytes;
    uint32_t head;
    uint32_t tail;
} QsPipe;

typedef struct QsDescriptor {
    uint32_t address;
    uint16_t bytes;
    uint16_t flags;
} QsDescriptor;

struct QcomSm8250QceBamSha256State {
    SysBusDevice parent_obj;
    MemoryRegion mmio;
    qemu_irq irq;
    DeviceState *smmu;
    AddressSpace *dma_as;
    bool enabled_reference;
    bool hmac_reference;
    bool native_hash_reference;
    bool hmac_key_loaded;
    uint32_t hmac_key[QH_KEY_WORDS];
    uint32_t hmac_written;
    uint32_t reference_sid;
    uint32_t abi;
    uint32_t profile;
    uint32_t version;
    uint32_t ee_mask;
    uint32_t config;
    uint32_t status;
    uint32_t segment;
    uint32_t encr_config;
    uint32_t auth_config;
    uint32_t auth_bytes;
    uint32_t auth_start;
    uint32_t auth_iv[8];
    uint32_t byte_count[4];
    uint32_t programmed;
    /* QS01 execution fault: 1=DMA/admission, 2=descriptor, 3=hash backend. */
    uint32_t fault;
    uint64_t completed;
    QsPipe pipes[2];
};

static const uint32_t qs_initial_iv[8] = {
    0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
    0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
};

static bool qs_active(const QcomSm8250QceBamSha256State *s)
{
    return s->enabled_reference || s->hmac_reference || s->native_hash_reference;
}

static uint32_t qs_auth_config(const QcomSm8250QceBamSha256State *s)
{
    return s->hmac_reference ? QH_AUTH_CFG : QS_AUTH_CFG;
}

static bool qs_key_enabled(const QcomSm8250QceBamSha256State *s)
{
    return s->hmac_reference || s->native_hash_reference;
}

static bool qs_auth_valid(const QcomSm8250QceBamSha256State *s, uint32_t value)
{
    return s->native_hash_reference ?
        (value == QS_AUTH_CFG || value == QH_AUTH_CFG) :
        value == qs_auth_config(s);
}

static bool qs_request_hmac(const QcomSm8250QceBamSha256State *s)
{
    return s->hmac_reference ||
        (s->native_hash_reference && s->auth_config == QH_AUTH_CFG);
}

/*
 * Linux writes the normalized/padded 64-byte key as 16 big-endian words.
 * QH01/QN01 accept those words, not an arbitrary key length or a silicon slot.
 * No intermediate HMAC context is exposed or migrated.
 */
static bool qh_digest(QcomSm8250QceBamSha256State *s, const uint8_t *input,
                      uint8_t **digest, size_t *digest_bytes)
{
    uint8_t key[QH_KEY_WORDS * 4];
    QCryptoHmac *hmac;
    int result;

    for (unsigned i = 0; i < QH_KEY_WORDS; i++) {
        stl_be_p(key + i * 4, s->hmac_key[i]);
    }
    hmac = qcrypto_hmac_new(QCRYPTO_HASH_ALGO_SHA256, key, sizeof(key), NULL);
    if (!hmac) {
        return false;
    }
    result = qcrypto_hmac_bytes(hmac, input, s->segment,
                                digest, digest_bytes, NULL);
    qcrypto_hmac_free(hmac);
    return result == 0 && *digest_bytes == 32;
}

static bool qs_sid_valid(uint32_t sid)
{
    static const uint16_t entries[][2] = {
        {0x592, 0}, {0x598, 0}, {0x599, 0}, {0x59f, 0},
        {0x586, 0x11}, {0x596, 0x11},
    };

    if (sid >= 0x8000) {
        return false;
    }
    for (unsigned i = 0; i < ARRAY_SIZE(entries); i++) {
        if ((sid & ~entries[i][1]) ==
            (entries[i][0] & ~entries[i][1])) {
            return true;
        }
    }
    return false;
}

static uint32_t qs_sources(QcomSm8250QceBamSha256State *s)
{
    uint32_t result = 0;

    for (unsigned i = 0; i < 2; i++) {
        if (s->pipes[i].irq_status & s->pipes[i].irq_enable) {
            result |= 1u << (i + 4);
        }
    }
    return result;
}

static void qs_update_irq(QcomSm8250QceBamSha256State *s)
{
    qemu_set_irq(s->irq, qs_active(s) &&
                 (qs_sources(s) & s->ee_mask));
}

static MemTxResult qs_reject(hwaddr address, bool write)
{
    /* Deliberately no register value, key or payload bytes in diagnostics. */
    qemu_log_mask(LOG_GUEST_ERROR,
                  TYPE_QCOM_SM8250_QCE_BAM_SHA256
                  ": rejected %s +0x%" HWADDR_PRIx "\n",
                  write ? "write" : "read", address);
    return MEMTX_ERROR;
}

static bool qs_range(uint32_t address, size_t bytes)
{
    return bytes && (uint64_t)address + bytes <= (UINT64_C(1) << 32);
}

static bool qs_dma_read(QcomSm8250QceBamSha256State *s, uint32_t address,
                        void *data, size_t bytes)
{
    const MemTxAttrs attrs = {.memory = 1};

    return qs_range(address, bytes) &&
        arm_smmuv2_dma_translation_enabled(s->smmu, s->reference_sid) &&
        dma_memory_read(s->dma_as, address, data, bytes, attrs) == MEMTX_OK;
}

static bool qs_dma_write(QcomSm8250QceBamSha256State *s, uint32_t address,
                         const void *data, size_t bytes)
{
    const MemTxAttrs attrs = {.memory = 1};

    return qs_range(address, bytes) &&
        arm_smmuv2_dma_translation_enabled(s->smmu, s->reference_sid) &&
        dma_memory_write(s->dma_as, address, data, bytes, attrs) == MEMTX_OK;
}

/*
 * Observation only: the existing completed counter is not a transaction ID.
 * Reset/restore and failed attempts may reuse it. No payload/key/address is
 * logged, and legacy QS01/QH01/off profiles do not emit these QN01 events.
 */
static void qn_dma_observed(QcomSm8250QceBamSha256State *s,
                            const char *phase, unsigned ordinal,
                            unsigned bytes)
{
    if (s->native_hash_reference) {
        trace_qcom_sm8250_qce_native_dma(s->reference_sid, s->completed,
                                       phase, ordinal, bytes);
    }
}

static MemTxResult qs_fault(QcomSm8250QceBamSha256State *s, uint32_t fault,
                            const char *phase)
{
    s->fault = fault;
    s->status = fault == 1 ? QS_AXI_ERROR : QS_SW_ERROR;
    /*
     * No head advance, DONE or fabricated BAM completion IRQ on a fault.
     * Guest bytes already written before a later DMA fault are not rolled back.
     */
    if (s->native_hash_reference) {
        trace_qcom_sm8250_qce_native_terminal(
            s->reference_sid, s->completed, s->completed, phase, fault, false);
    }
    return MEMTX_ERROR;
}

static bool qs_fifo_valid(const QsPipe *p)
{
    return p->fifo_bytes >= 16 && p->fifo_bytes <= QS_FIFO_MAX &&
        !(p->fifo_bytes & 7) && !(p->descriptor & 7) &&
        qs_range(p->descriptor, p->fifo_bytes) &&
        !(p->head & 7) && !(p->tail & 7) &&
        p->head < p->fifo_bytes && p->tail < p->fifo_bytes;
}

/*
 * Returns zero on success; otherwise the explicit QS01 fault class.
 * All descriptors are snapshotted before any input/result buffer is accessed.
 */
static unsigned qs_descriptors(QcomSm8250QceBamSha256State *s, unsigned pipe,
                               QsDescriptor desc[QS_MAX_DESCS],
                               unsigned *count, uint32_t expected_bytes)
{
    QsPipe *p = &s->pipes[pipe];
    uint32_t offset = p->head, total = 0;
    unsigned n = 0;

    while (offset != p->tail) {
        uint8_t raw[8];
        uint32_t next = (offset + 8) % p->fifo_bytes;
        QsDescriptor *d;

        if (n == QS_MAX_DESCS) {
            return 2;
        }
        if (!qs_dma_read(s, p->descriptor + offset, raw, sizeof(raw))) {
            return 1;
        }
        qn_dma_observed(s, pipe ? "descriptor_output" : "descriptor_input",
                        n + 1, sizeof(raw));
        d = &desc[n++];
        d->address = ldl_le_p(raw);
        d->bytes = lduw_le_p(raw + 4);
        d->flags = lduw_le_p(raw + 6);
        if (!d->bytes || d->bytes > QS_FIFO_MAX ||
            !qs_range(d->address, d->bytes) ||
            d->bytes > expected_bytes - total ||
            (d->flags & ~(QS_DESC_INT | QS_DESC_EOT)) ||
            (next != p->tail && d->flags) ||
            (next == p->tail && !(d->flags & QS_DESC_EOT))) {
            return 2;
        }
        total += d->bytes;
        offset = next;
    }
    if (!n || total != expected_bytes) {
        return 2;
    }
    *count = n;
    return 0;
}

static MemTxResult qs_go(QcomSm8250QceBamSha256State *s)
{
    QsDescriptor in[QS_MAX_DESCS], out[QS_MAX_DESCS];
    unsigned ni, no, error;
    const char *descriptor_phase = "descriptor_input";
    uint32_t offset;
    uint8_t dump[QS_DUMP_BYTES] = {0};
    uint8_t *digest = dump;
    size_t digest_bytes = 32;
    g_autofree uint8_t *input = NULL;

    if (s->fault || s->status || s->completed == UINT64_MAX ||
        s->config != QS_CFG_LE || s->programmed != QS_PROGRAMMED ||
        !s->segment || s->segment > QS_MAX_BYTES ||
        s->auth_bytes != s->segment || s->encr_config || s->auth_start ||
        !qs_auth_valid(s, s->auth_config) ||
        (qs_request_hmac(s) && s->hmac_written != QH_KEY_WRITTEN) ||
        memcmp(s->auth_iv, qs_initial_iv, sizeof(qs_initial_iv))) {
        return qs_reject(QS_QCE + QS_GO, true);
    }
    for (unsigned i = 0; i < 4; i++) {
        if (s->byte_count[i]) {
            return qs_reject(QS_QCE + QS_GO, true);
        }
    }
    for (unsigned i = 0; i < 2; i++) {
        QsPipe *p = &s->pipes[i];

        if (p->reset || p->control != (i ? 0x2a : 0x22) ||
            p->irq_status || !qs_fifo_valid(p) || p->head == p->tail) {
            return qs_reject(QS_QCE + QS_GO, true);
        }
    }
    error = qs_descriptors(s, 0, in, &ni, s->segment);
    if (!error) {
        descriptor_phase = "descriptor_output";
        error = qs_descriptors(s, 1, out, &no, QS_DUMP_BYTES);
    }
    if (error) {
        return qs_fault(s, error, descriptor_phase);
    }
    input = g_malloc(s->segment);
    offset = 0;
    for (unsigned i = 0; i < ni; i++) {
        if (!qs_dma_read(s, in[i].address, input + offset, in[i].bytes)) {
            return qs_fault(s, 1, "input");
        }
        qn_dma_observed(s, "input", i + 1, in[i].bytes);
        offset += in[i].bytes;
    }
    if (qs_request_hmac(s)) {
        if (!qh_digest(s, input, &digest, &digest_bytes)) {
            return qs_fault(s, 3, "hash");
        }
    } else if (qcrypto_hash_bytes(QCRYPTO_HASH_ALGO_SHA256, input, s->segment,
                                  &digest, &digest_bytes, NULL) < 0 ||
               digest_bytes != 32) {
        return qs_fault(s, 3, "hash");
    }
    /*
     * Source-defined result fields; unused IV words and padding are QS01/QH01
     * zero policy, not a measured hardware dump. HMAC also chooses message-only
     * byte_count, without claiming an observed HMAC ipad/opad count.
     * Continuation and empty hardware requests are rejected.
     */
    stl_be_p(dump + 64, s->segment);
    stl_be_p(dump + 96, QS_DONE);
    offset = 0;
    for (unsigned i = 0; i < no; i++) {
        if (!qs_dma_write(s, out[i].address, dump + offset, out[i].bytes)) {
            return qs_fault(s, 1, "output");
        }
        qn_dma_observed(s, "output", i + 1, out[i].bytes);
        offset += out[i].bytes;
    }
    /* Synchronous functional completion: no claimed hardware latency. */
    s->status = QS_DONE;
    s->completed++;
    for (unsigned i = 0; i < 2; i++) {
        QsPipe *p = &s->pipes[i];
        uint16_t flags = i ? out[no - 1].flags : in[ni - 1].flags;

        p->head = p->tail;
        p->irq_status |= (flags & QS_DESC_EOT ? 0x20 : 0) |
                         (flags & QS_DESC_INT ? 1 : 0);
    }
    qs_update_irq(s);
    if (s->native_hash_reference) {
        trace_qcom_sm8250_qce_native_terminal(
            s->reference_sid, s->completed - 1, s->completed, "commit", 0, true);
    }
    return MEMTX_OK;
}

static bool qs_pipe_offset(hwaddr offset, unsigned *index, unsigned *reg)
{
    if (offset < 0x17000 || offset >= 0x19000) {
        return false;
    }
    *index = (offset - 0x17000) / 0x1000;
    *reg = offset & 0xfff;
    return true;
}

static MemTxResult qs_read(void *opaque, hwaddr offset, uint64_t *value,
                           unsigned size, MemTxAttrs attrs)
{
    QcomSm8250QceBamSha256State *s = opaque;
    unsigned index, reg;

    *value = 0;
    if (!qs_active(s) || size != 4 || (offset & 3)) {
        return qs_reject(offset, false);
    }
    if (qs_pipe_offset(offset, &index, &reg)) {
        QsPipe *p = &s->pipes[index];

        switch (reg) {
        case QS_P_CTRL: *value = p->control; break;
        case QS_P_RESET: *value = p->reset; break;
        case QS_P_IRQ_STATUS: *value = p->irq_status; break;
        case QS_P_IRQ_ENABLE: *value = p->irq_enable; break;
        case QS_P_HEAD: *value = p->head; break;
        case QS_P_EVENT: *value = p->tail; break;
        case QS_P_DESC: *value = p->descriptor; break;
        case QS_P_FIFO: *value = p->fifo_bytes; break;
        case QS_P_DESC_HIGH: break;
        default: return qs_reject(offset, false);
        }
        return MEMTX_OK;
    }
    switch (offset) {
    case 0x1000: *value = 0x203; return MEMTX_OK; /* virtual BAM revision */
    case 0x1008: *value = 0x4008; return MEMTX_OK;
    case 0x3000: *value = qs_sources(s) & s->ee_mask; return MEMTX_OK;
    case 0x3004: *value = s->ee_mask; return MEMTX_OK;
    case 0x3008: *value = qs_sources(s); return MEMTX_OK;
    default: break;
    }
    if (offset < QS_QCE || offset >= QS_QCE + 0x6000) {
        return qs_reject(offset, false);
    }
    reg = offset - QS_QCE;
    switch (reg) {
    case 0: *value = s->version; break;
    case QS_STATUS: *value = s->status; break;
    case QS_STATUS2: break;
    case QS_ENGINES: *value = 1u << 4; break; /* SHA, no SHA512/cipher */
    case QS_SEGMENT: *value = s->segment; break;
    case QS_ENCR_CFG: *value = s->encr_config; break;
    case QS_AUTH: *value = s->auth_config; break;
    case QS_AUTH_SIZE: *value = s->auth_bytes; break;
    case QS_AUTH_START: *value = s->auth_start; break;
    case QS_CONFIG: *value = s->config; break;
    default:
        if (reg >= QS_AUTH_IV && reg < QS_AUTH_IV + 32) {
            *value = s->auth_iv[(reg - QS_AUTH_IV) / 4];
        } else if (reg >= QS_BYTECOUNT && reg < QS_BYTECOUNT + 16) {
            *value = s->byte_count[(reg - QS_BYTECOUNT) / 4];
        } else {
            return qs_reject(offset, false);
        }
    }
    return MEMTX_OK;
}

static MemTxResult qs_pipe_write(QcomSm8250QceBamSha256State *s,
                                 unsigned index, unsigned reg, uint32_t value)
{
    QsPipe *p = &s->pipes[index];
    uint32_t full = index ? 0x2a : 0x22;
    hwaddr address = 0x17000 + index * 0x1000 + reg;

    if (reg == QS_P_RESET) {
        if (value > 1) {
            return qs_reject(address, true);
        }
        if (value) {
            memset(p, 0, sizeof(*p));
        }
        p->reset = value;
        qs_update_irq(s);
        return MEMTX_OK;
    }
    if (reg == QS_P_IRQ_CLEAR) {
        if (value & ~QS_IRQ_BITS) {
            return qs_reject(address, true);
        }
        p->irq_status &= ~value;
        qs_update_irq(s);
        return MEMTX_OK;
    }
    if (p->reset || s->fault) {
        return qs_reject(address, true);
    }
    switch (reg) {
    case QS_P_CTRL:
        if (value != 0 && value != full && value != (full & ~2u)) {
            return qs_reject(address, true);
        }
        if ((value & 2) && !qs_fifo_valid(p)) {
            return qs_reject(address, true);
        }
        p->control = value;
        return MEMTX_OK;
    case QS_P_IRQ_ENABLE:
        if (value & ~QS_IRQ_BITS) {
            return qs_reject(address, true);
        }
        p->irq_enable = value;
        qs_update_irq(s);
        return MEMTX_OK;
    case QS_P_EVENT:
        if (p->control != full || !qs_fifo_valid(p) ||
            (value & 7) || value >= p->fifo_bytes) {
            return qs_reject(address, true);
        }
        /*
         * One published batch per pipe in QS01. Identical writes are harmless;
         * replacing an unconsumed tail would discard work, so reject it.
         */
        if (p->tail != p->head && value != p->tail) {
            return qs_reject(address, true);
        }
        p->tail = value;
        return MEMTX_OK;
    case QS_P_DESC:
        if ((p->control & 2) || (value & 7) ||
            (p->fifo_bytes && !qs_range(value, p->fifo_bytes))) {
            return qs_reject(address, true);
        }
        p->descriptor = value;
        return MEMTX_OK;
    case QS_P_FIFO:
        if ((p->control & 2) || value < 16 || value > QS_FIFO_MAX ||
            (value & 7) || !qs_range(p->descriptor, value) ||
            p->head || p->tail) {
            return qs_reject(address, true);
        }
        p->fifo_bytes = value;
        return MEMTX_OK;
    case QS_P_DESC_HIGH:
        if (value || (p->control & 2)) {
            return qs_reject(address, true);
        }
        return MEMTX_OK; /* explicitly supported 32-bit descriptor address */
    default:
        return qs_reject(address, true);
    }
}

static MemTxResult qs_write(void *opaque, hwaddr offset, uint64_t data,
                            unsigned size, MemTxAttrs attrs)
{
    QcomSm8250QceBamSha256State *s = opaque;
    uint32_t value = data;
    unsigned index, reg, bit;

    if (!qs_active(s) || size != 4 || (offset & 3)) {
        return qs_reject(offset, true);
    }
    if (qs_pipe_offset(offset, &index, &reg)) {
        return qs_pipe_write(s, index, reg, value);
    }
    if (offset == 0x3004) {
        if (value & ~QS_EE_BITS) {
            return qs_reject(offset, true);
        }
        s->ee_mask = value;
        qs_update_irq(s);
        return MEMTX_OK;
    }
    if (offset < QS_QCE || offset >= QS_QCE + 0x6000 || s->fault) {
        return qs_reject(offset, true);
    }
    reg = offset - QS_QCE;
    if (reg == QS_STATUS) {
        if (value) {
            return qs_reject(offset, true);
        }
        s->status = 0;
        s->programmed = 0;
        s->hmac_written = 0;
        return MEMTX_OK;
    }
    if (reg == QS_CONFIG) {
        if (value != QS_CFG_BE && value != QS_CFG_LE) {
            return qs_reject(offset, true);
        }
        if (s->status) {
            return qs_reject(offset, true);
        }
        s->config = value;
        if (value == QS_CFG_BE) {
            s->programmed = 0;
            s->hmac_written = 0;
        }
        return MEMTX_OK;
    }
    if (reg == QS_GO) {
        return value == 5 ? qs_go(s) : qs_reject(offset, true);
    }
    if (s->config != QS_CFG_BE || s->status) {
        return qs_reject(offset, true);
    }
    if (qs_key_enabled(s) && reg >= QH_AUTH_KEY &&
        reg < QH_AUTH_KEY + QH_KEY_WORDS * 4) {
        index = (reg - QH_AUTH_KEY) / 4;
        s->hmac_key[index] = value;
        s->hmac_written |= 1u << index;
        return MEMTX_OK;
    }
    switch (reg) {
    case QS_SEGMENT:
        if (!value || value > QS_MAX_BYTES) {
            return qs_reject(offset, true);
        }
        s->segment = value;
        bit = 0;
        break;
    case QS_ENCR_CFG:
        if (value) {
            return qs_reject(offset, true);
        }
        s->encr_config = value;
        bit = 1;
        break;
    case QS_AUTH:
        if (!qs_auth_valid(s, value)) {
            return qs_reject(offset, true);
        }
        s->auth_config = value;
        bit = 2;
        break;
    case QS_AUTH_SIZE:
        if (!value || value > QS_MAX_BYTES) {
            return qs_reject(offset, true);
        }
        s->auth_bytes = value;
        bit = 3;
        break;
    case QS_AUTH_START:
        if (value) {
            return qs_reject(offset, true);
        }
        s->auth_start = value;
        bit = 4;
        break;
    default:
        if (reg >= QS_AUTH_IV && reg < QS_AUTH_IV + 32) {
            index = (reg - QS_AUTH_IV) / 4;
            if (value != qs_initial_iv[index]) {
                return qs_reject(offset, true);
            }
            s->auth_iv[index] = value;
            bit = index + 5;
        } else if (reg >= QS_BYTECOUNT && reg < QS_BYTECOUNT + 16) {
            index = (reg - QS_BYTECOUNT) / 4;
            if (value) {
                return qs_reject(offset, true);
            }
            s->byte_count[index] = 0;
            bit = index + 13;
        } else {
            return qs_reject(offset, true);
        }
    }
    s->programmed |= 1u << bit;
    return MEMTX_OK;
}

static const MemoryRegionOps qs_ops = {
    .read_with_attrs = qs_read,
    .write_with_attrs = qs_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    /* Preserve a bus access so the callback rejects width/alignment atomically. */
    .valid = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
    .impl = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
};

static void qs_reset_hold(Object *obj, ResetType type)
{
    QcomSm8250QceBamSha256State *s = QCOM_SM8250_QCE_BAM_SHA256(obj);

    s->ee_mask = s->config = s->status = s->segment = 0;
    s->encr_config = s->auth_config = s->auth_bytes = s->auth_start = 0;
    s->programmed = s->fault = 0;
    s->completed = 0;
    memset(s->auth_iv, 0, sizeof(s->auth_iv));
    memset(s->byte_count, 0, sizeof(s->byte_count));
    memset(s->pipes, 0, sizeof(s->pipes));
    memset(s->hmac_key, 0, sizeof(s->hmac_key));
    s->hmac_written = 0;
    s->hmac_key_loaded = false;
    qs_update_irq(s);
}

static int qs_pre_load(void *opaque)
{
    QcomSm8250QceBamSha256State *s = opaque;

    memset(s->hmac_key, 0, sizeof(s->hmac_key));
    s->hmac_written = 0;
    s->hmac_key_loaded = false;
    return 0;
}

static bool qh_key_needed(void *opaque)
{
    return qs_key_enabled(QCOM_SM8250_QCE_BAM_SHA256(opaque));
}

static int qh_key_post_load(void *opaque, int version_id)
{
    QcomSm8250QceBamSha256State *s = opaque;

    if (!qs_key_enabled(s) || s->hmac_key_loaded ||
        (s->hmac_written & ~QH_KEY_WRITTEN)) {
        error_report(TYPE_QCOM_SM8250_QCE_BAM_SHA256
                     ": unexpected or invalid %s key subsection",
                     s->native_hash_reference ? "QN01" : "QH01");
        return -EINVAL;
    }
    s->hmac_key_loaded = true;
    return 0;
}

static int qs_post_load(void *opaque, int version_id)
{
    QcomSm8250QceBamSha256State *s = opaque;
    bool valid = !(s->ee_mask & ~QS_EE_BITS) &&
        (s->config == 0 || s->config == QS_CFG_BE || s->config == QS_CFG_LE) &&
        !(s->programmed & ~QS_PROGRAMMED) &&
        s->segment <= QS_MAX_BYTES && s->auth_bytes <= QS_MAX_BYTES &&
        !s->encr_config && !s->auth_start &&
        (!s->auth_config || qs_auth_valid(s, s->auth_config)) &&
        s->fault <= 3 &&
        (s->fault ? s->status == (s->fault == 1 ? QS_AXI_ERROR : QS_SW_ERROR) :
                    (s->status == 0 || s->status == QS_DONE));

    if (qs_key_enabled(s) != s->hmac_key_loaded) {
        error_report(TYPE_QCOM_SM8250_QCE_BAM_SHA256
                     ": missing or unexpected migrated %s key subsection",
                     s->native_hash_reference ? "QN01" : "QH01");
        return -EINVAL;
    }
    if (qs_request_hmac(s) && s->status == QS_DONE) {
        valid &= s->hmac_written == QH_KEY_WRITTEN &&
            s->programmed == QS_PROGRAMMED && s->auth_config == QH_AUTH_CFG;
    }
    for (unsigned i = 0; i < 8; i++) {
        valid &= !s->auth_iv[i] || s->auth_iv[i] == qs_initial_iv[i];
        valid &= !(s->programmed & (1u << (i + 5))) ||
                 s->auth_iv[i] == qs_initial_iv[i];
    }
    for (unsigned i = 0; i < 4; i++) {
        valid &= s->byte_count[i] == 0;
    }
    for (unsigned i = 0; i < 2; i++) {
        const QsPipe *p = &s->pipes[i];
        uint32_t full = i ? 0x2a : 0x22;

        valid &= p->reset <= 1 && !(p->irq_enable & ~QS_IRQ_BITS) &&
            !(p->irq_status & ~UINT32_C(0x21)) &&
            (p->control == 0 || p->control == full ||
             p->control == (full & ~2u)) && !(p->descriptor & 7);
        if (p->fifo_bytes) {
            valid &= qs_fifo_valid(p);
        } else {
            valid &= !p->head && !p->tail && !(p->control & 2);
        }
        if (p->reset) {
            valid &= !p->control && !p->irq_enable && !p->irq_status &&
                !p->descriptor && !p->fifo_bytes && !p->head && !p->tail;
        }
    }
    if (s->status == QS_DONE) {
        valid &= s->completed != 0;
        if (s->native_hash_reference) {
            valid &= s->programmed == QS_PROGRAMMED &&
                qs_auth_valid(s, s->auth_config);
        }
    }
    if (!qs_active(s)) {
        valid &= !s->ee_mask && !s->config && !s->status && !s->segment &&
            !s->encr_config && !s->auth_config && !s->auth_bytes &&
            !s->auth_start && !s->programmed && !s->fault && !s->completed;
        for (unsigned i = 0; i < 8; i++) {
            valid &= !s->auth_iv[i];
        }
        for (unsigned i = 0; i < 2; i++) {
            const QsPipe *p = &s->pipes[i];
            valid &= !p->control && !p->reset && !p->irq_enable &&
                !p->irq_status && !p->descriptor && !p->fifo_bytes &&
                !p->head && !p->tail;
        }
    }
    if (!valid) {
        error_report(TYPE_QCOM_SM8250_QCE_BAM_SHA256
                     ": invalid migrated %s state",
                     s->native_hash_reference ? "QN01" :
                     (s->hmac_reference ? "QH01" : "QS01"));
        return -EINVAL;
    }
    /* Loading state does not consume a descriptor or write guest memory. */
    qs_update_irq(s);
    return 0;
}

static const VMStateDescription vmstate_qs_pipe = {
    .name = TYPE_QCOM_SM8250_QCE_BAM_SHA256 "/pipe",
    .version_id = 1,
    .minimum_version_id = 1,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32(control, QsPipe),
        VMSTATE_UINT32(reset, QsPipe),
        VMSTATE_UINT32(irq_enable, QsPipe),
        VMSTATE_UINT32(irq_status, QsPipe),
        VMSTATE_UINT32(descriptor, QsPipe),
        VMSTATE_UINT32(fifo_bytes, QsPipe),
        VMSTATE_UINT32(head, QsPipe),
        VMSTATE_UINT32(tail, QsPipe),
        VMSTATE_END_OF_LIST()
    },
};

/* QS01/off emit no subsection; QH01 retains its exact v1 fields and values.
 * QN01 carries the same explicit key shape under its distinct profile value.
 */
static const VMStateDescription vmstate_qh_key = {
    .name = TYPE_QCOM_SM8250_QCE_BAM_SHA256 "/hmac-key",
    .version_id = 1,
    .minimum_version_id = 1,
    .needed = qh_key_needed,
    .post_load = qh_key_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(profile, QcomSm8250QceBamSha256State),
        VMSTATE_UINT32(hmac_written, QcomSm8250QceBamSha256State),
        VMSTATE_UINT32_ARRAY(hmac_key, QcomSm8250QceBamSha256State,
                             QH_KEY_WORDS),
        VMSTATE_END_OF_LIST()
    },
};

static const VMStateDescription vmstate_qs = {
    .name = TYPE_QCOM_SM8250_QCE_BAM_SHA256,
    .version_id = 1,
    .minimum_version_id = 1,
    .pre_load = qs_pre_load,
    .post_load = qs_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_EQUAL(abi, QcomSm8250QceBamSha256State),
        VMSTATE_UINT32_EQUAL(profile, QcomSm8250QceBamSha256State),
        VMSTATE_UINT32_EQUAL(reference_sid, QcomSm8250QceBamSha256State),
        VMSTATE_UINT32_EQUAL(version, QcomSm8250QceBamSha256State),
        VMSTATE_UINT32(ee_mask, QcomSm8250QceBamSha256State),
        VMSTATE_UINT32(config, QcomSm8250QceBamSha256State),
        VMSTATE_UINT32(status, QcomSm8250QceBamSha256State),
        VMSTATE_UINT32(segment, QcomSm8250QceBamSha256State),
        VMSTATE_UINT32(encr_config, QcomSm8250QceBamSha256State),
        VMSTATE_UINT32(auth_config, QcomSm8250QceBamSha256State),
        VMSTATE_UINT32(auth_bytes, QcomSm8250QceBamSha256State),
        VMSTATE_UINT32(auth_start, QcomSm8250QceBamSha256State),
        VMSTATE_UINT32_ARRAY(auth_iv, QcomSm8250QceBamSha256State, 8),
        VMSTATE_UINT32_ARRAY(byte_count, QcomSm8250QceBamSha256State, 4),
        VMSTATE_UINT32(programmed, QcomSm8250QceBamSha256State),
        VMSTATE_UINT32(fault, QcomSm8250QceBamSha256State),
        VMSTATE_UINT64(completed, QcomSm8250QceBamSha256State),
        VMSTATE_STRUCT_ARRAY(pipes, QcomSm8250QceBamSha256State, 2, 1,
                             vmstate_qs_pipe, QsPipe),
        VMSTATE_END_OF_LIST()
    },
    .subsections = (const VMStateDescription * const []) {
        &vmstate_qh_key,
        NULL
    },
};

static char *qs_snapshot(Object *obj, Error **errp)
{
    QcomSm8250QceBamSha256State *s = QCOM_SM8250_QCE_BAM_SHA256(obj);
    GString *out = g_string_new(NULL);
    const uint32_t fields[] = {
        s->abi, s->profile, s->reference_sid, s->version,
        s->ee_mask, s->config, s->status, s->segment, s->encr_config,
        s->auth_config, s->auth_bytes, s->auth_start, s->programmed, s->fault,
        !!(qs_sources(s) & s->ee_mask),
    };

    for (unsigned i = 0; i < ARRAY_SIZE(fields); i++) {
        g_string_append_printf(out, "%08x:", fields[i]);
    }
    for (unsigned i = 0; i < 8; i++) {
        g_string_append_printf(out, "%08x:", s->auth_iv[i]);
    }
    for (unsigned i = 0; i < 4; i++) {
        g_string_append_printf(out, "%08x:", s->byte_count[i]);
    }
    for (unsigned i = 0; i < 2; i++) {
        const QsPipe *p = &s->pipes[i];
        g_string_append_printf(out, "%08x:%08x:%08x:%08x:%08x:%08x:%08x:%08x:",
            p->control, p->reset, p->irq_enable, p->irq_status,
            p->descriptor, p->fifo_bytes, p->head, p->tail);
    }
    if (qs_key_enabled(s)) {
        g_string_append_printf(out, "%08x:", s->hmac_written);
        for (unsigned i = 0; i < QH_KEY_WORDS; i++) {
            g_string_append_printf(out, "%08x:", s->hmac_key[i]);
        }
    }
    g_string_append_printf(out, "%016" PRIx64, s->completed);
    return g_string_free(out, false);
}

static void qs_realize(DeviceState *dev, Error **errp)
{
    QcomSm8250QceBamSha256State *s = QCOM_SM8250_QCE_BAM_SHA256(dev);

    if (s->native_hash_reference &&
        (s->enabled_reference || s->hmac_reference)) {
        error_setg(errp, TYPE_QCOM_SM8250_QCE_BAM_SHA256
                   ": QN01 and QS01/QH01 are mutually exclusive");
        return;
    }
    if (s->enabled_reference && s->hmac_reference) {
        error_setg(errp, TYPE_QCOM_SM8250_QCE_BAM_SHA256
                   ": QS01 and QH01 are mutually exclusive");
        return;
    }
    s->abi = QS_ABI;
    s->profile = s->native_hash_reference ? QN_PROFILE :
                 (s->hmac_reference ? QH_PROFILE :
                  (s->enabled_reference ? QS_ABI : 0));
    s->version = QS_VERSION;
    if (qs_active(s)) {
        if (!s->native_hash_reference && !qtest_enabled()) {
            error_setg(errp, TYPE_QCOM_SM8250_QCE_BAM_SHA256
                       " is QTest-only; normal guest execution is unsupported");
            return;
        }
        if (!qs_sid_valid(s->reference_sid)) {
            error_setg(errp, TYPE_QCOM_SM8250_QCE_BAM_SHA256
                       " requires an explicit reference-sid from the DT set");
            return;
        }
        if (!s->smmu || !qcrypto_hash_supports(QCRYPTO_HASH_ALGO_SHA256)) {
            error_setg(errp, TYPE_QCOM_SM8250_QCE_BAM_SHA256
                       " requires the apps SMMU and a SHA256 implementation");
            return;
        }
        if (qs_key_enabled(s) &&
            !qcrypto_hmac_supports(QCRYPTO_HASH_ALGO_SHA256)) {
            error_setg(errp, TYPE_QCOM_SM8250_QCE_BAM_SHA256
                       " %s requires an HMAC-SHA256 implementation",
                       s->native_hash_reference ? "QN01" : "QH01");
            return;
        }
        s->dma_as = arm_smmuv2_get_dma_as(s->smmu, s->reference_sid);
    } else if (s->reference_sid != UINT32_MAX) {
        error_setg(errp, TYPE_QCOM_SM8250_QCE_BAM_SHA256
                   " reference-sid requires enabled-reference");
        return;
    }
    memory_region_set_enabled(&s->mmio, qs_active(s));
}

static void qs_init(Object *obj)
{
    QcomSm8250QceBamSha256State *s = QCOM_SM8250_QCE_BAM_SHA256(obj);

    memory_region_init_io(&s->mmio, obj, &qs_ops, s,
                          TYPE_QCOM_SM8250_QCE_BAM_SHA256,
                          QCOM_SM8250_QCE_BAM_SIZE);
    memory_region_set_enabled(&s->mmio, false);
    sysbus_init_mmio(SYS_BUS_DEVICE(obj), &s->mmio);
    sysbus_init_irq(SYS_BUS_DEVICE(obj), &s->irq);
}

static const Property qs_properties[] = {
    DEFINE_PROP_BOOL("enabled-reference", QcomSm8250QceBamSha256State,
                     enabled_reference, false),
    DEFINE_PROP_BOOL("hmac-reference", QcomSm8250QceBamSha256State,
                     hmac_reference, false),
    DEFINE_PROP_BOOL("native-hash-reference", QcomSm8250QceBamSha256State,
                     native_hash_reference, false),
    DEFINE_PROP_UINT32("reference-sid", QcomSm8250QceBamSha256State,
                       reference_sid, UINT32_MAX),
    DEFINE_PROP_LINK("smmu", QcomSm8250QceBamSha256State, smmu,
                     TYPE_ARM_SMMUV2, DeviceState *),
};

static void qs_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);
    ResettableClass *rc = RESETTABLE_CLASS(oc);

    dc->desc = "QCE/BAM QS01/QH01 QTest or bounded QN01 native-hash reference";
    dc->realize = qs_realize;
    dc->vmsd = &vmstate_qs;
    device_class_set_props(dc, qs_properties);
    rc->phases.hold = qs_reset_hold;
    object_class_property_add_str(oc, "reference-state", qs_snapshot, NULL);
}

static const TypeInfo qs_type_info = {
    .name = TYPE_QCOM_SM8250_QCE_BAM_SHA256,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(QcomSm8250QceBamSha256State),
    .instance_init = qs_init,
    .class_init = qs_class_init,
};

static void qs_register_types(void)
{
    type_register_static(&qs_type_info);
}
type_init(qs_register_types)
