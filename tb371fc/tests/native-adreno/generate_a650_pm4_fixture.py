#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Regenerate a650-pm4-stream.json from a UniXNU checkout.

Builds a650_pm4_stream.rs against the Rust a650-pm4 encoder of the given
checkout (drivers/a650-pm4) and records that checkout's commit and the
SHA-256 of every crate source, so a reader can tell which encoder produced
the words. With --check it compares instead of writing.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
FIXTURE = HERE / 'a650-pm4-stream.json'
HARNESS = HERE / 'a650_pm4_stream.rs'
SOURCES = ('drivers/a650-pm4/Cargo.toml', 'drivers/a650-pm4/src/lib.rs', 'drivers/a650-pm4/src/tables.rs')


def capture(unixnu):
    commit = subprocess.check_output(['git', '-C', str(unixnu), 'rev-parse', 'HEAD'], text=True).strip()
    dirty = subprocess.check_output(['git', '-C', str(unixnu), 'status', '--porcelain', '--', *SOURCES],
                                    text=True).strip()
    if dirty:
        sys.exit('encoder sources differ from the checkout commit:\n' + dirty)
    with tempfile.TemporaryDirectory() as tmp:
        project = Path(tmp) / 'stream'
        (project / 'src').mkdir(parents=True)
        (project / 'Cargo.toml').write_text(
            '[package]\nname = "a650-pm4-stream"\nversion = "0.0.0"\nedition = "2024"\npublish = false\n\n'
            '[dependencies]\na650-pm4 = { path = %s }\n\n[workspace]\n' %
            json.dumps(str(unixnu / 'drivers/a650-pm4')))
        (project / 'src/main.rs').write_text(HARNESS.read_text())
        captured = json.loads(subprocess.check_output(
            ['cargo', 'run', '--quiet', '--offline', '--manifest-path', str(project / 'Cargo.toml'),
             '--target-dir', str(Path(tmp) / 'target')], text=True))
    captured['provenance'] = {
        'producer': 'UniXNU drivers/a650-pm4: Stream::mem_write + Stream::timestamp',
        'unixnu_commit': commit,
        'sources_sha256': {s: hashlib.sha256((unixnu / s).read_bytes()).hexdigest() for s in SOURCES},
        'harness_sha256': hashlib.sha256(HARNESS.read_bytes()).hexdigest(),
        'command': 'tb371fc/tests/native-adreno/generate_a650_pm4_fixture.py --unixnu <checkout>',
    }
    return captured


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--unixnu', type=Path, required=True)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    captured = capture(args.unixnu.resolve(strict=True))
    text = json.dumps(captured, indent=2) + '\n'
    if args.check:
        stored = json.loads(FIXTURE.read_text())
        same = {k: v for k, v in stored.items() if k != 'provenance'} == \
               {k: v for k, v in captured.items() if k != 'provenance'}
        print('fixture matches the encoder' if same else 'fixture differs from the encoder')
        return 0 if same else 1
    FIXTURE.write_text(text)
    print(text, end='')
    return 0


if __name__ == '__main__':
    sys.exit(main())
