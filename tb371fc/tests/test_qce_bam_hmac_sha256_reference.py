#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""QH01 first+last HMAC-SHA256 through real QTest/SMMU/RAM/BAM/GIC.

The old QS01 helpers provide transport and shared register/descriptor setup;
that suite and its 38 expectations remain unchanged. This file is an authored
test, not a hardware or native Linux result. No work is done on import.
"""
import argparse
from copy import copy
from datetime import datetime, timezone
import hashlib
import hmac
import json
from pathlib import Path
import re
import struct
import traceback

import test_qce_bam_sha256_reference as qs
from qce_bam_test_transport import file_channels, put_json, sha, verify_cleanup

if not __debug__:
    raise SystemExit("The reused transport requires assertions; do not use -O.")

TYPE, PATH, SID = qs.TYPE, qs.PATH, qs.SID
ABI, PROFILE, AUTH, KEY = qs.ABI, 0x51483031, 0x30241, 0x3040
QCE, INPUT, OUTPUT = qs.QCE, qs.INPUT, qs.OUTPUT
MASK_INDEX, KEY_INDEX = 43, 44
SUBSECTION = (TYPE + "/hmac-key").encode("ascii")
require = qs.require
KEY_BYTES = bytes(range(64))
MESSAGE = b"QH01 authored nonempty message"

# Public RFC 4231 sections 4.2, 4.3, 4.4, 4.5, 4.7 and 4.8.
# The >64-byte preprocessing is a host fixture, not native setkey delivery.
RFC_VECTORS = (
    ("rfc4231-1", bytes.fromhex("0b") * 20, b"Hi There",
     "b0344c61d8db38535ca8afceaf0bf12b881dc200c9833da726e9376c2e32cff7"),
    ("rfc4231-2", b"Jefe", b"what do ya want for nothing?",
     "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843"),
    ("rfc4231-3", bytes.fromhex("aa") * 20, bytes.fromhex("dd") * 50,
     "773ea91e36800e46854db8ebd09181a72959098b3ef8c122d9635514ced565fe"),
    ("rfc4231-4", bytes(range(1, 26)), bytes.fromhex("cd") * 50,
     "82558a389a443c0ea4cc819899f2083a85f0faa3e578f8077a2e3ff46729665b"),
    ("rfc4231-6", bytes.fromhex("aa") * 131,
     b"Test Using Larger Than Block-Size Key - Hash Key First",
     "60e431591ee0b67f0d8a26aacbf5b77f8e0bc6213728c5140546040f0ee37f54"),
    ("rfc4231-7", bytes.fromhex("aa") * 131,
     b"This is a test using a larger than block-size key and a larger than "
     b"block-size data. The key needs to be hashed before being used by the "
     b"HMAC algorithm.",
     "9b09ffa71b942fcb27635fbcd5b0e944bfdc63644f0713938a7f51535c3a35e2"),
)


class HmacRig(qs.ShaRig):
    def state(self):
        value = self.qom("reference-state")
        require(isinstance(value, str) and re.fullmatch(
            r"(?:(?:[0-9a-f]{8}:){43}|(?:[0-9a-f]{8}:){60})[0-9a-f]{16}",
            value), "malformed complete QS01/QH01 snapshot")
        result = tuple(int(word, 16) for word in value.split(":"))
        require((result[1] == PROFILE) == (len(result) == 61),
                "profile and key snapshot shape differ")
        return result


def normalize_key(raw):
    require(isinstance(raw, bytes), "fixture key must be bytes")
    return (hashlib.sha256(raw).digest() if len(raw) > 64 else raw).ljust(64, b"\0")


def key_words(raw):
    return struct.unpack(">16I", normalize_key(raw))


def program(r, length, key=KEY_BYTES, indices=range(16), *, little=True):
    r.write(QCE + 0x100, 0)
    r.write(QCE + 0x400, qs.CFG_BE)
    for i, value in enumerate(qs.IV):
        r.write(QCE + 0x310 + i * 4, value)
    for i in range(4):
        r.write(QCE + 0x390 + i * 4, 0)
    for i in indices:
        r.write(QCE + KEY + i * 4, key_words(key)[i])
    for reg, value in ((0x300, AUTH), (0x304, length), (0x308, 0),
                       (0x200, 0), (0x110, length)):
        r.write(QCE + reg, value)
    if little:
        r.write(QCE + 0x400, qs.CFG_LE)


def request(r, message=MESSAGE, key=KEY_BYTES, *, indices=range(16),
            masks=True, fifo=32760, **kwargs):
    qs.configure_smmu(r)
    qs.configure_gic(r)
    qs.configure_pipes(r, fifo, masks)
    result = qs.publish(r, message, fifo=fifo, **kwargs)
    program(r, len(message), key, indices)
    return result


def expected_dump(message, key=KEY_BYTES):
    result = bytearray(128)
    result[:32] = hmac.new(key, message, hashlib.sha256).digest()
    result[64:68] = struct.pack(">I", len(message))
    result[96:100] = struct.pack(">I", 2)
    return bytes(result)


def successful(r, message, key, tails, pieces, count=1):
    r.write(QCE + 0x120, 5)
    require(qs.output_bytes(r, pieces) == expected_dump(message, key),
            "actual HMAC DMA result differs from independent oracle/full layout")
    require(r.read(QCE + 0x100) == 2, "no actual QCE DONE")
    require(tuple(r.read(qs.preg(i, qs.P_HEAD)) for i in range(2)) == tails,
            "HMAC did not consume both published FIFO tails")
    state = r.state()
    require(state[-1] == count and state[13] == 0 and
            state[MASK_INDEX] == 0xffff and
            state[KEY_INDEX:KEY_INDEX + 16] == key_words(key),
            "HMAC completion/key state differs")
    require(all(r.read(qs.preg(i, qs.P_ST)) == 0x20 for i in range(2)),
            "EOT must come from both processed final descriptors")


def vector(r, key, message, digest):
    require(hmac.new(key, message, hashlib.sha256).hexdigest() == digest,
            "independent oracle disagrees with fixed RFC 4231 vector")
    tails, _, pieces = request(r, message, key)
    before = r.state()
    require(before[-1] == before[6] == before[13] == 0 and
            qs.output_bytes(r, pieces) == qs.SENTINEL,
            "HMAC completed before GO")
    successful(r, message, key, tails, pieces)
    require(qs.output_bytes(r, pieces)[:32].hex() == digest and r.pending(),
            "public vector or real GIC304 completion differs")
    return {"source": "https://www.rfc-editor.org/rfc/rfc4231.html",
            "raw_key_bytes": len(key), "programmed_key_bytes": 64,
            "message_bytes": len(message), "expected_digest": digest,
            "key_normalization": "authored host fixture; not native setkey"}


def zero_key(r):
    key = bytes(64)
    tails, _, pieces = request(r, key=key)
    require(r.state()[MASK_INDEX] == 0xffff and
            not any(r.state()[KEY_INDEX:KEY_INDEX + 16]),
            "explicit all-zero key was confused with unwritten key")
    successful(r, MESSAGE, key, tails, pieces)


def scatter(r):
    message = bytes((i * 37 + 11) & 255 for i in range(177))
    tails, _, pieces = request(
        r, message, input_pieces=[(INPUT + 0xff0, 31), (INPUT + 0x3000, 146)],
        output_pieces=[(OUTPUT + 0xff0, 48), (OUTPUT + 0x3000, 80)])
    successful(r, message, KEY_BYTES, tails, pieces)


def maximum(r):
    message = bytes(range(256)) * 256
    tails, _, pieces = request(
        r, message, input_pieces=[(INPUT, 32760), (INPUT + 32760, 32760),
                                   (INPUT + 65520, 16)])
    successful(r, message, KEY_BYTES, tails, pieces)


def missing_key_word(r):
    tails, _, pieces = request(r, indices=range(15))
    require(r.state()[MASK_INDEX] == 0x7fff, "fixture missing-word mask differs")
    before = r.state()
    r.write(QCE + 0x120, 5)
    qs.no_progress(r, before, pieces)
    r.write(QCE + 0x400, qs.CFG_BE)
    r.write(QCE + KEY + 15 * 4, key_words(KEY_BYTES)[15])
    require(r.state()[MASK_INDEX] == 0x8000, "BE entry retained stale key mask")
    r.write(QCE + 0x400, qs.CFG_LE)
    before = r.state()
    r.write(QCE + 0x120, 5)
    qs.no_progress(r, before, pieces)
    program(r, len(MESSAGE))
    successful(r, MESSAGE, KEY_BYTES, tails, pieces)


def programming_phase(r):
    tails, _, pieces = request(r)
    old_words = r.state()[KEY_INDEX:KEY_INDEX + 16]
    r.write(QCE + 0x100, 0)
    require(r.state()[MASK_INDEX] == 0 and
            r.state()[KEY_INDEX:KEY_INDEX + 16] == old_words,
            "STATUS clear did not invalidate mask while retaining key words")
    before = r.state()
    r.write(QCE + 0x120, 5)
    qs.no_progress(r, before, pieces)
    program(r, len(MESSAGE), indices=())
    require(r.state()[MASK_INDEX] == 0, "stale key silently counted as programmed")
    before = r.state()
    r.write(QCE + 0x120, 5)
    qs.no_progress(r, before, pieces)
    program(r, len(MESSAGE))
    successful(r, MESSAGE, KEY_BYTES, tails, pieces)


def rejected_key_mmio(r):
    _, _, pieces = request(r)
    # This model deliberately preserves size-8 accesses for atomic rejection.
    for reg, value, width in ((KEY, 1, "l"), (KEY, 1, "b"),
                              (KEY, 1, "w"), (KEY, 1, "q"),
                              (KEY + 1, 1, "l")):
        before = r.state()
        r.write(QCE + reg, value, width)
        qs.no_progress(r, before, pieces)
    before = r.state()
    r.read(QCE + KEY)
    qs.no_progress(r, before, pieces)
    require(TYPE + ": rejected read +0x39040" in r.stderr(),
            "key read was not explicitly rejected")
    program(r, len(MESSAGE), little=False)
    for reg, value, width in ((KEY, 1, "b"), (KEY, 1, "w"),
                              (KEY, 1, "q"), (KEY + 1, 1, "l"),
                              (KEY - 4, 1, "l"), (KEY + 64, 1, "l")):
        before = r.state()
        r.write(QCE + reg, value, width)
        qs.no_progress(r, before, pieces)


def rejected_algorithm(r):
    _, _, pieces = request(r)
    r.write(QCE + 0x400, qs.CFG_BE)
    for reg, value in ((0x300, qs.AUTH), (0x300, AUTH & ~(1 << 17)),
                       (0x300, AUTH & ~(1 << 16)), (0x200, 1),
                       (0x390, 1), (0x394, 1), (0x310, qs.IV[0] ^ 1),
                       (0x110, 0), (0x110, 65537), (0x304, 0),
                       (0x304, 65537)):
        before = r.state()
        r.write(QCE + reg, value)
        qs.no_progress(r, before, pieces)
    r.write(QCE + 0x400, qs.CFG_LE)
    before = r.state()
    r.write(QCE + 0x120, 5)
    qs.no_progress(r, before, pieces)


def immutable_identity(r):
    _, _, pieces = request(r)
    for path, prop, value in (
        (PATH, "reference-state", "forged"),
        (PATH, "reference-sid", 0x598),
        (PATH, "enabled-reference", True),
        (PATH, "hmac-reference", False),
        ("/machine", "qce-sha256-reference", True),
        ("/machine", "qce-hmac-sha256-reference", False),
        ("/machine", "qce-sha256-reference-sid", 0x598)):
        before = r.state()
        response = r.raw_monitor("qom-set", {"path": path, "property": prop,
                                             "value": value})
        require("error" in response, "realized identity unexpectedly writable")
        qs.no_progress(r, before, pieces)


def no_implicit_work(r):
    _, _, pieces = request(r)
    before = r.state()
    r.qt("clock_step 10000000")
    qs.no_progress(r, before, pieces)
    require(before[33] == before[41] == 0, "doorbell consumed work")
    r.write(qs.preg(0, qs.P_CTRL), 0x20)
    before = r.state()
    r.write(QCE + 0x120, 5)
    qs.no_progress(r, before, pieces)
    r.write(qs.preg(0, qs.P_CTRL), 0x22)
    r.write(qs.preg(1, qs.P_RST), 1)
    before = r.state()
    r.write(QCE + 0x120, 5)
    qs.no_progress(r, before, pieces)


def bad_descriptor(r):
    _, _, pieces = request(r)
    r.write_ram(qs.physical(qs.IN_FIFO),
                struct.pack("<IHH", INPUT, len(MESSAGE), 0x4800))
    before = r.state()
    r.write(QCE + 0x120, 5)
    qs.no_progress(r, before, pieces, fault=2)


def denied_admission(r):
    _, _, pieces = request(r)
    r.put(qs.APPS + 0xc00, 1 << 16)
    faults = (r.get(qs.APPS + 0x48), r.get(qs.CB + 0x58))
    before = r.state()
    r.write(QCE + 0x120, 5)
    qs.no_progress(r, before, pieces, fault=1)
    require((r.get(qs.APPS + 0x48), r.get(qs.CB + 0x58)) == faults,
            "admission query invented a SMMU access fault")


def dma_fault(r, mode):
    _, _, pieces = request(r)
    if mode == "descriptor-unmapped":
        va, pte, expected_fsr = qs.IN_FIFO, 0, 2
    elif mode == "input-unmapped":
        va, pte, expected_fsr = INPUT, 0, 2
    elif mode == "output-readonly":
        va, pte, expected_fsr = OUTPUT, qs.physical(OUTPUT) | 0x4c3, 8
    elif mode == "output-mmio":
        va, pte, expected_fsr = OUTPUT, qs.GICD | 0x443, None
    else:
        raise AssertionError("unknown authored DMA fault case")
    r.put(qs.TABLE + 0x2000 + (va >> 12) * 8, pte, "q")
    before = r.state()
    r.write(QCE + 0x120, 5)
    qs.no_progress(r, before, pieces, fault=1)
    if expected_fsr is not None:
        require(r.get(qs.CB + 0x58) & 0x1fe == expected_fsr and
                r.get(qs.CB + 0x60, "q") == va,
                "actual SMMU fault status/address differs")
    failed = r.state()
    r.write(QCE + 0x100, 0)
    r.write(QCE + 0x120, 5)
    qs.no_progress(r, failed, pieces)


def late_write_fault(r):
    _, _, pieces = request(r, output_pieces=[(OUTPUT, 64), (OUTPUT + 0x1000, 64)])
    r.put(qs.TABLE + 0x2000 + ((OUTPUT + 0x1000) >> 12) * 8,
          qs.physical(OUTPUT + 0x1000) | 0x4c3, "q")
    before = r.state()
    r.write(QCE + 0x120, 5)
    qs.no_progress(r, before, pieces, fault=1,
                   expected=expected_dump(MESSAGE)[:64] + b"\xa5" * 64)
    require(r.get(qs.CB + 0x58) & 0x1fe == 8, "late output fault not real")


def irq_masks(r):
    tails, _, pieces = request(r, masks=False, final_flags=0xc000)
    r.write(QCE + 0x120, 5)
    require(qs.output_bytes(r, pieces) == expected_dump(MESSAGE), "digest mismatch")
    require([r.read(qs.preg(i, qs.P_ST)) for i in range(2)] == [0x21, 0x21],
            "descriptor INT and EOT did not both latch")
    require(r.read(0x3008) == 0x30 and r.read(0x3000) == 0 and not r.pending(),
            "masked sources leaked to GIC304")
    r.write(0x3004, 0x30)
    require(r.pending(), "unmask did not reach actual GIC304")
    r.write(qs.preg(0, qs.P_CLR), 0x20)
    require(r.read(qs.preg(0, qs.P_ST)) == 1, "EOT W1C cleared INT")
    r.write(qs.preg(0, qs.P_EN), 0)
    r.clear_gic()
    require(r.pending(), "pending peer pipe lost")
    r.write(qs.preg(1, qs.P_CLR), 0x21)
    r.clear_gic()
    require(not r.pending(), "disabled pipe still drove IRQ")
    r.write(qs.preg(0, qs.P_EN), 1)
    require(r.pending(), "retained INT did not reassert")
    r.write(qs.preg(0, qs.P_CLR), 1)
    r.clear_gic()
    require(not r.pending() and r.read(0x3008) == 0, "W1C failed")
    require(tuple(r.read(qs.preg(i, qs.P_HEAD)) for i in range(2)) == tails,
            "IRQ operations changed completed FIFO offsets")


def reset_cancel(r):
    _, _, pieces = request(r)
    require(r.state()[MASK_INDEX] == 0xffff and
            any(r.state()[KEY_INDEX:KEY_INDEX + 16]), "no observable prepared key")
    r.reset()
    require(qs.output_bytes(r, pieces) == qs.SENTINEL, "reset ran queued DMA")
    require(r.state()[MASK_INDEX] == 0 and
            not any(r.state()[KEY_INDEX:KEY_INDEX + 16]), "reset retained key")
    before = r.state()
    r.write(QCE + 0x120, 5)
    qs.no_progress(r, before, pieces)
    tails, _, pieces = request(r)
    successful(r, MESSAGE, KEY_BYTES, tails, pieces)
    require(r.pending(), "no observable completed IRQ before reset")
    result = qs.output_bytes(r, pieces)
    r.reset()
    require(qs.output_bytes(r, pieces) == result, "reset rewrote output")
    require(r.state()[MASK_INDEX] == 0 and
            not any(r.state()[KEY_INDEX:KEY_INDEX + 16]), "second reset kept key")


def ring_wrap_new_key(r):
    tails, _, pieces = request(r, fifo=32)
    successful(r, MESSAGE, KEY_BYTES, tails, pieces)
    for i in range(2):
        r.write(qs.preg(i, qs.P_CLR), 0x21)
    for count, message, key in ((2, b"second request changes key", b"new key"),
                                (3, b"third request wraps ring", bytes(64))):
        next_tails, _, pieces = qs.publish(
            r, message, input_pieces=[(INPUT, 5), (INPUT + 0x1000, len(message) - 5)],
            output_pieces=[(OUTPUT, 32), (OUTPUT + 0x1000, 96)],
            heads=tails, fifo=32)
        program(r, len(message), key)
        successful(r, message, key, next_tails, pieces, count)
        require(next_tails == ((24, 24) if count == 2 else (8, 8)),
                "fixture did not wrap both FIFOs")
        tails = next_tails
        for i in range(2):
            r.write(qs.preg(i, qs.P_CLR), 0x21)


def migration_case(spawn, out, label, kind):
    source = spawn(label + "-source")
    stream = out / (label + ".migration")
    try:
        tails, _, pieces = request(source)
        if kind == "partial-key":
            program(source, len(MESSAGE), indices=range(9), little=False)
            require(source.state()[MASK_INDEX] == 0x1ff, "partial key fixture differs")
        elif kind == "completed":
            successful(source, MESSAGE, KEY_BYTES, tails, pieces)
        elif kind == "fault":
            source.put(qs.TABLE + 0x2000 + (INPUT >> 12) * 8, 0, "q")
            source.write(QCE + 0x120, 5)
            require(source.state()[13] == 1, "missing pre-migration DMA fault")
        before, result = source.state(), qs.output_bytes(source, pieces)
        evidence = qs.save(source, stream)
    finally:
        source.close()
    dest = spawn(label + "-destination", incoming=True)
    try:
        evidence["incoming"] = qs.load(dest, stream)
        require(dest.state() == before and qs.output_bytes(dest, pieces) == result,
                "migration changed full key/state/output or replayed work")
        if kind == "partial-key":
            require(result == qs.SENTINEL, "partial source had executed")
            for i in range(9, 16):
                dest.write(QCE + KEY + i * 4, key_words(KEY_BYTES)[i])
            dest.write(QCE + 0x400, qs.CFG_LE)
            successful(dest, MESSAGE, KEY_BYTES, tails, pieces)
        elif kind == "prepared":
            require(result == qs.SENTINEL, "prepared source had executed")
            successful(dest, MESSAGE, KEY_BYTES, tails, pieces)
        elif kind == "completed":
            require(dest.pending(), "restored GIC304 did not retain completion")
            dest.write(QCE + 0x120, 5)
            require(dest.state() == before and qs.output_bytes(dest, pieces) == result,
                    "completed migration replayed a request")
        else:
            qs.no_progress(dest, before, pieces)
            dest.write(QCE + 0x120, 5)
            qs.no_progress(dest, before, pieces)
        return evidence
    finally:
        dest.close()


def rejected_incoming(dest, stream, diagnostic):
    dest.expected_exit = 1
    command_error = None
    try:
        dest.monitor("migrate-incoming", file_channels(stream))
    except (AssertionError, OSError, EOFError, TimeoutError) as exc:
        command_error = type(exc).__name__
    require(dest.wait_exit(30) == 1, "invalid reference migration did not fail load")
    stderr = dest.stderr()
    section_rx = re.compile(
        r"error while loading state for instance 0x([0-9a-f]+) of "
        r"device '((?:[^'\r\n]+/)?" + re.escape(TYPE) + r")': ")
    section = section_rx.search(stderr)
    require(section is not None and diagnostic.search(stderr) is not None,
            "migration failed without the precise reference section/diagnostic")
    require("load of migration failed" in stderr.lower(),
            "missing terminal incoming migration failure")
    require(dest.count["cont"] == 0 and dest.count["memory"] == 0,
            "rejected destination was resumed or memory-accessed")
    return {"destination_exit": 1, "incoming_command_error_type": command_error,
            "rejected_instance": int(section.group(1), 16),
            "rejected_section": section.group(2),
            "stderr_sha256": sha(dest.directory / "qemu.stderr")}


def migration_identity(spawn, out, name, source_profile, dest_profile, dest_sid):
    source = spawn(name + "-source", profile=source_profile,
                   sid=None if source_profile == "off" else SID)
    stream = out / (name + ".migration")
    try:
        evidence = qs.save(source, stream)
    finally:
        source.close()
    source_value = {"off": 0, "qs": ABI, "qh": PROFILE}[source_profile]
    dest_value = {"off": 0, "qs": ABI, "qh": PROFILE}[dest_profile]
    if source_profile == dest_profile:
        source_value, dest_value = SID, dest_sid
    diagnostic = re.compile(
        r"error while loading state for instance 0x([0-9a-f]+) of "
        r"device '((?:[^'\r\n]+/)?" + re.escape(TYPE) + r")': "
        rf"{dest_value:x} != {source_value:x}$", re.MULTILINE)
    dest = spawn(name + "-destination", profile=dest_profile,
                 sid=dest_sid, incoming=True)
    try:
        evidence.update(rejected_incoming(dest, stream, diagnostic))
        evidence.update({"expected_destination_value": dest_value,
                         "stream_value": source_value})
        return evidence
    finally:
        dest.close()


def parent_wire(state):
    # Fixed v1 field order: 26 u32, one u64, two eight-u32 pipes = 176 B.
    words = state[:12] + state[15:27] + state[12:14]
    require(len(words) == 26, "fixture parent field count")
    return (struct.pack(">26I", *words) + struct.pack(">Q", state[-1]) +
            struct.pack(">16I", *state[27:43]))


def derive_key_subsection(original, state, change):
    """Mutate only a fully identified authored subsection, never a short match."""
    raw = original.read_bytes()
    require(raw[:8] == struct.pack(">II", 0x5145564d, 3),
            "not a QEMU v3 captured migration")
    prefix = bytes((5, len(SUBSECTION))) + SUBSECTION + struct.pack(">I", 1)
    if state[1] == PROFILE:
        require(len(state) == 61, "wrong QH01 source snapshot")
        payload = struct.pack(">18I", PROFILE, state[MASK_INDEX],
                              *state[KEY_INDEX:KEY_INDEX + 16])
        child = prefix + payload
    else:
        require(len(state) == 44 and state[1] in (0, ABI) and change == "unexpected",
                "wrong old-profile subsection fixture")
        child = b""
    parent = parent_wire(state)
    pattern = parent + child
    require(len(parent) == 176 and raw.count(pattern) == 1,
            "captured complete parent/key payload not unique")
    start = raw.index(pattern)
    candidates = []
    # savevm.c FULL: marker/id/length/name/instance/version; footer: 0x7e/id.
    for size in range(len(TYPE), 256):
        header = start - (14 + size)
        if header < 0 or raw[header] != 4 or raw[header + 5] != size:
            continue
        name_raw = raw[header + 6:header + 6 + size]
        try:
            name = name_raw.decode("ascii")
        except UnicodeDecodeError:
            continue
        if name != TYPE and not name.endswith("/" + TYPE):
            continue
        instance, version = struct.unpack(">II", raw[start - 8:start])
        if version != 1:
            continue
        section_id = struct.unpack(">I", raw[header + 1:header + 5])[0]
        footer_at = start + len(pattern)
        if raw[footer_at:footer_at + 5] != b"\x7e" + struct.pack(">I", section_id):
            continue
        candidates.append((name, instance, section_id, footer_at))
    require(len(candidates) == 1, "missing precise parent FULL/footer framing")
    name, instance, section_id, footer_at = candidates[0]
    position = start + len(parent)
    if change == "missing":
        replacement = b""
    elif change == "duplicate":
        replacement = child + child
    elif change == "invalid-mask":
        replacement = prefix + struct.pack(">18I", PROFILE, 0x10000,
                                             *state[KEY_INDEX:KEY_INDEX + 16])
    elif change == "unexpected":
        # Match the child's compared identity so its real post_load guard,
        # rather than a profile-value mismatch, rejects unexpected key state.
        replacement = prefix + struct.pack(">18I", state[1], 0, *([0] * 16))
    else:
        raise AssertionError("unknown authored subsection change")
    derived = raw[:position] + replacement + raw[footer_at:]
    require(derived[:position] == raw[:position] and
            derived[position + len(replacement):] == raw[footer_at:],
            "subsection fixture changed unrelated captured bytes")
    evidence = {"change": change, "section": name, "instance": instance,
                "section_id": section_id, "subsection": SUBSECTION.decode("ascii"),
                "subsection_version": 1, "subsection_payload_bytes": 72,
                "parent_payload_bytes": 176, "diagnostic_fixture_only": True,
                "original_bytes": len(raw),
                "original_sha256": hashlib.sha256(raw).hexdigest(),
                "derived_bytes": len(derived),
                "derived_sha256": hashlib.sha256(derived).hexdigest(),
                "unchanged_prefix_bytes": position,
                "unchanged_suffix_bytes": len(raw) - footer_at}
    return derived, evidence


def migration_subsection(spawn, out, name, change, profile="qh"):
    source = spawn(name + "-source", profile=profile,
                   sid=None if profile == "off" else SID)
    original = out / (name + "-original.migration")
    derived = out / (name + ".migration")
    try:
        if profile == "qh":
            request(source)
        before = source.state()
        evidence = qs.save(source, original)
    finally:
        source.close()
    raw, altered = derive_key_subsection(original, before, change)
    derived.write_bytes(raw)
    require(sha(original) == altered["original_sha256"], "original stream modified")
    evidence["authored_derivation"] = altered
    message = (TYPE + ": missing or unexpected migrated QH01 key subsection"
               if change == "missing" else
               TYPE + ": unexpected or invalid QH01 key subsection")
    dest = spawn(name + "-destination", profile=profile,
                 sid=None if profile == "off" else SID, incoming=True)
    try:
        evidence.update(rejected_incoming(dest, derived, re.compile(re.escape(message))))
        return evidence
    finally:
        dest.close()


ADMISSION_CASES = (
    ("missing-sid-rejected", {"sid": None}, "explicit reference-sid"),
    ("outside-dt-sid-rejected", {"sid": 0x42}, "explicit reference-sid"),
    ("sid-while-off-rejected", {"profile": "off", "sid": SID}, "requires enabled-reference"),
    ("normal-tcg-rejected", {"accel": "tcg"}, "QTest-only"),
    ("qs-and-qh-mutually-exclusive", {"profile": "both"}, "mutually exclusive"),
    ("cold-and-qh-mutually-exclusive", {"cold": True}, "mutually exclusive"),
)
ORDINARY_CASES = (
    ("explicit-all-zero-64-byte-key", zero_key),
    ("scatter-cross-page-real-hmac", scatter),
    ("bounded-65536-byte-hmac", maximum),
    ("all-sixteen-key-words-required", missing_key_word),
    ("status-and-be-reentry-invalidate-mask", programming_phase),
    ("key-mmio-rejection-is-atomic", rejected_key_mmio),
    ("plain-sha-empty-continuation-size-rejected", rejected_algorithm),
    ("profile-and-sid-immutable", immutable_identity),
    ("doorbell-and-disabled-pipes-do-not-run", no_implicit_work),
    ("bad-descriptor-no-hmac-completion", bad_descriptor),
    ("bypass-smmu-cannot-admit-hmac", denied_admission),
    ("descriptor-unmapped-no-completion", lambda r: dma_fault(r, "descriptor-unmapped")),
    ("input-unmapped-no-completion", lambda r: dma_fault(r, "input-unmapped")),
    ("output-readonly-no-completion", lambda r: dma_fault(r, "output-readonly")),
    ("output-mmio-no-completion", lambda r: dma_fault(r, "output-mmio")),
    ("late-write-keeps-prefix-but-no-completion", late_write_fault),
    ("real-gic304-mask-w1c-peer-retention", irq_masks),
    ("reset-erases-key-without-dma-replay", reset_cancel),
    ("new-keys-and-fifo-wrap", ring_wrap_new_key),
)
MIGRATION_KINDS = ("partial-key", "prepared", "completed", "fault")
IDENTITY_CASES = (
    ("migration-off-to-qh", "off", "qh", SID),
    ("migration-qh-to-off", "qh", "off", None),
    ("migration-qs-to-qh", "qs", "qh", SID),
    ("migration-qh-to-qs", "qh", "qs", SID),
    ("migration-qh-different-sid", "qh", "qh", 0x598),
)
SUBSECTION_CASES = (
    ("missing", "qh"), ("duplicate", "qh"), ("invalid-mask", "qh"),
    ("unexpected", "qs"), ("unexpected", "off"),
)
CHECK_NAMES = (
    ("default-off-no-key-aperture-dma-or-irq", "qs01-refuses-hmac-and-keeps-sha256") +
    tuple(row[0] for row in ADMISSION_CASES) +
    tuple(row[0] for row in RFC_VECTORS) +
    tuple(row[0] for row in ORDINARY_CASES) +
    tuple("migration-" + kind + "-without-replay" for kind in MIGRATION_KINDS) +
    tuple(row[0] + "-exact-section-rejected" for row in IDENTITY_CASES) +
    tuple("migration-key-" + change + "-on-" + profile + "-rejected"
          for change, profile in SUBSECTION_CASES)
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.qemu, args.out = args.qemu.resolve(), args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    sources = {"test": Path(__file__),
               "qs01_helpers": Path(qs.__file__),
               "transport": Path(__file__).with_name("qce_bam_test_transport.py")}
    report = {
        "schema": "tb371fc-qce-bam-hmac-sha256-reference-v1",
        "policy": "QH01", "started_utc": datetime.now(timezone.utc).isoformat(),
        "all_passed": False, "expected_checks": len(CHECK_NAMES),
        "checks": [], "migrations": [], "cleanup": None,
        "physical_hardware_tested": False, "normal_guest_tested": False,
        "qcrypto_probe_claimed": False, "icc_dependency_closed": False,
        "source_identity": {key: sha(path) for key, path in sources.items()},
        "qemu_before": {"bytes": args.qemu.stat().st_size, "sha256": sha(args.qemu)},
        "limits": [
            "QH01 authored first+last 1..65536 bytes; not native or physical HMAC.",
            "64-byte normalized key; >64-byte normalization is a host fixture.",
            "Empty HMAC and continuation unsupported; no normal Linux probe.",
            "Message-only final bytecount and unused zeros are reference policies.",
            "Real GIC distributor pending; not CPU/EL1 interrupt delivery.",
            "Partial DMA writes are not rolled back on a later failure.",
            "Migration checks only this device plus used SMMU/RAM/GIC state."],
    }

    def passed(name, observed=None):
        require(name == CHECK_NAMES[len(report["checks"])], "check inventory/order differs")
        row = {"name": name, "passed": True}
        if observed is not None:
            row["observed"] = observed
        report["checks"].append(row)

    def spawn(name, profile="qh", sid=SID, incoming=False,
              expect_failure=False, accel="qtest", cold=None):
        require(re.fullmatch(r"[a-z0-9-]+", name), "unsafe fixture directory name")
        config = copy(args)
        config.machine = qs.DEFAULT_MACHINE
        if profile in ("qs", "both"):
            config.machine += ",qce-sha256-reference=on"
        if profile in ("qh", "both"):
            config.machine += ",qce-hmac-sha256-reference=on"
        if sid is not None:
            config.machine += f",qce-sha256-reference-sid={sid:#x}"
        return HmacRig(config, args.out / name, reference=cold,
                       incoming=incoming, expect_realize_failure=expect_failure,
                       accel=accel)

    try:
        require(len(CHECK_NAMES) == len(set(CHECK_NAMES)), "duplicate authored names")
        off = spawn("default-off", profile="off", sid=None)
        try:
            initial = off.state()
            require(initial[:4] == (ABI, 0, 0xffffffff, 0x05030001) and
                    not any(initial[4:]), "default-off state differs")
            off.write_ram(qs.PA, qs.SENTINEL)
            off.write(QCE + KEY, 0x12345678)
            off.write(QCE + 0x120, 5)
            require(off.state() == initial and off.read_ram(qs.PA, 128) == qs.SENTINEL
                    and not off.pending(), "default-off changed state/RAM/IRQ")
            require(TYPE not in off.monitor("human-monitor-command",
                    {"command-line": "info mtree"}), "default-off aperture mapped")
            passed(CHECK_NAMES[0])
        finally:
            off.close()
        old = spawn("qs01-unchanged", profile="qs")
        try:
            tails, _, pieces = qs.request(old)
            old.write(QCE + 0x400, qs.CFG_BE)
            for reg, value in ((KEY, 0x12345678), (0x300, AUTH)):
                before = old.state()
                old.write(QCE + reg, value)
                qs.no_progress(old, before, pieces)
            qs.program(old, len(qs.MESSAGE))
            qs.successful(old, qs.MESSAGE, tails, pieces, 1)
            require(old.pending(), "QS01 GIC path changed")
            passed(CHECK_NAMES[1])
        finally:
            old.close()
        for name, options, diagnostic in ADMISSION_CASES:
            rig = spawn(name, expect_failure=True, **options)
            try:
                require(diagnostic in rig.stderr(), "unrelated realization failure")
                passed(name)
            finally:
                rig.close()
        for name, key, message, digest in RFC_VECTORS:
            rig = spawn(name)
            try:
                observed = vector(rig, key, message, digest)
                passed(name, observed)
            finally:
                rig.close()
        for name, function in ORDINARY_CASES:
            rig = spawn(name)
            try:
                function(rig)
                passed(name)
            finally:
                rig.close()

        for kind in MIGRATION_KINDS:
            name = "migration-" + kind
            observed = migration_case(spawn, args.out, name, kind)
            report["migrations"].append({"name": name, **observed})
            passed(name + "-without-replay")
        for name, source_profile, dest_profile, sid in IDENTITY_CASES:
            observed = migration_identity(spawn, args.out, name,
                                          source_profile, dest_profile, sid)
            report["migrations"].append({"name": name, **observed})
            passed(name + "-exact-section-rejected")
        for change, profile in SUBSECTION_CASES:
            name = "migration-key-" + change + "-on-" + profile
            observed = migration_subsection(spawn, args.out, name, change, profile)
            report["migrations"].append({"name": name, **observed})
            passed(name + "-rejected")
        report["cleanup"] = verify_cleanup(args.out)
        report["qemu_after"] = {"bytes": args.qemu.stat().st_size,
                                "sha256": sha(args.qemu)}
        report["source_identity_after"] = {key: sha(path) for key, path in sources.items()}
        require(report["source_identity_after"] == report["source_identity"],
                "QH01/shared test source changed")
        require(report["qemu_after"] == report["qemu_before"], "QEMU ELF changed")
        require([row["name"] for row in report["checks"]] == list(CHECK_NAMES),
                "incomplete ordered check inventory")
        require(all(row["passed"] is True for row in report["checks"]), "failed check")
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
        put_json(args.out / "qce-bam-hmac-sha256.json", report)
    print(json.dumps({"schema": report["schema"], "all_passed": report["all_passed"],
                      "checks": len(report["checks"]), "physical_hardware_tested": False,
                      "normal_guest_tested": False,
                      "report_sha256": sha(args.out / "qce-bam-hmac-sha256.json")},
                     sort_keys=True))
    return 0 if report["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
