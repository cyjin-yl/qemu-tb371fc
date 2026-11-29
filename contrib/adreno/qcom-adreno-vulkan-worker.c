/* SPDX-License-Identifier: MIT */
/*
 * Bounded physical-GPU executor for native A650 integer IR3 prefixes.
 * Build in the development container; deploy only the resulting artifact.
 * This worker has no guest-memory mapping or authority to generate fences.
 */
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif
#include "hw/display/qcom-adreno-ir3-spirv.h"
#include "hw/display/qcom-adreno-vulkan-protocol.h"

#include <vulkan/vulkan.h>

#include <errno.h>
#include <signal.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>

typedef struct Worker {
    VkInstance instance;
    VkPhysicalDevice physical;
    VkPhysicalDeviceProperties properties;
    VkPhysicalDeviceMemoryProperties memory;
    VkDevice device;
    VkQueue queue;
    uint32_t family;
    uint64_t blocks, instructions;
} Worker;

static volatile sig_atomic_t stopping;

static void stop_worker(int signal_number)
{
    (void)signal_number;
    stopping = 1;
}

static bool io_all(int fd, void *data, size_t length, bool write_data)
{
    uint8_t *p = data;
    while (length) {
        ssize_t n = write_data ? send(fd, p, length, MSG_NOSIGNAL) :
                                 recv(fd, p, length, 0);
        if (n < 0 && errno == EINTR && !stopping) {
            continue;
        }
        if (n <= 0) {
            return false;
        }
        p += n;
        length -= n;
    }
    return true;
}

static bool initialize(Worker *w, uint32_t vendor, uint32_t device_id)
{
    VkApplicationInfo application = {
        .sType = VK_STRUCTURE_TYPE_APPLICATION_INFO,
        .pApplicationName = "native-adreno-ir3-worker",
        .applicationVersion = 1,
        .apiVersion = VK_API_VERSION_1_1,
    };
    VkInstanceCreateInfo instance_info = {
        .sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO,
        .pApplicationInfo = &application,
    };
    VkResult status = vkCreateInstance(&instance_info, NULL, &w->instance);
    if (status != VK_SUCCESS) {
        fprintf(stderr, "vkCreateInstance: %d\n", status);
        return false;
    }
    uint32_t count = 0;
    status = vkEnumeratePhysicalDevices(w->instance, &count, NULL);
    if (status != VK_SUCCESS || !count || count > 64) {
        fprintf(stderr, "vkEnumeratePhysicalDevices: %d, count %u\n", status, count);
        return false;
    }
    VkPhysicalDevice devices[64];
    status = vkEnumeratePhysicalDevices(w->instance, &count, devices);
    if (status != VK_SUCCESS) {
        return false;
    }
    for (uint32_t i = 0; i < count; i++) {
        VkPhysicalDeviceProperties p;
        vkGetPhysicalDeviceProperties(devices[i], &p);
        if (p.vendorID == vendor && p.deviceID == device_id &&
            (p.deviceType == VK_PHYSICAL_DEVICE_TYPE_DISCRETE_GPU ||
             p.deviceType == VK_PHYSICAL_DEVICE_TYPE_INTEGRATED_GPU) &&
            p.apiVersion >= VK_API_VERSION_1_1) {
            w->physical = devices[i];
            w->properties = p;
            break;
        }
    }
    if (!w->physical) {
        fprintf(stderr, "requested physical GPU %04x:%04x unavailable\n",
                vendor, device_id);
        return false;
    }
    vkGetPhysicalDeviceQueueFamilyProperties(w->physical, &count, NULL);
    if (!count || count > 256) {
        return false;
    }
    VkQueueFamilyProperties families[256];
    vkGetPhysicalDeviceQueueFamilyProperties(w->physical, &count, families);
    bool found = false;
    for (uint32_t i = 0; i < count; i++) {
        if (families[i].queueCount && (families[i].queueFlags & VK_QUEUE_COMPUTE_BIT)) {
            w->family = i;
            found = true;
            break;
        }
    }
    if (!found) {
        return false;
    }
    float priority = 0.25f;
    VkDeviceQueueCreateInfo queue_info = {
        .sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO,
        .queueFamilyIndex = w->family,
        .queueCount = 1,
        .pQueuePriorities = &priority,
    };
    VkPhysicalDeviceFeatures available;
    vkGetPhysicalDeviceFeatures(w->physical, &available);
    VkPhysicalDeviceFeatures features = {
        .robustBufferAccess = available.robustBufferAccess,
    };
    VkDeviceCreateInfo device_info = {
        .sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO,
        .queueCreateInfoCount = 1,
        .pQueueCreateInfos = &queue_info,
        .pEnabledFeatures = &features,
    };
    status = vkCreateDevice(w->physical, &device_info, NULL, &w->device);
    if (status != VK_SUCCESS) {
        fprintf(stderr, "vkCreateDevice: %d\n", status);
        return false;
    }
    vkGetDeviceQueue(w->device, w->family, 0, &w->queue);
    vkGetPhysicalDeviceMemoryProperties(w->physical, &w->memory);
    fprintf(stderr, "physical GPU %04x:%04x type=%u %s; queue family %u\n",
            w->properties.vendorID, w->properties.deviceID,
            w->properties.deviceType, w->properties.deviceName, w->family);
    return true;
}

static bool execute(Worker *w, const AdrenoIR3SpirvProgram *program,
                    uint32_t *state, size_t state_words,
                    VkResult *result, bool *fatal)
{
    VkBuffer buffer = VK_NULL_HANDLE;
    VkDeviceMemory memory = VK_NULL_HANDLE;
    VkDescriptorSetLayout descriptor_layout = VK_NULL_HANDLE;
    VkPipelineLayout pipeline_layout = VK_NULL_HANDLE;
    VkDescriptorPool descriptor_pool = VK_NULL_HANDLE;
    VkShaderModule shader = VK_NULL_HANDLE;
    VkPipeline pipeline = VK_NULL_HANDLE;
    VkCommandPool command_pool = VK_NULL_HANDLE;
    VkFence fence = VK_NULL_HANDLE;
    void *mapped = NULL;
    bool submitted = false, completed = false, ok = false;
    size_t bytes = state_words * sizeof(uint32_t);
    *result = VK_SUCCESS;
    *fatal = false;

#define VK_TRY(call) do { \
    *result = (call); \
    if (*result != VK_SUCCESS) { goto cleanup; } \
} while (0)

    VkBufferCreateInfo buffer_info = {
        .sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO,
        .size = bytes,
        .usage = VK_BUFFER_USAGE_STORAGE_BUFFER_BIT,
        .sharingMode = VK_SHARING_MODE_EXCLUSIVE,
    };
    VK_TRY(vkCreateBuffer(w->device, &buffer_info, NULL, &buffer));
    VkMemoryRequirements requirements;
    vkGetBufferMemoryRequirements(w->device, buffer, &requirements);
    uint32_t memory_type = UINT32_MAX;
    const VkMemoryPropertyFlags needed =
        VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT;
    for (uint32_t i = 0; i < w->memory.memoryTypeCount; i++) {
        if ((requirements.memoryTypeBits & (1U << i)) &&
            (w->memory.memoryTypes[i].propertyFlags & needed) == needed) {
            memory_type = i;
            break;
        }
    }
    if (memory_type == UINT32_MAX) {
        *result = VK_ERROR_FEATURE_NOT_PRESENT;
        goto cleanup;
    }
    VkMemoryAllocateInfo allocation = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
        .allocationSize = requirements.size,
        .memoryTypeIndex = memory_type,
    };
    VK_TRY(vkAllocateMemory(w->device, &allocation, NULL, &memory));
    VK_TRY(vkBindBufferMemory(w->device, buffer, memory, 0));
    VK_TRY(vkMapMemory(w->device, memory, 0, bytes, 0, &mapped));
    memcpy(mapped, state, bytes);

    VkDescriptorSetLayoutBinding binding = {
        .binding = 0,
        .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER,
        .descriptorCount = 1,
        .stageFlags = VK_SHADER_STAGE_COMPUTE_BIT,
    };
    VkDescriptorSetLayoutCreateInfo descriptor_info = {
        .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO,
        .bindingCount = 1,
        .pBindings = &binding,
    };
    VK_TRY(vkCreateDescriptorSetLayout(w->device, &descriptor_info, NULL,
                                     &descriptor_layout));
    VkPipelineLayoutCreateInfo layout_info = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO,
        .setLayoutCount = 1,
        .pSetLayouts = &descriptor_layout,
    };
    VK_TRY(vkCreatePipelineLayout(w->device, &layout_info, NULL, &pipeline_layout));
    VkDescriptorPoolSize pool_size = {
        .type = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER,
        .descriptorCount = 1,
    };
    VkDescriptorPoolCreateInfo pool_info = {
        .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO,
        .maxSets = 1,
        .poolSizeCount = 1,
        .pPoolSizes = &pool_size,
    };
    VK_TRY(vkCreateDescriptorPool(w->device, &pool_info, NULL, &descriptor_pool));
    VkDescriptorSetAllocateInfo set_info = {
        .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO,
        .descriptorPool = descriptor_pool,
        .descriptorSetCount = 1,
        .pSetLayouts = &descriptor_layout,
    };
    VkDescriptorSet set;
    VK_TRY(vkAllocateDescriptorSets(w->device, &set_info, &set));
    VkDescriptorBufferInfo storage = { .buffer = buffer, .offset = 0, .range = bytes };
    VkWriteDescriptorSet write_descriptor = {
        .sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET,
        .dstSet = set,
        .dstBinding = 0,
        .descriptorCount = 1,
        .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER,
        .pBufferInfo = &storage,
    };
    vkUpdateDescriptorSets(w->device, 1, &write_descriptor, 0, NULL);

    VkShaderModuleCreateInfo module_info = {
        .sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO,
        .codeSize = program->word_count * sizeof(uint32_t),
        .pCode = program->words,
    };
    VK_TRY(vkCreateShaderModule(w->device, &module_info, NULL, &shader));
    VkComputePipelineCreateInfo pipeline_info = {
        .sType = VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO,
        .stage = {
            .sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO,
            .stage = VK_SHADER_STAGE_COMPUTE_BIT,
            .module = shader,
            .pName = "main",
        },
        .layout = pipeline_layout,
    };
    VK_TRY(vkCreateComputePipelines(w->device, VK_NULL_HANDLE, 1,
                                   &pipeline_info, NULL, &pipeline));
    VkCommandPoolCreateInfo command_pool_info = {
        .sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,
        .queueFamilyIndex = w->family,
        .flags = VK_COMMAND_POOL_CREATE_TRANSIENT_BIT,
    };
    VK_TRY(vkCreateCommandPool(w->device, &command_pool_info, NULL, &command_pool));
    VkCommandBufferAllocateInfo command_info = {
        .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,
        .commandPool = command_pool,
        .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY,
        .commandBufferCount = 1,
    };
    VkCommandBuffer command;
    VK_TRY(vkAllocateCommandBuffers(w->device, &command_info, &command));
    VkCommandBufferBeginInfo begin = {
        .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO,
        .flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT,
    };
    VK_TRY(vkBeginCommandBuffer(command, &begin));
    VkMemoryBarrier upload = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER,
        .srcAccessMask = VK_ACCESS_HOST_WRITE_BIT,
        .dstAccessMask = VK_ACCESS_SHADER_READ_BIT | VK_ACCESS_SHADER_WRITE_BIT,
    };
    vkCmdPipelineBarrier(command, VK_PIPELINE_STAGE_HOST_BIT,
                         VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, 0,
                         1, &upload, 0, NULL, 0, NULL);
    vkCmdBindPipeline(command, VK_PIPELINE_BIND_POINT_COMPUTE, pipeline);
    vkCmdBindDescriptorSets(command, VK_PIPELINE_BIND_POINT_COMPUTE,
                            pipeline_layout, 0, 1, &set, 0, NULL);
    vkCmdDispatch(command, 1, 1, 1);
    /*
     * A successful fence alone is not a host-visibility barrier. Include the
     * explicit shader-write -> host-read dependency before signaling it.
     * The selected memory type is HOST_COHERENT, so no invalidate is needed.
     */
    VkMemoryBarrier download = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER,
        .srcAccessMask = VK_ACCESS_SHADER_WRITE_BIT,
        .dstAccessMask = VK_ACCESS_HOST_READ_BIT,
    };
    vkCmdPipelineBarrier(command, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT,
                         VK_PIPELINE_STAGE_HOST_BIT, 0,
                         1, &download, 0, NULL, 0, NULL);
    VK_TRY(vkEndCommandBuffer(command));
    VkFenceCreateInfo fence_info = { .sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO };
    VK_TRY(vkCreateFence(w->device, &fence_info, NULL, &fence));
    VkSubmitInfo submission = {
        .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO,
        .commandBufferCount = 1,
        .pCommandBuffers = &command,
    };
    VK_TRY(vkQueueSubmit(w->queue, 1, &submission, fence));
    submitted = true;
    VK_TRY(vkWaitForFences(w->device, 1, &fence, VK_TRUE, UINT64_C(2000000000)));
    completed = true;
    memcpy(state, mapped, ADRENO_VK_GPRS * sizeof(uint32_t));
    w->blocks++;
    w->instructions += program->accepted_prefix_instructions;
    ok = true;

cleanup:
    if ((submitted && !completed) || *result == VK_ERROR_DEVICE_LOST) {
        /*
         * Never read poisoned/unconfirmed data or destroy resources that may
         * still be in use. The caller sends the failure and exits this worker;
         * its private GPU context is then reclaimed by process teardown.
         */
        *fatal = true;
        return false;
    }
    if (mapped) {
        vkUnmapMemory(w->device, memory);
    }
    if (fence) {
        vkDestroyFence(w->device, fence, NULL);
    }
    if (command_pool) {
        vkDestroyCommandPool(w->device, command_pool, NULL);
    }
    if (pipeline) {
        vkDestroyPipeline(w->device, pipeline, NULL);
    }
    if (shader) {
        vkDestroyShaderModule(w->device, shader, NULL);
    }
    if (descriptor_pool) {
        vkDestroyDescriptorPool(w->device, descriptor_pool, NULL);
    }
    if (pipeline_layout) {
        vkDestroyPipelineLayout(w->device, pipeline_layout, NULL);
    }
    if (descriptor_layout) {
        vkDestroyDescriptorSetLayout(w->device, descriptor_layout, NULL);
    }
    if (buffer) {
        vkDestroyBuffer(w->device, buffer, NULL);
    }
    if (memory) {
        vkFreeMemory(w->device, memory, NULL);
    }
    return ok;
#undef VK_TRY
}

static bool respond(int fd, const Worker *w, uint32_t id,
                    unsigned backend_status, const AdrenoIR3SpirvProgram *program,
                    const uint32_t *state, VkResult vk_result, const char *message)
{
    uint32_t words[ADRENO_VK_RESPONSE_WORDS] = { 0 };
    size_t length = strlen(message);
    if (length > ADRENO_VK_MAX_MESSAGE) {
        length = ADRENO_VK_MAX_MESSAGE;
    }
    bool committed = backend_status == ADRENO_VK_OK && program &&
                     program->accepted_prefix_instructions;
    words[AVR_MAGIC] = ADRENO_VK_MAGIC;
    words[AVR_VERSION] = ADRENO_VK_VERSION;
    words[AVR_ID] = id;
    words[AVR_BACKEND_STATUS] = backend_status;
    words[AVR_ACCEPTED] = committed ? program->accepted_prefix_instructions : 0;
    words[AVR_IR3_STATUS] = program ? program->fault_status : ADRENO_IR3_RUNNING;
    words[AVR_FAULT_INDEX] = program ? program->fault_index : 0;
    words[AVR_VENDOR] = w->properties.vendorID;
    words[AVR_DEVICE] = w->properties.deviceID;
    words[AVR_DEVICE_TYPE] = w->properties.deviceType;
    words[AVR_VK_RESULT] = (uint32_t)vk_result;
    words[AVR_GPRS] = committed ? ADRENO_VK_GPRS : 0;
    words[AVR_MESSAGE_BYTES] = length;
    words[AVR_SPIRV_WORDS] = program ? program->word_count : 0;
    words[AVR_GPR_MASK_WORDS] = committed ? ADRENO_VK_GPR_MASK_WORDS : 0;
    uint8_t header[sizeof(words)];
    for (unsigned i = 0; i < ADRENO_VK_RESPONSE_WORDS; i++) {
        adreno_vk_put32(header + i * 4, words[i]);
    }
    if (!io_all(fd, header, sizeof(header), true)) {
        return false;
    }
    if (committed) {
        uint8_t mask[ADRENO_VK_GPR_MASK_WORDS * 4];
        uint8_t registers[ADRENO_VK_GPRS * 4];
        for (unsigned i = 0; i < ADRENO_VK_GPR_MASK_WORDS; i++) {
            adreno_vk_put32(mask + i * 4, program->written_gpr_mask[i]);
        }
        for (unsigned i = 0; i < ADRENO_VK_GPRS; i++) {
            adreno_vk_put32(registers + i * 4, state[i]);
        }
        if (!io_all(fd, mask, sizeof(mask), true) ||
            !io_all(fd, registers, sizeof(registers), true)) {
            return false;
        }
    }
    return !length || io_all(fd, (void *)message, length, true);
}

static bool handle_one(int fd, Worker *w)
{
    uint8_t header[ADRENO_VK_REQUEST_WORDS * 4];
    if (!io_all(fd, header, sizeof(header), false)) {
        return false;
    }
    uint32_t request[ADRENO_VK_REQUEST_WORDS];
    for (unsigned i = 0; i < ADRENO_VK_REQUEST_WORDS; i++) {
        request[i] = adreno_vk_get32(header + i * 4);
    }
    uint32_t count = request[AVQ_INSTRUCTIONS], constants = request[AVQ_CONSTANTS];
    uint32_t shared = request[AVQ_SHARED], id = request[AVQ_ID];
    size_t bytes = count ?
        (ADRENO_VK_STATE_WORDS + (size_t)constants) * 4 + (size_t)count * 8 : 0;
    if (request[AVQ_MAGIC] != ADRENO_VK_MAGIC ||
        request[AVQ_VERSION] != ADRENO_VK_VERSION ||
        count > ADRENO_VK_MAX_INSTRUCTIONS || constants > ADRENO_VK_MAX_CONSTANTS ||
        shared > ADRENO_VK_SHARED || request[AVQ_FLAGS] ||
        request[AVQ_RESERVED0] || request[AVQ_RESERVED1] ||
        request[AVQ_RESERVED2] || request[AVQ_RESERVED3] ||
        request[AVQ_BODY_BYTES] != bytes || (!count && (constants || shared))) {
        respond(fd, w, id, ADRENO_VK_PROTOCOL_ERROR, NULL, NULL, VK_SUCCESS,
                "invalid native IR3 request");
        return false;
    }
    if (!count) {
        return respond(fd, w, id, ADRENO_VK_OK, NULL, NULL, VK_SUCCESS, "");
    }
    uint8_t *body = malloc(bytes);
    uint32_t *state = malloc((ADRENO_VK_STATE_WORDS + constants) * sizeof(uint32_t));
    if (!body || !state) {
        free(body);
        free(state);
        respond(fd, w, id, ADRENO_VK_RESOURCE_ERROR, NULL, NULL,
                VK_ERROR_OUT_OF_HOST_MEMORY, "request allocation failed");
        return false;
    }
    if (!io_all(fd, body, bytes, false)) {
        free(body);
        free(state);
        return false;
    }
    for (unsigned i = 0; i < ADRENO_VK_STATE_WORDS + constants; i++) {
        state[i] = adreno_vk_get32(body + i * 4);
    }
    AdrenoIR3SpirvProgram program = { 0 };
    AdrenoIR3SpirvCompileStatus compilation = adreno_ir3_spirv_compile(
        body + (ADRENO_VK_STATE_WORDS + constants) * 4, count, constants, shared,
        &program);
    free(body);
    if (compilation != ADRENO_IR3_SPIRV_OK ||
        program.accepted_prefix_instructions > count ||
        program.fault_index != program.accepted_prefix_instructions ||
        program.word_count > 1024 * 1024) {
        adreno_ir3_spirv_destroy(&program);
        free(state);
        return respond(fd, w, id, ADRENO_VK_RESOURCE_ERROR, NULL, NULL,
                       VK_SUCCESS, "IR3 compilation failed");
    }
    VkResult result = VK_SUCCESS;
    bool fatal = false;
    unsigned backend_status = ADRENO_VK_OK;
    const char *message = "";
    if (program.accepted_prefix_instructions &&
        !execute(w, &program, state, ADRENO_VK_STATE_WORDS + constants,
                 &result, &fatal)) {
        backend_status = ADRENO_VK_DEVICE_ERROR;
        message = "physical Vulkan submission did not complete";
    }
    bool sent = respond(fd, w, id, backend_status, &program, state, result, message);
    fprintf(stderr, "request=%u backend=%u accepted=%zu ir3_status=%u vk=%d\n",
            id, backend_status,
            backend_status == ADRENO_VK_OK ? program.accepted_prefix_instructions : 0,
            program.fault_status, result);
    adreno_ir3_spirv_destroy(&program);
    free(state);
    if (fatal) {
        fprintf(stderr, "terminating private worker after unconfirmed GPU submission\n");
        _exit(2);
    }
    return sent;
}

int main(int argc, char **argv)
{
    const char *path = NULL;
    uint32_t vendor = 0, device = 0;
    for (int i = 1; i < argc; i++) {
        if (i + 1 >= argc) {
            fprintf(stderr, "missing option value\n");
            return 2;
        }
        if (!strcmp(argv[i], "--socket")) {
            path = argv[++i];
        } else if (!strcmp(argv[i], "--vendor")) {
            vendor = strtoul(argv[++i], NULL, 0);
        } else if (!strcmp(argv[i], "--device")) {
            device = strtoul(argv[++i], NULL, 0);
        } else {
            fprintf(stderr, "unknown option\n");
            return 2;
        }
    }
    struct sockaddr_un address = { .sun_family = AF_UNIX };
    if (!path || path[0] != '/' || strlen(path) >= sizeof(address.sun_path) ||
        !vendor || !device) {
        fprintf(stderr, "usage: worker --socket PRIVATE_PATH --vendor ID --device ID\n");
        return 2;
    }
    memcpy(address.sun_path, path, strlen(path) + 1);
    struct sigaction action = { .sa_handler = stop_worker };
    sigemptyset(&action.sa_mask);
    sigaction(SIGTERM, &action, NULL);
    sigaction(SIGINT, &action, NULL);
    Worker worker = { 0 };
    if (!initialize(&worker, vendor, device)) {
        if (worker.device) {
            vkDestroyDevice(worker.device, NULL);
        }
        if (worker.instance) {
            vkDestroyInstance(worker.instance, NULL);
        }
        return 2;
    }
    umask(0077);
    int listener = socket(AF_UNIX, SOCK_STREAM, 0);
    if (listener < 0 ||
        bind(listener, (struct sockaddr *)&address, sizeof(address)) ||
        listen(listener, 1)) {
        fprintf(stderr, "private socket bind/listen failed: %s\n", strerror(errno));
        if (listener >= 0) {
            close(listener);
        }
        vkDestroyDevice(worker.device, NULL);
        vkDestroyInstance(worker.instance, NULL);
        return 2;
    }
    fprintf(stderr, "ready: %s\n", path);
    while (!stopping) {
        int connection = accept(listener, NULL, NULL);
        if (connection < 0) {
            if (errno == EINTR && !stopping) {
                continue;
            }
            break;
        }
        while (!stopping && handle_one(connection, &worker)) {
        }
        close(connection);
    }
    close(listener);
    /*
     * Use a unique task path. Do not unlink a path that might have acquired
     * another owner; the now-inactive socket node is retained by this worker.
     */
    fprintf(stderr, "stopped: gpu_blocks=%llu gpu_ir3_instructions=%llu\n",
            (unsigned long long)worker.blocks,
            (unsigned long long)worker.instructions);
    vkDestroyDevice(worker.device, NULL);
    vkDestroyInstance(worker.instance, NULL);
    return 0;
}
