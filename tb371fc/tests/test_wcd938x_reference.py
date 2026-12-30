#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""WCD938x enumeration-only placeholder: declaration and explicit aborts.

The placeholder declares the captured codec nodes in the generated DT and as
QOM objects. It maps no register: every audio address of the real-device DT
aborts in a real guest, with and without the placeholder. Expected values
come from the checked-in passive capture, not from the machine source.

Usage: python3 test_wcd938x_reference.py --qemu .../qemu-system-aarch64 --out DIR
"""
import argparse
import json
from pathlib import Path
import struct
import subprocess
import sys
import unittest

import test_scm_mem_assign as scm

HERE = Path(__file__).resolve().parent
CAPTURE = (HERE.parent / 'evidence/expansion-20261123' /
           'android-device-inventory.json')
OPTION = ',wcd938x-reference=on'
NOTE = 'qemu,wcd938x-reference-note'
TYPE = 'tb371fc-wcd938x-reference'

APR = '/soc/qcom,msm-audio-apr'
Q6 = APR + '/qcom,q6core-audio'
BOLERO = Q6 + '/bolero-cdc'
RX_MACRO = BOLERO + '/rx-macro@3200000'
RX_SWR = RX_MACRO + '/rx_swr_master'
RX_SLAVE = RX_SWR + '/wcd938x-rx-slave'
TX_MACRO = BOLERO + '/tx-macro@3220000'
TX_SWR = TX_MACRO + '/tx_swr_master'
TX_SLAVE = TX_SWR + '/wcd938x-tx-slave'
CODEC = BOLERO + '/wcd938x-codec'
DECLARED = (APR, Q6, BOLERO, RX_MACRO, RX_SWR, RX_SLAVE,
            TX_MACRO, TX_SWR, TX_SLAVE, CODEC)

# In the order of wcd938x_reference/probe.c.
ADDRESSES = (0x17300000, 0x03200000, 0x03210000, 0x03220000, 0x03230000,
             0x03240000, 0x03250000, 0x03370000, 0x033c0000)
WORDS = 1 + 6 * len(ADDRESSES)

FDT_BEGIN_NODE, FDT_END_NODE, FDT_PROP, FDT_NOP, FDT_END = 1, 2, 3, 4, 9


def read_fdt(blob):
    """Return {node path: {property: raw bytes}} for a device tree blob."""
    magic, total, off_struct, off_strings = struct.unpack_from('>4I', blob, 0)
    if magic != 0xd00dfeed or total != len(blob):
        raise ValueError('not a complete device tree blob')
    pos, names, tree = off_struct, [], {}

    def node():
        return '/' + '/'.join(names[1:])

    while True:
        (token,) = struct.unpack_from('>I', blob, pos)
        pos += 4
        if token == FDT_BEGIN_NODE:
            end = blob.index(b'\0', pos)
            names.append(blob[pos:end].decode())
            pos = (end + 4) & ~3
            tree.setdefault(node(), {})
        elif token == FDT_END_NODE:
            names.pop()
        elif token == FDT_PROP:
            size, offset = struct.unpack_from('>II', blob, pos)
            pos += 8
            end = blob.index(b'\0', off_strings + offset)
            name = blob[off_strings + offset:end].decode()
            tree[node()][name] = blob[pos:pos + size]
            pos = (pos + size + 3) & ~3
        elif token == FDT_NOP:
            continue
        elif token == FDT_END:
            return tree
        else:
            raise ValueError(f'unknown FDT token {token}')


def strings(raw):
    return raw.rstrip(b'\0').decode().split('\0')


def cells(raw):
    return list(struct.unpack(f'>{len(raw) // 4}I', raw))


def build():
    elf = scm.OUT / 'probe.elf'
    subprocess.run([
        'aarch64-linux-gnu-gcc', '-O2', '-march=armv8-a', '-mgeneral-regs-only',
        '-mstrict-align', '-ffreestanding', '-fno-stack-protector', '-fno-pic',
        '-no-pie', '-nostdlib', '-static', '-Wall', '-Wextra', '-Werror',
        '-Wl,--build-id=none', '-Wl,-Ttext=0x80080000',
        str(scm.HERE / 'scm_mem_assign/start.S'),
        str(HERE / 'wcd938x_reference/probe.c'), '-o', str(elf)],
        check=True)
    return elf


class Guest(scm.Guest):
    def __init__(self, name, elf, *, placeholder, incoming=False):
        super().__init__(name, elf, reference=False, incoming=incoming,
                         options=OPTION if placeholder else '')

    def finished(self):
        """The probe stores six words per address plus its end marker."""
        self.wait('query-status', 'status', 'shutdown')
        self.qmp('pmemsave', val=scm.RESULT, size=WORDS * 8,
                 filename=str(self.dump))
        r = struct.unpack(f'<{WORDS}Q', self.dump.read_bytes())
        assert r[0] == 0x600d, 'the guest stopped before the end of the probe'
        return r

    def dtb(self):
        path = self.dump.with_suffix('.dtb')
        self.qmp('dumpdtb', filename=str(path))
        return read_fdt(path.read_bytes())

    def observe(self):
        """Collect everything the assertions need before QEMU is killed."""
        # qom-list also reports the machine's own wcd938x-reference
        # property; only child objects are endpoints.
        children = {child['name']: child['type']
                    for child in self.qmp('qom-list', path='/machine')
                    if child['type'].startswith('child<')}
        qom = {}
        for name in sorted(children):
            if not name.startswith('wcd938x'):
                continue
            path = f'/machine/{name}'
            qom[name] = {prop: self.qmp('qom-get', path=path, property=prop)
                         for prop in ('role', 'dt-path', 'compatible',
                                      'swr-master-spi', 'device-number',
                                      'slave-id')}
        return {
            'results': self.finished(),
            'dtb': self.dtb(),
            'qom': qom,
            'enabled': self.qmp('qom-get', path='/machine',
                                property='wcd938x-reference'),
        }


class Wcd938xReference(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.capture = json.loads(CAPTURE.read_bytes())['nodes']
        cls.elf = build()
        cls.boards = {}
        for name, placeholder in (('off', False), ('on', True)):
            with Guest(name, cls.elf, placeholder=placeholder) as guest:
                cls.boards[name] = guest.observe()

    def captured(self, path, prop):
        return self.capture[path]['properties'][prop]

    def test_default_board_declares_nothing(self):
        board = self.boards['off']
        self.assertFalse(board['enabled'])
        self.assertEqual(board['qom'], {})
        for path in DECLARED:
            self.assertNotIn(path, board['dtb'])

    def test_placeholder_declares_exactly_the_captured_nodes(self):
        on, off = self.boards['on']['dtb'], self.boards['off']['dtb']
        self.assertTrue(self.boards['on']['enabled'])
        self.assertEqual(set(on) - set(off), set(DECLARED))
        for path in set(on) & set(off):
            self.assertEqual(on[path], off[path], path)

        def expect(path, prop, value):
            self.assertEqual(on[path][prop], value, f'{path}:{prop}')

        def expect_compatible(path):
            expect(path, 'compatible',
                   self.captured(path, 'compatible')['strings'][0].encode() +
                   b'\0')

        for path in (Q6, BOLERO, CODEC):
            self.assertEqual(set(on[path]), {'compatible'}, path)
            expect_compatible(path)
        self.assertEqual(set(on[APR]), {'compatible', NOTE})
        self.assertIn(b'no LPASS macro', on[APR][NOTE])
        self.assertIn(b'every access to those addresses aborts', on[APR][NOTE])

        # The captured macro reg is one address cell and a zero size; the
        # generated /soc bus uses two address and two size cells.
        for path in (RX_MACRO, TX_MACRO):
            captured = self.captured(path, 'reg')['be32']
            self.assertEqual(set(on[path]), {'compatible', 'reg'}, path)
            expect_compatible(path)
            expect(path, 'reg',
                   struct.pack('>4I', 0, captured[0], 0, captured[1]))

        # The TX master's captured interrupts-extended is
        # <&gicv3 0 297 4> <&kona-pdc 109 4>. Only the GICv3 tuple is
        # declared; the generated DT has no node for the second controller.
        extended = self.captured(TX_SWR, 'interrupts-extended')['be32']
        self.assertEqual(extended[0:4], [1, 0, 297, 4])
        swr_irq = {RX_SWR: self.captured(RX_SWR, 'interrupts')['be32'],
                   TX_SWR: extended[1:4]}
        for path in (RX_SWR, TX_SWR):
            names = self.captured(path, 'interrupt-names')['strings']
            self.assertEqual(set(on[path]),
                             {'compatible', '#address-cells', '#size-cells',
                              'interrupts', 'interrupt-names'}, path)
            expect_compatible(path)
            expect(path, '#address-cells',
                   struct.pack('>I', self.captured(path, '#address-cells')['be32'][0]))
            expect(path, '#size-cells',
                   struct.pack('>I', self.captured(path, '#size-cells')['be32'][0]))
            expect(path, 'interrupts', struct.pack('>3I', *swr_irq[path]))
            expect(path, 'interrupt-names', names[0].encode() + b'\0')

        for path in (RX_SLAVE, TX_SLAVE):
            self.assertEqual(set(on[path]), {'compatible', 'reg'}, path)
            expect_compatible(path)
            expect(path, 'reg',
                   struct.pack('>2I', *self.captured(path, 'reg')['be32']))

        for path in DECLARED:
            self.assertNotIn('status', on[path], path)

    def test_placeholder_qom_objects(self):
        qom = self.boards['on']['qom']
        self.assertEqual(sorted(qom), ['wcd938x-codec', 'wcd938x-rx-slave',
                                       'wcd938x-tx-slave'])
        spi = {RX_SLAVE: self.captured(RX_SWR, 'interrupts')['be32'][1],
               TX_SLAVE: self.captured(TX_SWR, 'interrupts-extended')['be32'][2]}
        for path in (RX_SLAVE, TX_SLAVE):
            role = path.rsplit('/', 1)[1].removeprefix('wcd938x-')
            name = f'wcd938x-{role}'
            captured = self.captured(path, 'reg')['be32']
            self.assertEqual(qom[name], {
                'role': role,
                'dt-path': path,
                'compatible': self.captured(path, 'compatible')['strings'][0],
                'swr-master-spi': spi[path],
                'device-number': captured[0],
                'slave-id': captured[1],
            }, name)
        self.assertEqual(qom['wcd938x-codec'], {
            'role': 'codec',
            'dt-path': CODEC,
            'compatible': self.captured(CODEC, 'compatible')['strings'][0],
            'swr-master-spi': 0,
            'device-number': 0,
            'slave-id': 0,
        })

    def test_every_audio_address_aborts(self):
        for name, board in self.boards.items():
            r = board['results']
            for i, address in enumerate(ADDRESSES):
                for write in (0, 1):
                    esr, far = r[1 + 6 * i + 3 * write:][:2]
                    with self.subTest(board=name, address=hex(address),
                                      write=write):
                        # Synchronous external abort at the same EL.
                        self.assertEqual((esr >> 26, esr & 0x3f), (0x25, 0x10),
                                         hex(esr))
                        self.assertEqual(bool(esr & 0x40), bool(write))
                        self.assertEqual(far, address)

    def test_migration_requires_the_same_placeholder(self):
        """Both configurations send the profile; a mismatch is refused."""
        for source in (False, True):
            with self.subTest(source=source):
                tag = 'on' if source else 'off'
                state = scm.OUT / f'state-{tag}'
                with Guest(f'source-{tag}', self.elf,
                           placeholder=source) as guest:
                    guest.finished()
                    guest.qmp('migrate', uri=f'file:{state}')
                    guest.wait('query-migrate', 'status', 'completed')
                for target in (False, True):
                    name = f'target-{"on" if target else "off"}-from-{tag}'
                    with self.subTest(target=target), Guest(
                            name, self.elf, placeholder=target,
                            incoming=True) as guest:
                        guest.qmp('migrate-incoming', uri=f'file:{state}')
                        if source == target:
                            guest.wait('query-migrate', 'status', 'completed')
                            self.assertIsNone(guest.process.poll())
                        else:
                            # A signal is a crash, not a clean refusal.
                            self.assertGreater(guest.process.wait(30), 0)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    options, rest = parser.parse_known_args()
    scm.QEMU = options.qemu.resolve(strict=True)
    scm.OUT = options.out.resolve()
    scm.OUT.mkdir(parents=True, exist_ok=False)
    unittest.main(argv=[sys.argv[0], '-v', *rest])
