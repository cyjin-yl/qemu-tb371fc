#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Run the real NativeMetal A650 IR3 against the standalone SP/IR3 core.

This executes model code with fixture GPU-VA callbacks. It does not start QEMU,
submit PM4, implement an SMMU, boot firmware, or access a physical GPU. Results
and binaries must be written outside the source repository.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys


REPO = Path(__file__).resolve().parents[2]
FIXTURE = REPO / "tb371fc/tests/fixtures/nativemetal-a650-compute"
IR3_SHA256 = "dafa26fa0ef52004950b17c41312c60cfdb77bb15a34de4817d330fa29f05707"
AIR_SHA256 = "564da28076bb1a6ab21ba94edf86a97951b2ce0720382946e6645b4002f380cb"
NATIVEMETAL_COMMIT = "29d42d6bc9e5dc6467b9df9e60cfd3058c7c81fb"
MESA_COMMIT = "85fda3b36405bcaea8bffc64aa4f2651dc90770d"
EXPECTED_CASES = {
    "r32_two_workgroups", "r16_two_workgroups",
    "r32_fdl_xyz1_two_workgroups", "r16_fdl_xyz1_two_workgroups",
    "descriptor_read_fault", "descriptor_unchecked_read_fault",
    "descriptor_bad_format_unsupported",
    "descriptor_shrunk_elements_bad_memory",
    "descriptor_allocation_extends_bounds",
    "hlsq_base_mismatch_unsupported",
    "readonly_output_fault", "unmapped_output_fault",
    "partial_output_fault", "partial_word_output_fault",
}


def identity(path: Path) -> dict:
    data = path.read_bytes()
    return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def utc() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def run(command: list[str], log: Path, env: dict[str, str], timeout: int) -> dict:
    started = utc()
    try:
        proc = subprocess.run(
            command, cwd=REPO, env=env, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, timeout=timeout, check=False,
        )
        raw, code, timed_out = proc.stdout, proc.returncode, False
    except subprocess.TimeoutExpired as exc:
        raw, code, timed_out = exc.stdout or b"", None, True
    log.write_bytes(raw)
    return {
        "command": command, "started_utc": started, "finished_utc": utc(),
        "exit_code": code, "timed_out": timed_out,
        "log": log.name, "log_sha256": hashlib.sha256(raw).hexdigest(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--cc", default=os.environ.get("CC", "cc"))
    parser.add_argument("--sanitizers", choices=("undefined", "address,undefined"),
                        default="address,undefined")
    parser.add_argument("--no-leak-check", action="store_true",
                        help="Explicitly disable LSan; recorded in the result")
    args = parser.parse_args()
    out = args.out.resolve()
    if out == REPO or REPO in out.parents:
        parser.error("--out must be outside the source repository")
    if out.exists() and any(out.iterdir()):
        parser.error("--out must be absent or empty; preserve earlier results")
    cc = shlex.split(args.cc)
    if not cc or not shutil.which(cc[0]):
        parser.error("--cc executable is unavailable")
    out.mkdir(parents=True, exist_ok=True)

    env = os.environ.copy()
    leak_check = "address" in args.sanitizers and not args.no_leak_check
    env["ASAN_OPTIONS"] = f"detect_leaks={int(leak_check)}:halt_on_error=1"
    env["UBSAN_OPTIONS"] = "halt_on_error=1:print_stacktrace=1"
    report = {
        "schema": "adreno-nativemetal-sp-core/v1", "passed": False,
        "scope": "standalone-ir3-sp-with-fixture-memory",
        "started_utc": utc(), "nativemetal_commit": NATIVEMETAL_COMMIT,
        "mesa_commit": MESA_COMMIT, "a650_chip_id": "0x06050002",
        "model_core_executed": False, "qemu_device_execution": False,
        "pm4_submission_tested": False, "smmu_execution_tested": False,
        "firmware_boot_tested": False, "physical_gpu_tested": False,
        "sanitizers": args.sanitizers.split(","),
        "leak_check_enabled": leak_check, "inputs": {}, "targets": [],
    }
    sources = [
        "hw/display/qcom-adreno-ir3.c", "hw/display/qcom-adreno-sp.c",
        "include/hw/display/qcom-adreno-ir3.h",
        "include/hw/display/qcom-adreno-sp.h",
        "include/hw/display/qcom-adreno-tex.h",
        "tb371fc/tests/test_adreno_ir3.c",
        "tb371fc/tests/test_adreno_ir3_register_limits.c",
        "tb371fc/tests/test_adreno_sp.c",
        "tb371fc/tests/test_adreno_sp_nativemetal.c",
        "tb371fc/tests/run_adreno_sp_nativemetal.py",
    ]
    try:
        shader = FIXTURE / "a650_compute.ir3.bin"
        air = FIXTURE / "a650_compute.ll"
        shader_id, air_id = identity(shader), identity(air)
        if shader_id != {"bytes": 128, "sha256": IR3_SHA256}:
            raise ValueError("fixed NativeMetal A650 IR3 input does not match")
        if air_id["sha256"] != AIR_SHA256:
            raise ValueError("fixed authored AIR input does not match")
        for path in sources + [str(shader.relative_to(REPO)),
                               str(air.relative_to(REPO))]:
            report["inputs"][path] = identity(REPO / path)
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=REPO, check=False,
            capture_output=True, text=True,
        )
        report["git_head"] = head.stdout.strip() if head.returncode == 0 else None
        state = subprocess.run(
            ["git", "status", "--porcelain"], cwd=REPO, check=False,
            capture_output=True, text=True,
        )
        report["git_worktree_dirty"] = (
            bool(state.stdout) if state.returncode == 0 else None
        )
        compiler = run(cc + ["--version"], out / "compiler.log", env, 30)
        report["compiler"] = compiler
        if compiler["exit_code"] != 0:
            raise RuntimeError("compiler identity command failed")

        targets = [
            ("ir3", "test_adreno_ir3.c", False, []),
            ("register-limits", "test_adreno_ir3_register_limits.c", False, []),
            ("sp", "test_adreno_sp.c", True, []),
            ("nativemetal", "test_adreno_sp_nativemetal.c", True, [str(shader)]),
        ]
        flags = [
            "-std=c11", "-O2", "-g", "-Wall", "-Wextra", "-Werror",
            f"-fsanitize={args.sanitizers}", "-fno-sanitize-recover=all",
            "-fno-omit-frame-pointer", "-I", str(REPO / "include"),
        ]
        for name, test, needs_sp, extra in targets:
            binary = out / name
            command = cc + flags + [str(REPO / "hw/display/qcom-adreno-ir3.c")]
            if needs_sp:
                command.append(str(REPO / "hw/display/qcom-adreno-sp.c"))
            command += [str(REPO / "tb371fc/tests" / test), "-lm", "-o", str(binary)]
            target = {"name": name, "passed": False}
            report["targets"].append(target)
            target["build"] = run(command, out / f"{name}-build.log", env, 120)
            if target["build"]["exit_code"] != 0:
                raise RuntimeError(f"{name} build failed; see {name}-build.log")
            target["binary"] = identity(binary)
            target["execution"] = run(
                [str(binary)] + extra, out / f"{name}-run.log", env, 60,
            )
            report["model_core_executed"] = True
            log = (out / f"{name}-run.log").read_text(errors="replace")
            if target["execution"]["exit_code"] != 0:
                raise RuntimeError(f"{name} execution failed; see {name}-run.log")
            if name == "nativemetal":
                cases = re.findall(r"^PASS ([a-z0-9_-]+)$", log, re.MULTILINE)
                if set(cases) != EXPECTED_CASES or len(cases) != len(set(cases)):
                    raise RuntimeError("missing, unexpected or duplicate NativeMetal cases")
                target["cases"] = cases
                target["case_count"] = len(cases)
            else:
                groups = re.findall(r"\b([0-9]+) groups passed\b", log)
                if len(groups) != 1 or int(groups[0]) == 0:
                    raise RuntimeError(f"{name} did not report completed groups")
                target["groups_passed"] = int(groups[0])
            target["passed"] = True
            print(f"PASS {name}", flush=True)
        for path, before in report["inputs"].items():
            if identity(REPO / path) != before:
                raise RuntimeError(f"input changed during execution: {path}")
        report["passed"] = True
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        report["error"] = {"type": type(exc).__name__, "message": str(exc)}
        print(str(exc), file=sys.stderr)
    finally:
        report["finished_utc"] = utc()
        (out / "result.json").write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n",
        )
        print(f"Result: {out / 'result.json'}", flush=True)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
