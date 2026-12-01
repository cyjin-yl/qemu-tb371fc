#!/usr/bin/env python3
"""CT102 container orchestration; run foreground under the host agent-heavy gate."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import time
import traceback

LINUX_WORK = Path('/tank/hot/tb371fc-build-20261123')
QEMU_WORK = Path('/tank/docker/doescontainer/docker/volumes/qemu-tb371fc-build/_data')
OUT = LINUX_WORK / 'r7-native-display-9811-04'
NAME = 'tb371fc-r7-native-display-9811-04'
IMAGE = 'sha256:fb12f4c02e029303b49c18dd617ee965b9506ec85a0da93f023fe0ee97970f0f'


def sha(path):
    with Path(path).open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def save(path, data):
    path.write_text(json.dumps(data, indent=2) + '\n')


def inspect_container():
    p = subprocess.run(['docker', 'inspect', NAME], capture_output=True, text=True)
    return json.loads(p.stdout)[0] if p.returncode == 0 else None


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--binary', type=Path, required=True)
    p.add_argument('--sha256', required=True)
    p.add_argument('--source-commit', required=True)
    p.add_argument('--source-tree', required=True)
    p.add_argument('--build-receipt', type=Path, required=True)
    p.add_argument('--runner-sha256', required=True)
    p.add_argument('--enable-dpu-linear', action='store_true')
    a = p.parse_args()
    result = {'started': time.time(), 'passed': False, 'container_name': NAME,
              'image': IMAGE, 'guest_started_by_this_launcher': False,
              'container_launch_attempted': False, 'launch_token': str(time.time_ns()),
              'physical_tablet_tested': False, 'forced_container_stop': False}
    child = None
    assert OUT.is_dir() and not (OUT / 'run-01').exists()
    assert not (OUT / 'launcher-result.json').exists()
    try:
        assert inspect_container() is None, 'named container already exists; no takeover'
        assert a.binary.is_relative_to(QEMU_WORK)
        assert a.build_receipt.is_relative_to(QEMU_WORK)
        receipt = json.loads(a.build_receipt.read_text())
        assert receipt['passed'] and receipt['source_unchanged']
        assert receipt['finished_epoch'] >= receipt['started_epoch']
        assert receipt['source_commit'] == a.source_commit
        assert receipt['source_tree'] == a.source_tree
        assert receipt['binary']['path'] == str(Path('/work') / a.binary.relative_to(QEMU_WORK))
        assert receipt['binary']['sha256'] == a.sha256 == sha(a.binary)
        frozen_path = QEMU_WORK / 'qemu-completeness-9811-r3/frozen-build12.json'
        frozen = json.loads(frozen_path.read_text())
        frozen_relative = Path('qemu-completeness-9811-r3/qemu-system-aarch64-build12')
        assert a.binary == QEMU_WORK / frozen_relative and not a.binary.is_symlink()
        assert frozen['qemu'] == str(Path('/work') / frozen_relative)
        assert frozen['source_commit'] == a.source_commit
        assert frozen['source_tree'] == a.source_tree
        assert frozen['sha256'] == a.sha256 and frozen['source_unchanged']
        assert frozen['build_receipt'] == str(Path('/work') / a.build_receipt.relative_to(QEMU_WORK))
        assert frozen['build_receipt_sha256'] == sha(a.build_receipt)
        binary_stat = a.binary.stat()
        assert receipt['binary']['size'] == frozen['size'] == binary_stat.st_size
        assert not binary_stat.st_mode & 0o222
        result['frozen_pin'] = frozen
        result['frozen_receipt_sha256'] = sha(frozen_path)
        result['binary_mode'] = oct(binary_stat.st_mode & 0o777)
        runner = OUT / 'r7-native-display-smoke.py'
        assert sha(runner) == a.runner_sha256
        libdir = QEMU_WORK / 'c9811-android07/lib'
        assert sha(libdir / 'libpixman-1.so.0') == '806ef6cd6ff8dace4332b8d611afe2f1c5ec0c1b743ea7ed0ebd48ed307618cd'
        subprocess.run(['docker', 'image', 'inspect', IMAGE], stdout=subprocess.DEVNULL,
                       stderr=subprocess.PIPE, check=True)
        (OUT / 'tmp').mkdir(exist_ok=False)
        command = ['docker', 'run', '--rm', '--init', '--name', NAME,
                   '--label', 'tb371fc.owner=/root',
                   '--label', 'tb371fc.scope=paired-native-display-9811',
                   '--label', 'tb371fc.launch-token=' + result['launch_token'],
                   '--network', 'none', '--read-only', '--cpus', '2',
                   '--memory', '10g', '--memory-swap', '10g', '--pids-limit', '128',
                   '--tmpfs', '/tmp:rw,nosuid,nodev,size=128m',
                   '--mount', f'type=bind,src={LINUX_WORK},dst=/work,readonly',
                   '--mount', f'type=bind,src={a.binary},dst=/qemu/qemu-system-aarch64,readonly',
                   '--mount', f'type=bind,src={libdir},dst=/opt/qemu-libs,readonly',
                   '--mount', f'type=bind,src={OUT},dst=/out',
                   '--env', 'PYTHONDONTWRITEBYTECODE=1',
                   '--env', 'LD_LIBRARY_PATH=/opt/qemu-libs', '--env', 'TMPDIR=/out/tmp',
                   IMAGE, 'ionice', '-c2', '-n7', 'nice', '-n10', 'python3', '-u',
                   '/out/r7-native-display-smoke.py', '--qemu', '/qemu/qemu-system-aarch64',
                   '--qemu-sha256', a.sha256, '--qemu-source-commit', a.source_commit,
                   '--out', '/out/run-01', '--run-seconds', '120']
        if a.enable_dpu_linear:
            command += ['--enable-dpu-linear']
        result.update({'command': command, 'binary_sha256': a.sha256,
                       'source_commit': a.source_commit, 'runner_sha256': a.runner_sha256,
                       'build_receipt_sha256': sha(a.build_receipt)})
        save(OUT / 'launch-plan.json', result)
        with (OUT / 'launcher.stdout').open('xb') as o, (OUT / 'launcher.stderr').open('xb') as e:
            child = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=o, stderr=e)
            result['docker_client_pid'] = child.pid
            result['container_launch_attempted'] = True
            for _ in range(100):
                info = inspect_container()
                if info is not None:
                    save(OUT / 'container.json', {'id': info['Id'], 'image': info['Image'],
                        'state': info['State'], 'limits': {k: info['HostConfig'][k] for k in
                          ('NanoCpus', 'Memory', 'MemorySwap', 'ReadonlyRootfs', 'NetworkMode')},
                        'mounts': info['Mounts']})
                    result['owned_container_id'] = info['Id']
                    break
                if child.poll() is not None:
                    break
                time.sleep(.1)
            result['docker_exit_code'] = child.wait(timeout=780)
            result['docker_client_reaped'] = True
        proof_path = OUT / 'run-01/result.json'
        if proof_path.exists():
            proof = json.loads(proof_path.read_text())
            result['run_receipt_sha256'] = sha(proof_path)
            result['guest_started_by_this_launcher'] = 'owned_qemu_pid' in proof
            result['userspace_passed'] = proof.get('userspace_passed', False)
            result['normal_qemu_cleanup'] = bool(proof.get('cleanup', {}).get('child_reaped') and
                proof['cleanup'].get('qemu_returncode') == 0 and
                not proof['cleanup'].get('terminate_sent') and not proof['cleanup'].get('kill_sent'))
        assert sha(a.binary) == a.sha256
        assert sha(frozen_path) == result['frozen_receipt_sha256']
        assert sha(a.build_receipt) == frozen['build_receipt_sha256']
        assert not a.binary.stat().st_mode & 0o222
        result['frozen_pin_unchanged'] = True
        result['passed'] = (result['docker_exit_code'] == 0 and
                            result.get('userspace_passed') and result.get('normal_qemu_cleanup'))
    except BaseException as error:
        result['error'] = str(error)
        result['traceback'] = traceback.format_exc()
    finally:
        info = inspect_container()
        if info is not None:
            labels = info['Config'].get('Labels') or {}
            if (result['container_launch_attempted'] and
                    labels.get('tb371fc.owner') == '/root' and
                    labels.get('tb371fc.launch-token') == result['launch_token']):
                result['forced_container_stop'] = True
                subprocess.run(['docker', 'stop', '--time', '15', NAME], capture_output=True, timeout=25)
                result['passed'] = False
        if child is not None and child.poll() is None:
            try:
                result['docker_exit_code'] = child.wait(timeout=30)
                result['docker_client_reaped'] = True
            except subprocess.TimeoutExpired:
                result['forced_docker_client_terminate'] = True
                child.terminate()
                result['docker_exit_code'] = child.wait(timeout=10)
                result['docker_client_reaped'] = True
                result['passed'] = False
        result['container_absent_after_cleanup'] = inspect_container() is None
        result['finished'] = time.time()
        save(OUT / 'launcher-result.json', result)
        print(json.dumps({k: result.get(k) for k in ('passed', 'error', 'docker_exit_code',
            'normal_qemu_cleanup', 'forced_container_stop', 'container_absent_after_cleanup')}))
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
