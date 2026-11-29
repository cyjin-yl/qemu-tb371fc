#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the compiled NPU probe/SMEM/SMP2P reference through real QTest.

Heap allocations are independent Linux-format fixtures, not claims that a
guest kernel or NPU firmware executed. Migrations use real QEMU file streams.
"""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import struct
import tempfile
import time
import traceback
from types import SimpleNamespace

from test_geni_uart import Rig

if not __debug__:
    raise SystemExit("Assertions are required; do not use -O.")

SMEM = 0x80900000
PART = SMEM + 0x1fe000
TOC = SMEM + 0x1ff000
LOCK = 0x01f43000
IPCC = 0x00408000
NPUCC = 0x09980000
GDSC = NPUCC + 0x1004
REVISION = 0x099f0000
MESSAGE = 0x00070002
OFF = 1 << 31
EXPECTED_CHECKS = 25


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class NpuRig(Rig):
    def __init__(self, qemu, artifacts, enabled=True, incoming=False,
                 extra_machine="", extra_args=()):
        self.artifacts = Path(artifacts)
        self.artifacts.mkdir(parents=True, exist_ok=False)
        self.sockets = Path(tempfile.mkdtemp(prefix="npu-smp2p-"))
        self.transcript = (self.artifacts / "transactions.log").open("w", buffering=1)
        self.closed = False
        args = SimpleNamespace(
            qemu=str(qemu), base=IPCC, qom_path="/machine/ipcc",
            machine="tb371fc,ufs-enabled=off,gcc-boot-configured=off,smem-profile=reference-empty,"
                    "aop-profile=reference-qdss-vote,npu-smp2p-reference=" +
                    ("on" if enabled else "off") + extra_machine,
            extra_qemu_args=["-global", "qcom-tcsr-mutex.boot-unlocked-reference=on",
                             *extra_args])
        (self.artifacts / "configuration.json").write_text(json.dumps({
            "machine": args.machine, "extra": args.extra_qemu_args,
            "incoming": incoming, "qemu": str(qemu)}, indent=2) + "\n")
        super().__init__(args, str(self.sockets), incoming)
        if not incoming:
            self.monitor("cont")

    def command(self, command):
        self.transcript.write("qtest> " + command[:300] + "\n")
        result = super().command(command)
        self.transcript.write("qtest< " + repr(result)[:300] + "\n")
        return result

    def monitor(self, command, arguments=None):
        self.transcript.write("qmp> " + json.dumps([command, arguments]) + "\n")
        result = super().monitor(command, arguments)
        self.transcript.write("qmp< " + json.dumps(result) + "\n")
        return result

    def get(self, address):
        return int(self.command(f"readl {address:#x}")[0], 0)

    def put(self, address, value):
        self.command(f"writel {address:#x} {value:#x}")

    def bytes(self, address, size):
        data = bytes.fromhex(self.command(f"read {address:#x} {size:#x}")[0][2:])
        assert len(data) == size
        return data

    def store(self, address, data):
        self.command(f"write {address:#x} {len(data):#x} 0x{data.hex()}")

    def qom(self, prop, path="/machine/npu-smp2p"):
        return self.monitor("qom-get", {"path": path, "property": prop})

    def set_qom(self, prop, value, path="/machine/npu-smp2p"):
        return self.monitor("qom-set", {"path": path, "property": prop, "value": value})

    def gpio(self, name, index, level):
        self.command(f"set_irq_in /machine/npucc {name} {index} {int(level)}")

    def kick(self, message=MESSAGE):
        self.put(IPCC + 0x0c, message)

    def clear(self):
        self.put(IPCC + 0x1c, MESSAGE)

    def close(self):
        if self.closed:
            return
        self.closed = True
        super().close()
        if self.log_path.exists():
            shutil.copy2(self.log_path, self.artifacts / "qemu.stderr")
        self.transcript.close()


def item(value=0, features=1, flags=0, count=1):
    data = bytearray(340)
    struct.pack_into("<IIHHHHI", data, 0, 0x504d5324, 1 | features << 8,
                     0, 10, 16, count, flags)
    data[20:36] = b"master-kernel\0".ljust(16, b"\0")
    struct.pack_into("<I", data, 36, value)
    return data


def allocate(rig, data):
    """Same on-memory allocator contract, with actual TCSR locking transactions."""
    rig.put(LOCK, 1)
    assert rig.get(LOCK) == 1
    try:
        cursor = rig.get(PART + 12)
        cached = rig.get(PART + 16)
        size = (len(data) + 7) & ~7
        assert 32 <= cursor and cursor + 16 + size <= cached <= 4096
        header = struct.pack("<HHIHHI", 0xa5a5, 616, size,
                             size - len(data), 0, 0)
        rig.store(PART + cursor, header + data + bytes(size - len(data)))
        rig.put(PART + 12, cursor + 16 + size)
        return PART + cursor + 16
    finally:
        rig.put(LOCK, 0)


def save_stream(rig, path):
    rig.monitor("migrate", {"uri": "file:" + str(path)})
    rig.wait_for(lambda: rig.monitor("query-migrate").get("status") == "completed",
                 "outgoing file migration", timeout=30)
    assert path.stat().st_size > 1024


def load_stream(rig, path, reject=False,
                diagnostic="npu-reference differs between source and destination"):
    try:
        rig.monitor("migrate-incoming", {"uri": "file:" + str(path)})
    except (AssertionError, RuntimeError, OSError):
        if not reject:
            raise
    if reject:
        rig.wait_for(lambda: rig.process.poll() is not None,
                     "profile mismatch rejection", timeout=20)
        assert rig.process.returncode != 0
        rig.close()
        stderr = (rig.artifacts / "qemu.stderr").read_text(errors="replace")
        needles = [diagnostic] if isinstance(diagnostic, str) else diagnostic
        assert all(needle in stderr for needle in needles), stderr
    else:
        rig.wait_for(lambda: rig.monitor("query-migrate").get("status") == "completed",
                     "incoming file migration", timeout=30)


def run(args):
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=False)
    qemu = Path(args.qemu).resolve(strict=True)
    report = {"schema": "tb371fc-npu-smp2p-reference-v1", "checks": [],
              "expected_checks": EXPECTED_CHECKS, "passed": False,
              "qemu_sha256": digest(qemu), "script_sha256": digest(__file__),
              "guest_cpu_executed": False, "npu_firmware_executed": False,
              "physical_alias_or_frequency_measured": False,
              "migration_streams": []}
    rigs = []

    def new(name, enabled=True, incoming=False, **kwargs):
        rig = NpuRig(qemu, out / name, enabled, incoming, **kwargs)
        rigs.append(rig)
        return rig

    def check(name, ok=True):
        assert ok, name
        report["checks"].append({"name": name, "passed": True})

    try:
        r = new("reference")
        assert r.get(TOC) == int.from_bytes(b"$TOC", "little")
        assert r.get(TOC + 8) == 2
        entry = struct.unpack("<IIIHHI", r.bytes(TOC + 80, 20))
        assert entry == (0x1fe000, 4096, 0, 0, 10, 64)
        assert r.bytes(TOC + 128, 4) == b"SIII"
        assert struct.unpack("<H", r.bytes(TOC + 144, 2))[0] == 618
        assert r.get(PART + 12) == 392 and r.get(PART + 16) == 4096
        assert struct.unpack("<HHIHHI", r.bytes(PART + 32, 16)) == (0xa5a5, 617, 344, 4, 0, 0)
        inbound = PART + 48
        assert struct.unpack("<IIHHHHI", r.bytes(inbound, 20)) == (0x504d5324, 0x101, 10, 0, 16, 1, 0)
        assert r.bytes(inbound + 20, 16) == b"slave-kernel\0".ljust(16, b"\0")
        check("v12_private_partition_618_items_only_remote_item_seeded")

        r.kick()
        assert r.qom("valid-kick-count") == 0 and not r.qom("protocol-open")
        assert r.get(IPCC + 0x10) == 0xffffffff
        check("missing_outbound_item_never_creates_receive_or_provider_success")
        outbound = allocate(r, item())
        r.kick()
        assert r.qom("protocol-open") and r.qom("valid-kick-count") == 1
        assert r.get(IPCC + 0x10) == 0xffffffff  # notification is latched but masked
        r.put(IPCC + 0x14, MESSAGE)
        assert r.get(IPCC + 0x10) == MESSAGE and r.irq[0]
        r.clear()
        assert r.get(IPCC + 0x10) == 0xffffffff and not r.irq[0]
        check("real_ipcc_handshake_pending_mask_enable_and_clear")

        count = r.qom("notification-count")
        r.put(outbound + 36, 1)
        r.kick()
        assert r.qom("outbound-state") == 1 and r.qom("notification-count") == count
        assert r.get(inbound + 36) == 0
        r.kick(MESSAGE + 1)
        assert r.qom("notification-count") == count
        check("force_stop_and_unhandled_signal_do_not_fabricate_firmware_ack")

        r.set_qom("qtest-remote-state", 0x80000005)
        assert r.get(inbound + 36) == 0x80000005 and r.get(IPCC + 0x10) == MESSAGE
        r.clear()
        r.set_qom("qtest-remote-state", 0x80000005)
        assert r.qom("notification-count") == count + 1
        check("remote_state_update_and_unchanged_value_use_actual_receive_latch")

        r.put(outbound + 16, 1)
        r.kick()
        assert r.get(inbound + 16) == 2 and r.get(IPCC + 0x10) == MESSAGE
        r.clear()
        r.kick()
        assert r.get(IPCC + 0x10) == 0xffffffff
        r.set_qom("qtest-remote-restart", 1)
        assert r.get(inbound + 16) == 3
        r.clear()
        r.put(outbound + 16, 3)
        r.kick()
        assert r.get(IPCC + 0x10) == 0xffffffff
        check("ssr_ack_flags_negotiate_without_interrupt_ping_pong")

        r.put(outbound + 4, 1 | (2 << 8))
        r.kick()
        assert r.get(inbound + 4) == 1 and r.get(inbound + 16) == 1
        r.clear()
        check("unknown_features_are_intersected_and_ssr_ack_is_not_asserted")

        heap = r.bytes(PART, 4096)
        valid = r.qom("valid-kick-count")
        bad = [(PART + 12, 0xffffffff), (PART + 16, 31),
               (outbound - 12, 0xfffffff8), (outbound, 0),
               (outbound + 4, 2), (outbound + 8, 0x000a0001),
               (outbound + 12, (17 << 16) | 16),
               (outbound - 16, (617 << 16) | 0xa5a5)]
        for address, value in bad:
            r.put(address, value)
            before = r.bytes(inbound, 340)
            r.kick()
            assert r.qom("valid-kick-count") == valid
            assert r.bytes(inbound, 340) == before and r.get(IPCC + 0x10) == 0xffffffff
            r.store(PART, heap)
        check("heap_overflow_duplicate_ids_and_invalid_protocol_bounds_never_write")
        r.store(outbound, item(count=16))
        r.kick()
        assert r.qom("valid-kick-count") == valid + 1
        check("full_sixteen_entry_item_is_accepted_without_crossing_item_end")
        r.clear()

        r.get(REVISION)
        assert r.qom("revision-read-count") == 0 and r.qom("revision-reject-count") == 1
        r.put(GDSC, 0)
        assert r.get(GDSC) & OFF
        r.get(REVISION)
        assert r.qom("revision-read-count") == 0
        r.put(NPUCC + 0x1030, 1)
        assert r.qom("clk.npu_cc_core_clk.hz", "/machine/npucc") == 19_200_000
        assert r.get(REVISION) == 0 and r.qom("revision-read-count") == 1
        r.put(GDSC, 1)
        r.get(REVISION)
        assert r.qom("revision-read-count") == 1
        check("revision_read_requires_real_domain_feedback_and_core_clock")

        for address, source, name in [(0x10b8, 0, "npu_cc_noc_axi_clk"),
                                      (0x10b0, 1, "npu_cc_noc_dma_clk")]:
            r.put(NPUCC + address, 1)
            assert r.get(NPUCC + address) & OFF
            r.put(GDSC, 0)
            assert not r.get(NPUCC + address) & OFF
            r.gpio("fabric-source-available", source, 0)
            assert r.get(NPUCC + address) & OFF
            r.gpio("fabric-source-available", source, 1)
            r.gpio("fabric-domain-known", 0, 0)
            assert r.get(NPUCC + address) & OFF
            r.gpio("fabric-domain-known", 0, 1)
            assert not r.get(NPUCC + address) & OFF
            r.put(NPUCC + address, 0)
            assert r.get(NPUCC + address) & OFF
            assert r.qom("clk." + name + ".hz", "/machine/npucc") == 0
            r.put(GDSC, 1)
        check("fabric_source_domain_and_branch_are_independent_frequency_stays_unknown")

        r.put(NPUCC + 0x10c0, 1)
        assert not r.get(NPUCC + 0x10c0) & OFF
        r.put(NPUCC + 0x10d0, 1)  # named QDSS parent has no reference provider
        assert r.get(NPUCC + 0x10d0) & OFF
        check("only_parentless_noc_ahb_opens_named_unconnected_qdss_stays_off")

        manifest = Path(__file__).resolve().parents[1] / "docs/gcc-sm8250-registers.json"
        branches = [d for d in json.loads(manifest.read_text())["clocks"]
                    if d.get("parentless_gate")]
        assert len(branches) == 81
        assert {"gcc_npu_cfg_ahb_clk", "gcc_npu_bwmon_cfg_ahb_clk"} <= {d["name"] for d in branches}
        # No I2C/SPI is enabled here; only the console WRAP1 has a fabric parent.
        connected = {"gcc_qupv3_wrap_1_m_ahb_clk", "gcc_qupv3_wrap_1_s_ahb_clk"}
        checked = []
        no_status = []
        for d in branches:
            if d["reg"] == 0xffffffff:
                no_status.append(d["name"])
                continue
            assert d["parent"] == -4 and d["external"] >= 0, d
            reg = 0x100000 + d["reg"]
            enable = 0x100000 + d["enable_reg"]
            old = r.get(enable)
            hwcg = 0x100000 + d["hwcg_reg"]
            old_hwcg = r.get(hwcg) if d["hwcg_mask"] else 0
            if d["hwcg_mask"]:
                r.put(hwcg, old_hwcg & ~d["hwcg_mask"])
            disabled = r.get(enable) & ~d["enable_mask"]
            r.put(enable, disabled)
            assert r.get(reg) & OFF, d["name"]
            r.put(enable, disabled | d["enable_mask"])
            assert not r.get(reg) & OFF, d["name"]
            period = r.qom("qtest-clock-period", "/machine/gcc/" + d["name"])
            expected = (1_000_000_000 << 32) // 100_000_000 if d["name"] in connected else 0
            assert period == expected, (d["name"], period, expected)
            r.command(f"set_irq_in /machine/gcc remote-vote {d['id']} 1")
            r.put(enable, disabled)
            assert not r.get(reg) & OFF, d["name"]
            r.command(f"set_irq_in /machine/gcc remote-vote {d['id']} 0")
            assert r.get(reg) & OFF, d["name"]
            r.put(enable, old)
            if d["hwcg_mask"]:
                r.put(hwcg, old_hwcg)
            checked.append(d["name"])
        assert len(checked) + len(no_status) == 81
        report["gcc_parentless"] = {"manifest_sha256": digest(manifest),
                                    "status_checked": checked,
                                    "no_status_register": no_status,
                                    "connected_fabric_inputs": sorted(connected)}
        check("all_source_parentless_status_registers_local_remote_votes_and_unknown_rates")

        stopped = new("connected-stopped", extra_machine=",bootstrap-fabric-hz=0")
        for d in branches:
            if d["name"] in connected:
                stopped.put(0x100000 + d["enable_reg"], d["enable_mask"])
                assert stopped.get(0x100000 + d["reg"]) & OFF, d["name"]
                assert stopped.qom("qtest-clock-period", "/machine/gcc/" + d["name"]) == 0
        stopped.close()
        check("connected_but_stopped_fabric_is_never_treated_as_absent_parent")
        for cbcr, mux in [(0xf05c, 0xf060), (0x1005c, 0x10060)]:
            r.put(0x100000 + cbcr, 1)
            assert r.get(0x100000 + cbcr) & OFF
            r.put(0x100000 + mux, 2)  # Explicit XO selection supplies a real rate.
            assert not r.get(0x100000 + cbcr) & OFF
            r.put(0x100000 + mux, 0)
            assert r.get(0x100000 + cbcr) & OFF
            r.put(0x100000 + cbcr, 0)
        check("named_usb_phy_parents_remain_off_until_a_real_mux_source_is_selected")

        # AOP's catch-all peer remains connected alongside recipient 7.
        r.put(0x0c300010, 0xffff)
        r.put(0x0c300024, 0xffff)
        r.kick(0)
        r.command("clock_step 1000")
        assert r.qom("state", "/machine/aop-peer") == "link-up"
        check("aop_and_npu_destination_routing_coexist")

        r.set_qom("qtest-remote-state", 0xa5)
        r.put(GDSC, 0)
        r.put(NPUCC + 0x10b8, 1)
        snapshot = r.bytes(PART, 4096)
        counts = [r.qom(p) for p in ["doorbell-count", "valid-kick-count", "notification-count"]]
        stream = out / "reference.migration"
        save_stream(r, stream)
        report["migration_streams"].append({"file": str(stream), "sha256": digest(stream)})
        target = new("incoming", incoming=True)
        load_stream(target, stream)
        assert target.bytes(PART, 4096) == snapshot
        assert [target.qom(p) for p in ["doorbell-count", "valid-kick-count", "notification-count"]] == counts
        assert target.get(IPCC + 0x10) == MESSAGE
        assert not target.get(NPUCC + 0x10b8) & OFF
        check("actual_file_migration_preserves_heap_peer_pending_irq_and_fabric")
        target.clear()
        target.put(outbound + 36, 0x55)
        target.kick()
        assert target.qom("outbound-state") == 0x55
        check("migrated_peer_consumes_new_real_mailbox_transaction")
        r.close()

        corrupt = bytearray(stream.read_bytes())
        name = b"qcom-sm8250-npucc/fabric-reference"
        # Match the actual subsection frame, not its duplicate in VMDESC JSON.
        frame = bytes([5, len(name)]) + name
        assert corrupt.count(frame) == 1
        offset = corrupt.index(frame) + len(frame)
        assert corrupt[offset:offset + 8] == struct.pack(">II", 1, 1)
        corrupt[offset + 4:offset + 8] = struct.pack(">I", 2)
        badstream = out / "wrong-fabric-topology.migration"
        badstream.write_bytes(corrupt)
        report["migration_streams"].append({"file": str(badstream),
            "sha256": digest(badstream), "mutation": "fabric_topology 1 -> 2",
            "source_file": str(stream)})
        wrong_topology = new("wrong-fabric-topology", incoming=True)
        load_stream(wrong_topology, badstream, reject=True,
                    diagnostic=("qcom-sm8250-npucc/fabric-reference", "1 != 2"))
        check("fabric_topology_revision_is_validated_in_actual_migration_stream")

        mismatch = new("incoming-off", enabled=False, incoming=True)
        load_stream(mismatch, stream, reject=True)
        check("enabled_to_disabled_migration_is_rejected")
        off = new("off", enabled=False)
        assert off.get(TOC + 8) == 1
        assert struct.unpack("<H", off.bytes(TOC + 96, 2))[0] == 512
        off.kick()
        assert off.qom("doorbell-count") == 0
        check("default_off_retains_original_empty_512_item_profile")
        offstream = out / "off.migration"
        save_stream(off, offstream)
        report["migration_streams"].append({"file": str(offstream), "sha256": digest(offstream)})
        off.close()
        mismatch2 = new("incoming-on", incoming=True)
        load_stream(mismatch2, offstream, reject=True)
        check("disabled_to_enabled_migration_is_rejected")
        gcc_args = ["-global", "qcom-sm8250-gcc.parentless-gate-reference=on"]
        gcc_on = new("gcc-profile-on", enabled=False, extra_args=gcc_args)
        gcc_stream = out / "gcc-profile.migration"
        save_stream(gcc_on, gcc_stream)
        report["migration_streams"].append({"file": str(gcc_stream), "sha256": digest(gcc_stream)})
        gcc_on.close()
        gcc_off_target = new("gcc-incoming-off", enabled=False, incoming=True)
        load_stream(gcc_off_target, gcc_stream, reject=True,
                    diagnostic="parentless gate profile differs in migration")
        check("gcc_parentless_profile_on_to_off_migration_rejected_independently")
        gcc_on_target = new("gcc-incoming-on", enabled=False, incoming=True,
                            extra_args=gcc_args)
        load_stream(gcc_on_target, offstream, reject=True,
                    diagnostic="parentless gate profile differs in migration")
        check("gcc_parentless_profile_off_to_on_migration_rejected_independently")
        target.monitor("system_reset")
        target.wait_for(lambda: target.qom("doorbell-count") == 0,
                        "normal system reset")
        assert target.get(PART + 12) == 392 and target.get(inbound + 36) == 0
        assert not target.qom("protocol-open") and target.get(IPCC + 0x10) == 0xffffffff
        assert target.get(GDSC) == 1
        check("reset_restores_remote_template_and_retracts_protocol_and_power_state")
        assert len(report["checks"]) == EXPECTED_CHECKS
        report["passed"] = True
    except BaseException:
        report["error"] = traceback.format_exc()
        raise
    finally:
        for rig in reversed(rigs):
            rig.close()
        (out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", required=True)
    parser.add_argument("--out", required=True)
    result = run(parser.parse_args())
    print(json.dumps({"passed": result["passed"], "checks": len(result["checks"])}))
