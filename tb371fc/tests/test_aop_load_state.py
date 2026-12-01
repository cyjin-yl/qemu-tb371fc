#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise opt-in AOP image votes over actual QMP SRAM/IPCC and migration."""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import time
import traceback

from test_aop_reference import (
    AopRig, BASE, TX, MBOX, IPCC, ENABLE, DISABLE, RECV, NONE, DOWN, UP,
    WORK, PEER, PROFILE, GIC_PENDING, GIC_BIT, with_migration,
)

RESOURCES = ("adsp", "cdsp", "slpi")
OPTION = "qcom-aop-qmp-reference.image-load-state-reference="

if not __debug__:
    raise SystemExit("Acceptance requires assertions; do not use -O.")


def image_command(resource, enabled):
    return ("{class: image, res: load_state, name: " + resource +
            ", val: " + ("on" if enabled else "off") + "}")


def image_states(r):
    return [r.stat(name + "-load-state") for name in RESOURCES]


def image_vote(r, resource, enabled):
    before = r.stat("image-accepted-messages")
    total = r.stat("accepted-messages")
    old = image_states(r)
    payload = r.publish(image_command(resource, enabled), size=64, padding=0)
    r.kick()
    assert r.get(BASE + TX) == 0
    assert r.bytes_at(TX + 4, 64) == payload
    assert r.stat("image-accepted-messages") == before + 1
    assert r.stat("accepted-messages") == total + 1
    expected = old[:]
    expected[RESOURCES.index(resource)] = enabled
    assert image_states(r) == expected
    assert r.stat("last-error") == "none"
    assert r.get(IPCC + RECV) == 0
    assert r.get(GIC_PENDING) & GIC_BIT
    r.clear_notification()


def six_commands_are_independent_and_leave_qdss_unchanged(r):
    assert image_states(r) == [False] * 3
    assert r.stat("image-accepted-messages") == 0
    r.connect_peer()
    r.vote("qdss", 1)
    for enabled in (True, False):
        for name in RESOURCES:
            image_vote(r, name, enabled)
            assert r.stat("qdss-vote") is True
            assert r.stat("qdss-ao-vote") is False
    assert r.stat("image-accepted-messages") == 6
    assert r.stat("accepted-messages") == 7
    image_vote(r, "cdsp", True)
    r.vote("qdss", 0)
    r.vote("qdss_ao", 1)
    assert image_states(r) == [False, True, False]
    assert r.stat("image-accepted-messages") == 7
    return {"image_requests": 7, "qdss_requests": 3,
            "frame_bytes": 64, "gic_intid": 261}


def unknown_or_extended_image_commands_are_not_consumed(r):
    r.connect_peer()
    image_vote(r, "adsp", True)
    commands = (
        "{class: image, res: load_state, name: modem, val: on}",
        "{class: image, res: load_state, name: adsp, val: 1}",
        "{class: image, res: load_state, name: adsp, val: ON}",
        "{class: image, res: load_state, name: adsp, val: off, x: 1}",
        "{class: image, res: auth, name: adsp, val: on}",
        image_command("adsp", False) + "{}",
    )
    for command in commands:
        r.expect_refused(command, size=64)
        assert image_states(r) == [True, False, False]
        assert r.stat("image-accepted-messages") == 1
    return {"rejected_packets": len(commands)}


def image_frames_require_bounded_nul_and_valid_length(r):
    r.connect_peer()
    command = image_command("adsp", True).encode("ascii")
    for size, data in ((64, command.ljust(64, b"x")),
                       (3, b"xxx"), (MBOX, bytes(MBOX))):
        # The oversize case only writes the payload area; a length word may
        # claim more, but must never cause the peer to read outside the mailbox.
        r.store(TX + 4, data[:MBOX - 4])
        r.put(BASE + TX, size)
        before = r.stat("notifications")
        r.kick()
        assert r.get(BASE + TX) == size
        assert r.stat("last-error") == "length"
        assert r.stat("image-accepted-messages") == 0
        assert r.stat("notifications") == before
        assert r.get(IPCC + RECV) == NONE
    assert image_states(r) == [False] * 3
    image_vote(r, "adsp", True)


def image_votes_need_handshake_doorbell_and_elapsed_work(r):
    r.publish(image_command("slpi", True), size=64, padding=0)
    r.kick()
    assert r.get(BASE + TX) == 64
    assert r.stat("image-accepted-messages") == 0
    r.connect_peer()
    assert r.get(BASE + TX) == 64
    r.advance(100 * WORK)
    assert image_states(r) == [False] * 3
    r.kick(advance=False, recipient=1)
    r.advance(100 * WORK)
    assert r.stat("image-accepted-messages") == 0
    r.kick(advance=False)
    r.advance(WORK - 1)
    assert r.get(BASE + TX) == 64
    assert r.stat("image-accepted-messages") == 0
    r.advance(1)
    assert r.get(BASE + TX) == 0
    assert image_states(r) == [False, False, True]
    assert r.stat("image-accepted-messages") == 1
    r.clear_notification()
    for _ in range(3):
        r.kick()
    assert r.stat("image-accepted-messages") == 1
    assert r.get(IPCC + RECV) == NONE


def masked_image_completion_uses_real_ipcc_and_gic(r):
    r.connect_peer()
    r.put(IPCC + DISABLE, 0)
    r.publish(image_command("cdsp", True), size=64, padding=0)
    r.kick()
    assert r.get(BASE + TX) == 0
    assert image_states(r) == [False, True, False]
    assert r.get(IPCC + RECV) == NONE
    assert not r.get(GIC_PENDING) & GIC_BIT
    r.put(IPCC + ENABLE, 0)
    assert r.get(IPCC + RECV) == 0
    assert r.get(GIC_PENDING) & GIC_BIT
    r.clear_notification()
    r.kick()
    assert r.stat("image-accepted-messages") == 1
    assert r.get(IPCC + RECV) == NONE


def reset_clears_votes_and_cancels_pending_image_work(r):
    r.connect_peer()
    image_vote(r, "adsp", True)
    r.publish(image_command("slpi", True), size=64, padding=0)
    r.kick(advance=False)
    assert r.stat("work-pending") is True
    r.reset_board()
    assert image_states(r) == [False] * 3
    assert r.stat("image-accepted-messages") == 0
    assert r.stat("accepted-messages") == 0
    assert r.stat("work-pending") is False
    r.advance(100 * WORK)
    assert image_states(r) == [False] * 3
    assert r.get(IPCC + RECV) == NONE
    r.connect_peer()
    image_vote(r, "cdsp", True)


def channel_close_preserves_accepted_votes(r):
    r.connect_peer()
    image_vote(r, "slpi", True)
    r.put(BASE + 0x2c, DOWN)
    r.kick()
    r.clear_notification()
    assert image_states(r) == [False, False, True]
    r.expect_refused(image_command("slpi", False), reason="channel", size=64)
    assert image_states(r) == [False, False, True]
    assert r.stat("image-accepted-messages") == 1
    r.put(BASE + TX, 0)  # Guest timeout cleanup does not count as an ACK.
    r.connect_channel()
    image_vote(r, "slpi", False)


def service_is_disabled_by_default(args, directory):
    args = copy.copy(args)
    args.extra_qemu_args = ["-d", "unimp,guest_errors"]
    r = None
    try:
        r = AopRig(args, directory)
        assert r.stat("image-load-state-reference") is False
        r.connect_peer()
        for name in RESOURCES:
            for enabled in (True, False):
                r.expect_refused(image_command(name, enabled), size=64)
        assert image_states(r) == [False] * 3
        assert r.stat("image-accepted-messages") == 0
        r.put(BASE + TX, 0)
        r.vote("qdss", 1)
        return {"default_service_disabled": True, "rejected_packets": 6}
    finally:
        if r:
            r.close()


def migrate_votes_then_release(args, directory):
    def prepare(r):
        r.connect_peer()
        for name in RESOURCES:
            image_vote(r, name, True)
        r.vote("qdss_ao", 1)

    def verify(r, _):
        assert image_states(r) == [True] * 3
        assert r.stat("image-accepted-messages") == 3
        assert r.stat("accepted-messages") == 4
        assert r.stat("qdss-ao-vote") is True
        for name in RESOURCES:
            image_vote(r, name, False)
        assert r.stat("image-accepted-messages") == 6
        return {"image_votes_restored_and_released": True}

    return with_migration(args, directory, prepare, verify)


def migrate_pending_image_exactly_once(args, directory):
    def prepare(r):
        r.connect_peer()
        data = r.publish(image_command("adsp", True), size=64, padding=0)
        r.kick(advance=False)
        r.advance(WORK - 1)
        assert r.stat("image-accepted-messages") == 0
        return data

    def verify(r, data):
        assert r.stat("work-pending") is True
        assert r.get(BASE + TX) == 64
        assert r.bytes_at(TX + 4, 64) == data
        assert r.stat("image-accepted-messages") == 0
        r.advance(1)
        assert r.get(BASE + TX) == 0
        assert image_states(r) == [True, False, False]
        assert r.stat("image-accepted-messages") == 1
        assert r.get(IPCC + RECV) == 0
        r.clear_notification()
        r.kick()
        r.advance(100 * WORK)
        assert r.stat("image-accepted-messages") == 1
        assert r.get(IPCC + RECV) == NONE
        return {"remaining_virtual_ns": 1, "image_executions": 1}

    return with_migration(args, directory, prepare, verify)


def migrate_masked_image_completion(args, directory):
    def prepare(r):
        r.connect_peer()
        r.put(IPCC + DISABLE, 0)
        r.publish(image_command("slpi", True), size=64, padding=0)
        r.kick()
        return r.stat("notifications")

    def verify(r, notifications):
        assert r.get(BASE + TX) == 0
        assert image_states(r) == [False, False, True]
        assert r.stat("image-accepted-messages") == 1
        assert r.get(IPCC + RECV) == NONE
        r.put(IPCC + ENABLE, 0)
        assert r.get(IPCC + RECV) == 0
        assert r.get(GIC_PENDING) & GIC_BIT
        r.clear_notification()
        r.advance(100 * WORK)
        assert r.stat("notifications") == notifications
        assert r.get(IPCC + RECV) == NONE
        return {"masked_ipcc_latch_restored": True, "gic_intid": 261}

    return with_migration(args, directory, prepare, verify)


def reject_mode_mismatch(args, directory, source_enabled):
    source = target = None
    try:
        sa, ta = copy.copy(args), copy.copy(args)
        sa.extra_qemu_args = ["-global", OPTION + ("on" if source_enabled else "off")]
        ta.extra_qemu_args = ["-global", OPTION + ("off" if source_enabled else "on")]
        sd, td = directory / "src", directory / "dst"
        sd.mkdir()
        td.mkdir()
        source = AopRig(sa, sd)
        target = AopRig(ta, td, incoming=True)
        assert source.process.poll() is target.process.poll() is None
        uri = "unix:" + str(directory / "migration.sock")
        target.monitor("migrate-incoming", {"uri": uri})
        source.monitor("migrate", {"uri": uri})
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            if target.process.poll() is not None:
                break
            time.sleep(.01)
        else:
            raise TimeoutError("image service mode mismatch did not fail migration")
        stderr = target.log_path.read_text(errors="replace")
        assert target.process.returncode not in (None, 0)
        assert "image load-state profile mismatch" in stderr, stderr
        assert "error while loading state" in stderr, stderr
        return {"source_enabled": source_enabled,
                "target_enabled": not source_enabled,
                "destination_exit": target.process.returncode,
                "profile_mismatch_rejected": True,
                "destination_stderr": stderr}
    finally:
        if source:
            source.close()
        if target:
            target.close()


def reject_enabled_to_disabled(args, directory):
    return reject_mode_mismatch(args, directory, True)


def reject_disabled_to_enabled(args, directory):
    return reject_mode_mismatch(args, directory, False)


ORDINARY = [six_commands_are_independent_and_leave_qdss_unchanged,
            unknown_or_extended_image_commands_are_not_consumed,
            image_frames_require_bounded_nul_and_valid_length,
            image_votes_need_handshake_doorbell_and_elapsed_work,
            masked_image_completion_uses_real_ipcc_and_gic,
            reset_clears_votes_and_cancels_pending_image_work,
            channel_close_preserves_accepted_votes]
MIGRATIONS = [migrate_votes_then_release, migrate_pending_image_exactly_once,
              migrate_masked_image_completion]
REJECTIONS = [reject_enabled_to_disabled, reject_disabled_to_enabled]
TESTS = ORDINARY + [service_is_disabled_by_default] + MIGRATIONS + REJECTIONS


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--qemu", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    args.qemu = str(args.qemu.resolve())
    args.machine, args.base, args.qom_path = PROFILE, BASE, PEER
    args.extra_qemu_args = ["-d", "unimp,guest_errors", "-global", OPTION + "on"]
    args.out.mkdir(parents=True, exist_ok=False)
    assert len(TESTS) == len({t.__name__ for t in TESTS}) == 13
    binary_hash = sha(args.qemu)
    report = {"schema_version": 1, "suite": "AOP image load-state reference",
              "qemu_sha256": binary_hash, "test_sha256": sha(__file__),
              "expected_checks": 13, "checks": [], "migrations": [],
              "rejected_migrations": [], "guest_cpu_executed": False,
              "ipcc_output_intercepted": False, "dsp_firmware_executed": False,
              "pas_authenticated": False, "physical_power_modeled": False,
              "passed": False, "all_passed": False}
    started = time.monotonic()
    for i, test in enumerate(TESTS):
        directory = args.out / f"{i:02d}"
        directory.mkdir()
        rig = None
        try:
            if test in ORDINARY:
                rig = AopRig(args, directory)
                details = test(rig) or {}
            else:
                details = test(args, directory) or {}
            if test in MIGRATIONS:
                report["migrations"].append({"name": test.__name__, **details})
            if test in REJECTIONS:
                report["rejected_migrations"].append({"name": test.__name__, **details})
            report["checks"].append({"name": test.__name__, "passed": True, **details})
        except Exception:
            report["checks"].append({"name": test.__name__, "passed": False,
                                     "error": traceback.format_exc()})
        finally:
            if rig:
                rig.close()
        report["elapsed_seconds"] = round(time.monotonic() - started, 3)
        (args.out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    report["binary_unchanged"] = sha(args.qemu) == binary_hash
    report["completed_migrations"] = len(report["migrations"])
    report["rejected_migration_attempts"] = len(report["rejected_migrations"])
    passed = (len(report["checks"]) == 13 and
              all(c["passed"] is True for c in report["checks"]) and
              len(report["migrations"]) == 3 and
              all(m["source_status"] == m["target_status"] == "completed"
                  for m in report["migrations"]) and
              len(report["rejected_migrations"]) == 2 and
              all(m["profile_mismatch_rejected"] is True
                  for m in report["rejected_migrations"]) and
              report["binary_unchanged"])
    report["passed"] = report["all_passed"] = passed
    (args.out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
