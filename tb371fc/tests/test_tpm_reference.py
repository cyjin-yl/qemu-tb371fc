#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Paused TCG, guarded QTest FIFO I/O, firmware handoff and migration."""
import argparse
import contextlib
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

from test_geni_migration import wait_migration
from test_geni_uart import Rig, connect_unix
from test_wcd938x_reference import read_fdt, cells

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from model_only import validate_command  # noqa: E402

BASE = 0x6b000000
NODE = '/soc/tpm@6b000000'
PROP = 'tpm-reference'
ACCESS, STS, FIFO = 0, 0x18, 0x24
STARTUP = bytes.fromhex('8001 0000000c 00000144 0000')
# TPM_CAP_TPM_PROPERTIES, TPM_PT_FAMILY_INDICATOR, one property.
FAMILY = bytes.fromhex('8001 00000016 0000017a 00000006 00000100 00000001')
FAMILY_REPLY = bytes.fromhex('8001 0000001b 00000000 01 00000006 00000001 00000100 322e3000')


class TpmRig(Rig):
    def __init__(self, directory, on, incoming):
        self.connections, self.events, self.irq = [], [], {}
        self.log_path = directory / 'qemu.stderr'
        machine = 'tb371fc,ufs-enabled=off' + (',tpm-reference=on' if on else '')
        cmd = [str(args.qemu), '-machine', machine, '-accel', 'tcg', '-S',
               '-smp', '8', '-m', '128M', '-display', 'none', '-serial', 'none',
               '-monitor', 'none', '-global', 'qcom-adreno-a650.sp-backend=cpu',
               '-qtest', f'unix:{directory}/qtest,server=on,wait=off',
               '-qtest-log', '/dev/null',
               '-qmp', f'unix:{directory}/qmp,server=on,wait=off']
        if incoming:
            cmd += ['-incoming', 'defer']
        validate_command(cmd)
        self.log = self.log_path.open('wb')
        try:
            self.process = subprocess.Popen(cmd, stderr=self.log)
            for channel in ('qtest', 'qmp'):
                self.connections.append(connect_unix(directory / channel, self.process))
            self.qfile, self.qmpfile = (sock.makefile('rwb', buffering=0)
                                        for sock in self.connections)
            assert 'QMP' in json.loads(self.qmpfile.readline())
            self.monitor('qmp_capabilities')
        except BaseException:
            self.close()
            raise

    def get(self, reg, width='b'):
        return int(self.command(f'read{width} {BASE + reg:#x}')[0], 0)

    def put(self, reg, value):
        self.command(f'writeb {BASE + reg:#x} {value:#x}')

    def execute(self, packet):
        self.put(STS, 0x40)
        assert self.get(STS) & 0x40
        for byte in packet:
            self.put(FIFO, byte)
        assert self.get(STS) & 0x88 == 0x80
        self.put(STS, 0x20)
        self.wait_for(lambda: self.get(STS) & 0x90 == 0x90, 'TPM response')
        header = bytes(self.get(FIFO) for _ in range(10))
        length = int.from_bytes(header[2:6], 'big')
        assert 10 <= length <= 4096
        data = bytes(self.get(FIFO) for _ in range(length - 10))
        assert not self.get(STS) & 0x10
        return header + data


def board(tag, on, incoming=False):
    path = args.out / tag
    path.mkdir()
    return contextlib.closing(TpmRig(path, on, incoming))


class TpmReference(unittest.TestCase):
    def test_declarations(self):
        for on in (False, True):
            with self.subTest(on=on), board(f'declare-{on}', on) as rig:
                prop = {'path': '/machine', 'property': PROP}
                self.assertEqual(rig.monitor('qom-get', prop), on)
                with self.assertRaisesRegex(AssertionError, 'fixed after machine creation'):
                    rig.monitor('qom-set', {**prop, 'value': not on})
                self.assertEqual(rig.monitor('qom-get', prop), on)
                dtb = args.out / f'{on}.dtb'
                rig.monitor('dumpdtb', {'filename': str(dtb)})
                tree = read_fdt(dtb.read_bytes())
                if not on:
                    self.assertEqual(rig.monitor('query-tpm'), [])
                    self.assertNotIn(NODE, tree)
                    self.assertNotIn(b'MSFT0101', dtb.read_bytes())
                    self.assertEqual(rig.get(0xf00, 'l'), 0)
                    continue
                self.assertEqual(rig.monitor('query-tpm'), [
                    {'model': 'tpm-tis', 'id': 'tpm0', 'options': {'type': 'libtpms'}}])
                node = tree[NODE]
                self.assertEqual(node['compatible'], b'tcg,tpm-tis-mmio\0')
                self.assertEqual(cells(node['reg']), [0, BASE, 0, 0x5000])
                self.assertEqual(cells(node['interrupts']), [0, 891, 4])
                for sig, revision in (('SSDT', 2), ('TPM2', 4)):
                    table = node['qemu,acpi-' + sig.lower()]
                    self.assertEqual(struct.unpack_from('<4sIB', table),
                                     (sig.encode(), len(table), revision))
                    self.assertEqual(sum(table) & 255, 0)
                self.assertEqual(node['qemu,acpi-tpm2'][36:],
                                 struct.pack('<HHQI12x', 0, 0, 0, 6))
                aml = args.out / 'TPM0.aml'
                aml.write_bytes(node['qemu,acpi-ssdt'])
                subprocess.run(['iasl', '-d', str(aml)], check=True)
                asl = aml.with_suffix('.dsl').read_text()
                self.assertIn('Device (TPM0)', asl)
                # iasl may annotate a known hardware ID inside Name(...).
                self.assertRegex(asl, r'(?m)^\s*Name \(_HID, "MSFT0101"(?: /\*[^*\n]*\*/)?\)')
                self.assertRegex(asl, r'(?is)Memory32Fixed\s*\(ReadWrite,\s*0x6b000000,.*?0x00005000')
                self.assertRegex(asl, r'(?is)Interrupt\s*\(ResourceConsumer, Level, ActiveHigh, Exclusive.*?0x0000039b')

    def test_registers_and_commands(self):
        with board('fifo', True) as rig:
            self.assertEqual(rig.get(0xf00, 'l'), 0x00011014)
            self.assertEqual(rig.get(ACCESS) & 0xa0, 0x80)
            rig.put(ACCESS, 2)
            self.assertEqual(rig.get(ACCESS) & 0xa0, 0xa0)
            self.assertEqual(rig.get(STS, 'l') >> 26 & 3, 1)
            self.assertEqual(rig.execute(STARTUP), bytes.fromhex('8001 0000000a 00000000'))
            self.assertEqual(rig.execute(FAMILY), FAMILY_REPLY)
            self.assertEqual(rig.execute(STARTUP), bytes.fromhex('8001 0000000a 00000100'))
            rig.put(ACCESS, 0x20)
            self.assertFalse(rig.get(ACCESS) & 0x20)

    def test_migration(self):
        # Keep the migration stream (including TPM secrets) out of CI artifacts.
        with tempfile.TemporaryDirectory() as temp:
            for source in (False, True):
                uri = f'file:{temp}/state-{source}'
                with board(f'source-{source}', source) as rig:
                    if source:
                        rig.put(ACCESS, 2)
                        self.assertEqual(rig.execute(STARTUP)[6:], bytes(4))
                    rig.monitor('migrate', {'uri': uri})
                    wait_migration(rig)
                for target in (False, True):
                    with self.subTest(source=source, target=target), board(
                            f'{source}-to-{target}', target, True) as rig:
                        rig.monitor('migrate-incoming', {'uri': uri})
                        if target != source:
                            self.assertGreater(rig.process.wait(30), 0)
                            self.assertIn('tb371fc/tpm-reference-config',
                                          rig.log_path.read_text())
                        else:
                            wait_migration(rig)
                            if target:
                                self.assertTrue(rig.get(ACCESS) & 0x20)
                                self.assertEqual(rig.execute(FAMILY), FAMILY_REPLY)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args, remaining = parser.parse_known_args()
    args.qemu = args.qemu.resolve(strict=True)
    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    unittest.main(argv=[sys.argv[0], '-v', *remaining])
