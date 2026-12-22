/*
 * Qualcomm SCM memory assignment (MP service, call ASSIGN) reference
 *
 * qcom_scm_assign_mem() asks the secure side to move pages between virtual
 * machines: Linux is HLOS (VMID 3), the audio DSP is LPASS or ADSP_Q6, and so
 * on. Once HLOS is not an owner any more, a Linux access to the pages is a
 * kernel bug. This device keeps the owners of every page and puts a guard over
 * the pages HLOS may not access, so such an access is logged and ends in an
 * external abort.
 *
 * The call and its buffers follow the public Linux driver
 * (drivers/firmware/qcom/qcom_scm.c). What the secure firmware checks, which
 * error it returns, and how the bus reacts are not measured: see
 * tb371fc/docs/scm-mem-assign.md.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/bswap.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "qemu/units.h"
#include "hw/core/cpu.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/smccc-provider.h"
#include "hw/misc/qcom-scm-mem-assign.h"
#include "migration/vmstate.h"
#include "system/address-spaces.h"
#include "system/memory.h"

/* Function IDs without the "fast call" and "64-bit" bits (31 and 30). */
#define SCM_FN_MASK             UINT32_C(0x3fffffff)
#define SCM_FN_IS_CALL_AVAIL    UINT32_C(0x02000601)
#define SCM_FN_MP_ASSIGN        UINT32_C(0x02000c16)
#define SCM_FN_64BIT            UINT32_C(0x40000000)

/* Seven arguments; the first, third and fifth are read-only buffers. */
#define SCM_ASSIGN_ARGINFO      0x1117

#define SCM_EINVAL_ARG          (-2)
#define SCM_EINVAL_ADDR         (-3)
#define SCM_ENOMEM              (-5)

#define SCM_VMID_HLOS           3
#define SCM_HLOS_ONLY           BIT_ULL(SCM_VMID_HLOS)
#define SCM_PERM_WRITE          0x2
#define SCM_PERM_READ           0x4
#define SCM_PERM_RW             (SCM_PERM_READ | SCM_PERM_WRITE)

#define SCM_PAGE_SIZE           (4 * KiB)
#define SCM_MAX_VMID            64
#define SCM_MAX_REGIONS         256

typedef struct ScmMemRegion {
    uint64_t addr;
    uint64_t size;
} QEMU_PACKED ScmMemRegion;

typedef struct ScmDestVm {
    uint32_t vmid;
    uint32_t perm;
    uint64_t ctx;
    uint32_t ctx_size;
    uint32_t unused;
} QEMU_PACKED ScmDestVm;

/* The range that holds @addr, or the first one above it. */
static uint32_t scm_range_index(const QcomScmMemAssignState *s, uint64_t addr)
{
    uint32_t low = 0, high = s->range_count;

    while (low < high) {
        uint32_t mid = (low + high) / 2;

        if (s->ranges[mid].base + s->ranges[mid].size <= addr) {
            low = mid + 1;
        } else {
            high = mid;
        }
    }
    return low;
}

static const QcomScmMemRange *scm_find_range(const QcomScmMemAssignState *s,
                                             uint64_t addr)
{
    uint32_t i = scm_range_index(s, addr);

    return i < s->range_count && s->ranges[i].base <= addr ?
           &s->ranges[i] : NULL;
}

/* True when HLOS lacks an access that plain RAM would allow. */
static bool scm_guarded(const QcomScmMemRange *r)
{
    return (r->hlos_perm & SCM_PERM_RW) != SCM_PERM_RW;
}

static bool scm_access_ok(QcomScmMemAssignState *s, hwaddr addr, unsigned size,
                          uint32_t perm, MemTxAttrs attrs)
{
    const QcomScmMemRange *r = scm_find_range(s, addr);
    g_autofree char *who = NULL;

    if (!r || (r->hlos_perm & perm) || attrs.debug) {
        return true;
    }
    if (current_cpu && !attrs.unspecified) {
        who = g_strdup_printf("CPU%d", current_cpu->cpu_index);
    }
    qemu_log_mask(LOG_GUEST_ERROR,
                  "scm-mem-assign: %s %s of %u bytes at 0x%" HWADDR_PRIx
                  " denied: 0x%" PRIx64 "+0x%" PRIx64 " was assigned to VMID "
                  "mask 0x%" PRIx64 "%s\n", who ? who : "device DMA",
                  perm == SCM_PERM_WRITE ? "write" : "read", size, addr,
                  r->base, r->size, r->owners,
                  r->owners & SCM_HLOS_ONLY ? " (HLOS lacks this permission)" :
                                              " (HLOS is not an owner)");
    return false;
}

static MemTxResult scm_guard_read(void *opaque, hwaddr offset, uint64_t *value,
                                  unsigned size, MemTxAttrs attrs)
{
    QcomScmMemAssignState *s = opaque;
    uint8_t *host = memory_region_get_ram_ptr(s->ram);

    if (!scm_access_ok(s, s->ram_base + offset, size, SCM_PERM_READ, attrs)) {
        *value = 0;
        return MEMTX_ERROR;
    }
    *value = ldn_le_p(host + offset, size);
    return MEMTX_OK;
}

static MemTxResult scm_guard_write(void *opaque, hwaddr offset, uint64_t value,
                                   unsigned size, MemTxAttrs attrs)
{
    QcomScmMemAssignState *s = opaque;
    uint8_t *host = memory_region_get_ram_ptr(s->ram);

    if (!scm_access_ok(s, s->ram_base + offset, size, SCM_PERM_WRITE, attrs)) {
        return MEMTX_ERROR;
    }
    stn_le_p(host + offset, size, value);
    memory_region_set_dirty(s->ram, offset, size);
    return MEMTX_OK;
}

static const MemoryRegionOps scm_guard_ops = {
    .read_with_attrs = scm_guard_read,
    .write_with_attrs = scm_guard_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 1, .valid.max_access_size = 8,
    .valid.unaligned = true,
    .impl.min_access_size = 1, .impl.max_access_size = 8,
    .impl.unaligned = true,
};

/*
 * The flat view holds the guard region itself, never an alias, so aliases may
 * be destroyed at any time (docs/devel/memory.rst).
 */
static void scm_update_guards(QcomScmMemAssignState *s)
{
    MemoryRegion *sysmem = get_system_memory();
    uint32_t i;

    memory_region_transaction_begin();
    for (i = 0; i < s->alias_count; i++) {
        memory_region_del_subregion(sysmem, &s->alias[i]);
        object_unparent(OBJECT(&s->alias[i]));
    }
    s->alias_count = 0;
    for (i = 0; i < s->range_count; i++) {
        const QcomScmMemRange *r = &s->ranges[i];
        MemoryRegion *alias = &s->alias[s->alias_count];

        if (!scm_guarded(r)) {
            continue;
        }
        memory_region_init_alias(alias, OBJECT(s), "scm-guard[*]", &s->guard,
                                 r->base - s->ram_base, r->size);
        memory_region_add_subregion_overlap(sysmem, r->base, alias, 1);
        s->alias_count++;
    }
    memory_region_transaction_commit();
}

static bool scm_in_ram(const QcomScmMemAssignState *s, uint64_t addr,
                       uint64_t size)
{
    uint64_t ram_size = memory_region_size(s->ram);

    return size && addr >= s->ram_base && size <= ram_size &&
           addr - s->ram_base <= ram_size - size;
}

/* Every page of [addr, addr + size) must have exactly the owners @owners. */
static bool scm_owners_match(const QcomScmMemAssignState *s, uint64_t addr,
                             uint64_t size, uint64_t owners)
{
    uint64_t end = addr + size;

    for (uint32_t i = scm_range_index(s, addr); addr < end; i++) {
        const QcomScmMemRange *r = i < s->range_count ? &s->ranges[i] : NULL;

        if ((!r || r->base > addr) && owners != SCM_HLOS_ONLY) {
            return false;
        }
        if (!r || r->base >= end) {
            return true;
        }
        if (r->owners != owners) {
            return false;
        }
        addr = r->base + r->size;
    }
    return true;
}

static void scm_append(GArray *out, QcomScmMemRange r)
{
    if (out->len) {
        QcomScmMemRange *last = &g_array_index(out, QcomScmMemRange,
                                               out->len - 1);

        if (last->base + last->size == r.base && last->owners == r.owners &&
            last->hlos_perm == r.hlos_perm) {
            last->size += r.size;
            return;
        }
    }
    g_array_append_val(out, r);
}

static GArray *scm_set_range(GArray *in, QcomScmMemRange new_range)
{
    GArray *out = g_array_new(false, false, sizeof(QcomScmMemRange));
    uint64_t end = new_range.base + new_range.size;
    bool tracked = new_range.owners != SCM_HLOS_ONLY || scm_guarded(&new_range);
    bool placed = !tracked;

    for (unsigned i = 0; i < in->len; i++) {
        QcomScmMemRange r = g_array_index(in, QcomScmMemRange, i);
        uint64_t r_end = r.base + r.size;

        if (r.base < new_range.base) {
            QcomScmMemRange head = r;

            head.size = MIN(r_end, new_range.base) - r.base;
            scm_append(out, head);
        }
        if (!placed && r_end > new_range.base) {
            scm_append(out, new_range);
            placed = true;
        }
        if (r_end > end) {
            QcomScmMemRange tail = r;

            tail.base = MAX(r.base, end);
            tail.size = r_end - tail.base;
            scm_append(out, tail);
        }
    }
    if (!placed) {
        scm_append(out, new_range);
    }
    g_array_unref(in);
    return out;
}

/* A buffer the caller passes must be RAM that HLOS itself can read. */
static bool scm_read_buffer(QcomScmMemAssignState *s, uint64_t addr,
                            void *data, uint64_t size)
{
    return scm_in_ram(s, addr, size) &&
           address_space_read(&address_space_memory, addr,
                              MEMTXATTRS_UNSPECIFIED, data, size) == MEMTX_OK;
}

static int64_t scm_assign(QcomScmMemAssignState *s, const uint64_t arg[7])
{
    ScmMemRegion mem[SCM_MAX_REGIONS];
    uint32_t src[SCM_MAX_VMID];
    ScmDestVm dest[SCM_MAX_VMID];
    unsigned mem_count = arg[1] / sizeof(mem[0]);
    unsigned src_count = arg[3] / sizeof(src[0]);
    unsigned dest_count = arg[5] / sizeof(dest[0]);
    QcomScmMemRange new_range = { 0 };
    uint64_t from = 0;
    GArray *ranges;

    if (!arg[1] || arg[1] > sizeof(mem) || arg[1] % sizeof(mem[0]) ||
        !arg[3] || arg[3] > sizeof(src) || arg[3] % sizeof(src[0]) ||
        !arg[5] || arg[5] > sizeof(dest) || arg[5] % sizeof(dest[0]) ||
        arg[6]) {
        return SCM_EINVAL_ARG;
    }
    if (!scm_read_buffer(s, arg[0], mem, arg[1]) ||
        !scm_read_buffer(s, arg[2], src, arg[3]) ||
        !scm_read_buffer(s, arg[4], dest, arg[5])) {
        return SCM_EINVAL_ADDR;
    }
    for (unsigned i = 0; i < src_count; i++) {
        uint32_t vmid = le32_to_cpu(src[i]);

        if (vmid >= SCM_MAX_VMID) {
            return SCM_EINVAL_ARG;
        }
        from |= BIT_ULL(vmid);
    }
    for (unsigned i = 0; i < dest_count; i++) {
        uint32_t vmid = le32_to_cpu(dest[i].vmid);
        uint32_t perm = le32_to_cpu(dest[i].perm);

        if (vmid >= SCM_MAX_VMID || !perm || perm > 7) {
            return SCM_EINVAL_ARG;
        }
        new_range.owners |= BIT_ULL(vmid);
        if (vmid == SCM_VMID_HLOS) {
            new_range.hlos_perm = perm;
        }
    }

    /* Check everything first: a refused call changes no page. */
    for (unsigned i = 0; i < mem_count; i++) {
        uint64_t addr = le64_to_cpu(mem[i].addr);
        uint64_t size = le64_to_cpu(mem[i].size);

        if (!QEMU_IS_ALIGNED(addr | size, SCM_PAGE_SIZE) ||
            !scm_in_ram(s, addr, size)) {
            return SCM_EINVAL_ADDR;
        }
        if (!scm_owners_match(s, addr, size, from)) {
            qemu_log_mask(LOG_GUEST_ERROR,
                          "scm-mem-assign: 0x%" PRIx64 "+0x%" PRIx64
                          " refused: VMID mask 0x%" PRIx64
                          " is not the current owner\n", addr, size, from);
            return SCM_EINVAL_ARG;
        }
    }

    ranges = g_array_new(false, false, sizeof(QcomScmMemRange));
    g_array_append_vals(ranges, s->ranges, s->range_count);
    for (unsigned i = 0; i < mem_count; i++) {
        new_range.base = le64_to_cpu(mem[i].addr);
        new_range.size = le64_to_cpu(mem[i].size);
        ranges = scm_set_range(ranges, new_range);
    }
    if (ranges->len > ARRAY_SIZE(s->ranges)) {
        g_array_unref(ranges);
        return SCM_ENOMEM;
    }
    s->range_count = ranges->len;
    memcpy(s->ranges, ranges->data, ranges->len * sizeof(s->ranges[0]));
    g_array_unref(ranges);
    scm_update_guards(s);
    return 0;
}

static bool scm_mem_assign_call(Object *obj, uint64_t regs[8], bool aarch64)
{
    QcomScmMemAssignState *s = QCOM_SCM_MEM_ASSIGN(obj);
    uint32_t function = regs[0] & SCM_FN_MASK;
    bool wide = regs[0] & SCM_FN_64BIT;
    uint64_t arg[7] = { regs[2], regs[3], regs[4] };
    uint64_t result = 0;
    int64_t status = 0;

    if (regs[0] > UINT32_MAX || (wide && !aarch64)) {
        return false;
    }
    if (function == SCM_FN_IS_CALL_AVAIL) {
        uint32_t query = regs[2] & SCM_FN_MASK;

        /* Queries about other calls belong to the other providers. */
        if (regs[1] != 1 || regs[2] > UINT32_MAX ||
            (query != SCM_FN_IS_CALL_AVAIL && query != SCM_FN_MP_ASSIGN)) {
            return false;
        }
        result = 1;
    } else if (function == SCM_FN_MP_ASSIGN) {
        uint8_t extra[4 * sizeof(uint64_t)];
        unsigned word = wide ? 8 : 4;

        /* Arguments 3 to 6 are in memory: x5 holds their address. */
        if (regs[1] != SCM_ASSIGN_ARGINFO) {
            status = SCM_EINVAL_ARG;
        } else if (!scm_read_buffer(s, regs[5], extra, 4 * word)) {
            status = SCM_EINVAL_ADDR;
        } else {
            for (unsigned i = 0; i < 4; i++) {
                arg[3 + i] = ldn_le_p(extra + i * word, word);
            }
            status = scm_assign(s, arg);
        }
    } else {
        return false;
    }
    regs[0] = status;
    regs[1] = result;
    regs[2] = 0;
    regs[3] = 0;
    return true;
}

/*
 * The enter phase runs before the boot ROM blobs are written back to RAM, so
 * a rebooted kernel image is never lost behind a guard.
 */
static void scm_mem_assign_reset_enter(Object *obj, ResetType type)
{
    QcomScmMemAssignState *s = QCOM_SCM_MEM_ASSIGN(obj);

    s->range_count = 0;
    scm_update_guards(s);
}

static int scm_mem_assign_post_load(void *opaque, int version_id)
{
    QcomScmMemAssignState *s = opaque;
    uint64_t next = s->ram_base;

    for (uint32_t i = 0; i < s->range_count; i++) {
        const QcomScmMemRange *r = &s->ranges[i];
        bool hlos = r->owners & SCM_HLOS_ONLY;

        if (r->base < next || !scm_in_ram(s, r->base, r->size) ||
            !QEMU_IS_ALIGNED(r->base | r->size, SCM_PAGE_SIZE) ||
            !r->owners || r->hlos_perm > 7 || hlos != !!r->hlos_perm) {
            return -EINVAL;
        }
        next = r->base + r->size;
    }
    scm_update_guards(s);
    return 0;
}

static bool scm_range_count_valid(void *opaque, int version_id)
{
    QcomScmMemAssignState *s = opaque;

    return s->range_count <= ARRAY_SIZE(s->ranges);
}

static const VMStateDescription vmstate_scm_mem_range = {
    .name = "qcom-scm-mem-range",
    .version_id = 1,
    .minimum_version_id = 1,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT64(base, QcomScmMemRange),
        VMSTATE_UINT64(size, QcomScmMemRange),
        VMSTATE_UINT64(owners, QcomScmMemRange),
        VMSTATE_UINT32(hlos_perm, QcomScmMemRange),
        VMSTATE_END_OF_LIST()
    },
};

static const VMStateDescription vmstate_scm_mem_assign = {
    .name = TYPE_QCOM_SCM_MEM_ASSIGN,
    .version_id = 1,
    .minimum_version_id = 1,
    .post_load = scm_mem_assign_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32(range_count, QcomScmMemAssignState),
        VMSTATE_VALIDATE("range count", scm_range_count_valid),
        VMSTATE_STRUCT_VARRAY_UINT32(ranges, QcomScmMemAssignState,
                                     range_count, 1, vmstate_scm_mem_range,
                                     QcomScmMemRange),
        VMSTATE_END_OF_LIST()
    },
};

static void scm_mem_assign_realize(DeviceState *dev, Error **errp)
{
    QcomScmMemAssignState *s = QCOM_SCM_MEM_ASSIGN(dev);

    if (!s->ram) {
        error_setg(errp, "'ram' link not set");
        return;
    }
    memory_region_init_io(&s->guard, OBJECT(dev), &scm_guard_ops, s,
                          "scm-mem-guard", memory_region_size(s->ram));
}

static const Property scm_mem_assign_properties[] = {
    DEFINE_PROP_LINK("ram", QcomScmMemAssignState, ram, TYPE_MEMORY_REGION,
                     MemoryRegion *),
    DEFINE_PROP_UINT64("ram-base", QcomScmMemAssignState, ram_base, 0),
};

static void scm_mem_assign_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);
    ResettableClass *rc = RESETTABLE_CLASS(klass);
    SmcccProviderClass *sc = SMCCC_PROVIDER_CLASS(klass);

    dc->desc = "Qualcomm SCM memory assignment reference";
    dc->realize = scm_mem_assign_realize;
    dc->vmsd = &vmstate_scm_mem_assign;
    dc->user_creatable = false;
    device_class_set_props(dc, scm_mem_assign_properties);
    rc->phases.enter = scm_mem_assign_reset_enter;
    sc->call = scm_mem_assign_call;
}

static const TypeInfo scm_mem_assign_info = {
    .name = TYPE_QCOM_SCM_MEM_ASSIGN,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(QcomScmMemAssignState),
    .class_init = scm_mem_assign_class_init,
    .interfaces = (const InterfaceInfo[]) {
        { TYPE_SMCCC_PROVIDER },
        { }
    },
};

static void scm_mem_assign_register_types(void)
{
    type_register_static(&scm_mem_assign_info);
}
type_init(scm_mem_assign_register_types)
