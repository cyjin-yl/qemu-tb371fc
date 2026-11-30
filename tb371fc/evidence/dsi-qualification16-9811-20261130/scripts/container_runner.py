#!/usr/bin/env python3
"""Run the unchanged B16 qualifier inside the separately approved clean container."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import time
import traceback


DRIVER_SHA = '9e30cbe0ce53d1974dfe614134c4070d5d7e905787a7410ea62847c15e9da7db'
BASE = Path('/work/qemu-completeness-9811-r3')
PARENT = Path('/work/c16b')
OUT = PARENT / 'r'
SUITES = ['legacy-reset', 'legacy-reset-b14', 'host', 'reset', 'pll', 'glink', 'ktz', 'ps']
OPTIONS = ('ASAN_OPTIONS', 'LSAN_OPTIONS', 'UBSAN_OPTIONS')
RESOURCE_FILES = ('pids.current', 'pids.max', 'pids.peak', 'pids.events',
                  'memory.current', 'memory.max', 'memory.peak', 'memory.events',
                  'memory.swap.current', 'memory.swap.max', 'cpu.max')


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def write_new(path, value):
    with Path(path).open('x') as stream:
        json.dump(value, stream, indent=2, sort_keys=True)
        stream.write('\n')


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def read_plan(path, wanted):
    require(digest(path) == wanted, 'plan SHA differs')
    p = json.loads(Path(path).read_bytes())
    require(p['schema'] == 'tb371fc-qualification16b-plan-v1' and p['binding_complete'] is True,
            'actual environment binding is incomplete')
    require(p['driver_sha256'] == DRIVER_SHA and p['out'] == str(OUT) and
            p['output_parent'] == str(PARENT) and p['suite_order'] == SUITES,
            'qualification scope differs')
    require(p['source_commit'] == 'dc52cafc008eeba1d3e1389970a3f7b6e8529d02' and
            p['source_tree'] == 'bc64f4d0e363bed62c74bc55d0261dfb2a9758a1' and
            p['binary_sha256'] == 'd402c2564fa75eccf8f9273b0f1389ee9289cba7a0c0ab0cb1028d5e9aa1b1fd',
            'frozen B16 identity differs')
    return p


def pinned_inputs(p):
    checks = {p['driver']: p['driver_sha256'],
              p['build_receipt']: p['build_receipt_sha256'],
              p['frozen_receipt']: p['frozen_receipt_sha256'],
              p['binary']: p['binary_sha256'],
              p['inside_stage'] + '/container_runner.py': p['scripts']['container_runner.py']}
    checks.update({item['target']: item['sha256'] for item in p['libraries']})
    for path, wanted in checks.items():
        require(Path(path).is_file() and not Path(path).is_symlink(), 'nonregular input: ' + path)
        require(digest(path) == wanted, 'input SHA differs: ' + path)
    b = json.loads(Path(p['build_receipt']).read_bytes())
    f = json.loads(Path(p['frozen_receipt']).read_bytes())
    require(b['passed'] is True and b['source_unchanged'] is True and
            b['source_commit'] == p['source_commit'] and b['source_tree'] == p['source_tree'],
            'completed B16 build identity differs')
    require(b['binary'] == {'path': p['binary'], 'size': p['binary_size'], 'sha256': p['binary_sha256']},
            'B16 binary record differs')
    require(f['qemu'] == p['binary'] and f['size'] == p['binary_size'] and
            f['sha256'] == p['binary_sha256'] and f['source_commit'] == p['source_commit'] and
            f['source_tree'] == p['source_tree'] and f['source_unchanged'] is True and
            f['build_receipt'] == p['build_receipt'] and
            f['build_receipt_sha256'] == p['build_receipt_sha256'], 'freeze differs')
    s = Path(p['binary']).stat()
    require(s.st_size == p['binary_size'] and stat.S_IMODE(s.st_mode) == 0o555,
            'frozen binary size/mode differs')
    require(os.statvfs('/').f_flag & os.ST_RDONLY and
            os.statvfs('/work').f_flag & os.ST_RDONLY and
            not os.statvfs(PARENT).f_flag & os.ST_RDONLY, 'root/work/private-parent mount modes differ')
    for item in p['libraries']:
        require(os.statvfs(item['target']).f_flag & os.ST_RDONLY, 'dependency mount is writable')
    return checks


def resource_snapshot():
    values = {}
    for name in RESOURCE_FILES:
        path = Path('/sys/fs/cgroup') / name
        require(path.is_file(), 'missing cgroup counter: ' + name)
        values[name] = path.read_text()
    return {'epoch': time.time(), 'cgroup': Path('/proc/self/cgroup').read_text(), 'values': values}


def process_snapshot():
    result = []
    for path in Path('/proc').iterdir():
        if not path.name.isdigit():
            continue
        try:
            data = (path / 'stat').read_text()
            fields = data[data.rfind(')') + 2:].split()
            argv = [v.decode(errors='replace') for v in (path / 'cmdline').read_bytes().split(b'\0') if v]
        except (FileNotFoundError, ProcessLookupError):
            continue
        result.append({'pid': int(path.name), 'start_ticks': int(fields[19]),
                       'ppid': int(fields[1]), 'state': fields[0], 'threads': int(fields[17]),
                       'comm': data[data.find('(') + 1:data.rfind(')')], 'argv': argv})
    return result


def events(snapshot, name):
    return {key: int(value) for key, value in
            (line.split() for line in snapshot['values'][name].splitlines())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', required=True)
    parser.add_argument('--plan-sha256', required=True)
    args = parser.parse_args()
    require(__debug__ and sys.flags.optimize == 0, 'assertions must be enabled')
    p = read_plan(args.plan, args.plan_sha256)
    require(PARENT.is_dir() and not OUT.exists(), 'fresh output child must not exist')
    result = {'schema': 'tb371fc-qualification16b-container-v1', 'passed': False,
              'started_epoch': time.time(), 'plan_sha256': args.plan_sha256,
              'driver_sha256': DRIVER_SHA, 'controller_signals_sent': False,
              'driver_waited_and_reaped': False, 'native_os_launched': False}
    child = None
    try:
        result['inputs_before'] = pinned_inputs(p)
        result['sanitizer_environment'] = {k: {'present': k in os.environ, 'value': os.environ.get(k)} for k in OPTIONS}
        require(not any(k in os.environ for k in OPTIONS), 'sanitizer options must be absent, not erased')
        require('LD_LIBRARY_PATH' not in os.environ, 'dependency closure must not use LD_LIBRARY_PATH')
        io = subprocess.run(['ionice', '-p', str(os.getpid())], capture_output=True, text=True, check=False)
        result['priority'] = {'pid': os.getpid(), 'nice': os.getpriority(os.PRIO_PROCESS, 0),
                              'ionice_exit_code': io.returncode, 'ionice': io.stdout.strip(),
                              'ionice_stderr': io.stderr}
        require(result['priority']['nice'] == 10 and io.returncode == 0 and
                io.stdout.strip() == 'best-effort: prio 7', 'actual container priority differs')
        result['resources_before'] = resource_snapshot()
        require(result['resources_before']['values']['pids.max'].strip() == '768' and
                result['resources_before']['values']['memory.max'].strip() == '4294967296' and
                result['resources_before']['values']['memory.swap.max'].strip() == '2147483648',
                'actual cgroup caps differ')
        result['processes_before'] = process_snapshot()
        write_new(PARENT / 'container-before.json', result)
        command = [sys.executable, '-u', '-B', p['driver'], '--build-number', '16',
                   '--source-commit', p['source_commit'], '--source-tree', p['source_tree'],
                   '--binary-sha256', p['binary_sha256'], '--binary-size', str(p['binary_size']),
                   '--build-receipt-sha256', p['build_receipt_sha256'], '--out', str(OUT)]
        result['command'] = command
        with (PARENT / 'driver.stdout').open('xb') as log:
            child = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT)
            result['owned_driver_pid'] = child.pid
            while True:
                block = child.stdout.read1(65536)
                if not block:
                    break
                log.write(block)
                log.flush()
                sys.stdout.buffer.write(block)
                sys.stdout.buffer.flush()
            result['driver_exit_code'] = child.wait()
            result['driver_waited_and_reaped'] = True
        raw = (OUT / 'result.json').read_bytes()
        aggregate = json.loads(raw)
        result['aggregate_sha256'] = hashlib.sha256(raw).hexdigest()
        result['aggregate_passed'] = aggregate.get('passed')
        result['suite_results'] = [{'name': s['name'], 'passed': s['passed'], 'exit_code': s.get('exit_code')}
                                   for s in aggregate.get('suites', [])]
        result['fixture_manifest_sha256'] = digest(OUT / 'fixture-manifest.json')
        require(result['fixture_manifest_sha256'] == p['fixture_manifest_sha256'], '32 fixture input bytes differ')
        known = {(v['pid'], v['start_ticks']) for s in aggregate.get('suites', [])
                 for v in s.get('process_sampling', {}).get('observed', [])}
        # This is a new PID namespace containing only init, this wrapper and its
        # qualifier. A short read-only interval lets init reap exited orphans.
        deadline = time.monotonic() + 3
        while True:
            actual = process_snapshot()
            extras = [v for v in actual if v['pid'] not in (1, os.getpid())]
            if not extras or time.monotonic() >= deadline:
                break
            time.sleep(.05)
        result['independent_absence'] = {
            'epoch': time.time(), 'known_identity_count': len(known),
            'known_identity_remaining': [v for v in actual if (v['pid'], v['start_ticks']) in known],
            'remaining_except_init_and_wrapper': extras, 'all_processes': actual,
            'checked_before_container_exit': True, 'signals_sent': False}
        result['resources_after'] = resource_snapshot()
        result['resource_event_delta'] = {
            name: {key: value - events(result['resources_before'], name).get(key, 0)
                   for key, value in events(result['resources_after'], name).items()}
            for name in ('pids.events', 'memory.events')}
        result['inputs_after'] = pinned_inputs(p)
        require(result['inputs_after'] == result['inputs_before'], 'input binding changed')
        require(not extras and not result['independent_absence']['known_identity_remaining'], 'owned processes remain')
        require(result['resource_event_delta']['pids.events'].get('max', 0) == 0 and
                result['resource_event_delta']['memory.events'].get('oom_kill', 0) == 0,
                'container hit PID ceiling or an OOM kill during qualification')
        require(result['driver_exit_code'] == 0 and aggregate.get('passed') is True and
                [v['name'] for v in result['suite_results']] == SUITES and
                all(v['passed'] is True for v in result['suite_results']), 'original eight-suite qualification failed')
        result['passed'] = True
    except BaseException:
        result['error'] = traceback.format_exc()
    finally:
        if child is not None:
            status = child.poll()
            result['driver_alive_at_record'] = status is None
            if status is not None:
                result['driver_returncode_at_record'] = child.wait()
                result['driver_waited_and_reaped'] = True
            else:
                result['driver_returncode_at_record'] = None
                result['driver_waited_and_reaped'] = False
                result['passed'] = False
        if 'resources_after' not in result:
            try:
                result['resources_after'] = resource_snapshot()
                result['processes_after_error'] = process_snapshot()
            except BaseException:
                result['observation_error'] = traceback.format_exc()
        result['finished_epoch'] = time.time()
        write_new(PARENT / 'container-result.json', result)
    print(json.dumps({'container_qualification_passed': result['passed'],
                      'receipt': str(PARENT / 'container-result.json')}), flush=True)
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
