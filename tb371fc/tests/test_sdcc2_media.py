# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the real SDCC2 bus and SD card using a disposable synthetic disk."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile

from storage_rig import StorageRig
from test_sdhci_sm8250 import clocks_on, GPIO14


def check_generated_dt(qemu, directory):
    from model_only import validate_command

    dtb = directory / "board.dtb"
    node = "/soc/sdhci@8804000"
    for profile in ("", ",sdcc2-reference=off", ",sdcc2-reference=on"):
        cmd = [str(qemu), "-M", f"tb371fc{profile},dumpdtb={dtb}",
               "-accel", "tcg", "-display", "none", "-m", "128M"]
        validate_command(cmd)
        subprocess.run(cmd, check=True, timeout=30)
        children = subprocess.check_output(["fdtget", "-l", dtb, "/soc"],
                                           text=True).split()
        if not profile.endswith("=on"):
            assert "sdhci@8804000" not in children
            continue
        # Linux requests the host interrupt by index and power by name.
        for prop, fmt, expected in (("interrupts", "u", "0 204 4 0 222 4"),
                                    ("interrupt-names", "s", "hc_irq pwr_irq"),
                                    ("clock-names", "s", "iface core xo")):
            value = subprocess.check_output(["fdtget", "-t", fmt, dtb, node,
                                             prop], text=True).strip()
            assert value == expected, (prop, value)


def select_card(r):
    clocks_on(r)
    r.wb(0x29, 0x0f)
    r.wh(0x2c, 7)
    r.put(0x34, 0xffffffff)

    def command(index, arg=0, flags=2):
        r.put(0x30, 0xffffffff)
        r.put(8, arg)
        r.wh(0x0e, (index << 8) | flags)
        assert not r.rh(0x32), (index, hex(r.rh(0x32)))
        return r.h(0x10)

    command(0, flags=0)
    assert command(8, 0x1aa) == 0x1aa
    command(55)
    assert command(41, 0x40ff8000) & (1 << 31)
    command(2, flags=1)
    rca = command(3) & 0xffff0000
    assert rca
    command(7, rca, 3)
    return command


def read_sector(r, command, arg=0):
    r.put(4, 0x10200)
    r.wh(0x0c, 0x12)
    command(17, arg, 0x22)
    assert r.h(0x24) & (1 << 11)
    return b"".join(r.h(0x20).to_bytes(4, "little") for _ in range(128))


def exercise(qemu, directory, protected):
    from model_only import regular_file

    def check_card(image, sentinel, protected):
        assert r.monitor("query-block")[0]["inserted"]["ro"] is protected
        cmd = select_card(r)
        assert r.h(0x24) & 0x10000 and r.r(GPIO14 + 4) & 1
        assert bool(r.h(0x24) & (1 << 19)) != protected
        assert read_sector(r, cmd) == sentinel
        if protected:
            # Ignore the socket switch. Check R1 and the next read each time.
            for index in (24, 25, 38):
                if index == 38:
                    cmd(32)
                    cmd(33)
                assert cmd(index) & (1 << 26), index
                assert read_sector(r, cmd) == sentinel
        else:
            r.put(4, 0x10200)
            r.wh(0x0c, 2)
            assert not cmd(24, 0, 0x22) & (1 << 26)
            for _ in range(128):
                r.put(0x20, 0xabababab)
            assert read_sector(r, cmd) == b"\xab" * 512
        with image.open("rb") as f:
            assert f.read(512) == (sentinel if protected else b"\xab" * 512)

    def disk(name, sentinel):
        image = directory / name
        with image.open("xb") as f:
            f.write(sentinel)
            f.truncate(64 << 20)
        return regular_file(image)

    sentinel = bytes(range(256)) * 2
    image = disk("disk.raw", sentinel)
    args = ["-blockdev", json.dumps({"driver": "raw", "node-name": "sd",
            "read-only": protected, "file": {"driver": "file",
            "filename": str(image), "read-only": protected}})]
    r = StorageRig(qemu, directory, extra_args=args)
    try:
        # Mainline sdhci_msm_probe enables VDD_300 and CAN_DO_8BIT on v5.
        clocks_on(r)
        caps = r.h(0x40) | (1 << 25) | (1 << 18)
        r.put(0x21c, caps)
        assert r.h(0x21c) == r.h(0x40) == caps
        check_card(image, sentinel, protected)
        qdev = r.monitor("query-block")[0]["qdev"]
        # Exercise both immediate insertion and the delayed insert timer.
        for i, mode in enumerate((not protected, protected)):
            sentinel = bytes([i + 1]) * 512
            image = disk(f"swap{i}.raw", sentinel)
            r.put(0x34, 0xffffffff if i else 0)
            r.monitor("blockdev-change-medium", {
                "id": qdev, "filename": str(image), "format": "raw",
                "read-only-mode": "read-only" if mode else "read-write"})
            r.put(0x30, 0xffffffff)
            r.wait(lambda: r.h(0x24) & 0x10000, "card insertion")
            check_card(image, sentinel, mode)
    finally:
        r.close()


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        check_generated_dt(args.qemu.resolve(), Path(tmp))
    for protected in (True, False):
        with tempfile.TemporaryDirectory() as tmp:
            try:
                exercise(args.qemu.resolve(), Path(tmp), protected)
            finally:
                print((Path(tmp) / "qemu.stderr").read_text(), end="")
        print(f"SDCC2 read-only={protected} passed")
