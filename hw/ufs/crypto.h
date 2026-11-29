/*
 * QEMU UFS inline crypto
 *
 * Copyright (c) 2026 Christian Hergert
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#ifndef HW_UFS_CRYPTO_H
#define HW_UFS_CRYPTO_H

#include "qapi/error.h"
#include "block/ufs.h"

typedef struct UfsHc UfsHc;
typedef struct UfsRequest UfsRequest;
typedef struct SCSIRequest SCSIRequest;

/*
 * scsi-hd currently transfers at most 128 KiB per callback.  Keep that as an
 * explicit device resource bound: an encrypted request owns one key snapshot,
 * one cipher object, and at most one buffer of this size.
 */
#define UFS_CRYPTO_MAX_BOUNCE_SIZE (128 * 1024)

/*
 * Legacy UFS exposes at most 32 request slots.  Apply the same aggregate
 * crypto limit to MCQ so its queue geometry cannot multiply dynamic cipher
 * and bounce-buffer allocations.
 */
#define UFS_CRYPTO_MAX_ACTIVE_REQUESTS 32

bool ufs_crypto_realize(UfsHc *u, Error **errp);
void ufs_crypto_init_capabilities(UfsHc *u);
bool ufs_crypto_general_enabled(UfsHc *u);
void ufs_crypto_reset(UfsHc *u);
void ufs_crypto_unrealize(UfsHc *u);
/* Raw AES-256-XTS keys only; data_unit_size is in bytes (512 or 4096). */
bool ufs_crypto_program_raw_slot(UfsHc *u, unsigned slot,
                                 const uint8_t *key, size_t key_len,
                                 uint32_t data_unit_size, Error **errp);
bool ufs_crypto_evict_slot(UfsHc *u, unsigned slot, Error **errp);
/* Generation counters alone are not key/configuration state. */
bool ufs_crypto_has_slot_state(const UfsHc *u);
enum UtpOcsCodes ufs_crypto_parse_utrd(UfsRequest *req);
enum UtpOcsCodes ufs_crypto_validate_upiu(UfsRequest *req);
enum UtpOcsCodes ufs_crypto_prepare_scsi_request(UfsRequest *req,
                                                 SCSIRequest *scsi_req);
int ufs_crypto_transform(UfsRequest *req, const uint8_t *src, uint8_t *dst,
                         size_t len, bool encrypt, Error **errp);
bool ufs_crypto_process_chunk(UfsRequest *req, uint8_t *scsi_buf, size_t len,
                              bool guest_to_device);
void ufs_crypto_clear_request(UfsRequest *req);
uint64_t ufs_crypto_reg_end(const UfsHc *u);
bool ufs_is_crypto_cfg_reg(UfsHc *u, uint64_t addr, unsigned size);
uint32_t ufs_crypto_cfg_read(UfsHc *u, uint64_t addr);
void ufs_crypto_cfg_write(UfsHc *u, uint64_t addr, uint32_t data);

#endif
