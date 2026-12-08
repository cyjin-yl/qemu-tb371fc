/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Dual-DSI Tianma NT36532 synthetic-reference panel QOM adapter for TB371FC.
 * Attaches to SM8250 DSI0 (bank 0) and DSI1 (bank 1) hosts and TLMM GPIO 69
 * active-low reset when -machine tb371fc,nt36532-panel-reference=on is set.
 */
#include "qemu/osdep.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/resettable.h"
#include "hw/core/sysbus.h"
#include "hw/display/qcom-dsi-panel-nt36532.h"
#include "hw/display/qcom-sm8250-dsi-host.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "qemu/module.h"

OBJECT_DECLARE_SIMPLE_TYPE(QcomDsiPanelNt36532State, QCOM_DSI_PANEL_NT36532)

struct QcomDsiPanelNt36532State {
    SysBusDevice parent_obj;
    QcomNt36532PanelCore core;
    qemu_irq te_irq;
    bool rst_out;
    bool rst_oe;
};

static void nt36532_sync_reset_pin(QcomDsiPanelNt36532State *s)
{
    /* Active-low reset on TLMM GPIO 69: asserted when driven output LOW. */
    bool asserted = s->rst_oe && !s->rst_out;
    qcom_nt36532_panel_set_hw_reset(&s->core, asserted);
}

static void nt36532_reset_pin(void *opaque, int n, int level)
{
    QcomDsiPanelNt36532State *s = opaque;

    if (n == 0) {
        s->rst_out = !!level;
    } else if (n == 1) {
        s->rst_oe = !!level;
    }
    nt36532_sync_reset_pin(s);
}

static size_t nt36532_packet_tx(void *opaque, unsigned bank,
                                const uint8_t *staged, size_t staged_len,
                                bool bta_requested, uint8_t response_out[16])
{
    QcomDsiPanelNt36532State *s = opaque;
    return qcom_nt36532_panel_handle_tx(&s->core, bank, staged, staged_len,
                                        bta_requested, response_out);
}

static const QcomDsiHostPanelOps nt36532_panel_ops = {
    .packet_tx = nt36532_packet_tx,
};

const QcomDsiHostPanelOps *qcom_nt36532_panel_host_ops(void)
{
    return &nt36532_panel_ops;
}

static void nt36532_reset_hold(Object *obj, ResetType type)
{
    QcomDsiPanelNt36532State *s = QCOM_DSI_PANEL_NT36532(obj);

    (void)type;
    s->rst_out = false;
    s->rst_oe = false;
    s->core.reset_asserted = false;
    qcom_nt36532_panel_reset(&s->core);
    qemu_set_irq(s->te_irq, 0);
}

enum {
    P_PROFILE,
    P_ACTIVE_PAGE,
    P_REFRESH_B3,
    P_DSC_C0,
    P_PPS_VERSION,
    P_PPS_BPC,
    P_PPS_BPP_X16,
    P_PPS_PIC_W,
    P_PPS_PIC_H,
    P_PPS_SLICE_W,
    P_PPS_SLICE_H,
    P_PPS_CHUNK,
    P_LINK0_PKTS,
    P_LINK1_PKTS,
    P_PPS_UPDATES,
    P_BTA_RESPONSES,
    P_SW_RESETS,
    P_HW_RESETS,
};

enum {
    B_RESET_ASSERTED,
    B_SLEEP_OUT,
    B_DISPLAY_ON,
    B_TE_ENABLED,
    B_DSC_ENABLED,
    B_PPS_RECEIVED,
    B_PPS_TIANMA_VALID,
    B_HIGH_REFRESH_144,
    B_DUAL_LINK_SYNCED,
    B_TRUE,
    B_FALSE,
};

static void nt36532_get_uint(Object *obj, Visitor *v, const char *name,
                             void *opaque, Error **errp)
{
    QcomDsiPanelNt36532State *s = QCOM_DSI_PANEL_NT36532(obj);
    const QcomNt36532PanelCore *c = &s->core;
    uint64_t val;

    switch ((uintptr_t)opaque) {
    case P_PROFILE: val = NT36532_PANEL_PROFILE_ID; break;
    case P_ACTIVE_PAGE: val = c->active_page; break;
    case P_REFRESH_B3: val = c->refresh_reg_b3; break;
    case P_DSC_C0: val = c->dsc_reg_c0; break;
    case P_PPS_VERSION: val = c->pps_version; break;
    case P_PPS_BPC: val = c->pps_bpc; break;
    case P_PPS_BPP_X16: val = c->pps_bpp_x16; break;
    case P_PPS_PIC_W: val = c->pps_pic_width; break;
    case P_PPS_PIC_H: val = c->pps_pic_height; break;
    case P_PPS_SLICE_W: val = c->pps_slice_width; break;
    case P_PPS_SLICE_H: val = c->pps_slice_height; break;
    case P_PPS_CHUNK: val = c->pps_chunk_size; break;
    case P_LINK0_PKTS: val = c->link_packets[0]; break;
    case P_LINK1_PKTS: val = c->link_packets[1]; break;
    case P_PPS_UPDATES: val = c->pps_updates; break;
    case P_BTA_RESPONSES: val = c->bta_responses; break;
    case P_SW_RESETS: val = c->sw_resets; break;
    case P_HW_RESETS: val = c->hw_resets; break;
    default: g_assert_not_reached();
    }
    visit_type_uint64(v, name, &val, errp);
}

static void nt36532_get_bool(Object *obj, Visitor *v, const char *name,
                             void *opaque, Error **errp)
{
    QcomDsiPanelNt36532State *s = QCOM_DSI_PANEL_NT36532(obj);
    const QcomNt36532PanelCore *c = &s->core;
    bool val;

    switch ((uintptr_t)opaque) {
    case B_RESET_ASSERTED: val = c->reset_asserted; break;
    case B_SLEEP_OUT: val = c->sleep_out; break;
    case B_DISPLAY_ON: val = c->display_on; break;
    case B_TE_ENABLED: val = c->te_enabled; break;
    case B_DSC_ENABLED: val = c->dsc_enabled; break;
    case B_PPS_RECEIVED: val = c->pps_received; break;
    case B_PPS_TIANMA_VALID: val = c->pps_tianma_valid; break;
    case B_HIGH_REFRESH_144: val = c->refresh_reg_b3 == NT36532_REFRESH_144HZ; break;
    case B_DUAL_LINK_SYNCED:
        val = c->link_packets[0] > 0 && c->link_packets[1] > 0 &&
              c->link_pps_received[0] && c->link_pps_received[1];
        break;
    case B_TRUE: val = true; break;
    case B_FALSE: val = false; break;
    default: g_assert_not_reached();
    }
    visit_type_bool(v, name, &val, errp);
}

static char *nt36532_get_variant(Object *obj, Error **errp)
{
    return g_strdup("tianma-nt36532-synthetic");
}

static void nt36532_init(Object *obj)
{
    static const struct { const char *name; unsigned id; } ints[] = {
        { "reference-identity", P_PROFILE },
        { "active-page", P_ACTIVE_PAGE },
        { "refresh-reg-b3", P_REFRESH_B3 },
        { "dsc-reg-c0", P_DSC_C0 },
        { "pps-version", P_PPS_VERSION },
        { "pps-bpc", P_PPS_BPC },
        { "pps-bpp-x16", P_PPS_BPP_X16 },
        { "pps-pic-width", P_PPS_PIC_W },
        { "pps-pic-height", P_PPS_PIC_H },
        { "pps-slice-width", P_PPS_SLICE_W },
        { "pps-slice-height", P_PPS_SLICE_H },
        { "pps-chunk-size", P_PPS_CHUNK },
        { "link0-packets", P_LINK0_PKTS },
        { "link1-packets", P_LINK1_PKTS },
        { "pps-updates", P_PPS_UPDATES },
        { "bta-responses", P_BTA_RESPONSES },
        { "software-resets", P_SW_RESETS },
        { "hardware-resets", P_HW_RESETS },
    };
    static const struct { const char *name; unsigned id; } bools[] = {
        { "reset-asserted", B_RESET_ASSERTED },
        { "sleep-out", B_SLEEP_OUT },
        { "display-on", B_DISPLAY_ON },
        { "te-enabled", B_TE_ENABLED },
        { "dsc-enabled", B_DSC_ENABLED },
        { "pps-received", B_PPS_RECEIVED },
        { "pps-tianma-valid", B_PPS_TIANMA_VALID },
        { "high-refresh-144hz", B_HIGH_REFRESH_144 },
        { "dual-link-synced", B_DUAL_LINK_SYNCED },
        { "synthetic-reference-only", B_TRUE },
        { "physical-otp-captured", B_FALSE },
        { "optical-output-modeled", B_FALSE },
    };
    QcomDsiPanelNt36532State *s = QCOM_DSI_PANEL_NT36532(obj);

    qcom_nt36532_panel_reset(&s->core);
    qdev_init_gpio_in_named(DEVICE(obj), nt36532_reset_pin, "reset-pin", 2);
    qdev_init_gpio_out_named(DEVICE(obj), &s->te_irq, "te", 1);
    object_property_add_str(obj, "panel-variant", nt36532_get_variant, NULL);
    for (unsigned i = 0; i < ARRAY_SIZE(ints); i++) {
        object_property_add(obj, ints[i].name, "uint64", nt36532_get_uint,
                            NULL, NULL, (void *)(uintptr_t)ints[i].id);
    }
    for (unsigned i = 0; i < ARRAY_SIZE(bools); i++) {
        object_property_add(obj, bools[i].name, "bool", nt36532_get_bool,
                            NULL, NULL, (void *)(uintptr_t)bools[i].id);
    }
}

static void nt36532_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);
    ResettableClass *rc = RESETTABLE_CLASS(klass);

    dc->user_creatable = false;
    dc->desc = "Tianma NT36532 dual-DSI DSC 1.1 synthetic-reference panel";
    rc->phases.hold = nt36532_reset_hold;
}

static const TypeInfo nt36532_type = {
    .name = TYPE_QCOM_DSI_PANEL_NT36532,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(QcomDsiPanelNt36532State),
    .instance_init = nt36532_init,
    .class_init = nt36532_class_init,
};

static void nt36532_register_types(void)
{
    type_register_static(&nt36532_type);
}
type_init(nt36532_register_types)
