#!/usr/bin/env python3
"""Build an isolated, complete Git-manifest-verified PMIC/MDSS candidate."""
from pathlib import Path
import base64
import hashlib
import json
import os
import subprocess
import sys
import time
import traceback

ROOT = Path('/work/qemu-mdss-b1eed-01')
OLD = Path('/work/qemu-pmic-aop-b1eed-01')
SOURCE = ROOT / 'source'
BUILD = ROOT / 'build001'
OUT = ROOT / 'attempt001'
PAYLOAD = json.loads((ROOT / 'source-payload.json').read_bytes())
OUT.mkdir(exist_ok=False)
RESULT = OUT / 'result.json'
state = {
    'schema': 'tb371fc-mdss-build-v1', 'status': 'running',
    'started_epoch': time.time(), 'steps': [], 'full_linux_guest_started': False,
    'source': PAYLOAD['source'], 'tests_expected': PAYLOAD['tests'],
}


def digest(path):
    raw = path.read_bytes()
    return {'path': str(path), 'bytes': len(raw),
            'sha256': hashlib.sha256(raw).hexdigest()}


def save():
    RESULT.write_text(json.dumps(state, indent=2) + '\n')


def git_blob(raw):
    return hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()


def file_bytes(path, mode):
    return os.readlink(path).encode() if mode == '120000' else path.read_bytes()


def check_tree():
    for entry in PAYLOAD['manifest']:
        if entry['type'] == 'commit':
            continue
        path = SOURCE / entry['path']
        assert git_blob(file_bytes(path, entry['mode'])) == entry['oid'], entry['path']


def run(name, argv, env=None):
    step = {'name': name, 'argv': argv, 'started_epoch': time.time()}
    state['steps'].append(step)
    save()
    print('RUN', name, flush=True)
    with (OUT / (name + '.log')).open('xb') as log:
        proc = subprocess.Popen(argv, cwd=SOURCE, env=env,
                                stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        step['pid'] = proc.pid
        for line in iter(proc.stdout.readline, b''):
            log.write(line)
            sys.stdout.buffer.write(line)
            sys.stdout.buffer.flush()
        proc.stdout.close()
        step['returncode'] = proc.wait()
        step['reaped'] = True
    step['ended_epoch'] = time.time()
    save()
    return step['returncode']


try:
    assert not SOURCE.exists() and not BUILD.exists()
    state['controller'] = digest(Path(__file__))
    state['payload'] = digest(ROOT / 'source-payload.json')
    state['external_controllers'] = []
    for name, encoded in PAYLOAD.get('external_scripts', {}).items():
        assert Path(name).name == name and name.endswith('.py')
        path = ROOT / name
        with path.open('xb') as f:
            f.write(base64.b64decode(encoded))
        state['external_controllers'].append(digest(path))
    protected = [OLD / 'build002/qemu-system-aarch64',
                 OLD / 'qualification003/result.json',
                 OLD / 'attempt002/result.json', OLD / 'source-identity.json']
    state['protected_inputs'] = [digest(path) for path in protected]
    old_identity = json.loads((OLD / 'source-identity.json').read_bytes())
    assert old_identity['commit'] == PAYLOAD['source']['copy_base_commit']
    for name, expected in old_identity['files'].items():
        assert digest(OLD / 'source' / name)['sha256'] == expected, name
    SOURCE.mkdir()
    copied = 0
    overlays = PAYLOAD['overlays']
    for entry in PAYLOAD['manifest']:
        if entry['type'] == 'commit':
            continue  # Same omission as git archive; identities remain in manifest.
        name, mode = entry['path'], entry['mode']
        assert not name.startswith('/') and '..' not in Path(name).parts
        raw = (base64.b64decode(overlays[name]) if name in overlays else
               file_bytes(OLD / 'source' / name, mode))
        assert git_blob(raw) == entry['oid'], 'candidate blob mismatch: ' + name
        dest = SOURCE / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        if mode == '120000':
            dest.symlink_to(raw.decode())
        else:
            with dest.open('xb') as f:
                f.write(raw)
            dest.chmod(0o755 if mode == '100755' else 0o644)
        copied += 1
    manifest_bytes = (json.dumps(PAYLOAD['manifest'], indent=2) + '\n').encode()
    (ROOT / 'source-manifest.json').write_bytes(manifest_bytes)
    state['source_manifest'] = digest(ROOT / 'source-manifest.json')
    state['source_blob_count'] = copied
    state['source_submodule_entries'] = [e for e in PAYLOAD['manifest'] if e['type'] == 'commit']
    state['source_copy_policy'] = 'only complete target Git manifest; every blob checked before copy; no inherited untracked files'
    check_tree()
    save()
    env = dict(os.environ, BUILD_DIR=str(BUILD), JOBS='2')
    if run('build', ['sh', str(SOURCE / 'tb371fc/scripts/build.sh')], env):
        raise RuntimeError('fresh QEMU build failed')
    binary = BUILD / 'qemu-system-aarch64'
    state['binary'] = digest(binary)
    if run('version', [str(binary), '--version']):
        raise RuntimeError('binary cannot load in target container')
    if run('machines', [str(binary), '-machine', 'help']):
        raise RuntimeError('machine enumeration failed')
    assert 'tb371fc' in (OUT / 'machines.log').read_text()
    for spec in PAYLOAD['tests']:
        dest = OUT / 't' / spec['name']
        dest.parent.mkdir(exist_ok=True)
        if spec.get('external'):
            assert spec['script'] in PAYLOAD['external_scripts']
            script = ROOT / spec['script']
        else:
            script = SOURCE / 'tb371fc/tests' / spec['script']
        extra = [value.replace('$SOURCE_TESTS', str(SOURCE / 'tb371fc/tests'))
                 for value in spec.get('extra_args', [])]
        rc = run(spec['name'], ['python3', '-B', str(script),
                  '--qemu', str(binary), '--out', str(dest), *extra])
        report = dest / 'result.json'
        data = json.loads(report.read_bytes()) if report.exists() else {}
        step = state['steps'][-1]
        step['report'] = digest(report) if report.exists() else None
        step['expected_groups'] = spec['expected_groups']
        step['actual_groups'] = len(data.get('checks', []))
        step['qualified'] = (rc == 0 and data.get('passed') is True and
                             len(data.get('checks', [])) == spec['expected_groups'] and
                             all(item.get('passed') is True for item in data['checks']))
        save()
    check_tree()
    state['source_blobs_unchanged'] = True
    assert digest(binary) == state['binary']
    state['binary_unchanged'] = True
    assert [digest(Path(item['path'])) for item in state['external_controllers']] == state['external_controllers']
    assert [digest(path) for path in protected] == state['protected_inputs']
    for name, expected in old_identity['files'].items():
        assert digest(OLD / 'source' / name)['sha256'] == expected, name
    state['protected_inputs_unchanged'] = True
    state['qualified_groups'] = sum(s.get('actual_groups', 0) for s in state['steps'] if s.get('qualified'))
    state['status'] = ('passed' if all(s['returncode'] == 0 and s.get('qualified', True)
                                      for s in state['steps']) else 'failed')
except BaseException as exc:
    state['status'] = 'failed'
    state['error'] = str(exc)
    state['traceback'] = traceback.format_exc()
    traceback.print_exc()
finally:
    state['ended_epoch'] = time.time()
    save()
    print('TERMINAL', state['status'], str(RESULT), flush=True)

raise SystemExit(0 if state['status'] == 'passed' else 1)
