/*
 * QEMU UFS inline crypto bounded transfer path
 *
 * Copyright (c) 2026 Christian Hergert
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "scsi/constants.h"
#include "crypto.h"
#include "ufs.h"

static void ufs_crypto_bounce_zeroize(UfsRequestCrypto *crypto)
{
    /* Volatile stores prevent the compiler from eliding zeroization. */
    volatile uint8_t *p = crypto->bounce;
    size_t len = crypto->bounce_allocated;

    while (len--) {
        *p++ = 0;
    }
}

static bool ufs_crypto_chunk_failed(UfsRequestCrypto *crypto)
{
    crypto->failed = true;
    crypto->failure_ocs = UFS_OCS_GENERAL_CRYPTO_ERROR;
    ufs_crypto_bounce_zeroize(crypto);
    return false;
}

static bool ufs_crypto_ensure_bounce(UfsRequestCrypto *crypto, size_t len)
{
    uint8_t *bounce;

    if (len > UFS_CRYPTO_MAX_BOUNCE_SIZE) {
        return false;
    }

    if (crypto->bounce_allocated >= len) {
        return true;
    }

    bounce = g_try_malloc(len);
    if (!bounce) {
        return false;
    }

    ufs_crypto_bounce_zeroize(crypto);
    g_free(crypto->bounce);
    crypto->bounce = bounce;
    crypto->bounce_allocated = len;
    return true;
}

bool ufs_crypto_process_chunk(UfsRequest *req, uint8_t *scsi_buf, size_t len,
                              bool guest_to_device)
{
    UfsRequestCrypto *crypto = &req->crypto;
    uint64_t saved_dun = crypto->next_dun;

    if (!crypto->enabled || crypto->failed || !len || !scsi_buf ||
        crypto->data_offset > crypto->transfer_len ||
        len > crypto->transfer_len - crypto->data_offset ||
        !crypto->data_unit_size || len % crypto->data_unit_size ||
        !ufs_crypto_ensure_bounce(crypto, len)) {
        return ufs_crypto_chunk_failed(crypto);
    }

    if (guest_to_device) {
        if (ufs_sg_copy_from_guest(req, crypto->data_offset,
                                   crypto->bounce, len) != MEMTX_OK ||
            ufs_crypto_transform(req, crypto->bounce, scsi_buf, len, true,
                                 NULL) < 0) {
            crypto->next_dun = saved_dun;
            return ufs_crypto_chunk_failed(crypto);
        }
    } else {
        if (ufs_crypto_transform(req, scsi_buf, crypto->bounce, len, false,
                                 NULL) < 0 ||
            ufs_sg_copy_to_guest(req, crypto->data_offset,
                                 crypto->bounce, len) != MEMTX_OK) {
            crypto->next_dun = saved_dun;
            return ufs_crypto_chunk_failed(crypto);
        }
    }

    crypto->data_offset += len;
    ufs_crypto_bounce_zeroize(crypto);
    return true;
}
