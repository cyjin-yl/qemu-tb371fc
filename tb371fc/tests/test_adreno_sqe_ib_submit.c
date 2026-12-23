/* SPDX-License-Identifier: MIT */
/*
 * IB01: controls 0x0ad, 0x023, 0x057 and 0x072 of the SQE. The programs are
 * written for this test from tb371fc/docs/a650-sqe-ib-submit.md; they are not
 * firmware and say nothing about physical control semantics.
 */
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "hw/arm/qcom-adreno-sqe.h"

typedef struct Program {
    uint32_t code[16];
    unsigned words;
} Program;

enum { IB1_DWORDS = 0x12, STATUS = 0x23, IB2_DWORDS = 0x16, PEEK = 0x57,
       SWITCH = 0x70, ENABLE = 0x71, TRIGGER = 0x72, FLAG = 0xad,
       REASON = 0x121 };

static int instruction(void *opaque, uint64_t address, uint32_t *value)
{
    const Program *p = opaque;

    /* Past the end: waitin; mov $01, $data, which waits on the empty ring. */
    *value = address / 4 < p->words ? p->code[address / 4] :
             address / 4 == p->words ? 0xd8000000 : 0x981f0806;
    return 0;
}

static int empty_ring(void *opaque, bool peek, uint32_t *value)
{
    (void)opaque; (void)peek; (void)value;
    return 0;
}

static void set(Program *p, unsigned control, uint32_t value)
{
    assert(value <= 0xffff && p->words + 2 <= 16);
    p->code[p->words++] = 17u << 27 | 2u << 16 | value;   /* mov $02, value */
    p->code[p->words++] = 21u << 27 | 2u << 16 | control; /* cwrite $02 */
}

static void get(Program *p, unsigned gpr, unsigned control)
{
    assert(p->words < 16);
    p->code[p->words++] = 23u << 27 | gpr << 16 | control; /* cread */
}

static QcomAdrenoSqe *run(Program *p, bool policy, const char *stop)
{
    const QcomAdrenoSqeOps ops = {
        .instr_read32 = instruction, .fifo_read32 = empty_ring,
        .ib_submit_reference = policy,
    };
    QcomAdrenoSqe *s = qcom_adreno_sqe_new(&ops, p);
    QcomAdrenoSqeResult result;

    assert(s);
    qcom_adreno_sqe_start(s, 0);
    result = qcom_adreno_sqe_run(s, 64);
    if (stop) {
        assert(result == QCOM_ADRENO_SQE_FAULT);
        assert(!strcmp(qcom_adreno_sqe_fault(s), stop));
    } else {
        assert(!*qcom_adreno_sqe_fault(s));
        assert(result == QCOM_ADRENO_SQE_WAIT_INPUT);
    }
    return s;
}

#define STOP(policy, message, ...) do { \
    Program p = { .words = 0 }; \
    __VA_ARGS__; \
    qcom_adreno_sqe_free(run(&p, policy, "unimplemented hardware control " \
                             message)); \
} while (0)

int main(void)
{
    /* Each low status bit follows that level's own remaining fetch size. */
    for (unsigned busy = 0; busy < 4; busy++) {
        Program p = { .words = 0 };
        QcomAdrenoSqe *s;

        set(&p, FLAG, 0);
        set(&p, IB1_DWORDS, busy & 1 ? 60 : 0);
        set(&p, IB2_DWORDS, busy & 2 ? 7 : 0);
        get(&p, 3, STATUS);
        get(&p, 4, PEEK);
        s = run(&p, true, NULL);
        assert(qcom_adreno_sqe_gpr(s, 3) == (busy ^ 3));
        assert(qcom_adreno_sqe_gpr(s, 4) == 0);
        qcom_adreno_sqe_free(s);
    }
    {
        Program p = { .words = 0 };

        set(&p, ENABLE, 1);
        set(&p, TRIGGER, 1);
        qcom_adreno_sqe_free(run(&p, true, NULL));
    }

    /* Default off: every control keeps its unknown-control fault. */
    STOP(false, "write 0xad", set(&p, FLAG, 0));
    STOP(false, "read 0x23", get(&p, 3, STATUS));
    STOP(false, "read 0x57", get(&p, 3, PEEK));
    STOP(false, "write 0x72", set(&p, ENABLE, 1); set(&p, TRIGGER, 1));

    /* On: only the analysed use is accepted. */
    STOP(true, "write 0xad", set(&p, FLAG, 2));
    STOP(true, "read 0x23", get(&p, 3, STATUS));
    STOP(true, "write 0x57", set(&p, FLAG, 0); set(&p, PEEK, 3));
    STOP(true, "write 0x72", set(&p, TRIGGER, 1));
    STOP(true, "write 0x72", set(&p, ENABLE, 1); set(&p, TRIGGER, 0));
    STOP(true, "write 0x72", set(&p, ENABLE, 1); set(&p, SWITCH, 1);
         set(&p, TRIGGER, 1));
    STOP(true, "write 0x72", set(&p, ENABLE, 1); set(&p, SWITCH, 4);
         set(&p, TRIGGER, 1));
    STOP(true, "write 0x72", set(&p, ENABLE, 1); set(&p, REASON, 2);
         set(&p, TRIGGER, 1));
    STOP(true, "read 0x72", get(&p, 3, TRIGGER));
    puts("PASS SQE IB01 controls: accepted and refused uses");
    return 0;
}
