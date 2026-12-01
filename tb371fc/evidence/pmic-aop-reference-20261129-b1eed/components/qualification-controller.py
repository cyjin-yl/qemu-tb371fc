#!/usr/bin/env python3
"""Qualify one unchanged fresh binary with corrected PMIC test invocation."""
from pathlib import Path
import hashlib
import json
import os
import subprocess
import sys
import time
import traceback

ROOT = Path('/work/qemu-pmic-aop-b1eed-01')
OUT = ROOT / 'qualification003'
SOURCE = ROOT / 'source'
BINARY = ROOT / 'build002/qemu-system-aarch64'
RESULT = OUT / 'result.json'
assert not RESULT.exists()
EXPECTED = '9a5a5985965835dfbf47481426dc813596d964c54a7da95e7e6fa4e13f369ea5'
state = {'schema': 'tb371fc-pmic-aop-qualification-v1', 'status': 'running',
         'started': time.time(), 'full_linux_guest_started': False,
         'scope': '11 PMIC groups plus 69 unchanged same-binary AOP/SPMI groups',
         'tests': []}
protected = {}


def identity(path):
    data = path.read_bytes()
    return {'path': str(path), 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}


def protect(path):
    current = identity(path)
    previous = protected.setdefault(str(path), current)
    assert current == previous, str(path)
    return current


def save():
    RESULT.write_text(json.dumps(state, indent=2) + '\n')


def checked_report(path, count, script):
    item = protect(path)
    data = json.loads(path.read_text())
    assert data['passed'] is True and len(data['checks']) == count
    assert all(check['passed'] is True for check in data['checks'])
    assert data['qemu_sha256'] == EXPECTED
    assert data['test_sha256'] == protect(script)['sha256']
    state['tests'].append({'report': item, 'script': protect(script), 'groups': count,
                           'same_binary_sha256': data['qemu_sha256'], 'passed': True})
    return data


try:
    state['controller'] = protect(Path(__file__))
    state['source_binding'] = protect(OUT / 'source-identity.json')
    binding = json.loads((OUT / 'source-identity.json').read_text())
    state['source'] = binding
    assert binding['compiled']['commit'] == 'fa91c24b84947179a114abc7921f969011fe90bd'
    assert binding['compiled']['tree'] == 'b4507932aff69027c1323ae9e49660f3632ddd7c'
    assert binding['qualification_change_paths'] == ['tb371fc/tests/test_pm8150_io.py']
    for name, digest in binding['compiled']['files'].items():
        assert protect(SOURCE / name)['sha256'] == digest, name
    state['binary'] = protect(BINARY)
    assert state['binary']['sha256'] == EXPECTED
    old_result = ROOT / 'attempt002/result.json'
    state['retained_attempt002'] = protect(old_result)
    old = json.loads(old_result.read_text())
    assert old['status'] == 'failed' and old['binary'] == state['binary']
    assert old['source_files_unchanged'] is True and old['binary_unchanged'] is True
    steps = {step['name']: step for step in old['steps']}
    assert steps['build']['returncode'] == steps['version']['returncode'] == steps['machines']['returncode'] == 0
    assert steps['pmic']['returncode'] == 1 and steps['pmic']['qualified'] is False
    for name, script, count in [('aop-image', 'test_aop_load_state.py', 13),
                                 ('aop-old', 'test_aop_reference.py', 30),
                                 ('spmi-old', 'test_spmi_pmic_arb.py', 26)]:
        step = steps[name]
        assert step['qualified'] is True and step['returncode'] == 0 and step['reaped'] is True
        assert step['argv'][step['argv'].index('--qemu') + 1] == str(BINARY)
        path = ROOT / 'attempt002/t' / name / 'result.json'
        assert protect(path) == step['report']
        checked_report(path, count, SOURCE / 'tb371fc/tests' / script)
    script = OUT / 'suite/test_pm8150_io.py'
    assert protect(script)['sha256'] == binding['qualification']['files']['tb371fc/tests/test_pm8150_io.py']
    assert protect(script)['sha256'] == 'c99ee9df0c4f15c8c4d018669f27ab0728c2b0953a8daa1760ceb94d54021e73'
    argv = ['python3', '-B', str(script), '--qemu', str(BINARY), '--out', str(OUT / 'pmic')]
    env = dict(os.environ, PYTHONPATH=str(SOURCE / 'tb371fc/tests'))
    state['command'] = {'argv': argv, 'pythonpath': env['PYTHONPATH']}
    save()
    with (OUT / 'pmic.log').open('xb') as log:
        process = subprocess.Popen(argv, env=env, cwd=SOURCE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        state['command']['pid'] = process.pid
        for line in iter(process.stdout.readline, b''):
            log.write(line)
            sys.stdout.buffer.write(line)
            sys.stdout.buffer.flush()
        process.stdout.close()
        state['command']['returncode'] = process.wait()
        state['command']['reaped'] = True
    assert state['command']['returncode'] == 0, 'PMIC corrected suite failed'
    data = checked_report(OUT / 'pmic/result.json', 11, script)
    rejects = data['checks'][-1]['rejected_migration_directions']
    assert len(rejects) == 2
    assert [(r['source_io_reference'], r['destination_io_reference']) for r in rejects] == [(True, False), (False, True)]
    assert all(r['incoming_migration_rejected'] is True and r['destination_exit'] not in (None, 0) for r in rejects)
    state['pmic_rejected_migrations'] = rejects
    state['qualified_groups'] = sum(item['groups'] for item in state['tests'])
    assert state['qualified_groups'] == 80
    leftovers = []
    for proc in Path('/proc').iterdir():
        if not proc.name.isdigit():
            continue
        try:
            command = (proc / 'cmdline').read_bytes().split(b'\0')
            if command and command[0] == str(BINARY).encode():
                leftovers.append(int(proc.name))
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            pass
    state['owned_qemu_pids_remaining'] = leftovers
    assert not leftovers, 'owned QEMU processes remain'
    for path, item in protected.items():
        assert identity(Path(path)) == item, path
    state['protected_inputs_unchanged'] = True
    state['binary_unchanged'] = True
    state['status'] = 'passed'
except BaseException as error:
    state['status'] = 'failed'
    state['error'] = repr(error)
    state['traceback'] = traceback.format_exc()
    traceback.print_exc()
finally:
    state['protected_inputs'] = list(protected.values())
    state['ended'] = time.time()
    save()
    print('TERMINAL', state['status'], str(RESULT), flush=True)

raise SystemExit(0 if state['status'] == 'passed' else 1)
