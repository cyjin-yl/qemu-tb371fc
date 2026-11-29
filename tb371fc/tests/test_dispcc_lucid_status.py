#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Lucid STATUS through real QEMU MMIO and unmodified migration streams.

The Linux v6.12.114 prepare sequence uses STATUS.PCAL_DONE; the fixed vendor
sequence uses MODE.PCAL_DONE. Both observe one timed calibration state. The
new immutable register capability must never be inferred from prior MMIO.
"""
import argparse
import json
from pathlib import Path
import re
import struct
import subprocess
import time
import traceback
from types import SimpleNamespace

from test_dispcc_sm8250 import (
    CC, TYPE, DEVICE, DEFAULT_MACHINE, LOCK, PCAL, RESET_N, OUTCTRL,
    LOCK_NS, XO, RAM, VMSTATE_BYTES, DispRig, configure_pll, output_on,
    receive_source, file_channels, digest, write_json, pll_rate,
    dispcc_payload, mdss_payload, unique_section, wait_migration,
    PERIOD_UNIT,
)

if not __debug__:
    raise SystemExit("Acceptance requires assertions; do not use Python -O")

STATUS = (0x30, 0x1030)
CAPABILITY = TYPE + "/lucid-status-v1"
MAINLINE = 0x329a699c


class StatusRig(DispRig):
    def __init__(self, qemu, directory, *, status=False, enabled=True,
                 incoming=False, rpmh=False):
        self.expected_exit = 0
        self.closed = False
        self.status_capability = status
        super().__init__(SimpleNamespace(qemu=qemu, machine=DEFAULT_MACHINE),
                         directory, reference=True if enabled else None,
                         incoming=incoming, rpmh=rpmh,
                         extra_globals=([TYPE + ".lucid-status-reference=on"]
                                        if status else ()))

    def close(self):
        if self.closed:
            return
        self.closed = True
        result = {"pid": getattr(getattr(self, "process", None), "pid", None),
                  "expected_exit": self.expected_exit, "quit_requested": False,
                  "terminate_sent": False, "kill_sent": False,
                  "reaped": False, "errors": []}
        process = getattr(self, "process", None)
        if process is not None:
            if process.poll() is None:
                result["quit_requested"] = True
                try:
                    self.monitor("quit")
                except (EOFError, OSError):
                    pass
                except Exception as error:
                    result["errors"].append(str(error))
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    result["terminate_sent"] = True
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        result["kill_sent"] = True
                        process.kill()
                        process.wait(timeout=5)
            result["exit_code"] = process.wait(timeout=0)
            result["reaped"] = True
        super().close()
        write_json(self.directory / "cleanup.json", result)


def configure(r, p, mainline=True):
    configure_pll(r, p)
    if mainline:
        r.write(p * 0x1000 + 0x20, MAINLINE)


def standby(r, p):
    base = p * 0x1000
    r.write(base, r.read(base) & ~OUTCTRL)
    r.write(base + 0xc, r.read(base + 0xc) & ~7)
    r.write(base + 0x38, 0)


def prepare_sequence(r):
    assert r.qom("pll-status-register-count") == 2
    assert r.qom("pll-status-mapped-bytes") == 8
    assert (r.qom("register-count"), r.qom("window-count"),
            r.qom("mapped-bytes")) == (130, 39, 520)
    for p, address in enumerate(STATUS):
        base = p * 0x1000
        configure(r, p)
        assert r.read(address) == 0
        # __alpha_pll_trion_prepare / clk_trion_pll_enable: cold STATUS,
        # OPMODE=RUN, wait for MODE.LOCK, enable output, then STANDBY.
        r.write(base + 0x38, 1)
        r.step(LOCK_NS - 1)
        assert r.read(address) == 0 and not r.read(base) & LOCK
        r.step(1)
        assert r.read(address) == PCAL
        assert r.read(base) & (LOCK | PCAL) == LOCK | PCAL
        output_on(r, p)
        r.expect_hz(f"disp_cc_pll{p}", pll_rate(p))
        standby(r, p)
        assert r.read(address) == PCAL and not r.read(base) & LOCK
        assert r.read(base) & PCAL
        r.expect_hz(f"disp_cc_pll{p}", 0)
        before = r.pure_snapshot()
        assert r.read(address) == PCAL  # warm prepare returns without an on/off
        assert r.pure_snapshot() == before
        r.write(base, r.read(base) & ~RESET_N)
        assert r.read(address) == 0 and not r.read(base) & PCAL
    r.reset_device()
    assert [r.read(x) for x in STATUS] == [0, 0]
    assert "Invalid read at addr 0xAF00030" not in r.log_path.read_text()


def readonly_and_access_shape(r):
    for p in range(2):
        configure(r, p, mainline=False)
        r.write(p * 0x1000 + 0x38, 1)
    r.step(LOCK_NS)
    for p, address in enumerate(STATUS):
        standby(r, p)
        assert r.read(address) == PCAL
        for width in ("b", "w", "l", "q"):
            before, log = r.pure_snapshot(), r.log_path.read_text()
            r.write_absolute(CC + address, PCAL, width)
            fresh = r.log_path.read_text()[len(log):]
            assert "read-only PLL status write" in fresh
            assert r.pure_snapshot() == before and r.read(address) == PCAL
        for width in ("b", "w", "q"):
            before, log = r.pure_snapshot(), r.log_path.read_text()
            r.read_absolute(CC + address, width)
            assert "unsupported PLL status read" in r.log_path.read_text()[len(log):]
            assert r.pure_snapshot() == before
        log = r.log_path.read_text()
        r.read_absolute(CC + address + 1, "b")
        assert "unsupported PLL status read" in r.log_path.read_text()[len(log):]
        assert r.read(address) == PCAL
        # A zero write cannot erase hardware-derived calibration either.
        log = r.log_path.read_text()
        r.write(address, 0)
        assert "read-only PLL status write" in r.log_path.read_text()[len(log):]
        assert r.read(address) == PCAL


def clocks_and_invalid_recipe(r):
    # bi_tcxo has a real producer. Do not override a connected Clock with QOM.
    assert r.has_rpmh and r.period("bi_tcxo") == 0
    r.run_one("xo.lvl", 1)
    assert r.period("bi_tcxo") == PERIOD_UNIT // XO
    configure(r, 0)
    r.write(0x20, 0x329a699d)  # One bit outside either sourced recipe.
    r.write(0x38, 1)
    r.step(50_000)
    assert r.read(STATUS[0]) == 0 and not r.pll(0, "locked")
    r.reset_device()
    assert r.period("bi_tcxo") == 0
    configure(r, 0)
    r.write(0x38, 1)
    r.step(50_000)
    assert r.read(STATUS[0]) == 0 and not r.pll(0, "lock-pending")
    r.run_one("xo.lvl", 1)
    r.write(0x38, 0)
    r.write(0x38, 1)
    assert r.pll(0, "lock-pending")
    r.step(1000)
    r.run_one("xo.lvl", 0)
    assert r.period("bi_tcxo") == 0
    r.step(50_000)
    assert r.read(STATUS[0]) == 0 and not r.pll(0, "lock-pending")
    r.run_one("xo.lvl", 1)
    assert r.period("bi_tcxo") == PERIOD_UNIT // XO
    remaining = r.pll(0, "lock-deadline") - r.last_clock
    assert 0 < remaining <= LOCK_NS
    r.step(remaining - 1)
    assert not r.pll(0, "calibrated") and r.read(STATUS[0]) == 0
    mmio = r.device_mmio_operations
    r.step(1)
    assert r.pll(0, "calibrated") and r.pll(0, "locked")
    assert r.device_mmio_operations == mmio
    assert r.read(STATUS[0]) == PCAL
    r.reset_device()
    assert r.read(STATUS[0]) == 0
    r.run_one("xo.lvl", 1)
    configure(r, 0)
    r.write(0x38, 1)
    r.step(1000)
    standby(r, 0)
    r.step(50_000)
    assert r.read(STATUS[0]) == 0 and not r.pll(0, "lock-pending")


def sparse_views(r):
    tree = r.monitor("human-monitor-command", {"command-line": "info mtree -f"})
    write_json(r.directory / "status-inventory.json", {"mtree": tree})
    ranges = {(int(a, 16), int(b, 16), name) for a, b, name in re.findall(
        r"([0-9a-fA-F]+)-([0-9a-fA-F]+) .*: ([^\s]+)", tree)
        if name.startswith(TYPE + ".status")}
    assert ranges == {(CC+x, CC+x+3, TYPE+f".status{p}")
                      for p, x in enumerate(STATUS)}
    for x in (0x34, 0x1034):
        log = r.log_path.read_text()
        r.read(x)
        assert f"Invalid read at addr 0x{CC+x:X}" in r.log_path.read_text()[len(log):]


def prepare_state(r, kind):
    r.set_clock(100_000)
    if kind in ("default", "cold"):
        return
    for p in range(2):
        configure(r, p, mainline=kind != "vendor")
    if kind == "standby":
        return
    for p in range(2):
        r.write(p * 0x1000 + 0x38, 1)
    r.step(1000 if kind == "pending" else LOCK_NS)
    if kind in ("vendor", "calibrated"):
        for p in range(2):
            output_on(r, p)
        if kind == "calibrated":
            for p in range(2):
                standby(r, p)


def save_actual(r, path):
    """Verify the original 1676 parent bytes plus an empty capability marker."""
    witness = 0x5043414c
    r.raw_write(RAM, witness)
    r.monitor("stop")
    snapshot, mdss = r.pure_snapshot(), r.mdss_snapshot()
    r.monitor("migrate", file_channels(path))
    sent = wait_migration(r)
    assert sent["status"] == "completed"
    assert r.pure_snapshot() == snapshot and r.mdss_snapshot() == mdss
    parent = dispcc_payload(snapshot)
    assert len(parent) == VMSTATE_BYTES == 1676
    marker = (b"\x05" + bytes([len(CAPABILITY)]) + CAPABILITY.encode() +
              struct.pack(">I", 1)) if r.status_capability else b""
    data = path.read_bytes()
    for name, expected in ((TYPE, parent + marker),
                           ("qcom-mdss-gdsc", mdss_payload(mdss))):
        section = unique_section(data, name, 1, len(expected))
        offset = section["payload_offset"]
        assert data[offset:offset + len(expected)] == expected
    saved = {"sha256": digest(path), "source_virtual_ns": r.last_clock,
             "snapshot": snapshot, "mdss": mdss, "ram_witness": witness,
             "parent_payload_bytes": len(parent), "capability_bytes": len(marker),
             "stream_modified": False, "query_migrate": sent}
    write_json(r.directory / "saved-state.json", saved)
    return saved


def migration(args, out, name, *, source_old=False, target_old=False,
              source_cap=False, target_cap=False, state="vendor", reject=False):
    path = out / (name + ".migration")
    source = StatusRig(args.legacy_qemu if source_old else args.qemu,
                       out / (name + "-source"), status=source_cap,
                       enabled=state != "default")
    try:
        prepare_state(source, state)
        saved = save_actual(source, path)
        assert (CAPABILITY.encode() in path.read_bytes()) == source_cap
    finally:
        source.close()
    target = StatusRig(args.legacy_qemu if target_old else args.qemu,
                       out / (name + "-target"), status=target_cap,
                       enabled=state != "default", incoming=True)
    try:
        if reject:
            target.expected_exit = 1
            try:
                target.monitor("migrate-incoming", file_channels(path))
            except (AssertionError, EOFError, OSError, RuntimeError):
                pass
            assert target.process.wait(timeout=20) == 1
            log = target.log_path.read_text()
            specific = (f"VM subsection '{CAPABILITY}' in '{TYPE}' does not exist"
                        if target_old else "invalid migrated Lucid STATUS capability")
            assert "load of migration failed" in log and specific in log, log
            result = {"refused": True, "diagnostic": specific, "exit_code": 1}
        else:
            observed = receive_source(target, path, saved)
            result = {"completed": True,
                       "first_observation_before_mmio": not observed["device_mmio_since_incoming"]}
            # receive_source proves the target is stopped. Resume only after
            # that pure observation; then prove timers finish before MMIO.
            target.monitor("cont")
            assert target.monitor("query-status")["running"]
            result["continued_after_restore"] = True
            if state == "pending":
                target.step(LOCK_NS - 1000 - 1)
                assert not any(target.pll(p, "calibrated") or
                               target.pll(p, "locked") for p in range(2))
                assert all(target.read(x) == 0 for x in STATUS)
                mmio = target.device_mmio_operations
                target.step(1)
                assert all(target.pll(p, "calibrated") and
                           target.pll(p, "locked") for p in range(2))
                assert target.device_mmio_operations == mmio
                assert all(target.read(x) == PCAL for x in STATUS)
                result["deadline_completed_before_mmio"] = True
            elif target_cap:
                expected = PCAL if state == "calibrated" else 0
                assert all(target.pll(p, "calibrated") == bool(expected)
                           for p in range(2))
                assert all(target.read(x) == expected for x in STATUS)
                if state == "standby":
                    for p in range(2):
                        target.write(p * 0x1000 + 0x38, 1)
                    mmio = target.device_mmio_operations
                    target.step(LOCK_NS)
                    assert all(target.pll(p, "calibrated") and
                               target.pll(p, "locked") for p in range(2))
                    assert target.device_mmio_operations == mmio
                    assert all(target.read(x) == PCAL for x in STATUS)
                    result["deadline_completed_before_mmio"] = True
            if state == "vendor":
                for p in range(2):
                    target.expect_hz(f"disp_cc_pll{p}", pll_rate(p))
        assert digest(path) == saved["sha256"]
        return {**result, "stream_sha256": saved["sha256"], "stream_modified": False,
                "state": state, "source_old": source_old, "target_old": target_old,
                "source_capability": source_cap, "target_capability": target_cap}
    finally:
        target.close()


def old_gap(args, out):
    r = StatusRig(args.legacy_qemu, out / "old-status-gap")
    try:
        for address in STATUS:
            log = r.log_path.read_text()
            r.read(address)
            assert f"Invalid read at addr 0x{CC+address:X}" in r.log_path.read_text()[len(log):]
    finally:
        r.close()


def off_profile(args, out):
    for enabled in (False, True):
        r = StatusRig(args.qemu, out / f"off-{int(enabled)}", enabled=enabled)
        try:
            assert not r.qom("lucid-status-reference")
            assert r.qom("pll-status-register-count") == 0
            assert r.qom("pll-status-mapped-bytes") == 0
            for address in STATUS:
                log = r.log_path.read_text()
                r.read(address)
                assert f"Invalid read at addr 0x{CC+address:X}" in r.log_path.read_text()[len(log):]
            if enabled:
                configure(r, 0)
                r.write(0x38, 1)
                r.step(50_000)
                assert not r.pll(0, "locked") and not r.pll(0, "calibrated")
        finally:
            r.close()


def invalid_profile(args, out):
    directory = out / "status-without-dispcc"
    directory.mkdir()
    command = [args.qemu, "-machine", DEFAULT_MACHINE, "-accel", "qtest",
               "-m", "128M", "-smp", "8", "-display", "none", "-serial", "null",
               "-monitor", "none", "-S", "-global", TYPE + ".lucid-status-reference=on"]
    write_json(directory / "command.json", command)
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    forced = killed = False
    try:
        stdout, stderr = process.communicate(timeout=20)
    except subprocess.TimeoutExpired:
        forced = True
        process.terminate()
        try:
            stdout, stderr = process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            killed = True
            process.kill()
            stdout, stderr = process.communicate(timeout=5)
    (directory / "qemu.stdout").write_bytes(stdout)
    (directory / "qemu.stderr").write_bytes(stderr)
    write_json(directory / "cleanup.json", {"pid": process.pid, "expected_exit": 1,
        "exit_code": process.returncode, "reaped": True, "quit_requested": False,
        "terminate_sent": forced, "kill_sent": killed, "errors": []})
    assert not forced and process.returncode == 1
    assert (TYPE + ": lucid-status-reference requires enabled-reference=on").encode() in stderr


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--qemu", required=True)
    p.add_argument("--legacy-qemu",
                   help="genuine frozen B09 for nine additional compatibility checks")
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    report = {"schema": "tb371fc-lucid-status-v1", "passed": False,
              "qemu_sha256": digest(args.qemu),
              "legacy_qemu_sha256": digest(args.legacy_qemu) if args.legacy_qemu else None,
              "checks": [], "migrations": [], "guest_os_booted": False,
              "physical_tablet_tested": False, "started": time.time()}
    try:
        for fun in (prepare_sequence, readonly_and_access_shape, clocks_and_invalid_recipe, sparse_views):
            r = StatusRig(args.qemu, out / fun.__name__, status=True,
                          rpmh=fun is clocks_and_invalid_recipe)
            try:
                fun(r)
                report["checks"].append({"name": fun.__name__, "passed": True})
            finally:
                r.close()
        off_profile(args, out)
        report["checks"].append({"name": "off_profile", "passed": True})
        invalid_profile(args, out)
        report["checks"].append({"name": "status_requires_enabled_dispcc", "passed": True})
        cases = []
        for state in ("standby", "pending", "calibrated"):
            cases.append(("new_new_" + state, dict(source_cap=True, target_cap=True, state=state)))
        cases += [
            ("on_off_cold", dict(source_cap=True, state="cold", reject=True)),
            ("off_on_vendor", dict(target_cap=True, reject=True)),
        ]
        if args.legacy_qemu:
            for state in ("default", "vendor"):
                cases += [("new_old_" + state, dict(target_old=True, state=state)),
                          ("old_new_" + state, dict(source_old=True, state=state))]
            cases += [
                ("old_on_vendor", dict(source_old=True, target_cap=True, reject=True)),
                ("on_old_vendor_before_status_read", dict(source_cap=True, target_old=True, reject=True)),
                ("on_old_standby", dict(source_cap=True, target_old=True, state="standby", reject=True)),
                ("on_old_pending", dict(source_cap=True, target_old=True, state="pending", reject=True)),
            ]
        for name, options in cases:
            result = migration(args, out, name, **options)
            report["migrations"].append({"name": name, **result})
            report["checks"].append({"name": name, "passed": True})
        if args.legacy_qemu:
            old_gap(args, out)
            report["checks"].append({"name": "genuine_b09_status_gap", "passed": True})
        report["processes"] = [json.loads(f.read_text()) for f in sorted(out.glob("*/cleanup.json"))]
        assert all(x["reaped"] and x["exit_code"] == x["expected_exit"] and
                   not x["terminate_sent"] and not x["kill_sent"] and not x["errors"]
                   for x in report["processes"]), report["processes"]
        report["checks"].append({"name": "owned_children_reaped", "passed": True})
        assert len(report["checks"]) == (21 if args.legacy_qemu else 12)
        assert digest(args.qemu) == report["qemu_sha256"]
        if args.legacy_qemu:
            assert digest(args.legacy_qemu) == report["legacy_qemu_sha256"]
        report["passed"] = True
    except BaseException:
        report["error"] = traceback.format_exc()
    finally:
        report["finished"] = time.time()
        write_json(out / "result.json", report)
        print(json.dumps({"passed": report["passed"], "checks": len(report["checks"]),
                          "error": report.get("error"), "out": str(out)}))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
