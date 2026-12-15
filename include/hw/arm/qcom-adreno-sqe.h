/* SPDX-License-Identifier: MIT */
#ifndef QCOM_ADRENO_SQE_H
#define QCOM_ADRENO_SQE_H

#include <stdbool.h>
#include <stdint.h>

typedef struct QcomAdrenoSqe QcomAdrenoSqe;

typedef enum QcomAdrenoSqeResult {
    QCOM_ADRENO_SQE_FAULT = -1,
    QCOM_ADRENO_SQE_WAIT_INPUT = 0,
    QCOM_ADRENO_SQE_RUNNABLE = 1,
    QCOM_ADRENO_SQE_HALTED = 2,
} QcomAdrenoSqeResult;

typedef struct QcomAdrenoSqeOps {
    /* Instruction fetch has separate CP_APRIV_CNTL/ICACHE attributes. */
    int (*instr_read32)(void *opaque, uint64_t address, uint32_t *value);
    /* DMA addresses are GPU virtual addresses. Return 0 on success. */
    int (*mem_read32)(void *opaque, uint64_t address, uint32_t *value);
    int (*mem_write32)(void *opaque, uint64_t address, uint32_t value);
    /* Register addresses are full DWORD addresses, including CP apertures. */
    int (*gpu_read32)(void *opaque, uint32_t reg, uint32_t *value);
    int (*gpu_write32)(void *opaque, uint32_t reg, uint32_t value);
    /*
     * REG_WRITE_ADDR mode 3 is a front-end stream, distinct from direct
     * writes. The device owns its assembly/queue; an unsupported target or
     * incomplete/invalid transaction must never become a direct MMIO write.
     */
    int (*gpu_frontend_write32)(void *opaque, uint32_t reg, uint32_t value);
    /* A650 @0x05c draw sequence accounting / front-end publication. */
    int (*gpu_draw_control32)(void *opaque, uint32_t value);
    /* $usraddr writes must apply the device's CP_PROTECT access checks. */
    int (*gpu_user_write32)(void *opaque, uint32_t reg, uint32_t value);
    /* Ring front end: 1 ready, 0 empty, -1 transaction fault. */
    int (*fifo_read32)(void *opaque, bool peek, uint32_t *value);
    /* Actual pipeline work. Unsupported operations must return an error. */
    int (*pipe_write32)(void *opaque, uint32_t reg, uint32_t value);
    /* SETSECURE: 1 transfer succeeded, 0 failed, -1 unsupported/fault. */
    int (*secure_mode)(void *opaque, uint32_t mode);
    /* Explicit ET01 model policy; false preserves unknown-control faults. */
    bool event_ts_reference;
} QcomAdrenoSqeOps;

QcomAdrenoSqe *qcom_adreno_sqe_new(const QcomAdrenoSqeOps *ops, void *opaque);
void qcom_adreno_sqe_free(QcomAdrenoSqe *s);
void qcom_adreno_sqe_reset(QcomAdrenoSqe *s);
void qcom_adreno_sqe_start(QcomAdrenoSqe *s, uint64_t instruction_base);
void qcom_adreno_sqe_halt(QcomAdrenoSqe *s);
QcomAdrenoSqeResult qcom_adreno_sqe_run(QcomAdrenoSqe *s, uint32_t budget);
/* Device event retirement, after its memory side effects have succeeded. */
uint32_t qcom_adreno_sqe_cache_flush_pending(const QcomAdrenoSqe *s);
int qcom_adreno_sqe_cache_flush_complete(QcomAdrenoSqe *s);
/* ET01 only: retire one counted tuple after its real memory write succeeds. */
int qcom_adreno_sqe_event_ts_complete(QcomAdrenoSqe *s);
uint32_t qcom_adreno_sqe_pc(const QcomAdrenoSqe *s);
uint32_t qcom_adreno_sqe_instruction(const QcomAdrenoSqe *s);
uint64_t qcom_adreno_sqe_steps(const QcomAdrenoSqe *s);
const char *qcom_adreno_sqe_fault(const QcomAdrenoSqe *s);
/* Read-only inspection for firmware diagnostics and native instruction tests. */
uint32_t qcom_adreno_sqe_gpr(const QcomAdrenoSqe *s, unsigned reg);
uint32_t qcom_adreno_sqe_control(const QcomAdrenoSqe *s, unsigned reg);
uint32_t qcom_adreno_sqe_packet_pc(const QcomAdrenoSqe *s, unsigned opcode);
/*
 * Actual buffered, not yet consumed IB words; this query never fetches data.
 * Only IB 1 and 2 are accepted. Invalid arguments leave *words unchanged.
 */
int qcom_adreno_sqe_ib_buffered_words(const QcomAdrenoSqe *s, unsigned ib,
                                      uint32_t *words);

#endif
