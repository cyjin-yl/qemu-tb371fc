/*
 * TB371FC explicit EL3 bring-up support.
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#ifndef HW_ARM_TB371FC_SECURE_BOOT_H
#define HW_ARM_TB371FC_SECURE_BOOT_H

#include "qemu/units.h"
#include "system/memory.h"
#include "hw/core/boards.h"

#define TB371FC_SECURE_MAX_REGIONS 16
#define TB371FC_SECURE_MAX_PHDRS 128
#define TB371FC_SECURE_MAX_BYTES (64 * MiB)

typedef struct TB371FCSecureRegion {
    uint64_t base;
    uint64_t size;
    MemoryRegion ram;
} TB371FCSecureRegion;

typedef struct TB371FCSecureBoot {
    bool enabled;
    bool release_all;
    char *regions;
    char *sha256;
    char *reset_x0;
    char *reset_x1;
    uint64_t x0;
    uint64_t x1;
    uint64_t entry;
    unsigned count;
    TB371FCSecureRegion region[TB371FC_SECURE_MAX_REGIONS];
    MemoryRegion memory;
    AddressSpace as;
    Error *migration_blocker;
} TB371FCSecureBoot;

/*
 * Regions are explicit diagnostic inputs, not a production SM8250 XPU map.
 * All must be disjoint from the complete nonsecure board address space.
 */
bool tb371fc_secure_prepare(TB371FCSecureBoot *s, Object *owner,
                            MemoryRegion *sysmem, MachineState *ms,
                            Error **errp);
bool tb371fc_secure_load(TB371FCSecureBoot *s, Object *owner,
                         MemoryRegion *sysmem, const char *filename,
                         Error **errp);
void tb371fc_secure_finalize(TB371FCSecureBoot *s);

#endif
