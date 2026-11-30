#!/usr/bin/env python3
"""CT102-only native05 launcher. Caller owns tmux and agent-heavy admission."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import selectors
import stat
import subprocess
import sys
import time
import traceback

LINUX_WORK = Path('/tank/hot/tb371fc-build-20261123')
QEMU_WORK = Path('/tank/docker/doescontainer/docker/volumes/qemu-tb371fc-build/_data')
OUT = LINUX_WORK / 'r7-native-display-9811-06'
NAME = 'tb371fc-r7-native-display-9811-06'
IMAGE = 'sha256:fb12f4c02e029303b49c18dd617ee965b9506ec85a0da93f023fe0ee97970f0f'
PUBLIC_COMMIT = '80804ea5b979c6af7ac77c94dd65d0b90cf31816'
SOURCE = '97a1ee494e356b5f78284ab29cc2c46265a7a1a5'
BINARY_SHA = '2ee5ec214b6011fed2c42db12041b9af8feaf129317cee02d04123297d42f5db'
BUILD_SHA = '1a43254ef141f524c84a2943dcd0ac1f8ddcd42904d2989cf3dd9689c24fb225'
PUBLIC_ARGV_SHA = '4811a01c9683954fa4a968be3925476559ce274b92130dfd15b7f9a6a5a2cb71'
PUBLIC_NATIVE_SHA = 'f92cee0a8f8b913e1fe3be57effec016743845b6779e37c2d81ef6e25ccb0823'


def require(value, message):
    if not value:
        raise RuntimeError(message)


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def save(path, value):
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(json.dumps(value, indent=2) + '\n')
    temporary.replace(path)


def identity(path):
    st = Path(path).stat()
    return {'bytes': st.st_size, 'mtime_ns': st.st_mtime_ns,
            'ctime_ns': st.st_ctime_ns, 'device': st.st_dev, 'inode': st.st_ino}


def ct_path(path):
    relative = Path(path).relative_to('/work')
    require('..' not in relative.parts, 'unsafe path in production pin')
    return QEMU_WORK / relative


def inspect_container():
    result = subprocess.run(['docker', 'inspect', NAME], capture_output=True,
                            text=True, timeout=10)
    if result.returncode == 0:
        values = json.loads(result.stdout)
        require(len(values) == 1 and values[0]['Name'] == '/' + NAME,
                'unexpected exact-container inspection')
        return values[0]
    missing = result.stderr.casefold()
    if result.returncode == 1 and (('no such object: ' + NAME) in missing or
                                   ('no such container: ' + NAME) in missing):
        return None
    raise RuntimeError('Docker inspection failed: ' + result.stderr.strip())


def verify_production(plan):
    pin = plan['production']
    expected = {'profile': 'pr97-native01-reference', 'source_commit': SOURCE,
                'qemu': '/work/continue-91bf/artifacts/qemu-system-aarch64-97a1ee49',
                'sha256': BINARY_SHA, 'size': 70488808,
                'build_receipt': '/work/continue-91bf/build-result.json',
                'build_receipt_sha256': BUILD_SHA,
                'archive_receipt': '/work/continue-91bf/native-binary-archive.json',
                'archive_receipt_sha256': 'ada084b1680f955d3ecfcd69190de9feaaff8df562b1cbdcd2a4fcdac7a538ea'}
    require(pin == expected, 'plan must bind the reviewed original PR97 identity exactly')
    binary, build_path, archive_path = (ct_path(pin[x]) for x in
                                        ('qemu', 'build_receipt', 'archive_receipt'))
    for path in (binary, build_path, archive_path):
        require(path.is_file() and not path.is_symlink(), 'missing or non-regular pin: ' + str(path))
    st = binary.stat()
    require(stat.S_ISREG(st.st_mode) and stat.S_IMODE(st.st_mode) == 0o555,
            'original QEMU archive must be a read-only executable with mode 0555')
    require(st.st_size == pin['size'] and sha(binary) == BINARY_SHA, 'archived binary differs')
    require(sha(build_path) == BUILD_SHA, 'original build receipt SHA differs')
    build = json.loads(build_path.read_text())
    require(build['exit_code'] == 0 and build['source_unchanged'] is True,
            'original build is not qualified')
    require(build['finished'] >= build['started'], 'original build is unfinished')
    require(build['source'] == SOURCE, 'original build source differs')
    require(build['binary'] == '/work/continue-91bf/build/qemu-system-aarch64' and
            build['sha256'] == BINARY_SHA and build['bytes'] == pin['size'],
            'original build binary identity differs')
    # The build path was later reused. Only the separately archived, hash-matched
    # executable is mounted; this authentic receipt's original path is not run.
    require(sha(archive_path) == pin['archive_receipt_sha256'], 'archive receipt SHA differs')
    archive = json.loads(archive_path.read_text())
    require(archive == {'source_commit': SOURCE, 'archive': pin['qemu'],
                        'sha256': BINARY_SHA, 'bytes': pin['size']},
            'original archive identity differs')
    return {'binary': str(binary), 'binary_identity': identity(binary),
            'binary_sha256': sha(binary), 'binary_mode': oct(stat.S_IMODE(st.st_mode)),
            'build_receipt_sha256': sha(build_path), 'build': build,
            'archive_receipt_sha256': sha(archive_path), 'archive': archive}


def check_inputs(plan):
    values = {}
    for role, item in plan['inputs'].items():
        path = Path(item['host_path'])
        require(path.is_relative_to(LINUX_WORK) and path.is_file() and not path.is_symlink(),
                'input must be an identified regular Linux artifact: ' + role)
        actual = identity(path)
        require(actual == item['expected_stat'], 'input stat identity differs: ' + role)
        value = {'path': str(path), 'stat': actual, 'fresh_full_hash': role != 'rootfs'}
        if role == 'rootfs':
            value['historical_sha256'] = item['sha256']
        else:
            value['sha256'] = sha(path)
            require(value['sha256'] == item['sha256'], 'input hash differs: ' + role)
        values[role] = value
    return {'inputs': values, 'rootfs_fresh_full_hash': False, 'checked_epoch': time.time()}


def tee_process(child, log, result):
    """Keep Docker stdout visible while retaining a finite launcher wait."""
    end = time.monotonic() + 360
    selector = selectors.DefaultSelector()
    selector.register(child.stdout, selectors.EVENT_READ)
    eof = False
    try:
        while not eof or child.poll() is None:
            require(time.monotonic() < end, 'Docker command exceeded launcher bound')
            for key, _ in selector.select(.25):
                data = os.read(key.fileobj.fileno(), 65536)
                if not data:
                    selector.unregister(key.fileobj)
                    eof = True
                    continue
                log.write(data); log.flush()
                sys.stdout.buffer.write(data); sys.stdout.buffer.flush()
            if eof and child.poll() is None:
                time.sleep(.1)
        result['docker_exit_code'] = child.wait(timeout=1)
        result['docker_client_reaped'] = True
    finally:
        selector.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan-sha256', required=True)
    parser.add_argument('--runner-sha256', required=True)
    parser.add_argument('--launcher-sha256', required=True)
    args = parser.parse_args()
    require(__debug__ and sys.flags.optimize == 0, 'Python assertions must be enabled')
    require(sha(__file__) == args.launcher_sha256, 'launcher identity differs')
    require(OUT.is_dir() and not (OUT / 'launcher-result.json').exists() and
            not (OUT / 'result.json').exists() and not (OUT / 'runtime').exists(),
            'independent native05 output must not contain a previous run')
    result = {'schema': 'tb371fc-native05-launcher-v1', 'started_epoch': time.time(),
              'passed': False, 'container_name': NAME, 'launch_token': str(time.time_ns()),
              'container_launch_attempted': False, 'guest_started_by_this_launcher': False,
              'forced_container_stop': False, 'forced_docker_client_terminate': False,
              'forced_docker_client_kill': False, 'errors': [], 'physical_tablet_tested': False}
    child = None
    plan = before = None
    try:
        require(inspect_container() is None, 'named container already exists; no takeover')
        require(sha(OUT / 'native05-plan.json') == args.plan_sha256, 'plan identity differs')
        require(sha(OUT / 'observe.py') == args.runner_sha256, 'runner identity differs')
        require(sha(OUT / 'pr97-native-argv.json') == PUBLIC_ARGV_SHA, 'public argv copy differs')
        require(sha(OUT / 'pr97-native-linux.json') == PUBLIC_NATIVE_SHA, 'public receipt copy differs')
        plan = json.loads((OUT / 'native05-plan.json').read_text())
        baseline = json.loads((OUT / 'pr97-native-argv.json').read_text())
        public = json.loads((OUT / 'pr97-native-linux.json').read_text())
        require(plan['public_evidence_commit'] == PUBLIC_COMMIT, 'wrong public baseline')
        require(plan['reference_argv'] == baseline['argv'], 'reference argv is not exact PR97')
        require(len(plan['argv']) == len(baseline['argv']), 'guest argv length differs')
        differences = {i for i, pair in enumerate(zip(plan['argv'], baseline['argv'])) if pair[0] != pair[1]}
        require(differences == {0, 18, 22, 38}, 'unapproved guest argument difference')
        expected_changes = {0: '/qemu/qemu-system-aarch64', 18: 'file:/out/runtime/serial.log',
                            22: 'unix:/tmp/qemu-native-9811-06/m,server=on,wait=off',
                            38: '/out/runtime/mmio.log'}
        require(all(plan['argv'][i] == v for i, v in expected_changes.items()), 'private namespace differs')
        require(set(plan['inputs']) == {'kernel', 'initrd', 'dtb', 'rootfs'}, 'input set differs')
        for role, item in plan['inputs'].items():
            require(item['sha256'] == public['input_identity'][role]['sha256'] and
                    item['bytes'] == public['input_identity'][role]['bytes'], 'public input identity differs')
        require(plan['observation_seconds'] == 240 and plan['poll_seconds'] == .5 and
                plan['log_limit_bytes'] == 64 * 1024 * 1024, 'observation bounds differ')
        before = verify_production(plan)
        result['production_before'] = before
        result['input_before'] = check_inputs(plan)
        plan['input_preflight'] = result['input_before']
        plan['observer_sha256'] = args.runner_sha256
        libdir = QEMU_WORK / 'c9811-android07/lib'
        require(sha(libdir / 'libpixman-1.so.0') ==
                '806ef6cd6ff8dace4332b8d611afe2f1c5ec0c1b743ea7ed0ebd48ed307618cd', 'pixman differs')
        image = subprocess.run(['docker', 'image', 'inspect', IMAGE], capture_output=True,
                               text=True, timeout=10, check=True)
        require(json.loads(image.stdout)[0]['Id'] == IMAGE, 'runtime image differs')
        save(OUT / 'sealed-plan.json', plan)
        (OUT / 'tmp').mkdir(exist_ok=False)
        command = ['docker', 'run', '--rm', '--init', '--name', NAME,
                   '--label', 'tb371fc.owner=/root', '--label', 'tb371fc.scope=pr97-native05-linux',
                   '--label', 'tb371fc.launch-token=' + result['launch_token'],
                   '--network', 'none', '--read-only', '--cpus', '2',
                   '--memory', '10g', '--memory-swap', '10g', '--pids-limit', '128',
                   '--tmpfs', '/tmp:rw,nosuid,nodev,size=512m',
                   '--mount', 'type=bind,src=' + before['binary'] + ',dst=/qemu/qemu-system-aarch64,readonly',
                   '--mount', f'type=bind,src={libdir},dst=/opt/qemu-libs,readonly',
                   '--mount', f'type=bind,src={OUT},dst=/out']
        for item in plan['inputs'].values():
            command += ['--mount', 'type=bind,src=' + item['host_path'] + ',dst=' + item['runtime_path'] + ',readonly']
        command += ['--env', 'PYTHONDONTWRITEBYTECODE=1', '--env', 'PYTHONNOUSERSITE=1',
                    '--env', 'PYTHONOPTIMIZE=0', '--env', 'LC_ALL=C',
                    '--env', 'LD_LIBRARY_PATH=/opt/qemu-libs', '--env', 'TMPDIR=/tmp/qemu-native-9811-06',
                    IMAGE, 'ionice', '-c2', '-n7', 'nice', '-n10', 'python3', '-B', '-u', '/out/observe.py']
        result.update(command=command, plan_sha256=args.plan_sha256,
                      runner_sha256=args.runner_sha256, launcher_sha256=args.launcher_sha256,
                      sealed_plan_sha256=sha(OUT / 'sealed-plan.json'))
        save(OUT / 'launch-plan.json', result)
        with (OUT / 'docker.stdout').open('xb') as log:
            child = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0)
            result['docker_client_pid'] = child.pid
            result['container_launch_attempted'] = True
            # A single bounded capture; final token inspection remains authoritative.
            time.sleep(.5)
            info = inspect_container()
            if info is not None:
                require((info['Config'].get('Labels') or {}).get('tb371fc.launch-token') ==
                        result['launch_token'], 'container launch token differs')
                result['owned_container_id'] = info['Id']
                save(OUT / 'container.json', {'id': info['Id'], 'image': info['Image'],
                    'state': info['State'], 'limits': {k: info['HostConfig'][k] for k in
                        ('NanoCpus', 'Memory', 'MemorySwap', 'ReadonlyRootfs', 'NetworkMode', 'PidsLimit')},
                    'mounts': info['Mounts']})
            tee_process(child, log, result)
        receipt = json.loads((OUT / 'result.json').read_text())
        result['run_receipt_sha256'] = sha(OUT / 'result.json')
        result['guest_started_by_this_launcher'] = 'owned_pid' in receipt
        result['serial_boot_success'] = receipt.get('serial_boot_success', False)
        result['strict_80_module_verifier'] = receipt.get('strict_80_module_verifier')
        result['normal_qmp_cleanup'] = receipt.get('normal_qmp_cleanup', False)
        result['runtime_passed'] = receipt.get('passed', False)
    except BaseException as error:
        result['error'] = f'{type(error).__name__}: {error}'
        result['traceback'] = traceback.format_exc()
    finally:
        try:
            info = inspect_container()
            if info is not None:
                labels = info['Config'].get('Labels') or {}
                if result['container_launch_attempted'] and labels.get('tb371fc.owner') == '/root' and \
                        labels.get('tb371fc.launch-token') == result['launch_token']:
                    result['forced_container_stop'] = True
                    stopped = subprocess.run(['docker', 'stop', '--time', '15', info['Id']],
                                             capture_output=True, text=True, timeout=25)
                    result['forced_container_stop_result'] = {'returncode': stopped.returncode,
                        'stdout': stopped.stdout, 'stderr': stopped.stderr}
                else:
                    result['errors'].append('Exact named container is not owned by this launch token; untouched')
            if child is not None and child.poll() is None:
                try:
                    result['docker_exit_code'] = child.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    result['forced_docker_client_terminate'] = True
                    child.terminate()
                    try:
                        result['docker_exit_code'] = child.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        result['forced_docker_client_kill'] = True
                        child.kill(); result['docker_exit_code'] = child.wait(timeout=5)
                result['docker_client_reaped'] = True
            elif child is not None:
                result['docker_exit_code'] = child.wait(timeout=1)
                result['docker_client_reaped'] = True
            result['container_absent_after_cleanup'] = inspect_container() is None
        except BaseException as error:
            result['errors'].append(f'Container cleanup verification: {type(error).__name__}: {error}')
            result['container_absent_after_cleanup'] = False
        if plan is not None and before is not None:
            try:
                result['production_after'] = verify_production(plan)
                result['production_unchanged'] = result['production_after'] == before
                result['input_after'] = check_inputs(plan)
                result['inputs_unchanged'] = result['input_after']['inputs'] == result['input_before']['inputs']
                require(sha(OUT / 'native05-plan.json') == args.plan_sha256 and
                        sha(OUT / 'observe.py') == args.runner_sha256, 'observation source changed')
            except BaseException as error:
                result['errors'].append(f'Post-verification: {type(error).__name__}: {error}')
        result['passed'] = bool(result.get('runtime_passed') and result.get('normal_qmp_cleanup') and
            result.get('serial_boot_success') and result.get('docker_exit_code') == 0 and
            result.get('docker_client_reaped') and result.get('container_absent_after_cleanup') and
            result.get('production_unchanged') and result.get('inputs_unchanged') and not result.get('error') and
            not result['errors'] and not result['forced_container_stop'] and
            not result['forced_docker_client_terminate'] and not result['forced_docker_client_kill'])
        result['finished_epoch'] = time.time()
        save(OUT / 'launcher-result.json', result)
        print(json.dumps({k: result.get(k) for k in ('passed', 'error', 'serial_boot_success',
            'normal_qmp_cleanup', 'docker_exit_code', 'container_absent_after_cleanup', 'errors')}), flush=True)
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
