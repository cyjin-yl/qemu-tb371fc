#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""AArch64 bare-metal TCG and VMState gate for Lenovo TB371FC Keyboard Cover I2C-HID on SE13."""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import time
import traceback

if not __debug__:
    raise SystemExit("Acceptance requires assertions; do not use Python -O.")

SCHEMA = "tb371fc-kbd-hid-reference-v1"
EXPECTED_CHECKS = 8
GENI_KBD_PROFILE_ID = 0x47493239
GENI_EMPTY_PROFILE_ID = 0x47493232
GENI_LEGACY_PROFILE_ID = 0x47493231
KBD_PROFILE_ID = 0x4B424448  # "KBDH"
KBD_VENDOR_ID = 0x17EF
KBD_PRODUCT_ID = 0x6175
KBD_VERSION_ID = 0x0100
KBD_HID_DESC_LEN = 30
KBD_REPORT_DESC_LEN = 65
KBD_INPUT_LEN = 11

EXPECTED_REPORT_DESC = bytes([
    0x05, 0x01, 0x09, 0x06, 0xA1, 0x01, 0x85, 0x01,
    0x05, 0x07, 0x19, 0xE0, 0x29, 0xE7, 0x15, 0x00,
    0x25, 0x01, 0x75, 0x01, 0x95, 0x08, 0x81, 0x02,
    0x95, 0x01, 0x75, 0x08, 0x81, 0x01, 0x95, 0x05,
    0x75, 0x01, 0x05, 0x08, 0x19, 0x01, 0x29, 0x05,
    0x91, 0x02, 0x95, 0x01, 0x75, 0x03, 0x91, 0x01,
    0x95, 0x06, 0x75, 0x08, 0x15, 0x00, 0x25, 0x65,
    0x05, 0x07, 0x19, 0x00, 0x29, 0x65, 0x81, 0x00,
    0xC0,
])

MAILBOX_ADDR = 0x81000000
HID_DESC_BUF = 0x81000100
RPT_DESC_BUF = 0x81000200
RESET_SENTINEL_BUF = 0x81000300
GET_REPORT_BUF = 0x81000320
INJECTED_RPT1_BUF = 0x81000340
MIGRATED_RPT2_BUF = 0x81000360
ENTRY_ADDR = 0x80200000

COMMON_GENI_SE13_ASM = r"""
geni_se13_init:
    /* Enable GCC wrap1_s5 + wrap_1_m_ahb + wrap_1_s_ahb votes at 0x00152008 */
    movz x18, #0x2008
    movk x18, #0x0015, lsl #16
    ldr w0, [x18]
    movz w1, #0x0830, lsl #16
    orr w0, w0, w1
    str w0, [x18]
    dsb sy

    /* Configure GENI SE13 (x19 = 0x00a94000) in FIFO mode */
    mov w0, #0x7f
    str w0, [x19, #0x028]
    mov w0, #0x0f
    str w0, [x19, #0xe30]
    mov w0, #0x7f
    str w0, [x19, #0x024]
    mov w0, #0x01
    str w0, [x19, #0x020]
    mov w0, #0x0f
    str w0, [x19, #0xe1c]
    str wzr, [x19, #0x258]
    str wzr, [x19, #0xe18]
    mov w0, #8
    str w0, [x19, #0x810]
    mov w0, #16
    str w0, [x19, #0x814]
    movz w0, #0x007f
    movk w0, #0x7fc0, lsl #16
    str w0, [x19, #0x614]
    movz w0, #0x3e3f
    movk w0, #0x0300, lsl #16
    str w0, [x19, #0x644]
    movz w0, #0xf8fe
    movk w0, #0x0007, lsl #16
    str w0, [x19, #0x260]
    str w0, [x19, #0x284]
    movz w0, #0xfefe
    movk w0, #0x000f, lsl #16
    str w0, [x19, #0x264]
    str w0, [x19, #0x288]
    str wzr, [x19, #0x254]
    str wzr, [x19, #0x07c]
    mov w0, #0x11
    str w0, [x19, #0x048]
    movz w0, #0x2412
    movk w0, #0x0030, lsl #16
    str w0, [x19, #0x278]
    mvn w0, wzr
    str w0, [x19, #0x618]
    dsb sy
    ret

/*
 * geni_txrx(w0=addr, w1=opcode, w2=tx_len, w3=rx_len, w4=tx_w0, w5=tx_w1, x6=rx_dst)
 * Returns w0 = post-drain M_IRQ_STATUS (0x1 = M_DONE, 0x408 = FAILURE|NACK).
 */
geni_txrx:
    mvn w7, wzr
    str w7, [x19, #0x618]
    str w2, [x19, #0x26c]
    str w3, [x19, #0x270]
    lsl w7, w1, #27
    lsl w8, w0, #9
    orr w7, w7, w8
    str w7, [x19, #0x600]
    dsb sy

    /* Immediate address-phase error check */
    ldr w7, [x19, #0x610]
    movz w8, #0x043c
    tst w7, w8
    b.ne 9f

    cbz w2, 1f
    str w4, [x19, #0x700]
    cmp w2, #4
    b.le 1f
    str w5, [x19, #0x700]
1:  dsb sy

2:  cbz w3, 4f
3:  ldr w9, [x19, #0x804]
    and w9, w9, #0x0fffffff
    cbz w9, 4f
    ldr w10, [x19, #0x780]
    str w10, [x6], #4
    b 3b

4:  ldr w7, [x19, #0x610]
    movz w8, #0x043d
    tst w7, w8
    b.eq 2b

    /* Final RX FIFO drain */
    cbz w3, 9f
5:  ldr w9, [x19, #0x804]
    and w9, w9, #0x0fffffff
    cbz w9, 6f
    ldr w10, [x19, #0x780]
    str w10, [x6], #4
    b 5b

6:  /* Re-read M_IRQ_STATUS after RX FIFO drain clears M_RX_LAST / M_RX_WM */
    ldr w7, [x19, #0x610]

9:  mvn w8, wzr
    str w8, [x19, #0x618]
    dsb sy
    mov w0, w7
    ret
"""

EMPTY_PROBE_ASM = r"""
.section .text
.global _start
_start:
    msr daifset, #15
    movz x19, #0x4000
    movk x19, #0x00a9, lsl #16
    movz x20, #0x0000
    movk x20, #0x8100, lsl #16
    bl geni_se13_init

    /* Probe 0x60 read 2 bytes -> expect NACK (0x408) on empty bus */
    mov w0, #0x60
    mov w1, #2
    mov w2, #0
    mov w3, #2
    mov w4, #0
    mov w5, #0
    add x6, x20, #0x100
    bl geni_txrx
    str w0, [x20, #4]

    movz w9, #0x4d50
    movk w9, #0x454d, lsl #16
    dsb sy
    str w9, [x20, #0]
    dsb sy
1:  wfi
    b 1b
""" + COMMON_GENI_SE13_ASM

FULL_KBD_ASM = r"""
.section .text
.global _start
_start:
    msr daifset, #15
    /* x19 = GENI SE13 (0x00a94000), x20 = MAILBOX (0x81000000) */
    movz x19, #0x4000
    movk x19, #0x00a9, lsl #16
    movz x20, #0x0000
    movk x20, #0x8100, lsl #16
    /* x21 = GPIO114 reset (0x0f972000), x22 = GPIO108 wake (0x0f96c000), x23 = GPIO110 irq (0x0f96e000) */
    movz x21, #0x2000
    movk x21, #0x0f97, lsl #16
    movz x22, #0xc000
    movk x22, #0x0f96, lsl #16
    movz x23, #0xe000
    movk x23, #0x0f96, lsl #16

    bl geni_se13_init

    /* Configure TLMM GPIO110 as input + active-low level IRQ (0x71) */
    str wzr, [x23, #0]
    mov w0, #0x71
    str w0, [x23, #8]
    str wzr, [x23, #12]
    dsb sy

    /* Result cursor x24 starts at MAILBOX + 0x10 */
    add x24, x20, #0x10

    /* --- Section A: GPIO sequencing gate --- */
    /* A0: both reset=0, wake=0 -> 0x60 NACK (0x408) */
    mov w0, #0x60
    mov w1, #3
    mov w2, #2
    mov w3, #30
    mov w4, #0x0001
    mov w5, #0
    add x6, x20, #0x100
    bl geni_txrx
    str w0, [x24], #4

    /* A1: drive GPIO114 HIGH (deassert reset), wake still LOW -> 0x60 still NACK (0x408) */
    mov w0, #2
    str w0, [x21, #4]
    mov w0, #0x200
    str w0, [x21, #0]
    dsb sy
    mov w0, #0x60
    mov w1, #3
    mov w2, #2
    mov w3, #30
    mov w4, #0x0001
    mov w5, #0
    add x6, x20, #0x100
    bl geni_txrx
    str w0, [x24], #4

    /* A2: drive GPIO108 HIGH (wake) -> MCU ready! Record GPIO110 idle level & status */
    mov w0, #2
    str w0, [x22, #4]
    mov w0, #0x200
    str w0, [x22, #0]
    dsb sy
    ldr w0, [x23, #4]
    and w0, w0, #1
    str w0, [x24], #4
    ldr w0, [x23, #12]
    str w0, [x24], #4

    /* A3: unmapped 0x61 still NACKs (0x408) */
    mov w0, #0x61
    mov w1, #2
    mov w2, #0
    mov w3, #2
    mov w4, #0
    mov w5, #0
    add x6, x20, #0x100
    bl geni_txrx
    str w0, [x24], #4

    /* --- Section B: Read 30-byte HID descriptor (0x0001) & 65-byte Report descriptor (0x0002) --- */
    /* B0: HID Descriptor -> HID_DESC_BUF (0x81000100) */
    mov w0, #0x60
    mov w1, #3
    mov w2, #2
    mov w3, #30
    mov w4, #0x0001
    mov w5, #0
    add x6, x20, #0x100
    bl geni_txrx
    str w0, [x24], #4

    /* B1: Report Descriptor (65 bytes, crosses 64-byte FIFO!) -> RPT_DESC_BUF (0x81000200) */
    mov w0, #0x60
    mov w1, #3
    mov w2, #2
    mov w3, #65
    mov w4, #0x0002
    mov w5, #0
    add x6, x20, #0x200
    bl geni_txrx
    str w0, [x24], #4

    /* --- Section C: RESET cmd -> active-low INT -> read 2B sentinel -> SET_POWER & LEDs --- */
    /* C0: Write RESET command [05, 00, 00, 01] */
    mov w0, #0x60
    mov w1, #1
    mov w2, #4
    mov w3, #0
    movz w4, #0x0005
    movk w4, #0x0100, lsl #16
    mov w5, #0
    mov x6, #0
    bl geni_txrx
    str w0, [x24], #4

    /* C1: Observe TLMM GPIO110 level (expect 0 = active-low) & intr_status (expect 1) */
    ldr w0, [x23, #4]
    and w0, w0, #1
    str w0, [x24], #4
    ldr w0, [x23, #12]
    str w0, [x24], #4

    /* C2: Read 2-byte RESET completion sentinel -> RESET_SENTINEL_BUF (0x81000300) */
    mov w0, #0x60
    mov w1, #2
    mov w2, #0
    mov w3, #2
    mov w4, #0
    mov w5, #0
    add x6, x20, #0x300
    bl geni_txrx
    str w0, [x24], #4

    /* C3: Clear intr_status (write 0) and observe GPIO110 idle HIGH (1) & intr_status (0) */
    str wzr, [x23, #12]
    dsb sy
    ldr w0, [x23, #4]
    and w0, w0, #1
    str w0, [x24], #4
    ldr w0, [x23, #12]
    str w0, [x24], #4

    /* C4: SET_POWER SLEEP [05, 00, 01, 08], then SET_POWER ON [05, 00, 00, 08] */
    mov w0, #0x60
    mov w1, #1
    mov w2, #4
    mov w3, #0
    movz w4, #0x0005
    movk w4, #0x0801, lsl #16
    mov w5, #0
    mov x6, #0
    bl geni_txrx
    str w0, [x24], #4

    mov w0, #0x60
    mov w1, #1
    mov w2, #4
    mov w3, #0
    movz w4, #0x0005
    movk w4, #0x0800, lsl #16
    mov w5, #0
    mov x6, #0
    bl geni_txrx
    str w0, [x24], #4

    /* C5: Write Output Report LED mask=0x03 [04, 00, 04, 00, 01, 03] */
    mov w0, #0x60
    mov w1, #1
    mov w2, #6
    mov w3, #0
    movz w4, #0x0004
    movk w4, #0x0004, lsl #16
    movz w5, #0x0301
    mov x6, #0
    bl geni_txrx
    str w0, [x24], #4

    /* C6: GET_REPORT command [05, 00, 11, 02] + read 11B from wDataRegister */
    mov w0, #0x60
    mov w1, #3
    mov w2, #4
    mov w3, #11
    movz w4, #0x0005
    movk w4, #0x0211, lsl #16
    mov w5, #0
    add x6, x20, #0x320
    bl geni_txrx
    str w0, [x24], #4

    /* Signal Phase 1 complete (magic 0x4b424431), wait for host key injection */
    movz w9, #0x4431
    movk w9, #0x4b42, lsl #16
    dsb sy
    str w9, [x20, #0]
    dsb sy
10: ldr w0, [x20, #4]
    cbnz w0, 100f
    yield
    b 10b
100: dsb sy

    /* --- Phase 2: Observe injected key report INT on GPIO110 & read 11 bytes --- */
    ldr w0, [x23, #4]
    and w0, w0, #1
    str w0, [x24], #4
    ldr w0, [x23, #12]
    str w0, [x24], #4

    mov w0, #0x60
    mov w1, #2
    mov w2, #0
    mov w3, #11
    mov w4, #0
    mov w5, #0
    add x6, x20, #0x340
    bl geni_txrx
    str w0, [x24], #4

    str wzr, [x23, #12]
    dsb sy
    ldr w0, [x23, #4]
    and w0, w0, #1
    str w0, [x24], #4
    ldr w0, [x23, #12]
    str w0, [x24], #4

    /* Signal Phase 2 complete (magic 0x4b424432), wait for host detach */
    movz w9, #0x4432
    movk w9, #0x4b42, lsl #16
    dsb sy
    str w9, [x20, #0]
    dsb sy
11: ldr w0, [x20, #8]
    cbnz w0, 110f
    yield
    b 11b
110: dsb sy

    /* --- Phase 3: Detached -> expect 0x60 NACK (0x408), GPIO110 HIGH --- */
    mov w0, #0x60
    mov w1, #2
    mov w2, #0
    mov w3, #2
    mov w4, #0
    mov w5, #0
    add x6, x20, #0x360
    bl geni_txrx
    str w0, [x24], #4
    ldr w0, [x23, #4]
    and w0, w0, #1
    str w0, [x24], #4

    /* Signal Phase 3 complete (magic 0x4b424433), host re-attaches, sets LED/key, migrates! */
    movz w9, #0x4433
    movk w9, #0x4b42, lsl #16
    dsb sy
    str w9, [x20, #0]
    dsb sy
12: ldr w0, [x20, #12]
    cbnz w0, 120f
    yield
    b 12b
120: dsb sy

    /* --- Phase 4 (post-migration): read migrated pending report & verify INT clears --- */
    ldr w0, [x23, #4]
    and w0, w0, #1
    str w0, [x24], #4
    ldr w0, [x23, #12]
    str w0, [x24], #4

    mov w0, #0x60
    mov w1, #2
    mov w2, #0
    mov w3, #11
    mov w4, #0
    mov w5, #0
    add x6, x20, #0x360
    bl geni_txrx
    str w0, [x24], #4

    str wzr, [x23, #12]
    dsb sy
    ldr w0, [x23, #4]
    and w0, w0, #1
    str w0, [x24], #4
    ldr w0, [x23, #12]
    str w0, [x24], #4

    movz w9, #0x4434
    movk w9, #0x4b42, lsl #16
    dsb sy
    str w9, [x20, #0]
    dsb sy
13: wfi
    b 13b
""" + COMMON_GENI_SE13_ASM


def sha256_file(path: Path | str) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def file_uri_args(path: Path) -> dict:
    return {
        "channels": [{
            "channel-type": "main",
            "addr": {"transport": "file", "filename": str(path), "offset": 0},
        }]
    }


def assemble_flat_binary(asm_source: str, out_dir: Path, stem: str) -> Path:
    asm_path = out_dir / f"{stem}.S"
    obj_path = out_dir / f"{stem}.o"
    bin_path = out_dir / f"{stem}.bin"
    asm_path.write_text(asm_source)
    subprocess.run(
        ["aarch64-linux-gnu-as", "-march=armv8-a",
         "-o", str(obj_path), str(asm_path)],
        check=True,
    )
    subprocess.run(
        ["aarch64-linux-gnu-objcopy", "-O", "binary", "-j", ".text",
         str(obj_path), str(bin_path)],
        check=True,
    )
    relocs = subprocess.check_output(
        ["aarch64-linux-gnu-readelf", "-r", str(obj_path)],
        text=True,
        env={**os.environ, "LC_ALL": "C"},
    )
    assert "There are no relocations" in relocs, relocs
    return bin_path


class ShortQmpVm:
    """QEMU wrapper using a short /tmp/kbd_* AF_UNIX socket."""

    def __init__(
        self,
        qemu: str,
        machine: str,
        log_dir: Path,
        label: str,
        *,
        bin_path: Path | None = None,
        incoming_defer: bool = False,
        enable_gdb: bool = False,
    ):
        self.label = label
        self.log_dir = log_dir
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.stderr_path = self.log_dir / "qemu.stderr"
        self.sock_dir = tempfile.TemporaryDirectory(dir="/tmp", prefix="kbd_")
        self.sock_path = Path(self.sock_dir.name) / "q.s"
        self.gdb_path = Path(self.sock_dir.name) / "g.s"

        cmd = [
            qemu,
            "-M", machine,
            "-accel", "tcg",
            "-m", "128M",
            "-smp", "8",
            "-S",
            "-display", "none",
            "-serial", "null",
            "-monitor", "none",
            "-qmp", f"unix:{self.sock_path},server=on,wait=off",
            "-d", "unimp,guest_errors",
        ]
        if bin_path is not None:
            cmd.extend([
                "-device",
                f"loader,file={bin_path},addr={ENTRY_ADDR:#x},"
                "cpu-num=0,force-raw=on",
            ])
        if incoming_defer:
            cmd.extend(["-incoming", "defer"])
        if incoming_defer or enable_gdb:
            cmd.extend(["-gdb", f"unix:{self.gdb_path},server=on,wait=off"])

        self.stderr_fh = self.stderr_path.open("wb")
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=self.stderr_fh,
        )
        self.events: list[dict] = []
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(20.0)
        deadline = time.monotonic() + 20.0
        while True:
            try:
                self.sock.connect(str(self.sock_path))
                break
            except (FileNotFoundError, ConnectionRefusedError):
                if self.proc.poll() is not None:
                    raise RuntimeError(
                        f"{label} exited early ({self.proc.returncode}): "
                        f"{self.stderr_text()}"
                    )
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Timed out connecting QMP for {label}")
                time.sleep(0.02)
        self.stream = self.sock.makefile("rb")
        greeting = json.loads(self.stream.readline())
        assert "QMP" in greeting, greeting
        self.cmd("qmp_capabilities")

    def stderr_text(self) -> str:
        if not self.stderr_fh.closed:
            self.stderr_fh.flush()
        return self.stderr_path.read_text(errors="replace")

    def cmd(self, execute: str, arguments: dict | None = None):
        payload: dict = {"execute": execute}
        if arguments is not None:
            payload["arguments"] = arguments
        self.sock.sendall((json.dumps(payload) + "\n").encode())
        while True:
            line = self.stream.readline()
            if not line:
                raise RuntimeError(
                    f"QMP EOF on {self.label} ({execute}): {self.stderr_text()}"
                )
            msg = json.loads(line)
            if "event" in msg:
                self.events.append(msg)
                continue
            if "error" in msg:
                raise RuntimeError(f"QMP {execute} error: {msg['error']}")
            return msg["return"]

    def qom_get(self, path: str, prop: str):
        return self.cmd("qom-get", {"path": path, "property": prop})

    def qom_set(self, path: str, prop: str, value):
        return self.cmd("qom-set", {"path": path, "property": prop, "value": value})

    def read_ram_bytes(self, addr: int, size: int) -> bytes:
        dump = self.log_dir / "ram_dump.bin"
        self.cmd("pmemsave", {"val": addr, "size": size, "filename": str(dump)})
        raw = dump.read_bytes()
        assert len(raw) == size, len(raw)
        return raw

    def read_ram_words(self, addr: int, count: int) -> tuple[int, ...]:
        raw = self.read_ram_bytes(addr, count * 4)
        return struct.unpack(f"<{count}I", raw)

    def wait_mailbox_magic(self, expected_magic: int, timeout: float = 20.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            magic = self.read_ram_words(MAILBOX_ADDR, 1)[0]
            if magic == expected_magic:
                return
            time.sleep(0.01)
        got = self.read_ram_words(MAILBOX_ADDR, 8)
        raise TimeoutError(
            f"{self.label}: timed out waiting for {expected_magic:#x}, "
            f"got {[hex(x) for x in got]}, stderr={self.stderr_text()}"
        )

    def wait_incoming_done(self, timeout: float = 20.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            st = self.cmd("query-status").get("status")
            if st != "inmigrate":
                assert st == "paused", st
                return
            time.sleep(0.02)
        raise TimeoutError(f"Incoming timed out on {self.label}")

    def write_ram_u32_gdb(self, addr: int, val: int) -> None:
        le_hex = struct.pack("<I", val).hex()
        body = f"M{addr:x},4:{le_hex}"
        csum = sum(body.encode()) & 0xFF
        pkt = f"+${body}#{csum:02x}".encode()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as gs:
            gs.settimeout(5.0)
            gs.connect(str(self.gdb_path))
            gs.sendall(pkt)
            resp = b""
            while b"#" not in resp:
                resp += gs.recv(64)
            assert b"$OK#9a" in resp, resp
            gs.sendall(b"+$D#44")
            resp = b""
            while b"#" not in resp:
                resp += gs.recv(64)
            gs.sendall(b"+")

    def wait_migration_done(self, timeout: float = 20.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            info = self.cmd("query-migrate")
            status = info.get("status")
            if status == "completed":
                return info
            if status in ("failed", "cancelled"):
                raise RuntimeError(f"Migration failed on {self.label}: {info}")
            time.sleep(0.02)
        raise TimeoutError(f"Migration timed out on {self.label}")

    def close(self, cleanup: list[dict], expected_exit: int = 0) -> None:
        if self.proc.poll() is None and expected_exit == 0:
            try:
                self.cmd("quit")
            except Exception:
                pass
        try:
            self.stream.close()
        except Exception:
            pass
        try:
            self.sock.close()
        except Exception:
            pass
        forced = False
        try:
            self.proc.wait(timeout=10.0)
        except subprocess.TimeoutExpired:
            forced = True
            self.proc.kill()
            self.proc.wait()
        self.stderr_fh.close()
        self.sock_dir.cleanup()
        rec = {
            "fixture": self.label,
            "exit_code": self.proc.returncode,
            "expected_exit_code": expected_exit,
            "forced": forced,
        }
        cleanup.append(rec)
        assert not forced, rec
        assert self.proc.returncode == expected_exit, (rec, self.stderr_text())


def assert_geni_done(status: int, label: str) -> None:
    """Verify M_DONE with zero GENI error bits (and RX FIFO fully drained)."""
    assert (status & 0x000007FE) == 0, (label, hex(status))
    assert (status & 1) == 1, (label, hex(status))
    assert (status & ~0x0C000001) == 0, (label, hex(status))
    assert status == 1, (label, hex(status))


def snapshot_kbd_qom(vm: ShortQmpVm) -> dict:
    props = (
        "vendor-id", "product-id", "version-id", "hid-desc-length",
        "report-desc-length", "power-state", "led-state",
        "i2c-tx-count", "i2c-rx-count", "software-resets",
        "hardware-resets", "power-transitions", "reports-delivered",
        "synthetic-reference-only", "mcu-firmware-modeled",
        "pogo-power-modeled", "attached", "mcu-ready", "irq-asserted",
        "reset-sentinel-pending", "input-report-pending", "inject-key-report",
    )
    return {k: vm.qom_get("/machine/kbd-hid", k) for k in props}


def expect_rejected_incoming(
    qemu: str,
    machine: str,
    mig_file: Path,
    log_dir: Path,
    label: str,
    expected_err_substr: str,
    cleanup: list[dict],
) -> dict:
    vm = ShortQmpVm(qemu, machine, log_dir, label, incoming_defer=True)
    err_seen = ""
    try:
        try:
            vm.cmd("migrate-incoming", file_uri_args(mig_file))
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline and vm.proc.poll() is None:
                time.sleep(0.02)
        except Exception as exc:
            err_seen = str(exc)
    finally:
        vm.close(cleanup, expected_exit=1)
    combined = vm.stderr_text() + "\n" + err_seen
    assert expected_err_substr in combined, (label, expected_err_substr, combined)
    return {
        "case": label,
        "machine": machine,
        "expected_substring": expected_err_substr,
        "exit_code": 1,
    }


def run_all_checks(qemu: str, out: Path) -> dict:
    qemu_before_sha = sha256_file(qemu)
    checks: list[dict] = []
    cleanup: list[dict] = []

    def record(name: str, **details) -> None:
        checks.append({"name": name, "passed": True, **details})

    bins_dir = out / "bins"
    bins_dir.mkdir(parents=True, exist_ok=True)
    empty_bin = assemble_flat_binary(EMPTY_PROBE_ASM, bins_dir, "empty_se13")
    kbd_bin = assemble_flat_binary(FULL_KBD_ASM, bins_dir, "kbd_full")

    # ------------------------------------------------------------------
    # Gate 1: Default-off & empty-bus SE13 preservation
    # ------------------------------------------------------------------
    off_mig = out / "default-off.mig"
    vm_off = ShortQmpVm(qemu, "tb371fc,ufs-enabled=off", out / "default-off", "default-off")
    try:
        assert vm_off.qom_get("/machine", "kbd-hid-reference") is False
        assert vm_off.qom_get("/machine/geni-i2c-se13", "profile") == "disabled"
        assert vm_off.qom_get("/machine/geni-i2c-se13", "reference-identity") == GENI_LEGACY_PROFILE_ID
        assert vm_off.qom_get("/machine/geni-i2c-se13", "attached-slaves") == 0
        children = {c["name"] for c in vm_off.cmd("qom-list", {"path": "/machine"})}
        assert "kbd-hid" not in children
        vm_off.cmd("migrate", file_uri_args(off_mig))
        vm_off.wait_migration_done()
    finally:
        vm_off.close(cleanup, expected_exit=0)

    vm_empty = ShortQmpVm(
        qemu,
        "tb371fc,ufs-enabled=off,geni-i2c-enabled=on",
        out / "empty-se13",
        "empty-se13",
        bin_path=empty_bin,
    )
    try:
        assert vm_empty.qom_get("/machine", "kbd-hid-reference") is False
        assert vm_empty.qom_get("/machine/geni-i2c-se13", "profile") == "empty-bus-v2"
        assert vm_empty.qom_get("/machine/geni-i2c-se13", "reference-identity") == GENI_EMPTY_PROFILE_ID
        assert vm_empty.qom_get("/machine/geni-i2c-se13", "attached-slaves") == 0
        vm_empty.cmd("cont")
        vm_empty.wait_mailbox_magic(0x454D4D50)
        vm_empty.cmd("stop")
        assert vm_empty.read_ram_words(MAILBOX_ADDR, 2) == (0x454D4D50, 0x408)
    finally:
        vm_empty.close(cleanup, expected_exit=0)

    record(
        "default-off-and-empty-bus-se13-preservation",
        legacy_profile_id=hex(GENI_LEGACY_PROFILE_ID),
        empty_profile_id=hex(GENI_EMPTY_PROFILE_ID),
    )

    # ------------------------------------------------------------------
    # Gates 2..6: Bare-metal AArch64 keyboard cover protocol, GPIO, IRQ, detach, snapshot
    # ------------------------------------------------------------------
    kbd_mig = out / "kbd-hid.mig"
    vm_src = ShortQmpVm(
        qemu,
        "tb371fc,ufs-enabled=off,kbd-hid-reference=on",
        out / "kbd-source",
        "kbd-source",
        bin_path=kbd_bin,
        enable_gdb=True,
    )
    try:
        assert vm_src.qom_get("/machine", "kbd-hid-reference") is True
        try:
            vm_src.qom_set("/machine", "kbd-hid-reference", False)
            raise AssertionError("qom-set after init must fail")
        except RuntimeError as exc:
            assert "fixed after machine creation" in str(exc), exc

        assert vm_src.qom_get("/machine/geni-i2c-se13", "profile") == "kbd-hid-bus-v1"
        assert vm_src.qom_get("/machine/geni-i2c-se13", "reference-identity") == GENI_KBD_PROFILE_ID
        assert vm_src.qom_get("/machine/geni-i2c-se13", "attached-slaves") == 1

        cold = snapshot_kbd_qom(vm_src)
        assert cold == {
            "vendor-id": KBD_VENDOR_ID,
            "product-id": KBD_PRODUCT_ID,
            "version-id": KBD_VERSION_ID,
            "hid-desc-length": KBD_HID_DESC_LEN,
            "report-desc-length": KBD_REPORT_DESC_LEN,
            "power-state": 0,
            "led-state": 0,
            "i2c-tx-count": 0,
            "i2c-rx-count": 0,
            "software-resets": 0,
            "hardware-resets": 0,
            "power-transitions": 0,
            "reports-delivered": 0,
            "synthetic-reference-only": True,
            "mcu-firmware-modeled": False,
            "pogo-power-modeled": False,
            "attached": True,
            "mcu-ready": False,
            "irq-asserted": False,
            "reset-sentinel-pending": False,
            "input-report-pending": False,
            "inject-key-report": "0000000000000000",
        }, cold
        record(
            "qom-immutability-and-cold-por-contract",
            se13_profile_id=hex(GENI_KBD_PROFILE_ID),
            vid_pid=f"{KBD_VENDOR_ID:04x}:{KBD_PRODUCT_ID:04x}",
        )

        # Phase 1: GPIO sequencing, HID/Report descriptors, RESET, SET_POWER, LEDs, GET_REPORT
        vm_src.cmd("cont")
        vm_src.wait_mailbox_magic(0x4B424431)
        vm_src.cmd("stop")

        p1 = list(vm_src.read_ram_words(MAILBOX_ADDR + 0x10, 17))
        # A0..A3: reset+wake sequencing & unmapped 0x61 NACK
        assert p1[0:5] == [0x408, 0x408, 1, 0, 0x408], [hex(x) for x in p1[0:5]]
        record(
            "tlmm-gpio114-reset-gpio108-wake-sequencing-and-0x61-nack",
            gpio_reset=114,
            gpio_wake=108,
            gpio_irq=110,
        )

        # B0..B1: HID descriptor (30B) + Report descriptor (65B crossing 64B FIFO)
        assert_geni_done(p1[5], "hid-desc-30b")
        assert_geni_done(p1[6], "report-desc-65b")
        hid_desc = vm_src.read_ram_bytes(HID_DESC_BUF, KBD_HID_DESC_LEN)
        fields = struct.unpack("<13HI", hid_desc)
        assert fields == (
            30, 0x0100, 65, 0x0002, 0x0003, 11, 0x0004, 4,
            0x0005, 0x0006, KBD_VENDOR_ID, KBD_PRODUCT_ID, KBD_VERSION_ID, 0,
        ), fields
        rpt_desc = vm_src.read_ram_bytes(RPT_DESC_BUF, KBD_REPORT_DESC_LEN)
        assert rpt_desc == EXPECTED_REPORT_DESC, rpt_desc.hex()
        record(
            "hid-over-i2c-v1-30b-descriptor-and-65b-report-descriptor-fifo-drain",
            hid_desc_len=len(hid_desc),
            report_desc_len=len(rpt_desc),
        )

        # C0..C6: RESET -> GPIO110 active-low INT -> 2B sentinel -> SET_POWER -> LED -> GET_REPORT
        assert_geni_done(p1[7], "reset-cmd")
        assert p1[8:10] == [0, 1], [hex(x) for x in p1[8:10]]
        assert_geni_done(p1[10], "reset-sentinel-2b")
        assert p1[11:13] == [1, 0], [hex(x) for x in p1[11:13]]
        assert_geni_done(p1[13], "set-power-sleep")
        assert_geni_done(p1[14], "set-power-on")
        assert_geni_done(p1[15], "output-led-write")
        assert_geni_done(p1[16], "get-report-11b")
        sentinel = vm_src.read_ram_bytes(RESET_SENTINEL_BUF, 2)
        assert sentinel == b"\x00\x00", sentinel.hex()
        get_rpt = vm_src.read_ram_bytes(GET_REPORT_BUF, KBD_INPUT_LEN)
        assert get_rpt == bytes([0x0B, 0x00, 0x01, 0, 0, 0, 0, 0, 0, 0, 0]), get_rpt.hex()
        q1 = snapshot_kbd_qom(vm_src)
        assert q1["software-resets"] == 1
        assert q1["power-transitions"] == 2
        assert q1["led-state"] == 0x03
        assert q1["irq-asserted"] is False
        record(
            "i2c-hid-reset-sentinel-active-low-irq-power-and-led-state",
            software_resets=q1["software-resets"],
            power_transitions=q1["power-transitions"],
            led_state=q1["led-state"],
        )

        # Phase 2: Inject synthetic key report (Left Shift + 'a' = 0200040000000000)
        vm_src.qom_set("/machine/kbd-hid", "inject-key-report", "0200040000000000")
        assert vm_src.qom_get("/machine/kbd-hid", "irq-asserted") is True
        vm_src.write_ram_u32_gdb(MAILBOX_ADDR + 4, 1)
        vm_src.cmd("cont")
        vm_src.wait_mailbox_magic(0x4B424432)
        vm_src.cmd("stop")

        p2 = list(vm_src.read_ram_words(MAILBOX_ADDR + 0x10 + 17 * 4, 5))
        assert p2[0:2] == [0, 1], [hex(x) for x in p2]
        assert_geni_done(p2[2], "injected-key-report-11b")
        assert p2[3:5] == [1, 0], [hex(x) for x in p2]
        rpt1 = vm_src.read_ram_bytes(INJECTED_RPT1_BUF, KBD_INPUT_LEN)
        assert rpt1 == bytes([0x0B, 0x00, 0x01, 0x02, 0x00, 0x04, 0, 0, 0, 0, 0]), rpt1.hex()
        assert vm_src.qom_get("/machine/kbd-hid", "reports-delivered") == 1
        assert vm_src.qom_get("/machine/kbd-hid", "irq-asserted") is False

        # Phase 3: Runtime detach -> 0x60 NACK -> reattach + inject pending report -> save VMState
        vm_src.qom_set("/machine/kbd-hid", "attached", False)
        assert vm_src.qom_get("/machine/kbd-hid", "mcu-ready") is False
        vm_src.write_ram_u32_gdb(MAILBOX_ADDR + 8, 1)
        vm_src.cmd("cont")
        vm_src.wait_mailbox_magic(0x4B424433)
        vm_src.cmd("stop")

        p3 = list(vm_src.read_ram_words(MAILBOX_ADDR + 0x10 + 22 * 4, 2))
        assert p3 == [0x408, 1], [hex(x) for x in p3]

        # Reattach and queue a second key report ('b' = 0x05) before migration
        vm_src.qom_set("/machine/kbd-hid", "attached", True)
        assert vm_src.qom_get("/machine/kbd-hid", "mcu-ready") is True
        vm_src.qom_set("/machine/kbd-hid", "inject-key-report", "0000050000000000")
        pre_mig_qom = snapshot_kbd_qom(vm_src)
        assert pre_mig_qom["input-report-pending"] is True
        assert pre_mig_qom["irq-asserted"] is True

        vm_src.cmd("migrate", file_uri_args(kbd_mig))
        vm_src.wait_migration_done()
        mig_sha = sha256_file(kbd_mig)
        record(
            "synthetic-key-injection-detach-reattach-and-vmstate-save",
            stream_bytes=kbd_mig.stat().st_size,
            stream_sha256=mig_sha,
        )
    finally:
        vm_src.close(cleanup, expected_exit=0)

    # ------------------------------------------------------------------
    # Gate 7: Restore VMState & verify migrated pending report + IRQ clear
    # ------------------------------------------------------------------
    vm_dst = ShortQmpVm(
        qemu,
        "tb371fc,ufs-enabled=off,kbd-hid-reference=on",
        out / "kbd-target",
        "kbd-target",
        incoming_defer=True,
    )
    try:
        vm_dst.cmd("migrate-incoming", file_uri_args(kbd_mig))
        vm_dst.wait_incoming_done()
        assert sha256_file(kbd_mig) == mig_sha
        post_load_qom = snapshot_kbd_qom(vm_dst)
        assert post_load_qom == pre_mig_qom, (post_load_qom, pre_mig_qom)

        vm_dst.write_ram_u32_gdb(MAILBOX_ADDR + 12, 1)
        vm_dst.cmd("cont")
        vm_dst.wait_mailbox_magic(0x4B424434)
        vm_dst.cmd("stop")

        p4 = list(vm_dst.read_ram_words(MAILBOX_ADDR + 0x10 + 24 * 4, 5))
        assert p4[0:2] == [0, 1], [hex(x) for x in p4]
        assert_geni_done(p4[2], "migrated-key-report-11b")
        assert p4[3:5] == [1, 0], [hex(x) for x in p4]
        rpt2 = vm_dst.read_ram_bytes(MIGRATED_RPT2_BUF, KBD_INPUT_LEN)
        assert rpt2 == bytes([0x0B, 0x00, 0x01, 0x00, 0x00, 0x05, 0, 0, 0, 0, 0]), rpt2.hex()
        final_qom = snapshot_kbd_qom(vm_dst)
        assert final_qom["reports-delivered"] == 2
        assert final_qom["irq-asserted"] is False
        record(
            "vmstate-restore-and-migrated-pending-key-report-delivery",
            reports_delivered=final_qom["reports-delivered"],
        )
    finally:
        vm_dst.close(cleanup, expected_exit=0)

    # ------------------------------------------------------------------
    # Gate 8: Bidirectional mismatch & corrupted VMState stream rejection
    # ------------------------------------------------------------------
    rejections = [
        expect_rejected_incoming(
            qemu,
            "tb371fc,ufs-enabled=off",
            kbd_mig,
            out / "reject-on-to-off",
            "reject-on-to-off",
            "load of migration failed: Invalid argument",
            cleanup,
        ),
        expect_rejected_incoming(
            qemu,
            "tb371fc,ufs-enabled=off,geni-i2c-enabled=on",
            kbd_mig,
            out / "reject-on-to-empty-gi22",
            "reject-on-to-empty-gi22",
            "qcom-sm8250-geni-i2c: invalid migration profile",
            cleanup,
        ),
        expect_rejected_incoming(
            qemu,
            "tb371fc,ufs-enabled=off,kbd-hid-reference=on",
            off_mig,
            out / "reject-off-to-on",
            "reject-off-to-on",
            "qcom-sm8250-geni-i2c: invalid migration profile",
            cleanup,
        ),
    ]

    # Corrupt power_state (offset +11 after "KBDH": 4B profile + 1B addr + 6B bools)
    corrupted_mig = out / "kbd-hid-corrupted.mig"
    raw = bytearray(kbd_mig.read_bytes())
    pos = raw.find(b"\x4B\x42\x44\x48\x60")
    assert pos >= 0, "Missing KBD_PROFILE_ID + address in migration stream"
    power_off = pos + 4 + 1 + 6
    assert raw[power_off] == 0, raw[power_off]
    raw[power_off] = 9
    corrupted_mig.write_bytes(bytes(raw))
    rejections.append(
        expect_rejected_incoming(
            qemu,
            "tb371fc,ufs-enabled=off,kbd-hid-reference=on",
            corrupted_mig,
            out / "reject-corrupted-power-state",
            "reject-corrupted-power-state",
            "tb371fc-kbd-hid-reference: invalid migration state",
            cleanup,
        )
    )
    record(
        "vmstate-bidirectional-mismatch-and-corrupted-stream-rejection",
        rejected_cases=rejections,
    )

    binary_unchanged = sha256_file(qemu) == qemu_before_sha
    assert binary_unchanged
    assert len(checks) == EXPECTED_CHECKS
    return {
        "schema": SCHEMA,
        "passed": True,
        "check_count": len(checks),
        "checks": checks,
        "cleanup": cleanup,
        "qemu_sha256": qemu_before_sha,
        "binary_unchanged": binary_unchanged,
        "guest_cpu_executed": True,
        "synthetic_reference_only": True,
        "mcu_firmware_modeled": False,
        "pogo_power_modeled": False,
    }


def main() -> int:
    precache = os.environ.get("QEMU_TEST_PRECACHE")
    if precache:
        Path(precache).parent.mkdir(parents=True, exist_ok=True)
        Path(precache).touch()
        return 0

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", default=os.environ.get("QEMU_TEST_QEMU_BINARY"))
    parser.add_argument("--out", default=None)
    args, _ = parser.parse_known_args()
    if not args.qemu:
        raise SystemExit("Specify --qemu or set QEMU_TEST_QEMU_BINARY")

    tap_mode = args.out is None
    started = time.monotonic()

    if tap_mode:
        with tempfile.TemporaryDirectory(dir="/tmp", prefix="kbd_out_") as tmp_out:
            report = run_all_checks(args.qemu, Path(tmp_out))
            print("TAP version 13")
            print(f"1..{report['check_count']}")
            for idx, chk in enumerate(report["checks"], start=1):
                print(f"ok {idx} - {chk['name']}")
        return 0

    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    report: dict = {
        "schema": SCHEMA,
        "passed": False,
        "started_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "checks": [],
        "guest_cpu_executed": True,
        "synthetic_reference_only": True,
        "mcu_firmware_modeled": False,
        "pogo_power_modeled": False,
    }
    try:
        report.update(run_all_checks(args.qemu, out))
    except BaseException:
        report["passed"] = False
        report["failure"] = traceback.format_exc()
    report["elapsed_seconds"] = round(time.monotonic() - started, 6)
    report["check_count"] = len(report["checks"])
    (out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    print(
        json.dumps({
            k: report.get(k)
            for k in ("passed", "check_count", "elapsed_seconds", "failure")
        }),
        flush=True,
    )
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
