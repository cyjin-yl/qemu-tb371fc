/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef HW_UFS_RPMB_NATIVE_H
#define HW_UFS_RPMB_NATIVE_H

#include "ufs.h"
#include "rpmb-core.h"

#define UFS_RPMB_SECURITY_IN 0xa2
#define UFS_RPMB_SECURITY_OUT 0xb5

bool ufs_rpmb_realize(UfsHc *u, Error **errp);
void ufs_rpmb_unrealize(UfsHc *u);
void ufs_rpmb_reset(UfsHc *u);
bool ufs_rpmb_migration_allowed(UfsHc *u, Error **errp);
UfsReqResult ufs_rpmb_security(UfsRequest *req, uint8_t *scsi_status,
                              uint8_t *sense, uint32_t *transferred);

#endif
