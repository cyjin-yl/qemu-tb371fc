#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise legacy UTRLCLR with actual translated DMA and asynchronous SCSI.

A delayed null-co backend creates outstanding reads without private media.
Cancellation does not roll back data DMA that happened before the clear.
No guest kernel, physical storage, MCQ cancellation, or silicon is claimed.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import struct
import subprocess
import tempfile
import time
import traceback

from test_ufs_sm8250 import connect, GCC, HCI, UTRL, sha
from test_ufs_migration import UFSRig, setup, TABLE, PTE_RW, APPS, CB
from test_ufs_ice_reference import ICE, ICE_CLOCK, ADV, SLOT, CFG, program

if not __debug__:
    raise SystemExit("Acceptance checks require assertions; do not use -O.")

DBR, CLR, CNR, IS = (HCI + x for x in (0x58, 0x5c, 0x64, 0x20))
LATENCY_NS = 1_000_000_000
MASK32 = 0xffffffff
EXPECTED_CHECKS = 35
CANARY = b"\xa5" * 512
DATA_CANARY = b"\xcc" * 4096
SLOTS = (0, 1, 3, 5, 7, 31)
TRACE_EVENTS = (
    "ufs_process_db", "ufs_process_req", "ufs_complete_req",
    "ufs_sendback_req", "ufs_exec_scsi_cmd", "ufs_exec_nop_cmd",
    "ufs_crypto_request_start", "ufs_err_crypto_request",
    "ufs_err_dma_read_utrd", "ufs_err_dma_read_prdt",
    "ufs_err_dma_read_req_upiu", "ufs_err_dma_write_rsp_upiu",
    "scsi_req_cancel", "scsi_req_data_canceled",
)


def cmd_pa(slot):
    return 0x80030000 + slot * 4096


def data_pa(slot):
    return 0x80100000 + slot * 4096


class ClearRig(UFSRig):
    """Use the existing UFS protocol helpers with an explicitly delayed backend."""

    def __init__(self, qemu, directory, *, incoming=False):
        self.d = directory
        self.irq, self.events, self.connections = {}, [], []
        self.clock_ns = 0
        self.tmp = tempfile.TemporaryDirectory(prefix="ufsclr-")
        sockets = Path(self.tmp.name)
        self.log = (directory / "qemu.stderr").open("wb")
        self.protocol = (directory / "protocol.log").open("w")
        self.trace_path = directory / "qemu.trace"
        events = directory / "trace-events"
        events.write_text("\n".join(TRACE_EVENTS) + "\n")
        self.cmd = [
            str(qemu), "-M", "tb371fc,ufs-crypto-reference=on",
            "-accel", "qtest", "-m", "128M", "-S",
            "-display", "none", "-serial", "null", "-monitor", "none",
            "-qtest", f"unix:{sockets}/qtest,server=on,wait=off",
            "-qtest-log", "/dev/null",
            "-qmp", f"unix:{sockets}/qmp,server=on,wait=off",
            "-blockdev", "driver=null-co,node-name=disk0,size=67108864,"
                         f"read-zeroes=on,latency-ns={LATENCY_NS}",
            "-device", "ufs-lu,bus=ufs0,drive=disk0,lun=0",
            "-d", "guest_errors,unimp", "-D", str(self.trace_path),
            "-trace", f"events={events}",
        ]
        if incoming:
            self.cmd += ["-incoming", "defer"]
        (directory / "command.json").write_text(json.dumps(self.cmd, indent=2) + "\n")
        self.p = subprocess.Popen(self.cmd, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=self.log)
        try:
            q = connect(sockets / "qtest", self.p)
            q.settimeout(15)
            self.connections.append(q)
            self.q = q.makefile("rwb", buffering=0)
            m = connect(sockets / "qmp", self.p)
            m.settimeout(15)
            self.connections.append(m)
            self.m = m.makefile("rwb", buffering=0)
            assert "QMP" in json.loads(self.m.readline())
            self.monitor("qmp_capabilities")
            self.command("irq_intercept_out /machine/ufs sysbus-irq")
        except BaseException:
            self.close()
            raise

    def command(self, line):
        self.protocol.write("QTEST " + line + "\n")
        self.protocol.flush()
        return super().command(line)

    def monitor(self, name, args=None):
        self.protocol.write("QMP " + json.dumps({"execute": name, "arguments": args}) + "\n")
        self.protocol.flush()
        return super().monitor(name, args)

    def batch(self, lines):
        """Place both short QTest commands in one write, then collect both replies."""
        self.protocol.write("QTEST-BATCH " + json.dumps(lines) + "\n")
        self.protocol.flush()
        self.q.write(("\n".join(lines) + "\n").encode())
        for line in lines:
            while True:
                answer = self.q.readline().decode().strip()
                if answer.startswith("IRQ "):
                    _, state, number = answer.split()
                    self.irq[int(number)] = state == "raise"
                    continue
                assert answer.startswith("OK"), (line, answer)
                break

    def trace(self):
        return self.trace_path.read_text(errors="replace") if self.trace_path.exists() else ""

    def event_lines(self, event, slot, start):
        pattern = re.compile(r"\bslot " + str(slot) + r"(?:\D|$)")
        return [line for line in self.trace()[start:].splitlines()
                if event + " " in line and pattern.search(line)]

    def wait_event(self, event, slot, start):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            self.r(DBR)  # QTest barrier; no synthetic request-state injection.
            found = self.event_lines(event, slot, start)
            if found:
                return found
            time.sleep(.001)
        raise AssertionError((event, slot, self.trace()[start:]))

    def close(self):
        if getattr(self, "_closed", False):
            return
        self._closed = True
        cleanup = {"forced_terminate": False, "forced_kill": False,
                   "signals_to_preexisting_processes": False}
        try:
            if hasattr(self, "p") and self.p.poll() is None and hasattr(self, "m"):
                try:
                    self.monitor("quit")
                    cleanup["quit_acknowledged"] = True
                except (OSError, ValueError, AssertionError):
                    cleanup["quit_acknowledged"] = False
            if hasattr(self, "p"):
                try:
                    self.p.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    cleanup["forced_terminate"] = True
                    self.p.terminate()
                    try:
                        self.p.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        cleanup["forced_kill"] = True
                        self.p.kill()
                        self.p.wait()
                cleanup["exit_code"] = self.p.returncode
                cleanup["actually_waited_and_reaped"] = True
        finally:
            for name in ("q", "m"):
                if hasattr(self, name):
                    getattr(self, name).close()
            for connection in self.connections:
                connection.close()
            self.log.close()
            self.protocol.close()
            self.tmp.cleanup()
            (self.d / "cleanup.json").write_text(json.dumps(cleanup, indent=2) + "\n")
            self.cleanup = cleanup


def clear_notifications(r):
    r.w(IS, MASK32)
    r.w(CNR, MASK32)
    assert notifications(r) == (0, 0, False)


def notifications(r):
    status, complete = r.r(IS), r.r(CNR)
    return status, complete, r.irq.get(0, False)


def prepare(r, slot, *, scsi=False, encrypted=False, bad_upiu=False,
            bad_response=False):
    command, payload = cmd_pa(slot), data_pa(slot)
    r.write(command, bytes(4096))
    r.write(command + 1024, CANARY)
    r.write(payload, DATA_CANARY)
    if scsi:
        request = bytes([1, 0x40, 0, slot, 0, 0, 0, 0, 0, 0, 0, 0])
        request += struct.pack(">I", 4096)
        request += bytes([0x28, 0]) + struct.pack(">I", 17) + bytes([0, 0, 1, 0])
        request = request.ljust(32, b"\0")
        r.write(command + 2048,
                struct.pack("<QII", r.dma_address(payload), 0, 4095))
    else:
        request = bytes([0, 0, 0, slot]) + bytes(28)
    r.write(command, request)
    header = 0x11000000 | (0x04000000 if scsi else 0)
    if encrypted:
        header |= (1 << 23) | SLOT
    descriptor = struct.pack(
        "<6I4H", header, 0, 15, 0,
        0x600000 if bad_upiu else r.dma_address(command), 0,
        128, 0x8000 if bad_response else 256, 1 if scsi else 0, 512)
    r.write(UTRL + slot * 32, descriptor)


def snapshot(r, slot):
    return r.read(UTRL + slot * 32, 32), r.read(cmd_pa(slot) + 1024, 512)


def ocs(r, slot):
    return struct.unpack("<I", r.read(UTRL + slot * 32 + 8, 4))[0] & 255


def start(r, *slots):
    r.w(DBR, sum(1 << slot for slot in slots))


def clear(r, *slots):
    r.w(CLR, MASK32 ^ sum(1 << slot for slot in slots))


def finish(r, slot):
    r.wait(lambda: not r.r(DBR) & (1 << slot), "UTRL completion")
    return ocs(r, slot), r.read(cmd_pa(slot) + 1024, 512)


def clear_translation_fault(r):
    # setup() leaves SCTLR.HUPCF clear. A pending context fault therefore
    # blocks later client DMA until the guest performs the architectural W1C.
    r.w(CB + 0x58, MASK32)
    r.w(APPS + 0x48, MASK32)
    assert not r.r(CB + 0x58) & 0x800001fe


def normal_nop(r, slot):
    clear_translation_fault(r)
    prepare(r, slot)
    start(r, slot)
    status, response = finish(r, slot)
    return status == 0 and response[0] == 0x20 and response[3] == slot


def finish_migration(r):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        state = r.monitor("query-migrate")
        if state.get("status") in ("completed", "failed", "cancelled"):
            return state
        time.sleep(.01)
    raise AssertionError("migration timed out")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    args.qemu, args.out = args.qemu.resolve(), args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    inputs = [Path(__file__).resolve()]
    inputs += [Path(__file__).with_name(name) for name in (
        "test_ufs_sm8250.py", "test_ufs_migration.py",
        "test_ufs_ice_reference.py", "test_geni_migration.py")]
    inputs.append(Path(__file__).resolve().parents[1] / "docs/ufs-qmp-registers.json")
    report = {
        "schema_version": 1, "kind": "ufs-legacy-utrl-clear",
        "scope": __doc__, "passed": False, "checks": [], "processes": [],
        "expected_checks": EXPECTED_CHECKS,
        "qemu_sha256": sha(args.qemu),
        "test_inputs": {str(path): sha(path) for path in inputs},
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "backend": {"driver": "null-co", "latency_ns": LATENCY_NS,
                    "read_zeroes": True, "persistent_media": False},
        "observed_request_states": [], "crypto_cancel_iterations": [],
        "private_inputs_used": False, "guest_kernel_executed": False,
        "mcq_cancellation_claimed": False,
        "cancellation_rolls_back_prior_data_dma": False,
    }
    live = None
    began = time.monotonic()

    def check(name, condition, detail=None):
        row = {"name": name, "passed": bool(condition)}
        if detail is not None:
            row["detail"] = detail
        report["checks"].append(row)
        assert condition, row

    def launch(name, incoming=False):
        nonlocal live
        assert live is None
        directory = args.out / name
        directory.mkdir()
        live = ClearRig(args.qemu, directory, incoming=incoming)
        report["processes"].append({"name": name, "command": live.cmd})
        return live

    def close():
        nonlocal live
        if live is not None:
            live.close()
            report["processes"][-1]["cleanup"] = live.cleanup
            assert live.cleanup["exit_code"] == 0 and not (
                live.cleanup["forced_terminate"] or live.cleanup["forced_kill"])
            live = None

    def no_sendback(r, slots, mark):
        return all(not r.event_lines("ufs_sendback_req", slot, mark) for slot in slots)

    try:
        r = launch("source")
        setup(r)
        for slot in SLOTS:
            for physical in (cmd_pa(slot), data_pa(slot)):
                r.qwrite(TABLE + 0x2000 + (r.dma_address(physical) >> 12) * 8,
                         physical | PTE_RW)
        check("thirty-two-translated-legacy-slots", (r.r(HCI) & 31) == 31)
        clear_notifications(r)
        check("ordinary-nop-completes-and-notifies", normal_nop(r, 1) and
              r.r(CNR) == 2 and notifications(r)[2])
        preserved = notifications(r)

        mark = len(r.trace())
        for slot in (3, 31):
            prepare(r, slot, bad_upiu=True)
            clear_translation_fault(r)
            start(r, slot)
            r.wait_event("ufs_err_dma_read_req_upiu", slot, mark)
        saved = {slot: snapshot(r, slot) for slot in (3, 31)}
        check("both-running-dma-failures-observed",
              r.r(DBR) == (1 << 3 | 1 << 31) and notifications(r) == preserved)
        report["observed_request_states"].append(
            {"state": "RUNNING", "evidence": "request-UPIU DMA failure in both slots"})
        r.w(CLR, MASK32)
        check("write-ones-preserve-all-pending-bits",
              r.r(DBR) == (1 << 3 | 1 << 31) and
              all(snapshot(r, slot) == saved[slot] for slot in saved))
        clear(r, 31)  # The original driver's 0x7fffffff write.
        check("write-zero-selects-highest-slot", r.r(DBR) == 1 << 3)
        check("clear-preserves-existing-cnr-is-and-irq",
              notifications(r) == preserved and snapshot(r, 31) == saved[31] and
              no_sendback(r, (31,), mark))
        clear(r, 31)
        check("idle-slot-clear-is-idempotent", r.r(DBR) == 1 << 3 and
              snapshot(r, 31) == saved[31] and notifications(r) == preserved)
        r.w(CLR, 0)
        check("write-all-zeroes-clears-remaining-slot", r.r(DBR) == 0 and
              snapshot(r, 3) == saved[3] and notifications(r) == preserved)
        r.step(2_000_000)
        check("late-bhs-do-not-complete-withdrawn-requests", r.r(DBR) == 0 and
              no_sendback(r, (3, 31), mark) and notifications(r) == preserved)
        clear_notifications(r)
        check("running-failure-slot-reuses-after-clear", normal_nop(r, 31))

        clear_notifications(r)
        prepare(r, 5, bad_response=True)
        mark = len(r.trace())
        start(r, 5)
        r.wait_event("ufs_err_dma_write_rsp_upiu", 5, mark)
        saved_error = snapshot(r, 5)
        check("response-dma-error-state-observed", r.r(DBR) == 1 << 5 and
              notifications(r) == (0, 0, False))
        report["observed_request_states"].append(
            {"state": "ERROR", "evidence": "response-UPIU DMA failure after NOP completion"})
        clear(r, 5)
        r.step()
        check("error-state-clears-without-response-or-irq", r.r(DBR) == 0 and
              snapshot(r, 5) == saved_error and notifications(r) == (0, 0, False))
        check("error-slot-reuses-after-clear", normal_nop(r, 5))

        clear_notifications(r)
        prepare(r, 7, bad_upiu=True)
        ready_saved = snapshot(r, 7)
        mark = len(r.trace())
        r.batch([f"writel {DBR:#x} {1 << 7:#x}",
                 f"writel {CLR:#x} {MASK32 ^ (1 << 7):#x}"])
        r.step()
        check("ready-state-withdrawn-before-execution",
              bool(r.event_lines("ufs_process_db", 7, mark)) and
              not r.event_lines("ufs_process_req", 7, mark))
        report["observed_request_states"].append(
            {"state": "READY", "evidence": "doorbell trace with no request execution before same-batch clear"})
        check("ready-cancellation-performs-no-dma-or-completion", r.r(DBR) == 0 and
              snapshot(r, 7) == ready_saved and notifications(r) == (0, 0, False))
        check("ready-slot-reuses-after-clear", normal_nop(r, 7))

        clear_notifications(r)
        for slot in (3, 7):
            prepare(r, slot, scsi=True)
        mark = len(r.trace())
        start(r, 3, 7)
        for slot in (3, 7):
            r.wait_event("ufs_exec_scsi_cmd", slot, mark)
        check("two-delayed-scsi-reads-are-pending",
              r.r(DBR) == (1 << 3 | 1 << 7) and ocs(r, 3) == ocs(r, 7) == 15)
        selected = snapshot(r, 7)
        clear(r, 7)
        check("asynchronous-selected-request-is-cancelled",
              not r.r(DBR) & (1 << 7) and snapshot(r, 7) == selected and
              re.search(r"scsi_req_cancel .*tag 7(?:\D|$)", r.trace()[mark:]) is not None and
              no_sendback(r, (7,), mark))
        other_status, other_response = finish(r, 3)
        check("unselected-asynchronous-request-still-completes",
              other_status == 0 and other_response[0] == 0x21 and
              other_response[7] == 0 and r.r(CNR) == 1 << 3)
        after_clear = r.read(data_pa(7), 4096)
        r.step(2_000_000)
        check("cancelled-slot-has-no-late-response-or-data-change",
              snapshot(r, 7) == selected and
              r.read(data_pa(7), 4096) == after_clear and no_sendback(r, (7,), mark))
        clear_notifications(r)
        check("asynchronous-cancelled-slot-reuses", normal_nop(r, 7))

        clear_notifications(r)
        for slot in (3, 7):
            prepare(r, slot, scsi=True)
        mark = len(r.trace())
        start(r, 3, 7)
        for slot in (3, 7):
            r.wait_event("ufs_exec_scsi_cmd", slot, mark)
        check("two-selected-delayed-requests-are-pending",
              r.r(DBR) == (1 << 3 | 1 << 7))
        selected = {slot: snapshot(r, slot) for slot in (3, 7)}
        r.w(CLR, 0)
        r.step()
        check("all-selected-bits-clear-before-nested-aio-completion",
              r.r(DBR) == 0 and notifications(r) == (0, 0, False) and
              all(snapshot(r, slot) == selected[slot] for slot in selected) and
              no_sendback(r, (3, 7), mark))
        report["nested_aio"] = {
            "scsi_cancel_trace_lines": [line for line in r.trace()[mark:].splitlines()
                                       if "scsi_req_cancel " in line],
            "internal_complete_slots": [slot for slot in (3, 7)
                                       if r.event_lines("ufs_complete_req", slot, mark)],
            "sendback_slots": [slot for slot in (3, 7)
                              if r.event_lines("ufs_sendback_req", slot, mark)],
        }
        check("both-batch-cancelled-slots-reuse", normal_nop(r, 3) and normal_nop(r, 7))

        clear_notifications(r)
        r.w(ICE + 0x1000, ADV)
        r.w(ICE_CLOCK, 1)
        r.step(100000)
        r.w(HCI + 0x34, 3)
        program(r)
        check("real-ice-engine-and-xts-slot-ready", r.r(ICE + 0x70) == 0 and
              r.r(CFG + 64) == 0x80000008)
        crypto_mark = len(r.trace())
        for iteration in range(33):  # More than the core's 32 active-request budget.
            prepare(r, 31, scsi=True, encrypted=True)
            before = snapshot(r, 31)
            mark = len(r.trace())
            start(r, 31)
            r.wait_event("ufs_crypto_request_start", 31, mark)
            assert r.r(DBR) == 1 << 31 and ocs(r, 31) == 15
            clear(r, 31)
            assert r.r(DBR) == 0 and snapshot(r, 31) == before
            assert notifications(r) == (0, 0, False)
            assert r.read(data_pa(31), 4096) == DATA_CANARY
            assert no_sendback(r, (31,), mark)
            assert re.search(r"scsi_req_cancel .*tag 31(?:\D|$)", r.trace()[mark:])
            report["crypto_cancel_iterations"].append(
                {"iteration": iteration, "request_started": True,
                 "scsi_cancel_observed": True, "no_completion": True,
                 "destination_canary_preserved": True})
        check("thirty-three-real-crypto-cancellations-complete",
              len(report["crypto_cancel_iterations"]) == 33)
        check("crypto-request-budget-is-reclaimed",
              "active crypto request limit reached" not in r.trace()[crypto_mark:] and
              len(r.event_lines("ufs_crypto_request_start", 31, crypto_mark)) == 33)
        check("cancellation-keeps-programmed-key-slot",
              r.r(CFG + 64) == 0x80000008)
        prepare(r, 31, scsi=True, encrypted=True)
        start(r, 31)
        status, response = finish(r, 31)
        check("new-encrypted-read-completes-after-cancellation-budget",
              status == 0 and response[0] == 0x21 and response[7] == 0 and
              r.read(data_pa(31), 4096) != DATA_CANARY)
        r.w(CFG + 64, 0)
        for word in range(18):
            r.w(CFG + word * 4, 0)
        clear_notifications(r)
        check("keys-and-staging-explicitly-evicted",
              r.r(CFG + 64) == 0 and r.r(DBR) == 0)

        stream = args.out / "cancelled-quiescent.migration"
        clock_ns = r.clock_ns
        r.monitor("migrate", {"uri": "file:" + str(stream)})
        state = finish_migration(r)
        report["migration"] = {"save": state, "clock_ns": clock_ns}
        check("cancelled-requests-pass-real-quiescent-migration",
              state.get("status") == "completed", state)
        report["migration"]["stream_sha256"] = sha(stream)
        close()
        r = launch("receiver", incoming=True)
        r.monitor("migrate-incoming", {"uri": "file:" + str(stream)})
        state = finish_migration(r)
        report["migration"]["load"] = state
        check("quiescent-cancellation-state-restores", state.get("status") == "completed" and
              r.r(DBR) == 0 and r.r(CFG + 64) == 0)
        r.monitor("cont")
        r.clock_ns = int(r.command(f"clock_set {clock_ns}")[0])
        r.monitor("stop")
        check("restored-slot-can-complete-a-fresh-request", normal_nop(r, 31))
        close()
        check("candidate-and-test-inputs-unchanged",
              sha(args.qemu) == report["qemu_sha256"] and
              all(sha(path) == digest for path, digest in report["test_inputs"].items()))
        check("owned-qemu-children-reaped-normally",
              all(x["cleanup"]["exit_code"] == 0 and
                  x["cleanup"]["actually_waited_and_reaped"] and
                  not x["cleanup"]["forced_terminate"] and
                  not x["cleanup"]["forced_kill"] for x in report["processes"]))
        assert len(report["checks"]) == EXPECTED_CHECKS
        report["passed"] = True
    except Exception:
        report["error"] = traceback.format_exc()
        if live is not None and live.p.poll() is None:
            report["failure_registers"] = {hex(a): live.r(a) for a in
                (DBR, CNR, IS, APPS + 0x48, CB + 0x58, CB + 0x60)}
    finally:
        if live is not None:
            live.close()
            report["processes"][-1]["cleanup"] = live.cleanup
        report["seconds"] = round(time.monotonic() - began, 3)
        report["completed_utc"] = datetime.now(timezone.utc).isoformat()
        (args.out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({"passed": report["passed"], "checks": len(report["checks"]),
                      "seconds": report["seconds"], "error": report.get("error")}))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
