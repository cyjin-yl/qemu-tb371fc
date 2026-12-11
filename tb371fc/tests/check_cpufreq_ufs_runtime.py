#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Ordinary owned-file fixtures for the pinned runtime's guard and UFS binding.

This explicit CLI loads the fixed guard and consumer. It does not start QEMU,
compile a payload, use a device, or qualify a kernel/board. The file is not a
global test-discovery entry point.
"""
import argparse
import copy
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu-source", type=Path, required=True)
    parser.add_argument("--linux-repo", type=Path, required=True)
    args = parser.parse_args()
    if not __debug__ or sys.version_info < (3, 11):
        parser.error("Use Python3.11+ without optimization")
    path = Path(__file__).resolve().parents[1] / "scripts/cpufreq_artifact_runtime_ci.py"
    spec = importlib.util.spec_from_file_location("cpufreq_runtime_host_fixture", path)
    helper = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = helper
    spec.loader.exec_module(helper)
    guard_path = args.qemu_source.resolve() / "tb371fc/scripts/model_only.py"
    consumer_path = args.linux_repo.resolve() / helper.LINUX_PREFIX / "mm8013_ktz_consumer.py"
    for source, expected in (
            (guard_path, helper.QEMU_FILES["tb371fc/scripts/model_only.py"]),
            (consumer_path, helper.LINUX_FILES[helper.LINUX_PREFIX + "mm8013_ktz_consumer.py"])):
        helper.require(helper.identity(source)["sha256"] == expected, "Fixture source pin differs")
    guard = helper.import_pinned_module("cpufreq_runtime_fixture_guard", guard_path)
    consumer = helper.import_pinned_module("cpufreq_runtime_fixture_consumer", consumer_path)
    print(json.dumps({"scope": "owned-file host fixtures only",
                      "helper": helper.identity(path), "guard": helper.identity(guard_path),
                      "consumer": helper.identity(consumer_path), "guest_executed": False}, sort_keys=True))

    class RuntimeFixtures(unittest.TestCase):
        def setUp(self):
            temporary = tempfile.TemporaryDirectory(prefix="tb371fc-ufs-runtime-fixture-")
            self.addCleanup(temporary.cleanup)
            self.out = Path(temporary.name)
            executable = self.out / "guest/executable/qemu"
            executable.parent.mkdir(parents=True)
            executable.write_bytes(b"owned fixture, never executed\n")
            directory = self.out / "guest/launch-artifacts"
            directory.mkdir()
            self.snapshots = {}
            for name in ("Image", "initramfs.cpio.gz", "consumer.dtb", "round17-baseline.dtb"):
                source = directory / name
                source.write_bytes(("owned " + name + "\n").encode("ascii"))
                fd = os.open(source, os.O_RDONLY)
                self.addCleanup(os.close, fd)
                self.snapshots[name] = {"path": source, "fd": fd}
            fd = os.open(executable, os.O_RDONLY)
            self.addCleanup(os.close, fd)
            self.executable = {"path": executable, "fd": fd}
            self.disk = self.out / "guest/ufs-reference-lun0.raw"
            disk_fd = os.open(self.disk, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
            self.addCleanup(os.close, disk_fd)
            os.ftruncate(disk_fd, helper.UFS_CONFIGURATION["disk_bytes"])
            self.fixture = {"path": self.disk, "fd": disk_fd}
            # Use the actual producer's pure builder/guard/binding sequence.
            self.original = consumer.command(
                executable, directory, artifact_paths={name: item["path"] for name, item in self.snapshots.items()},
                profile=helper.PROFILE, pdc_trace=self.out / "guest/pdc-mmio.log",
                tsens_configuration=helper.CONFIGURATION, ufs_disk=self.disk)
            self.assertNotIn("-no-user-config", self.original)
            self.assertNotIn("-nodefaults", self.original)
            validated = list(self.original)
            guard.validate_command(validated)
            bound = consumer.bind_command_descriptors(validated, self.executable, self.snapshots)
            bound = consumer.bind_ufs_fixture_descriptor(bound, self.fixture)
            self.record = {"guard_validated_argv": validated, "argv": bound,
                           "launch_fds": {name: item["fd"] for name, item in self.snapshots.items()},
                           "qemu_fd": self.executable["fd"], "ufs_fixture_fd": disk_fd}

        def test_actual_guard_normalization_accepts_the_producer_binding(self):
            validated = self.record["guard_validated_argv"]
            self.assertEqual(validated[1:3], ["-no-user-config", "-nodefaults"])
            before = copy.deepcopy(self.record)
            helper.verify_ufs_launch_binding(consumer, guard, self.out, self.record)
            self.assertEqual(self.record, before)
            self.assertNotEqual(self.original, validated)

        def test_missing_normalized_flag_and_wrong_disk_fd_are_rejected(self):
            for flag in ("-no-user-config", "-nodefaults"):
                with self.subTest(missing=flag):
                    record = copy.deepcopy(self.record)
                    record["guard_validated_argv"].remove(flag)
                    with self.assertRaisesRegex(ValueError, "Validated original launch argv differs"):
                        helper.verify_ufs_launch_binding(consumer, guard, self.out, record)
            record = copy.deepcopy(self.record)
            for at, value in enumerate(record["argv"]):
                if value.startswith("{"):
                    node = json.loads(value)
                    if node.get("node-name") == "ufs-reference-file":
                        node["filename"] = f"/proc/self/fd/{self.executable['fd']}"
                        record["argv"][at] = json.dumps(node)
            with self.assertRaisesRegex(ValueError, "Executed argv differs"):
                helper.verify_ufs_launch_binding(consumer, guard, self.out, record)

        def test_six_descriptors_must_be_distinct_real_integers(self):
            for value in (True, -1, self.executable["fd"], self.snapshots["Image"]["fd"]):
                with self.subTest(ufs_fd=value):
                    record = copy.deepcopy(self.record)
                    record["ufs_fixture_fd"] = value
                    with self.assertRaisesRegex(ValueError, "Launch descriptor binding differs"):
                        helper.verify_ufs_launch_binding(consumer, guard, self.out, record)

        def test_partial_scope_preserves_absence_and_cannot_qualify_early(self):
            # This fixture stops at the next existing contract read. It checks
            # partial-run scope, not native I/O or whole runtime qualification.
            kernel_config = {key: "y" for key in helper.UFS_CONFIG_KEYS}
            config_raw = "".join(f"{key}=y\n" for key in kernel_config).encode("ascii")
            config_path = self.out / "inputs/icc-bundle/config"
            config_path.parent.mkdir(parents=True)
            config_path.write_bytes(config_raw)
            shared = {"ufs_reference_configuration": dict(helper.UFS_CONFIGURATION),
                      "ufs_kernel_config": kernel_config}
            build = {**shared, "artifacts": {}, "dt_contract": {}}
            before = {"bundle_leaves": {"config": helper.raw_identity(config_raw)},
                      "icc_kernel_bundle": {}}
            launch = {**shared, "guest_checks_completed": False,
                      "guest_kernel_boot_observed": False, "guest_pid1_observed": False}
            original = {**shared, "guest_checks_completed": False,
                        "qemu_launch_attempted": True, "qemu_binary_unchanged": True,
                        "qemu_exit_code": 0, "guest_kernel_boot_observed": True,
                        "guest_pid1_observed": True, "profile": helper.PROFILE, "qemu": helper.ELF_ID,
                        "qemu_source_commit": helper.QEMU_COMMIT, "qemu_source_tree": helper.QEMU_TREE,
                        "host_hardware_forwarding": False,
                        "tsens_reference_configuration": helper.CONFIGURATION,
                        "icc_kernel_bundle": {}, "artifacts": {}, "dt_contract": {},
                        "error": "authored strict L3 failure"}
            report = {"passed": False, "error": {"message": "authored overall failure"},
                      "workflow_commit": "authored", "workflow_run_id": "authored",
                      "workflow_run_attempt": "1"}
            original_report = copy.deepcopy(report)
            fixture_args = SimpleNamespace(output=self.out, linux_repo=args.linux_repo.resolve(),
                                           qemu_source=args.qemu_source.resolve(),
                                           prepare_sha256="authored-prepare-identity")
            # present, value, host-present, host-value, reaches-next-contract
            cases = (
                ("absent", False, None, True, False, True),
                ("false", True, False, True, False, True),
                ("true", True, True, True, False, False),
                ("integer-zero", True, 0, True, False, False),
                ("host-absent", False, None, False, None, False),
                ("host-true", False, None, True, True, False),
            )
            for name, present, value, host_present, host_value, reaches in cases:
                with self.subTest(case=name):
                    run = copy.deepcopy(original)
                    if present:
                        run["physical_hardware_tested"] = value
                    if host_present:
                        run["host_hardware_forwarding"] = host_value
                    else:
                        del run["host_hardware_forwarding"]
                    original_run = copy.deepcopy(run)
                    with patch.object(helper, "read_json",
                                      side_effect=ValueError("authored-next-contract-boundary")) as next_contract:
                        child = helper.finish_ufs_reference(
                            fixture_args, report, before, build, launch, run, {})
                    self.assertIs(child["passed"], False)
                    self.assertIs(child["verification_completed"], False)
                    self.assertEqual(report, original_report)
                    self.assertEqual(run, original_run)
                    observed = child["consumer_physical_hardware_tested"]
                    self.assertEqual(set(observed), {"present", "value"} if present else {"present"})
                    self.assertIs(observed["present"], present)
                    if present:
                        self.assertIs(type(observed["value"]), type(value))
                        self.assertEqual(observed["value"], value)
                    if reaches:
                        next_contract.assert_called_once_with(self.out / "qemu-artifact-contract.json")
                        self.assertEqual(child["error"]["message"], "authored-next-contract-boundary")
                    else:
                        next_contract.assert_not_called()
                        expected = ("Consumer physical_hardware_tested declaration differs" if present else
                                    "Same-run UFS consumer differs: host_hardware_forwarding")
                        self.assertEqual(child["error"]["message"], expected)

        def test_bundle_transport_fallback_retains_exact_identity(self):
            workflow = Path(__file__).resolve().parents[2] / ".github/workflows/cpufreq-artifact-runtime.yml"
            text = workflow.read_text()
            for literal in (
                    "https://nightly.link/cyjin-yl/TB371FC-6.12/actions/artifacts/16551284249.zip",
                    "https://api.github.com/repos/cyjin-yl/TB371FC-6.12/actions/artifacts/16551284249/zip",
                    "if ! env -u GH_TOKEN -u GITHUB_TOKEN curl",
                    "Authorization: Bearer ${GITHUB_TOKEN:?GitHub token required for artifact fallback}",
                    'test "$(wc -c < "$RUNNER_TEMP/cpufreq-fetch/icc-kernel.zip")" -eq 15264156',
                    "547ecd95881dbd06dff13f81d2fb95c442c7036e55f4f345d427318c8c0faa9c",
                    "sha256sum -c -",
                    "github.run_attempt == '1'"):
                with self.subTest(literal=literal):
                    self.assertIn(literal, text)

        def test_whole_disk_content_includes_the_unwritten_tail(self):
            payload = bytes((index * 37 + 0x61) & 255 for index in range(32768))
            self.assertEqual(os.pwrite(self.fixture["fd"], payload, 4 * 1024 * 1024), len(payload))
            final, initial = helper.read_ufs_disk_content(self.disk)
            self.assertTrue(final["payload_matches_expected"])
            self.assertTrue(final["outside_payload_zero"])
            self.assertFalse(final["entire_disk_zero"])
            self.assertTrue(initial["entire_disk_zero"])
            self.assertNotEqual(final["sha256"], initial["sha256"])
            self.assertEqual(os.pwrite(self.fixture["fd"], b"\x01", 63 * 1024 * 1024 + 7), 1)
            changed, same_initial = helper.read_ufs_disk_content(self.disk)
            self.assertTrue(changed["payload_matches_expected"])
            self.assertFalse(changed["outside_payload_zero"])
            self.assertNotEqual(changed["sha256"], final["sha256"])
            self.assertEqual(initial, same_initial)

    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(RuntimeFixtures))
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
