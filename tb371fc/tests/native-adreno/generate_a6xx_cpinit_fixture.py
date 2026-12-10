#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Regenerate a6xx-cpinit-ring.json from a UniXNU checkout.

Compiles capture_a6xx_cpinit.cpp against the NativeAdreno driver sources of
the given checkout (drivers/Adreno650, drivers/AdrenoPM4) and records that
checkout's commit and the SHA-256 of every source it compiled, so a reader
can tell which driver produced the words. With --check it compares instead
of writing.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
FIXTURE = HERE / 'a6xx-cpinit-ring.json'
SOURCES = ('drivers/Adreno650/NativeAdrenoRing.cpp', 'drivers/Adreno650/NativeAdrenoRing.h',
           'drivers/Adreno650/NativeAdrenoCpInit.cpp', 'drivers/Adreno650/NativeAdrenoCpInit.h',
           'drivers/Adreno650/NativeAdrenoIrq.cpp', 'drivers/Adreno650/NativeAdrenoIrq.h',
           'drivers/AdrenoPM4/AdrenoPM4.c', 'drivers/AdrenoPM4/AdrenoPM4.h')


def capture(unixnu):
    commit = subprocess.check_output(['git', '-C', str(unixnu), 'rev-parse', 'HEAD'], text=True).strip()
    dirty = subprocess.check_output(['git', '-C', str(unixnu), 'status', '--porcelain', '--', *SOURCES],
                                    text=True).strip()
    if dirty:
        sys.exit('driver sources differ from the checkout commit:\n' + dirty)
    with tempfile.TemporaryDirectory() as tmp:
        exe = Path(tmp) / 'capture'
        objects = []
        for source in SOURCES:
            if source.endswith('.c'):
                obj = Path(tmp) / (Path(source).stem + '.o')
                subprocess.check_call(['cc', '-std=c11', '-O1', '-c', str(unixnu / source),
                                       '-o', str(obj)])
                objects.append(str(obj))
        subprocess.check_call(['c++', '-std=c++17', '-O1', '-I', str(HERE / 'shim'),
                               '-I', str(unixnu / 'drivers/Adreno650'), '-I', str(unixnu / 'drivers/AdrenoPM4'),
                               str(HERE / 'capture_a6xx_cpinit.cpp'),
                               *[str(unixnu / s) for s in SOURCES if s.endswith('.cpp')], *objects,
                               '-o', str(exe)])
        captured = json.loads(subprocess.check_output([str(exe)], text=True))
    captured['provenance'] = {
        'producer': 'UniXNU NativeAdrenoRing::attach + NativeAdrenoCpInit::run, generation 6',
        'unixnu_commit': commit,
        'sources_sha256': {s: hashlib.sha256((unixnu / s).read_bytes()).hexdigest() for s in SOURCES},
        'harness_sha256': hashlib.sha256((HERE / 'capture_a6xx_cpinit.cpp').read_bytes()).hexdigest(),
        'command': 'tb371fc/tests/native-adreno/generate_a6xx_cpinit_fixture.py --unixnu <checkout>',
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
        print('fixture matches the driver' if same else 'fixture differs from the driver')
        return 0 if same else 1
    FIXTURE.write_text(text)
    print(text, end='')
    return 0


if __name__ == '__main__':
    sys.exit(main())
