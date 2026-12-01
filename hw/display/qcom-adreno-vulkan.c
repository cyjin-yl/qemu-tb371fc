/* SPDX-License-Identifier: MIT */
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif
#include "hw/display/qcom-adreno-vulkan.h"
#include "hw/display/qcom-adreno-vulkan-protocol.h"

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#define RPC_TIMEOUT_MS 5000

static bool fail(AdrenoVulkanClient *c, const char *format, ...)
    __attribute__((format(printf, 2, 3)));

static bool fail(AdrenoVulkanClient *c, const char *format, ...)
{
    va_list ap;
    va_start(ap, format);
    vsnprintf(c->error, sizeof(c->error), format, ap);
    va_end(ap);
    c->failures++;
    adreno_vulkan_client_close(c);
    return false;
}

static int64_t now_ms(void)
{
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts)) {
        return -1;
    }
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static bool ready(AdrenoVulkanClient *c, short events, int64_t deadline)
{
    for (;;) {
        int64_t now = now_ms();
        if (now < 0 || now >= deadline) {
            return fail(c, "native Vulkan transport timed out");
        }
        struct pollfd p = { .fd = c->fd, .events = events };
        int result = poll(&p, 1, (int)(deadline - now));
        if (result < 0 && errno == EINTR) {
            continue;
        }
        if (result <= 0) {
            return fail(c, "native Vulkan transport wait failed: %s",
                        result ? strerror(errno) : "timeout");
        }
        if (p.revents & events) {
            return true;
        }
        return fail(c, "native Vulkan transport disconnected");
    }
}

static bool transfer(AdrenoVulkanClient *c, void *data, size_t bytes,
                     bool sending, int64_t deadline)
{
    uint8_t *p = data;
    while (bytes) {
        if (!ready(c, sending ? POLLOUT : POLLIN, deadline)) {
            return false;
        }
        ssize_t n = sending ? send(c->fd, p, bytes, MSG_NOSIGNAL) :
                              recv(c->fd, p, bytes, 0);
        if (n < 0 && (errno == EINTR || errno == EAGAIN || errno == EWOULDBLOCK)) {
            continue;
        }
        if (n <= 0) {
            return fail(c, "native Vulkan transport I/O failed: %s",
                        n ? strerror(errno) : "peer closed");
        }
        bytes -= n;
        p += n;
    }
    return true;
}

void adreno_vulkan_client_init(AdrenoVulkanClient *c, const char *path)
{
    memset(c, 0, sizeof(*c));
    c->fd = -1;
    c->socket_path = path;
    c->next_id = 1;
}

void adreno_vulkan_client_close(AdrenoVulkanClient *c)
{
    if (c->fd >= 0) {
        close(c->fd);
        c->fd = -1;
    }
}

static bool connect_worker(AdrenoVulkanClient *c, int64_t deadline)
{
    if (c->fd >= 0) {
        return true;
    }
    struct sockaddr_un address = { .sun_family = AF_UNIX };
    if (!c->socket_path || c->socket_path[0] != '/' ||
        strlen(c->socket_path) >= sizeof(address.sun_path)) {
        return fail(c, "native Vulkan requires an absolute private Unix socket path");
    }
    memcpy(address.sun_path, c->socket_path, strlen(c->socket_path) + 1);
    c->fd = socket(AF_UNIX, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    if (c->fd < 0) {
        return fail(c, "native Vulkan socket failed: %s", strerror(errno));
    }
    if (connect(c->fd, (struct sockaddr *)&address, sizeof(address)) == 0) {
        return true;
    }
    if (errno != EINPROGRESS) {
        return fail(c, "native Vulkan connect failed: %s", strerror(errno));
    }
    if (!ready(c, POLLOUT, deadline)) {
        return false;
    }
    int error = 0;
    socklen_t size = sizeof(error);
    if (getsockopt(c->fd, SOL_SOCKET, SO_ERROR, &error, &size) || error) {
        return fail(c, "native Vulkan connect failed: %s",
                    strerror(error ? error : errno));
    }
    return true;
}

typedef struct BlockResult {
    uint32_t accepted;
    AdrenoIR3Status status;
    uint32_t mask[ADRENO_VK_GPR_MASK_WORDS];
    uint32_t r[ADRENO_IR3_GPRS];
} BlockResult;

static bool request(AdrenoVulkanClient *c, const AdrenoIR3State *s,
                    const uint8_t *code, unsigned count, BlockResult *out)
{
    int64_t start = now_ms();
    if (start < 0 || !connect_worker(c, start + RPC_TIMEOUT_MS)) {
        return false;
    }
    uint32_t constants = s ? s->constant_dwords : 0;
    uint32_t shared = s ? s->shared_register_dwords : 0;
    if (count > ADRENO_VK_MAX_INSTRUCTIONS ||
        (s && s->constant_dwords > ADRENO_VK_MAX_CONSTANTS) ||
        (s && s->shared_register_dwords > ADRENO_VK_SHARED) ||
        (constants && !s->constants) || (shared && !s->shared_registers)) {
        return fail(c, "native Vulkan block/storage limits exceeded");
    }
    size_t body_bytes = count ?
        (ADRENO_VK_STATE_WORDS + constants) * 4 + (size_t)count * 8 : 0;
    uint8_t header[ADRENO_VK_REQUEST_WORDS * 4] = { 0 };
    uint32_t id = c->next_id++;
    adreno_vk_put32(header + 4 * AVQ_MAGIC, ADRENO_VK_MAGIC);
    adreno_vk_put32(header + 4 * AVQ_VERSION, ADRENO_VK_VERSION);
    adreno_vk_put32(header + 4 * AVQ_ID, id);
    adreno_vk_put32(header + 4 * AVQ_INSTRUCTIONS, count);
    adreno_vk_put32(header + 4 * AVQ_CONSTANTS, constants);
    adreno_vk_put32(header + 4 * AVQ_SHARED, shared);
    adreno_vk_put32(header + 4 * AVQ_BODY_BYTES, body_bytes);
    if (!transfer(c, header, sizeof(header), true, start + RPC_TIMEOUT_MS)) {
        return false;
    }
    if (count) {
        uint8_t *body = calloc(1, body_bytes);
        if (!body) {
            return fail(c, "native Vulkan request allocation failed");
        }
        for (unsigned i = 0; i < ADRENO_VK_GPRS; i++) {
            adreno_vk_put32(body + i * 4, s->r[i]);
        }
        for (unsigned i = 0; i < shared; i++) {
            adreno_vk_put32(body + (ADRENO_VK_GPRS + i) * 4,
                            s->shared_registers[i]);
        }
        for (unsigned i = 0; i < constants; i++) {
            adreno_vk_put32(body + (ADRENO_VK_STATE_WORDS + i) * 4,
                            s->constants[i]);
        }
        memcpy(body + (ADRENO_VK_STATE_WORDS + constants) * 4, code, count * 8);
        bool sent = transfer(c, body, body_bytes, true, start + RPC_TIMEOUT_MS);
        free(body);
        if (!sent) {
            return false;
        }
    }

    uint8_t response[ADRENO_VK_RESPONSE_WORDS * 4];
    uint32_t words[ADRENO_VK_RESPONSE_WORDS];
    if (!transfer(c, response, sizeof(response), false, start + RPC_TIMEOUT_MS)) {
        return false;
    }
    for (unsigned i = 0; i < ADRENO_VK_RESPONSE_WORDS; i++) {
        words[i] = adreno_vk_get32(response + i * 4);
    }
    if (words[AVR_MAGIC] != ADRENO_VK_MAGIC ||
        words[AVR_VERSION] != ADRENO_VK_VERSION || words[AVR_ID] != id ||
        words[AVR_RESERVED1] ||
        (words[AVR_GPR_MASK_WORDS] != 0 &&
         words[AVR_GPR_MASK_WORDS] != ADRENO_VK_GPR_MASK_WORDS) ||
        words[AVR_BACKEND_STATUS] > ADRENO_VK_DEVICE_ERROR ||
        words[AVR_MESSAGE_BYTES] > ADRENO_VK_MAX_MESSAGE ||
        (words[AVR_GPRS] != 0 && words[AVR_GPRS] != ADRENO_VK_GPRS)) {
        return fail(c, "invalid native Vulkan response header");
    }
    uint8_t mask[ADRENO_VK_GPR_MASK_WORDS * 4];
    uint8_t registers[ADRENO_VK_GPRS * 4];
    char message[ADRENO_VK_MAX_MESSAGE + 1] = { 0 };
    if ((words[AVR_GPR_MASK_WORDS] &&
         !transfer(c, mask, sizeof(mask), false, start + RPC_TIMEOUT_MS)) ||
        (words[AVR_GPRS] &&
         !transfer(c, registers, sizeof(registers), false, start + RPC_TIMEOUT_MS)) ||
        (words[AVR_MESSAGE_BYTES] &&
         !transfer(c, message, words[AVR_MESSAGE_BYTES], false,
                   start + RPC_TIMEOUT_MS))) {
        return false;
    }
    for (unsigned i = 0; i < words[AVR_MESSAGE_BYTES]; i++) {
        if ((unsigned char)message[i] < 32 || (unsigned char)message[i] > 126) {
            message[i] = '?';
        }
    }
    c->vk_result = (int32_t)words[AVR_VK_RESULT];
    if (words[AVR_BACKEND_STATUS] != ADRENO_VK_OK) {
        return fail(c, "native Vulkan worker error %u (VkResult %d): %.160s",
                    words[AVR_BACKEND_STATUS], c->vk_result, message);
    }
    /* A CPU Vulkan implementation must not silently satisfy this backend. */
    if ((words[AVR_DEVICE_TYPE] != 1 && words[AVR_DEVICE_TYPE] != 2) ||
        !words[AVR_VENDOR] || !words[AVR_DEVICE] || c->vk_result ||
        words[AVR_ACCEPTED] > count ||
        words[AVR_FAULT_INDEX] != words[AVR_ACCEPTED] ||
        words[AVR_IR3_STATUS] > ADRENO_IR3_GLOBAL_FAULT ||
        words[AVR_IR3_STATUS] == ADRENO_IR3_END ||
        words[AVR_IR3_STATUS] == ADRENO_IR3_WAIT_BARRIER ||
        ((words[AVR_IR3_STATUS] == ADRENO_IR3_RUNNING) !=
         (words[AVR_ACCEPTED] == count)) ||
        (words[AVR_ACCEPTED] &&
         (words[AVR_GPRS] != ADRENO_VK_GPRS ||
          words[AVR_GPR_MASK_WORDS] != ADRENO_VK_GPR_MASK_WORDS)) ||
        (!words[AVR_ACCEPTED] && (words[AVR_GPRS] || words[AVR_GPR_MASK_WORDS]))) {
        return fail(c, "native Vulkan response lacks a valid physical-GPU prefix");
    }
    c->vendor_id = words[AVR_VENDOR];
    c->device_id = words[AVR_DEVICE];
    c->device_type = words[AVR_DEVICE_TYPE];
    out->accepted = words[AVR_ACCEPTED];
    out->status = words[AVR_IR3_STATUS];
    if (out->accepted) {
        for (unsigned i = 0; i < ADRENO_VK_GPR_MASK_WORDS; i++) {
            out->mask[i] = adreno_vk_get32(mask + i * 4);
        }
        for (unsigned i = 0; i < ADRENO_VK_GPRS; i++) {
            out->r[i] = adreno_vk_get32(registers + i * 4);
        }
        c->blocks++;
        c->instructions += out->accepted;
    }
    return true;
}

bool adreno_vulkan_client_probe(AdrenoVulkanClient *c)
{
    BlockResult result;
    return request(c, NULL, NULL, 0, &result);
}

static AdrenoSPStatus execution_fault(AdrenoIR3State *s, AdrenoSPResult *r,
                                      AdrenoSPStatus status)
{
    r->fault_fiber = 0;
    r->fault_pc = s->pc;
    r->fault_instruction = s->fault_instruction;
    r->fault_address = s->global_fault_address;
    r->fault_bytes_completed = s->global_fault_bytes_completed;
    r->fault_write = s->global_fault_write;
    r->ir3_status = s->status;
    return status;
}

AdrenoSPStatus adreno_vulkan_execute_group(
    AdrenoVulkanClient *c, const AdrenoSPConfig *config,
    AdrenoSPGroupStorage *storage, const uint8_t *shader,
    uint64_t *budget, AdrenoSPResult *r)
{
    if (!config || !storage || !storage->fibers || !shader || !budget || !r ||
        config->local_invocations != 1 || !config->shader_bytes ||
        (config->shader_bytes & 7)) {
        return ADRENO_SP_UNSUPPORTED_CONFIG;
    }
    AdrenoIR3State *s = storage->fibers;
    size_t count = config->shader_bytes / 8;
    if (!adreno_vulkan_client_probe(c)) {
        s->status = ADRENO_IR3_BACKEND_FAULT;
        return execution_fault(s, r, ADRENO_SP_BACKEND_FAULT);
    }
    for (;;) {
        if (!*budget) {
            s->status = ADRENO_IR3_BUDGET;
            return execution_fault(s, r, ADRENO_SP_RESOURCE_LIMIT);
        }
        if (s->pc >= count) {
            s->status = ADRENO_IR3_BAD_BRANCH;
            return execution_fault(s, r, ADRENO_SP_IR3_FAULT);
        }
        uint64_t word = adreno_vk_get64(shader + s->pc * 8);
        unsigned category = word >> 61;
        if (category >= 1 && category <= 3) {
            unsigned block = 0;
            while (block < ADRENO_VK_MAX_INSTRUCTIONS && block < *budget &&
                   s->pc + block < count) {
                unsigned cat = adreno_vk_get64(shader + (s->pc + block) * 8) >> 61;
                if (cat < 1 || cat > 3) {
                    break;
                }
                block++;
            }
            BlockResult result;
            if (!request(c, s, shader + s->pc * 8, block, &result)) {
                s->status = ADRENO_IR3_BACKEND_FAULT;
                s->fault_instruction = word;
                return execution_fault(s, r, ADRENO_SP_BACKEND_FAULT);
            }
            if (result.accepted) {
                for (unsigned i = 0; i < ADRENO_VK_GPRS; i++) {
                    if (result.mask[i / 32] & (UINT32_C(1) << (i % 32))) {
                        s->r[i] = result.r[i];
                    }
                }
                s->pc += result.accepted;
                s->executed += result.accepted;
                *budget -= result.accepted;
                r->instructions += result.accepted;
            }
            if (result.status != ADRENO_IR3_RUNNING) {
                s->status = result.status;
                s->fault_instruction = adreno_vk_get64(shader + s->pc * 8);
                return execution_fault(s, r, ADRENO_SP_IR3_FAULT);
            }
            continue;
        }
        if (category != 0 && category != 6 && category != 7) {
            s->status = ADRENO_IR3_UNSUPPORTED;
            s->fault_instruction = word;
            return execution_fault(s, r, ADRENO_SP_IR3_FAULT);
        }
        /*
         * Only native control and memory semantics run here. In particular,
         * no ALU instruction reaches this CPU interpreter in Vulkan mode.
         */
        uint64_t before = s->executed;
        AdrenoIR3Status status = adreno_ir3_step(s, word, count);
        uint64_t used = s->executed - before;
        *budget -= used;
        r->instructions += used;
        c->memory_instructions += category == 6 ? used : 0;
        if (status == ADRENO_IR3_END) {
            return ADRENO_SP_COMPLETE;
        }
        if (status == ADRENO_IR3_WAIT_BARRIER) {
            if (!adreno_ir3_release_barrier(s)) {
                return execution_fault(s, r, ADRENO_SP_BARRIER_FAULT);
            }
            r->barriers++;
        } else if (status != ADRENO_IR3_RUNNING) {
            return execution_fault(s, r, ADRENO_SP_IR3_FAULT);
        }
    }
}
