#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Eight-CPU DSU cycle-only and CPU_CYCLES profile regression."""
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
BOX = 0x80210000
CONTROL = 0x80200000
STRIDE = 0x1000
MAGIC = 0x44535550524f4245
PMCR = 0x51000040
CYCLE = 1 << 31
GIC_PENDING = 1 << 18  # SPI 50 is GIC INTID 82.
MASK64 = (1 << 64) - 1
PROFILE = 0x44535501
EVENT_PROFILE = 0x44535502
EVENT_PMCR = PMCR | (6 << 11)
EVENT_MASK = CYCLE | 0x3f


class DsuRig(Rig):
    def __init__(self, args, directory, *, enabled=True, incoming=False,
                 events=False, frequency=100_000_000):
        self.event_profile = events
        self.frequency = frequency if events else 1_000_000_000
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=False)
        self.sockets = Path(tempfile.mkdtemp(prefix='dsu-'))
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
        machine = 'tb371fc,ufs-enabled=off,counter-exact=on'
        if events:
            assert enabled
            machine += f',dsu-pmu-events=on,dsu-pmu-frequency-hz={frequency}'
        else:
            machine += ',dsu-pmu-cycle-only=' + ('on' if enabled else 'off')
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
            expected_profile = EVENT_PROFILE if events else PROFILE if enabled else 0
            assert self.snapshot()['profile-id'] == expected_profile
        except BaseException:
            self.close()
            raise

    def snapshot(self):
        keys = ['profile-id', 'cycle-count', 'counter-enable', 'interrupt-enable',
                'overflow', 'control', 'frequency-hz']
        if self.event_profile:
            keys += ['programmable-counters', 'fraction']
            keys += [f'event{i}-{kind}' for i in range(6) for kind in ('count', 'type')]
        return {key: self.monitor('qom-get', {'path': '/machine/dsu-pmu', 'property': key})
                for key in keys}

    def start(self):
        self.monitor('cont')
        deadline = time.monotonic() + 15
        while True:
            rows = [struct.unpack('<32Q', self.read_ram(BOX + n * STRIDE, 256)) for n in range(8)]
            assert all(row[16] == 0 for row in rows), rows
            if (all(row[0] == MAGIC and row[1] == n and row[2] == 8
                    for n, row in enumerate(rows)) and
                    struct.unpack('<8Q', self.read_ram(CONTROL, 64)) == (1,) + (0,) * 7):
                break
            assert time.monotonic() < deadline, 'eight actual CPUs did not start'
            time.sleep(.005)
        assert struct.unpack('<8Q', self.read_ram(CONTROL, 64)) == (1,) + (0,) * 7
        self.seq = [row[4] for row in rows]

    def stop(self):
        self.monitor('stop')
        assert self.monitor('query-status')['running'] is False

    def op(self, reg, value=None, *, cpu=0, el=2, trap=None):
        self.seq[cpu] += 1
        seq = self.seq[cpu]
        address = BOX + cpu * STRIDE
        self.write_ram(address + 6 * 8,
                       struct.pack('<4Q', el, reg, int(value is not None),
                                   0 if value is None else value & MASK64))
        self.write_ram(address + 4 * 8, struct.pack('<Q', seq))
        deadline = time.monotonic() + 10
        while True:
            row = struct.unpack('<32Q', self.read_ram(address, 256))
            assert row[16] == 0, ('unexpected guest exception', cpu, row)
            if row[5] == seq:
                break
            assert time.monotonic() < deadline, ('guest command timeout', cpu, reg, seq)
            time.sleep(.002)
        assert row[0:3] == (MAGIC, cpu, 8)
        assert row[4:10] == (seq, seq, el, reg, int(value is not None),
                             0 if value is None else value & MASK64)
        record = dict(cpu=cpu, sequence=seq, el=el, reg=reg,
                      write=value is not None, input=value, output=row[10],
                      traps=row[11], trap_el=row[12], esr=row[13], elr=row[14], pc=row[15])
        self.operations.append(record)
        put_json(self.directory / 'operations.json', self.operations)
        if trap is None:
            assert row[11] == 0, record
        else:
            assert row[11] == 1 and (row[12], row[13] >> 26) == trap, record
            assert row[14] == row[15], record
        return row[10]

    def gic_pending(self):
        return bool(self.op(14) & GIC_PENDING)

    def clear_gic_pending(self):
        self.op(14, GIC_PENDING)


def compile_probe(args, out):
    root = HERE / 'dsu-pmu'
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


def exact_probe_and_shared(r):
    assert r.op(0, el=1) == PMCR
    assert r.op(11, el=1) == r.op(12, el=1) == 0
    pending = r.op(4, el=1)
    r.op(4, pending, el=1)
    for cpu in range(8):
        value = 0x100000000 + cpu
        r.op(8, value, cpu=cpu, el=1)
        for reader in (0, 7):
            assert r.op(8, cpu=reader, el=1) == value
    assert r.snapshot()['frequency-hz'] == 1_000_000_000


def register_semantics_and_privilege(r):
    r.op(0, 0)
    for set_reg, clear_reg in ((1, 2), (6, 7), (3, 4)):
        r.op(set_reg, MASK64)
        assert r.op(set_reg) == r.op(clear_reg) == CYCLE
        r.op(clear_reg, 0x7fffffff)
        assert r.op(set_reg) == CYCLE
        r.op(clear_reg, CYCLE)
        assert r.op(set_reg) == 0
    r.op(8, 0x123456789abcdef0)
    for selector in (0, 6, 31, MASK64):
        r.op(5, selector)
        assert r.op(5) == selector & 31
        r.op(9, MASK64)
        r.op(10, MASK64)
        assert r.op(9) == r.op(10) == 0
        assert r.op(8) == 0x123456789abcdef0
    r.op(3, CYCLE)
    r.op(0, 2)  # P is ineffective with N=0, and must not clear overflow.
    assert r.op(8) == 0x123456789abcdef0 and r.op(4) == CYCLE
    r.op(0, 4)  # C is self-clearing, independent of sticky overflow.
    assert r.op(8) == 0 and r.op(4) == CYCLE and r.op(0) == PMCR
    r.op(0, MASK64)
    assert r.op(0) == PMCR | 1
    r.op(0, 0)
    r.op(4, CYCLE)
    for reg in (11, 12):
        r.op(reg, MASK64, el=1, trap=(1, 0))
    r.op(15, trap=(2, 0))  # EL1-encoded PMMDCR is not implemented.
    for reg in range(13):
        r.op(reg, el=0, trap=(1, 0))
        r.op(reg, MASK64, el=0, trap=(1, 0))
    for cpu in range(8):
        assert r.op(13, cpu=cpu) == 1 << 12
    r.op(13, 0)
    assert r.op(13) == 0 and r.op(13, cpu=1) == 1 << 12
    assert r.op(0, el=1) == PMCR  # ACTLR gates writes, not reads.
    r.op(1, CYCLE, el=1, trap=(2, 0x18))
    expected_esr = (0x18 << 26) | (1 << 25) | (3 << 20) | (1 << 17) | (15 << 10) | (5 << 1)
    assert r.operations[-1]['esr'] == expected_esr
    assert r.op(1) == 0
    for reg in (11, 12):  # Read-only failure takes priority over write gating.
        r.op(reg, 0, el=1, trap=(1, 0))
    r.op(13, MASK64)
    assert r.op(13) == 1 << 12
    r.op(1, CYCLE, el=1)
    assert r.op(1) == CYCLE
    r.op(2, CYCLE)


def cycles_pause_and_irq(r):
    r.op(8, 100)
    r.op(1, CYCLE)
    r.op(0, 1)
    first = r.op(8)
    time.sleep(.025)
    second = r.op(8)
    assert second > first >= 100
    r.stop()
    before = r.snapshot()
    time.sleep(.05)
    assert r.snapshot() == before, 'paused diagnostic state changed'
    r.start()
    assert r.op(8) >= second
    r.op(0, 0)
    r.op(2, CYCLE)
    r.op(7, CYCLE)
    r.op(4, CYCLE)
    r.clear_gic_pending()
    assert not r.gic_pending()
    r.op(8, MASK64 - 100_000_000)  # 100ms at the declared virtual 1GHz.
    r.op(6, CYCLE)
    r.op(1, CYCLE)
    r.op(0, 1)
    deadline = time.monotonic() + 5
    # Read the actual GIC SPI input state, not a DSU getter that could synthesize
    # the overflow lazily. No interrupt-output interception is installed.
    while not r.gic_pending():
        assert time.monotonic() < deadline, 'cycle overflow did not signal GIC SPI50'
        time.sleep(.005)
    assert r.op(4) == CYCLE
    r.op(0, 0)
    r.op(7, CYCLE)
    r.clear_gic_pending()
    assert not r.gic_pending()
    assert r.op(4) == CYCLE
    r.op(6, CYCLE)
    assert r.gic_pending(), 'pending overflow did not reassert on unmask'
    r.op(4, CYCLE)
    r.clear_gic_pending()
    assert not r.gic_pending()


def reset_device(r):
    r.stop()
    r.write_ram(CONTROL, bytes(64))
    for cpu in range(8):
        r.write_ram(BOX + cpu * STRIDE, bytes(256))
    r.monitor('system_reset')
    assert r.monitor('query-status')['running'] is False
    r.start()
    assert r.op(0) == PMCR
    assert all(r.op(reg) == 0 for reg in (1, 3, 5, 6, 8))
    assert all(r.op(13, cpu=cpu) == 1 << 12 for cpu in range(8))
    r.clear_gic_pending()
    assert not r.gic_pending()


def save(r, path):
    r.stop()
    r.monitor('migrate', file_channels(path))
    status = r.migrate_wait()
    assert status['status'] == 'completed'
    return dict(path=str(path), bytes=path.stat().st_size, sha256=sha(path))


def restore(r, path, expected):
    r.monitor('migrate-incoming', file_channels(path))
    assert r.migrate_wait()['status'] == 'completed'
    assert r.monitor('query-status')['running'] is False
    assert r.snapshot() == expected, 'DSU state changed across migration'
    r.start()
    assert r.op(8, cpu=7) == 0x123456789abcdef0
    assert r.op(3) == CYCLE and r.gic_pending()
    assert r.op(13) == 0 and r.op(13, cpu=7) == 1 << 12
    r.op(1, 0, el=1, trap=(2, 0x18))


def events_registers_and_privilege(r):
    assert r.op(0) == EVENT_PMCR
    assert r.op(11) == 1 << 17 and r.op(12) == 0
    assert r.snapshot()['programmable-counters'] == 6
    for cpu in range(8):
        assert r.op(13, cpu=cpu) == 1 << 12
        r.op(5, cpu % 6, cpu=cpu)
        r.op(9, MASK64, cpu=cpu)
        r.op(10, 0xdeadbeef00001000 + cpu, cpu=cpu)
        for reader in (0, 7):
            assert r.op(9, cpu=reader) == 0xa000ffff
            assert r.op(10, cpu=reader) == 0x1000 + cpu
    for selector in (6, 31, MASK64):
        r.op(5, selector)
        assert r.op(5) == selector & 31
        r.op(9, MASK64)
        r.op(10, MASK64)
        assert r.op(9) == r.op(10) == 0
    for set_reg, clear_reg in ((1, 2), (6, 7), (3, 4)):
        r.op(set_reg, MASK64)
        assert r.op(set_reg) == r.op(clear_reg) == EVENT_MASK
        r.op(clear_reg, 0x7fffffc0)  # Every unimplemented counter stays RES0.
        assert r.op(set_reg) == EVENT_MASK
        r.op(clear_reg, EVENT_MASK)
        assert r.op(set_reg) == 0
    r.op(8, 0x123456789abcdef0)
    r.op(3, EVENT_MASK)
    r.op(0, 2)
    for selector in range(6):
        r.op(5, selector)
        assert r.op(10) == 0 and r.op(9) == 0xa000ffff
    assert r.op(8) == 0x123456789abcdef0 and r.op(4) == EVENT_MASK
    r.op(0, 4)
    assert r.op(8) == 0 and r.op(4) == EVENT_MASK
    r.op(4, EVENT_MASK)
    r.op(13, 0)
    r.op(1, 1, el=1, trap=(2, 0x18))
    assert r.op(1) == 0
    for reg, value in ((11, 1 << 17), (12, 0)):
        r.op(reg, MASK64, el=1)  # Full-profile CEID writes ignore ACTLR gating.
        assert r.op(reg, el=1) == value
    r.op(13, 1 << 12)
    hcr = r.op(18)
    r.op(18, hcr | (1 << 20))
    r.op(0, el=1, trap=(2, 0x18))
    r.op(1, 1, el=1, trap=(2, 0x18))
    r.op(18, hcr)
    for reg in range(13):
        r.op(reg, el=0, trap=(1, 0))
        r.op(reg, MASK64, el=0, trap=(1, 0))
    r.op(15, trap=(2, 0))


def events_clock_and_filters(r):
    r.op(0, 6)
    types = (0x11, 0xa0000011, 0x80000011, 0x20000011, 0x17, 0xffff)
    for i, event_type in enumerate(types):
        r.op(5, i)
        r.op(9, event_type)
        r.op(10, 1000 + i * 100)
    r.op(8, 10000)
    r.op(1, EVENT_MASK)
    reference_hz = r.op(17)
    assert reference_hz == 19_200_000
    r.op(0, 1)
    t0 = r.op(16)
    c0 = r.op(8)
    t1 = r.op(16)
    time.sleep(.025)
    t2 = r.op(16)
    c1 = r.op(8)
    t3 = r.op(16)
    r.op(0, 0)
    # Bracket actual guest samples against the independent architectural timer.
    # One reference tick may straddle each sample, including integer rounding.
    slack = 2 * ((r.frequency + reference_hz - 1) // reference_hz) + 2
    lower = (t2 - t1) * r.frequency // reference_hz - slack
    upper = (t3 - t0) * r.frequency // reference_hz + slack
    assert lower <= c1 - c0 <= upper, (lower, c1 - c0, upper)
    counts = []
    for i in range(6):
        r.op(5, i)
        counts.append(r.op(10))
    assert counts[0] > 1000 and counts[1] - counts[0] == 100
    assert counts[2:] == [1200, 1300, 1400, 1500], counts
    r.stop()
    before = r.snapshot()
    time.sleep(.05)
    assert r.snapshot() == before
    r.start()
    return dict(frequency_hz=r.frequency, reference_hz=reference_hz,
                reference_samples=[t0, t1, t2, t3], cycle_samples=[c0, c1],
                lower_bound=lower, upper_bound=upper, event_counts=counts)


def events_overflow_irq(r):
    r.op(0, 0)
    r.op(2, EVENT_MASK)
    r.op(7, EVENT_MASK)
    r.op(4, EVENT_MASK)
    r.clear_gic_pending()
    assert not r.gic_pending()
    r.op(5, 5)
    r.op(9, 0x11)
    r.op(10, (1 << 32) - 1 - r.frequency // 100)
    r.op(6, 1 << 5)
    r.op(1, 1 << 5)
    r.op(0, 1)
    deadline = time.monotonic() + 5
    # Observe the actual GIC input without a DSU read to cause lazy overflow.
    while not r.gic_pending():
        assert time.monotonic() < deadline, 'event overflow did not signal SPI50'
        time.sleep(.005)
    r.op(0, 0)
    assert r.op(4) == 1 << 5
    r.op(7, 1 << 5)
    r.clear_gic_pending()
    assert not r.gic_pending()
    r.op(6, 1 << 5)
    assert r.gic_pending()
    r.op(4, 1 << 5)
    r.clear_gic_pending()
    assert not r.gic_pending()


def prepare_events_migration(r):
    r.op(0, 0)
    for i in range(6):
        r.op(5, i)
        r.op(9, 0xa0000011 if i % 2 else 0x20000011)
        r.op(10, 0x1000 + i)
    r.op(8, 0x123456789abcdef0)
    r.op(1, EVENT_MASK)
    r.op(3, CYCLE | 0x21)
    r.op(6, CYCLE | 0x21)
    r.op(13, 0)
    assert r.gic_pending()


def restore_events(r, path, expected):
    r.monitor('migrate-incoming', file_channels(path))
    assert r.migrate_wait()['status'] == 'completed'
    assert r.monitor('query-status')['running'] is False
    assert r.snapshot() == expected, 'event bank/fraction changed across migration'
    r.start()
    assert r.op(8, cpu=7) == 0x123456789abcdef0
    for i in range(6):
        r.op(5, i, cpu=7)
        assert r.op(10, cpu=0) == 0x1000 + i
        assert r.op(9, cpu=0) == (0xa0000011 if i % 2 else 0x20000011)
    assert r.op(3) == CYCLE | 0x21 and r.gic_pending()
    assert r.op(13) == 0 and r.op(13, cpu=7) == 1 << 12
    r.op(1, 0, el=1, trap=(2, 0x18))


def reject_configuration(args, out, suffix):
    command = [str(Path(args.qemu).resolve()), '-M', 'tb371fc,ufs-enabled=off,' + suffix,
               '-accel', 'tcg,thread=single', '-m', '128M', '-smp', '8', '-S',
               '-display', 'none', '-monitor', 'none', '-serial', 'null', '-serial', 'null']
    result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, timeout=10)
    record = dict(command=command, exit_code=result.returncode,
                  stderr=result.stderr.decode(errors='replace'))
    assert result.returncode == 1 and 'dsu-pmu' in record['stderr'], record
    put_json(out, record)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', required=True)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--cc', default='aarch64-linux-gnu-gcc')
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    (out / 'streams').mkdir()
    report = dict(schema='tb371fc-dsu-pmu-profiles-test-v2', passed=False,
                  checks=[], processes=[], migrations=[], rejected_migrations=[],
                  cpu_count=8, profile_id=PROFILE, programmable_counters=0,
                  cpu_cycles_profile_id=EVENT_PROFILE, cpu_cycles_event_counters=6,
                  configuration_rejections=[],
                  irq_intid=82, output_interception_installed=False,
                  original_android_executed=False, qemu_sha256=sha(args.qemu))
    def check(name):
        report['checks'].append(dict(name=name, passed=True))
    try:
        compile_probe(args, out)
        report['probe_sha256'] = sha(args.probe)
        off = DsuRig(args, out / 'off', enabled=False)
        try:
            off.start()
            for reg in range(13):
                off.op(reg, trap=(2, 0))
            off_stream = out / 'streams/off.mig'
            report['off_stream'] = save(off, off_stream)
        finally:
            off.close()
        check('default-off-system-registers-undefined')

        source = DsuRig(args, out / 'source')
        try:
            source.start()
            exact_probe_and_shared(source)
            check('original-probe-and-eight-cpu-shared-state')
            register_semantics_and_privilege(source)
            check('masks-selector-reset-commands-and-privilege')
            cycles_pause_and_irq(source)
            check('cycle-progress-paused-state-and-real-gic-overflow')
            reset_device(source)
            check('system-reset-clears-shared-device-state')
            source.op(8, 0x123456789abcdef0)
            source.op(1, CYCLE)
            source.op(5, 31)
            source.op(3, CYCLE)
            source.op(6, CYCLE)
            assert source.gic_pending()
            source.op(13, 0)
            on_stream = out / 'streams/on.mig'
            report['migrations'].append(save(source, on_stream))
            expected = source.snapshot()
        finally:
            source.close()
        for name in ('target', 'return'):
            target = DsuRig(args, out / name, incoming=True)
            try:
                restore(target, on_stream, expected)
                if name == 'target':
                    on_stream = out / 'streams/return.mig'
                    report['migrations'].append(save(target, on_stream))
            finally:
                target.close()
        check('enabled-migration-roundtrip-preserves-counter-irq-and-actlr')

        for name, mode, stream in (('on-to-off', False, out / 'streams/on.mig'),
                                   ('off-to-on', True, off_stream)):
            target = DsuRig(args, out / name, enabled=mode, incoming=True)
            try:
                target.expected_exit = 1
                target.monitor('migrate-incoming', file_channels(stream))
                assert target.wait_exit(30) == 1
                diagnostic = target.stderr()
                assert 'tb371fc-dsu-pmu' in diagnostic or 'DSU' in diagnostic, diagnostic
                assert target.count['cont'] == target.count['ram'] == 0
                report['rejected_migrations'].append(dict(name=name, exit_code=1,
                                                         diagnostic=diagnostic))
            finally:
                target.close()
        check('migration-profile-mismatch-rejected-in-both-directions')

        # A non-divisor frequency exercises the fractional phase in real saves.
        frequency = 100_000_003
        source = DsuRig(args, out / 'events-source', events=True, frequency=frequency)
        try:
            source.start()
            events_registers_and_privilege(source)
            check('six-shared-slots-masks-ceid-and-per-cpu-access-gates')
            report['frequency_observation'] = events_clock_and_filters(source)
            check('declared-frequency-security-filters-and-paused-state')
            events_overflow_irq(source)
            check('event-overflow-reaches-real-gic-and-obeys-mask')
            prepare_events_migration(source)
            event_stream = out / 'streams/events.mig'
            report['migrations'].append(save(source, event_stream))
            event_expected = source.snapshot()
        finally:
            source.close()
        for name in ('events-target', 'events-return'):
            target = DsuRig(args, out / name, events=True, frequency=frequency, incoming=True)
            try:
                restore_events(target, event_stream, event_expected)
                if name == 'events-target':
                    event_stream = out / 'streams/events-return.mig'
                    report['migrations'].append(save(target, event_stream))
                    event_expected = target.snapshot()
            finally:
                target.close()
        check('events-migration-roundtrip-preserves-bank-fraction-irq-and-actlr')

        mismatches = (
            ('events-to-cycle', True, False, frequency, event_stream),
            ('cycle-to-events', True, True, frequency, out / 'streams/on.mig'),
            ('events-to-off', False, False, frequency, event_stream),
            ('off-to-events', True, True, frequency, off_stream),
            ('events-frequency-mismatch', True, True, frequency + 1, event_stream),
        )
        for name, enabled, events, hz, stream in mismatches:
            target = DsuRig(args, out / name, enabled=enabled, events=events,
                            frequency=hz, incoming=True)
            try:
                target.expected_exit = 1
                target.monitor('migrate-incoming', file_channels(stream))
                assert target.wait_exit(30) == 1
                diagnostic = target.stderr()
                assert 'tb371fc-dsu-pmu' in diagnostic or 'DSU' in diagnostic, diagnostic
                assert target.count['cont'] == target.count['ram'] == 0
                report['rejected_migrations'].append(dict(name=name, exit_code=1,
                                                         diagnostic=diagnostic))
            finally:
                target.close()
        check('events-profile-and-frequency-mismatches-rejected')

        for hz in (1, 1_000_000_000):
            rig = DsuRig(args, out / f'frequency-{hz}', events=True, frequency=hz)
            try:
                assert rig.snapshot()['frequency-hz'] == hz
                assert rig.snapshot()['programmable-counters'] == 6
            finally:
                rig.close()
        invalid = ('dsu-pmu-events=on,dsu-pmu-cycle-only=on',
                   'dsu-pmu-events=on,dsu-pmu-frequency-hz=0',
                   'dsu-pmu-events=on,dsu-pmu-frequency-hz=1000000001',
                   'dsu-pmu-frequency-hz=100000000')
        for i, suffix in enumerate(invalid):
            report['configuration_rejections'].append(
                reject_configuration(args, out / f'configuration-rejection-{i}.json', suffix))
        check('frequency-bounds-and-exclusive-profile-configuration')
        report['processes'] = verify_cleanup(out)
        assert len(report['processes']) == 16
        assert len(report['checks']) == 13
        assert sha(args.qemu) == report['qemu_sha256']
        report['passed'] = True
    except BaseException as error:
        report['error'] = f'{type(error).__name__}: {error}'
        report['traceback'] = traceback.format_exc()
    finally:
        put_json(out / 'result.json', report)
    print(json.dumps(dict(passed=report['passed'], checks=len(report['checks']),
                          report=str(out / 'result.json'))))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
