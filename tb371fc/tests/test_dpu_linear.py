#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Actual DPU MMIO, SID-translated pixels, timing, IRQ and migration boundaries.

QTest supplies disconnected MMCX, programs real DISPCC and SMMU registers, and
authors source pixels for component cases. A separate TCG CPU authors its own
pixels and DPU programming. No DPU/MDSS IRQ is injected. This is uncompressed
component video; the original DSC/DSI panel and OS display are not attested.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import time
import traceback

from qce_bam_test_transport import Rig, file_channels, put_json, sha

TYPE, DEVICE = 'qcom-sm8250-dpu-linear', '/machine/dpu-linear'
BASE, CC, GDSC = 0x0ae00000, 0x0af00000, 0x0af03000
MDSS, GDSC_PATH = '/machine/mdss-ubwc', '/machine/mdss-gdsc'
WIDTH, HEIGHT = 96, 32
IOVA, SECOND, BAD = 0x100000, 0x110000, 0x180000
PA, PA2, TABLE = 0x81000000, 0x81100000, 0x82000000
SMMU, CB = 0x15000000, 0x15080000
MAILBOX, GO, MAGIC = 0x80180000, 0x80180004, 0xc0def00d
FRAME_NS = ((WIDTH // 2 + 4) * (HEIGHT + 2) * 1_000_000_000 + 19_199_999) // 19_200_000
CLOCKS = ((0x22bc, 0x2080), (0x20c8, 0x200c),
          (0x2098, 0x2004), (0x20b0, 0x2008))
FIELDS = ('frames-rendered', 'underruns', 'successful-dma-bytes', 'dma-faults',
          'frame-width', 'frame-height', 'last-error', 'has-complete-frame')
MACHINE = ('tb371fc,gcc-boot-configured=off,ufs-enabled=off,'
           'rpmh-profile=off,rpmh-boot-configured=off')
if not __debug__:
    raise SystemExit('Assertions required; do not use -O.')


class DpuRig(Rig):
    def __init__(self, args, directory, *, enabled=True, incoming=False,
                 binary=None, probe=None, disk=None):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=False)
        self.sockets = Path(tempfile.mkdtemp(prefix='dpu-'))
        self.process, self.peers, self.closed = None, {}, False
        self.expected_failure, self.expected_exit = False, 0
        self.request_id = self.clock_ns = 0
        self.count = dict(qom_get=0, qom_set=0, qtest=0, memory=0,
                          device_mmio=0, ram=0, cont=0)
        self.events, self.irq_events, self.waits = [], [], []
        self.irq, self.intercepted = {0: False}, False
        self.logs = {name: (self.directory / name).open('wb')
                     for name in ('qemu.stdout', 'qemu.stderr')}
        self.protocol = (self.directory / 'protocol.jsonl').open('w')
        command = [str(binary or args.qemu), '-machine', MACHINE,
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
        if enabled is not None:
            command += ['-global', TYPE + '.enabled-reference=' + ('on' if enabled else 'off')]
        if probe:
            command += ['-device', f'loader,file={probe},cpu-num=0']
        if disk:
            command += ['-drive', f'if=none,id=dpu-snapshot,file={disk},format=qcow2']
        if incoming:
            command += ['-incoming', 'defer']
        self.command_line = command
        put_json(self.directory / 'command.json', command)
        try:
            self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                             stdout=self.logs['qemu.stdout'],
                                             stderr=self.logs['qemu.stderr'])
            # Read the actual QEMU process, not the docker/host wrapper.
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

    def get(self, a, width='l'):
        return int(self.qt(f'read{width} {a:#x}')[0], 0)

    def put(self, a, v, width='l'):
        self.qt(f'write{width} {a:#x} {v:#x}')

    def r(self, off):
        return self.get(BASE + off)

    def w(self, off, v):
        self.put(BASE + off, v)

    def state(self):
        return {name: self.monitor('qom-get', {'path': DEVICE, 'property': name})
                for name in FIELDS}

    def step(self, ns=FRAME_NS):
        actual = int(self.qt(f'clock_step {ns}')[0], 0)
        assert actual == self.clock_ns + ns
        self.clock_ns = actual

    def power(self):
        # RPMh is off, so only these provider input lines are disconnected.
        self.qt(f'set_irq_in {GDSC_PATH} parent-on 0 1')
        self.qt(f'set_irq_in {GDSC_PATH} parent-known 0 1')
        self.put(GDSC, 0)

    def clocks(self, step=True):
        for command, _branch in CLOCKS:
            # Pixel RCGs have no HW_CLK_CTRL bit; AHB/MDP do.
            config = 0x100001 if command in (0x22bc, 0x20c8) else 1
            self.put(CC + command + 4, config)
            assert self.get(CC + command + 4) == config
            self.put(CC + command, 3)
        if step:
            self.step(1000)
        for _command, branch in CLOCKS:
            self.put(CC + branch, 1)

    def supply(self, step=True):
        self.power()
        self.clocks(step)
        # Guest-visible SM8250 MDSS configuration, not an IRQ injection.
        if step:
            self.configure_mdss()

    def configure_mdss(self):
        for off, value in ((0x144, 0x103e), (0x150, 2), (0x154, 1)):
            self.w(off, value)
            assert self.r(off) == value

    def translate(self):
        self.put(TABLE, (TABLE + 0x1000) | 3, 'q')
        self.put(TABLE + 0x1000, (TABLE + 0x2000) | 3, 'q')
        for iova, physical in ((IOVA, PA), (SECOND, PA2)):
            for n in range((WIDTH * HEIGHT * 4 + 4095) // 4096):
                self.put(TABLE + 0x2000 + ((iova >> 12) + n) * 8,
                         (physical + n * 4096) | 0x443, 'q')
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

    def timing(self, base, mixer):
        half, ht = WIDTH // 2, WIDTH // 2 + 4
        for off, value in ((8, ht << 16 | 1), (0xc, ht * (HEIGHT + 2)),
                           (0x14, ht), (0x1c, ht), (0x24, (HEIGHT + 1) * ht - 1),
                           (0x3c, (half + 1) << 16 | 2), (0x90, 0x213f),
                           (0xa8, 3), (0x25c, mixer)):
            self.w(base + off, value)

    def program(self):
        half = WIDTH // 2
        size, stride = HEIGHT << 16 | half, WIDTH * 4
        for off, value in ((0, size), (0xc, size), (0x14, IOVA), (0x18, IOVA),
                           (0x24, stride * 0x10001), (0x30, 0x237ff),
                           (0x34, 0x03020100), (0x160, size), (0x164, half),
                           (0x168, half), (0x16c, size), (0x170, 3),
                           (0x174, 0x237ff), (0x178, 0x03020100)):
            self.w(0x25000 + off, value)
        self.w(0x12f4, 1)
        for index in range(2):
            self.w(0x2000 + index * 4, (1 << 24) | (2 << 18))
            self.w(0x2070 + index * 4, 2 << 8)
            lm = 0x45000 + index * 0x1000
            for off, value in ((0, 2 | index << 31), (4, size),
                               (0x20, 0x100), (0x24, 0xff0000)):
                self.w(lm + off, value)
            self.timing(0x6b800 + index * 0x800, index)
        self.w(0x20f4, 6)
        self.w(0x2110, 6)
        self.w(0x2018, 0x800208c0)
        self.w(0x6b800, 1)
        self.w(0x6c000, 1)

    def dump(self, name):
        path = self.directory / (name + '.ppm')
        self.monitor('screendump', {'filename': str(path), 'format': 'ppm',
                                   'device': 'dpu-linear', 'head': 0})
        with path.open('rb') as stream:
            assert stream.readline().strip() == b'P6'
            line = stream.readline()
            while line.startswith(b'#'):
                line = stream.readline()
            assert tuple(map(int, line.split())) == (WIDTH, HEIGHT)
            assert stream.readline().strip() == b'255'
            data = stream.read()
        assert len(data) == WIDTH * HEIGHT * 3
        return data


def source(second=False):
    raw, rgb = bytearray(), bytearray()
    for y in range(HEIGHT):
        for x in range(WIDTH):
            green, blue, red = (x * 3 + y * 13) & 255, (x * 7 + y * 5) & 255, (x * 11 + y * 19) & 255
            red ^= 255 if second else 0
            raw.extend((green, blue, red, 255))
            rgb.extend((red, green, blue))
    return bytes(raw), bytes(rgb)


def component(r, checks):
    raw, expected = source()
    raw2, expected2 = source(True)
    cold = r.state()
    r.step(1_000_000)
    assert r.state() == cold and not cold['has-complete-frame']
    checks.append('cold-device-does-not-invent-frame-or-dma')
    r.supply()
    r.translate()
    assert r.r(0) == 0x60000000
    r.write_ram(PA, raw)
    r.write_ram(PA2, raw2)
    r.program()
    assert r.r(0x6b8ac) == 0 and r.r(0x2018) != 0
    r.step()
    assert r.r(0x6b8ac) == r.r(0x6c0ac) == 1
    assert r.r(0x2018) == 0
    assert r.dump('dual-translated-frame') == expected
    checks.append('two-parallel-rectangles-dual-lm-real-sid820-dma-pixels')
    assert r.r(0x1014) & 0x28000000 == 0x28000000
    assert r.r(0x10) & 1 == 0
    r.w(0x1010, 0x28000000)
    assert r.r(0x10) & 1
    assert r.get(0x17a0020c) & (1 << 19)
    r.w(0x1018, 0x28000000)
    assert r.r(0x10) & 1 == 0
    r.put(0x17a0028c, 1 << 19)
    assert r.get(0x17a0020c) & (1 << 19) == 0
    checks.append('real-vsync-mask-w1c-mdss-child0-gic-spi83')
    r.w(0x25014, SECOND)
    r.w(0x25018, SECOND)
    r.step()
    assert r.dump('shadow-unflushed') == expected
    checks.append('unflushed-shadow-does-not-change-active-video')
    r.w(0x2018, 1 << 11)
    r.w(0x25014, IOVA)
    r.w(0x25018, IOVA)
    r.step()
    assert r.dump('queued-before-later-shadow') == expected2
    checks.append('flush-captures-both-real-source-rectangles')
    r.w(0x1018, 0xffffffff)
    r.w(0x25014, BAD)
    r.w(0x25018, BAD)
    r.w(0x2018, 1 << 11)
    before = r.state()
    r.step()
    after = r.state()
    assert after['frames-rendered'] == before['frames-rendered']
    assert after['underruns'] == before['underruns'] + 1
    assert after['dma-faults'] > before['dma-faults']
    assert r.get(CB + 0x58) & (1 << 1)  # real translation fault, not AArch64 bit
    assert r.get(CB + 0x60, 'q') == BAD
    assert r.r(0x1014) & 0x14000000 == 0x14000000
    assert r.dump('fault-keeps-last-complete-frame') == expected2
    checks.append('unmapped-iova-real-smmu-fault-underrun-no-partial-frame')
    # A real context fault is sticky with HUPCF=0. Acknowledge FSR before
    # expecting the same stream to resume successful DMA.
    r.put(CB + 0x58, 0xffffffff)
    # FSR read-only bit 10 mirrors the configured CBA2R.RW64 context.
    assert r.get(CB + 0x58) == 0x400
    r.w(0x25014, IOVA)
    r.w(0x25018, IOVA)
    r.w(0x2018, 1 << 11)
    r.step()
    assert r.dump('dma-recovered') == expected and r.state()['last-error'] == ''
    checks.append('valid-mapping-recovers-on-next-real-boundary')
    # Stop the actual DISPCC pixel carrier: no external clock is injected.
    r.put(CC + 0x2004, 0)
    before = r.state()
    r.step(FRAME_NS * 4)
    assert r.state() == before
    r.put(CC + 0x2004, 1)
    r.step()
    assert r.state()['frames-rendered'] == before['frames-rendered'] + 1
    checks.append('pixel-clock-gate-freezes-and-restarts-complete-period')
    before = r.state()['frames-rendered']
    r.step(FRAME_NS // 2)
    r.put(GDSC, 0)
    r.step(FRAME_NS - FRAME_NS // 2)
    assert r.state()['frames-rendered'] == before + 1
    checks.append('same-level-gdsc-publication-preserves-in-progress-frame')
    previous = r.stderr()
    r.w(0x20e8, 1)
    assert r.r(0x20e8) == 0 and 'DSC' in r.stderr()[len(previous):]
    previous = r.stderr()
    r.w(0x2014, 1 << 17)
    assert r.r(0x2014) == 0 and 'command mode' in r.stderr()[len(previous):]
    checks.append('dsc-and-command-mode-explicitly-rejected')
    r.monitor('system_reset')
    assert not r.state()['has-complete-frame'] and r.state()['frames-rendered'] == 0
    r.supply()
    assert r.r(0x6b8ac) == 0 and r.r(0x1014) == 0
    checks.append('device-reset-clears-frame-timer-and-interrupt-state')
    return {'rgb_sha256': hashlib.sha256(expected).hexdigest(),
            'dimensions': [WIDTH, HEIGHT], 'host_source_pixel_writes': True,
            'host_irq_injection': False, 'dma_sid': '0x820',
            'source_iova': hex(IOVA), 'source_physical': hex(PA)}


def disabled_stream(args, out, name, binary=None, disk=None):
    r = DpuRig(args, out / name, enabled=None, binary=binary, disk=disk)
    stream = out / (name + '.mig')
    try:
        r.monitor('stop')
        if disk:
            answer = r.monitor('human-monitor-command', {'command-line': 'savevm dpu-off'})
            assert not answer, answer
        r.monitor('migrate', file_channels(stream))
        assert r.migrate_wait()['status'] == 'completed'
    finally:
        r.close()
    return stream


def incoming_rejected(args, out, name, stream):
    digest = sha(stream)
    r = DpuRig(args, out / name, incoming=True)
    r.expected_exit, r.expected_failure = 1, True
    try:
        try:
            r.monitor('migrate-incoming', file_channels(stream))
        except (EOFError, OSError):
            pass
        assert r.wait_exit(10) == 1
        assert 'DPU linear video: enabled-profile incoming' in r.stderr(), r.stderr()
        assert 'MDSS legacy-stream guard' in r.stderr(), r.stderr()
        assert sha(stream) == digest
    finally:
        r.close()
    return {'stream_sha256': digest, 'payload_modified': False}


def legacy_roundtrip(args, out, stream):
    # The supplied genuinely older executable has no DPU VMState at all.
    r = DpuRig(args, out / 'disabled-legacy-receiver', enabled=None,
               binary=args.legacy_qemu, incoming=True)
    second = out / 'legacy-return.mig'
    try:
        r.monitor('migrate-incoming', file_channels(stream))
        assert r.migrate_wait()['status'] == 'completed'
        r.monitor('stop')
        r.monitor('migrate', file_channels(second))
        assert r.migrate_wait()['status'] == 'completed'
    finally:
        r.close()
    r = DpuRig(args, out / 'disabled-current-receiver', enabled=None, incoming=True)
    try:
        r.monitor('migrate-incoming', file_channels(second))
        assert r.migrate_wait()['status'] == 'completed'
        assert r.state()['frames-rendered'] == 0 and not r.state()['has-complete-frame']
    finally:
        r.close()
    return {'source_sha256': sha(stream), 'return_sha256': sha(second),
            'payload_modified': False}


def tcg(args, out):
    assembly = Path(__file__).parent / 'fixtures/dpu-linear-paint.S'
    elf = out / 'paint.elf'
    command = [args.cc, '-nostdlib', '-static', '-no-pie', '-Wl,--build-id=none',
               '-Wl,-Ttext=0x80200000', '-Wl,-e,_start', str(assembly), '-o', str(elf)]
    compiled = subprocess.run(command, capture_output=True, text=True, timeout=60)
    put_json(out / 'compile.json', {'command': command, 'stdout': compiled.stdout,
                                   'stderr': compiled.stderr, 'exit_code': compiled.returncode})
    compiled.check_returncode()
    r = DpuRig(args, out / 'tcg', probe=elf)
    try:
        assert r.read_ram(PA, WIDTH * HEIGHT * 4) == bytes(WIDTH * HEIGHT * 4)
        assert r.get(MAILBOX) == r.get(GO) == 0
        r.translate()
        r.supply(step=False)
        r.monitor('cont')
        deadline = time.monotonic() + 10
        while any(r.get(CC + cmd) & 1 for cmd, _branch in CLOCKS):
            assert time.monotonic() < deadline, 'DISPCC RCG update did not finish'
            time.sleep(0.01)
        r.configure_mdss()
        # The CPU has only been spinning on GO, so early clock-off MMIO never
        # faults and no host write can populate the source pixels or DPU state.
        r.put(GO, 1)
        deadline = time.monotonic() + 20
        while r.get(MAILBOX) != MAGIC:
            assert time.monotonic() < deadline, r.stderr()
            assert r.process.poll() is None
            time.sleep(0.02)
        r.monitor('stop')
        raw, expected = source()
        assert r.read_ram(PA, len(raw)) == raw
        image = r.dump('cpu-authored-video')
        assert image == expected
        assert r.r(0x10) & 1 and r.get(0x17a0020c) & (1 << 19)
        return {'rgb_sha256': hashlib.sha256(image).hexdigest(),
                'assembly_sha256': sha(assembly), 'elf_sha256': sha(elf),
                'mailbox': hex(MAGIC), 'state': r.state(),
                'host_source_pixel_writes': False, 'host_dpu_register_writes': False,
                'host_irq_injection': False, 'host_clock_smmu_fixtures': True}
    finally:
        r.close()


def cleanup(out):
    records = []
    for path in sorted(out.glob('*/cleanup.json')):
        v = json.loads(path.read_text())
        assert v['actually_waited_and_reaped'] and v['wait_calls'], v
        assert v['exit_code'] == v['expected_exit_code'], v
        assert not v['forced_terminate'] and not v['forced_kill'], v
        assert not v['signals_to_preexisting_processes'], v
        assert v['unexpected_qtest_drain_lines'] == [], v
        if v['exit_code'] == 0:
            assert v['quit_sent'] and v['quit_acknowledged'] and v['quit_error'] is None, v
        for channel in v['drains'].values():
            if not channel.get('not_opened'):
                assert channel['error'] is None, v
                assert channel['terminal'] in ('eof', 'reset'), v
        records.append({'fixture': path.parent.name, **v})
    assert records
    return records


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', required=True, type=Path)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--qemu-img', default='qemu-img')
    parser.add_argument('--cc', default='aarch64-linux-gnu-gcc')
    parser.add_argument('--legacy-qemu', type=Path, help='actual pre-DPU executable (optional)')
    args = parser.parse_args()
    args.qemu, args.out = args.qemu.resolve(), args.out.resolve()
    if args.legacy_qemu:
        args.legacy_qemu = args.legacy_qemu.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    checks, comparisons = [], []
    report = {'passed': False, 'checks': checks, 'legacy_comparisons': comparisons,
              'qemu_sha256': sha(args.qemu), 'test_sha256': sha(Path(__file__)),
              'legacy_qemu_sha256': sha(args.legacy_qemu) if args.legacy_qemu else None,
              'original_panel_supported': False, 'dsc_supported': False,
              'os_boot_attested': False, 'host_irq_injection': False}
    try:
        r = DpuRig(args, args.out / 'component')
        try:
            report['component'] = component(r, checks)
        finally:
            r.close()
        disk = args.out / 'snapshots.qcow2'
        subprocess.run([args.qemu_img, 'create', '-f', 'qcow2', str(disk), '1M'],
                       check=True, capture_output=True, timeout=30)
        stream = disabled_stream(args, args.out, 'disabled-source', disk=disk)
        checks.append('default-off-snapshot-and-unmodified-stream-created')
        r = DpuRig(args, args.out / 'snapshot-rejections', disk=disk)
        try:
            error = r.raw_monitor('migrate', file_channels(args.out / 'blocked.mig'))
            assert 'error' in error and 'DPU linear video' in error['error']['desc'], error
            checks.append('enabled-outgoing-migration-rejected')
            answer = r.monitor('human-monitor-command', {'command-line': 'savevm dpu-enabled'})
            assert 'DPU linear video' in answer, answer
            checks.append('enabled-savevm-rejected')
            answer = r.monitor('human-monitor-command', {'command-line': 'loadvm dpu-off'})
            assert ('DPU linear video' in answer or 'MDSS legacy-stream guard' in r.stderr()), (answer, r.stderr())
            assert answer, 'loadvm must report failure'
            checks.append('enabled-loadvm-disabled-snapshot-rejected')
        finally:
            r.close()
        report['incoming_rejection'] = incoming_rejected(args, args.out, 'incoming-rejected', stream)
        checks.append('enabled-incoming-disabled-stream-rejected')
        report['tcg'] = tcg(args, args.out)
        checks.append('tcg-cpu-authors-pixels-and-programs-dpu-to-spi83')
        if args.legacy_qemu:
            report['legacy_roundtrip'] = legacy_roundtrip(args, args.out, stream)
            comparisons.append('disabled-current-to-genuine-old-to-current-roundtrip')
            old_stream = disabled_stream(args, args.out, 'genuine-old-source', binary=args.legacy_qemu)
            report['old_incoming_rejection'] = incoming_rejected(args, args.out, 'old-incoming-rejected', old_stream)
            comparisons.append('genuine-old-stream-without-dpu-section-rejected-by-parent')
            assert sha(args.legacy_qemu) == report['legacy_qemu_sha256']
        report['processes'] = cleanup(args.out)
        checks.append('all-owned-qemu-children-cleanly-quit-or-expected-load-exit')
        assert len(checks) == 18 and len(set(checks)) == 18, checks
        assert sha(args.qemu) == report['qemu_sha256']
        report['passed'] = True
    except BaseException:
        report['error'] = traceback.format_exc()
        raise
    finally:
        put_json(args.out / 'result.json', report)
    print(json.dumps({'passed': True, 'checks': len(checks),
                      'legacy_comparisons': len(comparisons)}))


if __name__ == '__main__':
    main()
