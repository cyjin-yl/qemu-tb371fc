#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Owned-file MSM28/MDSS runtime contracts; no guest, module, PM or probe is run.

Use the pinned Linux ordinary format-only bundle and serial builders, actual
newc/header checks, actual guard, seven descriptor roles and actual independent
AF_ALG record parser. The baseline substitutes DT decoding and imported-module
selection. Negative cases mutate owned inputs or observations at the asserted
gate. The two executables are inert owned bytes. These tests neither run AF_ALG
nor reverify CMS signatures, and never qualify a hardware transaction.
This explicit CLI is not a global unittest-discovery entry point.
"""
import argparse
import contextlib
import copy
import gzip
import hashlib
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
    if sys.version_info < (3, 11):
        parser.error("Use Python3.11+")
    args.qemu_source = args.qemu_source.resolve()
    args.linux_repo = args.linux_repo.resolve()
    helper_path = Path(__file__).resolve().parents[1] / "scripts/cpufreq_artifact_runtime_ci.py"
    spec = importlib.util.spec_from_file_location("mdss28_runtime_host_fixture", helper_path)
    helper = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = helper
    spec.loader.exec_module(helper)
    sources = helper.source_snapshot(args)
    directory = args.linux_repo / helper.LINUX_PREFIX
    consumer_path = directory / "mm8013_ktz_consumer.py"
    guard_path = args.qemu_source / "tb371fc/scripts/model_only.py"
    consumer = helper.import_pinned_module("mdss28_fixture_consumer", consumer_path)
    guard = helper.import_pinned_module("mdss28_fixture_guard", guard_path)
    helper.require(tuple(consumer.MSM_MODULES) == helper.MDSS_MODULES and
                   len(helper.MDSS_MODULES) == 28 and len(helper.MDSS_BUNDLE_LEAVES) == 35,
                   "Reviewed MSM28 inputs and exact35 leaf inventory required")
    sys.path.insert(0, str(directory))
    sys.modules["mm8013_ktz_consumer"] = consumer
    fixtures = helper.import_pinned_module(
        "mdss28_owned_linux_fixtures", directory / "test_native_mdss_consumer.py")
    diagnostic_fixture_path = directory / "test_l3_icc_diagnostic_inputs.py"
    helper.require(helper.identity(diagnostic_fixture_path) == {
        "bytes": 31741, "sha256": "1c6e9214acab9fef6a2af6d19baaf8276629b822822fa8eed1fd9b8068bc46ba"},
        "Reviewed diagnostic authored fixture source differs")
    diagnostic_fixtures = helper.import_pinned_module(
        "mdss28_l3_owned_linux_fixtures", diagnostic_fixture_path)
    memory_fixture_path = directory / "test_l3_icc_memory_snapshot_inputs.py"
    extract_fixture_path = directory / "test_l3_icc_memory_snapshot_extract.py"
    for path, expected in (
            (memory_fixture_path, {
                "bytes": 43761, "sha256": "bf09df04eb6b302a59f7152d7801ec1873afb69389d861b5a947477ffa6971a2"}),
            (extract_fixture_path, {
                "bytes": 36914, "sha256": "66058abe4ba02f26f10598f7fbfcd114ae1cbb6e3d3fd0ada5b8186216bcb263"})):
        helper.require(helper.identity(path) == expected, "Reviewed memory authored fixture source differs")
    memory_fixtures = helper.import_pinned_module("memory_runtime_input_fixtures", memory_fixture_path)
    extract_fixtures = helper.import_pinned_module("memory_runtime_extract_fixtures", extract_fixture_path)
    venus_fixture_path = directory / "test_native_venus_runtime.py"
    venus_expected = helper.LINUX_FILES.get(helper.LINUX_PREFIX + venus_fixture_path.name)
    helper.require(type(venus_expected) is str and len(venus_expected) == 64 and
                   helper.identity(venus_fixture_path)["sha256"] == venus_expected,
                   "Reviewed native Venus authored runtime fixture source differs")
    venus_runtime_fixtures = helper.import_pinned_module(
        "native_venus_owned_linux_runtime_fixtures", venus_fixture_path)
    firmware_fixture_path = directory / "test_native_venus_firmware_inputs.py"
    helper.require(helper.identity(firmware_fixture_path)["sha256"] ==
                   helper.LINUX_FIRMWARE_FILES[helper.LINUX_PREFIX + firmware_fixture_path.name],
                   "Reviewed firmware authored fixture source differs")
    firmware_input_fixtures = helper.import_pinned_module(
        "native_venus_firmware_outer_owned_inputs", firmware_fixture_path)
    original_cohort_selector = helper.selected_bundle_cohort
    original_runtime_bundle = venus_runtime_fixtures.make_bundle

    def trace_runtime_bundle(root, helper_count=3):
        """Compose the reviewed trace fixture with the old runtime-only additions."""
        original_fixture = venus_runtime_fixtures.fixture.fixture
        def trace_input(destination, **_keywords):
            with patch.object(venus_runtime_fixtures.fixture, "fixture", original_fixture):
                return venus_runtime_fixtures.fixture.trace_fixture(destination)
        with patch.object(venus_runtime_fixtures.fixture, "fixture", side_effect=trace_input):
            record, _ = original_runtime_bundle(root, helper_count)
        venus_runtime_fixtures.fixture.trace_replace_config(root, record, (root / "config").read_bytes())
        return record, fixtures.hash22.save_record(root, record)

    print(json.dumps({
        "scope": "authored owned-file host contracts only",
        "helper": helper.identity(helper_path), "guard": helper.identity(guard_path),
        "consumer": helper.identity(consumer_path),
        "linux_fixture": helper.identity(directory / "test_native_mdss_consumer.py"),
        "guest_executed": False, "probe_executed": False,
        "cryptographic_qualification": False, "native_probe_qualification": False,
    }, sort_keys=True))

    class MdssFinishFixtures(unittest.TestCase):
        def setUp(self):
            temporary = tempfile.TemporaryDirectory(prefix="tb371fc-mdss28-finish-")
            self.addCleanup(temporary.cleanup)
            self.out = Path(temporary.name)
            self.inputs = self.out / "inputs"
            self.inputs.mkdir()
            bundle_root = self.out / "icc-bundle"
            bundle_root.mkdir()
            record, _, _, _, _, _, self.probe = fixtures.input_fixture(bundle_root)
            # Include the independently required UFS kernel declarations in
            # this format fixture. Its Image/config identities change together.
            config = (bundle_root / "config").read_bytes()
            for key in helper.UFS_CONFIG_KEYS:
                if not any(line.startswith((key + "=").encode()) for line in config.splitlines()):
                    config += (key + "=y\n").encode("ascii")
            fixtures.msm.replace_config(bundle_root, record, config)
            record["producer"].update(commit=helper.BUNDLE_PRODUCER_COMMIT,
                                      tree=helper.BUNDLE_PRODUCER_TREE)
            record["source_commit"] = helper.BUNDLE_SOURCE_COMMIT
            self.pin = fixtures.hash22.save_record(bundle_root, record)
            self.bundle, self.payload = consumer.read_cpufreq_bundle(
                bundle_root, self.pin, msm_inputs=True)
            consumer.check_native_qbw_kernel(self.payload)
            self.usb_plan = consumer.usb_module_plan(record, native_qce_bwmon=True, native_mdss=True)
            self.plan = consumer.native_qbw_plan(record, self.usb_plan, native_mdss=True)
            self.whole = consumer.msm_module_plan(record)
            self.mdss_plan = consumer.native_mdss_plan(record, self.usb_plan, self.plan)
            self.mdss_kernel = consumer.check_native_mdss_kernel(self.payload)
            self.bundle.update(usb_module_plan=self.usb_plan, native_qce_bwmon_plan=self.plan,
                               native_mdss_plan=self.mdss_plan)
            shutil.copytree(bundle_root, self.inputs / "icc-bundle")
            self.usb_header = consumer.usb_module_header(
                self.usb_plan, self.pin, native_qce_bwmon=True, native_mdss=True)
            self.native_header = consumer.native_qbw_header(
                self.plan, self.usb_plan, self.pin, self.probe, native_mdss=True)
            self.mdss_header = consumer.native_mdss_header(
                self.mdss_plan, self.whole, self.usb_plan, self.plan, self.pin, self.probe)
            (self.inputs / "native-mdss-plan.h").write_bytes(self.mdss_header)
            (self.inputs / "usb-module-plan.h").write_bytes(self.usb_header)
            (self.inputs / "native-qce-bwmon-plan.h").write_bytes(self.native_header)
            (self.inputs / helper.NATIVE_PROBE).write_bytes(fixtures.native.dummy_elf())
            (self.inputs / helper.NATIVE_PROBE).chmod(0o755)
            init = b"owned native PID1 identity fixture, never executed\n"
            skeleton = gzip.decompress((consumer.EVIDENCE / "round17-initramfs.cpio.gz").read_bytes())
            archive = consumer.replace_native_qbw_payloads(
                skeleton, init,
                {name: self.payload["modules/" + name] for name in consumer.MSM_MODULES},
                fixtures.native.dummy_elf(), native_mdss=True)
            for name, raw in (
                    ("Image", self.payload["Image"]), ("init", init),
                    ("initramfs.cpio.gz", gzip.compress(archive, mtime=0)),
                    ("consumer.dtb", b"owned DT fixture; only decoder substituted\n"),
                    ("round17-baseline.dtb", b"owned baseline DT fixture\n")):
                (self.inputs / name).write_bytes(raw)
            self.nodes, self.strings = fixtures.native.dt_fixture()
            mdss_nodes, _ = fixtures.dt_fixture()
            # The two independent Linux fixtures each use phandle 101.
            # Relabel only this fixture's MDSS owner and its DP reference;
            # keep the native BAM owner and both QCE DMA references intact.
            bam = consumer.NATIVE_QBW_PROVIDERS[0][1]
            qce = consumer.NATIVE_QBW_PROVIDERS[1][1]
            mdss = "/soc@0/display-subsystem@ae00000"
            dp = mdss + "/displayport-controller@ae90000"
            self.assertEqual(self.nodes[bam]["phandle"], struct.pack(">I", 101))
            self.assertEqual(self.nodes[qce]["dmas"], struct.pack(">4I", 101, 4, 101, 5))
            self.assertEqual(mdss_nodes[mdss]["phandle"], struct.pack(">I", 101))
            self.assertEqual(mdss_nodes[dp]["interrupt-parent"], struct.pack(">I", 101))
            for nodes in (self.nodes, mdss_nodes):
                self.assertFalse(any(properties.get(key) == struct.pack(">I", 102)
                                     for properties in nodes.values()
                                     for key in ("phandle", "linux,phandle")))
            mdss_nodes[mdss]["phandle"] = struct.pack(">I", 102)
            mdss_nodes[dp]["interrupt-parent"] = struct.pack(">I", 102)
            for name, properties in mdss_nodes.items():
                self.nodes.setdefault(name, {}).update(properties)
            self.assertEqual([name for name, properties in self.nodes.items()
                              if properties.get("phandle") == struct.pack(">I", 102)], [mdss])
            self.assertEqual(self.nodes[bam]["phandle"], struct.pack(">I", 101))
            self.assertEqual(self.nodes[qce]["dmas"], struct.pack(">4I", 101, 4, 101, 5))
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
            # The 91 historical methods substitute external artifact provenance.
            # Keep that boundary in setup, not in a production admission predicate.
            # New cohort tests below call the unpatched selector with independent
            # literal source records and do not rely on this compatibility seam.
            def owned_cohort(**keywords):
                cohort = original_cohort_selector(**keywords)
                cohort.update(run_id=helper.BUNDLE_RUN_ID, artifact_id=helper.BUNDLE_ARTIFACT_ID,
                    head_commit=helper.BUNDLE_HEAD_COMMIT, producer_commit=helper.BUNDLE_PRODUCER_COMMIT,
                    producer_tree=helper.BUNDLE_PRODUCER_TREE, zip=helper.BUNDLE_ZIP_ID,
                    event=helper.BUNDLE_EVENT, source_commit=helper.BUNDLE_SOURCE_COMMIT)
                return cohort
            self.stack.enter_context(patch.object(helper, "selected_bundle_cohort", side_effect=owned_cohort))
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
            mdss_dt = consumer.check_native_mdss_dtb(self.inputs / "consumer.dtb")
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
                    native_qce_smmu_sid=helper.NATIVE_SID, native_mdss=True)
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
                    "bundle_source_run": helper.bundle_source_receipt(helper.selected_bundle_cohort()),
                    "bundle_leaves": helper.bundle_snapshot(bundle_root, native_qce_bwmon=True, native_mdss=True),
                    "usb_reference_configuration": copy.deepcopy(helper.MDSS_USB_CONFIGURATION),
                    "usb_kernel_config": self.bundle["usb_required_config"],
                    "usb_module_plan": copy.deepcopy(self.usb_plan),
                    "usb_module_header": helper.raw_identity(self.usb_header),
                    "native_qce_bwmon_configuration": copy.deepcopy(helper.MDSS_NATIVE_CONFIGURATION),
                    "native_qce_bwmon_plan": copy.deepcopy(self.plan),
                    "native_mdss_configuration": copy.deepcopy(helper.MDSS_CONFIGURATION),
                    "native_mdss_plan": copy.deepcopy(self.mdss_plan),
                    "native_mdss_kernel": copy.deepcopy(self.mdss_kernel)}
                shared = {
                    "profile": helper.PROFILE, "qemu": helper.ELF_ID,
                    "qemu_source_commit": helper.QEMU_COMMIT, "qemu_source_tree": helper.QEMU_TREE,
                    "host_hardware_forwarding": False,
                    "tsens_reference_configuration": helper.CONFIGURATION,
                    "ufs_reference_configuration": helper.UFS_CONFIGURATION,
                    "ufs_kernel_config": consumer.check_ufs_kernel_config(config),
                    "usb_reference_configuration": copy.deepcopy(helper.MDSS_USB_CONFIGURATION),
                    "usb_model_input_configuration": copy.deepcopy(helper.USB_MODEL_INPUT_CONFIGURATION),
                    "usb_model_input": input_id, "usb_module_plan": self.usb_plan,
                    "usb_dt_contract": usb_dt, "icc_kernel_bundle": self.bundle,
                    "native_qce_bwmon_configuration": copy.deepcopy(helper.MDSS_NATIVE_CONFIGURATION),
                    "native_qce_bwmon_plan": self.plan, "native_qce_bwmon_probe": self.probe,
                    "native_qce_bwmon_header": helper.raw_identity(self.native_header),
                    "native_qce_bwmon_sources": {
                        name: sources["linux"]["files"][helper.LINUX_PREFIX + name]
                        for name in helper.NATIVE_SOURCES},
                    "native_qce_bwmon_dt": native_dt,
                    "native_mdss_configuration": copy.deepcopy(helper.MDSS_CONFIGURATION),
                    "native_mdss_plan": copy.deepcopy(self.mdss_plan),
                    "native_mdss_kernel": copy.deepcopy(self.mdss_kernel),
                    "native_mdss_header": helper.raw_identity(self.mdss_header),
                    "native_mdss_dt": mdss_dt, "artifacts": artifacts,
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
                    "native_mdss_model_sources": {name: sources["qemu"]["files"][name]
                                                   for name in helper.MDSS_MODEL_SOURCES},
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
            self.serial = fixtures.serial_fixture(self.usb_plan, self.plan, self.whole,
                                                  self.mdss_plan, self.pin, self.probe)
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
            self.mdss_capture = consumer.native_mdss_capture(self.inputs, self.build)
            for record in (self.launch, self.run):
                record["native_qce_bwmon_input_capture"] = copy.deepcopy(self.capture)
                record["native_mdss_input_capture"] = copy.deepcopy(self.mdss_capture)

        def producer_observe(self):
            self.serial_path.write_bytes(self.serial)
            serial_id = helper.observation(self.serial)
            self.run["observation_snapshot_identities"] = {"serial": serial_id}
            observations = {"serial": consumer.read_observation_snapshot(
                self.serial_path, consumer.PDC_TRACE_MAX_BYTES, "owned native serial")}
            consumer.retain_native_qbw(
                self.run, observations, self.serial_path, True, self.plan, self.usb_plan,
                self.pin, self.probe, self.inputs / "icc-bundle", self.payload, self.capture,
                native_mdss=True)
            consumer.retain_native_mdss(
                self.run, observations, self.serial_path, True, self.mdss_plan, self.whole,
                self.usb_plan, self.plan, self.pin, self.probe, self.inputs / "icc-bundle",
                self.payload, self.capture, self.mdss_capture)
            result = consumer.validate_usb_reference_log(
                self.serial, self.usb_plan, self.pin, native_qce_bwmon=True, native_mdss=True)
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
            child = helper.finish_mdss_reference(
                self.call_args, self.report, self.before, self.build, self.launch, self.run, self.common,
                native_mdss=True)
            self.assertEqual(self.report, prior_report)
            self.assertEqual(self.run, prior_run)
            return child

        def assert_rejected(self, child):
            self.assertIs(child["passed"], False)
            self.assertIs(child["verification_completed"], False)
            self.assertNotIn("retained_receipts", child)
            self.assertIn("error", child)

        def test_same_cohort_child_is_independent_and_keeps_unobserved_scopes_false(self):
            for key in ("ufs_reference", "usb_reference", "qce_native_hash", "bwmon_native"):
                self.run[key]["passed"] = False
            child = self.invoke()
            self.assertIs(child["passed"], True)
            self.assertIs(child["verification_completed"], True)
            self.assertIs(child["launch_binding_verified"], True)
            self.assertIs(child["retained_inputs_verified"], True)
            self.assertEqual(child["consumer_physical_hardware_tested"], {"present": False})
            self.assertEqual(child["observation"]["record_count"], 23 + len(self.mdss_plan["modules"]))
            self.assertEqual(child["module_plan"], self.mdss_plan)
            self.assertEqual(child["msm_module_plan"], self.whole)
            for key in (*helper.MDSS_FALSE_FIELDS, "runtime_resume_callback_observed",
                        "runtime_fd_inode_independently_reverified",
                        "runtime_pass_fds_independently_observed",
                        "producer_same_inode_claim_independently_reverified"):
                self.assertIs(child[key], False)
            self.assertIs(self.run["guest_checks_completed"], False)
            self.assertEqual(self.run["error"], "authored strict CPU/L3 rejection")
            for key in ("ufs_reference", "usb_reference", "qce_native_hash", "bwmon_native"):
                self.assertIs(self.run[key]["passed"], False)

        def test_mode_is_typed_and_msm28_cannot_enter_default21_or_native23(self):
            self.assertEqual(helper.native_command_options(False), {})
            self.assertEqual(helper.native_command_options(True),
                             {"native_qce_bwmon": True, "native_qce_smmu_sid": 1426})
            for enabled, mdss in ((True, 1), (True, 0), (False, True)):
                with self.subTest(enabled=enabled, mdss=mdss), self.assertRaises(ValueError):
                    helper.native_command_options(enabled, native_mdss=mdss)
            for keywords in ({}, {"native_qce_bwmon": True},
                             {"native_qce_bwmon": False, "native_mdss": True},
                             {"native_qce_bwmon": True, "native_mdss": 1}):
                with self.subTest(inventory=keywords), self.assertRaises(ValueError):
                    helper.bundle_snapshot(self.out / "icc-bundle", **keywords)
            self.seal()
            for value in (False, 0, 1, None):
                with self.subTest(finish_selector=value):
                    child = helper.finish_mdss_reference(
                        self.call_args, self.report, self.before, self.build, self.launch,
                        self.run, self.common, native_mdss=value)
                    self.assert_rejected(child)
                    self.assertEqual(child["stage"], "shared-inputs")

        def test_metadata_configuration_plan_kernel_and_physical_scope_are_exact(self):
            for target, key, value in (
                    ("before", "native_mdss_configuration", None),
                    ("build", "native_mdss_configuration",
                     {**helper.MDSS_CONFIGURATION, "authored_boot_handoff_awake": 1}),
                    ("run", "native_mdss_configuration",
                     {**helper.MDSS_CONFIGURATION, "physical_handoff_measured": True}),
                    ("before", "native_mdss_plan", {}),
                    ("build", "native_mdss_kernel", {}),
                    ("run", "native_mdss_dt", {}),
                    ("run", "native_mdss_model_sources", {}),
                    ("run", "host_hardware_forwarding", 0),
                    ("run", "physical_hardware_tested", 0),
                    ("run", "guest_kernel_boot_observed", 1)):
                with self.subTest(target=target, key=key):
                    self.reset_records()
                    if value is None:
                        getattr(self, target).pop(key)
                    else:
                        getattr(self, target)[key] = copy.deepcopy(value)
                    self.assert_rejected(self.invoke())
            self.reset_records()
            self.run["physical_hardware_tested"] = False
            self.assertEqual(self.invoke()["consumer_physical_hardware_tested"],
                             {"present": True, "value": False})

        def test_actual_guard_requires_seven_mdss_globals_and_original_seven_roles(self):
            globals_ = (
                "qcom-sm8250-dispcc.enabled-reference=on",
                "qcom-sm8250-dispcc.lucid-status-reference=on",
                "qcom-mdss-gdsc.enabled-reference=on",
                "qcom-sm8250-mdss-ubwc.enabled-reference=on",
                "qcom-sm8250-mdss-rsc.enabled-reference=on",
                "qcom-sm8250-mdss-rsc.boot-handoff-awake=on",
                "qcom-sm8250-dp-host.enabled-reference=on")
            for value in globals_:
                with self.subTest(missing_global=value):
                    self.reset_records()
                    for record in (self.launch, self.run):
                        for field in ("guard_validated_argv", "argv"):
                            position = record[field].index(value)
                            self.assertEqual(record[field][position - 1], "-global")
                            del record[field][position - 1:position + 1]
                    child = self.invoke()
                    self.assert_rejected(child)
                    self.assertEqual(child["stage"], "guard-and-descriptors")
            for fd in (None, True, self.run["qemu_fd"], self.run["launch_fds"]["Image"]):
                with self.subTest(seventh_fd=fd):
                    self.reset_records()
                    for record in (self.launch, self.run):
                        if fd is None:
                            record.pop("usb_model_input_fd")
                        else:
                            record["usb_model_input_fd"] = fd
                    self.assert_rejected(self.invoke())

        def test_dp_global_is_exact_in_configuration_and_guarded_launch(self):
            dp_global = "qcom-sm8250-dp-host.enabled-reference=on"
            self.assertEqual(len(helper.MDSS_GLOBALS), 7)
            self.assertEqual(helper.MDSS_GLOBALS.count(dp_global), 1)
            for target in ("before", "build", "launch-and-run"):
                for mode in ("missing", "off", "duplicate"):
                    with self.subTest(configuration=target, mode=mode):
                        self.reset_records()
                        records = ((self.launch, self.run) if target == "launch-and-run"
                                   else (getattr(self, target),))
                        for record in records:
                            values = record["native_mdss_configuration"]["software_globals"]
                            if mode == "missing":
                                values.remove(dp_global)
                            elif mode == "off":
                                values[values.index(dp_global)] = dp_global.replace("=on", "=off")
                            else:
                                values.append(dp_global)
                        self.assert_rejected(self.invoke())
            for mode in ("off", "duplicate"):
                with self.subTest(argv=mode):
                    self.reset_records()
                    for record in (self.launch, self.run):
                        for field in ("guard_validated_argv", "argv"):
                            values = record[field]
                            if mode == "off":
                                values[values.index(dp_global)] = dp_global.replace("=on", "=off")
                            else:
                                values.extend(("-global", dp_global))
                    child = self.invoke()
                    self.assert_rejected(child)
                    self.assertEqual(child["stage"], "guard-and-descriptors")

        def test_dp_dt_uses_actual_resources_and_preserves_declaration_only_scope(self):
            child = self.invoke()
            self.assertIs(child["passed"], True)
            declaration = child["mdss_dt_contract"]["dp_host"]
            self.assertEqual(declaration["node"],
                             "/soc@0/display-subsystem@ae00000/displayport-controller@ae90000")
            self.assertEqual(declaration["interrupt"], 12)
            self.assertEqual(declaration["clock_ids"], [0, 12, 18, 21, 26])
            self.assertEqual(declaration["power_domain"]["id"], 6)
            self.assertEqual(declaration["model_profile"], "DPH1")
            self.assertEqual(declaration["connector_branch"], "external-displayport")
            self.assertIs(declaration["source_declaration_only"], True)
            for key in ("runtime_observed", "aux_transport_qualified", "native_display_qualified"):
                self.assertIs(declaration[key], False)
            dp = declaration["node"]
            original = copy.deepcopy(self.nodes[dp])
            bad_reg = bytearray(original["reg"])
            bad_reg[12:16] = struct.pack(">I", 0x100)
            for key, value in (
                    ("reg", bytes(bad_reg)),
                    ("interrupt-parent", struct.pack(">I", 101)),  # BAM, not MDSS.
                    ("interrupts", struct.pack(">I", 3)),  # Model child index is not DT IRQ12.
                    ("clocks", struct.pack(">10I", 95, 0, 95, 12, 95, 18, 95, 21, 95, 25)),
                    ("power-domains", struct.pack(">II", 71, 5))):
                with self.subTest(resource=key):
                    self.reset_records()
                    self.nodes[dp][key] = value
                    try:
                        child = self.invoke()
                        self.assert_rejected(child)
                        self.assertEqual(child["stage"], "mdss-inputs")
                    finally:
                        self.nodes[dp] = copy.deepcopy(original)
            self.reset_records()
            panel = dp + "/aux-bus/panel@0"
            self.nodes[dp + "/aux-bus"] = {}
            self.nodes[panel] = {"status": b"disabled\0"}
            try:
                self.assert_rejected(self.invoke())
            finally:
                del self.nodes[panel]
                del self.nodes[dp + "/aux-bus"]
            for key, value in (("model_profile", "DPH2"), ("source_declaration_only", 1),
                               ("runtime_observed", True), ("aux_transport_qualified", True)):
                with self.subTest(claim=key):
                    self.reset_records()
                    for record in (self.build, self.launch, self.run):
                        record["native_mdss_dt"]["dp_host"][key] = value
                    self.assert_rejected(self.invoke())

        def test_dp_four_fixed_sources_are_bound_to_both_original_launch_records(self):
            expected = {
                "hw/display/qcom-sm8250-dp-host.c":
                    "15c3d09602e1221dcd5a08c4da39055d720f1f6be92d63df21153d4db3b1ed30",
                "hw/display/qcom-sm8250-dp-host-core.c":
                    "0867d4e6caca844a3770bd5fd81c2cc5ffeaaa9aa38d44733fe07c9b648f9777",
                "include/hw/display/qcom-sm8250-dp-host.h":
                    "7965ea6e2f0f88647f5dca77568e31ea87142363ccd90054279c89d25bd45eb3",
                "include/hw/display/qcom-sm8250-dp-host-core.h":
                    "a5a1ec75113ee32b46b82587e6b3e557ea701c6840bb5c3e5f3fd956b9d08985",
            }
            self.assertEqual(len(helper.MDSS_MODEL_SOURCES), 8)
            self.assertEqual(helper.MDSS_MODEL_SOURCES[-4:], tuple(expected))
            for path, sha256 in expected.items():
                self.assertEqual(helper.QEMU_FILES[path], sha256)
                self.assertEqual(sources["qemu"]["files"][path]["sha256"], sha256)
                for mode in ("missing", "hash", "bytes"):
                    with self.subTest(source=path, mode=mode):
                        self.reset_records()
                        for record in (self.launch, self.run):
                            claims = record["native_mdss_model_sources"]
                            if mode == "missing":
                                del claims[path]
                            elif mode == "hash":
                                claims[path] = {**claims[path], "sha256": "0" * 64}
                            else:
                                claims[path] = {**claims[path], "bytes": claims[path]["bytes"] + 1}
                        child = self.invoke()
                        self.assert_rejected(child)
                        self.assertEqual(child["stage"], "mdss-inputs")

        def test_dp_source_identity_is_rechecked_after_actual_serial_parsing(self):
            original_snapshot = helper.source_snapshot
            for path in helper.MDSS_MODEL_SOURCES[-4:]:
                with self.subTest(source=path):
                    self.reset_records()
                    observed = []
                    def snapshot_then_change_metadata(args):
                        actual = original_snapshot(args)
                        observed.append(copy.deepcopy(actual))
                        if len(observed) == 2:
                            # Model a changed final source observation after
                            # taking the real snapshot; never edit source files.
                            actual = copy.deepcopy(actual)
                            actual["qemu"]["files"][path]["sha256"] = "0" * 64
                        return actual
                    with patch.object(helper, "source_snapshot", side_effect=snapshot_then_change_metadata):
                        child = self.invoke()
                    self.assertEqual(observed, [sources, sources])
                    self.assert_rejected(child)
                    self.assertEqual(child["stage"], "retention")
                    self.assertIs(child["observation"]["checks_passed"], True)
                    self.assertEqual(child["error"]["message"], "Final MDSS source identity changed")

        def test_real_mmcx_parent_and_builtin_module_binding_are_not_replaced(self):
            node = "/soc@0/clock-controller@af00000"
            original = copy.deepcopy(self.nodes[node])
            for key, value in (("power-domains", struct.pack(">II", 71, 5)),
                               ("required-opps", struct.pack(">I", 99))):
                with self.subTest(key=key):
                    self.reset_records()
                    self.nodes[node][key] = value
                    try:
                        self.assert_rejected(self.invoke())
                    finally:
                        self.nodes[node] = copy.deepcopy(original)
            for role, key, value in (
                    ("mdss", "driver", "/sys/bus/platform/drivers/msm-dpu"),
                    ("mdss", "module", "/sys/module/drm"),
                    ("dispcc", "module", "/sys/module/dispcc_sm8250")):
                with self.subTest(role=role, key=key):
                    self.reset_records()
                    self.serial = fixtures.edit_record(
                        self.serial, "identity", {"role": role, "key": key}, value=value)
                    self.producer_observe()
                    self.assert_rejected(self.invoke())
                    self.serial = fixtures.serial_fixture(self.usb_plan, self.plan, self.whole,
                                                          self.mdss_plan, self.pin, self.probe)
                    self.serial += fixtures.usb.cpu.ufs_serial_fixture()

        def test_original_header_extra_module_probe_and_serial_bytes_are_bound(self):
            for relative in ("inputs/native-mdss-plan.h", "inputs/" + helper.NATIVE_PROBE,
                             "inputs/icc-bundle/modules/msm.ko", "guest/serial.log"):
                with self.subTest(relative=relative):
                    self.reset_records()
                    path = self.out / relative
                    raw = path.read_bytes()
                    path.write_bytes(raw + b"\n")
                    try:
                        self.assert_rejected(self.invoke())
                    finally:
                        path.write_bytes(raw)
            self.reset_records()
            self.run["observation_snapshot_identities"]["serial"]["sha256"] = "0" * 64
            self.assert_rejected(self.invoke())

        def test_tty_original_snapshot_and_mdss_predecessor_order_are_distinct_checks(self):
            original = self.serial
            self.serial = b"".join(b"[   13.250000] " + line + b"\r\n"
                                   for line in original.splitlines())
            self.producer_observe()
            child = self.invoke()
            self.assertIs(child["passed"], True)
            self.assertEqual(child["serial"], helper.observation(self.serial))
            self.assertNotEqual(child["serial"]["sha256"], helper.raw_identity(original)["sha256"])
            self.serial = original
            variants = []
            rows = original.splitlines(keepends=True)
            selected = [line for line in rows if line.startswith(b"TB371FC_NATIVE_MDSS_V1 ")]
            prior = [line for line in rows if not line.startswith(b"TB371FC_NATIVE_MDSS_V1 ")]
            variants.append(b"".join(selected + prior))
            variants.append(fixtures.edit_record(original, "window", started_ns=199))
            variants.append(fixtures.edit_record(original, "module", {"index": 0}, open_rc="-0"))
            for raw in variants:
                with self.subTest(serial=helper.raw_identity(raw)):
                    self.reset_records()
                    self.serial = raw
                    self.producer_observe()
                    self.assert_rejected(self.invoke())
            self.serial = original

        def test_module_provider_and_pm_failures_retain_real_results_without_promotion(self):
            original = self.serial
            msm_index = next(index for index, row in enumerate(self.mdss_plan["modules"])
                             if row["name"] == "msm")
            variants = (
                ("module", fixtures.no_pm(fixtures.edit_record(
                    original, "module", {"index": msm_index}, load_rc=-8))),
                ("provider", fixtures.no_pm(fixtures.edit_record(
                    original, "provider", {"role": "mdss"}, rc=0, owner_rc=-125))),
                ("request", fixtures.edit_record(original, "power_write",
                                                 {"phase": "request"}, write_rc=-5)),
                ("restore", fixtures.edit_record(original, "power_write",
                                                 {"phase": "restore"}, write_rc=-5)),
            )
            for name, raw in variants:
                with self.subTest(failure=name):
                    self.reset_records()
                    self.serial = raw + b"[   14.000000] msm-dpu: authored child failure retained\n"
                    self.producer_observe()
                    child = self.invoke()
                    self.assertIs(child["passed"], False)
                    self.assertIs(child["verification_completed"], True)
                    self.assertIs(child["retained_inputs_verified"], True)
                    self.assertIs(child["producer_child_matches_original"], True)
                    self.assertIs(child["observation"]["child_driver_success_inferred"], False)
                    self.assertIs(child["runtime_resume_callback_observed"], False)
                    if name == "request":
                        self.assertTrue(child["observation"]["power"]["original_control_restored"])
                        self.assertEqual(child["observation"]["power"]["restore"]["attempted"], 1)
                    if name == "restore":
                        self.assertTrue(child["observation"]["power"]["requested_on_and_active_observed"])
                        self.assertFalse(child["observation"]["power"]["original_control_restored"])
            self.serial = original

        def test_final_retention_detects_header_inode_partial_input_and_serial_change(self):
            original_parser = consumer.validate_native_mdss_log
            targets = (self.inputs / "native-mdss-plan.h", self.common_path,
                       self.inputs / "icc-bundle/modules/mdt_loader.ko", self.serial_path)
            for target in targets:
                with self.subTest(target=target.name):
                    self.reset_records()
                    raw = target.read_bytes()
                    mode = target.stat().st_mode & 0o777
                    def parse_then_replace(*positional, **keywords):
                        actual = original_parser(*positional, **keywords)
                        if target.name == "native-mdss-plan.h":
                            inode = target.stat().st_ino
                            replacement = target.with_name(target.name + ".replacement")
                            replacement.write_bytes(raw)
                            replacement.chmod(mode)
                            os.replace(replacement, target)
                            self.assertNotEqual(target.stat().st_ino, inode)
                        else:
                            target.write_bytes(raw + b"changed")
                        return actual
                    try:
                        with patch.object(consumer, "validate_native_mdss_log", side_effect=parse_then_replace):
                            child = self.invoke()
                        self.assert_rejected(child)
                        self.assertEqual(child["stage"], "retention")
                    finally:
                        target.write_bytes(raw)
                        target.chmod(mode)

        def test_mdss_producer_claims_do_not_borrow_ufs_usb_qce_or_bwmon_passes(self):
            for value in (False, 1):
                with self.subTest(retention=value):
                    self.reset_records()
                    self.run["mdss_native"]["retained_inputs_verified"] = value
                    child = self.invoke()
                    self.assertIs(child["passed"], False)
                    self.assertIs(child["verification_completed"], True)
                    self.assertEqual(child["error"]["message"], "Original retained MDSS child differs")
            self.reset_records()
            self.run["mdss_native"]["passed"] = False
            self.seal()
            for kind in ("ufs", "usb"):
                with self.subTest(independent=kind):
                    child = getattr(helper, "finish_" + kind + "_reference")(
                        self.call_args, self.report, self.before, self.build, self.launch, self.run,
                        self.common, usb_model_inputs=True, native_qce_bwmon=True, native_mdss=True)
                    self.assertIs(child["passed"], True)
            children = helper.finish_native_references(
                self.call_args, self.report, self.before, self.build, self.launch, self.run,
                self.common, native_mdss=True)
            self.assertTrue(all(child["passed"] is True for child in children.values()))
            self.assertIs(self.run["mdss_native"]["passed"], False)
            self.assertIs(self.run["guest_checks_completed"], False)

        def test_prepare_reads_exact35_leaves_and_derives_same_plans_without_compiling(self):
            # A small authored ZIP replaces only delivery bytes/metadata. Actual
            # bundle, kernel, graph and header readers remain the production code.
            import zipfile
            for include_all, manifest_matches in ((True, True), (False, True), (True, False)):
                with self.subTest(complete_cohort=include_all, manifest_pin=manifest_matches):
                    case = self.out / f"prepare-{include_all}-{manifest_matches}"
                    case.mkdir()
                    archive_path = case / "bundle.zip"
                    with zipfile.ZipFile(archive_path, "x") as archive:
                        for name, raw in self.payload.items():
                            if include_all or name != "modules/msm.ko":
                                archive.writestr(name, raw)
                    archive_id = helper.identity(archive_path)
                    metadata = {
                        "id": helper.BUNDLE_ARTIFACT_ID,
                        "name": f"tb371fc-icc-kernel-{helper.BUNDLE_RUN_ID}-1",
                        "size_in_bytes": archive_id["bytes"], "digest": "sha256:" + archive_id["sha256"],
                        "expired": False, "workflow_run": {
                            "id": helper.BUNDLE_RUN_ID, "head_sha": helper.BUNDLE_HEAD_COMMIT}}
                    run = {"id": helper.BUNDLE_RUN_ID, "head_sha": helper.BUNDLE_HEAD_COMMIT,
                           "run_attempt": 1, "event": helper.BUNDLE_EVENT,
                           "status": "completed", "conclusion": "success",
                           "repository": {"full_name": "cyjin-yl/TB371FC-6.12", "private": False}}
                    repository = {"full_name": "cyjin-yl/TB371FC-6.12", "private": False,
                                  "visibility": "public"}
                    for name, data in (("metadata.json", metadata), ("run.json", run),
                                       ("repository.json", repository)):
                        helper.write_json(case / name, data)
                    call = SimpleNamespace(linux_repo=args.linux_repo, bundle_archive=archive_path,
                        bundle_metadata=case / "metadata.json", bundle_run_metadata=case / "run.json",
                        bundle_repository_metadata=case / "repository.json")
                    selected = case / "out"; selected.mkdir()
                    observed = {}
                    helper.READ_SNAPSHOTS.clear()
                    manifest_id = helper.raw_identity(self.payload["bundle.json"])
                    if not manifest_matches:
                        manifest_id = {**manifest_id, "sha256": "0" * 64}
                    with patch.object(helper, "BUNDLE_ZIP_ID", archive_id), \
                            patch.object(helper, "MDSS_BUNDLE_MANIFEST_ID", manifest_id):
                        if include_all and manifest_matches:
                            summary = helper.prepare_bundle(call, selected, observed, native_mdss=True)
                            self.assertEqual(summary, self.bundle)
                            self.assertEqual(len(observed["bundle_leaves"]), 35)
                            self.assertEqual(summary["new_signed_module_count"], 28)
                            self.assertEqual(observed["native_mdss_plan"], self.mdss_plan)
                            self.assertEqual(observed["native_mdss_kernel"], self.mdss_kernel)
                            self.assertEqual(observed["usb_module_header"],
                                             helper.raw_identity(self.usb_header))
                            self.assertNotIn("native_mdss_header", observed)
                        else:
                            error = ("ICC ZIP member count differs" if not include_all else
                                     "MSM28 manifest identity differs")
                            with self.assertRaisesRegex(ValueError, error):
                                helper.prepare_bundle(call, selected, observed, native_mdss=True)

        def test_whole_finish_retains_independent_mdss_before_strict_l3_rejection(self):
            # Authored successful preparation metadata is not an artifact run.
            # The real finish function must still keep the strict total failure.
            self.call_args.native_mdss = True
            common = {
                "schema": "tb371fc-cpufreq-artifact-runtime-ci-v1",
                "workflow_event": "push", "workflow_ref": helper.BRANCH_REF,
                "workflow_repository": "cyjin-yl/qemu-tb371fc",
                **{key: self.report[key] for key in (
                    "orchestrator", "workflow_commit", "workflow_run_id", "workflow_run_attempt")}}
            self.report.update(common)
            self.before.update(common, phase="prepare", passed=True,
                               component_execution_repeated=False, guest_executed=False)
            self.before["component_verification"] = {
                name: {"check_count": count, "verdict": True} for name, _, count, _ in helper.COMPONENTS}
            self.before["usb_component_verification"] = {
                "check_count": 48, "verdict": True, "component_execution_repeated": False,
                "native_kernel_probe_observed": False, "physical_usb_attested": False}
            self.before["native_component_verification"] = {
                "qce": {"policy": "QN01", "checks": 40, "children": 54, "migrations": 14,
                        "exit0": 36, "exit1": 18, "verdict": True},
                "bwmon": {"profile_marker": 2, "checks": 11, "verdict": True, "traffic_accounted": False},
                "component_execution_repeated": False, "native_kernel_probe_observed": False,
                "physical_hardware_tested": False, "qemu": helper.ELF_ID}
            self.before["mdss_component_verification"] = {
                "checks": 3, "processes": 2, "stages_per_process": 7, "verdict": True,
                "component_execution_repeated": False, "native_kernel_probe_observed": False,
                "authored_handoff_only": True, "physical_hardware_tested": False, "qemu": helper.ELF_ID}
            for name, constant, key in (("qemu-original.zip", "ZIP_ID", "archive"),
                                         ("bundle-original.zip", "BUNDLE_ZIP_ID", "bundle_archive")):
                path = self.out / name; path.write_bytes(b"owned preparation identity only")
                ident = helper.identity(path)
                self.before[key] = {"path": str(path), **ident}
                self.stack.enter_context(patch.object(helper, constant, ident))
            self.before["selected_members"] = []
            shutil.copyfile(self.executable, self.out / "qemu-system-aarch64")
            self.build["inputs"] = {
                "old_modules_reused": 0, "new_signed_modules": 28,
                "new_kernel": self.bundle["public_files"]["Image"],
                "init_source": sources["linux"]["files"][helper.LINUX_PREFIX + "mm8013_ktz_consumer_init.c"]}
            self.build["cpufreq_dt_sources"] = {"authored_full_dt_decoder": helper.raw_identity(b"owned DT")}
            self.capture_inputs()
            self.seal()
            with self.assertRaisesRegex(ValueError, "Pre/post-launch flags differ"):
                helper.finish(self.call_args, self.report)
            for key in ("ufs_reference", "usb_reference", "qce_native_hash", "bwmon_native", "mdss_native"):
                self.assertIs(self.report[key]["passed"], True, self.report[key])
            self.assertIs(self.run["guest_checks_completed"], False)
            self.assertEqual(self.run["error"], "authored strict CPU/L3 rejection")

        def enable_qfprom_word(self):
            value = helper.NATIVE_QFPROM_WORD
            selected = consumer.native_qfprom_word_configuration(value, helper.PROFILE, native_mdss=True)
            observed = helper.read_native_qfprom_word_sources(self.call_args.qemu_source)
            identities = {name: row["identity"] for name, row in observed.items()}
            self.assertEqual(identities, helper.NATIVE_QFPROM_WORD_SOURCE_IDS)
            for record in (self.before, self.build, self.launch, self.run):
                record["native_qfprom_word_reference"] = copy.deepcopy(selected)
            for record in (self.before, self.launch, self.run):
                record["native_qfprom_word_reference_sources"] = copy.deepcopy(identities)
            self.before["native_qfprom_word_reference_retention"] = {"verified": True, "source_count": 4}
            capture = consumer.native_qfprom_word_capture(self.call_args.qemu_source)
            self.assertTrue(consumer.retain_native_qfprom_word(self.run, self.call_args.qemu_source, capture))
            self.assertNotIn("native_qfprom_word_reference_sources", self.build)
            self.assertNotIn("native_qfprom_word_reference_retention", self.launch)
            paths = {name: self.out / "guest/launch-artifacts" / name for name in self.run["launch_fds"]}
            expected = consumer.command(
                self.executable, self.out / "guest/launch-artifacts", artifact_paths=paths,
                profile=helper.PROFILE, pdc_trace=self.out / "guest/pdc-mmio.log",
                tsens_configuration=helper.CONFIGURATION,
                ufs_disk=self.out / "guest/ufs-reference-lun0.raw", usb_reference=True,
                usb_model_input=self.out / helper.USB_MODEL_INPUT_PATHS[1],
                native_qce_bwmon=True, native_qce_smmu_sid=helper.NATIVE_SID, native_mdss=True,
                native_qfprom_word_reference=value)
            guard.validate_command(expected)
            bound = consumer.bind_command_descriptors(
                expected, {"path": self.executable, "fd": self.run["qemu_fd"]},
                {name: {"path": paths[name], "fd": fd} for name, fd in self.run["launch_fds"].items()})
            bound = consumer.bind_ufs_fixture_descriptor(
                bound, {"path": self.out / "guest/ufs-reference-lun0.raw", "fd": self.run["ufs_fixture_fd"]})
            bound = consumer.bind_usb_model_input_descriptor(
                bound, {"path": self.out / helper.USB_MODEL_INPUT_PATHS[1],
                        "fd": self.run["usb_model_input_fd"]})
            for record in (self.launch, self.run):
                record["guard_validated_argv"], record["argv"] = list(expected), list(bound)
            self.call_args.native_mdss = True
            self.call_args.native_qfprom_word_reference = value
            self.capture_inputs()
            return selected

        def invoke_word_children(self, *, selected=True, kinds=("ufs", "usb", "native", "mdss")):
            self.seal()
            previous = copy.deepcopy((self.report, self.run))
            options = {"native_mdss": True,
                       "native_qfprom_word_reference": helper.NATIVE_QFPROM_WORD if selected else None}
            children = {}
            for kind in kinds:
                if kind == "native":
                    children.update(helper.finish_native_references(
                        self.call_args, self.report, self.before, self.build, self.launch, self.run,
                        self.common, **options))
                else:
                    function = getattr(helper, "finish_" + kind + "_reference")
                    extra = {"usb_model_inputs": True, "native_qce_bwmon": True} if kind in ("ufs", "usb") else {}
                    children[kind] = function(
                        self.call_args, self.report, self.before, self.build, self.launch, self.run,
                        self.common, **extra, **options)
            self.assertEqual((self.report, self.run), previous)
            return children

        @contextlib.contextmanager
        def owned_word_sources(self):
            # Copy only public reviewed bytes to owned files so mutations never
            # touch the checked-out source. Source Git identity and module import
            # dispatch keep their existing explicit authored-fixture boundary.
            original_root = self.call_args.qemu_source
            root = self.out / "owned-qfprom-sources"
            for name, expected in helper.NATIVE_QFPROM_WORD_SOURCE_IDS.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(helper.regular_read(original_root / name, expected["bytes"]))
            original_snapshot, original_import = helper.source_snapshot, helper.import_pinned_module
            def snapshot(call):
                values = dict(vars(call))
                values["qemu_source"] = original_root
                return original_snapshot(SimpleNamespace(**values))
            def imported(name, path):
                if Path(path) == root / "tb371fc/scripts/model_only.py":
                    return guard
                return original_import(name, path)
            self.call_args.qemu_source = root
            try:
                with patch.object(helper, "source_snapshot", side_effect=snapshot), \
                        patch.object(helper, "import_pinned_module", side_effect=imported):
                    yield root
            finally:
                self.call_args.qemu_source = original_root

        def test_qfprom_default_off_and_exact_selector_keep_old_outputs(self):
            for record in (self.before, self.build, self.launch, self.run):
                self.assertFalse(set(helper.NATIVE_QFPROM_WORD_FIELDS) & set(record))
            original = self.invoke()
            self.assertTrue(original["passed"])
            self.assertNotIn("native_qfprom_word_reference_inputs", original)
            self.assertNotIn("native_qfprom_word_reference_retention_verified", original)
            self.assertEqual(helper.native_qfprom_word_options(None, native_mdss=True), {})
            for value in (False, True, 0, 0x40000000, "0X40000000", "0x00000000",
                          "0x40000000 ", "0x40000000,qfprom-gpu-speed-bin-byte=0x40"):
                with self.subTest(selector=value), self.assertRaises(ValueError):
                    helper.native_qfprom_word_options(value, native_mdss=True)
            with self.assertRaises(ValueError):
                helper.native_qfprom_word_options(helper.NATIVE_QFPROM_WORD, native_mdss=False)
            for key in helper.NATIVE_QFPROM_WORD_FIELDS:
                with self.subTest(unselected_key=key):
                    self.reset_records()
                    self.build[key] = {}
                    for child in self.invoke_word_children(selected=False).values():
                        self.assert_rejected(child)

        def test_qfprom_selection_binds_all_five_children_without_new_fds(self):
            old_fds = copy.deepcopy({key: self.run[key] for key in
                ("launch_fds", "qemu_fd", "ufs_fixture_fd", "usb_model_input_fd")})
            selected = self.enable_qfprom_word()
            children = self.invoke_word_children()
            self.assertEqual(set(children), {"ufs", "usb", "qce_native_hash", "bwmon_native", "mdss"})
            self.assertEqual({key: self.run[key] for key in old_fds}, old_fds)
            inherited = {self.run["qemu_fd"], self.run["ufs_fixture_fd"], self.run["usb_model_input_fd"],
                         *self.run["launch_fds"].values()}
            self.assertEqual(len(inherited), 7)
            for child in children.values():
                self.assertTrue(child["passed"], child)
                self.assertTrue(child["native_qfprom_word_reference_retention_verified"])
                observed = child["native_qfprom_word_reference_inputs"]
                self.assertEqual(observed["configuration"], selected)
                self.assertEqual(observed["source_identities"], helper.NATIVE_QFPROM_WORD_SOURCE_IDS)
                self.assertEqual(observed["producer_retention"], {"verified": True, "source_count": 4})
                self.assertTrue(observed["current_named_files_independently_reread"])
                self.assertFalse(observed["runtime_fd_inode_independently_reverified"])
                self.assertFalse(observed["producer_same_inode_claim_independently_reverified"])
                for key in helper.NATIVE_QFPROM_WORD_FALSE_FIELDS:
                    self.assertIs(observed[key], False)
            self.assertEqual(selected["decoded_named_cell_value"], 2)
            self.assertEqual(selected["known_field_mask"], "0xe0000000")
            self.assertEqual(selected["synthetic_zero_mask"], "0x1fffffff")
            self.assertEqual(selected["historical_policy_status"], "draft_for_review_not_a_native_run_selection")
            self.assertIs(selected["historical_policy_native_value_selected"], False)
            self.assertFalse(self.run["guest_checks_completed"])

        def test_qfprom_all_children_reject_missing_changed_and_unearned_metadata(self):
            variants = (
                ("prepare", "missing"), ("build", "missing"), ("launch", "missing"), ("run", "missing"),
                ("build", "word"), ("launch", "mask"), ("run", "physical"),
                ("prepare", "source"), ("launch", "source"), ("run", "source"),
                ("build", "runtime-source"), ("build", "retention"), ("launch", "retention"),
                ("prepare", "retention-false"), ("run", "retention-false"),
                ("run", "retention-int"), ("run", "count-bool"),
            )
            for label, mutation in variants:
                with self.subTest(record=label, mutation=mutation):
                    self.reset_records()
                    self.enable_qfprom_word()
                    record = {"prepare": self.before, "build": self.build,
                              "launch": self.launch, "run": self.run}[label]
                    if mutation == "missing":
                        del record["native_qfprom_word_reference"]
                    elif mutation in ("word", "mask", "physical"):
                        key, value = {"word": ("word_literal", "0x00000000"),
                                      "mask": ("unknown_physical_mask", "0x00000000"),
                                      "physical": ("physical_word_observed", True)}[mutation]
                        record["native_qfprom_word_reference"][key] = value
                    elif mutation == "source":
                        del record["native_qfprom_word_reference_sources"][
                            "tb371fc/docs/qfprom-gpu-physical-observation-20261129.json"]
                    elif mutation == "runtime-source":
                        record["native_qfprom_word_reference_sources"] = copy.deepcopy(helper.NATIVE_QFPROM_WORD_SOURCE_IDS)
                    elif mutation == "retention":
                        record["native_qfprom_word_reference_retention"] = {"verified": True, "source_count": 4}
                    else:
                        key, value = {"retention-false": ("verified", False),
                                      "retention-int": ("verified", 1), "count-bool": ("source_count", True)}[mutation]
                        record["native_qfprom_word_reference_retention"][key] = value
                    self.capture_inputs()
                    for child in self.invoke_word_children().values():
                        self.assert_rejected(child)
                        self.assertNotIn("native_qfprom_word_reference_retention_verified", child)

        def test_qfprom_actual_command_rejects_word_duplicates_and_legacy_modes(self):
            for suffix in (
                    ",qfprom-gpu-speed-bin-byte=0x40", ",qfprom-gpu-isense-slope-word=0x207f949f",
                    ",qfprom-gpu-speed-bin-word=0x40000000", ",qfprom-gpu-enabled=on"):
                with self.subTest(extra_machine_property=suffix):
                    self.reset_records()
                    self.enable_qfprom_word()
                    for record in (self.launch, self.run):
                        for key in ("guard_validated_argv", "argv"):
                            command = record[key]
                            command[command.index("-machine") + 1] += suffix
                    for child in self.invoke_word_children().values():
                        self.assert_rejected(child)
                        self.assertEqual(child["stage"], "guard-and-descriptors")
            self.reset_records()
            self.enable_qfprom_word()
            for record in (self.launch, self.run):
                for key in ("guard_validated_argv", "argv"):
                    command = record[key]
                    index = command.index("-machine") + 1
                    command[index] = command[index].replace("qfprom-gpu-speed-bin-word=0x40000000",
                                                            "qfprom-gpu-speed-bin-word=0x00000000")
            for child in self.invoke_word_children().values():
                self.assert_rejected(child)
                self.assertEqual(child["stage"], "guard-and-descriptors")

        def test_qfprom_all_children_reject_missing_or_changed_current_source_bytes(self):
            with self.owned_word_sources() as root:
                for name in helper.NATIVE_QFPROM_WORD_SOURCE_IDS:
                    for mode in ("missing", "changed"):
                        with self.subTest(source=name, mode=mode):
                            self.reset_records()
                            self.enable_qfprom_word()
                            path = root / name
                            original = path.read_bytes()
                            if mode == "missing":
                                path.unlink()
                            else:
                                path.write_bytes(bytes([original[0] ^ 1]) + original[1:])
                            try:
                                for child in self.invoke_word_children().values():
                                    self.assert_rejected(child)
                                    self.assertEqual(child["stage"], "shared-inputs")
                            finally:
                                path.write_bytes(original)

        def test_qfprom_each_finish_rechecks_source_inode_and_bytes_after_serial(self):
            parsers = {"ufs": "validate_ufs_reference_log", "usb": "validate_usb_reference_log",
                       "native": "validate_native_qbw_log", "mdss": "validate_native_mdss_log"}
            with self.owned_word_sources() as root:
                path = root / "tb371fc/docs/qfprom-gpu-physical-observation-20261129.json"
                original_bytes = path.read_bytes()
                for kind, parser_name in parsers.items():
                    for mode in ("changed", "replacement"):
                        with self.subTest(child=kind, mutation=mode):
                            self.reset_records()
                            self.enable_qfprom_word()
                            actual_parser, calls = getattr(consumer, parser_name), []
                            def after_real_parser(*positional, **keywords):
                                result = actual_parser(*positional, **keywords)
                                calls.append(True)
                                if mode == "changed":
                                    path.write_bytes(bytes([original_bytes[0] ^ 1]) + original_bytes[1:])
                                else:
                                    replacement = path.with_suffix(".replacement")
                                    replacement.write_bytes(original_bytes)
                                    replacement.replace(path)
                                return result
                            try:
                                with patch.object(consumer, parser_name, side_effect=after_real_parser):
                                    children = self.invoke_word_children(kinds=(kind,))
                                self.assertEqual(calls, [True])
                                for child in children.values():
                                    self.assert_rejected(child)
                                    self.assertEqual(child["stage"], "retention")
                                    self.assertIn("native_qfprom_word_reference_inputs", child)
                                    self.assertNotIn("native_qfprom_word_reference_retention_verified", child)
                            finally:
                                path.write_bytes(original_bytes)

        def test_qfprom_whole_finish_keeps_the_original_strict_failure(self):
            self.enable_qfprom_word()
            # Reuse the existing whole-finish fixture verbatim: this still calls
            # real finish, all five children, and its unchanged strict flag gate.
            self.test_whole_finish_retains_independent_mdss_before_strict_l3_rejection()
            for key in ("ufs_reference", "usb_reference", "qce_native_hash", "bwmon_native", "mdss_native"):
                self.assertIs(self.report[key]["native_qfprom_word_reference_retention_verified"], True)
            self.assertIs(self.report["passed"], False)
            self.assertEqual(self.run["error"], "authored strict CPU/L3 rejection")


        def enable_l3_diagnostic(self):
            # Reuse the reviewed Linux declaration fixture. These owned bytes
            # are not #115 artifacts or producer private preflight receipts.
            self.plain_payload = copy.deepcopy(self.payload)
            bundle_root = self.out / "icc-bundle"
            record = json.loads((bundle_root / "bundle.json").read_bytes())
            diagnostic_fixtures.select_diagnostic(record)
            self.pin = fixtures.hash22.save_record(bundle_root, record)
            self.bundle, self.payload = consumer.read_cpufreq_bundle(
                bundle_root, self.pin, msm_inputs=True, l3_icc_diagnostic_inputs=True)
            self.usb_plan = consumer.usb_module_plan(
                record, native_qce_bwmon=True, native_mdss=True, l3_icc_diagnostic_inputs=True)
            self.plan = consumer.native_qbw_plan(
                record, self.usb_plan, native_mdss=True, l3_icc_diagnostic_inputs=True)
            self.whole = consumer.msm_module_plan(record, l3_icc_diagnostic_inputs=True)
            self.mdss_plan = consumer.native_mdss_plan(
                record, self.usb_plan, self.plan, l3_icc_diagnostic_inputs=True)
            self.assertEqual(self.whole["selected_module_count"], 9)
            self.bundle.update(usb_module_plan=self.usb_plan, native_qce_bwmon_plan=self.plan,
                               native_mdss_plan=self.mdss_plan)
            shutil.copyfile(bundle_root / "bundle.json", self.inputs / "icc-bundle/bundle.json")
            self.usb_header = consumer.usb_module_header(
                self.usb_plan, self.pin, native_qce_bwmon=True, native_mdss=True)
            self.native_header = consumer.native_qbw_header(
                self.plan, self.usb_plan, self.pin, self.probe, native_mdss=True)
            self.mdss_header = consumer.native_mdss_header(
                self.mdss_plan, self.whole, self.usb_plan, self.plan, self.pin, self.probe)
            for name, raw in (("usb-module-plan.h", self.usb_header),
                              ("native-qce-bwmon-plan.h", self.native_header),
                              ("native-mdss-plan.h", self.mdss_header)):
                (self.inputs / name).write_bytes(raw)
            headers = {"usb_module_header": self.usb_header,
                       "native_qce_bwmon_header": self.native_header,
                       "native_mdss_header": self.mdss_header}
            for target in (self.before, self.build, self.launch, self.run):
                target["icc_kernel_bundle"] = copy.deepcopy(self.bundle)
                target["usb_module_plan"] = copy.deepcopy(self.usb_plan)
                target["native_qce_bwmon_plan"] = copy.deepcopy(self.plan)
                target["native_mdss_plan"] = copy.deepcopy(self.mdss_plan)
                for key, raw in headers.items():
                    if key in target:
                        target[key] = helper.raw_identity(raw)
            self.before["bundle_leaves"] = helper.bundle_snapshot(
                bundle_root, native_qce_bwmon=True, native_mdss=True)
            # Substitute only the two external identities for these authored
            # bytes; real admission, graph, headers and retention still run.
            self.stack.enter_context(patch.object(
                helper, "MDSS_BUNDLE_MANIFEST_ID", helper.raw_identity(self.payload["bundle.json"])))
            self.stack.enter_context(patch.object(
                helper, "L3_DIAGNOSTIC_MSM_PLAN_SHA256", self.whole["sha256"]))
            self.serial = fixtures.serial_fixture(self.usb_plan, self.plan, self.whole,
                                                  self.mdss_plan, self.pin, self.probe)
            self.serial += fixtures.usb.cpu.ufs_serial_fixture()
            self.call_args.l3_icc_diagnostic_inputs = True
            self.capture_inputs()
            self.producer_observe()
            self.original_records = copy.deepcopy((self.before, self.build, self.launch, self.run))

        def invoke_diagnostic_children(self, *, enabled=True, kinds=("ufs", "usb", "native", "mdss")):
            self.seal()
            previous = copy.deepcopy((self.report, self.run))
            options = {"native_mdss": True, "l3_icc_diagnostic_inputs": enabled,
                       "native_qfprom_word_reference":
                           getattr(self.call_args, "native_qfprom_word_reference", None)}
            children = {}
            for kind in kinds:
                if kind == "native":
                    children.update(helper.finish_native_references(
                        self.call_args, self.report, self.before, self.build, self.launch, self.run,
                        self.common, **options))
                else:
                    function = getattr(helper, "finish_" + kind + "_reference")
                    extra = {"usb_model_inputs": True, "native_qce_bwmon": True} if kind in ("ufs", "usb") else {}
                    children[kind] = function(
                        self.call_args, self.report, self.before, self.build, self.launch, self.run,
                        self.common, **extra, **options)
            self.assertEqual((self.report, self.run), previous)
            return children

        def test_l3_default_absent_bundle_containers_and_no_new_reads(self):
            records = ({}, {"icc_kernel_bundle": None}, {"icc_kernel_bundle": []}, {})
            with patch.object(helper, "regular_read", side_effect=AssertionError("unexpected read")), \
                    patch.object(helper, "identity", side_effect=AssertionError("unexpected identity read")), \
                    patch.object(consumer, "check_native_qbw_payloads",
                                 side_effect=AssertionError("unexpected payload read")):
                self.assertIsNone(helper.verify_l3_icc_diagnostic_inputs(
                    consumer, self.out, *records))
                self.assertEqual(helper.l3_icc_diagnostic_options(False), {})
                self.assertEqual(helper.l3_icc_diagnostic_options(True, native_mdss=True),
                                 {"l3_icc_diagnostic_inputs": True})
                for value in (None, 0, 1, "true"):
                    with self.subTest(selector=value), self.assertRaises(ValueError):
                        helper.verify_l3_icc_diagnostic_inputs(
                            consumer, self.out, *records, native_mdss=True,
                            l3_icc_diagnostic_inputs=value)
                with self.assertRaises(ValueError):
                    helper.verify_l3_icc_diagnostic_inputs(
                        consumer, self.out, *records, l3_icc_diagnostic_inputs=True)
                for index in range(4):
                    for nested in (False, True):
                        with self.subTest(record=index, nested=nested):
                            bad = list(copy.deepcopy(records))
                            bad[index] = ({"icc_kernel_bundle": {"l3_icc_diagnostic_inputs": False}}
                                          if nested else {"l3_icc_diagnostic_inputs": {}})
                            with self.assertRaisesRegex(ValueError, "requires its explicit selector"):
                                helper.verify_l3_icc_diagnostic_inputs(
                                    consumer, self.out, *bad)


        def prepare_owned_diagnostic_payload(self, payload, label, *, enabled=True, plan_pin=None):
            # Download/metadata are authored bytes. All ZIP inventory, manifest,
            # consumer admission and plan/header functions below remain real.
            import zipfile
            case = self.out / ("l3-prepare-" + label)
            case.mkdir()
            archive_path = case / "bundle.zip"
            with zipfile.ZipFile(archive_path, "x") as archive:
                for name, raw in payload.items():
                    archive.writestr(name, raw)
            archive_id = helper.identity(archive_path)
            metadata = {
                "id": helper.BUNDLE_ARTIFACT_ID,
                "name": f"tb371fc-icc-kernel-{helper.BUNDLE_RUN_ID}-1",
                "size_in_bytes": archive_id["bytes"], "digest": "sha256:" + archive_id["sha256"],
                "expired": False, "workflow_run": {
                    "id": helper.BUNDLE_RUN_ID, "head_sha": helper.BUNDLE_HEAD_COMMIT}}
            run = {"id": helper.BUNDLE_RUN_ID, "head_sha": helper.BUNDLE_HEAD_COMMIT,
                   "run_attempt": 1, "event": helper.BUNDLE_EVENT,
                   "status": "completed", "conclusion": "success",
                   "repository": {"full_name": "cyjin-yl/TB371FC-6.12", "private": False}}
            repository = {"full_name": "cyjin-yl/TB371FC-6.12", "private": False,
                          "visibility": "public"}
            for name, data in (("metadata.json", metadata), ("run.json", run),
                               ("repository.json", repository)):
                helper.write_json(case / name, data)
            call = SimpleNamespace(linux_repo=args.linux_repo, bundle_archive=archive_path,
                bundle_metadata=case / "metadata.json", bundle_run_metadata=case / "run.json",
                bundle_repository_metadata=case / "repository.json")
            destination = case / "out"; destination.mkdir()
            observed = {}
            helper.READ_SNAPSHOTS.clear()
            with patch.object(helper, "BUNDLE_ZIP_ID", archive_id), \
                    patch.object(helper, "MDSS_BUNDLE_MANIFEST_ID",
                                 helper.raw_identity(payload["bundle.json"])), \
                    patch.object(helper, "L3_DIAGNOSTIC_MSM_PLAN_SHA256",
                                 self.whole["sha256"] if plan_pin is None else plan_pin):
                summary = helper.prepare_bundle(
                    call, destination, observed, native_mdss=True, l3_icc_diagnostic_inputs=enabled)
            return summary, observed

        def test_l3_prepare_uses_real_35_leaf_reader_and_pinned_nine_node_plan(self):
            self.enable_l3_diagnostic()
            summary, observed = self.prepare_owned_diagnostic_payload(self.payload, "selected")
            self.assertEqual(summary, self.bundle)
            self.assertEqual(set(observed["bundle_leaves"]), helper.MDSS_BUNDLE_LEAVES)
            self.assertEqual(len(observed["bundle_leaves"]), 35)
            self.assertEqual(observed["native_mdss_plan"], self.mdss_plan)
            self.assertEqual(observed["usb_module_header"], helper.raw_identity(self.usb_header))
            self.assertEqual(summary["msm_module_plan"]["selected_module_count"], 9)
            self.assertEqual(summary["msm_module_plan"]["sha256"], self.whole["sha256"])
            declaration = summary["l3_icc_diagnostic_inputs"]
            self.assertEqual((declaration["producer_contract_base_operations"],
                              declaration["producer_contract_total_operations"]), (43, 44))
            for field in diagnostic_fixtures.FALSE_FIELDS:
                self.assertIs(declaration[field], False)
            for label, payload, enabled, plan_pin in (
                    ("unselected", self.payload, False, None),
                    ("plain-selected", self.plain_payload, True, None),
                    ("wrong-plan", self.payload, True, "0" * 64),
                    ("typed-selector", self.payload, 1, None)):
                with self.subTest(case=label), self.assertRaises(ValueError):
                    self.prepare_owned_diagnostic_payload(
                        payload, label, enabled=enabled, plan_pin=plan_pin)
            for label, change in (
                    ("missing-source", lambda record: record["producer"]["files"].pop(
                        "mainline-port/backports/linux-6.12/icc-bundle/0007-interconnect-observe-l3-init-floor.patch")),
                    ("wrong-source", lambda record: record["producer"]["files"][
                        "scripts/research/build/icc_kernel_bundle.py"].update(sha256="0" * 64)),
                    ("stale-producer", lambda record: record["producer"].update(
                        commit="3e2016f2803e297b1160a1d6e00bd78d82e13c30")),
                    ("wrong-diagnostic-profile", lambda record: record.update(diagnostic_profile="other-v1"))):
                with self.subTest(case=label):
                    payload = dict(self.payload)
                    record = json.loads(payload["bundle.json"])
                    change(record)
                    payload["bundle.json"] = (json.dumps(record, sort_keys=True) + "\n").encode("ascii")
                    with self.assertRaises(ValueError):
                        self.prepare_owned_diagnostic_payload(payload, label)

        def test_l3_and_qfprom_all_children_read_real_payloads_without_new_argv_or_fds(self):
            self.enable_qfprom_word()
            original_argv = copy.deepcopy((self.launch["guard_validated_argv"], self.run["argv"]))
            descriptors = (self.run["qemu_fd"], *self.run["launch_fds"].values(),
                           self.run["ufs_fixture_fd"], self.run["usb_model_input_fd"])
            self.enable_l3_diagnostic()
            self.assertEqual((self.launch["guard_validated_argv"], self.run["argv"]), original_argv)
            self.assertEqual(len(set(descriptors)), 7)
            self.assertFalse(any("l3-icc" in value for value in self.run["argv"]))
            for kind in ("ufs", "usb", "native", "mdss"):
                with self.subTest(child=kind), patch.object(
                        consumer, "check_native_qbw_payloads",
                        wraps=consumer.check_native_qbw_payloads) as checked:
                    children = self.invoke_diagnostic_children(kinds=(kind,))
                    self.assertGreaterEqual(checked.call_count, 2)
                    for call in checked.call_args_list:
                        self.assertIs(call.kwargs["native_mdss"], True)
                        self.assertIs(call.kwargs["l3_icc_diagnostic_inputs"], True)
                        self.assertEqual(call.kwargs["native_qfprom_word_reference"],
                                         helper.NATIVE_QFPROM_WORD)
                    for child in children.values():
                        self.assertIs(child["passed"], True, child)
                        self.assertIs(child["native_qfprom_word_reference_retention_verified"], True)
                        inputs = child["l3_icc_diagnostic_input_verification"]
                        self.assertEqual(inputs["manifest"], helper.raw_identity(self.payload["bundle.json"]))
                        self.assertEqual(inputs["msm_module_plan_sha256"], self.whole["sha256"])
                        for field in diagnostic_fixtures.FALSE_FIELDS:
                            self.assertIs(inputs["declaration"][field], False)
            self.assertIs(self.report["passed"], False)
            self.assertIs(self.run["guest_checks_completed"], False)
            self.assertEqual(self.run["error"], "authored strict CPU/L3 rejection")

        def test_l3_selection_and_each_original_record_must_agree(self):
            self.enable_qfprom_word()
            self.enable_l3_diagnostic()
            children = self.invoke_diagnostic_children(enabled=False)
            for child in children.values():
                self.assert_rejected(child)
                self.assertIn("requires its explicit selector", child["error"]["message"])
            for label in ("before", "build", "launch", "run"):
                for change in ("missing", "scope", "manifest"):
                    with self.subTest(record=label, change=change):
                        self.reset_records()
                        target = getattr(self, label)
                        # Replace a row: never mutate a shared bundle reference
                        # and accidentally corrupt every input before the gate.
                        target["icc_kernel_bundle"] = copy.deepcopy(target["icc_kernel_bundle"])
                        if change == "missing":
                            del target["icc_kernel_bundle"]["l3_icc_diagnostic_inputs"]
                        elif change == "scope":
                            target["icc_kernel_bundle"]["l3_icc_diagnostic_inputs"][
                                "native_l3_diagnostic_observed"] = True
                        else:
                            target["icc_kernel_bundle"]["manifest"]["sha256"] = "0" * 64
                        child = self.invoke_diagnostic_children(kinds=("mdss",))["mdss"]
                        self.assert_rejected(child)
                        self.assertEqual(child["stage"], "shared-inputs")
            self.reset_records()
            with patch.object(helper, "L3_DIAGNOSTIC_MSM_PLAN_SHA256", "0" * 64):
                for child in self.invoke_diagnostic_children().values():
                    self.assert_rejected(child)
                    self.assertIn("MSM plan differs", child["error"]["message"])

        def test_l3_each_final_payload_recheck_rejects_a_late_owned_header_change(self):
            self.enable_qfprom_word()
            self.enable_l3_diagnostic()
            header = self.inputs / "native-mdss-plan.h"
            original = header.read_bytes()
            actual_verify = helper.verify_l3_icc_diagnostic_inputs
            parsers = {"ufs": "validate_ufs_reference_log", "usb": "validate_usb_reference_log",
                       "native": "validate_native_qbw_log", "mdss": "validate_native_mdss_log"}
            for kind in ("ufs", "usb", "native", "mdss"):
                with self.subTest(child=kind):
                    self.reset_records()
                    calls, parsed = [], []
                    actual_parser = getattr(consumer, parsers[kind])
                    def observe_real_parser(*positional, **keywords):
                        result = actual_parser(*positional, **keywords)
                        parsed.append((result["qce_checks_passed"] is True and
                                       result["bwmon_checks_passed"] is True)
                                      if kind == "native" else result["checks_passed"])
                        return result
                    def at_final_payload(*positional, **keywords):
                        calls.append("initial" if not calls else "final")
                        if len(calls) == 2:
                            # Real current file mutation after the child has
                            # parsed serial and reached its final re-read.
                            header.write_bytes(original + b"\n")
                        return actual_verify(*positional, **keywords)
                    try:
                        with patch.object(helper, "verify_l3_icc_diagnostic_inputs",
                                          side_effect=at_final_payload), \
                                patch.object(consumer, parsers[kind], side_effect=observe_real_parser):
                            children = self.invoke_diagnostic_children(kinds=(kind,))
                        self.assertEqual(parsed, [True])
                        self.assertEqual(calls, ["initial", "final"])
                        for child in children.values():
                            self.assert_rejected(child)
                            self.assertEqual(child["stage"], "retention")
                            self.assertIn("header", child["error"]["message"])
                            self.assertIn("l3_icc_diagnostic_input_verification", child)
                    finally:
                        header.write_bytes(original)

        def test_l3_combined_mode_keeps_actual_qfprom_source_retention(self):
            self.enable_l3_diagnostic()
            with self.owned_word_sources() as root:
                self.enable_qfprom_word()
                path = root / "tb371fc/docs/qfprom-gpu-physical-observation-20261129.json"
                original = path.read_bytes()
                actual_parser, calls = consumer.validate_native_mdss_log, []
                def change_after_real_parser(*positional, **keywords):
                    result = actual_parser(*positional, **keywords)
                    calls.append(result["checks_passed"])
                    path.write_bytes(bytes([original[0] ^ 1]) + original[1:])
                    return result
                try:
                    with patch.object(consumer, "validate_native_mdss_log",
                                      side_effect=change_after_real_parser):
                        child = self.invoke_diagnostic_children(kinds=("mdss",))["mdss"]
                    self.assertEqual(calls, [True])
                    self.assert_rejected(child)
                    self.assertEqual(child["stage"], "retention")
                    self.assertIn("l3_icc_diagnostic_input_verification", child)
                    self.assertIn("native_qfprom_word_reference_inputs", child)
                    self.assertNotIn("native_qfprom_word_reference_retention_verified", child)
                    self.assertEqual(self.run["error"], "authored strict CPU/L3 rejection")
                finally:
                    path.write_bytes(original)

        def test_l3_whole_finish_preserves_strict_failure_and_all_five_separate_children(self):
            self.enable_qfprom_word()
            self.enable_l3_diagnostic()
            # Reuse the existing exact whole-finish fixture; its real strict
            # flag check must reject after the five independent input/serial gates.
            self.test_whole_finish_retains_independent_mdss_before_strict_l3_rejection()
            for key in ("ufs_reference", "usb_reference", "qce_native_hash", "bwmon_native", "mdss_native"):
                child = self.report[key]
                self.assertIs(child["passed"], True, child)
                self.assertIs(child["native_qfprom_word_reference_retention_verified"], True)
                declaration = child["l3_icc_diagnostic_input_verification"]["declaration"]
                self.assertIs(declaration["native_l3_diagnostic_observed"], False)
                self.assertIs(declaration["physical_or_guest_qualification"], False)
            self.assertIs(self.report["passed"], False)
            self.assertIs(self.run["guest_checks_completed"], False)
            self.assertEqual(self.run["error"], "authored strict CPU/L3 rejection")


    class MemoryExtractRuntimeFixtures(unittest.TestCase):
        """Owned data only: compiler, DT decoding and prior runtime claims are authored.

        This composes setup helpers rather than inheriting the old 32 methods.
        Config/Image IKCONFIG, 35 leaves, dependency plans, three headers, newc,
        descriptor binding, current file identities and the decoder remain real.
        Neither the inert ELF nor the reported compiler command is executed.
        """
        CONFIG_KEY, INIT_KEY, CAPTURE_KEY, RESULT_KEY = helper.L3_MEMORY_EXTRACT_FIELDS
        write_if_changed = MdssFinishFixtures.write_if_changed
        seal = MdssFinishFixtures.seal
        assert_rejected = MdssFinishFixtures.assert_rejected
        enable_qfprom_word = MdssFinishFixtures.enable_qfprom_word
        owned_word_sources = MdssFinishFixtures.owned_word_sources

        def setUp(self):
            self.memory_enabled = self.extract_enabled = False
            MdssFinishFixtures.setUp(self)
            self.default_argv = copy.deepcopy(self.run["argv"])
            self.default_fds = self.fd_roles()
            self.enable_memory_inputs()
            self.enable_extraction()
            self.original_records = copy.deepcopy((self.before, self.build, self.launch, self.run))

        def fd_roles(self):
            return (self.run["qemu_fd"], *self.run["launch_fds"].values(),
                    self.run["ufs_fixture_fd"], self.run["usb_model_input_fd"])

        def capture_inputs(self):
            MdssFinishFixtures.capture_inputs(self)
            if self.extract_enabled:
                self.extract_capture = consumer.l3_icc_memory_extract_capture(self.inputs, self.build)
                for record in (self.launch, self.run):
                    record[self.CAPTURE_KEY] = copy.deepcopy(self.extract_capture)

        def producer_observe(self):
            MdssFinishFixtures.producer_observe(self)
            if self.extract_enabled:
                self.observe_extraction()

        def observe_extraction(self):
            # Regenerate only while authoring/resetting this fixture. No late
            # mutation test invokes this helper after the mutation under test.
            snapshot = self.out / "guest" / helper.L3_MEMORY_SNAPSHOT_NAME
            if snapshot.exists():
                snapshot.unlink()
            original = consumer.read_observation_snapshot(
                self.serial_path, consumer.PDC_TRACE_MAX_BYTES, "authored original post-exit serial")
            self.assertTrue(consumer.retain_l3_icc_memory_extract(
                self.run, original, self.out / "guest", self.inputs, self.payload, self.extract_capture),
                self.run.get(self.RESULT_KEY))
            self.assertEqual(snapshot.read_bytes(), self.snapshot)
            self.assertEqual(self.run[self.RESULT_KEY]["serial_identity"],
                             self.run["observation_snapshot_identities"]["serial"])

        def reset_memory(self):
            self.before, self.build, self.launch, self.run = copy.deepcopy(self.original_records)
            self.capture_inputs()
            self.producer_observe()

        def authored_memory_pins(self, payload, bundle):
            """Replace external pins only; never substitute a payload predicate."""
            plan = bundle["msm_module_plan"]
            return {
                "L3_MEMORY_BUNDLE_MANIFEST_ID": helper.raw_identity(payload["bundle.json"]),
                "L3_MEMORY_MSM_PLAN_SHA256": plan["sha256"],
                "L3_MEMORY_MSM_PLAN_COUNT": plan["selected_module_count"],
                "L3_MEMORY_MSM_LOAD_ORDER": tuple(plan["load_order"]),
                "L3_MEMORY_PUBLIC_PINS": {
                    name: helper.raw_identity(payload[name]) for name in helper.L3_MEMORY_PUBLIC_PINS},
                "L3_MEMORY_SOURCE_INVENTORY_SHA256":
                    bundle["l3_icc_memory_snapshot_inputs"]["producer_source_only_inventory_sha256"],
            }

        def enable_memory_inputs(self):
            bundle_root = self.out / "icc-bundle"
            record = json.loads((bundle_root / "bundle.json").read_bytes())
            prefixes = tuple((key + "=").encode("ascii") for key in memory_fixtures.CONFIG)
            disabled = {("# " + key + " is not set").encode("ascii") for key in memory_fixtures.CONFIG}
            lines = (bundle_root / "config").read_bytes().splitlines()
            config = b"\n".join(line for line in lines
                                if not line.startswith(prefixes) and line not in disabled) + b"\n"
            config += "".join(key + "=y\n" if value == "y" else "# " + key + " is not set\n"
                              for key, value in memory_fixtures.CONFIG.items()).encode("ascii")
            fixtures.msm.replace_config(bundle_root, record, config)
            memory_fixtures.select_memory(record, config)
            self.pin = fixtures.hash22.save_record(bundle_root, record)
            self.bundle, self.payload = consumer.read_cpufreq_bundle(
                bundle_root, self.pin, msm_inputs=True, l3_icc_memory_snapshot_inputs=True)
            self.mdss_kernel = consumer.check_native_mdss_kernel(self.payload)
            options = {"l3_icc_memory_snapshot_inputs": True}
            self.usb_plan = consumer.usb_module_plan(record, native_qce_bwmon=True, native_mdss=True, **options)
            self.plan = consumer.native_qbw_plan(record, self.usb_plan, native_mdss=True, **options)
            self.whole = consumer.msm_module_plan(record, **options)
            self.mdss_plan = consumer.native_mdss_plan(record, self.usb_plan, self.plan, **options)
            self.bundle.update(usb_module_plan=self.usb_plan, native_qce_bwmon_plan=self.plan,
                               native_mdss_plan=self.mdss_plan)
            for name, raw in self.payload.items():
                (self.inputs / "icc-bundle" / name).write_bytes(raw)
            self.usb_header = consumer.usb_module_header(
                self.usb_plan, self.pin, native_qce_bwmon=True, native_mdss=True)
            self.native_header = consumer.native_qbw_header(
                self.plan, self.usb_plan, self.pin, self.probe, native_mdss=True)
            self.mdss_header = consumer.native_mdss_header(
                self.mdss_plan, self.whole, self.usb_plan, self.plan, self.pin, self.probe)
            headers = {"usb_module_header": ("usb-module-plan.h", self.usb_header),
                       "native_qce_bwmon_header": ("native-qce-bwmon-plan.h", self.native_header),
                       "native_mdss_header": ("native-mdss-plan.h", self.mdss_header)}
            for name, raw in headers.values():
                (self.inputs / name).write_bytes(raw)
            (self.inputs / "Image").write_bytes(self.payload["Image"])
            (self.out / "guest/launch-artifacts/Image").write_bytes(self.payload["Image"])
            for record in (self.before, self.build, self.launch, self.run):
                record["icc_kernel_bundle"] = copy.deepcopy(self.bundle)
                record["usb_module_plan"] = copy.deepcopy(self.usb_plan)
                record["native_qce_bwmon_plan"] = copy.deepcopy(self.plan)
                record["native_mdss_plan"] = copy.deepcopy(self.mdss_plan)
                record["native_mdss_kernel"] = copy.deepcopy(self.mdss_kernel)
                for key, (_, raw) in headers.items():
                    if key in record:
                        record[key] = helper.raw_identity(raw)
                if "artifacts" in record:
                    record["artifacts"]["Image"] = helper.raw_identity(self.payload["Image"])
                if "launch_artifacts" in record:
                    record["launch_artifacts"]["Image"] = helper.raw_identity(self.payload["Image"])
            self.before["bundle_leaves"] = helper.bundle_snapshot(
                bundle_root, native_qce_bwmon=True, native_mdss=True)
            for name, value in self.authored_memory_pins(self.payload, self.bundle).items():
                self.stack.enter_context(patch.object(helper, name, value))
            self.before["bundle_source_run"] = helper.bundle_source_receipt(
                helper.selected_bundle_cohort(l3_icc_memory_snapshot_inputs=True))
            self.memory_enabled = True
            self.call_args.native_mdss = True
            self.call_args.l3_icc_diagnostic_inputs = False
            self.call_args.l3_icc_memory_snapshot_inputs = True
            self.serial = fixtures.serial_fixture(self.usb_plan, self.plan, self.whole,
                                                  self.mdss_plan, self.pin, self.probe)
            self.serial += fixtures.usb.cpu.ufs_serial_fixture()

        def enable_extraction(self):
            init = fixtures.native.dummy_elf()
            init_id = consumer.native_qbw_elf(init)
            (self.inputs / "init").write_bytes(init)
            (self.inputs / "init").chmod(0o755)
            skeleton = gzip.decompress((consumer.EVIDENCE / "round17-initramfs.cpio.gz").read_bytes())
            archive = consumer.replace_native_qbw_payloads(
                skeleton, init, {name: self.payload["modules/" + name] for name in consumer.MSM_MODULES},
                fixtures.native.dummy_elf(), native_mdss=True)
            archive = gzip.compress(archive, mtime=0)
            (self.inputs / "initramfs.cpio.gz").write_bytes(archive)
            (self.out / "guest/launch-artifacts/initramfs.cpio.gz").write_bytes(archive)
            selected = consumer.l3_icc_memory_extract_configuration(
                True, helper.PROFILE, memory_inputs=True, native_mdss=True)
            for record in (self.before, self.build, self.launch, self.run):
                record[self.CONFIG_KEY] = copy.deepcopy(selected)
            for record in (self.build, self.launch, self.run):
                record[self.INIT_KEY] = copy.deepcopy(init_id)
                record["artifacts"]["init"] = copy.deepcopy(init_id)
                record["artifacts"]["initramfs.cpio.gz"] = helper.raw_identity(archive)
                if "launch_artifacts" in record:
                    record["launch_artifacts"]["initramfs.cpio.gz"] = helper.raw_identity(archive)
            self.build["inputs"] = {"init_source": copy.deepcopy(
                helper.L3_MEMORY_EXTRACT_SOURCES["mm8013_ktz_consumer_init.c"])}
            self.build["commands"] = [{"name": "compile-init", "exit_code": 0, "argv": [
                "authored-compiler-not-executed", "-DCONSUMER_L3_ICC_MEMORY_EXTRACT=1",
                str(consumer.HERE / "mm8013_ktz_consumer_init.c"), "-o", str(self.inputs / "init")]}]
            self.snapshot = extract_fixtures.snapshot_fixture(
                payload=b"TB371FC_L3_ICC_DIAGNOSTIC_V1 authored fixture record\n")
            self.serial += extract_fixtures.envelope_fixture(self.snapshot)
            self.extract_enabled = True
            self.call_args.l3_icc_memory_snapshot_extract = True
            self.capture_inputs()
            self.producer_observe()
            self.assertEqual(self.run["argv"], self.default_argv)
            self.assertEqual(self.fd_roles(), self.default_fds)
            self.assertEqual(len(set(self.fd_roles())), 7)
            for descriptor in self.fd_roles():
                with self.assertRaises(OSError):
                    os.fstat(descriptor)

        def invoke_children(self, *, memory=True, extract=True, kinds=("ufs", "usb", "native", "mdss")):
            self.seal()
            previous = copy.deepcopy((self.report, self.run))
            options = {
                "native_mdss": True, "l3_icc_memory_snapshot_inputs": memory,
                "l3_icc_memory_snapshot_extract": extract,
                "native_qfprom_word_reference":
                    getattr(self.call_args, "native_qfprom_word_reference", None),
            }
            children = {}
            for kind in kinds:
                if kind == "native":
                    children.update(helper.finish_native_references(
                        self.call_args, self.report, self.before, self.build, self.launch, self.run,
                        self.common, **options))
                else:
                    function = getattr(helper, "finish_" + kind + "_reference")
                    extra = {"usb_model_inputs": True, "native_qce_bwmon": True} if kind in ("ufs", "usb") else {}
                    children[kind] = function(
                        self.call_args, self.report, self.before, self.build, self.launch, self.run,
                        self.common, **extra, **options)
            self.assertEqual((self.report, self.run), previous)
            return children

        def invoke_extract(self):
            self.seal()
            previous = copy.deepcopy((self.report, self.run))
            child = helper.finish_l3_icc_memory_extract(
                self.call_args, self.report, self.before, self.build, self.launch, self.run, self.common,
                native_mdss=True,
                native_qfprom_word_reference=getattr(self.call_args, "native_qfprom_word_reference", None),
                l3_icc_memory_snapshot_inputs=True, l3_icc_memory_snapshot_extract=True)
            self.assertEqual((self.report, self.run), previous)
            return child

        def assert_extract_complete(self, child):
            self.assertIs(child["verification_completed"], True, child)
            self.assertIs(child["diagnostic_available"], True, child)
            self.assertIs(child["passed"], False)
            for key in helper.L3_MEMORY_RESULT_FALSE_FIELDS:
                self.assertIs(child[key], False)
            self.assertFalse(child["runtime_fd_inode_independently_reverified"])
            self.assertFalse(child["runtime_pass_fds_independently_observed"])

        def prepare_owned_memory(self, name, *, payload=None, extract=True, wrong_pin=False):
            """Create an authored ZIP; never fetch or read a production artifact."""
            import zipfile
            payload = self.payload if payload is None else payload
            case = self.out / name
            case.mkdir()
            archive_path = case / "bundle.zip"
            with zipfile.ZipFile(archive_path, "x") as archive:
                for leaf, raw in payload.items():
                    archive.writestr(leaf, raw)
            archive_id = helper.identity(archive_path)
            metadata = {
                "id": helper.BUNDLE_ARTIFACT_ID, "name": f"tb371fc-icc-kernel-{helper.BUNDLE_RUN_ID}-1",
                "size_in_bytes": archive_id["bytes"], "digest": "sha256:" + archive_id["sha256"],
                "expired": False, "workflow_run": {
                    "id": helper.BUNDLE_RUN_ID, "head_sha": helper.BUNDLE_HEAD_COMMIT}}
            run = {"id": helper.BUNDLE_RUN_ID, "head_sha": helper.BUNDLE_HEAD_COMMIT,
                   "run_attempt": 1, "event": helper.BUNDLE_EVENT, "status": "completed",
                   "conclusion": "success",
                   "repository": {"full_name": "cyjin-yl/TB371FC-6.12", "private": False}}
            repository = {"full_name": "cyjin-yl/TB371FC-6.12", "private": False, "visibility": "public"}
            for filename, record in (("metadata.json", metadata), ("run.json", run), ("repository.json", repository)):
                helper.write_json(case / filename, record)
            call = SimpleNamespace(
                linux_repo=self.call_args.linux_repo, bundle_archive=archive_path,
                bundle_metadata=case / "metadata.json", bundle_run_metadata=case / "run.json",
                bundle_repository_metadata=case / "repository.json")
            output = case / "out"
            output.mkdir()
            observed = {}
            helper.READ_SNAPSHOTS.clear()
            manifest = helper.raw_identity(payload["bundle.json"])
            if wrong_pin:
                manifest = {**manifest, "sha256": "0" * 64}
            with patch.object(helper, "BUNDLE_ZIP_ID", archive_id), \
                    patch.object(helper, "L3_MEMORY_BUNDLE_MANIFEST_ID", manifest):
                summary = helper.prepare_bundle(
                    call, output, observed, native_mdss=True,
                    l3_icc_memory_snapshot_inputs=True, l3_icc_memory_snapshot_extract=extract)
            return summary, observed


        @contextlib.contextmanager
        def owned_linux_sources(self):
            """Only Git/import dispatch is substituted; owned source checks stay real."""
            original_root = self.call_args.linux_repo
            original_here = consumer.HERE
            original_records = copy.deepcopy(self.original_records)
            root = self.out / "owned-memory-linux"
            owned = root / helper.LINUX_PREFIX
            owned.mkdir(parents=True)
            for name in (*consumer.NATIVE_QBW_SOURCES, "l3_icc_memory_transport.py"):
                source = original_here / name
                (owned / name).write_bytes(source.read_bytes())
                self.assertEqual(helper.identity(owned / name), helper.identity(source))
            original_snapshot, original_import = helper.source_snapshot, helper.import_pinned_module
            def snapshot(call):
                values = dict(vars(call))
                values["linux_repo"] = original_root
                return original_snapshot(SimpleNamespace(**values))
            def imported(name, path):
                if Path(path) == owned / "mm8013_ktz_consumer.py":
                    return consumer
                return original_import(name, path)
            self.call_args.linux_repo = root
            try:
                with patch.object(consumer, "HERE", owned), \
                        patch.object(helper, "source_snapshot", side_effect=snapshot), \
                        patch.object(helper, "import_pinned_module", side_effect=imported):
                    self.build["commands"][0]["argv"][-3] = str(owned / "mm8013_ktz_consumer_init.c")
                    self.capture_inputs()
                    self.producer_observe()
                    self.original_records = copy.deepcopy((self.before, self.build, self.launch, self.run))
                    yield owned
            finally:
                self.call_args.linux_repo = original_root
                self.original_records = original_records
                self.reset_memory()

        def test_memory_selectors_are_typed_exclusive_and_default_adds_no_reads(self):
            bare = ({}, {"icc_kernel_bundle": None}, {"icc_kernel_bundle": []}, {})
            with patch.object(helper, "regular_read", side_effect=AssertionError("default must not read")), \
                    patch.object(consumer, "l3_icc_memory_extract_capture",
                                 side_effect=AssertionError("default must not capture")):
                self.assertEqual(helper.l3_icc_input_options(False, False), {})
                self.assertEqual(helper.l3_icc_memory_extract_options(False), {})
                self.assertIsNone(helper.verify_l3_icc_diagnostic_inputs(
                    consumer, self.out, *bare))
                for index in range(4):
                    for key in helper.L3_MEMORY_EXTRACT_FIELDS:
                        mutated = copy.deepcopy(bare)
                        mutated[index][key] = None
                        with self.subTest(stage=index, orphan=key), self.assertRaises(ValueError):
                            helper.verify_l3_icc_diagnostic_inputs(consumer, self.out, *mutated)
                    for key in ("l3_icc_diagnostic_inputs", "l3_icc_memory_snapshot_inputs"):
                        for nested in (False, True):
                            mutated = copy.deepcopy(bare)
                            if nested:
                                mutated[index]["icc_kernel_bundle"] = {key: None}
                            else:
                                mutated[index][key] = None
                            with self.subTest(stage=index, orphan=key, nested=nested), self.assertRaises(ValueError):
                                helper.verify_l3_icc_diagnostic_inputs(consumer, self.out, *mutated)
            for bad in (None, 0, 1, "true", [], {}):
                with self.subTest(selector=bad):
                    with self.assertRaises(ValueError):
                        helper.l3_icc_input_options(False, bad, native_mdss=True)
                    with self.assertRaises(ValueError):
                        helper.l3_icc_memory_extract_options(bad, memory_inputs=True, native_mdss=True)
                    with self.assertRaises(ValueError):
                        helper.l3_icc_memory_extract_options(True, memory_inputs=bad, native_mdss=True)
            for diagnostic, memory, mdss_on in ((True, True, True), (False, True, False),
                                                (False, True, 1)):
                with self.subTest(diagnostic=diagnostic, memory=memory, mdss=mdss_on), self.assertRaises(ValueError):
                    helper.l3_icc_input_options(diagnostic, memory, native_mdss=mdss_on)
            for memory, mdss_on in ((False, True), (True, False), (True, 1)):
                with self.subTest(memory=memory, mdss=mdss_on), self.assertRaises(ValueError):
                    helper.l3_icc_memory_extract_options(True, memory_inputs=memory, native_mdss=mdss_on)

        def test_memory_prepare_really_reads_35_leaves_but_cannot_claim_extraction(self):
            for selected in (False, True):
                with self.subTest(extract=selected):
                    summary, record = self.prepare_owned_memory("prepare-memory-" + str(selected), extract=selected)
                    self.assertEqual(summary, self.bundle)
                    self.assertEqual(len(record["bundle_leaves"]), 35)
                    self.assertEqual(summary["new_signed_module_count"], 28)
                    self.assertEqual(summary["msm_module_plan"], self.whole)
                    declaration = summary["l3_icc_memory_snapshot_inputs"]
                    self.assertIs(declaration["consumer_effective_config_reverified"], True)
                    self.assertIs(declaration["consumer_image_ikconfig_reverified"], True)
                    for key in helper.L3_MEMORY_INPUT_FALSE_FIELDS:
                        self.assertIs(declaration[key], False)
                    if selected:
                        self.assertEqual(record[self.CONFIG_KEY], self.before[self.CONFIG_KEY])
                    else:
                        self.assertNotIn(self.CONFIG_KEY, record)
                    for key in helper.L3_MEMORY_EXTRACT_FIELDS[1:]:
                        self.assertNotIn(key, record)
            with self.assertRaisesRegex(ValueError, "manifest identity differs"):
                self.prepare_owned_memory("prepare-memory-wrong-pin", wrong_pin=True)
            missing = {key: value for key, value in self.payload.items() if key != "modules/msm.ko"}
            with self.assertRaisesRegex(ValueError, "member count differs"):
                self.prepare_owned_memory("prepare-memory-missing", payload=missing)

        def test_memory_five_children_and_real_decoder_keep_seven_closed_fd_roles(self):
            actual_native = consumer.check_native_qbw_payloads
            actual_cpufreq = consumer.check_cpufreq_runtime_payloads
            payload_calls = []
            def native_payload(*positional, **keywords):
                payload_calls.append(("native", dict(keywords)))
                return actual_native(*positional, **keywords)
            def cpufreq_payload(*positional, **keywords):
                payload_calls.append(("cpufreq", dict(keywords)))
                return actual_cpufreq(*positional, **keywords)
            with patch.object(consumer, "check_native_qbw_payloads", side_effect=native_payload), \
                    patch.object(consumer, "check_cpufreq_runtime_payloads", side_effect=cpufreq_payload):
                children = self.invoke_children()
            self.assertEqual(set(children), {"ufs", "usb", "qce_native_hash", "bwmon_native", "mdss"})
            for child in children.values():
                self.assertIs(child["passed"], True, child)
                self.assertIn("extraction_inputs", child["l3_icc_memory_input_verification"])
            self.assertTrue(payload_calls)
            self.assertTrue(any(name == "cpufreq" for name, _ in payload_calls))
            for _, keywords in payload_calls:
                self.assertIs(keywords.get("l3_icc_memory_snapshot_inputs"), True)
                self.assertIs(keywords.get("l3_icc_memory_snapshot_extract"), True)
            actual_load, decoded = consumer.load_guard, []
            def load_real(name, raw, path):
                module = actual_load(name, raw, path)
                if name == "cpufreq_memory_finish_decoder":
                    self.assertEqual(helper.raw_identity(raw),
                                     helper.L3_MEMORY_EXTRACT_SOURCES["l3_icc_memory_transport.py"])
                    decode = module.decode_transport
                    def observe(raw_serial):
                        result = decode(raw_serial)
                        decoded.append((raw_serial, result[1]))
                        return result
                    module.decode_transport = observe
                return module
            with patch.object(consumer, "load_guard", side_effect=load_real):
                child = self.invoke_extract()
            self.assert_extract_complete(child)
            self.assertEqual(decoded, [(self.serial, self.snapshot)])
            self.assertEqual(child["serial"], self.run["observation_snapshot_identities"]["serial"])
            self.assertEqual(child["snapshot"]["sha256"], helper.raw_identity(self.snapshot)["sha256"])
            self.assertEqual(self.fd_roles(), self.default_fds)
            self.assertEqual(self.run["argv"], self.default_argv)
            self.assertFalse(any("memory-snapshot" in word or "CONSUMER_L3_ICC_MEMORY_EXTRACT" in word
                                 for word in self.run["argv"]))
            for descriptor in self.fd_roles():
                with self.assertRaises(OSError):
                    os.fstat(descriptor)

        def test_memory_phase_metadata_and_compile_identity_cannot_be_borrowed(self):
            mutations = (
                ("prepare-init", lambda: self.before.update({self.INIT_KEY: self.build[self.INIT_KEY]})),
                ("build-capture", lambda: self.build.update({self.CAPTURE_KEY: self.run[self.CAPTURE_KEY]})),
                ("launch-result", lambda: self.launch.update({self.RESULT_KEY: self.run[self.RESULT_KEY]})),
                ("missing-config", lambda: self.run.pop(self.CONFIG_KEY)),
                ("typed-config", lambda: self.run[self.CONFIG_KEY].update(snapshot_bytes_limit=True)),
                ("wrong-init", lambda: self.run[self.INIT_KEY].update(sha256="0" * 64)),
                ("wrong-source", lambda: self.build["inputs"]["init_source"].update(bytes=True)),
                ("missing-capture", lambda: self.launch.pop(self.CAPTURE_KEY)),
                ("duplicate-macro", lambda: self.build["commands"][0]["argv"].insert(
                    1, "-DCONSUMER_L3_ICC_MEMORY_EXTRACT=0")),
                ("compile-exit-bool", lambda: self.build["commands"][0].update(exit_code=False)),
                ("old-printk-profile", lambda: self.run["icc_kernel_bundle"].update(
                    l3_icc_diagnostic_inputs={})),
            )
            for label, mutate in mutations:
                with self.subTest(change=label):
                    self.reset_memory()
                    mutate()
                    for child in self.invoke_children().values():
                        self.assert_rejected(child)
                        self.assertEqual(child["stage"], "shared-inputs")
            self.reset_memory()
            for memory, extract in ((False, False), (True, False)):
                with self.subTest(memory=memory, extract=extract):
                    for child in self.invoke_children(memory=memory, extract=extract).values():
                        self.assert_rejected(child)
            self.reset_memory()
            # A missing/failed transport is not an input mismatch for any of the
            # five pre-existing child domains, nor evidence of their success.
            self.run[self.RESULT_KEY] = {"diagnostic_available": False, "error": {"code": "authored-unavailable"}}
            for child in self.invoke_children().values():
                self.assertIs(child["passed"], True, child)
            self.assert_rejected(self.invoke_extract())

        def test_memory_public_config_ikconfig_and_receipt_are_independent(self):
            # Change actual config and its signed-looking declaration while
            # retaining the original Image. The real Image IKCONFIG check must
            # reject this internally consistent manifest/config disagreement.
            for label in ("config", "ikconfig", "receipt"):
                with self.subTest(change=label):
                    owned = self.out / ("bad-public-" + label)
                    shutil.copytree(self.out / "icc-bundle", owned)
                    record = json.loads((owned / "bundle.json").read_bytes())
                    if label == "config":
                        config = (owned / "config").read_bytes() + b"# authored extra config observation\n"
                        fixtures.msm.replace_config(owned, record, config)
                        # Restore only the old Image and its own identity.
                        (owned / "Image").write_bytes(self.payload["Image"])
                        record["public_files"]["Image"] = {
                            **helper.raw_identity(self.payload["Image"]), "mode": "0644"}
                        memory_fixtures.select_memory(record, config)
                    elif label == "ikconfig":
                        raw = bytearray((owned / "Image").read_bytes())
                        at = raw.find(b"IKCFG_ST")
                        self.assertGreaterEqual(at, 0)
                        raw[at] ^= 1
                        (owned / "Image").write_bytes(raw)
                        record["public_files"]["Image"] = {
                            **helper.raw_identity(bytes(raw)), "mode": "0644"}
                    else:
                        record["l3_memory_snapshot"]["configuration"]["CONFIG_DEBUG_FS"]["present"] = 1
                    pin = fixtures.hash22.save_record(owned, record)
                    payload = {name: (owned / name).read_bytes() for name in self.payload}
                    public = {name: helper.raw_identity(payload[name]) for name in helper.L3_MEMORY_PUBLIC_PINS}
                    expected_error = {"config": "Image/config binding differs",
                                      "ikconfig": "embedded config markers differ",
                                      "receipt": "effective-input declaration differs"}[label]
                    with patch.object(helper, "L3_MEMORY_PUBLIC_PINS", public), \
                            self.assertRaisesRegex(ValueError, expected_error):
                        self.prepare_owned_memory("prepare-" + label, payload=payload)
                    self.assertEqual(pin, helper.raw_identity(payload["bundle.json"])["sha256"])

        def test_memory_each_child_rechecks_real_header_and_init_after_parsing(self):
            parsers = {"ufs": "validate_ufs_reference_log", "usb": "validate_usb_reference_log",
                       "native": "validate_native_qbw_log", "mdss": "validate_native_mdss_log"}
            for filename in ("native-mdss-plan.h", "init"):
                path = self.inputs / filename
                original = path.read_bytes()
                for kind, name in parsers.items():
                    with self.subTest(file=filename, child=kind):
                        self.reset_memory()
                        actual, parsed = getattr(consumer, name), []
                        def mutate_after_parser(*positional, **keywords):
                            result = actual(*positional, **keywords)
                            parsed.append(True)
                            path.write_bytes(original + b"\n")
                            return result
                        try:
                            with patch.object(consumer, name, side_effect=mutate_after_parser):
                                children = self.invoke_children(kinds=(kind,))
                            self.assertEqual(parsed, [True])
                            for child in children.values():
                                self.assert_rejected(child)
                                self.assertEqual(child["stage"], "retention")
                        finally:
                            path.write_bytes(original)
            self.reset_memory()
            # Corrupt only the init payload of a real newc archive while making
            # its outer compressed-file identity agree everywhere it is used.
            archive = gzip.decompress((consumer.EVIDENCE / "round17-initramfs.cpio.gz").read_bytes())
            wrong = consumer.replace_native_qbw_payloads(
                archive, fixtures.native.dummy_elf() + b"wrong",
                {name: self.payload["modules/" + name] for name in consumer.MSM_MODULES},
                fixtures.native.dummy_elf(), native_mdss=True)
            wrong = gzip.compress(wrong, mtime=0)
            (self.inputs / "initramfs.cpio.gz").write_bytes(wrong)
            (self.out / "guest/launch-artifacts/initramfs.cpio.gz").write_bytes(wrong)
            for record in (self.build, self.launch, self.run):
                record["artifacts"]["initramfs.cpio.gz"] = helper.raw_identity(wrong)
                if "launch_artifacts" in record:
                    record["launch_artifacts"]["initramfs.cpio.gz"] = helper.raw_identity(wrong)
            self.capture_inputs()
            for child in self.invoke_children().values():
                self.assert_rejected(child)
                self.assertIn("PID1", child["error"]["message"])

        def test_memory_current_source_files_are_rechecked_after_each_child(self):
            parsers = {"ufs": "validate_ufs_reference_log", "usb": "validate_usb_reference_log",
                       "native": "validate_native_qbw_log", "mdss": "validate_native_mdss_log"}
            with self.owned_linux_sources() as owned:
                for filename in helper.L3_MEMORY_EXTRACT_SOURCES:
                    path = owned / filename
                    original = path.read_bytes()
                    for kind, name in parsers.items():
                        with self.subTest(source=filename, child=kind):
                            self.reset_memory()
                            actual, parsed = getattr(consumer, name), []
                            def mutate_after_parser(*positional, **keywords):
                                result = actual(*positional, **keywords)
                                parsed.append(True)
                                path.write_bytes(original + b"\n")
                                return result
                            try:
                                with patch.object(consumer, name, side_effect=mutate_after_parser):
                                    children = self.invoke_children(kinds=(kind,))
                                self.assertEqual(parsed, [True])
                                for child in children.values():
                                    self.assert_rejected(child)
                                    self.assertEqual(child["stage"], "retention")
                            finally:
                                path.write_bytes(original)

        def test_memory_final_decoder_source_and_snapshot_inode_or_bytes_must_remain(self):
            with self.owned_linux_sources() as owned:
                source = owned / "l3_icc_memory_transport.py"
                source_raw = source.read_bytes()
                snapshot = self.out / "guest" / helper.L3_MEMORY_SNAPSHOT_NAME
                for kind in ("snapshot-bytes", "snapshot-inode", "source-bytes", "source-inode"):
                    with self.subTest(late=kind):
                        self.reset_memory()
                        actual_verify = helper.verify_l3_icc_diagnostic_inputs
                        calls = []
                        def change_at_final_inputs(*positional, **keywords):
                            calls.append(len(calls))
                            if len(calls) == 2:
                                target = source if kind.startswith("source") else snapshot
                                raw = target.read_bytes()
                                if kind.endswith("bytes"):
                                    target.write_bytes(raw + b"\n")
                                else:
                                    replacement = target.with_name(target.name + ".replacement")
                                    replacement.write_bytes(raw)
                                    os.replace(replacement, target)
                            return actual_verify(*positional, **keywords)
                        try:
                            with patch.object(helper, "verify_l3_icc_diagnostic_inputs",
                                              side_effect=change_at_final_inputs):
                                child = self.invoke_extract()
                            self.assertEqual(calls, [0, 1])
                            self.assert_rejected(child)
                            self.assertIs(child["diagnostic_available"], False)
                            self.assertEqual(child["stage"], "retention")
                        finally:
                            source.write_bytes(source_raw)

        def test_memory_unavailable_or_forged_transport_cannot_borrow_failure_serial(self):
            # Consumer-retained failure is produced by the real retainer with
            # observation=None, even though the named serial contains an envelope.
            self.run["error"] = "authored 600 second timeout"
            self.run.pop("qemu_exit_code")
            self.run.pop("qemu_binary_unchanged")
            self.run["observation_snapshot_identities"] = {}
            self.run["failure_observation_artifacts"] = {
                "serial": {**helper.observation(self.serial), "qualified": False}}
            snapshot = self.out / "guest" / helper.L3_MEMORY_SNAPSHOT_NAME
            with patch.object(consumer, "load_guard", side_effect=AssertionError("timeout must not decode")):
                self.assertFalse(consumer.retain_l3_icc_memory_extract(
                    self.run, None, self.out / "guest", self.inputs, self.payload, self.extract_capture))
                self.assertEqual(self.run[self.RESULT_KEY]["error"],
                                 {"code": "original-runtime-serial-snapshot-unavailable"})
                snapshot.unlink()
                child = self.invoke_extract()
            self.assert_rejected(child)
            self.assertFalse(child["diagnostic_available"])
            self.assertEqual(self.run["error"], "authored 600 second timeout")
            self.assertFalse(snapshot.exists())
            self.reset_memory()
            original = copy.deepcopy(self.run[self.RESULT_KEY])
            for field in ("diagnostic_available", "retained_snapshot_verified", "qualified"):
                with self.subTest(result_field=field):
                    self.run[self.RESULT_KEY] = copy.deepcopy(original)
                    self.run[self.RESULT_KEY][field] = not original[field]
                    child = self.invoke_extract()
                    self.assert_rejected(child)
                    self.assertEqual(child["stage"], "original-serial-and-transport")
            self.reset_memory()
            # Do not promote a later diagnostic read to the original snapshot,
            # even when exit and executable fields happen to be present.
            self.run["observation_snapshot_identities"] = {}
            self.run["failure_observation_artifacts"] = {
                "serial": {**helper.observation(self.serial), "qualified": False}}
            loaded = []
            original_load = consumer.load_guard
            def load(name, raw, path):
                loaded.append(name)
                return original_load(name, raw, path)
            with patch.object(consumer, "load_guard", side_effect=load):
                child = self.invoke_extract()
            self.assert_rejected(child)
            self.assertEqual(child["stage"], "original-serial-and-transport")
            self.assertNotIn("cpufreq_memory_finish_decoder", loaded)

        def test_memory_whole_finish_seals_diagnostic_before_unchanged_strict_failure(self):
            self.enable_qfprom_word()
            self.producer_observe()
            # The old whole-finish fixture authors additional build metadata.
            # Refresh its actual capture and actual retained diagnostic afterward,
            # before entering production finish; mutations never use this hook.
            original_capture = self.capture_inputs
            def author_capture():
                original_capture()
                self.observe_extraction()
            with patch.object(self, "capture_inputs", side_effect=author_capture):
                MdssFinishFixtures.test_whole_finish_retains_independent_mdss_before_strict_l3_rejection(self)
            child = self.report["l3_icc_memory_snapshot_extract"]
            self.assert_extract_complete(child)
            for key in ("ufs_reference", "usb_reference", "qce_native_hash", "bwmon_native", "mdss_native"):
                self.assertIs(self.report[key]["passed"], True, self.report[key])
                self.assertIs(self.report[key]["native_qfprom_word_reference_retention_verified"], True)
            self.assertIs(self.report["passed"], False)
            self.assertIs(self.run["guest_checks_completed"], False)
            self.assertEqual(self.run["error"], "authored strict CPU/L3 rejection")


    class VideoccRuntimeFixtures(unittest.TestCase):
        """Additional owned inputs for the explicit VIDEOCC selector.

        This composes the existing memory fixture, not its test methods. The
        selected consumer must already provide the reviewed VIDEOCC API; the
        old ff50 pin is deliberately not substituted with an invented API.
        Compiler/QEMU execution, DT decoding, prior producer claims and Git
        dispatch remain authored boundaries. Actual config/IKCONFIG, plans,
        headers/newc, source reads, descriptor binding and decoders stay real.
        Six tiny owned source files replace only external expected identities;
        they are not represented as a measured or executed QEMU capability.
        """
        GLOBALS = (
            "qcom-sm8250-videocc.enabled-reference=on",
            "qcom-sm8250-videocc.mainline-lucid=on",
            "qcom-video-gdsc.enabled-reference=on",
        )
        VIDEO = "/soc@0/clock-controller@abf0000"
        BUILTIN = "drivers/clk/qcom/videocc-sm8250.ko"

        def setUp(self):
            self.assertTrue(all(callable(getattr(consumer, name, None)) for name in (
                "native_videocc_configuration", "bind_native_videocc",
                "check_native_videocc_kernel", "check_native_videocc_dtb",
                "native_videocc_capture", "retain_native_videocc")),
                "Integrate the reviewed VIDEOCC consumer before running this candidate")
            f = self.f = MemoryExtractRuntimeFixtures("runTest")
            f.setUp()
            self.addCleanup(f.doCleanups)
            self.default_records = copy.deepcopy((f.before, f.build, f.launch, f.run))
            self.original_qemu_root = f.call_args.qemu_source
            self.source_root = f.out / "authored-videocc-sources"
            identities = {}
            for name in helper.NATIVE_VIDEOCC_SOURCE_IDS:
                path = self.source_root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(("authored unexecuted VIDEOCC source " + name + "\n").encode("ascii"))
                identities[name] = helper.identity(path)
            # Preserve the independently selected word-reference bytes for the
            # parallel-mode case. No source in either checkout is edited.
            for name, expected in helper.NATIVE_QFPROM_WORD_SOURCE_IDS.items():
                path = self.source_root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(helper.regular_read(self.original_qemu_root / name, expected["bytes"]))
            original_snapshot, original_import = helper.source_snapshot, helper.import_pinned_module
            def snapshot(call):
                values = dict(vars(call))
                values["qemu_source"] = self.original_qemu_root
                return original_snapshot(SimpleNamespace(**values))
            def imported(name, path):
                if Path(path) == self.source_root / "tb371fc/scripts/model_only.py":
                    return guard
                return original_import(name, path)
            f.stack.enter_context(patch.object(helper, "NATIVE_VIDEOCC_SOURCE_IDS", identities))
            f.stack.enter_context(patch.object(consumer, "NATIVE_VIDEOCC_SOURCES", identities))
            f.stack.enter_context(patch.object(helper, "source_snapshot", side_effect=snapshot))
            f.stack.enter_context(patch.object(helper, "import_pinned_module", side_effect=imported))
            f.call_args.qemu_source = self.source_root

            # Change the actual public config and Image IKCONFIG together.
            # Reuse the existing cohort rebuilder so no old kernel digest,
            # manifest/header pin or producer result survives this change.
            root = f.out / "icc-bundle"
            record = json.loads((root / "bundle.json").read_bytes())
            lines = (root / "config").read_bytes().splitlines()
            lines = [line for line in lines if not line.startswith(b"CONFIG_SM_VIDEOCC_8250=") and
                     line != b"# CONFIG_SM_VIDEOCC_8250 is not set"]
            fixtures.msm.replace_config(root, record,
                                        b"\n".join(lines) + b"\nCONFIG_SM_VIDEOCC_8250=y\n")
            rows = (root / "modules.builtin").read_bytes().splitlines()
            rows = [row for row in rows if row not in
                    (self.BUILTIN.encode("ascii"), ("kernel/" + self.BUILTIN).encode("ascii"))]
            fixtures.msm.replace_builtin(root, record,
                                         b"\n".join(rows) + b"\n" + self.BUILTIN.encode("ascii") + b"\n")
            fixtures.hash22.save_record(root, record)
            f.enable_memory_inputs()
            f.enable_extraction()

            # Add the fixed v6.12.114 VIDEOCC parent joins to the existing
            # authored full-board decode, retaining its QCE/USB/MDSS nodes.
            cell = lambda value: struct.pack(">I", value)
            gcc = "/soc@0/clock-controller@100000"
            rpmh = "/soc@0/rsc@18200000"
            rpmhcc, rpmhpd = rpmh + "/clock-controller", rpmh + "/power-controller"
            opp = rpmhpd + "/opp-table/opp3"
            declarations = {
                "/": {"model": consumer.CPUFREQ_MODEL.encode("ascii") + b"\0"},
                "/chosen": {"tb371fc,qemu-consumer-profile": helper.PROFILE.encode("ascii") + b"\0"},
                gcc: {"compatible": b"qcom,gcc-sm8250\0", "phandle": cell(43),
                      "reg": struct.pack(">4I", 0, 0x100000, 0, 0x1f0000), "#clock-cells": cell(1)},
                rpmhcc: {"compatible": b"qcom,sm8250-rpmh-clk\0", "phandle": cell(61),
                         "#clock-cells": cell(1)},
                rpmhpd: {"compatible": b"qcom,sm8250-rpmhpd\0", "phandle": cell(71),
                         "#power-domain-cells": cell(1)},
                opp: {"phandle": cell(83)},
                self.VIDEO: {
                    "compatible": b"qcom,sm8250-videocc\0", "phandle": cell(97),
                    "reg": struct.pack(">4I", 0, 0xabf0000, 0, 0x10000),
                    "#clock-cells": cell(1), "#reset-cells": cell(1), "#power-domain-cells": cell(1),
                    "clock-names": b"iface\0bi_tcxo\0bi_tcxo_ao\0",
                    "clocks": struct.pack(">6I", 43, 196, 61, 0, 61, 1),
                    "power-domains": struct.pack(">2I", 71, 6), "required-opps": cell(83),
                },
            }
            for node, properties in declarations.items():
                for key, value in properties.items():
                    if key in f.nodes.get(node, {}):
                        self.assertEqual(f.nodes[node][key], value, (node, key))
                f.nodes.setdefault(node, {}).update(properties)
            self.selected = helper.reviewed_native_videocc_configuration(consumer, True, native_mdss=True)
            kernel = consumer.check_native_videocc_kernel(f.payload)
            dt = consumer.check_native_videocc_dtb(f.inputs / "consumer.dtb")
            for record in (f.before, f.build, f.launch, f.run):
                record["native_videocc_configuration"] = copy.deepcopy(self.selected)
                record["native_videocc_kernel"] = copy.deepcopy(kernel)
            for record in (f.build, f.launch, f.run):
                record["native_videocc_dt"] = copy.deepcopy(dt)
            for record in (f.before, f.launch, f.run):
                record["native_videocc_sources"] = copy.deepcopy(identities)
            f.before["native_videocc_retention"] = {"verified": True, "source_count": 6}
            f.call_args.native_videocc = True
            self.bind_command()
            self.refresh()
            self.original_records = copy.deepcopy((f.before, f.build, f.launch, f.run))

        def bind_command(self):
            f = self.f
            paths = {name: f.out / "guest/launch-artifacts" / name for name in f.run["launch_fds"]}
            expected = consumer.command(
                f.executable, f.out / "guest/launch-artifacts", artifact_paths=paths,
                profile=helper.PROFILE, pdc_trace=f.out / "guest/pdc-mmio.log",
                tsens_configuration=helper.CONFIGURATION,
                ufs_disk=f.out / "guest/ufs-reference-lun0.raw", usb_reference=True,
                usb_model_input=f.out / helper.USB_MODEL_INPUT_PATHS[1],
                native_qce_bwmon=True, native_qce_smmu_sid=helper.NATIVE_SID,
                native_mdss=True, native_videocc=True,
                native_qfprom_word_reference=getattr(f.call_args, "native_qfprom_word_reference", None))
            self.assertNotIn("-no-user-config", expected)
            guard.validate_command(expected)
            self.assertEqual(expected[1:3], ["-no-user-config", "-nodefaults"])
            bound = consumer.bind_command_descriptors(
                expected, {"path": f.executable, "fd": f.run["qemu_fd"]},
                {name: {"path": paths[name], "fd": fd} for name, fd in f.run["launch_fds"].items()})
            bound = consumer.bind_ufs_fixture_descriptor(
                bound, {"path": f.out / "guest/ufs-reference-lun0.raw", "fd": f.run["ufs_fixture_fd"]})
            bound = consumer.bind_usb_model_input_descriptor(
                bound, {"path": f.out / helper.USB_MODEL_INPUT_PATHS[1], "fd": f.run["usb_model_input_fd"]})
            for record in (f.launch, f.run):
                record["guard_validated_argv"], record["argv"] = list(expected), list(bound)
            self.assertEqual(f.fd_roles(), f.default_fds)

        def refresh(self):
            f = self.f
            f.capture_inputs()
            f.producer_observe()
            capture = consumer.native_videocc_capture(self.source_root)
            self.assertTrue(consumer.retain_native_videocc(f.run, self.source_root, capture))

        def reset(self):
            f = self.f
            f.before, f.build, f.launch, f.run = copy.deepcopy(self.original_records)
            self.refresh()

        def direct_verify(self, *, enabled=True):
            f = self.f
            def retain(path, wanted):
                self.assertEqual(helper.identity(path), helper.identity_pair(wanted))
            return helper.verify_native_videocc(
                consumer, f.call_args, f.before, f.build, f.launch, f.run, retain,
                native_mdss=True, native_videocc=enabled)

        def invoke(self, *, enabled=True, kinds=("ufs", "usb", "native", "mdss", "memory")):
            f = self.f
            f.seal()
            prior = copy.deepcopy((f.report, f.run))
            options = {
                "native_mdss": True, "native_videocc": enabled,
                "native_qfprom_word_reference": getattr(f.call_args, "native_qfprom_word_reference", None),
                "l3_icc_memory_snapshot_inputs": True, "l3_icc_memory_snapshot_extract": True,
            }
            result = {}
            for kind in kinds:
                if kind == "native":
                    result.update(helper.finish_native_references(
                        f.call_args, f.report, f.before, f.build, f.launch, f.run, f.common, **options))
                else:
                    function = (helper.finish_l3_icc_memory_extract if kind == "memory" else
                                getattr(helper, "finish_" + kind + "_reference"))
                    extra = {"usb_model_inputs": True, "native_qce_bwmon": True} if kind in ("ufs", "usb") else {}
                    result[kind] = function(
                        f.call_args, f.report, f.before, f.build, f.launch, f.run, f.common, **extra, **options)
            self.assertEqual((f.report, f.run), prior)
            return result

        def test_videocc_default_is_inert_and_unknown_or_mixed_selectors_reject(self):
            def no_read(*positional, **keywords):
                raise AssertionError("unselected VIDEOCC must not read sources or load its API")
            with patch.object(helper, "regular_read", side_effect=no_read), \
                    patch.object(helper, "read_native_videocc_sources", side_effect=no_read):
                self.assertEqual(helper.native_videocc_options(False), {})
                self.assertIsNone(helper.reviewed_native_videocc_configuration(
                    SimpleNamespace(), False, native_mdss=False))
                self.assertIsNone(helper.verify_native_videocc(
                    SimpleNamespace(), SimpleNamespace(), *self.default_records,
                    no_read, native_mdss=True, native_videocc=False))
            for value in (None, 0, 1, "true", [], {}):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    helper.native_videocc_options(value, native_mdss=True)
            for mdss in (False, 0, 1, "true"):
                with self.subTest(mdss=mdss), self.assertRaises(ValueError):
                    helper.native_videocc_options(True, native_mdss=mdss)
            with self.assertRaisesRegex(ValueError, "reviewed VIDEOCC interface"):
                helper.reviewed_native_videocc_configuration(SimpleNamespace(), True, native_mdss=True)
            for phase in range(4):
                for key in helper.NATIVE_VIDEOCC_FIELDS:
                    records = copy.deepcopy(self.default_records)
                    records[phase][key] = None
                    with self.subTest(phase=phase, key=key), self.assertRaises(ValueError):
                        helper.verify_native_videocc(
                            SimpleNamespace(), SimpleNamespace(), *records, no_read,
                            native_mdss=True, native_videocc=False)

        def test_videocc_prepare_uses_real_public_config_and_keeps_runtime_fields_absent(self):
            import zipfile
            f = self.f
            case = f.out / "authored-videocc-prepare"
            case.mkdir()
            archive_path = case / "bundle.zip"
            with zipfile.ZipFile(archive_path, "x") as archive:
                for leaf, raw in f.payload.items():
                    archive.writestr(leaf, raw)
            archive_id = helper.identity(archive_path)
            metadata = {"id": helper.BUNDLE_ARTIFACT_ID,
                        "name": f"tb371fc-icc-kernel-{helper.BUNDLE_RUN_ID}-1",
                        "size_in_bytes": archive_id["bytes"], "digest": "sha256:" + archive_id["sha256"],
                        "expired": False, "workflow_run": {
                            "id": helper.BUNDLE_RUN_ID, "head_sha": helper.BUNDLE_HEAD_COMMIT}}
            run = {"id": helper.BUNDLE_RUN_ID, "head_sha": helper.BUNDLE_HEAD_COMMIT, "run_attempt": 1,
                   "event": helper.BUNDLE_EVENT, "status": "completed", "conclusion": "success",
                   "repository": {"full_name": "cyjin-yl/TB371FC-6.12", "private": False}}
            repository = {"full_name": "cyjin-yl/TB371FC-6.12", "private": False, "visibility": "public"}
            for name, value in (("artifact.json", metadata), ("run.json", run), ("repository.json", repository)):
                helper.write_json(case / name, value)
            call = SimpleNamespace(linux_repo=f.call_args.linux_repo, bundle_archive=archive_path,
                                   bundle_metadata=case / "artifact.json", bundle_run_metadata=case / "run.json",
                                   bundle_repository_metadata=case / "repository.json")
            output = case / "out"; output.mkdir()
            observed = {}
            helper.READ_SNAPSHOTS.clear()
            with patch.object(helper, "BUNDLE_ZIP_ID", archive_id):
                summary = helper.prepare_bundle(
                    call, output, observed, native_mdss=True, native_videocc=True,
                    l3_icc_memory_snapshot_inputs=True, l3_icc_memory_snapshot_extract=True)
            self.assertEqual(len(observed["bundle_leaves"]), 35)
            self.assertEqual(summary["new_signed_module_count"], 28)
            self.assertEqual(observed["native_videocc_configuration"], self.selected)
            self.assertEqual(observed["native_videocc_kernel"], consumer.check_native_videocc_kernel(f.payload))
            for key in ("native_videocc_dt", "native_videocc_sources", "native_videocc_retention"):
                self.assertNotIn(key, observed)
            self.assertEqual(observed["native_mdss_kernel"], consumer.check_native_mdss_kernel(f.payload))
            self.assertNotIn("native_videocc_dt", f.before)
            self.assertNotIn("native_videocc_sources", f.build)
            self.assertNotIn("native_videocc_retention", f.launch)

        def test_videocc_all_five_children_and_memory_use_real_payloads_and_same_seven_fds(self):
            f = self.f
            calls = []
            actual_payload = consumer.check_native_qbw_payloads
            def payload(*positional, **keywords):
                calls.append(keywords.get("native_videocc"))
                return actual_payload(*positional, **keywords)
            with patch.object(consumer, "check_native_qbw_payloads", side_effect=payload):
                children = self.invoke()
            self.assertGreaterEqual(len(calls), 10)
            self.assertTrue(all(value is True for value in calls))
            self.assertEqual(set(children), {"ufs", "usb", "qce_native_hash", "bwmon_native", "mdss", "memory"})
            for name, child in children.items():
                if name == "memory":
                    f.assert_extract_complete(child)
                else:
                    self.assertIs(child["passed"], True, child)
                    self.assertIs(child["native_videocc_retention_verified"], True)
                self.assertIs(child["verification_completed"], True, child)
                inputs = child["native_videocc_inputs"]
                self.assertEqual(inputs["configuration"], self.selected)
                self.assertEqual(len(inputs["finish_file_observations"]), 6)
                self.assertFalse(inputs["runtime_fd_inode_independently_reverified"])
                for key in helper.NATIVE_VIDEOCC_FALSE_FIELDS:
                    self.assertIs(inputs[key], False)
            argv = f.run["guard_validated_argv"]
            for value in self.GLOBALS:
                self.assertEqual(argv.count(value), 1)
                self.assertEqual(argv[argv.index(value) - 1], "-global")
            self.assertNotIn("video_cc_sm8250_driver_init", argv[argv.index("-append") + 1])
            self.assertIn("clk_disable_unused", argv[argv.index("-append") + 1])
            self.assertEqual(f.fd_roles(), f.default_fds)
            self.assertEqual(len(set(f.fd_roles())), 7)
            for descriptor in f.fd_roles():
                with self.assertRaises(OSError):
                    os.fstat(descriptor)
            self.assertEqual(f.run["error"], "authored strict CPU/L3 rejection")
            self.assertIs(f.run["guest_checks_completed"], False)

        def test_videocc_phase_metadata_and_actual_kernel_or_dt_mismatch_reject(self):
            f = self.f
            changes = (
                (0, "native_videocc_dt", {}),
                (1, "native_videocc_sources", {}),
                (1, "native_videocc_retention", {}),
                (2, "native_videocc_retention", {"verified": True, "source_count": 6}),
                (3, "native_videocc_retention", {"verified": 1, "source_count": 6}),
                (3, "native_videocc_sources", {}),
                (1, "native_videocc_kernel", {}),
                (2, "native_videocc_dt", {}),
                (0, "native_videocc_configuration", None),
            )
            for phase, key, value in changes:
                with self.subTest(phase=phase, key=key):
                    self.reset()
                    (f.before, f.build, f.launch, f.run)[phase][key] = value
                    with self.assertRaises(ValueError):
                        self.direct_verify()
            self.reset()
            for child in self.invoke(enabled=False).values():
                f.assert_rejected(child)
            self.reset()
            path = f.inputs / "icc-bundle/config"
            original = path.read_bytes()
            changed = original.replace(b"CONFIG_SM_VIDEOCC_8250=y\n", b"CONFIG_SM_VIDEOCC_8250=m\n")
            self.assertNotEqual(changed, original)
            try:
                path.write_bytes(changed)
                f.before["bundle_leaves"]["config"] = helper.raw_identity(changed)
                with self.assertRaisesRegex(ValueError, "built-in SM8250 VIDEOCC"):
                    self.direct_verify()
            finally:
                path.write_bytes(original)
            self.reset()
            original_clock = f.nodes[self.VIDEO]["clocks"]
            try:
                f.nodes[self.VIDEO]["clocks"] = struct.pack(">6I", 43, 195, 61, 0, 61, 1)
                with self.assertRaisesRegex(ValueError, "parent joins"):
                    self.direct_verify()
            finally:
                f.nodes[self.VIDEO]["clocks"] = original_clock

        def test_videocc_guard_command_rejects_missing_duplicate_or_legacy_blacklist(self):
            f = self.f
            for mutation in ("missing", "duplicate", "blacklist"):
                with self.subTest(mutation=mutation):
                    self.reset()
                    for record in (f.launch, f.run):
                        for key in ("argv", "guard_validated_argv"):
                            command = record[key]
                            if mutation == "missing":
                                index = command.index(self.GLOBALS[1])
                                del command[index - 1:index + 1]
                            elif mutation == "duplicate":
                                command += ["-global", self.GLOBALS[0]]
                            else:
                                index = command.index("-append") + 1
                                command[index] = command[index].replace(
                                    "initcall_blacklist=", "initcall_blacklist=video_cc_sm8250_driver_init,")
                    for kind, child in self.invoke(kinds=("mdss", "memory")).items():
                        f.assert_rejected(child)
                        self.assertEqual(child["stage"],
                                         "guard-and-descriptors" if kind == "mdss" else "shared-inputs")

        def test_videocc_six_sources_and_late_byte_or_inode_changes_are_rejected(self):
            f = self.f
            for name in helper.NATIVE_VIDEOCC_SOURCE_IDS:
                path = self.source_root / name
                original = path.read_bytes()
                with self.subTest(missing=name):
                    path.unlink()
                    try:
                        with self.assertRaises(OSError):
                            self.direct_verify()
                    finally:
                        path.write_bytes(original)
                with self.subTest(symlink=name):
                    target = path.with_name(path.name + ".target")
                    path.rename(target)
                    path.symlink_to(target.name)
                    try:
                        with self.assertRaises(OSError):
                            self.direct_verify()
                    finally:
                        path.unlink()
                        target.rename(path)
            target = self.source_root / next(iter(helper.NATIVE_VIDEOCC_SOURCE_IDS))
            original = target.read_bytes()
            parsers = {"ufs": "validate_ufs_reference_log", "usb": "validate_usb_reference_log",
                       "native": "validate_native_qbw_log", "mdss": "validate_native_mdss_log"}
            for kind, name in parsers.items():
                for mutation in ("bytes", "inode"):
                    with self.subTest(child=kind, mutation=mutation):
                        self.reset()
                        actual, parsed = getattr(consumer, name), []
                        def late_change(*positional, **keywords):
                            result = actual(*positional, **keywords)
                            parsed.append(True)
                            if mutation == "bytes":
                                target.write_bytes(original + b"\n")
                            else:
                                replacement = target.with_name(target.name + ".replacement")
                                replacement.write_bytes(original)
                                os.replace(replacement, target)
                            return result
                        try:
                            with patch.object(consumer, name, side_effect=late_change):
                                children = self.invoke(kinds=(kind,))
                            self.assertEqual(parsed, [True])
                            for child in children.values():
                                f.assert_rejected(child)
                                self.assertEqual(child["stage"], "retention")
                        finally:
                            target.write_bytes(original)

        def test_videocc_selected_final_payload_and_memory_snapshot_checks_remain_active(self):
            f = self.f
            for name in ("native-mdss-plan.h", "init"):
                path = f.inputs / name
                original = path.read_bytes()
                with self.subTest(payload=name):
                    self.reset()
                    actual, parsed = consumer.validate_native_mdss_log, []
                    def late_change(*positional, **keywords):
                        result = actual(*positional, **keywords)
                        parsed.append(True)
                        path.write_bytes(original + b"\n")
                        return result
                    try:
                        with patch.object(consumer, "validate_native_mdss_log", side_effect=late_change):
                            child = self.invoke(kinds=("mdss",))["mdss"]
                        self.assertEqual(parsed, [True])
                        f.assert_rejected(child)
                        self.assertEqual(child["stage"], "retention")
                    finally:
                        path.write_bytes(original)
            snapshot = f.out / "guest" / helper.L3_MEMORY_SNAPSHOT_NAME
            source = self.source_root / next(iter(helper.NATIVE_VIDEOCC_SOURCE_IDS))
            source_raw = source.read_bytes()
            for which in ("snapshot", "source"):
                for mutation in ("bytes", "inode"):
                    with self.subTest(target=which, mutation=mutation):
                        self.reset()
                        function_name = ("verify_l3_icc_diagnostic_inputs" if which == "snapshot" else
                                         "verify_native_videocc")
                        actual, calls = getattr(helper, function_name), []
                        def late_change(*positional, **keywords):
                            calls.append(keywords.get("native_videocc"))
                            if len(calls) == 2:
                                target = snapshot if which == "snapshot" else source
                                raw = target.read_bytes()
                                if mutation == "bytes":
                                    target.write_bytes(raw + b"\n")
                                else:
                                    replacement = target.with_name(target.name + ".replacement")
                                    replacement.write_bytes(raw)
                                    os.replace(replacement, target)
                            return actual(*positional, **keywords)
                        try:
                            with patch.object(helper, function_name, side_effect=late_change):
                                child = self.invoke(kinds=("memory",))["memory"]
                            self.assertEqual(calls, [True, True])
                            f.assert_rejected(child)
                            self.assertFalse(child["diagnostic_available"])
                            self.assertEqual(child["stage"], "retention")
                        finally:
                            source.write_bytes(source_raw)

        def test_videocc_word_and_memory_children_are_sealed_before_the_original_strict_failure(self):
            f = self.f
            f.enable_qfprom_word()
            self.bind_command()
            self.refresh()
            original_capture = f.capture_inputs
            def author_capture():
                original_capture()
                f.observe_extraction()
            with patch.object(f, "capture_inputs", side_effect=author_capture):
                MdssFinishFixtures.test_whole_finish_retains_independent_mdss_before_strict_l3_rejection(f)
            for key in ("ufs_reference", "usb_reference", "qce_native_hash", "bwmon_native", "mdss_native"):
                child = f.report[key]
                self.assertIs(child["passed"], True, child)
                self.assertIs(child["native_videocc_retention_verified"], True)
                self.assertIs(child["native_qfprom_word_reference_retention_verified"], True)
            f.assert_extract_complete(f.report["l3_icc_memory_snapshot_extract"])
            self.assertIs(f.report["passed"], False)
            self.assertIs(f.run["guest_checks_completed"], False)
            self.assertEqual(f.run["error"], "authored strict CPU/L3 rejection")

        def test_videocc_timeout_cannot_turn_failure_serial_into_an_original_snapshot(self):
            f = self.f
            f.run["error"] = "authored 600 second timeout"
            f.run.pop("qemu_exit_code")
            f.run.pop("qemu_binary_unchanged")
            f.run["observation_snapshot_identities"] = {}
            f.run["failure_observation_artifacts"] = {
                "serial": {**helper.observation(f.serial), "qualified": False}}
            snapshot = f.out / "guest" / helper.L3_MEMORY_SNAPSHOT_NAME
            with patch.object(consumer, "load_guard", side_effect=AssertionError("timeout must not decode")):
                self.assertFalse(consumer.retain_l3_icc_memory_extract(
                    f.run, None, f.out / "guest", f.inputs, f.payload, f.extract_capture))
                snapshot.unlink()
                child = self.invoke(kinds=("memory",))["memory"]
            f.assert_rejected(child)
            self.assertFalse(child["diagnostic_available"])
            self.assertEqual(f.run["error"], "authored 600 second timeout")
            self.assertFalse(snapshot.exists())


    class NativeVenusRuntimeFixtures(unittest.TestCase):
        """Owned full-N files and real parsers; no producer, compiler or guest runs.

        The existing fixture supplies the real guard, seven closed descriptor
        roles, disk bytes, authored full-DT decode and six owned VIDEOCC sources.
        The Linux runtime fixture supplies the admitted N32 manifest, all four
        generated headers, ELF-shaped leaves, complete newc and protocol bytes.
        External artifact/source pins are replaced only with these owned bytes.
        No payload checker, module plan, serial validator or retainer is mocked.
        """
        OPTIONS = dict(native_mdss=True, native_videocc=True, native_venus=True,
                       l3_icc_memory_snapshot_inputs=True, l3_icc_memory_snapshot_extract=True)
        OLD_CHILDREN = ("ufs", "usb", "qce_native_hash", "bwmon_native", "mdss")

        def setUp(self):
            v = self.v = VideoccRuntimeFixtures("runTest")
            v.setUp()
            self.addCleanup(v.doCleanups)
            f = self.f = v.f
            self.old_records = copy.deepcopy((f.before, f.build, f.launch, f.run))
            owned = self.owned = venus_runtime_fixtures.NativeVenusRuntimeTests("runTest")
            with patch.object(venus_runtime_fixtures, "make_bundle", side_effect=trace_runtime_bundle):
                owned.setUp()
            self.addCleanup(owned.doCleanups)
            owned.manifest["producer"].update(commit=helper.BUNDLE_PRODUCER_COMMIT,
                                               tree=helper.BUNDLE_PRODUCER_TREE)
            owned.manifest["source_commit"] = helper.BUNDLE_SOURCE_COMMIT
            owned.pin = venus_runtime_fixtures.fixture.hash22.save_record(owned.bundle, owned.manifest)
            # Every path removed here is inside this test's TemporaryDirectory.
            # Recreate the same pathname so the original seven FD roles remain.
            shutil.rmtree(f.inputs)
            f.inputs.mkdir()
            authored_build, f.payload = owned.owned_build(f.inputs)
            for name in ("init", helper.NATIVE_PROBE):
                (f.inputs / name).chmod(0o755)
            f.build = {**f.build, **authored_build}
            for function, (key, _) in venus_runtime_fixtures.DT_FIELDS.items():
                check = getattr(consumer, function)
                f.build[key] = check(f.inputs / "consumer.dtb", helper.NATIVE_SID) if (
                    function == "check_native_qbw_dtb") else check(f.inputs / "consumer.dtb")
            f.bundle = f.build["icc_kernel_bundle"]
            f.pin = f.bundle["manifest"]["sha256"]
            f.build["inputs"]["new_kernel"] = f.bundle["public_files"]["Image"]
            f.build["cpufreq_dt_sources"] = {"authored_full_dt_decode": helper.raw_identity(b"owned complete-DT boundary")}
            self.manifest = json.loads(f.payload["bundle.json"])
            self.root_plan = f.build["native_venus_plan"]
            self.compiled = f.build["native_venus_compile_headers"]
            self.assertEqual(self.root_plan["selected_module_count"], 32)
            self.assertEqual(len(f.payload), 39)
            selected = tuple(self.manifest["venus_core_inputs"]["selection"]["resolved_modules"])
            public = set(f.payload) - {"bundle.json"}
            pins = {
                "VENUS_MODULES": selected, "VENUS_PUBLIC_LEAVES": public,
                "VENUS_BUNDLE_LEAVES": set(f.payload),
                "VENUS_BUNDLE_MANIFEST_ID": helper.raw_identity(f.payload["bundle.json"]),
                "VENUS_PUBLIC_PINS": {name: helper.raw_identity(f.payload[name])
                                     for name in helper.VENUS_PUBLIC_PINS},
                "VENUS_SOURCE_INVENTORY_SHA256":
                    f.bundle["l3_icc_memory_snapshot_inputs"]["producer_source_only_inventory_sha256"],
            }
            for name, value in pins.items():
                f.stack.enter_context(patch.object(helper, name, value))
            shutil.rmtree(f.out / "icc-bundle")
            shutil.copytree(f.inputs / "icc-bundle", f.out / "icc-bundle")
            f.usb_plan = self.compiled["base_plans"]["usb"]
            f.plan = self.compiled["base_plans"]["qbw"]
            f.mdss_plan = self.compiled["base_plans"]["mdss"]
            f.whole = self.compiled["msm_root_plan"]
            f.probe = f.build["native_qce_bwmon_probe"]
            f.usb_header = (f.inputs / "usb-module-plan.h").read_bytes()
            f.native_header = (f.inputs / "native-qce-bwmon-plan.h").read_bytes()
            f.mdss_header = (f.inputs / "native-mdss-plan.h").read_bytes()
            f.mdss_kernel = f.build["native_mdss_kernel"]
            forbidden_prepare = (*helper.NATIVE_VENUS_FIELDS[2:],
                                 "usb_reference_configuration", "native_qce_bwmon_configuration",
                                 "native_mdss_configuration", "usb_module_plan", "native_qce_bwmon_plan",
                                 "native_mdss_plan", "usb_module_header", "native_qce_bwmon_header",
                                 "native_mdss_header")
            for key in forbidden_prepare:
                f.before.pop(key, None)
            f.before.update(
                bundle_source_run=helper.bundle_source_receipt(helper.selected_bundle_cohort(
                    native_venus=True, l3_icc_memory_snapshot_inputs=True)),
                icc_kernel_bundle=copy.deepcopy(f.bundle),
                bundle_leaves=helper.bundle_snapshot(f.out / "icc-bundle",
                    native_qce_bwmon=True, native_mdss=True, native_venus=True),
                native_venus_configuration=copy.deepcopy(f.build["native_venus_configuration"]),
                native_venus_plan=copy.deepcopy(self.root_plan),
                native_mdss_kernel=copy.deepcopy(f.mdss_kernel),
                native_videocc_kernel=copy.deepcopy(f.build["native_videocc_kernel"]),
                usb_kernel_config=copy.deepcopy(f.bundle["usb_required_config"]))
            shared = (*helper.NATIVE_VENUS_FIELDS[:6],
                      "icc_kernel_bundle", "usb_reference_configuration", "usb_module_plan",
                      "native_qce_bwmon_configuration", "native_qce_bwmon_plan",
                      "native_qce_bwmon_header", "native_qce_bwmon_probe", "native_qce_bwmon_sources",
                      "native_qce_bwmon_dt", "native_mdss_configuration", "native_mdss_plan",
                      "native_mdss_header", "native_mdss_kernel", "native_mdss_dt",
                      "native_videocc_configuration", "native_videocc_kernel", "native_videocc_dt",
                      "usb_dt_contract", "ufs_kernel_config", "artifacts",
                      *helper.L3_MEMORY_EXTRACT_FIELDS[:2])
            for record in (f.launch, f.run):
                for key in shared:
                    record[key] = copy.deepcopy(f.build[key])
                # The actual Linux run copies the four-header binding, but no
                # top-level USB header identity into either launch or run.
                record.pop("usb_module_header", None)
                record["launch_artifacts"] = {name: f.build["artifacts"][name]
                                              for name in f.run["launch_fds"]}
            for name in f.run["launch_fds"]:
                shutil.copyfile(f.inputs / name, f.out / "guest/launch-artifacts" / name)
            f.call_args.native_venus = True
            f.call_args.native_videocc = True
            self.initial_argv = copy.deepcopy((f.launch["argv"], f.run["argv"]))
            self.initial_fds = f.fd_roles()
            self.refresh()
            self.records = copy.deepcopy((f.before, f.build, f.launch, f.run))

        def capture(self):
            f = self.f
            f.write_if_changed("inputs/build.json", f.build)
            self.venus_capture, f.capture, f.mdss_capture = self.owned.captures(f.inputs, f.build)
            f.extract_capture = consumer.l3_icc_memory_extract_capture(f.inputs, f.build)
            for record in (f.launch, f.run):
                record["native_venus_input_capture"] = copy.deepcopy(self.venus_capture)
                record["native_qce_bwmon_input_capture"] = copy.deepcopy(f.capture)
                record["native_mdss_input_capture"] = copy.deepcopy(f.mdss_capture)
                record[helper.L3_MEMORY_EXTRACT_FIELDS[2]] = copy.deepcopy(f.extract_capture)

        def refresh(self, *, module_error=None, pending=None):
            f = self.f
            self.capture()
            word = getattr(f.call_args, "native_qfprom_word_reference", None)
            if word is not None:
                word_capture = consumer.native_qfprom_word_capture(f.call_args.qemu_source)
                self.assertTrue(consumer.retain_native_qfprom_word(
                    f.run, f.call_args.qemu_source, word_capture))
            raw = self.owned.serial(f.build, module_error=module_error, pending=pending)
            if pending is not None:
                # A non-returning load cannot emit the later transport. Retain
                # only the actual authored prefix through that module_begin.
                marker = (consumer.NATIVE_VENUS_MARKER + "record=module_begin index=" +
                          str(pending) + " ").encode("ascii")
                begin = raw.index(marker)
                raw = raw[:raw.index(b"\n", begin) + 1]
            f.serial = raw
            f.serial_path.write_bytes(raw)
            original = consumer.read_observation_snapshot(
                f.serial_path, consumer.PDC_TRACE_MAX_BYTES, "authored normal native Venus serial")
            observations = {"serial": original}
            f.run["observation_snapshot_identities"] = {"serial": original[1]}
            f.run["guest_checks_completed"] = False
            f.run["error"] = "authored strict CPU/L3 rejection"
            consumer.retain_usb_reference(
                f.run, observations, f.serial_path, True, f.usb_plan, f.pin,
                f.inputs / "icc-bundle", f.payload, native_qce_bwmon=True, native_mdss=True,
                native_venus_plan=self.root_plan, native_venus_probe=f.probe)
            consumer.retain_native_qbw(
                f.run, observations, f.serial_path, True, f.plan, f.usb_plan, f.pin, f.probe,
                f.inputs / "icc-bundle", f.payload, f.capture, native_mdss=True,
                native_venus_plan=self.root_plan)
            consumer.retain_native_mdss(
                f.run, observations, f.serial_path, True, f.mdss_plan, f.whole,
                f.usb_plan, f.plan, f.pin, f.probe, f.inputs / "icc-bundle", f.payload,
                f.capture, f.mdss_capture, native_venus_plan=self.root_plan)
            f.run["ufs_reference"] = {
                "passed": True, "retained_serial_verified": True, "synthetic_lun": 0,
                "launch_inputs_verified": True, "host_payload_verified": True,
                "initial_disk": f.disk_initial, "final_disk": f.disk_final,
                "serial": original[1], **consumer.validate_ufs_reference_log(raw)}
            snapshot = f.out / "guest" / helper.L3_MEMORY_SNAPSHOT_NAME
            if snapshot.exists():
                snapshot.unlink()
            consumer.retain_l3_icc_memory_extract(
                f.run, original, f.out / "guest", f.inputs, f.payload, f.extract_capture)
            serial_capture = consumer.native_venus_observation_capture(f.serial_path, raw)
            consumer.retain_native_venus(
                f.run, original, f.out / "guest", f.inputs, f.build, f.payload,
                self.venus_capture, f.capture, f.mdss_capture, serial_capture,
                native_qfprom_word_reference=word, native_videocc=True,
                native_venus_firmware_inputs=getattr(f.call_args, "native_venus_firmware_inputs", False),
                native_venus_firmware_directory=getattr(f.call_args, "native_venus_firmware_directory", None))
            capture = consumer.native_videocc_capture(self.v.source_root)
            self.assertTrue(consumer.retain_native_videocc(f.run, self.v.source_root, capture))
            self.assertEqual((f.launch["argv"], f.run["argv"]), self.initial_argv)
            self.assertEqual(f.fd_roles(), self.initial_fds)

        def reset(self):
            f = self.f
            f.before, f.build, f.launch, f.run = copy.deepcopy(self.records)
            f.call_args.native_qfprom_word_reference = None
            self.initial_argv = copy.deepcopy((f.launch["argv"], f.run["argv"]))
            self.refresh()

        def enable_word(self):
            f = self.f
            word = helper.NATIVE_QFPROM_WORD
            selected = consumer.native_qfprom_word_configuration(
                word, helper.PROFILE, native_mdss=True)
            source_capture = consumer.native_qfprom_word_capture(f.call_args.qemu_source)
            identities = {name: row["identity"] for name, row in
                          helper.read_native_qfprom_word_sources(f.call_args.qemu_source).items()}
            self.assertEqual(identities, helper.NATIVE_QFPROM_WORD_SOURCE_IDS)
            for record in (f.before, f.build, f.launch, f.run):
                record["native_qfprom_word_reference"] = copy.deepcopy(selected)
            for record in (f.before, f.launch, f.run):
                record["native_qfprom_word_reference_sources"] = copy.deepcopy(identities)
            retained = {}
            self.assertTrue(consumer.retain_native_qfprom_word(
                retained, f.call_args.qemu_source, source_capture))
            f.before["native_qfprom_word_reference_retention"] = copy.deepcopy(
                retained["native_qfprom_word_reference_retention"])
            f.call_args.native_qfprom_word_reference = word
            self.v.bind_command()
            self.initial_argv = copy.deepcopy((f.launch["argv"], f.run["argv"]))
            self.refresh()
            return selected

        def invoke(self, *kinds, enabled=True):
            f = self.f
            f.seal()
            prior = copy.deepcopy((f.report, f.run))
            options = {**self.OPTIONS, "native_venus": enabled,
                       "native_qfprom_word_reference":
                           getattr(f.call_args, "native_qfprom_word_reference", None),
                       "native_venus_firmware_inputs": getattr(f.call_args, "native_venus_firmware_inputs", False),
                       "native_venus_firmware_directory": getattr(f.call_args, "native_venus_firmware_directory", None)}
            children = {}
            for kind in kinds or ("venus",):
                if kind == "native":
                    children.update(helper.finish_native_references(
                        f.call_args, f.report, f.before, f.build, f.launch, f.run, f.common, **options))
                    continue
                function = (helper.finish_native_venus if kind == "venus" else
                            helper.finish_l3_icc_memory_extract if kind == "memory" else
                            getattr(helper, "finish_" + kind + "_reference"))
                extra = {"usb_model_inputs": True, "native_qce_bwmon": True} if kind in ("ufs", "usb") else {}
                children[kind] = function(
                    f.call_args, f.report, f.before, f.build, f.launch, f.run, f.common, **extra, **options)
            self.assertEqual((f.report, f.run), prior)
            return children

        def assert_observation(self, child, *, complete=True, zero=True):
            self.assertEqual(child.get("diagnostic_available"), True, child)
            self.assertIs(child["verification_completed"], complete, child)
            self.assertIs(child["passed"], False)
            self.assertIs(child["probe_result_available"], False)
            self.assertIsNone(child["probe_errno"])
            for key in helper.NATIVE_VENUS_FALSE_FIELDS:
                self.assertIs(child[key], False)
            self.assertIs(child["observation"]["protocol_complete"], complete)
            self.assertIs(child["observation"]["required_module_receipts_zero"], zero)
            self.assertFalse(child["runtime_fd_inode_independently_reverified"])
            self.assertFalse(child["runtime_pass_fds_independently_observed"])

        def prepare_owned(self, name, *, extra_leaf=False, changed_manifest=False, firmware_inputs=False):
            import zipfile
            f = self.f
            case = f.out / name
            case.mkdir()
            archive = case / "authored.zip"
            with zipfile.ZipFile(archive, "x") as stream:
                for leaf, raw in f.payload.items():
                    stream.writestr(leaf, raw)
                if extra_leaf:
                    stream.writestr("modules/extra.ko", b"authored unselected module")
            archive_id = helper.identity(archive)
            metadata = {
                "id": helper.BUNDLE_ARTIFACT_ID, "name": f"tb371fc-icc-kernel-{helper.BUNDLE_RUN_ID}-1",
                "size_in_bytes": archive_id["bytes"], "digest": "sha256:" + archive_id["sha256"],
                "expired": False, "workflow_run": {"id": helper.BUNDLE_RUN_ID, "head_sha": helper.BUNDLE_HEAD_COMMIT}}
            run = {"id": helper.BUNDLE_RUN_ID, "head_sha": helper.BUNDLE_HEAD_COMMIT, "run_attempt": 1,
                   "event": helper.BUNDLE_EVENT, "status": "completed", "conclusion": "success",
                   "repository": {"full_name": "cyjin-yl/TB371FC-6.12", "private": False}}
            repository = {"full_name": "cyjin-yl/TB371FC-6.12", "private": False, "visibility": "public"}
            for leaf, value in (("metadata.json", metadata), ("run.json", run), ("repository.json", repository)):
                helper.write_json(case / leaf, value)
            args = SimpleNamespace(
                linux_repo=f.call_args.linux_repo, bundle_archive=archive, bundle_metadata=case / "metadata.json",
                bundle_run_metadata=case / "run.json", bundle_repository_metadata=case / "repository.json")
            output = case / "out"
            output.mkdir()
            report = {}
            pin = dict(helper.VENUS_BUNDLE_MANIFEST_ID)
            if changed_manifest:
                pin["sha256"] = "0" * 64
            helper.READ_SNAPSHOTS.clear()
            with patch.object(helper, "BUNDLE_ZIP_ID", archive_id), \
                    patch.object(helper, "VENUS_BUNDLE_MANIFEST_ID", pin):
                summary = helper.prepare_bundle(
                    args, output, report, native_mdss=True, native_videocc=True, native_venus=True,
                    l3_icc_memory_snapshot_inputs=True, l3_icc_memory_snapshot_extract=True,
                    native_venus_firmware_inputs=firmware_inputs,
                    native_venus_firmware_directory=(output.parent / helper.NATIVE_VENUS_FIRMWARE_DIRECTORY
                                                     if firmware_inputs else None))
            return summary, report, output


        def test_venus_explicit_selector_and_default_do_not_read_new_api(self):
            absent = SimpleNamespace()
            self.assertEqual(helper.native_venus_options(False), {})
            self.assertIsNone(helper.reviewed_native_venus_configuration(absent, False))
            self.assertIsNone(helper.verify_native_venus_inputs(absent, None, {}, {}, {}, {}, None, None))
            for value in (0, 1, None, "true", [], {}):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    helper.native_venus_options(value, native_mdss=True)
            with self.assertRaises(ValueError):
                helper.native_venus_options(True, native_mdss=False)
            for key in helper.NATIVE_VENUS_FIELDS:
                with self.subTest(orphan=key), self.assertRaises(ValueError):
                    helper.verify_native_venus_inputs(absent, None, {}, {key: None}, {}, {}, None, None)
            for key in ("native_mdss", "native_videocc", "memory_inputs", "memory_extract"):
                options = dict(native_mdss=True, native_videocc=True, memory_inputs=True, memory_extract=True)
                options[key] = False
                with self.subTest(required=key), self.assertRaises(ValueError):
                    helper.reviewed_native_venus_configuration(consumer, True, **options)

        def test_venus_prepare_uses_complete_owned_39_leaves_without_inventing_probe(self):
            summary, report, out = self.prepare_owned("venus-prepare")
            self.assertEqual(summary, self.f.bundle)
            self.assertEqual(report["icc_kernel_bundle"], summary)
            self.assertEqual(report["native_venus_plan"], self.root_plan)
            self.assertEqual(report["bundle_leaves"], self.f.before["bundle_leaves"])
            self.assertEqual(len(report["bundle_leaves"]), 39)
            self.assertEqual(summary["new_signed_module_count"], 32)
            self.assertEqual(helper.bundle_snapshot(
                out / "icc-bundle", native_qce_bwmon=True, native_mdss=True, native_venus=True),
                self.f.before["bundle_leaves"])
            for key in (*helper.NATIVE_VENUS_FIELDS[2:], "usb_module_plan", "native_qce_bwmon_plan",
                        "native_mdss_plan", "usb_module_header", "native_qce_bwmon_header",
                        "native_mdss_header", "native_qce_bwmon_probe"):
                self.assertNotIn(key, report)
            for label, changes in (("extra", {"extra_leaf": True}), ("manifest", {"changed_manifest": True})):
                with self.subTest(kind=label), self.assertRaises(ValueError):
                    self.prepare_owned("venus-prepare-" + label, **changes)

        def test_venus_all_existing_children_and_memory_use_real_same_n_inputs(self):
            f = self.f
            before = copy.deepcopy((f.before, f.build, f.launch, f.run))
            children = self.invoke("ufs", "usb", "native", "mdss", "memory", "venus")
            self.assertEqual(set(children), {*self.OLD_CHILDREN, "memory", "venus"})
            for name in self.OLD_CHILDREN:
                self.assertIs(children[name]["passed"], True, children[name])
            f.assert_extract_complete(children["memory"])
            self.assert_observation(children["venus"])
            self.assertEqual(children["venus"]["input_verification"]["selected_module_count"], 32)
            self.assertEqual(set(children["venus"]["input_verification"]["header_identities"]),
                             {"usb-module-plan.h", "native-qce-bwmon-plan.h",
                              "native-mdss-plan.h", "native-venus-plan.h"})
            self.assertEqual(len(children["venus"]["input_verification"]["input_capture"]), 4)
            self.assertEqual(children["venus"]["serial"],
                             f.run["observation_snapshot_identities"]["serial"])
            self.assertEqual((f.before, f.build, f.launch, f.run), before)
            self.assertEqual(f.run["error"], "authored strict CPU/L3 rejection")
            self.assertFalse(f.run["guest_checks_completed"])
            self.assertEqual(f.fd_roles(), self.initial_fds)
            self.assertEqual(len(set(self.initial_fds)), 7)
            for fd in self.initial_fds:
                with self.assertRaises(OSError):
                    os.fstat(fd)
            self.assertEqual((f.launch["argv"], f.run["argv"]), self.initial_argv)
            self.assertNotIn("usb_module_header", f.launch)
            self.assertNotIn("usb_module_header", f.run)
            # The workflow selects this word independently of the N32 bundle.
            # Its reviewed source origin remains 4409 while the actual runtime
            # checkout is 39d9; all four current source files are really read.
            old_argv = copy.deepcopy(self.initial_argv)
            selected = self.enable_word()
            self.assertEqual(selected["source_commit"],
                             "4409e9e210450043bd01065cbf1c2e7ce7e553c3")
            self.assertNotEqual(selected["source_commit"], helper.QEMU_COMMIT)
            children = self.invoke("ufs", "usb", "native", "mdss", "memory", "venus")
            for name in self.OLD_CHILDREN:
                self.assertIs(children[name]["passed"], True, children[name])
                self.assertIs(children[name]["native_qfprom_word_reference_retention_verified"], True)
            f.assert_extract_complete(children["memory"])
            self.assert_observation(children["venus"])
            self.assertEqual(children["venus"]["native_qfprom_word_reference_inputs"]["configuration"], selected)
            self.assertEqual(f.fd_roles(), self.initial_fds)
            for prior, current in zip(old_argv, self.initial_argv):
                self.assertEqual(len(prior), len(current))
                slot = prior.index("-machine") + 1
                without_word = list(current)
                without_word[slot] = without_word[slot].replace(
                    ",qfprom-gpu-enabled=on,qfprom-gpu-speed-bin-word=0x40000000", "")
                self.assertEqual(without_word, prior)
            self.assertEqual(f.run["error"], "authored strict CPU/L3 rejection")

        def test_venus_phase_shapes_and_compiled_views_cannot_be_substituted(self):
            f = self.f
            mutations = (
                lambda: f.before.update(native_venus_header=f.build["native_venus_header"]),
                lambda: f.before.update(usb_module_plan=f.build["usb_module_plan"]),
                lambda: f.build.update(native_venus_input_capture=copy.deepcopy(self.venus_capture)),
                lambda: f.launch.update(native_venus_observation={}),
                lambda: f.build["native_venus_compile_headers"].update(selected_module_count=True),
                lambda: f.run["native_venus_configuration"].update(additional_launch_fds=1),
                lambda: f.build["usb_module_header"].update(sha256="0" * 64),
                lambda: f.run["native_venus_input_capture"][str(f.inputs / "init")]["stat"].update(st_ino=True),
            )
            for index, mutate in enumerate(mutations):
                self.reset()
                mutate()
                with self.subTest(change=index):
                    child = self.invoke()["venus"]
                    self.assertFalse(child["verification_completed"], child)
                    self.assertFalse(child["passed"])
                    self.assertIn("error", child)
            self.reset()
            children = self.invoke("ufs", "usb", "native", "mdss", "memory", "venus", enabled=False)
            for child in children.values():
                self.assertFalse(child.get("passed", False))
                self.assertIn("error", child)

        def test_venus_full_n_payload_and_actual_fourth_header_are_not_legacy_aliases(self):
            f = self.f
            selected = self.manifest["venus_core_inputs"]["selection"]["resolved_modules"]
            new_leaf = next(name for name in selected if name not in consumer.MSM_MODULES)
            for relative in ("icc-bundle/modules/" + new_leaf, "native-venus-plan.h",
                             "initramfs.cpio.gz", helper.NATIVE_PROBE):
                path = f.inputs / relative
                original = path.read_bytes()
                try:
                    path.write_bytes(original + b"owned mutation")
                    with self.subTest(path=relative):
                        child = self.invoke()["venus"]
                        self.assertFalse(child["verification_completed"], child)
                        self.assertIn("error", child)
                finally:
                    path.write_bytes(original)
                    self.reset()
            current = consumer.check_native_venus_payloads(
                f.inputs, f.build, f.pin, native_videocc=True)
            self.assertEqual(current, (f.bundle, f.payload))
            self.assertEqual(set(current[1]), set(helper.VENUS_BUNDLE_LEAVES))

        def test_venus_negative_and_unreturned_receipts_remain_observations(self):
            f = self.f
            load = next(index for index, row in enumerate(self.root_plan["root_modules"])
                        if row["previous_index"] < 0)
            self.refresh(module_error={load: -22})
            child = self.invoke()["venus"]
            self.assert_observation(child, complete=True, zero=False)
            self.assertEqual(child["observation"]["root_modules"][load]["load_rc"], -22)
            self.assertTrue(child["observation"]["root_modules"][load]["returned"])
            self.assertEqual(f.run["error"], "authored strict CPU/L3 rejection")
            self.reset()
            self.refresh(pending=load)
            child = self.invoke()["venus"]
            self.assert_observation(child, complete=False, zero=False)
            pending = child["observation"]["pending_module"]
            self.assertEqual(pending["index"], load)
            self.assertIs(pending["returned"], False)
            for key in ("open_rc", "load_rc", "close_rc"):
                self.assertIsNone(pending[key])
            self.assertEqual(child["stage"], "observed-prefix")
            self.assertFalse(f.run[helper.L3_MEMORY_EXTRACT_FIELDS[3]]["diagnostic_available"])
            self.assertEqual(f.run["error"], "authored strict CPU/L3 rejection")

        def test_venus_timeout_or_failure_only_serial_never_supplies_a_normal_tuple(self):
            f = self.f
            for kind in ("timeout", "missing-original", "nonzero-exit"):
                self.reset()
                if kind == "timeout":
                    f.run["error"] = "QEMU deadline exceeded after 600 seconds; no completion accepted"
                    f.run.pop("qemu_exit_code")
                    f.run.pop("qemu_binary_unchanged")
                elif kind == "nonzero-exit":
                    f.run["qemu_exit_code"] = 1
                f.run["observation_snapshot_identities"] = {}
                f.run["failure_observation_artifacts"] = {
                    "serial": {**helper.observation(f.serial), "qualified": False}}
                # The real retainer is called with no normal tuple, despite a
                # complete named serial file. It must not invoke the parser.
                with patch.object(consumer, "validate_native_venus_log",
                                  side_effect=AssertionError("failure serial is not the original tuple")) as parse:
                    self.assertFalse(consumer.retain_native_venus(
                        f.run, None, f.out / "guest", f.inputs, f.build, f.payload,
                        self.venus_capture, f.capture, f.mdss_capture, None, native_videocc=True))
                    child = self.invoke()["venus"]
                    parse.assert_not_called()
                with self.subTest(kind=kind):
                    self.assertFalse(child["verification_completed"])
                    self.assertFalse(child["diagnostic_available"])
                    self.assertFalse(child["passed"])
                    self.assertIn("error", child)
                    self.assertNotIn("observation", child)
                    if kind == "timeout":
                        self.assertNotIn("qemu_exit_code", f.run)
                        self.assertNotIn("qemu_binary_unchanged", f.run)
                        self.assertEqual(f.run["error"],
                                         "QEMU deadline exceeded after 600 seconds; no completion accepted")

        def test_venus_final_named_source_inputs_and_serial_changes_cannot_pass(self):
            f = self.f
            cases = (
                ("fourth-header", f.inputs / "native-venus-plan.h", "bytes"),
                ("init-inode", f.inputs / "init", "inode"),
                ("fixed-C", consumer.HERE / "mm8013_ktz_consumer_init.c", "bytes"),
                ("build-inode", f.inputs / "build.json", "inode"),
                ("serial-bytes", f.serial_path, "bytes"),
                ("serial-inode", f.serial_path, "inode"),
            )
            actual_retain = consumer.retain_native_venus
            for label, path, mode in cases:
                self.reset()
                saved, permissions = path.read_bytes(), path.stat().st_mode & 0o777
                changed = []
                def mutate_after_actual_retention(*args, **kwargs):
                    result = actual_retain(*args, **kwargs)
                    self.assertTrue(result, args[0].get("native_venus_observation"))
                    self.assertFalse(changed)
                    changed.append(True)
                    if mode == "inode":
                        alternate = path.with_name(path.name + ".owned-replacement")
                        alternate.write_bytes(saved)
                        alternate.chmod(permissions)
                        os.replace(alternate, path)
                    else:
                        path.write_bytes(saved + b"\n")
                    return result
                try:
                    with self.subTest(change=label), patch.object(
                            consumer, "retain_native_venus", side_effect=mutate_after_actual_retention):
                        child = self.invoke()["venus"]
                    self.assertEqual(changed, [True])
                    self.assertFalse(child["verification_completed"], child)
                    self.assertFalse(child["passed"])
                    self.assertIn("error", child)
                    self.assertEqual(f.run["error"], "authored strict CPU/L3 rejection")
                finally:
                    path.write_bytes(saved)
                    path.chmod(permissions)
                    self.reset()

        def test_venus_result_claims_and_report_budget_cannot_promote_probe_success(self):
            f = self.f
            for key in ("verification_completed", "retained_serial_verified", "native_probe_qualified"):
                self.reset()
                f.run["native_venus_observation"][key] = not f.run["native_venus_observation"][key]
                with self.subTest(key=key):
                    child = self.invoke()["venus"]
                    self.assertFalse(child["verification_completed"], child)
                    self.assertFalse(child["passed"])
                    self.assertIn("error", child)
            self.reset()
            # A smaller authored cap exercises the same production fallback;
            # no external limit is increased and no observed dictionary is faked.
            with patch.object(helper, "NATIVE_VENUS_REPORT_MAX", 1024):
                child = self.invoke()["venus"]
            self.assertEqual(child["stage"], "report-budget")
            self.assertLessEqual(len(json.dumps(child, sort_keys=True, allow_nan=False).encode("utf-8")), 1024)
            self.assertFalse(child["diagnostic_available"])
            self.assertFalse(child["verification_completed"])
            self.assertFalse(child["passed"])
            self.assertIn("omitted_report_identity", child)
            self.assertNotIn("observation", child)
            self.assertEqual(f.run["error"], "authored strict CPU/L3 rejection")

        def test_venus_whole_finish_keeps_seven_children_before_original_strict_failure(self):
            f = self.f
            common = {
                "schema": "tb371fc-cpufreq-artifact-runtime-ci-v1", "workflow_event": "push",
                "workflow_ref": helper.BRANCH_REF, "workflow_repository": "cyjin-yl/qemu-tb371fc",
                **{key: f.report[key] for key in (
                    "orchestrator", "workflow_commit", "workflow_run_id", "workflow_run_attempt")}}
            f.report.update(common)
            f.before.update(common, phase="prepare", passed=True,
                            component_execution_repeated=False, guest_executed=False)
            f.before["component_verification"] = {
                name: {"check_count": count, "verdict": True} for name, _, count, _ in helper.COMPONENTS}
            f.before["usb_component_verification"] = {
                "check_count": 48, "verdict": True, "component_execution_repeated": False,
                "native_kernel_probe_observed": False, "physical_usb_attested": False}
            f.before["native_component_verification"] = {
                "qce": {"policy": "QN01", "checks": 40, "children": 54, "migrations": 14,
                        "exit0": 36, "exit1": 18, "verdict": True},
                "bwmon": {"profile_marker": 2, "checks": 11, "verdict": True, "traffic_accounted": False},
                "component_execution_repeated": False, "native_kernel_probe_observed": False,
                "physical_hardware_tested": False, "qemu": helper.ELF_ID}
            f.before["mdss_component_verification"] = {
                "checks": 3, "processes": 2, "stages_per_process": 7, "verdict": True,
                "component_execution_repeated": False, "native_kernel_probe_observed": False,
                "authored_handoff_only": True, "physical_hardware_tested": False, "qemu": helper.ELF_ID}
            for name, constant, key in (("venus-owned-qemu.zip", "ZIP_ID", "archive"),
                                       ("venus-owned-bundle.zip", "BUNDLE_ZIP_ID", "bundle_archive")):
                path = f.out / name
                path.write_bytes(b"owned prior preparation declaration; not an actual artifact")
                ident = helper.identity(path)
                f.before[key] = {"path": str(path), **ident}
                f.stack.enter_context(patch.object(helper, constant, ident))
            f.before["selected_members"] = []
            shutil.copyfile(f.executable, f.out / "qemu-system-aarch64")
            self.capture()
            self.refresh()
            f.seal()
            with self.assertRaisesRegex(ValueError, "Pre/post-launch flags differ"):
                helper.finish(f.call_args, f.report)
            for key in ("ufs_reference", "usb_reference", "qce_native_hash", "bwmon_native", "mdss_native"):
                self.assertIs(f.report[key]["passed"], True, f.report[key])
            f.assert_extract_complete(f.report["l3_icc_memory_snapshot_extract"])
            self.assert_observation(f.report["native_venus_observation"])
            self.assertFalse(f.report["passed"])
            self.assertFalse(f.run["guest_checks_completed"])
            self.assertEqual(f.run["error"], "authored strict CPU/L3 rejection")
            self.assertEqual((f.launch["argv"], f.run["argv"]), self.initial_argv)
            self.assertEqual(f.fd_roles(), self.initial_fds)


        def strict_failure_fixture(self):
            # Reuse the owned full prepare/build/launch setup. Its generic error
            # must still fail the original pre/post gate before this new path.
            self.test_venus_whole_finish_keeps_seven_children_before_original_strict_failure()
            f = self.f
            cpu = fixtures.usb.cpu
            retained = cpu.existing.ConsumerAcceptanceTests("runTest")
            retained.setUp()
            self.addCleanup(retained.doCleanups)
            self.legacy_serial = retained._adc5_28_serial().encode("ascii") + b"\n"
            self.tsens_serial = cpu.tsens.serial_fixture().encode("ascii") + b"\n"
            self.cpu_serial = cpu.serial_fixture().encode("ascii")
            self.original_native_serial = self.owned.serial
            memory_marker = b"TB371FC_L3_ICC_MEMORY_HEX_V1 "
            def full_serial(build, *, module_error=None, pending=None):
                raw = self.original_native_serial(build, module_error=module_error, pending=pending)
                lines = raw.splitlines(keepends=True)
                self.assertEqual(lines[0], b"Booting Linux on physical CPU 0x0000000000\n")
                self.assertTrue(lines[1].startswith(b"Linux version " + helper.BUNDLE_RELEASE.encode("ascii") + b" "))
                self.assertEqual(lines[2], (consumer.MARKER + "step=pid1 actual=1 expected=1\n").encode("ascii"))
                # The old 184 fixture already supplies exactly this PID1 row.
                raw = b"".join(lines[:2] + lines[3:])
                at = raw.index(memory_marker)
                self.assertTrue(at == 0 or raw[at - 1:at] == b"\n")
                return (self.legacy_serial + self.tsens_serial + raw[:at] +
                        self.cpu_serial + raw[at:])
            f.stack.enter_context(patch.object(self.owned, "serial", side_effect=full_serial))
            dt = copy.deepcopy(f.build["dt_contract"])
            dt["tsens_reference"] = consumer.check_tsens_dtb(cpu.tsens.dt_nodes(), cpu.tsens.strings)
            dt["cpufreq_reference"] = consumer.check_cpufreq_dtb(cpu.dt_nodes(), cpu.strings)
            for record in (f.build, f.launch, f.run):
                record["dt_contract"] = copy.deepcopy(dt)
            for record in (f.launch, f.run):
                record["pdc_trace_file_limit_bytes"] = consumer.PDC_TRACE_MAX_BYTES
            prefix = ("\n".join(retained._combined_llcc_trace().splitlines()[:-1]) + "\n" +
                      "\n".join(retained._adc5_multi_trace(
                          revision_counts={0: 3, 2: 4, 4: 3}).splitlines()[:-1]) + "\n" +
                      "\n".join(cpu.tsens.trace_fixture().splitlines()[:-1]) + "\n").encode("ascii")
            cpu_trace = cpu.trace_fixture()
            good_vote = cpu.mmio("write", 0x18590320, 1, "qcom-devfreq-fw-performance", 0).encode("ascii")
            bad_vote = cpu.mmio("write", 0x18590320, 3, "qcom-devfreq-fw-performance", 0).encode("ascii")
            self.assertEqual(cpu_trace.count(good_vote), 1)
            self.passing_trace = prefix + cpu_trace
            self.strict_trace = prefix + cpu_trace.replace(good_vote, bad_vote, 1)
            self.strict_trace_path = f.out / "guest/pdc-mmio.log"
            self.strict_message = None
            self.retain_strict_failure()

        def retain_strict_failure(self, *, establish=True):
            f = self.f
            self.refresh()
            self.strict_trace_path.write_bytes(self.strict_trace)
            if establish:
                # Real old184, PDC/LLCC/ADC/TSENS and CPU55 parsers must all reach
                # the real CPU trace failure. No successful validator is mocked.
                with self.assertRaises(ValueError) as failure:
                    consumer.validate_profile_run(
                        f.serial.decode("ascii"), helper.PROFILE, self.strict_trace_path,
                        consumer.PDC_TRACE_MAX_BYTES, trace_snapshot=self.strict_trace,
                        tsens_configuration=f.run["tsens_reference_configuration"],
                        tsens_dt_contract=f.run["dt_contract"]["tsens_reference"],
                        cpufreq_dt_contract=f.run["dt_contract"]["cpufreq_reference"])
                self.strict_message = str(failure.exception)
                self.assertTrue(self.strict_message.startswith(
                    "selected CPU transition lacks the derived L3 request; "
                    "unresolved ICC sync floor is not a pass; diagnostic="))
            self.assertIsInstance(self.strict_message, str)
            serial_id = helper.observation(f.serial)
            trace_id = helper.observation(self.strict_trace)
            f.run.update(error=self.strict_message, guest_checks_completed=False,
                         observation_snapshot_identities={"serial": serial_id, "trace": trace_id},
                         failure_observation_artifacts={
                             "serial": {"qualified": False, **serial_id},
                             "trace": {"qualified": False, **trace_id}},
                         serial={"qualified": False, **serial_id},
                         pdc_trace_artifact={"qualified": False, **trace_id})
            f.report.pop("original_consumer_failure", None)
            f.report.update(passed=False, guest_executed=False)
            f.seal()

        def test_strict_l3_finish_replays_all_original_domains_and_retains_failure(self):
            self.strict_failure_fixture()
            f = self.f
            actual_validator = consumer.validate_profile_run
            with patch.object(consumer, "validate_profile_run", wraps=actual_validator) as validate:
                with self.assertRaises(ValueError) as failure:
                    helper.finish(f.call_args, f.report)
            self.assertEqual(str(failure.exception), self.strict_message)
            self.assertEqual(validate.call_count, 1)
            self.assertEqual(validate.call_args.args[0].encode("ascii"), f.serial)
            self.assertEqual(validate.call_args.kwargs["trace_snapshot"], self.strict_trace)
            result = f.report["original_consumer_failure"]
            self.assertEqual(result["message"], self.strict_message)
            self.assertEqual(result["message_identity"], helper.raw_identity(self.strict_message.encode("ascii")))
            self.assertTrue(result["same_observation_failure_reproduced"])
            self.assertTrue(result["independent_raw_domain_parsers_repeated"])
            self.assertTrue(result["final_retention_verified"])
            self.assertNotIn("finish_verification_error", result)
            self.assertEqual(result["observations"], f.run["observation_snapshot_identities"])
            self.assertEqual(set(result["retained_receipts"]), {
                "prepare.json", "inputs/build.json", "guest/launch.json", "guest/run.json",
                "guest/serial.log", "guest/pdc-mmio.log", "qemu-artifact-contract.json",
                *helper.USB_MODEL_INPUT_PATHS})
            for key in ("passed", "qualified", "guest_checks_completed"):
                self.assertIs(result[key], False)
            self.assertIs(f.report["passed"], False)
            self.assertIs(f.report["guest_executed"], True)
            self.assertIs(f.report["source_and_artifacts_unchanged"], True)
            for key in ("ufs_reference", "usb_reference", "qce_native_hash", "bwmon_native", "mdss_native"):
                self.assertIs(f.report[key]["passed"], True)
            f.assert_extract_complete(f.report["l3_icc_memory_snapshot_extract"])
            self.assert_observation(f.report["native_venus_observation"])
            self.assertEqual((f.launch["argv"], f.run["argv"]), self.initial_argv)
            self.assertEqual(f.fd_roles(), self.initial_fds)

        def test_strict_l3_handoff_rejects_changed_aliases_shared_fields_and_earlier_184_failure(self):
            self.strict_failure_fixture()
            f = self.f
            original_run = copy.deepcopy(f.run)
            mutations = (
                lambda r: r["observation_snapshot_identities"].pop("trace"),
                lambda r: r["serial"].update(qualified=True),
                lambda r: r.update(pdc_trace_file_limit_bytes=consumer.PDC_TRACE_MAX_BYTES - 1),
                lambda r: r.update(observation_artifacts_verified_unchanged=True))
            for index, change in enumerate(mutations):
                with self.subTest(mutation=index):
                    f.run = copy.deepcopy(original_run)
                    change(f.run)
                    f.report.pop("original_consumer_failure", None)
                    f.seal()
                    with self.assertRaises(ValueError):
                        helper.finish(f.call_args, f.report)
                    result = f.report["original_consumer_failure"]
                    self.assertFalse(result["same_observation_failure_reproduced"])
                    self.assertFalse(result["independent_raw_domain_parsers_repeated"])
                    self.assertFalse(result["final_retention_verified"])
                    self.assertFalse(f.report["passed"])
            f.run = copy.deepcopy(original_run)
            original_legacy_serial = self.legacy_serial
            row = (consumer.MARKER + "step=mm-unknown-register actual=30 expected=30").encode("ascii")
            self.assertEqual(self.legacy_serial.count(row), 1)
            self.legacy_serial = self.legacy_serial.replace(row, row.replace(b"actual=30", b"actual=31"), 1)
            self.retain_strict_failure(establish=False)
            actual_validator = consumer.validate_profile_run
            with patch.object(consumer, "validate_profile_run", wraps=actual_validator) as validate:
                with self.assertRaisesRegex(ValueError, "Retained complete validator failure differs"):
                    helper.finish(f.call_args, f.report)
            self.assertEqual(validate.call_count, 1)
            result = f.report["original_consumer_failure"]
            self.assertEqual(result["message"], self.strict_message)
            self.assertFalse(result["same_observation_failure_reproduced"])
            self.assertFalse(result["independent_raw_domain_parsers_repeated"])
            self.assertFalse(result["final_retention_verified"])
            self.assertFalse(f.report["passed"])
            self.legacy_serial = original_legacy_serial
            self.strict_trace = self.passing_trace
            diagnostic = copy.deepcopy(helper.original_strict_l3_failure(original_run)["diagnostic"])
            diagnostic["trace"] = helper.observation(self.strict_trace)
            prefix = original_run["error"].split("diagnostic=", 1)[0] + "diagnostic="
            self.strict_message = prefix + json.dumps(diagnostic, sort_keys=True, separators=(",", ":"))
            self.retain_strict_failure(establish=False)
            with patch.object(consumer, "validate_profile_run", wraps=actual_validator) as validate:
                with self.assertRaisesRegex(ValueError, "Retained complete validator did not reproduce"):
                    helper.finish(f.call_args, f.report)
            self.assertEqual(validate.call_count, 1)
            result = f.report["original_consumer_failure"]
            self.assertFalse(result["same_observation_failure_reproduced"])
            self.assertFalse(result["independent_raw_domain_parsers_repeated"])
            self.assertFalse(result["final_retention_verified"])
            self.assertFalse(f.report["passed"])
            # A structured prefix is not an allowance for arbitrary errors,
            # duplicate JSON, bool-as-int metadata or a different schema.
            valid = helper.original_strict_l3_failure(original_run)
            diagnostic = copy.deepcopy(valid["diagnostic"])
            diagnostic["diagnostic_message_max_bytes"] = True
            malformed = copy.deepcopy(original_run)
            prefix = original_run["error"].split("diagnostic=", 1)[0] + "diagnostic="
            malformed["error"] = prefix + json.dumps(diagnostic, sort_keys=True, separators=(",", ":"))
            with self.assertRaises(ValueError):
                helper.original_strict_l3_failure(malformed)
            malformed["error"] = prefix + '{"schema":"wrong","schema":"tb371fc-cpufreq-l3-failed-window-v1"}'
            with self.assertRaises(ValueError):
                helper.original_strict_l3_failure(malformed)

        def test_strict_l3_failure_survives_late_retained_file_or_orchestrator_change(self):
            self.strict_failure_fixture()
            f = self.f
            actual_validator = consumer.validate_profile_run
            actual_git = helper.git
            orchestration = helper_path.resolve().parents[2]
            cases = ("bytes", "missing", "orchestrator-dirty")
            for mode in cases:
                with self.subTest(mode=mode):
                    self.retain_strict_failure()
                    original_trace = self.strict_trace_path.read_bytes()
                    dirty_checks = []
                    def git_after_validation(path, *arguments):
                        value = actual_git(path, *arguments)
                        if Path(path).resolve() == orchestration and arguments == (
                                "status", "--porcelain", "--untracked-files=no"):
                            dirty_checks.append((str(path), arguments))
                            return " M tb371fc/scripts/cpufreq_artifact_runtime_ci.py"
                        return value
                    with contextlib.ExitStack() as late:
                        def change_after_real_failure(*arguments, **keywords):
                            try:
                                return actual_validator(*arguments, **keywords)
                            except ValueError:
                                if mode == "bytes":
                                    self.strict_trace_path.write_bytes(original_trace + b"late owned change\n")
                                elif mode == "missing":
                                    self.strict_trace_path.unlink()
                                else:
                                    # This explicit source-status hook leaves
                                    # the checked-out repository untouched.
                                    late.enter_context(patch.object(helper, "git", side_effect=git_after_validation))
                                raise
                        try:
                            with patch.object(consumer, "validate_profile_run",
                                              side_effect=change_after_real_failure):
                                with self.assertRaises(ValueError) as failure:
                                    helper.finish(f.call_args, f.report)
                            self.assertEqual(str(failure.exception), self.strict_message)
                            result = f.report["original_consumer_failure"]
                            self.assertTrue(result["same_observation_failure_reproduced"])
                            self.assertTrue(result["independent_raw_domain_parsers_repeated"])
                            self.assertFalse(result["final_retention_verified"])
                            self.assertIsInstance(result["finish_verification_error"]["type"], str)
                            self.assertTrue(result["finish_verification_error"]["message"])
                            self.assertFalse(f.report["passed"])
                            if mode == "orchestrator-dirty":
                                self.assertEqual(len(dirty_checks), 1)
                                self.assertIn("Orchestration source changed",
                                              result["finish_verification_error"]["message"])
                        finally:
                            self.strict_trace_path.write_bytes(original_trace)
            self.assertEqual((f.launch["argv"], f.run["argv"]), self.initial_argv)
            self.assertEqual(f.fd_roles(), self.initial_fds)



    class NativeVenusFirmwareRuntimeFixtures(unittest.TestCase):
        """Synthetic private acquisition; real outer and consumer input checks."""

        def setUp(self):
            parent = tempfile.TemporaryDirectory(prefix="tb371fc-fw-outer-owned-")
            self.addCleanup(parent.cleanup)
            self.parent = Path(parent.name)
            real_temporary = tempfile.TemporaryDirectory
            def owned_temporary(*arguments, **keywords):
                keywords.setdefault("dir", self.parent)
                return real_temporary(*arguments, **keywords)
            # Keep the fixed sibling directory inside this test's owned root.
            with patch.object(tempfile, "TemporaryDirectory", side_effect=owned_temporary):
                self.v = NativeVenusRuntimeFixtures("runTest")
                self.v.setUp()
            self.addCleanup(self.v.doCleanups)
            self.f = self.v.f
            self.f.call_args.native_qfprom_word_reference = None
            self.directory = self.f.out.parent / helper.NATIVE_VENUS_FIRMWARE_DIRECTORY
            self.directory.mkdir()
            self.synthetic, self.policy = firmware_input_fixtures.synthetic_inputs()
            for name, raw in self.synthetic.items():
                (self.directory / name).write_bytes(raw)
            self.fixed_table = tuple(firmware_input_fixtures.firmware._FILES)
            self.options = dict(native_venus_firmware_inputs=True,
                                native_venus_firmware_directory=self.directory)
            self.selected = False

        @contextlib.contextmanager
        def admission(self, directory):
            with consumer._native_venus_firmware_module() as (module, loaded_sources):
                self.assertEqual(tuple(module._FILES), self.fixed_table)
                with module._retained_inputs(directory, self.policy) as (payloads, captured, sources):
                    yield {"module": module, "payloads": payloads, "inputs": captured,
                           "public_sources": sources, "loaded_sources": loaded_sources}
                self.assertEqual(tuple(module._FILES), self.fixed_table)

        @contextlib.contextmanager
        def continuation(self):
            # Only this private acquisition seam accepts conspicuously authored
            # bytes. No fixed table, payload checker, parser or retainer changes.
            with patch.object(consumer, "_native_venus_firmware_admission", side_effect=self.admission):
                yield
            self.assertEqual(tuple(firmware_input_fixtures.firmware._FILES), self.fixed_table)

        def select(self):
            self.assertFalse(self.selected)
            f = self.f
            f.call_args.native_venus_firmware_inputs = True
            f.call_args.native_venus_firmware_directory = self.directory
            f.before["sources"] = helper.source_snapshot(f.call_args)
            configuration = helper.reviewed_native_venus_configuration(
                consumer, True, native_mdss=True, native_videocc=True,
                memory_inputs=True, memory_extract=True, firmware_inputs=True)
            for record in (f.before, f.build, f.launch, f.run):
                record["native_venus_configuration"] = copy.deepcopy(configuration)
            f.before[helper.NATIVE_VENUS_FIRMWARE_SELECTION] = helper.native_venus_firmware_selection(
                f.out, True, self.directory, native_venus=True)
            # The full DT decoder is the same explicitly authored external
            # boundary as the existing fixture, not a patched payload predicate.
            f.stack.enter_context(patch.object(
                consumer, "check_dtb", return_value=copy.deepcopy(f.build["dt_contract"])))
            base = consumer._native_venus_payload_base(
                f.inputs, f.build, f.pin, native_videocc=True, firmware_inputs=True)
            baseline = (f.inputs / "initramfs.cpio.gz").read_bytes()
            self.assertEqual(baseline, gzip.compress(base["archive"], mtime=0))
            (f.inputs / "initramfs.cpio.gz").unlink()
            capture = consumer._build_native_venus_firmware(f.inputs, f.build, base, self.directory)
            for record in (f.launch, f.run):
                for key in helper.NATIVE_VENUS_FIRMWARE_BUILD_FIELDS:
                    record[key] = copy.deepcopy(f.build[key])
                record["native_venus_firmware_input_capture"] = copy.deepcopy(capture)
                record["artifacts"] = copy.deepcopy(f.build["artifacts"])
                record["launch_artifacts"]["initramfs.cpio.gz"] = copy.deepcopy(
                    f.build["artifacts"]["initramfs.cpio.gz"])
            shutil.copyfile(f.inputs / "initramfs.cpio.gz",
                            f.out / "guest/launch-artifacts/initramfs.cpio.gz")
            self.v.refresh()
            self.assertTrue(consumer.retain_native_venus_firmware(
                f.run, f.inputs, f.build, f.pin, capture, firmware_directory=self.directory,
                native_videocc=True), f.run.get("native_venus_firmware_retention"))
            self.assertEqual((f.inputs / consumer.NATIVE_VENUS_FIRMWARE_BASELINE).read_bytes(), baseline)
            self.assertEqual((f.launch["argv"], f.run["argv"]), self.v.initial_argv)
            self.assertEqual(f.fd_roles(), self.v.initial_fds)
            self.selected = True
            f.seal()

        def verify(self):
            f = self.f
            return helper.verify_native_venus_firmware_inputs(
                consumer, f.out, f.before, f.build, f.launch, f.run, f.pin,
                native_venus=True, native_videocc=True, **self.options)

        def test_firmware_off_closes_fields_directory_and_extra_source_reads(self):
            absent = SimpleNamespace()
            self.assertEqual(helper.native_venus_firmware_options(False, None), {})
            self.assertIsNone(helper.verify_native_venus_firmware_inputs(
                absent, None, {}, {}, {}, {}, None))
            for value in (0, 1, None, "true", [], {}):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    helper.native_venus_firmware_options(value, None, native_venus=True)
            with self.assertRaises(ValueError):
                helper.native_venus_firmware_options(False, self.directory, native_venus=True)
            for name in (helper.NATIVE_VENUS_FIRMWARE_SELECTION,
                         *helper.NATIVE_VENUS_FIRMWARE_BUILD_FIELDS,
                         *helper.NATIVE_VENUS_FIRMWARE_RUNTIME_FIELDS):
                with self.subTest(orphan=name), self.assertRaises(ValueError):
                    helper.verify_native_venus_firmware_inputs(absent, None, {}, {name: None}, {}, {}, None)
            actual = helper.identity
            read_paths = []
            def observed(path):
                read_paths.append(Path(path))
                return actual(path)
            with patch.object(helper, "identity", side_effect=observed):
                off = helper.source_snapshot(self.f.call_args)
            self.assertEqual(off, sources)
            self.assertFalse(any(self.f.call_args.linux_repo / path in read_paths
                                 for path in helper.LINUX_FIRMWARE_FILES))
            self.f.call_args.native_venus_firmware_inputs = True
            on = helper.source_snapshot(self.f.call_args)
            self.assertEqual(set(on["linux"]["files"]),
                             set(helper.LINUX_FILES) | set(helper.LINUX_FIRMWARE_FILES))

        def test_firmware_prepare_is_declaration_and_public_admission_rejects_synthetic(self):
            summary, report, out = self.v.prepare_owned("firmware-prepare", firmware_inputs=True)
            self.assertEqual(summary, self.f.bundle)
            self.assertEqual(report[helper.NATIVE_VENUS_FIRMWARE_SELECTION]["directory"],
                             str(out.parent / helper.NATIVE_VENUS_FIRMWARE_DIRECTORY))
            self.assertFalse(report[helper.NATIVE_VENUS_FIRMWARE_SELECTION]["input_bytes_observed"])
            self.assertFalse(any(key in report for key in helper.NATIVE_VENUS_FIRMWARE_BUILD_FIELDS))
            self.assertFalse((out / "inputs/initramfs.cpio.gz").exists())
            with self.continuation():
                self.select()
                verified = self.verify()
            self.assertTrue(verified["verification_completed"])
            with self.assertRaisesRegex(ValueError, "firmware input size differs"):
                self.verify()
            self.assertFalse(verified["firmware_loading_qualified"])
            self.assertFalse(verified["pas9_qualified"])
            self.assertFalse(verified["hfi_initialization_qualified"])

        def test_firmware_all_seven_children_recheck_actual_selected_archive(self):
            with self.continuation():
                self.select()
                f = self.f
                actual = consumer.verify_native_venus_firmware_runtime_inputs
                with patch.object(consumer, "verify_native_venus_firmware_runtime_inputs", wraps=actual) as checked:
                    children = self.v.invoke("ufs", "usb", "native", "mdss", "memory", "venus")
                self.assertGreaterEqual(checked.call_count, 14)
                for name in self.v.OLD_CHILDREN:
                    self.assertTrue(children[name]["passed"], children[name])
                f.assert_extract_complete(children["memory"])
                self.v.assert_observation(children["venus"])
                current = self.verify()
                selected = (f.inputs / "initramfs.cpio.gz").read_bytes()
                self.assertEqual(current["selected_gzip"], helper.raw_identity(selected))
                self.assertEqual(current["selected_newc"], helper.raw_identity(gzip.decompress(selected)))
                self.assertNotEqual(current["selected_gzip"], current["selected_newc"])
                self.assertEqual(set(f.build["artifacts"]),
                                 {"Image", "init", "initramfs.cpio.gz", "consumer.dtb", "round17-baseline.dtb"})
                self.assertEqual(len(set(f.fd_roles())), 7)
                self.assertEqual((f.launch["argv"], f.run["argv"]), self.v.initial_argv)
                self.assertEqual(f.fd_roles(), self.v.initial_fds)
                self.assertEqual(f.run["error"], "authored strict CPU/L3 rejection")

        def test_firmware_phase_sources_receipts_and_gzip_newc_are_distinct(self):
            with self.continuation():
                self.select()
                f = self.f
                records = copy.deepcopy((f.before, f.build, f.launch, f.run))
                changes = (
                    lambda: f.before.pop(helper.NATIVE_VENUS_FIRMWARE_SELECTION),
                    lambda: f.build.update(native_venus_firmware_input_capture={}),
                    lambda: f.launch.update(native_venus_firmware_retention={}),
                    lambda: f.run["native_venus_firmware_retention"].update(verification_completed=1),
                    lambda: f.run["native_venus_firmware_sources"]["native_venus_firmware_inputs.py"].update(sha256="0" * 64),
                    lambda: f.before["sources"]["linux"]["files"].pop(
                        helper.LINUX_PREFIX + "native_venus_firmware_inputs.py"),
                    lambda: f.launch["launch_artifacts"].update(
                        {"initramfs.cpio.gz": f.build["native_venus_firmware_inputs"]["archive_identity"]}),
                    lambda: f.run["native_venus_firmware_retention"]["inputs"].update(pas9_qualified=True),
                )
                for index, change in enumerate(changes):
                    f.before, f.build, f.launch, f.run = copy.deepcopy(records)
                    with self.subTest(change=index):
                        change()
                        with self.assertRaises((ValueError, KeyError, TypeError)):
                            self.verify()
                f.before, f.build, f.launch, f.run = copy.deepcopy(records)
                self.assertTrue(self.verify()["verification_completed"])
                f.launch["native_venus_firmware_input_capture"]["sources"] = {}
                children = self.v.invoke("ufs", "usb", "native", "mdss", "memory", "venus")
                self.assertEqual(len(children), 7)
                for name, child in children.items():
                    with self.subTest(child=name):
                        self.assertFalse(child["verification_completed"])
                        self.assertFalse(child["passed"])
                        self.assertIn("error", child)
                self.assertEqual(f.run["error"], "authored strict CPU/L3 rejection")

        def test_firmware_full_archive_and_pretty_report_budgets_are_real(self):
            with self.continuation():
                self.select()
                f = self.f
                actual = consumer.verify_native_venus_firmware_runtime_inputs
                with patch.object(helper, "NATIVE_VENUS_FIRMWARE_REPORT_MAX", 1024), \
                        patch.object(consumer, "verify_native_venus_firmware_runtime_inputs", wraps=actual) as checked:
                    with self.assertRaisesRegex(ValueError, "budget"):
                        self.verify()
                self.assertEqual(checked.call_count, 1)
                path = f.inputs / "initramfs.cpio.gz"
                original = path.read_bytes()
                entries = consumer.parse_newc(gzip.decompress(original))
                extra = consumer.append_native_payload_entries(
                    entries, [("owned-unselected-leaf", b"SYNTHETIC EXTRA\n", 0o100644)])
                declared = copy.deepcopy(f.build["artifacts"]["initramfs.cpio.gz"])
                actual_check = consumer.check_native_venus_payloads
                try:
                    path.write_bytes(gzip.compress(extra, mtime=0))
                    # Coherent outer gzip metadata cannot replace the complete
                    # expected-newc reconstruction from the real admitted base.
                    f.build["artifacts"]["initramfs.cpio.gz"] = helper.identity(path)
                    with patch.object(consumer, "check_native_venus_payloads", wraps=actual_check) as checked:
                        with self.assertRaisesRegex(ValueError, "selected gzip identity differs"):
                            self.verify()
                    self.assertEqual(checked.call_count, 1)
                finally:
                    path.write_bytes(original)
                    f.build["artifacts"]["initramfs.cpio.gz"] = declared
                # Restored bytes do not restore the original named-stat capture.
                with self.assertRaisesRegex(ValueError, "capture"):
                    self.verify()

        def test_firmware_timeout_and_failure_serial_do_not_supply_normal_tuple(self):
            with self.continuation():
                self.select()
                f = self.f
                original_run = copy.deepcopy(f.run)
                for mode in ("timeout", "nonzero", "missing-normal"):
                    f.run = copy.deepcopy(original_run)
                    if mode == "timeout":
                        f.run["error"] = "QEMU deadline exceeded after 600 seconds; no completion accepted"
                        f.run.pop("qemu_exit_code")
                        f.run.pop("qemu_binary_unchanged")
                    elif mode == "nonzero":
                        f.run["qemu_exit_code"] = 1
                    f.run["observation_snapshot_identities"] = {}
                    f.run["failure_observation_artifacts"] = {
                        "serial": {**helper.observation(f.serial), "qualified": False}}
                    with self.subTest(mode=mode), patch.object(
                            consumer, "validate_native_venus_log",
                            side_effect=AssertionError("failure serial must not replace the original tuple")) as parser:
                        self.assertFalse(consumer.retain_native_venus(
                            f.run, None, f.out / "guest", f.inputs, f.build, f.payload,
                            self.v.venus_capture, f.capture, f.mdss_capture, None,
                            native_videocc=True, **self.options))
                        child = self.v.invoke()["venus"]
                        parser.assert_not_called()
                    self.assertFalse(child["verification_completed"])
                    self.assertFalse(child["diagnostic_available"])
                    self.assertFalse(child["passed"])
                    self.assertNotIn("observation", child)
                    self.assertTrue(f.run["native_venus_firmware_retention"]["verification_completed"])

        def test_firmware_strict_184_l3_failure_and_late_original_error_priority(self):
            self.v.strict_failure_fixture()
            with self.continuation():
                self.select()
                self.v.retain_strict_failure()
                f = self.f
                actual = consumer.validate_profile_run
                with patch.object(consumer, "validate_profile_run", wraps=actual) as validator:
                    with self.assertRaises(ValueError) as error:
                        helper.finish(f.call_args, f.report)
                self.assertEqual(str(error.exception), self.v.strict_message)
                self.assertEqual(validator.call_count, 1)
                self.assertTrue(f.report["original_consumer_failure"]["final_retention_verified"])
                self.assertTrue(f.report["original_consumer_failure"]["independent_raw_domain_parsers_repeated"])
                self.v.retain_strict_failure()
                path = f.inputs / consumer.NATIVE_VENUS_FIRMWARE_BASELINE
                baseline = path.read_bytes()
                def late_change(*arguments, **keywords):
                    try:
                        return actual(*arguments, **keywords)
                    except ValueError:
                        path.write_bytes(baseline + b"late owned firmware-baseline change\n")
                        raise
                try:
                    with patch.object(consumer, "validate_profile_run", side_effect=late_change):
                        with self.assertRaises(ValueError) as error:
                            helper.finish(f.call_args, f.report)
                    self.assertEqual(str(error.exception), self.v.strict_message)
                    failure = f.report["original_consumer_failure"]
                    self.assertFalse(failure["final_retention_verified"])
                    self.assertIn("finish_verification_error", failure)
                    self.assertEqual(f.run["error"], self.v.strict_message)
                    self.assertFalse(f.report["passed"])
                finally:
                    path.write_bytes(baseline)

        def test_firmware_public_staging_is_allowlisted_typed_bounded_and_retained(self):
            self.v.strict_failure_fixture()
            with self.continuation():
                self.select()
                self.v.retain_strict_failure()
                f = self.f
                with self.assertRaises(ValueError):
                    helper.finish(f.call_args, f.report)
                helper.write_json(f.out / "result.json", {
                    **f.report, "schema": "tb371fc-cpufreq-artifact-runtime-ci-v1", "phase": "finish"})
                current = self.verify()
                selected = (f.inputs / "initramfs.cpio.gz").read_bytes()
                (f.out / "unselected-copy.json").write_bytes(selected)
                target = f.out / "run.log"
                destination = f.out.parent / helper.NATIVE_VENUS_PUBLIC_DIRECTORY
                for raw in (selected, gzip.decompress(selected), b"\x00OWNED BINARY\n"):
                    target.write_bytes(raw)
                    with self.assertRaises(ValueError):
                        helper._stage_native_venus_public_files(f.out, current, f.build)
                    self.assertFalse(destination.exists())
                target.unlink()
                target.symlink_to(f.inputs / "initramfs.cpio.gz")
                with self.assertRaises(ValueError):
                    helper._stage_native_venus_public_files(f.out, current, f.build)
                target.unlink()
                target.write_text("owned finite runtime status\n")
                with patch.object(helper, "NATIVE_VENUS_PUBLIC_TOTAL_MAX", 8):
                    with self.assertRaises(ValueError):
                        helper._stage_native_venus_public_files(f.out, current, f.build)
                self.assertFalse(destination.exists())
                # Mutate an earlier source or copy only after the actual last
                # copy has been read back. The real complete final gate must run.
                actual_read = helper._native_venus_public_read
                actual_final = helper._verify_native_venus_public_staging
                for mode in ("source", "copy"):
                    original_serial = f.serial_path.read_bytes()
                    changed = []
                    def after_last_copy(path, cap):
                        raw = actual_read(path, cap)
                        if Path(path) == destination / "run.log" and not changed:
                            changed.append(mode)
                            victim = f.serial_path if mode == "source" else destination / "inputs/build.json"
                            victim.write_bytes(victim.read_bytes() + b"\n")
                        return raw
                    try:
                        with self.subTest(late=mode), \
                                patch.object(helper, "_native_venus_public_read", side_effect=after_last_copy), \
                                patch.object(helper, "_verify_native_venus_public_staging", wraps=actual_final) as final:
                            with self.assertRaisesRegex(ValueError, "Public staging final " + mode + " identity differs"):
                                helper._stage_native_venus_public_files(f.out, current, f.build)
                        self.assertEqual(changed, [mode])
                        self.assertEqual(final.call_count, 1)
                    finally:
                        f.serial_path.write_bytes(original_serial)
                        if destination.exists():
                            shutil.rmtree(destination)
                originals = {path: helper.identity(path) for path in (
                    f.inputs / "initramfs.cpio.gz", f.inputs / consumer.NATIVE_VENUS_FIRMWARE_BASELINE,
                    f.out / "guest/launch-artifacts/initramfs.cpio.gz")}
                result = helper.stage_public(f.call_args, {})
                staged = result["public_staging"]
                self.assertTrue(result["passed"])
                self.assertFalse(result["guest_executed"])
                self.assertFalse(staged["firmware_or_archive_bytes_published"])
                self.assertNotIn("unselected-copy.json", staged["files"])
                self.assertFalse((destination / "inputs/initramfs.cpio.gz").exists())
                self.assertFalse((destination / "guest/launch-artifacts").exists())
                self.assertEqual(originals, {path: helper.identity(path) for path in originals})
                for name, row in staged["files"].items():
                    self.assertEqual(helper.identity(destination / name), row["identity"])
                self.assertLessEqual(len((destination / "staging-manifest.json").read_bytes()), 128 * 1024)

    class TraceWindowRuntimeFixtures(unittest.TestCase):
        """Actual outer/consumer validators with owned wire and existing N32 fixtures."""

        def setUp(self):
            path = directory / "test_l3_icc_trace_window.py"
            self.assertEqual(helper.identity(path)["sha256"],
                             helper.LINUX_TRACE_WINDOW_FILES[helper.LINUX_PREFIX + path.name])
            self.fixture = helper.import_pinned_module("trace_window_owned_linux_fixtures", path)
            v = NativeVenusRuntimeFixtures("runTest")
            v.setUp()
            self.addCleanup(v.doCleanups)
            self.attach(v)

        def attach(self, v):
            self.v, self.f = v, v.f
            self.f.call_args.l3_icc_trace_window = False
            self.selected = False
            self.wire_options = {}
            decoder = directory / "l3_icc_trace_window.py"
            self.assertEqual(helper.identity(decoder), helper.L3_TRACE_WINDOW_SOURCES[decoder.name])
            (consumer.HERE / decoder.name).write_bytes(decoder.read_bytes())
            self.assertEqual(consumer.identity(consumer.HERE / decoder.name),
                             helper.L3_TRACE_WINDOW_SOURCES[decoder.name])
            self.initial_argv = copy.deepcopy((self.f.launch["argv"], self.f.run["argv"]))
            self.initial_fds = self.f.fd_roles()

        def select(self, **wire_options):
            f = self.f
            if not self.selected:
                f.call_args.l3_icc_trace_window = True
                config = consumer.l3_icc_trace_window_configuration(
                    True, helper.PROFILE, native_venus=True)
                f.before["sources"] = helper.source_snapshot(f.call_args)
                f.before[helper.L3_TRACE_WINDOW_FIELDS[0]] = copy.deepcopy(config)
                f.before[helper.L3_TRACE_KERNEL_CONFIG_FIELD] = helper.l3_icc_trace_window_kernel_configuration(
                    consumer, f.payload["config"])
                f.build[helper.L3_TRACE_WINDOW_FIELDS[0]] = copy.deepcopy(config)
                f.build[helper.L3_TRACE_WINDOW_FIELDS[1]] = copy.deepcopy(f.build["artifacts"]["init"])
                compiled = [row for row in f.build["commands"] if row["name"] == "compile-init"]
                self.assertEqual(len(compiled), 1)
                compiled[0]["argv"].insert(1, "-DCONSUMER_L3_ICC_TRACE_WINDOW=1")
                for record in (f.launch, f.run):
                    for key in helper.L3_TRACE_WINDOW_FIELDS[:2]:
                        record[key] = copy.deepcopy(f.build[key])
                self.selected = True
            self.wire_options = wire_options
            self.refresh()

        def refresh(self):
            """Author normal receipts once; the outer never invokes this continuation."""
            f = self.f
            self.assertTrue(self.selected)
            wire = self.fixture.wire_capture(pin=f.pin, **self.wire_options)
            actual_serial = self.v.owned.serial
            actual_retain = consumer.retain_native_venus
            actual_read = consumer.read_observation_snapshot
            captures = []
            def serial(build, **keywords):
                return actual_serial(build, **keywords) + wire
            def retain(*positional, **keywords):
                keywords["l3_icc_trace_window"] = True
                return actual_retain(*positional, **keywords)
            def original_read(path, maximum, label):
                if Path(path) == f.serial_path and label == "authored normal native Venus serial":
                    raw, captured = consumer._l3_icc_trace_window_read(path, maximum, normal_serial=True)
                    captures.append(captured)
                    return raw, consumer.observation_identity(raw, maximum)
                return actual_read(path, maximum, label)
            with patch.object(self.v.owned, "serial", side_effect=serial), \
                    patch.object(consumer, "retain_native_venus", side_effect=retain), \
                    patch.object(consumer, "read_observation_snapshot", side_effect=original_read):
                self.v.refresh()
            self.assertEqual(len(captures), 1)
            self.normal_capture = captures[0]
            captured = consumer.l3_icc_trace_window_capture(f.inputs, f.build)
            for record in (f.launch, f.run):
                record[helper.L3_TRACE_WINDOW_FIELDS[2]] = copy.deepcopy(captured)
            for name in helper.L3_TRACE_WINDOW_OUTPUTS:
                path = f.out / "guest" / name
                if path.exists():
                    path.unlink()
            original = (f.serial, helper.observation(f.serial))
            consumer.retain_l3_icc_trace_window(
                f.run, original, f.out / "guest", f.inputs, f.build, f.payload,
                captured, self.normal_capture)
            self.assertTrue(f.run[helper.L3_TRACE_WINDOW_FIELDS[3]]["retained_outputs_verified"],
                            f.run[helper.L3_TRACE_WINDOW_FIELDS[3]])
            if getattr(self.v, "strict_message", None) is not None:
                serial_id, trace_id = helper.observation(f.serial), helper.observation(self.v.strict_trace)
                f.run.update(
                    error=self.v.strict_message, guest_checks_completed=False,
                    observation_snapshot_identities={"serial": serial_id, "trace": trace_id},
                    failure_observation_artifacts={
                        "serial": {"qualified": False, **serial_id}, "trace": {"qualified": False, **trace_id}},
                    serial={"qualified": False, **serial_id}, pdc_trace_artifact={"qualified": False, **trace_id})
                f.report.pop("original_consumer_failure", None)
                f.report.update(passed=False, guest_executed=False)
            self.assertEqual((f.launch["argv"], f.run["argv"]), self.initial_argv)
            self.assertEqual(f.fd_roles(), self.initial_fds)
            f.seal()

        def options(self):
            f = self.f
            return {**self.v.OPTIONS, "l3_icc_trace_window": True,
                    "native_qfprom_word_reference": getattr(f.call_args, "native_qfprom_word_reference", None),
                    "native_venus_firmware_inputs": getattr(f.call_args, "native_venus_firmware_inputs", False),
                    "native_venus_firmware_directory": getattr(f.call_args, "native_venus_firmware_directory", None)}

        def invoke(self, *kinds):
            f = self.f
            f.seal()
            prior = copy.deepcopy((f.report, f.run))
            children = {}
            for kind in kinds or ("trace",):
                if kind == "native":
                    children.update(helper.finish_native_references(
                        f.call_args, f.report, f.before, f.build, f.launch, f.run, f.common, **self.options()))
                    continue
                function = (helper.finish_l3_icc_trace_window if kind == "trace" else
                            helper.finish_native_venus if kind == "venus" else
                            helper.finish_l3_icc_memory_extract if kind == "memory" else
                            getattr(helper, "finish_" + kind + "_reference"))
                extra = {"usb_model_inputs": True, "native_qce_bwmon": True} if kind in ("ufs", "usb") else {}
                children[kind] = function(
                    f.call_args, f.report, f.before, f.build, f.launch, f.run, f.common, **extra, **self.options())
            self.assertEqual((f.report, f.run), prior)
            return children

        def assert_trace(self, child, *, complete=True):
            self.assertNotIn("error", child, child)
            self.assertTrue(child["diagnostic_available"])
            self.assertIs(child["verification_completed"], complete)
            self.assertIs(child["observation_complete"], complete)
            self.assertTrue(child["retained_inputs_verified"])
            self.assertTrue(child["retained_serial_verified"])
            self.assertTrue(child["retained_outputs_verified"])
            self.assertEqual(child["serial_capture"], self.normal_capture)
            self.assertEqual(child["observation"],
                             self.f.run[helper.L3_TRACE_WINDOW_FIELDS[3]]["observation"])
            self.assertTrue(child["producer_result_matches_original"])
            for field in ("passed", "runtime_fd_inode_independently_reverified",
                          "runtime_pass_fds_independently_observed",
                          "producer_same_inode_claim_independently_reverified",
                          *helper.L3_TRACE_WINDOW_FALSE_FIELDS):
                self.assertIs(child[field], False)
            self.assertLessEqual(len(helper._l3_icc_trace_window_report_bytes(child)), 128 * 1024)

        def test_trace_off_and_strict_selectors_do_not_add_source_or_capture_reads(self):
            f = self.f
            with patch.object(consumer, "l3_icc_trace_window_configuration",
                              side_effect=AssertionError("outer off must not call the new configuration")):
                self.assertEqual(helper.l3_icc_trace_window_options(False), {})
                self.assertIsNone(helper.verify_l3_icc_trace_window_inputs(
                    consumer, f.out, f.before, f.build, f.launch, f.run))
                for field in helper.L3_TRACE_WINDOW_FIELDS:
                    with self.subTest(orphan=field), self.assertRaises(ValueError):
                        helper.verify_l3_icc_trace_window_inputs(
                            consumer, f.out, {field: None}, {}, {}, {})
            for bad in (None, 0, 1, "", [], {}):
                with self.subTest(selector=bad), self.assertRaises(ValueError):
                    helper.l3_icc_trace_window_options(bad, native_venus=True)
            with self.assertRaises(ValueError):
                helper.l3_icc_trace_window_options(True)
            actual_identity = helper.identity
            with patch.object(helper, "identity", wraps=actual_identity) as reads, \
                    patch.object(consumer, "l3_icc_trace_window_capture",
                                 side_effect=AssertionError("off must not capture new paths")):
                snapshot = helper.source_snapshot(f.call_args)
                self.assertEqual(set(snapshot["linux"]["files"]), set(helper.LINUX_FILES))
                children = self.v.invoke("ufs", "usb", "native", "mdss", "memory", "venus")
            self.assertEqual(len(children), 7)
            self.assertFalse(any(Path(call.args[0]).name in (
                "l3_icc_trace_window.py", "test_l3_icc_trace_window.py", "README-l3-icc-trace-window.md")
                for call in reads.call_args_list))
            for name in self.v.OLD_CHILDREN:
                self.assertTrue(children[name]["passed"], children[name])
            self.f.assert_extract_complete(children["memory"])
            self.v.assert_observation(children["venus"])
            # The old fixture imports observer.transcript/old_receipts only;
            # it never calls the historical C projection helper or its lazy import.
            self.assertEqual(helper._native_venus_public_files(), helper.NATIVE_VENUS_PUBLIC_FILES)

        def test_trace_prepare_phase_binding_and_all_eight_children_use_real_inputs(self):
            self.select()
            f = self.f
            actual_prepare = helper.prepare_bundle
            calls = []
            def selected_prepare(*positional, **keywords):
                calls.append(True)
                return actual_prepare(*positional, **keywords, l3_icc_trace_window=True)
            with patch.object(helper, "prepare_bundle", side_effect=selected_prepare):
                _, prepared, _ = self.v.prepare_owned("trace-prepare")
            self.assertEqual(calls, [True])
            self.assertEqual(prepared[helper.L3_TRACE_WINDOW_FIELDS[0]],
                             f.before[helper.L3_TRACE_WINDOW_FIELDS[0]])
            self.assertFalse(set(helper.L3_TRACE_WINDOW_FIELDS[1:]).intersection(prepared))
            children = self.invoke("ufs", "usb", "native", "mdss", "memory", "venus", "trace")
            self.assertEqual(len(children), 8)
            for name in self.v.OLD_CHILDREN:
                self.assertTrue(children[name]["passed"], children[name])
            f.assert_extract_complete(children["memory"])
            self.v.assert_observation(children["venus"])
            self.assert_trace(children["trace"])
            self.assertEqual((f.launch["argv"], f.run["argv"]), self.initial_argv)
            self.assertEqual(f.fd_roles(), self.initial_fds)
            for label in ("before", "build", "launch", "run"):
                record = getattr(f, label)
                field = helper.L3_TRACE_WINDOW_FIELDS[0]
                saved = copy.deepcopy(record[field])
                record[field]["markers"] = 17
                try:
                    child = self.invoke()["trace"]
                    f.assert_rejected(child)
                    self.assertIn("trace-window", child["error"]["message"])
                finally:
                    record[field] = saved
                    self.refresh()

        def test_trace_reads_existing_outputs_and_keeps_the_initial_opened_fd_receipt(self):
            self.select()
            f = self.f
            outputs = {name: consumer._l3_icc_trace_window_read(f.out / "guest" / name, cap)
                       for name, cap in helper.L3_TRACE_WINDOW_OUTPUTS.items()}
            with patch.object(consumer, "retain_l3_icc_trace_window",
                              side_effect=AssertionError("outer must not rewrite producer outputs")):
                child = self.invoke()["trace"]
            self.assert_trace(child)
            self.assertEqual(child["serial_capture"],
                             f.run[helper.L3_TRACE_WINDOW_FIELDS[3]]["serial_capture"])
            self.assertEqual(len(child["observation"]["windows"]), 9)
            self.assertEqual(child["configuration"]["markers"], 18)
            self.assertEqual(outputs, {name: consumer._l3_icc_trace_window_read(f.out / "guest" / name, cap)
                                      for name, cap in helper.L3_TRACE_WINDOW_OUTPUTS.items()})
            for field in ("st_dev", "st_ino", "st_nlink", "st_size"):
                self.assertEqual(child["serial_capture"]["stat"][field], self.normal_capture["stat"][field])

        def test_trace_failure_only_serial_and_deferred_capture_error_never_supply_a_tuple(self):
            self.select()
            f = self.f
            baseline = copy.deepcopy(f.run)
            actual_loader = consumer.load_guard
            for mode in ("timeout", "nonzero", "missing-normal", "capture-error", "missing-initial"):
                f.run = copy.deepcopy(baseline)
                if mode == "timeout":
                    f.run.pop("qemu_exit_code")
                elif mode == "nonzero":
                    f.run["qemu_exit_code"] = 7
                elif mode == "missing-normal":
                    f.run["observation_snapshot_identities"] = {}
                    f.run["failure_observation_artifacts"] = {
                        "serial": {"qualified": False, **helper.observation(f.serial)}}
                elif mode == "capture-error":
                    f.run[helper.L3_TRACE_WINDOW_FIELDS[3]]["serial_capture"]["capture_error"] = "owned late name mismatch"
                else:
                    f.run[helper.L3_TRACE_WINDOW_FIELDS[3]].pop("serial_capture")
                with self.subTest(mode=mode), patch.object(consumer, "load_guard", wraps=actual_loader) as loader:
                    child = self.invoke()["trace"]
                f.assert_rejected(child)
                self.assertFalse(any(call.args[0] == "cpufreq_trace_window_finish_decoder"
                                     for call in loader.call_args_list))
                self.assertIn(b"TB371FC_L3_ICC_TRACE_WINDOW_V1 record=end", f.serial_path.read_bytes())
            f.run = baseline
            replacement = f.serial_path.with_name("same-serial-new-inode")
            replacement.write_bytes(f.serial)
            os.replace(replacement, f.serial_path)
            child = self.invoke()["trace"]
            f.assert_rejected(child)
            self.assertIn("original normal opened-FD capture", child["error"]["message"])
            self.assertNotEqual(f.serial_path.stat().st_ino, self.normal_capture["stat"]["st_ino"])

        def test_trace_finite_incomplete_observations_keep_real_returns_loss_and_window_counts(self):
            empty = {role: b"" for role in self.fixture.FIXTURE_ROLES}
            cases = {"unavailable": dict(blobs=empty,
                returns={role: -125 for role in self.fixture.FIXTURE_ROLES},
                status=dict(setup_done=0, marker_writes=0, stop_done=0, trace_same=0,
                            second_read_rc=-125, stage="mount-tracefs", rc=-19))}
            loss = self.fixture.capture_blobs()
            for phase in ("stop", "final"):
                loss["stats_" + phase + "_cpu1"] = loss["stats_" + phase + "_cpu1"].replace(
                    b"overrun: 0\n", b"overrun: 1\n", 1)
            cases["loss"] = {"blobs": loss}
            rows = self.fixture.trace_rows()
            rows[3]["body"] = rows[3]["body"].replace("ret=0", "ret=-5")
            cases["return"] = {"blobs": self.fixture.capture_blobs(rows)}
            rows = self.fixture.trace_rows()
            for row, stamp in zip(rows[1:4], (1000078, 1000079, 1000082)):
                row["stamp"] = stamp
            rows.sort(key=lambda row: row["stamp"])
            cases["cross-window"] = {"blobs": self.fixture.capture_blobs(rows)}
            for label, options in cases.items():
                with self.subTest(case=label):
                    self.select(**options)
                    child = self.invoke()["trace"]
                    self.assert_trace(child, complete=False)
                    self.assertFalse(child["observation"]["observation_complete"])
                    if label == "unavailable":
                        self.assertEqual(child["observation"]["status"], "unavailable")
                        self.assertFalse(child["observation"]["tracefs_available"])
            rows = self.fixture.trace_rows()
            rows[1:4] = []
            start = 1000100
            rows = [row for row in rows if not (start < row["stamp"] < start + 80)]
            first = self.fixture.group_rows(self.fixture.FIXTURE_WINDOWS[1], start + 10, tid=71)
            first[-1]["stamp"] = start + 35
            rows += first + self.fixture.group_rows(self.fixture.FIXTURE_WINDOWS[1], start + 12, tid=72, cpu=2)
            rows.sort(key=lambda row: row["stamp"])
            self.select(blobs=self.fixture.capture_blobs(rows))
            child = self.invoke()["trace"]
            self.assert_trace(child)
            self.assertEqual(child["observation"]["windows"][0]["contained_group_ids"], [])
            self.assertEqual(len(child["observation"]["windows"][1]["contained_group_ids"]), 2)

        def test_trace_final_retention_rejects_late_archive_sources_serial_and_earlier_output(self):
            self.select()
            f = self.f
            actual_loader = consumer.load_guard
            for kind in ("archive-bytes", "archive-inode", "archive-link",
                         "source-inode", "serial-link", "wire-bytes", "trace-inode"):
                self.refresh()
                target = (f.inputs / "initramfs.cpio.gz" if kind.startswith("archive") else
                          consumer.HERE / "l3_icc_trace_window.py" if kind.startswith("source") else
                          f.serial_path if kind.startswith("serial") else
                          f.out / "guest" / ("l3-icc-trace-window.wire" if kind.startswith("wire")
                                             else "l3-icc-trace-window.txt"))
                original = target.read_bytes()
                alias = target.with_name(target.name + ".owned-late")
                changed = []
                def loader(name, raw, path):
                    module = actual_loader(name, raw, path)
                    if name == "cpufreq_trace_window_finish_decoder":
                        decode = module.decode_l3_icc_trace_window
                        def late(serial):
                            result = decode(serial)
                            changed.append(kind)
                            if kind.endswith("bytes"):
                                target.write_bytes(original + b"\n")
                            elif kind.endswith("link"):
                                os.link(target, alias)
                            else:
                                alias.write_bytes(original)
                                os.replace(alias, target)
                            return result
                        module.decode_l3_icc_trace_window = late
                    return module
                try:
                    with self.subTest(late=kind), patch.object(consumer, "load_guard", side_effect=loader):
                        child = self.invoke()["trace"]
                    self.assertEqual(changed, [kind])
                    f.assert_rejected(child)
                finally:
                    if alias.exists():
                        alias.unlink()
                    target.write_bytes(original)
            self.refresh()
            wire = f.out / "guest/l3-icc-trace-window.wire"
            original = wire.read_bytes()
            actual_read = consumer._l3_icc_trace_window_read
            changed = []
            def after_later_output(path, maximum, **keywords):
                result = actual_read(path, maximum, **keywords)
                if Path(path).name == "l3-icc-trace-window.txt" and not changed:
                    changed.append(True)
                    wire.write_bytes(original + b"\n")
                return result
            try:
                with patch.object(consumer, "_l3_icc_trace_window_read", side_effect=after_later_output), \
                        patch.object(helper, "verify_l3_icc_trace_window_retention",
                                     wraps=helper.verify_l3_icc_trace_window_retention) as final:
                    child = self.invoke()["trace"]
                self.assertEqual(changed, [True])
                self.assertEqual(final.call_count, 1)
                f.assert_rejected(child)
            finally:
                wire.write_bytes(original)

        def test_trace_producer_claims_and_final_utc_pretty_budget_are_not_authority(self):
            self.select()
            f = self.f
            original = copy.deepcopy(f.run[helper.L3_TRACE_WINDOW_FIELDS[3]])
            for mutation in ("qualification", "return", "capture"):
                result = copy.deepcopy(original)
                if mutation == "qualification":
                    result["observation"]["icc_causality_proven"] = True
                elif mutation == "return":
                    result["observation"]["target_groups"][0]["end"]["ret"] = -5
                else:
                    result["output_capture"]["l3-icc-trace-window.wire"]["stat"]["st_ino"] += 1
                f.run[helper.L3_TRACE_WINDOW_FIELDS[3]] = result
                with self.subTest(claim=mutation):
                    f.assert_rejected(self.invoke()["trace"])
            f.run[helper.L3_TRACE_WINDOW_FIELDS[3]] = original
            child = self.invoke()["trace"]
            self.assert_trace(child)
            limit = len(helper._l3_icc_trace_window_report_bytes(child))
            completed_utc = "2026-12-13T00:00:00.000000+00:00"
            with patch.object(helper, "L3_TRACE_WINDOW_REPORT_MAX", limit):
                stored, within_budget = helper._l3_icc_trace_window_final_child(
                    copy.deepcopy(child), completed_utc)
            self.assertFalse(within_budget)
            self.assertEqual(stored["stage"], "report-budget")
            self.assertEqual(stored["completed_utc"], completed_utc)
            actual = (json.dumps({"l3_icc_trace_window": stored}, indent=2, sort_keys=True,
                                 ensure_ascii=True, allow_nan=False) + "\n").encode("ascii")
            self.assertLessEqual(len(actual), limit)
            retained, within_budget = helper._l3_icc_trace_window_final_child(
                copy.deepcopy(child), completed_utc)
            self.assertTrue(within_budget)
            self.assertEqual(retained["observation"], child["observation"])


        def test_trace_whole_finish_preserves_real_strict_error_after_final_original_mutations(self):
            self.v.strict_failure_fixture()
            self.select()
            f = self.f
            real_validator = consumer.validate_profile_run
            with patch.object(consumer, "validate_profile_run", wraps=real_validator) as validator:
                with self.assertRaises(ValueError) as error:
                    helper.finish(f.call_args, f.report)
            self.assertEqual(str(error.exception), self.v.strict_message)
            self.assertEqual(validator.call_count, 1)
            self.assert_trace(f.report["l3_icc_trace_window"])
            self.assertTrue(f.report["original_consumer_failure"]["final_retention_verified"])
            for target in (f.inputs / "initramfs.cpio.gz",
                           f.out / "guest/l3-icc-trace-window.wire",
                           f.out / "guest/l3-icc-trace-window.txt"):
                self.refresh()
                original = target.read_bytes()
                changed = []
                def after_strict(*positional, **keywords):
                    try:
                        return real_validator(*positional, **keywords)
                    except ValueError:
                        self.assertTrue(f.report["l3_icc_trace_window"]["retained_outputs_verified"])
                        replacement = target.with_name(target.name + ".after-strict")
                        replacement.write_bytes(original)
                        os.replace(replacement, target)
                        changed.append(str(target))
                        raise
                try:
                    with self.subTest(after_strict=target.name), \
                            patch.object(consumer, "validate_profile_run", side_effect=after_strict):
                        with self.assertRaises(ValueError) as error:
                            helper.finish(f.call_args, f.report)
                    self.assertEqual(changed, [str(target)])
                    self.assertEqual(str(error.exception), self.v.strict_message)
                    failure = f.report["original_consumer_failure"]
                    self.assertFalse(failure["final_retention_verified"])
                    self.assertIn("finish_verification_error", failure)
                    self.assertEqual(f.run["error"], self.v.strict_message)
                    self.assertFalse(f.report["passed"])
                finally:
                    target.write_bytes(original)

        def test_trace_firmware_combination_and_on_only_typed_staging_keep_the_final_copy_gate(self):
            firmware = NativeVenusFirmwareRuntimeFixtures("runTest")
            firmware.setUp()
            self.addCleanup(firmware.doCleanups)
            self.attach(firmware.v)
            self.v.strict_failure_fixture()
            with firmware.continuation():
                firmware.select()
                self.select()
                f = self.f
                children = self.invoke("ufs", "usb", "native", "mdss", "memory", "venus", "trace")
                self.assertEqual(len(children), 8)
                for name in self.v.OLD_CHILDREN:
                    self.assertTrue(children[name]["passed"], children[name])
                self.assert_trace(children["trace"])
                with self.assertRaises(ValueError) as error:
                    helper.finish(f.call_args, f.report)
                self.assertEqual(str(error.exception), self.v.strict_message)
                helper.write_json(f.out / "result.json", {
                    **f.report, "schema": "tb371fc-cpufreq-artifact-runtime-ci-v1", "phase": "finish"})
                helper.write_json(f.out / "l3-icc-trace-window-result.json", f.report["l3_icc_trace_window"])
                current = helper.verify_native_venus_firmware_inputs(
                    consumer, f.out, f.before, f.build, f.launch, f.run, f.pin,
                    native_venus=True, native_videocc=True, l3_icc_trace_window=True, **firmware.options)
                self.assertEqual(len(helper._native_venus_public_files()), 16)
                self.assertEqual(len(helper._native_venus_public_files(True)), 19)
                destination = f.out.parent / helper.NATIVE_VENUS_PUBLIC_DIRECTORY
                wire = f.out / "guest/l3-icc-trace-window.wire"
                wire_raw = wire.read_bytes()
                actual_read = helper._native_venus_public_read
                actual_final = helper._verify_native_venus_public_staging
                for mode in ("source", "copy"):
                    changed = []
                    def after_last_copy(path, cap):
                        value = actual_read(path, cap)
                        if Path(path) == destination / "guest/l3-icc-trace-window.txt" and not changed:
                            victim = wire if mode == "source" else destination / "guest/l3-icc-trace-window.wire"
                            victim.write_bytes(victim.read_bytes() + b"\n")
                            changed.append(mode)
                        return value
                    try:
                        with self.subTest(late=mode), \
                                patch.object(helper, "_native_venus_public_read", side_effect=after_last_copy), \
                                patch.object(helper, "_verify_native_venus_public_staging", wraps=actual_final) as final:
                            with self.assertRaisesRegex(ValueError, "Public staging final " + mode + " identity differs"):
                                helper._stage_native_venus_public_files(
                                    f.out, current, f.build, l3_icc_trace_window=True)
                        self.assertEqual(changed, [mode])
                        self.assertEqual(final.call_count, 1)
                    finally:
                        wire.write_bytes(wire_raw)
                        if destination.exists():
                            shutil.rmtree(destination)
                # Re-author the changed owned observations, then exercise public
                # staging with its real initial and final input/source verifier.
                self.refresh()
                with self.assertRaises(ValueError):
                    helper.finish(f.call_args, f.report)
                (f.out / "result.json").unlink()
                (f.out / "l3-icc-trace-window-result.json").unlink()
                helper.write_json(f.out / "result.json", {
                    **f.report, "schema": "tb371fc-cpufreq-artifact-runtime-ci-v1", "phase": "finish"})
                helper.write_json(f.out / "l3-icc-trace-window-result.json", f.report["l3_icc_trace_window"])
                originals = {path: helper.identity(path) for path in (
                    f.inputs / "initramfs.cpio.gz", f.inputs / consumer.NATIVE_VENUS_FIRMWARE_BASELINE)}
                staged = helper.stage_public(f.call_args, {})["public_staging"]
                self.assertIn("l3-icc-trace-window-result.json", staged["files"])
                self.assertIn("guest/l3-icc-trace-window.wire", staged["files"])
                self.assertIn("guest/l3-icc-trace-window.txt", staged["files"])
                self.assertFalse((destination / "inputs/initramfs.cpio.gz").exists())
                self.assertEqual(originals, {path: helper.identity(path) for path in originals})
                self.assertFalse(staged["firmware_or_archive_bytes_published"])


    class TraceKernelConfigRuntimeFixtures(unittest.TestCase):
        """Config projection uses owned bytes and the real admitted-bundle path."""

        def setUp(self):
            self.trace = TraceWindowRuntimeFixtures("runTest")
            self.trace.setUp()
            self.addCleanup(self.trace.doCleanups)
            self.f = self.trace.f

        def prepare(self, name, *, enabled=True):
            actual = helper.prepare_bundle
            def selected(*positional, **keywords):
                return actual(*positional, **keywords, l3_icc_trace_window=enabled)
            with patch.object(helper, "prepare_bundle", side_effect=selected):
                return self.trace.v.prepare_owned(name)

        def test_trace_kernel_config_literal_presence_disable_and_budget(self):
            # This unit case substitutes only the external config pin with owned
            # declarations. The separate prepare case keeps the real Image gate.
            raw = (b"# CONFIG_TRACING is not set\nCONFIG_FTRACE=y\n"
                   b"CONFIG_ENABLE_DEFAULT_TRACERS=n\nCONFIG_INTERCONNECT=m\n")
            pins = {**helper.VENUS_PUBLIC_PINS, "config": helper.raw_identity(raw)}
            with patch.object(helper, "VENUS_PUBLIC_PINS", pins), \
                    patch.object(consumer, "hash_bundle_config_values",
                                 wraps=consumer.hash_bundle_config_values) as parser:
                result = helper.l3_icc_trace_window_kernel_configuration(consumer, raw)
            self.assertEqual(parser.call_count, 1)
            self.assertEqual(parser.call_args.args, (raw,))
            self.assertEqual(result["config_identity"], helper.raw_identity(raw))
            self.assertEqual(len(result["fields"]), 42)
            self.assertEqual(set(result["fields"]), set(helper.L3_TRACE_KERNEL_CONFIG_KEYS))
            expected = {
                "CONFIG_TRACING": {"present": True, "value": "n", "explicit_disabled": True},
                "CONFIG_FTRACE": {"present": True, "value": "y", "explicit_disabled": False},
                "CONFIG_ENABLE_DEFAULT_TRACERS": {"present": True, "value": "n", "explicit_disabled": True},
                "CONFIG_INTERCONNECT": {"present": True, "value": "m", "explicit_disabled": False},
                "CONFIG_EVENT_TRACING": {"present": False, "value": None, "explicit_disabled": False},
            }
            self.assertEqual({key: result["fields"][key] for key in expected}, expected)
            for key in ("configuration_changed", "kernel_event_availability_proven",
                        "runtime_qualified", "strict_l3_qualified", "qualified"):
                self.assertIs(result[key], False)
            size = len((json.dumps({helper.L3_TRACE_KERNEL_CONFIG_FIELD: result}, indent=2,
                                   sort_keys=True, ensure_ascii=True, allow_nan=False) + "\n").encode("ascii"))
            self.assertLessEqual(size, 16 * 1024)
            with patch.object(helper, "VENUS_PUBLIC_PINS", pins), \
                    patch.object(helper, "L3_TRACE_KERNEL_CONFIG_MAX", size):
                self.assertEqual(helper.l3_icc_trace_window_kernel_configuration(consumer, raw), result)
            with patch.object(helper, "VENUS_PUBLIC_PINS", pins), \
                    patch.object(helper, "L3_TRACE_KERNEL_CONFIG_MAX", size - 1):
                with self.assertRaisesRegex(ValueError, "projection exceeds"):
                    helper.l3_icc_trace_window_kernel_configuration(consumer, raw)
            for bad in (b"CONFIG_TRACING=y\nCONFIG_TRACING=n\n", b"CONFIG_TRACING=y",
                        b"# non-ascii \xff\n", b'CONFIG_TRACING="unbounded-string"\n'):
                with self.subTest(raw=bad), patch.object(
                        helper, "VENUS_PUBLIC_PINS", {**pins, "config": helper.raw_identity(bad)}):
                    with self.assertRaises((ValueError, UnicodeError)):
                        helper.l3_icc_trace_window_kernel_configuration(consumer, bad)

        def test_trace_kernel_config_prepare_and_child_preserve_original_unavailable_status(self):
            self.trace.select()
            f = self.f
            _, prepared, _ = self.prepare("trace-config-prepare")
            expected = prepared[helper.L3_TRACE_KERNEL_CONFIG_FIELD]
            self.assertEqual(expected, f.before[helper.L3_TRACE_KERNEL_CONFIG_FIELD])
            self.assertEqual(expected["config_identity"], f.before["bundle_leaves"]["config"])
            child = self.trace.invoke()["trace"]
            self.trace.assert_trace(child)
            self.assertEqual(child[helper.L3_TRACE_KERNEL_CONFIG_FIELD], expected)
            self.assertNotIn(helper.L3_TRACE_KERNEL_CONFIG_FIELD, child["input_verification"])
            empty = {role: b"" for role in self.trace.fixture.FIXTURE_ROLES}
            self.trace.select(blobs=empty,
                returns={role: -125 for role in self.trace.fixture.FIXTURE_ROLES},
                status=dict(setup_done=0, marker_writes=0, stop_done=0, trace_same=0,
                            second_read_rc=-125, stage="mount-tracefs", rc=-19))
            producer = copy.deepcopy(f.run[helper.L3_TRACE_WINDOW_FIELDS[3]])
            child = self.trace.invoke()["trace"]
            self.trace.assert_trace(child, complete=False)
            self.assertEqual(child[helper.L3_TRACE_KERNEL_CONFIG_FIELD], expected)
            self.assertEqual(child["observation"], producer["observation"])
            self.assertEqual(child["observation"]["capture_status"]["stage"], "mount-tracefs")
            self.assertEqual(child["observation"]["capture_status"]["rc"], -19)
            self.assertEqual(child["observation"]["capture_status"]["marker_writes"], 0)
            self.assertEqual(f.run[helper.L3_TRACE_WINDOW_FIELDS[3]], producer)
            for record in (f.build, f.launch, f.run, producer, producer["observation"]):
                self.assertNotIn(helper.L3_TRACE_KERNEL_CONFIG_FIELD, record)
            stored, bounded = helper._l3_icc_trace_window_final_child(
                copy.deepcopy(child), "2026-12-13T00:00:00.000000+00:00")
            self.assertTrue(bounded)
            self.assertEqual(stored[helper.L3_TRACE_KERNEL_CONFIG_FIELD], expected)
            self.assertLessEqual(len(helper._l3_icc_trace_window_report_bytes(stored)), 128 * 1024)

        def test_trace_kernel_config_authentication_and_real_image_binding_precede_projection(self):
            f = self.f
            with patch.object(consumer, "hash_bundle_config_values",
                              side_effect=AssertionError("unadmitted config must not be parsed")):
                with self.assertRaisesRegex(ValueError, "fixed public pin"):
                    helper.l3_icc_trace_window_kernel_configuration(consumer, f.payload["config"] + b"\n")
            original_payload = f.payload
            bad = dict(original_payload)
            image = original_payload["Image"]
            start, end = image.index(b"IKCFG_ST") + 8, image.index(b"IKCFG_ED")
            embedded = original_payload["config"] + b"# owned embedded mismatch\n"
            bad["Image"] = image[:start] + gzip.compress(embedded, mtime=0) + image[end:]
            self.assertNotEqual(bad["Image"], image)
            record = json.loads(bad["bundle.json"])
            record["public_files"]["Image"] = {**helper.raw_identity(bad["Image"]), "mode": "0644"}
            bad["bundle.json"] = (json.dumps(record, indent=2, sort_keys=True) + "\n").encode("ascii")
            f.payload = bad
            try:
                with patch.object(helper, "VENUS_BUNDLE_MANIFEST_ID", helper.raw_identity(bad["bundle.json"])), \
                        patch.object(helper, "l3_icc_trace_window_kernel_configuration",
                                     wraps=helper.l3_icc_trace_window_kernel_configuration) as projection:
                    with self.assertRaisesRegex(ValueError, "new Image/config binding differs"):
                        self.prepare("trace-config-image-mismatch")
                projection.assert_not_called()
            finally:
                f.payload = original_payload

        def test_trace_kernel_config_claim_errors_are_private_and_keep_the_real_strict_failure(self):
            self.trace.v.strict_failure_fixture()
            self.trace.select()
            f = self.f
            field = helper.L3_TRACE_KERNEL_CONFIG_FIELD
            original = copy.deepcopy(f.before[field])
            variants = []
            for kind in ("identity", "value", "scope", "extra"):
                value = copy.deepcopy(original)
                if kind == "identity":
                    value["config_identity"]["sha256"] = "0" * 64
                elif kind == "value":
                    value["fields"]["CONFIG_TRACING"] = {
                        "present": True, "value": "y", "explicit_disabled": False}
                    if value == original:
                        value["fields"]["CONFIG_TRACING"]["value"] = "n"
                elif kind == "scope":
                    value["kernel_event_availability_proven"] = True
                else:
                    value["fields"]["CONFIG_TRACEFS"] = {
                        "present": True, "value": "y", "explicit_disabled": False}
                self.assertNotEqual(value, original)
                variants.append((kind, value))
            try:
                for kind, value in variants:
                    f.before[field] = value
                    with self.subTest(claim=kind):
                        child = self.trace.invoke()["trace"]
                        f.assert_rejected(child)
                        self.assertIn("prepared kernel config projection differs", child["error"]["message"])
                f.before.pop(field)
                children = self.trace.invoke("ufs", "usb", "native", "mdss", "memory", "venus", "trace")
                self.assertEqual(len(children), 8)
                for name in self.trace.v.OLD_CHILDREN:
                    self.assertTrue(children[name]["passed"], children[name])
                f.assert_extract_complete(children["memory"])
                self.trace.v.assert_observation(children["venus"])
                f.assert_rejected(children["trace"])
                for name, child in children.items():
                    if name != "trace":
                        self.assertNotIn(field, child)
                real_validator = consumer.validate_profile_run
                with patch.object(consumer, "validate_profile_run", wraps=real_validator) as validator:
                    with self.assertRaises(ValueError) as error:
                        helper.finish(f.call_args, f.report)
                self.assertEqual(validator.call_count, 1)
                self.assertEqual(str(error.exception), self.trace.v.strict_message)
                failure = f.report["original_consumer_failure"]
                self.assertTrue(failure["same_observation_failure_reproduced"])
                self.assertFalse(failure["final_retention_verified"])
                self.assertIn("finish_verification_error", failure)
                self.assertIn("kernel config projection", failure["finish_verification_error"]["message"])
            finally:
                f.before[field] = original

        def test_trace_kernel_config_late_original_bytes_fail_after_strict_reproduction(self):
            self.trace.v.strict_failure_fixture()
            self.trace.select()
            f = self.f
            real_validator = consumer.validate_profile_run
            for relative in ("icc-bundle/config", "inputs/icc-bundle/config"):
                self.trace.refresh()
                target = f.out / relative
                original = target.read_bytes()
                changed = []
                def after_strict(*positional, **keywords):
                    try:
                        return real_validator(*positional, **keywords)
                    except ValueError:
                        child = f.report["l3_icc_trace_window"]
                        self.assertTrue(child["retained_inputs_verified"])
                        self.assertEqual(child[helper.L3_TRACE_KERNEL_CONFIG_FIELD],
                                         f.before[helper.L3_TRACE_KERNEL_CONFIG_FIELD])
                        target.write_bytes(original + b"# owned mutation after strict\n")
                        changed.append(relative)
                        raise
                try:
                    with self.subTest(path=relative), \
                            patch.object(consumer, "validate_profile_run", side_effect=after_strict):
                        with self.assertRaises(ValueError) as error:
                            helper.finish(f.call_args, f.report)
                    self.assertEqual(changed, [relative])
                    self.assertEqual(str(error.exception), self.trace.v.strict_message)
                    failure = f.report["original_consumer_failure"]
                    self.assertTrue(failure["same_observation_failure_reproduced"])
                    self.assertFalse(failure["final_retention_verified"])
                    self.assertIn("finish_verification_error", failure)
                    self.assertFalse(f.report["passed"])
                    self.assertEqual(f.run["error"], self.trace.v.strict_message)
                finally:
                    target.write_bytes(original)

        def test_trace_kernel_config_off_adds_no_projection_or_new_capture_reads(self):
            f = self.f
            with patch.object(helper, "l3_icc_trace_window_kernel_configuration",
                              side_effect=AssertionError("off cannot project new config fields")), \
                    patch.object(consumer, "l3_icc_trace_window_capture",
                                 side_effect=AssertionError("off cannot capture new paths")):
                _, prepared, _ = self.prepare("trace-config-off", enabled=False)
                self.assertNotIn(helper.L3_TRACE_KERNEL_CONFIG_FIELD, prepared)
                children = self.trace.v.invoke("ufs", "usb", "native", "mdss", "memory", "venus")
                self.assertEqual(len(children), 7)
                for name in self.trace.v.OLD_CHILDREN:
                    self.assertTrue(children[name]["passed"], children[name])
                f.assert_extract_complete(children["memory"])
                self.trace.v.assert_observation(children["venus"])
                for child in children.values():
                    self.assertNotIn(helper.L3_TRACE_KERNEL_CONFIG_FIELD, child)
                for phase in range(4):
                    records = [{}, {}, {}, {}]
                    records[phase][helper.L3_TRACE_KERNEL_CONFIG_FIELD] = {}
                    with self.subTest(orphan=phase), self.assertRaises(ValueError):
                        helper.verify_l3_icc_trace_window_inputs(
                            SimpleNamespace(), None, *records)
            for bad in (None, 0, 1, "true", []):
                with self.subTest(private=bad), self.assertRaises(ValueError):
                    helper.verify_l3_icc_diagnostic_inputs(
                        SimpleNamespace(), None, {}, {}, {}, {}, _trace_kernel_configuration=bad)
            with self.assertRaises(ValueError):
                helper.verify_l3_icc_diagnostic_inputs(
                    SimpleNamespace(), None, {}, {}, {}, {}, _trace_kernel_configuration=True)


    class MdssComponentReceiptTests(unittest.TestCase):
        def fixture(self):
            # These are authored report bytes, not a process/MMIO observation.
            stages = ("gdsc_initialized_collapsed", "lucid_status_prepared",
                      "software_on_polled", "retain_ff", "hardware_request_selected",
                      "numeric_clocks_enabled", "ubwc_accesses_finished")
            checks = []
            for handoff in (False, True):
                rows = []
                for index, name in enumerate(stages):
                    known = True if index < 4 else handoff
                    powered = index >= 2 and (index < 4 or handoff)
                    rows.append({
                        "name": name, "virtual_ns": index * 1000,
                        "gdsc": {"control": (0x22f001, 0x22f001, 0x22f000, 0x22f800,
                                              0x22f802, 0x22f802, 0x22f802)[index],
                                 "state-known": known, "powered": powered},
                        "rsc": {"handoff-profile": int(handoff), "request-known": handoff,
                                "request-on": handoff, "register-accessible": False},
                        "mdss": {"power-known": known, "power-on": powered,
                                 "register-accessible": handoff and index >= 5,
                                 "configuration-matches-sm8250": handoff and index == 6,
                                 "irq-level": False,
                                 "registers": [0x103e, 2, 1] if handoff and index == 6 else [0, 0, 0]}})
                checks.append({
                    "name": "authored_handoff_ubwc" if handoff else "no_handoff_hw_unknown",
                    "passed": True, "handoff_input_authored": handoff, "parent_fixture_authored": True,
                    "hardware_request_gpio_injected": False, "clock_override_used": False,
                    "child_irq_injected": False, "rejected_reads": 0 if handoff else 5,
                    "rejected_writes": 0 if handoff else 3, "stages": rows})
            checks.append({"name": "owned_children_reaped", "passed": True})
            processes = []
            for name in ("no-handoff", "authored-handoff"):
                processes.append({
                    "fixture": name, "actually_waited_and_reaped": True,
                    "exit_code": 0, "expected_exit_code": 0, "quit_sent": True,
                    "quit_acknowledged": True, "quit_error": None, "forced_terminate": False,
                    "forced_kill": False, "signals_to_preexisting_processes": False,
                    "unexpected_qtest_drain_lines": [], "irq_events": [],
                    "wait_calls": [{"called": "Popen.wait", "returned_exit_code": 0, "timeout_seconds": 10}],
                    "counters": {"qom_set": 0},
                    "drains": {channel: {"error": None, "terminal": "eof"} for channel in ("qmp", "qtest")}})
            result = {
                "schema": "tb371fc-dispcc-mdss-mainline-sequence-v1", "passed": True,
                "source_and_binary_unchanged": True, "qemu_elf": helper.ELF_ID,
                "qemu_elf_after": helper.ELF_ID,
                "linux_primary_commit": "85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e",
                "primary_sha256": {
                    "drivers/clk/qcom/dispcc-sm8250.c": "3ca29a9e75955aa707d820f5e67a1b94c34b69f901f4b275d45bab07e8538c56",
                    "drivers/clk/qcom/gdsc.c": "8446bd9f49c4e2f1b49dd614b399e25fe0eec532bb92cc0b5fd039041542dee5",
                    "drivers/clk/qcom/clk-alpha-pll.c": "d6936e6e7b6d316ecadd893eb0647465a36dbfa1f978829fc822b0adf33ae85c",
                    "drivers/clk/qcom/clk-rcg2.c": "fe59dad0a2b5b15503e86e0ea4939258b1969a9da7643f6bf6230be331f9d596",
                    "drivers/gpu/drm/msm/msm_mdss.c": "7633343141c618efeeb46abd186d70ee0d487f956f6f7b84186de6a86d9d72e9"},
                "source_files": {name: sources["qemu"]["files"]["tb371fc/tests/" + name] for name in (
                    "test_dispcc_mdss_mainline.py", "test_mdss_ubwc.py", "qce_bam_test_transport.py")},
                "checks": checks, "processes": processes,
                **dict.fromkeys(("physical_hardware_tested", "physical_handoff_observed",
                    "native_linux_probe_tested", "guest_cpu_executed", "whole_board_qualified",
                    "icc_sync_verified", "rendering_tested", "gcc_axi_carrier_qualified"), False)}
            stdout = (json.dumps({"passed": True, "checks": 3,
                                  "result": "/owned/tb371fc-results/dispcc-mdss-mainline/result.json"},
                                 sort_keys=True) + "\n").encode("ascii")
            return result, stdout

        def test_prior_mdss_only_accepts_its_original_single_summary_and_limited_scope(self):
            result, stdout = self.fixture()
            judged = helper.verify_mdss_component(result, stdout, sources["qemu"]["files"])
            self.assertEqual((judged["checks"], judged["processes"], judged["stages_per_process"]), (3, 2, 7))
            self.assertTrue(judged["verdict"])
            self.assertTrue(judged["authored_handoff_only"])
            self.assertFalse(judged["native_kernel_probe_observed"])
            self.assertFalse(judged["component_execution_repeated"])
            self.assertFalse(judged["physical_hardware_tested"])
            for raw in (stdout + b"\n", stdout + b'{"qualified": true}\n',
                        stdout.replace(b"\n", b"\r\n"),
                        stdout.replace(b'"checks": 3', b'"checks": true'),
                        stdout.replace(b"dispcc-mdss-mainline/", b"another-suite/")):
                with self.subTest(stdout=raw), self.assertRaises((ValueError, TypeError)):
                    helper.verify_mdss_component(result, raw, sources["qemu"]["files"])

        def test_prior_mdss_rejects_wrong_stages_processes_scope_sources_or_ubwc(self):
            base, stdout = self.fixture()
            mutations = (
                lambda r: r.update(passed=1),
                lambda r: r.update(physical_handoff_observed=True),
                lambda r: r.update(whole_board_qualified=0),
                lambda r: r["qemu_elf_after"].update(sha256="0" * 64),
                lambda r: r["source_files"]["test_mdss_ubwc.py"].update(sha256="0" * 64),
                lambda r: r["checks"][0].update(rejected_reads=4),
                lambda r: r["checks"][0]["stages"][2]["gdsc"].update(powered=False),
                lambda r: r["checks"][0]["stages"][4]["gdsc"].update(**{"state-known": True}),
                lambda r: r["checks"][1]["stages"].reverse(),
                lambda r: r["checks"][1]["stages"][-1]["mdss"].update(registers=[0x103f, 2, 1]),
                lambda r: r["processes"][0].update(exit_code=1),
                lambda r: r["processes"][0].update(wait_calls=[]),
                lambda r: r["processes"][0]["drains"]["qtest"].update(terminal="reset"),
            )
            # Do not mutate shared source or ELF dictionaries while authoring a bad report.
            for index, change in enumerate(mutations):
                with self.subTest(change=index):
                    result = copy.deepcopy(base)
                    change(result)
                    with self.assertRaises((ValueError, TypeError)):
                        helper.verify_mdss_component(result, stdout, sources["qemu"]["files"])


    class MemoryTransportErrorRuntimeFixtures(unittest.TestCase):
        """Real retained decoder errors; authored bytes are not guest observations."""

        def memory_case(self):
            f = MemoryExtractRuntimeFixtures("runTest")
            f.setUp()
            self.addCleanup(f.doCleanups)
            return f

        def author_error(self, f, original_serial, wire):
            marker = b"TB371FC_L3_ICC_MEMORY_HEX_V1 "
            f.serial = b"".join(line for line in original_serial.splitlines(keepends=True)
                                if marker not in line) + wire
            # Re-author the owned normal snapshot and prior domains, then run
            # the actual Linux error retainer rather than inventing its result.
            MdssFinishFixtures.producer_observe(f)
            snapshot = f.out / "guest" / helper.L3_MEMORY_SNAPSHOT_NAME
            if snapshot.exists():
                snapshot.unlink()
            original = consumer.read_observation_snapshot(
                f.serial_path, consumer.PDC_TRACE_MAX_BYTES, "owned error normal serial")
            self.assertFalse(consumer.retain_l3_icc_memory_extract(
                f.run, original, f.out / "guest", f.inputs, f.payload, f.extract_capture))
            self.assertFalse(snapshot.exists())
            return f.run[f.RESULT_KEY]["error"]

        def assert_unqualified_error(self, child, code):
            self.assertEqual(child["stage"], "original-serial-and-transport", child)
            self.assertEqual(child["error"]["message"], code)
            for key in ("passed", "verification_completed", "diagnostic_available",
                        "runtime_fd_inode_independently_reverified",
                        "runtime_pass_fds_independently_observed",
                        *helper.L3_MEMORY_RESULT_FALSE_FIELDS):
                self.assertIs(child[key], False, (key, child))

        def test_memory_extractor_error_retains_real_finite_stage_rc_and_line_identity(self):
            f = self.memory_case()
            base = f.serial + b"authored unrelated /owned/secret-path 0xfeedface\n"
            cases = (("mount", -19, b"", b"\n"),
                     ("read_all", -11, b"<6>[    1.123456] ", b"\r\n"),
                     ("empty", 0, b"", b"\n"),
                     ("mount", -(1 << 63), b"", b"\n"),
                     ("mount", (1 << 63) - 1, b"", b"\n"))
            for stage, rc, prefix, ending in cases:
                with self.subTest(stage=stage, rc=rc):
                    wire = (prefix + b"TB371FC_L3_ICC_MEMORY_HEX_V1 record=error stage=" +
                            stage.encode("ascii") + b" rc=" + str(rc).encode("ascii") + ending)
                    producer_error = self.author_error(f, base, wire)
                    child = f.invoke_extract()
                    self.assert_unqualified_error(child, "extractor-reported-error")
                    self.assertEqual(child["error"]["type"], "TransportError")
                    expected = {"code": "extractor-reported-error",
                                "physical_lf": f.serial.count(b"\n"),
                                "record_identity": helper.raw_identity(wire), "stage": stage, "rc": rc}
                    self.assertEqual(producer_error, expected)
                    self.assertEqual(child["error"]["transport"], expected)
                    encoded = (json.dumps({"transport": expected}, indent=2, sort_keys=True,
                                          ensure_ascii=True, allow_nan=False) + "\n").encode("ascii")
                    self.assertLessEqual(len(encoded), 1024)
                    report = json.dumps(child, sort_keys=True, allow_nan=False)
                    self.assertNotIn("/owned/secret-path", report)
                    self.assertNotIn("0xfeedface", report)
                    self.assertNotIn(wire.decode("ascii").strip(), report)
                    self.assertNotIn("snapshot", child)

        def test_memory_other_real_decoder_errors_keep_their_original_rejection(self):
            f = self.memory_case()
            base = f.serial
            marker = b"TB371FC_L3_ICC_MEMORY_HEX_V1 "
            cases = (
                (marker + b"record=error stage=unknown rc=-2\n", "transport-record-format"),
                (marker + b"record=error stage=mount rc=9223372036854775808\n", "transport-error-range"),
                (marker + b"record=begin bytes=1 chunks=1 chunk_bytes=384\n" +
                 marker + b"record=error stage=empty rc=0\n", "transport-error-after-begin"),
                (b"unrecognized-prefix " + marker + b"record=error stage=mount rc=-2\n",
                 "transport-record-prefix"),
                (b"", "transport-missing-envelope-or-end"),
            )
            for wire, code in cases:
                with self.subTest(code=code):
                    self.assertEqual(self.author_error(f, base, wire)["code"], code)
                    child = f.invoke_extract()
                    self.assert_unqualified_error(child, code)
                    self.assertEqual(child["error"]["type"], "TransportError")
                    self.assertNotIn("transport", child["error"])

        def test_memory_forged_or_malformed_details_do_not_replace_the_original_error(self):
            f = self.memory_case()
            wire = b"TB371FC_L3_ICC_MEMORY_HEX_V1 record=error stage=read_all rc=-11\n"
            valid = self.author_error(f, f.serial, wire)
            real_load_guard = consumer.load_guard
            mutations = (
                ("not-dict", lambda d: []),
                ("extra-key", lambda d: {**d, "raw": "/owned/not-for-report"}),
                ("wrong-code", lambda d: {**d, "code": "not-a-decoder-code"}),
                ("wrong-stage", lambda d: {**d, "stage": "/owned/not-for-report"}),
                ("bool-rc", lambda d: {**d, "rc": False}),
                ("large-rc", lambda d: {**d, "rc": 1 << 63}),
                ("bool-line", lambda d: {**d, "physical_lf": True}),
                ("large-line", lambda d: {**d, "physical_lf": 1000001}),
                ("extra-identity", lambda d: {**d, "record_identity": {**d["record_identity"], "raw": "x"}}),
                ("bool-size", lambda d: {**d, "record_identity": {**d["record_identity"], "bytes": True}}),
                ("large-size", lambda d: {**d, "record_identity": {**d["record_identity"], "bytes": 1025}}),
                ("bad-sha", lambda d: {**d, "record_identity": {**d["record_identity"], "sha256": "A" * 64}}),
                ("wrong-class", None),
                ("subclass", None),
            )
            for label, mutate in mutations:
                seen = []
                def loaded(name, raw, path):
                    module = real_load_guard(name, raw, path)
                    if name == "cpufreq_memory_finish_decoder":
                        decode = module.decode_transport
                        def changed(serial):
                            try:
                                return decode(serial)
                            except module.TransportError as error:
                                self.assertEqual(error.details, valid)
                                seen.append(True)
                                if label == "wrong-class":
                                    other = ValueError(str(error))
                                    other.details = dict(error.details)
                                    raise other
                                if label == "subclass":
                                    class DerivedTransportError(module.TransportError):
                                        pass
                                    other = DerivedTransportError(str(error))
                                    other.details = dict(error.details)
                                    raise other
                                error.details = mutate(copy.deepcopy(error.details))
                                raise
                        module.decode_transport = changed
                    return module
                with self.subTest(change=label), patch.object(consumer, "load_guard", side_effect=loaded):
                    child = f.invoke_extract()
                self.assertEqual(seen, [True])
                self.assert_unqualified_error(child, "extractor-reported-error")
                self.assertEqual(child["error"]["type"],
                                 "ValueError" if label == "wrong-class" else
                                 "DerivedTransportError" if label == "subclass" else "TransportError")
                self.assertNotIn("transport", child["error"])
                self.assertNotIn("/owned/not-for-report", json.dumps(child, sort_keys=True))

        def test_memory_error_details_leave_reproduced_strict_failure_and_selected_gate_unchanged(self):
            v = NativeVenusRuntimeFixtures("runTest")
            v.setUp()
            self.addCleanup(v.doCleanups)
            v.strict_failure_fixture()
            f = v.f
            previous_error = v.strict_message
            source_serial = v.owned.serial
            wire = b"TB371FC_L3_ICC_MEMORY_HEX_V1 record=error stage=read_all rc=-11\n"
            def failed_transport(*positional, **keywords):
                raw = source_serial(*positional, **keywords)
                return b"".join(line for line in raw.splitlines(keepends=True)
                                if b"TB371FC_L3_ICC_MEMORY_HEX_V1 " not in line) + wire
            with patch.object(v.owned, "serial", side_effect=failed_transport):
                v.retain_strict_failure()
            self.assertEqual(v.strict_message, previous_error)
            actual_validator = consumer.validate_profile_run
            with patch.object(consumer, "validate_profile_run", wraps=actual_validator) as validator:
                with self.assertRaises(ValueError) as failure:
                    helper.finish(f.call_args, f.report)
            self.assertEqual(str(failure.exception), previous_error)
            self.assertEqual(validator.call_count, 1)
            self.assertEqual(validator.call_args.args[0].encode("ascii"), f.serial)
            original = f.report["original_consumer_failure"]
            self.assertTrue(original["same_observation_failure_reproduced"])
            self.assertFalse(original["final_retention_verified"])
            self.assertEqual(original["finish_verification_error"], {
                "type": "ValueError",
                "message": "Selected independent L3 memory transport verification did not complete"})
            child = f.report["l3_icc_memory_snapshot_extract"]
            self.assert_unqualified_error(child, "extractor-reported-error")
            self.assertEqual(child["error"]["transport"], f.run[f.RESULT_KEY]["error"])
            for name in ("ufs_reference", "usb_reference", "qce_native_hash", "bwmon_native", "mdss_native"):
                self.assertIs(f.report[name]["passed"], True, f.report[name])
            v.assert_observation(f.report["native_venus_observation"])
            self.assertEqual(f.run["error"], previous_error)
            self.assertFalse(f.report["passed"])

    class TraceProducerCohortFixtures(unittest.TestCase):
        """Distinct literal deliveries around real owned readers and old validators.

        The two source tables below are external authored pins. The input
        manifests and delivery metadata are written separately as literals in
        case(); neither is generated from selected_bundle_cohort or those tables.
        Payload hashes authenticate owned bytes only, not a real producer run.
        """
        MEMORY_SOURCE = {
            "head_commit": "1" * 40, "producer_commit": "2" * 40, "producer_tree": "3" * 40,
            "run_id": 101, "artifact_id": 201, "event": "pull_request", "run_attempt": 1,
            "source_commit": "920e1db2525283d98831803c4be2ee217c396aa6",
            "kernel_release": "6.12.114-tb371fc-icc1",
        }
        VENUS_SOURCE = {
            "head_commit": "4" * 40, "producer_commit": "5" * 40, "producer_tree": "6" * 40,
            "run_id": 102, "artifact_id": 202, "event": "push", "run_attempt": 1,
            "source_commit": "920e1db2525283d98831803c4be2ee217c396aa6",
            "kernel_release": "6.12.114-tb371fc-icc1",
        }

        @contextlib.contextmanager
        def case(self, native):
            import zipfile
            with tempfile.TemporaryDirectory(prefix="tb371fc-owned-cohort-") as temporary, \
                    contextlib.ExitStack() as stack:
                root = Path(temporary)
                bundle_root = root / "bundle"
                if native:
                    record, _ = trace_runtime_bundle(bundle_root)
                    record["producer"].update(commit="5" * 40, tree="6" * 40)
                    record["source_only_inventory_sha256"] = "b" * 64
                    run = {"id": 102, "head_sha": "4" * 40, "event": "push"}
                    metadata = {"id": 202, "name": "tb371fc-icc-kernel-102-1",
                                "workflow_run": {"id": 102, "head_sha": "4" * 40}}
                else:
                    bundle_root.mkdir()
                    record = fixtures.input_fixture(bundle_root)[0]
                    wanted = {**dict.fromkeys(helper.UFS_CONFIG_KEYS, "y"), **memory_fixtures.CONFIG}
                    prefixes = tuple((name + "=").encode("ascii") for name in wanted)
                    disabled = {("# " + name + " is not set").encode("ascii") for name in wanted}
                    config = b"\n".join(line for line in (bundle_root / "config").read_bytes().splitlines()
                                        if not line.startswith(prefixes) and line not in disabled) + b"\n"
                    config += "".join(name + "=y\n" if value == "y" else
                                      "# " + name + " is not set\n"
                                      for name, value in wanted.items()).encode("ascii")
                    fixtures.msm.replace_config(bundle_root, record, config)
                    memory_fixtures.select_memory(record, config)
                    record["producer"].update(commit="2" * 40, tree="3" * 40)
                    record["source_only_inventory_sha256"] = "a" * 64
                    run = {"id": 101, "head_sha": "1" * 40, "event": "pull_request"}
                    metadata = {"id": 201, "name": "tb371fc-icc-kernel-101-1",
                                "workflow_run": {"id": 101, "head_sha": "1" * 40}}
                record["source_commit"] = "920e1db2525283d98831803c4be2ee217c396aa6"
                pin = fixtures.hash22.save_record(bundle_root, record)
                options = {"venus_core_inputs": True} if native else {"msm_inputs": True}
                bundle, payload = consumer.read_cpufreq_bundle(
                    bundle_root, pin, l3_icc_memory_snapshot_inputs=True, **options)
                archive = root / "owned.zip"
                with zipfile.ZipFile(archive, "x") as stream:
                    for name, raw in sorted(payload.items()):
                        stream.writestr(name, raw)
                archive_id = helper.identity(archive)
                metadata.update(size_in_bytes=archive_id["bytes"],
                                digest="sha256:" + archive_id["sha256"], expired=False)
                run.update(run_attempt=1, status="completed", conclusion="success",
                           repository={"full_name": "cyjin-yl/TB371FC-6.12", "private": False})
                manifest = helper.raw_identity(payload["bundle.json"])
                if native:
                    pins = {
                        "VENUS_BUNDLE_SOURCE": {**self.VENUS_SOURCE, "zip": archive_id},
                        "VENUS_BUNDLE_MANIFEST_ID": manifest,
                        "VENUS_PUBLIC_PINS": {name: helper.raw_identity(raw) for name, raw in payload.items()
                                             if name != "bundle.json"},
                        "VENUS_SOURCE_INVENTORY_SHA256": "b" * 64,
                    }
                else:
                    plan = bundle["msm_module_plan"]
                    pins = {
                        "L3_MEMORY_BUNDLE_SOURCE": {**self.MEMORY_SOURCE, "zip": archive_id},
                        "L3_MEMORY_BUNDLE_MANIFEST_ID": manifest,
                        "L3_MEMORY_PUBLIC_PINS": {name: helper.raw_identity(payload[name])
                                                 for name in helper.L3_MEMORY_PUBLIC_PINS},
                        "L3_MEMORY_SOURCE_INVENTORY_SHA256": "a" * 64,
                        "L3_MEMORY_MSM_PLAN_SHA256": plan["sha256"],
                        "L3_MEMORY_MSM_PLAN_COUNT": plan["selected_module_count"],
                        "L3_MEMORY_MSM_LOAD_ORDER": tuple(plan["load_order"]),
                    }
                for name, value in pins.items():
                    stack.enter_context(patch.object(helper, name, value))
                stack.enter_context(patch.object(helper, "selected_bundle_cohort", original_cohort_selector))
                def imported(_name, path):
                    self.assertEqual(Path(path), consumer_path)
                    return consumer
                stack.enter_context(patch.object(helper, "import_pinned_module", side_effect=imported))
                yield SimpleNamespace(root=root, native=native, record=record, summary=bundle,
                                      payload=payload, manifest=manifest, archive=archive,
                                      metadata=metadata, run=run, calls=0)

        def verify(self, case, summary=None):
            return helper.verify_l3_icc_memory_summary(
                case.summary if summary is None else summary, case.manifest, native_venus=case.native)

        def prepare(self, case, *, metadata=None, run=None):
            case.calls += 1
            current = case.root / ("prepare-" + str(case.calls))
            current.mkdir()
            for name, value in (
                    ("metadata.json", case.metadata if metadata is None else metadata),
                    ("run.json", case.run if run is None else run),
                    ("repository.json", {"full_name": "cyjin-yl/TB371FC-6.12",
                                         "private": False, "visibility": "public"})):
                helper.write_json(current / name, value)
            out = current / "out"
            out.mkdir()
            call = SimpleNamespace(linux_repo=args.linux_repo, bundle_archive=case.archive,
                bundle_metadata=current / "metadata.json", bundle_run_metadata=current / "run.json",
                bundle_repository_metadata=current / "repository.json")
            helper.READ_SNAPSHOTS.clear()
            report = {}
            options = dict(native_mdss=True, l3_icc_memory_snapshot_inputs=True,
                           l3_icc_memory_snapshot_extract=True)
            if case.native:
                options.update(native_venus=True, native_videocc=True)
            result = helper.prepare_bundle(call, out, report, **options)
            return result, report

        def test_complete_fixed_delivery_selection_and_legacy_defaults_are_distinct(self):
            old = original_cohort_selector(l3_icc_memory_snapshot_inputs=True)
            new = original_cohort_selector(native_venus=True, l3_icc_memory_snapshot_inputs=True)
            self.assertEqual({key: old[key] for key in (
                "head_commit", "producer_commit", "producer_tree", "run_id", "artifact_id", "event")},
                {"head_commit": "337fd256fa9120add2280273f820f6979455769b",
                 "producer_commit": "08eba2752e1796175a43505d6cd0fbb523856f11",
                 "producer_tree": "8fda694fd246eca3d4bc139f513f2b2b67dce16c",
                 "run_id": 48975126517, "artifact_id": 16618297557, "event": "pull_request"})
            self.assertEqual({key: new[key] for key in (
                "head_commit", "producer_commit", "producer_tree", "run_id", "artifact_id", "event")},
                {"head_commit": "bf6038b13a3483406a99a3eee9647f9ae67e392d",
                 "producer_commit": "bf6038b13a3483406a99a3eee9647f9ae67e392d",
                 "producer_tree": "25bfd761a0cc2013f3cd30599cd9d44c9b503447",
                 "run_id": 49087115373, "artifact_id": 16665119840, "event": "push"})
            self.assertEqual(old["inventory"],
                             "7bb1f74db5b6487f8001aa76a63066439ea6eb7dbaa1cabd6e33aa03f76263ec")
            self.assertEqual(new["inventory"],
                             "a7826bf08301985832a82f4a777667b2f1f7a06d24a06c1c29828fe789b801a3")
            self.assertFalse(old["trace_events"])
            self.assertTrue(new["trace_events"])
            self.assertNotEqual(old["public_pins"]["config"], new["public_pins"]["config"])
            self.assertNotEqual(old["producer_sources"], new["producer_sources"])
            self.assertEqual(len(new["public_pins"]), 38)
            legacy = original_cohort_selector()
            self.assertEqual((legacy["run_id"], legacy["producer_commit"], legacy["zip"]),
                             (helper.BUNDLE_RUN_ID, helper.BUNDLE_PRODUCER_COMMIT, helper.BUNDLE_ZIP_ID))
            self.assertIsNone(legacy["inventory"])
            self.assertFalse(legacy["trace_events"])
            for bad in (None, 0, 1, "true"):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    original_cohort_selector(native_venus=bad, l3_icc_memory_snapshot_inputs=True)
            with self.assertRaises(ValueError):
                original_cohort_selector(native_venus=True)

        def test_owned_old_and_new_zip_readers_bind_whole_literal_deliveries(self):
            for native, count, producer, run_id in ((False, 28, "2" * 40, 101),
                                                    (True, 32, "5" * 40, 102)):
                with self.subTest(native=native), self.case(native) as case:
                    summary, report = self.prepare(case)
                    self.assertEqual(summary["producer_commit"], producer)
                    self.assertEqual(summary["new_signed_module_count"], count)
                    self.assertEqual(report["bundle_source_run"]["id"], run_id)
                    self.assertEqual(summary["manifest"], case.manifest)
                    self.assertEqual(len(report["bundle_leaves"]), count + 7)
                    self.assertEqual(helper.TRACE_EVENTS_FIELD in summary, native)
                    proof = self.verify(case)
                    self.assertFalse(any(proof["input_review_scope"].values()))
                    if native:
                        small = proof["trace_events_input_verification"]
                        self.assertFalse(small["producer_policy_replayed"])
                        self.assertFalse(small["runtime_event_availability_proven"])
                        self.assertEqual(small["consumer_sidecar_identity"], helper.raw_identity(
                            json.dumps(summary[helper.TRACE_EVENTS_FIELD], sort_keys=True,
                                       separators=(",", ":"), ensure_ascii=True).encode("ascii")))
                        self.assertNotIn("dependency_sources", small)
                        self.assertLess(len(json.dumps(small)), 1024)
                    else:
                        self.assertNotIn("trace_events_input_verification", proof)

        def test_both_delivery_directions_and_producer_hybrids_reject(self):
            with self.case(False) as old, self.case(True) as new:
                for selected, other in ((old, new), (new, old)):
                    for label in ("run", "artifact", "head", "event", "attempt"):
                        metadata, run = copy.deepcopy((selected.metadata, selected.run))
                        if label == "run":
                            run["id"] = other.run["id"]
                            metadata["workflow_run"]["id"] = other.run["id"]
                        elif label == "artifact":
                            metadata["id"] = other.metadata["id"]
                        elif label == "head":
                            run["head_sha"] = other.run["head_sha"]
                            metadata["workflow_run"]["head_sha"] = other.run["head_sha"]
                        elif label == "event":
                            run["event"] = other.run["event"]
                        else:
                            run["run_attempt"] = 2
                        with self.subTest(native=selected.native, field=label), \
                                patch.object(helper, "selected_member", wraps=helper.selected_member) as members, \
                                self.assertRaises(ValueError):
                            self.prepare(selected, metadata=metadata, run=run)
                        self.assertEqual(members.call_count, 0)
                    for field in ("producer_commit", "producer_tree"):
                        changed = copy.deepcopy(selected.summary)
                        changed[field] = other.summary[field]
                        with self.subTest(native=selected.native, field=field), \
                                self.assertRaisesRegex(ValueError, "L3 memory bundle provenance differs"):
                            self.verify(selected, changed)

        def test_config_inventory_and_producer_source_members_never_mix(self):
            with self.case(False) as old, self.case(True) as new:
                for selected, other in ((old, new), (new, old)):
                    for label in ("config", "inventory", "source-group"):
                        changed = copy.deepcopy(selected.summary)
                        target = changed["l3_icc_memory_snapshot_inputs"]
                        foreign = other.summary["l3_icc_memory_snapshot_inputs"]
                        if label == "config":
                            target["producer_memory_snapshot"]["config"] = copy.deepcopy(
                                foreign["producer_memory_snapshot"]["config"])
                        elif label == "inventory":
                            target["producer_source_only_inventory_sha256"] = \
                                foreign["producer_source_only_inventory_sha256"]
                        else:
                            source = "scripts/research/build/icc_kernel_bundle.py"
                            target["producer_source_declarations"][source] = copy.deepcopy(
                                foreign["producer_source_declarations"][source])
                        with self.subTest(native=selected.native, field=label), self.assertRaises(ValueError):
                            self.verify(selected, changed)
                    self.verify(selected)

        def test_new_receipt_presence_and_small_actual_private_scope_are_exact(self):
            with self.case(False) as old, self.case(True) as new:
                changed = copy.deepcopy(new.summary)
                changed.pop(helper.TRACE_EVENTS_FIELD)
                with self.assertRaisesRegex(ValueError, "sidecar shape differs"):
                    self.verify(new, changed)
                changed = copy.deepcopy(old.summary)
                changed[helper.TRACE_EVENTS_FIELD] = copy.deepcopy(new.summary[helper.TRACE_EVENTS_FIELD])
                with self.assertRaisesRegex(ValueError, "orphan trace-events"):
                    self.verify(old, changed)
                for field in ("consumer_effective_config_reverified", "consumer_image_ikconfig_reverified",
                              "consumer_baseline_config_reverified", "consumer_requested_config_reverified",
                              "consumer_dependency_source_bytes_reverified"):
                    for value in (not new.summary[helper.TRACE_EVENTS_FIELD][field], 1):
                        changed = copy.deepcopy(new.summary)
                        changed[helper.TRACE_EVENTS_FIELD][field] = value
                        with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                            self.verify(new, changed)
                changed = copy.deepcopy(new.summary)
                changed[helper.TRACE_EVENTS_FIELD]["producer_inputs"]["effective_config"] = \
                    old.summary["l3_icc_memory_snapshot_inputs"]["producer_memory_snapshot"]["config"]
                with self.assertRaisesRegex(ValueError, "producer declaration differs: effective_config"):
                    self.verify(new, changed)
                changed = copy.deepcopy(new.summary)
                changed["trace_events_profile"] = "icc-l3-trace-events-v1"
                with self.assertRaisesRegex(ValueError, "inside the admitted consumer sidecar"):
                    self.verify(new, changed)

        def test_runtime_children_preserve_complete_sidecar_and_delivery_binding(self):
            # Runtime control flow uses the existing explicitly authored compiler,
            # DT and serial fixture. The independent source-group tests are above.
            trace = TraceWindowRuntimeFixtures("runTest")
            trace.setUp()
            self.addCleanup(trace.doCleanups)
            trace.select()
            children = trace.invoke("ufs", "usb", "native", "mdss", "memory", "venus", "trace")
            for name in ("ufs", "usb", "qce_native_hash", "bwmon_native", "mdss"):
                self.assertIs(children[name]["passed"], True, children[name])
            trace.f.assert_extract_complete(children["memory"])
            trace.v.assert_observation(children["venus"])
            trace.assert_trace(children["trace"])
            sidecar = trace.f.before["icc_kernel_bundle"][helper.TRACE_EVENTS_FIELD]
            for record in (trace.f.build, trace.f.launch, trace.f.run):
                self.assertEqual(record["icc_kernel_bundle"][helper.TRACE_EVENTS_FIELD], sidecar)
            self.assertEqual(len(trace.f.fd_roles()), 7)
            original = copy.deepcopy(trace.f.before["bundle_source_run"])
            trace.f.before["bundle_source_run"]["id"] = 101
            rejected = trace.invoke("trace")["trace"]
            self.assertFalse(rejected["verification_completed"])
            self.assertIn("selected complete cohort", rejected["error"]["message"])
            trace.f.before["bundle_source_run"] = original

        def test_late_bundle_sidecar_change_cannot_replace_reproduced_strict_failure(self):
            trace = TraceWindowRuntimeFixtures("runTest")
            trace.setUp()
            self.addCleanup(trace.doCleanups)
            trace.v.strict_failure_fixture()
            trace.select()
            f = trace.f
            original = consumer.validate_profile_run
            changed = []
            def after_original_failure(*positional, **keywords):
                try:
                    return original(*positional, **keywords)
                except ValueError as error:
                    self.assertEqual(str(error), trace.v.strict_message)
                    path = f.inputs / "icc-bundle/bundle.json"
                    record = json.loads(path.read_bytes())
                    self.assertTrue(record[helper.TRACE_EVENTS_FIELD]["configuration_closure_verified"])
                    record[helper.TRACE_EVENTS_FIELD]["configuration_closure_verified"] = False
                    path.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="ascii")
                    changed.append(path)
                    raise
            with patch.object(consumer, "validate_profile_run", side_effect=after_original_failure), \
                    self.assertRaises(ValueError) as failure:
                helper.finish(f.call_args, f.report)
            self.assertEqual(str(failure.exception), trace.v.strict_message)
            self.assertEqual(len(changed), 1)
            retained = f.report["original_consumer_failure"]
            self.assertTrue(retained["same_observation_failure_reproduced"])
            self.assertFalse(retained["final_retention_verified"])
            self.assertIn("finish_verification_error", retained)
            self.assertFalse(f.report["passed"])
            for name in ("ufs_reference", "usb_reference", "qce_native_hash", "bwmon_native", "mdss_native"):
                self.assertIs(f.report[name]["passed"], True, f.report[name])
            trace.assert_trace(f.report["l3_icc_trace_window"])

    class ConsumerFailureDiagnosticFixtures(unittest.TestCase):
        """Bounded projections of owned failures, never a substitute runtime verdict."""

        def case(self, *, whole=False, strict=False):
            trace = TraceWindowRuntimeFixtures("runTest")
            trace.setUp()
            self.addCleanup(trace.doCleanups)
            if strict:
                trace.v.strict_failure_fixture()
            elif whole:
                trace.v.test_venus_whole_finish_keeps_seven_children_before_original_strict_failure()
            trace.select()
            return trace

        def failed_transport(self, trace, suffix=b""):
            f = trace.f
            serial = trace.v.owned.serial
            read = consumer.read_observation_snapshot
            retain = consumer.retain_native_venus
            captures = []
            def owned_serial(*positional, **keywords):
                return serial(*positional, **keywords) + suffix
            def opened(path, maximum, label):
                if Path(path) == f.serial_path and label == "authored normal native Venus serial":
                    raw, capture = consumer._l3_icc_trace_window_read(path, maximum, normal_serial=True)
                    captures.append(capture)
                    return raw, consumer.observation_identity(raw, maximum)
                return read(path, maximum, label)
            def selected_retain(*positional, **keywords):
                return retain(*positional, **{**keywords, "l3_icc_trace_window": True})
            with patch.object(trace.v.owned, "serial", side_effect=owned_serial), \
                    patch.object(consumer, "read_observation_snapshot", side_effect=opened), \
                    patch.object(consumer, "retain_native_venus", side_effect=selected_retain):
                trace.v.refresh()
            self.assertEqual(len(captures), 1)
            capture = consumer.l3_icc_trace_window_capture(f.inputs, f.build)
            for record in (f.launch, f.run):
                record[helper.L3_TRACE_WINDOW_FIELDS[2]] = copy.deepcopy(capture)
            with self.assertRaisesRegex(ValueError, "missing, reordered, duplicated or incorrect guest observations") as error:
                consumer.validate_run_log(f.serial.decode("utf-8"))
            f.run["error"] = str(error.exception)
            f.run["failure_observation_artifacts"] = {
                "serial": {"qualified": False, **helper.observation(f.serial)}}
            f.run["serial"] = copy.deepcopy(f.run["failure_observation_artifacts"]["serial"])
            result = consumer.retain_l3_icc_trace_window(
                f.run, (f.serial, helper.observation(f.serial)), f.out / "guest", f.inputs,
                f.build, f.payload, capture, captures[0])
            self.assertFalse(result)
            producer = f.run[helper.L3_TRACE_WINDOW_FIELDS[3]]
            self.assertEqual(producer["error"], {
                "code": "trace-window-input-or-retention-rejected",
                "detail": "l3-icc-trace-window:wire-unavailable"})
            self.assertIn("serial_capture", producer)
            self.assertNotIn("serial_identity", producer)
            f.seal()
            return producer

        def assert_binding_failure(self, child):
            self.assertEqual(child["stage"], "original-normal-serial", child)
            self.assertEqual(child["error"], {
                "type": "ValueError",
                "message": "L3 ICC trace-window serial is not the original normal opened-FD capture"})
            for key in ("passed", "verification_completed", "diagnostic_available",
                        "retained_inputs_verified", "retained_serial_verified",
                        "retained_outputs_verified", *helper.L3_TRACE_WINDOW_FALSE_FIELDS):
                self.assertIs(child[key], False, (key, child))
            self.assertNotIn("observation", child)

        def project(self, raw):
            with tempfile.TemporaryDirectory(prefix="consumer-diagnostic-owned-") as temporary:
                path = Path(temporary) / "serial"
                path.write_bytes(raw)
                original, capture = consumer._l3_icc_trace_window_read(
                    path, consumer.PDC_TRACE_MAX_BYTES, normal_serial=True)
                return helper._consumer_serial_diagnostic(
                    consumer, original, {"serial": helper.observation(original)},
                    {"serial_capture": capture, "error": {
                        "code": "trace-window-input-or-retention-rejected",
                        "detail": "l3-icc-trace-window:wire-unavailable"}},
                    capture, capture, None)

        def test_real_missing_wire_keeps_primary_run_error_and_split_binding_diagnostics(self):
            trace = self.case(whole=True)
            cpu = b"[    7.123456] TB371FC_CPUFREQ_REFERENCE_V1 record=error step=policy-deadline code=-110\r\n"
            fault = b"BUG: owned /not-for-report/stack 0xfeedface\n"
            producer = self.failed_transport(trace, cpu + fault)
            f = trace.f
            scanner = helper._consumer_serial_failure_scan
            with patch.object(helper, "_consumer_serial_failure_scan", wraps=scanner) as scanned:
                with self.assertRaisesRegex(ValueError, "Pre/post-launch flags differ"):
                    helper.finish(f.call_args, f.report)
            self.assertEqual(scanned.call_count, 1)
            self.assertIs(scanned.call_args.args[0], consumer)
            self.assertEqual(scanned.call_args.args[1], f.serial)
            child = f.report["l3_icc_trace_window"]
            self.assert_binding_failure(child)
            diagnostic = child["consumer_serial_diagnostic"]
            self.assertEqual(diagnostic["bindings"], {
                "normal_snapshot_identity_matches_current": True,
                "producer_serial_identity_matches_current": False,
                "original_opened_fd_capture_matches_current": True,
                "producer_serial_identity_present": False})
            self.assertEqual(diagnostic["producer_error"], producer["error"])
            scan = diagnostic["scan"]
            self.assertEqual(scan["guest_markers"]["observed_count"], 1)
            self.assertEqual(scan["guest_markers"]["matching_prefix_count"], 1)
            self.assertEqual(scan["guest_markers"]["first_difference"], {
                "marker_index": 1, "expected": {"step": "uname", "value": 0},
                "observed": {"state": "not-observed"}})
            self.assertEqual(scan["cpufreq_errors"]["first"], {
                "state": "parsed", "step": "policy-deadline", "code": -110,
                "physical_lf": f.serial[:f.serial.index(cpu)].count(b"\n") + 1,
                "line_identity": helper.raw_identity(cpu)})
            self.assertEqual(scan["kernel_fault_patterns"]["BUG:"]["count"], 1)
            self.assertEqual(scan["kernel_fault_patterns"]["BUG:"]["first"]["line_identity"],
                             helper.raw_identity(fault))
            run = f.report["consumer_run_diagnostic"]
            self.assertEqual(run["original_error"]["text"], f.run["error"])
            self.assertEqual(run["run_json_identity"], helper.raw_identity(
                helper.READ_SNAPSHOTS[str((f.out / "guest/run.json").absolute())]))
            self.assertEqual([run[key] for key in (
                "guest_checks_completed", "guest_kernel_boot_observed", "guest_pid1_observed", "qemu_exit_code")],
                [False, True, True, 0])
            self.assertNotIn("original_consumer_failure", f.report)
            encoded = json.dumps({"consumer_run_diagnostic": run,
                                  "consumer_serial_diagnostic": diagnostic},
                                 indent=2, sort_keys=True, ensure_ascii=True, allow_nan=False) + "\n"
            self.assertLessEqual(len(encoded.encode("ascii")), 8 * 1024)
            self.assertNotIn("/not-for-report/stack", encoded)
            self.assertNotIn("0xfeedface", encoded)
            self.assertFalse(f.report["passed"])
            for name in ("ufs_reference", "usb_reference", "qce_native_hash", "bwmon_native", "mdss_native"):
                self.assertIs(f.report[name]["passed"], True, f.report[name])

        def test_snapshot_and_opened_fd_must_each_match_before_any_scan(self):
            trace = self.case()
            self.failed_transport(trace)
            f = trace.f
            saved = copy.deepcopy(f.run)
            for mode in ("snapshot", "opened-fd"):
                f.run = copy.deepcopy(saved)
                if mode == "snapshot":
                    f.run["observation_snapshot_identities"]["serial"]["sha256"] = "0" * 64
                else:
                    f.run[helper.L3_TRACE_WINDOW_FIELDS[3]]["serial_capture"]["stat"]["st_ino"] += 1
                with self.subTest(binding=mode), patch.object(
                        helper, "_consumer_serial_failure_scan",
                        side_effect=AssertionError("unbound bytes must not be scanned")) as scanned:
                    child = trace.invoke()["trace"]
                self.assert_binding_failure(child)
                self.assertEqual(scanned.call_count, 0)
                diagnostic = child["consumer_serial_diagnostic"]
                self.assertEqual(diagnostic["scan"], {
                    "available": False, "reason": "original-snapshot-or-capture-not-bound"})
                self.assertIs(diagnostic["bindings"]["normal_snapshot_identity_matches_current"],
                              mode != "snapshot")
                self.assertIs(diagnostic["bindings"]["original_opened_fd_capture_matches_current"],
                              mode != "opened-fd")
            f.run = saved

        def test_logical_marker_order_and_physical_identities_are_not_conflated(self):
            first = (consumer.MARKER + "step=pid1 actual=1 expected=1").encode("ascii")
            second = (consumer.MARKER + "step=uname actual=0 expected=0").encode("ascii")
            for separator in (b"\v", "\u2028".encode("utf-8"), b"\r"):
                for code in (-(1 << 63), 0, (1 << 63) - 1):
                    with self.subTest(separator=separator, code=code):
                        markers = first + separator + second + b"\r\n"
                        cpu = ("[ 1.2] " + consumer.CPUFREQ_MARKER +
                               "record=error step=policy-wait code=" + str(code) + "\n").encode("ascii")
                        later = (consumer.CPUFREQ_MARKER +
                                 "record=error step=peer-feedback code=-22\n").encode("ascii")
                        fault = b"Kernel panic Oops: BUG: Internal error: BUG: /private/not-output 0xabcdef\n"
                        raw = markers + cpu + later + fault
                        with self.assertRaisesRegex(ValueError, "missing, reordered, duplicated or incorrect"):
                            consumer.validate_log(raw.decode("utf-8"))
                        diagnostic = self.project(raw)
                        scan = diagnostic["scan"]
                        self.assertTrue(scan["available"])
                        self.assertEqual(scan["guest_markers"]["matching_prefix_count"], 2)
                        self.assertEqual(scan["guest_markers"]["observed_count"], 2)
                        tail = scan["guest_markers"]["tail_identities"]
                        self.assertEqual([row["physical_lf"] for row in tail], [1, 1])
                        self.assertEqual([row["line_identity"] for row in tail],
                                         [helper.raw_identity(markers)] * 2)
                        self.assertEqual(scan["cpufreq_errors"]["observed_count"], 2)
                        self.assertEqual(scan["cpufreq_errors"]["first"]["code"], code)
                        self.assertEqual(scan["cpufreq_errors"]["first"]["physical_lf"], 2)
                        self.assertEqual(scan["cpufreq_errors"]["first"]["line_identity"], helper.raw_identity(cpu))
                        self.assertEqual({key: value["count"] for key, value in
                                          scan["kernel_fault_patterns"].items()},
                                         {"Kernel panic": 1, "Oops:": 1, "BUG:": 2, "Internal error:": 1})
                        encoded = json.dumps(diagnostic)
                        self.assertNotIn("/private/not-output", encoded)
                        self.assertNotIn("0xabcdef", encoded)

        def test_unknown_missing_and_unparseable_records_remain_finite_and_unqualified(self):
            secret = "private-unrecognized-step"
            raw = ((consumer.MARKER + "step=" + secret + " actual=0 expected=0\n") +
                   (consumer.CPUFREQ_MARKER + "record=error step=" + secret + " code=-2\n")).encode("ascii")
            scan = self.project(raw)["scan"]
            self.assertEqual(scan["guest_markers"]["first_difference"]["observed"], {"state": "unknown-step"})
            self.assertEqual(scan["cpufreq_errors"]["first"]["state"], "unparsed")
            self.assertNotIn(secret, json.dumps(scan))
            empty = self.project(b"owned unrelated line without any selected marker\n")["scan"]
            self.assertFalse(empty["guest_markers"]["observed"])
            self.assertEqual(empty["guest_markers"]["observed_count"], 0)
            self.assertEqual(empty["cpufreq_errors"], {"observed_count": 0, "first": None})
            self.assertTrue(empty["unobserved_does_not_exclude_failure"])
            for raw in (b"\xff\n",
                        (consumer.MARKER + "step=pid1 actual=" + "9" * 80 + " expected=1\n").encode("ascii"),
                        (consumer.CPUFREQ_MARKER +
                         "record=error step=policy-wait code=9223372036854775808\n").encode("ascii")):
                with self.subTest(identity=helper.raw_identity(raw)):
                    diagnostic = self.project(raw)
                    self.assertEqual(diagnostic["scan"], {
                        "available": False, "reason": "projection-unavailable"})
                    self.assertNotIn("guest_markers", diagnostic["scan"])
                    self.assertFalse(diagnostic["qualified"])

        def test_diagnostic_exceptions_and_budgets_cannot_replace_the_binding_error(self):
            trace = self.case()
            self.failed_transport(trace)
            for mode in ("scan-exception", "combined-budget", "child-budget"):
                actual_bound = helper._l3_icc_trace_window_report_bytes
                actual_scan = helper._consumer_serial_failure_scan
                def bounded(child):
                    if mode == "child-budget" and "consumer_serial_diagnostic" in child:
                        raise ValueError("owned optional-diagnostic budget boundary")
                    return actual_bound(child)
                def scan(*positional):
                    if mode == "scan-exception":
                        raise ValueError("/private/not-for-error")
                    result = actual_scan(*positional)
                    if mode == "combined-budget":
                        result["owned_oversize"] = "x" * (8 * 1024)
                    return result
                with self.subTest(failure=mode), \
                        patch.object(helper, "_consumer_serial_failure_scan", side_effect=scan), \
                        patch.object(helper, "_l3_icc_trace_window_report_bytes", side_effect=bounded):
                    child = trace.invoke()["trace"]
                self.assert_binding_failure(child)
                self.assertNotIn("/private/not-for-error", json.dumps(child))
                if mode == "child-budget":
                    self.assertNotIn("consumer_serial_diagnostic", child)
                elif mode == "combined-budget":
                    self.assertFalse(child["consumer_serial_diagnostic"]["available"])
                else:
                    self.assertFalse(child["consumer_serial_diagnostic"]["scan"]["available"])
                stored, within_budget = helper._l3_icc_trace_window_final_child(
                    copy.deepcopy(child), "2026-12-13T00:00:00.000000+00:00")
                self.assertTrue(within_budget)
                self.assertEqual(stored["error"], child["error"])

        def test_successful_trace_and_real_strict_failure_keep_their_existing_contracts(self):
            trace = self.case()
            child = trace.invoke()["trace"]
            trace.assert_trace(child)
            self.assertNotIn("consumer_serial_diagnostic", child)
            trace.doCleanups()
            trace = self.case(strict=True)
            f = trace.f
            with self.assertRaises(ValueError) as error:
                helper.finish(f.call_args, f.report)
            self.assertEqual(str(error.exception), trace.v.strict_message)
            self.assertTrue(f.report["original_consumer_failure"]["same_observation_failure_reproduced"])
            self.assertTrue(f.report["original_consumer_failure"]["final_retention_verified"])
            trace.assert_trace(f.report["l3_icc_trace_window"])
            self.assertNotIn("consumer_serial_diagnostic", f.report["l3_icc_trace_window"])
            original = f.report["consumer_run_diagnostic"]["original_error"]
            self.assertEqual(original["text"], trace.v.strict_message[:240])
            self.assertEqual(original["identity"], helper.raw_identity(trace.v.strict_message.encode("utf-8")))
            self.assertIs(original["truncated"], len(trace.v.strict_message) > 240)
            self.assertFalse(f.report["passed"])

    class ProviderCensusDiagnosticFixtures(unittest.TestCase):
        """Owned census wire through the real decoder and original outer retention."""

        def setUp(self):
            for name in ("l3_icc_provider_census.py", "test_l3_icc_provider_census_decode.py"):
                self.assertEqual(helper.identity(directory / name)["sha256"],
                                 helper.LINUX_FILES[helper.LINUX_PREFIX + name])
            self.census = helper.import_pinned_module(
                "l3_icc_provider_census", directory / "l3_icc_provider_census.py")
            self.fixture = helper.import_pinned_module(
                "provider_census_outer_owned_fixtures",
                directory / "test_l3_icc_provider_census_decode.py")

        def case(self, rows=None, *, wire=None, strict=False):
            trace = TraceWindowRuntimeFixtures("runTest")
            trace.setUp()
            self.addCleanup(trace.doCleanups)
            if strict:
                trace.v.strict_failure_fixture()
            census_wire = self.fixture.encoded(rows) if wire is None and rows is not None else (wire or b"")
            actual_wire = trace.fixture.wire_capture
            def with_census(*positional, **keywords):
                return actual_wire(*positional, **keywords) + census_wire
            with patch.object(trace.fixture, "wire_capture", side_effect=with_census):
                trace.select()
            return trace

        def table(self, report, name):
            return [dict(zip(report[name[:-1] + "_columns"], row)) for row in report[name]]

        def test_complete_same_raw_preserves_all_nodes_unknowns_and_link_errors(self):
            rows = self.fixture.fixture((0, 2, 6, -1, 4), missing=(13,))
            node = self.fixture.picked(rows, "node", 2)
            node.update(link_read_rc=-5, link_close_rc=-9, link_eof=0, link_errors=1)
            attributes = self.fixture.picked(rows, "node_attributes", 0)
            attributes.update(state_after_rc=2, state_after=1)
            trace = self.case(rows)
            f = trace.f
            actual_read = consumer._l3_icc_trace_window_read
            serial_reads = []
            def read(path, *positional, **keywords):
                if Path(path) == f.serial_path:
                    serial_reads.append(str(path))
                return actual_read(path, *positional, **keywords)
            original = copy.deepcopy((f.run, f.launch, f.build))
            with patch.object(consumer, "_l3_icc_trace_window_read", side_effect=read):
                child = trace.invoke()["trace"]
            trace.assert_trace(child)
            self.assertEqual(len(serial_reads), 2)  # Original initial and final reads, no census read.
            self.assertEqual((f.run, f.launch, f.build), original)
            observed = child["provider_census_diagnostic"]
            self.assertTrue(observed["available"])
            self.assertFalse(observed["qualified"])
            self.assertTrue(observed["protocol_complete"])
            self.assertTrue(observed["observation_consistent"])
            self.assertEqual(observed["serial_identity"], {
                "bytes": len(f.serial), "sha256": hashlib.sha256(f.serial).hexdigest(),
                "physical_lines": f.serial.count(b"\n") + int(not f.serial.endswith(b"\n")),
                "ends_with_newline": f.serial.endswith(b"\n")})
            nodes = self.table(observed, "nodes")
            self.assertEqual([node["index"] for node in nodes], list(range(14)))
            self.assertEqual((nodes[0]["state_before_value"], nodes[0]["state_after_value"]), (0, 1))
            self.assertEqual((nodes[2]["link_read_rc"], nodes[2]["link_close_rc"],
                              nodes[2]["link_eof"], nodes[2]["link_errors"]), (-5, -9, False, 1))
            self.assertEqual((nodes[12]["driver_before_rc"], nodes[12]["state_before_rc"],
                              nodes[12]["state_before_value"], nodes[12]["state_before_interpretation"]),
                             (-2, -2, -1, "missing"))
            self.assertEqual((nodes[13]["matches"], nodes[13]["state_before_rc"],
                              nodes[13]["state_before_value"], nodes[13]["state_before_interpretation"]),
                             (0, -125, -1, "not_observed"))
            links = self.table(observed, "links")
            self.assertEqual(len(links), 4)
            self.assertEqual([link["status_value"] for link in links], [0, 2, 6, -1])
            self.assertEqual(links[3]["status_interpretation"], "invalid_format")
            self.assertEqual(observed["producer_link_summary"]["status_unknown"], 1)
            self.assertEqual(observed["producer_link_summary"]["status_unparsed"], 1)
            self.assertEqual(links[0]["supplier_same_path_node_indices"], [0])
            self.assertEqual(links[0]["consumer_same_path_node_indices"], [])
            consumer_path = self.fixture.picked(rows, "link_path", 0, "consumer")["path"].encode("ascii")
            self.assertEqual(links[0]["consumer_identity"],
                             [len(consumer_path), hashlib.sha256(consumer_path).hexdigest()])
            self.assertEqual(observed["sample_verification"]["omitted_nonactive_count"], 0)
            self.assertEqual(observed["sample_verification"]["unreported_unique_link_count"], 1)
            self.assertTrue(observed["sample_verification"]["all_nonactive_details_output"])
            self.assertFalse(observed["sample_verification"]["all_unique_link_details_output"])
            self.assertTrue(all(value is False for value in observed["scope"].values()))
            for key in ("source_or_binary_identity_authenticated", "sysfs_reread",
                        "driver_probe_succeeded_inferred", "nonactive_is_a_blocker_set"):
                self.assertIs(observed[key], False)
            rendered = (json.dumps({"provider_census_diagnostic": observed}, indent=2, sort_keys=True,
                                   ensure_ascii=True) + "\n").encode("ascii")
            self.assertLessEqual(len(rendered), 40 * 1024)
            self.assertNotIn("/sys/devices/platform/consumer-", rendered.decode("ascii"))

        def test_all_sixteen_samples_omissions_and_extreme_errors_are_never_silently_trimmed(self):
            rows = self.fixture.fixture((1,) * 128, long_paths=True)
            trace = self.case(rows)
            observed = trace.invoke()["trace"]["provider_census_diagnostic"]
            self.assertTrue(observed["available"], observed)
            self.assertEqual(len(observed["nodes"]), 14)
            self.assertEqual([row[0] for row in observed["links"]],
                             list(range(8)) + list(range(120, 128)))
            self.assertEqual(observed["producer_link_summary"]["nonactive"], 128)
            self.assertEqual(observed["sample_verification"]["sample_count"], 16)
            self.assertEqual(observed["sample_verification"]["omitted_nonactive_count"], 112)
            self.assertFalse(observed["sample_verification"]["first_last_selection_fully_verified"])
            trace.doCleanups()
            rows = self.fixture.fixture((-1,) * 128, long_paths=True)
            for row in rows:
                if row["record"] == "node_attributes":
                    for phase in ("before", "after"):
                        for name in ("state", "waiting"):
                            row[name + "_" + phase + "_rc"] = -(1 << 63)
                            row[name + "_" + phase] = -1
                elif row["record"] == "link_sample":
                    for name in ("status", "sync_only", "runtime_pm", "auto_remove"):
                        row[name + "_rc"] = -(1 << 63)
                        row[name] = -1
            self.fixture.picked(rows, "links")["attribute_errors"] = 4 * 128
            raw = self.fixture.encoded(rows)
            decoded = self.census.decode_census(raw)
            self.assertEqual(len(decoded["output_link_samples"]), 16)
            observed = helper._provider_census_diagnostic(
                consumer, args.linux_repo, raw, helper.observation(raw))
            self.assertTrue(observed["available"], observed)
            self.assertEqual(len(observed["nodes"]), 14)
            self.assertEqual(len(observed["links"]), 16)
            for node in self.table(observed, "nodes"):
                self.assertEqual((node["state_before_rc"], node["state_before_value"],
                                  node["state_before_interpretation"]),
                                 (-(1 << 63), -1, "unavailable_error"))
            for link in self.table(observed, "links"):
                self.assertEqual((link["status_rc"], link["status_value"],
                                  link["status_interpretation"]),
                                 (-(1 << 63), -1, "unavailable_error"))

        def test_each_original_serial_binding_rejects_before_census_decode(self):
            trace = self.case(self.fixture.fixture((2,)))
            f = trace.f
            original = copy.deepcopy(f.run)
            for mode in ("normal-snapshot", "producer-identity", "initial-capture"):
                f.run = copy.deepcopy(original)
                producer = f.run[helper.L3_TRACE_WINDOW_FIELDS[3]]
                if mode == "normal-snapshot":
                    f.run["observation_snapshot_identities"]["serial"]["sha256"] = "0" * 64
                elif mode == "producer-identity":
                    producer["serial_identity"]["sha256"] = "0" * 64
                else:
                    producer["serial_capture"]["stat"]["st_ino"] += 1
                with self.subTest(binding=mode), patch.object(
                        helper, "_provider_census_diagnostic",
                        side_effect=AssertionError("must not decode unbound bytes")) as decode:
                    child = trace.invoke()["trace"]
                self.assertEqual(child["error"]["message"],
                                 "L3 ICC trace-window serial is not the original normal opened-FD capture")
                self.assertFalse(child["verification_completed"])
                self.assertNotIn("provider_census_diagnostic", child)
                decode.assert_not_called()

        def test_decoder_source_and_projection_errors_are_only_optional_unavailable(self):
            for mode in ("missing", "truncated", "source", "projection"):
                rows = self.fixture.fixture((2,))
                wire = b"" if mode == "missing" else self.fixture.encoded(rows[:-1] if mode == "truncated" else rows)
                trace = self.case(wire=wire)
                actual_read, actual_dumps = helper.regular_read, json.dumps
                def read(path, cap=None, digest_only=False):
                    if mode == "source" and Path(path) == directory / "l3_icc_provider_census.py" and not digest_only:
                        return b"owned wrong decoder source\n"
                    return actual_read(path, cap, digest_only)
                def dumps(value, *positional, **keywords):
                    if mode == "projection" and type(value) is dict and set(value) == {"provider_census_diagnostic"}:
                        raise ValueError("/private/not-for-diagnostic")
                    return actual_dumps(value, *positional, **keywords)
                with self.subTest(failure=mode), patch.object(helper, "regular_read", side_effect=read), \
                        patch.object(helper.json, "dumps", side_effect=dumps):
                    child = trace.invoke()["trace"]
                trace.assert_trace(child)
                observed = child["provider_census_diagnostic"]
                self.assertFalse(observed["available"])
                self.assertFalse(observed["qualified"])
                self.assertNotIn("nodes", observed)
                self.assertNotIn("/private/", json.dumps(child))
                if mode in ("missing", "truncated"):
                    self.assertEqual(observed["stage"], "decode")
                    self.assertEqual(observed["code"], "census-missing-envelope-or-end")
                else:
                    self.assertEqual(observed["stage"], mode)
                trace.doCleanups()

        def test_final_serial_retention_precedes_publication_and_strict_failure_stays_original(self):
            trace = self.case(self.fixture.fixture((2,)))
            f = trace.f
            actual = helper._provider_census_diagnostic
            replaced = []
            def changed_after_decode(*positional):
                result = actual(*positional)
                self.assertTrue(result["available"])
                temporary = f.serial_path.with_name("owned-census-late-serial")
                temporary.write_bytes(f.serial_path.read_bytes())
                temporary.replace(f.serial_path)
                replaced.append(True)
                return result
            with patch.object(helper, "_provider_census_diagnostic", side_effect=changed_after_decode), \
                    patch.object(helper, "verify_l3_icc_trace_window_retention",
                                 wraps=helper.verify_l3_icc_trace_window_retention) as final:
                child = trace.invoke()["trace"]
            self.assertEqual(replaced, [True])
            self.assertEqual(final.call_count, 1)
            self.assertEqual(child["error"]["message"],
                             "Final L3 ICC trace-window original normal serial inode, links or bytes changed")
            self.assertFalse(child["verification_completed"])
            self.assertNotIn("provider_census_diagnostic", child)
            trace.doCleanups()
            trace = self.case(self.fixture.fixture((2,)), strict=True)
            f = trace.f
            with self.assertRaises(ValueError) as error:
                helper.finish(f.call_args, f.report)
            self.assertEqual(str(error.exception), trace.v.strict_message)
            self.assertTrue(f.report["original_consumer_failure"]["same_observation_failure_reproduced"])
            self.assertTrue(f.report["original_consumer_failure"]["final_retention_verified"])
            trace.assert_trace(f.report["l3_icc_trace_window"])
            self.assertTrue(f.report["l3_icc_trace_window"]["provider_census_diagnostic"]["available"])
            self.assertFalse(f.report["passed"])

        def test_optional_projection_budget_preserves_actual_utc_and_existing_verdict(self):
            trace = self.case(self.fixture.fixture((2,)))
            child = trace.invoke()["trace"]
            diagnostic = child.pop("provider_census_diagnostic")
            original = copy.deepcopy(child)
            stamp = "2026-12-13T00:00:00.000000+00:00"
            bound = len(helper._l3_icc_trace_window_report_bytes({**child, "completed_utc": stamp}))
            for headroom in (512, 0):
                with self.subTest(headroom=headroom), patch.object(
                        helper, "L3_TRACE_WINDOW_REPORT_MAX", bound + headroom):
                    result = helper._with_provider_census_diagnostic(child, diagnostic)
                    self.assertNotIn("completed_utc", result)
                    published, within_budget = helper._l3_icc_trace_window_final_child(result, stamp)
                    self.assertTrue(within_budget)
                    self.assertEqual(published["completed_utc"], stamp)
                    self.assertNotIn("error", published)
                    if headroom:
                        self.assertEqual(published["provider_census_diagnostic"], {
                            "schema": "tb371fc-l3-icc-provider-census-diagnostic-v1",
                            "available": False, "qualified": False, "reason": "child-budget"})
                    else:
                        self.assertNotIn("provider_census_diagnostic", published)
                    for key, value in original.items():
                        self.assertEqual(published[key], value)

    class VenusSourceMessageDiagnosticFixtures(unittest.TestCase):
        """Owned message literals and the existing retained trace/census boundary."""

        MESSAGES = (
            ("probe-error", b"probe with driver qcom-venus failed with error -5", -5),
            ("probe-defer", b"Driver qcom-venus requests probe deferral", None),
            ("probe-reject", b"probe with driver qcom-venus rejects match -19", -19),
            ("nonlegacy-binding", b"non legacy binding", None),
            ("opp-table-error", b"invalid OPP table in device tree", None),
            ("firmware-load-error", b"fail to load video firmware", None),
            ("firmware-direct-error",
             b"Direct firmware load for /private/owned-video.mdt failed with error -2", -2),
            ("firmware-memory-region-missing", b"no memory-region specified", None),
            ("firmware-memory-region-lookup-error", b"failed to lookup reserved memory-region", None),
            ("mdt-metadata-error",
             b"error -2147483648 reading firmware /private/owned-video.mdt metadata", -(1 << 31)),
            ("mdt-init-error", b"error -12 initializing firmware /private/owned-video.mdt", -12),
            ("mdt-setup-error", b"error -22 setting up firmware /private/owned-video.mdt", -22),
            ("mdt-segment-load-error", b"error -2 loading /private/owned-video.b00", -2),
            ("mdt-segment-range-error", b"segment outside memory range", None),
            ("hfi-uc-region-error", b"invalid setting for UC_REGION", None),
            ("hfi-core-reset-error", b"failed to reset venus core", None),
            ("hfi-command-queue-error", b"write to iface cmd queue failed (-28)", -28),
        )

        @staticmethod
        def target(message, ending=b"\n"):
            return b"<6>[   14.000000] qcom-venus aa00000.video-codec: " + message + ending

        def trace_case(self, messages=b"", *, strict=False):
            census = ProviderCensusDiagnosticFixtures("runTest")
            census.setUp()
            self.addCleanup(census.doCleanups)
            wire = census.fixture.encoded(census.fixture.fixture((2,))) + messages
            return census.case(wire=wire, strict=strict)

        def test_seventeen_formats_preserve_attribution_errno_and_source_scope(self):
            target = [self.target(message, b"\r\n" if i == 16 else b"\n")
                      for i, (_, message, _) in enumerate(self.MESSAGES)]
            other = [b"qcom-venus aa00000.video-codec.extra: " + message + b"\n"
                     for _, message, _ in self.MESSAGES]
            wrong_driver = [b"qcom-other aa00000.video-codec: " + message + b"\n"
                            for _, message, _ in self.MESSAGES]
            unattributed = [b"[ 15.0] " + message + b"\n" for _, message, _ in self.MESSAGES]
            raw = b"".join(target + other + wrong_driver + unattributed)
            observed = helper.observe_venus_source_messages(raw)
            self.assertEqual(observed["schema"], "tb371fc-venus-source-message-observation-v1")
            self.assertEqual(observed["serial_identity"], helper.raw_identity(raw))
            self.assertEqual(observed["target_message_count"], 17)
            self.assertEqual(observed["known_message_other_device_count"], 34)
            self.assertEqual(observed["known_message_without_device_prefix_count"], 17)
            self.assertEqual(observed["physical_lf_lines_scanned"], 68)
            self.assertTrue(observed["format_coverage_complete"])
            self.assertEqual(observed["categories"], {
                name: {"count": 1, "first_physical_lf": i + 1, "last_physical_lf": i + 1}
                for i, (name, _, _) in enumerate(self.MESSAGES)})
            selected = list(range(1, 9)) + list(range(10, 18))
            self.assertEqual([row["physical_lf"] for row in observed["samples"]], selected)
            for row in observed["samples"]:
                index = row["physical_lf"] - 1
                self.assertEqual(row["category"], self.MESSAGES[index][0])
                self.assertEqual(row["message_errno"], self.MESSAGES[index][2])
                self.assertEqual(row["line_identity"], helper.raw_identity(target[index]))
                self.assertTrue(row["target_driver_matched"])
                self.assertTrue(row["target_device_token_matched"])
            self.assertEqual(observed["omitted_target_message_count"], 1)
            self.assertEqual(observed["emitted_sample_count"], 16)
            self.assertEqual(observed["source_format_references"]["repository"], "gregkh/linux")
            self.assertEqual(observed["source_format_references"]["commit"],
                             "85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e")
            self.assertEqual(set(observed["source_format_references"]["files"]), {
                "drivers/base/dd.c", "drivers/base/firmware_loader/main.c",
                "drivers/media/platform/qcom/venus/pm_helpers.c",
                "drivers/media/platform/qcom/venus/firmware.c",
                "drivers/soc/qcom/mdt_loader.c",
                "drivers/media/platform/qcom/venus/hfi_venus.c"})
            self.assertEqual({name for name, value in observed["scope"].items() if value}, {
                "physical_serial_order_only", "only_listed_formats_recognized"})
            self.assertTrue(all(type(value) is bool for value in observed["scope"].values()))
            rendered = json.dumps(observed, sort_keys=True)
            self.assertNotIn("/private/", rendered)
            self.assertNotIn("probe_errno", observed)
            for _, message, _ in self.MESSAGES:
                self.assertNotIn(message.decode("ascii"), rendered)

        def test_physical_line_errno_fragment_and_absence_boundaries_remain_visible(self):
            def padded(ending):
                raw = self.target(b"non legacy binding", ending)
                return raw.replace(b"[", b"[" + b" " * (512 - len(raw)), 1)
            full_lf, full_crlf = padded(b"\n"), padded(b"\r\n")
            self.assertEqual((len(full_lf), len(full_crlf)), (512, 512))
            wires = [
                full_lf, full_crlf, full_lf.replace(b"[", b"[ ", 1),
                self.target(b"non\tlegacy binding"), self.target(b"non legacy binding\x80"),
                self.target(b"non legacy binding", b"\r\r\n"),
                self.target(b"probe with driver qcom-venus failed with error 0"),
                self.target(b"probe with driver qcom-venus failed with error -2147483648"),
                self.target(b"probe with driver qcom-venus failed with error 1"),
                self.target(b"probe with driver qcom-venus failed with error -2147483649"),
                self.target(b"probe with driver qcom-venus failed with error -0"),
                self.target(b"probe with driver qcom-venus failed with error +1"),
                self.target(b"probe with driver qcom-venus failed with error 00"),
            ]
            fragment = b"/private/owned-unterminated-fragment"
            raw = b"".join(wires) + fragment
            observed = helper.observe_venus_source_messages(raw)
            self.assertEqual(observed["physical_lf_lines_scanned"], 13)
            self.assertEqual(observed["overlong_line_count"], 1)
            self.assertEqual(observed["control_or_nonascii_line_count"], 3)
            self.assertEqual(observed["out_of_range_errno_line_count"], 2)
            self.assertEqual(observed["target_message_count"], 4)
            self.assertEqual([row["physical_lf"] for row in observed["samples"]], [1, 2, 7, 8])
            self.assertEqual([row["message_errno"] for row in observed["samples"]],
                             [None, None, 0, -(1 << 31)])
            self.assertEqual(observed["samples"][1]["line_identity"], helper.raw_identity(full_crlf))
            self.assertEqual(observed["unterminated_fragment"], {
                "physical_lf": 14, "identity": helper.raw_identity(fragment)})
            self.assertTrue(observed["scan_reached_end"])
            self.assertFalse(observed["format_coverage_complete"])
            self.assertNotIn("/private/", json.dumps(observed))
            with self.assertRaises(ValueError):
                helper.observe_venus_source_messages(bytearray(b"not-bytes"))
            for raw in (b"", b"owned unrelated line\n"):
                with self.subTest(identity=helper.raw_identity(raw)):
                    diagnostic = helper._venus_source_messages_diagnostic(raw, helper.observation(raw))
                    self.assertTrue(diagnostic["available"])
                    self.assertFalse(diagnostic["qualified"])
                    self.assertEqual(diagnostic["observation"]["observation_status"], "not-observed")
                    self.assertEqual(diagnostic["observation"]["target_message_count"], 0)
                    self.assertFalse(diagnostic["observation"]["scope"]["probe_success_proven"])

        def test_million_lf_prefix_keeps_global_first_and_last_samples(self):
            limit = 1_000_000
            self.assertEqual(helper.VENUS_MESSAGE_SCAN_LIMIT, limit)
            target = self.target(b"non legacy binding")
            ignored = self.target(b"probe with driver qcom-venus failed with error -5")
            raw = target * 32 + b"\n" * (limit - 33) + target + ignored + b"private-tail"
            observed = helper.observe_venus_source_messages(raw)
            self.assertEqual(observed["serial_identity"], helper.raw_identity(raw))
            self.assertEqual(observed["physical_lf_lines_scanned"], limit)
            self.assertEqual(observed["target_message_count"], 33)
            self.assertEqual(observed["categories"], {
                "nonlegacy-binding": {"count": 33, "first_physical_lf": 1,
                                      "last_physical_lf": limit}})
            self.assertEqual([row["physical_lf"] for row in observed["samples"]],
                             list(range(1, 9)) + list(range(26, 33)) + [limit])
            self.assertEqual(observed["omitted_target_message_count"], 17)
            self.assertEqual(observed["emitted_sample_count"], 16)
            self.assertTrue(all(row["line_identity"] == helper.raw_identity(target)
                                for row in observed["samples"]))
            self.assertFalse(observed["scan_reached_end"])
            self.assertFalse(observed["format_coverage_complete"])
            self.assertIsNone(observed["unterminated_fragment"])  # Beyond the bounded prefix.
            self.assertNotIn("probe-error", observed["categories"])
            self.assertNotIn("private-tail", json.dumps(observed))

        def test_bound_trace_publishes_after_census_and_retention_without_new_serial_reads(self):
            messages = self.target(b"non legacy binding") + self.target(
                b"probe with driver qcom-venus failed with error -5")
            trace = self.trace_case(messages)
            f = trace.f
            with patch.object(helper, "_venus_source_messages_diagnostic", return_value=None):
                baseline = trace.invoke()["trace"]
            self.assertTrue(baseline["provider_census_diagnostic"]["available"])
            original = copy.deepcopy((f.run, f.launch, f.build))
            events, serial_reads = [], []
            actual_read = consumer._l3_icc_trace_window_read
            actual_retention = helper.verify_l3_icc_trace_window_retention
            actual_json = helper.verify_json_snapshots
            actual_census = helper._with_provider_census_diagnostic
            actual_observe = helper.observe_venus_source_messages
            def read(path, *positional, **keywords):
                if Path(path) == f.serial_path:
                    serial_reads.append(str(path))
                return actual_read(path, *positional, **keywords)
            def retention(*positional, **keywords):
                result = actual_retention(*positional, **keywords)
                events.append("retention")
                return result
            def snapshots():
                result = actual_json()
                events.append("json")
                return result
            def census(*positional):
                result = actual_census(*positional)
                events.append("census")
                return result
            def observe(raw):
                self.assertEqual(events[-3:], ["retention", "json", "census"])
                self.assertEqual(raw, f.serial)
                events.append("venus")
                return actual_observe(raw)
            with patch.object(consumer, "_l3_icc_trace_window_read", side_effect=read), \
                    patch.object(helper, "verify_l3_icc_trace_window_retention", side_effect=retention), \
                    patch.object(helper, "verify_json_snapshots", side_effect=snapshots), \
                    patch.object(helper, "_with_provider_census_diagnostic", side_effect=census), \
                    patch.object(helper, "observe_venus_source_messages", side_effect=observe):
                child = trace.invoke()["trace"]
            trace.assert_trace(child)
            self.assertEqual(events[-4:], ["retention", "json", "census", "venus"])
            self.assertEqual(len(serial_reads), 2)
            self.assertEqual((f.run, f.launch, f.build), original)
            self.assertEqual({key: value for key, value in child.items()
                              if key != "venus_source_messages_diagnostic"}, baseline)
            diagnostic = child["venus_source_messages_diagnostic"]
            self.assertTrue(diagnostic["available"])
            self.assertTrue(diagnostic["serial_identity_matches_bound_capture"])
            self.assertTrue(diagnostic["original_normal_serial_only"])
            self.assertFalse(diagnostic["qualified"])
            self.assertEqual(diagnostic["serial_identity"], child["serial"])
            self.assertEqual(diagnostic["observation"]["serial_identity"], helper.raw_identity(f.serial))
            self.assertGreaterEqual(diagnostic["observation"]["target_message_count"], 2)
            tail = diagnostic["observation"]["samples"][-2:]
            self.assertEqual([row["category"] for row in tail], ["nonlegacy-binding", "probe-error"])
            self.assertEqual([row["message_errno"] for row in tail], [None, -5])
            self.assertEqual([row["line_identity"] for row in tail], [
                helper.raw_identity(self.target(b"non legacy binding")),
                helper.raw_identity(self.target(b"probe with driver qcom-venus failed with error -5"))])
            self.assertFalse(diagnostic["observation"]["scope"]["probe_callback_entry_proven"])
            self.assertFalse(diagnostic["observation"]["scope"]["message_errno_is_probe_errno"])
            venus = trace.invoke("venus")["venus"]
            trace.v.assert_observation(venus)
            self.assertIsNone(venus["probe_errno"])
            self.assertFalse(venus["probe_result_available"])

        def test_unbound_late_changed_and_exceptional_diagnostics_keep_the_old_child(self):
            messages = self.target(b"non legacy binding")
            trace = self.trace_case(messages)
            f = trace.f
            original = copy.deepcopy(f.run)
            for mode in ("normal-snapshot", "producer-identity", "initial-capture"):
                f.run = copy.deepcopy(original)
                producer = f.run[helper.L3_TRACE_WINDOW_FIELDS[3]]
                if mode == "normal-snapshot":
                    f.run["observation_snapshot_identities"]["serial"]["sha256"] = "0" * 64
                elif mode == "producer-identity":
                    producer["serial_identity"]["sha256"] = "0" * 64
                else:
                    producer["serial_capture"]["stat"]["st_ino"] += 1
                with self.subTest(binding=mode), patch.object(
                        helper, "observe_venus_source_messages",
                        side_effect=AssertionError("must not inspect unbound bytes")) as observe:
                    child = trace.invoke()["trace"]
                self.assertEqual(child["error"]["message"],
                                 "L3 ICC trace-window serial is not the original normal opened-FD capture")
                self.assertFalse(child["verification_completed"])
                self.assertNotIn("provider_census_diagnostic", child)
                self.assertNotIn("venus_source_messages_diagnostic", child)
                observe.assert_not_called()
            f.run = copy.deepcopy(original)
            actual_census = helper._provider_census_diagnostic
            def changed_after_census(*positional):
                result = actual_census(*positional)
                temporary = f.serial_path.with_name("owned-venus-late-serial")
                temporary.write_bytes(f.serial_path.read_bytes())
                temporary.replace(f.serial_path)
                return result
            with patch.object(helper, "_provider_census_diagnostic", side_effect=changed_after_census), \
                    patch.object(helper, "observe_venus_source_messages",
                                 side_effect=AssertionError("must not inspect unretained bytes")) as observe:
                child = trace.invoke()["trace"]
            self.assertEqual(child["error"]["message"],
                             "Final L3 ICC trace-window original normal serial inode, links or bytes changed")
            self.assertFalse(child["verification_completed"])
            self.assertNotIn("venus_source_messages_diagnostic", child)
            observe.assert_not_called()
            trace.doCleanups()

            trace = self.trace_case(messages)
            with patch.object(helper, "_venus_source_messages_diagnostic", return_value=None):
                baseline = trace.invoke()["trace"]
            actual_dumps = helper.json.dumps
            def dumps(value, *positional, **keywords):
                if type(value) is dict and set(value) == {"venus_source_messages_diagnostic"}:
                    raise ValueError("/private/owned-diagnostic-error")
                return actual_dumps(value, *positional, **keywords)
            for mode in ("observer", "projection", "factory", "appender"):
                with self.subTest(error=mode), contextlib.ExitStack() as stack:
                    if mode == "projection":
                        stack.enter_context(patch.object(helper.json, "dumps", side_effect=dumps))
                    else:
                        name = {"observer": "observe_venus_source_messages",
                                "factory": "_venus_source_messages_diagnostic",
                                "appender": "_with_venus_source_messages_diagnostic"}[mode]
                        stack.enter_context(patch.object(
                            helper, name, side_effect=ValueError("/private/owned-diagnostic-error")))
                    child = trace.invoke()["trace"]
                trace.assert_trace(child)
                self.assertEqual({key: value for key, value in child.items()
                                  if key != "venus_source_messages_diagnostic"}, baseline)
                self.assertEqual(child["provider_census_diagnostic"], baseline["provider_census_diagnostic"])
                self.assertNotIn("/private/owned-diagnostic-error", json.dumps(child))
                if mode in ("observer", "projection"):
                    self.assertEqual(child["venus_source_messages_diagnostic"], {
                        "schema": "tb371fc-venus-source-messages-diagnostic-v1",
                        "available": False, "qualified": False, "reason": "projection-unavailable"})
                else:
                    self.assertNotIn("venus_source_messages_diagnostic", child)

        def test_independent_and_actual_utc_budgets_keep_census_and_original_strict_failure(self):
            raw = b"".join(self.target(message) for _, message, _ in self.MESSAGES)
            serial_id = helper.observation(raw)
            diagnostic = helper._venus_source_messages_diagnostic(raw, serial_id)
            self.assertTrue(diagnostic["available"], diagnostic)
            self.assertEqual(len(diagnostic["observation"]["categories"]), 17)
            self.assertEqual(len(diagnostic["observation"]["samples"]), 16)
            rendered = (json.dumps({"venus_source_messages_diagnostic": diagnostic},
                                   indent=2, sort_keys=True, ensure_ascii=True,
                                   allow_nan=False) + "\n").encode("ascii")
            self.assertEqual(helper.VENUS_MESSAGE_REPORT_LIMIT, 16 * 1024)
            self.assertLessEqual(len(rendered), 16 * 1024)
            changed_metadata = {**serial_id, "line_count": serial_id["line_count"] + 1}
            rejected = helper._venus_source_messages_diagnostic(raw, changed_metadata)
            self.assertEqual(rejected, {
                "schema": "tb371fc-venus-source-messages-diagnostic-v1",
                "available": False, "qualified": False, "reason": "projection-unavailable"})

            trace = self.trace_case(self.target(b"non legacy binding"))
            child = trace.invoke()["trace"]
            trace.assert_trace(child)
            diagnostic = child.pop("venus_source_messages_diagnostic")
            self.assertTrue(diagnostic["available"])
            original = copy.deepcopy(child)
            self.assertTrue(child["provider_census_diagnostic"]["available"])
            self.assertIs(helper._with_venus_source_messages_diagnostic(child, None), child)
            with patch.object(helper, "VENUS_MESSAGE_REPORT_LIMIT", 1):
                unavailable = helper._venus_source_messages_diagnostic(
                    trace.f.serial, helper.observation(trace.f.serial))
            self.assertEqual(unavailable, {
                "schema": "tb371fc-venus-source-messages-diagnostic-v1",
                "available": False, "qualified": False, "reason": "projection-budget"})
            limited = helper._with_venus_source_messages_diagnostic(child, unavailable)
            self.assertEqual(limited["provider_census_diagnostic"], child["provider_census_diagnostic"])
            self.assertEqual({key: value for key, value in limited.items()
                              if key != "venus_source_messages_diagnostic"}, original)

            stamp = "2026-12-13T00:00:00.000000+00:00"
            bound = len(helper._l3_icc_trace_window_report_bytes({**child, "completed_utc": stamp}))
            for headroom in (512, 0):
                base = copy.deepcopy(child)
                with self.subTest(headroom=headroom), patch.object(
                        helper, "L3_TRACE_WINDOW_REPORT_MAX", bound + headroom):
                    result = helper._with_venus_source_messages_diagnostic(base, diagnostic)
                    self.assertEqual(base, original)
                    self.assertNotIn("completed_utc", result)
                    if not headroom:
                        self.assertIs(result, base)
                    published, within_budget = helper._l3_icc_trace_window_final_child(result, stamp)
                self.assertTrue(within_budget)
                self.assertEqual(published["completed_utc"], stamp)
                self.assertNotIn("error", published)
                if headroom:
                    self.assertEqual(published["venus_source_messages_diagnostic"], {
                        "schema": "tb371fc-venus-source-messages-diagnostic-v1",
                        "available": False, "qualified": False, "reason": "child-budget"})
                else:
                    self.assertNotIn("venus_source_messages_diagnostic", published)
                for key, value in original.items():
                    self.assertEqual(published[key], value)
            trace.doCleanups()

            trace = self.trace_case(self.target(
                b"probe with driver qcom-venus failed with error -5"), strict=True)
            f = trace.f
            with self.assertRaises(ValueError) as error:
                helper.finish(f.call_args, f.report)
            self.assertEqual(str(error.exception), trace.v.strict_message)
            self.assertTrue(f.report["original_consumer_failure"]["same_observation_failure_reproduced"])
            self.assertTrue(f.report["original_consumer_failure"]["final_retention_verified"])
            trace.assert_trace(f.report["l3_icc_trace_window"])
            diagnostic = f.report["l3_icc_trace_window"]["venus_source_messages_diagnostic"]
            self.assertTrue(diagnostic["available"])
            self.assertFalse(diagnostic["qualified"])
            self.assertFalse(diagnostic["observation"]["scope"]["message_errno_is_probe_errno"])
            self.assertTrue(f.report["l3_icc_trace_window"]["provider_census_diagnostic"]["available"])
            self.assertFalse(f.report["passed"])

    loader = unittest.defaultTestLoader
    suite = unittest.TestSuite((loader.loadTestsFromTestCase(MdssFinishFixtures),
                               loader.loadTestsFromTestCase(MdssComponentReceiptTests),
                               loader.loadTestsFromTestCase(MemoryExtractRuntimeFixtures),
                               loader.loadTestsFromTestCase(VideoccRuntimeFixtures),
                               loader.loadTestsFromTestCase(NativeVenusRuntimeFixtures),
                               loader.loadTestsFromTestCase(NativeVenusFirmwareRuntimeFixtures),
                               loader.loadTestsFromTestCase(TraceWindowRuntimeFixtures),
                               loader.loadTestsFromTestCase(TraceKernelConfigRuntimeFixtures),
                               loader.loadTestsFromTestCase(MemoryTransportErrorRuntimeFixtures),
                               loader.loadTestsFromTestCase(TraceProducerCohortFixtures),
                               loader.loadTestsFromTestCase(ConsumerFailureDiagnosticFixtures),
                               loader.loadTestsFromTestCase(ProviderCensusDiagnosticFixtures),
                               loader.loadTestsFromTestCase(VenusSourceMessageDiagnosticFixtures)))
    helper.require(suite.countTestCases() == 116, "MDSS/QFPROM/L3/memory/VIDEOCC/Venus/firmware/trace/config/error/cohort/diagnostic/census/venus-messages fixture method inventory changed")
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
