/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Finite SM8250/IRIS2 HFI transport reference.
 *
 * This is not a Venus CPU, firmware loader, PAS service, codec or silicon
 * reset image. Explicit board wiring does not attach a production backend.
 * See the source-contract document for the finite reference boundary.
 */
#ifndef HW_MISC_QCOM_VENUS_HFI_H
#define HW_MISC_QCOM_VENUS_HFI_H

#include "hw/core/sysbus.h"
#include "hw/core/clock.h"

#define TYPE_QCOM_VENUS_HFI "qcom-venus-hfi-reference"
OBJECT_DECLARE_SIMPLE_TYPE(QcomVenusHfiState, QCOM_VENUS_HFI)

#define VHF_MMIO_SIZE       0x100000u
#define VHF_QUEUE_COUNT     3u
#define VHF_TABLE_BYTES     192u
#define VHF_HEADER_BYTES    56u
#define VHF_RING_BYTES      819200u
#define VHF_RING_WORDS      (VHF_RING_BYTES / 4u)
#define VHF_COMMAND_MAX     1024u
#define VHF_RESPONSE_MAX    12288u
#define VHF_DOORBELL_BUDGET 32u
#define VHF_IRQ_MESSAGE     (1u << 2)
#define VHF_IRQ_WATCHDOG    (1u << 3)
#define VHF_IRQ_MASK        (VHF_IRQ_MESSAGE | VHF_IRQ_WATCHDOG)

/* Offsets are relative to the 0x0aa00000 Venus aperture, not a subregion. */
enum QcomVenusHfiRegister {
    VHF_A2H_CLEAR       = 0xa001c,
    VHF_CTRL_INIT       = 0xa0048,
    VHF_CTRL_STATUS     = 0xa004c,
    VHF_QT_INFO         = 0xa0050,
    VHF_QT_ADDR         = 0xa0054,
    VHF_SFR_ADDR        = 0xa005c,
    VHF_UC_ADDR         = 0xa0064,
    VHF_UC_SIZE         = 0xa0068,
    VHF_H2X_ENABLE      = 0xa0148,
    VHF_H2A_DOORBELL    = 0xa0150,
    VHF_X2RPMH         = 0xa0168,
    VHF_HW_VERSION     = 0xb0000,
    VHF_IRQ_STATUS     = 0xb000c,
    VHF_IRQ_ENABLE_MASK = 0xb0010,
    VHF_DEBUG_LPI_CTRL = 0xb0054,
    VHF_DEBUG_LPI_STAT = 0xb0058,
    VHF_PRESET         = 0xb0088,
    VHF_CPU_STATUS     = 0xc0010,
    VHF_AON_LPI_CTRL   = 0xe0000,
    VHF_AON_LPI_STAT   = 0xe0004,
};

typedef enum QcomVenusHfiPhase {
    VHF_RESET,
    VHF_WAIT_BACKEND,
    VHF_RUNNING,
    VHF_QUIESCING,
    VHF_SUSPENDED,
    VHF_FAULT,
} QcomVenusHfiPhase;

typedef enum QcomVenusHfiFault {
    VHF_FAULT_NONE,
    VHF_FAULT_CONFIG,
    VHF_FAULT_DMA_READ,
    VHF_FAULT_DMA_WRITE,
    VHF_FAULT_QUEUE,
    VHF_FAULT_PACKET,
    VHF_FAULT_BACKEND,
} QcomVenusHfiFault;

typedef struct QcomVenusHfiQueue {
    uint32_t header;
    uint32_t base;
    uint32_t words;
    uint32_t type;
    uint32_t device_index;
} QcomVenusHfiQueue;

/*
 * Internal transport/backend seam. The production device never attaches an
 * implementation. It cannot load firmware, invoke PAS or infer authentication.
 *
 * command() sees a bounded, copied, little-endian command. A successful call
 * supplies zero or one bounded response. It is never called again when a full
 * MSG ring delays that same response. The callback must not access guest RAM.
 * idle() is a backend observation; queue emptiness is checked independently
 * through the real translating DMA AddressSpace.
 *
 * The only attachment helper in this slice is the test-TU-only API below.
 */
typedef struct QcomVenusHfiBackend {
    bool (*command)(void *opaque, const uint8_t *command, uint32_t bytes,
                    uint8_t *response, uint32_t *response_bytes);
    bool (*idle)(void *opaque);
} QcomVenusHfiBackend;

struct QcomVenusHfiState {
    SysBusDevice parent_obj;
    MemoryRegion mmio;
    qemu_irq irq;
    Clock *core_clk;
    DeviceState *smmu;
    AddressSpace *dma_as;

    bool enabled_reference;
    uint32_t reference_sid;
    bool power_known, power_on;
    bool bus_known, bus_open;
    bool reset_known, reset_held;

    QcomVenusHfiPhase phase;
    QEMUBH *continuation_bh;
    bool continuation_pending;
    QcomVenusHfiFault fault;
    uint32_t config_valid;
    uint32_t uc_addr, uc_size, qt_addr, qt_info, sfr_addr;
    uint32_t irq_pending, irq_mask;
    bool irq_mask_known;
    uint32_t hw_version;
    bool hw_version_known;
    bool status_known, table_valid, core_initialized;
    uint32_t h2x_enable, x2rpmh, aon_control, debug_control;
    bool idle_observed, pc_prep_accepted, pc_ready;
    bool aon_ack, debug_requested;

    QcomVenusHfiQueue queues[VHF_QUEUE_COUNT];
    bool pending_reply;
    uint32_t pending_command_type, pending_read, pending_next;
    uint32_t response_bytes;
    uint8_t response[VHF_RESPONSE_MAX];

    const QcomVenusHfiBackend *backend;
    void *backend_opaque;
    bool backend_admitted;

    /* These count this reset epoch only, not globally unique transactions. */
    uint64_t dma_reads, dma_writes, dma_read_bytes, dma_write_bytes;
    uint64_t commands_consumed, responses_published, budget_yields;
};

/*
 * There is no production exported attach/ready/auth setter. This inline API
 * exists only in the separately linked unit-test translation unit; the normal
 * libqemu object is compiled once, without QCOM_VENUS_HFI_UNIT_TEST.
 *
 * All supplied values are authored fixture inputs, including version and mask.
 * They do not identify an actual firmware image or a physical reset value.
 * Reset clears this admission: a later test epoch requires a fresh call.
 */
#ifdef QCOM_VENUS_HFI_UNIT_TEST
static inline bool
qcom_venus_hfi_test_attach(QcomVenusHfiState *s,
                          const QcomVenusHfiBackend *backend, void *opaque,
                          uint32_t initial_mask, uint32_t version)
{
    if (!s->enabled_reference || s->phase != VHF_RESET ||
        s->backend_admitted || !backend || !backend->command ||
        !backend->idle) {
        return false;
    }
    s->backend = backend;
    s->backend_opaque = opaque;
    s->backend_admitted = true;
    s->irq_mask = initial_mask;
    s->irq_mask_known = true;
    s->hw_version = version;
    s->hw_version_known = true;
    return true;
}
#endif

#endif
