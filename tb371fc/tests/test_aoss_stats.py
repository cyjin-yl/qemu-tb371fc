#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise PM statistics through real QTest MMIO, GPIO events and migration.

Input events are explicit digital-reference fixtures, not a claim of physical
CX collapse, executed AOP firmware, identified sleep modes or DDR frequencies.
"""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import time
import traceback
from types import SimpleNamespace

from test_geni_uart import Rig

if not __debug__:
    raise SystemExit("Assertions are required; do not use -O.")

PDC, RPM, DDR = 0x0b221200, 0x0c3f0048, 0x0c3f00b8
HZ = 19_200_000
ABI = 0x41535431
DEVICE = "/machine/aoss-stats"
TYPE = "qcom-aoss-stats"
EXPECTED_CHECKS = 29
PAYLOAD_BYTES = 219


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class StatsRig(Rig):
    def __init__(self, qemu, artifacts, enabled=True, incoming=False,
                 extra_args=()):
        self.artifacts = Path(artifacts)
        self.artifacts.mkdir(parents=True, exist_ok=False)
        self.sockets = Path(tempfile.mkdtemp(prefix="aoss-stats-"))
        self.transcript = (self.artifacts / "transactions.log").open("w", buffering=1)
        self.closed = False
        self.last_ns = 0
        args = SimpleNamespace(
            qemu=str(qemu), base=PDC, qom_path="/machine/uart",
            machine="tb371fc,ufs-enabled=off,gcc-boot-configured=off,"
                    "aoss-stats-reference=" + ("on" if enabled else "off"),
            extra_qemu_args=["-d", "guest_errors,unimp,invalid_mem",
                "-global", "qcom-sm8250-rpm-stats-offset.enabled-reference=on",
                "-global", "qcom-sm8250-ddr-stats-offset.enabled-reference=on",
                *extra_args])
        (self.artifacts / "configuration.json").write_text(json.dumps({
            "qemu": str(qemu), "machine": args.machine,
            "extra": args.extra_qemu_args, "incoming": incoming}, indent=2) + "\n")
        super().__init__(args, str(self.sockets), incoming)
        if not incoming:
            self.monitor("cont")

    def command(self, command):
        self.transcript.write("qtest> " + command + "\n")
        result = super().command(command)
        self.transcript.write("qtest< " + repr(result) + "\n")
        return result

    def monitor(self, command, arguments=None):
        self.transcript.write("qmp> " + json.dumps([command, arguments]) + "\n")
        result = super().monitor(command, arguments)
        self.transcript.write("qmp< " + json.dumps(result) + "\n")
        return result

    def get(self, address, size=4):
        suffix = {1: "b", 2: "w", 4: "l", 8: "q"}[size]
        return int(self.command(f"read{suffix} {address:#x}")[0], 0)

    def put(self, address, value, size=4):
        suffix = {1: "b", 2: "w", 4: "l", 8: "q"}[size]
        self.command(f"write{suffix} {address:#x} {value:#x}")

    def bytes(self, address, size):
        data = bytes.fromhex(self.command(f"read {address:#x} {size:#x}")[0][2:])
        assert len(data) == size
        return data

    def qom(self, prop):
        return self.monitor("qom-get", {"path": DEVICE, "property": prop})

    def gpio(self, name, index, level):
        self.command(f"set_irq_in {DEVICE} {name} {index} {int(level)}")

    def step(self, ns):
        self.last_ns = int(self.command(f"clock_step {ns}")[0], 0)
        return self.last_ns

    def record(self, index):
        return struct.unpack("<IIQQQ", self.bytes(RPM + 32 * index, 32))

    def profile(self, unit):
        base = PDC + 0x14 * unit
        return (self.get(base), self.get(base + 4) | self.get(base + 8) << 32)

    def reject_read(self, address, size, reason):
        before = self.log_path.stat().st_size
        self.get(address, size)
        text = self.log_path.read_text(errors="replace")[before:]
        assert TYPE + ": rejected read" in text and reason in text, text

    def reject_write(self, address, size):
        before = self.log_path.stat().st_size
        self.put(address, (1 << (size * 8)) - 1, size)
        text = self.log_path.read_text(errors="replace")[before:]
        assert TYPE + ": rejected write" in text and "read-only-records" in text, text

    def close(self):
        if self.closed:
            return
        self.closed = True
        super().close()
        if self.log_path.exists():
            shutil.copy2(self.log_path, self.artifacts / "qemu.stderr")
        self.transcript.close()
        shutil.rmtree(self.sockets)


def save_stream(rig, path):
    rig.monitor("migrate", {"uri": "file:" + str(path)})
    rig.wait_for(lambda: rig.monitor("query-migrate").get("status") == "completed",
                 "outgoing file migration", timeout=30)
    assert path.stat().st_size > 1024


def load_stream(rig, path, reject=False, diagnostic="migration reference mismatch"):
    try:
        rig.monitor("migrate-incoming", {"uri": "file:" + str(path)})
    except (AssertionError, RuntimeError, OSError):
        if not reject:
            raise
    if reject:
        rig.wait_for(lambda: rig.process.poll() is not None,
                     "incoming stream rejection", timeout=20)
        assert rig.process.returncode != 0
        rig.close()
        text = (rig.artifacts / "qemu.stderr").read_text(errors="replace")
        assert TYPE in text and diagnostic in text, text
    else:
        rig.wait_for(lambda: rig.monitor("query-migrate").get("status") == "completed",
                     "incoming file migration", timeout=30)


def payload_offset(data):
    """Require the actual complete section and footer, never VMDESC text."""
    name = TYPE.encode()
    matches = []
    pos = 0
    while True:
        pos = data.find(name, pos)
        if pos < 0:
            break
        end = pos + len(name)
        for start in range(max(6, pos - 128), pos + 1):
            length = end - start
            if data[start - 1] != length or data[start - 6] != 4:
                continue
            if data[end:end + 12] != struct.pack(">III", 0, 1, ABI):
                continue
            payload = end + 8
            footer = payload + PAYLOAD_BYTES
            if data[footer:footer + 5] != b"\x7e" + data[start - 5:start - 1]:
                continue
            matches.append(payload)
        pos = end
    assert len(matches) == 1, matches
    return matches[0]


def synchronize_test_clock(rig, source_ns):
    """The QTest stimulus clock is external to the migrated device state."""
    before = rig.qom("counter-ticks")
    external_ns = rig.last_ns
    if before < rig.qom("last-event-ticks"):
        rig.last_ns = int(rig.command(
            f"clock_set {max(source_ns, external_ns)}")[0], 0)
    after = rig.qom("counter-ticks")
    assert after >= rig.qom("last-event-ticks")
    return {"before_ticks": before, "after_ticks": after,
            "source_external_ns": source_ns, "incoming_external_ns": external_ns}


def run(args):
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=False)
    qemu = Path(args.qemu).resolve(strict=True)
    report = {"schema": "tb371fc-aoss-stats-reference-v1", "passed": False,
              "expected_checks": EXPECTED_CHECKS, "checks": [],
              "qemu": str(qemu), "qemu_sha256": digest(qemu),
              "script_sha256": digest(__file__), "migration_streams": [],
              "guest_cpu_executed": False, "firmware_executed": False,
              "physical_sleep_modes_or_ddr_frequencies_identified": False,
              "event_source": "explicit QTest GPIO reference fixtures"}
    rigs = []

    def new(name, **kwargs):
        rig = StatsRig(qemu, out / name, **kwargs)
        rigs.append(rig)
        return rig

    def check(name):
        report["checks"].append({"name": name, "passed": True})

    def stream_receipt(path, **kwargs):
        report["migration_streams"].append({"file": str(path),
            "sha256": digest(path), **kwargs})

    try:
        r = new("reference")
        assert r.qom("reference-identity") == ABI
        assert r.qom("enabled-profile") == 1
        assert r.qom("rpm-record-count") == 3
        assert r.qom("rpm-type-known-mask") == r.qom("ddr-entry-count") == 0
        assert r.get(0x0c3f0004) == 0xf0048
        assert r.get(0x0c3f001c) == 0xf00b8
        assert 0x0c300000 + r.get(0x0c3f0004) == RPM
        assert 0x0c300000 + r.get(0x0c3f001c) == DDR
        assert r.get(DDR) == 0xa1157a75 and r.get(DDR + 4) == 0
        assert r.bytes(RPM, 96) == bytes(96)
        assert all(r.profile(i) == (0, 0) for i in range(4))
        check("offsets_resolve_to_anonymous_three_records_and_empty_ddr_set")

        r.step(1_000_000_000)
        assert r.qom("counter-ticks") == HZ
        assert r.qom("last-event-ticks") == 0
        assert r.bytes(RPM, 96) == bytes(96)
        assert all(r.profile(i) == (0, 0) for i in range(4))
        check("elapsed_reference_time_alone_does_not_fabricate_events")

        for unit in range(4):
            r.step(1000)
            ticks = r.qom("counter-ticks")
            r.gpio("pdc-event", unit, 1)
            assert r.profile(unit) == (1, ticks)
        captured = [r.profile(i) for i in range(4)]
        assert r.bytes(RPM, 96) == bytes(96)
        check("four_pdc_units_latch_independent_rising_edge_timestamps")

        event = r.qom("last-event-ticks")
        r.step(1000)
        for unit in range(4):
            r.gpio("pdc-event", unit, 1)
            r.gpio("pdc-event", unit, 0)
            r.gpio("pdc-event", unit, 0)
        assert [r.profile(i) for i in range(4)] == captured
        assert r.qom("last-event-ticks") == event
        check("pdc_duplicate_high_and_falling_edges_preserve_latched_records")

        r.step(230_000_000_000)
        ticks = r.qom("counter-ticks")
        assert ticks > 0xffffffff
        r.gpio("pdc-event", 2, 1)
        assert r.profile(2) == (1, ticks)
        assert r.get(PDC + 2 * 0x14 + 8) > 0
        check("rearmed_pdc_event_exposes_full_64_bit_counter")

        entered = r.qom("counter-ticks")
        r.gpio("rpm-state", 0, 1)
        r.step(2_000_000)
        r.gpio("rpm-state", 0, 1)
        assert r.record(0) == (0, 1, entered, 0, 0)
        assert r.record(1) == r.record(2) == (0, 0, 0, 0, 0)
        check("rpm_enter_counts_once_and_active_reads_do_not_accrue_time")

        exited = r.qom("counter-ticks")
        r.gpio("rpm-state", 0, 0)
        first_duration = exited - entered
        first = (0, 1, entered, exited, first_duration)
        assert r.record(0) == first
        r.step(1_000_000)
        r.gpio("rpm-state", 0, 0)
        assert r.record(0) == first
        check("rpm_exit_adds_completed_interval_once_and_ignores_duplicate_low")

        second_entered = r.qom("counter-ticks")
        r.gpio("rpm-state", 0, 1)
        assert r.record(0)[4] == first_duration
        r.step(3_000_000)
        second_exited = r.qom("counter-ticks")
        r.gpio("rpm-state", 0, 0)
        assert r.record(0) == (0, 2, second_entered, second_exited,
                               first_duration + second_exited - second_entered)
        check("multiple_completed_intervals_accumulate_without_idle_or_live_time")

        for index in (1, 2):
            r.gpio("rpm-state", index, 1)
            start = r.qom("counter-ticks")
            r.step(index * 1_000_000)
            end = r.qom("counter-ticks")
            r.gpio("rpm-state", index, 0)
            assert r.record(index) == (0, 1, start, end, end - start)
        assert r.profile(2) == (1, ticks)
        check("rpm_records_and_pdc_events_do_not_invent_cross_block_causality")

        data = b"".join(struct.pack("<IIQQQ", *r.record(i)) for i in range(3))
        assert r.bytes(RPM, 96) == data
        for size in (1, 2, 4, 8):
            for offset in range(97 - size):
                assert r.get(RPM + offset, size) == int.from_bytes(
                    data[offset:offset + size], "little"), (offset, size)
        check("entire_rpm_payload_supports_bounded_partial_and_unaligned_reads")

        captured = [r.profile(i) for i in range(4)]
        for address, size in [(PDC, 4), (PDC + 0x44, 4),
                              (RPM, 1), (RPM + 3, 2), (RPM + 4, 4),
                              (RPM + 0x58, 8), (DDR, 4), (DDR + 4, 4)]:
            r.reject_write(address, size)
        assert r.bytes(RPM, 96) == data
        assert [r.profile(i) for i in range(4)] == captured
        assert r.get(DDR) == 0xa1157a75 and r.get(DDR + 4) == 0
        check("guest_writes_cannot_program_read_only_statistics")

        reserved = [offset for offset in range(0, 0x60, 4)
                    if offset // 0x14 >= 4 or offset % 0x14 not in (0, 4, 8)]
        for offset, size in ([(0, 1), (0, 2), (0, 8), (1, 4)] +
                             [(offset, 4) for offset in reserved]):
            r.reject_read(PDC + offset, size, "unsupported-profile-register")
        assert [r.profile(i) for i in range(4)] == captured
        check("pdc_rejects_wrong_width_alignment_and_all_reserved_ranges")

        assert r.get(DDR, 8) == 0xa1157a75
        for offset in (8, 0x10, 0x140, 0x144):
            r.reject_read(DDR + offset, 4, "absent-ddr-entry")
        check("empty_ddr_set_never_exposes_unidentified_entry_payloads")

        r.monitor("system_reset")
        r.wait_for(lambda: r.qom("last-event-ticks") == 0, "statistics reset")
        assert r.bytes(RPM, 96) == bytes(96)
        assert all(r.profile(i) == (0, 0) for i in range(4))
        assert r.qom("reference-identity") == ABI and r.get(DDR) == 0xa1157a75
        check("system_reset_clears_history_and_preserves_reference_layout")
        r.close()

        tagged = new("tagged", extra_args=[
            "-global", TYPE + ".rpm0-type=REF0", "-global", TYPE + ".rpm2-type=REF2",
            "-global", TYPE + ".counter-frequency=24000000"])
        assert tagged.qom("rpm-type-known-mask") == 5
        assert tagged.bytes(RPM, 4) == b"REF0"
        assert tagged.bytes(RPM + 32, 4) == bytes(4)
        assert tagged.bytes(RPM + 64, 4) == b"REF2"
        tagged.step(1_000_000_000)
        assert tagged.qom("counter-ticks") == 24_000_000
        tagged.monitor("system_reset")
        tagged.wait_for(lambda: tagged.qom("last-event-ticks") == 0, "tagged reset")
        assert tagged.bytes(RPM, 4) == b"REF0" and tagged.qom("rpm-type-known-mask") == 5
        tagged.close()
        check("explicit_ascii_tags_and_reference_frequency_survive_reset")

        invalid = ["rpm0-type=", "rpm0-type=ABC", "rpm0-type=ABCDE",
                   "rpm0-type=\x7fABC", "counter-frequency=0",
                   "counter-frequency=1000000001"]
        for index, value in enumerate(invalid):
            command = [str(qemu), "-machine",
                "tb371fc,ufs-enabled=off,gcc-boot-configured=off,aoss-stats-reference=on",
                "-accel", "qtest", "-m", "128M", "-display", "none",
                "-monitor", "none", "-serial", "null", "-S",
                "-global", TYPE + "." + value]
            result = subprocess.run(command, capture_output=True, timeout=15)
            (out / f"invalid-property-{index}.stderr").write_bytes(result.stderr)
            assert result.returncode != 0 and TYPE.encode() in result.stderr
            expected = b"four printable ASCII bytes" if value.startswith("rpm") else b"1..1000000000 Hz"
            assert expected in result.stderr, result.stderr
        check("invalid_tag_lengths_non_ascii_and_counter_bounds_fail_realize")

        for hz in (1, 1_000_000_000):
            boundary = new(f"frequency-{hz}", extra_args=[
                "-global", TYPE + f".counter-frequency={hz}"])
            boundary.step(1_000_000_000)
            boundary.gpio("pdc-event", 0, 1)
            assert boundary.profile(0) == (1, hz)
            boundary.close()
        check("counter_frequency_endpoints_have_exact_integer_tick_scaling")

        off = new("off", enabled=False)
        off.step(1_000_000_000)
        for unit in range(4):
            off.gpio("pdc-event", unit, 1)
        for record in range(3):
            off.gpio("rpm-state", record, 1)
            off.gpio("rpm-state", record, 0)
        assert off.qom("enabled-profile") == off.qom("last-event-ticks") == 0
        for address in (PDC, RPM, DDR):
            off.reject_read(address, 4, "reference-disabled")
        check("disabled_profile_rejects_mmio_and_ignores_event_inputs")
        offstream = out / "off.migration"
        save_stream(off, offstream)
        stream_receipt(offstream)
        off.close()

        source = new("migration-source")
        source.step(1_000_000_000)
        source.gpio("pdc-event", 0, 1)
        source.gpio("rpm-state", 0, 1)
        source.step(2_000_000)
        source.gpio("rpm-state", 0, 0)
        source.step(3_000_000)
        source.gpio("rpm-state", 0, 1)
        source.step(4_000_000)
        source.gpio("pdc-event", 3, 1)
        source_ns = source.last_ns
        active = source.record(0)
        profiles = [source.profile(i) for i in range(4)]
        stream = out / "active.migration"
        save_stream(source, stream)
        stream_receipt(stream)
        raw = stream.read_bytes()
        payload = payload_offset(raw)
        report["migration_payload"] = {"offset": payload, "bytes": PAYLOAD_BYTES,
                                       "version": 1, "config_bytes": 72}
        source.close()
        target = new("migration-target", incoming=True)
        load_stream(target, stream)
        assert target.record(0) == active
        assert [target.profile(i) for i in range(4)] == profiles
        check("actual_file_migration_preserves_active_interval_and_pdc_latches")

        report["qtest_clock_restore"] = synchronize_test_clock(target, source_ns)
        target.gpio("pdc-event", 0, 1)
        target.gpio("rpm-state", 0, 1)
        assert target.record(0) == active and target.profile(0) == profiles[0]
        target.step(5_000_000)
        end = target.qom("counter-ticks")
        target.gpio("rpm-state", 0, 0)
        assert target.record(0) == (active[0], active[1], active[2], end,
                                    active[4] + end - active[2])
        check("restored_levels_deduplicate_and_pending_interval_completes_once")

        mismatch = new("incoming-off", enabled=False, incoming=True)
        load_stream(mismatch, stream, reject=True)
        check("enabled_to_disabled_migration_is_rejected")
        mismatch = new("incoming-on", incoming=True)
        load_stream(mismatch, offstream, reject=True)
        check("disabled_to_enabled_migration_is_rejected")
        mismatch = new("incoming-tag", incoming=True, extra_args=[
            "-global", TYPE + ".rpm0-type=REF0"])
        load_stream(mismatch, stream, reject=True)
        check("reference_tags_are_migration_identity")
        mismatch = new("incoming-frequency", incoming=True, extra_args=[
            "-global", TYPE + ".counter-frequency=24000000"])
        load_stream(mismatch, stream, reject=True)
        check("reference_counter_frequency_is_migration_identity")

        def mutated(name, edits, reject=True, diagnostic="migration reference mismatch"):
            content = bytearray(raw)
            for offset, fmt, value in edits:
                struct.pack_into(">" + fmt, content, payload + offset, value)
            path = out / (name + ".migration")
            path.write_bytes(content)
            stream_receipt(path, source_file=str(stream), edits=edits)
            incoming = new(name, incoming=True)
            load_stream(incoming, path, reject=reject, diagnostic=diagnostic)
            return incoming

        config_mutations = [
            ("abi", 0, "I", ABI + 1), ("profile", 4, "I", 2),
            ("frequency", 8, "I", 0), ("rpm-count", 12, "I", 4),
            ("ddr-count", 16, "I", 1), ("tag-known", 20, "I", 8),
            ("tag-value", 24, "I", 0x52454630),
            ("base", 36, "Q", PDC + 4), ("extent", 60, "I", 0x1000)]
        for name, offset, fmt, value in config_mutations:
            mutated("bad-config-" + name, [(offset, fmt, value)])
        check("actual_stream_rejects_changed_abi_counts_labels_addresses_and_extents")

        event_ticks = struct.unpack_from(">Q", raw, payload + 211)[0]
        for name, edits in [
                ("valid", [(72, "I", 2)]), ("level", [(120, "B", 2)]),
                ("invalid-latch", [(72, "I", 0)]),
                ("future", [(88, "Q", event_ticks + 1)])]:
            mutated("bad-pdc-" + name, edits,
                    diagnostic="invalid migrated event state")
        check("actual_stream_rejects_invalid_pdc_flags_and_unbounded_latch_time")

        for name, edits in [
                ("active", [(208, "B", 2)]), ("count", [(124, "I", 0)]),
                ("accumulated", [(184, "Q", active[3] + 1)]),
                ("ordering", [(208, "B", 0)])]:
            mutated("bad-rpm-" + name, edits,
                    diagnostic="invalid migrated event state")
        check("actual_stream_rejects_invalid_rpm_activity_counts_and_time_order")

        maximum_ticks = ((1 << 63) - 1) * HZ // 1_000_000_000
        mutated("bad-event-overflow", [(211, "Q", maximum_ticks + 1)],
                diagnostic="invalid migrated event state")
        check("actual_stream_rejects_event_time_beyond_representable_virtual_clock")

        saturated = mutated("saturated-counter", [(124, "I", 0xffffffff)], reject=False)
        synchronize_test_clock(saturated, source_ns)
        saturated.step(1000)
        saturated.gpio("rpm-state", 0, 0)
        completed = saturated.record(0)
        saturated.step(1000)
        saturated.gpio("rpm-state", 0, 1)
        assert saturated.record(0)[1] == 0xffffffff
        assert saturated.record(0)[4] == completed[4]
        saturated.step(1000)
        end = saturated.qom("counter-ticks")
        entered = saturated.record(0)[2]
        saturated.gpio("rpm-state", 0, 0)
        assert saturated.record(0)[1] == 0xffffffff
        assert saturated.record(0)[4] == completed[4] + end - entered
        saturated.monitor("system_reset")
        saturated.wait_for(lambda: saturated.qom("last-event-ticks") == 0,
                           "migrated statistics reset")
        assert saturated.bytes(RPM, 96) == bytes(96)
        assert all(saturated.profile(i) == (0, 0) for i in range(4))
        check("saturated_count_never_wraps_and_migrated_history_resets_normally")

        assert len(report["checks"]) == EXPECTED_CHECKS, len(report["checks"])
        report["passed"] = True
    except BaseException:
        report["error"] = traceback.format_exc()
        raise
    finally:
        for rig in reversed(rigs):
            rig.close()
        report["qemu_unchanged"] = report["qemu_sha256"] == digest(qemu)
        report["script_unchanged"] = report["script_sha256"] == digest(__file__)
        report["passed"] = (report["passed"] and report["qemu_unchanged"]
                            and report["script_unchanged"])
        (out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    assert report["passed"]
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", required=True)
    parser.add_argument("--out", required=True)
    result = run(parser.parse_args())
    print(json.dumps({"passed": result["passed"], "checks": len(result["checks"])}))
