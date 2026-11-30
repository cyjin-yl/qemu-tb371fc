#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Compiled PLL host-reset regression using the existing literal DSI recipe.

Component checks use explicit qtest GPIO injection with the host off. A
separate fixture enables the host and repeats active reset/recovery through
its real PHY_RESET MMIO and board wire. No guest CPU or stock firmware runs.
"""
import argparse
import json
from pathlib import Path
import time
import traceback

from test_dsi_pll_7nm import (
    BANK_FIELDS, BIAS_NS, CARRIERS, DEFAULT_MACHINE, DEVICE, DISPCC, DISPCC_BASE,
    DsiRig, LOCK_NS, OUTPUT0, OUTPUT1, REGISTERS, REQUIRED,
    configure, digest, expect_bank, expect_no_capture, run_bank, start,
    write_json,
)

from test_dispcc_sm8250 import (
    BRANCHES, BUSY, RCG_INDEX, RCG_NS, RCGS, ROOT, rcg_cfg,
)

QUIET_NS = 4 * (BIAS_NS + LOCK_NS)
RATES = (4_500_000_000, 4_200_000_000)


def other_bank(r):
    """Observe raw state and actual Clock objects, not a second PLL model."""
    return {
        "words": [(r.reg(1, o), r.reg(1, o, "written"),
                   r.reg(1, o, "captured")) for o in REGISTERS],
        "state": {n: r.bank(1, n) for n in
                  BANK_FIELDS + ("host-reset-asserted",)},
        "clocks": {n: (r.qom("clk." + n + ".period"), r.clock_period(n))
                   for n in OUTPUT1},
        "dispcc_inputs": {n: r.clock_period(n, DISPCC)
                          for n in CARRIERS if n.startswith("dsi1_")},
    }


def reset_input(r, asserted):
    # This input is deliberately unconnected to a host in this component rig.
    r.command(f"set_irq_in {DEVICE} host-reset 0 {int(asserted)}")
    assert r.bank(0, "host-reset-asserted") is asserted


def canceled(r, *, held):
    assert r.bank(0, "host-reset-asserted") is held
    assert r.bank(0, "reset-asserted") is held
    assert not r.bank(0, "pll-locked")
    assert not r.bank(0, "lock-pending")
    assert not r.bank(0, "digital-ready")
    assert r.read(0, 0x6b0) == 0
    assert r.bank(0, "lock-deadline") == -1
    assert r.bank(0, "lock-qualify-after") == -1
    assert r.bank(0, "captured-xo-period") == 0
    assert all(r.reg(0, o, "captured") == 0 for o in REGISTERS)
    if held:
        assert not r.bank(0, "bias-settled")
        assert r.bank(0, "bias-deadline") == -1
    for name in OUTPUT0:
        r.expect_rate(name, 0)
    for name in CARRIERS:
        if name.startswith("dsi0_"):
            assert r.clock_period(name, DISPCC) == 0


def active_reset_and_fresh_recipe(r, reset=reset_input):
    r.supply()
    for bank, rate in enumerate(RATES):
        assert not r.bank(bank, "host-reset-asserted")
        run_bank(r, bank, rate)
        expect_bank(r, bank, rate)
        assert r.bank(bank, "digital-ready")
    peer = other_bank(r)
    raw = [r.reg(0, o) for o in REGISTERS]

    reset(r, True)
    canceled(r, held=True)
    assert [r.reg(0, o) for o in REGISTERS] == raw
    assert not any(r.reg(0, o, "written") for o in REGISTERS)
    assert not r.bank(0, "config-complete")
    assert other_bank(r) == peer
    r.step(QUIET_NS)
    canceled(r, held=True)

    # Even a complete literal recipe written while held cannot qualify.
    configure(r, 0, RATES[0])
    start(r, 0, wait_bias=False)
    r.step(QUIET_NS)
    canceled(r, held=True)
    assert not any(r.reg(0, o, "written") for o in REGISTERS)

    reset(r, False)
    r.step(QUIET_NS)
    canceled(r, held=False)
    expect_no_capture(r, 0)
    assert not r.bank(0, "config-complete")
    # A new start edge alone must not reuse the retained raw recipe.
    r.write(0, 0x3c, 0)
    r.write(0, 0x3c, 1)
    r.step(QUIET_NS)
    canceled(r, held=False)
    assert not any(r.reg(0, o, "written") for o in REQUIRED)
    assert other_bank(r) == peer

    # This is the positive control: fresh production recipe and original
    # bias/start/lock/digital-reset sequence must still restore carriers.
    run_bank(r, 0, RATES[0])
    expect_bank(r, 0, RATES[0])
    assert r.bank(0, "digital-ready")
    assert other_bank(r) == peer
    return {"both_banks_initially_locked": True,
            "raw_words_retained_but_qualification_revoked": True,
            "held_programming_did_not_qualify": True,
            "release_and_start_edge_did_not_relock": True,
            "fresh_recipe_restored_carriers": True,
            "bank1_state_and_clocks_unchanged": True}


def pending_reset_has_no_late_lock(r):
    peer = other_bank(r)
    configure(r, 0, RATES[0])
    start(r, 0, wait_bias=False)
    deadline = r.bank(0, "lock-deadline")
    assert r.bank(0, "lock-pending") and deadline > r.last_clock
    assert r.bank(0, "captured-xo-period") != 0
    r.step(deadline - r.last_clock - 1)
    assert r.bank(0, "lock-pending") and not r.bank(0, "pll-locked")
    reset_input(r, True)
    canceled(r, held=True)
    r.step(QUIET_NS)
    assert r.last_clock > deadline
    canceled(r, held=True)
    assert other_bank(r) == peer
    reset_input(r, False)
    r.step(QUIET_NS)
    canceled(r, held=False)
    assert other_bank(r) == peer
    return {"reset_one_ns_before_lock_deadline": True,
            "advanced_beyond_canceled_deadline": True,
            "no_late_lock_or_carrier": True,
            "bank1_state_and_clocks_unchanged": True}


def host_mmio_wiring(r):
    # Reuse the existing DISPCC vector: actual XO -> AHB RCG -> AHB branch.
    index = RCG_INDEX["disp_cc_mdss_ahb_clk_src"]
    offset = RCGS[index][0]
    r.raw_write(DISPCC_BASE + offset + 4, rcg_cfg(index))
    r.raw_write(DISPCC_BASE + offset, ROOT | BUSY)
    r.step(RCG_NS)
    assert not r.raw_read(DISPCC_BASE + offset) & BUSY
    branch = next(row[0] for row in BRANCHES if row[1] == "disp_cc_mdss_ahb_clk")
    r.raw_write(DISPCC_BASE + branch, 1)
    for bank in range(2):
        host = f"/machine/dsi-host{bank}"
        assert r.qom("enabled-reference", host) is True
        assert r.clock_period("iface", host) != 0
    r.supply()
    assert r.raw_read(0x0ae94000) == 0x20040000

    def mmio_reset(rig, asserted):
        value = 0x01000001 if asserted else 0
        rig.raw_write(0x0ae9412c, value)
        assert rig.raw_read(0x0ae9412c) == value
        assert rig.raw_read(0x0ae9612c) == 0
        assert rig.bank(0, "host-reset-asserted") is asserted
        assert not rig.bank(1, "host-reset-asserted")

    details = active_reset_and_fresh_recipe(r, reset=mmio_reset)
    return {"host_phy_reset_mmio_to_pll_gpio_verified": True,
            "direct_pll_gpio_injection_used": False,
            "iface_from_actual_dispcc_xo_root": True, **details}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.qemu = str(Path(args.qemu).resolve())
    args.machine = DEFAULT_MACHINE
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    report = {"schema": "tb371fc-dsi-host-reset-v1",
              "scope": "compiled PLL component GPIO and host MMIO board wiring",
              "fixture": "test_dsi_pll_7nm.DsiRig",
              "qemu": args.qemu, "qemu_sha256": digest(Path(args.qemu)),
              "guest_cpu_executed": False, "stock_firmware_executed": False,
              "host_mmio_wiring_verified": False,
              "checks": [], "passed": False}
    rig = None
    try:
        rig = DsiRig(args, out / "component")
        # If host children exist, the fixture must not inject over a live
        # connected host output. The normal machine leaves both hosts off.
        hosts = [p["name"] for p in rig.monitor("qom-list", {"path": "/machine"})
                 if p.get("type") == "child<qcom-sm8250-dsi-host>"]
        report["host_reference_states"] = {
            name: rig.qom("enabled-reference", "/machine/" + name) for name in hosts}
        assert not any(report["host_reference_states"].values())
        for check in (active_reset_and_fresh_recipe, pending_reset_has_no_late_lock):
            details = check(rig)
            report["checks"].append({"name": check.__name__, "passed": True, **details})
        rig.close()
        rig = None
        rig = DsiRig(args, out / "host-mmio", host=True)
        details = host_mmio_wiring(rig)
        report["checks"].append({"name": "host_mmio_wiring", "passed": True, **details})
        report["host_mmio_wiring_verified"] = True
        report["passed"] = len(report["checks"]) == 3
    except BaseException as error:
        report["error"], report["traceback"] = str(error), traceback.format_exc()
    finally:
        if rig is not None:
            rig.close()
    report["duration_seconds"] = round(time.monotonic() - started, 6)
    write_json(out / "result.json", report)
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
