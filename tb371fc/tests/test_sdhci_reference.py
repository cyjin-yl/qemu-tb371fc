#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the SDHC2 reference's vendor probe and empty-slot power path.

Uses the existing owned-child QMP/qtest transport. Register sequences come
from the pinned Lenovo sdhci-msm driver; this does not boot that driver or
claim card transfers, analogue timing, or Android userspace success.
"""
import argparse
import json
from pathlib import Path
import re
import sys
import traceback

from geni_i2c_test_transport import I2CRig, put_json, sha, verify_i2c_cleanup


BASE = 0x08804000
PATH = '/machine/sdhci2'
TYPE = 'qcom-sm8250-sdhci'
DEFAULT_MACHINE = 'tb371fc,ufs-enabled=off,gcc-boot-configured=off'
STATUS, MASK, CLEAR, ACK = 0x240, 0x244, 0x248, 0x24c
BUS_OFF, BUS_ON, IO_LOW, IO_HIGH = 1, 2, 4, 8
CAP0_DEFAULT = 0x057834b4
GCC = 0x00100000
CORE_CLOCK = '/machine/gcc/gcc_sdcc2_apps_clk'
PERIOD_400KHZ = (1_000_000_000 << 32) // 400_000
# Unconditional save addresses in sdhci_msm_registers_save(), plus DLL status.
VENDOR_SAVE = (0x20c, MASK, 0x210, 0x250, ACK, 0x21c, 0x32c,
               0x200, 0x254, 0x258, 0x388)
STANDARD_SAVE = (0x2c, 0x3c, 0x38, 0x34, 0x28, 0x44)


def read(r, offset, width='l'):
    return int(r.qt(f'read{width} {BASE + offset:#x}')[0], 0)


def write(r, offset, value, width='l'):
    r.qt(f'write{width} {BASE + offset:#x} {value:#x}')


def power(r, status, level):
    assert read(r, STATUS, 'b') == status, (status, read(r, STATUS))
    assert read(r, STATUS) == status
    assert r.qt('endianness') == ['little']  # Drain IRQ notifications.
    assert r.irq[1] is level, (status, level, r.irq)
    assert r.irq[0] is False, r.irq


def diagnostics(text):
    return [(op, int(addr, 16), int(size), region, reason)
            for op, addr, size, region, reason in re.findall(
                r"Invalid (read|write) at addr 0x([0-9a-fA-F]+), "
                r"size ([0-9]+), region '([^']+)', reason: (.+)", text)]


def clock_period(r):
    return r.monitor('qom-get', {'path': CORE_CLOCK,
                                'property': 'qtest-clock-period'})


def gcc_write(r, offset, value):
    r.qt(f'writel {GCC + offset:#x} {value:#x}')


def probe(r):
    assert r.monitor('qom-get', {'path': '/machine',
                               'property': 'sdhci2-reference'}) is True
    assert read(r, 0xfe, 'w') == 0x2402
    assert read(r, 0x318) == 0x10000034
    assert read(r, 0x328) == 0
    assert read(r, 0x40) == CAP0_DEFAULT
    cap1 = read(r, 0x44)
    assert not (read(r, 0x24) & (1 << 16)), 'The reference slot must be empty'
    assert not (read(r, 0x29, 'b') & 1)
    assert read(r, 0x20c) == 0xa1c

    write(r, 0x20c, 0xa1c)  # The exact write that aborted full08.
    write(r, 0x20c, read(r, 0x20c) | (1 << 7))
    write(r, 0x250, read(r, 0x250) & ~(1 << 10))
    caps = read(r, 0x40) | (1 << 25) | (1 << 26)
    write(r, 0x21c, caps)
    assert read(r, 0x21c) == read(r, 0x40) == caps
    assert read(r, 0x44) == cap1
    write(r, 0x20c, read(r, 0x20c) | (1 << 15))
    assert read(r, 0x20c) == (0xa1c | (1 << 7) | (1 << 15))
    write(r, CLEAR, read(r, STATUS))
    write(r, ACK, read(r, ACK))
    write(r, MASK, 0xf)
    power(r, 0, False)

    # Reset-workaround request belongs to FUNC2, not SPEC3 or DLL_CONFIG.
    dll = read(r, 0x200)
    func2 = read(r, 0x210)
    write(r, 0x200, dll | (1 << 30))
    write(r, 0x210, func2 | (1 << 21))
    assert read(r, 0x210) == func2 and read(r, 0x200) == (dll | (1 << 30))
    write(r, 0x200, dll)
    return {'version': 0x2402, 'core_version': 0x10000034,
            'cap0_override': caps, 'card_present': False}


def empty_slot_power(r):
    write(r, MASK, 0, 'b')
    write(r, 0x29, 0x0f, 'b')
    power(r, BUS_ON, False)
    assert not (read(r, 0x29, 'b') & 1), 'Generic SDHCI must retain no-card filtering'
    write(r, MASK, 0xf, 'b')
    power(r, BUS_ON, True)
    write(r, ACK, 2, 'b')  # BUS_FAIL cannot substitute for W1C.
    power(r, BUS_ON, True)
    write(r, CLEAR, BUS_ON, 'b')
    write(r, ACK, 2, 'b')
    power(r, 0, False)
    write(r, 0x29, 0x0f, 'b')
    power(r, 0, False)  # A repeated request is not a new transition.
    write(r, 0x29, 0, 'b')
    power(r, BUS_OFF, True)
    write(r, CLEAR, IO_LOW, 'b')
    power(r, BUS_OFF, True)
    write(r, CLEAR, BUS_OFF, 'b')
    write(r, ACK, 1, 'b')
    power(r, 0, False)
    write(r, 0x29, 0, 'b')
    power(r, 0, False)
    return {'bus_on_while_empty': True, 'mask_preserves_pending': True,
            'bus_fail_then_bus_off_completed': True}


def voltage(r):
    write(r, 0x3e, 8, 'w')
    assert read(r, 0x3e, 'w') & 8
    power(r, IO_LOW, True)
    write(r, CLEAR, IO_LOW, 'b')
    write(r, ACK, 4, 'b')
    write(r, 0x3e, 8, 'w')
    power(r, 0, False)

    write(r, MASK, 0)
    write(r, 0x3c, 0)  # PM uses an aligned 32-bit access containing HOST_CONTROL2.
    assert not (read(r, 0x3e, 'w') & 8)
    power(r, IO_HIGH, False)
    write(r, MASK, IO_HIGH)
    power(r, IO_HIGH, True)
    write(r, CLEAR, IO_HIGH)
    write(r, ACK, 4)
    write(r, MASK, 0xf)

    for value, event in ((8, IO_LOW), (0, IO_HIGH)):
        write(r, 0x3e, value, 'b')
        assert read(r, 0x3e, 'w') & 8 == value
        power(r, event, True)
        write(r, CLEAR, event)
        write(r, ACK, 4)
        power(r, 0, False)
    return {'control_access_widths': [1, 2, 4], 'readback_matches_request': True,
            'same_value_does_not_retrigger': True}


def soft_reset(r):
    caps, vendor = read(r, 0x40), read(r, 0x20c)
    write(r, 0x28, 0x0f00)  # PM-style write containing POWER_CONTROL.
    power(r, BUS_ON, True)
    write(r, CLEAR, BUS_ON)
    write(r, ACK, 2)
    write(r, 0x3c, 8 << 16)
    power(r, IO_LOW, True)
    write(r, CLEAR, IO_LOW)
    write(r, ACK, 4)
    for reset in (2, 4):  # CMD and DAT reset leave both request fields alone.
        write(r, 0x2f, reset, 'b')
        power(r, 0, False)
        assert read(r, 0x3e, 'w') & 8
    write(r, 0x2f, 1, 'b')
    power(r, BUS_OFF | IO_HIGH, True)
    assert read(r, 0x2f, 'b') == read(r, 0x29, 'b') == 0
    assert not (read(r, 0x3e, 'w') & 8)
    assert read(r, MASK) == 0xf
    assert read(r, 0x40) == read(r, 0x21c) == caps
    assert read(r, 0x20c) == vendor
    write(r, CLEAR, BUS_OFF | IO_HIGH)
    write(r, ACK, 5)
    write(r, 0x2f, 1, 'b')
    power(r, 0, False)
    return {'cmd_dat_preserve_requests': True, 'reset_all_events': BUS_OFF | IO_HIGH,
            'vendor_mask_and_cap0_preserved': True}


def idle_pm_and_holes(r):
    # Kona's 400 kHz row: TCXO / 12 * 1/4; native clk_rcg2 M/N/D encoding.
    for offset, value in ((0x14010, 0x2017), (0x14014, 1),
                          (0x14018, 0xfc), (0x1401c, 0xfb),
                          (0x1400c, 1), (0x14008, 1), (0x14004, 1)):
        gcc_write(r, offset, value)
    r.qt('clock_step 100000')
    # clk_rcg2 polls UPDATE completion. With -S, clock_step alone need not
    # dispatch virtual timers; the GCC MMIO poll evaluates the elapsed latch.
    assert not (int(r.qt('readl 0x11400c')[0], 0) & 1)
    assert clock_period(r) == PERIOD_400KHZ, clock_period(r)
    write(r, 0x2c, 1, 'w')
    assert read(r, 0x2c, 'w') & 3 == 3
    write(r, 0x2c, 7, 'w')
    assert read(r, 0x2c, 'w') & 7 == 7
    write(r, 0x200, read(r, 0x200) | (1 << 30))
    write(r, 0x200, read(r, 0x200) | (1 << 29))
    assert not (read(r, 0x208) & ((1 << 7) | (1 << 11)))

    # Actual low-speed save/restore set, including unconditional DLL reads.
    write(r, 0x2c, 0, 'w')
    saved = {offset: read(r, offset) for offset in VENDOR_SAVE + STANDARD_SAVE}
    gcc_write(r, 0x14004, 0)
    gcc_write(r, 0x14008, 0)
    r.qt('clock_step 100000')
    assert clock_period(r) == 0
    assert {offset: read(r, offset) for offset in saved} == saved
    assert read(r, 0x208) == 0
    gcc_write(r, 0x14008, 1)
    gcc_write(r, 0x14004, 1)
    r.qt('clock_step 100000')
    assert clock_period(r) == PERIOD_400KHZ
    write(r, MASK, 0)
    for offset in (0x20c, 0x210, 0x250, 0x2c, 0x3c, 0x38, 0x34, 0x28,
                   0x21c, 0x44, 0x32c):
        write(r, offset, saved[offset])
    write(r, CLEAR, read(r, STATUS, 'b'), 'b')
    write(r, ACK, saved[ACK])
    write(r, MASK, saved[MASK])
    assert {offset: read(r, offset) for offset in saved} == saved
    power(r, 0, False)

    before = {offset: read(r, offset) for offset in (*saved, STATUS, 0x208, 0x40)}
    old_diagnostics = diagnostics(r.stderr())
    assert old_diagnostics == [], old_diagnostics
    read(r, 0x204)
    write(r, 0x204, 0xfeedface)
    power(r, 0, False)
    assert {offset: read(r, offset) for offset in before} == before
    rejected = diagnostics(r.stderr())
    assert rejected == [('read', 0x204, 4, TYPE, 'rejected'),
                        ('write', 0x204, 4, TYPE, 'rejected')], rejected
    gcc_write(r, 0x14004, 0)
    gcc_write(r, 0x14008, 0)
    r.qt('clock_step 100000')
    assert clock_period(r) == read(r, 0x2c, 'w') == 0
    return {'core_clock_hz': 400_000, 'final_clock_stopped': True,
            'pm_saved_offsets': [hex(offset) for offset in saved],
            'unknown_hole_rejections': rejected}


def main():
    if not __debug__:
        raise SystemExit('Assertions are required; do not use Python -O.')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', required=True)
    parser.add_argument('--machine', default=DEFAULT_MACHINE)
    parser.add_argument('--out', required=True)
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=False)
    base_machine = ','.join(part for part in args.machine.split(',')
                            if not part.startswith('sdhci2-reference='))
    report = {'schema': 'tb371fc-sdhci-reference-qtest-v1', 'passed': False,
              'binary': {'path': str(Path(args.qemu).resolve()), 'sha256': sha(args.qemu)},
              'machine_base': base_machine, 'checks': [],
              'actual_guest_driver_executed': False, 'sd_card_attached': False,
              'qtest_ok_is_memtx_result': False}
    try:
        off = argparse.Namespace(**vars(args))
        off.machine = base_machine
        r = I2CRig(off, out / 'default-off', enabled=None)
        try:
            assert r.monitor('qom-get', {'path': '/machine',
                                       'property': 'sdhci2-reference'}) is False
            assert 'sdhci2' not in {item['name'] for item in
                                   r.monitor('qom-list', {'path': '/machine'})}
            read(r, 0x20c)
            write(r, 0x20c, 0xa1c)
        finally:
            r.close()
        expected = [('read', BASE + 0x20c, 4, '(null)', 'rejected'),
                    ('write', BASE + 0x20c, 4, '(null)', 'rejected')]
        assert diagnostics(r.stderr()) == expected, diagnostics(r.stderr())
        report['checks'].append({'name': 'default-off', 'rejections': expected})

        on = argparse.Namespace(**vars(args))
        on.machine = base_machine + ',sdhci2-reference=on'
        r = I2CRig(on, out / 'reference-on', enabled=None)
        try:
            r.irq[1] = False
            r.qt('irq_intercept_out ' + PATH + ' sysbus-irq')
            for function in (probe, empty_slot_power, voltage, soft_reset, idle_pm_and_holes):
                report['checks'].append({'name': function.__name__, **function(r)})
        finally:
            r.close()
        report['processes'] = verify_i2c_cleanup(out, {'default-off': 0, 'reference-on': 0})
        assert sha(args.qemu) == report['binary']['sha256']
        report['passed'] = True
    except BaseException as exc:
        report['error'] = f'{type(exc).__name__}: {exc}'
        report['traceback'] = traceback.format_exc()
    finally:
        put_json(out / 'result.json', report)
    print(json.dumps({'passed': report['passed'], 'checks': len(report['checks']),
                      'error': report.get('error')}, sort_keys=True))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    sys.exit(main())
