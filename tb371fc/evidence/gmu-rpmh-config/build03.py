#!/usr/bin/env python3
"""Build only the frozen GMU RPMh configuration source in a new output tree."""
import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import stat
import subprocess
import time

BASE = Path("/work/continue-91bf")
SOURCE_REPO = BASE / "gmu-rpmh-config-repo"
SOURCE = BASE / "gmu-rpmh-build-source"
OUT = BASE / "build-gmu-rpmh02"
WORK = BASE / "gmu-rpmh-build03"
COMMIT = "f7c481a7f1a1a0896e56f7b3bd03866422b8ad5a"
TREE = "834f48033c075aadd3c81afbe8a10c8a2ca75f17"
PARENT = "261f7c567d5f07c2c2526108533412a8c79007d7"
MANIFEST = BASE / "gmu-rpmh-production02-manifest.json"
MANIFEST_SHA = "c1d0ae1024cf371a72dfb8e1254f5ccb67a7bf1c387da02316b22dd9d5fa0fea"
OLD_BINARY = BASE / "artifacts/qemu-system-aarch64-73476350"
ARCHIVE = BASE / "artifacts/qemu-system-aarch64-f7c481a7"
DEPS = ["berkeley-softfloat-3", "berkeley-testfloat-3", "keycodemapdb"]
FREE_MIN = 5 * 1024**3
MAX_SECONDS = 3600
MAX_STAGE_LOG = 64 * 1024**2
START = time.monotonic()
record = {
    "schema": "tb371fc-gmu-rpmh-isolated-build-v1",
    "source_commit": COMMIT, "source_tree": TREE, "source_parent": PARENT,
    "commands": [], "passed": False, "guest_executed": False,
    "forced_cleanup": False, "limits": {
        "jobs": 2, "seconds": MAX_SECONDS, "min_free_bytes": FREE_MIN,
        "stage_log_bytes": MAX_STAGE_LOG, "own_process_groups_only": True,
    },
}

def utc():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()

def stamp(path):
    st = path.stat(follow_symlinks=False)
    return {"dev": st.st_dev, "ino": st.st_ino, "size": st.st_size,
            "mtime_ns": st.st_mtime_ns, "ctime_ns": st.st_ctime_ns,
            "mode": stat.S_IMODE(st.st_mode)}

def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for b in iter(lambda: f.read(1024 * 1024), b""):
            h.update(b)
    return h.hexdigest()

def ident(path):
    before = stamp(path)
    assert stat.S_ISREG(path.stat(follow_symlinks=False).st_mode), str(path)
    h = digest(path)
    assert before == stamp(path), "file changed while hashing: " + str(path)
    return {"path": str(path), "bytes": before["size"], "sha256": h,
            "stat": before}

def put(path, value):
    with path.open("x") as f:
        json.dump(value, f, indent=2, sort_keys=True)
        f.write("\n")

def progress(label):
    item = {"at": utc(), "stage": label, "elapsed_seconds": time.monotonic()-START}
    print(json.dumps(item), flush=True)
    temp = WORK / "progress-next.json"
    put(temp, item)
    os.replace(temp, WORK / "progress.json")

def guard(log=None):
    if time.monotonic() - START > MAX_SECONDS:
        raise RuntimeError("build wall-clock deadline")
    if shutil.disk_usage(BASE).free < FREE_MIN:
        raise RuntimeError("build free-space floor")
    if log and log.stat().st_size > MAX_STAGE_LOG:
        raise RuntimeError("stage log size bound")

def run(label, argv, cwd=None, capture=False):
    progress(label)
    log = WORK / ("%02d-%s.log" % (len(record["commands"])+1, label))
    row = {"label": label, "argv": argv, "cwd": str(cwd or BASE),
           "started_utc": utc(), "log_path": str(log),
           "child_reaped": False, "forced_cleanup": False}
    record["commands"].append(row)
    proc = None
    begin = time.monotonic()
    try:
        guard()
        with log.open("xb") as stream:
            env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
            proc = subprocess.Popen(argv, cwd=cwd or BASE, env=env,
                                    stdout=stream, stderr=subprocess.STDOUT,
                                    start_new_session=True)
            row["pid"] = proc.pid
            while proc.poll() is None:
                guard(log)
                time.sleep(0.5)
            row["exit_code"] = proc.wait()
            row["child_reaped"] = True
        if row["exit_code"] != 0:
            raise RuntimeError("command failed: " + label)
        if capture:
            return log.read_text()
    finally:
        if proc is not None and proc.poll() is None:
            row["forced_cleanup"] = True
            record["forced_cleanup"] = True
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait(timeout=10)
        if proc is not None:
            row["exit_code"] = proc.wait()
            row["child_reaped"] = True
        row["finished_utc"] = utc()
        row["seconds"] = round(time.monotonic()-begin, 6)
        if log.exists():
            row["log"] = ident(log)

def tree_files(path):
    result = {}
    for directory, subdirs, files in os.walk(path, followlinks=False):
        subdirs.sort()
        files.sort()
        for name in subdirs:
            q = Path(directory)/name
            assert not q.is_symlink(), "dependency directory symlink: " + str(q)
        for name in files:
            q = Path(directory)/name
            assert not q.is_symlink(), "dependency file symlink: " + str(q)
            row = ident(q)
            result[str(q.relative_to(path))] = {
                "bytes": row["bytes"], "sha256": row["sha256"],
                "mode": row["stat"]["mode"],
            }
    return result

def source_snapshot(label):
    head = run(label+"-head", ["git", "-C", str(SOURCE), "rev-parse", "HEAD"],
               capture=True).strip()
    tree = run(label+"-tree", ["git", "-C", str(SOURCE), "rev-parse", "HEAD^{tree}"],
               capture=True).strip()
    dirty = run(label+"-status", ["git", "-C", str(SOURCE), "status", "--porcelain"],
                capture=True)
    assert head == COMMIT and tree == TREE and dirty == "", (head, tree, dirty)
    expected = json.loads(MANIFEST.read_text())["files"]
    actual = {}
    for name, row in expected.items():
        got = ident(SOURCE/name)
        assert (got["bytes"],got["sha256"]) == (row["bytes"],row["sha256"]), name
        actual[name] = got
    return {"commit": head, "tree": tree, "clean": True, "production_files": actual}

record["started_utc"] = utc()
try:
    assert WORK.is_dir() and not (WORK/"result.json").exists()
    assert SOURCE.is_dir() and OUT.is_dir() and not ARCHIVE.exists()
    record["recipe"] = ident(Path(__file__))
    record["production_manifest"] = ident(MANIFEST)
    assert record["production_manifest"]["sha256"] == MANIFEST_SHA
    record["old_binary_stat_before"] = stamp(OLD_BINARY)
    guard()
    previous = BASE/"gmu-rpmh-build02/result.json"
    record["previous_failed_attempt"] = ident(previous)
    assert record["previous_failed_attempt"]["sha256"] == "8d738e9f2107449624caf41ec82bd680ee2c067e2c5df8a8ca46ed5b9fe2a35a"
    prior = json.loads(previous.read_text())
    assert not prior["passed"] and prior["error"] == "RuntimeError: command failed: build"
    record["dependencies"] = prior["dependencies"]
    for dep in record["dependencies"]:
        assert ident(Path(dep["path"])) == dep
        proof = json.loads(Path(dep["path"]).read_text())
        assert tree_files(Path(proof["copy"])) == proof["files"]
        assert tree_files(Path(proof["source"])) == proof["files"]
    assert prior["source_before"]["commit"] == PARENT
    assert prior["source_before"]["tree"] == "cfec91cff4b6a3103fa9252cc858622859b7a443"
    failed = [r for r in prior["commands"] if r["label"] == "build"]
    assert len(failed) == 1 and failed[0]["exit_code"] == 1
    assert failed[0]["child_reaped"] and not failed[0]["forced_cleanup"]
    old_head = run("pre-fix-head", ["git", "-C", str(SOURCE), "rev-parse", "HEAD"],
                   capture=True).strip()
    assert old_head == PARENT
    assert run("pre-fix-status", ["git", "-C", str(SOURCE), "status", "--porcelain"],
               capture=True) == ""
    run("checkout-fixed-source", ["git", "-C", str(SOURCE), "checkout", "--detach", COMMIT])
    record["unqualified_failed_output_reused"] = True
    record["production_delta"] = "GMU errp callbacks use bool: false rejects, true permits; no VMState wire field changes."
    record["source_before"] = source_snapshot("before")
    configure = [
        str(SOURCE/"configure"), "--target-list=aarch64-softmmu",
        "--with-devices-aarch64=tb371fc", "--without-default-devices",
        "--without-default-features", "--enable-system", "--enable-tcg",
        "--enable-fdt", "--enable-gcrypt", "--enable-pixman",
        "--disable-docs", "--disable-tools", "--disable-guest-agent",
    ]
    run("configure", configure, OUT)
    run("python-build-packages", [str(OUT/"pyvenv/bin/python3"), "-B", "-m",
        "pip", "list", "--format=json"], OUT)
    build_argv = ["nice", "-n", "10", "ionice", "-c", "2", "-n", "7",
                  "ninja", "-j2", "qemu-system-aarch64"]
    record["build_argv"] = build_argv
    run("build", build_argv, OUT)
    record["source_after"] = source_snapshot("after")
    record["source_unchanged"] = True
    for dep in record["dependencies"]:
        proof = json.loads(Path(dep["path"]).read_text())
        assert tree_files(Path(proof["copy"])) == proof["files"]
        assert tree_files(Path(proof["source"])) == proof["files"]
    record["dependency_sources_and_copies_unchanged"] = True
    binary = OUT/"qemu-system-aarch64"
    record["built_binary"] = ident(binary)
    progress("archive-binary")
    with binary.open("rb") as src, ARCHIVE.open("xb") as dst:
        shutil.copyfileobj(src, dst, 1024*1024)
    os.chmod(ARCHIVE, 0o555)
    record["archive"] = ident(ARCHIVE)
    assert record["archive"]["sha256"] == record["built_binary"]["sha256"]
    assert record["archive"]["bytes"] == record["built_binary"]["bytes"]
    assert (record["archive"]["stat"]["dev"],record["archive"]["stat"]["ino"]) != (
        record["built_binary"]["stat"]["dev"],record["built_binary"]["stat"]["ino"])
    record["old_binary_stat_after"] = stamp(OLD_BINARY)
    assert record["old_binary_stat_before"] == record["old_binary_stat_after"]
    record["old_binary_unchanged"] = True
    record["recipe_after"] = ident(Path(__file__))
    assert record["recipe_after"] == record["recipe"]
    record["archive_independent_inode"] = True
    record["passed"] = all(x["child_reaped"] and x["exit_code"] == 0 and
                           not x["forced_cleanup"] for x in record["commands"])
except BaseException as exc:
    record["error"] = type(exc).__name__ + ": " + str(exc)
finally:
    record["finished_utc"] = utc()
    record["elapsed_seconds"] = round(time.monotonic()-START,6)
    record["remaining_free_bytes"] = shutil.disk_usage(BASE).free
    put(WORK/"result.json", record)
    print(json.dumps({"terminal": True, "passed": record["passed"],
                      "result": str(WORK/"result.json"),
                      "error": record.get("error")}), flush=True)
raise SystemExit(0 if record["passed"] else 1)
