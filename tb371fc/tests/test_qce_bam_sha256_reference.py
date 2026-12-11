#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""QS01 real QTest DMA/SHA256 contracts; no firmware or normal guest.

Authored descriptors/page tables/messages, independent hashlib results, real
GIC304 pending, and paused migration. Source review is not a passing execution.
The existing transport owns and reaps only the processes it creates.
"""
import argparse
from copy import copy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import struct
import time
import traceback

from qce_bam_test_transport import Rig, file_channels, put_json, sha, verify_cleanup

if not __debug__:
    raise SystemExit("The reused transport requires assertions; do not use -O.")

TYPE = "qcom-sm8250-qce-bam-sha256"
PATH = "/machine/qce-bam-sha256"
ABI, SID = 0x51533031, 0x592
BASE, QCE = 0x01dc4000, 0x36000
APPS, CB, GICD, INTID = 0x15000000, 0x15080000, 0x17a00000, 304
TABLE, PA, VA = 0x82000000, 0x81000000, 0x10000
IN_FIFO, OUT_FIFO, INPUT, OUTPUT = 0x10000, 0x18000, 0x20000, 0x50000
CFG_BE, CFG_LE, AUTH = 0xe004b, 0xe024b, 0x30201
IV = (0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
      0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19)
P_CTRL, P_RST, P_ST, P_CLR, P_EN = 0, 4, 0x10, 0x14, 0x18
P_HEAD, P_TAIL, P_DESC, P_SIZE = 0x800, 0x818, 0x81c, 0x820
MESSAGE = b"abc"
SENTINEL = b"\xa5" * 128
DEFAULT_MACHINE = "tb371fc,ufs-enabled=off,gcc-boot-configured=off"


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def physical(iova):
    require(VA <= iova < 0x60000, "fixture IOVA outside authored mapping")
    return PA + iova - VA


def preg(index, offset):
    return 0x17000 + index * 0x1000 + offset


class ShaRig(Rig):
    def qom(self, prop):
        return self.monitor("qom-get", {"path": PATH, "property": prop})

    def get(self, address, width="l"):
        return int(self.qt(f"read{width} {address:#x}")[0], 0)

    def put(self, address, value, width="l"):
        self.qt(f"write{width} {address:#x} {value:#x}")

    def state(self):
        value = self.qom("reference-state")
        require(isinstance(value, str) and
                re.fullmatch(r"(?:[0-9a-f]{8}:){43}[0-9a-f]{16}", value),
                "malformed complete QS01 snapshot")
        return tuple(int(word, 16) for word in value.split(":"))

    def pending(self):
        return bool(self.get(GICD + 0x200 + (INTID // 32) * 4) &
                    (1 << (INTID % 32)))

    def clear_gic(self):
        self.put(GICD + 0x280 + (INTID // 32) * 4, 1 << (INTID % 32))

    def reset(self):
        self.monitor("system_reset")
        end = time.monotonic() + 5
        while True:
            state = self.state()
            if not any(state[4:]):
                break
            require(time.monotonic() < end, "reset did not clear mutable state")
            time.sleep(0.01)
        self.clear_gic()
        require(not self.pending(), "reset retained GIC304 pending")


def configure_smmu(r):
    # Three real 4KiB stage1 tables. IOVA != PA, no boot identity handoff.
    r.write_ram(TABLE, bytes(3 * 4096))
    r.put(TABLE, (TABLE + 0x1000) | 3, "q")
    r.put(TABLE + 0x1000, (TABLE + 0x2000) | 3, "q")
    for address in range(VA, 0x60000, 0x1000):
        r.put(TABLE + 0x2000 + (address >> 12) * 8,
              physical(address) | 0x443, "q")
    r.put(APPS + 0x1000, 1 << 16)       # stage1, stage2 bypass
    r.put(APPS + 0x1800, 1)             # AArch64 context
    r.put(CB + 0x10, 5 | (7 << 15))     # 48-bit PA, no SEP truncation
    r.put(CB + 0x30, 25 | (1 << 23))    # 39-bit TTBR0, TTBR1 disabled
    r.put(CB + 0x20, TABLE | (SID << 48), "q")
    r.put(CB + 0x38, 0xff)
    r.put(CB, 0x1067)
    r.put(APPS + 0x800, 0x80000000 | SID)
    r.put(APPS + 0xc00, 0)
    r.put(APPS, 0x200436)               # no CLIENTPD; unmatched faults


def configure_gic(r):
    bit = 1 << (INTID % 32)
    r.put(GICD + 0x80 + (INTID // 32) * 4,
          r.get(GICD + 0x80 + (INTID // 32) * 4) | bit)
    config = GICD + 0xc00 + (INTID // 16) * 4
    shift = (INTID % 16) * 2
    r.put(config, r.get(config) & ~(3 << shift))
    r.put(GICD + 0x100 + (INTID // 32) * 4, bit)
    r.put(GICD, r.get(GICD) | 3)
    r.clear_gic()
    require(not r.pending(), "unexpected pre-request GIC304 pending")


def program(r, length):
    # Exact single-shot sequence from common.c, including CONFIG's real mask.
    r.write(QCE + 0x100, 0)
    r.write(QCE + 0x400, CFG_BE)
    for i, value in enumerate(IV):
        r.write(QCE + 0x310 + i * 4, value)
    for i in range(4):
        r.write(QCE + 0x390 + i * 4, 0)
    for reg, value in ((0x300, AUTH), (0x304, length), (0x308, 0),
                       (0x200, 0), (0x110, length)):
        r.write(QCE + reg, value)
    r.write(QCE + 0x400, CFG_LE)


def configure_pipes(r, fifo=32760, masks=True):
    for i, address in enumerate((IN_FIFO, OUT_FIFO)):
        r.write(preg(i, P_RST), 1)
        r.write(preg(i, P_RST), 0)
        r.write(preg(i, P_DESC), address)
        r.write(preg(i, P_SIZE), fifo)
        r.write(preg(i, P_EN), 0x31)
        r.write(preg(i, P_CTRL), 0x22 if i == 0 else 0x2a)
    r.write(0x3004, 0x30 if masks else 0)


def publish(r, message=MESSAGE, input_pieces=None, output_pieces=None,
            heads=(0, 0), fifo=32760, final_flags=0x4000):
    if input_pieces is None:
        input_pieces = [(INPUT, len(message))]
    if output_pieces is None:
        output_pieces = [(OUTPUT, 128)]
    require(sum(size for _, size in input_pieces) == len(message),
            "fixture input scatter mismatch")
    require(sum(size for _, size in output_pieces) == 128,
            "fixture result scatter mismatch")
    position = 0
    for address, size in input_pieces:
        r.write_ram(physical(address), message[position:position + size])
        position += size
    for address, size in output_pieces:
        r.write_ram(physical(address), b"\xa5" * size)
    tails = []
    for index, pieces in enumerate((input_pieces, output_pieces)):
        start = IN_FIFO if index == 0 else OUT_FIFO
        offset = heads[index]
        for j, (address, size) in enumerate(pieces):
            flags = final_flags if j == len(pieces) - 1 else 0
            r.write_ram(physical(start + offset),
                        struct.pack("<IHH", address, size, flags))
            offset = (offset + 8) % fifo
        r.write(preg(index, P_TAIL), offset)
        tails.append(offset)
    return tuple(tails), input_pieces, output_pieces


def output_bytes(r, pieces):
    return b"".join(r.read_ram(physical(address), size)
                    for address, size in pieces)


def expected_dump(message):
    result = bytearray(128)
    result[:32] = hashlib.sha256(message).digest()
    result[64:68] = struct.pack(">I", len(message))
    result[96:100] = struct.pack(">I", 2)
    return bytes(result)


def successful(r, message, tails, pieces, count):
    r.write(QCE + 0x120, 5)
    require(output_bytes(r, pieces) == expected_dump(message),
            "actual DMA result differs from independent SHA256/layout")
    require(r.read(QCE + 0x100) == 2, "no actual QCE DONE")
    require(tuple(r.read(preg(i, P_HEAD)) for i in range(2)) == tails,
            "completed FIFO offsets did not reach published tails")
    require(r.state()[-1] == count and r.state()[13] == 0,
            "completion count/fault incorrect")
    require(all(r.read(preg(i, P_ST)) == 0x20 for i in range(2)),
            "EOT must come from both processed final descriptors")


def request(r, message=MESSAGE, masks=True, fifo=32760, **kwargs):
    configure_smmu(r)
    configure_gic(r)
    configure_pipes(r, fifo, masks)
    result = publish(r, message, fifo=fifo, **kwargs)
    program(r, len(message))
    return result


def no_progress(r, before, pieces, *, fault=None, expected=None):
    now = r.state()
    if fault is None:
        require(now == before, "rejected operation changed complete model state")
    else:
        changed = list(before)
        changed[13] = fault
        changed[6] = 0x4000 if fault == 1 else 1
        require(now == tuple(changed), "execution failure changed other state")
    require(output_bytes(r, pieces) == (SENTINEL if expected is None else expected),
            "unexpected result writes")
    r.clear_gic()
    require(not r.pending(), "failure fabricated GIC304 completion")


def normal_sha(r):
    tails, _, pieces = request(r)
    before = r.state()
    require(before[-1] == 0 and before[6] == before[13] == 0,
            "request completed before GO")
    require(output_bytes(r, pieces) == SENTINEL, "doorbell wrote result")
    successful(r, MESSAGE, tails, pieces, 1)
    require(r.pending(), "real GIC304 did not receive completion")


def scatter_sha(r):
    message = bytes((i * 37 + 11) & 255 for i in range(177))
    tails, _, pieces = request(
        r, message, input_pieces=[(INPUT + 0xff0, 31), (INPUT + 0x3000, 146)],
        output_pieces=[(OUTPUT + 0xff0, 48), (OUTPUT + 0x3000, 80)])
    successful(r, message, tails, pieces, 1)


def maximum_sha(r):
    message = bytes(range(256)) * 256
    tails, _, pieces = request(
        r, message, input_pieces=[(INPUT, 32760), (INPUT + 32760, 32760),
                                  (INPUT + 65520, 16)])
    successful(r, message, tails, pieces, 1)


def ring_wrap(r):
    tails, _, pieces = request(r, fifo=32)
    successful(r, MESSAGE, tails, pieces, 1)
    for i in range(2):
        r.write(preg(i, P_CLR), 0x21)
    # Advance to index3 with a real second request, then wrap through index0.
    msg2 = b"second: two scatter pieces"
    tails2, _, pieces2 = publish(
        r, msg2, input_pieces=[(INPUT, 9), (INPUT + 0x1000, len(msg2) - 9)],
        output_pieces=[(OUTPUT, 64), (OUTPUT + 0x1000, 64)],
        heads=tails, fifo=32)
    program(r, len(msg2))
    successful(r, msg2, tails2, pieces2, 2)
    require(tails2 == (24, 24), "fixture did not reach index3")
    for i in range(2):
        r.write(preg(i, P_CLR), 0x21)
    msg3 = b"wrap: final real DMA"
    tails3, _, pieces3 = publish(
        r, msg3, input_pieces=[(INPUT, 5), (INPUT + 0x1000, len(msg3) - 5)],
        output_pieces=[(OUTPUT, 32), (OUTPUT + 0x1000, 96)],
        heads=tails2, fifo=32)
    program(r, len(msg3))
    successful(r, msg3, tails3, pieces3, 3)
    require(tails3 == (8, 8), "fixture did not wrap both FIFO offsets")


def without_go(r):
    _, _, pieces = request(r)
    before = r.state()
    r.qt("clock_step 10000000")
    no_progress(r, before, pieces)
    require(before[33] == before[41] == 0, "head advanced without GO")


def pipe_gate(r):
    _, _, pieces = request(r)
    r.write(preg(0, P_CTRL), 0x20)
    before = r.state()
    r.write(QCE + 0x120, 5)
    no_progress(r, before, pieces)
    r.write(preg(0, P_CTRL), 0x22)
    r.write(preg(1, P_RST), 1)
    before = r.state()
    r.write(QCE + 0x120, 5)
    no_progress(r, before, pieces)


def rejected_mmio(r):
    _, _, pieces = request(r)
    # Values remain private/authored; failures must not mutate any state.
    cases = [(QCE + 0x400, 0xe024f, "l"), (QCE + 0x120, 1, "l"),
             (QCE + 0x100, 2, "l"), (0x3004, 0x40, "l"),
             (preg(0, P_EN), 0x80, "l"), (preg(0, P_CLR), 0x80, "l"),
             (preg(0, P_TAIL), 9, "l"), (preg(0, P_TAIL), 32760, "l"),
             (preg(0, P_TAIL), 16, "l"), (preg(0, P_DESC), 0x10008, "l"),
             (preg(0, 0x914), 1, "l"), (preg(0, P_CTRL), 0x2a, "l"),
             (0x19000, 0x22, "l"), (QCE + 0x1000, 5, "l"),
             (QCE + 0x3000, 0, "l"), (QCE, 0, "l"),
             (QCE + 0x120, 5, "b"), (QCE + 0x120, 5, "w"),
             (QCE + 0x120, 5, "q"), (QCE + 0x121, 5, "l")]
    for reg, value, width in cases:
        before = r.state()
        r.write(reg, value, width)
        no_progress(r, before, pieces)
    before = r.state()
    r.read(QCE + 0x3000)
    no_progress(r, before, pieces)


def rejected_algorithm(r):
    _, _, pieces = request(r)
    r.write(QCE + 0x400, CFG_BE)
    for reg, value in ((0x300, 0x30211), (0x300, 0x10201), (0x200, 1),
                       (0x390, 1), (0x394, 1), (0x310, IV[0] ^ 1),
                       (0x110, 0), (0x110, 65537), (0x304, 65537)):
        before = r.state()
        r.write(QCE + reg, value)
        no_progress(r, before, pieces)
    r.write(QCE + 0x400, CFG_LE)
    before = r.state()
    r.write(QCE + 0x120, 5)
    no_progress(r, before, pieces)  # BE reentry cleared the programming mask


def immutable_identity(r):
    _, _, pieces = request(r)
    for path, prop, value in (
        (PATH, "reference-state", "forged"),
        (PATH, "reference-sid", 0x598),
        (PATH, "enabled-reference", False),
        ("/machine", "qce-sha256-reference", False),
        ("/machine", "qce-sha256-reference-sid", 0x598)):
        before = r.state()
        response = r.raw_monitor("qom-set", {"path": path, "property": prop,
                                            "value": value})
        require("error" in response, "realized identity unexpectedly writable")
        no_progress(r, before, pieces)


def bad_descriptor(r, descriptor, *, index=0):
    _, _, pieces = request(r)
    address = IN_FIFO if index == 0 else OUT_FIFO
    r.write_ram(physical(address), struct.pack("<IHH", *descriptor))
    before = r.state()
    r.write(QCE + 0x120, 5)
    no_progress(r, before, pieces, fault=2)


def too_many_descriptors(r):
    configure_smmu(r)
    configure_gic(r)
    configure_pipes(r)
    for index in range(65):
        r.write_ram(physical(IN_FIFO + index * 8),
                    struct.pack("<IHH", INPUT, 1, 0x4000 if index == 64 else 0))
    r.write_ram(physical(OUT_FIFO), struct.pack("<IHH", OUTPUT, 128, 0x4000))
    r.write_ram(physical(INPUT), b"a")
    r.write_ram(physical(OUTPUT), SENTINEL)
    r.write(preg(0, P_TAIL), 65 * 8)
    r.write(preg(1, P_TAIL), 8)
    program(r, 65)
    before = r.state()
    r.write(QCE + 0x120, 5)
    no_progress(r, before, [(OUTPUT, 128)], fault=2)


def denied_admission(r, mode):
    _, _, pieces = request(r)
    if mode == "clientpd":
        r.put(APPS, r.get(APPS) | 1)
    elif mode == "disabled-context":
        r.put(CB, r.get(CB) & ~1)
    elif mode == "unmatched":
        r.put(APPS + 0x800, 0)
    elif mode == "bypass-stream":
        r.put(APPS + 0xc00, 1 << 16)
    else:
        raise AssertionError("unknown authored admission case")
    # The new query is pure: these failures must not invent SMMU fault effects.
    fault_before = (r.get(APPS + 0x48), r.get(CB + 0x58))
    before = r.state()
    r.write(QCE + 0x120, 5)
    no_progress(r, before, pieces, fault=1)
    require((r.get(APPS + 0x48), r.get(CB + 0x58)) == fault_before,
            "pure admission query changed SMMU fault state")


def dma_fault(r, mode):
    _, _, pieces = request(r)
    if mode == "descriptor-unmapped":
        va, pte, expected_fsr = IN_FIFO, 0, 2
    elif mode == "input-unmapped":
        va, pte, expected_fsr = INPUT, 0, 2
    elif mode == "output-readonly":
        va, pte, expected_fsr = OUTPUT, physical(OUTPUT) | 0x4c3, 8
    elif mode == "output-mmio":
        va, pte, expected_fsr = OUTPUT, GICD | 0x443, None
    else:
        raise AssertionError("unknown authored DMA fault case")
    r.put(TABLE + 0x2000 + (va >> 12) * 8, pte, "q")
    before = r.state()
    r.write(QCE + 0x120, 5)
    no_progress(r, before, pieces, fault=1)
    if expected_fsr is not None:
        require(r.get(CB + 0x58) & 0x1fe == expected_fsr,
                "actual DMA did not latch the expected SMMU fault")
        require(r.get(CB + 0x60, "q") == va,
                "actual SMMU fault address differs")
    # Failure is sticky; clearing STATUS or retrying GO cannot create success.
    failed = r.state()
    r.write(QCE + 0x100, 0)
    r.write(QCE + 0x120, 5)
    no_progress(r, failed, pieces)


def late_write_fault(r):
    _, _, pieces = request(r, output_pieces=[(OUTPUT, 64), (OUTPUT + 0x1000, 64)])
    r.put(TABLE + 0x2000 + ((OUTPUT + 0x1000) >> 12) * 8,
          physical(OUTPUT + 0x1000) | 0x4c3, "q")
    before = r.state()
    r.write(QCE + 0x120, 5)
    # A completed first scatter write is not rolled back on the second fault.
    wanted = expected_dump(MESSAGE)[:64] + b"\xa5" * 64
    no_progress(r, before, pieces, fault=1, expected=wanted)
    require(r.get(CB + 0x58) & 0x1fe == 8, "late output fault not real")


def irq_masks(r):
    tails, _, pieces = request(r, masks=False, final_flags=0xc000)
    r.write(QCE + 0x120, 5)
    require(output_bytes(r, pieces) == expected_dump(MESSAGE), "digest mismatch")
    require([r.read(preg(i, P_ST)) for i in range(2)] == [0x21, 0x21],
            "descriptor INT and EOT did not latch")
    require(r.read(0x3008) == 0x30 and r.read(0x3000) == 0,
            "EE mask did not separate raw and masked pipe sources")
    require(not r.pending(), "masked completion reached GIC")
    r.write(0x3004, 0x30)
    require(r.pending(), "unmask failed to assert actual GIC304")
    r.write(preg(0, P_CLR), 0x20)
    require(r.read(preg(0, P_ST)) == 1, "EOT W1C cleared INT")
    r.write(preg(0, P_EN), 0)
    r.clear_gic()
    require(r.pending(), "peer pipe5 pending was lost")
    r.write(preg(1, P_CLR), 0x21)
    r.clear_gic()
    require(not r.pending(), "disabled pipe4 still drove IRQ")
    r.write(preg(0, P_EN), 1)
    require(r.pending(), "pipe IRQ mask did not reassert retained INT")
    r.write(preg(0, P_CLR), 1)
    r.clear_gic()
    require(not r.pending() and r.read(0x3008) == 0, "W1C failed")
    require(tuple(r.read(preg(i, P_HEAD)) for i in range(2)) == tails,
            "IRQ operations changed completed offsets")


def reset_cancel(r):
    _, _, pieces = request(r)
    r.reset()
    require(output_bytes(r, pieces) == SENTINEL, "reset executed queued DMA")
    before = r.state()
    r.write(QCE + 0x120, 5)
    no_progress(r, before, pieces)
    tails, _, pieces = request(r)
    successful(r, MESSAGE, tails, pieces, 1)
    require(r.pending(), "missing pre-reset IRQ")
    result = output_bytes(r, pieces)
    r.reset()
    require(output_bytes(r, pieces) == result, "reset rewrote guest result")


def save(r, path):
    before = r.state()
    r.monitor("migrate", file_channels(path))
    done = r.migrate_wait()
    require(r.monitor("query-status")["status"] == "postmigrate", "source resumed")
    require(r.state() == before and r.count["cont"] == 0, "save consumed work")
    return {"bytes": path.stat().st_size, "sha256": sha(path), "migration": done}


def load(r, path):
    r.monitor("migrate-incoming", file_channels(path))
    done = r.migrate_wait()
    require(r.monitor("query-status")["running"] is False, "destination ran")
    require(r.count["cont"] == 0, "fixture issued cont")
    return done


def migration_case(spawn, out, label, state_kind):
    source = spawn(label + "-source")
    stream = out / (label + ".migration")
    try:
        if state_kind == "off":
            before = source.state()
            result = None
        else:
            tails, _, pieces = request(source)
            if state_kind == "completed":
                successful(source, MESSAGE, tails, pieces, 1)
            elif state_kind == "fault":
                source.put(TABLE + 0x2000 + (INPUT >> 12) * 8, 0, "q")
                source.write(QCE + 0x120, 5)
                require(source.state()[13] == 1, "missing pre-migration fault")
            before = source.state()
            result = output_bytes(source, pieces)
        evidence = save(source, stream)
    finally:
        source.close()
    dest = spawn(label + "-destination", incoming=True)
    try:
        evidence["incoming"] = load(dest, stream)
        require(dest.state() == before, "migrated full snapshot differs")
        if state_kind != "off":
            require(output_bytes(dest, pieces) == result,
                    "migration changed DMA output or replayed work")
        if state_kind == "prepared":
            require(result == SENTINEL, "prepared source already executed")
            successful(dest, MESSAGE, tails, pieces, 1)
        elif state_kind == "completed":
            require(dest.pending(), "migrated pending IRQ not connected to GIC")
            before_retry = dest.state()
            dest.write(QCE + 0x120, 5)
            require(dest.state() == before_retry, "completed request replayed")
            require(output_bytes(dest, pieces) == result, "retry wrote output")
        elif state_kind == "fault":
            no_progress(dest, before, pieces)
            dest.write(QCE + 0x120, 5)
            no_progress(dest, before, pieces)
        return evidence
    finally:
        dest.close()


def migration_reject(spawn, out, label, source_on, dest_on, dest_sid):
    source = spawn(label + "-source", enabled=source_on)
    stream = out / (label + ".migration")
    try:
        if source_on:
            request(source)
        evidence = save(source, stream)
    finally:
        source.close()
    dest = spawn(label + "-destination", enabled=dest_on, sid=dest_sid,
                 incoming=True)
    dest.expected_exit = 1
    command_error = None
    try:
        try:
            dest.monitor("migrate-incoming", file_channels(stream))
        except (AssertionError, OSError, EOFError, TimeoutError) as exc:
            command_error = type(exc).__name__
        require(dest.wait_exit(30) == 1, "identity mismatch did not fail load")
        stderr = dest.stderr()
        source_value = ABI if source_on else 0
        dest_value = ABI if dest_on else 0
        if source_on == dest_on:
            source_value, dest_value = SID, dest_sid
        # Fixed savevm.c adds the exact instance/section; UINT32_EQUAL prints
        # hexadecimal destination first, then the incoming stream value.
        rejection = re.compile(
            r"error while loading state for instance 0x([0-9a-f]+) of "
            r"device '((?:[^'\r\n]+/)?" + re.escape(TYPE) + r")': "
            rf"{dest_value:x} != {source_value:x}$")
        matches = [match for line in stderr.splitlines()
                   if (match := rejection.search(line)) is not None]
        require(matches, "identity failure lacks the precise QS01 section/value")
        require("load of migration failed" in stderr.lower(),
                "missing terminal incoming migration failure")
        require(dest.count["cont"] == 0 and dest.count["memory"] == 0,
                "failed destination was run or accessed")
        evidence.update({"expected_destination_value": dest_value,
                         "stream_value": source_value,
                         "incoming_command_error_type": command_error,
                         "rejected_instance": int(matches[0].group(1), 16),
                         "rejected_section": matches[0].group(2),
                         "stderr_sha256": sha(dest.directory / "qemu.stderr")})
        return evidence
    finally:
        dest.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.qemu, args.out = args.qemu.resolve(), args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    report = {
        "schema": "tb371fc-qce-bam-sha256-reference-v1",
        "policy": "QS01", "started_utc": datetime.now(timezone.utc).isoformat(),
        "all_passed": False, "expected_checks": 38, "checks": [], "migrations": [],
        "physical_hardware_tested": False, "normal_guest_tested": False,
        "qcrypto_probe_claimed": False, "icc_dependency_closed": False,
        "source_identity": {"test": sha(__file__),
                            "transport": sha(Path(__file__).with_name(
                                "qce_bam_test_transport.py"))},
        "qemu_before": {"bytes": args.qemu.stat().st_size, "sha256": sha(args.qemu)},
        "limits": ["Authored single-shot SHA256 and explicit SID, not physical silicon.",
                   "No normal guest, cipher/HMAC/continuation or module delivery.",
                   "Zero unused result bytes are the QS01 policy.",
                   "No rollback claim for partially written DMA output.",
                   "Migration scope is this state plus the used SMMU/RAM/GIC path."],
    }

    def passed(name, observed=None):
        require(name not in {x["name"] for x in report["checks"]}, "duplicate check")
        row = {"name": name, "passed": True}
        if observed is not None:
            row["observed"] = observed
        report["checks"].append(row)

    def spawn(name, enabled=True, sid=SID, incoming=False,
              expect_failure=False, accel="qtest", cold=None):
        config = copy(args)
        config.machine = DEFAULT_MACHINE
        if enabled:
            config.machine += ",qce-sha256-reference=on"
        if sid is not None:
            config.machine += f",qce-sha256-reference-sid={sid:#x}"
        return ShaRig(config, args.out / name, reference=cold,
                      incoming=incoming, expect_realize_failure=expect_failure,
                      accel=accel)

    try:
        off = spawn("default-off", enabled=False, sid=None)
        try:
            initial = off.state()
            require(initial[:4] == (ABI, 0, 0xffffffff, 0x05030001) and
                    not any(initial[4:]), "incorrect default-off identity/state")
            off.write_ram(PA, SENTINEL)
            off.write(QCE + 0x120, 5)
            require(off.state() == initial and off.read_ram(PA, 128) == SENTINEL,
                    "disabled profile changed state or guest memory")
            require(TYPE not in off.monitor("human-monitor-command",
                    {"command-line": "info mtree"}), "disabled aperture is mapped")
            require(not off.pending(), "disabled profile asserted GIC304")
            passed("default-off-no-aperture-dma-or-irq")
        finally:
            off.close()
        for label, options, diagnostic in (
            ("missing-sid", {"sid": None}, "explicit reference-sid"),
            ("outside-dt-sid", {"sid": 0x42}, "explicit reference-sid"),
            ("sid-while-off", {"enabled": False}, "requires enabled-reference"),
            ("normal-tcg", {"accel": "tcg"}, "QTest-only"),
            ("overlapping-cold", {"cold": True}, "mutually exclusive")):
            rig = spawn(label, expect_failure=True, **options)
            try:
                require(diagnostic in rig.stderr(), "unrelated realization failure")
                passed(label + "-rejected")
            finally:
                rig.close()
        cases = [
            ("translated-abc-digest-result-and-gic", normal_sha),
            ("scatter-cross-page-real-data", scatter_sha),
            ("bounded-65536-byte-message", maximum_sha),
            ("fifo-wrap-after-real-completions", ring_wrap),
            ("doorbells-without-go-do-not-progress", without_go),
            ("disabled-and-reset-pipe-gates", pipe_gate),
            ("unsupported-mmio-preserves-complete-state", rejected_mmio),
            ("algorithm-continuation-and-size-rejection", rejected_algorithm),
            ("realized-profile-and-sid-are-immutable", immutable_identity),
            ("descriptor-command-flag", lambda r: bad_descriptor(r, (INPUT, 3, 0x4800))),
            ("descriptor-zero-size", lambda r: bad_descriptor(r, (INPUT, 0, 0x4000))),
            ("descriptor-high-address-overflow", lambda r: bad_descriptor(r, (0xfffffffe, 3, 0x4000))),
            ("descriptor-wrong-result-size", lambda r: bad_descriptor(r, (OUTPUT, 127, 0x4000), index=1)),
            ("descriptor-without-final-eot", lambda r: bad_descriptor(r, (INPUT, 3, 0x8000))),
            ("descriptor-count-bound", too_many_descriptors),
        ]
        cases += [(name + "-cannot-bypass",
                   lambda r, mode=name: denied_admission(r, mode))
                  for name in ("clientpd", "disabled-context", "unmatched", "bypass-stream")]
        cases += [(name + "-no-completion",
                   lambda r, mode=name: dma_fault(r, mode))
                  for name in ("descriptor-unmapped", "input-unmapped",
                               "output-readonly", "output-mmio")]
        cases += [("late-write-fault-no-rollback-or-completion", late_write_fault),
                  ("real-gic-mask-w1c-and-peer-pending", irq_masks),
                  ("system-reset-cancels-and-does-not-rewrite", reset_cancel)]
        for name, function in cases:
            rig = spawn(name)
            try:
                function(rig)
                passed(name)
            finally:
                rig.close()
        for kind in ("prepared", "completed", "fault"):
            name = "migration-" + kind
            evidence = migration_case(spawn, args.out, name, kind)
            report["migrations"].append({"name": name, **evidence})
            passed(name + "-without-replay")
        for name, source_on, dest_on, sid in (
            ("migration-off-to-on", False, True, SID),
            ("migration-on-to-off", True, False, None),
            ("migration-different-sid", True, True, 0x598)):
            # Source off has no SID; keep the caller's explicit on identity.
            def identity_spawn(leaf, **kwargs):
                if kwargs.get("enabled") is False:
                    kwargs["sid"] = None
                return spawn(leaf, **kwargs)
            evidence = migration_reject(identity_spawn, args.out, name,
                                        source_on, dest_on, sid)
            report["migrations"].append({"name": name, **evidence})
            passed(name + "-exact-section-rejected")
        report["cleanup"] = verify_cleanup(args.out)
        report["qemu_after"] = {"bytes": args.qemu.stat().st_size,
                                "sha256": sha(args.qemu)}
        require(report["qemu_after"] == report["qemu_before"], "QEMU file changed")
        require(len(report["checks"]) == report["expected_checks"], "incomplete check inventory")
        require(all(row["passed"] is True for row in report["checks"]), "failed row")
        report["all_passed"] = True
    except BaseException as exc:
        report["error"] = {"type": type(exc).__name__, "message": str(exc)}
        traceback.print_exc()
        try:
            report["cleanup"] = verify_cleanup(args.out)
        except BaseException as cleanup_error:
            report["cleanup_error"] = {"type": type(cleanup_error).__name__,
                                       "message": str(cleanup_error)}
    finally:
        report["finished_utc"] = datetime.now(timezone.utc).isoformat()
        put_json(args.out / "qce-bam-sha256.json", report)
    print(json.dumps({"schema": report["schema"], "all_passed": report["all_passed"],
                      "checks": len(report["checks"]), "physical_hardware_tested": False,
                      "normal_guest_tested": False,
                      "report_sha256": sha(args.out / "qce-bam-sha256.json")},
                     sort_keys=True))
    return 0 if report["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
