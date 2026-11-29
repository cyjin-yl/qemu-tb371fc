#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Exercise real VMState rejection of PCIe states unreachable via reset/power.

The source snapshot is produced by QEMU. Five minimal field mutations are
applied only to the bound PCIe0 version-1 section; the untouched snapshot
must load. The old v2 model is expected to accept the malformed states;
the invariant-hardened v3 model must reject them with a PCIe load error.
"""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import time
import traceback

from test_pcie_empty_reference import PCIeRig, PORTS, sha
from test_geni_migration import wait_migration

if not __debug__:
    raise SystemExit("Assertions required")


def channels(path):
    return {"channels": [{"channel-type": "main",
                          "addr": {"transport": "file",
                                   "filename": str(path), "offset": 0}}]}


def locate_pcie0(raw):
    assert raw[:8] == b"QEVM" + struct.pack(">I", 3)
    name = b"qcom-sm8250-pcie-empty"
    matches = []
    position = 0
    while True:
        position = raw.find(name, position)
        if position < 0:
            break
        end = position + len(name)
        for length in range(len(name), 256):
            start = end - length
            if start < 6 or end + 800 > len(raw):
                continue
            full = bytes(raw[start:end])
            if (raw[start - 1] != length or raw[start - 6] not in (1, 4) or
                not (full == name or full.endswith(b"/" + name)) or
                not all(32 <= value < 127 for value in full)):
                continue
            instance, version = struct.unpack_from(">II", raw, end)
            if version != 1:
                continue
            payload = end + 8
            port = struct.unpack_from(">I", raw, payload)[0]
            if port == 0:
                matches.append((payload, full.decode(), instance))
        position = end
    assert len(matches) == 1, matches
    payload, name, instance = matches[0]
    assert struct.unpack_from(">I", raw, payload + 100)[0] == 3
    assert raw[payload + 644:payload + 644 + 99] == bytes([1]) * 99
    assert raw[payload + 743:payload + 780] == bytes(37)
    assert struct.unpack_from(">q", raw, payload + 780)[0] == -1
    assert raw[payload + 788:payload + 792] == bytes([0, 0, 1, 1])
    return payload, name, instance


def mutations(snapshot, out):
    original = snapshot.read_bytes()
    payload, section, instance = locate_pcie0(original)
    result = []
    specs = [
        ("power_off_retains_calibration", {790: 0, 791: 0}, {}),
        ("phy_reset_retains_calibration", {789: 1, 791: 0}, {}),
        ("unwritten_word_has_value", {644 + 20: 0, 791: 0}, {}),
        ("core_reset_retains_control", {788: 1, 791: 0}, {4: 0x365e}),
        ("qualified_without_ready_or_deadline", {791: 0}, {}),
    ]
    assert struct.unpack_from(">I", original, payload + 100 + 20 * 4)[0] != 0
    for name, byte_changes, word_changes in specs:
        raw = bytearray(original)
        allowed = set()
        for offset, value in byte_changes.items():
            raw[payload + offset] = value
            allowed.add(payload + offset)
        for offset, value in word_changes.items():
            struct.pack_into(">I", raw, payload + offset, value)
            allowed.update(range(payload + offset, payload + offset + 4))
        changed = {i for i, (a, b) in enumerate(zip(raw, original)) if a != b}
        assert changed and changed <= allowed and len(raw) == len(original)
        path = out / (name + ".migration")
        path.write_bytes(raw)
        result.append({"name": name, "snapshot": str(path),
                       "sha256": sha(path), "changed_offsets": sorted(changed),
                       "section": section, "instance": instance,
                       "payload_offset": payload})
    return result


def load_one(args, path, directory, expected_reject, name, clock):
    r = None
    result = {"name": name, "expected_reject": expected_reject, "passed": False}
    try:
        r = PCIeRig(args, directory, incoming=True)
        r.command(f"clock_set {clock}")
        error = None
        try:
            r.monitor("migrate-incoming", channels(path))
            wait_migration(r, timeout=10)
        except Exception as exc:
            error = repr(exc)
        if expected_reject:
            if r.process.poll() is None and error:
                try:
                    r.process.wait(timeout=3)
                except Exception:
                    pass
            log = r.log_path.read_text()
            result["migration_error"] = error
            result["stderr"] = log[-3000:]
            assert error, "malformed state unexpectedly loaded"
            assert ("qcom-sm8250-pcie-empty" in log and
                    ("Invalid argument" in log or "Failed to load" in log)), log
        else:
            assert error is None, error
            result["loaded"] = True
            if name == "normal_snapshot":
                assert r.qom(0, "phy-qualified") and r.status(0) == 0
            elif name == "power_off_retains_calibration":
                # No PHY programming is sent after load. Old v2 resurrects it
                # solely from the externally restored power input.
                r.command("set_irq_in /machine/pcie0 power 0 1")
                r.monitor("cont")
                r.step(1000)
                assert r.qom(0, "phy-qualified")
                result["resurrected_without_programming"] = True
        result["passed"] = True
    except Exception:
        result["error"] = traceback.format_exc()
    finally:
        if r is not None:
            r.close()
            result["qemu_returncode"] = r.process.returncode
            result["child_reaped"] = r.process.poll() is not None
            result["passed"] &= result["child_reaped"]
            if not expected_reject:
                result["passed"] &= r.process.returncode == 0
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--qemu", type=Path, required=True)
    ap.add_argument("--capture", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--expect-accept", action="store_true")
    mode.add_argument("--expect-reject", action="store_true")
    args = ap.parse_args()
    args.qemu = str(args.qemu.resolve())
    args.capture = json.loads(args.capture.read_text())
    args.out.mkdir(parents=True, exist_ok=False)
    args.base, args.qom_path = 0x100000, "/machine/gcc"
    args.machine = "tb371fc,ufs-enabled=off,gcc-boot-configured=off,pcie-empty-reference=on"
    report = {"binary_sha256": sha(args.qemu), "script_sha256": sha(__file__),
              "expected_malformed_behavior": "reject" if args.expect_reject else "accept",
              "passed": False, "checks": [], "guest_cpu_executed": False}
    src = None
    try:
        src = PCIeRig(args, args.out / "src")
        src.setup(0)
        src.qualify(0)
        src.monitor("stop")
        clock = src.last_clock
        snapshot = args.out / "normal.migration"
        src.monitor("migrate", channels(snapshot))
        assert wait_migration(src)["status"] == "completed"
        src.close()
        assert src.process.returncode == 0
        src = None
        report["normal_snapshot_sha256"] = sha(snapshot)
        cases = mutations(snapshot, args.out)
        report["mutations"] = cases
        report["checks"].append(load_one(args, snapshot, args.out / "normal",
                                        False, "normal_snapshot", clock))
        for index, item in enumerate(cases):
            check = load_one(args, Path(item["snapshot"]), args.out / f"bad{index}",
                             args.expect_reject, item["name"], clock)
            report["checks"].append(check)
            print(json.dumps(check), flush=True)
        report["binary_unchanged"] = report["binary_sha256"] == sha(args.qemu)
        report["passed"] = report["binary_unchanged"] and all(x["passed"] for x in report["checks"])
    except Exception:
        report["error"] = traceback.format_exc()
    finally:
        if src is not None:
            src.close()
        (args.out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps(report), flush=True)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
