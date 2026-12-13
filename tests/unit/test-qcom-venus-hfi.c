/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * In-process unit tests for the isolated Venus HFI reference.
 *
 * The production QOM object is linked once from libqemu. Only this translation
 * unit receives QCOM_VENUS_HFI_UNIT_TEST. No guest CPU, firmware, PAS, board,
 * host GPU or private device data participates.
 */
#include "qemu/osdep.h"
#include "hw/misc/qcom-venus-hfi.h"
#include "hw/arm/arm-smmuv2.h"
#include "hw/core/qdev-clock.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/resettable.h"
#include "hw/core/irq.h"
#include "migration/vmstate.h"
#include "qapi/error.h"
#include "qemu/bswap.h"
#include "qemu/main-loop.h"
#include "qemu/rcu.h"
#include "system/dma.h"
#include "system/replay.h"
#include "system/system.h"

#ifndef QCOM_VENUS_HFI_UNIT_TEST
#error This test requires its separate test-only attachment API
#endif

#define RAM_PA       UINT64_C(0x80000000)
#define RAM_BYTES    0x800000u
#define DATA_PA      (RAM_PA + 0x200000u)
#define TABLE_IOVA   0x10000u
#define SFR_IOVA     0x310000u
#define SMMU_CB      0x8000u
#define TEST_SID     0x2100u
#define TEST_VERSION 0x60010000u
#define PTE_RW       UINT64_C(0x443)
#define PTE_RO       UINT64_C(0x4c3)
#define Q_RX         32u
#define Q_TX         36u
#define Q_RD         48u
#define Q_WR         52u

typedef struct Fixture {
    MemoryRegion readonly_word;
    MemoryRegion *physical;
    AddressSpace hfi_as;
    AddressSpace *smmu_as;
    DeviceState *smmu;
    QcomVenusHfiState *hfi;
    Clock *carrier;
    qemu_irq irq;
    uint8_t *ram_ptr;
    bool overlay_live;
    bool backend_idle;
    bool bad_backend_response;
    uint32_t pc_prep_error;
    unsigned backend_calls;
    unsigned irq_rises;
    int irq_level;
    bool check_publication;
    bool publication_observed;
    uint32_t irq_msg_start, irq_msg_end, irq_cmd_end, irq_bytes;
    uint8_t irq_packet[24];
} Fixture;

/*
 * The existing SMMUv2 owns stream AddressSpaces which retain their owner. Keep
 * that model and its physical allocation stable for this test process, just as
 * board-created devices normally are. Do not forcibly destroy borrowed streams
 * or claim that unparent/unref synchronously frees that existing model.
 */
static struct {
    MemoryRegion physical, ram;
    AddressSpace smmu_as;
    DeviceState *smmu;
    uint8_t *ram_ptr;
} environment;

static void environment_init(void)
{
    memory_region_init(&environment.physical, NULL, "vhf-unit-physical",
                       UINT64_C(1) << 32);
    g_assert_true(memory_region_init_ram_flags_nomigrate(
        &environment.ram, NULL, "vhf-unit-ram", RAM_BYTES, 0, &error_abort));
    memory_region_add_subregion(&environment.physical, RAM_PA, &environment.ram);
    environment.ram_ptr = memory_region_get_ram_ptr(&environment.ram);
    environment.smmu = qdev_new(TYPE_ARM_SMMUV2);
    object_property_set_link(OBJECT(environment.smmu), "memory",
                              OBJECT(&environment.physical), &error_abort);
    g_assert_true(sysbus_realize(SYS_BUS_DEVICE(environment.smmu), &error_abort));
    address_space_init(&environment.smmu_as,
                       sysbus_mmio_get_region(SYS_BUS_DEVICE(environment.smmu), 0),
                       "vhf-unit-smmu-registers");
    object_unref(OBJECT(environment.smmu)); /* QOM/bus own this process-lifetime model */
}

/* Like system/main.c and the existing fuzz executable, this is a full-system
 * libqemu client with its own main(), not a second system/main.c compilation. */
int (*qemu_main)(void);

static uint32_t qheader(unsigned index)
{
    g_assert_cmpuint(index, <, 3);
    return TABLE_IOVA + 24 + index * 56;
}

static uint32_t qbase(unsigned index)
{
    g_assert_cmpuint(index, <, 3);
    return TABLE_IOVA + 192 + index * 819200;
}

static uint8_t *iova_ptr(Fixture *f, uint32_t address)
{
    g_assert_cmpuint(address, <, 0x400000);
    return f->ram_ptr + 0x200000 + address;
}

static uint32_t ram_word(Fixture *f, uint32_t address)
{
    return ldl_le_p(iova_ptr(f, address));
}

static uint32_t dma_word(Fixture *f, uint32_t iova)
{
    const MemTxAttrs attrs = { .memory = 1 };
    uint32_t value = 0;

    g_assert_cmpint(ldl_le_dma(f->hfi->dma_as, iova, &value, attrs), ==,
                    MEMTX_OK);
    return value;
}

static void set_word(Fixture *f, uint32_t address, uint32_t value)
{
    stl_le_p(iova_ptr(f, address), value);
}

static MemTxResult mmio_write(AddressSpace *as, hwaddr offset, uint32_t value)
{
    uint8_t data[4];

    stl_le_p(data, value);
    return address_space_write(as, offset, MEMTXATTRS_UNSPECIFIED,
                               data, sizeof(data));
}

static MemTxResult mmio_read(AddressSpace *as, hwaddr offset, uint32_t *value)
{
    uint8_t data[4] = { 0 };
    MemTxResult result = address_space_read(as, offset,
                                            MEMTXATTRS_UNSPECIFIED,
                                            data, sizeof(data));

    *value = ldl_le_p(data);
    return result;
}

static void write_ok(Fixture *f, uint32_t offset, uint32_t value)
{
    g_assert_cmpint(mmio_write(&f->hfi_as, offset, value), ==, MEMTX_OK);
}

static uint32_t read_ok(Fixture *f, uint32_t offset)
{
    uint32_t value;

    g_assert_cmpint(mmio_read(&f->hfi_as, offset, &value), ==, MEMTX_OK);
    return value;
}

static void read_rejected(Fixture *f, uint32_t offset)
{
    uint32_t value = 0xdeadbeef;

    g_assert_cmpint(mmio_read(&f->hfi_as, offset, &value), !=, MEMTX_OK);
}

static void smmu_write(Fixture *f, uint32_t offset, uint32_t value)
{
    g_assert_cmpint(mmio_write(f->smmu_as, offset, value), ==, MEMTX_OK);
}

static void smmu_write64(Fixture *f, uint32_t offset, uint64_t value)
{
    uint8_t data[8];

    stq_le_p(data, value);
    g_assert_cmpint(address_space_write(f->smmu_as, offset,
                                        MEMTXATTRS_UNSPECIFIED,
                                        data, sizeof(data)), ==, MEMTX_OK);
}

static void set_leaf(Fixture *f, uint32_t iova, uint64_t flags)
{
    uint32_t page = iova >> 12;
    uint32_t table_offset = 0x2000 + (page / 512) * 4096;

    g_assert_cmpuint(page, <, 1024);
    stq_le_p(f->ram_ptr + table_offset + (page % 512) * 8,
             flags ? (DATA_PA + (uint64_t)page * 4096) | flags : 0);
    /* The real SMMU implements this invalidation; no cached translation is
     * manufactured by the endpoint or by a test DMA replacement. */
    smmu_write(f, 0x68, 0);
}

static void configure_translation(Fixture *f, uint32_t sid)
{
    unsigned page;

    stq_le_p(f->ram_ptr, (RAM_PA + 0x1000) | 3);
    stq_le_p(f->ram_ptr + 0x1000, (RAM_PA + 0x2000) | 3);
    stq_le_p(f->ram_ptr + 0x1008, (RAM_PA + 0x3000) | 3);
    for (page = 0; page < 1024; page++) {
        uint32_t offset = 0x2000 + (page / 512) * 4096 + (page % 512) * 8;
        stq_le_p(f->ram_ptr + offset, (DATA_PA + (uint64_t)page * 4096) |
                 PTE_RW);
    }
    smmu_write(f, 0x1000, 1u << 16);
    smmu_write(f, 0x1800, 1);
    smmu_write(f, SMMU_CB + 0x10, 5 | (7 << 15));
    smmu_write(f, SMMU_CB + 0x30, 25 | (1 << 23));
    smmu_write64(f, SMMU_CB + 0x20, RAM_PA | (UINT64_C(0x42) << 48));
    smmu_write(f, SMMU_CB + 0x38, 0xff);
    smmu_write(f, SMMU_CB, 0x1067);
    smmu_write(f, 0x800, 0x80000000u | sid);
    smmu_write(f, 0xc00, 0);
    smmu_write(f, 0, 0x200436);
}

static void irq_sink(void *opaque, int number, int level)
{
    Fixture *f = opaque;
    unsigned i;

    if (level && !f->irq_level) {
        f->irq_rises++;
    }
    f->irq_level = !!level;
    if (!level || !f->check_publication) {
        return;
    }
    /* Assertion occurs through the actual qemu_irq after all output bytes and
     * both indices have reached RAM. It is not inferred from a C counter. */
    g_assert_cmpuint(ram_word(f, qheader(0) + Q_RD), ==, f->irq_cmd_end);
    g_assert_cmpuint(ram_word(f, qheader(1) + Q_WR), ==, f->irq_msg_end);
    for (i = 0; i < f->irq_bytes; i++) {
        uint32_t offset = (f->irq_msg_start * 4 + i) % 819200;
        g_assert_cmpuint(*iova_ptr(f, qbase(1) + offset), ==, f->irq_packet[i]);
    }
    f->publication_observed = true;
    f->check_publication = false;
}

static bool backend_command(void *opaque, const uint8_t *command,
                             uint32_t bytes, uint8_t *response,
                             uint32_t *response_bytes)
{
    Fixture *f = opaque;
    uint32_t type = ldl_le_p(command + 4);

    f->backend_calls++;
    g_assert_cmpuint(ldl_le_p(command), ==, bytes);
    if (type == 0x10001) {
        /* HFI6 still requires size > 16 and num_properties > 0. This property
         * is authored unit input, not an observed firmware capability. */
        stl_le_p(response, f->bad_backend_response ? 16 : 24);
        stl_le_p(response + 4, 0x20001);
        stl_le_p(response + 8, 0);
        stl_le_p(response + 12, f->bad_backend_response ? 0 : 1);
        stl_le_p(response + 16, 0x1010);
        stl_le_p(response + 20, 1);
        *response_bytes = f->bad_backend_response ? 16 : 24;
    } else if (type == 0x10002) {
        stl_le_p(response, 12);
        stl_le_p(response + 4, 0x20002);
        stl_le_p(response + 8, f->pc_prep_error);
        *response_bytes = f->bad_backend_response ? 8 : 12;
    } else {
        g_assert_true(type == 0x10005 || type == 0x10006);
        *response_bytes = 0;
    }
    return true;
}

static bool backend_idle(void *opaque)
{
    return ((Fixture *)opaque)->backend_idle;
}

static const QcomVenusHfiBackend backend = {
    .command = backend_command,
    .idle = backend_idle,
};

static void inputs(Fixture *f, unsigned line, bool value)
{
    qemu_set_irq(qdev_get_gpio_in_named(DEVICE(f->hfi), "inputs", line), value);
}

static void fixture_init(Fixture *f, bool enabled, bool admitted, uint32_t sid)
{
    memset(f, 0, sizeof(*f));
    f->backend_idle = true;
    f->physical = &environment.physical;
    f->smmu_as = &environment.smmu_as;
    f->smmu = environment.smmu;
    f->ram_ptr = environment.ram_ptr;
    resettable_reset(OBJECT(f->smmu), RESET_TYPE_COLD);
    memset(f->ram_ptr, 0, RAM_BYTES);
    configure_translation(f, sid);

    f->hfi = QCOM_VENUS_HFI(qdev_new(TYPE_QCOM_VENUS_HFI));
    if (enabled) {
        qdev_prop_set_bit(DEVICE(f->hfi), "enabled-reference", true);
        qdev_prop_set_uint32(DEVICE(f->hfi), "reference-sid", sid);
        object_property_set_link(OBJECT(f->hfi), "smmu", OBJECT(f->smmu),
                                  &error_abort);
    }
    f->carrier = clock_new(OBJECT(f->hfi), "authored-core");
    clock_set_hz(f->carrier, 240000000);
    qdev_connect_clock_in(DEVICE(f->hfi), "core", f->carrier);
    g_assert_true(sysbus_realize(SYS_BUS_DEVICE(f->hfi), &error_abort));
    address_space_init(&f->hfi_as, &f->hfi->mmio, "vhf-unit-registers");
    f->irq = qemu_allocate_irq(irq_sink, f, 0);
    sysbus_connect_irq(SYS_BUS_DEVICE(f->hfi), 0, f->irq);
    resettable_reset(OBJECT(f->hfi), RESET_TYPE_COLD);
    inputs(f, 0, true);
    inputs(f, 1, true);
    inputs(f, 2, true);
    inputs(f, 3, true);
    inputs(f, 4, true);
    inputs(f, 5, false);
    if (admitted) {
        g_assert_true(qcom_venus_hfi_test_attach(f->hfi, &backend, f, 0,
                                                TEST_VERSION));
    }
}

static void remove_overlay(Fixture *f)
{
    if (f->overlay_live) {
        memory_region_del_subregion(f->physical, &f->readonly_word);
        drain_call_rcu(); /* old physical FlatViews must release this RAM */
        object_unparent(OBJECT(&f->readonly_word));
        drain_call_rcu();
        f->overlay_live = false;
    }
}

static void fixture_destroy(Fixture *f)
{
    /*
     * address_space_destroy queues an RCU callback containing this stack AS.
     * Drain it before either the endpoint or Fixture storage can disappear.
     * drain_call_rcu temporarily releases/reacquires the BQL itself.
     */
    address_space_destroy(&f->hfi_as);
    drain_call_rcu();
    sysbus_connect_irq(SYS_BUS_DEVICE(f->hfi), 0, NULL);
    object_unparent(OBJECT(f->irq));
    object_unparent(OBJECT(f->hfi));
    object_unref(OBJECT(f->hfi));
    qemu_free_irq(f->irq);
    remove_overlay(f);
    drain_call_rcu();
    /* SMMU plus 8 MiB RAM remain owned by the process environment. */
}

static void queue_fixture(Fixture *f, uint32_t cmd_index, uint32_t msg_index)
{
    unsigned i;

    memset(iova_ptr(f, TABLE_IOVA), 0, 192 + 3 * 819200);
    set_word(f, TABLE_IOVA + 4, 192);
    set_word(f, TABLE_IOVA + 8, 24);
    set_word(f, TABLE_IOVA + 12, 56);
    set_word(f, TABLE_IOVA + 16, 3);
    set_word(f, TABLE_IOVA + 20, 3);
    for (i = 0; i < 3; i++) {
        uint32_t h = qheader(i);
        uint32_t index = i == 0 ? cmd_index : (i == 1 ? msg_index : 0);
        set_word(f, h, 1);
        set_word(f, h + 4, qbase(i));
        set_word(f, h + 8, 0x01010000u | i);
        set_word(f, h + 12, 204800); /* dwords, not bytes or packet capacity */
        set_word(f, h + 20, 0xa5a5a5a5); /* deliberately unspecified drop count */
        set_word(f, h + 24, 1);
        set_word(f, h + 28, 1);
        set_word(f, h + Q_RX, 1);
        set_word(f, h + Q_RD, index);
        set_word(f, h + Q_WR, index);
    }
    set_word(f, SFR_IOVA, 4096);
}

static void configure_interface(Fixture *f)
{
    write_ok(f, VHF_UC_ADDR, TABLE_IOVA);
    write_ok(f, VHF_UC_SIZE, 0x300000);
    write_ok(f, VHF_QT_ADDR, TABLE_IOVA);
    write_ok(f, VHF_QT_INFO, 1);
    write_ok(f, VHF_SFR_ADDR, SFR_IOVA);
}

static uint32_t enqueue(Fixture *f, const uint32_t *words, unsigned count)
{
    uint32_t index = ram_word(f, qheader(0) + Q_WR);
    unsigned i;

    for (i = 0; i < count; i++) {
        set_word(f, qbase(0) + index * 4, words[i]);
        index = (index + 1) % 204800;
    }
    set_word(f, qheader(0) + Q_WR, index);
    return index;
}

static void drain_message(Fixture *f)
{
    set_word(f, qheader(1) + Q_RD, ram_word(f, qheader(1) + Q_WR));
}

static void arm_init_irq(Fixture *f, uint32_t msg_start, uint32_t cmd_end)
{
    const uint32_t response[] = { 24, 0x20001, 0, 1, 0x1010, 1 };
    unsigned i;

    for (i = 0; i < G_N_ELEMENTS(response); i++) {
        stl_le_p(f->irq_packet + i * 4, response[i]);
    }
    f->irq_bytes = sizeof(response);
    f->irq_msg_start = msg_start;
    f->irq_msg_end = (msg_start + 6) % 204800;
    f->irq_cmd_end = cmd_end;
    f->publication_observed = false;
    f->check_publication = true;
}

static void initial_response(Fixture *f)
{
    const uint32_t init[] = { 12, 0x10001, 1 };

    queue_fixture(f, 0, 0);
    configure_interface(f);
    write_ok(f, VHF_CTRL_INIT, 1);
    arm_init_irq(f, 0, enqueue(f, init, G_N_ELEMENTS(init)));
    write_ok(f, VHF_H2A_DOORBELL, 1);
    g_assert_true(f->publication_observed);
    g_assert_true(f->hfi->core_initialized);
}

static void readonly_index(Fixture *f, uint32_t iova)
{
    g_assert_false(f->overlay_live);
    g_assert_true(memory_region_init_ram_flags_nomigrate(
        &f->readonly_word, NULL, "vhf-unit-readonly-index", 4, 0, &error_abort));
    stl_le_p(memory_region_get_ram_ptr(&f->readonly_word), ram_word(f, iova));
    memory_region_set_readonly(&f->readonly_word, true);
    memory_region_add_subregion_overlap(f->physical, DATA_PA + iova,
                                        &f->readonly_word, 1);
    f->overlay_live = true;
}

static void test_defaults_and_no_backend(void)
{
    Fixture f;
    uint32_t value;
    uint64_t reads;
    const uint32_t init[] = { 12, 0x10001, 1 };
    DeviceClass *dc;

    fixture_init(&f, false, false, TEST_SID);
    dc = DEVICE_GET_CLASS(f.hfi);
    g_assert_false(dc->user_creatable);
    g_assert_nonnull(dc->vmsd);
    g_assert_true(dc->vmsd->unmigratable);
    g_assert_null(object_property_find(OBJECT(f.hfi), "ready"));
    g_assert_null(object_property_find(OBJECT(f.hfi), "authenticated"));
    g_assert_null(object_property_find(OBJECT(f.hfi), "backend"));
    g_assert_false(qcom_venus_hfi_test_attach(f.hfi, &backend, &f, 0,
                                             TEST_VERSION));
    read_rejected(&f, VHF_IRQ_STATUS);
    g_assert_cmpint(mmio_write(&f.hfi_as, VHF_CTRL_INIT, 1), !=, MEMTX_OK);
    g_assert_cmpuint(f.hfi->dma_reads, ==, 0);
    fixture_destroy(&f);

    fixture_init(&f, true, false, TEST_SID);
    read_rejected(&f, VHF_HW_VERSION);
    read_rejected(&f, VHF_IRQ_ENABLE_MASK);
    read_rejected(&f, VHF_CTRL_STATUS);
    queue_fixture(&f, 0, 0);
    configure_interface(&f);
    inputs(&f, 2, false);
    reads = f.hfi->dma_reads;
    g_assert_cmpint(mmio_write(&f.hfi_as, VHF_CTRL_INIT, 1), !=, MEMTX_OK);
    g_assert_cmpuint(f.hfi->dma_reads, ==, reads);
    inputs(&f, 2, true);
    write_ok(&f, VHF_CTRL_INIT, 1);
    g_assert_cmpint(f.hfi->phase, ==, VHF_WAIT_BACKEND);
    g_assert_cmpuint(read_ok(&f, VHF_CTRL_STATUS), ==, 0);
    g_assert_false(qcom_venus_hfi_test_attach(f.hfi, &backend, &f, 0,
                                             TEST_VERSION));
    enqueue(&f, init, G_N_ELEMENTS(init));
    reads = f.hfi->dma_reads;
    g_assert_cmpint(mmio_write(&f.hfi_as, VHF_H2A_DOORBELL, 1), !=, MEMTX_OK);
    g_assert_cmpuint(f.hfi->dma_reads, ==, reads);
    g_assert_cmpuint(ram_word(&f, qheader(0) + Q_RD), ==, 0);
    g_assert_cmpuint(ram_word(&f, qheader(1) + Q_WR), ==, 0);
    g_assert_cmpuint(f.backend_calls, ==, 0);
    g_assert_cmpint(f.irq_level, ==, 0);
    write_ok(&f, VHF_QT_INFO, 1);
    reads = f.hfi->dma_reads;
    g_assert_cmpint(mmio_read(&f.hfi_as, VHF_CTRL_STATUS, &value), !=, MEMTX_OK);
    g_assert_cmpuint(f.hfi->dma_reads, ==, reads);
    fixture_destroy(&f);
}

static void test_table_contract(void)
{
    unsigned variant;

    /* Each mutation reaches actual device MMIO and translating table reads.
     * None is substituted by a host-side copy of the production validator. */
    for (variant = 0; variant < 9; variant++) {
        Fixture f;
        uint8_t before[192];

        fixture_init(&f, true, true, TEST_SID);
        queue_fixture(&f, 0, 0);
        configure_interface(&f);
        switch (variant) {
        case 0: set_word(&f, TABLE_IOVA + 20, 2); break;
        case 1: set_word(&f, qheader(1) + 12, 819200); break;
        case 2: set_word(&f, qheader(1) + 4, qbase(0)); break;
        case 3: set_word(&f, qheader(0) + Q_RD, 204800); break;
        case 4: set_word(&f, qheader(2) + Q_RX, 2); break;
        case 5: set_word(&f, qheader(1) + 24, 0); break;
        case 6: set_word(&f, SFR_IOVA, 8192); break;
        case 7: write_ok(&f, VHF_UC_SIZE, 0x259000); break;
        case 8: write_ok(&f, VHF_QT_ADDR, TABLE_IOVA + 4); break;
        default: g_assert_not_reached();
        }
        memcpy(before, iova_ptr(&f, TABLE_IOVA), sizeof(before));
        g_assert_cmpint(mmio_write(&f.hfi_as, VHF_CTRL_INIT, 1), !=, MEMTX_OK);
        g_assert_cmpint(f.hfi->phase, ==, VHF_FAULT);
        g_assert_cmpuint(f.backend_calls, ==, 0);
        g_assert_cmpuint(f.hfi->dma_writes, ==, 0);
        g_assert_cmpmem(before, sizeof(before),
                        iova_ptr(&f, TABLE_IOVA), sizeof(before));
        read_rejected(&f, VHF_CTRL_STATUS);
        fixture_destroy(&f);
    }
}

static void test_translated_init_irq(void)
{
    Fixture f;

    /* Exercise the other DT-matched SID explicitly; neither is inferred as the
     * physical initiator. The physical allocation cannot be reached at IOVA. */
    fixture_init(&f, true, true, 0x2500);
    g_assert_true(arm_smmuv2_dma_translation_enabled(f.smmu, 0x2500));
    g_assert_cmpuint(DATA_PA + TABLE_IOVA, !=, TABLE_IOVA);
    initial_response(&f);
    g_assert_cmpuint(f.backend_calls, ==, 1);
    g_assert_cmpuint(f.hfi->commands_consumed, ==, 1);
    g_assert_cmpuint(f.hfi->responses_published, ==, 1);
    g_assert_cmpuint(f.hfi->dma_reads, >, 0);
    g_assert_cmpuint(f.hfi->dma_writes, >, 0);
    g_assert_cmpuint(read_ok(&f, VHF_HW_VERSION), ==, TEST_VERSION);
    g_assert_cmpuint(read_ok(&f, VHF_CTRL_STATUS), ==, 1);
    g_assert_cmpuint(f.irq_rises, ==, 1);
    write_ok(&f, VHF_IRQ_ENABLE_MASK, VHF_IRQ_MESSAGE);
    g_assert_cmpint(f.irq_level, ==, 0);
    g_assert_cmpuint(read_ok(&f, VHF_IRQ_STATUS), ==, VHF_IRQ_MESSAGE);
    write_ok(&f, VHF_IRQ_ENABLE_MASK, 0);
    g_assert_cmpint(f.irq_level, ==, 1);
    g_assert_cmpuint(f.irq_rises, ==, 2);
    g_assert_cmpint(mmio_write(&f.hfi_as, 0xb0014, 1), !=, MEMTX_OK);
    g_assert_cmpint(f.irq_level, ==, 1);
    write_ok(&f, VHF_A2H_CLEAR, 1);
    g_assert_cmpint(f.irq_level, ==, 0);
    g_assert_cmpuint(read_ok(&f, VHF_IRQ_STATUS), ==, 0);
    g_assert_cmpint(mmio_write(&f.hfi_as, VHF_A2H_CLEAR, 2), !=, MEMTX_OK);
    g_assert_cmpint(mmio_write(&f.hfi_as, VHF_IRQ_ENABLE_MASK, 1), !=, MEMTX_OK);
    fixture_destroy(&f);
}

static void test_msg_rx_req(void)
{
    Fixture f;
    unsigned before;
    const uint32_t init[] = { 12, 0x10001, 1 };

    fixture_init(&f, true, true, TEST_SID);
    initial_response(&f);
    drain_message(&f);
    write_ok(&f, VHF_A2H_CLEAR, 1);
    write_ok(&f, VHF_H2X_ENABLE, 0);
    before = f.irq_rises;
    set_word(&f, qheader(1) + Q_RX, 0);
    enqueue(&f, init, G_N_ELEMENTS(init));
    write_ok(&f, VHF_H2A_DOORBELL, 1);
    g_assert_cmpuint(ram_word(&f, qheader(1) + Q_WR), ==, 12);
    g_assert_cmpuint(f.hfi->responses_published, ==, 2);
    g_assert_cmpuint(read_ok(&f, VHF_IRQ_STATUS), ==, 0);
    g_assert_cmpuint(f.irq_rises, ==, before);
    g_assert_cmpint(f.irq_level, ==, 0);

    set_word(&f, qheader(1) + Q_RX, 1);
    arm_init_irq(&f, 12, enqueue(&f, init, G_N_ELEMENTS(init)));
    write_ok(&f, VHF_H2A_DOORBELL, 1);
    g_assert_true(f.publication_observed);
    g_assert_cmpuint(f.irq_rises, ==, before + 1);
    set_word(&f, qheader(1) + Q_RX, 0);
    enqueue(&f, init, G_N_ELEMENTS(init));
    write_ok(&f, VHF_H2A_DOORBELL, 1);
    g_assert_cmpuint(ram_word(&f, qheader(1) + Q_WR), ==, 24);
    g_assert_cmpuint(read_ok(&f, VHF_IRQ_STATUS), ==, VHF_IRQ_MESSAGE);
    g_assert_cmpint(f.irq_level, ==, 1);
    g_assert_cmpuint(f.irq_rises, ==, before + 1);
    write_ok(&f, VHF_A2H_CLEAR, 1);
    g_assert_cmpint(f.irq_level, ==, 0);
    fixture_destroy(&f);
}

static void test_ring_wrap(void)
{
    Fixture f;
    const uint32_t init[] = { 12, 0x10001, 1 };

    fixture_init(&f, true, true, TEST_SID);
    queue_fixture(&f, 204799, 204798);
    configure_interface(&f);
    write_ok(&f, VHF_CTRL_INIT, 1);
    arm_init_irq(&f, 204798, enqueue(&f, init, G_N_ELEMENTS(init)));
    write_ok(&f, VHF_H2A_DOORBELL, 1);
    g_assert_true(f.publication_observed);
    g_assert_cmpuint(ram_word(&f, qheader(0) + Q_RD), ==, 2);
    g_assert_cmpuint(ram_word(&f, qheader(1) + Q_WR), ==, 4);
    g_assert_cmpuint(ram_word(&f, qbase(1) + 819200 - 8), ==, 24);
    g_assert_cmpuint(ram_word(&f, qbase(1) + 819200 - 4), ==, 0x20001);
    g_assert_cmpuint(ram_word(&f, qbase(1)), ==, 0);
    g_assert_cmpuint(ram_word(&f, qbase(1) + 4), ==, 1);
    g_assert_cmpuint(ram_word(&f, qbase(1) + 8), ==, 0x1010);
    g_assert_cmpuint(ram_word(&f, qbase(1) + 12), ==, 1);
    fixture_destroy(&f);
}

static void test_full_retry(void)
{
    Fixture f;
    const uint32_t init[] = { 12, 0x10001, 1 };

    fixture_init(&f, true, true, TEST_SID);
    queue_fixture(&f, 0, 0);
    set_word(&f, qheader(1) + Q_RD, 6); /* only five usable free dwords */
    configure_interface(&f);
    write_ok(&f, VHF_CTRL_INIT, 1);
    enqueue(&f, init, G_N_ELEMENTS(init));
    write_ok(&f, VHF_H2A_DOORBELL, 1);
    g_assert_cmpuint(f.backend_calls, ==, 1);
    g_assert_cmpuint(f.hfi->commands_consumed, ==, 0);
    g_assert_true(f.hfi->pending_reply);
    g_assert_cmpuint(ram_word(&f, qheader(0) + Q_RD), ==, 0);
    g_assert_cmpuint(ram_word(&f, qheader(1) + Q_WR), ==, 0);
    g_assert_cmpuint(ram_word(&f, qheader(1) + Q_TX), ==, 1);
    g_assert_cmpint(f.irq_level, ==, 0);
    read_ok(&f, VHF_CTRL_STATUS);
    g_assert_false(f.hfi->pc_ready);
    drain_message(&f);
    g_assert_cmpuint(f.backend_calls, ==, 1);
    g_assert_cmpuint(f.hfi->commands_consumed, ==, 0);
    arm_init_irq(&f, 0, 3);
    write_ok(&f, VHF_H2A_DOORBELL, 1);
    g_assert_true(f.publication_observed);
    g_assert_cmpuint(f.backend_calls, ==, 1);
    g_assert_cmpuint(f.hfi->commands_consumed, ==, 1);
    g_assert_cmpuint(ram_word(&f, qheader(1) + Q_TX), ==, 0);
    g_assert_false(f.hfi->pending_reply);
    fixture_destroy(&f);
}

static void test_doorbell_budget(void)
{
    Fixture f;
    unsigned i;
    uint64_t reads, writes;
    const uint32_t get[] = { 16, 0x10006, 1, 6 };

    fixture_init(&f, true, true, TEST_SID);
    queue_fixture(&f, 0, 0);
    configure_interface(&f);
    write_ok(&f, VHF_CTRL_INIT, 1);
    for (i = 0; i < 65; i++) {
        enqueue(&f, get, G_N_ELEMENTS(get));
    }
    write_ok(&f, VHF_H2A_DOORBELL, 1);
    g_assert_cmpuint(f.backend_calls, ==, 32);
    g_assert_cmpuint(f.hfi->commands_consumed, ==, 32);
    g_assert_cmpuint(ram_word(&f, qheader(0) + Q_RD), ==, 128);
    g_assert_cmpuint(ram_word(&f, qheader(0) + Q_WR), ==, 260);
    g_assert_cmpuint(ram_word(&f, qheader(0) + Q_RX), ==, 1);
    g_assert_cmpuint(f.hfi->budget_yields, ==, 1);
    g_assert_true(f.hfi->continuation_pending);
    read_ok(&f, VHF_CTRL_STATUS);
    g_assert_cmpuint(f.backend_calls, ==, 32);

    /* Each real BH poll takes one pending-list slice. No second doorbell. */
    aio_bh_poll(qemu_get_aio_context());
    g_assert_cmpuint(f.backend_calls, ==, 64);
    g_assert_cmpuint(f.hfi->commands_consumed, ==, 64);
    g_assert_cmpuint(ram_word(&f, qheader(0) + Q_RD), ==, 256);
    g_assert_cmpuint(f.hfi->budget_yields, ==, 2);
    g_assert_true(f.hfi->continuation_pending);
    aio_bh_poll(qemu_get_aio_context());
    g_assert_cmpuint(f.backend_calls, ==, 65);
    g_assert_cmpuint(f.hfi->commands_consumed, ==, 65);
    g_assert_cmpuint(ram_word(&f, qheader(0) + Q_RD), ==, 260);
    g_assert_cmpuint(ram_word(&f, qheader(0) + Q_WR), ==, 260);
    g_assert_cmpuint(f.hfi->budget_yields, ==, 2);
    g_assert_false(f.hfi->continuation_pending);
    g_assert_cmpuint(f.hfi->responses_published, ==, 0);
    g_assert_cmpint(f.irq_level, ==, 0);
    reads = f.hfi->dma_reads;
    writes = f.hfi->dma_writes;
    aio_bh_poll(qemu_get_aio_context());
    g_assert_cmpuint(f.backend_calls, ==, 65);
    g_assert_cmpuint(f.hfi->dma_reads, ==, reads);
    g_assert_cmpuint(f.hfi->dma_writes, ==, writes);
    fixture_destroy(&f);
}

static void test_translation_faults(void)
{
    unsigned variant;
    const uint32_t init[] = { 12, 0x10001, 1 };

    for (variant = 0; variant < 4; variant++) {
        Fixture f;
        uint32_t fsr, initial_index = variant == 2 ? 1024 : 0;

        fixture_init(&f, true, true, TEST_SID);
        queue_fixture(&f, initial_index, 0);
        configure_interface(&f);
        if (variant == 0) {
            /* Architectural bypass is a valid SMMU mode, but it does not
             * qualify this explicitly translating transport reference. */
            smmu_write(&f, 0, 0x200437);
            g_assert_false(arm_smmuv2_dma_translation_enabled(f.smmu, TEST_SID));
            g_assert_cmpint(mmio_write(&f.hfi_as, VHF_CTRL_INIT, 1), !=,
                           MEMTX_OK);
        } else if (variant == 1) {
            set_leaf(&f, TABLE_IOVA, 0);
            g_assert_true(arm_smmuv2_dma_translation_enabled(f.smmu, TEST_SID));
            g_assert_cmpint(mmio_write(&f.hfi_as, VHF_CTRL_INIT, 1), !=,
                           MEMTX_OK);
        } else {
            write_ok(&f, VHF_CTRL_INIT, 1);
            enqueue(&f, init, G_N_ELEMENTS(init));
            if (variant == 2) {
                set_leaf(&f, qbase(0) + initial_index * 4, 0);
            } else {
                set_leaf(&f, qbase(1), PTE_RO);
            }
            g_assert_cmpint(mmio_write(&f.hfi_as, VHF_H2A_DOORBELL, 1), !=,
                           MEMTX_OK);
        }
        if (variant != 0) {
            g_assert_cmpint(mmio_read(f.smmu_as, SMMU_CB + 0x58, &fsr), ==,
                           MEMTX_OK);
            g_assert_cmpuint(fsr & 0x800001feu, !=, 0);
        }
        g_assert_cmpint(f.hfi->phase, ==, VHF_FAULT);
        g_assert_cmpuint(f.backend_calls, ==, variant == 3 ? 1 : 0);
        g_assert_cmpuint(f.hfi->commands_consumed, ==, variant == 3 ? 1 : 0);
        g_assert_cmpuint(ram_word(&f, qheader(0) + Q_RD), ==,
                         variant == 3 ? 3 : initial_index);
        g_assert_cmpuint(ram_word(&f, qheader(1) + Q_WR), ==, 0);
        g_assert_cmpuint(f.hfi->responses_published, ==, 0);
        g_assert_cmpuint(read_ok(&f, VHF_IRQ_STATUS), ==, 0);
        g_assert_cmpint(f.irq_level, ==, 0);
        read_rejected(&f, VHF_CTRL_STATUS);
        fixture_destroy(&f);
    }
}

static void test_index_commit_faults(void)
{
    unsigned output_index;
    const uint32_t init[] = { 12, 0x10001, 1 };

    for (output_index = 0; output_index < 2; output_index++) {
        Fixture f;
        uint64_t reads, writes;
        uint32_t index_iova = qheader(output_index) +
                              (output_index ? Q_WR : Q_RD);

        fixture_init(&f, true, true, TEST_SID);
        queue_fixture(&f, 0, 0);
        configure_interface(&f);
        write_ok(&f, VHF_CTRL_INIT, 1);
        enqueue(&f, init, G_N_ELEMENTS(init));
        /*
         * The 4-byte ordinary RAM overlay permits reads through the real
         * translated AS. A non-debug write to readonly RAM reaches the
         * original unassigned ops and returns MEMTX_DECODE_ERROR. No DMA
         * callback or predicate is mocked.
         */
        readonly_index(&f, index_iova);
        /* Make the backing RAM distinguishable from the translated overlay. */
        set_word(&f, index_iova, UINT32_MAX);
        g_assert_cmpint(mmio_write(&f.hfi_as, VHF_H2A_DOORBELL, 1), !=,
                       MEMTX_OK);
        g_assert_cmpint(f.hfi->fault, ==, VHF_FAULT_DMA_WRITE);
        g_assert_cmpint(f.hfi->phase, ==, VHF_FAULT);
        g_assert_cmpuint(f.backend_calls, ==, 1);
        g_assert_cmpuint(f.hfi->commands_consumed, ==, output_index);
        g_assert_cmpuint(ram_word(&f, index_iova), ==, UINT32_MAX);
        g_assert_cmpuint(dma_word(&f, qheader(0) + Q_RD), ==,
                         output_index ? 3 : 0);
        g_assert_cmpuint(ram_word(&f, qbase(1)), ==, output_index ? 24 : 0);
        if (output_index) {
            g_assert_cmpuint(ram_word(&f, qbase(1) + 20), ==, 1);
        }
        g_assert_cmpuint(dma_word(&f, qheader(1) + Q_WR), ==, 0);
        g_assert_cmpuint(f.hfi->responses_published, ==, 0);
        g_assert_cmpuint(read_ok(&f, VHF_IRQ_STATUS), ==, 0);
        g_assert_cmpint(f.irq_level, ==, 0);
        reads = f.hfi->dma_reads;
        writes = f.hfi->dma_writes;
        g_assert_cmpint(mmio_write(&f.hfi_as, VHF_H2A_DOORBELL, 1), !=,
                       MEMTX_OK);
        g_assert_cmpuint(f.backend_calls, ==, 1);
        g_assert_cmpuint(f.hfi->dma_reads, ==, reads);
        g_assert_cmpuint(f.hfi->dma_writes, ==, writes);
        fixture_destroy(&f);
    }
}

static void test_partial_output_fault(void)
{
    Fixture f;
    uint32_t fsr;
    const uint32_t init[] = { 12, 0x10001, 1 };

    fixture_init(&f, true, true, TEST_SID);
    queue_fixture(&f, 0, 204798);
    configure_interface(&f);
    write_ok(&f, VHF_CTRL_INIT, 1);
    enqueue(&f, init, G_N_ELEMENTS(init));
    /* The end of MSG is writable; its start is a different, read-only page. */
    g_assert_cmpuint((qbase(1) + 819200 - 8) >> 12, !=, qbase(1) >> 12);
    set_leaf(&f, qbase(1), PTE_RO);
    g_assert_cmpint(mmio_write(&f.hfi_as, VHF_H2A_DOORBELL, 1), !=, MEMTX_OK);
    g_assert_cmpuint(ram_word(&f, qbase(1) + 819200 - 8), ==, 24);
    g_assert_cmpuint(ram_word(&f, qbase(1) + 819200 - 4), ==, 0x20001);
    g_assert_cmpuint(ram_word(&f, qbase(1)), ==, 0);
    g_assert_cmpuint(ram_word(&f, qbase(1) + 4), ==, 0);
    g_assert_cmpuint(ram_word(&f, qheader(0) + Q_RD), ==, 3);
    g_assert_cmpuint(ram_word(&f, qheader(1) + Q_WR), ==, 204798);
    g_assert_cmpuint(f.backend_calls, ==, 1);
    g_assert_cmpuint(f.hfi->commands_consumed, ==, 1);
    g_assert_cmpuint(f.hfi->responses_published, ==, 0);
    g_assert_cmpint(mmio_read(f.smmu_as, SMMU_CB + 0x58, &fsr), ==, MEMTX_OK);
    g_assert_cmpuint(fsr & (1u << 3), !=, 0);
    g_assert_cmpuint(read_ok(&f, VHF_IRQ_STATUS), ==, 0);
    g_assert_cmpint(f.irq_level, ==, 0);
    read_rejected(&f, VHF_CTRL_STATUS);
    fixture_destroy(&f);
}

static void test_packet_and_ownership_failures(void)
{
    unsigned variant;
    const uint32_t init[] = { 12, 0x10001, 1 };

    for (variant = 0; variant < 6; variant++) {
        Fixture f;
        uint32_t packet[] = { 12, 0x10001, 1 };

        fixture_init(&f, true, true, TEST_SID);
        queue_fixture(&f, 0, 0);
        configure_interface(&f);
        write_ok(&f, VHF_CTRL_INIT, 1);
        if (variant == 0) {
            packet[1] = 0x100ff;
        } else if (variant == 1) {
            packet[0] = 1028;
        } else if (variant == 2) {
            packet[2] = 2;
        } else if (variant == 3) {
            f.bad_backend_response = true;
        }
        enqueue(&f, packet, G_N_ELEMENTS(packet));
        if (variant == 4) {
            set_word(&f, qheader(0) + Q_RD, 1);
        } else if (variant == 5) {
            set_word(&f, qheader(1) + Q_WR, 1);
        }
        g_assert_cmpint(mmio_write(&f.hfi_as, VHF_H2A_DOORBELL, 1), !=,
                       MEMTX_OK);
        g_assert_cmpint(f.hfi->phase, ==, VHF_FAULT);
        g_assert_cmpuint(f.backend_calls, ==,
                         (variant == 3 || variant == 5) ? 1 : 0);
        g_assert_cmpuint(f.hfi->commands_consumed, ==, 0);
        g_assert_cmpuint(f.hfi->responses_published, ==, 0);
        g_assert_cmpint(f.irq_level, ==, 0);
        fixture_destroy(&f);
    }
    {
        Fixture f;
        uint32_t invalid[] = { 12, 0x100ff, 1 };

        fixture_init(&f, true, true, TEST_SID);
        initial_response(&f);
        enqueue(&f, invalid, G_N_ELEMENTS(init));
        g_assert_cmpint(mmio_write(&f.hfi_as, VHF_H2A_DOORBELL, 1), !=,
                       MEMTX_OK);
        /* A later fault neither clears the earlier message source nor
         * fabricates watchdog bit 3. */
        g_assert_cmpuint(read_ok(&f, VHF_IRQ_STATUS), ==, VHF_IRQ_MESSAGE);
        g_assert_cmpint(f.irq_level, ==, 1);
        g_assert_cmpuint(f.backend_calls, ==, 1);
        write_ok(&f, VHF_A2H_CLEAR, 1);
        g_assert_cmpint(f.irq_level, ==, 0);
        fixture_destroy(&f);
    }
}

static void test_reset_and_external_gates(void)
{
    Fixture f;
    uint8_t *before;
    uint64_t reads, writes;
    const uint32_t init[] = { 12, 0x10001, 1 };

    fixture_init(&f, true, true, TEST_SID);
    queue_fixture(&f, 0, 0);
    set_word(&f, qheader(1) + Q_RD, 6);
    configure_interface(&f);
    write_ok(&f, VHF_CTRL_INIT, 1);
    enqueue(&f, init, G_N_ELEMENTS(init));
    write_ok(&f, VHF_H2A_DOORBELL, 1);
    g_assert_true(f.hfi->pending_reply);
    g_assert_cmpuint(f.backend_calls, ==, 1);
    reads = f.hfi->dma_reads;
    writes = f.hfi->dma_writes;
    inputs(&f, 3, false);
    g_assert_cmpint(mmio_write(&f.hfi_as, VHF_H2A_DOORBELL, 1), !=, MEMTX_OK);
    inputs(&f, 3, true);
    clock_update_hz(f.carrier, 0);
    g_assert_cmpint(mmio_write(&f.hfi_as, VHF_H2A_DOORBELL, 1), !=, MEMTX_OK);
    clock_update_hz(f.carrier, 240000000);
    g_assert_cmpuint(f.hfi->dma_reads, ==, reads);
    g_assert_cmpuint(f.hfi->dma_writes, ==, writes);
    g_assert_cmpuint(f.backend_calls, ==, 1);
    g_assert_true(f.hfi->pending_reply);

    before = g_malloc(RAM_BYTES);
    memcpy(before, f.ram_ptr, RAM_BYTES);
    inputs(&f, 5, true);
    g_assert_cmpmem(before, RAM_BYTES, f.ram_ptr, RAM_BYTES);
    g_free(before);
    g_assert_cmpuint(f.backend_calls, ==, 1);
    g_assert_cmpint(f.hfi->phase, ==, VHF_RESET);
    g_assert_false(f.hfi->pending_reply);
    g_assert_false(f.hfi->backend_admitted);
    g_assert_cmpint(f.irq_level, ==, 0);
    inputs(&f, 5, false);
    read_rejected(&f, VHF_HW_VERSION);
    read_rejected(&f, VHF_IRQ_ENABLE_MASK);
    read_rejected(&f, VHF_CTRL_STATUS);
    configure_interface(&f);
    write_ok(&f, VHF_CTRL_INIT, 1);
    g_assert_cmpuint(read_ok(&f, VHF_CTRL_STATUS), ==, 0);
    g_assert_cmpint(mmio_write(&f.hfi_as, VHF_H2A_DOORBELL, 1), !=, MEMTX_OK);
    g_assert_cmpuint(f.backend_calls, ==, 1);

    /*
     * Reset does not promise that old unconsumed RAM can never be submitted
     * again. A new authored admission, reinitialization and actual doorbell
     * may deliberately consume it. Nothing automatically replays the cache.
     */
    resettable_reset(OBJECT(f.hfi), RESET_TYPE_COLD);
    g_assert_true(qcom_venus_hfi_test_attach(f.hfi, &backend, &f, 0,
                                             TEST_VERSION));
    drain_message(&f);
    configure_interface(&f);
    write_ok(&f, VHF_CTRL_INIT, 1);
    g_assert_cmpuint(f.backend_calls, ==, 1);
    arm_init_irq(&f, 0, 3);
    write_ok(&f, VHF_H2A_DOORBELL, 1);
    g_assert_true(f.publication_observed);
    g_assert_cmpuint(f.backend_calls, ==, 2);
    g_assert_cmpuint(f.hfi->commands_consumed, ==, 1);
    fixture_destroy(&f);
}

static void test_pm_and_reconfiguration(void)
{
    Fixture f;
    uint64_t reads, writes;
    uint32_t moved_table = TABLE_IOVA + 4096;
    unsigned i, calls;
    const uint32_t pc[] = { 8, 0x10002 };

    fixture_init(&f, true, true, TEST_SID);
    initial_response(&f);
    g_assert_cmpuint(read_ok(&f, VHF_CTRL_STATUS) & (1u << 30), ==, 0);
    drain_message(&f);
    write_ok(&f, VHF_A2H_CLEAR, 1);
    g_assert_cmpuint(read_ok(&f, VHF_CTRL_STATUS) & (1u << 30), !=, 0);
    f.backend_idle = false;
    g_assert_cmpuint(read_ok(&f, VHF_CPU_STATUS), ==, 0);
    g_assert_cmpint(mmio_write(&f.hfi_as, VHF_X2RPMH, 3), !=, MEMTX_OK);
    enqueue(&f, pc, G_N_ELEMENTS(pc));
    write_ok(&f, VHF_H2A_DOORBELL, 1);
    g_assert_cmpuint(read_ok(&f, VHF_CTRL_STATUS) & (1u << 8), ==, 0);
    drain_message(&f);
    g_assert_cmpuint(read_ok(&f, VHF_CTRL_STATUS) & (1u << 8), ==, 0);
    f.backend_idle = true;
    g_assert_cmpuint(read_ok(&f, VHF_CTRL_STATUS), ==,
                     1u | (1u << 8) | (1u << 30));
    g_assert_cmpuint(read_ok(&f, VHF_CPU_STATUS), ==, 1);
    g_assert_cmpint(mmio_write(&f.hfi_as, VHF_AON_LPI_CTRL, 1), !=, MEMTX_OK);
    write_ok(&f, VHF_X2RPMH, 3);
    write_ok(&f, VHF_AON_LPI_CTRL, 1);
    g_assert_cmpuint(read_ok(&f, VHF_AON_LPI_STAT), ==, 1);
    g_assert_cmpint(mmio_write(&f.hfi_as, VHF_DEBUG_LPI_CTRL, 0), !=, MEMTX_OK);
    write_ok(&f, VHF_DEBUG_LPI_CTRL, 7);
    write_ok(&f, VHF_DEBUG_LPI_CTRL, 0);
    g_assert_cmpint(f.hfi->phase, ==, VHF_SUSPENDED);
    g_assert_cmpuint(read_ok(&f, VHF_DEBUG_LPI_STAT), ==, 0);

    calls = f.backend_calls;
    reads = f.hfi->dma_reads;
    writes = f.hfi->dma_writes;
    write_ok(&f, VHF_QT_ADDR, moved_table);
    read_rejected(&f, VHF_CTRL_STATUS);
    read_rejected(&f, VHF_CPU_STATUS);
    g_assert_cmpuint(f.hfi->dma_reads, ==, reads);
    g_assert_cmpuint(f.hfi->dma_writes, ==, writes);
    g_assert_true(f.hfi->core_initialized);
    memcpy(iova_ptr(&f, moved_table), iova_ptr(&f, TABLE_IOVA), 192);
    for (i = 0; i < 3; i++) {
        set_word(&f, moved_table + 24 + i * 56 + 4,
                  moved_table + 192 + i * 819200);
    }
    write_ok(&f, VHF_UC_ADDR, moved_table);
    write_ok(&f, VHF_CTRL_INIT, 1);
    g_assert_cmpint(f.hfi->phase, ==, VHF_RUNNING);
    g_assert_cmpuint(f.hfi->queues[0].header, ==, moved_table + 24);
    g_assert_cmpuint(read_ok(&f, VHF_CTRL_STATUS), ==, 1u | (1u << 30));
    g_assert_cmpuint(f.backend_calls, ==, calls);
    g_assert_true(f.hfi->core_initialized);
    g_assert_false(f.hfi->pc_prep_accepted);
    fixture_destroy(&f);

    /* A rejected or malformed second PC_PREP supersedes the first success. */
    for (i = 0; i < 2; i++) {
        fixture_init(&f, true, true, TEST_SID);
        initial_response(&f);
        drain_message(&f);
        enqueue(&f, pc, G_N_ELEMENTS(pc));
        write_ok(&f, VHF_H2A_DOORBELL, 1);
        drain_message(&f);
        g_assert_cmpuint(read_ok(&f, VHF_CTRL_STATUS) & (1u << 8), !=, 0);

        enqueue(&f, pc, G_N_ELEMENTS(pc));
        if (i == 0) {
            f.pc_prep_error = 1;
            write_ok(&f, VHF_H2A_DOORBELL, 1);
            drain_message(&f);
            g_assert_cmpuint(read_ok(&f, VHF_CTRL_STATUS), ==,
                             1u | (1u << 30));
        } else {
            f.bad_backend_response = true;
            g_assert_cmpint(mmio_write(&f.hfi_as, VHF_H2A_DOORBELL, 1), !=,
                            MEMTX_OK);
            g_assert_cmpint(f.hfi->fault, ==, VHF_FAULT_BACKEND);
        }
        g_assert_false(f.hfi->pc_prep_accepted);
        g_assert_cmpint(mmio_write(&f.hfi_as, VHF_X2RPMH, 3), !=, MEMTX_OK);
        fixture_destroy(&f);
    }
}

/*
 * These two finite host helpers follow the fixed Linux notification decisions:
 * CMD writes use CMD.rx_req; successful MSG reads use MSG.tx_req. They never
 * call the endpoint's batch or BH callback, and do not unconditionally ring.
 */
static void host_write_notified(Fixture *f, const uint32_t *packet,
                                unsigned words, unsigned *doorbells)
{
    enqueue(f, packet, words);
    if (ram_word(f, qheader(0) + Q_RX)) {
        (*doorbells)++;
        write_ok(f, VHF_H2A_DOORBELL, 1);
    }
}

static void host_read_pc_reply(Fixture *f, unsigned *doorbells)
{
    uint32_t read = ram_word(f, qheader(1) + Q_RD);
    uint32_t write = ram_word(f, qheader(1) + Q_WR);

    g_assert_cmpuint(read, !=, write);
    /* This fixture's first two old messages do not straddle ring wrap. */
    g_assert_cmpuint(read + 3, <, 204800);
    g_assert_cmpuint(ram_word(f, qbase(1) + read * 4), ==, 12);
    g_assert_cmpuint(ram_word(f, qbase(1) + (read + 1) * 4), ==, 0x20002);
    g_assert_cmpuint(ram_word(f, qbase(1) + (read + 2) * 4), ==, 0);
    read += 3;
    set_word(f, qheader(1) + Q_RD, read);
    set_word(f, qheader(1) + Q_RX, read == write);
    if (ram_word(f, qheader(1) + Q_TX)) {
        (*doorbells)++;
        write_ok(f, VHF_H2A_DOORBELL, 1);
    }
}

static void test_host_backpressure_continuation(void)
{
    Fixture f;
    unsigned i, doorbells = 0;
    uint64_t reads, writes;
    uint8_t *before;
    const uint32_t init[] = { 12, 0x10001, 1 };
    const uint32_t get[] = { 16, 0x10006, 1, 6 };

    fixture_init(&f, true, true, TEST_SID);
    queue_fixture(&f, 0, 0);
    /*
     * Five free dwords cannot hold the six-dword INIT response plus the empty
     * slot. Fill every occupied byte with valid, authored 12-byte PC replies;
     * these are prior queue input, not firmware execution or observed ACKs.
     */
    set_word(&f, qheader(1) + Q_RD, 5);
    for (i = 5; i < 204800; i += 3) {
        set_word(&f, qbase(1) + i * 4, 12);
        set_word(&f, qbase(1) + (i + 1) * 4, 0x20002);
        set_word(&f, qbase(1) + (i + 2) * 4, 0);
    }
    configure_interface(&f);
    write_ok(&f, VHF_CTRL_INIT, 1);
    host_write_notified(&f, init, G_N_ELEMENTS(init), &doorbells);
    g_assert_cmpuint(f.backend_calls, ==, 1);
    g_assert_true(f.hfi->pending_reply);
    g_assert_false(f.hfi->continuation_pending);
    g_assert_cmpuint(ram_word(&f, qheader(1) + Q_TX), ==, 1);
    for (i = 0; i < 32; i++) {
        host_write_notified(&f, get, G_N_ELEMENTS(get), &doorbells);
    }
    g_assert_cmpuint(doorbells, ==, 33);
    g_assert_cmpuint(f.backend_calls, ==, 1);
    g_assert_cmpuint(ram_word(&f, qheader(0) + Q_RD), ==, 0);
    g_assert_cmpuint(ram_word(&f, qheader(0) + Q_WR), ==, 131);

    reads = f.hfi->dma_reads;
    writes = f.hfi->dma_writes;
    before = g_malloc(RAM_BYTES);
    memcpy(before, f.ram_ptr, RAM_BYTES);
    aio_bh_poll(qemu_get_aio_context());
    inputs(&f, 3, false);
    inputs(&f, 3, true);
    aio_bh_poll(qemu_get_aio_context());
    g_assert_cmpuint(f.backend_calls, ==, 1);
    g_assert_cmpuint(f.hfi->dma_reads, ==, reads);
    g_assert_cmpuint(f.hfi->dma_writes, ==, writes);
    g_assert_cmpmem(before, RAM_BYTES, f.ram_ptr, RAM_BYTES);
    g_free(before);
    g_assert_true(f.hfi->pending_reply);
    g_assert_false(f.hfi->continuation_pending);

    /* Only this real MSG read observes tx_req=1 and sends the retry bell. */
    g_assert_cmpuint(ram_word(&f, qheader(1) + Q_TX), ==, 1);
    host_read_pc_reply(&f, &doorbells);
    g_assert_cmpuint(doorbells, ==, 34);
    g_assert_cmpuint(f.backend_calls, ==, 32);
    g_assert_cmpuint(f.hfi->commands_consumed, ==, 32);
    g_assert_cmpuint(ram_word(&f, qheader(0) + Q_RD), ==, 127);
    g_assert_cmpuint(ram_word(&f, qheader(0) + Q_WR), ==, 131);
    g_assert_cmpuint(ram_word(&f, qheader(1) + Q_WR), ==, 6);
    g_assert_cmpuint(ram_word(&f, qheader(1) + Q_TX), ==, 0);
    g_assert_true(f.hfi->continuation_pending);
    g_assert_false(f.hfi->pending_reply);

    /* Further host reads do not manufacture the missing notification. */
    host_read_pc_reply(&f, &doorbells);
    g_assert_cmpuint(doorbells, ==, 34);
    read_ok(&f, VHF_CTRL_STATUS);
    g_assert_cmpuint(f.backend_calls, ==, 32);
    g_assert_cmpuint(ram_word(&f, qheader(0) + Q_RD), ==, 127);
    aio_bh_poll(qemu_get_aio_context());
    g_assert_cmpuint(doorbells, ==, 34);
    g_assert_cmpuint(f.backend_calls, ==, 33);
    g_assert_cmpuint(f.hfi->commands_consumed, ==, 33);
    g_assert_cmpuint(ram_word(&f, qheader(0) + Q_RD), ==, 131);
    g_assert_cmpuint(ram_word(&f, qheader(1) + Q_WR), ==, 6);
    g_assert_cmpuint(f.hfi->responses_published, ==, 1);
    g_assert_false(f.hfi->continuation_pending);
    g_assert_cmpuint(read_ok(&f, VHF_IRQ_STATUS), ==, 0);
    g_assert_cmpint(f.irq_level, ==, 0);
    fixture_destroy(&f);
}

static void test_continuation_external_gates(void)
{
    unsigned variant, i;
    const uint32_t get[] = { 16, 0x10006, 1, 6 };

    /* Five known/level GPIO inputs, then the real connected Clock carrier. */
    for (variant = 0; variant < 6; variant++) {
        Fixture f;
        uint64_t reads, writes;
        uint8_t *before;

        fixture_init(&f, true, true, TEST_SID);
        queue_fixture(&f, 0, 0);
        configure_interface(&f);
        write_ok(&f, VHF_CTRL_INIT, 1);
        for (i = 0; i < 33; i++) {
            enqueue(&f, get, G_N_ELEMENTS(get));
        }
        write_ok(&f, VHF_H2A_DOORBELL, 1);
        g_assert_cmpuint(f.backend_calls, ==, 32);
        g_assert_true(f.hfi->continuation_pending);
        reads = f.hfi->dma_reads;
        writes = f.hfi->dma_writes;
        before = g_malloc(RAM_BYTES);
        memcpy(before, f.ram_ptr, RAM_BYTES);
        if (variant == 5) {
            clock_update_hz(f.carrier, 0);
        } else {
            inputs(&f, variant, false);
        }
        g_assert_cmpint(mmio_write(&f.hfi_as, VHF_H2A_DOORBELL, 1), !=,
                       MEMTX_OK);
        read_rejected(&f, VHF_CTRL_STATUS);
        aio_bh_poll(qemu_get_aio_context());
        aio_bh_poll(qemu_get_aio_context());
        g_assert_true(f.hfi->continuation_pending);
        g_assert_cmpuint(f.backend_calls, ==, 32);
        g_assert_cmpuint(f.hfi->dma_reads, ==, reads);
        g_assert_cmpuint(f.hfi->dma_writes, ==, writes);
        g_assert_cmpmem(before, RAM_BYTES, f.ram_ptr, RAM_BYTES);
        if (variant == 5) {
            clock_update_hz(f.carrier, 240000000);
        } else {
            inputs(&f, variant, true);
        }
        /* Restoration schedules only; the input callback performs no DMA. */
        g_assert_true(f.hfi->continuation_pending);
        g_assert_cmpuint(f.hfi->dma_reads, ==, reads);
        g_assert_cmpuint(f.hfi->dma_writes, ==, writes);
        g_assert_cmpmem(before, RAM_BYTES, f.ram_ptr, RAM_BYTES);
        g_free(before);
        aio_bh_poll(qemu_get_aio_context());
        g_assert_cmpuint(f.backend_calls, ==, 33);
        g_assert_cmpuint(f.hfi->commands_consumed, ==, 33);
        g_assert_cmpuint(ram_word(&f, qheader(0) + Q_RD), ==, 132);
        g_assert_false(f.hfi->continuation_pending);
        reads = f.hfi->dma_reads;
        writes = f.hfi->dma_writes;
        aio_bh_poll(qemu_get_aio_context());
        g_assert_cmpuint(f.hfi->dma_reads, ==, reads);
        g_assert_cmpuint(f.hfi->dma_writes, ==, writes);
        g_assert_cmpint(f.irq_level, ==, 0);
        fixture_destroy(&f);
    }
}

static void test_continuation_cancel(void)
{
    Fixture f;
    unsigned i, variant;
    uint64_t reads, writes;
    uint8_t *before;
    uint32_t fsr;
    uint8_t narrow = 1;
    const uint32_t get[] = { 16, 0x10006, 1, 6 };

    fixture_init(&f, true, true, TEST_SID);
    queue_fixture(&f, 0, 0);
    configure_interface(&f);
    write_ok(&f, VHF_CTRL_INIT, 1);
    for (i = 0; i < 33; i++) {
        enqueue(&f, get, G_N_ELEMENTS(get));
    }
    write_ok(&f, VHF_H2A_DOORBELL, 1);
    g_assert_true(f.hfi->continuation_pending);
    reads = f.hfi->dma_reads;
    writes = f.hfi->dma_writes;
    g_assert_cmpint(mmio_write(&f.hfi_as, VHF_H2A_DOORBELL, 0), !=, MEMTX_OK);
    g_assert_cmpint(address_space_write(&f.hfi_as, VHF_H2A_DOORBELL,
                                       MEMTXATTRS_UNSPECIFIED, &narrow, 1), !=,
                   MEMTX_OK);
    g_assert_true(f.hfi->continuation_pending);
    g_assert_cmpuint(f.hfi->dma_reads, ==, reads);
    g_assert_cmpuint(f.hfi->dma_writes, ==, writes);
    /* A valid bell coalesces the pending BH and consumes the sole tail. */
    write_ok(&f, VHF_H2A_DOORBELL, 1);
    g_assert_cmpuint(f.backend_calls, ==, 33);
    g_assert_cmpuint(ram_word(&f, qheader(0) + Q_RD), ==, 132);
    g_assert_false(f.hfi->continuation_pending);
    reads = f.hfi->dma_reads;
    writes = f.hfi->dma_writes;
    aio_bh_poll(qemu_get_aio_context());
    g_assert_cmpuint(f.backend_calls, ==, 33);
    g_assert_cmpuint(f.hfi->dma_reads, ==, reads);
    g_assert_cmpuint(f.hfi->dma_writes, ==, writes);
    fixture_destroy(&f);

    /* Cold reset and the real asserted-reset input both forget queued work. */
    for (variant = 0; variant < 2; variant++) {
        fixture_init(&f, true, true, TEST_SID);
        queue_fixture(&f, 0, 0);
        configure_interface(&f);
        write_ok(&f, VHF_CTRL_INIT, 1);
        for (i = 0; i < 33; i++) {
            enqueue(&f, get, G_N_ELEMENTS(get));
        }
        write_ok(&f, VHF_H2A_DOORBELL, 1);
        g_assert_true(f.hfi->continuation_pending);
        before = g_malloc(RAM_BYTES);
        memcpy(before, f.ram_ptr, RAM_BYTES);
        if (variant) {
            inputs(&f, 5, true);
            inputs(&f, 5, false);
        } else {
            resettable_reset(OBJECT(f.hfi), RESET_TYPE_COLD);
        }
        g_assert_false(f.hfi->continuation_pending);
        g_assert_false(f.hfi->backend_admitted);
        g_assert_cmpint(f.hfi->phase, ==, VHF_RESET);
        aio_bh_poll(qemu_get_aio_context());
        g_assert_cmpuint(f.backend_calls, ==, 32);
        g_assert_cmpuint(f.hfi->dma_reads, ==, 0);
        g_assert_cmpuint(f.hfi->dma_writes, ==, 0);
        g_assert_cmpmem(before, RAM_BYTES, f.ram_ptr, RAM_BYTES);
        g_free(before);
        configure_interface(&f);
        write_ok(&f, VHF_CTRL_INIT, 1);
        g_assert_cmpint(f.hfi->phase, ==, VHF_WAIT_BACKEND);
        reads = f.hfi->dma_reads;
        writes = f.hfi->dma_writes;
        g_assert_cmpint(mmio_write(&f.hfi_as, VHF_H2A_DOORBELL, 1), !=,
                       MEMTX_OK);
        aio_bh_poll(qemu_get_aio_context());
        g_assert_cmpuint(f.backend_calls, ==, 32);
        g_assert_cmpuint(f.hfi->dma_reads, ==, reads);
        g_assert_cmpuint(f.hfi->dma_writes, ==, writes);
        fixture_destroy(&f);
    }

    /*
     * The 32nd packet ends exactly at the next real IOVA page. Removing that
     * next PTE faults the continuation, after the first batch committed.
     */
    fixture_init(&f, true, true, TEST_SID);
    queue_fixture(&f, 848, 0);
    configure_interface(&f);
    write_ok(&f, VHF_CTRL_INIT, 1);
    for (i = 0; i < 33; i++) {
        enqueue(&f, get, G_N_ELEMENTS(get));
    }
    write_ok(&f, VHF_H2A_DOORBELL, 1);
    g_assert_cmpuint(f.backend_calls, ==, 32);
    g_assert_cmpuint(ram_word(&f, qheader(0) + Q_RD), ==, 976);
    g_assert_cmpuint(ram_word(&f, qheader(0) + Q_WR), ==, 980);
    g_assert_cmpuint(qbase(0) + 976 * 4, ==, TABLE_IOVA + 4096);
    set_leaf(&f, qbase(0) + 976 * 4, 0);
    before = g_malloc(RAM_BYTES);
    memcpy(before, f.ram_ptr, RAM_BYTES);
    aio_bh_poll(qemu_get_aio_context());
    g_assert_cmpint(f.hfi->phase, ==, VHF_FAULT);
    g_assert_cmpint(f.hfi->fault, ==, VHF_FAULT_DMA_READ);
    g_assert_false(f.hfi->continuation_pending);
    g_assert_cmpuint(f.backend_calls, ==, 32);
    g_assert_cmpuint(f.hfi->commands_consumed, ==, 32);
    g_assert_cmpuint(ram_word(&f, qheader(0) + Q_RD), ==, 976);
    g_assert_cmpmem(before, RAM_BYTES, f.ram_ptr, RAM_BYTES);
    g_free(before);
    g_assert_cmpint(mmio_read(f.smmu_as, SMMU_CB + 0x58, &fsr), ==, MEMTX_OK);
    g_assert_cmpuint(fsr, ==, 0x400 | 2);
    g_assert_cmpuint(read_ok(&f, VHF_IRQ_STATUS), ==, 0);
    g_assert_cmpint(f.irq_level, ==, 0);
    reads = f.hfi->dma_reads;
    writes = f.hfi->dma_writes;
    set_leaf(&f, qbase(0) + 976 * 4, PTE_RW);
    inputs(&f, 3, false);
    inputs(&f, 3, true);
    aio_bh_poll(qemu_get_aio_context());
    g_assert_cmpint(mmio_write(&f.hfi_as, VHF_H2A_DOORBELL, 1), !=, MEMTX_OK);
    g_assert_cmpint(f.hfi->phase, ==, VHF_FAULT);
    g_assert_cmpuint(f.backend_calls, ==, 32);
    g_assert_cmpuint(f.hfi->dma_reads, ==, reads);
    g_assert_cmpuint(f.hfi->dma_writes, ==, writes);
    fixture_destroy(&f);

    /* Teardown cancels a still-scheduled BH before the fixture can disappear. */
    fixture_init(&f, true, true, TEST_SID);
    queue_fixture(&f, 0, 0);
    configure_interface(&f);
    write_ok(&f, VHF_CTRL_INIT, 1);
    for (i = 0; i < 33; i++) {
        enqueue(&f, get, G_N_ELEMENTS(get));
    }
    write_ok(&f, VHF_H2A_DOORBELL, 1);
    g_assert_true(f.hfi->continuation_pending);
    before = g_malloc(RAM_BYTES);
    memcpy(before, f.ram_ptr, RAM_BYTES);
    qdev_unrealize(DEVICE(f.hfi));
    g_assert_null(f.hfi->continuation_bh);
    g_assert_false(f.hfi->continuation_pending);
    g_assert_false(f.hfi->backend_admitted);
    aio_bh_poll(qemu_get_aio_context());
    aio_bh_poll(qemu_get_aio_context());
    g_assert_cmpuint(f.backend_calls, ==, 32);
    g_assert_cmpuint(f.hfi->dma_reads, ==, 0);
    g_assert_cmpuint(f.hfi->dma_writes, ==, 0);
    g_assert_cmpmem(before, RAM_BYTES, f.ram_ptr, RAM_BYTES);
    g_free(before);
    fixture_destroy(&f);

    fixture_init(&f, false, false, TEST_SID);
    g_assert_null(f.hfi->continuation_bh);
    aio_bh_poll(qemu_get_aio_context());
    g_assert_cmpuint(f.backend_calls, ==, 0);
    g_assert_cmpuint(f.hfi->dma_reads, ==, 0);
    g_assert_cmpuint(f.hfi->dma_writes, ==, 0);
    fixture_destroy(&f);
}

int main(int argc, char **argv)
{
    const char *qemu_args[] = {
        argv[0], "-machine", "none", "-accel", "qtest", "-nodefaults",
        "-no-user-config", "-display", "none", "-S", NULL,
    };
    char *qemu_owned[G_N_ELEMENTS(qemu_args) - 1];
    char *qemu_argv[G_N_ELEMENTS(qemu_args)] = { NULL };
    size_t i;
    int result;

    g_test_init(&argc, &argv, NULL);
    /* qemu_init takes writable argv. Keep the allocation owners separate
     * from its pointer vector, and retain both through qemu_cleanup. */
    for (i = 0; i < G_N_ELEMENTS(qemu_owned); i++) {
        qemu_owned[i] = g_strdup(qemu_args[i]);
        qemu_argv[i] = qemu_owned[i];
    }
    qemu_init(G_N_ELEMENTS(qemu_argv) - 1, qemu_argv);
    /* qemu_init returns holding both BQL and replay_mutex (system/main.c).
     * No CPU is created by machine=none without -cpu, and no main loop runs. */
    g_assert_true(bql_locked());
    environment_init();
    g_test_add_func("/venus-hfi/defaults-no-backend", test_defaults_and_no_backend);
    g_test_add_func("/venus-hfi/table-contract", test_table_contract);
    g_test_add_func("/venus-hfi/translated-init-irq", test_translated_init_irq);
    g_test_add_func("/venus-hfi/msg-rx-req", test_msg_rx_req);
    g_test_add_func("/venus-hfi/ring-wrap", test_ring_wrap);
    g_test_add_func("/venus-hfi/msg-full-retry", test_full_retry);
    g_test_add_func("/venus-hfi/doorbell-budget", test_doorbell_budget);
    g_test_add_func("/venus-hfi/translation-faults", test_translation_faults);
    g_test_add_func("/venus-hfi/index-commit-faults", test_index_commit_faults);
    g_test_add_func("/venus-hfi/partial-output-fault", test_partial_output_fault);
    g_test_add_func("/venus-hfi/packet-ownership", test_packet_and_ownership_failures);
    g_test_add_func("/venus-hfi/reset-external-gates", test_reset_and_external_gates);
    g_test_add_func("/venus-hfi/pm-reconfiguration", test_pm_and_reconfiguration);
    g_test_add_func("/venus-hfi/host-backpressure-continuation",
                    test_host_backpressure_continuation);
    g_test_add_func("/venus-hfi/continuation-external-gates",
                    test_continuation_external_gates);
    g_test_add_func("/venus-hfi/continuation-cancel", test_continuation_cancel);
    result = g_test_run();
    address_space_destroy(&environment.smmu_as);
    drain_call_rcu();
    qemu_cleanup(result);
    bql_unlock();
    replay_mutex_unlock();
    for (i = 0; i < G_N_ELEMENTS(qemu_owned); i++) {
        g_free(qemu_owned[i]);
    }
    return result;
}
