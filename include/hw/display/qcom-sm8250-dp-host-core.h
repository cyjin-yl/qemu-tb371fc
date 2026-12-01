/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef HW_DISPLAY_QCOM_SM8250_DP_HOST_CORE_H
#define HW_DISPLAY_QCOM_SM8250_DP_HOST_CORE_H

#include <stdbool.h>
#include <stdint.h>

#define QCOM_DP_HOST_WINDOW_SIZE 0x200u
#define QCOM_DP_HOST_IRQ1_STATUS 0x09249248u
#define QCOM_DP_HOST_IRQ2_STATUS 0x00000249u
#define QCOM_DP_HOST_IRQ1_ENABLE (QCOM_DP_HOST_IRQ1_STATUS << 2)
#define QCOM_DP_HOST_IRQ2_ENABLE (QCOM_DP_HOST_IRQ2_STATUS << 2)
#define QCOM_DP_HOST_HPD_PENDING 0x0fu
#define QCOM_DP_HOST_HPD_STATE 0xe0000000u
#define QCOM_DP_HOST_HPD_REFTIMER_ENABLE (1u << 16)

enum QcomDpHostRegister {
    DPH_SW_RESET = 0x010,
    DPH_INTR_STATUS1 = 0x020,
    DPH_INTR_STATUS2 = 0x024,
    DPH_HPD_CTRL = 0x200,
    DPH_HPD_STATUS = 0x204,
    DPH_HPD_ACK = 0x208,
    DPH_HPD_MASK = 0x20c,
    DPH_HPD_REFTIMER = 0x218,
    DPH_AUX_CTRL = 0x230,
    DPH_AUX_DATA = 0x234,
    DPH_AUX_TRANS_CTRL = 0x238,
    DPH_TIMEOUT_COUNT = 0x23c,
    DPH_AUX_LIMITS = 0x240,
};

typedef struct QcomDpHostCore {
    uint32_t sw_reset;
    uint32_t irq_pending[2], irq_enable[2];
    uint32_t hpd_control, hpd_pending, hpd_state, hpd_mask, hpd_reftimer;
    uint32_t aux_control, timeout_count, aux_limits;
    uint64_t accepted_reads, accepted_writes;
    uint64_t software_resets, aux_resets, aux_go_attempts;
    char error[160];
} QcomDpHostCore;

/*
 * This core has no event producer, sink, AUX transport, or PHY. Production
 * never raises pending/state fields; direct core fixtures can seed them to
 * verify ACK/mask handling without creating a guest-visible success source.
 */
void qcom_dp_host_core_reset(QcomDpHostCore *s);
int qcom_dp_host_core_read(QcomDpHostCore *s, uint32_t offset,
                          uint32_t *value);
int qcom_dp_host_core_write(QcomDpHostCore *s, uint32_t offset,
                           uint32_t value);
bool qcom_dp_host_core_irq(const QcomDpHostCore *s);

#endif
