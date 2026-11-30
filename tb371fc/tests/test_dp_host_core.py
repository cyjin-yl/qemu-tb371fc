#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Compile the production DP host core; test IRQ semantics without a fake peer."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
HARNESS = r"""#include "hw/display/qcom-sm8250-dp-host-core.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

#define B(n) (1u << (n))
#define W(s, o, v) assert(qcom_dp_host_core_write(&(s), (o), (v)) == 0)

static uint32_t r(QcomDpHostCore *s, uint32_t off)
{
    uint32_t v = 0xdeadbeef;
    assert(qcom_dp_host_core_read(s, off, &v) == 0);
    return v;
}

static void init(QcomDpHostCore *s)
{
    qcom_dp_host_core_reset(s);
    W(*s, DPH_SW_RESET, r(s, DPH_SW_RESET) | 1);
    W(*s, DPH_SW_RESET, 0);
    W(*s, DPH_INTR_STATUS1, QCOM_DP_HOST_IRQ1_ENABLE);
    W(*s, DPH_INTR_STATUS2, QCOM_DP_HOST_IRQ2_ENABLE);
    assert(r(s, DPH_AUX_CTRL) == 0);
    W(*s, DPH_TIMEOUT_COUNT, 0xffff);
    W(*s, DPH_AUX_LIMITS, 0xffff);
    W(*s, DPH_AUX_CTRL, 1);
}

static void linux_host_sequence(void)
{
    QcomDpHostCore s;
    init(&s);
    assert(s.accepted_reads == 2 && s.accepted_writes == 7);
    assert(s.software_resets == 1 && s.aux_resets == 0);
    assert(r(&s, DPH_INTR_STATUS1) == 0x24924920);
    assert(r(&s, DPH_INTR_STATUS2) == 0x924);
    assert(r(&s, DPH_AUX_CTRL) == 1);
    assert(r(&s, DPH_TIMEOUT_COUNT) == 0xffff);
    assert(r(&s, DPH_AUX_LIMITS) == 0xffff);
    assert(!qcom_dp_host_core_irq(&s));
    W(s, DPH_SW_RESET, 1);
    W(s, DPH_SW_RESET, 0);
    W(s, DPH_INTR_STATUS1, 0);
    W(s, DPH_INTR_STATUS2, 0);
    W(s, DPH_AUX_CTRL, r(&s, DPH_AUX_CTRL) & ~1u);
    assert(!s.irq_enable[0] && !s.irq_enable[1] && !s.aux_control);
}

static void every_irq_triplet(void)
{
    unsigned bank, bit;
    for (bank = 0; bank < 2; bank++) {
        uint32_t mask = bank ? QCOM_DP_HOST_IRQ2_STATUS : QCOM_DP_HOST_IRQ1_STATUS;
        uint32_t off = bank ? DPH_INTR_STATUS2 : DPH_INTR_STATUS1;
        for (bit = 0; bit < 30; bit++) {
            QcomDpHostCore s;
            uint32_t status = B(bit);
            if (!(mask & status)) {
                continue;
            }
            qcom_dp_host_core_reset(&s);
            /* Explicit core fixture event; no production producer exists. */
            s.irq_pending[bank] = status;
            assert(r(&s, off) == status && !qcom_dp_host_core_irq(&s));
            W(s, off, status << 2);
            assert(qcom_dp_host_core_irq(&s));
            assert(r(&s, off) == (status | status << 2));
            W(s, off, 0);
            assert(s.irq_pending[bank] == status && !qcom_dp_host_core_irq(&s));
            W(s, off, status << 2);
            W(s, off, (status << 1) | (status << 2));
            assert(!s.irq_pending[bank] && !qcom_dp_host_core_irq(&s));
            assert(r(&s, off) == status << 2); /* ACK is not stored */
        }
    }
}

static void subset_ack_and_mask_replacement(void)
{
    QcomDpHostCore s;
    init(&s);
    s.irq_pending[0] = B(3) | B(9);
    s.irq_pending[1] = B(0);
    W(s, DPH_INTR_STATUS1, B(4) | QCOM_DP_HOST_IRQ1_ENABLE);
    assert(s.irq_pending[0] == B(9) && s.irq_pending[1] == B(0));
    assert(qcom_dp_host_core_irq(&s));
    W(s, DPH_INTR_STATUS1, B(10)); /* ACK-only also disables this bank */
    assert(!s.irq_pending[0] && !s.irq_enable[0]);
    assert(qcom_dp_host_core_irq(&s)); /* independent bank2 stays enabled */
    W(s, DPH_INTR_STATUS2, 0);
    assert(s.irq_pending[1] == B(0) && !qcom_dp_host_core_irq(&s));
    W(s, DPH_INTR_STATUS2, QCOM_DP_HOST_IRQ2_ENABLE);
    W(s, DPH_INTR_STATUS2, B(1));
    assert(!s.irq_pending[1] && !s.irq_enable[1]);
}

static void status_writes_do_not_create_events(void)
{
    QcomDpHostCore s;
    init(&s);
    W(s, DPH_INTR_STATUS1, QCOM_DP_HOST_IRQ1_STATUS | QCOM_DP_HOST_IRQ1_ENABLE | 1);
    W(s, DPH_INTR_STATUS2, QCOM_DP_HOST_IRQ2_STATUS | QCOM_DP_HOST_IRQ2_ENABLE);
    assert(!s.irq_pending[0] && !s.irq_pending[1]);
    assert(r(&s, DPH_INTR_STATUS1) == QCOM_DP_HOST_IRQ1_ENABLE);
    assert(!qcom_dp_host_core_irq(&s));
    assert(qcom_dp_host_core_write(&s, DPH_HPD_STATUS, 0x40000001) < 0);
    assert(!s.hpd_pending && !s.hpd_state);
}

static void hpd_ack_and_independent_mask(void)
{
    QcomDpHostCore s;
    qcom_dp_host_core_reset(&s);
    s.hpd_state = 0x40000000; /* isolated fixture, never a production input */
    s.hpd_pending = 0xf;
    assert(!qcom_dp_host_core_irq(&s));
    W(s, DPH_HPD_MASK, 1);
    assert(qcom_dp_host_core_irq(&s)); /* no AHB bit2 gate */
    W(s, DPH_HPD_ACK, 1);
    assert(!qcom_dp_host_core_irq(&s) && s.hpd_pending == 0xe);
    assert(r(&s, DPH_HPD_STATUS) == 0x4000000e);
    W(s, DPH_HPD_ACK, 0);
    assert(s.hpd_pending == 0xe);
    W(s, DPH_HPD_MASK, 0xf);
    assert(qcom_dp_host_core_irq(&s));
    W(s, DPH_HPD_ACK, 0xe); /* acknowledge masked or unmasked pending alike */
    assert(!s.hpd_pending && s.hpd_state == 0x40000000);
    assert(r(&s, DPH_HPD_ACK) == 0 && !qcom_dp_host_core_irq(&s));
}

static void controller_reset_retention(void)
{
    QcomDpHostCore s;
    init(&s);
    W(s, DPH_HPD_CTRL, 1);
    W(s, DPH_HPD_MASK, 0xf);
    W(s, DPH_HPD_REFTIMER, B(16));
    s.hpd_pending = 0xf;
    s.hpd_state = 0x40000000;
    s.irq_pending[0] = B(3);
    s.irq_pending[1] = B(0);
    W(s, DPH_SW_RESET, 1);
    assert(!s.hpd_pending && s.hpd_state == 0x40000000);
    assert(s.irq_pending[0] == B(3) && s.irq_pending[1] == B(0));
    assert(s.irq_enable[0] == QCOM_DP_HOST_IRQ1_ENABLE);
    assert(s.irq_enable[1] == QCOM_DP_HOST_IRQ2_ENABLE);
    assert(s.hpd_mask == 0xf && s.hpd_reftimer == B(16));
    assert(s.aux_control == 1 && s.timeout_count == 0xffff && s.aux_limits == 0xffff);
    assert(!qcom_dp_host_core_irq(&s));
    assert(qcom_dp_host_core_write(&s, DPH_AUX_CTRL, 0) < 0);
    assert(s.aux_control == 1);
    W(s, DPH_SW_RESET, 1);
    assert(s.software_resets == 2);
    W(s, DPH_SW_RESET, 0);
    assert(qcom_dp_host_core_irq(&s));
}

static void aux_reset_reference_retention(void)
{
    QcomDpHostCore s;
    init(&s);
    W(s, DPH_HPD_MASK, 0xf);
    s.hpd_pending = 3;
    s.hpd_state = 0x40000000;
    s.irq_pending[0] = B(9);
    W(s, DPH_AUX_CTRL, 3);
    assert(!s.hpd_pending && s.hpd_state == 0x40000000);
    assert(s.irq_pending[0] == B(9) && s.irq_enable[0] == QCOM_DP_HOST_IRQ1_ENABLE);
    assert(s.hpd_mask == 0xf && s.timeout_count == 0xffff);
    assert(s.aux_resets == 1 && r(&s, DPH_AUX_CTRL) == 3);
    W(s, DPH_AUX_CTRL, 3);
    assert(s.aux_resets == 1);
    W(s, DPH_AUX_CTRL, 1);
    assert(r(&s, DPH_AUX_CTRL) == 1);
}

static void reserved_writes_are_atomic(void)
{
    const uint32_t offsets[] = { DPH_SW_RESET, DPH_INTR_STATUS1, DPH_INTR_STATUS2,
        DPH_HPD_CTRL, DPH_HPD_ACK, DPH_HPD_MASK, DPH_HPD_REFTIMER,
        DPH_AUX_CTRL, DPH_TIMEOUT_COUNT, DPH_AUX_LIMITS };
    const uint32_t values[] = { 2, B(31), B(31), 2, 0x10, 0x10, 1, 4, 0x10000, 0x10000 };
    unsigned i;
    for (i = 0; i < sizeof(offsets) / sizeof(offsets[0]); i++) {
        QcomDpHostCore s, before;
        init(&s);
        s.hpd_pending = 0xf;
        s.irq_pending[0] = B(3);
        memcpy(&before, &s, sizeof(s));
        assert(qcom_dp_host_core_write(&s, offsets[i], values[i]) < 0);
        memcpy(before.error, s.error, sizeof(s.error));
        assert(!memcmp(&s, &before, sizeof(s)));
    }
}

static void unknown_registers_fail(void)
{
    const uint32_t offsets[] = {0, 0x14, 0x18, 0x28, 0x30, 0x1fc,
        0x210, 0x21c, DPH_AUX_DATA, 0x244, 0x400, 0x1000, 0xffffffff};
    QcomDpHostCore s;
    unsigned i;
    init(&s);
    for (i = 0; i < sizeof(offsets) / sizeof(offsets[0]); i++) {
        uint32_t v = 0xdeadbeef;
        assert(qcom_dp_host_core_read(&s, offsets[i], &v) < 0 && v == 0);
        assert(qcom_dp_host_core_write(&s, offsets[i], 0) < 0);
    }
    assert(s.accepted_reads == 2 && s.accepted_writes == 7);
}

static void aux_go_never_completes(void)
{
    QcomDpHostCore s;
    init(&s);
    assert(qcom_dp_host_core_write(&s, DPH_AUX_TRANS_CTRL, 0x200) < 0);
    assert(s.aux_go_attempts == 1 && s.accepted_writes == 7);
    assert(!s.irq_pending[0] && !s.irq_pending[1] && !s.hpd_pending);
    assert(!qcom_dp_host_core_irq(&s));
    W(s, DPH_SW_RESET, 1);
    assert(qcom_dp_host_core_write(&s, DPH_AUX_TRANS_CTRL, 0x200) < 0);
    assert(s.aux_go_attempts == 2 && !qcom_dp_host_core_irq(&s));
}

static void no_peer_control_sequence(void)
{
    QcomDpHostCore s;
    unsigned i;
    init(&s);
    for (i = 0; i < 100; i++) {
        W(s, DPH_HPD_REFTIMER, B(16));
        W(s, DPH_HPD_CTRL, 1);
        W(s, DPH_HPD_MASK, 0xf);
        W(s, DPH_HPD_ACK, 0xf);
        W(s, DPH_INTR_STATUS1, QCOM_DP_HOST_IRQ1_STATUS << 1 | QCOM_DP_HOST_IRQ1_ENABLE);
        W(s, DPH_INTR_STATUS2, QCOM_DP_HOST_IRQ2_STATUS << 1 | QCOM_DP_HOST_IRQ2_ENABLE);
        W(s, DPH_HPD_CTRL, 0);
        W(s, DPH_HPD_REFTIMER, 0);
        assert(!s.hpd_state && !s.hpd_pending);
        assert(!s.irq_pending[0] && !s.irq_pending[1]);
        assert(!qcom_dp_host_core_irq(&s));
    }
    assert(!s.aux_go_attempts);
}

static void device_reset(void)
{
    QcomDpHostCore s, zero;
    memset(&zero, 0, sizeof(zero));
    init(&s);
    s.hpd_pending = 0xf;
    W(s, DPH_HPD_MASK, 0xf);
    qcom_dp_host_core_reset(&s);
    assert(!memcmp(&s, &zero, sizeof(s)));
    assert(!qcom_dp_host_core_irq(&s));
}

struct Case { const char *name; void (*run)(void); };
static const struct Case cases[] = {
    {"linux_host_sequence", linux_host_sequence},
    {"every_irq_triplet", every_irq_triplet},
    {"subset_ack_and_mask_replacement", subset_ack_and_mask_replacement},
    {"status_writes_do_not_create_events", status_writes_do_not_create_events},
    {"hpd_ack_and_independent_mask", hpd_ack_and_independent_mask},
    {"controller_reset_retention", controller_reset_retention},
    {"aux_reset_reference_retention", aux_reset_reference_retention},
    {"reserved_writes_are_atomic", reserved_writes_are_atomic},
    {"unknown_registers_fail", unknown_registers_fail},
    {"aux_go_never_completes", aux_go_never_completes},
    {"no_peer_control_sequence", no_peer_control_sequence},
    {"device_reset", device_reset},
};

int main(int argc, char **argv)
{
    unsigned i;
    assert(argc == 2);
    for (i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
        if (!strcmp(argv[1], cases[i].name)) {
            cases[i].run();
            printf("PASS %s\n", cases[i].name);
            return 0;
        }
    }
    return 2;
}
"""


class DpHostCoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="tb371fc-dp-host-core-")
        cls.addClassCleanup(cls.temp.cleanup)
        directory = Path(cls.temp.name)
        harness = directory / "harness.c"
        harness.write_text(HARNESS)
        cls.binary = directory / "dp-host-core"
        command = [
            os.environ.get("CC", "cc"), "-std=c11", "-O1", "-g",
            "-Wall", "-Wextra", "-Werror", "-fno-pie", "-no-pie",
            "-I", str(ROOT / "include"),
            str(ROOT / "hw/display/qcom-sm8250-dp-host-core.c"),
            str(harness), "-o", str(cls.binary),
        ]
        sanitizers = os.environ.get("DP_HOST_SANITIZERS", "undefined")
        if sanitizers:
            command += ["-fsanitize=" + sanitizers, "-fno-sanitize-recover=all",
                        "-fno-omit-frame-pointer"]
        subprocess.run(command, check=True, capture_output=True, text=True, timeout=60)

    def run_case(self, name):
        p = subprocess.run([str(self.binary), name], capture_output=True,
                           text=True, timeout=10)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(p.stdout.strip(), "PASS " + name)


def add_case(name):
    def test(self):
        self.run_case(name)
    setattr(DpHostCoreTests, "test_" + name, test)


for case in ["linux_host_sequence","every_irq_triplet","subset_ack_and_mask_replacement","status_writes_do_not_create_events","hpd_ack_and_independent_mask","controller_reset_retention","aux_reset_reference_retention","reserved_writes_are_atomic","unknown_registers_fail","aux_go_never_completes","no_peer_control_sequence","device_reset"]:
    add_case(case)

if __name__ == "__main__":
    unittest.main(verbosity=2)
