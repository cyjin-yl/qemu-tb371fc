/*
 * Qualcomm Adreno CP SMMU register aperture.
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * The captured 4.19 KGSL driver uses MP command 0x1b to select the SMMU
 * context bank visible to CP aperture 0. This is a register-access binding,
 * not an authorization to bypass translation or access arbitrary RAM.
 */
#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "qemu/bswap.h"
#include "qemu/module.h"
#include "migration/vmstate.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/resettable.h"
#include "hw/core/smccc-provider.h"
#include "hw/arm/arm-smmuv2.h"
#include "hw/arm/qcom-adreno-smmu.h"

#define SCM_CP_SMMU_APERTURE UINT64_C(0x42000c1b)
#define CP_CONTEXT_SIZE 4096

struct QcomAdrenoSMMUState {
    DeviceState parent_obj;
    DeviceState *smmu;
    MemoryRegion cp_window;
    MemoryRegion cp_context;
    AddressSpace cp_as;
    uint32_t context_base;
    uint32_t num_context_banks;
    uint32_t context_bank;
};

static void adreno_smmu_apply(QcomAdrenoSMMUState *s)
{
    memory_region_transaction_begin();
    memory_region_set_enabled(&s->cp_context, false);
    if (s->context_bank != UINT32_MAX) {
        memory_region_set_alias_offset(&s->cp_context, s->context_base +
                                        s->context_bank * CP_CONTEXT_SIZE);
        memory_region_set_enabled(&s->cp_context, true);
    }
    memory_region_transaction_commit();
}

static bool adreno_smmu_call(Object *obj, uint64_t args[8], bool aarch64)
{
    QcomAdrenoSMMUState *s = QCOM_ADRENO_SMMU(obj);
    uint32_t cb;

    /*
     * Verified kgsl_iommu.c contract:
     * arginfo=SCM_ARGS(4), arg0=0xffff0000 | (aperture << 8) | cb,
     * arg1..3=0xffffffff. Only the observed CP register aperture 0 is
     * implemented. Unsupported requests retain normal SMCCC rejection.
     */
    if (!aarch64 || args[0] != SCM_CP_SMMU_APERTURE ||
        args[1] != 4 || args[2] > UINT32_MAX ||
        (args[2] & UINT32_C(0xffffff00)) != UINT32_C(0xffff0000) ||
        args[3] != UINT32_MAX || args[4] != UINT32_MAX ||
        args[5] != UINT32_MAX) {
        return false;
    }
    cb = args[2] & 0xff;
    if (cb >= s->num_context_banks) {
        return false;
    }

    /* The same binding is consumed by the actual CP register transactions. */
    s->context_bank = cb;
    adreno_smmu_apply(s);
    args[0] = args[1] = args[2] = args[3] = 0;
    return true;
}

static bool adreno_smmu_access_valid(QcomAdrenoSMMUState *s,
                                    unsigned aperture, hwaddr offset,
                                    unsigned size)
{
    return aperture == 0 && s->context_bank != UINT32_MAX &&
           (size == 4 || size == 8) && !(offset & (size - 1)) &&
           offset <= CP_CONTEXT_SIZE - size;
}

MemTxResult qcom_adreno_smmu_cp_read(DeviceState *dev, unsigned aperture,
                                    hwaddr offset, unsigned size,
                                    uint64_t *value)
{
    QcomAdrenoSMMUState *s = QCOM_ADRENO_SMMU(dev);
    uint64_t data = 0;
    MemTxResult result;
    MemTxAttrs attrs = { .secure = false, .user = false };

    *value = 0;
    if (!adreno_smmu_access_valid(s, aperture, offset, size)) {
        return MEMTX_ERROR;
    }
    result = address_space_read(&s->cp_as, offset, attrs, &data, size);
    if (result == MEMTX_OK) {
        *value = le64_to_cpu(data);
    }
    return result;
}

MemTxResult qcom_adreno_smmu_cp_write(DeviceState *dev, unsigned aperture,
                                     hwaddr offset, unsigned size,
                                     uint64_t value)
{
    QcomAdrenoSMMUState *s = QCOM_ADRENO_SMMU(dev);
    uint64_t data = cpu_to_le64(value);
    MemTxAttrs attrs = { .secure = false, .user = false };

    if (!adreno_smmu_access_valid(s, aperture, offset, size)) {
        return MEMTX_ERROR;
    }
    return address_space_write(&s->cp_as, offset, attrs, &data, size);
}

uint32_t qcom_adreno_smmu_context_bank(DeviceState *dev)
{
    return QCOM_ADRENO_SMMU(dev)->context_bank;
}

static void adreno_smmu_get_context(Object *obj, Visitor *v, const char *name,
                                    void *opaque, Error **errp)
{
    uint32_t cb = QCOM_ADRENO_SMMU(obj)->context_bank;

    visit_type_uint32(v, name, &cb, errp);
}

static void adreno_smmu_reset_hold(Object *obj, ResetType type)
{
    QcomAdrenoSMMUState *s = QCOM_ADRENO_SMMU(obj);

    s->context_bank = UINT32_MAX;
    adreno_smmu_apply(s);
}

static int adreno_smmu_post_load(void *opaque, int version)
{
    QcomAdrenoSMMUState *s = opaque;

    if (s->context_bank != UINT32_MAX &&
        s->context_bank >= s->num_context_banks) {
        return -EINVAL;
    }
    adreno_smmu_apply(s);
    return 0;
}

static const VMStateDescription vmstate_adreno_smmu = {
    .name = TYPE_QCOM_ADRENO_SMMU,
    .version_id = 1,
    .minimum_version_id = 1,
    .post_load = adreno_smmu_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32(context_bank, QcomAdrenoSMMUState),
        VMSTATE_END_OF_LIST()
    },
};

static void adreno_smmu_realize(DeviceState *dev, Error **errp)
{
    QcomAdrenoSMMUState *s = QCOM_ADRENO_SMMU(dev);
    uint64_t mmio_size, cb_count;

    if (!s->smmu || !s->smmu->realized) {
        error_setg(errp, "Adreno CP aperture requires a realized SMMUv2");
        return;
    }
    mmio_size = object_property_get_uint(OBJECT(s->smmu), "mmio-size",
                                         &error_abort);
    cb_count = object_property_get_uint(OBJECT(s->smmu), "num-context-banks",
                                        &error_abort);
    if (mmio_size > UINT32_MAX || !cb_count || cb_count > 256 ||
        cb_count * CP_CONTEXT_SIZE > mmio_size / 2) {
        error_setg(errp, "Adreno CP aperture has incompatible SMMUv2 geometry");
        return;
    }
    s->context_base = mmio_size / 2;
    s->num_context_banks = cb_count;
    s->context_bank = UINT32_MAX;
    memory_region_init(&s->cp_window, OBJECT(s), "adreno-cp-smmu",
                        CP_CONTEXT_SIZE);
    memory_region_init_alias(&s->cp_context, OBJECT(s), "adreno-cp-context",
                              sysbus_mmio_get_region(SYS_BUS_DEVICE(s->smmu), 0),
                              0, CP_CONTEXT_SIZE);
    memory_region_set_enabled(&s->cp_context, false);
    memory_region_add_subregion(&s->cp_window, 0, &s->cp_context);
    address_space_init(&s->cp_as, &s->cp_window, "adreno-cp-smmu");
}

static void adreno_smmu_unrealize(DeviceState *dev)
{
    address_space_destroy(&QCOM_ADRENO_SMMU(dev)->cp_as);
}

static const Property adreno_smmu_props[] = {
    DEFINE_PROP_LINK("smmu", QcomAdrenoSMMUState, smmu,
                     TYPE_ARM_SMMUV2, DeviceState *),
};

static void adreno_smmu_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);
    ResettableClass *rc = RESETTABLE_CLASS(oc);
    SmcccProviderClass *sc = SMCCC_PROVIDER_CLASS(oc);

    dc->realize = adreno_smmu_realize;
    dc->unrealize = adreno_smmu_unrealize;
    dc->vmsd = &vmstate_adreno_smmu;
    dc->user_creatable = false;
    device_class_set_props(dc, adreno_smmu_props);
    rc->phases.hold = adreno_smmu_reset_hold;
    sc->call = adreno_smmu_call;
    object_class_property_add(oc, "context-bank", "uint32",
                              adreno_smmu_get_context, NULL, NULL, NULL);
}

static const TypeInfo adreno_smmu_info = {
    .name = TYPE_QCOM_ADRENO_SMMU,
    .parent = TYPE_DEVICE,
    .instance_size = sizeof(QcomAdrenoSMMUState),
    .class_init = adreno_smmu_class_init,
    .interfaces = (InterfaceInfo[]) {
        { TYPE_SMCCC_PROVIDER },
        { }
    },
};

static void adreno_smmu_register_types(void)
{
    type_register_static(&adreno_smmu_info);
}

type_init(adreno_smmu_register_types)
