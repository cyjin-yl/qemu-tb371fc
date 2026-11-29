#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Actual DWC3 debug observations, endpoint ownership and file migrations.

The input pins and packets are explicit synthetic inputs. Opaque internal
BMU/LSP traces stay unsupported; this does not assert physical PIPE status.
"""
import argparse
import copy
import json
from pathlib import Path
import shutil
import struct
import tempfile
import time
import traceback

from test_usb_reference import (USBRig, CORE, PORTS, SS, GCTL, DCFG, DCTL,
                                RUN, WITNESS, actual_section, sha)
from test_geni_migration import wait_migration
from test_gcc_cpuss import file_channels

if not __debug__:
    raise SystemExit("Acceptance requires assertions; do not use -O.")

FIFO, LTSSM = 0xc160, 0xc164
MAPS = (0xc138, 0xc13c, 0xc180, 0xc184, 0xc188, 0xc18c)
LOW_MAPS = (0xc138, 0xc180, 0xc188)
UNKNOWN_DEBUG = (0xc168, 0xc16c, 0xc170, 0xc174, 0xc178, 0xc17c, 0xd050)


def state(r, port):
    selector = r.ur(FIFO, port) & 0x1ff
    r.uw(FIFO, 0, port)
    word = r.ur(LTSSM, port)
    r.uw(FIFO, selector, port)
    assert word & ~(15 << 22) == 0, hex(word)
    return word >> 22


def space(r, number, kind, port=0):
    selector = number | (kind << 5)
    r.uw(FIFO, selector, port)
    word = r.ur(FIFO, port)
    assert word & 0xffff == selector, hex(word)
    return word >> 16


def rejected(r, reg, port=0, value=None, width=4):
    before = r.log_path.stat().st_size
    address = PORTS[port] + reg
    if value is None:
        r.get(address, width)
    else:
        r.put(address, value, width)
    verb = "read" if value is None else "write"
    expected = (f"qcom-sm8250-usb: port{port} unsupported {verb} "
                f"region0 +0x{reg:x} size{width}\n")
    log = r.log_path.read_text(errors="replace")[before:]
    assert expected in log, (expected, log)


def cold_and_sparse(r, check):
    for port in range(2):
        assert state(r, port) == 4 and r.ur(FIFO, port) == 0
        check(f"port{port}-cold-disabled-not-u0")
        assert [r.ur(off, port) for off in MAPS] == [0] * 6
        for off in LOW_MAPS:
            r.uw(off, 0, port)
            rejected(r, off, port, 1)
            rejected(r, off, port, 1 << 28)
        for off in set(MAPS) - set(LOW_MAPS):
            rejected(r, off, port, 0)
        assert [r.ur(off, port) for off in MAPS] == [0] * 6
        check(f"port{port}-single-bus-port-maps-and-atomic-rejection")
        for off in UNKNOWN_DEBUG:
            rejected(r, off, port)
            rejected(r, off, port, 0)
        check(f"port{port}-opaque-traces-and-other-ip-layout-rejected")
        for off in (FIFO, LTSSM, *MAPS):
            for width in (1, 2, 8):
                rejected(r, off, port, width=width)
            rejected(r, off + 1, port)
        check(f"port{port}-aligned-word-access-only")
        r.uw(FIFO, 0x103, port)
        old = r.ur(FIFO, port)
        for value in (0x120, 0x1ff, 0x203, 0x8000):
            rejected(r, FIFO, port, value)
            assert r.ur(FIFO, port) == old
        rejected(r, LTSSM, port)  # Selector names absent port 3.
        r.uw(FIFO, 0, port)
        rejected(r, LTSSM, port, 0)
        check(f"port{port}-selector-range-and-read-only-link-state")


def link_observations(r, check):
    for port in range(2):
        status = r.phy(port, wait=False)
        assert state(r, port) == 4 and r.get(SS[port] + status) & 0x40
        r.step(999)
        assert state(r, port) == 4
        r.step(1)
        assert state(r, port) == 5
        assert not r.get(PORTS[port] + 0x450) & 1  # SS PORTSC.CCS.
        check(f"port{port}-finite-phy-then-host-rx-detect-without-peer")
        # Enabling suspend permission does not manufacture a negotiated U3.
        r.uw(0xc2c0, 1 << 17, port)
        assert state(r, port) == 5
        r.uw(0xc2c0, 0, port)
        assert state(r, port) == 5
        check(f"port{port}-suspend-permission-is-not-link-success")
        r.uw(GCTL, 2 << 12, port)
        assert state(r, port) == 4
        r.uw(DCFG, 4, port)
        r.uw(DCTL, RUN, port)
        assert state(r, port) == 5
        for pin in (0, 1):
            r.usb_pin(port, pin, True)
        assert state(r, port) == 0
        check(f"port{port}-u0-requires-explicit-peer-run-and-ready-ss")
        r.uw(DCFG, 0, port)
        assert state(r, port) == 5  # An HS peer is not an SS link.
        for value in (5, 6, 7):
            rejected(r, DCFG, port, value)
            assert r.ur(DCFG, port) == 0 and state(r, port) == 5
        check(f"port{port}-gen2-and-reserved-speed-writes-rejected-atomically")
        r.uw(DCFG, 4, port)
        assert state(r, port) == 0
        r.usb_pin(port, 1, False)
        assert state(r, port) == 5
        r.usb_pin(port, 1, True)
        assert state(r, port) == 0
        check(f"port{port}-speed-and-peer-removal-are-live-observations")
        r.gw(0xf010 + port * 0x1000, 0)
        assert state(r, port) == 4
        r.gw(0xf010 + port * 0x1000, 1)
        assert state(r, port) == 0
        r.uw(0xc2c0, 1 << 31, port)
        assert state(r, port) == 4
        r.uw(0xc2c0, 0, port)
        assert state(r, port) == 0
        r.command(f"set_irq_in /machine/usb{port} reset 2 1")
        assert state(r, port) == 4
        r.command(f"set_irq_in /machine/usb{port} reset 2 0")
        assert state(r, port) == 4
        check(f"port{port}-clock-and-reset-loss-never-leave-stale-u0")


def fifo_observations(r, check):
    for port in range(2):
        r.device(port)
        assert space(r, 3, 0, port) == 0
        r.epcmd(3, 1, p0=(64 << 3) | 4 | (15 << 17),
                p1=(7 << 8) | (3 << 25), port=port)
        r.epcmd(3, 2, p0=1, port=port)
        r.uw(0xc720, r.ur(0xc720, port) | (1 << 3), port)
        r.endpoint(2, port=port)
        r.uw(0xc33c, 0x20000123, port)
        r.uw(0xc380, 0x40000234, port)
        assert space(r, 3, 0, port) == 0x123
        assert space(r, 2, 1, port) == 0x234
        assert space(r, 2, 0, port) == 0
        assert space(r, 3, 1, port) == 0
        check(f"port{port}-fifo-depth-from-owned-endpoint-and-configured-ram")
        assert space(r, 3, 0, port) == 0x123
        before = r.ur(FIFO, port)
        r.uw(FIFO, 0xffff0000 | (before & 0x1ff), port)
        assert r.ur(FIFO, port) == before
        check(f"port{port}-space-available-is-read-only-in-rmw")
        assert space(r, 3, 2, port) == 1
        assert space(r, 2, 3, port) == 1
        assert space(r, 2, 2, port) == space(r, 3, 3, port) == 0
        address, _ = r.trb(3, port=port, length=8)
        r.start_ep(3, address, port=port)
        assert space(r, 3, 2, port) == 0
        assert space(r, 3, 0, port) == 0x123  # No speculative FIFO DMA.
        r.host(3, 8, port=port)
        assert space(r, 3, 2, port) == 1
        check(f"port{port}-request-space-tracks-real-transfer-resource")
        for kind in range(4, 9):
            for number in (0, 2, 3, 31):
                assert space(r, number, kind, port) == 0
        check(f"port{port}-synchronous-dma-does-not-invent-internal-queue-slots")
        r.gw(0xf010 + port * 0x1000, 0)
        assert space(r, 3, 0, port) == space(r, 3, 2, port) == 0
        r.gw(0xf010 + port * 0x1000, 1)
        assert space(r, 3, 0, port) == 0x123
        r.uw(GCTL, 1 << 12, port)
        assert space(r, 3, 0, port) == space(r, 3, 2, port) == 0
        check(f"port{port}-clock-off-and-host-role-have-no-gadget-queue-capacity")
    # Port-specific selectors persist independently and machine reset clears both.
    r.uw(FIFO, 0x22, 0)
    r.uw(FIFO, 0x43, 1)
    assert r.ur(FIFO, 0) & 0x1ff == 0x22
    assert r.ur(FIFO, 1) & 0x1ff == 0x43
    start = len(r.events)
    r.monitor("system_reset")
    deadline = time.monotonic() + 5
    while not any(e.get("event") == "RESET" for e in r.events[start:]):
        assert time.monotonic() < deadline
        r.monitor("query-status")
        time.sleep(0.005)
    assert all(r.ur(FIFO, p) == 0 and state(r, p) == 4 for p in range(2))
    check("selectors-independent-and-real-system-reset-clears-derived-state")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.qemu = str(args.qemu.resolve())
    args.base, args.qom_path, args.ee = CORE, "/machine/usb0", 0
    args.machine = ("tb371fc,ufs-enabled=off,gcc-boot-configured=off,"
                    "spmi-profile=reference,usb-reference=on")
    args.extra_qemu_args = ["-global", "qcom-pm8150-usb.test-pins=on",
                            "-global", "qcom-sm8250-usb.test-host=on",
                            "-d", "unimp,guest_errors"]
    args.out.mkdir(parents=True, exist_ok=False)
    before, started = sha(args.qemu), time.monotonic()
    report = {"checks": [], "processes": [], "qemu_sha256": before,
              "test_sha256": sha(__file__), "guest_cpu_executed": False,
              "physical_usb_attested": False, "android_boot_passed": False}
    checks, rigs = report["checks"], []
    runtime = tempfile.TemporaryDirectory(prefix="usbdbg-")

    def check(name, **detail):
        item = {"name": name, "passed": True, **detail}
        checks.append(item)
        print(json.dumps(item), flush=True)

    def new(name, incoming=False):
        rig = USBRig(copy.copy(args), Path(runtime.name) / name, incoming=incoming)
        rigs.append((name, rig))
        return rig

    def close(name, rig, expected=0):
        if rig.process.poll() is None:
            rig.monitor("quit")
        code = rig.process.wait(timeout=15)
        rig.close()
        report["processes"].append({"name": name, "returncode": code})
        assert code == expected, (name, code, expected)

    try:
        for test in (cold_and_sparse, link_observations, fifo_observations):
            r = new(test.__name__)
            test(r, check)
            close(test.__name__, r)

        source = new("source")
        for port in range(2):
            source.device(port)
            source.phy(port)
            source.uw(DCFG, 4, port)
            source.endpoint(2, port=port)
            source.endpoint(3, port=port)
            source.uw(0xc300, 0x123 + port, port)
            source.uw(0xc380, 0x234 + port, port)
        address, _ = source.trb(3, length=8)
        source.start_ep(3, address)
        assert space(source, 3, 2, 0) == 0
        assert space(source, 2, 1, 1) == 0x235
        now = source.last_clock
        source.put(WITNESS, 0x44424737)
        source.monitor("stop")
        stream = args.out / "debug.migration"
        source.monitor("migrate", file_channels(stream))
        assert wait_migration(source)["status"] == "completed"
        raw = stream.read_bytes()
        sections = [actual_section(raw, "qcom-sm8250-usb", p) for p in range(2)]
        target = new("receiver", incoming=True)
        target.command(f"clock_set {now}")
        target.monitor("migrate-incoming", file_channels(stream))
        assert wait_migration(target)["status"] == "completed"
        assert not target.monitor("query-status")["running"]
        assert target.get(WITNESS) == 0x44424737
        assert target.ur(FIFO, 0) == 0x43
        assert target.ur(FIFO, 1) == (0x235 << 16) | 0x22
        assert all(state(target, p) == 0 for p in range(2))
        check("real-file-migration-preserves-selectors-owned-transfer-and-derived-link",
              sections=sections)
        target.monitor("cont")
        target.host(3, 8)
        assert space(target, 3, 2) == 1
        assert space(target, 3, 0) == 0x123
        check("migrated-owned-transfer-completes-and-releases-request-slot")
        close("receiver", target)
        close("source", source)
        mutations = [("reserved-selector", FIFO, 0x200),
                     ("unknown-queue-type", FIFO, 9 << 5),
                     ("stored-read-only-space", FIFO, 1 << 16),
                     ("forged-link-status", LTSSM, 1 << 22)]
        mutations += [(f"port-map-{off:x}", off, 1) for off in MAPS]
        mutations += [(f"unsupported-speed-{value}", DCFG, value)
                      for value in (5, 6, 7)]
        for index, (name, reg, value) in enumerate(mutations):
            port = index % 2
            changed = bytearray(raw)
            struct.pack_into(">I", changed,
                             sections[port]["offset"] + 24 + reg - 0xc100, value)
            path = args.out / (name + ".migration")
            path.write_bytes(changed)
            r = new(name, incoming=True)
            r.command(f"clock_set {now}")
            try:
                r.monitor("migrate-incoming", file_channels(path))
            except (AssertionError, RuntimeError, OSError):
                pass
            assert r.process.wait(timeout=15) == 1
            for line in r.qmpfile:
                event = json.loads(line)
                if "event" in event:
                    r.events.append(event)
            assert not any(e.get("event") == "RESUME" for e in r.events)
            diagnostic = ("unsupported migrated device speed" if reg == DCFG else
                          "invalid migrated debug selector or port map")
            assert diagnostic in r.log_path.read_text()
            close(name, r, expected=1)
            check("reject-corrupt-" + name, port=port, no_resume=True)
    except Exception:
        report["error"] = traceback.format_exc()
    finally:
        for name, rig in rigs:
            rig.close()
            dest = args.out / name
            dest.mkdir(exist_ok=True)
            for p in rig.directory.iterdir():
                if p.is_file() and not p.is_symlink():
                    shutil.copy2(p, dest / p.name)
        runtime.cleanup()
    report["expected_checks"] = 48
    report["elapsed_seconds"] = round(time.monotonic() - started, 6)
    report["binary_unchanged"] = sha(args.qemu) == before
    report["passed"] = ("error" not in report and report["binary_unchanged"] and
                        len(checks) == report["expected_checks"] and
                        all(c["passed"] for c in checks))
    (args.out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report), flush=True)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
