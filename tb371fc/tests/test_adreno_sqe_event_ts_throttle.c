/* SPDX-License-Identifier: MIT */
/*
 * The SQE's event-timestamp throttle: control 0x033 / 0x03b and EVENT_CMD
 * bit 4 in explicit ET01. The program below is written for this test from
 * tb371fc/docs/a650-sqe-event-ts-throttle.md; it is not firmware. This
 * exercises authored instruction input, not physical counter semantics.
 */
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "hw/arm/qcom-adreno-sqe.h"

enum {
    R_STAT_ADDR = 0x908, R_STAT_DATA = 0x909, STAT_INDEX = 0x2a,
    C_REG_WRITE_ADDR = 0x24, C_REG_WRITE = 0x25, C_REG_READ_ADDR = 0x27,
    C_TS_INCR = 0x33, C_TS_COUNT = 0x3b,
    P_EVENT_CMD = 0xe7, P_TS_ADDR = 0xe8, P_TS_DATA = 0xeb,
    EVENT_TS = 0x5, EVENT_TS_DECR = 0x10,
    G_ADDR = 29, G_REGDATA = 30, G_DATA = 31,
    ROUTINE = 0x40, ROUTINE_LOOP = ROUTINE + 3,
};

typedef struct Fixture {
    uint32_t code[128];
    unsigned words, events, tuples, selects;
    uint32_t last_cmd, stat;
    bool retire;
    QcomAdrenoSqe *s;
} Fixture;

static uint32_t mov(unsigned dst, uint32_t imm, unsigned shift)
{
    return 17u << 27 | shift << 21 | dst << 16 | imm;
}

static uint32_t alu_imm(unsigned op, unsigned dst, unsigned src, uint32_t imm)
{
    return op << 27 | src << 21 | dst << 16 | imm;
}

static uint32_t alu(unsigned op, unsigned dst, unsigned a, unsigned b)
{
    return 19u << 27 | a << 21 | b << 16 | dst << 11 | op;
}

static uint32_t cwrite(unsigned src, unsigned reg)
{
    return 21u << 27 | src << 16 | reg;
}

static uint32_t cread(unsigned dst, unsigned reg)
{
    return 23u << 27 | dst << 16 | reg;
}

enum { ADD = 1, AND = 5, OR = 6, USHR = 10, CMP = 16 };
#define NOP 0x01000000u
#define RET 0xd0000000u
#define WAITIN 0xd8000000u
#define CALL(pc) (0xd4000000u | (pc))
#define BRNE_BIT(reg, bit, from, to) \
    (0xc8000000u | (reg) << 21 | (bit) << 16 | (uint16_t)((to) - (from)))

static int instruction(void *opaque, uint64_t address, uint32_t *value)
{
    Fixture *f = opaque;
    if (address < 0x1000 || address >= 0x1000 + sizeof(f->code)) {
        return -1;
    }
    *value = f->code[(address - 0x1000) / 4];
    return 0;
}

static int input(void *opaque, bool peek, uint32_t *value)
{
    (void)opaque; (void)peek; (void)value;
    return 0;
}

static int register_write(void *opaque, uint32_t reg, uint32_t value)
{
    Fixture *f = opaque;
    if (reg != R_STAT_ADDR || value != STAT_INDEX) {
        return -1;
    }
    f->selects++;
    return 0;
}

static int register_read(void *opaque, uint32_t reg, uint32_t *value)
{
    Fixture *f = opaque;
    if (reg != R_STAT_DATA) {
        return -1;
    }
    *value = f->stat;
    return 0;
}

static int pipe(void *opaque, uint32_t reg, uint32_t value)
{
    Fixture *f = opaque;
    if (reg == P_EVENT_CMD) {
        f->last_cmd = value;
        f->events++;
        return 0;
    }
    if (reg < P_TS_ADDR || reg > P_TS_DATA) {
        return -1;
    }
    f->tuples++;
    /* The device retires a tuple only when its write has happened. */
    if (reg == P_TS_DATA && f->retire && (f->last_cmd & EVENT_TS_DECR)) {
        return qcom_adreno_sqe_event_ts_complete(f->s);
    }
    return 0;
}

static const QcomAdrenoSqeOps ops = {
    .instr_read32 = instruction,
    .gpu_read32 = register_read,
    .gpu_write32 = register_write,
    .fifo_read32 = input,
    .pipe_write32 = pipe,
    .event_ts_reference = true,
};

static void emit(Fixture *f, uint32_t word)
{
    assert(f->words < ROUTINE);
    f->code[f->words++] = word;
}

/* One timestamp event: wait for room, then EVENT_CMD and its tuple. */
static void event(Fixture *f)
{
    emit(f, CALL(ROUTINE));
    emit(f, alu_imm(AND, 4, 4, 0));
    emit(f, mov(G_ADDR, P_EVENT_CMD, 24));
    emit(f, alu_imm(OR, G_DATA, 4, EVENT_TS));
    emit(f, mov(G_ADDR, P_TS_ADDR, 24));
    for (unsigned n = 0; n < 4; n++) {
        emit(f, alu_imm(OR, G_DATA, 0, 0x100 + n));
    }
}

static void start(Fixture *f, unsigned events)
{
    uint32_t *r = f->code + ROUTINE;
    memset(f, 0, sizeof(*f));
    for (unsigned n = 0; n < events; n++) {
        event(f);
    }
    emit(f, WAITIN);
    emit(f, alu(OR, 1, 0, G_DATA));
    *r++ = mov(5, R_STAT_ADDR, 0);
    *r++ = mov(6, STAT_INDEX, 0);
    *r++ = mov(7, R_STAT_DATA, 0);
    *r++ = cread(10, C_TS_COUNT);
    *r++ = cwrite(5, C_REG_WRITE_ADDR);
    *r++ = cwrite(6, C_REG_WRITE);
    *r++ = cwrite(7, C_REG_READ_ADDR);
    *r++ = alu_imm(USHR, 8, G_REGDATA, 12);
    *r++ = alu_imm(AND, 8, 8, 0xf);
    *r++ = alu(ADD, 8, 8, 10);
    *r++ = alu_imm(CMP, 9, 8, 4);
    *r = BRNE_BIT(9, 2, (unsigned)(r - f->code), ROUTINE_LOOP);
    r++;
    *r++ = NOP;
    *r++ = cwrite(0, C_TS_INCR);
    *r++ = RET;
    *r++ = alu_imm(OR, 4, 4, EVENT_TS_DECR); /* the return's delay slot */
    f->s = qcom_adreno_sqe_new(&ops, f);
    assert(f->s);
    qcom_adreno_sqe_start(f->s, 0x1000);
}

static void run(Fixture *f, QcomAdrenoSqeResult expected)
{
    QcomAdrenoSqeResult got = qcom_adreno_sqe_run(f->s, 1000);
    if (got != expected) {
        fprintf(stderr, "result %d wanted %d PC=%x: %s\n", got, expected,
                qcom_adreno_sqe_pc(f->s), qcom_adreno_sqe_fault(f->s));
        assert(got == expected);
    }
}

static bool in_wait_loop(const Fixture *f)
{
    uint32_t pc = qcom_adreno_sqe_pc(f->s);
    return pc >= ROUTINE_LOOP && pc <= ROUTINE_LOOP + 9;
}

static void retired_events_never_wait(void)
{
    Fixture f;
    start(&f, 6);
    f.retire = true;
    run(&f, QCOM_ADRENO_SQE_WAIT_INPUT);
    assert(f.events == 6 && f.tuples == 24 && f.selects == 6);
    assert(f.last_cmd == (EVENT_TS | EVENT_TS_DECR));
    assert(qcom_adreno_sqe_control(f.s, C_TS_COUNT) == 0);
    qcom_adreno_sqe_free(f.s);
}

static void four_unretired_events_hold_the_fifth(void)
{
    Fixture f;
    start(&f, 6);
    run(&f, QCOM_ADRENO_SQE_RUNNABLE);
    assert(f.events == 4 && in_wait_loop(&f));
    assert(qcom_adreno_sqe_control(f.s, C_TS_COUNT) == 4);
    run(&f, QCOM_ADRENO_SQE_RUNNABLE);
    assert(f.events == 4 && in_wait_loop(&f));
    assert(qcom_adreno_sqe_event_ts_complete(f.s) == 0);
    run(&f, QCOM_ADRENO_SQE_RUNNABLE);
    assert(f.events == 5 && in_wait_loop(&f));
    assert(qcom_adreno_sqe_control(f.s, C_TS_COUNT) == 4);
    qcom_adreno_sqe_free(f.s);
}

static void the_status_field_counts_too(void)
{
    Fixture f;
    start(&f, 2);
    f.stat = 3u << 12 | 0xffff0fff; /* only bits 15:12 take part */
    run(&f, QCOM_ADRENO_SQE_RUNNABLE);
    assert(f.events == 1 && in_wait_loop(&f));
    f.stat = 0xffff0fff;
    run(&f, QCOM_ADRENO_SQE_WAIT_INPUT);
    assert(f.events == 2);
    qcom_adreno_sqe_free(f.s);
}

static void no_count_is_invented_or_overwritten(void)
{
    Fixture f;
    start(&f, 0);
    assert(qcom_adreno_sqe_event_ts_complete(f.s) == -1);
    run(&f, QCOM_ADRENO_SQE_FAULT);
    assert(strstr(qcom_adreno_sqe_fault(f.s), "counter underflow"));
    qcom_adreno_sqe_free(f.s);

    start(&f, 0);
    f.code[0] = cwrite(0, C_TS_COUNT);
    run(&f, QCOM_ADRENO_SQE_FAULT);
    assert(strstr(qcom_adreno_sqe_fault(f.s), "read-only"));
    qcom_adreno_sqe_free(f.s);
}

static void disabled_policy_preserves_unknown_controls(void)
{
    Fixture f;
    QcomAdrenoSqeOps default_ops = ops;

    default_ops.event_ts_reference = false;
    start(&f, 1);
    qcom_adreno_sqe_free(f.s);
    f.s = qcom_adreno_sqe_new(&default_ops, &f);
    assert(f.s);
    qcom_adreno_sqe_start(f.s, 0x1000);
    run(&f, QCOM_ADRENO_SQE_FAULT);
    assert(strstr(qcom_adreno_sqe_fault(f.s),
                  "unimplemented hardware control read 0x3b"));
    assert(f.events == 0 && f.tuples == 0);
    assert(qcom_adreno_sqe_control(f.s, C_TS_COUNT) == 0);
    qcom_adreno_sqe_free(f.s);
}

int main(void)
{
    disabled_policy_preserves_unknown_controls();
    retired_events_never_wait();
    four_unretired_events_hold_the_fifth();
    the_status_field_counts_too();
    no_count_is_invented_or_overwritten();
    puts("PASS: SQE event-timestamp throttle");
    return 0;
}
