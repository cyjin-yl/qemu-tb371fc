/* SPDX-License-Identifier: MIT */
/*
 * Owned AFUC only. Link the real SQE implementation; callbacks are external
 * instruction/data/RB buses. No OEM image, result injection or completion.
 */
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "hw/arm/qcom-adreno-sqe.h"

#define CODE_BASE UINT64_C(0x1000)
#define DATA_BASE UINT64_C(0x100020000)
#define CHECK(c) do { \
    if (!(c)) { \
        fprintf(stderr, "not ok - %s:%d: %s\n", __FILE__, __LINE__, #c); \
        exit(1); \
    } \
} while (0)

typedef struct Fixture {
    uint32_t code[128], data[16];
    unsigned words, instruction_reads, attempts, reads, rb_attempts;
    uint64_t deny, data_base;
} Fixture;

static void initialize(Fixture *f)
{
    memset(f, 0, sizeof(*f));
    f->deny = UINT64_MAX;
    f->data_base = DATA_BASE;
    for (unsigned i = 0; i < 16; i++) {
        f->data[i] = 0x65000010u + i;
    }
}

static int instruction(void *opaque, uint64_t address, uint32_t *value)
{
    Fixture *f = opaque;
    if (address < CODE_BASE || (address - CODE_BASE) % 4 ||
        address - CODE_BASE >= (uint64_t)f->words * 4) {
        return -1;
    }
    f->instruction_reads++;
    *value = f->code[(address - CODE_BASE) / 4];
    return 0;
}

static int memory(void *opaque, uint64_t address, uint32_t *value)
{
    Fixture *f = opaque;
    f->attempts++;
    if (address == f->deny || address < f->data_base ||
        (address - f->data_base) % 4 ||
        address - f->data_base >= sizeof(f->data)) {
        return -1;
    }
    f->reads++;
    *value = f->data[(address - f->data_base) / 4];
    return 0;
}

static int empty_ring(void *opaque, bool peek, uint32_t *value)
{
    Fixture *f = opaque;
    (void)peek;
    (void)value;
    f->rb_attempts++;
    return 0;
}

static const QcomAdrenoSqeOps ops = {
    .instr_read32 = instruction,
    .mem_read32 = memory,
    .fifo_read32 = empty_ring,
};

static void emit(Fixture *f, uint32_t word)
{
    CHECK(f->words < sizeof(f->code) / sizeof(f->code[0]));
    f->code[f->words++] = word;
}

static void immediate(Fixture *f, unsigned reg, uint32_t value)
{
    CHECK(reg < 29);
    if (value <= 0xffff) {
        emit(f, 0x88000000u | reg << 16 | value);
    } else {
        emit(f, 0x8a000000u | reg << 16 | (value >> 16));
        emit(f, 0x30000000u | reg << 21 | reg << 16 | (value & 0xffff));
    }
}

static void control(Fixture *f, unsigned reg, uint32_t value)
{
    immediate(f, 2, value);
    emit(f, 0xa8020000u | reg);
}

static void indirect(Fixture *f, unsigned ib, unsigned offset, unsigned words)
{
    unsigned reg = ib == 1 ? 0x010 : 0x014;
    CHECK((ib == 1 || ib == 2) && offset + words <= 16);
    control(f, reg, (uint32_t)(DATA_BASE + offset * 4));
    control(f, reg + 1, (DATA_BASE + offset * 4) >> 32);
    control(f, reg + 2, words);
}

static uint32_t data_read(unsigned dst, bool peek)
{
    return 0x981f0006u | dst << 11 | (peek ? 0x100 : 0);
}

static QcomAdrenoSqe *create(Fixture *f)
{
    QcomAdrenoSqe *s = qcom_adreno_sqe_new(&ops, f);
    CHECK(s != NULL);
    return s;
}

static uint32_t buffered(const QcomAdrenoSqe *s, unsigned ib)
{
    uint32_t words = 0xdeadbeef;
    CHECK(qcom_adreno_sqe_ib_buffered_words(s, ib, &words) == 0);
    return words;
}

static void run_to(QcomAdrenoSqe *s, unsigned end)
{
    unsigned pc = qcom_adreno_sqe_pc(s);
    CHECK(end > pc);
    CHECK(qcom_adreno_sqe_run(s, end - pc) == QCOM_ADRENO_SQE_RUNNABLE);
    CHECK(qcom_adreno_sqe_pc(s) == end);
}

static void cold_invalid(void)
{
    Fixture f;
    initialize(&f);
    QcomAdrenoSqe *s = create(&f);
    CHECK(buffered(s, 1) == 0 && buffered(s, 2) == 0);
    const unsigned invalid[] = {0, 3, 4, 34, UINT32_MAX};
    for (unsigned i = 0; i < sizeof(invalid) / sizeof(invalid[0]); i++) {
        uint32_t word = 0xfeed1234;
        CHECK(qcom_adreno_sqe_ib_buffered_words(s, invalid[i], &word) == -1);
        CHECK(word == 0xfeed1234);
    }
    uint32_t word = 0xcafebabe;
    CHECK(qcom_adreno_sqe_ib_buffered_words(NULL, 1, &word) == -1);
    CHECK(word == 0xcafebabe);
    CHECK(qcom_adreno_sqe_ib_buffered_words(s, 1, NULL) == -1);
    CHECK(qcom_adreno_sqe_steps(s) == 0 && f.attempts == 0 &&
          f.instruction_reads == 0 && f.rb_attempts == 0);
    qcom_adreno_sqe_free(s);
}

static void ownership_progress(void)
{
    Fixture f;
    initialize(&f);
    indirect(&f, 1, 0, 3);
    indirect(&f, 2, 8, 2);
    control(&f, 0x054, 1);
    emit(&f, data_read(6, true));
    unsigned first = f.words;
    control(&f, 0x054, 2);
    emit(&f, data_read(7, true));
    control(&f, 0x054, 0);
    unsigned both = f.words;
    control(&f, 0x054, 1);
    emit(&f, data_read(8, false));
    control(&f, 0x054, 2);
    emit(&f, data_read(9, false));
    control(&f, 0x054, 0);
    emit(&f, data_read(10, false)); /* Empty RB, no fabricated word. */
    QcomAdrenoSqe *s = create(&f);
    qcom_adreno_sqe_start(s, CODE_BASE);
    run_to(s, first);
    CHECK(buffered(s, 1) == 1 && buffered(s, 2) == 0);
    CHECK(qcom_adreno_sqe_control(s, 0x010) == (uint32_t)DATA_BASE + 4);
    CHECK(qcom_adreno_sqe_control(s, 0x011) == DATA_BASE >> 32);
    CHECK(qcom_adreno_sqe_control(s, 0x012) + buffered(s, 1) == 3);
    CHECK(f.reads == 1 && qcom_adreno_sqe_gpr(s, 6) == f.data[0]);
    unsigned reads = f.attempts, fetches = f.instruction_reads;
    uint64_t steps = qcom_adreno_sqe_steps(s);
    uint32_t pc = qcom_adreno_sqe_pc(s);
    for (unsigned n = 0; n < 16; n++) {
        CHECK(buffered(s, 1) == 1 && buffered(s, 2) == 0);
    }
    CHECK(f.attempts == reads && f.instruction_reads == fetches &&
          qcom_adreno_sqe_steps(s) == steps && qcom_adreno_sqe_pc(s) == pc);
    run_to(s, both);
    CHECK(qcom_adreno_sqe_control(s, 0x054) == 0);
    CHECK(buffered(s, 1) == 1 && buffered(s, 2) == 1);
    CHECK(qcom_adreno_sqe_control(s, 0x016) + buffered(s, 2) == 2);
    CHECK(qcom_adreno_sqe_run(s, 64) == QCOM_ADRENO_SQE_WAIT_INPUT);
    CHECK(buffered(s, 1) == 0 && buffered(s, 2) == 0);
    CHECK(f.reads == 2 && f.attempts == 2 && f.rb_attempts == 1);
    CHECK(qcom_adreno_sqe_gpr(s, 8) == f.data[0] &&
          qcom_adreno_sqe_gpr(s, 9) == f.data[8]);
    CHECK(qcom_adreno_sqe_control(s, 0x012) == 2 &&
          qcom_adreno_sqe_control(s, 0x016) == 1);
    qcom_adreno_sqe_free(s);
}

static void five_word_program(Fixture *f)
{
    indirect(f, 1, 0, 5);
    control(f, 0x054, 1);
    immediate(f, 28, 5);
    /* Two $data operands plus three real XMOV reads in one iteration. */
    emit(f, 0x98000006u | 31u << 21 | 31u << 16 | 3u << 11 | 3u << 9);
}

static void five_word_preflight(void)
{
    Fixture f;
    initialize(&f);
    five_word_program(&f);
    QcomAdrenoSqe *s = create(&f);
    qcom_adreno_sqe_start(s, CODE_BASE);
    run_to(s, f.words);
    CHECK(f.reads == 5 && f.attempts == 5);
    CHECK(buffered(s, 1) == 0 && buffered(s, 2) == 0);
    CHECK(qcom_adreno_sqe_control(s, 0x010) == (uint32_t)DATA_BASE + 20);
    CHECK(qcom_adreno_sqe_control(s, 0x012) == 0);
    CHECK(qcom_adreno_sqe_gpr(s, 28) == 0 &&
          qcom_adreno_sqe_gpr(s, 3) == f.data[3]);
    qcom_adreno_sqe_free(s);
}

static void failed_prefix(void)
{
    for (unsigned committed = 0; committed <= 4; committed += 4) {
        Fixture f;
        initialize(&f);
        five_word_program(&f);
        f.deny = DATA_BASE + committed * 4;
        QcomAdrenoSqe *s = create(&f);
        qcom_adreno_sqe_start(s, CODE_BASE);
        CHECK(qcom_adreno_sqe_run(s, 64) == QCOM_ADRENO_SQE_FAULT);
        CHECK(strstr(qcom_adreno_sqe_fault(s), "DMA read fault") != NULL);
        CHECK(f.reads == committed && f.attempts == committed + 1);
        CHECK(buffered(s, 1) == committed && buffered(s, 2) == 0);
        CHECK(qcom_adreno_sqe_control(s, 0x010) ==
              (uint32_t)DATA_BASE + committed * 4);
        CHECK(qcom_adreno_sqe_control(s, 0x012) == 5 - committed);
        CHECK(qcom_adreno_sqe_gpr(s, 3) == 0);
        CHECK(qcom_adreno_sqe_run(s, 64) == QCOM_ADRENO_SQE_FAULT);
        CHECK(f.attempts == committed + 1 && buffered(s, 1) == committed);
        qcom_adreno_sqe_reset(s);
        CHECK(buffered(s, 1) == 0 && buffered(s, 2) == 0);
        qcom_adreno_sqe_free(s);
    }
}

static void halt_reset_start(void)
{
    Fixture f;
    initialize(&f);
    indirect(&f, 1, 0, 2);
    control(&f, 0x054, 1);
    emit(&f, data_read(3, true));
    QcomAdrenoSqe *s = create(&f);
    qcom_adreno_sqe_start(s, CODE_BASE);
    run_to(s, f.words);
    CHECK(buffered(s, 1) == 1 && f.reads == 1);
    qcom_adreno_sqe_halt(s);
    uint64_t steps = qcom_adreno_sqe_steps(s);
    CHECK(qcom_adreno_sqe_run(s, 64) == QCOM_ADRENO_SQE_HALTED);
    CHECK(buffered(s, 1) == 1 && f.reads == 1 &&
          qcom_adreno_sqe_steps(s) == steps);
    qcom_adreno_sqe_reset(s);
    CHECK(buffered(s, 1) == 0 && buffered(s, 2) == 0 &&
          qcom_adreno_sqe_run(s, 1) == QCOM_ADRENO_SQE_HALTED);
    qcom_adreno_sqe_start(s, CODE_BASE);
    CHECK(buffered(s, 1) == 0);
    run_to(s, f.words);
    CHECK(buffered(s, 1) == 1 && f.reads == 2);
    qcom_adreno_sqe_start(s, CODE_BASE);
    CHECK(buffered(s, 1) == 0 && buffered(s, 2) == 0);
    qcom_adreno_sqe_free(s);
}

static void mrb_setup(Fixture *f, unsigned words)
{
    control(f, 0x018, (uint32_t)f->data_base);
    control(f, 0x019, f->data_base >> 32);
    control(f, 0x01a, words);
}

static uint32_t memory_read(unsigned dst, bool peek)
{
    return 0x981d0006u | dst << 11 | (peek ? 0x100 : 0);
}

static void mrb_cursor(const QcomAdrenoSqe *s, uint64_t address, uint32_t words)
{
    CHECK(qcom_adreno_sqe_control(s, 0x018) == (uint32_t)address);
    CHECK(qcom_adreno_sqe_control(s, 0x019) == address >> 32);
    CHECK(qcom_adreno_sqe_control(s, 0x01a) == words);
}

static void mrb_peek_consume_carry(void)
{
    Fixture f;
    initialize(&f);
    f.data_base = UINT64_C(0xfffffffc);
    mrb_setup(&f, 2);
    emit(&f, memory_read(3, true));
    unsigned peek_pc = f.words;
    emit(&f, memory_read(4, false));
    unsigned first_pc = f.words;
    emit(&f, memory_read(5, false));
    unsigned consumed_pc = f.words;
    emit(&f, memory_read(6, false)); /* Zero remaining words must not read DMA. */
    QcomAdrenoSqe *s = create(&f);
    qcom_adreno_sqe_start(s, CODE_BASE);
    run_to(s, peek_pc);
    mrb_cursor(s, f.data_base, 2);
    CHECK(f.attempts == 1 && f.reads == 1 &&
          qcom_adreno_sqe_gpr(s, 3) == f.data[0]);
    unsigned attempts = f.attempts, fetches = f.instruction_reads;
    uint64_t steps = qcom_adreno_sqe_steps(s);
    for (unsigned i = 0; i < 16; i++) {
        mrb_cursor(s, f.data_base, 2);
    }
    CHECK(f.attempts == attempts && f.instruction_reads == fetches &&
          qcom_adreno_sqe_pc(s) == peek_pc &&
          qcom_adreno_sqe_steps(s) == steps);
    run_to(s, first_pc);
    mrb_cursor(s, UINT64_C(0x100000000), 1);
    CHECK(f.attempts == 2 && f.reads == 2 &&
          qcom_adreno_sqe_gpr(s, 4) == f.data[0]);
    run_to(s, consumed_pc);
    mrb_cursor(s, UINT64_C(0x100000004), 0);
    CHECK(f.attempts == 3 && f.reads == 3 &&
          qcom_adreno_sqe_gpr(s, 5) == f.data[1]);
    CHECK(qcom_adreno_sqe_run(s, 1) == QCOM_ADRENO_SQE_FAULT);
    CHECK(strstr(qcom_adreno_sqe_fault(s), "without requested words") != NULL);
    mrb_cursor(s, UINT64_C(0x100000004), 0);
    CHECK(f.attempts == 3 && qcom_adreno_sqe_gpr(s, 6) == 0);
    qcom_adreno_sqe_free(s);
}

static void mrb_fault_prefix(void)
{
    for (unsigned committed = 0; committed <= 1; committed++) {
        Fixture f;
        initialize(&f);
        f.data_base = UINT64_C(0xfffffffc);
        f.deny = f.data_base + committed * 4;
        mrb_setup(&f, 2);
        immediate(&f, 3, 0xdeadbeef);
        immediate(&f, 4, 0xfeedcafe);
        emit(&f, memory_read(3, false));
        emit(&f, memory_read(4, false));
        QcomAdrenoSqe *s = create(&f);
        qcom_adreno_sqe_start(s, CODE_BASE);
        CHECK(qcom_adreno_sqe_run(s, 64) == QCOM_ADRENO_SQE_FAULT);
        CHECK(strstr(qcom_adreno_sqe_fault(s), "DMA read fault") != NULL);
        mrb_cursor(s, f.data_base + committed * 4, 2 - committed);
        CHECK(f.reads == committed && f.attempts == committed + 1);
        CHECK(qcom_adreno_sqe_gpr(s, 3) ==
              (committed ? f.data[0] : 0xdeadbeef));
        CHECK(qcom_adreno_sqe_gpr(s, 4) == 0xfeedcafe);
        uint64_t steps = qcom_adreno_sqe_steps(s);
        for (unsigned i = 0; i < 16; i++) {
            mrb_cursor(s, f.data_base + committed * 4, 2 - committed);
        }
        CHECK(qcom_adreno_sqe_run(s, 64) == QCOM_ADRENO_SQE_FAULT);
        CHECK(f.attempts == committed + 1 &&
              qcom_adreno_sqe_steps(s) == steps);
        qcom_adreno_sqe_reset(s);
        mrb_cursor(s, 0, 0);
        qcom_adreno_sqe_free(s);
    }
}

static void mrb_halt_reset_start(void)
{
    Fixture f;
    initialize(&f);
    f.data_base = UINT64_C(0xfffffffc);
    mrb_setup(&f, 2);
    emit(&f, memory_read(3, true));
    QcomAdrenoSqe *s = create(&f);
    mrb_cursor(s, 0, 0);
    qcom_adreno_sqe_start(s, CODE_BASE);
    run_to(s, f.words);
    mrb_cursor(s, f.data_base, 2);
    CHECK(f.reads == 1);
    qcom_adreno_sqe_halt(s);
    uint64_t steps = qcom_adreno_sqe_steps(s);
    CHECK(qcom_adreno_sqe_run(s, 64) == QCOM_ADRENO_SQE_HALTED);
    mrb_cursor(s, f.data_base, 2);
    CHECK(f.reads == 1 && qcom_adreno_sqe_steps(s) == steps);
    qcom_adreno_sqe_reset(s);
    mrb_cursor(s, 0, 0);
    qcom_adreno_sqe_start(s, CODE_BASE);
    mrb_cursor(s, 0, 0);
    run_to(s, f.words);
    CHECK(f.reads == 2);
    mrb_cursor(s, f.data_base, 2);
    qcom_adreno_sqe_start(s, CODE_BASE);
    mrb_cursor(s, 0, 0);
    qcom_adreno_sqe_free(s);
}

int main(void)
{
    puts("1..8");
    cold_invalid();
    puts("ok 1 - cold-invalid");
    ownership_progress();
    puts("ok 2 - ib-ownership-progress");
    five_word_preflight();
    puts("ok 3 - five-word-preflight");
    failed_prefix();
    puts("ok 4 - failed-prefix-retention");
    halt_reset_start();
    puts("ok 5 - halt-reset-start");
    mrb_peek_consume_carry();
    puts("ok 6 - mrb-peek-consume-carry");
    mrb_fault_prefix();
    puts("ok 7 - mrb-fault-prefix");
    mrb_halt_reset_start();
    puts("ok 8 - mrb-halt-reset-start");
    return 0;
}
