#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Boot twice under TCG across a KPSS bite with PCIe PIPE and USB active."""
import argparse
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
from boot_qmp import QMP, connect, has_guest_shutdown
from model_only import validate_command

if not __debug__:
    raise SystemExit("Assertions must remain enabled")


def run(qemu, out):
    phy = json.loads((HERE.parent / "data/pcie-sm8250-phy.json").read_text())
    assert not any(item["delay_us"] for item in phy["sequence"])
    (out / "pcie-phy.inc").write_text("".join(
        "    { %(offset)d, %(value)d },\n" % item for item in phy["sequence"]))
    elf = out / "probe.elf"
    subprocess.run([
        "aarch64-linux-gnu-gcc", "-O2", "-mgeneral-regs-only", "-ffreestanding",
        "-fno-stack-protector", "-no-pie", "-nostdlib", "-static", "-I", str(out),
        "-Wl,--build-id=none,-Ttext=0x80080000",
        str(HERE / "fixtures/pcie-usb-watchdog.c"), "-o", str(elf)], check=True)

    path = out / "qmp"
    command = [str(qemu), "-M", "tb371fc,ufs-enabled=off,gcc-boot-configured=off,"
               "pcie-reference=on,spmi-profile=reference,usb-reference=on",
               "-accel", "tcg", "-m", "128M", "-display", "none", "-serial", "none",
               "-S", "-no-shutdown", "-qmp", f"unix:{path},server=on,wait=off",
               "-kernel", str(elf)]
    validate_command(command)
    with subprocess.Popen(command) as process:
        try:
            deadline = time.monotonic() + 20
            with connect(path, process, deadline) as sock:
                qmp = QMP(sock)
                qmp.command("qmp_capabilities")
                qmp.command("cont")
                while not has_guest_shutdown(qmp.messages):
                    if time.monotonic() >= deadline or qmp.receive(.5) is None:
                        raise RuntimeError(f"guest did not shut down: {qmp.messages}")
                result = out / "result.bin"
                qmp.command("pmemsave", {"val": 0x80200000, "size": 8,
                                         "filename": str(result)})
                qmp.command("quit")
                assert process.wait(timeout=5) == 0
        finally:
            if process.poll() is None:
                process.kill()

    boots, failure_line = struct.unpack("<II", result.read_bytes())
    assert (boots, failure_line) == (2, 0), (boots, failure_line)
    events = [(m["event"], m["data"]) for m in qmp.messages
              if m.get("event") in ("WATCHDOG", "RESET")]
    assert events == [("WATCHDOG", {"action": "reset"}),
                      ("RESET", {"guest": True, "reason": "guest-reset"})], events
    print("PASS: KPSS WATCHDOG, guest RESET, PCIe and xHCI reinitialized on boot 2")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        run(args.qemu.resolve(strict=True), Path(directory))
