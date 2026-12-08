#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""AArch64 bare-metal TCG and VMState gate for opt-in PS5169 Round 8 stock-seq profile (GI2E/PS02)."""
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
import tempfile
import time
import traceback

if not __debug__:
    raise SystemExit("Acceptance requires assertions; do not use Python -O.")

SCHEMA = "tb371fc-ps5169-stock-seq-v1"
EXPECTED_CHECKS = 8
GENI_PS_LEGACY_PROFILE_ID = 0x47493236     # "GI26"
GENI_PS_STOCK_SEQ_PROFILE_ID = 0x47493245  # "GI2E"
PS01_PROFILE_ID = 0x50533031               # "PS01"
PS02_PROFILE_ID = 0x50533032               # "PS02"
PS_I2C_ADDR = 0x28

MAILBOX_ADDR = 0x81000000
RX_BUF_BASE = 0x81000400
ENTRY_ADDR = 0x80200000

# Exact 28 three-byte tuples from physical TB371FC stock kernel (TB371FC-6.12 PR #68).
PS5169_DEFAULT_SEQ: list[tuple[int, int, int]] = [
    (0x9d, 0x80, 0),
    (0x00, 0x00, 10),  # msleep(10)
    (0x9d, 0x00, 0),
    (0x40, 0x80, 0),
    (0x04, 0x44, 0),
    (0xa0, 0x02, 0),
    (0x51, 0x87, 0),
    (0x50, 0x20, 0),
    (0x54, 0x11, 0),
    (0x5d, 0x66, 0),
    (0x52, 0x50, 0),
    (0x55, 0x00, 0),
    (0x56, 0x00, 0),
    (0x57, 0x00, 0),
    (0x58, 0x00, 0),
    (0x59, 0x00, 0),
    (0x5a, 0x00, 0),
    (0x5b, 0x00, 0),
    (0x5e, 0x06, 0),
    (0x5f, 0x00, 0),
    (0x60, 0x00, 0),
    (0x61, 0x03, 0),
    (0x65, 0x40, 0),
    (0x66, 0x00, 0),
    (0x67, 0x03, 0),
    (0x75, 0x0c, 0),
    (0x77, 0x00, 0),
    (0x78, 0x7c, 0),
]
DEFAULT_WRITES = [(r, v) for (r, v, d) in PS5169_DEFAULT_SEQ if d == 0]
DEFAULT_UNIQUE_REGS = list(dict.fromkeys(r for (r, _) in DEFAULT_WRITES))
DEFAULT_EXPECTED = {r: v for (r, v) in DEFAULT_WRITES}

# Exact 9 Round 8 stock mode-transition sequences.
MODE_SEQUENCES: list[tuple[str, list[tuple[int, int]], dict[int, int]]] = [
    ("USB", [(0x40, 0xc0), (0x8d, 0x01), (0x90, 0x01)],
     {0x40: 0xc0, 0x8d: 0x01, 0x90: 0x01, 0xa0: 0x02}),
    ("USB_FLIP", [(0x40, 0xd0), (0x8d, 0x01), (0x90, 0x01)],
     {0x40: 0xd0, 0x8d: 0x01, 0x90: 0x01, 0xa0: 0x02}),
    ("USB_remove", [(0x40, 0x80), (0x8d, 0x00), (0x90, 0x00)],
     {0x40: 0x80, 0x8d: 0x00, 0x90: 0x00, 0xa0: 0x02}),
    ("DP", [(0x40, 0xa0), (0xa0, 0x00), (0xa1, 0x04)],
     {0x40: 0xa0, 0x8d: 0x00, 0x90: 0x00, 0xa0: 0x00, 0xa1: 0x04}),
    ("DP_FLIP", [(0x40, 0xb0), (0xa0, 0x00), (0xa1, 0x04)],
     {0x40: 0xb0, 0x8d: 0x00, 0x90: 0x00, 0xa0: 0x00, 0xa1: 0x04}),
    ("DP_remove", [(0x40, 0x80), (0xa0, 0x02), (0xa1, 0x00)],
     {0x40: 0x80, 0x8d: 0x00, 0x90: 0x00, 0xa0: 0x02, 0xa1: 0x00}),
    ("USB_AND_DP", [(0x40, 0xe0), (0x8d, 0x01), (0x90, 0x01), (0xa0, 0x00), (0xa1, 0x04)],
     {0x40: 0xe0, 0x8d: 0x01, 0x90: 0x01, 0xa0: 0x00, 0xa1: 0x04}),
    ("USB_AND_DP_FLIP", [(0x40, 0xf0), (0x8d, 0x01), (0x90, 0x01), (0xa0, 0x00), (0xa1, 0x04)],
     {0x40: 0xf0, 0x8d: 0x01, 0x90: 0x01, 0xa0: 0x00, 0xa1: 0x04}),
    ("USB_AND_DP_remove", [(0x40, 0x80), (0xa0, 0x02), (0x8d, 0x00), (0x90, 0x00), (0xa1, 0x00)],
     {0x40: 0x80, 0x8d: 0x00, 0x90: 0x00, 0xa0: 0x02, 0xa1: 0x00}),
]

LEGACY_REJECTED_REGS = (0x9d, 0x04, 0x55, 0x61, 0x65, 0x75)
GI2E_REJECTED_REGS = (0x00, 0x05, 0x41, 0x53, 0x62, 0x64, 0x68, 0x74, 0x76, 0x9c, 0x9e)

COMMON_SE9_ASM = r"""
geni_se9_init:
    /* Enable GCC wrap1 M/S AHB + SE9 (0x100000 | 0x200000 | 0x800000 = 0x00b00000) at 0x00152008 */
    movz x18, #0x2008
    movk x18, #0x0015, lsl #16
    ldr w0, [x18]
    movz w1, #0x00b0, lsl #16
    orr w0, w0, w1
    str w0, [x18]
    dsb sy

    /* Configure GENI SE9 (x19 = 0x00a84000) in FIFO mode */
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

/* geni_txrx(w0=addr, w1=opcode, w2=tx_len, w3=rx_len, w4=tx_w0, x6=rx_dst) -> w0=status */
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

    ldr w7, [x19, #0x610]
    movz w8, #0x043c
    tst w7, w8
    b.ne 9f

    cbz w2, 1f
    str w4, [x19, #0x700]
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
    b.ne 5f
    yield
    b 2b

5:  cbz w3, 9f
6:  ldr w9, [x19, #0x804]
    and w9, w9, #0x0fffffff
    cbz w9, 7f
    ldr w10, [x19, #0x780]
    str w10, [x6], #4
    b 6b

7:  ldr w7, [x19, #0x610]

9:  mvn w8, wzr
    str w8, [x19, #0x618]
    dsb sy
    mov w0, w7
    ret

/* ps_write(w11=reg, w12=val) -> stores status at [x24], #4 */
ps_write:
    mov x15, x30
    mov w0, #0x28
    mov w1, #1
    mov w2, #2
    mov w3, #0
    orr w4, w11, w12, lsl #8
    mov x6, #0
    bl geni_txrx
    str w0, [x24], #4
    ret x15

/* ps_read(w11=reg, w3=len) -> stores status at [x24], #4, word at [x25], #4 */
ps_read:
    mov x15, x30
    mov w0, #0x28
    mov w1, #3
    mov w2, #1
    mov w4, w11
    mov x6, x25
    bl geni_txrx
    str w0, [x24], #4
    add x25, x25, #4
    ret x15
"""


def build_legacy_gi26_asm() -> str:
    lines = [
        ".section .text",
        ".global _start",
        "_start:",
        "    msr daifset, #15",
        "    movz x19, #0x4000",
        "    movk x19, #0x00a8, lsl #16",
        "    movz x20, #0x0000",
        "    movk x20, #0x8100, lsl #16",
        "    add x24, x20, #0x10",
        "    add x25, x20, #0x400",
        "    bl geni_se9_init",
        "    mov w11, #0xac",
        "    mov w3, #2",
        "    bl ps_read",
        "    mov w11, #0xae",
        "    mov w3, #2",
        "    bl ps_read",
    ]
    for reg in LEGACY_REJECTED_REGS:
        lines.extend([
            f"    mov w11, #{reg:#x}",
            "    mov w12, #0x00",
            "    bl ps_write",
        ])
    lines.extend([
        "    movz w9, #0x3236",
        "    movk w9, #0x4749, lsl #16",
        "    dsb sy",
        "    str w9, [x20, #0]",
        "    dsb sy",
        "1:  wfi",
        "    b 1b",
    ])
    return "\n".join(lines) + "\n" + COMMON_SE9_ASM


def build_stock_seq_asm() -> tuple[str, dict[str, int]]:
    st_idx = 0
    rx_idx = 0
    marks: dict[str, int] = {}
    lines = [
        ".section .text",
        ".global _start",
        "_start:",
        "    msr daifset, #15",
        "    movz x19, #0x4000",
        "    movk x19, #0x00a8, lsl #16",
        "    movz x20, #0x0000",
        "    movk x20, #0x8100, lsl #16",
        "    add x24, x20, #0x10",
        "    add x25, x20, #0x400",
        "    bl geni_se9_init",
    ]

    def emit_write(reg: int, val: int) -> None:
        nonlocal st_idx
        lines.extend([
            f"    mov w11, #{reg:#x}",
            f"    mov w12, #{val:#x}",
            "    bl ps_write",
        ])
        st_idx += 1

    def emit_read(reg: int, length: int = 1) -> None:
        nonlocal st_idx, rx_idx
        lines.extend([
            f"    mov w11, #{reg:#x}",
            f"    mov w3, #{length}",
            "    bl ps_read",
        ])
        st_idx += 1
        rx_idx += 1

    # Gate 3: full 27-write ps5169_default_seq + readback of 26 unique regs + ID/rev
    marks["g3_st_start"] = st_idx
    marks["g3_rx_start"] = rx_idx
    for reg, val in DEFAULT_WRITES:
        emit_write(reg, val)
    for reg in DEFAULT_UNIQUE_REGS:
        emit_read(reg, 1)
    emit_read(0xac, 2)
    emit_read(0xae, 2)
    marks["g3_st_end"] = st_idx

    # Gate 4: explicit 0x9d=0x80 soft reset + verify seed restoration + release 0x9d=0x00
    marks["g4_st_start"] = st_idx
    marks["g4_rx_start"] = rx_idx
    emit_write(0x9d, 0x80)
    for reg in (0x9d, 0x40, 0x04, 0x51, 0x75, 0x78):
        emit_read(reg, 1)
    emit_read(0xac, 2)
    emit_write(0x9d, 0x00)
    emit_read(0x9d, 1)
    # Re-apply base + representative EQ writes before mode transitions
    for reg, val in ((0x40, 0x80), (0x04, 0x44), (0xa0, 0x02),
                     (0x51, 0x87), (0x75, 0x0c), (0x78, 0x7c)):
        emit_write(reg, val)
    marks["g4_st_end"] = st_idx

    # Gate 5: all 9 Round 8 mode sequences + readback after each; leave in USB_AND_DP_FLIP
    marks["g5_st_start"] = st_idx
    marks["g5_rx_start"] = rx_idx
    for _name, writes, _exp in MODE_SEQUENCES:
        for reg, val in writes:
            emit_write(reg, val)
        for reg in (0x40, 0x8d, 0x90, 0xa0, 0xa1):
            emit_read(reg, 1)
    for reg in (0x04, 0x51, 0x75, 0x78):
        emit_read(reg, 1)
    # Leave in USB_AND_DP_FLIP for VMState capture
    for reg, val in ((0x40, 0xf0), (0x8d, 0x01), (0x90, 0x01), (0xa0, 0x00), (0xa1, 0x04)):
        emit_write(reg, val)
    marks["g5_st_end"] = st_idx

    # Gate 6: negative unmodeled pointer + RO write NACKs
    marks["g6_st_start"] = st_idx
    marks["g6_rx_start"] = rx_idx
    for reg in GI2E_REJECTED_REGS:
        emit_write(reg, 0x55)
    emit_write(0xac, 0x00)
    emit_read(0xac, 2)
    marks["g6_st_end"] = st_idx

    lines.extend([
        "    movz w9, #0x3231",
        "    movk w9, #0x5053, lsl #16",
        "    dsb sy",
        "    str w9, [x20, #0]",
        "    dsb sy",
        "10: ldr w9, [x20, #4]",
        "    cbnz w9, 11f",
        "    yield",
        "    b 10b",
        "11:",
    ])

    # Gate 7 (post-migration): read retained regs + trigger 3rd soft reset leaving 0x9d=0x80
    marks["g7_st_start"] = st_idx
    marks["g7_rx_start"] = rx_idx
    for reg in (0x40, 0x04, 0x75, 0x9d, 0x8d, 0x90, 0xa0, 0xa1):
        emit_read(reg, 1)
    emit_write(0x9d, 0x80)
    emit_read(0x9d, 1)
    emit_read(0x40, 1)
    marks["g7_st_end"] = st_idx

    lines.extend([
        "    movz w9, #0x3232",
        "    movk w9, #0x5053, lsl #16",
        "    dsb sy",
        "    str w9, [x20, #0]",
        "    dsb sy",
        "12: wfi",
        "    b 12b",
    ])
    assert 0x10 + st_idx * 4 <= 0x400, f"Status array overflow: {st_idx} words"
    marks["total_st"] = st_idx
    marks["total_rx"] = rx_idx
    return "\n".join(lines) + "\n" + COMMON_SE9_ASM, marks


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


def assert_geni_done(status: int, label: str) -> None:
    assert (status & 0x000007FE) == 0, f"{label}: error bits {status:#x}"
    assert status == 1, f"{label}: expected M_DONE=0x1, got {status:#x}"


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
    """QEMU wrapper using a short /tmp/ps8_* AF_UNIX socket."""

    def __init__(
        self,
        qemu: str,
        machine: str,
        log_dir: Path,
        label: str,
        *,
        globals_: tuple[str, ...] = (),
        bin_path: Path | None = None,
        incoming_defer: bool = False,
        enable_gdb: bool = False,
    ):
        self.label = label
        self.log_dir = log_dir
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.stderr_path = self.log_dir / "qemu.stderr"
        self.sock_dir = tempfile.TemporaryDirectory(dir="/tmp", prefix="ps8_")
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
        for g in globals_:
            cmd.extend(["-global", g])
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

    def read_ram_words(self, addr: int, count: int) -> tuple[int, ...]:
        dump = self.log_dir / "ram_dump.bin"
        self.cmd("pmemsave", {"val": addr, "size": count * 4, "filename": str(dump)})
        raw = dump.read_bytes()
        assert len(raw) == count * 4, len(raw)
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
        for fh in (self.stream, self.sock):
            try:
                fh.close()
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


def expect_cli_failure(qemu: str, machine: str, globals_: tuple[str, ...], needle: str) -> dict:
    cmd = [qemu, "-M", machine, "-accel", "tcg", "-m", "128M", "-S",
           "-display", "none", "-serial", "null", "-monitor", "none"]
    for g in globals_:
        cmd.extend(["-global", g])
    res = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15)
    assert res.returncode != 0, f"Expected CLI failure for {machine}"
    assert needle in res.stderr, f"Missing {needle!r} in:\n{res.stderr}"
    return {"machine": machine, "exit_code": res.returncode, "matched": needle}


def expect_rejected_incoming(
    qemu: str,
    machine: str,
    globals_: tuple[str, ...],
    mig_path: Path,
    log_dir: Path,
    label: str,
    needle: str,
    cleanup: list[dict],
) -> dict:
    before_sha = sha256_file(mig_path)
    vm = ShortQmpVm(qemu, machine, log_dir, label, globals_=globals_, incoming_defer=True)
    try:
        try:
            vm.cmd("migrate-incoming", file_uri_args(mig_path))
            deadline = time.monotonic() + 10.0
            while vm.proc.poll() is None and time.monotonic() < deadline:
                time.sleep(0.02)
        except RuntimeError:
            pass
        stderr = vm.stderr_text()
        assert needle in stderr, f"{label}: missing {needle!r} in:\n{stderr}"
        assert sha256_file(mig_path) == before_sha
        rc = vm.proc.wait(timeout=10.0)
        assert rc != 0, f"{label}: expected non-zero exit"
        return {"fixture": label, "exit_code": rc, "matched_diagnostic": needle}
    finally:
        vm.close(cleanup, expected_exit=vm.proc.returncode or 1)


def snapshot_ps_qom(vm: ShortQmpVm) -> dict:
    props = (
        "reference-identity",
        "stock-seq-profile",
        "powered",
        "handoff-loaded",
        "i2c-ready",
        "analog-output-modeled",
        "route-register",
        "aux-polarity",
        "aux-monitor",
        "hpd-register",
        "soft-reset-register",
        "soft-reset-asserted",
        "software-resets",
        "chip-id",
        "reference-revision",
        "tx-bytes",
        "rx-bytes",
        "register-writes",
        "registers-hex",
    )
    return {p: vm.qom_get("/machine/ps5169", p) for p in props}


def run_all_checks(qemu: str, out: Path) -> dict:
    qemu_before_sha = sha256_file(qemu)
    seed = bytearray((i * 37 + 11) & 255 for i in range(256))
    seed[0xac:0xb0] = b"\x87\x69\xef\xbe"
    handoff = out / "synthetic-handoff.bin"
    handoff.write_bytes(seed)
    base_globals = (
        f"ps5169-reference.handoff-file={handoff}",
        "ps5169-reference.firmware-powered=on",
    )

    asm_dir = out / "asm"
    asm_dir.mkdir(parents=True, exist_ok=True)
    legacy_bin = assemble_flat_binary(build_legacy_gi26_asm(), asm_dir, "ps5169_gi26")
    stock_asm, marks = build_stock_seq_asm()
    stock_bin = assemble_flat_binary(stock_asm, asm_dir, "ps5169_gi2e")

    checks: list[dict] = []
    cleanup: list[dict] = []

    def record(name: str, **details) -> None:
        checks.append({"name": name, "passed": True, **details})

    # Gate 1: Rejects mismatched CLI / -global profile selection
    cli_rej = [
        expect_cli_failure(
            qemu,
            "tb371fc,ufs-enabled=off,ps5169-stock-seq=on",
            (),
            "ps5169-stock-seq requires ps5169-reference=on",
        ),
        expect_cli_failure(
            qemu,
            "tb371fc,ufs-enabled=off,ps5169-reference=on",
            base_globals + ("ps5169-reference.stock-seq-profile=on",),
            "stock-seq-profile must match bus ps5169-stock-seq",
        ),
    ]
    record("rejects-stock-seq-without-matching-bus-option", rejected=cli_rej)

    # Gate 2: Legacy GI26/PS01 remains completely unchanged & NACKs Round 8 regs
    gi26_mig = out / "ps5169-gi26.mig"
    vm_leg = ShortQmpVm(
        qemu,
        "tb371fc,ufs-enabled=off,ps5169-reference=on",
        out / "legacy-gi26",
        "legacy-gi26",
        globals_=base_globals,
        bin_path=legacy_bin,
    )
    try:
        assert vm_leg.qom_get("/machine", "ps5169-stock-seq") is False
        assert vm_leg.qom_get("/machine/geni-i2c-se9", "reference-identity") == GENI_PS_LEGACY_PROFILE_ID
        assert vm_leg.qom_get("/machine/geni-i2c-se9", "profile") == "ps5169-bus-v1"
        assert vm_leg.qom_get("/machine/ps5169", "reference-identity") == PS01_PROFILE_ID
        assert vm_leg.qom_get("/machine/ps5169", "stock-seq-profile") is False
        assert vm_leg.qom_get("/machine/ps5169", "analog-output-modeled") is False

        vm_leg.cmd("cont")
        vm_leg.wait_mailbox_magic(0x47493236)
        vm_leg.cmd("stop")

        leg_st = list(vm_leg.read_ram_words(MAILBOX_ADDR + 0x10, 2 + len(LEGACY_REJECTED_REGS)))
        leg_rx = list(vm_leg.read_ram_words(RX_BUF_BASE, 2))
        assert_geni_done(leg_st[0], "legacy-id")
        assert_geni_done(leg_st[1], "legacy-rev")
        assert (leg_rx[0] & 0xffff) == 0x6987, hex(leg_rx[0])
        assert (leg_rx[1] & 0xffff) == 0xbeef, hex(leg_rx[1])
        for i, reg in enumerate(LEGACY_REJECTED_REGS):
            assert leg_st[2 + i] == 0x408, f"legacy reg {reg:#x} got {leg_st[2 + i]:#x}"

        vm_leg.cmd("migrate", file_uri_args(gi26_mig))
        vm_leg.wait_migration_done()
        record("legacy-gi26-ps01-unchanged-and-nacks-round8-regs",
               nacked=[hex(r) for r in LEGACY_REJECTED_REGS])
    finally:
        vm_leg.close(cleanup, expected_exit=0)

    # Gates 3..6: Opt-in GI2E/PS02 Round 8 stock-seq verification
    gi2e_mig = out / "ps5169-gi2e.mig"
    vm_src = ShortQmpVm(
        qemu,
        "tb371fc,ufs-enabled=off,ps5169-reference=on,ps5169-stock-seq=on",
        out / "stock-gi2e-src",
        "stock-gi2e-src",
        globals_=base_globals,
        bin_path=stock_bin,
        enable_gdb=True,
    )
    try:
        assert vm_src.qom_get("/machine", "ps5169-stock-seq") is True
        assert vm_src.qom_get("/machine/geni-i2c-se9", "reference-identity") == GENI_PS_STOCK_SEQ_PROFILE_ID
        assert vm_src.qom_get("/machine/geni-i2c-se9", "profile") == "ps5169-stock-seq-bus-v1"
        assert vm_src.qom_get("/machine/ps5169", "reference-identity") == PS02_PROFILE_ID
        assert vm_src.qom_get("/machine/ps5169", "stock-seq-profile") is True
        assert vm_src.qom_get("/machine/ps5169", "analog-output-modeled") is False

        try:
            vm_src.qom_set("/machine", "ps5169-stock-seq", False)
            raise AssertionError("ps5169-stock-seq allowed runtime mutation")
        except RuntimeError as exc:
            assert "fixed after machine creation" in str(exc), exc

        vm_src.cmd("cont")
        vm_src.wait_mailbox_magic(0x50533231)
        vm_src.cmd("stop")

        st = list(vm_src.read_ram_words(MAILBOX_ADDR + 0x10, marks["g6_st_end"]))
        rx = list(vm_src.read_ram_words(RX_BUF_BASE, marks["g7_rx_start"]))

        # Gate 3: all 27 writes of ps5169_default_seq + readbacks
        for i in range(marks["g3_st_start"], marks["g3_st_end"]):
            assert_geni_done(st[i], f"g3-st[{i}]")
        r0 = marks["g3_rx_start"]
        for i, reg in enumerate(DEFAULT_UNIQUE_REGS):
            got = rx[r0 + i] & 0xff
            assert got == DEFAULT_EXPECTED[reg], f"reg {reg:#x}: {got:#x} != {DEFAULT_EXPECTED[reg]:#x}"
        assert (rx[r0 + len(DEFAULT_UNIQUE_REGS)] & 0xffff) == 0x6987
        assert (rx[r0 + len(DEFAULT_UNIQUE_REGS) + 1] & 0xffff) == 0xbeef
        record("stock-seq-gi2e-ps02-default-28-tuple-init", writes=len(DEFAULT_WRITES))

        # Gate 4: 0x9d=0x80 soft reset restores seed + 0x9d=0x00 release
        for i in range(marks["g4_st_start"], marks["g4_st_end"]):
            assert_geni_done(st[i], f"g4-st[{i}]")
        r4 = marks["g4_rx_start"]
        assert (rx[r4 + 0] & 0xff) == 0x80
        for j, reg in enumerate((0x40, 0x04, 0x51, 0x75, 0x78), start=1):
            assert (rx[r4 + j] & 0xff) == seed[reg], f"reset reg {reg:#x} mismatch"
        assert (rx[r4 + 6] & 0xffff) == 0x6987
        assert (rx[r4 + 7] & 0xff) == 0x00
        assert vm_src.qom_get("/machine/ps5169", "software-resets") == 2
        assert vm_src.qom_get("/machine/ps5169", "soft-reset-asserted") is False
        record("soft-reset-0x9d-restores-handoff-and-counts-resets", software_resets=2)

        # Gate 5: all 9 Round 8 stock mode sequences verified + EQ preserved
        for i in range(marks["g5_st_start"], marks["g5_st_end"]):
            assert_geni_done(st[i], f"g5-st[{i}]")
        r5 = marks["g5_rx_start"]
        for m_idx, (m_name, _writes, exp) in enumerate(MODE_SEQUENCES):
            base = r5 + m_idx * 5
            got_map = {
                reg: rx[base + k] & 0xff
                for k, reg in enumerate((0x40, 0x8d, 0x90, 0xa0, 0xa1))
            }
            for reg, exp_val in exp.items():
                assert got_map[reg] == exp_val, f"{m_name} reg {reg:#x}: {got_map[reg]:#x} != {exp_val:#x}"
        eq_base = r5 + len(MODE_SEQUENCES) * 5
        for k, (reg, exp_val) in enumerate(((0x04, 0x44), (0x51, 0x87), (0x75, 0x0c), (0x78, 0x7c))):
            assert (rx[eq_base + k] & 0xff) == exp_val, f"EQ {reg:#x} clobbered"
        record("all-9-round8-stock-mode-sequences-verified", modes=[m[0] for m in MODE_SEQUENCES])

        # Gate 6: unmodeled pointers and RO ID writes still NACK
        s6 = marks["g6_st_start"]
        for i, reg in enumerate(GI2E_REJECTED_REGS):
            assert st[s6 + i] == 0x408, f"gi2e reg {reg:#x} got {st[s6 + i]:#x}"
        assert st[s6 + len(GI2E_REJECTED_REGS)] == 0x408  # RO 0xac
        assert_geni_done(st[s6 + len(GI2E_REJECTED_REGS) + 1], "g6-id-readback")
        assert (rx[marks["g6_rx_start"]] & 0xffff) == 0x6987

        pre_mig_qom = snapshot_ps_qom(vm_src)
        assert pre_mig_qom["route-register"] == 0xf0
        assert pre_mig_qom["aux-monitor"] == 0x00
        assert pre_mig_qom["hpd-register"] == 0x04
        assert pre_mig_qom["software-resets"] == 2

        vm_src.cmd("migrate", file_uri_args(gi2e_mig))
        vm_src.wait_migration_done()
        gi2e_sha = sha256_file(gi2e_mig)
        record("unsupported-pointers-nack-and-gi2e-vmstate-save",
               nacked=[hex(r) for r in GI2E_REJECTED_REGS],
               stream_bytes=gi2e_mig.stat().st_size,
               stream_sha256=gi2e_sha)
    finally:
        vm_src.close(cleanup, expected_exit=0)

    # Gate 7: Restore GI2E/PS02 VMState and run post-migration soft reset
    vm_dst = ShortQmpVm(
        qemu,
        "tb371fc,ufs-enabled=off,ps5169-reference=on,ps5169-stock-seq=on",
        out / "stock-gi2e-dst",
        "stock-gi2e-dst",
        globals_=base_globals,
        incoming_defer=True,
    )
    try:
        vm_dst.cmd("migrate-incoming", file_uri_args(gi2e_mig))
        vm_dst.wait_incoming_done()
        assert sha256_file(gi2e_mig) == gi2e_sha
        assert snapshot_ps_qom(vm_dst) == pre_mig_qom

        vm_dst.write_ram_u32_gdb(MAILBOX_ADDR + 4, 1)
        vm_dst.cmd("cont")
        vm_dst.wait_mailbox_magic(0x50533232)
        vm_dst.cmd("stop")

        p7_st = list(vm_dst.read_ram_words(
            MAILBOX_ADDR + 0x10 + marks["g7_st_start"] * 4,
            marks["g7_st_end"] - marks["g7_st_start"],
        ))
        for i, code in enumerate(p7_st):
            assert_geni_done(code, f"g7-st[{i}]")
        p7_rx = list(vm_dst.read_ram_words(RX_BUF_BASE + marks["g7_rx_start"] * 4, 10))
        expected_p7 = [0xf0, 0x44, 0x0c, 0x00, 0x01, 0x01, 0x00, 0x04, 0x80, seed[0x40]]
        got_p7 = [w & 0xff for w in p7_rx]
        assert got_p7 == expected_p7, ([hex(x) for x in got_p7], [hex(x) for x in expected_p7])
        assert vm_dst.qom_get("/machine/ps5169", "software-resets") == 3
        assert vm_dst.qom_get("/machine/ps5169", "soft-reset-asserted") is True
        record("vmstate-gi2e-ps02-restore-and-post-mig-soft-reset", software_resets=3)
    finally:
        vm_dst.close(cleanup, expected_exit=0)

    # Gate 8: Bidirectional GI26 <-> GI2E, different seed & corrupted stream rejection
    diff_seed = bytearray(seed)
    diff_seed[0x75] ^= 1
    diff_handoff = out / "synthetic-handoff-diff.bin"
    diff_handoff.write_bytes(diff_seed)
    diff_globals = (
        f"ps5169-reference.handoff-file={diff_handoff}",
        "ps5169-reference.firmware-powered=on",
    )

    rejections = [
        expect_rejected_incoming(
            qemu, "tb371fc,ufs-enabled=off,ps5169-reference=on", base_globals,
            gi2e_mig, out / "reject-gi2e-to-gi26", "reject-gi2e-to-gi26",
            "qcom-sm8250-geni-i2c: invalid migration profile", cleanup,
        ),
        expect_rejected_incoming(
            qemu, "tb371fc,ufs-enabled=off,ps5169-reference=on,ps5169-stock-seq=on", base_globals,
            gi26_mig, out / "reject-gi26-to-gi2e", "reject-gi26-to-gi2e",
            "qcom-sm8250-geni-i2c: invalid migration profile", cleanup,
        ),
        expect_rejected_incoming(
            qemu, "tb371fc,ufs-enabled=off", (),
            gi2e_mig, out / "reject-gi2e-to-gi21", "reject-gi2e-to-gi21",
            "load of migration failed: Invalid argument", cleanup,
        ),
        expect_rejected_incoming(
            qemu, "tb371fc,ufs-enabled=off,ps5169-reference=on,ps5169-stock-seq=on", diff_globals,
            gi2e_mig, out / "reject-gi2e-diff-seed", "reject-gi2e-diff-seed",
            "ps5169-reference: incompatible fixture or invalid state", cleanup,
        ),
    ]

    raw = bytearray(gi2e_mig.read_bytes())
    pos = raw.find(b"\x50\x53\x30\x32\x01\x01")
    assert pos >= 0, "Missing PS02 profile needle in migration stream"
    assert raw[pos + 6:pos + 262] == seed
    assert raw[pos + 262] == 1
    assert raw[pos + 263 + 0x41] == seed[0x41]
    raw[pos + 263 + 0x41] ^= 1
    corrupt_path = out / "ps5169-gi2e-corrupt.mig"
    corrupt_path.write_bytes(bytes(raw))
    rejections.append(
        expect_rejected_incoming(
            qemu, "tb371fc,ufs-enabled=off,ps5169-reference=on,ps5169-stock-seq=on", base_globals,
            corrupt_path, out / "reject-gi2e-corrupt-ro", "reject-gi2e-corrupt-ro",
            "ps5169-reference: incompatible fixture or invalid state", cleanup,
        )
    )
    record("vmstate-cross-profile-gi26-gi2e-and-corrupted-rejection",
           rejected_cases=rejections)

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
        "physical_capture_used": False,
        "analog_output_modeled": False,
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
        with tempfile.TemporaryDirectory(dir="/tmp", prefix="ps8_out_") as tmp_out:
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
        "physical_capture_used": False,
        "analog_output_modeled": False,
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
