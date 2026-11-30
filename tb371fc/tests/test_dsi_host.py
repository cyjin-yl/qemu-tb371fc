#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Real DSI host MMIO, SMMU command DMA, IRQ, and a CPU-authored transfer.

The reference PHY and GCC/DISPCC suppliers are programmed through their real
registers. QTest supplies only the disconnected MMCX parent fixture. Neither
DSI/MDSS IRQ nor PHY readiness is injected. There is no panel/OS display claim.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import traceback

from qce_bam_test_transport import file_channels, put_json, sha
from test_dpu_linear import DpuRig, cleanup
from dsi_phy_reference_test_helpers import configure_mainline_phy, configure_mainline_pll

TYPE = 'qcom-sm8250-dsi-host'
HOST = 0x0ae94000
CC, GCC, MDSS = 0x0af00000, 0x00100000, 0x0ae00000
IOVA, BAD, PA, TABLE = 0x100000, 0x180000, 0x81000000, 0x82000000
SMMU, CB = 0x15000000, 0x15080000
MAILBOX, GO, MAGIC = 0x80180000, 0x80180004, 0xd510d510
SHORT = bytes((0x11, 0, 0x05, 0x80))
LONG = bytes((3, 0, 0x39, 0xc0, 0x51, 0xab, 0xcd, 0xff))
READ = bytes((0x0a, 0, 0x06, 0xa0))
CLOCKS = ((0x22bc, (0x2080,)), (0x20c8, (0x200c,)),
          (0x2110, (0x2028, 0x202c)), (0x212c, (0x2030, 0x2034)),
          (0x2148, (0x2038,)), (0x2160, (0x203c,)),
          (0x2098, (0x2004,)), (0x20b0, (0x2008,)))
FIELDS = ('phase', 'successful-dma-bytes', 'dma-faults', 'completed-transfers',
          'packets-transmitted', 'wire-bytes-transmitted', 'bta-timeouts',
          'phy-ready', 'last-error')
PHY_GUARD = 'qcom-sm8250-dsi-pll/mainline-phy-unmigratable'
HOST_GUARD = TYPE + '/enabled-unmigratable'
MACHINE = ('tb371fc,gcc-boot-configured=off,ufs-enabled=off,'
           'rpmh-profile=off,rpmh-boot-configured=off')
if not __debug__:
    raise SystemExit('Assertions required; do not use -O.')


class HostRig(DpuRig):
    def __init__(self, args, directory, *, enabled=True, incoming=False,
                 binary=None, probe=None, revision=0x10, extra_globals=()):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=False)
        self.sockets = Path(tempfile.mkdtemp(prefix='dsih-'))
        self.process, self.peers, self.closed = None, {}, False
        self.expected_failure, self.expected_exit = False, 0
        self.request_id = self.clock_ns = 0
        self.count = dict(qom_get=0, qom_set=0, qtest=0, memory=0,
                          device_mmio=0, ram=0, cont=0,
                          host_mmio_writes=0, packet_ram_writes=0)
        self.events, self.irq_events, self.waits = [], [], []
        self.irq, self.intercepted = {0: False}, False
        self.logs = {n: (self.directory / n).open('wb')
                     for n in ('qemu.stdout', 'qemu.stderr')}
        self.protocol = (self.directory / 'protocol.jsonl').open('w')
        machine = MACHINE + (',dsi-host-reference=on' if enabled else '')
        command = [str(binary or args.qemu), '-machine', machine,
                   '-accel', 'tcg,thread=single' if probe else 'qtest',
                   '-m', '128M', '-smp', '8', '-S', '-display', 'none',
                   '-monitor', 'none', '-serial', 'null', '-serial', 'null',
                   '-d', 'unimp,guest_errors,invalid_mem',
                   '-qmp', f'unix:{self.sockets}/m,server=on,wait=off',
                   '-qtest', f'unix:{self.sockets}/t,server=on,wait=off',
                   '-qtest-log', str(self.directory / 'qtest-server.log')]
        for prop in ('qcom-mdss-gdsc.enabled-reference=on',
                     'qcom-sm8250-dispcc.enabled-reference=on',
                     'qcom-sm8250-mdss-ubwc.enabled-reference=on'):
            command += ['-global', prop]
        for prop in extra_globals:
            command += ['-global', prop]
        if enabled and revision != 0x10:
            command += ['-global', f'qcom-sm8250-dsi-pll.reference-phy-revision={revision}']
        if probe:
            command += ['-device', f'loader,file={probe},cpu-num=0']
        if incoming:
            command += ['-incoming', 'defer']
        self.command_line = command
        put_json(self.directory / 'command.json', command)
        try:
            self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                             stdout=self.logs['qemu.stdout'],
                                             stderr=self.logs['qemu.stderr'])
            stat = Path(f'/proc/{self.process.pid}/stat').read_text()
            nice = int(stat[stat.rfind(')') + 2:].split()[16])
            put_json(self.directory / 'child.json', {'pid': self.process.pid,
                     'nice': nice, 'created_by_this_fixture': True,
                     'signals_to_preexisting_processes': False})
            self.peers['qmp'] = self.connect('m', 'qmp')
            greeting = json.loads(self.peers['qmp'].receive())
            self.record({'qmp_receive': greeting})
            assert 'QMP' in greeting
            self.monitor('qmp_capabilities')
            self.peers['qtest'] = self.connect('t', 'qtest')
            if not incoming and not probe:
                self.monitor('cont')
        except BaseException:
            self.close()
            raise

    def qt(self, command):
        fields = command.split()
        if fields[0].startswith('write'):
            address = int(fields[1], 0)
            if any(HOST + b * 0x2000 <= address < HOST + b * 0x2000 + 0x400
                   for b in range(2)):
                self.count['host_mmio_writes'] += 1
            if PA <= address < PA + 0x1000:
                self.count['packet_ram_writes'] += 1
        return super().qt(command)

    def hread(self, bank, off, width='l'):
        return self.get(HOST + bank * 0x2000 + off, width)

    def hwrite(self, bank, off, value, width='l'):
        self.put(HOST + bank * 0x2000 + off, value, width)

    def observe(self, bank):
        return {n: self.monitor('qom-get', {'path': f'/machine/dsi-host{bank}',
                                          'property': n}) for n in FIELDS}

    def pll_byte_rate(self, bank):
        return self.monitor('qom-get', {'path': '/machine/dsi-pll',
            'property': f'clk.dsi{bank}_phy_pll_out_byteclk.hz'})

    def clocks(self, step=True):
        # Actual existing RCGs select XO; no output Clock is overridden.
        for command, _branches in CLOCKS:
            config = 0x100001 if command in (0x22bc, 0x20c8) else 1
            self.put(CC + command + 4, config)
            self.put(CC + command, 3)
        self.put(CC + 0x2128, 0)  # byte interface /1
        self.put(CC + 0x2144, 0)
        if step:
            self.step(1000)
        for _command, branches in CLOCKS:
            for branch in branches:
                self.put(CC + branch, 1)
        # The explicit machine profile connects the reference fabric input;
        # this real GCC gate still controls its publication to the host.
        self.put(GCC + 0xb034, 1)

    def supply(self, step=True):
        self.power()
        self.clocks(step)
        for bank in range(2):
            configure_mainline_phy(self, bank, wait=step)
        if step:
            self.configure_mdss()

    def translate(self):
        self.put(TABLE, (TABLE + 0x1000) | 3, 'q')
        self.put(TABLE + 0x1000, (TABLE + 0x2000) | 3, 'q')
        self.put(TABLE + 0x2000 + (IOVA >> 12) * 8, PA | 0x443, 'q')
        self.put(SMMU + 0x1000, 1 << 16)
        self.put(SMMU + 0x1800, 1)
        self.put(CB + 0x10, 5 | 7 << 15)
        self.put(CB + 0x30, 25 | 1 << 23)
        self.put(CB + 0x20, TABLE | 0x42 << 48, 'q')
        self.put(CB + 0x38, 0xff)
        self.put(CB, 0x1067)
        self.put(SMMU + 0x800, 0x80000820)
        self.put(SMMU + 0xc00, 0)
        self.put(SMMU, 0x200436)

    def configure_host(self, bank):
        for off, value in ((0x11c, 0x3f), (4, 0x1f5), (0x3c, 0x14000000),
                           (0x84, 4), (0x10c, 0x13ff3fe0), (0x110, 2)):
            self.hwrite(bank, off, value)
        assert self.hread(bank, 0x10c) == 0x13ff3fe0

    def trigger(self, bank, packet=LONG, iova=IOVA):
        self.write_ram(PA, packet)
        self.hwrite(bank, 0x48, iova)
        self.hwrite(bank, 0x4c, len(packet))
        self.hwrite(bank, 0x90, 1)

    def clear(self, bank):
        for off in (0x008, 0x00c, 0x0b4, 0x0c0, 0x120):
            self.hwrite(bank, off, self.hread(bank, off))
        self.hwrite(bank, 0x110, self.hread(bank, 0x110))


def component(r, checks):
    assert r.observe(0)['completed-transfers'] == r.observe(1)['completed-transfers'] == 0
    r.step(1000000)
    assert r.observe(0)['successful-dma-bytes'] == 0
    checks.append('cold-host-does-not-invent-dma-or-completion')
    r.power()
    r.clocks()
    configure_mainline_phy(r, 0)
    assert r.observe(0)['phy-ready'] == 1 and r.observe(1)['phy-ready'] == 0
    configure_mainline_phy(r, 1)
    assert r.observe(0)['phy-ready'] == r.observe(1)['phy-ready'] == 1
    r.configure_mdss()
    checks.append('mainline-phy-mmio-qualifies-independent-bank-readiness')
    r.translate()
    for bank in range(2):
        assert r.hread(bank, 0x1f0) == 0
        assert r.hread(bank, 0x1f4) == 0x03000000
        assert r.hread(bank, 0) == 0x20040000
        r.configure_host(bank)
    checks.append('two-real-powered-6g-version-probes-and-mainline-error-mask')
    old = r.stderr()
    r.hwrite(0, 0x20, 0xffffffffffffffff, 'q')
    assert r.hread(0, 0x20) == r.hread(0, 0x24) == 0
    assert 'rejected write offset=0x020 size=8' in r.stderr()[len(old):]
    old = r.stderr()
    r.hread(0, 0x1f0, 'b')
    assert 'rejected read offset=0x1f0 size=1' in r.stderr()[len(old):]
    old = r.stderr()
    r.hread(0, 0x14)
    assert 'Invalid read' in r.stderr()[len(old):]
    checks.append('narrow-leaves-reject-wide-byte-and-unowned-hole-accesses')

    r.trigger(0)
    assert r.hread(0, 8) & 0x13 == 0x13
    assert r.hread(0, 0x110) & 1 == 0
    r.step(7499)
    assert r.hread(0, 0x110) & 1 == 0
    r.step(1)
    assert r.hread(0, 0x110) == 3
    assert r.hread(0, 8) & 0x13 == 0
    checks.append('sid820-translated-long-command-last-nanosecond-dma-completion')
    assert r.get(MDSS + 0x10) & (1 << 4)
    assert r.get(0x17a0020c) & (1 << 19)
    r.hwrite(0, 0x110, 3)
    assert not r.get(MDSS + 0x10) & (1 << 4)
    r.put(0x17a0028c, 1 << 19)
    assert not r.get(0x17a0020c) & (1 << 19)
    checks.append('dma-done-mixed-w1c-mdss-child4-and-gic-spi83')

    r.trigger(0, iova=BAD)
    r.step(100000)
    assert not r.hread(0, 0x110) & 1
    assert r.hread(0, 0xc) & (1 << 10)
    assert r.get(CB + 0x58) & 2
    assert r.get(CB + 0x60, 'q') == BAD
    checks.append('unmapped-command-iova-real-smmu-fault-no-dma-done')
    r.put(CB + 0x58, 0xffffffff)
    assert r.get(CB + 0x58) == 0x400
    r.clear(0)
    r.trigger(0)
    r.step(7500)
    assert r.hread(0, 0x110) & 1
    r.clear(0)
    checks.append('real-context-fault-acknowledgement-allows-next-dma')

    r.hwrite(0, 0x10c, 0)
    r.hwrite(0, 0x110, 0x02000002)
    r.trigger(0, READ)
    r.step(3334)
    assert r.hread(0, 0x110) & 0x00100001 == 0
    r.step(53333)
    assert r.hread(0, 0xc0) == 0
    r.step(1)
    assert r.hread(0, 0xc0) == 0x100
    assert r.hread(0, 0x110) & 0x01100001 == 0x01000000
    assert all(r.hread(0, 0x6c + i * 4) == 0 for i in range(4))
    r.clear(0)
    checks.append('bta-no-endpoint-times-out-without-readback-ack-or-dma-done')

    for control in (0x0f5, 0x1f1, 0x175):
        r.configure_host(0)
        r.trigger(0)
        r.step(1000)
        r.hwrite(0, 4, control)
        r.step(100000)
        assert r.hread(0, 0x110) & 1 == 0
        assert r.hread(0, 0xb4) & 0x100
        r.clear(0)
    checks.append('mid-dma-controller-clock-command-mode-and-lane-loss-abort')

    r.configure_host(0)
    r.trigger(0)
    r.step(1000)
    r.put(GCC + 0xb034, 0)
    r.step(100000)
    assert not r.hread(0, 0x110) & 1
    assert r.hread(0, 0x120) & (1 << 16)
    r.put(GCC + 0xb034, 1)
    r.clear(0)
    r.trigger(0)
    r.step(3750)
    r.put(GCC + 0xb034, 1)
    r.step(3750)
    assert r.hread(0, 0x110) & 1
    r.clear(0)
    checks.append('real-gcc-gate-loss-aborts-same-level-publication-preserves-phase')

    r.hwrite(0, 0x24, 0x12340056)
    r.hwrite(0, 4, 0x1f4)
    r.hwrite(0, 0x118, 1)
    r.hwrite(0, 0x118, 0)
    assert r.hread(0, 0x24) == 0x12340056
    r.configure_host(0)
    checks.append('software-reset-retains-programmed-timing')

    r.trigger(0, SHORT)
    r.trigger(1, LONG)
    r.step(3334)
    assert r.hread(0, 0x110) & 1
    assert r.hread(1, 0x110) & 1 == 0
    r.step(4166)
    assert r.hread(1, 0x110) & 1
    assert r.get(MDSS + 0x10) & 0x30 == 0x30
    r.clear(0)
    assert r.get(MDSS + 0x10) & 0x30 == 0x20
    r.clear(1)
    checks.append('independent-banks-and-mdss-children4-and5')
    r.hwrite(0, 4, 0x1f7)
    r.step(1000000000)
    assert r.hread(0, 8) & 8 == 0
    assert r.hread(0, 0x110) & 0x10100 == 0
    checks.append('video-enable-without-video-producer-does-not-generate-frame-irq')
    return {'host_irq_injection': False, 'phy_ready_injection': False,
            'dma_sid_reference': '0x820', 'iova': hex(IOVA), 'physical': hex(PA),
            'bank_observations': [r.observe(b) for b in range(2)]}


class OmitWrite:
    """A negative programming input, not an alternative readiness producer."""
    def __init__(self, rig, addresses):
        self.rig, self.addresses = rig, frozenset(addresses)
        self.omitted = []

    def put(self, address, value, width='l'):
        if address in self.addresses:
            self.omitted.append((address, value))
        else:
            self.rig.put(address, value, width)

    def get(self, address, width='l'):
        return self.rig.get(address, width)

    def step(self, ns):
        return self.rig.step(ns)


def phy_contracts(r, checks):
    phy = 0x0ae94400
    for bank in range(2):
        r.configure_host(bank)
        configure_mainline_pll(r, bank)
        assert r.get(phy + bank * 0x2000 + 0x6b0) == 1
        assert r.pll_byte_rate(bank) > 0
    checks.append('real-mainline-pll-subset-locks-and-publishes-both-byte-carriers')
    r.trigger(0)
    r.step(1000)
    r.hwrite(0, 0x12c, 0x01000001)  # public vendor PHY reset control word
    assert r.hread(0, 0x12c) == 0x01000001
    assert r.observe(0)['phy-ready'] == 0 and r.observe(1)['phy-ready'] == 1
    assert r.get(phy + 0x6b0) == 0 and r.pll_byte_rate(0) == 0
    assert r.get(phy + 0x2000 + 0x6b0) == 1 and r.pll_byte_rate(1) > 0
    r.step(10000)
    assert not r.hread(0, 0x110) & 1
    r.hwrite(0, 0x12c, 0)
    configure_mainline_phy(r, 0)
    configure_mainline_pll(r, 0)
    r.clear(0)
    r.trigger(0)
    r.step(7500)
    assert r.hread(0, 0x110) & 1 and r.pll_byte_rate(0) > 0
    r.clear(0)
    checks.append('host-reset-withdraws-only-matching-phy-and-pll-reconfiguration-recovers')

    base = phy + 0x2000
    r.hwrite(1, 0x12c, 1)
    r.hwrite(1, 0x12c, 0)
    configure_mainline_phy(r, 1)
    omitted = OmitWrite(r, {base + 0x544})
    configure_mainline_pll(omitted, 1, wait=False)
    r.step(4000)
    assert omitted.omitted == [(base + 0x544, 0x40)]
    assert r.get(base + 0x6b0) == 0 and r.pll_byte_rate(1) == 0
    r.put(base + 0x03c, 0)
    r.put(base + 0x544, 0x40)
    r.put(base + 0x03c, 1)
    r.step(4000)
    assert r.get(base + 0x6b0) == 1
    checks.append('missing-mainline-required-pll-write-prevents-lock-until-completed')

    r.put(base + 0x03c, 0)
    r.put(base + 0x500, 0x42)
    assert r.get(base + 0x500) == 0x42
    r.put(base + 0x03c, 1)
    r.step(4000)
    assert r.get(base + 0x6b0) == 0 and r.pll_byte_rate(1) == 0
    checks.append('undeclared-pll-byte-cannot-be-hidden-by-valid-mainline-subset')


def revision20(args, out, checks):
    r = HostRig(args, out / 'phy-revision20', revision=0x20)
    base = 0x0ae94400
    try:
        r.power()
        r.clocks()
        r.translate()
        omitted = OmitWrite(r, {base + 0x114})
        configure_mainline_phy(omitted, 0)
        assert omitted.omitted == [(base + 0x114, 4)]
        assert r.get(base) == 0x20
        assert r.observe(0)['phy-ready'] == 0
        r.configure_host(0)
        r.trigger(0, SHORT)
        r.step(100000)
        assert not r.hread(0, 0x110) & 1 and r.hread(0, 0xb4) & 0x100
        checks.append('revision20-missing-ctrl4-prevents-ready-and-command-completion')
        r.put(base + 0x114, 0)
        assert r.observe(0)['phy-ready'] == 0
        checks.append('revision20-wrong-ctrl4-is-not-a-readiness-ack')
        r.put(base + 0x114, 4)
        assert r.observe(0)['phy-ready'] == 1 and r.observe(1)['phy-ready'] == 0
        r.clear(0)
        r.trigger(0, SHORT)
        r.step(3334)
        assert r.hread(0, 0x110) & 1
        configure_mainline_phy(r, 1)
        assert r.observe(1)['phy-ready'] == 1
        checks.append('revision20-correct-ctrl4-enables-real-command-and-independent-second-bank')
    finally:
        r.close()


def disabled_stream(args, out, name, binary=None):
    r = HostRig(args, out / name, enabled=False, binary=binary)
    stream = out / (name + '.mig')
    try:
        if not binary:
            old = r.stderr()
            r.hread(0, 0x1f0)
            assert 'Invalid read' in r.stderr()[len(old):]
        r.monitor('stop')
        r.monitor('migrate', file_channels(stream))
        assert r.migrate_wait()['status'] == 'completed'
    finally:
        r.close()
    return stream


def incoming_rejected(args, out, name, stream):
    digest = sha(stream)
    r = HostRig(args, out / name, incoming=True)
    r.expected_exit, r.expected_failure = 1, True
    try:
        try:
            r.raw_monitor('migrate-incoming', file_channels(stream))
        except (EOFError, OSError):
            pass
        assert r.wait_exit(10) == 1
        assert 'State blocked by non-migratable device' in r.stderr(), r.stderr()
        assert any("device '" + guard + "'" in r.stderr()
                   for guard in (PHY_GUARD, HOST_GUARD)), r.stderr()
        assert sha(stream) == digest
    finally:
        r.close()
    return {'stream_sha256': digest, 'payload_modified': False}


def tcg(args, out):
    source = Path(__file__).parent / 'fixtures/dsi-host-command.S'
    elf = out / 'dsi-command.elf'
    command = [args.cc, '-nostdlib', '-static', '-no-pie', '-Wl,--build-id=none',
               '-Wl,-Ttext=0x80200000', '-Wl,-e,_start', str(source), '-o', str(elf)]
    result = subprocess.run(command, capture_output=True, text=True, timeout=60)
    put_json(out / 'compile.json', {'command': command, 'stdout': result.stdout,
                                   'stderr': result.stderr, 'exit_code': result.returncode})
    result.check_returncode()
    r = HostRig(args, out / 'tcg', probe=elf)
    try:
        assert r.read_ram(PA, 8) == bytes(8)
        assert r.get(MAILBOX) == r.get(GO) == 0
        r.translate()
        r.supply(step=False)
        r.monitor('cont')
        deadline = time.monotonic() + 10
        while any(r.get(CC + cmd) & 1 for cmd, _ in CLOCKS):
            assert time.monotonic() < deadline, 'real RCG update did not finish'
            time.sleep(0.01)
        while not all(r.observe(b)['phy-ready'] for b in range(2)):
            assert time.monotonic() < deadline, 'real PHY readiness did not finish'
            time.sleep(0.01)
        r.configure_mdss()
        assert r.count['host_mmio_writes'] == r.count['packet_ram_writes'] == 0
        r.put(GO, 1)
        deadline = time.monotonic() + 20
        while r.get(MAILBOX) not in (MAGIC, 0xdeadd510):
            assert time.monotonic() < deadline, 'guest command proof timed out'
            time.sleep(0.01)
        r.monitor('stop')
        mailbox = [r.get(MAILBOX + i * 4) for i in range(7)]
        assert mailbox[0] == MAGIC and mailbox[2] == 0, mailbox
        assert mailbox[3] & 1 and mailbox[4] & 0x10 and mailbox[5] & (1 << 19)
        assert not mailbox[6] & 0x10
        assert r.read_ram(PA, 8) == LONG
        assert r.count['host_mmio_writes'] == r.count['packet_ram_writes'] == 0
        return {'mailbox': mailbox, 'packet_sha256': sha_bytes(LONG),
                'guest_source_sha256': sha(source), 'elf_sha256': sha(elf),
                'host_command_mmio_writes': 0, 'host_packet_memory_writes': 0,
                'host_irq_injection': False, 'phy_ready_injection': False}
    finally:
        r.close()


def sha_bytes(data):
    import hashlib
    return hashlib.sha256(data).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', required=True, type=Path)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--cc', default='aarch64-linux-gnu-gcc')
    parser.add_argument('--host-cc', default='cc')
    parser.add_argument('--legacy-qemu', type=Path)
    args = parser.parse_args()
    args.qemu, args.out = args.qemu.resolve(), args.out.resolve()
    if args.legacy_qemu:
        args.legacy_qemu = args.legacy_qemu.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    checks, comparisons = [], []
    report = {'passed': False, 'checks': checks, 'legacy_comparisons': comparisons,
              'qemu_sha256': sha(args.qemu), 'test_sha256': sha(Path(__file__)),
              'legacy_qemu_sha256': sha(args.legacy_qemu) if args.legacy_qemu else None,
              'physical_hw_version_measured': False, 'panel_attested': False,
              'os_boot_attested': False, 'frames_attested': 0}
    try:
        root = Path(__file__).resolve().parents[2]
        sanitizers = os.environ.get('DSI_HOST_SANITIZERS', 'undefined')
        if sanitizers not in ('undefined', 'address,undefined'):
            raise ValueError('DSI_HOST_SANITIZERS must be undefined or address,undefined')
        report['core_sanitizers'] = sanitizers
        exe = args.out / 'core-test'
        command = [args.host_cc, '-std=c11', '-Wall', '-Wextra', '-Werror',
                   '-Wno-unused-parameter', '-fsanitize=' + sanitizers,
                   '-fno-sanitize-recover=all', '-I', str(root / 'include'),
                   str(root / 'hw/display/qcom-sm8250-dsi-host-core.c'),
                   str(Path(__file__).parent / 'fixtures/dsi-host-core-test.c'), '-o', str(exe)]
        result = subprocess.run(command, capture_output=True, text=True, timeout=60)
        put_json(args.out / 'core-compile.json', {'command': command, 'stdout': result.stdout,
                                                'stderr': result.stderr, 'exit_code': result.returncode})
        result.check_returncode()
        result = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
        put_json(args.out / 'core-result.json', {'stdout': result.stdout, 'stderr': result.stderr,
                                               'exit_code': result.returncode})
        result.check_returncode()
        report['core'] = json.loads(result.stdout.splitlines()[-1])
        assert report['core'] == {'passed': True, 'checks': 26}
        r = HostRig(args, args.out / 'component')
        try:
            report['component'] = component(r, checks)
            phy_contracts(r, checks)
        finally:
            r.close()
        revision20(args, args.out, checks)
        stream = disabled_stream(args, args.out, 'disabled-source')
        checks.append('default-off-unowned-mmio-and-real-stream')
        r = HostRig(args, args.out / 'enabled-rejections')
        try:
            blocked = r.monitor('query-migrate')['blocked-reasons']
            guards = [x for x in blocked if x.startswith('non-migratable device: ')]
            assert sorted(guards) == sorted([
                'non-migratable device: ' + HOST_GUARD,
                'non-migratable device: ' + HOST_GUARD,
                'non-migratable device: ' + PHY_GUARD]), blocked
            assert any(TYPE + ' bank0 enabled reference' in x for x in blocked)
            assert any(TYPE + ' bank1 enabled reference' in x for x in blocked)
            report['enabled_blocked_reasons'] = blocked
            reply = r.raw_monitor('migrate', file_channels(args.out / 'blocked.mig'))
            assert 'error' in reply and any(
                "device '" + guard + "'" in reply['error']['desc']
                for guard in (PHY_GUARD, HOST_GUARD)), reply
            checks.append('enabled-outgoing-migration-rejected')
        finally:
            r.close()
        report['incoming_rejection'] = incoming_rejected(args, args.out, 'incoming-rejected', stream)
        checks.append('enabled-target-rejects-default-stream-without-host-section')
        r = HostRig(args, args.out / 'default-receiver', enabled=False, incoming=True)
        try:
            r.monitor('migrate-incoming', file_channels(stream))
            assert r.migrate_wait()['status'] == 'completed'
        finally:
            r.close()
        checks.append('default-off-real-incoming-migration-remains-accepted')
        report['tcg'] = tcg(args, args.out)
        checks.append('aarch64-guest-authors-packet-triggers-dma-observes-and-clears-real-irq')
        if args.legacy_qemu:
            old_stream = disabled_stream(args, args.out, 'genuine-old-source', binary=args.legacy_qemu)
            report['old_incoming_rejection'] = incoming_rejected(args, args.out, 'old-incoming-rejected', old_stream)
            comparisons.append('genuine-pre-host-stream-rejected-before-device-load')
            assert sha(args.legacy_qemu) == report['legacy_qemu_sha256']
        report['processes'] = cleanup(args.out)
        checks.append('all-owned-qemu-children-reaped-without-forced-cleanup')
        assert len(checks) == 27 and len(set(checks)) == 27, checks
        assert sha(args.qemu) == report['qemu_sha256']
        report['passed'] = True
    except BaseException:
        report['error'] = traceback.format_exc()
        raise
    finally:
        put_json(args.out / 'result.json', report)
    print(json.dumps({'passed': True, 'checks': len(checks),
                      'core_checks': report['core']['checks'],
                      'legacy_comparisons': len(comparisons)}))


if __name__ == '__main__':
    main()
