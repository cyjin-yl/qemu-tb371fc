#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Compile ordinary C datapaths; this does not execute QEMU or a guest."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--cc', default='cc')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    sources = [root / 'hw/display/qcom-dpu-linear-core.c',
               root / 'hw/display/qcom-dpu-sspp.c',
               root / 'tb371fc/tests/fixtures/dpu-linear-core.c']
    binary = args.out / 'dpu-linear-core'
    command = [args.cc, '-std=c11', '-O1', '-g', '-Wall', '-Wextra', '-Werror',
               '-Wno-unused-parameter', '-fsanitize=undefined',
               '-fno-sanitize-recover=all', '-DQCOM_DPU_LINEAR_STANDALONE',
               '-DQCOM_DPU_SSPP_STANDALONE', '-I' + str(root / 'include'),
               *map(str, sources), '-o', str(binary)]
    report = {'passed': False, 'qemu_executed': False, 'guest_executed': False,
              'command': command, 'source_sha256': {
                  str(p.relative_to(root)): sha(p) for p in sources + [
                      root / 'include/hw/display/qcom-dpu-linear.h',
                      root / 'include/hw/display/qcom-dpu-sspp.h']}}
    try:
        build = subprocess.run(command, text=True, capture_output=True, timeout=60)
        (args.out / 'build.stdout').write_text(build.stdout)
        (args.out / 'build.stderr').write_text(build.stderr)
        build.check_returncode()
        run = subprocess.run([str(binary)], text=True, capture_output=True, timeout=30)
        (args.out / 'run.stdout').write_text(run.stdout)
        (args.out / 'run.stderr').write_text(run.stderr)
        run.check_returncode()
        report['checks'] = run.stdout.splitlines()
        assert len(report['checks']) == 17 and len(set(report['checks'])) == 17
        assert not run.stderr, run.stderr
        report.update(passed=True, binary_sha256=sha(binary))
    finally:
        (args.out / 'result.json').write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps({'passed': True, 'checks': len(report['checks'])}))


if __name__ == '__main__':
    main()
