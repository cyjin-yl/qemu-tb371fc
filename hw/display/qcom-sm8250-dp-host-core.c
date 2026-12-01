/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * SM8250 DP host control reference, sourced from Linux v6.12.114
 * dp_catalog.c, dp_catalog.h, dp_ctrl.c and dp_reg.h.
 * See tb371fc/docs/dp-host-reference.md for finite policies and limits.
 */
#include "hw/display/qcom-sm8250-dp-host-core.h"
#include <stdio.h>
#include <string.h>

static int refuse(QcomDpHostCore *s, const char *why)
{
    snprintf(s->error, sizeof(s->error), "%s", why);
    return -1;
}

void qcom_dp_host_core_reset(QcomDpHostCore *s)
{
    /* Reference device-reset defaults; not a measured silicon POR image. */
    memset(s, 0, sizeof(*s));
}

bool qcom_dp_host_core_irq(const QcomDpHostCore *s)
{
    /* Retained pending is suppressed while controller reset is asserted.
     * HPD has its own low-four-bit mask, not an invented AHB bit-2 gate. */
    return !(s->sw_reset & 1) &&
           ((s->irq_pending[0] & (s->irq_enable[0] >> 2)) ||
            (s->irq_pending[1] & (s->irq_enable[1] >> 2)) ||
            (s->hpd_pending & s->hpd_mask));
}

int qcom_dp_host_core_read(QcomDpHostCore *s, uint32_t offset,
                          uint32_t *value)
{
    *value = 0;
    switch (offset) {
    case DPH_SW_RESET:       *value = s->sw_reset; break;
    case DPH_INTR_STATUS1:   *value = s->irq_pending[0] | s->irq_enable[0]; break;
    case DPH_INTR_STATUS2:   *value = s->irq_pending[1] | s->irq_enable[1]; break;
    case DPH_HPD_CTRL:       *value = s->hpd_control; break;
    case DPH_HPD_STATUS:     *value = s->hpd_pending | s->hpd_state; break;
    case DPH_HPD_ACK:        break; /* action bits have no stored readback */
    case DPH_HPD_MASK:       *value = s->hpd_mask; break;
    case DPH_HPD_REFTIMER:   *value = s->hpd_reftimer; break;
    case DPH_AUX_CTRL:       *value = s->aux_control; break;
    case DPH_TIMEOUT_COUNT:  *value = s->timeout_count; break;
    case DPH_AUX_LIMITS:     *value = s->aux_limits; break;
    default:
        return refuse(s, "register read outside finite host-control profile");
    }
    s->accepted_reads++;
    return 0;
}

static int write_irq(QcomDpHostCore *s, unsigned bank, uint32_t value)
{
    uint32_t statuses = bank ? QCOM_DP_HOST_IRQ2_STATUS :
                               QCOM_DP_HOST_IRQ1_STATUS;
    uint32_t enables = statuses << 2;
    uint32_t allowed = statuses | (statuses << 1) | enables;

    /* STATUS1 bit0 is the documented HPD status, not part of the AUX mask.
     * In this no-peer profile it reads zero; an RMW may carry this RO bit. */
    if (!bank) {
        allowed |= 1;
    }
    if (value & ~allowed) {
        return refuse(s, "unsupported interrupt register bits");
    }
    s->irq_pending[bank] &= ~((value >> 1) & statuses);
    s->irq_enable[bank] = value & enables;
    return 0;
}

int qcom_dp_host_core_write(QcomDpHostCore *s, uint32_t offset,
                           uint32_t value)
{
    if (offset == DPH_AUX_TRANS_CTRL) {
        if (value & (1u << 9)) {
            s->aux_go_attempts++;
        }
        return refuse(s, "AUX transfer unsupported: no transport or peer");
    }
    if ((s->sw_reset & 1) && offset != DPH_SW_RESET) {
        return refuse(s, "controller reset held");
    }
    switch (offset) {
    case DPH_SW_RESET:
        if (value & ~1u) {
            return refuse(s, "unsupported controller reset bits");
        }
        if (value & 1) {
            s->software_resets += !(s->sw_reset & 1);
            s->hpd_pending = 0;
        }
        /* Do not reset the bank. Linux explicitly rewrites the IRQ masks.
         * Other IRQ pending and all modeled configuration are retained as
         * a finite reference policy; no hardware POR claim is made. */
        s->sw_reset = value;
        break;
    case DPH_INTR_STATUS1:
    case DPH_INTR_STATUS2:
        if (write_irq(s, offset == DPH_INTR_STATUS2, value)) {
            return -1;
        }
        break;
    case DPH_HPD_CTRL:
        if (value & ~1u) {
            return refuse(s, "unsupported HPD control bits");
        }
        s->hpd_control = value;
        break;
    case DPH_HPD_STATUS:
        return refuse(s, "HPD status is read-only");
    case DPH_HPD_ACK:
        if (value & ~QCOM_DP_HOST_HPD_PENDING) {
            return refuse(s, "unsupported HPD acknowledge bits");
        }
        s->hpd_pending &= ~value;
        break;
    case DPH_HPD_MASK:
        if (value & ~QCOM_DP_HOST_HPD_PENDING) {
            return refuse(s, "unsupported HPD interrupt mask bits");
        }
        s->hpd_mask = value;
        break;
    case DPH_HPD_REFTIMER:
        if (value & ~QCOM_DP_HOST_HPD_REFTIMER_ENABLE) {
            return refuse(s, "HPD period/other reftimer bits unsupported");
        }
        s->hpd_reftimer = value;
        break;
    case DPH_AUX_CTRL:
        if (value & ~3u) {
            return refuse(s, "unsupported AUX control bits");
        }
        if (value & 2) {
            s->aux_resets += !(s->aux_control & 2);
            s->hpd_pending = 0;
        }
        /* The source documents HPD pending clear. Retaining every other
         * modeled field on AUX_RESET is this profile's explicit policy. */
        s->aux_control = value;
        break;
    case DPH_TIMEOUT_COUNT:
    case DPH_AUX_LIMITS:
        if (value > 0xffffu) {
            return refuse(s, "AUX configuration outside 16-bit reference subset");
        }
        if (offset == DPH_TIMEOUT_COUNT) {
            s->timeout_count = value;
        } else {
            s->aux_limits = value;
        }
        break;
    default:
        return refuse(s, "register write outside finite host-control profile");
    }
    s->accepted_writes++;
    return 0;
}
