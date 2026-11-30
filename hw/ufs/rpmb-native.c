/*
 * Optional persistent UFS RPMB, attached to the real UTP/PRDT DMA path.
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#include "qemu/osdep.h"
#include "qapi/error.h"
#include "crypto/hash.h"
#include "crypto/hmac.h"
#include "migration/blocker.h"
#include "rpmb-native.h"
#include "rpmb-file.h"

struct UfsRpmbDevice {
    UfsRpmbCore core;
    UfsRpmbMedia media;
    UfsRpmbFile *file;
    Error *migration_blocker;
};

static int rpmb_hash(const uint8_t *data, size_t len, uint8_t out[32])
{
    uint8_t *result = out;
    size_t result_len = 32;

    return qcrypto_hash_bytes(QCRYPTO_HASH_ALGO_SHA256, data, len,
                              &result, &result_len, NULL);
}

static int rpmb_mac(void *opaque, const uint8_t key[32],
                    const UfsRpmbFrame *frames, size_t count, uint8_t out[32])
{
    g_autoptr(QCryptoHmac) hmac = NULL;
    struct iovec iov[UFS_RPMB_MAX_FRAMES];
    uint8_t *result = out;
    size_t result_len = 32;

    hmac = qcrypto_hmac_new(QCRYPTO_HASH_ALGO_SHA256, key, 32, NULL);
    if (!hmac) {
        return -EIO;
    }
    for (size_t i = 0; i < count; i++) {
        iov[i].iov_base = (void *)(frames[i].bytes + UFS_RPMB_DATA_OFFSET);
        iov[i].iov_len = UFS_RPMB_FRAME_SIZE - UFS_RPMB_DATA_OFFSET;
    }
    return qcrypto_hmac_bytesv(hmac, iov, count, &result, &result_len, NULL);
}

static int rpmb_commit(void *opaque, const UfsRpmbMedia *next)
{
    UfsRpmbDevice *s = opaque;

    return ufs_rpmb_file_commit(s->file, next);
}

static const UfsRpmbOps rpmb_ops = {
    .mac = rpmb_mac,
    .commit = rpmb_commit,
};

bool ufs_rpmb_migration_allowed(UfsHc *u, Error **errp)
{
    if (u->rpmb) {
        error_setg(errp, "UFS RPMB: migration and snapshots are disabled; "
                   "persistent authentication state must not be rolled back");
        return false;
    }
    return true;
}

bool ufs_rpmb_realize(UfsHc *u, Error **errp)
{
    UfsRpmbDevice *s;
    int ret;

    if (!u->params.rpmb_file) {
        return true;
    }
    if (!*u->params.rpmb_file) {
        error_setg(errp, "UFS RPMB requires a nonempty independent file path");
        return false;
    }
    if (!qcrypto_hmac_supports(QCRYPTO_HASH_ALGO_SHA256)) {
        error_setg(errp, "UFS RPMB requires a real HMAC-SHA256 crypto backend");
        return false;
    }
    s = g_new0(UfsRpmbDevice, 1);
    u->rpmb = s;
    ufs_rpmb_migration_allowed(u, &s->migration_blocker);
    if (migrate_add_blocker(&s->migration_blocker, errp) < 0) {
        ufs_rpmb_unrealize(u);
        return false;
    }
    ret = ufs_rpmb_file_open(u->params.rpmb_file, &s->file,
                            &s->media, rpmb_hash);
    if (ret) {
        error_setg_errno(errp, -ret,
                         "Cannot open independent private UFS RPMB state");
        ufs_rpmb_unrealize(u);
        return false;
    }
    ufs_rpmb_core_init(&s->core, &s->media, &rpmb_ops, s);
    return true;
}

void ufs_rpmb_unrealize(UfsHc *u)
{
    UfsRpmbDevice *s = u->rpmb;

    if (!s) {
        return;
    }
    if (s->migration_blocker) {
        migrate_del_blocker(&s->migration_blocker);
    }
    ufs_rpmb_file_close(s->file);
    ufs_rpmb_erase(s, sizeof(*s));
    g_free(s);
    u->rpmb = NULL;
}

void ufs_rpmb_reset(UfsHc *u)
{
    if (u->rpmb) {
        ufs_rpmb_core_reset(&u->rpmb->core);
    }
}

UfsReqResult ufs_rpmb_security(UfsRequest *req, uint8_t *scsi_status,
                              uint8_t *sense, uint32_t *transferred)
{
    const uint8_t *cdb = req->req_upiu.sc.cdb;
    UfsRpmbDevice *s = req->hc->rpmb;
    bool in = cdb[0] == UFS_RPMB_SECURITY_IN;
    uint32_t len = ldl_be_p(cdb + 6);
    uint32_t expected = be32_to_cpu(req->req_upiu.sc.exp_data_transfer_len);
    uint8_t direction = req->req_upiu.header.flags &
                         (UFS_UPIU_CMD_FLAGS_READ | UFS_UPIU_CMD_FLAGS_WRITE);
    uint8_t wanted_direction = in ? UFS_UPIU_CMD_FLAGS_READ :
                                    UFS_UPIU_CMD_FLAGS_WRITE;
    UfsRpmbFrame *frames;
    UfsReqResult result = UFS_REQUEST_SUCCESS;
    int ret = 0;

    *transferred = 0;
    *scsi_status = CHECK_CONDITION;
    if (!s || req->req_upiu.header.lun != UFS_UPIU_RPMB_WLUN) {
        scsi_build_sense(sense, SENSE_CODE(INVALID_OPCODE));
        return result;
    }
    /* JESD220 SECURITY PROTOCOL EC uses byte lengths, never INC_512. */
    if (cdb[1] != 0xec || lduw_be_p(cdb + 2) != 1 ||
        cdb[4] || cdb[5] || cdb[10] || cdb[11] ||
        cdb[12] || cdb[13] || cdb[14] || cdb[15] ||
        !len || len % UFS_RPMB_FRAME_SIZE ||
        len > UFS_RPMB_MAX_FRAMES * UFS_RPMB_FRAME_SIZE ||
        direction != wanted_direction ||
        expected != len) {
        scsi_build_sense(sense, SENSE_CODE(INVALID_FIELD));
        return result;
    }
    if (!ufs_fit_data_buffer(req, len)) {
        return UFS_REQUEST_MISMATCH_DATA_BUF;
    }
    frames = g_malloc0(len);
    if (in) {
        ret = ufs_rpmb_core_prepare_in(&s->core, frames,
                                      len / UFS_RPMB_FRAME_SIZE);
        if (!ret) {
            if (ufs_sg_copy_to_guest(req, 0, frames, len) != MEMTX_OK) {
                result = UFS_REQUEST_FAIL;
                goto out;
            }
            ufs_rpmb_core_complete_in(&s->core,
                                      &frames[len / UFS_RPMB_FRAME_SIZE - 1]);
        }
    } else {
        /* Snapshot every PRDT byte before authenticating or persisting. */
        if (ufs_sg_copy_from_guest(req, 0, frames, len) != MEMTX_OK) {
            result = UFS_REQUEST_FAIL;
            goto out;
        }
        if (len != UFS_RPMB_FRAME_SIZE &&
            ufs_rpmb_get16(frames[0].bytes + UFS_RPMB_TYPE_OFFSET) !=
            UFS_RPMB_WRITE_DATA) {
            ret = -EINVAL;
        } else {
            ret = ufs_rpmb_core_out(&s->core, frames,
                                   len / UFS_RPMB_FRAME_SIZE);
        }
    }
    if (ret) {
        scsi_build_sense(sense, ret == -EINVAL ? SENSE_CODE(INVALID_FIELD) :
                                               SENSE_CODE(TARGET_FAILURE));
    } else {
        *scsi_status = GOOD;
        *transferred = len;
    }
out:
    ufs_rpmb_erase(frames, len);
    g_free(frames);
    return result;
}
