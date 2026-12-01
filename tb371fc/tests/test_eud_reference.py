#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Verify EUD control MMIO, explicit host events and actual TCG secure IO.

The test uses an 80-byte synthetic AArch64 mailbox payload, not Android or
secure firmware. Host GPIO events are explicit fixture inputs; no USB host,
enumeration, authentication or UART transport success is simulated.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import struct
import subprocess
import time
import traceback

from test_ufs_sm8250 import connect, sha
from test_ufs_scm_reference import CODE, MAILBOX, TcgRig, prepare

if not __debug__:
    raise SystemExit("Acceptance checks require assertions; do not use -O.")

BASE, MODE = 0x088E0000, 0x088E2000
GCC_EUD_CBCR = 0x00173004
MASK, STATUS, CTL, VBUS_CLR, CHGR_CLR, ENABLE, ATTACH = (
    BASE + n for n in (0x24, 0x44, 0x74, 0x80, 0x84, 0x1014, 0x1018)
)
READ32, READ64, WRITE32, WRITE64 = (
    0x82000501, 0xC2000501, 0x82000502, 0xC2000502
)
INFO = (0xC2000601, 0x82000601, 0x42000601, 0x02000601)


class EudRig(TcgRig):
    """Reuse the proven real-SMC mailbox and QMP/QTest protocol, without media."""

    def __init__(self, qemu, directory, payload, *, enabled=True,
                 crypto=False, usb=False, incoming=False, extra_args=()):
        self.d = directory
        self.irq, self.events, self.connections = {}, [], []
        self.crypto_slot, self.dun, self.call_count = None, 0, 0
        self.log = (directory / "qemu.stderr").open("wb")
        machine = "tb371fc,eud-reference=" + ("on" if enabled else "off")
        if crypto:
            machine += ",ufs-crypto-reference=on,ufs-scm-raw-key-reference=on"
        if usb:
            machine += ",spmi-profile=reference,usb-reference=on"
        self.cmd = [
            str(qemu), "-M", machine, "-accel", "tcg,thread=single",
            "-m", "128M", "-smp", "8", "-S", "-display", "none",
            "-serial", "null", "-monitor", "none",
            "-qtest", f"unix:{directory}/qtest,server=on,wait=off",
            "-qtest-log", "/dev/null",
            "-qmp", f"unix:{directory}/qmp,server=on,wait=off",
            "-device", f"loader,file={payload},addr={CODE:#x},"
                       "cpu-num=0,force-raw=on",
            "-d", "in_asm,unimp,guest_errors", "-D", str(directory / "tcg.log"),
        ]
        if incoming:
            self.cmd += ["-incoming", "defer"]
        self.cmd += list(extra_args)
        self.p = subprocess.Popen(self.cmd, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=self.log)
        try:
            q = connect(directory / "qtest", self.p)
            self.connections.append(q)
            self.q = q.makefile("rwb", buffering=0)
            m = connect(directory / "qmp", self.p)
            self.connections.append(m)
            self.m = m.makefile("rwb", buffering=0)
            assert "QMP" in json.loads(self.m.readline())
            self.monitor("qmp_capabilities")
            if enabled:
                self.command("irq_intercept_out /machine/eud sysbus-irq")
            assert not self.monitor("query-status")["running"]
            if not incoming:
                self.write(MAILBOX, bytes(160))
                if enabled:
                    self.w(GCC_EUD_CBCR, 1)
                    assert not self.r(GCC_EUD_CBCR) & (1 << 31)
        except BaseException:
            self.close()
            raise

    def signal(self, n, level):
        self.command(f"set_irq_in /machine/eud host-signal {n} {int(level)}")

    def event(self, n, level):
        self.command(f"set_irq_in /machine/eud host-event {n} {int(level)}")

    def pulse(self, n):
        self.event(n, 0)
        self.event(n, 1)
        self.event(n, 0)

    def irq_level(self):
        self.r(MODE)  # The shared mode status remains readable with AHB off.
        return self.irq.get(0, False)


def migration_result(rig):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        state = rig.monitor("query-migrate")
        if state.get("status") in ("completed", "failed", "cancelled"):
            return state
        time.sleep(0.02)
    raise TimeoutError("migration did not finish")


def trace_smc(path, payload):
    opcode = bytes.fromhex("030000d4")
    code = payload.read_bytes()
    assert code.count(opcode) == 1
    pc, cursor = CODE + code.index(opcode), None
    for line in path.read_text(errors="replace").splitlines():
        match = re.match(r"0x([0-9a-fA-F]+):", line)
        if match:
            cursor = int(match.group(1), 16)
            if cursor == pc and re.search(r"\bsmc\b", line):
                return {"pc": hex(pc), "representation": "mnemonic"}
        elif line.startswith("OBJD-T:") and cursor is not None:
            raw = bytes.fromhex(line.split(":", 1)[1].strip())
            for offset in range(0, len(raw) - 3, 4):
                if cursor + offset == pc and raw[offset:offset + 4] == opcode:
                    return {"pc": hex(pc), "representation": "addressed-OBJD-T"}
            cursor += len(raw)
    raise AssertionError("SMC instruction absent at the actual mailbox PC")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--prepare-only", action="store_true")
    args = parser.parse_args()
    if args.qemu is None and not args.prepare_only:
        parser.error("--qemu is required for execution")
    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    report = {
        "schema_version": 1, "scope": __doc__,
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "private_inputs_used": False, "original_android_executed": False,
        "usb_transport_implemented_or_claimed": False,
        "test_sha256": sha(__file__),
        "helper_sha256": {n: sha(Path(__file__).with_name(n)) for n in
                          ("test_ufs_scm_reference.py", "test_ufs_sm8250.py",
                           "test_ufs_migration.py")},
        "checks": [], "calls": [], "processes": [], "migrations": [],
        "passed": False,
    }
    live = None
    payload = None

    def check(name, condition, detail=None):
        row = {"name": name, "passed": bool(condition)}
        if detail is not None:
            row["detail"] = detail
        report["checks"].append(row)
        assert condition, row

    def start(name, **options):
        nonlocal live
        assert live is None
        directory = args.out / name
        directory.mkdir()
        live = EudRig(args.qemu, directory, payload, **options)
        report["processes"].append({"name": name, "command": live.cmd})
        return live

    def close(*, smc_executed=True, expected_exit=0):
        nonlocal live
        if live is not None:
            closed, live = live, None
            closed.close()
            item = report["processes"][-1]
            item["exit_code"] = closed.p.returncode
            item["stderr_sha256"] = sha(closed.d / "qemu.stderr")
            item["tcg_log_sha256"] = sha(closed.d / "tcg.log")
            if smc_executed:
                item["smc_trace"] = trace_smc(closed.d / "tcg.log", payload)
                check(item["name"] + "-actual-smc-in-tcg", True, item["smc_trace"])
            check(item["name"] + "-expected-process-exit",
                  closed.p.returncode == expected_exit, closed.p.returncode)

    def call(name, fn, arginfo, address=0, value=0, *, status=0, ret1=0):
        values = live.smc([fn, arginfo, address, value, 0, 0, 0x11223344, 0x55667788])
        signed = values[0] if values[0] < (1 << 63) else values[0] - (1 << 64)
        correct = signed == status
        if status < 0:
            correct = (values[0] & 0xFFFFFFFF) == (status & 0xFFFFFFFF)
        if ret1 is not None:
            correct = correct and values[1] == ret1
        item = {"name": name, "x0_x3": [hex(v) for v in values[:4]],
                "current_el": values[4] >> 2, "guest_call_count": values[5]}
        report["calls"].append(item)
        check(name, correct and values[4] == 8, item)
        return values

    def ack(address):
        live.w(address, 1)
        live.w(address, 0)

    try:
        payload, report["payload"] = prepare(args.out)
        if args.prepare_only:
            report["status"] = "payload-prepared-not-executed"
            return 0
        args.qemu = args.qemu.resolve()
        report["qemu_sha256"] = sha(args.qemu)

        r = start("off", enabled=False, usb=True)
        call("profile-off-secure-io-unavailable", READ64, 1, MODE,
             status=-1, ret1=None)
        check("usb-only-mode-view-reports-disabled", r.r(MODE) == 0)
        r.w(MODE, 1)
        check("usb-only-mode-view-rejects-ns-enable-write", r.r(MODE) == 0)
        close()

        r = start("default")
        for fn in INFO:
            call(f"eud-only-info-bootstrap-{fn:x}", fn, 1, 0x82000601, ret1=1)
        call("eud-only-mode-default-disabled", READ64, 1, MODE)
        check("no-host-default-controls-and-irq-inactive",
              all(r.r(a) == 0 for a in (MASK, STATUS, CTL, ENABLE, ATTACH)) and
              not r.irq_level())
        close()

        r = start("source", crypto=True, usb=True)
        call("router-preserves-ufs-raw-availability", INFO[0], 1, 0x42001005, ret1=1)
        call("router-preserves-ufs-evict-availability", INFO[0], 1, 0x42001006, ret1=1)
        call("router-psci-version-unchanged", 0x84000000, 0, status=0x10001)
        for fn in (READ32, READ64, WRITE32, WRITE64):
            call(f"eud-atomic-io-available-{fn:x}", INFO[0], 1, fn, ret1=1)
        call("non-atomic-io-not-advertised", INFO[0], 1, 0x42000501)
        call("non-atomic-io-not-handled", 0x42000501, 1, MODE, status=-1, ret1=None)
        call("mode-reset-read32", READ32, 1, MODE)
        call("mode-reset-read64", READ64, 1, MODE)

        # The exact first native faulting write now has owned digital state.
        r.w(ENABLE, 1)
        r.w(MASK, 0x1C)
        check("native-enable-mmio-path-retains-controls-without-host-event",
              r.r(ENABLE) == 1 and r.r(MASK) == 0x1C and
              r.r(STATUS) == 0 and not r.irq_level())
        call("secure-enable64", WRITE64, 2, MODE, 1)
        call("secure-enable-readback32", READ32, 1, MODE, ret1=1)
        check("phy-read-only-view-shares-secure-enabled-state", r.r(MODE) == 1)
        call("secure-disable32", WRITE32, 2, MODE, 0)
        call("secure-disable-readback64", READ64, 1, MODE)
        check("phy-read-only-view-shares-secure-disabled-state", r.r(MODE) == 0)
        call("secure-reenable32", WRITE32, 2, MODE, 1)

        for name, fn, arginfo, address, value in (
            ("bad-read-arginfo", READ64, 2, MODE, 0),
            ("bad-write-arginfo", WRITE32, 1, MODE, 0),
            ("bad-argument-type", WRITE64, 0x12, MODE, 0),
            ("unaligned-mode-address", WRITE64, 2, MODE + 1, 0),
            ("unimplemented-mode-word", WRITE32, 2, MODE + 4, 0),
            ("reserved-mode-bit", WRITE64, 2, MODE, 2),
            ("wide-value-not-truncated", WRITE64, 2, MODE, 1 << 32),
            ("smc32-wide-value-not-aliased", WRITE32, 2, MODE, (1 << 32) | 1),
        ):
            call(name, fn, arginfo, address, value, status=-2)
        call("invalid-writes-preserve-mode", READ64, 1, MODE, ret1=1)
        call("address-outside-owned-bank-unhandled", WRITE64, 2, MODE + 0x1000, 0,
             status=-1, ret1=None)
        call("high-address-not-truncated-to-mode", WRITE32, 2, MODE + (1 << 32), 0,
             status=-1, ret1=None)
        r.w(MODE, 0)
        call("ns-mode-mmio-cannot-bypass-secure-io", READ64, 1, MODE, ret1=1)

        # Explicit host control signals are separate from notification requests.
        r.signal(0, 1)
        r.signal(1, 1)
        check("host-signals-reflected-without-implicit-irq",
              r.r(CTL) == 0x50 and r.r(STATUS) == 0 and not r.irq_level())
        r.pulse(0)
        check("vbus-event-latched-and-level-irq-raised",
              r.r(STATUS) == 4 and r.irq_level())
        r.w(MASK, 0)
        check("mask-removes-irq-without-losing-pending", r.r(STATUS) == 4 and not r.irq_level())
        r.w(MASK, 0x1C)
        check("unmask-restores-pending-level", r.irq_level())
        r.w(VBUS_CLR, 1)
        r.pulse(0)
        check("vbus-clear-held-suppresses-relatch",
              r.r(STATUS) == 0 and not r.irq_level())
        r.w(VBUS_CLR, 0)
        r.signal(0, 0)
        r.pulse(0)
        check("detach-event-rearms-after-clear-pulse",
              r.r(CTL) == 0x40 and r.r(STATUS) == 4 and r.irq_level())
        ack(VBUS_CLR)
        r.pulse(1)
        check("charger-event-latched", r.r(STATUS) == 8 and r.irq_level())
        ack(CHGR_CLR)
        check("charger-ack-clears-only-charger", r.r(STATUS) == 0 and not r.irq_level())
        r.pulse(2)
        check("safe-mode-event-latched", r.r(STATUS) == 16 and r.irq_level())
        r.w(ATTACH, 1)
        check("first-attach-pet-clears-safe-event", r.r(STATUS) == 0 and not r.irq_level())
        r.pulse(2)
        r.w(ATTACH, 1)
        check("same-attach-value-is-not-a-new-pet", r.r(STATUS) == 16 and r.irq_level())
        r.w(ATTACH, 0)
        r.step(100000)
        r.w(ATTACH, 1)
        check("detach-attach-pet-clears-safe-event", r.r(STATUS) == 0 and not r.irq_level())

        r.pulse(0)
        r.pulse(1)
        check("simultaneous-events-preserved", r.r(STATUS) == 12 and r.irq_level())
        ack(VBUS_CLR)
        check("vbus-ack-retains-charger-pending", r.r(STATUS) == 8 and r.irq_level())
        r.w(ENABLE, 0)
        check("csr-disable-gates-irq-not-pending", r.r(STATUS) == 8 and not r.irq_level())
        r.w(ENABLE, 1)
        call("secure-disable-gates-irq", WRITE64, 2, MODE, 0)
        check("secure-gate-keeps-pending", r.r(STATUS) == 8 and not r.irq_level())
        call("secure-reenable-restores-irq", WRITE64, 2, MODE, 1)
        check("secure-reenable-asserts-existing-pending", r.irq_level())
        r.w(GCC_EUD_CBCR, 0)
        check("gcc-clock-stop-retracts-irq-and-preserves-shared-mode",
              bool(r.r(GCC_EUD_CBCR) & (1 << 31)) and
              r.r(MODE) == 1 and not r.irq_level())
        r.w(ENABLE, 0)  # A stopped control clock rejects the write atomically.
        r.w(GCC_EUD_CBCR, 1)
        check("gcc-clock-restores-pending-without-losing-control-state",
              r.r(ENABLE) == 1 and r.r(STATUS) == 8 and r.irq_level())
        ack(CHGR_CLR)

        # The driver's UART subscription writes cannot create fabricated data.
        for command in (1, 2, 0xFFFFFFFE, 0xFFFFFFFD, 0xFFFFFFFF):
            r.w(STATUS, command)
        check("uart-commands-do-not-invent-rx-tx-ready",
              r.r(STATUS) == 0 and not r.irq_level())
        before = {a: r.r(a) for a in (MASK, STATUS, CTL, ENABLE, ATTACH)}
        for offset, value in ((0x24, 0x20), (0x1014, 2), (0x1018, 2),
                              (0x80, 2), (0x84, 2), (0x44, 4), (0x74, 0)):
            r.w(BASE + offset, value)
        for command in (f"writeb {ENABLE:#x} 0", f"writew {ENABLE:#x} 0",
                        f"writeq {ENABLE:#x} 0", f"writel {ENABLE + 1:#x} 0"):
            r.command(command)
        check("invalid-control-writes-preserve-all-state",
              {a: r.r(a) for a in before} == before)

        # Save an asserted pending event, not merely a reset/empty device.
        r.signal(0, 1)
        r.pulse(2)
        check("migration-source-has-real-pending-irq", r.r(STATUS) == 16 and r.irq_level())
        saved_count = r.call_count
        stream = args.out / "pending.migration"
        r.monitor("migrate", {"uri": "file:" + str(stream)})
        outgoing = migration_result(r)
        report["migrations"].append({"name": "pending-source", "state": outgoing})
        check("pending-state-save-completes", outgoing.get("status") == "completed", outgoing)
        close()
        r = start("receiver", crypto=True, usb=True, incoming=True)
        r.monitor("migrate-incoming", {"uri": "file:" + str(stream)})
        incoming = migration_result(r)
        report["migrations"].append({"name": "pending-receiver", "state": incoming,
                                     "stream_sha256": sha(stream)})
        check("pending-state-load-completes", incoming.get("status") == "completed", incoming)
        r.call_count = saved_count
        check("pending-irq-controls-and-inputs-restored",
              r.r(STATUS) == 16 and r.r(CTL) == 0x50 and r.r(ATTACH) == 1 and
              r.r(ENABLE) == 1 and r.r(MASK) == 0x1C and r.r(MODE) == 1 and
              r.irq_level())
        call("migrated-secure-mode-readback", READ64, 1, MODE, ret1=1)
        r.w(ATTACH, 0)
        r.w(ATTACH, 1)
        check("restored-pending-event-can-be-acknowledged", r.r(STATUS) == 0 and not r.irq_level())
        r.pulse(0)
        r.monitor("system_reset")
        r.call_count = 0
        r.write(MAILBOX, bytes(160))
        check("reset-clears-eud-gcc-local-enable", r.r(GCC_EUD_CBCR) & 1 == 0)
        r.w(GCC_EUD_CBCR, 1)
        check("system-reset-clears-control-pending-and-irq",
              all(r.r(a) == 0 for a in (MASK, STATUS, ENABLE, ATTACH, MODE)) and
              not r.irq_level())
        call("system-reset-clears-secure-mode", READ64, 1, MODE)
        close()

        r = start("off-receiver", enabled=False, crypto=True, usb=True, incoming=True)
        try:
            r.monitor("migrate-incoming", {"uri": "file:" + str(stream)})
        except (AssertionError, ValueError, OSError) as exc:
            report["off_receiver_qmp_error"] = str(exc)
        exit_code = r.p.wait(timeout=15)
        stderr = (r.d / "qemu.stderr").read_text(errors="replace")
        for _ in range(1024):
            line = r.m.readline(1024 * 1024)
            if not line:
                break
            item = json.loads(line)
            if "event" in item:
                r.events.append(item)
        else:
            raise AssertionError("receiver QMP did not reach EOF")
        check("off-profile-receiver-rejected-before-resume",
              exit_code == 1 and "tb371fc/eud-reference-config" in stderr and
              not any(e.get("event") == "RESUME" for e in r.events),
              {"exit_code": exit_code, "diagnostic": stderr[-4000:]})
        close(smc_executed=False, expected_exit=1)
        report["qemu_unchanged"] = sha(args.qemu) == report["qemu_sha256"]
        check("candidate-unchanged", report["qemu_unchanged"])
        report["passed"] = True
    except Exception:
        report["error"] = traceback.format_exc()
    finally:
        if live is not None:
            live.close()
        report["actual_smc_calls"] = len(report["calls"])
        report["completed_utc"] = datetime.now(timezone.utc).isoformat()
        (args.out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps({"passed": report["passed"], "checks": len(report["checks"]),
                          "smc_calls": len(report["calls"]), "error": report.get("error"),
                          "status": report.get("status")}))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
