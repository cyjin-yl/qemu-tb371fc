#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Compiled checks for the explicit mainline QFPROM word profile.

All words here are complete synthetic values. No native inputs, guest CPUs,
physical fuses, implementation-source oracle, or automatic retries are used.
The unchanged transport owns/reaps each QEMU. The retained byte fixture verifies
the exact nine-byte v1 section; optional genuine old binaries test both modes.
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import traceback

sys.dont_write_bytecode = True
from qce_bam_test_transport import Rig, file_channels, put_json, sha, verify_cleanup
import test_qfprom_gpu as legacy

TYPE, QOM = legacy.TYPE, legacy.PATH
BASE_MACHINE = legacy.DEFAULT_MACHINE
GUARD_BASE, WORD_ADDRESS, GUARD_SIZE = 0x00784190, 0x00784198, 32
WORD_A, WORD_B = 0x89abcdef, 0x76543210
COUNTERS = ('accepted-word-reads', 'rejected-word-reads', 'rejected-word-writes')
PROPERTIES = ('enabled', 'mainline-word-mode', 'bound-speed-bin-word',
              'bound-speed-bin-byte', 'bound-isense-slope-word') + COUNTERS
TRANSPORT_SHA = 'a53f97b52fde52558943fd61f61ffff36c78fafa54815dfc7eb91b44a3555f3c'
LEGACY_FIXTURE_SHA = '72398647440424d1d8ea826c44c2ba8d20c0e0e3c773b6fff70e70712ca8a5be'
BLOCKED = TYPE + ': mainline word migration and snapshots are unsupported'
BAD_WORD = (TYPE + ': mainline mode requires explicit speed-bin-word=0xhhhhhhhh '
            '(eight lowercase hex digits); no value is bound by default')
MIXED = (TYPE + ': speed-bin-word is mutually exclusive with speed-bin-byte '
         'and isense-slope-word')

ADMISSION = (
    ('disabled-word', 'qfprom-gpu-enabled=off,qfprom-gpu-speed-bin-word=0x89abcdef',
     TYPE + ': speed-bin-word requires enabled=on'),
    *[(name, 'qfprom-gpu-enabled=on,qfprom-gpu-speed-bin-word=' + value, BAD_WORD)
      for name, value in (
          ('empty-word', ''), ('short-word', '0x1234'),
          ('overflow-word', '0x123456789'), ('missing-prefix', '89abcdef'),
          ('uppercase-prefix', '0X89abcdef'), ('uppercase-digit', '0x89abcdeF'),
          ('invalid-digit', '0x89abcdeg'), ('negative-word', '-1'),
          ('leading-space', ' 0x89abcdef'), ('trailing-space', '0x89abcdef '),
          ('unbound-word', 'UNBOUND'), ('decimal-word', '2309737967'))],
    ('word-plus-byte', 'qfprom-gpu-enabled=on,qfprom-gpu-speed-bin-word=0x89abcdef,'
     'qfprom-gpu-speed-bin-byte=0xa5', MIXED),
    ('word-plus-slope', 'qfprom-gpu-enabled=on,qfprom-gpu-speed-bin-word=0x89abcdef,'
     'qfprom-gpu-isense-slope-word=0x91c35a2d', MIXED),
    ('word-plus-both', 'qfprom-gpu-enabled=on,qfprom-gpu-speed-bin-word=0x89abcdef,'
     'qfprom-gpu-speed-bin-byte=0xa5,qfprom-gpu-isense-slope-word=0x91c35a2d', MIXED),
)
# Byte scans reject the old readable byte as well as every other guard byte.
# The other starts cover the exact word, overlaps, alignment, and guard edges.
ACCESS = (
    tuple((False, 'b', x) for x in range(GUARD_SIZE)) +
    tuple((True, 'b', x) for x in (0, 7, 8, 9, 11, 12, 31)) +
    tuple((write, width, x)
          for write in (False, True)
          for width, starts in (
              ('w', (0, 7, 8, 9, 10, 30)),
              ('l', (0, 4, 7, 8, 9, 12, 28)),
              ('q', (0, 4, 7, 8, 9, 24)))
          for x in starts if write or (width, x) != ('l', 8))
)

def identity(path):
    path = Path(path)
    st = path.stat()
    return {'path': str(path), 'bytes': st.st_size, 'sha256': sha(path),
            'stat': {'device': st.st_dev, 'inode': st.st_ino,
                     'mtime_ns': st.st_mtime_ns, 'ctime_ns': st.st_ctime_ns}}

def configured_word(word):
    return BASE_MACHINE + ',qfprom-gpu-enabled=on,qfprom-gpu-speed-bin-word=' + f'0x{word:08x}'

def configured_legacy(pair):
    if pair is None:
        return BASE_MACHINE
    return (BASE_MACHINE + ',qfprom-gpu-enabled=on,qfprom-gpu-speed-bin-byte='
            + f'0x{pair[0]:02x},qfprom-gpu-isense-slope-word=0x{pair[1]:08x}')

class WordRig(Rig):
    """Only construction differs: optional owned snapshot disk / old binary.

    QMP, QTest, diagnostics, waits, drains and cleanup are the unchanged Rig
    methods. QTest remains paused; no cont or guest-CPU execution is required.
    """
    def __init__(self, args, directory, *, machine, binary=None, disk=None,
                 incoming=False, startup_failure=False, only_migratable=False):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=False)
        self.sockets = Path(tempfile.mkdtemp(prefix='qfpw-'))
        self.process, self.peers, self.closed = None, {}, False
        self.expected_failure, self.expected_exit = startup_failure, int(startup_failure)
        self.request_id = 0
        self.count = dict(qom_get=0, qom_set=0, qtest=0, memory=0,
                          device_mmio=0, ram=0, cont=0)
        self.events, self.irq_events, self.waits = [], [], []
        self.irq, self.intercepted = {0: False}, False
        self.logs = {name: (self.directory / name).open('wb')
                     for name in ('qemu.stdout', 'qemu.stderr')}
        self.protocol = (self.directory / 'protocol.jsonl').open('w')
        command = [str(binary or args.qemu), '-machine', machine,
                   '-accel', 'qtest', '-m', '128M', '-smp', '8', '-S',
                   '-display', 'none', '-monitor', 'none',
                   '-serial', 'null', '-serial', 'null',
                   '-d', 'unimp,guest_errors,invalid_mem',
                   '-qmp', f'unix:{self.sockets}/m,server=on,wait=off',
                   '-qtest', f'unix:{self.sockets}/t,server=on,wait=off',
                   '-qtest-log', str(self.directory / 'qtest-server.log')]
        if disk:
            assert ',' not in str(disk) and '\n' not in str(disk)
            command += ['-drive', f'if=none,id=qfprom-snapshot,file={disk},format=qcow2']
        if incoming:
            command += ['-incoming', 'defer']
        if only_migratable:
            command += ['-only-migratable']
        self.command_line = command
        put_json(self.directory / 'command.json', command)
        try:
            self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                            stdout=self.logs['qemu.stdout'],
                                            stderr=self.logs['qemu.stderr'])
            put_json(self.directory / 'child.json',
                     {'pid': self.process.pid, 'created_by_this_fixture': True,
                      'signals_to_preexisting_processes': False})
            if startup_failure:
                self.wait_exit(20)
                return
            self.peers['qmp'] = self.connect('m', 'qmp')
            greeting = json.loads(self.peers['qmp'].receive())
            self.record({'qmp_receive': greeting})
            assert 'QMP' in greeting
            self.monitor('qmp_capabilities')
            self.peers['qtest'] = self.connect('t', 'qtest')
        except BaseException:
            self.close()
            raise

    def qt(self, command):
        result = super().qt(command)
        parts = command.split()
        if parts[0] in ('readb', 'readw', 'readl', 'readq',
                        'writeb', 'writew', 'writel', 'writeq'):
            address = int(parts[1], 0)
            if GUARD_BASE <= address < GUARD_BASE + GUARD_SIZE:
                self.count['device_mmio'] += 1
        return result

def snapshot(r):
    row = {key: r.monitor('qom-get', {'path': QOM, 'property': key})
           for key in PROPERTIES}
    assert all(type(row[k]) is bool for k in ('enabled', 'mainline-word-mode'))
    assert all(type(row[k]) is str for k in PROPERTIES[2:5])
    assert all(type(row[k]) is int and 0 <= row[k] <= 0xffffffffffffffff for k in COUNTERS)
    return row

def assert_binding(row, word=None, pair=None):
    assert not (word is not None and pair is not None)
    expected = {
        'enabled': word is not None or pair is not None,
        'mainline-word-mode': word is not None,
        'bound-speed-bin-word': 'UNBOUND' if word is None else f'0x{word:08x}',
        'bound-speed-bin-byte': 'UNBOUND' if pair is None else f'0x{pair[0]:02x}',
        'bound-isense-slope-word': 'UNBOUND' if pair is None else f'0x{pair[1]:08x}',
    }
    assert {k: row[k] for k in expected} == expected, (row, expected)

def pure(r, word=None, pair=None):
    before = dict(r.count)
    first, second = snapshot(r), snapshot(r)
    assert first == second
    assert_binding(first, word, pair)
    assert r.count['qom_get'] - before['qom_get'] == 2 * len(PROPERTIES)
    assert all(r.count[k] == v for k, v in before.items() if k != 'qom_get')
    return first

def mapping(r, word_mode):
    text = r.monitor('human-monitor-command', {'command-line': 'info mtree -f'})
    (r.directory / 'active-memory-map.txt').write_text(text)
    leaves = {(int(a, 16), int(b, 16), name)
              for a, b, name in re.findall(
                  r'([0-9a-fA-F]+)-([0-9a-fA-F]+) .*: ('
                  + re.escape(TYPE) + r'[^\s]*)(?:\s|$)', text)}
    want = {(GUARD_BASE, GUARD_BASE + GUARD_SIZE - 1, TYPE + '.speed-bin-guard')} if word_mode else set()
    assert leaves == want, (leaves, want)
    return sorted(leaves)

def read_word(r, word):
    before = snapshot(r)
    old = r.stderr()
    reply = r.qt(f'readl {WORD_ADDRESS:#x}')
    assert len(reply) == 1 and int(reply[0], 0) == word, reply
    after = snapshot(r)
    expected = dict(before)
    expected['accepted-word-reads'] += 1
    assert after == expected, (after, expected)
    assert legacy.diagnostics(r.stderr()) == legacy.diagnostics(old)
    assert legacy.core_diagnostics(r.stderr()) == legacy.core_diagnostics(old)
    assert_binding(after, word)
    return {'address': WORD_ADDRESS, 'width': 4, 'value': word,
            'decoded_speed_bin': (word >> 29) & 7, 'after': after}

def reject_access(r, write, width, offset):
    size = legacy.SIZE_BY_WIDTH[width]
    assert offset + size <= GUARD_SIZE
    operation = 'write' if write else 'read'
    command = f'{operation}{width} {GUARD_BASE + offset:#x}'
    if write:
        command += ' ' + hex(0xfedcba9876543210 & ((1 << (size * 8)) - 1))
    before, old = snapshot(r), r.stderr()
    reply = r.qt(command)
    current = r.stderr()
    expected_line = (f'{TYPE}: rejected {operation} cell=speed-bin-word '
                     f'offset={offset:#x} size={size}')
    added = legacy.diagnostics(current)[len(legacy.diagnostics(old)):]
    assert added == [expected_line], (command, added, expected_line)
    assert legacy.core_diagnostics(current) == legacy.core_diagnostics(old)
    after = snapshot(r)
    expected = dict(before)
    expected['rejected-word-writes' if write else 'rejected-word-reads'] += 1
    assert after == expected, (command, before, after)
    return {'command': command, 'diagnostic': expected_line, 'reply': reply,
            'counter_delta': 'one word-mode rejection',
            'qtest_ok_is_memtx_result': False, 'error_bytes_used_as_identity': False}

def unmapped(r, address):
    before, old = snapshot(r), r.stderr()
    reply = r.qt(f'readb {address:#x}')
    current = r.stderr()
    added = legacy.core_diagnostics(current)[len(legacy.core_diagnostics(old)):]
    assert added == [('read', address, 1, '(null)', 'rejected')], (address, added)
    assert legacy.diagnostics(current) == legacy.diagnostics(old)
    assert snapshot(r) == before
    return {'address': address, 'reply': reply, 'core_diagnostic': added,
            'device_counters_unchanged': True, 'error_bytes_used_as_identity': False}

def immutability(r):
    changes = [
        (QOM, 'enabled', False), (QOM, 'speed-bin-word', f'0x{WORD_B:08x}'),
        (QOM, 'speed-bin-byte', '0xa5'), (QOM, 'isense-slope-word', '0x91c35a2d'),
        (QOM, 'mainline-word-mode', False),
        (QOM, 'bound-speed-bin-word', f'0x{WORD_B:08x}'),
        (QOM, 'bound-speed-bin-byte', '0xa5'),
        (QOM, 'bound-isense-slope-word', '0x91c35a2d'),
        *[(QOM, key, 99) for key in COUNTERS],
        ('/machine', 'qfprom-gpu-enabled', False),
        ('/machine', 'qfprom-gpu-speed-bin-word', f'0x{WORD_B:08x}'),
        ('/machine', 'qfprom-gpu-speed-bin-byte', '0xa5'),
        ('/machine', 'qfprom-gpu-isense-slope-word', '0x91c35a2d'),
    ]
    observed = []
    for path, key, value in changes:
        before = snapshot(r)
        response = r.raw_monitor('qom-set', {'path': path, 'property': key, 'value': value})
        assert 'return' not in response and response.get('error', {}).get('class') == 'GenericError', response
        assert key in response['error']['desc'], response
        assert snapshot(r) == before
        observed.append({'path': path, 'property': key, 'error': response['error']})
    return observed


def legacy_word_immutable(r, pair):
    before = pure(r, pair=pair)
    rows = []
    for path, prop in ((QOM, 'speed-bin-word'),
                       ('/machine', 'qfprom-gpu-speed-bin-word')):
        response = r.raw_monitor('qom-set', {'path': path, 'property': prop,
                                            'value': f'0x{WORD_A:08x}'})
        assert 'return' not in response
        assert response.get('error', {}).get('class') == 'GenericError', response
        assert prop in response['error']['desc'], response
        assert snapshot(r) == before
        rows.append({'path': path, 'property': prop, 'error': response['error']})
    return rows

def startup_rejected(args, out, name, machine, message, *, only_migratable=False):
    r = WordRig(args, out / name, machine=machine, startup_failure=True,
                only_migratable=only_migratable)
    try:
        assert r.process.returncode == 1
        assert message in r.stderr(), r.stderr()
        assert not r.peers and all(v == 0 for v in r.count.values())
        return {'name': name, 'exit': 1, 'diagnostic': message,
                'protocols_not_opened': True}
    finally:
        r.close()

def source_stream(args, out, name, pair, *, disk=None):
    r = WordRig(args, out / name, machine=configured_legacy(pair), disk=disk)
    path = out / (name + '.mig')
    try:
        state = pure(r, pair=pair)
        assert all(state[k] == 0 for k in COUNTERS)
        if pair is None:
            mapping(r, False)
            # Both the future word and the old byte remain unmapped by default.
            unmapped(r, WORD_ADDRESS)
            unmapped(r, legacy.SPEED_ADDRESS)
        else:
            legacy.mappings(r, True)
            legacy.read_cells(r, pair)
        word_setters = legacy_word_immutable(r, pair)
        assert all(snapshot(r)[k] == 0 for k in COUNTERS)
        if disk:
            answer = r.monitor('human-monitor-command', {'command-line': 'savevm qfprom-off'})
            assert not answer, answer
        saved = legacy.save_stream(r, path, pair)
        assert saved['section']['payload_bytes'] == 9
        saved['new_word_property_remains_immutable'] = word_setters
        saved['word_diagnostics_remain_zero'] = True
        return path, saved
    finally:
        r.close()

def receive_legacy(args, out, name, pair, stream, *, binary=None, export=None):
    before = identity(stream)
    r = WordRig(args, out / name, machine=configured_legacy(pair),
                incoming=True, binary=binary)
    try:
        old_properties = None
        if binary is not None:
            props = r.monitor('qom-list', {'path': QOM})
            old_properties = sorted(prop['name'] for prop in props)
            assert all(key in old_properties for key in
                       ('enabled', 'speed-bin-byte', 'isense-slope-word',
                        'bound-speed-bin-byte', 'bound-isense-slope-word'))
            assert not set(('speed-bin-word', 'mainline-word-mode',
                            'bound-speed-bin-word') + COUNTERS).intersection(old_properties)
        loaded = legacy.load_stream(r, stream, pair)
        if binary is None:
            state = snapshot(r)
            assert_binding(state, pair=pair)
            assert all(state[k] == 0 for k in COUNTERS)
        exported = legacy.save_stream(r, export, pair) if export else None
        return {'loaded': loaded, 'exported': exported,
                'genuine_pre_word_qom_properties': old_properties}
    finally:
        r.close()
        assert identity(stream) == before

def incoming_word_rejected(args, out, name, stream):
    before = identity(stream)
    r = WordRig(args, out / name, machine=configured_word(WORD_A), incoming=True)
    r.expected_exit, r.expected_failure = 1, True
    try:
        initial = pure(r, WORD_A)
        response, channel_error = None, None
        try:
            response = r.raw_monitor('migrate-incoming', file_channels(stream))
        except (EOFError, OSError, TimeoutError) as exc:
            channel_error = type(exc).__name__ + ': ' + str(exc)
        assert r.wait_exit(30) == 1
        assert BLOCKED in r.stderr(), r.stderr()
        assert r.count['memory'] == r.count['cont'] == 0
        return {'initial_configuration': initial, 'qmp_response': response,
                'channel_error': channel_error, 'diagnostic': BLOCKED,
                'source_file': before, 'source_stream_modified': False,
                'unrelated_guest_ram_unchanged_claimed': False}
    finally:
        r.close()
        assert identity(stream) == before

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', required=True, type=Path)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--qemu-img', default='qemu-img')
    parser.add_argument('--legacy-qemu', type=Path,
                        help='genuine pre-word binary for off and byte v1 roundtrips')
    args = parser.parse_args()
    if not __debug__:
        parser.error('Assertions are required; -O is not supported')
    args.qemu, args.out = args.qemu.resolve(), args.out.resolve()
    if args.legacy_qemu:
        args.legacy_qemu = args.legacy_qemu.resolve()
    for binary in [args.qemu] + ([args.legacy_qemu] if args.legacy_qemu else []):
        if not binary.is_file() or not os.access(binary, os.X_OK):
            parser.error('A real executable QEMU binary is required')
    assert ',' not in str(args.out) and '\n' not in str(args.out)
    assert len(ACCESS) == len(set(ACCESS))
    helper = Path(__file__).with_name('qce_bam_test_transport.py')
    retained = Path(__file__).with_name('test_qfprom_gpu.py')
    assert sha(helper) == TRANSPORT_SHA and sha(retained) == LEGACY_FIXTURE_SHA
    args.out.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    binary_before, self_before = identity(args.qemu), identity(Path(__file__).resolve())
    checks, comparisons = [], []
    report = {'schema': 'tb371fc-qfprom-mainline-word-compiled-v1', 'passed': False,
              'checks': checks, 'legacy_comparisons': comparisons,
              'binary_before': binary_before, 'test_before': self_before,
              'helper_sha256': TRANSPORT_SHA, 'retained_fixture_sha256': LEGACY_FIXTURE_SHA,
              'synthetic_complete_words': [f'0x{x:08x}' for x in (WORD_A, WORD_B, 0, 0xffffffff)],
              'guest_cpu_executed': False, 'native_kernel_executed': False,
              'physical_fuse_capture': False, 'native_value_selected': False,
              'gpu_functionality_or_calibration_proven': False,
              'test_oracle_reads_device_implementation': False,
              'qtest_ok_is_memtx_result': False, 'automatic_retries': 0}
    expected = [
        'complete-word-read-and-count', 'invalid-width-offset-and-write-rejections',
        'slope-and-neighbors-unmapped', 'all-properties-immutable',
        'reset-preserves-identity-clears-counters', 'outgoing-word-migration-blocked',
        'second-complete-word', 'explicit-complete-zero', 'explicit-complete-all-ones',
        *[name for name, _, _ in ADMISSION], 'only-migratable-rejected',
        'default-off-v1-source', 'legacy-byte-v1-source',
        'default-off-v1-restored', 'legacy-byte-v1-restored',
        'default-off-source-to-word-rejected', 'legacy-byte-source-to-word-rejected',
        'word-savevm-rejected', 'word-loadvm-v1-rejected',
        'all-owned-processes-reaped-without-forced-cleanup',
    ]
    try:
        r = WordRig(args, args.out / 'component', machine=configured_word(WORD_A))
        try:
            initial = pure(r, WORD_A)
            assert all(initial[k] == 0 for k in COUNTERS)
            report['mapping'] = mapping(r, True)
            report['first_read'] = read_word(r, WORD_A)
            checks.append('complete-word-read-and-count')
            report['access_rejections'] = [reject_access(r, *case) for case in ACCESS]
            report['preserved_read_after_rejections'] = read_word(r, WORD_A)
            checks.append('invalid-width-offset-and-write-rejections')
            report['unmapped'] = [unmapped(r, address) for address in
                                  (GUARD_BASE - 1, GUARD_BASE + GUARD_SIZE,
                                   0x00784300, legacy.SLOPE_ADDRESS,
                                   legacy.SLOPE_ADDRESS + 3)]
            checks.append('slope-and-neighbors-unmapped')
            report['immutable_properties'] = immutability(r)
            checks.append('all-properties-immutable')
            r.monitor('system_reset')
            reset = pure(r, WORD_A)
            assert all(reset[k] == 0 for k in COUNTERS)
            assert mapping(r, True) == report['mapping']
            report['reset_read'] = read_word(r, WORD_A)
            checks.append('reset-preserves-identity-clears-counters')
            before = snapshot(r)
            response = r.raw_monitor('migrate', file_channels(args.out / 'forbidden-word.mig'))
            assert 'return' not in response and BLOCKED in response.get('error', {}).get('desc', ''), response
            assert snapshot(r) == before
            report['outgoing_rejection'] = response
            checks.append('outgoing-word-migration-blocked')
        finally:
            r.close()
        for name, word in [('second-complete-word', WORD_B),
                           ('explicit-complete-zero', 0),
                           ('explicit-complete-all-ones', 0xffffffff)]:
            r = WordRig(args, args.out / name, machine=configured_word(word))
            try:
                state = pure(r, word)
                assert all(state[k] == 0 for k in COUNTERS)
                read_word(r, word)
                checks.append(name)
            finally:
                r.close()
        report['admission_rejections'] = []
        for name, suffix, message in ADMISSION:
            report['admission_rejections'].append(startup_rejected(
                args, args.out, name, BASE_MACHINE + ',' + suffix, message))
            checks.append(name)
        report['only_migratable'] = startup_rejected(
            args, args.out, 'only-migratable-rejected', configured_word(WORD_A),
            BLOCKED, only_migratable=True)
        checks.append('only-migratable-rejected')
        disk = args.out / 'snapshots.qcow2'
        proc = subprocess.run([args.qemu_img, 'create', '-f', 'qcow2', str(disk), '1M'],
                              capture_output=True, text=True, timeout=30)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        report['snapshot_image_create'] = {'exit': proc.returncode, 'child_reaped': True}
        streams = {}
        for label, pair in [('default-off', None), ('legacy-byte', legacy.A)]:
            path, saved = source_stream(args, args.out, label + '-source', pair,
                                        disk=disk if pair is None else None)
            streams[label] = (path, pair)
            report[label + '_source'] = saved
            checks.append(label + '-v1-source')
        for label, (stream, pair) in streams.items():
            report[label + '_restore'] = receive_legacy(
                args, args.out, label + '-receiver', pair, stream)
            checks.append(label + '-v1-restored')
            report[label + '_word_rejection'] = incoming_word_rejected(
                args, args.out, label + '-word-incoming', stream)
            checks.append(label + '-source-to-word-rejected')
        r = WordRig(args, args.out / 'snapshot-rejections',
                    machine=configured_word(WORD_A), disk=disk)
        try:
            before = pure(r, WORD_A)
            answer = r.monitor('human-monitor-command', {'command-line': 'savevm qfprom-word'})
            assert BLOCKED in answer, answer
            assert snapshot(r) == before
            report['savevm_rejection'] = answer
            checks.append('word-savevm-rejected')
            answer = r.monitor('human-monitor-command', {'command-line': 'loadvm qfprom-off'})
            assert answer and (BLOCKED in answer or BLOCKED in r.stderr()), (answer, r.stderr())
            assert_binding(snapshot(r), WORD_A)
            report['loadvm_rejection'] = {'hmp_response': answer,
                                         'unrelated_ram_unchanged_claimed': False}
            checks.append('word-loadvm-v1-rejected')
        finally:
            r.close()
        if args.legacy_qemu:
            report['legacy_binary_before'] = identity(args.legacy_qemu)
            assert report['legacy_binary_before']['sha256'] != binary_before['sha256']
            for label, (stream, pair) in streams.items():
                returned = args.out / (label + '-genuine-old-return.mig')
                old = receive_legacy(args, args.out, label + '-genuine-old', pair,
                                     stream, binary=args.legacy_qemu, export=returned)
                current = receive_legacy(args, args.out, label + '-old-to-current',
                                         pair, returned)
                rejected = incoming_word_rejected(args, args.out,
                                                   label + '-old-to-word', returned)
                comparisons.append({'mode': label, 'current_to_old_and_export': old,
                                    'genuine_old_to_current': current,
                                    'genuine_old_to_word_rejected': rejected})
            assert len(comparisons) == 2
            report['legacy_binary_after'] = identity(args.legacy_qemu)
            assert report['legacy_binary_after'] == report['legacy_binary_before']
        report['processes'] = verify_cleanup(args.out)
        expected_processes = {
            'component', 'second-complete-word', 'explicit-complete-zero',
            'explicit-complete-all-ones', 'only-migratable-rejected',
            'default-off-source', 'legacy-byte-source',
            'default-off-receiver', 'legacy-byte-receiver',
            'default-off-word-incoming', 'legacy-byte-word-incoming',
            'snapshot-rejections',
        } | {name for name, _, _ in ADMISSION}
        if args.legacy_qemu:
            expected_processes |= {
                mode + suffix
                for mode in ('default-off', 'legacy-byte')
                for suffix in ('-genuine-old', '-old-to-current', '-old-to-word')
            }
        assert {row['fixture'] for row in report['processes']} == expected_processes
        assert len(report['processes']) == len(expected_processes)
        report['expected_qemu_process_count'] = len(expected_processes)
        for row in report['processes']:
            assert row['counters']['cont'] == row['counters']['ram'] == 0, row
            assert row['actually_waited_and_reaped'] and row['wait_calls'], row
            assert not row['forced_kill'] and not row['forced_terminate'], row
            assert not row['signals_to_preexisting_processes'], row
            assert not row['irq_events'], row
        checks.append('all-owned-processes-reaped-without-forced-cleanup')
        assert len(checks) == len(set(checks)) == len(expected)
        assert set(checks) == set(expected), (checks, expected)
        report['binary_after'] = identity(args.qemu)
        report['test_after'] = identity(Path(__file__).resolve())
        assert report['binary_after'] == binary_before and report['test_after'] == self_before
        assert sha(helper) == TRANSPORT_SHA and sha(retained) == LEGACY_FIXTURE_SHA
        report['passed'] = True
    except BaseException:
        report['error'] = traceback.format_exc()
        try:
            report['processes'] = verify_cleanup(args.out)
        except BaseException:
            report['cleanup_error'] = traceback.format_exc()
    finally:
        report['expected_check_count'] = len(expected)
        report['check_count'] = len(checks)
        report['expected_access_rejections'] = len(ACCESS)
        report['legacy_comparison_count'] = len(comparisons)
        report['genuine_legacy_binary_tested'] = args.legacy_qemu is not None
        report['runtime_seconds'] = time.monotonic() - started
        put_json(args.out / 'result.json', report)
    print(json.dumps({'passed': report['passed'], 'checks': len(checks),
                      'legacy_comparisons': len(comparisons),
                      'result': str(args.out / 'result.json')}))
    return 0 if report['passed'] else 1

if __name__ == '__main__':
    raise SystemExit(main())
