#!/usr/bin/env python3
"""Build a private GPU increment while preserving all published PR96 objects."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import resource
import shlex
import subprocess
import sys
import time
import traceback


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--prior-receipt", type=Path, default=Path(
        "/work/dbd0-gpu-20261129/verification007/build007.json"))
    parser.add_argument("sources", nargs="+")
    args = parser.parse_args()
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    old = Path("/work/qemu-native-adreno-cf805-001")
    build = Path("/work/native-adreno-cf805-20261129/build")
    repo = args.repo.resolve()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    receipt = {
        "completed": False, "passed": False, "steps": [],
        "source_root": str(repo), "prior_receipt": str(args.prior_receipt),
        "source_sha256": {}, "headers_sha256": {}, "objects": {},
    }

    def save():
        (out / "build.json").write_text(json.dumps(receipt, indent=2) + "\n")

    def run(name, argv, timeout=240):
        print("RUN", name, flush=True)
        started = time.monotonic()
        with (out / (name + ".log")).open("w") as log:
            result = subprocess.run(argv, cwd=build, stdout=log,
                                    stderr=subprocess.STDOUT, timeout=timeout)
        receipt["steps"].append({
            "name": name, "argv": argv, "returncode": result.returncode,
            "seconds": round(time.monotonic() - started, 3),
        })
        save()
        if result.returncode:
            print((out / (name + ".log")).read_text()[-5000:], flush=True)
            raise RuntimeError(f"{name}: exit {result.returncode}")

    try:
        prior = json.loads(args.prior_receipt.read_text())
        assert prior["completed"] and prior["passed"]
        assert digest(prior["binary"]) == prior["binary_sha256"]
        receipt["prior_binary_sha256"] = prior["binary_sha256"]
        link = list(next(s["argv"] for s in prior["steps"]
                         if s["name"] == "qemu-link"))
        old_output = link.index("-o") + 1
        receipt["prior_object_overrides"] = [
            p for p in link if p.startswith("/work/") and p.endswith(".o")]
        commands = json.loads((build / "compile_commands.json").read_text())
        object_paths = [Path(p) if Path(p).is_absolute() else build / p
                        for p in link if p.endswith(".o")]
        before = {str(p): (p.stat().st_mtime_ns, p.stat().st_size)
                  for p in object_paths}
        for rel in dict.fromkeys(args.sources):
            source = repo / rel
            assert source.is_file(), str(source)
            object_suffix = rel.replace("/", "_") + ".o"
            candidates = [c for c in commands
                          if c["file"].endswith("/" + rel)]
            matches = [(c, i) for c in candidates for i, item in enumerate(link)
                       if item == c["output"] or
                       (item.endswith(".o") and Path(item).name == object_suffix)]
            assert len(matches) == 1, (rel, len(matches))
            command, link_index = matches[0]
            tokens = shlex.split(command["command"])
            cleaned = []
            i = 0
            while i < len(tokens):
                if tokens[i] in ("-MF", "-MQ", "-MT"):
                    i += 2
                    continue
                if tokens[i] in ("-MD", "-MMD"):
                    i += 1
                    continue
                cleaned.append(tokens[i])
                i += 1
            target = out / object_suffix
            cleaned[cleaned.index("-o") + 1] = str(target)
            cleaned[cleaned.index("-c") + 1] = str(source)
            cleaned[1:1] = ["-iquote", str(repo / "include"),
                            "-I" + str(repo / "include"),
                            "-iquote", str((old / rel).parent)]
            run("compile-" + rel.replace("/", "_"), cleaned)
            link[link_index] = str(target)
            receipt["source_sha256"][rel] = digest(source)
            receipt["objects"][rel] = {
                "object": str(target), "sha256": digest(target),
                "baseline_target": command["output"],
            }
        for header in sorted((repo / "include").rglob("*.h")):
            receipt["headers_sha256"][str(header.relative_to(repo))] = digest(header)
        binary = out / "qemu-system-aarch64"
        link[old_output] = str(binary)
        run("qemu-link", link, timeout=600)
        after = {str(p): (p.stat().st_mtime_ns, p.stat().st_size)
                 for p in object_paths}
        assert before == after, "baseline link inputs changed during build"
        receipt["source_objects_unchanged"] = True
        receipt["binary"] = str(binary)
        receipt["binary_sha256"] = digest(binary)
        receipt["link_input_count"] = len(object_paths)
        run("qemu-version", [str(binary), "--version"])
        receipt["passed"] = True
    except Exception as exc:
        receipt["error"] = repr(exc)
        traceback.print_exc()
    finally:
        receipt["completed"] = True
        save()
    print(json.dumps({k: v for k, v in receipt.items()
                      if k not in ("steps", "headers_sha256", "objects")}), flush=True)
    return 0 if receipt["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
