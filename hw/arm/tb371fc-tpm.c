/*
 * SPDX-License-Identifier: GPL-2.0-or-later
 * TB371FC reference TPM. The board owns the single libtpms instance.
 */
#include "qemu/osdep.h"
#include <libtpms/tpm_library.h>
#include <libtpms/tpm_error.h>
#include "qemu/error-report.h"
#include "qemu/module.h"
#include "hw/acpi/tpm.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/sysbus.h"
#include "migration/vmstate.h"
#include "system/device_tree.h"
#include "system/tpm_backend.h"
#include "tb371fc-tpm.h"

/* Reference assignments below the paravirtual ECAM and INTx range. */
#define TB371FC_TPM_BASE 0x6b000000
#define TPM_SPI 891
#define TPM_NODE "/soc/tpm@6b000000"
#define TYPE_TB371FC_TPM "tb371fc-tpm-backend"
OBJECT_DECLARE_SIMPLE_TYPE(TB371FCTpm, TB371FC_TPM)

struct TB371FCTpm {
    TPMBackend parent_obj;
    GHashTable *nvram;
    uint8_t locality;
    bool running;
    uint8_t *response;
    uint32_t capacity;
    uint32_t permanent_len, volatile_len;
    uint8_t *permanent, *vol;
};

/* libtpms callbacks have no opaque argument. Only one TPM is permitted. */
static TB371FCTpm *instance;

static TPM_RESULT nv_init(void)
{
    if (!instance->nvram) {
        instance->nvram = g_hash_table_new_full(g_str_hash, g_str_equal,
                                                g_free, (GDestroyNotify)g_bytes_unref);
    }
    return TPM_SUCCESS;
}

static TPM_RESULT nv_load(unsigned char **data, uint32_t *len,
                          uint32_t number, const char *name)
{
    GBytes *bytes = g_hash_table_lookup(instance->nvram, name);

    if (!bytes) {
        return TPM_RETRY;
    }
    *len = g_bytes_get_size(bytes);
    *data = g_memdup2(g_bytes_get_data(bytes, NULL), *len);
    return TPM_SUCCESS;
}

static TPM_RESULT nv_store(const unsigned char *data, uint32_t len,
                           uint32_t number, const char *name)
{
    g_hash_table_replace(instance->nvram, g_strdup(name), g_bytes_new(data, len));
    return TPM_SUCCESS;
}

static TPM_RESULT nv_delete(uint32_t number, const char *name, TPM_BOOL required)
{
    return g_hash_table_remove(instance->nvram, name) || !required ?
           TPM_SUCCESS : TPM_FAIL;
}

static TPM_RESULT get_locality(TPM_MODIFIER_INDICATOR *locality, uint32_t number)
{
    *locality = instance->locality;
    return TPM_SUCCESS;
}

static int tpm_start(TPMBackend *be, size_t size)
{
    TB371FCTpm *s = TB371FC_TPM(be);

    /* TIS has already drained the worker before starting or resetting. */
    if (s->running) {
        TPMLIB_Terminate();
    }
    s->running = TPMLIB_SetBufferSize(size, NULL, NULL) == size &&
                 TPMLIB_MainInit() == TPM_SUCCESS;
    if (!s->running) {
        error_report("tb371fc: libtpms TPM 2.0 initialization failed");
        return -1;
    }
    return 0;
}

static void tpm_request(TPMBackend *be, TPMBackendCmd *cmd, Error **errp)
{
    TB371FCTpm *s = TB371FC_TPM(be);
    uint32_t len = 0;

    s->locality = cmd->locty;
    /* libtpms may realloc its output. TIS aliases input and output. */
    if (TPMLIB_Process(&s->response, &len, &s->capacity,
                       (unsigned char *)cmd->in, cmd->in_len) != TPM_SUCCESS ||
        len < 10 || len > cmd->out_len) {
        /* TIS would otherwise make the request bytes available as a reply. */
        error_report("tb371fc: libtpms failed to produce a TPM response");
        exit(EXIT_FAILURE);
    }
    memcpy(cmd->out, s->response, len);
}

static void tpm_cancel(TPMBackend *be)
{
    if (TPMLIB_CancelCommand() != TPM_SUCCESS) {
        error_report("tb371fc: libtpms command cancellation failed");
    }
}

static TPMVersion tpm_version(TPMBackend *be)
{
    return TPM_VERSION_2_0;
}

static size_t tpm_buffer_size(TPMBackend *be)
{
    return TPMLIB_SetBufferSize(0, NULL, NULL);
}

static TpmTypeOptions *tpm_options(TPMBackend *be)
{
    TpmTypeOptions *opts = g_new0(TpmTypeOptions, 1);

    opts->type = TPM_TYPE_LIBTPMS;
    return opts;
}

static bool valid_sizes(void *opaque, int version)
{
    TB371FCTpm *s = opaque;

    /* Bound both incoming allocations before reading the blobs. */
    return s->permanent_len && s->permanent_len <= MiB &&
           s->volatile_len && s->volatile_len <= MiB;
}

static void free_state(void *opaque)
{
    TB371FCTpm *s = opaque;

    g_clear_pointer(&s->permanent, g_free);
    g_clear_pointer(&s->vol, g_free);
}

static int save_state(void *opaque)
{
    TB371FCTpm *s = opaque;

    tpm_backend_finish_sync(TPM_BACKEND(s));
    if (TPMLIB_GetState(TPMLIB_STATE_PERMANENT, &s->permanent,
                        &s->permanent_len) ||
        TPMLIB_GetState(TPMLIB_STATE_VOLATILE, &s->vol, &s->volatile_len) ||
        !valid_sizes(s, 1)) {
        free_state(s);
        return -EIO;
    }
    return 0;
}

static int load_state(void *opaque, int version)
{
    TB371FCTpm *s = opaque;

    TPMLIB_Terminate();
    g_hash_table_remove_all(s->nvram);
    /* libtpms requires permanent state first. TPM 2 has no save-state blob. */
    s->running = !TPMLIB_SetState(TPMLIB_STATE_PERMANENT, s->permanent,
                                  s->permanent_len) &&
                 !TPMLIB_SetState(TPMLIB_STATE_VOLATILE, s->vol,
                                  s->volatile_len) && !TPMLIB_MainInit();
    free_state(s);
    return s->running ? 0 : -EINVAL;
}

static const VMStateDescription vmstate_tpm = {
    .name = "tb371fc/libtpms",
    .version_id = 1,
    .minimum_version_id = 1,
    .pre_save = save_state,
    .post_save = free_state,
    .post_load = load_state,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32(permanent_len, TB371FCTpm),
        VMSTATE_UINT32(volatile_len, TB371FCTpm),
        VMSTATE_VALIDATE("TPM state sizes", valid_sizes),
        VMSTATE_VBUFFER_ALLOC_UINT32(permanent, TB371FCTpm, 1, NULL,
                                     permanent_len),
        VMSTATE_VBUFFER_ALLOC_UINT32(vol, TB371FCTpm, 1, NULL, volatile_len),
        VMSTATE_END_OF_LIST()
    },
};

static void tpm_finalize(Object *obj)
{
    TB371FCTpm *s = TB371FC_TPM(obj);

    if (s->running) {
        TPMLIB_Terminate();
    }
    g_clear_pointer(&s->nvram, g_hash_table_unref);
    free_state(s);
    g_free(s->response);
    instance = NULL;
}

static void tpm_class_init(ObjectClass *klass, const void *data)
{
    TPMBackendClass *bc = TPM_BACKEND_CLASS(klass);

    bc->type = TPM_TYPE_LIBTPMS;
    bc->startup_tpm = tpm_start;
    bc->handle_request = tpm_request;
    bc->cancel_cmd = tpm_cancel;
    bc->get_tpm_version = tpm_version;
    bc->get_buffer_size = tpm_buffer_size;
    bc->get_tpm_options = tpm_options;
}

static const TypeInfo tpm_type = {
    .name = TYPE_TB371FC_TPM,
    .parent = TYPE_TPM_BACKEND,
    .instance_size = sizeof(TB371FCTpm),
    .instance_finalize = tpm_finalize,
    .class_init = tpm_class_init,
};

static void register_tpm_type(void)
{
    type_register_static(&tpm_type);
}
type_init(register_tpm_type)

void tb371fc_tpm_create(Object *machine, DeviceState *gic)
{
    struct libtpms_callbacks cb = {
        .sizeOfStruct = sizeof(cb),
        .tpm_nvram_init = nv_init,
        .tpm_nvram_loaddata = nv_load,
        .tpm_nvram_storedata = nv_store,
        .tpm_nvram_deletename = nv_delete,
        .tpm_io_getlocality = get_locality,
    };
    DeviceState *dev = qdev_new(TYPE_TPM_TIS_SYSBUS);
    SysBusDevice *bus = SYS_BUS_DEVICE(dev);

    instance = TB371FC_TPM(object_new(TYPE_TB371FC_TPM));
    tpm_register_backend(TPM_BACKEND(instance), "tpm0", &error_fatal);
    if (TPMLIB_ChooseTPMVersion(TPMLIB_TPM_VERSION_2) ||
        TPMLIB_RegisterCallbacks(&cb)) {
        error_report("tb371fc: libtpms TPM 2.0 support required");
        exit(EXIT_FAILURE);
    }
    object_property_add_child(machine, "tpm", OBJECT(dev));
    qdev_prop_set_string(dev, "tpmdev", "tpm0");
    qdev_prop_set_bit(dev, "ppi", false);
    qdev_prop_set_uint32(dev, "irq", TPM_SPI + 32);
    sysbus_realize_and_unref(bus, &error_fatal);
    sysbus_mmio_map(bus, 0, TB371FC_TPM_BASE);
    sysbus_connect_irq(bus, 0, qdev_get_gpio_in(gic, TPM_SPI));
    vmstate_register(NULL, 0, &vmstate_tpm, instance);
}

void tb371fc_tpm_fdt(void *fdt)
{
    AcpiTable ssdt = { .sig = "SSDT", .rev = 2, .oem_id = "LENOVO",
                       .oem_table_id = "TB37TPM0" };
    AcpiTable tpm2 = { .sig = "TPM2", .rev = 4, .oem_id = "LENOVO",
                       .oem_table_id = "TB37TPM2" };
    uint32_t irq = TPM_SPI + 32;
    Aml *table = init_aml_allocator();
    Aml *scope = aml_scope("\\_SB");
    Aml *dev = aml_device("TPM0");
    Aml *crs = aml_resource_template();

    qemu_fdt_add_subnode(fdt, TPM_NODE);
    qemu_fdt_setprop_string(fdt, TPM_NODE, "compatible", "tcg,tpm-tis-mmio");
    qemu_fdt_setprop_sized_cells(fdt, TPM_NODE, "reg",
                                 2, TB371FC_TPM_BASE, 2, TPM_TIS_ADDR_SIZE);
    qemu_fdt_setprop_cells(fdt, TPM_NODE, "interrupts", 0, TPM_SPI, 4);

    /* Windows firmware consumes the generated FDT before removing it. */
    acpi_table_begin(&ssdt, table->buf);
    aml_append(dev, aml_name_decl("_HID", aml_string("MSFT0101")));
    aml_append(dev, aml_name_decl("_UID", aml_int(1)));
    aml_append(crs, aml_memory32_fixed(TB371FC_TPM_BASE, TPM_TIS_ADDR_SIZE,
                                       AML_READ_WRITE));
    aml_append(crs, aml_interrupt(AML_CONSUMER, AML_LEVEL, AML_ACTIVE_HIGH,
                                  AML_EXCLUSIVE, &irq, 1));
    aml_append(dev, aml_name_decl("_CRS", crs));
    aml_append(scope, dev);
    aml_append(table, scope);
    acpi_table_end(NULL, &ssdt);
    qemu_fdt_setprop(fdt, TPM_NODE, "qemu,acpi-ssdt", table->buf->data,
                     table->buf->len);

    /* TCG ACPI rev 4, FIFO. No firmware log area or linker relocations. */
    g_array_set_size(table->buf, 0);
    acpi_table_begin(&tpm2, table->buf);
    build_append_int_noprefix(table->buf, TPM2_ACPI_CLASS_CLIENT, 2);
    build_append_int_noprefix(table->buf, 0, 2);
    build_append_int_noprefix(table->buf, 0, 8);
    build_append_int_noprefix(table->buf, TPM2_START_METHOD_MMIO, 4);
    build_append_int_noprefix(table->buf, 0, 8);
    build_append_int_noprefix(table->buf, 0, 4);
    acpi_table_end(NULL, &tpm2);
    qemu_fdt_setprop(fdt, TPM_NODE, "qemu,acpi-tpm2", table->buf->data,
                     table->buf->len);
    free_aml_allocator();
}
