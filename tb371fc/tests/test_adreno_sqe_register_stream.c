/* SPDX-License-Identifier: MIT */
/* Native AFUC instructions distinguish direct, fixed-port and front-end writes. */
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "hw/arm/qcom-adreno-sqe.h"

typedef struct Fixture {
    uint32_t code[128], addresses[16], values[16], read_addresses[16];
    unsigned words, direct, frontend, read_attempts, publications, instruction_reads;
    int deny_frontend_at, deny_read_at;
} Fixture;

static int instruction(void *opaque, uint64_t address, uint32_t *value)
{
    Fixture *f = opaque;
    if (address < 0x1000 || address >= 0x1000 + f->words * 4) {
        return -1;
    }
    f->instruction_reads++;
    *value = f->code[(address - 0x1000) / 4];
    return 0;
}

static int input(void *opaque, bool peek, uint32_t *value)
{
    (void)opaque; (void)peek; (void)value;
    return 0;
}

static int direct_write(void *opaque, uint32_t reg, uint32_t value)
{
    Fixture *f = opaque;
    assert(f->direct < 16);
    f->addresses[f->direct] = reg;
    f->values[f->direct++] = value;
    return 0;
}

static int frontend_write(void *opaque, uint32_t reg, uint32_t value)
{
    Fixture *f = opaque;
    if ((int)f->frontend == f->deny_frontend_at) {
        return -1;
    }
    assert(f->frontend < 16);
    f->addresses[f->frontend] = reg;
    f->values[f->frontend++] = value;
    return 0;
}

static int register_read(void *opaque, uint32_t reg, uint32_t *value)
{
    Fixture *f = opaque;
    unsigned at = f->read_attempts++;
    assert(at < 16);
    f->read_addresses[at] = reg;
    if ((int)at == f->deny_read_at) {
        return -1;
    }
    *value = 0x65000000u | at;
    return 0;
}

static int publish(void *opaque, uint32_t value)
{
    Fixture *f = opaque;
    if (value != 0x30 || f->frontend != 3) {
        return -1;
    }
    f->publications++;
    return 0;
}

static const QcomAdrenoSqeOps ops = {
    .instr_read32 = instruction,
    .gpu_read32 = register_read,
    .gpu_write32 = direct_write,
    .gpu_frontend_write32 = frontend_write,
    .gpu_draw_control32 = publish,
    .fifo_read32 = input,
};

static void initialize(Fixture *f)
{
    memset(f, 0, sizeof(*f));
    f->deny_frontend_at = -1;
    f->deny_read_at = -1;
}

static void control(Fixture *f, unsigned reg, uint32_t value)
{
    f->code[f->words++] = 0x8a020000u | (value >> 16);
    f->code[f->words++] = 0x30420000u | (value & 0xffff);
    f->code[f->words++] = 0xa8020000u | reg;
}

static QcomAdrenoSqe *execute(Fixture *f, const QcomAdrenoSqeOps *callbacks,
                              QcomAdrenoSqeResult expected)
{
    f->code[f->words++] = 0xd8000000; /* waitin */
    f->code[f->words++] = 0x981f0806; /* mov $01, $data */
    QcomAdrenoSqe *s = qcom_adreno_sqe_new(callbacks, f);
    assert(s);
    qcom_adreno_sqe_start(s, 0x1000);
    QcomAdrenoSqeResult got = qcom_adreno_sqe_run(s, 1000);
    if (got != expected) {
        fprintf(stderr, "result %d wanted %d PC=%x: %s\n", got, expected,
                qcom_adreno_sqe_pc(s), qcom_adreno_sqe_fault(s));
        assert(got == expected);
    }
    return s;
}

static void direct_and_fixed_ports(void)
{
    Fixture f;
    for (unsigned fixed = 0; fixed < 2; fixed++) {
        initialize(&f);
        uint32_t address = 0x90f | (fixed ? 0x100000 : 0);
        control(&f, 0x24, address);
        for (unsigned n = 0; n < 3; n++) {
            control(&f, 0x25, 0xa6500000u | n);
        }
        QcomAdrenoSqe *s = execute(&f, &ops, QCOM_ADRENO_SQE_WAIT_INPUT);
        assert(f.direct == 3 && f.frontend == 0 && f.publications == 0);
        for (unsigned n = 0; n < 3; n++) {
            assert(f.addresses[n] == 0x90f + (fixed ? 0 : n));
            assert(f.values[n] == (0xa6500000u | n));
        }
        assert(qcom_adreno_sqe_control(s, 0x24) == address + (fixed ? 0 : 3));
        qcom_adreno_sqe_free(s);
    }
    initialize(&f);
    control(&f, 0x24, 0x2a008); /* Keep the actual CP SMMU context aperture. */
    control(&f, 0x25, 0x11223344);
    QcomAdrenoSqe *s = execute(&f, &ops, QCOM_ADRENO_SQE_WAIT_INPUT);
    assert(f.addresses[0] == 0x2a008 && f.direct == 1);
    qcom_adreno_sqe_free(s);
    puts("direct/fixed writes and 18-bit CP aperture preservation passed");
}

static void fixed_reads(void)
{
    Fixture f;
    for (unsigned deny = 0; deny < 2; deny++) {
        initialize(&f);
        f.deny_read_at = deny ? 1 : -1;
        control(&f, 0x26, 3);
        control(&f, 0x27, 0x10090f);
        for (unsigned n = 0; n < 3; n++) {
            f.code[f.words++] = 0x981e0006 | ((3 + n) << 11);
        }
        QcomAdrenoSqe *s = execute(&f, &ops, deny ? QCOM_ADRENO_SQE_FAULT :
                                                        QCOM_ADRENO_SQE_WAIT_INPUT);
        assert(f.read_attempts == (deny ? 2 : 3));
        for (unsigned n = 0; n < f.read_attempts; n++) {
            assert(f.read_addresses[n] == 0x90f);
        }
        assert(qcom_adreno_sqe_control(s, 0x27) == 0x10090f);
        assert(qcom_adreno_sqe_control(s, 0x26) == (deny ? 2 : 0));
        assert(qcom_adreno_sqe_gpr(s, 3) == 0x65000000);
        assert(qcom_adreno_sqe_gpr(s, 4) == (deny ? 0 : 0x65000001));
        assert(qcom_adreno_sqe_gpr(s, 5) == (deny ? 0 : 0x65000002));
        qcom_adreno_sqe_free(s);
    }
    puts("fixed-port reads and failed-read prefix preservation passed");
}

static void frontend_and_failure(void)
{
    Fixture f;
    const uint32_t data[] = {0x4084, 1, 3};
    for (unsigned deny = 0; deny < 2; deny++) {
        initialize(&f);
        f.deny_frontend_at = deny ? 1 : -1;
        control(&f, 0x24, 0x309e0b);
        for (unsigned n = 0; n < 3; n++) {
            control(&f, 0x25, data[n]);
        }
        control(&f, 0x5c, 0x30);
        QcomAdrenoSqe *s = execute(&f, &ops, deny ? QCOM_ADRENO_SQE_FAULT :
                                                        QCOM_ADRENO_SQE_WAIT_INPUT);
        assert(f.frontend == (deny ? 1 : 3));
        assert(f.direct == 0 && f.publications == (deny ? 0 : 1));
        for (unsigned n = 0; n < f.frontend; n++) {
            assert(f.addresses[n] == 0x9e0b + n && f.values[n] == data[n]);
        }
        assert(qcom_adreno_sqe_control(s, 0x24) == 0x309e0b + f.frontend);
        assert(qcom_adreno_sqe_control(s, 0x25) == data[f.frontend - 1]);
        qcom_adreno_sqe_free(s);
    }
    initialize(&f);
    control(&f, 0x24, 0x309e0b);
    control(&f, 0x25, 0x4084);
    QcomAdrenoSqeOps missing = ops;
    missing.gpu_frontend_write32 = NULL;
    QcomAdrenoSqe *s = execute(&f, &missing, QCOM_ADRENO_SQE_FAULT);
    assert(!f.direct && !f.frontend && !f.publications);
    assert(qcom_adreno_sqe_control(s, 0x24) == 0x309e0b);
    qcom_adreno_sqe_free(s);
    puts("front-end transaction order, failed-prefix retention and no direct fallback passed");
}

static void unknown_modes(void)
{
    const uint32_t unsupported[] = {0x209e0b, 0x409e0b, 0x4090f};
    for (unsigned n = 0; n < sizeof(unsupported) / sizeof(unsupported[0]); n++) {
        Fixture f;
        initialize(&f);
        control(&f, 0x24, unsupported[n]);
        control(&f, 0x25, 0x12345678);
        QcomAdrenoSqe *s = execute(&f, &ops, QCOM_ADRENO_SQE_FAULT);
        assert(!f.direct && !f.frontend && !f.publications);
        assert(qcom_adreno_sqe_control(s, 0x24) == unsupported[n]);
        assert(qcom_adreno_sqe_control(s, 0x25) == 0);
        assert(strstr(qcom_adreno_sqe_fault(s), "unsupported register write descriptor"));
        qcom_adreno_sqe_free(s);
    }
    Fixture f;
    initialize(&f);
    f.code[f.words++] = 0xb802005c; /* No invented draw-command readback. */
    QcomAdrenoSqe *s = execute(&f, &ops, QCOM_ADRENO_SQE_FAULT);
    assert(strstr(qcom_adreno_sqe_fault(s), "unimplemented hardware control read 0x5c"));
    assert(qcom_adreno_sqe_gpr(s, 2) == 0 && !f.publications);
    qcom_adreno_sqe_free(s);
    /* A startup-only control keeps its value but cannot be read back. */
    initialize(&f);
    control(&f, 0x65, 1);
    /* The current model initializes this mask to zero; silicon is unverified. */
    f.code[f.words++] = 0xb80300aa; /* cread $03, [0x0aa] */
    s = execute(&f, &ops, QCOM_ADRENO_SQE_WAIT_INPUT);
    assert(qcom_adreno_sqe_control(s, 0x65) == 1 && qcom_adreno_sqe_gpr(s, 3) == 0);
    assert(!f.direct && !f.frontend && !f.publications);
    qcom_adreno_sqe_free(s);
    initialize(&f);
    control(&f, 0x65, 1);
    f.code[f.words++] = 0xb8020065; /* cread $02, [0x065] */
    s = execute(&f, &ops, QCOM_ADRENO_SQE_FAULT);
    assert(strstr(qcom_adreno_sqe_fault(s), "unimplemented hardware control read 0x65"));
    qcom_adreno_sqe_free(s);
    /* A firmware read is not evidence that arbitrary CP writes are supported. */
    initialize(&f);
    control(&f, 0x0aa, 0x12345678);
    s = execute(&f, &ops, QCOM_ADRENO_SQE_FAULT);
    assert(strstr(qcom_adreno_sqe_fault(s), "unimplemented hardware control write 0xaa"));
    assert(qcom_adreno_sqe_control(s, 0x0aa) == 0);
    assert(!f.direct && !f.frontend && !f.publications);
    qcom_adreno_sqe_free(s);
    puts("unknown modes and command readback rejected without alias writes or publication");
}


static void unsupported_controls_stop(void)
{
    /*
     * The first word is the public A650 boundary instruction. The second is
     * an authored write to the still-undefined neighboring control, not a
     * copied firmware sequence. Neither supplies a value or skips the fault.
     * The third distinguishes an undecoded instruction from a control fault.
     */
    static const struct {
        uint32_t word;
        const char *diagnostic;
    } cases[] = {
        { 0xb80a003b, "unimplemented hardware control read 0x3b" },
        { 0xa80a0033, "unimplemented hardware control write 0x33" },
        { 0x00000000, "unsupported A650 instruction 0x00000000" },
    };

    for (unsigned n = 0; n < sizeof(cases) / sizeof(cases[0]); n++) {
        Fixture f;
        initialize(&f);
        f.code[f.words++] = 0x880a5a5a; /* movi $0a, 0x5a5a */
        control(&f, 0x32, 0); /* Real pending work must not be retired. */
        unsigned stop_pc = f.words;
        f.code[f.words++] = cases[n].word;
        /* A later register write must never run after the rejected operation. */
        control(&f, 0x24, 0x884);
        control(&f, 0x25, 0xa650a650);

        QcomAdrenoSqe *s = qcom_adreno_sqe_new(&ops, &f);
        assert(s);
        qcom_adreno_sqe_start(s, 0x1000);
        assert(qcom_adreno_sqe_run(s, stop_pc) == QCOM_ADRENO_SQE_RUNNABLE);
        assert(qcom_adreno_sqe_pc(s) == stop_pc);
        assert(qcom_adreno_sqe_gpr(s, 10) == 0x5a5a);
        assert(qcom_adreno_sqe_cache_flush_pending(s) == 1);

        uint32_t gprs[32], controls[4096];
        for (unsigned r = 0; r < 32; r++) {
            gprs[r] = qcom_adreno_sqe_gpr(s, r);
        }
        for (unsigned r = 0; r < 4096; r++) {
            controls[r] = qcom_adreno_sqe_control(s, r);
        }
        uint64_t prior_steps = qcom_adreno_sqe_steps(s);
        unsigned prior_fetches = f.instruction_reads;
        assert(qcom_adreno_sqe_run(s, 1000) == QCOM_ADRENO_SQE_FAULT);
        assert(qcom_adreno_sqe_pc(s) == stop_pc);
        assert(qcom_adreno_sqe_instruction(s) == cases[n].word);
        assert(strcmp(qcom_adreno_sqe_fault(s), cases[n].diagnostic) == 0);
        /* The existing step count includes a decoded but rejected attempt. */
        uint64_t stopped_steps = prior_steps + (n == 2 ? 0 : 1);
        assert(qcom_adreno_sqe_steps(s) == stopped_steps);
        assert(f.instruction_reads == prior_fetches + 1);
        for (unsigned retry = 0; retry < 3; retry++) {
            assert(qcom_adreno_sqe_run(s, 1U << retry) == QCOM_ADRENO_SQE_FAULT);
            assert(qcom_adreno_sqe_pc(s) == stop_pc);
            assert(qcom_adreno_sqe_instruction(s) == cases[n].word);
            assert(qcom_adreno_sqe_steps(s) == stopped_steps);
            assert(f.instruction_reads == prior_fetches + 1);
            assert(strcmp(qcom_adreno_sqe_fault(s), cases[n].diagnostic) == 0);
            for (unsigned r = 0; r < 32; r++) {
                assert(qcom_adreno_sqe_gpr(s, r) == gprs[r]);
            }
            for (unsigned r = 0; r < 4096; r++) {
                assert(qcom_adreno_sqe_control(s, r) == controls[r]);
            }
            assert(!f.direct && !f.frontend && !f.read_attempts && !f.publications);
        }
        assert(qcom_adreno_sqe_cache_flush_complete(s) == -1);
        assert(qcom_adreno_sqe_cache_flush_pending(s) == 1);
        qcom_adreno_sqe_free(s);
    }
    puts("SQE control faults are distinct from decode faults and remain stopped");
}

static void cache_flush_retirement(void)
{
    Fixture f;
    initialize(&f);
    control(&f, 0x32, 0); /* CACHE_FLUSH_PEND_INCR is a command, not data. */
    control(&f, 0x32, 0);
    QcomAdrenoSqe *s = execute(&f, &ops, QCOM_ADRENO_SQE_WAIT_INPUT);
    assert(qcom_adreno_sqe_cache_flush_pending(s) == 2);
    assert(qcom_adreno_sqe_cache_flush_complete(s) == 0);
    assert(qcom_adreno_sqe_cache_flush_pending(s) == 1);
    assert(qcom_adreno_sqe_cache_flush_complete(s) == 0);
    assert(qcom_adreno_sqe_cache_flush_pending(s) == 0);
    assert(qcom_adreno_sqe_cache_flush_complete(s) == -1);
    assert(qcom_adreno_sqe_cache_flush_pending(s) == 0);
    assert(qcom_adreno_sqe_run(s, 1) == QCOM_ADRENO_SQE_FAULT);
    assert(strstr(qcom_adreno_sqe_fault(s), "cache flush pending counter underflow"));
    qcom_adreno_sqe_reset(s);
    assert(qcom_adreno_sqe_cache_flush_pending(s) == 0);
    qcom_adreno_sqe_free(s);

    initialize(&f);
    control(&f, 0x32, 0);
    f.code[f.words++] = 0; /* A prior SQE fault must retain pending work. */
    s = execute(&f, &ops, QCOM_ADRENO_SQE_FAULT);
    assert(qcom_adreno_sqe_cache_flush_complete(s) == -1);
    assert(qcom_adreno_sqe_cache_flush_pending(s) == 1);
    qcom_adreno_sqe_free(s);
    puts("cache flush retirement, underflow, reset and fault retention passed");
}

static int bunch_input(void *opaque, bool peek, uint32_t *value)
{
    Fixture *f = opaque;
    if (f->read_attempts == 10) {
        return 0;
    }
    /* Pairs of a register and its value. */
    *value = f->read_attempts & 1 ? 0xb0000000u | f->read_attempts :
                                    0x8890u + f->read_attempts * 0x11;
    f->read_attempts += !peek;
    return 1;
}

/* CP_CONTEXT_REG_BUNCH: "(rep)(xmov3)or $usraddr, $data, $02". */
static void register_bunch(void)
{
    QcomAdrenoSqeOps callbacks = ops;
    Fixture f;
    initialize(&f);
    callbacks.fifo_read32 = bunch_input;
    callbacks.gpu_user_write32 = direct_write;
    f.code[f.words++] = 0x881c000a; /* mov $rem, 10 */
    f.code[f.words++] = 0x8a420001; /* mov $02, 1 << 18: keep the address */
    f.code[f.words++] = 0x9fe2f606;
    QcomAdrenoSqe *s = execute(&f, &callbacks, QCOM_ADRENO_SQE_WAIT_INPUT);
    assert(f.direct == 5);
    for (unsigned n = 0; n < 5; n++) {
        assert(f.addresses[n] == 0x8890 + n * 0x22);
        assert(f.values[n] == (0xb0000001u | n * 2));
    }
    qcom_adreno_sqe_free(s);
    puts("register bunch: five pairs, two in each full step");
}

static int group_memory(void *opaque, uint64_t address, uint32_t *value)
{
    (void)opaque;
    *value = address;
    return address & 3 ? -1 : 0;
}

/* The hardware fetches queued draw-state groups one after the other. */
static void draw_state_queue(void)
{
    QcomAdrenoSqeOps callbacks = ops;
    Fixture f;
    initialize(&f);
    callbacks.mem_read32 = group_memory;
    control(&f, 0x60, 0x0a); /* the entry for the end of an IB or a group */
    unsigned entry = f.words;
    control(&f, 0x61, 0);
    for (unsigned group = 3; group <= 5; group += 2) {
        control(&f, 0x4a, group << 24 | 0x710000 | 1); /* SET_HDR: DIRTY */
        control(&f, 0x41, group);
        control(&f, 0x45, group << 12);
    }
    control(&f, 0x50, 5);
    control(&f, 0x50, 3);
    control(&f, 0x54, 3);
    f.code[f.words++] = 0xb8050052; /* cread $05, @0x52 */
    f.code[f.words++] = 0x981f1806; /* mov $03, $data */
    f.code[f.words++] = 0xd8000000; /* waitin */
    f.code[f.words++] = 0x981f0806;
    f.code[entry + 1] |= f.words; /* first end: one more group */
    f.code[f.words++] = 0xb8060052; /* cread $06, @0x52 */
    f.code[f.words++] = 0x981f2006; /* mov $04, $data */
    control(&f, 0x60, 0x0a);
    entry = f.words;
    control(&f, 0x61, 0);
    f.code[f.words++] = 0xd8000000;
    f.code[f.words++] = 0x981f0806;
    f.code[entry + 1] |= f.words; /* second end: none */
    f.code[f.words++] = 0xb8070052; /* cread $07, @0x52 */
    f.code[f.words++] = 0xb8080051; /* cread $08, @0x51 */
    control(&f, 0x54, 0);
    QcomAdrenoSqe *s = execute(&f, &callbacks, QCOM_ADRENO_SQE_WAIT_INPUT);
    assert(qcom_adreno_sqe_gpr(s, 5) == 2 && qcom_adreno_sqe_gpr(s, 3) == 0x5000);
    assert(qcom_adreno_sqe_gpr(s, 6) == 1 && qcom_adreno_sqe_gpr(s, 4) == 0x3000);
    assert(!qcom_adreno_sqe_gpr(s, 7) && !qcom_adreno_sqe_gpr(s, 8));
    qcom_adreno_sqe_free(s);
    puts("draw-state queue: two groups in the order of the queue");
}

int main(void)
{
    draw_state_queue();
    register_bunch();
    direct_and_fixed_ports();
    fixed_reads();
    frontend_and_failure();
    unknown_modes();
    unsupported_controls_stop();
    cache_flush_retirement();
    puts("PASS: native SQE tagged-register behavior");
    return 0;
}
