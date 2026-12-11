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
import unittest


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
