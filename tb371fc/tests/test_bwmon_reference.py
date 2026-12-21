#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise BR01 through the compiled QEMU's real QTest MMIO, timer and IRQ.

This is a standalone, default-off component suite. No kernel, firmware, device
passthrough or CPU/LLCC traffic feed is used. Positive raw increments are authored
reference inputs; the report cannot qualify Linux probe or physical bandwidth.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
import time
import traceback

from test_geni_uart import Rig, connect_unix
from test_geni_migration import wait_migration
from test_gpucc_sm8250 import file_channels

if not __debug__:
    raise SystemExit("BR01 acceptance requires assertions; do not use Python -O.")

TYPE = "qcom-sm8250-bwmon"
SOURCE_SHA256 = "407095c3eec735375e273c4f42cadab23cf5026a609a3efb86e66bd20e610488"
POLICY_ID = 0x42523031
EXPECTED_CHECKS = 32
BASES = (0x090b6400, 0x09091000)
SIZES = (0x600, 0x1000)
SPIS = (581, 81)
INTIDS = (613, 113)
GIC_DIST = 0x17a00000
PATHS = ("/machine/bwmon-cpu", "/machine/bwmon-llcc")
LAYOUTS = (4, 5)
NAMES = ("cpu-v4", "llcc-v5")
PERIOD_NS = 4_000_000
RAM_WITNESS = 0x80010000
OFFSETS = (
    {"global_clear": 0x008, "global_enable": 0x00c,
     "status": 0x100, "irq_clear": 0x108, "irq_enable": 0x10c,
     "enable": 0x2a0, "clear": 0x2a4, "window": 0x2a8,
     "high": 0x2ac, "medium": 0x2b0, "low": 0x2b4,
     "actions": 0x2b8, "count_threshold": 0x2bc,
     "max0": 0x2e0, "max1": 0x2e4, "max2": 0x2e8, "max3": 0x2ec},
    {"status": 0, "irq_clear": 8, "irq_enable": 0xc,
     "enable": 0x10, "clear": 0x14, "window": 0x20,
     "high": 0x24, "medium": 0x28, "low": 0x2c,
     "actions": 0x30, "count_threshold": 0x34,
     "max0": 0x44, "max1": 0x48, "max2": 0x4c, "max3": 0x50},
)
OBSERVATIONS = (
    "enabled-reference", "instance-id", "physical-base", "aperture-size",
    "layout", "reference-identity", "nominal-timer-hz", "spi", "irq-level",
    "global-pending", "counter-clear-held", "irq-clear-held", "window-raw-count",
    "reference-fault", "window-pending", "deadline-ns", "last-sample-ns",
    "input-events", "sample-windows", "unaccounted-windows",
    "zone0-count", "zone1-count", "zone2-count", "zone3-count",
)


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for part in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(part)
    return digest.hexdigest()


def launch_command(args, *, reference=True, accel="qtest"):
    return [str(args.qemu), "-machine",
            "tb371fc,ufs-enabled=off,bwmon-reference=" + ("on" if reference else "off"),
            "-accel", accel, "-smp", "8", "-m", "128M", "-display", "none",
            "-monitor", "none", "-serial", "null", "-S",
            "-d", "unimp,guest_errors,invalid_mem"]


class BwmonRig(Rig):
    """Reuse the existing QTest/QMP protocol; never execute a guest payload."""

    def __init__(self, args, directory, *, index=0, reference=True, incoming=False,
                 intercept=True):
        self.args, self.index, self.reference = args, index, reference
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=False)
        self.log_path = self.directory / "qemu.stderr"
        self.log = self.log_path.open("wb")
        self.qtest_transcript = (self.directory / "qtest.log").open("w", buffering=1)
        self.qmp_transcript = (self.directory / "qmp.log").open("w", buffering=1)
        self.socket_dir = Path(tempfile.mkdtemp(prefix="qbwmon-"))
        self.connections, self.events = [], []
        self.irq, self.last_clock, self.process = {0: False}, 0, None
        command = launch_command(args, reference=reference) + [
            "-qmp", f"unix:{self.socket_dir}/m,server=on,wait=off",
            "-qtest", f"unix:{self.socket_dir}/t,server=on,wait=off",
            "-qtest-log", "/dev/null"]
        if incoming:
            command += ["-incoming", "defer"]
        (self.directory / "command.json").write_text(json.dumps(command, indent=2) + "\n")
        try:
            self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                            stdout=subprocess.DEVNULL, stderr=self.log)
            self.qmp = connect_unix(self.socket_dir / "m", self.process)
            self.connections.append(self.qmp)
            self.qmpfile = self.qmp.makefile("rwb", buffering=0)
            assert "QMP" in json.loads(self.qmpfile.readline())
            self.monitor("qmp_capabilities")
            self.qtest = connect_unix(self.socket_dir / "t", self.process)
            self.connections.append(self.qtest)
            self.qfile = self.qtest.makefile("rwb", buffering=0)
            if intercept:
                self.command(f"irq_intercept_out {PATHS[index]} sysbus-irq")
            if not incoming:
                self.monitor("cont")
        except BaseException:
            self.close()
            raise

    def command(self, command):
        self.qtest_transcript.write("> " + command + "\n")
        result = super().command(command)
        self.qtest_transcript.write("< OK " + " ".join(result) + "\n")
        return result

    def monitor(self, execute, arguments=None):
        self.qmp_transcript.write("> " + json.dumps([execute, arguments]) + "\n")
        try:
            result = super().monitor(execute, arguments)
        except BaseException as error:
            self.qmp_transcript.write("< ERROR " + str(error) + "\n")
            raise
        self.qmp_transcript.write("< " + json.dumps(result) + "\n")
        return result

    def get(self, name, index=None):
        return self.monitor("qom-get", {"path": PATHS[self.index if index is None else index],
                                        "property": name})

    def put(self, name, value, index=None):
        return self.monitor("qom-set", {"path": PATHS[self.index if index is None else index],
                                        "property": name, "value": value})

    def read(self, name, index=None):
        index = self.index if index is None else index
        return int(self.command(f"readl {BASES[index] + OFFSETS[index][name]:#x}")[0], 0)

    def write(self, name, value, index=None):
        index = self.index if index is None else index
        self.command(f"writel {BASES[index] + OFFSETS[index][name]:#x} {value:#x}")

    def step(self, ns):
        previous = self.last_clock
        self.last_clock = int(self.command(f"clock_step {ns}")[0], 0)
        assert self.last_clock == previous + ns
        return self.last_clock

    def set_clock(self, ns):
        self.last_clock = int(self.command(f"clock_set {ns}")[0], 0)
        assert self.last_clock == ns

    def add(self, value, index=None):
        self.put("reference-add-count", value, index)

    def assert_irq(self, expected):
        self.read("status")
        assert self.get("irq-level") == int(expected)
        assert self.irq[0] is bool(expected), (self.irq, expected)

    def reset_model(self):
        self.monitor("system_reset")
        self.wait_for(lambda: self.get("input-events") == 0 and
                      self.read("window") == 0 and self.read("enable") == 0,
                      "BR01 reset completion")
        self.assert_irq(False)

    def close(self):
        # Prefer QMP shutdown so success cases require an actual normal exit.
        # A partial constructor/protocol failure still reaches the existing
        # bounded terminate/wait/kill cleanup in Rig.close().
        process = getattr(self, "process", None)
        qmpfile = getattr(self, "qmpfile", None)
        if process is not None and process.poll() is None and qmpfile is not None and not qmpfile.closed:
            try:
                self.monitor("quit")
                process.wait(timeout=5)
            except (OSError, ValueError, RuntimeError, AssertionError, subprocess.TimeoutExpired):
                pass
        super().close()
        for name in ("qtest_transcript", "qmp_transcript"):
            stream = getattr(self, name, None)
            if stream is not None and not stream.closed:
                stream.close()
        for path in getattr(self, "socket_dir", Path("/nonexistent")).glob("*"):
            if path.is_socket():
                path.unlink(missing_ok=True)
        try:
            self.socket_dir.rmdir()
        except (AttributeError, OSError):
            pass


def shift(index):
    return 4 if index == 0 else 0


def clear_counters(rig, value=1, *, index=None, release=True):
    index = rig.index if index is None else index
    rig.write("clear", value, index)
    if index == 1 and release:
        rig.write("clear", 0, index)


def clear_irq(rig, *, index=None, release=True):
    index = rig.index if index is None else index
    rig.write("irq_clear", 0xa << shift(index), index)
    if index == 1 and release:
        rig.write("irq_clear", 0, index)
    if index == 0:
        rig.write("global_clear", 1, index)


def disable(rig, *, index=None):
    index = rig.index if index is None else index
    if index == 0:
        rig.write("global_enable", 0, index)
    rig.write("irq_enable", 0, index)
    rig.write("enable", 0, index)


def enable(rig, mask=0xa, *, index=None):
    index = rig.index if index is None else index
    if index == 0:
        rig.write("global_enable", 1, index)
    rig.write("irq_enable", mask << shift(index), index)
    rig.write("enable", 1, index)


def configure(rig, *, index=None, ticks=0x12c00, high=50, medium=50, low=0,
              zone1=16, zone3=1):
    index = rig.index if index is None else index
    disable(rig, index=index)
    clear_counters(rig, 3, index=index)
    rig.write("window", ticks, index)
    for key, value in (("high", high), ("medium", medium), ("low", low)):
        rig.write(key, value, index)
    # Real field-style read/modify/write, including intermediate staged words.
    for field, parts in (("count_threshold", (255, zone1, 255, zone3)),
                         ("actions", (1, 9, 0x25, 0x95))):
        for zone, value in enumerate(parts):
            prior = rig.read(field, index)
            mask = 0xff << (zone * 8)
            rig.write(field, (prior & ~mask) | (value << (zone * 8)), index)
    clear_irq(rig, index=index)
    enable(rig, index=index)


def snapshot(rig):
    result = []
    for index in range(2):
        entry = {name: rig.get(name, index) for name in OBSERVATIONS}
        if rig.reference:
            entry["registers"] = {name: rig.read(name, index) for name in OFFSETS[index]
                                  if name not in ("global_clear", "irq_clear", "clear")}
        result.append(entry)
    return result


def expect_qom_refusal(action, fragment):
    try:
        action()
    except AssertionError as error:
        assert fragment in str(error), str(error)
    else:
        raise AssertionError("QOM operation unexpectedly accepted")


def register_layout_and_driver_programming(rig):
    index = rig.index
    assert rig.get("physical-base") == BASES[index]
    assert rig.get("aperture-size") == SIZES[index]
    assert rig.get("layout") == LAYOUTS[index]
    assert rig.get("spi") == SPIS[index]
    assert rig.get("reference-identity") == POLICY_ID
    assert rig.get("nominal-timer-hz") == 19_200_000
    assert rig.get("enabled-reference") is True
    assert rig.get("instance-id") == index
    configure(rig)
    assert rig.read("high") == rig.read("medium") == 50
    assert rig.read("low") == 0
    assert rig.read("actions") == 0x95250901
    assert rig.read("count_threshold") == 0x01ff10ff
    assert rig.get("deadline-ns") == rig.last_clock + PERIOD_NS
    assert rig.get("counter-clear-held") == rig.get("irq-clear-held") == 0
    for name, value in (("enabled-reference", False), ("instance-id", 1 - index)):
        before = snapshot(rig)
        expect_qom_refusal(lambda: rig.put(name, value), "after")
        assert snapshot(rig) == before
    rig.assert_irq(False)


def deadline_and_two_inputs_derive_max_and_irq(rig):
    configure(rig)
    rig.add(10)
    rig.step(PERIOD_NS // 2)
    rig.add(51)
    assert rig.get("window-raw-count") == 61
    assert rig.read("max3") == rig.read("status") == 0
    assert rig.get("zone3-count") == 0
    rig.step(PERIOD_NS // 2 - 1)
    rig.assert_irq(False)
    rig.step(1)
    assert rig.read("max3") == 61
    assert rig.get("zone3-count") == 1
    assert rig.get("sample-windows") == 1
    assert rig.get("input-events") == 2
    assert rig.get("window-raw-count") == 0
    assert rig.read("status") == 8 << shift(rig.index)
    rig.assert_irq(True)


def programmed_window_changes_deadline(rig):
    configure(rig, ticks=19200)
    rig.add(60)
    assert rig.get("deadline-ns") == rig.last_clock + 1_000_000
    rig.step(999_999)
    assert rig.get("sample-windows") == 0
    rig.step(1)
    assert rig.get("sample-windows") == 1
    rig.assert_irq(True)


def sixteen_low_windows_keep_max_and_counts(rig):
    configure(rig)
    for index in range(16):
        rig.add(25 if index == 0 else 10)
        rig.step(PERIOD_NS)
        assert rig.get("zone1-count") == index + 1
        assert rig.read("max1") == 25
        rig.assert_irq(index == 15)
    assert rig.read("status") == 2 << shift(rig.index)
    assert rig.get("sample-windows") == 16
    assert rig.get("unaccounted-windows") == 0
    rig.add(60)
    rig.step(PERIOD_NS)
    assert rig.get("zone1-count") == 0
    assert rig.read("max1") == 25  # Action clears the lower counter, not its MAX.
    assert rig.read("max3") == 60 and rig.get("zone3-count") == 1
    assert rig.read("status") == 0xa << shift(rig.index)


def mask_does_not_acknowledge_pending(rig):
    configure(rig)
    rig.write("irq_enable", 0)
    rig.add(60)
    rig.step(PERIOD_NS)
    assert rig.read("status") == 8 << shift(rig.index)
    rig.assert_irq(False)
    rig.write("irq_enable", 8 << shift(rig.index))
    rig.assert_irq(True)
    rig.write("irq_enable", 0)
    # v4 has an independently latched global pending bit.
    rig.assert_irq(rig.index == 0)
    if rig.index == 0:
        rig.write("global_enable", 0)
        rig.assert_irq(False)
        rig.write("global_enable", 1)
        rig.assert_irq(True)
    else:
        rig.write("irq_enable", 8)
        rig.assert_irq(True)


def counter_clear_is_separate_from_irq_and_rearm(rig):
    configure(rig)
    rig.add(61)
    rig.step(PERIOD_NS)
    disable(rig)
    assert rig.read("max3") == 61
    assert rig.get("zone3-count") == 1
    assert rig.read("status") == 8 << shift(rig.index)
    clear_counters(rig)
    assert rig.read("max3") == rig.get("zone3-count") == 0
    assert rig.read("status") == 8 << shift(rig.index)
    if rig.index == 0:
        assert rig.get("global-pending") == 1
    clear_irq(rig)
    assert rig.read("status") == rig.get("global-pending") == 0
    enable(rig)
    rig.add(70)
    rig.step(PERIOD_NS)
    assert rig.read("max3") == 70
    assert rig.get("sample-windows") == 2
    rig.assert_irq(True)


def disable_discards_partial_only(rig):
    configure(rig)
    rig.add(60)
    rig.step(PERIOD_NS)
    rig.add(20)
    rig.step(1_000_000)
    disable(rig)
    assert rig.get("window-raw-count") == rig.get("deadline-ns") == 0
    assert rig.get("window-pending") == 0
    assert rig.read("max3") == 60
    assert rig.get("zone3-count") == 1
    assert rig.read("status") == 8 << shift(rig.index)
    before = snapshot(rig)
    expect_qom_refusal(lambda: rig.add(1), "active QTest BR01 window")
    rig.step(10_000_000)
    assert snapshot(rig) == before
    enable(rig)
    rig.add(70)
    rig.step(PERIOD_NS)
    assert rig.read("max3") == 70
    assert rig.get("sample-windows") == 2


def unaccounted_windows_are_not_zero_samples(rig):
    configure(rig)
    for _ in range(3):
        rig.step(PERIOD_NS)
    assert rig.get("unaccounted-windows") == 3
    assert rig.get("sample-windows") == rig.get("zone1-count") == 0
    assert rig.read("max1") == rig.read("max3") == rig.read("status") == 0
    rig.assert_irq(False)
    rig.add(10)
    rig.step(PERIOD_NS)
    rig.step(PERIOD_NS)
    assert rig.get("unaccounted-windows") == 4
    assert rig.get("sample-windows") == rig.get("zone1-count") == 1
    rig.assert_irq(False)


def unsupported_boundary_and_unused_zones_stop_the_reference(rig):
    for value, fault in ((10, 1), (50, 1), (100, 1), (5, 2), (75, 2)):
        configure(rig, high=100, medium=50, low=10)
        rig.add(value)
        rig.step(PERIOD_NS)
        assert rig.get("reference-fault") == fault
        assert rig.read("enable") == rig.get("window-pending") == 0
        assert rig.get("sample-windows") == 0
        assert rig.read("status") == rig.read("max1") == rig.read("max3") == 0
        before = snapshot(rig)
        rig.write("enable", 1)
        assert snapshot(rig) == before
        rig.reset_model()
    configure(rig, zone1=254)
    for _ in range(255):
        rig.add(10)
        rig.step(PERIOD_NS)
    assert rig.get("zone1-count") == 255 and rig.get("sample-windows") == 255
    assert rig.read("max1") == 10 and rig.read("status") == 2 << shift(rig.index)
    rig.add(10)
    rig.step(PERIOD_NS)
    assert rig.get("reference-fault") == 3
    assert rig.get("zone1-count") == 255 and rig.get("sample-windows") == 255
    assert rig.read("max1") == 10 and rig.read("status") == 2 << shift(rig.index)
    assert rig.read("enable") == rig.get("window-pending") == 0


def rejected_input_and_mmio_do_not_modify_state(rig):
    configure(rig)
    rig.add(40)
    for count in (0, 4096, 4056):
        before = snapshot(rig)
        expect_qom_refusal(lambda: rig.add(count), "raw sum in 1..4095")
        assert snapshot(rig) == before
    before = snapshot(rig)
    for name, value in (("status", 0xff), ("max1", 7), ("window", 0),
                        ("actions", 0), ("clear", 1), ("irq_clear", 0xa << shift(rig.index))):
        rig.write(name, value)
        assert snapshot(rig) == before
    base = BASES[rig.index]
    rig.command(f"writel {base + 0x1c:#x} 0xdead")
    rig.command(f"writeb {base + OFFSETS[rig.index]['enable']:#x} 1")
    assert snapshot(rig) == before
    # Wide and unaligned writes must be ignored whole, not split into
    # accepted 4-byte halves (docs/bwmon-reference.md: all accesses are
    # aligned little-endian DWORDs).
    enable_off = base + OFFSETS[rig.index]["enable"]
    clear_off = base + OFFSETS[rig.index]["clear"]
    before = snapshot(rig)
    rig.command(f"writeq {clear_off:#x} 0x1")
    assert snapshot(rig) == before
    before = snapshot(rig)
    rig.command(f"writeq {enable_off:#x} 0x0")
    assert snapshot(rig) == before
    before = snapshot(rig)
    rig.command(f"writel {enable_off + 1:#x} 0x1")
    rig.command(f"writel {enable_off + 2:#x} 0x1")
    rig.command(f"writeq {enable_off + 1:#x} 0x1")
    rig.command(f"writew {clear_off + 2:#x} 0x1")
    assert snapshot(rig) == before
    # A legal aligned DWORD write still takes effect.
    rig.write("irq_enable", 0xa << shift(rig.index))
    assert rig.read("irq_enable") == 0xa << shift(rig.index)
    log = rig.log_path.read_text()
    assert TYPE + ": read-only register" in log
    assert TYPE + ": BR01 requires monitor disabled for reprogramming" in log
    assert TYPE + ": unsupported register" in log
    assert "invalid size (min:4 max:8)" in log
    disable(rig)
    before = snapshot(rig)
    rig.write("clear", 2)
    rig.write("window", 1 << (24 if rig.index == 0 else 20))
    rig.write("high", 4096)
    assert snapshot(rig) == before


def reset_cancels_pending_and_partial_state(rig):
    configure(rig)
    rig.add(60)
    rig.step(PERIOD_NS)
    rig.add(20)
    assert rig.get("sample-windows") == 1
    assert rig.get("window-raw-count") == 20
    rig.reset_model()
    for name in ("status", "irq_enable", "enable", "window", "high", "medium",
                 "low", "actions", "count_threshold", "max0", "max1", "max2", "max3"):
        assert rig.read(name) == 0
    for name in ("reference-fault", "window-pending", "window-raw-count",
                 "sample-windows", "unaccounted-windows", "input-events",
                 "counter-clear-held", "irq-clear-held", "global-pending"):
        assert rig.get(name) == 0
    assert rig.get("last-sample-ns") == -1
    assert rig.get("reference-identity") == POLICY_ID
    rig.step(8_000_000)
    assert rig.get("sample-windows") == rig.get("unaccounted-windows") == 0
    configure(rig)
    rig.add(60)
    rig.step(PERIOD_NS)
    rig.assert_irq(True)


def global_order_or_independent_force_clear_pulses(rig):
    configure(rig)
    rig.add(60)
    rig.step(PERIOD_NS)
    # Keep IRQ gates on but stop sampling, as separate state.
    rig.write("enable", 0)
    if rig.index == 0:
        rig.write("global_clear", 1)
        assert rig.get("global-pending") == 1
        rig.assert_irq(True)
        rig.write("irq_clear", 0xa0)
        assert rig.read("status") == 0
        assert rig.get("global-pending") == 1
        rig.assert_irq(True)
        rig.write("global_clear", 1)
        rig.assert_irq(False)
        clear_counters(rig)
        enable(rig)  # v4 never requires an explicit clear-zero pulse.
        assert rig.read("enable") == 1
    else:
        rig.write("clear", 1)
        rig.write("irq_clear", 0xa)
        assert rig.get("counter-clear-held") == 1
        assert rig.get("irq-clear-held") == 0xa
        assert rig.read("status") == 0
        rig.write("enable", 1)
        assert rig.read("enable") == 0
        rig.write("clear", 0)
        rig.write("enable", 1)
        assert rig.read("enable") == 0
        rig.write("irq_clear", 0)
        enable(rig)
        assert rig.read("enable") == 1
    rig.add(70)
    rig.step(PERIOD_NS)
    assert rig.read("max3") == 70
    rig.assert_irq(True)


ORDINARY = (
    register_layout_and_driver_programming,
    deadline_and_two_inputs_derive_max_and_irq,
    programmed_window_changes_deadline,
    sixteen_low_windows_keep_max_and_counts,
    mask_does_not_acknowledge_pending,
    counter_clear_is_separate_from_irq_and_rearm,
    disable_discards_partial_only,
    unaccounted_windows_are_not_zero_samples,
    unsupported_boundary_and_unused_zones_stop_the_reference,
    rejected_input_and_mmio_do_not_modify_state,
    reset_cancels_pending_and_partial_state,
    global_order_or_independent_force_clear_pulses,
)


def two_instances_do_not_share_input_or_irq(rig):
    # Do not intercept either output: verify the actual board-to-GIC wiring.
    # QTest's IRQ observer is limited to 256 indices; these are INTIDs, not
    # intercepted GPIO indices. The existing secure distributor path is used.
    def pending(index):
        address = GIC_DIST + 0x200 + (INTIDS[index] // 32) * 4
        word = int(rig.command(f"readl {address:#x}")[0], 0)
        return bool(word & (1 << (INTIDS[index] % 32)))

    def clear_gic(index):
        address = GIC_DIST + 0x280 + (INTIDS[index] // 32) * 4
        rig.command(f"writel {address:#x} {1 << (INTIDS[index] % 32):#x}")

    assert not pending(0) and not pending(1)
    configure(rig, index=0)
    configure(rig, index=1)
    rig.add(60, 0)
    rig.step(PERIOD_NS)
    assert rig.get("sample-windows", 0) == 1
    assert rig.get("sample-windows", 1) == 0
    assert rig.get("unaccounted-windows", 1) == 1
    assert rig.get("irq-level", 0) == 1 and rig.get("irq-level", 1) == 0
    assert pending(0) and not pending(1)
    for _ in range(16):
        rig.add(10, 1)
        rig.step(PERIOD_NS)
    assert rig.read("max3", 0) == 60 and rig.read("max1", 0) == 0
    assert rig.read("max3", 1) == 0 and rig.read("max1", 1) == 10
    assert rig.get("zone1-count", 1) == 16
    assert rig.get("irq-level", 0) == rig.get("irq-level", 1) == 1
    assert pending(0) and pending(1)
    disable(rig, index=0)
    clear_gic(0)
    assert not pending(0) and pending(1)
    assert rig.read("status", 0) == 8 << shift(0)
    disable(rig, index=1)
    clear_gic(1)
    assert not pending(0) and not pending(1)
    assert rig.read("status", 1) == 2 << shift(1)
    (rig.directory / "gic-routing.json").write_text(json.dumps({
        "output_intercepted": False, "dt_spis": list(SPIS),
        "gic_intids": list(INTIDS),
        "both_assertions_and_independent_deassertions_observed": True},
        indent=2) + "\n")


def default_off_has_no_aperture_or_input(rig):
    for index in range(2):
        assert rig.get("enabled-reference", index) is False
        assert rig.get("window-pending", index) == 0
        expect_qom_refusal(lambda: rig.add(1, index), "active QTest BR01 window")
    mtree = rig.monitor("human-monitor-command", {"command-line": "info mtree"})
    assert TYPE not in mtree
    expect_qom_refusal(
        lambda: rig.monitor("qom-set", {"path": "/machine", "property": "bwmon-reference", "value": True}),
        "fixed after machine creation")


def run_ordinary(args, directory, test, *, index=0, reference=True, intercept=True):
    rig = BwmonRig(args, directory, index=index, reference=reference, intercept=intercept)
    try:
        test(rig)
    finally:
        rig.close()
    assert rig.process.returncode == 0, rig.process.returncode
    return {"qemu_returncode": rig.process.returncode, "layout": LAYOUTS[index],
            "guest_cpu_executed": False, "authored_input": True}


def tcg_reference_is_refused(args, directory):
    directory.mkdir(parents=True)
    command = launch_command(args, accel="tcg")
    (directory / "command.json").write_text(json.dumps(command, indent=2) + "\n")
    completed = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, timeout=20, check=False)
    (directory / "qemu.stdout").write_bytes(completed.stdout)
    (directory / "qemu.stderr").write_bytes(completed.stderr)
    assert completed.returncode == 1, completed.returncode
    assert b"bwmon-reference requires QTest; CPU/LLCC traffic accounting is not implemented" in completed.stderr
    return {"qemu_returncode": completed.returncode, "guest_cpu_executed": False,
            "reason": "normal TCG admission refused before reference device creation"}


def save_state(source, directory):
    source.command(f"writel {RAM_WITNESS:#x} 0x42523031")
    source.monitor("stop")
    expected = snapshot(source)
    image = directory / "bwmon.migration"
    source.monitor("migrate", file_channels(image))
    assert wait_migration(source)["status"] == "completed"
    assert snapshot(source) == expected
    return image, sha(image), expected


def load_state(args, directory, source, image, expected):
    target = BwmonRig(args, directory, incoming=True)
    try:
        target.set_clock(source.last_clock)
        target.monitor("migrate-incoming", file_channels(image))
        assert wait_migration(target)["status"] == "completed"
        assert not target.monitor("query-status")["running"]
        assert int(target.command(f"readl {RAM_WITNESS:#x}")[0], 0) == 0x42523031
        assert snapshot(target) == expected
        target.monitor("cont")
        return target
    except BaseException:
        target.close()
        raise


def migrate_partial_windows(args, directory):
    source, target = BwmonRig(args, directory / "source"), None
    try:
        configure(source, index=0)
        configure(source, index=1, ticks=96000)
        source.add(20, 0)
        source.add(41, 0)
        source.add(80, 1)
        source.step(2_000_000)
        image, identity, expected = save_state(source, directory)
        target = load_state(args, directory / "target", source, image, expected)
        target.step(1_999_999)
        assert target.read("status", 0) == target.read("status", 1) == 0
        target.step(1)
        assert target.read("max3", 0) == 61
        assert target.read("status", 1) == 0
        target.step(999_999)
        assert target.read("status", 1) == 0
        target.step(1)
        assert target.read("max3", 1) == 80
        assert target.get("sample-windows", 0) == target.get("sample-windows", 1) == 1
        assert target.get("irq-level", 0) == target.get("irq-level", 1) == 1
        assert sha(image) == identity
    finally:
        if target is not None:
            target.close()
        source.close()
    assert source.process.returncode == target.process.returncode == 0
    return {"source_exit": 0, "destination_exit": 0, "migration_sha256": identity,
            "half_window_and_saved_deadlines_verified": True}


def migrate_pending_and_masked_sources(args, directory):
    source, target = BwmonRig(args, directory / "source"), None
    try:
        for index, value in ((0, 60), (1, 70)):
            configure(source, index=index)
            source.add(value, index)
        source.step(PERIOD_NS)
        for index in range(2):
            disable(source, index=index)
            assert source.get("irq-level", index) == 0
            assert source.read("status", index) == 8 << shift(index)
        assert source.get("global-pending", 0) == 1
        image, identity, expected = save_state(source, directory)
        target = load_state(args, directory / "target", source, image, expected)
        target.write("global_enable", 1, 0)
        target.write("irq_enable", 8 << shift(0), 0)
        target.write("irq_enable", 8, 1)
        assert target.get("irq-level", 0) == target.get("irq-level", 1) == 1
        assert target.read("max3", 0) == 60 and target.read("max3", 1) == 70
        assert target.read("enable", 0) == target.read("enable", 1) == 0
        for index in range(2):
            clear_irq(target, index=index)
        assert target.get("irq-level", 0) == target.get("irq-level", 1) == 0
        assert sha(image) == identity
    finally:
        if target is not None:
            target.close()
        source.close()
    assert source.process.returncode == target.process.returncode == 0
    return {"source_exit": 0, "destination_exit": 0, "migration_sha256": identity,
            "pending_masks_global_latch_and_max_verified": True}


def migrate_fault_and_both_force_clear_holds(args, directory):
    source, target = BwmonRig(args, directory / "source"), None
    try:
        configure(source, index=0)
        configure(source, index=1)
        source.add(50, 0)
        source.add(60, 1)
        source.step(PERIOD_NS)
        assert source.get("reference-fault", 0) == 1
        disable(source, index=1)
        clear_counters(source, 1, index=1, release=False)
        clear_irq(source, index=1, release=False)
        image, identity, expected = save_state(source, directory)
        target = load_state(args, directory / "target", source, image, expected)
        target.write("enable", 1, 0)
        assert target.read("enable", 0) == 0
        assert target.get("reference-fault", 0) == 1
        assert target.get("counter-clear-held", 1) == 1
        assert target.get("irq-clear-held", 1) == 0xa
        target.write("enable", 1, 1)
        assert target.read("enable", 1) == 0
        target.write("clear", 0, 1)
        target.write("enable", 1, 1)
        assert target.read("enable", 1) == 0
        target.write("irq_clear", 0, 1)
        enable(target, index=1)
        target.add(80, 1)
        target.step(PERIOD_NS)
        assert target.read("max3", 1) == 80
        assert target.get("irq-level", 1) == 1
        assert target.get("reference-fault", 0) == 1
        assert sha(image) == identity
    finally:
        if target is not None:
            target.close()
        source.close()
    assert source.process.returncode == target.process.returncode == 0
    return {"source_exit": 0, "destination_exit": 0, "migration_sha256": identity,
            "fault_and_independent_clear_holds_verified": True}


def migration_profile_mismatch(args, directory, *, source_enabled):
    source = BwmonRig(args, directory / "source", reference=source_enabled)
    target = None
    try:
        image, identity, _ = save_state(source, directory)
        target = BwmonRig(args, directory / "target", reference=not source_enabled, incoming=True)
        target.set_clock(source.last_clock)
        try:
            target.monitor("migrate-incoming", file_channels(image))
        except (AssertionError, RuntimeError, BrokenPipeError, ConnectionResetError):
            pass
        code = target.process.wait(timeout=20)
        log = target.log_path.read_text(errors="replace")
        # savevm.c supplies the native instance/section prefix. UINT32_EQUAL
        # prints the destination value first, then the incoming stream value;
        # vmstate.c does not add the profile_marker field name to this error.
        rejection = re.compile(
            r"error while loading state for instance 0x([0-9a-f]+) of "
            r"device '((?:[^'\r\n]+/)?" + re.escape(TYPE) + r")': "
            rf"{int(not source_enabled):x} != {int(source_enabled):x}$")
        matches = [match for line in log.splitlines()
                   if (match := rejection.search(line)) is not None]
        assert code == 1 and matches, (code, log[-3000:])
        rejected_instance = int(matches[0].group(1), 16)
        rejected_section = matches[0].group(2)
        assert sha(image) == identity
    finally:
        if target is not None:
            target.close()
        source.close()
    assert source.process.returncode == 0
    return {"source_exit": 0, "destination_exit": code, "migration_sha256": identity,
            "source_enabled": source_enabled, "destination_enabled": not source_enabled,
            "rejected_vmstate_instance": rejected_instance,
            "rejected_vmstate_section": rejected_section,
            "different_reference_identity_rejected": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.qemu = args.qemu.resolve(strict=True)
    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    before = sha(args.qemu)
    before_bytes = args.qemu.stat().st_size
    started = time.monotonic()
    checks = []

    def check(name, function):
        entry = {"name": name, "passed": False}
        try:
            entry.update(function())
            entry["passed"] = True
        except Exception:
            entry["error"] = traceback.format_exc()
        checks.append(entry)
        print(json.dumps(entry), flush=True)

    for index in range(2):
        for test in ORDINARY:
            name = NAMES[index] + ":" + test.__name__
            # Preserve report names; artifact paths must not contain colons.
            directory = args.out / (NAMES[index] + "-" + test.__name__)
            check(name, lambda test=test, directory=directory, index=index:
                  run_ordinary(args, directory, test, index=index))
    check("two_reference_domains_drive_intids_613_and_113",
          lambda: run_ordinary(args, args.out / "both-domains",
                              two_instances_do_not_share_input_or_irq, intercept=False))
    check("default_off_has_no_mmio_or_input",
          lambda: run_ordinary(args, args.out / "default-off", default_off_has_no_aperture_or_input,
                               reference=False))
    check("normal_tcg_reference_is_refused",
          lambda: tcg_reference_is_refused(args, args.out / "normal-tcg-refusal"))
    for test in (migrate_partial_windows, migrate_pending_and_masked_sources,
                 migrate_fault_and_both_force_clear_holds):
        check(test.__name__, lambda test=test: test(args, args.out / test.__name__))
    for source_enabled in (False, True):
        name = "migration_profile_" + ("on_to_off" if source_enabled else "off_to_on")
        check(name, lambda source_enabled=source_enabled, name=name:
              migration_profile_mismatch(args, args.out / name, source_enabled=source_enabled))
    report = {
        "schema": "tb371fc-bwmon-br01-component-v1",
        "reference_identity": POLICY_ID, "expected_checks": EXPECTED_CHECKS,
        "checks": checks, "qemu_sha256": before, "qemu_bytes": before_bytes,
        "binary_unchanged": before == sha(args.qemu) and before_bytes == args.qemu.stat().st_size,
        "test_sha256": sha(__file__),
        "primary_source_sha256": SOURCE_SHA256,
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "guest_cpu_executed": False, "linux_probe_qualified": False,
        "cpu_llcc_traffic_accounted": False, "physical_bandwidth_qualified": False,
        "icc_sync_or_l3_floor_qualified": False,
        "passed": len(checks) == EXPECTED_CHECKS and all(item["passed"] for item in checks),
    }
    report["passed"] = report["passed"] and report["binary_unchanged"]
    (args.out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report), flush=True)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
