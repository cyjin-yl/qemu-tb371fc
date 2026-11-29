#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Compiled RSC requests, real GDSC feedback, clock gates and migration.

Only the disconnected MMCX parent is supplied by a QTest fixture. RSC request
and GDSC feedback lines are never injected. No Linux/display completion is
claimed. All migration streams are real and remain unmodified.
"""
import argparse
import json
from pathlib import Path
from types import SimpleNamespace
import subprocess
import time
import traceback

from qce_bam_test_transport import file_channels, put_json, sha
from test_mdss_ubwc import (UbwcRig, BASE, GDSC, GDSC_BASE, CC, PERIOD,
                            DISPCC, OFFSETS, SM8250)
from test_sde_rsc import RSCRig as InitRig, ON_MACHINE, PROFILE, run_initializer

TYPE, DEVICE = "qcom-sm8250-mdss-rsc", "/machine/mdss-rsc"
DRV, WRAP = 0x0af20000, 0x0af30000
MODES, CTRL, OVERRIDE = DRV + 0xc20, WRAP, WRAP + 4
POWER, OVERRIDE2 = WRAP + 0x24, WRAP + 0x40
F0_LO, F0_HI = WRAP + 0x2020, WRAP + 0x2024
F1_LO, F1_HI = WRAP + 0x3020, WRAP + 0x3024
REGS = (MODES, CTRL, OVERRIDE, OVERRIDE2, F0_LO, F0_HI, F1_LO, F1_HI)
FIELDS = ("enabled-profile", "handoff-profile", "reference-identity",
          "mapped-bytes", "phase", "reset-asserted", "handoff-lost",
          "request-known", "request-on",
          "power-known", "power-on", "register-accessible",
          "input.iface.period", "input.gdsc.period")
UNKNOWN, AWAKE, ARMED, BUSY, COLLAPSING, ASLEEP, WAKING = range(7)

if not __debug__:
    raise SystemExit("Acceptance requires assertions; do not use -O.")


class RscRig(UbwcRig):
    def __init__(self, args, directory, *, reference=True, handoff=True,
                 incoming=False):
        props = [TYPE + ".enabled-reference=" + ("on" if reference else "off")]
        if reference:
            props += [TYPE + ".boot-handoff-awake=" + ("on" if handoff else "off")]
        super().__init__(args, directory, incoming=incoming, extra_globals=props)

    def rq(self, prop):
        return self.qget(DEVICE, prop)

    def rstate(self):
        return {**{x: self.rq(x) for x in FIELDS},
                "registers": [self.rq(f"reg.{int(a >= WRAP)}."
                                      f"{a - (WRAP if a >= WRAP else DRV):04x}")
                              for a in REGS],
                "gdsc": {k: self.qget(GDSC, "domain0." + k)
                         for k in ("control", "hw-request-known", "hw-request",
                                   "state-known", "powered")}}

    def rclocks(self):
        # Both real RSC buses are children of the already-configured AHB RCG.
        for name, offset, output in (
                ("iface", 0x400c, "disp_cc_mdss_rscc_ahb_clk"),
                ("gdsc", 0x4004, "disp_cc_mdss_non_gdsc_ahb_clk")):
            self.put(CC + offset, 1)
            assert self.rq(f"input.{name}.period") == PERIOD
            assert self.qget(DISPCC + "/" + output, "qtest-clock-period") == PERIOD

    def supply(self, hardware=True):
        self.power()
        self.clocks()
        self.rclocks()
        self.put(GDSC_BASE, 2 if hardware else 0)

    def reject_rsc(self, address, reason, *, value=0, width="l", write=True):
        saved, before = self.rstate(), self.stderr()
        if write:
            self.put(address, value, width)
        else:
            self.get(address, width)
        resource, offset = (1, address - WRAP) if address >= WRAP else (0, address - DRV)
        expected = (f"{TYPE}: rejected {'write' if write else 'read'} "
                    f"resource={resource} offset={offset:#x} "
                    f"size={dict(b=1, w=2, l=4, q=8)[width]} "
                    f"value={value if write else 0:#x} reason={reason}")
        lines = self.stderr()[len(before):].splitlines()
        assert lines.count(expected) == 1, (expected, lines)
        assert len([x for x in lines if TYPE + ": rejected" in x]) == 1
        assert self.rstate() == saved

    def enter(self, *, complete=True):
        self.put(MODES, 7)
        self.put(F0_HI, 0xffffffff)
        self.put(F0_LO, 0xffffffff)
        self.put(CTRL, 9)
        assert self.rq("phase") == ARMED
        self.put(OVERRIDE2, 0)
        self.put(OVERRIDE, 3)
        assert self.rq("phase") == BUSY
        self.put(OVERRIDE, 0x201)
        assert self.rq("request-known") and not self.rq("request-on")
        assert self.get(POWER) == (0x1000 if complete else 0)
        assert self.rq("phase") == (ASLEEP if complete else COLLAPSING)
        if complete:
            self.put(OVERRIDE, 0x101)

    def wake(self):
        self.put(OVERRIDE, 0)
        self.put(F1_LO, 0)
        self.put(F1_HI, 0)
        self.put(CTRL, 1)
        assert self.rq("request-known") and self.rq("request-on")


def default_off(r):
    assert r.rq("enabled-reference") is False
    assert r.rq("phase") == UNKNOWN
    assert r.qget(GDSC, "reference-identity") == 0x4d445331
    r.supply()
    assert not r.qget(GDSC, "domain0.hw-request-known")
    assert not r.qget(GDSC, "domain0.state-known")
    r.put(CC + 0x4000, 1)
    assert not r.rq("reset-asserted") and not r.rq("handoff-lost")
    assert not r.qget(GDSC, "domain0.hw-request-known")
    r.put(CC + 0x4000, 0)
    before = r.stderr()
    r.get(CTRL)
    r.get(POWER)
    added = r.stderr()[len(before):]
    assert 'reference-disabled' not in added and TYPE not in added
    assert 'Invalid read' in added


def existing_initializer(args, out):
    """Exercise the unmodified old initializer through all shared addresses."""
    r = InitRig(SimpleNamespace(qemu=args.qemu, machine=ON_MACHINE),
                out / 'existing_initializer')
    try:
        assert r.qget('/machine/mdss-rsc', 'enabled-reference') is False
        assert r.qget('/machine/sde-rsc', 'profile-id') == PROFILE
        writes = run_initializer(r)
        assert r.qget(GDSC, 'reference-identity') == 0x4d445331
        return {'old_profile': PROFILE, 'actual_mmio_writes': len(writes),
                'old_initializer_readback_passed': True}
    finally:
        r.close()


def conflicting_profiles(args, out):
    directory = out / 'conflicting_profiles'
    directory.mkdir()
    command = [str(Path(args.qemu).resolve()), '-M', ON_MACHINE,
               '-accel', 'qtest', '-m', '128M', '-smp', '8', '-S',
               '-display', 'none', '-monitor', 'none', '-serial', 'null',
               '-serial', 'null', '-global', 'qcom-mdss-gdsc.enabled-reference=on',
               '-global', TYPE + '.enabled-reference=on']
    put_json(directory / 'command.json', command)
    with (directory / 'stdout').open('xb') as o, (directory / 'stderr').open('xb') as e:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=o, stderr=e)
        try:
            code = process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.terminate()
            process.wait(timeout=10)
            raise
    error = (directory / 'stderr').read_text()
    assert code == 1 and ('mdss-rsc enabled-reference and '
        'sde-rsc-init-reference are mutually exclusive') in error, error
    evidence = {'exit_code': code, 'pid': process.pid, 'actually_waited_and_reaped': True,
                'forced_terminate': False, 'guest_cpu_executed': False}
    put_json(directory / 'result.json', evidence)
    return evidence


def explicit_manual_wake(r):
    r.supply()
    assert r.rq("phase") == UNKNOWN
    assert not r.qget(GDSC, "domain0.state-known")
    r.reject_rsc(POWER, "power-feedback-unknown", write=False)
    r.reject(0x144, "power-unknown", value=0x103e)
    r.reject_rsc(CTRL, "manual-wake-order", value=1)
    r.put(F1_LO, 0)
    r.reject_rsc(CTRL, "manual-wake-order", value=1)
    r.put(F1_HI, 0)
    r.put(CTRL, 1)
    assert r.rq("phase") == AWAKE and r.get(POWER) == 0
    r.configure()


def declared_handoff(r):
    assert r.qget(GDSC, "reference-identity") == 0x4d445332
    assert r.rq("request-known") and r.rq("request-on")
    assert r.rq("phase") == WAKING
    # A handoff request alone cannot power an unknown parent or cold GDSC.
    assert not r.qget(GDSC, "domain0.powered")
    r.put(GDSC_BASE, 2)
    assert not r.qget(GDSC, "domain0.state-known")
    r.reject_rsc(POWER, "clock-off", write=False)
    r.power()
    r.put(GDSC_BASE, 2)
    assert r.qget(GDSC, "domain0.powered")
    # Latched firmware request does not depend on register-clock accesses.
    assert r.rq("phase") == AWAKE and not r.rq("register-accessible")
    r.clocks()
    r.configure()
    r.rclocks()
    assert r.get(POWER) == 0


def mode2_order_and_feedback(r):
    r.supply()
    r.configure()
    r.reject_rsc(OVERRIDE, "force-idle-order", value=0x201)
    r.reject_rsc(CTRL, "mode2-entry-order", value=9)
    r.put(MODES, 7)
    r.put(CTRL, 9)
    r.reject_rsc(OVERRIDE, "force-idle-order", value=0x201)
    r.put(OVERRIDE, 3)
    r.put(OVERRIDE, 0x201)
    assert r.rq("phase") == ASLEEP
    assert r.get(POWER) == 0x1000
    assert not r.qget(GDSC, "domain0.powered")
    r.reject(0x144, "power-off", write=False)
    r.reject_rsc(CTRL, "manual-wake-order", value=1)
    r.wake()
    assert r.rq("phase") == AWAKE and r.get(POWER) == 0
    r.put(MODES, 3)
    r.put(OVERRIDE, 0x101)
    assert [r.get(BASE + x) for x in OFFSETS] == list(SM8250)
    assert not r.qom("irq-level")


def actual_pending_transitions(r):
    r.supply(hardware=False)
    r.enter(complete=False)
    # Software-on overrides the external RSC request. No collapsed ACK yet.
    assert r.qget(GDSC, "domain0.powered")
    r.put(GDSC_BASE, 2)
    assert r.rq("phase") == ASLEEP and r.get(POWER) == 0x1000
    r.qt(f"set_irq_in {GDSC} parent-on 0 0")
    r.wake()
    assert r.rq("phase") == WAKING and r.get(POWER) == 0x1000
    r.qt(f"set_irq_in {GDSC} parent-known 0 0")
    r.reject_rsc(POWER, "power-feedback-unknown", write=False)
    r.qt(f"set_irq_in {GDSC} parent-on 0 1")
    r.qt(f"set_irq_in {GDSC} parent-known 0 1")
    assert r.rq("phase") == AWAKE and r.get(POWER) == 0
    # Failed-entry recovery cancels BUSY through the driver's wake sequence.
    r.put(MODES, 7)
    r.put(CTRL, 9)
    r.put(OVERRIDE, 3)
    r.wake()
    assert r.rq("phase") == AWAKE


def strict_registers_and_clock_gate(r):
    r.supply()
    for width in ("b", "w", "q"):
        r.reject_rsc(CTRL, "access-shape", width=width, value=0)
        r.reject_rsc(CTRL, "access-shape", width=width, write=False)
    r.reject_rsc(CTRL + 1, "access-shape", width="b")
    r.reject_rsc(CTRL, "unsupported-bits", value=0x10)
    r.reject_rsc(POWER, "read-only", value=0x1000)
    r.reject_rsc(OVERRIDE2, "vsync-solver-not-modeled", value=1)
    r.reject_rsc(F1_LO, "timed-wake-not-modeled", value=1)
    r.reject_rsc(MODES, "unsupported-modes", value=1)
    for branch in (0x400c, 0x4004):
        r.put(CC + branch, 0)
        r.reject_rsc(POWER, "clock-off", write=False)
        r.reject_rsc(MODES, "clock-off", value=7)
        assert r.qget(GDSC, "domain0.powered")
        r.put(CC + branch, 1)
    # No fake hardware ID or sequence-PC leaf: only mapped words are owned.
    mtree = r.monitor("human-monitor-command", {"command-line": "info mtree -f"})
    (r.directory / "mtree.txt").write_text(mtree)
    assert r.rq("mapped-bytes") == 36
    assert r.get(POWER) == 0


def system_reset(r):
    r.events.clear()
    r.monitor("system_reset")
    end = time.monotonic() + 5
    while True:
        r.monitor("query-status")
        if any(x.get("event") == "RESET" for x in r.events):
            break
        assert time.monotonic() < end
        time.sleep(0.01)


def reset_handoff(r):
    r.supply()
    r.enter()
    system_reset(r)
    assert r.rq("request-on") and r.rq("phase") == WAKING
    assert not r.rq("reset-asserted") and not r.rq("handoff-lost")
    assert r.qget(GDSC, "domain0.control") == 1
    assert not r.rq("power-on")
    assert r.rq("reg.1.0000") == 1 and r.rq("reg.0.0c20") == 3
    r.supply()
    assert r.rq("phase") == AWAKE and r.get(POWER) == 0


def assert_reset_unknown(r):
    assert r.rq("handoff-lost") and r.rq("phase") == UNKNOWN
    assert not r.rq("request-known") and not r.rq("request-on")
    assert not r.qget(GDSC, "domain0.hw-request-known")
    assert not r.qget(GDSC, "domain0.state-known")


def reject_reset_recovery(r):
    r.put(OVERRIDE, 0)
    r.put(F1_LO, 0)
    r.put(F1_HI, 0)
    r.reject_rsc(CTRL, "reset-state-unknown", value=1)
    assert_reset_unknown(r)


def block_reset_handoff_loss(r):
    r.supply()
    r.configure()
    assert r.rq("phase") == AWAKE
    r.put(CC + 0x4000, 1)
    assert r.qget(DISPCC, "reg.4000") == 1
    assert r.rq("reset-asserted")
    assert_reset_unknown(r)
    assert r.rstate()["registers"] == [0] * len(REGS)
    r.reject_rsc(CTRL, "reset-asserted", value=1)
    r.reject_rsc(POWER, "reset-asserted", write=False)
    r.put(CC + 0x4000, 0)
    assert not r.rq("reset-asserted")
    reject_reset_recovery(r)
    system_reset(r)
    assert not r.rq("reset-asserted") and not r.rq("handoff-lost")
    assert r.rq("request-known") and r.rq("phase") == WAKING
    r.supply()
    assert r.rq("phase") == AWAKE


def block_reset_without_register_clocks(r):
    r.supply()
    for branch in (0x400c, 0x4004):
        r.put(CC + branch, 0)
    assert not r.rq("register-accessible")
    assert r.qget(GDSC, "domain0.powered")
    r.put(CC + 0x4000, 1)
    assert r.rq("reset-asserted")
    assert_reset_unknown(r)
    r.put(CC + 0x4000, 0)
    for branch in (0x400c, 0x4004):
        r.put(CC + branch, 1)
    assert r.rq("register-accessible")
    reject_reset_recovery(r)


def prepare_state(r, state):
    r.supply(hardware=state != "collapse_pending")
    r.configure()
    if state in ("asleep", "wake_pending", "collapse_pending"):
        r.enter(complete=state != "collapse_pending")
    if state in ("reset_held", "reset_released"):
        r.put(CC + 0x4000, 1)
        if state == "reset_released":
            r.put(CC + 0x4000, 0)
        assert_reset_unknown(r)
    if state == "wake_pending":
        r.qt(f"set_irq_in {GDSC} parent-on 0 0")
        r.wake()
        assert r.rq("phase") == WAKING


def migration(args, out, state):
    name = "migrate_" + state
    stream = out / "streams" / (name + ".mig")
    source = RscRig(args, out / (name + "-source"))
    try:
        prepare_state(source, state)
        source.monitor("stop")
        saved, ubwc = source.rstate(), source.state()
        source.monitor("migrate", file_channels(stream))
        assert source.migrate_wait()["status"] == "completed"
        identity = {"bytes": stream.stat().st_size, "sha256": sha(stream),
                    "virtual_ns": source.clock_ns, "payload_modified": False}
        assert source.rstate() == saved
    finally:
        source.close()
    target = RscRig(args, out / (name + "-target"), incoming=True)
    try:
        target.supply()
        if state == "awake":
            target.enter()
        target.set_clock(identity["virtual_ns"])
        before = target.count["device_mmio"]
        target.monitor("migrate-incoming", file_channels(stream))
        assert target.migrate_wait()["status"] == "completed"
        assert target.rstate() == saved and target.state() == ubwc
        assert target.count["device_mmio"] == before
        if state in ("reset_held", "reset_released"):
            assert target.rq("reset-asserted") == (state == "reset_held")
            assert_reset_unknown(target)
            if state == "reset_held":
                target.put(CC + 0x4000, 0)
            reject_reset_recovery(target)
            system_reset(target)
            assert not target.rq("handoff-lost")
            target.supply()
            assert target.rq("phase") == AWAKE
            assert sha(stream) == identity["sha256"]
            return {**identity, "source_state": saved,
                    "first_observation_before_device_mmio": True,
                    "block_reset_loss_survived_restore": True,
                    "continued_after_restore": True}
        # Continue through the connected request/feedback path after restore.
        target.qt(f"set_irq_in {GDSC} parent-on 0 1")
        target.qt(f"set_irq_in {GDSC} parent-known 0 1")
        target.put(GDSC_BASE, 2)
        if state in ("asleep", "collapse_pending"):
            target.wake()
        assert target.rq("phase") == AWAKE and target.get(POWER) == 0
        assert [target.get(BASE + x) for x in OFFSETS] == list(SM8250)
        assert sha(stream) == identity["sha256"]
        return {**identity, "source_state": saved,
                "first_observation_before_device_mmio": True,
                "continued_after_restore": True}
    finally:
        target.close()


def profile_rejection(args, out, name, source_kind, target_kind):
    stream = out / "streams" / (name + ".mig")

    def create(kind, directory, incoming=False):
        if kind == "legacy":
            return UbwcRig(SimpleNamespace(qemu=args.legacy_qemu), directory,
                           incoming=incoming)
        return RscRig(args, directory, reference=kind != "off",
                      handoff=kind != "unknown", incoming=incoming)

    source = create(source_kind, out / (name + "-source"))
    try:
        source.power()
        source.clocks()
        source.configure()
        source.monitor("stop")
        source.monitor("migrate", file_channels(stream))
        assert source.migrate_wait()["status"] == "completed"
        digest = sha(stream)
    finally:
        source.close()
    target = create(target_kind, out / (name + "-target"), incoming=True)
    target.expected_exit = 1
    target.expected_failure = True
    try:
        try:
            target.monitor("migrate-incoming", file_channels(stream))
        except (EOFError, OSError):
            pass
        assert target.wait_exit(10) == 1
        log = target.stderr()
        if {source_kind, target_kind} == {"awake", "unknown"}:
            expected = "handoff_profile"
            device = "qcom-sm8250-mdss-rsc"
            target_value = int(target_kind == "awake")
            source_value = int(source_kind == "awake")
        else:
            expected = "reference_identity"
            device = "qcom-mdss-gdsc"
            target_value = 0x4D445331 if target_kind in ("off", "legacy") else 0x4D445332
            source_value = 0x4D445331 if source_kind in ("off", "legacy") else 0x4D445332
        # VMSTATE_UINT32_EQUAL identifies the owning section and the hexadecimal
        # target/source values. It does not print the field name.
        assert target_value != source_value
        diagnostic = (f"error while loading state for instance 0x0 of device '{device}': "
                      f"{target_value:x} != {source_value:x}\n")
        assert "load of migration failed:" in log and diagnostic in log, log
        assert sha(stream) == digest
        return {"source": source_kind, "target": target_kind,
                "stream_sha256": digest, "payload_modified": False,
                "expected_failed_field": expected, "expected_failed_device": device,
                "expected_target_value": target_value, "expected_source_value": source_value,
                "migration_diagnostic": diagnostic.strip(), "exit_code": 1}
    finally:
        target.close()


def reset_version_rejection(args, out, old_source):
    name = "reset_v1_to_v2" if old_source else "reset_v2_to_v1"
    stream = out / "streams" / (name + ".mig")
    src_bin = args.pre_reset_qemu if old_source else args.qemu
    dst_bin = args.qemu if old_source else args.pre_reset_qemu
    source = RscRig(SimpleNamespace(qemu=src_bin), out / (name + "-source"))
    try:
        source.supply()
        source.monitor("stop")
        source.monitor("migrate", file_channels(stream))
        assert source.migrate_wait()["status"] == "completed"
        digest = sha(stream)
    finally:
        source.close()
    target = RscRig(SimpleNamespace(qemu=dst_bin), out / (name + "-target"),
                    incoming=True)
    target.expected_exit = 1
    target.expected_failure = True
    try:
        try:
            target.monitor("migrate-incoming", file_channels(stream))
        except (AssertionError, EOFError, OSError):
            pass
        assert target.wait_exit(10) == 1
        log = target.stderr()
        diagnostic = (f"{TYPE}: incoming version_id 1 is too old for local minimum version_id 2"
                      if old_source else f"unsupported version 2 for '{TYPE}' v1")
        assert diagnostic in log, log
        assert sha(stream) == digest
        return {"name": name, "stream_sha256": digest,
                "payload_modified": False, "expected_exit": 1,
                "enabled_old_stream_rejected": True}
    finally:
        target.close()


def disabled_version_compatibility(args, out, old_source):
    name = "disabled_v1_to_v2" if old_source else "disabled_v2_to_v1"
    stream = out / "streams" / (name + ".mig")
    src_bin = args.pre_reset_qemu if old_source else args.qemu
    dst_bin = args.qemu if old_source else args.pre_reset_qemu
    source = RscRig(SimpleNamespace(qemu=src_bin), out / (name + "-source"),
                    reference=False)
    try:
        source.supply(hardware=False)
        source.configure()
        source.monitor("stop")
        saved = source.state()
        clock_ns = source.clock_ns
        source.monitor("migrate", file_channels(stream))
        assert source.migrate_wait()["status"] == "completed"
        digest = sha(stream)
    finally:
        source.close()
    target = RscRig(SimpleNamespace(qemu=dst_bin), out / (name + "-target"),
                    reference=False, incoming=True)
    try:
        target.set_clock(clock_ns)
        before = target.count["device_mmio"]
        target.monitor("migrate-incoming", file_channels(stream))
        assert target.migrate_wait()["status"] == "completed"
        assert target.state() == saved
        assert not target.qget(GDSC, "domain0.hw-request-known")
        assert target.count["device_mmio"] == before
        assert sha(stream) == digest
        return {"name": name, "stream_sha256": digest,
                "payload_modified": False, "default_stream_compatible": True,
                "first_observation_before_device_mmio": True}
    finally:
        target.close()


def cleanup(out):
    records = []
    for path in sorted(out.glob("*/cleanup.json")):
        v = json.loads(path.read_text())
        assert v["actually_waited_and_reaped"] and v["wait_calls"], v
        assert v["exit_code"] == v["expected_exit_code"], v
        assert not v["forced_terminate"] and not v["forced_kill"], v
        assert not v["signals_to_preexisting_processes"], v
        assert v["unexpected_qtest_drain_lines"] == [], v
        if v["exit_code"] == 0:
            assert v["quit_sent"] and v["quit_acknowledged"], v
            assert v["quit_error"] is None, v
        for channel in v["drains"].values():
            assert channel["error"] is None, v
            assert channel["terminal"] in ("eof", "reset"), v
        records.append({"fixture": path.parent.name, **v})
    assert records
    return records


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--qemu", required=True)
    p.add_argument("--legacy-qemu", help="real pre-RSC binary, optional two-way refusal")
    p.add_argument("--pre-reset-qemu", help="real enabled-RSC version-1 binary")
    p.add_argument("--out", required=True)
    args = p.parse_args()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=False)
    (out / "streams").mkdir()
    report = {"schema": "tb371fc-mdss-rsc-v2", "passed": False,
              "qemu_sha256": sha(args.qemu), "test_sha256": sha(__file__),
              "legacy_qemu_sha256": sha(args.legacy_qemu) if args.legacy_qemu else None,
              "pre_reset_qemu_sha256": sha(args.pre_reset_qemu) if args.pre_reset_qemu else None,
              "checks": [], "migrations": [], "processes": [],
              "hardware_reset_measured": False, "linux_boot_tested": False,
              "display_tested": False, "request_or_feedback_irq_injected": False,
              "disconnected_mmxc_parent_fixture": True,
              "migration_streams_modified": False}
    try:
        for fun in (default_off, explicit_manual_wake, declared_handoff,
                    mode2_order_and_feedback, actual_pending_transitions,
                    strict_registers_and_clock_gate, reset_handoff,
                    block_reset_handoff_loss, block_reset_without_register_clocks):
            r = RscRig(args, out / fun.__name__, reference=fun != default_off,
                       handoff=fun != explicit_manual_wake)
            try:
                fun(r)
                report["checks"].append({"name": fun.__name__, "passed": True})
            finally:
                r.close()
        for state in ("awake", "asleep", "wake_pending", "collapse_pending",
                      "reset_held", "reset_released"):
            result = migration(args, out, state)
            report["migrations"].append({"name": state, **result})
            report["checks"].append({"name": "migrate_" + state, "passed": True})
        report['existing_initializer'] = existing_initializer(args, out)
        report['checks'].append({'name': 'existing_initializer', 'passed': True})
        report['conflicting_profiles'] = conflicting_profiles(args, out)
        report['checks'].append({'name': 'conflicting_profiles', 'passed': True})
        pairs = [("off_to_rsc", "off", "awake"),
                 ("rsc_to_off", "awake", "off"),
                 ("handoff_mismatch", "awake", "unknown")]
        if args.legacy_qemu:
            pairs += [("legacy_to_rsc", "legacy", "awake"),
                      ("rsc_to_legacy", "awake", "legacy")]
        for name, source, target in pairs:
            result = profile_rejection(args, out, name, source, target)
            report["migrations"].append({"name": name, **result})
            report["checks"].append({"name": name, "passed": True})
        if args.pre_reset_qemu:
            for old_source in (True, False):
                for fun in (reset_version_rejection, disabled_version_compatibility):
                    result = fun(args, out, old_source)
                    report["migrations"].append(result)
                    report["checks"].append({"name": result["name"], "passed": True})
            assert sha(args.pre_reset_qemu) == report["pre_reset_qemu_sha256"]
        report["processes"] = cleanup(out)
        report["checks"].append({"name": "owned_children_reaped", "passed": True})
        expected = 21 + (2 if args.legacy_qemu else 0) + (4 if args.pre_reset_qemu else 0)
        assert len(report["checks"]) == expected
        assert sha(args.qemu) == report["qemu_sha256"]
        if args.legacy_qemu:
            assert sha(args.legacy_qemu) == report["legacy_qemu_sha256"]
        report["passed"] = True
    except BaseException as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
        report["traceback"] = traceback.format_exc()
    put_json(out / "result.json", report)
    print(json.dumps({"passed": report["passed"], "checks": len(report["checks"]),
                      "result": str(out / "result.json")}, sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
