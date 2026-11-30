#!/usr/bin/env python3
"""Run the exact six current DSI-related fixtures on a source-bound CI binary."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import traceback
from types import SimpleNamespace

BASE = Path('/work/qemu-integration-2d858')
SOURCE = BASE / 'dsi-source-3363'
MANIFEST = BASE / 'dsi-source-3363.json'
VERIFIER = BASE / 'dsi-verifier-3363.py'
HEAD = '3363bbdc71265f62b9fdafede03b2a346d573522'
OLD = Path('/work/qemu-completeness-9811/qemu-system-aarch64-build10')
OLD_SHA = 'e6e8b44fcb2b926df7ccf7b801dbe3187ccc06ec2bb413dcc67e60dc80d99729'

def digest(p):
    h = hashlib.sha256()
    with Path(p).open('rb') as f:
        for data in iter(lambda: f.read(1024 * 1024), b''):
            h.update(data)
    return h.hexdigest()

def put(path, value):
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(value, indent=2) + '\n')
    tmp.replace(path)

def inputs(manifest, qemu):
    hashes = {p: digest(SOURCE / p) for p in manifest['paths']}
    assert all(hashes[p] == x['sha256'] for p, x in manifest['paths'].items())
    hashes['qemu'] = digest(qemu)
    hashes['old_qemu'] = digest(OLD)
    hashes['verifier'] = digest(VERIFIER)
    hashes['source_manifest'] = digest(MANIFEST)
    return hashes

def main():
    p = argparse.ArgumentParser()
    p.add_argument('--qemu', required=True, type=Path)
    p.add_argument('--expected-sha', required=True)
    p.add_argument('--out', required=True, type=Path)
    a = p.parse_args()
    a.qemu = a.qemu.resolve(strict=True)
    a.out.mkdir(parents=True, exist_ok=False)
    r = {'source_commit': HEAD, 'production_base': 'c57e4294e98559a652789db4dc79402395bbfd83',
         'qemu_sha256': a.expected_sha, 'source_manifest_sha256': digest(MANIFEST),
         'started_epoch': time.time(), 'suites': [], 'passed': False,
         'new_native_guest_started': False, 'old_B14_negative_control_rerun': False}
    before = None
    try:
        manifest = json.loads(MANIFEST.read_text())
        assert manifest['source_commit'] == HEAD and manifest['closure_checked']
        before = inputs(manifest, a.qemu)
        assert before['qemu'] == a.expected_sha and before['old_qemu'] == OLD_SHA
        spec = importlib.util.spec_from_file_location('pinned_dsi_verifier', VERIFIER)
        v = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(v)
        for name, expected in v.ENTRY_HASHES.items():
            assert manifest['paths']['tb371fc/tests/' + name]['sha256'] == expected
        env = dict(os.environ)
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        env['DSI_HOST_SANITIZERS'] = 'address,undefined'
        for key in ('ASAN_OPTIONS', 'LSAN_OPTIONS', 'UBSAN_OPTIONS'):
            env.pop(key, None)
        suites = [
            ('legacy-reset', 'test_dsi_host_legacy_reset.py', 120),
            ('host', 'test_dsi_host.py', 360),
            ('reset', 'test_dsi_host_reset.py', 120),
            ('pll', 'test_dsi_pll_7nm.py', 300),
            ('glink', 'test_spss_glink.py', 180),
            ('ktz', 'test_ktz8866_reference.py', 240),
        ]
        for name, filename, timeout in suites:
            cmd = [sys.executable, '-B', str(SOURCE / 'tb371fc/tests' / filename),
                   '--qemu', str(a.qemu), '--out', str(a.out / name)]
            if name == 'host':
                cmd += ['--legacy-qemu', str(OLD), '--host-cc', 'cc',
                        '--cc', 'aarch64-linux-gnu-gcc']
            row = {'name': name, 'command': cmd, 'started_epoch': time.time(),
                   'timeout': False, 'runner_forced_cleanup': False}
            r['suites'].append(row)
            with (a.out / (name + '.stdout')).open('wb') as out, (a.out / (name + '.stderr')).open('wb') as err:
                child = subprocess.Popen(cmd, cwd=SOURCE, env=env, stdout=out,
                                         stderr=err, start_new_session=True)
                row['owned_wrapper_pid'] = child.pid
                try:
                    row['returncode'] = child.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    row['timeout'] = row['runner_forced_cleanup'] = True
                    os.killpg(child.pid, signal.SIGTERM)
                    try:
                        row['returncode'] = child.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        os.killpg(child.pid, signal.SIGKILL)
                        row['returncode'] = child.wait(timeout=10)
            row['elapsed_seconds'] = time.time() - row['started_epoch']
            row['stdout_sha256'] = digest(a.out / (name + '.stdout'))
            row['stderr_sha256'] = digest(a.out / (name + '.stderr'))
            put(a.out / 'controller-result.json', r)
            assert row['returncode'] == 0 and not row['timeout']
            row['qualification'] = v.verify_result(name, a.out / name,
                                                   SimpleNamespace(binary_sha256=a.expected_sha))
            row['passed'] = True
            put(a.out / 'controller-result.json', r)
            print(json.dumps({'suite': name, 'passed': True,
                              'seconds': row['elapsed_seconds'],
                              'verified': row['qualification']['verified']}), flush=True)
        r['passed'] = True
    except BaseException:
        r['error'] = traceback.format_exc()
        raise
    finally:
        r['finished_epoch'] = time.time()
        if before is not None:
            r['inputs_before'] = before
            try:
                r['inputs_after'] = inputs(json.loads(MANIFEST.read_text()), a.qemu)
                r['all_inputs_unchanged'] = before == r['inputs_after']
                r['passed'] = r['passed'] and r['all_inputs_unchanged']
            except BaseException:
                r['input_recheck_error'] = traceback.format_exc()
                r['passed'] = False
        put(a.out / 'controller-result.json', r)
    if not r['passed']:
        raise SystemExit(1)

if __name__ == '__main__':
    main()
