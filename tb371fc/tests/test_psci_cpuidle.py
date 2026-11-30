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
SLEEP, KEEP_SLEEP, VHE, BLOCK_PMR = 1, 2, 4, 8
DISABLE_TIMER, ACTIVE_TIMER, DISABLE_DIST, PRIORITY_FF = 16, 32, 64, 128
SEND_SGI, SGI_INTID = MASK64, 5
HCR_HOST = (1 << 31) | (1 << 34) | (1 << 27)
GICR = 0x17a60000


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
        machine = 'tb371fc,ufs-enabled=off,hyp-timer-ppi=10'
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

    def issue(self, fid, arg0=0, *, cpu=0, ticks=0, flags=0, wait=True):
        self.seq[cpu] += 1
        address = BOX + cpu * STRIDE
        self.write_ram(address + 5 * 8, struct.pack('<5Q', fid, arg0, 0,
                                                   0x123456789abcdef0, ticks))
        self.write_ram(address + 19 * 8, struct.pack('<Q', flags))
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
                      timer_status=row[14], pending=row[15], preservation=row[17],
                      flags=row[19], waker_before=row[20], group_before=row[21],
                      pmr_before=row[22], iar_before=row[23], iar_after=row[24],
                      waker_after=row[25], group_after=row[26], pmr_after=row[27],
                      hcr=row[28], pending_after=row[29], timer_intid=row[30],
                      priority_before=row[31])
        self.operations.append(record)
        put_json(self.directory / 'operations.json', self.operations)
        return record

    def call(self, fid, arg0=0, **kwargs):
        return self.issue(fid, arg0, **kwargs)['result']

    def readl(self, address):
        return int(self.qt(f'readl {address:#x}')[0], 0)

    def writel(self, address, value):
        self.qt(f'writel {address:#x} {value:#x}')

    def sgi(self, target, sender=7):
        assert sender != target
        assert self.call(SEND_SGI, target, cpu=sender) == 0

    def remains_asleep(self, cpu, seconds=.03):
        time.sleep(seconds)
        row = self.row(cpu)
        assert row[10] == 1 and row[4] != self.seq[cpu], row
        assert self.readl(GICR + cpu * 0x20000 + 0x14) & 6 == 6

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


def closed_gic_wake(value, *, irq, keep=False):
    """The guest observes the closed GIC before restoring it itself."""
    assert value['result'] == 0 and value['preservation'] == 0, value
    assert value['waker_before'] & 6 == 6, value
    assert value['group_before'] == 0 and value['pmr_before'] == 0, value
    assert value['iar_before'] == 1023, value
    if irq is not None:
        assert value['pending'] & (1 << irq), value
    if keep:
        assert value['waker_after'] & 6 == 6 and value['group_after'] == 0, value
        assert value['iar_after'] == 1023, value
    else:
        assert value['waker_after'] & 6 == 0 and value['group_after'] == 1, value
        assert value['pmr_after'] == 0xf8, value  # Five implemented priority bits.
        assert value['iar_after'] == (1023 if irq is None else irq), value
    assert value['pending_after'] == 0, value


def sleeping_timer(r, fid, state, cpu, flags=SLEEP | BLOCK_PMR):
    ticks = r.row(cpu)[18] // 20
    value = r.issue(fid, state, cpu=cpu, ticks=ticks, flags=flags)
    irq = 26 if flags & VHE else 30
    assert value['timer_intid'] == irq, value
    assert value['after'] - value['before'] >= ticks, value
    assert value['timer_status'] & 4, value
    if flags & VHE:
        assert value['hcr'] == HCR_HOST, value
    if flags & PRIORITY_FF:
        assert value['priority_before'] == 255, value
    closed_gic_wake(value, irq=irq, keep=bool(flags & KEEP_SLEEP))
    return value


def reset(r):
    r.stop()
    r.write_ram(CONTROL, bytes(80))
    for cpu in range(8):
        r.write_ram(BOX + cpu * STRIDE, bytes(256))
    r.monitor('system_reset')
    r.start()


def mutate_stream(source, destination, *, contradiction=False, duplicate=False,
                  old_identity=1):
    """Mutate only a recorded wire field; retain the original process stream."""
    data = bytearray(source.read_bytes())
    if contradiction or duplicate:
        name = b'arm_gicv3_cpu/wake-request'
        marker = bytes((5, len(name))) + name + struct.pack('>I', 1)
        offsets, position = [], 0
        while (position := data.find(marker, position)) >= 0:
            offsets.append(position)
            position += len(marker)
        assert len(offsets) == 8, offsets
        offset = offsets[0] + len(marker)
        assert data[offset] == 0
        if duplicate:
            # Repeat the exact optional subsection, including its latch byte.
            # The receiver must reject it, even though both values agree.
            record = bytes(data[offsets[0]:offset + 1])
            data[offset + 1:offset + 1] = record
        else:
            data[offset] = 1  # Latch true with saved ProcessorSleep false.
    else:
        name = b'tb371fc-psci-cpuidle-config'
        marker = name + struct.pack('>III', 0, 1, 3)
        assert data.count(marker) == 1
        offset = data.index(marker) + len(marker) - 4
        data[offset:offset + 4] = struct.pack('>I', old_identity)
    destination.write_bytes(data)
    return dict(path=str(destination), bytes=len(data), sha256=sha(destination),
                mutation_offset=offset, synthetic_wire_mutation=True,
                purpose='latch-without-sleep' if contradiction else 'old-profile-identity')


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
    report = dict(schema='tb371fc-psci-cpuidle-reference-test-v2', passed=False,
                  baseline_only=args.baseline_only, qemu_sha256=sha(args.qemu),
                  checks=[], processes=[], migrations=[],
                  scope='SMC negotiation, retained standby and independent latched GIC wake',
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
                ticks = off.row(0)[18] // 100
                off.issue(SUSPEND[1], 0, ticks=ticks,
                          flags=SLEEP | BLOCK_PMR, wait=False)
                off.remains_asleep(0, .1)
                assert off.readl(GICR + 0x10200) & (1 << 30)
                reset(off)
                features(off, 0)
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
                for index, fid in enumerate(SUSPEND):
                    sleeping_timer(source, fid, STATES[index], index * 7)
                    sleeping_timer(source, fid, STATES[1 - index], index * 7,
                                   SLEEP | BLOCK_PMR | VHE | PRIORITY_FF)
                check('closed-group-sleep-pmr-and-vhe-hyp-timer-wake')
                # The pending timer cannot wake until each independent gate opens.
                for flag, release in (
                        (DISABLE_TIMER, (GICR + 0x10100, 1 << 30)),
                        (ACTIVE_TIMER, (GICR + 0x10380, 1 << 30)),
                        (DISABLE_DIST, (0x17a00000, source.readl(0x17a00000)))):
                    ticks = source.row(0)[18] // 100
                    source.issue(SUSPEND[1], STATES[0], ticks=ticks,
                                 flags=SLEEP | BLOCK_PMR | flag, wait=False)
                    source.remains_asleep(0, .1)
                    assert source.readl(GICR + 0x10200) & (1 << 30)
                    source.writel(*release)
                    closed_gic_wake(source.finish(0), irq=30)
                check('disabled-distributor-individual-and-active-pending-do-not-wake')
                source.issue(SUSPEND[0], STATES[1],
                             flags=SLEEP | BLOCK_PMR, wait=False)
                source.remains_asleep(0)
                source.sgi(0)
                closed_gic_wake(source.finish(0), irq=SGI_INTID)
                check('real-other-cpu-sgi-wakes-closed-gic-without-injecting-an-irq')
                sleeping_timer(source, SUSPEND[1], STATES[0], 6,
                               SLEEP | BLOCK_PMR | KEEP_SLEEP)
                source.issue(0x84000002, cpu=6,
                             flags=SLEEP | BLOCK_PMR | KEEP_SLEEP, wait=False)
                source.remains_asleep(6)
                source.sgi(6)
                source.remains_asleep(6)
                check('psci-off-stays-off-with-a-latched-wake-and-new-pending-sgi')
                reset(source)
                features(source, 2)
                check('reset-preserves-static-policy-and-restarts-eight-cpus')
                request = source.issue(SUSPEND[1], STATES[0],
                                       flags=SLEEP | BLOCK_PMR, wait=False)
                source.remains_asleep(0)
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
                target.sgi(0)
                closed_gic_wake(target.finish(0), irq=SGI_INTID)
                timer_wake(target, SUSPEND[0], STATES[1], 7)
                check('closed-gic-standby-migrates-and-wakes-at-retained-caller')
                sleeping_timer(target, SUSPEND[1], STATES[0], 0,
                               SLEEP | BLOCK_PMR | VHE | KEEP_SLEEP)
                assert target.readl(GICR + 0x10200) == 0
                report['migrations'].append(save(target, out / 'streams/latched.mig'))
            finally:
                target.close()
            latched = PsciRig(args, out / 'latched-target', enabled=True, incoming=True)
            try:
                latched.monitor('migrate-incoming', file_channels(out / 'streams/latched.mig'))
                assert latched.migrate_wait()['status'] == 'completed'
                latched.start()
                value = latched.issue(SUSPEND[1], STATES[0],
                                      flags=SLEEP | BLOCK_PMR | VHE | KEEP_SLEEP)
                assert value['pending'] == 0
                closed_gic_wake(value, irq=None, keep=True)
                value = latched.issue(SUSPEND[1], STATES[0],
                                      flags=SLEEP | BLOCK_PMR | VHE)
                assert value['pending'] == 0
                closed_gic_wake(value, irq=None)
                latched.issue(SUSPEND[1], STATES[0],
                              flags=SLEEP | BLOCK_PMR, wait=False)
                latched.remains_asleep(0)
                latched.sgi(0)
                closed_gic_wake(latched.finish(0), irq=SGI_INTID)
                check('withdrawn-pending-latch-survives-process-migration-until-guest-wakes')
                sleeping_timer(latched, SUSPEND[0], STATES[1], 0,
                               SLEEP | BLOCK_PMR | KEEP_SLEEP)
                reset(latched)
                latched.issue(SUSPEND[1], STATES[0],
                              flags=SLEEP | BLOCK_PMR, wait=False)
                latched.remains_asleep(0)
                latched.sgi(0)
                closed_gic_wake(latched.finish(0), irq=SGI_INTID)
                check('reset-clears-latched-request-and-requires-a-new-real-event')
                report['migrations'].append(save(latched, out / 'streams/awake.mig'))
            finally:
                latched.close()
            report['migrations'].append(mutate_stream(
                out / 'streams/awake.mig', out / 'streams/contradictory.mig',
                contradiction=True))
            report['migrations'].append(mutate_stream(
                out / 'streams/awake.mig', out / 'streams/duplicate-wake.mig',
                duplicate=True))
            report['migrations'].append(mutate_stream(
                out / 'streams/on.mig', out / 'streams/old-profile.mig'))
            report['migrations'].append(mutate_stream(
                out / 'streams/on.mig', out / 'streams/old-retained-profile.mig',
                old_identity=2))
            for name, enabled, stream in (
                    ('on-to-off', False, 'on.mig'), ('off-to-on', True, 'off.mig'),
                    ('contradictory', True, 'contradictory.mig'),
                    ('duplicate-wake', True, 'duplicate-wake.mig'),
                    ('old-profile', True, 'old-profile.mig'),
                    ('old-retained-profile', True, 'old-retained-profile.mig')):
                mismatch = PsciRig(args, out / name, enabled=enabled, incoming=True)
                try:
                    mismatch.expected_exit = 1
                    mismatch.monitor('migrate-incoming', file_channels(out / 'streams' / stream))
                    assert mismatch.wait_exit(30) == 1
                    errors = mismatch.stderr()
                    if name == 'contradictory':
                        assert 'inconsistent incoming WakeRequest state' in errors, errors
                    elif name == 'duplicate-wake':
                        assert 'duplicate incoming WakeRequest state' in errors, errors
                    elif name in ('old-profile', 'old-retained-profile'):
                        assert 'tb371fc-psci-cpuidle-config' in errors, errors
                    else:
                        reasons = (
                            'tb371fc-psci-cpuidle-config',
                            'inconsistent incoming WakeRequest state',
                            'unexpected or duplicate incoming WakeRequest state',
                            "Loading VM subsection 'arm_gicv3/wakeup-reference' "
                            "in 'arm_gicv3' failed: 0 != 2",
                            'Incoming GIC WakeRequest profile mismatch',
                            'Incoming CPU PSCI WakeRequest profile mismatch',
                        )
                        assert any(reason in errors for reason in reasons), errors
                    assert mismatch.count['cont'] == 0
                finally:
                    mismatch.close()
            check('migration-profile-mismatch-old-identity-and-contradictory-latch-rejected')
        report['processes'] = verify_cleanup(out)
        assert len(report['processes']) == (1 if args.baseline_only else 10)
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
