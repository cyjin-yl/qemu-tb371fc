#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Run real MTTCG CPU polling against the explicit SPMI/PMIC reference.

CPU0 issues SPMI commands and polls STATUS with IRQs masked, using 1000 reads
separated by at least one microsecond measured by CNTVCT. QTest only supplies
RAM descriptors and observes results. It never advances the virtual clock or
drives these transactions. The C4 address/command are source-derived, not a
captured native bus trace. All data and register seeds are synthetic.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import struct
import subprocess
import tempfile
import time
import traceback

from test_ufs_sm8250 import Rig, connect, sha

if not __debug__:
    raise SystemExit("Acceptance requires assertions; do not use -O.")

PIN = "9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1"
SOURCES = [
    {"path": "drivers/spmi/spmi-pmic-arb.c",
     "blob": "14c1e38939958af800c8940ba2e35300189b362b",
     "contract": "pmic_arb_wait_for_done: at most 1000 STATUS reads, udelay(1) after a non-DONE read"},
    {"path": "drivers/power/supply/qcom/qpnp-smb5.c",
     "blob": "10d4fd59e32938a8c857490fe83f3f99305554f2",
     "contract": "SMB5 writes BOOST_MODE_THRESH_3P6_V through smblib_masked_write"},
    {"path": "drivers/power/supply/qcom/smb5-reg.h",
     "blob": "39c0dc74731bb8f413e443d9492b073d0a1cd944",
     "contract": "DCDC base 0x1100, offset C4, mask C0 and 3P6 value C0"},
]
CORE, RW, OBS, INTR = 0x0c440000, 0x0c600000, 0x0e600000, 0x0e700000
APID = 9
MAILBOX, DESCRIPTORS, CODE = 0x80050000, 0x80051000, 0x80200000
DESC_SIZE = 128
DONE, FAILURE = 1, 3

PAYLOAD = """
.section .text
.global _start
_start:
    msr daifset, #15
    movz x19, #0x8005, lsl #16
wait_batch:
    ldar x0, [x19]
    cbz x0, wait_batch
    ldp x20, x21, [x19, #16]
    mov x22, #0
    mrs x23, cntfrq_el0
    movz x7, #0x4240
    movk x7, #0xf, lsl #16
    sub x27, x7, #1
    add x27, x23, x27
    udiv x27, x27, x7
    mov x24, #0
    mov w25, #0
next_command:
    cbz x21, batch_done
    ldr x0, [x20]
    ldp w1, w2, [x20, #8]
    ldp w3, w4, [x20, #16]
    ldp w5, w6, [x20, #24]
    mov w17, #0
    tbz w4, #0, issue
    tbz w4, #1, write_data
    cmp w25, #1
    b.ne skip_rmw
    bic w2, w24, w5
    and w6, w6, w5
    orr w2, w2, w6
write_data:
    str w2, [x0, #16]
    str w3, [x0, #20]
    dsb sy
issue:
    isb
read_start_counter:
    mrs x8, cntvct_el0
issue_command:
    str w1, [x0]
    dsb sy
    mov w10, #0
    mov w16, #0
poll_status:
    ldr w9, [x0, #8]
    cbnz w10, remember_poll
    mov w16, w9
remember_poll:
    add w10, w10, #1
    tbnz w9, #0, observed
    isb
    mrs x11, cntvct_el0
delay_one_us:
    isb
    mrs x12, cntvct_el0
    sub x7, x12, x11
    cmp x7, x27
    b.lo delay_one_us
    cmp w10, #1000
    b.lo poll_status
    mov w17, #1
observed:
    ldr w14, [x0, #24]
    ldr w15, [x0, #28]
    isb
read_end_counter:
    mrs x13, cntvct_el0
    b record
skip_rmw:
    mov w9, #-16
    mov w14, #0
    mov w15, #0
    mov w10, #0
    mov w16, #0
    mov w17, #2
    isb
    mrs x8, cntvct_el0
    mov x13, x8
record:
    stp w9, w14, [x20, #32]
    stp w15, w10, [x20, #40]
    stp w16, w2, [x20, #48]
    stp x8, x13, [x20, #56]
    str x23, [x20, #72]
    str w17, [x20, #80]
    add x22, x22, #1
    str x22, [x20, #88]
    mrs x18, CurrentEL
    str x18, [x20, #96]
    str x27, [x20, #104]
    mrs x18, DAIF
    str x18, [x20, #112]
    tbnz w4, #0, next
    mov w24, w14
next:
    mov w25, w9
    add x20, x20, #128
    subs x21, x21, #1
    b.ne next_command
batch_done:
    str x22, [x19, #40]
    str xzr, [x19]
    add x0, x19, #8
    mov x1, #1
    stlr x1, [x0]
    b wait_batch
"""


def write_json(path, value):
    Path(path).write_text(json.dumps(value, indent=2) + "\n")


def prepare(directory):
    asm, obj, binary = [directory / ("cpu-poll." + suffix) for suffix in ("S", "o", "bin")]
    asm.write_text(PAYLOAD)
    commands = [
        ["aarch64-linux-gnu-as", "-march=armv8-a", "-o", str(obj), str(asm)],
        ["aarch64-linux-gnu-objcopy", "-O", "binary", "-j", ".text", str(obj), str(binary)],
    ]
    for command in commands:
        subprocess.run(command, check=True)
    disassembly = subprocess.check_output(["aarch64-linux-gnu-objdump", "-d", str(obj)], text=True)
    relocations = subprocess.check_output(["aarch64-linux-gnu-readelf", "-r", str(obj)], text=True)
    assert "There are no relocations" in relocations, relocations
    assert "cntvct_el0" in disassembly.lower() and "cntfrq_el0" in disassembly.lower()
    assert "daifset" in disassembly.lower()
    symbols = subprocess.check_output(["aarch64-linux-gnu-nm", "-n", str(obj)], text=True)
    offsets = {name: int(address, 16) for address, name in
               re.findall(r"(?m)^([0-9a-f]+)\s+[tT]\s+(\S+)$", symbols)}
    markers = {name: offsets[name] for name in
               ("_start", "read_start_counter", "issue_command", "poll_status",
                "read_end_counter", "delay_one_us")}
    (directory / "cpu-poll.disassembly").write_text(disassembly)
    return binary, {"assembly_sha256": sha(asm), "object_sha256": sha(obj),
                    "binary_sha256": sha(binary), "binary_bytes": binary.stat().st_size,
                    "disassembly_sha256": sha(directory / "cpu-poll.disassembly"),
                    "relocations": relocations.strip(), "compile_commands": commands,
                    "instruction_marker_offsets": markers}


class CpuRig(Rig):
    """Existing QTest/QMP transport, with CPU execution instead of QTest time."""

    def __init__(self, qemu, directory, payload):
        self.artifacts = directory
        self.runtime = tempfile.TemporaryDirectory(prefix="spmicpu-")
        self.d = Path(self.runtime.name)
        self.irq, self.events, self.connections = {}, [], []
        self.closed = False
        self.qtlog = (directory / "qtest.jsonl").open("w")
        self.qmplog = (directory / "qmp.jsonl").open("w")
        self.log = (directory / "qemu.stderr").open("wb")
        self.cmd = [
            str(qemu), "-M", "tb371fc,ufs-enabled=off,gcc-boot-configured=off,"
                            "spmi-profile=reference,usb-reference=on",
            "-accel", "tcg,thread=multi", "-m", "128M", "-smp", "8", "-S",
            "-display", "none", "-serial", "null", "-monitor", "none",
            "-qtest", f"unix:{self.d}/qt,server=on,wait=off", "-qtest-log", "/dev/null",
            "-qmp", f"unix:{self.d}/qm,server=on,wait=off",
            "-device", f"loader,file={payload},addr={CODE:#x},cpu-num=0,force-raw=on",
            "-d", "in_asm,unimp,guest_errors", "-D", str(directory / "tcg.log"),
        ]
        self.p = subprocess.Popen(self.cmd, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=self.log)
        try:
            q = connect(self.d / "qt", self.p)
            self.connections.append(q)
            self.q = q.makefile("rwb", buffering=0)
            m = connect(self.d / "qm", self.p)
            self.connections.append(m)
            self.m = m.makefile("rwb", buffering=0)
            assert "QMP" in json.loads(self.m.readline())
            self.monitor("qmp_capabilities")
            self.command("irq_intercept_out /machine/spmi sysbus-irq")
            assert not self.monitor("query-status")["running"]
            self.write(MAILBOX, bytes(64))
        except BaseException:
            self.close()
            raise

    def command(self, line):
        assert not line.startswith(("clock_", "set_irq_in")), line
        self.qtlog.write(json.dumps({"send": line}) + "\n")
        self.qtlog.flush()
        answer = super().command(line)
        self.qtlog.write(json.dumps({"reply": answer, "irq": self.irq}) + "\n")
        self.qtlog.flush()
        return answer

    def monitor(self, name, args=None):
        self.qmplog.write(json.dumps({"execute": name, "arguments": args}) + "\n")
        self.qmplog.flush()
        answer = super().monitor(name, args)
        self.qmplog.write(json.dumps({"return": answer}) + "\n")
        self.qmplog.flush()
        return answer

    def close(self):
        if self.closed:
            return
        try:
            super().close()
        finally:
            self.closed = True
            self.qtlog.close()
            self.qmplog.close()
            self.runtime.cleanup()


def descriptors():
    entries = []

    def add(name, apid, offset, *, write=False, data=0, length=1,
            rmw=False, expected_status=DONE, expected_data=None):
        entries.append({"name": name, "apid": apid, "offset": offset,
                        "bank": RW + 0x10000 * apid if write else OBS + 0x80 * apid,
                        "command": (0 if write else 1 << 27) | (offset << 4) | (length - 1),
                        "data": data, "flags": int(write) | (2 if rmw else 0),
                        "mask": 0xc0 if rmw else 0, "value": 0xc0 if rmw else 0,
                        "expected_status": expected_status, "expected_data": expected_data})

    add("read_unrelated_reference_identity", 0, 4, expected_data=0x51)
    for index in range(32):
        seed = (0x15 + index * 7) & 0x3f
        add(f"C4_seed_{index}", APID, 0xc4, write=True, data=seed)
        add(f"C4_read_for_mask_{index}", APID, 0xc4, expected_data=seed)
        add(f"C4_CPU_masked_write_{index}", APID, 0xc4, write=True, rmw=True)
        add(f"C4_read_back_{index}", APID, 0xc4, expected_data=seed | 0xc0)
    add("read_only_identity_write_fails", 0, 4, write=True, data=0xaa,
        expected_status=FAILURE)
    add("identity_not_changed_by_failed_write", 0, 4, expected_data=0x51)
    add("unknown_span_read_returns_no_partial_data", APID, 0xc4, length=2,
        expected_status=FAILURE, expected_data=0)
    add("unknown_span_write_has_no_partial_effect", APID, 0xc4, length=2,
        write=True, data=0xaaaa, expected_status=FAILURE)
    add("C4_preserved_after_invalid_span", APID, 0xc4, expected_data=seed | 0xc0)
    return entries


def encode(entries):
    return b"".join(struct.pack("<Q6I", row["bank"], row["command"],
                                row["data"], 0, row["flags"], row["mask"], row["value"]) +
                    bytes(DESC_SIZE - 32) for row in entries)


def decode(entries, data):
    result = []
    for index, entry in enumerate(entries):
        base = index * DESC_SIZE
        status, rd0, rd1, polls, first, wd0 = struct.unpack_from("<6I", data, base + 32)
        started, ended, frequency = struct.unpack_from("<3Q", data, base + 56)
        result_flags = struct.unpack_from("<I", data, base + 80)[0]
        ordinal, el, delay, daif = struct.unpack_from("<4Q", data, base + 88)
        result.append({**entry, "status": status, "rdata0": rd0, "rdata1": rd1,
                       "polls": polls, "first_status": first, "actual_wdata0": wd0,
                       "started_counter": started, "ended_counter": ended,
                       "counter_frequency": frequency, "udelay_counter_ticks": delay,
                       "result_flags": result_flags, "ordinal": ordinal,
                       "current_el": el, "daif": daif,
                       "elapsed_ns": (ended - started) * 1_000_000_000 // frequency
                                     if frequency and ended >= started else None})
    return result


def trace_execution(trace, payload, markers):
    """Validate executed instruction bytes, including QEMU's OBJD-T fallback."""
    code = payload.read_bytes()
    covered, blocks = set(), 0
    if "OBJD-T:" in trace:
        for part in trace.split("----------------"):
            address = re.search(r"(?m)^0x([0-9a-fA-F]+):", part)
            words = re.findall(r"(?m)^OBJD-T:\s*([0-9a-fA-F]+)$", part)
            if not address or not words:
                continue
            offset = int(address[1], 16) - CODE
            raw = bytes.fromhex("".join(words))
            assert 0 <= offset and offset + len(raw) <= len(code)
            assert code[offset:offset + len(raw)] == raw
            covered.update(range(offset, offset + len(raw)))
            blocks += 1
        kind = "QEMU OBJD-T instruction bytes"
    else:
        # The normal disassembler prints an AArch64 32-bit instruction word.
        for address, word in re.findall(
                r"(?m)^0x([0-9a-fA-F]+):\s+([0-9a-fA-F]{8})\s+", trace):
            offset = int(address, 16) - CODE
            if not 0 <= offset <= len(code) - 4:
                continue
            raw = bytes.fromhex(word)
            assert code[offset:offset + 4] in (raw, raw[::-1])
            covered.update(range(offset, offset + 4))
            blocks += 1
        kind = "QEMU decoded AArch64 instruction words"
    mandatory = {name: off for name, off in markers.items() if name != "delay_one_us"}
    assert blocks and all(set(range(off, off + 4)) <= covered for off in mandatory.values())
    return {"format": kind, "verified_blocks_or_instructions": blocks,
            "verified_unique_bytes": len(covered), "mandatory_markers": mandatory,
            "udelay_loop_executed": set(range(markers["delay_one_us"],
                                             markers["delay_one_us"] + 4)) <= covered}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    args.qemu, args.out = args.qemu.resolve(), args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    report = {"schema_version": 1, "suite": "SPMI actual CPU bounded polling",
              "qemu_sha256": sha(args.qemu), "test_sha256": sha(__file__),
              "helper_sha256": sha(Path(__file__).with_name("test_ufs_sm8250.py")),
              "vendor_commit": PIN, "sources": SOURCES,
              "cpu_execution": "MTTCG CPU0, other CPUs retain board reset state",
              "QTest_clock_advance_used": False, "transaction_delay_changed": False,
              "private_inputs_used": False, "forced_completion_used": False,
              "checks": [], "passed": False}
    rig = None
    started = time.monotonic()

    def check(condition, name, detail=None):
        row = {"name": name, "passed": bool(condition)}
        if detail is not None:
            row["detail"] = detail
        report["checks"].append(row)
        print(("PASS" if condition else "FAIL"), name, flush=True)

    try:
        payload, report["payload"] = prepare(args.out)
        rig = CpuRig(args.qemu, args.out, payload)
        delay = rig.monitor("qom-get", {"path": "/machine/spmi",
                                      "property": "transaction-delay-ns"})
        assert delay == 1000
        report["transaction_delay_ns"] = delay
        check((rig.r(CORE + 0x900 + 4 * APID) >> 8) & 0xfff == 0x211,
              "explicit_reference_maps_APID9_to_SID2_DCDC")
        watched = [OBS + 0x80 + off for off in (0, 8, 0x18, 0x1c)]
        watched += [RW + 0x10000 + off for off in (0, 8, 0x10, 0x14, 0x18, 0x1c)]
        watched += [INTR, RW + APID * 0x10000 + 0x100, RW + APID * 0x10000 + 0x104]
        isolated_before = {hex(addr): rig.r(addr) for addr in watched}
        assert rig.r(INTR) == 0 and not rig.irq.get(0, False)
        entries = descriptors()
        rig.write(DESCRIPTORS, encode(entries))
        rig.write(MAILBOX + 16, struct.pack("<2Q", DESCRIPTORS, len(entries)))
        rig.write(MAILBOX, struct.pack("<2Q", 1, 0))
        rig.monitor("cont")
        deadline = time.monotonic() + 20
        # Reading only RAM every 20 ms avoids driving STATUS completion from
        # QTest or draining deadlines with clock_step during CPU polling.
        while True:
            time.sleep(0.02)
            if struct.unpack("<Q", rig.read(MAILBOX + 8, 8))[0] == 1:
                break
            if time.monotonic() > deadline:
                raise TimeoutError("CPU polling payload did not complete")
        rig.monitor("stop")
        completed = struct.unpack("<Q", rig.read(MAILBOX + 40, 8))[0]
        rows = decode(entries, rig.read(DESCRIPTORS, len(entries) * DESC_SIZE))
        write_json(args.out / "transactions.json", rows)
        report["transactions_sha256"] = sha(args.out / "transactions.json")
        report["transaction_count"] = len(rows)
        report["CPU_timeout_count"] = sum(row["result_flags"] == 1 for row in rows)
        report["CPU_skipped_RMW_count"] = sum(row["result_flags"] == 2 for row in rows)
        report["immediate_busy_observations"] = sum(row["first_status"] == 0 for row in rows)
        report["poll_count_range"] = [min(row["polls"] for row in rows),
                                      max(row["polls"] for row in rows)]
        check(completed == len(entries) and
              all(row["ordinal"] == index + 1 and row["current_el"] in (4, 8)
                  for index, row in enumerate(rows)),
              "real_CPU_executed_every_transaction_in_order")
        check(all(row["daif"] & 0x3c0 == 0x3c0 for row in rows),
              "CPU_polling_keeps_interrupts_masked")
        check(all(row["result_flags"] == 0 and 1 <= row["polls"] <= 1000
                  for row in rows), "all_commands_complete_within_vendor_poll_budget",
              {"timeouts": report["CPU_timeout_count"],
               "skipped_RMW": report["CPU_skipped_RMW_count"],
               "poll_count_range": report["poll_count_range"]})
        check(all(row["counter_frequency"] > 0 and
                  row["udelay_counter_ticks"] * 1_000_000 >= row["counter_frequency"]
                  for row in rows), "CPU_udelay_uses_at_least_one_microsecond_of_real_counter_time")
        check(all(row["ended_counter"] >= row["started_counter"] and
                  (row["ended_counter"] - row["started_counter"] + 1) * 1_000_000 >=
                  row["counter_frequency"] for row in rows if not row["result_flags"]),
              "completion_is_not_observed_before_the_model_delay_with_counter_quantization")
        check(all(row["status"] == row["expected_status"] for row in rows),
              "DONE_FAILURE_statuses_follow_the_actual_transaction")
        c4 = [row for row in rows if row["name"].startswith("C4_")]
        check(all(row["expected_data"] is None or
                  row["rdata0"] == row["expected_data"] and row["rdata1"] == 0
                  for row in c4), "C4_readback_preserves_all_synthetic_low_six_bits")
        masked = [row for row in rows if "CPU_masked_write" in row["name"]]
        check(len(masked) == 32 and all(row["actual_wdata0"] ==
              ((0x15 + index * 7) & 0x3f) | 0xc0 for index, row in enumerate(masked)),
              "CPU_performs_32_source_correct_C0_masked_writes_from_previous_read")
        failures = [row for row in rows if row["expected_status"] == FAILURE]
        check(len(failures) == 3 and all(row["status"] == FAILURE and
              row["rdata0"] == 0 and row["rdata1"] == 0 for row in failures),
              "invalid_span_and_RO_writes_fail_without_partial_read_data")
        check(all(row["rdata0"] == row["expected_data"] for row in rows
                  if row["name"] in ("identity_not_changed_by_failed_write",
                                     "C4_preserved_after_invalid_span")),
              "failed_writes_leave_identity_and_C4_unchanged")
        isolated_after = {hex(addr): rig.r(addr) for addr in watched}
        rig.r(MAILBOX)
        check(isolated_after == isolated_before and not rig.irq.get(0, False),
              "unrelated_APID_channels_and_interrupt_latches_stay_unchanged")
        report["isolation"] = {"before": isolated_before, "after": isolated_after,
                               "irq_asserted_after": rig.irq.get(0, False)}
        rig.close()
        report["qemu_returncode"] = rig.p.returncode
        check(rig.p.returncode == 0, "QEMU_exits_normally_after_real_CPU_execution")
        trace = (args.out / "tcg.log").read_text(errors="replace")
        report["executed_instruction_evidence"] = trace_execution(
            trace, payload, report["payload"]["instruction_marker_offsets"])
        check(True, "TCG_execution_trace_matches_payload_command_STATUS_and_counters",
              report["executed_instruction_evidence"])
        report["tcg_trace_sha256"] = sha(args.out / "tcg.log")
        report["qemu_stderr_sha256"] = sha(args.out / "qemu.stderr")
        report["qemu_unchanged"] = sha(args.qemu) == report["qemu_sha256"]
        report["test_unchanged"] = sha(__file__) == report["test_sha256"]
        check(report["qemu_unchanged"] and report["test_unchanged"],
              "frozen_binary_and_test_remain_unchanged")
        report["passed"] = all(row["passed"] for row in report["checks"])
    except BaseException:
        report["error"] = traceback.format_exc()
    finally:
        if rig is not None:
            rig.close()
        report["check_count"] = len(report["checks"])
        report["elapsed_seconds"] = time.monotonic() - started
        write_json(args.out / "result.json", report)
        print(json.dumps({k: report.get(k) for k in
                          ("passed", "check_count", "transaction_count", "CPU_timeout_count",
                           "CPU_skipped_RMW_count", "qemu_returncode", "error")}, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

