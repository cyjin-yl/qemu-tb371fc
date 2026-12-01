#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Deterministic DP admission/cleanup regression using owned Python children.

No QEMU, guest or device model is run. The unchanged transport performs real
Popen.wait and socket drains. A barrier reproduces the original stale-poll /
closed-QMP race without timing sleeps; that path must remain a strict failure.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.dont_write_bytecode = True
import test_dp_host_reference as dp
from qce_bam_test_transport import Lines, Rig, put_json, verify_cleanup

REAL_POPEN = subprocess.Popen
HELPER_SHA = 'a53f97b52fde52558943fd61f61ffff36c78fafa54815dfc7eb91b44a3555f3c'
OUT = None
RESULTS = []
MDSS_ERROR = ('qemu-system-aarch64: qcom-mdss-gdsc: DP host needs an enabled '
              'domain and a unique consumer\n')
SUPPLIER_ERROR = ('qemu-system-aarch64: qcom-sm8250-dp-host: '
                  'DP host requires enabled reference suppliers\n')
CHILD = """
import os, sys
os.read(int(sys.argv[1]), 1)
os.write(2, sys.argv[3].encode())
sys.exit(int(sys.argv[2]))
"""
RACE_CHILD = """
import os, socket, sys
peer = socket.socket(fileno=int(sys.argv[2]))
peer.sendall(b'{"QMP": {}}\\n')
os.read(int(sys.argv[1]), 1)
os.write(2, b'controlled child exit after stale poll\\n')
sys.exit(int(sys.argv[3]))
"""

def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class AdmissionChild:
    def __init__(self, code, diagnostic, timeout=False):
        self.code, self.diagnostic, self.timeout = code, diagnostic, timeout
        self.write_fd = None
        self.children, self.wait_timeouts = [], []

    def popen(self, command, **kwargs):
        read_fd, self.write_fd = os.pipe()
        try:
            child = REAL_POPEN([sys.executable, '-c', CHILD, str(read_fd),
                                str(self.code), self.diagnostic],
                               pass_fds=(read_fd,), **kwargs)
        finally:
            os.close(read_fd)
        self.children.append(child)
        return child

    def release(self):
        if self.write_fd is not None:
            os.write(self.write_fd, b'x')
            os.close(self.write_fd)
            self.write_fd = None

    def wait(self, rig, timeout=10):
        self.wait_timeouts.append(timeout)
        if not self.timeout:
            self.release()
        # Only the timeout negative compresses deadlines. It still calls the
        # real transport Popen.wait and forces acceptance to fail.
        return Rig.wait_exit(rig, min(timeout, 0.05) if self.timeout else timeout)

    def finish(self):
        if self.write_fd is not None:
            os.close(self.write_fd)
            self.write_fd = None
        for child in self.children:
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=5)
                raise AssertionError('Test harness had to clean up a leaked child')


class StalePoll:
    """Return one real None sample after a controlled child exits.

    The child is reaped at the barrier to guarantee the peer is closed before
    quit is sent. Rig.close then still calls Popen.wait itself. Both real waits
    are recorded; no synthetic exit code or Popen.wait result is supplied.
    """
    def __init__(self, child, release_fd):
        self.child, self.release_fd = child, release_fd
        self.first, self.barrier_exit = True, None

    def __getattr__(self, name):
        return getattr(self.child, name)

    def poll(self):
        if not self.first:
            return self.child.poll()
        self.first = False
        observed = self.child.poll()
        assert observed is None, 'Child must be held alive at the poll sample'
        os.write(self.release_fd, b'x')
        os.close(self.release_fd)
        self.release_fd = None
        self.barrier_exit = self.child.wait(timeout=5)
        return observed


class StartupCleanupTests(unittest.TestCase):
    def admission(self, name, code, diagnostic, *, timeout=False, kwargs=None,
                  rejection=None):
        parent = OUT / name
        parent.mkdir()
        child = AdmissionChild(code, diagnostic, timeout)
        connect = unittest.mock.Mock(side_effect=AssertionError('admission must not connect'))
        monitor = unittest.mock.Mock(side_effect=AssertionError('admission must not use QMP'))
        qt = unittest.mock.Mock(side_effect=AssertionError('admission must not use QTest'))
        def wait(rig, seconds=10):
            return child.wait(rig, seconds)
        try:
            with patch.object(dp.subprocess, 'Popen', child.popen), \
                 patch.object(dp.DpRig, 'connect', connect), \
                 patch.object(dp.DpRig, 'monitor', monitor), \
                 patch.object(dp.DpRig, 'qt', qt), \
                 patch.object(dp.DpRig, 'wait_exit', wait):
                call = lambda: dp.startup_rejected(
                    SimpleNamespace(qemu=Path('/controlled-not-qemu')), parent,
                    'case', **(kwargs or {'mdss': False}))
                if rejection:
                    with self.assertRaises(rejection):
                        call()
                else:
                    call()
            self.assertEqual(connect.call_count, 0)
            self.assertEqual(monitor.call_count, 0)
            self.assertEqual(qt.call_count, 0)
            self.assertEqual(child.wait_timeouts[0], 15)
            row = json.loads((parent/'case/cleanup.json').read_text())
            self.assertTrue(row['actually_waited_and_reaped'])
            self.assertTrue(row['wait_calls'])
            self.assertTrue(all(w['called'] == 'Popen.wait' for w in row['wait_calls']))
            self.assertTrue(all(v == 0 for v in row['counters'].values()))
            self.assertFalse(row['quit_sent'])
            self.assertTrue(all(v['not_opened'] for v in row['drains'].values()))
            if timeout:
                self.assertTrue(row['forced_terminate'])
                with self.assertRaises(AssertionError):
                    verify_cleanup(parent)
            elif code != 1:
                self.assertEqual(row['exit_code'], code)
                with self.assertRaises(AssertionError):
                    verify_cleanup(parent)
            else:
                self.assertEqual(row['exit_code'], 1)
                self.assertEqual(row['quit_not_applicable'], 'already-exited')
                self.assertFalse(row['forced_terminate'] or row['forced_kill'])
                self.assertEqual(len(verify_cleanup(parent)), 1)
            RESULTS.append({'case':name,'expected_admission_rejection':rejection is not None,
                            'code':row['exit_code'],'actually_waited_and_reaped':True,
                            'protocol_calls':0,'requested_first_wait_seconds':child.wait_timeouts[0],
                            'timeout_deadline_compressed':timeout,
                            'forced_cleanup_is_rejected_control':timeout})
        finally:
            child.finish()

    def test_mdss_rejection_waits_before_protocol(self):
        self.admission('mdss', 1, MDSS_ERROR)

    def test_supplier_rejection_waits_before_protocol(self):
        self.admission('supplier', 1, SUPPLIER_ERROR, kwargs={'irq_parent':False})

    def test_wrong_exit_is_not_admission_success(self):
        self.admission('wrong-exit', 0, MDSS_ERROR, rejection=AssertionError)

    def test_wrong_diagnostic_is_not_admission_success(self):
        self.admission('wrong-diagnostic', 1, 'unrelated error\n', rejection=AssertionError)

    def test_missing_diagnostic_is_not_admission_success(self):
        self.admission('missing-diagnostic', 1, '', rejection=AssertionError)

    def test_timeout_is_not_swallowed(self):
        self.admission('timeout', 1, MDSS_ERROR, timeout=True,
                       rejection=subprocess.TimeoutExpired)

    def race(self, code):
        parent = OUT / ('stale-poll-exit-' + str(code))
        directory = parent / 'case'
        directory.mkdir(parents=True)
        rig = Rig.__new__(Rig)
        rig.directory, rig.sockets = directory, Path(tempfile.mkdtemp(prefix='dp-race-'))
        rig.process, rig.peers, rig.closed = None, {}, False
        rig.expected_failure, rig.expected_exit = bool(code), code
        rig.request_id = 0
        rig.count = dict(qom_get=0,qom_set=0,qtest=0,memory=0,device_mmio=0,ram=0,cont=0)
        rig.events, rig.irq_events, rig.waits = [], [], []
        rig.irq, rig.intercepted = {0:False}, False
        rig.logs = {n:(directory/n).open('wb') for n in ('qemu.stdout','qemu.stderr')}
        rig.protocol = (directory/'protocol.jsonl').open('w')
        left, right = socket.socketpair()
        read_fd, write_fd = os.pipe()
        child = REAL_POPEN([sys.executable,'-c',RACE_CHILD,str(read_fd),
                           str(right.fileno()),str(code)],
                          pass_fds=(read_fd,right.fileno()),stdin=subprocess.DEVNULL,
                          stdout=rig.logs['qemu.stdout'],stderr=rig.logs['qemu.stderr'])
        right.close()
        os.close(read_fd)
        process = StalePoll(child, write_fd)
        rig.process = process
        rig.peers['qmp'] = Lines(left, rig.record, 'qmp')
        try:
            self.assertIn('QMP', json.loads(rig.peers['qmp'].receive()))
            rig.close()
            row = json.loads((directory/'cleanup.json').read_text())
            self.assertEqual(process.barrier_exit, code)
            self.assertEqual(row['exit_code'], code)
            self.assertTrue(row['actually_waited_and_reaped'])
            self.assertTrue(row['quit_sent'])
            self.assertFalse(row['quit_acknowledged'])
            self.assertTrue(row['quit_error'].startswith('BrokenPipeError:'), row)
            self.assertFalse(row['forced_kill'] or row['forced_terminate'])
            self.assertEqual(row['wait_calls'][0]['called'], 'Popen.wait')
            self.assertEqual(row['wait_calls'][0]['returned_exit_code'], code)
            with self.assertRaises(AssertionError):
                verify_cleanup(parent)
            RESULTS.append({'case':parent.name,'real_poll_sample':None,
                            'barrier_actual_wait_exit':process.barrier_exit,
                            'rig_actual_wait_exit':row['wait_calls'][0]['returned_exit_code'],
                            'actual_broken_pipe':True,'strict_cleanup_rejected':True,
                            'no_forced_cleanup':True})
        finally:
            if not rig.closed:
                rig.close()
            if process.release_fd is not None:
                os.close(process.release_fd)
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=5)
                self.fail('Race control leaked an owned child')

    def test_original_expected_exit_race_remains_strictly_rejected(self):
        self.race(1)

    def test_normal_quit_failure_remains_strictly_rejected(self):
        self.race(0)


def main():
    global OUT
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out',type=Path,required=True)
    args = parser.parse_args()
    if not __debug__:
        parser.error('Assertions in the tested transport require non-optimized Python')
    OUT = args.out.resolve()
    OUT.mkdir(parents=True,exist_ok=False)
    paths = [Path(__file__).resolve(),Path(dp.__file__).resolve(),
             Path(__file__).with_name('qce_bam_test_transport.py').resolve()]
    before = {str(p):sha(p) for p in paths}
    assert before[str(paths[-1])] == HELPER_SHA
    started = time.monotonic()
    result = unittest.TextTestRunner(verbosity=2).run(
        unittest.defaultTestLoader.loadTestsFromTestCase(StartupCleanupTests))
    after = {str(p):sha(p) for p in paths}
    report = {'schema':'tb371fc-dp-startup-cleanup-tests-v1',
              'passed':result.wasSuccessful() and before==after and len(RESULTS)==8,
              'tests_run':result.testsRun,'failures':len(result.failures),'errors':len(result.errors),
              'cases':RESULTS,'source_before':before,'source_after':after,
              'unchanged_shared_helper_sha256':HELPER_SHA,'source_unchanged':before==after,
              'qemu_executed':False,'guest_executed':False,
              'controlled_owned_python_children':True,'automatic_retries':0,
              'runtime_seconds':time.monotonic()-started}
    put_json(OUT/'result.json',report)
    print(json.dumps({'passed':report['passed'],'tests':result.testsRun,'result':str(OUT/'result.json')}))
    return 0 if report['passed'] else 1

if __name__ == '__main__':
    raise SystemExit(main())
