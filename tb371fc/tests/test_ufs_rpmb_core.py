#!/usr/bin/env python3
"""Compile and exercise actual RPMB core/file code with an independent oracle.

This is a host protocol/persistence test. The separate QEMU test checks UTP,
PRDT, SMMU/IRQ and migration entry points. Neither test exercises a TEE.
"""
# SPDX-License-Identifier: GPL-2.0-or-later
from __future__ import annotations
import argparse
import ctypes as C
import errno
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import struct
import subprocess

ROOT = Path(__file__).resolve().parents[2]


def frame(kind, *, key=None, data=None, nonce=None, counter=0, address=0, count=0):
    b = bytearray(512)
    if key is not None:
        b[196:228] = key
    if data is not None:
        b[228:484] = data
    if nonce is not None:
        b[484:500] = nonce
    struct.pack_into(">IHHHH", b, 500, counter, address, count, 0, kind)
    return bytes(b)


def signed(frames, key):
    message = b"".join(b[228:] for b in frames)
    last = bytearray(frames[-1])
    last[196:228] = hmac.digest(key, message, "sha256")
    return frames[:-1] + [bytes(last)]


def decode(b):
    return struct.unpack_from(">IHHHH", b, 500)


def authenticated(frames, key):
    return hmac.compare_digest(frames[-1][196:228],
                               hmac.digest(key, b"".join(b[228:] for b in frames),
                                           "sha256"))


class Device:
    def __init__(self, lib, path):
        self.lib, self.path = lib, path
        self.p = lib.rpmb_test_open(os.fsencode(path))
        if not self.p:
            raise OSError(-lib.rpmb_test_error(), "RPMB test open failed")

    def out(self, frames):
        return self.lib.rpmb_test_out(self.p, C.create_string_buffer(b"".join(frames)),
                                      len(frames))

    def read(self, n=1, consume=True):
        b = C.create_string_buffer(512 * n)
        ret = self.lib.rpmb_test_in(self.p, b, n, consume)
        return ret, [b.raw[i * 512:(i + 1) * 512] for i in range(n)]

    def transact(self, frames, n=1):
        assert self.out(frames) == 0, "transport OUT rejected"
        if decode(frames[0])[4] in (1, 3):
            assert self.out([frame(5)]) == 0, "result request rejected"
        ret, result = self.read(n)
        assert ret == 0, "transport IN rejected"
        return result

    def close(self):
        if self.p:
            self.lib.rpmb_test_close(self.p)
            self.p = None


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--cc", default="cc")
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=False, mode=0o700)
    sources = [ROOT / "hw/ufs/rpmb-core.c",
               ROOT / "hw/ufs/rpmb-file.c",
               ROOT / "tb371fc/tests/ufs-rpmb/host-adapter.c"]
    so = args.out / "rpmblib.so"
    command = [args.cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-O1", "-g",
               "-fsanitize=undefined", "-fno-sanitize-recover=all", "-fPIC", "-shared",
               "-DUFS_RPMB_STANDALONE", "-I" + str(ROOT / "hw/ufs"),
               *map(str, sources), "-Wl,--wrap=fsync", "-Wl,--wrap=renameat",
               "-lcrypto", "-o", str(so)]
    subprocess.run(command, check=True)
    lib = C.CDLL(str(so))
    lib.rpmb_test_open.argtypes = [C.c_char_p]
    lib.rpmb_test_open.restype = C.c_void_p
    for name in ["rpmb_test_close", "rpmb_test_reset"]:
        getattr(lib, name).argtypes = [C.c_void_p]
    lib.rpmb_test_out.argtypes = [C.c_void_p, C.c_void_p, C.c_size_t]
    lib.rpmb_test_in.argtypes = [C.c_void_p, C.c_void_p, C.c_size_t, C.c_int]
    lib.rpmb_test_fail_fsync.argtypes = [C.c_int]
    checks = []
    devices = []

    def check(name, truth):
        if not truth:
            raise AssertionError(name)
        checks.append({"name": name, "passed": True})

    def device(name):
        d = Device(lib, args.out / name)
        devices.append(d)
        return d

    def counter(d, key):
        nonce = secrets.token_bytes(16)
        r = d.transact([frame(2, nonce=nonce)])[0]
        assert r[484:500] == nonce, "counter nonce mismatch"
        assert authenticated([r], key), "counter MAC mismatch"
        return decode(r)

    def write(d, key, number, address, chunks):
        req = signed([frame(3, data=data, counter=number, address=address,
                            count=len(chunks)) for data in chunks], key)
        return d.transact(req)[0]

    try:
        d = device("media.bin")
        check("no-unsolicited-response", d.read()[0] == -errno.EINVAL)
        nonce = secrets.token_bytes(16)
        r = d.transact([frame(2, nonce=nonce)])[0]
        check("unprogrammed-counter-and-nonce", decode(r) == (0, 0, 0, 7, 0x200)
              and r[484:500] == nonce and r[196:228] == bytes(32))
        r = d.transact([frame(4, nonce=nonce, count=1)])[0]
        check("unprogrammed-read-denied", decode(r)[3:] == (7, 0x400)
              and r[228:484] == bytes(256))
        r = d.transact([frame(3, count=1)])[0]
        check("unprogrammed-write-denied", decode(r)[3:] == (7, 0x300))
        key = secrets.token_bytes(32)
        r = d.transact([frame(1, key=key)])[0]
        check("key-programmed-durably", decode(r)[3:] == (0, 0x100)
              and r[196:228] == bytes(32))
        check("backing-private", d.path.stat().st_mode & 0o777 == 0o600)
        second = lib.rpmb_test_open(os.fsencode(d.path))
        check("exclusive-backend-lock", not second
              and -lib.rpmb_test_error() in (errno.EAGAIN, errno.EWOULDBLOCK))
        d.close()
        d = device("media.bin")
        r = d.transact([frame(1, key=secrets.token_bytes(32))])[0]
        check("reprogram-denied-after-reopen", decode(r)[3:] == (1, 0x100))
        check("programming-does-not-increment-counter", counter(d, key)[0] == 0)
        data = [bytes((i + 3) % 256 for i in range(256)),
                bytes((i * 7 + 1) % 256 for i in range(256))]
        r = write(d, key, 0, 23, data)
        check("two-block-write-increments-once", decode(r) == (1, 23, 0, 0, 0x300)
              and authenticated([r], key))
        nonce = secrets.token_bytes(16)
        r = d.transact([frame(4, nonce=nonce, address=23, count=2)], 2)
        check("real-multiblock-read-with-last-frame-mac",
              [b[228:484] for b in r] == data and authenticated(r, key)
              and r[0][196:228] == bytes(32)
              and all(b[484:500] == nonce and decode(b) == (0, 23, 2, 0, 0x400)
                      for b in r))
        r = write(d, key, 0, 23, [bytes(256)])
        check("stale-authenticated-counter-rejected", decode(r)[3] == 3
              and counter(d, key)[0] == 1)
        bad = bytearray(signed([frame(3, data=data[0], counter=1,
                                      address=23, count=1)], key)[0])
        bad[260] ^= 1
        r = d.transact([bytes(bad)])[0]
        check("tampered-mac-rejected", decode(r)[3] == 2 and counter(d, key)[0] == 1)
        req = signed([frame(3, data=data[0], counter=1, address=23, count=2),
                      frame(3, data=data[1], counter=1, address=24, count=2)], key)
        r = d.transact(req)[0]
        check("multiframe-address-consistency", decode(r)[3] == 1)
        r = write(d, key, 1, 511, data)
        check("cross-end-write-rejected", decode(r)[3] == 4)
        r = d.transact([frame(4, address=511, count=2)], 2)
        check("cross-end-read-rejected-without-data", all(decode(x)[3] == 4
              and x[228:484] == bytes(256) for x in r))
        r = d.transact([frame(4, address=23, count=65)])[0]
        check("declared-read-limit", decode(r)[3] == 1)
        req = signed([frame(3, data=data[0], counter=1, address=23, count=0)], key)
        check("zero-write-count-rejected", decode(d.transact(req)[0])[3] == 1)
        r = write(d, key, 1, 511, [data[1]])
        check("last-valid-block-written", decode(r)[3] == 0 and counter(d, key)[0] == 2)
        check("unknown-operation-does-not-succeed", decode(d.transact([frame(0x99)])[0])[3] == 1)
        assert d.out([frame(4, address=23, count=2)]) == 0
        ret, first = d.read(2, consume=False)
        ret2, again = d.read(2)
        check("prepare-does-not-consume-before-dma", ret == ret2 == 0 and first == again)
        lib.rpmb_test_reset(d.p)
        check("reset-clears-volatile-result", d.read()[0] == -errno.EINVAL)
        check("reset-keeps-key-counter-data", counter(d, key)[0] == 2 and
              [x[228:484] for x in d.transact([frame(4, address=23, count=2)], 2)] == data)
        d.close()
        d = device("media.bin")
        check("process-reopen-keeps-key-counter-data", counter(d, key)[0] == 2 and
              d.transact([frame(4, address=511, count=1)])[0][228:484] == data[1])
        d.close()

        # Explicit private backend fixture for exhaustion; no guest shortcut.
        image = bytearray((args.out / "media.bin").read_bytes())
        struct.pack_into(">I", image, 20, 0xfffffffe)
        image[64:96] = bytes(32)
        image[64:96] = hashlib.sha256(image).digest()
        (args.out / "media.bin").write_bytes(image)
        d = device("media.bin")
        r = write(d, key, 0xfffffffe, 0, [data[0]])
        check("last-counter-increment-is-not-wrapped", decode(r)[0] == 0xffffffff
              and decode(r)[3] == 0x80 and authenticated([r], key))
        r = write(d, key, 0xffffffff, 0, [data[1]])
        check("expired-counter-write-denied", decode(r)[3] == 0x85 and
              d.transact([frame(4, count=1)])[0][228:484] == data[0])
        d.close()

        for stage in ("data-fsync", "rename", "directory-fsync"):
            d = device(stage + ".bin")
            private_key = secrets.token_bytes(32)
            assert decode(d.transact([frame(1, key=private_key)])[0])[3] == 0
            if stage == "rename":
                lib.rpmb_test_fail_rename()
            else:
                lib.rpmb_test_fail_fsync(1 if stage == "data-fsync" else 2)
            req = signed([frame(3, data=data[0], address=7, count=1)], private_key)
            check(stage + "-failure-not-acknowledged", d.out(req) == -errno.EIO)
            lib.rpmb_test_reset(d.p)
            check(stage + "-failure-latched-through-reset",
                  d.out([frame(2)]) == -errno.EIO)
            d.close()
            d = device(stage + ".bin")
            expected_counter = 1 if stage == "directory-fsync" else 0
            check(stage + "-reopen-complete-old-or-new-state",
                  counter(d, private_key)[0] == expected_counter and
                  d.transact([frame(4, address=7, count=1)])[0][228:484] ==
                  (data[0] if expected_counter else bytes(256)))
            d.close()

        damaged = args.out / "damaged.bin"
        damaged.write_bytes(b"existing input must never be formatted")
        damaged.chmod(0o600)
        before = damaged.read_bytes()
        p = lib.rpmb_test_open(os.fsencode(damaged))
        check("invalid-existing-file-preserved", not p and damaged.read_bytes() == before)
        damaged.write_bytes((args.out / "media.bin").read_bytes())
        b = bytearray(damaged.read_bytes()); b[-1] ^= 1; damaged.write_bytes(b)
        check("corrupt-digest-rejected", not lib.rpmb_test_open(os.fsencode(damaged)))
        link = args.out / "link.bin"
        link.symlink_to("media.bin")
        check("symlink-media-rejected", not lib.rpmb_test_open(os.fsencode(link)))
        os.link(args.out / "media.bin", args.out / "hardlink.bin")
        check("hardlinked-media-rejected", not lib.rpmb_test_open(os.fsencode(args.out / "hardlink.bin")))
        check("temporary-images-removed", not list(args.out.glob("*.tmp")))
        result = {"schema": "tb371fc-ufs-rpmb-host-v1", "scope": "host core/file only",
                  "passed": True, "checks": checks, "check_count": len(checks),
                  "qemu_executed": False, "tee_executed": False,
                  "sources": [{"path": str(p), "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
                              for p in sources], "compile": command}
        (args.out / "result.json").write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps({"passed": True, "checks": len(checks), "scope": result["scope"]}))
    finally:
        for d in devices:
            d.close()


if __name__ == "__main__":
    main()
