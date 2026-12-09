#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Compare qemu-aarch64's EL0 view with the recorded TB371FC observation.

Builds tb371fc/tests/linux-user-el0/probe.c, the same source that ran on the
tablet, and runs it under the given qemu-aarch64 (linux-user). The tablet
side is the read-only receipt in
tb371fc/docs/evidence/linux-user-el0-20261203/result.json; nothing here
contacts a device.

Every field the probe prints must equal the tablet's, apart from the
differences listed in KNOWN. A listed difference that stops differing also
fails, so that the list and docs/cpu.md stay true.
"""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "tb371fc/tests/linux-user-el0/probe.c"
RECEIPT = ROOT / "tb371fc/docs/evidence/linux-user-el0-20261203/result.json"
TABLET_HZ = 19_200_000
TABLET = "cntfrq=19200000,cntfrq-exact=on"
IDENTITY = ("hwcap", "hwcap2", "midr", "mpidr", "revidr", "isar0", "isar1",
            "pfr0", "pfr1", "mmfr0", "mmfr1", "mmfr2", "dfr0", "ctr",
            "dczid", "cntfrq")
# field -> why QEMU differs from the tablet. Each is a fact about the
# tablet's kernel or its Qualcomm small core, not about the modelled ISA.
KNOWN = {
    "cortex-a55": {
        "midr": "the small cores are Qualcomm Kryo (0x51df805e); QEMU models them as Cortex-A55",
        "hwcap": "the tablet's kernel enables the timer event stream (HWCAP_EVTSTRM); linux-user never advertises it",
    },
    "kryo585-silver": {
        "hwcap": "the tablet's kernel enables the timer event stream (HWCAP_EVTSTRM); linux-user never advertises it",
    },
    "cortex-a77": {
        "ctr": "the tablet's kernel gives EL0 the system-wide CTR_EL0, whose L1Ip is the Kryo cores' VIPT; the A77 alone is PIPT",
        "hwcap": "the tablet's kernel enables the timer event stream (HWCAP_EVTSTRM); linux-user never advertises it",
    },
}
TABLET_CPU = {"cortex-a55": "cpu0", "kryo585-silver": "cpu0", "cortex-a77": "cpu4"}
# QEMU's own defaults with no cntfrq property: kept as upstream has them.
DEFAULT_HZ = {"cortex-a55": 62_500_000, "kryo585-silver": 62_500_000,
              "cortex-a77": 1_000_000_000}
# The legacy integer-period counter runs 1e9/52 Hz for 19.2 MHz: +1602.6 ppm.
LEGACY_PPM = (1e9 / 52 / TABLET_HZ - 1) * 1e6
SLACK_PPM = 50


def rate(sample):
    """Return (ticks per second, worst-case error bound in ppm)."""
    ticks = int(sample["rate_ticks"], 16)
    twice_ns = int(sample["rate_2ns"], 16)
    return ticks * 2e9 / twice_ns, int(sample["bracket_ns"], 16) / twice_ns * 1e6


def run(qemu, probe, cpu):
    result = subprocess.run([str(qemu), "-cpu", cpu, str(probe)],
                            capture_output=True, text=True, timeout=60)
    if result.returncode != 0:
        raise RuntimeError(f"{cpu}: exit {result.returncode}: {result.stderr}")
    return json.loads(result.stdout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", required=True, type=Path,
                        help="qemu-aarch64 built from this tree")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--cc", default="aarch64-linux-gnu-gcc")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    if (args.output / "result.json").exists():
        parser.error("output already contains result.json; use a fresh directory")
    receipt = json.loads(RECEIPT.read_text())
    source_sha = hashlib.sha256(SOURCE.read_bytes()).hexdigest()
    if source_sha != receipt["probe_source_sha256"]:
        sys.exit("probe.c differs from the source that ran on the tablet; "
                 "record a new tablet observation before changing it")
    cc = shutil.which(args.cc)
    if not cc:
        parser.error(f"{args.cc} not found")
    probe = args.output / "probe"
    subprocess.run([cc, "-Os", "-ffreestanding", "-fno-builtin",
                    "-fno-stack-protector", "-mgeneral-regs-only", "-nostdlib",
                    "-static", "-Wl,-e,_start", "-Wl,--build-id=none", "-Wall",
                    "-Wextra", "-Werror", "-o", str(probe), str(SOURCE)],
                   check=True)
    tablet = {cpu: json.loads(line) for cpu, line in receipt["stdout"].items()}
    checks, failures = [], []

    def check(name, ok, detail):
        checks.append(dict(name=name, passed=bool(ok), detail=detail))
        if not ok:
            failures.append(f"{name}: {detail}")

    for model, known in KNOWN.items():
        reference = tablet[TABLET_CPU[model]]
        got = run(args.qemu, probe, f"{model},{TABLET}")
        differing = {f for f in IDENTITY if got[f] != reference[f]}
        check(f"{model} EL0 identity", differing == set(known),
              dict(differing=sorted(differing), known=sorted(known),
                   qemu={f: got[f] for f in sorted(differing | set(known))},
                   tablet={f: reference[f] for f in sorted(differing | set(known))}))
        hz, bound = rate(got)
        ppm = (hz / TABLET_HZ - 1) * 1e6
        check(f"{model} exact 19.2 MHz counter", abs(ppm) <= bound + SLACK_PPM,
              dict(ticks_per_second=round(hz, 1), ppm=round(ppm, 2),
                   bound_ppm=round(bound + SLACK_PPM, 2)))
        legacy = run(args.qemu, probe, f"{model},cntfrq={TABLET_HZ}")
        hz, bound = rate(legacy)
        ppm = (hz / TABLET_HZ - 1) * 1e6
        check(f"{model} legacy integer-period counter",
              int(legacy["cntfrq"], 16) == TABLET_HZ and
              abs(ppm - LEGACY_PPM) <= bound + SLACK_PPM,
              dict(ppm=round(ppm, 2), expected_ppm=round(LEGACY_PPM, 2),
                   bound_ppm=round(bound + SLACK_PPM, 2)))
        default = run(args.qemu, probe, model)
        check(f"{model} default frequency unchanged",
              int(default["cntfrq"], 16) == DEFAULT_HZ[model],
              dict(cntfrq=int(default["cntfrq"], 16), expected=DEFAULT_HZ[model]))

    result = dict(schema="tb371fc-linux-user-el0-comparison-v1",
                  passed=not failures, checks=checks, known_differences=KNOWN,
                  probe_source_sha256=source_sha,
                  probe_binary_sha256=hashlib.sha256(probe.read_bytes()).hexdigest(),
                  tablet_receipt_sha256=hashlib.sha256(RECEIPT.read_bytes()).hexdigest())
    (args.output / "result.json").write_text(json.dumps(result, indent=1) + "\n")
    for item in checks:
        print(("PASS " if item["passed"] else "FAIL ") + item["name"])
    if failures:
        sys.exit("\n".join(failures))
    print(f"Verified {len(checks)} checks against the TB371FC EL0 receipt")


if __name__ == "__main__":
    main()
