#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Finite ET01 QOM/reset and cold-migration tests without OEM firmware.

The unchanged EudRig supplies the established TCG/QMP/QTest transport.
No SQE is started here; the separate fixed-public-SQE case checks active
migration refusal after actual firmware execution. All stream fixtures
here are newly produced by this executable, not claimed as old binaries.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import time
import traceback

from test_eud_reference import EudRig, migration_result
from test_ufs_scm_reference import prepare

if not __debug__:
    raise SystemExit("ET01 profile acceptance requires assertions; do not use -O.")

PATH = "/machine/adreno-a650"
POLICY_ID = 0x45543031
GPU, WITNESS = 0x03d00000, 0x82050000
QUALIFICATIONS = ("physical_hardware_tested", "full_board_tested",
                  "stock_android_tested", "macos_tested")
NAMES = ("default-off-and-immutable", "ET01-reset-and-immutable",
         "ET01-quiescent-migration", "migration-off-to-ET01-rejected",
         "migration-ET01-to-off-rejected")


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def get(rig, name):
    return rig.monitor("qom-get", {"path": PATH, "property": name})


def start(qemu, directory, payload, enabled, incoming=False):
    directory.mkdir()
    extra = ("-global", "qcom-adreno-a650.event-ts-reference=on") if enabled else ()
    return EudRig(qemu, directory, payload, enabled=False,
                  incoming=incoming, extra_args=extra)


def immutable(rig, enabled):
    identity = POLICY_ID if enabled else 0
    assert get(rig, "event-ts-reference") is enabled
    assert get(rig, "event-ts-policy") == identity
    try:
        rig.monitor("qom-set", {"path": PATH, "property": "event-ts-reference",
                                "value": not enabled})
    except AssertionError as error:
        message = str(error)
        assert "event-ts-reference" in message and "after it was realized" in message, message
    else:
        raise AssertionError("ET01 realization identity changed")
    assert get(rig, "event-ts-reference") is enabled
    assert get(rig, "event-ts-policy") == identity


def ordinary(qemu, directory, payload, enabled):
    directory.mkdir()
    source = start(qemu, directory / "source", payload, enabled)
    try:
        immutable(source, enabled)
        assert get(source, "event-ts-writes") == get(source, "event-ts-pending") == 0
        if enabled:
            # A nonzero reset witness is necessary; initial zeros alone
            # cannot establish that the asynchronous reset was processed.
            source.w(GPU + 0x885 * 4, POLICY_ID)
            assert source.r(GPU + 0x885 * 4) == POLICY_ID
            source.monitor("system_reset")
            deadline = time.monotonic() + 5
            while source.r(GPU + 0x885 * 4) != 0:
                if time.monotonic() >= deadline:
                    raise TimeoutError("ET01 reset witness did not clear")
                time.sleep(0.01)
            immutable(source, True)
            assert get(source, "event-ts-writes") == get(source, "event-ts-pending") == 0
            detail = {"reset_observed": True, "immutable": True}
        else:
            detail = {"default_disabled": True, "immutable": True}
    finally:
        source.close()
    assert source.p.returncode == 0, source.p.returncode
    return {"name": NAMES[int(enabled)], "passed": True, "source_exit": source.p.returncode,
            "destination_exit": None, "source_enabled": enabled,
            "destination_enabled": None, "detail": detail}


def migration(qemu, directory, payload, source_enabled, destination_enabled):
    directory.mkdir()
    source = start(qemu, directory / "source", payload, source_enabled)
    target = None
    try:
        immutable(source, source_enabled)
        source.w(WITNESS, POLICY_ID)
        source.w(GPU + 0x885 * 4, 0x10203040)
        assert not source.monitor("query-status")["running"]
        image = directory / "et01.migration"
        source.monitor("migrate", {"uri": "file:" + str(image)})
        assert migration_result(source)["status"] == "completed"
        identity, size = sha(image), image.stat().st_size
        assert size > 0
        target = start(qemu, directory / "target", payload, destination_enabled, incoming=True)
        if source_enabled == destination_enabled:
            target.monitor("migrate-incoming", {"uri": "file:" + str(image)})
            assert migration_result(target)["status"] == "completed"
            assert not target.monitor("query-status")["running"]
            assert target.r(WITNESS) == POLICY_ID
            assert target.r(GPU + 0x885 * 4) == 0x10203040
            immutable(target, True)
            assert get(target, "event-ts-writes") == get(target, "event-ts-pending") == 0
            name = NAMES[2]
            detail = {"ram_witness_restored": True, "profile_restored": True}
        else:
            try:
                target.monitor("migrate-incoming", {"uri": "file:" + str(image)})
            except (AssertionError, ValueError, OSError):
                pass
            assert target.p.wait(timeout=20) == 1
            diagnostic = (target.d / "qemu.stderr").read_text(errors="replace")
            section = (r"error while loading state for instance 0x[0-9a-f]+ of "
                       r"device '(?:[^'\r\n]+/)?qcom-adreno-a650': ")
            if source_enabled:
                # UINT32_EQUAL reports destination first, then source.
                # vmstate.c prepends the exact optional subsection.
                pattern = (section +
                           r"Loading VM subsection 'qcom-adreno-a650/event-ts-reference' "
                           r"in 'qcom-adreno-a650' failed: 0 != 45543031$")
                assert any(re.search(pattern, line) for line in diagnostic.splitlines()), diagnostic
                name, detail = NAMES[4], {"equal_identity_diagnostic": True}
            else:
                assert "adreno-a650: event-ts-reference profile mismatch on migration" in diagnostic
                assert any(re.search(section, line) for line in diagnostic.splitlines()), diagnostic
                name, detail = NAMES[3], {"profile_mismatch_diagnostic": True}
        assert sha(image) == identity and image.stat().st_size == size
        detail.update(migration_sha256=identity, migration_bytes=size)
    finally:
        if target is not None:
            target.close()
        source.close()
    assert source.p.returncode == 0
    wanted_exit = 0 if source_enabled == destination_enabled else 1
    assert target is not None and target.p.returncode == wanted_exit
    return {"name": name, "passed": True, "source_exit": source.p.returncode,
            "destination_exit": target.p.returncode, "source_enabled": source_enabled,
            "destination_enabled": destination_enabled, "detail": detail}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.qemu = args.qemu.resolve(strict=True)
    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    report = {"schema": "tb371fc-adreno-et01-profile-v1", "passed": False,
              "policy_identity": POLICY_ID, "checks": [], "check_count": 0,
              "qemu_sha256": sha(args.qemu), "test_sha256": sha(__file__),
              "binary_unchanged": False,
              **{name: False for name in QUALIFICATIONS}}
    try:
        payload, _ = prepare(args.out)
        for enabled in (False, True):
            report["checks"].append(ordinary(
                args.qemu, args.out / NAMES[int(enabled)], payload, enabled))
        for source, target in ((True, True), (False, True), (True, False)):
            name = NAMES[2] if source == target else NAMES[3 if not source else 4]
            report["checks"].append(migration(args.qemu, args.out / name, payload, source, target))
        assert tuple(check["name"] for check in report["checks"]) == NAMES
        assert all(check["passed"] is True for check in report["checks"])
        assert sha(__file__) == report["test_sha256"]
        report["passed"] = True
    except Exception:
        report["error"] = traceback.format_exc()
    finally:
        report["check_count"] = len(report["checks"])
        report["qemu_sha256_after"] = sha(args.qemu)
        report["binary_unchanged"] = report["qemu_sha256_after"] == report["qemu_sha256"]
        report["passed"] = report["passed"] and report["binary_unchanged"]
        (args.out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps(report, sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
