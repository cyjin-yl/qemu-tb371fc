/*
 * QEMU UFS inline crypto data-unit transform
 *
 * Copyright (c) 2026 Christian Hergert
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "crypto/cipher.h"
#include "scsi/constants.h"
#include "ufs.h"
#include "crypto.h"

#define UFS_CRYPTO_IV_SIZE 16

static void ufs_crypto_transform_failed(UfsRequestCrypto *crypto)
{
    crypto->failed = true;
    crypto->failure_ocs = UFS_OCS_GENERAL_CRYPTO_ERROR;
}

static int ufs_crypto_transform_error(UfsRequestCrypto *crypto,
                                      Error **errp, const char *message)
{
    if (crypto) {
        ufs_crypto_transform_failed(crypto);
    }
    error_setg(errp, "%s", message);
    return -1;
}

int ufs_crypto_transform(UfsRequest *req, const uint8_t *src, uint8_t *dst,
                         size_t len, bool encrypt, Error **errp)
{
    UfsRequestCrypto *crypto;
    uint8_t iv[UFS_CRYPTO_IV_SIZE] = { 0 };
    uint64_t dun;
    uint64_t num_data_units;
    size_t offset = 0;
    int ret = -1;

    if (!req) {
        return ufs_crypto_transform_error(NULL, errp,
                                          "UFS crypto request is absent");
    }

    crypto = &req->crypto;
    if ((!src || !dst) && len) {
        return ufs_crypto_transform_error(
            crypto, errp, "UFS crypto transform buffer is absent");
    }
    if (!crypto->cipher) {
        return ufs_crypto_transform_error(
            crypto, errp, "UFS crypto cipher is absent");
    }
    if (crypto->data_unit_size != 512 && crypto->data_unit_size != 4096) {
        return ufs_crypto_transform_error(
            crypto, errp, "UFS crypto data unit size is invalid");
    }
    if (len % crypto->data_unit_size) {
        return ufs_crypto_transform_error(
            crypto, errp,
            "UFS crypto transform length is not data-unit aligned");
    }

    num_data_units = len / crypto->data_unit_size;
    if (num_data_units > UINT64_MAX - crypto->next_dun) {
        return ufs_crypto_transform_error(
            crypto, errp, "UFS crypto data unit number would overflow");
    }

    dun = crypto->next_dun;
    while (offset < len) {
        memset(iv, 0, sizeof(iv));
        stq_le_p(iv, dun);

        if (qcrypto_cipher_setiv(crypto->cipher, iv, sizeof(iv), errp) < 0) {
            ufs_crypto_transform_failed(crypto);
            goto out;
        }

        if (encrypt) {
            ret = qcrypto_cipher_encrypt(crypto->cipher, src + offset,
                                         dst + offset,
                                         crypto->data_unit_size, errp);
        } else {
            ret = qcrypto_cipher_decrypt(crypto->cipher, src + offset,
                                         dst + offset,
                                         crypto->data_unit_size, errp);
        }
        if (ret < 0) {
            ufs_crypto_transform_failed(crypto);
            goto out;
        }

        offset += crypto->data_unit_size;
        dun++;
    }

    crypto->next_dun = dun;
    ret = 0;

out:
    /* The IV is not secret, but clear it with the rest of transient state. */
    memset(iv, 0, sizeof(iv));
    return ret;
}
