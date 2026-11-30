#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Unit checks for corpus integrity and fail-closed orchestration, not GPU acceptance."""
import contextlib
import copy
import hashlib
import io
import json
from pathlib import Path
import sys
import struct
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

    def test_verified_template_upgrade_preserves_all_physical_oracles(self):
        historical = fixtures.HISTORICAL_TRIANGLE
        self.assertEqual(fixtures.digest(historical.read_bytes()),
                         fixtures.HISTORICAL_TRIANGLE_SHA256)
        total = 0
        for path in runner.DEFAULT_MANIFESTS:
            old, original_manifest, old_hashes = fixtures.load_inputs(historical, path)
            current, manifest, hashes = fixtures.load_inputs(self.base, path)
            self.assertEqual(original_manifest, manifest)
            self.assertIsNone(old_hashes['base_template_upgrade'])
            self.assertEqual(hashes['original_base_fixture_sha256'],
                             fixtures.HISTORICAL_TRIANGLE_SHA256)
            self.assertEqual(hashes['base_fixture_sha256'],
                             fixtures.UPGRADED_TRIANGLE_SHA256)
            self.assertEqual(hashes['base_template_upgrade']['id'],
                             fixtures.TRIANGLE_UPGRADE_ID)
            for case in manifest['cases']:
                before = fixtures.materialize_case(old, case, hashes['cases_sha256'])
                after = fixtures.materialize_case(current, case, hashes['cases_sha256'])
                self.assertEqual(before['physical_reference'], after['physical_reference'])
                for field in ('pixels', 'full_render_target_hex', 'render_target_sha256',
                              'fragments_completed', 'color_bytes_written',
                              'shader_global_bytes_read'):
                    self.assertEqual(before['expected'][field], after['expected'][field])
                self.assertEqual(after['expected']['ir3_instructions'],
                                 before['expected']['ir3_instructions'] +
                                 after['expected']['fragments_completed'])
                total += 1
        self.assertEqual(total, 26)

    def test_template_upgrade_rejects_changes_outside_reviewed_delta(self):
        base = json.loads(self.base.read_text())
        cases = runner.DEFAULT_MANIFESTS[0]
        mutations = ('footprint', 'remove_nop', 'remove_sy', 'vertex',
                     'viewport', 'oracle', 'annotation', 'whitespace')
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'candidate.json'
            for mutation in mutations:
                with self.subTest(mutation=mutation):
                    bad = copy.deepcopy(base)
                    if mutation == 'footprint':
                        next(r for r in bad['registers_dword'] if r[0] == 0xa980)[1] += 0x80
                    elif mutation in ('remove_nop', 'remove_sy'):
                        fs = next(r for r in bad['regions'] if r['name'] == 'fs')
                        words = [int(word, 16) for word in fs['native_ir3_words_hex']]
                        if mutation == 'remove_nop':
                            words.pop(3)
                        else:
                            words[-1] &= ~(1 << 60)
                        raw = struct.pack('<' + str(len(words)) + 'Q', *words)
                        raw += bytes(fs['size'] - len(raw))
                        fs['native_ir3_words_hex'] = [f'0x{word:016x}' for word in words]
                        fs['initial_hex'] = raw.hex()
                        fs['initial_sha256'] = fixtures.digest(raw)
                    elif mutation == 'vertex':
                        region = next(r for r in bad['regions'] if r['name'] == 'vertices')
                        raw = bytearray.fromhex(region['initial_hex'])
                        raw[0] ^= 1
                        region['initial_hex'] = raw.hex()
                        region['initial_sha256'] = fixtures.digest(raw)
                    elif mutation == 'viewport':
                        next(r for r in bad['registers_dword'] if r[0] == 0x8011)[1] ^= 1
                    elif mutation == 'oracle':
                        expected = bad['expected']
                        raw = bytearray.fromhex(expected['full_render_target_hex'])
                        raw[136] ^= 1
                        expected['full_render_target_hex'] = raw.hex()
                        expected['render_target_sha256'] = fixtures.digest(raw)
                    elif mutation == 'annotation':
                        bad['native_schedule_correction']['full_vec4_registers'] = 7
                    if mutation == 'whitespace':
                        path.write_text(json.dumps(bad))
                    else:
                        path.write_text(json.dumps(bad, indent=2) + '\n')
                    with self.assertRaisesRegex(ValueError, 'verified triangle template upgrade'):
                        fixtures.load_inputs(path, cases)

    def test_template_upgrade_authenticates_history_and_recorded_source(self):
        cases = runner.DEFAULT_MANIFESTS[0]
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            history = directory / 'history.json'
            history.write_bytes(fixtures.HISTORICAL_TRIANGLE.read_bytes() + b' ')
            with patch.object(fixtures, 'HISTORICAL_TRIANGLE', history):
                with self.assertRaisesRegex(ValueError, 'historical triangle fixture SHA256'):
                    fixtures.load_inputs(self.base, cases)
            with patch.object(fixtures, 'HISTORICAL_TRIANGLE', directory / 'missing.json'):
                with self.assertRaisesRegex(ValueError, 'historical triangle fixture is unavailable'):
                    fixtures.load_inputs(self.base, cases)
            unknown = json.loads(cases.read_text())
            unknown['qemu_fixture_sha256'] = '1' * 64
            unknown_path = directory / 'unknown.json'
            unknown_path.write_text(json.dumps(unknown))
            with self.assertRaisesRegex(ValueError, 'no verified triangle template upgrade'):
                fixtures.load_inputs(self.base, unknown_path)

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

    def test_unverified_original_firmware_never_launches_qemu(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            sqe, out = directory / 'firmware.bin', directory / 'comparison'
            sqe.write_bytes(b'not the captured A650 firmware')
            with patch.object(runner, 'invoke_native') as invoke, \
                    contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as caught:
                    runner.main(['--qemu', sys.executable, '--sqe', str(sqe),
                                 '--out', str(out)])
            self.assertEqual(caught.exception.code, 2)
            invoke.assert_not_called()
            self.assertFalse(out.exists())

    def test_original_path_checks_child_firmware_identity_and_continues(self):
        # This tests orchestration with a mock child, not GPU execution.
        manifest = json.loads(runner.DEFAULT_MANIFESTS[0].read_text())
        manifest['cases'] = manifest['cases'][:2]
        calls = []
        fake_firmware = b'explicit test firmware identity only'
        expected_hash = hashlib.sha256(fake_firmware).hexdigest()

        def fake_invoke(command, directory, timeout):
            self.assertEqual(Path(command[1]).name, 'test_adreno_a650_raster.py')
            self.assertIn('--sqe', command)
            fixture = json.loads((directory / 'fixture.json').read_text())
            native_dir = directory / 'native' / 'readwrite'
            native_dir.mkdir(parents=True)
            (native_dir / 'render-target.bin').write_bytes(bytes.fromhex(
                fixture['expected']['full_render_target_hex']))
            child_hash = '0' * 64 if not calls else expected_hash
            calls.append(command)
            runner.write_json(native_dir / 'result.json', {
                'passed': True, 'checks': [], 'sqe_sha256': child_hash})
            return {'returncode': 0, 'timed_out': False, 'elapsed_seconds': 0}

        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            sqe = directory / 'firmware.bin'
            sqe.write_bytes(fake_firmware)
            source, out = directory / 'two.json', directory / 'comparison'
            runner.write_json(source, manifest)
            with patch.object(runner, 'invoke_native', side_effect=fake_invoke), \
                    contextlib.redirect_stdout(io.StringIO()):
                code = runner.main([
                    '--qemu', sys.executable, '--sqe', str(sqe),
                    '--sqe-sha256', expected_hash, '--cases-json', str(source),
                    '--base', str(self.base), '--out', str(out)])
            summary = json.loads((out / 'summary.json').read_text())
        self.assertEqual(code, 1)
        self.assertEqual(len(calls), 2)
        self.assertEqual(summary['execution_path'], 'original_cp_draw_handler')
        self.assertEqual(summary['sqe_firmware']['sha256'], expected_hash)
        self.assertTrue(summary['complete'])
        self.assertFalse(summary['cases'][0]['passed'])
        self.assertFalse(summary['cases'][0]['native_firmware_matches'])
        self.assertTrue(summary['cases'][0]['comparison']['full_target_match'])
        self.assertTrue(summary['cases'][1]['passed'])

    def test_timeout_is_an_actual_subprocess_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            result = runner.invoke_native(
                [sys.executable, '-c', 'import time; time.sleep(30)'],
                Path(temporary), 0.05)
        self.assertTrue(result['timed_out'])
        self.assertLess(result['returncode'], 0)


if __name__ == '__main__':
    unittest.main()
