#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the bounded mainline-shaped CX/GX, GMU 200 MHz and CXO contract.

This uses the actual QEMU ELF through the existing QTest transport. The CX
parent GPIO and optional CXO carrier are explicit authored inputs. No Linux
driver, GMU firmware, guest CPU, or physical clock is executed or measured.
"""
import argparse
import json
from pathlib import Path
import time
import traceback

from test_gpucc_sm8250 import (
    GpuRig, GCC, MODE, OPMODE, STATUS, CMD, CFG, CX_GMU, GX_GMU,
    RESET_N, LOCK, PCAL, OFF, ROOT, BUSY, digest,
)
from test_gpucc_lucid_mainline import (
    MainlineRig, CHILDREN, DEFAULT_MACHINE, configure_mainline, file_identity,
)

if not __debug__:
    raise SystemExit("Acceptance requires assertions; do not use Python -O.")

BASE_COMMIT = "2af1ff34b7898e4849bcfe3591f5fceff978926a"
PRIMARY_COMMIT = "85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e"
HELPERS = {
    "test_gpucc_sm8250.py":
        "b7b63098088e3de2d32c923a343f1d5e5af9da88dc753744848676e204b1cdf6",
    "test_gpucc_lucid_mainline.py":
        "9136111715f73b19fcc71f49892ef53964291ab6b0078aa56f98eeedea5edf69",
}
PRIMARY_SOURCES = {
    "drivers/clk/qcom/gpucc-sm8250.c":
        "d51151ae5ac359a24e809fe4aea17b1d7fce55f809e813af52afe6f582a305ee",
    "drivers/clk/qcom/gdsc.c":
        "8446bd9f49c4e2f1b49dd614b399e25fe0eec532bb92cc0b5fd039041542dee5",
    "drivers/clk/qcom/clk-rcg2.c":
        "fe59dad0a2b5b15503e86e0ea4939258b1969a9da7643f6bf6230be331f9d596",
    "drivers/clk/qcom/clk-branch.c":
        "a0840dff3927c93b5ece621cd799415d3827428fdb8c67e3ac682561d30efc72",
    "drivers/clk/qcom/clk-branch.h":
        "d1cdd6eda43aaf475916c3e429ed70f83786b63a2cf1037d2639abf159b6519a",
    "drivers/clk/qcom/clk-alpha-pll.c":
        "d6936e6e7b6d316ecadd893eb0647465a36dbfa1f978829fc822b0adf33ae85c",
    "drivers/clk/qcom/clk-alpha-pll.h":
        "573fd082007cacc8008b6a8a11d41441a61d5fb66a98afff8e80d15dc9f285c0",
    "drivers/gpu/drm/msm/adreno/a6xx_gmu.c":
        "31eae281c92bdd6cfcbacfcb396189f4571d6956567e8670ce983ada58fcfa2b",
    "arch/arm64/boot/dts/qcom/sm8250.dtsi":
        "e3d1dedd45c0c84b84ae11e5b46038f148199d2ec218808c676688a95158d3af",
}
CX_PATH, GX_PATH = "/machine/gpu-cx-gdsc", "/machine/gpu-gx-gdsc"
CX_GDSCR, CX_STATUS = 0x106c, 0x1540
GX_GDSCR, GX_STATUS, GX_CLAMP, GX_RESET = 0x100c, 0x1010, 0x1508, 0x1008
CXO, CXO_PARENT = 0x109c, "gpu_cc_cxo_clk_parent"
GDSC_INIT_MASK = 0x00fff006
GDSC_INIT_VALUE = 0x00282000
GDSC_DOWN_COMPLETE = 1 << 15
RCG_CONFIG_MASK = 0x0010371f
RCG_200MHZ = 0x602
AUTHORED_CXO_HZ = 12_000_000
CHECK_NAMES = (
    "mainline_gdsc_init_and_cx_on_leave_gx_off",
    "gmu_200mhz_uses_branch_demand_without_root_force",
    "unknown_cxo_parent_keeps_mainline_halt_condition_unsatisfied",
    "authored_cxo_carrier_obeys_local_gate_and_withdrawal",
)
SCOPE_FALSE = (
    "guest_cpu_executed", "native_kernel_probe_observed",
    "physical_hardware_tested", "analog_clock_behavior_modeled",
    "gmu_firmware_executed", "gpu_execution_observed", "android_boot_passed",
    "clock_parent_closure_qualified", "rpmh_supply_closure_qualified",
)
OWNED_FILES = ("command.json", "qemu.stderr", "qtest.log", "qmp.log")


class StartupRig(MainlineRig):
    """Reuse the owned-process cleanup; add only existing GDSC opt-ins."""

    def __init__(self, args, directory):
        self._closed = False
        self.child = None
        self.expected_exit = 0
        GpuRig.__init__(self, args, directory, reference=True,
                        gdsc_reference=True, lucid_status=True)
        self._record_child()


def gx_snapshot(r):
    return {
        "gdscr": r.read(GX_GDSCR), "cfg_gdscr": r.read(GX_STATUS),
        "clamp": r.read(GX_CLAMP), "reset": r.read(GX_RESET),
        "state_known": r.get("state-known", GX_PATH),
        "power_on": r.get("power-on", GX_PATH),
        "parent_known": r.get("parent-known", GX_PATH),
        "parent_on": r.get("parent-on", GX_PATH),
    }


def expect_gx_off(r, expected):
    observed = gx_snapshot(r)
    assert observed == expected, (observed, expected)
    assert observed["state_known"] is True and observed["power_on"] is False
    assert observed["gdscr"] == GDSC_INIT_VALUE | 1
    assert observed["cfg_gdscr"] == GDSC_DOWN_COMPLETE
    assert observed["clamp"] == 1 and observed["reset"] == 0
    assert r.read(GX_GMU) == OFF
    r.expect_hz("gpu_cc_gx_gmu_clk", 0)
    return observed


def poll_branch(r, offset, enabling):
    """The non-inverted BRANCH_HALT predicate and 200 x 1 us bound.

    The reads are real MMIO. This is a source-derived polling fixture, not
    execution of clk_branch2_check_halt() inside a native Linux guest.
    """
    first = last = None
    for sample in range(1, 201):
        last = r.read(offset)
        if first is None:
            first = last
        if enabling:
            matched = not (last & OFF) or ((last >> 28) & 7) == 2
        else:
            matched = bool(last & OFF)
        if matched:
            return {"matched": True, "samples": sample,
                    "first_word": first, "last_word": last}
        r.step(1000)
    return {"matched": False, "samples": 200,
            "first_word": first, "last_word": last}


def seed_reference_gcc_parent(r):
    """Existing authored GPLL0 seed, through the actual wired GCC provider.

    This is not a claim that the GMU probe programs these six GCC words.
    It reuses the established GPUCC suite's 600/300 MHz reference input.
    """
    for offset, value in ((4, 31), (0x40, 0x4000), (0xc, 0x107),
                          (0, (1 << 20) | RESET_N), (0x52018, 1),
                          (0x52000, (1 << 15) | (1 << 16))):
        r.raw_write(GCC + offset, value)
    r.step(5000)
    r.expect_hz("gcc_gpu_gpll0_clk_src", 600_000_000)
    r.expect_hz("gcc_gpu_gpll0_div_clk_src", 300_000_000)


def mainline_prefix(r):
    """Probe-shaped configure, cold GDSC init, CX enable and GMU rate request."""
    assert r.get("enabled-reference") is True
    assert r.get("lucid-status-reference") is True
    assert r.get("boot-collapsed-reference", CX_PATH) is True
    assert r.get("enabled-reference", GX_PATH) is True
    assert r.get("reference-on", GX_PATH) is False
    r.step(1000)  # Existing reference CX reset feedback, not measured latency.
    assert r.read(CX_GDSCR) == 1 and r.read(CX_STATUS) == 0
    assert r.read(GX_GDSCR) == 1 and r.read(GX_STATUS) == GDSC_DOWN_COMPLETE
    assert r.get("parent-known", CX_PATH) is False
    assert r.get("parent-known", GX_PATH) is False

    # gpu_cc_sm8250_probe: configure PLL1, then wake/sleep fields, then GDSCs.
    configure_mainline(r)
    r.write(CX_GMU, (r.read(CX_GMU) & ~0xff0) | 0xff0)
    assert r.read(CX_GMU) == OFF | 0xff0
    for offset in (CX_GDSCR, GX_GDSCR):
        r.write(offset, (r.read(offset) & ~GDSC_INIT_MASK) | GDSC_INIT_VALUE)
        assert r.read(offset) == GDSC_INIT_VALUE | 1
    initialized = {"cx_gdscr": r.read(CX_GDSCR), "cx_status": r.read(CX_STATUS),
                   "gx_gdscr": r.read(GX_GDSCR), "gx_status": r.read(GX_STATUS)}
    assert initialized["cx_status"] == 0
    assert initialized["gx_status"] == GDSC_DOWN_COMPLETE
    gx = gx_snapshot(r)
    expect_gx_off(r, gx)

    # Explicit isolated digital supply inputs. RPMh is disabled in this
    # fixture; these writes do not replace or certify a connected ARC source.
    r.gpio("parent-known", 0, True, path=CX_PATH)
    r.gpio("parent-on", 0, True, path=CX_PATH)
    assert r.get("parent-known", CX_PATH) is True
    assert r.get("parent-on", CX_PATH) is True
    r.write(CX_GDSCR, r.read(CX_GDSCR) & ~1)
    assert r.get("transition-pending", CX_PATH) is True
    assert r.read(CX_STATUS) == 0
    r.step(1000)  # gdsc_toggle_logic's pre-poll delay; reference deadline is 1 us.
    assert r.read(CX_STATUS) == OFF
    assert r.read(CX_GDSCR) == OFF | GDSC_INIT_VALUE
    assert r.get("state-known", CX_PATH) is True
    assert r.get("power-on", CX_PATH) is True
    assert r.get("transition-pending", CX_PATH) is False
    r.step(1000)  # gdsc_enable's post-power-up delay.
    # The pinned GX power_on callback makes no GDSC MMIO write. Do not clear
    # GX collapse, enable its branch or claim that the C callback executed.
    expect_gx_off(r, gx)

    seed_reference_gcc_parent(r)
    assert r.read(OPMODE) == r.read(STATUS) == 0
    assert not r.read(MODE) & (LOCK | PCAL)
    r.expect_hz("gpu_cc_pll1", 0)

    # A deliberately stale HW-control bit makes the driver's clear observable.
    # This is an authored register precondition, not a captured boot value.
    r.write(CFG, 1 << 20)
    before_cfg = r.read(CFG)
    assert before_cfg == 1 << 20
    r.write(CFG, (before_cfg & ~RCG_CONFIG_MASK) | RCG_200MHZ)
    assert r.read(CFG) == RCG_200MHZ and not r.read(CFG) & (1 << 20)
    command = r.read(CMD) | BUSY
    assert command == OFF | BUSY and not command & ROOT
    r.write(CMD, command)  # regmap_update_bits(CMD_UPDATE), not ROOT_EN.
    samples = 0
    for samples in range(1, 501):
        observed = r.read(CMD)
        assert not observed & ROOT
        if not observed & BUSY:
            break
        r.step(1000)
    else:
        raise AssertionError("mainline RCG update did not complete in 500 polls")
    assert r.get("rcg-active-cfg") == RCG_200MHZ
    assert r.read(CMD) == OFF
    r.expect_hz("gpu_cc_gmu_clk_src", 0)

    r.write(CX_GMU, r.read(CX_GMU) | 1)
    enabled = poll_branch(r, CX_GMU, True)
    assert enabled["matched"] is True
    assert r.read(CX_GMU) == 0xff1 and r.read(CMD) == 0
    r.expect_hz("gpu_cc_gmu_clk_src", 200_000_000)
    r.expect_hz("gpu_cc_cx_gmu_clk", 200_000_000)
    # Prove branch demand, rather than an accidentally forced root, is active.
    r.write(CX_GMU, r.read(CX_GMU) & ~1)
    disabled = poll_branch(r, CX_GMU, False)
    assert disabled["matched"] is True and r.read(CMD) == OFF
    r.expect_hz("gpu_cc_gmu_clk_src", 0)
    r.write(CX_GMU, r.read(CX_GMU) | 1)
    assert poll_branch(r, CX_GMU, True)["matched"] is True
    r.expect_hz("gpu_cc_gmu_clk_src", 200_000_000)
    r.expect_hz("gpu_cc_pll1", 0)
    assert r.read(OPMODE) == r.read(STATUS) == 0
    assert r.read(CMD) == 0 and r.read(CFG) == RCG_200MHZ
    expect_gx_off(r, gx)
    return {"initialized_domains": initialized, "gx_unchanged": gx,
            "cx_status_after_on": r.read(CX_STATUS),
            "cx_control_after_on": r.read(CX_GDSCR),
            "cfg_before": before_cfg, "cfg_after": r.read(CFG),
            "cmd_update_write": command, "update_poll_samples": samples,
            "cmd_running": r.read(CMD), "cx_gmu_enable_poll": enabled,
            "cx_gmu_disable_poll": disabled,
            "gmu_period": r.period("gpu_cc_gmu_clk_src"),
            "pll1_period": r.period("gpu_cc_pll1")}


def unknown_cxo(r, prefix):
    r.expect_hz(CXO_PARENT, 0)
    r.expect_hz("gpu_cc_cxo_clk", 0)
    r.write(CXO, r.read(CXO) | 1)
    result = poll_branch(r, CXO, True)
    assert result == {"matched": False, "samples": 200,
                      "first_word": OFF | 1, "last_word": OFF | 1}
    assert r.read(CXO) == OFF | 1
    r.expect_hz("gpu_cc_cxo_clk", 0)
    r.expect_hz("gpu_cc_cx_gmu_clk", 200_000_000)
    assert r.read(CX_STATUS) == OFF
    expect_gx_off(r, prefix["gx_unchanged"])
    return {"enable_poll": result, "parent_period": r.period(CXO_PARENT),
            "output_period": r.period("gpu_cc_cxo_clk"),
            "cx_gmu_period": r.period("gpu_cc_cx_gmu_clk"),
            "native_linux_error_observed": False}


def authored_cxo(r, prefix):
    r.expect_hz(CXO_PARENT, 0)
    assert r.read(CXO) == OFF
    r.fixture(CXO_PARENT, AUTHORED_CXO_HZ)
    r.expect_hz(CXO_PARENT, AUTHORED_CXO_HZ)
    assert r.read(CXO) == OFF
    r.expect_hz("gpu_cc_cxo_clk", 0)
    r.write(CXO, r.read(CXO) | 1)
    enabled = poll_branch(r, CXO, True)
    assert enabled["matched"] is True and r.read(CXO) == 1
    r.expect_hz("gpu_cc_cxo_clk", AUTHORED_CXO_HZ)
    running_period = r.period("gpu_cc_cxo_clk")
    r.write(CXO, r.read(CXO) & ~1)
    disabled = poll_branch(r, CXO, False)
    assert disabled["matched"] is True and r.read(CXO) == OFF
    r.expect_hz(CXO_PARENT, AUTHORED_CXO_HZ)
    r.expect_hz("gpu_cc_cxo_clk", 0)
    r.write(CXO, r.read(CXO) | 1)
    assert poll_branch(r, CXO, True)["matched"] is True
    r.expect_hz("gpu_cc_cxo_clk", AUTHORED_CXO_HZ)
    r.fixture(CXO_PARENT, 0)
    withdrawn = poll_branch(r, CXO, True)
    assert withdrawn == {"matched": False, "samples": 200,
                         "first_word": OFF | 1, "last_word": OFF | 1}
    r.expect_hz(CXO_PARENT, 0)
    r.expect_hz("gpu_cc_cxo_clk", 0)
    r.expect_hz("gpu_cc_cx_gmu_clk", 200_000_000)
    assert r.read(CX_STATUS) == OFF and r.read(CMD) == 0
    expect_gx_off(r, prefix["gx_unchanged"])
    return {"authored_carrier_hz": AUTHORED_CXO_HZ,
            "parent_physical_identity_known": False,
            "enable_poll": enabled, "disable_poll": disabled,
            "withdrawn_poll": withdrawn, "running_period": running_period,
            "final_parent_period": r.period(CXO_PARENT),
            "final_output_period": r.period("gpu_cc_cxo_clk")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True,
                        help="Actual QEMU ELF for the existing QTest component path")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    qemu = args.qemu.resolve()
    assert qemu.is_file()
    with qemu.open("rb") as stream:
        assert stream.read(4) == b"\x7fELF"
    args.qemu, args.machine = str(qemu), DEFAULT_MACHINE
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    helper_paths = {name: Path(__file__).with_name(name) for name in HELPERS}
    assert {name: digest(path) for name, path in helper_paths.items()} == HELPERS
    assert CHILDREN == []
    script_before = file_identity(__file__)
    start = time.monotonic()
    report = {
        "schema": "tb371fc-gpucc-gmu-startup-v1",
        "suite": "gpucc-mainline-gmu-200-cxo",
        "base_source_commit": BASE_COMMIT,
        "primary_source_commit": PRIMARY_COMMIT,
        "primary_sources_sha256": PRIMARY_SOURCES,
        "primary_sources_downloaded_by_test": False,
        "qemu_elf_before": file_identity(qemu), "qemu_elf_after": None,
        "script_before": script_before, "script_after": None,
        "helper_sha256": HELPERS, "sources_unchanged": False,
        "expected_checks": 4, "expected_owned_children": 2,
        "expected_exit_zero": 2, "expected_exit_one": 0,
        "expected_completed_migrations": 0, "expected_rejected_migrations": 0,
        "migrations": [], "rejected_migrations": [],
        "authored_inputs": {
            "rpmh_profile": "off", "gx_reference_on": False,
            "cx_boot_collapsed_reference": True,
            "cx_parent_known": True, "cx_parent_on": True,
            "cx_parent_input_kind": "isolated QTest GPIO, not an ARC vote",
            "gcc_gpll0_reference_hz": 600_000_000,
            "gcc_gpu_div_reference_hz": 300_000_000,
            "cxo_carrier_positive_hz": AUTHORED_CXO_HZ,
            "cxo_carrier_physical_identity_known": False,
        },
        "scope": "QTest MMIO, existing digital Clock/GDSC state and bounded "
                 "source-derived polling only; no CCF/genpd callback execution",
        "checks": [], "observations": {}, "owned_children": CHILDREN,
        "retained_files": [], "retained_files_unchanged": False, "passed": False,
        **{name: False for name in SCOPE_FALSE},
    }
    try:
        for index, (name, callback) in enumerate((
                ("unknown-cxo", unknown_cxo), ("authored-cxo", authored_cxo))):
            rig = None
            try:
                rig = StartupRig(args, out / f"{index:02d}-{name}")
                prefix = mainline_prefix(rig)
                report["observations"][name] = {"prefix": prefix}
                if index == 0:
                    report["checks"].extend({"name": n, "passed": True}
                                            for n in CHECK_NAMES[:2])
                report["observations"][name]["cxo"] = callback(rig, prefix)
            finally:
                if rig is not None:
                    rig.close()
            report["checks"].append({"name": CHECK_NAMES[2 + index], "passed": True})
    except BaseException as error:
        report["error"] = str(error)
        report["traceback"] = traceback.format_exc()
    try:
        report["qemu_elf_after"] = file_identity(qemu)
        report["script_after"] = file_identity(__file__)
        report["sources_unchanged"] = (
            report["qemu_elf_after"] == report["qemu_elf_before"] and
            report["script_after"] == script_before and
            {name: digest(path) for name, path in helper_paths.items()} == HELPERS)
        for child in CHILDREN:
            for filename in OWNED_FILES:
                path = out / child["directory"] / filename
                report["retained_files"].append({
                    "path": str(path.relative_to(out)), "identity": file_identity(path)})
        report["retained_files_unchanged"] = (
            len(report["retained_files"]) == 8 and
            all(file_identity(out / item["path"]) == item["identity"]
                for item in report["retained_files"]))
        report["passed"] = (
            "error" not in report and
            [item["name"] for item in report["checks"]] == list(CHECK_NAMES) and
            all(item["passed"] is True for item in report["checks"]) and
            len(CHILDREN) == 2 and
            all(c["expected_exit"] == c["actual_exit"] == 0 and
                c["exit_verified"] is True for c in CHILDREN) and
            report["migrations"] == report["rejected_migrations"] == [] and
            all(report[name] is False for name in SCOPE_FALSE) and
            report["sources_unchanged"] and report["retained_files_unchanged"])
    except BaseException as error:
        report["passed"] = False
        report["retention_error"] = str(error)
        report["retention_traceback"] = traceback.format_exc()
    report["duration_seconds"] = round(time.monotonic() - start, 6)
    (out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
