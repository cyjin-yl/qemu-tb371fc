#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""KGSL's two real SMMUv2-backed TBU paths, independent from APPS."""
import argparse
import json
from pathlib import Path
import struct
import traceback

import test_smmuv500 as v

GPU_PATH = "/machine/gpu-smmu-v500"
CONFIG_SECTION = "tb371fc-gpu-smmuv500-config"
v.APPS = 0x03da0000
v.TCU = 0x03dc2000
v.VERSION = v.TCU + 0x18
v.TBUS = (0x03dc5000, 0x03dc9000)
v.SEMAPHORES = (0x03dc2200, 0x03dc2208)
v.DMA = 0x55000000
v.CACHED_DMA = 0x54000000
v.cb = lambda index: v.APPS + 0x8000 + index * 0x1000


class GPURig(v.V500Rig):
    irq_path = "/machine/kgsl-smmu"

    def get(self, name, path=GPU_PATH):
        return super().get(name, path)


def identity_and_independent_tcu_locks(rig):
    assert rig.read(v.VERSION) == v.REFERENCE_VERSION
    assert rig.get("tcu-base") == v.TCU
    assert rig.get("tbu-count") == 2
    assert rig.get("gpu-topology") is True
    assert rig.get("tbu-count", "/machine/apps-smmu-v500") == 10
    assert rig.get("gpu-topology", "/machine/apps-smmu-v500") is False
    assert rig.read(0x15182018) == v.REFERENCE_VERSION
    assert rig.read(v.SEMAPHORES[0]) == 1
    assert rig.read(v.SEMAPHORES[1]) == 0
    assert rig.read(0x15182200) == 1
    rig.write(v.SEMAPHORES[0], 0)
    assert rig.get("ecats-owner", "/machine/apps-smmu-v500") == 0
    rig.write(0x15182200, 0)
    for index in range(2):
        assert rig.tget(index, "base") == v.TBUS[index]
        assert rig.tget(index, "sid-start") == index * 0x400
    try:
        rig.tget(2, "base")
    except (AssertionError, RuntimeError) as error:
        assert "TBU 2 is absent" in str(error), error
    else:
        raise AssertionError("GPU must not expose an APPS-only TBU")


def both_gpu_tbus_translate_their_own_context(rig):
    for index in range(2):
        v.configure_s1(rig, index)
        rig.write(v.pa(index), 0x10203040 + index)
    # APPS and KGSL may use the same numeric SID without sharing a DMA gate.
    rig.write(0x15185000, v.HALT | 0x42)
    assert rig.read(v.DMA + v.IOVA) == 0x10203040
    rig.write(0x15185000, 0)
    for index in range(2):
        alias = v.DMA + index * 0x01000000
        assert rig.read(alias + v.IOVA) == 0x10203040 + index
        v.halt_tbu(rig, index)
        v.acquire(rig, index)
        v.request(rig, index, va=v.IOVA + index)
        v.successful_par(rig, index, v.pa(index) + index)
        assert rig.tget(index, "captured-sid") == 0x42 + index * 0x400
        other = 1 - index
        assert rig.read(v.DMA + other * 0x01000000 + v.IOVA) == 0x10203040 + other
        v.release_and_resume(rig, index)
    # The highest SID of the second interval still selects that real context.
    v.configure_s1(rig, 1, low_sid=0x3ff)
    v.halt_tbu(rig, 1, low_sid=0x3ff)
    v.acquire(rig, 1)
    v.request(rig, 1, low_sid=0x3ff)
    v.successful_par(rig, 1, v.pa(1))
    assert rig.tget(1, "captured-sid") == 0x7ff
    v.release_and_resume(rig, 1)
    assert rig.get("dma-blocked-mask") == 0


def unknown_debug_and_third_tbu_remain_unassigned(rig):
    before = rig.log_path.read_text()
    holes = (v.TCU + 8, v.TBUS[0] + 0x50, v.TBUS[0] + 0x100,
             v.TCU + 0x210, 0x03dcd000)
    for address in holes:
        rig.read(address)
    errors = v.core_diagnostics(rig.log_path.read_text()[len(before):])
    assert len(errors) == len(holes), errors
    assert all(row[4] == "rejected" for row in errors), errors


def reset_cancels_both_gpu_intervals(rig):
    for index in range(2):
        v.halt_tbu(rig, index, wait=False)
    rig.monitor("system_reset")
    for index in range(2):
        assert rig.tget(index, "halt-pending") is False
        assert rig.tget(index, "halted") is False
        assert rig.tget(index, "par") == 1
    assert rig.get("ecats-owner") == -1
    assert rig.get("dma-blocked-mask") == 0
    rig.step(2000)
    assert rig.get("dma-blocked-mask") == 0


def snapshot(rig):
    return {"owner": rig.get("ecats-owner"),
            "dma_blocked_mask": rig.get("dma-blocked-mask"),
            "tbus": [{field: rig.tget(index, field) for field in v.STATE_FIELDS}
                     for index in range(2)]}


def packed_gpu_state(before):
    payload = struct.pack(">IIQIi", 1, v.REFERENCE_VERSION, v.TCU, 2, before["owner"])
    slots = before["tbus"] + v.cold_internal_migration_state()["tbus"][2:]
    for item in slots:
        payload += v.TBU_STATE.pack(
            item["halt-sid"], item["va"], item["trigger"], item["axuser"], item["par"],
            item["halt-pending"], item["halted"], item["ecats-pending"],
            item["halt-deadline-ns"], item["ecats-deadline-ns"],
            item["captured-va"], item["captured-sid"], item["captured-write"])
    assert len(payload) == 744
    return payload


def actual_section(data, name, instance, payload):
    encoded = name.encode("ascii")
    needle = bytes([len(encoded)]) + encoded + struct.pack(">II", instance, 1)
    found, start = [], 0
    while True:
        index = data.find(needle, start)
        if index < 0:
            break
        header, offset = index - 5, index + len(needle)
        if (header >= 8 and data[header] in (1, 4) and
                data[offset:offset + len(payload)] == payload):
            found.append((header, offset))
        start = index + 1
    assert len(found) == 1, (name, instance, found)
    return {"section": name, "instance_id": instance, "version": 1,
            "header_offset": found[0][0], "payload_offset": found[0][1],
            "payload_bytes": len(payload)}


def save(source, path, witness, enabled=True):
    source.write(v.RAM_WITNESS, witness)
    before = snapshot(source) if enabled else None
    source.monitor("stop")
    source.monitor("migrate", v.file_channels(path))
    sent = v.wait_migration(source)
    assert sent["status"] == "completed", sent
    assert source.monitor("query-status")["status"] == "postmigrate"
    data = path.read_bytes()
    sections = {"config": actual_section(data, CONFIG_SECTION, 0,
                                          struct.pack(">I", int(enabled)))}
    if enabled:
        # APPS remains companion instance 0; GPU is the independent instance 1.
        sections["gpu"] = actual_section(data, v.TYPE, 1, packed_gpu_state(before))
        sections["architectural"] = v.actual_architectural_sections(data)
    return before, sections


def restore(target, path, clock, before, witness):
    target.set_clock(clock)
    target.monitor("migrate-incoming", v.file_channels(path))
    got = v.wait_migration(target)
    assert got["status"] == "completed", got
    assert target.monitor("query-status")["running"] is False
    assert snapshot(target) == before
    assert target.get("qtest-cache-valid") is False
    assert target.read(v.RAM_WITNESS) == witness


def expect_rejection(target, path, diagnostics):
    try:
        target.monitor("migrate-incoming", v.file_channels(path))
    except (AssertionError, OSError, RuntimeError):
        pass
    code = target.process.wait(timeout=20)
    stderr = target.log_path.read_text(errors="replace")
    assert code == 1, (code, stderr)
    assert all(text in stderr for text in diagnostics), stderr
    assert "error while loading state" in stderr, stderr
    return {"destination_exit": code, "diagnostics": list(diagnostics)}


def migration_checks(args, out, checks):
    rigs, expected_failures = [], set()

    def new(name, *, enabled=True, incoming=False):
        options = argparse.Namespace(**vars(args))
        options.machine = args.machine.rsplit("=", 1)[0] + ("=on" if enabled else "=off")
        rig = GPURig(options, out / name, incoming=incoming)
        rigs.append(rig)
        return rig

    def passed(name, **details):
        result = {"name": name, "passed": True, **details}
        checks.append(result)
        print(json.dumps(result), flush=True)

    try:
        source = new("migration-halts-source")
        for index in range(2):
            v.configure_s1(source, index)
            source.write(v.pa(index), 0xa100 + index)
            v.halt_tbu(source, index, wait=False)
        source.step(400)
        halt_file = out / "gpu-two-halts.migration"
        before, sections = save(source, halt_file, 0x47505531)
        target = new("migration-halts-target", incoming=True)
        v.prime_different_destination_cache(target)
        restore(target, halt_file, source.last_clock, before, 0x47505531)
        for index in range(2):
            target.write(v.DMA + index * 0x01000000 + v.IOVA, 0xbad)
            assert target.read(v.pa(index)) == 0xa100 + index
        target.monitor("cont")
        target.step(599)
        assert all(target.tget(i, "halt-pending") for i in range(2))
        target.step(1)
        assert all(target.tget(i, "halted") for i in range(2))
        for index in range(2):
            target.twrite(index, 0, 0)
            assert target.read(v.DMA + index * 0x01000000 + v.IOVA) == 0xa100 + index
        passed("two_pending_halts_and_ram_round_trip", sections=sections)

        source2 = new("migration-ecats-source")
        for index in range(2):
            v.configure_s1(source2, index)
            source2.write(v.pa(index), 0xa200 + index)
        v.halt_tbu(source2, 1)
        v.acquire(source2, 1)
        v.request(source2, 1, wait=False)
        source2.step(375)
        source2.twrite(1, 0, v.HALT | 0x77)
        source2.twrite(1, 8, v.IOVA + 0x100000, "q")
        ecats_file = out / "gpu-captured-ecats.migration"
        before2, sections2 = save(source2, ecats_file, 0x47505532)
        target2 = new("migration-ecats-target", incoming=True)
        v.prime_different_destination_cache(target2)
        restore(target2, ecats_file, source2.last_clock, before2, 0x47505532)
        assert target2.read(v.DMA + v.IOVA) == 0xa200
        target2.monitor("cont")
        target2.step(624)
        assert target2.tget(1, "ecats-pending") is True
        target2.step(1)
        assert target2.tget(1, "ecats-pending") is False
        v.successful_par(target2, 1, v.pa(1))
        v.release_and_resume(target2, 1)
        passed("captured_second_tbu_ecats_round_trip", sections=sections2)

        off_source = new("migration-off-source", enabled=False)
        off_file = out / "gpu-disabled.migration"
        _, off_sections = save(off_source, off_file, 0x47505530, enabled=False)
        for name, path, enabled in (
                ("enabled_to_disabled_profile_is_rejected", halt_file, False),
                ("disabled_to_enabled_profile_is_rejected", off_file, True)):
            rejected = new(name, enabled=enabled, incoming=True)
            expected_failures.add(rejected)
            failure = expect_rejection(rejected, path,
                                       (CONFIG_SECTION, f"{int(enabled)} != {int(not enabled)}"))
            passed(name, **failure, disabled_sections=off_sections)

        data = bytearray(halt_file.read_bytes())
        offset = sections["gpu"]["payload_offset"] + 24 + 2 * 72 + 8
        assert struct.unpack_from(">Q", data, offset)[0] == 0
        struct.pack_into(">Q", data, offset, 1)
        corrupt_file = out / "gpu-inactive-tbu-corrupt.migration"
        corrupt_file.write_bytes(data)
        rejected = new("migration-inactive-tbu-rejected", incoming=True)
        expected_failures.add(rejected)
        failure = expect_rejection(rejected, corrupt_file,
                                   ("invalid migrated TBU 2 state",))
        passed("inactive_tbu_migration_state_is_rejected", **failure,
               modified_field="TBU2.va", modified_offset=offset)
    finally:
        for rig in rigs:
            rig.close()
            expected = 1 if rig in expected_failures else 0
            assert rig.process.returncode == expected, (rig.directory, rig.process.returncode)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    args.machine = ("tb371fc,gcc-boot-configured=off,ufs-enabled=off,"
                    "rpmh-profile=off,rpmh-boot-configured=off,gpu-smmuv500-reference=on")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=False)
    ordinary = (
        identity_and_independent_tcu_locks,
        both_gpu_tbus_translate_their_own_context,
        v.halt_blocks_real_dma_at_request_and_ack_has_an_exact_deadline,
        v.real_external_cache_hits_are_invalidated_by_the_halt_notifier,
        v.ecats_write_permissions_fault_in_the_real_context_and_assert_its_irq,
        v.missing_leaf_faults_and_a_repaired_table_is_walked_again,
        unknown_debug_and_third_tbu_remain_unassigned,
        reset_cancels_both_gpu_intervals,
    )
    results = []
    initial_hash = v.digest(args.qemu)
    for index, check in enumerate(ordinary):
        rig = None
        item = {"name": check.__name__, "passed": False}
        try:
            rig = GPURig(args, out / f"{index:02d}-{check.__name__}")
            check(rig)
            item["passed"] = True
        except Exception:
            item["error"] = traceback.format_exc()
        finally:
            if rig is not None:
                try:
                    rig.close()
                except Exception:
                    item["passed"] = False
                    item["cleanup_error"] = traceback.format_exc()
                item["qemu_returncode"] = rig.process.returncode
                if rig.process.returncode != 0:
                    item["passed"] = False
        results.append(item)
        print(json.dumps(item), flush=True)
    if all(item["passed"] for item in results):
        try:
            migration_checks(args, out, results)
        except Exception:
            results.append({"name": "gpu_migrations", "passed": False,
                            "error": traceback.format_exc()})
    unchanged = v.digest(args.qemu) == initial_hash
    report = {"schema": "tb371fc-gpu-smmuv500-v1",
              "passed": len(results) == 13 and unchanged and all(x["passed"] for x in results),
              "expected_checks": 13, "checks": results, "qemu_sha256": initial_hash,
              "binary_unchanged": unchanged, "script_sha256": v.digest(__file__),
              "guest_cpu_executed": False, "native_kernel_probe_observed": False,
              "android_boot_passed": False}
    (out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report), flush=True)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
