#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the opt-in measured clean-room SPMI/PMIC captured-slice profile."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
import time
import traceback

from test_geni_migration import wait_migration
from test_geni_uart import connect_unix
from test_spmi_adc5_reference import (
    adc5_configure_and_req, make_args, qom_get, rb, scale_die_temp_mdegc,
    scale_volt_uv, wb,
)
from test_spmi_pmic_arb import (
    SpmiRig, CORE, CNFG, INTR, FAILURE, IRQ_CLEAR, DONE, STATUS, RDATA,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from model_only import validate_command  # noqa: E402

if not __debug__:
    raise SystemExit("Acceptance requires assertions; do not use -O.")

CAPTURED_MACHINE = (
    "tb371fc,ufs-enabled=off,spmi-profile=reference,"
    "pmic-io-reference=on,adc5-reference=on,"
    "usb-reference=on,spmi-captured-slice-reference=on"
)
REFERENCE_MACHINE = (
    "tb371fc,ufs-enabled=off,spmi-profile=reference,"
    "pmic-io-reference=on,adc5-reference=on"
)
IO_PROFILE_BASE = 0x50494F32
ADC5_CAPTURED_PROFILE = 0xC1444335
PON_APID = 13
GPIO6_APID = 25
ADC_A_APID = 15
ADC_B_APID = 44
ADC_L_APID = 76
ADC_CAL_APID = 17
PON_D_APID = 60
GPIO6_INDEX = 5


def record_reaped(cleanup: list[dict], fixture: str, proc: subprocess.Popen,
                  expected_exit: int) -> None:
    if proc.poll() is None:
        proc.wait(timeout=15)
    entry = {
        "fixture": fixture,
        "pid": proc.pid,
        "exit_code": proc.returncode,
        "expected_exit_code": expected_exit,
        "actually_waited_and_reaped": proc.returncode is not None,
    }
    cleanup.append(entry)
    assert entry["actually_waited_and_reaped"], entry
    assert proc.returncode == expected_exit, entry


def launch(qemu: str, flags: list[str], stderr) -> subprocess.Popen:
    cmd = [qemu, *flags, "-accel", "tcg,thread=single", "-S", "-m", "128M",
           "-display", "none", "-monitor", "none", "-serial", "none"]
    validate_command(cmd)
    return subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=stderr)


class GuardedSpmiRig(SpmiRig):
    """Use the SPMI wire protocol with a running, idle TCG CPU."""

    def __init__(self, qemu, machine, directory, *, incoming=False):
        self.args = make_args(qemu, machine)
        self.ee = self.args.ee
        self.irq, self.events, self.connections = {0: False}, [], []
        self.log_path = directory / "qemu.stderr"
        idle = directory / "idle.bin"
        idle.write_bytes(struct.pack("<II", 0xd503207f, 0x17ffffff))  # wfi, b -4
        flags = [
            "-machine", machine, *self.args.extra_qemu_args,
            "-device", f"loader,file={idle},addr=0x80200000,cpu-num=0,force-raw=on",
            "-qtest", f"unix:{directory}/qtest,server=on,wait=off",
            "-qtest-log", "/dev/null",
            "-qmp", f"unix:{directory}/qmp,server=on,wait=off",
        ]
        if incoming:
            flags.extend(["-incoming", "defer"])
        self.log = self.log_path.open("wb")
        try:
            self.process = launch(qemu, flags, self.log)
            for name in ("qtest", "qmp"):
                self.connections.append(connect_unix(directory / name, self.process))
            self.qfile, self.qmpfile = (s.makefile("rwb", buffering=0)
                                       for s in self.connections)
            assert "QMP" in json.loads(self.qmpfile.readline())
            self.monitor("qmp_capabilities")
            self.command(f"irq_intercept_out {self.args.qom_path} sysbus-irq")
            if not incoming:
                self.monitor("cont")
        except BaseException:
            self.close()
            raise

    def transfer(self, apid, offset, length, data=None, expected=DONE,
                 opcode=None, ee=None):
        # Freeze virtual time across command submission and the pending check.
        # Only TCG advances the clock. Poll the real status after resuming.
        self.monitor("stop")
        bank = self.start(apid, offset, length, data, opcode, ee)
        assert self.get(bank + STATUS) == 0, "completion must wait for virtual time"
        self.monitor("cont")
        self.wait_for(lambda: self.get(bank + STATUS) & DONE, "SPMI completion")
        status = self.get(bank + STATUS)
        assert status == expected, (hex(bank), hex(offset), length, status, expected)
        received = struct.pack("<II", self.get(bank + RDATA), self.get(bank + RDATA + 4))
        if data is None and expected != DONE:
            assert received == bytes(8), "failed transaction published stale/partial data"
        return received[:length]

    def convert(self, apid, channel):
        adc5_configure_and_req(self, apid, channel)
        self.wait_for(lambda: rb(self, apid, 0x08) == 0x01, "ADC5 EOC")


def close_rig(cleanup: list[dict], fixture: str, rig: SpmiRig | None,
              expected_exit: int = 0) -> None:
    if rig is None:
        return
    proc = rig.process
    rig.close()
    record_reaped(cleanup, fixture, proc, expected_exit)


def expect_startup_rejection(qemu: str, cleanup: list[dict],
                             name: str, flags: list[str],
                             expected: str) -> dict:
    proc = launch(qemu, flags, subprocess.PIPE)
    try:
        _, err = proc.communicate(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise
    text = err.decode(errors="replace")
    record_reaped(cleanup, f"startup-{name}", proc, expected_exit=1)
    assert expected in text, (name, expected, text)
    return {"case": name, "expected": expected, "exit_code": proc.returncode}


def pin(r: SpmiRig, name: str, index: int, level: int) -> None:
    r.command(f"set_irq_in /machine/spmi/io {name} {index} {int(level)}")


def admission_and_default_off_reference(qemu: str, directory: Path,
                                        cleanup: list[dict]) -> dict:
    rejections = []
    cases = [
        ("captured-without-spmi-profile",
         ["-M", "tb371fc,ufs-enabled=off,spmi-captured-slice-reference=on"],
         "spmi-captured-slice-reference requires spmi-profile=reference"),
        ("captured-without-io-adc5",
         ["-M", "tb371fc,ufs-enabled=off,spmi-profile=reference,"
                "spmi-captured-slice-reference=on"],
         "spmi-captured-slice-reference requires pmic-io-reference=on "
         "and adc5-reference=on"),
        ("captured-without-adc5",
         ["-M", "tb371fc,ufs-enabled=off,spmi-profile=reference,"
                "pmic-io-reference=on,spmi-captured-slice-reference=on"],
         "spmi-captured-slice-reference requires pmic-io-reference=on "
         "and adc5-reference=on"),
        ("captured-without-io",
         ["-M", "tb371fc,ufs-enabled=off,spmi-profile=reference,"
                "adc5-reference=on,spmi-captured-slice-reference=on"],
         "spmi-captured-slice-reference requires pmic-io-reference=on "
         "and adc5-reference=on"),
        ("global-captured-without-children",
         ["-M", "tb371fc,ufs-enabled=off,spmi-profile=reference",
          "-global", "qcom-spmi-pmic-arb.captured-slice-reference=on"],
         "captured-slice-reference requires io-reference=on "
         "and adc5-reference=on"),
    ]
    for name, flags, expected in cases:
        rejections.append(expect_startup_rejection(
            qemu, cleanup, name, flags, expected))

    # Default/reference profile stays byte-for-byte the documented assumptions.
    r = None
    try:
        default_dir = directory / "default"
        default_dir.mkdir(parents=True, exist_ok=True)
        r = GuardedSpmiRig(qemu, REFERENCE_MACHINE, default_dir)
        assert r.get(CORE) == 0x50000000
        assert qom_get(r, "/machine", "spmi-captured-slice-reference") is False
        assert qom_get(r, "/machine/spmi/adc5", "profile-id") == 0x41444335
        assert qom_get(r, "/machine/spmi/adc5",
                       "synthetic-reference-only") is True
        assert qom_get(r, "/machine/spmi/io",
                       "profile-id") == IO_PROFILE_BASE
        expected_map = {
            16: (0x231 << 8) | (1 << 24),
            17: (0x237 << 8),
            18: (0x031 << 8) | (1 << 24),
            19: (0x431 << 8) | (1 << 24),
            25: (0x0C4 << 8) | (1 << 24),  # reference GPIO5
            26: (0x0C5 << 8) | (1 << 24),  # reference GPIO6
            59: (0x008 << 8) | (1 << 24),  # reference PON_A
        }
        for apid, word in expected_map.items():
            assert r.get(CORE + 0x900 + 4 * apid) == word, (apid, hex(word))
        assert r.transfer(18, 0x04, 2) == bytes((0x08, 0x09))
        assert r.transfer(59, 0x04, 1) == b"\x08"
        return {"admission_rejections": rejections,
                "default_off_reference_unchanged": True}
    finally:
        close_rig(cleanup, "default-reference", r)


def captured_core_map_and_identities(qemu: str, directory: Path,
                                     cleanup: list[dict]) -> dict:
    r = None
    try:
        d = directory
        d.mkdir(parents=True, exist_ok=True)
        r = GuardedSpmiRig(qemu, CAPTURED_MACHINE, d)
        assert r.get(CORE) == 0x50010000
        assert r.get(CORE + 4) == 512
        assert qom_get(r, "/machine", "spmi-captured-slice-reference") is True
        assert qom_get(r, "/machine/spmi",
                       "captured-slice-reference") is True
        assert qom_get(r, "/machine/spmi/io", "profile-id") == \
            (IO_PROFILE_BASE | 4)  # captured bit 2 in IO profile
        assert qom_get(r, "/machine/spmi/adc5",
                       "profile-id") == ADC5_CAPTURED_PROFILE
        assert qom_get(r, "/machine/spmi/adc5",
                       "synthetic-reference-only") is False

        measured = {
            PON_APID: 0x008,
            GPIO6_APID: 0x0C5,
            ADC_A_APID: 0x031,
            ADC_B_APID: 0x231,
            ADC_L_APID: 0x431,
        }
        for apid, ppid in measured.items():
            assert r.get(CORE + 0x900 + 4 * apid) == \
                (ppid << 8) | (1 << 24), (apid, hex(ppid))
            assert r.get(CNFG + 0x700 + 4 * apid) == 0

        # Moved measured PPIDs are absent at old reference APIDs; colliding
        # reference APIDs 13/15/25/44 are owned by the measured slice.
        for hidden in (16, 18, 19, 26, 59):
            assert r.get(CORE + 0x900 + 4 * hidden) == 0, hidden
            assert r.get(CNFG + 0x700 + 4 * hidden) == 0, hidden
            r.transfer(hidden, 0x04, 1, expected=FAILURE)
        assert r.get(CORE + 0x900 + 4 * ADC_CAL_APID) == (0x237 << 8)
        assert r.get(CORE + 0x900 + 4 * PON_D_APID) == \
            (0x0A08 << 8) | (1 << 24)
        assert r.get(CORE + 0x900 + 4 * 6) == (0x060 << 8)  # RTC preserved
        assert r.get(CORE + 0x900 + 4 * 24) == \
            (0x0C3 << 8) | (1 << 24)  # unreplaced IO preserved

        # PM8150 PON: measured type/rev/subtype and handover RT_STS bit 2.
        assert rb(r, PON_APID, 0x00) == 0x00
        assert rb(r, PON_APID, 0x01) == 0x11
        assert rb(r, PON_APID, 0x04) == 0x01
        assert rb(r, PON_APID, 0x05) == 0x04
        assert rb(r, PON_APID, 0x10) == 0x04
        wb(r, PON_APID, 0x8F, 0x04)
        assert rb(r, PON_APID, 0x8F) == 0x04
        assert rb(r, PON_D_APID, 0x04) == 0x08  # unmeasured reference PON_D
        assert rb(r, PON_D_APID, 0x05) == 0x05

        # PM8150 GPIO6: measured revision/type/subtype and handover config.
        gpio6 = {reg: rb(r, GPIO6_APID, reg) for reg in
                 (0x00, 0x01, 0x04, 0x05, 0x10, 0x40, 0x41, 0x42,
                  0x44, 0x45, 0x46)}
        assert gpio6 == {
            0x00: 0x02, 0x01: 0x01, 0x04: 0x10, 0x05: 0x11,
            0x10: 0x01, 0x40: 0x00, 0x41: 0x01, 0x42: 0x00,
            0x44: 0x00, 0x45: 0x01, 0x46: 0x80,
        }
        pin(r, "gpio-in", GPIO6_INDEX, 0)
        assert rb(r, GPIO6_APID, 0x10) == 0x00
        pin(r, "gpio-in", GPIO6_INDEX, 1)
        assert rb(r, GPIO6_APID, 0x10) == 0x01

        # ADC5 measured subtype/revision identities on the measured APIDs.
        adc_ids = {
            ADC_B_APID: (0x00, 0x01, 0x28),
            ADC_A_APID: (0x01, 0x02, 0x30),
            ADC_L_APID: (0x01, 0x02, 0x30),
        }
        for apid, (rev1, rev2, subtype) in adc_ids.items():
            assert rb(r, apid, 0x00) == rev1, apid
            assert rb(r, apid, 0x01) == rev2, apid
            assert rb(r, apid, 0x04) == 0x08, apid
            assert rb(r, apid, 0x05) == subtype, apid
            assert rb(r, apid, 0x08) == 0x00, apid
            assert rb(r, apid, 0x50, 2) == 0x8000, apid
        assert r.transfer(ADC_CAL_APID, 0x04, 2) == bytes((0x08, 0x0A))

        # Live EE0 measured raw codes are carried by the captured slice.
        for apid in (ADC_A_APID, ADC_B_APID, ADC_L_APID):
            r.convert(apid, 0x06)
            code = rb(r, apid, 0x50, 2)
            assert code == 0x251F, (apid, hex(code))
            assert scale_die_temp_mdegc(code) == 35_122
            r.convert(apid, 0x83)
            code = rb(r, apid, 0x50, 2)
            assert code == 0x5018, (apid, hex(code))
            assert scale_volt_uv(code, 1, 3) == 3_990_828
        # Unmeasured ADC5 channels keep the explicit synthetic reference code.
        r.convert(ADC_B_APID, 0x09)
        assert rb(r, ADC_B_APID, 0x50, 2) == 0x53B1

        # Captured IRQ ownership: GPIO6 -> APID 25.
        r.configure_irq(irq_type=1, high=0, low=1, apid=GPIO6_APID)
        pin(r, "gpio-in", GPIO6_INDEX, 0)
        assert r.get(INTR) == 1 << GPIO6_APID
        r.ack(apid=GPIO6_APID)
        assert r.get(INTR) == 0
        pin(r, "gpio-in", GPIO6_INDEX, 1)

        # Captured ADC5 EOC -> APID 15 (PM8150 SID 0).
        r.configure_irq(irq_type=1, high=1, low=0, apid=ADC_A_APID)
        r.convert(ADC_A_APID, 0x06)
        assert r.get(INTR) == 1 << ADC_A_APID
        r.ack(apid=ADC_A_APID)
        assert r.get(INTR) == 0
        assert r.get(r.bank(ADC_A_APID, False) + IRQ_CLEAR) == 0

        # Captured PON key event -> APID 13 (measured EE0 owner).
        wb(r, PON_APID, 0x71, 0x00)
        r.configure_irq(irq_type=3, high=3, low=0, mask=3, apid=PON_APID)
        pin(r, "pon-in", 0, 1)
        r.wait_for(lambda: r.get(INTR) & (1 << PON_APID), "PON key IRQ")
        assert r.get(INTR) == 1 << PON_APID
        assert (rb(r, PON_APID, 0x10) & 0x07) == 0x05
        r.ack(mask=1, apid=PON_APID)
        assert r.get(INTR) == 0
        pin(r, "pon-in", 0, 0)

        # Old reference APIDs cannot be used as aliases for measured devices.
        for hidden, offset in ((59, 0x8F), (26, 0x40), (18, 0x04),
                               (16, 0x04), (19, 0x04)):
            r.transfer(hidden, offset, 1, expected=FAILURE)
            r.transfer(hidden, offset, 1, bytes([0]), expected=FAILURE)
        return {"captured_version": "0x50010000",
                "measured_apids": {str(k): hex(v) for k, v in measured.items()},
                "measured_adc_codes": {"die_temp": "0x251f",
                                       "vph_pwr": "0x5018"},
                "irq_routes_checked": [GPIO6_APID, ADC_A_APID, PON_APID]}
    finally:
        close_rig(cleanup, "captured-profile", r)


def migration_profile_isolation(qemu: str, directory: Path,
                                cleanup: list[dict]) -> dict:
    stream = directory / "captured.mig"
    src = dst = reject = None
    try:
        directory.mkdir(parents=True, exist_ok=True)
        sd = directory / "mig-src"
        dd = directory / "mig-dst"
        rd = directory / "mig-reject"
        for p in (sd, dd, rd):
            p.mkdir()
        src = GuardedSpmiRig(qemu, CAPTURED_MACHINE, sd)
        wb(src, PON_APID, 0x8F, 0x04)
        pin(src, "gpio-in", GPIO6_INDEX, 0)
        src.monitor("stop")
        src.monitor("migrate", {"uri": f"file:{stream}"})
        sm = wait_migration(src)
        assert sm["status"] == "completed"
        close_rig(cleanup, "migrated-captured-src", src)
        src = None
        stream_sha = hashlib.sha256(stream.read_bytes()).hexdigest()

        dst = GuardedSpmiRig(qemu, CAPTURED_MACHINE, dd, incoming=True)
        dst.monitor("migrate-incoming", {"uri": f"file:{stream}"})
        tm = wait_migration(dst)
        assert tm["status"] == "completed"
        assert not dst.monitor("query-status")["running"]
        assert qom_get(dst, "/machine/spmi/adc5",
                       "profile-id") == ADC5_CAPTURED_PROFILE
        dst.monitor("cont")
        assert rb(dst, PON_APID, 0x8F) == 0x04
        assert rb(dst, PON_APID, 0x04) == 0x01
        assert rb(dst, GPIO6_APID, 0x04) == 0x10
        assert rb(dst, ADC_A_APID, 0x05) == 0x30
        close_rig(cleanup, "migrated-captured-dst", dst)
        dst = None

        # Same source stream into the reference layout must be rejected by
        # the arbiter profile key, board config and child profile ids.
        reject = GuardedSpmiRig(qemu, REFERENCE_MACHINE, rd, incoming=True)
        reject.monitor("migrate-incoming", {"uri": f"file:{stream}"})
        reject.wait_for(lambda: reject.process.poll() is not None,
                        "reference destination rejects captured stream",
                        timeout=15)
        log = reject.log_path.read_text(errors="replace")
        assert "load of migration failed" in log or \
            "Invalid argument" in log, log
        proc = reject.process
        reject.close()
        record_reaped(cleanup, "migrated-captured-to-reference-reject",
                      proc, expected_exit=1)
        reject = None
        return {"source_status": sm["status"], "target_status": tm["status"],
                "stream_sha256": stream_sha,
                "reference_target_rejected": True}
    finally:
        if src is not None:
            close_rig(cleanup, "migrated-captured-src", src)
        if dst is not None:
            close_rig(cleanup, "migrated-captured-dst", dst)
        if reject is not None:
            close_rig(cleanup, "migrated-captured-to-reference-reject",
                      reject, expected_exit=1)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.qemu = str(args.qemu.resolve())
    args.out.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    cleanup: list[dict] = []
    checks = []
    tests = [
        ("admission-and-default-off-reference",
         lambda: admission_and_default_off_reference(
             args.qemu, args.out / "admission", cleanup)),
        ("captured-map-identity-adc-irq",
         lambda: captured_core_map_and_identities(
             args.qemu, args.out / "captured", cleanup)),
        ("migration-profile-isolation",
         lambda: migration_profile_isolation(
             args.qemu, args.out / "migration", cleanup)),
    ]
    for name, fn in tests:
        try:
            details = fn()
            checks.append({"name": name, "passed": True, **details})
        except Exception:
            checks.append({"name": name, "passed": False,
                           "error": traceback.format_exc()})
    report = {
        "schema_version": 1,
        "suite": "SPMI/PMIC/ADC5 measured captured-slice profile",
        "test_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "passed": len(checks) == len(tests) and
                  all(c["passed"] for c in checks),
        "checks": checks,
        "process_cleanup": cleanup,
        "elapsed_seconds": round(time.monotonic() - started, 3),
    }
    (args.out / "result.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(json.dumps({"passed": report["passed"],
                      "checks": len(checks),
                      "result": str(args.out / "result.json")}), flush=True)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
