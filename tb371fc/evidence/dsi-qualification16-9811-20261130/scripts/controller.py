#!/usr/bin/env python3
"""Host foreground relay for the single approved qualification16b container job."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback


STATE = Path('/tank/shared/projects/qemu-tb371fc/.git/completeness-9811-round3/qualification16b')


def write_new(path, value):
    with path.open('x') as stream:
        json.dump(value, stream, indent=2, sort_keys=True)
        stream.write('\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan-sha256', required=True)
    args = parser.parse_args()
    if not __debug__ or sys.flags.optimize:
        raise RuntimeError('Assertions must stay enabled')
    raw = (STATE / 'final-plan.json').read_bytes()
    if hashlib.sha256(raw).hexdigest() != args.plan_sha256:
        raise RuntimeError('Final plan differs')
    p = json.loads(raw)
    if p['schema'] != 'tb371fc-qualification16b-plan-v1' or p['binding_complete'] is not True:
        raise RuntimeError('Actual environment binding is incomplete')
    if hashlib.sha256(Path(__file__).read_bytes()).hexdigest() != p['scripts']['controller.py']:
        raise RuntimeError('Controller differs')
    output = STATE / 'controller.stdout'
    receipt = STATE / 'controller-result.json'
    progress = STATE / 'controller-progress.json'
    if any(os.path.lexists(v) for v in (output, receipt, progress)):
        raise RuntimeError('Refusing duplicate qualification16b invocation')
    command = ['sudo', '-n', '/usr/sbin/pct', 'exec', '102', '--', 'python3', '-u', '-B',
               p['ct_stage'] + '/launch_container16b.py', '--plan', p['ct_stage'] + '/final-plan.json',
               '--plan-sha256', args.plan_sha256]
    result = {'schema': 'tb371fc-qualification16b-host-controller-v1', 'passed': False,
              'started_epoch': time.time(), 'command': command, 'plan_sha256': args.plan_sha256,
              'controller_sha256': p['scripts']['controller.py'], 'signals_sent': False,
              'admission': 'caller-owned visible tmux plus agent-heavy --wait 600', 'stdout': str(output)}
    child = None
    try:
        with output.open('xb') as log:
            child = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT)
            result['owned_pct_pid'] = child.pid
            write_new(progress, result)
            while True:
                block = child.stdout.read1(65536)
                if not block:
                    break
                log.write(block)
                log.flush()
                sys.stdout.buffer.write(block)
                sys.stdout.buffer.flush()
            result['exit_code'] = child.wait()
            result['pct_waited_and_reaped'] = True
            result['passed'] = result['exit_code'] == 0
    except BaseException:
        result['error'] = traceback.format_exc()
    finally:
        if child is not None:
            status = child.poll()
            result['pct_alive_at_record'] = status is None
            if status is not None:
                result['pct_returncode_at_record'] = child.wait()
                result['pct_waited_and_reaped'] = True
            else:
                result['pct_returncode_at_record'] = None
                result['pct_waited_and_reaped'] = False
                result['passed'] = False
        result['finished_epoch'] = time.time()
        if output.exists():
            result['stdout_sha256'] = hashlib.sha256(output.read_bytes()).hexdigest()
        write_new(receipt, result)
    print(json.dumps({'controller_passed': result['passed'], 'receipt': str(receipt)}), flush=True)
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
