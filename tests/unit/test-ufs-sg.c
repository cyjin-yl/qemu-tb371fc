/*
 * QEMU UFS scatter/gather helper tests
 *
 * Copyright (c) 2026 Christian Hergert
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qemu/units.h"
#include "crypto/cipher.h"
#include "crypto/init.h"
#include "scsi/constants.h"
#include "system/dma.h"
#include "hw/ufs/crypto.h"
#include "hw/ufs/ufs.h"

#define TEST_DMA_SIZE (512 * KiB)

typedef struct TestDma {
    uint8_t *memory;
    unsigned int calls;
    unsigned int fail_call;
    MemTxResult fail_result;
} TestDma;

MemTxResult address_space_rw(const AddressSpace *as, hwaddr addr,
                             MemTxAttrs attrs, void *buf, hwaddr len,
                             bool is_write)
{
    const MemTxAttrs expected_attrs = MEMTXATTRS_UNSPECIFIED;
    TestDma *dma = (TestDma *)as;

    g_assert_nonnull(dma);
    g_assert_cmpmem(&attrs, sizeof(attrs),
                    &expected_attrs, sizeof(expected_attrs));

    dma->calls++;
    if (dma->calls == dma->fail_call) {
        return dma->fail_result;
    }
    if (addr > TEST_DMA_SIZE || len > TEST_DMA_SIZE - addr) {
        return MEMTX_DECODE_ERROR;
    }

    if (is_write) {
        memcpy(dma->memory + addr, buf, len);
    } else {
        memcpy(buf, dma->memory + addr, len);
    }

    return MEMTX_OK;
}

static void test_dma_init(TestDma *dma)
{
    dma->memory = g_malloc0(TEST_DMA_SIZE);
}

static void test_dma_clear(TestDma *dma)
{
    g_clear_pointer(&dma->memory, g_free);
}

static uint64_t test_entries_size(const ScatterGatherEntry *entries,
                                  size_t nentries)
{
    uint64_t size = 0;

    for (size_t i = 0; i < nentries; i++) {
        g_assert_cmpuint(entries[i].len, <=, UINT64_MAX - size);
        size += entries[i].len;
    }

    return size;
}

static void test_request_init(UfsRequest *req, QEMUSGList *sg,
                              TestDma *dma, ScatterGatherEntry *entries,
                              size_t nentries)
{
    uint64_t size = test_entries_size(entries, nentries);

    g_assert_cmpuint(nentries, <=, INT_MAX);

    sg->sg = entries;
    sg->nsg = nentries;
    sg->nalloc = nentries;
    sg->size = size;
    sg->as = (AddressSpace *)dma;
    req->sg = sg;
    req->data_len = size;
}

static void test_guest_store(TestDma *dma,
                             const ScatterGatherEntry *entries,
                             size_t nentries, const uint8_t *src)
{
    for (size_t i = 0; i < nentries; i++) {
        g_assert_cmpuint(entries[i].base, <=, TEST_DMA_SIZE);
        g_assert_cmpuint(entries[i].len,
                         <=, TEST_DMA_SIZE - entries[i].base);
        memcpy(dma->memory + entries[i].base, src, entries[i].len);
        src += entries[i].len;
    }
}

static void test_guest_load(TestDma *dma,
                            const ScatterGatherEntry *entries,
                            size_t nentries, uint8_t *dst)
{
    for (size_t i = 0; i < nentries; i++) {
        g_assert_cmpuint(entries[i].base, <=, TEST_DMA_SIZE);
        g_assert_cmpuint(entries[i].len,
                         <=, TEST_DMA_SIZE - entries[i].base);
        memcpy(dst, dma->memory + entries[i].base, entries[i].len);
        dst += entries[i].len;
    }
}

static void test_fill_pattern(uint8_t *buf, size_t len, uint8_t seed)
{
    for (size_t i = 0; i < len; i++) {
        buf[i] = seed + i * 37;
    }
}

static void test_crypto_request_init(UfsRequest *req, uint32_t data_unit_size,
                                     uint64_t dun, uint64_t transfer_len)
{
    for (size_t i = 0; i < sizeof(req->crypto.key); i++) {
        req->crypto.key[i] = i * 3 + 1;
    }

    req->crypto.enabled = true;
    req->crypto.initial_dun = dun;
    req->crypto.next_dun = dun;
    req->crypto.data_unit_size = data_unit_size;
    req->crypto.transfer_len = transfer_len;
    req->crypto.cipher = qcrypto_cipher_new(QCRYPTO_CIPHER_ALGO_AES_256,
                                             QCRYPTO_CIPHER_MODE_XTS,
                                             req->crypto.key,
                                             sizeof(req->crypto.key),
                                             &error_abort);
}

static void test_crypto_request_clear(UfsRequest *req)
{
    qcrypto_cipher_free(req->crypto.cipher);
    if (req->crypto.bounce) {
        memset(req->crypto.bounce, 0, req->crypto.bounce_allocated);
        g_free(req->crypto.bounce);
    }
    memset(&req->crypto, 0, sizeof(req->crypto));
}

static void test_assert_bounce_zero(const UfsRequest *req)
{
    for (size_t i = 0; i < req->crypto.bounce_allocated; i++) {
        g_assert_cmphex(req->crypto.bounce[i], ==, 0);
    }
}

static void test_ufs_sg_single_prd(void)
{
    ScatterGatherEntry entries[] = {
        { .base = 0x1000, .len = 1024 },
    };
    g_autofree uint8_t *logical = g_malloc(1024);
    g_autofree uint8_t *actual = g_malloc(333);
    g_autofree uint8_t *replacement = g_malloc(211);
    g_autofree uint8_t *guest = g_malloc(1024);
    TestDma dma = { 0 };
    QEMUSGList sg = { 0 };
    UfsRequest req = { 0 };

    test_dma_init(&dma);
    test_request_init(&req, &sg, &dma, entries, G_N_ELEMENTS(entries));
    test_fill_pattern(logical, 1024, 0x31);
    test_guest_store(&dma, entries, G_N_ELEMENTS(entries), logical);

    g_assert_cmpuint(ufs_sg_copy_from_guest(&req, 123, actual, 333),
                     ==, MEMTX_OK);
    g_assert_cmpmem(actual, 333, logical + 123, 333);

    test_fill_pattern(replacement, 211, 0x92);
    g_assert_cmpuint(ufs_sg_copy_to_guest(&req, 701, replacement, 211),
                     ==, MEMTX_OK);
    memcpy(logical + 701, replacement, 211);
    test_guest_load(&dma, entries, G_N_ELEMENTS(entries), guest);
    g_assert_cmpmem(guest, 1024, logical, 1024);
    g_assert_cmpuint(dma.calls, ==, 2);

    test_dma_clear(&dma);
}

static void test_ufs_sg_boundaries(void)
{
    ScatterGatherEntry entries[] = {
        { .base = 0x01000, .len = 127 },
        { .base = 0x04000, .len = 385 },
        { .base = 0x07000, .len = 1000 },
        { .base = 0x0a000, .len = 500 },
        { .base = 0x0d000, .len = 800 },
        { .base = 0x10000, .len = 900 },
        { .base = 0x13000, .len = 1000 },
        { .base = 0x16000, .len = 1000 },
        { .base = 0x19000, .len = 1000 },
        { .base = 0x1c000, .len = 1480 },
    };
    g_autofree uint8_t *logical = g_malloc(8192);
    g_autofree uint8_t *actual = g_malloc(8192);
    g_autofree uint8_t *replacement = g_malloc(8192);
    g_autofree uint8_t *guest = g_malloc(8192);
    TestDma dma = { 0 };
    QEMUSGList sg = { 0 };
    UfsRequest req = { 0 };

    test_dma_init(&dma);
    test_request_init(&req, &sg, &dma, entries, G_N_ELEMENTS(entries));
    g_assert_cmpuint(req.data_len, ==, 8192);
    test_fill_pattern(logical, 8192, 0x17);
    test_guest_store(&dma, entries, G_N_ELEMENTS(entries), logical);

    /* Exactly two PRDs, starting at a nonzero offset in the first. */
    g_assert_cmpuint(ufs_sg_copy_from_guest(&req, 107, actual, 40),
                     ==, MEMTX_OK);
    g_assert_cmpmem(actual, 40, logical + 107, 40);

    /* One 512-byte unit split across three PRDs. */
    g_assert_cmpuint(ufs_sg_copy_from_guest(&req, 100, actual, 512),
                     ==, MEMTX_OK);
    g_assert_cmpmem(actual, 512, logical + 100, 512);

    /* One 4096-byte unit split across several PRDs. */
    g_assert_cmpuint(ufs_sg_copy_from_guest(&req, 256, actual, 4096),
                     ==, MEMTX_OK);
    g_assert_cmpmem(actual, 4096, logical + 256, 4096);

    /* Exercise every PRD in both directions. */
    g_assert_cmpuint(ufs_sg_copy_from_guest(&req, 0, actual, 8192),
                     ==, MEMTX_OK);
    g_assert_cmpmem(actual, 8192, logical, 8192);

    test_fill_pattern(replacement, 8192, 0xa4);
    g_assert_cmpuint(ufs_sg_copy_to_guest(&req, 0, replacement, 8192),
                     ==, MEMTX_OK);
    test_guest_load(&dma, entries, G_N_ELEMENTS(entries), guest);
    g_assert_cmpmem(guest, 8192, replacement, 8192);

    test_dma_clear(&dma);
}

static void test_ufs_sg_repeated_chunks(void)
{
    ScatterGatherEntry entries[10];
    g_autofree uint8_t *logical = g_malloc(200 * KiB);
    g_autofree uint8_t *actual = g_malloc(200 * KiB);
    TestDma dma = { 0 };
    QEMUSGList sg = { 0 };
    UfsRequest req = { 0 };
    size_t offset = 0;

    for (size_t i = 0; i < G_N_ELEMENTS(entries); i++) {
        entries[i].base = 0x1000 + i * 24 * KiB;
        entries[i].len = 20 * KiB;
    }

    test_dma_init(&dma);
    test_request_init(&req, &sg, &dma, entries, G_N_ELEMENTS(entries));
    g_assert_cmpuint(req.data_len, >, 128 * KiB);
    test_fill_pattern(logical, req.data_len, 0x5b);
    test_guest_store(&dma, entries, G_N_ELEMENTS(entries), logical);

    while (offset < req.data_len) {
        size_t len = MIN(64 * KiB, req.data_len - offset);

        g_assert_cmpuint(ufs_sg_copy_from_guest(&req, offset,
                                               actual + offset, len),
                         ==, MEMTX_OK);
        offset += len;
    }

    g_assert_cmpmem(actual, req.data_len, logical, req.data_len);
    test_dma_clear(&dma);
}

static void test_ufs_sg_ranges(void)
{
    ScatterGatherEntry entries[] = {
        { .base = 0x1000, .len = 1024 },
    };
    uint8_t byte = 0;
    TestDma dma = { 0 };
    QEMUSGList sg = { 0 };
    UfsRequest req = { 0 };

    test_dma_init(&dma);
    test_request_init(&req, &sg, &dma, entries, G_N_ELEMENTS(entries));

    g_assert_cmpuint(ufs_sg_copy_from_guest(&req, 0, NULL, 0),
                     ==, MEMTX_OK);
    g_assert_cmpuint(ufs_sg_copy_to_guest(&req, req.data_len, NULL, 0),
                     ==, MEMTX_OK);
    g_assert_cmpuint(dma.calls, ==, 0);

    g_assert_cmpuint(ufs_sg_copy_from_guest(&req, req.data_len + 1,
                                           &byte, 0),
                     ==, MEMTX_DECODE_ERROR);
    g_assert_cmpuint(ufs_sg_copy_from_guest(&req, req.data_len, &byte, 1),
                     ==, MEMTX_DECODE_ERROR);
    g_assert_cmpuint(ufs_sg_copy_to_guest(&req, req.data_len - 1, &byte, 2),
                     ==, MEMTX_DECODE_ERROR);

    req.data_len = UINT64_MAX;
    g_assert_cmpuint(ufs_sg_copy_from_guest(&req, UINT64_MAX - 1, &byte, 2),
                     ==, MEMTX_DECODE_ERROR);
    g_assert_cmpuint(dma.calls, ==, 0);

    req.data_len = entries[0].len;
    entries[0].base = UINT64_MAX - 5;
    g_assert_cmpuint(ufs_sg_copy_from_guest(&req, 0, &byte, 10),
                     ==, MEMTX_DECODE_ERROR);
    g_assert_cmpuint(ufs_sg_copy_from_guest(&req, 6, &byte, 1),
                     ==, MEMTX_DECODE_ERROR);
    g_assert_cmpuint(dma.calls, ==, 0);

    test_dma_clear(&dma);
}

static void test_ufs_sg_dma_failure(void)
{
    ScatterGatherEntry entries[] = {
        { .base = 0x1000, .len = 128 },
        { .base = 0x2000, .len = 128 },
        { .base = 0x3000, .len = 128 },
    };
    uint8_t logical[384];
    uint8_t actual[384];
    uint8_t replacement[384];
    uint8_t guest[384];
    TestDma dma = { 0 };
    QEMUSGList sg = { 0 };
    UfsRequest req = { 0 };

    test_dma_init(&dma);
    test_request_init(&req, &sg, &dma, entries, G_N_ELEMENTS(entries));
    test_fill_pattern(logical, sizeof(logical), 0x29);
    test_guest_store(&dma, entries, G_N_ELEMENTS(entries), logical);
    memset(actual, 0xcc, sizeof(actual));
    req.crypto.data_offset = 77;
    dma.fail_call = 2;
    dma.fail_result = MEMTX_ACCESS_ERROR;

    g_assert_cmpuint(ufs_sg_copy_from_guest(&req, 0, actual,
                                           sizeof(actual)),
                     ==, MEMTX_ACCESS_ERROR);
    g_assert_cmpuint(dma.calls, ==, 2);
    g_assert_cmpmem(actual, 128, logical, 128);
    for (size_t i = 128; i < sizeof(actual); i++) {
        g_assert_cmphex(actual[i], ==, 0xcc);
    }
    g_assert_cmpuint(req.crypto.data_offset, ==, 77);

    memset(dma.memory, 0xdd, TEST_DMA_SIZE);
    test_fill_pattern(replacement, sizeof(replacement), 0x83);
    dma.calls = 0;
    dma.fail_call = 2;
    dma.fail_result = MEMTX_ERROR;
    g_assert_cmpuint(ufs_sg_copy_to_guest(&req, 0, replacement,
                                         sizeof(replacement)),
                     ==, MEMTX_ERROR);
    g_assert_cmpuint(dma.calls, ==, 2);
    test_guest_load(&dma, entries, G_N_ELEMENTS(entries), guest);
    g_assert_cmpmem(guest, 128, replacement, 128);
    for (size_t i = 128; i < sizeof(guest); i++) {
        g_assert_cmphex(guest[i], ==, 0xdd);
    }
    g_assert_cmpuint(req.crypto.data_offset, ==, 77);

    test_dma_clear(&dma);
}

static void test_ufs_crypto_bounded_transfer(void)
{
    enum {
        TEST_BLOCK_SIZE = 4096,
        TEST_BLOCK_COUNT = 33,
        TEST_FIRST_CHUNK = 128 * KiB,
        TEST_TRANSFER_SIZE = TEST_BLOCK_SIZE * TEST_BLOCK_COUNT,
    };
    ScatterGatherEntry entries[TEST_BLOCK_COUNT];
    g_autofree uint8_t *plaintext = g_malloc(TEST_TRANSFER_SIZE);
    g_autofree uint8_t *ciphertext = g_malloc(TEST_TRANSFER_SIZE);
    g_autofree uint8_t *recovered = g_malloc(TEST_TRANSFER_SIZE);
    TestDma dma = { 0 };
    QEMUSGList sg = { 0 };
    UfsRequest req = { 0 };
    const uint64_t initial_dun = UINT64_C(0x1020304050607080);

    for (size_t i = 0; i < G_N_ELEMENTS(entries); i++) {
        entries[i].base = 0x1000 + i * TEST_BLOCK_SIZE;
        entries[i].len = TEST_BLOCK_SIZE;
    }

    test_dma_init(&dma);
    test_request_init(&req, &sg, &dma, entries, G_N_ELEMENTS(entries));
    test_crypto_request_init(&req, TEST_BLOCK_SIZE, initial_dun,
                             TEST_TRANSFER_SIZE);
    test_fill_pattern(plaintext, TEST_TRANSFER_SIZE, 0x37);
    test_guest_store(&dma, entries, G_N_ELEMENTS(entries), plaintext);

    g_assert_true(ufs_crypto_process_chunk(&req, ciphertext,
                                           TEST_FIRST_CHUNK,
                                           true));
    g_assert_cmpuint(req.crypto.data_offset, ==, TEST_FIRST_CHUNK);
    g_assert_cmpuint(req.crypto.next_dun, ==,
                     initial_dun + TEST_FIRST_CHUNK / TEST_BLOCK_SIZE);
    g_assert_true(ufs_crypto_process_chunk(
        &req, ciphertext + TEST_FIRST_CHUNK,
        TEST_TRANSFER_SIZE - TEST_FIRST_CHUNK, true));
    g_assert_cmpuint(req.crypto.data_offset, ==, TEST_TRANSFER_SIZE);
    g_assert_cmpuint(req.crypto.next_dun, ==,
                     initial_dun + TEST_BLOCK_COUNT);
    g_assert_cmpint(memcmp(ciphertext, plaintext, TEST_TRANSFER_SIZE), !=, 0);
    test_assert_bounce_zero(&req);

    memset(dma.memory, 0, TEST_DMA_SIZE);
    req.crypto.data_offset = 0;
    req.crypto.next_dun = initial_dun;
    g_assert_true(ufs_crypto_process_chunk(&req, ciphertext,
                                           TEST_FIRST_CHUNK,
                                           false));
    g_assert_true(ufs_crypto_process_chunk(
        &req, ciphertext + TEST_FIRST_CHUNK,
        TEST_TRANSFER_SIZE - TEST_FIRST_CHUNK, false));
    test_guest_load(&dma, entries, G_N_ELEMENTS(entries), recovered);
    g_assert_cmpmem(recovered, TEST_TRANSFER_SIZE,
                    plaintext, TEST_TRANSFER_SIZE);
    g_assert_cmpuint(req.crypto.data_offset, ==, TEST_TRANSFER_SIZE);
    g_assert_cmpuint(req.crypto.next_dun, ==,
                     initial_dun + TEST_BLOCK_COUNT);
    test_assert_bounce_zero(&req);

    test_crypto_request_clear(&req);
    test_dma_clear(&dma);
}

static void test_ufs_crypto_transfer_errors(void)
{
    ScatterGatherEntry entries[] = {
        { .base = 0x1000, .len = 2048 },
        { .base = 0x2000, .len = 2048 },
    };
    uint8_t plaintext[4096];
    uint8_t scsi_buf[4096];
    uint8_t untouched[sizeof(scsi_buf)];
    TestDma dma = { 0 };
    QEMUSGList sg = { 0 };
    UfsRequest req = { 0 };
    const uint64_t initial_dun = 41;

    test_dma_init(&dma);
    test_request_init(&req, &sg, &dma, entries, G_N_ELEMENTS(entries));
    test_crypto_request_init(&req, 4096, initial_dun, sizeof(scsi_buf));
    test_fill_pattern(plaintext, sizeof(plaintext), 0x19);
    test_guest_store(&dma, entries, G_N_ELEMENTS(entries), plaintext);
    memset(scsi_buf, 0xcc, sizeof(scsi_buf));
    memcpy(untouched, scsi_buf, sizeof(untouched));

    g_assert_false(ufs_crypto_process_chunk(&req, scsi_buf, 512, true));
    g_assert_true(req.crypto.failed);
    g_assert_cmpuint(req.crypto.failure_ocs, ==,
                     UFS_OCS_GENERAL_CRYPTO_ERROR);
    g_assert_cmpuint(req.crypto.data_offset, ==, 0);
    g_assert_cmpuint(req.crypto.next_dun, ==, initial_dun);
    g_assert_cmpmem(scsi_buf, sizeof(scsi_buf), untouched, sizeof(untouched));

    req.crypto.failed = false;
    req.crypto.failure_ocs = UFS_OCS_SUCCESS;
    dma.calls = 0;
    dma.fail_call = 1;
    dma.fail_result = MEMTX_ACCESS_ERROR;
    g_assert_false(ufs_crypto_process_chunk(&req, scsi_buf,
                                            sizeof(scsi_buf), true));
    g_assert_true(req.crypto.failed);
    g_assert_cmpuint(req.crypto.data_offset, ==, 0);
    g_assert_cmpuint(req.crypto.next_dun, ==, initial_dun);
    g_assert_cmpmem(scsi_buf, sizeof(scsi_buf), untouched, sizeof(untouched));
    test_assert_bounce_zero(&req);

    req.crypto.failed = false;
    req.crypto.failure_ocs = UFS_OCS_SUCCESS;
    dma.calls = 0;
    dma.fail_call = 0;
    qcrypto_cipher_free(req.crypto.cipher);
    req.crypto.cipher = NULL;
    g_assert_false(ufs_crypto_process_chunk(&req, scsi_buf,
                                            sizeof(scsi_buf), true));
    g_assert_true(req.crypto.failed);
    g_assert_cmpuint(req.crypto.next_dun, ==, initial_dun);
    g_assert_cmpmem(scsi_buf, sizeof(scsi_buf), untouched, sizeof(untouched));
    test_assert_bounce_zero(&req);

    req.crypto.failed = false;
    req.crypto.failure_ocs = UFS_OCS_SUCCESS;
    req.crypto.cipher = qcrypto_cipher_new(QCRYPTO_CIPHER_ALGO_AES_256,
                                            QCRYPTO_CIPHER_MODE_XTS,
                                            req.crypto.key,
                                            sizeof(req.crypto.key),
                                            &error_abort);
    g_assert_cmpint(ufs_crypto_transform(&req, plaintext, scsi_buf,
                                         sizeof(scsi_buf), true,
                                         &error_abort), ==, 0);
    req.crypto.next_dun = initial_dun;
    memset(dma.memory, 0xdd, TEST_DMA_SIZE);
    dma.calls = 0;
    dma.fail_call = 2;
    dma.fail_result = MEMTX_ERROR;
    g_assert_false(ufs_crypto_process_chunk(&req, scsi_buf,
                                            sizeof(scsi_buf), false));
    g_assert_true(req.crypto.failed);
    g_assert_cmpuint(req.crypto.data_offset, ==, 0);
    g_assert_cmpuint(req.crypto.next_dun, ==, initial_dun);
    g_assert_cmpmem(dma.memory + entries[0].base, entries[0].len,
                    plaintext, entries[0].len);
    for (size_t i = 0; i < entries[1].len; i++) {
        g_assert_cmphex(dma.memory[entries[1].base + i], ==, 0xdd);
    }
    test_assert_bounce_zero(&req);

    test_crypto_request_clear(&req);
    test_dma_clear(&dma);
}

static void test_ufs_crypto_resource_bound(void)
{
    enum {
        TEST_TAIL_SIZE = 4096,
        TEST_TRANSFER_SIZE = UFS_CRYPTO_MAX_BOUNCE_SIZE + TEST_TAIL_SIZE,
    };
    ScatterGatherEntry entries[] = {
        { .base = 0x1000, .len = TEST_TRANSFER_SIZE },
    };
    g_autofree uint8_t *scsi_buf = g_malloc0(TEST_TRANSFER_SIZE);
    TestDma dma = { 0 };
    QEMUSGList sg = { 0 };
    UfsRequest req = { 0 };
    uint8_t *bounce;

    test_dma_init(&dma);
    test_request_init(&req, &sg, &dma, entries, G_N_ELEMENTS(entries));
    test_crypto_request_init(&req, 4096, 7, TEST_TRANSFER_SIZE);

    g_assert_false(ufs_crypto_process_chunk(&req, scsi_buf,
                                            TEST_TRANSFER_SIZE, true));
    g_assert_true(req.crypto.failed);
    g_assert_null(req.crypto.bounce);
    g_assert_cmpuint(req.crypto.bounce_allocated, ==, 0);

    req.crypto.failed = false;
    req.crypto.failure_ocs = UFS_OCS_SUCCESS;
    g_assert_true(ufs_crypto_process_chunk(&req, scsi_buf,
                                           UFS_CRYPTO_MAX_BOUNCE_SIZE,
                                           true));
    g_assert_cmpuint(req.crypto.bounce_allocated, ==,
                     UFS_CRYPTO_MAX_BOUNCE_SIZE);
    test_assert_bounce_zero(&req);
    bounce = req.crypto.bounce;

    g_assert_true(ufs_crypto_process_chunk(
        &req, scsi_buf + UFS_CRYPTO_MAX_BOUNCE_SIZE,
        TEST_TAIL_SIZE, true));
    g_assert_true(req.crypto.bounce == bounce);
    g_assert_cmpuint(req.crypto.bounce_allocated, ==,
                     UFS_CRYPTO_MAX_BOUNCE_SIZE);
    g_assert_cmpuint(req.crypto.data_offset, ==, TEST_TRANSFER_SIZE);
    test_assert_bounce_zero(&req);

    test_crypto_request_clear(&req);
    test_dma_clear(&dma);
}

int main(int argc, char **argv)
{
    g_test_init(&argc, &argv, NULL);
    g_assert_cmpint(qcrypto_init(NULL), ==, 0);

    g_test_add_func("/ufs/sg/single-prd", test_ufs_sg_single_prd);
    g_test_add_func("/ufs/sg/boundaries", test_ufs_sg_boundaries);
    g_test_add_func("/ufs/sg/repeated-chunks", test_ufs_sg_repeated_chunks);
    g_test_add_func("/ufs/sg/ranges", test_ufs_sg_ranges);
    g_test_add_func("/ufs/sg/dma-failure", test_ufs_sg_dma_failure);
    g_test_add_func("/ufs/crypto/bounded-transfer",
                    test_ufs_crypto_bounded_transfer);
    g_test_add_func("/ufs/crypto/transfer-errors",
                    test_ufs_crypto_transfer_errors);
    g_test_add_func("/ufs/crypto/resource-bound",
                    test_ufs_crypto_resource_bound);

    return g_test_run();
}
