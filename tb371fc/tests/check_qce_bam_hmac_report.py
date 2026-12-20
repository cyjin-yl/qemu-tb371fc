#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Finite QH01 report gate. This reads receipts; it never launches QEMU."""
import argparse
import hashlib
import json
from pathlib import Path
import re

TYPE = "qcom-sm8250-qce-bam-sha256"
PROFILE, ABI, SID = 0x51483031, 0x51533031, 0x592
SCHEMA = "tb371fc-qce-bam-hmac-sha256-reference-v1"
SCOPE = ("physical_hardware_tested", "normal_guest_tested",
         "qcrypto_probe_claimed", "icc_dependency_closed")
START = ("default-off-no-key-aperture-dma-or-irq", "qs01-refuses-hmac-and-keeps-sha256")
ADMISSION = ("missing-sid-rejected", "outside-dt-sid-rejected",
             "sid-while-off-rejected", "normal-tcg-rejected",
             "qs-and-qh-mutually-exclusive", "cold-and-qh-mutually-exclusive")
VECTORS = tuple("rfc4231-" + str(n) for n in (1, 2, 3, 4, 6, 7))
FUNCTIONAL = (
    "explicit-all-zero-64-byte-key", "scatter-cross-page-real-hmac",
    "bounded-65536-byte-hmac", "all-sixteen-key-words-required",
    "status-and-be-reentry-invalidate-mask", "key-mmio-rejection-is-atomic",
    "plain-sha-empty-continuation-size-rejected", "profile-and-sid-immutable",
    "doorbell-and-disabled-pipes-do-not-run", "bad-descriptor-no-hmac-completion",
    "bypass-smmu-cannot-admit-hmac", "descriptor-unmapped-no-completion",
    "input-unmapped-no-completion", "output-readonly-no-completion",
    "output-mmio-no-completion", "late-write-keeps-prefix-but-no-completion",
    "real-gic304-mask-w1c-peer-retention", "reset-erases-key-without-dma-replay",
    "new-keys-and-fifo-wrap")
RESTORED = tuple("migration-" + k for k in ("partial-key", "prepared", "completed", "fault"))
IDENTITIES = {
    "migration-off-to-qh": (PROFILE, 0),
    "migration-qh-to-off": (0, PROFILE),
    "migration-qs-to-qh": (PROFILE, ABI),
    "migration-qh-to-qs": (ABI, PROFILE),
    "migration-qh-different-sid": (0x598, SID),
}
SUBSECTIONS = {
    "migration-key-missing-on-qh": "missing",
    "migration-key-duplicate-on-qh": "duplicate",
    "migration-key-invalid-mask-on-qh": "invalid-mask",
    "migration-key-unexpected-on-qs": "unexpected",
    "migration-key-unexpected-on-off": "unexpected",
}
MIGRATIONS = RESTORED + tuple(IDENTITIES) + tuple(SUBSECTIONS)
NAMES = (START + ADMISSION + VECTORS + FUNCTIONAL +
         tuple(n + "-without-replay" for n in RESTORED) +
         tuple(n + "-exact-section-rejected" for n in IDENTITIES) +
         tuple(n + "-rejected" for n in SUBSECTIONS))
CHILDREN = ({"default-off", "qs01-unchanged"} | set(ADMISSION + VECTORS + FUNCTIONAL) |
            {n + suffix for n in MIGRATIONS for suffix in ("-source", "-destination")})
FAILURES = (set(ADMISSION) |
            {n + "-destination" for n in tuple(IDENTITIES) + tuple(SUBSECTIONS)})


def require(condition, message):
    if not condition:
        raise ValueError("QH01 qualification: " + message)


def identity(value):
    return (type(value) is dict and set(value) == {"bytes", "sha256"} and
            type(value["bytes"]) is int and value["bytes"] > 0 and
            type(value["sha256"]) is str and
            re.fullmatch(r"[0-9a-f]{64}", value["sha256"]) is not None)


def validate(report, binary, sources, streams, cleanups):
    require(report["schema"] == SCHEMA and report["policy"] == "QH01" and
            report["all_passed"] is True and type(report["expected_checks"]) is int and
            report["expected_checks"] == len(NAMES) == 47, "schema/policy/outcome")
    checks = report["checks"]
    require(type(checks) is list and [r["name"] for r in checks] == list(NAMES) and
            all(r["passed"] is True for r in checks), "ordered checks")
    require(all(report[k] is False for k in SCOPE), "reference scope")
    require(identity(binary) and report["qemu_before"] == report["qemu_after"] == binary,
            "compiled ELF identity")
    require(set(sources) == {"test", "qs01_helpers", "transport"} and
            all(type(v) is str and re.fullmatch(r"[0-9a-f]{64}", v) for v in sources.values()) and
            report["source_identity"] == report["source_identity_after"] == sources,
            "current source identities")
    require(type(cleanups) is list and report["cleanup"] == cleanups and
            len(cleanups) == len(CHILDREN) == 61 and
            {c["fixture"] for c in cleanups} == CHILDREN, "owned child inventory/retention")
    for c in cleanups:
        wanted = int(c["fixture"] in FAILURES)
        require(c["actually_waited_and_reaped"] is True and
                type(c["exit_code"]) is int and type(c["expected_exit_code"]) is int and
                c["exit_code"] == c["expected_exit_code"] == wanted and
                c["forced_terminate"] is False and c["forced_kill"] is False and
                c["signals_to_preexisting_processes"] is False and
                type(c["counters"]["cont"]) is int and c["counters"]["cont"] == 0 and
                c["unexpected_qtest_drain_lines"] == [], "child exit/execution/cleanup")
        require(type(c["wait_calls"]) is list and c["wait_calls"] and all(
                w["called"] == "Popen.wait" and type(w["returned_exit_code"]) is int and
                w["returned_exit_code"] == wanted for w in c["wait_calls"]), "actual child wait")
        require(type(c["irq_events"]) is list and not any(
                event["action"] == "raise" for event in c["irq_events"]), "unexpected intercepted IRQ")
        if c["quit_sent"] is True:
            require(c["quit_acknowledged"] is True and c["quit_error"] is None, "QMP quit")
        else:
            require(c["quit_sent"] is False and c["quit_not_applicable"] == "already-exited",
                    "no successful quit or prior exit")
        require(type(c["drains"]) is dict and set(c["drains"]) == {"qmp", "qtest"},
                "channel drain inventory")
        for channel in c["drains"].values():
            if channel.get("not_opened") is True:
                require(wanted == 1, "successful child channel was never opened")
            else:
                require(channel["error"] is None and channel["terminal"] in ("eof", "reset") and
                        (wanted == 1 or channel["terminal"] == "eof"), "channel not fully drained")
    entries = report["migrations"]
    require(type(entries) is list and [m["name"] for m in entries] == list(MIGRATIONS) and
            set(streams) == set(MIGRATIONS), "migration inventory")
    for entry in entries:
        name = entry["name"]
        observed = streams[name]
        require(identity(observed["source"]) and identity(observed["incoming"]) and
                {"bytes": entry["bytes"], "sha256": entry["sha256"]} == observed["source"] and
                entry["migration"]["status"] == "completed", "saved stream identity/status")
        if name in RESTORED:
            require(observed["source"] == observed["incoming"] and
                    entry["incoming"]["status"] == "completed", "actual restore")
        else:
            section = entry["rejected_section"]
            require(type(entry["destination_exit"]) is int and entry["destination_exit"] == 1 and
                    type(entry["rejected_instance"]) is int and entry["rejected_instance"] >= 0 and
                    type(section) is str and (section == TYPE or section.endswith("/" + TYPE)) and
                    type(entry["stderr_sha256"]) is str and
                    re.fullmatch(r"[0-9a-f]{64}", entry["stderr_sha256"]),
                    "exact rejected device/exit/stderr")
            if name in IDENTITIES:
                expected = IDENTITIES[name]
                require(observed["source"] == observed["incoming"] and
                        type(entry["expected_destination_value"]) is int and
                        type(entry["stream_value"]) is int and
                        (entry["expected_destination_value"], entry["stream_value"]) == expected,
                        "migration identity direction")
            else:
                d = entry["authored_derivation"]
                require(d["change"] == SUBSECTIONS[name] and d["section"] == section and
                        d["instance"] == entry["rejected_instance"] and
                        d["diagnostic_fixture_only"] is True and
                        d["subsection"] == TYPE + "/hmac-key" and
                        type(d["subsection_version"]) is int and d["subsection_version"] == 1 and
                        d["subsection_payload_bytes"] == 72 and d["parent_payload_bytes"] == 176 and
                        {"bytes": d["original_bytes"], "sha256": d["original_sha256"]} == observed["source"] and
                        {"bytes": d["derived_bytes"], "sha256": d["derived_sha256"]} == observed["incoming"] and
                        d["original_sha256"] != d["derived_sha256"], "key subsection derivation")
    return {"schema": SCHEMA, "policy": "QH01", "all_passed": True,
            "checks": checks, "child_count": len(cleanups), "migration_count": len(entries),
            "qemu": binary, **{k: False for k in SCOPE}}


def file_identity(path):
    path = Path(path)
    require(not path.is_symlink() and path.is_file(), "missing/nonregular input")
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return {"bytes": path.stat().st_size, "sha256": digest}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--qemu", required=True, type=Path)
    args = parser.parse_args()
    report_identity = file_identity(args.report)
    report = json.loads(args.report.read_text())
    directory = args.report.parent
    binary = file_identity(args.qemu)
    sources = {key: file_identity(Path(__file__).with_name(name))["sha256"] for key, name in (
        ("test", "test_qce_bam_hmac_sha256_reference.py"),
        ("qs01_helpers", "test_qce_bam_sha256_reference.py"),
        ("transport", "qce_bam_test_transport.py"))}
    cleanups = []
    for path in sorted(directory.glob("*/cleanup.json")):
        file_identity(path)
        cleanups.append({"fixture": path.parent.name, **json.loads(path.read_text())})
    streams = {}
    for name in MIGRATIONS:
        source_suffix = "-original.migration" if name in SUBSECTIONS else ".migration"
        streams[name] = {"source": file_identity(directory / (name + source_suffix)),
                         "incoming": file_identity(directory / (name + ".migration"))}
    result = validate(report, binary, sources, streams, cleanups)
    require(file_identity(args.report) == report_identity and file_identity(args.qemu) == binary,
            "report/ELF changed during verification")
    result["report_sha256"] = report_identity["sha256"]
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
