#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the explicit absent-SPU SPSS probe contract in compiled QEMU.

All MMIO and migration operations use actual QTest/QMP.  The firmware selection
calculation follows the pinned vendor source; it is not execution of that driver,
secure firmware, an OEM fuse measurement, CMAC authentication or Android boot.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import struct
import time
import traceback
from types import SimpleNamespace

from qce_bam_test_transport import Rig, file_channels, put_json, sha, verify_cleanup

if not __debug__:
    raise SystemExit("Acceptance requires assertions; do not use -O.")

TYPE = "qcom-sm8250-spss-utils"
DEVICE = "/machine/spss-utils"
CONFIG = "tb371fc/spss-emulation-reference-config"
MACHINE = "tb371fc,ufs-enabled=off,gcc-boot-configured=off"
PROFILE = "spss-emulation-reference"
IDENTITY = 0x53505531
BASES = (0x00780234, 0x007801E8, 0x00780218, 0x01FC8004)
VALUES = (0, 0, 0, 1)
BANKS = ("config-mode", "iar-enable", "iar-state", "emulation-type")
PAYLOAD = struct.pack(">4I4Q4I", 1, IDENTITY, 4, 4, *BASES, *VALUES)
UINT_PROPERTIES = {
    "enabled-profile": 1, "reference-identity": IDENTITY,
    "register-count": 4, "register-bytes": 4, "mapped-bytes": 16,
    "vmstate-bytes": 64, "config-mode-word": 0, "iar-enabled-word": 0,
    "iar-state-word": 0, "emulation-type-word": 1,
    "irq-output-count": 0, "timer-count": 0,
}
FALSE_PROPERTIES = (
    "secure-processor-present", "physical-fuse-capture",
    "firmware-execution-modeled", "pas-modeled", "cmac-modeled",
    "ready-modeled", "debug-registers-modeled",
)
CORRUPT = (
    ("profile", 0, 4, 0), ("identity", 4, 4, IDENTITY ^ 1),
    ("count", 8, 4, 5), ("width", 12, 4, 8),
    ("base", 16, 8, BASES[0] + 4), ("mode-word", 48, 4, 1 << 27),
    ("spu-present", 60, 4, 5),
)
EXPECTED_NAMES = (
    "default-off-unmapped", "explicit-off-unmapped", "invalid-profile-rejected",
    "four-exact-read-only-leaves", "source-probe-sequence-selects-nospss",
    "repeat-reads-and-getters-are-pure", "no-secure-execution-or-measurement-claims",
    "all-write-widths-rejected", "narrow-contained-reads-rejected",
    "unaligned-and-crossing-reads-rejected", "surrounding-words-unmapped",
    "debug-registers-unmodeled", "runtime-properties-immutable",
    "reset-preserves-reference-inputs", "irq-mask-remains-independent",
    "absent-file-migration", "off-file-migration",
    "off-to-absent-rejected", "absent-to-off-rejected",
    *(f"corrupt-{name}-rejected" for name, *_ in CORRUPT),
    "candidate-and-fixtures-unchanged", "owned-children-reaped-without-resume",
)


def qom(rig, prop, path=DEVICE):
    return rig.monitor("qom-get", {"path": path, "property": prop})


def snapshot(rig):
    result = {name: qom(rig, name) for name in UINT_PROPERTIES}
    result.update({name: qom(rig, name) for name in FALSE_PROPERTIES})
    assert {k: result[k] for k in UINT_PROPERTIES} == UINT_PROPERTIES, result
    assert all(result[k] is False for k in FALSE_PROPERTIES), result
    assert qom(rig, "enabled-reference") is True
    return result


def read_word(rig, address):
    return int(rig.qt(f"readl {address:#x}")[0], 0)


def read_words(rig):
    before = rig.stderr()
    values = tuple(read_word(rig, address) for address in BASES)
    assert values == VALUES, values
    assert rig.stderr() == before, "An allowed read produced a rejection diagnostic"
    return values


def core_errors(text):
    return [(op, int(address, 16), int(size), region, reason)
            for op, address, size, region, reason in re.findall(
                r"Invalid (read|write) at addr 0x([0-9a-fA-F]+), size ([0-9]+), "
                r"region '([^']+)', reason: (.+)", text)]


def mappings(rig, enabled):
    text = rig.monitor("human-monitor-command", {"command-line": "info mtree -f"})
    (rig.directory / "active-memory-map.txt").write_text(text)
    found = {(int(start, 16), int(end, 16), name)
             for start, end, name in re.findall(
                 r"([0-9a-fA-F]+)-([0-9a-fA-F]+) .*: (" +
                 re.escape(TYPE) + r"[^\s]*)(?:\s|$)", text)}
    expected = {(base, base + 3, TYPE + "." + name)
                for base, name in zip(BASES, BANKS)} if enabled else set()
    assert found == expected, (found, expected)
    children = rig.monitor("qom-list", {"path": "/machine"})
    assert any(row["name"] == "spss-utils" for row in children) == enabled
    return sorted(found)


def unmapped(rig, address, width="l"):
    before = rig.stderr()
    reply = rig.qt(f"read{width} {address:#x}")
    text = rig.stderr()[len(before):]
    size = {"b": 1, "w": 2, "l": 4}[width]
    assert core_errors(text) == [("read", address, size, "(null)", "rejected")], text
    assert TYPE + ": rejected" not in text
    return {"address": hex(address), "bytes": size, "diagnostic": text.strip(),
            "protocol_reply": reply, "qtest_reply_is_memtx_status": False}


def section(raw, suffix, payload):
    """Match a complete FULL section, its instance/version, bytes and footer."""
    assert raw[:8] == b"QEVM\x00\x00\x00\x03"
    matches = []
    needle, pos = suffix.encode(), 0
    while (at := raw.find(needle, pos)) >= 0:
        end = at + len(needle)
        for start in range(max(6, at - 255), at + 1):
            length = end - start
            if not 0 < length <= 255:
                continue
            if raw[start - 1] != length or raw[start - 6] != 4:
                continue
            if b"\x00" in raw[start:end]:
                continue
            body = end + 8
            if raw[end:body] != struct.pack(">II", 0, 1):
                continue
            footer = body + len(payload)
            if raw[footer:footer + 5] != b"\x7e" + raw[start - 5:start - 1]:
                continue
            matches.append(body)
        pos = end
    assert len(matches) == 1, (suffix, matches)
    offset = matches[0]
    assert raw[offset:offset + len(payload)] == payload, suffix
    return {"name_suffix": suffix, "payload_offset": offset,
            "payload_bytes": len(payload), "payload_hex": payload.hex(),
            "version": 1, "instance": 0, "full_section_and_footer_verified": True}


def irq_mask_state(rig):
    return {name: qom(rig, name, "/machine/spss-irq-mask")
            for name in ("enabled-profile", "mask-known", "programmed", "mask-value")}


def no_resume(rig):
    events = list(rig.events)
    cleanup = json.loads((rig.directory / "cleanup.json").read_text())
    drained = bytes.fromhex(cleanup["drains"]["qmp"].get("drain_hex", ""))
    for line in drained.decode().splitlines():
        if line.strip():
            message = json.loads(line)
            if "event" in message:
                events.append(message)
    assert not any(event.get("event") == "RESUME" for event in events), events
    assert cleanup["counters"]["cont"] == cleanup["counters"]["ram"] == 0
    return events


def run(args):
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    qemu = args.qemu.resolve(strict=True)
    inputs = (Path(__file__), Path(__file__).with_name("qce_bam_test_transport.py"))
    report = {
        "schema": "tb371fc-spss-utils-reference-v1", "passed": False,
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "expected_checks": len(EXPECTED_NAMES), "checks": [],
        "qemu": str(qemu), "qemu_sha256": sha(qemu),
        "test_inputs": {str(path): sha(path) for path in inputs},
        "scope": __doc__, "private_inputs_used": False,
        "guest_cpu_executed": False, "native_driver_executed": False,
        "physical_fuses_measured": False, "secure_firmware_executed": False,
        "qtest_memtx_status_observed": False, "migrations": [], "rejections": [],
        "access_rejections": [], "probe_reads": [],
    }
    live = None
    rigs = []
    started = time.monotonic()

    def check(name, detail=None):
        assert name == EXPECTED_NAMES[len(report["checks"])], name
        row = {"name": name, "passed": True}
        if detail is not None:
            row["detail"] = detail
        report["checks"].append(row)

    def start(name, profile="absent", *, incoming=False, invalid=False):
        nonlocal live
        assert live is None
        machine = MACHINE
        if profile is not None:
            machine += "," + PROFILE + "=" + profile
        params = SimpleNamespace(qemu=str(qemu), machine=machine)
        live = Rig(params, out / name, incoming=incoming,
                   expect_realize_failure=invalid)
        rigs.append(live)
        return live

    def close():
        nonlocal live
        if live is not None:
            rig, live = live, None
            rig.close()

    def save(rig, name, enabled):
        path = out / (name + ".migration")
        assert not rig.monitor("query-status")["running"]
        rig.monitor("migrate", file_channels(path))
        result = rig.migrate_wait()
        assert rig.monitor("query-status")["status"] == "postmigrate"
        raw = path.read_bytes()
        config = section(raw, CONFIG, struct.pack(">I", int(enabled)))
        model = section(raw, TYPE, PAYLOAD) if enabled else None
        receipt = {"file": path.name, "sha256": sha(path), "bytes": len(raw),
                   "query_migrate": result, "config_section": config,
                   "model_section": model}
        report["migrations"].append(receipt)
        put_json(Path(str(path) + ".section.json"), receipt)
        return path, model

    def receive(name, path, profile, diagnostic):
        rig = start(name, profile, incoming=True)
        rig.expected_exit = 1
        error = None
        try:
            rig.monitor("migrate-incoming", file_channels(path))
        except (AssertionError, OSError, EOFError, TimeoutError) as exc:
            error = f"{type(exc).__name__}: {exc}"
        code = rig.wait_exit(30)
        text = rig.stderr()
        assert code == 1 and diagnostic in text, text
        assert "load of migration failed" in text.lower(), text
        assert rig.count["memory"] == rig.count["cont"] == 0
        close()
        events = no_resume(rig)
        row = {"name": name, "stream_sha256": sha(path), "exit_code": code,
               "specific_diagnostic": diagnostic, "qmp_error": error,
               "no_resume_after_qmp_drain": True, "events": events,
               "stderr_sha256": sha(rig.directory / "qemu.stderr")}
        report["rejections"].append(row)
        return text

    try:
        for name, profile in (("default-off", None), ("explicit-off", "off")):
            r = start(name, profile)
            assert qom(r, PROFILE, "/machine") == "off"
            mapping = mappings(r, False)
            holes = [unmapped(r, address) for address in BASES]
            check(name + "-unmapped", {"mapping": mapping, "reads": holes})
            close()

        invalids = []
        for profile in ("on", "present"):
            r = start("invalid-" + profile, profile, invalid=True)
            assert r.process.returncode == 1 and PROFILE in r.stderr(), r.stderr()
            invalids.append({"profile": profile, "exit_code": r.process.returncode,
                             "stderr": r.stderr()})
            close()
        check("invalid-profile-rejected", invalids)

        r = start("absent-source")
        assert qom(r, PROFILE, "/machine") == "absent"
        before = snapshot(r)
        mask_before = irq_mask_state(r)
        assert mask_before["enabled-profile"] == 0
        check("four-exact-read-only-leaves", mappings(r, True))

        # This is the vendor's source-defined MMIO order, including fuse1/fuse2
        # aliasing the same word. It does not run the kernel or emulate sysfs.
        probe = [read_word(r, address) for address in
                 (BASES[0], BASES[0], BASES[3], BASES[1], BASES[2])]
        report["probe_reads"] = [{"address": hex(address), "value": value}
            for address, value in zip(
                (BASES[0], BASES[0], BASES[3], BASES[1], BASES[2]), probe)]
        first, second, emulation, iar_enable, iar_state = probe
        fuse_mode = ("d" if first & (1 << 27) and second & (1 << 26) else
                     "t" if first & (1 << 27) or second & (1 << 26) else "p")
        final_mode = "z" if emulation & 3 and not emulation & 4 else fuse_mode
        assert final_mode == "z" and not iar_enable & (1 << 10)
        assert (iar_state >> 1) & 7 == 0
        check("source-probe-sequence-selects-nospss",
              {"temporary_fuse_selection": fuse_mode, "final_mode": final_mode,
               "source_firmware_name": "nospss", "kernel_executed": False})

        text = r.stderr()
        for _ in range(3):
            assert read_words(r) == VALUES and snapshot(r) == before
        assert r.stderr() == text
        check("repeat-reads-and-getters-are-pure")
        assert all(qom(r, name) is False for name in FALSE_PROPERTIES)
        check("no-secure-execution-or-measurement-claims")

        for index, base in enumerate(BASES):
            for width in ("b", "w", "l", "q"):
                old = r.stderr()
                value = (1 << ({"b": 1, "w": 2, "l": 4, "q": 8}[width] * 8)) - 1
                command = f"write{width} {base:#x} {value:#x}"
                r.qt(command)
                text = r.stderr()[len(old):]
                assert TYPE + ": rejected write" in text
                assert "read-only-reference" in text, text
                assert read_words(r) == VALUES and snapshot(r) == before
                report["access_rejections"].append(
                    {"command": command, "diagnostic": text.strip()})
        check("all-write-widths-rejected")

        for index, base in enumerate(BASES):
            for width, size in (("b", 1), ("w", 2)):
                for offset in range(5 - size):
                    old = r.stderr()
                    command = f"read{width} {base + offset:#x}"
                    r.qt(command)
                    text = r.stderr()[len(old):]
                    expected = (f"{TYPE}: rejected read word={index} "
                                f"offset={offset:#x} size={size} "
                                "(aligned-word-required)")
                    assert text.strip() == expected, (command, text)
                    assert read_words(r) == VALUES
                    report["access_rejections"].append(
                        {"command": command, "diagnostic": text.strip()})
        check("narrow-contained-reads-rejected")

        for index, base in enumerate(BASES):
            for width, offset in (("l", 1), ("l", 2), ("l", 3), ("q", 0)):
                old = r.stderr()
                command = f"read{width} {base + offset:#x}"
                r.qt(command)
                text = r.stderr()[len(old):]
                size = {"l": 4, "q": 8}[width]
                whole = (f"{TYPE}: rejected read word={index} "
                         f"offset={offset:#x} size={size} (aligned-word-required)")
                if text.strip() == whole:
                    # Some dispatch paths pass the whole crossing operation
                    # to the starting region. Require that exact rejection.
                    dispatch = "whole-operation-rejected-by-device"
                else:
                    # Other paths split at the region boundary. Require an
                    # actual outside-byte error, not QTest's OK/error bytes.
                    errors = core_errors(text)
                    assert errors and all(
                        row[0] == "read" and row[3:] == ("(null)", "rejected")
                        and base + 4 <= row[1] < base + offset + size
                        for row in errors), text
                    model = [line for line in text.splitlines()
                             if line.startswith(TYPE + ":")]
                    for line in model:
                        match = re.fullmatch(
                            re.escape(TYPE) + rf": rejected read word={index} "
                            r"offset=0x([0-9a-f]+) size=([0-9]+) "
                            r"\(aligned-word-required\)", line)
                        assert match, line
                        part_offset, part_size = int(match[1], 16), int(match[2])
                        assert 0 <= part_offset < 4 and 1 <= part_size <= 8
                        assert part_offset or part_size != 4, line
                    assert len(text.splitlines()) == len(errors) + len(model), text
                    dispatch = "split-operation-rejected-outside-region"
                assert read_words(r) == VALUES and snapshot(r) == before
                report["access_rejections"].append(
                    {"command": command, "diagnostic": text.strip(),
                     "dispatch": dispatch, "return_bytes_not_an_oracle": True})
        check("unaligned-and-crossing-reads-rejected")
        check("surrounding-words-unmapped",
              [unmapped(r, base + delta) for base in BASES for delta in (-4, 4)])
        check("debug-registers-unmodeled",
              [unmapped(r, address) for address in (0x01886020, 0x01886024)])

        for path, prop, value in (
            (DEVICE, "enabled-reference", False),
            (DEVICE, "config-mode-word", 1 << 27),
            (DEVICE, "emulation-type-word", 5),
            ("/machine", PROFILE, "off"),
        ):
            reply = r.raw_monitor("qom-set", {"path": path, "property": prop,
                                             "value": value})
            assert reply.get("error", {}).get("class") == "GenericError", reply
            assert prop in reply["error"]["desc"], reply
            assert snapshot(r) == before and read_words(r) == VALUES
        assert qom(r, PROFILE, "/machine") == "absent"
        check("runtime-properties-immutable")
        event_start = len(r.events)
        r.monitor("system_reset")
        deadline = time.monotonic() + 5
        while not any(event.get("event") == "RESET" for event in r.events[event_start:]):
            assert time.monotonic() < deadline, "RESET event was not observed"
            r.monitor("query-status")
            time.sleep(0.005)
        assert snapshot(r) == before and read_words(r) == VALUES
        check("reset-preserves-reference-inputs", {"reset_event_observed": True})
        assert irq_mask_state(r) == mask_before
        check("irq-mask-remains-independent", mask_before)

        on_stream, on_section = save(r, "absent", True)
        close()
        r = start("absent-receiver", incoming=True)
        r.monitor("migrate-incoming", file_channels(on_stream))
        result = r.migrate_wait()
        assert not r.monitor("query-status")["running"]
        assert snapshot(r) == before and read_words(r) == VALUES
        assert mappings(r, True)
        report["migrations"].append({"name": "absent-receiver",
                                     "query_migrate": result})
        check("absent-file-migration")
        close()

        r = start("off-source", "off")
        off_stream, _ = save(r, "off", False)
        close()
        r = start("off-receiver", "off", incoming=True)
        r.monitor("migrate-incoming", file_channels(off_stream))
        result = r.migrate_wait()
        assert not r.monitor("query-status")["running"]
        assert mappings(r, False) == []
        assert qom(r, PROFILE, "/machine") == "off"
        report["migrations"].append({"name": "off-receiver",
                                     "query_migrate": result})
        check("off-file-migration")
        close()

        for name, path, profile in (
            ("off-to-absent", off_stream, "absent"),
            ("absent-to-off", on_stream, "off"),
        ):
            text = receive(name, path, profile, CONFIG)
            assert "0 != 1" in text or "1 != 0" in text, text
            check(name + "-rejected")

        original = on_stream.read_bytes()
        offset = on_section["payload_offset"]
        for name, relative, size, value in CORRUPT:
            data = bytearray(original)
            replacement = value.to_bytes(size, "big")
            assert data[offset + relative:offset + relative + size] != replacement
            data[offset + relative:offset + relative + size] = replacement
            path = out / ("corrupt-" + name + ".migration")
            path.write_bytes(data)
            assert len(data) == len(original)
            assert data[:offset + relative] == original[:offset + relative]
            assert data[offset + relative + size:] == original[offset + relative + size:]
            receive("corrupt-" + name, path, "absent",
                    TYPE + ": incompatible reference profile, layout or values")
            check("corrupt-" + name + "-rejected",
                  {"offset": relative, "bytes": size, "new_value": hex(value)})

        assert sha(qemu) == report["qemu_sha256"]
        assert {str(path): sha(path) for path in inputs} == report["test_inputs"]
        check("candidate-and-fixtures-unchanged")
        report["cleanup"] = verify_cleanup(out)
        assert len(report["cleanup"]) == len(rigs)
        for rig in rigs:
            no_resume(rig)
        check("owned-children-reaped-without-resume")
        assert [row["name"] for row in report["checks"]] == list(EXPECTED_NAMES)
        report["passed"] = True
    except Exception:
        report["error"] = traceback.format_exc()
    finally:
        close()
        report["seconds"] = round(time.monotonic() - started, 3)
        report["completed_utc"] = datetime.now(timezone.utc).isoformat()
        put_json(out / "result.json", report)
        print(json.dumps({"passed": report["passed"],
                          "checks": len(report["checks"]),
                          "expected_checks": len(EXPECTED_NAMES),
                          "error": report.get("error")}))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    raise SystemExit(run(parser.parse_args()))
