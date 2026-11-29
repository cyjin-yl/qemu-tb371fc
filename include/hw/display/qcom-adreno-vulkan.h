/* SPDX-License-Identifier: MIT */
#ifndef HW_QCOM_ADRENO_VULKAN_H
#define HW_QCOM_ADRENO_VULKAN_H

#include "hw/display/qcom-adreno-sp.h"

typedef struct AdrenoVulkanClient {
    int fd;
    const char *socket_path; /* Caller-owned, stable device configuration. */
    uint32_t next_id, vendor_id, device_id, device_type;
    int32_t vk_result;
    uint64_t blocks, instructions, memory_instructions, failures;
    char error[256];
} AdrenoVulkanClient;

void adreno_vulkan_client_init(AdrenoVulkanClient *client, const char *socket_path);
void adreno_vulkan_client_close(AdrenoVulkanClient *client);
bool adreno_vulkan_client_probe(AdrenoVulkanClient *client);

/*
 * Hybrid native execution: integer ALU prefixes run on the selected physical
 * Vulkan device. Memory and control instructions retain the existing IR3/SMMU
 * semantics, including failed-store prefixes. No unsupported ALU runs on the
 * CPU. One invocation per workgroup is supported; other configurations fail.
 *
 * A transport/device error commits no unconfirmed block registers. Supported
 * prefixes preceding a bad instruction are committed before that exact fault.
 * This does not establish Android display support or faster execution.
 */
AdrenoSPStatus adreno_vulkan_execute_group(
    AdrenoVulkanClient *client, const AdrenoSPConfig *config,
    AdrenoSPGroupStorage *storage, const uint8_t *shader,
    uint64_t *budget, AdrenoSPResult *result);

#endif
