#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Execute the bounded PSCI idle policy through real guest SMC instructions."""
import argparse
import json
from pathlib import Path
import struct
import subprocess
import tempfile
import time
import traceback

from qce_bam_test_transport import Rig, file_channels, put_json, sha, verify_cleanup

HERE = Path(__file__).resolve().parent
BOX, CONTROL, STRIDE = 0x80210000, 0x80200000, 0x1000
MAGIC = 0x5053434950524f42
FEATURES, MODE = 0x8400000a, 0x8400000f
SUSPEND = (0x84000001, 0xc4000001)
STATES = (0x40000004, 0x4100c244)
MASK64 = (1 << 64) - 1
UNSUPPORTED, INVALID = MASK64, MASK64 - 1


class PsciRig(Rig):
    """Same foreground TCG and mailbox arrangement as the DSU execution test."""
    def __init__(self, args, directory, *, enabled=False, incoming=False):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=False)
        self.sockets = Path(tempfile.mkdtemp(prefix='psci-'))
        self.process = None
        self.peers = {}
        self.closed = False
        self.expected_failure = False
        self.expected_exit = 0
        self.request_id = 0
        self.count = dict(qom_get=0, qom_set=0, qtest=0, memory=0,
                          device_mmio=0, ram=0, cont=0)
        self.events, self.irq_events, self.waits = [], [], []
        self.irq = {0: False}
        self.intercepted = False
        self.seq = [0] * 8
        self.operations = []
        self.logs = {name: (self.directory / name).open('wb')
                     for name in ('qemu.stdout', 'qemu.stderr')}
        self.protocol = (self.directory / 'protocol.jsonl').open('w')
        machine = 'tb371fc,ufs-enabled=off'
        if enabled:
            machine += ',psci-cpuidle-reference=on'
        command = [str(Path(args.qemu).resolve()), '-M', machine,
                   '-accel', 'tcg,thread=single', '-m', '128M', '-smp', '8', '-S',
                   '-display', 'none', '-monitor', 'none', '-serial', 'null',
                   '-serial', 'null', '-d', 'guest_errors,invalid_mem',
                   '-qmp', f'unix:{self.sockets}/m,server=on,wait=off',
                   '-qtest', f'unix:{self.sockets}/t,server=on,wait=off',
                   '-qtest-log', str(self.directory / 'qtest-server.log'),
                   '-device', f'loader,file={args.probe},cpu-num=0']
        if incoming:
            command += ['-incoming', 'defer']
        put_json(self.directory / 'command.json', command)
        try:
            self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                stdout=self.logs['qemu.stdout'], stderr=self.logs['qemu.stderr'])
            self.peers['qmp'] = self.connect('m', 'qmp')
            greeting = json.loads(self.peers['qmp'].receive())
            self.record({'qmp_receive': greeting})
            assert 'QMP' in greeting
            self.monitor('qmp_capabilities')
            self.peers['qtest'] = self.connect('t', 'qtest')
        except BaseException:
            self.close()
            raise

    def row(self, cpu):
        row = struct.unpack('<32Q', self.read_ram(BOX + cpu * STRIDE, 256))
        assert row[16] == 0, ('guest exception', cpu, row)
        return row

    def start(self):
        self.monitor('cont')
        deadline = time.monotonic() + 15
        while True:
            rows = [self.row(n) for n in range(8)]
            if all(r[:3] == (MAGIC, n, 8) for n, r in enumerate(rows)):
                break
            assert time.monotonic() < deadline, 'eight CPUs did not start'
            time.sleep(.005)
        assert struct.unpack('<8Q', self.read_ram(CONTROL, 64)) == (1,) + (0,) * 7
        self.seq = [r[3] for r in rows]

    def issue(self, fid, arg0=0, *, cpu=0, ticks=0, wait=True):
        self.seq[cpu] += 1
        address = BOX + cpu * STRIDE
        self.write_ram(address + 5 * 8, struct.pack('<5Q', fid, arg0, 0,
                                                   0x123456789abcdef0, ticks))
        self.write_ram(address + 3 * 8, struct.pack('<Q', self.seq[cpu]))
        if wait:
            return self.finish(cpu)
        deadline = time.monotonic() + 10
        while self.row(cpu)[10] != 1:
            assert time.monotonic() < deadline, 'suspend did not start'
            time.sleep(.002)
        return self.seq[cpu]

    def finish(self, cpu):
        deadline = time.monotonic() + 10
        while True:
            row = self.row(cpu)
            if row[4] == self.seq[cpu]:
                break
            assert time.monotonic() < deadline, ('SMC timeout', cpu, row)
            time.sleep(.002)
        assert row[:3] == (MAGIC, cpu, 8) and row[10] == 2, row
        assert row[17] == 0, ('caller X19/SP changed', row)
        record = dict(cpu=cpu, sequence=row[3], function=row[5], arg0=row[6],
                      result=row[11], before=row[12], after=row[13],
                      timer_status=row[14], pending=row[15], preservation=row[17])
        self.operations.append(record)
        put_json(self.directory / 'operations.json', self.operations)
        return record

    def call(self, fid, arg0=0, **kwargs):
        return self.issue(fid, arg0, **kwargs)['result']

    def wake(self, cpu):
        # Set a real GIC redistributor pending bit; never intercept its output.
        self.qt(f'writel {0x17a70200 + cpu * 0x20000:#x} 0x40000000')

    def stop(self):
        self.monitor('stop')
        assert self.monitor('query-status')['running'] is False


def compile_probe(args, out):
    root = HERE / 'psci-cpuidle'
    args.probe = str(out / 'probe.elf')
    command = [args.cc, '-O2', '-Wall', '-Wextra', '-Werror', '-ffreestanding',
               '-fno-builtin', '-fno-stack-protector', '-fno-pie', '-mstrict-align',
               '-mgeneral-regs-only', '-march=armv8.2-a', '-nostdlib', '-static',
               '-Wl,--build-id=none', '-T', str(root / 'link.ld'),
               str(root / 'start.S'), str(root / 'probe.c'), '-o', args.probe]
    put_json(out / 'compile-command.json', command)
    result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
    (out / 'compile.log').write_bytes(result.stdout)
    assert result.returncode == 0, 'guest probe compile failed; see compile.log'


def features(r, expected):
    for cpu in range(8):
        for fid in SUSPEND:
            assert r.call(FEATURES, fid, cpu=cpu) == expected
    assert r.call(FEATURES, MODE) == (0 if expected else UNSUPPORTED)
    assert r.call(FEATURES, 0x8400000e) == UNSUPPORTED  # SYSTEM_SUSPEND absent.


def timer_wake(r, fid, state, cpu):
    ticks = r.row(cpu)[18] // 20
    assert ticks > 0
    value = r.issue(fid, state, cpu=cpu, ticks=ticks)
    assert value['result'] == 0, value
    assert value['after'] - value['before'] >= ticks, value
    assert value['timer_status'] & 4, value
    assert value['pending'] & (1 << 30), value


def save(r, path):
    r.stop()
    r.monitor('migrate', file_channels(path))
    assert r.migrate_wait()['status'] == 'completed'
    return dict(path=str(path), bytes=path.stat().st_size, sha256=sha(path))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--cc', default='aarch64-linux-gnu-gcc')
    parser.add_argument('--baseline-only', action='store_true')
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    (out / 'streams').mkdir()
    report = dict(schema='tb371fc-psci-cpuidle-reference-test-v1', passed=False,
                  baseline_only=args.baseline_only, qemu_sha256=sha(args.qemu),
                  checks=[], processes=[], migrations=[],
                  scope='SMC negotiation and platform-coordinated standby downgrade',
                  context_loss_verified=False, physical_idle_verified=False)
    def check(name):
        report['checks'].append(dict(name=name, passed=True))
    try:
        compile_probe(args, out)
        report['probe_sha256'] = sha(args.probe)
        off = PsciRig(args, out / 'off')
        try:
            off.start()
            features(off, 0)
            for mode in (0, 1, 2):
                assert off.call(MODE, mode) == UNSUPPORTED
            for fid in SUSPEND:
                for state in STATES:
                    assert off.call(fid, state) == INVALID
                timer_wake(off, fid, 0, 0)
            if not args.baseline_only:
                report['migrations'].append(save(off, out / 'streams/off.mig'))
        finally:
            off.close()
        check('default-original-format-and-real-timer-standby-unchanged')
        if not args.baseline_only:
            source = PsciRig(args, out / 'source', enabled=True)
            try:
                source.start()
                features(source, 2)
                for mode, expected in ((0, 0), (1, UNSUPPORTED), (2, INVALID),
                                       (0x100000000, 0), (0x100000001, UNSUPPORTED)):
                    assert source.call(MODE, mode) == expected
                assert source.call(FEATURES, 0x100000000 | SUSPEND[1]) == 2
                assert source.call(FEATURES, 0x95c1ba5e) == UNSUPPORTED
                assert source.call(0x95c1ba5e, STATES[0]) == UNSUPPORTED
                changed = source.raw_monitor('qom-set', {
                    'path': '/machine', 'property': 'psci-cpuidle-reference', 'value': False})
                assert 'fixed after creation' in changed['error']['desc']
                check('eight-cpu-features-pc-only-mode-and-immutable-selection')
                invalid = (0, 4, 0x0100c244, 0x00010004, 0x40000005,
                           0x4100c245, 0x50000004, 0x60000004, 0xc0000004)
                for fid in SUSPEND:
                    for state in invalid:
                        assert source.call(fid, state) == INVALID
                    for cpu in (0, 7):
                        for state in STATES:
                            timer_wake(source, fid, state, cpu)
                    timer_wake(source, fid, 0x100000000 | STATES[0], 0)
                check('exact-states-u32-abi-and-actual-timer-gic-wakeup')
                source.stop()
                source.write_ram(CONTROL, bytes(80))
                for cpu in range(8):
                    source.write_ram(BOX + cpu * STRIDE, bytes(256))
                source.monitor('system_reset')
                source.start()
                features(source, 2)
                check('reset-preserves-static-policy-and-restarts-eight-cpus')
                request = source.issue(SUSPEND[1], STATES[0], wait=False)
                time.sleep(.03)
                assert source.row(0)[4] != request, 'suspend returned without wakeup'
                assert source.call(FEATURES, SUSPEND[1], cpu=7) == 2
                assert source.row(0)[4] != request
                report['migrations'].append(save(source, out / 'streams/on.mig'))
            finally:
                source.close()
            target = PsciRig(args, out / 'target', enabled=True, incoming=True)
            try:
                target.monitor('migrate-incoming', file_channels(out / 'streams/on.mig'))
                assert target.migrate_wait()['status'] == 'completed'
                target.start()
                assert target.row(0)[4] != target.seq[0]
                assert target.call(FEATURES, SUSPEND[0], cpu=7) == 2
                assert target.row(0)[4] != target.seq[0]
                target.wake(0)
                value = target.finish(0)
                assert value['result'] == 0 and value['pending'] & (1 << 30), value
                timer_wake(target, SUSPEND[0], STATES[1], 7)
                check('halted-standby-migrates-and-wakes-at-retained-caller')
            finally:
                target.close()
            for name, enabled, stream in (
                    ('on-to-off', False, 'on.mig'), ('off-to-on', True, 'off.mig')):
                mismatch = PsciRig(args, out / name, enabled=enabled, incoming=True)
                try:
                    mismatch.expected_exit = 1
                    mismatch.monitor('migrate-incoming', file_channels(out / 'streams' / stream))
                    assert mismatch.wait_exit(30) == 1
                    diagnostic = mismatch.stderr()
                    # A GIC configuration section can reject before the board.
                    profile_reasons = (
                        'tb371fc-psci-cpuidle-config',
                        "Loading VM subsection 'arm_gicv3/wakeup-reference' "
                        "in 'arm_gicv3' failed: 0 != 1",
                        'Incoming GIC WakeRequest profile mismatch',
                    )
                    assert any(reason in diagnostic for reason in profile_reasons), diagnostic
                    assert mismatch.count['cont'] == 0
                finally:
                    mismatch.close()
            check('migration-profile-mismatch-rejected-both-directions')
        report['processes'] = verify_cleanup(out)
        assert len(report['processes']) == (1 if args.baseline_only else 5)
        assert sha(args.qemu) == report['qemu_sha256']
        report['passed'] = True
    except BaseException as error:
        report['error'] = f'{type(error).__name__}: {error}'
        report['traceback'] = traceback.format_exc()
    finally:
        put_json(out / 'result.json', report)
    print(json.dumps(dict(passed=report['passed'], checks=len(report['checks']),
                          baseline_only=args.baseline_only, report=str(out / 'result.json'))))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
