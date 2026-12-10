#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Run the pinned Linux consumer against this job's already-built QEMU.

The Linux repository owns build, guarded launch and all 184 ordered checks.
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
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
LINUX_COMMIT = "abfb3ddd759cde1c37d2c2c19eec8a8909178dc3"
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


def identity(path):
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return {"sha256": digest, "bytes": path.stat().st_size}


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
    # cpio entry and checks the four allowed FSA-enabled DT property changes.
    command([sys.executable, "-B", consumer, "build", "--linux-source", source,
             "--dtc", dtc, "--output", artifacts], work / "consumer-build.log", timeout=300)
    build = json.loads((artifacts / "build.json").read_text())
    require(build.get("build_completed") is True and build.get("profile") == "mm8013-ktz-v1"
            and build.get("kernel_rebuilt") is False and build.get("modules_rebuilt") is False
            and build.get("inputs", {}).get("modules_preserved") == 15,
            "sealed-kernel/module consumer build contract differs")
    return consumer, artifacts, build, payloads


def accept_run(run, build, before, work):
    required_true = ("guest_checks_completed", "guest_kernel_boot_observed",
                     "guest_pid1_observed", "qemu_binary_unchanged")
    require(all(run.get(k) is True for k in required_true) and run.get("checks") == 184
            and run.get("qemu_exit_code") == 0 and run.get("qemu") == before
            and run.get("artifacts") == build["artifacts"],
            "pinned consumer did not complete 184 checks with this QEMU/input set")
    require(run.get("serial") == identity(work / "guest/serial.log"), "serial receipt differs")
    dt = run["dt_contract"]
    require(dt.get("hyp_timer_ppi") == 12 and dt.get("fsa4480_probe_isolated") is False,
            "FSA-enabled stock-declared PPI12 consumer required")
    for name in ("mm8013_samples_injected", "mm8013_power_supply_bound", "physical_hardware_tested",
                 "gpio54_settle_time_measured", "reset_or_suspend_verified", "panel_optical_output_verified",
                 "host_hardware_forwarding"):
        require(run.get(name) is False, "consumer scope changed: " + name)
    require(dt.get("typec_qualified") is False and dt.get("default_board_profile_qualified") is False,
            "consumer scope must not become full-board/Type-C acceptance")
    require(run.get("pdc_ram_shim_retained") is True and dt.get("pdc_ram_shim_retained") is True,
            "retained PDC shim must remain explicit")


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
    record = {"schema": "tb371fc-linux-mm8013-ktz-ci-v1", "passed": False,
              "linux_repository": LINUX_REPOSITORY, "linux_commit": LINUX_COMMIT,
              "expected_checks": 184, "checks": 0,
              "qemu_launch_attempted": False, "guest_kernel_boot_observed": False,
              "guest_pid1_observed": False, "raw_logs_published": False,
              "kernel_rebuilt": False, "modules_rebuilt": False}
    phase = "qemu-build-identity"
    try:
        record["qemu_source_commit"] = git_head(ROOT)
        record["qemu_before"] = identity(qemu)
        expected = (summary.parent / "qemu.sha256").read_text().split()[0]
        require(record["qemu_before"]["sha256"] == expected, "QEMU differs from board build receipt")
        require((summary.parent / "source-commit.txt").read_text().strip() == record["qemu_source_commit"],
                "QEMU source differs from board build receipt")
        record["model_only_guard"] = identity(ROOT / "tb371fc/scripts/model_only.py")
        record["qemu_board_source"] = identity(ROOT / "hw/arm/lenovo-tb371fc.c")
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
        phase = "run-184-consumer-checks"
        command([sys.executable, "-B", consumer, "run", "--qemu", qemu,
                 "--qemu-source", ROOT, "--artifacts", artifacts,
                 "--output", work / "guest", "--timeout", "600"],
                work / "consumer-run.log", timeout=630)
        run = json.loads((work / "guest/run.json").read_text())
        accept_run(run, build, record["qemu_before"], work)
        require(run["model_only_guard"] == record["model_only_guard"]
                and run["qemu_board_source"] == record["qemu_board_source"],
                "canonical guard or board source changed during consumption")
        record.update(passed=True, checks=184,
                      qemu_exit_code=run["qemu_exit_code"],
                      profile=run["profile"], hyp_timer_ppi=12,
                      mm8013_samples_injected=False,
                      mm8013_power_supply_bound=False, typec_qualified=False,
                      physical_hardware_tested=False, default_board_profile_qualified=False,
                      pdc_ram_shim_retained=True, inherited_initcall_blacklist_retained=True)
        phase = "complete"
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        record["error"] = f"{type(exc).__name__}: {exc}"[:240]
    finally:
        run_path = work / "guest/run.json"
        if run_path.is_file():
            try:
                observed = json.loads(run_path.read_text())
                for name in ("qemu_launch_attempted", "guest_kernel_boot_observed", "guest_pid1_observed"):
                    record[name] = observed.get(name) is True
            except (OSError, ValueError):
                record["passed"] = False
        if qemu.is_file():
            record["qemu_after"] = identity(qemu)
        record["qemu_binary_unchanged"] = (record.get("qemu_before") is not None
                                            and record.get("qemu_after") == record.get("qemu_before"))
        record["passed"] = record["passed"] and record["qemu_binary_unchanged"]
        if record.get("qemu_before") is not None and not record["qemu_binary_unchanged"]:
            record["error"] = "QEMU executable changed after the initial identity check"
            phase = "final-qemu-identity"
        record["phase"] = phase
        record["elapsed_seconds"] = round(time.monotonic() - started, 3)
        # Hash bounded, named raw receipts without publishing their contents.
        record["private_receipt_hashes"] = {
            name: identity(work / name) for name in (
                "inputs/build.json", "guest/launch.json", "guest/run.json", "guest/serial.log",
                "git-fetch.log", "git-checkout.log", "consumer-build.log", "consumer-run.log")
            if (work / name).is_file()
        }
        summary.write_text(json.dumps(record, indent=2) + "\n")
    print(json.dumps(record, sort_keys=True))
    return 0 if record["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
