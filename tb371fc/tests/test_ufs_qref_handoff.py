#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the explicit UFS qref firmware handoff and pinned vendor PHY tables.

Synthetic media, real QTest clock/PHY/UIC operations and actual file migrations.
The handoff is a reference boot policy, not a measured silicon reset value.
"""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import time
import traceback

from test_geni_migration import wait_migration
from test_ufs_migration import UFSRig
from test_ufs_sm8250 import GCC, HCI, PHY, ROOT, sha

if not __debug__:
    raise SystemExit("Acceptance checks require assertions; do not use -O.")

TABLE_FILE = ROOT / "tb371fc/docs/ufs-vendor-phy-calibration.json"
PIN = "9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1"
BLOB = "4d4fd5ce5c0c6936aebbe2b0239fa5efd9cf5a17"
QREF, AUX, GDSC = GCC + 0x8c000, GCC + 0x7709c, GCC + 0x77004
READY = PHY + 0xd80
MISSING = 0x94  # QSERDES_COM_SYSCLK_EN_SEL, required in both base tables.


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.qemu, args.out = args.qemu.resolve(), args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    report = {
        "schema_version": 1, "scope": __doc__,
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "qemu_sha256": sha(args.qemu), "test_sha256": sha(__file__),
        "table_sha256": sha(TABLE_FILE),
        "helper_sha256": {name: sha(Path(__file__).with_name(name)) for name in
            ("test_ufs_sm8250.py", "test_ufs_migration.py",
             "test_geni_migration.py")},
        "vendor_commit": PIN, "private_inputs_used": False,
        "physical_reset_value_measured": False,
        "physical_phy_calibration_claimed": False,
        "checks": [], "programming_sequences": [], "migrations": [],
        "rejections": [], "passed": False,
    }
    rig = None
    started = time.monotonic()

    def check(name, condition, detail=None):
        row = {"name": name, "passed": bool(condition)}
        if detail is not None:
            row["detail"] = detail
        report["checks"].append(row)
        assert condition, row

    def start(name, profile, *, disk=None, incoming=False):
        nonlocal rig
        path = args.out / name
        path.mkdir()
        extra_args = (() if profile is None else
                      ("-machine", "ufs-qref-handoff=" +
                       ("on" if profile else "off")))
        rig = UFSRig(args.qemu, path, disk=disk, incoming=incoming,
                     autostart=False, extra_args=extra_args)
        return rig

    def close(expected=0):
        nonlocal rig
        old, rig = rig, None
        old.close()
        check(old.d.name + "-clean-exit", old.p.returncode == expected,
              old.p.returncode)

    def period(name):
        return rig.monitor("qom-get", {
            "path": "/machine/ufs/" + name,
            "property": "qtest-clock-period"})

    def power_and_clocks():
        rig.w(GDSC, 0)
        rig.step(30000)
        check(rig.d.name + "-power-on", bool(rig.r(GDSC) & (1 << 31)))
        # Exactly the host and PHY clocks used by the downstream DT.
        # Deliberately never writes QREF: the test observes the boot policy.
        for offset in (0x77018, 0x77010, 0x770cc, 0x7705c, 0x7709c):
            rig.w(GCC + offset, 1)
        rig.step(30000)
        check(rig.d.name + "-actual-ref-and-aux-running",
              period("ref-clk") > 0 and period("phy-aux-clk") > 0)
        rig.w(HCI + 0x34, 1)
        rig.w(HCI + 0x24, 0x71fff)

    def program(g4=True, rate_b=False, omit=None):
        names = ["phy_cal_table_rate_A" + ("" if g4 else "_no_g4"),
                 "phy_cal_table_2nd_lane" + ("" if g4 else "_no_g4")]
        if rate_b:
            names.append("phy_cal_table_rate_B")
        writes = [row for name in names for row in tables[name]]
        rig.w(PHY + 0xc08, 1)
        actual = []
        for row in writes:
            if row["offset"] != omit:
                rig.w(PHY + row["offset"], row["value"])
                actual.append([row["offset"], row["value"]])
        # phy_calibrate releases SW_RESET; start_serdes sets PHY_START.
        rig.w(PHY + 0xc08, 0)
        rig.w(PHY + 0xc00, 1)
        report["programming_sequences"].append({
            "instance": rig.d.name, "tables": names, "omitted_offset": omit,
            "writes": actual})
        return writes

    def save_stream(name):
        stream = args.out / (name + ".migration")
        rig.monitor("migrate", {"uri": "file:" + str(stream)})
        state = wait_migration(rig)
        check(name + "-real-save-completed", state.get("status") == "completed")
        report["migrations"].append({
            "name": name, "source": state, "stream_sha256": sha(stream)})
        return stream

    def reject(name, profile, stream, disk):
        before = sha(disk)
        start(name, profile, disk=disk, incoming=True)
        command_error = None
        try:
            rig.monitor("migrate-incoming", {"uri": "file:" + str(stream)})
        except (ValueError, OSError, AssertionError) as exc:
            command_error = str(exc)
        code = rig.p.wait(timeout=15)
        log = (rig.d / "qemu.stderr").read_text(errors="replace")
        check(name + "-specific-profile-rejection",
              code == 1 and "ufs-qref-handoff profile mismatch" in log,
              {"exit_code": code, "qmp_error": command_error})
        for _ in range(1024):
            line = rig.m.readline(1024 * 1024)
            if not line:
                break
            message = json.loads(line)
            if "event" in message:
                rig.events.append(message)
        else:
            raise AssertionError("QMP rejection stream did not reach EOF")
        check(name + "-never-resumed",
              not any(x.get("event") == "RESUME" for x in rig.events))
        check(name + "-media-unchanged", sha(disk) == before)
        report["rejections"].append({
            "name": name, "stream_sha256": sha(stream),
            "media_sha256": before, "qmp_drained_to_eof": True,
            "events": rig.events})
        close(expected=1)

    try:
        calibration = json.loads(TABLE_FILE.read_text())
        tables = calibration["tables"]
        check("fixed-primary-source-and-five-table-counts",
              calibration["source"]["commit"] == PIN and
              calibration["source"]["blob_sha1"] == BLOB and
              {name: len(rows) for name, rows in tables.items()} == {
                  "phy_cal_table_rate_A": 76,
                  "phy_cal_table_rate_A_no_g4": 78,
                  "phy_cal_table_2nd_lane": 45,
                  "phy_cal_table_2nd_lane_no_g4": 41,
                  "phy_cal_table_rate_B": 1})
        check("pinned-table-accesses-are-aligned-byte-fields",
              all(0 <= row["offset"] < 0xe00 and row["offset"] % 4 == 0
                  and 0 <= row["value"] <= 0xff
                  for rows in tables.values() for row in rows))

        start("default", None)
        rig.step(30000)
        check("default-qref-off", rig.r(QREF) == 0x80000000 and
              period("qref-clk") == 0)
        power_and_clocks()
        program()
        rig.step(100000)
        check("complete-vendor-calibration-needs-no-external-qref",
              rig.r(READY) == 1)
        rig.w(QREF, 1)
        check("software-qref-enable-preserves-internal-pcs-ready",
              rig.r(READY) == 1)
        rig.step(50000)
        check("explicit-software-qref-runs-with-existing-internal-phy",
              period("qref-clk") > 0 and rig.r(READY) == 1)
        rig.w(QREF, 0)
        rig.step(30000)
        check("default-profile-gate-close-preserves-internal-phy",
              period("qref-clk") == 0 and rig.r(READY) == 1)
        off_disk = rig.disk
        off_stream = save_stream("off-profile")
        close()

        start("handoff", True)
        rig.step(30000)
        check("handoff-enables-only-qref-gate",
              rig.r(QREF) == 1 and period("qref-clk") > 0 and
              rig.r(GDSC) == 1 and period("phy-aux-clk") == 0 and
              rig.monitor("qom-get", {
                  "path": "/machine/ufs", "property": "link-state"}) == "down")
        power_and_clocks()
        writes = program(omit=MISSING)
        rig.step(100000)
        check("handoff-does-not-bypass-calibration-coverage",
              rig.r(READY) == 0)
        missing = [x for x in writes if x["offset"] == MISSING]
        check("one-independent-required-address-omitted", len(missing) == 1)
        rig.w(PHY + MISSING, missing[0]["value"])
        check("last-calibration-write-is-not-instant-ready", rig.r(READY) == 0)
        rig.step(9999)
        check("pcs-timer-not-complete-before-deadline", rig.r(READY) == 0)
        rig.step(1)
        check("pcs-ready-on-finite-digital-deadline", rig.r(READY) == 1)
        for offset in (0x7701c, 0x77020, 0x770b8):
            rig.w(GCC + offset, 1)
        rig.step(30000)
        check("vendor-phy-allows-real-uic-link-startup",
              rig.uic(0x16)[0] == 0 and rig.r(HCI + 0x30) & 1)
        rig.w(AUX, 0)
        rig.step(30000)
        check("handoff-does-not-bypass-aux-clock-loss",
              period("phy-aux-clk") == 0 and
              rig.monitor("qom-get", {
                  "path": "/machine/ufs", "property": "link-state"}) == "down")
        rig.w(AUX, 1)
        rig.step(50000)
        check("aux-clock-restoration-restarts-phy", rig.r(READY) == 1)
        rig.w(PHY + 0xc08, 1)
        check("software-phy-reset-clears-ready", rig.r(READY) == 0)
        rig.w(PHY + 0xc08, 0)
        rig.step(50000)
        check("software-phy-reset-release-restarts-phy", rig.r(READY) == 1)
        rig.w(QREF, 0)
        rig.step(30000)
        check("handoff-remains-software-gateable-without-dropping-pcs",
              rig.r(QREF) == 0x80000000 and period("qref-clk") == 0 and
              rig.r(READY) == 1)
        on_disk, saved_clock = rig.disk, rig.clock_ns
        on_stream = save_stream("handoff-software-gated")
        close()

        start("receiver", True, disk=on_disk, incoming=True)
        rig.monitor("migrate-incoming", {"uri": "file:" + str(on_stream)})
        state = wait_migration(rig)
        check("same-profile-real-load-completed", state.get("status") == "completed")
        rig.monitor("cont")
        rig.clock_ns = int(rig.command(f"clock_set {saved_clock}")[0], 0)
        rig.monitor("stop")
        check("load-preserves-software-off-and-independent-pcs-readiness",
              rig.r(QREF) == 0x80000000 and period("qref-clk") == 0 and
              rig.r(READY) == 1)
        rig.w(QREF, 1)
        rig.step(50000)
        check("migrated-calibration-remains-usable", rig.r(READY) == 1)
        rig.w(QREF, 0)
        rig.step(30000)
        rig.monitor("system_reset")
        rig.step(30000)
        check("system-reset-restores-explicit-handoff",
              rig.r(QREF) == 1 and period("qref-clk") > 0 and
              rig.r(GDSC) == 1 and period("phy-aux-clk") == 0)
        power_and_clocks()
        rig.w(PHY + 0xc04, 1)
        rig.w(PHY + 0xc08, 0)
        rig.w(PHY + 0xc00, 1)
        rig.step(50000)
        check("system-reset-clears-old-calibration", rig.r(READY) == 0)
        writes = program(g4=False, rate_b=True)
        check("non-g4-rate-b-sequence-has-120-writes-119-addresses",
              len(writes) == 120 and len({x["offset"] for x in writes}) == 119)
        rig.step(50000)
        check("all-five-pinned-vendor-tables-supported", rig.r(READY) == 1)
        check("rate-b-override-retained", rig.r(PHY + 0x10c) == 6)
        close()

        reject("reject-on-to-off", False, on_stream, on_disk)
        reject("reject-off-to-on", True, off_stream, off_disk)
        check("candidate-unchanged", sha(args.qemu) == report["qemu_sha256"])
        report["passed"] = True
    except Exception:
        report["error"] = traceback.format_exc()
    finally:
        if rig is not None:
            rig.close()
        report["elapsed_seconds"] = round(time.monotonic() - started, 3)
        report["passed_checks"] = sum(row["passed"] for row in report["checks"])
        report["total_checks"] = len(report["checks"])
        report["completed_utc"] = datetime.now(timezone.utc).isoformat()
        (args.out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps({key: report.get(key) for key in
            ("passed", "passed_checks", "total_checks", "error")}))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
