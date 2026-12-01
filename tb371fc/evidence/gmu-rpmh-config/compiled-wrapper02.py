#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Bounded owner for GMU configuration and unchanged QFPROM regressions.

Preparation does not execute this entry point. Execution requires a separately
reviewed complete binding whose byte SHA is passed explicitly. Each attempt is
fresh, serial, paused-QTest-only, and preserves partial results on failure.
"""
import argparse
import ctypes
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import time
import traceback

if not __debug__:
    raise SystemExit("Assertions required; do not use -O.")
ROOT = Path("/work/continue-91bf")
SOURCE = "f7c481a7f1a1a0896e56f7b3bd03866422b8ad5a"
TREE = "834f48033c075aadd3c81afbe8a10c8a2ca75f17"
BUILD_PATH = ROOT / "gmu-rpmh-build03/result.json"
ARCHIVE_PATH = ROOT / "artifacts/qemu-system-aarch64-f7c481a7"
SELF_PATH = ROOT / "gmu-rpmh-config-fixture02/execute_compiled.py"
FIXED = {
    "gmu_fixture": (ROOT / "gmu-rpmh-config-fixture02/test_gmu_rpmh_config.py", 38457,
                    "88db8d11864a27840da73fd7fac3bc5490a5a222e93ccda4da525b8f94f7e82e"),
    "gmu_helper": (ROOT / "gmu-rpmh-config-repo/tb371fc/tests/qce_bam_test_transport.py", 16600,
                   "a53f97b52fde52558943fd61f61ffff36c78fafa54815dfc7eb91b44a3555f3c"),
    "word_fixture": (ROOT / "qfprom-word-repo/tb371fc/tests/test_qfprom_gpu_word.py", 29325,
                     "a32386b518a6813638d7c2064209b20bb01817d30eb8d1a5825a49b66d823ce2"),
    "legacy_fixture": (ROOT / "qfprom-word-repo/tb371fc/tests/test_qfprom_gpu.py", 33989,
                       "72398647440424d1d8ea826c44c2ba8d20c0e0e3c773b6fff70e70712ca8a5be"),
    "word_helper": (ROOT / "qfprom-word-repo/tb371fc/tests/qce_bam_test_transport.py", 16600,
                    "a53f97b52fde52558943fd61f61ffff36c78fafa54815dfc7eb91b44a3555f3c"),
    "qemu_img": (Path("/usr/bin/qemu-img"), 2534080,
                 "77a92b0ca43516403064a4d0939f91c38b9ab2447b32e8f66709dcf29432d626"),
    "old_gmu_binary": (ROOT / "artifacts/qemu-system-aarch64-73476350", 70644344,
                       "f2625fdfbca1b3262c800191420610fdfd79712779c46f48d9e1308f60dfa903"),
    "old_word_binary": (ROOT / "artifacts/qemu-system-aarch64-d860f432", 70632760,
                        "1b12c5b0490d68abaee34d2aba4f3ea9adc3f79298bdbf09cebdc9385345d5bb"),
}
LIMITS = {"stage_seconds": 600, "total_seconds": 1800,
          "term_grace_seconds": 5, "kill_grace_seconds": 5,
          "output_bytes": 1 << 30, "log_bytes": 64 << 20,
          "one_log_bytes": 32 << 20, "result_bytes": 4 << 20,
          "file_count": 8192, "start_free_bytes": 2 << 30,
          "minimum_free_bytes": 512 << 20}

def stamp(path):
    st = Path(path).stat()
    assert stat.S_ISREG(st.st_mode)
    return {"dev": st.st_dev, "ino": st.st_ino, "size": st.st_size,
            "mtime_ns": st.st_mtime_ns, "ctime_ns": st.st_ctime_ns,
            "mode": stat.S_IMODE(st.st_mode)}

def canonical(path):
    path = Path(path)
    assert path.is_absolute() and path.resolve(strict=True) == path
    assert not path.is_symlink()
    return path

def identify(path):
    path = canonical(path)
    before = stamp(path)
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    assert stamp(path) == before
    return {"path": str(path), "bytes": before["size"],
            "sha256": h.hexdigest(), "stat": before}

def pinned(path, size, sha256):
    assert type(size) is int and size > 0
    assert type(sha256) is str and re.fullmatch(r"[0-9a-f]{64}", sha256)
    row = identify(path)
    assert row["bytes"] == size and row["sha256"] == sha256, row
    return row

def read_json(path, limit=4 << 20):
    path = canonical(path)
    before = stamp(path)
    assert before["size"] <= limit
    b = path.read_bytes()
    assert stamp(path) == before
    return json.loads(b)

def put_new(path, obj):
    with Path(path).open("x") as f:
        json.dump(obj, f, indent=2, sort_keys=True)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())

def proc_info(pid):
    text = Path(f"/proc/{pid}/stat").read_text()
    fields = text[text.rindex(")") + 2:].split()
    return {"pid": pid, "state": fields[0], "ppid": int(fields[1]),
            "pgid": int(fields[2]), "sid": int(fields[3]),
            "starttime_ticks": int(fields[19])}

def members(pgid):
    result = []
    for child in Path("/proc").iterdir():
        if not child.name.isdigit():
            continue
        try:
            row = proc_info(int(child.name))
        except (FileNotFoundError, ProcessLookupError):
            continue
        if row["pgid"] == pgid:
            result.append(row)
    return sorted(result, key=lambda x: x["pid"])

def become_subreaper():
    libc = ctypes.CDLL(None, use_errno=True)
    old = ctypes.c_int()
    if libc.prctl(37, ctypes.byref(old), 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "PR_GET_CHILD_SUBREAPER")
    if libc.prctl(36, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "PR_SET_CHILD_SUBREAPER")
    current = ctypes.c_int()
    assert libc.prctl(37, ctypes.byref(current), 0, 0, 0) == 0 and current.value == 1
    return {"previous_subreaper": bool(old.value), "subreaper_enabled": True}

def reap_adopted(pgid, leader, record):
    for child in members(pgid):
        if child["pid"] == leader or child["ppid"] != os.getpid():
            continue
        try:
            pid, status = os.waitpid(child["pid"], os.WNOHANG)
        except ChildProcessError:
            continue
        if pid:
            record.append({"pid": pid, "called": "os.waitpid",
                           "exit_code": os.waitstatus_to_exitcode(status),
                           "actually_waited_and_reaped": True,
                           "starttime_ticks": child["starttime_ticks"]})

def waitable(pid):
    # WNOWAIT preserves our leader PID until group ownership checks are over.
    return os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)

def stop_owned(proc, owner, row, limits):
    current = proc_info(proc.pid)
    assert current["pid"] == current["pgid"] == current["sid"] == proc.pid
    assert current["starttime_ticks"] == owner["starttime_ticks"]
    row["forced_cleanup"] = True
    row["signals"] = []
    for sig, grace in ((signal.SIGTERM, limits["term_grace_seconds"]),
                       (signal.SIGKILL, limits["kill_grace_seconds"])):
        # The unreaped owned leader keeps this PID/session identity reserved.
        current = proc_info(proc.pid)
        assert current["starttime_ticks"] == owner["starttime_ticks"]
        assert current["pgid"] == current["sid"] == proc.pid
        group = members(proc.pid)
        live = [item for item in group if item["state"] != "Z"]
        if live:
            os.killpg(proc.pid, sig)
            row["signals"].append({"process_group": proc.pid,
                                   "signal": signal.Signals(sig).name,
                                   "observed_owned_members": group})
        end = time.monotonic() + grace
        while time.monotonic() < end:
            reap_adopted(proc.pid, proc.pid, row["adopted_reaps"])
            if not any(item["state"] != "Z" for item in members(proc.pid)):
                break
            time.sleep(0.05)
        if not any(item["state"] != "Z" for item in members(proc.pid)):
            break
    # Always perform a real wait, including after a checkpoint/write exception.
    row["exit_code"] = proc.wait(timeout=limits["kill_grace_seconds"])
    row["child_reaped"] = True
    row["wait_called"] = "Popen.wait"
    end = time.monotonic() + limits["kill_grace_seconds"]
    while time.monotonic() < end:
        reap_adopted(proc.pid, proc.pid, row["adopted_reaps"])
        if not members(proc.pid):
            break
        time.sleep(0.05)
    row["remaining_owned_group"] = members(proc.pid)
    if row["remaining_owned_group"]:
        raise RuntimeError("Owned process group was not fully recovered")

def output_budget(directory, limits):
    total = logs = count = 0
    for root, dirs, files in os.walk(directory, followlinks=False):
        for name in dirs:
            assert not (Path(root) / name).is_symlink(), "Output directory symlink"
        for name in files:
            path = Path(root) / name
            st = path.lstat()
            assert stat.S_ISREG(st.st_mode), ("Unexpected output object", str(path))
            count += 1
            total += st.st_size
            is_log = (name.endswith((".log", ".jsonl", ".stdout", ".stderr"))
                      or name in ("qemu.stdout", "qemu.stderr"))
            if is_log:
                assert st.st_size <= limits["one_log_bytes"], ("Single log limit", str(path))
                logs += st.st_size
    assert count <= limits["file_count"] and total <= limits["output_bytes"], (count, total)
    assert logs <= limits["log_bytes"], logs
    v = os.statvfs(directory)
    free = v.f_bavail * v.f_frsize
    assert free >= limits["minimum_free_bytes"], free
    return {"files": count, "bytes": total, "log_bytes": logs, "free_bytes": free}

def run_owned(name, argv, directory, env, limits, overall_deadline, emit):
    directory = Path(directory)
    directory.mkdir(mode=0o700)
    row = {"name": name, "argv": argv, "started_utc": datetime.datetime.now(
        datetime.timezone.utc).isoformat(), "child_started": False, "child_reaped": False,
        "forced_cleanup": False, "adopted_reaps": [], "signals_to_preexisting_processes": False}
    stdout = (directory / "fixture.stdout").open("xb")
    stderr = (directory / "fixture.stderr").open("xb")
    proc = None
    owner = None
    failure = None
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=stdout,
                                stderr=stderr, env=env, start_new_session=True)
        # Everything after successful Popen is inside the owned-child try.
        try:
            owner = proc_info(proc.pid)
            assert owner["pgid"] == owner["sid"] == proc.pid
            row.update({"child_started": True, "pid": proc.pid, "owner": owner})
            emit({"started_attempt": row})
            end = min(overall_deadline, time.monotonic() + limits["stage_seconds"])
            next_budget = 0.0
            while True:
                now = time.monotonic()
                if now >= end:
                    raise TimeoutError("Bounded fixture deadline")
                if now >= next_budget:
                    row["output_budget"] = output_budget(directory, limits)
                    next_budget = now + 2
                if waitable(proc.pid) is not None:
                    row["output_budget"] = output_budget(directory, limits)
                    # A successful fixture must have reaped every descendant.
                    left = [p for p in members(proc.pid) if p["pid"] != proc.pid]
                    if left:
                        raise RuntimeError("Fixture exited with owned descendants")
                    row["exit_code"] = proc.wait(timeout=5)
                    row["child_reaped"] = True
                    row["wait_called"] = "Popen.wait"
                    row["remaining_owned_group"] = members(proc.pid)
                    assert row["remaining_owned_group"] == []
                    break
                time.sleep(0.1)
        except BaseException:
            failure = traceback.format_exc()
            row["error"] = failure
            if not row["child_reaped"]:
                if owner is None:
                    owner = proc_info(proc.pid)
                try:
                    stop_owned(proc, owner, row, limits)
                except BaseException:
                    row["cleanup_error"] = traceback.format_exc()
                    if proc.returncode is None:
                        try:
                            proc.wait(timeout=5)
                            row["child_reaped"] = True
                        except BaseException:
                            row["final_wait_error"] = traceback.format_exc()
            raise
        if row["exit_code"] != 0:
            failure = "Fixture returned nonzero"
            row["error"] = failure
            raise RuntimeError(f"{name}: exit {row['exit_code']}")
        return row
    finally:
        stdout.close()
        stderr.close()
        row["finished_utc"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        row["stdio"] = {p.name: identify(p) for p in
                        (directory / "fixture.stdout", directory / "fixture.stderr")}
        put_new(directory / "execution.json", row)

def qualify(binding_path, binding_sha):
    bound = pinned(binding_path, Path(binding_path).stat().st_size, binding_sha)
    binding = read_json(binding_path)
    assert binding["schema"] == "tb371fc-gmu-rpmh-validation-binding-v1"
    assert binding["complete"] is True
    assert binding["source_commit"] == SOURCE and binding["source_tree"] == TREE
    assert binding["build_receipt"]["path"] == str(BUILD_PATH)
    build_id = pinned(BUILD_PATH, binding["build_receipt"]["bytes"],
                      binding["build_receipt"]["sha256"])
    build = read_json(BUILD_PATH)
    assert build["schema"] == "tb371fc-gmu-rpmh-isolated-build-v1"
    for key in ("passed", "source_unchanged", "dependency_sources_and_copies_unchanged",
                "old_binary_unchanged", "archive_independent_inode"):
        assert build[key] is True, key
    assert build["forced_cleanup"] is False
    assert build["source_commit"] == SOURCE
    assert build["source_before"] == build["source_after"]
    assert build["source_before"]["commit"] == SOURCE
    assert build["source_before"]["tree"] == TREE
    assert build["source_before"]["clean"] is True
    assert len(build["source_before"]["production_files"]) == 6
    assert build["recipe"] == build["recipe_after"]
    commands = build["commands"]
    assert commands and all(c["exit_code"] == 0 and c["child_reaped"] is True
                            and c["forced_cleanup"] is False for c in commands)
    assert len([c for c in commands if c["label"] == "build"]) == 1
    assert binding["archive"]["path"] == str(ARCHIVE_PATH)
    archive = pinned(ARCHIVE_PATH, binding["archive"]["bytes"],
                     binding["archive"]["sha256"])
    assert archive == build["archive"]
    assert archive == binding["archive"]
    assert archive["stat"]["mode"] == 0o555 and os.access(ARCHIVE_PATH, os.X_OK)
    assert build["built_binary"]["bytes"] == archive["bytes"]
    assert build["built_binary"]["sha256"] == archive["sha256"]
    assert (build["built_binary"]["stat"]["dev"], build["built_binary"]["stat"]["ino"]) != (
        archive["stat"]["dev"], archive["stat"]["ino"])
    assert build["unqualified_failed_output_reused"] is True
    assert build["previous_failed_attempt"]["path"] == str(ROOT / "gmu-rpmh-build02/result.json")
    inputs = {"binding": bound, "build_receipt": build_id, "binary": archive,
              "wrapper": identify(SELF_PATH)}
    assert inputs["wrapper"]["sha256"] == binding["wrapper_sha256"]
    for name, (path, size, value) in FIXED.items():
        inputs[name] = pinned(path, size, value)
    for name in ("old_gmu_binary", "old_word_binary"):
        assert inputs[name]["stat"]["mode"] & 0o222 == 0
        assert os.access(inputs[name]["path"], os.X_OK)
    return binding, inputs

def verify_processes(rows, count):
    assert len(rows) == count and len({r["fixture"] for r in rows}) == count
    for r in rows:
        assert r["actually_waited_and_reaped"] is True
        assert r["exit_code"] == r["expected_exit_code"] and r["wait_calls"]
        assert all(w["called"] == "Popen.wait" and
                   w["returned_exit_code"] == r["expected_exit_code"] for w in r["wait_calls"])
        assert not r["forced_kill"] and not r["forced_terminate"]
        assert r["signals_to_preexisting_processes"] is False
        assert r["counters"]["cont"] == r["counters"]["ram"] == 0
        assert not r["unexpected_qtest_drain_lines"]
        assert not any(x["action"] == "raise" for x in r["irq_events"])
        if r["quit_sent"]:
            assert r["quit_acknowledged"] is True and r["quit_error"] is None
        else:
            assert r["quit_not_applicable"] == "already-exited"
        for d in r["drains"].values():
            if not d.get("not_opened"):
                assert d["error"] is None and d["terminal"] in ("eof", "reset")
                if r["expected_exit_code"] == 0:
                    assert d["terminal"] == "eof"
        assert all(x["complete_after_actual_wait"] is True for x in r["stdio"].values())

def fixture_identity(row, expected):
    assert row["path"] == expected["path"] and row["bytes"] == expected["bytes"]
    assert row["sha256"] == expected["sha256"]
    s = expected["stat"]
    assert row["stat"] == {"device": s["dev"], "inode": s["ino"],
                           "mtime_ns": s["mtime_ns"], "ctime_ns": s["ctime_ns"]}

def verify_result(name, path, inputs):
    raw_id = identify(path)
    assert raw_id["bytes"] <= LIMITS["result_bytes"]
    r = read_json(path, LIMITS["result_bytes"])
    assert r["passed"] is True
    if name == "gmu-config":
        assert r["schema"] == "tb371fc-gmu-rpmh-config-compiled-v1"
        assert r["check_count"] == r["expected_check_count"] == len(r["checks"]) == 24
        assert r["checks"] == r["expected_checks"] and len(set(r["checks"])) == 24
        assert r["access_rejection_count"] == r["expected_access_rejections"] == 104
        assert len(r["access_rejections"]) == 104
        assert r["legacy_comparison_count"] == len(r["legacy_comparisons"]) == 2
        assert r["genuine_legacy_binary_tested"] is True
        assert r["input_before"] == r["input_after"]
        for key, tag in (("binary", "binary"), ("test", "gmu_fixture"),
                         ("helper", "gmu_helper"), ("qemu_img", "qemu_img"),
                         ("legacy_binary", "old_gmu_binary")):
            fixture_identity(r["input_before"][key], inputs[tag])
        rows, count = r["processes"], 12
    elif name == "word":
        assert r["schema"] == "tb371fc-qfprom-mainline-word-compiled-v1"
        assert r["check_count"] == r["expected_check_count"] == len(r["checks"]) == 35
        assert len(set(r["checks"])) == 35
        assert r["expected_access_rejections"] == len(r["access_rejections"]) == 76
        assert r["legacy_comparison_count"] == len(r["legacy_comparisons"]) == 2
        assert r["genuine_legacy_binary_tested"] is True
        for prefix, tag in (("binary", "binary"), ("test", "word_fixture"),
                            ("legacy_binary", "old_word_binary")):
            assert r[prefix + "_before"] == r[prefix + "_after"]
            fixture_identity(r[prefix + "_before"], inputs[tag])
        assert r["helper_sha256"] == FIXED["word_helper"][2]
        assert r["retained_fixture_sha256"] == FIXED["legacy_fixture"][2]
        rows, count = r["processes"], 34
    else:
        assert name == "legacy39" and r["schema"] == "tb371fc-qfprom-gpu-v1"
        assert r["expected_checks"] == len(r["checks"]) == 39
        assert [x["name"] for x in r["checks"]] == r["expected_check_names"]
        assert all(x["passed"] is True for x in r["checks"])
        assert r["expected_access_rejections"] == len(r["access_rejections"]) == 177
        assert r["process_cleanup_verified"] is r["binary_unchanged"] is r["test_sources_unchanged"] is True
        for key, tag in (("qemu", "binary"), ("test", "legacy_fixture"),
                         ("transport", "word_helper")):
            assert r[key + "_sha256_before"] == r[key + "_sha256_after"] == inputs[tag]["sha256"]
        rows, count = r["process_cleanup"], 39
    assert r["guest_cpu_executed"] is False and r["native_kernel_executed"] is False
    verify_processes(rows, count)
    return {"result": raw_id, "passed": True, "checks": len(r["checks"]),
            "legacy_comparisons": len(r.get("legacy_comparisons", [])),
            "qemu_processes": count, "process_cleanup_verified": True}

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--binding", required=True, type=Path)
    ap.add_argument("--binding-sha256", required=True)
    ap.add_argument("--out", required=True, type=Path)
    args = ap.parse_args()
    assert Path(__file__).resolve() == SELF_PATH
    assert args.out.is_absolute() and args.out.parent == ROOT
    assert re.fullmatch(r"gmu-rpmh-validation-[0-9]{2}", args.out.name)
    assert not args.out.exists() and not args.out.is_symlink()
    binding, inputs = qualify(args.binding, args.binding_sha256)
    v = os.statvfs(ROOT)
    assert v.f_bavail * v.f_frsize >= LIMITS["start_free_bytes"]
    args.out.mkdir(mode=0o700)
    report = {"schema": "tb371fc-gmu-rpmh-validation-execution-v1",
              "passed": False, "source_commit": SOURCE, "source_tree": TREE,
              "started_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
              "input_before": inputs, "limits": LIMITS, "stages": [],
              "subreaper": become_subreaper(), "native_guest_executed": False,
              "automatic_retries": 0}
    journal = (args.out / "execution.jsonl").open("x")
    def emit(event):
        journal.write(json.dumps(event, sort_keys=True) + "\n")
        journal.flush()
        os.fsync(journal.fileno())
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["TB371FC_QTEST_HELPER_DIR"] = str(FIXED["gmu_helper"][0].parent)
    end = time.monotonic() + LIMITS["total_seconds"]
    try:
        for name, tag, extra in (
            ("gmu-config", "gmu_fixture", ["--qemu-img", str(FIXED["qemu_img"][0]),
                                          "--legacy-qemu", str(FIXED["old_gmu_binary"][0])]),
            ("word", "word_fixture", ["--qemu-img", str(FIXED["qemu_img"][0]),
                                     "--legacy-qemu", str(FIXED["old_word_binary"][0])]),
            ("legacy39", "legacy_fixture", [])):
            # The child itself hashes its binary and fixture per attempt.
            assert all(stamp(v["path"]) == v["stat"] for v in inputs.values())
            stage = args.out / name
            argv = [sys.executable, "-B", str(FIXED[tag][0]),
                    "--qemu", str(ARCHIVE_PATH), "--out", str(stage / "raw")] + extra
            print(json.dumps({"starting": name, "argv": argv}), flush=True)
            execution = run_owned(name, argv, stage, env, LIMITS, end, emit)
            result = verify_result(name, stage / "raw/result.json", inputs)
            assert all(stamp(v["path"]) == v["stat"] for v in inputs.values())
            row = {"name": name, "execution": execution, **result}
            report["stages"].append(row)
            emit({"completed_attempt": row})
            print(json.dumps({"completed": name, "checks": result["checks"],
                              "qemu_processes": result["qemu_processes"]}), flush=True)
        after = {k: identify(v["path"]) for k, v in inputs.items()}
        assert after == inputs
        report["input_after"] = after
        report["all_input_identities_unchanged"] = True
        report["qemu_processes"] = sum(x["qemu_processes"] for x in report["stages"])
        assert report["qemu_processes"] == 85
        report["passed"] = True
    except BaseException:
        report["error"] = traceback.format_exc()
        raise
    finally:
        report["finished_utc"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        report["forced_cleanup"] = any(
            read_json(p)["forced_cleanup"] for p in args.out.glob("*/execution.json"))
        journal.close()
        put_new(args.out / "result.json", report)
    print(json.dumps({"passed": True, "qemu_processes": 85,
                      "result": str(args.out / "result.json")}), flush=True)

if __name__ == "__main__":
    main()
