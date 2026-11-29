/*
 * Native A650 GMU firmware diagnostic machine.
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * This is a host-side loader and HFI peer, not an Android boot surrogate.
 * -kernel must name the original block-format a650_gmu.bin. Its Cortex-M3
 * instructions execute in the same GMU device used by the tablet model.
 * External firmware memory uses actual SMMUv2 translation and permissions.
 * Firmware-ready status and HFI responses are never supplied by this host.
 */

#include "qemu/osdep.h"
#include "hw/arm/tb371fc-gmu.h"
#include "hw/arm/arm-smmuv2.h"
#include "hw/arm/machines-qom.h"
#include "hw/core/boards.h"
#include "hw/core/qdev-properties.h"
#include "qapi/error.h"
#include "qemu/bswap.h"
#include "qemu/error-report.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "qemu/units.h"
#include "system/address-spaces.h"
#include "system/physmem.h"
#include "system/reset.h"
#include "system/runstate.h"
#include "target/arm/cpu.h"

#define TYPE_GMU_HARNESS MACHINE_TYPE_NAME("tb371fc-gmu-harness")
OBJECT_DECLARE_SIMPLE_TYPE(GMUHarnessState, GMU_HARNESS)

#define GPU_BASE       UINT64_C(0x03d00000)
#define SMMU_BASE      UINT64_C(0x03da0000)
#define DRAM_BASE      UINT64_C(0x80000000)
#define DRAM_SIZE      (64 * MiB)
#define TABLE_BASE     UINT64_C(0x83f00000)
#define TABLE_END      UINT64_C(0x84000000)
#define HFI_VA         0x60001000U
#define HFI_PA         UINT64_C(0x81001000)
#define LOG_VA         0x60006000U
#define HFI_QHDR       24U
#define HFI_QHDR_SIZE  48U
#define HFI_QSTART     224U
#define HFI_QSIZE      4096U
#define HFI_FW_VER_HDR 0x00100201U /* sequence 1, command, 2 dwords, FW_VER */

struct GMUHarnessState {
    MachineState parent_obj;
    DeviceState *gmu;
    DeviceState *smmu;
    QEMUTimer *start;
    QEMUTimer *poll;
    uint8_t *firmware;
    gsize firmware_size;
    hwaddr next_table;
    hwaddr root[2];
    int64_t start_ns;
    unsigned int phase;
    uint32_t last_ready;
    uint32_t last_hfi;
};

static uint32_t read32(hwaddr pa)
{
    uint32_t value;

    physical_memory_read(pa, &value, sizeof(value));
    return le32_to_cpu(value);
}

static void write32(hwaddr pa, uint32_t value)
{
    value = cpu_to_le32(value);
    physical_memory_write(pa, &value, sizeof(value));
}

static uint64_t read64(hwaddr pa)
{
    uint64_t value;

    physical_memory_read(pa, &value, sizeof(value));
    return le64_to_cpu(value);
}

static void write64(hwaddr pa, uint64_t value)
{
    value = cpu_to_le64(value);
    physical_memory_write(pa, &value, sizeof(value));
}

static void gmu_write_reg(uint32_t reg, uint32_t value)
{
    write32(GPU_BASE + 4 * reg, value);
}

static uint32_t gmu_read_reg(uint32_t reg)
{
    return read32(GPU_BASE + 4 * reg);
}

static bool within(uint32_t addr, uint32_t size, uint32_t base, uint32_t len)
{
    return addr >= base && (uint64_t)addr + size <= (uint64_t)base + len;
}

static hwaddr firmware_pa(uint32_t addr, uint32_t size)
{
    if (within(addr, size, 0, 0x4000)) {
        return GPU_BASE + 0x1b400 * 4 + addr;
    }
    if (within(addr, size, 0x10004000, 0x4000)) {
        return GPU_BASE + 0x1c400 * 4 + addr - 0x10004000;
    }
    if (within(addr, size, 0x4000, 0xffc000)) {
        return DRAM_BASE + addr;
    }
    if (within(addr, size, 0x60000000, 0x1000000)) {
        return UINT64_C(0x81000000) + addr - 0x60000000;
    }
    error_report("gmu-harness: unsupported firmware allocation 0x%x + 0x%x",
                 addr, size);
    exit(EXIT_FAILURE);
}

static hwaddr allocate_table(GMUHarnessState *s)
{
    static const uint8_t zero[4096];
    hwaddr result = s->next_table;

    if (result > TABLE_END - sizeof(zero)) {
        error_report("gmu-harness: page-table allocation exhausted");
        exit(EXIT_FAILURE);
    }
    s->next_table += sizeof(zero);
    physical_memory_write(result, zero, sizeof(zero));
    return result;
}

/* 39-bit, 4 KiB AArch64 stage-1 tables. Only explicit ranges are mapped. */
static void map_page(GMUHarnessState *s, uint32_t va, hwaddr pa)
{
    hwaddr table = s->root[0];
    unsigned int shifts[] = { 30, 21 };
    unsigned int i;

    for (i = 0; i < ARRAY_SIZE(shifts); i++) {
        hwaddr entry = table + ((va >> shifts[i]) & 511) * 8;
        uint64_t desc = read64(entry);

        if (!desc) {
            desc = allocate_table(s) | 3;
            write64(entry, desc);
        }
        table = desc & UINT64_C(0x0000fffffffff000);
    }
    /* Valid page, access flag, inner-shareable, EL1 R/W, executable. */
    write64(table + ((va >> 12) & 511) * 8, pa | 0x703);
}

static void map_range(GMUHarnessState *s, uint32_t va, uint32_t size)
{
    uint64_t end = (uint64_t)va + size;
    uint64_t page;

    if (!size || within(va, size, 0, 0x4000) ||
        within(va, size, 0x10004000, 0x4000)) {
        return;
    }
    firmware_pa(va, size);
    for (page = va & ~UINT64_C(0xfff); page < end; page += 4096) {
        map_page(s, page, firmware_pa(page, 4096));
    }
}

static void configure_smmu(GMUHarnessState *s)
{
    unsigned int cb;

    for (cb = 0; cb < 2; cb++) {
        hwaddr bank = SMMU_BASE + 0x8000 + cb * 0x1000;

        write32(SMMU_BASE + 0x1000 + cb * 4, 1 << 16);
        write32(SMMU_BASE + 0x1800 + cb * 4, 1);
        write32(bank + 0x10, 5 | (7 << 15));
        write32(bank + 0x30, 25 | (1 << 23));
        write64(bank + 0x20, s->root[cb] | ((uint64_t)(0x42 + cb) << 48));
        write32(bank + 0x38, 0xff);
        write32(bank, 0x1067);
        write32(SMMU_BASE + 0x800 + cb * 4, 0x80000000 | (cb ? 4 : 5));
        write32(SMMU_BASE + 0xc00 + cb * 4, cb);
    }
    write32(SMMU_BASE, 0x200436);
}

static void load_firmware(GMUHarnessState *s)
{
    size_t offset = 0;

    while (offset < s->firmware_size) {
        uint32_t addr, size, type, value;

        if (s->firmware_size - offset < 16) {
            error_report("gmu-harness: truncated firmware block header");
            exit(EXIT_FAILURE);
        }
        addr = ldl_le_p(s->firmware + offset);
        size = ldl_le_p(s->firmware + offset + 4);
        type = ldl_le_p(s->firmware + offset + 8);
        value = ldl_le_p(s->firmware + offset + 12);
        offset += 16;
        if (size > s->firmware_size - offset) {
            error_report("gmu-harness: truncated firmware payload");
            exit(EXIT_FAILURE);
        }
        if (!size) {
            if (type == 1 || type == 7) {
                map_range(s, addr, value);
            } else {
                error_report("gmu-harness: unsupported metadata type %u", type);
                exit(EXIT_FAILURE);
            }
        } else {
            physical_memory_write(firmware_pa(addr, size),
                                      s->firmware + offset, size);
        }
        offset += size;
    }
}

static void configure_hfi(GMUHarnessState *s)
{
    static const uint8_t zero[0x5000];
    static const uint32_t priority[] = { 10, 10, 40, 20 };
    unsigned int i;

    map_range(s, HFI_VA, sizeof(zero));
    map_range(s, LOG_VA, 4096);
    physical_memory_write(HFI_PA, zero, sizeof(zero));
    write32(HFI_PA + 0, 0);
    write32(HFI_PA + 4, (HFI_QHDR + 4 * HFI_QHDR_SIZE) / 4);
    write32(HFI_PA + 8, HFI_QHDR / 4);
    write32(HFI_PA + 12, HFI_QHDR_SIZE / 4);
    write32(HFI_PA + 16, 4);
    write32(HFI_PA + 20, 4);
    for (i = 0; i < 4; i++) {
        hwaddr q = HFI_PA + HFI_QHDR + i * HFI_QHDR_SIZE;

        write32(q, i != 3);
        write32(q + 4, HFI_VA + HFI_QSTART + i * HFI_QSIZE);
        write32(q + 8, i | (priority[i] << 8));
        write32(q + 12, HFI_QSIZE / 4);
    }
}

static void send_fw_version(void)
{
    write32(HFI_PA + HFI_QSTART, HFI_FW_VER_HDR);
    write32(HFI_PA + HFI_QSTART + 4, 0x20000000);
    write32(HFI_PA + HFI_QSTART + 8, 0xfafafafa);
    write32(HFI_PA + HFI_QSTART + 12, 0xfafafafa);
    write32(HFI_PA + HFI_QHDR + 44, 4);
    gmu_write_reg(0x1f994, 1);
}

static bool read_fw_version(void)
{
    hwaddr hdr = HFI_PA + HFI_QHDR + HFI_QHDR_SIZE;
    hwaddr queue = HFI_PA + HFI_QSTART + HFI_QSIZE;
    uint32_t read = read32(hdr + 40);
    uint32_t write = read32(hdr + 44);
    uint32_t msg[4];
    unsigned int i;

    if (read == write || read >= 1024 || write >= 1024) {
        return false;
    }
    for (i = 0; i < ARRAY_SIZE(msg); i++) {
        msg[i] = read32(queue + ((read + i) % 1024) * 4);
    }
    error_report("gmu-harness: firmware HFI reply [%08x %08x %08x %08x]",
                 msg[0], msg[1], msg[2], msg[3]);
    if ((msg[0] & 0xff) != 1 || ((msg[0] >> 8) & 0xff) != 4 ||
        ((msg[0] >> 16) & 0xf) != 1 || msg[1] != HFI_FW_VER_HDR ||
        msg[2] != 0) {
        return false;
    }
    write32(hdr + 40, (read + 4) % 1024);
    gmu_write_reg(0x1f991, 1);
    return true;
}

static void poll_firmware(void *opaque)
{
    GMUHarnessState *s = opaque;
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    uint32_t ready = gmu_read_reg(0x1f81c);
    uint32_t hfi = gmu_read_reg(0x1f980);

    if (ready != s->last_ready || hfi != s->last_hfi) {
        error_report("gmu-harness: actual firmware status ready=%08x hfi=%08x",
                     ready, hfi);
        s->last_ready = ready;
        s->last_hfi = hfi;
    }
    if (s->phase == 0 && (ready & 0x1ff) == 0x100) {
        gmu_write_reg(0x1f986, 1);
        s->phase = 1;
    }
    if (s->phase == 1 && (hfi & 1)) {
        send_fw_version();
        s->phase = 2;
    }
    if (s->phase == 2 && read_fw_version()) {
        error_report("gmu-harness: actual Cortex-M3 boot and HFI FW_VER passed");
        qemu_system_shutdown_request_with_code(SHUTDOWN_CAUSE_GUEST_SHUTDOWN, 0);
        return;
    }
    if (now - s->start_ns >= NANOSECONDS_PER_SECOND) {
        error_report("gmu-harness: timeout phase=%u ready=%08x hfi=%08x "
                     "breadcrumb=%08x sid5_fsr=%08x sid5_far=%016" PRIx64,
                     s->phase, ready, hfi, read32(GPU_BASE + 0x1c400 * 4 + 0x3fdc),
                     read32(SMMU_BASE + 0x8058), read64(SMMU_BASE + 0x8060));
        qemu_system_shutdown_request_with_code(SHUTDOWN_CAUSE_GUEST_SHUTDOWN, 1);
        return;
    }
    timer_mod(s->poll, now + SCALE_MS);
}

static void harness_start(void *opaque)
{
    GMUHarnessState *s = opaque;

    s->phase = 0;
    s->last_ready = 0;
    s->last_hfi = 0;
    s->next_table = TABLE_BASE;
    s->root[0] = allocate_table(s);
    s->root[1] = allocate_table(s); /* SID4 has no user mappings in this test. */
    load_firmware(s);
    configure_hfi(s);
    configure_smmu(s);
    /* a6xx_gmu_fw_start(): A650 v2 sets veto_fal10 before releasing CM3. */
    gmu_write_reg(0x1f8f0, 1);
    gmu_write_reg(0x1f9cc, 1);          /* TCM retention */
    gmu_write_reg(0x1f81c, 0);          /* Driver clears old status */
    gmu_write_reg(0x1f801, 2);          /* TCM_BOOT */
    gmu_write_reg(0x1f985, HFI_VA);
    gmu_write_reg(0x1f984, 1);
    gmu_write_reg(0x23b11, 0x80a008a0); /* Original GMU_FENCE_RANGE_MASK */
    gmu_write_reg(0x1f82d, 0x4052);
    gmu_write_reg(0x1f982, 0x06050200); /* A650 v2 chip ID */
    gmu_write_reg(0x1f900, LOG_VA);
    gmu_write_reg(0x1f901, 0);          /* Cold-boot log write pointer */

    /*
     * a6xx_gmu_power_config(), vendor kernel 9d8abebf4ac4: A650 v2 has
     * ADRENO_IFPC and ADRENO_RPMH. gmu_probe() selects GPU_HW_IFPC,
     * whose setup falls through to SPTP. These are AP-written inputs, not
     * firmware-ready results or emulated RPMh power-transition ACKs.
     */
    gmu_write_reg(0x1f40f, 1);
    gmu_write_reg(0x1f400, 1);
    gmu_write_reg(0x1f401, 1);
    gmu_write_reg(0x1f8c0, 0x09c40407); /* Base | IFPC (3) | SPTP (5) */
    gmu_write_reg(0x1f8c1, 0x000a1680); /* GMU_PWR_COL_HYST */
    gmu_write_reg(0x1f8c2, 0x000a1680);
    gmu_write_reg(0x1f8e8, 0x00000f11); /* RPMh interface + LLC/DDR/MX/CX/GFX */
    gmu_write_reg(0x1f993, 0);
    s->start_ns = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    gmu_write_reg(0x1f800, 0);
    timer_mod(s->poll, s->start_ns + SCALE_MS);
}

static void harness_reset(void *opaque)
{
    GMUHarnessState *s = opaque;

    /*
     * Legacy reset callbacks run inside the reset phases. Program the host
     * side only after every device has finished reset, as the real AP driver
     * does. Otherwise later SMMU/GMU reset overwrites this configuration and
     * the initial zero held_reset value can consume the release transition.
     */
    timer_del(s->poll);
    timer_mod(s->start, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + 1);
}

static void harness_init(MachineState *machine)
{
    GMUHarnessState *s = GMU_HARNESS(machine);
    GError *error = NULL;

    if (!machine->kernel_filename || machine->ram_size != DRAM_SIZE) {
        error_report("gmu-harness requires -kernel a650_gmu.bin and -m 64M");
        exit(EXIT_FAILURE);
    }
    if (!g_file_get_contents(machine->kernel_filename, (char **)&s->firmware,
                             &s->firmware_size, &error)) {
        error_report("gmu-harness: %s", error->message);
        g_error_free(error);
        exit(EXIT_FAILURE);
    }
    if (!s->firmware_size || s->firmware_size > MiB) {
        error_report("gmu-harness: invalid firmware size %zu", s->firmware_size);
        exit(EXIT_FAILURE);
    }
    memory_region_add_subregion(get_system_memory(), DRAM_BASE, machine->ram);
    s->smmu = qdev_new(TYPE_ARM_SMMUV2);
    object_property_add_child(OBJECT(machine), "gpu-smmu", OBJECT(s->smmu));
    qdev_prop_set_uint32(s->smmu, "num-smrs", 8);
    sysbus_realize_and_unref(SYS_BUS_DEVICE(s->smmu), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(s->smmu), 0, SMMU_BASE);
    s->gmu = qdev_new(TYPE_TB371FC_GMU);
    object_property_add_child(OBJECT(machine), "gmu", OBJECT(s->gmu));
    object_property_set_link(OBJECT(s->gmu), "smmu", OBJECT(s->smmu),
                              &error_fatal);
    sysbus_realize_and_unref(SYS_BUS_DEVICE(s->gmu), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(s->gmu), 0, TB371FC_GMU_HOST_BASE);
    s->start = timer_new_ns(QEMU_CLOCK_VIRTUAL, harness_start, s);
    s->poll = timer_new_ns(QEMU_CLOCK_VIRTUAL, poll_firmware, s);
    qemu_register_reset(harness_reset, s);
}

static void harness_class_init(ObjectClass *oc, const void *data)
{
    MachineClass *mc = MACHINE_CLASS(oc);
    static const char * const cpus[] = { ARM_CPU_TYPE_NAME("cortex-m3"), NULL };

    mc->desc = "Native A650 Cortex-M3 firmware diagnostic harness";
    mc->init = harness_init;
    mc->default_cpu_type = ARM_CPU_TYPE_NAME("cortex-m3");
    mc->valid_cpu_types = cpus;
    mc->default_ram_size = DRAM_SIZE;
    mc->default_ram_id = "gmu-harness-dram";
    mc->max_cpus = 1;
    mc->no_floppy = 1;
    mc->no_cdrom = 1;
    mc->no_parallel = 1;
}

static const TypeInfo harness_type = {
    .name = TYPE_GMU_HARNESS,
    .parent = TYPE_MACHINE,
    .instance_size = sizeof(GMUHarnessState),
    .class_init = harness_class_init,
    .interfaces = arm_machine_interfaces,
};

static void harness_register_types(void)
{
    type_register_static(&harness_type);
}

type_init(harness_register_types)
