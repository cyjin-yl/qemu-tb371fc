#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Guest SPSS GLINK advertisement and outbound doorbell without a peer.

Normal QEMU checkpoints are read as serialization evidence, never modified.
No QOM state oracle, peripheral host writes, IRQ injection, or fabricated RX.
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

from qce_bam_test_transport import Rig, file_channels, put_json, sha, verify_cleanup

HERE = Path(__file__).resolve().parent
BOX, MAGIC = 0x80210000, 0x474c494e4b4e4f50
ADDRESS, SIZE, SEND = 0x01885008, 0x01885010, 0x0188501c
CFG_PA, CFG_BYTES, FIFO_BYTES = 0x80903468, 0x1018, 0x800
VERSION_WORD = 0x0000000100010000
IRQ_BITS = 0x30000000
READ, WRITE, SNAPSHOT, INIT_CFG, POST_VERSION, IAR = range(1, 7)
FIELDS = ('magic boot_el boots request done op address value width result '
          'faults esr far elr access_active fatal irq_count irq_iar group '
          'gic_pending gic_active phase counter reads writes cfg_pa tx_tail '
          'tx_head tx_size rx_tail rx_head rx_size tx_word tx_other_nonzero '
          'rx_nonzero guard_bad gic_enabled gic_group pmr gic_control').split()
FIELDS += [f'reserved_{i}' for i in range(24)]
assert len(FIELDS) == 64


class GlinkRig(Rig):
    def __init__(self, args, directory, *, enabled=False, spcom=False, incoming=False):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=False)
        self.sockets = Path(tempfile.mkdtemp(prefix='glk-'))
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
            machine += ',spss-glink-reference=on,spss-emulation-reference=absent'
        if spcom:
            machine += ',spcom-reference=on'
        command = [str(Path(args.qemu).resolve()), '-M', machine,
                   '-accel', 'tcg,thread=single', '-m', '128M', '-smp', '8', '-S',
                   '-display', 'none', '-monitor', 'none', '-serial', 'null',
                   '-serial', 'null', '-d', 'unimp,guest_errors,invalid_mem',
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
            assert address == BOX and size == 512, command
        return super().qt(command)

    def row(self):
        row = dict(zip(FIELDS, struct.unpack('<64Q', self.read_ram(BOX, 512))))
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
        assert row['boot_el'] == 8, row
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
    root = HERE / 'spss-glink'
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


def wire_observation(path, expected, purpose):
    """Inspect a normal QEMU-produced stream; never change or manufacture one.

    The output tuple is compared with independently chosen guest submissions.
    This is a serialization check, not architectural MMIO readback or evidence
    that a remote processor has accepted an advertisement or doorbell.
    """
    original_hash = sha(path)
    data = path.read_bytes()
    name = b'qcom-sm8250-spss-irq-mask/glink'
    header = b'\x05' + bytes([len(name)]) + name + struct.pack('>I', 1)
    offsets = [m.start() for m in re.finditer(re.escape(header), data)]
    assert len(offsets) == 1, ('normal stream subsection occurrence', offsets)
    offset = offsets[0] + len(header)
    assert offset + 21 <= len(data)
    fields = ('profile', 'address', 'size', 'last_send', 'written')
    values = dict(zip(fields, struct.unpack('>IQIIB', data[offset:offset + 21])))
    assert values == expected, ('serialization differs from guest submissions', values, expected)
    assert sha(path) == original_hash
    return {'purpose': purpose, 'path': str(path), 'bytes': len(data),
            'sha256': original_hash, 'section_offset': offsets[0],
            'section_version': 1, 'payload_bytes': 21, 'observed': values,
            'expected': expected, 'passed': True, 'contents_modified': False,
            'qemu_produced': True, 'guest_readback_claimed': False,
            'remote_acceptance_claimed': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--cc', default='aarch64-linux-gnu-gcc')
    parser.add_argument('--probe', help='Reuse a previously built normal guest ELF')
    args = parser.parse_args()
    out = args.out.resolve(); out.mkdir(parents=True, exist_ok=False)
    report = {'schema': 'tb371fc-spss-glink-reference-test-v1', 'passed': False,
              'qemu_sha256': sha(args.qemu), 'checks': [], 'operations': [],
              'processes': [], 'serialization_checks': [],
              'host_peripheral_writes': False, 'host_irq_injection': False,
              'model_state_oracle': False, 'qom_used': False,
              'remote_peer_acceptance_verified': False,
              'firmware_readiness_verified': False,
              'cross_leaf_atomicity_verified': False}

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
            assert row['result'] == expected, (address, row)
        return row

    def read(r, address, width=4, **kwargs):
        return access(r, READ, address, width=width, **kwargs)

    def write(r, address, value, width=4, **kwargs):
        return access(r, WRITE, address, value, width, **kwargs)

    def quiet(r, layout=False):
        time.sleep(.05)
        row = r.call(IAR)
        assert row['result'] == 1023 and row['irq_count'] == 0, row
        assert row['group'] == 1 and row['pmr'] == 0xf0, row
        assert row['gic_control'] & 2, row
        assert row['gic_enabled'] & IRQ_BITS == IRQ_BITS, row
        assert row['gic_group'] & IRQ_BITS == IRQ_BITS, row
        assert not ((row['gic_pending'] | row['gic_active']) & IRQ_BITS), row
        if layout:
            assert row['cfg_pa'] == CFG_PA, row
            assert (row['tx_tail'], row['tx_head'], row['tx_size']) == (0, 8, FIFO_BYTES), row
            assert (row['rx_tail'], row['rx_head'], row['rx_size']) == (0, 0, FIFO_BYTES), row
            assert row['tx_word'] == VERSION_WORD, row
            assert row['tx_other_nonzero'] == row['rx_nonzero'] == row['guard_bad'] == 0, row
        return row

    def publish(r):
        initial = r.call(INIT_CFG, CFG_PA)
        assert initial['tx_head'] == initial['tx_word'] == 0, initial
        assert initial['tx_size'] == initial['rx_size'] == FIFO_BYTES, initial
        write(r, ADDRESS, CFG_PA, 8)
        write(r, SIZE, CFG_BYTES)
        row = r.call(POST_VERSION)
        assert row['faults'] == 0, row
        return quiet(r, layout=True)

    def invalid_accesses(r):
        for address, width in ((ADDRESS, 8), (SIZE, 4), (SEND, 4)):
            read(r, address, width, fault=True)
        for width in (1, 2, 4):
            write(r, ADDRESS, CFG_PA, width, fault=True)
        # Every attempted access stays inside its own leaf. A wider bus
        # transaction spanning separate leaves can be split by QEMU.
        for width in (1, 2):
            write(r, SIZE, CFG_BYTES, width, fault=True)
            write(r, SEND, 1, width, fault=True)
        read(r, 0x01885014, fault=True)
        return quiet(r, layout=True)

    def save(r, name, expected, purpose):
        r.stop()
        path = out / name
        r.monitor('migrate', file_channels(path))
        assert r.migrate_wait()['status'] == 'completed'
        observation = wire_observation(path, expected, purpose)
        report['serialization_checks'].append(observation)
        put_json(out / 'result.json', report)
        return path

    expected_written = dict(profile=0x474c4b31, address=CFG_PA,
                            size=CFG_BYTES, last_send=1, written=7)
    expected_reset = dict(profile=0x474c4b31, address=0, size=0,
                          last_send=0, written=0)
    try:
        compile_probe(args, out)
        report['probe_sha256'] = sha(args.probe)
        off = GlinkRig(args, out / 'default-off')
        try:
            off.start()
            for addr, value, width in ((ADDRESS, CFG_PA, 8), (SIZE, CFG_BYTES, 4), (SEND, 1, 4)):
                write(off, addr, value, width, fault=True)
                read(off, addr, width, fault=True)
            quiet(off)
        finally:
            off.close()
        check('default-off-does-not-map-glink-control-leaves')

        # The integrated GPU branch previously created a second GLINK owner
        # whenever SPCOM was selected. Exercise CPU faults with the mailbox
        # enabled to prove it no longer enables those independent GLINK leaves.
        mailbox = GlinkRig(args, out / 'spcom-only', spcom=True)
        try:
            mailbox.start()
            read(mailbox, 0x0188101c, expected=0)
            for addr, value, width in ((ADDRESS, CFG_PA, 8), (SIZE, CFG_BYTES, 4), (SEND, 1, 4)):
                write(mailbox, addr, value, width, fault=True)
                read(mailbox, addr, width, fault=True)
            quiet(mailbox)
        finally:
            mailbox.close()
        check('spcom-only-keeps-independent-glink-leaves-unmapped')

        single = GlinkRig(args, out / 'glink-only', enabled=True)
        try:
            single.start()
            read(single, 0x0188101c, fault=True)  # SPCOM remains disabled.
            row = publish(single)
            check('glink-only-guest-advertisement-version-and-no-peer', row=row)
            row = invalid_accesses(single)
            check('glink-only-write-only-contained-access-contract', row=row)
        finally:
            single.close()

        source = GlinkRig(args, out / 'combined-source', enabled=True, spcom=True)
        try:
            source.start()
            read(source, 0x0188101c, expected=0)  # Existing SPCOM aperture is intact.
            row = publish(source)
            check('combined-spcom-glink-guest-advertisement-and-no-peer', row=row)
            row = invalid_accesses(source)
            check('combined-write-only-contained-access-contract', row=row)
            stream = save(source, 'source-normal.mig', expected_written,
                          'Original guest-written advertisement, size and outbound send')
            saved_boots = row['boots']
        finally:
            source.close()

        target = GlinkRig(args, out / 'restored', enabled=True, spcom=True, incoming=True)
        try:
            target.monitor('migrate-incoming', file_channels(stream))
            assert target.migrate_wait()['status'] == 'completed'
            target.start(boots=saved_boots, restored=True)
            row = quiet(target, layout=True)
            check('normal-restore-keeps-guest-fifos-and-no-inbound-irq', row=row)
            # No guest write to any GLINK control occurs between restore and
            # this second ordinary save. Only result RAM/GIC state is observed.
            save(target, 'restored-normal.mig', expected_written,
                 'Restored words and written flags, without rewriting WO controls')
            target.monitor('cont')
            target.stop(); target.monitor('system_reset')
            target.start(boots=saved_boots + 1)
            row = quiet(target)
            check('reset-restarts-guest-without-inbound-peer-or-irq', row=row)
            save(target, 'reset-normal.mig', expected_reset,
                 'Reference reset placeholders and unknown flags; not a physical reset claim')
        finally:
            target.close()

        assert len(report['serialization_checks']) == 3
        for item in report['serialization_checks']:
            assert sha(item['path']) == item['sha256'], 'normal stream contents changed'
        check('normal-unmodified-streams-record-restore-and-reset-wo-state',
              serialization_only=True, guest_readback_claimed=False,
              remote_acceptance_claimed=False)
        report['processes'] = verify_cleanup(out)
        assert len(report['processes']) == 5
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
