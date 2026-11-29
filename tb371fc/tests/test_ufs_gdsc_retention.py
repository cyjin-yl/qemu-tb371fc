#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Real GDSC Hibern8 retention, resumed DMA, and bounded migration rejection.

One 128 MiB QTest process at a time, using a fresh 64 MiB test disk. This is
device-contract evidence, not Android boot or a claim of physical power collapse.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import struct
import sys
import time
import traceback

if not __debug__:
    raise SystemExit("Acceptance checks require assertions; do not use -O.")

GCC, HCI, PHY = 0x100000, 0x1d84000, 0x1d87000
TLMM_UFS_IO = 0x0f5b8004
GDSCR, RETAIN, ON = GCC + 0x77004, 1 << 11, 1 << 31
GATES = (0x77018, 0x77010, 0x770cc, 0x7705c, 0x7709c, 0x8c000,
         0x7701c, 0x77020, 0x770b8)
KEEP = (0x24, 0x34, 0x50, 0x54, 0x60, 0xdc, 0xe0)
RETENTION_ERROR = "SM8250 UFS migration: inconsistent GDSC retention state"
LINK_ERROR = "SM8250 UFS migration: inconsistent link or timer state"
QUEUE_ERROR = "SM8250 UFS migration requires quiescent legacy queues"
SUBSECTION = b"qcom-sm8250-ufs/gdsc-retention"
SUBSECTION_HEADER = bytes((5, len(SUBSECTION))) + SUBSECTION + struct.pack(">I", 1)


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def utc():
    return datetime.now(timezone.utc).isoformat()


def link(r):
    return r.monitor("qom-get", {"path": "/machine/ufs", "property": "link-state"})


def period(r, name):
    return r.monitor("qom-get", {"path": "/machine/ufs/" + name,
                                  "property": "qtest-clock-period"})


def registers(r):
    return {hex(off): r.r(HCI + off) for off in KEEP}


def symbol_periods(r):
    return {name: period(r, name) for name in ("tx-lane0", "rx-lane0", "rx-lane1")}


def subsection(raw):
    """Match the exact v1 subsection header, not an occurrence in RAM or JSON."""
    header = SUBSECTION_HEADER
    hits = [m.start() for m in re.finditer(re.escape(header), raw)]
    assert len(hits) == 1, ("retention subsection", hits)
    start = hits[0]
    return start, start + len(header), start + len(header) + 1


def extended_layout(source, prefix_layout, vmstate_block):
    text = (source / "hw/ufs/qcom-sm8250-ufs-migration.inc").read_text()
    header = (source / "include/hw/ufs/qcom-sm8250-ufs.h").read_text()
    constants = {name: int(value, 0) for name, value in re.findall(
        r"^#define\s+(QCOM_SM8250_UFS_(?:HCI|PHY)_SIZE)\s+(0x[0-9a-fA-F]+|\d+)$",
        header, re.M)}
    assert constants == {"QCOM_SM8250_UFS_HCI_SIZE": 0x3000,
                         "QCOM_SM8250_UFS_PHY_SIZE": 0x1000}, constants
    dme = vmstate_block(text, "vmstate_qcom_ufs_dme")
    assert re.findall(r"\bVMSTATE_([A-Z0-9_]+)\(", dme) == [
        "UINT16", "UINT16", "UINT32", "BOOL", "BOOL", "END_OF_LIST"]
    wrapper = vmstate_block(text, "vmstate_qcom_ufs")
    middle = wrapper[wrapper.index("VMSTATE_UINT32_ARRAY(vendor,"):
                     wrapper.index("VMSTATE_CLOCK(core_clk,")]
    assert re.findall(r"\bVMSTATE_([A-Z0-9_]+)\(", middle) == [
        "UINT32_ARRAY", "UINT32_ARRAY", "BOOL_ARRAY", "STRUCT_ARRAY",
        "UINT32", "UINT32_ARRAY", "UINT32", "BOOL", "BOOL", "BOOL", "BOOL", "BOOL"]
    ctext = (source / "hw/ufs/qcom-sm8250-ufs.c").read_text()
    assert re.search(r"^#define DME_VALUES\s+256$", ctext, re.M)
    assert re.search(r"^#define PHY_WORDS\s+\(QCOM_SM8250_UFS_PHY_SIZE / 4\)$", ctext, re.M)
    # All widths are wire widths from explicit VMState macros, never C sizeof.
    layout = dict(prefix_layout)
    layout["dme"] = layout["vendor"] + 0x3000 + 0x1000 + 0x1000 // 4
    layout["link"] = layout["dme"] + 256 * 10 + 4 + 3 * 4
    layout["power_on"] = layout["link"] + 4
    layout["reset_held"] = layout["power_on"] + 1
    layout["phy_ready"] = layout["power_on"] + 3
    return layout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--qemu-sha256", required=True)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.qemu, args.source, args.out = args.qemu.resolve(), args.source.resolve(), args.out.resolve()
    assert sha(args.qemu) == args.qemu_sha256, "QEMU identity mismatch"
    helpers = args.source / "tb371fc/tests"
    sys.path.insert(0, str(helpers))
    from test_ufs_migration import (UFSRig, setup, io, flush, host_block,
                                    PATTERN_A, PATTERN_B, section_body, UTRL)
    from test_geni_migration import wait_migration
    from test_ufs_reference_migration import wire_layout, vmstate_block

    relatives = ["tb371fc/tests/" + n for n in (
        "test_ufs_sm8250.py", "test_ufs_migration.py", "test_ufs_reference_migration.py",
        "test_geni_migration.py", "test_geni_uart.py")]
    relatives += ["tb371fc/docs/ufs-qmp-registers.json", "include/block/ufs.h",
                  "include/hw/ufs/qcom-sm8250-ufs.h", "include/hw/misc/qcom-sm8250-gcc.h",
                  "hw/ufs/qcom-sm8250-ufs.c", "hw/ufs/qcom-sm8250-ufs-migration.inc",
                  "hw/ufs/qcom-sm8250-ufs-phy.inc", "hw/ufs/qcom-sm8250-ufs-ice.inc",
                  "hw/misc/qcom-sm8250-gcc.c", "hw/arm/lenovo-tb371fc.c",
                  "hw/gpio/qcom-tb371fc-tlmm.c"]
    tracked = [Path(__file__).resolve(), *[args.source / name for name in relatives]]
    identities = {str(p): sha(p) for p in tracked}
    layout = extended_layout(args.source, wire_layout(args.source), vmstate_block)
    args.out.mkdir(parents=True, exist_ok=False)
    assert len(str(args.out / "m9/qtest").encode()) < 108
    disk = args.out / "disk.raw"
    with disk.open("xb") as stream:
        stream.truncate(64 * 1024 * 1024)
    report = {"kind": "sm8250-ufs-gdsc-hibern8-retention", "schema_version": 1,
              "started_utc": utc(), "passed": False, "qemu": str(args.qemu),
              "qemu_sha256": args.qemu_sha256, "source_hashes": identities,
              "wire_layout": layout, "checks": [], "processes": [],
              "migrations": [], "mutations": [], "rejections": [],
              "legacy_whole_machine_compatibility_verified": False,
              "limits": ["One 128 MiB guest at a time and fresh 64 MiB test media.",
                         "Only idle Hibern8 with real GDSCR bit 11 retains context.",
                         "PHY/UIC/AHIT/ICE activity is gated; the generic idle timer remains allocated.",
                         "No original LUN, native boot or physical power-collapse claim."]}
    live = None
    started = time.monotonic()

    def save():
        (args.out / "result.json").write_text(json.dumps(report, indent=2) + "\n")

    def passed(name, detail=None):
        report["checks"].append({"name": name, "passed": True, "detail": detail})
        save()
        print("PASS", name, flush=True)

    def start(name, incoming=False, expected_exit=0):
        nonlocal live
        assert live is None
        directory = args.out / name
        directory.mkdir()
        live = UFSRig(args.qemu, directory, disk=disk, incoming=incoming, autostart=False)
        report["processes"].append({"name": name, "pid": live.p.pid,
            "command": live.cmd, "expected_exit": expected_exit, "qmp_connected": True})
        save()
        return live

    def close():
        nonlocal live
        if live is not None:
            live.close()
            report["processes"][-1].update(returncode=live.p.returncode,
                reaped=live.p.poll() is not None, stderr_sha256=sha(live.d / "qemu.stderr"))
            live = None
            save()

    def seed(r, *, retain=True, hibern8=True):
        setup(r)
        r.w(HCI + 0xdc, 1 << 26)
        r.w(HCI + 0xe0, 0x00400203)
        assert r.uic(2, 0x15a8, 0x45)[0] == 0
        assert r.uic(1, 0x15a8) == (0, 0x45)
        assert r.uic(2, 0x1571, 0x11)[0] == 0
        r.w(GDSCR, RETAIN if retain else 0)
        if hibern8:
            # Leave actual UIC completion/H8 status latched to verify IRQ gating.
            r.w(HCI + 0x20, 0xffffffff)
            r.w(HCI + 0x94, 0)
            r.w(HCI + 0x98, 0)
            r.w(HCI + 0x9c, 0)
            r.w(HCI + 0x90, 0x17)
            r.step(1000)
            assert r.r(HCI + 0x98) & 0xff == 0 and link(r) == "hibern8"
            r.wire(True)
        else:
            assert link(r) == "active"
        assert r.r(HCI + 0x58) == 0 and r.r(HCI + 0x78) == 0
        return {"registers": registers(r), "is": r.r(HCI + 0x20),
                "hcs": r.r(HCI + 0x30), "link": link(r)}

    def collapse(r, *, retain=True, gate_clocks=True):
        if gate_clocks:
            r.w(PHY + 0xc04, 0)
            for off in GATES:
                r.w(GCC + off, 0)
        r.w(GDSCR, (RETAIN if retain else 0) | 1)
        r.step(30000)
        assert not r.r(GDSCR) & ON
        r.wire(False)
        assert all(value == 0 for value in symbol_periods(r).values())

    def supplies_on(r, *, retain=True):
        r.w(GDSCR, RETAIN if retain else 0)
        r.step(30000)
        assert r.r(GDSCR) & ON
        for off in GATES:
            r.w(GCC + off, 1)
        r.step(20000)

    def restore(r, before, name):
        supplies_on(r)
        assert registers(r) == before["registers"]
        assert r.r(HCI + 0x20) == before["is"] and link(r) == "hibern8"
        r.wire(True)
        assert r.r(PHY + 0xd80) == 0
        r.w(PHY + 0xc04, 1)
        r.step(9000)
        assert r.r(PHY + 0xd80) == 0
        r.step(1000)
        assert r.r(PHY + 0xd80) == 1
        assert all(value > 0 for value in symbol_periods(r).values())
        assert r.uic(1, 0x15a8) == (0, 0x45)
        assert r.uic(1, 0x1571) == (0, 0x11)
        assert r.uic(0x18)[0] == 0 and link(r) == "active"
        r.wire(False)
        passed(name + "-context-irq-dme-and-real-phy-delay", before)

    def dma(r, name, lba, pattern):
        io(r, lba, pattern)
        assert io(r, lba) == pattern
        flush(r)
        assert host_block(disk, lba) == pattern
        passed(name, {"lba": lba, "bytes": len(pattern),
                      "sha256": hashlib.sha256(pattern).hexdigest(), "host_media_match": True})

    def lost(r, name, *, retain=True, expect_vendor_clear=True):
        supplies_on(r, retain=retain)
        assert r.r(HCI + 0x34) == 0 and r.r(HCI + 0x24) == 0
        assert r.r(HCI + 0x50) == 0 and r.r(HCI + 0x60) == 0
        assert link(r) == "down"
        if expect_vendor_clear:
            assert r.r(HCI + 0xdc) == 0 and r.r(HCI + 0xe0) == 0
        r.step(30000)
        assert r.r(HCI + 0x20) == 0
        r.wire(False)
        passed(name, registers(r))

    def checkpoint(r, name):
        assert not r.monitor("query-status")["running"]
        path = args.out / (name + ".migration")
        clock_ns = r.clock_ns
        r.monitor("migrate", {"uri": "file:" + str(path)})
        outgoing = wait_migration(r)
        assert r.monitor("query-status")["status"] == "postmigrate"
        close()
        report["migrations"].append({"name": name, "source": outgoing,
            "clock_ns": clock_ns, "stream": str(path), "sha256": sha(path),
            "bytes": path.stat().st_size})
        return path, clock_ns

    def incoming(path, clock_ns, name):
        assert path.is_file()
        r = start(name, incoming=True)
        r.monitor("migrate-incoming", {"uri": "file:" + str(path)})
        result = wait_migration(r)
        assert not r.monitor("query-status")["running"]
        r.monitor("cont")
        restored = int(r.command(f"clock_set {clock_ns}")[0], 0)
        r.monitor("stop")
        assert restored == clock_ns
        r.clock_ns = restored
        report["migrations"][-1]["target"] = result
        return r

    def rejected(path, name, diagnostic):
        assert isinstance(path, Path) and path.is_file()
        media_before = sha(disk)
        r = start(name, incoming=True, expected_exit=1)
        error = None
        try:
            r.monitor("migrate-incoming", {"uri": "file:" + str(path)})
        except (ValueError, OSError, AssertionError) as exc:
            error = str(exc)
        code = r.p.wait(timeout=15)
        stderr = (r.d / "qemu.stderr").read_text(errors="replace")
        assert code == 1 and diagnostic in stderr, (name, code, diagnostic, stderr)
        for _ in range(1024):
            line = r.m.readline(1024 * 1024)
            if not line:
                break
            message = json.loads(line)
            if "event" in message:
                r.events.append(message)
        else:
            raise AssertionError("QMP stream did not reach EOF")
        assert not any(e.get("event") == "RESUME" for e in r.events), r.events
        assert sha(disk) == media_before
        row = {"name": name, "stream_sha256": sha(path), "diagnostic": diagnostic,
               "qmp_error": error, "qmp_events": r.events, "drained_to_eof": True,
               "media_unchanged": True, "exit_code": code}
        report["rejections"].append(row)
        passed(name + "-precisely-rejected-before-resume", row)
        close()

    try:
        r = start("r0")
        initial = seed(r)
        collapse(r)
        assert link(r) == "hibern8"
        # Duplicate provider notifications and inaccessible HCI writes must not
        # erase context, start DMA, or emit a latched IRQ while power is absent.
        sentinel = r.read(UTRL, 32)
        r.w(GDSCR, RETAIN | 1)
        r.w(GCC + 0x77018, 0)
        r.w(HCI + 0x50, 0xbad000)
        r.w(HCI + 0x58, 1)
        r.w(HCI + 0x90, 0x18)
        r.step(30000)
        assert r.read(UTRL, 32) == sentinel and link(r) == "hibern8"
        r.wire(False)
        passed("collapsed-context-survives-duplicate-levels-and-rejects-work")
        restore(r, initial, "runtime")
        dma(r, "runtime-post-hibern8-translated-dma", 11, PATTERN_A)

        seed(r, retain=False)
        collapse(r, retain=False)
        lost(r, "no-retain-request-is-destructive", retain=False)

        seed(r, hibern8=False)
        collapse(r, gate_clocks=False)
        lost(r, "active-link-power-loss-is-destructive")

        seed(r)
        # GDSC collapses after 3000 ns, while UIC completes after 1000 ns.
        # Arrange a real overlap: queue UIC only 500 ns before power falls.
        r.w(GDSCR, RETAIN | 1)
        r.step(2500)
        assert r.r(GDSCR) & ON
        r.w(HCI + 0x20, 0xffffffff)
        r.w(HCI + 0x94, 0x15a8 << 16)
        r.w(HCI + 0x98, 0)
        r.w(HCI + 0x90, 1)
        assert not r.r(HCI + 0x30) & (1 << 3)
        r.step(500)
        assert not r.r(GDSCR) & ON
        r.wire(False)
        lost(r, "pending-uic-is-not-retained-or-completed-after-reset")

        seed(r)
        collapse(r)
        r.w(GDSCR, 1)
        assert link(r) == "down"
        r.w(GDSCR, RETAIN | 1)
        lost(r, "clearing-retain-while-off-destroys-context-permanently")

        seed(r)
        collapse(r)
        r.w(GCC + 0x77000, 1)
        r.w(GCC + 0x77000, 0)
        lost(r, "explicit-gcc-reset-overrides-retention")

        seed(r)
        collapse(r)
        assert r.r(TLMM_UFS_IO) == 1
        r.w(TLMM_UFS_IO, 0)
        r.step(10000)
        r.w(TLMM_UFS_IO, 1)
        r.step(10000)
        lost(r, "explicit-device-pad-reset-overrides-retention", expect_vendor_clear=False)

        # Same-version retention-disabled migration is a separate positive
        # control. No older whole-board ABI is asserted by this suite.
        off_state = seed(r, retain=False, hibern8=False)
        off_stream, off_clock = checkpoint(r, "retention-disabled")
        assert SUBSECTION_HEADER not in off_stream.read_bytes()
        r = incoming(off_stream, off_clock, "m0")
        assert registers(r) == off_state["registers"] and link(r) == "active"
        dma(r, "retention-disabled-migration-normal-positive", 12, PATTERN_B)

        before = seed(r)
        collapse(r)
        assert link(r) == "hibern8"
        retained, clock_ns = checkpoint(r, "collapsed-hibern8")
        raw = retained.read_bytes()
        body = section_body(raw, "qcom-sm8250-ufs")
        begin, byte, end = subsection(raw)
        assert raw[byte] == 1
        anchors = {}
        for name, offset, expected, fmt in (
            ("hce", layout["profile"] + 0x34, 1, ">I"),
            ("ie", layout["profile"] + 0x24, before["registers"]["0x24"], ">I"),
            ("is", layout["profile"] + 0x20, before["is"], ">I"),
            ("hcs", layout["profile"] + 0x30, before["hcs"], ">I"),
            ("utrlba", layout["profile"] + 0x50, before["registers"]["0x50"], ">I"),
            ("cfg1", layout["cfg1"], before["registers"]["0xdc"], ">I"),
            ("link", layout["link"], 2, ">I"),
            ("power_on", layout["power_on"], 0, ">B"),
            ("phy_ready", layout["phy_ready"], 0, ">B")):
            actual = struct.unpack_from(fmt, raw, body + offset)[0]
            assert actual == expected, (name, offset, actual, expected)
            anchors[name] = {"wire_offset": offset, "value": actual}
        passed("retained-stream-fields-bound-to-live-hardware-state", anchors)
        r = incoming(retained, clock_ns, "m1")
        assert not r.r(GDSCR) & ON and r.r(GDSCR) & RETAIN
        assert link(r) == "hibern8"
        r.wire(False)
        assert all(value == 0 for value in symbol_periods(r).values())
        passed("collapsed-migration-gcc-power-and-retention-feedback-restored")
        restore(r, before, "migration")
        dma(r, "migration-post-hibern8-translated-dma", 13, PATTERN_A)
        close()

        variants = (
            ("m2", byte, 1, 0, ">B", RETENTION_ERROR),
            ("m3", byte, 1, 2, ">B", RETENTION_ERROR),
            ("m4", body + layout["power_on"], 0, 1, ">B", RETENTION_ERROR),
            ("m5", body + layout["link"], 2, 1, ">I", RETENTION_ERROR),
            ("m6", body + layout["profile"] + 0x34, 1, 0, ">I", RETENTION_ERROR),
            ("m7", body + layout["profile"] + 0x58, 0, 1, ">I", QUEUE_ERROR),
            ("m8", body + layout["reset_held"], 0, 1, ">B", RETENTION_ERROR),
            ("m9", body + layout["phy_ready"], 0, 1, ">B", LINK_ERROR),
        )
        for name, offset, old, new, fmt, diagnostic in variants:
            assert struct.unpack_from(fmt, raw, offset)[0] == old
            mutated = bytearray(raw)
            struct.pack_into(fmt, mutated, offset, new)
            changed = [i for i, (a, b) in enumerate(zip(raw, mutated)) if a != b]
            assert changed and all(offset <= i < offset + struct.calcsize(fmt) for i in changed)
            path = args.out / (name + ".migration")
            path.write_bytes(mutated)
            report["mutations"].append({"name": name, "offset": offset, "old": old,
                "new": new, "changed_bytes": changed, "original_sha256": sha(retained),
                "sha256": sha(path)})
            rejected(path, name, diagnostic)
        missing = args.out / "missing.migration"
        missing.write_bytes(raw[:begin] + raw[end:])
        assert SUBSECTION_HEADER not in missing.read_bytes()
        report["mutations"].append({"name": "missing", "removed_range": [begin, end],
            "original_sha256": sha(retained), "sha256": sha(missing)})
        rejected(missing, "ma", RETENTION_ERROR)
        report["passed"] = True
    except BaseException:
        report["error"] = traceback.format_exc()
    finally:
        close()
        report["inputs_unchanged"] = (sha(args.qemu) == args.qemu_sha256 and
            all(sha(Path(path)) == digest for path, digest in identities.items()))
        report["all_children_reaped"] = all(p.get("reaped") for p in report["processes"])
        report["expected_child_exits"] = all(p.get("returncode") == p["expected_exit"]
                                               for p in report["processes"])
        report["finished_utc"] = utc()
        report["elapsed_seconds"] = round(time.monotonic() - started, 3)
        report["passed"] = (report["passed"] and report["inputs_unchanged"] and
                            report["all_children_reaped"] and report["expected_child_exits"])
        save()
    assert report["passed"], report


if __name__ == "__main__":
    main()
