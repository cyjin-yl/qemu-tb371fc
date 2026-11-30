/* SPDX-License-Identifier: MIT */
#ifndef HW_QCOM_ADRENO_VULKAN_PROTOCOL_H
#define HW_QCOM_ADRENO_VULKAN_PROTOCOL_H

#include <stddef.h>
#include <stdint.h>

/*
 * Private, bounded Unix-stream protocol. All integers are little endian.
 * No host pointers, filenames, guest DMA authority, or SPIR-V supplied by a
 * guest cross this interface. The worker translates the supplied IR3 itself.
 */
#define ADRENO_VK_MAGIC UINT32_C(0x56335249)
#define ADRENO_VK_VERSION 1
#define ADRENO_VK_REQUEST_WORDS 12
#define ADRENO_VK_RESPONSE_WORDS 16
#define ADRENO_VK_GPRS 192
#define ADRENO_VK_GPR_MASK_WORDS 6
#define ADRENO_VK_SHARED 32
#define ADRENO_VK_STATE_WORDS (ADRENO_VK_GPRS + ADRENO_VK_SHARED)
#define ADRENO_VK_MAX_CONSTANTS 2048
#define ADRENO_VK_MAX_INSTRUCTIONS 256
#define ADRENO_VK_MAX_MESSAGE 256

enum AdrenoVkRequestWord {
    AVQ_MAGIC, AVQ_VERSION, AVQ_ID, AVQ_INSTRUCTIONS, AVQ_CONSTANTS,
    AVQ_SHARED, AVQ_FLAGS, AVQ_BODY_BYTES, AVQ_RESERVED0, AVQ_RESERVED1,
    AVQ_RESERVED2, AVQ_RESERVED3,
};

/*
 * Body: 192 full GPRs, 32 shared input slots, constants, then IR3 uint64 words.
 * Zero instructions is a capability probe, not a successful shader dispatch.
 */
enum AdrenoVkResponseWord {
    AVR_MAGIC, AVR_VERSION, AVR_ID, AVR_BACKEND_STATUS, AVR_ACCEPTED,
    AVR_IR3_STATUS, AVR_FAULT_INDEX, AVR_VENDOR, AVR_DEVICE, AVR_DEVICE_TYPE,
    AVR_VK_RESULT, AVR_GPRS, AVR_MESSAGE_BYTES, AVR_SPIRV_WORDS,
    AVR_GPR_MASK_WORDS, AVR_RESERVED1,
};

enum AdrenoVkBackendStatus {
    ADRENO_VK_OK,
    ADRENO_VK_PROTOCOL_ERROR,
    ADRENO_VK_RESOURCE_ERROR,
    ADRENO_VK_DEVICE_ERROR,
};

static inline uint32_t adreno_vk_get32(const void *input)
{
    const uint8_t *p = input;
    return (uint32_t)p[0] | (uint32_t)p[1] << 8 |
           (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

static inline void adreno_vk_put32(void *output, uint32_t value)
{
    uint8_t *p = output;
    p[0] = value;
    p[1] = value >> 8;
    p[2] = value >> 16;
    p[3] = value >> 24;
}

static inline uint64_t adreno_vk_get64(const void *input)
{
    const uint8_t *p = input;
    return adreno_vk_get32(p) | (uint64_t)adreno_vk_get32(p + 4) << 32;
}

#endif
