#!/usr/bin/env python3
"""Two separate native observations against one freshly qualified binary."""
from pathlib import Path
import ctypes
import hashlib
import json
import os
import select
import signal
import subprocess
import sys
import time
import traceback

BASE = Path('/work/r7-mdss-b1eed-01')
BUILD = Path('/work/qemu-mdss-b1eed-01')
KERNEL = Path('/work/r7-rpmh-clock-psci-domain-cf805-01')
EXPECTED_HEAD = '3d0d50201f2e84f3e94c0badeec2afa0d1cd3bb9'
EXPECTED_TREE = '34b20a263098adc183259de0ff734b749b793d02'
EXPECTED_TESTS = {'pmic': 11, 'aop-image': 13, 'aop-old': 30,
                  'spmi-old': 26, 'mdss-ubwc': 12, 'display-provider-regression': 10}
RESULT = BASE / 'native001-result.json'
assert not RESULT.exists()
state = {'schema': 'tb371fc-two-native-observations-v1', 'status': 'running',
         'started_epoch': time.time(), 'steps': [],
         'whole_boot_acceptance_claimed': False}
CANCEL_SIGNAL = None
CONTROLLER_CLEANUP_SECONDS = 180
ADOPTED_CLEANUP_SECONDS = 10


def identity(path):
    digest = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            digest.update(chunk)
    return {'path': str(path), 'bytes': path.stat().st_size, 'sha256': digest.hexdigest()}


def save():
    RESULT.write_text(json.dumps(state, indent=2) + '\n')


def remember_signal(signum, _frame):
    # Do not raise while Popen is between fork and returning its handle.
    global CANCEL_SIGNAL
    if CANCEL_SIGNAL is None:
        CANCEL_SIGNAL = signum
        state['interruption'] = {'signal': signum, 'received_epoch': time.time()}


def check_cancel():
    if CANCEL_SIGNAL is not None:
        raise InterruptedError('native controller interrupted by signal ' + str(CANCEL_SIGNAL))


def direct_children():
    path = Path('/proc/self/task') / str(os.getpid()) / 'children'
    return [int(value) for value in path.read_text().split()]


def own_child_scope():
    # This controller creates one Popen at a time and no other child processes.
    # Refuse to take ownership if that invariant does not hold before launch.
    if direct_children():
        raise RuntimeError('refusing to adopt pre-existing controller children')
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
        raise OSError(ctypes.get_errno(), 'cannot enable child subreaper')
    enabled = ctypes.c_int()
    if libc.prctl(37, ctypes.byref(enabled), 0, 0, 0) != 0 or enabled.value != 1:
        raise RuntimeError('child subreaper readback differs')
    state['owned_child_policy'] = 'one new Popen; no prior children; subreaper adopts only its descendants'


def drain_ready(proc, cleanup):
    # During error cleanup the original output sink may itself be broken.
    # Drain/discard the pipe so an inner final receipt print cannot block exit.
    if proc.stdout is None or proc.stdout.closed:
        return
    try:
        if select.select([proc.stdout], [], [], 0)[0]:
            data = os.read(proc.stdout.fileno(), 65536)
            cleanup['discarded_output_bytes'] += len(data)
    except (OSError, ValueError):
        pass


def wait_controller(proc, seconds, cleanup):
    deadline = time.monotonic() + seconds
    while proc.poll() is None and time.monotonic() < deadline:
        drain_ready(proc, cleanup)
        time.sleep(0.05)
    if proc.poll() is None:
        return False
    code = proc.wait(timeout=0)
    cleanup['wait_calls'].append({'pid': proc.pid, 'exit_code': code})
    cleanup['controller_reaped'] = True
    return True


def reap_adopted(cleanup, excluded_pid=None):
    # Every new direct child is either the Popen above or an orphan adopted
    # from that Popen's tree. waitpid(WNOHANG) establishes actual child
    # ownership before any signal. SIGCHLD is not ignored, so an exited child
    # cannot release/reuse its PID until this controller explicitly reaps it.
    for signum in (signal.SIGTERM, signal.SIGKILL):
        deadline = time.monotonic() + ADOPTED_CLEANUP_SECONDS
        sent = set()
        while True:
            children = [pid for pid in direct_children() if pid != excluded_pid]
            if not children:
                return
            cleanup['fallback_used'] = True
            for pid in children:
                try:
                    waited, status = os.waitpid(pid, os.WNOHANG)
                except ChildProcessError:
                    cleanup['errors'].append('child ownership changed before wait: ' + str(pid))
                    continue
                if waited:
                    cleanup['adopted_reaped'].append(
                        {'pid': pid, 'exit_code': os.waitstatus_to_exitcode(status)})
                elif pid not in sent:
                    try:
                        os.kill(pid, signum)
                        cleanup['signals'].append({'pid': pid, 'signal': signum,
                                                   'owner': 'adopted-direct-child'})
                        sent.add(pid)
                    except ProcessLookupError:
                        pass
            if time.monotonic() >= deadline:
                break
            time.sleep(0.05)
    cleanup['remaining_children'] = direct_children()
    if cleanup['remaining_children']:
        cleanup['errors'].append('owned descendants remain after bounded cleanup')


def cleanup_controller(proc, abort):
    cleanup = {'controller_reaped': proc is None, 'wait_calls': [],
               'fallback_used': False, 'signals': [], 'adopted_reaped': [],
               'discarded_output_bytes': 0, 'errors': [],
               'grace_seconds': CONTROLLER_CLEANUP_SECONDS}
    try:
        if proc is not None:
            if proc.poll() is None:
                cleanup['fallback_used'] = True
                cleanup['reason'] = abort or 'unexpected live controller at cleanup'
                # HUP/INT/TERM and output exceptions all become TERM. The
                # inner runner handles TERM by quitting/reaping its own QEMU
                # and then hashing all six inputs; allow that work to finish.
                proc.terminate()
                cleanup['signals'].append({'pid': proc.pid, 'signal': signal.SIGTERM,
                                           'owner': 'created-Popen'})
                if not wait_controller(proc, CONTROLLER_CLEANUP_SECONDS, cleanup):
                    proc.kill()
                    cleanup['signals'].append({'pid': proc.pid, 'signal': signal.SIGKILL,
                                               'owner': 'created-Popen'})
                    if not wait_controller(proc, ADOPTED_CLEANUP_SECONDS, cleanup):
                        cleanup['errors'].append('controller did not exit after SIGKILL')
            else:
                wait_controller(proc, 0, cleanup)
    except BaseException as exc:
        cleanup['errors'].append(type(exc).__name__ + ': ' + str(exc))
    finally:
        if proc is not None and not cleanup['controller_reaped']:
            # An exception in the graceful path must not skip the created
            # child's final bounded wait. This fallback always remains failed.
            cleanup['fallback_used'] = True
            try:
                if proc.poll() is None:
                    proc.kill()
                    cleanup['signals'].append({'pid': proc.pid, 'signal': signal.SIGKILL,
                                               'owner': 'created-Popen'})
                if not wait_controller(proc, ADOPTED_CLEANUP_SECONDS, cleanup):
                    cleanup['errors'].append('controller remains after final bounded wait')
            except BaseException as exc:
                cleanup['errors'].append('final controller wait: ' + type(exc).__name__
                                         + ': ' + str(exc))
        try:
            excluded = proc.pid if proc is not None and proc.poll() is None else None
            reap_adopted(cleanup, excluded)
            cleanup['remaining_children'] = direct_children()
            if cleanup['remaining_children'] and not cleanup['errors']:
                cleanup['errors'].append('owned child remains')
        except BaseException as exc:
            cleanup['errors'].append(type(exc).__name__ + ': ' + str(exc))
        if proc is not None and proc.stdout is not None:
            try:
                proc.stdout.close()
            except (OSError, ValueError) as exc:
                cleanup['errors'].append('pipe close: ' + str(exc))
    cleanup['passed'] = (cleanup['controller_reaped'] and not cleanup['errors']
                         and not cleanup['fallback_used']
                         and not cleanup.get('remaining_children'))
    return cleanup


def run(name, argv, result):
    check_cancel()
    own_child_scope()
    step = {'name': name, 'argv': argv, 'started_epoch': time.time()}
    state['steps'].append(step)
    save()
    print('RUN', name, flush=True)
    proc = None
    failure = None
    try:
        with (BASE / (name + '.log')).open('xb') as log:
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            step['pid'] = proc.pid
            check_cancel()  # Also cover a signal latched while Popen returned.
            os.set_blocking(proc.stdout.fileno(), False)
            pipe_open = True
            while True:
                check_cancel()
                ready = pipe_open and select.select([proc.stdout], [], [], 0.1)[0]
                if ready:
                    data = os.read(proc.stdout.fileno(), 65536)
                    if data:
                        log.write(data)
                        sys.stdout.buffer.write(data)
                        sys.stdout.buffer.flush()
                    else:
                        pipe_open = False
                elif not pipe_open:
                    time.sleep(0.05)
                if proc.poll() is not None:
                    # A descendant could still hold the pipe open. Drain only
                    # available bytes, then let the subreaper check ownership.
                    while pipe_open:
                        try:
                            data = os.read(proc.stdout.fileno(), 65536)
                        except BlockingIOError:
                            break
                        if not data:
                            break
                        log.write(data)
                        sys.stdout.buffer.write(data)
                        sys.stdout.buffer.flush()
                    break
    except BaseException as exc:
        failure = exc
        step['error'] = type(exc).__name__ + ': ' + str(exc)
    finally:
        step['controller_cleanup'] = cleanup_controller(proc, step.get('error'))
        step['returncode'] = proc.returncode if proc is not None else None
        step['controller_reaped'] = step['controller_cleanup']['controller_reaped']
        step['ended_epoch'] = time.time()
        step['passed'] = False
        save()
    if failure is not None:
        raise failure
    check_cancel()
    if not step['controller_cleanup']['passed']:
        raise RuntimeError('controller required fallback or incomplete cleanup: ' + name)
    step['ended_epoch'] = time.time()
    if result.exists():
        raw = json.loads(result.read_bytes())
        step['result'] = identity(result)
        step['diagnostic_observation_completed'] = raw.get('diagnostic_observation_completed')
        step['guest_panic_observed'] = raw.get('guest_panic_observed')
        step['runtime_inputs_unchanged'] = raw.get('runtime_inputs_unchanged')
        step['cleanup'] = raw.get('cleanup')
        step['full_boot_acceptance_passed'] = raw.get('boot_acceptance_passed')
        if 'mdss_configuration_words_observed' in raw:
            step['mdss_configuration_words_observed'] = raw['mdss_configuration_words_observed']
        step['passed'] = (step['returncode'] == 0 and
                          step['diagnostic_observation_completed'] is True)
    else:
        step['passed'] = False
        step['error'] = 'runtime controller did not produce its receipt'
    save()


try:
    for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(signum, remember_signal)
    state['controller'] = identity(Path(__file__))
    controllers = [BASE / 'run_models84_003.py', BASE / 'run_mdss84_001.py']
    state['native_controllers'] = [identity(path) for path in controllers]
    report_path = BUILD / 'attempt001/result.json'
    raw = report_path.read_bytes()
    qualified = json.loads(raw)
    assert qualified['status'] == 'passed'
    assert qualified['source']['commit'] == EXPECTED_HEAD
    assert qualified['source']['tree'] == EXPECTED_TREE
    assert qualified['qualified_groups'] == 102
    assert all(qualified[key] is True for key in
               ('binary_unchanged', 'source_blobs_unchanged', 'protected_inputs_unchanged'))
    reports = []
    for step in qualified['steps']:
        if step['name'] not in EXPECTED_TESTS:
            continue
        assert step['qualified'] is True and step['returncode'] == 0
        expected = EXPECTED_TESTS[step['name']]
        assert step['actual_groups'] == step['expected_groups'] == expected
        item = step['report']
        assert identity(Path(item['path'])) == item
        result = json.loads(Path(item['path']).read_bytes())
        assert result['passed'] is True and len(result['checks']) == expected
        assert all(check['passed'] is True for check in result['checks'])
        reports.append({'name': step['name'], **item, 'expected_groups': expected})
    assert {item['name'] for item in reports} == set(EXPECTED_TESTS)
    binary = qualified['binary']
    assert identity(Path(binary['path'])) == binary
    state['qualification'] = identity(report_path)
    state['binary'] = binary
    candidate = {
        'kind': 'local-qemu-candidate',
        'base_commit': '6af27223cc5c7b2d5595c443702405bf2d26bff9',
        'source_commit': EXPECTED_HEAD, 'source_tree': EXPECTED_TREE,
        'binary_path': binary['path'], 'binary_sha256': binary['sha256'],
        'public_ci_binary': False,
        'qualification': {'passed': True, 'binary_unchanged': True,
                          'report_path': str(report_path),
                          'report_sha256': hashlib.sha256(raw).hexdigest(),
                          'test_reports': reports, 'groups': 102,
                          'provider_regressions_are_subset': True},
    }
    candidate_path = BASE / 'qemu-candidate.json'
    with candidate_path.open('x') as f:
        json.dump(candidate, f, indent=2)
        f.write('\n')
    state['candidate'] = identity(candidate_path)
    common = ['--build', str(KERNEL), '--limit', '4110',
              '--candidate', str(candidate_path)]
    pmic = BASE / 'runtime84-models002'
    run('pmic-aop-native', ['python3', '-u', '-B', str(controllers[0]),
                          *common, '--out', str(pmic), '--wall-seconds', '360'],
        pmic / 'result.json')
    # Each controller owns and reaps its guest before the next is started.
    cleanup = state['steps'][-1].get('cleanup', {})
    if cleanup.get('child_reaped') is not True or cleanup.get('errors'):
        raise RuntimeError('first native observation did not establish process cleanup')
    mdss = BASE / 'runtime84-mdss001'
    initrd = Path('/work/r7-early-display-b1eed-05/initrd-diagnostic84-005')
    assert identity(initrd / 'receipt.json')['sha256'] == '3b54cf5332f202a6b7ba48c83ff02c50f05edde20a3a14d2e5185404ea814110'
    run('mdss-native', ['python3', '-u', '-B', str(controllers[1]), *common,
                       '--out', str(mdss), '--wall-seconds', '240',
                       '--initrd', str(initrd / 'initramfs-early-suppliers.img'),
                       '--initrd-sha256', 'ddca5ac944634cebbdfb26e740893d8c6f52b5b2f332e5dd935b2f5576067ab5',
                       '--initrd-receipt', str(initrd / 'receipt.json')],
        mdss / 'result.json')
    assert identity(report_path) == state['qualification']
    assert identity(Path(binary['path'])) == state['binary']
    assert [identity(path) for path in controllers] == state['native_controllers']
    state['qualification_binary_controllers_unchanged'] = True
    check_cancel()
    state['status'] = ('passed' if all(step['passed'] for step in state['steps'])
                       else 'completed_with_runtime_failures')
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
