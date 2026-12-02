#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Board-level PMIC digital I/O, PON reboot-mode, PS_HOLD policy and Volume-Up handoff."""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
from pathlib import Path
import socket
import struct
import subprocess
import tempfile
import time
import traceback

from test_geni_migration import wait_migration
from test_spmi_pmic_arb import (
    SpmiRig, CORE, RW, OBS, CNFG, INTR, CMD, STATUS, WDATA, RDATA,
    ACC, DONE, FAILURE,
)

if not __debug__:
    raise SystemExit("Acceptance requires assertions; do not use -O.")

HOLD = 0x0c264000
IMEM = 0x146bf000
IO_FIRST = 21
GPIO6_INDEX = 5
GPIO6_APID = IO_FIRST + GPIO6_INDEX
PON_A_APID = IO_FIRST + 38
PON_D_APID = IO_FIRST + 39
TEMP_A_APID = IO_FIRST + 40
PROFILE_BASE = 0x50494f32

GPIO_PPIDS = [*(0x0c0 + i for i in range(10)),
              *(0x2c0 + i for i in range(12)),
              *(0x4c0 + i for i in range(12)),
              *(0xac0 + i for i in range(4))]
PPIDS = [*GPIO_PPIDS, 0x008, 0xa08, 0x024, 0x224, 0x424]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def pin(r: SpmiRig, name: str, index: int, level: int) -> None:
    r.command(f"set_irq_in /machine/spmi/io {name} {index} {int(level)}")


def spmi_get(r: SpmiRig, apid: int, reg: int) -> int:
    return r.transfer(apid, reg, 1)[0]


def spmi_put(r: SpmiRig, apid: int, reg: int, value: int) -> None:
    r.write_bytes(reg, bytes([value]), apid=apid)


def qom_get(r: SpmiRig, path: str, prop: str):
    return r.monitor("qom-get", {"path": path, "property": prop})


def record_reaped(cleanup: list[dict], fixture: str, proc: subprocess.Popen,
                  expected_exit: int = 0) -> None:
    forced_term = False
    forced_kill = False
    if proc.poll() is None:
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            forced_term = True
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                forced_kill = True
                proc.kill()
                proc.wait()
    entry = {
        "fixture": fixture,
        "pid": proc.pid,
        "exit_code": proc.returncode,
        "expected_exit_code": expected_exit,
        "forced_terminate": forced_term,
        "forced_kill": forced_kill,
        "actually_waited_and_reaped": proc.returncode is not None,
    }
    cleanup.append(entry)
    assert entry["actually_waited_and_reaped"], entry
    assert not forced_term and not forced_kill, entry
    assert proc.returncode == expected_exit, entry


def close_rig(cleanup: list[dict], fixture: str, rig: SpmiRig | None,
              expected_exit: int = 0) -> None:
    if rig is None:
        return
    proc = rig.process
    rig.close()
    record_reaped(cleanup, fixture, proc, expected_exit=expected_exit)


def make_args(qemu: str, machine: str, extra: list[str] | None = None):
    ns = argparse.Namespace()
    ns.qemu = qemu
    ns.base = CORE
    ns.qom_path = "/machine/spmi"
    ns.ee = 0
    ns.machine = machine
    ns.extra_qemu_args = list(extra or ["-d", "unimp,guest_errors"])
    return ns


def startup_and_runtime_property_guards(qemu: str, directory: Path,
                                        cleanup: list[dict]) -> dict:
    rejections = []
    bad_cases = [
        ("pmic-io-without-spmi",
         ["-M", "tb371fc,ufs-enabled=off,pmic-io-reference=on"],
         "pmic-io-reference requires spmi-profile=reference"),
        ("pon-pshold-without-pmic-io",
         ["-M", "tb371fc,ufs-enabled=off,spmi-profile=reference,"
                "pon-pshold-reference=on"],
         "pon-pshold-reference and volume-up-handoff-reference require "
         "pmic-io-reference=on"),
        ("volume-up-without-pmic-io",
         ["-M", "tb371fc,ufs-enabled=off,spmi-profile=reference,"
                "volume-up-handoff-reference=on"],
         "pon-pshold-reference and volume-up-handoff-reference require "
         "pmic-io-reference=on"),
        ("global-subfeature-without-io-reference",
         ["-M", "tb371fc,ufs-enabled=off,spmi-profile=reference",
          "-global", "qcom-spmi-pmic-arb.pon-pshold-reference=on"],
         "pon-pshold-reference and volume-up-handoff-reference require "
         "io-reference=on"),
    ]
    for name, flags, expected in bad_cases:
        cmd = [qemu, *flags, "-m", "128M", "-display", "none",
               "-monitor", "none", "-serial", "none", "-S"]
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE)
        _, err = proc.communicate(timeout=10)
        text = err.decode(errors="replace")
        record_reaped(cleanup, f"startup-{name}", proc, expected_exit=1)
        assert expected in text, (name, text)
        rejections.append({"case": name, "expected": expected,
                           "exit_code": proc.returncode})

    args = make_args(
        qemu,
        "tb371fc,ufs-enabled=off,spmi-profile=reference,"
        "pmic-io-reference=on,pon-pshold-reference=on,"
        "volume-up-handoff-reference=on",
    )
    rig = None
    qom_rejections = []
    try:
        (directory / "im").mkdir(parents=True, exist_ok=True)
        rig = SpmiRig(args, directory / "im")
        for prop in ("pmic-io-reference", "pon-pshold-reference",
                     "volume-up-handoff-reference"):
            assert qom_get(rig, "/machine", prop) is True
            try:
                rig.monitor("qom-set", {"path": "/machine",
                                        "property": prop, "value": False})
                raise AssertionError(f"qom-set succeeded on {prop}")
            except Exception as exc:
                assert "fixed after machine creation" in str(exc), exc
                qom_rejections.append(prop)
        for ro_prop, val in (("profile-id", 0), ("pshold-reset-count", 0),
                             ("pon-a-soft-rb-spare", 0),
                             ("pshold-level", False)):
            try:
                rig.monitor("qom-set", {"path": "/machine/spmi/io",
                                        "property": ro_prop, "value": val})
                raise AssertionError(f"qom-set succeeded on {ro_prop}")
            except Exception:
                qom_rejections.append(ro_prop)
    finally:
        close_rig(cleanup, "immutability-probe", rig, expected_exit=0)
    return {"startup_rejections": rejections,
            "immutable_and_readonly_properties": qom_rejections}


def machine_pmic_io_and_soft_rb_spare_contract(qemu: str, directory: Path,
                                               cleanup: list[dict]) -> dict:
    args = make_args(
        qemu,
        "tb371fc,ufs-enabled=off,spmi-profile=reference,pmic-io-reference=on",
    )
    r = None
    try:
        r = SpmiRig(args, directory)
        assert qom_get(r, "/machine", "pmic-io-reference") is True
        assert qom_get(r, "/machine", "pon-pshold-reference") is False
        assert qom_get(r, "/machine", "volume-up-handoff-reference") is False
        assert qom_get(r, "/machine/spmi", "io-reference") is True
        assert qom_get(r, "/machine/spmi/io", "profile-id") == PROFILE_BASE
        assert qom_get(r, "/machine/spmi/io", "pshold-connected") is False
        assert qom_get(r, "/machine/spmi/io", "pshold-level") is False

        for idx, ppid in enumerate(PPIDS):
            apid = IO_FIRST + idx
            assert r.get(CORE + 0x900 + 4 * apid) == (1 << 24) | (ppid << 8)
            assert r.get(CNFG + 0x700 + 4 * apid) == 0
        assert r.get(CORE + 0x900 + 4 * 64) == 0

        # PON_SOFT_RB_SPARE (0x8f) starts at 0 and accepts full 8-bit R/W on
        # both P_PON_A (0x008, GEN2 shift 1) and P_PON_D (0xa08, GEN1 shift 2).
        assert spmi_get(r, PON_A_APID, 0x8f) == 0
        assert spmi_get(r, PON_D_APID, 0x8f) == 0
        for val_a, val_d in ((0x04, 0x08), (0x02, 0x04), (0xa5, 0x5a),
                             (0xff, 0x81)):
            spmi_put(r, PON_A_APID, 0x8f, val_a)
            spmi_put(r, PON_D_APID, 0x8f, val_d)
            assert spmi_get(r, PON_A_APID, 0x8f) == val_a
            assert spmi_get(r, PON_D_APID, 0x8f) == val_d
            assert qom_get(r, "/machine/spmi/io",
                           "pon-a-soft-rb-spare") == val_a
            assert qom_get(r, "/machine/spmi/io",
                           "pon-d-soft-rb-spare") == val_d

        # Non-PON peripherals still reject offset 0x8f; spanning writes fail atomically.
        for bad_apid in (IO_FIRST, GPIO6_APID, TEMP_A_APID):
            r.transfer(bad_apid, 0x8f, 1, expected=FAILURE)
            r.write_bytes(0x8f, b"\x04", apid=bad_apid, expected=FAILURE)
        spmi_put(r, PON_A_APID, 0x8f, 0x04)
        for off, payload in ((0x8e, b"\x00\x99"), (0x8f, b"\x99\x00")):
            r.write_bytes(off, payload, apid=PON_A_APID, expected=FAILURE)
            assert spmi_get(r, PON_A_APID, 0x8f) == 0x04

        # With pon-pshold-reference=off, PS_HOLD writes do not trigger PON S2 actions.
        spmi_put(r, PON_A_APID, 0x5a, 0x01)
        spmi_put(r, PON_A_APID, 0x5b, 0x80)
        r.put(HOLD, 0)
        assert r.get(HOLD) == 0
        r.monitor("query-status")
        assert not [e for e in r.events if e["event"] in ("RESET", "SHUTDOWN")]
        return {"apid_count": len(PPIDS),
                "soft_rb_spare_verified": True,
                "default_pshold_policy_isolated": True}
    finally:
        close_rig(cleanup, "machine-pmic-io-spare", r, expected_exit=0)


def pon_pshold_reset_spare_retention_and_rejection(
    qemu: str, directory: Path, cleanup: list[dict]
) -> dict:
    args = make_args(
        qemu,
        "tb371fc,ufs-enabled=off,spmi-profile=reference,"
        "pmic-io-reference=on,pon-pshold-reference=on",
    )
    r = None
    try:
        r = SpmiRig(args, directory)
        assert qom_get(r, "/machine/spmi/io",
                       "profile-id") == (PROFILE_BASE | 1)
        assert qom_get(r, "/machine/spmi/io", "pshold-connected") is True
        assert qom_get(r, "/machine/spmi/io", "pshold-level") is True
        assert r.get(HOLD) == 1

        # 1) S2_RESET_EN (0x5b bit 7) off -> falling PS_HOLD causes no reset.
        spmi_put(r, PON_A_APID, 0x5a, 0x01)
        spmi_put(r, PON_A_APID, 0x5b, 0x00)
        r.put(HOLD, 0)
        assert qom_get(r, "/machine/spmi/io", "pshold-level") is False
        r.put(HOLD, 1)
        assert qom_get(r, "/machine/spmi/io", "pshold-level") is True
        assert qom_get(r, "/machine/spmi/io", "pshold-reset-count") == 0

        # 2) Secondary PON (P_PON_D, 0xa08, PM8009) lacks qcom,system-reset -> isolated.
        spmi_put(r, PON_D_APID, 0x5a, 0x01)
        spmi_put(r, PON_D_APID, 0x5b, 0x80)
        r.put(HOLD, 0)
        r.put(HOLD, 1)
        r.monitor("query-status")
        assert not [e for e in r.events if e["event"] in ("RESET", "SHUTDOWN")]

        # 3) Unsupported S2 reset types reject without fabricating reset/poweroff.
        spmi_put(r, PON_A_APID, 0x5b, 0x80)
        for idx, bad_s2 in enumerate((0x00, 0x02, 0x06, 0x0f), start=1):
            spmi_put(r, PON_A_APID, 0x5a, bad_s2)
            r.put(HOLD, 0)
            r.put(HOLD, 1)
            assert qom_get(r, "/machine/spmi/io",
                           "pshold-rejected-count") == idx
        r.monitor("query-status")
        assert not [e for e in r.events if e["event"] in ("RESET", "SHUTDOWN")]
        stderr_text = r.log_path.read_text(errors="replace")
        assert "unsupported P_PON_A PS_HOLD S2 reset type 0xf" in stderr_text

        # 4) WARM_RESET (0x01) retains PON_SOFT_RB_SPARE (0x8f) and IMEM, resets volatile regs.
        r.put(IMEM + 0x65c, 0x77665502)
        spmi_put(r, PON_A_APID, 0x8f, 0x04)  # bootloader << 1
        spmi_put(r, PON_D_APID, 0x8f, 0x08)  # bootloader << 2
        spmi_put(r, PON_A_APID, 0x71, 0x04)
        spmi_put(r, PON_A_APID, 0x5a, 0x01)
        spmi_put(r, PON_A_APID, 0x5b, 0x80)
        r.put(HOLD, 0)
        r.wait_for(lambda: r.get(HOLD) == 1 and
                   qom_get(r, "/machine/spmi/io", "pshold-reset-count") == 1,
                   "WARM_RESET completion")
        r.monitor("query-status")
        resets = [e for e in r.events if e["event"] == "RESET"]
        assert len(resets) == 1
        assert resets[0]["data"] == {"guest": True, "reason": "guest-reset"}
        assert r.get(IMEM + 0x65c) == 0x77665502
        assert spmi_get(r, PON_A_APID, 0x8f) == 0x04
        assert spmi_get(r, PON_D_APID, 0x8f) == 0x08
        assert spmi_get(r, PON_A_APID, 0x5a) == 0
        assert spmi_get(r, PON_A_APID, 0x5b) == 0
        assert spmi_get(r, PON_A_APID, 0x71) == 0

        # 5) HARD_RESET (0x07) also retains PON_SOFT_RB_SPARE across guest reset.
        spmi_put(r, PON_A_APID, 0x8f, 0x02)  # recovery << 1
        spmi_put(r, PON_A_APID, 0x5a, 0x07)
        spmi_put(r, PON_A_APID, 0x5b, 0x80)
        r.put(HOLD, 0)
        r.wait_for(lambda: r.get(HOLD) == 1 and
                   qom_get(r, "/machine/spmi/io", "pshold-reset-count") == 2,
                   "HARD_RESET completion")
        assert spmi_get(r, PON_A_APID, 0x8f) == 0x02

        # 6) DVDD_HARD_RESET (0x08) clears PON_SOFT_RB_SPARE on reset.
        spmi_put(r, PON_A_APID, 0x8f, 0x5a)
        spmi_put(r, PON_D_APID, 0x8f, 0xa5)
        spmi_put(r, PON_A_APID, 0x5a, 0x08)
        spmi_put(r, PON_A_APID, 0x5b, 0x80)
        r.put(HOLD, 0)
        r.wait_for(lambda: r.get(HOLD) == 1 and
                   qom_get(r, "/machine/spmi/io", "pshold-reset-count") == 3,
                   "DVDD_HARD_RESET completion")
        assert spmi_get(r, PON_A_APID, 0x8f) == 0x00
        assert spmi_get(r, PON_D_APID, 0x8f) == 0x00

        # 7) Host cold system_reset without PMIC warm/hard reset clears 0x8f.
        spmi_put(r, PON_A_APID, 0x8f, 0x33)
        r.monitor("system_reset")
        r.wait_for(lambda: spmi_get(r, PON_A_APID, 0x8f) == 0x00,
                   "host cold system_reset clears spare")
        return {"warm_reset_retains_spare": True,
                "hard_reset_retains_spare": True,
                "dvdd_hard_reset_clears_spare": True,
                "host_cold_reset_clears_spare": True,
                "pon_d_isolated": True,
                "rejected_s2_codes_tested": [0x00, 0x02, 0x06, 0x0f]}
    finally:
        close_rig(cleanup, "pon-pshold-resets", r, expected_exit=0)


def pon_pshold_shutdown_and_dvdd_shutdown(
    qemu: str, directory: Path, cleanup: list[dict]
) -> dict:
    outcomes = []
    for idx, (label, s2_code) in enumerate((("normal-s2-04", 0x04), ("dvdd-s2-05", 0x05))):
        sub = directory / f"s{idx}"
        sub.mkdir()
        args = make_args(
            qemu,
            "tb371fc,ufs-enabled=off,spmi-profile=reference,"
            "pmic-io-reference=on,pon-pshold-reference=on",
            extra=["-no-shutdown", "-d", "unimp,guest_errors"],
        )
        r = None
        try:
            r = SpmiRig(args, sub)
            spmi_put(r, PON_A_APID, 0x5a, s2_code)
            spmi_put(r, PON_A_APID, 0x5b, 0x80)
            r.put(HOLD, 0)
            r.wait_for(
                lambda: any(e["event"] == "SHUTDOWN" for e in r.events) or
                        (r.monitor("query-status") and
                         any(e["event"] == "SHUTDOWN" for e in r.events)),
                f"PON S2 {s2_code:#x} guest shutdown event",
            )
            ev = [e for e in r.events if e["event"] == "SHUTDOWN"]
            assert len(ev) == 1
            assert ev[0]["data"] == {"guest": True,
                                     "reason": "guest-shutdown"}
            assert qom_get(r, "/machine/spmi/io",
                           "pshold-shutdown-count") == 1
            outcomes.append({"mode": label, "s2_code": s2_code,
                             "event": ev[0]["data"]})
        finally:
            close_rig(cleanup, f"pon-s2-{label}", r, expected_exit=0)
    return {"shutdown_outcomes": outcomes}


def volume_up_handoff_observer_only_contract(
    qemu: str, directory: Path, cleanup: list[dict]
) -> dict:
    args = make_args(
        qemu,
        "tb371fc,ufs-enabled=off,spmi-profile=reference,"
        "pmic-io-reference=on,volume-up-handoff-reference=on",
    )
    r = None
    try:
        r = SpmiRig(args, directory)
        assert qom_get(r, "/machine/spmi/io",
                       "profile-id") == (PROFILE_BASE | 2)

        # Mirror UniXNU Tb371fcButtonsRuntime.cpp: scan APID table and use ONLY
        # observer reads (no SPMI writes at all).
        found = {}
        for apid in range(64):
            word = r.get(CORE + 0x900 + 4 * apid)
            if word:
                found[(word >> 8) & 0xfff] = apid
        assert found[0x008] == PON_A_APID
        assert found[0x0c5] == GPIO6_APID

        gpio6 = {reg: spmi_get(r, GPIO6_APID, reg)
                 for reg in (0x04, 0x05, 0x10, 0x40, 0x41, 0x42, 0x44, 0x45, 0x46)}
        assert gpio6 == {
            0x04: 0x10,  # PMIC_GPIO_TYPE
            0x05: 0x11,  # PMIC_GPIO_SUBTYPE_GPIO_MV (in 0x10..0x13)
            0x10: 0x01,  # Active-low unpressed -> high via internal pull-up
            0x40: 0x00,  # Digital input (mode & 3 == 0)
            0x41: 0x01,  # VIN1 (power-source = <1>)
            0x42: 0x00,  # Pull-up 30 uA (< 4)
            0x44: 0x00,  # Normal function
            0x45: 0x01,  # Low digital drive
            0x46: 0x80,  # Master input-enable (bit 7)
        }

        # Every other GPIO remains at unconfigured default (pull=5, en=0, rt=0).
        for apid in range(IO_FIRST, IO_FIRST + 38):
            if apid == GPIO6_APID:
                continue
            assert spmi_get(r, apid, 0x42) == 5
            assert spmi_get(r, apid, 0x46) == 0
            assert spmi_get(r, apid, 0x10) == 0

        # Active-low external button press (0) and release (1) observed via RT_STS.
        pin(r, "gpio-in", GPIO6_INDEX, 0)
        assert spmi_get(r, GPIO6_APID, 0x10) == 0x00
        pin(r, "gpio-in", GPIO6_INDEX, 1)
        assert spmi_get(r, GPIO6_APID, 0x10) == 0x01

        # System reset re-applies the GPIO6 handoff seed while keeping external wire.
        pin(r, "gpio-in", GPIO6_INDEX, 0)
        r.monitor("system_reset")
        r.wait_for(lambda: spmi_get(r, GPIO6_APID, 0x46) == 0x80,
                   "GPIO6 handoff re-seeded on reset")
        assert spmi_get(r, GPIO6_APID, 0x10) == 0x00
        pin(r, "gpio-in", GPIO6_INDEX, 1)
        assert spmi_get(r, GPIO6_APID, 0x10) == 0x01
        return {"gpio6_ppid": "0x0c5", "gpio6_apid": GPIO6_APID,
                "observer_only_probe_passed": True,
                "active_low_press_release_verified": True}
    finally:
        close_rig(cleanup, "volume-up-handoff", r, expected_exit=0)


TCG_ASM = r"""
.section .text
.global _start
_start:
    msr daifset, #15

    /* Compute 2 us in CNTVCT ticks so SPMI 1 us delay completes deterministically. */
    mrs x20, cntfrq_el0
    movz x21, #0x4240
    movk x21, #0x000f, lsl #16
    add x22, x20, x21
    udiv x22, x22, x21
    lsl x22, x22, #1
    cmp x22, #4
    b.hs 1f
    mov x22, #4
1:
    /* x23 = OBS bank for PON_A (APID 59 = 0x3b -> 0x0e600000 + 59*0x80 = 0x0e601d80) */
    movz x23, #0x1d80
    movk x23, #0x0e60, lsl #16
    /* x24 = RW bank for PON_A (APID 59 -> 0x0c600000 + 59*0x10000 = 0x0c9b0000) */
    movz x24, #0x0000
    movk x24, #0x0c9b, lsl #16
    /* x25 = OBS bank for GPIO6 (APID 26 = 0x1a -> 0x0e600000 + 26*0x80 = 0x0e600d00) */
    movz x25, #0x0d00
    movk x25, #0x0e60, lsl #16
    /* x26 = mailbox in RAM (0x81000000), x27 = IMEM (0x146bf000), x28 = PS_HOLD (0x0c264000) */
    movz x26, #0x0000
    movk x26, #0x8100, lsl #16
    movz x27, #0xf000
    movk x27, #0x146b, lsl #16
    movz x28, #0x4000
    movk x28, #0x0c26, lsl #16

    /* Read GPIO6 0x46 (en_ctl) and 0x10 (rt_sts) via observer only. */
    mov x0, x25
    mov w1, #0x46
    bl spmi_obs_read1
    mov w14, w0

    mov x0, x25
    mov w1, #0x10
    bl spmi_obs_read1
    mov w15, w0

    /* Read PON_A 0x8f (PON_SOFT_RB_SPARE) via observer. */
    mov x0, x23
    mov w1, #0x8f
    bl spmi_obs_read1
    mov w16, w0

    cbnz w16, second_boot

first_boot:
    /* Record Boot 1 observations at 0x81000000: magic, gpio6_en, gpio6_rt, spare0 */
    movz w9, #0x3142
    movk w9, #0x5442, lsl #16
    str w9, [x26, #0]
    str w14, [x26, #4]
    str w15, [x26, #8]
    str w16, [x26, #12]

    /* Write IMEM restart reason at 0x146bf65c = 0x77665502 */
    movz w9, #0x5502
    movk w9, #0x7766, lsl #16
    str w9, [x27, #0x65c]

    /* Program PON_A: 0x8f = 0x04 (bootloader<<1), 0x5a = 0x01 (WARM_RESET), 0x5b = 0x80 */
    mov x0, x24
    mov w1, #0x8f
    mov w2, #0x04
    bl spmi_rw_write1

    mov x0, x24
    mov w1, #0x5a
    mov w2, #0x01
    bl spmi_rw_write1

    mov x0, x24
    mov w1, #0x5b
    mov w2, #0x80
    bl spmi_rw_write1

    dsb sy
    /* Drop PS_HOLD -> triggers WARM_RESET */
    str wzr, [x28]
    dsb sy
2:  wfi
    b 2b

second_boot:
    /* Read PON_A 0x5b (must be reset to 0) and IMEM+0x65c (must remain 0x77665502). */
    mov x0, x23
    mov w1, #0x5b
    bl spmi_obs_read1
    mov w17, w0
    ldr w18, [x27, #0x65c]

    movz w9, #0x3242
    movk w9, #0x5442, lsl #16
    str w9, [x26, #16]
    str w16, [x26, #20]
    str w17, [x26, #24]
    str w18, [x26, #28]
    str w14, [x26, #32]
    str w15, [x26, #36]

    /* Program PON_A: 0x5a = 0x04 (SHUTDOWN), 0x5b = 0x80, then drop PS_HOLD. */
    mov x0, x24
    mov w1, #0x5a
    mov w2, #0x04
    bl spmi_rw_write1

    mov x0, x24
    mov w1, #0x5b
    mov w2, #0x80
    bl spmi_rw_write1

    dsb sy
    str wzr, [x28]
    dsb sy
3:  wfi
    b 3b

/* x0 = obs bank, w1 = reg offset -> returns byte in w0 */
spmi_obs_read1:
    lsl w3, w1, #4
    movz w4, #0x0800, lsl #16
    orr w3, w3, w4
    str w3, [x0, #0]
    dsb sy
4:  ldr w4, [x0, #8]
    tbnz w4, #0, 5f
    mrs x5, cntvct_el0
6:  isb
    mrs x6, cntvct_el0
    sub x6, x6, x5
    cmp x6, x22
    b.lo 6b
    b 4b
5:  ldr w0, [x0, #24]
    and w0, w0, #0xff
    ret

/* x0 = rw bank, w1 = reg offset, w2 = byte */
spmi_rw_write1:
    str w2, [x0, #16]
    str wzr, [x0, #20]
    lsl w3, w1, #4
    dsb sy
    str w3, [x0, #0]
    dsb sy
7:  ldr w4, [x0, #8]
    tbnz w4, #0, 8f
    mrs x5, cntvct_el0
9:  isb
    mrs x6, cntvct_el0
    sub x6, x6, x5
    cmp x6, x22
    b.lo 9b
    b 7b
8:  ret
"""


class SimpleQmp:
    def __init__(self, sock_path: Path, proc: subprocess.Popen, timeout: float = 15.0):
        self.events: list[dict] = []
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(timeout)
        deadline = time.monotonic() + timeout
        while True:
            try:
                self.sock.connect(str(sock_path))
                break
            except (FileNotFoundError, ConnectionRefusedError):
                if proc.poll() is not None:
                    raise RuntimeError(f"QEMU exited early ({proc.returncode})")
                if time.monotonic() >= deadline:
                    raise TimeoutError("Timed out connecting QMP")
                time.sleep(0.02)
        self.stream = self.sock.makefile("rb")
        greeting = json.loads(self.stream.readline())
        assert "QMP" in greeting, greeting
        self.cmd("qmp_capabilities")

    def cmd(self, execute: str, arguments: dict | None = None):
        payload: dict = {"execute": execute}
        if arguments is not None:
            payload["arguments"] = arguments
        self.sock.sendall((json.dumps(payload) + "\n").encode())
        while True:
            line = self.stream.readline()
            if not line:
                raise RuntimeError(f"EOF waiting for {execute}")
            msg = json.loads(line)
            if "event" in msg:
                self.events.append(msg)
                continue
            if "error" in msg:
                raise RuntimeError(f"QMP {execute} failed: {msg['error']}")
            return msg["return"]

    def close(self):
        try:
            self.stream.close()
        finally:
            self.sock.close()


def tcg_cpu_warm_reboot_spare_and_shutdown(
    qemu: str, directory: Path, cleanup: list[dict]
) -> dict:
    asm = directory / "guest.S"
    obj = directory / "guest.o"
    bin_path = directory / "guest.bin"
    asm.write_text(TCG_ASM)
    subprocess.run(["aarch64-linux-gnu-as", "-march=armv8-a",
                    "-o", str(obj), str(asm)], check=True)
    subprocess.run(["aarch64-linux-gnu-objcopy", "-O", "binary",
                    "-j", ".text", str(obj), str(bin_path)], check=True)
    relocs = subprocess.check_output(["aarch64-linux-gnu-readelf", "-r", str(obj)],
                                     text=True)
    assert "There are no relocations" in relocs, relocs

    with tempfile.TemporaryDirectory(prefix="pon-tcg-") as tmp:
        qmp_sock = Path(tmp) / "qmp.sock"
        dump_file = directory / "mailbox.bin"
        stderr_path = directory / "qemu.stderr"
        cmd = [
            qemu,
            "-M", "tb371fc,ufs-enabled=off,spmi-profile=reference,"
                  "pmic-io-reference=on,pon-pshold-reference=on,"
                  "volume-up-handoff-reference=on",
            "-accel", "tcg", "-m", "128M", "-smp", "8", "-S",
            "-no-shutdown",
            "-display", "none", "-serial", "null", "-monitor", "none",
            "-qmp", f"unix:{qmp_sock},server=on,wait=off",
            "-device", f"loader,file={bin_path},addr=0x80200000,cpu-num=0,force-raw=on",
            "-d", "unimp,guest_errors",
        ]
        qmp = None
        with stderr_path.open("wb") as err:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=err)
            try:
                qmp = SimpleQmp(qmp_sock, proc)
                qmp.cmd("cont")
                deadline = time.monotonic() + 20.0
                while time.monotonic() < deadline:
                    status = qmp.cmd("query-status")
                    if any(e["event"] == "SHUTDOWN" for e in qmp.events):
                        break
                    time.sleep(0.05)
                else:
                    raise TimeoutError(f"Guest did not complete warm-reset->shutdown: {qmp.events}")

                resets = [e for e in qmp.events if e["event"] == "RESET"]
                stops = [e for e in qmp.events if e["event"] == "SHUTDOWN"]
                assert len(resets) == 1 and len(stops) == 1, qmp.events
                assert resets[0]["data"] == {"guest": True, "reason": "guest-reset"}
                assert stops[0]["data"] == {"guest": True,
                                            "reason": "guest-shutdown"}
                assert qmp.events.index(resets[0]) < qmp.events.index(stops[0])

                assert qmp.cmd("qom-get", {"path": "/machine/spmi/io",
                                           "property": "pshold-reset-count"}) == 1
                assert qmp.cmd("qom-get", {"path": "/machine/spmi/io",
                                           "property": "pshold-shutdown-count"}) == 1
                assert qmp.cmd("qom-get", {"path": "/machine/spmi/io",
                                           "property": "pon-a-soft-rb-spare"}) == 0x04

                qmp.cmd("pmemsave", {"val": 0x81000000, "size": 40,
                                     "filename": str(dump_file)})
                words = struct.unpack("<10I", dump_file.read_bytes())
                assert words == (
                    0x54423142,  # Boot 1 marker
                    0x80,        # Boot 1 GPIO6 0x46 en_ctl
                    0x01,        # Boot 1 GPIO6 0x10 rt_sts (unpressed high)
                    0x00,        # Boot 1 initial PON_SOFT_RB_SPARE
                    0x54423242,  # Boot 2 marker after WARM_RESET
                    0x04,        # Boot 2 retained PON_SOFT_RB_SPARE (bootloader<<1)
                    0x00,        # Boot 2 cleared PON_PS_HOLD_RST_CTL2 (0x5b)
                    0x77665502,  # Boot 2 retained IMEM restart reason
                    0x80,        # Boot 2 re-seeded GPIO6 0x46 en_ctl
                    0x01,        # Boot 2 re-seeded GPIO6 0x10 rt_sts
                ), [hex(w) for w in words]
                qmp.cmd("quit")
            finally:
                if qmp is not None:
                    if proc.poll() is None:
                        try:
                            qmp.cmd("quit")
                        except Exception:
                            pass
                    qmp.close()
                record_reaped(cleanup, "tcg-warm-reset-and-stop", proc, expected_exit=0)
    return {
        "guest_cpu_executed": True,
        "binary_bytes": bin_path.stat().st_size,
        "binary_sha256": sha256_file(bin_path),
        "boot1_and_boot2_words_verified": 10,
    }


def locate_io_v2_section(data: bytes) -> dict:
    marker = bytes([len("qcom-pm8150-io-reference")]) + b"qcom-pm8150-io-reference"
    pos = data.find(marker)
    assert pos >= 0, "qcom-pm8150-io-reference section header not found"
    off = pos + len(marker)
    instance_id, version_id = struct.unpack(">II", data[off:off + 8])
    assert instance_id == 0 and version_id == 2, (instance_id, version_id)
    body = off + 8
    # Layout of vmstate_io v2:
    # irq: 43 * 6 = 258
    # regs: 43 * 256 = 11008
    # input: 38, input_connected: 38, pon_input: 2, thermal_state: 3, thermal_alarm: 3
    # pon_deadline: 4 * 8 = 32, timer: 8
    # v2 tail: migrated_profile_id (4), pshold_level (1), pshold_connected (1),
    #          pshold_reset_count (4), pshold_shutdown_count (4), pshold_rejected_count (4)
    regs_off = body + 258
    v2_tail_off = body + 258 + 11008 + 38 + 38 + 2 + 3 + 3 + 32 + 8
    prof_id, pshold_lvl, pshold_conn, rst_cnt, shd_cnt, rej_cnt = struct.unpack(
        ">IBBIII", data[v2_tail_off:v2_tail_off + 18]
    )
    assert prof_id == (PROFILE_BASE | 3), hex(prof_id)
    assert pshold_lvl == 1 and pshold_conn == 1, (pshold_lvl, pshold_conn)
    assert rst_cnt == 0 and shd_cnt == 0 and rej_cnt == 1, (rst_cnt, shd_cnt, rej_cnt)
    return {
        "header_offset": pos,
        "body_offset": body,
        "regs_offset": regs_off,
        "v2_tail_offset": v2_tail_off,
        "payload_bytes": (v2_tail_off + 18) - body,
    }


def run_incoming_rejection(qemu: str, machine: str, stream_path: Path,
                           directory: Path, cleanup: list[dict],
                           fixture: str) -> dict:
    directory.mkdir(parents=True, exist_ok=True)
    args = make_args(qemu, machine)
    target = None
    try:
        target = SpmiRig(args, directory, incoming=True)
        target.monitor("migrate-incoming", {"uri": f"file:{stream_path}"})
        target.wait_for(lambda: target.process.poll() is not None,
                        f"destination rejects {fixture}", timeout=15)
        log = target.log_path.read_text(errors="replace")
        assert "load of migration failed" in log or "Invalid argument" in log, log
        proc = target.process
        target.close()
        record_reaped(cleanup, fixture, proc, expected_exit=1)
        target = None
        return {"fixture": fixture, "rejected": True, "stderr": log.strip()}
    finally:
        if target is not None:
            close_rig(cleanup, fixture, target, expected_exit=1)


def migration_and_negative_stream_guards(
    qemu: str, directory: Path, cleanup: list[dict]
) -> dict:
    full_machine = (
        "tb371fc,ufs-enabled=off,spmi-profile=reference,"
        "pmic-io-reference=on,pon-pshold-reference=on,"
        "volume-up-handoff-reference=on"
    )
    stream_path = directory / "pm8150-pon-v2.mig"
    src_args = make_args(qemu, full_machine)
    dst_args = make_args(qemu, full_machine)

    source = target = None
    try:
        (directory / "src").mkdir()
        (directory / "dst").mkdir()
        source = SpmiRig(src_args, directory / "src")
        # Record one rejected S2 code, arm WARM_RESET + spare bytes, press GPIO6,
        # and start an in-flight PON key debounce before checkpointing.
        spmi_put(source, PON_A_APID, 0x5b, 0x80)
        spmi_put(source, PON_A_APID, 0x5a, 0x0f)
        source.put(HOLD, 0)
        source.put(HOLD, 1)
        assert qom_get(source, "/machine/spmi/io", "pshold-rejected-count") == 1

        spmi_put(source, PON_A_APID, 0x8f, 0x04)
        spmi_put(source, PON_D_APID, 0x8f, 0x0c)
        spmi_put(source, PON_A_APID, 0x5a, 0x01)
        spmi_put(source, PON_A_APID, 0x71, 4)
        source.configure_irq(irq_type=3, high=3, low=3, mask=3, apid=PON_A_APID)
        pin(source, "gpio-in", GPIO6_INDEX, 0)
        assert spmi_get(source, GPIO6_APID, 0x10) == 0x00
        pin(source, "pon-in", 0, 1)
        now = source.step(400000)
        assert spmi_get(source, PON_A_APID, 0x10) == 0
        now += 1000

        source.monitor("stop")
        source.monitor("migrate", {"uri": f"file:{stream_path}"})
        assert wait_migration(source)["status"] == "completed"
    finally:
        close_rig(cleanup, "migration-source-full", source, expected_exit=0)

    raw_stream = stream_path.read_bytes()
    stream_sha = hashlib.sha256(raw_stream).hexdigest()
    layout = locate_io_v2_section(raw_stream)

    # Restore into matching destination, verify all state + debounce + armed WARM_RESET.
    try:
        target = SpmiRig(dst_args, directory / "dst", incoming=True)
        target.step(now)
        target.monitor("migrate-incoming", {"uri": f"file:{stream_path}"})
        assert wait_migration(target)["status"] == "completed"
        assert qom_get(target, "/machine/spmi/io", "pshold-rejected-count") == 1
        assert qom_get(target, "/machine/spmi/io", "pon-a-soft-rb-spare") == 0x04
        assert qom_get(target, "/machine/spmi/io", "pon-d-soft-rb-spare") == 0x0c
        assert qom_get(target, "/machine/spmi/io", "pshold-level") is True
        target.monitor("cont")
        target.command(f"clock_set {now}")
        assert spmi_get(target, GPIO6_APID, 0x10) == 0x00
        target.step(580000)
        assert spmi_get(target, PON_A_APID, 0x10) == 1

        # Trigger the migrated armed WARM_RESET on the destination!
        target.put(HOLD, 0)
        target.wait_for(
            lambda: target.get(HOLD) == 1 and
                    qom_get(target, "/machine/spmi/io", "pshold-reset-count") == 1,
            "migrated WARM_RESET executes on destination",
        )
        assert spmi_get(target, PON_A_APID, 0x8f) == 0x04
        assert spmi_get(target, PON_D_APID, 0x8f) == 0x0c
    finally:
        close_rig(cleanup, "migration-target-full", target, expected_exit=0)

    # Bidirectional unmodified-stream profile mismatch rejections.
    mismatches = []
    for idx, (name, bad_dst_machine) in enumerate((
        ("pon-pshold-on-to-off",
         "tb371fc,ufs-enabled=off,spmi-profile=reference,"
         "pmic-io-reference=on,volume-up-handoff-reference=on"),
        ("volume-up-on-to-off",
         "tb371fc,ufs-enabled=off,spmi-profile=reference,"
         "pmic-io-reference=on,pon-pshold-reference=on"),
    )):
        mismatches.append(run_incoming_rejection(
            qemu, bad_dst_machine, stream_path, directory / f"r{idx}", cleanup, name
        ))

    # Also test off->on (source has spmi-profile=off, destination has pmic-io-reference=on)
    # and pon-pshold off->on.
    for idx, (src_name, src_mach, dst_mach) in enumerate((
        ("pon-pshold-off-to-on",
         "tb371fc,ufs-enabled=off,spmi-profile=reference,pmic-io-reference=on",
         "tb371fc,ufs-enabled=off,spmi-profile=reference,"
         "pmic-io-reference=on,pon-pshold-reference=on"),
        ("spmi-off-to-pmic-io-on",
         "tb371fc,ufs-enabled=off",
         "tb371fc,ufs-enabled=off,spmi-profile=reference,pmic-io-reference=on"),
    )):
        s_mig = directory / f"{src_name}.mig"
        s_dir = directory / f"ms{idx}"
        s_dir.mkdir()
        with tempfile.TemporaryDirectory(prefix="pon-migsrc-") as tmp_qmp:
            qmp_sock = Path(tmp_qmp) / "qmp.sock"
            s_cmd = [
                qemu, "-M", src_mach, "-accel", "qtest", "-m", "128M", "-S",
                "-display", "none", "-serial", "none", "-monitor", "none",
                "-qmp", f"unix:{qmp_sock},server=on,wait=off",
                "-d", "unimp,guest_errors",
            ]
            s_qmp = None
            with (s_dir / "qemu.stderr").open("wb") as s_err:
                s_proc = subprocess.Popen(s_cmd, stdin=subprocess.DEVNULL,
                                          stdout=subprocess.DEVNULL, stderr=s_err)
                try:
                    s_qmp = SimpleQmp(qmp_sock, s_proc)
                    s_qmp.cmd("migrate", {"uri": f"file:{s_mig}"})
                    mig_deadline = time.monotonic() + 15.0
                    while time.monotonic() < mig_deadline:
                        st = s_qmp.cmd("query-migrate").get("status")
                        if st == "completed":
                            break
                        if st in ("failed", "cancelled"):
                            raise RuntimeError(f"Outgoing migration {st}")
                        time.sleep(0.02)
                    else:
                        raise TimeoutError("Outgoing migration timed out")
                    s_qmp.cmd("quit")
                finally:
                    if s_qmp is not None:
                        if s_proc.poll() is None:
                            try:
                                s_qmp.cmd("quit")
                            except Exception:
                                pass
                        s_qmp.close()
                    record_reaped(cleanup, f"{src_name}-src", s_proc, expected_exit=0)
        mismatches.append(run_incoming_rejection(
            qemu, dst_mach, s_mig, directory / f"md{idx}", cleanup, src_name
        ))

    # Three 1-bit corrupted stream rejections inside vmstate_io v2.
    corruptions = []
    mutations = [
        ("flip-profile-id-bit0", layout["v2_tail_offset"] + 3, 0x01),
        ("flip-pshold-level-bit1", layout["v2_tail_offset"] + 4, 0x02),
        ("flip-gpio1-reg-0x8f-bit0", layout["regs_offset"] + 0x8f, 0x01),
    ]
    for idx, (name, byte_off, mask) in enumerate(mutations):
        mutated = bytearray(raw_stream)
        mutated[byte_off] ^= mask
        changed_bits = sum((a ^ b).bit_count() for a, b in zip(raw_stream, mutated))
        assert changed_bits == 1
        mut_path = directory / f"{name}.mig"
        mut_path.write_bytes(mutated)
        res = run_incoming_rejection(
            qemu, full_machine, mut_path, directory / f"c{idx}", cleanup, name
        )
        res["changed_bits"] = changed_bits
        res["original_stream_unchanged"] = (sha256_file(stream_path) == stream_sha)
        assert res["original_stream_unchanged"]
        corruptions.append(res)

    assert sha256_file(stream_path) == stream_sha
    return {
        "migration_sha256": stream_sha,
        "vmstate_version": 2,
        "vmstate_payload_bytes": layout["payload_bytes"],
        "rejected_migrations": mismatches,
        "corrupted_stream_rejections": corruptions,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    qemu = str(args.qemu.resolve())
    qemu_before = sha256_file(Path(qemu))
    args.out.mkdir(parents=True, exist_ok=False)

    suite_fns = [
        startup_and_runtime_property_guards,
        machine_pmic_io_and_soft_rb_spare_contract,
        pon_pshold_reset_spare_retention_and_rejection,
        pon_pshold_shutdown_and_dvdd_shutdown,
        volume_up_handoff_observer_only_contract,
        tcg_cpu_warm_reboot_spare_and_shutdown,
        migration_and_negative_stream_guards,
    ]
    checks = []
    cleanup: list[dict] = []
    started = time.monotonic()
    for idx, fn in enumerate(suite_fns):
        sub = args.out / str(idx)
        sub.mkdir()
        try:
            details = fn(qemu, sub, cleanup)
            checks.append({"name": fn.__name__, "passed": True, **details})
        except Exception:
            checks.append({"name": fn.__name__, "passed": False,
                           "error": traceback.format_exc()})

    qemu_after = sha256_file(Path(qemu))
    passed = (
        len(checks) == len(suite_fns)
        and all(c["passed"] for c in checks)
        and qemu_before == qemu_after
        and len(cleanup) > 0
        and all(c["actually_waited_and_reaped"]
                and c["exit_code"] == c["expected_exit_code"]
                and not c["forced_terminate"]
                and not c["forced_kill"]
                for c in cleanup)
    )
    report = {
        "schema": "tb371fc-pm8150-pon-lifecycle-v1",
        "passed": passed,
        "check_count": len(checks),
        "qemu_sha256": qemu_before,
        "binary_unchanged": qemu_before == qemu_after,
        "test_sha256": sha256_file(Path(__file__)),
        "guest_cpu_executed": any(c.get("guest_cpu_executed") is True and c.get("passed") is True for c in checks),
        "physical_pmic_analog_claimed": False,
        "native_register_capture_claimed": False,
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "checks": checks,
        "cleanup": cleanup,
        "scope": (
            "Explicit board-level PMIC digital I/O options, PON_SOFT_RB_SPARE "
            "(0x8f) reboot-mode byte, PS_HOLD -> P_PON_A S2 warm/hard/DVDD "
            "reset and guest power-off policy, PM8150 GPIO6 active-low pull-up "
            "handoff for observer SPMI button clients, AArch64 TCG warm-reboot "
            "execution, and VMState v2 migration/rejection guards; no physical "
            "PMIC analog rails, ADC readings or native silicon register dump "
            "is claimed."
        ),
    }
    (args.out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({k: report[k] for k in (
        "schema", "passed", "check_count", "binary_unchanged",
        "guest_cpu_executed", "elapsed_seconds"
    )}, indent=2))
    if not passed:
        for c in checks:
            if not c["passed"]:
                print(f"FAILED {c['name']}:\n{c.get('error', '')}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
