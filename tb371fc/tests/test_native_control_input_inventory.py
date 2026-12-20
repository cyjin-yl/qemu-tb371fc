#!/usr/bin/env python3
"""Authored finite data-reader fixtures; no kernel, module or guest execution."""
import copy
import importlib.util
import io
import json
from pathlib import Path
import unittest
import zipfile

SPEC = importlib.util.spec_from_file_location(
    "usb_failed_run_artifact_review",
    Path(__file__).resolve().parents[1] / "scripts/usb_failed_run_artifact_review.py")
READER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(READER)


class NativeInputInventoryTests(unittest.TestCase):
    def fixture(self):
        config = (
            b"CONFIG_QCOM_ICC_BWMON=m\nCONFIG_DRM=m\nCONFIG_DRM_MSM=m\n"
            b"CONFIG_DRM_MSM_MDSS=y\nCONFIG_DRM_MSM_DPU=y\n"
            b"CONFIG_SM_DISPCC_8250=y\nCONFIG_SM_VIDEOCC_8250=y\n"
            b"CONFIG_VIDEO_QCOM_VENUS=m\nCONFIG_CRYPTO_DEV_QCE=m\n"
            b"CONFIG_UNSELECTED_PRIVATE_VALUE=do-not-copy-this-value\n")
        builtin = b"kernel/crypto/cryptomgr.ko\n"
        public = {"config": READER.identity(config),
                  "modules.builtin": READER.identity(builtin)}
        for filename in READER.MODULE_FILES:
            public["modules/" + filename] = {"bytes": 32, "sha256": "1" * 64}
        manifest = {"public_files": public,
                    "modules": [{"filename": name} for name in READER.MODULE_FILES]}
        return config, builtin, manifest

    def archive(self, config, builtin, manifest, prepare_mutation=None):
        raw_manifest = json.dumps(manifest, sort_keys=True).encode()
        identity = READER.identity(raw_manifest)
        prepare = {"bundle_leaves": {
            "bundle.json": identity,
            "config": READER.identity(config),
            "modules.builtin": READER.identity(builtin)},
            "icc_kernel_bundle": {"manifest": identity}}
        if prepare_mutation is not None:
            prepare_mutation(prepare)
        raw = io.BytesIO()
        with zipfile.ZipFile(raw, "w") as archive:
            for name, data in (("bundle.json", raw_manifest), ("config", config),
                               ("modules.builtin", builtin)):
                archive.writestr(READER.PREFIX + READER.CRYPTO_MEMBERS[name], data)
        raw.seek(0)
        return zipfile.ZipFile(raw), prepare

    def test_profile_isolation_and_explicit_execution_boundaries(self):
        config, builtin, manifest = self.fixture()
        archive, prepare = self.archive(config, builtin, manifest)
        with archive:
            crypto = READER.crypto_kernel_inventory(archive, prepare)
            native = READER.crypto_kernel_inventory(archive, prepare, profile="native-control")
        self.assertEqual(set(crypto["config_symbols"]), set(READER.CRYPTO_SYMBOLS))
        self.assertEqual(set(crypto["builtin_entries"]), set(READER.CRYPTO_MODULES))
        self.assertEqual(crypto["scope"], "fixed-qce-config-builtin-and-delivery-declarations")
        self.assertNotIn("native_probe_qualified", crypto)
        self.assertEqual(set(native["config_symbols"]), set(READER.NATIVE_CONTROL_SYMBOLS))
        self.assertEqual(set(native["builtin_entries"]), set(READER.NATIVE_CONTROL_MODULES))
        self.assertEqual(native["scope"],
                         "fixed-native-control-config-builtin-and-delivery-declarations")
        self.assertEqual(native["upstream_reference_files"], READER.NATIVE_CONTROL_SOURCE_FILES)
        self.assertIs(native["observation_complete"], True)
        self.assertEqual(len(native["members_read"]), 3)
        self.assertEqual(native["delivery_inventory"]["manifest_module_count"], 21)
        self.assertIs(native["delivery_inventory"]["manifest_exact_usb21_filenames"], True)
        for target in native["delivery_inventory"]["targets"].values():
            self.assertEqual(target["manifest_row_count"], 0)
            self.assertIs(target["manifest_public_file_present"], False)
            self.assertIs(target["archive_member_present"], False)
            self.assertIs(target["payload_independently_rehashed"], False)
        for name in ("module_payloads_rehashed", "kernel_crypto_execution_qualified",
                     "driver_binding_inferred", "selftest_result_inferred",
                     "native_probe_qualified", "native_control_execution_qualified",
                     "module_dependency_closure_measured", "firmware_execution_qualified"):
            self.assertIs(native[name], False)
        self.assertNotIn("do-not-copy-this-value", json.dumps(native))

    def test_profile_rejects_unknown_names_and_non_strings(self):
        config, builtin, manifest = self.fixture()
        archive, prepare = self.archive(config, builtin, manifest)
        with archive:
            for profile in ("", "native", "all", None, True, 1, ["native-control"]):
                with self.subTest(profile=profile), self.assertRaises(ValueError):
                    READER.crypto_kernel_inventory(archive, prepare, profile=profile)

    def test_literal_observations_preserve_absence_duplicates_and_limits(self):
        symbol = "CONFIG_QCOM_ICC_BWMON"
        lines = {
            b"": "absent_unknown", b"CONFIG_QCOM_ICC_BWMON=y\n": "explicit_y",
            b"CONFIG_QCOM_ICC_BWMON=m\n": "explicit_m",
            b"CONFIG_QCOM_ICC_BWMON=n\n": "explicit_n",
            b"# CONFIG_QCOM_ICC_BWMON is not set\n": "explicit_not_set",
            b"CONFIG_QCOM_ICC_BWMON=unexpected\n": "unrecognized_unknown",
            b"CONFIG_QCOM_ICC_BWMON=m\n# CONFIG_QCOM_ICC_BWMON is not set\n": "duplicate_unknown",
        }
        for data, expected in lines.items():
            with self.subTest(data=data):
                value = READER.crypto_config_facts(data, READER.NATIVE_CONTROL_SYMBOLS)[symbol]
                self.assertEqual(value["state"], expected)
                self.assertIs(value["identities_truncated"], False)
        value = READER.crypto_config_facts(
            b"CONFIG_QCOM_ICC_BWMON=m\n" * 17, READER.NATIVE_CONTROL_SYMBOLS)[symbol]
        self.assertEqual(value["state"], "duplicate_unknown")
        self.assertEqual(value["matching_line_count"], 17)
        self.assertEqual(len(value["line_identities"]), 4)
        self.assertIs(value["identities_truncated"], True)
        self.assertEqual([row["physical_line"] for row in value["line_identities"]], [1, 2, 3, 4])

    def test_builtin_observations_are_exact_and_do_not_prove_delivery(self):
        path = READER.NATIVE_CONTROL_MODULES["icc-bwmon.ko"].encode()
        data = path + b"\n" + b"kernel/drivers/gpu/drm/msm/msm.ko.bak\n"
        value = READER.crypto_builtin_facts(data, READER.NATIVE_CONTROL_MODULES)
        self.assertEqual(value["icc-bwmon.ko"]["state"], "listed")
        self.assertEqual(value["icc-bwmon.ko"]["matching_line_count"], 1)
        self.assertEqual(value["msm.ko"]["state"], "not_listed")
        self.assertEqual(value["venus-core.ko"]["state"], "not_listed")
        repeated = READER.crypto_builtin_facts((path + b"\n") * 9,
                                               READER.NATIVE_CONTROL_MODULES)["icc-bwmon.ko"]
        self.assertEqual(repeated["matching_line_count"], 9)
        self.assertEqual(len(repeated["line_identities"]), 4)
        self.assertIs(repeated["identities_truncated"], True)
        wrong_prefix = READER.crypto_builtin_facts(
            path.removeprefix(b"kernel/") + b"\n", READER.NATIVE_CONTROL_MODULES)
        self.assertEqual(wrong_prefix["icc-bwmon.ko"]["state"], "not_listed")

    def test_each_text_member_keeps_both_manifest_and_prepare_bindings(self):
        config, builtin, manifest = self.fixture()
        for name in ("config", "modules.builtin"):
            changed = copy.deepcopy(manifest)
            changed["public_files"][name]["sha256"] = "0" * 64
            archive, prepare = self.archive(config, builtin, changed)
            with self.subTest(name=name), archive, self.assertRaises(ValueError):
                READER.crypto_kernel_inventory(archive, prepare, profile="native-control")
        for field in ("bundle_leaves", "icc_kernel_bundle"):
            def corrupt(prepare):
                key = "bundle.json" if field == "bundle_leaves" else "manifest"
                prepare[field][key] = {"bytes": 1, "sha256": "0" * 64}
            archive, prepare = self.archive(config, builtin, manifest, corrupt)
            with self.subTest(field=field), archive, self.assertRaises(ValueError):
                READER.crypto_kernel_inventory(archive, prepare, profile="native-control")


if __name__ == "__main__":
    unittest.main(verbosity=2)
