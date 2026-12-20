#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Find the event-timestamp throttle in an A650 SQE image.

Reads one externally supplied a650_sqe.fw (none is in this repository) and
checks, by instruction shape rather than by fixed PC, the protocol that
docs/a650-sqe-event-ts-throttle.md describes:

- control 0x033 is written once and control 0x03b is read once, in one
  routine, and neither is touched anywhere else;
- that routine selects CP_SQE_STAT index 0x2a, adds bits 15:12 of the data
  to control 0x03b and loops back to the 0x03b read unless the sum is below 4;
- its return's delay slot sets bit 4 in the register that its only caller
  then writes to EVENT_CMD together with TS_WRITE;
- every write of control 0x032 is followed by EVENT_CMD bit 3, the pairing
  Mesa documents as CACHE_FLUSH_PEND_DECR.

It prints the PCs it found with the file's size, SHA-256 and version word,
and exits non-zero if any shape is missing. This is static reading of one
image: it shows what the microcode expects, not what the hardware returns.
"""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys

ADDR, REGDATA, DATA = 29, 30, 31
EVENT_CMD, STAT_ADDR, STAT_DATA, STAT_INDEX = 0xe7, 0x908, 0x909, 0x2a
REG_WRITE_ADDR, REG_WRITE, REG_READ_ADDR = 0x24, 0x25, 0x27
OR, AND, USHR, CMP = 6, 5, 10, 16


def fields(word):
    return word >> 27, word >> 21 & 31, word >> 16 & 31, word & 0xffff


def control(word, kind):
    """(register, offset) of a cwrite/cread with base $00, else None."""
    top, base, reg, imm = fields(word)
    if top == (21 if kind == 'write' else 23) and not base and not imm & 0xf000:
        return reg, imm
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

    def sites(offset, kind):
        return [pc for pc, w in enumerate(code)
                if (c := control(w, kind)) and c[1] == offset]

    def find(start, stop, test, what):
        for pc in range(start, min(stop, len(code))):
            if (hit := test(code[pc])) is not None and hit is not False:
                return pc, hit
        raise ValueError(what)

    incr, count = sites(0x33, 'write'), sites(0x3b, 'read')
    need(len(incr) == 1 and len(count) == 1, 'one 0x033 write and one 0x03b read')
    need(not sites(0x33, 'read') and not sites(0x3b, 'write'), 'no other 0x033/0x03b use')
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
    need(code[branch] == (50 << 26 | flags << 21 | 2 << 16 | (read - branch) & 0xffff),
         'loop back to the 0x03b read unless the sum is below 4')
    need(branch + 2 == write and code[write + 1] >> 26 == 52, 'count, then return')
    slot = alu_imm(code[write + 2], OR)
    need(slot and slot[0] == slot[1] and slot[2] == 0x10, 'the return sets bit 4 in its delay slot')
    command = slot[0]

    callers = [pc for pc, w in enumerate(code) if w == (53 << 26 | start)]
    need(len(callers) == 1, 'one caller')
    need(not any(w >> 26 in (48, 49, 50, 51) and start < pc + struct.unpack('<h', struct.pack('<H', w & 0xffff))[0]
                 <= write + 2 and not start <= pc <= write + 2 for pc, w in enumerate(code)),
         'no branch enters the routine from outside')
    issue = callers[0] + 2
    need(mov(code[issue]) == (ADDR, EVENT_CMD << 24) and alu_imm(code[issue + 1], OR) == (DATA, command, 5),
         'the caller issues EVENT_CMD with EVENT | TS_WRITE next')

    events = []
    for pc, w in enumerate(code):
        if mov(w) != (ADDR, EVENT_CMD << 24):
            continue
        at, hit = find(pc + 1, pc + 4, lambda w: fields(w)[2] == DATA and (alu_imm(w, OR) or mov(w)) or
                       (w >> 27 == 19 and w >> 11 & 31 == DATA and ('register',)) or None, 'an EVENT_CMD value')
        events.append((at, 'register' if hit[0] == 'register' else hit[-1]))
    need([e for e in events if e[1] != 'register' and e[1] & 0x14] == [(issue + 1, 5)],
         'no other EVENT_CMD has TS_WRITE or bit 4')

    flushes = []
    for pc in sites(0x32, 'write'):
        at, hit = find(pc + 1, pc + 4, lambda w: (a := alu_imm(w, OR)) and a[2] & 8 and a,
                       'EVENT_CMD bit 3 after each 0x032 write')
        need(hit[0] in (command, DATA), 'bit 3 goes to the EVENT_CMD value')
        flushes.append({'increment': hex(pc), 'bit3': hex(at)})
    need(flushes, 'a 0x032 write')
    found = {'routine': start, 'count_read': read, 'loop_branch': branch, 'increment_write': write,
             'bit4_delay_slot': write + 2, 'caller': callers[0], 'event_cmd_write': issue + 1}
    return {**{k: hex(v) for k, v in found.items()}, 'command_register': command,
            'event_cmd_writes': {hex(pc): v if v == 'register' else hex(v) for pc, v in events},
            'cache_flush_pairs': flushes}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('sqe', type=Path)
    data = parser.parse_args().sqe.read_bytes()
    if len(data) < 12 or len(data) % 4:
        sys.exit('not an SQE image')
    code = struct.unpack('<%dI' % (len(data) // 4 - 1), data[4:])
    result = {'size': len(data), 'sha256': hashlib.sha256(data).hexdigest(), 'version': hex(code[0])}
    try:
        result['found'] = inspect(code)
    except ValueError as missing:
        result['missing'] = str(missing)
    print(json.dumps(result, indent=2))
    return 'missing' in result


if __name__ == '__main__':
    sys.exit(main())
