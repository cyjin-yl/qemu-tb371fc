/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef HW_UFS_RPMB_CORE_H
#define HW_UFS_RPMB_CORE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* One independent, unprogrammed 128 KiB UFS RPMB region. */
#define UFS_RPMB_BLOCKS 512
#define UFS_RPMB_DATA_SIZE 256
#define UFS_RPMB_FRAME_SIZE 512
#define UFS_RPMB_MAX_FRAMES 64
#define UFS_RPMB_KEY_SIZE 32
#define UFS_RPMB_NONCE_SIZE 16
#define UFS_RPMB_MAC_OFFSET 196
#define UFS_RPMB_DATA_OFFSET 228
#define UFS_RPMB_NONCE_OFFSET 484
#define UFS_RPMB_COUNTER_OFFSET 500
#define UFS_RPMB_ADDRESS_OFFSET 504
#define UFS_RPMB_COUNT_OFFSET 506
#define UFS_RPMB_RESULT_OFFSET 508
#define UFS_RPMB_TYPE_OFFSET 510

enum {
    UFS_RPMB_PROGRAM_KEY = 1,
    UFS_RPMB_READ_COUNTER = 2,
    UFS_RPMB_WRITE_DATA = 3,
    UFS_RPMB_READ_DATA = 4,
    UFS_RPMB_READ_RESULT = 5,
};

enum {
    UFS_RPMB_OK = 0,
    UFS_RPMB_GENERAL_FAILURE = 1,
    UFS_RPMB_AUTH_FAILURE = 2,
    UFS_RPMB_COUNTER_FAILURE = 3,
    UFS_RPMB_ADDRESS_FAILURE = 4,
    UFS_RPMB_WRITE_FAILURE = 5,
    UFS_RPMB_READ_FAILURE = 6,
    UFS_RPMB_NO_KEY = 7,
    UFS_RPMB_COUNTER_EXPIRED = 0x80,
};

typedef struct UfsRpmbFrame {
    uint8_t bytes[UFS_RPMB_FRAME_SIZE];
} UfsRpmbFrame;

typedef struct UfsRpmbMedia {
    uint8_t key[UFS_RPMB_KEY_SIZE];
    uint8_t data[UFS_RPMB_BLOCKS * UFS_RPMB_DATA_SIZE];
    uint32_t counter;
    bool programmed;
} UfsRpmbMedia;

typedef struct UfsRpmbOps {
    /* Both callbacks return zero only after the actual operation succeeds. */
    int (*mac)(void *opaque, const uint8_t key[UFS_RPMB_KEY_SIZE],
               const UfsRpmbFrame *frames, size_t count, uint8_t out[32]);
    int (*commit)(void *opaque, const UfsRpmbMedia *next);
} UfsRpmbOps;

typedef struct UfsRpmbCore {
    UfsRpmbMedia *media;
    const UfsRpmbOps *ops;
    void *opaque;
    UfsRpmbFrame result;
    bool result_valid;
    bool read_pending;
    /* An uncertain persistence failure cannot be cleared by guest reset. */
    bool failed;
} UfsRpmbCore;

static inline uint16_t ufs_rpmb_get16(const uint8_t *p)
{
    return ((uint16_t)p[0] << 8) | p[1];
}

static inline uint32_t ufs_rpmb_get32(const uint8_t *p)
{
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) |
           ((uint32_t)p[2] << 8) | p[3];
}

static inline void ufs_rpmb_put16(uint8_t *p, uint16_t n)
{
    p[0] = n >> 8;
    p[1] = n;
}

static inline void ufs_rpmb_put32(uint8_t *p, uint32_t n)
{
    p[0] = n >> 24;
    p[1] = n >> 16;
    p[2] = n >> 8;
    p[3] = n;
}

/* Do not leave programmed keys or temporary request copies in freed memory. */
static inline void ufs_rpmb_erase(void *p, size_t n)
{
    volatile uint8_t *v = p;

    while (n--) {
        *v++ = 0;
    }
}

void ufs_rpmb_core_init(UfsRpmbCore *s, UfsRpmbMedia *media,
                        const UfsRpmbOps *ops, void *opaque);
void ufs_rpmb_core_reset(UfsRpmbCore *s);
int ufs_rpmb_core_out(UfsRpmbCore *s, const UfsRpmbFrame *frames, size_t count);
/* Prepare is non-consuming: failed guest DMA must retain the pending reply. */
int ufs_rpmb_core_prepare_in(UfsRpmbCore *s, UfsRpmbFrame *frames, size_t count);
void ufs_rpmb_core_complete_in(UfsRpmbCore *s, const UfsRpmbFrame *last);

#endif
