/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef HW_UFS_RPMB_FILE_H
#define HW_UFS_RPMB_FILE_H

#include "rpmb-core.h"

typedef struct UfsRpmbFile UfsRpmbFile;
typedef int (*UfsRpmbHash)(const uint8_t *data, size_t len, uint8_t out[32]);

/* Existing invalid files are rejected; only a nonexistent path is initialized. */
int ufs_rpmb_file_open(const char *path, UfsRpmbFile **file,
                       UfsRpmbMedia *media, UfsRpmbHash hash);
int ufs_rpmb_file_commit(UfsRpmbFile *file, const UfsRpmbMedia *media);
void ufs_rpmb_file_close(UfsRpmbFile *file);

#endif
