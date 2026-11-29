#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Unit checks for corpus integrity and fail-closed orchestration, not GPU acceptance."""
import contextlib
import copy
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import make_adreno_physical_fixtures as fixtures
import test_adreno_a650_physical as runner


class PhysicalRunnerTests(unittest.TestCase):
    def setUp(self):
        self.base = runner.HERE / 'fixtures' / 'adreno-a650-triangle.json'

    def test_all_captured_inputs_and_geometry_selection(self):
        entries, excluded, sources, errors = runner.prepare_cases(
            self.base, runner.DEFAULT_MANIFESTS, False)
        self.assertFalse(errors)
        self.assertFalse(excluded)
        self.assertEqual(len(entries), 26)
        self.assertEqual([s['case_count'] for s in sources], [6, 17, 3])
        base = json.loads(self.base.read_text())
        for entry in entries:
            self.assertNotIn('preparation_error', entry)
            native = entry['fixture']
            self.assertEqual(native['registers_dword'], base['registers_dword'])
            self.assertEqual(native['cp_packet'], base['cp_packet'])
            for original, derived in zip(base['regions'], native['regions']):
                if original['name'] not in ('vertices', 'palette'):
                    self.assertEqual(original, derived)
        geometry, excluded, _, errors = runner.prepare_cases(
            self.base, runner.DEFAULT_MANIFESTS, True)
        self.assertFalse(errors)
        self.assertEqual(len(geometry), 21)
        self.assertEqual(len(excluded), 5)
        self.assertTrue(all(x['comparison_class'] == 'geometry_fixed_orange' for x in geometry))
        self.assertEqual({x['case_id'] for x in excluded},
                         {'fractional_color', 'half_color', 'quant_base',
                          'quant_prev_ulp', 'quant_next_ulp'})

    def test_metadata_cannot_replace_measured_bytes(self):
        base, manifest, hashes = fixtures.load_inputs(self.base, runner.DEFAULT_MANIFESTS[2])
        wrong_bits = copy.deepcopy(manifest['cases'][0])
        wrong_bits['color_f32_u32_hex'][0] = '0x3e999999'
        with self.assertRaisesRegex(ValueError, 'float32 color bits'):
            fixtures.materialize_case(base, wrong_bits, hashes['cases_sha256'])
        wrong_pixels = copy.deepcopy(manifest['cases'][0])
        wrong_pixels['physical_reference']['changed_pixels'][0]['rgba'][0] ^= 1
        with self.assertRaisesRegex(ValueError, 'changed-pixel list'):
            fixtures.materialize_case(base, wrong_pixels, hashes['cases_sha256'])

    def test_bad_case_is_retained_and_following_case_survives(self):
        manifest = json.loads(runner.DEFAULT_MANIFESTS[0].read_text())
        manifest['cases'][0]['color'][0] = 0.5  # Hash-valid override no longer matches GLSL input.
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'bad-input.json'
            runner.write_json(path, manifest)
            entries, _, _, errors = runner.prepare_cases(self.base, [path], True)
        self.assertFalse(errors)
        self.assertIn('preparation_error', entries[0])
        self.assertEqual(entries[0]['source_case_id'], 'baseline')
        self.assertEqual(entries[1]['case_id'], 'clockwise')
        self.assertNotIn('preparation_error', entries[1])

    def test_pixel_difference_cannot_be_overridden_by_success_flag(self):
        # This mocks the subprocess boundary only. It deliberately lies about
        # native success so the independent byte comparison must catch it.
        manifest = json.loads(runner.DEFAULT_MANIFESTS[0].read_text())
        manifest['cases'] = manifest['cases'][:2]
        calls = []

        def fake_invoke(command, directory, timeout):
            fixture = json.loads((directory / 'fixture.json').read_text())
            native_dir = directory / 'native' / 'readwrite'
            native_dir.mkdir(parents=True)
            raw = bytearray.fromhex(fixture['expected']['full_render_target_hex'])
            if not calls:
                raw[2 * 64 + 2 * 4] ^= 1
            calls.append(directory)
            (native_dir / 'render-target.bin').write_bytes(raw)
            runner.write_json(native_dir / 'result.json', {'passed': True, 'checks': []})
            return {'returncode': 0, 'timed_out': False, 'elapsed_seconds': 0}

        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            source, out = directory / 'two.json', directory / 'comparison'
            runner.write_json(source, manifest)
            with patch.object(runner, 'invoke_native', side_effect=fake_invoke), \
                    contextlib.redirect_stdout(io.StringIO()):
                code = runner.main(['--qemu', sys.executable, '--base', str(self.base),
                                    '--cases-json', str(source), '--out', str(out)])
            summary = json.loads((out / 'summary.json').read_text())
        self.assertEqual(code, 1)
        self.assertEqual(len(calls), 2)
        self.assertTrue(summary['complete'])
        self.assertFalse(summary['passed'])
        self.assertEqual(summary['counts']['completed'], 2)
        self.assertEqual(summary['counts']['failed'], 1)
        self.assertEqual(summary['counts']['passed'], 1)
        self.assertEqual(len(summary['cases'][0]['comparison']['pixel_differences']), 1)

    def test_padding_corruption_and_truncated_readback_fail(self):
        entries, _, _, _ = runner.prepare_cases(self.base, [runner.DEFAULT_MANIFESTS[0]], True)
        fixture = entries[0]['fixture']
        raw = bytearray.fromhex(fixture['expected']['full_render_target_hex'])
        raw[32] ^= 1
        comparison = runner.compare_target(fixture, raw)
        self.assertTrue(comparison['visible_match'])
        self.assertFalse(comparison['full_target_match'])
        self.assertEqual(len(comparison['padding_differences']), 1)
        comparison = runner.compare_target(fixture, raw[:-1])
        self.assertFalse(comparison['visible_match'])
        self.assertFalse(comparison['full_target_match'])

    def test_timeout_is_an_actual_subprocess_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            result = runner.invoke_native(
                [sys.executable, '-c', 'import time; time.sleep(30)'],
                Path(temporary), 0.05)
        self.assertTrue(result['timed_out'])
        self.assertLess(result['returncode'], 0)


if __name__ == '__main__':
    unittest.main()
