#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check the C++ driver and Rust encoder boundaries with pinned public SQE.

Use the existing dedicated QEMU build. Firmware, driver checkout, captures and
raw process logs live only in a private RUNNER_TEMP directory and are deleted
on exit. Only the bounded verdict, input identities and the fixed public
instruction window go to stdout; nothing is placed in tb371fc-results or
uploaded as an artifact.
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
import shutil
import struct
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
from source_download import read_source

ROOT = Path(__file__).resolve().parents[2]
TEST = ROOT / "tb371fc/tests/test_adreno_a650_native_ring_fence.py"
NATIVE = ROOT / "tb371fc/tests/native-adreno"
IRQ_BRIDGE = NATIVE / "native_adreno_irq_bridge.cpp"
IRQ_HOST_TEST = ROOT / "tb371fc/tests/test_native_adreno_irq_bridge.py"
IRQ_SOURCES = ("drivers/Adreno650/NativeAdrenoIrq.cpp",
               "drivers/Adreno650/NativeAdrenoIrq.h",
               "drivers/Adreno650/NativeAdrenoRing.h")
IRQ_SHIMS = ("shim/IOKit/IOLib.h", "shim/IOKit/IOTypes.h")
IRQ_CHECKS = (
    "native-irq-programMask-live-mask-readback",
    "native-irq-handle-CP-error-without-fence",
    "native-irq-ack-before-live-cause-read",
    "native-irq-W1C-retracts-only-RBBM-level",
    "native-irq-W1C-preserves-CP-stop",
    "native-irq-W1C-does-not-write-fence",
)
IRQ_HOST_CHECKS = (
    "test_barrier_readback_exception_is_an_io_error",
    "test_clear_write_exception_is_an_io_error",
    "test_mask_read_exception_is_an_io_error",
)
PRODUCERS = {
    "driver": {"generator": NATIVE / "generate_a6xx_cpinit_fixture.py",
               "fixture": NATIVE / "a6xx-cpinit-ring.json",
               "harness": NATIVE / "capture_a6xx_cpinit.cpp",
               "commit": "1d550afe64f50ffc7408fe387693a1b7bc3d746d", "sources": 8},
    "rust": {"generator": NATIVE / "generate_a650_pm4_fixture.py",
             "fixture": NATIVE / "a650-pm4-stream.json",
             "harness": NATIVE / "a650_pm4_stream.rs",
             "commit": "07660a25b5587e1b1abc7cf608cc2c4bfbe12dc1", "sources": 3},
}
RUST_VERSION = "1.85.0"
GUARD = ROOT / "tb371fc/scripts/model_only.py"
UNIXNU_URL = "https://github.com/cyjin-yl/UniXNU-tb371fc.git"
FIRMWARE_COMMIT = "4bdcd62d61a8662934d8c7e52b3701ea3a9558e7"
FIRMWARE_URL = ("https://gitlab.com/kernel-firmware/linux-firmware/-/raw/" +
                FIRMWARE_COMMIT + "/qcom/a650_sqe.fw")
FIRMWARE_SHA256 = "c863ceac3a823af215205d7803776bfdc68098c2c2a5d2fd05b4aa77cd336b4b"
FIRMWARE_SIZE = 31964
FIRMWARE_VERSION = 0x016DD112
BOUNDARY_PC, BOUNDARY_WORD = 0x161, 0xB80A003B
BOUNDARY_WINDOW_START, BOUNDARY_WINDOW_WORDS = 0x15E, 16
PREFIX_CHECKS = ("actual-SMC-selects-CB2", "SQE-file-format", "fixture-IOVAs-are-the-mapped-ones")
STOP_CHECKS = ("stops-at-the-wait-loop-read-of-SQE-control-0x03b",
    "the-stop-names-the-unmodeled-control", "the-stop-is-a-microcode-fault",
)
TAIL_CHECKS = ("no-fence-value-was-written", "only-the-CP_HW_ERROR-interrupt")
CHECKS = {
    "driver": PREFIX_CHECKS + ("CP-init-ring-is-pinned",) + STOP_CHECKS +
              ("CP_ME_INIT-and-CP_SCRATCH-ran-before-the-fence",) + TAIL_CHECKS,
    "rust": PREFIX_CHECKS + ("rust-fixture-IOVAs-are-the-mapped-ones",
                            "the-first-driver-packet-is-CP_ME_INIT") + STOP_CHECKS +
            ("the-Rust-CP_MEM_WRITE-wrote-the-marker-and-nothing-else",
             "the-SQE-stopped-inside-the-Rust-timestamp") + TAIL_CHECKS,
}
SCOPES = {
    "driver": "NativeAdreno A6XX CP init ring up to the first unmodeled SQE access",
    "rust": "the driver CP_ME_INIT, then the Rust a650-pm4 words, up to the first unmodeled SQE access",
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
    # Canonical JSON also distinguishes bool/int/float substitutions.
    require(canonical(generated.get("provenance")) == canonical(expected["provenance"]),
            "complete driver fixture provenance differs")
    require(canonical(generated) == canonical(expected), "producer fixture content differs")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def rust_toolchain(work, summary, env):
    versions = {}
    for tool in ("rustc", "cargo"):
        log = work / (tool + "-version.log")
        run_logged([tool, "--version"], log, env, timeout=30)
        version = log.read_text().strip()
        require(re.fullmatch(re.escape(tool + " " + RUST_VERSION) +
                             r" \([0-9a-f]{7,40} \d{4}-\d{2}-\d{2}\)", version),
                "required stable toolchain differs: " + tool)
        versions[tool] = version
    summary["rust_toolchain"] = dict(versions, required_version=RUST_VERSION, offline=True)


def prepare_producer(work, summary, env, case):
    spec_data = PRODUCERS[case]
    generator_path, fixture = spec_data["generator"], spec_data["fixture"]
    expected = json.loads(fixture.read_text())
    provenance = expected["provenance"]
    commit = provenance["unixnu_commit"]
    require(commit == spec_data["commit"], "fixture does not name the pinned " + case + " commit")
    spec = importlib.util.spec_from_file_location("native_adreno_capture_" + case, generator_path)
    generator = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(generator)
    sources = provenance["sources_sha256"]
    require(set(sources) == set(generator.SOURCES) and len(sources) == spec_data["sources"],
            "fixture does not pin the complete " + case + " producer")

    summary["stage"] = case + "-checkout"
    checkout = work / ("unixnu-" + case)
    log = work / (case + ".log")
    run_logged(["git", "init", "--quiet", str(checkout)], log, env)
    run_logged(["git", "-C", str(checkout), "config", "core.sparseCheckout", "true"], log, env)
    (checkout / ".git/info/sparse-checkout").write_text(
        "".join("/" + name + "\n" for name in generator.SOURCES))
    run_logged(["git", "-C", str(checkout), "remote", "add", "origin", UNIXNU_URL], log, env)
    run_logged(["git", "-C", str(checkout), "fetch", "--quiet", "--no-tags", "--depth=1", "--filter=blob:none",
                "origin", commit], log, env)
    run_logged(["git", "-C", str(checkout), "checkout", "--quiet", "--detach", "FETCH_HEAD"], log, env)
    summary["stage"] = case + "-source-identities"
    for name in generator.SOURCES:
        path = checkout / name
        require(path.is_file() and not path.is_symlink() and sha256(path) == sources[name],
                "pinned producer source changed: " + name)
    require(sha256(spec_data["harness"]) == provenance["harness_sha256"],
            "capture harness differs from fixture provenance: " + case)

    summary["stage"] = case + "-producer-compile"
    capture = work / (case + "-capture.json")
    # capture() compiles/runs the real producer and records the actual Git head,
    # every source hash and the harness hash. --check alone omits provenance.
    code = """import importlib.util, json, pathlib, sys
spec = importlib.util.spec_from_file_location('capture', sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
pathlib.Path(sys.argv[3]).write_text(json.dumps(module.capture(pathlib.Path(sys.argv[2]))))
"""
    run_logged([sys.executable, "-B", "-c", code, str(generator_path), str(checkout), str(capture)], log, env)
    generated = json.loads(capture.read_text())
    validate_capture(generated, expected)
    summary["fixtures"][case] = {"sha256": sha256(fixture), "unixnu_commit": commit,
                                "source_count": len(sources), "sources_sha256": sources,
                                "complete_provenance_matches": True,
                                "producer_content_matches": True,
                                "harness_sha256": provenance["harness_sha256"],
                                "generator_sha256": sha256(generator_path)}
    return expected


def prepare_inputs(work, summary):
    """Reproduce both complete fixtures, with the Rust producer offline."""
    tmp = work / "tmp"
    tmp.mkdir()
    env = dict(os.environ, TMPDIR=str(tmp), PYTHONDONTWRITEBYTECODE="1", GIT_TERMINAL_PROMPT="0",
               CARGO_HOME=str(work / "cargo-home"), CARGO_NET_OFFLINE="true")
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        env.pop(key, None)
    summary["stage"] = "rust-toolchain"
    rust_toolchain(work, summary, env)
    summary["stage"] = "public-sqe-download"
    raw = read_source(FIRMWARE_URL, max_bytes=FIRMWARE_SIZE, timeout=20)
    require(len(raw) == FIRMWARE_SIZE and hashlib.sha256(raw).hexdigest() == FIRMWARE_SHA256,
            "public SQE size or SHA-256 mismatch")
    require(struct.unpack_from("<I", raw, 4)[0] == FIRMWARE_VERSION,
            "public SQE version does not match the boundary test")
    require(struct.unpack_from("<I", raw, 4 + 4 * BOUNDARY_PC)[0] == BOUNDARY_WORD,
            "public SQE boundary instruction differs")
    # Static bytes from this authenticated public input, not an execution trace.
    offset = 4 + 4 * BOUNDARY_WINDOW_START
    window = raw[offset:offset + 4 * BOUNDARY_WINDOW_WORDS]
    summary["firmware"] = {"url": FIRMWARE_URL, "commit": FIRMWARE_COMMIT,
                           "size": FIRMWARE_SIZE, "sha256": FIRMWARE_SHA256,
                           "boundary_window": {
                               "first_pc": hex(BOUNDARY_WINDOW_START),
                               "pc_units": "instruction-dwords",
                               "file_offset_bytes": offset, "bytes": len(window),
                               "sha256": hashlib.sha256(window).hexdigest(),
                               "words_le": ["0x%08x" % word for word in
                                            struct.unpack("<%dI" % BOUNDARY_WINDOW_WORDS, window)]}}
    firmware = work / "a650_sqe.fw"
    firmware.write_bytes(raw)
    del raw
    summary["fixtures"] = {}
    fixtures = {case: prepare_producer(work, summary, env, case) for case in PRODUCERS}
    return firmware, fixtures, env


def prepare_irq_bridge(work, summary, fixtures, env):
    """Compile the unchanged IRQ class from the already verified checkout."""
    checkout = work / "unixnu-driver"
    sources = {name: fixtures["driver"]["provenance"]["sources_sha256"][name]
               for name in IRQ_SOURCES}
    inputs = {checkout / name: digest for name, digest in sources.items()}
    for path in (IRQ_BRIDGE, IRQ_HOST_TEST, TEST, *(NATIVE / name for name in IRQ_SHIMS)):
        require(path.is_file() and not path.is_symlink(), "IRQ bridge input is missing")
        inputs[path] = sha256(path)
    require(all(sha256(path) == digest for path, digest in inputs.items()),
            "IRQ bridge source differs from the pinned producer")
    compiler_name = shutil.which("c++")
    require(compiler_name is not None, "IRQ bridge C++ compiler is missing")
    compiler = Path(compiler_name).resolve(strict=True)
    log = work / "irq-bridge.log"
    version_log = work / "irq-compiler-version.log"
    summary["stage"] = "native-irq-compile"
    run_logged([str(compiler), "--version"], version_log, env, timeout=30)
    version_lines = version_log.read_text().splitlines()
    require(bool(version_lines), "IRQ compiler version output is empty")
    version = version_lines[0]
    require(0 < len(version) <= 240, "IRQ compiler version is malformed")
    library = work / "native-adreno-irq.so"
    flags = ["-std=c++17", "-O1", "-Wall", "-Wextra", "-Werror",
             "-fPIC", "-shared", "-Wl,--no-undefined"]
    run_logged([str(compiler), *flags, "-I", str(NATIVE / "shim"),
                "-I", str(checkout / "drivers/Adreno650"), str(IRQ_BRIDGE),
                str(checkout / "drivers/Adreno650/NativeAdrenoIrq.cpp"),
                "-o", str(library)], log, env)
    bridge = {
        "unixnu_commit": PRODUCERS["driver"]["commit"],
        "sources_sha256": sources, "source_count": len(sources),
        "bridge_source_sha256": inputs[IRQ_BRIDGE],
        "adapter_sha256": inputs[TEST], "host_test_sha256": inputs[IRQ_HOST_TEST],
        "shim_sources_sha256": {name: inputs[NATIVE / name] for name in IRQ_SHIMS},
        "compiler_version": version, "compiler_sha256": sha256(compiler),
        "compile_flags": flags, "library_sha256": sha256(library),
        "barrier_scope": "serialized QTest MMIO status readback",
        "xnu_interrupt_controller_claimed": False,
        "architectural_memory_ordering_claimed": False,
    }
    summary["irq_consumer"] = bridge
    summary["stage"] = "native-irq-callback-checks"
    output = work / "irq-callback-checks.json"
    run_logged([sys.executable, "-B", str(IRQ_HOST_TEST),
                "--irq-bridge", str(library), "--out", str(output)], log, env)
    checks = json.loads(output.read_text())
    require(canonical(checks) == canonical({
        "passed": True, "tests": list(IRQ_HOST_CHECKS), "tests_run": len(IRQ_HOST_CHECKS),
        "failures": 0, "errors": 0, "skipped": 0}),
        "IRQ callback checks are missing or failed")
    bridge["host_checks"] = checks
    require(sha256(library) == bridge["library_sha256"] and
            all(sha256(path) == digest for path, digest in inputs.items()),
            "IRQ bridge or sources changed during callback checks")
    return library, inputs


def guarded_launcher(work, qemu):
    """Add the model-only guard; leave the test's local AF_UNIX transport intact."""
    launcher = work / "qemu-model-only"
    launcher.write_text("#!/usr/bin/python3\nimport os, sys\n" +
                        "os.execv(sys.executable, [sys.executable, '-B', " + repr(str(GUARD)) +
                        ", " + repr(str(qemu)) +
                        ", '-global', 'qcom-adreno-a650.sp-backend=cpu', *sys.argv[1:]])\n")
    launcher.chmod(0o700)
    return launcher


def validate_result(result, fixtures, case):
    fields = {"passed", "checks", "fixture", "case", "scope", "sqe_sha256", "sqe_version",
              "firmware_steps", "firmware_pc", "firmware_instruction", "rptr", "fault_log",
              "qemu_exit_code", "irq_consumer"}
    if case == "rust":
        fields.add("rust_fixture")
    require(isinstance(result, dict) and set(result) == fields,
            "native boundary result is incomplete or has an error: " + case)
    require(result["passed"] is True and result["case"] == case and result["scope"] == SCOPES[case],
            "native boundary case/scope differs: " + case)
    require(type(result["qemu_exit_code"]) is int and result["qemu_exit_code"] == 0,
            "QEMU did not exit cleanly: " + case)
    require(result.get("sqe_sha256") == FIRMWARE_SHA256 and
            result.get("sqe_version") == hex(FIRMWARE_VERSION), "executed SQE identity differs")
    require(canonical(result["fixture"]) == canonical(fixtures["driver"]["provenance"]),
            "executed driver fixture provenance differs")
    if case == "rust":
        require(canonical(result["rust_fixture"]) == canonical(fixtures["rust"]["provenance"]),
                "executed Rust fixture provenance differs")
    checks = result["checks"]
    require(isinstance(checks, list) and all(isinstance(c, dict) and
            set(c) == {"name", "passed", "detail"} for c in checks), "malformed boundary checks")
    require(tuple(c["name"] for c in checks) == CHECKS[case] and all(c["passed"] is True for c in checks),
            "native boundary checks are missing, reordered, duplicated or failed: " + case)
    ring = fixtures["driver"]["ring"]
    if case == "rust":
        ring = ring[:9] + fixtures["rust"]["words"]
    require(type(result["firmware_steps"]) is int and result["firmware_steps"] > 0 and
            result["firmware_pc"] == hex(BOUNDARY_PC) and
            result["firmware_instruction"] == "0x%08x" % BOUNDARY_WORD and
            type(result["rptr"]) is int and
            len(ring) - 5 < result["rptr"] < len(ring), "recorded firmware boundary differs")
    faults = result["fault_log"]
    require(isinstance(faults, list) and faults and all(isinstance(f, str) for f in faults) and
            faults[-1].endswith("unimplemented hardware control read 0x3b"),
            "recorded fault does not name the unsupported control")
    details = {c["name"]: c["detail"] for c in checks}
    expected = {name: None for name in CHECKS[case]}
    expected.update({STOP_CHECKS[0]: "0x161", STOP_CHECKS[1]: faults,
                     STOP_CHECKS[2]: "0x2", TAIL_CHECKS[1]: "0x200"})
    if case == "driver":
        expected["CP_ME_INIT-and-CP_SCRATCH-ran-before-the-fence"] = {
            "scratch2": 1, "rptr": result["rptr"]}
    else:
        marker = struct.pack("<%dI" % len(fixtures["rust"]["marker"]), *fixtures["rust"]["marker"])
        expected["the-Rust-CP_MEM_WRITE-wrote-the-marker-and-nothing-else"] = \
            (marker + bytes([0xa5]) * (16 - len(marker))).hex()
        expected["the-SQE-stopped-inside-the-Rust-timestamp"] = {"rptr": result["rptr"]}
    require(canonical(details) == canonical(expected), "successful check details contradict the result: " + case)


def validate_irq_result(result, fixtures, bridge):
    """Bind the additional live consumer checks without weakening old checks."""
    mask = fixtures["driver"]["rbbm_int_0_mask"]
    expected = {
        "passed": True,
        "checks": [{"name": name, "passed": True} for name in IRQ_CHECKS],
        "bridge_sha256": bridge["library_sha256"],
        "bridge_sha256_after": bridge["library_sha256"],
        "callback_error": None, "mask_vm_stopped": True, "handler_vm_stopped": True,
        "program_mask_return": 0, "programmed_mask": mask,
        "decoded": {"return_code": 0, "flags": (1 << 2) | (1 << 9),
                    "status": 0x200, "unknown": 0, "cp_status": 2, "protect_status": 0},
        "operations": [
            ["write", 0x38, mask], ["read", 0x38, mask],
            ["read", 0x201, 0x200], ["write", 0x37, 0x200],
            ["barrier-readback", 0x201, 0], ["read", 0x823, 2], ["read", 0x824, 0],
        ],
        "post_ack_step_requested_ns": 1000000,
        "after": {
            "rbbm_status": 0, "irq_level": False, "mask": mask, "cp_status": 2,
            "firmware_pc": result["firmware_pc"],
            "firmware_instruction": result["firmware_instruction"],
            "firmware_steps": result["firmware_steps"], "rptr": result["rptr"],
            "fence_page_sha256": hashlib.sha256(bytes([0xa5]) * 0x1000).hexdigest(),
        },
    }
    require(canonical(result.get("irq_consumer")) == canonical(expected),
            "native IRQ consumer is incomplete or contradicts the retained CP fault")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    args = parser.parse_args()
    summary = {"schema": "tb371fc-public-sqe-driver-boundary-ci-v2", "passed": False,
               "stage": "inputs", "fence_completion_claimed": False,
               "physical_device_result_claimed": False, "expected_cases": ["driver", "rust"],
               "expected_check_counts": {case: len(names) for case, names in CHECKS.items()},
               "expected_irq_consumer_check_counts": {case: len(IRQ_CHECKS) for case in PRODUCERS}}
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
            firmware, fixtures, env = prepare_inputs(work, summary)
            irq_library, irq_inputs = prepare_irq_bridge(work, summary, fixtures, env)
            launcher = guarded_launcher(work, qemu)
            output = work / "native-ring"
            summary["stage"] = "native-ring-boundary"
            try:
                code = run_logged([sys.executable, "-B", str(TEST), "--qemu", str(launcher),
                                   "--sqe", str(firmware), "--out", str(output),
                                   "--irq-bridge", str(irq_library)],
                                  work / "native-ring.log", env, timeout=90, check=False)
                summary["test_exit_code"] = code
            finally:
                summary["qemu_sha256_after"] = sha256(qemu)
                summary["binary_unchanged"] = summary["qemu_sha256_after"] == before
            summary["irq_consumer"]["library_sha256_after"] = sha256(irq_library)
            require(summary["irq_consumer"]["library_sha256_after"] ==
                    summary["irq_consumer"]["library_sha256"] and
                    all(sha256(path) == digest for path, digest in irq_inputs.items()),
                    "IRQ bridge or source input changed during execution")
            require(summary["binary_unchanged"] and sha256(firmware) == FIRMWARE_SHA256,
                    "QEMU or SQE input changed during execution")
            for case, producer in PRODUCERS.items():
                pinned = summary["fixtures"][case]
                require(sha256(producer["fixture"]) == pinned["sha256"] and
                        sha256(producer["generator"]) == pinned["generator_sha256"] and
                        sha256(producer["harness"]) == pinned["harness_sha256"],
                        "producer input changed during execution: " + case)
            require(sha256(TEST) == summary["test_sha256"] and sha256(GUARD) == summary["guard_sha256"],
                    "test or canonical guard changed during execution")
            results = {case: json.loads((output / case / "result.json").read_text()) for case in PRODUCERS}
            summary["failed_checks"] = {
                case: [c.get("name") for c in result.get("checks", []) if isinstance(c, dict) and
                       c.get("name") in CHECKS[case] and c.get("passed") is not True]
                for case, result in results.items() if isinstance(result, dict)}
            summary["failed_irq_consumer_checks"] = {
                case: [c.get("name") for c in
                       (result.get("irq_consumer") or {}).get("checks", [])
                       if isinstance(c, dict) and c.get("name") in IRQ_CHECKS and
                       c.get("passed") is not True]
                for case, result in results.items() if isinstance(result, dict)}
            require(code == 0, "native driver boundary test exited unsuccessfully")
            for case, result in results.items():
                validate_result(result, fixtures, case)
                validate_irq_result(result, fixtures, summary["irq_consumer"])
            summary["cases"] = {
                case: {"passed": True, "check_count": len(CHECKS[case]),
                       "irq_consumer_check_count": len(IRQ_CHECKS),
                       "irq_decoded": result["irq_consumer"]["decoded"],
                       "irq_after": result["irq_consumer"]["after"],
                       "qemu_exit_code": result["qemu_exit_code"],
                       "firmware_pc": result["firmware_pc"], "rptr": result["rptr"],
                       "firmware_steps": result["firmware_steps"],
                       "firmware_instruction": result["firmware_instruction"],
                       # Qualified by the exact word, PC and fault suffix above.
                       # These fields do not supply the unimplemented read value.
                       "execution_boundary": {"kind": "unimplemented-hardware-control",
                                              "operation": "read", "control": "0x03b",
                                              "decoded_opcode": 46, "destination_gpr": 10},
                       "result_sha256": sha256(output / case / "result.json")}
                for case, result in results.items()}
            summary.update(passed=True, stage="complete", case_count=len(results),
                           check_count=sum(len(names) for names in CHECKS.values()),
                           irq_consumer_check_count=len(results) * len(IRQ_CHECKS), binary_unchanged=True)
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
