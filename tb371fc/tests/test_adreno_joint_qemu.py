#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Physical joint GLSL outputs through the full QEMU native SQE/raster path."""
import argparse
import contextlib
import hashlib
import json
from pathlib import Path
import time
from make_adreno_joint_fixtures import generate
from test_adreno_a650_raster import run_case

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu",type=Path,required=True)
    parser.add_argument("--sqe",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--template",type=Path,default=Path(__file__).parent/"fixtures/adreno-a650-triangle.json")
    args = parser.parse_args()
    args.out.mkdir(parents=True,exist_ok=False)
    entries = generate(args.out/"fixtures",args.template)
    checks = []
    for item in entries:
        fixture = json.loads((args.out/"fixtures"/item["path"]).read_text())
        at = time.monotonic()
        with (args.out/(item["id"]+".log")).open("w") as log, contextlib.redirect_stdout(log):
            ok = run_case(args.qemu,args.sqe,fixture,args.out/item["id"],False)
        checks.append({"id":item["id"],"passed":ok,"seconds":time.monotonic()-at})
        print(json.dumps(checks[-1]),flush=True)
        if not ok: break
    if all(c["passed"] for c in checks):
        for name in ("identity-separate","perspective_w-merged"):
            fixture = json.loads((args.out/"fixtures"/(name+".json")).read_text())
            with (args.out/(name+"-readonly.log")).open("w") as log, contextlib.redirect_stdout(log):
                ok = run_case(args.qemu,args.sqe,fixture,args.out/(name+"-readonly"),True)
            checks.append({"id":name+"-readonly","passed":ok})
            print(json.dumps(checks[-1]),flush=True)
    report = {"passed":len(checks)==14 and all(c["passed"] for c in checks),
              "qemu_sha256":hashlib.sha256(args.qemu.read_bytes()).hexdigest(),
              "checks":checks,"programming":"host QTest MMIO and guest RAM; CPU used only for SCM context-bank binding",
              "firmware":"original SQE LOAD_STATE6 and DRAW handlers, diagnostic bootstrap",
              "coverage":"MRT0 RGBA8 DMA; not full Android, secure startup or other MRT DMA"}
    (args.out/"result.json").write_text(json.dumps(report,indent=2)+"\n")
    print(json.dumps(report),flush=True)
    return 0 if report["passed"] else 1
if __name__ == "__main__":
    raise SystemExit(main())
