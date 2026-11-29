#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Real UFS DMA across an explicit SMMUv2 firmware handoff.

The profile is inferred from the downstream handoff contract, not a captured
bootloader register image. Synthetic storage only; no native-boot claim.
"""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import struct
import subprocess
import time
import traceback

from test_geni_migration import wait_migration
from test_ufs_migration import (UFSRig, APPS, CB, TABLE, PTE_RW,
                               PATTERN_A, PATTERN_B, lun_ready, io, flush)
from test_ufs_sm8250 import GCC, HCI, PHY, ROOT, UTRL, CMD, DATA, sha

if not __debug__:
    raise SystemExit("Acceptance checks require assertions; do not use -O.")

SMR = APPS + 0x800 + 127 * 4
S2CR = APPS + 0xc00 + 127 * 4
CBAR = APPS + 0x1000 + 95 * 4
CBA2R = APPS + 0x1800 + 95 * 4
BOOT_CB = CB + 95 * 0x1000
CR0 = 0x1d36
CALIBRATION = ROOT / "tb371fc/docs/ufs-vendor-phy-calibration.json"


class HandoffRig(UFSRig):
    translated = False

    def dma_address(self, physical):
        return physical - 0x80000000 if self.translated else physical


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--qemu", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    a.qemu, a.out = a.qemu.resolve(), a.out.resolve()
    a.out.mkdir(parents=True, exist_ok=False)
    result = {
        "schema_version": 1, "scope": __doc__,
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "qemu_sha256": sha(a.qemu), "test_sha256": sha(__file__),
        "table_sha256": sha(CALIBRATION),
        "helper_sha256": {n: sha(Path(__file__).with_name(n)) for n in
            ("test_ufs_sm8250.py", "test_ufs_migration.py",
             "test_geni_migration.py")},
        "physical_register_capture_claimed": False,
        "private_inputs_used": False, "android_userspace_observed": False,
        "checks": [], "migrations": [], "rejections": [], "passed": False,
    }
    started = time.monotonic()
    rig = None
    stream_clocks = {}

    def check(name, ok, detail=None):
        row = {"name": name, "passed": bool(ok)}
        if detail is not None:
            row["detail"] = detail
        result["checks"].append(row)
        assert ok, row

    def start(name, profile, *, disk=None, incoming=False):
        nonlocal rig
        d = a.out / name
        d.mkdir()
        machine = "tbu-profile=reference-ecats"
        if profile is not None:
            machine += ",ufs-smmu-handoff=" + ("on" if profile else "off")
        rig = HandoffRig(a.qemu, d, disk=disk, incoming=incoming,
                         autostart=False, extra_args=("-machine", machine))
        return rig

    def close(expected=0):
        nonlocal rig
        r, rig = rig, None
        r.close()
        check(r.d.name + "-clean-exit", r.p.returncode == expected,
              {"expected": expected, "actual": r.p.returncode})

    def snapshot():
        return {hex(addr): rig.r(addr) for addr in
                (APPS, SMR, S2CR, CBAR, CBA2R, BOOT_CB)}

    def clear_fault():
        rig.w(APPS + 0x48, 0xffffffff)

    def power_and_link():
        rig.w(GCC + 0x77004, 0)
        rig.step(30000)
        assert rig.r(GCC + 0x77004) & 0x80000000
        for off in (0x77018, 0x77010, 0x770cc, 0x7705c, 0x7709c, 0x8c000):
            rig.w(GCC + off, 1)
        rig.step()
        rig.w(HCI + 0x34, 1)
        rig.w(HCI + 0x24, 0x71fff)
        rig.w(PHY + 0xc08, 1)
        tables = json.loads(CALIBRATION.read_text())["tables"]
        for name in ("phy_cal_table_rate_A", "phy_cal_table_2nd_lane"):
            for row in tables[name]:
                rig.w(PHY + row["offset"], row["value"])
        rig.w(PHY + 0xc08, 0)
        rig.w(PHY + 0xc00, 1)
        rig.step(50000)
        assert rig.r(PHY + 0xd80) == 1
        for off in (0x7701c, 0x77020, 0x770b8):
            rig.w(GCC + off, 1)
        rig.step()
        assert rig.uic(0x16)[0] == 0
        rig.w(HCI + 0x50, rig.dma_address(UTRL))
        rig.w(HCI + 0x54, 0)
        rig.w(HCI + 0x60, 1)
        check(rig.d.name + "-real-phy-and-uic-link", rig.r(HCI + 0x30) & 7 == 7)

    def nop31(complete):
        # The captured downstream kernel uses the last request slot.
        rig.w(HCI + 0x20, 0xffffffff)
        rig.write(CMD, bytes(4096))
        rig.write(CMD, bytes([0, 0, 0, 31]) + bytes(28))
        descriptor = struct.pack("<6I4H", 0x11000000, 0, 15, 0,
                                 rig.dma_address(CMD), 0, 128, 256, 0, 512)
        rig.write(UTRL + 31 * 32, descriptor)
        rig.w(HCI + 0x58, 1 << 31)
        if complete:
            rig.wait(lambda: not (rig.r(HCI + 0x58) & (1 << 31)),
                     "slot31 NOP DMA")
        else:
            rig.step(50000)
        return {
            "ocs": struct.unpack("<I", rig.read(UTRL + 31 * 32 + 8, 4))[0] & 0xff,
            "response": rig.read(CMD + 1024, 32).hex(),
            "doorbell": rig.r(HCI + 0x58),
            "gfsr": rig.r(APPS + 0x48), "gfsynr1": rig.r(APPS + 0x54),
        }

    def save(name):
        f = a.out / (name + ".migration")
        stream_clocks[str(f)] = rig.step(1)
        rig.monitor("migrate", {"uri": "file:" + str(f)})
        status = wait_migration(rig)
        check(name + "-actual-save-completed", status.get("status") == "completed")
        result["migrations"].append({"name": name, "status": status,
                                     "stream_sha256": sha(f)})
        return f

    def receive(name, profile, stream, disk):
        start(name, profile, disk=disk, incoming=True)
        rig.monitor("migrate-incoming", {"uri": "file:" + str(stream)})
        status = wait_migration(rig)
        check(name + "-actual-load-completed", status.get("status") == "completed")
        check(name + "-receiver-paused", not rig.monitor("query-status")["running"])
        rig.monitor("cont")
        restored = int(rig.command(f"clock_set {stream_clocks[str(stream)]}")[0], 0)
        rig.monitor("stop")
        rig.clock_ns = restored
        check(name + "-qtest-clock-restored", restored == stream_clocks[str(stream)])

    def reject(name, profile, stream, disk):
        before = sha(disk)
        start(name, profile, disk=disk, incoming=True)
        error = None
        try:
            rig.monitor("migrate-incoming", {"uri": "file:" + str(stream)})
        except (ValueError, OSError, AssertionError) as exc:
            error = str(exc)
        code = rig.p.wait(timeout=15)
        log = (rig.d / "qemu.stderr").read_text(errors="replace")
        check(name + "-specific-profile-rejection",
              code == 1 and "arm-smmuv2: boot-stream-handoff profile mismatch" in log,
              {"exit_code": code, "qmp_error": error})
        for _ in range(1024):
            line = rig.m.readline(1024 * 1024)
            if not line:
                break
            msg = json.loads(line)
            if "event" in msg:
                rig.events.append(msg)
        else:
            raise AssertionError("Rejected migration QMP stream did not reach EOF")
        check(name + "-never-resumed",
              not any(v.get("event") == "RESUME" for v in rig.events))
        check(name + "-disk-unchanged", sha(disk) == before)
        result["rejections"].append({"name": name, "stream_sha256": sha(stream),
                                     "disk_sha256": before, "events": rig.events})
        close(1)

    try:
        start("default", None)
        s = snapshot()
        check("default-off-no-firmware-stream",
              s[hex(SMR)] == 0 and s[hex(S2CR)] == 2 << 16 and
              s[hex(BOOT_CB)] == 0, s)
        rig.w(APPS, CR0)
        off_disk = rig.disk
        off_stream = save("off-profile")
        close()

        start("default-denial", False)
        power_and_link()
        rig.w(APPS, CR0)
        denied = nop31(False)
        check("default-usfcfg-blocks-actual-ufs-dma",
              denied["ocs"] == 15 and denied["response"] == bytes(32).hex() and
              denied["gfsr"] & 2 and denied["gfsynr1"] == 0xe0, denied)
        close()

        start("handoff", True)
        s = snapshot()
        check("handoff-exact-single-stream-and-disabled-stage1",
              s[hex(SMR)] == 0x840000e0 and s[hex(S2CR)] == 95 and
              s[hex(CBAR)] == 1 << 16 and s[hex(CBA2R)] == 1 and
              s[hex(BOOT_CB)] == 0, s)
        valid = [i for i in range(128) if rig.r(APPS + 0x800 + i * 4) & 0x80000000]
        check("handoff-seeds-only-one-smr", valid == [127], valid)
        # Replay the fixed downstream driver's handoff scan and reset contract.
        preserved = []
        for i in range(128):
            smr, s2cr = rig.r(APPS + 0x800 + i * 4), rig.r(APPS + 0xc00 + i * 4)
            if smr & 0x80000000 and (s2cr >> 16) & 3 == 0:
                preserved.append((i, smr, s2cr))
            else:
                rig.w(APPS + 0x800 + i * 4, 0)
                rig.w(APPS + 0xc00 + i * 4, 2 << 16)
        for i, smr, s2cr in preserved:
            rig.w(APPS + 0x800 + i * 4, smr)
            rig.w(APPS + 0xc00 + i * 4, s2cr)
        for i in range(96):
            rig.w(CB + i * 0x1000, 0)
        rig.w(APPS, CR0)
        check("downstream-handoff-reset-preserves-stream",
              preserved == [(127, 0x840000e0, 95)] and rig.r(APPS) == CR0,
              preserved)
        power_and_link()
        ok = nop31(True)
        check("handoff-real-slot31-nop-response",
              ok["ocs"] == 0 and bytes.fromhex(ok["response"])[0] == 0x20 and
              bytes.fromhex(ok["response"])[3] == 31 and ok["gfsr"] == 0, ok)
        lun_ready(rig)
        io(rig, 4, PATTERN_A)
        check("handoff-real-scsi-write-read", io(rig, 4) == PATTERN_A)
        flush(rig)
        with rig.disk.open("rb") as f:
            f.seek(4 * 4096)
            check("handoff-real-host-media-write", f.read(4096) == PATTERN_A)
        clear_fault()
        before = rig.read(UTRL, 32)
        rig.w(0x50010000, 0x76543210)  # QTest-only DMA alias, SID 0x42.
        check("unmatched-stream-still-faults",
              rig.r(APPS + 0x48) & 2 and rig.r(APPS + 0x54) == 0x42 and
              rig.read(UTRL, 32) == before)
        clear_fault()

        # Replace the handoff with an ordinary nonidentity S1 translation.
        rig.translated = True
        rig.qwrite(TABLE, (TABLE + 0x1000) | 3)
        rig.qwrite(TABLE + 0x1000, (TABLE + 0x2000) | 3)
        for pa in (UTRL, CMD, DATA):
            rig.qwrite(TABLE + 0x2000 + (rig.dma_address(pa) >> 12) * 8,
                       pa | PTE_RW)
        rig.w(APPS + 0x1000, 1 << 16)
        rig.w(APPS + 0x1800, 1)
        rig.w(CB + 0x10, 5 | (7 << 15))
        rig.w(CB + 0x30, 25 | (1 << 23))
        rig.qwrite(CB + 0x20, TABLE | (0x42 << 48))
        rig.w(CB + 0x38, 0xff)
        rig.w(CB, 0x1067)
        rig.w(SMR, 0)
        rig.w(APPS + 0x800, 0x840000e0)
        rig.w(APPS + 0xc00, 0)
        rig.w(APPS, CR0)
        rig.w(HCI + 0x50, rig.dma_address(UTRL))
        io(rig, 5, PATTERN_B)
        check("guest-reconfiguration-controls-real-translated-dma",
              io(rig, 5) == PATTERN_B and rig.r(SMR) == 0 and
              rig.r(APPS + 0x800) == 0x840000e0)
        for sid, alias, value in ((0xe0, 0x52000000, 0x12345678),
                                  (0x4e0, 0x53000000, 0x87654321)):
            rig.w(alias + rig.dma_address(DATA), value)
            check("mask-matches-translated-sid-" + hex(sid),
                  rig.r(DATA) == value and rig.r(APPS + 0x48) == 0)

        flush(rig)
        on_disk = rig.disk
        expected = snapshot()
        on_stream = save("on-reconfigured")
        close()
        receive("on-receiver", True, on_stream, on_disk)
        rig.translated = True
        check("migration-restores-guest-state-not-reset-seed",
              snapshot() == expected and rig.r(SMR) == 0 and
              rig.r(APPS + 0x800) == 0x840000e0, snapshot())
        check("post-migration-real-translated-scsi", io(rig, 5) == PATTERN_B)
        rig.w(APPS + 0x800, 0)
        clear_fault()
        denied = nop31(False)
        check("guest-can-remove-handoff-and-block-dma",
              denied["ocs"] == 15 and denied["response"] == bytes(32).hex() and
              denied["gfsr"] & 2 and denied["gfsynr1"] == 0xe0, denied)
        rig.monitor("system_reset")
        rig.step(30000)
        reset = snapshot()
        check("system-reset-reapplies-explicit-handoff",
              reset[hex(SMR)] == 0x840000e0 and reset[hex(S2CR)] == 95 and
              reset[hex(BOOT_CB)] == 0 and rig.r(APPS + 0x800) == 0, reset)
        close()

        reject("on-to-off", False, on_stream, on_disk)
        reject("off-to-on", True, off_stream, off_disk)

        # Verify every immutable field in the actual optional subsection.
        original = on_stream.read_bytes()
        section = b"arm-smmuv2/boot-stream-handoff"
        header = b"\x05" + bytes([len(section)]) + section + struct.pack(">I", 1)
        check("actual-handoff-subsection-unique", original.count(header) == 1)
        position = original.index(header) + len(header)
        check("actual-handoff-subsection-binds-four-values",
              struct.unpack_from(">4I", original, position) == (0xe0, 0x400, 127, 95))
        for index, field in enumerate(("sid", "mask", "index", "context")):
            corrupt = bytearray(original)
            at = position + index * 4
            value = struct.unpack_from(">I", corrupt, at)[0]
            struct.pack_into(">I", corrupt, at, value ^ 1)
            stream = a.out / ("changed-" + field + ".migration")
            stream.write_bytes(corrupt)
            reject("changed-" + field, True, stream, on_disk)

        for name, props, expected_error in (
            ("disabled-with-mask", {"boot-stream-mask": 1},
             "disabled boot stream requires zero mask/index/context"),
            ("sid-out-of-range", {"boot-stream-id": 0x8000},
             "invalid boot stream handoff geometry"),
            ("mask-out-of-range", {"boot-stream-id": 0xe0, "boot-stream-mask": 0x8000},
             "invalid boot stream handoff geometry"),
            ("sid-mask-overlap", {"boot-stream-id": 0xe0, "boot-stream-mask": 0x20},
             "invalid boot stream handoff geometry"),
            ("stream-index-out-of-range", {"boot-stream-id": 0xe0, "boot-stream-index": 128},
             "invalid boot stream handoff geometry"),
            ("context-out-of-range", {"boot-stream-id": 0xe0, "boot-context-bank": 96},
             "invalid boot stream handoff geometry"),
        ):
            cmd = [str(a.qemu), "-M", "tb371fc", "-accel", "qtest", "-m", "128M",
                   "-display", "none", "-serial", "null", "-monitor", "none", "-S"]
            for key, value in props.items():
                cmd += ["-global", f"arm-smmuv2.{key}={value}"]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
            check(name + "-realize-rejected", proc.returncode == 1 and
                  expected_error in proc.stderr,
                  {"exit_code": proc.returncode, "stderr": proc.stderr})
        result["passed"] = all(v["passed"] for v in result["checks"])
    except Exception:
        result["error"] = traceback.format_exc()
    finally:
        if rig is not None:
            rig.close()
        result["qemu_unchanged"] = sha(a.qemu) == result["qemu_sha256"]
        result["test_unchanged"] = sha(__file__) == result["test_sha256"]
        result["passed"] = bool(result["passed"] and result["qemu_unchanged"]
                                and result["test_unchanged"])
        result["elapsed_seconds"] = time.monotonic() - started
        result["completed_utc"] = datetime.now(timezone.utc).isoformat()
        (a.out / "result.json").write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps(result, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
