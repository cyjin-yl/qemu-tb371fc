#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Owned TCG MMIO smoke for the opt-in, backend-free Venus HFI board route.

QTest supplies only owned RAM and reads the mailbox. AArch64 instructions perform
every device access, including recoverable external aborts. No IRQ output is
intercepted. Distributor pending observations are not CPU interrupt delivery.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_venus_scm_board import (
    Rig as SocketRig, bounded_tool, connect, file_limit, identity, require, snapshot,
)

CODE, MAILBOX, MAILBOX_BYTES = 0x80200000, 0x80050000, 112
FILE_LIMIT, REPORT_LIMIT = 65536, 128 * 1024
HFI, GCC, VIDEO, SMMU, CB, GIC = (
    0x0AA00000, 0x00100000, 0x0ABF0000, 0x15000000, 0x15080000, 0x17A00000)
TABLE_IOVA, TABLE_PA, PAGE_TABLES = 0x10000, 0x81010000, 0x80600000
INIT, STATUS, QT_INFO, QT_ADDR = (HFI + x for x in (0xA0048, 0xA004C, 0xA0050, 0xA0054))
UC_ADDR, UC_SIZE = HFI + 0xA0064, HFI + 0xA0068
H2X, DOORBELL, IRQ_STATUS, IRQ_MASK = (
    HFI + x for x in (0xA0148, 0xA0150, 0xB000C, 0xB0010))
GCC_GATE, CORE_BRANCH, GDSC = GCC + 0xB024, VIDEO + 0xC34, VIDEO + 0xBF8
SMMU_INTID, HFI_INTID = 129, 206  # Board SPI 97 and SPI 174, respectively.
CB_FSR_FORMAT64 = 1 << 10  # Read-only address-format bit selected by CBA2R.RW.
VMSTATE = "qcom-venus-hfi-reference"
BASE_MACHINE = "tb371fc,ufs-enabled=off,gcc-boot-configured=off,rpmh-profile=reference,rpmh-boot-configured=off"
GLOBALS = (
    "qcom-video-gdsc.enabled-reference=on",
    "qcom-sm8250-videocc.enabled-reference=on",
    "qcom-sm8250-gcc.parentless-gate-reference=on",
)
SOURCE_PATHS = (
    "hw/arm/lenovo-tb371fc.c", "hw/arm/arm-smmuv2.c", "include/hw/arm/arm-smmuv2.h",
    "hw/misc/qcom-venus-hfi.c", "include/hw/misc/qcom-venus-hfi.h",
    "hw/misc/qcom-sm8250-gcc.c", "include/hw/misc/qcom-sm8250-gcc.h",
    "hw/misc/qcom-sm8250-gcc-data.inc",
    "hw/misc/qcom-sm8250-videocc.c", "include/hw/misc/qcom-sm8250-videocc.h",
    "hw/misc/qcom-sm8250-videocc-data.inc", "hw/misc/qcom-video-gdsc.c",
    "hw/misc/qcom-sm8250-rpmh.c", "tb371fc/fixtures/rpmh-reference.json",
    "target/arm/tcg/tlb_helper.c", "hw/intc/arm_gicv3_dist.c",
    "migration/migration.c", "migration/savevm.c", "hw/core/qdev.c",
    "util/async.c", "util/main-loop.c",
    "include/qemu/main-loop.h", "include/qemu/aio.h",
    "hw/misc/meson.build", "meson.build", "tests/unit/test-qcom-venus-hfi.c",
    "tb371fc/tests/test_venus_scm_board.py", "tb371fc/tests/test_venus_hfi_board.py",
    "tb371fc/docs/venus-hfi-reference.md", ".github/workflows/tb371fc-venus-hfi-board.yml",
)
COMPONENT_PINS = {
    "tests/unit/test-qcom-venus-hfi.c": (
        57274, "e24b1339c209239cc39b029568f833452f48423a1e81405aec2e39488bf7feea"),
    "tb371fc/tests/test_venus_scm_board.py": (
        26304, "d89975613c9f23e59403db386953390a49cfa3fdb75a8a40b4dff39ff153649c"),
}
# There is no C runtime, allocation, hidden firmware or test backend. Both EL1
# and EL2 boot entry states use their own VBAR/ESR/FAR/ELR registers.
PAYLOAD = """
.section .text
.global _start
_start:
    msr daifset, #15
    movz x19, #0x8005, lsl #16
    mov x24, #0
    adr x0, vectors
    mrs x1, CurrentEL
    cmp x1, #8
    b.eq entry_el2
    cmp x1, #4
    b.ne fatal
    msr vbar_el1, x0
    b entry_ready
entry_el2:
    msr vbar_el2, x0
entry_ready:
    isb
wait_request:
    ldar x0, [x19]
    cbz x0, wait_request
    ldp x20, x21, [x19, #16]
    ldr x22, [x19, #32]
    mov x2, #0
    cmp x20, #1
    b.eq do_write
    cbnz x20, fatal
    adr x23, mmio_load
    str x23, [x19, #96]
mmio_load:
    ldr w2, [x21]
    b complete
do_write:
    adr x23, mmio_store
    str x23, [x19, #96]
mmio_store:
    str w22, [x21]
complete:
    dsb sy
    str x2, [x19, #40]
    mrs x0, CurrentEL
    str x0, [x19, #72]
    add x24, x24, #1
    str x24, [x19, #80]
    str xzr, [x19]
    add x0, x19, #8
    mov x1, #1
    stlr x1, [x0]
    b wait_request
fatal:
    mov x0, #1
    str x0, [x19, #88]
    mov x1, #2
    add x0, x19, #8
    stlr x1, [x0]
fatal_park:
    b fatal_park
.balign 2048
vectors:
.rept 16
    b synchronous
    .balign 128
.endr
synchronous:
    mrs x4, CurrentEL
    cmp x4, #8
    b.eq fault_el2
    cmp x4, #4
    b.ne fatal
    mrs x5, esr_el1
    mrs x6, far_el1
    mrs x7, elr_el1
    stp x5, x6, [x19, #48]
    str x7, [x19, #64]
    cmp x7, x23
    b.ne fatal
    add x7, x7, #4
    msr elr_el1, x7
    eret
fault_el2:
    mrs x5, esr_el2
    mrs x6, far_el2
    mrs x7, elr_el2
    stp x5, x6, [x19, #48]
    str x7, [x19, #64]
    cmp x7, x23
    b.ne fatal
    add x7, x7, #4
    msr elr_el2, x7
    eret
"""


def source_snapshot(repo):
    def git(*args):
        result = subprocess.run(["git", "-C", str(repo), *args], check=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
        require(len(result.stdout) <= FILE_LIMIT and not result.stderr, "source metadata output differs")
        return result.stdout.decode("ascii").strip()
    head, tree = git("rev-parse", "HEAD"), git("rev-parse", "HEAD^{tree}")
    require(re.fullmatch("[0-9a-f]{40}", head) and re.fullmatch("[0-9a-f]{40}", tree)
            and not git("status", "--porcelain", "--untracked-files=no"), "source checkout is not fixed and clean")
    files = {name: snapshot(repo / name, 1024 * 1024)[1] for name in SOURCE_PATHS}
    for name, (size, digest) in COMPONENT_PINS.items():
        require(files[name]["identity"] == {"bytes": size, "sha256": digest},
                "unchanged unit or inherited socket helper differs: " + name)
    return {"head": head, "tree": tree, "files": files}


def prepare(out):
    asm, obj, elf, binary = (out / ("mmio-mailbox." + ext) for ext in ("S", "o", "elf", "bin"))
    asm.write_text(PAYLOAD, encoding="ascii")
    commands = (
        ["aarch64-linux-gnu-as", "-march=armv8-a", "-o", str(obj), str(asm)],
        ["aarch64-linux-gnu-ld", "-nostdlib", "-z", "max-page-size=4096",
         "--build-id=none", "-Ttext=" + hex(CODE), "-e", "_start", "-o", str(elf), str(obj)],
        ["aarch64-linux-gnu-objcopy", "-O", "binary", "-j", ".text", str(elf), str(binary)],
        ["aarch64-linux-gnu-objdump", "-d", str(elf)],
        ["aarch64-linux-gnu-readelf", "-r", str(elf)],
    )
    outputs = [bounded_tool(command, out, "payload-" + str(i))
               for i, command in enumerate(commands)]
    raw = snapshot(binary, 8192)[0]
    require(4096 < len(raw) <= 8192 and len(raw) % 4 == 0 and
            b"There are no relocations in this file." in outputs[4] and
            b"<mmio_load>:" in outputs[3] and b"<mmio_store>:" in outputs[3],
            "owned MMIO exception-vector payload shape differs")
    records = {path.name: snapshot(path, FILE_LIMIT)[1] for path in (asm, obj, elf, binary)}
    return binary, {"files": records, "commands": commands}


class Rig(SocketRig):
    """Reuse the reviewed QMP/QTest framing and cleanup, not its SMC oracle."""
    def __init__(self, qemu, directory, payload, mode, report, *, sid=0x2100, incoming=False):
        self.d, self.report = directory, report
        self.streams, self.channels, self.call_count = [], [], 0
        self.process = None
        self.deadline = time.monotonic() + 60
        self.sockets = tempfile.TemporaryDirectory(prefix="venus-hfi-", dir="/tmp")
        self.info = {"mode": mode, "reference_sid": sid if mode == "on" else None,
                     "incoming": incoming, "launch_attempted": False,
                     "synthetic_mailbox_started": False, "exit_code": None}
        report["processes"].append(self.info)
        directory.mkdir()
        self.out = (directory / "qemu.stdout").open("xb")
        self.err = (directory / "qemu.stderr").open("xb")
        machine = BASE_MACHINE
        if mode != "absent":
            machine += ",venus-hfi-reference=" + mode
        if mode == "on":
            machine += ",venus-hfi-sid=" + hex(sid)
        command = [str(qemu), "-M", machine, "-accel", "tcg,thread=single",
                   "-m", "128M", "-smp", "8", "-S", "-display", "none",
                   "-serial", "null", "-monitor", "none",
                   "-qtest", "unix:" + self.sockets.name + "/qtest,server=on,wait=off",
                   "-qtest-log", "/dev/null",
                   "-qmp", "unix:" + self.sockets.name + "/qmp,server=on,wait=off"]
        for item in GLOBALS:
            command += ["-global", item]
        if payload is not None:
            command += ["-device", f"loader,file={payload},addr={CODE:#x},cpu-num=0,force-raw=on"]
        if incoming:
            command += ["-incoming", "defer"]
        self.info["command"] = command
        try:
            self.info["launch_attempted"] = True
            self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                            stdout=self.out, stderr=self.err, preexec_fn=file_limit)
            for name in ("qtest", "qmp"):
                channel = connect(Path(self.sockets.name) / name, self.process)
                self.channels.append(channel)
                self.streams.append(channel.makefile("rwb", buffering=0))
            self.q, self.m = self.streams
            require("QMP" in self.qmp_line(), "missing QMP greeting")
            self.monitor("qmp_capabilities")
            require(self.monitor("qom-get", {"path": "/machine", "property": "venus-hfi-reference"})
                    is (mode == "on"), "machine selector differs")
            if mode == "on":
                require(self.monitor("qom-get", {"path": "/machine/venus-hfi", "property": "reference-sid"}) == sid,
                        "HFI reference SID differs")
            else:
                error = self.monitor("qom-get", {"path": "/machine/venus-hfi",
                                                 "property": "enabled-reference"}, error=True)
                require("venus-hfi" in str(error), "off mode unexpectedly instantiated HFI")
            if payload is not None:
                require(self.monitor("query-status")["running"] is False, "mailbox must begin paused")
                self.ram_write(MAILBOX, bytes(MAILBOX_BYTES))
        except BaseException:
            self.close()
            raise

    def ram_write(self, address, raw):
        require(type(address) is int and type(raw) is bytes and 0 < len(raw) <= 16384
                and 0x80000000 <= address <= 0x88000000 - len(raw),
                "owned RAM write is outside its fixed window")
        for offset in range(0, len(raw), 2048):
            self.write(address + offset, raw[offset:offset + 2048])

    def ram_read(self, address, size):
        require(type(address) is int and type(size) is int and 0 < size <= 2048
                and 0x80000000 <= address <= 0x88000000 - size,
                "owned RAM read is outside its fixed window")
        return self.read(address, size)

    def access(self, name, address, value=None, *, expected=None, fault=False):
        require(type(address) is int and 0 <= address <= (1 << 64) - 4 and address % 4 == 0
                and (value is None or type(value) is int and 0 <= value <= 0xFFFFFFFF)
                and (expected is None or type(expected) is int and 0 <= expected <= 0xFFFFFFFF)
                and type(fault) is bool and not (fault and expected is not None),
                "MMIO request or expectation has the wrong bounded type")
        require(self.report["access_count"] < 512 and time.monotonic() < self.deadline
                and self.monitor("query-status")["running"] is False,
                "MMIO access budget, deadline or paused state differs")
        self.report["access_count"] += 1
        row = {"number": self.report["access_count"], "mode": self.info["mode"],
               "name": name, "address": hex(address), "operation": "read" if value is None else "write",
               "value": value, "expected_external_abort": fault, "passed": False}
        if len(self.report["first_accesses"]) < 8:
            self.report["first_accesses"].append(row)
        else:
            self.report["last_accesses"].append(row)
            self.report["last_accesses"] = self.report["last_accesses"][-8:]
        self.report["last_access"] = row
        self.ram_write(MAILBOX, struct.pack("<14Q", 1, 0, int(value is not None), address,
                                           value or 0, 0, 0, 0, 0, 0, 0, 0, 0, 0))
        self.monitor("cont")
        self.info["synthetic_mailbox_started"] = True
        try:
            deadline = min(self.deadline, time.monotonic() + 5)
            while struct.unpack("<Q", self.ram_read(MAILBOX + 8, 8))[0] == 0:
                require(time.monotonic() < deadline, "MMIO mailbox exceeded its finite wait")
                time.sleep(0.001)
        finally:
            self.monitor("stop")
        raw = self.ram_read(MAILBOX, MAILBOX_BYTES)
        words = struct.unpack("<14Q", raw)
        self.call_count += 1
        row.update(mailbox=identity(raw), output=words[5], esr=hex(words[6]),
                   far=hex(words[7]), elr=hex(words[8]), current_el=words[9] >> 2,
                   guest_count=words[10], fatal=words[11])
        require(words[0] == 0 and words[1] == 1 and words[9] in (4, 8)
                and words[10] == self.call_count and words[11] == 0,
                "MMIO exception path or receipt counter differs: " + name)
        if fault:
            require(words[6] >> 26 == 0x25 and words[6] & 0x3F == 0x10
                    and bool(words[6] & (1 << 6)) is (value is not None)
                    and words[7] == address and words[8] == words[12]
                    and CODE <= words[12] < CODE + 8192,
                    "rejection was not the expected same-EL synchronous external abort: " + name)
        else:
            require(words[6] == words[7] == words[8] == 0,
                    "accepted MMIO access raised an exception: " + name)
            if expected is not None:
                require(words[5] == expected, "MMIO value differs: " + name)
        row["passed"] = True
        return words[5]

    def read32(self, address, *, expected=None, fault=False, name="read"):
        return self.access(name, address, expected=expected, fault=fault)

    def write32(self, address, value, *, fault=False, name="write"):
        self.access(name, address, value, fault=fault)

    def write64(self, address, value):
        require(type(value) is int and 0 <= value < (1 << 64), "uint64 register input differs")
        self.write32(address, value & 0xFFFFFFFF)
        self.write32(address + 4, value >> 32)

    def poll32(self, address, mask, expected, name):
        for _ in range(16):
            value = self.read32(address, name=name)
            if value & mask == expected:
                return value
            time.sleep(0.001)
        raise ValueError("bounded register polling did not complete: " + name)

    def pending(self, intid):
        # GICv3 read_bitmap_reg ORs level into ISPENDR for a level-triggered SPI.
        # No CPU interface is enabled, and no QTest IRQ output is intercepted.
        require(self.read32(GIC) & (1 << 6), "owned board unexpectedly has security extensions")
        cfg = self.read32(GIC + 0xC00 + (intid // 16) * 4, name="gic-spi-config")
        require(not cfg & (2 << ((intid % 16) * 2)), "expected a level-triggered board SPI")
        return bool(self.read32(GIC + 0x200 + (intid // 32) * 4, name="gic-pending")
                    & (1 << (intid % 32)))


def checked(report, name, **observations):
    require(not any(row["name"] == name for row in report["checks"]), "duplicate finite check name")
    report["checks"].append({"name": name, "passed": True, **observations})


def clean_close(rig, *, allow_stderr=False):
    preserving = sys.exc_info()[0] is not None
    try:
        rig.close()
        require(rig.info["exit_code"] == 0 and not rig.info.get("forced_cleanup")
                and rig.info["stdout"]["bytes"] == 0
                and (allow_stderr or rig.info["stderr"]["bytes"] == 0),
                "owned mailbox QEMU did not shut down cleanly")
    except Exception as exc:
        if not preserving:
            raise
        rig.info["cleanup_error"] = type(exc).__name__ + ": " + str(exc)[:256]


def rpmh_vote(rig, address, value):
    tcs = 0x18220000 + 0xD00
    for offset, word in ((0x14, 0), (0x1C, 0), (8, 1),
                         (0x30, 0x10108), (0x34, address), (0x38, value),
                         (0x10, 0), (0x1C, 1), (0x14, 0x10000), (0x14, 0x1010000)):
        rig.write32(tcs + offset, word, name="rpmh-owned-vote")
    rig.poll32(tcs + 0x3C, 0x10100, 0x10100, "rpmh-issued-complete")


def providers_on(rig):
    rig.write32(GCC_GATE, 1, name="observe-bus-gate-and-release")
    rig.write32(VIDEO + 0xB98, 0x100001, name="mvs0-real-xo-mux")
    rig.write32(VIDEO + 0xB94, 3, name="mvs0-rcg-update")
    rig.poll32(VIDEO + 0xB94, 1, 0, "mvs0-update-complete")
    rig.write32(CORE_BRANCH, 1, name="observe-core-branch-and-release")
    rig.write32(GDSC, 0, name="mvs0c-collapse-release")
    rig.write32(QT_INFO, 1, fault=True, name="missing-rpmh-power-and-carrier")
    rpmh_vote(rig, 0x3E000, 1)
    rpmh_vote(rig, 0x3E030, 1)
    require(rig.monitor("qom-get", {"path": "/machine/videocc",
                                    "property": "clk.video_cc_mvs0c_clk.hz"}) == 19200000,
            "the real VIDEOCC core carrier did not reach 19.2 MHz")
    require(rig.monitor("qom-get", {"path": "/machine/video-gdsc",
                                    "property": "domain0.state-known"}) is True and
            rig.monitor("qom-get", {"path": "/machine/video-gdsc",
                                    "property": "domain0.powered"}) is True,
            "the real MMCX/MVS0C power route did not become known-on")
    rig.read32(IRQ_STATUS, expected=0, name="available-no-hfi-irq")


def table_bytes():
    data = bytearray(512)
    struct.pack_into("<6I", data, 0, 0, 192, 24, 56, 3, 3)
    for index in range(3):
        struct.pack_into("<14I", data, 24 + index * 56,
                         1, TABLE_IOVA + 192 + index * 819200,
                         0x01010000 | index, 204800, 0, 0xA5A5A5A5,
                         1, 1, 1, 0, 0, 0, 0, 0)
    # Source-defined SYS_INIT remains owned guest data, not executed firmware.
    struct.pack_into("<3I", data, 192, 12, 0x10001, 1)
    return bytes(data)


def translation(rig, sid):
    tables = bytearray(12288)
    struct.pack_into("<Q", tables, 0, (PAGE_TABLES + 0x1000) | 3)
    struct.pack_into("<Q", tables, 0x1000, (PAGE_TABLES + 0x2000) | 3)
    struct.pack_into("<Q", tables, 0x2000 + (TABLE_IOVA >> 12) * 8, TABLE_PA | 0x443)
    rig.ram_write(PAGE_TABLES, bytes(tables))
    rig.ram_write(TABLE_PA, table_bytes())
    for offset, word in ((0x1000, 1 << 16), (0x1800, 1)):
        rig.write32(SMMU + offset, word, name="smmu-context-definition")
    rig.write32(CB + 0x10, 5 | (7 << 15), name="smmu-tcr2")
    rig.write32(CB + 0x30, 25 | (1 << 23), name="smmu-tcr")
    rig.write64(CB + 0x20, PAGE_TABLES | (0x42 << 48))
    rig.write32(CB + 0x38, 0xFF, name="smmu-mair")
    rig.write32(CB, 0x1067, name="smmu-enable-context-fault-irq")
    rig.write32(SMMU + 0x800, 0x80000000 | sid, name="smmu-exact-reference-stream")
    rig.write32(SMMU + 0xC00, 2 << 24, name="smmu-translating-user-access")
    rig.write32(SMMU, 0x200436, name="smmu-client-enable")
    rig.write32(SMMU + 0x68, 0, name="smmu-invalidate")


def configure(rig):
    for address, value in ((UC_ADDR, TABLE_IOVA), (UC_SIZE, 0x300000),
                           (QT_ADDR, TABLE_IOVA), (QT_INFO, 1), (IRQ_MASK, 12)):
        rig.write32(address, value, name="host-interface-config")


def reset_interface(rig):
    rig.write32(GCC_GATE, 5, name="bus-reset-assert")
    rig.read32(STATUS, fault=True, name="held-reset-refusal")
    rig.write32(GCC_GATE, 1, name="bus-reset-release")
    rig.read32(STATUS, fault=True, name="reset-cleared-known-interface")
    configure(rig)


def wait_only(rig, name):
    rig.write32(INIT, 1, name=name)
    rig.read32(STATUS, expected=0, name="wait-backend-is-not-ready")
    rig.read32(IRQ_STATUS, expected=0, name="no-fabricated-hfi-event")
    require(not rig.pending(HFI_INTID), "HFI source unexpectedly made its GIC SPI pending")


def default_controls(qemu, out, payload, report):
    results = []
    for mode in ("absent", "off"):
        rig = Rig(qemu, out / mode, payload, mode, report)
        try:
            rig.read32(STATUS, fault=True, name="unmapped-default-status")
            rig.write32(QT_INFO, 1, fault=True, name="unmapped-default-write")
            reply = rig.monitor("human-monitor-command", {"command-line": "loadvm owned-nonexistent"})
            require(type(reply) is str and len(reply.encode()) <= 4096 and VMSTATE not in reply,
                    "off board registered the HFI migration section")
            results.append([rig.info["mode"], report["last_access"]["esr"]])
        finally:
            clean_close(rig)
    require(results[0][1] == results[1][1], "absent/off device-abort behavior differs")
    checked(report, "default-absent-and-off", hfi_device_instantiated=False,
            fallback_behavior_equal=True)


def board_route(qemu, out, payload, report, sid, *, full):
    rig = Rig(qemu, out / ("sid-" + hex(sid)), payload, "on", report, sid=sid)
    try:
        for prop, value in (("venus-hfi-reference", False), ("venus-hfi-sid", sid ^ 0x400)):
            error = rig.monitor("qom-set", {"path": "/machine", "property": prop, "value": value}, error=True)
            require("fixed after CPU creation" in str(error), "creation-only HFI property was mutable")
        rig.write32(QT_INFO, 1, fault=True, name="cold-unknown-inputs")
        providers_on(rig)
        rig.read32(HFI + 0xB0000, fault=True, name="unknown-hardware-version")
        rig.read32(HFI + 0xC0010, fault=True, name="no-fabricated-wfi")
        rig.read32(IRQ_MASK, fault=True, name="unknown-initial-irq-mask")
        translation(rig, sid)
        configure(rig)
        wait_only(rig, "real-nonidentity-table-init")
        checked(report, "reference-sid-" + hex(sid), actual_vpu_master_identified=False,
                table_iova=TABLE_IOVA, table_pa=TABLE_PA, table_bytes=192,
                only_table_page_mapped=True, ready_status=0)
        if not full:
            return
        rig.ram_write(TABLE_PA + 24 + 52, struct.pack("<I", 3))
        before = rig.ram_read(TABLE_PA, 512)
        rig.write32(H2X, 1, name="host-doorbell-enable")
        rig.write32(DOORBELL, 1, fault=True, name="no-backend-doorbell-refusal")
        rig.read32(STATUS, expected=0, name="doorbell-did-not-create-ready")
        require(rig.ram_read(TABLE_PA, 512) == before and not rig.pending(HFI_INTID),
                "a backend-free doorbell changed owned queue memory or HFI pending")
        checked(report, "no-backend-no-ring-progress", owned_memory=identity(before),
                cmd_read_index=0, cmd_write_index=3, msg_write_index=0,
                firmware_executed=False, irq_output_intercepted=False)
        rig.write32(GCC_GATE, 1, name="repeat-bus-release")
        rig.write32(CORE_BRANCH, 1, name="repeat-core-release")
        rig.read32(STATUS, expected=0, name="repeat-release-preserves-interface")
        for address, off, on in ((GCC_GATE, 0, 1), (CORE_BRANCH, 0, 1)):
            rig.write32(address, off, name="real-carrier-or-gate-off")
            rig.read32(STATUS, fault=True, name="closed-provider-refusal")
            rig.write32(address, on, name="real-carrier-or-gate-on")
            rig.read32(STATUS, expected=0, name="gate-transition-is-not-reset")
        checked(report, "clock-and-digital-gate-barriers", gcc_numeric_rate_inferred=False)
        rpmh_vote(rig, 0x3E030, 0)
        rig.read32(STATUS, fault=True, name="real-mmcx-off-refusal")
        rpmh_vote(rig, 0x3E030, 1)
        rig.read32(STATUS, expected=0, name="power-transition-is-not-reset")
        checked(report, "real-power-barrier")
        rig.write32(GCC_GATE, 5, name="bus-reset-known-assert")
        rig.write32(CORE_BRANCH, 5, name="core-reset-known-assert")
        rig.write32(GCC_GATE, 1, name="release-only-bus-reset")
        rig.write32(QT_INFO, 1, fault=True, name="core-assertion-still-holds-or")
        rig.write32(CORE_BRANCH, 1, name="release-second-reset")
        rig.read32(STATUS, fault=True, name="reset-clears-interface-state")
        rig.ram_write(TABLE_PA, table_bytes())
        configure(rig)
        wait_only(rig, "two-reset-release-reinit")
        checked(report, "two-provider-reset-or", physical_reset_sources=2)
        reset_interface(rig)
        rig.ram_write(TABLE_PA + 20, struct.pack("<I", 2))
        rig.write32(INIT, 1, fault=True, name="malformed-translated-table")
        rig.read32(CB + 0x58, expected=CB_FSR_FORMAT64, name="malformed-table-is-not-smmu-fault")
        require(not rig.pending(HFI_INTID), "malformed table fabricated HFI IRQ")
        checked(report, "translated-table-validation")
        rig.ram_write(TABLE_PA, table_bytes())
        leaf = PAGE_TABLES + 0x2000 + (TABLE_IOVA >> 12) * 8
        for name, pte, fsr in (("translation", 0, 2), ("permission", TABLE_PA | 0x403, 8)):
            reset_interface(rig)
            rig.write32(CB + 0x58, 0xFFFFFFFF, name="clear-old-context-fault")
            rig.ram_write(leaf, struct.pack("<Q", pte))
            rig.write32(SMMU + 0x68, 0, name="invalidate-after-real-pte-edit")
            rig.write32(INIT, 1, fault=True, name=name + "-fault-init")
            rig.read32(CB + 0x58, expected=CB_FSR_FORMAT64 | fsr, name=name + "-context-fsr")
            rig.read32(CB + 0x60, expected=TABLE_IOVA, name=name + "-fault-iova")
            require(rig.pending(SMMU_INTID) and not rig.pending(HFI_INTID),
                    "DMA fault did not reach the separate SMMU context SPI")
            rig.write32(CB + 0x58, fsr, name="clear-real-context-fault")
            rig.read32(CB + 0x58, expected=CB_FSR_FORMAT64, name="w1c-preserves-address-format")
            require(not rig.pending(SMMU_INTID), "cleared SMMU level remained pending")
            checked(report, name + "-fault-is-smmu-irq", fsr=CB_FSR_FORMAT64 | fsr, fault_bits=fsr,
                    smmu_intid=SMMU_INTID, hfi_intid=HFI_INTID,
                    cpu_irq_delivery_observed=False)
        rig.ram_write(leaf, struct.pack("<Q", TABLE_PA | 0x443))
        rig.write32(SMMU + 0x68, 0)
        for name, address, rejected, restored in (
                ("unmatched-stream", SMMU + 0x800, 0x80000000 | (sid ^ 1), 0x80000000 | sid),
                ("bypass", SMMU + 0xC00, 1 << 16, 2 << 24)):
            reset_interface(rig)
            rig.write32(address, rejected, name=name + "-selection")
            rig.write32(INIT, 1, fault=True, name=name + "-admission-refusal")
            rig.read32(CB + 0x58, expected=CB_FSR_FORMAT64, name="admission-has-no-context-walk")
            require(not rig.pending(SMMU_INTID) and not rig.pending(HFI_INTID),
                    "pre-walk admission invented an interrupt")
            rig.write32(address, restored, name=name + "-restore")
            checked(report, name + "-rejected-before-dma")
        reset_interface(rig)
        wait_only(rig, "restored-translated-table")
        error = rig.monitor("migrate", {"uri": "file:" + str(out / "rejected-hfi-save.bin")}, error=True)
        require(VMSTATE in str(error) and not (out / "rejected-hfi-save.bin").exists(),
                "selected HFI migration was not rejected before creating output")
        checked(report, "selected-migrate-refusal", error=error, successful_migration_tested=False)
        reply = rig.monitor("human-monitor-command", {"command-line": "loadvm owned-nonexistent"})
        require(type(reply) is str and len(reply.encode()) <= 4096 and VMSTATE in reply,
                "on-only HFI VMState did not block load before disk lookup")
        checked(report, "selected-loadvm-refusal", reply=reply, valid_snapshot_tested=False)
    finally:
        clean_close(rig)


def rejected_start(qemu, out, report, name, suffix, expected, *, omit_videocc=False, only_migratable=False):
    directory = out / name
    directory.mkdir()
    command = [str(qemu), "-M", BASE_MACHINE + suffix, "-accel", "tcg,thread=single",
               "-m", "128M", "-smp", "8", "-S", "-display", "none",
               "-serial", "null", "-monitor", "none"]
    for item in GLOBALS:
        if not (omit_videocc and item.startswith("qcom-sm8250-videocc.")):
            command += ["-global", item]
    if only_migratable:
        command.append("-only-migratable")
    row = {"name": name, "command": command, "launch_attempted": False, "exit_code": None}
    report["rejected_configurations"].append(row)
    with (directory / "qemu.stdout").open("xb") as output, (directory / "qemu.stderr").open("xb") as error:
        row["launch_attempted"] = True
        result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=output, stderr=error,
                                timeout=10, preexec_fn=file_limit)
    row["exit_code"] = result.returncode
    stdout = snapshot(directory / "qemu.stdout", FILE_LIMIT)[0]
    stderr = snapshot(directory / "qemu.stderr", FILE_LIMIT)[0]
    row.update(stdout=identity(stdout), stderr=identity(stderr),
               stderr_tail=stderr[-1024:].decode("utf-8", errors="replace"))
    require(result.returncode != 0 and not stdout and expected.encode("ascii") in stderr,
            "configuration did not reject at its expected gate: " + name)
    checked(report, "configuration-" + name)


def incoming_blocks(qemu, out, report):
    stream = out / "owned-invalid-migration.bin"
    stream.write_bytes(b"not-vm!\n")
    records = []
    for mode in ("off", "on"):
        rig = Rig(qemu, out / ("incoming-" + mode), None, mode, report, incoming=True)
        try:
            rig.monitor("migrate-incoming", {"uri": "file:" + str(stream), "exit-on-error": False})
            deadline = time.monotonic() + 5
            while True:
                value = rig.monitor("query-migrate")
                if value.get("status") == "failed":
                    break
                require(time.monotonic() < deadline, "incoming failure exceeded its finite wait")
                time.sleep(0.01)
            message = value.get("error-desc")
            require(type(message) is str and len(message.encode()) <= 4096 and
                    ((VMSTATE in message) is (mode == "on")),
                    "incoming did not distinguish HFI refusal from the ordinary invalid stream")
            records.append({"mode": mode, "status": "failed", "error": message})
        finally:
            clean_close(rig, allow_stderr=True)
    checked(report, "selected-incoming-refusal", observations=records, valid_stream_tested=False)


EXPECTED_CHECKS = {
    "default-absent-and-off", "reference-sid-0x2100", "reference-sid-0x2500",
    "no-backend-no-ring-progress", "clock-and-digital-gate-barriers", "real-power-barrier",
    "two-provider-reset-or", "translated-table-validation", "translation-fault-is-smmu-irq",
    "permission-fault-is-smmu-irq", "unmatched-stream-rejected-before-dma",
    "bypass-rejected-before-dma", "selected-migrate-refusal", "selected-loadvm-refusal",
    "configuration-missing-sid", "configuration-sid-without-selector",
    "configuration-invalid-sid", "configuration-provider-disabled",
    "configuration-only-migratable", "selected-incoming-refusal",
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--qemu", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    repo, qemu, out = args.repo.resolve(), args.qemu.resolve(), args.out.resolve()
    require(not out.is_relative_to(repo) and not repo.is_relative_to(out),
            "owned output must be outside the source checkout")
    require(all(len(os.fsencode(path)) <= 1024 for path in (repo, qemu, out)), "path bound exceeded")
    out.mkdir(parents=True, exist_ok=False)
    report = {
        "schema": "tb371fc-venus-hfi-board-smoke-v1", "passed": False,
        "synthetic_mailbox_only": True, "linux_guest_executed": False,
        "firmware_input_used": False, "firmware_executed": False, "backend_attached": False,
        "native_probe_qualified": False, "pas9_qualified": False,
        "hfi_initialization_qualified": False, "physical_or_guest_runtime_qualified": False,
        "icc_sync_qualified": False, "strict_l3_qualified": False,
        "actual_vpu_master_identified": False, "silicon_reset_image_qualified": False,
        "cpu_irq_delivery_observed": False, "irq_output_intercepted": False,
        "successful_migration_or_restore_qualified": False,
        "source_qemu_and_payload_retained": False, "access_count": 0,
        "first_accesses": [], "last_accesses": [], "last_access": None,
        "checks": [], "processes": [], "rejected_configurations": [],
    }
    source_before = qemu_before = None
    payload_record = None
    try:
        source_before = source_snapshot(repo)
        raw_qemu, qemu_before = snapshot(qemu, 256 * 1024 * 1024)
        require(raw_qemu[:6] == b"\x7fELF\x02\x01", "QEMU must be a real 64-bit little-endian ELF")
        report["sources"], report["qemu"] = source_before, qemu_before
        payload, payload_record = prepare(out)
        report["payload"] = payload_record
        default_controls(qemu, out, payload, report)
        board_route(qemu, out, payload, report, 0x2100, full=True)
        board_route(qemu, out, payload, report, 0x2500, full=False)
        selected = ",venus-hfi-reference=on,venus-hfi-sid=0x2100"
        rejected_start(qemu, out, report, "missing-sid", ",venus-hfi-reference=on",
                       "requires an explicit")
        rejected_start(qemu, out, report, "sid-without-selector", ",venus-hfi-sid=0x2100",
                       "the SID requires the selector")
        rejected_start(qemu, out, report, "invalid-sid",
                       ",venus-hfi-reference=on,venus-hfi-sid=0x2101", "must be reference")
        rejected_start(qemu, out, report, "provider-disabled", selected,
                       "venus-hfi-observation requires enabled-reference=on", omit_videocc=True)
        rejected_start(qemu, out, report, "only-migratable", selected,
                       VMSTATE, only_migratable=True)
        incoming_blocks(qemu, out, report)
        require({row["name"] for row in report["checks"]} == EXPECTED_CHECKS and
                len(report["checks"]) == len(EXPECTED_CHECKS) and
                all(row["passed"] is True for row in report["checks"]),
                "finite board check inventory differs")
        report["passed"] = True
    except Exception as exc:
        report["error"] = type(exc).__name__ + ": " + str(exc)[:1024]
    finally:
        try:
            require(source_before is not None and qemu_before is not None and payload_record is not None
                    and source_snapshot(repo) == source_before
                    and snapshot(qemu, 256 * 1024 * 1024)[1] == qemu_before
                    and all(snapshot(out / name, FILE_LIMIT)[1] == before
                            for name, before in payload_record["files"].items()),
                    "final named source, QEMU or owned payload retention failed")
            report["source_qemu_and_payload_retained"] = True
        except Exception as exc:
            report["passed"] = False
            report["retention_error"] = type(exc).__name__ + ": " + str(exc)[:1024]
        emitted = len(report["first_accesses"]) + len(report["last_accesses"])
        report["access_samples"] = {"limit": 16, "emitted": emitted,
                                   "omitted": report["access_count"] - emitted,
                                   "ordering": "owned request issue order, not cross-vCPU causality"}
        encoded = (json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()
        require(len(encoded) <= REPORT_LIMIT, "128 KiB finite smoke report budget exceeded")
        (out / "report.json").write_bytes(encoded)
    summary = {key: report[key] for key in (
        "passed", "access_count", "access_samples", "source_qemu_and_payload_retained", "last_access")}
    summary["checks"] = len(report["checks"])
    summary.update({key: report[key][:512] for key in ("error", "retention_error") if key in report})
    print(json.dumps(summary))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
