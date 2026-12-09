#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""End-to-end QEMU test for Dual-DSI Tianma NT36532 DSC 1.1 panel + SM8250 DPU DSC <2 2 2>.

Exercises real MDSS GDSC, DISPCC clocks, GCC display AXI gate, 7nm DSI PHY 0+1,
SMMU SID 0x820 translation, TLMM GPIO 69 active-low reset, DSI0+DSI1 command DMA
and Linux 6.12 RDBK0..3 BTA readback, 144 Hz DCS 0xb3=0x00 vs 0x40 transitions,
128-byte VESA DSC 1.1 PPS (736x20, 1472x1840), and SM8250 DPU DSC_0/DSC_1
composite 2944x20 screendump + 2944x1840 widebus layout validation.
"""
from __future__ import annotations

import argparse
import datetime
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parent))
from qce_bam_test_transport import put_json, sha
from test_dsi_host import HostRig, PA, TABLE, SMMU, CB, IOVA, MACHINE

if not __debug__:
    raise SystemExit("Assertions are required; do not use Python -O.")

SCHEMA = "tb371fc-dual-dsi-nt36532-dsc-v1"
EXPECTED_CHECKS = 6

# TLMM GPIO 69 = South tile offset 0x545000 (hw/gpio/qcom-tb371fc-tlmm-map.h)
TLMM_GPIO69_CFG = 0x0f545000
TLMM_GPIO69_INOUT = 0x0f545004

DPU_BASE = 0x0ae00000
IOVA_FB = 0x110000
PA_FB = 0x81100000

FB_WIDTH = 2944
FB_HALF = 1472
FB_HEIGHT = 20  # 1 exact Tianma NT36532 DSC slice height (736x20)
FB_BYTES = FB_WIDTH * FB_HEIGHT * 4  # 235,520 bytes = 58 4KiB pages


def mipi_ecc(b0: int, b1: int, b2: int) -> int:
    d = b0 | (b1 << 8) | (b2 << 16)
    masks = (0x00f12cb7, 0x00f2555b, 0x00749a6d, 0x00b8e38e, 0x00df03f0, 0x00effc00)
    ecc = 0
    for i, m in enumerate(masks):
        ecc |= (bin(d & m).count("1") & 1) << i
    return ecc


def dsi_crc16(data: bytes) -> int:
    crc = 0xffff
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0x8408 if (crc & 1) else 0)
    return crc


def build_tianma_pps(pic_w: int = 1472, slice_w: int = 736) -> bytes:
    pps = bytearray(128)
    pps[0] = 0x11  # VESA DSC 1.1
    pps[3] = (8 << 4) | 9  # 8 bpc, linebuf_depth = 9
    pps[4] = (1 << 5) | (1 << 4)  # block_pred_enable=1, convert_rgb=1
    pps[5] = 0x80  # 8.0 bpp in 6.4 fixed point
    pps[6:8] = (1840).to_bytes(2, "big")
    pps[8:10] = pic_w.to_bytes(2, "big")
    pps[10:12] = (20).to_bytes(2, "big")
    pps[12:14] = slice_w.to_bytes(2, "big")
    pps[14:16] = slice_w.to_bytes(2, "big")  # chunk_size = slice_w @ 8 bpp
    return bytes(pps)


class CombinedDisplayRig(HostRig):
    """Extends HostRig with opt-in nt36532-panel-reference and dpu-dsc-reference."""

    def __init__(self, args, directory, *, machine_extra: str = "",
                 extra_globals: tuple[str, ...] = ()):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=False)
        self.sockets = Path(tempfile.mkdtemp(prefix="dsc-"))
        self.process, self.peers, self.closed = None, {}, False
        self.expected_failure, self.expected_exit = False, 0
        self.request_id = self.clock_ns = 0
        self.count = dict(qom_get=0, qom_set=0, qtest=0, memory=0,
                          device_mmio=0, ram=0, cont=0,
                          host_mmio_writes=0, packet_ram_writes=0)
        self.events, self.irq_events, self.waits = [], [], []
        self.irq, self.intercepted = {0: False}, False
        self.logs = {n: (self.directory / n).open("wb")
                     for n in ("qemu.stdout", "qemu.stderr")}
        self.protocol = (self.directory / "protocol.jsonl").open("w")
        machine = MACHINE + machine_extra
        command = [
            str(args.qemu), "-machine", machine,
            "-accel", "qtest", "-m", "128M", "-smp", "8", "-S",
            "-display", "none", "-monitor", "none",
            "-serial", "null", "-serial", "null",
            "-d", "unimp,guest_errors,invalid_mem",
            "-qmp", f"unix:{self.sockets}/m,server=on,wait=off",
            "-qtest", f"unix:{self.sockets}/t,server=on,wait=off",
            "-qtest-log", str(self.directory / "qtest-server.log"),
        ]
        for prop in ("qcom-mdss-gdsc.enabled-reference=on",
                     "qcom-sm8250-dispcc.enabled-reference=on",
                     "qcom-sm8250-mdss-ubwc.enabled-reference=on"):
            command += ["-global", prop]
        for prop in extra_globals:
            command += ["-global", prop]
        self.command_line = command
        put_json(self.directory / "command.json", command)
        try:
            self.process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL,
                stdout=self.logs["qemu.stdout"],
                stderr=self.logs["qemu.stderr"],
            )
            self.peers["qmp"] = self.connect("m", "qmp")
            greeting = json.loads(self.peers["qmp"].receive())
            assert "QMP" in greeting
            self.monitor("qmp_capabilities")
            self.peers["qtest"] = self.connect("t", "qtest")
            self.monitor("cont")
        except BaseException:
            self.close()
            raise

    def qom(self, path: str, prop: str):
        return self.monitor("qom-get", {"path": path, "property": prop})

    def write_ram_chunked(self, addr: int, data: bytes, chunk: int = 16384) -> None:
        for off in range(0, len(data), chunk):
            self.write_ram(addr + off, data[off:off + chunk])

    def map_smmu_display_and_fb(self) -> None:
        self.put(TABLE, (TABLE + 0x1000) | 3, "q")
        self.put(TABLE + 0x1000, (TABLE + 0x2000) | 3, "q")
        self.put(TABLE + 0x2000 + (IOVA >> 12) * 8, PA | 0x443, "q")
        pages = (FB_BYTES + 4095) // 4096
        for n in range(pages):
            self.put(TABLE + 0x2000 + ((IOVA_FB >> 12) + n) * 8,
                     (PA_FB + n * 4096) | 0x443, "q")
        self.put(SMMU + 0x1000, 1 << 16)
        self.put(SMMU + 0x1800, 1)
        self.put(CB + 0x10, 5 | (7 << 15))
        self.put(CB + 0x30, 25 | (1 << 23))
        self.put(CB + 0x20, TABLE | (0x42 << 48), "q")
        self.put(CB + 0x38, 0xff)
        self.put(CB, 0x1067)
        self.put(SMMU + 0x800, 0x80000820)
        self.put(SMMU + 0xc00, 0)
        self.put(SMMU, 0x200436)

    def send_dsi(self, bank: int, pkt: bytes, step_ns: int = 200_000) -> int:
        assert (len(pkt) & 3) == 0
        self.hwrite(bank, 0x110, 0x01110101)
        self.trigger(bank, pkt, IOVA)
        self.step(step_ns)
        return self.hread(bank, 0x110)

    def unpack_rdbk(self, bank: int, rx_bytes: int) -> bytes:
        cnt = (rx_bytes + 3) >> 2
        out = bytearray()
        for i in range(cnt - 1, -1, -1):
            w = self.hread(bank, 0x06c + i * 4)
            out.extend(w.to_bytes(4, "big"))
        return bytes(out)

    def dpu_w(self, off: int, val: int) -> None:
        self.put(DPU_BASE + off, val)

    def dpu_r(self, off: int) -> int:
        return self.get(DPU_BASE + off)

    def program_dsc_block(self, idx: int, lm: int, pic_w: int, pic_h: int,
                          slice_w: int = 736, slice_h: int = 20) -> None:
        base = 0x81000 + idx * 0x400
        enc = (((slice_w + 2) % 3) << 18) | (0x80 << 8) | (1 << 7) | (9 << 3) | (1 << 1) | 8
        self.dpu_w(base + 0x000, 0x5)  # DSC_MODE_SPLIT_PANEL | DSC_MODE_VIDEO
        self.dpu_w(base + 0x004, enc)
        self.dpu_w(base + 0x008, (pic_w << 16) | pic_h)
        self.dpu_w(base + 0x00c, (slice_w << 16) | slice_h)
        self.dpu_w(base + 0x010, slice_w << 16)
        self.dpu_w(base + 0x014, (512 << 16) | 512)
        self.dpu_w(base + 0x034, 8192)
        self.dpu_w(0x82800 + idx * 4, lm)

    def program_intf(self, base: int, active_w: int, height: int,
                     lm: int, cfg2: int) -> int:
        ht = active_w + 273
        vt = height + 210
        h0 = 72
        h1 = h0 + active_w - 1
        self.dpu_w(base + 0x008, (ht << 16) | 12)
        self.dpu_w(base + 0x00c, ht * vt)
        self.dpu_w(base + 0x014, 2 * ht)
        self.dpu_w(base + 0x01c, 184 * ht)
        self.dpu_w(base + 0x024, (184 + height) * ht - 1)
        self.dpu_w(base + 0x03c, (h1 << 16) | h0)
        self.dpu_w(base + 0x060, cfg2)
        if cfg2 & (1 << 4):
            self.dpu_w(base + 0x064, (h1 << 16) | h0)
        self.dpu_w(base + 0x090, 0x213f)
        self.dpu_w(base + 0x0a8, 3)
        self.dpu_w(base + 0x25c, lm)
        return ht * vt

    def screendump_rgb(self, name: str, exp_w: int, exp_h: int) -> bytes:
        path = self.directory / f"{name}.ppm"
        self.monitor("screendump", {
            "filename": str(path), "format": "ppm",
            "device": "dpu-linear", "head": 0,
        })
        with path.open("rb") as f:
            assert f.readline().strip() == b"P6"
            line = f.readline()
            while line.startswith(b"#"):
                line = f.readline()
            assert tuple(map(int, line.split())) == (exp_w, exp_h)
            assert f.readline().strip() == b"255"
            data = f.read()
        assert len(data) == exp_w * exp_h * 3
        return data


def expect_cli_error(qemu: str, machine: str, globals_: tuple[str, ...], needle: str) -> dict:
    cmd = [qemu, "-M", machine, "-accel", "qtest", "-m", "128M", "-S",
           "-display", "none", "-serial", "null", "-monitor", "none"]
    for g in globals_:
        cmd += ["-global", g]
    res = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15)
    assert res.returncode != 0, f"Expected failure for {machine}"
    assert needle in res.stderr, f"Missing {needle!r} in:\n{res.stderr}"
    return {"machine": machine, "exit_code": res.returncode, "matched": needle}


def run_all(args, out: Path) -> dict:
    qemu_sha = sha(args.qemu)
    checks: list[dict] = []

    def record(name: str, **details) -> None:
        checks.append({"name": name, "passed": True, **details})

    # Gate 1: CLI opt-in dependency rejections
    cli_rej = [
        expect_cli_error(
            args.qemu,
            MACHINE + ",nt36532-panel-reference=on",
            (),
            "nt36532-panel-reference requires dsi-host-reference=on",
        ),
        expect_cli_error(
            args.qemu,
            MACHINE,
            ("qcom-sm8250-dpu-linear.dsc-reference=on",),
            "dsc-reference requires enabled-reference=on",
        ),
    ]
    record("cli-rejects-panel-without-dsi-host-and-dsc-without-dpu-enabled",
           rejected=cli_rej)

    # Gate 2: Default DPU linear (DPV1) still rejects DSC register holes and CTL_DSC_ACTIVE
    r_lin = CombinedDisplayRig(
        args, out / "dpu-linear-default",
        extra_globals=("qcom-sm8250-dpu-linear.enabled-reference=on",),
    )
    try:
        r_lin.power()
        r_lin.clocks()
        r_lin.configure_mdss()
        assert r_lin.qom("/machine/dpu-linear", "dsc-active") is False
        assert r_lin.qom("/machine/dpu-linear", "dsc-bitstream-encoded") is False
        before = r_lin.stderr()
        r_lin.dpu_r(0x81000)
        assert "Invalid read" in r_lin.stderr()[len(before):]
        before = r_lin.stderr()
        r_lin.dpu_w(0x20e8, 3)
        assert "unsupported" in r_lin.stderr()[len(before):]
        record("default-dpu-linear-dpv1-preserves-dsc-holes-and-rejections")
    finally:
        r_lin.close()

    # Gates 3..6: Combined Dual-DSI Tianma NT36532 + DPU DSC <2 2 2>
    r = CombinedDisplayRig(
        args, out / "combined-nt36532-dsc",
        machine_extra=",dsi-host-reference=on,nt36532-panel-reference=on,dpu-dsc-reference=on",
    )
    try:
        r.supply()
        r.map_smmu_display_and_fb()
        for bank in range(2):
            r.configure_host(bank)

        assert r.qom("/machine/dsi-panel-nt36532", "panel-variant") == "tianma-nt36532-synthetic"
        assert r.qom("/machine/dsi-panel-nt36532", "reference-identity") == 0x4E543533
        assert r.qom("/machine/dsi-panel-nt36532", "synthetic-reference-only") is True
        assert r.qom("/machine/dsi-panel-nt36532", "physical-otp-captured") is False
        assert r.qom("/machine/dsi-panel-nt36532", "optical-output-modeled") is False

        # Gate 3: TLMM GPIO 69 active-low reset blocks BTA -> real timeout; release enables DCS ID read
        r.put(TLMM_GPIO69_INOUT, 0)       # output LOW
        r.put(TLMM_GPIO69_CFG, 0x200)     # OE=1 -> active-low reset asserted
        assert r.qom("/machine/dsi-panel-nt36532", "reset-asserted") is True
        assert r.qom("/machine/dsi-panel-nt36532", "hardware-resets") == 1

        rd_da = bytes((0xda, 0x00, 0x06, 0xa0))
        r.send_dsi(0, rd_da, step_ns=200_000)
        assert r.observe(0)["bta-timeouts"] == 1
        assert r.qom("/machine/dsi-panel-nt36532", "bta-responses") == 0
        r.clear(0)

        # Release reset (GPIO 69 HIGH)
        r.put(TLMM_GPIO69_INOUT, 2)       # output HIGH
        assert r.qom("/machine/dsi-panel-nt36532", "reset-asserted") is False

        ids = []
        for reg, exp in ((0xda, 0x04), (0xdb, 0x36), (0xdc, 0x32)):
            intr = r.send_dsi(0, bytes((reg, 0x00, 0x06, 0xa0)))
            assert (intr & ((1 << 0) | (1 << 20))) == ((1 << 0) | (1 << 20)), hex(intr)
            pkt = r.unpack_rdbk(0, 4)
            assert pkt[0] == 0x21 and pkt[1] == exp and pkt[2] == 0
            assert pkt[3] == mipi_ecc(pkt[0], pkt[1], pkt[2])
            ids.append(pkt[1])
        assert r.observe(0)["bta-timeouts"] == 1
        assert r.qom("/machine/dsi-panel-nt36532", "bta-responses") == 3
        record("tlmm-gpio69-active-low-reset-and-dcs-id-bta-readback",
               synthetic_ids=[hex(x) for x in ids])

        # Gate 4: Tianma NT36532 init, 144 Hz 0xb3=0x00 vs 0x40, Novatek page long read, dual-DSI DSC 1.1 PPS
        for pkt in (
            bytes((0x11, 0x00, 0x05, 0x80)),  # SLPOUT
            bytes((0x35, 0x00, 0x15, 0x80)),  # TEON
            bytes((0x29, 0x00, 0x05, 0x80)),  # DISPON
            bytes((0xb3, 0x00, 0x15, 0x80)),  # 144 Hz
        ):
            r.send_dsi(0, pkt)
        assert r.qom("/machine/dsi-panel-nt36532", "sleep-out") is True
        assert r.qom("/machine/dsi-panel-nt36532", "te-enabled") is True
        assert r.qom("/machine/dsi-panel-nt36532", "display-on") is True
        assert r.qom("/machine/dsi-panel-nt36532", "high-refresh-144hz") is True

        r.send_dsi(0, bytes((0x0a, 0x00, 0x06, 0xa0)))
        assert r.unpack_rdbk(0, 4)[1] == 0x1c
        r.send_dsi(0, bytes((0xb3, 0x00, 0x06, 0xa0)))
        assert r.unpack_rdbk(0, 4)[1] == 0x00

        # Toggle 30/60/120 Hz (0xb3=0x40) and back to 144 Hz (0xb3=0x00)
        r.send_dsi(0, bytes((0xb3, 0x40, 0x15, 0x80)))
        assert r.qom("/machine/dsi-panel-nt36532", "high-refresh-144hz") is False
        r.send_dsi(0, bytes((0xb3, 0x00, 0x15, 0x80)))
        assert r.qom("/machine/dsi-panel-nt36532", "high-refresh-144hz") is True

        # Novatek page 0x20 4-byte long read response across RDBK2..0 + CRC16
        for pkt in (
            bytes((0xff, 0x20, 0x15, 0x80)),
            bytes((0x10, 0x12, 0x15, 0x80)),
            bytes((0x11, 0x34, 0x15, 0x80)),
            bytes((0x12, 0x56, 0x15, 0x80)),
            bytes((0x13, 0x78, 0x15, 0x80)),
            bytes((0x04, 0x00, 0x37, 0x80)),  # SET_MAX_RETURN_PACKET_SIZE=4
        ):
            r.send_dsi(0, pkt)
        r.send_dsi(0, bytes((0x10, 0x00, 0x06, 0xa0)))
        long_rx = r.unpack_rdbk(0, 10)
        assert long_rx[0:3] == bytes((0x1c, 4, 0))
        assert long_rx[3] == mipi_ecc(long_rx[0], long_rx[1], long_rx[2])
        assert long_rx[4:8] == bytes((0x12, 0x34, 0x56, 0x78))
        assert int.from_bytes(long_rx[8:10], "little") == dsi_crc16(long_rx[4:8])
        r.send_dsi(0, bytes((0xff, 0x10, 0x15, 0x80)))

        # Dual-DSI VESA DSC 1.1 PPS (736x20, 1472x1840) on BOTH DSI0 and DSI1
        pps_pkt = bytes((128, 0, 0x0a, 0xc0)) + build_tianma_pps(1472, 736)
        comp_on = bytes((0x01, 0x00, 0x07, 0x80))
        for bank in range(2):
            r.send_dsi(bank, comp_on)
            r.send_dsi(bank, pps_pkt)
        assert r.qom("/machine/dsi-panel-nt36532", "dsc-enabled") is True
        assert r.qom("/machine/dsi-panel-nt36532", "pps-tianma-valid") is True
        assert r.qom("/machine/dsi-panel-nt36532", "dual-link-synced") is True
        assert r.qom("/machine/dsi-panel-nt36532", "pps-updates") == 2
        assert r.qom("/machine/dsi-panel-nt36532", "pps-slice-width") == 736
        assert r.qom("/machine/dsi-panel-nt36532", "pps-slice-height") == 20
        assert r.qom("/machine/dsi-panel-nt36532", "pps-pic-width") == 1472
        assert r.qom("/machine/dsi-panel-nt36532", "pps-pic-height") == 1840
        record("dual-dsi-tianma-nt36532-144hz-0xb3-and-dsc-1-1-pps-synced",
               link0_packets=r.qom("/machine/dsi-panel-nt36532", "link0-packets"),
               link1_packets=r.qom("/machine/dsi-panel-nt36532", "link1-packets"))

        # Gate 5: SM8250 DPU DSC_0/DSC_1 <2 2 2> 2944x20 pixel-exact composite screendump
        raw_src = bytearray()
        exp_rgb = bytearray()
        for y in range(FB_HEIGHT):
            for x in range(FB_WIDTH):
                green = (x * 5 + y * 13) & 255
                blue = (x * 7 + y * 3) & 255
                red = ((0xc0 if x >= FB_HALF else 0x30) ^ ((x + y * 11) & 0x3f)) & 255
                raw_src.extend((green, blue, red, 255))
                exp_rgb.extend((red, green, blue))
        r.write_ram_chunked(PA_FB, bytes(raw_src))

        # Split-display, LM0/LM1 (1472x20 each), PP0/PP1 DSC, DSC_0/DSC_1 (736x20), INTF1/2 (491 pclk)
        r.dpu_w(0x12f4, 1)
        size = (FB_HEIGHT << 16) | FB_HALF
        stride = FB_WIDTH * 4
        for off, val in (
            (0x000, size), (0x00c, size), (0x014, IOVA_FB), (0x018, IOVA_FB),
            (0x024, stride * 0x10001), (0x030, 0x237ff), (0x034, 0x03020100),
            (0x160, size), (0x164, FB_HALF), (0x168, FB_HALF), (0x16c, size),
            (0x170, 3), (0x174, 0x237ff), (0x178, 0x03020100),
        ):
            r.dpu_w(0x25000 + off, val)
        for idx in range(2):
            r.dpu_w(0x2000 + idx * 4, (1 << 24) | (2 << 18))
            r.dpu_w(0x2070 + idx * 4, 2 << 8)
            lm = 0x45000 + idx * 0x1000
            for off, val in ((0, 2 | (idx << 31)), (4, size),
                             (0x20, 0x100), (0x24, 0xff0000)):
                r.dpu_w(lm + off, val)
            pp = 0x71000 + idx * 0x800
            r.dpu_w(pp + 0x0a0, 1)         # PP_DSC_MODE
            r.dpu_w(pp + 0x0c8, 1 << 18)   # PP_DCE_DATA_OUT_SWAP
            r.program_dsc_block(idx, idx, FB_HALF, FB_HEIGHT, 736, 20)
            frame_pixels = r.program_intf(0x6b800 + idx * 0x800, 491, FB_HEIGHT,
                                          idx, (1 << 4) | (1 << 12))
        r.dpu_w(0x20e8, 0x3)  # CTL_DSC_ACTIVE
        r.dpu_w(0x2104, 0x3)  # CTL_DSC_FLUSH
        r.dpu_w(0x20f4, 0x6)  # CTL_INTF_ACTIVE
        r.dpu_w(0x2110, 0x6)  # CTL_INTF_FLUSH
        r.dpu_w(0x2018, (1 << 11) | (1 << 6) | (1 << 7) | (1 << 17) | (1 << 22) | (1 << 31))
        r.dpu_w(0x201c, 1)
        r.dpu_w(0x6b800, 1)
        r.dpu_w(0x6c000, 1)

        frame_ns = (frame_pixels * 1_000_000_000 + 19_199_999) // 19_200_000
        r.step(frame_ns)

        assert r.qom("/machine/dpu-linear", "frames-rendered") == 1
        assert r.qom("/machine/dpu-linear", "underruns") == 0
        assert r.qom("/machine/dpu-linear", "has-complete-frame") is True
        assert r.qom("/machine/dpu-linear", "frame-width") == FB_WIDTH
        assert r.qom("/machine/dpu-linear", "frame-height") == FB_HEIGHT
        assert r.qom("/machine/dpu-linear", "dsc-active") is True
        assert r.qom("/machine/dpu-linear", "dsc-bitstream-encoded") is False
        assert r.qom("/machine/dpu-linear", "dsc-slice-width") == 736
        assert r.qom("/machine/dpu-linear", "dsc-slice-height") == 20
        assert r.qom("/machine/dpu-linear", "dsc-bpp-x16") == 0x80
        assert r.qom("/machine/dpu-linear", "dsc-chunk-size") == 736

        dumped = r.screendump_rgb("tianma-dsc-2944x20", FB_WIDTH, FB_HEIGHT)
        assert dumped == bytes(exp_rgb), "Composite 2944x20 DSC screendump pixel mismatch"
        record("dpu-dsc-2944x20-composite-screendump-pixel-exact",
               width=FB_WIDTH, height=FB_HEIGHT, rgb_bytes=len(dumped),
               compressed_intf_pclk=491)

        # Gate 6: Reprogram full 2944x1840 widebus (246 pclk) + negative DSC mux/mask guards
        # Disable right-half INTF_2 before left-half INTF_1 so the transient
        # single-interface state never leaves only the right mixer active.
        r.dpu_w(0x6c000, 0)
        r.dpu_w(0x6b800, 0)
        full_size = (1840 << 16) | 1472
        for idx in range(2):
            r.dpu_w(0x45004 + idx * 0x1000, full_size)
            r.program_dsc_block(idx, idx, 1472, 1840, 736, 20)
            r.program_intf(0x6b800 + idx * 0x800, 246, 1840, idx,
                           (1 << 0) | (1 << 4) | (1 << 12))
        r.dpu_w(0x2104, 0x3)  # CTL_DSC_FLUSH
        r.dpu_w(0x2110, 0x6)  # CTL_INTF_FLUSH
        r.dpu_w(0x2018, (1 << 6) | (1 << 7) | (1 << 17) | (1 << 22) | (1 << 31))
        r.dpu_w(0x6b800, 1)
        r.dpu_w(0x6c000, 1)
        r.step(100_000)
        err = r.qom("/machine/dpu-linear", "last-error")
        assert err == "", repr(err)
        assert r.qom("/machine/dpu-linear", "dsc-active") is True
        assert r.qom("/machine/dpu-linear", "dsc-slice-width") == 736
        assert r.qom("/machine/dpu-linear", "dsc-slice-height") == 20
        assert r.dpu_r(0x6b8b0) == 3 and r.dpu_r(0x6c0b0) == 3
        r.dpu_w(0x6c000, 0)
        r.dpu_w(0x6b800, 0)

        before = r.stderr()
        r.dpu_w(0x82800, 7)  # invalid pingpong mux
        assert "invalid DSC pingpong mux" in r.stderr()[len(before):]
        before = r.stderr()
        r.dpu_w(0x20e8, 0x10)  # invalid DSC_4 bit
        assert "invalid SM8250 DSC bitmask" in r.stderr()[len(before):]
        record("dpu-dsc-2944x1840-widebus-246-pclk-and-negative-guards")
    finally:
        r.close()

    assert sha(args.qemu) == qemu_sha
    assert len(checks) == EXPECTED_CHECKS
    return {
        "schema": SCHEMA,
        "passed": True,
        "check_count": len(checks),
        "checks": checks,
        "qemu_sha256": qemu_sha,
        "binary_unchanged": True,
        "synthetic_reference_only": True,
        "physical_otp_captured": False,
        "optical_output_modeled": False,
        "dsc_bitstream_encoded": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    report: dict = {
        "schema": SCHEMA,
        "passed": False,
        "started_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "checks": [],
    }
    try:
        report.update(run_all(args, out))
    except BaseException:
        report["passed"] = False
        report["failure"] = traceback.format_exc()
    report["elapsed_seconds"] = round(time.monotonic() - started, 6)
    report["check_count"] = len(report["checks"])
    put_json(out / "result.json", report)
    print(json.dumps({k: report.get(k) for k in ("passed", "check_count", "elapsed_seconds", "failure")}), flush=True)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
