# SPDX-License-Identifier: GPL-2.0-only
"""TCG execution with local SDCC2/UFS register and DMA observation."""
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time

from test_sdhci_sm8250 import SdccRig
from test_ufs_migration import UFSRig
from test_ufs_sm8250 import connect

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from model_only import validate_command  # noqa: E402


class StorageRig(SdccRig, UFSRig):
    """Reuse the wire protocols only. TCG owns the virtual clock."""

    def __init__(self, qemu, directory, *, extra_args, ufs=False):
        self.irq, self.events, self.connections = {}, [], []
        self.runtime = tempfile.TemporaryDirectory(prefix="storage-")
        run = Path(self.runtime.name)
        self.log = (directory / "qemu.stderr").open("wb")
        try:
            idle = run / "idle.bin"
            idle.write_bytes(struct.pack("<II", 0xd503207f, 0x17ffffff))  # wfi, b -4
            machine = "tb371fc,sdcc2-reference=on,sdcc2-drive=sd"
            if not ufs:
                machine += ",ufs-enabled=off,gcc-boot-configured=off"
            self.cmd = [str(qemu), "-M", machine, "-accel", "tcg,thread=single",
                        "-m", "128M", "-smp", "8", "-S", "-display", "none",
                        "-serial", "none", "-monitor", "none",
                        "-global", "qcom-adreno-a650.sp-backend=cpu",
                        "-device", f"loader,file={idle},addr=0x80200000,cpu-num=0,force-raw=on",
                        "-qtest", f"unix:{run}/qtest,server=on,wait=off",
                        "-qtest-log", "/dev/null", "-qmp", f"unix:{run}/qmp,server=on,wait=off",
                        *extra_args]
            validate_command(self.cmd)
            self.p = subprocess.Popen(self.cmd, stdin=subprocess.DEVNULL,
                                      stdout=subprocess.DEVNULL, stderr=self.log)
            for channel in ("qtest", "qmp"):
                self.connections.append(connect(run / channel, self.p))
            self.q, self.m = (c.makefile("rwb", buffering=0) for c in self.connections)
            assert "QMP" in json.loads(self.m.readline())
            self.monitor("qmp_capabilities")
            self.monitor("cont")
        except BaseException:
            self.close()
            raise

    def step(self, ns=20_000):
        # Transport commands are synchronous. Give the running board time
        # for asynchronous clock and PHY events, then check actual registers.
        time.sleep(ns / 1e9)
        if not self.monitor("query-status")["running"]:
            raise RuntimeError("TCG stopped during storage I/O")
