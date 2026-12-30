#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check the Linux 7.3.11 timer fallback in paired TB371FC serial logs."""
import argparse
from pathlib import Path
import re


WARNING = ('arch_timer: [Firmware Bug]: VHE-capable CPU without EL2 '
           'virtual timer interrupt')


def check(path, el, mode):
    text = path.read_text(errors='replace')
    expected = ['Linux version 7.3.11-tb371fc']
    if el == 2:
        expected.append(WARNING)
    expected += [f'arch_timer: cp15 timer running at 19.20MHz ({mode}).',
                 'smp: Brought up 1 node, 8 CPUs',
                 f'CPU: All CPU(s) started at EL{el}']
    observed = re.findall(r'Linux version \S+|arch_timer:.*|smp: Brought up.*|'
                          r'CPU: All CPU\(s\) started.*', text)
    if observed != expected:
        raise SystemExit(f'{path}: expected {expected!r}, got {observed!r}')
    print(f'{path}: EL{el} {mode} passed')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--el2', required=True, type=Path)
    parser.add_argument('--el1', required=True, type=Path)
    args = parser.parse_args()
    check(args.el2, 2, 'hyp-phys')
    check(args.el1, 1, 'virt')
