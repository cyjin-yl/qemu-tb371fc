/*
 * Stateless Venus SCM request boundary.
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * Contract: gregkh/linux 85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e,
 * drivers/firmware/qcom/qcom_scm.c, qcom_scm.h and qcom_scm-smc.c;
 * drivers/media/platform/qcom/venus/firmware.c.
 * See tb371fc/docs/venus-scm-boundary.md for the source identities and limits.
 */
#include "qemu/osdep.h"
#include "hw/arm/qcom-venus-scm.h"

#define VENUS_PAS_ID                 UINT64_C(9)
#define VENUS_SCM_INIT_IMAGE         UINT64_C(0x42000201)
#define VENUS_SCM_MEM_SETUP          UINT64_C(0x42000202)
#define VENUS_SCM_AUTH_AND_RESET     UINT64_C(0x42000205)
#define VENUS_SCM_SHUTDOWN           UINT64_C(0x42000206)
#define VENUS_SCM_REMOTE_STATE       UINT64_C(0x4200010a)

QcomVenusScmDecode qcom_venus_scm_decode(
    const uint64_t args[8], bool aarch64, QcomVenusScmRequestKind *kind)
{
    QcomVenusScmRequestKind decoded;
    uint64_t arginfo;

    *kind = QCOM_VENUS_SCM_REQUEST_NONE;
    if (!aarch64) {
        return QCOM_VENUS_SCM_UNHANDLED;
    }

    switch (args[0]) {
    case VENUS_SCM_INIT_IMAGE:
        decoded = QCOM_VENUS_SCM_INIT_IMAGE;
        arginfo = UINT64_C(0x82); /* QCOM_SCM_ARGS(2, VAL, RW) */
        break;
    case VENUS_SCM_MEM_SETUP:
        decoded = QCOM_VENUS_SCM_MEM_SETUP;
        arginfo = 3;
        break;
    case VENUS_SCM_AUTH_AND_RESET:
        decoded = QCOM_VENUS_SCM_AUTH_AND_RESET;
        arginfo = 1;
        break;
    case VENUS_SCM_SHUTDOWN:
        decoded = QCOM_VENUS_SCM_SHUTDOWN;
        arginfo = 1;
        break;
    case VENUS_SCM_REMOTE_STATE:
        /* Venus uses a bool state and remote id 0, not PAS id 9. */
        if (args[3] != 0 || args[2] > 1) {
            return QCOM_VENUS_SCM_UNHANDLED;
        }
        decoded = QCOM_VENUS_SCM_REMOTE_STATE;
        arginfo = 2;
        break;
    default:
        return QCOM_VENUS_SCM_UNHANDLED;
    }

    if (decoded != QCOM_VENUS_SCM_REMOTE_STATE && args[2] != VENUS_PAS_ID) {
        return QCOM_VENUS_SCM_UNHANDLED;
    }
    if (args[1] != arginfo) {
        return QCOM_VENUS_SCM_INVALID_ARGUMENTS;
    }

    *kind = decoded;
    return QCOM_VENUS_SCM_DECODED;
}

bool qcom_venus_scm_reject(uint64_t args[8], bool aarch64)
{
    QcomVenusScmRequestKind kind;
    QcomVenusScmDecode result;
    int64_t status;

    result = qcom_venus_scm_decode(args, aarch64, &kind);
    if (result == QCOM_VENUS_SCM_UNHANDLED) {
        return false;
    }

    /*
     * x0 is SCM transport status, not a Linux errno or the service result.
     * No backend is present: even a decoded call must return an error.
     */
    status = result == QCOM_VENUS_SCM_INVALID_ARGUMENTS ? -2 : -4;
    args[0] = (uint64_t)status;
    args[1] = 0;
    args[2] = 0;
    args[3] = 0;
    return true;
}
