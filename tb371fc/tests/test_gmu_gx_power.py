#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Compare GX reference feedback with the held-reset A650 GMU under TCG.

Run with --qemu /path/to/qemu-system-aarch64 --out /fresh/directory.
Only the application CPU runs an idle loop. No GMU image or GPU work is used.
"""
import argparse
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time

from test_gmu_rpmh_config import BANKS, DEVICE, GMU, TABLE, file_channels
from test_gpu_gx_gdsc import (COLLAPSE, GX_CONFIG, GX_DOMAIN, GX_GDSCR, GX_PATH,
                              POWER_DOWN_COMPLETE, POWER_UP_COMPLETE, PWR_ON,
                              UNKNOWN_PARENT, sha256_file)
from test_ufs_sm8250 import Rig, connect

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from model_only import validate_command  # noqa: E402

if not __debug__:
    raise SystemExit('Assertions required. Do not use -O.')

# Linux a6xx_gmu.xml offsets are GPU-relative DWORDs, not GMU byte offsets.
GPU = 0x03d00000
CM3_RESET = GPU + 4 * 0x1f800
FW_INIT = GPU + 4 * 0x1f81c
COUNTER = GPU + 4 * 0x1f888
SPTPRAC = GPU + 4 * 0x1f8d0
HFI_CTRL = GPU + 4 * 0x1f980
TO_HOST = GPU + 4 * 0x1f992
HOST_SET = GPU + 4 * 0x1f994
HOST_CLEAR = GPU + 4 * 0x1f995
HOST_PENDING = GPU + 4 * 0x1f996
GPU_SET = 1 << 30  # a6xx_gmu.c, non-legacy OOB GPU_SET. ACK would be bit 31.
GX_GMU_CLK = 0x03d91064
GMU_CMD, GMU_CFG = 0x03d91120, 0x03d91124
WAIT_FIELDS = 0x00282000
GX_POWER_OFF = 1 << 6
GX_CLOCK_OFF = 1 << 7


class PowerRig(Rig):
    """Use the shared QMP/QTest protocol with a guarded, diskless TCG board."""

    def __init__(self, qemu, out, sockets, profile, *, diagnostic=False, gdsc=True):
        self.irq, self.events, self.connections = {}, [], []
        self.refusals = 0
        self.writes_refused = 0
        self.trace = out / 'qemu.log'
        idle = out / 'idle.bin'
        idle.write_bytes(struct.pack('<II', 0xd503207f, 0x17ffffff))  # wfi, b -4
        self.cmd = [str(qemu), '-M', 'tb371fc,ufs-enabled=off,rpmh-boot-configured=off,' + profile,
                    '-accel', 'tcg,thread=single', '-m', '128M', '-smp', '8', '-S',
                    '-display', 'none', '-serial', 'null', '-monitor', 'none',
                    '-global', 'qcom-adreno-a650.sp-backend=cpu',
                    '-global', 'qcom-gdsc.enabled-reference=' + ('on' if gdsc else 'off'),
                    '-global', 'qcom-sm8250-gpucc.enabled-reference=on',
                    '-device', f'loader,file={idle},addr=0x80200000,cpu-num=0,force-raw=on',
                    '-qtest', f'unix:{sockets}/t,server=on,wait=off',
                    '-qtest-log', str(out / 'qtest.log'),
                    '-qmp', f'unix:{sockets}/m,server=on,wait=off',
                    '-d', 'unimp,guest_errors', '-D', str(self.trace)]
        if diagnostic:
            self.cmd += ['-global', 'tb371fc-gmu.sptprac-diagnostic=on']
        validate_command(self.cmd)
        self.log = (out / 'qemu.stderr').open('wb')
        try:
            self.p = subprocess.Popen(self.cmd, stdin=subprocess.DEVNULL,
                                      stdout=subprocess.DEVNULL, stderr=self.log)
            for name in ('t', 'm'):
                peer = connect(sockets / name, self.p)
                self.connections.append(peer)
            self.q, self.m = (p.makefile('rwb', buffering=0) for p in self.connections)
            assert 'QMP' in json.loads(self.m.readline())
            self.monitor('qmp_capabilities')
            assert self.prop('/machine/adreno-a650', 'sp-backend') == 'cpu'
        except BaseException:
            self.close()
            raise

    def prop(self, path, name):
        return self.monitor('qom-get', {'path': path, 'property': name})

    def run_until(self, address, expected):
        # Allow model timers to run. The wall deadline only bounds test failure.
        end = time.monotonic() + 5
        self.monitor('cont')
        while self.r(address) != expected:
            if time.monotonic() >= end:
                raise TimeoutError(f'{address:#x} did not reach {expected:#x}')
            time.sleep(0.001)
        self.monitor('stop')
        assert not self.monitor('query-status')['running']

    def vote(self, resource, level):
        # APPS DRV2 active TCS0. Use the reference cmd-db address, not a dump.
        address = self.prop('/machine/rpmh', f'res.{resource}.address')
        base = 0x18220d00
        for offset, value in ((0x14, 0), (0x1c, 0), (8, 1), (0x30, 0x10108),
                              (0x34, address), (0x38, level), (0x10, 0),
                              (0x1c, 1), (0x14, 0x10000), (0x14, 0x1010000)):
            self.w(base + offset, value)
        assert self.r(base + 0x3c) == 0x100
        self.run_until(base + 0x3c, 0x10100)
        assert self.prop('/machine/rpmh', f'res.{resource}.enabled') == bool(level)
        if resource == 'gfx.lvl':
            assert self.prop(GX_PATH, 'parent-on') is bool(level)

    def drive(self, pin, high):
        self.command(f'set_irq_in {GMU} sptprac-input {pin} {int(high)}')

    def observe(self, low, clock_off):
        for pin in range(6):
            self.drive(pin, (low >> pin) & 1)
        self.drive(6, clock_off)

    def status(self, mask, value):
        assert self.prop(GMU, 'sptprac-known-mask') == mask
        assert self.prop(GMU, 'sptprac-value') == value
        # QTest discards MemTxResult. Check the counter before using data.
        result = self.r(SPTPRAC)
        if mask != 0xff:
            self.refusals += 1
        assert self.prop(GMU, 'unknown-reads') == self.refusals
        if mask == 0xff:
            assert result == value, (result, value)
            return result
        return None

    def gmu(self, pending=0, *, mask=0, value=0):
        state = dict(reset=self.r(CM3_RESET), fw_init=self.r(FW_INIT),
                     hfi=self.r(HFI_CTRL), to_host=self.r(TO_HOST),
                     pending=self.r(HOST_PENDING), releases=self.prop(GMU, 'reset-releases'),
                     publications=self.prop(GMU, 'firmware-status-writes'))
        assert state == dict(reset=1, fw_init=0, hfi=0, to_host=0, pending=pending,
                             releases=0, publications=0), state
        state.update(sptprac=self.status(mask, value), known_mask=mask,
                     known_value=value, rejected_sptprac_reads=self.refusals)
        return state


def reference(r, rows):
    def sample(label, control, powered, clock, pending=0):
        row = dict(stage=label, gdscr=r.r(GX_GDSCR), cfg=r.r(GX_CONFIG),
                   domain=r.r(GX_DOMAIN), gx_gmu_clk=r.r(GX_GMU_CLK),
                   gmu=r.gmu(pending, mask=GX_POWER_OFF,
                             value=0 if powered else GX_POWER_OFF))
        rows.append(row)
        assert row['gdscr'] == control | (PWR_ON if powered else 0), row
        assert row['cfg'] == (POWER_UP_COMPLETE if powered else POWER_DOWN_COMPLETE), row
        assert row['domain'] == 1, row  # CLAMP_IO stays asserted throughout.
        assert row['gx_gmu_clk'] == (1 if clock else 1 << 31), row
        assert r.prop(GX_PATH, 'state-known') is True
        assert r.prop(GX_PATH, 'power-on') is powered

    collapsed = WAIT_FIELDS | COLLAPSE
    r.w(GX_GDSCR, collapsed)
    r.vote('gfx.lvl', 2)
    # Even explicit test inputs are ignored outside diagnostic mode.
    r.observe(0x14, True)
    sample('gfx vote only', collapsed, False, False)
    r.w(GMU_CFG, 0x100001)  # XO, HID=1
    r.w(GMU_CMD, 3)  # ROOT_EN | UPDATE
    # With boot votes disabled, the RCG can commit while XO is stopped.
    r.run_until(GMU_CMD, (1 << 31) | 2)
    r.w(GX_GMU_CLK, 1)
    assert r.r(GX_GMU_CLK) == (1 << 31) | 1
    r.vote('xo.lvl', 3)
    assert r.r(GMU_CMD) == 2
    sample('GMU branch running', collapsed, False, True)

    # Paused TCG makes synchronous reference feedback observable without
    # estimating a rail delay or supplying a firmware ready value.
    ticks = r.r(COUNTER)
    r.w(GX_GDSCR, WAIT_FIELDS)
    sample('software collapse released', WAIT_FIELDS, True, True)
    assert r.r(COUNTER) == ticks
    r.w(HOST_SET, GPU_SET)
    r.w(GX_GMU_CLK, 0)
    sample('branch stopped with OOB pending', WAIT_FIELDS, True, False, GPU_SET)
    r.vote('gfx.lvl', 0)
    sample('gfx withdrawn with OOB pending', WAIT_FIELDS, False, False, GPU_SET)
    r.w(HOST_CLEAR, GPU_SET)
    r.vote('gfx.lvl', 2)
    sample('gfx restored', WAIT_FIELDS, True, False)
    r.w(GX_GDSCR, collapsed)
    sample('collapsed again', collapsed, False, False)


def configuration(r, rows):
    # RSCC configuration and the RPMh GPU TCS have mutually exclusive windows.
    for bank, offset, value in TABLE:
        r.w(BANKS[bank][1] + offset, value)
    config = {key: r.prop(DEVICE, key) for key in (
        'accepted-writes', 'valid-write-mask', 'sequencer-execution-modeled',
        'ack-source-bound')}
    assert config == {'accepted-writes': 19, 'valid-write-mask': (1 << 19) - 1,
                      'sequencer-execution-modeled': False, 'ack-source-bound': False}, config
    r.w(GX_GDSCR, WAIT_FIELDS)
    assert r.prop(GX_PATH, 'parent-known') is False
    assert r.prop(GX_PATH, 'state-known') is False
    assert r.prop(GX_PATH, 'power-on') is False
    for address in (GX_GDSCR, GX_CONFIG):
        r.r(address)  # Unknown feedback, never use the returned bytes.
    assert r.trace.read_text().count(UNKNOWN_PARENT) == 2
    r.observe(0x14, True)
    rows.append(dict(stage='RSCC/PDC configuration only', config=config, gmu=r.gmu()))


def disabled(r, rows):
    r.observe(0x14, True)
    rows.append(dict(stage='GDSC disabled', gmu=r.gmu()))


def observations(r, rows):
    # Synthetic input vectors exercise the XML fields, not silicon defaults.
    r.w(GX_GDSCR, COLLAPSE)
    r.vote('gfx.lvl', 2)
    r.w(HOST_SET, GPU_SET)
    r.drive(6, True)
    r.status(0xc0, 0xc0)  # The firmware mask alone cannot satisfy a word read.
    for pin in range(5):
        r.drive(pin, (0x14 >> pin) & 1)
    r.status(0xdf, 0xd4)
    r.drive(5, False)
    rows.append(dict(stage='observed off', gmu=r.gmu(GPU_SET, mask=0xff, value=0xd4)))

    # A new power state needs fresh inputs, including the independent HM clock.
    r.w(GX_GDSCR, 0)
    r.status(GX_POWER_OFF, 0)
    for pin in range(6):
        r.drive(pin, (0x28 >> pin) & 1)
    r.status(0x7f, 0x28)
    r.drive(6, True)
    r.status(0xff, GX_CLOCK_OFF | 0x28)
    r.drive(6, False)
    rows.append(dict(stage='observed clock running',
                     gmu=r.gmu(GPU_SET, mask=0xff, value=0x28)))
    r.w(SPTPRAC, 0xffffffff)
    r.writes_refused += 1
    assert r.prop(GMU, 'unknown-writes') == r.writes_refused
    r.status(0xff, 0x28)
    r.vote('gfx.lvl', 0)
    r.status(GX_POWER_OFF, GX_POWER_OFF)
    r.observe(0x14, True)
    r.status(0xff, 0xd4)
    try:
        r.monitor('migrate', file_channels(r.trace.parent / 'blocked.mig'))
    except AssertionError as exc:
        assert 'external SPTPRAC observations cannot be migrated' in str(exc), exc
    else:
        raise AssertionError('external observations were migratable')
    first = len(r.events)
    r.monitor('system_reset')
    end = time.monotonic() + 5
    while not any(event['event'] == 'RESET' for event in r.events[first:]):
        if time.monotonic() >= end:
            raise TimeoutError('no RESET event')
        r.monitor('query-status')
    rows.append(dict(stage='reset', gmu=r.gmu(mask=GX_POWER_OFF, value=GX_POWER_OFF)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', required=True, type=Path)
    parser.add_argument('--out', required=True, type=Path)
    args = parser.parse_args()
    out, qemu = args.out.resolve(), args.qemu.resolve(strict=True)
    out.mkdir(parents=True, exist_ok=False)
    result = dict(passed=False, qemu_sha256=sha256_file(qemu),
                  test_sha256=sha256_file(__file__), cases=[])
    try:
        for test, profile, options in (
                (reference, 'rpmh-profile=reference', {}),
                (configuration, 'rpmh-profile=off,gmu-rpmh-config-reference=on',
                 dict(diagnostic=True)),
                (disabled, 'rpmh-profile=reference', dict(diagnostic=True, gdsc=False)),
                (observations, 'rpmh-profile=reference', dict(diagnostic=True))):
            directory = out / test.__name__
            directory.mkdir()
            with tempfile.TemporaryDirectory() as sockets:
                r = PowerRig(qemu, directory, Path(sockets), profile, **options)
                case = dict(command=r.cmd, samples=[])
                result['cases'].append(case)
                try:
                    test(r, case['samples'])
                    diagnostic = 'tb371fc-gmu: unsupported host read reg=0x1f8d0 host=0x3d7e340 '
                    assert r.trace.read_text().count(diagnostic) == r.refusals
                    assert r.prop(GMU, 'unknown-reads') == r.refusals
                    assert r.prop(GMU, 'unknown-writes') == r.writes_refused
                finally:
                    r.close()
                assert r.p.returncode == 0, r.p.returncode
        result['passed'] = True
    finally:
        (out / 'result.json').write_text(json.dumps(result, indent=2) + '\n')
    print('PASS', out / 'result.json')


if __name__ == '__main__':
    main()
