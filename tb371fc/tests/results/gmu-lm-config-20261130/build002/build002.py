from pathlib import Path
import hashlib, json, shlex, subprocess, time, traceback

root = Path("/work/gmu1130")
repo = root / "repo"
build = Path("/work/native-adreno-cf805-20261129/build")
oldrepo = Path("/work/qemu-native-adreno-cf805-001")
out = root / "build002"
out.mkdir(exist_ok=False)
receipt = {"complete": False, "passed": False, "steps": [],
           "source_base": "3142cebdd40c6b53e89eb9d26d572f73eeb764e1",
           "link_base_receipt": "/work/dbd0-gpu-20261129/verification007/build007.json"}
def digest(p):
    with Path(p).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()
def save():
    (out / "result.json").write_text(json.dumps(receipt, indent=2) + "\n")
def run(name, argv, timeout=120):
    print(name, flush=True)
    start = time.monotonic()
    with (out / (name + ".log")).open("wb") as log:
        result = subprocess.run(argv, cwd=build, stdout=log, stderr=subprocess.STDOUT, timeout=timeout)
    step = {"name": name, "argv": argv, "cwd": str(build),
            "returncode": result.returncode, "seconds": time.monotonic() - start}
    receipt["steps"].append(step)
    save()
    print(name, result.returncode, step["seconds"], flush=True)
    if result.returncode:
        print((out / (name + ".log")).read_text(), flush=True)
        raise RuntimeError(name)
try:
    commands = json.loads((build / "compile_commands.json").read_text())
    receipt["source_sha256"] = {}
    objects = {}
    original = {}
    for name in ["tb371fc-gmu.c", "tb371fc-gmu-harness.c"]:
        entry = next(x for x in commands if x["file"].endswith("/" + name))
        argv = shlex.split(entry["command"])
        rebuilt = []
        i = 0
        while i < len(argv):
            if argv[i] in ["-MF", "-MQ"]:
                i += 2
            elif argv[i] == "-MD":
                i += 1
            else:
                rebuilt.append(argv[i])
                i += 1
        argv = rebuilt
        source = repo / "hw/arm" / name
        obj = out / (name + ".o")
        original[name] = {"path": str(build / entry["output"]),
                          "sha256": digest(build / entry["output"])}
        argv[1:1] = ["-iquote", str(repo / "include"),
                     "-iquote", str(oldrepo / "hw/arm")]
        argv[argv.index("-o") + 1] = str(obj)
        argv[argv.index("-c") + 1] = str(source)
        receipt["source_sha256"][str(source)] = digest(source)
        run("compile-" + name, argv)
        objects[name] = str(obj)
    prior = json.loads(Path(receipt["link_base_receipt"]).read_text())
    argv = next(x["argv"] for x in prior["steps"] if x.get("name") == "qemu-link").copy()
    binary = root / "qemu-system-aarch64-lm002"
    assert not binary.exists()
    argv[argv.index("-o") + 1] = str(binary)
    substitutions = {}
    for i, value in enumerate(argv):
        for name, obj in objects.items():
            if value.endswith("hw_arm_" + name + ".o"):
                substitutions[value] = obj
                argv[i] = obj
    assert len(substitutions) == 2, substitutions
    receipt["link_substitutions"] = substitutions
    receipt["preserved_previous_overrides"] = [x for x in argv if "/work/dbd0-gpu-20261129/verification" in x]
    assert len(receipt["preserved_previous_overrides"]) == 5
    run("qemu-link", argv)
    receipt["original_objects_unchanged"] = all(digest(x["path"]) == x["sha256"] for x in original.values())
    assert receipt["original_objects_unchanged"]
    receipt["binary"] = str(binary)
    receipt["binary_sha256"] = digest(binary)
    run("qemu-version", [str(binary), "--version"], 20)
    receipt["passed"] = True
except Exception as error:
    receipt["error"] = str(error)
    traceback.print_exc()
finally:
    receipt["complete"] = True
    save()
print(json.dumps({k:v for k,v in receipt.items() if k not in ["steps"]}, indent=2), flush=True)
