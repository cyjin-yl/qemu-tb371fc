#!/usr/bin/env python3
"""Host foreground relay; invoke only after acquiring the agent-heavy lease."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

STATE = Path('/tank/shared/projects/qemu-tb371fc/.git/completeness-9811-round3/native08-pr47')
LAUNCHER = '/tank/hot/tb371fc-build-20261123/r7-native-display-9811-08/launch-native08.py'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('plan-sha256', 'runner-sha256', 'launcher-sha256', 'contract-sha256'):
        parser.add_argument('--' + name, required=True)
    args = parser.parse_args()
    out = STATE / 'controller.stdout'
    receipt = STATE / 'host-result.json'
    if not STATE.is_dir() or out.exists() or receipt.exists():
        raise RuntimeError('Use the prepared unique native08 controller output; no overwrite')
    command = ['sudo', '-n', '/usr/sbin/pct', 'exec', '102', '--',
               'python3', '-B', '-u', LAUNCHER,
               '--plan-sha256', args.plan_sha256,
               '--runner-sha256', args.runner_sha256,
               '--launcher-sha256', args.launcher_sha256,
               '--contract-sha256', args.contract_sha256]
    result = {'schema': 'tb371fc-native08-controller-v1', 'started_epoch': time.time(),
              'passed': False, 'command': command, 'stdout': str(out),
              'admission': 'Caller-provided visible tmux and agent-heavy lease',
              'controller_signals_sent': False}
    child = None
    try:
        with out.open('xb') as log:
            child = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            result['owned_pct_client_pid'] = child.pid
            while True:
                data = child.stdout.read1(65536)
                if not data:
                    break
                log.write(data); log.flush()
                sys.stdout.buffer.write(data); sys.stdout.buffer.flush()
            result['exit_code'] = child.wait()
            result['pct_client_reaped'] = True
            result['passed'] = result['exit_code'] == 0
    except BaseException as error:
        # Do not signal an uncertain remote job or claim that its container vanished.
        # The CT launcher owns the 360s wait and token-scoped cleanup; retain its
        # state for the root operator if the host relay itself is interrupted.
        result['error'] = f'{type(error).__name__}: {error}'
        result['remote_cleanup_not_inferred'] = True
    finally:
        if child is not None:
            result['pct_client_returncode_at_record'] = child.poll()
        result['finished_epoch'] = time.time()
        if out.exists():
            with out.open('rb') as stream:
                result['stdout_sha256'] = hashlib.file_digest(stream, 'sha256').hexdigest()
        receipt.write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps({'controller_passed': result['passed'], 'receipt': str(receipt)}), flush=True)
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
