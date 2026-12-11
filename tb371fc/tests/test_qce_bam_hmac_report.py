#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Authored QH01 judge fixtures; these do not execute or qualify any QEMU."""
from copy import deepcopy
import unittest

import check_qce_bam_hmac_report as gate


def fixture():
    ident = {"bytes": 1234, "sha256": "1" * 64}
    sources = {key: "2" * 64 for key in ("test", "qs01_helpers", "transport")}
    cleanups = []
    for name in sorted(gate.CHILDREN):
        fail = int(name in gate.FAILURES)
        cleanups.append({
            "fixture": name, "actually_waited_and_reaped": True,
            "exit_code": fail, "expected_exit_code": fail,
            "forced_terminate": False, "forced_kill": False,
            "signals_to_preexisting_processes": False,
            "counters": {"cont": 0}, "unexpected_qtest_drain_lines": [],
            "wait_calls": [{"called": "Popen.wait", "returned_exit_code": fail}],
            "irq_events": [], "quit_sent": not bool(fail),
            "quit_acknowledged": not bool(fail), "quit_error": None,
            "quit_not_applicable": "already-exited" if fail else None,
            "drains": {k: {"error": None, "terminal": "eof"} for k in ("qmp", "qtest")},
        })
    streams, migrations = {}, []
    for name in gate.MIGRATIONS:
        source = {"bytes": 4096, "sha256": "3" * 64}
        incoming = dict(source)
        entry = {"name": name, **source, "migration": {"status": "completed"}}
        if name in gate.RESTORED:
            entry["incoming"] = {"status": "completed"}
        else:
            entry.update({"destination_exit": 1, "rejected_instance": 0,
                          "rejected_section": "machine/device/" + gate.TYPE,
                          "stderr_sha256": "4" * 64})
            if name in gate.IDENTITIES:
                destination, original = gate.IDENTITIES[name]
                entry.update({"expected_destination_value": destination, "stream_value": original})
            else:
                change = gate.SUBSECTIONS[name]
                incoming = {"bytes": 4096 + {"missing": -113, "duplicate": 113,
                                             "invalid-mask": 0, "unexpected": 113}[change],
                            "sha256": "5" * 64}
                entry["authored_derivation"] = {
                    "change": change, "section": entry["rejected_section"], "instance": 0,
                    "section_id": 42, "subsection": gate.TYPE + "/hmac-key",
                    "subsection_version": 1, "subsection_payload_bytes": 72,
                    "parent_payload_bytes": 176, "diagnostic_fixture_only": True,
                    "original_bytes": source["bytes"], "original_sha256": source["sha256"],
                    "derived_bytes": incoming["bytes"], "derived_sha256": incoming["sha256"],
                    "unchanged_prefix_bytes": 1000, "unchanged_suffix_bytes": 2983,
                }
        streams[name] = {"source": source, "incoming": incoming}
        migrations.append(entry)
    report = {"schema": gate.SCHEMA, "policy": "QH01", "all_passed": True,
              "expected_checks": 47,
              "checks": [{"name": name, "passed": True} for name in gate.NAMES],
              "qemu_before": dict(ident), "qemu_after": dict(ident),
              "source_identity": dict(sources), "source_identity_after": dict(sources),
              "cleanup": deepcopy(cleanups), "migrations": migrations,
              **{key: False for key in gate.SCOPE}}
    return report, ident, sources, streams, cleanups


class ReportContracts(unittest.TestCase):
    def rejected(self, change):
        values = list(fixture())
        change(*values)
        with self.assertRaises((ValueError, KeyError, TypeError)):
            gate.validate(*values)

    def test_complete_authored_receipt_and_typed_scope_inventory(self):
        # Accepting this coherent fixture is a judge unit test, not runtime proof.
        result = gate.validate(*fixture())
        self.assertIs(result["all_passed"], True)
        self.assertEqual((len(result["checks"]), result["child_count"],
                          result["migration_count"]), (47, 61, 14))
        for field, value in (("all_passed", 1), ("expected_checks", True),
                             ("physical_hardware_tested", 0),
                             ("normal_guest_tested", True)):
            with self.subTest(field=field, value=value):
                self.rejected(lambda r, *_, k=field, v=value: r.__setitem__(k, v))
        self.rejected(lambda r, *_: r["checks"].pop())
        self.rejected(lambda r, *_: r["checks"].__setitem__(1, dict(r["checks"][0])))
        self.rejected(lambda r, *_: r["checks"][0].__setitem__("passed", 1))

    def test_actual_owned_child_exit_cleanup_and_no_cpu_execution(self):
        for field, value in (("exit_code", True), ("forced_kill", True),
                             ("signals_to_preexisting_processes", True),
                             ("actually_waited_and_reaped", 1)):
            def mutate(r, binary, sources, streams, cleanups, key=field, val=value):
                cleanups[0][key] = val
                r["cleanup"] = deepcopy(cleanups)
            with self.subTest(field=field):
                self.rejected(mutate)
        def resumed(r, binary, sources, streams, cleanups):
            cleanups[0]["counters"]["cont"] = 1
            r["cleanup"] = deepcopy(cleanups)
        self.rejected(resumed)
        self.rejected(lambda r, b, s, m, c: c.pop())
        def wrong_expected_refusal(r, binary, sources, streams, cleanups):
            row = next(c for c in cleanups if c["fixture"] in gate.FAILURES)
            row["exit_code"] = row["expected_exit_code"] = 0
            row["wait_calls"][0]["returned_exit_code"] = 0
            r["cleanup"] = deepcopy(cleanups)
        self.rejected(wrong_expected_refusal)
        def bad_drain(r, binary, sources, streams, cleanups):
            cleanups[0]["drains"]["qmp"]["error"] = "timeout-before-terminal-read"
            r["cleanup"] = deepcopy(cleanups)
        self.rejected(bad_drain)

    def test_native_migration_identity_and_subsection_evidence(self):
        self.rejected(lambda r, *_: r["migrations"][0]["incoming"].__setitem__("status", "failed"))
        def direction(r, *_):
            entry = next(m for m in r["migrations"] if m["name"] == "migration-off-to-qh")
            entry["expected_destination_value"], entry["stream_value"] = 0, gate.PROFILE
        self.rejected(direction)
        def unrelated(r, *_):
            entry = next(m for m in r["migrations"] if m["name"] in gate.IDENTITIES)
            entry["rejected_section"] = "unrelated-device"
        self.rejected(unrelated)
        for field, value in (("subsection_payload_bytes", 71),
                             ("diagnostic_fixture_only", 1), ("change", "other")):
            def bad_subsection(r, *_, key=field, val=value):
                entry = next(m for m in r["migrations"] if m["name"] in gate.SUBSECTIONS)
                entry["authored_derivation"][key] = val
            with self.subTest(field=field):
                self.rejected(bad_subsection)
        def changed_stream(r, binary, sources, streams, cleanups):
            streams[gate.RESTORED[0]]["incoming"] = {"bytes": 4097, "sha256": "6" * 64}
        self.rejected(changed_stream)

    def test_compiled_binary_sources_and_saved_snapshot_binding(self):
        self.rejected(lambda r, *_: r["qemu_after"].__setitem__("sha256", "9" * 64))
        self.rejected(lambda r, *_: r["source_identity_after"].__setitem__("transport", "8" * 64))
        self.rejected(lambda r, b, s, m, c: s.__setitem__("test", "7" * 64))
        self.rejected(lambda r, b, s, m, c: b.__setitem__("bytes", True))
        def original_changed(r, binary, sources, streams, cleanups):
            name = next(iter(gate.SUBSECTIONS))
            streams[name]["source"] = {"bytes": 4096, "sha256": "0" * 64}
        self.rejected(original_changed)


if __name__ == "__main__":
    unittest.main()
