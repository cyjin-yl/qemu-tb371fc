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
#define GDSC_QOM_PATH "/machine/gpu-cx-gdsc"

static uint64_t qom_get_uint64(QTestState *s, const char *property)
{
    QDict *response = qtest_qmp(
        s, "{ 'execute': 'qom-get', 'arguments': {"
        " 'path': %s, 'property': %s } }", GDSC_QOM_PATH, property);
    g_assert_nonnull(response);
    g_assert_false(qdict_haskey(response, "error"));
    g_assert_true(qdict_haskey(response, "return"));
    uint64_t value = qdict_get_uint(response, "return");
    qobject_unref(response);
    return value;
}

static bool qom_get_bool(QTestState *s, const char *property)
{
    QDict *response = qtest_qmp(
        s, "{ 'execute': 'qom-get', 'arguments': {"
        " 'path': %s, 'property': %s } }", GDSC_QOM_PATH, property);
    g_assert_nonnull(response);
    g_assert_false(qdict_haskey(response, "error"));
    g_assert_true(qdict_haskey(response, "return"));
    bool value = qdict_get_bool(response, "return");
    qobject_unref(response);
    return value;
}

static void probe_with_reference_rpmh(void)
{
    QTestState *s = qtest_init(
        "-machine tb371fc,ufs-enabled=off,rpmh-profile=reference,"
        "tb371fc-gpu-power-probe=on -m 512M -smp 8 "
        "-display none -serial null");
    uint64_t transition_ns;
    uint32_t gdscr;

    /* Reaching QMP proves machine initialization accepted the combination. */
    g_assert_cmpuint(qom_get_uint64(s, "probe-reads"), ==, 0);
    g_assert_false(qom_get_bool(s, "state-known"));
    g_assert_true(qom_get_bool(s, "transition-pending"));

    /* Reset scheduled the collapsed transition at virtual time 0. Advance
     * past its deadline before reading GDSCR; otherwise the model correctly
     * rejects the read with MEMTX_ERROR and qtest would observe zero. */
    transition_ns = qom_get_uint64(s, "transition-ns");
    g_assert_cmpuint(transition_ns, >, 0);
    qtest_clock_step(s, transition_ns + 1);
    g_assert_false(qom_get_bool(s, "transition-pending"));
    g_assert_true(qom_get_bool(s, "state-known"));
    g_assert_false(qom_get_bool(s, "power-on"));

    /* Opt-in probe starts from a known collapsed software reference. */
    gdscr = qtest_readl(s, GDSCR);
    g_assert_cmphex(gdscr & GDSCR_PWR_ON, ==, 0);
    g_assert_cmphex(gdscr & GDSCR_COLLAPSE, ==, GDSCR_COLLAPSE);
    /* A rejected MMIO read also increments this counter, so the zero-read
     * fallback from MEMTX_ERROR cannot make the assertions above pass. */
    g_assert_cmpuint(qom_get_uint64(s, "probe-reads"), ==, 1);
    g_assert_cmpuint(qom_get_uint64(s, "probe-rejected"), ==, 0);
    qtest_quit(s);
}

int main(int argc, char **argv)
{
    g_test_init(&argc, &argv, NULL);
    qtest_add_func("/tb371fc/gpu-cx/probe-with-reference-rpmh",
                   probe_with_reference_rpmh);
    return g_test_run();
}
