#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check the conditional VRM intersection against the retained firmware replay."""
import copy
import importlib.util
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    'replay_aop_vrm', ROOT / 'scripts/replay_aop_vrm.py')
REPLAY = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(REPLAY)
REPORT = json.loads((ROOT / 'evidence/expansion-20261123/aop-vrm-allocator-replay.json').read_text())


class StableVrmTest(unittest.TestCase):
    def test_retained_replay_intersection(self):
        rows, excluded = REPLAY.stable_vrm_rows(REPORT['variants'])
        self.assertEqual(len(rows), 58)
        self.assertEqual({row['name'] for row in excluded}, {'smpf2', 'ldof1', 'ldof3'})
        table = {row['name']: row['address'] for row in rows}
        self.assertEqual({name: table[name] for name in
                          ('ldoa2', 'ldoa12', 'ldoa18', 'ldoc5', 'bobc1')},
                         {'ldoa2': 0x40900, 'ldoa12': 0x42100,
                          'ldoa18': 0x41a00, 'ldoc5': 0x40f00, 'bobc1': 0x40500})
        self.assertEqual(table['vrm.xob'], table['lnbclka1'])

    def test_every_public_abi_field_participates(self):
        for field, value in [('address', 0x4fe00), ('priority', [1, 0]),
                             ('aux_hex', '02000000')]:
            with self.subTest(field=field):
                variants = copy.deepcopy(REPORT['variants'])
                for row in variants[1]['entries']:
                    if row['name'] == 'ldoa12':
                        row[field] = value
                rows, excluded = REPLAY.stable_vrm_rows(variants)
                self.assertNotIn('ldoa12', {row['name'] for row in rows})
                self.assertIn('ldoa12', {row['name'] for row in excluded})

    def test_missing_resource_is_excluded(self):
        variants = copy.deepcopy(REPORT['variants'])
        variants[1]['entries'] = [row for row in variants[1]['entries']
                                  if row['name'] != 'ldoa12']
        rows, excluded = REPLAY.stable_vrm_rows(variants)
        self.assertNotIn('ldoa12', {row['name'] for row in rows})
        result = next(row for row in excluded if row['name'] == 'ldoa12')
        self.assertEqual(result['reason'], 'absent-in-variant')

    def test_conflicting_duplicate_fails(self):
        variants = copy.deepcopy(REPORT['variants'])
        duplicate = copy.deepcopy(variants[0]['entries'][0])
        duplicate['priority'][0] ^= 1
        variants[0]['entries'].append(duplicate)
        with self.assertRaisesRegex(ValueError, 'Conflicting replay duplicate'):
            REPLAY.stable_vrm_rows(variants)

    def test_input_pair_and_resource_shape(self):
        with self.assertRaisesRegex(ValueError, 'replay variants'):
            REPLAY.stable_vrm_rows([REPORT['variants'][0]] * 2)
        for field, value in [('name', 'bad\0name'), ('address', 0x30000),
                             ('priority', [0]), ('aux_hex', 'xyz')]:
            with self.subTest(field=field):
                variants = copy.deepcopy(REPORT['variants'])
                variants[0]['entries'][0][field] = value
                with self.assertRaises(ValueError):
                    REPLAY.stable_vrm_rows(variants)


if __name__ == '__main__':
    unittest.main()
