/*
 * Qualcomm SCM memory assignment (MP service, call ASSIGN) reference
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#ifndef HW_MISC_QCOM_SCM_MEM_ASSIGN_H
#define HW_MISC_QCOM_SCM_MEM_ASSIGN_H

#include "hw/core/sysbus.h"
#include "qom/object.h"

#define TYPE_QCOM_SCM_MEM_ASSIGN "qcom-scm-mem-assign"
OBJECT_DECLARE_SIMPLE_TYPE(QcomScmMemAssignState, QCOM_SCM_MEM_ASSIGN)

#define QCOM_SCM_MEM_ASSIGN_MAX_RANGES 1024

/* One run of pages that Linux (HLOS) does not own alone with full access. */
typedef struct QcomScmMemRange {
    uint64_t base;      /* physical address */
    uint64_t size;
    uint64_t owners;    /* bit n: VMID n */
    uint32_t hlos_perm; /* QCOM_SCM_PERM_*, 0 when HLOS is not an owner */
} QcomScmMemRange;

struct QcomScmMemAssignState {
    SysBusDevice parent_obj;

    MemoryRegion *ram;
    uint64_t ram_base;

    /* Sorted and disjoint; memory in no range belongs to HLOS. */
    uint32_t range_count;
    QcomScmMemRange ranges[QCOM_SCM_MEM_ASSIGN_MAX_RANGES];

    MemoryRegion guard;
    MemoryRegion alias[QCOM_SCM_MEM_ASSIGN_MAX_RANGES];
    uint32_t alias_count;
};

#endif
