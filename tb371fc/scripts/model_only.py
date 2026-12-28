#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Run the software TB371FC model; refuse host hardware/graphics forwarding.

Usage: python3 model_only.py /path/qemu-system-aarch64 -M tb371fc ...
Unknown launch options/backends require an explicit model-only review.
"""
from pathlib import Path
import json
import os
import stat
import struct
import sys


def is_prohibited_host_path(path):
    for root in (Path("/proc"), Path("/sys")):
        if path == root or root in path.parents:
            return True
    dev = Path("/dev")
    if path == dev or dev in path.parents:
        shm = Path("/dev/shm")
        return not (path == shm or shm in path.parents)
    return False


def regular_file(name, *, output=False):
    path = Path(name).resolve()
    if is_prohibited_host_path(path):
        raise ValueError("host device/pseudo-filesystem path is prohibited: " + str(path))
    if path.exists():
        if not stat.S_ISREG(path.stat().st_mode):
            raise ValueError("only regular files are allowed: " + str(path))
    elif not output:
        raise ValueError("input file does not exist: " + str(path))
    return path


def image_file(name, seen=()):
    path = regular_file(name)
    if path in seen or len(seen) >= 16:
        raise ValueError("cyclic or excessive image backing chain")
    with path.open("rb") as source:
        header = source.read(104)
        if header[:4] != b"QFI\xfb":
            return
        if len(header) < 72 or int.from_bytes(header[4:8], "big") not in (2, 3):
            raise ValueError("unsupported qcow2 header")
        version = int.from_bytes(header[4:8], "big")
        if version == 3 and (len(header) < 104 or
                             int.from_bytes(header[72:80], "big") & ~3):
            # docs/interop/qcow2.rst: incompatible bit 2 is an external file.
            raise ValueError("external-data/unknown qcow2 features are prohibited")
        offset, size = struct.unpack_from(">QI", header, 8)
        if bool(offset) != bool(size) or size > 4096:
            raise ValueError("invalid qcow2 backing filename")
        if size:
            source.seek(offset)
            backing = source.read(size).decode("utf-8")
            if not backing or ":" in backing or "\0" in backing:
                raise ValueError("image backing protocols are prohibited")
            image_file(path.parent / backing, (*seen, path))


def option_parts(value):
    parts, item, at = [], [], 0
    while at < len(value):
        if value[at] != ",":
            item.append(value[at])
            at += 1
        elif at + 1 < len(value) and value[at + 1] == ",":
            item.append(",")
            at += 2
        else:
            parts.append("".join(item))
            item = []
            at += 1
    parts.append("".join(item))
    return parts


def options_from_parts(parts):
    result = {}
    for item in parts:
        if "=" not in item:
            raise ValueError("explicit key=value options are required: " + ",".join(parts))
        key, val = item.split("=", 1)
        if not key or key in result:
            raise ValueError("duplicate/empty option key")
        result[key] = val
    return result


def options(value):
    return options_from_parts(option_parts(value))


def block_node(node, known):
    if not isinstance(node, dict):
        raise ValueError("block nodes must be explicit objects")
    driver = node.get("driver")
    allowed = {"driver", "node-name", "read-only", "auto-read-only", "cache"}
    allowed |= {"filename"} if driver == "file" else {"file", "backing"}
    if driver not in ("file", "raw", "qcow2") or set(node) - allowed:
        raise ValueError("only regular file/raw/qcow2 block backends are allowed")
    if driver == "file":
        image_file(node["filename"])
    else:
        for key in ("file", "backing"):
            if key not in node:
                continue
            ref = node[key]
            if isinstance(ref, dict):
                block_node(ref, known)
            elif ref is not None and ref not in known:
                raise ValueError("block references must name validated nodes")
    if "node-name" in node:
        known.add(node["node-name"])


def validate_command(command):
    """Disable implicit configuration and validate the mutable launch argv."""
    if not isinstance(command, list) or not command:
        raise ValueError("an explicit mutable QEMU command is required")
    command[1:1] = [flag for flag in ("-no-user-config", "-nodefaults")
                    if flag not in command]
    flags = {"-S", "-nodefaults", "-no-user-config", "-no-reboot",
             "-no-shutdown", "-nographic", "-snapshot"}
    values = {"-M", "-machine", "-accel", "-cpu", "-m", "-smp", "-display",
              "-monitor", "-serial", "-qmp", "-qtest", "-qtest-log", "-gdb",
              "-kernel", "-initrd", "-dtb", "-bios", "-append", "-d", "-D",
              "-device", "-blockdev", "-drive", "-global", "-incoming",
              "-icount", "-rtc", "-name"}
    machine, known = False, set()
    sdcc2 = False
    at = 1
    while at < len(command):
        opt = command[at]
        at += 1
        if opt in flags:
            continue
        if opt not in values or at == len(command):
            raise ValueError("unapproved model launch option: " + opt)
        value = command[at]
        at += 1
        if opt in ("-M", "-machine"):
            parts = option_parts(value)
            if parts[0] != "tb371fc" or machine:
                raise ValueError("one explicit tb371fc machine is required")
            props = options_from_parts(parts[1:]) if len(parts) > 1 else {}
            if "accel" in props and props["accel"] != "tcg":
                raise ValueError("only TCG is allowed")
            if props.get("prng-virtual", "off") not in ("off", "false", "no"):
                raise ValueError("host-entropy PRNG substitution is prohibited")
            if set(props) & {"memory-backend", "memory-encryption", "mem-path"}:
                raise ValueError("external memory backends are prohibited")
            for key in ("kernel", "initrd", "dtb", "firmware"):
                if key in props:
                    regular_file(props[key])
            if "dumpdtb" in props:
                regular_file(props["dumpdtb"], output=True)
            sdcc2 = props.get("sdcc2-reference") == "on"
            machine = True
        elif opt == "-accel" and option_parts(value)[0] != "tcg":
            raise ValueError("only TCG is allowed")
        elif opt == "-cpu" and option_parts(value)[0] == "host":
            raise ValueError("host CPU forwarding is prohibited")
        elif opt == "-display" and value != "none":
            raise ValueError("host display/GL backends are prohibited; use model output")
        elif opt == "-monitor" and value not in ("none", "stdio"):
            raise ValueError("unapproved monitor backend")
        elif opt == "-serial":
            serial = option_parts(value)[0]
            if serial.startswith("file:"):
                regular_file(serial[5:], output=True)
            elif serial not in ("none", "null", "stdio", "mon:stdio"):
                raise ValueError("host serial forwarding is prohibited")
        elif opt in ("-qmp", "-qtest", "-gdb"):
            endpoint = option_parts(value)[0]
            if endpoint.startswith("unix:"):
                path = Path(endpoint[5:]).resolve()
                if is_prohibited_host_path(path):
                    raise ValueError("invalid control socket location")
            elif endpoint.startswith("tcp:"):
                host, separator, port = endpoint[4:].rpartition(":")
                if (not separator or host.strip("[]") not in ("127.0.0.1", "::1") or
                        not port.isdecimal() or not 0 < int(port) < 65536):
                    raise ValueError("TCP control channels must use a loopback endpoint")
            else:
                raise ValueError("control channels must be local sockets")
        elif opt in ("-kernel", "-initrd", "-dtb", "-bios"):
            regular_file(value)
        elif opt in ("-D", "-qtest-log") and value != "/dev/null":
            regular_file(value, output=True)
        elif opt == "-global":
            key, sep, setting = value.partition("=")
            if key in ("ps5169-reference.handoff-file", "qcom-sm8250-ufs.rpmb-file") and sep:
                regular_file(setting, output=key == "qcom-sm8250-ufs.rpmb-file")
                continue
            if key in ("ps5169-reference.firmware-powered",
                       "dio4480-reference.firmware-powered") and sep:
                if setting not in ("on", "off"):
                    raise ValueError("USB reference power must be explicit on/off")
                continue
            if key in ("arm-smmuv2.aarch64-granules", "mm8013-reference.raw-samples") and sep:
                if any(x in setting for x in ("/", ":")):
                    raise ValueError("model samples must be literal values")
                continue
            if (not sep or not key.startswith(("qcom-", "tb371fc-")) or
                    "vulkan" in key or "reims" in key or
                    (key == "qcom-sm8250-prng.enabled" and setting not in ("off", "false", "no")) or
                    (key.endswith(".sp-backend") and setting != "cpu") or
                    any(x in setting for x in ("/", ":", ","))):
                raise ValueError("unapproved model global or host graphics backend")
        elif opt == "-device":
            parts = option_parts(value)
            name, rest = parts[0], parts[1:]
            if name not in ("loader", "ufs-lu", "edu", "sd-card"):
                raise ValueError("host/unknown device attachment is prohibited: " + name)
            props = options_from_parts(rest) if rest else {}
            if name == "sd-card":
                if (not sdcc2 or set(props) != {"bus", "drive"} or
                        props["bus"] != "sd-bus" or props["drive"] not in known):
                    raise ValueError("SDCC2 requires an explicit SD bus and validated image node")
            if name == "loader" and "file" in props:
                regular_file(props["file"])
            if name == "ufs-lu" and props.get("drive") not in known:
                raise ValueError("UFS must use a validated image node")
        elif opt == "-blockdev":
            node = json.loads(value) if value.startswith("{") else options(value)
            block_node(node, known)
        elif opt == "-drive":
            props = options(value)
            if (set(props) - {"file", "format", "if", "id", "readonly", "cache", "aio"} or
                    props.get("format") not in ("raw", "qcow2") or props.get("if") != "none"):
                raise ValueError("drives require an explicit image format and if=none")
            image_file(props["file"])
            if "id" in props:
                known.add(props["id"])
        elif opt == "-incoming" and value != "defer":
            raise ValueError("incoming migration must be controlled explicitly with QMP")
    if not machine:
        raise ValueError("an explicit tb371fc machine is required")


if __name__ == "__main__":
    try:
        command = sys.argv[1:]
        validate_command(command)
        os.execv(command[0], command)
    except (ValueError, OSError, KeyError) as exc:
        raise SystemExit("TB371FC model-only launch refused: " + str(exc))
