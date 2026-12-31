#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Broadcast TLB maintenance on four CPUs of the virt machine.

A small EL1 program moves pages while three other CPUs read and write them,
and fails if one of them uses an old translation after the DSB.
"""

import argparse
from pathlib import Path
import subprocess

SOURCES = Path(__file__).resolve().parent / "tlb-broadcast"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--cc", default="aarch64-linux-gnu-gcc")
    parser.add_argument("--timeout", type=int, default=300)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    elf = args.out / "tlb-broadcast.elf"
    subprocess.run([
        args.cc, "-O2", "-Wall", "-Wextra", "-Werror", "-ffreestanding",
        "-fno-pic", "-fno-pie", "-no-pie", "-nostdlib", "-static",
        "-mgeneral-regs-only", "-mno-outline-atomics",
        "-Wl,--build-id=none,-z,noexecstack,--no-warn-rwx-segments",
        "-T", str(SOURCES / "link.ld"), str(SOURCES / "start.S"),
        str(SOURCES / "probe.c"), "-o", str(elf)], check=True)
    run = subprocess.run([
        str(args.qemu), "-M", "virt", "-cpu", "cortex-a77",
        "-accel", "tcg,thread=multi", "-smp", "4", "-m", "256",
        "-nic", "none", "-display", "none", "-monitor", "none", "-serial", "stdio",
        "-kernel", str(elf)], stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        timeout=args.timeout)
    (args.out / "output.txt").write_text(run.stdout)
    print(run.stdout, end="")
    if run.returncode or run.stdout.split() != ["PASS"]:
        raise SystemExit("broadcast TLB maintenance failed")


if __name__ == "__main__":
    main()
