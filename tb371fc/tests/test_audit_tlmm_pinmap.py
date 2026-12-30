#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Check hardware indices and the restricted TLMM source parser."""
import importlib.util
from pathlib import Path
import unittest

SPEC = importlib.util.spec_from_file_location(
    "audit_tlmm_pinmap", Path(__file__).resolve().parents[1] / "scripts/audit_tlmm_pinmap.py")
AUDIT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(AUDIT)


class PinMapAuditTests(unittest.TestCase):
    def test_mux_holes_keep_hardware_indices(self):
        upstream = AUDIT.mux_names({0: ["func_a", "_", "func_b"] + ["_"] * 6})
        vendor = AUDIT.mux_names({0: ["func_a", "func_b"] + ["NA"] * 7 + ["0x10", "3"]},
                                 wake_args=2)
        self.assertEqual(len(upstream[0]), 9)
        self.assertEqual(len(vendor[0]), 9)
        self.assertEqual([i for i, (a, b) in enumerate(zip(upstream[0], vendor[0]), 1)
                          if a != b], [2, 3])

    def test_reject_non_model_expressions(self):
        for expr in ("(1U << 32)", "(0xffU << 31)", "(1 << -1)", "1 ** 2",
                     "(1).bit_length()", "(1).__class__", "0xff or 0"):
            with self.subTest(expr=expr), self.assertRaises(ValueError):
                AUDIT.c_int(expr)

    def test_changed_irq_layout(self):
        fields = AUDIT.irq_fields(
            "unsigned detection = extract32(cfg, 3, 2);\n"
            "if (pending && extract32(cfg, 4, 3) == IRQ_TARGET_KPSS) {}",
            {"IRQ_ENABLE": 1, "IRQ_POLARITY": AUDIT.c_int("(1U << 7)"),
             "IRQ_RAW_ENABLE": 4, "IRQ_TARGET_KPSS": 5})
        self.assertEqual(fields["intr_polarity_bit"], 7)
        self.assertEqual(fields["intr_detection_bit"], 3)
        self.assertEqual(fields["intr_target_bit"], 4)
        self.assertEqual(fields["intr_target_kpss_val"], 5)


if __name__ == "__main__":
    unittest.main()
