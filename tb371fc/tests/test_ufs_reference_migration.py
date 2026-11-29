#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise external UFS reference clocks across real, quiescent file migration.

Uses the existing UFS QTest transport and a fresh 64 MiB disk. Every receiver
starts only after its source has exited. This is device migration and translated
DMA evidence; it does not attest firmware, Android or a complete board boot.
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

CFG1 = 0xDC
DEV_REF_EN = 1 << 26
BAD_DIAGNOSTIC = "SM8250 UFS migration: inconsistent link or timer state"


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def utc():
    return datetime.now(timezone.utc).isoformat()


def vmstate_block(text, name):
    start = text.index("static const VMStateDescription " + name + " = {")
    return text[start:text.index("\n};", start) + 3]


def wire_layout(source):
    """Derive the fixed v1 prefix from the explicit VMState fields, not C padding.

    Timer v1 serializes one BE64 deadline. Live HCI/vendor anchors are checked
    against the resulting offset before any migration byte can be changed.
    Unknown VMState macros fail closed instead of silently changing the offset.
    """
    migration = source / "hw/ufs/qcom-sm8250-ufs-migration.inc"
    block_header = source / "include/block/ufs.h"
    text = migration.read_text()
    sizes = {}
    for name, width in (("vmstate_qcom_ufs_reg", 4),
                        ("vmstate_qcom_ufs_wb", 8)):
        block = vmstate_block(text, name)
        macros = re.findall(r"\bVMSTATE_([A-Z0-9_]+)\(", block)
        kind = "UINT" + str(width * 8)
        assert set(macros) <= {kind, kind + "_EQUAL", kind + "_ARRAY", "END_OF_LIST"}, macros
        scalars = len(re.findall(r"\bVMSTATE_" + kind + r"(?:_EQUAL)?\(", block))
        arrays = sum(int(n) for n in re.findall(
            r"VMSTATE_" + kind + r"_ARRAY\([^,]+,\s*\w+,\s*(\d+)\)", block))
        sizes[name] = width * (scalars + arrays)
    attributes = vmstate_block(text, "vmstate_qcom_ufs_attributes")
    assert set(re.findall(r"\bVMSTATE_([A-Z0-9_]+)\(", attributes)) <= {
        "UINT8", "UINT8_ARRAY", "END_OF_LIST"}
    sizes["attributes"] = (
        len(re.findall(r"\bVMSTATE_UINT8\(", attributes)) +
        sum(int(n) for n in re.findall(r"VMSTATE_UINT8_ARRAY\([^,]+,\s*\w+,\s*(\d+)\)", attributes)) +
        sum(int(n) for n in re.findall(r"UFS_WIRE_FIELD\(\w+,\s*(\d+)\)", attributes)))
    header = block_header.read_text()
    start = header.index("typedef struct QEMU_PACKED Flags {")
    flags = header[start:header.index("} Flags;", start)]
    fields = re.findall(r"uint8_t\s+\w+(?:\[(\d+)\])?\s*;", flags)
    assert len(fields) == flags.count(";"), "Flags must contain only uint8_t fields"
    sizes["flags"] = sum(int(n or "1") for n in fields)
    core = vmstate_block(text, "vmstate_qcom_ufs_core")
    assert re.findall(r"\bVMSTATE_([A-Z0-9_]+)\(", core) == [
        "STRUCT", "STRUCT", "BUFFER_UNSAFE_INFO_TEST", "STRUCT", "BOOL", "UINT8",
        "TIMER", "UINT32", "UINT32", "UINT32", "END_OF_LIST"]
    wrapper = vmstate_block(text, "vmstate_qcom_ufs")
    prefix = wrapper[:wrapper.index("VMSTATE_UINT32_ARRAY(vendor,")]
    assert re.findall(r"\bVMSTATE_([A-Z0-9_]+)\(", prefix) == [
        "UINT32_EQUAL", "UINT32_EQUAL", "UINT32_EQUAL", "BUFFER_UNSAFE_INFO_TEST", "STRUCT"]
    assert "vmstate_qcom_ufs_config, 32)" in prefix
    sizes.update(profile=44, core_tail=1 + 1 + 8 + 3 * 4)
    assert sizes["vmstate_qcom_ufs_reg"] == 908, sizes
    assert sizes["vmstate_qcom_ufs_wb"] == 96, sizes
    assert sizes["attributes"] == 309 and sizes["flags"] == 255, sizes
    sizes["vendor"] = (sizes["profile"] + sizes["vmstate_qcom_ufs_reg"] +
                       sizes["attributes"] + sizes["flags"] +
                       sizes["vmstate_qcom_ufs_wb"] + sizes["core_tail"])
    assert sizes["vendor"] == 1634, sizes
    sizes["cfg1"] = sizes["vendor"] + CFG1
    return sizes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", required=True, type=Path)
    parser.add_argument("--qemu-sha256", required=True)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--expected-bad-state", required=True, choices=("accept", "reject"))
    parser.add_argument("--prior-result", type=Path,
                        help="Replay the exact old accepted stream, with its normal stream as a positive control")
    args = parser.parse_args()
    args.qemu, args.source, args.out = args.qemu.resolve(), args.source.resolve(), args.out.resolve()
    assert sha(args.qemu) == args.qemu_sha256, "QEMU identity mismatch"
    helpers = args.source / "tb371fc/tests"
    sys.path.insert(0, str(helpers))
    from test_ufs_sm8250 import GCC, HCI, PHY, UTRL, CMD, DATA
    from test_ufs_migration import (UFSRig, APPS, CB, TABLE, PTE_RW, PATTERN_A, PATTERN_B,
                                   lun_ready, io, flush, host_block, section_body)
    from test_geni_migration import wait_migration

    tracked = [Path(__file__).resolve(), *[helpers / name for name in (
        "test_ufs_migration.py", "test_ufs_sm8250.py", "test_geni_migration.py")],
        args.source / "tb371fc/docs/ufs-qmp-registers.json",
        args.source / "hw/ufs/qcom-sm8250-ufs.c",
        args.source / "hw/ufs/qcom-sm8250-ufs-migration.inc",
        args.source / "include/block/ufs.h"]
    source_hashes = {str(path): sha(path) for path in tracked}
    layout = wire_layout(args.source)
    args.out.mkdir(parents=True, exist_ok=False)
    assert len(str(args.out / "p0/qtest").encode()) < 108, "QTest socket path too long"
    report = {
        "schema_version": 1, "kind": "sm8250-ufs-reference-clock-migration",
        "owner": "/root/xnu_chain", "started_utc": utc(), "passed": False,
        "qemu": str(args.qemu), "qemu_sha256": args.qemu_sha256,
        "source_hashes": source_hashes, "wire_layout": layout,
        "expected_bad_state": args.expected_bad_state,
        "checks": [], "migrations": [], "processes": [],
        "limits": ["One 128 MiB QTest guest at a time; sources exit before receivers start.",
                   "Fresh 64 MiB test media; no original LUNs are opened.",
                   "Only quiescent legacy queues and translated DMA are exercised.",
                   "The external QTest clock is aligned explicitly after a successful load.",
                   "Media bytes remain in the shared test disk; the stream does not transfer them.",
                   "No firmware, Android, complete board or physical hardware claim."],
    }
    live = None
    disk = args.out / "disk.raw"
    with disk.open("xb") as stream:
        stream.truncate(64 * 1024 * 1024)
    report["disk"] = {"path": str(disk), "bytes": disk.stat().st_size, "initial_sha256": sha(disk)}

    def save():
        (args.out / "result.json").write_text(json.dumps(report, indent=2) + "\n")

    def passed(name, detail=None):
        report["checks"].append({"name": name, "passed": True, "detail": detail})
        save()
        print("PASS", name, flush=True)

    def assert_idle():
        active = []
        for comm in Path("/proc").glob("[0-9]*/comm"):
            try:
                if comm.read_text().strip().startswith("qemu-system"):
                    active.append(str(comm.parent))
            except FileNotFoundError:
                pass
        assert not active, ("another QEMU process is present", active)

    def start(name, incoming=False):
        nonlocal live
        assert live is None
        assert_idle()
        directory = args.out / name
        directory.mkdir()
        live = UFSRig(args.qemu, directory, disk=disk, incoming=incoming, autostart=False)
        report["processes"].append({"name": name, "pid": live.p.pid, "started_utc": utc(),
                                    "command": live.cmd, "qmp_connected": True,
                                    "initial_status": live.monitor("query-status")})
        save()
        return live

    def close():
        nonlocal live
        if live is not None:
            live.close()
            report["processes"][-1].update(exit_code=live.p.returncode,
                reaped=live.p.poll() is not None, finished_utc=utc(),
                stderr_sha256=sha(live.d / "qemu.stderr"))
            live = None
            save()

    def setup_without_external_ref(r):
        # Same SID e0 nonidentity mappings as test_ufs_migration.setup, but the
        # GCC qref gate at 0x8c000 is deliberately never enabled here.
        r.qwrite(TABLE, (TABLE + 0x1000) | 3)
        r.qwrite(TABLE + 0x1000, (TABLE + 0x2000) | 3)
        for pa in (UTRL, CMD, DATA):
            r.qwrite(TABLE + 0x2000 + (r.dma_address(pa) >> 12) * 8, pa | PTE_RW)
        for address, value in ((APPS + 0x1000, 1 << 16), (APPS + 0x1800, 1),
                               (CB + 0x10, 5 | (7 << 15)), (CB + 0x30, 25 | (1 << 23))):
            r.w(address, value)
        r.qwrite(CB + 0x20, TABLE | (0x42 << 48))
        for address, value in ((CB + 0x38, 0xff), (CB, 0x1067),
                               (APPS + 0x800, 0x800000e0), (APPS + 0xc00, 0),
                               (APPS, 0x200436), (GCC + 0x77004, 0)):
            r.w(address, value)
        r.step(30000)
        assert r.r(GCC + 0x77004) & 0x80000000
        assert not r.r(GCC + 0x8c000) & 1
        assert not r.r(HCI + CFG1) & DEV_REF_EN
        for offset in (0x77018, 0x77010, 0x770cc, 0x7705c, 0x7709c):
            r.w(GCC + offset, 1)
        r.step()
        r.w(HCI + 0x34, 1)
        r.w(HCI + 0x24, 0x71fff)
        rows = json.loads((args.source / "tb371fc/docs/ufs-qmp-registers.json").read_text())
        for entry in rows["registers"]:
            if entry["documented_driver_values"]:
                r.w(PHY + entry["offset"], entry["documented_driver_values"][0])
        r.w(PHY + 0xc04, 1)
        r.w(PHY + 0xc08, 0)
        r.w(PHY + 0xc00, 1)
        r.step(50000)
        assert r.r(PHY + 0xd80) == 1
        for offset in (0x7701c, 0x77020, 0x770b8):
            r.w(GCC + offset, 1)
        r.step()
        assert r.uic(0x16)[0] == 0
        r.w(HCI + 0x50, r.dma_address(UTRL))
        r.w(HCI + 0x54, 0)
        r.w(HCI + 0x60, 1)
        lun_ready(r)

    def state(r, mode=None):
        clocks = {name: r.monitor("qom-get", {"path": "/machine/ufs/" + name,
                                            "property": "qtest-clock-period"})
                  for name in ("qref-clk", "ref-clk", "phy-aux-clk")}
        assert clocks["qref-clk"] == 0, clocks
        assert clocks["ref-clk"] > 0 and clocks["phy-aux-clk"] > 0, clocks
        assert not r.r(GCC + 0x8c000) & 1
        result = {"clock_periods": clocks, "cfg1": r.r(HCI + CFG1),
                  "phy_ready": r.r(PHY + 0xd80), "hcs": r.r(HCI + 0x30),
                  "hce": r.r(HCI + 0x34), "hw_version": r.r(HCI + 0xe4),
                  "vendor_d0": r.r(HCI + 0xd0), "vendor_cc": r.r(HCI + 0xcc)}
        assert result["phy_ready"] == 1 and result["hcs"] & 1, result
        if mode is not None:
            response = r.uic(1, 0x1571)
            assert response[0] == 0, response
            result["pa_pwrmode"] = response[1]
            if mode == "hs":
                assert response[1] == 0x11, result
            else:
                assert (response[1] & 15) not in (1, 4) and (response[1] >> 4) not in (1, 4), result
        return result

    def dma(r, name, lba, pattern):
        ocs, response, _ = r.transfer(bytes(32))
        assert ocs == 0 and response[0] == 0x20, (ocs, response[:32].hex())
        io(r, lba, pattern)
        assert io(r, lba) == pattern
        flush(r)
        assert host_block(disk, lba) == pattern
        r.qwrite(CB + 0x800, r.dma_address(DATA))
        translated = r.qread(CB + 0x50)
        assert translated & 0x0000fffffffff001 == DATA, hex(translated)
        assert r.r(CB + 0x58) & 0x800001fe == 0
        passed(name, {"nop_ocs": ocs, "nop_response": response[0], "lba": lba,
                      "bytes": len(pattern), "data_sha256": hashlib.sha256(pattern).hexdigest(),
                      "iova": r.dma_address(DATA), "physical": DATA, "par": translated,
                      "host_media_match": True})

    def align(r, clock_ns):
        r.monitor("cont")
        restored = int(r.command(f"clock_set {clock_ns}")[0], 0)
        r.monitor("stop")
        assert restored == clock_ns
        r.clock_ns = restored

    def checkpoint(name, r, receiver):
        path = args.out / (name + ".migration")
        assert not r.monitor("query-status")["running"]
        assert r.r(HCI + 0x58) == 0 and r.r(HCI + 0x78) == 0
        clock_ns = r.clock_ns
        before = state(r)
        r.monitor("migrate", {"uri": "file:" + str(path)})
        outgoing = wait_migration(r)
        assert r.monitor("query-status")["status"] == "postmigrate"
        close()
        target = start(receiver, incoming=True)
        target.monitor("migrate-incoming", {"uri": "file:" + str(path)})
        incoming = wait_migration(target)
        assert not target.monitor("query-status")["running"]
        align(target, clock_ns)
        after = state(target)
        assert before == after, (name, before, after)
        row = {"name": name, "source": outgoing, "target": incoming,
               "external_qtest_clock_ns": clock_ns, "before": before, "after": after,
               "stream": str(path), "stream_sha256": sha(path), "stream_bytes": path.stat().st_size}
        report["migrations"].append(row)
        passed(name + "-qmp-completed-and-state-preserved", row)
        return target, path, row

    def bad_stream(path, hs_row):
        raw = path.read_bytes()
        body = section_body(raw, "qcom-sm8250-ufs")
        before = hs_row["before"]
        anchors = {}
        for name, offset in (("hcs", layout["profile"] + 0x30),
                             ("hce", layout["profile"] + 0x34),
                             ("cfg1", layout["cfg1"]),
                             ("hw_version", layout["vendor"] + 0xe4),
                             ("vendor_d0", layout["vendor"] + 0xd0),
                             ("vendor_cc", layout["vendor"] + 0xcc)):
            word = struct.unpack_from(">I", raw, body + offset)[0]
            assert word == before[name], (name, hex(word), before[name], body, offset)
            anchors[name] = {"body_offset": offset, "wire_value": word, "live_value": before[name]}
        absolute = body + layout["cfg1"]
        old = struct.unpack_from(">I", raw, absolute)[0]
        assert old & DEV_REF_EN
        bad = bytearray(raw)
        struct.pack_into(">I", bad, absolute, old & ~DEV_REF_EN)
        assert bad[:absolute] == raw[:absolute] and bad[absolute + 4:] == raw[absolute + 4:]
        changed = [i for i in range(4) if bad[absolute + i] != raw[absolute + i]]
        assert changed == [0] and raw[absolute] ^ bad[absolute] == 4
        result = args.out / "bad-cfg1.migration"
        result.write_bytes(bad)
        mutation = {"original": str(path), "original_sha256": sha(path),
                    "tampered": str(result), "tampered_sha256": sha(result),
                    "stream_bytes": len(raw), "section_body_offset": body,
                    "cfg1_body_offset": layout["cfg1"], "absolute_offset": absolute,
                    "original_word": old, "tampered_word": old & ~DEV_REF_EN,
                    "changed_bytes": 1, "changed_bits": 1, "only_change": "vendor CFG1[26] cleared",
                    "anchors": anchors}
        report["mutation"] = mutation
        passed("actual-hs-stream-mutated-at-only-cfg1-bit26", mutation)
        return result

    save()
    try:
        r = start("p0")
        setup_without_external_ref(r)
        pwm = state(r, "pwm")
        assert not pwm["cfg1"] & DEV_REF_EN
        passed("pwm-started-with-qref-never-enabled-and-cfg1-ref-off", pwm)
        dma(r, "pwm-source-translated-nop-write-read-flush", 4, PATTERN_A)
        r, _, _ = checkpoint("pwm-no-ref", r, "p1")
        assert not state(r, "pwm")["cfg1"] & DEV_REF_EN
        dma(r, "pwm-receiver-translated-nop-write-read-flush", 5, PATTERN_B)
        close()

        r = start("h0")
        setup_without_external_ref(r)
        r.w(HCI + CFG1, r.r(HCI + CFG1) | DEV_REF_EN)
        assert r.uic(2, 0x1571, 0x11)[0] == 0
        hs = state(r, "hs")
        assert hs["cfg1"] & DEV_REF_EN
        passed("hs-active-with-cfg1-only-and-qref-zero", hs)
        dma(r, "hs-source-translated-nop-write-read-flush", 8, PATTERN_A)
        r, original, hs_row = checkpoint("hs-cfg1-only", r, "h1")
        assert state(r, "hs")["cfg1"] & DEV_REF_EN
        dma(r, "hs-receiver-translated-nop-write-read-flush", 9, PATTERN_B)
        assert r.uic(0x17)[0] == 0
        r.w(HCI + CFG1, r.r(HCI + CFG1) & ~DEV_REF_EN)
        h8 = state(r)
        assert not h8["cfg1"] & DEV_REF_EN
        passed("hs-hibern8-allows-external-ref-off-with-pcs-still-ready", h8)
        r, _, _ = checkpoint("hs-hibern8-ref-off", r, "s1")
        h8_exit = r.uic(0x18)
        assert h8_exit[0] != 0, h8_exit
        assert state(r)["hcs"] & 1
        r.w(HCI + 0x58, 1)
        assert r.r(HCI + 0x58) == 0
        passed("restored-hibern8-rejects-exit-and-doorbell-before-ref-restored", {"uic_exit_result": h8_exit})
        r.w(HCI + CFG1, r.r(HCI + CFG1) | DEV_REF_EN)
        assert r.uic(0x18)[0] == 0
        assert state(r, "hs")["cfg1"] & DEV_REF_EN
        dma(r, "hibern8-receiver-after-ref-restoration-translated-nop-write-read-flush", 12, PATTERN_A)
        close()

        bad = bad_stream(original, hs_row)
        if args.prior_result:
            assert args.expected_bad_state == "reject"
            prior_path = args.prior_result.resolve()
            prior = json.loads(prior_path.read_text())
            assert prior["passed"] and prior["expected_bad_state"] == "accept"
            prior_mutation = prior["mutation"]
            normal = Path(prior_mutation["original"])
            old_bad = Path(prior_mutation["tampered"])
            assert sha(normal) == prior_mutation["original_sha256"]
            assert sha(old_bad) == prior_mutation["tampered_sha256"]
            a, b = normal.read_bytes(), old_bad.read_bytes()
            at = prior_mutation["absolute_offset"]
            assert len(a) == len(b) and a[:at] == b[:at] and a[at + 1:] == b[at + 1:]
            assert a[at] ^ b[at] == 4 and a[at] & 4
            r = start("x1", incoming=True)
            r.monitor("migrate-incoming", {"uri": "file:" + str(normal)})
            migrated = wait_migration(r)
            assert not r.monitor("query-status")["running"]
            assert state(r)["cfg1"] & DEV_REF_EN
            close()
            report["prior_fixture"] = {"result": str(prior_path), "result_sha256": sha(prior_path),
                                       "qemu_sha256": prior["qemu_sha256"],
                                       "normal_stream": str(normal), "normal_sha256": sha(normal),
                                       "normal_receiver": migrated,
                                       "bad_stream": str(old_bad), "bad_sha256": sha(old_bad)}
            passed("same-old-normal-hs-stream-loads-before-old-bad-stream-rejection", report["prior_fixture"])
            bad = old_bad

        before_media = sha(disk)
        r = start("b1", incoming=True)
        initial = r.monitor("query-status")
        incoming_error = None
        if args.expected_bad_state == "accept":
            r.monitor("migrate-incoming", {"uri": "file:" + str(bad)})
            loaded = wait_migration(r)
            status = r.monitor("query-status")
            assert not status["running"]
            assert not r.r(HCI + CFG1) & DEV_REF_EN
            assert r.monitor("qom-get", {"path": "/machine/ufs/qref-clk",
                                         "property": "qtest-clock-period"}) == 0
            report["bad_state"] = {"observed": "accepted", "query_migrate": loaded,
                                   "initial_status": initial, "final_status": status,
                                   "cfg1": r.r(HCI + CFG1), "hcs": r.r(HCI + 0x30),
                                   "stream": str(bad), "stream_sha256": sha(bad)}
            assert sha(disk) == before_media
            passed("old-binary-accepted-active-hs-stream-with-external-ref-absent", report["bad_state"])
        else:
            try:
                r.monitor("migrate-incoming", {"uri": "file:" + str(bad)})
            except (ValueError, OSError, AssertionError) as exc:
                incoming_error = str(exc)
            code = r.p.wait(timeout=15)
            log = (r.d / "qemu.stderr").read_text(errors="replace")
            assert code == 1 and BAD_DIAGNOSTIC in log, (code, log)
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
            assert sha(disk) == before_media
            report["bad_state"] = {"observed": "rejected", "exit_code": code,
                                   "diagnostic": BAD_DIAGNOSTIC, "initial_status": initial,
                                   "qmp_connected_before_load": True,
                                   "qmp_error": incoming_error, "qmp_events": r.events,
                                   "qmp_drained_to_eof": True, "no_resume": True,
                                   "media_sha256_unchanged": before_media,
                                   "stream": str(bad), "stream_sha256": sha(bad)}
            passed("bad-hs-stream-rejected-by-ufs-validator-without-resume-or-media-change", report["bad_state"])
        close()
        assert len(report["migrations"]) == 3
        assert all(row["reaped"] for row in report["processes"])
        assert_idle()
        report["passed"] = True
    except BaseException as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
        report["traceback"] = traceback.format_exc()
    finally:
        close()
        report["finished_utc"] = utc()
        report["binary_unchanged"] = sha(args.qemu) == args.qemu_sha256
        report["source_unchanged"] = all(sha(path) == digest for path, digest in source_hashes.items())
        report["disk"]["final_sha256"] = sha(disk)
        report["passed"] = report["passed"] and report["binary_unchanged"] and report["source_unchanged"]
        save()
        print(json.dumps({key: report.get(key) for key in
                          ("passed", "error", "binary_unchanged", "source_unchanged", "bad_state")}, indent=2), flush=True)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
