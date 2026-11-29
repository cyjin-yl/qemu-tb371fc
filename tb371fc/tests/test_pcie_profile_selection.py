#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Real paused checkpoints for off, RC0 and two-empty-port board selections."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import time
import traceback

from test_geni_migration import wait_migration
from test_ufs_migration import section_body
from test_ufs_sm8250 import Rig, connect, sha

if not __debug__:
    raise SystemExit("Acceptance requires assertions; do not use -O.")

PROFILE = {0: "", 1: ",pcie-reference=on", 2: ",pcie-empty-reference=on"}
MACHINE = "tb371fc,ufs-enabled=off,gcc-boot-configured=off"
GUARD = "tb371fc/pcie-reference-config"


def omit_zero_profile_section(raw, name):
    """Remove one exact v1 uint32-zero section from a real paused stream.

    This is same-version missing-section fault injection. It does not turn the
    stream into an old-QEMU fixture or establish whole-machine compatibility.
    The rest of the stream, including its informational VMDESC, stays intact.
    """
    encoded = name.encode()
    assert 0 < len(encoded) <= 255
    body = section_body(raw, name)
    start = body - (14 + len(encoded))
    end = body + 4 + 5
    assert start >= 0 and end <= len(raw)
    assert raw[start] == 4  # QEMU_VM_SECTION_FULL
    section_id = struct.unpack_from(">I", raw, start + 1)[0]
    expected_header = (bytes([4]) + struct.pack(">I", section_id) +
                       bytes([len(encoded)]) + encoded + struct.pack(">II", 0, 1))
    assert raw[start:body] == expected_header
    assert struct.unpack_from(">I", raw, body)[0] == 0
    assert raw[body + 4:end] == bytes([0x7e]) + struct.pack(">I", section_id)
    removed = raw[start:end]
    changed = raw[:start] + raw[end:]
    assert changed[:start] == raw[:start] and changed[start:] == raw[end:]
    try:
        section_body(changed, name)
    except AssertionError as exc:
        assert exc.args == ((name, []),), exc
    else:
        raise AssertionError("target board section remains after fault injection")
    return changed, {"kind": "same-version-missing-section-fault-injection",
                     "section": name, "section_id": section_id,
                     "instance_id": 0, "version_id": 1, "wire_profile": 0,
                     "start_offset": start, "end_offset": end,
                     "body_offset": body, "removed_bytes": len(removed),
                     "removed_sha256": hashlib.sha256(removed).hexdigest(),
                     "original_sha256": hashlib.sha256(raw).hexdigest(),
                     "mutated_sha256": hashlib.sha256(changed).hexdigest(),
                     "original_bytes": len(raw), "mutated_bytes": len(changed),
                     "other_bytes_unchanged": True, "board_section_absent": True,
                     "full07_compatibility_claimed": False}


class SelectionRig(Rig):
    def __init__(self, qemu, directory, profile, incoming=False):
        self.d, self.irq, self.events, self.connections = directory, {}, [], []
        self.log = (directory / "qemu.stderr").open("wb")
        self.cmd = [str(qemu), "-M", MACHINE + PROFILE[profile], "-accel", "qtest", "-m", "128M",
                    "-display", "none", "-serial", "null", "-monitor", "none", "-S",
                    "-qtest", f"unix:{directory}/qtest,server=on,wait=off", "-qtest-log", "/dev/null",
                    "-qmp", f"unix:{directory}/qmp,server=on,wait=off",
                    # Match the independent GCC policy so only the board
                    # selection guard can satisfy the rejection assertion.
                    "-global", "qcom-sm8250-gcc.parentless-gate-reference=on"]
        if incoming:
            self.cmd += ["-incoming", "defer"]
        self.p = subprocess.Popen(self.cmd, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=self.log)
        try:
            q = connect(directory / "qtest", self.p)
            self.connections.append(q)
            self.q = q.makefile("rwb", buffering=0)
            m = connect(directory / "qmp", self.p)
            self.connections.append(m)
            self.m = m.makefile("rwb", buffering=0)
            assert "QMP" in json.loads(self.m.readline())
            self.monitor("qmp_capabilities")
            assert not self.monitor("query-status")["running"]
        except BaseException:
            self.close()
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--qemu-sha256", required=True)
    parser.add_argument("--legacy-qemu", type=Path)
    parser.add_argument("--legacy-qemu-sha256")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.qemu, args.out = args.qemu.resolve(), args.out.resolve()
    assert sha(args.qemu) == args.qemu_sha256
    assert bool(args.legacy_qemu) == bool(args.legacy_qemu_sha256)
    if args.legacy_qemu:
        args.legacy_qemu = args.legacy_qemu.resolve()
        assert sha(args.legacy_qemu) == args.legacy_qemu_sha256
    args.out.mkdir(parents=True, exist_ok=False)
    assert len(str(args.out / "p99/qtest").encode()) < 108
    report = {"kind": "pcie-board-profile-selection", "schema_version": 2, "passed": False,
              "started_utc": datetime.now(timezone.utc).isoformat(),
              "qemu_sha256": args.qemu_sha256, "test_sha256": sha(__file__),
              "checks": [], "processes": [], "streams": {},
              "missing_board_section_gcc_guard_verified": False,
              "legacy_whole_machine_compatibility_verified": False,
              "guest_cpu_executed": False, "private_luns_opened": False,
              "limits": ["Cold paused device-selection checkpoints, not active PCIe traffic.",
                         "One 128 MiB QTest process at a time; no media attached.",
                         "A current same-version stream with only the board section removed tests missing-section guards.",
                         "This fault injection does not establish old whole-machine migration compatibility.",
                         "An optional pinned legacy binary is a separate whole-machine compatibility test."]}
    report["legacy_qemu_sha256"] = args.legacy_qemu_sha256
    live = None

    def save():
        (args.out / "result.json").write_text(json.dumps(report, indent=2) + "\n")

    def check(name, detail=None):
        report["checks"].append({"name": name, "passed": True, "detail": detail})
        save()

    def start(profile, incoming=False, binary=None):
        nonlocal live
        assert live is None
        for comm in Path("/proc").glob("[0-9]*/comm"):
            try:
                assert not comm.read_text().strip().startswith("qemu-system"), comm
            except FileNotFoundError:
                pass
        directory = args.out / ("p" + str(len(report["processes"])))
        directory.mkdir()
        live = SelectionRig(binary or args.qemu, directory, profile, incoming)
        report["processes"].append({"profile": profile, "incoming": incoming,
                                    "pid": live.p.pid, "command": live.cmd,
                                    "qmp_connected_before_load": True})
        save()
        return live

    def close(expected=0):
        nonlocal live
        if live is not None:
            live.close()
            report["processes"][-1].update(exit_code=live.p.returncode,
                reaped=live.p.poll() is not None, stderr_sha256=sha(live.d / "qemu.stderr"))
            assert live.p.returncode == expected, report["processes"][-1]
            live = None
            save()

    def children(r, profile):
        names = {x["name"] for x in r.monitor("qom-list", {"path": "/machine"})
                 if x["name"] in ("pcie0", "pcie1")}
        assert names == (set() if profile == 0 else {"pcie0"} if profile == 1 else {"pcie0", "pcie1"})
        for prop, value in (("pcie-reference", profile == 1),
                            ("pcie-empty-reference", profile == 2)):
            assert r.monitor("qom-get", {"path": "/machine", "property": prop}) == value
        return sorted(names)

    def rejected(path, target, expected, name):
        r = start(target, incoming=True)
        qmp_error = None
        try:
            r.monitor("migrate-incoming", {"uri": "file:" + str(path)})
        except (ValueError, OSError, AssertionError) as exc:
            qmp_error = str(exc)
        assert r.p.wait(timeout=15) == 1
        log = (r.d / "qemu.stderr").read_text(errors="replace")
        assert expected in log and "load of migration failed" in log.lower(), log
        for _ in range(1024):
            line = r.m.readline(1024 * 1024)
            if not line:
                break
            message = json.loads(line)
            if "event" in message:
                r.events.append(message)
        else:
            raise AssertionError("QMP did not reach EOF")
        assert not any(e.get("event") == "RESUME" for e in r.events)
        detail = {"target": target, "guard": expected, "qmp_error": qmp_error,
                  "events": r.events, "stream_sha256": sha(path)}
        close(expected=1)
        check(name, detail)

    try:
        if args.legacy_qemu:
            r = start(0, binary=args.legacy_qemu)
            names = {x["name"] for x in r.monitor("qom-list", {"path": "/machine"})}
            assert not names & {"pcie0", "pcie1"}
            old = args.out / "legacy-default-off.migration"
            r.monitor("migrate", {"uri": "file:" + str(old)})
            outgoing = wait_migration(r)
            assert r.monitor("query-status")["status"] == "postmigrate"
            close()
            try:
                section_body(old.read_bytes(), GUARD)
            except AssertionError as exc:
                assert exc.args == ((GUARD, []),), exc
            else:
                raise AssertionError("legacy fixture unexpectedly has the new board section")
            report["legacy_stream"] = {"path": str(old), "sha256": sha(old),
                                       "board_section_absent": True, "source": outgoing}
            check("real-legacy-off-stream-omits-new-board-section", report["legacy_stream"])
            r = start(0, incoming=True)
            r.monitor("migrate-incoming", {"uri": "file:" + str(old)})
            incoming = wait_migration(r)
            assert not r.monitor("query-status")["running"]
            children(r, 0)
            assert not any(e.get("event") == "RESUME" for e in r.events)
            close()
            check("legacy-missing-section-loads-into-default-both-off", incoming)
            for target in (1, 2):
                rejected(old, target, "PCIe selection profile mismatch",
                         f"legacy-missing-section-to-{target}-rejected-by-gcc-profile-before-resume")
            report["legacy_whole_machine_compatibility_verified"] = True
        for profile in PROFILE:
            r = start(profile)
            names = children(r, profile)
            for prop in ("pcie-reference", "pcie-empty-reference"):
                prior = r.monitor("qom-get", {"path": "/machine", "property": prop})
                try:
                    r.monitor("qom-set", {"path": "/machine", "property": prop, "value": not prior})
                except AssertionError as exc:
                    assert prop in str(exc) and "fixed after" in str(exc)
                else:
                    raise AssertionError("machine option accepted after construction")
                assert r.monitor("qom-get", {"path": "/machine", "property": prop}) == prior
            path = args.out / ("profile" + str(profile) + ".migration")
            r.monitor("migrate", {"uri": "file:" + str(path)})
            outgoing = wait_migration(r)
            assert r.monitor("query-status")["status"] == "postmigrate"
            close()
            raw = path.read_bytes()
            body = section_body(raw, GUARD)
            assert struct.unpack_from(">I", raw, body)[0] == profile
            report["streams"][str(profile)] = {"path": str(path), "sha256": sha(path),
                                                "body_offset": body, "wire_profile": profile}
            check(f"profile-{profile}-exact-children-immutable-option-real-save", names)
            r = start(profile, incoming=True)
            r.monitor("migrate-incoming", {"uri": "file:" + str(path)})
            incoming = wait_migration(r)
            assert not r.monitor("query-status")["running"]
            children(r, profile)
            assert not any(e.get("event") == "RESUME" for e in r.events)
            close()
            check(f"profile-{profile}-same-profile-real-load", {"source": outgoing, "target": incoming})

        for source in PROFILE:
            for target in PROFILE:
                if source == target:
                    continue
                row = report["streams"][str(source)]
                path = Path(row["path"])
                assert sha(path) == row["sha256"]
                rejected(path, target, GUARD,
                         f"profile-{source}-to-{target}-rejected-by-board-guard-before-resume")

        # The current off stream has already loaded successfully above. Remove
        # only the new board guard to exercise the mandatory GCC fallback,
        # without importing unrelated device ABIs from an older QEMU build.
        normal = Path(report["streams"]["0"]["path"])
        assert sha(normal) == report["streams"]["0"]["sha256"]
        changed, detail = omit_zero_profile_section(normal.read_bytes(), GUARD)
        missing = args.out / "profile0-without-board-section.migration"
        missing.write_bytes(changed)
        detail.update(original=str(normal), mutated=str(missing))
        assert sha(missing) == detail["mutated_sha256"]
        report["missing_section_fixture"] = detail
        check("same-version-off-stream-removes-only-zero-profile-board-section", detail)
        r = start(0, incoming=True)
        r.monitor("migrate-incoming", {"uri": "file:" + str(missing)})
        incoming = wait_migration(r)
        assert not r.monitor("query-status")["running"]
        children(r, 0)
        assert not any(e.get("event") == "RESUME" for e in r.events)
        close()
        check("same-version-missing-board-section-loads-into-default-both-off", incoming)
        for target in (1, 2):
            rejected(missing, target, "PCIe selection profile mismatch",
                     f"same-version-missing-board-section-to-{target}-rejected-by-gcc-before-resume")
        report["missing_board_section_gcc_guard_verified"] = True

        command = [str(args.qemu), "-M", MACHINE + ",pcie-reference=on,pcie-empty-reference=on",
                   "-accel", "qtest", "-m", "128M", "-S", "-display", "none",
                   "-serial", "null", "-monitor", "none"]
        p = subprocess.run(command, capture_output=True, text=True, timeout=10)
        (args.out / "mutually-exclusive.stderr").write_text(p.stderr)
        assert p.returncode == 1
        assert "pcie-reference and pcie-empty-reference are mutually exclusive" in p.stderr
        check("both-profiles-enabled-rejected-at-construction", {"command": command, "exit_code": p.returncode})
        report["expected_checks"] = 21 if args.legacy_qemu else 17
        assert len(report["checks"]) == report["expected_checks"]
        assert all(p["reaped"] for p in report["processes"])
        report["passed"] = True
    except BaseException as exc:
        report["error"] = str(exc)
        report["traceback"] = traceback.format_exc()
    finally:
        if live is not None:
            live.close()
            report["processes"][-1].update(exit_code=live.p.returncode, reaped=live.p.poll() is not None)
        report["binary_unchanged"] = sha(args.qemu) == args.qemu_sha256
        report["test_unchanged"] = sha(__file__) == report["test_sha256"]
        report["legacy_binary_unchanged"] = (not args.legacy_qemu or
            sha(args.legacy_qemu) == args.legacy_qemu_sha256)
        report["passed"] = (report["passed"] and report["binary_unchanged"] and
                            report["test_unchanged"] and report["legacy_binary_unchanged"])
        report["finished_utc"] = datetime.now(timezone.utc).isoformat()
        save()
        print(json.dumps({"passed": report["passed"], "checks": len(report["checks"]),
                          "error": report.get("error")}))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
