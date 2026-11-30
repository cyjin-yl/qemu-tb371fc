#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Guest SGI wake of a quiesced GIC interface during retained PSCI suspend.

Only CPUs 0 and 7 execute. All interrupt generation, GIC configuration,
acknowledgement, CPU_OFF and CPU_ON use real guest instructions. The host
writes mailbox RAM and reads architectural state; no IRQ interception,
model-state oracle, host MMIO writes, or migration streams are used.
"""
import argparse
import json
from pathlib import Path
import re
import struct
import subprocess
import tempfile
import time
import traceback

from qce_bam_test_transport import Rig, put_json, sha, verify_cleanup

HERE = Path(__file__).resolve().parent
BOX, STRIDE = 0x80210000, 0x1000
MAGIC, TARGET, SGI_BIT = 0x5053434957414b45, 7, 2
FIELDS = ('magic cpu boot_el request done op arg fid phase result preservation '
          'waker_before waker_after group_before group_after pending_before '
          'pending_after iar pending_eoi active_eoi boots context affinity '
          'sends fatal frequency bootstrap boot_pending timing sgi_value '
          'return_pc reserved').split()
SLEEP, SEND, AFFINITY, OFF, ON = range(1, 6)
CASES = ((0x40000004, 0xc4000001, False), (0x40000004, 0xc4000001, True),
         (0x4100c244, 0x84000001, False), (0x4100c244, 0x84000001, True))


class WakeRig(Rig):
    def __init__(self, args, directory, *, enabled=True):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=False)
        self.sockets = Path(tempfile.mkdtemp(prefix='psw-'))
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
        self.seq = {0: 0, TARGET: 0}
        self.logs = {name: (self.directory / name).open('wb')
                     for name in ('qemu.stdout', 'qemu.stderr')}
        self.protocol = (self.directory / 'protocol.jsonl').open('w')
        machine = 'tb371fc,ufs-enabled=off,psci-cpuidle-reference=' + ('on' if enabled else 'off')
        command = [str(Path(args.qemu).resolve()), '-M', machine,
                   '-accel', 'tcg,thread=single', '-m', '128M', '-smp', '8', '-S',
                   '-display', 'none', '-monitor', 'none', '-serial', 'null',
                   '-serial', 'null', '-d', 'guest_errors,invalid_mem',
                   '-qmp', f'unix:{self.sockets}/m,server=on,wait=off',
                   '-qtest', f'unix:{self.sockets}/t,server=on,wait=off',
                   '-qtest-log', str(self.directory / 'qtest-server.log'),
                   '-device', f'loader,file={args.probe},cpu-num=0']
        put_json(self.directory / 'command.json', command)
        try:
            self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                stdout=self.logs['qemu.stdout'], stderr=self.logs['qemu.stderr'])
            put_json(self.directory / 'child.json', {'pid': self.process.pid,
                     'created_by_this_fixture': True,
                     'signals_to_preexisting_processes': False})
            self.peers['qmp'] = self.connect('m', 'qmp')
            greeting = json.loads(self.peers['qmp'].receive())
            self.record({'qmp_receive': greeting})
            assert 'QMP' in greeting, greeting
            self.monitor('qmp_capabilities')
            self.peers['qtest'] = self.connect('t', 'qtest')
        except BaseException:
            self.close()
            raise

    def qt(self, command):
        # Refuse interrupt manipulation or host writes outside mailbox RAM.
        fields = command.split()
        if fields[0].startswith('write'):
            address = int(fields[1], 0)
            assert fields[0] == 'write'
            assert any(BOX + cpu * STRIDE <= address and
                       address + int(fields[2], 0) <= BOX + cpu * STRIDE + 256
                       for cpu in (0, TARGET)), command
        else:
            assert fields[0] in ('read', 'readl'), command
        return super().qt(command)

    def row(self, cpu):
        value = dict(zip(FIELDS, struct.unpack('<32Q',
                    self.read_ram(BOX + cpu * STRIDE, 256))))
        assert value['fatal'] == 0, ('guest exception', cpu, value)
        return value

    def wait_row(self, cpu, predicate, label, timeout=5):
        end = time.monotonic() + timeout
        while True:
            value = self.row(cpu)
            if predicate(value):
                return value
            assert time.monotonic() < end, (label, cpu, value)
            time.sleep(.005)

    def start(self):
        self.monitor('cont')
        for cpu in (0, TARGET):
            row = self.wait_row(cpu, lambda r: r['magic'] == MAGIC, 'CPU startup', 15)
            assert (row['cpu'], row['boot_el'], row['boots']) == (cpu, 8, 1), row
        assert self.row(0)['bootstrap'] == 0
        # Other cores were not started by CPU_ON.
        for cpu in range(1, TARGET):
            assert self.row(cpu)['magic'] == 0

    def issue(self, cpu, op, arg=0, fid=0, timing=False):
        self.seq[cpu] += 1
        base = BOX + cpu * STRIDE
        self.write_ram(base + FIELDS.index('op') * 8, struct.pack('<3Q', op, arg, fid))
        self.write_ram(base + FIELDS.index('timing') * 8, struct.pack('<Q', timing))
        self.write_ram(base + FIELDS.index('request') * 8, struct.pack('<Q', self.seq[cpu]))
        return self.seq[cpu]

    def finish(self, cpu):
        return self.wait_row(cpu, lambda r: r['done'] == self.seq[cpu], 'command completion')

    def call(self, cpu, op, arg=0):
        self.issue(cpu, op, arg)
        return self.finish(cpu)

    def registers(self, cpu):
        return self.monitor('human-monitor-command',
                            {'command-line': 'info registers', 'cpu-index': cpu})

    def wait_inside_smc(self):
        self.wait_row(TARGET, lambda r: r['phase'] == 2, 'SMC entry')
        end = time.monotonic() + 5
        while True:
            row = self.row(TARGET)
            registers = self.registers(TARGET)
            match = re.search(r'\bPC=([0-9a-fA-F]+)', registers)
            assert match, registers
            assert row['done'] != self.seq[TARGET], ('SMC returned before SGI', row)
            if int(match[1], 16) == row['return_pc']:
                return {'row': row, 'registers': registers}
            assert time.monotonic() < end, ('did not observe SMC wait', row, registers)
            time.sleep(.005)

    def gic_snapshot(self):
        base = 0x17a60000 + TARGET * 0x20000
        return {name: int(self.qt(f'readl {base + off:#x}')[0], 0)
                for name, off in [('waker', 0x14), ('group', 0x10080),
                                  ('enabled', 0x10100), ('pending', 0x10200),
                                  ('active', 0x10300)]}


def compile_probe(args, out):
    root = HERE / 'psci-wakeup'
    sources = {str(p.relative_to(HERE)): sha(p)
               for p in sorted(root.iterdir()) if p.is_file()}
    sources[Path(__file__).name] = sha(__file__)
    sources['qce_bam_test_transport.py'] = sha(HERE / 'qce_bam_test_transport.py')
    put_json(out / 'sources.json', sources)
    put_json(out / 'contract.json', json.loads((root / 'contract.json').read_text()))
    if args.probe:
        args.probe = str(Path(args.probe).resolve())
        assert Path(args.probe).is_file()
        return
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


def exercise_sleep(r, state, fid, already, baseline=False):
    request = r.issue(TARGET, SLEEP, state, fid, already)
    before = (r.wait_row(TARGET, lambda x: x['phase'] == 1, 'await pending SGI')
              if already else r.wait_inside_smc())
    sent = r.call(0, SEND, TARGET << 8)
    assert sent['sgi_value'] == 0x01070001, sent
    record = {'state': state, 'fid': fid,
              'timing': 'already-pending' if already else 'after-entry',
              'before_send': before, 'sender': sent}
    if baseline:
        start = time.monotonic()
        while time.monotonic() - start < 1:
            row = r.row(TARGET)
            assert row['done'] != request, ('baseline unexpectedly woke', row)
            time.sleep(.02)
        snapshot = r.gic_snapshot()
        registers = r.registers(TARGET)
        assert snapshot['pending'] & SGI_BIT and snapshot['enabled'] & SGI_BIT, snapshot
        assert snapshot['waker'] & 6 == 6, snapshot
        assert row['phase'] == 2 and row['group_before'] == 0, row
        assert int(re.search(r'\bPC=([0-9a-fA-F]+)', registers)[1], 16) == row['return_pc']
        record.update(observed='SGI pending; SMC did not resume within bounded observation',
                      row=row, gic=snapshot, registers=registers,
                      observation_seconds=time.monotonic() - start)
        return record
    row = r.finish(TARGET)
    assert row['phase'] == 4 and row['result'] == 0, row
    assert row['preservation'] == 0, row
    assert row['group_before'] == row['group_after'] == 0, row
    assert row['waker_before'] & 6 == row['waker_after'] & 6 == 6, row
    assert bool(row['pending_before'] & SGI_BIT) == already, row
    assert row['pending_after'] & SGI_BIT, row
    assert row['iar'] == 1, row
    assert not ((row['pending_eoi'] | row['active_eoi']) & SGI_BIT), row
    record.update(row=row, passed=True)
    return record


def exercise_off(r):
    prior = r.row(TARGET)
    request = r.issue(TARGET, OFF)
    r.wait_row(TARGET, lambda x: x['phase'] == 2, 'CPU_OFF entry')
    end = time.monotonic() + 5
    while True:
        affinity = r.call(0, AFFINITY)
        if affinity['result'] == 1:
            break
        assert time.monotonic() < end, ('CPU_OFF did not complete', affinity)
    sent = r.call(0, SEND, TARGET << 8)
    assert sent['sgi_value'] == 0x01070001, sent
    time.sleep(.1)
    after = r.call(0, AFFINITY)
    off_row = r.row(TARGET)
    snapshot = r.gic_snapshot()
    assert after['result'] == 1, after
    assert off_row['done'] != request and off_row['boots'] == prior['boots'], off_row
    assert snapshot['pending'] & SGI_BIT, snapshot
    on = r.call(0, ON)
    assert on['result'] == 0, on
    restarted = r.wait_row(TARGET, lambda x: x['magic'] == MAGIC and
                           x['boots'] == prior['boots'] + 1, 'explicit CPU_ON')
    assert restarted['context'] == TARGET, restarted
    assert r.call(0, AFFINITY)['result'] == 0
    r.seq[TARGET] = restarted['request']
    return {'passed': True, 'off_row': off_row, 'off_gic': snapshot,
            'sender': sent, 'affinity_after_sgi': after,
            'cpu_on': on, 'restarted': restarted}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--cc', default='aarch64-linux-gnu-gcc')
    parser.add_argument('--probe', help='Reuse the exact already-built normal guest ELF')
    parser.add_argument('--expect-blocked', action='store_true',
                        help='One bounded full16 control; never marks implementation passed')
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    report = {'schema': 'tb371fc-psci-sgi-wakeup-test-v1', 'passed': False,
              'baseline_control': args.expect_blocked, 'control_completed': False,
              'qemu_sha256': sha(args.qemu), 'cases': [], 'processes': []}
    try:
        compile_probe(args, out)
        report['probe_sha256'] = sha(args.probe)
        r = WakeRig(args, out / 'guest')
        try:
            r.start()
            cases = CASES[:1] if args.expect_blocked else CASES
            for state, fid, already in cases:
                report['cases'].append(exercise_sleep(r, state, fid, already,
                                                      args.expect_blocked))
                put_json(out / 'result.json', report)
            if args.expect_blocked:
                report['expected_missing_wake_observed'] = True
            else:
                report['cpu_off'] = exercise_off(r)
        finally:
            r.close()
        if not args.expect_blocked:
            off = WakeRig(args, out / 'feature-off', enabled=False)
            try:
                off.start()
                # The default original-format standby keeps its old wake path.
                # No new board WakeRequest may bypass the disabled interface.
                report['feature_off'] = exercise_sleep(off, 0, 0xc4000001,
                                                       False, baseline=True)
                report['feature_off']['passed'] = True
                report['feature_off']['scope'] = 'Original-format standby preserves disabled-profile wake behavior'
            finally:
                off.close()
        report['processes'] = verify_cleanup(out)
        assert len(report['processes']) == (1 if args.expect_blocked else 2)
        assert sha(args.qemu) == report['qemu_sha256']
        assert sha(args.probe) == report['probe_sha256']
        report['control_completed'] = True
        report['passed'] = not args.expect_blocked
    except BaseException as error:
        report['error'] = f'{type(error).__name__}: {error}'
        report['traceback'] = traceback.format_exc()
    finally:
        put_json(out / 'result.json', report)
    print(json.dumps({key: report.get(key) for key in
          ('passed', 'baseline_control', 'control_completed', 'expected_missing_wake_observed', 'error')},
          sort_keys=True), flush=True)
    return 0 if report['control_completed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
