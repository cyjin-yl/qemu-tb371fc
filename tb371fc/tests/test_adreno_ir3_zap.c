/* SPDX-License-Identifier: MIT */
/* Execute privately supplied ZAP code with its observed HLSQ/SP register values. */
#include "hw/display/qcom-adreno-ir3.h"

#include <errno.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

enum { BYTES_PER_FIBER = 144, GUARD = 32 };

#define CHECK(c) do { if (!(c)) { \
    fprintf(stderr, "%s:%d: %s\n", __func__, __LINE__, #c); abort(); \
} } while (0)

static uint32_t arg(const char *text)
{
    char *end;
    errno = 0;
    unsigned long value = strtoul(text, &end, 0);
    CHECK(!errno && end != text && !*end && value <= UINT32_MAX);
    return value;
}

int main(int argc, char **argv)
{
    if (argc != 8) {
        fprintf(stderr, "usage: %s shader.bin NDRANGE0 GLOBAL_X CS_CNTL0 CS_CNTL1 "
                        "SP_CTRL0 SP_CTRL1\n", argv[0]);
        return 2;
    }
    uint32_t ndrange = arg(argv[2]), global_x = arg(argv[3]);
    uint32_t cntl0 = arg(argv[4]), cntl1 = arg(argv[5]);
    uint32_t sp_ctrl0 = arg(argv[6]), sp_ctrl1 = arg(argv[7]);
    unsigned local_x = ((ndrange >> 2) & 1023) + 1;
    unsigned local_y = ((ndrange >> 12) & 1023) + 1;
    unsigned local_z = ((ndrange >> 22) & 1023) + 1;
    unsigned local_reg = cntl0 >> 24;
    unsigned shared_size = (sp_ctrl1 & 31) ? ((sp_ctrl1 & 31) + 1) * 1024 : 32768;
    bool merged = (sp_ctrl0 >> 31) & 1;

    /* This fixture covers the actual ZAP dispatch, not arbitrary HLSQ programs. */
    CHECK(local_y == 1 && local_z == 1 && local_x <= 1024);
    CHECK(global_x && global_x % local_x == 0 && global_x / local_x <= 64);
    CHECK(local_reg + 2 < ADRENO_IR3_GPRS && (cntl1 & 255) == 252);
    unsigned fibers = local_x, groups = global_x / local_x;
    CHECK(fibers == 256 && groups == 6 && shared_size == 32768 && !merged);

    uint8_t shader[384];
    uint8_t *memory = malloc(shared_size + 2 * GUARD);
    AdrenoIR3State *s = calloc(fibers, sizeof(*s));
    uint64_t stores = 0, bytes = 0, instructions = 0, redirects = 0;
    CHECK(memory && s);
    FILE *f = fopen(argv[1], "rb");
    CHECK(f);
    CHECK(fread(shader, 1, sizeof(shader), f) == sizeof(shader));
    CHECK(fgetc(f) == EOF);
    CHECK(!fclose(f));

    for (unsigned group = 0; group < groups; group++) {
        memset(memory, 0xa5, shared_size + 2 * GUARD);
        for (unsigned i = 0; i < fibers; i++) {
            adreno_ir3_init(&s[i], NULL, 0, merged);
            for (unsigned r = 0; r < ADRENO_IR3_GPRS; r++) {
                s[i].r[r] = 0x1234f00d;
            }
            /* LOCALIDREGID supplies the local vec3, independently of WGID. */
            s[i].r[local_reg] = i;
            s[i].r[local_reg + 1] = 0;
            s[i].r[local_reg + 2] = 0;
        }
        CHECK(adreno_ir3_bind_workgroup(s, fibers, memory + GUARD, shared_size));
        CHECK(adreno_ir3_configure_shared(s, sp_ctrl1));
        uint64_t group_redirects = 0;
        for (unsigned i = 0; i < fibers; i++) {
            AdrenoIR3Status status = adreno_ir3_run(&s[i], shader, sizeof(shader), 512);
            if (status != ADRENO_IR3_WAIT_BARRIER) {
                fprintf(stderr, "group=%u fiber=%u status=%s pc=%" PRIu64
                        " raw=%016" PRIx64 "\n", group, i,
                        adreno_ir3_status_name(status), s[i].pc,
                        s[i].fault_instruction);
            }
            CHECK(status == ADRENO_IR3_WAIT_BARRIER);
            CHECK(s[i].barrier_pc == 45 && s[i].pc == 46 && s[i].executed == 114);
            CHECK(s[i].local_store_instructions == 9);
            CHECK(s[i].local_bytes_written == BYTES_PER_FIBER);
            for (unsigned r = 0; r < ADRENO_IR3_GPRS; r++) {
                CHECK(s[i].r[r] == (r < 128 ? 0 : 0x1234f00d));
            }
            for (unsigned vector = 0; vector < 9; vector++) {
                unsigned start = i * BYTES_PER_FIBER + vector * 16;
                if (start >= shared_size) {
                    start = 0;
                }
                for (unsigned j = 0; j < 16; j++) {
                    CHECK(memory[GUARD + start + j] == 0);
                }
            }
            group_redirects += s[i].local_redirected_stores;
            if (i + 1 < fibers) {
                CHECK(!adreno_ir3_release_barrier(&s[i]));
            }
        }
        CHECK(group_redirects == 256);
        CHECK(adreno_ir3_release_barrier(s));
        for (unsigned i = 0; i < fibers; i++) {
            CHECK(adreno_ir3_run(&s[i], shader, sizeof(shader), 8) == ADRENO_IR3_END);
            CHECK(s[i].pc == 46 && s[i].executed == 115 && s[i].barrier_generation == 1);
            stores += s[i].local_store_instructions;
            bytes += s[i].local_bytes_written;
            redirects += s[i].local_redirected_stores;
            instructions += s[i].executed;
        }
        for (unsigned i = 0; i < shared_size; i++) {
            CHECK(memory[GUARD + i] == 0);
        }
        for (unsigned i = 0; i < GUARD; i++) {
            CHECK(memory[i] == 0xa5 && memory[GUARD + shared_size + i] == 0xa5);
        }
    }
    printf("Actual A650 ZAP IR3: register-derived local=(%u,%u,%u), global_x=%u, "
           "%u groups, split registers; per group %u bytes cleared, %u bytes "
           "written, 256 redirected stores; totals %" PRIu64 " instructions, "
           "%" PRIu64 " stores, %" PRIu64 " bytes written, %" PRIu64 " redirects; "
           "all barrier arrivals required, guards preserved. Shared-limit "
           "redirection follows Mesa's inferred A6xx rule; no hardware validation, "
           "QEMU HLSQ dispatch or secure transition claim.\n",
           local_x, local_y, local_z, global_x, groups, shared_size,
           fibers * BYTES_PER_FIBER, instructions, stores, bytes, redirects);
    free(s);
    free(memory);
    return 0;
}
