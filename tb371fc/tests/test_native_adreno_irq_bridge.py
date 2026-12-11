#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check that Python callback failures reach the actual pinned C++ decoder.

These authored host callbacks only exercise FFI error propagation and poisoned
retry refusal. They do not provide a register model or a GPU success result.
The live MMIO consumer checks remain in test_adreno_a650_native_ring_fence.py.
"""
import argparse
import json
from pathlib import Path
import unittest

from test_adreno_a650_native_ring_fence import NativeIrqBridge

LIBRARY = None


class CallbackFailures(unittest.TestCase):
    def assert_poisoned(self, irq, first, calls):
        self.assertEqual(first['return_code'], 0x2ca)  # host kIOReturnIOError
        self.assertEqual(irq.callback_error, 'OSError')
        before = list(calls)
        retry = irq.handle()
        self.assertEqual(retry['return_code'], 0x2d8)  # host kIOReturnNotReady
        self.assertEqual({k: v for k, v in retry.items() if k != 'return_code'},
                         dict(flags=0, status=0, unknown=0, cp_status=0, protect_status=0))
        self.assertEqual(calls, before)

    def test_mask_read_exception_is_an_io_error(self):
        calls = []

        def read(reg):
            calls.append(('read', reg))
            raise OSError('authored unavailable read callback')

        def write(reg, value):
            calls.append(('write', reg, value))

        irq = NativeIrqBridge(LIBRARY, read, write)
        try:
            status, programmed = irq.program_mask()
            self.assertEqual(programmed, 0)
            self.assertEqual(calls, [('write', 0x38, 64021058), ('read', 0x38)])
            self.assert_poisoned(irq, {'return_code': status}, calls)
        finally:
            irq.close()

    def test_clear_write_exception_is_an_io_error(self):
        calls = []

        def read(reg):
            calls.append(('read', reg))
            self.assertEqual(reg, 0x201)
            return 0x200

        def write(reg, value):
            calls.append(('write', reg, value))
            raise OSError('authored unavailable write callback')

        irq = NativeIrqBridge(LIBRARY, read, write)
        try:
            first = irq.handle()
            self.assertEqual(calls, [('read', 0x201), ('write', 0x37, 0x200)])
            self.assert_poisoned(irq, first, calls)
        finally:
            irq.close()

    def test_barrier_readback_exception_is_an_io_error(self):
        calls = []
        reads = 0

        def read(reg):
            nonlocal reads
            calls.append(('read', reg))
            self.assertEqual(reg, 0x201)
            reads += 1
            if reads == 1:
                return 0x200
            raise OSError('authored unavailable ordered readback')

        def write(reg, value):
            calls.append(('write', reg, value))

        irq = NativeIrqBridge(LIBRARY, read, write)
        try:
            first = irq.handle()
            self.assertEqual(calls, [
                ('read', 0x201), ('write', 0x37, 0x200), ('read', 0x201)])
            self.assert_poisoned(irq, first, calls)
        finally:
            irq.close()


def main():
    global LIBRARY
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--irq-bridge', required=True, type=Path)
    parser.add_argument('--out', required=True, type=Path)
    args = parser.parse_args()
    LIBRARY = args.irq_bridge.resolve(strict=True)
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(CallbackFailures)
    names = [case.id().rsplit('.', 1)[-1] for case in suite]
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    summary = dict(passed=result.wasSuccessful(), tests=names, tests_run=result.testsRun,
                   failures=len(result.failures), errors=len(result.errors),
                   skipped=len(result.skipped))
    args.out.write_text(json.dumps(summary, sort_keys=True) + '\n')
    return 0 if result.wasSuccessful() else 1


if __name__ == '__main__':
    raise SystemExit(main())
