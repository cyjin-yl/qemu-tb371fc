#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Exercise UFS configuration descriptors over real SMMUv2/UTRD/UPIU DMA."""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import struct
import time
import traceback

from test_geni_migration import wait_migration
from test_ufs_migration import UFSRig, setup
from test_ufs_sm8250 import sha

if not __debug__:
    raise SystemExit("Acceptance checks require assertions; do not use -O.")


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
        "helper_sha256": {n: sha(Path(__file__).with_name(n)) for n in
                         ("test_ufs_sm8250.py", "test_ufs_migration.py",
                          "test_geni_migration.py")},
        "private_inputs_used": False, "physical_descriptor_capture_claimed": False,
        "android_userspace_observed": False,
        "checks": [], "migrations": [], "passed": False,
    }
    start_time = time.monotonic()
    r = None
    # Cover every index boundary, six ordinary boot-image LUs, gaps, and
    # capacities that consume a partial 4 MiB allocation unit.
    sizes = {0: 64 * 1024 * 1024}
    for lun in (1, 2, 3, 4, 5, 7, 8, 15, 16, 23, 24, 31):
        sizes[lun] = 4 * 1024 * 1024 + lun * 4096
    disks = {lun: a.out / f"lun{lun}.raw" for lun in sizes}

    def check(name, ok, detail=None):
        row = {"name": name, "passed": bool(ok)}
        if detail is not None:
            row["detail"] = detail
        result["checks"].append(row)
        assert ok, row

    def launch(name, incoming=False):
        nonlocal r
        d = a.out / name
        d.mkdir()
        args = []
        for lun, disk in disks.items():
            if lun:
                args.extend(("-blockdev",
                             f"driver=file,node-name=file{lun},filename={disk}",
                             "-blockdev",
                             f"driver=raw,node-name=disk{lun},file=file{lun}",
                             "-device", f"ufs-lu,bus=ufs0,drive=disk{lun},lun={lun}"))
        r = UFSRig(a.qemu, d, disk=disks[0], extra_args=args,
                   incoming=incoming, autostart=False)

    def close():
        nonlocal r
        old, r = r, None
        old.close()
        check(old.d.name + "-clean-exit", old.p.returncode == 0)

    def descriptor(idn=1, index=0, selector=0, length=255, payload=None):
        opcode, function = (1, 1) if payload is None else (2, 0x81)
        data = b"" if payload is None else payload
        header = bytes([0x16, 0, 0, 0, 0, function, 0, 0, 0, 0])
        header += struct.pack(">H", len(data))
        req = header + struct.pack(">BBBBHHI2I", opcode, idn, index, selector,
                                   0, length, 0, 0, 0) + data
        ocs, rsp, _ = r.transfer(req)
        assert ocs == 0 and rsp[0] == 0x36, (ocs, rsp[:32].hex())
        assert rsp[12:16] == bytes([opcode, idn, index, selector]), rsp[:32].hex()
        size = struct.unpack_from(">H", rsp, 18)[0]
        assert struct.unpack_from(">H", rsp, 10)[0] == size, rsp[:32].hex()
        assert size <= 255
        return rsp[6], rsp[32:32 + size]

    def read(idn=1, index=0, length=255):
        code, data = descriptor(idn=idn, index=index, length=length)
        assert code == 0, (idn, index, code)
        return data

    def capacity(lun):
        for _ in range(3):
            ocs, rsp, _ = r.scsi([0] * 6, lun=lun)
            if ocs == 0 and rsp[7] == 0:
                break
            r.scsi([3, 0, 0, 0, 18, 0], buffer_size=18, lun=lun)
        assert ocs == 0 and rsp[7] == 0
        ocs, rsp, data = r.scsi([0x25] + [0] * 9, buffer_size=8, lun=lun)
        assert ocs == 0 and rsp[7] == 0
        last, block_size = struct.unpack(">II", data)
        return (last + 1) * block_size, block_size

    try:
        for lun, disk in disks.items():
            with disk.open("xb") as f:
                f.truncate(sizes[lun])
        media_before = {lun: sha(disk) for lun, disk in disks.items()}
        launch("source")
        setup(r)
        dev, geo = read(0), read(7)
        check("device-advertises-22-byte-header-26-byte-unit-record",
              dev[26:28] == bytes([22, 26]))
        check("device-counts-configured-ordinary-lus", dev[6] == len(sizes))
        allocation_size = struct.unpack_from(">I", geo, 13)[0] * geo[17] * 512
        check("geometry-allocation-unit-is-nonzero", allocation_size > 0)
        configs = {index: read(index=index) for index in range(4)}
        device_header = (bytes([230, 1, 0, dev[8], dev[9], dev[10], dev[11],
                                dev[12], dev[15]]) + dev[29:31] +
                         bytes(5) + dev[83:89])
        for index, data in configs.items():
            check(f"index-{index}-wire-length-and-idn", len(data) == 230 and
                  data[:3] == bytes([230, 1, 0]))
            check(f"index-{index}-header-configuration",
                  data[:22] == (device_header if index == 0 else
                                 bytes([230, 1, 0]) + bytes(19)))
            for slot in range(8):
                lun = index * 8 + slot
                unit = read(2, lun)
                record = data[22 + slot * 26:22 + (slot + 1) * 26]
                if lun not in sizes:
                    check(f"disabled-lun-{lun}-configuration",
                          record == bytes(26) and unit[3] == 0)
                    continue
                blocks = struct.unpack_from(">Q", unit, 11)[0]
                logical_bytes = blocks << unit[10]
                allocations = (sizes[lun] + allocation_size - 1) // allocation_size
                expected = (unit[3:6] + unit[8:9] + struct.pack(">I", allocations) +
                            unit[9:11] + unit[23:24] + unit[32:34] +
                            bytes(9) + unit[41:45])
                check(f"lun-{lun}-derived-big-endian-config", record == expected,
                      {"allocation_units": allocations, "logical_bytes": logical_bytes})
                check(f"lun-{lun}-logical-and-scsi-capacity-unchanged",
                      logical_bytes == sizes[lun] and capacity(lun) == (sizes[lun], 4096))
        for length in (0, 1, 2, 21, 22, 23, 229, 230, 255, 65535):
            data = read(length=length)
            check(f"requested-length-{length}-bounded",
                  data == configs[0][:min(length, 230)])
        for index in (4, 31, 255):
            code, data = descriptor(index=index)
            check(f"index-{index}-query-error-with-transport-success",
                  code == 0xfc and data == b"")
        for selector in (1, 255):
            code, data = descriptor(selector=selector)
            check(f"selector-{selector}-query-error-with-transport-success",
                  code == 0xfb and data == b"")
        changed = bytearray(configs[0])
        changed[22] = 0
        changed[26:30] = bytes(4)
        code, data = descriptor(length=len(changed), payload=bytes(changed))
        check("write-descriptor-explicitly-not-writeable", code == 0xf7 and data == b"")
        check("rejected-provisioning-preserves-all-descriptors",
              all(read(index=i) == configs[i] for i in range(4)))
        check("query-and-rejected-write-preserve-all-media",
              {lun: sha(disk) for lun, disk in disks.items()} == media_before)

        r.monitor("system_reset")
        setup(r)
        check("system-reset-preserves-derived-configuration",
              all(read(index=i) == configs[i] for i in range(4)))
        clock = r.step(1)
        stream = a.out / "configuration.migration"
        r.monitor("migrate", {"uri": "file:" + str(stream)})
        state = wait_migration(r)
        check("actual-quiescent-migration-save", state.get("status") == "completed")
        result["migrations"].append({"kind": "save", "status": state,
                                      "stream_sha256": sha(stream)})
        close()
        launch("receiver", incoming=True)
        r.monitor("migrate-incoming", {"uri": "file:" + str(stream)})
        state = wait_migration(r)
        check("actual-quiescent-migration-load", state.get("status") == "completed")
        check("migration-receiver-paused", not r.monitor("query-status")["running"])
        r.monitor("cont")
        restored = int(r.command(f"clock_set {clock}")[0], 0)
        r.monitor("stop")
        r.clock_ns = restored
        check("receiver-clock-restored", restored == clock)
        result["migrations"].append({"kind": "load", "status": state,
                                      "stream_sha256": sha(stream)})
        check("post-migration-all-config-descriptors",
              all(read(index=i) == configs[i] for i in range(4)))
        check("post-migration-real-scsi-capacity", capacity(31) == (sizes[31], 4096))
        close()
        check("completed-fixture-preserves-all-media",
              {lun: sha(disk) for lun, disk in disks.items()} == media_before)
        result["passed"] = True
    except BaseException as exc:
        result["error"] = repr(exc)
        result["traceback"] = traceback.format_exc()
    finally:
        if r is not None:
            r.close()
        result["qemu_unchanged"] = result["qemu_sha256"] == sha(a.qemu)
        result["test_unchanged"] = result["test_sha256"] == sha(__file__)
        result["passed"] &= result["qemu_unchanged"] and result["test_unchanged"]
        result["elapsed_seconds"] = time.monotonic() - start_time
        result["completed_utc"] = datetime.now(timezone.utc).isoformat()
        (a.out / "result.json").write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps({"passed": result["passed"], "checks": len(result["checks"]),
                          "error": result.get("error")}), flush=True)
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
