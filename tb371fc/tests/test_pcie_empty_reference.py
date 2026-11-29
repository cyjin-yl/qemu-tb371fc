#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Actual QEMU PCIe empty-port reference tests using pinned driver/DT traffic.

QTest does not execute the guest CPU. It exercises compiled MMIO, actual GCC
clocks/GPIOs and QMP migration. Native vendor execution is a separate gate.
No endpoint, negotiated link, payload transfer or physical PHY is asserted.
"""
import argparse
import hashlib
import json
from pathlib import Path
import time
import traceback

from test_gcc_sm8250 import GccRig
from test_geni_migration import wait_migration

if not __debug__:
    raise SystemExit("Assertions are required; do not use Python -O.")

GCC = 0x100000
PORTS = (
    dict(parf=0x1c00000, phy=0x1c06000, dbi=0x60000000, elbi=0x60000f20,
         gdsc=0x6b004, aux_cmd=0x6b038, refgen=0x6f02c, vote=0x52008,
         cfg_mask=4, aux_mask=8, pipe_mask=16, all_mask=0x3f,
         core_reset=0x6b000, phy_reset=0x6c01c, status=0x814),
    dict(parf=0x1c08000, phy=0x1c0e000, dbi=0x40000000, elbi=0x40000f20,
         gdsc=0x8d004, aux_cmd=0x8d038, refgen=0x6f030, vote=0x52000,
         cfg_mask=0x10000000, aux_mask=0x20000000, pipe_mask=0x40000000,
         all_mask=0x7e000000, core_reset=0x8d000, phy_reset=0x8e01c,
         status=0xa14),
)


def sha(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


class PCIeRig(GccRig):
    def __init__(self, args, directory, incoming=False):
        # Keep live board GPIO wiring intact. The GCC-only test transport's
        # irq_intercept_out replaces reset consumers; that observer is not
        # suitable for a test of the attached PCIe reset inputs.
        from test_geni_uart import connect_unix
        import subprocess
        self.args = args
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.log_path = self.directory / "qemu.stderr"
        self.log = self.log_path.open("wb")
        command = [args.qemu, "-machine", args.machine, "-accel", "qtest",
                   "-m", "128M", "-display", "none", "-monitor", "none",
                   "-serial", "null", "-S", "-d", "unimp,guest_errors",
                   "-qtest", f"unix:{self.directory}/qtest,server=on,wait=off",
                   "-qtest-log", "/dev/null",
                   "-qmp", f"unix:{self.directory}/qmp,server=on,wait=off"]
        if incoming:
            command += ["-incoming", "defer"]
        self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=self.log)
        self.connections = []
        try:
            self.qtest = connect_unix(self.directory / "qtest", self.process)
            self.connections.append(self.qtest)
            self.qfile = self.qtest.makefile("rwb", buffering=0)
            self.qmp = connect_unix(self.directory / "qmp", self.process)
            self.connections.append(self.qmp)
            self.qmpfile = self.qmp.makefile("rwb", buffering=0)
            self.events, self.irq, self.last_clock = [], {}, 0
            assert "QMP" in json.loads(self.qmpfile.readline())
            self.monitor("qmp_capabilities")
            if not incoming:
                self.monitor("cont")
        except BaseException:
            self.close()
            raise

    def get(self, address):
        return int(self.command(f"readl {address:#x}")[0], 0)

    def put(self, address, value, size=4):
        operation = {1: "writeb", 2: "writew", 4: "writel", 8: "writeq"}[size]
        self.command(f"{operation} {address:#x} {value:#x}")

    def qom(self, port, prop):
        return self.monitor("qom-get", {"path": f"/machine/pcie{port}",
                                       "property": prop})

    def status(self, port):
        p = PORTS[port]
        return self.get(p["phy"] + p["status"])

    def setup(self, port, aux=True):
        p = PORTS[port]
        self.write(p["gdsc"], 0)
        self.step(3000)
        assert self.read(p["gdsc"]) & (1 << 31)
        # Explicit digital reference carriers, with the real RCG/gate path.
        for cmd in (p["aux_cmd"], 0x6f014):
            self.write(cmd + 4, 1)  # XO / 1, no fractional synthesis.
            self.write(cmd, 3)
        self.step(1000)
        self.write(p["refgen"], 1)
        mask = p["all_mask"] & (~p["aux_mask"] if not aux else 0xffffffff)
        self.write(p["vote"], self.read(p["vote"]) | mask)
        self.step(1)
        for name in ("iface", "ref", "refgen"):
            period = self.monitor("qom-get",
                {"path": f"/machine/pcie{port}/{name}",
                 "property": "qtest-clock-period"})
            assert period, (port, name, period)
        assert self.status(port) == 0x40

    def program(self, port, omit=None, wrong=None):
        p = PORTS[port]
        for index, (offset, value, delay) in enumerate(self.args.capture["ports"][port]["sequence"]):
            if index == omit:
                continue
            if index == wrong:
                value ^= 1
            assert delay == 0
            self.put(p["phy"] + offset, value)
            assert self.get(p["phy"] + offset) == value

    def qualify(self, port):
        self.program(port)
        assert not self.qom(port, "phy-qualified")
        self.step(999)
        assert self.status(port) == 0x40
        self.step(1)
        assert self.qom(port, "phy-qualified")
        assert self.status(port) == 0
        assert not self.qom(port, "link-up")


def mapping_and_opt_in(r, enabled):
    tree = r.monitor("human-monitor-command", {"command-line": "info mtree -f"})
    (r.directory / "mtree.txt").write_text(tree)
    lines = [s.strip() for s in tree.splitlines()
             if "qcom-sm8250-pcie-empty/" in s]
    if not enabled:
        assert not lines, lines
        return
    expected = (
        ("0000000001c00000-0000000001c02fff", "/parf"),
        ("0000000001c06000-0000000001c06fff", "/phy"),
        ("0000000060000000-0000000060000f1c", "/dbi"),
        ("0000000060000f20-0000000060000fc7", "/elbi"),
        ("0000000001c08000-0000000001c0afff", "/parf"),
        ("0000000001c0e000-0000000001c0ffff", "/phy"),
        ("0000000040000000-0000000040000f1c", "/dbi"),
        ("0000000040000f20-0000000040000fc7", "/elbi"),
    )
    assert len(lines) == len(expected), lines
    for address, suffix in expected:
        assert sum(address in line and line.endswith(suffix) for line in lines) == 1, (address, lines)


def actual_vendor_control_path_empty_link(r):
    mapping_and_opt_in(r, True)
    for port, p in enumerate(PORTS):
        r.setup(port)
        # pci-msm.c msm_pcie_enable, through its actual pre-PHY writes.
        for off, val in ((0x1000, 4), (0x20, 0), (0x40, 0), (0x350, 0),
                         (0, 0x365e), (0x174, 0x10), (0x22c, 0),
                         (0x22c, 0x7f80d202), (0x358, int(r.args.capture["ports"][port]["slave_size"], 16)),
                         (0x1a8, 0x80000000)):
            r.put(p["parf"] + off, val)
            assert r.get(p["parf"] + off) == val
        r.qualify(port)
        # pci-msm.c msm_pcie_link_train, including its DBI offset-zero RMW.
        r.put(p["dbi"] + 0x80c, 0x100)
        before = r.get(p["dbi"])
        r.put(p["dbi"], (before & ~0x8a8) | 0x20)
        assert r.get(p["dbi"]) == before
        r.put(p["dbi"] + 0x890, 0)
        r.put(p["dbi"] + 0x8bc, 1)
        r.put(p["dbi"] + 0x154, 0x55555555)
        r.put(p["dbi"] + 0x8bc, 0)
        r.put(p["dbi"] + 0x78, 0x2000)
        r.put(p["parf"] + 0x1b0, 0x100)
        for _ in range(22):
            r.step(5_000_000)
            assert r.get(p["elbi"] + 8) == 0
            assert r.get(p["dbi"] + 0x80) >> 16 == 0
            assert not r.qom(port, "link-up")
            assert r.get(p["parf"] + 0x224) == 0
        # Actual failed-link cleanup powers the PHY down, with no fake IRQ.
        power = int(r.args.capture["ports"][port]["phy_power"], 16)
        r.put(p["phy"] + power, 0)
        assert r.status(port) == 0x40
        assert not r.qom(port, "phy-qualified")


def absent_or_wrong_calibration_never_qualifies(r):
    for port in range(2):
        r.setup(port)
        r.program(port, omit=20)
        r.step(1_000_000)
        assert r.status(port) == 0x40 and not r.qom(port, "phy-qualified")
        r.program(port, wrong=20)
        r.step(1_000_000)
        assert r.status(port) == 0x40 and not r.qom(port, "phy-qualified")
        r.qualify(port)


def clock_dependencies_have_distinct_roles(r):
    for port, p in enumerate(PORTS):
        r.setup(port, aux=False)
        r.program(port)
        r.step(1_000_000)
        assert r.status(port) == 0x40 and not r.qom(port, "phy-qualified")
        r.write(p["vote"], r.read(p["vote"]) | p["aux_mask"])
        r.step(1000)
        assert r.status(port) == 0
        r.write(p["vote"], r.read(p["vote"]) & ~p["pipe_mask"])
        assert r.status(port) == 0x40 and r.qom(port, "phy-qualified")
        r.write(p["vote"], r.read(p["vote"]) | p["pipe_mask"])
        assert r.status(port) == 0
        r.write(p["refgen"], 0)
        assert r.status(port) == 0x40 and not r.qom(port, "phy-qualified")
        r.write(p["refgen"], 1)
        r.step(1000)
        assert r.status(port) == 0
        r.write(p["vote"], r.read(p["vote"]) & ~p["aux_mask"])
        assert not r.qom(port, "phy-qualified")
        r.write(p["vote"], r.read(p["vote"]) | p["aux_mask"])
        r.step(1000)
        assert r.status(port) == 0


def rejected_accesses_preserve_state(r):
    for port, p in enumerate(PORTS):
        r.setup(port)
        r.qualify(port)
        r.put(p["parf"] + 0x1000, 4)
        checks = [
            (p["parf"] + 0x1000, 3, 4),
            (p["parf"], 0x80000000, 4),
            (p["parf"] + 0x350, 4, 4),
            (p["parf"] + 0x224, 1, 4),
            (p["parf"] + 0x234, 0, 4),
            (p["phy"] + p["status"], 0, 4),
            (p["phy"] + 0xffc, 0, 4),
            (p["phy"] + r.args.capture["ports"][port]["sequence"][20][0], 0x100, 4),
            (p["dbi"] + 0x154, 0, 4),
            (p["dbi"] + 0x800, 0, 4),
            (p["elbi"] + 8, 0x400, 4),
            (p["parf"] + 0x1000, 0, 1),
            (p["parf"] + 0x1000, 0, 2),
            (p["parf"] + 0x1000, 0, 8),
            (p["parf"] + 0x1001, 0, 4),
        ]
        prefix = f"qcom-sm8250-pcie-empty: port{port} "
        for address, value, size in checks:
            before = r.log_path.read_text().count(prefix)
            r.put(address, value, size)
            assert r.get(p["parf"] + 0x1000) == 4
            assert r.status(port) == 0 and not r.qom(port, "link-up")
            after = r.log_path.read_text().count(prefix)
            assert after == before + 1, (hex(address), value, size, before, after)
        # Losing configuration AHB denies MMIO and retains stored configuration.
        r.write(p["vote"], r.read(p["vote"]) & ~p["cfg_mask"])
        before = r.log_path.read_text().count(prefix)
        r.put(p["parf"] + 0x1000, 0)
        r.write(p["vote"], r.read(p["vote"]) | p["cfg_mask"])
        assert r.get(p["parf"] + 0x1000) == 4
        assert r.log_path.read_text().count(prefix) == before + 1


def reset_and_power_require_reprogramming(r):
    for port, p in enumerate(PORTS):
        r.setup(port)
        r.qualify(port)
        r.put(p["parf"] + 0x1000, 4)
        r.write(p["core_reset"], 1)
        assert not r.qom(port, "phy-qualified")
        r.write(p["core_reset"], 0)
        assert r.get(p["parf"] + 0x1000) == 0
        r.step(1000)
        assert r.status(port) == 0  # PHY has its own independent reset.
        r.write(p["phy_reset"], 1)
        r.write(p["phy_reset"], 0)
        r.step(10000)
        assert r.status(port) == 0x40
        r.qualify(port)
        r.write(p["gdsc"], 1)
        r.step(3000)
        assert not r.qom(port, "phy-qualified")
        r.write(p["gdsc"], 0)
        r.step(3000)
        assert r.status(port) == 0x40
        r.qualify(port)
    r.monitor("system_reset")
    r.wait_for(lambda: r.read(PORTS[0]["gdsc"]) == 1, "GCC reset")
    for port in range(2):
        assert not r.qom(port, "phy-qualified")
        r.setup(port)
        r.step(10000)
        assert r.status(port) == 0x40


def migration_ready_and_pending(args, directory):
    src = dst = None
    try:
        src = PCIeRig(args, directory / "src")
        dst = PCIeRig(args, directory / "dst", incoming=True)
        src.setup(0); src.qualify(0)
        src.setup(1); src.program(1)
        assert src.qom(0, "phy-qualified")
        assert not src.qom(1, "phy-qualified")
        before = {f"{n}:{off:x}": src.get(p["phy"] + off)
                  for n, p in enumerate(PORTS)
                  for off, val, delay in args.capture["ports"][n]["sequence"]}
        src.monitor("stop")
        dst.command(f"clock_set {src.last_clock}")
        uri = f"unix:{directory}/migration.sock"
        dst.monitor("migrate-incoming", {"uri": uri})
        src.monitor("migrate", {"uri": uri})
        assert wait_migration(src)["status"] == "completed"
        assert wait_migration(dst)["status"] == "completed"
        after = {f"{n}:{off:x}": dst.get(p["phy"] + off)
                 for n, p in enumerate(PORTS)
                 for off, val, delay in args.capture["ports"][n]["sequence"]}
        assert after == before
        assert dst.status(0) == 0 and dst.qom(0, "phy-qualified")
        assert dst.status(1) == 0x40 and not dst.qom(1, "phy-qualified")
        dst.monitor("cont")
        dst.step(1000)
        assert dst.status(0) == dst.status(1) == 0
        assert not dst.qom(0, "link-up") and not dst.qom(1, "link-up")
        return {"retained_phy_words": len(before), "pending_timer_completed": True}
    finally:
        for r in (src, dst):
            if r is not None:
                r.close()
                assert r.process.poll() is not None, "owned guest not reaped"


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--qemu", type=Path, required=True)
    ap.add_argument("--capture", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    args.qemu = str(args.qemu.resolve())
    args.capture_path = args.capture.resolve()
    args.capture = json.loads(args.capture_path.read_text())
    assert args.capture["dtb_sha256"] == "5114262a0dea5ef82b53db69b3d489ddbe57040e1a50b57365e87a28d2946207"
    assert [len(p["sequence"]) for p in args.capture["ports"]] == [99, 136]
    args.out.mkdir(parents=True, exist_ok=False)
    args.base, args.qom_path = GCC, "/machine/gcc"
    normal = "tb371fc,ufs-enabled=off,gcc-boot-configured=off,pcie-empty-reference=on"
    args.machine = normal
    report = {"qemu_sha256": sha(args.qemu), "test_sha256": sha(__file__),
              "capture_sha256": sha(args.capture_path), "checks": [],
              "passed": False, "guest_cpu_executed": False}
    started = time.monotonic()
    for index, test in enumerate((
            lambda r: mapping_and_opt_in(r, False),
            actual_vendor_control_path_empty_link,
            absent_or_wrong_calibration_never_qualifies,
            clock_dependencies_have_distinct_roles,
            rejected_accesses_preserve_state,
            reset_and_power_require_reprogramming)):
        args.machine = normal if index else normal.replace(",pcie-empty-reference=on", "")
        r = None
        check = {"name": test.__name__ if index else "default_profile_unmapped",
                 "passed": False}
        try:
            r = PCIeRig(args, args.out / f"{index:02d}")
            extra = test(r)
            check["passed"] = True
            if extra is not None:
                check["detail"] = extra
        except Exception:
            check["error"] = traceback.format_exc()
        finally:
            if r is not None:
                r.close()
                check["qemu_returncode"] = r.process.returncode
                check["child_reaped"] = r.process.poll() is not None
                check["passed"] &= r.process.returncode == 0
        report["checks"].append(check)
        print(json.dumps(check), flush=True)
    args.machine = normal
    check = {"name": "actual_migration_ready_and_pending", "passed": False}
    try:
        directory = args.out / "migration"
        directory.mkdir()
        check["detail"] = migration_ready_and_pending(args, directory)
        check["passed"] = True
    except Exception:
        check["error"] = traceback.format_exc()
    report["checks"].append(check)
    report["binary_unchanged"] = report["qemu_sha256"] == sha(args.qemu)
    report["elapsed_seconds"] = round(time.monotonic() - started, 3)
    report["passed"] = report["binary_unchanged"] and all(x["passed"] for x in report["checks"])
    (args.out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report), flush=True)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
