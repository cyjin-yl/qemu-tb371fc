#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Find the event-timestamp throttle in an A650 SQE image.

Reads one externally supplied a650_sqe.fw (none is in this repository) and
checks, by instruction shape rather than by fixed PC, the sequence that
docs/a650-sqe-event-ts-throttle.md describes:

- among control accesses with base register $00, control 0x033 is written
  once and control 0x03b is read once, in one routine, and neither is
  touched otherwise;
- that routine selects CP_SQE_STAT index 0x2a, adds bits 15:12 of the data
  to control 0x03b and loops back to the 0x03b read unless the sum is below 4;
- its return's delay slot sets bit 4 in the register that its only direct
  caller then ORs with EVENT | TS_WRITE into EVENT_CMD;
- no EVENT_CMD write of a whole immediate has TS_WRITE or bit 4, and among
  those that OR an immediate into a register, that one alone has either bit
  in its immediate field;
- each $00-based write of control 0x032 is followed, within three
  instructions, by an OR that sets bit 3.

What it cannot decide is reported under "undetermined", not assumed:

- control accesses through a non-zero base register, whose target depends
  on a run-time value;
- the final value of an EVENT_CMD write with a register operand: the
  immediate field of an OR is read, the bits the register brings are not,
  and a write with no immediate is not read at all;
- EVENT_CMD writes that do not load $addr with an immediate 0xe7 << 24, or
  that come past the delay slot of a branch, call or return following that
  load, and calls
  or jumps through a computed target, none of which it looks for;
- whether an OR next to a 0x032 write reaches an EVENT_CMD write, unless it
  is that write.

It prints the PCs it found with the file's size, SHA-256 and version word,
and exits non-zero if a shape is missing or the image ends inside one. This
is static reading of one image over the forms named above: it shows what
that microcode does, not what the hardware returns, and it is not a proof
about every path in the image.
"""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys

ADDR, USRADDR, REGDATA, DATA = 29, 30, 30, 31  # $30 reads as $regdata
EVENT_CMD, STAT_ADDR, STAT_DATA, STAT_INDEX = 0xe7, 0x908, 0x909, 0x2a
REG_WRITE_ADDR, REG_WRITE, REG_READ_ADDR = 0x24, 0x25, 0x27
OR, AND, USHR, CMP = 6, 5, 10, 16


def fields(word):
    return word >> 27, word >> 21 & 31, word >> 16 & 31, word & 0xffff


def control(word, kind):
    """(register, offset) of a cwrite/cread with base $00, else None.

    Bit 14 asks for the base to be updated; with base $00 that is discarded
    and the access still goes to the 12-bit offset, so it counts here. Bits
    13:12 make a write take more words after the first and are invalid on a
    read. Bit 15 selects a different instruction.
    """
    top, base, reg, imm = fields(word)
    if base or imm & 0x8000:
        return None
    if top == 21 or top == 23 and not imm & 0x3000:
        return (reg, imm & 0xfff) if (top == 21) == (kind == 'write') else None
    return None


def written(word):
    """Registers an instruction may write, or None where the next
    instruction is not simply the following one (or the word is not one
    this script decodes)."""
    top, a, b, imm = fields(word)
    if not top:
        return set() if word & 0x01000000 else None
    if top <= 18:
        return {b}
    if top == 19:
        return {word >> 11 & 31}
    if top <= 23:
        return ({b} if top >= 22 else set()) | ({a} if imm & 0x4000 else set())
    return None


def alu_imm(word, op):
    """(dst, src, imm) of an immediate ALU instruction, else None."""
    top, src, dst, imm = fields(word)
    return (dst, src, imm) if top == op else None


def mov(word):
    """(dst, value) of a mov, else None."""
    top, shift, dst, imm = fields(word)
    return (dst, imm << shift) if top == 17 else None


def inspect(code):
    def need(ok, what):
        if not ok:
            raise ValueError(what)

    def at(pc):
        need(0 <= pc < len(code), 'the image ends before PC 0x%x' % pc)
        return code[pc]

    def sites(offset, kind):
        return [pc for pc, w in enumerate(code)
                if (c := control(w, kind)) and c[1] == offset]

    def find(start, stop, test, what):
        for pc in range(start, min(stop, len(code))):
            if (hit := test(code[pc])) is not None and hit is not False:
                return pc, hit
        raise ValueError(what)

    incr, count = sites(0x33, 'write'), sites(0x3b, 'read')
    need(len(incr) == 1 and len(count) == 1, 'one $00-based 0x033 write and one 0x03b read')
    need(not sites(0x33, 'read') and not sites(0x3b, 'write'), 'no other $00-based 0x033/0x03b use')
    read, write = count[0], incr[0]
    need(read < write < read + 20, 'the 0x033 write follows the 0x03b read')
    counter = control(code[read], 'read')[0]

    start, _ = find(max(read - 4, 0), read, lambda w: mov(w) and mov(w)[1] == STAT_ADDR,
                    'the routine loads CP_SQE_STAT_ADDR')
    loaded = {mov(w)[1]: mov(w)[0] for w in code[start:read] if mov(w)}
    need({STAT_ADDR, STAT_INDEX, STAT_DATA} <= set(loaded), 'the routine loads 0x908, 0x2a and 0x909')
    body = code[read:write]
    for offset, value in ((REG_WRITE_ADDR, STAT_ADDR), (REG_WRITE, STAT_INDEX), (REG_READ_ADDR, STAT_DATA)):
        need(any(control(w, 'write') == (loaded[value], offset) for w in body),
             'control 0x%x takes 0x%x inside the loop' % (offset, value))
    shift, (field, _, _) = find(read, write, lambda w: (a := alu_imm(w, USHR)) and a[1:] == (REGDATA, 12) and a,
                                'bits 15:12 of the status word')
    find(shift, write, lambda w: alu_imm(w, AND) == (field, field, 0xf), 'the four-bit mask')
    find(shift, write, lambda w: w == (19 << 27 | field << 21 | counter << 16 | field << 11 | 1) or
         w == (19 << 27 | counter << 21 | field << 16 | field << 11 | 1), 'field + control 0x03b')
    compare, (flags, _, _) = find(shift, write, lambda w: (a := alu_imm(w, CMP)) and a[1:] == (field, 4) and a,
                                  'the comparison with 4')
    branch = compare + 1
    need(at(branch) == (50 << 26 | flags << 21 | 2 << 16 | (read - branch) & 0xffff),
         'loop back to the 0x03b read unless the sum is below 4')
    need(branch + 2 == write and at(write + 1) >> 26 == 52, 'count, then return')
    slot = alu_imm(at(write + 2), OR)
    need(slot and slot[0] == slot[1] and slot[2] == 0x10, 'the return sets bit 4 in its delay slot')
    command = slot[0]

    callers = [pc for pc, w in enumerate(code) if w == (53 << 26 | start)]
    need(len(callers) == 1, 'one direct caller')
    need(not any(w >> 26 in (48, 49, 50, 51) and start < pc + struct.unpack('<h', struct.pack('<H', w & 0xffff))[0]
                 <= write + 2 and not start <= pc <= write + 2 for pc, w in enumerate(code)),
         'no relative branch enters the routine from outside')
    issue = callers[0] + 2
    need(mov(at(issue)) == (ADDR, EVENT_CMD << 24) and alu_imm(at(issue + 1), OR) == (DATA, command, 5),
         'the caller issues EVENT_CMD with EVENT | TS_WRITE next')

    # Every $data write that follows an immediate EVENT_CMD selection in
    # straight-line code, until $addr may change or control leaves the line.
    exact, ored, unresolved, cut = {}, {}, [], []
    for select, w in enumerate(code):
        if mov(w) != (ADDR, EVENT_CMD << 24) or w >> 26 & 1:
            continue
        stop = len(code)
        for pc in range(select + 1, len(code) + 1):
            if pc >= stop:
                cut.append(select)
                break
            targets = written(code[pc])
            if targets is None:
                # A branch, call or return still runs the next instruction.
                if stop == len(code) and 48 <= code[pc] >> 26 <= 53:
                    stop = min(pc + 2, stop)
                    continue
                cut.append(select)
                break
            if targets & {ADDR, USRADDR}:
                break
            if DATA not in targets:
                continue
            w, value, merged = code[pc], mov(code[pc]), alu_imm(code[pc], OR)
            if w >> 26 & 1:
                unresolved.append(pc)
            elif value:
                exact[pc] = value[1]
            elif merged and not merged[1]:
                exact[pc] = merged[2]
            elif merged:
                ored[pc] = merged[1:]
            else:
                unresolved.append(pc)
    need(not any(v & 0x14 for v in exact.values()),
         'no EVENT_CMD write of a whole immediate has TS_WRITE or bit 4')
    need({pc: v for pc, v in ored.items() if v[1] & 0x14} == {issue + 1: (command, 5)},
         'no other EVENT_CMD write ORs an immediate with TS_WRITE or bit 4 into a register')

    flushes = []
    for pc in sites(0x32, 'write'):
        value_at, hit = find(pc + 1, pc + 4, lambda w: (a := alu_imm(w, OR)) and a[2] & 8 and a,
                             'an OR setting bit 3 within three instructions of the 0x032 write at PC 0x%x' % pc)
        need(hit[0] in (command, DATA), 'bit 3 goes to the command register or to $data')
        flushes.append({'increment': hex(pc), 'bit3': hex(value_at), 'reaches_event_cmd':
                        'yes: it is an EVENT_CMD write' if value_at in exact or value_at in ored else
                        'undetermined: a $data write not shown to go to EVENT_CMD' if hit[0] == DATA else
                        'undetermined: set in the command register, path to a write not traced'})
    need(flushes, 'a $00-based 0x032 write')
    indexed = [pc for pc, w in enumerate(code) if w >> 27 in (21, 23) and not w & 0x8000 and w >> 21 & 31]
    found = {'routine': start, 'count_read': read, 'loop_branch': branch, 'increment_write': write,
             'bit4_delay_slot': write + 2, 'caller': callers[0], 'event_cmd_write': issue + 1}
    return {
        'found': {**{k: hex(v) for k, v in found.items()}, 'command_register': command,
                  'event_cmd_whole_immediates': {hex(pc): hex(v) for pc, v in exact.items()},
                  'event_cmd_immediates_ored_into_a_register': {
                      hex(pc): {'register': v[0], 'immediate': hex(v[1])} for pc, v in ored.items()},
                  'cache_flush_increments': flushes},
        'scope': 'control accesses with base $00; $data writes that follow an immediate $addr = 0xe7 << 24 '
                 'in straight-line code, up to the delay slot of the first branch, call or return; '
                 'direct calls and relative branches',
        'undetermined': {
            'event_cmd_final_values_with_a_register_operand': sorted(hex(pc) for pc in ored),
            'event_cmd_writes_without_an_immediate': [hex(pc) for pc in unresolved],
            'event_cmd_selections_not_followed_past_control_flow': [hex(pc) for pc in cut],
            'control_accesses_through_a_base_register': len(indexed),
            'not_searched': ['EVENT_CMD writes through a computed $addr',
                             'EVENT_CMD writes past the delay slot of a branch, call or return that follows the selection',
                             'computed call or jump targets'],
        },
    }


def report(data):
    """The JSON-ready report for one image's bytes, and whether it is complete."""
    result = {'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
    if len(data) < 12 or len(data) % 4:
        result['missing'] = 'an SQE image: a skipped dword, a version word and whole instruction words'
        return result, False
    code = struct.unpack('<%dI' % (len(data) // 4 - 1), data[4:])
    result['version'] = hex(code[0])
    try:
        result.update(inspect(code))
    except ValueError as missing:
        result['missing'] = str(missing)
    return result, 'missing' not in result


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('sqe', type=Path)
    result, complete = report(parser.parse_args().sqe.read_bytes())
    print(json.dumps(result, indent=2))
    return 0 if complete else 1


if __name__ == '__main__':
    sys.exit(main())
