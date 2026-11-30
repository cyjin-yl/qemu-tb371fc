#!/usr/bin/env python3
"""Bounded Linux-only PR47-native03-argv observation; no model writes or boot shortcuts."""
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import time
from collections import deque

BASE = Path(__file__).resolve().parent
OUT = BASE / "runtime"
RESULT = BASE / "result.json"
PUBLIC_COMMIT = "5a45398b8871a52ef03ff6e43a1fbdfb98163d30"
FATAL = re.compile(r"Kernel panic|Oops:|(?:synchronous )?external abort|Unable to handle kernel", re.I)
MILESTONES = {
    "linux_banner": r"\bLinux version ",
    "early_suppliers_complete": r"(?i)(?:early|supplier|phase).*COMPLETE",
    "systemd_seen": r"\bsystemd\[1\]",
    "multi_user_target": r"(?i)Reached target .*Multi-User",
    "login_prompt": r"\blogin:\s*$",
    "dsi_driver_seen": r"(?i)\bmsm_dsi\b|\bmsm_dsi_host_init\b|\bdsi[01]\b",
}
stopping = False


def interrupted(signum, frame):
    global stopping
    stopping = True


def save(path, value):
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, indent=2) + "\n")
    temporary.replace(path)


def identity(path):
    st = Path(path).stat()
    return dict(bytes=st.st_size, mtime_ns=st.st_mtime_ns,
                ctime_ns=st.st_ctime_ns, device=st.st_dev, inode=st.st_ino)


def digest(path):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def same_file_identity(actual, expected):
    # Bind mounts can change st_dev across namespaces. CT-side checks include it.
    return all(actual[k] == expected[k] for k in ("bytes", "mtime_ns", "ctime_ns", "inode"))


def tail(path, limit=65536):
    if not path.exists():
        return ""
    with path.open("rb") as stream:
        stream.seek(max(0, path.stat().st_size - limit))
        return stream.read(limit).decode("utf-8", "replace")


class QMP:
    ALLOWED = {"qmp_capabilities", "query-status", "query-cpus-fast",
               "query-block", "qom-get", "cont", "stop", "quit",
               "human-monitor-command"}

    def __init__(self, path, child, transcript):
        self.sock = socket.socket(socket.AF_UNIX)
        self.buffer, self.seq, self.log = b"", 0, transcript
        deadline = time.monotonic() + 10
        try:
            while True:
                remaining = deadline - time.monotonic()
                if child.poll() is not None or remaining <= 0:
                    raise RuntimeError("Owned QEMU exited or QMP was unavailable")
                self.sock.settimeout(remaining)
                try:
                    self.sock.connect(path)
                    break
                except (FileNotFoundError, ConnectionRefusedError):
                    time.sleep(.1)
            assert "QMP" in self.receive(deadline)
            self.call("qmp_capabilities")
        except BaseException:
            self.sock.close()
            raise

    def record(self, kind, value):
        self.log.write(json.dumps(dict(monotonic=time.monotonic(), **{kind: value})) + "\n")
        self.log.flush()

    def receive(self, deadline):
        while b"\n" not in self.buffer:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("QMP receive deadline")
            self.sock.settimeout(remaining)
            chunk = self.sock.recv(65536)
            if not chunk:
                raise EOFError("QMP EOF")
            self.buffer += chunk
            if len(self.buffer) > 4 * 1024 * 1024:
                raise RuntimeError("QMP response exceeds observation bound")
        raw, self.buffer = self.buffer.split(b"\n", 1)
        value = json.loads(raw)
        self.record("receive", value)
        return value

    def call(self, name, arguments=None, timeout=5, deadline=None):
        assert name in self.ALLOWED, name
        if name == "human-monitor-command":
            # No general HMP access: exactly this read-only public-Linux AP view.
            assert isinstance(arguments, dict) and set(arguments) == {"command-line", "cpu-index"}
            assert arguments["command-line"] == "info registers"
            assert type(arguments["cpu-index"]) is int and 0 <= arguments["cpu-index"] < 8
            assert deadline is not None, "AP register reads require one shared deadline"
        if deadline is None:
            deadline = time.monotonic() + timeout
        self.seq += 1
        message = dict(execute=name, id=self.seq)
        if arguments is not None:
            message["arguments"] = arguments
        self.record("send", message)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(name)
        self.sock.settimeout(remaining)
        self.sock.sendall((json.dumps(message) + "\n").encode())
        while time.monotonic() < deadline:
            reply = self.receive(deadline)
            if reply.get("id") == self.seq:
                if "error" in reply:
                    raise RuntimeError(json.dumps(reply["error"]))
                return reply.get("return")
        raise TimeoutError(name)


def observe_qom(qmp, plan):
    result = {"started_monotonic": time.monotonic(), "atomic": False,
              "qom": {}, "errors": []}
    deadline = time.monotonic() + 10
    for path, properties in plan["qom_observation_fields"].items():
        result["qom"][path] = {}
        for prop in properties:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                result["errors"].append("QOM observation time bound")
                result["finished_monotonic"] = time.monotonic()
                return result
            try:
                result["qom"][path][prop] = qmp.call(
                    "qom-get", {"path": path, "property": prop}, timeout=min(2, remaining))
            except Exception as error:
                result["errors"].append({"path": path, "property": prop,
                                          "error": f"{type(error).__name__}: {error}"})
    result["finished_monotonic"] = time.monotonic()
    return result


def observe_ap_registers(qmp, inventory):
    """One paused public-Linux AP0..7 snapshot; no RAM, stack, or remote CPU read."""
    started = time.monotonic()
    deadline = started + 15
    result = {"requested": True, "started_monotonic": started,
              "deadline_monotonic": deadline, "budget_seconds": 15,
              "scope": "Paused public Linux AP CPU0..7 registers only",
              "command": "info registers", "cpu_indices": list(range(8)),
              "remote_cpu_included": False, "memory_or_stack_read": False,
              "records": [], "errors": []}
    try:
        rows = {row["cpu-index"]: row for row in inventory}
        for index in range(8):
            row = rows.get(index)
            expected_type = "cortex-a55-arm-cpu" if index < 4 else "cortex-a77-arm-cpu"
            if (not row or row.get("target") != "aarch64" or
                row.get("qom-path") != f"/machine/cpu{index}" or row.get("qom-type") != expected_type):
                raise ValueError(f"CPU{index} is not identified as a Linux AArch64 AP")
        for index in range(8):
            if time.monotonic() >= deadline:
                result["errors"].append({"cpu_index": index, "error": "Shared 15-second deadline expired"})
                break
            try:
                text = qmp.call("human-monitor-command",
                    {"command-line": "info registers", "cpu-index": index}, deadline=deadline)
                if not isinstance(text, str):
                    raise ValueError("HMP register output is not text")
                record = {"cpu_index": index, "qom_path": rows[index].get("qom-path"),
                          "register_text": text, "registers": {}}
                result["records"].append(record)
                for label, printed in (("PC", "PC"), ("SP", "SP"),
                                       ("LR", "X30"), ("PSTATE", "PSTATE")):
                    match = re.search(r"\b" + printed + r"\s*=\s*(?:0x)?([0-9a-fA-F]+)\b", text)
                    if match:
                        record["registers"][label] = "0x" + match.group(1).lower()
                    else:
                        result["errors"].append({"cpu_index": index, "error": f"Missing {printed} in HMP output"})
                if len(record["registers"]) != 4:
                    break
                if "PSTATE" in record["registers"]:
                    level = (int(record["registers"]["PSTATE"], 16) >> 2) & 3
                    record["exception_level"] = level
                    if level not in (0, 1):
                        result["errors"].append({"cpu_index": index,
                            "error": f"Unexpected EL{level} for the public Linux EL0/EL1 observation; no further reads"})
                        break
            except Exception as error:
                result["errors"].append({"cpu_index": index, "error": f"{type(error).__name__}: {error}"})
                # An unavailable HMP interface is a diagnostic limitation. Do
                # not retry via another command, CPU, memory path, or protocol.
                break
    except Exception as error:
        result["errors"].append({"error": f"{type(error).__name__}: {error}"})
    result["finished_monotonic"] = time.monotonic()
    result["recorded_cpu_count"] = len(result["records"])
    return result


def main():
    if not __debug__:
        raise RuntimeError('Python assertions must be enabled')
    plan = json.loads((BASE / "sealed-plan.json").read_text())
    assert plan["public_evidence_commit"] == PUBLIC_COMMIT
    assert plan["observation_seconds"] == 240
    assert plan["log_limit_bytes"] == 64 * 1024 * 1024
    assert plan["production"]["source_commit"] and plan["production"]["sha256"]
    assert not RESULT.exists() and not OUT.exists(), "Use a new independent output directory"
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, interrupted)
    OUT.mkdir()
    report = {
        "schema": "tb371fc-native08-pr47-linux-observation-v1",
        "started_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "public_evidence_commit": PUBLIC_COMMIT,
        "production": plan["production"], "argv": plan["argv"],
        "input_preflight": plan["input_preflight"],
        "rootfs_hash_is_historical": True, "guest_inputs_parsed": False,
        "input_hash_provenance": plan["input_hash_provenance"],
        "root_payload_rehashed_by_this_run": False,
        "cont_requested": 0, "cont_acknowledged": 0,
        "stop_reason": None, "milestones": {}, "errors": [],
        "diagnostic": {"requested": False, "errors": []},
        "forced_cleanup": False, "terminate_sent": False, "kill_sent": False,
        "host_mmio_writes": False, "host_irq_injection": False, "qom_set": False,
        "display_frame_verified": False, "guest_boot_success_inferred_from_exit": False,
        "strict_80_module_verifier": {"requested": False, "evaluated": False,
            "passed": False, "reason": "Exact PR47 argv uses its separately paired 84-built/24-initramfs-module media; no 80-module verifier is requested."},
    }
    child = qmp = transcript = None
    handles, serial_tail = [], deque(maxlen=80)
    begin, run_begin, run_end = time.monotonic(), None, None
    serial_position, partial, last_progress = 0, "", 0.0

    def record_serial_line(raw):
        line = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", raw).strip()
        if not line or run_begin is None:
            return
        serial_tail.append(line)
        for name, pattern in MILESTONES.items():
            if name not in report["milestones"] and re.search(pattern, line):
                milestone = {"line": line, "wall_since_cont": time.monotonic() - run_begin}
                report["milestones"][name] = milestone
                print(json.dumps({"event": "milestone", "name": name, **milestone}), flush=True)
        if FATAL.search(line) and "first_kernel_failure" not in report:
            report["first_kernel_failure"] = line

    def observe_serial(drain=False):
        nonlocal serial_position, partial
        path = OUT / "serial.log"
        if not path.exists():
            return
        with path.open("rb") as stream:
            stream.seek(serial_position)
            while True:
                remaining = plan["log_limit_bytes"] - serial_position
                if remaining <= 0:
                    break
                chunk = stream.read(min(1024 * 1024, remaining))
                if not chunk:
                    break
                serial_position = stream.tell()
                text = partial + chunk.decode("utf-8", "replace")
                lines = text.splitlines(keepends=True)
                partial = ""
                if lines and not lines[-1].endswith(("\n", "\r")):
                    partial = lines.pop()[-8192:]
                for line in lines:
                    record_serial_line(line)
                # A serial login prompt commonly has no final newline.
                if partial and (re.search(MILESTONES["login_prompt"], partial) or FATAL.search(partial)):
                    record_serial_line(partial)
                if not drain:
                    break

    try:
        report["cgroup"] = {n: Path("/sys/fs/cgroup", n).read_text().strip()
                           for n in ("memory.max", "memory.swap.max", "cpu.max", "pids.max")}
        assert report["cgroup"]["memory.max"] == str(10 * 1024 ** 3)
        assert report["cgroup"]["memory.swap.max"] == "0"
        quota, period = map(int, report["cgroup"]["cpu.max"].split())
        assert quota == 2 * period and report["cgroup"]["pids.max"] == "128"
        mounts = {line.split()[4]: line.split()[5].split(",")
                  for line in Path("/proc/self/mountinfo").read_text().splitlines()}
        assert "ro" in mounts["/"]
        assert "ro" in mounts[plan["binary_runtime_path"]]
        assert "ro" in mounts["/usr/lib/x86_64-linux-gnu/libpixman-1.so.0"] and "rw" in mounts["/out"]
        report["input_readonly_mounts"] = {}
        for name, item in plan["inputs"].items():
            path = item["runtime_path"]
            assert "ro" in mounts[path], path
            expected = plan["input_preflight"]["inputs"][name]["stat"]
            actual = identity(path)
            assert same_file_identity(actual, expected), (name, actual, expected)
            with open(path, "rb") as fd:
                assert fcntl.fcntl(fd.fileno(), fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDONLY
            if name != "rootfs":
                assert digest(path) == item["sha256"], name
            report["input_readonly_mounts"][name] = True
        binary_before = identity(plan["binary_runtime_path"])
        assert digest(plan["binary_runtime_path"]) == plan["production"]["sha256"]
        assert not Path(plan["binary_runtime_path"]).stat().st_mode & 0o222
        Path(plan["tmpdir"]).mkdir(exist_ok=False)
        os.environ["TMPDIR"] = plan["tmpdir"]
        for name in ("qemu.stdout", "qemu.stderr"):
            handles.append((OUT / name).open("xb"))
        transcript = (OUT / "qmp.jsonl").open("x")
        if stopping:
            raise RuntimeError('Interrupted before guest start')
        child = subprocess.Popen(plan["argv"], stdin=subprocess.DEVNULL,
                                 stdout=handles[0], stderr=handles[1])
        report["owned_pid"] = child.pid
        ionice = subprocess.run(["ionice", "-p", str(child.pid)], capture_output=True,
                                text=True, timeout=5)
        report["qemu_scheduling"] = {"pid": child.pid, "nice": os.getpriority(os.PRIO_PROCESS, child.pid),
            "ionice_returncode": ionice.returncode, "ionice": ionice.stdout.strip(),
            "ionice_stderr": ionice.stderr}
        assert report["qemu_scheduling"]["nice"] == 10
        assert ionice.returncode == 0 and "best-effort: prio 7" == ionice.stdout.strip()
        qmp = QMP(plan["qmp_socket"], child, transcript)
        report["cpu_inventory"] = qmp.call("query-cpus-fast")
        report["block_devices"] = qmp.call("query-block")
        report["initial_qom"] = observe_qom(qmp, plan)
        report["cont_requested"] = 1
        run_begin = time.monotonic()
        qmp.call("cont")
        report["cont_acknowledged"] = 1
        while True:
            observe_serial()
            log_bytes = sum((OUT / n).stat().st_size for n in
                            ("serial.log", "mmio.log", "qemu.stdout", "qemu.stderr") if (OUT / n).exists())
            now = time.monotonic()
            if "first_kernel_failure" in report:
                report["stop_reason"] = "kernel-failure"
            elif child.poll() is not None:
                report["stop_reason"] = "owned-child-exit"
            elif stopping:
                report["stop_reason"] = "controller-interruption"
            elif log_bytes >= plan["log_limit_bytes"]:
                report["stop_reason"] = "log-size-bound"
            elif now - run_begin >= plan["observation_seconds"]:
                report["stop_reason"] = "observation-deadline"
            if now - last_progress >= 15:
                print(json.dumps({"event": "progress", "wall_since_cont": now - run_begin,
                    "milestones": sorted(report["milestones"]), "log_bytes": log_bytes,
                    "stop_reason": report["stop_reason"]}), flush=True)
                last_progress = now
            if report["stop_reason"]:
                report["log_bytes_at_stop"] = log_bytes
                break
            time.sleep(plan["poll_seconds"])
        report["stop_requested_wall_since_cont"] = time.monotonic() - run_begin
        if child.poll() is None:
            qmp.call("stop")
            run_end = time.monotonic()
            report["stopped_status"] = qmp.call("query-status")
            assert report["stopped_status"]["status"] == "paused"
            report["final_qom"] = observe_qom(qmp, plan)
            observe_serial(drain=True)
            if (report["stop_reason"] == "observation-deadline" and
                not any(name in report["milestones"] for name in ("multi_user_target", "login_prompt"))):
                report["diagnostic"] = observe_ap_registers(qmp, report["cpu_inventory"])
        else:
            run_end = time.monotonic()
    except BaseException as error:
        report["controller_error"] = f"{type(error).__name__}: {error}"
        report["stop_reason"] = report["stop_reason"] or "controller-error"
    finally:
        if child is not None and child.poll() is None:
            if qmp is not None:
                try:
                    qmp.call("quit")
                    report["quit_acknowledged"] = True
                except Exception as error:
                    report["quit_error"] = f"{type(error).__name__}: {error}"
            try:
                report["exit_code"] = child.wait(timeout=15)
            except subprocess.TimeoutExpired:
                report["forced_cleanup"] = report["terminate_sent"] = True
                child.terminate()
                try:
                    report["exit_code"] = child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    report["kill_sent"] = True
                    child.kill()
                    report["exit_code"] = child.wait(timeout=5)
            report["actually_waited_and_reaped"] = True
        elif child is not None:
            report["exit_code"] = child.wait(timeout=1)
            report["actually_waited_and_reaped"] = True
        if run_begin is not None:
            run_end = run_end or time.monotonic()
            report["guest_observation_wall_seconds"] = run_end - run_begin
            observe_serial(drain=True)
        for handle in handles:
            handle.close()
        if qmp is not None:
            qmp.sock.close()
        if transcript is not None:
            transcript.close()
        report["observer_wall_seconds"] = time.monotonic() - begin
        report["serial_tail"] = list(serial_tail)
        report["mmio_tail"] = tail(OUT / "mmio.log")
        report["stderr_tail"] = tail(OUT / "qemu.stderr")
        report["input_post_stat"] = {}
        for name, item in plan["inputs"].items():
            try:
                actual = identity(item["runtime_path"])
                expected = plan["input_preflight"]["inputs"][name]["stat"]
                report["input_post_stat"][name] = {"stat": actual,
                    "metadata_unchanged": same_file_identity(actual, expected)}
            except Exception as error:
                report["input_post_stat"][name] = {"error": str(error), "metadata_unchanged": False}
        report["inputs_metadata_unchanged"] = all(x["metadata_unchanged"] for x in report["input_post_stat"].values())
        try:
            report["binary_unchanged"] = (identity(plan["binary_runtime_path"]) == binary_before and
                digest(plan["binary_runtime_path"]) == plan["production"]["sha256"])
        except Exception as error:
            report["binary_unchanged"] = False
            report["errors"].append(f"Binary post-check: {error}")
        report["normal_qmp_cleanup"] = bool(report.get("quit_acknowledged") and
            report.get("actually_waited_and_reaped") and report.get("exit_code") == 0 and
            not report["forced_cleanup"] and not report.get("quit_error"))
        report["serial_boot_success"] = bool(
            "multi_user_target" in report["milestones"] and "login_prompt" in report["milestones"] and
            "first_kernel_failure" not in report)
        report["observation_completed"] = bool(report["stop_reason"] == "observation-deadline" and
            report["cont_acknowledged"] == 1 and not report.get("controller_error") and
            report["normal_qmp_cleanup"] and report["inputs_metadata_unchanged"] and report["binary_unchanged"])
        report["passed"] = report["observation_completed"] and report["serial_boot_success"]
        save(RESULT, report)
    print(json.dumps({k: report.get(k) for k in ("passed", "serial_boot_success", "stop_reason",
        "first_kernel_failure", "observation_completed", "controller_error", "exit_code",
        "normal_qmp_cleanup")}), flush=True)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
