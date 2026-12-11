#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Run the pinned Linux consumer against this job's already-built QEMU.

The Linux repository owns build, guarded launch and device acceptance.
Only a bounded summary is public; raw outputs stay outside artifact roots.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
LINUX_COMMIT = "02af27b2e8875af9e5c8491d542d8d08b1eebbeb"
LINUX_PROFILE = "mm8013-ktz-pdc-llcc-adc5-events-v1"
BUILD_SELECTOR = "--adc5-events"
MODEL_ONLY_SHA = "6f8523d95702bf13307f6a8d01427dda7a7556c2bfaf4eef4c0a9d4e488e81ad"
LINUX_REPOSITORY = "https://github.com/cyjin-yl/TB371FC-6.12.git"
VERSION = "6.12.114"
TAR_SHA = "7a8589912bd7a8adb07fed074283652cf482a35facef8954554654f0154b4af3"
CONSUMER_DIR = "scripts/research/system-kernel/research7-rpmh-clock"
EVIDENCE_DIR = "docs/research/2026-12-09/evidence"
PAYLOADS = {
    "round17-Image.xz": "4d1281dacf3b56cbe27083d65422bf4a42bd13548733e5d6014f7b7bca3a8ede",
    "round17-initramfs.cpio.gz": "5c4bafc9819e858aa0df468dc5aef65c425247f0ba78774e9bd4f5c54d7ca270",
    "round17-modules.tsv": "1f0fc946ea73b01561607a1efdf9adf324f1c28594585797e1ec3c2c092f6c96",
}
SPARSE_PATHS = [
    f"/{CONSUMER_DIR}/mm8013_ktz_consumer.py",
    f"/{CONSUMER_DIR}/mm8013_ktz_consumer_init.c",
    f"/{CONSUMER_DIR}/round17-build-dtb.sh",
    "/scripts/research/build/qualify_dt_profiles.py",
    "/mainline-port/arch/arm64/boot/dts/qcom/sm8250-lenovo-tb371fc*.dts",
    *[f"/{EVIDENCE_DIR}/{name}" for name in PAYLOADS],
]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def integer_tuple(record, fields):
    """Read numeric receipt fields without Python's bool/int equality aliasing."""
    require(all(type(record.get(field)) is int for field in fields),
            "numeric receipt fields must be integers: " + ", ".join(fields))
    return tuple(record[field] for field in fields)


def typed_equal(actual, expected):
    """Compare receipt shapes without Python's bool/int/float equality aliases."""
    if type(actual) is not type(expected):
        return False
    if isinstance(expected, dict):
        return (actual.keys() == expected.keys()
                and all(typed_equal(actual[key], value) for key, value in expected.items()))
    if isinstance(expected, list):
        return (len(actual) == len(expected)
                and all(typed_equal(value, other) for value, other in zip(actual, expected)))
    return actual == expected


def identity(path):
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return {"sha256": digest, "bytes": path.stat().st_size}


def observation(path):
    """Recheck the retained bounded receipt, without trusting a path's metadata."""
    maximum = 64 * 1024 * 1024
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        require(stat.S_ISREG(before.st_mode) and 0 < before.st_size < maximum,
                "retained observation must be a bounded, nonempty regular file")
        raw = stream.read(maximum + 1)
        after = os.fstat(stream.fileno())
    fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
    require(all(getattr(before, k) == getattr(after, k) for k in fields)
            and len(raw) == after.st_size and len(raw) < maximum,
            "retained observation changed while being read")
    return raw, {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw),
                 "line_count": raw.count(b"\n") + int(not raw.endswith(b"\n")),
                 "ends_with_newline": raw.endswith(b"\n"), "max_bytes": maximum}


def consumer_diagnostic(observed, serial_raw=None):
    """Publish bounded failure labels, never raw output or an acceptance result."""
    require(isinstance(observed, dict), "guest run diagnostic must be a JSON object")
    diagnostic = {"qualified": False,
                  "guest_checks_completed_observed": observed.get("guest_checks_completed") is True}
    error = observed.get("error")
    if isinstance(error, str):
        diagnostic["consumer_error"] = " ".join(error.split())[:240]
    for name in ("qemu_exit_code", "checks"):
        value = observed.get(name)
        if type(value) is int and -1024 <= value <= 4096:
            diagnostic[name] = value
    if serial_raw is not None:
        diagnostic["failed_domains"] = []
        diagnostic["last_checks"] = {}
        diagnostic["adc5_errors"] = []
        prefixes = {"TB371FC_MM8013_KTZ_V1": "mm8013_ktz",
                    "TB371FC_PDC_LEGACY_V1": "pdc",
                    "TB371FC_LLCC_REFERENCE_V1": "llcc",
                    "TB371FC_ADC5_EVENTS_V1": "adc5",
                    "TB371FC_ADC5_MULTI_EVENTS_V1": "adc5_multi"}
        for line in serial_raw.decode("utf-8", errors="replace").splitlines():
            prefix, _, tail = line.partition(" ")
            domain = prefixes.get(prefix)
            if domain is None:
                continue
            if tail == "FAIL" and domain not in diagnostic["failed_domains"]:
                diagnostic["failed_domains"].append(domain)
            check = re.fullmatch(r"step=([a-z0-9-]{1,64}) actual=(-?\d{1,19}) expected=(-?\d{1,19})", tail)
            if check:
                step, actual, expected = check.groups()
                diagnostic["last_checks"][domain] = {
                    "step": step, "actual": int(actual), "expected": int(expected)}
            error_row = re.fullmatch(r"record=error step=([a-z0-9-]{1,64}) code=(-?\d{1,19})", tail)
            if domain in ("adc5", "adc5_multi") and error_row and len(diagnostic["adc5_errors"]) < 8:
                step, code = error_row.groups()
                diagnostic["adc5_errors"].append({"domain": domain, "step": step, "code": int(code)})
    return diagnostic


def command(argv, log, *, timeout=180):
    with log.open("x") as stream:
        process = subprocess.Popen([str(x) for x in argv], stdout=stream,
                                   stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                   env=dict(os.environ, GIT_TERMINAL_PROMPT="0"),
                                   start_new_session=True)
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
                # The leader may exit while same-group descendants ignore TERM.
                # Always signal the original group before considering it reaped.
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=5)
            raise
    require(code == 0, f"{log.stem} exited {code}")


def git_head(repo):
    return subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"],
                                   text=True, stderr=subprocess.DEVNULL, timeout=30).strip()


def qemu_contract(record, work):
    """Bind this already-built CI executable without replacing the fixed guard."""
    require(record["model_only_guard"]["sha256"] == MODEL_ONLY_SHA,
            "pinned Linux consumer requires the unchanged canonical guard")
    contract = {
        "schema": "tb371fc-qemu-artifact-contract-v1",
        "repository": "cyjin-yl/qemu-tb371fc",
        "source_commit": record["qemu_source_commit"],
        "source_tree": record["qemu_source_tree"],
        "qemu_sha256": record["qemu_before"]["sha256"],
        "qemu_bytes": record["qemu_before"]["bytes"],
        "board_sha256": record["qemu_board_source"]["sha256"],
        "model_only_sha256": MODEL_ONLY_SHA,
    }
    path = work / "qemu-artifact-contract.json"
    with path.open("x") as stream:
        stream.write(json.dumps(contract, indent=2) + "\n")
    return path, {**identity(path), "contract": contract}


def fetch_linux(work):
    repo = work / "linux-consumer"
    command(["git", "init", "--quiet", repo], work / "git-init.log")
    command(["git", "-C", repo, "config", "core.sparseCheckout", "true"],
            work / "git-sparse.log")
    (repo / ".git/info/sparse-checkout").write_text("\n".join(SPARSE_PATHS) + "\n")
    command(["git", "-C", repo, "remote", "add", "origin", LINUX_REPOSITORY],
            work / "git-origin.log")
    command(["git", "-C", repo, "fetch", "--depth=1", "--filter=blob:none",
             "--no-tags", "origin", LINUX_COMMIT], work / "git-fetch.log")
    command(["git", "-C", repo, "checkout", "--detach", "FETCH_HEAD"],
            work / "git-checkout.log")
    require(git_head(repo) == LINUX_COMMIT, "Linux checkout is not the pinned commit")
    return repo


def upstream_source(clean_linux):
    """Reuse the exact source/tar already qualified by build_smoke_kernel.sh."""
    source = clean_linux / "source" / f"linux-{VERSION}"
    tarball = clean_linux / "downloads" / f"linux-{VERSION}.tar.xz"
    tar_id = identity(tarball)
    require(tar_id["sha256"] == TAR_SHA, "clean-linux tarball version/hash differs")
    require((source / ".tb371fc-source-tar-sha256").read_text().strip() == TAR_SHA,
            "clean-linux extraction receipt differs")
    build = json.loads((clean_linux / "artifacts/build.json").read_text())
    require(build.get("build_completed") is True and build.get("source_version") == VERSION
            and build.get("source_tar_sha256") == TAR_SHA
            and build.get("patches_applied_by_script") == [],
            "completed unpatched 6.12.114 clean-linux prerequisite required")
    fields = dict(re.findall(r"^(VERSION|PATCHLEVEL|SUBLEVEL)\s*=\s*(\d+)\s*$",
                             (source / "Makefile").read_text(), re.MULTILINE))
    require(".".join(fields.get(k, "") for k in ("VERSION", "PATCHLEVEL", "SUBLEVEL")) == VERSION,
            "clean-linux source Makefile version differs")
    return source, tar_id


def build_consumer(repo, source, work):
    payloads = {name: identity(repo / EVIDENCE_DIR / name) for name in PAYLOADS}
    require(all(payloads[name]["sha256"] == expected for name, expected in PAYLOADS.items()),
            "sealed R17 payload or module manifest differs")
    dtc = shutil.which("dtc")
    require(dtc is not None and shutil.which("aarch64-linux-gnu-gcc") is not None,
            "board job compiler/dtc dependencies missing")
    consumer = repo / CONSUMER_DIR / "mm8013_ktz_consumer.py"
    artifacts = work / "inputs"
    # The pinned builder verifies all 15 module bytes, retains every non-init
    # cpio entry and verifies the exact explicit reference DT profile.
    command([sys.executable, "-B", consumer, "build", "--linux-source", source,
             "--dtc", dtc, "--output", artifacts, BUILD_SELECTOR],
            work / "consumer-build.log", timeout=300)
    build = json.loads((artifacts / "build.json").read_text())
    require(build.get("build_completed") is True and build.get("profile") == LINUX_PROFILE
            and build.get("kernel_rebuilt") is False and build.get("modules_rebuilt") is False
            and build.get("inputs", {}).get("modules_preserved") == 15,
            "sealed-kernel/module consumer build contract differs")
    return consumer, artifacts, build, payloads


def accept_run(run, build, before, work, contract):
    required_true = ("guest_checks_completed", "guest_kernel_boot_observed",
                     "guest_pid1_observed", "qemu_binary_unchanged", "qemu_launch_attempted")
    require(all(run.get(k) is True for k in required_true)
            and integer_tuple(run, ("checks", "observations", "metadata_request_checks",
                                    "qemu_exit_code")) == (184, 159, 25, 0)
            and run.get("qemu") == before
            and run.get("artifacts") == build["artifacts"],
            "pinned consumer did not complete 184 checks with this QEMU/input set")
    require(run.get("profile") == build.get("profile") == LINUX_PROFILE,
            "the completed guest is not the selected composite profile")
    require(run.get("qemu_artifact_contract") == contract
            and run.get("qemu_source_commit") == contract["contract"]["source_commit"]
            and run.get("qemu_source_tree") == contract["contract"]["source_tree"],
            "consumer did not use this exact CI artifact contract")
    _, serial_identity = observation(work / "guest/serial.log")
    require(typed_equal(run.get("serial"), serial_identity), "serial receipt differs")
    dt = run["dt_contract"]
    require(integer_tuple(dt, ("hyp_timer_ppi",)) == (12,)
            and dt.get("fsa4480_probe_isolated") is False,
            "FSA-enabled stock-declared PPI12 consumer required")
    for name in ("mm8013_samples_injected", "mm8013_power_supply_bound", "physical_hardware_tested",
                 "gpio54_settle_time_measured", "reset_or_suspend_verified", "panel_optical_output_verified",
                 "host_hardware_forwarding"):
        require(run.get(name) is False, "consumer scope changed: " + name)
    require(dt.get("typec_qualified") is False and dt.get("default_board_profile_qualified") is False,
            "consumer scope must not become full-board/Type-C acceptance")
    require(run.get("pdc_ram_shim_retained") is False and dt.get("pdc_ram_shim_retained") is False,
            "composite consumer must use the PDC device instead of its former RAM shim")
    require(integer_tuple(run, ("pdc_link_checks", "pdc_metadata_checks",
                                "llcc_metadata_observations", "llcc_completion_markers"))
            == (4, 1, 4, 1),
            "PDC/LLCC observations must be separate from the original 184 checks")
    pdc, llcc = run["pdc_mmio"], run["llcc_mmio"]
    require(integer_tuple(pdc, ("pdc_mmio_events", "pdc_initial_disable_pins",
                                "pdc_reference_version")) == (281, 138, 0x20000)
            and pdc.get("pdc_model_initialization_observed") is True
            and pdc.get("spmi_pdc_configuration_observed") is True,
            "PDC mainline initialization/configuration evidence missing")
    configured_sids = llcc.get("configured_sids")
    require(isinstance(configured_sids, list)
            and all(type(sid) is int for sid in configured_sids)
            and configured_sids == [1, 2, 6, 10, 11, 12, 13, 15, 16, 17, 22, 23, 24, 28, 30, 31]
            and integer_tuple(llcc, ("final_programmed_cad", "final_programmed_pcb"))
            == (0, 0x51c39806),
            "LLCC mainline configuration evidence differs")
    activations = llcc.get("activations", [])
    require([integer_tuple(a, ("sid", "final_observed_status")) for a in activations]
            == [(1, 1), (13, 1), (31, 1)]
            and all(type(a.get("status_reads")) is int and a["status_reads"] >= 1
                    for a in activations), "LLCC actual active-status reads missing")
    require(type(llcc.get("llcc_mmio_events")) is int
            and llcc["llcc_mmio_events"] == 84 + sum(a["status_reads"] for a in activations),
            "LLCC complete event accounting differs")
    for name in ("hardware_version_known", "physical_bank_count_measured",
                 "shutdown_state_readback_performed", "cache_data_or_coherency_verified",
                 "edac_irq_or_perf_verified", "wrsc_access_observed"):
        require(llcc.get(name) is False, "LLCC scope changed: " + name)
    require(run.get("llcc_edac_driver_bound") is False
            and integer_tuple(llcc, ("reference_bank_count", "reference_hw_info",
                                     "later_llcc_mmio_events")) == (4, 0, 0),
            "LLCC reference/unknown-state boundary changed")
    adc, event = run["adc5_events"], run["adc5_event_trace"]
    require(integer_tuple(adc, ("checks", "hwirq", "reference_apid"))
            == (10, 0x03100012, 18)
            and type(adc.get("linux_virq")) is int and 0 < adc["linux_virq"] <= 0x7fffffff
            and len(adc.get("metadata", {})) == 10
            and adc.get("driver") == "qcom-spmi-adc5" and adc.get("irq_chip") == "pmic_arb"
            and adc.get("irq_action") == "pm-adc5",
            "ADC5 dynamic IIO/IRQ identity observations differ")
    require(len(adc.get("irq_snapshots", [])) == 23
            and integer_tuple(adc, ("quiet_snapshot_count_each", "quiet_minimum_interval_ns"))
            == (10, 100000000),
            "ADC5 bounded baseline/final quiet observations missing")
    conversions = adc.get("conversions", [])
    delivery = event.get("conversions", [])
    require([integer_tuple(c, ("sequence", "channel", "value", "irq_delta"))
             for c in conversions] == [(0, 0, 0, 1), (1, 1, 1250021, 1)]
            and [integer_tuple(c, ("sequence", "channel", "reference_code",
                                   "processed_integer", "status1_poll_transactions"))
                 for c in delivery] == [(0, 0, 0, 0, 0), (1, 1, 0x4b43, 1250021, 0)],
            "ADC5 requires two distinct reference conversions with one child IRQ each and no STATUS1 poll")
    require(integer_tuple(event, ("reference_apid", "reference_ppid")) == (18, 0x31)
            and event.get("spmi_pdc_gic_reference_delivery_observed") is True
            and event.get("polling_fallback_accepted") is False
            and adc.get("spmi_irq_delivery_requires_same_run_trace") is True,
            "ADC5 SPMI/PDC/GIC delivery evidence missing")
    for record, names in ((adc, ("physical_samples_obtained", "permanent_quiescence_proven")),
                          (event, ("physical_adc_accuracy_or_latency_verified", "permanent_irq_quiescence_proven"))):
        require(all(record.get(k) is False for k in names), "ADC5 reference scope changed")
    trace = run["pdc_trace_artifact"]
    require(all(typed_equal(record.get("trace"), trace)
                for record in (pdc, llcc, event)),
            "component checks did not consume the same full trace identity")
    raw_trace, trace_identity = observation(work / "guest/pdc-mmio.log")
    require(typed_equal(trace, trace_identity),
            "qualified MMIO trace differs from its retained raw artifact")
    require(run.get("observation_artifacts_verified_unchanged") is True
            and typed_equal(run.get("observation_snapshot_identities"),
                            {"serial": serial_identity, "trace": trace_identity})
            and "failure_observation_artifacts" not in run,
            "qualified domains must share the verified immutable observation snapshots")
    lines = raw_trace.decode("utf-8", errors="strict").splitlines()
    shutdown = "qemu_system_shutdown_request reason=6"
    require(trace.get("ends_with_newline") is True
            and [integer_tuple(record, ("guest_shutdown_trace_line",))
                 for record in (pdc, llcc, event)] == [(trace["line_count"],)] * 3
            and [line for line in lines if "qemu_system_shutdown_request" in line] == [shutdown]
            and lines[-1] == shutdown,
            "composite trace must end at the same normal guest shutdown")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--clean-linux", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--summary", type=Path, required=True)
    args = parser.parse_args()
    runtime = Path(os.environ["RUNNER_TEMP"]).resolve()
    work, summary, qemu = args.work.resolve(), args.summary.resolve(), args.qemu.resolve()
    require(work.is_relative_to(runtime) and summary.is_relative_to(runtime)
            and not work.is_relative_to(ROOT) and not summary.is_relative_to(ROOT),
            "outputs must stay in RUNNER_TEMP outside the source repository")
    require(not work.exists() and not summary.exists(), "new work/summary paths required")
    require(not work.is_relative_to(summary.parent)
            and not work.is_relative_to((args.clean_linux / "artifacts").resolve())
            and not summary.is_relative_to(work), "raw work must be outside uploaded artifact roots")
    work.mkdir(mode=0o700, parents=True)
    summary.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    record = {"schema": "tb371fc-linux-reference-consumer-ci-v2", "passed": False,
              "linux_repository": LINUX_REPOSITORY, "linux_commit": LINUX_COMMIT,
              "expected_profile": LINUX_PROFILE,
              "expected_checks": 184, "checks": 0,
              "qemu_launch_attempted": False, "guest_kernel_boot_observed": False,
              "guest_pid1_observed": False, "raw_logs_published": False,
              "kernel_rebuilt": False, "modules_rebuilt": False}
    phase = "qemu-build-identity"
    accepted_snapshots = None
    try:
        record["qemu_source_commit"] = git_head(ROOT)
        record["qemu_source_tree"] = subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD^{tree}"], text=True, timeout=30).strip()
        record["qemu_before"] = identity(qemu)
        expected = (summary.parent / "qemu.sha256").read_text().split()[0]
        require(record["qemu_before"]["sha256"] == expected, "QEMU differs from board build receipt")
        require((summary.parent / "source-commit.txt").read_text().strip() == record["qemu_source_commit"],
                "QEMU source differs from board build receipt")
        record["model_only_guard"] = identity(ROOT / "tb371fc/scripts/model_only.py")
        record["qemu_board_source"] = identity(ROOT / "hw/arm/lenovo-tb371fc.c")
        contract_path, record["qemu_artifact_contract"] = qemu_contract(record, work)
        phase = "reuse-clean-linux-6.12.114"
        source, record["upstream_tar"] = upstream_source(args.clean_linux.resolve())
        phase = "fetch-pinned-linux-consumer"
        repo = fetch_linux(work)
        phase = "build-consumer-inputs"
        consumer, artifacts, build, record["sealed_inputs"] = build_consumer(repo, source, work)
        record["consumer_sources"] = {"script": identity(consumer),
                                      "init": build["inputs"]["init_source"],
                                      "dts": build["inputs"]["dts_source"]}
        record["inputs"] = build["artifacts"]
        record["signed_modules_preserved"] = build["inputs"]["modules_preserved"]
        phase = "run-composite-consumer-checks"
        command([sys.executable, "-B", consumer, "run", "--qemu", qemu,
                 "--qemu-source", ROOT, "--qemu-contract", contract_path,
                 "--qemu-contract-sha256", record["qemu_artifact_contract"]["sha256"],
                 "--artifacts", artifacts,
                 "--output", work / "guest", "--timeout", "600"],
                work / "consumer-run.log", timeout=630)
        run_raw, run_identity = observation(work / "guest/run.json")
        run = json.loads(run_raw)
        accept_run(run, build, record["qemu_before"], work, record["qemu_artifact_contract"])
        require(run["model_only_guard"] == record["model_only_guard"]
                and run["qemu_board_source"] == record["qemu_board_source"],
                "canonical guard or board source changed during consumption")
        accepted_snapshots = {
            "guest/run.json": run_identity,
            "guest/serial.log": run["serial"],
            "guest/pdc-mmio.log": run["pdc_trace_artifact"],
        }
        record.update(passed=True, checks=184,
                      qemu_launch_attempted=True,
                      guest_kernel_boot_observed=True, guest_pid1_observed=True,
                      qemu_exit_code=run["qemu_exit_code"],
                      profile=run["profile"], hyp_timer_ppi=12,
                      mm8013_samples_injected=False,
                      mm8013_power_supply_bound=False, typec_qualified=False,
                      physical_hardware_tested=False, default_board_profile_qualified=False,
                      pdc_ram_shim_retained=False, unrelated_initcall_blacklist_retained=True,
                      removed_initcall_blacklist_entries=["qcom_llcc_driver_init"],
                      observations=159, metadata_request_checks=25,
                      pdc_link_checks=4, pdc_completion_markers=1,
                      pdc_mmio_events=run["pdc_mmio"]["pdc_mmio_events"],
                      llcc_metadata_observations=4, llcc_completion_markers=1,
                      llcc_mmio_events=run["llcc_mmio"]["llcc_mmio_events"],
                      llcc_active_sids=[a["sid"] for a in run["llcc_mmio"]["activations"]],
                      adc5_checks=10, adc5_metadata_observations=10,
                      adc5_reference_conversions=2, adc5_child_irq_deltas=[1, 1],
                      adc5_status1_poll_transactions=0,
                      adc5_baseline_and_final_quiet_snapshots_each=10,
                      adc5_baseline_and_final_quiet_minimum_ns=100000000,
                      adc5_physical_samples_obtained=False, adc5_permanent_quiescence_proven=False,
                      observation_artifacts_verified_unchanged=True)
        phase = "complete"
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        record["error"] = f"{type(exc).__name__}: {exc}"[:240]
    finally:
        receipt_errors = {}
        run_path = work / "guest/run.json"
        try:
            if accepted_snapshots is None and run_path.is_file():
                observed = json.loads(observation(run_path)[0])
                require(isinstance(observed, dict), "guest run diagnostic must be a JSON object")
                for name in ("qemu_launch_attempted", "guest_kernel_boot_observed", "guest_pid1_observed"):
                    record[name] = observed.get(name) is True
                diagnostic = consumer_diagnostic(observed)
                record["consumer_diagnostic"] = diagnostic
                # Preserve the existing finite failure summary keys while
                # excluding arbitrary JSON types and profiles from diagnostics.
                failure = {name: diagnostic[name] for name in ("qemu_exit_code", "checks")
                           if name in diagnostic}
                if "consumer_error" in diagnostic:
                    failure["error"] = diagnostic["consumer_error"]
                if observed.get("profile") == LINUX_PROFILE:
                    failure["profile"] = LINUX_PROFILE
                if failure:
                    record["consumer_failure"] = failure
                serial_path = work / "guest/serial.log"
                if serial_path.is_file():
                    raw, serial_identity = observation(serial_path)
                    record["consumer_diagnostic"] = consumer_diagnostic(observed, raw)
                    record["consumer_diagnostic"]["serial_identity"] = serial_identity
        except (OSError, ValueError) as exc:
            receipt_errors["guest/run.json"] = f"{type(exc).__name__}: {exc}"[:240]
        try:
            if qemu.is_file():
                record["qemu_after"] = identity(qemu)
        except OSError as exc:
            receipt_errors["qemu"] = f"{type(exc).__name__}: {exc}"[:240]
        record["qemu_binary_unchanged"] = (record.get("qemu_before") is not None
                                            and record.get("qemu_after") == record.get("qemu_before"))
        record["passed"] = record["passed"] and record["qemu_binary_unchanged"]
        if record.get("qemu_before") is not None and not record["qemu_binary_unchanged"]:
            record["error"] = "QEMU executable changed after the initial identity check"
            phase = "final-qemu-identity"
        record["phase"] = phase
        record["elapsed_seconds"] = round(time.monotonic() - started, 3)
        # Hash bounded, named raw receipts without publishing their contents.
        record["private_receipt_hashes"] = {}
        for name in (
                "inputs/build.json", "guest/launch.json", "guest/run.json", "guest/serial.log",
                "guest/pdc-mmio.log", "qemu-artifact-contract.json",
                "git-fetch.log", "git-checkout.log", "consumer-build.log", "consumer-run.log"):
            try:
                if accepted_snapshots is not None and name in accepted_snapshots:
                    raw, observed = observation(work / name)
                    require(typed_equal(observed, accepted_snapshots[name]),
                            "retained receipt changed after acceptance")
                    record["private_receipt_hashes"][name] = {
                        "sha256": observed["sha256"], "bytes": observed["bytes"]}
                elif (work / name).is_file():
                    record["private_receipt_hashes"][name] = identity(work / name)
            except (OSError, ValueError) as exc:
                receipt_errors[name] = f"{type(exc).__name__}: {exc}"[:240]
                if accepted_snapshots is not None and name in accepted_snapshots:
                    record["error"] = "Retained receipt changed after acceptance: " + name
                    phase = "final-receipt-identity"
        if receipt_errors:
            record["passed"] = False
            record["private_receipt_errors"] = receipt_errors
        record["phase"] = phase
        summary.write_text(json.dumps(record, indent=2) + "\n")
    print(json.dumps(record, sort_keys=True))
    return 0 if record["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
