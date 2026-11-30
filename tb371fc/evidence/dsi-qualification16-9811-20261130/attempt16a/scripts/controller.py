#!/usr/bin/env python3
"""Foreground relay for the separately released B16 component qualification."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

STATE = Path('/tank/shared/projects/qemu-tb371fc/.git/completeness-9811-round3/qualification16a')
ROOT = '/work/qemu-completeness-9811-r3'
DRIVER = ROOT + '/qualification16a/qualify_dsi_integration.py'
DRIVER_SHA = '9e30cbe0ce53d1974dfe614134c4070d5d7e905787a7410ea62847c15e9da7db'
OUTPUT = '/work/c9di16a'

# This fixed preflight shares the eventual driver's actual container process.
# It reads the already frozen files, then execs the unchanged reviewed driver.
BOOTSTRAP = r'''
import hashlib, json, os, stat, sys
from pathlib import Path
p = json.loads(sys.argv[1])
def read_pinned(path, expected):
    path = Path(path)
    assert path.is_file() and not path.is_symlink(), str(path)
    data = path.read_bytes()
    assert hashlib.sha256(data).hexdigest() == expected, str(path)
    return data
read_pinned(p['driver'], p['driver_sha256'])
b = json.loads(read_pinned(p['build_receipt'], p['build_receipt_sha256']))
f = json.loads(read_pinned(p['frozen_receipt'], p['frozen_receipt_sha256']))
assert b['passed'] is True and b['source_unchanged'] is True
assert isinstance(b['finished_epoch'], (int, float))
assert b['source_commit'] == p['source_commit'] and b['source_tree'] == p['source_tree']
assert b['binary'] == {'path': p['binary'], 'sha256': p['binary_sha256'], 'size': p['binary_size']}
expected = {'qemu': p['binary'], 'sha256': p['binary_sha256'], 'size': p['binary_size'],
            'source_commit': p['source_commit'], 'source_tree': p['source_tree'],
            'source_unchanged': True, 'build_receipt': p['build_receipt'],
            'build_receipt_sha256': p['build_receipt_sha256']}
assert all(f.get(k) == v for k, v in expected.items())
assert isinstance(f['frozen_epoch'], (int, float))
binary = Path(p['binary'])
s = binary.lstat()
assert stat.S_ISREG(s.st_mode) and not binary.is_symlink()
assert stat.S_IMODE(s.st_mode) == 0o555 and s.st_size == p['binary_size']
assert not os.path.lexists(p['out'])
arguments = ['--build-number', '16', '--source-commit', p['source_commit'],
             '--source-tree', p['source_tree'], '--binary-sha256', p['binary_sha256'],
             '--binary-size', str(p['binary_size']),
             '--build-receipt-sha256', p['build_receipt_sha256'], '--out', p['out']]
print(json.dumps({'qualification16a_preflight': True, 'pid': os.getpid(),
                  'source_commit': p['source_commit'], 'source_tree': p['source_tree'],
                  'binary_sha256': p['binary_sha256'],
                  'frozen_receipt_sha256': p['frozen_receipt_sha256']}), flush=True)
os.execv(sys.executable, [sys.executable, '-u', '-B', p['driver'], *arguments])
'''


def write_new(path, value):
    with path.open('x') as stream:
        json.dump(value, stream, indent=2)
        stream.write('\n')


def read_plan(expected_sha):
    if re.fullmatch('[0-9a-f]{64}', expected_sha) is None:
        raise RuntimeError('Final plan SHA must be supplied explicitly')
    path = STATE / 'final-plan.json'
    if not path.is_file() or path.is_symlink():
        raise RuntimeError('Actual B16 final plan has not been installed')
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected_sha:
        raise RuntimeError('Final plan SHA differs')
    p = json.loads(data)
    required = {'schema': 'tb371fc-qualification16a-plan-v1', 'binding_complete': True,
                'build_number': 16, 'driver': DRIVER, 'driver_sha256': DRIVER_SHA,
                'binary': ROOT + '/qemu-system-aarch64-build16', 'out': OUTPUT,
                'build_receipt': ROOT + '/build16-result.json',
                'frozen_receipt': ROOT + '/frozen-build16.json', 'suite_count': 8}
    if any(p.get(k) != v for k, v in required.items()):
        raise RuntimeError('Final plan scope, paths, or completed binding differs')
    for name, length in (('source_commit', 40), ('source_tree', 40),
                         ('binary_sha256', 64), ('build_receipt_sha256', 64),
                         ('frozen_receipt_sha256', 64)):
        if not isinstance(p.get(name), str) or re.fullmatch('[0-9a-f]{' + str(length) + '}', p[name]) is None:
            raise RuntimeError('Actual identity absent: ' + name)
    if type(p.get('binary_size')) is not int or p['binary_size'] <= 0:
        raise RuntimeError('Actual binary size absent')
    return p


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan-sha256', required=True)
    args = parser.parse_args()
    if not __debug__ or sys.flags.optimize:
        raise RuntimeError('Assertions must remain enabled')
    plan = read_plan(args.plan_sha256)
    out = STATE / 'controller.stdout'
    receipt = STATE / 'controller-result.json'
    progress = STATE / 'controller-progress.json'
    if not STATE.is_dir() or any(os.path.lexists(p) for p in (out, receipt, progress)):
        raise RuntimeError('Unique qualification16a output already exists; refuse duplicate launch')
    command = ['sudo', '-n', '/usr/sbin/pct', 'exec', '102', '--',
               'docker', 'exec', 'qemu-tb371fc-dev',
               'ionice', '-c2', '-n7', 'nice', '-n10',
               'python3', '-u', '-B', '-c', BOOTSTRAP, json.dumps(plan)]
    result = {'schema': 'tb371fc-qualification16a-controller-v1',
              'started_epoch': time.time(), 'passed': False, 'command': command,
              'stdout': str(out), 'driver_sha256': DRIVER_SHA,
              'controller_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              'plan_sha256': args.plan_sha256, 'plan': plan,
              'admission': 'Caller-provided visible tmux and agent-heavy --wait 600',
              'controller_signals_sent': False,
              'container_limits_changed': False,
              'os_guest_launched': False}
    child = None
    try:
        with out.open('xb') as log:
            child = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            result['owned_pct_client_pid'] = child.pid
            write_new(progress, result)
            print(json.dumps({'started': True, 'pid': child.pid,
                              'driver': DRIVER, 'out': OUTPUT}), flush=True)
            while True:
                data = child.stdout.read1(65536)
                if not data:
                    break
                log.write(data)
                log.flush()
                sys.stdout.buffer.write(data)
                sys.stdout.buffer.flush()
            result['exit_code'] = child.wait()
            result['pct_client_reaped'] = True
            result['passed'] = result['exit_code'] == 0
    except BaseException as error:
        # Never signal an uncertain remote job from this host relay. The frozen
        # component driver owns its bounded, PID-identity-checked failure cleanup.
        result['error'] = f'{type(error).__name__}: {error}'
        result['remote_cleanup_not_inferred'] = True
    finally:
        if child is not None:
            result['pct_client_returncode_at_record'] = child.poll()
        result['finished_epoch'] = time.time()
        if out.exists():
            with out.open('rb') as stream:
                result['stdout_sha256'] = hashlib.file_digest(stream, 'sha256').hexdigest()
        write_new(receipt, result)
    print(json.dumps({'controller_passed': result['passed'], 'receipt': str(receipt)}), flush=True)
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
