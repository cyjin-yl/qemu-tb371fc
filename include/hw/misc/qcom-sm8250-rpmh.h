/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef HW_MISC_QCOM_SM8250_RPMH_H
#define HW_MISC_QCOM_SM8250_RPMH_H

#include "hw/core/sysbus.h"
#include "hw/core/clock.h"
#include "qemu/timer.h"

#define TYPE_QCOM_SM8250_RPMH "qcom-sm8250-rpmh"
OBJECT_DECLARE_SIMPLE_TYPE(QcomSm8250RpmhState, QCOM_SM8250_RPMH)

#define RPMH_DRVS 3 /* APPS controller windows; preserved board API. */
#define RPMH_LEGACY_VOTERS 4
#define RPMH_VOTERS 5
#define RPMH_DISPLAY_DRV 3
#define RPMH_DISPLAY_MMIO 4
#define RPMH_GPU_DRV 4
#define RPMH_GPU_MMIO 5
#define RPMH_LEGACY_TCS_PER_DRV 8
#define RPMH_GPU_TCS_PER_DRV 10
#define RPMH_TCS_PER_DRV RPMH_GPU_TCS_PER_DRV
#define RPMH_COMMANDS 16
#define RPMH_LEGACY_RESOURCES 98
#define RPMH_ALC_RESOURCE RPMH_LEGACY_RESOURCES
#define RPMH_RESOURCES (RPMH_LEGACY_RESOURCES + 1)
#define RPMH_DRV_SIZE 0x10000
#define RPMH_CMD_DB_SIZE 0x20000

/*
 * MMIO 0..2: APPS DRV0..2, 3: command-db, 4: display DRV0, 5: GPU RSCC.
 * IRQ indices 0..2 are APPS, 3 is display, 4 is GPU. Sleep GPIOs remain
 * APPS/display only: the GPU sequencer and its trigger wiring are not modeled.
 * All five voter slots share one typed resource backend. GPU exposes its TCS
 * window only; its different low-address sequencer registers are not APPS RSC.
 */
typedef struct QcomRpmhCommand {
    uint32_t msgid;
    uint32_t address;
    uint32_t data;
    uint32_t status;
    uint32_t response;
} QcomRpmhCommand;

typedef struct QcomRpmhTcs {
    uint32_t wait;
    uint32_t control;
    uint32_t enable;
    QcomRpmhCommand commands[RPMH_COMMANDS];
    int32_t cursor;
    int64_t deadline;
    bool running;
    bool stalled;
} QcomRpmhTcs;

typedef struct QcomRpmhDrv {
    QcomSm8250RpmhState *owner;
    MemoryRegion iomem;
    qemu_irq irq;
    uint32_t irq_enable;
    uint32_t irq_status;
    uint32_t wake_hi;
    uint32_t wake_lo;
    bool sleeping;
    QcomRpmhTcs tcs[RPMH_TCS_PER_DRV];
} QcomRpmhDrv;

typedef struct QcomRpmhResource {
    /* Parsed configuration, never inferred from arbitrary command addresses. */
    uint32_t address;
    uint32_t unit;
    uint16_t width;
    uint16_t levels[16];
    uint8_t level_count;
    uint8_t vcd;
    bool present;
    /* Per-DRV requests and BCM staging; only these fields migrate. */
    uint32_t votes[RPMH_VOTERS][4];
    uint32_t staged[RPMH_VOTERS];
    bool dirty[RPMH_VOTERS];
} QcomRpmhResource;

struct QcomSm8250RpmhState {
    SysBusDevice parent_obj;
    QcomRpmhDrv drv[RPMH_VOTERS];
    QcomRpmhResource resources[RPMH_RESOURCES];
    MemoryRegion command_db_region;
    uint8_t command_db[RPMH_CMD_DB_SIZE];
    uint8_t digest[32];
    uint8_t expected_digest[32];
    Clock *xo_board;
    Clock *clocks[RPMH_RESOURCES];
    qemu_irq power[RPMH_RESOURCES];
    QEMUTimer *timer;
    char *cmd_db_file;
    char *cmd_db_sha256;
    uint64_t command_latency_ns;
    /* Latest external levels, including requests deferred by an active TCS. */
    bool sleep_request[RPMH_VOTERS];
    bool reference_cmd_db;
    bool boot_configured;
    bool reference_wait_mask_reserved;
    bool reference_vote_read;
    /* Optional subsections preserve the original four-voter main payload. */
    bool gpu_incoming_seen;
    uint32_t bcm_alc_incoming_policy;
    bool bcm_alc_incoming_seen;
    uint32_t wait_reserved_incoming_policy;
    bool wait_reserved_incoming_seen;
    uint64_t wait_reserved_masked_writes;
    uint32_t wait_reserved_last_voter;
    uint32_t wait_reserved_last_tcs;
    uint32_t wait_reserved_last_raw;
    bool ready;
};

#endif
