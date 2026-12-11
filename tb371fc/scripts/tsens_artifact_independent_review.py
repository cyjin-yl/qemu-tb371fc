#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Read one pinned, already completed TSENS artifact without executing its contents.

This is an independent stdlib reader, not an import of the Linux consumer or its
judge. It reconstructs expectations from the pinned Linux TSENS driver, thermal
core, compiled DT and QEMU reference reset contract. The observed stream must
match those expectations; a source-derived expectation is not a measurement.

Only the fixed public ZIP is accepted. No QEMU, guest, compiler, device, model
mutation, signature operation, production validator or artifact program runs.
All domains use the same immutable member bytes. A final read only checks that
the retained ZIP/metadata/source did not change; it cannot replace qualified data.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import posixpath
import re
import stat
import struct
import zipfile
import zlib

REPOSITORY = "cyjin-yl/qemu-tb371fc"
SOURCE_HEAD = "35bcc0c3fc544d9896dd2f890ab652d509f9e56d"
SOURCE_TREE = "a7b71c9278f890bcbae44f75af8f9bdc6e5480d7"
SOURCE_RUN = 48729596418
ARTIFACT_ID = 16492744217
ARTIFACT_NAME = "tb371fc-tsens-runtime-" + SOURCE_HEAD + "-1"
ARTIFACT_EXPIRY = "2026-12-25T06:38:06Z"
REVIEW_BRANCH = "codex/tsens-raw-review-20261211-847964cc"
PROFILE = "mm8013-ktz-pdc-llcc-adc5-28-tsens-reference-v1"
LINUX_COMMIT = "62405dd519b2fffc7e9b5db1d90227a67990ff42"
LINUX_TREE = "80be06000dbc027356f312028cede1ff4c949507"
QEMU_COMMIT = "9f8539a394892f920ddaf5543a29d8ff4ac9163a"
QEMU_TREE = "fd9a87841f2de42a82c7baff3c56ee5ffdf84f8a"
QEMU_CLAIM = {
    "bytes": 69900936,
    "sha256": "4a783781af80ddfd719f79b4d17050c4f12ddd94daf0dc068db9476521a83605",
}
IMAGE_CLAIM = {
    "bytes": 38371336,
    "sha256": "f43cf4aed1fbd5e9152b8dd31bb42c3c6be5501df024726eb386aa3b275ddddd",
}
GUARD_SHA = "6f8523d95702bf13307f6a8d01427dda7a7556c2bfaf4eef4c0a9d4e488e81ad"
CONFIGURATION = {
    "provenance": "synthetic", "version_word": 0x20030000,
    "temperature_millicelsius": 25000, "boot_enable_mask": 0xffff,
}
# These are pins from the completed source run, not independently observed here
# until the exact archive/member bytes have actually been read and hashed.
ZIP_PIN = {"bytes":2499783,"sha256":"10ac3fbdde27dadb83ec0303ffde6d8741e34e9a8de684baff4ad6d3ef6f2047"}
SERIAL_PIN = {"bytes":169086,"sha256":"8e89d734c4688d5eaee954293e4787ad6ff155c9f75c32bba2a13f700ebce207"}
TRACE_PIN = {"bytes":17445331,"sha256":"ceba5905bb2951abded00ea094fa99dcc5cf0a14ee7c4c20cca242a91ffd8667"}
RUN_PIN = {"bytes":136916,"sha256":"da02b6c58d2b78ebf958160b4538a46a2ada6abff9065fe2e5ed90fe8e43169e"}
LAUNCH_PIN = {"bytes":28444,"sha256":"05e4330a905cad61d68c9a46ad65f4eb8b70e2bb313e96dd82e237a1506f65f9"}
BUILD_PIN = {"bytes":23934,"sha256":"5ebcc41ef946c46da6803fe12327ff86e5ffdf5e5ddb085e401834f109d8120a"}
MODULES = {
    "aux-bridge.ko": {
        "bytes": 61561,
        "sha256": "ea859319fe96583a969fd580ceca3e28ee3523d1169a9f6cbb7ad62756ef509d"
    },
    "ctn730-wlc.ko": {
        "bytes": 94001,
        "sha256": "6c3812af0988c4cd53e3616972b60e9ae1c2ddf8c8ea9f4a37feb07571f495b2"
    },
    "drm.ko": {
        "bytes": 3545321,
        "sha256": "8fc49a2824881dd92bb953148d868e2b4a7ecb2774ab4c3073ab27879fda61f8"
    },
    "drm_display_helper.ko": {
        "bytes": 892041,
        "sha256": "410930af58d6039e5a367a94b3daf1b54fac306c22c10a9f3e844e6b65bf9504"
    },
    "drm_kms_helper.ko": {
        "bytes": 1205361,
        "sha256": "fbe479b5a38c1502b6463218209e61535aa67157cd3242db8af6bf8e74a8a8d5"
    },
    "drm_panel_orientation_quirks.ko": {
        "bytes": 43433,
        "sha256": "3d8a6b046a03cf35d791433a19f5c7d20e1766537e4140d737a3623e712b613c"
    },
    "gt9772.ko": {
        "bytes": 62433,
        "sha256": "d968ca936d2e55c73d4576db339df3c6dc37a53b2f13cf3b7b141b8ac519956a"
    },
    "hi1339.ko": {
        "bytes": 64497,
        "sha256": "223baa7d669eb859b0ac99b462f269c3d50ab79aa1b24f5e93bea38ba0a4dfc0"
    },
    "nt36523_ts.ko": {
        "bytes": 232265,
        "sha256": "a032087cf8d61926cf6a0b28009cd91b0a5876164dd765c976e33ced681f379c"
    },
    "panel-novatek-nt36523.ko": {
        "bytes": 366689,
        "sha256": "5009a8653c00f8a59a63799c0da267dbcbec9a5ec197a5a3e29dead934e8e758"
    },
    "ps5169.ko": {
        "bytes": 87641,
        "sha256": "25ab7d76c0d4943f4f3925ae71ec77e77b235c8128a06ee9266d1bf0ba22ea90"
    },
    "s5k4h7.ko": {
        "bytes": 89673,
        "sha256": "cf1bc581216323ec403ea674f0a07803840ec8e9199175eacd43f6f8d5c184ba"
    },
    "snd-soc-tfa98xx.ko": {
        "bytes": 846513,
        "sha256": "0c16f2cea162e4b2b84717cb34d70869be1417b011b53af11a9044b4705f8b3e"
    },
    "tb371fc-ktz8866.ko": {
        "bytes": 70281,
        "sha256": "213aee1fdec7f877684f0ffed2a7fd7f584c57a6c6580dca7f85f5a1325c6d10"
    },
    "v4l2-cci.ko": {
        "bytes": 51129,
        "sha256": "8a33995fb604f6d63a0aee1e5fbe77da2479b5ec069caf6433c20300b9fb471d"
    }
}
EXPECTATION_SOURCES = {
    "hw/misc/qcom-tsens24xx.c": {
        "repository": "cyjin-yl/qemu-tb371fc",
        "ref": "9f8539a394892f920ddaf5543a29d8ff4ac9163a",
        "url": "https://github.com/cyjin-yl/qemu-tb371fc/blob/9f8539a394892f920ddaf5543a29d8ff4ac9163a/hw/misc/qcom-tsens24xx.c",
        "git_blob": "91925aaad9552ba4672811fecd58f0cfb00df4c1",
        "bytes": 33051,
        "sha256": "024206f26d5e49c17742e67086081d66b3054a71b3fea46d6655d9a9520b58f6"
    },
    "drivers/thermal/qcom/tsens-v2.c": {
        "repository": "gregkh/linux",
        "ref": "v6.12.114",
        "url": "https://github.com/gregkh/linux/blob/v6.12.114/drivers/thermal/qcom/tsens-v2.c",
        "git_blob": "0cb7301eca6e93cf5bc07fe3706730a32a5fb822",
        "bytes": 4570,
        "sha256": "9c6603dc6fff25f4c191e148df28edc08f2b35e0f556bc20dc9a1986759442f9"
    },
    "drivers/thermal/qcom/tsens.c": {
        "repository": "gregkh/linux",
        "ref": "v6.12.114",
        "url": "https://github.com/gregkh/linux/blob/v6.12.114/drivers/thermal/qcom/tsens.c",
        "git_blob": "5f62e17be8498354fe3038b9b904749b5f04c4b5",
        "bytes": 36471,
        "sha256": "c69db793d439d22959a3247c5956155ebfe9137a30d6feb4c490cffb0d77a161"
    },
    "drivers/thermal/thermal_trip.c": {
        "repository": "gregkh/linux",
        "ref": "v6.12.114",
        "url": "https://github.com/gregkh/linux/blob/v6.12.114/drivers/thermal/thermal_trip.c",
        "git_blob": "b53fac333ec5dedb6f4821fd4b56be4215fd94cd",
        "bytes": 3273,
        "sha256": "42164dab881ebc9914745f9841ead9fc5dc3d658b554474d5cc7101f0d4bf1eb"
    },
    "drivers/thermal/thermal_core.c": {
        "repository": "gregkh/linux",
        "ref": "v6.12.114",
        "url": "https://github.com/gregkh/linux/blob/v6.12.114/drivers/thermal/thermal_core.c",
        "git_blob": "eea50e05c45cce5722140b791177fc3c09223b68",
        "bytes": 48830,
        "sha256": "36c8d8ae4f00f3d95fec5827a21db10cee10029615826b79bad323d02a4a524a"
    },
    "docs/research/2026-12-09/evidence/round17-modules.tsv": {
        "repository": "cyjin-yl/TB371FC-6.12",
        "ref": "62405dd519b2fffc7e9b5db1d90227a67990ff42",
        "url": "https://github.com/cyjin-yl/TB371FC-6.12/blob/62405dd519b2fffc7e9b5db1d90227a67990ff42/docs/research/2026-12-09/evidence/round17-modules.tsv",
        "git_blob": "69a36ec4095fdc290c841e27e3d3c5c484cbe769",
        "bytes": 1417,
        "sha256": "1f0fc946ea73b01561607a1efdf9adf324f1c28594585797e1ec3c2c092f6c96"
    },
    "scripts/research/system-kernel/research7-rpmh-clock/mm8013_ktz_consumer_init.c": {
        "repository": "cyjin-yl/TB371FC-6.12",
        "ref": "62405dd519b2fffc7e9b5db1d90227a67990ff42",
        "url": "https://github.com/cyjin-yl/TB371FC-6.12/blob/62405dd519b2fffc7e9b5db1d90227a67990ff42/scripts/research/system-kernel/research7-rpmh-clock/mm8013_ktz_consumer_init.c",
        "git_blob": "fe46eba9f85e2b675666719fc97ecb15d2611589",
        "bytes": 74855,
        "sha256": "f22758e6d5b9073656cecc3148a65c898cb9f636e12bfc236b9b4e3f8c3ad5f7"
    },
    "system/trace-events": {
        "repository": "cyjin-yl/qemu-tb371fc",
        "ref": "9f8539a394892f920ddaf5543a29d8ff4ac9163a",
        "url": "https://github.com/cyjin-yl/qemu-tb371fc/blob/9f8539a394892f920ddaf5543a29d8ff4ac9163a/system/trace-events",
        "git_blob": "51b4a4679a21079d25cef0f630672a1389c73525",
        "bytes": 4503,
        "sha256": "76981e7ec02d80502473d44aaac37be7501d9b25064ea57f09197fb0b50d852c"
    },
    "scripts/tracetool/backend/log.py": {
        "repository": "cyjin-yl/qemu-tb371fc",
        "ref": "9f8539a394892f920ddaf5543a29d8ff4ac9163a",
        "url": "https://github.com/cyjin-yl/qemu-tb371fc/blob/9f8539a394892f920ddaf5543a29d8ff4ac9163a/scripts/tracetool/backend/log.py",
        "git_blob": "9e3e5046f5f66f72079a0241b511d2f5f9fd33b0",
        "bytes": 1691,
        "sha256": "9fe110b96a385766a34deb584239ff4a4e603de97f9d5dc14fe3a54667746965"
    },
    "hw/intc/trace-events": {
        "repository": "cyjin-yl/qemu-tb371fc",
        "ref": "9f8539a394892f920ddaf5543a29d8ff4ac9163a",
        "url": "https://github.com/cyjin-yl/qemu-tb371fc/blob/9f8539a394892f920ddaf5543a29d8ff4ac9163a/hw/intc/trace-events",
        "git_blob": "e7d6c3044870d548b3c38dc588fba67996457a78",
        "bytes": 33058,
        "sha256": "cb256390d48293793eeccaf5c1287734b7a647a4f0f0f20df0e15515e4b15d21"
    }
}

MIB = 1024 * 1024
PREFIX = "tsens-runtime/"
SELECTED = {
    "prepare.json": 2 * MIB, "result.json": 2 * MIB,
    "qemu-artifact-contract.json": 65536,
    "inputs/build.json": 2 * MIB, "inputs/init": 256 * 1024,
    "inputs/initramfs.cpio.gz": 4 * MIB,
    "inputs/consumer.dtb": MIB, "inputs/round17-baseline.dtb": MIB,
    "guest/run.json": 2 * MIB, "guest/launch.json": 2 * MIB,
    "guest/serial.log": MIB, "guest/pdc-mmio.log": 32 * MIB,
}
TM_BASES = (0x0c263000, 0x0c265000)
SROT_BASES = (0x0c222000, 0x0c223000)
COUNTS = (16, 9)
ZONES = (
    (0, 0, "aoss0-thermal"),
    (0, 1, "cpu0-thermal"), (0, 2, "cpu1-thermal"),
    (0, 3, "cpu2-thermal"), (0, 4, "cpu3-thermal"),
    (0, 5, "cluster0-thermal"), (0, 6, "cluster1-thermal"),
    (0, 7, "cpu4-top-thermal"), (0, 8, "cpu5-top-thermal"),
    (0, 9, "cpu6-top-thermal"), (0, 10, "cpu7-top-thermal"),
    (0, 11, "cpu4-bottom-thermal"), (0, 12, "cpu5-bottom-thermal"),
    (0, 13, "cpu6-bottom-thermal"), (0, 14, "cpu7-bottom-thermal"),
    (0, 15, "gpu-top-thermal"),
    (1, 0, "aoss1-thermal"), (1, 1, "wlan-thermal"),
    (1, 2, "video-thermal"), (1, 3, "mem-thermal"),
    (1, 4, "q6-hvx-thermal"), (1, 5, "camera-thermal"),
    (1, 6, "compute-thermal"), (1, 7, "npu-thermal"),
    (1, 8, "gpu-bottom-thermal"),
)
TSENS_MARKER = "TB371FC_TSENS_REFERENCE_V1 "
MMIO = re.compile(
    r"memory_region_ops_(read|write) cpu (-?\d+) mr 0x[0-9a-f]+ "
    r"addr 0x([0-9a-f]+) value 0x([0-9a-f]+) size (\d+) name '([^']*)'"
)
IAR = re.compile(
    r"gicv3_icc_iar1_read GICv3 ICC_IAR1 read cpu 0x([0-9a-f]+) value 0x([0-9a-f]+)"
)


class ReviewError(Exception):
    """Only bounded source-authored codes are exposed in the finite report."""


def require(condition, code):
    if not condition:
        raise ReviewError(code)


def identity(raw):
    return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def projected_identity(value):
    require(type(value) is dict, "identity-object")
    require(type(value.get("bytes")) is int and value["bytes"] >= 0
            and type(value.get("sha256")) is str
            and re.fullmatch(r"[0-9a-f]{64}", value["sha256"]), "identity-fields")
    return {key: value[key] for key in ("bytes", "sha256")}


def snapshot(path, maximum):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        require(stat.S_ISREG(before.st_mode) and 0 < before.st_size <= maximum, "snapshot-file")
        raw = stream.read(maximum + 1)
        after = os.fstat(stream.fileno())
    fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
    require(all(getattr(before, key) == getattr(after, key) for key in fields)
            and len(raw) == after.st_size <= maximum, "snapshot-changed")
    return raw


def object_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, "json-duplicate-key")
            result[key] = value
        return result

    def nonfinite(_):
        raise ReviewError("json-nonfinite")
    value = json.loads(raw.decode("utf-8", errors="strict"),
                       object_pairs_hook=pairs, parse_constant=nonfinite)
    require(type(value) is dict, "json-object")
    return value


def uint(value, maximum=(1 << 64) - 1):
    require(type(value) is str and re.fullmatch(r"0|[1-9][0-9]*", value) is not None,
            "unsigned-decimal")
    number = int(value)
    require(number <= maximum, "unsigned-range")
    return number


def api_binding(run, artifact):
    require(type(run.get("id")) is int and run["id"] == SOURCE_RUN
            and run.get("head_sha") == SOURCE_HEAD and run.get("run_attempt") == 1
            and type(run.get("run_attempt")) is int and run.get("event") == "push"
            and run.get("status") == "completed" and run.get("conclusion") == "success"
            and type(run.get("repository")) is dict
            and run["repository"].get("full_name") == REPOSITORY
            and type(run.get("head_commit")) is dict
            and run["head_commit"].get("id") == SOURCE_HEAD
            and run["head_commit"].get("tree_id") == SOURCE_TREE, "source-run-api")
    require(type(artifact.get("id")) is int and artifact["id"] == ARTIFACT_ID
            and artifact.get("name") == ARTIFACT_NAME and artifact.get("expired") is False
            and type(artifact.get("size_in_bytes")) is int
            and artifact["size_in_bytes"] == ZIP_PIN["bytes"]
            and artifact.get("digest") == "sha256:" + ZIP_PIN["sha256"]
            and artifact.get("expires_at") == ARTIFACT_EXPIRY, "artifact-api")
    association = artifact.get("workflow_run")
    require(type(association) is dict and type(association.get("id")) is int
            and association["id"] == SOURCE_RUN
            and association.get("head_sha") == SOURCE_HEAD, "artifact-run-association")
    return {
        "run_id": SOURCE_RUN, "head": SOURCE_HEAD, "tree_from_run_api": SOURCE_TREE,
        "event": "push", "attempt": 1, "conclusion": "success",
        "artifact_id": ARTIFACT_ID, "name": ARTIFACT_NAME, "expires_at": ARTIFACT_EXPIRY,
    }


def read_zip(raw):
    require(identity(raw) == ZIP_PIN, "zip-identity")
    selected = {}
    with zipfile.ZipFile(io.BytesIO(raw), "r") as archive:
        infos = archive.infolist()
        require(0 < len(infos) <= 256, "zip-member-count")
        names, expanded = set(), 0
        for item in infos:
            name = item.filename
            clean = name[:-1] if item.is_dir() else name
            parts = clean.split("/")
            require(clean and not name.startswith("/") and "\\" not in name
                    and all(part not in ("", ".", "..") for part in parts)
                    and all(32 <= ord(char) < 127 for char in name)
                    and name not in names and not item.flag_bits & 1, "zip-member-name")
            names.add(name)
            mode = stat.S_IFMT(item.external_attr >> 16)
            require(mode in ((0, stat.S_IFDIR) if item.is_dir() else (0, stat.S_IFREG)),
                    "zip-member-type")
            require(0 <= item.file_size <= 32 * MIB, "zip-member-size")
            expanded += item.file_size
            require(expanded <= 64 * MIB, "zip-expanded-budget")
        for name, cap in SELECTED.items():
            member_name = PREFIX + name
            require(member_name in names, "selected-member-missing")
            item = archive.getinfo(member_name)
            require(not item.is_dir() and 0 < item.file_size <= cap, "selected-member-size")
            with archive.open(item, "r") as stream:
                payload = stream.read(cap + 1)
                require(stream.read(1) == b"", "selected-member-tail")
            require(len(payload) == item.file_size <= cap, "selected-member-length")
            selected[name] = payload
        # The upload whitelist omitted these byte payloads. Never silently replace
        # an absent ELF/Image with an identity claim from JSON.
        require(PREFIX + "inputs/Image" not in names
                and not any(name.startswith(PREFIX + "guest/executable/")
                            or name.startswith(PREFIX + "guest/launch-artifacts/") for name in names),
                "unexpected-executable-payload")
    pins = {"guest/serial.log": SERIAL_PIN, "guest/pdc-mmio.log": TRACE_PIN,
            "guest/run.json": RUN_PIN, "guest/launch.json": LAUNCH_PIN,
            "inputs/build.json": BUILD_PIN}
    for name, pin in pins.items():
        require(identity(selected[name]) == pin, "pinned-member-identity")
    return selected, {"members": len(infos), "expanded_bytes_declared": expanded,
                      "selected_members": {key: identity(value) for key, value in selected.items()},
                      "selected_member_crc_checked": True,
                      "unselected_member_payloads_read": False,
                      "extraction_performed": False}


def cells(raw):
    require(type(raw) is bytes and len(raw) % 4 == 0, "fdt-cell-width")
    return list(struct.unpack(">" + "I" * (len(raw) // 4), raw))


def fdt_string(raw):
    require(type(raw) is bytes and raw.endswith(b"\0") and b"\0" not in raw[:-1], "fdt-string")
    return raw[:-1].decode("ascii", errors="strict")


def fdt(raw):
    require(40 <= len(raw) <= MIB, "fdt-size")
    magic, total, off_struct, off_strings, off_reserve, version, compatible, boot_cpu, \
        strings_size, struct_size = struct.unpack_from(">10I", raw)
    require(magic == 0xd00dfeed and total == len(raw) and version == 17 and compatible == 16
            and off_struct % 4 == 0 and off_reserve % 8 == 0
            and 40 <= off_struct < off_struct + struct_size <= len(raw)
            and 40 <= off_strings < off_strings + strings_size <= len(raw)
            and (off_struct + struct_size <= off_strings or
                 off_strings + strings_size <= off_struct), "fdt-header")
    reserve, rpos = [], off_reserve
    require(40 <= rpos < len(raw), "fdt-reserve-start")
    for _ in range(64):
        require(rpos + 16 <= len(raw), "fdt-reserve-range")
        address, size = struct.unpack_from(">QQ", raw, rpos)
        rpos += 16
        if address == 0 and size == 0:
            break
        reserve.append([address, size])
    else:
        raise ReviewError("fdt-reserve-end")
    require(rpos <= min(off_struct, off_strings), "fdt-reserve-overlap")
    strings = raw[off_strings:off_strings + strings_size]
    end, position = off_struct + struct_size, off_struct
    stack, nodes, terminated = [], {}, False
    while position + 4 <= end:
        token = struct.unpack_from(">I", raw, position)[0]
        position += 4
        if token == 1:
            zero = raw.find(b"\0", position, end)
            require(zero >= position and zero - position <= 255 and len(stack) < 64, "fdt-node-name")
            name = raw[position:zero].decode("ascii", errors="strict")
            require("/" not in name and (name if stack else name == ""), "fdt-node-component")
            path = (stack[-1].rstrip("/") + "/" + name) if stack else "/"
            require(path not in nodes and len(nodes) < 4096, "fdt-node-duplicate")
            nodes[path] = {}
            stack.append(path)
            position = (zero + 4) & ~3
        elif token == 2:
            require(stack, "fdt-unbalanced-end-node")
            stack.pop()
        elif token == 3:
            require(stack and position + 8 <= end, "fdt-property-header")
            length, nameoff = struct.unpack_from(">II", raw, position)
            position += 8
            require(position + length <= end and nameoff < len(strings), "fdt-property-range")
            zero = strings.find(b"\0", nameoff)
            require(zero > nameoff and zero - nameoff <= 255, "fdt-property-name")
            name = strings[nameoff:zero].decode("ascii", errors="strict")
            require(name not in nodes[stack[-1]], "fdt-property-duplicate")
            nodes[stack[-1]][name] = raw[position:position + length]
            position = (position + length + 3) & ~3
        elif token == 4:
            pass
        elif token == 9:
            require(not stack and "/" in nodes and all(b == 0 for b in raw[position:end]),
                    "fdt-termination")
            terminated = True
            break
        else:
            raise ReviewError("fdt-token")
    require(terminated, "fdt-missing-end")
    phandles = {}
    for path, props in nodes.items():
        if "phandle" in props or "linux,phandle" in props:
            raw_handle = props.get("phandle", props.get("linux,phandle"))
            handle = cells(raw_handle)
            require(len(handle) == 1 and handle[0] not in (0, 0xffffffff)
                    and handle[0] not in phandles
                    and ("linux,phandle" not in props or props["linux,phandle"] == raw_handle),
                    "fdt-phandle")
            phandles[handle[0]] = path
    return nodes, {"nodes": len(nodes), "phandles": len(phandles), "version": version,
                   "compatible_version": compatible, "boot_cpuid": boot_cpu,
                   "reservation_entries": reserve}


def dt_contract(raw, baseline):
    nodes, envelope = fdt(raw)
    _, baseline_envelope = fdt(baseline)
    chosen = nodes["/chosen"]
    require(fdt_string(chosen["tb371fc,qemu-consumer-profile"]) == PROFILE
            and fdt_string(chosen["tb371fc,qemu-tsens-reference-provenance"]) == "synthetic",
            "dt-profile")
    properties = {"version": 0x20030000, "temperature-millicelsius": 25000, "boot-enable-mask": 65535}
    for suffix, wanted in properties.items():
        require(cells(chosen["tb371fc,qemu-tsens-reference-" + suffix]) == [wanted], "dt-reference-input")
    providers = []
    for controller, (tm, srot, count) in enumerate(zip(TM_BASES, SROT_BASES, COUNTS)):
        path = "/soc@0/thermal-sensor@" + format(tm, "x")
        props = nodes[path]
        require(props["compatible"] == b"qcom,sm8250-tsens\0qcom,tsens-v2\0"
                and cells(props["reg"]) == [0, tm, 0, 0x1ff, 0, srot, 0, 0x1ff]
                and props["interrupt-names"] == b"uplow\0critical\0"
                and cells(props["interrupts"]) == [0, 506 + controller, 4, 0, 508 + controller, 4]
                and cells(props["#qcom,sensors"]) == [count]
                and cells(props["#thermal-sensor-cells"]) == [1]
                and props.get("status", b"okay\0") in (b"okay\0", b"ok\0"), "dt-provider")
        handle = cells(props["phandle"])
        require(len(handle) == 1, "dt-provider-phandle")
        providers.append({"controller": controller, "tm": tm, "srot": srot,
                          "channels": count, "node": path, "phandle": handle[0]})
    require(providers[0]["phandle"] != providers[1]["phandle"], "dt-provider-alias")
    zones = []
    for controller, channel, name in ZONES:
        path = "/thermal-zones/" + name
        props = nodes[path]
        require(cells(props["thermal-sensors"]) == [providers[controller]["phandle"], channel],
                "dt-zone-provider")
        trip_nodes = [value for key, value in nodes.items()
                      if key.startswith(path + "/trips/") and key.count("/") == 4]
        require(0 < len(trip_nodes) <= 8, "dt-zone-trips")
        temperatures = []
        for trip in trip_nodes:
            temperature = cells(trip["temperature"])
            hysteresis = cells(trip["hysteresis"])
            require(len(temperature) == len(hysteresis) == 1
                    and 25000 < temperature[0] <= 200000 and hysteresis[0] <= 200000,
                    "dt-trip-values")
            temperatures.append(temperature[0])
        # At the initial 25C sample no trip has been crossed. thermal_core.c
        # selects the minimum temperature above the sample; tsens_set_trips
        # clamps it before converting milliCelsius to deciCelsius.
        high = min(120000, max(-40000, min(temperatures)))
        require(high % 100 == 0, "dt-trip-resolution")
        zones.append({"controller": controller, "channel": channel, "type": name,
                      "node": path, "phandle": providers[controller]["phandle"],
                      "trip_temperatures_millicelsius": temperatures,
                      "expected_high_code_from_dt": high // 100})
    linked = set()
    provider_handles = {row["phandle"] for row in providers}
    for path, props in nodes.items():
        if "thermal-sensors" in props:
            row = cells(props["thermal-sensors"])
            if row and row[0] in provider_handles:
                require(len(row) == 2, "dt-tsens-consumer-arity")
                linked.add(path)
    require(linked == {row["node"] for row in zones}, "dt-tsens-inventory")
    return {"configuration": CONFIGURATION, "providers": providers, "zones": zones,
            "consumer_envelope": envelope, "baseline_envelope": baseline_envelope,
            "physical_dt_or_irq_wiring_qualified": False}


def newc_payloads(compressed, init):
    dec = zlib.decompressobj(16 + zlib.MAX_WBITS)
    raw = dec.decompress(compressed, 16 * MIB + 1)
    require(len(raw) <= 16 * MIB and dec.eof and not dec.unconsumed_tail
            and not dec.unused_data, "initramfs-gzip-boundary")
    entries, position, ended = {}, 0, False
    while position < len(raw):
        require(position + 110 <= len(raw) and raw[position:position + 6] == b"070701",
                "newc-header")
        header = raw[position + 6:position + 110]
        require(re.fullmatch(b"[0-9A-Fa-f]{104}", header) is not None, "newc-fields")
        fields = [int(header[i:i + 8], 16) for i in range(0, 104, 8)]
        mode, size, namesize = fields[1], fields[6], fields[11]
        position += 110
        require(1 < namesize <= 4096 and position + namesize <= len(raw), "newc-name-size")
        name_raw = raw[position:position + namesize]
        require(name_raw.endswith(b"\0") and b"\0" not in name_raw[:-1], "newc-name-nul")
        name = name_raw[:-1].decode("ascii", errors="strict")
        position = (position + namesize + 3) & ~3
        require(position + size <= len(raw), "newc-data-range")
        data = raw[position:position + size]
        position = (position + size + 3) & ~3
        if name == "TRAILER!!!":
            require(size == 0 and all(byte == 0 for byte in raw[position:]), "newc-trailer")
            ended = True
            break
        normalized = name[2:] if name.startswith("./") else name
        require(normalized and not normalized.startswith("/") and "\\" not in normalized
                and (normalized == "." or all(part not in ("", ".", "..") for part in normalized.split("/")))
                and normalized not in entries and len(entries) < 512, "newc-name")
        entries[normalized] = (mode, data)
    require(ended and "init" in entries and entries["init"][1] == init
            and stat.S_ISREG(entries["init"][0]), "newc-init")
    require(init[:6] == b"\x7fELF\x02\x01" and len(init) >= 64
            and struct.unpack_from("<H", init, 18)[0] == 183, "init-aarch64-identity")
    paths = {name for name in entries if name.endswith(".ko")}
    require(paths == {"lib/modules/" + name for name in MODULES}, "module-cohort")
    for name, wanted in MODULES.items():
        mode, data = entries["lib/modules/" + name]
        require(stat.S_ISREG(mode) and identity(data) == wanted
                and data.endswith(b"~Module signature appended~\n"), "module-byte-identity")
    return {"decompressed": identity(raw), "entries": len(entries), "init": identity(init),
            "init_matches_embedded_newc": True, "init_elf_machine": 183,
            "modules": MODULES, "module_bytes_match_pinned_inventory": True,
            "module_signature_marker_present": True,
            "module_cryptographic_signatures_independently_verified": False,
            "init_or_module_execution_performed": False}


def physical_lines(raw, expected_lf):
    require(raw.endswith(b"\n") and raw.count(b"\n") == expected_lf, "physical-lf-boundary")
    lines = raw.decode("utf-8", errors="strict").split("\n")[:-1]
    # UART text may encode CRLF. The raw identity is untouched; only the one CR
    # immediately preceding an actual LF is removed for protocol matching.
    return [line[:-1] if line.endswith("\r") else line for line in lines]


def protocol_payloads(lines, marker):
    rows = []
    stem = marker.rstrip()
    for line_number, line in enumerate(lines, 1):
        if stem not in line:
            continue
        require(line.count(stem) == 1 and marker in line, "protocol-marker-shape")
        prefix, payload = line.split(marker, 1)
        require(prefix == "" or re.fullmatch(r"\[\s*[0-9]+\.[0-9]+\]\s+", prefix) is not None,
                "protocol-prefix")
        require(0 < len(payload) <= 960 and payload.isascii()
                and all(32 <= ord(char) < 127 for char in payload), "protocol-payload")
        rows.append((line_number, payload, line))
    return rows


def fields(payload, names):
    items = payload.split(" ")
    require(len(items) == len(names) and all(item.count("=") == 1 for item in items),
            "protocol-field-count")
    pairs = [item.split("=", 1) for item in items]
    require([key for key, _ in pairs] == names and all(value for _, value in pairs),
            "protocol-field-order")
    return dict(pairs)


def resolve_link(directory, link):
    require(0 < len(link) <= 512 and link.isascii() and "\0" not in link
            and "\r" not in link and "\n" not in link, "sysfs-link")
    return posixpath.normpath(posixpath.join(directory, link))


def serial_review(raw, dt, run, finish):
    lines = physical_lines(raw, 1724)
    require("Booting Linux on physical CPU" in raw.decode("utf-8")
            and re.search(r"Kernel panic|Oops:|BUG:|Internal error:", raw.decode("utf-8")) is None,
            "serial-boot-or-fault")
    records = protocol_payloads(lines, TSENS_MARKER)
    require(len(records) == 58, "tsens-record-count")
    position = 0

    def take(kind, keys):
        nonlocal position
        require(position < len(records), "tsens-record-missing")
        number, payload, _ = records[position]
        position += 1
        row = fields(payload, ["record"] + keys)
        require(row.pop("record") == kind, "tsens-record-order")
        return number, row

    check_lines = []
    def check(step, wanted):
        number, row = take("check", ["step", "actual", "expected"])
        require(row == {"step": step, "actual": str(wanted), "expected": str(wanted)},
                "tsens-check")
        check_lines.append(number)

    config_line, row = take("config", ["provenance", "version_word",
                                     "temperature_millicelsius", "boot_enable_mask"])
    require(row == {key: str(value) for key, value in CONFIGURATION.items()}, "tsens-serial-config")
    check("synthetic-config", 1)
    providers = []
    for index in range(2):
        number, row = take("controller", ["controller", "device_path", "driver", "driver_link",
                                         "of_node", "of_node_link", "phandle"])
        expected = dt["providers"][index]
        require(uint(row["controller"], 1) == index
                and row["device_path"].startswith("/sys/devices/platform/")
                and row["device_path"] == posixpath.normpath(row["device_path"])
                and row["driver"] == "/sys/bus/platform/drivers/qcom-tsens"
                and resolve_link(row["device_path"], row["driver_link"]) == row["driver"]
                and row["of_node"] == "/sys/firmware/devicetree/base" + expected["node"]
                and resolve_link(row["device_path"], row["of_node_link"]) == row["of_node"]
                and uint(row["phandle"], 0xffffffff) == expected["phandle"], "tsens-provider-binding")
        providers.append({"line": number, "controller": index, "phandle": expected["phandle"],
                          "device_path": row["device_path"], "of_node": row["of_node"],
                          "driver": row["driver"]})
    require(providers[0]["device_path"] != providers[1]["device_path"], "tsens-provider-uniqueness")
    check("provider-count", 2)
    zones, seen_entries = [], set()
    for expected in dt["zones"]:
        number, row = take("zone", ["controller", "channel", "type", "entry", "device_path",
                                  "class_link", "dt_zone_path", "provider_phandle", "mode"])
        require(uint(row["controller"], 1) == expected["controller"]
                and uint(row["channel"], 15) == expected["channel"] and row["type"] == expected["type"]
                and re.fullmatch(r"thermal_zone(?:0|[1-9][0-9]*)", row["entry"]) is not None
                and row["entry"] not in seen_entries
                and row["device_path"] == "/sys/devices/virtual/thermal/" + row["entry"]
                and resolve_link("/sys/class/thermal", row["class_link"]) == row["device_path"]
                and row["dt_zone_path"] == "/sys/firmware/devicetree/base" + expected["node"]
                and uint(row["provider_phandle"], 0xffffffff) == expected["phandle"]
                and row["mode"] == "enabled", "tsens-zone-binding")
        seen_entries.add(row["entry"])
        zones.append({"line": number, "controller": expected["controller"],
                      "channel": expected["channel"], "type": row["type"], "entry": row["entry"],
                      "provider_phandle": expected["phandle"]})
    check("zone-count", 25)
    samples, previous_end = [], 0
    for seq, zone in enumerate(zones):
        number, row = take("sample", ["seq", "controller", "channel", "entry", "type",
                                    "temperature_millicelsius", "start_ns", "end_ns"])
        start, end = uint(row["start_ns"]), uint(row["end_ns"])
        require(uint(row["seq"], 24) == seq and uint(row["controller"], 1) == zone["controller"]
                and uint(row["channel"], 15) == zone["channel"] and row["entry"] == zone["entry"]
                and row["type"] == zone["type"] and uint(row["temperature_millicelsius"]) == 25000
                and previous_end <= start <= end, "tsens-sample-binding-or-time")
        previous_end = end
        samples.append({"line": number, "seq": seq, "controller": zone["controller"],
                        "channel": zone["channel"], "temperature_millicelsius": 25000,
                        "start_ns": start, "end_ns": end})
    check("sample-count", 25)
    check("complete", 0)
    require(position == len(records), "tsens-extra-record")
    require(finish.get("tsens_serial_records") == [row[2] for row in records],
            "finish-serial-records-differ")
    producer = run.get("tsens_reference")
    require(type(producer) is dict and producer.get("configuration") == CONFIGURATION
            and type(producer.get("records")) is int and producer["records"] == len(records)
            and producer.get("checks") == len(check_lines) and type(producer.get("checks")) is int
            and producer.get("zone_count") == len(zones)
            and producer.get("explicit_sysfs_read_operations") == len(samples), "tsens-producer-counts")
    # This independently checks the basic original I2C marker equality/count and
    # endpoints. Its full ordered legacy contract remains the original CI judge;
    # this reader does not turn a count check into a new MM8013/power_supply pass.
    legacy = protocol_payloads(lines, "TB371FC_MM8013_KTZ_V1 ")
    require(len(legacy) == 184, "legacy-marker-count")
    legacy_steps = []
    for _, payload, _ in legacy:
        row = fields(payload, ["step", "actual", "expected"])
        require(re.fullmatch(r"[a-z0-9-]+", row["step"]) is not None
                and re.fullmatch(r"-?(?:0|[1-9][0-9]*)", row["actual"]) is not None
                and row["actual"] == row["expected"], "legacy-marker-equality")
        legacy_steps.append(row["step"])
    metadata = sum(step in {"mm-unknown-register", "ktz-request", "complete"} for step in legacy_steps)
    require(legacy_steps[0] == "pid1" and legacy_steps[-1] == "complete" and metadata == 25
            and records[-1][0] < legacy[-1][0], "legacy-completion")
    return {
        "serial": identity(raw), "physical_lf_lines": len(lines), "records": len(records),
        "config_line": config_line, "check_lines": check_lines,
        "providers": providers, "zones": zones, "samples": samples,
        "zone_count": len(zones), "explicit_reported_sysfs_reads": len(samples),
        "basic_legacy_marker_crosscheck": {
            "records": len(legacy), "observations": len(legacy) - metadata,
            "metadata": metadata, "full_ordered_legacy_contract_reimplemented": False,
        },
        "one_to_one_getter_mmio_attribution": False,
    }


def initialization_expectation(controller):
    tm, srot = TM_BASES[controller], SROT_BASES[controller]
    # Linux v6.12.114 init_common(), regmap conditional RMW, QEMU reset state.
    # Minor 3 selects the watchdog-mask branch. This is an explicit synthetic
    # reference identity; it is not a measured revision of the tablet.
    return [
        ("read", srot, 0x20030000), ("read", srot + 4, 0x7fff9),
        ("read", tm + 0x1c, 0xc000ffff), ("write", tm + 0x1c, 0x4000ffff),
        ("read", tm + 0x1c, 0x4000ffff), ("read", tm + 4, 0), ("write", tm + 4, 7),
    ]


def trip_expectation(controller, channel, high, mask):
    tm = TM_BASES[controller]
    threshold = tm + 0x20 + 4 * channel
    lower_mask = mask & ~(1 << channel)
    both_mask = lower_mask & ~(1 << (channel + 16))
    # tsens_read_irq_state(), then two threshold RMWs and LOWER/UPPER unmask.
    # These values all change, so each of the four RMWs must include its write.
    events = [
        ("read", tm + 0x0c, 0), ("read", tm + 0x0c, 0),
        ("read", tm + 0x10, mask), ("read", tm + 0x10, mask),
        ("read", tm + 0x18, 0), ("read", tm + 0x1c, 0x4000ffff),
        ("read", tm + 0x60 + channel * 4, 0x7ff),
        ("read", threshold, 0x7ff800), ("read", threshold, 0x7ff800),
        ("read", threshold, 0x7ff800), ("write", threshold, 0x7ffe70),
        ("read", threshold, 0x7ffe70), ("write", threshold, (high << 12) | 0xe70),
        ("read", tm + 0x10, mask), ("write", tm + 0x10, lower_mask),
        ("read", tm + 0x10, lower_mask), ("write", tm + 0x10, both_mask),
    ]
    return events, both_mask


def trace_review(raw, dt, run):
    lines = physical_lines(raw, 177443)
    shutdown = [number for number, line in enumerate(lines, 1)
                if "qemu_system_shutdown_request" in line]
    require(shutdown == [len(lines)] and lines[-1] == "qemu_system_shutdown_request reason=6",
            "trace-terminal-shutdown")
    streams, statuses = [[], []], [{channel: [] for channel in range(n)} for n in COUNTS]
    count, all_mmio, iar_count = 0, 0, 0
    for number, line in enumerate(lines, 1):
        require(len(line) <= 4096 and "\r" not in line, "trace-line-boundary")
        if line.startswith("gicv3_icc_iar1_read"):
            match = IAR.fullmatch(line)
            require(match is not None, "iar-record")
            iar_count += 1
            require(int(match.group(2), 16) & 0xffffff not in {538, 539, 540, 541},
                    "tsens-iar-outside-reference-scope")
        match = MMIO.fullmatch(line)
        if match is None:
            require("memory_region_ops_read" not in line and "memory_region_ops_write" not in line
                    and "qcom-tsens24xx" not in line, "trace-unparsed-memory-or-tsens")
            continue
        all_mmio += 1
        operation, cpu, address, value, width, leaf = match.groups()
        address, value, cpu, width = int(address, 16), int(value, 16), int(cpu), int(width)
        selected = []
        for controller in range(2):
            for region, base in (("tm", TM_BASES[controller]), ("srot", SROT_BASES[controller])):
                if base <= address < base + 0x1ff:
                    selected.append((controller, region, address - base))
        if not selected:
            require(not leaf.startswith("qcom-tsens24xx"), "tsens-leaf-address")
            continue
        require(len(selected) == 1, "tsens-address-alias")
        controller, region, offset = selected[0]
        expected_leaf = ("qcom-tsens24xx-version" if region == "srot" and offset == 0 else
                         "qcom-tsens24xx-srot-control" if region == "srot" and offset == 4 else
                         "qcom-tsens24xx-tm-registers" if region == "tm" and 4 <= offset < 0xe0 else None)
        require(expected_leaf is not None and leaf == expected_leaf and 0 <= cpu < 8
                and width == 4 and address % 4 == 0 and 0 <= value <= 0xffffffff,
                "tsens-leaf-or-width")
        count += 1
        require(count <= 4096, "tsens-event-budget")
        event = {"line": number, "op": operation, "cpu": cpu, "address": address,
                 "value": value, "leaf": leaf}
        if region == "tm" and 0xa0 <= offset < 0xe0:
            channel = (offset - 0xa0) // 4
            require(channel < COUNTS[controller] and operation == "read", "tsens-status-owner")
            require(value & (1 << 21), "tsens-status-invalid")
            code = value & 0xfff
            signed_code = code - 4096 if code & 0x800 else code
            require(signed_code * 100 == 25000 and value == 0x2000fa, "tsens-status-value")
            statuses[controller][channel].append(event)
        else:
            streams[controller].append(event)
    controllers, channels, trip_blocks = [], [], []
    for controller in range(2):
        stream = streams[controller]
        init = initialization_expectation(controller)
        require([(e["op"], e["address"], e["value"]) for e in stream[:len(init)]] == init,
                "tsens-init-sequence")
        cursor, mask, visited = len(init), 0xffffffff, set()
        by_channel = {row["channel"]: row for row in dt["zones"] if row["controller"] == controller}
        while cursor < len(stream):
            block = stream[cursor:cursor + 17]
            require(len(block) == 17, "tsens-trip-block-length")
            # Per-channel order is read from the critical-threshold address.
            # Do not assume registration across distinct channels/CPUs is causal.
            address = block[6]["address"]
            offset = address - TM_BASES[controller] - 0x60
            require(offset >= 0 and offset % 4 == 0 and offset // 4 in by_channel,
                    "tsens-trip-channel")
            channel = offset // 4
            require(channel not in visited, "tsens-trip-repeat")
            expected, next_mask = trip_expectation(
                controller, channel, by_channel[channel]["expected_high_code_from_dt"], mask)
            require([(e["op"], e["address"], e["value"]) for e in block] == expected,
                    "tsens-trip-read-write-sequence")
            visited.add(channel)
            mask = next_mask
            trip_blocks.append({"controller": controller, "channel": channel,
                                "first_line": block[0]["line"], "last_line": block[-1]["line"],
                                "events": len(block), "cpus": sorted({e["cpu"] for e in block}),
                                "high_code_from_dt": by_channel[channel]["expected_high_code_from_dt"]})
            cursor += len(block)
        require(visited == set(range(COUNTS[controller])), "tsens-trip-coverage")
        expected_mask = 0xffffffff ^ (((1 << COUNTS[controller]) - 1) * 0x10001)
        require(mask == expected_mask, "tsens-final-programmed-mask")
        status_total = 0
        for channel in range(COUNTS[controller]):
            events = statuses[controller][channel]
            # Require real per-channel coverage, not an assumed two-per-getter
            # allocation. The total below is independently counted from raw bytes.
            require(events and events[0]["line"] > stream[len(init) - 1]["line"],
                    "tsens-fixed-artifact-status-coverage")
            status_total += len(events)
            channels.append({"controller": controller, "channel": channel,
                             "address": TM_BASES[controller] + 0xa0 + 4 * channel,
                             "reads": len(events), "valid_reads": len(events), "invalid_reads": 0,
                             "raw_values": [e["value"] for e in events],
                             "lines": [e["line"] for e in events], "cpus": [e["cpu"] for e in events],
                             "temperature_millicelsius": 25000})
        controllers.append({"controller": controller, "non_status_events": len(stream),
                            "status_events": status_total, "mmio_events": len(stream) + status_total,
                            "version_read_line": stream[0]["line"],
                            "control_read_line": stream[1]["line"],
                            "init_first_line": stream[0]["line"], "init_last_line": stream[6]["line"],
                            "programmed_uplow_mask": mask, "programmed_critical_mask": 0x4000ffff})
    status_count = sum(row["reads"] for row in channels)
    require(count == 489 and status_count == 50 and len(trip_blocks) == len(channels) == 25,
            "tsens-fixed-artifact-counts")
    producer = run.get("tsens_reference_trace")
    require(type(producer) is dict and type(producer.get("mmio_events")) is int
            and producer["mmio_events"] == count and producer.get("status_reads") == status_count
            and producer.get("invalid_status_reads") == 0 and producer.get("channel_coverage") == len(channels)
            and producer.get("all_observed_status_valid") is True
            and producer.get("initialization_observed") is True, "tsens-producer-trace-counts")
    return {
        "trace": identity(raw), "physical_lf_lines": len(lines), "all_generic_mmio_records": all_mmio,
        "all_iar1_records": iar_count, "mmio_events": count, "status_reads": status_count,
        "invalid_status_reads": 0, "channels": channels, "controllers": controllers,
        "trip_blocks_in_each_controller_observed_order": trip_blocks,
        "reference_init_and_trip_stream_fully_consumed": True,
        "shutdown_line": shutdown[0], "shutdown_reason": 6, "shutdown_is_actual_eof": True,
        "tsens_iar1_acknowledgments_observed": 0,
        "one_to_one_getter_trace_attribution": False,
        "writes_observed_before_model_callback": True,
        "shutdown_register_state_re_read": False,
    }


def metadata_review(members):
    parsed = {name: object_json(members[name]) for name in (
        "prepare.json", "result.json", "qemu-artifact-contract.json",
        "inputs/build.json", "guest/run.json", "guest/launch.json")}
    prepare, finish = parsed["prepare.json"], parsed["result.json"]
    build, run, launch = (parsed[name] for name in ("inputs/build.json", "guest/run.json", "guest/launch.json"))
    for phase, record in (("prepare", prepare), ("finish", finish)):
        require(record.get("schema") == "tb371fc-tsens-artifact-runtime-ci-v1"
                and record.get("phase") == phase and record.get("passed") is True
                and record.get("workflow_commit") == SOURCE_HEAD
                and record.get("workflow_run_id") == str(SOURCE_RUN)
                and record.get("workflow_run_attempt") == "1"
                and record.get("workflow_event") == "push"
                and record.get("workflow_ref") == "refs/heads/codex/tsens-runtime-ci-20261211-847964cc"
                and record.get("workflow_repository") == REPOSITORY
                and record.get("qemu_source_commit") == QEMU_COMMIT
                and record.get("qemu_source_tree") == QEMU_TREE
                and record.get("linux_source_commit") == LINUX_COMMIT
                and record.get("linux_source_tree") == LINUX_TREE, "original-orchestration-identity")
        require(record.get("qemu") == QEMU_CLAIM and record.get("physical_hardware_tested") is False
                and record.get("thermal_irq_delivery_qualified") is False
                and record.get("physical_temperature_accuracy_qualified") is False,
                "original-reference-boundary")
    require(prepare.get("sources") == finish.get("sources")
            and prepare.get("orchestrator") == finish.get("orchestrator")
            and projected_identity(prepare["orchestrator"]) == {
                "bytes": 21798, "sha256": "0c41192b9ddd02ca39860af5d3b6d1b87fb32e7ae37096863412fc14fa42a71f"
            }, "original-source-snapshot")
    for label, commit, tree in (("qemu", QEMU_COMMIT, QEMU_TREE), ("linux", LINUX_COMMIT, LINUX_TREE)):
        source = prepare["sources"][label]
        require(source["commit"] == commit and source["tree"] == tree, "original-source-tree")
    require(type(prepare.get("component_verification")) is dict
            and type(prepare["component_verification"].get("check_count")) is int
            and prepare["component_verification"]["check_count"] == 42
            and finish.get("component_execution_repeated") is False
            and finish.get("guest_executed") is True, "original-component-boundary")
    require(build.get("profile") == PROFILE and build.get("build_completed") is True
            and build.get("guest_started") is False and build.get("kernel_rebuilt") is False
            and build.get("modules_rebuilt") is False
            and build.get("tsens_reference_configuration") == CONFIGURATION, "original-build")
    artifacts = build.get("artifacts")
    require(type(artifacts) is dict and set(artifacts) ==
            {"Image", "init", "initramfs.cpio.gz", "consumer.dtb", "round17-baseline.dtb"},
            "build-artifact-names")
    for name in artifacts:
        if name == "Image":
            require(projected_identity(artifacts[name]) == IMAGE_CLAIM, "image-claim")
        else:
            require(projected_identity(artifacts[name]) == identity(members["inputs/" + name]),
                    "present-build-artifact-identity")
    require(projected_identity(build["inputs"]["init_source"]) == {
        "bytes": 74855, "sha256": "f22758e6d5b9073656cecc3148a65c898cb9f636e12bfc236b9b4e3f8c3ad5f7"
    }, "input-c-source-claim")
    for key in ("guest_checks_completed", "guest_kernel_boot_observed", "guest_pid1_observed",
                "qemu_launch_attempted", "qemu_binary_unchanged", "observation_artifacts_verified_unchanged"):
        require(run.get(key) is True, "original-run-completion")
    require(type(run.get("qemu_exit_code")) is int and run["qemu_exit_code"] == 0
            and type(run.get("checks")) is int and run["checks"] == 184
            and type(run.get("observations")) is int and run["observations"] == 159
            and type(run.get("metadata_request_checks")) is int and run["metadata_request_checks"] == 25
            and run.get("physical_hardware_tested") is False
            and run.get("host_hardware_forwarding") is False, "original-run-result")
    # launch.json is deliberately a PRE-RUN snapshot: these false observations
    # are legal and must not be converted into fabricated prior completion.
    require(all(launch.get(key) is False for key in
                ("guest_checks_completed", "guest_kernel_boot_observed", "guest_pid1_observed")),
            "launch-pre-run-flags")
    for record in (launch, run):
        require(record.get("profile") == PROFILE and record.get("qemu") == QEMU_CLAIM
                and record.get("qemu_source_commit") == QEMU_COMMIT
                and record.get("qemu_source_tree") == QEMU_TREE
                and record.get("tsens_reference_configuration") == CONFIGURATION, "run-launch-identity")
    for key in ("argv", "guard_validated_argv", "launch_artifacts"):
        require(run.get(key) == launch.get(key), "run-launch-shared-field")
    require(type(run["launch_artifacts"]) is dict and set(run["launch_artifacts"]) ==
            {"Image", "initramfs.cpio.gz", "consumer.dtb", "round17-baseline.dtb"},
            "launch-artifact-names")
    for name, expected in run["launch_artifacts"].items():
        require(projected_identity(expected) == projected_identity(artifacts[name]), "launch-build-binding")
    globals_expected = [
        "qcom-tsens24xx.enabled-reference=on",
        "qcom-tsens24xx.reference-version=537067520",
        "qcom-tsens24xx.reference-temperature-millicelsius=25000",
        "qcom-tsens24xx.reference-boot-enable-mask=65535",
    ]
    for key in ("argv", "guard_validated_argv"):
        argv = run[key]
        require(type(argv) is list and 1 <= len(argv) <= 512
                and all(type(value) is str and len(value) <= 8192 for value in argv), "argv-container")
        for value in globals_expected:
            require(argv.count(value) == 1 and argv.index(value) > 0
                    and argv[argv.index(value) - 1] == "-global", "tsens-launch-global")
        require(argv.count("-append") == 1 and argv.index("-append") + 1 < len(argv), "append-argument")
        append = argv[argv.index("-append") + 1].split()
        require("printk.devkmsg=on" in append and "keep_bootcon" not in append, "record-safe-command")
    contract = parsed["qemu-artifact-contract.json"]
    require(contract.get("schema") == "tb371fc-qemu-artifact-contract-v1"
            and contract.get("repository") == REPOSITORY and contract.get("source_commit") == QEMU_COMMIT
            and contract.get("source_tree") == QEMU_TREE
            and type(contract.get("qemu_bytes")) is int and contract["qemu_bytes"] == QEMU_CLAIM["bytes"]
            and contract.get("qemu_sha256") == QEMU_CLAIM["sha256"]
            and contract.get("model_only_sha256") == GUARD_SHA, "qemu-contract-claim")
    require(projected_identity(prepare["contract"]) == identity(members["qemu-artifact-contract.json"]),
            "prepare-contract-identity")
    retained = finish.get("retained_receipts")
    names = {"prepare.json", "inputs/build.json", "guest/launch.json", "guest/run.json",
             "guest/serial.log", "guest/pdc-mmio.log", "qemu-artifact-contract.json"}
    require(type(retained) is dict and set(retained) == names, "finish-retained-names")
    for name in names:
        require(projected_identity(retained[name]) == identity(members[name]), "finish-retained-identity")
    for field, name, lf in (("serial", "guest/serial.log", 1724),
                            ("pdc_trace_artifact", "guest/pdc-mmio.log", 177443)):
        require(projected_identity(run[field]) == identity(members[name])
                and run[field].get("line_count") == lf
                and type(run[field].get("line_count")) is int
                and run[field].get("ends_with_newline") is True, "run-observation-identity")
    for key, pin in (("serial", SERIAL_PIN), ("trace", TRACE_PIN)):
        require(projected_identity(run["observation_snapshot_identities"][key]) == pin,
                "run-shared-snapshot-identity")
    domains = ("pdc_mmio", "llcc_mmio", "adc5_multi_event_trace", "adc5_28_probe_trace", "tsens_reference_trace")
    for domain in domains:
        require(type(run.get(domain)) is dict and projected_identity(run[domain]["trace"]) == TRACE_PIN
                and run[domain]["trace"].get("line_count") == 177443
                and run[domain]["trace"].get("ends_with_newline") is True, "domain-same-trace-identity")
    for outer, inner in (("tsens", "tsens_reference"), ("tsens_trace", "tsens_reference_trace"),
                         ("pdc", "pdc_mmio"), ("llcc", "llcc_mmio"),
                         ("adc5_inventory", "adc5_28_inventory"), ("adc5_probe", "adc5_28_probe_trace"),
                         ("adc5_events", "adc5_multi_events"), ("adc5_trace", "adc5_multi_event_trace")):
        require(finish.get(outer) == run.get(inner), "finish-domain-binding")
    summary = {
        "source_run_id": SOURCE_RUN, "workflow_commit": SOURCE_HEAD, "workflow_tree": SOURCE_TREE,
        "linux_source_commit": LINUX_COMMIT, "linux_source_tree": LINUX_TREE,
        "qemu_source_commit": QEMU_COMMIT, "qemu_source_tree": QEMU_TREE,
        "profile": PROFILE, "configuration": CONFIGURATION,
        "original_qemu_exit_code": run["qemu_exit_code"],
        "original_legacy_checks": run["checks"], "original_legacy_observations": run["observations"],
        "original_legacy_metadata": run["metadata_request_checks"],
        "original_prior_component_checks": prepare["component_verification"]["check_count"],
        "original_component_judge_reexecuted": False,
        "original_pdc_llcc_adc5_state_machines_reexecuted": False,
        "five_producer_domains_bind_this_identical_trace": list(domains),
        "retained_original_metadata_and_observations_verified": len(names),
        "original_qemu_elf_identity_claim": QEMU_CLAIM,
        "original_image_identity_claim": IMAGE_CLAIM,
        "qemu_elf_bytes_present": False, "qemu_elf_independently_rehashed": False,
        "image_bytes_present": False, "image_independently_rehashed": False,
        "executed_launch_copy_bytes_present": False,
        "present_input_copy_bytes_verified_against_original_claims": True,
    }
    return parsed, summary


def write_reports(directory, report):
    encoded = json.dumps(report, indent=2, sort_keys=True) + "\n"
    log_line = "TB371FC_TSENS_INDEPENDENT_REVIEW_JSON " + json.dumps(
        report, sort_keys=True, separators=(",", ":"))
    require(max(len(encoded.encode("utf-8")), len(log_line.encode("utf-8")) + 1) <= 256 * 1024,
            "finite-report-budget")
    with (directory / "review.json").open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(encoded)
    passed = report["passed"]
    rows = [
        "# Independent TSENS artifact review", "",
        "Result: **" + ("PASS" if passed else "FAIL") + "**", "",
        "This reads an existing fixed artifact. It starts no guest, runs no QEMU, "
        "executes no artifact payload and imports no production validator.", "",
        "- Source runtime: " + str(SOURCE_RUN) + " / " + SOURCE_HEAD + ".",
        "- Artifact: " + str(ARTIFACT_ID) + " / " + ARTIFACT_NAME + ".",
        "- ZIP pin: " + ZIP_PIN["sha256"] + " / " + str(ZIP_PIN["bytes"]) + " bytes.",
        "- Completed UTC: " + report["completed_utc"] + ".",
        "- Reader source: " + report["reader"]["sha256"] + ".",
        "- Retained review inputs unchanged: " + str(report["retained_inputs_unchanged"]).lower() + ".", "",
    ]
    if passed:
        serial, trace = report["observed"]["serial"], report["observed"]["trace"]
        rows.extend([
            "## Independently read observations", "",
            "- Serial: 58 ordered TSENS records; 2 dynamically bound providers; "
            "25 unique DT provider/channel/thermal-zone mappings; 25 reported sysfs reads.",
            "- Whole trace: " + str(trace["mmio_events"]) + " TSENS MMIO records; "
            + str(trace["status_reads"]) + " STATUS reads; every observed STATUS has VALID "
            "and the explicit synthetic 25000 mC value.",
            "- Both reference initialization sequences and all 25 trip-programming blocks "
            "are consumed, including conditional RMW readbacks and per-channel unmasking.",
            "- Unique reason 6 shutdown is the actual final LF-delimited trace line.",
            "- Serial SHA256: " + serial["serial"]["sha256"] + ".",
            "- Trace SHA256: " + trace["trace"]["sha256"] + ".",
            "- Present DTB/init/newc bytes and 15 module byte identities are independently "
            "checked against the pinned originals. No payload is executed.", "",
        ])
    else:
        rows.extend(["Failure code: " + report["error"]["code"] + ". "
                     "No domain is newly qualified by this failed review.", ""])
    rows.extend([
        "## Qualification limits", "",
        "The reference VERSION, boot mask and temperature are deliberately synthetic. "
        "Source-derived expected access sequences and actual raw observations are separate "
        "fields in review.json. Generic MMIO writes are logged before their callbacks; "
        "this does not prove physical hardware behavior or shutdown register readback.", "",
        "The ZIP omits the executed QEMU ELF, Image and private launch copies. "
        "Their independent byte-rehash fields are false. The original prepare/finish "
        "identity checks remain the earlier CI's own qualification.", "",
        "There is no one-to-one attribution of automatic/explicit reads to STATUS lines, "
        "no freshness or physical accuracy result, no thermal/watchdog IRQ delivery result, "
        "and no new macOS or complete-board result. The original PDC/LLCC/ADC5/42-component "
        "judges are not rerun here. The 184 basic marker equality/count crosscheck is not "
        "a replacement implementation of that original full ordered contract.", "",
    ])
    with (directory / "review.md").open("x", encoding="utf-8", newline="\n") as stream:
        stream.write("\n".join(rows))
    print(log_line)
    print(json.dumps({
        "schema": report["schema"], "passed": passed,
        "review_json": identity(encoded.encode("utf-8")),
        "source_run_id": SOURCE_RUN, "source_artifact_id": ARTIFACT_ID,
        "guest_started": False, "retained_inputs_unchanged": report["retained_inputs_unchanged"],
        "error": report.get("error"),
    }, sort_keys=True))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--run-metadata", type=Path, required=True)
    parser.add_argument("--artifact-metadata", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    report = {
        "schema": "tb371fc-independent-tsens-artifact-review-v1", "passed": False,
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "source_run_id": SOURCE_RUN, "source_artifact_id": ARTIFACT_ID,
        "reader": {"bytes": 0, "sha256": "unread"},
        "review_workflow": {
            key: os.environ.get(key) for key in
            ("GITHUB_REPOSITORY", "GITHUB_SHA", "GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "GITHUB_EVENT_NAME", "GITHUB_REF")
        },
        "guest_started": False, "qemu_executed": False, "artifact_payload_executed": False,
        "production_validator_imported": False, "new_build_performed": False,
        "physical_hardware_tested": False, "physical_temperature_accuracy_qualified": False,
        "sample_freshness_qualified": False, "thermal_irq_delivery_qualified": False,
        "watchdog_events_qualified": False, "macos_boot_qualified": False,
        "complete_board_qualified": False, "retained_inputs_unchanged": False,
        "expectation_sources_pinned_at_authorship": EXPECTATION_SOURCES,
        "source_expectations": {
            "synthetic_configuration": CONFIGURATION, "provider_channels": list(COUNTS),
            "initialization_non_status_accesses_per_provider": 7,
            "trip_programming_non_status_accesses_per_channel": 17,
            "fixed_artifact_status_reads": 50,
            "physical_revision_inferred_from_reference_word": False,
        },
    }
    held, pending, stage = [], None, "workflow-identity"
    try:
        env = report["review_workflow"]
        require(env["GITHUB_REPOSITORY"] == REPOSITORY and env["GITHUB_EVENT_NAME"] == "push"
                and env["GITHUB_RUN_ATTEMPT"] == "1"
                and env["GITHUB_REF"] == "refs/heads/" + REVIEW_BRANCH
                and type(env["GITHUB_SHA"]) is str and re.fullmatch(r"[0-9a-f]{40}", env["GITHUB_SHA"])
                and type(env["GITHUB_RUN_ID"]) is str and re.fullmatch(r"[1-9][0-9]*", env["GITHUB_RUN_ID"]),
                "review-normal-push")
        source = Path(__file__).absolute()
        workflow = source.parents[2] / ".github/workflows/tsens-artifact-independent-review.yml"
        inputs = [
            ("reader", source, MIB),
            ("workflow", workflow, 65536),
            ("source_run_api", args.run_metadata, 2 * MIB),
            ("artifact_api", args.artifact_metadata, 2 * MIB),
            ("zip", args.archive, 4 * MIB),
        ]
        data = {}
        stage = "immutable-input-snapshots"
        for name, path, cap in inputs:
            raw = snapshot(path, cap)
            held.append((name, path, cap, raw))
            data[name] = raw
        report["reader"] = identity(data["reader"])
        report["review_input_identities"] = {name: identity(raw) for name, raw in data.items()}
        stage = "api-and-zip-identity"
        api = api_binding(object_json(data["source_run_api"]), object_json(data["artifact_api"]))
        members, archive_summary = read_zip(data["zip"])
        stage = "original-metadata-binding"
        parsed, original = metadata_review(members)
        stage = "independent-dtb-and-initramfs"
        dt = dt_contract(members["inputs/consumer.dtb"], members["inputs/round17-baseline.dtb"])
        payloads = newc_payloads(members["inputs/initramfs.cpio.gz"], members["inputs/init"])
        stage = "independent-serial"
        serial = serial_review(members["guest/serial.log"], dt, parsed["guest/run.json"], parsed["result.json"])
        stage = "independent-whole-trace"
        trace = trace_review(members["guest/pdc-mmio.log"], dt, parsed["guest/run.json"])
        pending = {"api_binding": api, "archive": archive_summary, "original_qualification": original,
                   "dt": dt, "payloads": payloads, "serial": serial, "trace": trace}
    except Exception as error:
        report["error"] = {"stage": stage, "type": type(error).__name__,
                           "code": str(error) if isinstance(error, ReviewError) else "reader-input-or-structure-error"}
    finally:
        # A missing/changed retained input cannot leave a successful partial result.
        try:
            require(len(held) == 5, "required-review-inputs-not-all-read")
            for _, path, cap, raw in held:
                require(snapshot(path, cap) == raw, "retained-review-input-changed")
            report["retained_inputs_unchanged"] = True
        except Exception as error:
            retention = {"stage": "final-retention", "type": type(error).__name__,
                         "code": str(error) if isinstance(error, ReviewError) else "retention-input-error"}
            if "error" not in report:
                report["error"] = retention
            else:
                report["retention_error"] = retention
        if pending is not None and "error" not in report and report["retained_inputs_unchanged"]:
            report["observed"] = pending
            report["passed"] = True
        report["completed_utc"] = datetime.now(timezone.utc).isoformat()
        write_reports(args.output, report)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
