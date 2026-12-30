#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Bounded compiled-QEMU EL3 isolation, native SMC, reset and loader checks."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import re
import socket
import struct
import subprocess
import time

ROOT = Path(__file__).resolve().parent
REPORT = 0x80001000
RAM_MAP = "0x14680000/0x10000"
X0, X1 = 0x123456789, 0x23456789A


def digest(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for b in iter(lambda: f.read(1024 * 1024), b""):
            h.update(b)
    return h.hexdigest()


class QMP:
    def __init__(self, proc, path):
        self.proc = proc
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(8)
        deadline = time.monotonic() + 8
        while True:
            try:
                self.sock.connect(str(path))
                break
            except (FileNotFoundError, ConnectionRefusedError):
                if proc.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError("QEMU did not expose QMP")
                time.sleep(0.02)
        self.stream = self.sock.makefile("rwb", buffering=0)
        assert "QMP" in self._read()
        self.seq = 0
        self.call("qmp_capabilities")

    def _read(self):
        line = self.stream.readline()
        if not line:
            raise RuntimeError("QMP disconnected")
        return json.loads(line)

    def call(self, cmd, args=None):
        self.seq += 1
        ident = self.seq
        self.stream.write((json.dumps({"execute": cmd, "arguments": args or {},
                                      "id": ident}) + "\n").encode())
        while True:
            msg = self._read()
            if msg.get("id") == ident:
                if "error" in msg:
                    raise RuntimeError(msg["error"])
                return msg["return"]

    def get(self, path, prop):
        return self.call("qom-get", {"path": path, "property": prop})

    def close(self):
        self.stream.close()
        self.sock.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--qemu", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--cross-prefix", default="aarch64-linux-gnu-")
    args = ap.parse_args()
    out = args.out.resolve()
    out.mkdir(exist_ok=False)
    binary = args.qemu.resolve()
    before = digest(binary)
    fixture = ROOT / "fixtures" / "secure-el3"
    obj, elf = out / "probe.o", out / "probe.elf"
    subprocess.run([args.cross_prefix + "as", "-o", str(obj),
                    str(fixture / "probe.S")], check=True, timeout=15)
    subprocess.run([args.cross_prefix + "ld", "-T", str(fixture / "probe.ld"),
                    "-o", str(elf), str(obj)], check=True, timeout=15)
    nm = subprocess.check_output([args.cross_prefix + "nm", "-n", str(elf)],
                                 text=True, timeout=10)
    symbols = {row[2]: int(row[0], 16) for line in nm.splitlines()
               if len(row := line.split()) == 3}
    image = elf.read_bytes()
    checks = []

    def options(path=elf, *, extra=None, omit=(), sha=None, region=RAM_MAP):
        vals = {
            "secure-el3": "on",
            "secure-ram-regions": region,
            "secure-firmware-sha256": sha or digest(path),
            "secure-reset-x0": hex(X0),
            "secure-reset-x1": hex(X1),
        }
        vals.update(extra or {})
        return "tb371fc," + ",".join(f"{k}={v}" for k, v in vals.items()
                                     if k not in omit)

    def argv(machine):
        return [str(binary), "-M", machine, "-m", "128M", "-smp", "8",
                "-accel", "tcg,thread=single", "-display", "none",
                "-serial", "none", "-monitor", "none", "-S",
                "-d", "guest_errors,unimp"]

    def session(name, machine, bios=None):
        sock = out / (name + ".sock")
        stderr = (out / (name + ".stderr")).open("wb")
        cmd = argv(machine) + ["-qmp", f"unix:{sock},server=on,wait=off"]
        if bios is not None:
            cmd += ["-bios", str(bios)]
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=stderr)
        try:
            q = QMP(proc, sock)
        except BaseException as exc:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=5)
            stderr.close()
            detail = (out / (name + ".stderr")).read_text(errors="replace")
            raise RuntimeError(
                f"QEMU {name} startup failed (exit {proc.returncode}): "
                f"{detail.strip() or 'no stderr'}"
            ) from exc
        return proc, q, stderr

    def finish(proc, q, stderr):
        try:
            q.call("quit")
            proc.wait(timeout=5)
            assert proc.returncode == 0
        finally:
            q.close()
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=5)
            stderr.close()

    proc, q, stderr = session("default", "tb371fc")
    try:
        assert q.get("/machine/cpu0", "has_el3") is False
        assert q.get("/machine/cpu0", "psci-conduit") == 1
        assert q.get("/machine/gic", "has-security-extensions") is False
        checks.append("default EL3 off / QEMU SMC PSCI / nonsecure GIC unchanged")
    finally:
        finish(proc, q, stderr)

    proc, q, stderr = session("native", options(), elf)
    snapshots = []
    try:
        assert q.get("/machine/cpu0", "has_el3") is True
        assert q.get("/machine/cpu0", "psci-conduit") == 0
        assert q.get("/machine/gic", "has-security-extensions") is True
        for i in range(1, 8):
            assert q.get(f"/machine/cpu{i}", "start-powered-off") is True
        checks.append("EL3 / secure GIC / native SMC / secondary power policy")

        for attempt in range(2):
            if attempt:
                q.call("system_reset")
            q.call("cont")
            deadline = time.monotonic() + 8
            while True:
                q.call("stop")
                assert q.call("query-status")["running"] is False
                path = out / f"report-{attempt}.bin"
                q.call("pmemsave", {"val": REPORT, "size": 176,
                                    "filename": str(path)})
                words = list(struct.unpack("<22Q", path.read_bytes()))
                # A stale completed report survives normal-RAM reset. Only
                # accept completion from this fresh fixture generation.
                if words[16] and words[20] == attempt + 1:
                    break
                if time.monotonic() >= deadline:
                    raise AssertionError("architecture fixture did not finish")
                q.call("cont")
                time.sleep(0.02)
            assert words[16] == 0x4F4B, words
            assert words[1:3] == [X0, X1], words
            assert words[3] == 0xC, words
            assert words[4] == 0x1122334455667788, words
            assert words[5] == 0, words  # BSS restored even after guest wrote it.
            assert words[6:9] == [2, 0x84000000, 0x42000603], words
            assert words[9:11] == [0x17, 0xC], words
            assert words[11] & 0x1F == 5, words
            assert words[12] == 4, words
            assert words[13] >> 26 == 0x25, words
            assert words[13] & 0x3F == 0x10, words
            assert words[14] == symbols["secure_marker"], words
            assert words[17:19] == [0x13579BDF, 0x13579BDF], words
            snapshots.append({"attempt": attempt, "report_words": words,
                              "report_sha256": digest(path)})
        checks += [
            "ELF entry starts in EL3 with exact caller x0/x1",
            "PSCI and QSEE-numbered SMCs execute guest EL3 vector and return",
            "nonsecure EL1 cannot read secure RAM: synchronous external abort",
            "system reset restores firmware bytes, zero BSS and reset arguments",
        ]
    finally:
        finish(proc, q, stderr)

    proc, q, stderr = session("release-all", options(
        extra={"secure-release-all": "on"}), elf)
    try:
        for reset in (False, True):
            if reset:
                q.call("system_reset")
            for i in range(8):
                assert not q.get(f"/machine/cpu{i}", "start-powered-off")
            text = q.call("human-monitor-command",
                          {"command-line": "info registers -a"})
            pcs = [int(v, 16) for v in re.findall(r"\bPC=([0-9a-f]+)", text)]
            entry = struct.unpack_from("<Q", image, 24)[0]
            assert pcs == [entry] * 8, pcs
        checks.append("secure-release-all starts eight CPUs at the entry")
    finally:
        finish(proc, q, stderr)

    def reject(name, text, *, data=None, extra=None, omit=(), sha=None,
               region=RAM_MAP, tail=()):
        path = elf
        if data is not None:
            path = out / (name + ".elf")
            path.write_bytes(data)
        cmd = argv(options(path, extra=extra, omit=omit, sha=sha, region=region))
        result = subprocess.run(cmd + ["-bios", str(path), *tail],
                                capture_output=True, timeout=8)
        message = result.stderr.decode(errors="replace")
        (out / (name + ".stderr")).write_text(message)
        assert result.returncode != 0 and text in message, (name, message)
        checks.append("reject " + name)

    def altered(offset, fmt, value):
        result = bytearray(image)
        struct.pack_into(fmt, result, offset, value)
        return result

    phoff = struct.unpack_from("<Q", image, 32)[0]
    phsize, phnum = struct.unpack_from("<HH", image, 54)
    loads = [phoff + i * phsize for i in range(phnum)
             if struct.unpack_from("<I", image, phoff + i * phsize)[0] == 1]
    p0, p1 = loads[:2]
    base0 = struct.unpack_from("<Q", image, p0 + 24)[0]
    filesize0 = struct.unpack_from("<Q", image, p0 + 32)[0]

    reject("pin-mismatch", "SHA-256 pin mismatch", sha="0" * 64)
    alone = subprocess.run(argv("tb371fc,secure-release-all=on"),
                           capture_output=True, text=True, timeout=8)
    assert alone.returncode and "require secure-el3=on" in alone.stderr, alone
    checks.append("reject release-all-alone")
    reject("missing-x0", "must both be explicit", omit=("secure-reset-x0",))
    reject("negative-x1", "must both be explicit",
           extra={"secure-reset-x1": "-1"})
    reject("normal-ram-overlap", "overlaps nonsecure", region="0x80000000/0x10000")
    reject("mmio-overlap", "overlaps nonsecure", region="0x100000/0x1000")
    reject("late-imem-overlap", "overlaps nonsecure", region="0x146bf000/0x1000")
    reject("region-overlap", "regions 0 and 1 overlap",
           region=RAM_MAP + ":0x14688000/0x1000")
    reject("region-unaligned", "page aligned", region="0x14680001/0x1000")
    reject("region-wrap", "32-bit physical", region="0xfffff000/0x2000")
    reject("region-budget", "at most 64 MiB", region="0x10000000/0x4100000")
    reject("dynamic-elf", "ET_EXEC", data=altered(16, "<H", 3))
    reject("wrong-architecture", "AArch64", data=altered(18, "<H", 40))
    reject("bad-phdr-table", "program headers",
           data=altered(32, "<Q", len(image) + 64))
    reject("entry-outside-file", "file-backed",
           data=altered(24, "<Q", base0 + ((filesize0 + 3) & ~3)))
    reject("nonidentity-load", "program header",
           data=altered(p0 + 16, "<Q", base0 + 4))
    reject("segment-straddle", "wholly inside",
           data=altered(p0 + 40, "<Q", 0x11000))
    overlap = bytearray(image)
    struct.pack_into("<Q", overlap, p1 + 16, base0)
    struct.pack_into("<Q", overlap, p1 + 24, base0)
    struct.pack_into("<Q", overlap, p1 + 48, 1)
    reject("segment-overlap", "load segments overlap", data=overlap)
    reject("file-overrun", "exceeds file",
           data=altered(p0 + 32, "<Q", len(image) + 1))
    reject("truncated-header", "regular ELF file", data=image[:60])
    reject("kernel-mixing", "excludes", tail=("-kernel", str(elf)))
    reject("migration-abi", "qualified migration ABI", tail=("-only-migratable",))

    assert digest(binary) == before
    result = {
        "schema": "tb371fc-secure-el3-compiled-checks-v1",
        "qemu_sha256": before, "binary_unchanged": True,
        "synthetic_fixture_sha256": digest(elf),
        "fixture_source_sha256": digest(fixture / "probe.S"),
        "runner_sha256": digest(Path(__file__)),
        "checks": checks, "passed": len(checks), "snapshots": snapshots,
        "original_firmware_executed": False,
        "vendor_handoff_inferred": False,
        "qsee_service_implemented": False,
    }
    receipt = out / "result.json"
    receipt.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({"passed": len(checks), "receipt": str(receipt),
                      "sha256": digest(receipt)}))


if __name__ == "__main__":
    main()
