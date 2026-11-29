#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Normal guest SPCOM software mailbox controls and a real GIC IRQ.

The oracle is the fixed vendor consumer and DT, with reference limits recorded
in contract.json. The host accesses only command/result RAM, never peripheral
MMIO, IRQ injection or model state. One normal QEMU-produced checkpoint is
restored without altering its contents. There are no malformed-stream cases.
"""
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
BOX, MAGIC = 0x80210000, 0x5350434f4d495251
STATUS, SET, CLEAR, MASK, SOCSET, ERROR = (0x0188101c, 0x01881020,
    0x01881024, 0x01881028, 0x01881030, 0x0188103c)
SPARES = (0x0188200c, 0x01882010, 0x01882014)
RO = (STATUS, ERROR, *SPARES)
WO = (SET, CLEAR, MASK, SOCSET)
INIT, PBL, BOTH, ALL = 1 << 24, 1 << 25, 0x03000000, 0xffffffff
READ, WRITE, ARM, SNAPSHOT, DISARM = range(1, 6)
FIELDS = ('magic boot_el boots request done op address value width result '
          'faults esr far elr access_active fatal irq_count irq_iar '
          'irq_status_before irq_status_after irq_clear group gic_pending '
          'gic_active phase arg reads writes counter target_intid irq_elr reserved').split()


class MailboxRig(Rig):
    def __init__(self, args, directory, *, enabled=False, legacy=False, incoming=False):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=False)
        self.sockets = Path(tempfile.mkdtemp(prefix='spc-'))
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
        self.seq = 0
        self.logs = {n: (self.directory / n).open('wb')
                     for n in ('qemu.stdout', 'qemu.stderr')}
        self.protocol = (self.directory / 'protocol.jsonl').open('w')
        machine = 'tb371fc,ufs-enabled=off'
        if enabled:
            machine += ',spcom-reference=on,spss-emulation-reference=absent'
        elif legacy:
            machine += ',spcom-reference=off'
        command = [str(Path(args.qemu).resolve()), '-M', machine,
                   '-accel', 'tcg,thread=single', '-m', '128M', '-smp', '8', '-S',
                   '-display', 'none', '-monitor', 'none', '-serial', 'null',
                   '-serial', 'null', '-d', 'unimp,guest_errors,invalid_mem',
                   '-qmp', f'unix:{self.sockets}/m,server=on,wait=off',
                   '-qtest', f'unix:{self.sockets}/t,server=on,wait=off',
                   '-qtest-log', str(self.directory / 'qtest-server.log'),
                   '-device', f'loader,file={args.probe},cpu-num=0']
        if legacy:
            command += ['-global', 'qcom-sm8250-spss-irq-mask.enabled-reference=on']
        if incoming:
            command += ['-incoming', 'defer']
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

    def monitor(self, execute, arguments=None):
        assert execute in ('qmp_capabilities', 'query-status', 'stop', 'cont',
                           'system_reset', 'migrate', 'migrate-incoming',
                           'query-migrate', 'quit'), execute
        return super().monitor(execute, arguments)

    def qt(self, command):
        fields = command.split()
        assert fields[0] in ('read', 'write'), command
        address, size = int(fields[1], 0), int(fields[2], 0)
        if fields[0] == 'write':
            assert (address, size) in ((BOX + 24, 8), (BOX + 40, 32)), command
        else:
            assert address == BOX and size == 256, command
        return super().qt(command)

    def row(self):
        row = dict(zip(FIELDS, struct.unpack('<32Q', self.read_ram(BOX, 256))))
        assert row['fatal'] == 0, ('unhandled guest exception', row)
        return row

    def wait_row(self, predicate, label, timeout=5):
        end = time.monotonic() + timeout
        while True:
            row = self.row()
            if predicate(row):
                return row
            assert time.monotonic() < end, (label, row)
            time.sleep(.005)

    def start(self, boots=1, restored=False):
        self.monitor('cont')
        row = self.wait_row(lambda r: r['magic'] == MAGIC and r['boots'] == boots,
                            'guest startup', 15)
        assert row['boot_el'] == 8 and row['target_intid'] == 384, row
        self.seq = row['request'] if restored else 0
        return row

    def call(self, op, address=0, value=0, width=4):
        self.seq += 1
        self.write_ram(BOX + 40, struct.pack('<4Q', op, address, value, width))
        self.write_ram(BOX + 24, struct.pack('<Q', self.seq))
        return self.wait_row(lambda r: r['done'] == self.seq, 'guest command')

    def stop(self):
        self.monitor('stop')
        assert self.monitor('query-status')['status'] == 'paused'


def compile_probe(args, out):
    root = HERE / 'spcom-mailbox'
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--cc', default='aarch64-linux-gnu-gcc')
    parser.add_argument('--probe', help='Reuse a previously built normal guest ELF')
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    report = {'schema': 'tb371fc-spcom-mailbox-test-v1', 'passed': False,
              'qemu_sha256': sha(args.qemu), 'checks': [], 'operations': [],
              'processes': [], 'snapshots': [], 'model_state_oracle': False,
              'host_peripheral_writes': False, 'host_irq_injection': False,
              'secure_processor_readiness_verified': False,
              'cross_leaf_access_atomicity_verified': False,
              'soc2sp_remote_consumption_verified': False}

    def check(name, **details):
        report['checks'].append({'name': name, 'passed': True, **details})
        put_json(out / 'result.json', report)

    def access(r, op, address, value=0, width=4, *, fault=False, expected=None):
        row = r.call(op, address, value, width)
        report['operations'].append({'fixture': r.directory.name, 'op': op,
            'address': address, 'value': value, 'width': width,
            'expect_abort': fault, 'expected_value': expected, 'row': row})
        assert row['faults'] == int(fault), ('access outcome', address, row)
        if fault:
            assert row['far'] == address and row['esr'] >> 26 == 0x25, row
            assert row['esr'] & 63 == 0x10, row
            assert bool(row['esr'] & 64) == (op == WRITE), row
        elif expected is not None:
            assert row['result'] == expected, ('architectural value', address, row)
        return row

    def read(r, address, expected=None, **kwargs):
        return access(r, READ, address, expected=expected, **kwargs)

    def write(r, address, value, **kwargs):
        return access(r, WRITE, address, value, **kwargs)

    def quiet(r, count):
        time.sleep(.03)
        row = r.call(SNAPSHOT)
        assert row['irq_count'] == count, row
        assert not ((row['gic_pending'] | row['gic_active']) & 1), row
        return row

    def irq(r, count, before, after):
        r.wait_row(lambda x: x['irq_count'] == count, 'real IRQ exception')
        row = r.call(SNAPSHOT)
        assert row['irq_iar'] == 384 and row['group'] == 0, row
        assert (row['irq_status_before'], row['irq_status_after']) == (before, after), row
        assert not ((row['gic_pending'] | row['gic_active']) & 1), row
        return row

    def errors_zero(r):
        for addr in (ERROR, *SPARES):
            read(r, addr, 0)

    try:
        compile_probe(args, out)
        report['probe_sha256'] = sha(args.probe)
        # Default and historical mask-only profiles keep the old access scope.
        for name, legacy in [('default-off', False), ('legacy-mask-only', True)]:
            r = MailboxRig(args, out / name, legacy=legacy)
            try:
                r.start(); r.call(ARM, value=0)
                for address in RO:
                    read(r, address, fault=True)
                for address, value in ((SET, BOTH), (CLEAR, BOTH), (SOCSET, 1)):
                    write(r, address, value, fault=True)
                write(r, MASK, ALL ^ BOTH, fault=not legacy)
                read(r, MASK, fault=True)
                quiet(r, 0)
            finally:
                r.close()
            check(name + '-access-contract-unchanged')

        source = MailboxRig(args, out / 'source', enabled=True)
        try:
            source.start()
            read(source, 0x01fc8004, 1)  # Explicit no-SPU emulation input.
            read(source, STATUS, 0); errors_zero(source)
            source.call(ARM, value=0)
            quiet(source, 0)
            check('absent-profile-has-no-autonomous-status-error-or-irq')

            # A known mask requires a guest write. Zero is not invented as a
            # physical reset value. A software SET is retained while unknown.
            write(source, SET, INIT); read(source, STATUS, INIT)
            quiet(source, 0)
            write(source, CLEAR, INIT); read(source, STATUS, 0)
            write(source, MASK, ALL)
            write(source, SET, INIT); write(source, SET, PBL)
            write(source, SET, INIT); read(source, STATUS, BOTH)
            write(source, SET, 0); write(source, CLEAR, 0)
            read(source, STATUS, BOTH); quiet(source, 0)
            write(source, CLEAR, INIT); read(source, STATUS, PBL)
            write(source, CLEAR, BOTH); read(source, STATUS, 0)
            check('guest-w1s-w1c-idempotence-and-mask-gating')

            write(source, SET, BOTH)
            source.call(ARM, value=INIT)
            write(source, MASK, ALL ^ INIT)
            first = irq(source, 1, BOTH, PBL)
            source.call(ARM, value=PBL)
            write(source, MASK, ALL ^ PBL)
            second = irq(source, 2, PBL, 0)
            source.call(ARM, value=BOTH)
            write(source, MASK, ALL ^ BOTH)
            write(source, SET, BOTH)
            third = irq(source, 3, BOTH, 0)
            check('software-set-and-selective-unmask-drive-real-edge-irq',
                  irqs=[first, second, third], spi_index=352, architectural_intid=384)

            write(source, MASK, ALL); write(source, SET, PBL)
            for address in WO:
                read(source, address, fault=True)
            for address in RO:
                write(source, address, ALL, fault=True)
            for width in (1, 2):
                for address in RO:
                    read(source, address, width=width, fault=True)
                for address in WO:
                    write(source, address, 1, width=width, fault=True)
            for address, value in ((SET, INIT | 1), (CLEAR, PBL | 1), (SOCSET, 2)):
                write(source, address, value, fault=True)
            read(source, 0x0188102c, fault=True)  # Unimplemented gap, not a bank.
            write(source, SOCSET, 1); write(source, SOCSET, 1)
            write(source, SOCSET, 0)
            read(source, STATUS, PBL); errors_zero(source); quiet(source, 3)
            check('nine-leaf-access-directions-and-source-bit-rejection',
                  widths_checked=[1, 2, 4], cross_leaf_8byte_access_not_claimed=True,
                  soc2sp_remote_consumption_not_claimed=True)

            # Reset must discard the pending notification and the previously
            # programmed mask. The following SET cannot generate IRQ until
            # this newly booted guest actually programs MASK again.
            write(source, MASK, 0)
            old_boots = source.row()['boots']
            source.stop(); source.monitor('system_reset')
            source.start(boots=old_boots + 1)
            read(source, STATUS, 0); errors_zero(source)
            source.call(ARM, value=INIT)
            write(source, SET, INIT); read(source, STATUS, INIT)
            quiet(source, 0)
            write(source, MASK, ALL ^ BOTH)
            after_reset = irq(source, 1, INIT, 0)
            check('reset-clears-notifications-and-requires-new-mask-write', row=after_reset)

            # Ordinary checkpoint: PBL is latched and masked, INIT is unmasked
            # but not yet set. A SET after restore must use the migrated mask,
            # without a new MASK write that could conceal lost configuration.
            write(source, MASK, ALL ^ INIT)
            write(source, SET, PBL)
            write(source, SOCSET, 1)
            source.call(ARM, value=BOTH)
            read(source, STATUS, PBL); before = quiet(source, 1)
            source.stop()
            stream = out / 'normal-checkpoint.mig'
            source.monitor('migrate', file_channels(stream))
            assert source.migrate_wait()['status'] == 'completed'
            saved = {'path': str(stream), 'bytes': stream.stat().st_size,
                     'sha256': sha(stream), 'produced_by_qemu': True,
                     'contents_modified': False, 'before': before}
            report['snapshots'].append(saved)
            put_json(out / 'result.json', report)
        finally:
            source.close()

        target = MailboxRig(args, out / 'restored', enabled=True, incoming=True)
        try:
            target.monitor('migrate-incoming', file_channels(stream))
            assert target.migrate_wait()['status'] == 'completed'
            restored = target.start(boots=before['boots'], restored=True)
            assert restored['irq_count'] == 1, restored
            read(target, STATUS, PBL); errors_zero(target)
            quiet(target, 1)
            write(target, SET, INIT)
            resumed_irq = irq(target, 2, BOTH, 0)
            errors_zero(target)
            assert sha(stream) == saved['sha256'] and stream.stat().st_size == saved['bytes']
            check('unmodified-normal-checkpoint-retains-latches-and-mask',
                  restored=restored, irq=resumed_irq, stream_sha256=saved['sha256'])
        finally:
            target.close()
        report['processes'] = verify_cleanup(out)
        assert len(report['processes']) == 4
        assert all(p['counters']['qom_get'] == p['counters']['qom_set'] == 0
                   and p['counters']['device_mmio'] == 0 for p in report['processes'])
        assert sha(args.qemu) == report['qemu_sha256']
        assert sha(args.probe) == report['probe_sha256']
        report['passed'] = True
    except BaseException as error:
        report['error'] = f'{type(error).__name__}: {error}'
        report['traceback'] = traceback.format_exc()
    finally:
        put_json(out / 'result.json', report)
    print(json.dumps({k: report.get(k) for k in ('passed', 'error')}, sort_keys=True), flush=True)
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
