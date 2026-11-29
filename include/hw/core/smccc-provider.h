/*
 * Optional board-owned SMCCC service dispatch.
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#ifndef HW_CORE_SMCCC_PROVIDER_H
#define HW_CORE_SMCCC_PROVIDER_H

#include "qom/object.h"

#define TYPE_SMCCC_PROVIDER "smccc-provider"
#define SMCCC_PROVIDER_LINK "smccc-provider"

typedef struct SmcccProviderClass SmcccProviderClass;
DECLARE_CLASS_CHECKERS(SmcccProviderClass, SMCCC_PROVIDER,
                       TYPE_SMCCC_PROVIDER)

struct SmcccProviderClass {
    InterfaceClass parent_class;

    /*
     * Called under the BQL for an otherwise unhandled SMC. The provider must
     * validate the complete function ID and argument contract. Return false
     * without modifying registers for an unsupported call. Only x0..x3/r0..r3
     * are returned; args[4..7] are inputs. No implicit service is installed.
     */
    bool (*call)(Object *provider, uint64_t args[8], bool aarch64);
};

#endif
