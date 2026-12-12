#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Compose fixed Linux DISPCC prepare, GDSC handoff and MDSS UBWC MMIO.

This is a QTest reference sequence, not Linux execution. Both children use the
same disconnected MMCX parent fixture. Only the existing explicit RSC
boot-handoff-awake input differs. No hardware-request GPIO, connected Clock,
child IRQ, GCC parentless-gate policy or guest default is replaced.
The existing component transport directly executes the selected QEMU ELF with
-accel qtest. The production TCG/full-DT guard is unchanged; no passthrough is
used and guest CPU execution is not qualified.
"""
import argparse
import json
from pathlib import Path
import traceback

from qce_bam_test_transport import put_json, sha
from test_mdss_ubwc import (
    UbwcRig, BASE, GDSC_BASE, CC, GDSC, DISPCC, OFFSETS, SM8250,
    GIC_PENDING, GIC_BIT,
)

if not __debug__:
    raise SystemExit("Acceptance requires assertions; do not use Python -O")

RSC = "/machine/mdss-rsc"
RSC_TYPE = "qcom-sm8250-mdss-rsc"
PERIOD_UNIT = 1_000_000_000 << 32
XO_HZ, PLL0_HZ, PLL1_HZ, MDP_HZ = 19_200_000, 1_380_000_000, 600_000_000, 460_000_000
LOCK, PCAL, OUTCTRL, RESET_N = 1 << 31, 1 << 27, 1, 4
UPDATE_BYPASS, ROOT_EN, ROOT_OFF = 1 << 23, 2, 1 << 31
GDSC_WAIT_MASK = 0xfff000
GDSC_WAITS = (2 << 20) | (2 << 16) | (15 << 12)
RETAIN_FF, HW_CONTROL, COLLAPSE, POWER_ON = 1 << 11, 2, 1, 1 << 31
CHECKS = (
    "no_handoff_hw_unknown",
    "authored_handoff_ubwc",
    "owned_children_reaped",
)
LINUX_COMMIT = "85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e"
PRIMARY_SHA256 = {
    "drivers/clk/qcom/dispcc-sm8250.c":
        "3ca29a9e75955aa707d820f5e67a1b94c34b69f901f4b275d45bab07e8538c56",
    "drivers/clk/qcom/gdsc.c":
        "8446bd9f49c4e2f1b49dd614b399e25fe0eec532bb92cc0b5fd039041542dee5",
    "drivers/clk/qcom/clk-alpha-pll.c":
        "d6936e6e7b6d316ecadd893eb0647465a36dbfa1f978829fc822b0adf33ae85c",
    "drivers/clk/qcom/clk-rcg2.c":
        "fe59dad0a2b5b15503e86e0ea4939258b1969a9da7643f6bf6230be331f9d596",
    "drivers/gpu/drm/msm/msm_mdss.c":
        "7633343141c618efeeb46abd186d70ee0d487f956f6f7b84186de6a86d9d72e9",
}


def identity(path, *, elf=False):
    path = Path(path)
    assert path.is_file(), path
    if elf:
        with path.open("rb") as source:
            assert source.read(4) == b"\x7fELF", path
    return {"bytes": path.stat().st_size, "sha256": sha(path)}


class MainlineRig(UbwcRig):
    def __init__(self, args, directory, *, handoff):
        super().__init__(args, directory, extra_globals=(
            "qcom-sm8250-dispcc.lucid-status-reference=on",
            RSC_TYPE + ".enabled-reference=on",
            RSC_TYPE + ".boot-handoff-awake=" + ("on" if handoff else "off"),
        ))
        self.stages = []

    def cq(self, prop):
        return self.qget(DISPCC, prop)

    def rq(self, prop):
        return self.qget(RSC, prop)

    def rate(self, name, hz):
        # This observes the existing numeric Clock and its connected output;
        # a branch enable bit alone is deliberately insufficient.
        assert self.cq("clk." + name + ".hz") == hz, name
        period = self.qget(DISPCC + "/" + name, "qtest-clock-period")
        assert period == (PERIOD_UNIT // hz if hz else 0), (name, period, hz)
        return period

    def stage(self, name):
        value = {
            "name": name, "virtual_ns": self.clock_ns,
            "gdsc": {key: self.qget(GDSC, "domain0." + key) for key in (
                "control", "state-known", "powered", "hw-request-known", "hw-request")},
            "rsc": {key: self.rq(key) for key in (
                "handoff-profile", "phase", "request-known", "request-on",
                "register-accessible")},
            "mdss": self.state(),
        }
        self.stages.append(value)
        return value


def rmw(r, address, mask, value):
    old = r.get(address)
    r.put(address, (old & ~mask) | (value & mask))


def poll(r, address, mask, value, *, limit_us=500):
    # Bounded source-style 1-us polling, using actual virtual-clock progress.
    for elapsed in range(limit_us + 1):
        got = r.get(address)
        if got & mask == value:
            return got
        if elapsed < limit_us:
            r.step(1000)
    raise AssertionError((hex(address), hex(mask), hex(value), hex(got)))


def configure_plls(r):
    # clk_trion_pll_configure is the fixed Lucid configure alias. Its zero
    # configuration fields are conditional omissions, not writes of zero.
    for base, l_value, alpha in ((0, 0x47, 0xe000), (0x1000, 0x1f, 0x4000)):
        assert not r.get(CC + base) & OUTCTRL
        assert r.get(CC + base + 0x38) == 0
        for offset, value in (
                (4, l_value), (8, 0x44), (0x40, alpha),
                (0x18, 0x20485699), (0x1c, 0x2261),
                (0x20, 0x329a699c), (0x10, 0x805)):
            r.put(CC + base + offset, value)
        rmw(r, CC + base, UPDATE_BYPASS, UPDATE_BYPASS)
        rmw(r, CC + base, OUTCTRL, 0)
        r.put(CC + base + 0x38, 0)
        rmw(r, CC + base, RESET_N, RESET_N)
        assert r.get(CC + base + 0x30) == 0
    rmw(r, CC + 0x8000, 0x10, 0x10)
    rmw(r, CC + 0x605c, 1, 1)
    assert r.get(CC + 0x8000) == 0x10
    assert r.get(CC + 0x605c) & 1
    # +605c has no numeric carrier in this board profile. Do not turn this
    # ordinary stored gate into an assertion of traffic or an invented rate.
    r.rate("disp_cc_xo_clk", 0)


def pll_enable(r, base, name, hz):
    r.put(CC + base + 0x38, 1)
    poll(r, CC + base, LOCK, LOCK)
    rmw(r, CC + base + 0x0c, 7, 7)
    rmw(r, CC + base, OUTCTRL, OUTCTRL)
    r.rate(name, hz)


def pll_prepare(r, base, name, hz):
    # __alpha_pll_trion_prepare: cold STATUS, enable then disable. The
    # cross-component case deliberately prepares both configured PLLs;
    # it does not attest which CCF call order a native boot would choose.
    assert r.get(CC + base + 0x30) == 0
    pll_enable(r, base, name, hz)
    rmw(r, CC + base, OUTCTRL, 0)
    rmw(r, CC + base + 0x0c, 7, 0)
    r.put(CC + base + 0x38, 0)
    rmw(r, CC + base, RESET_N, RESET_N)
    assert r.get(CC + base + 0x30) == PCAL
    assert not r.get(CC + base) & LOCK
    r.rate(name, 0)


def shared_rcg(r, command, cfg):
    # shared_disable parks at cfg=0 during registration. shared_enable later
    # installs the source-selected parked config. Both force/UPDATE/clear
    # paths use the same fixed clk-rcg2.c operations.
    rmw(r, CC + command, ROOT_EN, ROOT_EN)
    poll(r, CC + command, ROOT_OFF, 0)
    r.put(CC + command + 4, cfg)
    rmw(r, CC + command, 1, 1)
    poll(r, CC + command, 1, 0)
    rmw(r, CC + command, ROOT_EN, 0)
    assert r.get(CC + command + 4) == cfg


def prepare_and_handoff(r, handoff):
    before = r.stderr()
    assert r.rq("handoff-profile") == int(handoff)
    assert r.rq("request-known") is handoff
    assert r.rq("request-on") is handoff
    assert r.qget(GDSC, "reference-identity") == 0x4d445332
    assert r.qget(GDSC, "domain0.control") == COLLAPSE
    assert r.qget(GDSC, "parent-known") is False
    assert r.qom("register-accessible") is False
    assert r.qget(DISPCC + "/bi_tcxo", "qtest-clock-period") == PERIOD_UNIT // XO_HZ

    # The inherited machine has rpmh-profile=off. Only its disconnected parent
    # inputs are authored here; RSC request and GDSC feedback are never injected.
    r.qt(f"set_irq_in {GDSC} parent-on 0 1")
    r.qt(f"set_irq_in {GDSC} parent-known 0 1")
    assert r.get(GDSC_BASE) == COLLAPSE
    configure_plls(r)

    # qcom_cc_really_probe initializes this cold GDSC before shared-RCG init.
    rmw(r, GDSC_BASE, GDSC_WAIT_MASK | HW_CONTROL | 4, GDSC_WAITS)
    assert r.get(GDSC_BASE) == GDSC_WAITS | COLLAPSE
    r.stage("gdsc_initialized_collapsed")
    for command in (0x22bc, 0x20c8):
        shared_rcg(r, command, 0)
        assert r.get(CC + command) & ROOT_OFF
    pll_prepare(r, 0, "disp_cc_pll0", PLL0_HZ)
    pll_prepare(r, 0x1000, "disp_cc_pll1", PLL1_HZ)
    r.stage("lucid_status_prepared")

    # gdsc_enable: SW on/poll, delay, retain FF, HW control, delay.
    rmw(r, GDSC_BASE, COLLAPSE, 0)
    poll(r, GDSC_BASE, POWER_ON, POWER_ON, limit_us=1500)
    assert r.qget(GDSC, "domain0.control") == GDSC_WAITS
    assert r.qom("power-known") is True and r.qom("power-on") is True
    r.stage("software_on_polled")
    r.step(1000)
    rmw(r, GDSC_BASE, RETAIN_FF, RETAIN_FF)
    assert r.get(GDSC_BASE) == POWER_ON | GDSC_WAITS | RETAIN_FF
    r.stage("retain_ff")
    rmw(r, GDSC_BASE, HW_CONTROL, HW_CONTROL)
    r.step(1000)
    assert r.qget(GDSC, "domain0.control") == GDSC_WAITS | RETAIN_FF | HW_CONTROL
    r.stage("hardware_request_selected")

    # The fixed DT assigns 460 MHz MDP: PLL0 parent selector1 / divider3.
    # AHB selects the supported 19.2-MHz table entry. Neither cfg sets the
    # HW_CLK_CTRL bit used by the older XO-only fixture.
    pll_enable(r, 0, "disp_cc_pll0", PLL0_HZ)
    for command, cfg, branch, name, hz in (
            (0x22bc, 0x001, 0x2080, "disp_cc_mdss_ahb_clk", XO_HZ),
            (0x20c8, 0x105, 0x200c, "disp_cc_mdss_mdp_clk", MDP_HZ)):
        shared_rcg(r, command, cfg)
        assert r.get(CC + command) & ROOT_OFF
        rmw(r, CC + branch, 1, 1)
        poll(r, CC + branch, ROOT_OFF, 0)
        r.rate(name, hz)
    assert r.qom("input.iface.period") == r.rate("disp_cc_mdss_ahb_clk", XO_HZ)
    assert r.qom("input.core.period") == r.rate("disp_cc_mdss_mdp_clk", MDP_HZ)
    assert not r.rq("register-accessible")  # No manual RSC wake writes occurred.
    assert r.stderr() == before
    r.stage("numeric_clocks_enabled")


def run_case(args, out, *, handoff):
    name = CHECKS[int(handoff)]
    directory = out / ("authored-handoff" if handoff else "no-handoff")
    rig = MainlineRig(args, directory, handoff=handoff)
    try:
        prepare_and_handoff(rig, handoff)
        if handoff:
            assert rig.qget(GDSC, "domain0.state-known") is True
            assert rig.qget(GDSC, "domain0.powered") is True
            assert rig.get(GDSC_BASE) == POWER_ON | GDSC_WAITS | RETAIN_FF | HW_CONTROL
            before = rig.stderr()
            for offset, value in zip(OFFSETS, SM8250):
                rig.put(BASE + offset, value)
            assert [rig.get(BASE + offset) for offset in OFFSETS] == list(SM8250)
            assert rig.get(BASE + 0x10) == 0
            assert rig.qom("configuration-matches-sm8250") is True
            assert rig.stderr() == before
            rejected_reads, rejected_writes = 0, 0
        else:
            assert rig.qget(GDSC, "domain0.state-known") is False
            assert rig.qget(GDSC, "domain0.powered") is False
            assert rig.qom("register-accessible") is False
            before = rig.stderr()
            saved = rig.state()
            rig.get(GDSC_BASE)
            expected = ("qcom-mdss-gdsc: rejected read domain=0 offset=0x0 "
                        "size=4 value=0x0 reason=power-feedback-unknown")
            assert rig.stderr()[len(before):].splitlines() == [expected]
            assert rig.state() == saved
            for offset, value in zip(OFFSETS, SM8250):
                rig.reject(offset, "power-unknown", value=value)
                rig.reject(offset, "power-unknown", write=False)
            rig.reject(0x10, "power-unknown", write=False)
            assert rig.state()["registers"] == [0, 0, 0]
            rejected_reads, rejected_writes = 5, 3
        assert rig.qom("irq-level") is False
        assert rig.get(GIC_PENDING) & GIC_BIT == 0
        rig.stage("ubwc_accesses_finished")
        return {
            "name": name, "passed": True, "handoff_input_authored": handoff,
            "parent_fixture_authored": True, "hardware_request_gpio_injected": False,
            "clock_override_used": False, "child_irq_injected": False,
            "rejected_reads": rejected_reads, "rejected_writes": rejected_writes,
            "stages": rig.stages,
        }
    finally:
        rig.close()


def check_cleanup(out):
    records = []
    for name in ("no-handoff", "authored-handoff"):
        value = json.loads((out / name / "cleanup.json").read_text())
        assert value["actually_waited_and_reaped"] and value["wait_calls"], value
        assert value["exit_code"] == value["expected_exit_code"] == 0, value
        assert value["quit_sent"] and value["quit_acknowledged"], value
        assert value["quit_error"] is None, value
        assert not value["forced_terminate"] and not value["forced_kill"], value
        assert value["signals_to_preexisting_processes"] is False, value
        assert value["unexpected_qtest_drain_lines"] == [], value
        assert value["irq_events"] == [], value  # No IRQ interception or injection.
        assert value["counters"]["qom_set"] == 0, value
        for channel in value["drains"].values():
            assert not channel.get("not_opened"), value
            assert channel["error"] is None and channel["terminal"] == "eof", value
        records.append({"fixture": name, **value})
    return records


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", required=True, help="actual QEMU ELF for the existing QTest component transport")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=False)
    here = Path(__file__).resolve().parent
    sources = {name: identity(here / name) for name in (
        Path(__file__).name, "test_mdss_ubwc.py", "qce_bam_test_transport.py")}
    report = {
        "schema": "tb371fc-dispcc-mdss-mainline-sequence-v1", "passed": False,
        "qemu_elf": identity(args.qemu, elf=True), "source_files": sources,
        "linux_primary_commit": LINUX_COMMIT, "primary_sha256": PRIMARY_SHA256,
        "checks": [], "processes": [],
        "physical_hardware_tested": False, "physical_handoff_observed": False,
        "native_linux_probe_tested": False, "guest_cpu_executed": False,
        "whole_board_qualified": False, "icc_sync_verified": False,
        "rendering_tested": False, "gcc_axi_carrier_qualified": False,
    }
    try:
        for handoff in (False, True):
            report["checks"].append(run_case(args, out, handoff=handoff))
        report["processes"] = check_cleanup(out)
        report["checks"].append({"name": CHECKS[2], "passed": True})
        assert tuple(item["name"] for item in report["checks"]) == CHECKS
        report["qemu_elf_after"] = identity(args.qemu, elf=True)
        assert report["qemu_elf_after"] == report["qemu_elf"]
        assert {name: identity(here / name) for name in sources} == sources
        report["source_and_binary_unchanged"] = True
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
