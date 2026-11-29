#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Real SE4 MMIO/IRQ and bidirectional opt-in topology migration checks."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import tempfile
import traceback

from geni_i2c_test_contract import (cold_operations, command_value,
                                   FW_MAIN, M_CMD, M_STATUS, M_CLEAR, TX_LEN,
                                   NACK)
from test_geni_migration import wait_migration
from test_geni_spi_sm8250 import clocks_on as spi_clocks_on
from test_nt36532_reference import TouchRig
from test_ufs_sm8250 import connect, sha

if not __debug__:
    raise SystemExit("Run without -O: assertions are acceptance checks")

LEGACY = {1, 3, 5, 9, 11, 13, 15, 16, 19}
SE4 = 0x990000
GCC = 0x100000
GI21, GI22, GI23, GI24 = 0x47493231, 0x47493232, 0x47493233, 0x47493234
QUP2_VERSION, VERSION = 0x8c0004, 0x20050000


class SE4Rig(TouchRig):
    def __init__(self, qemu, directory, *, native=False, enabled=True,
                 peers=True, incoming=False):
        self.d = directory
        self.irq, self.events, self.connections = {}, [], []
        self.clock_ns = 0
        self.runtime = tempfile.TemporaryDirectory(prefix="se4-")
        run = Path(self.runtime.name)
        self.log = (directory / "qemu.stderr").open("wb")
        machine = "tb371fc,ufs-enabled=off,gcc-boot-configured=off"
        if enabled:
            machine += ",geni-i2c-enabled=on"
        if native:
            machine += ",geni-i2c-native-se4=on"
        if peers:
            machine += ",mm8013-reference=on,geni-spi-reference=on,nt36532-reference=on"
        self.cmd = [str(qemu), "-M", machine, "-accel", "qtest", "-m", "128M",
                    "-display", "none", "-serial", "null", "-monitor", "none",
                    "-qtest", f"unix:{run}/qtest,server=on,wait=off",
                    "-qtest-log", "/dev/null", "-qmp",
                    f"unix:{run}/qmp,server=on,wait=off", "-S",
                    "-d", "unimp,guest_errors,invalid_mem"]
        if incoming:
            self.cmd += ["-incoming", "defer"]
        self.p = subprocess.Popen(self.cmd, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=self.log)
        try:
            q = connect(run / "qtest", self.p)
            self.connections.append(q)
            self.q = q.makefile("rwb", buffering=0)
            m = connect(run / "qmp", self.p)
            self.connections.append(m)
            self.m = m.makefile("rwb", buffering=0)
            assert "QMP" in json.loads(self.m.readline())
            self.monitor("qmp_capabilities")
            if native:
                self.command("irq_intercept_out /machine/geni-i2c-se4 sysbus-irq")
        except BaseException:
            self.close()
            raise

    def i2c_prop(self, instance, name):
        return self.monitor("qom-get", {"path": f"/machine/geni-i2c-se{instance}",
                                        "property": name})

    def instances(self):
        return {int(x["name"].removeprefix("geni-i2c-se")) for x in
                self.monitor("qom-list", {"path": "/machine"})
                if x["name"].startswith("geni-i2c-se")}

    def cold_se4(self):
        # Published native SE4 fixture: WRAP0 S4 vote bit14, M/S bits6/7.
        self.w(GCC + 0x52008, self.r(GCC + 0x52008) | 0x40c0)
        self.step()
        assert self.i2c_prop(4, "engine-available")
        for op in cold_operations():
            values = self.command(op.command(SE4))
            if op.direction == "read":
                assert len(values) == 1 and int(values[0], 0) == op.value


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--qemu", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--legacy-qemu", type=Path,
                   help="Optional frozen GI23 binary for actual revision comparisons")
    args = p.parse_args()
    args.qemu, args.out = args.qemu.resolve(), args.out.resolve()
    if args.legacy_qemu:
        args.legacy_qemu = args.legacy_qemu.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    result = {"qemu_sha256": sha(args.qemu), "test_sha256": sha(__file__),
              "passed": False, "checks": [], "processes": [],
              "legacy_revision_requested": bool(args.legacy_qemu),
              "legacy_revision_tested": False}
    if args.legacy_qemu:
        result["legacy_qemu_sha256"] = sha(args.legacy_qemu)
    r = None

    def check(name, ok, detail=None):
        result["checks"].append({"name": name, "passed": bool(ok), "detail": detail})
        assert ok, name

    def start(name, **kwargs):
        nonlocal r
        assert r is None
        d = args.out / name
        d.mkdir()
        r = SE4Rig(kwargs.pop("qemu", args.qemu), d, **kwargs)
        result["processes"].append({"name": name, "pid": r.p.pid, "command": r.cmd})
        return r

    def close(expected=0):
        nonlocal r
        old, r = r, None
        old.close()
        result["processes"][-1]["exit_code"] = old.p.returncode
        check(old.d.name + "-exit", old.p.returncode == expected, old.p.returncode)

    def save(name):
        stream = args.out / (name + ".migration")
        clock = r.clock_ns
        r.monitor("migrate", {"uri": "file:" + str(stream)})
        check(name + "-saved", wait_migration(r)["status"] == "completed")
        result.setdefault("streams", {})[name] = {"sha256": sha(stream), "clock": clock}
        return stream, clock

    def load(stream, clock):
        r.monitor("migrate-incoming", {"uri": "file:" + str(stream)})
        check(r.d.name + "-loaded", wait_migration(r)["status"] == "completed")
        r.monitor("cont")
        r.clock_ns = int(r.command(f"clock_set {clock}")[0], 0)
        r.monitor("stop")

    def reject_stream(name, stream, native, **kwargs):
        start(name, native=native, incoming=True, **kwargs)
        try:
            r.monitor("migrate-incoming", {"uri": "file:" + str(stream)})
        except (OSError, ValueError, AssertionError) as error:
            result["processes"][-1]["qmp_load_error"] = str(error)
        code = r.p.wait(timeout=10)
        text = (r.d / "qemu.stderr").read_text(errors="replace")
        check(name + "-profile-rejected", code == 1 and "invalid migration profile" in text,
              text[-1500:])
        close(expected=code)

    def reject_mmio(name, command, diagnostic):
        # qtest's OK is not a MemTxResult: require a fresh, exact MMIO error.
        path = r.d / "qemu.stderr"
        before = path.stat().st_size
        returned = r.command(command)
        r.monitor("query-status")
        text = path.read_bytes()[before:].decode(errors="replace")
        check(name, re.search(diagnostic, text, re.I) is not None,
              {"command": command, "qtest_returned": returned, "diagnostic": text})

    def absent_word(name, address):
        reject_mmio(name, f"readl {address:#x}",
                    rf"Invalid read at addr 0x{address:x}, size 4\b")

    def neighbors(name):
        absent_word(name + "-lower-neighbor-unmapped", QUP2_VERSION - 4)
        absent_word(name + "-upper-neighbor-unmapped", QUP2_VERSION + 4)

    try:
        bad = subprocess.run([str(args.qemu), "-M", "tb371fc,ufs-enabled=off,geni-i2c-native-se4=on",
                              "-accel", "qtest", "-m", "128M", "-display", "none", "-serial", "null",
                              "-monitor", "none", "-S"], capture_output=True, text=True, timeout=10)
        check("native-requires-enabled-controller", bad.returncode != 0 and
              "geni-i2c-native-se4 requires geni-i2c-enabled=on" in bad.stderr)
        start("default-disabled", enabled=False, peers=False)
        check("default-nine-disabled-gi21", r.instances() == LEGACY and all(
            not r.i2c_prop(i, "enabled-reference") and
            r.i2c_prop(i, "reference-identity") == GI21 for i in LEGACY))
        close()

        start("legacy-with-peers")
        check("enabled-still-nine", r.instances() == LEGACY)
        check("legacy-gi21-and-mm8013-gi22-unchanged", all(
            r.i2c_prop(i, "reference-identity") == (GI22 if i == 3 else GI21)
            for i in LEGACY) and r.i2c_prop(3, "profile") == "data-bus-v1")
        off_stream, off_clock = save("native-off")
        close()
        reject_stream("off-to-on", off_stream, True)
        start("legacy-receiver", incoming=True)
        load(off_stream, off_clock)
        check("legacy-migration-preserves-nine", r.instances() == LEGACY)
        close()

        start("legacy-without-spi", peers=False)
        absent_word("legacy-gi21-no-new-qup2-version", QUP2_VERSION)
        neighbors("legacy-gi21")
        close()

        start("native-without-spi", native=True, peers=False)
        check("native-version-needs-no-spi-device", not any(
            x["name"] == "geni-spi-se14" for x in
            r.monitor("qom-list", {"path": "/machine"})))
        version = r.r(QUP2_VERSION)
        check("native-original-qup2-version-read", version == VERSION,
              {"address": hex(QUP2_VERSION), "value": hex(version)})
        check("native-reference-version-with-se-clock-stopped",
              not r.i2c_prop(15, "engine-available") and
              r.r(QUP2_VERSION) == VERSION)
        neighbors("native-i2c-only")
        for width, suffix in ((1, "b"), (2, "w")):
            reject_mmio(f"native-version-rejects-read-{width}",
                        f"read{suffix} {QUP2_VERSION:#x}",
                        rf"Invalid read at addr 0x0, size {width}\b.*"
                        r"tb371fc.synthetic-qup-i2c-version")
        reject_mmio("native-version-rejects-write", f"writel {QUP2_VERSION:#x} 0x55",
                    r"rejected reference QUP version write at 0x8c0004 size=4 \(read-only\)")
        check("native-version-remains-immutable", r.r(QUP2_VERSION) == VERSION)
        native_only_stream, native_only_clock = save("native-no-spi")
        close()
        start("native-no-spi-receiver", native=True, peers=False, incoming=True)
        load(native_only_stream, native_only_clock)
        check("native-no-spi-migration-preserves-version", r.r(QUP2_VERSION) == VERSION)
        close()

        if args.legacy_qemu:
            start("old-native-source", qemu=args.legacy_qemu, native=True, peers=False)
            check("old-binary-really-has-gi23", r.i2c_prop(1, "reference-identity") == GI23)
            absent_word("old-binary-original-qup2-read-is-rejected", QUP2_VERSION)
            old_native_stream, _ = save("old-native-gi23")
            close()
            reject_stream("gi23-to-gi24", old_native_stream, True, peers=False)
            reject_stream("gi24-to-gi23", native_only_stream, True, peers=False,
                          qemu=args.legacy_qemu)
            result["legacy_revision_tested"] = True

        start("native-with-peers", native=True)
        check("native-ten-instances", r.instances() == LEGACY | {4})
        check("native-profiles-do-not-reuse-gi22-empty-bus", all(
            r.i2c_prop(i, "reference-identity") == (GI22 if i == 3 else GI24)
            for i in LEGACY | {4}) and r.i2c_prop(3, "profile") == "data-bus-v1")
        expected = {"physical-base": SE4, "window-bytes": 0x4000,
                    "interrupt-spi": 605, "wrapper-index": 0, "attached-slaves": 0,
                    "dma-data-modeled": False}
        check("source-bound-se4-geometry", all(r.i2c_prop(4, k) == v
              for k, v in expected.items()), expected)
        r.cold_se4()
        check("real-se4-mmio-version", r.r(SE4 + FW_MAIN) == 0x300)
        r.w(SE4 + TX_LEN, 1)
        r.w(SE4 + M_CMD, command_value(1, 0x28))
        check("real-se4-nack-irq", r.r(SE4 + M_STATUS) == NACK and
              r.i2c_prop(4, "irq-level") and r.irq.get(0) is True)
        r.w(SE4 + M_CLEAR, NACK)
        check("real-se4-irq-ack", r.r(SE4 + M_STATUS) == 0 and
              not r.i2c_prop(4, "irq-level") and r.irq.get(0) is False)
        spi_clocks_on(r)
        check("native-spi-keeps-existing-version-owner", r.r(QUP2_VERSION) == VERSION)
        neighbors("native-with-spi")
        reject_mmio("spi-version-stays-read-only", f"writel {QUP2_VERSION:#x} 0x55",
                    r"qcom-sm8250-geni-spi: rejected wrapper write offset=0x0 size=4")
        for width, suffix in ((1, "b"), (2, "w")):
            reject_mmio(f"spi-version-rejects-read-{width}",
                        f"read{suffix} {QUP2_VERSION:#x}",
                        rf"qcom-sm8250-geni-spi: rejected wrapper read offset=0x0 size={width}\b")
        vote = r.r(GCC + 0x52010)
        r.w(GCC + 0x52010, vote & ~(1 << 4))
        r.step()
        check("spi-version-readable-with-se-clock-stopped",
              r.monitor("qom-get", {"path": "/machine/geni-spi-se14/se-clk",
                        "property": "qtest-clock-period"}) == 0 and
              r.r(QUP2_VERSION) == VERSION)
        r.w(GCC + 0x52010, vote)
        r.step()
        for bit in (1, 2):
            r.w(GCC + 0x52010, vote & ~(1 << bit))
            r.step()
            reject_mmio(f"spi-version-still-requires-ahb-{bit}",
                        f"readl {QUP2_VERSION:#x}",
                        r"qcom-sm8250-geni-spi: rejected wrapper read offset=0x0 size=4")
            r.w(GCC + 0x52010, vote)
            r.step()
            check(f"spi-version-recovers-after-ahb-{bit}", r.r(QUP2_VERSION) == VERSION)
        check("nt-spi-coexists", r.nread(0x1fb104, 6) == bytes.fromhex("ffffff326503"))
        r.monitor("cont")
        r.w(GCC + 0x17000, 1)
        check("wrapper0-reset-includes-se4-and-mm8013",
              r.i2c_prop(4, "reset-held") and r.i2c_prop(3, "reset-held"))
        r.w(GCC + 0x17000, 0)
        r.monitor("stop")
        check("wrapper0-reset-releases-both", not r.i2c_prop(4, "reset-held") and
              not r.i2c_prop(3, "reset-held"))
        check("wrapper0-reset-leaves-nt-spi-working", r.nread(0x1fb104, 6) ==
              bytes.fromhex("ffffff326503"))
        r.cold_se4()
        r.w(SE4 + TX_LEN, 1)
        r.w(SE4 + M_CMD, command_value(1, 0x28))
        on_stream, on_clock = save("native-on")
        close()
        start("native-receiver", native=True, incoming=True)
        load(on_stream, on_clock)
        check("native-migration-restores-se4-pending-irq",
              r.instances() == LEGACY | {4} and r.r(SE4 + M_STATUS) == NACK and
              r.i2c_prop(4, "irq-level") and r.irq.get(0) is True)
        r.w(SE4 + M_CLEAR, NACK)
        check("migrated-se4-irq-can-be-acked", r.r(SE4 + M_STATUS) == 0 and
              not r.i2c_prop(4, "irq-level") and r.irq.get(0) is False)
        check("native-migration-keeps-mm8013-data-profile", r.i2c_prop(3, "reference-identity") == GI22)
        close()
        reject_stream("on-to-off", on_stream, False)
        if args.legacy_qemu:
            check("legacy-binary-unchanged", sha(args.legacy_qemu) ==
                  result["legacy_qemu_sha256"])
        result["passed"] = True
    except BaseException:
        result["error"] = traceback.format_exc()
    finally:
        if r:
            r.close()
        (args.out / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({"passed": result["passed"], "checks": len(result["checks"]),
                      "result": str(args.out / "result.json")}))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
