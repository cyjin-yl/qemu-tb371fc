#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Acceptance gate for opt-in TB371FC SPMI PMIC5 ADC5 synthetic-reference model."""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import tempfile
import time
import traceback

from test_geni_migration import wait_migration
from test_spmi_pmic_arb import (
    SpmiRig, CORE, CNFG, INTR, FAILURE,
)

if not __debug__:
    raise SystemExit("Acceptance requires assertions; do not use -O.")

SCHEMA = "tb371fc-spmi-adc5-reference-v1"
EXPECTED_CHECKS = 12
PROFILE_ID = 0x41444335
VMSTATE_NAME = "qcom-spmi-adc5-reference"
VMSTATE_VERSION = 1
VMSTATE_PAYLOAD_BYTES = 1110

ADC_B_APID = 16    # PPID 0x231, PM8150B SID 2
ADC_CAL_APID = 17  # PPID 0x237, PM8150B SID 2 cal control
ADC_A_APID = 18    # PPID 0x031, PM8150 SID 0
ADC_L_APID = 19    # PPID 0x431, PM8150L SID 4

PDC = 0x0b220000
GICD = 0x17a00000
SPI = 481
INTID = SPI + 32
PDC_ENABLE = PDC + 0x10
PDC_CONFIG_PIN1 = PDC + 0x110 + 4
RAM_WITNESS_ADDR = 0x80001000
RAM_WITNESS_VAL = 0x4144433552454631

FULL_SCALE_CODE = 0x70e4
VADC_REF_UV = 1_875_000
PMIC5_CHG_TEMP_SCALE_FACTOR = 377_500

# Linux 6.12 drivers/iio/adc/qcom-vadc-common.c NTCG104EF104 100k pull-up (1.875V)
ADCMAP_100K_1875 = (
    (1831, -40000), (1814, -35000), (1791, -30000), (1761, -25000),
    (1723, -20000), (1675, -15000), (1616, -10000), (1545, -5000),
    (1463, 0), (1370, 5000), (1268, 10000), (1160, 15000),
    (1049, 20000), (937, 25000), (828, 30000), (726, 35000),
    (630, 40000), (544, 45000), (467, 50000), (399, 55000),
)


def sha256_file(path: Path | str) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def c_div_s64(a: int, b: int) -> int:
    assert b > 0
    if a >= 0:
        return a // b
    return -((-a) // b)


def scale_code_voltage_factor(code: int, num: int, den: int, factor: int) -> int:
    if code > 0x7fff:
        code = 0
    voltage = c_div_s64(code * VADC_REF_UV, FULL_SCALE_CODE)
    if voltage > 0:
        voltage = c_div_s64(voltage * den, num * factor)
    else:
        voltage = 0
    return voltage


def scale_volt_uv(code: int, num: int = 1, den: int = 1) -> int:
    return scale_code_voltage_factor(code, num, den, 1)


def scale_die_temp_mdegc(code: int) -> int:
    mk = scale_code_voltage_factor(code, 1, 1, 2)
    return mk - 273_150


def scale_chg5_temp_mdegc(code: int) -> int:
    return PMIC5_CHG_TEMP_SCALE_FACTOR - scale_code_voltage_factor(code, 1, 1, 4)


def scale_therm_100k_mdegc(code: int) -> int:
    mv = scale_code_voltage_factor(code, 1, 1, 1000)
    for i in range(len(ADCMAP_100K_1875) - 1):
        x0, y0 = ADCMAP_100K_1875[i]
        x1, y1 = ADCMAP_100K_1875[i + 1]
        if x0 >= mv >= x1:
            if x0 == mv:
                return y0
            if x1 == mv:
                return y1
            return y0 + c_div_s64((mv - x0) * (y1 - y0), x1 - x0)
    raise AssertionError(f"out of table mv={mv}")


PM8150_CHANNELS = (
    (0x00, 0x0000, "volt", (1, 1), 0, False, 0),
    (0x01, 0x4b43, "volt", (1, 1), 1_250_021, False, 0),
    (0x02, 0x70e4, "volt", (1, 1), 1_875_000, False, 0),
    (0x06, 0x24bf, "die_temp", (1, 1), 32_007, False, 0),
    (0x4c, 0x3872, "therm_100k", (1, 1), 25_000, True, 2),
    (0x4d, 0x3872, "therm_100k", (1, 1), 25_000, True, 2),
    (0x4e, 0x3872, "therm_100k", (1, 1), 25_000, True, 2),
    (0x82, 0x25a1, "volt", (1, 3), 1_874_934, False, 0),
    (0x83, 0x4c44, "volt", (1, 3), 3_800_085, False, 0),
    (0x85, 0x3c35, "volt", (1, 3), 2_999_934, False, 0),
)

PM8150B_CHANNELS = (
    (0x00, 0x0000, "volt", (1, 1), 0, False, 0),
    (0x01, 0x4b43, "volt", (1, 1), 1_250_021, False, 0),
    (0x02, 0x70e4, "volt", (1, 1), 1_875_000, False, 0),
    (0x06, 0x24bf, "die_temp", (1, 1), 32_007, False, 0),
    (0x07, 0x0000, "volt", (1, 1), 0, False, 0),
    (0x08, 0x0000, "volt", (1, 16), 0, False, 0),
    (0x09, 0x53b1, "chg_temp", (1, 1), 29_993, False, 0),
    (0x0e, 0x5399, "volt", (1, 1), 1_388_473, False, 2),
    (0x1e, 0x0000, "volt", (1, 6), 0, False, 0),
    (0x4b, 0x3872, "volt", (1, 1), 937_500, True, 2),
    (0x4e, 0x3872, "therm_100k", (1, 1), 25_000, True, 2),
    (0x4f, 0x3872, "therm_100k", (1, 1), 25_000, True, 2),
    (0x82, 0x25a1, "volt", (1, 3), 1_874_934, False, 0),
    (0x83, 0x4c44, "volt", (1, 3), 3_800_085, False, 0),
    (0x99, 0x0000, "volt", (1, 3), 0, False, 0),
)

PM8150L_CHANNELS = (
    (0x00, 0x0000, "volt", (1, 1), 0, False, 0),
    (0x01, 0x4b43, "volt", (1, 1), 1_250_021, False, 0),
    (0x02, 0x70e4, "volt", (1, 1), 1_875_000, False, 0),
    (0x06, 0x24bf, "die_temp", (1, 1), 32_007, False, 0),
    (0x4d, 0x3872, "therm_100k", (1, 1), 25_000, True, 2),
    (0x4e, 0x3872, "therm_100k", (1, 1), 25_000, True, 2),
    (0x4f, 0x3872, "therm_100k", (1, 1), 25_000, True, 2),
    (0x82, 0x25a1, "volt", (1, 3), 1_874_934, False, 0),
    (0x83, 0x4c44, "volt", (1, 3), 3_800_085, False, 0),
)


class RouteRig(SpmiRig):
    """Preserve un-intercepted SPMI -> PDC pin 1 -> GICv3 SPI 481 wiring."""

    def __init__(self, args, directory, incoming=False):
        self.suppressed_interceptions = 0
        super().__init__(args, directory, incoming=incoming)

    def command(self, line):
        if line.startswith("irq_intercept_out "):
            self.suppressed_interceptions += 1
            return []
        return super().command(line)

    def pending(self, spi=SPI):
        intid = spi + 32
        return bool(self.get(GICD + 0x200 + 4 * (intid // 32)) &
                    (1 << (intid % 32)))

    def prepare_parent(self):
        cfg = GICD + 0xc00 + 4 * (INTID // 16)
        edge_bit = 1 << (2 * (INTID % 16) + 1)
        self.put(cfg, self.get(cfg) & ~edge_bit)
        assert not (self.get(cfg) & edge_bit)
        self.put(GICD + 0x280 + 4 * (INTID // 32), 1 << (INTID % 32))
        self.put(GICD + 0x100 + 4 * (INTID // 32), 1 << (INTID % 32))
        self.put(GICD, self.get(GICD) | 3)
        self.put(PDC_CONFIG_PIN1, 4)
        self.put(PDC_ENABLE, self.get(PDC_ENABLE) | 2)
        assert self.get(PDC_CONFIG_PIN1) == 4
        assert self.get(PDC_ENABLE) & 2
        assert not self.pending()


def make_args(qemu: str, machine: str, extra: list[str] | None = None):
    ns = argparse.Namespace()
    ns.qemu = qemu
    ns.base = CORE
    ns.qom_path = "/machine/spmi"
    ns.ee = 0
    ns.machine = machine
    ns.extra_qemu_args = list(extra or []) + ["-d", "unimp,guest_errors"]
    return ns


def record_reaped(cleanup: list[dict], fixture: str, proc: subprocess.Popen,
                  expected_exit: int = 0) -> None:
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


def close_rig(cleanup: list[dict], fixture: str, rig: SpmiRig | None,
              expected_exit: int = 0) -> None:
    if rig is None:
        return
    proc = rig.process
    rig.close()
    record_reaped(cleanup, fixture, proc, expected_exit=expected_exit)


def qom_get(rig: SpmiRig, path: str, prop: str):
    return rig.monitor("qom-get", {"path": path, "property": prop})


def rb(rig: SpmiRig, apid: int, reg: int, length: int = 1) -> int:
    raw = rig.transfer(apid, reg, length)
    return int.from_bytes(raw, "little")


def wb(rig: SpmiRig, apid: int, reg: int, val: int) -> None:
    rig.write_bytes(reg, bytes([val]), apid=apid)


def adc5_configure_and_req(rig: SpmiRig, apid: int, channel: int,
                           ratiometric: bool = False, settle_idx: int = 0,
                           decimation: int = 2, avg_samples: int = 0) -> None:
    buf = bytearray(rig.transfer(apid, 0x42, 6))
    cal_sel = 1 if ratiometric else 2
    buf[0] = (buf[0] & ~0x7c) | (cal_sel << 4) | (decimation << 2)
    buf[1] = (buf[1] & ~0x07) | avg_samples
    buf[2] = channel
    buf[3] = (buf[3] & ~0x0f) | settle_idx
    buf[4] |= 0x80
    buf[5] |= 0x80
    rig.write_bytes(0x42, bytes(buf), apid=apid)


def locate_adc5_section(blob: bytes) -> tuple[int, bytes]:
    marker = bytes([len(VMSTATE_NAME)]) + VMSTATE_NAME.encode("ascii")
    pos = 0
    while True:
        idx = blob.find(marker, pos)
        if idx < 0:
            raise AssertionError("qcom-spmi-adc5-reference section not found")
        if idx >= 5 and blob[idx - 5] == 0x04:
            hdr_end = idx + len(marker)
            instance_id, version_id = struct.unpack(">II", blob[hdr_end:hdr_end + 8])
            assert instance_id == 0 and version_id == VMSTATE_VERSION, (instance_id, version_id)
            payload_off = hdr_end + 8
            payload = blob[payload_off:payload_off + VMSTATE_PAYLOAD_BYTES]
            assert len(payload) == VMSTATE_PAYLOAD_BYTES
            prof, delay = struct.unpack(">IQ", payload[:12])
            assert prof == PROFILE_ID, hex(prof)
            assert delay == 100_000, delay
            return payload_off, payload
        pos = idx + 1


def run_incoming_rejection(qemu: str, machine: str, stream_path: Path,
                           directory: Path, cleanup: list[dict],
                           fixture: str, extra: list[str] | None = None) -> dict:
    directory.mkdir(parents=True, exist_ok=True)
    args = make_args(qemu, machine, extra=extra)
    target = None
    try:
        target = RouteRig(args, directory, incoming=True)
        target.monitor("migrate-incoming", {"uri": f"file:{stream_path}"})
        target.wait_for(lambda: target.process.poll() is not None,
                        f"destination rejects {fixture}", timeout=15)
        log = target.log_path.read_text(errors="replace")
        assert "load of migration failed" in log or "Invalid argument" in log, log
        proc = target.process
        target.close()
        record_reaped(cleanup, fixture, proc, expected_exit=1)
        target = None
        return {
            "fixture": fixture,
            "passed": True,
            "rejected": True,
            "exit_code": 1,
            "no_cont": True,
            "stderr": log.strip(),
        }
    finally:
        if target is not None:
            close_rig(cleanup, fixture, target, expected_exit=1)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    qemu = str(args.qemu.resolve())
    args.out.mkdir(parents=True, exist_ok=False)
    streams_dir = args.out / "streams"
    streams_dir.mkdir()
    sock_root = Path(tempfile.mkdtemp(prefix="tbadc5-", dir="/tmp"))

    started = time.monotonic()
    before_sha = sha256_file(qemu)
    cleanup: list[dict] = []
    checks: list[dict] = []
    admission_rejections: list[dict] = []
    negative_access_rejections: list[dict] = []
    migrations: list[dict] = []
    rejected_migrations: list[dict] = []
    corrupted_stream_rejections: list[dict] = []
    actual_stream_files: list[dict] = []

    def record_check(name: str, **details) -> None:
        checks.append({"name": name, "passed": True, "details": details})
        print(json.dumps({"name": name, "passed": True}), flush=True)

    stage = "init"
    rig = None
    src_rig = None
    dst_rig = None
    try:
        # 1. Default off & usb-reference=off preserve legacy APID visibility
        stage = "default-off-and-usb-off-preserve-legacy-apid-visibility"
        s1_dir = sock_root / "s1"
        s1_dir.mkdir()
        rig = SpmiRig(make_args(qemu, "tb371fc,ufs-enabled=off,spmi-profile=reference"), s1_dir)
        assert qom_get(rig, "/machine", "adc5-reference") is False
        assert qom_get(rig, "/machine/spmi", "adc5-reference") is False
        spmi_children = [x["name"] for x in rig.monitor("qom-list", {"path": "/machine/spmi"})]
        assert "adc5" not in spmi_children, spmi_children
        for apid in (ADC_B_APID, ADC_CAL_APID, ADC_A_APID, ADC_L_APID):
            assert rig.get(CORE + 0x900 + 4 * apid) == 0
            rig.transfer(apid, 0x04, 1, expected=FAILURE)
        close_rig(cleanup, "default-off", rig)
        rig = None
        record_check(stage, hidden_apids=[16, 17, 18, 19])

        # 2. Admission preconditions and runtime property immutability
        stage = "admission-preconditions-and-immutability"
        for name, cli, marker in (
            ("missing-spmi-profile",
             ["-M", "tb371fc,ufs-enabled=off,adc5-reference=on"],
             "adc5-reference requires spmi-profile=reference"),
            ("conflict-usb-adc-samples",
             ["-M", "tb371fc,ufs-enabled=off,spmi-profile=reference,usb-reference=on,adc5-reference=on",
              "-global", "qcom-pm8150-usb.adc-samples=2:6:24bf"],
             "adc5-reference=on conflicts with qcom-pm8150-usb adc-samples"),
            ("invalid-adc-delay-ns",
             ["-M", "tb371fc,ufs-enabled=off,spmi-profile=reference,adc5-reference=on",
              "-global", "qcom-spmi-adc5-reference.adc-delay-ns=0"],
             "requires adc-delay-ns 1..1000000000"),
        ):
            log_d = args.out / name
            log_d.mkdir()
            err_p = log_d / "qemu.stderr"
            out_p = log_d / "qemu.stdout"
            with out_p.open("wb") as of, err_p.open("wb") as ef:
                proc = subprocess.Popen(
                    [qemu, *cli, "-accel", "qtest", "-display", "none", "-nodefaults"],
                    stdout=of, stderr=ef,
                )
            record_reaped(cleanup, name, proc, expected_exit=1)
            err_txt = err_p.read_text(errors="replace")
            assert marker in err_txt, (name, err_txt)
            admission_rejections.append({
                "name": name, "passed": True, "exit_code": 1, "diagnostic": marker,
            })

        s2_dir = sock_root / "s2"
        s2_dir.mkdir()
        rig = SpmiRig(
            make_args(qemu, "tb371fc,ufs-enabled=off,spmi-profile=reference,adc5-reference=on"),
            s2_dir,
        )
        assert qom_get(rig, "/machine", "adc5-reference") is True
        assert qom_get(rig, "/machine/spmi", "adc5-reference") is True
        assert qom_get(rig, "/machine/spmi/adc5", "profile-id") == PROFILE_ID
        assert qom_get(rig, "/machine/spmi/adc5", "synthetic-reference-only") is True
        for path, prop, val in (
            ("/machine", "adc5-reference", False),
            ("/machine/spmi", "adc5-reference", False),
            ("/machine/spmi/adc5", "profile-id", 0),
            ("/machine/spmi/adc5", "synthetic-reference-only", False),
        ):
            rejected = False
            try:
                rig.monitor("qom-set", {"path": path, "property": prop, "value": val})
            except AssertionError as exc:
                assert "error" in str(exc), (path, prop, exc)
                rejected = True
            assert rejected, (path, prop, "unexpectedly writable")
        close_rig(cleanup, "immutability-on", rig)
        rig = None
        record_check(stage, admission_rejections=len(admission_rejections))

        # 3..6 & 9. Standalone adc5-reference=on protocol, scaling, snapshot/reset & negative checks
        stage = "standalone-apid-map-identity-and-reset-markers"
        s3_dir = sock_root / "s3"
        s3_dir.mkdir()
        rig = SpmiRig(
            make_args(qemu, "tb371fc,ufs-enabled=off,spmi-profile=reference,adc5-reference=on"),
            s3_dir,
        )
        expected_map = {
            ADC_B_APID: (0x231 << 8) | (1 << 24),
            ADC_CAL_APID: (0x237 << 8),
            ADC_A_APID: (0x031 << 8) | (1 << 24),
            ADC_L_APID: (0x431 << 8) | (1 << 24),
        }
        for apid, word in expected_map.items():
            assert rig.get(CORE + 0x900 + 4 * apid) == word
            assert rig.get(CNFG + 0x700 + 4 * apid) == 0
        for hidden in (*range(6, 16), 20):
            assert rig.get(CORE + 0x900 + 4 * hidden) == 0
        for apid in (ADC_B_APID, ADC_A_APID, ADC_L_APID):
            assert rig.transfer(apid, 0x00, 2) == bytes((0x03, 0x05))
            assert rig.transfer(apid, 0x04, 2) == bytes((0x08, 0x09))
            assert rb(rig, apid, 0x08) == 0x00
            assert rb(rig, apid, 0x09) == 0x00
            assert rb(rig, apid, 0x0f) == 0x00
            assert rb(rig, apid, 0x50, 2) == 0x8000
            assert rb(rig, apid, 0x52, 2) == 0x8000
        assert rig.transfer(ADC_CAL_APID, 0x00, 2) == bytes((0x00, 0x01))
        assert rig.transfer(ADC_CAL_APID, 0x04, 2) == bytes((0x08, 0x0a))
        assert rb(rig, ADC_CAL_APID, 0x44) == 0x00
        wb(rig, ADC_CAL_APID, 0x44, 0x80)
        assert rb(rig, ADC_CAL_APID, 0x44) == 0x80
        record_check(stage, dig_version="5.3", perph_type=0x08, perph_subtype=0x09)

        def verify_channel_table(apid: int, table: tuple) -> list[dict]:
            rows = []
            for ch, exp_code, kind, (p_num, p_den), exp_scaled, ratio, settle in table:
                adc5_configure_and_req(rig, apid, ch, ratiometric=ratio, settle_idx=settle)
                rig.step(90_000)
                assert rb(rig, apid, 0x08) == 0x02
                assert rb(rig, apid, 0x09) == 0x20
                assert rb(rig, apid, 0x47) == 0x80
                rig.step(7_000)
                assert rb(rig, apid, 0x08) == 0x01
                assert rb(rig, apid, 0x09) == 0x00
                assert rb(rig, apid, 0x47) == 0x00
                code = rb(rig, apid, 0x50, 2)
                assert code == exp_code, (apid, hex(ch), hex(code), hex(exp_code))
                assert code != 0x8000
                assert rb(rig, apid, 0x52, 2) == 0x8000
                if kind == "volt":
                    scaled = scale_volt_uv(code, p_num, p_den)
                elif kind == "die_temp":
                    scaled = scale_die_temp_mdegc(code)
                elif kind == "therm_100k":
                    scaled = scale_therm_100k_mdegc(code)
                elif kind == "chg_temp":
                    scaled = scale_chg5_temp_mdegc(code)
                else:
                    raise AssertionError(kind)
                assert scaled == exp_scaled, (apid, hex(ch), scaled, exp_scaled)
                rows.append({"channel": ch, "code": code, "scaled": scaled, "kind": kind})
            return rows

        stage = "pm8150-sid0-channels-and-linux612-scaling"
        sid0_rows = verify_channel_table(ADC_A_APID, PM8150_CHANNELS)
        assert qom_get(rig, "/machine/spmi/adc5", "pm8150-conversions") == len(PM8150_CHANNELS)
        record_check(stage, channel_count=len(sid0_rows))

        stage = "pm8150b-sid2-and-pm8150l-sid4-channels-and-scaling"
        sid2_rows = verify_channel_table(ADC_B_APID, PM8150B_CHANNELS)
        sid4_rows = verify_channel_table(ADC_L_APID, PM8150L_CHANNELS)
        adc5_configure_and_req(rig, ADC_A_APID, 0x4c, ratiometric=True, settle_idx=2)
        adc5_configure_and_req(rig, ADC_B_APID, 0x09)
        adc5_configure_and_req(rig, ADC_L_APID, 0x06)
        rig.step(100_000)
        assert [rb(rig, a, 0x50, 2) for a in (ADC_A_APID, ADC_B_APID, ADC_L_APID)] == [
            0x3872, 0x53b1, 0x24bf,
        ]
        record_check(stage, sid2_channels=len(sid2_rows), sid4_channels=len(sid4_rows))

        stage = "busy-channel-snapshot-disable-cancel-and-reset"
        adc5_configure_and_req(rig, ADC_A_APID, 0x85)
        wb(rig, ADC_A_APID, 0x44, 0x01)
        wb(rig, ADC_A_APID, 0x47, 0x80)
        rig.step(100_000)
        assert rb(rig, ADC_A_APID, 0x50, 2) == 0x3c35
        adc5_configure_and_req(rig, ADC_A_APID, 0x01)
        wb(rig, ADC_A_APID, 0x46, 0x00)
        rig.step(150_000)
        assert rb(rig, ADC_A_APID, 0x08) == 0x00
        assert rb(rig, ADC_A_APID, 0x47) == 0x00
        assert rb(rig, ADC_A_APID, 0x50, 2) == 0x8000
        adc5_configure_and_req(rig, ADC_B_APID, 0x06)
        rig.monitor("system_reset")
        rig.step(150_000)
        for apid in (ADC_B_APID, ADC_A_APID, ADC_L_APID):
            assert rb(rig, apid, 0x08) == 0x00
            assert rb(rig, apid, 0x46) == 0x00
            assert rb(rig, apid, 0x50, 2) == 0x8000
        assert qom_get(rig, "/machine/spmi/adc5", "pm8150-conversions") == 0
        record_check(stage, reset_data_check=0x8000)

        stage = "atomic-negative-register-span-and-unmapped-channel-rejections"
        rig.write_bytes(0x42, bytes((0x28, 0x82, 0x06, 0x02, 0x80)), apid=ADC_B_APID)
        rig.write_bytes(0x42, bytes((0x14, 0x01, 0x4c, 0x02, 0x80)), apid=ADC_A_APID)
        wb(rig, ADC_CAL_APID, 0x44, 0x80)

        def expect_read_fail(case_name: str, apid: int, off: int, ln: int = 1) -> None:
            rig.transfer(apid, off, ln, expected=FAILURE)
            negative_access_rejections.append(
                {"name": case_name, "op": "read", "apid": apid, "offset": off, "len": ln}
            )

        def expect_write_fail(case_name: str, apid: int, off: int, payload: bytes) -> None:
            before_b = rig.transfer(ADC_B_APID, 0x42, 6)
            before_a = rig.transfer(ADC_A_APID, 0x42, 6)
            before_cal = rb(rig, ADC_CAL_APID, 0x44)
            rig.write_bytes(off, payload, apid=apid, expected=FAILURE)
            assert rig.transfer(ADC_B_APID, 0x42, 6) == before_b, case_name
            assert rig.transfer(ADC_A_APID, 0x42, 6) == before_a, case_name
            assert rb(rig, ADC_CAL_APID, 0x44) == before_cal, case_name
            assert rb(rig, ADC_B_APID, 0x08) == 0x00, case_name
            assert rb(rig, ADC_A_APID, 0x08) == 0x00, case_name
            negative_access_rejections.append(
                {"name": case_name, "op": "write", "apid": apid, "offset": off, "hex": payload.hex()}
            )

        expect_read_fail("read-ana-rev-0x02", ADC_B_APID, 0x02, 1)
        expect_read_fail("read-ana-rev-0x03", ADC_A_APID, 0x03, 1)
        expect_read_fail("read-unmapped-0x06", ADC_L_APID, 0x06, 1)
        expect_read_fail("read-unmapped-0x17", ADC_B_APID, 0x17, 1)
        expect_read_fail("read-unmapped-0x40", ADC_B_APID, 0x40, 1)
        expect_read_fail("read-unmapped-0x48", ADC_B_APID, 0x48, 1)
        expect_read_fail("read-cross-rev-span", ADC_B_APID, 0x00, 3)
        expect_read_fail("read-cross-data-span", ADC_B_APID, 0x50, 5)

        expect_write_fail("write-readonly-rev1", ADC_B_APID, 0x00, b"\x00")
        expect_write_fail("write-readonly-status1", ADC_B_APID, 0x08, b"\x00")
        expect_write_fail("write-readonly-data0", ADC_B_APID, 0x50, b"\x00\x00")
        expect_write_fail("write-irq-reserved-bit", ADC_B_APID, 0x11, b"\x02")
        expect_write_fail("write-dig-param-rsvd-bit0", ADC_B_APID, 0x42, b"\x29")
        expect_write_fail("write-dig-param-cal-sel-3", ADC_B_APID, 0x42, b"\x30")
        expect_write_fail("write-dig-param-dec-sel-3", ADC_B_APID, 0x42, b"\x2c")
        expect_write_fail("write-fast-avg-samples-5", ADC_B_APID, 0x43, b"\x85")
        expect_write_fail("write-delay-ctl-rsvd", ADC_B_APID, 0x45, b"\x10")
        expect_write_fail("write-en-ctl1-rsvd", ADC_B_APID, 0x46, b"\x01")
        expect_write_fail("write-conv-req-rsvd", ADC_B_APID, 0x47, b"\x01")
        expect_write_fail("write-cal-rsvd-bits", ADC_CAL_APID, 0x44, b"\x01")
        expect_write_fail("write-cross-boundary-0x46-0x48", ADC_B_APID, 0x46, b"\x80\x80\x00")
        expect_write_fail("write-unmapped-ch-0xff", ADC_B_APID, 0x44, b"\xff")
        expect_write_fail("write-bulk-unmapped-vcoin-on-sid2", ADC_B_APID, 0x42, bytes((0x28, 0x00, 0x85, 0x00, 0x80, 0x80)))
        expect_write_fail("write-bulk-unmapped-chg-temp-on-sid0", ADC_A_APID, 0x42, bytes((0x28, 0x00, 0x09, 0x00, 0x80, 0x80)))
        assert len(negative_access_rejections) == 24
        close_rig(cleanup, "standalone-adc5", rig)
        rig = None
        record_check(stage, rejection_count=len(negative_access_rejections))

        # 7. Un-intercepted EOC -> SPMI -> PDC pin 1 -> GICv3 SPI 481 chain
        stage = "unintercepted-eoc-spmi-pdc-gic-spi481-chain"
        s7_dir = sock_root / "s7"
        s7_dir.mkdir()
        rig = RouteRig(
            make_args(qemu, "tb371fc,ufs-enabled=off,spmi-profile=reference,adc5-reference=on"),
            s7_dir,
        )
        assert rig.suppressed_interceptions == 1
        rig.prepare_parent()
        for apid in (ADC_B_APID, ADC_A_APID, ADC_L_APID):
            rig.configure_irq(mask=1, apid=apid)
            adc5_configure_and_req(rig, apid, 0x06)
            rig.step(99_999)
            assert not rig.pending()
            rig.step(1)
            assert rig.pending()
            assert rig.get(INTR + 4 * (apid // 32)) & (1 << (apid % 32))
            assert rb(rig, apid, 0x50, 2) == 0x24bf
            rig.ack(mask=1, apid=apid)
            assert not rig.pending()
        wb(rig, ADC_A_APID, 0x11, 0)
        wb(rig, ADC_A_APID, 0x12, 1)
        assert rig.pending()
        rig.ack(mask=1, apid=ADC_A_APID)
        assert rig.pending()
        wb(rig, ADC_A_APID, 0x46, 0x00)
        rig.ack(mask=1, apid=ADC_A_APID)
        assert not rig.pending()
        close_rig(cleanup, "route-adc5", rig)
        rig = None
        record_check(stage, pdc_input=1, gic_spi=SPI, gic_intid=INTID)

        # 8. Coexistence with usb-reference=on and pmic-io-reference=on
        stage = "coexistence-with-usb-reference-and-pmic-io-reference"
        s8_dir = sock_root / "s8"
        s8_dir.mkdir()
        rig = SpmiRig(
            make_args(
                qemu,
                "tb371fc,ufs-enabled=off,gcc-boot-configured=off,"
                "spmi-profile=reference,usb-reference=on,pmic-io-reference=on,adc5-reference=on",
            ),
            s8_dir,
        )
        assert rig.get(CORE + 0x900 + 4 * 6) == (0x060 << 8)
        assert rig.get(CORE + 0x900 + 4 * 61) == (0x024 << 8) | (1 << 24)
        assert rb(rig, 61, 0x04) == 0x09
        for apid in (ADC_B_APID, ADC_A_APID, ADC_L_APID):
            adc5_configure_and_req(rig, apid, 0x06)
        rig.step(100_000)
        assert [rb(rig, a, 0x50, 2) for a in (ADC_B_APID, ADC_A_APID, ADC_L_APID)] == [
            0x24bf, 0x24bf, 0x24bf,
        ]
        close_rig(cleanup, "coexistence-usb-io-adc5", rig)
        rig = None
        record_check(stage, die_temp_codes=[0x24bf, 0x24bf, 0x24bf])

        # 10. VMState positive migrations (adc5-off baseline + adc5-on in-flight & latched EOC)
        stage = "vmstate-positive-inflight-and-completed-migration"
        off_stream = streams_dir / "adc5-off.mig"
        m_off_s = sock_root / "m_off_s"
        m_off_d = sock_root / "m_off_d"
        m_off_s.mkdir()
        m_off_d.mkdir()
        off_machine = "tb371fc,ufs-enabled=off,spmi-profile=reference"
        src_rig = SpmiRig(make_args(qemu, off_machine), m_off_s)
        dst_rig = SpmiRig(make_args(qemu, off_machine), m_off_d, incoming=True)
        src_rig.put(RAM_WITNESS_ADDR, RAM_WITNESS_VAL, 8)
        src_rig.monitor("stop")
        src_rig.monitor("migrate", {"uri": f"file:{off_stream}"})
        sm_off = wait_migration(src_rig)
        assert sm_off["status"] == "completed"
        close_rig(cleanup, "mig-off-src", src_rig)
        src_rig = None
        off_bytes = off_stream.read_bytes()
        assert VMSTATE_NAME.encode("ascii") not in off_bytes
        off_sha = sha256_file(off_stream)
        actual_stream_files.append({"file": "streams/adc5-off.mig", "bytes": len(off_bytes), "sha256": off_sha})
        dst_rig.monitor("migrate-incoming", {"uri": f"file:{off_stream}"})
        tm_off = wait_migration(dst_rig)
        assert tm_off["status"] == "completed"
        assert dst_rig.get(RAM_WITNESS_ADDR, 8) == RAM_WITNESS_VAL
        assert qom_get(dst_rig, "/machine", "adc5-reference") is False
        close_rig(cleanup, "mig-off-dst", dst_rig)
        dst_rig = None
        migrations.append({"name": "adc5-off-baseline", "passed": True, "stream_sha256": off_sha})

        on_stream = streams_dir / "adc5-on.mig"
        m_on_s = sock_root / "m_on_s"
        m_on_d = sock_root / "m_on_d"
        m_on_s.mkdir()
        m_on_d.mkdir()
        on_machine = "tb371fc,ufs-enabled=off,spmi-profile=reference,adc5-reference=on"
        src_rig = RouteRig(make_args(qemu, on_machine), m_on_s)
        dst_rig = RouteRig(make_args(qemu, on_machine), m_on_d, incoming=True)
        src_rig.prepare_parent()
        src_rig.configure_irq(mask=1, apid=ADC_A_APID)
        adc5_configure_and_req(src_rig, ADC_A_APID, 0x06)
        adc5_configure_and_req(src_rig, ADC_L_APID, 0x4e, ratiometric=True, settle_idx=2)
        wb(src_rig, ADC_CAL_APID, 0x44, 0x80)
        now = src_rig.step(100_000)
        assert src_rig.pending()
        assert rb(src_rig, ADC_A_APID, 0x50, 2) == 0x24bf
        assert rb(src_rig, ADC_L_APID, 0x50, 2) == 0x3872
        # Start an in-flight conversion on PM8150B chg_temp (0x09) and advance 30 us
        adc5_configure_and_req(src_rig, ADC_B_APID, 0x09)
        src_rig.step(30_000)
        assert rb(src_rig, ADC_B_APID, 0x08) == 0x02  # +1,000 ns -> 69,000 ns left
        src_now = src_rig.step(1_000)  # +1,000 ns -> 68,000 ns left
        src_rig.put(RAM_WITNESS_ADDR, RAM_WITNESS_VAL, 8)
        src_rig.monitor("stop")
        src_rig.monitor("migrate", {"uri": f"file:{on_stream}"})
        sm_on = wait_migration(src_rig)
        assert sm_on["status"] == "completed"
        close_rig(cleanup, "mig-on-src", src_rig)
        src_rig = None

        on_bytes = on_stream.read_bytes()
        payload_off, payload = locate_adc5_section(on_bytes)
        on_sha = sha256_file(on_stream)
        actual_stream_files.append({"file": "streams/adc5-on.mig", "bytes": len(on_bytes), "sha256": on_sha})

        dst_rig.step(src_now)
        dst_rig.monitor("migrate-incoming", {"uri": f"file:{on_stream}"})
        tm_on = wait_migration(dst_rig)
        assert tm_on["status"] == "completed"
        assert not dst_rig.monitor("query-status")["running"]
        # Pure QOM + zero-time MMIO observation before cont
        assert qom_get(dst_rig, "/machine/spmi/adc5", "profile-id") == PROFILE_ID
        assert qom_get(dst_rig, "/machine/spmi/adc5", "pm8150-conversions") == 1
        assert qom_get(dst_rig, "/machine/spmi/adc5", "pm8150b-conversions") == 0
        assert qom_get(dst_rig, "/machine/spmi/adc5", "pm8150l-conversions") == 1
        assert dst_rig.get(RAM_WITNESS_ADDR, 8) == RAM_WITNESS_VAL
        assert dst_rig.pending()

        dst_rig.monitor("cont")
        assert rb(dst_rig, ADC_CAL_APID, 0x44) == 0x80
        assert rb(dst_rig, ADC_A_APID, 0x50, 2) == 0x24bf
        assert rb(dst_rig, ADC_L_APID, 0x50, 2) == 0x3872
        assert rb(dst_rig, ADC_B_APID, 0x08) == 0x02  # 4 rb() = +4,000 ns -> 64,000 ns left
        dst_rig.step(63_000)
        assert rb(dst_rig, ADC_B_APID, 0x08) == 0x01  # +1,000 ns = 64,000 ns -> exact EOC!
        assert rb(dst_rig, ADC_B_APID, 0x08) == 0x01
        assert rb(dst_rig, ADC_B_APID, 0x50, 2) == 0x53b1
        assert qom_get(dst_rig, "/machine/spmi/adc5", "pm8150b-conversions") == 1
        dst_rig.ack(mask=1, apid=ADC_A_APID)
        assert not dst_rig.pending()
        close_rig(cleanup, "mig-on-dst", dst_rig)
        dst_rig = None
        migrations.append({
            "name": "adc5-inflight-and-latched-eoc",
            "passed": True,
            "payload_offset": payload_off,
            "payload_bytes": len(payload),
            "stream_sha256": on_sha,
        })
        record_check(stage, payload_bytes=VMSTATE_PAYLOAD_BYTES, migrations=len(migrations))

        # 11. Bidirectional profile mismatch rejections (4 cases)
        stage = "vmstate-bidirectional-profile-mismatch-rejections"
        for mname, dst_mach, stream_p, extra in (
            ("mismatch-on-to-off", off_machine, on_stream, None),
            ("mismatch-off-to-on", on_machine, off_stream, None),
            ("mismatch-adc-delay", on_machine, on_stream,
             ["-global", "qcom-spmi-adc5-reference.adc-delay-ns=200000"]),
            ("mismatch-on-to-spmi-off", "tb371fc,ufs-enabled=off,spmi-profile=off",
             on_stream, None),
        ):
            rdir = sock_root / mname
            rejected_migrations.append(
                run_incoming_rejection(qemu, dst_mach, stream_p, rdir, cleanup, mname, extra=extra)
            )
        assert len(rejected_migrations) == 4
        record_check(stage, rejected_migrations=len(rejected_migrations))

        # 12. Corrupted single-bit stream rejections (6 cases)
        stage = "vmstate-corrupted-stream-rejections"
        # Payload offsets inside vmstate_spmi_adc5 (1110 bytes):
        # 0..3 profile_id, 4..11 adc_delay_ns, 12..35 irq[4], 36..1059 regs[4][256],
        # 1060..1083 adc_deadline[3], 1084..1086 adc_channel[3], 1087..1089 adc_pending[3]
        mutations = (
            ("corrupt-profile-id", 3, 0x01),
            ("corrupt-adc-delay-ns", 11, 0x01),
            ("corrupt-cal-irq-raw", 12 + 6, 0x01),
            ("corrupt-pm8150b-dig-param-rsvd", 36 + 0x42, 0x01),
            ("corrupt-pm8150b-ibat-check", 36 + 0x52, 0x01),
            ("corrupt-pm8150-pending-flag", 1087 + 1, 0x02),
        )
        for cname, rel_off, bit in mutations:
            mutated = bytearray(on_bytes)
            abs_off = payload_off + rel_off
            mutated[abs_off] ^= bit
            assert bin(on_bytes[abs_off] ^ mutated[abs_off]).count("1") == 1
            c_path = streams_dir / f"{cname}.mig"
            c_path.write_bytes(mutated)
            c_sha = sha256_file(c_path)
            actual_stream_files.append({"file": f"streams/{cname}.mig", "bytes": len(mutated), "sha256": c_sha})
            rdir = sock_root / cname
            res = run_incoming_rejection(qemu, on_machine, c_path, rdir, cleanup, cname)
            res.update(
                field_offset=abs_off,
                changed_bits=1,
                source_unchanged=(sha256_file(on_stream) == on_sha),
                mutated_sha256=c_sha,
            )
            assert res["source_unchanged"]
            corrupted_stream_rejections.append(res)
        assert len(corrupted_stream_rejections) == 6
        record_check(stage, corrupted_stream_rejections=len(corrupted_stream_rejections))

    except Exception:
        checks.append({"name": stage, "passed": False, "error": traceback.format_exc()})
    finally:
        for leftover_name, leftover in (("active-rig", rig), ("src-rig", src_rig), ("dst-rig", dst_rig)):
            if leftover is not None:
                try:
                    close_rig(cleanup, leftover_name, leftover)
                except Exception:
                    pass

    after_sha = sha256_file(qemu)
    passed = (
        len(checks) == EXPECTED_CHECKS
        and all(c["passed"] for c in checks)
        and before_sha == after_sha
        and len(migrations) == 2
        and len(rejected_migrations) == 4
        and len(corrupted_stream_rejections) == 6
        and len(actual_stream_files) == 8
        and len(admission_rejections) == 3
        and len(negative_access_rejections) == 24
        and len(cleanup) == 22
    )
    report = {
        "schema": SCHEMA,
        "passed": passed,
        "all_passed": passed,
        "expected_checks": EXPECTED_CHECKS,
        "check_count": len(checks),
        "profile_id": PROFILE_ID,
        "vmstate_name": VMSTATE_NAME,
        "vmstate_version": VMSTATE_VERSION,
        "vmstate_payload_bytes": VMSTATE_PAYLOAD_BYTES,
        "adc_delay_ns_default": 100_000,
        "synthetic_reference_only": True,
        "physical_pmic_analog_measured": False,
        "native_register_capture_claimed": False,
        "output_interception_installed_on_route_checks": False,
        "binary_unchanged": before_sha == after_sha,
        "qemu_sha256_before": before_sha,
        "qemu_sha256_after": after_sha,
        "elapsed_seconds": round(time.monotonic() - started, 6),
        "completed_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "checks": checks,
        "admission_rejections": admission_rejections,
        "negative_access_rejections": negative_access_rejections,
        "migrations": migrations,
        "rejected_migrations": rejected_migrations,
        "corrupted_stream_rejections": corrupted_stream_rejections,
        "actual_stream_files": actual_stream_files,
        "process_cleanup": cleanup,
    }
    out_json = args.out / "result.json"
    out_json.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(json.dumps({
        "passed": passed,
        "check_count": len(checks),
        "expected_checks": EXPECTED_CHECKS,
        "process_count": len(cleanup),
        "result": str(out_json),
    }), flush=True)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
