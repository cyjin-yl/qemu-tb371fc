#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check the actual-DT fixture's exact source binding without building it."""
from pathlib import Path
import re
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_actual_dt_fixture as fixture


class ActualDtFixtureInputTests(unittest.TestCase):
    def test_current_inputs_match_reviewed_hashes(self):
        inputs = fixture.pinned_inputs(ROOT)
        self.assertEqual(set(inputs), set(fixture.PINNED_INPUTS))
        self.assertEqual(
            inputs["scripts/boot_smoke_gdb.py"]["sha256"],
            "d947cb3c15a13307b7d784e4daf9e3c06a4e3732fb55ed4965a66cee260bdbf5",
        )
        self.assertEqual(
            inputs["scripts/boot_smoke.py"]["sha256"],
            "e8a0148414b8f0e3752f6df7050e9bc89b3b417b6f5f28b8dd0f32e5470c516d",
        )

    def test_unapproved_fixture_dependency_change_is_rejected(self):
        for relative in (
                "scripts/boot_smoke_gdb.py", "scripts/boot_smoke.py",
                "scripts/boot_qmp.py", "scripts/model_only.py"):
            with self.subTest(relative=relative), tempfile.TemporaryDirectory(
                    prefix="tb371fc-fixture-inputs-") as directory:
                root = Path(directory)
                for pinned in fixture.PINNED_INPUTS:
                    destination = root / pinned
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(ROOT / pinned, destination)
                observer = root / relative
                with observer.open("ab") as output:
                    output.write(b"# unreviewed observer change\n")
                with self.assertRaisesRegex(
                        ValueError,
                        "^pinned fixture input changed: " + re.escape(relative) + "$"):
                    fixture.pinned_inputs(root)


if __name__ == "__main__":
    unittest.main()
