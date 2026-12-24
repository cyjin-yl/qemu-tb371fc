/* SPDX-License-Identifier: MIT */
/* Run native SQE instructions and exact captured command-handler words.
 * These tests do not stand in for KGSL, secure firmware, or Android rendering.
 */
#include <assert.h>
#include <stdint.h>
#include <stdbool.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include "hw/arm/qcom-adreno-sqe.h"

typedef struct Fixture {
    uint32_t code[16384], regs[0x1000], queue[64], output[16];
    unsigned code_words, queue_len, queue_pos, writes, reads;
    uint64_t output_base, deny_read_address;
    bool deny_write, deny_instruction, deny_read;
} Fixture;

static int read_memory(void *opaque, uint64_t address, uint32_t *value)
{
    Fixture *f = opaque;
    if (address >= 0x1000 && address < 0x1000 + 4 * f->code_words) {
        *value = f->code[(address - 0x1000) / 4];
        return 0;
    }
    if (address >= f->output_base &&
        address < f->output_base + sizeof(f->output)) {
        if (f->deny_read || address == f->deny_read_address) {
            return -1;
        }
        f->reads++;
        *value = f->output[(address - f->output_base) / 4];
        return 0;
    }
    return -1;
}

static int write_memory(void *opaque, uint64_t address, uint32_t value)
{
    Fixture *f = opaque;
    if (f->deny_write || address < f->output_base ||
        address >= f->output_base + sizeof(f->output)) {
        return -1;
    }
    f->output[(address - f->output_base) / 4] = value;
    f->writes++;
    return 0;
}

static int read_instruction(void *opaque, uint64_t address, uint32_t *value)
{
    Fixture *f = opaque;
    return f->deny_instruction ? -1 : read_memory(opaque, address, value);
}

static int read_register(void *opaque, uint32_t reg, uint32_t *value)
{
    Fixture *f = opaque;
    if (reg == 0x830 || reg == 0x831 || reg == 0x8c1 ||
        reg == 0x8c2 || reg == 0x841 || (reg >= 0x883 && reg <= 0x88a)) {
        *value = f->regs[reg];
        return 0;
    }
    return -1;
}

static int write_register(void *opaque, uint32_t reg, uint32_t value)
{
    Fixture *f = opaque;
    if (reg == 0x8c1 || reg == 0x8c2 || (reg >= 0x883 && reg <= 0x88a)) {
        f->regs[reg] = value;
        return 0;
    }
    return -1;
}

static int read_fifo(void *opaque, bool peek, uint32_t *value)
{
    Fixture *f = opaque;
    if (f->queue_pos == f->queue_len) {
        return 0;
    }
    *value = f->queue[f->queue_pos];
    if (!peek) {
        f->queue_pos++;
    }
    return 1;
}

static const QcomAdrenoSqeOps ops = {
    .instr_read32 = read_instruction,
    .mem_read32 = read_memory, .mem_write32 = write_memory,
    .gpu_read32 = read_register, .gpu_write32 = write_register,
    .gpu_user_write32 = write_register,
    .fifo_read32 = read_fifo,
};

static unsigned parity(uint32_t v)
{
    unsigned ones = 0;
    while (v) {
        ones += v & 1;
        v >>= 1;
    }
    return (ones & 1) ^ 1;
}

static uint32_t packet7(unsigned opcode, unsigned size)
{
    return 0x70000000u | opcode << 16 | parity(opcode) << 23 |
           size | parity(size) << 15;
}

static void check_result(QcomAdrenoSqe *s, QcomAdrenoSqeResult expected)
{
    QcomAdrenoSqeResult actual = qcom_adreno_sqe_run(s, 100000);
    if (actual != expected) {
        fprintf(stderr, "result=%d expected=%d PC=0x%x word=0x%x error=%s\n",
                actual, expected, qcom_adreno_sqe_pc(s),
                qcom_adreno_sqe_instruction(s), qcom_adreno_sqe_fault(s));
        abort();
    }
}

static unsigned firmware_table(const uint32_t *fw, unsigned opcode)
{
    uint32_t value = fw[1];
    unsigned offset = ((value << 8) | (value >> 24)) >> 6;
    return fw[offset / 4 + opcode];
}

static void command_fixture(Fixture *f, const uint32_t *fw)
{
    memset(f, 0, sizeof(*f));
    f->code_words = 0x80;
    /* Install actual command-handler entry points, then native WAITIN. */
    f->code[0] = 0x8802003d; /* mov $02, CP_MEM_WRITE */
    f->code[1] = 0xa8020060; /* cwrite $02, PACKET_TABLE_WRITE_ADDR */
    f->code[2] = 0x88020040; /* mov $02, handler PC */
    f->code[3] = 0xa8020061; /* cwrite $02, PACKET_TABLE_WRITE */
    f->code[4] = 0x88020004; /* PKT4 */
    f->code[5] = 0xa8020060;
    f->code[6] = 0x88020050;
    f->code[7] = 0xa8020061;
    f->code[8] = 0xd8000000; /* waitin */
    f->code[9] = 0x981f0806; /* mov $01, $data */
    memcpy(f->code + 0x40, fw + firmware_table(fw, 0x3d), 8 * 4);
    memcpy(f->code + 0x50, fw + firmware_table(fw, 4), 4 * 4);
}

static void check_memory_command(const uint32_t *fw, uint64_t address,
                                 unsigned count, bool deny)
{
    Fixture f;
    command_fixture(&f, fw);
    f.output_base = address;
    f.deny_write = deny;
    f.queue[0] = packet7(0x3d, count + 2);
    f.queue[1] = address;
    f.queue[2] = address >> 32;
    for (unsigned i = 0; i < count; i++) {
        f.queue[3 + i] = 0x12345678u ^ (0x1010101u * i);
    }
    f.queue_len = count + 3;
    QcomAdrenoSqe *s = qcom_adreno_sqe_new(&ops, &f);
    assert(s);
    qcom_adreno_sqe_start(s, 0x1000);
    check_result(s, deny ? QCOM_ADRENO_SQE_FAULT : QCOM_ADRENO_SQE_WAIT_INPUT);
    if (deny) {
        assert(f.writes == 0 && strstr(qcom_adreno_sqe_fault(s), "DMA write"));
    } else {
        assert(f.writes == count && f.queue_pos == f.queue_len);
        for (unsigned i = 0; i < count; i++) {
            assert(f.output[i] == f.queue[3 + i]);
        }
        assert(f.output[count] == 0); /* No extra write on odd XMOV tails. */
        uint64_t steps = qcom_adreno_sqe_steps(s);
        check_result(s, QCOM_ADRENO_SQE_WAIT_INPUT);
        assert(qcom_adreno_sqe_steps(s) == steps && f.writes == count);
    }
    printf("CP_MEM_WRITE address=0x%llx dwords=%u deny=%u passed\n",
           (unsigned long long)address, count, deny);
    qcom_adreno_sqe_free(s);
}

static void check_native_boot_boundary(const uint32_t *fw, unsigned words)
{
    Fixture f = {0};
    assert(words < sizeof(f.code) / 4);
    memcpy(f.code, fw, words * 4);
    f.code_words = words;
    f.regs[0x830] = 0x1000;
    QcomAdrenoSqe *s = qcom_adreno_sqe_new(&ops, &f);
    qcom_adreno_sqe_start(s, 0x1000);
    check_result(s, QCOM_ADRENO_SQE_FAULT);
    assert(strstr(qcom_adreno_sqe_fault(s), "SETSECURE"));
    assert(qcom_adreno_sqe_packet_pc(s, 0x3d) == firmware_table(fw, 0x3d));
    assert(qcom_adreno_sqe_packet_pc(s, 0x53) == firmware_table(fw, 0x53));
    printf("CAPTURED_FIRMWARE version=0x%x steps=%llu boundary_PC=0x%x: %s\n",
           fw[0], (unsigned long long)qcom_adreno_sqe_steps(s),
           qcom_adreno_sqe_pc(s), qcom_adreno_sqe_fault(s));
    qcom_adreno_sqe_free(s);
}

static void check_type4_and_bad_packet(const uint32_t *fw)
{
    Fixture f;
    command_fixture(&f, fw);
    unsigned reg = 0x883, count = 3;
    f.queue[0] = 0x40000000 | (reg << 8) | (parity(reg) << 27) |
                 count | (parity(count) << 7);
    f.queue[1] = 0xaabbccdd;
    f.queue[2] = 0xdeadbeef;
    f.queue[3] = 0x65065065;
    f.queue_len = 4;
    QcomAdrenoSqe *s = qcom_adreno_sqe_new(&ops, &f);
    qcom_adreno_sqe_start(s, 0x1000);
    check_result(s, QCOM_ADRENO_SQE_WAIT_INPUT);
    for (unsigned i = 0; i < count; i++) {
        assert(f.regs[reg + i] == f.queue[i + 1]);
    }
    command_fixture(&f, fw);
    f.queue[0] = packet7(0x3d, 3) ^ (1 << 15); /* Bad count parity. */
    f.queue_len = 1;
    qcom_adreno_sqe_start(s, 0x1000);
    check_result(s, QCOM_ADRENO_SQE_FAULT);
    assert(strstr(qcom_adreno_sqe_fault(s), "PM4 header"));
    assert(f.writes == 0);
    command_fixture(&f, fw);
    f.deny_instruction = true;
    qcom_adreno_sqe_start(s, 0x1000);
    check_result(s, QCOM_ADRENO_SQE_FAULT);
    assert(strstr(qcom_adreno_sqe_fault(s), "instruction fetch"));
    assert(qcom_adreno_sqe_steps(s) == 0 && f.queue_pos == 0);
    command_fixture(&f, fw);
    f.code[0] = 0xb8020099; /* cread $02, unknown hardware control. */
    qcom_adreno_sqe_start(s, 0x1000);
    check_result(s, QCOM_ADRENO_SQE_FAULT);
    assert(strstr(qcom_adreno_sqe_fault(s), "unimplemented hardware control"));
    assert(f.writes == 0 && qcom_adreno_sqe_gpr(s, 2) == 0);
    qcom_adreno_sqe_free(s);
    puts("PKT4 writes, malformed PM4 rejection and fetch permission fault passed");
}

static void check_native_control_and_protection(void)
{
    Fixture f = {0};
    f.code_words = 8;
    f.code[0] = 0x88020100; /* mov $02, 0x100 */
    f.code[1] = 0xa8424001; /* cwrite $02, [$02 + 1]! */
    f.code[2] = 0xd8000000;
    f.code[3] = 0x981f0806;
    QcomAdrenoSqe *s = qcom_adreno_sqe_new(&ops, &f);
    qcom_adreno_sqe_start(s, 0x1000);
    check_result(s, QCOM_ADRENO_SQE_WAIT_INPUT);
    assert(qcom_adreno_sqe_gpr(s, 2) == 0x101);
    assert(qcom_adreno_sqe_control(s, 0x101) == 0x100);
    /* Only $addr, never $usraddr, can issue a private NRT pipeline operation. */
    f.code[0] = 0x8b1e00a0; /* mov $usraddr, 0xa0 << 24 */
    qcom_adreno_sqe_start(s, 0x1000);
    check_result(s, QCOM_ADRENO_SQE_FAULT);
    assert(strstr(qcom_adreno_sqe_fault(s), "private pipeline"));
    assert(f.writes == 0);
    /* Repeat with REM=0 is still a branch delay slot, not a lost branch. */
    memset(f.code, 0, sizeof(f.code));
    f.code[0] = 0xc8000004; /* jump PC4 */
    f.code[1] = 0x8c020123; /* (rep)mov $02,0x123; reset REM=0 */
    f.code[2] = 0; /* Illegal if the pending branch is lost. */
    f.code[4] = 0xd8000000;
    f.code[5] = 0x981f0806;
    qcom_adreno_sqe_start(s, 0x1000);
    check_result(s, QCOM_ADRENO_SQE_WAIT_INPUT);
    assert(qcom_adreno_sqe_pc(s) == 5 && qcom_adreno_sqe_gpr(s, 2) == 0);
    memset(f.code, 0, sizeof(f.code));
    f.code[0] = 0x881c0003; /* mov $rem,3 */
    f.code[1] = 0xc8000004; /* jump PC5 */
    f.code[2] = 0x8c020123; /* Entire repeat is the branch delay instruction. */
    f.code[5] = 0xd8000000;
    f.code[6] = 0x981f0806;
    qcom_adreno_sqe_start(s, 0x1000);
    assert(qcom_adreno_sqe_run(s, 3) == QCOM_ADRENO_SQE_RUNNABLE);
    assert(qcom_adreno_sqe_pc(s) == 2 && qcom_adreno_sqe_gpr(s, 28) == 2);
    check_result(s, QCOM_ADRENO_SQE_WAIT_INPUT);
    assert(qcom_adreno_sqe_pc(s) == 6 && qcom_adreno_sqe_gpr(s, 28) == 0);
    assert(qcom_adreno_sqe_gpr(s, 2) == 0x123);
    qcom_adreno_sqe_free(s);
    puts("native preincrement, branch delay and private-pipeline protection passed");
}

static void check_draw_state_ram(const uint32_t *fw)
{
    Fixture f = {0};
    f.code_words = 0x80;
    f.code[0] = 0x88020043; /* CP_SET_DRAW_STATE */
    f.code[1] = 0xa8020060;
    f.code[2] = 0x88020040;
    f.code[3] = 0xa8020061;
    f.code[4] = 0x8802007f; /* Inspection-only test packet. */
    f.code[5] = 0xa8020060;
    f.code[6] = 0x88020050;
    f.code[7] = 0xa8020061;
    f.code[8] = 0x88140000; /* mov $14, 0: deferred state updates. */
    f.code[9] = 0xd8000000;
    f.code[10] = 0x981f0806;
    /* Unmodified captured handler, including its native (rep)(sds2). */
    memcpy(f.code + 0x40, fw + firmware_table(fw, 0x43), 4 * 4);
    f.code[0x50] = 0xa81f0041; /* cwrite $data, DRAW_STATE_SEL */
    f.code[0x51] = 0xb8020047; /* cread $02, DRAW_STATE_HDR */
    f.code[0x52] = 0xb8030045;
    f.code[0x53] = 0xb8040046;
    f.code[0x54] = 0xb8050042; /* Previous per-group execution cursor. */
    f.code[0x55] = 0xb8060043;
    f.code[0x56] = 0xb8070044;
    f.code[0x57] = 0xa81f0042;
    f.code[0x58] = 0xa81f0043;
    f.code[0x59] = 0xa81f0044;
    f.code[0x5a] = 0xd8000000;
    f.code[0x5b] = 0x981f0806;
    f.queue[0] = packet7(0x43, 6);
    f.queue[1] = (3u << 24) | (7u << 20) | 19;
    f.queue[2] = 0x9000;
    f.queue[3] = 1;
    f.queue[4] = (31u << 24) | (4u << 20) | 27;
    f.queue[5] = 0xa000;
    f.queue[6] = 2;
    f.queue_len = 3; /* A partial group must not expose an invented base. */
    QcomAdrenoSqe *s = qcom_adreno_sqe_new(&ops, &f);
    qcom_adreno_sqe_start(s, 0x1000);
    check_result(s, QCOM_ADRENO_SQE_WAIT_INPUT);
    assert(qcom_adreno_sqe_control(s, 0x49) == 0);
    f.queue_len = 7;
    check_result(s, QCOM_ADRENO_SQE_WAIT_INPUT);
    assert(qcom_adreno_sqe_control(s, 0x49) == ((1u << 3) | (1u << 31)));
    for (unsigned n = 0; n < 3; n++) {
        unsigned at = f.queue_len, group = n == 1 ? 31 : 3;
        f.queue[at] = packet7(0x7f, 4);
        f.queue[at + 1] = group;
        f.queue[at + 2] = 0xb000 + group * 4;
        f.queue[at + 3] = 3;
        f.queue[at + 4] = group;
        f.queue_len += 5;
        check_result(s, QCOM_ADRENO_SQE_WAIT_INPUT);
        assert(qcom_adreno_sqe_gpr(s, 2) ==
               (group == 3 ? 0x70013u : 0x4001bu));
        assert(qcom_adreno_sqe_gpr(s, 3) == (group == 3 ? 0x9000u : 0xa000u));
        assert(qcom_adreno_sqe_gpr(s, 4) == (group == 3 ? 1u : 2u));
        assert(qcom_adreno_sqe_gpr(s, 5) == (n == 2 ? 0xb00cu : 0u));
        assert(qcom_adreno_sqe_gpr(s, 6) == (n == 2 ? 3u : 0u));
        assert(qcom_adreno_sqe_gpr(s, 7) == (n == 2 ? 3u : 0u));
    }
    /* DISABLE_ALL_GROUPS empties every group, not only the named one. */
    f.queue[f.queue_len] = packet7(0x43, 3);
    f.queue[f.queue_len + 1] = 1u << 18;
    f.queue[f.queue_len + 2] = 0;
    f.queue[f.queue_len + 3] = 0;
    f.queue_len += 4;
    check_result(s, QCOM_ADRENO_SQE_WAIT_INPUT);
    assert(qcom_adreno_sqe_control(s, 0x49) == 0);
    assert(qcom_adreno_sqe_control(s, 0x47) == 0);
    /* Group scheduling is separate from explicitly selected SDS DMA fetches. */
    f.code[0] = 0xb8020048;
    qcom_adreno_sqe_start(s, 0x1000);
    check_result(s, QCOM_ADRENO_SQE_FAULT);
    assert(strstr(qcom_adreno_sqe_fault(s), "unimplemented hardware control"));
    assert(f.writes == 0);
    qcom_adreno_sqe_free(s);
    puts("captured CP_SET_DRAW_STATE: native banked RAM, 64-bit bases and partial input passed");
}

/* Native instructions, not direct writes into interpreter private state. */
static void set_control(Fixture *f, unsigned reg, uint32_t value)
{
    unsigned at = f->code_words;
    f->code[at++] = 0x8a020000u | (value >> 16); /* mov $02, hi << 16 */
    f->code[at++] = 0x30420000u | (value & 0xffff); /* or $02, $02, lo */
    f->code[at++] = 0xa8020000u | reg; /* cwrite $02, @reg */
    f->code_words = at;
}

static void check_draw_state_queue(void)
{
    Fixture f = {0};
    f.output_base = UINT64_C(0x1fffffffc);
    f.output[0] = 0xdecafbad;
    f.output[1] = 0x650c0ffe;
    f.output[2] = 0xa650a650;
    set_control(&f, 0x041, 3);
    set_control(&f, 0x042, 0xfffffffc);
    set_control(&f, 0x043, 1);
    set_control(&f, 0x044, 2);
    set_control(&f, 0x041, 31);
    set_control(&f, 0x042, 4);
    set_control(&f, 0x043, 2);
    set_control(&f, 0x044, 1);
    set_control(&f, 0x041, 3);
    set_control(&f, 0x054, 3);
    f.code[f.code_words++] = 0x981f1806; /* mov $03, $data */
    f.code[f.code_words++] = 0xb8060042; /* cread $06, @SDS_BASE */
    f.code[f.code_words++] = 0xb8070043;
    set_control(&f, 0x041, 31);
    f.code[f.code_words++] = 0x981f2006; /* mov $04, $data */
    f.code[f.code_words++] = 0xb8080044; /* cread $08, @SDS_DWORDS */
    set_control(&f, 0x041, 3);
    f.code[f.code_words++] = 0x981f2806; /* mov $05, $data */
    f.code[f.code_words++] = 0xb8090042;
    f.code[f.code_words++] = 0xb80a0043;
    f.code[f.code_words++] = 0xb80b0044;
    set_control(&f, 0x054, 0);
    f.code[f.code_words++] = 0xd8000000;
    f.code[f.code_words++] = 0x981f0806;

    QcomAdrenoSqe *s = qcom_adreno_sqe_new(&ops, &f);
    qcom_adreno_sqe_start(s, 0x1000);
    check_result(s, QCOM_ADRENO_SQE_WAIT_INPUT);
    assert(qcom_adreno_sqe_gpr(s, 3) == f.output[0]);
    assert(qcom_adreno_sqe_gpr(s, 4) == f.output[2]);
    assert(qcom_adreno_sqe_gpr(s, 5) == f.output[1]);
    assert(qcom_adreno_sqe_gpr(s, 6) == 0);
    assert(qcom_adreno_sqe_gpr(s, 7) == 2);
    assert(qcom_adreno_sqe_gpr(s, 8) == 0);
    assert(qcom_adreno_sqe_gpr(s, 9) == 4);
    assert(qcom_adreno_sqe_gpr(s, 10) == 2);
    assert(qcom_adreno_sqe_gpr(s, 11) == 0);
    assert(f.writes == 0 && f.queue_pos == 0);
    /* A denied SDS read must not retire a word or advance its saved cursor. */
    f.deny_read = true;
    qcom_adreno_sqe_start(s, 0x1000);
    check_result(s, QCOM_ADRENO_SQE_FAULT);
    assert(strstr(qcom_adreno_sqe_fault(s), "DMA read fault at 0x1fffffffc"));
    assert(qcom_adreno_sqe_control(s, 0x042) == 0xfffffffc);
    assert(qcom_adreno_sqe_control(s, 0x043) == 1);
    assert(qcom_adreno_sqe_control(s, 0x044) == 2);
    assert(qcom_adreno_sqe_gpr(s, 3) == 0 && f.queue_pos == 0);
    /* Empty SDS must not read the RB or the adjacent group's words. */
    memset(&f, 0, sizeof(f));
    set_control(&f, 0x054, 3);
    f.code[f.code_words++] = 0x981f1806;
    f.queue[0] = 0x12345678;
    f.queue_len = 1;
    qcom_adreno_sqe_start(s, 0x1000);
    check_result(s, QCOM_ADRENO_SQE_FAULT);
    assert(strstr(qcom_adreno_sqe_fault(s), "underflow at level 3"));
    assert(f.queue_pos == 0 && qcom_adreno_sqe_gpr(s, 3) == 0);
    memset(&f, 0, sizeof(f));
    set_control(&f, 0x054, 4);
    qcom_adreno_sqe_start(s, 0x1000);
    check_result(s, QCOM_ADRENO_SQE_FAULT);
    assert(strstr(qcom_adreno_sqe_fault(s), "invalid indirect-buffer level 4"));
    assert(qcom_adreno_sqe_control(s, 0x054) == 0);
    qcom_adreno_sqe_free(s);
    puts("native SDS queue: group cursors, 64-bit carry, DMA denial and underflow passed");
}

static uint32_t read_data(unsigned reg, bool peek)
{
    return 0x981f0006u | reg << 11 | (peek ? 0x100 : 0);
}

static void check_input_fifo_ownership(void)
{
    Fixture f = {0};
    f.output_base = UINT64_C(0x100010000);
    for (unsigned n = 0; n < 5; n++) {
        f.output[n] = 0xa6500000u | n;
    }
    f.queue[0] = 0x12345678;
    f.queue_len = 1;
    set_control(&f, 0x041, 3);
    set_control(&f, 0x042, 0x10000);
    set_control(&f, 0x043, 1);
    set_control(&f, 0x044, 2);
    set_control(&f, 0x041, 31);
    set_control(&f, 0x042, 0x10008);
    set_control(&f, 0x043, 1);
    set_control(&f, 0x044, 1);
    set_control(&f, 0x010, 0x1000c);
    set_control(&f, 0x011, 1);
    set_control(&f, 0x012, 1);
    set_control(&f, 0x014, 0x10010);
    set_control(&f, 0x015, 1);
    set_control(&f, 0x016, 1);
    f.code[f.code_words++] = read_data(3, true); /* Peek RB. */
    set_control(&f, 0x041, 3);
    set_control(&f, 0x054, 3);
    f.code[f.code_words++] = read_data(4, true); /* Peek SDS group 3. */
    set_control(&f, 0x041, 31);
    f.code[f.code_words++] = read_data(5, false);
    set_control(&f, 0x054, 1);
    f.code[f.code_words++] = read_data(6, true); /* Peek IB1. */
    set_control(&f, 0x054, 2);
    f.code[f.code_words++] = read_data(7, false);
    set_control(&f, 0x054, 1);
    f.code[f.code_words++] = read_data(8, false);
    set_control(&f, 0x054, 3);
    set_control(&f, 0x041, 3);
    f.code[f.code_words++] = read_data(9, false);
    f.code[f.code_words++] = read_data(10, false);
    set_control(&f, 0x054, 0);
    f.code[f.code_words++] = read_data(11, false);
    f.code[f.code_words++] = 0xd8000000;
    f.code[f.code_words++] = 0x981f0806;
    QcomAdrenoSqe *s = qcom_adreno_sqe_new(&ops, &f);
    qcom_adreno_sqe_start(s, 0x1000);
    check_result(s, QCOM_ADRENO_SQE_WAIT_INPUT);
    const uint32_t expected[] = {
        0x12345678, 0xa6500000, 0xa6500002, 0xa6500003, 0xa6500004,
        0xa6500003, 0xa6500000, 0xa6500001, 0x12345678,
    };
    for (unsigned n = 0; n < sizeof(expected) / sizeof(expected[0]); n++) {
        assert(qcom_adreno_sqe_gpr(s, 3 + n) == expected[n]);
    }
    assert(f.queue_pos == 1 && f.reads == 5);
    qcom_adreno_sqe_free(s);
    puts("peeked RB/IB/SDS words retain their source across level/group switches");
}

static void check_sds_waitin_and_partial_fault(void)
{
    Fixture f = {0};
    f.output_base = UINT64_C(0x100010000);
    f.output[0] = packet7(0x7f, 1);
    f.output[1] = 0x650c0ffe;
    set_control(&f, 0x060, 0x7f);
    set_control(&f, 0x061, 0x100);
    set_control(&f, 0x060, 0x0a); /* IN_IB_END */
    set_control(&f, 0x061, 0x110);
    set_control(&f, 0x042, 0x10000);
    set_control(&f, 0x043, 1);
    set_control(&f, 0x044, 2);
    set_control(&f, 0x054, 3);
    f.code[f.code_words++] = 0xd8000000;
    f.code[f.code_words++] = 0x981f0806;
    f.code[0x100] = read_data(3, false);
    f.code[0x101] = 0xd8000000;
    f.code[0x102] = 0x981f0806;
    f.code[0x110] = 0x88020000;
    f.code[0x111] = 0xa8020054; /* Return to RB after actual SDS exhaustion. */
    f.code[0x112] = 0xd8000000;
    f.code[0x113] = 0x981f0806;
    f.code_words = 0x114;
    QcomAdrenoSqe *s = qcom_adreno_sqe_new(&ops, &f);
    qcom_adreno_sqe_start(s, 0x1000);
    check_result(s, QCOM_ADRENO_SQE_WAIT_INPUT);
    assert(qcom_adreno_sqe_gpr(s, 3) == f.output[1]);
    assert(f.reads == 2 && qcom_adreno_sqe_control(s, 0x044) == 0);
    assert(qcom_adreno_sqe_control(s, 0x054) == 0);

    memset(&f, 0, sizeof(f));
    f.output_base = UINT64_C(0x100010000);
    f.deny_read_address = f.output_base + 4;
    f.output[0] = (7u << 20) | 1;
    set_control(&f, 0x042, 0x10000);
    set_control(&f, 0x043, 1);
    set_control(&f, 0x044, 3);
    set_control(&f, 0x054, 3);
    f.code[f.code_words++] = 0xa81f204a; /* (sds2)cwrite $data, SET_HDR */
    qcom_adreno_sqe_start(s, 0x1000);
    check_result(s, QCOM_ADRENO_SQE_FAULT);
    assert(strstr(qcom_adreno_sqe_fault(s), "DMA read fault at 0x100010004"));
    assert(f.reads == 1 && qcom_adreno_sqe_control(s, 0x042) == 0x10004);
    assert(qcom_adreno_sqe_control(s, 0x044) == 2);
    assert(qcom_adreno_sqe_control(s, 0x04a) == 0);
    assert(qcom_adreno_sqe_control(s, 0x049) == 0);

    memset(&f, 0, sizeof(f));
    set_control(&f, 0x042, 0xfffffffc);
    set_control(&f, 0x043, 0xffffffff);
    set_control(&f, 0x044, 2);
    set_control(&f, 0x054, 3);
    f.code[f.code_words++] = read_data(3, false);
    qcom_adreno_sqe_start(s, 0x1000);
    check_result(s, QCOM_ADRENO_SQE_FAULT);
    assert(strstr(qcom_adreno_sqe_fault(s), "address overflow at level 3"));
    assert(f.reads == 0 && qcom_adreno_sqe_control(s, 0x044) == 2);
    qcom_adreno_sqe_free(s);
    puts("SDS WAITIN, successful prefetch prefix, and address-wrap rejection passed");
}


int main(int argc, char **argv)
{
    setvbuf(stdout, NULL, _IONBF, 0);
    assert(argc == 2);
    FILE *fp = fopen(argv[1], "rb");
    assert(fp);
    uint32_t firmware[16384];
    size_t words = fread(firmware, 4, 16384, fp);
    assert(!ferror(fp) && feof(fp) && words > 128 && firmware[0] == 0);
    fclose(fp);
    const uint32_t *fw = firmware + 1; /* Same four-byte skip as KGSL. */
    check_native_boot_boundary(fw, words - 1);
    for (unsigned n = 1; n <= 5; n++) {
        check_memory_command(fw, 0x200000, n, false);
    }
    check_memory_command(fw, UINT64_C(0xfffffffc), 3, false);
    check_memory_command(fw, UINT64_C(0x100020000), 3, false);
    check_memory_command(fw, 0x200000, 3, true);
    check_type4_and_bad_packet(fw);
    check_native_control_and_protection();
    check_draw_state_ram(fw);
    check_draw_state_queue();
    check_input_fifo_ownership();
    check_sds_waitin_and_partial_fault();
    puts("PASS: native SQE instruction tests; secure boot and rendering NOT complete");
    return 0;
}
