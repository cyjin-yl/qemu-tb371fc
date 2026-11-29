#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Actual RPMh BCM ALC batch, per-voter and migration checks.

The external command DB is synthetic. Eight BCM addresses/aux records are
transcribed from public typed metadata; SH0 is deliberately assigned ALC's VCD
to exercise shared-domain commits. This test uses no firmware or private image.
It validates the existing digital RPMh service, not physical AOP/bus timing.
"""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import struct
import time
import traceback

from test_geni_migration import wait_migration
from test_gpucc_sm8250 import file_channels
from test_rpmh_sm8250 import (
    PROFILE, RESOURCES, ISSUED, COMPLETE, TCS_BASE, database_image,
)
from test_rpmh_wait_mask import WaitRig, unique_main_section

if not __debug__:
    raise SystemExit("Acceptance requires Python assertions; do not use -O.")

TYPE = "qcom-sm8250-rpmh"
DEVICE = "/machine/rpmh"
SUBSECTION = TYPE + "/bcm-alc"
MAIN_VERSION, MAIN_BYTES, RESOURCE_BYTES, SUB_BYTES = 3, 19424, 84, 88
APPS, DISPLAY, LATENCY = 2, 3, 1000
VALID, COMMIT, DONE = 1 << 29, 1 << 30, ISSUED | COMPLETE
RAM, GCC = 0x80010000, 0x100000
FIELDS = ("present", "address", "value", "enabled", "mode", "vote-x",
          "vote-y", "level-count")
METADATA_BLOB = "164b7c32e5026abcd9a97e2eddf86d7b985f51c8"
# name, address, original late-init data, VCD, unit, width. Slot 4 does not
# request a response; the WAIT mask identifies the final command of each VCD.
BATCH = (
    ("CN0", 0x50074, 0x60000034, 5, 20000, 4),
    ("CE0", 0x5006c, 0x40000000, 6, 6802, 8),
    ("IP0", 0x50070, 0x40000000, 7, 40, 8),
    ("QUP0", 0x50078, 0x61e03fff, 8, 1, 4),
    ("CO2", 0x50060, 0x20002d9e, 9, 2740000, 64),
    ("CO0", 0x50058, 0x60002d9e, 9, 2740000, 64),
    ("ALC", 0x50080, 0x40000000, 10, 1, 0),
    ("ACV", 0x5007c, 0x60000008, 11, 1, 0),
)
ADDRESSES = {row[0]: row[1] for row in BATCH}
ADDRESSES["SH0"] = RESOURCES["SH0"]["address"]
MACHINE = ("tb371fc,gcc-boot-configured=off,ufs-enabled=off,"
           "rpmh-boot-configured=off")


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_json(path, value):
    Path(path).write_text(json.dumps(value, indent=2) + "\n")


def vote(x=0, y=0, *, commit=True, valid=True):
    assert 0 <= x <= 0x3fff and 0 <= y <= 0x3fff
    return (COMMIT if commit else 0) | (VALID if valid else 0) | (x << 14) | y


def make_database(path):
    rows = copy.deepcopy(PROFILE["resources"])
    assert len(rows) == 98 and all(row["name"] != "ALC" for row in rows)
    by_name = {row["name"]: row for row in rows}
    for name, address, _, vcd, unit, width in BATCH:
        row = by_name.get(name)
        if row is None:
            row = {"name": name, "slave": 5}
            rows.append(row)
        row["address"] = address
        row["aux_hex"] = struct.pack("<IHBB", unit, width, vcd, 0).hex()
    # This deliberate fixture change is not presented as a captured SH0 VCD.
    aux = bytearray.fromhex(by_name["SH0"]["aux_hex"])
    assert len(aux) == 8
    aux[6] = 10
    by_name["SH0"]["aux_hex"] = aux.hex()
    path.write_bytes(database_image(rows))
    assert len(rows) == 99
    return rows


class AlcRig(WaitRig):
    """Reuse the actual RPMh/display QTest transport and short socket paths."""

    def __init__(self, args, directory, *, reference=False, incoming=False):
        args = copy.copy(args)
        args.qemu = str(args.qemu)
        args.machine = MACHINE + (",rpmh-profile=reference" if reference else
                                   ",rpmh-profile=file,rpmh-cmd-db=" + str(args.database))
        self.reference = reference
        super().__init__(args, directory, policy=None, incoming=incoming)

    def pair(self, name="ALC"):
        return (self.resource(name, "vote-x"), self.resource(name, "vote-y"))

    def pure(self):
        return {name: {field: self.resource(name, field) for field in FIELDS}
                for name in ("ALC", "SH0", "ACV")}

    def submit(self, name, value, *, drv=APPS, tcs=0, address=None):
        self.clear(drv, tcs)
        self.program(name, value, drv=drv, tcs=tcs,
                     address=ADDRESSES[name] if address is None else address)
        self.trigger(drv=drv, tcs=tcs)
        self.step(LATENCY)

    def batch(self):
        self.clear(APPS, 1)
        for slot, (name, address, data, _, _, _) in enumerate(BATCH):
            self.program(name, data, drv=APPS, tcs=1, slot=slot,
                         msg=0x10008 if slot == 4 else 0x10108,
                         address=address)
        self.trigger(mask=0xff, drv=APPS, tcs=1, wait=0xef)

    def statuses(self):
        return [self.status(slot=slot, drv=APPS, tcs=1) for slot in range(8)]


class Suite:
    def __init__(self, args, out, report):
        self.args, self.out, self.report = args, out, report
        self.rigs = []

    def new(self, name, **kwargs):
        rig = AlcRig(self.args, self.out / name, **kwargs)
        self.rigs.append(rig)
        return rig

    def good(self, condition, name, **details):
        assert condition, (name, details)
        self.report["checks"].append({"name": name, "passed": True, **details})

    def finish(self, rig, expected=0):
        if getattr(rig, "finished", False):
            return
        if rig.process.poll() is None:
            rig.monitor("quit")
        code = rig.process.wait(timeout=10)
        rig.close()
        rig.finished = True
        self.report["processes"].append({
            "directory": rig.directory.name, "returncode": code,
            "expected_returncode": expected, "stderr_sha256": sha(rig.log_path),
        })
        assert code == expected, (rig.directory.name, code, expected)

    def cleanup(self):
        for rig in self.rigs:
            if not getattr(rig, "finished", False):
                rig.close()


def sections(path, *, has_alc, receipt_path=None):
    data = path.read_bytes()
    header, payload = unique_main_section(data)
    main = data[payload:payload + MAIN_BYTES]
    assert len(main) == MAIN_BYTES
    boundary = payload + MAIN_BYTES
    name = SUBSECTION.encode()
    sub_header = bytes([5, len(name)]) + name + struct.pack(">I", 1)
    positions = []
    start = 0
    while True:
        found = data.find(sub_header, start)
        if found < 0:
            break
        positions.append(found)
        start = found + 1
    sub = None
    if has_alc:
        assert positions == [boundary], (positions, boundary)
        offset = boundary + len(sub_header)
        raw = data[offset:offset + SUB_BYTES]
        assert len(raw) == 4 + RESOURCE_BYTES == SUB_BYTES
        values = struct.unpack(">21I4B", raw)
        assert values[0] == 1
        sub = {
            "name": SUBSECTION, "version": 1, "header_offset": boundary,
            "payload_offset": offset, "payload_bytes": SUB_BYTES,
            "resource_mutable_bytes": RESOURCE_BYTES,
            "payload_sha256": hashlib.sha256(raw).hexdigest(),
            "policy": values[0],
            "votes": [list(values[1 + i * 4:5 + i * 4]) for i in range(4)],
            "staged": list(values[17:21]), "dirty": list(values[21:25]),
        }
        boundary = offset + SUB_BYTES
    else:
        assert positions == []
    # Verify an actual main-section boundary, not a matching name in JSON/RAM.
    assert data[boundary:boundary + 1] == b"\x7e", (boundary, data[boundary:boundary + 12].hex())
    assert data[boundary + 1:boundary + 5] == data[header + 1:header + 5]
    result = {
        "main": {"name": TYPE, "version": MAIN_VERSION, "payload_offset": payload,
                 "payload_bytes": MAIN_BYTES, "legacy_resource_rows": 98,
                 "payload_sha256": hashlib.sha256(main).hexdigest()},
        "subsection": sub, "footer_offset": boundary,
        "stream_sha256": sha(path), "stream_bytes": len(data),
    }
    write_json(receipt_path or path.with_name(path.name + ".sections.json"), result)
    return result


def save(s, r, name):
    path = s.out / (name + ".migration")
    r.monitor("stop")
    assert not r.monitor("query-status")["running"]
    before = r.pure()
    r.monitor("migrate", file_channels(path))
    result = wait_migration(r)
    assert result["status"] == "completed" and r.pure() == before
    assert r.monitor("query-status")["status"] == "postmigrate"
    wire = sections(path, has_alc=not r.reference)
    record = {"name": name, "file": path.name, "sha256": sha(path),
              "virtual_ns": r.last_clock, "source_status": "completed",
              "source_qom": before, "sections": wire, "stream_modified": False}
    s.report["source_streams"].append(record)
    s.finish(r)
    return path, record


def restore(s, path, record, name, *, reference=False):
    r = s.new(name, reference=reference, incoming=True)
    # QTest's external virtual clock is not part of device VMState. Align it
    # before load so the serialized absolute timer retains its remaining delay.
    r.set_clock(record["virtual_ns"])
    r.monitor("migrate-incoming", file_channels(path))
    result = wait_migration(r)
    assert result["status"] == "completed"
    assert not r.monitor("query-status")["running"]
    actual = r.pure()  # Observe without MMIO or cont that could update state.
    if "source_qom" in record:
        assert actual == record["source_qom"], (actual, record["source_qom"])
    s.report["migrations"].append({
        "name": name, "source_file": path.name, "source_sha256": sha(path),
        "source_virtual_ns": record["virtual_ns"],
        "target_virtual_ns": r.last_clock, "target_status": "completed",
        "observed_before_first_device_mmio_or_cont": actual,
        "stream_modified": False,
    })
    return r


def reference_checks(s):
    r = s.new("reference-source", reference=True)
    s.good(r.resource("ALC", "present") == 0 and r.resource("ALC", "address") == 0,
           "default_synthetic_profile_does_not_bind_ALC")
    s.good(hashlib.sha256(r.db()).hexdigest() == PROFILE["command_db_sha256"],
           "default_98_resource_command_db_bytes_unchanged")
    r.submit("ALC", COMMIT)
    s.good(r.status() == ISSUED and r.idle(APPS, 0) == 0 and r.pair() == (0, 0)
           and r.dread(TCS_BASE + 4) == 0,
           "unbound_ALC_remains_unsupported_without_completion")
    r.clear()
    # Reset gives the same independent cold setup used by the old-binary export.
    r.monitor("system_reset")
    r.dread(0)
    r.set_clock(1000)
    r.program("IP0", vote(0, 13), address=RESOURCES["IP0"]["address"])
    r.trigger()
    r.step(400)
    assert r.resource("IP0", "vote-y") == 0 and r.status() == ISSUED
    path, record = save(s, r, "reference-pending")
    s.good(record["sections"]["main"]["payload_bytes"] == MAIN_BYTES and
           record["sections"]["subsection"] is None,
           "no_ALC_stream_retains_main_v3_98_rows_and_no_subsection")
    target = restore(s, path, record, "reference-target", reference=True)
    target.monitor("cont")
    target.step(599)
    before = target.resource("IP0", "vote-y")
    target.step(1)
    s.good(before == 0 and target.resource("IP0", "vote-y") == 13 and
           target.status() == DONE,
           "no_ALC_actual_pending_file_migration_preserves_remaining_600_ns")
    s.finish(target)
    return path, record


def functional_checks(s):
    r = s.new("file-functional")
    expected = dict(zip(FIELDS, (1, 0x50080, 0, 0, 0, 0, 0, 0)))
    s.good(r.pure()["ALC"] == expected,
           "file_typed_ALC_binds_exact_address_with_zero_initial_votes")
    s.good(r.db() == s.args.database.read_bytes(), "external_database_mapped_exactly")
    for field in FIELDS:
        response = r.raw_monitor("qom-set", {
            "path": DEVICE, "property": "res.ALC." + field, "value": 1})
        assert "error" in response and "not writable" in response["error"]["desc"]
    s.good(r.pure()["ALC"] == expected, "all_eight_ALC_observation_properties_readonly")

    r.batch()
    s.good(r.statuses() == [ISSUED] + [0] * 7 and r.idle(APPS, 1) == 0,
           "eight_slot_batch_issues_only_first_command_initially")
    r.step(999)
    s.good(r.resource("CN0", "vote-y") == 0 and r.statuses()[0] == ISSUED,
           "first_command_does_not_complete_before_1000_ns")
    r.step(1)
    s.good(r.resource("CN0", "vote-y") == 0x34 and
           r.statuses() == [DONE, ISSUED] + [0] * 6,
           "first_deadline_commits_CN0_and_issues_CE0")
    r.step(4000)
    s.good(r.statuses() == [DONE] * 4 + [ISSUED, ISSUED, 0, 0] and
           r.pair("CO2") == (0, 0) and r.pair("CO0") == (0, 0),
           "nonresponse_CO2_is_staged_and_next_same_VCD_command_issued")
    r.step(1000)
    s.good(r.pair("CO2") == (0, 0x2d9e) and r.pair("CO0") == (0, 0x2d9e)
           and r.statuses() == [DONE] * 4 + [ISSUED, DONE, ISSUED, 0],
           "CO0_commit_applies_both_VCD9_votes_before_ALC")
    r.step(999)
    s.good(r.statuses()[6:] == [ISSUED, 0], "ALC_does_not_complete_early")
    r.step(1)
    s.good(r.statuses()[6:] == [DONE, ISSUED] and r.pair() == (0, 0),
           "VALID0_ALC_commit_completes_and_unblocks_ACV")
    r.step(1000)
    s.good(r.statuses() == [DONE] * 4 + [ISSUED] + [DONE] * 3 and
           r.pair("ACV") == (0, 8) and r.idle(APPS, 1) == 1,
           "exact_eight_slot_batch_finishes_with_ACV_vote8")
    r.irq_level(APPS, False)
    s.good(r.dread(TCS_BASE + 4) == 2, "masked_completion_retains_pending_TCS1")
    r.dwrite(TCS_BASE, 2)
    r.irq_level(APPS, True)
    r.dwrite(TCS_BASE + 8, 1)
    r.irq_level(APPS, True)
    r.dwrite(TCS_BASE + 8, 2)
    r.irq_level(APPS, False)
    s.good(r.dread(TCS_BASE + 4) == 0, "unmask_wrong_W1C_and_matching_W1C_preserve_IRQ_contract")

    r.submit("ALC", vote(11, 7))
    s.good(r.pair() == (11, 7) and r.resource("ALC", "enabled") == 1 and
           r.status() == DONE, "ALC_committed_valid_X_and_Y_votes_are_observable")
    r.submit("ALC", vote(valid=False))
    s.good(r.pair() == (0, 0) and r.resource("ALC", "enabled") == 0 and
           r.status() == DONE, "VALID0_COMMIT_withdraws_previously_nonzero_ALC_vote")
    r.submit("ALC", vote(0x3fff, 0x3fff))
    s.good(r.pair() == (0x3fff, 0x3fff), "both_14_bit_BCM_vote_boundaries_are_accepted")
    for label, data, address in (("reserved_bit28", vote(1, 2) | (1 << 28), 0x50080),
                                 ("reserved_bit31", vote(1, 2) | (1 << 31), 0x50080),
                                 ("unmodeled_field", vote(1, 2), 0x50084)):
        r.submit("ALC", data, address=address)
        r.irq_level(APPS, False)
        s.good(r.status() == ISSUED and r.idle(APPS, 0) == 0 and
               r.pair() == (0x3fff, 0x3fff) and not r.dread(TCS_BASE + 4) & 1,
               label + "_fails_without_ack_or_vote_change")
    r.submit("ALC", vote(valid=False))
    s.good(r.status() == DONE and r.pair() == (0, 0), "cancel_stall_then_valid_command_recovers")

    r.submit("ALC", vote(5, 9, commit=False))
    s.good(r.pair() == (0, 0), "ALC_noncommit_is_staged_without_changing_aggregate")
    r.submit("ACV", vote(0, 2))
    s.good(r.pair() == (0, 0), "different_VCD_commit_cannot_flush_ALC")
    r.submit("SH0", vote(3, 4))
    s.good(r.pair() == (5, 9) and r.pair("SH0") == (3, 4),
           "synthetic_same_VCD_commit_flushes_ALC_and_SH0_together")
    r.submit("SH0", vote(13, 1, commit=False))
    r.submit("ALC", vote(2, 7))
    s.good(r.pair() == (2, 7) and r.pair("SH0") == (13, 1),
           "ALC_commit_flushes_preexisting_same_VCD_staging")

    r.submit("ALC", vote(9, 3))
    r.dwrite(TCS_BASE, 1, APPS)
    r.dwrite(TCS_BASE, 2, DISPLAY)
    r.dwrite(TCS_BASE + 8, 1, APPS)
    r.submit("ALC", vote(4, 12), drv=DISPLAY, tcs=1)
    r.irq_level(APPS, False)
    r.irq_level(DISPLAY, True)
    s.good(r.pair() == (9, 12), "APPS_and_display_aggregate_X_Y_independent_maxima")
    r.dwrite(TCS_BASE + 8, 2, DISPLAY)
    r.submit("ALC", vote(15, 2, commit=False))
    r.submit("ALC", vote(6, 10), drv=DISPLAY, tcs=1)
    s.good(r.pair() == (9, 10), "display_commit_does_not_flush_APPS_staged_ALC")
    r.submit("SH0", vote(1, 1))
    s.good(r.pair() == (15, 10), "APPS_same_VCD_commit_flushes_only_its_staged_ALC")
    r.submit("ALC", vote(valid=False))
    s.good(r.pair() == (6, 10), "APPS_withdrawal_preserves_display_vote")
    r.submit("ALC", vote(valid=False), drv=DISPLAY, tcs=1)
    s.good(r.pair() == (0, 0) and r.resource("ALC", "enabled") == 0,
           "last_voter_withdrawal_disables_ALC")

    r.submit("ALC", vote(2, 3))
    r.submit("ALC", vote(5, 8, commit=False), drv=DISPLAY, tcs=1)
    r.clear(APPS, 0)
    r.clear(DISPLAY, 1)
    r.program("ALC", vote(20, 21), address=0x50080)
    r.trigger()
    r.program("ALC", vote(30, 31), drv=DISPLAY, tcs=1, address=0x50080)
    r.trigger(drv=DISPLAY, tcs=1)
    r.step(400)
    r.raw_write(GCC + 0x52010, 0x100)
    assert r.raw_read(GCC + 0x52010) & 0x100
    r.monitor("system_reset")
    # A changed independent register proves reset has actually dispatched.
    assert r.raw_read(GCC + 0x52010) == 0
    s.good(r.pure()["ALC"] == expected and r.status() == 0 and
           r.status(drv=DISPLAY, tcs=1) == 0 and r.dread(TCS_BASE + 4) == 0 and
           r.dread(TCS_BASE + 4, DISPLAY) == 0,
           "system_reset_clears_votes_staging_commands_and_pending_IRQs")
    r.step(5000)
    r.submit("SH0", vote(1, 1), drv=DISPLAY, tcs=1)
    s.good(r.pair() == (0, 0), "reset_cancels_old_timers_and_drops_uncommitted_ALC_staging")
    s.finish(r)


def pending_migration(s):
    r = s.new("pending-source")
    r.submit("ALC", vote(9, 6))
    r.clear(APPS, 0)
    r.dwrite(TCS_BASE, 2)
    r.batch()
    r.step(6500)
    assert r.last_clock == 7500 and r.statuses() == [DONE] * 4 + [ISSUED, DONE, ISSUED, 0]
    assert r.pair() == (9, 6) and r.pair("ACV") == (0, 0)
    path, record = save(s, r, "ALC-pending-batch")
    sub = record["sections"]["subsection"]
    s.good(sub["votes"][APPS] == [9, 6, 1, 0] and sub["dirty"] == [0] * 4 and
           sub["payload_bytes"] == 88 and sub["resource_mutable_bytes"] == 84,
           "pending_stream_has_exact_88_byte_optional_ALC_payload_after_98_rows")
    target = restore(s, path, record, "pending-target")
    s.good(target.pair() == (9, 6), "pending_ALC_vote_restored_before_device_MMIO_or_cont")
    target.monitor("cont")
    target.step(499)
    before = target.pair()
    target.step(1)
    after = target.pair()
    s.good(before == (9, 6) and after == (0, 0),
           "restored_ALC_withdrawal_occurs_at_remaining_499_plus_1_ns")
    s.good(target.statuses()[6:] == [DONE, ISSUED],
           "restored_ALC_completion_advances_to_ACV_without_restarting_batch")
    target.step(999)
    before = target.pair("ACV")
    target.step(1)
    after = target.pair("ACV")
    target.raw_read(RAM)  # Drain IRQs without triggering an RPMh MMIO update.
    s.good(before == (0, 0) and after == (0, 8) and target.irq[APPS],
           "restored_ACV_timer_and_completion_IRQ_finish_at_original_deadline")
    s.good(target.statuses() == [DONE] * 4 + [ISSUED] + [DONE] * 3 and
           target.idle(APPS, 1) == 1, "restored_eight_slot_batch_finishes_all_commands")
    s.finish(target)


def staged_migration(s):
    r = s.new("staged-source")
    r.submit("ALC", vote(7, 3))
    r.submit("ALC", vote(2, 11), drv=DISPLAY, tcs=1)
    r.submit("ALC", vote(13, 5, commit=False))
    r.submit("ALC", vote(4, 17, commit=False), drv=DISPLAY, tcs=1)
    r.submit("SH0", vote(19, 2, commit=False))
    r.submit("SH0", vote(23, 29, commit=False), drv=DISPLAY, tcs=1)
    r.dwrite(TCS_BASE, 1)
    r.dwrite(TCS_BASE, 2, DISPLAY)
    r.clear(APPS, 0)
    r.clear(DISPLAY, 1)
    assert r.pair() == (7, 11) and r.pair("SH0") == (0, 0)
    path, record = save(s, r, "ALC-staged-voters")
    sub = record["sections"]["subsection"]
    expected_words = [1] + [0] * 8 + [7, 3, 1, 0, 2, 11, 1, 0]
    expected_words += [0, 0, vote(13, 5, commit=False), vote(4, 17, commit=False)]
    expected = struct.pack(">21I4B", *expected_words, 0, 0, 1, 1)
    actual = path.read_bytes()[sub["payload_offset"]:sub["payload_offset"] + SUB_BYTES]
    s.good(actual == expected, "all_88_ALC_subsection_bytes_match_independent_per_voter_setup")
    target = restore(s, path, record, "staged-target")
    s.good(target.pair() == (7, 11) and target.pair("SH0") == (0, 0),
           "committed_votes_restore_while_staged_values_remain_unapplied")
    target.monitor("cont")
    target.submit("SH0", vote(19, 2))
    target.irq_level(APPS, True)
    target.irq_level(DISPLAY, False)
    s.good(target.pair() == (13, 11) and target.pair("SH0") == (19, 2),
           "restored_APPS_same_VCD_commit_applies_only_APPS_staging")
    target.dwrite(TCS_BASE + 8, 1)
    target.submit("SH0", vote(23, 29), drv=DISPLAY, tcs=1)
    target.irq_level(APPS, False)
    target.irq_level(DISPLAY, True)
    s.good(target.pair() == (13, 17) and target.pair("SH0") == (23, 29),
           "restored_display_same_VCD_commit_preserves_independent_votes_and_IRQ")
    target.submit("ALC", vote(valid=False))
    remaining = target.pair()
    target.submit("ALC", vote(valid=False), drv=DISPLAY, tcs=1)
    s.good(remaining == (4, 17) and target.pair() == (0, 0),
           "both_restored_voters_withdraw_independently")
    s.finish(target)
    return path, record


def rejected(s, label, path, diagnostic, *, reference=False, mutation=None):
    r = s.new("reject-" + label, incoming=True, reference=reference)
    error = None
    try:
        r.monitor("migrate-incoming", file_channels(path))
    except (AssertionError, OSError, RuntimeError) as exc:
        error = str(exc)
    code = r.process.wait(timeout=20)
    text = r.log_path.read_text(errors="replace")
    assert code == 1 and diagnostic in text, (label, code, diagnostic, text)
    assert "load of migration failed" in text and "error while loading state" in text
    assert r.cont_commands == 0 and not any(e.get("event") == "RESUME" for e in r.events)
    s.good(True, "migration_rejects_" + label,
           diagnostic=diagnostic, source_sha256=sha(path), destination_exit=code)
    s.report["rejected_migrations"].append({
        "name": label, "file": path.name, "sha256": sha(path),
        "diagnostic": diagnostic, "destination_exit": code,
        "target_never_resumed": True, "qmp_error": error, "mutation": mutation,
    })
    s.finish(r, expected=1)


def migration_rejections(s, path, record, reference_path):
    original = path.read_bytes()
    original_sha = sha(path)
    sub = record["sections"]["subsection"]
    start, payload = sub["header_offset"], sub["payload_offset"]
    end = payload + SUB_BYTES
    assert end == record["sections"]["footer_offset"]
    diagnostic = TYPE + ": BCM ALC migration profile mismatch"
    rejected(s, "ALC_file_to_reference_without_ALC", path, diagnostic, reference=True)
    rejected(s, "reference_without_subsection_to_ALC_file", reference_path, diagnostic)
    for label, changed, expected in (
            ("missing_subsection_same_database", original[:start] + original[end:], diagnostic),
            ("duplicate_subsection", original[:end] + original[start:end] + original[end:],
             TYPE + ": duplicate BCM ALC migration subsection")):
        dest = s.out / (label + ".migration")
        dest.write_bytes(changed)
        rejected(s, label, dest, expected, mutation={
            "kind": label, "source_sha256": original_sha,
            "subsection_header_offset": start, "subsection_end_offset": end,
            "source_database_digest_unchanged": True,
        })
    fields = (
        ("policy_zero", 0, 0, TYPE + ": invalid BCM ALC subsection policy"),
        ("policy_two", 0, 2, TYPE + ": invalid BCM ALC subsection policy"),
        ("vote_x_over_14_bits", 4 + APPS * 16, 0x4000, None),
        ("vote_y_over_14_bits", 8 + APPS * 16, 0x4000, None),
        ("valid_over_one", 12 + APPS * 16, 2, None),
        ("nonzero_reserved_field3", 16 + APPS * 16, 1, None),
        ("invalid_vote_with_nonzero_X_Y", 12 + APPS * 16, 0, None),
        ("staged_COMMIT_bit", 68 + APPS * 4, vote(13, 5), None),
        ("staged_reserved_bit28", 68 + APPS * 4,
         vote(13, 5, commit=False) | (1 << 28), None),
    )
    for label, offset, value, expected in fields:
        absolute = payload + offset
        before = int.from_bytes(original[absolute:absolute + 4], "big")
        assert before != value
        changed = bytearray(original)
        struct.pack_into(">I", changed, absolute, value)
        assert changed[:absolute] == original[:absolute]
        assert changed[absolute + 4:] == original[absolute + 4:]
        dest = s.out / (label + ".migration")
        dest.write_bytes(changed)
        rejected(s, label, dest, expected or
                 (TYPE + ": invalid incoming BCM state for ALC voter 2"),
                 mutation={"source_sha256": original_sha, "payload_field_offset": offset,
                           "absolute_field_offset": absolute, "field_width": 4,
                           "original_value": before, "modified_value": value,
                           "all_other_bytes_unchanged": True})
    s.good(sha(path) == original_sha, "original_staged_migration_file_unchanged_after_negative_controls")


def legacy_check(s):
    if s.args.legacy_stream is None:
        return
    path = s.args.legacy_stream
    meta = json.loads(path.with_suffix(".json").read_text())
    assert sha(path) == meta["stream_sha256"]
    assert meta["qemu_sha256"] != s.report["qemu_sha256"]
    assert meta["profile"] == "reference" and meta["clock_ns"] == 400
    assert meta["pending_resource"] == "IP0" and meta["remaining_ns"] == 600
    wire = sections(path, has_alc=False,
                    receipt_path=s.out / "actual-old-binary.sections.json")
    assert wire["main"]["payload_bytes"] == meta["main_payload_bytes"] == MAIN_BYTES
    assert wire["main"]["payload_sha256"] == meta["main_payload_sha256"]
    r = restore(s, path, {"virtual_ns": 400}, "actual-old-binary-target", reference=True)
    assert r.resource("ALC", "present") == 0 and r.resource("IP0", "vote-y") == 0
    r.monitor("cont")
    r.step(599)
    before = r.resource("IP0", "vote-y")
    r.step(1)
    after = r.resource("IP0", "vote-y")
    assert before == 0 and after == 13 and r.status() == DONE
    s.report["legacy_compatibility"] = {
        "passed": True, "source_qemu_sha256": meta["qemu_sha256"],
        "target_qemu_sha256": s.report["qemu_sha256"], "stream_sha256": sha(path),
        "real_old_binary_stream_unmodified": True, "main_version": 3,
        "main_payload_bytes": MAIN_BYTES, "ALC_subsection_absent": True,
        "before_at_999_ns": before, "after_at_1000_ns": after,
        "remaining_delay_preserved_ns": 600,
    }
    s.finish(r)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--legacy-stream", type=Path,
                        help="Optional real old-binary reference stream plus adjacent .json receipt")
    args = parser.parse_args()
    args.qemu, args.out = args.qemu.resolve(), args.out.resolve()
    if args.legacy_stream is not None:
        args.legacy_stream = args.legacy_stream.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    args.database = args.out / "synthetic-alc-db.bin"
    args.base, args.cmd_db_base, args.qom_path = 0x18200000, 0x80860000, DEVICE
    rows = make_database(args.database)
    started = time.monotonic()
    report = {
        "schema_version": 1, "suite": "RPMh file-only BCM ALC",
        "scope": "Actual QTest MMIO/IRQ and file migration; synthetic DB, no firmware or private media",
        "qemu_sha256": sha(args.qemu), "test_sha256": sha(__file__),
        "helper_sha256": {name: sha(Path(__file__).with_name(name)) for name in (
            "test_rpmh_sm8250.py", "test_rpmh_display.py", "test_rpmh_wait_mask.py",
            "test_gcc_sm8250.py", "test_gpucc_sm8250.py", "test_geni_uart.py",
            "test_geni_migration.py")},
        "database_sha256": sha(args.database), "database_rows": len(rows),
        "public_metadata_git_blob": METADATA_BLOB,
        "synthetic_change": "SH0 VCD=10 to share an independently exercised commit domain with ALC",
        "checks": [], "source_streams": [], "migrations": [], "rejected_migrations": [],
        "processes": [], "legacy_compatibility": None, "passed": False,
    }
    suite = Suite(args, args.out, report)
    try:
        ref_path, _ = reference_checks(suite)
        functional_checks(suite)
        pending_migration(suite)
        staged_path, staged_record = staged_migration(suite)
        migration_rejections(suite, staged_path, staged_record, ref_path)
        legacy_check(suite)
        report["qemu_unchanged"] = sha(args.qemu) == report["qemu_sha256"]
        report["test_unchanged"] = sha(__file__) == report["test_sha256"]
        assert report["qemu_unchanged"] and report["test_unchanged"]
        report["passed"] = True
    except BaseException:
        report["error"] = traceback.format_exc()
    finally:
        suite.cleanup()
        report["check_count"] = len(report["checks"])
        report["elapsed_seconds"] = time.monotonic() - started
        write_json(args.out / "result.json", report)
        print(json.dumps({key: report.get(key) for key in (
            "passed", "check_count", "elapsed_seconds", "qemu_sha256", "test_sha256", "error")}, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
