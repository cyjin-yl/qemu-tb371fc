#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Owned-file native23 finish contracts, without executing a guest or probe.

Use the pinned Linux ordinary format-only bundle and serial builders, actual
newc/header checks, actual guard, seven descriptor roles and actual independent
AF_ALG record parser. Only DT decoding and imported-module selection are
substituted. The two executables are inert owned bytes. These tests neither run
AF_ALG nor reverify CMS signatures, and never qualify a hardware transaction.
This explicit CLI is not a global unittest-discovery entry point.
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
    spec = importlib.util.spec_from_file_location("native23_runtime_host_fixture", helper_path)
    helper = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = helper
    spec.loader.exec_module(helper)
    sources = helper.source_snapshot(args)
    directory = args.linux_repo / helper.LINUX_PREFIX
    consumer_path = directory / "mm8013_ktz_consumer.py"
    guard_path = args.qemu_source / "tb371fc/scripts/model_only.py"
    consumer = helper.import_pinned_module("native23_fixture_consumer", consumer_path)
    guard = helper.import_pinned_module("native23_fixture_guard", guard_path)
    helper.require(tuple(consumer.BWMON_MODULES) == helper.NATIVE_MODULES and
                   len(helper.NATIVE_BUNDLE_LEAVES) == 30,
                   "Reviewed native23 inputs and exact30 leaf inventory required")
    sys.path.insert(0, str(directory))
    sys.modules["mm8013_ktz_consumer"] = consumer
    fixtures = helper.import_pinned_module(
        "native23_owned_linux_fixtures", directory / "test_native_qce_bwmon_consumer.py")
    print(json.dumps({
        "scope": "authored owned-file host contracts only",
        "helper": helper.identity(helper_path), "guard": helper.identity(guard_path),
        "consumer": helper.identity(consumer_path),
        "linux_fixture": helper.identity(directory / "test_native_qce_bwmon_consumer.py"),
        "guest_executed": False, "probe_executed": False,
        "cryptographic_qualification": False, "native_probe_qualification": False,
    }, sort_keys=True))

    class NativeFinishFixtures(unittest.TestCase):
        def setUp(self):
            temporary = tempfile.TemporaryDirectory(prefix="tb371fc-native23-finish-")
            self.addCleanup(temporary.cleanup)
            self.out = Path(temporary.name)
            self.inputs = self.out / "inputs"
            self.inputs.mkdir()
            bundle_root = self.out / "icc-bundle"
            bundle_root.mkdir()
            record, _, _, _, self.probe = fixtures.input_fixture(bundle_root)
            # Include the independently required UFS kernel declarations in
            # this format fixture. Its Image/config identities change together.
            config = (bundle_root / "config").read_bytes()
            for key in helper.UFS_CONFIG_KEYS:
                if not any(line.startswith((key + "=").encode()) for line in config.splitlines()):
                    config += (key + "=y\n").encode("ascii")
            fixtures.bwmon.replace_config(bundle_root, record, config)
            record["producer"].update(commit=helper.BUNDLE_PRODUCER_COMMIT,
                                      tree=helper.BUNDLE_PRODUCER_TREE)
            record["source_commit"] = helper.BUNDLE_SOURCE_COMMIT
            self.pin = fixtures.hash22.save_record(bundle_root, record)
            self.bundle, self.payload = consumer.read_cpufreq_bundle(
                bundle_root, self.pin, bwmon_inputs=True)
            consumer.check_native_qbw_kernel(self.payload)
            self.usb_plan = consumer.usb_module_plan(record, native_qce_bwmon=True)
            self.plan = consumer.native_qbw_plan(record, self.usb_plan)
            self.bundle.update(usb_module_plan=self.usb_plan, native_qce_bwmon_plan=self.plan)
            shutil.copytree(bundle_root, self.inputs / "icc-bundle")
            self.usb_header = consumer.usb_module_header(
                self.usb_plan, self.pin, native_qce_bwmon=True)
            self.native_header = consumer.native_qbw_header(
                self.plan, self.usb_plan, self.pin, self.probe)
            (self.inputs / "usb-module-plan.h").write_bytes(self.usb_header)
            (self.inputs / "native-qce-bwmon-plan.h").write_bytes(self.native_header)
            (self.inputs / helper.NATIVE_PROBE).write_bytes(fixtures.dummy_elf())
            (self.inputs / helper.NATIVE_PROBE).chmod(0o755)
            init = b"owned native PID1 identity fixture, never executed\n"
            skeleton = gzip.decompress((consumer.EVIDENCE / "round17-initramfs.cpio.gz").read_bytes())
            archive = consumer.replace_native_qbw_payloads(
                skeleton, init,
                {name: self.payload["modules/" + name] for name in consumer.BWMON_MODULES},
                fixtures.dummy_elf())
            for name, raw in (
                    ("Image", self.payload["Image"]), ("init", init),
                    ("initramfs.cpio.gz", gzip.compress(archive, mtime=0)),
                    ("consumer.dtb", b"owned DT fixture; only decoder substituted\n"),
                    ("round17-baseline.dtb", b"owned baseline DT fixture\n")):
                (self.inputs / name).write_bytes(raw)
            self.nodes, self.strings = fixtures.dt_fixture()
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
            self.executable.write_bytes(b"owned inert QEMU identity fixture, never executed\n")
            self.stack = contextlib.ExitStack()
            self.addCleanup(self.stack.close)
            self.stack.enter_context(patch.object(helper, "ELF_ID", helper.identity(self.executable)))
            self.stack.enter_context(patch.object(
                consumer, "read_dtb", return_value=(self.nodes, self.strings)))
            def selected_import(name, path):
                if Path(path) == consumer_path:
                    return consumer
                if Path(path) == guard_path:
                    return guard
                raise AssertionError("Unexpected fixture import")
            self.stack.enter_context(patch.object(
                helper, "import_pinned_module", side_effect=selected_import))
            usb_dt = consumer.check_usb_reference_dtb(self.inputs / "consumer.dtb")
            native_dt = consumer.check_native_qbw_dtb(self.inputs / "consumer.dtb", helper.NATIVE_SID)
            launch_directory = self.out / "guest/launch-artifacts"
            launch_directory.mkdir()
            self.snapshots = {}
            for name in ("Image", "initramfs.cpio.gz", "consumer.dtb", "round17-baseline.dtb"):
                target = launch_directory / name
                shutil.copyfile(self.inputs / name, target)
                self.snapshots[name] = {"path": target, "fd": os.open(target, os.O_RDONLY)}
            qemu_fd = os.open(self.executable, os.O_RDONLY)
            disk = self.out / "guest/ufs-reference-lun0.raw"
            disk_fd = os.open(disk, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
            os.ftruncate(disk_fd, helper.UFS_CONFIGURATION["disk_bytes"])
            content = bytes((index * 37 + 0x61) & 255 for index in range(32768))
            self.assertEqual(os.pwrite(disk_fd, content, 4 * 1024 * 1024), len(content))
            self.disk_final, self.disk_initial = helper.read_ufs_disk_content(disk)
            input_id = consumer.build_usb_model_input(self.inputs)
            usb_snapshot = consumer.snapshot_usb_model_input(self.inputs, self.out / "guest")
            self.usb_snapshot = usb_snapshot
            all_fds = (qemu_fd, *(row["fd"] for row in self.snapshots.values()),
                       disk_fd, usb_snapshot["fd"])
            try:
                validated = consumer.command(
                    self.executable, launch_directory,
                    artifact_paths={name: row["path"] for name, row in self.snapshots.items()},
                    profile=helper.PROFILE, pdc_trace=self.out / "guest/pdc-mmio.log",
                    tsens_configuration=helper.CONFIGURATION, ufs_disk=disk, usb_reference=True,
                    usb_model_input=usb_snapshot["path"], native_qce_bwmon=True,
                    native_qce_smmu_sid=helper.NATIVE_SID)
                self.assertNotIn("-no-user-config", validated)
                guard.validate_command(validated)
                self.assertEqual(validated[1:3], ["-no-user-config", "-nodefaults"])
                bound = consumer.bind_command_descriptors(
                    validated, {"path": self.executable, "fd": qemu_fd}, self.snapshots)
                bound = consumer.bind_ufs_fixture_descriptor(bound, {"path": disk, "fd": disk_fd})
                bound = consumer.bind_usb_model_input_descriptor(bound, usb_snapshot)
                self.assertEqual(len(consumer.usb_model_input_descriptors(all_fds[:6], all_fds[6])), 7)
                contract = {
                    "schema": "tb371fc-qemu-artifact-contract-v1",
                    "repository": "cyjin-yl/qemu-tb371fc",
                    "source_commit": helper.QEMU_COMMIT, "source_tree": helper.QEMU_TREE,
                    "qemu_bytes": helper.ELF_ID["bytes"], "qemu_sha256": helper.ELF_ID["sha256"],
                    "board_sha256": helper.QEMU_FILES["hw/arm/lenovo-tb371fc.c"],
                    "model_only_sha256": helper.USB_MODEL_INPUT_GUARD_SHA,
                }
                helper.write_json(self.out / "qemu-artifact-contract.json", contract)
                artifacts = {name: helper.identity(self.inputs / name) for name in
                    ("Image", "init", "initramfs.cpio.gz", "consumer.dtb", "round17-baseline.dtb")}
                self.before = {
                    "qemu": helper.ELF_ID, "sources": sources,
                    "contract": helper.identity(self.out / "qemu-artifact-contract.json"),
                    "icc_kernel_bundle": self.bundle,
                    "bundle_leaves": helper.bundle_snapshot(bundle_root, native_qce_bwmon=True),
                    "usb_reference_configuration": copy.deepcopy(helper.NATIVE_USB_CONFIGURATION),
                    "usb_kernel_config": self.bundle["usb_required_config"],
                    "usb_module_plan": copy.deepcopy(self.usb_plan),
                    "usb_module_header": helper.raw_identity(self.usb_header),
                    "native_qce_bwmon_configuration": copy.deepcopy(helper.NATIVE_CONFIGURATION),
                    "native_qce_bwmon_plan": copy.deepcopy(self.plan)}
                shared = {
                    "profile": helper.PROFILE, "qemu": helper.ELF_ID,
                    "qemu_source_commit": helper.QEMU_COMMIT, "qemu_source_tree": helper.QEMU_TREE,
                    "host_hardware_forwarding": False,
                    "tsens_reference_configuration": helper.CONFIGURATION,
                    "ufs_reference_configuration": helper.UFS_CONFIGURATION,
                    "ufs_kernel_config": consumer.check_ufs_kernel_config(config),
                    "usb_reference_configuration": copy.deepcopy(helper.NATIVE_USB_CONFIGURATION),
                    "usb_model_input_configuration": copy.deepcopy(helper.USB_MODEL_INPUT_CONFIGURATION),
                    "usb_model_input": input_id, "usb_module_plan": self.usb_plan,
                    "usb_dt_contract": usb_dt, "icc_kernel_bundle": self.bundle,
                    "native_qce_bwmon_configuration": copy.deepcopy(helper.NATIVE_CONFIGURATION),
                    "native_qce_bwmon_plan": self.plan, "native_qce_bwmon_probe": self.probe,
                    "native_qce_bwmon_header": helper.raw_identity(self.native_header),
                    "native_qce_bwmon_sources": {
                        name: sources["linux"]["files"][helper.LINUX_PREFIX + name]
                        for name in helper.NATIVE_SOURCES},
                    "native_qce_bwmon_dt": native_dt, "artifacts": artifacts,
                    "dt_contract": {"authored_full_board_boundary": True}}
                self.build = {
                    **copy.deepcopy(shared), "build_completed": True, "guest_started": False,
                    "kernel_rebuilt": False, "modules_rebuilt": False,
                    "usb_module_header": helper.raw_identity(self.usb_header)}
                self.launch = {
                    **copy.deepcopy(shared), "guest_checks_completed": False,
                    "guest_kernel_boot_observed": False, "guest_pid1_observed": False,
                    "qemu_artifact_contract": {**self.before["contract"], "contract": contract},
                    "model_only_guard": sources["qemu"]["files"]["tb371fc/scripts/model_only.py"],
                    "qemu_board_source": sources["qemu"]["files"]["hw/arm/lenovo-tb371fc.c"],
                    "tsens_model_source": sources["qemu"]["files"]["hw/misc/qcom-tsens24xx.c"],
                    "cpufreq_model_sources": {name: sources["qemu"]["files"][name] for name in
                        ("hw/misc/qcom-cpufreq-hw.c", "hw/misc/qcom-devfreq-fw.c")},
                    "native_qce_bwmon_model_sources": {name: sources["qemu"]["files"][name] for name in
                        ("hw/misc/qcom-sm8250-qce-bam-sha256.c", "hw/misc/qcom-sm8250-bwmon.c")},
                    "native_qce_bwmon_probe_transport":
                        "standalone ELF is a retained executable leaf in the original initramfs descriptor; no extra fd",
                    "usb_model_input_snapshot": copy.deepcopy(usb_snapshot["identity"]),
                    "usb_model_input_fd": usb_snapshot["fd"],
                    "launch_artifacts": {name: artifacts[name] for name in self.snapshots},
                    "launch_fds": {name: row["fd"] for name, row in self.snapshots.items()},
                    "qemu_fd": qemu_fd, "ufs_fixture_fd": disk_fd,
                    "ufs_fixture_initial": self.disk_initial,
                    "guard_validated_argv": list(validated), "argv": list(bound)}
                self.run = {
                    **copy.deepcopy(self.launch), "qemu_launch_attempted": True,
                    "qemu_binary_unchanged": True, "qemu_exit_code": 0,
                    "guest_kernel_boot_observed": True, "guest_pid1_observed": True,
                    "error": "authored strict CPU/L3 rejection"}
                self.assertTrue(consumer.retain_usb_model_input(self.run, usb_snapshot, self.inputs))
            finally:
                # This finish fixture runs after all seven producer descriptors
                # have closed. Only current named-file observations are real.
                for fd in all_fds:
                    os.close(fd)
            self.serial_path = self.out / "guest/serial.log"
            self.serial = fixtures.serial_fixture(self.usb_plan, self.plan, self.pin, self.probe)
            self.serial += fixtures.usb.cpu.ufs_serial_fixture()
            self.serial_path.write_bytes(self.serial)
            self.report = {
                "passed": False, "error": {"message": "authored overall CPU/L3 failure"},
                "orchestrator": helper.identity(helper_path),
                "workflow_commit": helper.git(helper_path.resolve().parents[2], "rev-parse", "HEAD"),
                "workflow_run_id": "owned-fixture", "workflow_run_attempt": "1"}
            self.call_args = SimpleNamespace(output=self.out, linux_repo=args.linux_repo,
                                             qemu_source=args.qemu_source, prepare_sha256=None)
            self.common_path = self.out / "common-original"
            self.common_path.write_bytes(b"owned retained common input\n")
            self.common = {str(self.common_path.absolute()): helper.identity(self.common_path)}
            self.capture_inputs()
            self.producer_observe()
            self.original_records = copy.deepcopy((self.before, self.build, self.launch, self.run))

        def write_if_changed(self, name, record):
            raw = (json.dumps(record, sort_keys=True) + "\n").encode("ascii")
            path = self.out / name
            if not path.exists() or path.read_bytes() != raw:
                path.write_bytes(raw)

        def capture_inputs(self):
            self.write_if_changed("inputs/build.json", self.build)
            self.capture = consumer.native_qbw_capture(self.inputs, self.build)
            for record in (self.launch, self.run):
                record["native_qce_bwmon_input_capture"] = copy.deepcopy(self.capture)

        def producer_observe(self):
            self.serial_path.write_bytes(self.serial)
            serial_id = helper.observation(self.serial)
            self.run["observation_snapshot_identities"] = {"serial": serial_id}
            observations = {"serial": consumer.read_observation_snapshot(
                self.serial_path, consumer.PDC_TRACE_MAX_BYTES, "owned native serial")}
            consumer.retain_native_qbw(
                self.run, observations, self.serial_path, True, self.plan, self.usb_plan,
                self.pin, self.probe, self.inputs / "icc-bundle", self.payload, self.capture)
            result = consumer.validate_usb_reference_log(
                self.serial, self.usb_plan, self.pin, native_qce_bwmon=True)
            self.run["usb_reference"] = {
                "passed": True, "launch_inputs_verified": True, "retained_serial_verified": True,
                "retained_bundle_verified": True,
                "scope": "native module loads, provider/class links and a finite no-peer observation",
                "serial": serial_id, **result, "boot_and_pid1_observed": True}
            self.run["ufs_reference"] = {
                "passed": True, "retained_serial_verified": True, "synthetic_lun": 0,
                "launch_inputs_verified": True, "host_payload_verified": True,
                "initial_disk": self.disk_initial, "final_disk": self.disk_final,
                "serial": serial_id, **consumer.validate_ufs_reference_log(self.serial)}

        def reset_records(self):
            self.before, self.build, self.launch, self.run = copy.deepcopy(self.original_records)
            self.capture_inputs()

        def seal(self):
            helper.READ_SNAPSHOTS.clear()
            for name, record in (("prepare.json", self.before), ("inputs/build.json", self.build),
                                 ("guest/launch.json", self.launch), ("guest/run.json", self.run)):
                self.write_if_changed(name, record)
            self.call_args.prepare_sha256 = helper.identity(self.out / "prepare.json")["sha256"]
            for name in ("prepare.json", "inputs/build.json", "guest/launch.json", "guest/run.json"):
                helper.read_json(self.out / name, self.call_args.prepare_sha256 if name == "prepare.json" else None)

        def invoke(self):
            self.seal()
            prior_report, prior_run = copy.deepcopy(self.report), copy.deepcopy(self.run)
            children = helper.finish_native_references(
                self.call_args, self.report, self.before, self.build, self.launch, self.run, self.common)
            self.assertEqual(self.report, prior_report)
            self.assertEqual(self.run, prior_run)
            return children

        def assert_shared_rejection(self, children):
            self.assertEqual(set(children), {"qce_native_hash", "bwmon_native"})
            for child in children.values():
                self.assertIs(child["passed"], False)
                self.assertIs(child["verification_completed"], False)
                self.assertNotIn("retained_receipts", child)
                self.assertIn("error", child)

        def test_independent_children_use_real_parsers_without_promoting_other_results(self):
            self.run["ufs_reference"]["passed"] = False
            self.run["usb_reference"]["passed"] = False
            children = self.invoke()
            for child in children.values():
                self.assertIs(child["passed"], True)
                self.assertIs(child["verification_completed"], True)
                self.assertIs(child["retained_inputs_verified"], True)
                self.assertEqual(child["consumer_physical_hardware_tested"], {"present": False})
                for key in (*helper.NATIVE_FALSE_FIELDS,
                            "runtime_fd_inode_independently_reverified",
                            "runtime_pass_fds_independently_observed",
                            "producer_same_inode_claim_independently_reverified"):
                    self.assertIs(child[key], False)
            observed = children["qce_native_hash"]["observation"]
            self.assertEqual((observed["parent"]["pid"], observed["probe"]["worker"]["pid"]), (41, 42))
            self.assertEqual(len(observed["probe"]["records"]), 61)
            self.assertIs(self.run["guest_checks_completed"], False)
            self.assertEqual(self.run["error"], "authored strict CPU/L3 rejection")
            self.assertIs(self.run["ufs_reference"]["passed"], False)
            self.assertIs(self.run["usb_reference"]["passed"], False)

        def test_qce_wait_and_bwmon_binding_failures_remain_independent(self):
            original = self.serial
            cases = (
                (b"record=process pid=41 wait_rc=41 status=0 exited=1 exit_code=0 signal=0 attempts=1",
                 b"record=process pid=41 wait_rc=41 status=256 exited=1 exit_code=1 signal=0 attempts=1",
                 False, True),
                (b"record=provider index=2 role=llcc_bwmon rc=1 owner_rc=1",
                 b"record=provider index=2 role=llcc_bwmon rc=0 owner_rc=-125",
                 True, False),
                (b"record=digest case=0 actual=ba7816bf", b"record=digest case=0 actual=0a7816bf",
                 False, True),
            )
            for old, new, qce, bwmon in cases:
                with self.subTest(change=old):
                    self.reset_records()
                    self.assertEqual(original.count(old), 1)
                    self.serial = original.replace(old, new, 1)
                    self.producer_observe()
                    children = self.invoke()
                    for key, passed in (("qce_native_hash", qce), ("bwmon_native", bwmon)):
                        self.assertIs(children[key]["verification_completed"], True)
                        self.assertIs(children[key]["passed"], passed)
                    self.assertIs(self.run["guest_checks_completed"], False)
            self.serial = original

        def test_native_mode_metadata_cannot_be_missing_aliased_or_switched(self):
            for target, key, value in (
                    ("build", "native_qce_bwmon_configuration", None),
                    ("run", "native_qce_bwmon_configuration",
                     {**helper.NATIVE_CONFIGURATION, "qce_smmu_sid": True}),
                    ("run", "native_qce_bwmon_configuration",
                     {**helper.NATIVE_CONFIGURATION, "qce_smmu_sid": 0x598}),
                    ("build", "native_qce_bwmon_plan", {}),
                    ("run", "host_hardware_forwarding", 0),
                    ("run", "physical_hardware_tested", 0)):
                with self.subTest(target=target, key=key, value=value):
                    self.reset_records()
                    if value is None:
                        getattr(self, target).pop(key)
                    else:
                        getattr(self, target)[key] = copy.deepcopy(value)
                    self.assert_shared_rejection(self.invoke())

        def test_guard_native_properties_and_original_seven_roles_are_exact(self):
            for fd in (None, True, self.run["qemu_fd"], self.run["launch_fds"]["Image"]):
                with self.subTest(seventh_fd=fd):
                    self.reset_records()
                    for record in (self.launch, self.run):
                        if fd is None:
                            record.pop("usb_model_input_fd")
                        else:
                            record["usb_model_input_fd"] = fd
                    children = self.invoke()
                    self.assert_shared_rejection(children)
                    self.assertEqual(children["qce_native_hash"]["stage"], "guard-and-descriptors")
            for original, replacement in (
                    (",qce-native-hash-reference=on", ""),
                    ("qce-sha256-reference-sid=1426", "qce-sha256-reference-sid=1432"),
                    (",bwmon-control-plane=on", "")):
                with self.subTest(machine_change=original):
                    self.reset_records()
                    for record in (self.launch, self.run):
                        for field in ("guard_validated_argv", "argv"):
                            position = record[field].index("-machine") + 1
                            self.assertIn(original, record[field][position])
                            record[field][position] = record[field][position].replace(original, replacement, 1)
                    children = self.invoke()
                    self.assert_shared_rejection(children)
                    self.assertEqual(children["qce_native_hash"]["stage"], "guard-and-descriptors")

        def test_native_input_and_original_serial_bytes_are_required(self):
            for relative in ("inputs/" + helper.NATIVE_PROBE, "inputs/native-qce-bwmon-plan.h",
                             "inputs/icc-bundle/modules/qcrypto.ko", "guest/serial.log"):
                with self.subTest(relative=relative):
                    self.reset_records()
                    path = self.out / relative
                    raw = path.read_bytes()
                    path.write_bytes(raw + b"\n")
                    try:
                        self.assert_shared_rejection(self.invoke())
                    finally:
                        path.write_bytes(raw)
            self.reset_records()
            self.run["observation_snapshot_identities"]["serial"]["sha256"] = "0" * 64
            self.assert_shared_rejection(self.invoke())

        def test_false_producer_retention_never_borrows_the_other_child_success(self):
            for key in ("qce_native_hash", "bwmon_native"):
                for value in (False, 1):
                    with self.subTest(child=key, value=value):
                        self.reset_records()
                        self.run[key]["retained_inputs_verified"] = value
                        children = self.invoke()
                        self.assertIs(children[key]["passed"], False)
                        self.assertIs(children[key]["verification_completed"], True)
                        other = "bwmon_native" if key == "qce_native_hash" else "qce_native_hash"
                        self.assertIs(children[other]["passed"], True)
                        self.assertEqual(children[key]["error"]["message"],
                                         "Original retained native child differs")

        def test_last_retention_reads_detect_owned_inode_swap_and_common_change(self):
            original_parser = consumer.validate_native_qbw_log
            for target in (self.inputs / helper.NATIVE_PROBE, self.common_path):
                with self.subTest(target=target.name):
                    self.reset_records()
                    raw = target.read_bytes()
                    mode = target.stat().st_mode & 0o777
                    def parse_then_replace(*call_args, **keywords):
                        result = original_parser(*call_args, **keywords)
                        if target == self.common_path:
                            target.write_bytes(raw + b"changed")
                        else:
                            old_inode = target.stat().st_ino
                            replacement = target.with_name(target.name + ".replacement")
                            replacement.write_bytes(raw)
                            replacement.chmod(mode)
                            os.replace(replacement, target)
                            self.assertNotEqual(target.stat().st_ino, old_inode)
                        return result
                    try:
                        with patch.object(consumer, "validate_native_qbw_log", side_effect=parse_then_replace):
                            children = self.invoke()
                        self.assert_shared_rejection(children)
                        self.assertEqual(children["qce_native_hash"]["stage"], "retention")
                    finally:
                        target.write_bytes(raw)
                        target.chmod(mode)

        def test_native_configuration_does_not_make_ufs_or_usb_depend_on_native_success(self):
            self.run["qce_native_hash"]["passed"] = False
            self.run["bwmon_native"]["passed"] = False
            for kind in ("ufs", "usb"):
                with self.subTest(child=kind):
                    self.seal()
                    child = getattr(helper, "finish_" + kind + "_reference")(
                        self.call_args, self.report, self.before, self.build, self.launch,
                        self.run, self.common, usb_model_inputs=True, native_qce_bwmon=True)
                    self.assertIs(child["passed"], True)
                    self.assertIs(child["verification_completed"], True)
                    self.assertIs(self.run["guest_checks_completed"], False)
                    self.assertIs(self.run["qce_native_hash"]["passed"], False)
                    self.assertIs(self.run["bwmon_native"]["passed"], False)

    class NativeComponentReceiptTests(unittest.TestCase):
        def test_one_retained_qn_summary_and_complete_bw_stdout_are_bound(self):
            # Format-only report bytes. No process, migration or device runs.
            qn_paths = {
                "test": "tb371fc/tests/test_qce_bam_native_hash_reference.py",
                "qs01_helpers": "tb371fc/tests/test_qce_bam_sha256_reference.py",
                "qh01_helpers": "tb371fc/tests/test_qce_bam_hmac_sha256_reference.py",
                "transport": "tb371fc/tests/qce_bam_test_transport.py"}
            wanted = {key: sources["qemu"]["files"][path]["sha256"]
                      for key, path in qn_paths.items()}
            qn = {
                "schema": "tb371fc-qce-bam-native-hash-reference-v1", "policy": "QN01",
                "expected_checks": 40, "all_passed": True,
                "normal_tcg_paused_admission_tested": True,
                **dict.fromkeys(("physical_hardware_tested", "normal_guest_tested",
                    "qcrypto_probe_claimed", "icc_dependency_closed", "cpu_execution_tested"), False),
                "checks": [{"name": "authored-" + str(i), "passed": True} for i in range(40)],
                "cleanup": [{"exit_code": int(i >= 36), "expected_exit_code": int(i >= 36),
                    "actually_waited_and_reaped": True, "forced_terminate": False, "forced_kill": False}
                    for i in range(54)],
                "migrations": [{} for _ in range(14)],
                "source_identity": wanted, "source_identity_after": wanted,
                "launcher_before": helper.ELF_ID, "launcher_after": helper.ELF_ID}
            qn_id = helper.raw_identity((json.dumps(qn, sort_keys=True) + "\n").encode("ascii"))
            qn_line = {
                "schema": qn["schema"], "policy": "QN01", "all_passed": True, "checks": 40,
                "physical_hardware_tested": False, "normal_guest_tested": False,
                "qcrypto_probe_claimed": False, "icc_dependency_closed": False,
                "report_sha256": qn_id["sha256"]}
            qn_stdout = (json.dumps(qn_line, sort_keys=True) + "\n").encode("ascii")
            names = (
                "normal_tcg_paused_admission", "mutually_exclusive_modes", "real_register_programming",
                "unaccounted_windows_do_not_publish_samples", "reference_input_is_refused",
                "reset_cancels_control_windows", "migrate_active_control_plane",
                "migration_control_to_reference", "migration_reference_to_control",
                "migration_control_to_off", "migration_off_to_control")
            modes = ((2, 1), (1, 2), (2, 0), (0, 2))
            rows = []
            for index, name in enumerate(names):
                row = {"name": name, "passed": True, "guest_cpu_executed": False,
                       "authored_traffic_input": False}
                if index >= 6:
                    row.update(source_exit=0, destination_exit=int(index > 6),
                               original_stream_unchanged=True,
                               migration=helper.raw_identity(b"authored migration bytes"))
                    if index == 6:
                        row.update(source_mode=2, destination_mode=2,
                                   both_saved_deadlines_verified=True)
                    else:
                        row.update(source_mode=modes[index - 7][0], destination_mode=modes[index - 7][1],
                                   mode_identity_rejected=True, rejected_vmstate_instance=0,
                                   rejected_vmstate_section="qcom-sm8250-bwmon")
                else:
                    row["qemu_returncode"] = int(index == 1)
                    if index == 0:
                        row.update(qtest_enabled=False, paused=True)
                    if index == 1:
                        row["mutual_exclusion_rejected"] = True
                rows.append(row)
            bw_paths = ("hw/misc/qcom-sm8250-bwmon.c", "hw/arm/lenovo-tb371fc.c",
                        "tb371fc/tests/test_bwmon_control_plane.py", "tb371fc/tests/test_bwmon_reference.py",
                        "tb371fc/tests/test_geni_uart.py", "tb371fc/tests/test_geni_migration.py",
                        "tb371fc/tests/test_gpucc_sm8250.py")
            bw = {
                "schema": "tb371fc-bwmon-control-plane-v1", "profile_marker": 2, "expected_checks": 11,
                "passed": True, "binary_unchanged": True, "source_files_unchanged": True,
                **dict.fromkeys(("guest_cpu_executed", "linux_probe_qualified", "cpu_llcc_traffic_accounted",
                    "physical_bandwidth_qualified", "icc_sync_or_l3_floor_qualified", "authored_traffic_input"), False),
                "checks": rows, "qemu_before": helper.ELF_ID, "qemu_after": helper.ELF_ID,
                "source_files": {path: sources["qemu"]["files"][path] for path in bw_paths},
                "primary_source_sha256":
                    "407095c3eec735375e273c4f42cadab23cf5026a609a3efb86e66bd20e610488"}
            bw_stdout = "".join(json.dumps(row) + "\n" for row in [*rows, bw]).encode("ascii")
            def judge(qn_value=qn, qn_bytes=qn_stdout, bw_bytes=bw_stdout, qn_identity=qn_id):
                return helper.verify_native_components(
                    qn_value, qn_bytes, bw, bw_bytes, sources["qemu"]["files"], qn_identity)
            accepted = judge()
            self.assertIs(accepted["qce"]["verdict"], True)
            self.assertIs(accepted["bwmon"]["verdict"], True)
            self.assertIs(accepted["native_kernel_probe_observed"], False)
            # The workflow's separate inline qualification was never teed into
            # the artifact .log. Appending one cannot substitute for the original.
            for raw in (b"", qn_stdout.rstrip(b"\n"), qn_stdout + b"{}\n"):
                with self.subTest(qn_stdout_bytes=len(raw)), self.assertRaises(ValueError):
                    judge(qn_bytes=raw)
            with self.assertRaises(ValueError):
                judge(qn_identity={**qn_id, "sha256": "0" * 64})
            for suffix in (b"\n",
                           b"PASS: 11 passive BWMON checks; paused TCG admission, no native traffic claim\n"):
                with self.subTest(extra_bw_stdout=suffix), self.assertRaises(ValueError):
                    judge(bw_bytes=bw_stdout + suffix)
            changed = copy.deepcopy(qn)
            changed["cleanup"][0]["actually_waited_and_reaped"] = False
            with self.assertRaises(ValueError):
                judge(qn_value=changed)

    suite = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromTestCase(cls)
                               for cls in (NativeFinishFixtures, NativeComponentReceiptTests))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
