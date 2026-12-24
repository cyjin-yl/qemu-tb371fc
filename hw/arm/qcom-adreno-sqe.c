/*
 * A650 SQE instruction execution with guest-visible DMA transactions.
 * Instruction encodings and documented semantics follow Mesa's AFUC ISA.
 * Copyright (c) 2021 Google, Inc. (AFUC reference semantics)
 * SPDX-License-Identifier: MIT
 *
 * This is a command microcontroller, not a rasterizer. Pipeline operations,
 * secure transfers, and GPU registers require an implementing device callback.
 * Unknown operations stop at the faulting PC; none generate completion fences.
 */
#ifndef QCOM_ADRENO_SQE_STANDALONE
#include "qemu/osdep.h"
#else
#include <stdlib.h>
#include <string.h>
#include <stdio.h>
#include <stdarg.h>
#endif
#include "hw/arm/qcom-adreno-sqe.h"

enum {
    G_REM = 28, G_ADDR = 29, G_USRADDR = 30, G_DATA = 31,
    C_RB_RPTR = 0x001,
    C_IB1_BASE = 0x010, C_IB1_SIZE = 0x012,
    C_IB2_BASE = 0x014, C_IB2_SIZE = 0x016,
    C_MEM_BASE = 0x018, C_MEM_SIZE = 0x01a,
    C_FETCH_STATUS = 0x023, /* IB01 only; Mesa has no name for it. */
    C_REG_WRITE_ADDR = 0x024, C_REG_WRITE = 0x025,
    C_REG_READ_SIZE = 0x026, C_REG_READ_ADDR = 0x027,
    REG_ADDRESS_MASK = 0x3ffff, REG_FIXED = 0x100000,
    REG_FRONTEND = 0x300000, REG_MODE_MASK = 0x300000,
    C_WFI_INCR = 0x030, C_QUERY_INCR = 0x031, C_FLUSH_INCR = 0x032,
    C_EVENT_TS_INCR = 0x033,
    C_WFI_COUNT = 0x038, C_QUERY_COUNT = 0x039, C_FLUSH_COUNT = 0x03a,
    C_EVENT_TS_COUNT = 0x03b,
    C_DS_SELECT = 0x041, C_SDS_BASE = 0x042, C_SDS_SIZE = 0x044,
    C_DS_BASE = 0x045, C_DS_HEADER = 0x047,
    C_DS_ACTIVE = 0x049, C_DS_SET_HEADER = 0x04a,
    /* Mesa names these for A7xx only, and differently. See draw_queue_*(). */
    C_DS_QUEUE = 0x050, C_DS_QUEUED = 0x051, C_DS_READY = 0x052,
    C_IB_LEVEL = 0x054, C_LOAD_STORE_HI = 0x058,
    C_INPUT_PEEK = 0x057, /* IB01 only; Mesa has no name for it. */
    C_DRAW_CONTROL = 0x05c,
    C_PACKET_ADDR = 0x060, C_PACKET_DATA = 0x061,
    C_SWITCH_CNTL = 0x070, C_PREEMPT_ENABLE = 0x071, C_PREEMPT_TRIGGER = 0x072,
    C_CTRL_0AA = 0x0aa,
    C_IB_FLAG = 0x0ad, /* IB01 only; Mesa has no name for it. */
    C_PREEMPT_REASON = 0x121, /* Scratch word of the fixed public image. */
    P_NRT_ADDR = 0xa0, P_NRT_DATA = 0xa2,
};

typedef enum InsnClass {
    I_INVALID, I_NOP, I_ALU, I_MOV, I_SETBIT, I_CONTROL,
    I_BRANCH, I_RET, I_CALL, I_WAITIN, I_BL, I_SECURE,
} InsnClass;

typedef struct Instruction {
    InsnClass kind;
    unsigned op, dst, a, b, xmov, sds;
    uint32_t immediate;
    bool rep, has_immediate, peek, preincrement;
} Instruction;

typedef struct DrawStateGroup {
    uint32_t base[2], header, sds_base[2], sds_size;
} DrawStateGroup;

typedef struct InputFifo {
    uint32_t words[8];
    unsigned count;
} InputFifo;

struct QcomAdrenoSqe {
    QcomAdrenoSqeOps ops;
    void *opaque;
    uint64_t base, steps;
    uint32_t pc, word, gpr[32], control[4096], sqe[16], pipe[256];
    uint32_t packet[128], carry, branch;
    DrawStateGroup draw_state[32];
    /* RB, IB1, IB2 and one selected SDS stream per draw-state group. */
    InputFifo input[35];
    unsigned data_address;
    bool branch_pending, waitin, halted, faulted;
    bool ib_announced; /* IB01: this packet handler wrote C_IB_FLAG. */
    char fault[192];
    uint8_t draw_queue[32]; /* Groups that wait for execution, in order. */
    unsigned draw_queued;
};

static InputFifo *input_fifo(QcomAdrenoSqe *s)
{
    unsigned level = s->control[C_IB_LEVEL];
    unsigned index = level == 3 ? 3 + s->control[C_DS_SELECT] : level;
    return &s->input[index];
}

static void fault(QcomAdrenoSqe *s, const char *fmt, ...)
    __attribute__((format(printf, 2, 3)));

static void fault(QcomAdrenoSqe *s, const char *fmt, ...)
{
    va_list ap;
    if (s->faulted) {
        return;
    }
    s->faulted = true;
    va_start(ap, fmt);
    vsnprintf(s->fault, sizeof(s->fault), fmt, ap);
    va_end(ap);
}

static uint64_t pair(const uint32_t *values, unsigned i)
{
    return values[i] | (uint64_t)values[i + 1] << 32;
}

static void set_pair(uint32_t *values, unsigned i, uint64_t value)
{
    values[i] = value;
    values[i + 1] = value >> 32;
}

static uint32_t mem_read(QcomAdrenoSqe *s, uint64_t address)
{
    uint32_t value = 0;
    if (s->faulted) {
        return 0;
    }
    if ((address & 3) || !s->ops.mem_read32 ||
        s->ops.mem_read32(s->opaque, address, &value)) {
        fault(s, "DMA read fault at 0x%llx", (unsigned long long)address);
    }
    return value;
}

static void mem_write(QcomAdrenoSqe *s, uint64_t address, uint32_t value)
{
    if (s->faulted) {
        return;
    }
    if ((address & 3) || !s->ops.mem_write32 ||
        s->ops.mem_write32(s->opaque, address, value)) {
        fault(s, "DMA write fault at 0x%llx", (unsigned long long)address);
    }
}

static uint32_t gpu_read(QcomAdrenoSqe *s, uint32_t reg)
{
    uint32_t value = 0;
    if (s->faulted) {
        return 0;
    }
    if (!s->ops.gpu_read32 || s->ops.gpu_read32(s->opaque, reg, &value)) {
        fault(s, "GPU register read fault at DWORD 0x%x", reg);
    }
    return value;
}

static void gpu_write(QcomAdrenoSqe *s, uint32_t reg, uint32_t value)
{
    if (s->faulted) {
        return;
    }
    if (!s->ops.gpu_write32 || s->ops.gpu_write32(s->opaque, reg, value)) {
        fault(s, "GPU register write fault at DWORD 0x%x", reg);
    }
}

static void pipe_write(QcomAdrenoSqe *s, unsigned reg, uint32_t value)
{
    uint64_t address;
    if (s->faulted) {
        return;
    }
    if (reg == P_NRT_ADDR || reg == P_NRT_ADDR + 1) {
        s->pipe[reg] = value;
        return;
    }
    if (reg == P_NRT_DATA) {
        address = pair(s->pipe, P_NRT_ADDR);
        if (address & 2) {
            fault(s, "unsupported NRT address flag at 0x%llx",
                  (unsigned long long)address);
            return;
        }
        mem_write(s, address & ~UINT64_C(3), value);
        if (!s->faulted && !(address & 1)) {
            set_pair(s->pipe, P_NRT_ADDR, address + 4);
        }
        return;
    }
    /* The device must actually finish all prior work before accepting waits. */
    if (!s->ops.pipe_write32 ||
        s->ops.pipe_write32(s->opaque, reg, value)) {
        fault(s, "unsupported pipeline operation 0x%x", reg);
        return;
    }
    if (reg == 0x81 || reg == 0x82) {
        unsigned counter = reg == 0x81 ? C_WFI_COUNT : C_QUERY_COUNT;
        if (!s->control[counter]) {
            fault(s, "pipeline pending counter underflow");
        } else {
            s->control[counter]--;
        }
    }
}

static bool pipe_is_void(unsigned reg)
{
    /* These encodings have no following data word in the native CP stream. */
    return reg == 0x80 || reg == 0x81 || reg == 0x82 || reg == 0x84;
}

/* CP_SET_DRAW_STATE__0_DISABLE_ALL_GROUPS */
#define DS_DISABLE_ALL_GROUPS 0x00040000u

static bool draw_state_register(unsigned reg)
{
    return (reg >= C_DS_SELECT && reg <= C_DS_HEADER) ||
           reg == C_DS_ACTIVE || reg == C_DS_SET_HEADER;
}

/* The header/base RAM and the saved execution cursor are banked by group.
 * Firmware selects a group and sets IB_LEVEL=3 to read its SDS queue.
 * Scheduling groups and dirty/load-immediate flags are separate hardware
 * functions. They remain faults until their actual effects exist. */
static void draw_state_select(QcomAdrenoSqe *s, unsigned group)
{
    DrawStateGroup *ds = &s->draw_state[group];
    s->control[C_DS_SELECT] = group;
    s->control[C_SDS_BASE] = ds->sds_base[0];
    s->control[C_SDS_BASE + 1] = ds->sds_base[1];
    s->control[C_SDS_SIZE] = ds->sds_size;
    s->control[C_DS_BASE] = ds->base[0];
    s->control[C_DS_BASE + 1] = ds->base[1];
    s->control[C_DS_HEADER] = ds->header;
}

/*
 * Execution of draw-state groups before a draw. The firmware goes through the
 * active groups, writes the number of each one that fits the render mode to
 * C_DS_QUEUE, sets IB_LEVEL=3 and waits for packets. It never writes SDS_BASE
 * here: the hardware fetches the groups by itself, one after the other. After
 * each end of a group (IN_IB_END) the firmware reads C_DS_READY and waits for
 * more packets until it is zero, and it starts over while C_DS_READY is not
 * zero at the end. It polls while groups are queued (C_DS_QUEUED) but none is
 * ready; this front end fetches in time, so both are the same number.
 */
static void draw_queue_load(QcomAdrenoSqe *s)
{
    DrawStateGroup *ds;

    if (!s->draw_queued) {
        return;
    }
    ds = &s->draw_state[s->draw_queue[0]];
    ds->sds_base[0] = ds->base[0];
    ds->sds_base[1] = ds->base[1];
    ds->sds_size = ds->header & 0xffff;
}

static void draw_queue_push(QcomAdrenoSqe *s, uint32_t group)
{
    if (group >= 32 || s->draw_queued == 32) {
        fault(s, "draw-state queue: group %u behind %u others", group,
              s->draw_queued);
        return;
    }
    s->draw_queue[s->draw_queued++] = group;
    if (s->draw_queued == 1) {
        draw_queue_load(s);
    }
}

static void draw_queue_next(QcomAdrenoSqe *s)
{
    if (s->draw_queued) {
        s->draw_queued--;
        memmove(s->draw_queue, s->draw_queue + 1, s->draw_queued);
        draw_queue_load(s);
    }
    if (s->draw_queued) {
        draw_state_select(s, s->draw_queue[0]);
    }
}

static void draw_state_write(QcomAdrenoSqe *s, unsigned reg, uint32_t value)
{
    unsigned group = s->control[C_DS_SELECT];
    DrawStateGroup *ds = &s->draw_state[group];

    if (reg == C_DS_SELECT) {
        if (value >= 32) {
            fault(s, "draw-state group index out of range: %u", value);
            return;
        }
        draw_state_select(s, value);
    } else if (reg == C_DS_SET_HEADER) {
        /* No unimplemented flags can silently become an ordinary update. */
        if (value & DS_DISABLE_ALL_GROUPS && !(value & 0xffff)) {
            /* Every group is empty from here on, whatever group is named. */
            for (group = 0; group < 32; group++) {
                s->draw_state[group].header = 0;
            }
            s->control[C_DS_ACTIVE] = 0;
            s->control[C_DS_HEADER] = 0;
            value &= ~DS_DISABLE_ALL_GROUPS;
            if (!(value & 0xe08e0000u)) {
                s->control[reg] = value;
                return;
            }
        }
        /*
         * DIRTY forbids to skip a group that is set to the same value again.
         * The model never skips one: every update makes the group active.
         */
        if (value & 0xe08e0000u) {
            fault(s, "unsupported draw-state header flags 0x%08x", value);
            return;
        }
        group = (value >> 24) & 31;
        ds = &s->draw_state[group];
        ds->header = (value & 0xffff) | ((value >> 4) & 0x70000);
        s->control[C_DS_ACTIVE] |= UINT32_C(1) << group;
        if (s->control[C_DS_SELECT] == group) {
            s->control[C_DS_HEADER] = ds->header;
        }
    } else if (reg == C_DS_BASE || reg == C_DS_BASE + 1) {
        ds->base[reg - C_DS_BASE] = value;
    } else if (reg == C_DS_HEADER) {
        ds->header = value;
    } else if (reg == C_SDS_BASE || reg == C_SDS_BASE + 1) {
        ds->sds_base[reg - C_SDS_BASE] = value;
    } else if (reg == C_SDS_SIZE) {
        ds->sds_size = value;
    }
    s->control[reg] = value;
}

static void draw_state_set_base(QcomAdrenoSqe *s, unsigned word, uint32_t value)
{
    unsigned group = (s->control[C_DS_SET_HEADER] >> 24) & 31;
    if (word >= 2) {
        fault(s, "unsupported draw-state base word %u", word);
        return;
    }
    s->draw_state[group].base[word] = value;
    if (s->control[C_DS_SELECT] == group) {
        s->control[C_DS_BASE + word] = value;
    }
}

static bool control_supported(const QcomAdrenoSqe *s, unsigned reg)
{
    /* Documented private/shared firmware SRAM; no completion bits are
     * synthesized in these banks. The hardware controls below are sparse. */
    if (draw_state_register(reg) ||
        (reg >= 0x100 && reg <= 0x17f) ||
        (reg >= 0x200 && reg <= 0x27f)) {
        return true;
    }
    /*
     * The controls written by the measured A650 startup before WAITIN
     * (a650_sqe.fw 0x016dd112) and control 0x0aa have no modeled hardware
     * effect or verified reset value. They remain absent so reads and writes
     * fault explicitly.
     */
    switch (reg) {
    case 0x000: case C_RB_RPTR:
    case C_IB1_BASE: case C_IB1_BASE + 1: case C_IB1_SIZE:
    case C_IB2_BASE: case C_IB2_BASE + 1: case C_IB2_SIZE:
    case C_MEM_BASE: case C_MEM_BASE + 1: case C_MEM_SIZE:
    case C_REG_WRITE_ADDR: case C_REG_WRITE:
    case C_REG_READ_SIZE: case C_REG_READ_ADDR:
    case C_WFI_INCR: case C_QUERY_INCR: case C_FLUSH_INCR:
    case C_WFI_COUNT: case C_QUERY_COUNT: case C_FLUSH_COUNT:
    case C_IB_LEVEL: case C_LOAD_STORE_HI:
    case C_DRAW_CONTROL:
    case 0x05d: /* Performance counter configuration, not count results. */
    case C_PACKET_ADDR: case C_PACKET_DATA:
    case 0x062: case 0x063: /* ZAP_SHADER_ADDR lo/hi. */
    case 0x070: case 0x071: case 0x075: /* Context/preemption/secure state. */
    case 0x080: case 0x0ae: /* A650 bootstrap configuration latches. */
    /* Read by the A650 startup and CP_SET_SECURE_MODE as a bit mask. Its
     * zero-initialized model value is not a measured hardware reset value;
     * later OEM preemption paths also write it, but those write effects
     * have not been modeled. */
    case C_CTRL_0AA:
        return true;
    /*
     * ET01 is an explicit policy inferred from the fixed public A650 image,
     * not a measured fourth counter pair. Default-off keeps both controls
     * unknown. See tb371fc/docs/a650-sqe-event-ts-throttle.md.
     */
    case C_EVENT_TS_INCR: case C_EVENT_TS_COUNT:
        return s->ops.event_ts_reference;
    default:
        return false;
    }
}

/*
 * Controls written during the measured A650 SQE startup, before WAITIN:
 * 0x048, 0x059, 0x05a, 0x065, 0x07a, 0x087 and 0x08c (a650_sqe.fw
 * 0x016dd112). Mesa names none of them for A6XX, and their hardware effect
 * is not modeled: the value is kept and nothing else changes. A read of one
 * is still unimplemented, so code that depends on a value fails visibly.
 * Later OEM paths read some of these controls; this is a model boundary,
 * not a claim that the physical registers are write-only.
 */
static bool control_write_only_latch(unsigned reg)
{
    switch (reg) {
    case 0x048: case 0x059: case 0x05a: case 0x065:
    case 0x07a: case 0x087: case 0x08c:
        return true;
    default:
        return false;
    }
}

/*
 * IB01 is an explicit policy inferred from the fixed public A650 image, not
 * a measured register contract. Default-off keeps these controls unknown.
 * See tb371fc/docs/a650-sqe-ib-submit.md for the instruction evidence.
 *
 * The CP_INDIRECT_BUFFER handler writes C_IB_FLAG, loads IBn_BASE/DWORDS and
 * then reads C_FETCH_STATUS. Only if both low bits are set does it look for a
 * further CP_INDIRECT_BUFFER to queue behind the first one. This front end
 * has one IB1 and one IB2 descriptor and no queue: a bit is set only if that
 * level has nothing left to fetch, so the handler takes its unqueued path.
 * C_INPUT_PEEK is read in the delay slot of that decision and reads as zero
 * because no write of it is accepted. Both reads are limited to a handler
 * that announced an IB; other users of these controls still fault.
 */
static bool ib_submit_read(const QcomAdrenoSqe *s, unsigned reg,
                           uint32_t *value)
{
    if (!s->ops.ib_submit_reference || !s->ib_announced ||
        (reg != C_FETCH_STATUS && reg != C_INPUT_PEEK)) {
        return false;
    }
    *value = 0;
    if (reg == C_FETCH_STATUS) {
        *value = (s->control[C_IB1_SIZE] ? 0 : 1) |
                 (s->control[C_IB2_SIZE] ? 0 : 2);
    }
    return true;
}

/*
 * C_IB_FLAG carries bit 20 of the IB size dword; its effect is unknown, so
 * only the clear value is accepted.
 *
 * C_PREEMPT_TRIGGER = 1 makes the CP enter the image's preemption routine.
 * That routine returns without a switch when C_SWITCH_CNTL bits 0 and 2 are
 * clear and its reason word is not 2. The model has no preemption request (the CP
 * rejects CP_CONTEXT_SWITCH_CNTL), so exactly that no-switch case completes
 * here without running the routine. Every other trigger faults.
 */
static bool ib_submit_write(QcomAdrenoSqe *s, unsigned reg, uint32_t value)
{
    if (!s->ops.ib_submit_reference) {
        return false;
    }
    if (reg == C_IB_FLAG && !value) {
        s->ib_announced = true;
        return true;
    }
    return reg == C_PREEMPT_TRIGGER && value == 1 &&
           (s->control[C_PREEMPT_ENABLE] & 1) &&
           !(s->control[C_SWITCH_CNTL] & 5) &&
           s->control[C_PREEMPT_REASON] != 2;
}

static uint32_t control_read(QcomAdrenoSqe *s, unsigned reg)
{
    uint32_t value;

    if (reg >= 4096) {
        fault(s, "control register read out of range: 0x%x", reg);
        return 0;
    }
    if (ib_submit_read(s, reg, &value)) {
        return value;
    }
    if (reg == C_DS_QUEUED || reg == C_DS_READY) {
        return s->draw_queued;
    }
    if (!control_supported(s, reg) || reg == C_DRAW_CONTROL) {
        fault(s, "unimplemented hardware control read 0x%x", reg);
        return 0;
    }
    return s->control[reg];
}

static void control_write(QcomAdrenoSqe *s, unsigned reg, uint32_t value)
{
    if (s->faulted) {
        return;
    }
    if (reg >= 4096) {
        fault(s, "control register write out of range: 0x%x", reg);
        return;
    }
    if (control_write_only_latch(reg)) {
        s->control[reg] = value;
        return;
    }
    if (ib_submit_write(s, reg, value)) {
        return;
    }
    if (reg == C_DS_QUEUE) {
        draw_queue_push(s, value);
        return;
    }
    if (!control_supported(s, reg) || reg == C_CTRL_0AA) {
        fault(s, "unimplemented hardware control write 0x%x", reg);
        return;
    }
    if (reg == C_EVENT_TS_COUNT) {
        fault(s, "control 0x%x is read-only in ET01", reg);
        return;
    }
    if (draw_state_register(reg)) {
        draw_state_write(s, reg, value);
        return;
    }
    if (reg == C_PACKET_DATA) {
        unsigned index = s->control[C_PACKET_ADDR];
        if (index >= 128) {
            fault(s, "packet dispatch table index out of range: %u", index);
            return;
        }
        s->packet[index] = value;
        s->control[C_PACKET_ADDR] = index + 1;
    } else if (reg == C_REG_WRITE) {
        uint32_t address = s->control[C_REG_WRITE_ADDR];
        uint32_t mode = address & REG_MODE_MASK;
        uint32_t target = address & REG_ADDRESS_MASK;

        /*
         * The control descriptor is not a GPU register address. A650's
         * preemption routines repeatedly access CP_MEM_POOL_DBG_DATA and
         * VPC_SO_PROG with mode 1; normal draws send a consecutive three-word
         * front-end stream with mode 3. Keep that stream distinct from direct
         * MMIO: the device must implement its queue and reject unknown ports.
         * The 18-bit address remains intact, including CP SMMU apertures.
         */
        if ((address & ~(REG_MODE_MASK | REG_ADDRESS_MASK)) ||
            mode == 0x200000) {
            fault(s, "unsupported register write descriptor 0x%x", address);
            return;
        }
        if (mode == REG_FRONTEND) {
            if (!s->ops.gpu_frontend_write32 ||
                s->ops.gpu_frontend_write32(s->opaque, target, value)) {
                fault(s, "front-end register write fault at DWORD 0x%x",
                      target);
            }
        } else {
            gpu_write(s, target, value);
        }
        if (s->faulted) {
            return;
        }
        if (mode != REG_FIXED) {
            s->control[C_REG_WRITE_ADDR] = address + 1;
        }
    } else if (reg == C_DRAW_CONTROL) {
        if (!s->ops.gpu_draw_control32 ||
            s->ops.gpu_draw_control32(s->opaque, value)) {
            fault(s, "front-end draw-control fault: 0x%x", value);
            return;
        }
    } else if (reg >= C_WFI_INCR && reg <= C_EVENT_TS_INCR) {
        unsigned counter = C_WFI_COUNT + reg - C_WFI_INCR;
        if (s->control[counter] == UINT32_MAX) {
            fault(s, "pending counter overflow");
            return;
        }
        s->control[counter]++;
    } else if (reg == C_IB_LEVEL && value > 3) {
        fault(s, "invalid indirect-buffer level %u", value);
        return;
    } else if (reg == C_IB_LEVEL && value == 3 && s->draw_queued) {
        draw_state_select(s, s->draw_queue[0]);
    }
    s->control[reg] = value;
}

/* Fill only the words needed for one instruction iteration. No fabricated
 * word is returned when the ring is empty. An IB DMA fault remains a fault. */
static bool prepare_fifo(QcomAdrenoSqe *s, unsigned words)
{
    InputFifo *fifo = input_fifo(s);
    while (fifo->count < words && !s->faulted) {
        unsigned level = s->control[C_IB_LEVEL];
        uint32_t value = 0;
        int ready;
        if (level) {
            unsigned base_reg = level == 1 ? C_IB1_BASE :
                                level == 2 ? C_IB2_BASE : C_SDS_BASE;
            unsigned size_reg = level == 1 ? C_IB1_SIZE :
                                level == 2 ? C_IB2_SIZE : C_SDS_SIZE;
            uint64_t address = pair(s->control, base_reg);
            if (level > 3 || !s->control[size_reg]) {
                fault(s, "indirect-buffer underflow at level %u", level);
                break;
            }
            if (address > UINT64_MAX - 4) {
                fault(s, "indirect-buffer address overflow at level %u", level);
                break;
            }
            value = mem_read(s, address);
            if (s->faulted) {
                break;
            }
            if (level == 3) {
                /* Keep the banked cursor coherent when firmware switches
                 * groups. DRAW_STATE_BASE/HDR retain the original range. */
                draw_state_write(s, C_SDS_BASE, address + 4);
                draw_state_write(s, C_SDS_BASE + 1, (address + 4) >> 32);
                draw_state_write(s, C_SDS_SIZE, s->control[C_SDS_SIZE] - 1);
            } else {
                set_pair(s->control, base_reg, address + 4);
                s->control[size_reg]--;
            }
        } else {
            ready = s->ops.fifo_read32 ?
                s->ops.fifo_read32(s->opaque, false, &value) : -1;
            if (ready < 0) {
                fault(s, "ring DMA/input transaction fault");
                break;
            }
            if (!ready) {
                return false;
            }
            s->control[C_RB_RPTR]++;
        }
        fifo->words[fifo->count++] = value;
    }
    return !s->faulted;
}

static uint32_t gpr_read(QcomAdrenoSqe *s, unsigned reg, bool peek)
{
    InputFifo *fifo;
    uint32_t value;
    uint64_t address;
    if (s->faulted || !reg) {
        return 0;
    }
    switch (reg) {
    case G_ADDR: /* $memdata is the source interpretation of $addr. */
        if (!s->control[C_MEM_SIZE]) {
            fault(s, "memory FIFO read without requested words");
            return 0;
        }
        address = pair(s->control, C_MEM_BASE);
        value = mem_read(s, address);
        if (!peek && !s->faulted) {
            s->control[C_MEM_SIZE]--;
            set_pair(s->control, C_MEM_BASE, address + 4);
        }
        return value;
    case G_USRADDR:
        address = s->control[C_REG_READ_ADDR];
        if (address & ~(REG_FIXED | REG_ADDRESS_MASK)) {
            fault(s, "unsupported register read descriptor 0x%x",
                  (uint32_t)address);
            return 0;
        }
        value = gpu_read(s, address & REG_ADDRESS_MASK);
        if (!peek && !s->faulted && s->control[C_REG_READ_SIZE]) {
            s->control[C_REG_READ_SIZE]--;
            if (!(address & REG_FIXED)) {
                s->control[C_REG_READ_ADDR]++;
            }
        }
        return value;
    case G_DATA:
        fifo = input_fifo(s);
        if (!fifo->count) {
            fault(s, "internal input preflight error");
            return 0;
        }
        value = fifo->words[0];
        if (!peek) {
            memmove(fifo->words, fifo->words + 1,
                    --fifo->count * sizeof(uint32_t));
            if (s->gpr[G_REM]) {
                s->gpr[G_REM]--;
            }
        }
        return value;
    default:
        return s->gpr[reg];
    }
}

static void gpr_write(QcomAdrenoSqe *s, unsigned reg, uint32_t value)
{
    uint32_t address;
    if (s->faulted || !reg) {
        return;
    }
    if (reg == G_ADDR || reg == G_USRADDR) {
        if (reg == G_USRADDR && (value & 0xff000000)) {
            fault(s, "user address cannot issue private pipeline operations");
            return;
        }
        s->data_address = reg;
        s->gpr[reg] = value;
        if ((value & 0xff000000) && !(value & 0x00fbffff) &&
            pipe_is_void(value >> 24)) {
            pipe_write(s, value >> 24, 0);
        }
        return;
    }
    if (reg != G_DATA) {
        s->gpr[reg] = value;
        return;
    }
    address = s->gpr[s->data_address];
    if (address & 0xff000000) {
        if (address & 0x00fbffff) {
            fault(s, "invalid pipeline address 0x%x", address);
            return;
        }
        pipe_write(s, address >> 24, value);
        if (!s->faulted && !(address & 0x40000)) {
            s->gpr[s->data_address] += 0x01000000;
        }
    } else {
        bool increment = !(address & 0x40000);
        if (address & 0xfff80000) {
            fault(s, "unsupported register address flags 0x%x", address);
            return;
        }
        address &= ~0x40000u;
        if (s->data_address == G_USRADDR) {
            if (!s->ops.gpu_user_write32 ||
                s->ops.gpu_user_write32(s->opaque, address, value)) {
                fault(s, "protected user register write fault at DWORD 0x%x",
                      address);
            }
        } else {
            gpu_write(s, address, value);
        }
        if (!s->faulted && increment) {
            s->gpr[s->data_address]++;
        }
    }
}

static Instruction decode(uint32_t word)
{
    Instruction i = {0};
    unsigned top = word >> 27;
    i.rep = (word >> 26) & 1;
    i.a = (word >> 21) & 31;
    i.b = (word >> 16) & 31;
    i.dst = i.b;
    i.immediate = word & 0xffff;
    if (!top && (word & 0x01000000)) {
        i.kind = I_NOP; /* Native NOP/version-immediate encoding. */
    } else if (top >= 1 && top <= 16) {
        i.kind = I_ALU;
        i.op = top;
        i.has_immediate = true;
    } else if (top == 17) {
        i.kind = I_MOV;
    } else if (top == 18) {
        i.kind = I_SETBIT;
        i.op = word & 1;
        i.immediate = (word >> 1) & 31;
    } else if (top == 19) {
        i.kind = I_ALU;
        i.op = word & 31;
        i.dst = (word >> 11) & 31;
        i.peek = (word >> 8) & 1;
        i.xmov = (word >> 9) & 3;
        if (i.op != 20 && (i.op < 1 || i.op > 16)) {
            i.kind = I_INVALID;
        }
    } else if (top >= 20 && top <= 23) {
        i.kind = I_CONTROL;
        i.op = top * 2 + ((word >> 15) & 1);
        i.immediate &= 0xfff;
        i.preincrement = (word >> 14) & 1;
        i.sds = (word >> 12) & 3;
        if ((i.op != 42 && i.sds) || i.op == 41 || i.op == 45) {
            i.kind = I_INVALID;
        }
    } else {
        i.rep = false;
        i.op = word >> 26;
        if (i.op >= 48 && i.op <= 51) {
            i.kind = I_BRANCH;
        } else if (i.op == 52 && !(word & (1u << 25))) {
            i.kind = I_RET;
        } else if (i.op == 53) {
            i.kind = I_CALL;
            i.immediate = word & 0x3ffffff;
        } else if (i.op == 54) {
            i.kind = I_WAITIN;
        } else if (i.op == 56) {
            i.kind = I_BL;
            i.immediate = word & 0x3ffffff;
        } else if (i.op == 59) {
            i.kind = I_SECURE;
        }
    }
    return i;
}

/*
 * The extra moves copy the second source. CP_CONTEXT_REG_BUNCH of the A650
 * firmware is "(rep)(xmov3)or $usraddr, $data, $02" with $02 = 0x40000 (keep
 * the address), though: there the packet words come from the first source.
 */
static unsigned xmov_source(const Instruction *i)
{
    return !i->has_immediate && i->op != 8 && i->op != 20 &&
           i->a == G_DATA ? G_DATA : i->b;
}

static unsigned input_words(QcomAdrenoSqe *s, const Instruction *i)
{
    unsigned consumed = 0, needed = 0, rem = s->gpr[G_REM];
    if (i->kind == I_ALU) {
        if (i->op != 8 && i->op != 20 && i->a == G_DATA) {
            consumed++;
        }
        if (!i->has_immediate && i->b == G_DATA) {
            needed = consumed + 1;
            if (!i->peek) {
                consumed++;
            }
        }
        rem = rem > consumed ? rem - consumed : 0;
        if (xmov_source(i) == G_DATA) {
            consumed += i->xmov < rem ? i->xmov : rem;
        }
    } else if (i->kind == I_CONTROL) {
        consumed = i->a == G_DATA;
        if (i->op == 40 || i->op == 42 || i->op == 43) {
            consumed += i->b == G_DATA ? 1 + i->sds : 0;
        }
    } else if (i->kind == I_SETBIT || i->kind == I_BRANCH) {
        consumed = i->a == G_DATA;
    }
    return needed > consumed ? needed : consumed;
}

static uint32_t alu(QcomAdrenoSqe *s, unsigned op, uint32_t a, uint32_t b)
{
    uint64_t wide;
    unsigned shift = b & 31;
    switch (op) {
    case 1:
        wide = (uint64_t)a + b;
        s->carry = wide >> 32;
        return wide;
    case 2: return a + b + s->carry;
    case 3:
        wide = (uint64_t)a - b;
        s->carry = wide >> 32;
        return wide;
    case 4: return a - b + s->carry;
    case 5: return a & b;
    case 6: return a | b;
    case 7: return a ^ b;
    case 8: return ~b;
    case 9: return a << shift;
    case 10: return a >> shift;
    case 11: return (int32_t)a >> shift;
    case 12:
        if (b & 0x80000000u) {
            unsigned n = (0u - b) & 63;
            wide = a;
            return n ? (wide << n) | (wide >> (64 - n)) : a;
        }
        return shift ? (a << shift) | (a >> (32 - shift)) : a;
    case 13: return (a & 255) * (b & 255);
    case 14: return a < b ? a : b;
    case 15: return a > b ? a : b;
    case 16: return a > b ? 0 : a == b ? 0x2b : 0x1e;
    case 20:
        if (!b) {
            return 0;
        }
        shift = 0;
        while (b >>= 1) {
            shift++;
        }
        return shift;
    default:
        fault(s, "unsupported ALU opcode %u", op);
        return 0;
    }
}

static void execute(QcomAdrenoSqe *s, const Instruction *i)
{
    uint32_t a, b, value, address, old_rem = s->gpr[G_REM];
    uint64_t memory_address;
    unsigned m, target, sp;
    int secure;
    switch (i->kind) {
    case I_NOP:
        break;
    case I_ALU:
        a = i->op == 8 || i->op == 20 ? 0 : gpr_read(s, i->a, false);
        b = i->has_immediate ? i->immediate : gpr_read(s, i->b, i->peek);
        value = alu(s, i->op, a, b);
        gpr_write(s, i->dst, value);
        /* XMOV uses the remaining packet count AFTER the primary ALU read.
         * This matters for an odd number of CP_MEM_WRITE payload words. */
        m = i->xmov < s->gpr[G_REM] ? i->xmov : s->gpr[G_REM];
        for (unsigned n = 0; n < m && !s->faulted; n++) {
            uint32_t before = s->gpr[G_REM];
            value = gpr_read(s, xmov_source(i), false);
            target = i->dst >= G_ADDR ? G_DATA : 0;
            if (m == 3 && n == 1) {
                target = i->dst;
            }
            gpr_write(s, target, value);
            if (s->gpr[G_REM] == before && before) {
                s->gpr[G_REM]--;
            }
        }
        break;
    case I_MOV:
        gpr_write(s, i->dst, i->immediate << i->a);
        break;
    case I_SETBIT:
        value = gpr_read(s, i->a, false);
        value = i->op ? value | (1u << i->immediate) :
                        value & ~(1u << i->immediate);
        gpr_write(s, i->dst, value);
        break;
    case I_CONTROL:
        /* Encoded OFFSET is a; encoded SRC/DST is b. */
        b = 0;
        if (i->op == 40 || i->op == 42 || i->op == 43) {
            /* Source is captured before a preincrement can modify an
             * aliased source/address register. Streaming sources are read
             * before the offset source, as in the native instruction. */
            b = gpr_read(s, i->b, false);
        }
        a = gpr_read(s, i->a, false);
        address = a + i->immediate;
        if (i->preincrement) {
            gpr_write(s, i->a, address);
        }
        if (i->op == 40 || i->op == 44) {
            memory_address = ((uint64_t)s->control[C_LOAD_STORE_HI] << 32) +
                             a + i->immediate;
            if (i->op == 40) {
                mem_write(s, memory_address, b);
            } else {
                value = mem_read(s, memory_address);
                gpr_write(s, i->b, value);
            }
        } else if (i->op == 42) {
            control_write(s, address, b);
            for (unsigned n = 0; n < i->sds && !s->faulted; n++) {
                value = gpr_read(s, i->b, false);
                if (!s->faulted && address == C_DS_SET_HEADER) {
                    draw_state_set_base(s, n, value);
                }
            }
        } else if (i->op == 46) {
            value = control_read(s, address);
            gpr_write(s, i->b, value);
        } else if (i->op == 43 || i->op == 47) {
            if (address >= 16) {
                fault(s, "SQE register out of range: 0x%x", address);
            } else if (i->op == 43) {
                s->sqe[address] = b;
            } else {
                gpr_write(s, i->b, s->sqe[address]);
            }
        }
        break;
    case I_BRANCH:
        value = gpr_read(s, i->a, false);
        if ((i->op == 48 && value != i->b) ||
            (i->op == 49 && value == i->b) ||
            (i->op == 50 && !(value & (1u << i->b))) ||
            (i->op == 51 && (value & (1u << i->b)))) {
            s->branch = s->pc + (int16_t)i->immediate;
            s->branch_pending = true;
        }
        break;
    case I_RET:
        sp = s->sqe[5];
        if (!sp || sp > 8) {
            fault(s, "SQE call stack underflow/corruption");
            break;
        }
        s->branch = s->sqe[8 + sp - 1];
        s->sqe[5] = sp - 1;
        s->branch_pending = true;
        break;
    case I_CALL:
        sp = s->sqe[5];
        if (sp >= 8) {
            fault(s, "SQE call stack overflow");
            break;
        }
        s->sqe[8 + sp] = s->pc + 2;
        s->sqe[5] = sp + 1;
        s->branch = i->immediate;
        s->branch_pending = true;
        break;
    case I_BL:
        s->gpr[27] = s->pc + 2;
        s->branch = i->immediate;
        s->branch_pending = true;
        break;
    case I_WAITIN:
        s->waitin = true;
        break;
    case I_SECURE:
        secure = s->ops.secure_mode ?
            s->ops.secure_mode(s->opaque, s->gpr[2]) : -1;
        if (secure < 0) {
            fault(s, "SETSECURE requires actual secure/ZAP execution (mode %u)",
                  s->gpr[2]);
        } else if (secure) {
            s->pc += 2;
        }
        break;
    default:
        fault(s, "unsupported A650 instruction 0x%08x", s->word);
        break;
    }
    if (i->rep && !s->faulted && s->gpr[G_REM] == old_rem && old_rem) {
        s->gpr[G_REM]--;
    }
}

static unsigned odd_parity(uint32_t value)
{
    value ^= value >> 16;
    value ^= value >> 8;
    value ^= value >> 4;
    return (~(0x6996u >> (value & 15))) & 1;
}

static void dispatch(QcomAdrenoSqe *s)
{
    uint32_t header = s->gpr[1], count, opcode;
    s->ib_announced = false;
    if ((header >> 28) == 7) {
        count = header & 0x3fff;
        opcode = (header >> 16) & 0x7f;
        if (((header >> 15) & 1) != odd_parity(count) ||
            ((header >> 23) & 1) != odd_parity(opcode) ||
            (header & 0x0f004000)) {
            fault(s, "invalid type-7 PM4 header 0x%08x", header);
            return;
        }
    } else if ((header >> 28) == 4) {
        count = header & 0x7f;
        opcode = 4; /* Native packet-table slot PKT4. */
        if (((header >> 7) & 1) != odd_parity(count) ||
            ((header >> 27) & 1) != odd_parity((header >> 8) & 0x7ffff)) {
            fault(s, "invalid type-4 PM4 header 0x%08x", header);
            return;
        }
        /* Packet type and register-address parity are transport fields,
         * not part of the register address consumed by the PKT4 handler. */
        s->gpr[1] &= 0x07ffffff;
    } else {
        fault(s, "invalid PM4 header 0x%08x", header);
        return;
    }
    if (!s->packet[opcode]) {
        fault(s, "uninitialized packet handler 0x%x", opcode);
        return;
    }
    s->gpr[G_REM] = count;
    s->pc = s->packet[opcode];
}

QcomAdrenoSqeResult qcom_adreno_sqe_run(QcomAdrenoSqe *s, uint32_t budget)
{
    if (s->faulted) {
        return QCOM_ADRENO_SQE_FAULT;
    }
    if (s->halted) {
        return QCOM_ADRENO_SQE_HALTED;
    }
    for (uint32_t n = 0; n < budget; n++) {
        Instruction i;
        bool branch_pending, waitin;
        uint32_t branch;
        if (s->waitin && !input_fifo(s)->count && s->control[C_IB_LEVEL]) {
            unsigned level = s->control[C_IB_LEVEL];
            unsigned size_reg = level == 1 ? C_IB1_SIZE :
                                level == 2 ? C_IB2_SIZE : C_SDS_SIZE;
            if (!s->control[size_reg]) {
                if (!s->packet[0x0a] || s->gpr[G_REM]) {
                    fault(s, "indirect buffer ended in an incomplete packet");
                    break;
                }
                /* Internal IN_IB_END dispatch; no invented PM4 header. */
                s->ib_announced = false;
                s->pc = s->packet[0x0a];
                s->waitin = false;
                if (level == 3) {
                    draw_queue_next(s);
                }
            }
        }
        if (s->base > UINT64_MAX - (uint64_t)s->pc * 4) {
            fault(s, "SQE instruction address overflow");
        } else if (s->ops.instr_read32) {
            uint64_t address = s->base + (uint64_t)s->pc * 4;
            if (s->ops.instr_read32(s->opaque, address, &s->word)) {
                fault(s, "instruction fetch fault at 0x%llx",
                      (unsigned long long)address);
            }
        } else {
            s->word = mem_read(s, s->base + (uint64_t)s->pc * 4);
        }
        if (s->faulted) {
            break;
        }
        i = decode(s->word);
        if (i.kind == I_INVALID) {
            fault(s, "unsupported A650 instruction 0x%08x", s->word);
            break;
        }
        if (i.rep && !s->gpr[G_REM]) {
            s->pc++;
            s->steps++;
            if (s->branch_pending) {
                s->pc = s->branch;
                s->branch_pending = false;
            }
            if (s->waitin) {
                s->waitin = false;
                dispatch(s);
                if (s->faulted) {
                    break;
                }
            }
            continue;
        }
        if (!prepare_fifo(s, input_words(s, &i))) {
            return s->faulted ? QCOM_ADRENO_SQE_FAULT :
                               QCOM_ADRENO_SQE_WAIT_INPUT;
        }
        branch_pending = s->branch_pending;
        branch = s->branch;
        waitin = s->waitin;
        s->branch_pending = false;
        s->waitin = false;
        execute(s, &i);
        s->steps++;
        if (s->faulted) {
            break;
        }
        if (i.rep && s->gpr[G_REM]) {
            if (s->branch_pending || s->waitin) {
                fault(s, "repeating instruction in an unsupported delay slot");
                break;
            }
            /* A branch's one delay instruction includes every repetition.
             * CP_SET_DRAW_STATE uses (rep)(sds2)cwrite in that slot. Keep
             * the pending transfer across execution budgets and FIFO stalls. */
            s->branch_pending = branch_pending;
            s->branch = branch;
            s->waitin = waitin;
            continue;
        }
        s->pc++;
        if (branch_pending) {
            s->pc = branch;
        }
        if (waitin) {
            dispatch(s);
            if (s->faulted) {
                break;
            }
        }
    }
    return s->faulted ? QCOM_ADRENO_SQE_FAULT : QCOM_ADRENO_SQE_RUNNABLE;
}

QcomAdrenoSqe *qcom_adreno_sqe_new(const QcomAdrenoSqeOps *ops, void *opaque)
{
    QcomAdrenoSqe *s = calloc(1, sizeof(*s));
    if (s) {
        s->ops = *ops;
        s->opaque = opaque;
        qcom_adreno_sqe_reset(s);
    }
    return s;
}

void qcom_adreno_sqe_free(QcomAdrenoSqe *s)
{
    free(s);
}

void qcom_adreno_sqe_reset(QcomAdrenoSqe *s)
{
    QcomAdrenoSqeOps ops = s->ops;
    void *opaque = s->opaque;
    memset(s, 0, sizeof(*s));
    s->ops = ops;
    s->opaque = opaque;
    s->halted = true;
    s->data_address = G_ADDR;
    /* A650 hardware identity. Firmware version 0x6dd is not a chip ID. */
    s->control[0] = 1u << 28;
}

void qcom_adreno_sqe_start(QcomAdrenoSqe *s, uint64_t instruction_base)
{
    qcom_adreno_sqe_reset(s);
    s->base = instruction_base;
    s->halted = false;
    if (instruction_base & 3) {
        fault(s, "unaligned SQE instruction base");
    }
}

void qcom_adreno_sqe_halt(QcomAdrenoSqe *s)
{
    s->halted = true;
}

uint32_t qcom_adreno_sqe_cache_flush_pending(const QcomAdrenoSqe *s)
{
    return s->control[C_FLUSH_COUNT];
}

int qcom_adreno_sqe_cache_flush_complete(QcomAdrenoSqe *s)
{
    if (s->faulted) {
        return -1;
    }
    if (!s->control[C_FLUSH_COUNT]) {
        fault(s, "cache flush pending counter underflow");
        return -1;
    }
    s->control[C_FLUSH_COUNT]--;
    return 0;
}

int qcom_adreno_sqe_event_ts_complete(QcomAdrenoSqe *s)
{
    if (s->faulted) {
        return -1;
    }
    if (!s->ops.event_ts_reference) {
        fault(s, "event timestamp reference is disabled");
        return -1;
    }
    if (!s->control[C_EVENT_TS_COUNT]) {
        fault(s, "event timestamp pending counter underflow");
        return -1;
    }
    s->control[C_EVENT_TS_COUNT]--;
    return 0;
}

uint32_t qcom_adreno_sqe_pc(const QcomAdrenoSqe *s) { return s->pc; }
uint32_t qcom_adreno_sqe_instruction(const QcomAdrenoSqe *s) { return s->word; }
uint64_t qcom_adreno_sqe_steps(const QcomAdrenoSqe *s) { return s->steps; }
const char *qcom_adreno_sqe_fault(const QcomAdrenoSqe *s) { return s->fault; }
uint32_t qcom_adreno_sqe_gpr(const QcomAdrenoSqe *s, unsigned r)
{
    return r < 32 ? s->gpr[r] : 0;
}
uint32_t qcom_adreno_sqe_control(const QcomAdrenoSqe *s, unsigned r)
{
    return r < 4096 ? s->control[r] : 0;
}
uint32_t qcom_adreno_sqe_packet_pc(const QcomAdrenoSqe *s, unsigned op)
{
    return op < 128 ? s->packet[op] : 0;
}
