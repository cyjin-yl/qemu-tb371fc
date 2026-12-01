#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the pinned Lenovo driver's RX selectors and G4 DME contract.

The test uses synthetic media, real QTest MMIO/UIC commands and a real paused
migration. It does not execute Android or claim physical PHY calibration.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import time
import traceback

from test_geni_migration import wait_migration
from test_ufs_migration import UFSRig, setup
from test_ufs_sm8250 import HCI, sha

if not __debug__:
    raise SystemExit("Acceptance checks require assertions; do not use -O.")

VENDOR_PIN = "9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1"
RX_CAPABILITIES = {0x008F: 1, 0x0092: 1, 0x009F: 0x91}
ADAPT = 0x15D3


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.qemu, args.out = args.qemu.resolve(), args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    report = {
        "schema_version": 1,
        "scope": __doc__,
        "vendor_commit": VENDOR_PIN,
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "qemu_sha256": sha(args.qemu),
        "test_sha256": sha(__file__),
        "helpers_sha256": {
            name: sha(Path(__file__).with_name(name)) for name in
            ("test_ufs_sm8250.py", "test_ufs_migration.py",
             "test_geni_migration.py")
        },
        "physical_phy_calibration_claimed": False,
        "private_inputs_used": False,
        "original_android_executed": False,
        "checks": [], "uic_commands": [], "migrations": [],
        "passed": False,
    }
    rig = None
    started = time.monotonic()

    def check(name, condition, detail=None):
        row = {"name": name, "passed": bool(condition)}
        if detail is not None:
            row["detail"] = detail
        report["checks"].append(row)
        assert condition, row

    def call(name, command, attribute=0, value=0, selector=0,
             *, code=0, returned=None):
        result, observed = rig.uic(command, attribute, value, selector)
        row = {"name": name, "command": command,
               "attribute": hex(attribute), "selector": selector,
               "input_value": hex(value), "result_code": result,
               "result_value": hex(observed)}
        report["uic_commands"].append(row)
        check(name, result == code and
              (returned is None or observed == returned), row)
        return observed

    def close():
        nonlocal rig
        if rig is not None:
            old, rig = rig, None
            old.close()
            check(old.d.name + "-clean-exit", old.p.returncode == 0,
                  old.p.returncode)

    try:
        source = args.out / "source"
        source.mkdir()
        rig = UFSRig(args.qemu, source, autostart=False)
        setup(rig)
        check("real-gcc-phy-link-and-synthetic-lun-ready",
              rig.monitor("qom-get", {
                  "path": "/machine/ufs", "property": "link-state"
              }) == "active")
        identity = [rig.r(HCI + off) for off in (0x08, 0xE4)]
        call("unprogrammed-local-adaptation-zero", 1, ADAPT, returned=0)
        call("unprogrammed-peer-adaptation-zero", 3, ADAPT, returned=0)

        for attribute, expected in RX_CAPABILITIES.items():
            for selector in (4, 5):
                for command, side in ((1, "local"), (3, "peer")):
                    call(f"{side}-rx{selector - 4}-cap-{attribute:x}",
                         command, attribute, selector=selector,
                         returned=expected)
                for command, side in ((2, "local"), (4, "peer")):
                    call(f"{side}-rx{selector - 4}-cap-{attribute:x}-read-only",
                         command, attribute, expected ^ 1, selector, code=3)
                call(f"cap-{attribute:x}-rx{selector - 4}-unchanged", 3,
                     attribute, selector=selector, returned=expected)

            for selector in (0, 1, 2, 3, 6, 0xFFFF):
                for command, side in ((1, "local"), (3, "peer")):
                    call(f"{side}-cap-{attribute:x}-reject-selector-{selector}",
                         command, attribute, selector=selector, code=5)

        for selector in (0, 1):
            call(f"tx-lcc-lane-{selector}-still-writable", 2, 0x002C, 0,
                 selector)
        for selector in (2, 4, 5):
            call(f"tx-lcc-reject-rx-or-absent-selector-{selector}", 2,
                 0x002C, 0, selector, code=5)
        for selector in (1, 4, 5):
            call(f"pa-adaptation-reject-selector-{selector}", 2, ADAPT,
                 0x91, selector, code=5)
        call("invalid-pa-selector-did-not-program-local", 1, ADAPT, returned=0)
        call("unknown-local-mib-still-rejected", 1, 0xBADC, code=1)
        call("unknown-peer-mib-still-rejected", 3, 0xBADC, code=1)

        # ufshcd_change_power_mode(): configure G4, read peer RX0 capability,
        # program PA_PEERRXHSADAPTINITIAL, then request INITIAL ADAPT and mode.
        for attribute, value in ((0x1583, 4), (0x1580, 2), (0x1584, 1),
                                 (0x1568, 4), (0x1560, 2), (0x1569, 1),
                                 (0x156A, 1)):
            call(f"vendor-g4-setup-{attribute:x}", 2, attribute, value)
        capability = call("vendor-peer-rx0-adaptation-capability", 3, 0x009F,
                          selector=4, returned=0x91)
        call("vendor-program-adaptation-capability", 2, ADAPT, capability)
        call("vendor-select-initial-adapt", 2, 0x15D4, 1)
        call("vendor-g4-fast-mode-command", 2, 0x1571, 0x11)
        call("vendor-g4-fast-mode-retained", 1, 0x1571, returned=0x11)
        call("vendor-adaptation-setting-retained", 1, ADAPT, returned=0x91)
        call("local-program-does-not-alias-peer", 3, ADAPT, returned=0)
        call("program-distinct-peer-adaptation", 4, ADAPT, 0x123400A5)
        call("peer-setting-is-independent", 3, ADAPT, returned=0x123400A5)
        call("peer-program-keeps-local-setting", 1, ADAPT, returned=0x91)

        disk, clock_ns = rig.disk, rig.clock_ns
        stream = args.out / "adaptation.migration"
        rig.monitor("migrate", {"uri": "file:" + str(stream)})
        outgoing = wait_migration(rig)
        check("adaptation-state-save-completed",
              outgoing.get("status") == "completed", outgoing)
        close()
        receiver = args.out / "receiver"
        receiver.mkdir()
        rig = UFSRig(args.qemu, receiver, disk=disk, incoming=True,
                     autostart=False)
        rig.monitor("migrate-incoming", {"uri": "file:" + str(stream)})
        incoming = wait_migration(rig)
        check("adaptation-state-load-completed",
              incoming.get("status") == "completed", incoming)
        # QTest owns an external clock; align it with the preserved deadlines.
        rig.monitor("cont")
        restored_ns = int(rig.command(f"clock_set {clock_ns}")[0], 0)
        rig.monitor("stop")
        rig.clock_ns = restored_ns
        check("receiver-clock-and-controller-identity-restored",
              restored_ns == clock_ns and
              [rig.r(HCI + off) for off in (0x08, 0xE4)] == identity)
        report["migrations"].append({
            "source": outgoing, "receiver": incoming,
            "stream_sha256": sha(stream), "external_qtest_clock_ns": clock_ns
        })
        call("migration-preserves-local-adaptation", 1, ADAPT, returned=0x91)
        call("migration-preserves-distinct-peer-adaptation", 3, ADAPT,
             returned=0x123400A5)
        call("migration-preserves-reference-capability", 3, 0x009F,
             selector=4, returned=0x91)
        call("migration-preserves-g4-mode", 1, 0x1571, returned=0x11)

        call("dme-reset-completes", 0x14)
        call("dme-reset-clears-local-programming", 1, ADAPT, returned=0)
        call("dme-reset-requires-new-peer-link", 3, ADAPT, code=8)
        call("link-restarts-after-dme-reset", 0x16)
        call("dme-reset-clears-peer-programming", 3, ADAPT, returned=0)
        call("program-full-u32-local-adaptation", 2, ADAPT, 0xFFFFFFFF)
        call("full-u32-local-adaptation-is-not-truncated", 1, ADAPT,
             returned=0xFFFFFFFF)
        call("reprogram-peer-before-hce-reset", 4, ADAPT, 0x87654321)

        # The vendor reinitialization path disables and restarts HCE.
        rig.w(HCI + 0x34, 0)
        rig.w(HCI + 0x34, 1)
        rig.w(HCI + 0x24, 0x71FFF)
        call("hce-reset-clears-local-programming", 1, ADAPT, returned=0)
        call("peer-capability-requires-restarted-link", 3, 0x009F,
             selector=4, code=8)
        call("local-reference-capability-survives-reset", 1, 0x009F,
             selector=4, returned=0x91)
        call("link-restarts-after-hce-reset", 0x16)
        call("hce-reset-clears-peer-programming", 3, ADAPT, returned=0)
        call("restarted-peer-reference-capability", 3, 0x009F,
             selector=5, returned=0x91)
        close()
        check("candidate-unchanged", sha(args.qemu) == report["qemu_sha256"])
        report["passed"] = True
    except Exception:
        report["error"] = traceback.format_exc()
    finally:
        if rig is not None:
            rig.close()
        report["elapsed_seconds"] = time.monotonic() - started
        report["recorded_uic_commands"] = len(report["uic_commands"])
        report["completed_utc"] = datetime.now(timezone.utc).isoformat()
        (args.out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps({"passed": report["passed"],
                          "checks": len(report["checks"]),
                          "recorded_uic_commands": report["recorded_uic_commands"],
                          "error": report.get("error")}))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
