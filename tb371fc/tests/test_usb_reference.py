#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Real QEMU USB/PMIC transactions, IRQ, DMA, clocks and migration.

Pinned driver contract: Lenovo 9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1.
Every pin, ADC sample and host packet below is an explicit synthetic test input.
This does not attest physical voltages, USB signal quality or Android boot.
"""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import re
import struct
import time
import traceback

from test_spmi_pmic_arb import SpmiRig, CORE, CNFG, INTR, ACC, IRQ_CLEAR, DONE, FAILURE
from test_geni_migration import wait_migration
from test_gcc_cpuss import file_channels

if not __debug__:
    raise SystemExit("Acceptance requires assertions; do not use -O.")

PMIC = "/machine/spmi/usb"
PORTS = (0x0a600000, 0x0a800000)
HS = (0x088e3000, 0x088e4000)
SS = (0x088e8000, 0x088eb000)
# Pinned TX DRV/PRE/POST1 words for combo A/B and the secondary UNI lane.
TX_TUNING = ((0x1214, 0x1308, 0x120c, 0x1614, 0x1708, 0x160c),
             (0x214, 0x308, 0x20c))
GCC = 0x00100000
SMMU = 0x15000000
RTC, ALARM, CHGR, DCDC, BATIF, USBIN, DCIN, TYPEC, MISC, PD, ADC, CAL, ADCA, ADCL, PBS = range(6, 21)
PPIDS = (0x060, 0x061, 0x210, 0x211, 0x212, 0x213, 0x214, 0x215,
         0x216, 0x217, 0x231, 0x237, 0x031, 0x431, 0x275)
IRQ_MASKS = (0, 2, 0xdf, 0xf7, 0xfd, 0xff, 0xfe, 0xff, 0xdf, 0xff, 1, 0, 1, 1, 0x10)
SAMPLES = {0x1e: 0x1101, 0x07: 0x1102, 0x4f: 0x1103,
           0x99: 0x1104, 0x83: 0x1105, 0x09: 0x1106}
SAMPLE_SPEC = ",".join(f"2:{channel:x}:{raw:x}" for channel, raw in SAMPLES.items())
SAMPLE_SPEC += ",0:1e:2201,4:1e:3301"
PERIOD_UNIT = 1_000_000_000 << 32
GCTL, GSTS, DCFG, DCTL, DEVTEN, DSTS = 0xc110, 0xc118, 0xc700, 0xc704, 0xc708, 0xc70c
DGCMDPAR, DGCMD, DALEPENA = 0xc710, 0xc714, 0xc720
ACTIVE, IOC, RUN = 1 << 10, 1 << 8, 1 << 31
RAM_EVENT, RAM_TRB, RAM_DATA = 0x80010000, 0x80020000, 0x80030000
WITNESS = 0x80040000
PRIMARY_TX_TUNING = ((0x1214, 0x3f), (0x1308, 0x15), (0x120c, 0x2a),
                     (0x1614, 0x11), (0x1708, 0x22), (0x160c, 0x33))
PHY_TABLE = Path(__file__).resolve().parents[2] / "hw/usb/qcom-sm8250-usb-phy-data.inc"


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def recipes():
    text = PHY_TABLE.read_text()
    tables = []
    for n, count in ((0, 144), (1, 98)):
        body = re.search(rf"usb_ss{n}_init\[\].*?= \{{(.*?)\}};", text, re.S).group(1)
        table = [(int(a, 16), int(b, 16))
                 for a, b in re.findall(r"\{\s*(0x[0-9a-f]+),\s*(0x[0-9a-f]+)\s*\}", body)]
        assert len(table) == count, (n, len(table))
        tables.append(table)
    return tables


class USBRig(SpmiRig):
    def __init__(self, args, directory, incoming=False):
        Path(directory).mkdir(parents=True, exist_ok=True)
        self.last_clock = 0
        super().__init__(args, directory, incoming=incoming)

    def step(self, ns=1000):
        self.last_clock = super().step(ns)
        return self.last_clock

    def rb(self, apid, reg, length=1):
        return int.from_bytes(self.read_bytes(reg, length, apid), "little")

    def wb(self, apid, reg, value, length=1, expected=DONE):
        return self.write_bytes(reg, value.to_bytes(length, "little"), apid, expected)

    def pin(self, pin, level):
        self.command(f"set_irq_in {PMIC} pins {pin} {int(level)}")

    def usb_pin(self, port, pin, level):
        self.command(f"set_irq_in /machine/usb{port} pins {pin} {int(level)}")

    def ur(self, reg, port=0):
        return self.get(PORTS[port] + reg)

    def uw(self, reg, value, port=0):
        self.put(PORTS[port] + reg, value)

    def gr(self, reg):
        return self.get(GCC + reg)

    def gw(self, reg, value):
        self.put(GCC + reg, value)

    def clock_hz(self, path, hz):
        period = self.monitor("qom-get", {"path": path, "property": "qtest-clock-period"})
        assert period == (PERIOD_UNIT // hz if hz else 0), (path, hz, period)

    def reject_qom(self, path, prop, value, diagnostic):
        try:
            self.monitor("qom-set", {"path": path, "property": prop, "value": value})
        except AssertionError as error:
            assert diagnostic in str(error), error
        else:
            raise AssertionError((prop, "invalid input accepted"))

    def memwrite(self, address, data):
        self.command(f"write {address:#x} {len(data)} 0x{bytes(data).hex()}")

    def memread(self, address, count):
        result = self.command(f"read {address:#x} {count}")[0]
        return bytes.fromhex(result.removeprefix("0x"))

    def enable_port(self, port=0):
        self.gw(0x8c010, 1)  # Shared reference gate held by the vendor wrapper.
        base = 0xf000 + port * 0x1000
        self.gw(base + 4, 0)
        self.step(3000)
        assert self.gr(base + 4) & 0x80000000
        for command, branch in ((base + 0x20, base + 0x10),
                                (base + 0x64, base + 0x54)):
            self.gw(command + 4, 0)  # Source XO, divide by one.
            self.gw(command, 3)
            self.step(1000)
            self.gw(branch, 1)
            assert not self.gr(branch) & 0x80000000
        self.clock_hz(f"/machine/usb{port}/core-clk", 19_200_000)
        self.clock_hz(f"/machine/usb{port}/aux-clk", 19_200_000)

    def phy(self, port=0, omit=None, wait=True):
        self.enable_port(port)
        if port == 0:
            for off, val in ((8, 1), (4, 0), (0, 1), (0x1c, 0)):
                self.put(SS[port] + off, val)
        power, reset, start, status = ((0x1c40, 0x1c00, 0x1c44, 0x1c14)
                                       if port == 0 else (0x840, 0x800, 0x844, 0x814))
        self.put(SS[port] + power, 1)
        for off, value in recipes()[port]:
            if off != omit:
                self.put(SS[port] + off, value)
        self.put(SS[port] + reset, 0)
        self.put(SS[port] + start, 3)
        assert self.get(SS[port] + status) & 0x40
        if wait:
            self.step(1000)
        return status

    def hs(self, port=0):
        self.put(HS[port] + 0x3c, 1)
        self.put(HS[port] + 0x50, 0)

    def ring(self, port=0, ring=0, size=64, address=None):
        address = RAM_EVENT + port * 0x1000 + ring * 0x100 if address is None else address
        self.uw(0xc400 + ring * 16, address & 0xffffffff, port)
        self.uw(0xc404 + ring * 16, address >> 32, port)
        self.uw(0xc408 + ring * 16, size, port)
        return address

    def device(self, port=0, attach=True):
        self.enable_port(port)
        self.hs(port)
        self.uw(GCTL, 2 << 12, port)
        self.ring(port)
        self.uw(DCFG, 0, port)
        self.uw(DEVTEN, 7 | (1 << 10), port)
        self.uw(DCTL, RUN, port)
        if attach:
            if port == 0:
                for pin in (0, 1, 2):
                    self.pin(pin, True)
            else:
                self.usb_pin(port, 0, True)
                self.usb_pin(port, 1, True)
            assert self.ur(0xc40c, port) == 4
            self.uw(0xc40c, 4, port)

    def epcmd(self, ep, cmd, p0=0, p1=0, p2=0, port=0, wait=True, status=0):
        reg = 0xc800 + ep * 16
        for off, value in ((0, p2), (4, p1), (8, p0)):
            self.uw(reg + off, value, port)
        self.uw(reg + 12, cmd | ACTIVE, port)
        assert self.ur(reg + 12, port) & ACTIVE
        if wait:
            self.step(999)
            assert self.ur(reg + 12, port) & ACTIVE
            self.step(1)
            value = self.ur(reg + 12, port)
            assert not value & ACTIVE and (value >> 12) & 15 == status, hex(value)
            return value

    def endpoint(self, ep, port=0, ring=0, maxpacket=64):
        self.epcmd(ep, 1, p0=(maxpacket << 3) | 4,
                   p1=ring | (7 << 8) | (ep << 25), port=port)
        self.epcmd(ep, 2, p0=1, port=port)
        self.uw(DALEPENA, self.ur(DALEPENA, port) | (1 << ep), port)

    def trb(self, ep, port=0, length=16, flags=1 | 2 | (1 << 4) | (1 << 11),
            buffer=None, address=None):
        address = RAM_TRB + port * 0x1000 + ep * 0x100 if address is None else address
        buffer = RAM_DATA + port * 0x1000 + ep * 0x100 if buffer is None else buffer
        self.memwrite(address, struct.pack("<IIII", buffer & 0xffffffff,
                                          buffer >> 32, length, flags))
        return address, buffer

    def start_ep(self, ep, address, port=0, status=0):
        return self.epcmd(ep, 6, p0=address >> 32, p1=address & 0xffffffff,
                          port=port, status=status)

    def host(self, ep, value, port=0):
        packet = f"{ep}:in:{value}" if isinstance(value, int) else f"{ep}:{value.hex()}"
        self.monitor("qom-set", {"path": f"/machine/usb{port}",
                                "property": "host-packet", "value": packet})
        return self.monitor("qom-get", {"path": f"/machine/usb{port}",
                                       "property": "host-packet"})

    def close(self):
        process = getattr(self, "process", None)
        if process is not None and process.poll() is None and getattr(self, "qmpfile", None):
            try:
                self.monitor("quit")
                process.wait(timeout=10)
            except (OSError, AssertionError, RuntimeError):
                pass
        super().close()


def complete_reference_apid_and_revid(r):
    for n, (ppid, mask) in enumerate(zip(PPIDS, IRQ_MASKS), 6):
        assert r.get(CORE + 0x900 + 4 * n) == (ppid << 8) | (bool(mask) << 24)
        assert r.get(CNFG + 0x700 + 4 * n) == 0
    for n in (4, 5, 21, 255, 511):
        assert r.get(CORE + 0x900 + n * 4) == 0
    for apid, subtype in enumerate((0x1e, 0x20, 0x1f, 0x24)):
        # Shared PR75 reference identity: SID0 3.0, others synthetic 1.0.
        expected = bytes((0, 0, 0, 3 if apid == 0 else 1, 0x51, subtype))
        assert r.transfer(apid, 0, 6) == expected
        assert r.transfer(apid, 8, 1) == b"\0"
        r.transfer(apid, 0, 1, b"\xff", expected=FAILURE)
    # smb5_parse_sdam scans all seven children, including non-SDAM children.
    for apid in range(CHGR, MISC + 1):
        assert r.rb(apid, 4) == 2
        r.wb(apid, 4, 0x2e, expected=FAILURE)


def strict_unknown_spans_do_not_mutate(r):
    for apid in (RTC, ALARM, CHGR, PD, ADC, PBS, 511):
        r.transfer(apid, 0xfd, 3, expected=FAILURE)
    r.wb(PD, 0x40, 0x5a)
    r.write_bytes(0x40, b"\xff\xff", PD, expected=FAILURE)
    assert r.rb(PD, 0x40) == 0x5a
    r.wb(CHGR, 0x42, 1)
    r.wb(CHGR, 6, 0, expected=FAILURE)
    assert r.rb(CHGR, 6) == 0


def program_rtc(r, seconds):
    r.wb(RTC, 0x46, 0)
    r.write_bytes(0x41, seconds.to_bytes(4, "little")[1:], RTC)
    r.wb(RTC, 0x40, seconds & 255)


def rtc_counter_enable_pause_and_programming(r):
    assert r.rb(RTC, 0x48, 4) == 0
    program_rtc(r, 0x12345678)
    r.step(2_000_000_000)
    assert r.rb(RTC, 0x48, 4) == 0x12345678
    r.wb(RTC, 0x46, 0x80)
    r.step(1_000_000_000)
    assert r.rb(RTC, 0x48, 4) == 0x12345679
    r.wb(RTC, 0x40, 0)  # Running counter ignores programming writes.
    assert r.rb(RTC, 0x48, 4) == 0x12345679
    r.wb(RTC, 0x46, 0)
    r.step(3_000_000_000)
    assert r.rb(RTC, 0x48, 4) == 0x12345679


def rtc_rollover_alarm_irq_and_clear(r):
    program_rtc(r, 0xfffffffe)
    r.configure_irq(irq_type=2, high=2, mask=2, apid=ALARM)
    r.wb(ALARM, 0x40, 1, 4)
    r.wb(ALARM, 0x46, 0x80)
    r.wb(RTC, 0x46, 0x80)
    r.step(2_999_999_999)
    r.irq_level(False)
    r.step(1)
    r.irq_level(True)
    assert r.rb(RTC, 0x48, 4) == 1
    assert r.rb(ALARM, 0x10) == 2
    r.ack(mask=2, apid=ALARM)
    r.irq_level(False)
    assert r.rb(ALARM, 0x10) == 2  # W1C latch alone is not the alarm source clear.
    r.wb(ALARM, 0x46, 0)
    r.wb(ALARM, 0x48, 1)
    assert r.rb(ALARM, 0x10) == r.rb(ALARM, 0x48) == 0


def rtc_level_irq_requires_source_clear(r):
    r.configure_irq(irq_type=0, high=2, mask=2, apid=ALARM)
    r.wb(ALARM, 0x40, 1, 4)
    r.wb(ALARM, 0x46, 0x80)
    r.wb(RTC, 0x46, 0x80)
    r.step(1_000_000_000)
    r.irq_level(True)
    r.ack(mask=2, apid=ALARM)
    r.irq_level(True)
    r.wb(ALARM, 0x46, 0)
    r.wb(ALARM, 0x48, 1)
    r.ack(mask=2, apid=ALARM)
    r.irq_level(False)


def adc_start(r, channel, apid=ADC):
    r.write_bytes(0x42, bytes((0x28, 0x80, channel, 0, 0x80, 0x80)), apid)


def adc_six_explicit_samples_and_exact_eoc(r):
    r.configure_irq(apid=ADC)
    for channel, value in SAMPLES.items():
        r.ack(apid=ADC)
        adc_start(r, channel)
        r.step(99_999)
        r.irq_level(False)
        r.step(1)
        r.irq_level(True)
        assert r.rb(ADC, 8) == 1
        assert r.rb(ADC, 0x50, 2) == value
        assert r.rb(ADC, 0x52, 2) == 0x8000


def adc_snapshot_missing_sample_and_disable(r):
    adc_start(r, 0x1e)
    r.wb(ADC, 0x44, 0x07)
    r.wb(ADC, 0x47, 0x80)  # Busy request cannot replace captured channel.
    r.step(100_000)
    assert r.rb(ADC, 0x50, 2) == SAMPLES[0x1e]
    adc_start(r, 0xee)
    r.step(100_000)
    assert r.rb(ADC, 0x50, 2) == 0x8000  # Driver's invalid DATA_CHECK value.
    adc_start(r, 0x07)
    r.wb(ADC, 0x46, 0)
    r.step(200_000)
    assert r.rb(ADC, 8) == r.rb(ADC, 0x47) == 0
    assert r.rb(ADC, 0x50, 2) == 0x8000


def adc_sids_and_calibration_control_are_independent(r):
    for apid in (ADC, ADCA, ADCL):
        adc_start(r, 0x1e, apid)
    r.step(100_000)
    assert [r.rb(apid, 0x50, 2) for apid in (ADC, ADCA, ADCL)] == [0x1101, 0x2201, 0x3301]
    r.wb(CAL, 0x44, 0x80)
    assert r.rb(CAL, 0x44) == 0x80
    r.transfer(CAL, 0x45, 1, expected=FAILURE)


def smb5_configuration_status_and_external_pins(r):
    assert r.rb(CHGR, 6) == 7
    r.wb(CHGR, 0x42, 1)
    assert r.rb(CHGR, 6) == 0  # Inhibited; no charge-current integration exists.
    r.wb(CHGR, 0x43, 1)
    assert r.rb(CHGR, 6) == 6
    r.configure_irq(irq_type=0x10, high=0x10, low=0x10, mask=0x10, apid=USBIN)
    r.pin(0, True)
    r.irq_level(True)
    assert r.rb(USBIN, 0x10) == 0x10
    assert r.rb(DCDC, 0xb) == 0x11
    r.wb(USBIN, 0x40, 1)
    assert r.rb(DCDC, 0xb) == 0x40
    for pin in (1, 2, 3):
        r.pin(pin, True)
    assert r.rb(TYPEC, 6) == 8 and r.rb(TYPEC, 0xb) == 0x2b
    r.wb(TYPEC, 0x44, 1)
    assert r.rb(TYPEC, 6) == 0 and r.rb(TYPEC, 0xb) == 0x20
    r.pin(4, True)
    assert r.rb(BATIF, 0x10) == 0


def typec_vbus_detect_follows_external_pin_independently_of_cc(r):
    # Linux v6.12.114 get_vbus reads TYPEC_MISC_STATUS[5], separately from CC.
    assert r.rb(TYPEC, 0xb) == 0
    r.configure_irq(irq_type=0x10, high=0x10, mask=0x10, apid=TYPEC)
    r.pin(0, True)
    assert r.rb(TYPEC, 0xb) == 0x20
    assert r.rb(USBIN, 0x10) == 0x10
    assert r.rb(TYPEC, 0x18) & 0x10
    r.irq_level(True)
    r.ack(mask=0x10, apid=TYPEC)
    r.pin(0, True)  # The same level is not a new VBUS-change event.
    r.irq_level(False)
    for pin in (1, 2, 3):
        r.pin(pin, True)
    assert r.rb(TYPEC, 0xb) == 0x2b
    r.pin(2, False)
    assert r.rb(TYPEC, 0xb) == 0x6b
    r.pin(1, False)
    assert r.rb(TYPEC, 0xb) == 0x20  # Detach does not remove an external VBUS.
    r.irq_level(False)
    r.pin(0, False)
    assert r.rb(TYPEC, 0xb) == 0
    assert r.rb(USBIN, 0x10) == 0
    assert r.rb(TYPEC, 0x18) & 0x10
    r.irq_level(True)
    r.ack(mask=0x10, apid=TYPEC)
    r.pin(1, True)
    assert r.rb(TYPEC, 0xb) == 0x4b  # CC/role/orientation cannot invent VBUS.
    r.irq_level(False)
    r.pin(0, True)
    assert r.rb(TYPEC, 0xb) == 0x6b
    r.ack(mask=0x10, apid=TYPEC)
    r.wb(TYPEC, 0x44, 1)
    assert r.rb(TYPEC, 0xb) == 0x20  # Disabling CC leaves the input observable.
    r.irq_level(False)
    r.wb(TYPEC, 0xb, 0, expected=FAILURE)
    assert r.rb(TYPEC, 0xb) == 0x20  # The status byte remains read-only.
    r.pin(0, False)
    assert r.rb(TYPEC, 0xb) == 0
    r.ack(mask=0x10, apid=TYPEC)
    r.irq_level(False)


def smb5_no_automatic_bc12_or_aicl_success(r):
    r.pin(0, True)
    r.wb(USBIN, 0x41, 1)
    r.step(100_000)
    assert r.rb(USBIN, 7, 2) == 0
    r.configure_irq(irq_type=4, high=4, mask=4, apid=MISC)
    r.wb(MISC, 0x44, 1)
    r.step(100_000)
    r.irq_level(True)
    assert r.rb(MISC, 0x18) == 4
    assert r.rb(DCDC, 6, 3) == 0


def smb5_watchdog_runs_on_virtual_time_and_cancels_without_vbus(r):
    r.configure_irq(irq_type=3, high=3, mask=3, apid=MISC)
    r.pin(0, True)
    r.wb(CHGR, 0x42, 1)
    r.wb(MISC, 0x53, 0x80)
    r.wb(MISC, 0x51, 0x42)
    r.step(62_499_999)
    r.irq_level(False)
    r.step(1)
    r.irq_level(True)
    assert r.rb(MISC, 0x18) & 1
    r.ack(mask=3, apid=MISC)
    r.pin(0, False)
    r.step(20_000_000_000)
    assert r.rb(CHGR, 0x42) == 1
    r.irq_level(False)


def pd_all_driver_irq_bits_are_configurable(r):
    r.configure_irq(irq_type=0x7f, high=0x7f, mask=0x7f, apid=PD)
    assert r.rb(PD, 0x11, 3) == 0x007f7f
    assert r.rb(PD, 0x15) == 0x7f
    assert r.get(CORE + 0x900 + PD * 4) == 0x1021700


def pd_enable(r):
    r.configure_irq(irq_type=0x7f, high=0x7f, mask=0x7f, apid=PD)
    r.wb(PD, 0x46, 1)
    r.wb(PD, 0x4c, 0x3f)
    r.wb(PD, 0x42, 1)
    r.write_bytes(0x60, b"\x12\x34", PD)


def pd_tx_timeout_and_explicit_goodcrc(r):
    pd_enable(r)
    r.wb(PD, 0x44, 1)
    r.step(99_999)
    r.irq_level(False)
    r.step(1)
    assert r.rb(PD, 0x18) == 0x10
    r.ack(mask=0x7f, apid=PD)
    r.pin(1, True)
    r.wb(PD, 0x44, 1)
    r.pin(6, True)
    r.step(100_000)
    assert r.rb(PD, 0x18) == 4
    assert not r.rb(PD, 0x44) & 3


def pd_rx_ownership_filter_and_tx_collision(r):
    pd_enable(r)
    r.wb(PD, 0x4c, 1)
    r.reject_qom(PMIC, "rx-packet", "1:1234", "filtered")
    r.wb(PD, 0x44, 1)
    r.monitor("qom-set", {"path": PMIC, "property": "rx-packet", "value": "0:12345678"})
    assert r.rb(PD, 0x48) == 3 and r.rb(PD, 0x4b) == 1
    assert r.read_bytes(0x80, 4, PD) == b"\x12\x34\x56\x78"
    assert r.rb(PD, 0x18) == 0x28
    r.reject_qom(PMIC, "rx-packet", "0:abcd", "owned by software")
    assert r.rb(PD, 0x18) == 0x68
    r.step(200_000)
    assert not r.rb(PD, 0x18) & 0x10
    r.wb(PD, 0x4b, 0)
    assert r.rb(PD, 0x4b) == 0
    r.monitor("qom-set", {"path": PMIC, "property": "rx-packet", "value": "0:abcd"})
    assert r.read_bytes(0x80, 2, PD) == b"\xab\xcd"


def pd_signal_hard_reset_and_disable_cancel(r):
    pd_enable(r)
    r.pin(1, True)
    r.wb(PD, 0x44, 2)
    r.step(100_000)
    assert r.rb(PD, 0x18) == 1
    r.ack(mask=0x7f, apid=PD)
    r.pin(7, True)
    assert r.rb(PD, 0x18) == 2
    r.ack(mask=0x7f, apid=PD)
    r.wb(PD, 0x44, 1)
    r.wb(PD, 0x46, 0)
    r.step(200_000)
    assert r.rb(PD, 0x18) == 0x20
    r.ack(mask=0x7f, apid=PD)
    r.wb(PD, 0x44, 1)  # Disabled PHY cannot create a pending transfer.
    assert r.rb(PD, 0x18) == 0x20


def pbs_pulse_skip_is_an_explicit_digital_input(r):
    r.configure_irq(irq_type=0x10, high=0x10, mask=0x10, apid=PBS)
    assert r.rb(PBS, 0x10) == 0
    r.command(f"set_irq_in {PMIC} pulse-skip 0 1")
    assert r.rb(PBS, 0x10) == 0x10
    r.irq_level(True)
    r.command(f"set_irq_in {PMIC} pulse-skip 0 0")
    r.ack(mask=0x10, apid=PBS)
    r.irq_level(False)



def pmic_reset_cancels_requests_and_preserves_external_pins(r):
    pd_enable(r)
    for pin in (0, 1, 2):
        r.pin(pin, True)
    r.wb(PD, 0x44, 1)
    adc_start(r, 0x1e)
    r.wb(RTC, 0x46, 0x80)
    r.monitor("system_reset")
    r.wait_for(lambda: r.get(r.bank(PD, False) + 8) == 0 and
               r.get(r.bank(PD, False) + ACC) == 0, "parent and child reset")
    r.step(200_000)
    assert r.rb(PD, 0x46) == r.rb(PD, 0x44) == r.rb(PD, 0x18) == 0
    assert r.rb(ADC, 8) == r.rb(ADC, 0x47) == 0
    assert r.rb(ADC, 0x50, 2) == 0x8000
    assert r.rb(CHGR, 4) == 2 and r.rb(CHGR, 6) == 7
    assert r.rb(USBIN, 0x10) == 0x10
    assert r.rb(TYPEC, 0xb) == 0x29
    assert r.rb(RTC, 0x46) == r.rb(RTC, 0x48, 4) == 0
    r.irq_level(False)
    r.pin(0, False)
    r.wb(TYPEC, 0x44, 1)
    assert r.rb(TYPEC, 0x44) == 1 and r.rb(TYPEC, 0xb) == 0
    r.monitor("system_reset")
    r.wait_for(lambda: r.get(r.bank(TYPEC, False) + 8) == 0 and
               r.get(r.bank(TYPEC, False) + ACC) == 0 and
               r.rb(TYPEC, 0x44) == 0, "deasserted VBUS reset")
    assert r.rb(TYPEC, 0xb) == 9
    assert r.rb(USBIN, 0x10) == 0
    r.irq_level(False)


def bc12_result_requires_the_selected_fixture_and_vbus(r):
    r.configure_irq(irq_type=0x40, high=0x40, mask=0x40, apid=USBIN)
    r.pin(0, True)
    r.wb(USBIN, 0x41, 1)
    r.step(99_999)
    r.irq_level(False)
    r.step(1)
    r.irq_level(True)
    assert r.rb(USBIN, 7, 2) == 0x101
    r.pin(0, False)
    assert r.rb(USBIN, 7, 2) == 0
    r.ack(mask=0x40, apid=USBIN)
    r.wb(USBIN, 0x41, 1)
    r.step(100_000)
    assert r.rb(USBIN, 7, 2) == 0
    r.irq_level(False)


def boot_loader_limits_are_the_named_ones_and_survive_reset(r):
    for _ in range(2):
        assert (r.rb(CHGR, 0x61), r.rb(CHGR, 0x70)) == (0x3c, 0x50)
        r.wb(CHGR, 0x61, 0x10)
        assert r.rb(CHGR, 0x61) == 0x10
        r.monitor("system_reset")
        r.wait_for(lambda: r.rb(CHGR, 0x61) == 0x3c, "reset limits")


def packet_inputs_require_explicit_test_profiles(r):
    r.reject_qom(PMIC, "rx-packet", "0:1234", "requires test-pins=on")
    r.reject_qom("/machine/usb0", "host-packet", "2:1234",
                 "requires test-host=on")


def dual_controller_capabilities_and_sparse_windows(r):
    for port in (0, 1):
        assert r.ur(0xc120, port) == 0x5533300a
        assert (r.ur(0xc144, port) >> 15) & 0x3f == 4
        assert (r.ur(0xc14c, port) >> 12) & 0x3f == 32
        assert r.ur(DSTS, port) & (1 << 22)
        r.clock_hz(f"/machine/usb{port}/pipe", 0)
        r.uw(0xc120, 0, port)
        r.uw(0xca00, 0x1234, port)  # Physical endpoint 32 does not exist.
        assert r.ur(0xc120, port) == 0x5533300a
    # Complete vendor TX diagnostic/tuning class, including both combo lanes.
    # Successful readback does not generate a calibration, clock, or cable.
    for port, offsets in enumerate(TX_TUNING):
        peer = 1 - port
        peer_before = [r.get(SS[peer] + off) for off in TX_TUNING[peer]]
        log_start = r.log_path.stat().st_size
        for i, offset in enumerate(offsets):
            assert r.get(SS[port] + offset) == 0
            for value in (0x30, 0, 1 + i, 0x3f):
                r.put(SS[port] + offset, value)
                assert r.get(SS[port] + offset) == value
        assert r.log_path.read_bytes()[log_start:] == b""
        status = 0x1c14 if port == 0 else 0x814
        r.step(2000)
        assert r.get(SS[port] + status) == 0x40
        r.clock_hz(f"/machine/usb{port}/pipe", 0)
        assert r.ur(DSTS, port) & (1 << 22)
        for offset in offsets:
            for invalid in (0x40, 0x100):
                log_start = r.log_path.stat().st_size
                r.put(SS[port] + offset, invalid)
                assert r.get(SS[port] + offset) == 0x3f
                diagnostic = (f"qcom-sm8250-usb: port{port} unsupported write "
                              f"region2 +0x{offset:x} size4\n").encode()
                assert r.log_path.read_bytes()[log_start:] == diagnostic
        r.command(f"set_irq_in /machine/usb{port} reset 2 1")
        assert all(r.get(SS[port] + off) == 0 for off in offsets)
        r.command(f"set_irq_in /machine/usb{port} reset 2 0")
        assert [r.get(SS[peer] + off) for off in TX_TUNING[peer]] == peer_before
    r.put(HS[0] + 0x50, 0x100)
    assert r.get(HS[0] + 0x50) == 2
    r.get(SS[0] + 0x1ffc)
    r.get(SS[1] + 0xffc)
    assert "unsupported" in r.log_path.read_text()


def controller_power_and_core_reset_gate_dma(r):
    r.device()
    assert not r.ur(DSTS) & (1 << 22)
    r.gw(0xf010, 0)
    r.clock_hz("/machine/usb0/core-clk", 0)
    assert r.ur(DSTS) & (1 << 22)
    r.gw(0xf010, 1)
    assert not r.ur(DSTS) & (1 << 22)
    r.command("set_irq_in /machine/usb0 reset 0 1")
    assert r.ur(DSTS) & (1 << 22)
    r.command("set_irq_in /machine/usb0 reset 0 0")
    r.uw(DCTL, RUN)
    assert not r.ur(DSTS) & (1 << 22)
    r.gw(0xf004, 1)
    r.step(3000)
    assert r.ur(DSTS) & (1 << 22)


def primary_phy_requires_recipe_and_real_clock(r):
    missing = next(off for off, value in recipes()[0] if 0x1000 <= off < 0x1200)
    status = r.phy(0, omit=missing)
    assert r.get(SS[0] + status) & 0x40
    r.clock_hz("/machine/usb0/pipe", 0)
    value = dict(recipes()[0])[missing]
    r.put(SS[0] + missing, value)
    r.step(999)
    assert r.get(SS[0] + status) & 0x40
    r.step(1)
    assert r.get(SS[0] + status) == 0
    r.clock_hz("/machine/usb0/pipe", 125_000_000)
    r.gw(0xf05c, 1)
    r.clock_hz("/machine/gcc/gcc_usb3_prim_phy_pipe_clk", 125_000_000)
    r.gw(0xf054, 0)
    assert r.get(SS[0] + status) & 0x40
    r.clock_hz("/machine/usb0/pipe", 0)
    assert r.gr(0xf05c) & 0x80000000


def secondary_phy_independent_and_reset_cancels_pending(r):
    primary = r.phy(0)
    assert r.get(SS[0] + primary) == 0
    secondary = r.phy(1, wait=False)
    r.step(400)
    r.command("set_irq_in /machine/usb1 reset 2 1")
    r.step(2000)
    assert r.get(SS[1] + secondary) & 0x40
    assert r.get(SS[0] + primary) == 0
    r.command("set_irq_in /machine/usb1 reset 2 0")
    r.step(1000)
    r.clock_hz("/machine/usb1/pipe", 0)  # Reset discarded the programmed recipe.
    r.phy(1)
    r.clock_hz("/machine/usb1/pipe", 125_000_000)
    r.gw(0x8c010, 0)
    for port in (0, 1):
        r.clock_hz(f"/machine/usb{port}/ref-clk", 0)
        r.clock_hz(f"/machine/usb{port}/pipe", 0)
    r.gw(0x8c010, 1)
    r.step(999)
    r.clock_hz("/machine/usb0/pipe", 0)
    r.step(1)
    for port in (0, 1):
        r.clock_hz(f"/machine/usb{port}/pipe", 125_000_000)
    r.put(SS[1] + 0x840, 0)
    r.clock_hz("/machine/usb1/pipe", 0)
    r.clock_hz("/machine/usb0/pipe", 125_000_000)


def secondary_tx_tuning_is_stored_and_does_not_signal_lock(r):
    # Actual production msm_ssphy_qmp_init unconditionally reads these three
    # words before starting PCS. Optional software tuning uses only bits 5:0.
    tuning = ((0x214, 0x3f), (0x308, 0x15), (0x20c, 0x2a))
    before = r.log_path.read_text().count("unsupported")
    for offset, value in tuning:
        assert r.get(SS[1] + offset) == 0  # Explicit reference reset policy.
        r.put(SS[1] + offset, value)
        assert r.get(SS[1] + offset) == value
    assert r.log_path.read_text().count("unsupported") == before
    assert r.get(SS[1] + 0x814) == 0x40
    r.step(10000)
    r.clock_hz("/machine/usb1/pipe", 0)
    for offset, value in tuning:
        for invalid in (0x40, 0x80, 0x100, 0xffffffff):
            count = r.log_path.read_text().count("unsupported")
            r.put(SS[1] + offset, invalid)
            assert r.get(SS[1] + offset) == value
            assert r.log_path.read_text().count("unsupported") == count + 1
    # The normal recipe still qualifies the PLL; tuning is not a substitute.
    status = r.phy(1)
    assert r.get(SS[1] + status) == 0
    for offset, value in tuning:
        r.put(SS[1] + offset, value)
        assert r.get(SS[1] + offset) == value
    r.clock_hz("/machine/usb1/pipe", 125_000_000)
    r.gw(0x10054, 0)
    assert r.get(SS[1] + status) == 0x40
    r.clock_hz("/machine/usb1/pipe", 0)
    r.command("set_irq_in /machine/usb1 reset 2 1")
    r.command("set_irq_in /machine/usb1 reset 2 0")
    for offset, _ in tuning:
        assert r.get(SS[1] + offset) == 0
    r.gw(0x10054, 1)
    r.step(10000)
    r.clock_hz("/machine/usb1/pipe", 0)


def primary_tx_lanes_store_tuning_without_fabricating_lock(r):
    # Production msm_ssphy_qmp_init reads both combo TX lanes. In particular,
    # the first observed native failure is a load from TXA_PRE_EMPH (0x1308).
    before = r.log_path.read_text().count("unsupported")
    for offset, value in PRIMARY_TX_TUNING:
        assert r.get(SS[0] + offset) == 0  # Declared reference reset policy.
        r.put(SS[0] + offset, value)
        assert r.get(SS[0] + offset) == value
    assert r.log_path.read_text().count("unsupported") == before
    assert r.get(SS[0] + 0x1c14) == 0x40
    r.step(10000)
    r.clock_hz("/machine/usb0/pipe", 0)
    for offset, value in PRIMARY_TX_TUNING:
        for invalid in (0x40, 0x80, 0x100, 0xffffffff):
            count = r.log_path.read_text().count("unsupported")
            r.put(SS[0] + offset, invalid)
            assert r.get(SS[0] + offset) == value
            assert r.log_path.read_text().count("unsupported") == count + 1
    for offset in (0x130c, 0x170c):
        count = r.log_path.read_text().count("unsupported")
        r.get(SS[0] + offset)
        r.put(SS[0] + offset, 1)
        assert r.log_path.read_text().count("unsupported") == count + 2
    status = r.phy(0)
    assert r.get(SS[0] + status) == 0
    for offset, value in PRIMARY_TX_TUNING:
        assert r.get(SS[0] + offset) == value
    r.clock_hz("/machine/usb0/pipe", 125_000_000)
    r.gw(0xf054, 0)
    assert r.get(SS[0] + status) == 0x40
    r.clock_hz("/machine/usb0/pipe", 0)
    for offset, value in PRIMARY_TX_TUNING:
        assert r.get(SS[0] + offset) == value
    r.command("set_irq_in /machine/usb0 reset 2 1")
    r.command("set_irq_in /machine/usb0 reset 2 0")
    for offset, _ in PRIMARY_TX_TUNING:
        assert r.get(SS[0] + offset) == 0
    r.gw(0xf054, 1)
    r.step(10000)
    r.clock_hz("/machine/usb0/pipe", 0)


def ss_link_debug_requires_phy_clock_and_explicit_peer(r):
    for port in (0, 1):
        assert r.ur(0xc164, port) == 4 << 22  # SS.Disabled, not fabricated U0.
        for value in (0, 0xffffffff):
            before = r.log_path.read_text().count("unsupported")
            r.uw(0xc164, value, port)
            assert r.ur(0xc164, port) == 4 << 22
            assert r.log_path.read_text().count("unsupported") == before + 1
    r.phy(1)
    assert r.ur(0xc164, 1) == 5 << 22  # Rx.Detect without external peer.
    r.device(1, attach=False)
    r.uw(DCFG, 4, 1)
    assert r.ur(0xc164, 1) == 5 << 22 and r.ur(0xc40c, 1) == 0
    r.usb_pin(1, 0, True)
    r.usb_pin(1, 1, True)
    assert r.ur(0xc164, 1) == 0  # Explicit SS reference connection.
    assert r.ur(0xc40c, 1) == 4
    r.gw(0x10054, 0)
    assert r.ur(0xc164, 1) == 4 << 22
    r.usb_pin(1, 1, False)
    r.gw(0x10054, 1)
    assert r.ur(0xc164, 1) == 4 << 22
    r.step(1000)
    assert r.ur(0xc164, 1) == 5 << 22
    r.command("set_irq_in /machine/usb1 reset 2 1")
    assert r.ur(0xc164, 1) == 4 << 22
    r.command("set_irq_in /machine/usb1 reset 2 0")
    r.step(10000)
    assert r.ur(0xc164, 1) == 4 << 22


def dwc3_reset_generic_and_endpoint_commands_are_finite(r):
    r.device()
    r.uw(DCTL, RUN | (1 << 30))
    r.step(999)
    assert r.ur(DCTL) & (1 << 30)
    r.step(1)
    assert r.ur(DCTL) == 0
    r.uw(DGCMDPAR, 0)
    r.uw(DGCMD, ACTIVE | 0xff)
    r.step(999)
    assert r.ur(DGCMD) & ACTIVE
    r.step(1)
    assert r.ur(DGCMD) & 0xf000 == 0x1000
    r.epcmd(2, 6, p1=RAM_TRB, status=1)
    r.epcmd(2, 1, p0=0, status=1)
    r.epcmd(2, 2, p0=2, status=1)
    r.endpoint(2)
    address, _ = r.trb(2, flags=(1 << 4) | 2)  # No HWO.
    r.start_ep(2, address, status=1)


def dwc3_real_out_and_in_buffers_and_event_dma(r):
    r.device()
    r.endpoint(2)
    address, buffer = r.trb(2, length=16)
    assert (r.start_ep(2, address) >> 16) & 0x7f == 3
    r.host(2, b"USB!")
    assert r.memread(buffer, 4) == b"USB!"
    words = struct.unpack("<IIII", r.memread(address, 16))
    assert words[2] == 12 and not words[3] & 1
    assert r.ur(0xc40c) == 4
    event = r.get(RAM_EVENT + 4)  # Connect-done consumed the first ring word.
    assert (event >> 6) & 15 == 1 and (event >> 1) & 31 == 2
    r.irq_level(True)
    r.uw(0xc40c, 4)
    r.irq_level(False)
    r.endpoint(3)
    address, buffer = r.trb(3, length=4)
    r.memwrite(buffer, b"IN!!")
    r.start_ep(3, address)
    assert r.host(3, 4) == b"IN!!".hex()
    assert struct.unpack("<IIII", r.memread(address, 16))[2:] == (0, (2 | (1 << 4) | (1 << 11)))
    r.uw(0xc40c, 4)
    # Endpoint event enables are separate from buffer ownership/completion.
    r.epcmd(4, 1, p0=(64 << 3) | 4, p1=0)
    r.epcmd(4, 2, p0=1)
    r.uw(DALEPENA, r.ur(DALEPENA) | (1 << 4))
    address, buffer = r.trb(4, length=4)
    r.start_ep(4, address)
    r.host(4, b"mask")
    assert r.memread(buffer, 4) == b"mask" and r.ur(0xc40c) == 0
    r.irq_level(False)


def dwc3_ring_wrap_mask_and_ack_bounds(r):
    r.device(attach=False)
    r.ring(size=16)
    for n in range(6):
        r.uw(DEVTEN, 1 << 10)
        r.uw(DGCMD, ACTIVE | IOC | 1)
        r.step(1000)
        assert r.ur(0xc40c) == 4
        assert r.get(RAM_EVENT + (n % 4) * 4) & 0xffff == 0xa01
        r.uw(0xc408, 0x80000010)
        r.irq_level(False)
        r.uw(0xc40c, 8)
        assert r.ur(0xc40c) == 4
        r.uw(0xc408, 16)
        r.irq_level(True)
        r.uw(0xc40c, 4)
        r.irq_level(False)


def dwc3_stall_chain_and_link_trb_ownership(r):
    r.device()
    r.endpoint(2)
    a, buf = r.trb(2, length=4, flags=1 | 4 | (1 << 4) | (1 << 11))
    r.trb(2, length=4, address=a + 16, buffer=buf + 4)
    r.start_ep(2, a)
    r.epcmd(2, 4)
    r.reject_qom("/machine/usb0", "host-packet", "2:61626364", "cannot accept")
    r.epcmd(2, 5)
    r.host(2, b"abcd")
    r.host(2, b"efgh")
    assert r.memread(buf, 8) == b"abcdefgh"
    assert r.ur(0xc40c) == 8
    # A LINK TRB follows another owned TRB in guest RAM, bounded to 32 links.
    a2, b2 = r.trb(2, length=4, address=a + 0x40, buffer=buf + 0x40)
    r.memwrite(a, struct.pack("<IIII", a2, 0, 0, 1 | (8 << 4)))
    r.start_ep(2, a)
    r.host(2, b"link")
    assert r.memread(b2, 4) == b"link"


def dwc3_dma_fault_preserves_owned_trb_and_unrelated_ram(r):
    r.device()
    r.endpoint(2)
    address, _ = r.trb(2, length=8, buffer=0xfffffffffffffff8)
    r.start_ep(2, address)
    before = r.memread(address, 16)
    r.reject_qom("/machine/usb0", "host-packet", "2:0102030405060708", "DMA failed")
    assert r.memread(address, 16) == before
    assert r.ur(GSTS) & (1 << 4)
    assert r.ur(0xc130) == 0xfffffff8 and r.ur(0xc134) == 0xffffffff
    r.uw(GSTS, 1 << 4)
    assert not r.ur(GSTS) & (1 << 4)
    r.put(WITNESS, 0x55425331)
    r.ring(address=0xfffffffffffffff8, size=16)
    r.uw(DGCMD, ACTIVE | IOC | 1)
    r.step(1000)
    assert r.ur(0xc40c) == 0
    assert r.get(WITNESS) == 0x55425331


def dual_ports_use_distinct_real_smmu_streams(r):
    for port in (0, 1):
        r.device(port)
        r.endpoint(2, port)
        address, _ = r.trb(2, port, length=4)
        r.start_ep(2, address, port)
    # Match only primary SID0 and fault it; secondary SID0x20 remains bypassed.
    r.put(SMMU + 0x800, 0x80000000)
    r.put(SMMU + 0xc00, 2 << 16)
    r.put(SMMU, 1 << 8)
    r.reject_qom("/machine/usb0", "host-packet", "2:deadbeef", "TRB")
    r.host(2, b"SID2", 1)
    assert r.memread(RAM_DATA + 0x1000 + 0x200, 4) == b"SID2"
    assert r.ur(GSTS, 0) & (1 << 4)
    assert not r.ur(GSTS, 1) & (1 << 4)


def qscratch_power_event_mask_and_w1c(r):
    r.device(attach=False)
    r.uw(0xf885c, 0x30)
    r.uw(0xc200, r.ur(0xc200) | (1 << 6))
    assert r.ur(0xf8858) & 0x10
    r.get(CORE)
    assert r.irq.get(1, False)
    r.uw(0xf8858, 0x10)
    r.get(CORE)
    assert not r.irq.get(1, False)
    r.uw(0xc200, r.ur(0xc200) & ~(1 << 6))
    assert r.ur(0xf8858) & 0x20


def xhci_host_uses_existing_command_and_event_dma_engine(r):
    r.enable_port()
    r.uw(GCTL, 1 << 12)
    assert r.get(PORTS[0]) & 255 == 0x40
    r.put(PORTS[0] + 0x40, 2)
    assert not r.get(PORTS[0] + 0x40) & 2
    command, event, table = 0x80050000, 0x80051000, 0x80052000
    r.memwrite(command, struct.pack("<IIII", 0, 0, 0, (23 << 10) | 1))
    r.memwrite(command + 16, bytes(16))
    r.memwrite(table, struct.pack("<QII", event, 16, 0))
    r.put(PORTS[0] + 0x58, command | 1, 8)
    r.put(PORTS[0] + 0x1028, 1)
    r.put(PORTS[0] + 0x1030, table, 8)
    r.put(PORTS[0] + 0x1038, event, 8)
    r.put(PORTS[0] + 0x1020, 2)
    r.put(PORTS[0] + 0x40, 1 | 4)
    r.put(PORTS[0] + 0x2000, 0)
    r.step(1000)
    result = struct.unpack("<IIII", r.memread(event, 16))
    assert result[0] == command and result[2] >> 24 == 1, result
    assert (result[3] >> 10) & 0x3f == 33, result
    r.irq_level(True)
    # A pending xHCI microframe-wrap timer must not DMA after the clock stops.
    r.memwrite(event, bytes(256))
    r.put(PORTS[0] + 0x40, 1 | 4 | (1 << 10))
    r.gw(0xf010, 0)
    r.step(2_048_000_001)
    assert r.memread(event, 256) == bytes(256)
    r.gw(0xf010, 1)
    assert r.get(PORTS[0] + 0x44) & (1 << 12)  # xHCI Host Controller Error.
    assert r.ur(GSTS) & (1 << 4)
    # The reused host engine reaches the same real SMMU through its DMA gate.
    r.put(PORTS[0] + 0x40, 2)
    r.memwrite(event, bytes(16))
    r.put(SMMU, (1 << 8) | (1 << 10))
    r.put(PORTS[0] + 0x58, command | 1, 8)
    r.put(PORTS[0] + 0x1028, 1)
    r.put(PORTS[0] + 0x1030, table, 8)
    r.put(PORTS[0] + 0x1038, event, 8)
    r.put(PORTS[0] + 0x1020, 2)
    r.put(PORTS[0] + 0x40, 1 | 4)
    r.put(PORTS[0] + 0x2000, 0)
    r.step(1000)
    assert r.memread(event, 16) == bytes(16)
    assert r.get(PORTS[0] + 0x44) & (1 << 12)


PMIC_TESTS = (
    complete_reference_apid_and_revid, strict_unknown_spans_do_not_mutate,
    rtc_counter_enable_pause_and_programming, rtc_rollover_alarm_irq_and_clear,
    rtc_level_irq_requires_source_clear, adc_six_explicit_samples_and_exact_eoc,
    adc_snapshot_missing_sample_and_disable, adc_sids_and_calibration_control_are_independent,
    smb5_configuration_status_and_external_pins,
    typec_vbus_detect_follows_external_pin_independently_of_cc,
    smb5_no_automatic_bc12_or_aicl_success,
    smb5_watchdog_runs_on_virtual_time_and_cancels_without_vbus,
    pd_all_driver_irq_bits_are_configurable, pd_tx_timeout_and_explicit_goodcrc,
    pd_rx_ownership_filter_and_tx_collision, pd_signal_hard_reset_and_disable_cancel,
    pbs_pulse_skip_is_an_explicit_digital_input,
    pmic_reset_cancels_requests_and_preserves_external_pins,
    bc12_result_requires_the_selected_fixture_and_vbus,
    boot_loader_limits_are_the_named_ones_and_survive_reset,
    packet_inputs_require_explicit_test_profiles,
)
USB_TESTS = (
    dual_controller_capabilities_and_sparse_windows, controller_power_and_core_reset_gate_dma,
    primary_phy_requires_recipe_and_real_clock, secondary_phy_independent_and_reset_cancels_pending,
    secondary_tx_tuning_is_stored_and_does_not_signal_lock,
    primary_tx_lanes_store_tuning_without_fabricating_lock,
    ss_link_debug_requires_phy_clock_and_explicit_peer,
    dwc3_reset_generic_and_endpoint_commands_are_finite,
    dwc3_real_out_and_in_buffers_and_event_dma, dwc3_ring_wrap_mask_and_ack_bounds,
    dwc3_stall_chain_and_link_trb_ownership, dwc3_dma_fault_preserves_owned_trb_and_unrelated_ram,
    dual_ports_use_distinct_real_smmu_streams, qscratch_power_event_mask_and_w1c,
    xhci_host_uses_existing_command_and_event_dma_engine,
)


def actual_section(raw, suffix, instance=0):
    name = suffix.encode()
    found = []
    start = 0
    while True:
        pos = raw.find(name, start)
        if pos < 0:
            break
        end = pos + len(name)
        for length in range(len(name), 256):
            begin = end - length
            if begin < 6 or end + 8 > len(raw):
                continue
            full = raw[begin:end]
            if (raw[begin - 1] == length and raw[begin - 6] in (1, 4) and
                    (full == name or full.endswith(b"/" + name)) and
                    all(32 <= b < 127 for b in full) and
                    struct.unpack_from(">II", raw, end) == (instance, 1)):
                found.append((full.decode(), end + 8))
        start = end
    assert len(found) == 1, (suffix, instance, found)
    return {"name": found[0][0], "offset": found[0][1]}


def migration_checks(args, directory, checks):
    rigs = []

    def new(name, incoming=False, options=None):
        a = copy.copy(options or args)
        a.qom_path = "/machine/usb0" if "usb-reference=on" in a.machine else "/machine/spmi"
        rig = USBRig(a, directory / name, incoming=incoming)
        rigs.append(rig)
        return rig

    def passed(name, **details):
        item = {"name": name, "passed": True, **details}
        checks.append(item)
        print(json.dumps(item), flush=True)

    def reject(name, path, options=None, diagnostic="error while loading state"):
        target = new(name, incoming=True, options=options)
        try:
            target.monitor("migrate-incoming", file_channels(path))
        except (OSError, RuntimeError, AssertionError):
            pass
        code = target.process.wait(timeout=20)
        log = target.log_path.read_text(errors="replace")
        assert code == 1 and diagnostic in log, (code, diagnostic, log[-6000:])
        passed(name, destination_exit=code)

    try:
        source = new("s")
        source.device()
        for offset, value in ((0x214, 0x3f), (0x308, 0x15), (0x20c, 0x2a)):
            source.put(SS[1] + offset, value)
        source.phy(0, wait=False)
        for offset, value in PRIMARY_TX_TUNING:
            source.put(SS[0] + offset, value)
        # Keep PHY pending while commands below complete: finish its first transition,
        # then remove/reapply power immediately before the snapshot.
        source.step(1000)
        pd_enable(source)
        source.pin(1, True)
        source.wb(PD, 0x44, 1)
        source.pin(6, True)
        adc_start(source, 0x1e)
        source.wb(RTC, 0x46, 0x80)
        source.put(SS[0] + 0x1c40, 0)
        source.put(SS[0] + 0x1c40, 1)
        source.epcmd(2, 1, p0=(64 << 3) | 4, p1=7 << 8, wait=False)
        now = source.step(400)
        source.put(WITNESS, 0x5553424d)
        source.monitor("stop")
        image = directory / "usb.migration"
        source.monitor("migrate", file_channels(image))
        assert wait_migration(source)["status"] == "completed"
        raw = image.read_bytes()
        sections = {key: actual_section(raw, name, n) for key, name, n in (
            ("pmic", "qcom-pm8150-usb", 0), ("usb0", "qcom-sm8250-usb", 0),
            ("usb1", "qcom-sm8250-usb", 1))}
        target = new("d", incoming=True)
        target.command(f"clock_set {now}")
        target.monitor("migrate-incoming", file_channels(image))
        assert wait_migration(target)["status"] == "completed"
        assert not target.monitor("query-status")["running"]
        assert target.get(WITNESS) == 0x5553424d
        for offset, value in PRIMARY_TX_TUNING:
            assert target.get(SS[0] + offset) == value
        for offset, value in ((0x214, 0x3f), (0x308, 0x15), (0x20c, 0x2a)):
            assert target.get(SS[1] + offset) == value
        assert target.ur(0xc82c) & ACTIVE
        assert target.get(SS[0] + 0x1c14) & 0x40
        target.monitor("cont")
        target.step(599)
        assert target.ur(0xc82c) & ACTIVE
        assert target.get(SS[0] + 0x1c14) & 0x40
        target.step(1)
        assert not target.ur(0xc82c) & ACTIVE
        target.clock_hz("/machine/usb0/pipe", 125_000_000)
        target.step(100_000)
        assert target.rb(ADC, 0x50, 2) == SAMPLES[0x1e]
        assert target.rb(PD, 0x18) & 4
        target.step(1_000_000_000)
        assert target.rb(RTC, 0x48, 4) == 1
        assert target.rb(TYPEC, 0xb) == 0x29
        assert target.rb(USBIN, 0x10) == 0x10
        passed("pending_pmic_phy_endpoint_and_ram_roundtrip", sections=sections)

        pmic = sections["pmic"]["offset"]
        regs = 25 + 3 * 256 * 2
        command = regs + 15 * 256 + 15 * 6 + 76 + 6
        assert raw[pmic + command] == 1
        assert raw[pmic + command + 1] == 2
        assert raw[pmic + regs + 9 * 256 + 0x46] == 1
        # Derive a compatibility fixture from this new binary's V1 stream:
        # old V1 senders kept pin0 but omitted MISC_STATUS bit5. No field moves.
        misc_offset = pmic + regs + 7 * 256 + 0xb
        pins_offset = pmic + command + 2 + 30
        assert raw[pins_offset] & 1
        assert raw[misc_offset] == 0x29
        legacy_raw = bytearray(raw)
        legacy_raw[misc_offset] &= ~0x20
        assert legacy_raw[:misc_offset] == raw[:misc_offset]
        assert legacy_raw[misc_offset + 1:] == raw[misc_offset + 1:]
        legacy_path = directory / "typec-vbus-derived-v1.migration"
        legacy_path.write_bytes(legacy_raw)
        legacy = new("typec-vbus-derived-v1", incoming=True)
        legacy.command(f"clock_set {now}")
        legacy.monitor("migrate-incoming", file_channels(legacy_path))
        assert wait_migration(legacy)["status"] == "completed"
        assert not legacy.monitor("query-status")["running"]
        assert legacy.rb(TYPEC, 0xb) == 0x29
        assert legacy.rb(USBIN, 0x10) == 0x10
        typec_irq = pmic + regs + 15 * 256 + 7 * 6
        assert legacy.rb(TYPEC, 0x10) == raw[typec_irq]
        assert legacy.rb(TYPEC, 0x15) == raw[typec_irq + 4]
        assert legacy.rb(TYPEC, 0x18) == raw[typec_irq + 5]
        legacy.pin(0, False)
        assert legacy.rb(TYPEC, 0xb) == 9
        assert legacy.rb(USBIN, 0x10) == 0
        assert image.read_bytes() == raw
        passed("typec_vbus_derived_v1_state_roundtrip",
               derived_legacy_fixture=True, changed_byte_offset=misc_offset,
               source_migration_sha256=hashlib.sha256(raw).hexdigest(),
               derived_migration_sha256=sha(legacy_path))

        mutations = (
            ("pd_command_without_tx_mode_is_rejected", pmic + command, b"\x04"),
            ("pd_disabled_while_pending_is_rejected", pmic + regs + 9 * 256 + 0x46, b"\0"),
            ("pd_zero_length_pending_is_rejected", pmic + command + 1, b"\0"),
        )
        for name, offset, value in mutations:
            changed = bytearray(raw)
            changed[offset:offset + len(value)] = value
            path = directory / (name + ".mig")
            path.write_bytes(changed)
            reject(name, path)

        usb = sections["usb0"]["offset"]
        ss_base = usb + 24 + 0xd00 + 0x110
        pll = next(off for off, value in recipes()[0] if 0x1000 <= off < 0x1200)
        for name, val in (("phy_wide_byte_migration_is_rejected", 256),
                          ("phy_wrong_recipe_migration_is_rejected",
                           dict(recipes()[0])[pll] ^ 1)):
            changed = bytearray(raw)
            struct.pack_into(">I", changed, ss_base + pll, val)
            path = directory / (name + ".mig")
            path.write_bytes(changed)
            reject(name, path)

        secondary_ss = sections["usb1"]["offset"] + 24 + 0xd00 + 0x110
        for offset in (0x214, 0x308, 0x20c):
            changed = bytearray(raw)
            struct.pack_into(">I", changed, secondary_ss + offset, 0x40)
            name = f"secondary_tuning_reserved_bit_{offset:x}_is_rejected"
            path = directory / (name + ".mig")
            path.write_bytes(changed)
            reject(name, path)

        different = copy.copy(args)
        different.extra_qemu_args = [x.replace("2:1e:1101", "2:1e:1100")
                                     for x in args.extra_qemu_args]
        reject("adc_fixture_identity_mismatch_is_rejected", image, different)
        off = copy.copy(args)
        off.machine = off.machine.replace("usb-reference=on", "usb-reference=off")
        reject("usb_enabled_to_disabled_is_rejected", image, off,
               "Unknown section or instance 'qcom-pm8150-usb' 0")
        disabled = new("off", options=off)
        disabled.monitor("stop")
        off_image = directory / "off.migration"
        disabled.monitor("migrate", file_channels(off_image))
        assert wait_migration(disabled)["status"] == "completed"
        reject("usb_disabled_to_enabled_is_rejected", off_image)
    finally:
        for rig in rigs:
            rig.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--case", help="Run one named ordinary test while diagnosing a failure")
    args = parser.parse_args()
    args.qemu = str(args.qemu.resolve())
    args.base, args.qom_path, args.ee = CORE, "/machine/spmi", 0
    args.machine = ("tb371fc,ufs-enabled=off,gcc-boot-configured=off,"
                    "spmi-profile=reference,usb-reference=on")
    args.extra_qemu_args = [
        "-global", "qcom-pm8150-usb.test-pins=on",
        "-global", "qcom-pm8150-usb.adc-samples=" + SAMPLE_SPEC,
        "-global", "qcom-sm8250-usb.test-host=on",
        "-d", "unimp,guest_errors"]
    args.out.mkdir(parents=True, exist_ok=False)
    before = sha(args.qemu)
    checks = []
    started = time.monotonic()
    ordinary = (*PMIC_TESTS, *USB_TESTS)
    if args.case:
        ordinary = tuple(test for test in ordinary if test.__name__ == args.case)
        if not ordinary:
            parser.error("unknown --case")
    for index, test in enumerate(ordinary):
        rig = None
        item = {"name": test.__name__, "passed": False}
        options = copy.copy(args)
        if test in USB_TESTS:
            options.qom_path = "/machine/usb0"
        if test is bc12_result_requires_the_selected_fixture_and_vbus:
            options.extra_qemu_args = [*args.extra_qemu_args, "-global",
                                      "qcom-pm8150-usb.bc12-result=1"]
        if test is boot_loader_limits_are_the_named_ones_and_survive_reset:
            options.extra_qemu_args = [
                *args.extra_qemu_args,
                "-global", "qcom-pm8150-usb.charge-current=60",
                "-global", "qcom-pm8150-usb.float-voltage=80"]
        if test is packet_inputs_require_explicit_test_profiles:
            options.extra_qemu_args = [
                x.replace("test-pins=on", "test-pins=off").replace(
                    "test-host=on", "test-host=off")
                for x in args.extra_qemu_args]
        try:
            rig = USBRig(options, args.out / f"{index:02d}")
            test(rig)
            item["passed"] = True
        except Exception:
            item["error"] = traceback.format_exc()
        finally:
            if rig is not None:
                rig.close()
                item["qemu_returncode"] = rig.process.returncode
                item["passed"] &= rig.process.returncode == 0
        checks.append(item)
        print(json.dumps(item), flush=True)
    if not args.case and all(c["passed"] for c in checks):
        try:
            migration_checks(args, args.out, checks)
        except Exception:
            checks.append({"name": "migration_checks", "passed": False,
                           "error": traceback.format_exc()})
    expected = 1 if args.case else len(PMIC_TESTS) + len(USB_TESTS) + 13
    report = {"schema": "tb371fc-usb-reference-v1", "checks": checks,
              "expected_checks": expected,
              "qemu_sha256": before, "binary_unchanged": before == sha(args.qemu),
              "test_sha256": sha(__file__),
              "elapsed_seconds": round(time.monotonic() - started, 3),
              "guest_cpu_executed": False, "native_kernel_probe_observed": False,
              "physical_usb_attested": False, "android_boot_passed": False}
    report["passed"] = (len(checks) == expected and report["binary_unchanged"] and
                        all(c["passed"] for c in checks))
    (args.out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report), flush=True)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
