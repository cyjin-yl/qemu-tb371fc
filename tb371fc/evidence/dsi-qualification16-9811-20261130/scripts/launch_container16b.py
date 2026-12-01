#!/usr/bin/env python3
"""CT102 launcher: create/inspect an owned clean container, attach, reap, and remove without force."""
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


NAME = 'tb371fc-qualification16b-9811'
OWNER = 'tb371fc-completeness-9811-r3'
WORK = '/tank/docker/doescontainer/docker/volumes/qemu-tb371fc-build/_data'
OUT_PARENT = Path(WORK) / 'c16b'


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def write_new(path, value):
    with Path(path).open('x') as stream:
        json.dump(value, stream, indent=2, sort_keys=True)
        stream.write('\n')


def run(argv, steps):
    p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True)
    record = {'argv': argv, 'owned_pid': p.pid, 'waited_and_reaped': False,
              'signals_sent': False}
    steps.append(record)
    try:
        stdout, stderr = p.communicate()
        record.update(stdout=stdout, stderr=stderr, exit_code=p.wait(), waited_and_reaped=True)
    finally:
        status = p.poll()
        record['alive_at_record'] = status is None
        if status is not None:
            record['exit_code'] = p.wait()
            record['waited_and_reaped'] = True
    return subprocess.CompletedProcess(argv, record['exit_code'], record['stdout'], record['stderr'])


def inspect(steps):
    p = run(['docker', 'inspect', NAME], steps)
    if p.returncode == 0:
        objects = json.loads(p.stdout)
        require(len(objects) == 1, 'ambiguous container identity')
        return objects[0]
    lower = p.stderr.casefold()
    if p.returncode == 1 and any(s + NAME.casefold() in lower for s in ('no such object: ', 'no such container: ')):
        return None
    raise RuntimeError('container inspection failed: ' + p.stderr)


def own(obj, p, container_id):
    require(obj['Id'] == container_id and obj['Name'] == '/' + NAME and
            obj['Config']['Labels'].get('tb371fc.owner') == OWNER and
            obj['Config']['Labels'].get('tb371fc.token') == p['token'], 'container ownership differs')


def inspect_contract(obj, p):
    h = obj['HostConfig']
    require(obj['Image'] == p['image_id'], 'runtime image differs')
    require(h['Init'] is True and h['ReadonlyRootfs'] is True and h['NetworkMode'] == 'none' and
            h['NanoCpus'] == 4000000000 and h['Memory'] == 4294967296 and
            h['MemorySwap'] == 6442450944 and h['PidsLimit'] == 768, 'container caps differ')
    mounts = {m['Destination']: m for m in obj['Mounts'] if m['Type'] == 'bind'}
    other_mounts = [m for m in obj['Mounts'] if m['Type'] != 'bind']
    require(all(m['Type'] == 'tmpfs' and m['Destination'] == '/tmp' for m in other_mounts) and
            h['Tmpfs'] == {'/tmp': 'rw,nosuid,nodev,size=536870912'}, 'unexpected tmpfs mount')
    desired = {'/work': (WORK, False), '/work/c16b': (str(OUT_PARENT), True)}
    desired.update({v['target']: (v['ct_path'], False) for v in p['libraries']})
    require(set(mounts) == set(desired), 'unexpected or missing bind mounts')
    for destination, (source, writable) in desired.items():
        m = mounts[destination]
        require(m['Type'] == 'bind' and m['Source'] == source and m['RW'] is writable,
                'mount differs: ' + destination)
    env = {v.split('=', 1)[0]: v.split('=', 1)[1] for v in obj['Config']['Env'] if '=' in v}
    require(not any(k in env for k in ('ASAN_OPTIONS', 'LSAN_OPTIONS', 'UBSAN_OPTIONS', 'LD_LIBRARY_PATH')),
            'unexpected sanitizer or loader environment')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', required=True)
    parser.add_argument('--plan-sha256', required=True)
    args = parser.parse_args()
    require(__debug__ and sys.flags.optimize == 0, 'assertions must be enabled')
    require(digest(args.plan) == args.plan_sha256, 'plan SHA differs')
    p = json.loads(Path(args.plan).read_bytes())
    require(p['binding_complete'] is True and p['schema'] == 'tb371fc-qualification16b-plan-v1', 'environment not bound')
    require(p['container_name'] == NAME and p['ct_work'] == WORK and
            p['ct_output_parent'] == str(OUT_PARENT) and p['out'] == '/work/c16b/r', 'private namespace differs')
    require(OUT_PARENT.is_dir() and not OUT_PARENT.is_symlink() and not list(OUT_PARENT.iterdir()),
            'exclusive empty output parent required')
    result = {'schema': 'tb371fc-qualification16b-container-launcher-v1', 'passed': False,
              'started_epoch': time.time(), 'plan_sha256': args.plan_sha256,
              'container': NAME, 'steps': [], 'signals_sent': False,
              'force_remove_used': False, 'limits_of_existing_containers_changed': False}
    child = None
    created_id = None
    try:
        for name, wanted in p['scripts'].items():
            require(digest(Path(p['ct_stage']) / name) == wanted, 'staged script differs: ' + name)
        require(digest(p['environment_manifest_ct']) == p['environment_manifest_sha256'], 'environment manifest differs')
        for lib in p['libraries']:
            require(Path(lib['ct_path']).is_file() and not Path(lib['ct_path']).is_symlink() and
                    Path(lib['ct_path']).stat().st_size == lib['size'] and
                    stat.S_IMODE(Path(lib['ct_path']).stat().st_mode) == 0o444 and
                    digest(lib['ct_path']) == lib['sha256'],
                    'pinned library differs')
        require(inspect(result['steps']) is None, 'container name already exists; never adopt it')
        image = run(['docker', 'image', 'inspect', p['image_id']], result['steps'])
        require(image.returncode == 0 and json.loads(image.stdout)[0]['Id'] == p['image_id'], 'fixed image unavailable')
        command = ['docker', 'create', '--name', NAME, '--label', 'tb371fc.owner=' + OWNER,
                   '--label', 'tb371fc.token=' + p['token'], '--init', '--network', 'none', '--read-only',
                   '--cpus', '4', '--memory', '4294967296', '--memory-swap', '6442450944', '--pids-limit', '768',
                   '--tmpfs', '/tmp:rw,nosuid,nodev,size=536870912',
                   '--mount', 'type=bind,source=' + WORK + ',target=/work,readonly',
                   '--mount', 'type=bind,source=' + str(OUT_PARENT) + ',target=/work/c16b']
        for lib in p['libraries']:
            command += ['--mount', 'type=bind,source=' + lib['ct_path'] + ',target=' + lib['target'] + ',readonly']
        command += [p['image_id'], 'ionice', '-c2', '-n7', 'nice', '-n10', 'python3', '-u', '-B',
                    p['inside_stage'] + '/container_runner.py', '--plan', p['inside_stage'] + '/final-plan.json',
                    '--plan-sha256', args.plan_sha256]
        result['create_command'] = command
        created = run(command, result['steps'])
        require(created.returncode == 0, 'docker create failed')
        created_id = created.stdout.strip()
        result['created_id'] = created_id
        obj = inspect(result['steps'])
        own(obj, p, created_id)
        inspect_contract(obj, p)
        result['container_before_start'] = obj
        write_new(OUT_PARENT / 'container-launcher-progress.json', result)
        attach = ['docker', 'start', '--attach', NAME]
        result['attach_command'] = attach
        with (OUT_PARENT / 'container.stdout').open('xb') as log:
            child = subprocess.Popen(attach, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            result['owned_attach_pid'] = child.pid
            while True:
                block = child.stdout.read1(65536)
                if not block:
                    break
                log.write(block)
                log.flush()
                sys.stdout.buffer.write(block)
                sys.stdout.buffer.flush()
            result['attach_exit_code'] = child.wait()
            result['attach_waited_and_reaped'] = True
        obj = inspect(result['steps'])
        own(obj, p, created_id)
        result['container_after_exit'] = obj
        require(obj['State']['Running'] is False and obj['State']['Status'] == 'exited',
                'owned container has not exited naturally')
        raw = (OUT_PARENT / 'container-result.json').read_bytes()
        result['container_result_sha256'] = hashlib.sha256(raw).hexdigest()
        container = json.loads(raw)
        require(result['attach_exit_code'] == 0 and obj['State']['ExitCode'] == 0 and
                obj['State']['OOMKilled'] is False and container['passed'] is True and
                container['driver_waited_and_reaped'] is True and
                not container['independent_absence']['remaining_except_init_and_wrapper'],
                'actual container qualification or cleanup failed')
        result['passed'] = True
    except BaseException:
        result['error'] = traceback.format_exc()
    finally:
        if child is not None:
            status = child.poll()
            result['attach_alive_at_record'] = status is None
            if status is not None:
                result['attach_returncode_at_record'] = child.wait()
                result['attach_waited_and_reaped'] = True
            else:
                result['attach_returncode_at_record'] = None
                result['attach_waited_and_reaped'] = False
                result['passed'] = False
        # Deletion is only of our exact stopped/created ID and never uses force.
        if created_id is not None:
            try:
                obj = inspect(result['steps'])
                if obj is not None:
                    own(obj, p, created_id)
                    require(obj['State']['Running'] is False and obj['State']['Status'] in ('created', 'exited'),
                            'owned container still active: leave it for review')
                    result['container_before_removal'] = obj
                    removed = run(['docker', 'rm', created_id], result['steps'])
                    require(removed.returncode == 0, 'normal container removal failed')
                result['container_removed'] = inspect(result['steps']) is None
                require(result['container_removed'], 'container remains')
            except BaseException:
                result['cleanup_error'] = traceback.format_exc()
                result['passed'] = False
        result['finished_epoch'] = time.time()
        write_new(OUT_PARENT / 'container-launcher-result.json', result)
    print(json.dumps({'launcher_passed': result['passed'], 'container_removed': result.get('container_removed'),
                      'receipt': str(OUT_PARENT / 'container-launcher-result.json')}), flush=True)
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
