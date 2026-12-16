#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check that the SQE event-timestamp inspector claims only what it read.

The images here are authored for the test; no firmware is involved.
"""
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import inspect_a650_sqe_event_ts as inspector  # noqa: E402

ADDR, REGDATA, DATA = 29, 30, 31
NOP = 0x01000000


def op(top, a, b, imm):
    return top << 27 | a << 21 | b << 16 | imm


def mov(dst, imm, shift=0):
    return op(17, shift, dst, imm)


def cwrite(reg, offset, base=0):
    return op(21, base, reg, offset)


def cread(reg, offset, base=0):
    return op(23, base, reg, offset)


def alu(kind, dst, src, imm):
    return op(kind, src, dst, imm)


EVENT_CMD = mov(ADDR, 0xe7, 24)


def routine(start):
    """The throttle, as the inspector's docstring describes it."""
    read = start + 3
    return [
        mov(1, 0x908), mov(2, 0x2a), mov(3, 0x909),
        cread(10, 0x3b),
        cwrite(1, 0x24), cwrite(2, 0x25), cwrite(3, 0x27),
        alu(10, 5, REGDATA, 12), alu(5, 5, 5, 0xf),
        19 << 27 | 5 << 21 | 10 << 16 | 5 << 11 | 1,
        alu(16, 9, 5, 4),
        50 << 26 | 9 << 21 | 2 << 16 | (read - (start + 11)) & 0xffff, NOP,
        cwrite(0, 0x33), 52 << 26, alu(6, 4, 4, 0x10),
    ]


def image(extra=()):
    """Version word, the caller, optional extra instructions, the routine."""
    extra = list(extra)
    start = 7 + len(extra)
    code = [0x01000001,
            cwrite(0, 0x32), alu(6, 4, 4, 8),
            53 << 26 | start, NOP,
            EVENT_CMD, alu(6, DATA, 4, 5)] + extra + routine(start)
    return struct.pack('<%dI' % (len(code) + 1), 0, *code)


class InspectorTest(unittest.TestCase):
    def test_complete_image_reports_its_scope(self):
        result, complete = inspector.report(image())
        self.assertTrue(complete, result)
        self.assertEqual(result['found']['routine'], '0x7')
        self.assertEqual(result['found']['event_cmd_write'], '0x6')
        self.assertIn('base $00', result['scope'])
        self.assertEqual(result['undetermined']['event_cmd_writes_without_an_immediate'], [])
        # The one timestamp write: its immediate field is known, its final value is not.
        self.assertEqual(result['found']['event_cmd_immediates_ored_into_a_register'],
                         {'0x6': {'register': 4, 'immediate': '0x5'}})
        self.assertEqual(result['undetermined']['event_cmd_final_values_with_a_register_operand'], ['0x6'])
        self.assertEqual(result['undetermined']['control_accesses_through_a_base_register'], 0)
        self.assertTrue(result['undetermined']['not_searched'])

    def test_register_sourced_event_cmd_is_undetermined_not_cleared(self):
        from_register = 19 << 27 | 6 << 21 | 7 << 16 | DATA << 11 | 1
        result, complete = inspector.report(image([EVENT_CMD, from_register]))
        self.assertTrue(complete, result)
        self.assertEqual(result['undetermined']['event_cmd_writes_without_an_immediate'], ['0x8'])
        self.assertNotIn('0x8', result['found']['event_cmd_whole_immediates'])

    def test_or_into_a_register_gives_an_immediate_field_not_a_value(self):
        # $07 may already hold TS_WRITE or bit 4; only the field 0x1 is read.
        result, complete = inspector.report(image([EVENT_CMD, alu(6, DATA, 7, 1)]))
        self.assertTrue(complete, result)
        self.assertNotIn('0x8', result['found']['event_cmd_whole_immediates'])
        self.assertEqual(result['found']['event_cmd_immediates_ored_into_a_register']['0x8'],
                         {'register': 7, 'immediate': '0x1'})
        self.assertIn('0x8', result['undetermined']['event_cmd_final_values_with_a_register_operand'])
        result, complete = inspector.report(image([EVENT_CMD, alu(6, DATA, 7, 0x11)]))
        self.assertFalse(complete)
        self.assertIn('ORs an immediate with TS_WRITE or bit 4', result['missing'])

    def test_second_immediate_timestamp_write_is_refused(self):
        result, complete = inspector.report(image([EVENT_CMD, alu(6, DATA, 0, 5)]))
        self.assertFalse(complete)
        self.assertIn('whole immediate has TS_WRITE or bit 4', result['missing'])

    def test_based_control_access_is_counted_not_resolved(self):
        result, complete = inspector.report(image([cwrite(0, 0x33, base=6), cread(8, 0x3b, base=6)]))
        self.assertTrue(complete, result)
        self.assertEqual(result['undetermined']['control_accesses_through_a_base_register'], 2)

    def test_base_update_form_with_base_zero_still_counts(self):
        # Bit 14 updates the base register; with $00 the access still happens.
        for extra, kind in ((cwrite(0, 0x4033), 'write'), (cread(8, 0x403b), 'read')):
            result, complete = inspector.report(image([extra]))
            self.assertFalse(complete, kind)
            self.assertIn('one $00-based 0x033 write and one 0x03b read', result['missing'])

    def test_reselected_address_ends_the_event_cmd_association(self):
        other = mov(ADDR, 0xe8, 24)
        result, complete = inspector.report(image([cwrite(0, 0x32), EVENT_CMD, other, alu(6, DATA, 0, 9)]))
        self.assertTrue(complete, result)
        self.assertTrue(result['found']['cache_flush_increments'][1]['reaches_event_cmd']
                        .startswith('undetermined: a $data write'))
        self.assertNotIn('0xa', result['found']['event_cmd_whole_immediates'])
        # A TS_WRITE-looking value sent elsewhere is not an EVENT_CMD write either.
        result, complete = inspector.report(image([EVENT_CMD, other, alu(6, DATA, 0, 5)]))
        self.assertTrue(complete, result)

    def test_bit3_consumption_is_claimed_only_where_it_is_the_write(self):
        result, complete = inspector.report(image([cwrite(0, 0x32), EVENT_CMD, alu(6, DATA, 0, 9)]))
        self.assertTrue(complete, result)
        via_register, direct = result['found']['cache_flush_increments']
        self.assertTrue(via_register['reaches_event_cmd'].startswith('undetermined'))
        self.assertTrue(direct['reaches_event_cmd'].startswith('yes'))
        result, complete = inspector.report(image([cwrite(0, 0x32), NOP, NOP, NOP]))
        self.assertFalse(complete)
        self.assertIn('0x032 write at PC 0x7', result['missing'])

    def test_truncated_input_is_diagnosed(self):
        whole = image()
        for size in range(len(whole)):
            result, complete = inspector.report(whole[:size])
            self.assertFalse(complete, size)
            self.assertTrue(result['missing'], size)
        self.assertIn('whole instruction words', inspector.report(whole[:9])[0]['missing'])
        self.assertEqual(inspector.report(whole[:-4])[0]['missing'], 'the image ends before PC 0x16')
        # The caller is the image's last word: its EVENT_CMD write is cut off.
        words = list(struct.unpack('<%dI' % (len(whole) // 4), whole))
        tail = words[:4] + [NOP] * 4 + words[8:] + [53 << 26 | 7]
        result, complete = inspector.report(struct.pack('<%dI' % len(tail), *tail))
        self.assertFalse(complete)
        self.assertEqual(result['missing'], 'the image ends before PC 0x19')


if __name__ == '__main__':
    unittest.main()
