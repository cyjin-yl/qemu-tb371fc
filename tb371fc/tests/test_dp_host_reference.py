#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Compiled SM8250 DP host: real suppliers, no-peer control and migration guards.

Only the disconnected upstream MMCX inputs are driven by this component rig.
It programs the real MDSS GDSCR and DISPCC MMIO. No DP/MDSS IRQ, HPD state,
AUX result, PLL carrier, or PHY-ready input is injected. No guest CPU runs.
"""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile
import time
import traceback

from qce_bam_test_transport import Rig, file_channels, put_json, sha, verify_cleanup

TYPE, DEVICE = "qcom-sm8250-dp-host", "/machine/dp-host"
AHB, AUX, CC, GDSC = 0x0ae90000, 0x0ae90200, 0x0af00000, 0x0af03000
MDSS, POWER = "/machine/mdss-ubwc", "/machine/mdss-gdsc"
M1, M2, S1, S2 = 0x24924920, 0x924, 0x09249248, 0x249
BASE_MACHINE = ("tb371fc,gcc-boot-configured=off,ufs-enabled=off,"
                "rpmh-profile=off,rpmh-boot-configured=off")
FIELDS = (
    "reference-identity", "power-known", "power-on", "iface-hz", "aux-hz",
    "sw-reset", "irq1-pending", "irq1-enable", "irq2-pending", "irq2-enable",
    "hpd-control", "hpd-pending", "hpd-state", "hpd-mask", "hpd-reftimer",
    "aux-control", "timeout-count", "aux-limits", "irq-level",
    "hpd-source-bound", "aux-transport-bound", "accepted-reads",
    "accepted-writes", "software-resets", "aux-resets", "aux-go-attempts",
    "rejected-accesses", "last-error",
)
if not __debug__:
    raise SystemExit("Assertions required; do not use -O.")


def identity(path):
    stat = path.stat()
    return {"path": str(path), "bytes": stat.st_size, "sha256": sha(path),
            "stat": {"device": stat.st_dev, "inode": stat.st_ino,
                     "mtime_ns": stat.st_mtime_ns, "ctime_ns": stat.st_ctime_ns}}


class DpRig(Rig):
    def __init__(self, args, directory, *, enabled=True, incoming=False,
                 binary=None, disk=None, mdss=True, irq_parent=True,
                 startup_failure=False):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=False)
        self.sockets = Path(tempfile.mkdtemp(prefix="dp-host-"))
        self.process, self.peers, self.closed = None, {}, False
        self.expected_failure, self.expected_exit = startup_failure, int(startup_failure)
        self.request_id = self.clock_ns = 0
        self.count = dict(qom_get=0, qom_set=0, qtest=0, memory=0,
                          device_mmio=0, ram=0, cont=0)
        self.events, self.irq_events, self.waits = [], [], []
        self.irq, self.intercepted = {0: False}, False
        self.logs = {name: (self.directory / name).open("wb")
                     for name in ("qemu.stdout", "qemu.stderr")}
        self.protocol = (self.directory / "protocol.jsonl").open("w")
        machine = BASE_MACHINE
        if enabled is not None:
            machine += ",dp-host-reference=" + ("on" if enabled else "off")
        command = [str(binary or args.qemu), "-machine", machine,
                   "-accel", "qtest", "-m", "128M", "-smp", "8", "-S",
                   "-display", "none", "-monitor", "none",
                   "-serial", "null", "-serial", "null",
                   "-d", "unimp,guest_errors,invalid_mem",
                   "-qmp", f"unix:{self.sockets}/m,server=on,wait=off",
                   "-qtest", f"unix:{self.sockets}/t,server=on,wait=off",
                   "-qtest-log", str(self.directory / "qtest-server.log")]
        for prop in (
            "qcom-mdss-gdsc.enabled-reference=" + ("on" if mdss else "off"),
            "qcom-sm8250-dispcc.enabled-reference=on",
            "qcom-sm8250-mdss-ubwc.enabled-reference=" + ("on" if irq_parent else "off"),
            "qcom-sm8250-dp-pll.enabled-reference=off",
        ):
            command += ["-global", prop]
        if disk:
            command += ["-drive", f"if=none,id=dp-snapshot,file={disk},format=qcow2"]
        if incoming:
            command += ["-incoming", "defer"]
        self.command_line = command
        put_json(self.directory / "command.json", command)
        try:
            self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                            stdout=self.logs["qemu.stdout"],
                                            stderr=self.logs["qemu.stderr"])
            put_json(self.directory / "child.json",
                     {"pid": self.process.pid, "created_by_this_fixture": True,
                      "signals_to_preexisting_processes": False})
            if startup_failure:
                # Realize rejection may precede QMP setup. Wait for the owned
                # child instead of racing a protocol handshake against exit.
                self.wait_exit(15)
                return
            self.peers["qmp"] = self.connect("m", "qmp")
            greeting = json.loads(self.peers["qmp"].receive())
            self.record({"qmp_receive": greeting})
            assert "QMP" in greeting
            self.monitor("qmp_capabilities")
            self.peers["qtest"] = self.connect("t", "qtest")
            if not incoming:
                self.monitor("cont")
        except BaseException:
            self.close()
            raise

    def qt(self, command):
        result = super().qt(command)
        fields = command.split()
        if fields[0] in ("readb", "readw", "readl", "readq",
                         "writeb", "writew", "writel", "writeq"):
            address = int(fields[1], 0)
            if AHB <= address < AUX + 0x200:
                self.count["device_mmio"] += 1
        return result

    def get(self, address, width="l"):
        return int(self.qt(f"read{width} {address:#x}")[0], 0)

    def put(self, address, value, width="l"):
        self.qt(f"write{width} {address:#x} {value:#x}")

    def r(self, offset, width="l"):
        return self.get(AHB + offset, width)

    def w(self, offset, value, width="l"):
        self.put(AHB + offset, value, width)

    def qom(self, prop, path=DEVICE):
        return self.monitor("qom-get", {"path": path, "property": prop})

    def state(self):
        return {field: self.qom(field) for field in FIELDS}

    def step(self, ns):
        actual = int(self.qt(f"clock_step {ns}")[0], 0)
        assert actual == self.clock_ns + ns
        self.clock_ns = actual

    def power(self):
        # These upstream provider inputs are unconnected in rpmh-profile=off.
        self.qt(f"set_irq_in {POWER} parent-on 0 1")
        self.qt(f"set_irq_in {POWER} parent-known 0 1")
        self.put(GDSC, 0)

    def clock(self, command, branch):
        config = 0x100001 if command in (0x22bc, 0x20c8) else 1
        self.put(CC + command + 4, config)
        assert self.get(CC + command + 4) == config
        self.put(CC + command, 3)
        self.step(1000)
        self.put(CC + branch, 1)

    def supply(self):
        self.power()
        self.clock(0x22bc, 0x2080)  # real core_iface
        self.clock(0x21dc, 0x2054)  # real core_aux
        self.clock(0x20c8, 0x200c)  # MDSS aggregator MMIO clock

    def quiet(self):
        assert not self.qom("hpd-source-bound")
        assert not self.qom("aux-transport-bound")
        assert self.qom("hpd-state") == self.qom("hpd-pending") == 0
        assert self.qom("irq1-pending") == self.qom("irq2-pending") == 0
        assert not self.qom("irq-level")
        assert self.get(0x0ae00010) == 0
        self.qt("endianness")  # drain pending intercept observations
        assert not self.irq[0]
        assert not any(event["action"] == "raise" for event in self.irq_events)

    def rejected(self, offset, *, value=None, width="l", reason):
        before = self.qom("rejected-accesses")
        writes = self.qom("accepted-writes")
        reads = self.qom("accepted-reads")
        if value is None:
            assert self.r(offset, width) == 0
        else:
            self.w(offset, value, width)
        assert self.qom("rejected-accesses") == before + 1
        assert self.qom("accepted-writes") == writes
        assert self.qom("accepted-reads") == reads
        assert reason in self.qom("last-error")


def linux_init(r):
    before = r.qom("accepted-writes")
    resets = r.qom("software-resets")
    value = r.r(0x10)
    r.w(0x10, value | 1)
    r.step(1_000_000)
    r.w(0x10, value & ~1)
    r.w(0x20, M1)
    r.w(0x24, M2)
    value = r.r(0x230)
    r.w(0x23c, 0xffff)
    r.w(0x240, 0xffff)
    r.w(0x230, value | 1)
    assert r.qom("accepted-writes") == before + 7
    assert r.qom("software-resets") == resets + 1
    assert [r.r(o) for o in (0x10, 0x20, 0x24, 0x230, 0x23c, 0x240)] == [
        0, M1, M2, 1, 0xffff, 0xffff]


def component(r, checks):
    assert r.qom("enabled-reference") is True
    assert r.qom("reference-identity") == 0x44504831
    assert r.qom("enabled-reference", "/machine/dp-pll") is False
    # MDSS is initially collapsed; requesting power while the upstream
    # supplier remains unknown exposes the real power-known boundary.
    r.put(GDSC, 0)
    r.rejected(0x10, reason="power-unknown")
    r.qt(f"set_irq_in {POWER} parent-on 0 0")
    r.qt(f"set_irq_in {POWER} parent-known 0 1")
    r.rejected(0x10, reason="power-off")
    r.qt(f"set_irq_in {POWER} parent-on 0 1")
    r.rejected(0x10, reason="iface-clock-off")
    r.clock(0x22bc, 0x2080)
    r.rejected(0x10, reason="aux-clock-off")
    r.clock(0x21dc, 0x2054)
    r.clock(0x20c8, 0x200c)
    assert r.qom("iface-hz") == r.qom("aux-hz") == 19_200_000
    assert r.r(0x10) == 0
    r.qt(f"irq_intercept_out {MDSS} sysbus-irq")
    r.intercepted = True
    checks.append("real-power-knowledge-off-and-two-clock-access-boundaries")

    linux_init(r)
    r.quiet()
    checks.append("literal-linux-runtime-resume-with-pll-disabled")

    r.w(0x218, 1 << 16)
    r.w(0x200, 1)
    r.w(0x20c, 0xf)
    r.step(100_000_000)
    r.quiet()
    assert r.r(0x204) == 0
    checks.append("hpd-enable-reftimer-and-time-create-no-peer-event")

    r.w(0x20, S1 | M1)
    r.w(0x24, S2 | M2)
    r.w(0x208, 0xf)
    r.w(0x20, (S1 << 1) | M1)
    r.w(0x24, (S2 << 1) | M2)
    assert [r.r(o) for o in (0x20, 0x24, 0x208)] == [M1, M2, 0]
    r.quiet()
    checks.append("status-mask-and-ack-writes-do-not-invent-completions")

    r.w(0x10, 1)
    r.step(10_000_000)
    assert r.r(0x10) == 1
    r.rejected(0x230, value=0, reason="controller reset held")
    r.w(0x10, 0)
    assert [r.r(o) for o in (0x20, 0x24, 0x20c, 0x218, 0x230, 0x23c, 0x240)] == [
        M1, M2, 0xf, 1 << 16, 1, 0xffff, 0xffff]
    r.quiet()
    checks.append("manual-controller-reset-retains-reference-configuration")

    r.w(0x230, 3)
    r.step(1_000_000)
    assert r.r(0x230) == 3
    r.w(0x230, 1)
    assert r.qom("aux-resets") == 1
    assert [r.r(o) for o in (0x20, 0x24, 0x20c, 0x23c, 0x240)] == [M1, M2, 0xf, 0xffff, 0xffff]
    r.quiet()
    checks.append("manual-aux-reset-preserves-explicit-reference-subset")

    before_go = r.qom("aux-go-attempts")
    r.rejected(0x238, value=0x200, reason="no transport or peer")
    r.rejected(0x234, value=0x80000000, reason="outside finite")
    assert r.qom("aux-go-attempts") == before_go + 1
    r.step(100_000_000)
    r.quiet()
    checks.append("unsupported-aux-data-and-go-never-complete")

    for off, value, reason in (
        (0x10, 2, "unsupported controller reset bits"),
        (0x20, 1 << 31, "unsupported interrupt register bits"),
        (0x24, 1 << 31, "unsupported interrupt register bits"),
        (0x204, 0x40000001, "read-only"),
        (0x208, 0x10, "unsupported HPD acknowledge bits"),
        (0x20c, 0x10, "unsupported HPD interrupt mask bits"),
        (0x218, 1, "period/other reftimer"),
        (0x230, 4, "unsupported AUX control bits"),
        (0x23c, 0x10000, "16-bit reference subset"),
        (0x240, 0x10000, "16-bit reference subset"),
    ):
        r.rejected(off, value=value, reason=reason)
    assert [r.r(o) for o in (0x10, 0x20, 0x24, 0x20c, 0x218, 0x230, 0x23c, 0x240)] == [
        0, M1, M2, 0xf, 1 << 16, 1, 0xffff, 0xffff]
    checks.append("unsupported-fields-fail-without-partial-control-mutation")

    for off in (0, 0x14, 0x18, 0x28, 0x210, 0x21c, 0x244, 0x3fc):
        r.rejected(off, reason="outside finite")
    for width in ("b", "w", "q"):
        r.rejected(0x10, width=width, reason="access-shape")
    r.rejected(0x11, reason="access-shape")
    old = r.qom("rejected-accesses")
    for address in (0x0ae90400, 0x0ae91000, 0x0ae91400):
        before = r.stderr()
        assert r.get(address) == 0
        assert "Invalid read" in r.stderr()[len(before):]
    assert r.qom("rejected-accesses") == old
    checks.append("unknown-host-leaves-and-unmapped-link-stream-windows")

    r.put(CC + 0x2054, 0)
    r.rejected(0x230, value=0, reason="aux-clock-off")
    r.put(CC + 0x2054, 1)
    r.put(CC + 0x2080, 0)
    r.rejected(0x230, value=0, reason="iface-clock-off")
    r.put(CC + 0x2080, 1)
    r.put(GDSC, 1)
    r.rejected(0x230, value=0, reason="power-off")
    r.put(GDSC, 0)
    assert r.r(0x230) == 1
    r.quiet()
    checks.append("real-clock-and-power-loss-cannot-create-a-completion")

    r.w(0x20c, 0)
    r.w(0x200, 0)
    r.w(0x218, 0)
    r.w(0x10, 1)
    r.step(1_000_000)
    r.w(0x10, 0)
    r.w(0x20, 0)
    r.w(0x24, 0)
    r.w(0x230, r.r(0x230) & ~1)
    assert [r.r(o) for o in (0x10, 0x20, 0x24, 0x230)] == [0, 0, 0, 0]
    r.quiet()
    checks.append("literal-host-suspend-and-hpd-disable-remain-disconnected")
    observed = r.state()

    r.monitor("system_reset")
    assert r.qom("accepted-writes") == r.qom("accepted-reads") == 0
    assert r.qom("software-resets") == r.qom("aux-resets") == r.qom("aux-go-attempts") == 0
    assert r.qom("rejected-accesses") == 0
    assert r.qom("sw-reset") == r.qom("aux-control") == r.qom("hpd-mask") == 0
    r.supply()
    linux_init(r)
    r.quiet()
    checks.append("system-reset-and-fresh-provider-init-without-stale-state")

    blocked = r.raw_monitor("migrate", file_channels(r.directory / "blocked.mig"))
    assert "error" in blocked and "DP host" in blocked["error"]["desc"], blocked
    checks.append("enabled-outgoing-migration-rejected-by-blocker")
    return {"before_system_reset": observed, "after_fresh_init": r.state(),
            "provider_mmio_programmed": True,
            "upstream_disconnected_mmcx_inputs_driven": True,
            "dp_or_mdss_irq_injection": False, "hpd_or_phy_ready_injection": False}


def disabled_stream(args, out, disk, *, binary=None, name="disabled-source"):
    # None omits the new option, including on a genuine pre-DP executable.
    r = DpRig(args, out / name, enabled=None, binary=binary, disk=disk)
    stream = out / (name + ".mig")
    try:
        r.monitor("stop")
        if binary is None:
            assert not r.qom("enabled-reference")
            before = r.qom("accepted-reads")
            log_before = r.stderr()
            assert r.r(0x10) == 0
            assert "Invalid read" in r.stderr()[len(log_before):]
            assert r.qom("accepted-reads") == before
        if disk:
            result = r.monitor("human-monitor-command", {"command-line": "savevm dp-off"})
            assert not result, result
        r.monitor("migrate", file_channels(stream))
        assert r.migrate_wait()["status"] == "completed"
    finally:
        r.close()
    return stream


def receive_off(args, out, name, stream, *, binary=None, export=None):
    before = identity(stream)
    r = DpRig(args, out / name, enabled=None, incoming=True, binary=binary)
    try:
        r.monitor("migrate-incoming", file_channels(stream))
        assert r.migrate_wait()["status"] == "completed"
        if binary is None:
            assert not r.qom("enabled-reference")
            assert not r.qom("accepted-writes") and not r.qom("irq-level")
        if export:
            r.monitor("stop")
            r.monitor("migrate", file_channels(export))
            assert r.migrate_wait()["status"] == "completed"
    finally:
        r.close()
    assert identity(stream) == before


def incoming_rejected(args, out, stream, name="incoming-rejected"):
    before = identity(stream)
    r = DpRig(args, out / name, incoming=True)
    r.expected_exit, r.expected_failure = 1, True
    try:
        try:
            r.monitor("migrate-incoming", file_channels(stream))
        except (EOFError, OSError):
            pass
        assert r.wait_exit(10) == 1
        assert "DP host: enabled-profile incoming" in r.stderr(), r.stderr()
        assert "MDSS legacy-stream guard" in r.stderr(), r.stderr()
    finally:
        r.close()
    assert identity(stream) == before
    return {"stream": before, "incoming_guard": "independent MDSS DP binding",
            "payload_modified": False}


def startup_rejected(args, out, name, **kwargs):
    rig = DpRig(args, out / name, startup_failure=True, **kwargs)
    try:
        assert rig.process.returncode == 1, rig.process.returncode
        assert not rig.peers, rig.peers
        assert all(value == 0 for value in rig.count.values()), rig.count
        stderr = rig.stderr()
        if not kwargs.get("mdss", True):
            assert "DP host needs an enabled domain" in stderr, stderr
        else:
            assert "DP host requires enabled reference suppliers" in stderr, stderr
    finally:
        rig.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--qemu-img", default="qemu-img")
    parser.add_argument("--legacy-qemu", type=Path,
                        help="optional genuine pre-DP binary for default-off roundtrip")
    args = parser.parse_args()
    args.qemu, args.out = args.qemu.resolve(), args.out.resolve()
    if args.legacy_qemu:
        args.legacy_qemu = args.legacy_qemu.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    checks, comparisons = [], []
    started = time.monotonic()
    before_binary, before_test = identity(args.qemu), identity(Path(__file__).resolve())
    report = {"passed": False, "checks": checks, "legacy_comparisons": comparisons,
              "binary_before": before_binary, "test_before": before_test,
              "implementation_base": "8e6982471c4c57d4d2f9a5038a2f23c0b88b8f59",
              "guest_cpu_executed": False, "no_peer_profile": True,
              "physical_hpd_or_aux_completion_proven": False,
              "native_boot_or_display_proven": False}
    try:
        r = DpRig(args, args.out / "component")
        try:
            report["component"] = component(r, checks)
        finally:
            r.close()

        startup_rejected(args, args.out, "disabled-mdss-parent", mdss=False)
        checks.append("enabled-host-rejects-disabled-mdss-power-provider")
        startup_rejected(args, args.out, "disabled-irq-parent", irq_parent=False)
        checks.append("enabled-host-rejects-disabled-mdss-irq-parent")

        disk = args.out / "snapshots.qcow2"
        proc = subprocess.run([args.qemu_img, "create", "-f", "qcow2", str(disk), "1M"],
                              check=True, capture_output=True, text=True, timeout=30)
        report["snapshot_image_create"] = {"exit": proc.returncode, "child_reaped": True}
        stream = disabled_stream(args, args.out, disk)
        checks.append("default-off-has-no-mapping-and-creates-snapshot-and-stream")
        r = DpRig(args, args.out / "snapshot-rejections", disk=disk)
        try:
            answer = r.monitor("human-monitor-command", {"command-line": "savevm dp-enabled"})
            assert "DP host" in answer, answer
            checks.append("enabled-savevm-rejected")
            answer = r.monitor("human-monitor-command", {"command-line": "loadvm dp-off"})
            assert answer and ("DP host" in answer or "MDSS legacy-stream guard" in r.stderr()), (answer, r.stderr())
            checks.append("enabled-loadvm-disabled-snapshot-rejected")
        finally:
            r.close()
        report["incoming_rejection"] = incoming_rejected(args, args.out, stream)
        checks.append("disabled-source-to-enabled-destination-rejected-without-dp-section")
        receive_off(args, args.out, "disabled-current-receiver", stream)
        checks.append("default-off-current-stream-restores-successfully")

        if args.legacy_qemu:
            report["legacy_binary_before"] = identity(args.legacy_qemu)
            old = disabled_stream(args, args.out, None, binary=args.legacy_qemu,
                                  name="genuine-old-source")
            report["old_incoming_rejection"] = incoming_rejected(
                args, args.out, old, name="genuine-old-incoming-rejected")
            comparisons.append("genuine-pre-dp-stream-rejected-by-independent-provider-guard")
            returned = args.out / "legacy-return.mig"
            receive_off(args, args.out, "genuine-old-receiver", stream,
                        binary=args.legacy_qemu, export=returned)
            receive_off(args, args.out, "current-receives-legacy-return", returned)
            comparisons.append("disabled-current-to-genuine-old-to-current-roundtrip")
            assert identity(args.legacy_qemu) == report["legacy_binary_before"]

        report["processes"] = verify_cleanup(args.out)
        checks.append("all-owned-qemu-processes-reaped-without-forced-cleanup")
        assert len(checks) == 21 and len(set(checks)) == 21, checks
        report["binary_after"], report["test_after"] = identity(args.qemu), identity(Path(__file__).resolve())
        assert report["binary_after"] == before_binary
        assert report["test_after"] == before_test
        report["passed"] = True
    except BaseException:
        report["error"] = traceback.format_exc()
        raise
    finally:
        report["check_count"] = len(checks)
        report["runtime_seconds"] = time.monotonic() - started
        put_json(args.out / "result.json", report)
    print(json.dumps({"passed": True, "check_count": len(checks),
                      "legacy_comparisons": comparisons,
                      "result": str(args.out / "result.json")}, sort_keys=True))


if __name__ == "__main__":
    main()
