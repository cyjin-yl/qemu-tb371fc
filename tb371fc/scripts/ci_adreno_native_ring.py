#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check the NativeAdreno driver ring's current boundary with pinned public SQE.

Use the existing dedicated QEMU build. Firmware, driver checkout, captures and
raw process logs live only in a private RUNNER_TEMP directory and are deleted
on exit. Only the bounded verdict and input hashes go to stdout; nothing is
placed in tb371fc-results or uploaded as an artifact.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import signal
import struct
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
from source_download import read_source

ROOT = Path(__file__).resolve().parents[2]
TEST = ROOT / "tb371fc/tests/test_adreno_a650_native_ring_fence.py"
GENERATOR = ROOT / "tb371fc/tests/native-adreno/generate_a6xx_cpinit_fixture.py"
FIXTURE = GENERATOR.parent / "a6xx-cpinit-ring.json"
GUARD = ROOT / "tb371fc/scripts/model_only.py"
UNIXNU_URL = "https://github.com/cyjin-yl/UniXNU-tb371fc.git"
FIRMWARE_COMMIT = "4bdcd62d61a8662934d8c7e52b3701ea3a9558e7"
FIRMWARE_URL = ("https://gitlab.com/kernel-firmware/linux-firmware/-/raw/" +
                FIRMWARE_COMMIT + "/qcom/a650_sqe.fw")
FIRMWARE_SHA256 = "c863ceac3a823af215205d7803776bfdc68098c2c2a5d2fd05b4aa77cd336b4b"
FIRMWARE_SIZE = 31964
FIRMWARE_VERSION = 0x016DD112
CHECKS = {
    "actual-SMC-selects-CB2", "SQE-file-format", "fixture-IOVAs-are-the-mapped-ones",
    "CP-init-hands-over-the-whole-ring", "stops-at-the-wait-loop-read-of-SQE-control-0x03b",
    "the-stop-names-the-unmodeled-control", "the-stop-is-a-microcode-fault",
    "CP_ME_INIT-and-CP_SCRATCH-ran-before-the-fence", "no-fence-value-was-written",
    "only-the-CP_HW_ERROR-interrupt",
}


class GateError(RuntimeError):
    """A bounded diagnostic that never includes child output or input bytes."""


def require(condition, message):
    if not condition:
        raise GateError(message)


def sha256(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def run_logged(argv, log, env, *, timeout=120, check=True):
    """Keep raw output private and reap the whole child group on a timeout."""
    with log.open("ab") as stream:
        process = subprocess.Popen(argv, stdout=stream, stderr=subprocess.STDOUT,
                                   stdin=subprocess.DEVNULL, env=env, start_new_session=True)
        try:
            code = process.wait(timeout=timeout)
        except BaseException:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            finally:
                # The leader may exit while descendants in our group ignore TERM.
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=5)
            raise
    require(not check or code == 0, "child command failed with exit " + str(code))
    return code


def validate_capture(generated, expected):
    require(generated.get("provenance") == expected["provenance"],
            "complete driver fixture provenance differs")
    require(generated == expected, "driver-produced ring or register payload differs")


def prepare_inputs(work, summary):
    """Download pinned public bytes and reproduce the complete driver fixture."""
    tmp = work / "tmp"
    tmp.mkdir()
    env = dict(os.environ, TMPDIR=str(tmp), PYTHONDONTWRITEBYTECODE="1", GIT_TERMINAL_PROMPT="0")
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        env.pop(key, None)

    summary["stage"] = "public-sqe-download"
    raw = read_source(FIRMWARE_URL, max_bytes=FIRMWARE_SIZE, timeout=20)
    require(len(raw) == FIRMWARE_SIZE and hashlib.sha256(raw).hexdigest() == FIRMWARE_SHA256,
            "public SQE size or SHA-256 mismatch")
    require(struct.unpack_from("<I", raw, 4)[0] == FIRMWARE_VERSION,
            "public SQE version does not match the boundary test")
    firmware = work / "a650_sqe.fw"
    firmware.write_bytes(raw)
    del raw
    summary["firmware"] = {"url": FIRMWARE_URL, "commit": FIRMWARE_COMMIT,
                           "size": FIRMWARE_SIZE, "sha256": FIRMWARE_SHA256}

    expected = json.loads(FIXTURE.read_text())
    provenance = expected["provenance"]
    commit = provenance["unixnu_commit"]
    require(isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}", commit),
            "driver fixture lacks a fixed full commit")
    spec = importlib.util.spec_from_file_location("native_adreno_capture", GENERATOR)
    generator = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(generator)
    sources = provenance["sources_sha256"]
    require(set(sources) == set(generator.SOURCES) and len(sources) == 8,
            "fixture does not pin the complete eight-source producer")

    summary["stage"] = "driver-checkout"
    checkout = work / "unixnu"
    log = work / "driver.log"
    run_logged(["git", "init", "--quiet", str(checkout)], log, env)
    run_logged(["git", "-C", str(checkout), "remote", "add", "origin", UNIXNU_URL], log, env)
    run_logged(["git", "-C", str(checkout), "fetch", "--quiet", "--no-tags", "--depth=1",
                "origin", commit], log, env)
    run_logged(["git", "-C", str(checkout), "checkout", "--quiet", "--detach", "FETCH_HEAD"], log, env)
    summary["stage"] = "driver-source-identities"
    for name in generator.SOURCES:
        path = checkout / name
        require(path.is_file() and not path.is_symlink() and sha256(path) == sources[name],
                "pinned driver source changed: " + name)
    require(sha256(GENERATOR.parent / "capture_a6xx_cpinit.cpp") == provenance["harness_sha256"],
            "driver capture harness differs from fixture provenance")

    summary["stage"] = "driver-producer-compile"
    capture = work / "driver-capture.json"
    # capture() compiles/runs the real producer and records the actual Git head,
    # every source hash and the harness hash. --check alone omits provenance.
    code = """import importlib.util, json, pathlib, sys
spec = importlib.util.spec_from_file_location('capture', sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
pathlib.Path(sys.argv[3]).write_text(json.dumps(module.capture(pathlib.Path(sys.argv[2]))))
"""
    run_logged([sys.executable, "-B", "-c", code, str(GENERATOR), str(checkout), str(capture)], log, env)
    generated = json.loads(capture.read_text())
    validate_capture(generated, expected)
    summary["fixture"] = {"sha256": sha256(FIXTURE), "unixnu_commit": commit,
                          "source_count": len(sources), "complete_provenance_matches": True,
                          "driver_produced_payload_matches": True,
                          "harness_sha256": provenance["harness_sha256"],
                          "generator_sha256": sha256(GENERATOR)}
    return firmware, expected, env


def guarded_launcher(work, qemu):
    """Add the model-only guard; leave the test's local AF_UNIX transport intact."""
    launcher = work / "qemu-model-only"
    launcher.write_text("#!/usr/bin/python3\nimport os, sys\n" +
                        "os.execv(sys.executable, [sys.executable, '-B', " + repr(str(GUARD)) +
                        ", " + repr(str(qemu)) +
                        ", '-global', 'qcom-adreno-a650.sp-backend=cpu', *sys.argv[1:]])\n")
    launcher.chmod(0o700)
    return launcher


def validate_result(result, fixture):
    require(result.get("passed") is True, "native driver boundary checks failed")
    require(result.get("sqe_sha256") == FIRMWARE_SHA256 and
            result.get("sqe_version") == hex(FIRMWARE_VERSION), "executed SQE identity differs")
    require(result.get("fixture") == fixture["provenance"], "executed driver fixture provenance differs")
    checks = result.get("checks", [])
    require(len(checks) == len(CHECKS) and {c.get("name") for c in checks} == CHECKS and
            all(c.get("passed") is True for c in checks), "native driver boundary checks are incomplete")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    args = parser.parse_args()
    summary = {"schema": "tb371fc-public-sqe-driver-boundary-ci-v1", "passed": False,
               "stage": "inputs", "fence_completion_claimed": False,
               "physical_device_result_claimed": False}
    try:
        runner_temp = Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)
        require(runner_temp.is_dir() and not runner_temp.is_relative_to(ROOT),
                "RUNNER_TEMP must be outside the source checkout")
        qemu = args.qemu.resolve(strict=True)
        require(qemu.is_file(), "dedicated QEMU binary is missing")
        before = sha256(qemu)
        summary["qemu_sha256"] = before
        summary["test_sha256"], summary["guard_sha256"] = sha256(TEST), sha256(GUARD)
        summary["helper_sha256"] = sha256(Path(__file__))
        head = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"],
                                       text=True, stderr=subprocess.DEVNULL).strip()
        commits = {"source_checkout_head": head, "github_sha": os.environ.get("GITHUB_SHA") or None,
                   "pull_request_head": os.environ.get("TB371FC_CI_PR_HEAD_SHA") or None}
        require(all(value is None or re.fullmatch(r"[0-9a-f]{40}", value)
                    for value in commits.values()), "source revision metadata is malformed")
        summary.update(commits)
        with tempfile.TemporaryDirectory(prefix="tb371fc-public-sqe-", dir=runner_temp) as temporary:
            work = Path(temporary)
            firmware, fixture, env = prepare_inputs(work, summary)
            launcher = guarded_launcher(work, qemu)
            output = work / "native-ring"
            summary["stage"] = "native-ring-boundary"
            code = run_logged([sys.executable, "-B", str(TEST), "--qemu", str(launcher),
                               "--sqe", str(firmware), "--out", str(output)],
                              work / "native-ring.log", env, timeout=90, check=False)
            summary["test_exit_code"] = code
            summary["qemu_sha256_after"] = sha256(qemu)
            summary["binary_unchanged"] = summary["qemu_sha256_after"] == before
            require(summary["binary_unchanged"] and sha256(firmware) == FIRMWARE_SHA256,
                    "QEMU or SQE input changed during execution")
            result = json.loads((output / "result.json").read_text())
            summary["failed_checks"] = [c["name"] for c in result.get("checks", [])
                                        if c.get("name") in CHECKS and c.get("passed") is not True]
            require(code == 0, "native driver boundary test exited unsuccessfully")
            validate_result(result, fixture)
            summary.update(passed=True, stage="complete", check_count=len(CHECKS),
                           firmware_pc=result["firmware_pc"], rptr=result["rptr"],
                           firmware_steps=result["firmware_steps"], binary_unchanged=True)
    except Exception as error:
        summary["error_type"] = type(error).__name__
        # GateError strings are authored diagnostics. Network/process errors
        # deliberately expose only their class, never an HTTP body or raw log.
        if isinstance(error, GateError):
            summary["error"] = str(error)
    print(json.dumps(summary, sort_keys=True))
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
