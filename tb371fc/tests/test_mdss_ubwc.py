#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Compiled opt-in MDSS configuration, supplier and child-level tests.

Only QMP/QTest is executed. The four child IRQ inputs have no production
producers; nonzero levels below are explicit fixtures, not frame completion.
Normal migration streams are retained unmodified. No Linux boot is attested.
"""
import argparse
import json
from pathlib import Path
import re
import subprocess
import tempfile
import time
import traceback

from qce_bam_test_transport import Rig, file_channels, put_json, sha

TYPE, DEVICE = "qcom-sm8250-mdss-ubwc", "/machine/mdss-ubwc"
GDSC, DISPCC = "/machine/mdss-gdsc", "/machine/dispcc"
BASE, GDSC_BASE, CC = 0x0ae00000, 0x0af03000, 0x0af00000
GIC_PENDING, GIC_CLEAR, GIC_BIT = 0x17a0020c, 0x17a0028c, 1 << 19
OFFSETS, MASKS, SM8250 = (0x144, 0x150, 0x154), (0x107f, 3, 1), (0x103e, 2, 1)
LEAVES, CHILD_BITS = (0x10,) + OFFSETS, (0, 4, 5, 12)
CLOCKS = (("iface", "disp_cc_mdss_ahb_clk", 0x22bc, 0x2080),
          ("core", "disp_cc_mdss_mdp_clk", 0x20c8, 0x200c))
PERIOD = (1_000_000_000 << 32) // 19_200_000
MACHINE = ("tb371fc,gcc-boot-configured=off,ufs-enabled=off,"
           "rpmh-profile=off,rpmh-boot-configured=off")
FIELDS = ("enabled-profile", "reference-identity", "configuration-words",
          "mapped-bytes", "irq-mask", "physical-base", "power-known", "power-on",
          "register-accessible", "configuration-matches-sm8250", "irq-level",
          "child-level-bits", "input.iface.period", "input.core.period")
REQUIRED = (
    "default_off", "cold_identity", "literal_configuration", "supplier_gates",
    "strict_accesses", "child_irq_levels", "gic_spi83", "reset_and_retention",
    "migrate_asserted", "migrate_clear_target", "migrate_powered_off",
    "owned_children_reaped",
)

if not __debug__:
    raise SystemExit("Acceptance requires assertions; do not use -O.")


class UbwcRig(Rig):
    """Keep the shared owned-child transport; only the launch profile differs."""

    def __init__(self, args, directory, *, enabled=True, incoming=False,
                 extra_globals=()):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=False)
        self.sockets = Path(tempfile.mkdtemp(prefix="mdssubwc-"))
        self.process = None
        self.peers = {}
        self.closed = False
        self.expected_failure, self.expected_exit = False, 0
        self.request_id = self.clock_ns = 0
        self.count = dict(qom_get=0, qom_set=0, qtest=0, memory=0,
                          device_mmio=0, ram=0, cont=0)
        self.events, self.irq_events, self.waits = [], [], []
        self.irq, self.intercepted = {0: False}, False
        self.logs = {name: (self.directory / name).open("wb")
                     for name in ("qemu.stdout", "qemu.stderr")}
        self.protocol = (self.directory / "protocol.jsonl").open("w")
        command = [str(Path(args.qemu).resolve()), "-machine", MACHINE,
                   "-accel", "qtest", "-m", "128M", "-smp", "8", "-S",
                   "-display", "none", "-monitor", "none", "-serial", "null",
                   "-serial", "null", "-d", "unimp,guest_errors,invalid_mem",
                   "-qmp", f"unix:{self.sockets}/m,server=on,wait=off",
                   "-qtest", f"unix:{self.sockets}/t,server=on,wait=off",
                   "-qtest-log", str(self.directory / "qtest-server.log"),
                   "-global", "qcom-mdss-gdsc.enabled-reference=on",
                   "-global", "qcom-sm8250-dispcc.enabled-reference=on"]
        if enabled is not None:
            command += ["-global", TYPE + ".enabled-reference=" +
                        ("on" if enabled else "off")]
        for prop in extra_globals:
            command += ["-global", prop]
        if incoming:
            command += ["-incoming", "defer"]
        self.command_line = command
        put_json(self.directory / "command.json", command)
        try:
            self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                             stdout=self.logs["qemu.stdout"],
                                             stderr=self.logs["qemu.stderr"])
            put_json(self.directory / "child.json", {"pid": self.process.pid,
                     "created_by_this_fixture": True,
                     "signals_to_preexisting_processes": False})
            self.peers["qmp"] = self.connect("m", "qmp")
            greeting = json.loads(self.peers["qmp"].receive())
            self.record({"qmp_receive": greeting})
            assert "QMP" in greeting
            self.monitor("qmp_capabilities")
            self.peers["qtest"] = self.connect("t", "qtest")
            if not incoming:
                self.monitor("cont")
        except BaseException:
            self.close()
            raise

    def qget(self, path, prop):
        return self.monitor("qom-get", {"path": path, "property": prop})

    def qom(self, prop):
        return self.qget(DEVICE, prop)

    def get(self, address, width="l"):
        self.count["device_mmio"] += 1
        return int(self.qt(f"read{width} {address:#x}")[0], 0)

    def put(self, address, value, width="l"):
        self.count["device_mmio"] += 1
        self.qt(f"write{width} {address:#x} {value:#x}")

    def state(self):
        return {**{name: self.qom(name) for name in FIELDS},
                "registers": [self.qom(f"reg.{o:03x}") for o in OFFSETS]}

    def step(self, ns):
        actual = int(self.qt(f"clock_step {ns}")[0], 0)
        assert actual == self.clock_ns + ns
        self.clock_ns = actual

    def set_clock(self, ns):
        actual = int(self.qt(f"clock_set {ns}")[0], 0)
        assert actual == ns
        self.clock_ns = actual

    def power(self, *, known=True, on=True, collapse=False):
        # MACHINE disables RPMh: these are disconnected provider inputs.
        self.qt(f"set_irq_in {GDSC} parent-on 0 {int(on)}")
        self.qt(f"set_irq_in {GDSC} parent-known 0 {int(known)}")
        self.put(GDSC_BASE, int(collapse))
        assert self.qom("power-known") == self.qget(GDSC, "domain0.state-known")
        assert self.qom("power-on") == self.qget(GDSC, "domain0.powered")

    def clocks(self):
        for _name, _output, command, _branch in CLOCKS:
            self.put(CC + command + 4, 0x100001)
            self.put(CC + command, 3)
        self.step(1000)
        for name, output, command, branch in CLOCKS:
            assert self.get(CC + command) & 1 == 0
            self.put(CC + branch, 1)
            assert self.qom(f"input.{name}.period") == PERIOD
            assert self.qget(DISPCC + "/" + output, "qtest-clock-period") == PERIOD

    def supply(self):
        self.power()
        self.clocks()
        assert self.qom("register-accessible")

    def configure(self):
        before = self.stderr()
        for offset, value in zip(OFFSETS, SM8250):
            self.put(BASE + offset, value)
        assert self.stderr() == before
        assert [self.get(BASE + offset) for offset in OFFSETS] == list(SM8250)
        assert self.qom("configuration-matches-sm8250")

    def child(self, index, value):
        self.qt(f"set_irq_in {DEVICE} child-irq {index} {int(value)}")

    def intercept(self):
        assert not self.intercepted
        self.qt(f"irq_intercept_out {DEVICE} sysbus-irq")
        self.intercepted = True

    def expect_irq(self, level):
        assert self.qt("endianness") == ["little"]
        assert self.qom("irq-level") is bool(level)
        if self.intercepted:
            assert self.irq[0] is bool(level), self.irq_events

    def reject(self, offset, reason, *, write=True, width="l", value=0):
        before, previous = self.state(), self.stderr()
        if write:
            self.put(BASE + offset, value, width)
        else:
            self.get(BASE + offset, width)
        size = {"b": 1, "w": 2, "l": 4, "q": 8}[width]
        expected = (f"{TYPE}: rejected {'write' if write else 'read'} "
                    f"offset={offset:#x} size={size} value={value if write else 0:#x} "
                    f"reason={reason}")
        added = self.stderr()[len(previous):].splitlines()
        assert added.count(expected) == 1, (expected, added)
        assert len([line for line in added if TYPE + ": rejected" in line]) == 1
        assert self.state() == before


def default_off(r):
    assert r.qom("enabled-reference") is False
    r.power()
    r.clocks()
    for offset in LEAVES:
        r.reject(offset, "reference-disabled")
        r.reject(offset, "reference-disabled", write=False)
    assert r.state()["registers"] == [0, 0, 0]
    r.child(0, True)
    assert r.qom("child-level-bits") == 1
    r.expect_irq(False)


def cold_identity(r):
    expected = dict(zip(FIELDS[:6], (1, 0x4d554231, 3, 16, 0x1031, BASE)))
    assert {name: r.qom(name) for name in expected} == expected
    assert r.state()["registers"] == [0, 0, 0]
    assert r.qom("configuration-matches-sm8250") is False
    assert r.qom("register-accessible") is False
    raw = r.monitor("human-monitor-command", {"command-line": "info mtree -f"})
    (r.directory / "mtree.txt").write_text(raw)
    found = {(int(a, 16), int(b, 16)) for a, b, name in re.findall(
        r"([0-9a-fA-F]+)-([0-9a-fA-F]+) .*: ([^\s]+)", raw)
        if re.fullmatch(re.escape(TYPE) + r"\.[0-9a-f]{3}", name)}
    assert found == {(BASE + o, BASE + o + 3) for o in LEAVES}, found
    before = r.state()
    r.step(1_000_000_000)
    assert r.state() == before
    for prop, value in (("reg.144", 0x103e), ("irq-level", True),
                        ("configuration-matches-sm8250", True),
                        ("input.iface.period", PERIOD), ("irq-mask", 0xffffffff)):
        response = r.raw_monitor("qom-set", {"path": DEVICE, "property": prop,
                                             "value": value})
        assert "error" in response and "not writable" in response["error"]["desc"]
    assert r.state() == before


def literal_configuration(r):
    r.supply()
    r.configure()
    assert r.get(BASE + 0x10) == 0
    r.expect_irq(False)
    # Reconfiguration is ordinary storage, not a scripted one-shot handshake.
    for offset, mask in reversed(tuple(zip(OFFSETS, MASKS))):
        r.put(BASE + offset, mask)
        assert r.get(BASE + offset) == mask
        r.put(BASE + offset, 0)
    assert not r.qom("configuration-matches-sm8250")
    r.configure()
    before = r.state()
    r.step(1_000_000_000)
    assert r.state() == before and r.get(BASE + 0x10) == 0


def supplier_gates(r):
    r.power(known=False)
    r.reject(0x144, "power-unknown", value=0x103e)
    r.power(on=False)
    r.reject(0x144, "power-off", value=0x103e)
    r.power()
    r.reject(0x144, "clock-off", value=0x103e)
    r.clocks()
    r.configure()
    for name, _output, _command, branch in CLOCKS:
        r.put(CC + branch, 0)
        assert r.qom(f"input.{name}.period") == 0
        r.reject(0x150, "clock-off", value=0)
        r.reject(0x150, "clock-off", write=False)
        r.put(CC + branch, 1)
        assert r.qom(f"input.{name}.period") == PERIOD
    r.power(on=False)
    assert r.state()["registers"] == list(SM8250)
    r.reject(0x154, "power-off", value=0)
    r.power()
    assert [r.get(BASE + o) for o in OFFSETS] == list(SM8250)


def strict_accesses(r):
    r.supply()
    r.configure()
    for offset, mask in zip(OFFSETS, MASKS):
        for bit in range(32):
            if not mask & (1 << bit):
                r.reject(offset, "unsupported-bits", value=1 << bit)
    for offset in LEAVES:
        for write in (False, True):
            for width in ("b", "w", "q"):
                r.reject(offset, "access-shape", write=write, width=width)
            r.reject(offset + 1, "access-shape", write=write)
    r.reject(0x10, "read-only", value=0xffffffff)
    before, log = r.state(), r.stderr()
    addresses = [BASE + o for o in (0, 0x14, 0x58, 0x140, 0x148, 0x14c, 0x158)]
    addresses += [0x0ae01000, 0x0ae94000, 0x0aeb0000]
    for address in addresses:
        r.get(address)
        r.put(address, 0xffffffff)
    actual = re.findall(r"Invalid (read|write) at addr 0x([0-9a-fA-F]+), "
                        r"size ([0-9]+), region '([^']+)', reason: (.+)",
                        r.stderr()[len(log):])
    assert [(op, int(a, 16), int(n), region, reason)
            for op, a, n, region, reason in actual] == [
                (op, address, 4, "(null)", "rejected")
                for address in addresses for op in ("read", "write")]
    assert r.state() == before


def child_irq_levels(r):
    r.intercept()
    r.supply()
    r.configure()
    for index, bit in enumerate(CHILD_BITS):
        r.child(index, True)
        assert r.get(BASE + 0x10) == 1 << bit
        r.expect_irq(True)
        r.reject(0x10, "read-only", value=1 << bit)
        r.child(index, False)
        assert r.get(BASE + 0x10) == 0
        r.expect_irq(False)
    for index in range(4):
        r.child(index, True)
    assert r.get(BASE + 0x10) == 0x1031
    r.child(1, False)
    assert r.get(BASE + 0x10) == 0x1021
    # Register clocks do not acknowledge an externally asserted child level.
    r.put(CC + 0x200c, 0)
    r.expect_irq(True)
    r.reject(0x10, "clock-off", write=False)
    r.power(on=False)
    r.expect_irq(False)
    assert r.qom("child-level-bits") == 0x1021
    r.power()
    r.expect_irq(True)
    for index in range(4):
        r.child(index, False)
    r.expect_irq(False)


def gic_spi83(r):
    r.power()
    assert r.get(GIC_PENDING) & GIC_BIT == 0
    r.child(3, True)
    assert r.get(GIC_PENDING) & GIC_BIT
    r.child(3, False)
    r.put(GIC_CLEAR, GIC_BIT)
    assert r.get(GIC_PENDING) & GIC_BIT == 0
    assert not r.qom("irq-level")


def reset_and_retention(r):
    r.intercept()
    r.supply()
    r.configure()
    r.child(2, True)
    r.expect_irq(True)
    r.events.clear()
    r.monitor("system_reset")
    deadline = time.monotonic() + 5
    while True:
        r.monitor("query-status")
        reset_seen = any(event.get("event") == "RESET" for event in r.events)
        if reset_seen and r.state()["registers"] == [0, 0, 0]:
            break
        assert time.monotonic() < deadline, "reset event and latch witnesses timed out"
        time.sleep(0.01)
    assert r.state()["registers"] == [0, 0, 0]
    assert r.qom("child-level-bits") == 1 << 5
    assert r.qget(GDSC, "domain0.control") == 1
    r.expect_irq(False)
    r.supply()
    r.expect_irq(True)
    assert r.get(BASE + 0x10) == 1 << 5
    assert r.state()["registers"] == [0, 0, 0]
    r.child(2, False)
    r.expect_irq(False)


def migration(args, out, name, child, powered):
    source = UbwcRig(args, out / (name + "-source"))
    stream = out / "streams" / (name + ".mig")
    try:
        source.supply()
        source.configure()
        source.child(3, child)
        if not powered:
            source.power(on=False)
        source.monitor("stop")
        saved = source.state()
        source.monitor("migrate", file_channels(stream))
        assert source.migrate_wait()["status"] == "completed"
        identity = {"bytes": stream.stat().st_size, "sha256": sha(stream),
                    "virtual_ns": source.clock_ns, "payload_modified": False}
        assert source.state() == saved
    finally:
        source.close()
    target = UbwcRig(args, out / (name + "-target"), incoming=True)
    try:
        target.intercept()
        target.power()
        target.child(3, not child)
        target.expect_irq(not child)
        target.set_clock(identity["virtual_ns"])
        before = target.count["device_mmio"]
        target.monitor("migrate-incoming", file_channels(stream))
        assert target.migrate_wait()["status"] == "completed"
        # Observe restored state before any target device MMIO or continuation.
        assert target.state() == saved
        assert target.count["device_mmio"] == before
        target.expect_irq(child and powered)
        for name_, output, _command, _branch in CLOCKS:
            assert target.qom(f"input.{name_}.period") == target.qget(
                DISPCC + "/" + output, "qtest-clock-period")
        target.power()
        assert [target.get(BASE + o) for o in OFFSETS] == list(SM8250)
        target.child(3, False)
        target.expect_irq(False)
        target.put(BASE + 0x154, 0)
        assert target.get(BASE + 0x154) == 0
        assert not target.qom("configuration-matches-sm8250")
        assert sha(stream) == identity["sha256"]
        return {**identity, "source_state": saved,
                "first_observation_before_device_mmio": True,
                "continued_after_restore": True}
    finally:
        target.close()


def check_cleanup(out):
    """Same owned-child/EOF gates as transport, with this suite's IRQ fixtures."""
    records = []
    for path in sorted(out.glob("*/cleanup.json")):
        value = json.loads(path.read_text())
        assert value["actually_waited_and_reaped"] and value["wait_calls"], value
        assert value["exit_code"] == value["expected_exit_code"] == 0, value
        assert not value["forced_terminate"] and not value["forced_kill"], value
        assert value["signals_to_preexisting_processes"] is False, value
        assert value["unexpected_qtest_drain_lines"] == [], value
        assert value["quit_sent"] and value["quit_acknowledged"], value
        assert value["quit_error"] is None, value
        for event in value["irq_events"]:
            assert event["number"] == 0 and event["action"] in ("raise", "lower")
        if path.parent.name in ("default_off", "cold_identity", "literal_configuration",
                                "supplier_gates", "strict_accesses"):
            assert not any(e["action"] == "raise" for e in value["irq_events"])
        for channel in value["drains"].values():
            assert not channel.get("not_opened"), value
            assert channel["error"] is None and channel["terminal"] == "eof", value
        records.append({"fixture": path.parent.name, **value})
    assert len(records) == 14, len(records)
    return records


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=False)
    (out / "streams").mkdir()
    report = {"schema": "tb371fc-mdss-ubwc-v1", "passed": False,
              "qemu_sha256": sha(args.qemu), "test_sha256": sha(__file__),
              "checks": [], "migrations": [], "processes": [],
              "source_driver_sha256": "7633343141c618efeeb46abd186d70ee0d487f956f6f7b84186de6a86d9d72e9",
              "physical_reset_values_measured": False,
              "child_levels_are_qtest_fixtures": True,
              "production_child_producers": 0, "configuration_words": 3,
              "linux_boot_tested": False, "rendering_tested": False,
              "migration_streams_modified": False}
    try:
        for function in (default_off, cold_identity, literal_configuration, supplier_gates,
                         strict_accesses, child_irq_levels, gic_spi83, reset_and_retention):
            rig = UbwcRig(args, out / function.__name__,
                          enabled=None if function is default_off else True)
            try:
                if function in (default_off, cold_identity, literal_configuration,
                                supplier_gates, strict_accesses):
                    rig.intercept()
                function(rig)
                report["checks"].append({"name": function.__name__, "passed": True,
                                          "irq_intercepted": rig.intercepted})
            finally:
                rig.close()
        for name, child, power in (("migrate_asserted", True, True),
                                    ("migrate_clear_target", False, True),
                                    ("migrate_powered_off", True, False)):
            details = migration(args, out, name, child, power)
            report["migrations"].append({"name": name, **details})
            report["checks"].append({"name": name, "passed": True})
        report["processes"] = check_cleanup(out)
        report["checks"].append({"name": "owned_children_reaped", "passed": True})
        assert tuple(x["name"] for x in report["checks"]) == REQUIRED
        assert sha(args.qemu) == report["qemu_sha256"]
        assert sha(__file__) == report["test_sha256"]
        report["passed"] = True
    except BaseException as error:
        report["error"] = f"{type(error).__name__}: {error}"
        report["traceback"] = traceback.format_exc()
    put_json(out / "result.json", report)
    print(json.dumps({"passed": report["passed"], "checks": len(report["checks"]),
                      "result": str(out / "result.json")}, sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
