/*
 * Venus SCM request boundary unit tests.
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * The literal requests below are authored from the fixed Linux SCM wrappers.
 * They are not captured firmware requests and grant no runtime qualification.
 */
#include "qemu/osdep.h"
#include "hw/arm/qcom-venus-scm.h"

typedef struct KnownRequest {
    uint64_t regs[8];
    QcomVenusScmRequestKind kind;
} KnownRequest;

/*
 * Keep the wire literals independent of the implementation's private macros.
 * Unused registers carry sentinels: arginfo, not their value, defines the args.
 */
static const KnownRequest known[] = {
    {
        { UINT64_C(0x42000201), UINT64_C(0x82), 9,
          UINT64_C(0x12345000), UINT64_C(0x4444444455555555),
          UINT64_C(0x5555555566666666), UINT64_C(0x6666666677777777),
          UINT64_C(0x7777777788888888) },
        QCOM_VENUS_SCM_INIT_IMAGE,
    },
    {
        { UINT64_C(0x42000202), 3, 9, UINT64_C(0x86e00000),
          UINT64_C(0x00500000), UINT64_C(0x5555555566666666),
          UINT64_C(0x6666666677777777), UINT64_C(0x7777777788888888) },
        QCOM_VENUS_SCM_MEM_SETUP,
    },
    {
        { UINT64_C(0x42000205), 1, 9, UINT64_C(0x3333333344444444),
          UINT64_C(0x4444444455555555), UINT64_C(0x5555555566666666),
          UINT64_C(0x6666666677777777), UINT64_C(0x7777777788888888) },
        QCOM_VENUS_SCM_AUTH_AND_RESET,
    },
    {
        { UINT64_C(0x42000206), 1, 9, UINT64_C(0x3333333344444444),
          UINT64_C(0x4444444455555555), UINT64_C(0x5555555566666666),
          UINT64_C(0x6666666677777777), UINT64_C(0x7777777788888888) },
        QCOM_VENUS_SCM_SHUTDOWN,
    },
    {
        { UINT64_C(0x4200010a), 2, 0, 0,
          UINT64_C(0x4444444455555555), UINT64_C(0x5555555566666666),
          UINT64_C(0x6666666677777777), UINT64_C(0x7777777788888888) },
        QCOM_VENUS_SCM_REMOTE_STATE,
    },
    {
        { UINT64_C(0x4200010a), 2, 1, 0,
          UINT64_C(0x4444444455555555), UINT64_C(0x5555555566666666),
          UINT64_C(0x6666666677777777), UINT64_C(0x7777777788888888) },
        QCOM_VENUS_SCM_REMOTE_STATE,
    },
};

static void expect_decode(const uint64_t input[8], bool aarch64,
                          QcomVenusScmDecode result,
                          QcomVenusScmRequestKind expected_kind)
{
    uint64_t regs[8];
    uint64_t before[8];
    QcomVenusScmRequestKind kind = QCOM_VENUS_SCM_AUTH_AND_RESET;

    memcpy(regs, input, sizeof(regs));
    memcpy(before, regs, sizeof(before));
    g_assert_cmpint(qcom_venus_scm_decode(regs, aarch64, &kind), ==, result);
    g_assert_cmpint(kind, ==, expected_kind);
    g_assert_cmpmem(regs, sizeof(regs), before, sizeof(before));
}

static void expect_reply(const uint64_t input[8], bool aarch64,
                         bool handled, int64_t status)
{
    uint64_t regs[8];
    uint64_t before[8];

    memcpy(regs, input, sizeof(regs));
    memcpy(before, regs, sizeof(before));
    g_assert_cmpint(qcom_venus_scm_reject(regs, aarch64), ==, handled);
    if (!handled) {
        g_assert_cmpmem(regs, sizeof(regs), before, sizeof(before));
        return;
    }

    g_assert_cmpuint(regs[0], ==, (uint64_t)status);
    for (size_t i = 1; i < 4; i++) {
        g_assert_cmpuint(regs[i], ==, 0);
    }
    g_assert_cmpmem(&regs[4], sizeof(regs[0]) * 4,
                    &before[4], sizeof(before[0]) * 4);
}

static void expect_unhandled(const uint64_t regs[8], bool aarch64)
{
    expect_decode(regs, aarch64, QCOM_VENUS_SCM_UNHANDLED,
                  QCOM_VENUS_SCM_REQUEST_NONE);
    expect_reply(regs, aarch64, false, 0);
}

static void test_known_abi(void)
{
    for (size_t i = 0; i < G_N_ELEMENTS(known); i++) {
        expect_decode(known[i].regs, true, QCOM_VENUS_SCM_DECODED,
                      known[i].kind);
    }
}

static void test_unhandled_domain(void)
{
    static const uint64_t foreign_fn[] = {
        0, UINT64_C(0x42000203), UINT64_C(0x42000207),
        UINT64_C(0x43000201), UINT64_C(0x40000201),
        UINT64_C(0x142000201), UINT64_C(0x42000c08),
        UINT64_C(0xc2000601), UINT64_C(0x82000601),
        UINT64_C(0x42000601), UINT64_C(0x02000601),
    };
    static const uint64_t foreign_pas[] = { 0, 8, 10, UINT64_MAX };
    static const uint64_t foreign_id[] = { 1, 9, UINT64_MAX };
    static const uint64_t foreign_state[] = { 2, UINT64_MAX };
    uint64_t regs[8];

    for (size_t i = 0; i < G_N_ELEMENTS(known); i++) {
        expect_unhandled(known[i].regs, false);
        memcpy(regs, known[i].regs, sizeof(regs));
        regs[0] |= UINT64_C(0x80000000); /* ARM64 fast, not ordinary. */
        expect_unhandled(regs, true);
        regs[0] &= ~UINT64_C(0x40000000); /* ARM32 fast. */
        expect_unhandled(regs, true);
        regs[0] &= ~UINT64_C(0x80000000); /* ARM32 ordinary. */
        expect_unhandled(regs, true);
    }
    for (size_t i = 0; i < G_N_ELEMENTS(foreign_fn); i++) {
        memcpy(regs, known[0].regs, sizeof(regs));
        regs[0] = foreign_fn[i];
        expect_unhandled(regs, true);
    }
    for (size_t i = 0; i < 4; i++) {
        for (size_t j = 0; j < G_N_ELEMENTS(foreign_pas); j++) {
            memcpy(regs, known[i].regs, sizeof(regs));
            regs[2] = foreign_pas[j];
            expect_unhandled(regs, true);
            regs[1] = 0; /* Ownership is decided before arginfo rejection. */
            expect_unhandled(regs, true);
        }
    }
    for (size_t i = 0; i < G_N_ELEMENTS(foreign_id); i++) {
        memcpy(regs, known[5].regs, sizeof(regs));
        regs[3] = foreign_id[i];
        expect_unhandled(regs, true);
        regs[1] = 0;
        expect_unhandled(regs, true);
    }
    for (size_t i = 0; i < G_N_ELEMENTS(foreign_state); i++) {
        memcpy(regs, known[4].regs, sizeof(regs));
        regs[2] = foreign_state[i];
        expect_unhandled(regs, true);
    }
}

static void test_invalid_arginfo(void)
{
    uint64_t regs[8];

    for (size_t i = 0; i < G_N_ELEMENTS(known); i++) {
        const uint64_t invalid[] = {
            0, known[i].regs[1] | UINT64_C(0x10),
            known[i].regs[1] | UINT64_C(0x100000000), UINT64_MAX,
        };

        for (size_t j = 0; j < G_N_ELEMENTS(invalid); j++) {
            memcpy(regs, known[i].regs, sizeof(regs));
            regs[1] = invalid[j];
            expect_decode(regs, true, QCOM_VENUS_SCM_INVALID_ARGUMENTS,
                          QCOM_VENUS_SCM_REQUEST_NONE);
            expect_reply(regs, true, true, -2);
        }
    }

    /* INIT_IMAGE specifically requires VAL, RW, not VAL, VAL or VAL, RO. */
    memcpy(regs, known[0].regs, sizeof(regs));
    regs[1] = 2;
    expect_decode(regs, true, QCOM_VENUS_SCM_INVALID_ARGUMENTS,
                  QCOM_VENUS_SCM_REQUEST_NONE);
    expect_reply(regs, true, true, -2);
    regs[1] = UINT64_C(0x42);
    expect_decode(regs, true, QCOM_VENUS_SCM_INVALID_ARGUMENTS,
                  QCOM_VENUS_SCM_REQUEST_NONE);
    expect_reply(regs, true, true, -2);
}

static void test_unavailable_replies(void)
{
    for (size_t i = 0; i < G_N_ELEMENTS(known); i++) {
        /*
         * Even AUTH_AND_RESET must fail. A zero service result in x1 is not
         * success when the transport status in x0 is SCM -4.
         */
        expect_reply(known[i].regs, true, true, -4);
    }
}

static void test_opaque_memory_arguments(void)
{
    static const uint64_t addresses[] = {
        0, 1, UINT64_C(0x123), UINT64_C(0x8000000000000000), UINT64_MAX,
    };
    static const uint64_t spans[][2] = {
        { 0, 0 }, { 1, 1 }, { UINT64_MAX, 1 }, { UINT64_MAX, UINT64_MAX },
        { UINT64_C(0x86e00000), UINT64_C(0x500000) },
    };
    uint64_t regs[8];

    /*
     * These are deliberately not memory-validity claims. The parser only
     * classifies registers, and the refusal helper still returns no backend.
     */
    for (size_t i = 0; i < G_N_ELEMENTS(addresses); i++) {
        memcpy(regs, known[0].regs, sizeof(regs));
        regs[3] = addresses[i];
        expect_decode(regs, true, QCOM_VENUS_SCM_DECODED,
                      QCOM_VENUS_SCM_INIT_IMAGE);
        expect_reply(regs, true, true, -4);
    }
    for (size_t i = 0; i < G_N_ELEMENTS(spans); i++) {
        memcpy(regs, known[1].regs, sizeof(regs));
        regs[3] = spans[i][0];
        regs[4] = spans[i][1];
        expect_decode(regs, true, QCOM_VENUS_SCM_DECODED,
                      QCOM_VENUS_SCM_MEM_SETUP);
        expect_reply(regs, true, true, -4);
    }
}

static void test_stateless_ownership(void)
{
    static const size_t order[] = { 2, 3, 4, 1, 0, 5, 2, 0, 3 };
    uint64_t regs[8];
    uint64_t before[8];
    QcomVenusScmRequestKind kind;

    for (size_t round = 0; round < 3; round++) {
        for (size_t i = 0; i < G_N_ELEMENTS(order); i++) {
            const KnownRequest *request = &known[order[i]];

            memcpy(regs, request->regs, sizeof(regs));
            kind = QCOM_VENUS_SCM_REQUEST_NONE;
            g_assert_cmpint(qcom_venus_scm_decode(regs, true, &kind),
                            ==, QCOM_VENUS_SCM_DECODED);
            g_assert_cmpint(kind, ==, request->kind);
            g_assert_cmpmem(regs, sizeof(regs), request->regs,
                            sizeof(request->regs));
            expect_reply(regs, true, true, -4);

            g_assert_true(qcom_venus_scm_reject(regs, true));
            g_assert_cmpuint(regs[0], ==, (uint64_t)(int64_t)-4);
            memcpy(before, regs, sizeof(before));
            kind = QCOM_VENUS_SCM_AUTH_AND_RESET;
            g_assert_cmpint(qcom_venus_scm_decode(regs, true, &kind),
                            ==, QCOM_VENUS_SCM_UNHANDLED);
            g_assert_cmpint(kind, ==, QCOM_VENUS_SCM_REQUEST_NONE);
            g_assert_cmpmem(regs, sizeof(regs), before, sizeof(before));
            g_assert_false(qcom_venus_scm_reject(regs, true));
            g_assert_cmpmem(regs, sizeof(regs), before, sizeof(before));
        }
    }
}

int main(int argc, char **argv)
{
    g_test_init(&argc, &argv, NULL);
    g_test_add_func("/venus-scm/known-abi", test_known_abi);
    g_test_add_func("/venus-scm/unhandled-domain", test_unhandled_domain);
    g_test_add_func("/venus-scm/invalid-arginfo", test_invalid_arginfo);
    g_test_add_func("/venus-scm/unavailable-replies", test_unavailable_replies);
    g_test_add_func("/venus-scm/opaque-memory-arguments",
                    test_opaque_memory_arguments);
    g_test_add_func("/venus-scm/stateless-ownership", test_stateless_ownership);
    return g_test_run();
}
