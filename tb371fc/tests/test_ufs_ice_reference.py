#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the opt-in QCOM ICE engine using synthetic keys and media.

Real translated UFS DMA, public AES-XTS known answers, clock gating, staged
key eviction and migration rejection. No OEM key, TEE, RPMB or Android image.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import struct
import time
import traceback

from test_ufs_migration import UFSRig, setup, io, flush, host_block
from test_ufs_sm8250 import GCC, HCI, UTRL, sha

if not __debug__:
    raise SystemExit("Acceptance checks require assertions; do not use -O.")

ICE = 0x1d90000
ICE_CLOCK = GCC + 0x77064
ADV = 0x0d807100
BUSY = 0xf0000000
FLAGS = ("-machine", "ufs-crypto-reference=on")
KEY = bytes((i * 3 + 1) & 255 for i in range(64))
PLAIN = bytes((i * 29 + 7) & 255 for i in range(4096))
# Christian Hergert's independently generated OpenSSL known-answer vectors:
# chergert/qemu@3c43452d1475250a6b9b4c2c6520cdfdf8bc4835,
# tests/unit/test-ufs-crypto.c, 4096-byte data units.
CIPHERTEXT_SHA = {
    0: "75a14617e54dd48e5c5c311c22d0816e4741377746396d9405c859b2d7a437c8",
    0x0123456789abcdef: "27ad27905bd16a4d21970b53d36dd8cb8bda54e408e3e44fbf3c44c7abef9bb8",
}
SLOT = 15
CFG = HCI + 0x1000 + SLOT * 128
LBA = 17


class IceRig(UFSRig):
    encrypted = False
    dun = 0

    def write(self, address, data):
        if self.encrypted and address == UTRL and len(data) == 32:
            data = bytearray(data)
            header = struct.unpack_from("<I", data)[0]
            struct.pack_into("<I", data, 0, (header & ~255) | SLOT | (1 << 23))
            struct.pack_into("<I", data, 4, self.dun & 0xffffffff)
            struct.pack_into("<I", data, 12, self.dun >> 32)
        super().write(address, data)


def program(r):
    r.w(CFG + 64, 0)
    for i in range(16):
        r.w(CFG + 4 * i, struct.unpack_from("<I", KEY, i * 4)[0])
    r.w(CFG + 68, 0)
    r.w(CFG + 64, 0x80000008)


def finish_migration(r):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        state = r.monitor("query-migrate")
        if state.get("status") in ("completed", "failed", "cancelled"):
            return state
        time.sleep(.02)
    raise AssertionError("migration did not reach a terminal state")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    args.qemu, args.out = args.qemu.resolve(), args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    report = {"schema_version": 1, "scope": __doc__,
              "started_utc": datetime.now(timezone.utc).isoformat(),
              "qemu_sha256": sha(args.qemu), "test_sha256": sha(__file__),
              "private_inputs_used": False, "checks": [], "migrations": [],
              "processes": [], "passed": False}
    r = None
    disk = args.out / "disk.raw"
    with disk.open("xb") as stream:
        stream.truncate(64 * 1024 * 1024)

    def check(name, condition, detail=None):
        row = {"name": name, "passed": bool(condition)}
        if detail is not None:
            row["detail"] = detail
        report["checks"].append(row)
        assert condition, row

    def start(name, incoming=False):
        directory = args.out / name
        directory.mkdir()
        rig = IceRig(args.qemu, directory, disk=disk, incoming=incoming,
                     extra_args=FLAGS, autostart=False)
        report["processes"].append({"name": name, "command": rig.cmd})
        return rig

    def close(rig):
        rig.close()
        report["processes"][-1]["exit_code"] = rig.p.returncode
        assert rig.p.returncode == 0

    def rejected_key_checkpoint(name):
        path = args.out / (name + ".migration")
        r.monitor("migrate", {"uri": "file:" + str(path)})
        state = finish_migration(r)
        report["migrations"].append({"name": name, "state": state})
        check(name, state.get("status") == "failed" and
              "requires empty crypto slots" in state.get("error-desc", ""), state)

    def rejected_io(name):
        before = sha(disk)
        r.encrypted = True
        status, _, _ = r.scsi([0x2a, 0] + list(struct.pack(">I", LBA)) +
                              [0, 0, 1, 0], write=PLAIN)
        r.encrypted = False
        flush(r)
        check(name, status == 9 and sha(disk) == before, {"ocs": status})

    try:
        r = start("source")
        setup(r)
        check("sixteen-slot-geometry", r.r(HCI + 0x100) == 0x10000f01)
        check("real-aes-xts-capability", bool(r.r(HCI) & (1 << 28)) and
              r.r(HCI + 0x104) == 0x00030900)
        check("virtual-version-and-fuse", r.r(ICE + 8) == 0x03020000 and
              r.r(ICE + 0x10) == 0 and r.r(ICE + 0x44) == 0x44)
        program(r)
        check("unready-engine-rejects-key-programming", r.r(CFG + 64) == 0)
        r.w(ICE + 0x1000, ADV)
        r.step(100000)
        check("missing-clock-prevents-bist-success", r.r(ICE + 0x70) == BUSY)
        r.w(ICE + 0x1000, ADV | 1)
        check("reserved-advance-control-rejected", r.r(ICE + 0x1000) == ADV)
        r.w(ICE_CLOCK, 1)
        check("bist-starts-pending", r.r(ICE + 0x70) == BUSY)
        r.step(100000)
        check("actual-xts-self-test-completes", r.r(ICE + 0x70) == 0)
        r.w(HCI + 0x34, 3)
        program(r)
        check("highest-slot-committed", r.r(CFG + 64) == 0x80000008)
        check("key-registers-do-not-read-back", all(r.r(CFG + 4*i) == 0 for i in range(16)))
        r.w(HCI + 0x271c, 0x5a)
        r.w(HCI + 0x284c, 0xa5)
        check("vendor-window-does-not-alias-crypto", r.r(HCI + 0x271c) == 0x5a and
              r.r(HCI + 0x284c) == 0xa5 and r.r(CFG + 64) == 0x80000008)
        for dun, expected in CIPHERTEXT_SHA.items():
            r.dun = dun
            r.encrypted = True
            io(r, LBA, PLAIN)
            recovered = io(r, LBA)
            r.encrypted = False
            flush(r)
            actual = hashlib.sha256(host_block(disk, LBA)).hexdigest()
            check(f"known-ciphertext-dun-{dun:x}", actual == expected, {"sha256": actual})
            check(f"translated-decrypt-dun-{dun:x}", recovered == PLAIN)
        r.w(ICE_CLOCK, 0)
        r.step()
        check("gating-retains-key-and-completed-bist",
              r.r(CFG + 64) == 0x80000008 and r.r(ICE + 0x70) == 0)
        rejected_io("gated-engine-rejects-without-media-write")
        r.w(ICE_CLOCK, 1)
        r.step()
        r.encrypted = True
        recovered = io(r, LBA)
        r.encrypted = False
        check("restored-clock-reuses-retained-key", recovered == PLAIN)
        r.w(HCI + 0x34, 1)
        rejected_io("disabled-cge-rejects-without-media-write")
        r.w(HCI + 0x34, 3)
        rejected_key_checkpoint("active-key-migration-rejected")
        r.w(CFG + 64, 0)
        # Disabling the active slot wipes its key; create an incomplete stage.
        r.w(CFG, 0x10203040)
        rejected_key_checkpoint("staged-key-migration-rejected")
        for i in range(18):
            r.w(CFG + 4*i, 0)
        stream = args.out / "empty-slots.migration"
        clock_ns = r.clock_ns
        r.monitor("migrate", {"uri": "file:" + str(stream)})
        state = finish_migration(r)
        report["migrations"].append({"name": "empty-slots", "state": state})
        check("empty-key-slots-migrate", state.get("status") == "completed", state)
        close(r)
        r = None
        r = start("receiver", incoming=True)
        r.monitor("migrate-incoming", {"uri": "file:" + str(stream)})
        state = finish_migration(r)
        check("empty-key-slots-load", state.get("status") == "completed", state)
        check("ice-digital-state-restored", r.r(ICE + 0x70) == 0 and
              r.r(ICE + 0x1000) == ADV and r.r(HCI + 0x34) == 3 and
              r.r(CFG + 64) == 0)
        r.monitor("cont")
        r.clock_ns = int(r.command(f"clock_set {clock_ns}")[0])
        r.monitor("stop")
        program(r)
        check("restored-engine-can-program", r.r(CFG + 64) == 0x80000008)
        r.monitor("system_reset")
        setup(r)
        check("system-reset-wipes-key-and-ice-state",
              r.r(CFG + 64) == 0 and r.r(ICE + 0x70) == BUSY and
              r.r(ICE + 0x1000) == 0 and r.r(ICE + 0x44) == 0x44)
        close(r)
        r = None
        report["qemu_unchanged"] = sha(args.qemu) == report["qemu_sha256"]
        report["passed"] = report["qemu_unchanged"]
    except Exception:
        report["error"] = traceback.format_exc()
    finally:
        if r is not None:
            r.close()
        report["completed_utc"] = datetime.now(timezone.utc).isoformat()
        (args.out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({"passed": report["passed"], "checks": len(report["checks"]),
                      "error": report.get("error")}))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
