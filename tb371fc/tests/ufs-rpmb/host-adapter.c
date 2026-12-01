/*
 * Standalone adapter for the production frame engine and file backend.
 * OpenSSL is an independent provider for this host test, not a QEMU shortcut.
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#include <errno.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <openssl/evp.h>
#include <openssl/hmac.h>
#include "rpmb-core.h"
#include "rpmb-file.h"

typedef struct TestDevice {
    UfsRpmbCore core;
    UfsRpmbMedia media;
    UfsRpmbFile *file;
} TestDevice;

static int open_error;
static int fail_fsync_countdown;
static int fail_rename;
int __real_fsync(int fd);
int __real_renameat(int olddir, const char *oldname,
                    int newdir, const char *newname);

int __wrap_fsync(int fd)
{
    if (fail_fsync_countdown && !--fail_fsync_countdown) {
        errno = EIO;
        return -1;
    }
    return __real_fsync(fd);
}

int __wrap_renameat(int olddir, const char *oldname,
                    int newdir, const char *newname)
{
    if (fail_rename) {
        fail_rename = 0;
        errno = EIO;
        return -1;
    }
    return __real_renameat(olddir, oldname, newdir, newname);
}

static int test_hash(const uint8_t *data, size_t len, uint8_t out[32])
{
    unsigned size = 32;

    return EVP_Digest(data, len, out, &size, EVP_sha256(), NULL) == 1 &&
           size == 32 ? 0 : -EIO;
}

static int test_mac(void *opaque, const uint8_t key[32],
                    const UfsRpmbFrame *frames, size_t count, uint8_t out[32])
{
    size_t size = count * (512 - 228);
    uint8_t *message = malloc(size);
    unsigned result_size = 32;
    int ret;

    (void)opaque;
    if (!message) {
        return -ENOMEM;
    }
    for (size_t i = 0; i < count; i++) {
        memcpy(message + i * 284, frames[i].bytes + 228, 284);
    }
    ret = HMAC(EVP_sha256(), key, 32, message, size, out, &result_size) &&
          result_size == 32 ? 0 : -EIO;
    ufs_rpmb_erase(message, size);
    free(message);
    return ret;
}

static int test_commit(void *opaque, const UfsRpmbMedia *media)
{
    TestDevice *s = opaque;

    return ufs_rpmb_file_commit(s->file, media);
}

static const UfsRpmbOps ops = {
    .mac = test_mac,
    .commit = test_commit,
};

void *rpmb_test_open(const char *path)
{
    TestDevice *s = calloc(1, sizeof(*s));

    if (!s) {
        open_error = -ENOMEM;
        return NULL;
    }
    open_error = ufs_rpmb_file_open(path, &s->file, &s->media, test_hash);
    if (open_error) {
        ufs_rpmb_erase(s, sizeof(*s));
        free(s);
        return NULL;
    }
    ufs_rpmb_core_init(&s->core, &s->media, &ops, s);
    return s;
}

int rpmb_test_error(void)
{
    return open_error;
}

void rpmb_test_close(void *opaque)
{
    TestDevice *s = opaque;

    ufs_rpmb_file_close(s->file);
    ufs_rpmb_erase(s, sizeof(*s));
    free(s);
}

int rpmb_test_out(void *opaque, const UfsRpmbFrame *frames, size_t count)
{
    TestDevice *s = opaque;

    return ufs_rpmb_core_out(&s->core, frames, count);
}

int rpmb_test_in(void *opaque, UfsRpmbFrame *frames, size_t count, int consume)
{
    TestDevice *s = opaque;
    int ret = ufs_rpmb_core_prepare_in(&s->core, frames, count);

    if (!ret && consume) {
        ufs_rpmb_core_complete_in(&s->core, &frames[count - 1]);
    }
    return ret;
}

void rpmb_test_reset(void *opaque)
{
    TestDevice *s = opaque;

    ufs_rpmb_core_reset(&s->core);
}

void rpmb_test_fail_fsync(int nth)
{
    fail_fsync_countdown = nth;
}

void rpmb_test_fail_rename(void)
{
    fail_rename = 1;
}
