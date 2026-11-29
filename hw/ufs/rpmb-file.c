/*
 * Independent durable RPMB media; never a regular UFS logical-unit backend.
 * The file contains a secret. Do not expose its payload in logs or VMState.
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#ifndef UFS_RPMB_STANDALONE
#include "qemu/osdep.h"
#else
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <fcntl.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>
#endif
#include "rpmb-file.h"

#if defined(CONFIG_POSIX) || defined(UFS_RPMB_STANDALONE)
#include <sys/file.h>

#define RPMB_HEADER_SIZE 128
#define RPMB_FILE_SIZE (RPMB_HEADER_SIZE + UFS_RPMB_BLOCKS * UFS_RPMB_DATA_SIZE)
#define RPMB_DIGEST_OFFSET 64

struct UfsRpmbFile {
    int dir_fd;
    int lock_fd;
    char *name;
    UfsRpmbHash hash;
    bool exists;
    bool failed;
    uint8_t digest[32];
    uint64_t temp_sequence;
};

static int exact_read(int fd, uint8_t *data, size_t len)
{
    while (len) {
        ssize_t n = read(fd, data, len);

        if (n < 0 && errno == EINTR) {
            continue;
        }
        if (n <= 0) {
            return n ? -errno : -EIO;
        }
        data += n;
        len -= n;
    }
    return 0;
}

static int exact_write(int fd, const uint8_t *data, size_t len)
{
    while (len) {
        ssize_t n = write(fd, data, len);

        if (n < 0 && errno == EINTR) {
            continue;
        }
        if (n <= 0) {
            return n ? -errno : -EIO;
        }
        data += n;
        len -= n;
    }
    return 0;
}

static bool all_zero(const uint8_t *p, size_t len)
{
    uint8_t value = 0;

    for (size_t i = 0; i < len; i++) {
        value |= p[i];
    }
    return !value;
}

static int private_regular(int fd)
{
    struct stat st;

    if (fstat(fd, &st) < 0) {
        return -errno;
    }
    if (!S_ISREG(st.st_mode) || st.st_nlink != 1 ||
        st.st_uid != geteuid() || (st.st_mode & 0777) != 0600) {
        return -EACCES;
    }
    return 0;
}

static int read_image(UfsRpmbFile *s, uint8_t *image)
{
    struct stat st;
    uint8_t expected[32], actual[32];
    int ret, fd;

    fd = openat(s->dir_fd, s->name, O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0) {
        return -errno;
    }
    ret = private_regular(fd);
    if (!ret && fstat(fd, &st) < 0) {
        ret = -errno;
    }
    if (!ret && st.st_size != RPMB_FILE_SIZE) {
        ret = -EILSEQ;
    }
    if (!ret) {
        ret = exact_read(fd, image, RPMB_FILE_SIZE);
    }
    close(fd);
    if (ret) {
        return ret;
    }
    if (memcmp(image, "QURPMB1\0", 8) ||
        ufs_rpmb_get32(image + 8) != 1 ||
        ufs_rpmb_get32(image + 12) != RPMB_HEADER_SIZE ||
        ufs_rpmb_get32(image + 16) != UFS_RPMB_BLOCKS ||
        ufs_rpmb_get32(image + 24) > 1 ||
        !all_zero(image + 28, 4) || !all_zero(image + 96, 32)) {
        return -EILSEQ;
    }
    memcpy(expected, image + RPMB_DIGEST_OFFSET, sizeof(expected));
    memset(image + RPMB_DIGEST_OFFSET, 0, sizeof(expected));
    ret = s->hash(image, RPMB_FILE_SIZE, actual);
    memcpy(image + RPMB_DIGEST_OFFSET, expected, sizeof(expected));
    if (ret || memcmp(actual, expected, sizeof(expected))) {
        ret = -EILSEQ;
    }
    if (!ret && !ufs_rpmb_get32(image + 24) &&
        (ufs_rpmb_get32(image + 20) || !all_zero(image + 32, 32) ||
         !all_zero(image + RPMB_HEADER_SIZE,
                   RPMB_FILE_SIZE - RPMB_HEADER_SIZE))) {
        ret = -EILSEQ;
    }
    ufs_rpmb_erase(actual, sizeof(actual));
    ufs_rpmb_erase(expected, sizeof(expected));
    return ret;
}

int ufs_rpmb_file_commit(UfsRpmbFile *s, const UfsRpmbMedia *media)
{
    uint8_t *image;
    char *temp;
    size_t temp_len;
    int fd = -1, ret = 0;
    bool temp_exists = false;
    struct stat st;

    if (s->failed) {
        return -EIO;
    }
    image = calloc(1, RPMB_FILE_SIZE);
    temp_len = strlen(s->name) + 80;
    temp = malloc(temp_len);
    if (!image || !temp) {
        ret = -ENOMEM;
        goto out;
    }

    /* Refuse external replacement/corruption rather than overwrite it. */
    if (s->exists) {
        ret = read_image(s, image);
        if (!ret && memcmp(image + RPMB_DIGEST_OFFSET, s->digest, 32)) {
            ret = -ESTALE;
        }
        if (ret) {
            goto out;
        }
        memset(image, 0, RPMB_FILE_SIZE);
    } else if (fstatat(s->dir_fd, s->name, &st, AT_SYMLINK_NOFOLLOW) == 0) {
        ret = -EEXIST;
        goto out;
    } else if (errno != ENOENT) {
        ret = -errno;
        goto out;
    }

    memcpy(image, "QURPMB1\0", 8);
    ufs_rpmb_put32(image + 8, 1);
    ufs_rpmb_put32(image + 12, RPMB_HEADER_SIZE);
    ufs_rpmb_put32(image + 16, UFS_RPMB_BLOCKS);
    ufs_rpmb_put32(image + 20, media->counter);
    ufs_rpmb_put32(image + 24, media->programmed);
    memcpy(image + 32, media->key, 32);
    memcpy(image + RPMB_HEADER_SIZE, media->data, sizeof(media->data));
    ret = s->hash(image, RPMB_FILE_SIZE, image + RPMB_DIGEST_OFFSET);
    if (ret) {
        goto out;
    }
    for (unsigned attempt = 0; attempt < 100; attempt++) {
        snprintf(temp, temp_len, ".%s.rpmb-%ld-%llu.tmp", s->name,
                 (long)getpid(), (unsigned long long)++s->temp_sequence);
        fd = openat(s->dir_fd, temp,
                    O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC | O_NOFOLLOW, 0600);
        if (fd >= 0 || errno != EEXIST) {
            break;
        }
    }
    if (fd < 0) {
        ret = -errno;
        goto out;
    }
    temp_exists = true;
    ret = exact_write(fd, image, RPMB_FILE_SIZE);
    if (!ret && fsync(fd) < 0) {
        ret = -errno;
    }
    if (close(fd) < 0 && !ret) {
        ret = -errno;
    }
    fd = -1;
    if (ret) {
        goto out;
    }
    if (s->exists) {
        if (renameat(s->dir_fd, temp, s->dir_fd, s->name) < 0) {
            ret = -errno;
            goto out;
        }
        temp_exists = false;
    } else {
        /* linkat supplies exclusive creation, unlike overwriting renameat. */
        if (linkat(s->dir_fd, temp, s->dir_fd, s->name, 0) < 0) {
            ret = -errno;
            goto out;
        }
        if (unlinkat(s->dir_fd, temp, 0) < 0) {
            ret = -errno;
            goto out;
        }
        temp_exists = false;
    }
    if (fsync(s->dir_fd) < 0) {
        /* File may already contain the new counter. Stop until reopen. */
        ret = -errno;
        goto out;
    }
    memcpy(s->digest, image + RPMB_DIGEST_OFFSET, sizeof(s->digest));
    s->exists = true;
out:
    if (fd >= 0) {
        close(fd);
    }
    if (temp_exists) {
        unlinkat(s->dir_fd, temp, 0);
    }
    if (ret) {
        s->failed = true;
    }
    if (image) {
        ufs_rpmb_erase(image, RPMB_FILE_SIZE);
    }
    free(image);
    free(temp);
    return ret;
}

int ufs_rpmb_file_open(const char *path, UfsRpmbFile **file,
                       UfsRpmbMedia *media, UfsRpmbHash hash)
{
    UfsRpmbFile *s = NULL;
    uint8_t *image = NULL;
    char *dir = NULL, *lock_name = NULL;
    const char *slash, *name;
    struct stat st;
    int ret = -ENOMEM;

    *file = NULL;
    slash = strrchr(path, '/');
    name = slash ? slash + 1 : path;
    if (!*name || !strcmp(name, ".") || !strcmp(name, "..")) {
        return -EINVAL;
    }
    s = calloc(1, sizeof(*s));
    if (!s) {
        return -ENOMEM;
    }
    s->dir_fd = s->lock_fd = -1;
    s->hash = hash;
    s->name = strdup(name);
    dir = slash ? strndup(path, slash == path ? 1 : slash - path) : strdup(".");
    lock_name = malloc(strlen(name) + 16);
    image = malloc(RPMB_FILE_SIZE);
    if (!s->name || !dir || !lock_name || !image) {
        goto out;
    }
    snprintf(lock_name, strlen(name) + 16, "%s.rpmb-lock", name);
    s->dir_fd = open(dir, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (s->dir_fd < 0 || fstat(s->dir_fd, &st) < 0) {
        ret = -errno;
        goto out;
    }
    /* Atomic replace must take place in a directory owned by this process. */
    if (st.st_uid != geteuid() || (st.st_mode & 0022)) {
        ret = -EACCES;
        goto out;
    }
    s->lock_fd = openat(s->dir_fd, lock_name,
                        O_RDWR | O_CREAT | O_CLOEXEC | O_NOFOLLOW, 0600);
    if (s->lock_fd < 0) {
        ret = -errno;
        goto out;
    }
    ret = private_regular(s->lock_fd);
    if (ret) {
        goto out;
    }
    if (flock(s->lock_fd, LOCK_EX | LOCK_NB) < 0) {
        ret = -errno;
        goto out;
    }
    ret = read_image(s, image);
    if (ret == -ENOENT) {
        memset(media, 0, sizeof(*media));
        ret = ufs_rpmb_file_commit(s, media);
    } else if (!ret) {
        memset(media, 0, sizeof(*media));
        memcpy(media->key, image + 32, sizeof(media->key));
        memcpy(media->data, image + RPMB_HEADER_SIZE, sizeof(media->data));
        media->counter = ufs_rpmb_get32(image + 20);
        media->programmed = ufs_rpmb_get32(image + 24);
        memcpy(s->digest, image + RPMB_DIGEST_OFFSET, sizeof(s->digest));
        s->exists = true;
    }
    if (!ret) {
        *file = s;
        s = NULL;
    }
out:
    if (image) {
        ufs_rpmb_erase(image, RPMB_FILE_SIZE);
    }
    free(image);
    free(dir);
    free(lock_name);
    ufs_rpmb_file_close(s);
    return ret;
}

void ufs_rpmb_file_close(UfsRpmbFile *s)
{
    if (!s) {
        return;
    }
    if (s->lock_fd >= 0) {
        close(s->lock_fd);
    }
    if (s->dir_fd >= 0) {
        close(s->dir_fd);
    }
    free(s->name);
    ufs_rpmb_erase(s, sizeof(*s));
    free(s);
}

#else

int ufs_rpmb_file_open(const char *path, UfsRpmbFile **file,
                       UfsRpmbMedia *media, UfsRpmbHash hash)
{
    *file = NULL;
    return -ENOTSUP;
}

int ufs_rpmb_file_commit(UfsRpmbFile *file, const UfsRpmbMedia *media)
{
    return -ENOTSUP;
}

void ufs_rpmb_file_close(UfsRpmbFile *file)
{
}

#endif
