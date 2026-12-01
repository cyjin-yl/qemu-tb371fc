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
#include "hw/core/qdev-clock.h"
#include "hw/core/qdev-properties.h"
#include "hw/misc/qcom-sm8250-rpmh.h"
#include "qapi/error.h"
#include "qemu/atomic.h"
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
#define HFI_FW_VER_HDR 0x00000201U /* command, 2 dwords, FW_VER */
#define HFI_MAX_DWORDS 255U
#define HFI_QUEUE_DWORDS (HFI_QSIZE / 4)

struct GMUHarnessState {
    MachineState parent_obj;
    DeviceState *gmu;
    DeviceState *smmu;
    char *rpmh_cmd_db;
    char *lm_config_initial_state;
    uint32_t lm_config[6];
    bool lm_config_loaded;
    QEMUTimer *start;
    QEMUTimer *poll;
    uint8_t *firmware;
    gsize firmware_size;
    char *hfi_commands_file;
    uint8_t *hfi_commands;
    gsize hfi_commands_size;
    gsize hfi_offset;
    unsigned int hfi_command_count;
    unsigned int hfi_sequence;
    uint32_t waiting_hdr;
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

/* Explicit diagnostic input; never infer silicon reset values here. */
static void load_lm_config_initial_state(GMUHarnessState *s)
{
    g_autofree char *data = NULL;
    gsize size = 0;
    GError *error = NULL;
    unsigned int i;

    if (!s->lm_config_initial_state || !*s->lm_config_initial_state) {
        return;
    }
    if (!g_file_get_contents(s->lm_config_initial_state, &data, &size, &error)) {
        error_report("gmu-harness: LM initial state: %s", error->message);
        g_error_free(error);
        exit(EXIT_FAILURE);
    }
    if (size != sizeof(s->lm_config)) {
        error_report("gmu-harness: LM initial state requires six LE words");
        exit(EXIT_FAILURE);
    }
    for (i = 0; i < ARRAY_SIZE(s->lm_config); i++) {
        s->lm_config[i] = ldl_le_p(data + 4 * i);
    }
    if ((s->lm_config[0] & 1) || (s->lm_config[1] & 1) || s->lm_config[2]) {
        error_report("gmu-harness: LM initial state requires disabled "
                     "configuration and zero third word");
        exit(EXIT_FAILURE);
    }
    s->lm_config_loaded = true;
}

static void configure_lm_initial_state(GMUHarnessState *s)
{
    unsigned int i;

    if (!s->lm_config_loaded) {
        return;
    }
    error_report("gmu-harness: explicit diagnostic LM configuration input; "
                 "not a hardware reset-value observation");
    for (i = 0; i < ARRAY_SIZE(s->lm_config); i++) {
        MemTxResult result;

        address_space_stl_le(&address_space_memory,
                             GPU_BASE + 4 * (0x1f966 + i), s->lm_config[i],
                             MEMTXATTRS_UNSPECIFIED, &result);
        if (result != MEMTX_OK) {
            error_report("gmu-harness: rejected LM initial word %u", i);
            exit(EXIT_FAILURE);
        }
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

/* Host requests only: raw LE HFI packets with sequence bits initially zero. */
static void load_hfi_commands(GMUHarnessState *s)
{
    GError *error = NULL;
    gsize offset = 0;

    if (!s->hfi_commands_file) {
        return;
    }
    if (!g_file_get_contents(s->hfi_commands_file,
                            (char **)&s->hfi_commands,
                            &s->hfi_commands_size, &error)) {
        error_report("gmu-harness: HFI inputs: %s", error->message);
        g_error_free(error);
        exit(EXIT_FAILURE);
    }
    if (!s->hfi_commands_size || s->hfi_commands_size > 64 * KiB ||
        s->hfi_commands_size % 4) {
        error_report("gmu-harness: invalid HFI input size %zu",
                     s->hfi_commands_size);
        exit(EXIT_FAILURE);
    }
    while (offset < s->hfi_commands_size) {
        uint32_t hdr = ldl_le_p(s->hfi_commands + offset);
        unsigned int words = (hdr >> 8) & 0xff;

        if (!words || (hdr & 0xffff0000) ||
            words * 4 > s->hfi_commands_size - offset ||
            ++s->hfi_command_count > 128) {
            error_report("gmu-harness: invalid HFI command at byte %zu",
                         offset);
            exit(EXIT_FAILURE);
        }
        offset += words * 4;
    }
}

static bool send_hfi_command(GMUHarnessState *s, const uint8_t *packet)
{
    hwaddr hdr = HFI_PA + HFI_QHDR;
    hwaddr queue = HFI_PA + HFI_QSTART;
    uint32_t read = read32(hdr + 40);
    uint32_t write = read32(hdr + 44);
    uint32_t header = ldl_le_p(packet);
    unsigned int words = (header >> 8) & 0xff;
    unsigned int padded = ROUND_UP(words, 4);
    unsigned int free_words, i;

    if (read >= HFI_QUEUE_DWORDS || write >= HFI_QUEUE_DWORDS ||
        (read & 3) || (write & 3) || !words ||
        s->hfi_sequence == 0xfff) {
        error_report("gmu-harness: invalid host command queue state");
        return false;
    }
    free_words = HFI_QUEUE_DWORDS -
                 ((write + HFI_QUEUE_DWORDS - read) % HFI_QUEUE_DWORDS);
    if (padded >= free_words) {
        error_report("gmu-harness: HFI command queue has insufficient space");
        return false;
    }
    s->waiting_hdr = header | (++s->hfi_sequence << 20);
    for (i = 0; i < padded; i++) {
        uint32_t value = i == 0 ? s->waiting_hdr :
                         i < words ? ldl_le_p(packet + i * 4) : 0xfafafafa;

        write32(queue + ((write + i) % HFI_QUEUE_DWORDS) * 4, value);
    }
    smp_wmb();
    write32(hdr + 44, (write + padded) % HFI_QUEUE_DWORDS);
    smp_wmb();
    error_report("gmu-harness: host HFI request header=%08x dwords=%u",
                 s->waiting_hdr, words);
    gmu_write_reg(0x1f994, 1);
    return true;
}

/* Return 0 for no response, 1 for an actual matching ACK, -1 for failure. */
static int read_hfi_ack(GMUHarnessState *s)
{
    hwaddr hdr = HFI_PA + HFI_QHDR + HFI_QHDR_SIZE;
    hwaddr queue = HFI_PA + HFI_QSTART + HFI_QSIZE;
    uint32_t read = read32(hdr + 40);
    uint32_t write = read32(hdr + 44);
    uint32_t msg[HFI_MAX_DWORDS];
    unsigned int words, available, i;

    if (read >= HFI_QUEUE_DWORDS || write >= HFI_QUEUE_DWORDS ||
        (read & 3) || (write & 3)) {
        error_report("gmu-harness: invalid firmware message queue indices");
        return -1;
    }
    if (read == write) {
        return 0;
    }
    smp_rmb();
    msg[0] = read32(queue + read * 4);
    words = (msg[0] >> 8) & 0xff;
    available = (write + HFI_QUEUE_DWORDS - read) % HFI_QUEUE_DWORDS;
    if (words < 3 || ROUND_UP(words, 4) > available) {
        error_report("gmu-harness: malformed firmware HFI header=%08x",
                     msg[0]);
        return -1;
    }
    for (i = 1; i < words; i++) {
        msg[i] = read32(queue + ((read + i) % HFI_QUEUE_DWORDS) * 4);
    }
    error_report("gmu-harness: firmware HFI ACK header=%08x request=%08x "
                 "result=%08x", msg[0], msg[1], msg[2]);
    if ((msg[0] & 0xff) != (s->waiting_hdr & 0xff) ||
        ((msg[0] >> 16) & 0xf) != 1 || msg[1] != s->waiting_hdr ||
        msg[2] != 0) {
        error_report("gmu-harness: unexpected or failed firmware HFI ACK");
        return -1;
    }
    if (s->hfi_sequence == 1) {
        if (words != 4 || (msg[3] >> 28) != 2) {
            error_report("gmu-harness: invalid firmware version reply");
            return -1;
        }
        error_report("gmu-harness: firmware HFI reply [%08x %08x %08x %08x]",
                     msg[0], msg[1], msg[2], msg[3]);
    }
    write32(hdr + 40, (read + ROUND_UP(words, 4)) % HFI_QUEUE_DWORDS);
    smp_wmb();
    gmu_write_reg(0x1f991, 1);
    return 1;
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
        uint8_t version_request[8];

        stl_le_p(version_request, HFI_FW_VER_HDR);
        stl_le_p(version_request + 4, 0x20000000);
        if (!send_hfi_command(s, version_request)) {
            goto fail;
        }
        s->phase = 2;
    }
    if (s->phase == 2) {
        int ack = read_hfi_ack(s);

        if (ack < 0) {
            goto fail;
        }
        if (ack > 0) {
            if (s->hfi_sequence == 1) {
                error_report("gmu-harness: actual Cortex-M3 boot and HFI "
                             "FW_VER passed");
            }
            if (s->hfi_offset == s->hfi_commands_size) {
                if (s->hfi_commands_size) {
                    error_report("gmu-harness: actual Cortex-M3 HFI input "
                                 "sequence passed commands=%u",
                                 s->hfi_command_count);
                }
                qemu_system_shutdown_request_with_code(
                    SHUTDOWN_CAUSE_GUEST_SHUTDOWN, 0);
                return;
            }
            if (!send_hfi_command(s, s->hfi_commands + s->hfi_offset)) {
                goto fail;
            }
            s->hfi_offset += ((s->waiting_hdr >> 8) & 0xff) * 4;
        }
    }
    if (now - s->start_ns >= NANOSECONDS_PER_SECOND) {
        error_report("gmu-harness: timeout phase=%u ready=%08x hfi=%08x "
                     "waiting=%08x breadcrumb=%08x sid5_fsr=%08x "
                     "sid5_far=%016" PRIx64,
                     s->phase, ready, hfi, s->waiting_hdr,
                     read32(GPU_BASE + 0x1c400 * 4 + 0x3fdc),
                     read32(SMMU_BASE + 0x8058), read64(SMMU_BASE + 0x8060));
        goto fail;
    }
    timer_mod(s->poll, now + SCALE_MS);
    return;

fail:
    qemu_system_shutdown_request_with_code(SHUTDOWN_CAUSE_GUEST_SHUTDOWN, 1);
}

static void harness_start(void *opaque)
{
    GMUHarnessState *s = opaque;

    s->phase = 0;
    s->hfi_offset = 0;
    s->hfi_sequence = 0;
    s->waiting_hdr = 0;
    s->last_ready = 0;
    s->last_hfi = 0;
    s->next_table = TABLE_BASE;
    s->root[0] = allocate_table(s);
    s->root[1] = allocate_table(s); /* SID4 has no user mappings in this test. */
    load_firmware(s);
    configure_hfi(s);
    configure_smmu(s);
    configure_lm_initial_state(s);
    /* a6xx_gmu_fw_start(): A650 v2 sets veto_fal10 before releasing CM3. */
    gmu_write_reg(0x1f8f0, 1);
    gmu_write_reg(0x1f9cc, 1);          /* TCM retention */
    gmu_write_reg(0x1f81c, 0);          /* Driver clears old status */
    gmu_write_reg(0x1f801, 2);          /* TCM_BOOT */
    gmu_write_reg(0x1f985, HFI_VA);
    gmu_write_reg(0x1f984, 1);
    gmu_write_reg(0x23b11, 0x80a008a0); /* Original GMU_FENCE_RANGE_MASK */
    gmu_write_reg(0x1f82d, 0x4052);
    /* Vendor GMU encoding of captured TB371FC DT chip ID 0x06050002. */
    gmu_write_reg(0x1f982, 0x06050200);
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
    load_hfi_commands(s);
    load_lm_config_initial_state(s);
    memory_region_add_subregion(get_system_memory(), DRAM_BASE, machine->ram);
    if (s->rpmh_cmd_db && *s->rpmh_cmd_db) {
        DeviceState *rpmh = qdev_new(TYPE_QCOM_SM8250_RPMH);
        Clock *xo = clock_new(OBJECT(machine), "rpmh-xo");

        object_property_add_child(OBJECT(machine), "rpmh", OBJECT(rpmh));
        qdev_prop_set_string(rpmh, "cmd-db-file", s->rpmh_cmd_db);
        clock_set_hz(xo, 38400000);
        qdev_connect_clock_in(rpmh, "xo-board", xo);
        sysbus_realize_and_unref(SYS_BUS_DEVICE(rpmh), &error_fatal);
        sysbus_mmio_map(SYS_BUS_DEVICE(rpmh), RPMH_GPU_MMIO, 0x03de0000);
        /* No AP boot vote or unverified internal CM3 IRQ is injected. */
    }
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

static char *harness_get_hfi_commands(Object *obj, Error **errp)
{
    return g_strdup(GMU_HARNESS(obj)->hfi_commands_file);
}

static void harness_set_hfi_commands(Object *obj, const char *value, Error **errp)
{
    GMUHarnessState *s = GMU_HARNESS(obj);

    g_free(s->hfi_commands_file);
    s->hfi_commands_file = g_strdup(value);
}

static char *harness_get_rpmh_cmd_db(Object *obj, Error **errp)
{
    GMUHarnessState *s = GMU_HARNESS(obj);

    return g_strdup(s->rpmh_cmd_db ? s->rpmh_cmd_db : "");
}

static void harness_set_rpmh_cmd_db(Object *obj, const char *value, Error **errp)
{
    GMUHarnessState *s = GMU_HARNESS(obj);

    if (s->gmu) {
        error_setg(errp, "rpmh-cmd-db is fixed after machine creation");
        return;
    }
    g_free(s->rpmh_cmd_db);
    s->rpmh_cmd_db = g_strdup(value);
}

static char *harness_get_lm_initial_state(Object *obj, Error **errp)
{
    const char *path = GMU_HARNESS(obj)->lm_config_initial_state;

    return g_strdup(path ? path : "");
}

static void harness_set_lm_initial_state(Object *obj, const char *value,
                                         Error **errp)
{
    GMUHarnessState *s = GMU_HARNESS(obj);

    if (s->gmu) {
        error_setg(errp, "lm-config-initial-state is fixed after creation");
        return;
    }
    g_free(s->lm_config_initial_state);
    s->lm_config_initial_state = g_strdup(value);
}

static void harness_finalize(Object *obj)
{
    g_free(GMU_HARNESS(obj)->rpmh_cmd_db);
    g_free(GMU_HARNESS(obj)->lm_config_initial_state);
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
    object_class_property_add_str(oc, "lm-config-initial-state",
                                  harness_get_lm_initial_state,
                                  harness_set_lm_initial_state);
    object_class_property_set_description(oc, "lm-config-initial-state",
        "Explicit six-word LE disabled LM diagnostic state (not reset data)");
    object_class_property_add_str(oc, "rpmh-cmd-db", harness_get_rpmh_cmd_db,
                                  harness_set_rpmh_cmd_db);
    object_class_property_set_description(oc, "rpmh-cmd-db",
        "Optional actual command-db image for the GPU RSCC TCS service");
    object_class_property_add_str(oc, "hfi-commands",
                                  harness_get_hfi_commands,
                                  harness_set_hfi_commands);
    object_class_property_set_description(oc, "hfi-commands",
        "Optional file of LE HFI host requests sent after actual FW_VER ACK");
}

static const TypeInfo harness_type = {
    .name = TYPE_GMU_HARNESS,
    .parent = TYPE_MACHINE,
    .instance_size = sizeof(GMUHarnessState),
    .instance_finalize = harness_finalize,
    .class_init = harness_class_init,
    .interfaces = arm_machine_interfaces,
};

static void harness_register_types(void)
{
    type_register_static(&harness_type);
}

type_init(harness_register_types)
