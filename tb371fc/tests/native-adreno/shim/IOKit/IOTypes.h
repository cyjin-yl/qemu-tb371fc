/* SPDX-License-Identifier: GPL-2.0-or-later */
/* The IOKit types NativeAdreno's ring and CP init use, for a host build only. */
#ifndef NATIVE_ADRENO_HOST_IOTYPES_H
#define NATIVE_ADRENO_HOST_IOTYPES_H
#include <stdint.h>
typedef int IOReturn;
enum {
    kIOReturnSuccess = 0, kIOReturnError = 0x2bc, kIOReturnNoResources = 0x2be,
    kIOReturnBadArgument = 0x2c2, kIOReturnUnsupported = 0x2c7,
    kIOReturnIOError = 0x2ca, kIOReturnBusy = 0x2d5, kIOReturnTimeout = 0x2d6,
    kIOReturnNotReady = 0x2d8,
};
#endif
