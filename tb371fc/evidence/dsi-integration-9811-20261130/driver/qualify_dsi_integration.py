#!/usr/bin/env python3
"""Run four unchanged, pinned TB371FC fixtures in an admitted CT process.

This program does not acquire an agent-heavy lease or launch a container. Its
caller must do that and launch this actual container process at nice 10 / IO 2:7.
It writes only its new --out directory and, if absent, the checked freeze receipt.
It never builds QEMU, changes a checkout, or dispatches an OS guest.
"""
import argparse
import ast
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import time
import traceback


OLD_BINARY = Path('/work/qemu-completeness-9811/qemu-system-aarch64-build10')
OLD_SHA = 'e6e8b44fcb2b926df7ccf7b801dbe3187ccc06ec2bb413dcc67e60dc80d99729'
ENTRY_HASHES = {
    'test_dsi_host.py': 'a55eed2cfe19a34ad209f5bc98381e1abcdf4ffccbf0838c7af47610d9d0aacf',
    'test_dsi_host_reset.py': 'fec0bd514da677802683094826024a19d8aa6ea4dc22dbb5619263eec908e3dd',
    'test_dsi_pll_7nm.py': '6bfc2b869d7ce56ccfe589e967c201f4918d3f205c971b8f691719cf29c8a5e3',
    'test_spss_glink.py': 'fc23381c8c475454caa5dda5fdb292cd023f79930a13b601f294192a659cfb9c',
}
MODULES = (
    'test_dsi_host', 'test_dsi_host_reset', 'test_dsi_pll_7nm',
    'test_spss_glink', 'dsi_phy_reference_test_helpers',
    'qce_bam_test_transport', 'test_dpu_linear', 'test_dispcc_sm8250',
    'test_camera_gdsc', 'test_geni_migration', 'test_geni_uart',
    'test_gpucc_sm8250', 'test_mdss_gdsc', 'test_rpmh_display',
    'test_rpmh_sm8250', 'test_gcc_sm8250',
)
DATA_PATHS = (
    'tb371fc/fixtures/rpmh-reference.json',
    'tb371fc/tests/fixtures/dsi-host-command.S',
    'tb371fc/tests/fixtures/dsi-host-core-test.c',
    'tb371fc/tests/spss-glink/contract.json',
    'tb371fc/tests/spss-glink/link.ld',
    'tb371fc/tests/spss-glink/probe.c',
    'tb371fc/tests/spss-glink/start.S',
    'hw/display/qcom-sm8250-dsi-host-core.c',
    'include/hw/display/qcom-sm8250-dsi-host.h',
)
EXTRA_HASHES = {
    'hw/display/qcom-sm8250-dsi-host-core.c': '7d9bbfec07875234ca9a5213f1241ab2ae13d1dc469b5901286e2c459ba7622f',
    'include/hw/display/qcom-sm8250-dsi-host.h': '70e39a69127517e4629b32e72abb3107c1215cfda0318ceb58c6406c04d2ba36',
    'tb371fc/tests/fixtures/dsi-host-core-test.c': 'bcd5ef6b641a529b53c50e4105287863d154c8574ad2c693efaf7721735f265c',
    'tb371fc/tests/fixtures/dsi-host-command.S': 'b37e000047111697aacbb01f940b882708b56932766e88a62ab66946ee7df11b',
    'tb371fc/tests/dsi_phy_reference_test_helpers.py': 'f96bc229cc397b0abd2ef216c713ec3955e23c2a6b6306ee1097583c023be796',
}
SANITIZER_OPTIONS = ('ASAN_OPTIONS', 'LSAN_OPTIONS', 'UBSAN_OPTIONS')
HOST_CHILDREN = {
    'component': 0, 'default-receiver': 0, 'disabled-source': 0,
    'enabled-rejections': 0, 'genuine-old-source': 0,
    'incoming-rejected': 1, 'old-incoming-rejected': 1,
    'phy-revision20': 0, 'tcg': 0,
}
GLINK_CHILDREN = {'default-off', 'spcom-only', 'glink-only',
                  'combined-source', 'restored'}


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def bytes_digest(data):
    return hashlib.sha256(data).hexdigest()


def put_json(path, value):
    path = Path(path)
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + '\n')
    temporary.replace(path)


def read_json(path):
    return json.loads(Path(path).read_text())


def command(argv, *, timeout=30):
    result = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            timeout=timeout)
    require(result.returncode == 0,
            f'command failed {argv!r}: {result.stderr.decode(errors="replace")}')
    return result.stdout


def git_blob(args, relative):
    require(not Path(relative).is_absolute() and '..' not in Path(relative).parts,
            f'unsafe source path: {relative}')
    return command(['git', '-C', str(args.repo), 'show',
                    args.source_commit + ':' + relative])


def binary_info(path, expected_sha, expected_size=None):
    path = Path(path)
    st = path.lstat()
    require(stat.S_ISREG(st.st_mode) and not path.is_symlink(),
            f'not a regular frozen binary: {path}')
    require(st.st_mode & 0o222 == 0, f'frozen binary has write bits: {path}')
    require(st.st_mode & 0o111 != 0, f'binary is not executable: {path}')
    if expected_size is not None:
        require(st.st_size == expected_size, f'binary size mismatch: {path}')
    actual = digest(path)
    require(actual == expected_sha, f'binary SHA mismatch: {path}')
    return {'path': str(path), 'sha256': actual, 'size': st.st_size,
            'mode': oct(stat.S_IMODE(st.st_mode)), 'symlink': False}


def verify_build(args):
    receipt = args.base / f'build{args.build_number}-result.json'
    require(not receipt.is_symlink(), 'build receipt is a symlink')
    require(digest(receipt) == args.build_receipt_sha256, 'build receipt SHA mismatch')
    build = read_json(receipt)
    require(build.get('passed') is True and build.get('source_unchanged') is True,
            'build is not a passed, unchanged build')
    require(isinstance(build.get('finished_epoch'), (int, float)), 'build is not finished')
    require(build.get('source_commit') == args.source_commit, 'build source mismatch')
    require(build.get('source_tree') == args.source_tree, 'build tree mismatch')
    require(build.get('steps') and all(x.get('exit_code') == 0 for x in build['steps']),
            'build contains unsuccessful or missing steps')
    require(build.get('binary') == {'path': str(args.binary),
            'sha256': args.binary_sha256, 'size': args.binary_size},
            'build binary identity mismatch')
    tree = command(['git', '-C', str(args.repo), 'rev-parse',
                    args.source_commit + '^{tree}']).decode().strip()
    require(tree == args.source_tree, 'Git object tree mismatch')
    sources = build.get('source_sha256')
    require(isinstance(sources, dict) and sources, 'build has no source hashes')
    # The build receipt records the changed production/watchlist paths. Unchanged
    # fixture dependencies are pinned separately to the exact Git object below;
    # they are not required to appear in a build's changed-path manifest.
    verified = {}
    for relative, expected in sources.items():
        blob = git_blob(args, relative)
        require(bytes_digest(blob) == expected, f'build Git source mismatch: {relative}')
        live = args.repo / relative
        require(not live.is_symlink() and digest(live) == expected,
                f'build working source changed: {relative}')
        verified[relative] = expected
    current = binary_info(args.binary, args.binary_sha256, args.binary_size)
    old = binary_info(OLD_BINARY, OLD_SHA)
    return {'build_receipt': str(receipt), 'build_receipt_sha256': digest(receipt),
            'source_commit': args.source_commit, 'source_tree': tree,
            'source_sha256': verified, 'binary': current, 'legacy_binary': old}


def freeze(args, before):
    path = args.base / f'frozen-build{args.build_number}.json'
    expected = {'qemu': str(args.binary), 'sha256': args.binary_sha256,
                'size': args.binary_size, 'source_commit': args.source_commit,
                'source_tree': args.source_tree, 'source_unchanged': True,
                'build_receipt': before['build_receipt'],
                'build_receipt_sha256': before['build_receipt_sha256']}
    created = False
    if not path.exists():
        # Exclusive creation: never replace another owner's freeze receipt.
        try:
            with path.open('x') as stream:
                json.dump({**expected, 'frozen_epoch': time.time()}, stream, indent=2)
                stream.write('\n')
                stream.flush()
                os.fsync(stream.fileno())
            created = True
        except FileExistsError:
            pass
    require(not path.is_symlink(), 'freeze receipt is a symlink')
    value = read_json(path)
    require(all(value.get(k) == v for k, v in expected.items()),
            'existing freeze receipt has a different identity')
    require(isinstance(value.get('frozen_epoch'), (int, float)), 'freeze timestamp absent')
    return {'path': str(path), 'sha256': digest(path), 'created_by_driver': created,
            'contents': value}


def snapshot(args, destination):
    destination.mkdir()
    paths = ['tb371fc/tests/' + name + '.py' for name in MODULES] + list(DATA_PATHS)
    pins = {'tb371fc/tests/' + k: v for k, v in ENTRY_HASHES.items()}
    pins.update(EXTRA_HASHES)
    manifest = {}
    for relative in paths:
        blob = git_blob(args, relative)
        sha = bytes_digest(blob)
        if relative in pins:
            require(sha == pins[relative], f'fixture pin mismatch: {relative}')
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(blob)
        target.chmod(0o444)
        manifest[relative] = {'sha256': sha, 'bytes': len(blob)}
    # Static closure check, without importing or executing any fixture.
    modules = set(MODULES)
    for name in MODULES:
        source = destination / 'tb371fc/tests' / (name + '.py')
        for node in ast.walk(ast.parse(source.read_text())):
            if isinstance(node, ast.ImportFrom) and node.module:
                if node.module.startswith(('test_', 'qce_', 'dsi_')):
                    require(node.module in modules, f'uncopied import: {node.module}')
            if isinstance(node, ast.Import):
                for item in node.names:
                    if item.name.startswith(('test_', 'qce_', 'dsi_')):
                        require(item.name in modules, f'uncopied import: {item.name}')
    return manifest


def check_snapshot(destination, manifest):
    for relative, info in manifest.items():
        target = destination / relative
        require(not target.is_symlink() and digest(target) == info['sha256'],
                f'fixture snapshot changed: {relative}')


def proc_info(pid):
    try:
        directory = Path('/proc') / str(pid)
        tail = (directory / 'stat').read_text().rsplit(')', 1)[1].split()
        argv = (directory / 'cmdline').read_bytes().split(b'\0')
        return {'pid': pid, 'start_ticks': int(tail[19]), 'state': tail[0],
                'ppid': int(tail[1]), 'pgid': int(tail[2]),
                'nice': int(tail[16]),
                'argv': [x.decode(errors='replace') for x in argv if x]}
    except (OSError, ValueError, IndexError):
        return None


def child_ids(pid):
    try:
        return [int(x) for x in Path(f'/proc/{pid}/task/{pid}/children').read_text().split()]
    except (OSError, ValueError):
        return []


def io_info(pid):
    result = subprocess.run(['ionice', '-p', str(pid)], capture_output=True, text=True,
                            timeout=5)
    return {'exit_code': result.returncode, 'stdout': result.stdout.strip(),
            'stderr': result.stderr.strip()}


class Sampler:
    """Known-descendant samples only; not a complete process event trace."""
    def __init__(self, root, qemus):
        self.root = root
        self.qemus = {str(p) for p in qemus}
        self.observed = {}

    def sample(self):
        pending = [self.root]
        seen = set()
        while pending:
            pid = pending.pop()
            if pid in seen:
                continue
            seen.add(pid)
            pending.extend(child_ids(pid))
            info = proc_info(pid)
            if not info:
                continue
            key = (pid, info['start_ticks'])
            if key not in self.observed:
                info['first_observed_epoch'] = time.time()
                info['is_qemu'] = bool(info['argv'] and info['argv'][0] in self.qemus)
                info['ionice'] = io_info(pid) if info['state'] != 'Z' else None
                self.observed[key] = info
            self.observed[key]['last_observed_epoch'] = time.time()

    def remaining(self):
        records = []
        for (pid, start), prior in self.observed.items():
            current = proc_info(pid)
            if current and current['start_ticks'] == start:
                records.append({**current, 'is_qemu': prior['is_qemu']})
        return records

    def report(self):
        rows = list(self.observed.values())
        return {'method': 'read-only known PID descendant sampling',
                'complete_event_trace': False,
                'unobserved_short_lived_children_not_claimed': True,
                'observed': rows,
                'observed_qemu_count': sum(x['is_qemu'] for x in rows),
                'remaining_observed_same_identity': self.remaining()}


def clean_owned_after_failure(process, sampler):
    """Last-resort failure cleanup, restricted to this freshly launched tree.

    No process-name matching, killall, or signals to any pre-existing process.
    A use of this function always makes the suite fail.
    """
    actions = []
    for sig, delay in ((signal.SIGTERM, 5), (signal.SIGKILL, 5)):
        sampler.sample()
        rows = sampler.remaining()
        # Descendants first; every PID is guarded by its observed start time.
        for row in sorted(rows, key=lambda x: x['pid'] == process.pid):
            if row['state'] == 'Z':
                continue
            current = proc_info(row['pid'])
            if not current or current['start_ticks'] != row['start_ticks']:
                continue
            try:
                os.kill(row['pid'], sig)
                actions.append({'pid': row['pid'], 'start_ticks': row['start_ticks'],
                                'signal': sig.name})
            except ProcessLookupError:
                pass
        deadline = time.monotonic() + delay
        while time.monotonic() < deadline:
            process.poll()
            if not sampler.remaining():
                break
            time.sleep(.1)
        if not sampler.remaining():
            break
    try:
        process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        pass
    return actions


def verify_process_records(records, expected, *, glink=False):
    require(len(records) == len(expected), 'wrong cleanup record count')
    require({p['fixture'] for p in records} == set(expected), 'wrong cleanup fixture set')
    for row in records:
        require(row['actually_waited_and_reaped'] and row['wait_calls'], 'child not reaped')
        require(row['exit_code'] == row['expected_exit_code'] == expected[row['fixture']],
                'unexpected child exit')
        require(not row['forced_terminate'] and not row['forced_kill'], 'forced fixture cleanup')
        require(row['signals_to_preexisting_processes'] is False, 'pre-existing process signalled')
        require(row['unexpected_qtest_drain_lines'] == [], 'unexpected QTest drain')
        if row['exit_code'] == 0:
            require(row['quit_sent'] and row['quit_acknowledged'] and row['quit_error'] is None,
                    'successful child lacks acknowledged QMP quit')
        for channel in row['drains'].values():
            if not channel.get('not_opened'):
                require(channel['error'] is None and channel['terminal'] in ('eof', 'reset'),
                        'bad channel drain')
                if glink:
                    require(channel['terminal'] == 'eof', 'GLINK drain did not finish at EOF')
        if glink:
            require(not any(x['action'] == 'raise' for x in row['irq_events']), 'GLINK IRQ injection')
            require(all(row['counters'][k] == 0 for k in ('qom_get', 'qom_set', 'device_mmio')),
                    'GLINK host model oracle or peripheral write')


def verify_result(name, directory, args):
    path = directory / 'result.json'
    report = read_json(path)
    require(report.get('passed') is True, f'{name} fixture did not pass')
    if name == 'host':
        require(report['core'] == {'passed': True, 'checks': 26}, 'wrong core verdict')
        require(report['core_sanitizers'] == 'address,undefined', 'wrong sanitizer selection')
        require(len(report['checks']) == len(set(report['checks'])) == 27, 'wrong host check count')
        require(report['legacy_comparisons'] == ['genuine-pre-host-stream-rejected-before-device-load'],
                'genuine B10 comparison omitted')
        require(report['qemu_sha256'] == args.binary_sha256 and
                report['legacy_qemu_sha256'] == OLD_SHA, 'host binary pins differ')
        require(report['test_sha256'] == ENTRY_HASHES['test_dsi_host.py'], 'host test SHA differs')
        verify_process_records(report['processes'], HOST_CHILDREN)
        compiled = read_json(directory / 'core-compile.json')
        core = read_json(directory / 'core-result.json')
        require(compiled['exit_code'] == core['exit_code'] == 0, 'core compile/runtime failed')
        require('-fsanitize=address,undefined' in compiled['command'] and
                '-fno-sanitize-recover=all' in compiled['command'], 'sanitizers missing from actual command')
        require(compiled['stderr'] == core['stderr'] == '', 'sanitizer/compiler emitted diagnostics')
        require(json.loads(core['stdout'].splitlines()[-1]) == {'passed': True, 'checks': 26},
                'core stdout verdict differs')
        tcg = report['tcg']; words = tcg['mailbox']
        require(len(words) == 7 and words[0] == 0xd510d510 and words[2] == 0 and
                words[3] & 1 and words[4] & 0x10 and words[5] & (1 << 19) and
                not words[6] & 0x10, 'TCG mailbox does not prove command/IRQ')
        require(tcg['host_command_mmio_writes'] == tcg['host_packet_memory_writes'] == 0 and
                tcg['host_irq_injection'] is False and tcg['phy_ready_injection'] is False,
                'TCG authorship boundary differs')
        summary = {'core_checks': 26, 'qemu_checks': 27, 'legacy_comparisons': 1,
                   'cleanup_records': 9, 'qmp_quit_exit0': 7, 'expected_incoming_exit1': 2,
                   'tcg_mailbox': words}
    elif name == 'reset':
        require(report['schema'] == 'tb371fc-dsi-host-reset-v1', 'wrong reset schema')
        checks = report['checks']
        require(len(checks) == 3 and {x['name'] for x in checks} == {
            'active_reset_and_fresh_recipe', 'pending_reset_has_no_late_lock', 'host_mmio_wiring'},
            'wrong reset checks')
        require(all(x['passed'] is True for x in checks) and report['host_mmio_wiring_verified'] is True,
                'reset wiring not verified')
        require(report['qemu_sha256'] == args.binary_sha256, 'reset binary pin differs')
        require(not any(report['host_reference_states'].values()), 'legacy reset profile was changed')
        commands = {p.parent.name for p in directory.glob('*/command.json')}
        require(commands == {'component', 'host-mmio'}, 'reset command fixture count differs')
        summary = {'checks': 3, 'recorded_fixture_commands': 2,
                   'cleanup_semantics': 'Original CameraRig.close uses terminate/wait and optional kill fallback; no per-child cleanup receipt or event trace is supplied.',
                   'qmp_quit_or_no_terminate_claimed': False}
    elif name == 'pll':
        require(report['schema'] == 'tb371fc-dsi-pll-7nm-v1', 'wrong PLL schema')
        checks = report['checks']
        require(report['expected_checks'] == len(checks) == len({x['name'] for x in checks}) == 36 and
                all(x['passed'] is True for x in checks), 'wrong PLL checks')
        require(len(report['migrations']) == 3 and len(report['rejected_migrations']) == 2 and
                len(report['corrupted_stream_rejections']) == 4 and
                len(report['migration_sources']) == 4 and len(report['actual_stream_files']) == 8,
                'wrong PLL migration counts')
        require(all(x['source_status'] == x['target_status'] == 'completed' and
                    x['continued_after_restore'] and x['all_2926_payload_bytes_verified'] and
                    x['mdss_64_bytes_verified'] for x in report['migrations']),
                'PLL migration did not continue with verified state')
        require(all(x['passed'] is True and x['specific_load_failure_observed'] for x in
                    report['rejected_migrations'] + report['corrupted_stream_rejections']),
                'PLL negative migrations missing exact rejection')
        require(report['runtime_xo_change_tested'] is True and report['binary_unchanged'] is True and
                report['qemu_sha256_before'] == report['qemu_sha256_after'] == args.binary_sha256,
                'PLL binary/XO contract differs')
        require(report['test_script_sha256'] == ENTRY_HASHES['test_dsi_pll_7nm.py'], 'PLL test SHA differs')
        commands = list(directory.glob('*/command.json'))
        require(len(commands) == 40, 'PLL expected 40 actual fixture command records')
        summary = {'checks': 36, 'recorded_fixture_commands': 40,
                   'completed_migrations': 3, 'profile_rejections': 2,
                   'single_bit_stream_rejections': 4, 'stream_files': 8,
                   'cleanup_semantics': 'Original CameraRig.close uses terminate/wait and optional kill fallback; no per-child cleanup receipt or event trace is supplied.',
                   'qmp_quit_or_no_terminate_claimed': False,
                   'fixture_source_commit_is_historical_hardware_source_not_build_identity': True}
    else:
        require(report['schema'] == 'tb371fc-spss-glink-reference-test-v1', 'wrong GLINK schema')
        checks = report['checks']
        require(len(checks) == len({x['name'] for x in checks}) == 9 and
                all(x['passed'] is True for x in checks), 'wrong GLINK check count')
        require(report['qemu_sha256'] == args.binary_sha256, 'GLINK binary pin differs')
        require(len(report['serialization_checks']) == 3, 'GLINK stream count differs')
        for item in report['serialization_checks']:
            require(digest(item['path']) == item['sha256'], 'GLINK original stream changed')
        verify_process_records(report['processes'], {x: 0 for x in GLINK_CHILDREN}, glink=True)
        require(all(report[k] is False for k in ('host_peripheral_writes', 'host_irq_injection',
            'model_state_oracle', 'qom_used', 'remote_peer_acceptance_verified', 'firmware_readiness_verified')),
            'GLINK qualification boundary differs')
        require(digest(directory / 'probe.elf') == report['probe_sha256'], 'GLINK normal probe changed')
        summary = {'checks': 9, 'normal_streams': 3, 'cleanup_records': 5,
                   'qmp_quit_exit0': 5, 'remote_peer_acceptance_verified': False}
    return {'result_path': str(path), 'result_sha256': digest(path), 'verified': summary}


def run_suite(name, filename, args, source, manifest):
    suite_out = args.out / name
    stdout_path, stderr_path = args.out / (name + '.stdout'), args.out / (name + '.stderr')
    argv = [sys.executable, '-u', '-B', str(source / 'tb371fc/tests' / filename),
            '--qemu', str(args.binary), '--out', str(suite_out)]
    if name == 'host':
        argv += ['--legacy-qemu', str(OLD_BINARY), '--host-cc', args.host_cc, '--cc', args.cc]
    elif name == 'glink':
        argv += ['--cc', args.cc]
    env = os.environ.copy()
    env.pop('PYTHONPATH', None)
    env['PYTHONNOUSERSITE'] = '1'
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    env.pop('DSI_HOST_SANITIZERS', None)
    if name == 'host':
        env['DSI_HOST_SANITIZERS'] = 'address,undefined'
    record = {'name': name, 'command': argv, 'passed': False,
              'sanitizer_environment': {k: env.get(k) for k in SANITIZER_OPTIONS},
              'DSI_HOST_SANITIZERS': env.get('DSI_HOST_SANITIZERS'),
              'started_epoch': time.time(), 'stdout': str(stdout_path), 'stderr': str(stderr_path),
              'driver_failure_cleanup': []}
    process = sampler = None
    try:
        check_snapshot(source, manifest)
        require(not any(k in env for k in SANITIZER_OPTIONS), 'sanitizer options must be unset')
        with stdout_path.open('wb') as stdout, stderr_path.open('wb') as stderr:
            process = subprocess.Popen(argv, cwd=source, env=env, stdin=subprocess.DEVNULL,
                                       stdout=stdout, stderr=stderr, start_new_session=True)
            record['pid'] = process.pid
            sampler = Sampler(process.pid, (args.binary, OLD_BINARY))
            deadline = time.monotonic() + (900 if name == 'pll' else 300)
            while True:
                sampler.sample()
                if process.poll() is not None:
                    break
                require(time.monotonic() < deadline, f'{name} suite timeout')
                time.sleep(.08)
            record['exit_code'] = process.wait()
        require(record['exit_code'] == 0, f'{name} script exited {record["exit_code"]}')
        record.update(verify_result(name, suite_out, args))
        observed = sampler.report()
        require(not observed['remaining_observed_same_identity'], 'known suite children remain')
        qemus = [p for p in observed['observed'] if p['is_qemu']]
        require(qemus, 'no actual QEMU priority sample was captured')
        for row in observed['observed']:
            if row['state'] != 'Z':
                require(row['nice'] == 10, f'wrong observed nice: {row}')
                io = row['ionice']
                if io and io['exit_code'] == 0:
                    require(io['stdout'] == 'best-effort: prio 7', f'wrong observed IO: {row}')
        require(any(p['ionice'] and p['ionice']['exit_code'] == 0 and
                    p['ionice']['stdout'] == 'best-effort: prio 7' for p in qemus),
                'no actual QEMU IO-priority sample was captured')
        check_snapshot(source, manifest)
        record['passed'] = True
    except BaseException:
        record['error'] = traceback.format_exc()
    finally:
        if sampler:
            if process.poll() is None or sampler.remaining():
                record['driver_failure_cleanup'] = clean_owned_after_failure(process, sampler)
                record['passed'] = False
            record['process_sampling'] = sampler.report()
            record['exit_code'] = process.poll()
        for label, path in (('stdout_sha256', stdout_path), ('stderr_sha256', stderr_path)):
            if path.exists():
                record[label] = digest(path)
        raw_result = suite_out / 'result.json'
        if raw_result.exists():
            record.setdefault('result_path', str(raw_result))
            record.setdefault('result_sha256', digest(raw_result))
        record['finished_epoch'] = time.time()
        put_json(args.out / (name + '-runner.json'), record)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', type=Path, default=Path('/work/qemu-completeness-9811-r3'))
    parser.add_argument('--repo', type=Path, default=Path('/work/qemu-completeness-9811-r3/repo'))
    parser.add_argument('--build-number', type=int, required=True)
    parser.add_argument('--source-commit', required=True)
    parser.add_argument('--source-tree', required=True)
    parser.add_argument('--binary-sha256', required=True)
    parser.add_argument('--binary-size', type=int, required=True)
    parser.add_argument('--build-receipt-sha256', required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--cc', default='aarch64-linux-gnu-gcc')
    parser.add_argument('--host-cc', default='cc')
    args = parser.parse_args()
    args.base, args.repo, args.out = args.base.absolute(), args.repo.absolute(), args.out.absolute()
    args.binary = args.base / f'qemu-system-aarch64-build{args.build_number}'
    args.out.mkdir(parents=True, exist_ok=False)
    report = {'schema': 'tb371fc-dsi-integration-qualification-v1', 'passed': False,
              'started_epoch': time.time(), 'driver_sha256': digest(__file__),
              'arguments': {k: str(v) if isinstance(v, Path) else v for k, v in vars(args).items()},
              'suites': [], 'observation_boundary': 'Four fixed component fixtures only; no native Linux, Android, physical panel, or new disk snapshot test.'}
    try:
        require(__debug__ and sys.flags.optimize == 0, 'Python assertions must remain enabled')
        require(os.environ.get('PYTHONOPTIMIZE') in (None, '', '0'), 'PYTHONOPTIMIZE must not disable fixture assertions')
        require(args.build_number >= 14, 'B13 was superseded; final qualification requires B14 or later explicit pin')
        for value, count in ((args.source_commit, 40), (args.source_tree, 40),
                             (args.binary_sha256, 64), (args.build_receipt_sha256, 64)):
            require(re.fullmatch('[0-9a-f]{' + str(count) + '}', value) is not None, 'invalid identity argument')
        report['sanitizer_environment'] = {k: {'present': k in os.environ, 'value': os.environ.get(k)}
                                            for k in SANITIZER_OPTIONS}
        require(not any(k in os.environ for k in SANITIZER_OPTIONS),
                'ASAN_OPTIONS, LSAN_OPTIONS and UBSAN_OPTIONS must all be unset, not cleared silently')
        report['actual_priority'] = {'pid': os.getpid(), 'nice': os.getpriority(os.PRIO_PROCESS, 0),
                                     'ionice': io_info(os.getpid())}
        require(report['actual_priority']['nice'] == 10 and
                report['actual_priority']['ionice']['exit_code'] == 0 and
                report['actual_priority']['ionice']['stdout'] == 'best-effort: prio 7',
                'actual container qualification process must run at nice10 / IO2:7')
        report['inputs_before'] = verify_build(args)
        report['freeze'] = freeze(args, report['inputs_before'])
        source = args.out / 'source'
        manifest = snapshot(args, source)
        report['fixture_manifest'] = manifest
        put_json(args.out / 'fixture-manifest.json', {'commit': args.source_commit,
                 'tree': args.source_tree, 'files': manifest})
        put_json(args.out / 'result.json', report)
        for name, filename in (('host', 'test_dsi_host.py'), ('reset', 'test_dsi_host_reset.py'),
                               ('pll', 'test_dsi_pll_7nm.py'), ('glink', 'test_spss_glink.py')):
            result = run_suite(name, filename, args, source, manifest)
            report['suites'].append(result)
            put_json(args.out / 'result.json', report)
            print(json.dumps({'suite': name, 'passed': result['passed'],
                              'exit_code': result.get('exit_code'),
                              'error': result.get('error')}, sort_keys=True), flush=True)
            # Failure alone does not skip another independent fixture. Residual
            # owned processes do: do not accumulate overlapping failed jobs.
            if result.get('process_sampling', {}).get('remaining_observed_same_identity'):
                raise RuntimeError('owned descendants remain; remaining suites not started')
        report['inputs_after'] = verify_build(args)
        require(report['inputs_after'] == report['inputs_before'], 'build/binary/source identity changed during qualification')
        require(digest(report['freeze']['path']) == report['freeze']['sha256'], 'freeze receipt changed')
        check_snapshot(source, manifest)
        report['passed'] = len(report['suites']) == 4 and all(s['passed'] for s in report['suites'])
    except BaseException:
        report['error'] = traceback.format_exc()
    finally:
        report['finished_epoch'] = time.time()
        put_json(args.out / 'result.json', report)
    print(json.dumps({'passed': report['passed'], 'result': str(args.out / 'result.json')}, sort_keys=True), flush=True)
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
