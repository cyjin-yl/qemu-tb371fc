#!/usr/bin/env python3
"""Compile the actual handoff helpers against libfdt and run host fixtures.

The temporary include contains unmodified function definitions from QEMU.
Only the surrounding object/CPU plumbing is stubbed by the C harness. This
checks the producer on older system libfdt without private board input.
With --qemu, synthetic images also exercise the actual paused DT handoff.
It is not a Linux boot or native-hardware result.
"""

import argparse
import hashlib
import json
from pathlib import Path
import re
import struct
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]
FUNCTIONS = {
    "system/device_tree.c": (
        "findnode_nofail", "qemu_fdt_setprop", "qemu_fdt_setprop_cell",
        "qemu_fdt_setprop_u64", "qemu_fdt_setprop_string",
        "qemu_fdt_nop_node", "qemu_fdt_add_subnode",
    ),
    "hw/arm/boot.c": ("fdt_add_psci_node",),
}


def extract(source, name):
    pattern = (rf"^(?:static )?(?:int|void) {re.escape(name)}"
               rf"\([^;{{}}]*\)\n\{{.*?^\}}")
    matches = re.findall(pattern, source, flags=re.M | re.S)
    if len(matches) != 1:
        raise ValueError(f"expected exactly one definition of {name}")
    return matches[0] + "\n"


def live_memory_cases(qemu, out):
    """Exercise the real loader with public metadata; no guest instructions."""
    live = out / "live"
    live.mkdir()
    kernel = live / "Image"
    header = bytearray(64)
    struct.pack_into("<QQ", header, 8, 0x80000, 0x100000)
    header[56:60] = b"ARM\x64"
    kernel.write_bytes(header)
    initrd = live / "initrd"
    initrd.write_bytes(b"public handoff fixture\n")
    cpu_dts = "\n".join(f'''        cpu@{i << 8:x} {{
            device_type = "cpu";
            compatible = "arm,{'cortex-a55' if i < 4 else 'cortex-a77'}";
            reg = <0 {i << 8}>;
            enable-method = "psci";
        }};''' for i in range(8))
    results = {}
    for label, node, ddr in (("stock-name", "memory", 8),
                             ("unit-name", "memory@80000000", 5),
                             ("generated", "memory", 8)):
        dts, dtb = live / f"{label}.dts", live / f"{label}.dtb"
        tlmm_dts = """
    soc {
        pinctrl@f100000 {
            compatible = "qcom,sm8250-pinctrl";
            gpio-reserved-ranges = <49 2>;
        };
    };
""" if label == "stock-name" else ""
        dts.write_text(f'''/dts-v1/;
/ {{
    #address-cells = <2>;
    #size-cells = <2>;
    cpus {{
        #address-cells = <2>;
        #size-cells = <0>;
{cpu_dts}
    }};
    {node} {{
        device_type = "memory";
        reg = <0 0x80000000 0 0x100000>;
        ddr_device_type = <{ddr}>;
        phandle = <0x321>;
        vendor,opaque = [00 01 ff 80 00 42];
        metadata {{ vendor,marker = "keep-child"; }};
    }};
    consumer {{ memory = <0x321>; }};
{tlmm_dts}
}};
''')
        command = ["dtc", "-q", "-I", "dts", "-O", "dtb",
                   "-o", str(dtb), str(dts)]
        result = subprocess.run(command, capture_output=True, text=True,
                                timeout=30, check=False)
        if result.returncode:
            raise RuntimeError(f"fixture dtc failed: {result.stderr.strip()}")
        command = [sys.executable,
                   str(ROOT / "tb371fc/scripts/validate_boot_layout.py"),
                   "--qemu", str(qemu), "--kernel", str(kernel),
                   "--initrd", str(initrd), "--reference-dtb", str(dtb),
                   "--work-dir", str(live / label)]
        if label != "generated":
            command += ["--dtb", str(dtb)]
        result = subprocess.run(command, capture_output=True, text=True,
                                timeout=45, check=False)
        (live / f"{label}.stdout").write_text(result.stdout)
        (live / f"{label}.stderr").write_text(result.stderr)
        details = json.loads((live / label / "result.json").read_text())
        results[label] = {"all_passed": details["all_passed"],
                          "checks": len(details["checks"])}
        if result.returncode or not details["all_passed"]:
            failed = [c["name"] for c in details["checks"] if not c["passed"]]
            raise RuntimeError(f"paused {label} handoff failed: "
                               f"{details.get('error') or failed}")
    # No metadata is silently discarded when multiple nodes cannot be merged.
    duplicate = live / "multiple.dts"
    duplicate.write_text((live / "stock-name.dts").read_text().replace(
        '    consumer {', '    memory@c0000000 { device_type = "memory"; };\n'
        '    consumer {'))
    dtb = live / "multiple.dtb"
    result = subprocess.run(["dtc", "-q", "-I", "dts", "-O", "dtb",
                             "-o", str(dtb), str(duplicate)],
                            capture_output=True, text=True, timeout=30,
                            check=False)
    if result.returncode:
        raise RuntimeError(f"multiple-node dtc failed: {result.stderr.strip()}")
    result = subprocess.run([str(qemu), "-M", "tb371fc", "-m", "8G", "-smp", "8",
                             "-accel", "tcg", "-S", "-display", "none",
                             "-serial", "none", "-monitor", "none",
                             "-kernel", str(kernel), "-dtb", str(dtb)],
                            capture_output=True, text=True, timeout=15,
                            check=False)
    (live / "multiple.stderr").write_text(result.stderr)
    if (result.returncode == 0 or
            "multiple memory nodes are unsupported" not in result.stderr):
        raise RuntimeError("ambiguous memory-node metadata was not rejected")
    results["multiple-nodes-rejected"] = True
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--cc", default="cc")
    parser.add_argument("--qemu", type=Path,
                        help="Also verify paused memory-resident DT handoff")
    parser.add_argument("--libfdt-include", type=Path)
    parser.add_argument("--libfdt-library", type=Path)
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    receipt = {"status": "failed", "scope": "host_producer_fixture",
               "guest_executed": False, "native_hardware_pass": False}
    try:
        files = list(FUNCTIONS) + [
            "include/hw/arm/boot.h", "hw/arm/lenovo-tb371fc.c",
            "target/arm/kvm-consts.h", "tb371fc/tests/boot_fdt_handoff_test.c",
            "tb371fc/tests/test_boot_fdt_handoff.py",
            "tb371fc/scripts/validate_boot_layout.py",
            "tb371fc/scripts/validate_machine.py",
        ]
        raw = {name: (ROOT / name).read_bytes() for name in files}
        receipt["source_sha256"] = {
            name: hashlib.sha256(data).hexdigest() for name, data in raw.items()
        }
        # Prevent a helper-only test from overlooking the board opt-in wiring.
        wiring = {
            "include/hw/arm/boot.h": "bool preserve_psci_node;",
            "hw/arm/lenovo-tb371fc.c":
                "s->bootinfo.preserve_psci_node = true;",
            "hw/arm/boot.c":
                "fdt_add_psci_node(fdt, cpu, binfo->preserve_psci_node);",
        }
        for name, required in wiring.items():
            if raw[name].decode().count(required) != 1:
                raise ValueError(f"missing or ambiguous board wiring in {name}")
        generated = "\n".join(
            extract(raw[name].decode(), function)
            for name, functions in FUNCTIONS.items() for function in functions
        )
        (out / "handoff-functions.inc").write_text(generated)
        receipt["extracted_functions_sha256"] = hashlib.sha256(
            generated.encode()).hexdigest()
        command = [args.cc, "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror",
                   "-I", str(ROOT), "-I", str(out)]
        if args.libfdt_include:
            command += ["-I", str(args.libfdt_include.resolve())]
        command += [str(ROOT / "tb371fc/tests/boot_fdt_handoff_test.c")]
        if args.libfdt_library:
            library = args.libfdt_library.resolve()
            receipt["libfdt_library_sha256"] = hashlib.sha256(
                library.read_bytes()).hexdigest()
            command += [str(library)]
        else:
            command += ["-lfdt"]
        command += ["-o", str(out / "boot-fdt-handoff-test")]
        receipt["compile_argv"] = command
        result = subprocess.run(command, capture_output=True, text=True,
                                timeout=60, check=False)
        (out / "compile.stdout").write_text(result.stdout)
        (out / "compile.stderr").write_text(result.stderr)
        if result.returncode:
            raise RuntimeError(f"compiler failed ({result.returncode}): "
                               f"{result.stderr.strip()}")
        result = subprocess.run([str(out / "boot-fdt-handoff-test")],
                                capture_output=True, text=True, timeout=30,
                                check=False)
        (out / "fixture.stdout").write_text(result.stdout)
        (out / "fixture.stderr").write_text(result.stderr)
        if result.returncode:
            raise RuntimeError(f"fixture failed ({result.returncode}): "
                               f"{result.stderr.strip()}")
        fixture = json.loads(result.stdout)
        if fixture.get("status") != "passed" or fixture.get("cases") != 17:
            raise ValueError(f"incomplete fixture result: {fixture}")
        receipt["fixture"] = fixture
        if args.qemu:
            qemu = args.qemu.resolve()
            receipt["scope"] = "host_producer_fixture_and_paused_handoff"
            receipt["qemu_sha256"] = hashlib.sha256(qemu.read_bytes()).hexdigest()
            receipt["live_memory"] = live_memory_cases(qemu, out)
        receipt["status"] = "passed"
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        receipt["error"] = str(exc)
    (out / "result.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps(receipt, sort_keys=True))
    return 0 if receipt["status"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
