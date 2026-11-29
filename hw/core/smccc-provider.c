/*
 * Optional board-owned SMCCC service interface.
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#include "qemu/osdep.h"
#include "hw/core/smccc-provider.h"
#include "qemu/module.h"

static const TypeInfo smccc_provider_info = {
    .name = TYPE_SMCCC_PROVIDER,
    .parent = TYPE_INTERFACE,
    .class_size = sizeof(SmcccProviderClass),
};

static void smccc_provider_register_types(void)
{
    type_register_static(&smccc_provider_info);
}

type_init(smccc_provider_register_types)
