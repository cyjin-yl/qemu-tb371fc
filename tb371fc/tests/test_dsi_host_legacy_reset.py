#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Compare legacy-global and strict-machine DSI software-reset policies.

This component fixture uses QTest MMIO and the existing disconnected MMCX
parent-input fixture. It executes no guest CPU, packet DMA, firmware, migration,
or disk operation, and supplies no PHY-ready or DSI IRQ input.
"""
import argparse
import json
from pathlib import Path
import traceback

from qce_bam_test_transport import put_json, sha
from test_dpu_linear import cleanup
from test_dsi_host import GCC, HOST_GUARD, PHY_GUARD, TYPE, HostRig

POLICY = 'legacy-sw-reset-reference'
RESET, CTRL, CLOCK_CTRL, TIMING = 0x118, 0x004, 0x11c, 0x0b8

if not __debug__:
    raise SystemExit('Assertions required; do not use -O.')


def reset_attempt(r, bank, accepted):
    before = r.stderr()
    r.hwrite(bank, RESET, 1)
    # QTest itself returns OK for a MemTx failure. The register state and the
    # device's exact diagnostic distinguish acceptance from rejection.
    assert r.hread(bank, RESET) == int(accepted), (bank, accepted)
    delta = r.stderr()[len(before):]
    if accepted:
        assert 'rejected write' not in delta, delta
        assert r.hread(bank, TIMING) == 0x12345678
        r.hwrite(bank, RESET, 0)
        assert r.hread(bank, RESET) == 0
    else:
        expected = f'{TYPE} bank{bank} rejected write offset=0x118 size=4 reason=-22'
        assert expected in delta, delta
    assert r.hread(bank, 0x110) == 0  # reset does not manufacture IRQ status


def exercise(args, legacy):
    name = 'legacy-globals' if legacy else 'strict-machine-conflicting-global'
    globals_ = ((TYPE + '.enabled-reference=on',
                 'qcom-sm8250-dsi-pll.enabled-reference=on') if legacy else
                (TYPE + '.' + POLICY + '=on',))
    r = HostRig(args, args.out / name, enabled=not legacy,
                extra_globals=globals_)
    observations = {'profile': name, 'legacy_expected': legacy, 'rounds': []}
    try:
        # Repeat after real system reset so the policy cannot disappear when
        # host_reset_enter reconstructs the core.
        for round_name in ('initial', 'after-system-reset'):
            if round_name != 'initial':
                r.monitor('system_reset')
            # QTest's virtual clock is process-scoped and survives system_reset;
            # clocks() keeps DpuRig.step()'s absolute, monotonic-time assertion.
            r.power()
            r.clocks()
            r.put(GCC + 0xb034, 0)
            assert not r.get(GCC + 0xb034) & 1
            for bank in range(2):
                r.hwrite(bank, CTRL, 0)
                r.hwrite(bank, CLOCK_CTRL, 0x3f)
                r.hwrite(bank, TIMING, 0x12345678)
                # This first functional assertion fails on unmodified B14's
                # legacy path; it does not depend on a new QOM property.
                reset_attempt(r, bank, legacy)
                selected = r.monitor('qom-get', {
                    'path': f'/machine/dsi-host{bank}', 'property': POLICY})
                assert selected is legacy, (name, bank, selected)

                # 808's legacy predicate also allowed stored local gates=0.
                r.hwrite(bank, CLOCK_CTRL, 0)
                reset_attempt(r, bank, legacy)
                # Neither profile may reset an enabled controller.
                r.hwrite(bank, CTRL, 1)
                reset_attempt(r, bank, False)
                r.hwrite(bank, CTRL, 0)

            # The real GCC gate restores the connected strict fabric carrier.
            # It supplies no carrier to the legacy-global topology.
            r.put(GCC + 0xb034, 1)
            assert r.get(GCC + 0xb034) & 1
            for bank in range(2):
                r.hwrite(bank, CLOCK_CTRL, 0x3e)
                reset_attempt(r, bank, legacy)
                r.hwrite(bank, CLOCK_CTRL, 0x3f)
                reset_attempt(r, bank, True)
                state = r.observe(bank)
                assert state['phase'] == state['successful-dma-bytes'] == 0
                assert state['completed-transfers'] == state['packets-transmitted'] == 0
                assert state['wire-bytes-transmitted'] == state['bta-timeouts'] == 0
                assert state['dma-faults'] == state['phy-ready'] == 0
                assert not state['last-error']
            observations['rounds'].append(round_name)

        assert r.monitor('qom-get', {'path': '/machine/dsi-pll',
                                    'property': 'mainline-phy-reference'}) is (not legacy)
        blocked = r.monitor('query-migrate')['blocked-reasons']
        guards = [x for x in blocked if x.startswith('non-migratable device: ')]
        expected = ['non-migratable device: ' + HOST_GUARD] * 2
        if not legacy:
            expected.append('non-migratable device: ' + PHY_GUARD)
        assert sorted(guards) == sorted(expected), blocked
        for bank in range(2):
            assert any(TYPE + f' bank{bank} enabled reference' in x for x in blocked)
        observations['blocked_reasons'] = blocked
        observations['passed'] = True
        return observations
    finally:
        r.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', required=True, type=Path)
    parser.add_argument('--out', required=True, type=Path)
    args = parser.parse_args()
    args.qemu, args.out = args.qemu.resolve(), args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    report = {'schema': 'tb371fc-dsi-legacy-reset-policy-v1',
              'passed': False, 'profiles': [],
              'qemu_sha256': sha(args.qemu), 'test_sha256': sha(Path(__file__)),
              'helper_sha256': sha(Path(__file__).with_name('test_dsi_host.py')),
              'guest_cpu_executed': False, 'migration_executed': False,
              'snapshot_executed': False, 'phy_ready_injected': False,
              'dsi_irq_injected': False, 'frames_attested': 0}
    try:
        for legacy in (True, False):
            report['profiles'].append(exercise(args, legacy))
        assert sha(args.qemu) == report['qemu_sha256']
        report['passed'] = True
    except BaseException:
        report['error'] = traceback.format_exc()
        raise
    finally:
        # exercise() closes its process even when a behavioral assertion fails.
        # Preserve those actual records for the expected unmodified-B14 failure,
        # while keeping both the original failure and any cleanup failure fatal.
        report['processes'] = []
        cleanup_failed = False
        try:
            for path in sorted(args.out.glob('*/cleanup.json')):
                report['processes'].append({
                    'fixture': path.parent.name, **json.loads(path.read_text())})
            assert cleanup(args.out) == report['processes']
            if report['passed']:
                assert len(report['processes']) == 2
        except BaseException:
            cleanup_failed = True
            report['cleanup_error'] = traceback.format_exc()
            report['passed'] = False
        put_json(args.out / 'result.json', report)
        if cleanup_failed and 'error' not in report:
            raise AssertionError('QEMU process cleanup failed; see result.json')
    print(json.dumps({'passed': True, 'profiles': 2, 'guest_cpu_executed': False}))


if __name__ == '__main__':
    main()
