#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Regression tests for Linux 7.3 DP/MDSS/DPU/PM8150/xHCI reference fixes.

Verifies:
1. qcom-sm8250-mdss-ubwc.hw-version-reference (opt-in 0x0ae00000 RO 0x60000000,
   default still unmapped, migration enforcement, DPU overlap guard).
2. qcom-sm8250-dp-host hw-version-reference (0x0ae90000 RO 0x10020000,
   0x0ae90014 REG_DP_PHY_CTRL) and aux-timeout-reference (AUX GO -> honest
   DP_INTR_TIMEOUT via MDSS child-irq 3 -> GIC SPI 83 without fabricating sink
   data).
3. qcom-sm8250-dp-pll.aux-cfg-reference (opt-in AUX_CFG0/3..9 +
   AUX_INTERRUPT_MASK and strict migration matching).
4. qcom-dpu-linear MDP_HW_REV (0x0ae01000), INTF/TEAR IRQ registers, SSPP
   0x138 W1C clear, and VBIF (0x0aeb0000) memtype/QoS registers.
5. qcom-pm8150-usb TYPEC_SM_STATUS_REG (0x150a) VSAFE0V/VSAFE5V read-only
   tracking across OTG boost and external VBUS pin.
6. DWC3 xHCI hi-lo 64-bit ERSTBA write while halted (Linux XHCI_WRITE_64_HI_LO
   quirk) defers ERST DMA until USBCMD_RS without DMA/SMMU fault.
"""
import argparse
import json
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_dp_pll_7nm as pll
from test_spmi_pmic_arb import DONE, FAILURE
from test_usb_reference import USBRig, PORTS, GCTL, DCDC, TYPEC

QEMU = None

MDSS_BASE = 0x0ae00000
DPU_VBIF_BASE = 0x0aeb0000
DP_AHB = 0x0ae90000
DP_AUX = 0x0ae90200
DP_PHY = 0x088eaa00
DISPCC = 0x0af00000
MDSS_GDSC = 0x0af03000
GIC_ISPENDR_SPI83 = 0x17a0020c  # GICD_ISPENDR[3], bit 19 == SPI 83 (IRQ 115)
USB0_XHCI = 0x0a600000
DCDC_APID = 9
TYPEC_APID = 13


class Board:
    def __init__(self, machine, globals_list=(), incoming=None,
                 expect_exit=False):
        self.dir = tempfile.TemporaryDirectory()
        base = Path(self.dir.name)
        self.log = base / "log"
        self.peers = []
        cmd = [
            QEMU, "-machine", machine, "-accel", "qtest", "-S",
            "-m", "128M", "-display", "none", "-monitor", "none",
            "-serial", "null", "-serial", "null",
            "-d", "unimp,guest_errors", "-D", str(self.log),
            "-qmp", f"unix:{base}/m,server=on,wait=off",
            "-qtest", f"unix:{base}/t,server=on,wait=off",
            "-qtest-log", "/dev/null",
        ]
        for g in globals_list:
            cmd += ["-global", g]
        if incoming:
            cmd += ["-incoming", f"file:{incoming}"]
        self.process = subprocess.Popen(cmd, stderr=subprocess.PIPE, text=True)
        if expect_exit:
            return
        self.qmp = self._connect(base / "m")
        self.qmp.readline()
        self.monitor("qmp_capabilities")
        self.monitor("cont")
        self.qtest = self._connect(base / "t")

    def _connect(self, path):
        for _ in range(200):
            if self.process.poll() is not None:
                raise RuntimeError(f"QEMU exited early: {self.process.stderr.read()}")
            try:
                peer = socket.socket(socket.AF_UNIX)
                peer.settimeout(20)
                peer.connect(str(path))
                stream = peer.makefile("rw")
                self.peers += [stream, peer]
                return stream
            except OSError:
                peer.close()
                time.sleep(0.05)
        raise RuntimeError("QEMU did not start")

    def monitor(self, command, **arguments):
        self.qmp.write(json.dumps({"execute": command,
                                   "arguments": arguments}) + "\n")
        self.qmp.flush()
        while True:
            line = self.qmp.readline()
            if not line:
                raise EOFError(f"QMP EOF: {self.process.stderr.read()}")
            reply = json.loads(line)
            if "return" in reply:
                return reply["return"]
            if "error" in reply:
                raise AssertionError(reply)

    def qt(self, command):
        self.qtest.write(command + "\n")
        self.qtest.flush()
        while True:
            line = self.qtest.readline()
            if not line:
                raise EOFError(f"qtest EOF: {self.process.stderr.read()}")
            fields = line.split()
            if fields and fields[0] != "IRQ":
                assert fields[0] == "OK", fields
                return int(fields[1], 0) if len(fields) > 1 else None

    def r32(self, addr):
        return self.qt(f"readl {addr:#x}")

    def w32(self, addr, val):
        self.qt(f"writel {addr:#x} {val:#x}")

    def step(self, ns=10000):
        self.qt(f"clock_step {ns}")

    def qom_get(self, path, prop):
        return self.monitor("qom-get", path=path, property=prop)

    def migrate_to(self, stream):
        self.monitor("migrate", uri=f"file:{stream}")
        for _ in range(200):
            st = self.monitor("query-migrate")["status"]
            if st in ("completed", "failed"):
                assert st == "completed", st
                return
            time.sleep(0.05)
        raise AssertionError("migration timeout")

    def power_mdss_and_dispcc(self, enable_dp=False, enable_mdp=False):
        # Drive upstream MMCX supply (unconnected in rpmh-profile=off) + MDSS GDSC + DISPCC clocks.
        self.qt("set_irq_in /machine/mdss-gdsc parent-on 0 1")
        self.qt("set_irq_in /machine/mdss-gdsc parent-known 0 1")
        self.w32(MDSS_GDSC + 0x0, 0)
        self.step(10000)
        clks = [
            (0x22bc, 0x2080, 0x100001),  # disp_cc_mdss_ahb_clk
            (0x20c8, 0x200c, 0x100001),  # MDSS aggregator MMIO clock
        ]
        if enable_dp:
            clks.append((0x21dc, 0x2054, 1))  # disp_cc_mdss_dp_aux_clk
        if enable_mdp:
            clks.append((0x20cc, 0x201c, 1))  # disp_cc_mdss_mdp_clk
        for cmd_off, cbcr_off, cfg in clks:
            self.w32(DISPCC + cmd_off + 4, cfg)
            self.w32(DISPCC + cmd_off, 3)
            self.step(1000)
            self.w32(DISPCC + cbcr_off, 1)
        self.step(10000)

    def close(self):
        for peer in self.peers:
            peer.close()
        self.process.kill()
        self.process.communicate()
        self.dir.cleanup()


class TestDpLinux73Reference(unittest.TestCase):
    def test_mdss_ubwc_hw_version_opt_in_and_migration(self):
        base_globals = [
            "qcom-mdss-gdsc.enabled-reference=on",
            "qcom-sm8250-dispcc.enabled-reference=on",
            "qcom-sm8250-mdss-ubwc.enabled-reference=on",
        ]
        # Default off: 0x0ae00000 not mapped, mapped-bytes == 16
        b_off = Board("tb371fc,gcc-boot-configured=off,ufs-enabled=off,rpmh-profile=off,rpmh-boot-configured=off", base_globals)
        self.addCleanup(b_off.close)
        b_off.power_mdss_and_dispcc()
        self.assertEqual(b_off.qom_get("/machine/mdss-ubwc", "mapped-bytes"), 16)
        self.assertEqual(b_off.r32(MDSS_BASE), 0)

        # Opt-in on: 0x0ae00000 returns 0x60000000, RO, mapped-bytes == 20
        on_globals = base_globals + ["qcom-sm8250-mdss-ubwc.hw-version-reference=on"]
        b_on = Board("tb371fc,gcc-boot-configured=off,ufs-enabled=off,rpmh-profile=off,rpmh-boot-configured=off", on_globals)
        self.addCleanup(b_on.close)
        b_on.power_mdss_and_dispcc()
        self.assertEqual(b_on.qom_get("/machine/mdss-ubwc", "mapped-bytes"), 20)
        self.assertEqual(b_on.r32(MDSS_BASE), 0x60000000)
        b_on.w32(MDSS_BASE, 0x12345678)
        self.assertEqual(b_on.r32(MDSS_BASE), 0x60000000)
        self.assertIn("reason=read-only", b_on.log.read_text())

        # Migration to matching target succeeds; mismatched targets fail
        stream = Path(b_on.dir.name) / "mdss.mig"
        b_on.migrate_to(stream)
        same = Board("tb371fc,gcc-boot-configured=off,ufs-enabled=off,rpmh-profile=off,rpmh-boot-configured=off", on_globals, incoming=stream)
        self.addCleanup(same.close)
        self.assertEqual(same.r32(MDSS_BASE), 0x60000000)

        mismatch = Board("tb371fc,gcc-boot-configured=off,ufs-enabled=off,rpmh-profile=off,rpmh-boot-configured=off", base_globals,
                         incoming=stream, expect_exit=True)
        self.addCleanup(mismatch.close)
        _, err = mismatch.process.communicate(timeout=30)
        self.assertNotEqual(mismatch.process.returncode, 0)
        self.assertIn("qcom-sm8250-mdss-ubwc", err)

        # Conflict guard: DPU + mdss-ubwc hw-version-reference both map 0x0ae00000
        conflict = Board("tb371fc,gcc-boot-configured=off,ufs-enabled=off,rpmh-profile=off,rpmh-boot-configured=off,dpu-dsc-reference=on",
                         on_globals, expect_exit=True)
        self.addCleanup(conflict.close)
        _, err = conflict.process.communicate(timeout=30)
        self.assertNotEqual(conflict.process.returncode, 0)
        self.assertIn("0x0ae00000", err)

    def dp_board(self, enable_pll=True):
        globs = [
            "qcom-mdss-gdsc.enabled-reference=on",
            "qcom-sm8250-dispcc.enabled-reference=on",
            "qcom-sm8250-mdss-ubwc.enabled-reference=on",
            "qcom-sm8250-dp-host.hw-version-reference=on",
            "qcom-sm8250-dp-host.aux-timeout-reference=on",
            f"{pll.TYPE}.enabled-reference={'on' if enable_pll else 'off'}",
        ]
        if enable_pll:
            globs.append(f"{pll.TYPE}.aux-cfg-reference=on")
        b = Board(pll.DEFAULT_MACHINE + ",dp-host-reference=on", globs)
        self.addCleanup(b.close)
        b.power_mdss_and_dispcc(enable_dp=True)
        return b

    def test_dp_phy_reset_requires_pll(self):
        b = self.dp_board(enable_pll=False)
        b.w32(DP_AHB + 0x14, 5)
        self.assertEqual(b.r32(DP_AHB + 0x14), 0)
        self.assertEqual(b.qom_get("/machine/dp-host", "rejected-accesses"), 1)
        self.assertEqual(b.qom_get("/machine/dp-host", "last-error"),
                         "PHY reset not connected")
        b.w32(DP_AHB + 0x14, 0)
        self.assertEqual(b.qom_get("/machine/dp-host", "accepted-writes"), 1)

    def test_dp_phy_reset_stops_clocks_until_fresh_lock(self):
        b = self.dp_board()
        ctrl = DP_AHB + 0x14

        def start():
            for offset, value in pll.programming(5_400_000):
                b.w32(pll.BASE + offset, value)
            for value in pll.START_PHY_WRITES:
                b.w32(DP_PHY + 0x10, value)
            b.w32(pll.BASE + 0x9c, 0x20)

        def initialize():
            start()
            b.step(pll.PLL_NS)
            b.w32(DP_PHY + 0x10, 0x19)
            b.step(pll.PHY_NS)

        def check(ready):
            self.assertEqual(b.r32(DP_PHY + 0xdc), 3 if ready else 0)
            self.assertEqual(b.r32(pll.BASE + 0x178), int(ready))
            self.assertEqual(b.qom_get(pll.DEVICE, "phy-ready"), ready)
            self.assertEqual(b.qom_get(pll.DEVICE, "deadline-ns"), -1)
            for name in pll.OUTPUTS:
                hz = b.qom_get(pll.DEVICE, f"clk.{name}.hz")
                self.assertEqual(hz > 0, ready, name)
            for name in pll.CARRIERS:
                period = b.qom_get(f"{pll.DISPCC}/{name}", "qtest-clock-period")
                self.assertEqual(period > 0, ready, name)

        initialize()
        check(True)
        b.w32(ctrl, 0x7)  # Mixed supported and unknown bits must be atomic.
        self.assertEqual(b.r32(ctrl), 0)
        self.assertEqual(b.qom_get("/machine/dp-host", "rejected-accesses"), 1)
        check(True)
        for bits in (5, 1, 4):
            with self.subTest(bits=bits):
                b.w32(DP_PHY + 0x20, 0x55)
                self.assertEqual(b.r32(DP_PHY + 0x20), 0x55)
                b.w32(ctrl, bits)
                self.assertEqual(b.r32(ctrl), bits)
                check(False)
                b.w32(ctrl, 0x80000000)
                self.assertEqual(b.r32(ctrl), bits)
                initialize()  # Even a complete recipe cannot run under reset.
                self.assertEqual(b.r32(pll.BASE + 0x158), 0)
                check(False)
                b.w32(ctrl, 0)
                self.assertEqual(b.r32(ctrl), 0)
                self.assertEqual(b.r32(DP_PHY + 0x20), 0)
                b.step()
                check(False)
                initialize()
                check(True)

        start()
        self.assertTrue(b.qom_get(pll.DEVICE, "pll-pending"))
        b.w32(ctrl, 5)
        b.w32(ctrl, 4)
        b.step(pll.PLL_NS)
        check(False)
        b.monitor("system_reset")
        b.power_mdss_and_dispcc(enable_dp=True)
        self.assertEqual(b.r32(ctrl), 0)
        initialize()
        check(True)

    def test_dp_host_hw_version_phy_ctrl_and_aux_timeout(self):
        b = self.dp_board()

        # REG_DP_HW_VERSION read-only 0x10020000
        self.assertEqual(b.r32(DP_AHB + 0x00), 0x10020000)
        b.w32(DP_AHB + 0x00, 0xdeadbeef)
        self.assertEqual(b.r32(DP_AHB + 0x00), 0x10020000)
        self.assertEqual(b.qom_get("/machine/dp-host", "rejected-accesses"), 1)

        # REG_DP_PHY_CTRL accepts bits 0|2 (0x5) and 0, rejects bit 1 (0x2)
        b.w32(DP_AHB + 0x14, 0x5)
        self.assertEqual(b.r32(DP_AHB + 0x14), 0x5)
        b.w32(DP_AHB + 0x14, 0x0)
        self.assertEqual(b.r32(DP_AHB + 0x14), 0x0)
        b.w32(DP_AHB + 0x14, 0x2)
        self.assertEqual(b.qom_get("/machine/dp-host", "rejected-accesses"), 2)

        # AUX GO raises DP_INTR_TIMEOUT (BIT(9)) -> MDSS bit 12 -> GIC SPI 83
        # and NEVER raises DP_INTR_AUX_XFER_DONE (BIT(3))
        b.w32(DP_AHB + 0x20, 0x24924920)  # enable AUX IRQ masks
        b.w32(DP_AUX + 0x30, 1)           # AUX_CTRL_ENABLE
        b.w32(DP_AUX + 0x34, 0x80001000)  # AUX_DATA
        b.w32(DP_AUX + 0x4c, 0x1f)        # PHY_AUX_INTERRUPT_CLEAR
        b.w32(DP_AUX + 0x38, 0x200)       # AUX_TRANS_CTRL_GO
        self.assertEqual(b.qom_get("/machine/dp-host", "aux-go-attempts"), 1)
        intr1 = b.r32(DP_AHB + 0x20)
        self.assertTrue(intr1 & (1 << 9), f"expected DP_INTR_TIMEOUT in {intr1:#x}")
        self.assertFalse(intr1 & (1 << 3), f"must not fabricate AUX_XFER_DONE in {intr1:#x}")
        self.assertEqual(b.r32(MDSS_BASE + 0x10) & (1 << 12), 1 << 12)
        self.assertTrue(b.r32(GIC_ISPENDR_SPI83) & (1 << 19))

        # W1C ACK BIT(10) clears DP_INTR_TIMEOUT and deasserts MDSS/GIC IRQ
        b.w32(DP_AHB + 0x20, 0x24924920 | (1 << 10))
        self.assertEqual(b.r32(DP_AHB + 0x20) & (1 << 9), 0)
        self.assertEqual(b.r32(MDSS_BASE + 0x10) & (1 << 12), 0)

        # PHY_AUX_INTERRUPT_STATUS (0x2bc) is read-only
        self.assertEqual(b.r32(DP_AUX + 0xbc), 0)
        b.w32(DP_AUX + 0xbc, 1)
        self.assertEqual(b.qom_get("/machine/dp-host", "rejected-accesses"), 3)

    def test_dp_pll_aux_cfg_opt_in_and_migration(self):
        base_globals = [
            "qcom-mdss-gdsc.enabled-reference=on",
            "qcom-sm8250-dp-pll.enabled-reference=on",
        ]
        on_globals = base_globals + ["qcom-sm8250-dp-pll.aux-cfg-reference=on"]
        b = Board("tb371fc,gcc-boot-configured=off,ufs-enabled=off,rpmh-profile=off,rpmh-boot-configured=off", on_globals)
        self.addCleanup(b.close)
        b.qt("set_irq_in /machine/mdss-gdsc parent-known 0 1")
        b.qt("set_irq_in /machine/mdss-gdsc parent-on 0 1")
        b.w32(MDSS_GDSC + 0x0, 0)
        b.step(100000)

        # Write Linux qmp_v4_dp_aux_init registers and verify readback
        writes = [
            (0x20, 0x00), (0x2c, 0x00), (0x30, 0x0a), (0x34, 0x26),
            (0x38, 0x0a), (0x3c, 0x03), (0x40, 0xb7), (0x44, 0x03),
            (0x54, 0x1f),
        ]
        for off, val in writes:
            b.w32(DP_PHY + off, val)
            self.assertEqual(b.r32(DP_PHY + off), val)

        # Reject out-of-range >8-bit write
        b.w32(DP_PHY + 0x30, 0x100)
        self.assertEqual(b.r32(DP_PHY + 0x30), 0x0a)
        self.assertIn("rejected aux-cfg write", b.log.read_text())

        # Migration to matching target preserves aux_cfg_regs; mismatched fails
        stream = Path(b.dir.name) / "dp-pll.mig"
        b.migrate_to(stream)
        same = Board("tb371fc,gcc-boot-configured=off,ufs-enabled=off,rpmh-profile=off,rpmh-boot-configured=off", on_globals, incoming=stream)
        self.addCleanup(same.close)
        for off, val in writes:
            self.assertEqual(same.r32(DP_PHY + off), val)

        mismatch = Board("tb371fc,gcc-boot-configured=off,ufs-enabled=off,rpmh-profile=off,rpmh-boot-configured=off", base_globals,
                         incoming=stream, expect_exit=True)
        self.addCleanup(mismatch.close)
        _, err = mismatch.process.communicate(timeout=30)
        self.assertNotEqual(mismatch.process.returncode, 0)

    def test_dpu_linear_mdp_rev_intf_irq_sspp_ubwc_and_vbif(self):
        globs = [
            "qcom-mdss-gdsc.enabled-reference=on",
            "qcom-sm8250-dispcc.enabled-reference=on",
            "qcom-sm8250-mdss-ubwc.enabled-reference=on",
        ]
        b = Board("tb371fc,gcc-boot-configured=off,ufs-enabled=off,rpmh-profile=off,rpmh-boot-configured=off,dpu-dsc-reference=on", globs)
        self.addCleanup(b.close)
        b.power_mdss_and_dispcc(enable_mdp=True)

        # MDP_HW_REV at 0x0ae01000 is RO 0x60000000
        self.assertEqual(b.r32(MDSS_BASE + 0x1000), 0x60000000)
        b.w32(MDSS_BASE + 0x1000, 0)
        self.assertEqual(b.r32(MDSS_BASE + 0x1000), 0x60000000)

        # INTF0..3 legacy IRQ regs and INTF1/2 TEAR IRQ regs
        for base in (0x6b000, 0x6b800, 0x6c000, 0x6c800):
            b.w32(MDSS_BASE + base + 0x1c8, 0xffffffff)
            b.w32(MDSS_BASE + base + 0x1c0, 0x5)
            self.assertEqual(b.r32(MDSS_BASE + base + 0x1c0), 0x5)
            self.assertEqual(b.r32(MDSS_BASE + base + 0x1c4), 0)
            b.w32(MDSS_BASE + base + 0x1c0, 0)
        for base in (0x6e800, 0x6e900):
            b.w32(MDSS_BASE + base + 0x08, 0xffffffff)
            b.w32(MDSS_BASE + base + 0x00, 0x4)
            self.assertEqual(b.r32(MDSS_BASE + base + 0x00), 0x4)
            self.assertEqual(b.r32(MDSS_BASE + base + 0x04), 0)
            b.w32(MDSS_BASE + base + 0x00, 0)

        # SSPP_UBWC_ERROR_STATUS (0x138) accepts BIT(31) W1C clear only
        log_before = b.log.read_text()
        b.w32(MDSS_BASE + 0x25138, 0x80000000)
        self.assertEqual(b.log.read_text(), log_before)
        b.w32(MDSS_BASE + 0x25138, 0x1)
        self.assertIn("unimplemented SSPP status register",
                      b.log.read_text()[len(log_before):])

        # VBIF memtype conf0/1 roundtrip; undefined offset rejected
        b.w32(DPU_VBIF_BASE + 0x0160, 0x33333333)
        b.w32(DPU_VBIF_BASE + 0x0164, 0x00333333)
        self.assertEqual(b.r32(DPU_VBIF_BASE + 0x0160), 0x33333333)
        self.assertEqual(b.r32(DPU_VBIF_BASE + 0x0164), 0x00333333)
        b.r32(DPU_VBIF_BASE + 0x0004)
        self.assertIn("undefined VBIF register", b.log.read_text())

    def _make_usb_rig(self, td):
        ns = argparse.Namespace(
            qemu=QEMU,
            qom_path="/machine/spmi",
            machine="tb371fc,ufs-enabled=off,spmi-profile=reference,usb-reference=on",
            extra_qemu_args=["-global", "qcom-pm8150-usb.test-pins=on"],
        )
        return USBRig(ns, Path(td))

    def test_pm8150_usb_typec_sm_status_reg_0x150a(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        r = self._make_usb_rig(td.name)
        self.addCleanup(r.close)
        # Initially detached, OTG off -> VSAFE0V (BIT(6) = 0x40)
        self.assertEqual(r.rb(TYPEC, 0x0a), 0x40)
        # Enable OTG boost (DCDC 0x1140 = 1) -> VSAFE5V (BIT(5) = 0x20)
        r.wb(DCDC, 0x40, 1)
        self.assertEqual(r.rb(TYPEC, 0x0a), 0x20)
        # Disable OTG -> back to VSAFE0V (0x40)
        r.wb(DCDC, 0x40, 0)
        self.assertEqual(r.rb(TYPEC, 0x0a), 0x40)
        # External VBUS pin (line 0) -> VSAFE5V (0x20)
        r.pin(0, True)
        self.assertEqual(r.rb(TYPEC, 0x0a), 0x20)
        r.pin(0, False)
        self.assertEqual(r.rb(TYPEC, 0x0a), 0x40)
        # Read-only: write to 0x150a must fail at SPMI arbiter
        r.wb(TYPEC, 0x0a, 0x00, expected=FAILURE)

    def test_xhci_hi_lo_erstba_write_while_halted(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        r = self._make_usb_rig(td.name)
        self.addCleanup(r.close)
        r.enable_port()
        r.uw(GCTL, 1 << 12)  # Host mode (PRTCAPDIR=1)
        self.assertEqual(r.get(PORTS[0]) & 0xff, 0x40)
        r.put(PORTS[0] + 0x40, 2)  # USBCMD_HCRST
        self.assertEqual(r.get(PORTS[0] + 0x40) & 2, 0)
        self.assertEqual(r.get(PORTS[0] + 0x44) & 1, 1)  # USBSTS_HCH == 1

        command, event, table = 0x80050000, 0x80051000, 0x80052000
        r.memwrite(command, struct.pack("<IIII", 0, 0, 0, (23 << 10) | 1))
        r.memwrite(command + 16, bytes(16))
        r.memwrite(event, bytes(16))
        r.memwrite(table, struct.pack("<QII", event, 16, 0))
        r.put(PORTS[0] + 0x58, command | 1, 8)
        r.put(PORTS[0] + 0x1028, 1)  # ERSTSZ = 1

        # Simulate Linux DWC3 XHCI_WRITE_64_HI_LO: write ERSTBA_HI = 0xf FIRST
        # while ERSTBA_LO == 0 (previously caused DMA fault at 0xf00000000 + xhci_die()).
        r.put(PORTS[0] + 0x1034, 0xf)
        self.assertEqual(r.get(PORTS[0] + 0x44) & (1 << 12), 0, "USBSTS_HCE set on hi-lo write")

        # Now program the real 64-bit ERSTBA in hi-lo order (HI=0, LO=table) and run
        r.put(PORTS[0] + 0x1034, 0)
        r.put(PORTS[0] + 0x1030, table)
        r.put(PORTS[0] + 0x1038, event, 8)
        r.put(PORTS[0] + 0x1020, 2)  # IMAN_IE
        r.put(PORTS[0] + 0x40, 1 | 4)  # USBCMD_RS | INTE -> deferred xhci_er_reset()
        r.put(PORTS[0] + 0x2000, 0)  # Doorbell 0 (NOOP command)
        r.step(1000)

        sts = r.get(PORTS[0] + 0x44)
        self.assertEqual(sts & 1, 0, f"xHCI failed to run: USBSTS={sts:#x}")
        self.assertEqual(sts & (1 << 12), 0, f"xHCI HCE set: USBSTS={sts:#x}")
        result = struct.unpack("<IIII", r.memread(event, 16))
        self.assertEqual(result[0], command)
        self.assertEqual(result[2] >> 24, 1)
        self.assertEqual((result[3] >> 10) & 0x3f, 33)
        self.assertNotIn(b"xhci_er_reset: DMA memory access failed",
                         r.log_path.read_bytes())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", required=True)
    args, rest = parser.parse_known_args()
    QEMU = args.qemu
    unittest.main(argv=[sys.argv[0], *rest])
