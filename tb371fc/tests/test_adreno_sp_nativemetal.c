/* SPDX-License-Identifier: MIT */
/*
 * Execute an unchanged NativeMetal A650 shader through the SP/IR3 core.
 *
 * The independently authored AIR entry computes out[gid.x] = 3 * gid.x + 7.
 * The model, not these memory callbacks, must execute its shared-register ALU
 * and STIB.B. The oracle below is evaluated only after dispatch has finished.
 * See fixtures/nativemetal-a650-compute/README.md for fixed sources, binary
 * identity, register/descriptor fields, and the deliberately bounded scope.
 */
#include "hw/display/qcom-adreno-sp.h"

#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(c) do { if (!(c)) { \
    fprintf(stderr, "%s:%d: %s\n", __func__, __LINE__, #c); abort(); \
} } while (0)

#define SHADER_VA UINT64_C(0x123450000)
#define DESCRIPTOR_VA UINT64_C(0x234560000)
#define OUTPUT_BASE_VA UINT64_C(0x345670000)
enum {
    SHADER_BYTES = 128, DESCRIPTOR_BYTES = 64,
    GROUPS = 2, LANES = 64, ELEMENTS = GROUPS * LANES,
    OUTPUT_BYTES = ELEMENTS * 4, GUARD = 32,
    LOCAL_BYTES = 32768, REG_COUNT = 0xba00, POISON = 0xa5,
};
#define OUTPUT_VA (OUTPUT_BASE_VA + GUARD)

/* Independent A650 Gen3 register indices, from the pinned Mesa XML. */
enum {
    CS_CTRL0 = 0xa9b0, CS_CTRL1 = 0xa9b1, CS_FIRST_EXEC = 0xa9b3,
    CS_OBJ_START = 0xa9b4, CS_CONFIG = 0xa9bb, CS_INSTRLEN = 0xa9bc,
    CS_BINDLESS_BASE0 = 0xa9e8, HLSQ_CS_BINDLESS_BASE0 = 0xb9c0,
    HLSQ_CS_CONST_CONFIG = 0xb987, HLSQ_NDRANGE0 = 0xb990,
    HLSQ_CS_IDS = 0xb997, HLSQ_CS_WGE = 0xb998,
    HLSQ_GROUP_X = 0xb999,
};

typedef struct Group {
    AdrenoIR3State fibers[LANES];
    uint32_t shared[ADRENO_IR3_SHARED_DWORDS];
    uint8_t local[LOCAL_BYTES];
    bool acquired, finished, completed;
} Group;

typedef struct Fixture {
    uint32_t registers[REG_COUNT];
    bool present[REG_COUNT];
    uint8_t shader[SHADER_BYTES], descriptor[DESCRIPTOR_BYTES];
    uint8_t output[GUARD + OUTPUT_BYTES + GUARD];
    Group group[GROUPS];
    bool shader_mapped, descriptor_mapped, output_mapped, output_writable;
    /* Reports a successful descriptor read without CHECKED_READ. */
    bool descriptor_unchecked_read;
    uint64_t deny_write_at;
    unsigned shader_reads, descriptor_reads, output_reads, write_calls;
    unsigned acquires, finishes, completed;
    size_t bytes_written;
    uint64_t first_write, last_write;
} Fixture;

static uint8_t input_shader[SHADER_BYTES];

static bool within(uint64_t va, size_t bytes, uint64_t base, size_t capacity)
{
    return va >= base && va - base <= capacity &&
           bytes <= capacity - (size_t)(va - base);
}

static void put32(uint8_t *p, uint32_t value)
{
    for (unsigned i = 0; i < 4; i++) {
        p[i] = value >> (8 * i);
    }
}

static uint32_t get32(const uint8_t *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static void reg(Fixture *f, unsigned address, uint32_t value)
{
    CHECK(address < REG_COUNT);
    f->registers[address] = value;
    f->present[address] = true;
}

static Fixture *fixture(unsigned element_bytes)
{
    Fixture *f = calloc(1, sizeof(*f));
    CHECK(f && (element_bytes == 2 || element_bytes == 4));
    memcpy(f->shader, input_shader, sizeof(f->shader));
    memset(f->output, POISON, sizeof(f->output));
    f->shader_mapped = f->descriptor_mapped = f->output_mapped = true;
    f->output_writable = true;
    f->deny_write_at = UINT64_MAX;

    for (unsigned g = 0; g < GROUPS; g++) {
        memset(f->group[g].local, POISON, LOCAL_BYTES);
        for (unsigned i = 0; i < LANES; i++) {
            for (unsigned r = 0; r < ADRENO_IR3_GPRS; r++) {
                f->group[g].fibers[i].r[r] = UINT32_C(0x1234f00d);
            }
        }
    }

    /* Actual compiler reflection: merged regs, one full vec4, 64 threads. */
    reg(f, CS_CTRL0, UINT32_C(0x80000080)); /* FULLREGFOOTPRINT bits 7..12. */
    reg(f, CS_CTRL1, 0); /* No local accesses; the encoding enables 32 KiB. */
    reg(f, CS_FIRST_EXEC, 0);
    reg(f, CS_OBJ_START, (uint32_t)SHADER_VA);
    reg(f, CS_OBJ_START + 1, SHADER_VA >> 32);
    reg(f, CS_CONFIG, UINT32_C(0x00400104)); /* enabled, one UAV, bindless */
    reg(f, CS_INSTRLEN, SHADER_BYTES / 128);
    reg(f, HLSQ_CS_CONST_CONFIG, 0x100); /* Enabled, zero constants. */
    reg(f, HLSQ_NDRANGE0, 1 | ((LANES - 1) << 2));
    reg(f, HLSQ_NDRANGE0 + 1, ELEMENTS);
    reg(f, HLSQ_NDRANGE0 + 2, 0);
    reg(f, HLSQ_NDRANGE0 + 3, 1);
    reg(f, HLSQ_NDRANGE0 + 4, 0);
    reg(f, HLSQ_NDRANGE0 + 5, 1);
    reg(f, HLSQ_NDRANGE0 + 6, 0);
    reg(f, HLSQ_CS_IDS, UINT32_C(0x00fcfcc0)); /* WGID r48; LOCALID r0. */
    reg(f, HLSQ_CS_WGE, 0xfc); /* No linear local ID; THREAD64. */
    reg(f, HLSQ_GROUP_X, GROUPS);
    reg(f, HLSQ_GROUP_X + 1, 1);
    reg(f, HLSQ_GROUP_X + 2, 1);
    reg(f, CS_BINDLESS_BASE0, (uint32_t)DESCRIPTOR_VA | 3);
    reg(f, CS_BINDLESS_BASE0 + 1, DESCRIPTOR_VA >> 32);
    reg(f, HLSQ_CS_BINDLESS_BASE0, (uint32_t)DESCRIPTOR_VA | 3);
    reg(f, HLSQ_CS_BINDLESS_BASE0 + 1, DESCRIPTOR_VA >> 32);

    /*
     * A6XX_TEX_MEMOBJ buffer, independently encoded from a6xx_descriptors.xml
     * and fd6_view.cc. The two formats describe the same 512-byte view.
     * Deliberately nonzero STARTOFFSETTEXELS exercises byte-address formation.
     * No A7xx SSBO-emulation metadata, tiled storage, or UBWC is supplied.
     */
    unsigned format = element_bytes == 2 ? 0x18 : 0x4b; /* R16/R32 UINT */
    /* Retain the original hand-authored XYZW view; FDL cases use XYZ1 below. */
    put32(f->descriptor, (format << 22) | 0x6880); /* linear, XYZW, WZYX */
    put32(f->descriptor + 4, OUTPUT_BYTES / element_bytes);
    put32(f->descriptor + 8,
          (4U << 29) | ((GUARD / element_bytes) << 16) | (1U << 4));
    put32(f->descriptor + 16, (uint32_t)OUTPUT_BASE_VA);
    put32(f->descriptor + 20, OUTPUT_BASE_VA >> 32);
    return f;
}

static bool read_reg(void *opaque, uint32_t address, uint32_t *value)
{
    Fixture *f = opaque;
    if (address >= REG_COUNT || !f->present[address]) {
        return false;
    }
    *value = f->registers[address];
    return true;
}

static bool read_gpu(void *opaque, uint64_t va, void *data, size_t bytes,
                     AdrenoSPAccessIntent intent, uint32_t *checked)
{
    Fixture *f = opaque;
    *checked = 0;
    if (intent == ADRENO_SP_SHADER_FETCH) {
        f->shader_reads++;
        if (!f->shader_mapped || !within(va, bytes, SHADER_VA, SHADER_BYTES)) {
            return false;
        }
        memcpy(data, f->shader + (size_t)(va - SHADER_VA), bytes);
    } else {
        CHECK(intent == ADRENO_SP_DATA_READ);
        if (within(va, bytes, OUTPUT_BASE_VA, sizeof(f->output))) {
            /* This write-only shader must not need read-modify-write. */
            f->output_reads++;
            return false;
        }
        f->descriptor_reads++;
        if (!f->descriptor_mapped ||
            !within(va, bytes, DESCRIPTOR_VA, DESCRIPTOR_BYTES)) {
            return false;
        }
        memcpy(data, f->descriptor + (size_t)(va - DESCRIPTOR_VA), bytes);
        if (f->descriptor_unchecked_read) {
            /* True success report without ADRENO_SP_CHECKED_READ. */
            return true;
        }
    }
    *checked = ADRENO_SP_CHECKED_READ;
    return true;
}

static bool write_gpu(void *opaque, uint64_t va, const void *data, size_t bytes,
                      AdrenoSPAccessIntent intent, uint32_t *checked,
                      size_t *completed)
{
    Fixture *f = opaque;
    CHECK(intent == ADRENO_SP_DATA_WRITE);
    f->write_calls++;
    *checked = 0;
    *completed = 0;
    if (!f->output_mapped || !f->output_writable ||
        !within(va, bytes, OUTPUT_BASE_VA, sizeof(f->output))) {
        return false;
    }
    /* Permission is byte-addressed; a failed write retains its actual prefix. */
    for (size_t i = 0; i < bytes; i++) {
        if (va + i >= f->deny_write_at) {
            return false;
        }
        f->output[va - OUTPUT_BASE_VA + i] = ((const uint8_t *)data)[i];
        if (!f->bytes_written) {
            f->first_write = va + i;
        }
        f->last_write = va + i;
        f->bytes_written++;
        (*completed)++;
    }
    *checked = ADRENO_SP_CHECKED_WRITE;
    return true;
}

static bool acquire(void *opaque, const AdrenoSPConfig *c,
                    const uint32_t group[3], AdrenoSPGroupStorage *out)
{
    Fixture *f = opaque;
    CHECK(group[0] < GROUPS && !group[1] && !group[2]);
    CHECK(c->local_invocations == LANES && c->local_size[0] == LANES &&
          c->local_size[1] == 1 && c->local_size[2] == 1);
    Group *g = &f->group[group[0]];
    CHECK(!g->acquired);
    g->acquired = true;
    f->acquires++;
    *out = (AdrenoSPGroupStorage) {
        .fibers = g->fibers, .fiber_capacity = LANES,
        .local_memory = g->local, .local_capacity = LOCAL_BYTES,
        .shared_registers = g->shared,
        .shared_register_capacity = ADRENO_IR3_SHARED_DWORDS,
    };
    return true;
}

static void finish(void *opaque, const uint32_t group[3],
                   const AdrenoSPGroupStorage *storage, bool completed)
{
    Fixture *f = opaque;
    CHECK(group[0] < GROUPS && !group[1] && !group[2]);
    Group *g = &f->group[group[0]];
    CHECK(g->acquired && !g->finished && storage->fibers == g->fibers);
    g->finished = true;
    g->completed = completed;
    f->finishes++;
    f->completed += completed;
    if (completed) {
        for (unsigned i = 0; i < LANES; i++) {
            CHECK(g->fibers[i].status == ADRENO_IR3_END);
            CHECK(g->fibers[i].full_reg_count == 4);
            CHECK(g->fibers[i].half_reg_count == 8);
        }
    }
}

static AdrenoSPStatus dispatch(Fixture *f, AdrenoSPResult *result)
{
    const AdrenoSPOps ops = {
        .read_reg = read_reg, .read_gpu = read_gpu, .write_gpu = write_gpu,
        .acquire_workgroup = acquire, .finish_workgroup = finish,
    };
    const AdrenoSPLimits limits = ADRENO_SP_DEFAULT_LIMITS;
    return adreno_sp_compute_dispatch(&ops, f, &limits, result);
}

static void check_output(const Fixture *f, unsigned completed_bytes)
{
    CHECK(completed_bytes <= OUTPUT_BYTES);
    unsigned completed_elements = completed_bytes / 4;
    for (unsigned i = 0; i < completed_elements; i++) {
        /* Independent source-level oracle; never executed by a memory callback. */
        uint32_t expected = 3U * i + 7U;
        uint32_t observed = get32(f->output + GUARD + 4 * i);
        if (observed != expected) {
            fprintf(stderr, "output[%u]: 0x%08x, expected 0x%08x\n",
                    i, observed, expected);
        }
        CHECK(observed == expected);
    }
    uint32_t partial_expected = 3U * completed_elements + 7U;
    for (unsigned i = 0; i < completed_bytes % 4; i++) {
        CHECK(f->output[GUARD + 4 * completed_elements + i] ==
              (uint8_t)(partial_expected >> (8 * i)));
    }
    for (unsigned i = 0; i < GUARD; i++) {
        CHECK(f->output[i] == POISON);
    }
    for (size_t i = GUARD + completed_bytes; i < sizeof(f->output); i++) {
        CHECK(f->output[i] == POISON);
    }
    CHECK(!f->output_reads);
}

static void normal(unsigned element_bytes, bool fdl_swizzle, const char *name)
{
    Fixture *f = fixture(element_bytes);
    if (fdl_swizzle) {
        /*
         * fd6_view.cc: fdl6_format_swiz sets W=ONE for formats without alpha;
         * fdl6_texswiz composes XYZ1, so the actual FDL buffer words use a880.
         * Keep this independently derived input separate from hand-made XYZW.
         */
        put32(f->descriptor, element_bytes == 2 ? UINT32_C(0x0600a880) :
                                                UINT32_C(0x12c0a880));
    }
    AdrenoSPResult r;
    AdrenoSPStatus status = dispatch(f, &r);
    if (status != ADRENO_SP_COMPLETE) {
        fprintf(stderr, "%s: SP=%s IR3=%u group=%u fiber=%u pc=%" PRIu64
                " instruction=0x%016" PRIx64 " address=0x%016" PRIx64 "\n",
                name, adreno_sp_status_name(status), r.ir3_status,
                r.fault_group[0], r.fault_fiber, r.fault_pc,
                r.fault_instruction, r.fault_address);
    }
    CHECK(status == ADRENO_SP_COMPLETE);
    check_output(f, OUTPUT_BYTES);
    CHECK(r.groups_completed == GROUPS && r.invocations_completed == ELEMENTS);
    CHECK(f->completed == GROUPS && f->acquires == GROUPS && f->finishes == GROUPS);
    CHECK(r.global_stores == ELEMENTS && r.global_bytes_written == OUTPUT_BYTES);
    CHECK(f->bytes_written == OUTPUT_BYTES && f->descriptor_reads > 0);
    CHECK(f->shader_reads == 1 && f->first_write == OUTPUT_VA &&
          f->last_write == OUTPUT_VA + OUTPUT_BYTES - 1);
    free(f);
    printf("PASS %s\n", name);
}

static void descriptor_fault(void)
{
    Fixture *f = fixture(4);
    f->descriptor_mapped = false;
    AdrenoSPResult r;
    CHECK(dispatch(f, &r) == ADRENO_SP_IR3_FAULT);
    CHECK(r.ir3_status == ADRENO_IR3_GLOBAL_FAULT && r.fault_pc == 5);
    CHECK(!r.fault_write && r.fault_address == DESCRIPTOR_VA);
    CHECK(f->descriptor_reads > 0 && !f->write_calls && !f->bytes_written);
    CHECK(!r.groups_completed && !f->completed && f->finishes == f->acquires);
    check_output(f, 0);
    free(f);
    puts("PASS descriptor_read_fault");
}

/* A successful descriptor read without ADRENO_SP_CHECKED_READ must fault. */
static void descriptor_unchecked_read(void)
{
    Fixture *f = fixture(4);
    f->descriptor_unchecked_read = true;
    AdrenoSPResult r;
    CHECK(dispatch(f, &r) == ADRENO_SP_IR3_FAULT);
    CHECK(r.ir3_status == ADRENO_IR3_GLOBAL_FAULT && r.fault_pc == 5);
    CHECK(!r.fault_write && r.fault_address == DESCRIPTOR_VA);
    CHECK(f->descriptor_reads > 0 && !f->write_calls && !f->bytes_written);
    CHECK(!r.groups_completed && !f->completed && f->finishes == f->acquires);
    check_output(f, 0);
    free(f);
    puts("PASS descriptor_unchecked_read_fault");
}

/* Only R16/R32 UINT views are supported; a zero format field must fault. */
static void descriptor_bad_format(void)
{
    Fixture *f = fixture(4);
    put32(f->descriptor, 0x6880);
    AdrenoSPResult r;
    CHECK(dispatch(f, &r) == ADRENO_SP_IR3_FAULT);
    CHECK(r.ir3_status == ADRENO_IR3_UNSUPPORTED && r.fault_pc == 5);
    CHECK(!r.fault_write && r.fault_address == DESCRIPTOR_VA);
    CHECK(f->descriptor_reads > 0 && !f->write_calls && !f->bytes_written);
    CHECK(!r.groups_completed && !f->completed && f->finishes == f->acquires);
    check_output(f, 0);
    free(f);
    puts("PASS descriptor_bad_format_unsupported");
}

/* NUM_ELEMENTS=0 shrinks the view below the shader's first 4-byte store. */
static void descriptor_shrunk_elements(void)
{
    Fixture *f = fixture(4);
    put32(f->descriptor + 4, 0);
    AdrenoSPResult r;
    CHECK(dispatch(f, &r) == ADRENO_SP_IR3_FAULT);
    CHECK(r.ir3_status == ADRENO_IR3_BAD_MEMORY && r.fault_pc == 5);
    CHECK(r.fault_write && r.fault_address == OUTPUT_VA);
    CHECK(f->descriptor_reads > 0 && !f->write_calls && !f->bytes_written);
    CHECK(!r.groups_completed && !f->completed && f->finishes == f->acquires);
    check_output(f, 0);
    free(f);
    puts("PASS descriptor_shrunk_elements_bad_memory");
}

/*
 * A NUM_ELEMENTS view can be smaller than the buffer's real allocation,
 * which word 7 records even without FLAG. Access anywhere inside the
 * allocation is legal (A650 desktop draw 934 stores past a 259264-byte
 * R16 view into a 16 MiB allocation), so the view size alone must not
 * bound the check.
 */
static void descriptor_allocation_extends_bounds(void)
{
    Fixture *f = fixture(4);
    put32(f->descriptor + 4, 1); /* One-element view: below the second store. */
    put32(f->descriptor + 28, OUTPUT_BYTES); /* Word 7: real allocation. */
    AdrenoSPResult r;
    CHECK(dispatch(f, &r) == ADRENO_SP_COMPLETE);
    check_output(f, OUTPUT_BYTES);
    CHECK(r.groups_completed == GROUPS && r.invocations_completed == ELEMENTS);
    CHECK(r.global_stores == ELEMENTS && r.global_bytes_written == OUTPUT_BYTES);
    CHECK(f->bytes_written == OUTPUT_BYTES && f->descriptor_reads > 0);
    free(f);
    puts("PASS descriptor_allocation_extends_bounds");
}

/* The A6xx HLSQ copy of the base must match the SP copy, in both words. */
static void hlsq_base_mismatch(void)
{
    for (unsigned word = 0; word < 2; word++) {
        Fixture *f = fixture(4);
        AdrenoSPResult r;

        f->registers[HLSQ_CS_BINDLESS_BASE0 + word] ^= 0x40;
        CHECK(dispatch(f, &r) == ADRENO_SP_IR3_FAULT);
        CHECK(r.ir3_status == ADRENO_IR3_UNSUPPORTED && r.fault_pc == 5);
        CHECK(r.fault_register == HLSQ_CS_BINDLESS_BASE0 + word);
        CHECK(!f->descriptor_reads && !f->write_calls && !r.groups_completed);
        check_output(f, 0);
        free(f);
    }
    puts("PASS hlsq_base_mismatch_unsupported");
}

static void output_fault(bool mapped, bool writable, unsigned prefix,
                         const char *name)
{
    Fixture *f = fixture(4);
    f->output_mapped = mapped;
    f->output_writable = writable;
    if (prefix) {
        f->deny_write_at = OUTPUT_VA + 4 * prefix;
    }
    AdrenoSPResult r;
    CHECK(dispatch(f, &r) == ADRENO_SP_IR3_FAULT);
    CHECK(r.ir3_status == ADRENO_IR3_GLOBAL_FAULT && r.fault_pc == 5);
    CHECK(r.fault_write && r.fault_address == OUTPUT_VA + 4 * prefix);
    CHECK(r.groups_completed == prefix / LANES && f->completed == prefix / LANES);
    CHECK(f->finishes == f->acquires && f->write_calls > 0);
    CHECK(f->bytes_written == 4 * prefix && r.global_bytes_written == 4 * prefix);
    CHECK(r.global_stores == prefix);
    check_output(f, 4 * prefix);
    free(f);
    printf("PASS %s\n", name);
}

static void partial_word_fault(void)
{
    Fixture *f = fixture(4);
    const unsigned prefix_bytes = 96 * 4 + 2;
    f->deny_write_at = OUTPUT_VA + prefix_bytes;
    AdrenoSPResult r;
    CHECK(dispatch(f, &r) == ADRENO_SP_IR3_FAULT);
    CHECK(r.ir3_status == ADRENO_IR3_GLOBAL_FAULT && r.fault_pc == 5);
    CHECK(r.fault_write && r.fault_address == OUTPUT_VA + prefix_bytes);
    CHECK(r.fault_bytes_completed == 2);
    CHECK(r.groups_completed == 1 && f->completed == 1);
    CHECK(f->finishes == f->acquires && f->write_calls > 0);
    CHECK(f->bytes_written == prefix_bytes && r.global_bytes_written == prefix_bytes);
    CHECK(r.global_stores == 96);
    check_output(f, prefix_bytes);
    free(f);
    puts("PASS partial_word_output_fault");
}

int main(int argc, char **argv)
{
    if (argc != 2) {
        fprintf(stderr, "usage: %s <a650_compute.ir3.bin>\n", argv[0]);
        return 2;
    }
    FILE *input = fopen(argv[1], "rb");
    if (!input) {
        perror(argv[1]);
        return 2;
    }
    size_t count = fread(input_shader, 1, sizeof(input_shader), input);
    int extra = fgetc(input);
    bool bad = ferror(input) || count != SHADER_BYTES || extra != EOF;
    fclose(input);
    if (bad) {
        fputs("shader fixture must contain exactly 128 bytes\n", stderr);
        return 2;
    }
    normal(4, false, "r32_two_workgroups");
    normal(2, false, "r16_two_workgroups");
    descriptor_fault();
    descriptor_unchecked_read();
    descriptor_bad_format();
    descriptor_shrunk_elements();
    descriptor_allocation_extends_bounds();
    hlsq_base_mismatch();
    output_fault(true, false, 0, "readonly_output_fault");
    output_fault(false, true, 0, "unmapped_output_fault");
    output_fault(true, true, 96, "partial_output_fault");
    partial_word_fault();
    normal(4, true, "r32_fdl_xyz1_two_workgroups");
    normal(2, true, "r16_fdl_xyz1_two_workgroups");
    return 0;
}
