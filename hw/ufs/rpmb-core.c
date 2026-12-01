/*
 * UFS RPMB authenticated frame execution.
 *
 * Wire contracts: Linux include/linux/rpmb.h and drivers/ufs/core/ufs-rpmb.c;
 * SanDisk ufs-utils. See tb371fc/docs/ufs-rpmb.md for pinned sources.
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#ifndef UFS_RPMB_STANDALONE
#include "qemu/osdep.h"
#else
#include <errno.h>
#include <stdlib.h>
#include <string.h>
#endif
#include "rpmb-core.h"

static bool mac_equal(const uint8_t *a, const uint8_t *b)
{
    volatile uint8_t diff = 0;

    for (size_t i = 0; i < UFS_RPMB_KEY_SIZE; i++) {
        diff |= a[i] ^ b[i];
    }
    return diff == 0;
}

static int sign_frames(UfsRpmbCore *s, UfsRpmbFrame *f, size_t n)
{
    int ret = s->ops->mac(s->opaque, s->media->key, f, n,
                          f[n - 1].bytes + UFS_RPMB_MAC_OFFSET);

    if (ret) {
        s->failed = true;
    }
    return ret;
}

static uint16_t status(UfsRpmbCore *s, uint16_t result)
{
    return result | (s->media->counter == UINT32_MAX ?
                     UFS_RPMB_COUNTER_EXPIRED : 0);
}

static int commit(UfsRpmbCore *s, UfsRpmbMedia *next)
{
    int ret = s->ops->commit(s->opaque, next);

    if (ret) {
        /* A failed directory fsync may already have replaced the file. */
        s->failed = true;
    } else {
        *s->media = *next;
    }
    ufs_rpmb_erase(next, sizeof(*next));
    free(next);
    return ret;
}

static int program_key(UfsRpmbCore *s, const UfsRpmbFrame *f,
                       size_t n, uint16_t *result)
{
    UfsRpmbMedia *next;

    *result = UFS_RPMB_GENERAL_FAILURE;
    if (n != 1 || s->media->programmed) {
        return 0;
    }
    next = malloc(sizeof(*next));
    if (!next) {
        return -ENOMEM;
    }
    *next = *s->media;
    memcpy(next->key, f->bytes + UFS_RPMB_MAC_OFFSET, sizeof(next->key));
    next->programmed = true;
    if (commit(s, next)) {
        return -EIO;
    }
    *result = UFS_RPMB_OK;
    return 0;
}

static int write_data(UfsRpmbCore *s, const UfsRpmbFrame *f,
                      size_t n, uint16_t *result)
{
    uint16_t address = ufs_rpmb_get16(f->bytes + UFS_RPMB_ADDRESS_OFFSET);
    uint16_t blocks = ufs_rpmb_get16(f->bytes + UFS_RPMB_COUNT_OFFSET);
    uint32_t counter = ufs_rpmb_get32(f->bytes + UFS_RPMB_COUNTER_OFFSET);
    uint8_t mac[32];
    UfsRpmbMedia *next;

    if (!s->media->programmed) {
        *result = UFS_RPMB_NO_KEY;
        return 0;
    }
    if (s->media->counter == UINT32_MAX) {
        *result = UFS_RPMB_WRITE_FAILURE;
        return 0;
    }
    if (address >= UFS_RPMB_BLOCKS ||
        (uint32_t)address + blocks > UFS_RPMB_BLOCKS) {
        *result = UFS_RPMB_ADDRESS_FAILURE;
        return 0;
    }
    *result = UFS_RPMB_GENERAL_FAILURE;
    if (!blocks || blocks > UFS_RPMB_MAX_FRAMES || blocks != n) {
        return 0;
    }
    for (size_t i = 0; i < n; i++) {
        if (ufs_rpmb_get16(f[i].bytes + UFS_RPMB_TYPE_OFFSET) !=
            UFS_RPMB_WRITE_DATA ||
            ufs_rpmb_get16(f[i].bytes + UFS_RPMB_ADDRESS_OFFSET) != address ||
            ufs_rpmb_get16(f[i].bytes + UFS_RPMB_COUNT_OFFSET) != blocks ||
            ufs_rpmb_get32(f[i].bytes + UFS_RPMB_COUNTER_OFFSET) != counter) {
            return 0;
        }
    }
    if (s->ops->mac(s->opaque, s->media->key, f, n, mac)) {
        s->failed = true;
        ufs_rpmb_erase(mac, sizeof(mac));
        return -EIO;
    }
    if (!mac_equal(mac, f[n - 1].bytes + UFS_RPMB_MAC_OFFSET)) {
        ufs_rpmb_erase(mac, sizeof(mac));
        *result = UFS_RPMB_AUTH_FAILURE;
        return 0;
    }
    ufs_rpmb_erase(mac, sizeof(mac));
    if (counter != s->media->counter) {
        *result = UFS_RPMB_COUNTER_FAILURE;
        return 0;
    }
    next = malloc(sizeof(*next));
    if (!next) {
        return -ENOMEM;
    }
    *next = *s->media;
    for (size_t i = 0; i < n; i++) {
        memcpy(next->data + (address + i) * UFS_RPMB_DATA_SIZE,
               f[i].bytes + UFS_RPMB_DATA_OFFSET, UFS_RPMB_DATA_SIZE);
    }
    next->counter++;
    if (commit(s, next)) {
        return -EIO;
    }
    *result = UFS_RPMB_OK;
    return 0;
}

void ufs_rpmb_core_init(UfsRpmbCore *s, UfsRpmbMedia *media,
                        const UfsRpmbOps *ops, void *opaque)
{
    memset(s, 0, sizeof(*s));
    s->media = media;
    s->ops = ops;
    s->opaque = opaque;
}

void ufs_rpmb_core_reset(UfsRpmbCore *s)
{
    memset(&s->result, 0, sizeof(s->result));
    s->result_valid = false;
    s->read_pending = false;
}

int ufs_rpmb_core_out(UfsRpmbCore *s, const UfsRpmbFrame *f, size_t n)
{
    uint16_t type, result = UFS_RPMB_GENERAL_FAILURE;
    uint8_t *reply = s->result.bytes;
    bool sign = false;
    int ret = 0;

    if (s->failed) {
        return -EIO;
    }
    if (!n || n > UFS_RPMB_MAX_FRAMES) {
        return -EINVAL;
    }
    type = ufs_rpmb_get16(f->bytes + UFS_RPMB_TYPE_OFFSET);
    if (type == UFS_RPMB_READ_RESULT) {
        UfsRpmbFrame one;

        if (n != 1 || !s->result_valid) {
            return -EINVAL;
        }
        if (s->read_pending) {
            ret = ufs_rpmb_core_prepare_in(s, &one, 1);
            if (!ret) {
                ufs_rpmb_core_complete_in(s, &one);
            }
        }
        return ret;
    }

    s->read_pending = false;
    memset(reply, 0, UFS_RPMB_FRAME_SIZE);
    s->result_valid = true;
    ufs_rpmb_put16(reply + UFS_RPMB_TYPE_OFFSET,
                   type <= UFS_RPMB_READ_DATA ? type << 8 : type);
    switch (type) {
    case UFS_RPMB_PROGRAM_KEY:
        ret = program_key(s, f, n, &result);
        break;
    case UFS_RPMB_READ_COUNTER:
        if (n == 1) {
            memcpy(reply + UFS_RPMB_NONCE_OFFSET,
                   f->bytes + UFS_RPMB_NONCE_OFFSET, UFS_RPMB_NONCE_SIZE);
            ufs_rpmb_put32(reply + UFS_RPMB_COUNTER_OFFSET, s->media->counter);
            result = s->media->programmed ? UFS_RPMB_OK : UFS_RPMB_NO_KEY;
            sign = s->media->programmed;
        }
        break;
    case UFS_RPMB_WRITE_DATA:
        ret = write_data(s, f, n, &result);
        memcpy(reply + UFS_RPMB_ADDRESS_OFFSET,
               f->bytes + UFS_RPMB_ADDRESS_OFFSET, 2);
        ufs_rpmb_put32(reply + UFS_RPMB_COUNTER_OFFSET, s->media->counter);
        sign = s->media->programmed;
        break;
    case UFS_RPMB_READ_DATA:
        if (n == 1) {
            memcpy(reply + UFS_RPMB_NONCE_OFFSET,
                   f->bytes + UFS_RPMB_NONCE_OFFSET, UFS_RPMB_NONCE_SIZE);
            memcpy(reply + UFS_RPMB_ADDRESS_OFFSET,
                   f->bytes + UFS_RPMB_ADDRESS_OFFSET, 4);
            s->read_pending = true;
            return 0;
        }
        break;
    default:
        break;
    }
    ufs_rpmb_put16(reply + UFS_RPMB_RESULT_OFFSET, status(s, result));
    if (ret) {
        return ret;
    }
    return sign ? sign_frames(s, &s->result, 1) : 0;
}

int ufs_rpmb_core_prepare_in(UfsRpmbCore *s, UfsRpmbFrame *f, size_t n)
{
    uint16_t address, blocks, result = UFS_RPMB_OK;

    if (s->failed) {
        return -EIO;
    }
    if (!s->result_valid || !n || n > UFS_RPMB_MAX_FRAMES) {
        return -EINVAL;
    }
    if (!s->read_pending) {
        if (n != 1) {
            return -EINVAL;
        }
        *f = s->result;
        return 0;
    }
    address = ufs_rpmb_get16(s->result.bytes + UFS_RPMB_ADDRESS_OFFSET);
    blocks = ufs_rpmb_get16(s->result.bytes + UFS_RPMB_COUNT_OFFSET);
    if (!s->media->programmed) {
        result = UFS_RPMB_NO_KEY;
    } else if (address >= UFS_RPMB_BLOCKS ||
               address + n > UFS_RPMB_BLOCKS ||
               (uint32_t)address + blocks > UFS_RPMB_BLOCKS) {
        result = UFS_RPMB_ADDRESS_FAILURE;
    } else if (blocks > UFS_RPMB_MAX_FRAMES) {
        result = UFS_RPMB_GENERAL_FAILURE;
    }
    for (size_t i = 0; i < n; i++) {
        memset(&f[i], 0, sizeof(f[i]));
        memcpy(f[i].bytes + UFS_RPMB_NONCE_OFFSET,
               s->result.bytes + UFS_RPMB_NONCE_OFFSET, UFS_RPMB_NONCE_SIZE);
        ufs_rpmb_put16(f[i].bytes + UFS_RPMB_ADDRESS_OFFSET, address);
        ufs_rpmb_put16(f[i].bytes + UFS_RPMB_COUNT_OFFSET, n);
        ufs_rpmb_put16(f[i].bytes + UFS_RPMB_RESULT_OFFSET, status(s, result));
        ufs_rpmb_put16(f[i].bytes + UFS_RPMB_TYPE_OFFSET,
                       UFS_RPMB_READ_DATA << 8);
        if (result == UFS_RPMB_OK) {
            memcpy(f[i].bytes + UFS_RPMB_DATA_OFFSET,
                   s->media->data + (address + i) * UFS_RPMB_DATA_SIZE,
                   UFS_RPMB_DATA_SIZE);
        }
    }
    if (!s->media->programmed) {
        return 0;
    }
    if (result == UFS_RPMB_OK) {
        return sign_frames(s, f, n);
    }
    /* A failed read repeats the single authenticated error result. */
    if (sign_frames(s, f, 1)) {
        return -EIO;
    }
    for (size_t i = 1; i < n; i++) {
        f[i] = f[0];
    }
    return 0;
}

void ufs_rpmb_core_complete_in(UfsRpmbCore *s, const UfsRpmbFrame *last)
{
    s->result = *last;
    s->read_pending = false;
}
