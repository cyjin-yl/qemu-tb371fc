/*
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * TB371FC GPU CX probe startup regression. A valid RPMh reference profile
 * must be accepted with the opt-in probe enabled, and the probe must start
 * from a deterministic known-collapsed GDSCR reference state.
 */
#include "qemu/osdep.h"
#include "libqtest.h"

#define GPUCC UINT64_C(0x03d90000)
#define GDSCR (GPUCC + 0x106c)
#define GDSCR_PWR_ON (1U << 31)
#define GDSCR_COLLAPSE 1U

static void probe_with_reference_rpmh(void)
{
    QTestState *s = qtest_init(
        "-machine tb371fc,ufs-enabled=off,rpmh-profile=reference,"
        "tb371fc-gpu-power-probe=on -m 512M -smp 8 "
        "-display none -serial null");
    QDict *response;

    /* Reaching QMP proves machine initialization accepted the combination. */
    response = qtest_qmp(s, "{ 'execute': 'qom-get', 'arguments': {"
                         " 'path': '/machine/gpu-cx-gdsc',"
                         " 'property': 'probe-reads' } }");
    g_assert_cmpuint(qdict_get_uint(response, "return"), ==, 0);
    qobject_unref(response);

    /* Opt-in probe starts from a known collapsed software reference. */
    g_assert_cmphex(qtest_readl(s, GDSCR) & GDSCR_PWR_ON, ==, 0);
    g_assert_cmphex(qtest_readl(s, GDSCR) & GDSCR_COLLAPSE, ==,
                    GDSCR_COLLAPSE);
    qtest_quit(s);
}

int main(int argc, char **argv)
{
    g_test_init(&argc, &argv, NULL);
    qtest_add_func("/tb371fc/gpu-cx/probe-with-reference-rpmh",
                   probe_with_reference_rpmh);
    return g_test_run();
}
