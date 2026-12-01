#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Actual QTest coverage of the A650 GPU RSCC TCS aperture and fifth voter.

Geometry is independently pinned to Qualcomm's msm-modules/graphics sources
on android-msm-eos-5.15-android14-wear: a6xx_reg.h lists TCS0..9 DWORD status
offsets 0x346..0x92e, and adreno_a6xx_gmu.c explicitly says A650 has ten TCS.
The older TB371FC vendor 9d8abeb polls only TCS0..3; it does not establish a
four-TCS hardware limit. Both drivers require idle bit 0.
The explicit reference command-db remains synthetic. This suite exercises
real QEMU MMIO, timers, shared resources and IRQ output; it does not establish
RSCC sequencer behavior, internal GMU IRQ routing or silicon timing.
"""
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import traceback

from test_rpmh_display import DISPLAY, DisplayRig
from test_rpmh_sm8250 import COMPLETE, ISSUED, MSG, TCS_BASE, check

GPU = 4
GPU_BASE = 0x03de0000
GPU_STATUS_REGS = (0x346, 0x3ee, 0x496, 0x53e, 0x5e6,
                   0x68e, 0x736, 0x7de, 0x886, 0x92e)


class GpuRig(DisplayRig):
    def dread(self, offset, drv=2):
        if drv == GPU:
            return self.raw_read(GPU_BASE + offset)
        return super().dread(offset, drv)

    def dwrite(self, offset, value, drv=2):
        if drv == GPU:
            self.raw_write(GPU_BASE + offset, value)
        else:
            super().dwrite(offset, value, drv)

    def gpu_idle(self, tcs=0):
        return self.raw_read(GPU_BASE + 4 * GPU_STATUS_REGS[tcs])


def ten_banks_and_no_false_sequencer_registers(r):
    for tcs, reg in enumerate(GPU_STATUS_REGS):
        check(r.tcs(tcs, 0x18) == 4 * reg, 'vendor TCS status geometry')
        check(r.gpu_idle(tcs) == 1, ('GPU reset idle', tcs))
        check(r.status(drv=GPU, tcs=tcs) == 0, 'reset command status')
    check(r.dread(TCS_BASE, GPU) == r.dread(TCS_BASE + 4, GPU) == 0,
          'GPU IRQ reset state')
    start = r.log_path.stat().st_size
    # These offsets have different GPU meanings; never alias APPS identity,
    # wake registers or a zero-valued successful sequencer read.
    for offset in (0, 4, 0xc, 0x10, 0x38, 0x40, 0x400, 0x404, 0x600):
        r.dread(offset, GPU)
        r.dwrite(offset, 1, GPU)
    r.dread(r.tcs(10, 0x18), GPU)
    r.dwrite(r.tcs(10, 0x30), MSG, GPU)
    log = r.log_path.read_text()[start:]
    for offset in (0, 4, 0xc, 0x10, 0x38, 0x40, 0x400, 0x404, 0x600):
        for operation in ('read', 'write'):
            check(f'DRV4 unsupported {operation} @0x{offset:04x}' in log,
                  ('GPU unsupported register silently accepted', offset, log))
    check('DRV4 unsupported read @0x2758' in log, 'unsupported GPU bank exposed')
    check('DRV4 unsupported write @0x2770' in log, 'unsupported GPU bank writable')
    for drv in range(3):
        check(r.dread(0, drv) == 0x20700, 'APPS layout changed')
    check(r.dread(0xc, DISPLAY) == 0x80000002, 'display layout changed')


def all_ten_tcs_execute_only_after_trigger_and_deadline(r):
    for tcs in range(10):
        # Slot 15 exercises the last command of the last TCS as well.
        slot = 15 if tcs == 9 else 0
        r.program('gfx.lvl', tcs + 1, drv=GPU, tcs=tcs, slot=slot)
        r.dwrite(r.tcs(tcs, 0x1c), 1 << slot, GPU)
    r.step(5000)
    for tcs in range(10):
        check(r.resource('gfx.lvl') == 0 and r.gpu_idle(tcs) == 1,
              'TCS configuration executed without trigger')
    for tcs in range(10):
        slot = 15 if tcs == 9 else 0
        r.trigger(mask=1 << slot, drv=GPU, tcs=tcs)
        check(r.gpu_idle(tcs) == 0, 'trigger did not make TCS busy')
        r.step(999)
        check(r.resource('gfx.lvl') == tcs, 'GPU service completed before deadline')
        r.step(1)
        check(r.resource('gfx.lvl') == tcs + 1, ('GPU resource vote', tcs))
        check(r.status(slot, GPU, tcs) == ISSUED | COMPLETE,
              ('GPU response status', tcs))
        check(r.gpu_idle(tcs) == 1, ('GPU did not finish', tcs))
    check(r.dread(TCS_BASE + 4, GPU) == 0x3ff, 'ten independent completion bits')
    r.irq_level(GPU, False)
    r.dwrite(TCS_BASE, 0x200, GPU)
    r.irq_level(GPU, True)
    r.dwrite(TCS_BASE + 8, 0x1ff, GPU)
    r.irq_level(GPU, True)
    r.dwrite(TCS_BASE + 8, 0x200, GPU)
    r.irq_level(GPU, False)


def five_voters_aggregate_and_release_independently(r):
    for drv, value in ((0, 1), (1, 2), (2, 3), (DISPLAY, 4), (GPU, 5)):
        r.run_one('gfx.lvl', value, drv=drv)
    for drv, expected in ((GPU, 4), (DISPLAY, 3), (2, 2), (1, 1), (0, 0)):
        r.run_one('gfx.lvl', 0, drv=drv)
        check(r.resource('gfx.lvl') == expected, ('independent GPU ARC vote', drv))
    r.run_one('lnbclka1', 1, field=1, drv=GPU)
    r.run_one('lnbclka1', 1, field=1, drv=2)
    r.run_one('lnbclka1', 0, field=1, drv=2)
    check(r.resource('lnbclka1', 'enabled') == 1, 'APPS erased GPU VRM vote')
    r.run_one('lnbclka1', 0, field=1, drv=GPU)
    check(r.resource('lnbclka1', 'enabled') == 0, 'GPU VRM release failed')


def bcm_staging_and_commit_are_per_gpu_voter(r):
    r.run_one('IP0', 0x20000000 | 77, drv=2)
    r.run_one('IP0', 0x20000000 | 44, drv=GPU)
    r.expect_hz('ipa', 0)
    r.run_one('CE0', 0x60000001, drv=GPU)
    r.expect_hz('ipa', 44_000_000)
    r.run_one('CE0', 0x60000001, drv=2)
    r.expect_hz('ipa', 77_000_000)
    r.run_one('IP0', 0x40000000, drv=2)
    r.expect_hz('ipa', 44_000_000)
    r.run_one('IP0', 0x40000000, drv=GPU)
    r.expect_hz('ipa', 0)


def gpu_completion_irq_is_independent_of_apps_and_display(r):
    for drv in (2, DISPLAY, GPU):
        r.run_one('xo.lvl', 1, drv=drv)
        r.dwrite(TCS_BASE, 1, drv)
        r.irq_level(drv, True)
    r.dwrite(TCS_BASE + 8, 1, GPU)
    r.irq_level(GPU, False)
    r.irq_level(2, True)
    r.irq_level(DISPLAY, True)
    check(r.dread(TCS_BASE + 4, GPU) == 0, 'GPU W1C did not clear')
    for drv in (2, DISPLAY):
        r.dwrite(TCS_BASE + 8, 1, drv)
        r.irq_level(drv, False)


def unsupported_gpu_command_never_acks_or_votes(r):
    r.run_one('gfx.lvl', 2, drv=GPU)
    for kwargs in ({'address': 0x3dead}, {'msg': 0x100}, {'msg': MSG | 2}):
        r.run_one('gfx.lvl', 3, drv=GPU, **kwargs)
        r.step(10000)
        r.expect_stall(2, 'gfx.lvl', drv=GPU)
        check(r.gpu_idle() == 0, 'unknown request became idle')
    r.run_one('gfx.lvl', 0xffffffff, drv=GPU)
    r.expect_stall(2, 'gfx.lvl', drv=GPU)
    r.run_one('gfx.lvl', 3, drv=GPU)
    check(r.resource('gfx.lvl') == 3, 'cancel/reprogram recovery failed')


def response_and_wait_bits_control_command_completion(r):
    r.program('cx.lvl', 2, drv=GPU, slot=0, msg=MSG & ~0x100)
    r.program('mx.lvl', 3, drv=GPU, slot=2, msg=MSG & ~0x100)
    r.trigger(mask=5, wait=4, drv=GPU)
    r.step(1000)
    check(r.status(0, GPU) == ISSUED and r.resource('cx.lvl') == 2,
          'posted write has wrong response status')
    check(r.status(2, GPU) == ISSUED and r.gpu_idle() == 0,
          'waited command was not issued in slot order')
    r.step(1000)
    check(r.status(2, GPU) == ISSUED | COMPLETE and r.resource('mx.lvl') == 3,
          'WAIT bit did not acknowledge completed command')
    check(r.dread(TCS_BASE + 4, GPU) == 1, 'batch completion missing')


def busy_writes_are_rejected_and_cancel_preserves_completed_prefix(r):
    r.program('gfx.lvl', 2, drv=GPU, slot=0)
    r.program('gfx.lvl', 3, drv=GPU, slot=1)
    r.trigger(mask=3, drv=GPU)
    # Writes to a running TCS must not replace pending operands or its mask.
    r.program('gfx.lvl', 4, drv=GPU, slot=1)
    r.dwrite(r.tcs(0, 0x1c), 1, GPU)
    r.step(1000)
    check(r.resource('gfx.lvl') == 2, 'first command did not execute')
    check(r.status(1, GPU) == ISSUED, 'second command was not retained')
    r.dwrite(r.tcs(0, 0x14), 0, GPU)
    r.step(10000)
    check(r.resource('gfx.lvl') == 2, 'cancel executed/rolled back an operand')
    check(r.status(1, GPU) == ISSUED, 'cancel fabricated command completion')
    check(r.gpu_idle() == 1 and r.dread(TCS_BASE + 4, GPU) == 0,
          'cancel fabricated batch completion')


def reserved_masks_and_invalid_control_do_not_trigger(r):
    r.program('gfx.lvl', 2, drv=GPU)
    r.dwrite(TCS_BASE, 0x400, GPU)
    check(r.dread(TCS_BASE, GPU) == 0, 'nonexistent TCS IRQ mask accepted')
    for offset in (0x10, 0x1c):
        r.dwrite(r.tcs(0, offset), 0x10001, GPU)
        check(r.dread(r.tcs(0, offset), GPU) == 0, 'reserved command mask accepted')
    r.dwrite(r.tcs(0, 0x14), 0x1010000, GPU)  # Empty enable mask.
    r.dwrite(r.tcs(0, 0x1c), 1, GPU)
    for control in (0x1000000, 0x1010001):
        r.dwrite(r.tcs(0, 0x14), control, GPU)
    r.step(10000)
    check(r.resource('gfx.lvl') == 0 and r.status(drv=GPU) == 0,
          'invalid GPU control executed a request')


def reset_clears_gpu_votes_pending_irqs_and_commands(r):
    r.run_one('gfx.lvl', 2, drv=2)
    r.run_one('gfx.lvl', 3, drv=GPU)
    r.dwrite(TCS_BASE, 1, GPU)
    r.irq_level(GPU, True)
    r.clear(GPU, 9)
    r.program('mx.lvl', 3, drv=GPU, tcs=9)
    r.trigger(drv=GPU, tcs=9)
    r.monitor('system_reset')
    r.wait_for(lambda: r.dread(TCS_BASE, GPU) == 0, 'GPU reset')
    r.step(10000)
    for name in ('gfx.lvl', 'mx.lvl'):
        check(r.resource(name) == 0, 'GPU resource survived reset')
    for tcs in range(10):
        check(r.gpu_idle(tcs) == 1 and r.status(drv=GPU, tcs=tcs) == 0,
              'GPU command/timer survived reset')
    r.irq_level(GPU, False)


TESTS = (
    ten_banks_and_no_false_sequencer_registers,
    all_ten_tcs_execute_only_after_trigger_and_deadline,
    five_voters_aggregate_and_release_independently,
    bcm_staging_and_commit_are_per_gpu_voter,
    gpu_completion_irq_is_independent_of_apps_and_display,
    unsupported_gpu_command_never_acks_or_votes,
    response_and_wait_bits_control_command_completion,
    busy_writes_are_rejected_and_cancel_preserves_completed_prefix,
    reserved_masks_and_invalid_control_do_not_trigger,
    reset_clears_gpu_votes_pending_irqs_and_commands,
)


def transfer(source, target, directory):
    now = source.last_clock
    source.monitor('stop')
    target.step(now)
    uri = 'unix:' + str(directory / 'migration.sock')
    target.monitor('migrate-incoming', {'uri': uri})
    source.monitor('migrate', {'uri': uri})
    source.wait_for(lambda: source.monitor('query-migrate').get('status')
                   in ('completed', 'failed'), 'GPU RSC migration', timeout=30)
    state = source.monitor('query-migrate')
    check(state['status'] == 'completed', state)
    target.wait_for(lambda: target.monitor('query-status')['status'] != 'inmigrate',
                    'GPU RSC incoming state', timeout=30)
    check(not target.monitor('query-status')['running'], 'target resumed itself')
    return state


def gpu_migration(args, directory):
    source, target = None, None
    try:
        source = GpuRig(args, directory / 'source')
        source.run_one('xo.lvl', 3)
        source.run_one('xo.lvl', 1, drv=DISPLAY, tcs=1)
        source.run_one('gfx.lvl', 2, drv=GPU)
        # Retain this old completion latch while the new command stalls.
        source.dwrite(source.tcs(0, 0x14), 0, GPU)
        source.dwrite(source.tcs(0, 0x1c), 0, GPU)
        source.program('gfx.lvl', 3, drv=GPU, address=0x3dead)
        source.trigger(drv=GPU)
        source.step(1000)
        source.run_one('IP0', 0x20000000 | 44, drv=GPU, tcs=9)
        source.run_one('IP0', 0x20000000 | 77, tcs=1)
        source.dwrite(TCS_BASE, 1, GPU)
        source.program('xo.lvl', 2, drv=GPU, tcs=8)
        source.trigger(drv=GPU, tcs=8)
        target = GpuRig(args, directory / 'target', incoming=True)
        state = transfer(source, target, directory)
        check(target.resource('gfx.lvl') == 2, 'committed GPU vote lost')
        check(target.resource('xo.lvl') == 3, 'APPS vote lost')
        target.irq_level(GPU, True)
        for tcs in (0, 8):
            check(target.status(drv=GPU, tcs=tcs) == ISSUED,
                  'pending/stalled GPU command falsely completed during load')
        target.monitor('cont')
        target.step(999)
        check(target.status(drv=GPU, tcs=8) == ISSUED, 'migrated deadline fired early')
        target.step(1)
        check(target.status(drv=GPU, tcs=8) == ISSUED | COMPLETE,
              'migrated GPU request did not finish')
        target.run_one('xo.lvl', 0)
        check(target.resource('xo.lvl') == 2, 'GPU vote did not survive APPS release')
        target.run_one('CE0', 0x60000001, drv=GPU, tcs=3)
        target.expect_hz('ipa', 44_000_000)
        target.run_one('CE0', 0x60000001)
        target.expect_hz('ipa', 77_000_000)
        target.run_one('IP0', 0x40000000)
        target.expect_hz('ipa', 44_000_000)
        target.run_one('IP0', 0x40000000, drv=GPU, tcs=3)
        target.expect_hz('ipa', 0)
        check(target.status(drv=GPU) == ISSUED, 'unknown GPU request was acknowledged')
        target.run_one('gfx.lvl', 3, drv=GPU)
        check(target.resource('gfx.lvl') == 3, 'GPU stalled request did not recover')
        return dict(test='gpu_state_and_timer_migration', status='pass', migration=state)
    finally:
        if source:
            source.close()
        if target:
            target.close()


def legacy_migration(args, directory, old_to_new):
    source, target = None, None
    source_args, target_args = copy.copy(args), copy.copy(args)
    if old_to_new:
        source_args.qemu = args.legacy_qemu
    else:
        target_args.qemu = args.legacy_qemu
    try:
        source = GpuRig(source_args, directory / 'source')
        for drv, value in ((0, 1), (1, 2), (2, 3), (DISPLAY, 4)):
            source.run_one('gfx.lvl', value, drv=drv)
        target = GpuRig(target_args, directory / 'target', incoming=True)
        state = transfer(source, target, directory)
        check(target.resource('gfx.lvl') == 4, 'legacy aggregate lost')
        target.monitor('cont')
        for drv, expected in ((DISPLAY, 3), (2, 2), (1, 1), (0, 0)):
            target.run_one('gfx.lvl', 0, drv=drv)
            check(target.resource('gfx.lvl') == expected, 'legacy voter layout changed')
        if old_to_new:
            for tcs in range(10):
                check(target.gpu_idle(tcs) == 1, 'absent subsection left GPU nonidle')
            target.run_one('gfx.lvl', 2, drv=GPU)
            check(target.resource('gfx.lvl') == 2, 'GPU unusable after legacy load')
        return dict(test='legacy_to_gpu' if old_to_new else 'unused_gpu_to_legacy',
                    status='pass', migration=state)
    finally:
        if source:
            source.close()
        if target:
            target.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', required=True)
    parser.add_argument('--legacy-qemu', help='Optional pre-GPU-voter binary for both migration directions')
    parser.add_argument('--machine', default='tb371fc,rpmh-profile=reference,rpmh-boot-configured=off,ufs-enabled=off')
    parser.add_argument('--base', type=lambda value: int(value, 0), default=0x18200000)
    parser.add_argument('--cmd-db-base', type=lambda value: int(value, 0), default=0x80860000)
    parser.add_argument('--qom-path', default='/machine/rpmh')
    parser.add_argument('--work-dir', type=Path)
    parser.add_argument('--migration-only', action='store_true')
    args = parser.parse_args()
    args.qemu = os.path.abspath(args.qemu)
    if args.legacy_qemu:
        args.legacy_qemu = os.path.abspath(args.legacy_qemu)
    directory = args.work_dir or Path(tempfile.mkdtemp(prefix='rsc-gpu-'))
    directory.mkdir(parents=True, exist_ok=True)
    check(not (directory / 'result.json').exists(), 'refusing to replace a test receipt')
    with open(args.qemu, 'rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    checks = []
    tests = [] if args.migration_only else list(TESTS)
    expected = len(tests) + 1 + (2 if args.legacy_qemu else 0)
    for index, test in enumerate(tests):
        rig = None
        started = time.monotonic()
        try:
            rig = GpuRig(args, directory / f'{index:02d}')
            test(rig)
            checks.append(dict(test=test.__name__, status='pass',
                               seconds=round(time.monotonic() - started, 4)))
        except Exception:
            checks.append(dict(test=test.__name__, status='fail', error=traceback.format_exc()))
            break
        finally:
            if rig:
                rig.close()
    if all(item['status'] == 'pass' for item in checks):
        try:
            checks.append(gpu_migration(args, directory / 'migration'))
            if args.legacy_qemu:
                checks.append(legacy_migration(args, directory / 'legacy-to-new', True))
                checks.append(legacy_migration(args, directory / 'new-to-legacy', False))
        except Exception:
            checks.append(dict(test='migration', status='fail', error=traceback.format_exc()))
    report = dict(schema_version=1, suite='A650 GPU RSCC actual QTest',
                  qemu=args.qemu, qemu_sha256=digest, machine=args.machine,
                  test_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                  native_command_db=False, legacy_qemu=args.legacy_qemu,
                  scope='GPU ten-TCS MMIO, five-voter digital resource aggregation and migration; no GPU sequencer or CM3 IRQ route',
                  expected_checks=expected, checks=checks,
                  success=len(checks) == expected and all(c['status'] == 'pass' for c in checks))
    output = json.dumps(report, indent=2) + '\n'
    (directory / 'result.json').write_text(output)
    print(output, end='')
    return 0 if report['success'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
