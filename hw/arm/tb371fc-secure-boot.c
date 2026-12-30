/*
 * Explicit EL3 firmware loading for TB371FC bring-up.
 *
 * No vendor ABI, signature decision, PSCI service, or QSEE reply is fabricated.
 * The caller declares RAM extents and initial x0/x1. The backend independently
 * validates the ELF against real secure-only RAM, then uses native ARM execution.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#include "qemu/osdep.h"
#include "qemu/bswap.h"
#include "qemu/cutils.h"
#include "qemu/host-utils.h"
#include "qemu/units.h"
#include "qapi/error.h"
#include "exec/cpu-common.h"
#include "hw/core/loader.h"
#include "migration/blocker.h"
#include "system/address-spaces.h"
#include "elf.h"
#include "tb371fc-secure-boot.h"

typedef struct SecureSegment {
    uint64_t base, size, file_offset, file_size;
    uint32_t flags;
} SecureSegment;

static bool secure_uint64(const char *text, uint64_t *value)
{
    return text && g_ascii_isdigit(text[0]) &&
           !qemu_strtou64(text, NULL, 0, value);
}

static bool secure_regions(TB371FCSecureBoot *s, Error **errp)
{
    g_auto(GStrv) regions = NULL;
    uint64_t total = 0;

    if (!s->regions || !*s->regions || strlen(s->regions) > 2048) {
        error_setg(errp, "secure-ram-regions requires explicit BASE/SIZE extents");
        return false;
    }
    regions = g_strsplit(s->regions, ":", -1);
    s->count = g_strv_length(regions);
    if (s->count > TB371FC_SECURE_MAX_REGIONS) {
        error_setg(errp, "at most %u secure RAM regions are supported",
                   TB371FC_SECURE_MAX_REGIONS);
        return false;
    }
    for (unsigned i = 0; i < s->count; i++) {
        g_auto(GStrv) pair = g_strsplit(regions[i], "/", -1);
        TB371FCSecureRegion *r = &s->region[i];

        if (g_strv_length(pair) != 2 ||
            !secure_uint64(pair[0], &r->base) ||
            !secure_uint64(pair[1], &r->size) ||
            !r->size || (r->base | r->size) & 0xfff ||
            r->base >= (1ULL << 32) || r->size > (1ULL << 32) - r->base ||
            r->size > TB371FC_SECURE_MAX_BYTES - total) {
            error_setg(errp, "secure RAM region %u must be page aligned, within "
                       "32-bit physical space, and total at most 64 MiB", i);
            return false;
        }
        total += r->size;
        for (unsigned j = 0; j < i; j++) {
            TB371FCSecureRegion *p = &s->region[j];

            if (r->base < p->base + p->size && p->base < r->base + r->size) {
                error_setg(errp, "secure RAM regions %u and %u overlap", j, i);
                return false;
            }
        }
    }
    return true;
}

bool tb371fc_secure_prepare(TB371FCSecureBoot *s, Object *owner,
                            MemoryRegion *sysmem, MachineState *ms,
                            Error **errp)
{
    if (!s->enabled) {
        if (s->regions || s->sha256 || s->reset_x0 || s->reset_x1 ||
            s->release_all) {
            error_setg(errp, "secure boot inputs require secure-el3=on");
            return false;
        }
        return true;
    }
    if (!ms->firmware || ms->kernel_filename || ms->initrd_filename ||
        ms->dtb || (ms->kernel_cmdline && *ms->kernel_cmdline)) {
        error_setg(errp, "secure-el3 requires -bios with an ELF and excludes "
                   "-kernel, -initrd, -dtb and -append");
        return false;
    }
    if (!s->sha256 || strlen(s->sha256) != 64 ||
        strspn(s->sha256, "0123456789abcdef") != 64) {
        error_setg(errp, "secure-firmware-sha256 requires a lowercase SHA-256 pin");
        return false;
    }
    if (!secure_uint64(s->reset_x0, &s->x0) ||
        !secure_uint64(s->reset_x1, &s->x1)) {
        error_setg(errp, "secure-reset-x0 and secure-reset-x1 must both be "
                   "explicit unsigned values; no vendor handoff is inferred");
        return false;
    }
    if (!secure_regions(s, errp)) {
        return false;
    }

    memory_region_init(&s->memory, owner, "tb371fc-secure-memory", UINT64_MAX);
    /* Secure accesses may reach existing ordinary RAM and peripherals. */
    memory_region_add_subregion_overlap(&s->memory, 0, sysmem, -1);
    address_space_init(&s->as, &s->memory, "tb371fc-secure");

    error_setg(&s->migration_blocker,
               "TB371FC explicit EL3 bring-up has no qualified migration ABI");
    if (migrate_add_blocker(&s->migration_blocker, errp) < 0) {
        return false;
    }
    return true;
}

static uint8_t *secure_read(const char *path, const char *expected,
                            size_t *size, Error **errp)
{
    g_autofree uint8_t *data = NULL;
    g_autofree char *digest = NULL;
    struct stat before, after;
    int fd = qemu_open_old(path, O_RDONLY | O_BINARY | O_NONBLOCK);
    ssize_t got;

    if (fd < 0) {
        error_setg_errno(errp, errno, "cannot open secure firmware");
        return NULL;
    }
    if (fstat(fd, &before) || !S_ISREG(before.st_mode) ||
        before.st_size < sizeof(Elf64_Ehdr) ||
        before.st_size > TB371FC_SECURE_MAX_BYTES) {
        error_setg(errp, "secure firmware must be a regular ELF file of "
                   "64 bytes to 64 MiB");
        close(fd);
        return NULL;
    }
    data = g_malloc(before.st_size);
    got = 0;
    while (got < before.st_size) {
        ssize_t nread = read(fd, data + got, before.st_size - got);

        if (nread < 0 && errno == EINTR) {
            continue;
        }
        if (nread <= 0) {
            break;
        }
        got += nread;
    }
    if (fstat(fd, &after) || got != before.st_size ||
        before.st_dev != after.st_dev || before.st_ino != after.st_ino ||
        before.st_size != after.st_size || before.st_mtime != after.st_mtime ||
        before.st_ctime != after.st_ctime) {
        error_setg(errp, "secure firmware changed or could not be read completely");
        close(fd);
        return NULL;
    }
    close(fd);
    digest = g_compute_checksum_for_data(G_CHECKSUM_SHA256, data, got);
    if (strcmp(digest, expected)) {
        error_setg(errp, "secure firmware SHA-256 pin mismatch");
        return NULL;
    }
    *size = got;
    return g_steal_pointer(&data);
}

static bool secure_contains(TB371FCSecureBoot *s, uint64_t base, uint64_t size)
{
    for (unsigned i = 0; i < s->count; i++) {
        TB371FCSecureRegion *r = &s->region[i];

        if (base >= r->base && base - r->base < r->size &&
            size <= r->size - (base - r->base)) {
            return true;
        }
    }
    return false;
}

static bool secure_elf(TB371FCSecureBoot *s, const uint8_t *data, size_t size,
                        SecureSegment *segments, unsigned *nseg, Error **errp)
{
    uint64_t phoff, entry, total = 0;
    uint16_t phnum;
    bool executable_entry = false;

    if (memcmp(data, ELFMAG, SELFMAG) ||
        data[EI_CLASS] != ELFCLASS64 || data[EI_DATA] != ELFDATA2LSB ||
        data[EI_VERSION] != EV_CURRENT ||
        lduw_le_p(data + 16) != ET_EXEC ||
        lduw_le_p(data + 18) != EM_AARCH64 ||
        ldl_le_p(data + 20) != EV_CURRENT || ldl_le_p(data + 48) ||
        lduw_le_p(data + 52) != sizeof(Elf64_Ehdr) ||
        lduw_le_p(data + 54) != sizeof(Elf64_Phdr)) {
        error_setg(errp, "secure firmware requires fixed-address little-endian "
                   "AArch64 ELF64 ET_EXEC with flags zero");
        return false;
    }
    entry = ldq_le_p(data + 24);
    phoff = ldq_le_p(data + 32);
    phnum = lduw_le_p(data + 56);
    if (!phnum || phnum > TB371FC_SECURE_MAX_PHDRS ||
        phoff < sizeof(Elf64_Ehdr) || phoff > size ||
        phnum > (size - phoff) / sizeof(Elf64_Phdr) || (entry & 3)) {
        error_setg(errp, "secure firmware has invalid entry or program headers");
        return false;
    }
    *nseg = 0;
    for (unsigned i = 0; i < phnum; i++) {
        const uint8_t *p = data + phoff + i * sizeof(Elf64_Phdr);
        uint32_t type = ldl_le_p(p), flags = ldl_le_p(p + 4);
        uint64_t off = ldq_le_p(p + 8), va = ldq_le_p(p + 16);
        uint64_t pa = ldq_le_p(p + 24), filesz = ldq_le_p(p + 32);
        uint64_t memsz = ldq_le_p(p + 40), align = ldq_le_p(p + 48);

        if (off > size || filesz > size - off) {
            error_setg(errp, "secure firmware program header %u exceeds file", i);
            return false;
        }
        if (type == PT_NULL) {
            continue; /* Qualcomm hash/signature metadata is not authenticated. */
        }
        if (type != PT_LOAD || filesz > memsz || va != pa ||
            (flags & ~(PF_R | PF_W | PF_X)) ||
            (align > 1 && (!is_power_of_2(align) ||
                          ((pa - off) & (align - 1))))) {
            error_setg(errp, "unsupported secure firmware program header %u", i);
            return false;
        }
        if (!memsz) {
            continue;
        }
        if (!secure_contains(s, pa, memsz) ||
            memsz > TB371FC_SECURE_MAX_BYTES - total) {
            error_setg(errp, "secure firmware segment %u is not wholly inside "
                       "one explicit secure RAM region or exceeds 64 MiB", i);
            return false;
        }
        for (unsigned j = 0; j < *nseg; j++) {
            if (pa < segments[j].base + segments[j].size &&
                segments[j].base < pa + memsz) {
                error_setg(errp, "secure firmware load segments overlap");
                return false;
            }
        }
        segments[*nseg] = (SecureSegment) {
            .base = pa, .size = memsz, .file_offset = off,
            .file_size = filesz, .flags = flags,
        };
        (*nseg)++;
        total += memsz;
        if ((flags & PF_X) && entry >= pa &&
            entry - pa <= filesz && filesz - (entry - pa) >= 4) {
            executable_entry = true;
        }
    }
    if (!*nseg || !executable_entry) {
        error_setg(errp, "secure firmware entry must be a complete file-backed "
                   "executable instruction");
        return false;
    }
    s->entry = entry;
    return true;
}

bool tb371fc_secure_load(TB371FCSecureBoot *s, Object *owner,
                         MemoryRegion *sysmem, const char *filename,
                         Error **errp)
{
    g_autofree uint8_t *data = NULL;
    SecureSegment segments[TB371FC_SECURE_MAX_PHDRS];
    size_t size;
    unsigned nseg;

    /* Called only after every ordinary board RAM/MMIO mapping exists. */
    for (unsigned i = 0; i < s->count; i++) {
        TB371FCSecureRegion *r = &s->region[i];
        MemoryRegionSection section = memory_region_find(sysmem, r->base, r->size);

        if (section.mr) {
            memory_region_unref(section.mr);
            error_setg(errp, "secure RAM region %u overlaps nonsecure board "
                       "memory; shadowing RAM, ROM or MMIO is forbidden", i);
            return false;
        }
    }
    data = secure_read(filename, s->sha256, &size, errp);
    if (!data || !secure_elf(s, data, size, segments, &nseg, errp)) {
        return false;
    }

    /* No RAM is installed and no guest byte is written before validation. */
    for (unsigned i = 0; i < s->count; i++) {
        g_autofree char *name = g_strdup_printf("tb371fc.secure-ram.%u", i);
        TB371FCSecureRegion *r = &s->region[i];

        /*
         * MachineState owns this region but is not a DeviceState. The
         * migration-registering helper requires a device owner; native EL3
         * already blocks migration, so retain ownership without registration.
         */
        memory_region_init_ram_flags_nomigrate(&r->ram, owner, name, r->size,
                                               0, &error_fatal);
        memory_region_add_subregion(&s->memory, r->base, &r->ram);
    }
    for (unsigned i = 0; i < nseg; i++) {
        SecureSegment *p = &segments[i];
        g_autofree char *name = g_strdup_printf("tb371fc.secure-elf.%u", i);
        g_autofree uint8_t *blob = g_malloc0(p->size);

        memcpy(blob, data + p->file_offset, p->file_size);
        /* Restore both file bytes and BSS on reset, in the secure AS only. */
        rom_add_blob_fixed_as(name, blob, p->size, p->base, &s->as);
    }
    return true;
}

void tb371fc_secure_finalize(TB371FCSecureBoot *s)
{
    if (s->migration_blocker) {
        migrate_del_blocker(&s->migration_blocker);
    }
    g_free(s->regions);
    g_free(s->sha256);
    g_free(s->reset_x0);
    g_free(s->reset_x1);
}
