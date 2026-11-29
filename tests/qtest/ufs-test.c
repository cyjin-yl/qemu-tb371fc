/*
 * QTest testcase for UFS
 *
 * Copyright (c) 2023 Samsung Electronics Co., Ltd. All rights reserved.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qemu/module.h"
#include "qapi/error.h"
#include "libqtest.h"
#include "libqos/qgraph.h"
#include "libqos/pci.h"
#include "crypto/cipher.h"
#include "scsi/constants.h"
#include "block/ufs.h"
#include "qemu/bitmap.h"
#include "qemu/bswap.h"
#include "qemu/timer.h"

#define DWORD_BYTE 4
/* Test images sizes in Bytes */
#define TEST_IMAGE_SIZE (64 * 1024 * 1024)
/* Timeout for various operations, in seconds. */
#define TIMEOUT_SECONDS 10
/* Maximum PRD entry count */
#define MAX_PRD_ENTRY_COUNT 80
#define PRD_ENTRY_DATA_SIZE 4096
/* Constants to build upiu */
#define UTP_COMMAND_DESCRIPTOR_SIZE 4096
#define UTP_RESPONSE_UPIU_OFFSET 1024
#define UTP_PRDT_UPIU_OFFSET 2048
#define UTRD_TEST_SLOT 0
#define UFS_MAX_CMD_DESC 40
#define UFS_TEST_INQUIRY_LEN 36
#define UFS_TEST_MAX_LUS 32
#define UFS_TEST_MAX_ACTIVE_CRYPTO_REQUESTS 32
/* Constants for MCQ */
#define TEST_QID 0
#define QUEUE_SIZE 32
#define UFS_MCQ_MAX_QNUM 32
#define ACPI_PCIHP_ADDR 0xae00
#define PCI_EJ_BASE 0x0008

typedef struct QUfs QUfs;

struct QUfs {
    QOSGraphObject obj;
    QPCIDevice dev;
    QPCIBar bar;

    DECLARE_BITMAP(cmd_desc_bitmap, UFS_MAX_CMD_DESC);
    uint64_t cmd_desc_addr;
    uint64_t data_buffer_addr;

    bool enabled;
    bool support_mcq;

    /* for legacy doorbell mode */
    uint64_t utrlba;

    /* for mcq mode */
    uint32_t maxq;
    uint64_t sqlba[UFS_MCQ_MAX_QNUM];
    uint64_t cqlba[UFS_MCQ_MAX_QNUM];
    uint64_t sqdao[UFS_MCQ_MAX_QNUM];
    uint64_t cqdao[UFS_MCQ_MAX_QNUM];
};

typedef struct UfsRegTestData {
    bool mcq;
    bool crypto;
    const char *backing_path;
} UfsRegTestData;

typedef struct UfsScsiTestOptions {
    bool crypto_enable;
    bool *response_untouched;
    uint8_t command_type;
    uint8_t cci;
    uint8_t trans_type;
    uint8_t upiu_flags;
    uint32_t data_direction;
    uint32_t expected_data_len;
    uint32_t prdt_data_len;
    uint64_t dun;
    bool invalid_prdt_dma;
    bool override_prd_size;
    uint32_t prd_size;
    bool override_prdt_length;
    uint16_t prdt_length;
    bool override_prdt_offset;
    uint16_t prdt_offset;
    const uint32_t *prd_lengths;
    uint16_t prd_lengths_count;
    uint16_t upiu_data_segment_length;
    uint32_t utrd_dword0_xor;
} UfsScsiTestOptions;

typedef struct UfsCryptoIoCase {
    uint8_t sdus;
    uint32_t key_seed;
    uint32_t lba;
    uint64_t dun;
} UfsCryptoIoCase;

typedef struct UfsAsyncScsiRequest {
    UtpTransferReqDesc utrd;
    int cmd_desc_slot;
    uint8_t request_slot;
    uint8_t qid;
    uint64_t rsp_upiu_addr;
    uint64_t data_addr;
    uint8_t *data_out;
    size_t data_len;
    bool submitted;
} UfsAsyncScsiRequest;

static inline uint32_t ufs_rreg(QUfs *ufs, size_t offset)
{
    return qpci_io_readl(&ufs->dev, ufs->bar, offset);
}

static inline void ufs_wreg(QUfs *ufs, size_t offset, uint32_t value)
{
    qpci_io_writel(&ufs->dev, ufs->bar, offset, value);
}

static uint32_t ufs_crypto_active_requests(QUfs *ufs)
{
    QDict *response = qtest_qmp(
        ufs->dev.bus->qts,
        "{ 'execute': 'qom-get', 'arguments': {"
        " 'path': '/machine/peripheral/ufs0',"
        " 'property': 'x-crypto-active-requests' } }");
    uint32_t active;

    g_assert_false(qdict_haskey(response, "error"));
    active = qdict_get_int(response, "return");
    qobject_unref(response);
    return active;
}

static uint64_t ufs_crypto_cfg_offset(unsigned slot, unsigned dword)
{
    g_assert_cmpuint(slot, <, UFS_CRYPTO_NUM_SLOTS);
    g_assert_cmpuint(dword, <, UFS_CRYPTO_CONFIG_DWORD_COUNT);

    return UFS_CRYPTO_CONFIG_BASE +
           slot * UFS_CRYPTO_CONFIG_ENTRY_SIZE + dword * sizeof(uint32_t);
}

static uint32_t ufs_crypto_cfg_read(QUfs *ufs, unsigned slot,
                                    unsigned dword)
{
    return ufs_rreg(ufs, ufs_crypto_cfg_offset(slot, dword));
}

static void ufs_crypto_cfg_write(QUfs *ufs, unsigned slot, unsigned dword,
                                 uint32_t value)
{
    ufs_wreg(ufs, ufs_crypto_cfg_offset(slot, dword), value);
}

static uint32_t ufs_crypto_cfg_dword16(uint8_t data_unit_size,
                                       uint8_t capability,
                                       uint8_t reserved,
                                       uint8_t config_enable)
{
    return (data_unit_size | capability << 8 | reserved << 16 |
            (uint32_t)config_enable << 24);
}

static uint32_t ufs_crypto_sdus_bytes(uint8_t sdus)
{
    switch (sdus) {
    case UFS_CRYPTO_SDUS_512:
        return 512;
    case UFS_CRYPTO_SDUS_4096:
        return 4096;
    default:
        g_assert_not_reached();
    }
}

static bool ufs_crypto_cfg_is_enabled(QUfs *ufs, unsigned slot)
{
    uint32_t dword16 = ufs_crypto_cfg_read(
        ufs, slot, UFS_CRYPTO_CONFIG_DWORD_INDEX);

    return (dword16 >> 24) & UFS_CRYPTO_CONFIGURATION_ENABLE;
}

static void ufs_crypto_program_slot(QUfs *ufs, unsigned slot,
                                    uint8_t data_unit_size,
                                    uint8_t capability, uint32_t key_seed)
{
    uint32_t dword16 = ufs_crypto_cfg_dword16(
        data_unit_size, capability, 0, UFS_CRYPTO_CONFIGURATION_ENABLE);

    ufs_crypto_cfg_write(ufs, slot, UFS_CRYPTO_CONFIG_DWORD_INDEX, 0);
    for (unsigned i = 0; i < UFS_CRYPTO_KEY_DWORD_COUNT; i++) {
        ufs_crypto_cfg_write(ufs, slot, i, key_seed + i);
    }
    ufs_crypto_cfg_write(ufs, slot, UFS_CRYPTO_VENDOR_DWORD_INDEX, 0);
    ufs_crypto_cfg_write(ufs, slot, UFS_CRYPTO_CONFIG_DWORD_INDEX, dword16);
}

static void ufs_crypto_evict_slot(QUfs *ufs, unsigned slot)
{
    ufs_crypto_cfg_write(ufs, slot, UFS_CRYPTO_CONFIG_DWORD_INDEX, 0);
    for (unsigned i = 0; i < UFS_CRYPTO_CONFIG_DWORD_COUNT; i++) {
        if (i != UFS_CRYPTO_CONFIG_DWORD_INDEX) {
            ufs_crypto_cfg_write(ufs, slot, i, 0);
        }
    }
}

/*
 * Calculate ciphertext without using the UFS request transform helper.  This
 * mirrors what an independent guest or host tool does: reconstruct the raw
 * key programmed through MMIO and reset XTS for every data unit.
 */
static void ufs_crypto_calculate_expected(uint32_t key_seed,
                                          uint32_t data_unit_size,
                                          uint64_t dun,
                                          const uint8_t *plaintext,
                                          uint8_t *ciphertext, size_t len)
{
    uint8_t key[UFS_CRYPTO_KEY_SIZE];
    uint8_t iv[16] = { 0 };
    QCryptoCipher *cipher;

    g_assert_cmpuint(len % data_unit_size, ==, 0);
    for (unsigned i = 0; i < UFS_CRYPTO_KEY_DWORD_COUNT; i++) {
        stl_le_p(key + i * sizeof(uint32_t), key_seed + i);
    }

    cipher = qcrypto_cipher_new(QCRYPTO_CIPHER_ALGO_AES_256,
                                QCRYPTO_CIPHER_MODE_XTS,
                                key, sizeof(key), &error_abort);
    g_assert_nonnull(cipher);

    for (size_t offset = 0; offset < len; offset += data_unit_size) {
        memset(iv, 0, sizeof(iv));
        stq_le_p(iv, dun++);
        g_assert_cmpint(qcrypto_cipher_setiv(cipher, iv, sizeof(iv),
                                             &error_abort), ==, 0);
        g_assert_cmpint(qcrypto_cipher_encrypt(cipher, plaintext + offset,
                                               ciphertext + offset,
                                               data_unit_size,
                                               &error_abort), ==, 0);
    }

    qcrypto_cipher_free(cipher);
    memset(key, 0, sizeof(key));
    memset(iv, 0, sizeof(iv));
}

static void ufs_crypto_assert_slots_cleared(QUfs *ufs)
{
    for (unsigned slot = 0; slot < UFS_CRYPTO_NUM_SLOTS; slot++) {
        for (unsigned dword = 0;
             dword < UFS_CRYPTO_CONFIG_DWORD_COUNT; dword++) {
            g_assert_cmphex(ufs_crypto_cfg_read(ufs, slot, dword), ==, 0);
        }
    }
}

static int alloc_cmd_desc_slot(QUfs *ufs)
{
    int slot = find_first_zero_bit(ufs->cmd_desc_bitmap, UFS_MAX_CMD_DESC);
    if (slot == UFS_MAX_CMD_DESC) {
        g_assert_not_reached();
    }
    set_bit(slot, ufs->cmd_desc_bitmap);
    return slot;
}

static void release_cmd_desc_slot(QUfs *ufs, int slot)
{
    if (!test_bit(slot, ufs->cmd_desc_bitmap)) {
        g_assert_not_reached();
    }
    clear_bit(slot, ufs->cmd_desc_bitmap);
}

static void ufs_wait_for_irq(QUfs *ufs)
{
    uint64_t end_time;
    uint32_t is;
    /* Wait for device to reset as the linux driver does. */
    end_time = g_get_monotonic_time() + TIMEOUT_SECONDS * G_TIME_SPAN_SECOND;
    do {
        qtest_clock_step(ufs->dev.bus->qts, 100);
        is = ufs_rreg(ufs, A_IS);
    } while (is == 0 && g_get_monotonic_time() < end_time);
}

static UtpTransferReqDesc ufs_build_req_utrd(uint64_t command_desc_base_addr,
                                             uint32_t data_direction,
                                             uint16_t prd_table_length)
{
    UtpTransferReqDesc req = { 0 };

    req.header.dword_0 = cpu_to_le32(UFS_UTP_NATIVE_UFS_COMMAND |
                                     data_direction |
                                     UFS_UTP_REQ_DESC_INT_CMD);
    ufs_utrd_set_ocs(&req, UFS_OCS_INVALID_COMMAND_STATUS);

    req.command_desc_base_addr_hi = cpu_to_le32(command_desc_base_addr >> 32);
    req.command_desc_base_addr_lo =
        cpu_to_le32(command_desc_base_addr & 0xffffffff);
    req.response_upiu_offset =
        cpu_to_le16(UTP_RESPONSE_UPIU_OFFSET / sizeof(uint32_t));
    req.response_upiu_length = cpu_to_le16(sizeof(UtpUpiuRsp));
    req.prd_table_offset = cpu_to_le16(UTP_PRDT_UPIU_OFFSET / sizeof(uint32_t));
    req.prd_table_length = cpu_to_le16(prd_table_length);
    return req;
}

static enum UtpOcsCodes
__ufs_send_transfer_request_doorbell(QUfs *ufs, uint8_t lun,
                                     const UtpTransferReqDesc *utrd)
{
    uint64_t utrd_addr =
        ufs->utrlba + UTRD_TEST_SLOT * sizeof(UtpTransferReqDesc);
    UtpTransferReqDesc utrd_result;

    qtest_memwrite(ufs->dev.bus->qts, utrd_addr, utrd, sizeof(*utrd));

    /* Ring the doorbell */
    ufs_wreg(ufs, A_UTRLDBR, 1);
    ufs_wait_for_irq(ufs);
    g_assert_true(FIELD_EX32(ufs_rreg(ufs, A_IS), IS, UTRCS));
    ufs_wreg(ufs, A_IS, FIELD_DP32(0, IS, UTRCS, 1));

    /* Handle completed command */
    qtest_memread(ufs->dev.bus->qts, utrd_addr, &utrd_result,
                  sizeof(utrd_result));
    return ufs_utrd_get_ocs(&utrd_result);
}

static enum UtpOcsCodes
__ufs_send_transfer_request_mcq(QUfs *ufs, uint8_t lun,
                                const UtpTransferReqDesc *utrd)
{
    uint32_t sqtp = ufs_rreg(ufs, ufs->sqdao[TEST_QID] + 0x4);
    uint64_t utrd_addr = ufs->sqlba[TEST_QID] + sqtp;
    uint32_t cqhp;
    uint64_t cqentry_addr;
    UfsCqEntry cqentry;
    UtpUpiuHeader request_header;

    qtest_memread(ufs->dev.bus->qts,
                  (uint64_t)le32_to_cpu(utrd->command_desc_base_addr_hi) << 32 |
                  le32_to_cpu(utrd->command_desc_base_addr_lo),
                  &request_header, sizeof(request_header));

    qtest_memwrite(ufs->dev.bus->qts, utrd_addr, utrd, sizeof(*utrd));

    /* Insert a new entry into the submission queue */
    sqtp = ufs_rreg(ufs, ufs->sqdao[TEST_QID] + 0x4);
    sqtp = (sqtp + sizeof(UfsSqEntry)) % (QUEUE_SIZE * sizeof(UfsSqEntry));
    ufs_wreg(ufs, ufs->sqdao[TEST_QID] + 0x4, sqtp);
    ufs_wait_for_irq(ufs);
    g_assert_true(FIELD_EX32(ufs_rreg(ufs, A_IS), IS, CQES));
    ufs_wreg(ufs, A_IS, FIELD_DP32(0, IS, CQES, 1));

    /* Handle the completed command from the completion queue */
    cqhp = ufs_rreg(ufs, ufs->cqdao[TEST_QID]);
    cqentry_addr = ufs->cqlba[TEST_QID] + cqhp;
    qtest_memread(ufs->dev.bus->qts, cqentry_addr, &cqentry, sizeof(cqentry));
    g_assert_cmpuint(cqentry.task_tag, ==, request_header.task_tag);
    g_assert_cmpuint(cqentry.lun, ==, request_header.lun);
    cqhp = (cqhp + sizeof(UfsCqEntry)) % (QUEUE_SIZE * sizeof(UfsCqEntry));
    ufs_wreg(ufs, ufs->cqdao[TEST_QID], cqhp);

    return cqentry.status;
}

static enum UtpOcsCodes
ufs_send_transfer_request_sync(QUfs *ufs, uint8_t lun,
                               const UtpTransferReqDesc *utrd)
{
    if (ufs->support_mcq) {
        return __ufs_send_transfer_request_mcq(ufs, lun, utrd);
    }

    return __ufs_send_transfer_request_doorbell(ufs, lun, utrd);
}

static void
ufs_prepare_scsi_request_async(QUfs *ufs, UfsAsyncScsiRequest *async,
                               uint8_t request_slot, uint8_t qid,
                               uint8_t lun, const uint8_t *cdb,
                               const uint8_t *data_in, uint8_t *data_out,
                               size_t data_len,
                               const UfsScsiTestOptions *options)
{
    UfshcdSgEntry entry = { 0 };
    UtpUpiuReq req_upiu = { 0 };
    uint64_t req_upiu_addr;
    uint64_t prdt_addr;
    uint32_t data_direction;
    uint8_t flags;

    g_assert_nonnull(async);
    g_assert_cmpuint(data_len, >, 0);
    g_assert_cmpuint(data_len, <=, PRD_ENTRY_DATA_SIZE);
    g_assert_true((data_in != NULL) != (data_out != NULL));
    g_assert_cmpuint(request_slot, <, 32);
    if (ufs->support_mcq) {
        g_assert_cmpuint(qid, <, ufs->maxq);
    }

    memset(async, 0, sizeof(*async));
    async->cmd_desc_slot = alloc_cmd_desc_slot(ufs);
    async->request_slot = request_slot;
    async->qid = qid;
    async->data_out = data_out;
    async->data_len = data_len;
    async->data_addr = ufs->data_buffer_addr +
                       async->cmd_desc_slot * PRD_ENTRY_DATA_SIZE;

    req_upiu_addr = ufs->cmd_desc_addr +
                    async->cmd_desc_slot * UTP_COMMAND_DESCRIPTOR_SIZE;
    async->rsp_upiu_addr = req_upiu_addr + UTP_RESPONSE_UPIU_OFFSET;
    prdt_addr = req_upiu_addr + UTP_PRDT_UPIU_OFFSET;

    qtest_memset(ufs->dev.bus->qts, async->data_addr, 0, data_len);
    if (data_in) {
        qtest_memwrite(ufs->dev.bus->qts, async->data_addr,
                       data_in, data_len);
        data_direction = UFS_UTP_HOST_TO_DEVICE;
        flags = UFS_UPIU_CMD_FLAGS_WRITE;
    } else {
        data_direction = UFS_UTP_DEVICE_TO_HOST;
        flags = UFS_UPIU_CMD_FLAGS_READ;
    }

    entry.addr = cpu_to_le64(async->data_addr);
    entry.size = cpu_to_le32(data_len - 1);
    qtest_memwrite(ufs->dev.bus->qts, prdt_addr, &entry, sizeof(entry));
    qtest_memset(ufs->dev.bus->qts, async->rsp_upiu_addr, 0,
                 sizeof(UtpUpiuRsp));

    req_upiu.header.trans_type = UFS_UPIU_TRANSACTION_COMMAND;
    req_upiu.header.flags = flags;
    req_upiu.header.lun = lun;
    req_upiu.header.task_tag = async->cmd_desc_slot;
    req_upiu.sc.exp_data_transfer_len = cpu_to_be32(data_len);
    memcpy(req_upiu.sc.cdb, cdb, UFS_CDB_SIZE);
    qtest_memwrite(ufs->dev.bus->qts, req_upiu_addr, &req_upiu,
                   sizeof(req_upiu));

    async->utrd = ufs_build_req_utrd(req_upiu_addr, data_direction, 1);
    if (options) {
        uint32_t dword_0 = le32_to_cpu(async->utrd.header.dword_0);

        dword_0 &= ~(UFS_UTRD_COMMAND_TYPE_MASK <<
                     UFS_UTRD_COMMAND_TYPE_SHIFT);
        dword_0 |= options->command_type << UFS_UTRD_COMMAND_TYPE_SHIFT;
        dword_0 |= options->cci;
        if (options->crypto_enable) {
            dword_0 |= UFS_UTP_REQ_DESC_CRYPTO_ENABLE_CMD;
        }
        async->utrd.header.dword_0 = cpu_to_le32(dword_0);
        async->utrd.header.dword_1 = cpu_to_le32(options->dun);
        async->utrd.header.dword_3 = cpu_to_le32(options->dun >> 32);
    }
}

static void ufs_submit_scsi_request_async(QUfs *ufs,
                                          UfsAsyncScsiRequest *async)
{
    g_assert_false(async->submitted);

    if (ufs->support_mcq) {
        uint32_t sqtp = ufs_rreg(ufs, ufs->sqdao[async->qid] + 0x4);
        uint64_t utrd_addr = ufs->sqlba[async->qid] + sqtp;

        qtest_memwrite(ufs->dev.bus->qts, utrd_addr,
                       &async->utrd, sizeof(async->utrd));
        sqtp = (sqtp + sizeof(UfsSqEntry)) %
               (QUEUE_SIZE * sizeof(UfsSqEntry));
        ufs_wreg(ufs, ufs->sqdao[async->qid] + 0x4, sqtp);
    } else {
        uint64_t utrd_addr =
            ufs->utrlba + async->request_slot * sizeof(async->utrd);

        qtest_memwrite(ufs->dev.bus->qts, utrd_addr,
                       &async->utrd, sizeof(async->utrd));
        ufs_wreg(ufs, A_UTRLDBR, 1u << async->request_slot);
    }

    async->submitted = true;
}

static bool ufs_scsi_request_async_complete(QUfs *ufs,
                                            UfsAsyncScsiRequest *async)
{
    g_assert_true(async->submitted);

    if (ufs->support_mcq) {
        uint32_t cqhp = ufs_rreg(ufs, ufs->cqdao[async->qid]);
        uint32_t cqtp = ufs_rreg(ufs, ufs->cqdao[async->qid] + 0x4);

        return cqhp != cqtp;
    }

    return !(ufs_rreg(ufs, A_UTRLDBR) & (1u << async->request_slot));
}

static void ufs_wait_scsi_request_async(QUfs *ufs,
                                        UfsAsyncScsiRequest *async)
{
    int64_t end_time = g_get_monotonic_time() +
                       TIMEOUT_SECONDS * G_TIME_SPAN_SECOND;

    while (!ufs_scsi_request_async_complete(ufs, async) &&
           g_get_monotonic_time() < end_time) {
        qtest_clock_step(ufs->dev.bus->qts, 100);
    }
    g_assert_true(ufs_scsi_request_async_complete(ufs, async));
}

static enum UtpOcsCodes
ufs_finish_scsi_request_async(QUfs *ufs, UfsAsyncScsiRequest *async,
                              UtpUpiuRsp *rsp)
{
    enum UtpOcsCodes ocs;

    ufs_wait_scsi_request_async(ufs, async);
    if (ufs->support_mcq) {
        uint32_t cqhp = ufs_rreg(ufs, ufs->cqdao[async->qid]);
        uint64_t cqe_addr = ufs->cqlba[async->qid] + cqhp;
        UfsCqEntry cqe;

        qtest_memread(ufs->dev.bus->qts, cqe_addr, &cqe, sizeof(cqe));
        g_assert_cmpuint(cqe.task_tag, ==, async->cmd_desc_slot);
        cqhp = (cqhp + sizeof(cqe)) % (QUEUE_SIZE * sizeof(cqe));
        ufs_wreg(ufs, ufs->cqdao[async->qid], cqhp);
        ocs = cqe.status;
    } else {
        uint64_t utrd_addr =
            ufs->utrlba + async->request_slot * sizeof(async->utrd);

        qtest_memread(ufs->dev.bus->qts, utrd_addr,
                      &async->utrd, sizeof(async->utrd));
        ocs = ufs_utrd_get_ocs(&async->utrd);
    }

    if (rsp) {
        qtest_memread(ufs->dev.bus->qts, async->rsp_upiu_addr,
                      rsp, sizeof(*rsp));
    }
    if (async->data_out) {
        qtest_memread(ufs->dev.bus->qts, async->data_addr,
                      async->data_out, async->data_len);
    }
    if (ufs->support_mcq) {
        ufs_wreg(ufs, A_IS, FIELD_DP32(0, IS, CQES, 1));
    } else {
        ufs_wreg(ufs, A_IS, FIELD_DP32(0, IS, UTRCS, 1));
    }

    release_cmd_desc_slot(ufs, async->cmd_desc_slot);
    async->submitted = false;
    return ocs;
}

static void ufs_wait_for_crypto_active(QUfs *ufs, uint32_t expected)
{
    int64_t end_time = g_get_monotonic_time() +
                       TIMEOUT_SECONDS * G_TIME_SPAN_SECOND;

    while (ufs_crypto_active_requests(ufs) != expected &&
           g_get_monotonic_time() < end_time) {
        qtest_clock_step(ufs->dev.bus->qts, 1);
    }
    g_assert_cmpuint(ufs_crypto_active_requests(ufs), ==, expected);
}

static void ufs_wait_for_crypto_active_min(QUfs *ufs, uint32_t minimum)
{
    int64_t end_time = g_get_monotonic_time() +
                       TIMEOUT_SECONDS * G_TIME_SPAN_SECOND;

    while (ufs_crypto_active_requests(ufs) < minimum &&
           g_get_monotonic_time() < end_time) {
        qtest_clock_step(ufs->dev.bus->qts, 1);
    }
    g_assert_cmpuint(ufs_crypto_active_requests(ufs), >=, minimum);
}

static enum UtpOcsCodes ufs_send_nop_out(QUfs *ufs, UtpUpiuRsp *rsp_out)
{
    int cmd_desc_slot = alloc_cmd_desc_slot(ufs);
    uint64_t req_upiu_addr =
        ufs->cmd_desc_addr + cmd_desc_slot * UTP_COMMAND_DESCRIPTOR_SIZE;
    uint64_t rsp_upiu_addr = req_upiu_addr + UTP_RESPONSE_UPIU_OFFSET;

    /* Build up request upiu */
    UtpUpiuReq req_upiu = { 0 };
    req_upiu.header.trans_type = UFS_UPIU_TRANSACTION_NOP_OUT;
    req_upiu.header.task_tag = cmd_desc_slot;
    qtest_memwrite(ufs->dev.bus->qts, req_upiu_addr, &req_upiu,
                   sizeof(req_upiu));

    /* Build up utp transfer request descriptor */
    UtpTransferReqDesc utrd =
        ufs_build_req_utrd(req_upiu_addr, UFS_UTP_NO_DATA_TRANSFER, 0);

    /* Send Transfer Request */
    enum UtpOcsCodes ret = ufs_send_transfer_request_sync(ufs, 0, &utrd);

    qtest_memread(ufs->dev.bus->qts, rsp_upiu_addr, rsp_out, sizeof(*rsp_out));
    release_cmd_desc_slot(ufs, cmd_desc_slot);
    return ret;
}

static bool ufs_mcq_sq_has_space(QUfs *ufs)
{
    uint32_t sqhp = ufs_rreg(ufs, ufs->sqdao[TEST_QID]);
    uint32_t sqtp = ufs_rreg(ufs, ufs->sqdao[TEST_QID] + 0x4);
    uint32_t next_sqtp =
        (sqtp + sizeof(UfsSqEntry)) % (QUEUE_SIZE * sizeof(UfsSqEntry));
    return next_sqtp != sqhp;
}

static void
__ufs_send_transfer_request_mcq_async(QUfs *ufs, uint8_t lun,
                                      const UtpTransferReqDesc *utrd)
{
    uint32_t sqtp;
    uint64_t utrd_addr;

    /* Wait for SQ space */
    while (!ufs_mcq_sq_has_space(ufs)) {
        qtest_clock_step(ufs->dev.bus->qts, 100);
    }

    sqtp = ufs_rreg(ufs, ufs->sqdao[TEST_QID] + 0x4);
    utrd_addr = ufs->sqlba[TEST_QID] + sqtp;
    qtest_memwrite(ufs->dev.bus->qts, utrd_addr, utrd, sizeof(*utrd));
    sqtp = (sqtp + sizeof(UfsSqEntry)) % (QUEUE_SIZE * sizeof(UfsSqEntry));
    ufs_wreg(ufs, ufs->sqdao[TEST_QID] + 0x4, sqtp);
}

static int ufs_mcq_send_nop_out_async(QUfs *ufs)
{
    int cmd_desc_slot = alloc_cmd_desc_slot(ufs);
    uint64_t req_upiu_addr =
        ufs->cmd_desc_addr + cmd_desc_slot * UTP_COMMAND_DESCRIPTOR_SIZE;

    /* Build up request upiu */
    UtpUpiuReq req_upiu = { 0 };
    req_upiu.header.trans_type = UFS_UPIU_TRANSACTION_NOP_OUT;
    req_upiu.header.task_tag = cmd_desc_slot;
    qtest_memwrite(ufs->dev.bus->qts, req_upiu_addr, &req_upiu,
                   sizeof(req_upiu));

    /* Build up utp transfer request descriptor */
    UtpTransferReqDesc utrd =
        ufs_build_req_utrd(req_upiu_addr, UFS_UTP_NO_DATA_TRANSFER, 0);

    /* Send Transfer Request */
    __ufs_send_transfer_request_mcq_async(ufs, 0, &utrd);

    return cmd_desc_slot;
}

static int ufs_mcq_poll_cq(QUfs *ufs, UfsCqEntry *cqe, uint16_t n_cqe)
{
    uint32_t cqhp, cqtp;
    uint64_t cqe_addr;
    int ix = 0;

    cqhp = ufs_rreg(ufs, ufs->cqdao[TEST_QID]);
    cqtp = ufs_rreg(ufs, ufs->cqdao[TEST_QID] + 0x4);

    while (cqhp != cqtp && ix < n_cqe) {
        /* read completion entry */
        cqe_addr = ufs->cqlba[TEST_QID] + cqhp;
        qtest_memread(ufs->dev.bus->qts, cqe_addr, &cqe[ix], sizeof(cqe[ix]));

        /* advance completion queue head pointer */
        cqhp = (cqhp + sizeof(UfsCqEntry)) % (QUEUE_SIZE * sizeof(UfsCqEntry));
        ix++;
    }

    ufs_wreg(ufs, ufs->cqdao[TEST_QID], cqhp);

    return ix;
}

static enum UtpOcsCodes ufs_send_query(QUfs *ufs, uint8_t query_function,
                                       uint8_t query_opcode, uint8_t idn,
                                       uint8_t index, uint8_t selector,
                                       uint32_t attr_value, UtpUpiuRsp *rsp_out)
{
    int cmd_desc_slot = alloc_cmd_desc_slot(ufs);
    uint64_t req_upiu_addr =
        ufs->cmd_desc_addr + cmd_desc_slot * UTP_COMMAND_DESCRIPTOR_SIZE;
    uint64_t rsp_upiu_addr = req_upiu_addr + UTP_RESPONSE_UPIU_OFFSET;

    /* Build up request upiu */
    UtpUpiuReq req_upiu = { 0 };
    req_upiu.header.trans_type = UFS_UPIU_TRANSACTION_QUERY_REQ;
    req_upiu.header.query_func = query_function;
    req_upiu.header.task_tag = cmd_desc_slot;
    /*
     * QEMU UFS does not currently support Write descriptor,
     * so the value of data_segment_length is always 0.
     */
    req_upiu.header.data_segment_length = 0;
    req_upiu.qr.opcode = query_opcode;
    req_upiu.qr.idn = idn;
    req_upiu.qr.index = index;
    req_upiu.qr.selector = selector;
    req_upiu.qr.value = cpu_to_be32(attr_value);
    req_upiu.qr.length = UFS_QUERY_DESC_MAX_SIZE;
    qtest_memwrite(ufs->dev.bus->qts, req_upiu_addr, &req_upiu,
                   sizeof(req_upiu));

    /* Build up utp transfer request descriptor */
    UtpTransferReqDesc utrd =
        ufs_build_req_utrd(req_upiu_addr, UFS_UTP_NO_DATA_TRANSFER, 0);

    /* Send Transfer Request */
    enum UtpOcsCodes ret = ufs_send_transfer_request_sync(ufs, 0, &utrd);

    qtest_memread(ufs->dev.bus->qts, rsp_upiu_addr, rsp_out, sizeof(*rsp_out));
    release_cmd_desc_slot(ufs, cmd_desc_slot);
    return ret;
}

static enum UtpOcsCodes
ufs_send_scsi_command_full_flags(QUfs *ufs, uint8_t lun, const uint8_t *cdb,
                                 const uint8_t *data_in, size_t data_in_len,
                                 uint8_t *data_out, size_t data_out_len,
                                 UtpUpiuRsp *rsp_out,
                                 const UfsScsiTestOptions *options,
                                 uint32_t request_flags)
{
    /* Build up PRDT */
    UfshcdSgEntry entries[MAX_PRD_ENTRY_COUNT] = {
        0,
    };
    uint8_t flags;
    uint16_t prd_table_length, i;
    uint32_t data_direction, data_len;
    uint64_t prd_data_offset = 0;
    int cmd_desc_slot = alloc_cmd_desc_slot(ufs);
    uint64_t req_upiu_addr =
        ufs->cmd_desc_addr + cmd_desc_slot * UTP_COMMAND_DESCRIPTOR_SIZE;
    uint64_t prdt_addr = req_upiu_addr + UTP_PRDT_UPIU_OFFSET;

    g_assert_true(data_in_len < MAX_PRD_ENTRY_COUNT * PRD_ENTRY_DATA_SIZE);
    g_assert_true(data_out_len < MAX_PRD_ENTRY_COUNT * PRD_ENTRY_DATA_SIZE);
    if (data_in_len > 0) {
        g_assert_nonnull(data_in);
        data_direction = UFS_UTP_HOST_TO_DEVICE;
        data_len = data_in_len;
        flags = UFS_UPIU_CMD_FLAGS_WRITE;
    } else if (data_out_len > 0) {
        g_assert_nonnull(data_out);
        data_direction = UFS_UTP_DEVICE_TO_HOST;
        data_len = data_out_len;
        flags = UFS_UPIU_CMD_FLAGS_READ;
    } else {
        data_direction = UFS_UTP_NO_DATA_TRANSFER;
        data_len = 0;
        flags = UFS_UPIU_CMD_FLAGS_NONE;
    }

    if (options) {
        data_direction = options->data_direction;
        data_len = options->prdt_data_len;
        flags = options->upiu_flags;
    }
    if (options && options->prd_lengths) {
        g_assert_cmpuint(options->prd_lengths_count, >, 0);
        g_assert_cmpuint(options->prd_lengths_count,
                         <=, MAX_PRD_ENTRY_COUNT);
        prd_table_length = options->prd_lengths_count;
    } else {
        prd_table_length = DIV_ROUND_UP(data_len, PRD_ENTRY_DATA_SIZE);
    }

    qtest_memset(ufs->dev.bus->qts, ufs->data_buffer_addr, 0,
                 MAX_PRD_ENTRY_COUNT * PRD_ENTRY_DATA_SIZE);
    if (data_in_len) {
        qtest_memwrite(ufs->dev.bus->qts, ufs->data_buffer_addr, data_in,
                       data_in_len);
    }

    for (i = 0; i < prd_table_length; i++) {
        uint32_t prd_len;

        if (options && options->prd_lengths) {
            prd_len = options->prd_lengths[i];
        } else {
            prd_len = MIN(data_len - prd_data_offset,
                          PRD_ENTRY_DATA_SIZE);
        }
        g_assert_cmpuint(prd_len, >, 0);
        g_assert_cmpuint(prd_data_offset, <=, data_len);
        g_assert_cmpuint(prd_len, <=, data_len - prd_data_offset);
        entries[i].addr =
            cpu_to_le64(ufs->data_buffer_addr + prd_data_offset);
        entries[i].size = cpu_to_le32(prd_len - 1);
        prd_data_offset += prd_len;
    }
    g_assert_cmpuint(prd_data_offset, ==, data_len);
    if (options && options->invalid_prdt_dma && prd_table_length) {
        entries[0].addr = cpu_to_le64(UINT64_MAX - PRD_ENTRY_DATA_SIZE / 2);
    }
    if (options && options->override_prd_size && prd_table_length) {
        entries[0].size = cpu_to_le32(options->prd_size);
    }
    qtest_memwrite(ufs->dev.bus->qts, prdt_addr, entries,
                   prd_table_length * sizeof(UfshcdSgEntry));

    uint64_t rsp_upiu_addr = req_upiu_addr + UTP_RESPONSE_UPIU_OFFSET;

    if (options && options->response_untouched) {
        qtest_memset(ufs->dev.bus->qts, rsp_upiu_addr, 0xa5,
                     sizeof(*rsp_out));
    }

    /* Build up request upiu */
    UtpUpiuReq req_upiu = { 0 };
    req_upiu.header.trans_type = options ? options->trans_type :
                                           UFS_UPIU_TRANSACTION_COMMAND;
    req_upiu.header.flags = flags;
    req_upiu.header.lun = lun;
    req_upiu.header.task_tag = request_flags ? 0x5a : cmd_desc_slot;
    req_upiu.header.data_segment_length = cpu_to_be16(
        options ? options->upiu_data_segment_length : 0);
    req_upiu.sc.exp_data_transfer_len = cpu_to_be32(
        options ? options->expected_data_len : data_len);
    memcpy(req_upiu.sc.cdb, cdb, UFS_CDB_SIZE);
    qtest_memwrite(ufs->dev.bus->qts, req_upiu_addr, &req_upiu,
                   sizeof(req_upiu));

    /* Build up utp transfer request descriptor */
    UtpTransferReqDesc utrd =
        ufs_build_req_utrd(req_upiu_addr, data_direction, prd_table_length);
    utrd.header.dword_0 |= cpu_to_le32(request_flags);

    if (options) {
        uint32_t dword_0 = le32_to_cpu(utrd.header.dword_0);

        dword_0 &= ~(UFS_UTRD_COMMAND_TYPE_MASK <<
                     UFS_UTRD_COMMAND_TYPE_SHIFT);
        dword_0 |= options->command_type << UFS_UTRD_COMMAND_TYPE_SHIFT;
        dword_0 |= options->cci;
        if (options->crypto_enable) {
            dword_0 |= UFS_UTP_REQ_DESC_CRYPTO_ENABLE_CMD;
        }
        dword_0 ^= options->utrd_dword0_xor;
        if (options->crypto_enable) {
            dword_0 |= UFS_UTP_REQ_DESC_CRYPTO_ENABLE_CMD;
        }
        utrd.header.dword_0 = cpu_to_le32(dword_0);
        utrd.header.dword_1 = cpu_to_le32(options->dun);
        utrd.header.dword_3 = cpu_to_le32(options->dun >> 32);
        if (options->override_prdt_length) {
            utrd.prd_table_length = cpu_to_le16(options->prdt_length);
        }
        if (options->override_prdt_offset) {
            utrd.prd_table_offset = cpu_to_le16(options->prdt_offset);
        }
    }

    /* Send Transfer Request */
    enum UtpOcsCodes ret = ufs_send_transfer_request_sync(ufs, lun, &utrd);

    qtest_memread(ufs->dev.bus->qts, rsp_upiu_addr, rsp_out, sizeof(*rsp_out));
    if (options && options->response_untouched) {
        const uint8_t *response = (const uint8_t *)rsp_out;

        *options->response_untouched = true;
        for (size_t j = 0; j < sizeof(*rsp_out); j++) {
            if (response[j] != 0xa5) {
                *options->response_untouched = false;
                break;
            }
        }
    }
    if (data_out_len) {
        qtest_memread(ufs->dev.bus->qts, ufs->data_buffer_addr, data_out,
                      data_out_len);
    }
    release_cmd_desc_slot(ufs, cmd_desc_slot);
    return ret;
}

static enum UtpOcsCodes
ufs_send_scsi_command_full(QUfs *ufs, uint8_t lun, const uint8_t *cdb,
                           const uint8_t *data_in, size_t data_in_len,
                           uint8_t *data_out, size_t data_out_len,
                           UtpUpiuRsp *rsp_out,
                           const UfsScsiTestOptions *options)
{
    return ufs_send_scsi_command_full_flags(ufs, lun, cdb, data_in,
                                             data_in_len, data_out,
                                             data_out_len, rsp_out, options, 0);
}

static enum UtpOcsCodes
ufs_send_scsi_command_flags(QUfs *ufs, uint8_t lun, const uint8_t *cdb,
                            const uint8_t *data_in, size_t data_in_len,
                            uint8_t *data_out, size_t data_out_len,
                            UtpUpiuRsp *rsp_out, uint32_t request_flags)
{
    return ufs_send_scsi_command_full_flags(ufs, lun, cdb, data_in,
                                             data_in_len, data_out,
                                             data_out_len, rsp_out, NULL,
                                             request_flags);
}

static enum UtpOcsCodes
ufs_send_scsi_command(QUfs *ufs, uint8_t lun, const uint8_t *cdb,
                      const uint8_t *data_in, size_t data_in_len,
                      uint8_t *data_out, size_t data_out_len,
                      UtpUpiuRsp *rsp_out)
{
    return ufs_send_scsi_command_full(ufs, lun, cdb, data_in, data_in_len,
                                      data_out, data_out_len, rsp_out, NULL);
}

static void ufs_flush_lun(QUfs *ufs, uint8_t lun)
{
    const uint8_t cdb[UFS_CDB_SIZE] = { SYNCHRONIZE_CACHE };
    UtpUpiuRsp rsp;
    enum UtpOcsCodes ocs;

    ocs = ufs_send_scsi_command(ufs, lun, cdb, NULL, 0, NULL, 0, &rsp);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp.header.scsi_status, ==, GOOD);
}

static void ufs_read_backing(const UfsRegTestData *test_data,
                             uint64_t offset, void *buf, size_t len)
{
    uint8_t *cursor = buf;
    size_t remaining = len;
    int fd;

    g_assert_nonnull(test_data);
    g_assert_nonnull(test_data->backing_path);
    g_assert_cmpuint(offset, <=, INT64_MAX);
    fd = g_open(test_data->backing_path, O_RDONLY, 0);
    g_assert_cmpint(fd, >=, 0);

    while (remaining) {
        ssize_t ret = pread(fd, cursor, remaining, offset);

        if (ret < 0 && errno == EINTR) {
            continue;
        }
        g_assert_cmpint(ret, >, 0);
        cursor += ret;
        remaining -= ret;
        offset += ret;
    }

    g_assert_cmpint(close(fd), ==, 0);
}

/**
 * Initialize Ufs host controller and logical unit.
 * After running this function, you can make a transfer request to the UFS.
 */
static void ufs_init(QUfs *ufs, QGuestAllocator *alloc)
{
    uint64_t end_time;
    uint32_t nutrs;
    uint32_t hcs, is, ucmdarg2, cap;
    uint32_t hce = 0, ie = 0;
    enum UtpOcsCodes ocs;
    UtpUpiuRsp rsp_upiu;

    ufs->bar = qpci_iomap(&ufs->dev, 0, NULL);
    qpci_device_enable(&ufs->dev);

    /* Start host controller initialization */
    hce = FIELD_DP32(hce, HCE, HCE, 1);
    ufs_wreg(ufs, A_HCE, hce);

    /* Wait for device to reset */
    end_time = g_get_monotonic_time() + TIMEOUT_SECONDS * G_TIME_SPAN_SECOND;
    do {
        qtest_clock_step(ufs->dev.bus->qts, 100);
        hce = FIELD_EX32(ufs_rreg(ufs, A_HCE), HCE, HCE);
    } while (hce == 0 && g_get_monotonic_time() < end_time);
    g_assert_cmpuint(hce, ==, 1);

    /* Enable interrupt */
    ie = FIELD_DP32(ie, IE, UCCE, 1);
    ie = FIELD_DP32(ie, IE, UHESE, 1);
    ie = FIELD_DP32(ie, IE, UHXSE, 1);
    ie = FIELD_DP32(ie, IE, UPMSE, 1);
    ufs_wreg(ufs, A_IE, ie);

    /* Send DME_LINK_STARTUP uic command */
    hcs = ufs_rreg(ufs, A_HCS);
    g_assert_true(FIELD_EX32(hcs, HCS, UCRDY));

    ufs_wreg(ufs, A_UCMDARG1, 0);
    ufs_wreg(ufs, A_UCMDARG2, 0);
    ufs_wreg(ufs, A_UCMDARG3, 0);
    ufs_wreg(ufs, A_UICCMD, UFS_UIC_CMD_DME_LINK_STARTUP);

    is = ufs_rreg(ufs, A_IS);
    g_assert_true(FIELD_EX32(is, IS, UCCS));
    ufs_wreg(ufs, A_IS, FIELD_DP32(0, IS, UCCS, 1));

    ucmdarg2 = ufs_rreg(ufs, A_UCMDARG2);
    g_assert_cmpuint(ucmdarg2, ==, 0);
    is = ufs_rreg(ufs, A_IS);
    g_assert_cmpuint(is, ==, 0);
    hcs = ufs_rreg(ufs, A_HCS);
    g_assert_true(FIELD_EX32(hcs, HCS, DP));
    g_assert_true(FIELD_EX32(hcs, HCS, UTRLRDY));
    g_assert_true(FIELD_EX32(hcs, HCS, UCRDY));

    /* Check MCQ support */
    cap = ufs_rreg(ufs, A_CAP);
    ufs->support_mcq = FIELD_EX32(cap, CAP, MCQS);

    /* Enable all interrupt functions */
    ie = FIELD_DP32(ie, IE, UTRCE, 1);
    ie = FIELD_DP32(ie, IE, UEE, 1);
    ie = FIELD_DP32(ie, IE, UPMSE, 1);
    ie = FIELD_DP32(ie, IE, UHXSE, 1);
    ie = FIELD_DP32(ie, IE, UHESE, 1);
    ie = FIELD_DP32(ie, IE, UTMRCE, 1);
    ie = FIELD_DP32(ie, IE, UCCE, 1);
    ie = FIELD_DP32(ie, IE, DFEE, 1);
    ie = FIELD_DP32(ie, IE, HCFEE, 1);
    ie = FIELD_DP32(ie, IE, SBFEE, 1);
    ie = FIELD_DP32(ie, IE, CEFEE, 1);
    if (ufs->support_mcq) {
        ie = FIELD_DP32(ie, IE, CQEE, 1);
    }
    ufs_wreg(ufs, A_IE, ie);
    ufs_wreg(ufs, A_UTRIACR, 0);

    /* Enable transfer request */
    bitmap_zero(ufs->cmd_desc_bitmap, UFS_MAX_CMD_DESC);
    ufs->cmd_desc_addr =
        guest_alloc(alloc, UFS_MAX_CMD_DESC * UTP_COMMAND_DESCRIPTOR_SIZE);
    ufs->data_buffer_addr =
        guest_alloc(alloc, MAX_PRD_ENTRY_COUNT * PRD_ENTRY_DATA_SIZE);

    if (ufs->support_mcq) {
        uint32_t mcqcap, qid, qcfgptr, mcq_reg_offset;
        uint32_t cqattr = 0, sqattr = 0;

        mcqcap = ufs_rreg(ufs, A_MCQCAP);
        qcfgptr = FIELD_EX32(mcqcap, MCQCAP, QCFGPTR);
        ufs->maxq = FIELD_EX32(mcqcap, MCQCAP, MAXQ) + 1;
        for (qid = 0; qid < ufs->maxq; ++qid) {
            ufs->sqlba[qid] =
                guest_alloc(alloc, QUEUE_SIZE * sizeof(UtpTransferReqDesc));
            ufs->cqlba[qid] =
                guest_alloc(alloc, QUEUE_SIZE * sizeof(UtpTransferReqDesc));
            mcq_reg_offset = qcfgptr * 0x200 + qid * 0x40;

            ufs_wreg(ufs, mcq_reg_offset + A_SQLBA,
                     ufs->sqlba[qid] & 0xffffffff);
            ufs_wreg(ufs, mcq_reg_offset + A_SQUBA, ufs->sqlba[qid] >> 32);
            ufs_wreg(ufs, mcq_reg_offset + A_CQLBA,
                     ufs->cqlba[qid] & 0xffffffff);
            ufs_wreg(ufs, mcq_reg_offset + A_CQUBA, ufs->cqlba[qid] >> 32);

            /* Enable Completion Queue */
            cqattr = FIELD_DP32(cqattr, CQATTR, CQEN, 1);
            cqattr = FIELD_DP32(cqattr, CQATTR, SIZE,
                                QUEUE_SIZE * sizeof(UtpTransferReqDesc) /
                                    DWORD_BYTE);
            ufs_wreg(ufs, mcq_reg_offset + A_CQATTR, cqattr);

            /* Enable Submission Queue */
            sqattr = FIELD_DP32(sqattr, SQATTR, SQEN, 1);
            sqattr = FIELD_DP32(sqattr, SQATTR, SIZE,
                                QUEUE_SIZE * sizeof(UtpTransferReqDesc) /
                                    DWORD_BYTE);
            sqattr = FIELD_DP32(sqattr, SQATTR, CQID, qid);
            ufs_wreg(ufs, mcq_reg_offset + A_SQATTR, sqattr);

            /* Cache head & tail pointer */
            ufs->sqdao[qid] = ufs_rreg(ufs, mcq_reg_offset + A_SQDAO);
            ufs->cqdao[qid] = ufs_rreg(ufs, mcq_reg_offset + A_CQDAO);
        }
    } else {
        nutrs = FIELD_EX32(cap, CAP, NUTRS) + 1;
        ufs->utrlba = guest_alloc(alloc, nutrs * sizeof(UtpTransferReqDesc));

        ufs_wreg(ufs, A_UTRLBA, ufs->utrlba & 0xffffffff);
        ufs_wreg(ufs, A_UTRLBAU, ufs->utrlba >> 32);
        ufs_wreg(ufs, A_UTRLRSR, 1);
    }

    /* Send nop out to test transfer request */
    ocs = ufs_send_nop_out(ufs, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);

    /* Set fDeviceInit flag via query request */
    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_WRITE_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_SET_FLAG,
                         UFS_QUERY_FLAG_IDN_FDEVICEINIT, 0, 0, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);

    /* Wait for device to reset */
    end_time = g_get_monotonic_time() + TIMEOUT_SECONDS * G_TIME_SPAN_SECOND;
    do {
        qtest_clock_step(ufs->dev.bus->qts, 100);
        ocs =
            ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                           UFS_UPIU_QUERY_OPCODE_READ_FLAG,
                           UFS_QUERY_FLAG_IDN_FDEVICEINIT, 0, 0, 0, &rsp_upiu);
        g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
        g_assert_cmpuint(rsp_upiu.header.response, ==,
                         UFS_COMMAND_RESULT_SUCCESS);
    } while (be32_to_cpu(rsp_upiu.qr.value) != 0 &&
             g_get_monotonic_time() < end_time);
    g_assert_cmpuint(be32_to_cpu(rsp_upiu.qr.value), ==, 0);

    ufs->enabled = true;
}

static void ufs_exit(QUfs *ufs, QGuestAllocator *alloc)
{
    if (ufs->enabled) {
        if (ufs->support_mcq) {
            for (uint32_t qid = 0; qid < ufs->maxq; ++qid) {
                guest_free(alloc, ufs->sqlba[qid]);
                guest_free(alloc, ufs->cqlba[qid]);
            }
        } else {
            guest_free(alloc, ufs->utrlba);
        }

        guest_free(alloc, ufs->cmd_desc_addr);
        guest_free(alloc, ufs->data_buffer_addr);
    }

    qpci_iounmap(&ufs->dev, ufs->bar);
}

static void *ufs_get_driver(void *obj, const char *interface)
{
    QUfs *ufs = obj;

    if (!g_strcmp0(interface, "pci-device")) {
        return &ufs->dev;
    }

    fprintf(stderr, "%s not present in ufs\n", interface);
    g_assert_not_reached();
}

static void *ufs_create(void *pci_bus, QGuestAllocator *alloc, void *addr)
{
    QUfs *ufs = g_new0(QUfs, 1);
    QPCIBus *bus = pci_bus;

    qpci_device_init(&ufs->dev, bus, addr);
    ufs->obj.get_driver = ufs_get_driver;

    return &ufs->obj;
}

static void ufstest_reg_read(void *obj, void *data, QGuestAllocator *alloc)
{
    QUfs *ufs = obj;
    UfsRegTestData *test_data = data;
    bool mcq = test_data->mcq;
    bool crypto = test_data->crypto;
    uint64_t bar_size;
    uint32_t cap, ccap, cryptocap, hcmid, hcpid, mcqcap, ver;

    ufs->bar = qpci_iomap(&ufs->dev, 0, &bar_size);
    qpci_device_enable(&ufs->dev);

    cap = ufs_rreg(ufs, A_CAP);
    ver = ufs_rreg(ufs, A_VER);
    hcpid = ufs_rreg(ufs, A_HCPID);
    hcmid = ufs_rreg(ufs, A_HCMID);
    ccap = ufs_rreg(ufs, A_CCAP);
    cryptocap = ufs_rreg(ufs, A_CRYPTOCAP);
    mcqcap = ufs_rreg(ufs, A_MCQCAP);

    g_assert_cmphex(bar_size, ==, crypto ? 0x4000 : 0x2000);
    g_assert_cmpuint(FIELD_EX32(cap, CAP, NUTRS), ==, 31);
    g_assert_cmpuint(FIELD_EX32(cap, CAP, NUTMRS), ==, 7);
    g_assert_cmpuint(FIELD_EX32(cap, CAP, 64AS), ==, 1);
    g_assert_cmpuint(FIELD_EX32(cap, CAP, CS), ==, crypto);
    g_assert_cmpuint(FIELD_EX32(cap, CAP, MCQS), ==, mcq);
    g_assert_cmphex(ccap, ==, crypto ? 0x20001f01 : 0);
    g_assert_cmphex(cryptocap, ==, crypto ? 0x00030900 : 0);
    g_assert_cmphex(ufs_rreg(ufs, A_CRYPTOCAP + sizeof(uint32_t)), ==, 0);

    ufs_wreg(ufs, A_CCAP, ~ccap);
    ufs_wreg(ufs, A_CRYPTOCAP, ~cryptocap);
    g_assert_cmphex(ufs_rreg(ufs, A_CCAP), ==, ccap);
    g_assert_cmphex(ufs_rreg(ufs, A_CRYPTOCAP), ==, cryptocap);

    if (crypto) {
        g_assert_cmphex(bar_size, >=,
                        UFS_CRYPTO_CONFIG_BASE +
                            UFS_CRYPTO_NUM_SLOTS *
                                UFS_CRYPTO_CONFIG_ENTRY_SIZE);
        g_assert_cmphex(ufs_rreg(ufs, UFS_CRYPTO_CONFIG_BASE), ==, 0);
        g_assert_cmphex(ufs_rreg(ufs, UFS_CRYPTO_CONFIG_BASE +
                                         UFS_CRYPTO_NUM_SLOTS *
                                             UFS_CRYPTO_CONFIG_ENTRY_SIZE -
                                         sizeof(uint32_t)),
                        ==, 0);
    }

    g_test_message("UFS registers: mcq=%s crypto=%s BAR0=0x%" PRIx64
                   " CAP=0x%08x VER=0x%08x HCPID=0x%08x HCMID=0x%08x"
                   " CCAP=0x%08x CRYPTOCAP=0x%08x MCQCAP=0x%08x",
                   mcq ? "on" : "off", crypto ? "on" : "off", bar_size,
                   cap, ver, hcpid, hcmid, ccap, cryptocap, mcqcap);

    qpci_iounmap(&ufs->dev, ufs->bar);
}

static void ufstest_utrd_helpers(void *obj, void *data,
                                 QGuestAllocator *alloc)
{
    UtpTransferReqDesc utrd = { 0 };

    utrd.header.dword_0 =
        cpu_to_le32(UFS_UTP_NATIVE_UFS_COMMAND |
                    UFS_UTP_DEVICE_TO_HOST | UFS_UTP_REQ_DESC_INT_CMD |
                    UFS_UTP_REQ_DESC_CRYPTO_ENABLE_CMD | 31);
    utrd.header.dword_1 = cpu_to_le32(0x89abcdef);
    utrd.header.dword_2 = cpu_to_le32(0xa5a55aa0);
    utrd.header.dword_3 = cpu_to_le32(0x01234567);
    ufs_utrd_set_ocs(&utrd, UFS_OCS_INVALID_CRYPTO_CONFIG);

    g_assert_cmpuint(ufs_utrd_get_command_type(&utrd), ==,
                     UFS_UTP_CMD_TYPE_UFS);
    g_assert_cmpuint(ufs_utrd_get_data_direction(&utrd), ==, 2);
    g_assert_true(ufs_utrd_get_interrupt(&utrd));
    g_assert_true(ufs_utrd_get_crypto_enable(&utrd));
    g_assert_cmpuint(ufs_utrd_get_cci(&utrd), ==, 31);
    g_assert_cmphex(ufs_utrd_get_dun(&utrd), ==, 0x0123456789abcdefULL);
    g_assert_cmpuint(ufs_utrd_get_ocs(&utrd), ==,
                     UFS_OCS_INVALID_CRYPTO_CONFIG);
    g_assert_cmphex(le32_to_cpu(utrd.header.dword_2), ==, 0xa5a55aa9);
}

static void ufstest_crypto_keyslots(void *obj, void *data,
                                    QGuestAllocator *alloc)
{
    QUfs *ufs = obj;
    uint64_t bar_size;
    uint64_t config_end = UFS_CRYPTO_CONFIG_BASE +
                          UFS_CRYPTO_NUM_SLOTS *
                              UFS_CRYPTO_CONFIG_ENTRY_SIZE;
    uint32_t valid_512 = ufs_crypto_cfg_dword16(
        UFS_CRYPTO_SDUS_512, 0, 0, UFS_CRYPTO_CONFIGURATION_ENABLE);
    uint32_t valid_4096 = ufs_crypto_cfg_dword16(
        UFS_CRYPTO_SDUS_4096, 0, 0, UFS_CRYPTO_CONFIGURATION_ENABLE);

    ufs->bar = qpci_iomap(&ufs->dev, 0, &bar_size);
    qpci_device_enable(&ufs->dev);

    g_assert_cmphex(bar_size, >=, config_end);

    /* Invalid boundary writes must not alias slot 0 or slot 31. */
    ufs_wreg(ufs, UFS_CRYPTO_CONFIG_BASE - sizeof(uint32_t), UINT32_MAX);
    ufs_wreg(ufs, config_end, UINT32_MAX);
    g_assert_cmphex(ufs_crypto_cfg_read(
                        ufs, 0, UFS_CRYPTO_CONFIG_DWORD_INDEX), ==, 0);
    g_assert_cmphex(ufs_crypto_cfg_read(
                        ufs, 31, UFS_CRYPTO_CONFIG_DWORD_INDEX), ==, 0);

    /* Byte, word, and unaligned dword accesses are rejected. */
    qpci_io_writeb(&ufs->dev, ufs->bar,
                   ufs_crypto_cfg_offset(0, UFS_CRYPTO_VENDOR_DWORD_INDEX),
                   0xff);
    qpci_io_writew(&ufs->dev, ufs->bar,
                   ufs_crypto_cfg_offset(0, UFS_CRYPTO_VENDOR_DWORD_INDEX),
                   0xffff);
    qpci_io_writel(&ufs->dev, ufs->bar,
                   ufs_crypto_cfg_offset(
                       0, UFS_CRYPTO_VENDOR_DWORD_INDEX) + 1,
                   UINT32_MAX);
    g_assert_cmphex(ufs_crypto_cfg_read(
                        ufs, 0, UFS_CRYPTO_VENDOR_DWORD_INDEX), ==, 0);
    g_assert_cmphex(ufs_crypto_cfg_read(
                        ufs, 0, UFS_CRYPTO_VENDOR_DWORD_INDEX + 1), ==, 0);

    /* Use Linux's keyslot programming order and read-as-zero key policy. */
    ufs_crypto_cfg_write(ufs, 0, UFS_CRYPTO_CONFIG_DWORD_INDEX, 0);
    for (unsigned i = 0; i < UFS_CRYPTO_KEY_DWORD_COUNT; i++) {
        ufs_crypto_cfg_write(ufs, 0, i, 0x10203040 + i);
        g_assert_cmphex(ufs_crypto_cfg_read(ufs, 0, i), ==, 0);
    }
    g_assert_false(ufs_crypto_cfg_is_enabled(ufs, 0));
    ufs_crypto_cfg_write(ufs, 0, UFS_CRYPTO_VENDOR_DWORD_INDEX, 0);
    g_assert_cmphex(ufs_crypto_cfg_read(
                        ufs, 0, UFS_CRYPTO_VENDOR_DWORD_INDEX), ==, 0);
    ufs_crypto_cfg_write(ufs, 0, UFS_CRYPTO_CONFIG_DWORD_INDEX,
                         valid_512);
    g_assert_cmphex(ufs_crypto_cfg_read(
                        ufs, 0, UFS_CRYPTO_CONFIG_DWORD_INDEX), ==,
                    valid_512);
    g_assert_true(ufs_crypto_cfg_is_enabled(ufs, 0));

    /* Changing active staging state fails closed until DW16 is committed. */
    ufs_crypto_cfg_write(ufs, 0, 0, 0x55667788);
    g_assert_false(ufs_crypto_cfg_is_enabled(ufs, 0));
    ufs_crypto_cfg_write(ufs, 0, UFS_CRYPTO_CONFIG_DWORD_INDEX,
                         valid_512);
    g_assert_true(ufs_crypto_cfg_is_enabled(ufs, 0));

    /* Reserved DW18--DW31 are read-as-zero and do not change the slot. */
    for (unsigned i = UFS_CRYPTO_VENDOR_DWORD_INDEX + 1;
         i < UFS_CRYPTO_CONFIG_DWORD_COUNT; i++) {
        ufs_crypto_cfg_write(ufs, 0, i, UINT32_MAX);
        g_assert_cmphex(ufs_crypto_cfg_read(ufs, 0, i), ==, 0);
        g_assert_true(ufs_crypto_cfg_is_enabled(ufs, 0));
    }

    /* Every out-of-range capability index must fail validation. */
    ufs_crypto_cfg_write(ufs, 0, UFS_CRYPTO_VENDOR_DWORD_INDEX, 0);
    for (unsigned capability = 1; capability <= UINT8_MAX; capability++) {
        uint32_t dword16 = ufs_crypto_cfg_dword16(
            UFS_CRYPTO_SDUS_512, capability, 0,
            UFS_CRYPTO_CONFIGURATION_ENABLE);

        ufs_crypto_cfg_write(ufs, 0, UFS_CRYPTO_CONFIG_DWORD_INDEX,
                             dword16);
        g_assert_false(ufs_crypto_cfg_is_enabled(ufs, 0));
    }

    /* Only the two advertised, single-bit data-unit sizes are valid. */
    for (unsigned data_unit_size = 0; data_unit_size <= UINT8_MAX;
         data_unit_size++) {
        uint32_t dword16;

        if (data_unit_size == UFS_CRYPTO_SDUS_512 ||
            data_unit_size == UFS_CRYPTO_SDUS_4096) {
            continue;
        }

        dword16 = ufs_crypto_cfg_dword16(
            data_unit_size, 0, 0, UFS_CRYPTO_CONFIGURATION_ENABLE);
        ufs_crypto_cfg_write(ufs, 0, UFS_CRYPTO_CONFIG_DWORD_INDEX,
                             dword16);
        g_assert_false(ufs_crypto_cfg_is_enabled(ufs, 0));
    }

    ufs_crypto_cfg_write(
        ufs, 0, UFS_CRYPTO_CONFIG_DWORD_INDEX,
        ufs_crypto_cfg_dword16(UFS_CRYPTO_SDUS_512, 0, 1,
                               UFS_CRYPTO_CONFIGURATION_ENABLE));
    g_assert_false(ufs_crypto_cfg_is_enabled(ufs, 0));
    ufs_crypto_cfg_write(
        ufs, 0, UFS_CRYPTO_CONFIG_DWORD_INDEX,
        ufs_crypto_cfg_dword16(UFS_CRYPTO_SDUS_512, 0, 0,
                               UFS_CRYPTO_CONFIGURATION_ENABLE | 1));
    g_assert_false(ufs_crypto_cfg_is_enabled(ufs, 0));

    /* All reserved and vendor-specific bytes in DW17 must remain zero. */
    for (unsigned byte = 0; byte < sizeof(uint32_t); byte++) {
        ufs_crypto_cfg_write(ufs, 0, UFS_CRYPTO_VENDOR_DWORD_INDEX,
                             1U << (byte * 8));
        g_assert_cmphex(ufs_crypto_cfg_read(
                            ufs, 0, UFS_CRYPTO_VENDOR_DWORD_INDEX), ==, 0);
        ufs_crypto_cfg_write(ufs, 0, UFS_CRYPTO_CONFIG_DWORD_INDEX,
                             valid_512);
        g_assert_false(ufs_crypto_cfg_is_enabled(ufs, 0));
        ufs_crypto_cfg_write(ufs, 0, UFS_CRYPTO_VENDOR_DWORD_INDEX, 0);
    }

    /* An all-zero XTS key is still a valid architectural configuration. */
    ufs_crypto_cfg_write(ufs, 0, UFS_CRYPTO_CONFIG_DWORD_INDEX, 0);
    for (unsigned i = 0; i < UFS_CRYPTO_KEY_DWORD_COUNT; i++) {
        ufs_crypto_cfg_write(ufs, 0, i, 0);
    }
    ufs_crypto_cfg_write(ufs, 0, UFS_CRYPTO_VENDOR_DWORD_INDEX, 0);
    ufs_crypto_cfg_write(ufs, 0, UFS_CRYPTO_CONFIG_DWORD_INDEX,
                         valid_4096);
    g_assert_cmphex(ufs_crypto_cfg_read(
                        ufs, 0, UFS_CRYPTO_CONFIG_DWORD_INDEX), ==,
                    valid_4096);
    g_assert_true(ufs_crypto_cfg_is_enabled(ufs, 0));

    /* Slot writes are isolated, including the first and last slots. */
    for (unsigned slot = 0; slot < UFS_CRYPTO_NUM_SLOTS; slot++) {
        uint8_t data_unit_size = (slot & 1) ?
            UFS_CRYPTO_SDUS_4096 : UFS_CRYPTO_SDUS_512;

        ufs_crypto_program_slot(ufs, slot, data_unit_size, 0,
                                0x01010101 * (slot + 1));
    }
    for (unsigned slot = 0; slot < UFS_CRYPTO_NUM_SLOTS; slot++) {
        g_assert_true(ufs_crypto_cfg_is_enabled(ufs, slot));
    }

    ufs_crypto_cfg_write(ufs, 0, 1, 0xa5a5a5a5);
    g_assert_false(ufs_crypto_cfg_is_enabled(ufs, 0));
    g_assert_true(ufs_crypto_cfg_is_enabled(ufs, 1));
    g_assert_true(ufs_crypto_cfg_is_enabled(ufs, 31));

    /* Linux's all-zero eviction sequence clears every guest-visible dword. */
    for (unsigned slot = 0; slot < UFS_CRYPTO_NUM_SLOTS; slot++) {
        ufs_crypto_evict_slot(ufs, slot);
        for (unsigned dword = 0;
             dword < UFS_CRYPTO_CONFIG_DWORD_COUNT; dword++) {
            g_assert_cmphex(ufs_crypto_cfg_read(ufs, slot, dword), ==, 0);
        }
    }

    qpci_iounmap(&ufs->dev, ufs->bar);
}

static void ufstest_crypto_hce(void *obj, void *data,
                               QGuestAllocator *alloc)
{
    QUfs *ufs = obj;
    UfsRegTestData *test_data = data;
    bool crypto = test_data->crypto;
    uint32_t hce = 0;

    ufs->bar = qpci_iomap(&ufs->dev, 0, NULL);
    qpci_device_enable(&ufs->dev);

    g_assert_cmphex(ufs_rreg(ufs, A_HCE), ==, 0);

    /* CGE cannot be set while HCE remains clear. */
    hce = FIELD_DP32(hce, HCE, CGE, 1);
    ufs_wreg(ufs, A_HCE, hce);
    g_assert_cmphex(ufs_rreg(ufs, A_HCE), ==, 0);

    /* Reserved bits read zero, and CGE latches only when CAP.CS is set. */
    ufs_wreg(ufs, A_HCE, UINT32_MAX);
    hce = 0;
    hce = FIELD_DP32(hce, HCE, HCE, 1);
    hce = FIELD_DP32(hce, HCE, CGE, crypto);
    g_assert_cmphex(ufs_rreg(ufs, A_HCE), ==, hce);

    if (crypto) {
        ufs_crypto_program_slot(ufs, 0, UFS_CRYPTO_SDUS_512, 0,
                                0x10203040);
        g_assert_true(ufs_crypto_cfg_is_enabled(ufs, 0));

        /* Clearing CGE alone leaves keyslot state intact. */
        hce = FIELD_DP32(0, HCE, HCE, 1);
        ufs_wreg(ufs, A_HCE, hce);
        g_assert_cmphex(ufs_rreg(ufs, A_HCE), ==, hce);
        g_assert_true(ufs_crypto_cfg_is_enabled(ufs, 0));

        hce = FIELD_DP32(hce, HCE, CGE, 1);
        ufs_wreg(ufs, A_HCE, hce);
        g_assert_cmphex(ufs_rreg(ufs, A_HCE), ==, hce);
        g_assert_true(ufs_crypto_cfg_is_enabled(ufs, 0));
    }

    /* Disabling HCE also clears CGE and all crypto configurations. */
    ufs_wreg(ufs, A_HCE, 0);
    g_assert_cmphex(ufs_rreg(ufs, A_HCE), ==, 0);
    g_assert_cmphex(ufs_rreg(ufs, A_HCS), ==, 0);
    if (crypto) {
        ufs_crypto_assert_slots_cleared(ufs);
    }

    qpci_iounmap(&ufs->dev, ufs->bar);
}

static void ufstest_crypto_reset(void *obj, void *data,
                                 QGuestAllocator *alloc)
{
    QUfs *ufs = obj;
    QTestState *qts = ufs->dev.bus->qts;
    uint32_t hce = 0;

    ufs->bar = qpci_iomap(&ufs->dev, 0, NULL);
    qpci_device_enable(&ufs->dev);

    hce = FIELD_DP32(hce, HCE, HCE, 1);
    hce = FIELD_DP32(hce, HCE, CGE, 1);
    ufs_wreg(ufs, A_HCE, hce);
    for (unsigned slot = 0; slot < UFS_CRYPTO_NUM_SLOTS; slot++) {
        ufs_crypto_program_slot(ufs, slot, UFS_CRYPTO_SDUS_512, 0,
                                0x01010101 * (slot + 1));
        g_assert_true(ufs_crypto_cfg_is_enabled(ufs, slot));
    }

    qpci_iounmap(&ufs->dev, ufs->bar);
    qtest_system_reset(qts);
    ufs->bar = qpci_iomap(&ufs->dev, 0, NULL);
    qpci_device_enable(&ufs->dev);

    g_assert_cmphex(ufs_rreg(ufs, A_HCE), ==, 0);
    g_assert_cmphex(ufs_rreg(ufs, A_HCS), ==, 0);
    g_assert_true(FIELD_EX32(ufs_rreg(ufs, A_CAP), CAP, CS));
    g_assert_cmphex(ufs_rreg(ufs, A_CCAP), ==, 0x20001f01);
    ufs_crypto_assert_slots_cleared(ufs);

    /* Match Linux: reprogram active keys while HCE is clear, then enable. */
    for (unsigned slot = 0; slot < UFS_CRYPTO_NUM_SLOTS; slot++) {
        ufs_crypto_program_slot(ufs, slot, UFS_CRYPTO_SDUS_4096, 0,
                                0xa5a50000 + slot);
        g_assert_true(ufs_crypto_cfg_is_enabled(ufs, slot));
    }
    ufs_wreg(ufs, A_HCE, hce);
    g_assert_cmphex(ufs_rreg(ufs, A_HCE), ==, hce);

    qpci_iounmap(&ufs->dev, ufs->bar);
}

static UfsScsiTestOptions
ufs_crypto_test_options(bool write, bool *response_untouched)
{
    UfsScsiTestOptions options = {
        .crypto_enable = true,
        .response_untouched = response_untouched,
        .command_type = UFS_UTP_CMD_TYPE_UFS_STORAGE,
        .cci = 0,
        .trans_type = UFS_UPIU_TRANSACTION_COMMAND,
        .upiu_flags = write ? UFS_UPIU_CMD_FLAGS_WRITE :
                              UFS_UPIU_CMD_FLAGS_READ,
        .data_direction = write ? UFS_UTP_HOST_TO_DEVICE :
                                  UFS_UTP_DEVICE_TO_HOST,
        .expected_data_len = PRD_ENTRY_DATA_SIZE,
        .prdt_data_len = PRD_ENTRY_DATA_SIZE,
        .dun = 0x0123456789abcdef,
    };

    return options;
}

static void ufs_crypto_assert_request_ocs(QUfs *ufs, uint8_t lun,
                                          const uint8_t *cdb,
                                          UfsScsiTestOptions *options,
                                          enum UtpOcsCodes expected_ocs)
{
    uint8_t data[PRD_ENTRY_DATA_SIZE];
    UtpUpiuRsp rsp;
    enum UtpOcsCodes ocs;
    bool response_untouched = false;

    memset(data, 0x5a, sizeof(data));
    options->response_untouched = &response_untouched;
    ocs = ufs_send_scsi_command_full(ufs, lun, cdb, data, sizeof(data),
                                     NULL, 0, &rsp, options);
    g_assert_cmpuint(ocs, ==, expected_ocs);
    g_assert_true(response_untouched);
}

static void ufs_crypto_assert_request_success(QUfs *ufs, uint8_t lun,
                                              const uint8_t *cdb,
                                              UfsScsiTestOptions *options,
                                              bool write)
{
    uint8_t data[PRD_ENTRY_DATA_SIZE];
    UtpUpiuRsp rsp;
    enum UtpOcsCodes ocs;

    memset(data, 0x5a, sizeof(data));
    options->response_untouched = NULL;
    if (write) {
        ocs = ufs_send_scsi_command_full(ufs, lun, cdb, data, sizeof(data),
                                         NULL, 0, &rsp, options);
    } else {
        ocs = ufs_send_scsi_command_full(ufs, lun, cdb, NULL, 0, data,
                                         sizeof(data), &rsp, options);
    }
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp.header.scsi_status, ==, GOOD);
}

static void ufstest_crypto_request_preflight(void *obj, void *data,
                                             QGuestAllocator *alloc)
{
    static const struct {
        uint8_t cdb[UFS_CDB_SIZE];
        bool write;
    } supported_commands[] = {
        { { READ_6, 0, 0, 0, 1 }, false },
        { { READ_10, 0, 0, 0, 0, 0, 0, 0, 1 }, false },
        { { READ_12, 0, 0, 0, 0, 0, 0, 0, 0, 1 }, false },
        { { READ_16, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1 }, false },
        { { WRITE_6, 0, 0, 0, 1 }, true },
        { { WRITE_10, 0, 0, 0, 0, 0, 0, 0, 1 }, true },
        { { WRITE_12, 0, 0, 0, 0, 0, 0, 0, 0, 1 }, true },
        { { WRITE_16, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1 }, true },
    };
    const uint8_t write_cdb[UFS_CDB_SIZE] = {
        WRITE_10, 0, 0, 0, 0, 0, 0, 0, 1,
    };
    const uint8_t read_cdb[UFS_CDB_SIZE] = {
        READ_10, 0, 0, 0, 0, 0, 0, 0, 1,
    };
    const uint8_t zero_read_cdb[UFS_CDB_SIZE] = { READ_10 };
    const uint8_t inquiry_cdb[UFS_CDB_SIZE] = {
        INQUIRY, 0, 0, 0, UFS_TEST_INQUIRY_LEN,
    };
    const uint8_t report_luns_cdb[UFS_CDB_SIZE] = {
        REPORT_LUNS, 0, 0, 0, 0, 0, 0, 0, 0x10,
    };
    const uint8_t request_sense_cdb[UFS_CDB_SIZE] = { REQUEST_SENSE };
    UfsRegTestData *test_data = data;
    QUfs *ufs = obj;
    UfsScsiTestOptions options;
    UtpUpiuRsp rsp;
    enum UtpOcsCodes ocs;
    uint8_t read_data[PRD_ENTRY_DATA_SIZE];
    uint32_t hce;

    ufs_init(ufs, alloc);

    /* Clear the LU's initial unit attention without crypto enabled. */
    ufs_send_scsi_command(ufs, 1, request_sense_cdb, NULL, 0, read_data,
                          sizeof(read_data), &rsp);

    options = ufs_crypto_test_options(true, NULL);
    if (!test_data->crypto) {
        ufs_crypto_assert_request_ocs(ufs, 1, write_cdb, &options,
                                      UFS_OCS_INVALID_CRYPTO_CONFIG);
        ufs_exit(ufs, alloc);
        return;
    }

    /* CGE is still clear after ufs_init(). */
    ufs_crypto_assert_request_ocs(ufs, 1, write_cdb, &options,
                                  UFS_OCS_INVALID_CRYPTO_CONFIG);

    hce = FIELD_DP32(0, HCE, HCE, 1);
    hce = FIELD_DP32(hce, HCE, CGE, 1);
    ufs_wreg(ufs, A_HCE, hce);

    options.command_type = UFS_UTP_CMD_TYPE_DEV_MANAGE;
    ufs_crypto_assert_request_ocs(ufs, 1, write_cdb, &options,
                                  UFS_OCS_INVALID_CRYPTO_CONFIG);
    options.command_type = UFS_UTP_CMD_TYPE_UFS_STORAGE;

    options.cci = UFS_CRYPTO_NUM_SLOTS;
    ufs_crypto_assert_request_ocs(ufs, 1, write_cdb, &options,
                                  UFS_OCS_INVALID_CRYPTO_CONFIG);
    options.cci = 1;
    ufs_crypto_assert_request_ocs(ufs, 1, write_cdb, &options,
                                  UFS_OCS_INVALID_CRYPTO_CONFIG);
    options.cci = 0;

    ufs_crypto_program_slot(ufs, 0, UFS_CRYPTO_SDUS_4096, 0, 0x10203040);
    g_assert_true(ufs_crypto_cfg_is_enabled(ufs, 0));

    options.trans_type = UFS_UPIU_TRANSACTION_QUERY_REQ;
    ufs_crypto_assert_request_ocs(ufs, 1, write_cdb, &options,
                                  UFS_OCS_INVALID_CRYPTO_CONFIG);
    options.trans_type = UFS_UPIU_TRANSACTION_COMMAND;

    ufs_crypto_assert_request_ocs(ufs, UFS_UPIU_REPORT_LUNS_WLUN,
                                  report_luns_cdb, &options,
                                  UFS_OCS_INVALID_CRYPTO_CONFIG);
    ufs_crypto_assert_request_ocs(ufs, 1, report_luns_cdb, &options,
                                  UFS_OCS_INVALID_CRYPTO_CONFIG);
    ufs_crypto_assert_request_ocs(ufs, UFS_TEST_MAX_LUS, write_cdb, &options,
                                  UFS_OCS_INVALID_CRYPTO_CONFIG);

    options = ufs_crypto_test_options(false, NULL);
    options.expected_data_len = UFS_TEST_INQUIRY_LEN;
    options.prdt_data_len = UFS_TEST_INQUIRY_LEN;
    ufs_crypto_assert_request_ocs(ufs, 1, inquiry_cdb, &options,
                                  UFS_OCS_INVALID_CRYPTO_CONFIG);

    options = ufs_crypto_test_options(true, NULL);
    options.data_direction = UFS_UTP_DEVICE_TO_HOST;
    ufs_crypto_assert_request_ocs(ufs, 1, write_cdb, &options,
                                  UFS_OCS_INVALID_CRYPTO_CONFIG);
    options.data_direction = UFS_UTP_HOST_TO_DEVICE;
    options.upiu_flags = UFS_UPIU_CMD_FLAGS_READ;
    ufs_crypto_assert_request_ocs(ufs, 1, write_cdb, &options,
                                  UFS_OCS_INVALID_CRYPTO_CONFIG);

    options = ufs_crypto_test_options(true, NULL);
    options.expected_data_len = PRD_ENTRY_DATA_SIZE * 2;
    ufs_crypto_assert_request_ocs(ufs, 1, write_cdb, &options,
                                  UFS_OCS_INVALID_CRYPTO_CONFIG);
    options.expected_data_len = PRD_ENTRY_DATA_SIZE;
    options.prdt_data_len = PRD_ENTRY_DATA_SIZE - 1;
    ufs_crypto_assert_request_ocs(ufs, 1, write_cdb, &options,
                                  UFS_OCS_INVALID_CRYPTO_CONFIG);

    options = ufs_crypto_test_options(false, NULL);
    options.expected_data_len = 0;
    options.prdt_data_len = 0;
    ufs_crypto_assert_request_ocs(ufs, 1, zero_read_cdb, &options,
                                  UFS_OCS_INVALID_CRYPTO_CONFIG);

    /* Callback DMA failures cancel once and preserve the crypto OCS. */
    options = ufs_crypto_test_options(true, NULL);
    options.invalid_prdt_dma = true;
    ufs_crypto_assert_request_ocs(ufs, 1, write_cdb, &options,
                                  UFS_OCS_GENERAL_CRYPTO_ERROR);
    options = ufs_crypto_test_options(false, NULL);
    options.invalid_prdt_dma = true;
    ufs_crypto_assert_request_ocs(ufs, 1, read_cdb, &options,
                                  UFS_OCS_GENERAL_CRYPTO_ERROR);

    /* Invalid encrypted writes above must leave the backing image unchanged. */
    memset(read_data, 0xff, sizeof(read_data));
    ocs = ufs_send_scsi_command(ufs, 1, read_cdb, NULL, 0, read_data,
                                sizeof(read_data), &rsp);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp.header.scsi_status, ==, GOOD);
    for (size_t i = 0; i < sizeof(read_data); i++) {
        g_assert_cmphex(read_data[i], ==, 0);
    }

    options = ufs_crypto_test_options(false, NULL);
    options.dun = UINT64_MAX;
    ufs_crypto_assert_request_ocs(ufs, 1, read_cdb, &options,
                                  UFS_OCS_INVALID_CRYPTO_CONFIG);
    options.dun = UINT64_MAX - 1;
    ufs_crypto_assert_request_success(ufs, 1, read_cdb, &options, false);

    /* Every supported READ/WRITE form reaches the encrypted data path. */
    for (size_t i = 0; i < ARRAY_SIZE(supported_commands); i++) {
        options = ufs_crypto_test_options(supported_commands[i].write, NULL);
        options.dun += i;
        ufs_crypto_assert_request_success(ufs, 1, supported_commands[i].cdb,
                                          &options,
                                          supported_commands[i].write);
    }

    /* A 4096-byte transfer spans eight data units in a 512-byte slot. */
    ufs_crypto_program_slot(ufs, 0, UFS_CRYPTO_SDUS_512, 0, 0x50607080);
    options = ufs_crypto_test_options(true, NULL);
    options.dun = UINT64_MAX - 8;
    ufs_crypto_assert_request_success(ufs, 1, write_cdb, &options, true);
    options.dun++;
    ufs_crypto_assert_request_ocs(ufs, 1, write_cdb, &options,
                                  UFS_OCS_INVALID_CRYPTO_CONFIG);

    /* A longer PRDT is accepted under the existing residual policy. */
    options = ufs_crypto_test_options(true, NULL);
    options.prdt_data_len = PRD_ENTRY_DATA_SIZE * 2;
    ufs_crypto_assert_request_success(ufs, 1, write_cdb, &options, true);

    ufs_exit(ufs, alloc);
}

static void ufs_crypto_build_rw10(uint8_t cdb[UFS_CDB_SIZE], uint8_t opcode,
                                  uint32_t lba, uint16_t blocks)
{
    memset(cdb, 0, UFS_CDB_SIZE);
    cdb[0] = opcode;
    stl_be_p(&cdb[2], lba);
    stw_be_p(&cdb[7], blocks);
}

static void ufstest_crypto_read_write(void *obj, void *data,
                                      QGuestAllocator *alloc)
{
    enum {
        TEST_BLOCKS = 65,
        TEST_TRANSFER_SIZE = TEST_BLOCKS * PRD_ENTRY_DATA_SIZE,
    };
    static const UfsCryptoIoCase cases[] = {
        {
            .sdus = UFS_CRYPTO_SDUS_4096,
            .key_seed = 0x10203040,
            .lba = 16,
            .dun = UINT64_C(0x0123456789abcdef),
        },
        {
            .sdus = UFS_CRYPTO_SDUS_512,
            .key_seed = 0x50607080,
            .lba = 64,
            .dun = UINT64_C(0x1122334455667788),
        },
        /* This multi-data-unit request crosses the low-32-bit DUN carry. */
        {
            .sdus = UFS_CRYPTO_SDUS_512,
            .key_seed = 0x90a0b0c0,
            .lba = 128,
            .dun = UINT64_C(0xffffffff),
        },
    };
    const uint8_t request_sense_cdb[UFS_CDB_SIZE] = { REQUEST_SENSE };
    g_autofree uint8_t *plaintext = g_malloc(TEST_TRANSFER_SIZE);
    g_autofree uint8_t *ciphertext = g_malloc(TEST_TRANSFER_SIZE);
    g_autofree uint8_t *expected = g_malloc(TEST_TRANSFER_SIZE);
    g_autofree uint8_t *recovered = g_malloc(TEST_TRANSFER_SIZE);
    UfsRegTestData *test_data = data;
    uint8_t cdb[UFS_CDB_SIZE];
    UfsScsiTestOptions options;
    UtpUpiuRsp rsp;
    enum UtpOcsCodes ocs;
    uint32_t hce = 0;

    ufs_init(obj, alloc);

    /* Clear the LU's initial unit attention before enabling crypto. */
    ocs = ufs_send_scsi_command(obj, 1, request_sense_cdb, NULL, 0,
                                recovered, PRD_ENTRY_DATA_SIZE, &rsp);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);

    hce = FIELD_DP32(hce, HCE, HCE, 1);
    hce = FIELD_DP32(hce, HCE, CGE, 1);
    ufs_wreg(obj, A_HCE, hce);

    for (size_t case_index = 0; case_index < ARRAY_SIZE(cases);
         case_index++) {
        const UfsCryptoIoCase *test_case = &cases[case_index];
        uint32_t plain_lba = 160 + case_index * 72;

        for (size_t i = 0; i < TEST_TRANSFER_SIZE; i++) {
            plaintext[i] = case_index * 0x51 + i * 29 + 7;
        }

        ufs_crypto_program_slot(obj, 0, test_case->sdus, 0,
                                test_case->key_seed);
        g_assert_true(ufs_crypto_cfg_is_enabled(obj, 0));

        ufs_crypto_build_rw10(cdb, WRITE_10, test_case->lba, TEST_BLOCKS);
        options = ufs_crypto_test_options(true, NULL);
        options.expected_data_len = TEST_TRANSFER_SIZE;
        options.prdt_data_len = TEST_TRANSFER_SIZE;
        options.dun = test_case->dun;
        ocs = ufs_send_scsi_command_full(obj, 1, cdb, plaintext,
                                         TEST_TRANSFER_SIZE, NULL, 0, &rsp,
                                         &options);
        g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
        g_assert_cmpuint(rsp.header.scsi_status, ==, GOOD);

        /* Check the flushed raw image against an independent XTS operation. */
        ufs_crypto_calculate_expected(test_case->key_seed,
                                      ufs_crypto_sdus_bytes(test_case->sdus),
                                      test_case->dun, plaintext, expected,
                                      TEST_TRANSFER_SIZE);
        ufs_flush_lun(obj, 1);
        ufs_read_backing(test_data,
                         (uint64_t)test_case->lba * PRD_ENTRY_DATA_SIZE,
                         ciphertext, TEST_TRANSFER_SIZE);
        g_assert_cmpmem(ciphertext, TEST_TRANSFER_SIZE,
                        expected, TEST_TRANSFER_SIZE);
        g_assert_cmpint(memcmp(ciphertext, plaintext, TEST_TRANSFER_SIZE),
                        !=, 0);

        /* The unencrypted fast path also observes backend ciphertext. */
        ufs_crypto_build_rw10(cdb, READ_10, test_case->lba, TEST_BLOCKS);
        memset(ciphertext, 0, TEST_TRANSFER_SIZE);
        ocs = ufs_send_scsi_command(obj, 1, cdb, NULL, 0, ciphertext,
                                    TEST_TRANSFER_SIZE, &rsp);
        g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
        g_assert_cmpuint(rsp.header.scsi_status, ==, GOOD);
        g_assert_cmpmem(ciphertext, TEST_TRANSFER_SIZE,
                        expected, TEST_TRANSFER_SIZE);

        options = ufs_crypto_test_options(false, NULL);
        options.expected_data_len = TEST_TRANSFER_SIZE;
        options.prdt_data_len = TEST_TRANSFER_SIZE;
        options.dun = test_case->dun;
        ocs = ufs_send_scsi_command_full(obj, 1, cdb, NULL, 0, recovered,
                                         TEST_TRANSFER_SIZE, &rsp, &options);
        g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
        g_assert_cmpuint(rsp.header.scsi_status, ==, GOOD);
        g_assert_cmpmem(recovered, TEST_TRANSFER_SIZE,
                        plaintext, TEST_TRANSFER_SIZE);

        /* A different DUN must not recover the original plaintext. */
        options.dun++;
        ocs = ufs_send_scsi_command_full(obj, 1, cdb, NULL, 0, recovered,
                                         TEST_TRANSFER_SIZE, &rsp, &options);
        g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
        g_assert_cmpuint(rsp.header.scsi_status, ==, GOOD);
        g_assert_cmpint(memcmp(recovered, plaintext, TEST_TRANSFER_SIZE),
                        !=, 0);

        /* A different key must not recover the original plaintext either. */
        ufs_crypto_program_slot(obj, 0, test_case->sdus, 0,
                                test_case->key_seed ^ 0xa5a5a5a5);
        options.dun = test_case->dun;
        ocs = ufs_send_scsi_command_full(obj, 1, cdb, NULL, 0, recovered,
                                         TEST_TRANSFER_SIZE, &rsp, &options);
        g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
        g_assert_cmpuint(rsp.header.scsi_status, ==, GOOD);
        g_assert_cmpint(memcmp(recovered, plaintext, TEST_TRANSFER_SIZE),
                        !=, 0);

        /* Unencrypted traffic remains byte-for-byte direct in both ways. */
        ufs_crypto_build_rw10(cdb, WRITE_10, plain_lba, TEST_BLOCKS);
        ocs = ufs_send_scsi_command(obj, 1, cdb, plaintext,
                                    TEST_TRANSFER_SIZE, NULL, 0, &rsp);
        g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
        g_assert_cmpuint(rsp.header.scsi_status, ==, GOOD);
        ufs_flush_lun(obj, 1);
        ufs_read_backing(test_data,
                         (uint64_t)plain_lba * PRD_ENTRY_DATA_SIZE,
                         recovered, TEST_TRANSFER_SIZE);
        g_assert_cmpmem(recovered, TEST_TRANSFER_SIZE,
                        plaintext, TEST_TRANSFER_SIZE);

        ufs_crypto_build_rw10(cdb, READ_10, plain_lba, TEST_BLOCKS);
        memset(recovered, 0, TEST_TRANSFER_SIZE);
        ocs = ufs_send_scsi_command(obj, 1, cdb, NULL, 0, recovered,
                                    TEST_TRANSFER_SIZE, &rsp);
        g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
        g_assert_cmpuint(rsp.header.scsi_status, ==, GOOD);
        g_assert_cmpmem(recovered, TEST_TRANSFER_SIZE,
                        plaintext, TEST_TRANSFER_SIZE);
    }

    ufs_exit(obj, alloc);
}

static void ufstest_crypto_fragmented_prdt(void *obj, void *data,
                                           QGuestAllocator *alloc)
{
    static const uint32_t prd_512[] = {
        127, 385, 127, 385, 127, 385, 127, 385,
        127, 385, 127, 385, 127, 385, 127, 385,
    };
    static const uint32_t prd_4096[] = {
        127, 385, 1000, 500, 800, 900, 384,
    };
    static const struct {
        uint8_t sdus;
        uint32_t key_seed;
        uint32_t lba;
        uint64_t dun;
        const uint32_t *prd_lengths;
        uint16_t prd_lengths_count;
    } cases[] = {
        {
            .sdus = UFS_CRYPTO_SDUS_512,
            .key_seed = 0x10203040,
            .lba = 304,
            .dun = UINT64_C(0x0123456789abcdef),
            .prd_lengths = prd_512,
            .prd_lengths_count = ARRAY_SIZE(prd_512),
        },
        {
            .sdus = UFS_CRYPTO_SDUS_4096,
            .key_seed = 0x50607080,
            .lba = 305,
            .dun = UINT64_C(0x1122334455667788),
            .prd_lengths = prd_4096,
            .prd_lengths_count = ARRAY_SIZE(prd_4096),
        },
    };
    const uint8_t request_sense_cdb[UFS_CDB_SIZE] = { REQUEST_SENSE };
    uint8_t plaintext[PRD_ENTRY_DATA_SIZE];
    uint8_t expected[PRD_ENTRY_DATA_SIZE];
    uint8_t recovered[PRD_ENTRY_DATA_SIZE];
    UfsRegTestData *test_data = data;
    UfsScsiTestOptions options;
    UtpUpiuRsp rsp;
    uint8_t cdb[UFS_CDB_SIZE];
    enum UtpOcsCodes ocs;
    uint32_t hce = 0;

    ufs_init(obj, alloc);
    ocs = ufs_send_scsi_command(obj, 1, request_sense_cdb, NULL, 0,
                                recovered, sizeof(recovered), &rsp);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);

    hce = FIELD_DP32(hce, HCE, HCE, 1);
    hce = FIELD_DP32(hce, HCE, CGE, 1);
    ufs_wreg(obj, A_HCE, hce);

    for (size_t case_index = 0; case_index < ARRAY_SIZE(cases);
         case_index++) {
        const uint32_t data_unit_size =
            ufs_crypto_sdus_bytes(cases[case_index].sdus);

        for (size_t i = 0; i < sizeof(plaintext); i++) {
            plaintext[i] = case_index * 0x53 + i * 31 + 11;
        }

        ufs_crypto_program_slot(obj, 0, cases[case_index].sdus, 0,
                                cases[case_index].key_seed);
        options = ufs_crypto_test_options(true, NULL);
        options.dun = cases[case_index].dun;
        options.prd_lengths = cases[case_index].prd_lengths;
        options.prd_lengths_count = cases[case_index].prd_lengths_count;
        ufs_crypto_build_rw10(cdb, WRITE_10, cases[case_index].lba, 1);
        ocs = ufs_send_scsi_command_full(obj, 1, cdb, plaintext,
                                         sizeof(plaintext), NULL, 0,
                                         &rsp, &options);
        g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
        g_assert_cmpuint(rsp.header.scsi_status, ==, GOOD);

        ufs_crypto_calculate_expected(cases[case_index].key_seed,
                                      data_unit_size,
                                      cases[case_index].dun,
                                      plaintext, expected,
                                      sizeof(expected));
        ufs_flush_lun(obj, 1);
        ufs_read_backing(test_data,
                         (uint64_t)cases[case_index].lba *
                             PRD_ENTRY_DATA_SIZE,
                         recovered, sizeof(recovered));
        g_assert_cmpmem(recovered, sizeof(recovered),
                        expected, sizeof(expected));

        options = ufs_crypto_test_options(false, NULL);
        options.dun = cases[case_index].dun;
        options.prd_lengths = cases[case_index].prd_lengths;
        options.prd_lengths_count = cases[case_index].prd_lengths_count;
        ufs_crypto_build_rw10(cdb, READ_10, cases[case_index].lba, 1);
        memset(recovered, 0, sizeof(recovered));
        ocs = ufs_send_scsi_command_full(obj, 1, cdb, NULL, 0, recovered,
                                         sizeof(recovered), &rsp, &options);
        g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
        g_assert_cmpuint(rsp.header.scsi_status, ==, GOOD);
        g_assert_cmpmem(recovered, sizeof(recovered),
                        plaintext, sizeof(plaintext));
    }

    ufs_exit(obj, alloc);
}

static void ufs_crypto_assert_single_completion(QUfs *ufs)
{
    uint32_t completion_mask;

    qtest_clock_step(ufs->dev.bus->qts, 100);
    if (ufs->support_mcq) {
        completion_mask = FIELD_DP32(0, IS, CQES, 1);
        g_assert_cmphex(ufs_rreg(ufs, ufs->cqdao[TEST_QID]), ==,
                        ufs_rreg(ufs, ufs->cqdao[TEST_QID] + 0x4));
    } else {
        completion_mask = FIELD_DP32(0, IS, UTRCS, 1);
        g_assert_cmphex(ufs_rreg(ufs, A_UTRLDBR), ==, 0);
    }
    g_assert_cmphex(ufs_rreg(ufs, A_IS) & completion_mask, ==, 0);
}

static void ufstest_crypto_backend_errors(void *obj, void *data,
                                          QGuestAllocator *alloc)
{
    enum {
        WRITE_ERROR_LBA = 320,
        READ_ERROR_LBA = 321,
    };
    const uint8_t request_sense_cdb[UFS_CDB_SIZE] = { REQUEST_SENSE };
    uint8_t payload[PRD_ENTRY_DATA_SIZE];
    uint8_t raw[PRD_ENTRY_DATA_SIZE];
    UfsRegTestData *test_data = data;
    UfsScsiTestOptions options;
    UtpUpiuRsp rsp;
    uint8_t cdb[UFS_CDB_SIZE];
    enum UtpOcsCodes ocs;
    uint32_t hce = 0;

    ufs_init(obj, alloc);
    ocs = ufs_send_scsi_command(obj, 1, request_sense_cdb, NULL, 0,
                                raw, sizeof(raw), &rsp);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);

    hce = FIELD_DP32(hce, HCE, HCE, 1);
    hce = FIELD_DP32(hce, HCE, CGE, 1);
    ufs_wreg(obj, A_HCE, hce);
    ufs_crypto_program_slot(obj, 0, UFS_CRYPTO_SDUS_4096, 0, 0x10203040);
    for (size_t i = 0; i < sizeof(payload); i++) {
        payload[i] = i * 37 + 13;
    }

    /* Backend errors are normal SCSI failures, with one UFS completion. */
    options = ufs_crypto_test_options(true, NULL);
    ufs_crypto_build_rw10(cdb, WRITE_10, WRITE_ERROR_LBA, 1);
    ocs = ufs_send_scsi_command_full(obj, 1, cdb, payload,
                                     sizeof(payload), NULL, 0,
                                     &rsp, &options);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp.header.scsi_status, ==, CHECK_CONDITION);
    ufs_crypto_assert_single_completion(obj);
    ufs_read_backing(test_data,
                     (uint64_t)WRITE_ERROR_LBA * PRD_ENTRY_DATA_SIZE,
                     raw, sizeof(raw));
    for (size_t i = 0; i < sizeof(raw); i++) {
        g_assert_cmphex(raw[i], ==, 0);
    }

    /* Seed the read-error sector without consuming the write error rule. */
    ufs_crypto_build_rw10(cdb, WRITE_10, READ_ERROR_LBA, 1);
    ocs = ufs_send_scsi_command(obj, 1, cdb, payload, sizeof(payload),
                                NULL, 0, &rsp);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp.header.scsi_status, ==, GOOD);

    options = ufs_crypto_test_options(false, NULL);
    ufs_crypto_build_rw10(cdb, READ_10, READ_ERROR_LBA, 1);
    memset(raw, 0xa5, sizeof(raw));
    ocs = ufs_send_scsi_command_full(obj, 1, cdb, NULL, 0, raw,
                                     sizeof(raw), &rsp, &options);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp.header.scsi_status, ==, CHECK_CONDITION);
    ufs_crypto_assert_single_completion(obj);
    g_assert_cmpuint(ufs_crypto_active_requests(obj), ==, 0);

    ufs_exit(obj, alloc);
}

static void ufstest_crypto_concurrent(void *obj, void *data,
                                      QGuestAllocator *alloc)
{
    enum {
        TEST_REQUESTS = 4,
        TEST_DATA_SIZE = PRD_ENTRY_DATA_SIZE,
        THROTTLE_PRIME_SIZE = 4 * PRD_ENTRY_DATA_SIZE,
    };
    const uint8_t request_sense_cdb[UFS_CDB_SIZE] = { REQUEST_SENSE };
    const uint8_t slots[TEST_REQUESTS] = { 0, 0, 1, 0 };
    const bool encrypted[TEST_REQUESTS] = { true, true, true, false };
    uint8_t plaintext[TEST_REQUESTS][TEST_DATA_SIZE];
    uint8_t recovered[TEST_REQUESTS][TEST_DATA_SIZE];
    uint8_t prime[THROTTLE_PRIME_SIZE] = { 0 };
    UfsAsyncScsiRequest async[TEST_REQUESTS];
    UtpUpiuRsp responses[TEST_REQUESTS];
    UfsScsiTestOptions options[TEST_REQUESTS];
    uint8_t cdb[UFS_CDB_SIZE];
    uint8_t sense[TEST_DATA_SIZE];
    UtpUpiuRsp rsp;
    enum UtpOcsCodes ocs;
    uint32_t hce = 0;
    QUfs *ufs = obj;

    ufs_init(obj, alloc);
    ocs = ufs_send_scsi_command(obj, 1, request_sense_cdb, NULL, 0,
                                sense, sizeof(sense), &rsp);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);

    hce = FIELD_DP32(hce, HCE, HCE, 1);
    hce = FIELD_DP32(hce, HCE, CGE, 1);
    ufs_wreg(obj, A_HCE, hce);
    ufs_crypto_program_slot(obj, 0, UFS_CRYPTO_SDUS_4096, 0, 0x10203040);
    ufs_crypto_program_slot(obj, 1, UFS_CRYPTO_SDUS_4096, 0, 0x50607080);

    /* Consume the throttle budget before submitting the concurrent batch. */
    ufs_crypto_build_rw10(cdb, WRITE_10, 124, 4);
    ocs = ufs_send_scsi_command(obj, 1, cdb, prime, sizeof(prime),
                                NULL, 0, &rsp);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp.header.scsi_status, ==, GOOD);

    for (size_t i = 0; i < TEST_REQUESTS; i++) {
        for (size_t j = 0; j < TEST_DATA_SIZE; j++) {
            plaintext[i][j] = i * 0x43 + j * 19 + 3;
        }
        memset(recovered[i], 0, TEST_DATA_SIZE);
        ufs_crypto_build_rw10(cdb, WRITE_10, 128 + i, 1);
        options[i] = ufs_crypto_test_options(true, NULL);
        options[i].cci = slots[i];
        options[i].dun = UINT64_C(0x1020304050607000) + i * 17;
        ufs_prepare_scsi_request_async(
            ufs, &async[i], i, ufs->support_mcq ? i : 0, 1, cdb,
            plaintext[i], NULL, TEST_DATA_SIZE,
            encrypted[i] ? &options[i] : NULL);
    }
    for (size_t i = 0; i < TEST_REQUESTS; i++) {
        ufs_submit_scsi_request_async(ufs, &async[i]);
    }

    /* The throttled backend holds both same-slot and different-slot I/O. */
    ufs_wait_for_crypto_active_min(ufs, 2);
    for (size_t i = 0; i < TEST_REQUESTS; i++) {
        qtest_clock_step(ufs->dev.bus->qts, 1100 * SCALE_MS);
        ocs = ufs_finish_scsi_request_async(ufs, &async[i], &responses[i]);
        g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
        g_assert_cmpuint(responses[i].header.scsi_status, ==, GOOD);
    }
    g_assert_cmpuint(ufs_crypto_active_requests(ufs), ==, 0);

    for (size_t i = 0; i < TEST_REQUESTS; i++) {
        ufs_crypto_build_rw10(cdb, READ_10, 128 + i, 1);
        options[i] = ufs_crypto_test_options(false, NULL);
        options[i].cci = slots[i];
        options[i].dun = UINT64_C(0x1020304050607000) + i * 17;
        ufs_prepare_scsi_request_async(
            ufs, &async[i], i, ufs->support_mcq ? i : 0, 1, cdb,
            NULL, recovered[i], TEST_DATA_SIZE,
            encrypted[i] ? &options[i] : NULL);
    }
    for (size_t i = 0; i < TEST_REQUESTS; i++) {
        ufs_submit_scsi_request_async(ufs, &async[i]);
    }
    for (size_t i = 0; i < TEST_REQUESTS; i++) {
        ocs = ufs_finish_scsi_request_async(ufs, &async[i], &responses[i]);
        g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
        g_assert_cmpuint(responses[i].header.scsi_status, ==, GOOD);
        g_assert_cmpmem(recovered[i], TEST_DATA_SIZE,
                        plaintext[i], TEST_DATA_SIZE);
    }

    ufs_exit(obj, alloc);
}

static void ufstest_crypto_resource_limit(void *obj, void *data,
                                          QGuestAllocator *alloc)
{
    enum {
        TEST_REQUESTS = UFS_TEST_MAX_ACTIVE_CRYPTO_REQUESTS + 1,
        THROTTLE_PRIME_SIZE = 4 * PRD_ENTRY_DATA_SIZE,
    };
    const uint8_t request_sense_cdb[UFS_CDB_SIZE] = { REQUEST_SENSE };
    uint8_t payload[PRD_ENTRY_DATA_SIZE];
    uint8_t prime[THROTTLE_PRIME_SIZE];
    UfsAsyncScsiRequest async[TEST_REQUESTS];
    UfsScsiTestOptions options;
    UtpUpiuRsp rsp;
    uint8_t cdb[UFS_CDB_SIZE];
    enum UtpOcsCodes ocs;
    uint32_t hce = 0;
    QUfs *ufs = obj;

    ufs_init(ufs, alloc);
    ocs = ufs_send_scsi_command(ufs, 1, request_sense_cdb, NULL, 0,
                                payload, sizeof(payload), &rsp);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);

    hce = FIELD_DP32(hce, HCE, HCE, 1);
    hce = FIELD_DP32(hce, HCE, CGE, 1);
    ufs_wreg(ufs, A_HCE, hce);
    ufs_crypto_program_slot(ufs, 0, UFS_CRYPTO_SDUS_4096, 0, 0x10203040);
    memset(payload, 0x3c, sizeof(payload));
    memset(prime, 0xc3, sizeof(prime));

    /* Leave no initial write budget for the encrypted request batch. */
    ufs_crypto_build_rw10(cdb, WRITE_10, 396, 4);
    ocs = ufs_send_scsi_command(ufs, 1, cdb, prime, sizeof(prime),
                                NULL, 0, &rsp);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);

    options = ufs_crypto_test_options(true, NULL);
    for (size_t i = 0; i < TEST_REQUESTS; i++) {
        /* Keep each completion ring below its eight-entry wrap point. */
        uint8_t qid = i == UFS_TEST_MAX_ACTIVE_CRYPTO_REQUESTS ? 4 : i % 5;

        ufs_crypto_build_rw10(cdb, WRITE_10, 400 + i, 1);
        options.dun = i;
        ufs_prepare_scsi_request_async(ufs, &async[i], 0, qid, 1, cdb,
                                       payload, NULL, sizeof(payload),
                                       &options);
        ufs_submit_scsi_request_async(ufs, &async[i]);
    }

    ufs_wait_for_crypto_active(ufs, UFS_TEST_MAX_ACTIVE_CRYPTO_REQUESTS);
    ocs = ufs_finish_scsi_request_async(
        ufs, &async[UFS_TEST_MAX_ACTIVE_CRYPTO_REQUESTS], &rsp);
    g_assert_cmpuint(ocs, ==, UFS_OCS_GENERAL_CRYPTO_ERROR);
    g_assert_cmpuint(ufs_crypto_active_requests(ufs), ==,
                     UFS_TEST_MAX_ACTIVE_CRYPTO_REQUESTS);

    qtest_clock_step(ufs->dev.bus->qts, 1100 * SCALE_MS);
    for (size_t i = 0; i < UFS_TEST_MAX_ACTIVE_CRYPTO_REQUESTS; i++) {
        qtest_clock_step(ufs->dev.bus->qts, 300 * SCALE_MS);
        ocs = ufs_finish_scsi_request_async(ufs, &async[i], &rsp);
        g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
        g_assert_cmpuint(rsp.header.scsi_status, ==, GOOD);
    }
    g_assert_cmpuint(ufs_crypto_active_requests(ufs), ==, 0);

    ufs_exit(ufs, alloc);
}

static void ufs_crypto_submit_delayed_write(
    QUfs *ufs, UfsAsyncScsiRequest *async, uint32_t lba, uint64_t dun,
    const uint8_t data[PRD_ENTRY_DATA_SIZE])
{
    uint8_t cdb[UFS_CDB_SIZE];
    UfsScsiTestOptions options = ufs_crypto_test_options(true, NULL);

    ufs_crypto_build_rw10(cdb, WRITE_10, lba, 1);
    options.dun = dun;
    ufs_prepare_scsi_request_async(ufs, async, 1, 0, 1, cdb, data, NULL,
                                   PRD_ENTRY_DATA_SIZE, &options);
    ufs_submit_scsi_request_async(ufs, async);
    ufs_wait_for_crypto_active(ufs, 1);
    g_assert_false(ufs_scsi_request_async_complete(ufs, async));
}

static void ufs_crypto_read_block(QUfs *ufs, uint32_t lba, uint64_t dun,
                                  uint8_t data[PRD_ENTRY_DATA_SIZE])
{
    uint8_t cdb[UFS_CDB_SIZE];
    UfsScsiTestOptions options = ufs_crypto_test_options(false, NULL);
    UtpUpiuRsp rsp;
    enum UtpOcsCodes ocs;

    ufs_crypto_build_rw10(cdb, READ_10, lba, 1);
    options.dun = dun;
    ocs = ufs_send_scsi_command_full(ufs, 1, cdb, NULL, 0, data,
                                     PRD_ENTRY_DATA_SIZE, &rsp, &options);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp.header.scsi_status, ==, GOOD);
}

static void ufstest_crypto_rekey_inflight(void *obj, void *data,
                                          QGuestAllocator *alloc)
{
    enum {
        OLD_KEY_SEED = 0x10203040,
        NEW_KEY_SEED = 0x50607080,
    };
    const uint8_t request_sense_cdb[UFS_CDB_SIZE] = { REQUEST_SENSE };
    const uint64_t duns[] = {
        UINT64_C(0x1020304050607080),
        UINT64_C(0x1122334455667788),
        UINT64_C(0x8877665544332211),
    };
    uint8_t plaintext[3][PRD_ENTRY_DATA_SIZE];
    uint8_t recovered[PRD_ENTRY_DATA_SIZE];
    uint8_t prime[4 * PRD_ENTRY_DATA_SIZE] = { 0 };
    UfsAsyncScsiRequest async;
    UfsScsiTestOptions options;
    UtpUpiuRsp rsp;
    uint8_t cdb[UFS_CDB_SIZE];
    enum UtpOcsCodes ocs;
    uint32_t hce = 0;
    QUfs *ufs = obj;

    ufs_init(obj, alloc);
    ocs = ufs_send_scsi_command(obj, 1, request_sense_cdb, NULL, 0,
                                recovered, sizeof(recovered), &rsp);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);

    hce = FIELD_DP32(hce, HCE, HCE, 1);
    hce = FIELD_DP32(hce, HCE, CGE, 1);
    ufs_wreg(obj, A_HCE, hce);
    ufs_crypto_program_slot(obj, 0, UFS_CRYPTO_SDUS_4096, 0, OLD_KEY_SEED);

    for (size_t i = 0; i < ARRAY_SIZE(plaintext); i++) {
        for (size_t j = 0; j < sizeof(plaintext[i]); j++) {
            plaintext[i][j] = i * 0x61 + j * 23 + 9;
        }
    }

    /* Consume the throttle budget so each following write stays in flight. */
    ufs_crypto_build_rw10(cdb, WRITE_10, 236, 4);
    ocs = ufs_send_scsi_command(obj, 1, cdb, prime, sizeof(prime),
                                NULL, 0, &rsp);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);

    ufs_crypto_submit_delayed_write(obj, &async, 240, duns[0], plaintext[0]);
    ufs_crypto_program_slot(obj, 0, UFS_CRYPTO_SDUS_4096, 0, NEW_KEY_SEED);
    g_assert_cmpuint(ufs_crypto_active_requests(obj), ==, 1);
    qtest_clock_step(ufs->dev.bus->qts, 1100 * SCALE_MS);
    ocs = ufs_finish_scsi_request_async(obj, &async, &rsp);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(ufs_crypto_active_requests(obj), ==, 0);

    /* The completed write used its old snapshot, not the reprogrammed slot. */
    ufs_crypto_read_block(obj, 240, duns[0], recovered);
    g_assert_cmpint(memcmp(recovered, plaintext[0], sizeof(recovered)), !=, 0);
    ufs_crypto_program_slot(obj, 0, UFS_CRYPTO_SDUS_4096, 0, OLD_KEY_SEED);
    ufs_crypto_read_block(obj, 240, duns[0], recovered);
    g_assert_cmpmem(recovered, sizeof(recovered),
                    plaintext[0], sizeof(plaintext[0]));

    /* A request submitted after reprogramming snapshots the new key. */
    ufs_crypto_program_slot(obj, 0, UFS_CRYPTO_SDUS_4096, 0, NEW_KEY_SEED);
    ufs_crypto_submit_delayed_write(obj, &async, 241, duns[1], plaintext[1]);
    ufs_crypto_evict_slot(obj, 0);
    g_assert_cmpuint(ufs_crypto_active_requests(obj), ==, 1);
    options = ufs_crypto_test_options(false, NULL);
    ufs_crypto_build_rw10(cdb, READ_10, 241, 1);
    ufs_crypto_assert_request_ocs(obj, 1, cdb, &options,
                                  UFS_OCS_INVALID_CRYPTO_CONFIG);
    qtest_clock_step(ufs->dev.bus->qts, 1100 * SCALE_MS);
    ocs = ufs_finish_scsi_request_async(obj, &async, &rsp);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    ufs_crypto_program_slot(obj, 0, UFS_CRYPTO_SDUS_4096, 0, NEW_KEY_SEED);
    ufs_crypto_read_block(obj, 241, duns[1], recovered);
    g_assert_cmpmem(recovered, sizeof(recovered),
                    plaintext[1], sizeof(plaintext[1]));

    /* This controller's HCE reset cancels requests and erases snapshots. */
    ufs_crypto_submit_delayed_write(obj, &async, 242, duns[2], plaintext[2]);
    ufs_wreg(obj, A_HCE, 0);
    g_assert_cmpuint(ufs_crypto_active_requests(obj), ==, 0);
    ufs_crypto_assert_slots_cleared(obj);
    g_assert_cmphex(ufs_rreg(obj, A_UTRLDBR), ==, 0);
    g_assert_cmphex(ufs_rreg(obj, A_UTRLCNR), ==, 0);
    g_assert_cmphex(ufs_rreg(obj, A_IS), ==, 0);
    qtest_clock_step(ufs->dev.bus->qts, 1100 * SCALE_MS);
    g_assert_cmphex(ufs_rreg(obj, A_UTRLCNR), ==, 0);
    g_assert_cmphex(ufs_rreg(obj, A_IS), ==, 0);

    /* Host software rebuilds its queues after reset; no old request returns. */
    ufs_exit(obj, alloc);
    ufs->enabled = false;
    ufs_init(obj, alloc);
    ufs_wreg(obj, A_HCE, hce);
    options = ufs_crypto_test_options(false, NULL);
    ufs_crypto_build_rw10(cdb, READ_10, 242, 1);
    ufs_crypto_assert_request_ocs(obj, 1, cdb, &options,
                                  UFS_OCS_INVALID_CRYPTO_CONFIG);
    ufs_crypto_program_slot(obj, 0, UFS_CRYPTO_SDUS_4096, 0, NEW_KEY_SEED);
    options = ufs_crypto_test_options(true, NULL);
    options.dun = duns[2];
    ufs_crypto_build_rw10(cdb, WRITE_10, 242, 1);
    ocs = ufs_send_scsi_command_full(obj, 1, cdb, plaintext[2],
                                    sizeof(plaintext[2]), NULL, 0, &rsp,
                                    &options);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    ufs_crypto_read_block(obj, 242, duns[2], recovered);
    g_assert_cmpmem(recovered, sizeof(recovered),
                    plaintext[2], sizeof(plaintext[2]));
    g_assert_cmpuint(ufs_crypto_active_requests(obj), ==, 0);

    ufs_exit(obj, alloc);
}

static void ufs_crypto_assert_controlled_ocs(enum UtpOcsCodes ocs)
{
    switch (ocs) {
    case UFS_OCS_SUCCESS:
    case UFS_OCS_INVALID_CMD_TABLE_ATTR:
    case UFS_OCS_INVALID_PRDT_ATTR:
    case UFS_OCS_MISMATCH_DATA_BUF_SIZE:
    case UFS_OCS_MISMATCH_RESP_UPIU_SIZE:
    case UFS_OCS_INVALID_CRYPTO_CONFIG:
    case UFS_OCS_GENERAL_CRYPTO_ERROR:
        return;
    default:
        g_error("unexpected OCS 0x%x from malicious crypto request", ocs);
    }
}

static void ufstest_crypto_malicious_input(void *obj, void *data,
                                           QGuestAllocator *alloc)
{
    const uint8_t request_sense_cdb[UFS_CDB_SIZE] = { REQUEST_SENSE };
    g_autoptr(GRand) random = g_rand_new_with_seed(0x55465339);
    uint8_t payload[PRD_ENTRY_DATA_SIZE];
    uint8_t cdb[UFS_CDB_SIZE];
    UfsScsiTestOptions options;
    UtpUpiuRsp rsp;
    enum UtpOcsCodes ocs;
    uint32_t hce = 0;

    ufs_init(obj, alloc);
    ocs = ufs_send_scsi_command(obj, 1, request_sense_cdb, NULL, 0,
                                payload, sizeof(payload), &rsp);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);

    hce = FIELD_DP32(hce, HCE, HCE, 1);
    hce = FIELD_DP32(hce, HCE, CGE, 1);
    ufs_wreg(obj, A_HCE, hce);

    /* Configuration dwords are write-only except for the sanitized commit. */
    for (unsigned i = 0; i < 128; i++) {
        unsigned slot = g_rand_int_range(random, 0, UFS_CRYPTO_NUM_SLOTS);
        unsigned dword = g_rand_int_range(
            random, 0, UFS_CRYPTO_CONFIG_DWORD_COUNT);

        ufs_crypto_cfg_write(obj, slot, dword, g_rand_int(random));
        if (dword != UFS_CRYPTO_CONFIG_DWORD_INDEX) {
            g_assert_cmphex(ufs_crypto_cfg_read(obj, slot, dword), ==, 0);
        }
    }
    g_assert_cmphex(ufs_rreg(obj, UFS_CRYPTO_CONFIG_BASE - 4), ==, 0);
    g_assert_cmphex(ufs_rreg(
        obj, UFS_CRYPTO_CONFIG_BASE +
             UFS_CRYPTO_NUM_SLOTS * UFS_CRYPTO_CONFIG_ENTRY_SIZE), ==, 0);
    ufs_crypto_program_slot(obj, 0, UFS_CRYPTO_SDUS_4096, 0, 0x10203040);

    memset(payload, 0x5a, sizeof(payload));
    ufs_crypto_build_rw10(cdb, WRITE_10, 300, 1);

    /* Exercise every possible eight-bit crypto configuration index. */
    for (unsigned cci = 0; cci <= UINT8_MAX; cci++) {
        options = ufs_crypto_test_options(true, NULL);
        options.cci = cci;
        options.dun = cci;
        ocs = ufs_send_scsi_command_full(obj, 1, cdb, payload,
                                         sizeof(payload), NULL, 0,
                                         &rsp, &options);
        if (cci == 0) {
            g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
        } else {
            g_assert_cmpuint(ocs, ==, UFS_OCS_INVALID_CRYPTO_CONFIG);
        }
    }

    /* Extreme PRDT counts, offsets, addresses, and byte counts stay bounded. */
    options = ufs_crypto_test_options(true, NULL);
    options.override_prdt_length = true;
    options.prdt_length = 0;
    ocs = ufs_send_scsi_command_full(obj, 1, cdb, payload,
                                     sizeof(payload), NULL, 0,
                                     &rsp, &options);
    ufs_crypto_assert_controlled_ocs(ocs);

    options = ufs_crypto_test_options(true, NULL);
    options.override_prdt_length = true;
    options.prdt_length = UINT16_MAX;
    options.override_prdt_offset = true;
    options.prdt_offset = UINT16_MAX;
    ocs = ufs_send_scsi_command_full(obj, 1, cdb, payload,
                                     sizeof(payload), NULL, 0,
                                     &rsp, &options);
    ufs_crypto_assert_controlled_ocs(ocs);

    for (size_t i = 0; i < 3; i++) {
        static const uint32_t sizes[] = { 0, 0x3ffff, UINT32_MAX };

        options = ufs_crypto_test_options(true, NULL);
        options.override_prd_size = true;
        options.prd_size = sizes[i];
        ocs = ufs_send_scsi_command_full(obj, 1, cdb, payload,
                                         sizeof(payload), NULL, 0,
                                         &rsp, &options);
        ufs_crypto_assert_controlled_ocs(ocs);
    }

    options = ufs_crypto_test_options(true, NULL);
    options.invalid_prdt_dma = true;
    ocs = ufs_send_scsi_command_full(obj, 1, cdb, payload,
                                     sizeof(payload), NULL, 0,
                                     &rsp, &options);
    g_assert_cmpuint(ocs, ==, UFS_OCS_GENERAL_CRYPTO_ERROR);

    /* Deterministically fuzz UTRD, UPIU, direction, length, and DUN fields. */
    for (unsigned i = 0; i < 64; i++) {
        static const uint32_t directions[] = {
            UFS_UTP_NO_DATA_TRANSFER,
            UFS_UTP_HOST_TO_DEVICE,
            UFS_UTP_DEVICE_TO_HOST,
            3u << UFS_UTRD_DATA_DIRECTION_SHIFT,
        };
        static const uint32_t lengths[] = {
            0, 1, PRD_ENTRY_DATA_SIZE - 1,
            PRD_ENTRY_DATA_SIZE, PRD_ENTRY_DATA_SIZE * 2,
            UINT32_MAX,
        };

        options = ufs_crypto_test_options(true, NULL);
        options.command_type = g_rand_int_range(random, 0, 16);
        options.cci = g_rand_int_range(random, 0, 256);
        options.data_direction = directions[
            g_rand_int_range(random, 0, ARRAY_SIZE(directions))];
        options.upiu_flags = g_rand_int(random) &
            (UFS_UPIU_CMD_FLAGS_READ | UFS_UPIU_CMD_FLAGS_WRITE);
        options.expected_data_len = lengths[
            g_rand_int_range(random, 0, ARRAY_SIZE(lengths))];
        options.dun = i & 1 ? UINT64_MAX - i : g_rand_int(random);
        options.upiu_data_segment_length = g_rand_int(random);
        options.utrd_dword0_xor = g_rand_int(random) &
            ~UFS_UTP_REQ_DESC_INT_CMD;
        ocs = ufs_send_scsi_command_full(obj, 1, cdb, payload,
                                         sizeof(payload), NULL, 0,
                                         &rsp, &options);
        ufs_crypto_assert_controlled_ocs(ocs);
    }

    g_assert_cmpuint(ufs_crypto_active_requests(obj), ==, 0);
    ufs_exit(obj, alloc);
}

static void ufstest_acpi_eject(void *obj, void *data, QGuestAllocator *alloc)
{
    QUfs *ufs = obj;
    QTestState *qts = ufs->dev.bus->qts;

    qtest_outl(qts, ACPI_PCIHP_ADDR + PCI_EJ_BASE, 1 << 4);
    qtest_qmp_assert_success(qts, "{ 'execute': 'query-status' }");
    g_usleep(3 * G_USEC_PER_SEC);
    qtest_qmp_assert_success(qts, "{ 'execute': 'query-status' }");
}

static void ufstest_init(void *obj, void *data, QGuestAllocator *alloc)
{
    QUfs *ufs = obj;

    uint8_t buf[4096] = { 0 };
    const uint8_t report_luns_cdb[UFS_CDB_SIZE] = {
        /* allocation length 4096 */
        REPORT_LUNS, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x00,        0x00, 0x10, 0x00, 0x00, 0x00
    };
    const uint8_t test_unit_ready_cdb[UFS_CDB_SIZE] = {
        TEST_UNIT_READY,
    };
    const uint8_t request_sense_cdb[UFS_CDB_SIZE] = {
        REQUEST_SENSE,
    };
    enum UtpOcsCodes ocs;
    UtpUpiuRsp rsp_upiu;

    ufs_init(ufs, alloc);

    /* Check REPORT_LUNS */
    ocs = ufs_send_scsi_command(ufs, 0, report_luns_cdb, NULL, 0, buf,
                                sizeof(buf), &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.scsi_status, ==, GOOD);
    /* LUN LIST LENGTH should be 8, in big endian */
    g_assert_cmpuint(buf[3], ==, 8);
    /* There is one logical unit whose lun is 0 */
    g_assert_cmpuint(buf[9], ==, 0);

    /* UFS device initialization clears the generic SCSI power-on UA. */
    ocs = ufs_send_scsi_command(ufs, 0, request_sense_cdb, NULL, 0, buf,
                                sizeof(buf), &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.scsi_status, ==, GOOD);

    /* Check TEST_UNIT_READY */
    ocs = ufs_send_scsi_command(ufs, 0, test_unit_ready_cdb, NULL, 0, NULL, 0,
                                &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.scsi_status, ==, GOOD);

    ufs_exit(ufs, alloc);
}

static void ufstest_read_write(void *obj, void *data, QGuestAllocator *alloc)
{
    QUfs *ufs = obj;
    uint8_t read_buf[4096] = { 0 };
    uint8_t write_buf[4096] = { 0 };
    const uint8_t read_capacity_cdb[UFS_CDB_SIZE] = {
        /* allocation length 4096 */
        SERVICE_ACTION_IN_16,
        SAI_READ_CAPACITY_16,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x10,
        0x00,
        0x00,
        0x00
    };
    const uint8_t request_sense_cdb[UFS_CDB_SIZE] = {
        REQUEST_SENSE,
    };
    const uint8_t read_cdb[UFS_CDB_SIZE] = {
        /* READ(10) to LBA 0, transfer length 1 */
        READ_10, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x01, 0x00
    };
    const uint8_t write_cdb[UFS_CDB_SIZE] = {
        /* WRITE(10) to LBA 0, transfer length 1 */
        WRITE_10, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x01, 0x00
    };
    uint32_t block_size;
    enum UtpOcsCodes ocs;
    UtpUpiuRsp rsp_upiu;
    const int test_lun = 1;

    ufs_init(ufs, alloc);

    /* UFS device initialization has already cleared Unit Attention. */
    ocs = ufs_send_scsi_command(ufs, test_lun, request_sense_cdb, NULL, 0,
                                read_buf, sizeof(read_buf), &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.scsi_status, ==, GOOD);

    /* Read capacity */
    ocs = ufs_send_scsi_command(ufs, test_lun, read_capacity_cdb, NULL, 0,
                                read_buf, sizeof(read_buf), &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.scsi_status, ==,
                     UFS_COMMAND_RESULT_SUCCESS);
    block_size = ldl_be_p(&read_buf[8]);
    g_assert_cmpuint(block_size, ==, 4096);

    /* Write data */
    memset(write_buf, 0xab, block_size);
    ocs = ufs_send_scsi_command(ufs, test_lun, write_cdb, write_buf, block_size,
                                NULL, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.scsi_status, ==,
                     UFS_COMMAND_RESULT_SUCCESS);

    /* Read data and verify */
    ocs = ufs_send_scsi_command(ufs, test_lun, read_cdb, NULL, 0, read_buf,
                                block_size, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.scsi_status, ==,
                     UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpint(memcmp(read_buf, write_buf, block_size), ==, 0);

    ufs_exit(ufs, alloc);
}

static void ufstest_crypto_rejected(void *obj, void *data,
                                    QGuestAllocator *alloc)
{
    QUfs *ufs = obj;
    uint8_t original[4096], changed[4096], actual[4096], zero[4096] = { 0 };
    const uint8_t sense[UFS_CDB_SIZE] = { REQUEST_SENSE };
    const uint8_t read_cdb[UFS_CDB_SIZE] = { READ_10, 0, 0, 0, 0, 0, 0, 0, 1 };
    const uint8_t write_cdb[UFS_CDB_SIZE] = { WRITE_10, 0, 0, 0, 0, 0, 0, 0, 1 };
    UtpUpiuRsp response;
    enum UtpOcsCodes ocs;
    uint32_t crypto = UFS_UTP_REQ_DESC_CRYPTO_ENABLE_CMD;

    memset(original, 0x5a, sizeof(original));
    memset(changed, 0xa5, sizeof(changed));
    ufs_init(ufs, alloc);
    g_assert_false(FIELD_EX32(ufs_rreg(ufs, A_CAP), CAP, CS));
    ocs = ufs_send_scsi_command(ufs, 1, sense, NULL, 0,
                               actual, sizeof(actual), &response);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    ocs = ufs_send_scsi_command(ufs, 1, write_cdb,
                               original, sizeof(original), NULL, 0, &response);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(response.header.scsi_status, ==, GOOD);

    ocs = ufs_send_scsi_command_flags(ufs, 1, write_cdb,
                                     changed, sizeof(changed), NULL, 0,
                                     &response, crypto);
    g_assert_cmpuint(ocs, ==, UFS_OCS_INVALID_CRYPTO_CONFIG);
    ocs = ufs_send_scsi_command(ufs, 1, read_cdb, NULL, 0,
                               actual, sizeof(actual), &response);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpmem(actual, sizeof(actual), original, sizeof(original));
    ocs = ufs_send_scsi_command_flags(ufs, 1, read_cdb, NULL, 0,
                                     actual, sizeof(actual), &response, crypto);
    g_assert_cmpuint(ocs, ==, UFS_OCS_INVALID_CRYPTO_CONFIG);
    /* The helper initialized the guest buffer to zero; no read DMA occurred. */
    g_assert_cmpmem(actual, sizeof(actual), zero, sizeof(zero));

    /* Invalid PRDT/response locations cannot block a transport error. */
    UtpTransferReqDesc bad = ufs_build_req_utrd(ufs->cmd_desc_addr,
                                              UFS_UTP_HOST_TO_DEVICE, 1);
    UtpUpiuHeader header = { .trans_type = UFS_UPIU_TRANSACTION_COMMAND,
                            .lun = 1, .task_tag = 0x67 };
    qtest_memwrite(ufs->dev.bus->qts, ufs->cmd_desc_addr,
                   &header, sizeof(header));
    bad.header.dword_0 |= cpu_to_le32(crypto);
    bad.prd_table_offset = cpu_to_le16(UINT16_MAX);
    bad.response_upiu_offset = cpu_to_le16(UINT16_MAX);
    /* Legacy does not need a UPIU header to complete its UTRD. */
    if (!ufs->support_mcq) {
        bad.command_desc_base_addr_hi = cpu_to_le32(0xdeadbeef);
    }
    ocs = ufs_send_transfer_request_sync(ufs, 1, &bad);
    g_assert_cmpuint(ocs, ==, UFS_OCS_INVALID_CRYPTO_CONFIG);

    /* The same queue remains usable for ordinary I/O after every rejection. */
    ocs = ufs_send_scsi_command(ufs, 1, write_cdb,
                               changed, sizeof(changed), NULL, 0, &response);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    ocs = ufs_send_scsi_command(ufs, 1, read_cdb, NULL, 0,
                               actual, sizeof(actual), &response);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpmem(actual, sizeof(actual), changed, sizeof(changed));
    ufs_exit(ufs, alloc);
}

static void ufstest_no_prdt(void *obj, void *data, QGuestAllocator *alloc)
{
    QUfs *ufs = obj;
    uint8_t buf[4096];
    const uint8_t test_unit_ready_cdb[UFS_CDB_SIZE] = { TEST_UNIT_READY };
    const uint8_t inquiry_cdb[UFS_CDB_SIZE] = {
        /* INQUIRY, allocation length 36 */
        INQUIRY, 0x00, 0x00, 0x00, 0x24
    };
    const uint8_t write_cdb[UFS_CDB_SIZE] = {
        /* WRITE(10) to LBA 0, transfer length 1 */
        WRITE_10, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x01, 0x00
    };
    enum UtpOcsCodes ocs;
    UtpUpiuRsp rsp_upiu;
    const int test_lun = 1;

    ufs_init(ufs, alloc);

    /* Device initialization has cleared UA; a no-data command needs no PRDT. */
    ocs = ufs_send_scsi_command(ufs, test_lun, test_unit_ready_cdb,
                                NULL, 0, NULL, 0,
                                &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.scsi_status, ==, GOOD);

    /* Commands that move data but come without a PRDT fail */
    ocs = ufs_send_scsi_command(ufs, test_lun, inquiry_cdb, NULL, 0, NULL, 0,
                                &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_MISMATCH_DATA_BUF_SIZE);

    ocs = ufs_send_scsi_command(ufs, test_lun, write_cdb, NULL, 0, NULL, 0,
                                &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_MISMATCH_DATA_BUF_SIZE);

    /* The logical unit keeps working */
    ocs = ufs_send_scsi_command(ufs, test_lun, inquiry_cdb, NULL, 0, buf, 0x24,
                                &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.scsi_status, ==, GOOD);
    g_assert_cmpuint(buf[0] & 0x1f, ==, TYPE_DISK);

    ufs_exit(ufs, alloc);
}

static void ufstest_sync_cache(void *obj, void *data, QGuestAllocator *alloc)
{
    QUfs *ufs = obj;
    uint8_t buf[4096];
    const uint8_t request_sense_cdb[UFS_CDB_SIZE] = {
        REQUEST_SENSE,
    };
    const uint8_t sync_cache_10_cdb[UFS_CDB_SIZE] = {
        SYNCHRONIZE_CACHE,
    };
    const uint8_t sync_cache_16_cdb[UFS_CDB_SIZE] = {
        SYNCHRONIZE_CACHE_16,
    };
    const uint8_t sync_cache_16_immed_cdb[UFS_CDB_SIZE] = {
        SYNCHRONIZE_CACHE_16, 0x02 /* IMMED */
    };
    enum UtpOcsCodes ocs;
    UtpUpiuRsp rsp_upiu;
    const int test_lun = 1;

    ufs_init(ufs, alloc);

    /* Clear Unit Attention */
    ocs = ufs_send_scsi_command(ufs, test_lun, request_sense_cdb, NULL, 0,
                                buf, sizeof(buf), &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);

    ocs = ufs_send_scsi_command(ufs, test_lun, sync_cache_10_cdb, NULL, 0,
                                NULL, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.scsi_status, ==, GOOD);

    ocs = ufs_send_scsi_command(ufs, test_lun, sync_cache_16_cdb, NULL, 0,
                                NULL, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.scsi_status, ==, GOOD);

    ocs = ufs_send_scsi_command(ufs, test_lun, sync_cache_16_immed_cdb, NULL,
                                0, NULL, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.scsi_status, ==, GOOD);

    ufs_exit(ufs, alloc);
}

static void ufstest_long_prdt(void *obj, void *data, QGuestAllocator *alloc)
{
    QUfs *ufs = obj;
    const uint8_t request_sense_cdb[UFS_CDB_SIZE] = {
        REQUEST_SENSE,
    };
    /* One block at LBA 0 and at LBA 1 */
    const uint8_t write_lba0_cdb[UFS_CDB_SIZE] = {
        WRITE_10, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x01, 0x00,
    };
    const uint8_t read_lba0_cdb[UFS_CDB_SIZE] = {
        READ_10, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x01, 0x00,
    };
    const uint8_t read_lba1_cdb[UFS_CDB_SIZE] = {
        READ_10, 0x00, 0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x01, 0x00,
    };
    /* Allocation length 36 */
    const uint8_t inquiry_cdb[UFS_CDB_SIZE] = {
        INQUIRY, 0x00, 0x00, 0x00, 0x24, 0x00,
    };
    uint8_t buf[2 * 4096];
    uint8_t zero_buf[4096] = { 0 };
    uint8_t write_buf[2 * 4096];
    UtpUpiuRsp rsp_upiu, write_rsp_upiu;
    enum UtpOcsCodes ocs;

    ufs_init(ufs, alloc);
    ocs = ufs_send_scsi_command(ufs, 1, request_sense_cdb, NULL, 0, buf, 4096,
                                &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);

    /* A one-block WRITE with a two-block PRDT writes one block */
    memset(write_buf, 0xa5, sizeof(write_buf));
    ocs = ufs_send_scsi_command(ufs, 1, write_lba0_cdb, write_buf,
                                sizeof(write_buf), NULL, 0, &write_rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(write_rsp_upiu.header.scsi_status, ==, GOOD);

    ocs = ufs_send_scsi_command(ufs, 1, read_lba1_cdb, NULL, 0, buf, 4096,
                                &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.scsi_status, ==, GOOD);
    g_assert_cmpmem(buf, 4096, zero_buf, sizeof(zero_buf));

    g_assert_cmpuint(write_rsp_upiu.header.flags, ==, UFS_UPIU_FLAG_UNDERFLOW);
    g_assert_cmpuint(be32_to_cpu(write_rsp_upiu.sr.residual_transfer_count),
                     ==, 4096);

    /* A one-block READ with a two-block PRDT reads one block */
    ocs = ufs_send_scsi_command(ufs, 1, read_lba0_cdb, NULL, 0, buf,
                                sizeof(buf), &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.scsi_status, ==, GOOD);
    g_assert_cmpuint(rsp_upiu.header.flags, ==, UFS_UPIU_FLAG_UNDERFLOW);
    g_assert_cmpuint(be32_to_cpu(rsp_upiu.sr.residual_transfer_count), ==,
                     4096);
    g_assert_cmpmem(buf, 4096, write_buf, 4096);

    /* A 36-byte INQUIRY with a 4 KiB PRDT reports the rest as a residual */
    ocs = ufs_send_scsi_command(ufs, 1, inquiry_cdb, NULL, 0, buf, 4096,
                                &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.scsi_status, ==, GOOD);
    g_assert_cmpuint(rsp_upiu.header.flags, ==, UFS_UPIU_FLAG_UNDERFLOW);
    g_assert_cmpuint(be32_to_cpu(rsp_upiu.sr.residual_transfer_count), ==,
                     4096 - 36);

    ufs_exit(ufs, alloc);
}

static void ufstest_short_prdt(void *obj, void *data, QGuestAllocator *alloc)
{
    QUfs *ufs = obj;
    const uint8_t request_sense_cdb[UFS_CDB_SIZE] = {
        REQUEST_SENSE,
    };
    /* Two blocks at LBA 2, and one */
    const uint8_t write_2_cdb[UFS_CDB_SIZE] = {
        WRITE_10, 0x00, 0x00, 0x00, 0x00, 0x02, 0x00, 0x00, 0x02, 0x00,
    };
    const uint8_t read_2_cdb[UFS_CDB_SIZE] = {
        READ_10, 0x00, 0x00, 0x00, 0x00, 0x02, 0x00, 0x00, 0x02, 0x00,
    };
    const uint8_t write_1_cdb[UFS_CDB_SIZE] = {
        WRITE_10, 0x00, 0x00, 0x00, 0x00, 0x02, 0x00, 0x00, 0x01, 0x00,
    };
    const uint8_t read_1_cdb[UFS_CDB_SIZE] = {
        READ_10, 0x00, 0x00, 0x00, 0x00, 0x02, 0x00, 0x00, 0x01, 0x00,
    };
    /* Allocation length 36 */
    const uint8_t inquiry_cdb[UFS_CDB_SIZE] = {
        INQUIRY, 0x00, 0x00, 0x00, 0x24, 0x00,
    };
    uint8_t buf[4096];
    uint8_t zero_buf[4096] = { 0 };
    uint8_t write_buf[4096];
    UtpUpiuRsp rsp_upiu;
    enum UtpOcsCodes ocs;

    ufs_init(ufs, alloc);
    ocs = ufs_send_scsi_command(ufs, 1, request_sense_cdb, NULL, 0, buf, 4096,
                                &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    memset(write_buf, 0x5a, sizeof(write_buf));

    /* A PRDT that describes less than the command moves fails */
    ocs = ufs_send_scsi_command(ufs, 1, write_2_cdb, write_buf,
                                sizeof(write_buf), NULL, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_MISMATCH_DATA_BUF_SIZE);
    ocs = ufs_send_scsi_command(ufs, 1, read_2_cdb, NULL, 0, buf, sizeof(buf),
                                &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_MISMATCH_DATA_BUF_SIZE);
    ocs = ufs_send_scsi_command(ufs, 1, inquiry_cdb, NULL, 0, buf, 16,
                                &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_MISMATCH_DATA_BUF_SIZE);

    /* The failed WRITE wrote nothing */
    ocs = ufs_send_scsi_command(ufs, 1, read_1_cdb, NULL, 0, buf, sizeof(buf),
                                &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.scsi_status, ==, GOOD);
    g_assert_cmpmem(buf, sizeof(buf), zero_buf, sizeof(zero_buf));

    /* A matching PRDT still works */
    ocs = ufs_send_scsi_command(ufs, 1, write_1_cdb, write_buf,
                                sizeof(write_buf), NULL, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.scsi_status, ==, GOOD);
    ocs = ufs_send_scsi_command(ufs, 1, read_1_cdb, NULL, 0, buf, sizeof(buf),
                                &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpmem(buf, sizeof(buf), write_buf, sizeof(write_buf));

    ufs_exit(ufs, alloc);
}

static void ufstest_mcq_cq_wraparound(void *obj, void *data,
                                      QGuestAllocator *alloc)
{
    QUfs *ufs = obj;
    UfsCqEntry cqe[QUEUE_SIZE];
    const int num_requests = QUEUE_SIZE;
    int i, completed = 0;

    ufs_init(ufs, alloc);

    /* Ensure MCQ is supported */
    g_assert_true(ufs->support_mcq);

    for (i = 0; i < num_requests; ++i) {
        ufs_mcq_send_nop_out_async(ufs);
    }

    while (completed != num_requests) {
        int n_cqe = ufs_mcq_poll_cq(ufs, cqe, ARRAY_SIZE(cqe));
        if (!n_cqe) {
            break;
        }

        for (i = 0; i < n_cqe; ++i) {
            uint64_t ucdba;
            uint64_t rsp_upiu_addr;
            UtpUpiuRsp rsp_upiu;
            uint8_t tag;

            g_assert_cmpuint(cqe[i].status, ==, UFS_OCS_SUCCESS);

            ucdba = le64_to_cpu(cqe[i].utp_addr) & MAKE_64BIT_MASK(7, 57);
            rsp_upiu_addr = ucdba + UTP_RESPONSE_UPIU_OFFSET;
            qtest_memread(ufs->dev.bus->qts, rsp_upiu_addr, &rsp_upiu,
                          sizeof(rsp_upiu));

            tag = rsp_upiu.header.task_tag;
            release_cmd_desc_slot(ufs, tag);
        }

        completed += n_cqe;
    }

    g_assert_cmpint(completed, ==, num_requests);
    ufs_exit(ufs, alloc);
}

static void ufstest_query_flag_request(void *obj, void *data,
                                       QGuestAllocator *alloc)
{
    QUfs *ufs = obj;

    enum UtpOcsCodes ocs;
    UtpUpiuRsp rsp_upiu;
    ufs_init(ufs, alloc);

    /* Read read-only flag */
    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_READ_FLAG,
                         UFS_QUERY_FLAG_IDN_FDEVICEINIT, 0, 0, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.opcode, ==, UFS_UPIU_QUERY_OPCODE_READ_FLAG);
    g_assert_cmpuint(rsp_upiu.qr.idn, ==, UFS_QUERY_FLAG_IDN_FDEVICEINIT);
    g_assert_cmpuint(rsp_upiu.qr.value, ==, be32_to_cpu(0));

    /* Flag Set, Clear, Toggle Test with fDeviceLifeSpanModeEn */
    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_READ_FLAG,
                         UFS_QUERY_FLAG_IDN_LIFE_SPAN_MODE_ENABLE, 0, 0, 0,
                         &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.value, ==, be32_to_cpu(0));

    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_WRITE_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_SET_FLAG,
                         UFS_QUERY_FLAG_IDN_LIFE_SPAN_MODE_ENABLE, 0, 0, 0,
                         &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.value, ==, be32_to_cpu(1));

    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_WRITE_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_CLEAR_FLAG,
                         UFS_QUERY_FLAG_IDN_LIFE_SPAN_MODE_ENABLE, 0, 0, 0,
                         &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.value, ==, be32_to_cpu(0));

    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_WRITE_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_TOGGLE_FLAG,
                         UFS_QUERY_FLAG_IDN_LIFE_SPAN_MODE_ENABLE, 0, 0, 0,
                         &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.value, ==, be32_to_cpu(1));

    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_WRITE_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_TOGGLE_FLAG,
                         UFS_QUERY_FLAG_IDN_LIFE_SPAN_MODE_ENABLE, 0, 0, 0,
                         &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.value, ==, be32_to_cpu(0));

    /* Read Write-only Flag (Intended Failure) */
    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_READ_FLAG,
                         UFS_QUERY_FLAG_IDN_PURGE_ENABLE, 0, 0, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==,
                     UFS_QUERY_RESULT_NOT_READABLE);

    /* Write Read-Only Flag (Intended Failure) */
    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_WRITE_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_SET_FLAG,
                         UFS_QUERY_FLAG_IDN_BUSY_RTC, 0, 0, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==,
                     UFS_QUERY_RESULT_NOT_WRITEABLE);

    ufs_exit(ufs, alloc);
}

static void ufstest_query_attr_request(void *obj, void *data,
                                       QGuestAllocator *alloc)
{
    QUfs *ufs = obj;

    enum UtpOcsCodes ocs;
    UtpUpiuRsp rsp_upiu;
    ufs_init(ufs, alloc);

    /* Read Readable Attributes*/
    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_READ_ATTR,
                         UFS_QUERY_ATTR_IDN_BOOT_LU_EN, 0, 0, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.opcode, ==, UFS_UPIU_QUERY_OPCODE_READ_ATTR);
    g_assert_cmpuint(rsp_upiu.qr.idn, ==, UFS_QUERY_ATTR_IDN_BOOT_LU_EN);
    g_assert_cmpuint(rsp_upiu.qr.value, ==, cpu_to_be32(0x00));

    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_READ_ATTR,
                         UFS_QUERY_ATTR_IDN_BKOPS_STATUS, 0, 0, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.value, ==, cpu_to_be32(0x00));

    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_READ_ATTR,
                         UFS_QUERY_ATTR_IDN_CASE_ROUGH_TEMP, 0, 0, 0,
                         &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.value, ==, cpu_to_be32(0x00));

    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_READ_ATTR,
                         UFS_QUERY_ATTR_IDN_HIGH_TEMP_BOUND, 0, 0, 0,
                         &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.value, ==, cpu_to_be32(160));

    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_READ_ATTR,
                         UFS_QUERY_ATTR_IDN_LOW_TEMP_BOUND, 0, 0, 0,
                         &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.value, ==, cpu_to_be32(60));

    /* Write Writable Attributes & Read Again */
    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_WRITE_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_WRITE_ATTR,
                         UFS_QUERY_ATTR_IDN_ACTIVE_ICC_LVL, 0, 0, 0x03,
                         &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.value, ==, cpu_to_be32(0x03));

    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_WRITE_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_WRITE_ATTR,
                         UFS_QUERY_ATTR_IDN_EE_CONTROL, 0, 0, 0x07, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.value, ==, cpu_to_be32(0x07));

    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_READ_ATTR,
                         UFS_QUERY_ATTR_IDN_ACTIVE_ICC_LVL, 0, 0, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.value, ==, cpu_to_be32(0x03));

    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_READ_ATTR,
                         UFS_QUERY_ATTR_IDN_EE_CONTROL, 0, 0, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.value, ==, cpu_to_be32(0x07));

    /* Write Invalid Value (Intended Error) */
    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_WRITE_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_WRITE_ATTR,
                         UFS_QUERY_ATTR_IDN_ACTIVE_ICC_LVL, 0, 0, 0x10,
                         &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==,
                     UFS_QUERY_RESULT_INVALID_VALUE);

    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_READ_ATTR,
                         UFS_QUERY_ATTR_IDN_ACTIVE_ICC_LVL, 0, 0, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.value, ==, cpu_to_be32(0x03));

    /* Read Write-Only Attribute (Intended Error) */
    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_READ_ATTR,
                         UFS_QUERY_ATTR_IDN_SECONDS_PASSED, 0, 0, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==,
                     UFS_QUERY_RESULT_NOT_READABLE);

    /* Write Read-Only Attribute (Intended Error) */
    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_WRITE_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_WRITE_ATTR,
                         UFS_QUERY_ATTR_IDN_POWER_MODE, 0, 0, 0x01, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==,
                     UFS_QUERY_RESULT_NOT_WRITEABLE);

    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_READ_ATTR,
                         UFS_QUERY_ATTR_IDN_POWER_MODE, 0, 0, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.value, ==, cpu_to_be32(0x00));

    /* Reset Written Attributes */
    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_WRITE_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_WRITE_ATTR,
                         UFS_QUERY_ATTR_IDN_ACTIVE_ICC_LVL, 0, 0, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.value, ==, cpu_to_be32(0x00));

    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_WRITE_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_WRITE_ATTR,
                         UFS_QUERY_ATTR_IDN_EE_CONTROL, 0, 0, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.value, ==, cpu_to_be32(0x00));

    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_READ_ATTR,
                         UFS_QUERY_ATTR_IDN_ACTIVE_ICC_LVL, 0, 0, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.value, ==, cpu_to_be32(0x00));

    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_READ_ATTR,
                         UFS_QUERY_ATTR_IDN_EE_CONTROL, 0, 0, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.value, ==, cpu_to_be32(0x00));

    ufs_exit(ufs, alloc);
}

static void ufstest_query_desc_request(void *obj, void *data,
                                       QGuestAllocator *alloc)
{
    QUfs *ufs = obj;

    enum UtpOcsCodes ocs;
    UtpUpiuRsp rsp_upiu;
    ufs_init(ufs, alloc);

    /* Write Descriptor is not supported yet */

    /* Read Device Descriptor */
    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_READ_DESC,
                         UFS_QUERY_DESC_IDN_DEVICE, 0, 0, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.opcode, ==, UFS_UPIU_QUERY_OPCODE_READ_DESC);
    g_assert_cmpuint(rsp_upiu.qr.idn, ==, UFS_QUERY_DESC_IDN_DEVICE);
    g_assert_cmpuint(rsp_upiu.qr.data[0], ==, sizeof(DeviceDescriptor));
    g_assert_cmpuint(rsp_upiu.qr.data[1], ==, UFS_QUERY_DESC_IDN_DEVICE);

    /* Read Configuration Descriptor is not supported yet*/

    /* Read Unit Descriptor */
    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_READ_DESC,
                         UFS_QUERY_DESC_IDN_UNIT, 0, 0, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.data[0], ==, sizeof(UnitDescriptor));
    g_assert_cmpuint(rsp_upiu.qr.data[1], ==, UFS_QUERY_DESC_IDN_UNIT);
    g_assert_cmpuint(rsp_upiu.qr.data[2], ==, 0);

    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_READ_DESC,
                         UFS_QUERY_DESC_IDN_UNIT, 1, 0, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.data[0], ==, sizeof(UnitDescriptor));
    g_assert_cmpuint(rsp_upiu.qr.data[1], ==, UFS_QUERY_DESC_IDN_UNIT);
    g_assert_cmpuint(rsp_upiu.qr.data[2], ==, 1);

    ocs =
        ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                       UFS_UPIU_QUERY_OPCODE_READ_DESC, UFS_QUERY_DESC_IDN_UNIT,
                       UFS_UPIU_RPMB_WLUN, 0, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.data[0], ==, sizeof(RpmbUnitDescriptor));
    g_assert_cmpuint(rsp_upiu.qr.data[1], ==, UFS_QUERY_DESC_IDN_UNIT);
    g_assert_cmpuint(rsp_upiu.qr.data[2], ==, UFS_UPIU_RPMB_WLUN);

    /* Read Interconnect Descriptor */
    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_READ_DESC,
                         UFS_QUERY_DESC_IDN_INTERCONNECT, 0, 0, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.data[0], ==, sizeof(InterconnectDescriptor));
    g_assert_cmpuint(rsp_upiu.qr.data[1], ==, UFS_QUERY_DESC_IDN_INTERCONNECT);

    /* Read String Descriptor */
    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_READ_DESC,
                         UFS_QUERY_DESC_IDN_STRING, 0, 0, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.data[0], ==, 0x12);
    g_assert_cmpuint(rsp_upiu.qr.data[1], ==, UFS_QUERY_DESC_IDN_STRING);

    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_READ_DESC,
                         UFS_QUERY_DESC_IDN_STRING, 1, 0, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.data[0], ==, 0x22);
    g_assert_cmpuint(rsp_upiu.qr.data[1], ==, UFS_QUERY_DESC_IDN_STRING);

    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_READ_DESC,
                         UFS_QUERY_DESC_IDN_STRING, 4, 0, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.data[0], ==, 0x0a);
    g_assert_cmpuint(rsp_upiu.qr.data[1], ==, UFS_QUERY_DESC_IDN_STRING);

    /* Read Geometry Descriptor */
    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_READ_DESC,
                         UFS_QUERY_DESC_IDN_GEOMETRY, 0, 0, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.data[0], ==, sizeof(GeometryDescriptor));
    g_assert_cmpuint(rsp_upiu.qr.data[1], ==, UFS_QUERY_DESC_IDN_GEOMETRY);

    /* Read Power Descriptor */
    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_READ_DESC,
                         UFS_QUERY_DESC_IDN_POWER, 0, 0, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.data[0], ==,
                     sizeof(PowerParametersDescriptor));
    g_assert_cmpuint(rsp_upiu.qr.data[1], ==, UFS_QUERY_DESC_IDN_POWER);

    /* Read Health Descriptor */
    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_READ_DESC,
                         UFS_QUERY_DESC_IDN_HEALTH, 0, 0, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.data[0], ==, sizeof(DeviceHealthDescriptor));
    g_assert_cmpuint(rsp_upiu.qr.data[1], ==, UFS_QUERY_DESC_IDN_HEALTH);

    /* Unconfigured standard LUs have disabled unit descriptors. */
    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_READ_DESC,
                         UFS_QUERY_DESC_IDN_UNIT, 4, 0, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_QUERY_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.data[0], ==, sizeof(UnitDescriptor));
    g_assert_cmpuint(rsp_upiu.qr.data[1], ==, UFS_QUERY_DESC_IDN_UNIT);
    g_assert_cmpuint(rsp_upiu.qr.data[2], ==, 4);
    g_assert_cmpuint(rsp_upiu.qr.data[3], ==, 0);

    /* Invalid Index (Intended Failure) */
    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_READ_DESC,
                         UFS_QUERY_DESC_IDN_STRING, 5, 0, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==,
                     UFS_QUERY_RESULT_INVALID_INDEX);

    /* Invalid Selector (Intended Failure) */
    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_READ_DESC,
                         UFS_QUERY_DESC_IDN_DEVICE, 0, 1, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==,
                     UFS_QUERY_RESULT_INVALID_SELECTOR);

    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_READ_DESC,
                         UFS_QUERY_DESC_IDN_STRING, 0, 1, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==,
                     UFS_QUERY_RESULT_INVALID_SELECTOR);

    ufs_exit(ufs, alloc);
}

static void ufstest_wb_init(void *obj, void *data, QGuestAllocator *alloc)
{
    QUfs *ufs = obj;
    enum UtpOcsCodes ocs;
    UtpUpiuRsp rsp_upiu;
    uint8_t *desc;
    uint32_t value;

    ufs_init(ufs, alloc);

    /* Read Device Descriptor */
    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_READ_DESC,
                         UFS_QUERY_DESC_IDN_DEVICE, 0, 0, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.opcode, ==, UFS_UPIU_QUERY_OPCODE_READ_DESC);
    g_assert_cmpuint(rsp_upiu.qr.idn, ==, UFS_QUERY_DESC_IDN_DEVICE);
    g_assert_cmpuint(rsp_upiu.qr.data[0], ==, sizeof(DeviceDescriptor));
    g_assert_cmpuint(rsp_upiu.qr.data[1], ==, UFS_QUERY_DESC_IDN_DEVICE);

    /* Check Write Booster Supportability */
    desc = rsp_upiu.qr.data;

    value = lduw_be_p(desc + UFS_DEVICE_DESC_PARAM_EXT_WB_SUP);
    g_assert_cmpuint(value, ==, WB_RESIZE | WB_FIFO | WB_PINNED);

    value = ldl_be_p(desc + UFS_DEVICE_DESC_PARAM_EXT_UFS_FEATURE_SUP);
    g_assert_cmpuint(value & UFS_DEV_WB_SUPPORT, ==, UFS_DEV_WB_SUPPORT);

    /* Read Geometry Descriptor */
    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_READ_DESC,
                         UFS_QUERY_DESC_IDN_GEOMETRY, 0, 0, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.data[0], ==, sizeof(GeometryDescriptor));
    g_assert_cmpuint(rsp_upiu.qr.data[1], ==, UFS_QUERY_DESC_IDN_GEOMETRY);

    /* Check Write Booster Configuration */
    desc = rsp_upiu.qr.data;

    value = ldl_be_p(desc + UFS_GEOMETRY_DESC_PARAM_WB_MAX_ALLOC_UNITS);
    g_assert_cmpuint(value, ==, 1024);

    value = desc[UFS_GEOMETRY_DESC_PARAM_WB_MAX_WB_LUNS];
    g_assert_cmpuint(value, ==, 1);

    value = desc[UFS_GEOMETRY_DESC_PARAM_WB_BUFF_CAP_ADJ];
    g_assert_cmpuint(value, ==, 3);

    value = desc[UFS_GEOMETRY_DESC_PARAM_WB_SUP_RED_TYPE];
    g_assert_cmpuint(value, ==, 1);

    value = desc[UFS_GEOMETRY_DESC_PARAM_WB_SUP_WB_TYPE];
    g_assert_cmpuint(value, ==, 1);

    ufs_exit(ufs, alloc);
}

static void ufstest_wb_read_write(void *obj, void *data, QGuestAllocator *alloc)
{
    QUfs *ufs = obj;
    uint8_t read_buf[4096] = { 0 };
    uint8_t write_buf[4096] = { 0 };
    const uint8_t read_capacity_cdb[UFS_CDB_SIZE] = {
        /* allocation length 4096 */
        SERVICE_ACTION_IN_16,
        SAI_READ_CAPACITY_16,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x10,
        0x00,
        0x00,
        0x00
    };
    const uint8_t request_sense_cdb[UFS_CDB_SIZE] = {
        REQUEST_SENSE,
    };
    const uint8_t write_cdb[UFS_CDB_SIZE] = {
        /* WRITE(10) to LBA 0, transfer length 1 */
        WRITE_10, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x01, 0x00
    };
    uint32_t block_size;
    enum UtpOcsCodes ocs;
    UtpUpiuRsp rsp_upiu;
    const int test_lun = 1;
    uint64_t end_time;

    ufs_init(ufs, alloc);

    /* UFS device initialization has already cleared Unit Attention. */
    ocs = ufs_send_scsi_command(ufs, test_lun, request_sense_cdb, NULL, 0,
                                read_buf, sizeof(read_buf), &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.scsi_status, ==, GOOD);

    /* Read capacity */
    ocs = ufs_send_scsi_command(ufs, test_lun, read_capacity_cdb, NULL, 0,
                                read_buf, sizeof(read_buf), &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.scsi_status, ==,
                     UFS_COMMAND_RESULT_SUCCESS);
    block_size = ldl_be_p(&read_buf[8]);
    g_assert_cmpuint(block_size, ==, 4096);

    /* Check available buffer size */
    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_READ_ATTR,
                         UFS_QUERY_ATTR_IDN_AVAIL_WB_BUFF_SIZE, 0, 0, 0,
                         &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.opcode, ==, UFS_UPIU_QUERY_OPCODE_READ_ATTR);
    g_assert_cmpuint(rsp_upiu.qr.idn, ==,
                     UFS_QUERY_ATTR_IDN_AVAIL_WB_BUFF_SIZE);
    g_assert_cmpuint(rsp_upiu.qr.value, ==, cpu_to_be32(0xA));

    /* Enable WB */
    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_WRITE_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_SET_FLAG,
                         UFS_QUERY_FLAG_IDN_WB_EN, 0, 0, 0, &rsp_upiu);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp_upiu.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    g_assert_cmpuint(rsp_upiu.qr.value, ==, be32_to_cpu(1));

    /* Write data */
    for (int i = 0; i < 256; i++) {
        memset(write_buf, 0xab, block_size);
        ocs = ufs_send_scsi_command(ufs, test_lun, write_cdb, write_buf,
                                    block_size, NULL, 0, &rsp_upiu);
        g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
        g_assert_cmpuint(rsp_upiu.header.scsi_status, ==,
                         UFS_COMMAND_RESULT_SUCCESS);
    }

    end_time = g_get_monotonic_time() + TIMEOUT_SECONDS * G_TIME_SPAN_SECOND;
    do {
        qtest_clock_step(ufs->dev.bus->qts, 100);

        /* Check available buffer size */
        ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                             UFS_UPIU_QUERY_OPCODE_READ_ATTR,
                             UFS_QUERY_ATTR_IDN_AVAIL_WB_BUFF_SIZE, 0, 0, 0,
                             &rsp_upiu);
        g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
        g_assert_cmpuint(rsp_upiu.header.response, ==,
                         UFS_COMMAND_RESULT_SUCCESS);
        g_assert_cmpuint(rsp_upiu.qr.opcode, ==,
                         UFS_UPIU_QUERY_OPCODE_READ_ATTR);
        g_assert_cmpuint(rsp_upiu.qr.idn, ==,
                         UFS_QUERY_ATTR_IDN_AVAIL_WB_BUFF_SIZE);
    } while (rsp_upiu.qr.value == cpu_to_be32(0xA) &&
             g_get_monotonic_time() < end_time);

    /* Check available buffer size */
    g_assert_cmpuint(rsp_upiu.qr.value, ==, cpu_to_be32(0x9));

    ufs_exit(ufs, alloc);
}

static void drive_destroy(void *path)
{
    unlink(path);
    g_free(path);
    qos_invalidate_command_line();
}

static char *drive_create(void)
{
    int fd, ret;
    char *t_path;

    /* Create a temporary raw image */
    fd = g_file_open_tmp("qtest-ufs.XXXXXX", &t_path, NULL);
    g_assert_cmpint(fd, >=, 0);
    ret = ftruncate(fd, TEST_IMAGE_SIZE);
    g_assert_cmpint(ret, ==, 0);
    close(fd);

    g_test_queue_destroy(drive_destroy, t_path);
    return t_path;
}

static void *ufs_blk_test_setup(GString *cmd_line, void *arg)
{
    char *tmp_path = drive_create();
    UfsRegTestData *test_data = arg;

    if (test_data) {
        test_data->backing_path = tmp_path;
    }

    g_string_append_printf(cmd_line,
                           " -blockdev file,filename=%s,node-name=drv1 "
                           "-device ufs-lu,bus=ufs0,drive=drv1,lun=1 ",
                           tmp_path);

    return arg;
}

static void *ufs_throttled_blk_test_setup(GString *cmd_line, void *arg)
{
    char *tmp_path = drive_create();
    UfsRegTestData *test_data = arg;

    if (test_data) {
        test_data->backing_path = tmp_path;
    }

    g_string_append_printf(
        cmd_line,
        " -blockdev file,filename=%s,node-name=ufs-raw1 "
        "-object throttle-group,id=ufs-throttle,x-bps-write=16384 "
        "-blockdev throttle,node-name=drv1,throttle-group=ufs-throttle,"
        "file=ufs-raw1 "
        "-device ufs-lu,bus=ufs0,drive=drv1,lun=1 ",
        tmp_path);

    return arg;
}

static void *ufs_error_blk_test_setup(GString *cmd_line, void *arg)
{
    char *tmp_path = drive_create();
    UfsRegTestData *test_data = arg;

    if (test_data) {
        test_data->backing_path = tmp_path;
    }

    g_string_append_printf(
        cmd_line,
        " -blockdev file,filename=%s,node-name=ufs-raw1 "
        "-blockdev blkdebug,image=ufs-raw1,node-name=drv1,"
        "inject-error.0.event=none,inject-error.0.iotype=write,"
        "inject-error.0.errno=5,inject-error.0.sector=2560,"
        "inject-error.0.once=on,"
        "inject-error.1.event=none,inject-error.1.iotype=read,"
        "inject-error.1.errno=5,inject-error.1.sector=2568,"
        "inject-error.1.once=on "
        "-device ufs-lu,bus=ufs0,drive=drv1,lun=1 ",
        tmp_path);

    return arg;
}

/*
 * Helper to read a single HID attribute value.
 * Returns the host-endian attribute value; asserts OCS success.
 */
static uint32_t ufs_hid_read_attr(QUfs *ufs, uint8_t idn)
{
    enum UtpOcsCodes ocs;
    UtpUpiuRsp rsp;

    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_READ_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_READ_ATTR, idn, 0, 0, 0, &rsp);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
    return be32_to_cpu(rsp.qr.value);
}

/*
 * Helper to write a single HID attribute value.
 * Asserts OCS success.
 */
static void ufs_hid_write_attr(QUfs *ufs, uint8_t idn, uint32_t value)
{
    enum UtpOcsCodes ocs;
    UtpUpiuRsp rsp;

    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_WRITE_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_WRITE_ATTR, idn, 0, 0, value,
                         &rsp);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp.header.response, ==, UFS_COMMAND_RESULT_SUCCESS);
}

static uint32_t ufs_hid_wait_leave_state(QUfs *ufs, uint32_t from)
{
    uint64_t end_time =
        g_get_monotonic_time() + TIMEOUT_SECONDS * G_TIME_SPAN_SECOND;
    uint32_t state;

    do {
        qtest_clock_step(ufs->dev.bus->qts, 100);
        state = ufs_hid_read_attr(ufs, UFS_QUERY_ATTR_IDN_HID_STATE);
    } while (state == from && g_get_monotonic_time() < end_time);

    return state;
}

static uint32_t ufs_hid_wait_state(QUfs *ufs, uint32_t expected)
{
    uint64_t end_time =
        g_get_monotonic_time() + TIMEOUT_SECONDS * G_TIME_SPAN_SECOND;
    uint32_t state;

    do {
        qtest_clock_step(ufs->dev.bus->qts, 100);
        state = ufs_hid_read_attr(ufs, UFS_QUERY_ATTR_IDN_HID_STATE);
    } while (state != expected && g_get_monotonic_time() < end_time);

    g_assert_cmpuint(state, ==, expected);
    return state;
}

static void ufs_hid_wait_progress_complete(QUfs *ufs)
{
    uint64_t end_time =
        g_get_monotonic_time() + TIMEOUT_SECONDS * G_TIME_SPAN_SECOND;
    uint32_t val;

    do {
        qtest_clock_step(ufs->dev.bus->qts, 100);
        val = ufs_hid_read_attr(ufs, UFS_QUERY_ATTR_IDN_HID_PROG_RATIO);
    } while (val != 100 && g_get_monotonic_time() < end_time);

    g_assert_cmpuint(val, ==, 100);
}

static void ufstest_hid(void *obj, void *data, QGuestAllocator *alloc)
{
    QUfs *ufs = obj;
    uint32_t val;
    enum UtpOcsCodes ocs;
    UtpUpiuRsp rsp;
    const int test_lun = 1;
    const uint8_t request_sense_cdb[UFS_CDB_SIZE] = {
        REQUEST_SENSE,
    };
    const uint8_t write_cdb[UFS_CDB_SIZE] = {
        /* WRITE(10) to LBA 0, transfer length 8 sectors = 1 fragment */
        WRITE_10, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x08, 0x00
    };
    /* The PRDT must hold the eight blocks that the WRITE(10) moves */
    uint8_t write_buf[8 * 4096];
    uint8_t read_buf[4096];
    int i;

    ufs_init(ufs, alloc);

    /* Clear Unit Attention */
    ufs_send_scsi_command(ufs, test_lun, request_sense_cdb, NULL, 0, read_buf,
                          sizeof(read_buf), &rsp);

    /*
     * 1. Verify HID default attribute values
     */
    val = ufs_hid_read_attr(ufs, UFS_QUERY_ATTR_IDN_DEFRAG_OP);
    g_assert_cmpuint(val, ==, UFS_HID_OP_DISABLE);

    val = ufs_hid_read_attr(ufs, UFS_QUERY_ATTR_IDN_HID_AVAIL_SIZE);
    g_assert_cmpuint(val, ==, 0xFFFFFFFF);

    val = ufs_hid_read_attr(ufs, UFS_QUERY_ATTR_IDN_HID_SIZE);
    g_assert_cmpuint(val, ==, 0xFFFFFFFF);

    val = ufs_hid_read_attr(ufs, UFS_QUERY_ATTR_IDN_HID_PROG_RATIO);
    g_assert_cmpuint(val, ==, 0);

    val = ufs_hid_read_attr(ufs, UFS_QUERY_ATTR_IDN_HID_STATE);
    g_assert_cmpuint(val, ==, UFS_HID_STATE_IDLE);

    /*
     * 2. Verify read-only attributes reject writes
     */
    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_WRITE_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_WRITE_ATTR,
                         UFS_QUERY_ATTR_IDN_HID_AVAIL_SIZE, 0, 0, 0x100, &rsp);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp.header.response, ==, UFS_QUERY_RESULT_NOT_WRITEABLE);

    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_WRITE_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_WRITE_ATTR,
                         UFS_QUERY_ATTR_IDN_HID_PROG_RATIO, 0, 0, 50, &rsp);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp.header.response, ==, UFS_QUERY_RESULT_NOT_WRITEABLE);

    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_WRITE_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_WRITE_ATTR,
                         UFS_QUERY_ATTR_IDN_HID_STATE, 0, 0, 0x01, &rsp);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp.header.response, ==, UFS_QUERY_RESULT_NOT_WRITEABLE);

    /*
     * 3. Verify invalid bDefragOperation value is rejected
     */
    ocs = ufs_send_query(ufs, UFS_UPIU_QUERY_FUNC_STANDARD_WRITE_REQUEST,
                         UFS_UPIU_QUERY_OPCODE_WRITE_ATTR,
                         UFS_QUERY_ATTR_IDN_DEFRAG_OP, 0, 0, 0x03, &rsp);
    g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    g_assert_cmpuint(rsp.header.response, ==, UFS_QUERY_RESULT_INVALID_VALUE);

    /*
     * 4. dHIDSize is writable and readable
     */
    ufs_hid_write_attr(ufs, UFS_QUERY_ATTR_IDN_HID_SIZE, 0x100);
    val = ufs_hid_read_attr(ufs, UFS_QUERY_ATTR_IDN_HID_SIZE);
    g_assert_cmpuint(val, ==, 0x100);

    /* Restore default */
    ufs_hid_write_attr(ufs, UFS_QUERY_ATTR_IDN_HID_SIZE, 0xFFFFFFFF);

    /*
     * 5. Analysis with no fragments -> Defrag Not Required, then reading
     *    bHIDState in a terminal state auto-resets HID to Idle.
     */
    ufs_hid_write_attr(ufs, UFS_QUERY_ATTR_IDN_DEFRAG_OP, UFS_HID_OP_ANALYSIS);

    val = ufs_hid_read_attr(ufs, UFS_QUERY_ATTR_IDN_HID_STATE);
    g_assert_cmpuint(val, ==, UFS_HID_STATE_ANALYSIS_IN_PROGRESS);

    /* Idle handler advances analysis; first non-analysis read is decisive */
    val = ufs_hid_wait_leave_state(ufs, UFS_HID_STATE_ANALYSIS_IN_PROGRESS);
    g_assert_cmpuint(val, ==, UFS_HID_STATE_DEFRAG_NOT_REQUIRED);

    /* Reading Not Required auto-reset to Idle */
    val = ufs_hid_read_attr(ufs, UFS_QUERY_ATTR_IDN_HID_STATE);
    g_assert_cmpuint(val, ==, UFS_HID_STATE_IDLE);

    val = ufs_hid_read_attr(ufs, UFS_QUERY_ATTR_IDN_HID_AVAIL_SIZE);
    g_assert_cmpuint(val, ==, 0xFFFFFFFF);

    /*
     * 6. Generate fragmentation via SCSI WRITE, then analyze (analysis
     *    only): the machine settles at Defrag Required.
     */
    memset(write_buf, 0xab, sizeof(write_buf));
    for (i = 0; i < 4; i++) {
        ocs = ufs_send_scsi_command(ufs, test_lun, write_cdb, write_buf,
                                    sizeof(write_buf), NULL, 0, &rsp);
        g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    }

    ufs_hid_write_attr(ufs, UFS_QUERY_ATTR_IDN_DEFRAG_OP, UFS_HID_OP_ANALYSIS);

    val = ufs_hid_read_attr(ufs, UFS_QUERY_ATTR_IDN_HID_STATE);
    g_assert_cmpuint(val, ==, UFS_HID_STATE_ANALYSIS_IN_PROGRESS);

    val = ufs_hid_wait_leave_state(ufs, UFS_HID_STATE_ANALYSIS_IN_PROGRESS);
    g_assert_cmpuint(val, ==, UFS_HID_STATE_DEFRAG_REQUIRED);

    val = ufs_hid_read_attr(ufs, UFS_QUERY_ATTR_IDN_DEFRAG_OP);
    g_assert_cmpuint(val, ==, UFS_HID_OP_DISABLE);

    val = ufs_hid_read_attr(ufs, UFS_QUERY_ATTR_IDN_HID_AVAIL_SIZE);
    g_assert_cmpuint(val, >, 0);

    /*
     * 7. Disable resets to Idle from any state
     */
    ufs_hid_write_attr(ufs, UFS_QUERY_ATTR_IDN_DEFRAG_OP, UFS_HID_OP_DISABLE);

    val = ufs_hid_read_attr(ufs, UFS_QUERY_ATTR_IDN_HID_STATE);
    g_assert_cmpuint(val, ==, UFS_HID_STATE_IDLE);

    /*
     * 8. Partial defrag cycle: dHIDSize limits the requested defrag size,
     *    and reading bHIDProgressRatio at 100% resets the HID attributes.
     */
    for (i = 0; i < 4; i++) {
        ocs = ufs_send_scsi_command(ufs, test_lun, write_cdb, write_buf,
                                    sizeof(write_buf), NULL, 0, &rsp);
        g_assert_cmpuint(ocs, ==, UFS_OCS_SUCCESS);
    }

    ufs_hid_write_attr(ufs, UFS_QUERY_ATTR_IDN_HID_SIZE, 2);
    ufs_hid_write_attr(ufs, UFS_QUERY_ATTR_IDN_DEFRAG_OP, UFS_HID_OP_DEFRAG);

    /* Should start in Analysis In Progress */
    val = ufs_hid_read_attr(ufs, UFS_QUERY_ATTR_IDN_HID_STATE);
    g_assert_cmpuint(val, ==, UFS_HID_STATE_ANALYSIS_IN_PROGRESS);

    ufs_hid_wait_progress_complete(ufs);

    val = ufs_hid_read_attr(ufs, UFS_QUERY_ATTR_IDN_HID_AVAIL_SIZE);
    g_assert_cmpuint(val, ==, 0xFFFFFFFF);

    val = ufs_hid_read_attr(ufs, UFS_QUERY_ATTR_IDN_DEFRAG_OP);
    g_assert_cmpuint(val, ==, UFS_HID_OP_DISABLE);

    val = ufs_hid_read_attr(ufs, UFS_QUERY_ATTR_IDN_HID_PROG_RATIO);
    g_assert_cmpuint(val, ==, 0);

    /*
     * Re-analyze after the partial defrag. There were 8 fragments before
     * defrag, and dHIDSize limited the completed operation to 2.
     */
    ufs_hid_write_attr(ufs, UFS_QUERY_ATTR_IDN_DEFRAG_OP, UFS_HID_OP_ANALYSIS);

    val = ufs_hid_wait_leave_state(ufs, UFS_HID_STATE_ANALYSIS_IN_PROGRESS);
    g_assert_cmpuint(val, ==, UFS_HID_STATE_DEFRAG_REQUIRED);

    val = ufs_hid_read_attr(ufs, UFS_QUERY_ATTR_IDN_HID_AVAIL_SIZE);
    g_assert_cmpuint(val, ==, 6);

    ufs_hid_write_attr(ufs, UFS_QUERY_ATTR_IDN_DEFRAG_OP, UFS_HID_OP_DISABLE);
    ufs_hid_write_attr(ufs, UFS_QUERY_ATTR_IDN_HID_SIZE, 0xFFFFFFFF);

    /*
     * 9. Full defrag cycle: reading bHIDState in Completed state returns
     *    Completed once and resets HID attributes to Idle/default values.
     */
    ufs_hid_write_attr(ufs, UFS_QUERY_ATTR_IDN_DEFRAG_OP, UFS_HID_OP_DEFRAG);

    val = ufs_hid_wait_state(ufs, UFS_HID_STATE_DEFRAG_COMPLETED);
    g_assert_cmpuint(val, ==, UFS_HID_STATE_DEFRAG_COMPLETED);

    val = ufs_hid_read_attr(ufs, UFS_QUERY_ATTR_IDN_HID_STATE);
    g_assert_cmpuint(val, ==, UFS_HID_STATE_IDLE);

    val = ufs_hid_read_attr(ufs, UFS_QUERY_ATTR_IDN_DEFRAG_OP);
    g_assert_cmpuint(val, ==, UFS_HID_OP_DISABLE);

    val = ufs_hid_read_attr(ufs, UFS_QUERY_ATTR_IDN_HID_AVAIL_SIZE);
    g_assert_cmpuint(val, ==, 0xFFFFFFFF);

    ufs_exit(ufs, alloc);
}

static void ufs_register_nodes(void)
{
    const char *arch;
    static UfsRegTestData reg_data;
    static UfsRegTestData mcq_reg_data = { .mcq = true };
    static UfsRegTestData crypto_reg_data = { .crypto = true };
    static UfsRegTestData mcq_crypto_reg_data = {
        .mcq = true,
        .crypto = true,
    };
    QOSGraphEdgeOptions edge_opts = {
        .before_cmd_line = "-blockdev null-co,node-name=drv0,read-zeroes=on",
        .after_cmd_line = "-device ufs-lu,bus=ufs0,drive=drv0,lun=0",
        .extra_device_opts = "addr=04.0,id=ufs0"
    };

    QOSGraphTestOptions io_test_opts = {
        .before = ufs_blk_test_setup,
        .edge.extra_device_opts = "mcq=false,nutrs=32,nutmrs=8",
        .arg = &reg_data,
    };

    QOSGraphTestOptions reg_test_opts = {
        .edge.extra_device_opts = "mcq=false,nutrs=32,nutmrs=8",
        .arg = &reg_data,
    };

    QOSGraphTestOptions mcq_test_opts = { .before = ufs_blk_test_setup,
                                          .edge.extra_device_opts =
                                              "mcq=true,mcq-maxq=1" };

    QOSGraphTestOptions mcq_reg_test_opts = {
        .edge.extra_device_opts = "mcq=true,mcq-maxq=1",
        .arg = &mcq_reg_data,
    };

    QOSGraphTestOptions crypto_reg_test_opts = {
        .edge.extra_device_opts =
            "crypto=true,mcq=false,nutrs=32,nutmrs=8",
        .arg = &crypto_reg_data,
    };

    QOSGraphTestOptions mcq_crypto_reg_test_opts = {
        .edge.extra_device_opts = "crypto=true,mcq=true,mcq-maxq=31",
        .arg = &mcq_crypto_reg_data,
    };

    QOSGraphTestOptions crypto_io_test_opts = {
        .before = ufs_blk_test_setup,
        .edge.extra_device_opts =
            "crypto=true,mcq=false,nutrs=32,nutmrs=8",
        .arg = &crypto_reg_data,
    };

    QOSGraphTestOptions mcq_crypto_io_test_opts = {
        .before = ufs_blk_test_setup,
        .edge.extra_device_opts = "crypto=true,mcq=true,mcq-maxq=1",
        .arg = &mcq_crypto_reg_data,
    };

    QOSGraphTestOptions crypto_concurrent_test_opts = {
        .before = ufs_throttled_blk_test_setup,
        .edge.extra_device_opts =
            "crypto=true,mcq=false,nutrs=32,nutmrs=8",
        .arg = &crypto_reg_data,
    };

    QOSGraphTestOptions mcq_crypto_concurrent_test_opts = {
        .before = ufs_throttled_blk_test_setup,
        .edge.extra_device_opts = "crypto=true,mcq=true,mcq-maxq=4",
        .arg = &mcq_crypto_reg_data,
    };

    QOSGraphTestOptions mcq_crypto_resource_test_opts = {
        .before = ufs_throttled_blk_test_setup,
        .edge.extra_device_opts = "crypto=true,mcq=true,mcq-maxq=5",
        .arg = &mcq_crypto_reg_data,
    };

    QOSGraphTestOptions crypto_error_test_opts = {
        .before = ufs_error_blk_test_setup,
        .edge.extra_device_opts =
            "crypto=true,mcq=false,nutrs=32,nutmrs=8",
        .arg = &crypto_reg_data,
    };

    QOSGraphTestOptions mcq_crypto_error_test_opts = {
        .before = ufs_error_blk_test_setup,
        .edge.extra_device_opts = "crypto=true,mcq=true,mcq-maxq=1",
        .arg = &mcq_crypto_reg_data,
    };

    QOSGraphTestOptions wb_test_opts = { .before = ufs_blk_test_setup,
                                         .edge.extra_device_opts =
                                             "mcq=false,nutrs=32,nutmrs=8,"
                                             "wb-max-size=1024,"
                                             "wb-min-size=256" };
    QOSGraphTestOptions acpi_eject_test_opts = { .subprocess = true };

    add_qpci_address(&edge_opts, &(QPCIAddress){ .devfn = QPCI_DEVFN(4, 0) });

    qos_node_create_driver("ufs", ufs_create);
    qos_node_consumes("ufs", "pci-bus", &edge_opts);
    qos_node_produces("ufs", "pci-device");

    qos_add_test("reg-read", "ufs", ufstest_reg_read, &reg_test_opts);
    qos_add_test("reg-read-mcq", "ufs", ufstest_reg_read,
                 &mcq_reg_test_opts);
    qos_add_test("reg-read-crypto", "ufs", ufstest_reg_read,
                 &crypto_reg_test_opts);
    qos_add_test("reg-read-mcq-crypto", "ufs", ufstest_reg_read,
                 &mcq_crypto_reg_test_opts);
    qos_add_test("utrd-helpers", "ufs", ufstest_utrd_helpers, NULL);
    qos_add_test("crypto-keyslots", "ufs", ufstest_crypto_keyslots,
                 &crypto_reg_test_opts);
    qos_add_test("crypto-hce-disabled", "ufs", ufstest_crypto_hce,
                 &reg_test_opts);
    qos_add_test("crypto-hce", "ufs", ufstest_crypto_hce,
                 &crypto_reg_test_opts);
    qos_add_test("crypto-reset", "ufs", ufstest_crypto_reset,
                 &crypto_reg_test_opts);

    /*
     * Check architecture
     * TODO: Enable ufs io tests for ppc64
     */
    arch = qtest_get_arch();
    if (!strcmp(arch, "ppc64")) {
        g_test_message("Skipping ufs io tests for ppc64");
        return;
    }
    if (!strcmp(arch, "i386") || !strcmp(arch, "x86_64")) {
        qos_add_test("acpi-eject", "ufs", ufstest_acpi_eject,
                     &acpi_eject_test_opts);
    }
    qos_add_test("init", "ufs", ufstest_init, NULL);
    qos_add_test("crypto-request-disabled", "ufs",
                 ufstest_crypto_request_preflight, &io_test_opts);
    qos_add_test("crypto-request-legacy", "ufs",
                 ufstest_crypto_request_preflight, &crypto_io_test_opts);
    qos_add_test("crypto-request-mcq", "ufs",
                 ufstest_crypto_request_preflight,
                 &mcq_crypto_io_test_opts);
    qos_add_test("crypto-read-write-legacy", "ufs",
                 ufstest_crypto_read_write, &crypto_io_test_opts);
    qos_add_test("crypto-read-write-mcq", "ufs",
                 ufstest_crypto_read_write, &mcq_crypto_io_test_opts);
    qos_add_test("crypto-fragmented-prdt-legacy", "ufs",
                 ufstest_crypto_fragmented_prdt, &crypto_io_test_opts);
    qos_add_test("crypto-fragmented-prdt-mcq", "ufs",
                 ufstest_crypto_fragmented_prdt,
                 &mcq_crypto_io_test_opts);
    qos_add_test("crypto-backend-errors-legacy", "ufs",
                 ufstest_crypto_backend_errors, &crypto_error_test_opts);
    qos_add_test("crypto-backend-errors-mcq", "ufs",
                 ufstest_crypto_backend_errors,
                 &mcq_crypto_error_test_opts);
    qos_add_test("crypto-concurrent-legacy", "ufs",
                 ufstest_crypto_concurrent, &crypto_concurrent_test_opts);
    qos_add_test("crypto-concurrent-mcq", "ufs",
                 ufstest_crypto_concurrent,
                 &mcq_crypto_concurrent_test_opts);
    qos_add_test("crypto-resource-limit", "ufs",
                 ufstest_crypto_resource_limit,
                 &mcq_crypto_resource_test_opts);
    qos_add_test("crypto-rekey-inflight", "ufs",
                 ufstest_crypto_rekey_inflight,
                 &crypto_concurrent_test_opts);
    qos_add_test("crypto-malicious-input", "ufs",
                 ufstest_crypto_malicious_input, &crypto_io_test_opts);
    qos_add_test("crypto-unencrypted-legacy", "ufs", ufstest_read_write,
                 &crypto_io_test_opts);
    qos_add_test("crypto-unencrypted-mcq", "ufs", ufstest_read_write,
                 &mcq_crypto_io_test_opts);
    qos_add_test("legacy-read-write", "ufs", ufstest_read_write, &io_test_opts);
    qos_add_test("mcq-read-write", "ufs", ufstest_read_write, &mcq_test_opts);
    qos_add_test("legacy-crypto-rejected", "ufs", ufstest_crypto_rejected,
                 &io_test_opts);
    qos_add_test("mcq-crypto-rejected", "ufs", ufstest_crypto_rejected,
                 &mcq_test_opts);
    qos_add_test("no-prdt", "ufs", ufstest_no_prdt, &io_test_opts);
    qos_add_test("sync-cache", "ufs", ufstest_sync_cache, &io_test_opts);
    qos_add_test("long-prdt", "ufs", ufstest_long_prdt, &io_test_opts);
    qos_add_test("short-prdt", "ufs", ufstest_short_prdt, &io_test_opts);
    qos_add_test("mcq-cq-wraparound", "ufs", ufstest_mcq_cq_wraparound,
                 &mcq_test_opts);
    qos_add_test("query-flag", "ufs", ufstest_query_flag_request,
                 &io_test_opts);
    qos_add_test("query-attribute", "ufs", ufstest_query_attr_request,
                 &io_test_opts);
    qos_add_test("query-desciptor", "ufs", ufstest_query_desc_request,
                 &io_test_opts);
    qos_add_test("wb-init", "ufs", ufstest_wb_init, &wb_test_opts);
    qos_add_test("wb-read-write", "ufs", ufstest_wb_read_write, &wb_test_opts);
    qos_add_test("hid", "ufs", ufstest_hid, &io_test_opts);
}

libqos_init(ufs_register_nodes);
