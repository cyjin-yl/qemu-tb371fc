#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Owned-file USB finish fixtures using the pinned consumer and actual guard.

The Linux USB fixture authors format-only module signatures and serial records.
The DT decoder and imported-module dispatch are substituted; the consumer's
bundle/header/newc checks, USB parser, command builder, guard, descriptor binding
and retained-file checks are real. The executable is an owned inert file.
No compiler, module load, QEMU, guest, hardware, or artifact download is run.
This explicit CLI is not a global test-discovery entry point.
"""
import argparse
import contextlib
import copy
import gzip
import importlib.util
import json
import os
from pathlib import Path
import shutil
import struct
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
    args.qemu_source = args.qemu_source.resolve()
    args.linux_repo = args.linux_repo.resolve()
    helper_path = Path(__file__).resolve().parents[1] / "scripts/cpufreq_artifact_runtime_ci.py"
    spec = importlib.util.spec_from_file_location("cpufreq_usb_runtime_host_fixture", helper_path)
    helper = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = helper
    spec.loader.exec_module(helper)
    # Bind the actual reviewed sources before constructing any owned fixture.
    sources = helper.source_snapshot(args)
    directory = args.linux_repo / helper.LINUX_PREFIX
    consumer_path = directory / "mm8013_ktz_consumer.py"
    guard_path = args.qemu_source / "tb371fc/scripts/model_only.py"
    consumer = helper.import_pinned_module("cpufreq_usb_fixture_consumer", consumer_path)
    guard = helper.import_pinned_module("cpufreq_usb_fixture_guard", guard_path)
    helper.require(callable(getattr(consumer, "validate_usb_reference_log", None)) and
                   set(helper.MODULES) == set(consumer.USB_MODULES) and len(helper.BUNDLE_LEAVES) == 28,
                   "Integrate the reviewed USB consumer and exact USB21 cohort before this fixture")
    # These are the already tracked, same-commit ordinary Linux fixture builders.
    # Importing them defines tests; it does not execute their unittest runners.
    sys.path.insert(0, str(directory))
    sys.modules["mm8013_ktz_consumer"] = consumer
    fixtures = helper.import_pinned_module("cpufreq_usb_owned_linux_fixtures", directory / "test_usb_consumer.py")
    print(json.dumps({"scope": "authored owned-file host contracts only",
                      "helper": helper.identity(helper_path), "guard": helper.identity(guard_path),
                      "consumer": helper.identity(consumer_path),
                      "linux_fixture": helper.identity(directory / "test_usb_consumer.py"),
                      "guest_executed": False, "cryptographic_qualification": False,
                      "native_probe_qualification": False}, sort_keys=True))

    class UsbFinishFixtures(unittest.TestCase):
        def setUp(self):
            temporary = tempfile.TemporaryDirectory(prefix="tb371fc-usb-finish-fixture-")
            self.addCleanup(temporary.cleanup)
            self.out = Path(temporary.name)
            self.inputs = self.out / "inputs"
            self.inputs.mkdir()
            bundle_root = self.out / "icc-bundle"
            bundle_root.mkdir()
            record, _ = fixtures.bundle_fixture(bundle_root)
            record["producer"].update(commit=helper.BUNDLE_PRODUCER_COMMIT, tree=helper.BUNDLE_PRODUCER_TREE)
            record["source_commit"] = helper.BUNDLE_SOURCE_COMMIT
            (bundle_root / "bundle.json").write_text(json.dumps(record, sort_keys=True) + "\n", encoding="ascii")
            (bundle_root / "bundle.json").chmod(0o644)
            self.pin = helper.identity(bundle_root / "bundle.json")["sha256"]
            self.bundle, payload = consumer.read_cpufreq_bundle(bundle_root, self.pin, usb_reference=True)
            self.plan = self.bundle["usb_module_plan"]
            shutil.copytree(bundle_root, self.inputs / "icc-bundle")
            self.header = consumer.usb_module_header(self.plan, self.pin)
            self.header_path = self.inputs / "usb-module-plan.h"
            self.header_path.write_bytes(self.header)
            init = b"owned PID1 byte fixture, never executed\n"
            skeleton = gzip.decompress((consumer.EVIDENCE / "round17-initramfs.cpio.gz").read_bytes())
            archive = consumer.replace_usb_cpufreq_payloads(
                skeleton, init, {name: payload["modules/" + name] for name in consumer.USB_MODULES})
            for name, raw in (("Image", payload["Image"]), ("init", init),
                              ("initramfs.cpio.gz", gzip.compress(archive, mtime=0)),
                              ("consumer.dtb", b"owned DT bytes; decoder replaced only in fixture\n"),
                              ("round17-baseline.dtb", b"owned baseline DT fixture\n")):
                (self.inputs / name).write_bytes(raw)
            self.nodes = {"/": {}}
            for _, node, _, _, compatible in consumer.USB_PROVIDERS:
                parts = node.strip("/").split("/")
                for count in range(1, len(parts) + 1):
                    self.nodes.setdefault("/" + "/".join(parts[:count]), {})
                self.nodes[node]["compatible"] = compatible.encode("ascii") + b"\0"
            _, core, hs, ss, vbus, typec, _, _ = (row[1] for row in consumer.USB_PROVIDERS)
            for node, phandle in ((hs, 10), (ss, 11), (vbus, 12)):
                self.nodes[node]["phandle"] = struct.pack(">I", phandle)
            self.nodes[core].update(dr_mode=b"otg\0", **{
                "usb-role-switch": b"", "phy-names": b"usb2-phy\0usb3-phy\0",
                "phys": struct.pack(">III", 10, 11, 0)})
            self.nodes[typec]["vdd-vbus-supply"] = struct.pack(">I", 12)
            self.nodes[typec + "/connector"] = {
                "compatible": b"usb-c-connector\0", "power-role": b"dual\0", "data-role": b"dual\0"}

            self.executable = self.out / "guest/executable/qemu"
            self.executable.parent.mkdir(parents=True)
            self.executable.write_bytes(b"owned inert executable identity fixture\n")
            self.stack = contextlib.ExitStack()
            self.addCleanup(self.stack.close)
            self.stack.enter_context(patch.object(helper, "ELF_ID", helper.identity(self.executable)))
            self.stack.enter_context(patch.object(
                consumer, "read_dtb", return_value=(self.nodes, fixtures.cpu.strings)))
            def selected_import(name, path):
                if Path(path) == consumer_path:
                    return consumer
                if Path(path) == guard_path:
                    return guard
                raise AssertionError("Unexpected fixture import")
            self.stack.enter_context(patch.object(helper, "import_pinned_module", side_effect=selected_import))
            dt = consumer.check_usb_reference_dtb(self.inputs / "consumer.dtb")

            launch_directory = self.out / "guest/launch-artifacts"
            launch_directory.mkdir()
            self.snapshots = {}
            for name in ("Image", "initramfs.cpio.gz", "consumer.dtb", "round17-baseline.dtb"):
                target = launch_directory / name
                shutil.copyfile(self.inputs / name, target)
                fd = os.open(target, os.O_RDONLY)
                self.addCleanup(os.close, fd)
                self.snapshots[name] = {"path": target, "fd": fd}
            qemu_fd = os.open(self.executable, os.O_RDONLY)
            self.addCleanup(os.close, qemu_fd)
            disk = self.out / "guest/ufs-reference-lun0.raw"
            disk_fd = os.open(disk, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
            self.addCleanup(os.close, disk_fd)
            os.ftruncate(disk_fd, helper.UFS_CONFIGURATION["disk_bytes"])
            original = consumer.command(
                self.executable, launch_directory,
                artifact_paths={name: value["path"] for name, value in self.snapshots.items()},
                profile=helper.PROFILE, pdc_trace=self.out / "guest/pdc-mmio.log",
                tsens_configuration=helper.CONFIGURATION, ufs_disk=disk, usb_reference=True)
            self.assertNotIn("-no-user-config", original)
            validated = list(original)
            guard.validate_command(validated)
            self.assertEqual(validated[1:3], ["-no-user-config", "-nodefaults"])
            bound = consumer.bind_command_descriptors(
                validated, {"path": self.executable, "fd": qemu_fd}, self.snapshots)
            bound = consumer.bind_ufs_fixture_descriptor(bound, {"path": disk, "fd": disk_fd})
            artifacts = {name: helper.identity(self.inputs / name)
                         for name in ("Image", "init", "initramfs.cpio.gz", "consumer.dtb", "round17-baseline.dtb")}
            contract = {"authored_file_identity_only": True}
            helper.write_json(self.out / "qemu-artifact-contract.json", contract)
            self.before = {"qemu": helper.ELF_ID, "sources": sources,
                           "contract": helper.identity(self.out / "qemu-artifact-contract.json"),
                           "icc_kernel_bundle": self.bundle,
                           "bundle_leaves": helper.bundle_snapshot(bundle_root),
                           "usb_reference_configuration": copy.deepcopy(helper.USB_CONFIGURATION),
                           "usb_kernel_config": self.bundle["usb_required_config"],
                           "usb_module_plan": copy.deepcopy(self.plan),
                           "usb_module_header": helper.raw_identity(self.header)}
            shared = {"profile": helper.PROFILE, "qemu": helper.ELF_ID,
                      "qemu_source_commit": helper.QEMU_COMMIT, "qemu_source_tree": helper.QEMU_TREE,
                      "host_hardware_forwarding": False, "tsens_reference_configuration": helper.CONFIGURATION,
                      "ufs_reference_configuration": helper.UFS_CONFIGURATION,
                      "usb_reference_configuration": copy.deepcopy(helper.USB_CONFIGURATION),
                      "usb_module_plan": copy.deepcopy(self.plan), "usb_dt_contract": dt,
                      "icc_kernel_bundle": self.bundle, "artifacts": artifacts,
                      "dt_contract": {"authored_full_board_boundary": True}}
            self.build = {**copy.deepcopy(shared), "build_completed": True, "guest_started": False,
                          "kernel_rebuilt": False, "modules_rebuilt": False,
                          "usb_module_header": helper.raw_identity(self.header)}
            self.launch = {**copy.deepcopy(shared),
                           "guest_checks_completed": False, "guest_kernel_boot_observed": False,
                           "guest_pid1_observed": False,
                           "qemu_artifact_contract": {**self.before["contract"], "contract": contract},
                           "model_only_guard": sources["qemu"]["files"]["tb371fc/scripts/model_only.py"],
                           "qemu_board_source": sources["qemu"]["files"]["hw/arm/lenovo-tb371fc.c"],
                           "tsens_model_source": sources["qemu"]["files"]["hw/misc/qcom-tsens24xx.c"],
                           "cpufreq_model_sources": {name: sources["qemu"]["files"][name] for name in
                               ("hw/misc/qcom-cpufreq-hw.c", "hw/misc/qcom-devfreq-fw.c")},
                           "launch_artifacts": {name: artifacts[name] for name in self.snapshots},
                           "launch_fds": {name: value["fd"] for name, value in self.snapshots.items()},
                           "qemu_fd": qemu_fd, "ufs_fixture_fd": disk_fd,
                           "guard_validated_argv": validated, "argv": bound}
            self.run = {**copy.deepcopy(self.launch), "qemu_launch_attempted": True,
                        "qemu_binary_unchanged": True, "qemu_exit_code": 0,
                        "guest_kernel_boot_observed": True, "guest_pid1_observed": True,
                        "error": "authored strict CPU/L3 rejection",
                        "ufs_reference": {"passed": False, "error": "authored unrelated UFS data failure"}}
            self.serial = fixtures.serial_fixture(self.plan, self.pin)
            self.serial_path = self.out / "guest/serial.log"
            self.serial_path.write_bytes(self.serial)
            serial_id = helper.observation(self.serial)
            result = consumer.validate_usb_reference_log(self.serial, self.plan, self.pin)
            self.run["observation_snapshot_identities"] = {"serial": serial_id}
            self.run["usb_reference"] = {
                "passed": True, "launch_inputs_verified": True,
                "retained_serial_verified": True, "retained_bundle_verified": True,
                "scope": "native module loads, provider/class links and a finite no-peer observation",
                "serial": serial_id, **result, "boot_and_pid1_observed": True}
            self.report = {"passed": False, "error": {"message": "authored overall CPU failure"},
                           "orchestrator": helper.identity(helper_path),
                           "workflow_commit": helper.git(helper_path.resolve().parents[2], "rev-parse", "HEAD"),
                           "workflow_run_id": "owned-fixture", "workflow_run_attempt": "1"}
            self.call_args = SimpleNamespace(output=self.out, linux_repo=args.linux_repo,
                                             qemu_source=args.qemu_source, prepare_sha256=None)
            self.common_path = self.out / "common-original"
            self.common_path.write_bytes(b"owned retained common input\n")
            self.common = {str(self.common_path.absolute()): helper.identity(self.common_path)}

        def seal(self):
            helper.READ_SNAPSHOTS.clear()
            for name, record in (("prepare.json", self.before), ("inputs/build.json", self.build),
                                 ("guest/launch.json", self.launch), ("guest/run.json", self.run)):
                (self.out / name).write_text(json.dumps(record, sort_keys=True) + "\n", encoding="ascii")
            self.call_args.prepare_sha256 = helper.identity(self.out / "prepare.json")["sha256"]

        def invoke(self):
            self.seal()
            before_report, before_run = copy.deepcopy(self.report), copy.deepcopy(self.run)
            child = helper.finish_usb_reference(
                self.call_args, self.report, self.before, self.build, self.launch, self.run, self.common)
            self.assertEqual(self.report, before_report)
            self.assertEqual(self.run, before_run)
            return child

        def test_real_guard_six_fds_and_usb_parser_leave_other_failures_intact(self):
            child = self.invoke()
            self.assertIs(child["passed"], True)
            self.assertIs(child["verification_completed"], True)
            self.assertIs(child["launch_binding_verified"], True)
            self.assertIs(child["retained_module_header_verified"], True)
            self.assertEqual(child["serial_result"]["record_count"], 49 + len(self.plan["modules"]))
            self.assertEqual(child["serial_result"]["failure_count"], 0)
            self.assertEqual(child["consumer_physical_hardware_tested"], {"present": False})
            self.assertIs(self.run["guest_checks_completed"], False)
            self.assertIs(self.run["ufs_reference"]["passed"], False)
            self.assertEqual(self.run["error"], "authored strict CPU/L3 rejection")
            self.assertIs(child["phy_ready_mmio_qualified"], False)
            self.assertIs(child["usb_transfers_qualified"], False)

        def test_typed_scope_and_retained_child_booleans_are_strict(self):
            original = copy.deepcopy(self.run)
            for field, value, accepted in (
                    ("physical_hardware_tested", False, True),
                    ("physical_hardware_tested", 0, False),
                    ("physical_hardware_tested", True, False),
                    ("host_hardware_forwarding", 0, False),
                    ("qemu_exit_code", False, False)):
                with self.subTest(field=field, value=value):
                    self.run = copy.deepcopy(original)
                    self.run[field] = value
                    child = self.invoke()
                    self.assertIs(child["passed"], accepted)
                    if not accepted:
                        self.assertIs(child["verification_completed"], False)
            self.run = copy.deepcopy(original)
            self.run["usb_reference"]["passed"] = 1
            child = self.invoke()
            self.assertIs(child["passed"], False)
            self.assertEqual(child["error"]["message"], "Original retained USB child differs")

        def test_guard_normalization_and_six_descriptor_table_cannot_change(self):
            original_launch, original_run = copy.deepcopy(self.launch), copy.deepcopy(self.run)
            for flag in ("-no-user-config", "-nodefaults"):
                with self.subTest(missing=flag):
                    self.launch, self.run = copy.deepcopy(original_launch), copy.deepcopy(original_run)
                    self.launch["guard_validated_argv"].remove(flag)
                    self.run["guard_validated_argv"].remove(flag)
                    child = self.invoke()
                    self.assertIs(child["passed"], False)
                    self.assertEqual(child["error"]["message"], "USB validated original launch argv differs")
            for value in (True, -1, original_run["qemu_fd"], original_run["launch_fds"]["Image"]):
                with self.subTest(ufs_fd=value):
                    self.launch, self.run = copy.deepcopy(original_launch), copy.deepcopy(original_run)
                    self.launch["ufs_fixture_fd"] = self.run["ufs_fixture_fd"] = value
                    child = self.invoke()
                    self.assertIs(child["passed"], False)
                    self.assertEqual(child["error"]["message"], "USB launch descriptor binding differs")

        def test_wrong_parent_is_rejected_by_the_actual_usb_parser(self):
            lines = self.serial.decode("ascii").splitlines()
            marker = "record=identity role=role_switch key=parent value="
            at = next(i for i, line in enumerate(lines) if marker in line)
            lines[at] = lines[at].split(" value=", 1)[0] + " value=/sys/devices/platform/wrong-parent"
            raw = ("\n".join(lines) + "\n").encode("ascii")
            self.serial_path.write_bytes(raw)
            observed = helper.observation(raw)
            self.run["observation_snapshot_identities"]["serial"] = observed
            self.run["usb_reference"]["serial"] = observed
            child = self.invoke()
            self.assertIs(child["passed"], False)
            self.assertEqual(child["error"]["message"], "USB class belongs to a different provider")

        def test_configuration_plan_and_header_are_bound_to_prepared_inputs(self):
            original_before, original_build = copy.deepcopy(self.before), copy.deepcopy(self.build)
            self.build["usb_reference_configuration"]["external_peer_injected"] = 0
            child = self.invoke()
            self.assertIs(child["passed"], False)
            self.assertIn("USB build/launch configuration differs", child["error"]["message"])
            self.before, self.build = copy.deepcopy(original_before), copy.deepcopy(original_build)
            self.before["usb_module_plan"]["sha256"] = "0" * 64
            child = self.invoke()
            self.assertIs(child["passed"], False)
            self.assertEqual(child["error"]["message"], "USB prepared module plan differs")
            self.before, self.build = copy.deepcopy(original_before), copy.deepcopy(original_build)
            self.header_path.write_bytes(self.header + b"changed\n")
            child = self.invoke()
            self.assertIs(child["passed"], False)
            self.assertIn("load-plan input changed", child["error"]["message"])

        def test_serial_and_final_header_retention_reject_changed_bytes(self):
            self.serial_path.write_bytes(self.serial + b"changed serial original\n")
            child = self.invoke()
            self.assertIs(child["passed"], False)
            self.assertEqual(child["error"]["message"], "USB serial is not the original consumer snapshot")
            self.serial_path.write_bytes(self.serial)
            original_parser = consumer.validate_usb_reference_log
            def parse_then_change_header(raw, plan, manifest):
                result = original_parser(raw, plan, manifest)
                self.header_path.write_bytes(self.header + b"changed after parsing\n")
                return result
            with patch.object(consumer, "validate_usb_reference_log", side_effect=parse_then_change_header):
                child = self.invoke()
            self.assertIs(child["passed"], False)
            self.assertEqual(child["stage"], "retention")
            self.assertEqual(child["error"]["message"], "USB retained input or observation differs")

    class UsbModelInputFinishTests(unittest.TestCase):
        """Both finishers use real owned files and the same pinned pure builders.

        As in UsbFinishFixtures, signatures/DT/kernel/serial are authored format
        fixtures. No fd is inherited by a process and no guest is executed.
        """
        seal = UsbFinishFixtures.seal

        def setUp(self):
            original_bundle = fixtures.bundle_fixture

            def combined_bundle(root):
                record, _ = original_bundle(root)
                config = (root / "config").read_bytes()
                for key in helper.UFS_CONFIG_KEYS:
                    if not any(line.startswith((key + "=").encode()) for line in config.splitlines()):
                        config += (key + "=y\n").encode("ascii")
                certificate = (root / "signing-certificate.der").read_bytes()
                image = bytearray(64)
                image[56:60] = b"ARMd"
                image = bytes(image) + certificate + b"IKCFG_ST" + gzip.compress(config, mtime=0) + b"IKCFG_ED"
                for name, raw in (("config", config), ("Image", image)):
                    (root / name).write_bytes(raw)
                    record["public_files"][name] = fixtures.identity(raw)
                raw = (json.dumps(record, sort_keys=True) + "\n").encode("ascii")
                (root / "bundle.json").write_bytes(raw)
                return record, consumer.sha(raw)

            with patch.object(fixtures, "bundle_fixture", side_effect=combined_bundle):
                UsbFinishFixtures.setUp(self)
            configuration = consumer.usb_model_input_configuration(
                True, helper.PROFILE, usb_reference=True, ufs_reference=True)
            input_id = consumer.build_usb_model_input(self.inputs)
            snapshot = consumer.snapshot_usb_model_input(self.inputs, self.out / "guest")
            try:
                for record in (self.build, self.launch, self.run):
                    record["usb_model_input_configuration"] = copy.deepcopy(configuration)
                    record["usb_model_input"] = copy.deepcopy(input_id)
                    record["ufs_kernel_config"] = consumer.check_ufs_kernel_config(
                        (self.inputs / "icc-bundle/config").read_bytes())
                for record in (self.launch, self.run):
                    record["usb_model_input_snapshot"] = copy.deepcopy(snapshot["identity"])
                    record["usb_model_input_fd"] = snapshot["fd"]
                contract = {
                    "schema": "tb371fc-qemu-artifact-contract-v1",
                    "repository": "cyjin-yl/qemu-tb371fc",
                    "source_commit": helper.QEMU_COMMIT, "source_tree": helper.QEMU_TREE,
                    "qemu_bytes": helper.ELF_ID["bytes"], "qemu_sha256": helper.ELF_ID["sha256"],
                    "board_sha256": helper.QEMU_FILES["hw/arm/lenovo-tb371fc.c"],
                    "model_only_sha256": helper.USB_MODEL_INPUT_GUARD_SHA,
                }
                (self.out / "qemu-artifact-contract.json").write_text(
                    json.dumps(contract, sort_keys=True) + "\n", encoding="ascii")
                self.before["contract"] = helper.identity(self.out / "qemu-artifact-contract.json")
                for record in (self.launch, self.run):
                    record["qemu_artifact_contract"] = {**self.before["contract"], "contract": contract}
                validated = consumer.command(
                    self.executable, self.out / "guest/launch-artifacts",
                    artifact_paths={name: item["path"] for name, item in self.snapshots.items()},
                    profile=helper.PROFILE, pdc_trace=self.out / "guest/pdc-mmio.log",
                    tsens_configuration=helper.CONFIGURATION,
                    ufs_disk=self.out / "guest/ufs-reference-lun0.raw", usb_reference=True,
                    usb_model_input=snapshot["path"])
                guard.validate_command(validated)
                bound = consumer.bind_command_descriptors(
                    validated, {"path": self.executable, "fd": self.run["qemu_fd"]}, self.snapshots)
                bound = consumer.bind_ufs_fixture_descriptor(
                    bound, {"path": self.out / "guest/ufs-reference-lun0.raw",
                            "fd": self.run["ufs_fixture_fd"]})
                bound = consumer.bind_usb_model_input_descriptor(bound, snapshot)
                for record in (self.launch, self.run):
                    record["guard_validated_argv"], record["argv"] = list(validated), list(bound)
                self.assertTrue(consumer.retain_usb_model_input(self.run, snapshot, self.inputs))
            finally:
                # Finish is a separate process. These tests do not leave the
                # historical seventh fd open for it to validate by accident.
                os.close(snapshot["fd"])
            self.serial += fixtures.cpu.ufs_serial_fixture()
            self.serial_path.write_bytes(self.serial)
            serial_id = helper.observation(self.serial)
            self.run["observation_snapshot_identities"] = {"serial": serial_id}
            self.run["usb_reference"]["serial"] = serial_id
            payload = bytes((index * 37 + 0x61) & 255 for index in range(32768))
            self.assertEqual(os.pwrite(self.run["ufs_fixture_fd"], payload, 4 * 1024 * 1024), len(payload))
            final, initial = helper.read_ufs_disk_content(self.out / "guest/ufs-reference-lun0.raw")
            self.launch["ufs_fixture_initial"] = copy.deepcopy(initial)
            self.run["ufs_fixture_initial"] = copy.deepcopy(initial)
            self.run["ufs_reference"] = {
                "passed": True, "retained_serial_verified": True, "synthetic_lun": 0,
                "launch_inputs_verified": True, "host_payload_verified": True,
                "initial_disk": initial, "final_disk": final, "serial": serial_id,
                **consumer.validate_ufs_reference_log(self.serial)}
            self.original_records = copy.deepcopy((self.build, self.launch, self.run))

        def restore_records(self):
            self.build, self.launch, self.run = copy.deepcopy(self.original_records)

        def invoke_model_input(self, kind):
            self.seal()
            for name in ("prepare.json", "inputs/build.json", "guest/launch.json", "guest/run.json"):
                helper.read_json(self.out / name, self.call_args.prepare_sha256 if name == "prepare.json" else None)
            before_report, before_run = copy.deepcopy(self.report), copy.deepcopy(self.run)
            finish_child = getattr(helper, "finish_" + kind + "_reference")
            child = finish_child(self.call_args, self.report, self.before, self.build, self.launch,
                                 self.run, self.common, usb_model_inputs=True)
            self.assertEqual(self.report, before_report)
            self.assertEqual(self.run, before_run)
            return child

        def test_each_child_verifies_current_files_without_reopening_the_runtime_fd(self):
            for kind, other in (("ufs", "usb"), ("usb", "ufs")):
                with self.subTest(child=kind):
                    self.restore_records()
                    self.run[other + "_reference"]["passed"] = False
                    child = self.invoke_model_input(kind)
                    self.assertIs(child["passed"], True)
                    self.assertIs(child["usb_model_input_retention_verified"], True)
                    evidence = child["usb_model_inputs"]
                    self.assertIs(evidence["current_named_files_independently_reread"], True)
                    self.assertIs(evidence["producer_same_inode_claim_independently_reverified"], False)
                    self.assertIs(evidence["runtime_fd_inode_independently_reverified"], False)
                    self.assertIs(evidence["runtime_pass_fds_independently_observed"], False)
                    for name in helper.USB_MODEL_INPUT_PATHS:
                        self.assertEqual(child["retained_receipts"][name], helper.USB_MODEL_INPUT_ID)
                    self.assertIs(self.report["passed"], False)
                    self.assertIs(self.run["guest_checks_completed"], False)
                    self.assertEqual(self.run["error"], "authored strict CPU/L3 rejection")

        def test_each_child_requires_all_typed_build_launch_run_input_metadata(self):
            cases = (
                ("missing-build-config", "build", "usb_model_input_configuration", None),
                ("missing-launch-snapshot", "launch", "usb_model_input_snapshot", None),
                ("wrong-build-bytes", "build", "usb_model_input",
                 {"bytes": True, "sha256": helper.USB_MODEL_INPUT_ID["sha256"]}),
                ("wrong-build-sha", "build", "usb_model_input", {"bytes": 256, "sha256": "0" * 64}),
                ("wrong-run-config", "run", "usb_model_input_configuration",
                 {**helper.USB_MODEL_INPUT_CONFIGURATION, "synthetic_input": 1}),
            )
            for kind in ("ufs", "usb"):
                for name, target, key, value in cases:
                    with self.subTest(child=kind, case=name):
                        self.restore_records()
                        record = getattr(self, target)
                        if value is None:
                            record.pop(key)
                        else:
                            record[key] = copy.deepcopy(value)
                        if target == "launch":
                            self.run.pop(key, None)
                        child = self.invoke_model_input(kind)
                        self.assertIs(child["passed"], False)
                        self.assertIs(child["verification_completed"], False)
                        self.assertNotIn("usb_model_input_retention_verified", child)
                        reason = child["error"]["message"].replace("USB model-input", "usb_model_input")
                        self.assertIn("usb_model_input", reason)

        def test_each_child_rejects_wrong_file_bytes_and_failed_producer_retention(self):
            for kind in ("ufs", "usb"):
                for relative in helper.USB_MODEL_INPUT_PATHS:
                    with self.subTest(child=kind, file=relative):
                        self.restore_records()
                        path = self.out / relative
                        raw = path.read_bytes()
                        path.chmod(0o600)
                        path.write_bytes(bytes((raw[0] ^ 1,)) + raw[1:])
                        path.chmod(0o400)
                        try:
                            child = self.invoke_model_input(kind)
                            self.assertIs(child["passed"], False)
                            self.assertEqual(child["stage"], "usb-model-inputs")
                            self.assertIn("fixed public 256-byte fixture", child["error"]["message"])
                        finally:
                            path.chmod(0o600)
                            path.write_bytes(raw)
                            path.chmod(0o400)
                for field, value in (("verified", False), ("verified", 1), ("same_inode", 1)):
                    with self.subTest(child=kind, field=field, value=value):
                        self.restore_records()
                        self.run["usb_model_input_retention"][field] = value
                        child = self.invoke_model_input(kind)
                        self.assertIs(child["passed"], False)
                        self.assertEqual(child["error"]["message"], "USB model-input producer retention differs")

        def test_each_child_rejects_missing_duplicate_descriptors_and_globals(self):
            for kind in ("ufs", "usb"):
                for value in (None, True, self.run["qemu_fd"], self.run["launch_fds"]["Image"]):
                    with self.subTest(child=kind, fd=value):
                        self.restore_records()
                        for record in (self.launch, self.run):
                            if value is None:
                                record.pop("usb_model_input_fd")
                            else:
                                record["usb_model_input_fd"] = value
                        child = self.invoke_model_input(kind)
                        self.assertIs(child["passed"], False)
                        self.assertEqual(child["error"]["message"],
                                         "USB model input requires one distinct seventh descriptor")
                for key in ("ps5169-reference.handoff-file", "ps5169-reference.firmware-powered",
                            "dio4480-reference.firmware-powered"):
                    with self.subTest(child=kind, duplicate_global=key):
                        self.restore_records()
                        for record in (self.launch, self.run):
                            for field in ("guard_validated_argv", "argv"):
                                value = next(value for value in record[field] if value.startswith(key + "="))
                                record[field].extend(("-global", value))
                        child = self.invoke_model_input(kind)
                        self.assertIs(child["passed"], False)
                        self.assertIn("validated original launch argv differs", child["error"]["message"].lower())

        def test_each_child_final_read_detects_same_bytes_replaced_with_a_new_inode(self):
            for kind in ("ufs", "usb"):
                parser_name = "validate_" + kind + "_reference_log"
                original_parser = getattr(consumer, parser_name)
                for relative in helper.USB_MODEL_INPUT_PATHS:
                    with self.subTest(child=kind, replacement=relative):
                        self.restore_records()
                        path = self.out / relative

                        def parse_then_replace(*call_args):
                            result = original_parser(*call_args)
                            before_inode = path.stat().st_ino
                            replacement = path.with_name(path.name + ".replacement")
                            replacement.write_bytes(path.read_bytes())
                            replacement.chmod(0o400)
                            os.replace(replacement, path)
                            self.assertNotEqual(path.stat().st_ino, before_inode)
                            return result

                        with patch.object(consumer, parser_name, side_effect=parse_then_replace):
                            child = self.invoke_model_input(kind)
                        self.assertIs(child["passed"], False)
                        self.assertIs(child["verification_completed"], False)
                        self.assertEqual(child["stage"], "retention")
                        self.assertEqual(child["error"]["message"],
                                         kind.upper() + " model-input files or metadata changed during finish")

    class UsbComponentReceiptTests(unittest.TestCase):
        """Authored receipt fixtures only; no component or guest is executed."""

        def fixture(self):
            rows = [{"name": name, "passed": True, **({"qemu_returncode": 0} if i < 35 else
                    {"destination_exit": 1} if i >= 37 else {})}
                    for i, name in enumerate(helper.USB_COMPONENT_NAMES)]
            rows[36].update(derived_legacy_fixture=True, changed_byte_offset=128,
                            source_migration_sha256="1" * 64,
                            derived_migration_sha256="2" * 64)
            result = {"schema": "tb371fc-usb-reference-v1", "expected_checks": 48,
                      "qemu_sha256": helper.ELF_ID["sha256"], "binary_unchanged": True,
                      "test_sha256": helper.QEMU_FILES["tb371fc/tests/test_usb_reference.py"],
                      "guest_cpu_executed": False, "native_kernel_probe_observed": False,
                      "physical_usb_attested": False, "android_boot_passed": False,
                      "passed": True, "checks": rows}
            return result

        def stdout(self, result):
            return "".join(json.dumps(row) + "\n" for row in
                           (*result["checks"], result)).encode("ascii")

        def test_complete_usb_receipt_stays_component_only(self):
            result = self.fixture()
            checked = helper.verify_usb_component(result, self.stdout(result))
            self.assertEqual(checked, {"check_count": 48, "verdict": True,
                "component_execution_repeated": False, "native_kernel_probe_observed": False,
                "physical_usb_attested": False})

        def test_usb_receipt_rejects_wrong_identity_order_or_cardinality(self):
            for change in (
                    lambda r: r["checks"].pop(),
                    lambda r: r["checks"].append(dict(r["checks"][-1])),
                    lambda r: r["checks"].reverse(),
                    lambda r: r["checks"][0].update(name=r["checks"][1]["name"]),
                    lambda r: r.update(qemu_sha256="3" * 64),
                    lambda r: r.update(test_sha256="4" * 64)):
                result = self.fixture()
                change(result)
                with self.subTest(change=change), self.assertRaises(ValueError):
                    helper.verify_usb_component(result, self.stdout(result))

        def test_usb_receipt_rejects_bool_aliases_and_failed_processes(self):
            for change in (
                    lambda r: r.update(passed=1),
                    lambda r: r.update(expected_checks=True),
                    lambda r: r.update(physical_usb_attested=True),
                    lambda r: r.update(native_kernel_probe_observed=True),
                    lambda r: r["checks"][0].update(passed=1),
                    lambda r: r["checks"][0].update(qemu_returncode=False),
                    lambda r: r["checks"][37].update(destination_exit=0),
                    lambda r: r["checks"][36].update(derived_legacy_fixture=False)):
                result = self.fixture()
                change(result)
                with self.subTest(change=change), self.assertRaises(ValueError):
                    helper.verify_usb_component(result, self.stdout(result))

        def test_usb_receipt_requires_the_complete_original_stdout(self):
            result = self.fixture()
            raw = self.stdout(result)
            for changed in (raw[:-1], raw + b"\n", raw + b"unretained output\n",
                            raw.replace(b'"passed": true', b'"passed": false', 1)):
                with self.subTest(length=len(changed)), self.assertRaises(ValueError):
                    helper.verify_usb_component(result, changed)

    suite = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromTestCase(test)
                               for test in (UsbFinishFixtures, UsbComponentReceiptTests, UsbModelInputFinishTests))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
