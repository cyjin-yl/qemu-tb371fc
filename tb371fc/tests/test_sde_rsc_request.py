#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""RSC request wiring through real RPMh, GDSC, DISPCC and MDSS configuration.

The awake initialization is explicitly selected reference state. No silicon
reset value, RSC sequencer execution, Linux boot or display frame is attested.
No power/request GPIO is injected: all changes use mapped producer registers.
"""
import argparse
import json
from pathlib import Path
import time
import traceback

from qce_bam_test_transport import file_channels, put_json, sha
from test_mdss_ubwc import UbwcRig, GDSC, GDSC_BASE, CC
from test_rpmh_sm8250 import RESOURCES, MSG, ISSUED, COMPLETE

RSC = "/machine/sde-rsc"
WRAPPER, DRV, APPS_TCS = 0x0af30000, 0x0af20000, 0x18220d00
CONTROL, OVERRIDE, POWER_STATUS, OVERRIDE2 = 0, 4, 0x24, 0x40
BCR, WAIT, HW_MODE, POWER_ON = CC + 0x4000, 0x22f000, 2, 1 << 31
MACHINE = ("tb371fc,gcc-boot-configured=off,ufs-enabled=off,"
           "rpmh-profile=reference,rpmh-boot-configured=off,"
           "sde-rsc-init-reference=on")

if not __debug__:
    raise SystemExit("Acceptance requires assertions; do not use -O.")


class RscRig(UbwcRig):
    def __init__(self, args, directory, *, request=True, awake=True, incoming=False):
        options = []
        for key, enabled in (("power-request-reference", request),
                             ("awake-reference-init", awake)):
            options += ["-global", "qcom-sm8250-sde-rsc." + key + "=" +
                        ("on" if enabled else "off")]
        super().__init__(args, directory, incoming=incoming, machine=MACHINE,
                         extra_args=options)

    def rsc(self, prop):
        return self.qget(RSC, prop)

    def resource(self, name):
        return self.qget("/machine/rpmh", "res." + name + ".value")

    def vote(self, name, value):
        # Actual applications DRV2 TCS0, using the explicit RPMh reference DB.
        for offset, data in ((0x14, 0), (0x1c, 0), (8, 1),
                             (0x30, MSG), (0x34, RESOURCES[name]["address"]),
                             (0x38, value), (0x10, 0), (0x1c, 1),
                             (0x14, 0x10000), (0x14, 0x1010000)):
            self.put(APPS_TCS + offset, data)
        before = self.resource(name)
        self.step(999)
        assert self.resource(name) == before
        self.step(1)
        assert self.resource(name) == value
        assert self.get(APPS_TCS + 0x3c) == ISSUED | COMPLETE

    def expect_request(self, known):
        assert self.rsc("request-known") is known
        # Unknown validity deasserts the carrier, without claiming a known off.
        assert self.rsc("request") is known
        assert self.qget(GDSC, "domain0.hw-request-known") is known
        assert self.qget(GDSC, "domain0.hw-request") is known

    def native_handoff(self, known=True):
        self.vote("xo.lvl", 3)
        self.vote("mmcx.lvl", 1)
        # Linux enable: clear collapse, observe on, then select HW control.
        self.put(GDSC_BASE, WAIT)
        assert self.get(GDSC_BASE) == WAIT | POWER_ON
        self.put(GDSC_BASE, WAIT | HW_MODE)
        self.expect_request(known)
        assert self.qget(GDSC, "domain0.state-known") is known
        assert self.qget(GDSC, "domain0.powered") is known
        self.clocks()
        assert self.qom("register-accessible") is known

    def reject_rsc(self, offset, *, value=None, width="l"):
        before = self.stderr()
        saved = self.snapshot()
        if value is None:
            self.get(WRAPPER + offset, width)
        else:
            self.put(WRAPPER + offset, value, width)
        assert "qcom-sm8250-sde-rsc: rejected" in self.stderr()[len(before):]
        assert self.snapshot() == saved

    def snapshot(self):
        return {
            "rsc": {name: self.rsc(name) for name in (
                "profile-id", "request-known", "request", "awake-state-lost",
                "reset-asserted", "reg.000", "reg.004", "reg.040")},
            "gdsc": {name: self.qget(GDSC, "domain0." + name) for name in (
                "control", "request-known", "requested", "hw-request-known",
                "hw-request", "state-known", "powered")},
            "ubwc": self.state(),
            "mmcx": self.resource("mmcx.lvl"),
            "xo": self.resource("xo.lvl"),
        }

    def block_reset(self):
        self.put(BCR, 1)
        assert self.rsc("reset-asserted")
        self.expect_request(False)
        self.put(BCR, 0)
        assert not self.rsc("reset-asserted")
        self.expect_request(False)
        assert self.rsc("awake-state-lost")

    def system_reference_reset(self):
        self.events.clear()
        self.monitor("system_reset")
        deadline = time.monotonic() + 5
        while True:
            self.monitor("query-status")
            if any(event.get("event") == "RESET" for event in self.events):
                break
            assert time.monotonic() < deadline
            time.sleep(0.01)
        self.expect_request(True)
        assert self.qget(GDSC, "domain0.control") == 1
        assert not self.qom("register-accessible")
        assert self.state()["registers"] == [0, 0, 0]


def legacy_profile(r):
    assert r.rsc("profile-id") == 0x52534301
    r.expect_request(False)
    r.reject_rsc(CONTROL, value=1)
    before = r.stderr()
    assert r.get(WRAPPER + POWER_STATUS) == 0
    assert r.stderr() == before
    r.put(WRAPPER + OVERRIDE, 0x100)
    assert r.get(WRAPPER + OVERRIDE) == 0x100
    # Passive initialization alone must not silently become a power producer.
    r.native_handoff(False)
    r.reject(0x144, "power-unknown")


def unknown_initial_state(r):
    assert r.rsc("profile-id") == 0x52534302
    r.expect_request(False)
    r.put(WRAPPER + CONTROL, 1)
    r.put(WRAPPER + OVERRIDE, 0x100)
    r.put(WRAPPER + OVERRIDE2, 0)
    r.step(1_000_000)
    r.expect_request(False)
    r.native_handoff(False)
    r.reject(0x144, "power-unknown")
    r.reject_rsc(POWER_STATUS)


def native_chain_and_parent_withdrawal(r):
    r.expect_request(True)
    r.native_handoff()
    r.configure()
    # The actual display RPMh DRV retains its ID and TCS owner.
    assert r.get(DRV) == 0x20700
    assert r.get(DRV + 0xc) == 0x80000002
    r.vote("mmcx.lvl", 0)
    r.expect_request(True)
    assert r.qget(GDSC, "domain0.state-known")
    assert not r.qget(GDSC, "domain0.powered")
    r.reject(0x144, "power-off")
    r.vote("mmcx.lvl", 1)
    assert r.qom("register-accessible")
    r.configure()
    r.reject_rsc(POWER_STATUS)


def solver_and_mode2_withdrawal(r):
    r.native_handoff()
    r.configure()
    r.put(WRAPPER + OVERRIDE, 0x101)  # v3 CMD/VID solver enable.
    r.expect_request(False)
    assert r.rsc("awake-state-lost")
    r.reject(0x144, "power-unknown")
    r.put(WRAPPER + OVERRIDE, 0x100)
    r.step(1_000_000)
    r.expect_request(False)  # Disabling the solver cannot prove it woke.
    r.reject_rsc(POWER_STATUS)
    r.block_reset()
    r.reject(0x144, "power-unknown")
    r.system_reference_reset()
    r.native_handoff()
    r.configure()
    for offset, value in ((CONTROL, 9), (OVERRIDE2, 0),
                           (OVERRIDE, 3), (OVERRIDE, 0x201)):
        r.put(WRAPPER + offset, value)  # Actual v3 mode-2 trigger order.
    r.expect_request(False)
    r.reject_rsc(POWER_STATUS)
    r.reject(0x144, "power-unknown")
    r.block_reset()
    r.reject(0x144, "power-unknown")


def strict_controls_and_reset(r):
    r.native_handoff()
    r.configure()
    for offset, value in ((CONTROL, 0x11), (OVERRIDE, 0x400),
                           (OVERRIDE2, 0x80)):
        r.reject_rsc(offset, value=value)
    r.reject_rsc(CONTROL, value=0, width="q")
    r.reject_rsc(CONTROL, value=0, width="b")
    r.reject_rsc(0x2c)
    r.put(BCR, 1)
    r.expect_request(False)
    r.reject_rsc(CONTROL, value=1)
    r.reject(0x144, "power-unknown")
    r.put(BCR, 0)
    r.expect_request(False)
    r.put(WRAPPER + CONTROL, 1)
    r.put(WRAPPER + OVERRIDE, 0x100)
    r.expect_request(False)
    r.reject(0x144, "power-unknown")
    r.system_reference_reset()
    r.native_handoff()
    r.configure()


def migration(args, out, scenario):
    stream = out / "streams" / (scenario + ".mig")
    source = RscRig(args, out / (scenario + "-source"))
    try:
        source.native_handoff()
        source.configure()
        if scenario == "sequence-unknown":
            source.put(WRAPPER + CONTROL, 9)
        elif scenario == "reset-held":
            source.put(BCR, 1)
        source.monitor("stop")
        saved = source.snapshot()
        source.monitor("migrate", file_channels(stream))
        assert source.migrate_wait()["status"] == "completed"
        virtual_ns = source.clock_ns
        digest = sha(stream)
    finally:
        source.close()
    target = RscRig(args, out / (scenario + "-target"), incoming=True)
    try:
        target.set_clock(virtual_ns)
        target.monitor("migrate-incoming", file_channels(stream))
        assert target.migrate_wait()["status"] == "completed"
        assert target.snapshot() == saved
        assert target.count["device_mmio"] == 0
        assert target.count["cont"] == 0
        if scenario == "reset-held":
            target.put(BCR, 0)
        if scenario != "awake":
            target.expect_request(False)
            target.put(WRAPPER + CONTROL, 1)
            target.put(WRAPPER + OVERRIDE, 0x100)
            target.expect_request(False)
            target.reject(0x144, "power-unknown")
            # Selecting software GDSC control is a distinct real request;
            # it does not make the RSC hardware request known.
            target.put(GDSC_BASE, WAIT)
            target.expect_request(False)
        target.configure()
        assert sha(stream) == digest
        return {"scenario": scenario, "stream_sha256": digest,
                "first_observation_before_mmio": True, "source": saved}
    finally:
        target.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=False)
    (out / "streams").mkdir()
    report = {"passed": False, "checks": [], "migrations": [],
              "qemu_sha256": sha(args.qemu), "test_sha256": sha(__file__),
              "awake_state_is_explicit_reference_assumption": True,
              "silicon_reset_verified": False, "gpio_injection": False,
              "linux_boot_tested": False, "sequencer_executed": False}
    try:
        for function in (legacy_profile, unknown_initial_state,
                         native_chain_and_parent_withdrawal,
                         solver_and_mode2_withdrawal, strict_controls_and_reset):
            r = RscRig(args, out / function.__name__,
                       request=function is not legacy_profile,
                       awake=function not in (legacy_profile, unknown_initial_state))
            try:
                function(r)
                report["checks"].append(function.__name__)
            finally:
                r.close()
        for scenario in ("awake", "sequence-unknown", "reset-held"):
            report["migrations"].append(migration(args, out, scenario))
        for path in sorted(out.glob("*/cleanup.json")):
            record = json.loads(path.read_text())
            assert record["actually_waited_and_reaped"]
            assert record["exit_code"] == 0
            assert record["quit_acknowledged"]
            assert not record["forced_terminate"] and not record["forced_kill"]
        report["passed"] = True
    except BaseException as error:
        report["error"] = f"{type(error).__name__}: {error}"
        report["traceback"] = traceback.format_exc()
    put_json(out / "result.json", report)
    print(json.dumps({"passed": report["passed"], "result": str(out / "result.json")}))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
