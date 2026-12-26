/*
 * SPDX-License-Identifier: GPL-2.0-or-later
 * Functional AArch64 stage-1 subset of the Arm SMMUv2 architecture.
 */
#ifndef HW_ARM_ARM_SMMUV2_H
#define HW_ARM_ARM_SMMUV2_H

#include "hw/core/sysbus.h"
#include "system/memory.h"

#define TYPE_ARM_SMMUV2 "arm-smmuv2"
OBJECT_DECLARE_SIMPLE_TYPE(ArmSMMUv2State, ARM_SMMUV2)

/*
 * Call after realize. Each SID obtains its own translating DMA address space.
 * MMIO 0: architectural registers. IRQ 0: global fault, 1: configuration fault,
 * IRQ 2+n: context-bank n. Properties: mmio-size, num-context-banks, num-smrs,
 * memory (MemoryRegion link, defaults to system memory).
 * Optional boot-stream-id/mask/index and boot-context-bank properties bind a
 * firmware initial-state reference. ID UINT32_MAX disables it by default.
 * When enabled, reset seeds one TRANS stream to an AArch64 stage-1 context
 * with SCTLR.M clear. Ordinary guest register changes remain authoritative.
 */
AddressSpace *arm_smmuv2_get_dma_as(DeviceState *dev, uint16_t sid);
MemoryRegion *arm_smmuv2_get_dma_mr(DeviceState *dev, uint16_t sid);

/*
 * Pure register-state query, with no walk/fault/IRQ/TLB side effects.
 * Require a unique TRANS stream and SCTLR.M before synchronous reference DMA.
 * This is not a permission check or a DMA substitute; use the ordinary SID
 * AddressSpace afterwards. The caller holds its normal BQL across both.
 */
bool arm_smmuv2_dma_translation_enabled(DeviceState *dev, uint16_t sid);

/*
 * Probe one aligned 4 KiB DMA page with ordinary SID and permission checks,
 * without issuing a transaction, latching faults or touching MMIO. The caller
 * keeps the BQL held through its workers' join and use of the returned RAM.
 * tables[0..3] records the RAM page for each level consulted (NULL if absent).
 * Reject any write set that aliases these pages before committing it.
 * Pair each successful write probe with arm_smmuv2_release_ram().
 */
uint8_t *arm_smmuv2_probe_ram(DeviceState *dev, uint16_t sid, hwaddr page,
                              bool write, MemTxAttrs attrs,
                              const uint8_t *tables[4]);

void arm_smmuv2_release_ram(DeviceState *dev, uint8_t *host, bool committed);

/*
 * Optional board companion, not architectural state. The blocker is called
 * under the SMMU lock and must not call back into the SMMU. Notify permission
 * changes after updating its state to invalidate real external IOMMU caches.
 * The companion owns and migrates its state; a missing companion cannot be
 * substituted during migration. Attach/detach only with the machine stopped.
 */
typedef bool (*ArmSMMUv2StreamBlocked)(void *opaque, uint16_t sid);
bool arm_smmuv2_set_stream_blocker(DeviceState *dev,
                                  ArmSMMUv2StreamBlocked blocked,
                                  void *opaque, Error **errp);
void arm_smmuv2_stream_permissions_changed(DeviceState *dev);

/*
 * Nonsecure privileged debug request. Shares ordinary SID matching,
 * translation, permissions and fault/IRQ side effects. Only the external
 * halt filter is bypassed, so a halted TBU can perform an ECATS request.
 * This does not replace architectural context-bank ATS operations.
 */
IOMMUTLBEntry arm_smmuv2_debug_translate_entry(DeviceState *dev, uint16_t sid,
                                              hwaddr addr, bool write);

/*
 * Opt-in reference debug adapter. Each bit gates one 0x400-SID group for
 * ordinary emulated DMA; a gated access fails rather than being queued.
 * The caller owns and migrates the gate mask, and must restore it before CPUs
 * resume. Queries bypass this debug gate but require an enabled TRANS context
 * and a real page-table translation: architectural bypass is not a success.
 */
void arm_smmuv2_set_debug_halt_groups(DeviceState *dev, uint32_t groups);
bool arm_smmuv2_debug_translate(DeviceState *dev, uint16_t sid, uint64_t va,
                                IOMMUAccessFlags access, MemTxAttrs attrs,
                                uint64_t *pa);

#endif
