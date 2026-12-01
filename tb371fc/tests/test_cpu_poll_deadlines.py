#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Real MTTCG CPU polling of LLCC and GPU CX reference completion deadlines.

The CPU uses the Linux LLCC 100us and GDSC 1500us poll budgets. QTest supplies
reference configuration before execution, then observes RAM only. No host clock
advance, forced completion, cache datapath, GPU execution or physical claim.
"""
import argparse
import json
from pathlib import Path
import struct
import subprocess
import tempfile
import time
import traceback

from test_ufs_sm8250 import Rig, connect, sha
from test_llcc_sm8250 import BCAST, CAD, PCB, WRSC, BY_SID, FINAL_FLAGS

if not __debug__:
    raise SystemExit("Assertions must remain enabled")

CODE, MAILBOX, DATA, STRIDE = 0x80200000, 0x80050000, 0x80051000, 112
CX_CONTROL, CX_STATUS, POWER = 0x03d9106c, 0x03d91540, 1 << 31
PAYLOAD = """
.section .text
.global _start
_start:
    msr daifset, #15
    movz x19, #0x8005, lsl #16
    mrs x23, cntfrq_el0
    movz x25, #0x4240
    movk x25, #0xf, lsl #16
wait_batch:
    ldar x0, [x19]
    cbz x0, wait_batch
    ldp x20, x21, [x19, #16]
    mov x22, #0
next_command:
    ldp x0, x1, [x20]
    ldp w2, w3, [x20, #16]
    ldp w4, w5, [x20, #24]
    ldp w6, w7, [x20, #32]
    ldr w8, [x20, #40]
    mrs x9, cntvct_el0
command_write:
    str w2, [x0]
    tbz w8, #0, start_poll
command_falling_edge:
    str w3, [x0]
start_poll:
    mrs x12, cntvct_el0
    mul x13, x23, x6
    add x13, x13, x25
    sub x13, x13, #1
    udiv x13, x13, x25
    add x10, x12, x13
    mul x14, x23, x7
    add x14, x14, x25
    sub x14, x14, #1
    udiv x14, x14, x25
    add x14, x12, x14
delay_before_read:
    mrs x11, cntvct_el0
    cmp x11, x14
    b.lo delay_before_read
    tbz w8, #1, begin_poll
    // SID1's elapsed activation must precede this later attribute mutation.
    movz x0, #0x1008
    movk x0, #0x0962, lsl #16
    ldr w2, [x0]
    eor w2, w2, #1
    str w2, [x0]
begin_poll:
    mov w15, #0
poll_status:
    ldr w16, [x1]
    add w15, w15, #1
    and w17, w16, w4
    cmp w17, w5
    b.eq success
    mrs x11, cntvct_el0
    cmp x11, x10
    b.lo poll_status
    // Like read_poll_timeout(), take one final observation at the deadline.
    ldr w16, [x1]
    add w15, w15, #1
    and w17, w16, w4
    cmp w17, w5
    b.eq success
    mov w18, #1
    b save_result
success:
    mov w18, #0
save_result:
    mrs x11, cntvct_el0
    stp w16, w15, [x20, #48]
    mrs x0, currentel
    stp w18, w0, [x20, #56]
    stp x9, x11, [x20, #64]
    mrs x0, daif
    stp x23, x0, [x20, #80]
    stp x12, x13, [x20, #96]
    add x22, x22, #1
    str x22, [x19, #32]
    add x20, x20, #112
    subs x21, x21, #1
    b.ne next_command
    str xzr, [x19]
    mov x0, #1
    add x1, x19, #8
    stlr x0, [x1]
    b wait_batch
"""


class CpuRig(Rig):
    def __init__(self, qemu, out, payload):
        self.runtime = tempfile.TemporaryDirectory(prefix="pollcpu-")
        self.d = Path(self.runtime.name)
        self.connections, self.events, self.irq = [], [], {}
        self.closed = self.executing = False
        self.log = (out / "qemu.stderr").open("wb")
        self.qtlog = (out / "qtest.jsonl").open("w")
        self.cmd = [str(qemu), "-M", "tb371fc,ufs-enabled=off,gcc-boot-configured=off,"
                    "rpmh-profile=off,rpmh-boot-configured=off", "-accel", "tcg,thread=multi",
                    "-m", "128M", "-smp", "8", "-S", "-display", "none", "-serial", "null",
                    "-monitor", "none", "-global", "qcom-sm8250-llcc.enabled-reference=on",
                    "-global", "qcom-gpu-cx-gdsc.boot-collapsed-reference=on",
                    "-qtest", f"unix:{self.d}/qt,server=on,wait=off", "-qtest-log", "/dev/null",
                    "-qmp", f"unix:{self.d}/qm,server=on,wait=off",
                    "-device", f"loader,file={payload},addr={CODE:#x},cpu-num=0,force-raw=on",
                    "-d", "in_asm,unimp,guest_errors", "-D", str(out / "tcg.log")]
        (out / "command.json").write_text(json.dumps(self.cmd, indent=2) + "\n")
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
            self.write(MAILBOX, bytes(64))
        except BaseException:
            self.close()
            raise

    def command(self, line):
        parts = line.split()
        assert not parts[0].startswith("clock_")
        if self.executing:
            assert parts[0] == "read" and MAILBOX <= int(parts[1], 0) < CODE, line
        answer = super().command(line)
        self.qtlog.write(json.dumps({"command": line, "reply": answer,
                                    "cpu_transactions_active": self.executing}) + "\n")
        self.qtlog.flush()
        return answer

    def get(self, path, name):
        return self.monitor("qom-get", {"path": path, "property": name})

    def close(self):
        if not self.closed:
            try:
                super().close()
            finally:
                self.closed = True
                self.qtlog.close()
                self.runtime.cleanup()


def entry(name, control, status, first, second, mask, expected, budget, delay=0,
          timeout=False, mutate=False):
    return dict(name=name, control=control, status=status, first=first, second=second,
                mask=mask, expected=expected, budget_us=budget, delay_us=delay,
                expected_timeout=timeout, mutate_sid1_attr_after_delay=mutate)


def run_batch(rig, entries):
    data = b"".join(struct.pack("<2Q7I", e["control"], e["status"], e["first"],
                               e["second"] or 0, e["mask"], e["expected"], e["budget_us"],
                               e["delay_us"], int(e["second"] is not None) |
                               (int(e["mutate_sid1_attr_after_delay"]) << 1)) + bytes(68)
                    for e in entries)
    assert len(data) == len(entries) * STRIDE and DATA + len(data) < CODE
    # Keep each request below the existing transport's single socket write.
    for offset in range(0, len(data), 4096):
        rig.write(DATA + offset, data[offset:offset + 4096])
    rig.write(MAILBOX, struct.pack("<4Q", 1, 0, DATA, len(entries)) + bytes(32))
    rig.executing = True
    rig.monitor("cont")
    deadline = time.monotonic() + 20
    while struct.unpack("<Q", rig.read(MAILBOX + 8, 8))[0] != 1:
        if time.monotonic() >= deadline:
            raise TimeoutError("CPU did not complete bounded polling batch")
        time.sleep(.02)
    rig.monitor("stop")
    rig.executing = False
    assert struct.unpack("<Q", rig.read(MAILBOX + 32, 8))[0] == len(entries)
    raw = b"".join(rig.read(DATA + offset, min(4096, len(data) - offset))
                   for offset in range(0, len(data), 4096))
    result = []
    for i, e in enumerate(entries):
        status, polls, timeout, el, start, end, frequency, daif, poll_start, ticks = \
            struct.unpack_from("<4I6Q", raw, i * STRIDE + 48)
        result.append({**e, "observed_status": status, "polls": polls, "timeout": timeout,
                       "current_el": el, "daif": daif, "started": start, "ended": end,
                       "frequency": frequency, "poll_started": poll_start,
                       "budget_ticks": ticks})
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.qemu, args.out = args.qemu.resolve(), args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    report = dict(suite="LLCC and GPU CX actual CPU poll deadlines", passed=False,
                  qemu_sha256=sha(args.qemu), test_sha256=sha(__file__),
                  host_clock_advance=False, forced_completion=False, rows=[])
    rig = None
    try:
        source, obj, payload = (args.out / x for x in ("poll.S", "poll.o", "poll.bin"))
        source.write_text(PAYLOAD)
        subprocess.run(["aarch64-linux-gnu-as", "-o", str(obj), str(source)], check=True)
        relocs = subprocess.check_output(["aarch64-linux-gnu-readelf", "-r", str(obj)], text=True)
        assert "There are no relocations" in relocs
        subprocess.run(["aarch64-linux-gnu-objcopy", "-O", "binary", "-j", ".text",
                        str(obj), str(payload)], check=True)
        report["payload_sha256"] = sha(payload)
        rig = CpuRig(args.qemu, args.out, payload)
        assert rig.get("/machine/llcc", "transition-delay-ns") == 1000
        assert rig.get("/machine/gpu-cx-gdsc", "transition-ns") == 1000
        for sid in (1, 13, 31, 12):
            row = BY_SID[sid]
            rig.w(BCAST + 0x21000 + 8 * sid, row[1])
            rig.w(BCAST + 0x21004 + 8 * sid, row[2])
        rig.w(BCAST + CAD, 0)
        rig.w(BCAST + WRSC, 0)  # SID12 needs WRSC=1: retain a real invalid recipe.
        rig.w(BCAST + PCB, FINAL_FLAGS[PCB])
        assert all(rig.get("/machine/llcc", f"slice{sid}.recipe-valid") is True
                   for sid in (1, 13, 31))
        assert rig.get("/machine/llcc", "slice12.recipe-valid") is False
        for name, value in (("parent-on", 1), ("parent-known", 1),
                            ("external-vote", 0), ("external-known", 1)):
            rig.command(f"set_irq_in /machine/gpu-cx-gdsc {name} 0 {value}")
        # Let initial reference collapse complete before the measured batch.
        # CPU waits in RAM; neither QTest clock_step nor MMIO is used here.
        rig.monitor("cont")
        time.sleep(.02)
        rig.monitor("stop")
        assert rig.get("/machine/gpu-cx-gdsc", "state-known") is True
        assert rig.get("/machine/gpu-cx-gdsc", "power-on") is False
        entries = []
        for cycle in range(256):
            for sid in (1, 13, 31):
                for active in (True, False):
                    entries.append(entry(f"llcc.{sid}.{cycle}.{int(active)}",
                                         BCAST + sid * 0x1000, BCAST + sid * 0x1000 + 4,
                                         3 if active else 5, 2 if active else 4,
                                         3, 1 if active else 2, 100))
        entries.append(entry("llcc.invalid_recipe", BCAST + 0xc000, BCAST + 0xc004,
                             3, 2, 3, 1, 100, timeout=True))
        for cycle in range(128):
            for active in (True, False):
                entries.append(entry(f"gpu-cx.{cycle}.{int(active)}", CX_CONTROL, CX_STATUS,
                                     0x282000 if active else 0x282001, None,
                                     POWER, POWER if active else 0, 1500, delay=1))
        entries.append(entry("llcc.elapsed_before_attr_change", BCAST + 0x1000,
                             BCAST + 0x1004, 3, 2, 3, 1, 100, delay=10, mutate=True))
        report["rows"] = run_batch(rig, entries)
        rig.command("set_irq_in /machine/gpu-cx-gdsc parent-on 0 0")
        report["rows"] += run_batch(rig, [entry("gpu-cx.parent_off", CX_CONTROL, CX_STATUS,
                                               0x282000, None, POWER, POWER, 1500, delay=1,
                                               timeout=True)])
        checks = {
            "actual_CPU_context": all(r["current_el"] in (4, 8) and r["daif"] & 0x3c0 == 0x3c0
                                      and r["polls"] > 0 for r in report["rows"]),
            "unchanged_Linux_poll_budgets": all(r["frequency"] > 0 and r["budget_ticks"] ==
                (r["frequency"] * r["budget_us"] + 999999) // 1000000 for r in report["rows"]),
            "valid_operations_complete_invalid_operations_timeout": all(
                r["timeout"] == int(r["expected_timeout"]) for r in report["rows"]),
            "observed_status_follows_operation": all(r["timeout"] or
                r["observed_status"] & r["mask"] == r["expected"] for r in report["rows"]),
            "negative_controls_remain_known_inactive_until_deadline": all(
                r["observed_status"] == (2 if r["name"].startswith("llcc.") else 0) and
                r["ended"] - r["poll_started"] >= r["budget_ticks"]
                for r in report["rows"] if r["expected_timeout"]),
        }
        rig.close()
        checks["normal_QEMU_exit_and_reap"] = rig.p.returncode == 0
        checks["binary_and_fixture_unchanged"] = sha(args.qemu) == report["qemu_sha256"] and \
            sha(__file__) == report["test_sha256"]
        report["checks"] = checks
        report["unexpected_timeouts"] = [r["name"] for r in report["rows"]
                                          if r["timeout"] and not r["expected_timeout"]]
        report["qemu_returncode"] = rig.p.returncode
        report["tcg_trace_sha256"] = sha(args.out / "tcg.log")
        report["qtest_log_sha256"] = sha(args.out / "qtest.jsonl")
        report["passed"] = all(checks.values())
    except BaseException:
        report["error"] = traceback.format_exc()
    finally:
        if rig is not None:
            rig.close()
            report["qemu_returncode"] = rig.p.returncode
            report["child_reaped"] = rig.p.poll() is not None
        (args.out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({k: v for k, v in report.items() if k != "rows"}, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
