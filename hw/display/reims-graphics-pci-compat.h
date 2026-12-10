/*
 * QEMU reims-graphics device: what qemu-reims-vgpu adds to QEMU's core that
 * this tree (QEMU 11.1.3, qemu-tb371fc) lacks
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * The WHPX hooks answer "not done", as a WHPX without them would: the
 * callers then leave each map and unmap to the main loop. The KVM unmap
 * ahead of a slot's delete answers the same. tb371fc runs under TCG, where
 * none of them is reached (each caller asks whpx_enabled() or
 * kvm_enabled() first).
 */
#ifndef HW_DISPLAY_REIMS_GRAPHICS_PCI_COMPAT_H
#define HW_DISPLAY_REIMS_GRAPHICS_PCI_COMPAT_H

static inline bool whpx_send_msi_direct(uint64_t address, uint32_t data)
{
    return false;
}

static inline bool whpx_map_ahead(void *host, uint64_t gpa, uint64_t size)
{
    return false;
}

static inline void whpx_unmap_ahead(uint64_t gpa, uint64_t size, void *host)
{
}

static inline bool whpx_unmap_before_del(uint64_t gpa, uint64_t size)
{
    return false;
}

static inline bool kvm_unmap_before_del(uint64_t gpa, uint64_t size)
{
    return false;
}

#endif
