/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Test-only C ABI for the unchanged, pinned UniXNU NativeAdrenoIrq.
 * All device accesses go through the supplied callbacks. This object owns no
 * register image and implements no interrupt decode, acknowledgement or mask.
 */
#include "NativeAdrenoIrq.h"
#include <new>

extern "C" {
typedef int (*Read32)(void *, uint32_t, uint32_t *);
typedef int (*Write32)(void *, uint32_t, uint32_t);
typedef int (*Barrier)(void *);

void *tb371fc_irq_create(Read32 read, Write32 write, Barrier barrier,
                        void *cookie, uint32_t *status)
{
    if (!status) {
        return nullptr;
    }
    *status = static_cast<uint32_t>(kIOReturnBadArgument);
    if (!read || !write || !barrier) {
        return nullptr;
    }
    auto *irq = new (std::nothrow) NativeAdrenoIrq();
    if (!irq) {
        *status = static_cast<uint32_t>(kIOReturnNoResources);
        return nullptr;
    }
    NativeAdrenoRingIo io{};
    io.cookie = cookie;
    io.read32 = read;
    io.write32 = write;
    io.barrier = barrier;
    IOReturn result = irq->setGeneration(6);
    if (result == kIOReturnSuccess) {
        result = irq->attach(&io);
    }
    *status = static_cast<uint32_t>(result);
    if (result != kIOReturnSuccess) {
        delete irq;
        return nullptr;
    }
    return irq;
}

uint32_t tb371fc_irq_program_mask(void *opaque, uint32_t *programmed)
{
    if (!opaque || !programmed) {
        return static_cast<uint32_t>(kIOReturnBadArgument);
    }
    return static_cast<uint32_t>(
        static_cast<NativeAdrenoIrq *>(opaque)->programMask(programmed));
}

uint32_t tb371fc_irq_handle(void *opaque, uint32_t *words, size_t count)
{
    if (!opaque || !words || count != 5) {
        return static_cast<uint32_t>(kIOReturnBadArgument);
    }
    NativeAdrenoIrqResult decoded{};
    const IOReturn result =
        static_cast<NativeAdrenoIrq *>(opaque)->handle(&decoded);
    words[0] = decoded.flags;
    words[1] = decoded.status;
    words[2] = decoded.unknown;
    words[3] = decoded.cp_status;
    words[4] = decoded.protect_status;
    return static_cast<uint32_t>(result);
}

void tb371fc_irq_destroy(void *opaque)
{
    delete static_cast<NativeAdrenoIrq *>(opaque);
}
}
