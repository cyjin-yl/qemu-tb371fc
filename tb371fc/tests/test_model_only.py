#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check actual no-forwarding gates without using any host hardware."""
import argparse
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from model_only import validate_command
from usb_hid_model_only import validate_qmp


def launcher_checks():
    with tempfile.TemporaryDirectory(prefix="tb371fc-policy-") as directory:
        root = Path(directory)
        raw = root / "image.raw"
        raw.write_bytes(bytes(512))
        base = ["qemu", "-M", "tb371fc", "-accel", "tcg", "-display", "none"]
        good = base + ["-kernel", str(raw), "-qmp", f"unix:{root}/qmp,server=on",
                       "-gdb", "tcp:127.0.0.1:1234,server=on",
                       "-blockdev", json.dumps({"driver": "file", "node-name": "f",
                                                "filename": str(raw)}),
                       "-blockdev", "driver=raw,node-name=d,file=f",
                       "-device", "ufs-lu,bus=ufs0,drive=d,lun=0"]
        usb = dict(driver='usb-kbd', id='peripheral', bus='usb-bus.0', port='1')
        for command, args in [('device_add', dict(usb, driver='usb-host')),
                              ('device_add', dict(usb, hostbus=1)),
                              ('device_add', dict(usb, bus='usb-bus.1')),
                              ('device_del', {'id': 'other'}),
                              ('human-monitor-command', {'command-line': 'info usb'})]:
            try:
                validate_qmp(command, args)
            except ValueError:
                continue
            raise AssertionError(('prohibited USB QMP command accepted', command, args))
        validate_command(good)
        assert "-no-user-config" in good and "-nodefaults" in good
        validate_command(base + ["-qmp", "tcp:[::1]:4444,server=on"])
        validate_command(base + ["-global", "ps5169-reference.handoff-file=" + str(raw)])
        validate_command(base + ["-global", "qcom-sm8250-ufs.rpmb-file=" +
                                 str(root / "rpmb.bin")])
        validate_command(base + ["-global", "arm-smmuv2.aarch64-granules=7"])
        comma_raw = root / "image,with-comma.raw"
        comma_raw.write_bytes(bytes(512))
        encoded_comma_raw = str(comma_raw).replace(",", ",,")
        validate_command(base + ["-drive", f"file={encoded_comma_raw},format=raw,if=none"])

        with tempfile.TemporaryDirectory(
                prefix=f"tb371fc-policy-shm-{os.getpid()}-", dir="/dev/shm") as shm_directory:
            shm_root = Path(shm_directory)
            shm_raw = shm_root / "image.raw"
            shm_raw.write_bytes(bytes(512))
            validate_command(base + ["-kernel", str(shm_raw)])
            validate_command(base + ["-qmp", f"unix:{shm_root}/qmp,server=on"])

        def reject(extra, command=base):
            try:
                validate_command(command + extra)
            except ValueError:
                return
            raise AssertionError(("prohibited command accepted", extra))

        for name in ("reims-graphics-pci", "vfio-pci", "usb-host", "scsi-generic",
                     "virtio-gpu-gl-pci", "vhost-user-gpu-pci"):
            reject(["-device", name])
        for extra in (
            ["-global", "qcom-adreno-a650.sp-backend=vulkan"],
            ["-global", "qcom-adreno-a650.vulkan-socket=/tmp/host-gpu"],
            ["-global", "qcom-sm8250-prng.enabled=on"],
            ["-accel", "kvm"], ["-display", "egl-headless"],
            ["-serial", "/dev/ttyUSB0"], ["-chardev", "serial,path=/dev/ttyUSB0"],
            ["-netdev", "tap,id=n"], ["-readconfig", "host-forwarding.conf"],
            ["-qmp", "tcp:0.0.0.0:4444,server=on"],
            ["-drive", "file=/dev/null,format=raw,if=none"],
            ["-blockdev", '{"driver":"host_device","filename":"/dev/null"}'],
            ["-blockdev", '{"driver":"raw","file":{"driver":"host_device","filename":"/dev/null"}}'],
        ):
            reject(extra)
        for machine in ("tb371fc,accel=kvm", "tb371fc,prng-virtual=on"):
            reject(["-M", machine], ["qemu"])
        alias = root / "alias.raw"
        alias.symlink_to("/dev/null")
        reject(["-drive", f"file={alias},format=raw,if=none"])

        overlay = root / "overlay.qcow2"
        for backing, features, allowed in (("image.raw", 0, True),
                                          ("/dev/null", 0, False),
                                          ("file:/dev/null", 0, False),
                                          ("image.raw", 4, False),
                                          ("overlay.qcow2", 0, False)):
            header = bytearray(104)
            struct.pack_into(">IIQI", header, 0, 0x514649fb, 3, 104, len(backing))
            struct.pack_into(">Q", header, 72, features)
            overlay.write_bytes(header + backing.encode())
            extra = ["-drive", f"file={overlay},format=qcow2,if=none"]
            if allowed:
                validate_command(base + extra)
            else:
                reject(extra)
    print("PASS: regular images/local control allowed; host forwarding/config rejected")


def usb_power_handoff_checks():
    """Exercise the two exact literal inputs without starting QEMU."""
    base = ["qemu", "-M", "tb371fc", "-accel", "tcg", "-display", "none"]
    keys = ("ps5169-reference.firmware-powered", "dio4480-reference.firmware-powered")
    for key in keys:
        for value in ("on", "off"):
            command = base + ["-global", key + "=" + value]
            validate_command(command)
            assert "-no-user-config" in command and "-nodefaults" in command
    validate_command(base + ["-global", keys[0] + "=on", "-global", keys[1] + "=on"])

    rejected = [key + "=" + value for key in keys for value in
                ("", "1", "true", "yes", "ON", "on,other=on", "/dev/null", "tcp:localhost")]
    rejected += [keys[0], keys[1],
                 "ps5169-reference.firmware-powered-extra=on",
                 "dio4480-reference.unreviewed-property=on",
                 "fsa4480-reference.firmware-powered=on",
                 "ps5169-reference.handoff-file=/proc/version"]
    for value in rejected:
        try:
            validate_command(base + ["-global", value])
        except ValueError:
            continue
        raise AssertionError(("unapproved USB reference input accepted", value))
    print("PASS: two explicit USB power inputs allowed; aliases/unknown properties/pseudo-files refused")


def model_refusals(qemu):
    base = [str(qemu), "-M", "tb371fc", "-accel", "tcg", "-m", "128M",
            "-smp", "8", "-display", "none", "-serial", "null", "-monitor", "none",
            "-S", "-no-user-config", "-nodefaults"]
    for setting in ("sp-backend=vulkan", "sp-backend=unknown",
                    "vulkan-socket=/tmp/unused-host-gpu", "vulkan-socket="):
        result = subprocess.run(base + ["-global", "qcom-adreno-a650." + setting],
                                capture_output=True, text=True, timeout=15)
        assert result.returncode != 0, setting
        assert "requires sp-backend=cpu; host graphics forwarding" in result.stderr, result.stderr
    devices = subprocess.run([str(qemu), "-no-user-config", "-device", "help"],
                             capture_output=True, text=True, timeout=15, check=True)
    assert "reims-graphics-pci" not in devices.stdout + devices.stderr
    print("PASS: actual A650 backend refusal before probe; dedicated build has no reims")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path)
    args = parser.parse_args()
    launcher_checks()
    usb_power_handoff_checks()
    if args.qemu:
        model_refusals(args.qemu.resolve(strict=True))
