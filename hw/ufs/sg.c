/*
 * QEMU UFS scatter/gather helpers
 *
 * Copyright (c) 2026 Christian Hergert
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "scsi/constants.h"
#include "system/dma.h"
#include "ufs.h"

static MemTxResult ufs_sg_copy(UfsRequest *req, uint64_t offset,
                               void *buf, size_t len, bool to_guest)
{
    QEMUSGList *sg;
    uint8_t *cursor = buf;
    uint64_t entry_offset = offset;
    size_t remaining = len;

    assert(req);
    assert(buf || !len);

    /* This form also rejects offset + len overflow. */
    if (offset > req->data_len || len > req->data_len - offset) {
        return MEMTX_DECODE_ERROR;
    }
    if (!len) {
        return MEMTX_OK;
    }

    sg = req->sg;
    if (!sg || !sg->as) {
        return MEMTX_DECODE_ERROR;
    }

    /*
     * dma_buf_read() and dma_buf_write() always start at the first SG entry.
     * The encrypted data path calls this helper once per SCSI transfer chunk,
     * so it must retain an explicit logical offset while walking the original
     * PRDT-backed list.  Using its address space preserves PCI/IOMMU routing;
     * UFS uses the same unspecified attributes as its other PCI DMA accesses.
     */
    for (int i = 0; i < sg->nsg; i++) {
        const ScatterGatherEntry *entry = &sg->sg[i];
        dma_addr_t dma_addr;
        uint64_t available;
        size_t xfer;
        MemTxResult result;

        if (entry_offset >= entry->len) {
            entry_offset -= entry->len;
            continue;
        }

        available = entry->len - entry_offset;
        xfer = MIN((uint64_t)remaining, available);
        if (entry->base > UINT64_MAX - entry_offset) {
            return MEMTX_DECODE_ERROR;
        }
        dma_addr = entry->base + entry_offset;
        if (dma_addr > UINT64_MAX - (xfer - 1)) {
            return MEMTX_DECODE_ERROR;
        }

        if (to_guest) {
            result = dma_memory_write(sg->as, dma_addr, cursor, xfer,
                                      MEMTXATTRS_UNSPECIFIED);
        } else {
            result = dma_memory_read(sg->as, dma_addr, cursor, xfer,
                                     MEMTXATTRS_UNSPECIFIED);
        }
        if (result != MEMTX_OK) {
            return result;
        }

        cursor += xfer;
        remaining -= xfer;
        if (!remaining) {
            return MEMTX_OK;
        }
        entry_offset = 0;
    }

    return MEMTX_DECODE_ERROR;
}

MemTxResult ufs_sg_copy_from_guest(UfsRequest *req, uint64_t offset,
                                   void *dst, size_t len)
{
    return ufs_sg_copy(req, offset, dst, len, false);
}

MemTxResult ufs_sg_copy_to_guest(UfsRequest *req, uint64_t offset,
                                 const void *src, size_t len)
{
    return ufs_sg_copy(req, offset, (void *)src, len, true);
}
