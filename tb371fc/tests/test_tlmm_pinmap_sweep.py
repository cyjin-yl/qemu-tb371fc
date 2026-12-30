#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Sweep every TLMM GPIO register block, wire group and unmapped page.

The offsets come from the generated map header, so this checks the compiled
model against the same source-derived map the generator pins. It reads and
writes real MMIO through QEMU QTest; no guest CPU, tablet or firmware runs.

QTest does not report MemTxResult, so an unmapped read is verified through the
model's own LOG_UNIMP line for that exact offset, not through a data value.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import traceback
from datetime import datetime, timezone

from test_geni_uart import Rig, connect_unix

if not __debug__:
    raise SystemExit("Acceptance checks require assertions; do not use -O.")

BASE = 0x0F000000
GUARD = Path(__file__).resolve().parents[1] / "scripts/model_only.py"
WINDOW = 0x01000000
PAGE = 0x1000
PINS = 180
UFS_CTL, UFS_IO, SDC2_CTL = 0x5B8000, 0x5B8004, 0x9B7000
UNIMPLEMENTED = re.compile(r"unimplemented read offset 0x([0-9a-f]+)")


class SweepRig(Rig):
    """Reuse only the QMP/QTest protocols on a guarded, paused TCG board."""

    def __init__(self, args, directory, sockets, group):
        self.irq, self.events, self.connections = {}, [], []
        command = [sys.executable, "-B", str(GUARD), args.qemu,
                   "-machine", args.machine, "-accel", "tcg", "-S",
                   "-m", "128M", "-smp", "8", "-display", "none",
                   "-serial", "none", "-monitor", "none",
                   "-global", "qcom-adreno-a650.sp-backend=cpu",
                   "-qtest", f"unix:{sockets}/qtest,server=on,wait=off",
                   "-qtest-log", "/dev/null",
                   "-qmp", f"unix:{sockets}/qmp,server=on,wait=off",
                   "-d", "unimp,guest_errors"]
        self.log = (directory / "qemu.stderr").open("wb")
        try:
            self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                            stdout=subprocess.DEVNULL, stderr=self.log)
            for channel in ("qtest", "qmp"):
                self.connections.append(connect_unix(sockets / channel, self.process))
            self.qfile, self.qmpfile = (s.makefile("rwb", buffering=0)
                                       for s in self.connections)
            assert "QMP" in json.loads(self.qmpfile.readline())
            self.monitor("qmp_capabilities")
            assert not self.monitor("query-status")["running"]
            self.command(f"irq_intercept_out /machine/tlmm {group}")
        except BaseException:
            self.close()
            raise

    def read_at(self, addr):
        return int(self.command(f"readl {addr:#x}")[0], 0)

    def write_at(self, addr, value):
        self.command(f"writel {addr:#x} {value:#x}")

    def finish(self):
        try:
            self.monitor("quit")
            assert self.process.wait(timeout=10) == 0, "QEMU did not exit cleanly"
        finally:
            self.close()


def hash_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def utc():
    return datetime.now(timezone.utc).isoformat()


def load_offsets(header):
    offsets = [int(v, 16) for v in
               re.findall(r"0x([0-9a-f]{6}),", Path(header).read_text())]
    assert len(offsets) == PINS, len(offsets)
    assert len(set(offsets)) == PINS, "duplicate pin offsets"
    assert all(0 <= o < WINDOW and o % PAGE == 0 for o in offsets)
    return offsets


def register_sweep(r, offsets, checks):
    for pin, offset in enumerate(offsets):
        addr = BASE + offset
        # 0x3C3 is every pull and drive bit with GPIO mode and output enable.
        for reg, value in ((0, 0x3C3), (4, 2), (8, 0xFF), (12, 0)):
            r.write_at(addr + reg, value)
        assert r.read_at(addr) == 0x3C3, pin
        assert r.read_at(addr + 4) == 3, pin
        assert r.read_at(addr + 8) == 0xFF, pin
        assert r.read_at(addr + 12) == 0, pin
    checks.append({"name": "all-180-register-blocks-accept-and-read-back",
                   "passed": True, "observed": {"pins": len(offsets)}})

    controls = {pin: (pin * 173) & 0x3FF for pin in range(PINS)}
    configs = {pin: (pin * 67) & 0xFF for pin in range(PINS)}
    for pin, offset in enumerate(offsets):
        r.write_at(BASE + offset, controls[pin])
        r.write_at(BASE + offset + 8, configs[pin])
        r.write_at(BASE + offset + 4, 2 if pin & 1 else 0)
    for pin, offset in enumerate(offsets):
        assert r.read_at(BASE + offset) == controls[pin], pin
        assert r.read_at(BASE + offset + 8) == configs[pin], pin
        latch = pin & 1
        driven = bool(controls[pin] & 0x200) and not controls[pin] & 0x3C
        assert r.read_at(BASE + offset + 4) == (latch << 1) | (latch if driven
                                                              else 0), pin
    checks.append({"name": "unique-patterns-do-not-alias-between-pins",
                   "passed": True,
                   "observed": {"pins": len(offsets)}})

    r.write_at(BASE + UFS_CTL, 0xFFF)
    assert r.read_at(BASE + UFS_CTL) == 0x1F
    r.write_at(BASE + UFS_IO, 1)
    assert r.read_at(BASE + UFS_IO) == 1
    r.write_at(BASE + UFS_IO, 0)
    assert r.read_at(BASE + UFS_IO) == 0
    r.write_at(BASE + SDC2_CTL, 0xFFFF)
    assert r.read_at(BASE + SDC2_CTL) == 0xDFFF
    r.write_at(BASE + SDC2_CTL, 0)
    assert r.read_at(BASE + SDC2_CTL) == 0
    checks.append({"name": "dedicated-pads-keep-their-masks", "passed": True})

    pin_pages = set(offsets)
    probes = [page * PAGE for page in range(WINDOW // PAGE)
              if page * PAGE not in pin_pages]
    probes += [UFS_CTL + 8, UFS_CTL + 12, SDC2_CTL + 4, SDC2_CTL + 8,
               SDC2_CTL + 12]
    for offset in probes:
        r.read_at(BASE + offset)
    checks.append({"name": "every-unmapped-page-was-probed", "passed": True,
                   "observed": {"probes": len(probes)}})
    return probes


def wire_sweep(r, offsets, group, checks):
    def only(pin):
        levels = r.irq
        assert levels.get(pin, False), (group, pin, "not raised")
        assert sum(1 for v in levels.values() if v) == 1, (group, pin, levels)

    def none(pin):
        assert not any(r.irq.values()), (group, pin, r.irq)

    for pin, offset in enumerate(offsets):
        if group == "gpio-out":
            r.write_at(BASE + offset + 4, 2)
            only(pin)
            r.write_at(BASE + offset + 4, 0)
            none(pin)
        else:
            r.write_at(BASE + offset, 0x200)
            only(pin)
            r.write_at(BASE + offset, 0x204)
            none(pin)
            r.write_at(BASE + offset, 0x1FF)
            none(pin)
            r.write_at(BASE + offset, 0)
            none(pin)
    checks.append({"name": f"{group}-wires-follow-each-pin-alone",
                   "passed": True, "observed": {"pins": len(offsets)}})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--machine", default="tb371fc,ufs-enabled=off")
    args = parser.parse_args()
    args.qemu = str(args.qemu.resolve())
    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=True)
    if (args.out / "result.json").exists():
        parser.error("Use a fresh output directory to preserve evidence.")
    here = Path(__file__).resolve().parent
    header = here.parents[1] / "hw/gpio/qcom-tb371fc-tlmm-map.h"
    checks = []
    report = {
        "schema_version": 1, "kind": "tb371fc-tlmm-pinmap-sweep",
        "started_utc": utc(), "all_passed": False, "checks": checks,
        "machine": args.machine, "ram_per_process": "128 MiB",
        "sha256": {
            "qemu": hash_file(args.qemu), "test": hash_file(__file__),
            "map_header": hash_file(header),
            "transport": hash_file(here / "test_geni_uart.py"),
            "launcher": hash_file(GUARD),
        },
        "scope": "QTest MMIO and output-wire sweep of all 180 mapped pins, "
                 "the dedicated pads and every unmapped page of the window.",
        "limits": [
            "Source-derived map and virtual reset state, not silicon reads.",
            "QTest cannot report MemTxResult; unmapped reads are confirmed "
            "only through the model's LOG_UNIMP lines.",
            "No guest CPU, tablet, firmware, PDC wakeup or alternate-function "
            "peripheral is exercised.",
        ],
    }
    start = time.monotonic()
    try:
        offsets = load_offsets(header)
        report["map_offsets"] = [hex(o) for o in offsets]
        for group in ("sysbus-irq", "gpio-out", "gpio-oe"):
            directory = args.out / group
            directory.mkdir()
            with tempfile.TemporaryDirectory(prefix="tlmm-") as sockets:
                rig = SweepRig(args, directory, Path(sockets), group)
                try:
                    if group == "sysbus-irq":
                        report["qemu_version"] = rig.monitor("query-version")
                        probes = register_sweep(rig, offsets, checks)
                    else:
                        wire_sweep(rig, offsets, group, checks)
                finally:
                    rig.finish()
            if group == "sysbus-irq":
                text = (directory / "qemu.stderr").read_text(errors="replace")
                logged = sorted(int(m, 16) for m in UNIMPLEMENTED.findall(text))
                expected = sorted(set(probes) - {UFS_CTL, SDC2_CTL})
                assert logged == expected, {
                    "expected": len(expected), "logged": len(logged)}
                checks.append({
                    "name": "unmapped-reads-logged-once-per-offset",
                    "passed": True,
                    "observed": {"probes": len(probes),
                                 "log_lines": len(logged)}})
        report["all_passed"] = True
    except Exception:
        report["error"] = traceback.format_exc()
    report["elapsed_seconds"] = round(time.monotonic() - start, 6)
    report["completed_utc"] = utc()
    if not report["all_passed"]:
        report["stderr_tails"] = {
            str(p.relative_to(args.out)): p.read_text(errors="replace")[-4096:]
            for p in args.out.rglob("qemu.stderr")
        }
    (args.out / "result.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(json.dumps({"all_passed": report["all_passed"], "checks": len(checks),
                      "result": str(args.out / "result.json")}))
    return 0 if report["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
