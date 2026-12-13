/*
 * Stateless Venus SCM request boundary.
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#ifndef HW_ARM_QCOM_VENUS_SCM_H
#define HW_ARM_QCOM_VENUS_SCM_H

#include <stdbool.h>
#include <stdint.h>

typedef enum QcomVenusScmDecode {
    QCOM_VENUS_SCM_UNHANDLED,
    QCOM_VENUS_SCM_INVALID_ARGUMENTS,
    QCOM_VENUS_SCM_DECODED,
} QcomVenusScmDecode;

typedef enum QcomVenusScmRequestKind {
    QCOM_VENUS_SCM_REQUEST_NONE,
    QCOM_VENUS_SCM_INIT_IMAGE,
    QCOM_VENUS_SCM_MEM_SETUP,
    QCOM_VENUS_SCM_AUTH_AND_RESET,
    QCOM_VENUS_SCM_SHUTDOWN,
    QCOM_VENUS_SCM_REMOTE_STATE,
} QcomVenusScmRequestKind;

/*
 * Classify only the fixed ARM64, ordinary SiP calls made by the Venus driver.
 * args points to eight input registers and is never modified. kind is required
 * and points to a separate writable enum object: every UNHANDLED or INVALID
 * result sets it to REQUEST_NONE; only DECODED sets a request kind.
 *
 * DECODED means that the call identity, service ownership and arginfo match.
 * It does not validate metadata, addresses, ranges, firmware or authentication.
 * In particular, INIT_IMAGE has no metadata length in this register ABI.
 * No address or request is retained after this function returns.
 */
QcomVenusScmDecode qcom_venus_scm_decode(
    const uint64_t args[8], bool aarch64, QcomVenusScmRequestKind *kind);

/*
 * A refusal-only adapter to the existing SMCCC provider register convention.
 * UNHANDLED returns false with all eight registers unchanged. A recognized
 * request with invalid arginfo returns SCM -2; a decoded request returns SCM
 * -4 because this component has no service backend. Both return true, zero
 * x1..x3 and preserve x4..x7. Neither path can emit a successful SCM reply.
 *
 * This helper neither instantiates devices nor registers a QOM service.
 * A board may explicitly select its refusal-only route.
 * It performs no memory access, DMA, firmware loading or hardware transition.
 */
bool qcom_venus_scm_reject(uint64_t args[8], bool aarch64);

#endif /* HW_ARM_QCOM_VENUS_SCM_H */
