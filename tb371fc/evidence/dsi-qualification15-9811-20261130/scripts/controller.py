#!/usr/bin/env python3
"""Foreground relay for the approved B15 component-only qualification job."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

STATE = Path('/tank/shared/projects/qemu-tb371fc/.git/completeness-9811-round3')
DRIVER = '/work/qemu-completeness-9811-r3/qualification15a/qualify_dsi_integration.py'
DRIVER_SHA = '5b3061ccdf4502347e999ba045843c03926f99407a67ab05a67ecef626a7a89e'
ARGUMENTS = [
    '--build-number', '15',
    '--source-commit', '5aed42114869f2fc63906529ad12ba9572e37ba2',
    '--source-tree', 'c78eefc42b027bf80697524f07f309de89df3388',
    '--binary-sha256', 'e9193a31b5722ac392327697a5629ec11e1cb54dce8e79aabe42ad27e051c106',
    '--binary-size', '70560592',
    '--build-receipt-sha256', 'e2acf8ff0800d8c0df367ecf1843fea4d5a4a15054037e5590ad276ae69c1595',
    '--out', '/work/c9di15a',
]


def write_new(path, value):
    with path.open('x') as stream:
        json.dump(value, stream, indent=2)
        stream.write('\n')


def main():
    out = STATE / 'qualification15a.stdout'
    receipt = STATE / 'qualification15a-controller-result.json'
    progress = STATE / 'qualification15a-controller-progress.json'
    if not STATE.is_dir() or any(p.exists() for p in (out, receipt, progress)):
        raise RuntimeError('Unique qualification15a output already exists; refuse duplicate launch')
    command = ['sudo', '-n', '/usr/sbin/pct', 'exec', '102', '--',
               'docker', 'exec', 'qemu-tb371fc-dev',
               'ionice', '-c2', '-n7', 'nice', '-n10',
               'python3', '-u', '-B', DRIVER, *ARGUMENTS]
    result = {'schema': 'tb371fc-qualification15a-controller-v1',
              'started_epoch': time.time(), 'passed': False, 'command': command,
              'stdout': str(out), 'driver_sha256': DRIVER_SHA,
              'controller_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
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
                              'driver': DRIVER, 'out': '/work/c9di15a'}), flush=True)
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
