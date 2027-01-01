#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Enumerate emulated peripherals through the TB371FC primary xHCI host."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import struct
import sys

from test_geni_uart import connect_unix
import tempfile

from test_usb_reference import GCTL, PORTS, USBRig

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from usb_hid_model_only import launch, validate_qmp  # noqa: E402

# One slot, one interrupter and non-wrapping rings in the board's guest RAM.
COMMAND, EVENT, ERST = 0x80050000, 0x80051000, 0x80052000
DCBAA, INPUT, OUTPUT = 0x80053000, 0x80054000, 0x80055000
EP0, EP1, DATA = 0x80056000, 0x80057000, 0x80058000
USBCMD, USBSTS, IMAN, ERDP = 0x40, 0x44, 0x1020, 0x1038
# Physical connector 1 shares USB3 port 1 and USB2 port 2.
PORTSC = 0x450
TRANSFER, COMMAND_DONE, PORT_CHANGE = 32, 33, 34
ENABLE_SLOT, DISABLE_SLOT, ADDRESS_DEVICE, CONFIGURE_EP = 9, 10, 11, 12
POWER, CONNECT_CHANGE, RESET_CHANGE = 1 << 9, 1 << 17, 1 << 21


class TcgUsbRig(USBRig):
    """Share the MMIO, IRQ and QMP protocol, with a guarded TCG launch."""

    def __init__(self, qemu, directory):
        self.irq, self.events, self.connections = {0: False}, [], []
        self.process = launch(qemu, directory)
        try:
            for channel in ('qtest', 'qmp'):
                peer = connect_unix(directory / channel, self.process)
                self.connections.append(peer)
            self.qfile, self.qmpfile = (s.makefile('rwb', buffering=0) for s in self.connections)
            assert 'QMP' in json.loads(self.qmpfile.readline())
            self.monitor('qmp_capabilities')
            self.command('irq_intercept_out /machine/usb0 sysbus-irq')
            self.monitor('cont')
        except BaseException:
            self.close()
            raise

    def monitor(self, execute, arguments=None):
        validate_qmp(execute, arguments)
        return super().monitor(execute, arguments)

    def power_up(self):
        # TCG runs the virtual clock. Wait for GCC feedback instead of using
        # the QTest accelerator's clock_step or private clock properties.
        self.gw(0x8c010, 1)
        self.gw(0xf004, 0)
        self.wait_for(lambda: self.gr(0xf004) & 1 << 31, 'USB primary power')
        self.gw(0xf000, 0)
        for cmd, branch in ((0xf020, 0xf010), (0xf064, 0xf054)):
            self.gw(cmd + 4, 0)
            self.gw(cmd, 3)
            self.wait_for(lambda: not self.gr(cmd) & 1, f'RCG {cmd:#x}')
            self.gw(branch, 1)
            self.wait_for(lambda: self.gr(branch) & 0x80000001 == 1, f'CBCR {branch:#x}')
        self.gw(0x12000, 0)
        self.hs()


class Host:
    def __init__(self, rig):
        self.r = r = rig
        self.cmd, self.event = COMMAND, EVENT
        r.power_up()
        r.uw(GCTL, 1 << 12)
        assert r.ur(0) & 255 == 0x40 and r.ur(0x28) == 0x102
        r.uw(USBCMD, 2)
        assert not r.ur(USBCMD) & 2
        r.memwrite(ERST, struct.pack('<QII', EVENT, 64, 0))
        r.put(PORTS[0] + 0x58, COMMAND | 1, 8)
        r.put(PORTS[0] + 0x70, DCBAA, 8)
        r.uw(0x78, 1)
        r.uw(0x1028, 1)
        r.put(PORTS[0] + 0x1030, ERST, 8)
        r.put(PORTS[0] + ERDP, EVENT, 8)
        r.uw(IMAN, 2)
        r.uw(USBCMD, 5)
        assert not r.ur(PORTSC) & 1
        r.irq_level(False)

    def completion(self, kind, pointer, endpoint=0):
        r = self.r
        r.wait_for(lambda: r.ur(IMAN) & 1, f'xHCI event {kind}, pointer {pointer:#x}')
        r.irq_level(True)
        assert r.ur(IMAN) & 1 and r.ur(USBSTS) & 8
        event = struct.unpack('<QII', r.memread(self.event, 16))
        ptr, status, flags = event
        assert flags & 1 and (flags >> 10) & 63 == kind, event
        assert ptr == pointer and status >> 24 == 1, event
        if kind != PORT_CHANGE:
            assert flags >> 24 == 1, event  # slot 1
        if kind == TRANSFER:
            assert (flags >> 16) & 31 == endpoint and not status & 0xffffff, event
        # Acknowledge this event. A stuck interrupt must not pass the next IN.
        self.event += 16
        r.uw(USBSTS, 8)
        r.uw(IMAN, 3)
        r.uw(ERDP, self.event | 8)
        r.irq_level(False)

    def command(self, kind, pointer=0):
        slot = 0 if kind == ENABLE_SLOT else 1  # Enable Slot allocates the slot ID.
        flags = slot << 24 | kind << 10 | 1
        self.r.memwrite(self.cmd, struct.pack('<QII', pointer, 0, flags))
        self.r.uw(0x2000, 0)
        self.completion(COMMAND_DONE, self.cmd)
        self.cmd += 16

    def port_change(self, connected):
        self.completion(PORT_CHANGE, 2 << 24)
        state = self.r.ur(PORTSC)
        assert state & CONNECT_CHANGE and bool(state & 1) == connected, hex(state)
        self.r.uw(PORTSC, POWER | CONNECT_CHANGE)

    def enumerate(self, driver):
        r = self.r
        r.monitor('device_add', {'driver': driver, 'id': 'peripheral',
                                 'bus': 'usb-bus.0', 'port': '1'})
        self.port_change(True)
        r.uw(PORTSC, POWER | 16)
        self.completion(PORT_CHANGE, 2 << 24)
        state = r.ur(PORTSC)
        assert state & RESET_CHANGE and state & 3 == 3, hex(state)
        r.uw(PORTSC, POWER | RESET_CHANGE)
        speed = (state >> 10) & 15
        assert speed == (1 if driver == 'usb-hub' else 3), hex(state)
        self.command(ENABLE_SLOT)
        r.memwrite(DCBAA + 8, struct.pack('<Q', OUTPUT))
        r.memwrite(INPUT, bytes(160))
        r.memwrite(INPUT, struct.pack('<II', 0, 3))
        r.memwrite(INPUT + 32, struct.pack('<II', 1 << 27 | speed << 20, 2 << 16))
        mps = 8 if speed == 1 else 64
        r.memwrite(INPUT + 64, struct.pack('<IIQI', 0, mps << 16 | 4 << 3 | 6, EP0 | 1, 8))
        self.command(ADDRESS_DEVICE, INPUT)
        # GET_DESCRIPTOR(Configuration) through the interface descriptor.
        setup = struct.pack('<BBHHHII', 0x80, 6, 0x0200, 0, 18, 8, 0x30841)
        data = struct.pack('<QII', DATA, 18, 0x10c01)
        status = struct.pack('<QII', 0, 0, 0x1021)
        r.memwrite(DATA, bytes(18))
        # Clear the old TRBs of a former device before restarting the ring.
        r.memwrite(EP0, setup + data + status + bytes(256))
        r.uw(0x2004, 1)
        self.completion(TRANSFER, EP0 + 32, 1)
        desc = r.memread(DATA, 18)
        assert desc[:2] == b'\x09\x02' and desc[9:11] == b'\x09\x04', desc
        expected = {'usb-hub': (9, 0, 0), 'usb-kbd': (3, 1, 1), 'usb-mouse': (3, 1, 2)}
        assert tuple(desc[14:17]) == expected[driver], (driver, desc)

    def reports(self, keyboard):
        r = self.r
        # SET_CONFIGURATION(1), then configure interrupt IN endpoint 1 (DCI 3).
        setup = struct.pack('<BBHHHII', 0, 9, 1, 0, 0, 8, 0x841)
        r.memwrite(EP0 + 48, setup + struct.pack('<QII', 0, 0, 0x11021))
        r.uw(0x2004, 1)
        self.completion(TRANSFER, EP0 + 64, 1)
        size = 8 if keyboard else 4
        r.memwrite(INPUT, struct.pack('<II', 0, 9))
        r.memwrite(INPUT + 32, struct.pack('<I', 3 << 27))
        r.memwrite(INPUT + 128, struct.pack('<IIQII', 6 << 16, size << 16 | 7 << 3 | 6,
                                           EP1 | 1, size | size << 16, 0))
        r.memwrite(EP1, bytes(32))
        self.command(CONFIGURE_EP, INPUT)
        pressed = bytes.fromhex('0000410000000000' if keyboard else '01000000')
        for index, expected in enumerate((pressed, bytes(size))):
            trb = EP1 + index * 16
            r.memwrite(DATA, b'\xcc' * size)
            r.memwrite(trb, struct.pack('<QII', DATA, size, 0x421))
            r.uw(0x2004, 3)
            # Wait at least one 8 ms poll interval (64 microframes) while
            # no input is pending. MFINDEX wraps every 16384 microframes.
            start = r.ur(0x1000)
            r.wait_for(lambda: (r.ur(0x1000) - start) % 16384 >= 64, 'HID poll interval')
            r.irq_level(False)
            if keyboard:
                event = {'type': 'key', 'data': {'down': not index,
                                                 'key': {'type': 'qcode', 'data': 'f8'}}}
            else:
                event = {'type': 'btn', 'data': {'down': not index, 'button': 'left'}}
            r.monitor('input-send-event', {'events': [event]})
            self.completion(TRANSFER, trb, 3)
            actual = r.memread(DATA, size)
            assert actual == expected, (actual, expected)
            print('interrupt IN', actual.hex())

    def control(self, index, request, value, where):
        """One control transfer of the hub without data, or a 4-byte GET_STATUS."""
        read = request == 0
        trb = EP0 + index
        parts = [struct.pack('<BBHHHII', 0xa3 if read else 0x23, request, value, where,
                             4 if read else 0, 8, (3 << 16 if read else 0) | 0x841)]
        if read:
            self.r.memwrite(DATA, bytes(4))
            parts.append(struct.pack('<QII', DATA, 4, 0x10c01))
        parts.append(struct.pack('<QII', 0, 0, (0 if read else 1 << 16) | 0x1021))
        self.r.memwrite(trb, b''.join(parts) + bytes(16))
        self.r.uw(0x2004, 1)
        size = 16 * len(parts)
        self.completion(TRANSFER, trb + size - 16, 1)
        return index + size, self.r.memread(DATA, 4) if read else None

    def hub(self):
        """The hub's slot context, and a port reset that isn't a port error."""
        r = self.r
        setup = struct.pack('<BBHHHII', 0, 9, 1, 0, 0, 8, 0x841)
        r.memwrite(EP0 + 48, setup + struct.pack('<QII', 0, 0, 0x11021) + bytes(16))
        r.uw(0x2004, 1)
        self.completion(TRANSFER, EP0 + 64, 1)
        r.memwrite(INPUT, struct.pack('<II', 0, 1))
        r.memwrite(INPUT + 32, struct.pack('<III', 1 << 27 | 1 << 26 | 1 << 20, 8 << 24 | 2 << 16, 1 << 16))
        self.command(CONFIGURE_EP, INPUT)
        slot = struct.unpack('<III', r.memread(OUTPUT, 12))
        assert slot[0] & 1 << 26 and slot[1] >> 24 == 8 and slot[2] >> 16 & 3 == 1, [hex(x) for x in slot]
        r.monitor('device_add', {'driver': 'usb-kbd', 'id': 'child', 'bus': 'usb-bus.0', 'port': '1.1'})
        at, _ = self.control(80, 3, 4, 1)               # SetPortFeature(PORT_RESET), port 1
        _, answer = self.control(at, 0, 0, 1)           # GetPortStatus
        status, change = struct.unpack('<HH', answer)
        assert status & 3 == 3 and change & 0x13 == 0x11, (hex(status), hex(change))
        print('hub port reset: status', hex(status), 'change', hex(change))
        r.monitor('device_del', {'id': 'child'})

    def unplug(self):
        self.r.monitor('device_del', {'id': 'peripheral'})
        self.port_change(False)
        self.command(DISABLE_SLOT)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory, closing(TcgUsbRig(args.qemu, Path(directory))) as rig:
        host = Host(rig)
        for driver in ('usb-hub', 'usb-kbd', 'usb-mouse', 'usb-kbd', 'usb-mouse'):
            host.enumerate(driver)
            print(driver, 'enumerated')
            if driver != 'usb-hub':
                host.reports(driver == 'usb-kbd')
            else:
                host.hub()
            host.unplug()
            print(driver, 'disconnected')
    assert rig.process.returncode == 0, rig.process.returncode


if __name__ == '__main__':
    main()
