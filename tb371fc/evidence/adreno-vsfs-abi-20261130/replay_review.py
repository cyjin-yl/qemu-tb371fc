#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Replay one of the recorded reviews against an explicit repository checkout."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess

ap = argparse.ArgumentParser(description=__doc__)
ap.add_argument("--repo", required=True, type=Path)
ap.add_argument("--out", required=True, type=Path)
ap.add_argument("--mode", choices=("boundaries", "baseline-footprint"), default="boundaries")
ap.add_argument("--vs", type=Path)
args = ap.parse_args()
repo = args.repo.resolve(strict=True)
out = args.out.resolve()
out.mkdir(parents=True, exist_ok=False)
here = Path(__file__).resolve().parent
if args.mode == "boundaries":
    source = (here / "root-review/test_root_clip_constants.c").read_text()
    old = '"/work/gpu-vsfs-review-1130/schedule-fix/tb371fc/tests/test_adreno_raster.c"'
    if source.count(old) != 1:
        raise ValueError("unexpected recorded helper include")
    source = source.replace(old, json.dumps(str(repo / "tb371fc/tests/test_adreno_raster.c")))
    vs = args.vs or repo / "tb371fc/evidence/adreno-ir3-vsfs-20261130/captured-program/vs-code.bin"
    old = '"/work/gpu-vsfs-review-1130/captured-mrt-program/vs-code.bin"'
    if source.count(old) != 1:
        raise ValueError("unexpected recorded VS path")
    source = source.replace(old, json.dumps(str(vs.resolve(strict=True))))
else:
    source = (here / "footprint/test_baseline_footprint.c").read_text()
    old = '"base/tb371fc/tests/test_adreno_raster.c"'
    if source.count(old) != 1:
        raise ValueError("unexpected recorded baseline helper include")
    source = source.replace(old, json.dumps(str(repo / "tb371fc/tests/test_adreno_raster.c")))
test = out / "review.c"
test.write_text(source)
binary = out / "review"
inputs = [test, repo / "hw/display/qcom-adreno-raster.c", repo / "hw/display/qcom-adreno-ir3.c"]
command = ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-I" + str(repo / "include"),
           *map(str, inputs), "-lm", "-o", str(binary)]
build = subprocess.run(command, capture_output=True, text=True)
(out / "build.log").write_text(build.stdout + build.stderr)
receipt = {"argv": command, "build_exit": build.returncode,
           "mode": args.mode, "repo": str(repo),
           "sources": {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in inputs}}
if build.returncode == 0:
    run = subprocess.run([str(binary)], capture_output=True, text=True)
    (out / "result.json").write_text(run.stdout)
    (out / "run.stderr").write_text(run.stderr)
    receipt["run_exit"] = run.returncode
    print(run.stdout, end="")
(out / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
raise SystemExit(receipt.get("run_exit", build.returncode))
