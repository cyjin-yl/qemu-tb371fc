#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Compiled finite GMU RPMh configuration checks, without guest CPU execution.

The 19 literals come from the qualified Linux A650 initialization sequence.
The fixture never reads device implementation source as an oracle. The retained
QCE/BAM transport owns every QEMU and keeps strict quit, wait, drain and rejection
evidence. Optional --legacy-qemu must be the pinned genuine 734/f262 executable.
It adds real old-v2 migration/snapshot rejection and an off->old->off roundtrip.

For a standalone preparation file, set TB371FC_QTEST_HELPER_DIR to the frozen
repository tests directory. After installation beside the shared helper, no
environment override is needed. The helper bytes must match the audited pin.
"""
import argparse
import hashlib
import importlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import traceback

if not __debug__:
    raise SystemExit("Assertions required; do not use -O.")
sys.dont_write_bytecode = True
TRANSPORT_SHA = "a53f97b52fde52558943fd61f61ffff36c78fafa54815dfc7eb91b44a3555f3c"
HELPER_DIR = Path(os.environ.get("TB371FC_QTEST_HELPER_DIR",
                               str(Path(__file__).resolve().parent))).resolve()
HELPER_PATH = HELPER_DIR / "qce_bam_test_transport.py"
if hashlib.sha256(HELPER_PATH.read_bytes()).hexdigest() != TRANSPORT_SHA:
    raise RuntimeError("The audited QCE/BAM helper identity does not match.")
sys.path.insert(0, str(HELPER_DIR))
transport = importlib.import_module("qce_bam_test_transport")
assert Path(transport.__file__).resolve() == HELPER_PATH
Rig, file_channels = transport.Rig, transport.file_channels
put_json, sha, verify_cleanup = transport.put_json, transport.sha, transport.verify_cleanup

TYPE = "qcom-sm8250-gmu-rpmh-config"
DEVICE, GMU = "/machine/gmu-rpmh-config", "/machine/gmu"
FLAG = "gmu-rpmh-config-reference"
BASE_MACHINE = ("tb371fc,ufs-enabled=off,gcc-boot-configured=off,"
                "rpmh-profile=off,rpmh-boot-configured=off,qfprom-gpu-enabled=off")
IDENTITY = 0x47524331
BANKS = (("rscc", 0x03de0000), ("pdc", 0x0b290000))
BANK_SIZE = 0x10000
# Order is the actual A650 initializer: 17 RSCC writes, then two PDC writes.
TABLE = (
    (0, 0x0010, 0x01000000),
    (0, 0x002c, 0x00000001),
    (0, 0x0038, 0x00000000),
    (0, 0x0034, 0x00000000),
    (0, 0x0040, 0x00000000),
    (0, 0x003c, 0x00000000),
    (0, 0x0048, 0x80000000),
    (0, 0x0044, 0x00000000),
    (0, 0x0400, 0x00000000),
    (0, 0x0020, 0x00004520),
    (0, 0x0024, 0x00004510),
    (0, 0x0028, 0x00004514),
    (0, 0x0600, 0xeaaae5a0),
    (0, 0x0604, 0xe1a1ebab),
    (0, 0x0608, 0xa2e0a581),
    (0, 0x060c, 0xecac82e2),
    (0, 0x0610, 0x0020edad),
    (1, 0x4520, 0x00000000),
    (1, 0x4500, 0x80000001),
)
FIELDS = ("reference-identity", "enabled-reference", "valid-write-mask",
          "latched-config-words-hex", "accepted-writes", "rejected-reads",
          "rejected-writes", "sequencer-execution-modeled", "ack-source-bound")
COUNTERS = ("accepted-writes", "rejected-reads", "rejected-writes")
LEGACY_COUNTERS = ("reset-releases", "firmware-status-writes", "cache-commands",
                   "unknown-reads", "unknown-writes")
BLOCKED = ("tb371fc-gmu: gmu-rpmh-config-reference has no migration or "
           "snapshot contract")
FIXED = "gmu-rpmh-config-reference is fixed after machine creation"
PROFILE_CONFLICT = ("tb371fc: gmu-rpmh-config-reference requires rpmh-profile=off; "
                    "the RPMh GPU TCS and configuration reference share "
                    "the RSCC window")
LEGACY_SHA = "f2625fdfbca1b3262c800191420610fdfd79712779c46f48d9e1308f60dfa903"
LEGACY_BYTES = 70644344
GMU_SECTION, GMU_VERSION = "tb371fc-gmu", 2
# V2: regs[49152] u32, 2 bools, u8, 2 int64, timer int64, five uint64.
GMU_REG_BYTES = 49152 * 4
GMU_V2_BYTES = GMU_REG_BYTES + 3 + 16 + 8 + 40
SIZE = {"b": 1, "w": 2, "l": 4, "q": 8}
EXPECTED = (
    "opt-in-profile-and-pure-readonly-observation",
    "two-resource-mapping-and-existing-gmu-remains-idle",
    "wide-adjacent-write-rejection-is-atomic-before-any-valid-write",
    "literal-a650-nineteen-writes-match-every-qom-word",
    "identical-repeat-is-accepted-without-sequencer-execution",
    "all-nineteen-different-values-rejected-without-state-mutation",
    "ack-and-reserved-bit-writes-do-not-create-completion",
    "width-and-alignment-rejections-are-single-handler-events",
    "all-configuration-reads-rejected-without-accepted-write-change",
    "unsupported-register-holes-rejected",
    "device-and-machine-profile-properties-are-immutable",
    "virtual-time-creates-no-gmu-reset-release-or-irq",
    "system-reset-clears-diagnostic-epoch-and-valid-mask",
    "fresh-unordered-configuration-is-permitted-without-execution",
    "enabled-outgoing-migration-is-blocked",
    "enabled-only-migratable-startup-is-rejected-before-protocol",
    "default-off-creates-no-device-or-rscc-pdc-mapping",
    "default-off-v2-stream-and-snapshot-are-real",
    "explicit-off-is-migratable-and-equivalent",
    "current-off-v2-stream-restores-byte-identically",
    "current-off-stream-is-rejected-by-enabled-provider-guard",
    "enabled-savevm-is-blocked",
    "current-off-snapshot-is-rejected-by-enabled-provider-guard",
    "rpmh-reference-and-file-conflicts-are-rejected-before-protocol",
    "all-owned-qemu-processes-are-waited-and-reaped-without-force",
)
EXPECTED_PROCESS_NAMES = {
    "component", "only-migratable-rejected", "default-off-source",
    "explicit-off-only-migratable", "current-off-receiver",
    "current-off-incoming-rejected", "current-snapshot-rejections",
    "rpmh-reference-rejected", "rpmh-file-rejected",
}
LEGACY_PROCESS_NAMES = {
    "genuine-old-source", "genuine-old-incoming-rejected",
    "genuine-old-snapshot-rejected", "genuine-old-receiver",
    "current-receives-genuine-old-return",
}
EXIT1_NAMES = {"only-migratable-rejected", "current-off-incoming-rejected",
               "genuine-old-incoming-rejected", "rpmh-reference-rejected",
               "rpmh-file-rejected"}

def identity(path):
    path = Path(path).resolve()
    st = path.stat()
    result = {"path": str(path), "bytes": st.st_size, "sha256": sha(path),
              "stat": {"device": st.st_dev, "inode": st.st_ino,
                       "mtime_ns": st.st_mtime_ns, "ctime_ns": st.st_ctime_ns}}
    after = path.stat()
    assert (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns,
            after.st_ctime_ns) == (st.st_dev, st.st_ino, st.st_size,
                                  st.st_mtime_ns, st.st_ctime_ns)
    return result

def diagnostics(text):
    return [line for line in text.splitlines()
            if line.startswith(TYPE + ": unsupported ")]

def core_diagnostics(text):
    return re.findall(r"Invalid (read|write) at addr (0x[0-9A-Fa-f]+), size ([0-9]+), "
                      r"region '([^']*)', reason: ([^\r\n]+)", text)

class ConfigRig(Rig):
    """Unchanged audited protocol/cleanup methods; construction stays paused."""
    def __init__(self, args, directory, *, enabled=True, binary=None,
                 incoming=False, disk=None, startup_failure=False,
                 only_migratable=False, rpmh_profile="off"):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=False)
        self.sockets = Path(tempfile.mkdtemp(prefix="gmu-rpmh-"))
        self.process, self.peers, self.closed = None, {}, False
        self.expected_failure, self.expected_exit = startup_failure, int(startup_failure)
        self.request_id, self.clock_ns = 0, 0
        self.count = dict(qom_get=0, qom_set=0, qtest=0, memory=0,
                          device_mmio=0, ram=0, cont=0)
        self.events, self.irq_events, self.waits = [], [], []
        self.irq, self.intercepted = {0: False, 1: False}, False
        self.logs = {name: (self.directory / name).open("wb")
                     for name in ("qemu.stdout", "qemu.stderr")}
        self.protocol = (self.directory / "protocol.jsonl").open("w")
        machine = BASE_MACHINE.replace("rpmh-profile=off",
                                       "rpmh-profile=" + rpmh_profile)
        if enabled is not None:
            machine += "," + FLAG + "=" + ("on" if enabled else "off")
        command = [str(binary or args.qemu), "-machine", machine,
                   "-accel", "qtest", "-m", "128M", "-smp", "8", "-S",
                   "-display", "none", "-monitor", "none",
                   "-serial", "null", "-serial", "null",
                   "-d", "unimp,guest_errors,invalid_mem",
                   "-qmp", f"unix:{self.sockets}/m,server=on,wait=off",
                   "-qtest", f"unix:{self.sockets}/t,server=on,wait=off",
                   "-qtest-log", str(self.directory / "qtest-server.log")]
        if disk:
            assert "," not in str(disk) and "\n" not in str(disk)
            command += ["-drive", f"if=none,id=gmu-snapshot,file={disk},format=qcow2"]
        if incoming:
            command += ["-incoming", "defer"]
        if only_migratable:
            command += ["-only-migratable"]
        self.command_line = command
        put_json(self.directory / "command.json", command)
        try:
            self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                            stdout=self.logs["qemu.stdout"],
                                            stderr=self.logs["qemu.stderr"])
            put_json(self.directory / "child.json",
                     {"pid": self.process.pid, "created_by_this_fixture": True,
                      "signals_to_preexisting_processes": False})
            if startup_failure:
                # A rejected realization may exit between poll and connect.
                # Wait first; no expected-failure child receives any protocol.
                self.wait_exit(20)
                return
            self.peers["qmp"] = self.connect("m", "qmp")
            greeting = json.loads(self.peers["qmp"].receive())
            self.record({"qmp_receive": greeting})
            assert "QMP" in greeting, greeting
            self.monitor("qmp_capabilities")
            self.peers["qtest"] = self.connect("t", "qtest")
        except BaseException:
            self.close()
            raise

    def qt(self, command):
        result = super().qt(command)
        fields = command.split()
        if fields[0] in ("readb", "readw", "readl", "readq",
                         "writeb", "writew", "writel", "writeq"):
            address = int(fields[1], 0)
            if any(base <= address < base + BANK_SIZE for _, base in BANKS):
                self.count["device_mmio"] += 1
        return result

    def qom(self, prop, path=DEVICE):
        return self.monitor("qom-get", {"path": path, "property": prop})

    def put(self, bank, offset, value, width="l"):
        return self.qt(f"write{width} {BANKS[bank][1] + offset:#x} {value:#x}")

    def get(self, bank, offset, width="l"):
        return self.qt(f"read{width} {BANKS[bank][1] + offset:#x}")

    def state(self):
        row = {name: self.qom(name) for name in FIELDS}
        assert type(row["reference-identity"]) is int and row["reference-identity"] == IDENTITY
        assert type(row["valid-write-mask"]) is int and 0 <= row["valid-write-mask"] < 1 << 19
        assert row["enabled-reference"] is True
        assert row["sequencer-execution-modeled"] is False and row["ack-source-bound"] is False
        words = row["latched-config-words-hex"]
        assert type(words) is str and re.fullmatch(r"[0-9a-f]{152}", words), row
        assert all(type(row[k]) is int and 0 <= row[k] <= 0xffffffffffffffff
                   for k in COUNTERS)
        return row

    def legacy(self):
        row = {name: self.qom(name, GMU) for name in LEGACY_COUNTERS}
        assert all(type(value) is int and value >= 0 for value in row.values())
        return row

    def quiet(self, before=None):
        state = self.monitor("query-status")
        assert state["running"] is False, state
        assert self.count["cont"] == self.count["ram"] == 0
        assert self.qom("enabled", "/machine/qfprom-gpu") is False
        assert self.qom("mainline-word-mode", "/machine/qfprom-gpu") is False
        if before is not None:
            assert self.legacy() == before
        if self.intercepted:
            assert self.qt("endianness") == ["little"]
            assert not any(self.irq.values())
            assert not any(x["action"] == "raise" for x in self.irq_events)
        return {"status": state, "legacy_gmu": self.legacy(),
                "ram_commands": self.count["ram"], "cont_commands": self.count["cont"],
                "irq_raises": sum(x["action"] == "raise" for x in self.irq_events)}

def pure(r):
    counts = dict(r.count)
    first, second = r.state(), r.state()
    assert first == second
    assert r.count["qom_get"] - counts["qom_get"] == 2 * len(FIELDS)
    assert all(r.count[key] == value for key, value in counts.items() if key != "qom_get")
    return first

def zero_state(row):
    assert row["valid-write-mask"] == 0
    assert row["latched-config-words-hex"] == "00000000" * 19
    assert all(row[k] == 0 for k in COUNTERS)
    # The zero valid mask denotes no accepted configuration, not physical POR.

def mapping(r, enabled):
    text = r.monitor("human-monitor-command", {"command-line": "info mtree -f"})
    (r.directory / "active-memory-map.txt").write_text(text)
    # GMU already aliases the physical RSCC range into its private address
    # space. Only the AP system FlatView establishes these two physical owners.
    views = re.split(r"(?m)^FlatView #[0-9]+\r?\n", text)
    system = [view for view in views
              if re.search(r'(?m)^ AS "memory", root: system\r?$', view)]
    assert len(system) == 1, "Exactly one AP system FlatView is required"
    leaves = {(int(a, 16), int(b, 16), name) for a, b, name in re.findall(
        r"([0-9a-fA-F]+)-([0-9a-fA-F]+) .*: (rscc-config|pdc-config)(?:\s|$)",
        system[0])}
    expected = {(base, base + BANK_SIZE - 1, name + "-config")
                for name, base in BANKS} if enabled else set()
    assert leaves == expected, (leaves, expected)
    return sorted(leaves)

def accept(r, index):
    bank, offset, value = TABLE[index]
    before, log_before = r.state(), r.stderr()
    reply = r.put(bank, offset, value)
    expected = dict(before)
    expected["accepted-writes"] += 1
    expected["valid-write-mask"] |= 1 << index
    words = [int(before["latched-config-words-hex"][i:i + 8], 16)
             for i in range(0, 152, 8)]
    words[index] = value
    expected["latched-config-words-hex"] = "".join(f"{x:08x}" for x in words)
    actual = r.state()
    assert actual == expected, (index, actual, expected)
    assert diagnostics(r.stderr()) == diagnostics(log_before)
    assert core_diagnostics(r.stderr()) == core_diagnostics(log_before)
    return {"index": index, "window": bank, "address": hex(BANKS[bank][1] + offset),
            "value": f"0x{value:08x}", "after": actual, "protocol_reply": reply}

def reject(r, bank, offset, *, write=False, width="l", value=None):
    size = SIZE[width]
    assert 0 <= offset and offset + size <= BANK_SIZE
    operation = "write" if write else "read"
    before, log_before = r.state(), r.stderr()
    if write:
        assert value is not None and 0 <= value < 1 << (size * 8)
        reply = r.put(bank, offset, value, width)
    else:
        reply = r.get(bank, offset, width)
    line = (f"{TYPE}: unsupported {operation} window={bank} "
            f"offset={offset:#x} size={size}")
    added = diagnostics(r.stderr())[len(diagnostics(log_before)):]
    assert added == [line], (operation, bank, offset, width, added, line)
    assert core_diagnostics(r.stderr()) == core_diagnostics(log_before)
    expected = dict(before)
    expected["rejected-writes" if write else "rejected-reads"] += 1
    actual = r.state()
    assert actual == expected, (operation, bank, offset, width, actual, expected)
    return {"operation": operation, "window": bank, "offset": hex(offset),
            "size": size, "value": None if value is None else hex(value),
            "diagnostic": line, "protocol_reply": reply,
            "single_rejection": True, "latches_mask_and_accepted_unchanged": True,
            "qtest_ok_is_memtx_result": False, "read_error_bytes_used_as_data": False}

def immutable(r):
    values = {
        "reference-identity": IDENTITY ^ 1, "enabled-reference": False,
        "valid-write-mask": 1, "latched-config-words-hex": "ffffffff" * 19,
        "accepted-writes": 99, "rejected-reads": 99, "rejected-writes": 99,
        "sequencer-execution-modeled": True, "ack-source-bound": True,
    }
    changes = [(DEVICE, key, value) for key, value in values.items()]
    changes += [("/machine", FLAG, False), (GMU, "rpmh-config-reference", False)]
    rows = []
    for path, key, value in changes:
        before, legacy = r.state(), r.legacy()
        result = r.raw_monitor("qom-set", {"path": path, "property": key, "value": value})
        assert result.get("error", {}).get("class") == "GenericError" and "return" not in result, result
        assert key in result["error"]["desc"], result
        if path == "/machine":
            assert FIXED in result["error"]["desc"], result
        assert r.state() == before and r.legacy() == legacy
        assert r.qom("rpmh-config-reference", GMU) is True
        rows.append({"path": path, "property": key, "error": result["error"]})
    return rows

def off_state(r, *, old=False):
    children = r.monitor("qom-list", {"path": "/machine"})
    assert not any(row["name"] == "gmu-rpmh-config" for row in children), children
    if old:
        props = r.monitor("qom-list", {"path": GMU})
        assert "rpmh-config-reference" not in {row["name"] for row in props}, props
    else:
        assert r.qom(FLAG, "/machine") is False
        assert r.qom("rpmh-config-reference", GMU) is False
    state = r.legacy()
    assert all(value == 0 for value in state.values()), state
    return state

def unmapped_off(r):
    rows = []
    for bank, offset, value in (TABLE[0], TABLE[-1]):
        address = BANKS[bank][1] + offset
        for write in (False, True):
            before, log_before = r.legacy(), r.stderr()
            reply = r.put(bank, offset, value) if write else r.get(bank, offset)
            added = core_diagnostics(r.stderr())[len(core_diagnostics(log_before)):]
            expected = ("write" if write else "read", address, 4, "(null)", "rejected")
            decoded = [(op, int(addr, 16), int(size), region, reason)
                       for op, addr, size, region, reason in added]
            assert decoded == [expected], (added, expected)
            assert diagnostics(r.stderr()) == diagnostics(log_before)
            assert r.legacy() == before
            rows.append({"address": hex(address), "write": write, "core_diagnostic": added,
                         "protocol_reply": reply})
    return rows

def locate_gmu_section(raw):
    """Only one ordinary GMU v2 FULL section; no whole-machine wire decoder."""
    assert raw[:8] == b"QEVM\x00\x00\x00\x03"
    name = GMU_SECTION.encode()
    needle = bytes([len(name)]) + name
    found, start = [], 0
    while True:
        at = raw.find(needle, start)
        if at < 0:
            break
        start = at + 1
        head, body = at - 5, at + len(needle) + 8
        if head >= 8 and raw[head] in (1, 4):
            found.append((head, body))
    assert len(found) == 1, found
    head, body = found[0]
    assert raw[head] == 4
    assert struct.unpack_from(">II", raw, body - 8) == (0, GMU_VERSION)
    section_id = struct.unpack_from(">I", raw, head + 1)[0]
    payload = raw[body:body + GMU_V2_BYTES]
    assert len(payload) == GMU_V2_BYTES
    assert raw[body + GMU_V2_BYTES:body + GMU_V2_BYTES + 5] == (
        b"\x7e" + struct.pack(">I", section_id))
    assert payload[GMU_REG_BYTES] in (0, 1) and payload[GMU_REG_BYTES + 1] in (0, 1)
    counters = dict(zip(LEGACY_COUNTERS, struct.unpack(">5Q", payload[-40:])))
    assert all(value == 0 for value in counters.values()), counters
    info = {"name": GMU_SECTION, "section_type": 4, "instance": 0, "version": 2,
            "payload_offset": body, "payload_bytes": len(payload),
            "payload_sha256": hashlib.sha256(payload).hexdigest(),
            "register_bytes": GMU_REG_BYTES,
            "held_reset": bool(payload[GMU_REG_BYTES]),
            "gpu_busy": bool(payload[GMU_REG_BYTES + 1]),
            "cx_irq_setup": payload[GMU_REG_BYTES + 2],
            "counter_epoch": struct.unpack_from(">q", payload, GMU_REG_BYTES + 3)[0],
            "watchdog_epoch": struct.unpack_from(">q", payload, GMU_REG_BYTES + 11)[0],
            "watchdog_expiry": struct.unpack_from(">q", payload, GMU_REG_BYTES + 19)[0],
            "legacy_counters": counters, "complete_footer_verified": True,
            "whole_machine_payload_oracle_claimed": False}
    return info, payload

def save_stream(r, path):
    before = r.legacy()
    r.monitor("migrate", file_channels(path))
    result = r.migrate_wait()
    status = r.monitor("query-status")
    assert status["running"] is False and status["status"] == "postmigrate", status
    assert r.legacy() == before and r.count["cont"] == 0
    section, _ = locate_gmu_section(path.read_bytes())
    record = {"file": identity(path), "query_migrate": result,
              "query_status": status, "section": section}
    put_json(Path(str(path) + ".section.json"), record)
    return record

def compare_gmu_streams(first, second):
    info_a, payload_a = locate_gmu_section(first.read_bytes())
    info_b, payload_b = locate_gmu_section(second.read_bytes())
    assert payload_a == payload_b, (info_a, info_b)
    return {"first": info_a, "second": info_b, "all_v2_payload_bytes_equal": True}

def source_stream(args, out, name, path, *, binary=None, disk=None):
    r = ConfigRig(args, out / name, enabled=None, binary=binary, disk=disk)
    try:
        before = off_state(r, old=binary is not None)
        observed = {"mapping": mapping(r, False), "legacy_before": before,
                    "unmapped": unmapped_off(r), "quiet": r.quiet(before)}
        if disk:
            answer = r.monitor("human-monitor-command", {"command-line": "savevm gmu-off"})
            assert answer == "", answer
            observed["snapshot_name"] = "gmu-off"
        observed["saved"] = save_stream(r, path)
        observed["quiet_after"] = r.quiet(before)
        return observed
    finally:
        r.close()

def receive_off(args, out, name, path, exported, *, binary=None):
    initial_file = identity(path)
    r = ConfigRig(args, out / name, enabled=None, binary=binary, incoming=True)
    try:
        before = off_state(r, old=binary is not None)
        response = r.monitor("migrate-incoming", file_channels(path))
        migration = r.migrate_wait()
        after = off_state(r, old=binary is not None)
        assert after == before
        observed = {"incoming_response": response, "migration": migration,
                    "quiet": r.quiet(before), "mapping": mapping(r, False)}
        observed["saved"] = save_stream(r, exported)
        observed["wire_comparison"] = compare_gmu_streams(path, exported)
        assert r.count["memory"] == r.count["cont"] == 0
        return observed
    finally:
        r.close()
        assert identity(path) == initial_file

def incoming_rejected(args, out, name, path):
    initial_file = identity(path)
    r = ConfigRig(args, out / name, incoming=True)
    r.expected_failure, r.expected_exit = True, 1
    try:
        initial = pure(r)
        zero_state(initial)
        assert r.qom("rpmh-config-reference", GMU) is True
        assert BLOCKED not in r.stderr()
        response, eof = None, None
        try:
            response = r.raw_monitor("migrate-incoming", file_channels(path))
        except EOFError as exc:
            # A load failure is allowed to close its protocol after the command.
            # Other errors/timeouts/quit failures remain fatal test failures.
            eof = str(exc)
        assert r.wait_exit(30) == 1
        text = r.stderr()
        assert BLOCKED in text and "load of migration failed" in text.lower(), text
        assert r.count["memory"] == r.count["cont"] == 0
        return {"input": initial_file, "initial_config": initial,
                "qmp_response": response, "incoming_eof": eof,
                "specific_diagnostic": BLOCKED, "actual_exit": 1,
                "source_stream_modified": False,
                "whole_machine_state_unchanged_claimed": False}
    finally:
        r.close()
        assert identity(path) == initial_file

def snapshot_rejections(args, out, name, disk, *, check_save=True):
    r = ConfigRig(args, out / name, disk=disk)
    try:
        before = pure(r)
        row = {"initial": before}
        if check_save:
            answer = r.monitor("human-monitor-command",
                               {"command-line": "savevm gmu-enabled"})
            assert BLOCKED in answer, answer
            assert r.state() == before
            row["savevm_error"] = answer
        log_before_load = r.stderr()
        answer = r.monitor("human-monitor-command", {"command-line": "loadvm gmu-off"})
        added_stderr = r.stderr()[len(log_before_load):]
        assert BLOCKED in answer or BLOCKED in added_stderr, (answer, added_stderr)
        assert answer, answer
        assert r.state() == before
        assert r.qom("rpmh-config-reference", GMU) is True
        r.quiet()
        row["loadvm_error"] = answer
        row["new_config_unchanged"] = True
        row["whole_machine_state_unchanged_claimed"] = False
        return row
    finally:
        r.close()

def image_create(args, path):
    argv = [str(args.qemu_img), "create", "-f", "qcow2", str(path), "1M"]
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=30)
    row = {"argv": argv, "exit_code": proc.returncode,
           "actually_waited_and_reaped": True, "stdout": proc.stdout,
           "stderr": proc.stderr}
    assert proc.returncode == 0, row
    return row

def rpmh_conflicts_rejected(args, out):
    results = []
    for profile in ("reference", "file"):
        r = ConfigRig(args, out / ("rpmh-" + profile + "-rejected"),
                      startup_failure=True, rpmh_profile=profile)
        try:
            assert r.process.returncode == 1
            assert PROFILE_CONFLICT in r.stderr(), r.stderr()
            assert not r.peers and all(value == 0 for value in r.count.values())
            results.append({"rpmh_profile": profile, "exit_code": 1,
                            "diagnostic": PROFILE_CONFLICT,
                            "no_protocols_opened": True})
        finally:
            r.close()
    return results

def component(r, checks, rejected):
    result = {"initial": pure(r)}
    zero_state(result["initial"])
    assert r.qom("rpmh-config-reference", GMU) is True
    checks.append(EXPECTED[0])
    baseline = r.legacy()
    assert all(value == 0 for value in baseline.values())
    result["mapping"] = mapping(r, True)
    r.qt(f"irq_intercept_out {GMU} sysbus-irq")
    r.intercepted = True
    result["quiet_initial"] = r.quiet(baseline)
    checks.append(EXPECTED[1])

    # Both halves would be valid exact writes if a bad memory implementation
    # split this access. No configuration has yet been accepted.
    rejected.append(reject(r, 0, 0x600, write=True, width="q",
                           value=0xe1a1ebabeaaae5a0))
    rejected.append(reject(r, 0, 0x034, write=True, width="q", value=0))
    assert r.state()["valid-write-mask"] == r.state()["accepted-writes"] == 0
    checks.append(EXPECTED[2])

    result["linux_writes"] = [accept(r, i) for i in range(19)]
    assert r.state()["valid-write-mask"] == (1 << 19) - 1
    assert r.state()["latched-config-words-hex"] == "".join(f"{v:08x}" for _, _, v in TABLE)
    checks.append(EXPECTED[3])
    result["repeated_writes"] = [accept(r, i) for i in range(19)]
    assert r.state()["accepted-writes"] == 38
    r.quiet(baseline)
    checks.append(EXPECTED[4])

    for bank, offset, value in TABLE:
        rejected.append(reject(r, bank, offset, write=True, value=value ^ 1))
    checks.append(EXPECTED[5])
    for value in (0x00010000, 0x01010000, 0x81000000, 0xffffffff):
        rejected.append(reject(r, 0, 0x10, write=True, value=value))
    for value in (0, 1, 0x80000000, 0xffffffff):
        rejected.append(reject(r, 1, 0x4500, write=True, value=value))
    checks.append(EXPECTED[6])

    for bank, offset in ((0, 0x600), (1, 0x4520)):
        for width in ("b", "w", "q"):
            rejected.append(reject(r, bank, offset, write=True, width=width, value=0))
            rejected.append(reject(r, bank, offset, width=width))
        for delta in (1, 2, 3):
            rejected.append(reject(r, bank, offset + delta, write=True, value=0))
            rejected.append(reject(r, bank, offset + delta))
    checks.append(EXPECTED[7])
    for bank, offset, _ in TABLE:
        rejected.append(reject(r, bank, offset))
    checks.append(EXPECTED[8])
    for bank, offsets in ((0, (0, 4, 0xc, 0x14, 0x30, 0x4c, 0x404, 0x614, 0xfffc)),
                          (1, (0, 0x44fc, 0x4504, 0x4510, 0x4514, 0x4524, 0xfffc))):
        for offset in offsets:
            rejected.append(reject(r, bank, offset))
            rejected.append(reject(r, bank, offset, write=True, value=0))
    checks.append(EXPECTED[9])

    result["immutable"] = immutable(r)
    checks.append(EXPECTED[10])
    before_time = r.state()
    advanced = int(r.qt("clock_step 100000000")[0], 0)
    assert advanced >= 100000000
    assert r.state() == before_time
    result["quiet_after_time"] = r.quiet(baseline)
    result["before_reset"] = r.state()
    assert result["before_reset"]["accepted-writes"] == 38
    assert result["before_reset"]["rejected-writes"] == 57
    assert result["before_reset"]["rejected-reads"] == 47
    assert len(rejected) == 104
    checks.append(EXPECTED[11])

    r.monitor("system_reset")
    zero_state(r.state())
    assert r.qom("rpmh-config-reference", GMU) is True
    result["after_reset"] = pure(r)
    r.quiet()
    checks.append(EXPECTED[12])
    result["reverse_order_writes"] = [accept(r, i) for i in reversed(range(19))]
    assert r.state()["accepted-writes"] == 19
    assert r.state()["valid-write-mask"] == (1 << 19) - 1
    assert r.state()["latched-config-words-hex"] == "".join(f"{v:08x}" for _, _, v in TABLE)
    r.quiet()
    checks.append(EXPECTED[13])

    before_migration = r.state()
    response = r.raw_monitor("migrate", file_channels(r.directory / "blocked.mig"))
    assert "return" not in response and BLOCKED in response.get("error", {}).get("desc", ""), response
    assert r.monitor("query-migrate").get("status") != "completed"
    assert r.state() == before_migration
    result["outgoing_error"] = response["error"]
    result["final"] = r.state()
    result["quiet_final"] = r.quiet()
    checks.append(EXPECTED[14])
    return result

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--qemu-img", default="qemu-img")
    parser.add_argument("--legacy-qemu", type=Path,
                        help="optional genuine 734/f262 binary; its exact bytes/SHA are required")
    args = parser.parse_args()
    args.qemu, args.out = args.qemu.resolve(), args.out.resolve()
    found = shutil.which(args.qemu_img)
    if found is None:
        parser.error("An executable qemu-img is required")
    args.qemu_img = Path(found).resolve()
    for path in (args.qemu, args.qemu_img):
        if not path.is_file() or not os.access(path, os.X_OK):
            parser.error("Executable QEMU and qemu-img files are required")
    if args.legacy_qemu:
        args.legacy_qemu = args.legacy_qemu.resolve()
        if not args.legacy_qemu.is_file() or not os.access(args.legacy_qemu, os.X_OK):
            parser.error("The genuine legacy QEMU must be executable")
    assert len(TABLE) == 19 and len({(bank, off) for bank, off, _ in TABLE}) == 19
    assert len(EXPECTED) == len(set(EXPECTED)) == 25
    assert GMU_V2_BYTES == 196675
    assert "," not in str(args.out) and "\n" not in str(args.out)
    args.out.mkdir(parents=True, exist_ok=False)
    streams = args.out / "streams"
    streams.mkdir()
    started = time.monotonic()
    inputs = {"binary": identity(args.qemu), "test": identity(Path(__file__).resolve()),
              "helper": identity(HELPER_PATH), "qemu_img": identity(args.qemu_img)}
    if args.legacy_qemu:
        old = identity(args.legacy_qemu)
        assert old["bytes"] == LEGACY_BYTES and old["sha256"] == LEGACY_SHA, old
        inputs["legacy_binary"] = old
    checks, comparisons, rejected = [], [], []
    report = {"schema": "tb371fc-gmu-rpmh-config-compiled-v1", "passed": False,
              "checks": checks, "expected_checks": list(EXPECTED),
              "expected_check_count": 25, "legacy_comparisons": comparisons,
              "access_rejections": rejected, "expected_access_rejections": 104,
              "input_before": inputs,
              "counter_saturation_runtime_covered": False,
              "autonomous_dma_semantics_tested": False,
              "implementation_base": "ddbcf75d9cb4e2c1a2b82b04c5099b1abf8a0114",
              "initial_production_commit": "261f7c567d5f07c2c2526108533412a8c79007d7",
              "source_contract": "native09 source/ELF/DT-qualified A650 17 RSCC + 2 PDC writes",
              "guest_cpu_executed": False, "native_kernel_executed": False,
              "irq_injected": False, "ack_or_sequencer_completion_injected": False,
              "firmware_ready_or_gpu_frame_proven": False, "ram_commands": 0,
              "test_oracle_reads_device_implementation": False,
              "qtest_ok_is_memtx_result": False, "automatic_retries": 0,
              "genuine_legacy_binary_tested": bool(args.legacy_qemu)}
    try:
        r = ConfigRig(args, args.out / "component")
        try:
            report["component"] = component(r, checks, rejected)
        finally:
            r.close()

        r = ConfigRig(args, args.out / "only-migratable-rejected",
                      startup_failure=True, only_migratable=True)
        try:
            assert r.process.returncode == 1
            assert BLOCKED in r.stderr(), r.stderr()
            assert not r.peers and all(value == 0 for value in r.count.values())
            report["only_migratable"] = {"exit_code": 1, "diagnostic": BLOCKED,
                                         "no_protocols_opened": True}
        finally:
            r.close()
        checks.append(EXPECTED[15])

        disk = args.out / "current-snapshots.qcow2"
        report["snapshot_image_create"] = [image_create(args, disk)]
        current = streams / "current-off.mig"
        report["current_source"] = source_stream(
            args, args.out, "default-off-source", current, disk=disk)
        checks.extend(EXPECTED[16:18])
        r = ConfigRig(args, args.out / "explicit-off-only-migratable",
                      enabled=False, only_migratable=True)
        try:
            before = off_state(r)
            report["explicit_off"] = {"legacy": before, "mapping": mapping(r, False),
                                      "unmapped": unmapped_off(r), "quiet": r.quiet(before)}
        finally:
            r.close()
        checks.append(EXPECTED[18])

        current_return = streams / "current-return.mig"
        report["current_receiver"] = receive_off(
            args, args.out, "current-off-receiver", current, current_return)
        checks.append(EXPECTED[19])
        report["current_incoming_rejection"] = incoming_rejected(
            args, args.out, "current-off-incoming-rejected", current)
        checks.append(EXPECTED[20])
        report["current_snapshot_rejections"] = snapshot_rejections(
            args, args.out, "current-snapshot-rejections", disk)
        checks.extend(EXPECTED[21:23])

        if args.legacy_qemu:
            old_disk = args.out / "genuine-old-snapshots.qcow2"
            report["snapshot_image_create"].append(image_create(args, old_disk))
            old_stream = streams / "genuine-old-off.mig"
            old_source = source_stream(args, args.out, "genuine-old-source",
                                       old_stream, binary=args.legacy_qemu, disk=old_disk)
            old_current_wire = compare_gmu_streams(current, old_stream)
            old_rejected = incoming_rejected(
                args, args.out, "genuine-old-incoming-rejected", old_stream)
            old_snapshot = snapshot_rejections(
                args, args.out, "genuine-old-snapshot-rejected", old_disk, check_save=False)
            comparisons.append({
                "name": "genuine-734-off-v2-stream-and-snapshot-rejected-by-enabled-guard",
                "source": old_source, "old_current_v2_wire": old_current_wire,
                "incoming": old_rejected, "loadvm": old_snapshot,
            })
            legacy_return = streams / "genuine-old-return.mig"
            old_received = receive_off(
                args, args.out, "genuine-old-receiver", current, legacy_return,
                binary=args.legacy_qemu)
            final_stream = streams / "current-after-genuine-old.mig"
            new_received = receive_off(
                args, args.out, "current-receives-genuine-old-return",
                legacy_return, final_stream)
            comparisons.append({
                "name": "new-off-to-genuine-734-off-to-new-off-v2-byte-exact-roundtrip",
                "old_received": old_received, "new_received": new_received,
                "first_to_last_wire": compare_gmu_streams(current, final_stream),
            })

        report["rpmh_profile_conflicts"] = rpmh_conflicts_rejected(args, args.out)
        checks.append(EXPECTED[23])

        processes = verify_cleanup(args.out)
        names = {row["fixture"] for row in processes}
        wanted = EXPECTED_PROCESS_NAMES | (LEGACY_PROCESS_NAMES if args.legacy_qemu else set())
        assert names == wanted and len(processes) == len(wanted), (names, wanted)
        for row in processes:
            assert row["exit_code"] == int(row["fixture"] in EXIT1_NAMES), row
            assert row["counters"]["cont"] == row["counters"]["ram"] == 0, row
        report["processes"] = processes
        report["expected_qemu_process_count"] = len(wanted)
        checks.append(EXPECTED[24])
        assert checks == list(EXPECTED), checks
        assert len(comparisons) == (2 if args.legacy_qemu else 0)
        after = {name: identity(value["path"]) for name, value in inputs.items()}
        report["input_after"] = after
        assert after == inputs
        report["passed"] = True
    except BaseException:
        report["error"] = traceback.format_exc()
        raise
    finally:
        report["check_count"] = len(checks)
        report["legacy_comparison_count"] = len(comparisons)
        report["access_rejection_count"] = len(rejected)
        report["runtime_seconds"] = time.monotonic() - started
        put_json(args.out / "result.json", report)
    print(json.dumps({"passed": True, "checks": len(checks),
                      "legacy_comparisons": len(comparisons),
                      "qemu_processes": len(report["processes"]),
                      "result": str(args.out / "result.json")}, sort_keys=True))

if __name__ == "__main__":
    main()
