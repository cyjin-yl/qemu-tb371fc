#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Bind public QEMU and explicitly selected native module artifacts to the full-DT consumer.

Read the prior component receipts with their pinned existing judge. Do not rerun
QTests, build QEMU, access a device or change a model. The workflow invokes the
unchanged Linux build/run entry points once.
"""
import argparse
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
import re
from pathlib import Path, PurePosixPath
import stat
import struct
import subprocess
import sys
from types import SimpleNamespace
import zipfile

# These are fixed source and artifact pins. Combined guest qualification
# belongs to a later runtime receipt, not to these prior source/build results.
# These pins identify one qualified QEMU source/artifact cohort. The combined
# full-DT guest still must pass its independent USB/UFS and strict CPU/L3 gates.
PINS_READY = True
PENDING_LINUX_PINS = ()
# The Linux identities bind the fixed opt-in trace-window consumer source.
# Source authentication remains separate from the admitted V2 N32 bundle and
# from any firmware/PAS/HFI or overall guest qualification.
QEMU_COMMIT = "39d9bd999c5f126e6cd4b30dad0ec7a556c32c69"
QEMU_TREE = "c3938c3b73080e52f644af818f2959f4a8b1da5a"
LINUX_COMMIT = "a06df4561f2f9bdbebc9721fc127d865973c8fc0"
LINUX_TREE = "8cd4770c9866e4fa8762b650678c12177b81ded5"
LINUX_FILES = {
    ".github/workflows/mm8013-ktz-consumer.yml": "5e0f44052ccec7372463d02dd15feb97b32ce17e994e4e0a18a324d9c88d920e",
    "mainline-port/arch/arm64/boot/dts/qcom/sm8250-lenovo-tb371fc-mm8013-ktz-pdc-llcc-adc5-28-tsens-cpufreq-qemu-6.12.dts": "1add2fa0c425cbaa729581bbd52056d8ef284623ed0390bba08ec79ec41f9ecb",
    "scripts/research/system-kernel/research7-rpmh-clock/README-mm8013-ktz-consumer.md": "86b05b26e5b8277b0e5eff60ba73ee96f099f6d96f2a76459d86abb6df09529b",
    "scripts/research/system-kernel/research7-rpmh-clock/README-mm8013-ktz-pdc-llcc-adc5-28-tsens-cpufreq-consumer.md": "32da6c1ff8e73ee00ea5f212efa9113daf3c8c2146bd232d6d1299f287020335",
    "scripts/research/system-kernel/research7-rpmh-clock/mm8013_ktz_consumer.py": "c1ca980af2276a4256383c452d690dc9d8398d596e646bf34d30c2cccf7e43f3",
    "scripts/research/system-kernel/research7-rpmh-clock/mm8013_ktz_consumer_init.c": "500ec9aa0d8e9170822eded74b21de82f8f689826e51e90b4eecf05df73ec90e",
    "scripts/research/system-kernel/research7-rpmh-clock/test_cpufreq_consumer.py": "79ec370dd85b426cb9ad982376cafba7aa54467e090a8ba86224b12eb0d2cbb6",
    "scripts/research/system-kernel/research7-rpmh-clock/test_usb_consumer.py": "43033fe5e79f55a522b0d472955da7a93d3bc4edd2037c86089b4a50d651ae0b",
    "scripts/research/system-kernel/research7-rpmh-clock/README-usb-consumer.md": "05d6fd8bd74fa27e5ae363ad9bb4021762e276582aa0da3eb62f61e366b5d9c5",
    "scripts/research/system-kernel/research7-rpmh-clock/test_tsens_consumer.py": "ed0c4ab4e2fb32afc646f1763f3dc4f082321ad129263e33a0da6466c8b1921c",
    "scripts/research/system-kernel/research7-rpmh-clock/qce_native_hash_probe.c": "65f0e844cfbb1b81b7c483b2c735415858065c86d0f0c333e1ee6d11b377caaf",
    "scripts/research/system-kernel/research7-rpmh-clock/qce_native_hash_probe.py": "b1234c11a68d90d3a2d1e57ddc96ec7d8a4205b871a8ed04d64b7c2e791f1fd8",
    "scripts/research/system-kernel/research7-rpmh-clock/test_qce_native_hash_probe.py": "43d8da7b8d79ac1c6546e53b4c993a2317661a9f10b21b6de0e0d7564a2d5882",
    "scripts/research/system-kernel/research7-rpmh-clock/test_native_qce_bwmon_consumer.py": "7bcdd195e4dc113534d9737bb54e4abf3a24d05d210a2147c7257db12dd11dc7",
    "scripts/research/system-kernel/research7-rpmh-clock/test_cpufreq_bwmon_bundle.py": "e0ea09fe5e5ab0bfb4b04f4824985b544c30ae75d70f287dea06b51cef6a3312",
    "scripts/research/system-kernel/research7-rpmh-clock/README-native-qce-bwmon-consumer.md": "7fcfefc46defb776c9221b4064a2e89a4dbaacd45812f6d5f6524b479b75f27e",
    "scripts/research/system-kernel/research7-rpmh-clock/test_cpufreq_qce_hash_bundle.py": "128c9d5b53d8dcdea9df0910248a8952c1519683bad11fe83d49ff42bc4e5013",
    "scripts/research/system-kernel/research7-rpmh-clock/README-native-mdss-consumer.md": "8f1dcb0b03f534b84e60ae906d1dfd25a8ca47efa0fb41ca623a093011feaefc",
    "scripts/research/system-kernel/research7-rpmh-clock/test_cpufreq_msm_bundle.py": "dc6691ddacbb2b0dacad9388439f3b8bb7c3bed0bf9781d75a1193353e5ec100",
    "scripts/research/system-kernel/research7-rpmh-clock/README-cpufreq-msm-bundle.md": "e9396b1428a787cdf64eb6fa535df74ffc59dfa7512cd3f24c43eb806be5d202",
    "scripts/research/system-kernel/research7-rpmh-clock/test_native_mdss_consumer.py": "52f46f30f3905a2fc3ac46563f4699bef025b1de8fe0da43a4ab88e1b53da1d8",
    "scripts/research/system-kernel/research7-rpmh-clock/test_native_qfprom_word_reference.py": "77de5ed11ce93a1bcef7cee71441b9b6da5a6435d23bfdf5e012ba4951df6e91",
    "scripts/research/system-kernel/research7-rpmh-clock/README-native-qfprom-word-reference.md": "46facae5b7162a7507b1d4e6b50fa491bc443e95cc2da8a17fba733819ea0472",
    "scripts/research/system-kernel/research7-rpmh-clock/l3_icc_memory_transport.py": "9c24cec59aae8e0c9e02550ef59ae50f937f3602e390c924e3e217b01f83a702",
    "scripts/research/system-kernel/research7-rpmh-clock/test_l3_icc_memory_snapshot_inputs.py": "bf09df04eb6b302a59f7152d7801ec1873afb69389d861b5a947477ffa6971a2",
    "scripts/research/system-kernel/research7-rpmh-clock/README-l3-icc-memory-snapshot-inputs.md": "a8753721f5eaf7fc341271d9b6e7135e6bb43aff4e40b2f60af938c961781e5b",
    "scripts/research/system-kernel/research7-rpmh-clock/test_l3_icc_memory_transport.py": "04e676b4b848e162c049f1a91a0539015fe4a19cf730f0d915c51e3eb00a949a",
    "scripts/research/system-kernel/research7-rpmh-clock/test_l3_icc_provider_census.py": "01956cb5b64e20b90817229c2b770d7a275e12543247e3c76b3b7a49327d7d47",
    "scripts/research/system-kernel/research7-rpmh-clock/l3_icc_provider_census.py": "07d5b1dffd667a11322a839c7cd993dc8926f1cfd9f02d002a56276d82274aa7",
    "scripts/research/system-kernel/research7-rpmh-clock/test_l3_icc_provider_census_decode.py": "be1305d89f176e01c583f97d9d3aa72a914fc0c8cf8d703912c64cc1ee1555bb",
    "scripts/research/system-kernel/research7-rpmh-clock/test_native_videocc_consumer.py": "a3fbcae388e25351710cbd2de46c7ecc1c1d641d7c868e6635ddfd4abea31133",
    "scripts/research/system-kernel/research7-rpmh-clock/test_l3_icc_memory_snapshot_extract.py": "66058abe4ba02f26f10598f7fbfcd114ae1cbb6e3d3fd0ada5b8186216bcb263",
    "scripts/research/system-kernel/research7-rpmh-clock/README-l3-icc-memory-snapshot-extract.md": "5be031a1c928c1b3c43f2832956ef6fc693037610b873dd6a5734ef2b4847d41",
    "scripts/research/system-kernel/research7-rpmh-clock/test_native_venus_runtime.py": "784150fdf915eb971b16ee7bfb77eefeedc857a8ae7cc50aa63bcc941b2fa6fb",
    "scripts/research/system-kernel/research7-rpmh-clock/README-native-venus-runtime.md": "d6b678f7480b5145937c77834ed36ce6a98484f6f25c36a9111cc0a9e4e0cb14",
    "scripts/research/system-kernel/research7-rpmh-clock/test_native_venus_consumer.py": "d58cb57f2e716f32c1288af5d48bc943c55c7e2d87c39cd6db3c72d7d23927a8",
    "scripts/research/system-kernel/research7-rpmh-clock/test_cpufreq_venus_core_bundle.py": "9cf94f5e25be4b9caddb5f2561956dd251062d7e68b6560bb70e0d1c9c02205e",
    "scripts/research/system-kernel/research7-rpmh-clock/test_native_venus_compile_headers.py": "676fecd30b08788b04b31a93d3eb6bd5185395cf432bf3c3828ac1eaa153b957",
    "scripts/research/system-kernel/research7-rpmh-clock/README-native-venus-consumer.md": "a7fe7f39b2548c2a7765f341931b1ebd68fac852dbef4064a083bd14ef3965f4",
    "scripts/research/system-kernel/research7-rpmh-clock/README-native-venus-compile-headers.md": "101a0ee815481a9d820827ab24a8eff96c865f8f6a899500e888aeeff5150c22",
    "scripts/research/system-kernel/research7-rpmh-clock/README-cpufreq-venus-core-bundle.md": "22ce1c1314249757455ef933c81f399a509c72eed9e444ea73fd5818ee86dea0",
    "scripts/research/system-kernel/research7-rpmh-clock/test_mm8013_ktz_consumer.py": "f1bc81306023a255e53b7cc9ed5ab24797b0f7069aa48a573c4c9491490e9664",
    "scripts/research/system-kernel/research7-rpmh-clock/test_l3_icc_diagnostic_inputs.py": "1c6e9214acab9fef6a2af6d19baaf8276629b822822fa8eed1fd9b8068bc46ba"
}
# The extra source inventory is read only when firmware inputs are selected.
# Metadata hashes are the fixed public declarations in the frozen helper.
LINUX_FIRMWARE_FILES = {
    "scripts/research/system-kernel/research7-rpmh-clock/native_venus_firmware_inputs.py": "9c72c460672fc862415a8d17a7b8f8aec21cdeef466c8e66dd6868246178409c",
    "scripts/research/system-kernel/research7-rpmh-clock/native_venus_firmware_build.py": "b8ae4927c8a0bb453698ee122be5d8b047d94f7521e8e49a07852894a9cf129e",
    "scripts/research/system-kernel/research7-rpmh-clock/test_native_venus_firmware_inputs.py": "b43ccba82663eb87c831a343f93060d79f54103e0562242e85d58238574a7f56",
    "scripts/research/system-kernel/research7-rpmh-clock/test_native_venus_firmware_build.py": "a3630633d2c1ea1dfac7d66a1b50550175ce81b1ad904e88124072ed9c481b64",
    "scripts/research/system-kernel/research7-rpmh-clock/test_native_venus_firmware_runtime.py": "0a4f97a7c68bcafe8f0c4f03b4fac1671b052d40d9ef555f9e8b77768cf8401f",
    "scripts/research/system-kernel/research7-rpmh-clock/README-native-venus-firmware-inputs.md": "9f004ac6714abf479d5d4d357030724f960bad785ecfac8d8766f97f7d166da5",
    "scripts/research/system-kernel/research7-rpmh-clock/README-native-venus-firmware-build.md": "24ddc30d0b0d0a519974a71847a7a038d36c79a2f1896fc5bcc793951e5c9b15",
    "scripts/research/system-kernel/research7-rpmh-clock/README-native-venus-firmware-runtime.md": "09ffcfbdc9925ec74e5c2e763b0322f575e1f5d8d597999433860d8ece7890f3",
    "docs/research/2026-11-23/evidence/stock-firmware-bundle.json": "94661a62898cd1cc7ef75bf90d713371b0bc5bb7372215c13dc7d5d34ce27c2b",
    "docs/research/2026-11-23/evidence/stock-firmware-staging.json": "844149c7127d24be684da5e8789755badb210fbef142e1bb5ba001894f1bdb14",
    "mainline-port/arch/arm64/boot/dts/qcom/sm8250-lenovo-tb371fc-round15-wireless-rproc-thermal-6.12.dts": "0fb3e767e6a2abd078d4cbc671c0a32a41f6e145d139c297ecbc0ad9962ee7dc"
}
# Read this additional fixed inventory only for the explicit trace selector.
LINUX_TRACE_WINDOW_FILES = {
    "scripts/research/system-kernel/research7-rpmh-clock/l3_icc_trace_window.py": "4f4e4cc2981ec25ec074ae733a3af68e1dc866371050d47ab4fc3b938cd5c1cf",
    "scripts/research/system-kernel/research7-rpmh-clock/test_l3_icc_trace_window.py": "c78f6be7be0a7f704d0aeca2aac4fee6f89e033b974d2ea4cd38bff076e20e91",
    "scripts/research/system-kernel/research7-rpmh-clock/README-l3-icc-trace-window.md": "66c92dfb7e4085947dc76eebf6cbc824bdd14f0a131e084c4898cf33672baf08",
}
RUN_ID = 48926229045
ARTIFACT_ID = 16598391879
ZIP_ID = {"bytes": 183646800, "sha256": "400230ff25745b469c0119e528f98b4d5232bfa7d3ca17200b733f6a1da8dea3"}
ELF_ID = {"bytes": 70195368, "sha256": "ae90d9ac517f49c168f10d2f6e964f46aa76516366dbd72f73e6b85d791c2182"}
BUNDLE_RUN_ID = 49031390643
BUNDLE_ARTIFACT_ID = 16642506883
BUNDLE_HEAD_COMMIT = "6e56f9e87acccaa7f07099057d2e5e917fbcfb28"
BUNDLE_PRODUCER_COMMIT = "e97922bcabc7478edc4e31586da43faf3c7a7152"
BUNDLE_PRODUCER_TREE = "c4b7668ff2a3268092c9337701887d3090885b1e"
BUNDLE_ZIP_ID = {"bytes": 15958653, "sha256": "569b964cf520e5dcaab6fae12852bf6a26712616341cc5eb6d9ef0b612c7b2ea"}
MDSS_BUNDLE_MANIFEST_ID = {"bytes": 84348,
                           "sha256": "624fe39f96f87e7de0cef806882d183a44bf4cd9ea73d221d44ae65cbab6db6f"}
L3_DIAGNOSTIC_MSM_PLAN_SHA256 = "16072cb2c15701e5507dd4bfb6ee8ccf00b4ded9c829c98e96a0a6e0e999b64a"

# The memory input cohort is independently pinned by the completed #122/#124
# producer/input-reader results. Its transport is a separate explicit consumer
# choice and does not alter a QEMU argument or an existing runtime verdict.
L3_MEMORY_BUNDLE_MANIFEST_ID = {
    "bytes": 86725, "sha256": "cc9d457278687595a57bffc6b8f77ae40befa7ef4441395b09516b8025165fed",
}
L3_MEMORY_MSM_PLAN_SHA256 = "8d47948ddba086f973b8807213a0e9274023f50ef144b06cdc65f69fa6eda5df"
L3_MEMORY_MSM_PLAN_COUNT = 9
L3_MEMORY_MSM_LOAD_ORDER = (
    "drm_panel_orientation_quirks", "drm", "drm_kms_helper", "drm_display_helper",
    "drm_dp_aux_bus", "drm_exec", "gpu_sched", "mdt_loader", "msm",
)
L3_MEMORY_PUBLIC_PINS = {
    "Image": {"bytes": 38373384, "sha256": "163809e452286e04d4a920894f652aa95860536fc99df7471ef652ab36623257"},
    "config": {"bytes": 297210, "sha256": "f183bc48637d4263b74f0fe05abd6ba757f4f120b02e4d5552442f03f1a23bc3"},
    "modules/qcrypto.ko": {"bytes": 24729, "sha256": "ed0e181ca63f42bdb4455a32f87fadbbbab666a36fc20532ab8ccb441e4ab4df"},
    "modules/icc-bwmon.ko": {"bytes": 21217, "sha256": "4e53e3359c11b5d7a0376edefe2a25a5fafdb2ac644dddcf99ab874c80075930"},
    "modules/msm.ko": {"bytes": 1560953, "sha256": "2ed4d4367a82a1e6dc6f11728bb12c37cf8075dea42f11f76478fabcd31fae48"},
}
L3_MEMORY_SOURCE_INVENTORY_SHA256 = "7bb1f74db5b6487f8001aa76a63066439ea6eb7dbaa1cabd6e33aa03f76263ec"
L3_MEMORY_INPUT_FALSE_FIELDS = (
    "consumer_producer_source_bytes_read", "consumer_debugfs_source_bytes_read",
    "consumer_private_baseline_read", "consumer_preflight_receipt_read",
    "consumer_operation_receipts_reverified", "consumer_kernel_source_reverified",
    "runtime_cmdline_checked", "debugfs_mount_checked", "snapshot_capture_observed",
    "consumer_extraction_qualified", "native_l3_diagnostic_observed",
    "live_seq0_window_associated", "synchronous_console_cause_proven",
    "physical_or_guest_qualification",
)
L3_MEMORY_EXTRACT_SOURCES = {
    "mm8013_ktz_consumer_init.c": {
        "bytes": 191091, "sha256": "500ec9aa0d8e9170822eded74b21de82f8f689826e51e90b4eecf05df73ec90e"},
    "l3_icc_memory_transport.py": {
        "bytes": 10873, "sha256": "9c24cec59aae8e0c9e02550ef59ae50f937f3602e390c924e3e217b01f83a702"},
}
L3_MEMORY_EXTRACT_FIELDS = (
    "l3_icc_memory_snapshot_extract_configuration", "l3_icc_memory_snapshot_extract_init",
    "l3_icc_memory_snapshot_extract_capture", "l3_icc_memory_snapshot_extract_result",
)
L3_MEMORY_SNAPSHOT_NAME = "l3-icc-memory-snapshot.bin"
L3_MEMORY_TRANSPORT_FALSE_FIELDS = (
    "qualified", "snapshot_timestamp_available", "live_seq0_associated",
    "source_or_binary_identity_authenticated", "icc_causality_proven",
    "complete_capture_proven", "runtime_qualified", "physical_qualified",
    "raw_snapshot_or_serial_in_report",
)
L3_MEMORY_RESULT_FALSE_FIELDS = (
    "qualified", "runtime_qualified", "physical_qualified", "live_seq0_associated",
    "complete_capture_proven", "icc_causality_proven", "synchronous_console_cause_proven",
)
# These are the input reader's 31 false scope declarations, preserved as input
# provenance. They are not promoted by a separate post-complete byte transport.
L3_MEMORY_INPUT_SCOPE_FALSE_FIELDS = (
    "kernel_floor_observer_executed", "consumer_preflight_receipt_read",
    "consumer_source_operations_replayed", "consumer_debugfs_source_bytes_read",
    "consumer_private_baseline_read", "runtime_cmdline_checked", "debugfs_mount_checked",
    "snapshot_capture_observed", "consumer_extraction_qualified",
    "live_seq0_window_associated", "synchronous_console_cause_proven",
    "installed_msm_diagnostic_read", "modules_loaded", "native_pm_qualified",
    "native_display_qualified", "native_gpu_qualified", "kernel_built", "modules_built",
    "guest_started", "native_probe_qualified", "native_requests_executed",
    "native_binding_qualified", "native_mmio_observed", "native_traffic_accounted",
    "native_irq_observed", "native_icc_request_observed", "self_tests_executed",
    "physical_or_guest_qualification", "consumer_cryptographic_reverification",
    "consumer_dependency_graph_reverification", "raw_payload_or_metadata_published",
)

BUNDLE_EVENT = "pull_request"
BUNDLE_SOURCE_COMMIT = "920e1db2525283d98831803c4be2ee217c396aa6"
BUNDLE_RELEASE = "6.12.114-tb371fc-icc1"
BRANCH_REF = "refs/heads/codex/l3-trace-buffer-runtime-20261213-847964cc"
PROFILE = "mm8013-ktz-pdc-llcc-adc5-28-tsens-cpufreq-reference-v1"
CONFIGURATION = {"provenance": "synthetic", "version_word": 0x20030000,
                 "temperature_millicelsius": 25000, "boot_enable_mask": 0xffff}
LINUX_PREFIX = "scripts/research/system-kernel/research7-rpmh-clock/"
QEMU_FILES = {
    "hw/misc/qcom-pm8150-usb.c": "9ef1f5ea73460e5bdcfda82a9e71f26c64cee919987e75d71ad95770643ba486",
    "tb371fc/tests/test_usb_reference.py": "27b219ef3752ce15a46f69a5dac4b704604c7a356958062e846e042545f40ee2",
    "hw/arm/lenovo-tb371fc.c": "791f3028fd75894d7f959d5f3f7111aebef5211729b144517f467d2394072495",
    "hw/misc/qcom-tsens24xx.c": "024206f26d5e49c17742e67086081d66b3054a71b3fea46d6655d9a9520b58f6",
    "hw/misc/qcom-cpufreq-hw.c": "c428fd2085e128915290610d8ce48423066f9e40bf6f364909e029c07d7471ea",
    "hw/misc/qcom-devfreq-fw.c": "ce529e9ce637958039c7072512628b1ccd757a5b7aaf80ac59a04edb398d21fe",
    "tb371fc/scripts/model_only.py": "3ebd6f1205add14ea031eb678fbe696249ed52f8606e3cf2801d6e67b435621d",
    "tb371fc/scripts/ci_device_tests.py": "09c4f1bb8863453d603326c3c354970b5bc9a634c9e7139bd095c4eb35229cf9",
    "tb371fc/tests/test_tsens24xx.py": "5f008ed381c7cf308e5c3fb3c27ef53514037eec4f14e21e05ba6329ad9ef895",
    "tb371fc/tests/test_cpufreq_hw.py": "b64c4de9953902e59948f4770587480abb4065ef9fec09c0049244b579dd3538",
    "tb371fc/tests/test_devfreq_qcom_fw.py": "8c4e49817f58cb2dca002d446486e75fee45c65ee2142963ed9112fbe24669cf",
    "hw/misc/qcom-sm8250-qce-bam-sha256.c": "ad9837a7aa0aa5c41625e6307c66f8d8fb2f8b3b64e9992cbb75861bf9b6ae59",
    "include/hw/misc/qcom-sm8250-qce-bam-sha256.h": "b8d510df4fdf15236f3a29d45646a09de1a7e9a6584ed2c507db8f873b9dcdef",
    "hw/misc/qcom-sm8250-bwmon.c": "80cf6dd6fc97069f0ecd30dfae54f59e549322c3cd1f169369d07ebb078b095f",
    "hw/arm/arm-smmuv2.c": "3418c839a4b9ccee6ac0fdcbcbb6ed735e3f01599037d5d98342550209405d1c",
    "include/hw/arm/arm-smmuv2.h": "b605923f56cc883ea34d6ce92b4d82481e53f2b6cbec43edaa31923ea3ec5782",
    "tb371fc/tests/test_bwmon_control_plane.py": "fc8f161d59557d3d9d87e6a7655c9a9f7cfaaf64a3ae00e7c8e5039a1af53d6f",
    "tb371fc/tests/test_bwmon_reference.py": "a38d11e8904681e6253cb5ac1f5b5f5eff8fd1a6e784a579ce7cf5bb0bd45310",
    "tb371fc/tests/test_geni_uart.py": "4ab5857e40f3d320656677812abb86d2683c310764d35baa7a32b4aa53572fbd",
    "tb371fc/tests/test_geni_migration.py": "31ce2edf92785ef948eb5e297fa7274aa577265594b4327b181ff10a29a5c9a8",
    "tb371fc/tests/test_gpucc_sm8250.py": "3fde64d74406729714b4d5c86d21f745a918baf12475858217971c6bcce23967",
    "tb371fc/tests/test_qce_bam_native_hash_reference.py": "aea1a414736e8c06089ae436e8fde1210588db0b844c59c3b80ffefb9084d17d",
    "tb371fc/tests/test_qce_bam_sha256_reference.py": "ccb5aa28f817a5b9686c64741893613717c18b20ce3f96c9805480cd64354e41",
    "tb371fc/tests/test_qce_bam_hmac_sha256_reference.py": "67ca63f211efa1921b58c76fe5e4d9787b69aacc6ade78e791307bd698299092",
    "tb371fc/tests/qce_bam_test_transport.py": "a53f97b52fde52558943fd61f61ffff36c78fafa54815dfc7eb91b44a3555f3c",
    "hw/misc/qcom-mdss-gdsc.c": "4bd839251e7a5368e07c32e81a03cb3f6a6d807d8e3035409a610426d38af671",
    "hw/misc/qcom-sm8250-dispcc.c": "9c8939d5683b61f5a6d04bcfeceb826065c8aa7a40c37e20bbf22b84f9fa20f8",
    "tb371fc/tests/test_mdss_ubwc.py": "f3fae924bc80cf5ac95097ea72a464d5f82fe222fa2e547b99bfaa076509cb8a",
    "hw/misc/qcom-sm8250-mdss-rsc.c": "4142e605a3a4b96a34a7b1d092ca813c3b11b3c4e10c59cfe55be1603bb080fa",
    "hw/misc/qcom-sm8250-mdss-ubwc.c": "c3acd9b5fc42acb9f46caac07f7f0b644dbed639b42ca056e60980768c007736",
    "tb371fc/tests/test_dispcc_mdss_mainline.py": "cad3e74ceb8f7bf2ff254d871cefe33a52c91c061fc016b8d0caecbbd8915e1b",
    "hw/display/qcom-sm8250-dp-host.c": "15c3d09602e1221dcd5a08c4da39055d720f1f6be92d63df21153d4db3b1ed30",
    "hw/display/qcom-sm8250-dp-host-core.c": "0867d4e6caca844a3770bd5fd81c2cc5ffeaaa9aa38d44733fe07c9b648f9777",
    "include/hw/display/qcom-sm8250-dp-host.h": "7965ea6e2f0f88647f5dca77568e31ea87142363ccd90054279c89d25bd45eb3",
    "include/hw/display/qcom-sm8250-dp-host-core.h": "a5a1ec75113ee32b46b82587e6b3e557ea701c6840bb5c3e5f3fd956b9d08985",
    "hw/misc/qcom-sm8250-videocc.c": "ea0067ecdd08add396c9a8c82fff3d0ef26514d41be8175eac020258f01b7fd6",
    "include/hw/misc/qcom-sm8250-videocc.h": "ab4e3f17321397d76389073a6251be8b57f34a8da9302e0191728b44028022ab",
    "hw/misc/qcom-sm8250-videocc-data.inc": "7e98e8885f0cca0781063890c7e0011dac370f60c4ebb8e885f31fa1fd84cbc8",
    "hw/misc/qcom-video-gdsc.c": "409ca13bb78a52265e0248732f9625d7ac48f160afffa0aed0d10892fa51146a",
    "include/hw/misc/qcom-video-gdsc.h": "257659302af6054dfcc190e5b6badead24a46050b1a66651d325d93b519ba6eb"
}
COMPONENTS = (
    ("tsens24xx-reference", 74, 42, "tb371fc/tests/test_tsens24xx.py"),
    ("cpufreq-hw-reference", 75, 46, "tb371fc/tests/test_cpufreq_hw.py"),
    ("devfreq-qcom-fw-reference", 76, 20, "tb371fc/tests/test_devfreq_qcom_fw.py"),
)
USB_COMPONENT_NAMES = (
    "complete_reference_apid_and_revid",
    "strict_unknown_spans_do_not_mutate",
    "rtc_counter_enable_pause_and_programming",
    "rtc_rollover_alarm_irq_and_clear",
    "rtc_level_irq_requires_source_clear",
    "adc_six_explicit_samples_and_exact_eoc",
    "adc_snapshot_missing_sample_and_disable",
    "adc_sids_and_calibration_control_are_independent",
    "smb5_configuration_status_and_external_pins",
    "typec_vbus_detect_follows_external_pin_independently_of_cc",
    "smb5_no_automatic_bc12_or_aicl_success",
    "smb5_watchdog_runs_on_virtual_time_and_cancels_without_vbus",
    "pd_all_driver_irq_bits_are_configurable",
    "pd_tx_timeout_and_explicit_goodcrc",
    "pd_rx_ownership_filter_and_tx_collision",
    "pd_signal_hard_reset_and_disable_cancel",
    "pbs_pulse_skip_is_an_explicit_digital_input",
    "pmic_reset_cancels_requests_and_preserves_external_pins",
    "bc12_result_requires_the_selected_fixture_and_vbus",
    "packet_inputs_require_explicit_test_profiles",
    "dual_controller_capabilities_and_sparse_windows",
    "controller_power_and_core_reset_gate_dma",
    "primary_phy_requires_recipe_and_real_clock",
    "secondary_phy_independent_and_reset_cancels_pending",
    "secondary_tx_tuning_is_stored_and_does_not_signal_lock",
    "primary_tx_lanes_store_tuning_without_fabricating_lock",
    "ss_link_debug_requires_phy_clock_and_explicit_peer",
    "dwc3_reset_generic_and_endpoint_commands_are_finite",
    "dwc3_real_out_and_in_buffers_and_event_dma",
    "dwc3_ring_wrap_mask_and_ack_bounds",
    "dwc3_stall_chain_and_link_trb_ownership",
    "dwc3_dma_fault_preserves_owned_trb_and_unrelated_ram",
    "dual_ports_use_distinct_real_smmu_streams",
    "qscratch_power_event_mask_and_w1c",
    "xhci_host_uses_existing_command_and_event_dma_engine",
    "pending_pmic_phy_endpoint_and_ram_roundtrip",
    "typec_vbus_derived_v1_state_roundtrip",
    "pd_command_without_tx_mode_is_rejected",
    "pd_disabled_while_pending_is_rejected",
    "pd_zero_length_pending_is_rejected",
    "phy_wide_byte_migration_is_rejected",
    "phy_wrong_recipe_migration_is_rejected",
    "secondary_tuning_reserved_bit_214_is_rejected",
    "secondary_tuning_reserved_bit_308_is_rejected",
    "secondary_tuning_reserved_bit_20c_is_rejected",
    "adc_fixture_identity_mismatch_is_rejected",
    "usb_enabled_to_disabled_is_rejected",
    "usb_disabled_to_enabled_is_rejected",
)
MODULES = (
    "aux-bridge.ko", "ctn730-wlc.ko", "drm.ko", "drm_display_helper.ko",
    "drm_kms_helper.ko", "drm_panel_orientation_quirks.ko", "gt9772.ko", "hi1339.ko",
    "nt36523_ts.ko", "panel-novatek-nt36523.ko", "ps5169.ko", "s5k4h7.ko",
    "snd-soc-tfa98xx.ko", "tb371fc-ktz8866.ko", "v4l2-cci.ko",
    "aux-hpd-bridge.ko", "phy-qcom-qmp-combo.ko", "phy-qcom-snps-femto-v2.ko",
    "qcom_pmic_tcpm.ko", "qcom_usb_vbus-regulator.ko", "tcpm.ko",
)
PUBLIC_LEAVES = {"Image", "config", "signing-certificate.der", "Module.symvers",
                 "modules.builtin", "modules.order"} | {"modules/" + name for name in MODULES}
BUNDLE_LEAVES = PUBLIC_LEAVES | {"bundle.json"}
CPU_KHZ = ((403200, 518400, 614400, 691200),
           (710400, 825600, 940800, 1056000),
           (844800, 960000, 1075200, 1190400))
CPU_SEQUENCE = ((0, 3), (0, 0), (1, 3), (1, 0), (2, 3), (2, 0))
CPU_L3_INDICES = (1, 1, 2, 1, 2, 1)
USB_CONFIGURATION = {"schema": "tb371fc-usb-reference-v1", "module_profile": "usb21-v1",
                     "module_cohort_count": 21, "provenance": "synthetic",
                     "scope": "module-load/provider-and-class-metadata/no-peer-observation",
                     "external_peer_injected": False}
UFS_CONFIGURATION = {"schema": "tb371fc-ufs-reference-v1", "provenance": "synthetic",
                     "lun": 0, "disk_bytes": 64 * 1024 * 1024, "sector_bytes": 4096,
                     "io_offset": 4 * 1024 * 1024, "io_bytes": 32768}
UFS_CONFIG_KEYS = ("CONFIG_SCSI", "CONFIG_BLK_DEV_SD", "CONFIG_SCSI_UFSHCD",
                   "CONFIG_SCSI_UFSHCD_PLATFORM", "CONFIG_SCSI_UFS_QCOM",
                   "CONFIG_PHY_QCOM_QMP", "CONFIG_PHY_QCOM_QMP_UFS", "CONFIG_ARM_SMMU",
                   "CONFIG_IOMMU_DEFAULT_DMA_STRICT")
USB_MODEL_INPUT_NAME = "usb-ps5169-handoff.bin"
USB_MODEL_INPUT_ID = {"bytes": 256,
                      "sha256": "076161a2387e62d3e9379734d0230d0ab0f77a9b7378d986a93b72e060cf593c"}
USB_MODEL_INPUT_GUARD_SHA = "3ebd6f1205add14ea031eb678fbe696249ed52f8606e3cf2801d6e67b435621d"
USB_MODEL_INPUT_CONFIGURATION = {
    "schema": "tb371fc-usb-synthetic-model-inputs-v1", "filename": USB_MODEL_INPUT_NAME,
    "synthetic_input": True, "physical_hardware_tested": False,
    "ps5169_reset_image_measured": False, "ps5169_revision": 0xbeef,
    "ps5169_stock_seq": True, "ps5169_firmware_powered": True, "dio4480_firmware_powered": True,
    "public_fixture_repository": "cyjin-yl/qemu-tb371fc",
    "public_fixture_commit": "9f7b874c41400fd62f772a722462908f7b0d4755",
    "public_fixture_path": "tb371fc/tests/test_ps5169_reference.py",
    "public_fixture_sha256": "e48ce44426b8a63981a170f2d6c9ce32dd59f03cc30be123505a34583c8ff315",
}
USB_MODEL_INPUT_PATHS = ("inputs/" + USB_MODEL_INPUT_NAME,
                         "guest/usb-model-input/" + USB_MODEL_INPUT_NAME)

# Native23 is an explicit same-cohort mode. The old USB21 constants above remain
# the default for the unchanged UFS/USB owned-file host fixtures.
NATIVE_MODULE_PROFILE = "usb-qce-hash-bwmon23-v1"
NATIVE_MODULES = (*MODULES, "qcrypto.ko", "icc-bwmon.ko")
NATIVE_PUBLIC_LEAVES = PUBLIC_LEAVES | {"modules/qcrypto.ko", "modules/icc-bwmon.ko"}
NATIVE_BUNDLE_LEAVES = NATIVE_PUBLIC_LEAVES | {"bundle.json"}
NATIVE_SID = 0x592  # Explicit software-model routing input, not a measured route.
NATIVE_PROBE = "qce-native-hash-probe"
NATIVE_SOURCES = ("mm8013_ktz_consumer.py", "mm8013_ktz_consumer_init.c",
                  "qce_native_hash_probe.c", "qce_native_hash_probe.py")
NATIVE_USB_CONFIGURATION = {**USB_CONFIGURATION, "module_profile": NATIVE_MODULE_PROFILE,
                            "module_cohort_count": 23}
NATIVE_CONFIGURATION = {
    "schema": "tb371fc-native-qce-bwmon-v1", "module_profile": NATIVE_MODULE_PROFILE,
    "module_count": 23, "probe": NATIVE_PROBE, "qce_smmu_sid": NATIVE_SID,
    "sid_provenance": "explicit software model input, not a measured physical route",
    "outer_qemu_timeout_seconds": 600, "software_fallback": False,
    "traffic_injection": False, "force_sync": False, "physical_hardware_tested": False,
}
NATIVE_FALSE_FIELDS = ("physical_hardware_tested", "full_dt_qualified",
                       "dma_trace_observed", "irq_delivery_observed", "traffic_accounted",
                       "governor_loop_qualified", "consumer_cryptographic_reverification")


# MSM28 is opt-in. The original USB21/native23 constants and default selectors
# remain intact for their independently owned host fixtures and receipts.
MDSS_MODULE_PROFILE = "usb-qce-hash-bwmon-msm28-v1"
MDSS_EXTRA_MODULES = ("msm.ko", "mdt_loader.ko", "drm_exec.ko", "gpu-sched.ko",
                      "drm_dp_aux_bus.ko")
MDSS_MODULES = (*NATIVE_MODULES, *MDSS_EXTRA_MODULES)
MDSS_PUBLIC_LEAVES = NATIVE_PUBLIC_LEAVES | {"modules/" + name for name in MDSS_EXTRA_MODULES}
MDSS_BUNDLE_LEAVES = MDSS_PUBLIC_LEAVES | {"bundle.json"}
MDSS_USB_CONFIGURATION = {**USB_CONFIGURATION, "module_profile": MDSS_MODULE_PROFILE,
                          "module_cohort_count": 28}
MDSS_NATIVE_CONFIGURATION = {**NATIVE_CONFIGURATION, "module_profile": MDSS_MODULE_PROFILE,
                             "module_count": 28}
MDSS_GLOBALS = (
    "qcom-sm8250-dispcc.enabled-reference=on",
    "qcom-sm8250-dispcc.lucid-status-reference=on",
    "qcom-mdss-gdsc.enabled-reference=on",
    "qcom-sm8250-mdss-ubwc.enabled-reference=on",
    "qcom-sm8250-mdss-rsc.enabled-reference=on",
    "qcom-sm8250-mdss-rsc.boot-handoff-awake=on",
    "qcom-sm8250-dp-host.enabled-reference=on",
)
MDSS_CONFIGURATION = {
    "schema": "tb371fc-native-mdss-v1", "module_profile": MDSS_MODULE_PROFILE,
    "module_count": 28, "software_globals": list(MDSS_GLOBALS),
    "authored_boot_handoff_awake": True, "physical_handoff_measured": False,
    "scope": "MSM module loads, parent bindings and standard runtime-PM observations",
    "outer_qemu_timeout_seconds": 600, "force_sync": False,
    "mmcx_hardware_state_observed": False, "ubwc_configuration_observed": False,
    "icc_convergence_observed": False, "native_display_qualified": False,
    "native_gpu_qualified": False, "physical_hardware_tested": False,
}
MDSS_MODEL_SOURCES = ("hw/misc/qcom-sm8250-dispcc.c", "hw/misc/qcom-mdss-gdsc.c",
                      "hw/misc/qcom-sm8250-mdss-ubwc.c", "hw/misc/qcom-sm8250-mdss-rsc.c",
                      "hw/display/qcom-sm8250-dp-host.c", "hw/display/qcom-sm8250-dp-host-core.c",
                      "include/hw/display/qcom-sm8250-dp-host.h",
                      "include/hw/display/qcom-sm8250-dp-host-core.h")
MDSS_FALSE_FIELDS = (
    "mmcx_hardware_state_observed", "ubwc_configuration_observed",
    "icc_convergence_observed", "irq_delivery_observed", "native_display_qualified",
    "native_gpu_qualified", "physical_handoff_measured", "physical_hardware_tested",
    "full_dt_qualified", "consumer_cryptographic_reverification",
)


# A separate, explicit software-reference input. Only the high three bits
# follow the recorded decoded named cell; the remaining 29 bits are synthetic.
# The historical policy remains a draft, not a measurement of this whole word
# or an old-binary migration qualification of the current QEMU executable.
NATIVE_QFPROM_WORD = "0x40000000"
NATIVE_QFPROM_WORD_SOURCE_IDS = {
    "hw/misc/qcom-sm8250-qfprom-gpu.c": {
        "bytes": 14206, "sha256": "b8f73818274494fb5cd095494cbcc62ec69019fdfb5480f8d5565b7415985bfc"},
    "include/hw/misc/qcom-sm8250-qfprom-gpu.h": {
        "bytes": 667, "sha256": "e504ecec5d8bfec64baa2985e68a7e65947f6547795a6e22376b053906767620"},
    "tb371fc/docs/qfprom-gpu-physical-observation-20261129.json": {
        "bytes": 2049, "sha256": "fd6a36c4777cfd04da04ac01c279134854b20a2ddc9d5921690a3dad2054648a"},
    "tb371fc/docs/qfprom-gpu-mainline-word-reference-policy.json": {
        "bytes": 2989, "sha256": "7aede0d7ee51979955c975313d8ab6c677b9a81cd727b4e0a006ecd06cd97367"},
}
NATIVE_QFPROM_WORD_FIELDS = (
    "native_qfprom_word_reference", "native_qfprom_word_reference_sources",
    "native_qfprom_word_reference_retention",
)
NATIVE_QFPROM_WORD_FALSE_FIELDS = (
    "physical_word_observed", "calibration_observed", "native_gpu_qualified",
    "physical_hardware_tested", "word_mode_migration_or_snapshots_supported",
    "actual_pre_word_compatibility_qualified",
)



# The selected public N32 bundle was read by the fixed public input-only reader.
# Its manifest pin is a prior observation of this same authenticated ZIP, not a
# second independent authentication or a CMS/depmod replay.
VENUS_MODULE_PROFILE = "usb-qce-hash-bwmon-msm-venus-core-v1"
VENUS_MODULE_COUNT = 32
VENUS_EXTRA_MODULES = (
    "videobuf2-common.ko", "videobuf2-v4l2.ko", "v4l2-mem2mem.ko", "venus-core.ko",
)
VENUS_MODULES = (*MDSS_MODULES, *VENUS_EXTRA_MODULES)
VENUS_PUBLIC_LEAVES = MDSS_PUBLIC_LEAVES | {"modules/" + name for name in VENUS_EXTRA_MODULES}
VENUS_BUNDLE_LEAVES = VENUS_PUBLIC_LEAVES | {"bundle.json"}
VENUS_BUNDLE_MANIFEST_ID = {
    "bytes": 191865, "sha256": "6731ee62ff4988d38a7088dbb2d4a480f8a847277977e6d0a391f8338145ff7e",
}
VENUS_PUBLIC_PINS = {
    "Image": {"bytes": 42178568, "sha256": "3b7344bcf8f461f3e63d03423f010cc61eb3c702a6cffabf8b3254ce75b90aa5"},
    "Module.symvers": {"bytes": 1305471, "sha256": "e58d232986545babbc83d49e8657a928a3ea25e27d9cb52537ea68a8f4996b33"},
    "config": {"bytes": 298780, "sha256": "94ede4ae14b385de8c0b54d6de2ac96cdc82dce54b91ccdca778074fdc6a5765"},
    "modules.builtin": {"bytes": 54064, "sha256": "b64bd9f6bac5f74ebc87b02f64d74ebad899b73069b60248a9e6e06839407663"},
    "modules.order": {"bytes": 44496, "sha256": "e4798d5fbe7094634189580df982f03291e1d8bfb0b7a837f7a6ea08836c471d"},
    "signing-certificate.der": {"bytes": 1324, "sha256": "4094b569290c50497a2b0da00e78aa2d4b7320d585ce8a72ead70814fe461461"},
    "modules/aux-bridge.ko": {"bytes": 10513, "sha256": "31759e9615cb7f7407b1b4b67f87691647b12710553ec1463629dfd4c3b72a09"},
    "modules/aux-hpd-bridge.ko": {"bytes": 12297, "sha256": "7cc216b9e7333a7f218337f99958eb6ac942246a33a6529d09d70c095e782cc6"},
    "modules/ctn730-wlc.ko": {"bytes": 17361, "sha256": "3a615372e91aafddb74743f9fb40e63ab63e56ba7bd18060e0d5c8bd252d1fac"},
    "modules/drm.ko": {"bytes": 798593, "sha256": "5a596e1b8a493f5e1bba2fbe5028f2f0a617073c2ed1148c9ec94066cdfc386d"},
    "modules/drm_display_helper.ko": {"bytes": 238169, "sha256": "9d2c5804423221bdc843c11cf9e8cc818c108a20f7a02b7d9ed00b60b01bc932"},
    "modules/drm_dp_aux_bus.ko": {"bytes": 14241, "sha256": "e7880ad641bf5a70f765d3305b0c4501d342c080d959b764fb1bb5408af600cb"},
    "modules/drm_exec.ko": {"bytes": 11137, "sha256": "309ff9f9eb46a19eaaabcb462be5da3f18661f0d1c604b40ea76c62090902224"},
    "modules/drm_kms_helper.ko": {"bytes": 255833, "sha256": "71e0a0e09654459fbc55ac651996b0d2f91f201fe6c773d8d28cb7947f1e8b5e"},
    "modules/drm_panel_orientation_quirks.ko": {"bytes": 4865, "sha256": "d6ac4a033dffa51a84512bc74b73407b2f19150c0997f16060e0c957046f74a5"},
    "modules/gpu-sched.ko": {"bytes": 68985, "sha256": "57ee96a1d8de72502c42b7e967288511c4e4b3cc699e3b40d7828a1d19396e0a"},
    "modules/gt9772.ko": {"bytes": 12761, "sha256": "ee9912c58cc641ff457f90470425aa0f9f2512745f95ef1819f6d3c79b55bf3c"},
    "modules/hi1339.ko": {"bytes": 14689, "sha256": "2657e3dbf72bbca096c6897248fce1c48f97d6a66837cc054cc178bf00745a5f"},
    "modules/icc-bwmon.ko": {"bytes": 27345, "sha256": "10953ee41d58c4063b02469148d7b4a233e194cd4e4d67808ff5e10db61f1e52"},
    "modules/mdt_loader.ko": {"bytes": 10993, "sha256": "84e182993256285c52d39ffcc2d74ac16a98931c5326060ee63eee9c14f59b19"},
    "modules/msm.ko": {"bytes": 1832241, "sha256": "1a903f691897df545f9e41e7069e93c12cd90bea91dc4656c7be5fc86a6e3a5e"},
    "modules/nt36523_ts.ko": {"bytes": 77281, "sha256": "d82f8a918f1edaf89abc75e811c96f5d63d82dd41d5067f48871cad4e18d15a8"},
    "modules/panel-novatek-nt36523.ko": {"bytes": 124705, "sha256": "7b6a82c4beeb8471eed488bbeb1505a100395cd883fc2619970b595228c4d902"},
    "modules/phy-qcom-qmp-combo.ko": {"bytes": 169049, "sha256": "24cadd7007e73383ec8485f85274fc4bdf06af586ddb0a400a77a253d564f90e"},
    "modules/phy-qcom-snps-femto-v2.ko": {"bytes": 19481, "sha256": "fe56486781f8f89eb78521f1d9329def9a7b514d18fd00f5ac5f3140ddb05d4a"},
    "modules/ps5169.ko": {"bytes": 19425, "sha256": "aafea062781098f0e2bbb8d06fb36f150920d26955c69c9d4e1c945b5a7c11e2"},
    "modules/qcom_pmic_tcpm.ko": {"bytes": 26353, "sha256": "be0417ad2120403a09964ecd7eb5babe92ed9323031d8baba74c2b40bf2b3ebb"},
    "modules/qcom_usb_vbus-regulator.ko": {"bytes": 9937, "sha256": "84a744d60346bc600f4376a1fe8599ea04bc47a07b51067cc3147dbfdcb04b05"},
    "modules/qcrypto.ko": {"bytes": 24793, "sha256": "77bfaaef9da53fbd060da10257c392cc1dd3a419b0ef4686f582be82fed47483"},
    "modules/s5k4h7.ko": {"bytes": 22273, "sha256": "1f7d5c968a011ae3a53276885064fc180db4777dec3fa06815428036956470bb"},
    "modules/snd-soc-tfa98xx.ko": {"bytes": 197345, "sha256": "60936467aef0527961598559733d5f9015ced87941954bb555f6a3744e5c8bad"},
    "modules/tb371fc-ktz8866.ko": {"bytes": 11881, "sha256": "5f7c13bb4a4aaf1dfd88d16c8e85465445de91f7cd11c2c69f201d0180122e22"},
    "modules/tcpm.ko": {"bytes": 97529, "sha256": "72acfb6a2d9fd87651fe7d2ee541fe2620b7f360be7e6b3082079e74827187fd"},
    "modules/v4l2-cci.ko": {"bytes": 8657, "sha256": "1785427f3541d4be5264be53b8180cba64afe7aadc1cd43e5d29de1321ac6205"},
    "modules/v4l2-mem2mem.ko": {"bytes": 48993, "sha256": "84a3769c29d177cf74c6a891958127e34038f6b4edef37e53898c8dc443f52b4"},
    "modules/venus-core.ko": {"bytes": 164209, "sha256": "a1dd876838bb93e1bf49df50f86be0a5a65fbd78503e5ac0eb211c8f491a0585"},
    "modules/videobuf2-common.ko": {"bytes": 92641, "sha256": "fc9d90ae5e52e1062cdea7a74677ab7e1a3b5fde1e15d7584d8448bcd604b07b"},
    "modules/videobuf2-v4l2.ko": {"bytes": 40385, "sha256": "77c8f5b7a866c12212c2de8859c10f1a11ad7128aec76c4d62a8f23c15ff1aff"},
}
VENUS_SOURCE_INVENTORY_SHA256 = "a7826bf08301985832a82f4a777667b2f1f7a06d24a06c1c29828fe789b801a3"
# These are separate complete deliveries. The existing selectors choose one;
# a config/inventory update cannot turn the historical MSM28 delivery into N32.
VENUS_BUNDLE_SOURCE = {
    "run_id": 49087115373, "artifact_id": 16665119840,
    "head_commit": "bf6038b13a3483406a99a3eee9647f9ae67e392d",
    "producer_commit": "bf6038b13a3483406a99a3eee9647f9ae67e392d",
    "producer_tree": "25bfd761a0cc2013f3cd30599cd9d44c9b503447",
    "event": "push", "run_attempt": 1,
    "zip": {"bytes": 17129714, "sha256": "33ce0bd315a4e2936ba0752b1ae0e9362dc4cb64ef2a1267f25c8099c2657481"},
    "source_commit": "920e1db2525283d98831803c4be2ee217c396aa6",
    "kernel_release": "6.12.114-tb371fc-icc1",
}
L3_MEMORY_BUNDLE_SOURCE = {
    "run_id": 48975126517, "artifact_id": 16618297557,
    "head_commit": "337fd256fa9120add2280273f820f6979455769b",
    "producer_commit": "08eba2752e1796175a43505d6cd0fbb523856f11",
    "producer_tree": "8fda694fd246eca3d4bc139f513f2b2b67dce16c",
    "event": "pull_request", "run_attempt": 1,
    "zip": {"bytes": 15847951, "sha256": "50dd480b73ecf4d161e740dd9fe901e5f9d7d9fc09d1e8cb6f16d8087e02f349"},
    "source_commit": "920e1db2525283d98831803c4be2ee217c396aa6",
    "kernel_release": "6.12.114-tb371fc-icc1",
}
L3_MEMORY_PRODUCER_SOURCES = {
    "scripts/research/build/icc_kernel_bundle.py": {
        "bytes": 118640, "sha256": "65daa9da6b14b3d360a5e99a7b1df3d3eeb280dcf92d20f7c7c8d176ceb48179", "mode": "0644"},
    "scripts/research/build/icc_kernel_bundle.json": {
        "bytes": 40118, "sha256": "cd14865984358a0bd70034af02407713cf8d20ddc61244bc2457914b3865e499", "mode": "0644"},
    "mainline-port/backports/linux-6.12/icc-bundle/0008-interconnect-snapshot-l3-init-floor.patch": {
        "bytes": 7754, "sha256": "a5e309a7481996eb0e7d63527b6eee812c55c07d952bec573be050520df1e973", "mode": "0644"},
}
VENUS_PRODUCER_SOURCES = {
    "scripts/research/build/icc_kernel_bundle.py": {
        "bytes": 166391, "sha256": "0efa8ea573d8576a30d5149a5a6f858ef25df5081d7ac28f6dde23ac627ff2f7", "mode": "0644"},
    "scripts/research/build/icc_kernel_bundle.json": {
        "bytes": 56517, "sha256": "c269ebf12d4ff4a28258212770270e1124a0f109bad655bcbef76b730716181a", "mode": "0644"},
    "mainline-port/backports/linux-6.12/icc-bundle/0008-interconnect-snapshot-l3-init-floor.patch": {
        "bytes": 7937, "sha256": "2a1610734b905e5392bbc272d0490c87fb8f632869b708a41bad8e52eab09707", "mode": "0644"},
}
TRACE_EVENTS_FIELD = "l3_icc_trace_events_inputs"
TRACE_EVENTS_PROFILE = "icc-l3-trace-events-v1"
TRACE_EVENTS_PROFILE_ID = {
    "bytes": 15605, "sha256": "eb4fc280c1d047619e381a244377ab0d2a9c06176ac5e99579744a6a37905f60",
}

NATIVE_VENUS_FIELDS = (
    "native_venus_configuration", "native_venus_plan", "native_venus_compile_headers",
    "native_venus_header", "native_venus_init", "native_venus_sources",
    "native_venus_input_capture", "native_venus_observation",
)
NATIVE_VENUS_FALSE_FIELDS = (
    "qualified", "native_probe_qualified", "firmware_loading_qualified", "pas9_qualified",
    "hfi_initialization_qualified", "video_session_qualified", "physical_or_guest_qualification",
)
NATIVE_VENUS_PARSER_FALSE_FIELDS = (
    "probe_result_available", "driver_probe_succeeded_inferred", "native_probe_qualified",
    "firmware_loading_qualified", "pas9_qualified", "hfi_initialization_qualified",
    "video_session_qualified", "physical_or_guest_qualification", "runtime_wired",
    "sysfs_observations_atomic", "managed_flags_observed", "seq0_associated",
)
NATIVE_VENUS_REPORT_MAX = 128 * 1024


NATIVE_VENUS_FIRMWARE_DIRECTORY = "native-venus-firmware-inputs"
NATIVE_VENUS_FIRMWARE_SELECTION = "native_venus_firmware_selection"
NATIVE_VENUS_FIRMWARE_BUILD_FIELDS = (
    "native_venus_firmware_inputs", "native_venus_firmware_baseline",
    "native_venus_firmware_sources",
)
NATIVE_VENUS_FIRMWARE_RUNTIME_FIELDS = (
    "native_venus_firmware_input_capture", "native_venus_firmware_retention",
)
NATIVE_VENUS_FIRMWARE_REPORT_MAX = 128 * 1024


def native_venus_firmware_options(enabled, directory, *, native_venus=False):
    require(type(enabled) is bool and type(native_venus) is bool,
            "Native Venus firmware selectors must be explicit booleans")
    if not enabled:
        require(directory is None, "Native Venus firmware directory requires its explicit selector")
        return {}
    require(native_venus is True and isinstance(directory, Path),
            "Native Venus firmware requires native Venus and its fixed directory")
    encoded = os.fsencode(directory)
    require(directory.is_absolute() and ".." not in directory.parts and
            0 < len(encoded) <= 4096 and b"\0" not in encoded,
            "Native Venus firmware directory differs from the bounded absolute input")
    return {"native_venus_firmware_inputs": True,
            "native_venus_firmware_directory": directory}


def native_venus_firmware_selection(out, enabled, directory, *, native_venus=False):
    options = native_venus_firmware_options(enabled, directory, native_venus=native_venus)
    if not options:
        return None
    require(directory == out.parent / NATIVE_VENUS_FIRMWARE_DIRECTORY,
            "Native Venus firmware requires the fixed sibling input directory")
    return {
        "schema": "tb371fc-native-venus-firmware-selection-v1",
        "enabled": True, "directory": str(directory),
        "contract_schema": "tb371fc-native-venus-firmware-contract-v2",
        "selected_loader_files": 11, "additional_launch_fds": 0,
        "input_bytes_observed": False, "guest_started": False,
    }


def verify_native_venus_firmware_inputs(
        module, out, before, build, launch, run, manifest_sha, *,
        native_venus=False, native_venus_firmware_inputs=False,
        native_venus_firmware_directory=None, l3_icc_trace_window=False, native_qfprom_word_reference=None,
        native_videocc=False):
    records = (("prepare", before), ("build", build), ("launch", launch), ("run", run))
    require(all(type(record) is dict for _, record in records),
            "Native Venus firmware phase records must be objects")
    options = native_venus_firmware_options(
        native_venus_firmware_inputs, native_venus_firmware_directory,
        native_venus=native_venus)
    fields = (*NATIVE_VENUS_FIRMWARE_BUILD_FIELDS, *NATIVE_VENUS_FIRMWARE_RUNTIME_FIELDS)
    if not options:
        require(not any(key in record for _, record in records
                        for key in (NATIVE_VENUS_FIRMWARE_SELECTION, *fields)),
                "Native Venus firmware metadata requires its explicit selector")
        return None
    selection = native_venus_firmware_selection(
        out, True, native_venus_firmware_directory, native_venus=native_venus)
    require(same_json(before.get(NATIVE_VENUS_FIRMWARE_SELECTION), selection) and
            not any(key in before for key in fields) and
            all(NATIVE_VENUS_FIRMWARE_SELECTION not in record for _, record in records[1:]),
            "Native Venus firmware prepare selection or phase differs")
    require(not any(key in build for key in NATIVE_VENUS_FIRMWARE_RUNTIME_FIELDS) and
            NATIVE_VENUS_FIRMWARE_RUNTIME_FIELDS[1] not in launch,
            "Native Venus firmware phase contains a later capture or retention")
    current = module.verify_native_venus_firmware_runtime_inputs(
        out / "inputs", build, manifest_sha,
        native_qfprom_word_reference=native_qfprom_word_reference,
        native_videocc=native_videocc, **options,
        **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus))
    fixed = {
        "schema": "tb371fc-native-venus-firmware-runtime-inputs-v1",
        "verification_completed": True, "source_authentication_verified": False,
        "source_authentication_scope": "the external fixed Linux commit and source inventory",
        "runtime_fd_inode_independently_reverified": False,
        "runtime_pass_fds_independently_observed": False,
        "firmware_loading_qualified": False, "pas9_qualified": False,
        "hfi_initialization_qualified": False, "native_probe_qualified": False,
        "physical_or_guest_qualification": False,
    }
    data_fields = {
        "baseline", "selected_gzip", "selected_newc", "receipt_identity",
        "source_identities", "input_capture",
    }
    require(type(current) is dict and set(current) == set(fixed) | data_fields,
            "Native Venus firmware current verification shape differs")
    json_fields(current, fixed, "Native Venus firmware current verification")
    baseline = current["baseline"]
    require(type(baseline) is dict and set(baseline) == {"name", "gzip", "newc"} and
            baseline["name"] == "native-venus-baseline.cpio.gz",
            "Native Venus firmware baseline role differs")
    for value in (baseline["gzip"], baseline["newc"], current["selected_gzip"],
                  current["selected_newc"], current["receipt_identity"]):
        require(same_json(value, identity_pair(value)),
                "Native Venus firmware identity contains unexpected fields")
    receipt = build["native_venus_firmware_inputs"]
    json_fields(receipt, {
        "schema": "tb371fc-native-venus-firmware-archive-v1",
        "selected_module_count": VENUS_MODULE_COUNT, "module_manifest_sha256": manifest_sha,
        "added_firmware_files": 11, "firmware_inputs_added": True,
        "firmware_input_bytes_verified": True, "whole_archive_reconstructed": True,
        "final_named_inputs_reverified": True, "public_module_bundle_modified": False,
        "archive_identity": current["selected_newc"],
        "base_archive_identity": baseline["newc"],
    }, "Native Venus firmware successful input receipt")
    json_fields(receipt.get("contract"), {
        "schema": "tb371fc-native-venus-firmware-contract-v2",
        "selected_loader_files": 11, "total_bytes": 937888,
    }, "Native Venus fixed firmware declaration")
    receipt_raw = json.dumps(receipt, sort_keys=True, separators=(",", ":"),
                             allow_nan=False).encode("ascii")
    require(len((json.dumps({"native_venus_firmware_inputs": receipt}, indent=2,
                            sort_keys=True, allow_nan=False) + "\n").encode("ascii")) <=
            NATIVE_VENUS_FIRMWARE_REPORT_MAX and
            same_json(raw_identity(receipt_raw), current["receipt_identity"]),
            "Native Venus firmware receipt identity or budget differs")
    source_names = ("mm8013_ktz_consumer.py", "native_venus_firmware_inputs.py")
    source_map = before["sources"]["linux"]["files"]
    require(all(LINUX_PREFIX + name in source_map for name in source_names) and
            same_json(current["source_identities"], {
                name: source_map[LINUX_PREFIX + name] for name in source_names}),
            "Native Venus firmware actual loaded sources differ from the fixed source map")
    for label, original in records[1:]:
        json_fields(original, {
            "native_venus_firmware_inputs": receipt,
            "native_venus_firmware_baseline": baseline,
            "native_venus_firmware_sources": current["source_identities"],
        }, "Native Venus firmware " + label + " input")
        require(same_json(original.get("artifacts", {}).get("initramfs.cpio.gz"),
                          current["selected_gzip"]),
                "Native Venus firmware selected archive role differs")
    for label, original in records[2:]:
        require(same_json(original.get("native_venus_firmware_input_capture"),
                          current["input_capture"]) and
                same_json(original.get("launch_artifacts", {}).get("initramfs.cpio.gz"),
                          current["selected_gzip"]),
                "Native Venus firmware " + label + " capture or launch archive differs")
    retention = {
        "schema": "tb371fc-native-venus-firmware-retention-v1",
        "verification_completed": True, "qualified": False,
        "firmware_loading_qualified": False, "pas9_qualified": False,
        "hfi_initialization_qualified": False, "native_probe_qualified": False,
        "physical_or_guest_qualification": False, "inputs": current,
    }
    require(same_json(run.get("native_venus_firmware_retention"), retention),
            "Native Venus firmware original run retention differs")
    for path, wanted in (
            (out / "inputs/initramfs.cpio.gz", current["selected_gzip"]),
            (out / "guest/launch-artifacts/initramfs.cpio.gz", current["selected_gzip"]),
            (out / "inputs" / baseline["name"], baseline["gzip"])):
        require(same_json(identity(path), wanted),
                "Native Venus firmware retained archive bytes differ")
    result = {
        **current, "schema": "tb371fc-native-venus-firmware-input-verification-v1",
        "selection": selection, "source_map_identity_verified": True,
        "producer_retention_verified": True,
        "current_named_files_independently_reread": True,
    }
    require(len((json.dumps({"firmware_inputs": result}, indent=2, sort_keys=True,
                            allow_nan=False) + "\n").encode("utf-8")) <=
            NATIVE_VENUS_FIRMWARE_REPORT_MAX,
            "Native Venus firmware independent verification exceeds its finite budget")
    return result


def native_venus_options(enabled, *, native_mdss=False):
    require(type(enabled) is bool, "Native Venus selection must be an explicit boolean")
    require(not enabled or native_mdss is True, "Native Venus requires explicit native MDSS")
    return {"native_venus": True} if enabled else {}


def reviewed_native_venus_configuration(module, enabled, *, native_mdss=False,
                                        native_videocc=False, memory_inputs=False,
                                        memory_extract=False,
                                        firmware_inputs=False):
    options = native_venus_options(enabled, native_mdss=native_mdss)
    require(type(firmware_inputs) is bool and (not firmware_inputs or enabled),
            "Native Venus firmware configuration requires explicit native Venus")
    if not options:
        return None
    require(native_videocc is True and memory_inputs is True and memory_extract is True,
            "Native Venus requires explicit VIDEOCC and both memory selectors")
    selectors = {
        "native_mdss": native_mdss, "native_qce_bwmon": True,
        "usb_reference": True, "ufs_reference": True, "usb_model_inputs": True,
        "sid": NATIVE_SID, "native_videocc": native_videocc,
        "memory_inputs": memory_inputs, "memory_extract": memory_extract,
        "firmware_inputs": firmware_inputs,
    }
    expected = {
        "schema": "tb371fc-native-venus-runtime-v1", "module_profile": VENUS_MODULE_PROFILE,
        "compile_definition": "CONSUMER_NATIVE_VENUS=1", "qce_smmu_sid": NATIVE_SID,
        "module_count_source": "the complete retained Venus manifest selection",
        "observation_source": "the original normal post-exit serial snapshot only",
        "outer_qemu_timeout_seconds": 600, "additional_launch_fds": 0,
        "external_firmware_input_added": firmware_inputs, "probe_result_available": False,
        "native_probe_qualified": False, "firmware_loading_qualified": False,
        "pas9_qualified": False, "hfi_initialization_qualified": False,
        "physical_or_guest_qualification": False,
    }
    require(same_json(module.native_venus_configuration(True, PROFILE, **selectors), expected),
            "Reviewed native Venus selection differs")
    return expected


def reviewed_native_venus_base_configurations(module, binding):
    require(type(binding) is dict and
            binding.get("schema") == "tb371fc-native-venus-compile-headers-v1" and
            binding.get("module_profile") == VENUS_MODULE_PROFILE and
            type(binding.get("selected_module_count")) is int and
            binding["selected_module_count"] == VENUS_MODULE_COUNT,
            "Native Venus requires the selected complete N32 binding")
    expected = {}
    for segment, schema, baseline, count_key in (
            ("usb", "tb371fc-native-venus-usb-reference-v1", MDSS_USB_CONFIGURATION, "module_cohort_count"),
            ("qbw", "tb371fc-native-venus-qce-bwmon-v1", MDSS_NATIVE_CONFIGURATION, "module_count"),
            ("mdss", "tb371fc-native-venus-mdss-v1", MDSS_CONFIGURATION, "module_count")):
        expected[segment] = {
            **baseline, "schema": schema, "module_profile": VENUS_MODULE_PROFILE,
            count_key: VENUS_MODULE_COUNT,
            "native_venus_plan_sha256": binding["native_venus_plan_sha256"],
            "base_view_sha256": binding["base_plans"][segment]["sha256"],
        }
    require(same_json(module.native_venus_base_configurations(binding, NATIVE_SID), expected),
            "Reviewed native Venus base configuration differs")
    return expected


def native_command_options(enabled, *, native_mdss=False):
    require(type(enabled) is bool, "Native command selector must be an explicit boolean")
    require(type(native_mdss) is bool and (not native_mdss or enabled),
            "MDSS command mode requires explicit native QCE/BWMON")
    options = {"native_qce_bwmon": True, "native_qce_smmu_sid": NATIVE_SID} if enabled else {}
    if native_mdss:
        options["native_mdss"] = True
    return options


def require(condition, message):
    if not condition:
        raise ValueError(message)


def raw_identity(raw):
    return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def stable_stat(value):
    return (value.st_dev, value.st_ino, value.st_mode, value.st_size,
            value.st_mtime_ns, value.st_ctime_ns)


def regular_read(path, cap=None, digest_only=False):
    path = Path(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        before = os.fstat(fd)
        require(stat.S_ISREG(before.st_mode) and (cap is None or before.st_size <= cap),
                "Expected bounded direct regular file")
        with os.fdopen(os.dup(fd), "rb") as stream:
            if digest_only:
                value = {"bytes": before.st_size,
                         "sha256": hashlib.file_digest(stream, "sha256").hexdigest()}
            else:
                value = stream.read(before.st_size + 1)
                require(len(value) == before.st_size and not stream.read(1), "Incomplete regular-file read")
        require(stable_stat(before) == stable_stat(os.fstat(fd)) ==
                stable_stat(path.stat(follow_symlinks=False)), "Regular file changed while read")
        return value
    finally:
        os.close(fd)


def identity(path):
    return regular_read(path, 512 * 1024 * 1024, digest_only=True)


def read_json(path, expected_sha256=None):
    name = str(Path(path).absolute())
    if name not in READ_SNAPSHOTS:
        READ_SNAPSHOTS[name] = regular_read(path, 64 * 1024 * 1024)
    if expected_sha256 is not None:
        require(type(expected_sha256) is str and re.fullmatch(r"[0-9a-f]{64}", expected_sha256) and
                raw_identity(READ_SNAPSHOTS[name])["sha256"] == expected_sha256,
                "JSON original differs from its external digest")
    def unique(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, "Duplicate JSON field")
            result[key] = value
        return result
    def nonfinite(value):
        raise ValueError("Non-finite JSON value")
    return json.loads(READ_SNAPSHOTS[name], object_pairs_hook=unique, parse_constant=nonfinite)


def write_json(path, value):
    with Path(path).open("x", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, sort_keys=True)
        stream.write("\n")


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args],
                                   text=True, timeout=20).strip()


def source_snapshot(args):
    selected = getattr(args, "native_venus_firmware_inputs", False)
    require(type(selected) is bool, "Source firmware selector must be boolean")
    linux_files = {**LINUX_FILES, **LINUX_FIRMWARE_FILES} if selected else LINUX_FILES
    trace_selected = getattr(args, "l3_icc_trace_window", False)
    require(type(trace_selected) is bool, "Source trace-window selector must be boolean")
    if trace_selected:
        linux_files = {**linux_files, **LINUX_TRACE_WINDOW_FILES}
    result = {}
    for label, root, commit, tree, files in (
            ("qemu", args.qemu_source, QEMU_COMMIT, QEMU_TREE, QEMU_FILES),
            ("linux", args.linux_repo, LINUX_COMMIT, LINUX_TREE, linux_files)):
        require(git(root, "rev-parse", "HEAD") == commit, label + " commit differs")
        require(git(root, "rev-parse", "HEAD^{tree}") == tree, label + " tree differs")
        require(not git(root, "status", "--porcelain", "--untracked-files=no"),
                label + " tracked source is dirty")
        result[label] = {"commit": commit, "tree": tree, "files": {}}
        for name, expected in files.items():
            got = identity(root / name)
            require(got["sha256"] == expected, "Pinned source differs: " + name)
            result[label]["files"][name] = got
    return result


def selected_member(archive, name, cap):
    matches = [item for item in archive.infolist() if item.filename == name]
    require(len(matches) == 1, "Missing or duplicate selected ZIP member: " + name)
    item = matches[0]
    path = PurePosixPath(name)
    mode = item.external_attr >> 16
    require(not path.is_absolute() and ".." not in path.parts and not item.is_dir()
            and stat.S_IFMT(mode) in (0, stat.S_IFREG)
            and not item.flag_bits & 1 and item.file_size <= cap, "Unexpected selected ZIP member")
    raw = archive.read(item)
    require(len(raw) == item.file_size, "ZIP member length differs")
    return raw



# Cache only JSON bytes read for one prepare/finish invocation. The final
# comparison hashes the named files again; it never substitutes newer JSON.
READ_SNAPSHOTS = {}


def same_json(actual, expected):
    if type(actual) is not type(expected):
        return False
    if isinstance(expected, dict):
        return (actual.keys() == expected.keys() and
                all(same_json(actual[key], value) for key, value in expected.items()))
    if isinstance(expected, list):
        return len(actual) == len(expected) and all(
            same_json(a, b) for a, b in zip(actual, expected))
    return actual == expected


def json_fields(record, fields, label):
    require(type(record) is dict, label + " must be an object")
    for key, expected in fields.items():
        require(same_json(record.get(key), expected), label + " differs: " + key)


def selected_bundle_cohort(*, native_venus=False, l3_icc_memory_snapshot_inputs=False):
    """Select a whole fixed delivery, never infer it from a supplied receipt."""
    require(type(native_venus) is bool and type(l3_icc_memory_snapshot_inputs) is bool,
            "Bundle cohort selectors must be explicit booleans")
    require(not native_venus or l3_icc_memory_snapshot_inputs,
            "Native Venus bundle cohort requires memory inputs")
    if native_venus:
        return {**VENUS_BUNDLE_SOURCE, "manifest": VENUS_BUNDLE_MANIFEST_ID,
                "public_pins": VENUS_PUBLIC_PINS, "inventory": VENUS_SOURCE_INVENTORY_SHA256,
                "producer_sources": VENUS_PRODUCER_SOURCES, "trace_events": True}
    if l3_icc_memory_snapshot_inputs:
        return {**L3_MEMORY_BUNDLE_SOURCE, "manifest": L3_MEMORY_BUNDLE_MANIFEST_ID,
                "public_pins": L3_MEMORY_PUBLIC_PINS, "inventory": L3_MEMORY_SOURCE_INVENTORY_SHA256,
                "producer_sources": L3_MEMORY_PRODUCER_SOURCES, "trace_events": False}
    # Preserve the pre-existing non-memory paths without assigning them a new
    # historical qualification. Their original inventory/profile gates remain.
    return {"run_id": BUNDLE_RUN_ID, "artifact_id": BUNDLE_ARTIFACT_ID,
            "head_commit": BUNDLE_HEAD_COMMIT, "producer_commit": BUNDLE_PRODUCER_COMMIT,
            "producer_tree": BUNDLE_PRODUCER_TREE, "zip": BUNDLE_ZIP_ID,
            "event": BUNDLE_EVENT, "run_attempt": 1,
            "source_commit": BUNDLE_SOURCE_COMMIT, "kernel_release": BUNDLE_RELEASE,
            "manifest": None, "public_pins": {}, "inventory": None,
            "producer_sources": None, "trace_events": False}


def bundle_source_receipt(cohort):
    return {"id": cohort["run_id"], "head_sha": cohort["head_commit"],
            "actual_producer_commit": cohort["producer_commit"],
            "actual_producer_tree": cohort["producer_tree"],
            "artifact_id": cohort["artifact_id"]}


def verify_trace_events_summary(bundle, cohort):
    """Check the small outer binding; the pinned Linux reader owns the policy."""
    require(type(bundle) is dict and "trace_events_profile" not in bundle,
            "Trace profile must stay inside the admitted consumer sidecar")
    if not cohort["trace_events"]:
        require(TRACE_EVENTS_FIELD not in bundle,
                "Historical bundle cannot carry an orphan trace-events receipt")
        return None
    receipt = bundle.get(TRACE_EVENTS_FIELD)
    expected_flags = {
        "consumer_effective_config_reverified": True, "consumer_image_ikconfig_reverified": True,
        "consumer_baseline_config_reverified": False, "consumer_requested_config_reverified": False,
        "consumer_dependency_source_bytes_reverified": False,
    }
    require(type(receipt) is dict and set(receipt) == {"producer_inputs", *expected_flags},
            "Trace-events consumer sidecar shape differs")
    json_fields(receipt, expected_flags, "Trace-events actual-byte and private-input scope")
    producer = receipt["producer_inputs"]
    json_fields(producer, {
        "schema": "tb371fc-icc-trace-events-build-inputs-v1",
        "trace_events_profile": TRACE_EVENTS_PROFILE,
        "diagnostic_profile": "icc-l3-floor-memory-snapshot-v1",
        "required_module_profile": VENUS_MODULE_PROFILE, "required_module_count": 32,
        "profile_identity": TRACE_EVENTS_PROFILE_ID,
        "effective_config": cohort["public_pins"]["config"],
        "configuration_closure_verified": True,
        "function_instrumentation_requested": False, "tracefs_registration_verified": False,
        "interconnect_events_available_verified": False, "physical_or_guest_qualification": False,
    }, "Trace-events producer declaration")
    # The full sidecar remains in the original bundle summary. Only identities
    # are added to child proofs, avoiding another copy of its 34-source policy.
    canonical = lambda value: json.dumps(value, sort_keys=True, separators=(",", ":"),
                                         ensure_ascii=True, allow_nan=False).encode("ascii")
    return {"profile": TRACE_EVENTS_PROFILE,
            "producer_inputs_identity": raw_identity(canonical(producer)),
            "consumer_sidecar_identity": raw_identity(canonical(receipt)),
            "producer_policy_replayed": False, "runtime_event_availability_proven": False}


def pins_ready():
    require(PINS_READY is True, "Review template has incomplete source/artifact pins")
    for value in (QEMU_COMMIT, QEMU_TREE, LINUX_COMMIT, LINUX_TREE,
                  BUNDLE_HEAD_COMMIT, BUNDLE_PRODUCER_COMMIT, BUNDLE_PRODUCER_TREE):
        require(type(value) is str and re.fullmatch(r"[0-9a-f]{40}", value),
                "Missing exact source/producer identity")
    for value in (RUN_ID, ARTIFACT_ID, BUNDLE_RUN_ID, BUNDLE_ARTIFACT_ID):
        require(type(value) is int and value > 0, "Missing positive run/artifact pin")
    for value in (ZIP_ID, ELF_ID, BUNDLE_ZIP_ID):
        require(type(value) is dict and set(value) == {"bytes", "sha256"} and
                type(value["bytes"]) is int and 0 < value["bytes"] <= 512 * 1024 * 1024 and
                type(value["sha256"]) is str and re.fullmatch(r"[0-9a-f]{64}", value["sha256"]),
                "Missing exact artifact byte identity")
    for cohort in (selected_bundle_cohort(l3_icc_memory_snapshot_inputs=True),
                   selected_bundle_cohort(native_venus=True, l3_icc_memory_snapshot_inputs=True)):
        require(all(type(cohort[key]) is str and re.fullmatch(r"[0-9a-f]{40}", cohort[key])
                    for key in ("head_commit", "producer_commit", "producer_tree", "source_commit")) and
                all(type(cohort[key]) is int and cohort[key] > 0 for key in ("run_id", "artifact_id")) and
                cohort["run_attempt"] == 1 and cohort["event"] in ("push", "pull_request"),
                "Fixed complete bundle source identity is incomplete")
        for value in (cohort["zip"], cohort["manifest"], *cohort["public_pins"].values()):
            require(type(value) is dict and set(value) == {"bytes", "sha256"} and
                    type(value["bytes"]) is int and 0 < value["bytes"] <= 512 * 1024 * 1024 and
                    type(value["sha256"]) is str and re.fullmatch(r"[0-9a-f]{64}", value["sha256"]),
                    "Fixed complete bundle byte identity is incomplete")
    require(type(LINUX_FILES) is dict and LINUX_PREFIX + "mm8013_ktz_consumer.py" in LINUX_FILES and
            LINUX_PREFIX + "mm8013_ktz_consumer_init.c" in LINUX_FILES and len(LINUX_FILES) >= 3,
            "Final reviewed Linux file inventory is absent")
    for files in (QEMU_FILES, LINUX_FILES, LINUX_FIRMWARE_FILES, LINUX_TRACE_WINDOW_FILES):
        require(all(type(name) is str and not PurePosixPath(name).is_absolute() and
                    ".." not in PurePosixPath(name).parts and type(value) is str and
                    re.fullmatch(r"[0-9a-f]{64}", value) for name, value in files.items()),
                "Pinned source file inventory is incomplete")


def verify_json_snapshots():
    for name, raw in READ_SNAPSHOTS.items():
        require(identity(Path(name)) == raw_identity(raw),
                "A JSON original changed after its accepted snapshot")


def identity_pair(record):
    require(type(record) is dict and type(record.get("bytes")) is int and record["bytes"] >= 0 and
            type(record.get("sha256")) is str and re.fullmatch(r"[0-9a-f]{64}", record["sha256"]),
            "Malformed byte identity")
    return {key: record[key] for key in ("bytes", "sha256")}


def import_pinned_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def public_repository(record, expected):
    json_fields(record, {"full_name": expected, "private": False, "visibility": "public"},
                "Repository visibility")


def qualified_artifact(metadata, run, repo, source, run_id, artifact_id, zip_id, name, event):
    json_fields(metadata, {"id": artifact_id, "name": name,
                          "size_in_bytes": zip_id["bytes"],
                          "digest": "sha256:" + zip_id["sha256"], "expired": False},
                "Artifact metadata")
    json_fields(metadata.get("workflow_run"), {"id": run_id, "head_sha": source},
                "Artifact workflow association")
    json_fields(run, {"id": run_id, "head_sha": source, "run_attempt": 1, "event": event,
                     "status": "completed", "conclusion": "success"}, "Successful source workflow")
    json_fields(run.get("repository"), {"full_name": repo, "private": False},
                "Source workflow repository")


def prepare_bundle(args, out, report, *, native_mdss=False, l3_icc_diagnostic_inputs=False,
    l3_icc_memory_snapshot_inputs=False, l3_icc_memory_snapshot_extract=False, native_videocc=False, native_venus=False,
    native_venus_firmware_inputs=False, native_venus_firmware_directory=None, l3_icc_trace_window=False):
    require(type(native_mdss) is bool, "MDSS preparation selector must be a boolean")
    cohort = selected_bundle_cohort(native_venus=native_venus,
                                    l3_icc_memory_snapshot_inputs=l3_icc_memory_snapshot_inputs)
    firmware_selection = native_venus_firmware_selection(
        out, native_venus_firmware_inputs, native_venus_firmware_directory,
        native_venus=native_venus)
    if firmware_selection is not None:
        report[NATIVE_VENUS_FIRMWARE_SELECTION] = firmware_selection
    native_venus_options(native_venus, native_mdss=native_mdss)
    require(not native_venus or (native_videocc is True and l3_icc_memory_snapshot_inputs is True and
                                l3_icc_memory_snapshot_extract is True and l3_icc_diagnostic_inputs is False),
            "Native Venus preparation requires VIDEOCC and the memory transport")
    native_videocc_options(native_videocc, native_mdss=native_mdss)
    diagnostic_options = l3_icc_input_options(l3_icc_diagnostic_inputs, l3_icc_memory_snapshot_inputs,
                                             native_mdss=native_mdss)
    l3_icc_memory_extract_options(l3_icc_memory_snapshot_extract,
                                 memory_inputs=l3_icc_memory_snapshot_inputs, native_mdss=native_mdss)
    expected_profile = VENUS_MODULE_PROFILE if native_venus else MDSS_MODULE_PROFILE if native_mdss else NATIVE_MODULE_PROFILE
    expected_count = VENUS_MODULE_COUNT if native_venus else 28 if native_mdss else 23
    expected_public = VENUS_PUBLIC_LEAVES if native_venus else MDSS_PUBLIC_LEAVES if native_mdss else NATIVE_PUBLIC_LEAVES
    expected_leaves = VENUS_BUNDLE_LEAVES if native_venus else MDSS_BUNDLE_LEAVES if native_mdss else NATIVE_BUNDLE_LEAVES
    native_options = {"native_qce_bwmon": True, **({"native_mdss": True} if native_mdss else {})}
    expected_native = MDSS_NATIVE_CONFIGURATION if native_mdss else NATIVE_CONFIGURATION
    expected_usb = MDSS_USB_CONFIGURATION if native_mdss else NATIVE_USB_CONFIGURATION
    # Cross-repository delivery has already used an anonymous public URL.
    # Both the GitHub metadata and the out-of-band ZIP pin are checked here
    # before any selected member is read. Never extract the ZIP as a directory.
    metadata, run = read_json(args.bundle_metadata), read_json(args.bundle_run_metadata)
    public_repository(read_json(args.bundle_repository_metadata), "cyjin-yl/TB371FC-6.12")
    qualified_artifact(metadata, run, "cyjin-yl/TB371FC-6.12", cohort["head_commit"],
                       cohort["run_id"], cohort["artifact_id"], cohort["zip"],
                       f"tb371fc-icc-kernel-{cohort['run_id']}-1", cohort["event"])
    require(identity(args.bundle_archive) == cohort["zip"], "ICC artifact ZIP identity differs")
    directory = out / "icc-bundle"
    (directory / "modules").mkdir(parents=True)
    leaves = {}
    with zipfile.ZipFile(args.bundle_archive) as archive:
        entries = archive.infolist()
        require(len(entries) in (expected_count + 7, expected_count + 8), "ICC ZIP member count differs")
        require(len({item.filename for item in entries}) == len(entries), "Duplicate ICC ZIP member")
        total = 0
        selected = set()
        for item in entries:
            mode = item.external_attr >> 16
            if item.is_dir():
                require(item.filename == "modules/" and item.file_size == 0 and
                        stat.S_IFMT(mode) in (0, stat.S_IFDIR), "Unexpected ICC ZIP directory")
                continue
            require(item.filename in expected_leaves and stat.S_IFMT(mode) in (0, stat.S_IFREG) and
                    not item.flag_bits & 1, "Unexpected ICC ZIP leaf, link or encryption")
            cap = 1024 * 1024 if item.filename == "bundle.json" else 128 * 1024 * 1024
            require(0 < item.file_size <= cap, "ICC ZIP leaf exceeds its byte limit")
            total += item.file_size
            require(total < 257 * 1024 * 1024, "ICC ZIP total exceeds its byte limit")
            selected.add(item.filename)
        require(selected == expected_leaves, "ICC ZIP must contain the exact selected public leaf inventory")
        for name in sorted(expected_leaves):
            cap = 1024 * 1024 if name == "bundle.json" else 128 * 1024 * 1024
            raw = selected_member(archive, name, cap)
            path = directory / name
            with path.open("xb") as stream:
                stream.write(raw)
            path.chmod(0o644)
            leaves[name] = raw_identity(raw)
    if native_mdss:
        expected_manifest = cohort["manifest"] if l3_icc_memory_snapshot_inputs else MDSS_BUNDLE_MANIFEST_ID
        require(same_json(leaves["bundle.json"], expected_manifest),
                "MSM28 manifest identity differs from the independently read original")
    manifest = read_json(directory / "bundle.json")
    json_fields(manifest, {"schema": "tb371fc-icc-kernel-bundle-v1",
                          "qualified_bundle": True, "physical_or_guest_qualification": False,
                          "source_commit": cohort["source_commit"], "kernel_release": BUNDLE_RELEASE,
                          "private_key_removed": True, "module_profile": expected_profile}, "ICC manifest")
    json_fields(manifest.get("producer"), {"commit": cohort["producer_commit"],
                                         "tree": cohort["producer_tree"], "tracked_status": ""},
                "Actual ICC producer checkout")
    require(type(manifest.get("public_files")) is dict and
            set(manifest["public_files"]) == expected_public, "ICC public inventory differs")
    for name, expected in manifest["public_files"].items():
        require(same_json(expected, {**leaves[name], "mode": "0644"}),
                "ICC public leaf differs from its manifest")
    # This original consumer helper reads and qualifies bytes only. It does not
    # build, run QEMU, invoke OpenSSL or claim cryptographic reverification.
    module = import_pinned_module("cpufreq_runtime_bundle_reader",
                                 args.linux_repo / LINUX_PREFIX / "mm8013_ktz_consumer.py")
    summary, payload = module.read_cpufreq_bundle(directory, leaves["bundle.json"]["sha256"],
                                                  **({"venus_core_inputs": True} if native_venus else
                                                     {"msm_inputs": True} if native_mdss else {"bwmon_inputs": True}),
                                                  **diagnostic_options)
    module.check_native_qbw_kernel(payload)
    videocc_config = reviewed_native_videocc_configuration(module, native_videocc, native_mdss=native_mdss)
    if videocc_config is not None:
        report["native_videocc_configuration"] = videocc_config
        report["native_videocc_kernel"] = module.check_native_videocc_kernel(payload)
    if native_venus:
        report["native_venus_configuration"] = reviewed_native_venus_configuration(
            module, True, native_mdss=native_mdss, native_videocc=native_videocc,
            memory_inputs=l3_icc_memory_snapshot_inputs, memory_extract=l3_icc_memory_snapshot_extract,
            firmware_inputs=native_venus_firmware_inputs)
        report["native_venus_plan"] = module.native_venus_root_plan(manifest, leaves["bundle.json"]["sha256"])
        # No actual probe exists during prepare. Keep the complete admission
        # summary unchanged and do not manufacture base views or compiled headers.
    else:
        summary["usb_module_plan"] = module.usb_module_plan(manifest, **native_options, **diagnostic_options)
        summary["native_qce_bwmon_plan"] = module.native_qbw_plan(manifest, summary["usb_module_plan"],
                                                                native_mdss=native_mdss, **diagnostic_options)
        report["native_qce_bwmon_configuration"] = module.native_qbw_configuration(
            True, PROFILE, usb=True, ufs=True, model_inputs=True, sid=NATIVE_SID, native_mdss=native_mdss)
        require(same_json(report["native_qce_bwmon_configuration"], expected_native),
                "Native preparation configuration differs")
        report["native_qce_bwmon_plan"] = summary["native_qce_bwmon_plan"]
    require(set(payload) == expected_leaves and all(raw_identity(payload[name]) == leaves[name]
                                                for name in expected_leaves),
            "Consumer bundle read used different bytes")
    report["ufs_reference_configuration"] = module.ufs_reference_configuration(True, PROFILE)
    require(same_json(report["ufs_reference_configuration"], UFS_CONFIGURATION), "UFS preparation configuration differs")
    report["ufs_kernel_config"] = module.check_ufs_kernel_config(payload["config"])
    require(same_json(report["ufs_kernel_config"], {key: "y" for key in UFS_CONFIG_KEYS}),
            "Prepared UFS built-in configuration differs")
    if native_venus:
        report["usb_kernel_config"] = module.check_usb_kernel_config(payload["config"])
        json_fields(summary, {"module_profile": expected_profile, "new_signed_module_count": expected_count,
                              "usb_required_config": report["usb_kernel_config"]},
                    "Native Venus complete bundle qualification")
        report["native_mdss_kernel"] = module.check_native_mdss_kernel(payload)
    else:
        report["usb_reference_configuration"] = module.usb_reference_configuration(True, PROFILE, **native_options)
        require(same_json(report["usb_reference_configuration"], expected_usb),
                "USB preparation configuration differs")
        report["usb_kernel_config"] = module.check_usb_kernel_config(payload["config"])
        json_fields(summary, {"module_profile": expected_profile, "new_signed_module_count": expected_count,
                              "usb_required_config": report["usb_kernel_config"]},
                    "USB bundle qualification")
        report["usb_module_plan"] = summary["usb_module_plan"]
        report["usb_module_header"] = raw_identity(module.usb_module_header(
            report["usb_module_plan"], leaves["bundle.json"]["sha256"], **native_options))
        if native_mdss:
            report["native_mdss_configuration"] = module.native_mdss_configuration(
                True, PROFILE, native_qce_bwmon=True)
            require(same_json(report["native_mdss_configuration"], MDSS_CONFIGURATION),
                    "Reviewed MDSS preparation configuration differs")
            report["native_mdss_kernel"] = module.check_native_mdss_kernel(payload)
            plan = module.native_mdss_plan(manifest, summary["usb_module_plan"],
                                           summary["native_qce_bwmon_plan"], **diagnostic_options)
            summary["native_mdss_plan"] = plan
            report["native_mdss_plan"] = plan
            # The third compiled header also binds the not-yet-built standalone ELF.
            # Do not manufacture its identity from a prior compilation or fixture.
    if l3_icc_memory_snapshot_inputs:
        for name, wanted in cohort["public_pins"].items():
            require(same_json(leaves[name], wanted), "L3 memory independent public-leaf pin differs: " + name)
        verify_l3_icc_memory_summary(summary, leaves["bundle.json"],
                                     **native_venus_options(native_venus, native_mdss=native_mdss))
    elif diagnostic_options:
        verify_l3_icc_diagnostic_summary(summary, leaves["bundle.json"])
    extract_config = reviewed_l3_icc_memory_extract_configuration(
        module, l3_icc_memory_snapshot_extract,
        memory_inputs=l3_icc_memory_snapshot_inputs, native_mdss=native_mdss)
    if extract_config is not None:
        report[L3_MEMORY_EXTRACT_FIELDS[0]] = extract_config
    trace_config = reviewed_l3_icc_trace_window_configuration(
        module, l3_icc_trace_window, native_venus=native_venus)
    if trace_config is not None:
        report[L3_TRACE_WINDOW_FIELDS[0]] = trace_config
        report[L3_TRACE_KERNEL_CONFIG_FIELD] = l3_icc_trace_window_kernel_configuration(module, payload["config"])
    verify_trace_events_summary(summary, cohort)
    report["icc_kernel_bundle"] = summary
    report["bundle_archive"] = {"path": str(args.bundle_archive), **cohort["zip"]}
    report["bundle_leaves"] = leaves
    report["bundle_source_run"] = bundle_source_receipt(cohort)
    for name, value in (("bundle-artifact-metadata.json", metadata),
                        ("bundle-source-workflow-run.json", run)):
        write_json(out / name, value)
    return summary


def verify_usb_component(result, stdout):
    """Judge all retained USB48 rows and their complete original stdout."""
    json_fields(result, {
        "schema": "tb371fc-usb-reference-v1", "expected_checks": 48,
        "qemu_sha256": ELF_ID["sha256"], "binary_unchanged": True,
        "test_sha256": QEMU_FILES["tb371fc/tests/test_usb_reference.py"],
        "guest_cpu_executed": False, "native_kernel_probe_observed": False,
        "physical_usb_attested": False, "android_boot_passed": False, "passed": True,
    }, "Prior USB component binding")
    rows = exact_rows(result.get("checks"), 48, "Prior USB component checks")
    require([row.get("name") for row in rows] == list(USB_COMPONENT_NAMES),
            "Prior USB component identity/order differs")
    for index, row in enumerate(rows):
        json_fields(row, {"passed": True}, "Prior USB component completion")
        if index < 35:
            require(type(row.get("qemu_returncode")) is int and row["qemu_returncode"] == 0,
                    "Prior USB ordinary process did not complete successfully")
        elif index >= 37:
            require(type(row.get("destination_exit")) is int and row["destination_exit"] == 1,
                    "Prior USB rejected migration did not exit with its expected status")
    legacy = rows[36]
    require(legacy.get("derived_legacy_fixture") is True and
            type(legacy.get("changed_byte_offset")) is int and legacy["changed_byte_offset"] >= 0,
            "Prior USB derived V1 fixture identity differs")
    for name in ("source_migration_sha256", "derived_migration_sha256"):
        require(type(legacy.get(name)) is str and re.fullmatch(r"[0-9a-f]{64}", legacy[name]),
                "Prior USB migration byte identity is missing")
    require(legacy["source_migration_sha256"] != legacy["derived_migration_sha256"],
            "Prior USB derived fixture must differ from its source")
    expected = "".join(json.dumps(row) + "\n" for row in (*rows, result)).encode("ascii")
    require(type(stdout) is bytes and stdout == expected,
            "Prior USB complete stdout differs from all 48 retained checks and final report")
    return {"check_count": 48, "verdict": True, "component_execution_repeated": False,
            "native_kernel_probe_observed": False, "physical_usb_attested": False}



def verify_native_components(qn, qn_stdout, bw, bw_stdout, sources, qn_identity):
    """Read the two same-artifact component receipts; never repeat a QTest."""
    scope = ("physical_hardware_tested", "normal_guest_tested",
             "qcrypto_probe_claimed", "icc_dependency_closed", "cpu_execution_tested")
    json_fields(qn, {"schema": "tb371fc-qce-bam-native-hash-reference-v1",
                    "policy": "QN01", "expected_checks": 40, "all_passed": True,
                    "normal_tcg_paused_admission_tested": True,
                    **{field: False for field in scope}}, "Prior QN01 component")
    checks = qn.get("checks")
    require(type(checks) is list and len(checks) == 40 and
            all(type(row) is dict and type(row.get("name")) is str and
                row.get("passed") is True for row in checks) and
            len({row["name"] for row in checks}) == 40, "Prior QN01 check inventory differs")
    cleanup = qn.get("cleanup")
    require(type(cleanup) is list and len(cleanup) == 54 and
            all(type(row) is dict and type(row.get("exit_code")) is int and
                row["exit_code"] in (0, 1) and
                row.get("expected_exit_code") == row["exit_code"] and
                row.get("actually_waited_and_reaped") is True and
                row.get("forced_terminate") is False and row.get("forced_kill") is False
                for row in cleanup) and
            sum(row["exit_code"] == 0 for row in cleanup) == 36 and
            sum(row["exit_code"] == 1 for row in cleanup) == 18,
            "Prior QN01 owned process outcomes differ")
    require(type(qn.get("migrations")) is list and len(qn["migrations"]) == 14,
            "Prior QN01 migration inventory differs")
    qn_paths = {
        "test": "tb371fc/tests/test_qce_bam_native_hash_reference.py",
        "qs01_helpers": "tb371fc/tests/test_qce_bam_sha256_reference.py",
        "qh01_helpers": "tb371fc/tests/test_qce_bam_hmac_sha256_reference.py",
        "transport": "tb371fc/tests/qce_bam_test_transport.py",
    }
    wanted = {key: sources[path]["sha256"] for key, path in qn_paths.items()}
    require(same_json(qn.get("source_identity"), wanted) and
            same_json(qn.get("source_identity_after"), wanted) and
            same_json(qn.get("launcher_before"), ELF_ID) and
            same_json(qn.get("launcher_after"), ELF_ID), "Prior QN01 ELF/source identity differs")
    # The suite alone is piped to the retained .log. The workflow's later
    # qualification JSON is Actions stdout only; it is not a second log record.
    # Bind the complete original one-line summary and its original report SHA.
    require(type(qn_stdout) is bytes and qn_stdout.endswith(b"\n") and
            len(qn_stdout) <= 1024 * 1024, "Prior QN01 stdout is incomplete")
    lines = qn_stdout.splitlines()
    require(len(lines) == 1, "Prior QN01 complete stdout record count differs")
    # The caller supplies the bound original identity separately; it is not
    # inserted into the retained source report.
    qn_sha = identity_pair(qn_identity)["sha256"]
    first = {"schema": qn["schema"], "policy": "QN01", "all_passed": True, "checks": 40,
             "physical_hardware_tested": False, "normal_guest_tested": False,
             "qcrypto_probe_claimed": False, "icc_dependency_closed": False,
             "report_sha256": qn_sha}
    require(qn_stdout == json.dumps(first, sort_keys=True).encode("utf-8") + b"\n",
            "Prior QN01 original stdout/report association differs")
    bw_names = (
        "normal_tcg_paused_admission", "mutually_exclusive_modes", "real_register_programming",
        "unaccounted_windows_do_not_publish_samples", "reference_input_is_refused",
        "reset_cancels_control_windows", "migrate_active_control_plane",
        "migration_control_to_reference", "migration_reference_to_control",
        "migration_control_to_off", "migration_off_to_control")
    bw_scope = ("guest_cpu_executed", "linux_probe_qualified", "cpu_llcc_traffic_accounted",
                "physical_bandwidth_qualified", "icc_sync_or_l3_floor_qualified", "authored_traffic_input")
    json_fields(bw, {"schema": "tb371fc-bwmon-control-plane-v1", "profile_marker": 2,
                    "expected_checks": 11, "passed": True, "binary_unchanged": True,
                    "source_files_unchanged": True, **{key: False for key in bw_scope}},
                "Prior BWMON control-plane component")
    rows = bw.get("checks")
    require(type(rows) is list and tuple(row.get("name") for row in rows) == bw_names and
            all(row.get("passed") is True and row.get("guest_cpu_executed") is False and
                row.get("authored_traffic_input") is False for row in rows),
            "Prior BWMON control-plane ordered checks differ")
    directions = {"migration_control_to_reference": (2, 1),
                  "migration_reference_to_control": (1, 2),
                  "migration_control_to_off": (2, 0), "migration_off_to_control": (0, 2)}
    for row in rows:
        name = row["name"]
        if name.startswith("migration_") or name == "migrate_active_control_plane":
            rejected = name in directions
            require(type(row.get("source_exit")) is int and row["source_exit"] == 0 and
                    type(row.get("destination_exit")) is int and
                    row["destination_exit"] == int(rejected) and
                    row.get("original_stream_unchanged") is True and
                    identity_pair(row.get("migration"))["bytes"] > 0,
                    "Prior BWMON migration identity or exit differs")
            if rejected:
                require((row.get("source_mode"), row.get("destination_mode")) == directions[name] and
                        row.get("mode_identity_rejected") is True and
                        type(row.get("rejected_vmstate_instance")) is int and
                        row["rejected_vmstate_instance"] >= 0 and
                        type(row.get("rejected_vmstate_section")) is str and
                        re.fullmatch(r"(?:[^'\r\n]+/)?qcom-sm8250-bwmon",
                                     row["rejected_vmstate_section"]) is not None,
                        "Prior BWMON exact mode refusal differs")
            else:
                require(row.get("source_mode") == row.get("destination_mode") == 2 and
                        row.get("both_saved_deadlines_verified") is True,
                        "Prior BWMON saved control deadlines differ")
        else:
            require(type(row.get("qemu_returncode")) is int and
                    row["qemu_returncode"] == int(name == "mutually_exclusive_modes"),
                    "Prior BWMON process outcome differs")
            if name == "normal_tcg_paused_admission":
                require(row.get("qtest_enabled") is False and row.get("paused") is True,
                        "Prior BWMON admission did not remain paused")
            if name == "mutually_exclusive_modes":
                require(row.get("mutual_exclusion_rejected") is True,
                        "Prior BWMON mutual exclusion differs")
    bw_paths = ("hw/misc/qcom-sm8250-bwmon.c", "hw/arm/lenovo-tb371fc.c",
                "tb371fc/tests/test_bwmon_control_plane.py", "tb371fc/tests/test_bwmon_reference.py",
                "tb371fc/tests/test_geni_uart.py", "tb371fc/tests/test_geni_migration.py",
                "tb371fc/tests/test_gpucc_sm8250.py")
    require(same_json(bw.get("qemu_before"), ELF_ID) and same_json(bw.get("qemu_after"), ELF_ID) and
            same_json(bw.get("source_files"), {path: sources[path] for path in bw_paths}) and
            bw.get("primary_source_sha256") ==
            "407095c3eec735375e273c4f42cadab23cf5026a609a3efb86e66bd20e610488",
            "Prior BWMON tested ELF/source identities differ")
    expected_bw = "".join(json.dumps(row) + "\n" for row in [*rows, bw])
    require(type(bw_stdout) is bytes and len(bw_stdout) <= 2 * 1024 * 1024 and
            bw_stdout == expected_bw.encode("utf-8"), "Prior BWMON complete stdout/report differs")
    return {
        "qce": {"policy": "QN01", "checks": 40, "children": 54, "migrations": 14,
                "exit0": 36, "exit1": 18, "verdict": True},
        "bwmon": {"profile_marker": 2, "checks": 11, "verdict": True,
                  "traffic_accounted": False},
        "component_execution_repeated": False, "native_kernel_probe_observed": False,
        "physical_hardware_tested": False, "qemu": ELF_ID,
    }


def verify_mdss_component(result, stdout, sources):
    """Rejudge the fixed prior QTest receipt; never execute the component."""
    names = ("no_handoff_hw_unknown", "authored_handoff_ubwc", "owned_children_reaped")
    scopes = ("physical_hardware_tested", "physical_handoff_observed",
              "native_linux_probe_tested", "guest_cpu_executed", "whole_board_qualified",
              "icc_sync_verified", "rendering_tested", "gcc_axi_carrier_qualified")
    json_fields(result, {
        "schema": "tb371fc-dispcc-mdss-mainline-sequence-v1", "passed": True,
        "source_and_binary_unchanged": True, "qemu_elf": ELF_ID, "qemu_elf_after": ELF_ID,
        "linux_primary_commit": "85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e",
        "primary_sha256": {
            "drivers/clk/qcom/dispcc-sm8250.c": "3ca29a9e75955aa707d820f5e67a1b94c34b69f901f4b275d45bab07e8538c56",
            "drivers/clk/qcom/gdsc.c": "8446bd9f49c4e2f1b49dd614b399e25fe0eec532bb92cc0b5fd039041542dee5",
            "drivers/clk/qcom/clk-alpha-pll.c": "d6936e6e7b6d316ecadd893eb0647465a36dbfa1f978829fc822b0adf33ae85c",
            "drivers/clk/qcom/clk-rcg2.c": "fe59dad0a2b5b15503e86e0ea4939258b1969a9da7643f6bf6230be331f9d596",
            "drivers/gpu/drm/msm/msm_mdss.c": "7633343141c618efeeb46abd186d70ee0d487f956f6f7b84186de6a86d9d72e9",
        }, **{key: False for key in scopes}}, "Prior DISPCC/MDSS component")
    wanted = {name: sources["tb371fc/tests/" + name] for name in (
        "test_dispcc_mdss_mainline.py", "test_mdss_ubwc.py", "qce_bam_test_transport.py")}
    require(same_json(result.get("source_files"), wanted),
            "Prior MDSS component source identities differ")
    rows = exact_rows(result.get("checks"), 3, "Prior MDSS checks")
    require(tuple(row.get("name") for row in rows) == names and
            all(row.get("passed") is True for row in rows), "Prior MDSS ordered checks differ")
    stage_names = ("gdsc_initialized_collapsed", "lucid_status_prepared",
                   "software_on_polled", "retain_ff", "hardware_request_selected",
                   "numeric_clocks_enabled", "ubwc_accesses_finished")
    for index, row in enumerate(rows[:2]):
        handoff = bool(index)
        json_fields(row, {"handoff_input_authored": handoff, "parent_fixture_authored": True,
                          "hardware_request_gpio_injected": False, "clock_override_used": False,
                          "child_irq_injected": False, "rejected_reads": 0 if handoff else 5,
                          "rejected_writes": 0 if handoff else 3}, "Prior MDSS fixture scope")
        stages = exact_rows(row.get("stages"), 7, "Prior MDSS source sequence")
        require(tuple(item.get("name") for item in stages) == stage_names,
                "Prior MDSS source-stage order differs")
        times = [integer(item.get("virtual_ns"), 0, 2**63 - 1, "MDSS stage time") for item in stages]
        require(times == sorted(times), "Prior MDSS virtual stage order differs")
        for at, control in ((0, 0x22f001), (1, 0x22f001), (2, 0x22f000),
                            (3, 0x22f800), (4, 0x22f802)):
            json_fields(stages[at].get("gdsc"), {"control": control}, "Prior MDSS GDSC sequence")
        for at in (2, 3):
            json_fields(stages[at].get("gdsc"), {"state-known": True, "powered": True},
                        "Prior MDSS software-ON phase")
        for at in (4, 5, 6):
            json_fields(stages[at].get("gdsc"),
                        {"state-known": handoff, "powered": handoff}, "Prior MDSS HW-control phase")
        final = stages[-1]
        json_fields(final.get("rsc"), {"handoff-profile": index, "request-known": handoff,
                                      "request-on": handoff, "register-accessible": False},
                    "Prior MDSS authored handoff")
        json_fields(final.get("mdss"), {
            "power-known": handoff, "power-on": handoff, "register-accessible": handoff,
            "configuration-matches-sm8250": handoff, "irq-level": False,
            "registers": [0x103e, 2, 1] if handoff else [0, 0, 0]},
            "Prior MDSS actual UBWC readback")
    processes = exact_rows(result.get("processes"), 2, "Prior MDSS owned processes")
    require(tuple(row.get("fixture") for row in processes) == ("no-handoff", "authored-handoff"),
            "Prior MDSS process identities differ")
    for row in processes:
        json_fields(row, {"actually_waited_and_reaped": True, "exit_code": 0, "expected_exit_code": 0,
                          "quit_sent": True, "quit_acknowledged": True, "quit_error": None,
                          "forced_terminate": False, "forced_kill": False,
                          "signals_to_preexisting_processes": False,
                          "unexpected_qtest_drain_lines": [], "irq_events": []}, "Prior MDSS cleanup")
        waits = row.get("wait_calls")
        require(type(waits) is list and bool(waits) and all(
            type(item) is dict and item.get("called") == "Popen.wait" and
            type(item.get("returned_exit_code")) is int and item["returned_exit_code"] == 0
            for item in waits), "Prior MDSS actual process wait differs")
        json_fields(row.get("counters"), {"qom_set": 0}, "Prior MDSS input policy")
        drains = row.get("drains")
        require(type(drains) is dict and set(drains) == {"qmp", "qtest"},
                "Prior MDSS drain inventory differs")
        for channel in drains.values():
            require(type(channel) is dict and not channel.get("not_opened") and
                    channel.get("error") is None and channel.get("terminal") == "eof",
                    "Prior MDSS process EOF differs")
    # Only the test summary is inside tee. Later workflow qualification output
    # is not a second line in this retained stdout member.
    require(type(stdout) is bytes and len(stdout) <= 65536 and stdout.endswith(b"\n"),
            "Prior MDSS original stdout is incomplete")
    summary = json.loads(stdout)
    require(type(summary) is dict and type(summary.get("result")) is str,
            "Prior MDSS summary shape differs")
    destination = PurePosixPath(summary["result"])
    require(destination.is_absolute() and ".." not in destination.parts and
            destination.name == "result.json" and destination.parent.name == "dispcc-mdss-mainline",
            "Prior MDSS original result path differs")
    expected = {"passed": True, "checks": 3, "result": summary["result"]}
    require(stdout == json.dumps(expected, sort_keys=True).encode("utf-8") + b"\n",
            "Prior MDSS complete canonical stdout differs")
    return {"checks": 3, "processes": 2, "stages_per_process": 7, "verdict": True,
            "component_execution_repeated": False, "native_kernel_probe_observed": False,
            "authored_handoff_only": True, "physical_hardware_tested": False, "qemu": ELF_ID}


def prepare(args, report):
    native_mdss = getattr(args, "native_mdss", False)
    native_venus = getattr(args, "native_venus", False)
    l3_icc_trace_window = getattr(args, "l3_icc_trace_window", False)
    l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus)
    native_venus_firmware_inputs = getattr(args, "native_venus_firmware_inputs", False)
    native_venus_firmware_directory = getattr(args, "native_venus_firmware_directory", None)
    firmware_selection = native_venus_firmware_selection(
        args.output, native_venus_firmware_inputs, native_venus_firmware_directory,
        native_venus=native_venus)
    native_venus_options(native_venus, native_mdss=native_mdss)
    require(type(native_mdss) is bool, "MDSS prepare selector must be boolean")
    native_videocc = getattr(args, "native_videocc", False)
    videocc_options = native_videocc_options(native_videocc, native_mdss=native_mdss)
    diagnostic = getattr(args, "l3_icc_diagnostic_inputs", False)
    memory_inputs = getattr(args, "l3_icc_memory_snapshot_inputs", False)
    cohort = selected_bundle_cohort(native_venus=native_venus,
                                    l3_icc_memory_snapshot_inputs=memory_inputs)
    memory_extract = getattr(args, "l3_icc_memory_snapshot_extract", False)
    l3_icc_input_options(diagnostic, memory_inputs, native_mdss=native_mdss)
    l3_icc_memory_extract_options(memory_extract, memory_inputs=memory_inputs, native_mdss=native_mdss)
    require(not native_venus or (native_videocc is True and memory_inputs is True and
                                memory_extract is True and diagnostic is False),
            "Native Venus requires VIDEOCC and memory extraction without printk inputs")
    native_word = getattr(args, "native_qfprom_word_reference", None)
    word_options = native_qfprom_word_options(native_word, native_mdss=native_mdss)
    word_sources = read_native_qfprom_word_sources(args.qemu_source) if word_options else None
    videocc_sources = read_native_videocc_sources(args.qemu_source) if videocc_options else None
    out = args.output
    out.mkdir(parents=True, exist_ok=False)
    (out / "component").mkdir()
    report["sources"] = source_snapshot(args)
    report["archive"] = {"path": str(args.archive), **identity(args.archive)}
    require(identity_pair(report["archive"]) == ZIP_ID, "QEMU artifact ZIP identity differs")
    metadata, run = read_json(args.metadata), read_json(args.run_metadata)
    public_repository(read_json(args.repository_metadata), "cyjin-yl/qemu-tb371fc")
    qualified_artifact(metadata, run, "cyjin-yl/qemu-tb371fc", QEMU_COMMIT,
                       RUN_ID, ARTIFACT_ID, ZIP_ID,
                       "tb371fc-public-gates-" + QEMU_COMMIT, "push")
    write_json(out / "artifact-metadata.json", metadata)
    write_json(out / "source-workflow-run.json", run)

    # Construct the exact original plan and invoke its data judge only.
    # run_case(), QTest, model builds and component subprocesses are never called.
    scripts = args.qemu_source / "tb371fc/scripts"
    sys.path.insert(0, str(scripts))
    module = import_pinned_module("cpufreq_prior_ci_judge", scripts / "ci_device_tests.py")
    cases = module.plan(SimpleNamespace(qemu=out / "qemu-system-aarch64",
                                      build_dir=out / "unused-build", suite="components", kernel=None),
                        out / "unused-plan")
    require(len(cases) == 112 and len({case.name for case in cases}) == 112,
            "Pinned public component plan differs")
    require([(case.name, index) for index, case in enumerate(cases)
             if case.name in {item[0] for item in COMPONENTS}] ==
            [(name, index) for name, index, _, _ in COMPONENTS],
            "TSENS, CPUFreq and devfreq are not the three adjacent qualified cases")
    extraction = {
        "qemu-build/qemu-system-aarch64": ("qemu-system-aarch64", ELF_ID["bytes"]),
        "tb371fc-results/components/result.json": ("component/all-components.json", 4 * 1024 * 1024),
        "tb371fc-results/usb-reference/result.json": ("component/usb-reference/result.json", 128 * 1024),
        "tb371fc-results/usb-reference.log": ("component/usb-reference/stdout.log", 256 * 1024),
        "tb371fc-results/qce-bam-native-hash/qce-bam-native-hash.json":
            ("component/native-qce/result.json", 4 * 1024 * 1024),
        "tb371fc-results/qce-bam-native-hash.log":
            ("component/native-qce/stdout.log", 1024 * 1024),
        "tb371fc-results/bwmon-control-plane/result.json":
            ("component/native-bwmon/result.json", 2 * 1024 * 1024),
        "tb371fc-results/bwmon-control-plane.log":
            ("component/native-bwmon/stdout.log", 2 * 1024 * 1024),
    }
    if native_mdss:
        extraction.update({
            "tb371fc-results/dispcc-mdss-mainline/result.json":
                ("component/native-mdss/result.json", 2 * 1024 * 1024),
            "tb371fc-results/dispcc-mdss-mainline.log":
                ("component/native-mdss/stdout.log", 65536),
        })
        (out / "component/native-mdss").mkdir()
    for name, index, count, source in COMPONENTS:
        (out / "component" / name).mkdir()
        prefix = f"tb371fc-results/components/{index:02d}-{name}/"
        for member, leaf, cap in (
                ("case.json", "case.json", 1024 * 1024),
                ("stdout.log", "stdout.log", 4 * 1024 * 1024),
                ("stderr.log", "stderr.log", 1024 * 1024),
                ("fixtures/data/result.json", "result.json", 4 * 1024 * 1024)):
            extraction[prefix + member] = (f"component/{name}/{leaf}", cap)
    (out / "component/usb-reference").mkdir()
    (out / "component/native-qce").mkdir()
    (out / "component/native-bwmon").mkdir()
    report["selected_members"] = []
    with zipfile.ZipFile(args.archive) as archive:
        require(len({item.filename for item in archive.infolist()}) == len(archive.infolist()),
                "Duplicate QEMU artifact ZIP member")
        for member, (relative, cap) in extraction.items():
            raw = selected_member(archive, member, cap)
            with (out / relative).open("xb") as stream:
                stream.write(raw)
            report["selected_members"].append({"member": member, "output": relative, **raw_identity(raw)})
    elf = out / "qemu-system-aarch64"
    require(identity(elf) == ELF_ID, "Selected tested ELF differs")
    with elf.open("rb") as stream:
        header = stream.read(20)
    require(header[:6] == b"\x7fELF\x02\x01" and struct.unpack_from("<H", header, 18)[0] == 62,
            "Selected QEMU is not an x86_64 ELF")
    elf.chmod(0o500)
    global_result = read_json(out / "component/all-components.json")
    json_fields(global_result, {
        "suite": "components", "source_commit": QEMU_COMMIT, "source_dirty": False,
        "runner_sha256": QEMU_FILES["tb371fc/scripts/ci_device_tests.py"],
        "qemu_sha256": ELF_ID["sha256"], "qemu_unchanged": True,
        "passed": True, "expected_gates": 112, "passed_gates": 112,
    }, "Prior component aggregate binding")
    gates = global_result.get("gates")
    require(type(gates) is list and len(gates) == 112 and all(type(row) is dict for row in gates) and
            [row.get("name") for row in gates] == [case.name for case in cases],
            "Prior component identity/order differs")
    for row in gates:
        json_fields(row, {"passed": True, "exit_code": 0}, "Prior gate completion")
        require(row.get("timed_out", False) is False, "Prior gate timed out")
    report["component_verification"] = {}
    report["prior_components"] = {}
    for name, index, count, source in COMPONENTS:
        directory = out / "component" / name
        original = read_json(directory / "case.json")
        require(same_json(original, gates[index]), "Selected case differs from its original aggregate")
        result = read_json(directory / "result.json")
        stdout = read_json(directory / "stdout.log")
        for leaf in ("stdout.log", "stderr.log"):
            require(original.get("log_sha256", {}).get(leaf) == identity(directory / leaf)["sha256"],
                    "Original component output hash differs")
        if name == "devfreq-qcom-fw-reference":
            json_fields(result, {"qemu_sha256_before": ELF_ID["sha256"],
                                 "qemu_sha256_after": ELF_ID["sha256"],
                                 "test_sha256": QEMU_FILES[source], "binary_unchanged": True},
                        "DF20 result/script/ELF")
            json_fields(stdout, {"passed": True, "checks": 20, "migrations": 2,
                                 "rejected_migrations": 2, "corrupted_stream_rejections": 2},
                        "DF20 summary stdout")
            command = original.get("command")
            fixture = original.get("fixture")
            require(type(command) is list and all(type(x) is str for x in command) and
                    command.count("--out") == 1 and type(fixture) is str,
                    "DF20 original command/fixture is incomplete")
            position = command.index("--out")
            require(position + 1 < len(command) and
                    command[position + 1] == str(PurePosixPath(fixture) / "data") and
                    type(stdout.get("result")) is str and
                    stdout["result"] == str(PurePosixPath(command[position + 1]) / "result.json"),
                    "DF20 summary result differs from its original fixture path")
        else:
            require(same_json(result, stdout), "Full component result/output differs")
            json_fields(result, {"qemu_sha256": ELF_ID["sha256"],
                                 "script_sha256": QEMU_FILES[source]}, "Component result/script/ELF")
        judged = module.judge(replace(cases[index], result=str(directory / "result.json")),
                              directory / "stdout.log")
        require(same_json(judged, original.get("verified")) and
                type(judged.get("check_count")) is int and judged["check_count"] == count,
                "Original component judge differs from the successful retained case")
        report["component_verification"][name] = judged
        report["prior_components"][name] = {
            "index": index, "checks": result["checks"],
            "migration_lengths": {key: len(result[key]) for key in cases[index].expected_lengths},
        }

    report["usb_component_verification"] = verify_usb_component(
        read_json(out / "component/usb-reference/result.json"),
        regular_read(out / "component/usb-reference/stdout.log", 256 * 1024))
    qn_path = out / "component/native-qce/result.json"
    report["native_component_verification"] = verify_native_components(
        read_json(qn_path), regular_read(out / "component/native-qce/stdout.log", 1024 * 1024),
        read_json(out / "component/native-bwmon/result.json"),
        regular_read(out / "component/native-bwmon/stdout.log", 2 * 1024 * 1024),
        report["sources"]["qemu"]["files"], identity(qn_path))
    if native_mdss:
        report["mdss_component_verification"] = verify_mdss_component(
            read_json(out / "component/native-mdss/result.json"),
            regular_read(out / "component/native-mdss/stdout.log", 65536),
            report["sources"]["qemu"]["files"])
    prepare_bundle(args, out, report, native_mdss=native_mdss, l3_icc_diagnostic_inputs=diagnostic,
                                    l3_icc_memory_snapshot_inputs=memory_inputs,
                                    l3_icc_memory_snapshot_extract=memory_extract, native_videocc=native_videocc, **native_venus_options(native_venus, native_mdss=native_mdss),
        native_venus_firmware_inputs=native_venus_firmware_inputs,
        native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus))
    if word_options:
        word_module = import_pinned_module("cpufreq_qfprom_prepare_consumer",
                                          args.linux_repo / LINUX_PREFIX / "mm8013_ktz_consumer.py")
        report["native_qfprom_word_reference"] = reviewed_native_qfprom_word_configuration(
            word_module, native_word, native_mdss=native_mdss)
        report["native_qfprom_word_reference_sources"] = {
            relative: value["identity"] for relative, value in word_sources.items()}
    if videocc_options:
        report["native_videocc_sources"] = {
            relative: value["identity"] for relative, value in videocc_sources.items()}
    contract = {
        "schema": "tb371fc-qemu-artifact-contract-v1", "repository": "cyjin-yl/qemu-tb371fc",
        "source_commit": QEMU_COMMIT, "source_tree": QEMU_TREE,
        "qemu_bytes": ELF_ID["bytes"], "qemu_sha256": ELF_ID["sha256"],
        "board_sha256": QEMU_FILES["hw/arm/lenovo-tb371fc.c"],
        "model_only_sha256": QEMU_FILES["tb371fc/scripts/model_only.py"],
    }
    write_json(out / "qemu-artifact-contract.json", contract)
    report["contract"] = identity(out / "qemu-artifact-contract.json")
    report["qemu"] = ELF_ID
    report["component_execution_repeated"] = False
    report["guest_executed"] = False
    require(identity(args.archive) == ZIP_ID and identity(args.bundle_archive) == cohort["zip"],
            "An original artifact ZIP changed during preparation")
    if word_options:
        require(same_json(read_native_qfprom_word_sources(args.qemu_source), word_sources),
                "QFPROM sources changed during preparation")
        report["native_qfprom_word_reference_retention"] = {"verified": True, "source_count": 4}
    if videocc_options:
        require(same_json(read_native_videocc_sources(args.qemu_source), videocc_sources),
                "VIDEOCC sources changed during preparation")
        report["native_videocc_retention"] = {"verified": True, "source_count": 6}
    if memory_extract:
        require(same_json(source_snapshot(args), report["sources"]),
                "L3 memory sources changed during preparation")
    verify_json_snapshots()
    report["passed"] = True


def exact_rows(value, count, label):
    require(type(value) is list and len(value) == count and all(type(row) is dict for row in value),
            label + " row count/type differs")
    return value


def integer(value, minimum, maximum, label):
    require(type(value) is int and minimum <= value <= maximum, label + " integer differs")
    return value


def observation(raw):
    return {**raw_identity(raw),
            "line_count": raw.count(b"\n") + int(bool(raw) and not raw.endswith(b"\n")),
            "ends_with_newline": raw.endswith(b"\n"), "max_bytes": 64 * 1024 * 1024}


def bundle_snapshot(directory, *, native_qce_bwmon=False, native_mdss=False, native_venus=False):
    require(type(native_qce_bwmon) is bool, "Native inventory selector must be a boolean")
    require(type(native_mdss) is bool and (not native_mdss or native_qce_bwmon),
            "MDSS inventory requires the explicit native mode")
    native_venus_options(native_venus, native_mdss=native_mdss)
    expected_modules = VENUS_MODULES if native_venus else MDSS_MODULES if native_mdss else NATIVE_MODULES if native_qce_bwmon else MODULES
    expected_public = VENUS_PUBLIC_LEAVES if native_venus else MDSS_PUBLIC_LEAVES if native_mdss else NATIVE_PUBLIC_LEAVES if native_qce_bwmon else PUBLIC_LEAVES
    expected_leaves = VENUS_BUNDLE_LEAVES if native_venus else MDSS_BUNDLE_LEAVES if native_mdss else NATIVE_BUNDLE_LEAVES if native_qce_bwmon else BUNDLE_LEAVES
    directory = Path(directory)
    require(not directory.is_symlink() and directory.is_dir(), "ICC directory is not direct")
    require({path.name for path in directory.iterdir()} ==
            (expected_public - {"modules/" + name for name in expected_modules}) | {"bundle.json", "modules"},
            "ICC top-level inventory changed")
    modules = directory / "modules"
    require(not modules.is_symlink() and modules.is_dir() and
            {path.name for path in modules.iterdir()} == set(expected_modules), "ICC module inventory changed")
    result = {}
    for name in sorted(expected_leaves):
        path = directory / name
        require(stat.S_IMODE(path.stat(follow_symlinks=False).st_mode) == 0o644,
                "Retained public ICC leaf mode changed")
        result[name] = identity(path)
    return result


def verify_cpu_result(serial, trace, serial_identity, trace_identity):
    # This is a finite handoff check of the original consumer's result. It does
    # not copy its raw parser or substitute a second trace for any domain.
    json_fields(serial, {"provenance": "synthetic", "records": 55,
                         "transition_count": 6, "feedback_count": 18,
                         "physical_dvfs_verified": False, "icc_delivery_requires_same_trace": True,
                         "reset_suspend_or_lmh_irq_verified": False}, "CPUFreq result")
    json_fields(trace, {"provenance": "synthetic", "cpu_probe_lut_reads": 30,
                        "l3_probe_lut_reads": 5, "selected_transition_count": 6,
                        "shutdown_line": trace_identity["line_count"],
                        "ddr_traffic_verified": False, "effective_l3_clock_verified": False,
                        "physical_dvfs_verified": False, "lmh_irq_delivery_verified": False}, "CPUFreq trace")
    policies = exact_rows(serial.get("policies"), 3, "CPUFreq policies")
    for domain, row in enumerate(policies):
        json_fields(row, {"domain": domain, "policy": (0, 4, 7)[domain],
                          "mask": (0x0f, 0x70, 0x80)[domain], "frequency_khz": list(CPU_KHZ[domain])},
                    "CPUFreq policy")
    providers = exact_rows(serial.get("providers"), 2, "CPUFreq providers")
    require([row.get("role") for row in providers] == ["cpufreq", "l3"] and
            providers[0].get("path") != providers[1].get("path"), "CPUFreq provider identity differs")
    prepared = exact_rows(serial.get("prepared"), 3, "CPUFreq prepared states")
    transitions = exact_rows(serial.get("transitions"), 6, "CPUFreq transitions")
    selected = exact_rows(trace.get("selected"), 6, "CPUFreq selected trace requests")
    previous_end = 0
    for domain, row in enumerate(prepared):
        json_fields(row, {"domain": domain, "actual_khz": CPU_KHZ[domain][0]}, "CPUFreq prepared state")
        start = integer(row.get("started_ns"), previous_end, (1 << 64) - 1, "CPUFreq prepared start")
        previous_end = integer(row.get("completed_ns"), start, start + 3000000000, "CPUFreq prepared end")
        integer(row.get("polls"), 1, 201, "CPUFreq prepared polls")
    for seq, ((domain, index), row, traced) in enumerate(zip(CPU_SEQUENCE, transitions, selected)):
        expected = {"seq": seq, "domain": domain, "index": index}
        json_fields(row, {**expected, "khz": CPU_KHZ[domain][index]}, "CPUFreq transition")
        json_fields(traced, {**expected, "l3_index": CPU_L3_INDICES[seq]}, "CPUFreq selected trace")
        start = integer(row.get("started_ns"), previous_end, (1 << 64) - 1, "CPUFreq transition start")
        previous_end = integer(row.get("completed_ns"), start, start + 3000000000, "CPUFreq transition end")
        integer(row.get("polls"), 1, 201, "CPUFreq transition polls")
        begin = integer(row.get("begin_line"), 1, serial_identity["line_count"], "CPUFreq begin line")
        completion = integer(row.get("completion_line"), begin + 1, serial_identity["line_count"],
                             "CPUFreq completion line")
        feedback = exact_rows(row.get("feedback"), 3, "CPUFreq serial feedback")
        domain_state = exact_rows(traced.get("domain_state_feedback"), 3, "CPUFreq DOMAIN_STATE feedback")
        request_line = integer(traced.get("request_line"), 1, trace_identity["line_count"],
                               "CPUFreq request line")
        end = integer(traced.get("end_exclusive"), request_line + 1, trace_identity["line_count"],
                      "CPUFreq trace interval end")
        if seq < 5:
            require(end == selected[seq + 1].get("request_line"), "CPUFreq trace intervals are discontinuous")
        else:
            require(end == trace_identity["line_count"], "CPUFreq final request does not reach shutdown")
        votes = traced.get("l3_vote_lines")
        require(type(votes) is list and votes and all(type(v) is int for v in votes) and
                votes == sorted(set(votes)) and request_line < votes[0] <= votes[-1] < end,
                "CPUFreq selected L3 vote lines differ")
        peak = (19660800, 19660800, 26419200, 19660800, 29491200, 19660800)[seq]
        json_fields(traced, {"peak_kBps": peak, "l3_requested_hz": peak * 1000 // 32},
                    "CPUFreq selected L3 request")
        for peer, (observed, state) in enumerate(zip(feedback, domain_state)):
            khz = CPU_KHZ[peer][index if peer == domain else 0]
            json_fields(observed, {"domain": peer, "actual_khz": khz}, "CPUFreq peer feedback")
            integer(observed.get("serial_line"), completion + 1, serial_identity["line_count"],
                    "CPUFreq feedback serial line")
            json_fields(state, {"domain": peer, "lval": khz // 19200}, "CPUFreq DOMAIN_STATE")
            first = integer(state.get("first_line"), votes[-1] + 1, end - 1, "CPUFreq first feedback line")
            last = integer(state.get("last_line"), first, end - 1, "CPUFreq last feedback line")
            integer(state.get("reads"), 1, last - first + 1, "CPUFreq feedback reads")
    integer(serial.get("complete_line"), transitions[-1]["completion_line"] + 1,
            serial_identity["line_count"], "CPUFreq complete line")
    # Prefix ICC sync-floor writes remain separately reported; they are not
    # selected-transition evidence and are not required to be absent.
    for key in ("unselected_request_count", "unselected_l3_write_count", "counter_reads"):
        integer(trace.get(key), 0, trace_identity["line_count"], "CPUFreq " + key)
    indices = trace.get("unselected_l3_indices")
    require(type(indices) is list and all(type(value) is int and 0 <= value <= 3 for value in indices) and
            indices == sorted(set(indices)), "CPUFreq unselected L3 indices differ")
    counts = trace.get("domain_state_reads")
    require(type(counts) is list and len(counts) == 3 and
            all(type(value) is int and value > 0 for value in counts), "CPUFreq domain read totals differ")


def read_usb_model_input_observation(path):
    """Reopen a current named input; never infer an already-closed runtime fd."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(fd)
        require(stat.S_ISREG(before.st_mode) and before.st_size == USB_MODEL_INPUT_ID["bytes"],
                "USB model input must be one direct 256-byte regular file")
        raw = os.read(fd, USB_MODEL_INPUT_ID["bytes"] + 1)
        require(same_json(raw_identity(raw), USB_MODEL_INPUT_ID),
                "USB model input is not the fixed public 256-byte fixture")
        require(stable_stat(before) == stable_stat(os.fstat(fd)) ==
                stable_stat(Path(path).stat(follow_symlinks=False)),
                "USB model input changed during the finish read")
        return {"identity": raw_identity(raw), "finish_stat": list(stable_stat(before))}
    finally:
        os.close(fd)


L3_TRACE_WINDOW_FIELDS = (
    "l3_icc_trace_window_configuration", "l3_icc_trace_window_init",
    "l3_icc_trace_window_capture", "l3_icc_trace_window_result",
)
L3_TRACE_WINDOW_SOURCES = {
    "mm8013_ktz_consumer_init.c": {
        "bytes": 191091, "sha256": "500ec9aa0d8e9170822eded74b21de82f8f689826e51e90b4eecf05df73ec90e"},
    "l3_icc_trace_window.py": {
        "bytes": 30865, "sha256": "4f4e4cc2981ec25ec074ae733a3af68e1dc866371050d47ab4fc3b938cd5c1cf"},
}
L3_TRACE_WINDOW_OUTPUTS = {
    "l3-icc-trace-window.wire": 128 * 1024,
    "l3-icc-trace-window.txt": 16 * 1024,
}
L3_TRACE_WINDOW_REPORT_MAX = 128 * 1024
L3_TRACE_KERNEL_CONFIG_FIELD = "l3_icc_trace_window_kernel_configuration"
L3_TRACE_KERNEL_CONFIG_MAX = 16 * 1024
L3_TRACE_KERNEL_CONFIG_KEYS = (
    "CONFIG_TRACING", "CONFIG_FTRACE",
    "CONFIG_ENABLE_DEFAULT_TRACERS", "CONFIG_GENERIC_TRACER",
    "CONFIG_EVENT_TRACING", "CONFIG_TRACEPOINTS",
    "CONFIG_NOP_TRACER", "CONFIG_RING_BUFFER",
    "CONFIG_TRACE_CLOCK", "CONFIG_CONTEXT_SWITCH_TRACER",
    "CONFIG_TRACING_SUPPORT", "CONFIG_TRACE_IRQFLAGS_SUPPORT",
    "CONFIG_STACKTRACE_SUPPORT", "CONFIG_STACKTRACE",
    "CONFIG_IRQ_WORK", "CONFIG_BINARY_PRINTF",
    "CONFIG_GLOB", "CONFIG_NEED_TASKS_RCU",
    "CONFIG_TASKS_RCU", "CONFIG_TASKS_RCU_GENERIC",
    "CONFIG_PREEMPTION", "CONFIG_PREEMPT_AUTO",
    "CONFIG_INTERCONNECT", "CONFIG_INTERCONNECT_QCOM",
    "CONFIG_INTERCONNECT_QCOM_OSM_L3", "CONFIG_ARM_QCOM_CPUFREQ_HW",
    "CONFIG_FUNCTION_TRACER", "CONFIG_FUNCTION_GRAPH_TRACER",
    "CONFIG_DYNAMIC_FTRACE", "CONFIG_FTRACE_MCOUNT_RECORD",
    "CONFIG_STACK_TRACER", "CONFIG_FTRACE_SYSCALLS",
    "CONFIG_KPROBE_EVENTS", "CONFIG_UPROBE_EVENTS",
    "CONFIG_BPF_EVENTS", "CONFIG_KPROBES",
    "CONFIG_HAVE_REGS_AND_STACK_ACCESS_API", "CONFIG_PERF_EVENTS",
    "CONFIG_MMU", "CONFIG_ARCH_SUPPORTS_UPROBES",
    "CONFIG_BPF_SYSCALL", "CONFIG_UPROBES",
)
L3_TRACE_WINDOW_FALSE_FIELDS = (
    "qualified", "runtime_qualified", "physical_qualified", "icc_causality_proven",
    "icc_global_synced_observed", "provider_sync_callback_proven", "qemu_mmio_time_associated",
    "strict_l3_qualified", "firmware_loading_qualified", "native_probe_qualified",
    "path_pointer_identity_observed", "atomic_snapshot",
)
L3_TRACE_WINDOW_STAT_FIELDS = {
    "st_dev", "st_ino", "st_mode", "st_nlink", "st_size", "st_mtime_ns", "st_ctime_ns",
}


def l3_icc_trace_window_options(enabled, *, native_venus=False):
    require(type(enabled) is bool and type(native_venus) is bool,
            "L3 ICC trace-window selectors must be explicit booleans")
    require(not enabled or native_venus is True,
            "L3 ICC trace-window requires the complete native Venus selection")
    return {"l3_icc_trace_window": True} if enabled else {}


def reviewed_l3_icc_trace_window_configuration(module, enabled, *, native_venus=False):
    options = l3_icc_trace_window_options(enabled, native_venus=native_venus)
    if not options:
        return None
    expected = {
        "schema": "tb371fc-l3-icc-trace-window-configuration-v1",
        "compile_definition": "CONSUMER_L3_ICC_TRACE_WINDOW=1",
        "source_identities": L3_TRACE_WINDOW_SOURCES,
        "module_count": 32, "prepare_windows": 3, "transition_windows": 6, "markers": 18,
        "trace_clock": "global", "timestamp_unit": "rounded-microseconds",
        "trace_bytes_limit": 16 * 1024, "trace_lines_limit": 512,
        "wire_bytes_limit": 128 * 1024, "wire_records_limit": 224,
        "raw_capture_bytes_limit": 44 * 1024, "report_bytes_limit": 128 * 1024,
        "wire_name": "l3-icc-trace-window.wire", "trace_name": "l3-icc-trace-window.txt",
        "original_normal_serial_only": True, "additional_launch_fds": 0,
        "kernel_event_availability_proven": False, "qualified": False,
        "icc_causality_proven": False, "strict_l3_qualified": False,
        "qemu_mmio_time_associated": False, "physical_or_guest_qualification": False,
    }
    actual = module.l3_icc_trace_window_configuration(True, PROFILE, native_venus=True)
    require(same_json(actual, expected), "Reviewed L3 ICC trace-window configuration differs")
    return actual


def l3_icc_trace_window_kernel_configuration(module, raw):
    """Project already admitted N32 config bytes; never infer event availability."""
    require(type(raw) is bytes and same_json(raw_identity(raw), VENUS_PUBLIC_PINS["config"]),
            "L3 ICC trace-window kernel config differs from the fixed public pin")
    values, _ = module.hash_bundle_config_values(raw)
    fields = {name: {"present": name in values, "value": values.get(name),
                     "explicit_disabled": name in values and values[name] == "n"}
              for name in L3_TRACE_KERNEL_CONFIG_KEYS}
    require(all(row["value"] in (None, "n", "m", "y") for row in fields.values()),
            "L3 ICC trace-window kernel config contains a non-boolean/tristate value")
    result = {
        "schema": "tb371fc-l3-icc-trace-kernel-configuration-v1",
        "config_identity": raw_identity(raw), "fields": fields,
        "configuration_changed": False, "kernel_event_availability_proven": False,
        "runtime_qualified": False, "strict_l3_qualified": False, "qualified": False,
    }
    encoded = (json.dumps({L3_TRACE_KERNEL_CONFIG_FIELD: result}, indent=2, sort_keys=True,
                          ensure_ascii=True, allow_nan=False) + "\n").encode("ascii")
    require(len(encoded) <= L3_TRACE_KERNEL_CONFIG_MAX,
            "L3 ICC trace-window kernel config projection exceeds 16 KiB")
    return result


def _l3_icc_trace_window_capture_shape(capture):
    require(type(capture) is dict and set(capture) == {"identity", "stat"} and
            type(capture["stat"]) is dict and set(capture["stat"]) == L3_TRACE_WINDOW_STAT_FIELDS and
            all(type(value) is int for value in capture["stat"].values()) and
            capture["stat"]["st_nlink"] == 1 and stat.S_ISREG(capture["stat"]["st_mode"]) and
            same_json(capture["identity"], identity_pair(capture["identity"])) and
            capture["stat"]["st_size"] == capture["identity"]["bytes"],
            "L3 ICC trace-window initial capture type, fields or links differ")


def verify_l3_icc_trace_window_inputs(module, out, before, build, launch, run, *,
                                       l3_icc_trace_window=False, native_venus=False):
    """Recheck selection and five original named roles, without a runtime verdict."""
    config = reviewed_l3_icc_trace_window_configuration(
        module, l3_icc_trace_window, native_venus=native_venus)
    records = (("prepare", before), ("build", build), ("launch", launch), ("run", run))
    if config is None:
        for _, record in records:
            if type(record) is dict:
                require(not any(name in record for name in (*L3_TRACE_WINDOW_FIELDS, L3_TRACE_KERNEL_CONFIG_FIELD)),
                        "L3 ICC trace-window fields require their explicit selector")
        return None
    for label, record in records:
        require(type(record) is dict and same_json(record.get(L3_TRACE_WINDOW_FIELDS[0]), config),
                "L3 ICC trace-window " + label + " selection differs")
    require(not any(name in before for name in L3_TRACE_WINDOW_FIELDS[1:]) and
            not any(name in build for name in L3_TRACE_WINDOW_FIELDS[2:]) and
            L3_TRACE_WINDOW_FIELDS[3] not in launch,
            "L3 ICC trace-window phase contains a later observation")
    require(same_json(module.bind_l3_icc_trace_window(
        True, PROFILE, build, out / "inputs", native_venus=True), config),
        "L3 ICC trace-window actual compile binding differs")
    capture = module.l3_icc_trace_window_capture(out / "inputs", build)
    required = {str(module.HERE / name) for name in L3_TRACE_WINDOW_SOURCES}
    required |= {str(out / "inputs" / name) for name in ("init", "build.json", "initramfs.cpio.gz")}
    require(type(capture) is dict and set(capture) == required,
            "L3 ICC trace-window five-role input inventory differs")
    for value in capture.values():
        _l3_icc_trace_window_capture_shape(value)
    source_map = before["sources"]["linux"]["files"]
    for name, wanted in L3_TRACE_WINDOW_SOURCES.items():
        require(same_json(source_map.get(LINUX_PREFIX + name), wanted) and
                same_json(capture[str(module.HERE / name)]["identity"], wanted),
                "L3 ICC trace-window source differs from the fixed selected inventory")
    init = capture[str(out / "inputs/init")]["identity"]
    selected = capture[str(out / "inputs/initramfs.cpio.gz")]["identity"]
    for label, record in records[1:]:
        require(same_json(record.get(L3_TRACE_WINDOW_FIELDS[1]), init) and
                same_json(record.get("artifacts", {}).get("initramfs.cpio.gz"), selected),
                "L3 ICC trace-window " + label + " actual init or selected archive differs")
    for label, record in records[2:]:
        require(same_json(record.get(L3_TRACE_WINDOW_FIELDS[2]), capture),
                "L3 ICC trace-window " + label + " original input capture differs")
    module.verify_l3_icc_trace_window_capture(capture, artifacts=out / "inputs", build_record=build)
    result = {"configuration": config, "init": init, "selected_archive": selected, "capture": capture}
    require(len((json.dumps(result, indent=2, sort_keys=True, ensure_ascii=True, allow_nan=False) +
                 "\n").encode("ascii")) <= 16 * 1024,
            "L3 ICC trace-window input proof exceeds its finite budget")
    return result


def _l3_icc_trace_window_report_bytes(child):
    raw = (json.dumps({"l3_icc_trace_window": child}, indent=2, sort_keys=True,
                      ensure_ascii=True, allow_nan=False) + "\n").encode("ascii")
    require(len(raw) <= L3_TRACE_WINDOW_REPORT_MAX,
            "L3 ICC trace-window independent pretty report exceeds 128 KiB")
    return raw


def l3_icc_diagnostic_options(enabled, *, native_mdss=False):
    """Select authenticated diagnostic kernel inputs, never a QEMU argument."""
    require(type(enabled) is bool and type(native_mdss) is bool,
            "L3 diagnostic and MDSS selectors must be booleans")
    require(not enabled or native_mdss is True,
            "L3 diagnostic inputs require explicit native MDSS")
    return {"l3_icc_diagnostic_inputs": True} if enabled else {}

def l3_icc_input_options(diagnostic, memory_snapshot, *, native_mdss=False):
    """Keep the old printk input branch and the memory input branch exclusive."""
    old = l3_icc_diagnostic_options(diagnostic, native_mdss=native_mdss)
    require(type(memory_snapshot) is bool and not (diagnostic and memory_snapshot),
            "L3 input selectors must be exclusive booleans")
    require(not memory_snapshot or native_mdss is True,
            "L3 memory inputs require explicit native MDSS")
    return {"l3_icc_memory_snapshot_inputs": True} if memory_snapshot else old


def l3_icc_memory_extract_options(enabled, *, memory_inputs=False, native_mdss=False):
    """Compile/retention choice; never pass it to a bundle, plan or QEMU command."""
    require(type(enabled) is bool and type(memory_inputs) is bool and type(native_mdss) is bool,
            "L3 memory extraction selectors must be booleans")
    require(not enabled or (memory_inputs is True and native_mdss is True),
            "L3 memory extraction requires explicit memory inputs and native MDSS")
    return {"l3_icc_memory_snapshot_extract": True} if enabled else {}


def l3_icc_payload_options(diagnostic, memory_snapshot, extract, *, native_mdss=False):
    return {
        **l3_icc_input_options(diagnostic, memory_snapshot, native_mdss=native_mdss),
        **l3_icc_memory_extract_options(extract, memory_inputs=memory_snapshot, native_mdss=native_mdss),
    }


def reviewed_l3_icc_memory_extract_configuration(module, enabled, *, memory_inputs=False, native_mdss=False):
    l3_icc_memory_extract_options(enabled, memory_inputs=memory_inputs, native_mdss=native_mdss)
    if not enabled:
        return None
    expected = {
        "schema": "tb371fc-l3-icc-memory-extract-configuration-v1",
        "profile": PROFILE, "diagnostic_profile": "icc-l3-floor-memory-snapshot-v1",
        "compile_definition": "CONSUMER_L3_ICC_MEMORY_EXTRACT=1",
        "transport_schema": "tb371fc-l3-memory-hex-transport-v1",
        "transport_marker": "TB371FC_L3_ICC_MEMORY_HEX_V1",
        "source_identities": L3_MEMORY_EXTRACT_SOURCES,
        "snapshot_name": L3_MEMORY_SNAPSHOT_NAME, "snapshot_bytes_limit": 73823,
        "post_complete_transport_only": True, "live_seq0_associated": False,
        "complete_capture_proven": False, "icc_causality_proven": False,
        "physical_or_guest_qualification": False,
    }
    actual = module.l3_icc_memory_extract_configuration(
        enabled, PROFILE, memory_inputs=memory_inputs, native_mdss=native_mdss)
    require(same_json(actual, expected), "Reviewed L3 memory extraction configuration differs")
    return actual


def verify_l3_icc_memory_summary(bundle, manifest, *, native_venus=False):
    """Bind the selected complete memory cohort without replaying a build."""
    require(type(native_venus) is bool, "Native Venus memory selection must be boolean")
    cohort = selected_bundle_cohort(native_venus=native_venus, l3_icc_memory_snapshot_inputs=True)
    expected_manifest = cohort["manifest"]
    expected_profile = VENUS_MODULE_PROFILE if native_venus else MDSS_MODULE_PROFILE
    expected_count = VENUS_MODULE_COUNT if native_venus else 28
    require(type(bundle) is dict and same_json(manifest, expected_manifest) and
            same_json(bundle.get("manifest"), manifest),
            "L3 memory manifest differs from its independently read original")
    json_fields(bundle, {
        "module_profile": expected_profile, "new_signed_module_count": expected_count,
        "producer_commit": cohort["producer_commit"], "producer_tree": cohort["producer_tree"],
        "source_commit": cohort["source_commit"], "kernel_release": BUNDLE_RELEASE,
        "consumer_cryptographic_reverification": False,
        "consumer_dependency_graph_reverification": False,
        "physical_or_guest_qualification": False}, "L3 memory bundle provenance")
    require("l3_icc_diagnostic_inputs" not in bundle, "Printk and memory input declarations cannot mix")
    declaration = bundle.get("l3_icc_memory_snapshot_inputs")
    json_fields(declaration, {
        "schema": "tb371fc-l3-icc-memory-snapshot-inputs-v1",
        "diagnostic_profile": "icc-l3-floor-memory-snapshot-v1",
        "module_profile": expected_profile,
        "producer_contract_base_operations": 43, "producer_contract_total_operations": 44,
        "producer_contract_appended_sequence": 44,
        "producer_source_only_inventory_sha256": cohort["inventory"],
        "consumer_effective_config_reverified": True, "consumer_image_ikconfig_reverified": True,
        **{name: False for name in L3_MEMORY_INPUT_FALSE_FIELDS}},
        "L3 memory effective-input verification and declaration scope")
    require(same_json(declaration.get("producer_source_declarations"), cohort["producer_sources"]),
            "L3 memory complete producer-source group differs")
    trace_events = verify_trace_events_summary(bundle, cohort)
    producer = declaration.get("producer_memory_snapshot")
    json_fields(producer, {
        "schema": "tb371fc-l3-memory-snapshot-inputs-v1",
        "diagnostic_profile": "icc-l3-floor-memory-snapshot-v1",
        "transport": "debugfs-readonly-per-open-committed-prefix", "configuration_phase": "effective",
        "config": cohort["public_pins"]["config"],
        "configuration": {
            "CONFIG_DEBUG_FS": {"present": True, "value": "y"},
            "CONFIG_DEBUG_FS_ALLOW_ALL": {"present": True, "value": "y"},
            "CONFIG_DEBUG_FS_DISALLOW_MOUNT": {"present": True, "value": "n"},
            "CONFIG_DEBUG_FS_ALLOW_NONE": {"present": True, "value": "n"},
        },
        "requested_config_change": False, "file_mode": "0400",
        "relative_debugfs_path": "interconnect/tb371fc_l3_memory_snapshot",
        "runtime_cmdline_checked": False, "debugfs_mount_checked": False,
        "snapshot_capture_observed": False, "consumer_extraction_qualified": False,
        "synchronous_console_cause_proven": False, "physical_or_guest_qualification": False},
        "L3 memory producer declaration is not runtime evidence")
    if native_venus:
        plan = bundle.get("venus_core_declared_module_plan")
        require(type(plan) is dict and
                type(plan.get("selected_module_count")) is int and
                plan["selected_module_count"] == VENUS_MODULE_COUNT and
                type(plan.get("modules")) is list and len(plan["modules"]) == VENUS_MODULE_COUNT and
                {row["filename"] for row in plan["modules"]} == set(VENUS_MODULES),
                "Native Venus memory bundle lost its complete declared selection")
        json_fields(plan, {"schema": "tb371fc-venus-core-declared-module-plan-v1",
                           "module_profile": VENUS_MODULE_PROFILE,
                           "manifest_sha256": manifest["sha256"],
                           "consumer_modinfo_or_depmod_executed": False,
                           "modules_loaded": False, "native_probe_qualified": False,
                           "physical_or_guest_qualification": False},
                    "Native Venus declared plan scope")
        canonical = json.dumps({key: value for key, value in plan.items() if key != "sha256"},
                               sort_keys=True, separators=(",", ":")).encode("ascii")
        require(plan.get("sha256") == hashlib.sha256(canonical).hexdigest(),
                "Native Venus declared plan identity differs")
        json_fields(bundle.get("venus_core_inputs"), {
            "module_profile": VENUS_MODULE_PROFILE, "requested_module_count": VENUS_MODULE_COUNT,
            "consumer_config_builtin_reverified": True, "consumer_declared_graph_consistency_checked": True,
            "consumer_installed_tree_retention_reperformed": False,
            "consumer_cryptographic_reverification": False, "consumer_modinfo_or_depmod_executed": False,
            "external_firmware_input_added": False},
            "Native Venus public input review")
        return {
            "declaration": declaration, "manifest": manifest,
            "venus_declared_module_plan_sha256": plan["sha256"], "selected_module_count": VENUS_MODULE_COUNT,
            "trace_events_input_verification": trace_events,
            "input_review_scope": {name: False for name in L3_MEMORY_INPUT_SCOPE_FALSE_FIELDS},
        }
    plan = bundle.get("msm_module_plan")
    require(type(plan) is dict and plan.get("sha256") == L3_MEMORY_MSM_PLAN_SHA256 and
            type(plan.get("selected_module_count")) is int and
            plan["selected_module_count"] == L3_MEMORY_MSM_PLAN_COUNT and
            type(plan.get("modules")) is list and len(plan["modules"]) == L3_MEMORY_MSM_PLAN_COUNT and
            same_json(plan.get("load_order"), list(L3_MEMORY_MSM_LOAD_ORDER)),
            "L3 memory MSM plan differs from its independently read original")
    return {
        "declaration": declaration, "manifest": manifest,
        "msm_module_plan_sha256": plan["sha256"], "selected_module_count": plan["selected_module_count"],
        "input_review_scope": {name: False for name in L3_MEMORY_INPUT_SCOPE_FALSE_FIELDS},
    }


def verify_l3_icc_memory_extract_inputs(module, out, before, build, launch, run, *,
                                         native_mdss=False, l3_icc_memory_snapshot_inputs=False,
                                         l3_icc_memory_snapshot_extract=False):
    """Bind phase-specific declarations and current named inputs, not guest success."""
    config = reviewed_l3_icc_memory_extract_configuration(
        module, l3_icc_memory_snapshot_extract,
        memory_inputs=l3_icc_memory_snapshot_inputs, native_mdss=native_mdss)
    records = (("prepare", before), ("build", build), ("launch", launch), ("run", run))
    if config is None:
        for _, record in records:
            if type(record) is dict:
                require(not any(name in record for name in L3_MEMORY_EXTRACT_FIELDS),
                        "L3 memory extraction fields require their explicit selector")
        return None
    for label, record in records:
        require(type(record) is dict and same_json(record.get(L3_MEMORY_EXTRACT_FIELDS[0]), config),
                "L3 memory extraction " + label + " selection differs")
    require(not any(name in before for name in L3_MEMORY_EXTRACT_FIELDS[1:]),
            "L3 memory preparation cannot claim a built init, capture or result")
    require(not any(name in build for name in L3_MEMORY_EXTRACT_FIELDS[2:]) and
            L3_MEMORY_EXTRACT_FIELDS[3] not in launch,
            "L3 memory build/launch cannot claim a later phase")
    actual = module.bind_l3_icc_memory_extract(
        True, PROFILE, build, out / "inputs", memory_inputs=True, native_mdss=True)
    require(same_json(actual, config), "L3 memory build input binding differs")
    init = identity(out / "inputs/init")
    for label, record in records[1:]:
        require(same_json(record.get(L3_MEMORY_EXTRACT_FIELDS[1]), init),
                "L3 memory extraction " + label + " init differs")
    capture = module.l3_icc_memory_extract_capture(out / "inputs", build)
    require(type(capture) is dict and len(capture) == 4, "L3 memory input capture inventory differs")
    for path, item in capture.items():
        require(type(item) is dict and set(item) == {"identity", "stat"} and
                type(item["stat"]) is dict and all(type(value) is int for value in item["stat"].values()),
                "L3 memory current input capture shape differs")
    for label, record in records[2:]:
        require(same_json(record.get(L3_MEMORY_EXTRACT_FIELDS[2]), capture),
                "L3 memory " + label + " capture differs from current named input identity")
    module.verify_l3_icc_memory_extract_capture(capture, artifacts=out / "inputs")
    # The runtime result is intentionally not required here. A failed transport
    # must not mask independent USB/UFS/QCE/BWMON/MDSS observations.
    return {"configuration": config, "init": init, "capture": capture}



def verify_l3_icc_diagnostic_summary(bundle, manifest):
    """Bind the already-read #115 manifest and its independently retained plan."""
    require(same_json(manifest, MDSS_BUNDLE_MANIFEST_ID) and
            same_json(bundle.get("manifest"), manifest),
            "L3 diagnostic manifest differs from the fixed original")
    json_fields(bundle, {
        "module_profile": MDSS_MODULE_PROFILE, "new_signed_module_count": 28,
        "producer_commit": BUNDLE_PRODUCER_COMMIT, "producer_tree": BUNDLE_PRODUCER_TREE,
        "source_commit": BUNDLE_SOURCE_COMMIT, "kernel_release": BUNDLE_RELEASE,
        "physical_or_guest_qualification": False}, "L3 diagnostic bundle provenance")
    declaration = bundle.get("l3_icc_diagnostic_inputs")
    json_fields(declaration, {
        "schema": "tb371fc-l3-icc-diagnostic-inputs-v1",
        "diagnostic_profile": "icc-l3-floor-observation-v1",
        "module_profile": MDSS_MODULE_PROFILE,
        "producer_contract_base_operations": 43, "producer_contract_total_operations": 44,
        "producer_contract_appended_sequence": 44,
        "consumer_producer_source_bytes_read": False, "consumer_preflight_receipt_read": False,
        "consumer_operation_receipts_reverified": False, "consumer_kernel_source_reverified": False,
        "native_l3_diagnostic_observed": False, "physical_or_guest_qualification": False},
        "L3 diagnostic declaration-only scope")
    plan = bundle.get("msm_module_plan")
    require(type(plan) is dict and plan.get("sha256") == L3_DIAGNOSTIC_MSM_PLAN_SHA256 and
            type(plan.get("selected_module_count")) is int and plan["selected_module_count"] == 9 and
            type(plan.get("modules")) is list and len(plan["modules"]) == 9,
            "L3 diagnostic MSM plan differs from the independently read original")
    return {"declaration": declaration, "manifest": manifest,
            "msm_module_plan_sha256": plan["sha256"], "selected_module_count": 9}


def verify_native_venus_inputs(module, out, before, build, launch, run, bundle, payload, *,
                               native_venus=False,
                               native_venus_firmware_inputs=False, native_venus_firmware_directory=None, l3_icc_trace_window=False,
                               native_qfprom_word_reference=None, native_videocc=False):
    """Bind four phase shapes to one full manifest and actual compiled bytes.

    Returned record/plan objects are for the finite original validators. Only
    verification is copied into child reports; no raw payload or header is.
    """
    require(type(native_venus) is bool, "Native Venus input selector must be boolean")
    records = (("prepare", before), ("build", build), ("launch", launch), ("run", run))
    if not native_venus:
        verify_native_venus_firmware_inputs(
            module, out, before, build, launch, run, None, native_venus=False,
            native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus))
        require(all(type(record) is dict and not any(key in record for key in NATIVE_VENUS_FIELDS)
                    for _, record in records), "Native Venus metadata requires its explicit selector")
        return None
    configuration = reviewed_native_venus_configuration(
        module, True, native_mdss=True, native_videocc=True, memory_inputs=True, memory_extract=True,
        firmware_inputs=native_venus_firmware_inputs)
    manifest = identity_pair(before["bundle_leaves"]["bundle.json"])
    require(same_json(manifest, VENUS_BUNDLE_MANIFEST_ID) and
            type(payload) is dict and set(payload) == VENUS_BUNDLE_LEAVES and
            same_json(raw_identity(payload["bundle.json"]), manifest) and
            same_json(bundle, before["icc_kernel_bundle"]),
            "Native Venus input manifest or complete payload differs")
    record = json.loads(payload["bundle.json"], object_pairs_hook=module.unique_json_fields)
    root_plan = module.native_venus_root_plan(record, manifest["sha256"])
    require(type(root_plan.get("selected_module_count")) is int and
            root_plan["selected_module_count"] == VENUS_MODULE_COUNT and
            root_plan.get("module_profile") == VENUS_MODULE_PROFILE,
            "Native Venus selected root plan differs")
    for label, original in records:
        json_fields(original, {"native_venus_configuration": configuration,
                               "native_venus_plan": root_plan, "icc_kernel_bundle": bundle},
                    "Native Venus " + label + " selected input")
    require(not any(key in before for key in NATIVE_VENUS_FIELDS[2:]) and
            not any(key in before for key in (
                "usb_reference_configuration", "native_qce_bwmon_configuration", "native_mdss_configuration",
                "usb_module_plan", "native_qce_bwmon_plan", "native_mdss_plan",
                "usb_module_header", "native_qce_bwmon_header", "native_mdss_header")),
            "Native Venus prepare cannot claim an actual probe or compiled base view")
    require(not any(key in build for key in NATIVE_VENUS_FIELDS[6:]) and
            "native_venus_observation" not in launch,
            "Native Venus phase contains a later capture or observation")
    require(same_json(module.bind_native_venus(
        True, PROFILE, build, native_mdss=True, native_qce_bwmon=True, usb_reference=True,
        ufs_reference=True, usb_model_inputs=True, sid=NATIVE_SID, native_videocc=True,
        memory_inputs=True, memory_extract=True,
        firmware_inputs=native_venus_firmware_inputs), configuration),
        "Native Venus build input binding differs")
    probe = module.native_qbw_elf(regular_read(out / "inputs" / NATIVE_PROBE, 1024 * 1024))
    compiled = module.native_venus_compile_headers(record, root_plan, manifest["sha256"], probe)
    binding = module.native_venus_runtime_binding(record, root_plan, manifest["sha256"], probe)
    require(same_json(binding, {key: value for key, value in compiled.items() if key != "headers"}),
            "Native Venus runtime binding changed its pure compile projection")
    require(set(compiled["headers"]) == {
        "usb-module-plan.h", "native-qce-bwmon-plan.h", "native-mdss-plan.h", "native-venus-plan.h"},
        "Native Venus compiled header inventory differs")
    for name, expected in compiled["headers"].items():
        require(type(expected) is bytes and 0 < len(expected) <= 64 * 1024 and
                regular_read(out / "inputs" / name, 64 * 1024) == expected and
                same_json(raw_identity(expected), compiled["header_identities"][name]),
                "Native Venus compiled header differs from the same manifest and probe")
    configurations = reviewed_native_venus_base_configurations(module, binding)
    source = L3_MEMORY_EXTRACT_SOURCES["mm8013_ktz_consumer_init.c"]
    source_inputs = {"mm8013_ktz_consumer_init.c": source}
    require(same_json(before["sources"]["linux"]["files"][LINUX_PREFIX + "mm8013_ktz_consumer_init.c"], source) and
            same_json(build.get("inputs", {}).get("init_source"), source),
            "Native Venus compiled C source differs")
    require(same_json(build.get("usb_module_header"),
                      compiled["header_identities"]["usb-module-plan.h"]),
            "Native Venus build USB header identity differs")
    init = raw_identity(regular_read(out / "inputs/init", 1024 * 1024))
    require(same_json(init, build.get("artifacts", {}).get("init")),
            "Native Venus actual PID1 differs from the retained build")
    for label, original in records[1:]:
        json_fields(original, {
            "native_venus_compile_headers": binding,
            "native_venus_header": compiled["header_identities"]["native-venus-plan.h"],
            "native_venus_init": init, "native_venus_sources": source_inputs,
            "usb_reference_configuration": configurations["usb"],
            "native_qce_bwmon_configuration": configurations["qbw"],
            "native_mdss_configuration": configurations["mdss"],
            "usb_module_plan": binding["base_plans"]["usb"],
            "native_qce_bwmon_plan": binding["base_plans"]["qbw"],
            "native_mdss_plan": binding["base_plans"]["mdss"],
            "native_qce_bwmon_header": compiled["header_identities"]["native-qce-bwmon-plan.h"],
            "native_mdss_header": compiled["header_identities"]["native-mdss-plan.h"],
            "native_qce_bwmon_probe": probe,
        }, "Native Venus " + label + " compiled input")
    capture = module.native_venus_input_capture(out / "inputs", build)
    required_paths = {
        str(module.HERE / "mm8013_ktz_consumer_init.c"),
        *(str(out / "inputs" / name) for name in ("native-venus-plan.h", "init", "build.json")),
    }
    stat_fields = {"st_dev", "st_ino", "st_mode", "st_size", "st_mtime_ns", "st_ctime_ns"}
    require(type(capture) is dict and set(capture) == required_paths,
            "Native Venus named input capture inventory differs")
    for value in capture.values():
        require(type(value) is dict and set(value) == {"identity", "stat"} and
                type(value["stat"]) is dict and set(value["stat"]) == stat_fields and
                all(type(item) is int for item in value["stat"].values()),
                "Native Venus named capture metadata is not typed")
    for label, original in records[2:]:
        require(same_json(original.get("native_venus_input_capture"), capture),
                "Native Venus " + label + " current named input capture differs")
    module.verify_native_venus_input_capture(capture, out / "inputs")
    verification = {
        "schema": "tb371fc-native-venus-input-verification-v1",
        "configuration": configuration, "manifest": manifest,
        "selected_module_count": VENUS_MODULE_COUNT, "native_venus_plan_sha256": root_plan["sha256"],
        "selection_sha256": root_plan["selection_sha256"],
        "base_view_sha256": {key: value["sha256"] for key, value in binding["base_plans"].items()},
        "header_identities": compiled["header_identities"], "probe": probe, "init": init,
        "source_identities": source_inputs, "input_capture": capture,
        "current_named_files_independently_reread": True,
        "runtime_fd_inode_independently_reverified": False,
        "runtime_pass_fds_independently_observed": False,
        "producer_same_inode_claim_independently_reverified": False,
        "consumer_cryptographic_reverification": False,
        **{name: False for name in NATIVE_VENUS_FALSE_FIELDS},
    }
    firmware = verify_native_venus_firmware_inputs(
        module, out, before, build, launch, run, manifest["sha256"], native_venus=True,
        native_venus_firmware_inputs=native_venus_firmware_inputs,
        native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus),
        native_qfprom_word_reference=native_qfprom_word_reference,
        native_videocc=native_videocc)
    if firmware is not None:
        verification["firmware_inputs"] = firmware
    return {"record": record, "root_plan": root_plan, "binding": binding,
            "configurations": configurations, "probe": probe, "init": init,
            "capture": capture, "verification": verification}


def verify_l3_icc_diagnostic_inputs(module, out, before, build, launch, run, *,
                                    native_mdss=False, l3_icc_diagnostic_inputs=False,
                                    native_qfprom_word_reference=None,
                                    l3_icc_memory_snapshot_inputs=False, l3_icc_memory_snapshot_extract=False, native_videocc=False, native_venus=False,
                                    native_venus_firmware_inputs=False, native_venus_firmware_directory=None, l3_icc_trace_window=False,
                                    _trace_kernel_configuration=False):
    """Re-read shared payloads; do not infer observed votes or a sync-floor cause."""
    cohort = selected_bundle_cohort(native_venus=native_venus,
                                    l3_icc_memory_snapshot_inputs=l3_icc_memory_snapshot_inputs)
    require(type(_trace_kernel_configuration) is bool and
            (not _trace_kernel_configuration or (l3_icc_trace_window is True and native_venus is True)),
            "Private trace kernel config projection requires its selected N32 observation")
    native_videocc_options(native_videocc, native_mdss=native_mdss)
    native_venus_options(native_venus, native_mdss=native_mdss)
    require(not native_venus or (native_videocc is True and l3_icc_memory_snapshot_inputs is True and
                                l3_icc_memory_snapshot_extract is True and l3_icc_diagnostic_inputs is False),
            "Native Venus shared inputs require the selected memory transport")
    options = l3_icc_input_options(l3_icc_diagnostic_inputs, l3_icc_memory_snapshot_inputs,
                                  native_mdss=native_mdss)
    trace_window = verify_l3_icc_trace_window_inputs(
        module, out, before, build, launch, run,
        l3_icc_trace_window=l3_icc_trace_window, native_venus=native_venus)
    extraction = verify_l3_icc_memory_extract_inputs(
        module, out, before, build, launch, run, native_mdss=native_mdss,
        l3_icc_memory_snapshot_inputs=l3_icc_memory_snapshot_inputs,
        l3_icc_memory_snapshot_extract=l3_icc_memory_snapshot_extract)
    records = (("prepare", before), ("build", build), ("launch", launch), ("run", run))
    if not native_venus:
        verify_native_venus_inputs(module, out, before, build, launch, run, None, None,
            native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus),
            native_qfprom_word_reference=native_qfprom_word_reference,
            native_videocc=native_videocc)
    if not options:
        # Default mode adds no container prerequisite or new file read to any
        # independent child. Reject only actual orphan L3 declarations.
        for _, record in records:
            if type(record) is dict:
                bundle = record.get("icc_kernel_bundle")
                if type(bundle) is dict:
                    verify_trace_events_summary(bundle, cohort)
                for key in ("l3_icc_diagnostic_inputs", "l3_icc_memory_snapshot_inputs"):
                    require(key not in record and not (type(bundle) is dict and key in bundle),
                            "L3 input metadata requires its explicit selector")
        return None
    if l3_icc_memory_snapshot_inputs:
        require(same_json(before.get("bundle_source_run"), bundle_source_receipt(cohort)),
                "Prepared bundle delivery differs from the selected complete cohort")
    manifest = identity_pair(before["bundle_leaves"]["bundle.json"])
    if native_venus:
        bundle, payload = module.check_native_venus_payloads(
            out / "inputs", build, manifest["sha256"],
            native_qfprom_word_reference=native_qfprom_word_reference, native_videocc=native_videocc,
            native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus))
    else:
        bundle, payload = module.check_native_qbw_payloads(
            out / "inputs", build, manifest["sha256"], native_mdss=True, **options,
            **l3_icc_memory_extract_options(l3_icc_memory_snapshot_extract,
                                           memory_inputs=l3_icc_memory_snapshot_inputs, native_mdss=True),
            **native_qfprom_word_options(native_qfprom_word_reference, native_mdss=True), **native_videocc_options(native_videocc, native_mdss=native_mdss))
    expected_leaves = VENUS_BUNDLE_LEAVES if native_venus else MDSS_BUNDLE_LEAVES
    require(set(payload) == expected_leaves and
            all(same_json(raw_identity(payload[name]), identity_pair(before["bundle_leaves"][name]))
                for name in expected_leaves),
            "L3 diagnostic payload differs from the complete prepared leaves")
    for label, record in records:
        require(same_json(record.get("icc_kernel_bundle"), bundle),
                "L3 diagnostic " + label + " bundle selection differs")
    if l3_icc_memory_snapshot_inputs:
        for name, wanted in cohort["public_pins"].items():
            require(same_json(raw_identity(payload[name]), wanted),
                    "L3 memory independent public-leaf pin differs: " + name)
        result = verify_l3_icc_memory_summary(bundle, manifest,
                                             **native_venus_options(native_venus, native_mdss=native_mdss))
        venus_inputs = verify_native_venus_inputs(module, out, before, build, launch, run, bundle, payload,
                                                  native_venus=native_venus,
            native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus),
            native_qfprom_word_reference=native_qfprom_word_reference,
            native_videocc=native_videocc)
        if venus_inputs is not None:
            result["native_venus_inputs"] = venus_inputs["verification"]
        if extraction is not None:
            result["extraction_inputs"] = extraction
        if trace_window is not None:
            result["trace_window_inputs"] = trace_window
        if _trace_kernel_configuration:
            result[L3_TRACE_KERNEL_CONFIG_FIELD] = l3_icc_trace_window_kernel_configuration(module, payload["config"])
        return result
    return verify_l3_icc_diagnostic_summary(bundle, manifest)




NATIVE_VIDEOCC_SOURCE_IDS = {
    "hw/misc/qcom-sm8250-videocc.c": {
        "bytes": 41044,
        "sha256": "ea0067ecdd08add396c9a8c82fff3d0ef26514d41be8175eac020258f01b7fd6"
    },
    "include/hw/misc/qcom-sm8250-videocc.h": {
        "bytes": 2418,
        "sha256": "ab4e3f17321397d76389073a6251be8b57f34a8da9302e0191728b44028022ab"
    },
    "hw/misc/qcom-sm8250-videocc-data.inc": {
        "bytes": 7184,
        "sha256": "7e98e8885f0cca0781063890c7e0011dac370f60c4ebb8e885f31fa1fd84cbc8"
    },
    "hw/misc/qcom-video-gdsc.c": {
        "bytes": 18587,
        "sha256": "409ca13bb78a52265e0248732f9625d7ac48f160afffa0aed0d10892fa51146a"
    },
    "include/hw/misc/qcom-video-gdsc.h": {
        "bytes": 1352,
        "sha256": "257659302af6054dfcc190e5b6badead24a46050b1a66651d325d93b519ba6eb"
    },
    "hw/arm/lenovo-tb371fc.c": {
        "bytes": 274032,
        "sha256": "791f3028fd75894d7f959d5f3f7111aebef5211729b144517f467d2394072495"
    }
}
NATIVE_VIDEOCC_FIELDS = (
    "native_videocc_configuration", "native_videocc_kernel", "native_videocc_dt",
    "native_videocc_sources", "native_videocc_retention",
)
NATIVE_VIDEOCC_FALSE_FIELDS = (
    "native_probe_completed", "native_binding_qualified",
    "driver_symlink_proves_probe_completion", "icc_sync_qualified", "pll_rate_verified",
    "venus_module_loaded", "venus_firmware_executed", "pas_authentication_observed",
    "hfi_completion_observed", "video_decode_observed", "physical_hardware_tested",
)


def native_videocc_options(enabled, *, native_mdss=False):
    """Keep the explicit controller selection out of every legacy path."""
    require(type(enabled) is bool and type(native_mdss) is bool,
            "VIDEOCC selectors must be booleans")
    if not enabled:
        return {}
    require(native_mdss is True, "VIDEOCC requires the explicit native MDSS full-DT mode")
    return {"native_videocc": True}


def reviewed_native_videocc_configuration(module, enabled, *, native_mdss=False):
    if not native_videocc_options(enabled, native_mdss=native_mdss):
        return None
    require(all(callable(getattr(module, name, None)) for name in (
        "native_videocc_configuration", "bind_native_videocc",
        "check_native_videocc_kernel", "check_native_videocc_dtb")),
        "Pinned consumer does not provide the reviewed VIDEOCC interface")
    selected = module.native_videocc_configuration(True, PROFILE, native_mdss=True)
    expected = {
        "schema": "tb371fc-native-videocc-v1",
        "software_globals": [
            "qcom-sm8250-videocc.enabled-reference=on",
            "qcom-sm8250-videocc.mainline-lucid=on",
            "qcom-video-gdsc.enabled-reference=on",
        ],
        "removed_blacklist_entry": "video_cc_sm8250_driver_init",
        "source_commit": "39d9bd999c5f126e6cd4b30dad0ec7a556c32c69",
        "source_tree": "c3938c3b73080e52f644af818f2959f4a8b1da5a",
        "source_identities": NATIVE_VIDEOCC_SOURCE_IDS,
        "source_identity_scope": (
            "fixed reference source declarations; runtime must read and retain these six sources; "
            "the executable and selected checkout still require their explicit artifact contract"),
        "controller_node": "/soc@0/clock-controller@abf0000",
        "required_configuration": {"CONFIG_SM_VIDEOCC_8250": "y"},
        "builtin_path": "drivers/clk/qcom/videocc-sm8250.ko",
        "full_dt_required": True, "outer_qemu_timeout_seconds": 600,
        **{name: False for name in NATIVE_VIDEOCC_FALSE_FIELDS},
    }
    require(same_json(selected, expected), "Reviewed VIDEOCC configuration differs")
    return selected


def read_native_videocc_sources(root):
    """Read six current named sources; do not reopen the guest's closed FDs."""
    observed = {}
    for relative, expected in NATIVE_VIDEOCC_SOURCE_IDS.items():
        path = Path(root) / relative
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            before = os.fstat(fd)
            require(stat.S_ISREG(before.st_mode) and before.st_size == expected["bytes"],
                    "VIDEOCC source must be the exact bounded direct regular file")
            with os.fdopen(os.dup(fd), "rb") as stream:
                raw = stream.read(expected["bytes"] + 1)
                require(not stream.read(1), "VIDEOCC source grew while read")
            require(same_json(raw_identity(raw), expected), "Pinned VIDEOCC source bytes differ")
            require(stable_stat(before) == stable_stat(os.fstat(fd)) ==
                    stable_stat(path.stat(follow_symlinks=False)), "VIDEOCC source changed while read")
            observed[relative] = {"identity": raw_identity(raw),
                                  "finish_stat": list(stable_stat(before))}
        finally:
            os.close(fd)
    return observed


def verify_native_videocc(module, args, before, build, launch, run, retain, *,
                           native_mdss=False, native_videocc=False):
    """Bind each phase's actual input shape, never a successful native probe."""
    selected = reviewed_native_videocc_configuration(module, native_videocc, native_mdss=native_mdss)
    records = (("prepare", before), ("build", build), ("launch", launch), ("run", run))
    if selected is None:
        require(all(type(record) is dict and not any(key in record for key in NATIVE_VIDEOCC_FIELDS)
                    for _, record in records), "VIDEOCC metadata requires its explicit selector")
        return None
    for label, record in records:
        json_fields(record, {"native_videocc_configuration": selected}, "VIDEOCC " + label + " selection")
    require("native_videocc_dt" not in before and
            not any(key in build for key in NATIVE_VIDEOCC_FIELDS[3:]) and
            "native_videocc_retention" not in launch,
            "VIDEOCC phase contains an unearned DT/source-retention claim")
    require(same_json(module.bind_native_videocc(True, PROFILE, build, native_mdss=True), selected),
            "VIDEOCC build binding differs")
    out = args.output
    raw = {}
    for name in ("config", "modules.builtin"):
        path = out / "inputs/icc-bundle" / name
        raw[name] = regular_read(path, 128 * 1024 * 1024)
        wanted = identity_pair(before["bundle_leaves"][name])
        require(same_json(raw_identity(raw[name]), wanted), "VIDEOCC retained public kernel input differs")
        retain(path, wanted)
    kernel = module.check_native_videocc_kernel(raw)
    dt = module.check_native_videocc_dtb(out / "inputs/consumer.dtb")
    for label, record in records:
        json_fields(record, {"native_videocc_kernel": kernel}, "VIDEOCC " + label + " actual kernel")
    for label, record in records[1:]:
        json_fields(record, {"native_videocc_dt": dt}, "VIDEOCC " + label + " actual DT")
    retain(out / "inputs/consumer.dtb", build["artifacts"]["consumer.dtb"])
    expected_retention = {"verified": True, "source_count": 6}
    for label, record in (("prepare", before), ("run", run)):
        json_fields(record, {"native_videocc_retention": expected_retention},
                    "VIDEOCC " + label + " source retention")
    observed = read_native_videocc_sources(args.qemu_source)
    identities = {relative: value["identity"] for relative, value in observed.items()}
    for label, record in (("prepare", before), ("launch", launch), ("run", run)):
        json_fields(record, {"native_videocc_sources": identities},
                    "VIDEOCC " + label + " actual source identities")
    for relative, value in identities.items():
        retain(args.qemu_source / relative, value)
    return {"configuration": selected, "kernel": kernel, "dt": dt,
            "source_identities": identities, "producer_retention": expected_retention,
            "finish_file_observations": observed,
            "current_named_files_independently_reread": True,
            "runtime_fd_inode_independently_reverified": False,
            "producer_same_inode_claim_independently_reverified": False,
            **{name: False for name in NATIVE_VIDEOCC_FALSE_FIELDS}}


def native_qfprom_word_options(value, *, native_mdss=False):
    """Use one exact input only with the explicit MDSS mode; never infer it."""
    require(type(native_mdss) is bool, "QFPROM reference MDSS selector must be boolean")
    if value is None:
        return {}
    require(native_mdss is True and type(value) is str and value == NATIVE_QFPROM_WORD,
            "QFPROM word reference requires native MDSS and the exact reviewed literal")
    return {"native_qfprom_word_reference": value}


def reviewed_native_qfprom_word_configuration(module, value, *, native_mdss=False):
    options = native_qfprom_word_options(value, native_mdss=native_mdss)
    if not options:
        return None
    selected = module.native_qfprom_word_configuration(value, PROFILE, native_mdss=native_mdss)
    expected = {
        "schema": "tb371fc-native-qfprom-word-reference-v1",
        "selection_kind": "explicit-synthetic-reference-word",
        "word_literal": NATIVE_QFPROM_WORD,
        "model_parameters": {"qfprom-gpu-enabled": "on",
                             "qfprom-gpu-speed-bin-word": NATIVE_QFPROM_WORD},
        "known_field_mask": "0xe0000000", "known_field_value": NATIVE_QFPROM_WORD,
        "unknown_physical_mask": "0x1fffffff", "synthetic_zero_mask": "0x1fffffff",
        "decoded_named_cell_value": 2, "automatic_word_generation_or_padding": False,
        # This is the reviewed four-source origin, not the current ELF checkout.
        "source_commit": "4409e9e210450043bd01065cbf1c2e7ce7e553c3",
        "source_identities": NATIVE_QFPROM_WORD_SOURCE_IDS,
        "source_identity_scope": "fixed declarations; runtime must read and retain these four sources",
        "historical_policy_status": "draft_for_review_not_a_native_run_selection",
        "historical_policy_native_value_selected": False, "legacy_byte_or_slope_selected": False,
        **{name: False for name in NATIVE_QFPROM_WORD_FALSE_FIELDS},
    }
    require(same_json(selected, expected), "Reviewed synthetic QFPROM word selection differs")
    return selected


def read_native_qfprom_word_sources(root):
    """Observe four current source files, not the producer's already-closed FDs."""
    observed = {}
    for relative, expected in NATIVE_QFPROM_WORD_SOURCE_IDS.items():
        path = Path(root) / relative
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            before = os.fstat(fd)
            require(stat.S_ISREG(before.st_mode) and before.st_size == expected["bytes"],
                    "QFPROM source must be the exact bounded direct regular file")
            with os.fdopen(os.dup(fd), "rb") as stream:
                raw = stream.read(expected["bytes"] + 1)
                require(not stream.read(1), "QFPROM source grew while read")
            require(same_json(raw_identity(raw), expected), "Pinned QFPROM source bytes differ")
            require(stable_stat(before) == stable_stat(os.fstat(fd)) ==
                    stable_stat(path.stat(follow_symlinks=False)), "QFPROM source changed while read")
            observed[relative] = {"identity": raw_identity(raw),
                                  "finish_stat": list(stable_stat(before))}
        finally:
            os.close(fd)
    return observed


def verify_native_qfprom_word_reference(module, args, before, build, launch, run, retain, *,
                                        native_mdss=False, native_qfprom_word_reference=None):
    """Bind the selection and source observations without promoting fuse or GPU scope."""
    selected = reviewed_native_qfprom_word_configuration(
        module, native_qfprom_word_reference, native_mdss=native_mdss)
    records = (("prepare", before), ("build", build), ("launch", launch), ("run", run))
    if selected is None:
        require(all(type(record) is dict and not any(key in record for key in NATIVE_QFPROM_WORD_FIELDS)
                    for _, record in records), "QFPROM word metadata requires its explicit selector")
        return None
    for label, record in records:
        json_fields(record, {"native_qfprom_word_reference": selected}, "QFPROM " + label + " selection")
    # Build contains fixed expected source declarations only. It has no QEMU
    # source checkout, so it must not manufacture runtime source observations.
    require(not any(key in build for key in NATIVE_QFPROM_WORD_FIELDS[1:]) and
            "native_qfprom_word_reference_retention" not in launch,
            "QFPROM build/launch contains an unearned source-retention claim")
    expected_retention = {"verified": True, "source_count": 4}
    for label, record in (("prepare", before), ("run", run)):
        json_fields(record, {"native_qfprom_word_reference_retention": expected_retention},
                    "QFPROM " + label + " source retention")
    observed = read_native_qfprom_word_sources(args.qemu_source)
    identities = {relative: value["identity"] for relative, value in observed.items()}
    for label, record in (("prepare", before), ("launch", launch), ("run", run)):
        json_fields(record, {"native_qfprom_word_reference_sources": identities},
                    "QFPROM " + label + " actual source identities")
    for relative, identity_value in identities.items():
        retain(args.qemu_source / relative, identity_value)
    return {"configuration": selected, "source_identities": identities,
            "producer_retention": expected_retention, "finish_file_observations": observed,
            "current_named_files_independently_reread": True,
            "runtime_fd_inode_independently_reverified": False,
            "producer_same_inode_claim_independently_reverified": False,
            **{name: False for name in NATIVE_QFPROM_WORD_FALSE_FIELDS}}


def verify_native_configuration(module, build, launch, run, *, native_mdss=False, native_venus=False):
    require(type(native_mdss) is bool, "MDSS configuration selector must be boolean")
    native_venus_options(native_venus, native_mdss=native_mdss)
    if native_venus:
        configurations = reviewed_native_venus_base_configurations(module, build["native_venus_compile_headers"])
        expected_native, expected_usb = configurations["qbw"], configurations["usb"]
    else:
        expected_native = MDSS_NATIVE_CONFIGURATION if native_mdss else NATIVE_CONFIGURATION
        expected_usb = MDSS_USB_CONFIGURATION if native_mdss else NATIVE_USB_CONFIGURATION
        expected = module.native_qbw_configuration(
            True, PROFILE, usb=True, ufs=True, model_inputs=True, sid=NATIVE_SID, native_mdss=native_mdss)
        require(same_json(expected, expected_native), "Reviewed native configuration differs")
    for label, record in (("build", build), ("launch", launch), ("run", run)):
        json_fields(record, {"native_qce_bwmon_configuration": expected_native,
                             "usb_reference_configuration": expected_usb,
                             "ufs_reference_configuration": UFS_CONFIGURATION},
                     "Explicit native " + label)


def verify_usb_model_inputs(module, out, build, launch, run, retain, *, native_qce_bwmon=False, native_mdss=False, native_venus=False):
    """Bind explicit input metadata and producer observations to current files.

    The pinned producer checked its owned fd and inode before closing them.
    This finisher separately checks current path contents and stable inodes
    during its own two reads. Neither observation retroactively reopens that fd.
    """
    require(type(native_qce_bwmon) is bool, "Native model-input selector must be a boolean")
    require(type(native_mdss) is bool and (not native_mdss or native_qce_bwmon),
            "MDSS model inputs require explicit native mode")
    native_venus_options(native_venus, native_mdss=native_mdss)
    expected_usb = (reviewed_native_venus_base_configurations(module, build["native_venus_compile_headers"])["usb"]
                    if native_venus else MDSS_USB_CONFIGURATION if native_mdss else
                    NATIVE_USB_CONFIGURATION if native_qce_bwmon else USB_CONFIGURATION)
    if native_qce_bwmon:
        verify_native_configuration(module, build, launch, run, native_mdss=native_mdss, **native_venus_options(native_venus, native_mdss=native_mdss))
    require(same_json(module.usb_model_input_configuration(
                True, PROFILE, usb_reference=True, ufs_reference=True), USB_MODEL_INPUT_CONFIGURATION),
            "Reviewed USB model-input configuration differs")
    for label, record in (("build", build), ("launch", launch), ("run", run)):
        json_fields(record, {"usb_model_input_configuration": USB_MODEL_INPUT_CONFIGURATION,
                             "usb_model_input": USB_MODEL_INPUT_ID,
                             "usb_reference_configuration": expected_usb,
                             "ufs_reference_configuration": UFS_CONFIGURATION},
                    "USB model-input " + label)
    for record in (launch, run):
        json_fields(record, {"usb_model_input_snapshot": USB_MODEL_INPUT_ID},
                    "USB model-input private snapshot")
    expected_retention = {"verified": True, "input": USB_MODEL_INPUT_ID,
                          "snapshot": USB_MODEL_INPUT_ID, "same_inode": True}
    require(same_json(run.get("usb_model_input_retention"), expected_retention),
            "USB model-input producer retention differs")
    contract = run.get("qemu_artifact_contract")
    require(type(contract) is dict and type(contract.get("contract")) is dict and
            contract["contract"].get("model_only_sha256") == USB_MODEL_INPUT_GUARD_SHA,
            "USB model inputs require the reviewed explicit guard contract")
    json_fields(run.get("model_only_guard"), {"sha256": USB_MODEL_INPUT_GUARD_SHA},
                "USB model-input executed guard")
    observed = {}
    for relative in USB_MODEL_INPUT_PATHS:
        observed[relative] = read_usb_model_input_observation(out / relative)
        retain(out / relative, USB_MODEL_INPUT_ID)
    return {"configuration": USB_MODEL_INPUT_CONFIGURATION, "identity": USB_MODEL_INPUT_ID,
            "producer_retention": expected_retention, "finish_file_observations": observed,
            "current_named_files_independently_reread": True,
            "producer_same_inode_claim_independently_reverified": False,
            "runtime_fd_inode_independently_reverified": False,
            "runtime_pass_fds_independently_observed": False}


def bind_usb_model_input_launch(module, out, run, bound):
    """Add one retained descriptor role after the unchanged original six gate."""
    base_fds = (run["qemu_fd"], *run["launch_fds"].values(), run["ufs_fixture_fd"])
    fd = run.get("usb_model_input_fd")
    require(type(fd) is int and fd >= 3 and fd not in base_fds,
            "USB model input requires one distinct seventh descriptor")
    inherited = module.usb_model_input_descriptors(base_fds, fd)
    require(type(inherited) is tuple and len(inherited) == 7 and
            same_json(list(inherited), [*base_fds, fd]),
            "USB model-input inherited descriptor table differs")
    path = out / "guest/usb-model-input" / USB_MODEL_INPUT_NAME
    for key, value in (("ps5169-reference.handoff-file", str(path)),
                       ("ps5169-reference.firmware-powered", "on"),
                       ("dio4480-reference.firmware-powered", "on")):
        selected = [bound[at + 1] for at in range(len(bound) - 1)
                    if bound[at] == "-global" and bound[at + 1].startswith(key + "=")]
        require(selected == [key + "=" + value], "USB model-input global differs: " + key)
    return module.bind_usb_model_input_descriptor(bound, {"path": path, "fd": fd})


def verify_ufs_launch_binding(module, guard, out, run, *, usb_reference=False,
                              usb_model_inputs=False, native_qce_bwmon=False, native_mdss=False,
                              native_qfprom_word_reference=None, native_videocc=False):
    """Keep the six original roles before an explicit seventh input role."""
    require(type(usb_reference) is bool, "USB command selector must be a boolean")
    require(type(usb_model_inputs) is bool, "USB model-input selector must be a boolean")
    require(type(native_qce_bwmon) is bool and
            (not native_qce_bwmon or (usb_reference and usb_model_inputs)),
            "Native launch requires the explicit combined seven-descriptor mode")
    names = {"Image", "initramfs.cpio.gz", "consumer.dtb", "round17-baseline.dtb"}
    paths = {name: out / "guest/launch-artifacts" / name for name in names}
    disk = out / "guest/ufs-reference-lun0.raw"
    expected = module.command(out / "guest/executable/qemu", out / "guest/launch-artifacts",
                              artifact_paths=paths, profile=PROFILE,
                              pdc_trace=out / "guest/pdc-mmio.log",
                              tsens_configuration=CONFIGURATION, ufs_disk=disk,
                              **({"usb_reference": True} if usb_reference else {}),
                              **({"usb_model_input": out / USB_MODEL_INPUT_PATHS[1]}
                                 if usb_model_inputs else {}),
                               **native_command_options(native_qce_bwmon, native_mdss=native_mdss),
                               **native_qfprom_word_options(native_qfprom_word_reference,
                                                           native_mdss=native_mdss), **native_videocc_options(native_videocc, native_mdss=native_mdss))
    # The pinned guard inserts -no-user-config/-nodefaults in place. Compare
    # the normalized original path argv, not the unvalidated command builder.
    guard.validate_command(expected)
    require(same_json(run.get("guard_validated_argv"), expected),
            "Validated original launch argv differs")
    fds = run.get("launch_fds")
    require(type(fds) is dict and set(fds) == names and
            all(type(value) is int and value >= 3 for value in fds.values()) and
            type(run.get("qemu_fd")) is int and run["qemu_fd"] >= 3 and
            type(run.get("ufs_fixture_fd")) is int and run["ufs_fixture_fd"] >= 3 and
            len({run["qemu_fd"], run["ufs_fixture_fd"], *fds.values()}) == 6,
            "Launch descriptor binding differs")
    bound = list(expected)
    bound[0] = f"/proc/self/fd/{run['qemu_fd']}"
    for flag, name in (("-kernel", "Image"), ("-dtb", "consumer.dtb"), ("-initrd", "initramfs.cpio.gz")):
        bound[bound.index(flag) + 1] = f"/proc/self/fd/{fds[name]}"
    bound = module.bind_ufs_fixture_descriptor(bound, {"path": disk, "fd": run["ufs_fixture_fd"]})
    if usb_model_inputs:
        bound = bind_usb_model_input_launch(module, out, run, bound)
    require(same_json(run.get("argv"), bound),
            "Executed argv differs from the validated descriptor binding")


def read_ufs_disk_content(path):
    """Observe the entire owned synthetic disk without executing a guest."""
    size, offset, length = (UFS_CONFIGURATION[key] for key in ("disk_bytes", "io_offset", "io_bytes"))
    zero = bytes(1024 * 1024)
    payload = bytes((index * 37 + 0x61) & 255 for index in range(length))
    digest, empty_digest = hashlib.sha256(), hashlib.sha256()
    outside_zero, entire_zero = True, True
    observed_payload = None
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        before = os.fstat(fd)
        require(stat.S_ISREG(before.st_mode) and before.st_size == size,
                "UFS final disk must be one direct 64 MiB regular file")
        for at in range(0, size, len(zero)):
            raw = os.pread(fd, len(zero), at)
            require(len(raw) == len(zero), "Short retained UFS disk read")
            digest.update(raw)
            empty_digest.update(zero)
            entire_zero = entire_zero and not any(raw)
            if at == offset:
                observed_payload = raw[:length]
                outside_zero = outside_zero and not any(raw[length:])
            else:
                outside_zero = outside_zero and not any(raw)
        require(stable_stat(before) == stable_stat(os.fstat(fd)) ==
                stable_stat(Path(path).stat(follow_symlinks=False)),
                "UFS final disk changed while read")
    finally:
        os.close(fd)
    require(observed_payload is not None, "UFS payload range was not observed")
    final = {"bytes": size, "sha256": digest.hexdigest(), "payload_bytes": len(observed_payload),
             "payload_sha256": hashlib.sha256(observed_payload).hexdigest(),
             "payload_matches_expected": observed_payload == payload,
             "outside_payload_zero": outside_zero, "entire_disk_zero": entire_zero}
    # This deterministic identity checks the immutable launch declaration.
    # The historical pre-launch bytes are not independently reread here.
    initial = {"bytes": size, "sha256": empty_digest.hexdigest(), "payload_bytes": length,
               "payload_sha256": hashlib.sha256(bytes(length)).hexdigest(),
               "payload_matches_expected": False, "outside_payload_zero": True,
               "entire_disk_zero": True}
    return final, initial


def finish_ufs_reference(args, report, before, build, launch, run, common_retained, *,
                         usb_model_inputs=False, native_qce_bwmon=False, native_mdss=False,
                         native_qfprom_word_reference=None, l3_icc_diagnostic_inputs=False,
                         l3_icc_memory_snapshot_inputs=False, l3_icc_memory_snapshot_extract=False, native_videocc=False, native_venus=False,
                         native_venus_firmware_inputs=False, native_venus_firmware_directory=None, l3_icc_trace_window=False):
    """Seal this child independently; a later CPUFreq failure stays a failure."""
    out = args.output
    cohort = selected_bundle_cohort(native_venus=native_venus,
                                    l3_icc_memory_snapshot_inputs=l3_icc_memory_snapshot_inputs)
    child = {"schema": "tb371fc-ufs-reference-v1", "phase": "finish", "passed": False,
             "verification_completed": False, "stage": "shared-inputs",
             "synthetic_lun": 0, "configuration": UFS_CONFIGURATION,
             "workflow_commit": report["workflow_commit"], "workflow_run_id": report["workflow_run_id"],
             "workflow_run_attempt": report["workflow_run_attempt"],
             "prepare_receipt_sha256": args.prepare_sha256,
             "qemu_source_commit": QEMU_COMMIT, "qemu_source_tree": QEMU_TREE,
             "linux_source_commit": LINUX_COMMIT, "linux_source_tree": LINUX_TREE,
             "bundle_source_run_id": cohort["run_id"], "bundle_source_artifact_id": cohort["artifact_id"],
             "bundle_actual_producer_commit": cohort["producer_commit"],
             "bundle_actual_producer_tree": cohort["producer_tree"],
             "qemu": ELF_ID, "initial_disk_bytes_independently_reread": False,
             "individual_dma_translations_verified": False,
             "synchronize_cache_opcode_verified": False, "physical_durability_verified": False,
             "physical_hardware_tested": False, "complete_board_qualified": False,
             "cpu_frequency_qualified_by_this_child": False}
    checked = dict(common_retained)

    def retain(path, wanted):
        expected = identity_pair(wanted)
        require(identity(path) == expected, "UFS retained input or observation differs")
        checked[str(Path(path).absolute())] = expected

    try:
        require(type(usb_model_inputs) is bool, "UFS model-input selector must be a boolean")
        require(type(native_qce_bwmon) is bool and (not native_qce_bwmon or usb_model_inputs),
                "UFS native mode requires the original explicit seven-descriptor launch")
        require(type(native_mdss) is bool and (not native_mdss or native_qce_bwmon),
                "UFS MDSS mode requires explicit native QCE/BWMON")
        module = import_pinned_module("cpufreq_ufs_finish_consumer",
                                     args.linux_repo / LINUX_PREFIX / "mm8013_ktz_consumer.py")
        guard = import_pinned_module("cpufreq_ufs_finish_guard",
                                    args.qemu_source / "tb371fc/scripts/model_only.py")
        word_input = verify_native_qfprom_word_reference(
            module, args, before, build, launch, run, retain, native_mdss=native_mdss,
            native_qfprom_word_reference=native_qfprom_word_reference)
        if word_input is not None:
            child["native_qfprom_word_reference_inputs"] = word_input
        videocc_input = verify_native_videocc(
            module, args, before, build, launch, run, retain, native_mdss=native_mdss,
            native_videocc=native_videocc)
        if videocc_input is not None:
            child["native_videocc_inputs"] = videocc_input
        diagnostic_input = verify_l3_icc_diagnostic_inputs(
            module, out, before, build, launch, run, native_mdss=native_mdss,
            l3_icc_diagnostic_inputs=l3_icc_diagnostic_inputs,
                                    l3_icc_memory_snapshot_inputs=l3_icc_memory_snapshot_inputs,
                                    l3_icc_memory_snapshot_extract=l3_icc_memory_snapshot_extract,
            native_qfprom_word_reference=native_qfprom_word_reference, native_videocc=native_videocc, **native_venus_options(native_venus, native_mdss=native_mdss),
            native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus))
        if diagnostic_input is not None:
            child["l3_icc_memory_input_verification" if l3_icc_memory_snapshot_inputs else
                      "l3_icc_diagnostic_input_verification"] = diagnostic_input
        if native_qce_bwmon:
            verify_native_configuration(module, build, launch, run, native_mdss=native_mdss, **native_venus_options(native_venus, native_mdss=native_mdss))
        require(same_json(module.ufs_reference_configuration(True, PROFILE), UFS_CONFIGURATION),
                "Reviewed UFS configuration differs")
        config_raw = regular_read(out / "inputs/icc-bundle/config", 1024 * 1024)
        require(raw_identity(config_raw) == identity_pair(before["bundle_leaves"]["config"]),
                "UFS configuration bytes differ from the qualified bundle")
        config = module.check_ufs_kernel_config(config_raw)
        require(same_json(config, {key: "y" for key in UFS_CONFIG_KEYS}),
                "UFS built-in configuration differs")
        for record in (build, launch, run):
            json_fields(record, {"ufs_reference_configuration": UFS_CONFIGURATION,
                                 "ufs_kernel_config": config}, "UFS build/launch configuration")
        flags = {"guest_checks_completed", "guest_kernel_boot_observed", "guest_pid1_observed"}
        require(type(launch) is dict and type(run) is dict and
                "qemu_launch_attempted" not in launch and flags <= set(launch) and
                all(launch[key] is False for key in flags), "UFS original launch record differs")
        for key, value in launch.items():
            if key not in flags:
                require(key in run and same_json(run[key], value), "UFS shared launch field changed: " + key)
        # The producer copies this field only after whole-profile success.
        # Keep its absence visible in a partial run; do not invent a false value.
        physical_scope = {"present": "physical_hardware_tested" in run}
        child["consumer_physical_hardware_tested"] = physical_scope
        if physical_scope["present"]:
            physical_scope["value"] = run["physical_hardware_tested"]
            require(physical_scope["value"] is False,
                    "Consumer physical_hardware_tested declaration differs")
        json_fields(run, {"qemu_launch_attempted": True, "qemu_binary_unchanged": True,
                          "qemu_exit_code": 0, "guest_kernel_boot_observed": True,
                          "guest_pid1_observed": True, "profile": PROFILE, "qemu": ELF_ID,
                          "qemu_source_commit": QEMU_COMMIT, "qemu_source_tree": QEMU_TREE,
                          "host_hardware_forwarding": False,
                          "tsens_reference_configuration": CONFIGURATION,
                          "icc_kernel_bundle": before["icc_kernel_bundle"],
                          "artifacts": build["artifacts"], "dt_contract": build["dt_contract"]},
                    "Same-run UFS consumer")
        contract = read_json(out / "qemu-artifact-contract.json")
        require(same_json(run.get("qemu_artifact_contract"),
                          {**before["contract"], "contract": contract}), "UFS artifact contract differs")
        for key, relative in (("model_only_guard", "tb371fc/scripts/model_only.py"),
                              ("qemu_board_source", "hw/arm/lenovo-tb371fc.c"),
                              ("tsens_model_source", "hw/misc/qcom-tsens24xx.c")):
            require(same_json(run.get(key), before["sources"]["qemu"]["files"][relative]),
                    "UFS executed model/guard source differs")
        require(same_json(run.get("cpufreq_model_sources"), {
            relative: before["sources"]["qemu"]["files"][relative]
            for relative in ("hw/misc/qcom-cpufreq-hw.c", "hw/misc/qcom-devfreq-fw.c")}),
            "UFS inherited CPUFreq model source differs")
        retain(out / "guest/executable/qemu", ELF_ID)
        names = {"Image", "initramfs.cpio.gz", "consumer.dtb", "round17-baseline.dtb"}
        require(type(run.get("launch_artifacts")) is dict and set(run["launch_artifacts"]) == names,
                "UFS retained launch inventory differs")
        for name in names:
            require(same_json(run["launch_artifacts"][name], build["artifacts"][name]),
                    "UFS retained launch input binding differs")
            retain(out / "guest/launch-artifacts" / name, build["artifacts"][name])
        if usb_model_inputs:
            child["stage"] = "usb-model-inputs"
            child["usb_model_inputs"] = verify_usb_model_inputs(
                module, out, build, launch, run, retain,
                                        native_qce_bwmon=native_qce_bwmon, native_mdss=native_mdss, **native_venus_options(native_venus, native_mdss=native_mdss))
        child["stage"] = "guard-and-descriptors"
        verify_ufs_launch_binding(module, guard, out, run,
                                  usb_reference="usb_reference_configuration" in run,
                                  usb_model_inputs=usb_model_inputs, native_qce_bwmon=native_qce_bwmon, native_mdss=native_mdss,
                                  native_qfprom_word_reference=native_qfprom_word_reference, native_videocc=native_videocc)
        child["stage"] = "serial"
        raw = regular_read(out / "guest/serial.log", 64 * 1024 * 1024)
        serial_id = observation(raw)
        snapshots = run.get("observation_snapshot_identities")
        require(type(snapshots) is dict and same_json(snapshots.get("serial"), serial_id),
                "UFS serial is not the original consumer snapshot")
        child["serial"] = serial_id
        result = module.validate_ufs_reference_log(raw)
        child["serial_result"] = result
        serial = raw.decode("utf-8", errors="strict")
        require("Linux version " + BUNDLE_RELEASE + " " in serial and
                module.BOOT_BANNER in serial and module.MARKER + "step=pid1 actual=1 expected=1" in serial,
                "UFS kernel/PID1 markers differ")
        child["stage"] = "disk"
        final, initial = read_ufs_disk_content(out / "guest/ufs-reference-lun0.raw")
        child["final_disk"], child["initial_disk"] = final, initial
        require(same_json(launch.get("ufs_fixture_initial"), initial) and
                same_json(run.get("ufs_fixture_initial"), initial), "UFS initial disk declaration differs")
        json_fields(run.get("ufs_reference"),
                    {"passed": True, "retained_serial_verified": True, "synthetic_lun": 0,
                     "launch_inputs_verified": True, "host_payload_verified": True,
                     "initial_disk": initial, "final_disk": final, "serial": serial_id, **result},
                    "Original retained UFS child")
        require(result.get("checks_passed") is True and result.get("check_count") == 14 and
                result.get("failure_count") == 0 and final["payload_matches_expected"] and
                final["outside_payload_zero"], "UFS native checks or whole-disk contents failed")
        child["stage"] = "retention"
        retain(out / "guest/serial.log", serial_id)
        for name in ("prepare.json", "inputs/build.json", "guest/launch.json", "guest/run.json",
                     "qemu-artifact-contract.json"):
            retain(out / name, raw_identity(READ_SNAPSHOTS[str((out / name).absolute())]))
        for name, expected in checked.items():
            require(identity(Path(name)) == expected, "A final UFS retained original changed")
        require(same_json(bundle_snapshot(out / "icc-bundle", native_qce_bwmon=native_qce_bwmon, native_mdss=native_mdss, **native_venus_options(native_venus, native_mdss=native_mdss)), before["bundle_leaves"]) and
                same_json(bundle_snapshot(out / "inputs/icc-bundle", native_qce_bwmon=native_qce_bwmon, native_mdss=native_mdss, **native_venus_options(native_venus, native_mdss=native_mdss)), before["bundle_leaves"]),
                "Final UFS ICC inventory changed")
        require(same_json(source_snapshot(args), before["sources"]), "Final UFS source identity changed")
        require(identity(Path(__file__)) == report["orchestrator"] and
                git(Path(__file__).resolve().parents[2], "rev-parse", "HEAD") == report["workflow_commit"] and
                not git(Path(__file__).resolve().parents[2], "status", "--porcelain", "--untracked-files=no"),
                "UFS orchestration source changed")
        if usb_model_inputs:
            require(same_json(verify_usb_model_inputs(module, out, build, launch, run, retain,
                                        native_qce_bwmon=native_qce_bwmon, native_mdss=native_mdss, **native_venus_options(native_venus, native_mdss=native_mdss)),
                              child["usb_model_inputs"]),
                    "UFS model-input files or metadata changed during finish")
        require(same_json(verify_native_qfprom_word_reference(
            module, args, before, build, launch, run, retain, native_mdss=native_mdss,
            native_qfprom_word_reference=native_qfprom_word_reference), word_input),
            "QFPROM source paths or selection changed during UFS finish")
        require(same_json(verify_native_videocc(
            module, args, before, build, launch, run, retain, native_mdss=native_mdss,
            native_videocc=native_videocc), videocc_input),
            "VIDEOCC source paths or selection changed during UFS finish")
        require(same_json(verify_l3_icc_diagnostic_inputs(
            module, out, before, build, launch, run, native_mdss=native_mdss,
            l3_icc_diagnostic_inputs=l3_icc_diagnostic_inputs,
                                    l3_icc_memory_snapshot_inputs=l3_icc_memory_snapshot_inputs,
                                    l3_icc_memory_snapshot_extract=l3_icc_memory_snapshot_extract,
            native_qfprom_word_reference=native_qfprom_word_reference, native_videocc=native_videocc, **native_venus_options(native_venus, native_mdss=native_mdss),
            native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus)), diagnostic_input),
            "L3 diagnostic inputs changed during child finish")
        verify_json_snapshots()
        # The mutable disk was never an immutable pre-launch input. This final
        # post-exit identity only seals the complete content observation above.
        require(identity(out / "guest/ufs-reference-lun0.raw") == identity_pair(final),
                "UFS final disk changed after the complete content read")
        child["retained_receipts"] = {
            name: raw_identity(READ_SNAPSHOTS[str((out / name).absolute())])
            for name in ("prepare.json", "inputs/build.json", "guest/launch.json", "guest/run.json",
                         "qemu-artifact-contract.json")}
        child["retained_receipts"].update({"guest/serial.log": identity_pair(serial_id),
                                          "guest/ufs-reference-lun0.raw": identity_pair(final)})
        if usb_model_inputs:
            child["retained_receipts"].update({name: USB_MODEL_INPUT_ID for name in USB_MODEL_INPUT_PATHS})
            child["usb_model_input_retention_verified"] = True
        if word_input is not None:
            child["native_qfprom_word_reference_retention_verified"] = True
        if videocc_input is not None:
            child["native_videocc_retention_verified"] = True
        child.update(verification_completed=True, stage="completed", source_and_artifacts_unchanged=True,
                     launch_binding_verified=True, retained_serial_verified=True,
                     whole_disk_contents_verified=True, passed=True)
    except Exception as error:
        child["error"] = {"type": type(error).__name__, "message": str(error)[:240]}
    return child


def finish_usb_reference(args, report, before, build, launch, run, common_retained, *,
                         usb_model_inputs=False, native_qce_bwmon=False, native_mdss=False,
                         native_qfprom_word_reference=None, l3_icc_diagnostic_inputs=False,
                         l3_icc_memory_snapshot_inputs=False, l3_icc_memory_snapshot_extract=False, native_videocc=False, native_venus=False,
                         native_venus_firmware_inputs=False, native_venus_firmware_directory=None, l3_icc_trace_window=False):
    """Seal USB metadata independently of both UFS data and CPU/L3 success."""
    out = args.output
    cohort = selected_bundle_cohort(native_venus=native_venus,
                                    l3_icc_memory_snapshot_inputs=l3_icc_memory_snapshot_inputs)
    expected_usb = None if native_venus else MDSS_USB_CONFIGURATION if native_mdss else NATIVE_USB_CONFIGURATION if native_qce_bwmon else USB_CONFIGURATION
    expected_modules = VENUS_MODULES if native_venus else MDSS_MODULES if native_mdss else NATIVE_MODULES if native_qce_bwmon else MODULES
    expected_profile = VENUS_MODULE_PROFILE if native_venus else MDSS_MODULE_PROFILE if native_mdss else NATIVE_MODULE_PROFILE if native_qce_bwmon else "usb21-v1"
    expected_count = VENUS_MODULE_COUNT if native_venus else 28 if native_mdss else 23 if native_qce_bwmon else 21
    native_options = {"native_qce_bwmon": True} if native_qce_bwmon else {}
    if native_mdss:
        native_options["native_mdss"] = True
    child = {"schema": "tb371fc-usb-reference-v1", "phase": "finish", "passed": False,
             "verification_completed": False, "stage": "shared-inputs",
             "configuration": expected_usb,
             "workflow_commit": report["workflow_commit"], "workflow_run_id": report["workflow_run_id"],
             "workflow_run_attempt": report["workflow_run_attempt"],
             "prepare_receipt_sha256": args.prepare_sha256,
             "qemu_source_commit": QEMU_COMMIT, "qemu_source_tree": QEMU_TREE,
             "linux_source_commit": LINUX_COMMIT, "linux_source_tree": LINUX_TREE,
             "bundle_source_run_id": cohort["run_id"], "bundle_source_artifact_id": cohort["artifact_id"],
             "bundle_actual_producer_commit": cohort["producer_commit"],
             "bundle_actual_producer_tree": cohort["producer_tree"],
             "qemu": ELF_ID, "physical_hardware_tested": False,
             "complete_board_qualified": False, "cpu_frequency_qualified_by_this_child": False,
             "ufs_data_qualified_by_this_child": False, "phy_ready_mmio_qualified": False,
             "host_or_gadget_enumeration_qualified": False,
             "usb_transfers_qualified": False, "pd_exchange_or_physical_port_qualified": False,
             "icc_sync_state_qualified": False}
    checked = dict(common_retained)

    def retain(path, wanted):
        expected = identity_pair(wanted)
        require(identity(path) == expected, "USB retained input or observation differs")
        checked[str(Path(path).absolute())] = expected

    try:
        require(type(usb_model_inputs) is bool, "USB model-input selector must be a boolean")
        require(type(native_qce_bwmon) is bool and (not native_qce_bwmon or usb_model_inputs),
                "USB native mode requires its explicit seven-descriptor launch")
        require(type(native_mdss) is bool and (not native_mdss or native_qce_bwmon),
                "USB MDSS mode requires explicit native QCE/BWMON")
        for name, record in (("prepare.json", before), ("inputs/build.json", build),
                             ("guest/launch.json", launch), ("guest/run.json", run)):
            actual = read_json(out / name, args.prepare_sha256 if name == "prepare.json" else None)
            require(same_json(actual, record), "USB argument is not the retained JSON original: " + name)
        require(same_json(source_snapshot(args), before["sources"]), "USB source identity changed")
        module = import_pinned_module("cpufreq_usb_finish_consumer",
                                     args.linux_repo / LINUX_PREFIX / "mm8013_ktz_consumer.py")
        guard = import_pinned_module("cpufreq_usb_finish_guard",
                                    args.qemu_source / "tb371fc/scripts/model_only.py")
        word_input = verify_native_qfprom_word_reference(
            module, args, before, build, launch, run, retain, native_mdss=native_mdss,
            native_qfprom_word_reference=native_qfprom_word_reference)
        if word_input is not None:
            child["native_qfprom_word_reference_inputs"] = word_input
        videocc_input = verify_native_videocc(
            module, args, before, build, launch, run, retain, native_mdss=native_mdss,
            native_videocc=native_videocc)
        if videocc_input is not None:
            child["native_videocc_inputs"] = videocc_input
        diagnostic_input = verify_l3_icc_diagnostic_inputs(
            module, out, before, build, launch, run, native_mdss=native_mdss,
            l3_icc_diagnostic_inputs=l3_icc_diagnostic_inputs,
                                    l3_icc_memory_snapshot_inputs=l3_icc_memory_snapshot_inputs,
                                    l3_icc_memory_snapshot_extract=l3_icc_memory_snapshot_extract,
            native_qfprom_word_reference=native_qfprom_word_reference, native_videocc=native_videocc, **native_venus_options(native_venus, native_mdss=native_mdss),
            native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus))
        if diagnostic_input is not None:
            child["l3_icc_memory_input_verification" if l3_icc_memory_snapshot_inputs else
                      "l3_icc_diagnostic_input_verification"] = diagnostic_input
        if native_qce_bwmon:
            verify_native_configuration(module, build, launch, run, native_mdss=native_mdss, **native_venus_options(native_venus, native_mdss=native_mdss))
        if native_venus:
            native_venus_options(native_venus, native_mdss=native_mdss)
            expected_usb = reviewed_native_venus_base_configurations(
                module, build["native_venus_compile_headers"])["usb"]
            child["configuration"] = expected_usb
        else:
            require(same_json(module.usb_reference_configuration(True, PROFILE, **native_options), expected_usb) and
                    same_json(before.get("usb_reference_configuration"), expected_usb),
                    "Reviewed USB configuration differs")
        require(same_json(module.ufs_reference_configuration(True, PROFILE), UFS_CONFIGURATION),
                "USB combined-launch UFS configuration differs")
        manifest = identity_pair(before["bundle_leaves"]["bundle.json"])
        leaves = {"Image", "config", "signing-certificate.der", "Module.symvers",
                  "modules.builtin", "modules.order", "bundle.json"}
        leaves |= {"modules/" + name for name in expected_modules}
        require((tuple(module.MSM_MODULES) == tuple(MDSS_MODULES) if native_venus else
                 tuple(module.MSM_MODULES if native_mdss else module.BWMON_MODULES if native_qce_bwmon else module.USB_MODULES) ==
                 tuple(expected_modules)) and len(expected_modules) == expected_count and
                len(leaves) == expected_count + 7 and set(before["bundle_leaves"]) == leaves,
                "Explicit USB module cohort/retained leaf inventory differs")
        # This byte-only consumer entry point calls read_cpufreq_bundle with
        # usb_reference=True, then checks the generated header and exact newc cohort.
        bundle, payload = module.check_cpufreq_runtime_payloads(
            out / "inputs", build, manifest["sha256"], usb_reference=True, **native_options,
            **native_qfprom_word_options(native_qfprom_word_reference, native_mdss=native_mdss),
            **l3_icc_payload_options(l3_icc_diagnostic_inputs, l3_icc_memory_snapshot_inputs,
                                     l3_icc_memory_snapshot_extract, native_mdss=native_mdss), **native_videocc_options(native_videocc, native_mdss=native_mdss), **native_venus_options(native_venus, native_mdss=native_mdss),
            native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus))
        require(same_json(bundle, before["icc_kernel_bundle"]) and
                set(payload) == leaves and all(
                    same_json(raw_identity(payload[name]), identity_pair(before["bundle_leaves"][name]))
                    for name in leaves), "USB bundle used different prepared bytes")
        json_fields(bundle, {"manifest": manifest, "module_profile": expected_profile,
                             "producer_commit": cohort["producer_commit"],
                             "producer_tree": cohort["producer_tree"],
                             "source_commit": cohort["source_commit"], "kernel_release": BUNDLE_RELEASE,
                             "new_signed_module_count": expected_count, "old_modules_reused": 0,
                             "producer_signature_verification": True,
                             "consumer_cryptographic_reverification": False,
                             "producer_dependency_closure_verification": True,
                             "consumer_dependency_graph_reverification": False,
                             "physical_or_guest_qualification": False}, "Selected USB cohort qualification")
        config = module.check_usb_kernel_config(payload["config"])
        require(same_json(config, before.get("usb_kernel_config")) and
                same_json(config, bundle.get("usb_required_config")), "USB kernel configuration differs")
        venus = verify_native_venus_inputs(module, out, before, build, launch, run, bundle, payload,
                                           native_venus=native_venus,
            native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus),
            native_qfprom_word_reference=native_qfprom_word_reference,
            native_videocc=native_videocc)
        if native_venus:
            plan = venus["binding"]["base_plans"]["usb"]
            header = module.native_venus_compile_headers(
                venus["record"], venus["root_plan"], manifest["sha256"], venus["probe"]
            )["headers"]["usb-module-plan.h"]
            for path, current in venus["capture"].items():
                retain(Path(path), current["identity"])
        else:
            plan = bundle["usb_module_plan"]
            require(same_json(plan, before.get("usb_module_plan")), "USB prepared module plan differs")
            header = module.usb_module_header(plan, manifest["sha256"], **native_options)
        header_id = raw_identity(header)
        require((native_venus or same_json(header_id, before.get("usb_module_header"))) and
                same_json(header_id, build.get("usb_module_header")) and
                regular_read(out / "inputs/usb-module-plan.h", 64 * 1024) == header,
                "USB compiled module header differs")
        retain(out / "inputs/usb-module-plan.h", header_id)
        dt = module.check_usb_reference_dtb(out / "inputs/consumer.dtb")
        for record in (build, launch, run):
            json_fields(record, {"usb_reference_configuration": expected_usb,
                                 "usb_module_plan": plan, "usb_dt_contract": dt,
                                 "ufs_reference_configuration": UFS_CONFIGURATION},
                        "USB build/launch configuration")
        json_fields(build, {"profile": PROFILE, "build_completed": True, "guest_started": False,
                            "kernel_rebuilt": False, "modules_rebuilt": False,
                            "tsens_reference_configuration": CONFIGURATION,
                            "icc_kernel_bundle": bundle}, "USB input build")
        flags = {"guest_checks_completed", "guest_kernel_boot_observed", "guest_pid1_observed"}
        require("qemu_launch_attempted" not in launch and flags <= set(launch) and
                all(launch[key] is False for key in flags) and
                type(run.get("guest_checks_completed")) is bool, "USB original launch record differs")
        for key, value in launch.items():
            if key not in flags:
                require(key in run and same_json(run[key], value), "USB shared launch field changed: " + key)
        # Only the successful whole-profile producer adds this declaration.
        # Record absence without manufacturing a false value in a partial run.
        physical_scope = {"present": "physical_hardware_tested" in run}
        child["consumer_physical_hardware_tested"] = physical_scope
        if physical_scope["present"]:
            physical_scope["value"] = run["physical_hardware_tested"]
            require(physical_scope["value"] is False,
                    "Consumer physical_hardware_tested declaration differs")
        json_fields(run, {"qemu_launch_attempted": True, "qemu_binary_unchanged": True,
                          "qemu_exit_code": 0, "guest_kernel_boot_observed": True,
                          "guest_pid1_observed": True, "profile": PROFILE, "qemu": ELF_ID,
                          "qemu_source_commit": QEMU_COMMIT, "qemu_source_tree": QEMU_TREE,
                          "host_hardware_forwarding": False,
                          "tsens_reference_configuration": CONFIGURATION,
                          "icc_kernel_bundle": bundle, "artifacts": build["artifacts"],
                          "dt_contract": build["dt_contract"]}, "Same-run USB consumer")
        require(same_json(before.get("qemu"), ELF_ID), "USB prepared ELF identity differs")
        contract = read_json(out / "qemu-artifact-contract.json")
        require(same_json(run.get("qemu_artifact_contract"),
                          {**before["contract"], "contract": contract}), "USB artifact contract differs")
        for key, relative in (("model_only_guard", "tb371fc/scripts/model_only.py"),
                              ("qemu_board_source", "hw/arm/lenovo-tb371fc.c"),
                              ("tsens_model_source", "hw/misc/qcom-tsens24xx.c")):
            require(same_json(run.get(key), before["sources"]["qemu"]["files"][relative]),
                    "USB executed model/guard source differs")
        require(same_json(run.get("cpufreq_model_sources"), {
            relative: before["sources"]["qemu"]["files"][relative]
            for relative in ("hw/misc/qcom-cpufreq-hw.c", "hw/misc/qcom-devfreq-fw.c")}),
            "USB inherited CPUFreq model source differs")
        retain(out / "qemu-artifact-contract.json", before["contract"])
        retain(out / "guest/executable/qemu", ELF_ID)
        names = {"Image", "initramfs.cpio.gz", "consumer.dtb", "round17-baseline.dtb"}
        require(type(build.get("artifacts")) is dict and set(build["artifacts"]) == names | {"init"} and
                type(run.get("launch_artifacts")) is dict and set(run["launch_artifacts"]) == names,
                "USB retained input inventory differs")
        for name, expected in build["artifacts"].items():
            retain(out / "inputs" / name, expected)
        for name in names:
            require(same_json(run["launch_artifacts"][name], build["artifacts"][name]),
                    "USB retained launch input binding differs")
            retain(out / "guest/launch-artifacts" / name, build["artifacts"][name])

        if usb_model_inputs:
            child["stage"] = "usb-model-inputs"
            child["usb_model_inputs"] = verify_usb_model_inputs(
                module, out, build, launch, run, retain,
                                        native_qce_bwmon=native_qce_bwmon, native_mdss=native_mdss, **native_venus_options(native_venus, native_mdss=native_mdss))
        child["stage"] = "guard-and-descriptors"
        paths = {name: out / "guest/launch-artifacts" / name for name in names}
        executable, disk = out / "guest/executable/qemu", out / "guest/ufs-reference-lun0.raw"
        expected = module.command(executable, out / "guest/launch-artifacts", artifact_paths=paths,
                                  profile=PROFILE, pdc_trace=out / "guest/pdc-mmio.log",
                                  tsens_configuration=CONFIGURATION, ufs_disk=disk, usb_reference=True,
                                  **({"usb_model_input": out / USB_MODEL_INPUT_PATHS[1]}
                                     if usb_model_inputs else {}),
                                  **native_command_options(native_qce_bwmon, native_mdss=native_mdss),
                                  **native_qfprom_word_options(native_qfprom_word_reference,
                                                              native_mdss=native_mdss), **native_videocc_options(native_videocc, native_mdss=native_mdss))
        # The actual guard mutates this original-path argv. Validate first;
        # only then compare and apply the original six descriptor bindings.
        guard.validate_command(expected)
        require(same_json(run.get("guard_validated_argv"), expected),
                "USB validated original launch argv differs")
        fds = run.get("launch_fds")
        require(type(fds) is dict and set(fds) == names and
                all(type(value) is int and value >= 3 for value in fds.values()) and
                type(run.get("qemu_fd")) is int and run["qemu_fd"] >= 3 and
                type(run.get("ufs_fixture_fd")) is int and run["ufs_fixture_fd"] >= 3 and
                len({run["qemu_fd"], run["ufs_fixture_fd"], *fds.values()}) == 6,
                "USB launch descriptor binding differs")
        bound = module.bind_command_descriptors(
            expected, {"path": executable, "fd": run["qemu_fd"]},
            {name: {"path": paths[name], "fd": fds[name]} for name in names})
        bound = module.bind_ufs_fixture_descriptor(bound, {"path": disk, "fd": run["ufs_fixture_fd"]})
        if usb_model_inputs:
            bound = bind_usb_model_input_launch(module, out, run, bound)
        require(same_json(run.get("argv"), bound),
                "USB executed argv differs from the validated descriptor binding")

        child["stage"] = "serial"
        raw = regular_read(out / "guest/serial.log", 64 * 1024 * 1024)
        serial_id = observation(raw)
        snapshots = run.get("observation_snapshot_identities")
        require(type(snapshots) is dict and same_json(snapshots.get("serial"), serial_id),
                "USB serial is not the original consumer snapshot")
        if native_venus:
            result = module.validate_native_venus_usb_log(
                raw, venus["record"], venus["root_plan"], manifest["sha256"], venus["probe"])
        else:
            result = module.validate_usb_reference_log(raw, plan, manifest["sha256"], **native_options)
        serial = raw.decode("utf-8", errors="strict")
        require("Linux version " + BUNDLE_RELEASE + " " in serial and
                module.BOOT_BANNER in serial and module.MARKER + "step=pid1 actual=1 expected=1" in serial,
                "USB kernel/PID1 markers differ")
        json_fields(result, {"checks_passed": True, "failure_count": 0,
                             "record_count": 49 + len(plan["modules"]),
                             "hidden_role_attribute_read": False,
                             "class_device_of_node_assumed": False,
                             "phy_ready_mmio_qualified": False,
                             "host_or_gadget_enumeration_qualified": False,
                             "pd_exchange_or_physical_port_qualified": False}, "USB finite native observations")
        expected_child = {"passed": True, "launch_inputs_verified": True,
                          "retained_serial_verified": True, "retained_bundle_verified": True,
                          "scope": "native module loads, provider/class links and a finite no-peer observation",
                          "serial": serial_id, **result, "boot_and_pid1_observed": True}
        require(same_json(run.get("usb_reference"), expected_child), "Original retained USB child differs")
        child.update(serial=serial_id, serial_result=result, module_plan=plan,
                     module_header=header_id, kernel_config=config, usb_dt_contract=dt)
        child["stage"] = "retention"
        retain(out / "guest/serial.log", serial_id)
        retain(out / "inputs/usb-module-plan.h", header_id)
        for directory in ("icc-bundle", "inputs/icc-bundle"):
            require(same_json(bundle_snapshot(out / directory, native_qce_bwmon=native_qce_bwmon, native_mdss=native_mdss, **native_venus_options(native_venus, native_mdss=native_mdss)), before["bundle_leaves"]),
                    "Final USB ICC inventory changed")
            for name, wanted in before["bundle_leaves"].items():
                retain(out / directory / name, wanted)
        receipt_names = ("prepare.json", "inputs/build.json", "guest/launch.json", "guest/run.json",
                         "qemu-artifact-contract.json")
        for name in receipt_names:
            retain(out / name, raw_identity(READ_SNAPSHOTS[str((out / name).absolute())]))
        for name, wanted in checked.items():
            require(identity(Path(name)) == wanted, "A final USB retained original changed")
        require(same_json(source_snapshot(args), before["sources"]), "Final USB source identity changed")
        require(identity(Path(__file__)) == report["orchestrator"] and
                git(Path(__file__).resolve().parents[2], "rev-parse", "HEAD") == report["workflow_commit"] and
                not git(Path(__file__).resolve().parents[2], "status", "--porcelain", "--untracked-files=no"),
                "USB orchestration source changed")
        if usb_model_inputs:
            require(same_json(verify_usb_model_inputs(module, out, build, launch, run, retain,
                                        native_qce_bwmon=native_qce_bwmon, native_mdss=native_mdss, **native_venus_options(native_venus, native_mdss=native_mdss)),
                              child["usb_model_inputs"]),
                    "USB model-input files or metadata changed during finish")
        require(same_json(verify_native_qfprom_word_reference(
            module, args, before, build, launch, run, retain, native_mdss=native_mdss,
            native_qfprom_word_reference=native_qfprom_word_reference), word_input),
            "QFPROM source paths or selection changed during USB finish")
        require(same_json(verify_native_videocc(
            module, args, before, build, launch, run, retain, native_mdss=native_mdss,
            native_videocc=native_videocc), videocc_input),
            "VIDEOCC source paths or selection changed during USB finish")
        require(same_json(verify_l3_icc_diagnostic_inputs(
            module, out, before, build, launch, run, native_mdss=native_mdss,
            l3_icc_diagnostic_inputs=l3_icc_diagnostic_inputs,
                                    l3_icc_memory_snapshot_inputs=l3_icc_memory_snapshot_inputs,
                                    l3_icc_memory_snapshot_extract=l3_icc_memory_snapshot_extract,
            native_qfprom_word_reference=native_qfprom_word_reference, native_videocc=native_videocc, **native_venus_options(native_venus, native_mdss=native_mdss),
            native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus)), diagnostic_input),
            "L3 diagnostic inputs changed during child finish")
        verify_json_snapshots()
        child["retained_receipts"] = {
            name: raw_identity(READ_SNAPSHOTS[str((out / name).absolute())]) for name in receipt_names}
        child["retained_receipts"].update({"guest/serial.log": identity_pair(serial_id),
                                          "inputs/usb-module-plan.h": header_id})
        if usb_model_inputs:
            child["retained_receipts"].update({name: USB_MODEL_INPUT_ID for name in USB_MODEL_INPUT_PATHS})
            child["usb_model_input_retention_verified"] = True
        if word_input is not None:
            child["native_qfprom_word_reference_retention_verified"] = True
        if videocc_input is not None:
            child["native_videocc_retention_verified"] = True
        child.update(verification_completed=True, stage="completed", source_and_artifacts_unchanged=True,
                     launch_binding_verified=True, retained_serial_verified=True,
                     retained_bundle_verified=True, retained_module_header_verified=True, passed=True)
    except Exception as error:
        child["error"] = {"type": type(error).__name__, "message": str(error)[:240]}
    return child



def verify_native_inputs(module, out, before, build, launch, run, retain, *, native_mdss=False,
                         native_qfprom_word_reference=None, l3_icc_diagnostic_inputs=False,
                         l3_icc_memory_snapshot_inputs=False, l3_icc_memory_snapshot_extract=False, native_videocc=False, native_venus=False,
                         native_venus_firmware_inputs=False, native_venus_firmware_directory=None, l3_icc_trace_window=False):
    """Bind current input bytes and producer claims without reopening runtime FDs."""
    cohort = selected_bundle_cohort(native_venus=native_venus,
                                    l3_icc_memory_snapshot_inputs=l3_icc_memory_snapshot_inputs)
    require(type(native_mdss) is bool, "MDSS native-input selector must be boolean")
    native_videocc_options(native_videocc, native_mdss=native_mdss)
    native_venus_options(native_venus, native_mdss=native_mdss)
    expected_configuration = (reviewed_native_venus_base_configurations(
        module, build["native_venus_compile_headers"])["qbw"] if native_venus else
        MDSS_NATIVE_CONFIGURATION if native_mdss else NATIVE_CONFIGURATION)
    expected_profile = VENUS_MODULE_PROFILE if native_venus else MDSS_MODULE_PROFILE if native_mdss else NATIVE_MODULE_PROFILE
    expected_leaves = VENUS_BUNDLE_LEAVES if native_venus else MDSS_BUNDLE_LEAVES if native_mdss else NATIVE_BUNDLE_LEAVES
    expected_count = VENUS_MODULE_COUNT if native_venus else 28 if native_mdss else 23
    verify_native_configuration(module, build, launch, run, native_mdss=native_mdss, **native_venus_options(native_venus, native_mdss=native_mdss))
    if not native_venus:
        require(same_json(before.get("native_qce_bwmon_configuration"), expected_configuration),
                "Native preparation selector differs")
    manifest = identity_pair(before["bundle_leaves"]["bundle.json"])
    if native_venus:
        bundle, payload = module.check_native_venus_payloads(
            out / "inputs", build, manifest["sha256"],
            native_qfprom_word_reference=native_qfprom_word_reference, native_videocc=native_videocc,
            native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus))
    else:
        bundle, payload = module.check_native_qbw_payloads(
            out / "inputs", build, manifest["sha256"], native_mdss=native_mdss,
            **native_qfprom_word_options(native_qfprom_word_reference, native_mdss=native_mdss),
            **l3_icc_payload_options(l3_icc_diagnostic_inputs, l3_icc_memory_snapshot_inputs,
                                         l3_icc_memory_snapshot_extract, native_mdss=native_mdss), **native_videocc_options(native_videocc, native_mdss=native_mdss))
    require(same_json(bundle, before["icc_kernel_bundle"]) and
            set(payload) == expected_leaves and
            all(same_json(raw_identity(payload[name]), identity_pair(before["bundle_leaves"][name]))
                for name in expected_leaves), "Native inputs are not the qualified same-cohort bytes")
    json_fields(bundle, {
        "manifest": manifest, "module_profile": expected_profile,
        "producer_commit": cohort["producer_commit"], "producer_tree": cohort["producer_tree"],
        "source_commit": cohort["source_commit"], "kernel_release": BUNDLE_RELEASE,
        "new_signed_module_count": expected_count, "old_modules_reused": 0,
        "producer_signature_verification": True, "consumer_cryptographic_reverification": False,
        "producer_dependency_closure_verification": True,
        "consumer_dependency_graph_reverification": False,
        "physical_or_guest_qualification": False}, "Native signed-cohort association")
    venus = verify_native_venus_inputs(module, out, before, build, launch, run, bundle, payload,
                                       native_venus=native_venus,
        native_venus_firmware_inputs=native_venus_firmware_inputs,
        native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus),
        native_qfprom_word_reference=native_qfprom_word_reference,
        native_videocc=native_videocc)
    if native_venus:
        usb_plan, plan = (venus["binding"]["base_plans"][key] for key in ("usb", "qbw"))
        probe = venus["probe"]
        for path, current in venus["capture"].items():
            retain(Path(path), current["identity"])
    else:
        usb_plan, plan = bundle["usb_module_plan"], bundle["native_qce_bwmon_plan"]
        require(same_json(usb_plan, before.get("usb_module_plan")) and
                same_json(plan, before.get("native_qce_bwmon_plan")), "Native prepared DAG differs")
        probe = module.native_qbw_elf(regular_read(out / "inputs" / NATIVE_PROBE, 1024 * 1024))
    source_inputs = {name: before["sources"]["linux"]["files"][LINUX_PREFIX + name]
                     for name in NATIVE_SOURCES}
    if native_venus:
        native_header = venus["binding"]["header_identities"]["native-qce-bwmon-plan.h"]
        usb_header = venus["binding"]["header_identities"]["usb-module-plan.h"]
    else:
        native_header = raw_identity(module.native_qbw_header(plan, usb_plan, manifest["sha256"], probe, native_mdss=native_mdss))
        usb_header = raw_identity(module.usb_module_header(
            usb_plan, manifest["sha256"], native_qce_bwmon=True, native_mdss=native_mdss))
    dt = module.check_native_qbw_dtb(out / "inputs/consumer.dtb", NATIVE_SID)
    for label, record in (("build", build), ("launch", launch), ("run", run)):
        json_fields(record, {
            "native_qce_bwmon_plan": plan, "native_qce_bwmon_probe": probe,
            "native_qce_bwmon_header": native_header, "native_qce_bwmon_sources": source_inputs,
            "native_qce_bwmon_dt": dt, "usb_module_plan": usb_plan,
            "icc_kernel_bundle": bundle}, "Native " + label + " input association")
    require(same_json(build.get("usb_module_header"), usb_header) and
            (native_venus or same_json(before.get("usb_module_header"), usb_header)),
            "Native USB header does not bind its actual selected manifest")
    model_sources = {path: before["sources"]["qemu"]["files"][path] for path in (
        "hw/misc/qcom-sm8250-qce-bam-sha256.c", "hw/misc/qcom-sm8250-bwmon.c")}
    for record in (launch, run):
        json_fields(record, {
            "native_qce_bwmon_model_sources": model_sources,
            "native_qce_bwmon_probe_transport":
                "standalone ELF is a retained executable leaf in the original initramfs descriptor; no extra fd"},
            "Native executed model/probe transport")
    # The producer checked these eight named files while it owned the launch.
    # This second observer captures its own current inode/content observations.
    # It does not claim to have observed the closed runtime descriptors.
    capture = module.native_qbw_capture(out / "inputs", build)
    require(type(capture) is dict and len(capture) == 8, "Native current input capture differs")
    for record in (launch, run):
        claimed = record.get("native_qce_bwmon_input_capture")
        require(type(claimed) is dict and set(claimed) == set(capture),
                "Native producer input-capture inventory differs")
        for path, current in capture.items():
            require(type(claimed[path]) is dict and
                    set(claimed[path]) == {"identity", "stat"} and
                    same_json(claimed[path]["identity"], current["identity"]) and
                    type(claimed[path]["stat"]) is dict and
                    set(claimed[path]["stat"]) == set(current["stat"]) and
                    all(type(value) is int for value in claimed[path]["stat"].values()) and
                    same_json(claimed[path], current),
                    "Native producer capture differs from the current named-file observation")
    for path, current in capture.items():
        retain(Path(path), current["identity"])
    return {"bundle": bundle, "usb_plan": usb_plan, "plan": plan, "probe": probe,
            "sources": source_inputs, "native_header": native_header, "usb_header": usb_header,
            "dt": dt, "capture": capture, "manifest": manifest,
            "runtime_fd_inode_independently_reverified": False,
            "producer_same_inode_claim_independently_reverified": False,
            **({"venus": venus} if native_venus else {})}


def finish_native_references(args, report, before, build, launch, run, common_retained, *, native_mdss=False,
                             native_qfprom_word_reference=None, l3_icc_diagnostic_inputs=False,
                             l3_icc_memory_snapshot_inputs=False, l3_icc_memory_snapshot_extract=False, native_videocc=False, native_venus=False,
                             native_venus_firmware_inputs=False, native_venus_firmware_directory=None, l3_icc_trace_window=False):
    """Seal QCE and BWMON separately before the unchanged whole-profile gates."""
    require(type(native_mdss) is bool, "MDSS native-child selector must be boolean")
    expected_configuration = None if native_venus else MDSS_NATIVE_CONFIGURATION if native_mdss else NATIVE_CONFIGURATION
    out = args.output
    cohort = selected_bundle_cohort(native_venus=native_venus,
                                    l3_icc_memory_snapshot_inputs=l3_icc_memory_snapshot_inputs)
    definitions = (
        ("qce_native_hash", "tb371fc-native-qce-hash-finish-v1",
         "binding and three exact-driver userspace digest vectors", "qce_checks_passed"),
        ("bwmon_native", "tb371fc-native-bwmon-finish-v1",
         "two native driver/OF/module bindings; no traffic qualification", "bwmon_checks_passed"),
    )
    children = {}
    for key, schema, scope, _ in definitions:
        children[key] = {
            "schema": schema, "phase": "finish", "passed": False, "verification_completed": False,
            "stage": "shared-inputs", "scope": scope, "configuration": expected_configuration,
            "workflow_commit": report["workflow_commit"], "workflow_run_id": report["workflow_run_id"],
            "workflow_run_attempt": report["workflow_run_attempt"],
            "prepare_receipt_sha256": args.prepare_sha256, "qemu": ELF_ID,
            "qemu_source_commit": QEMU_COMMIT, "qemu_source_tree": QEMU_TREE,
            "linux_source_commit": LINUX_COMMIT, "linux_source_tree": LINUX_TREE,
            "bundle_source_run_id": cohort["run_id"], "bundle_source_artifact_id": cohort["artifact_id"],
            "bundle_actual_producer_commit": cohort["producer_commit"],
            "bundle_actual_producer_tree": cohort["producer_tree"],
            "cpu_frequency_qualified_by_this_child": False,
            "runtime_fd_inode_independently_reverified": False,
            "runtime_pass_fds_independently_observed": False,
            "producer_same_inode_claim_independently_reverified": False,
            **{name: False for name in NATIVE_FALSE_FIELDS},
        }
    checked = dict(common_retained)

    def retain(path, wanted):
        expected = identity_pair(wanted)
        require(identity(path) == expected, "Native retained original differs")
        checked[str(Path(path).absolute())] = expected

    def stage(value):
        for child in children.values():
            child["stage"] = value

    try:
        for name, record in (("prepare.json", before), ("inputs/build.json", build),
                             ("guest/launch.json", launch), ("guest/run.json", run)):
            original = read_json(out / name, args.prepare_sha256 if name == "prepare.json" else None)
            require(same_json(original, record), "Native argument differs from retained JSON: " + name)
        require(same_json(source_snapshot(args), before["sources"]), "Native source identity changed")
        module = import_pinned_module("cpufreq_native_finish_consumer",
                                     args.linux_repo / LINUX_PREFIX / "mm8013_ktz_consumer.py")
        guard = import_pinned_module("cpufreq_native_finish_guard",
                                    args.qemu_source / "tb371fc/scripts/model_only.py")
        word_input = verify_native_qfprom_word_reference(
            module, args, before, build, launch, run, retain, native_mdss=native_mdss,
            native_qfprom_word_reference=native_qfprom_word_reference)
        if word_input is not None:
            for child in children.values():
                child["native_qfprom_word_reference_inputs"] = word_input
        videocc_input = verify_native_videocc(
            module, args, before, build, launch, run, retain, native_mdss=native_mdss,
            native_videocc=native_videocc)
        if videocc_input is not None:
            for child in children.values():
                child["native_videocc_inputs"] = videocc_input
        diagnostic_input = verify_l3_icc_diagnostic_inputs(
            module, out, before, build, launch, run, native_mdss=native_mdss,
            l3_icc_diagnostic_inputs=l3_icc_diagnostic_inputs,
                                    l3_icc_memory_snapshot_inputs=l3_icc_memory_snapshot_inputs,
                                    l3_icc_memory_snapshot_extract=l3_icc_memory_snapshot_extract,
            native_qfprom_word_reference=native_qfprom_word_reference, native_videocc=native_videocc, **native_venus_options(native_venus, native_mdss=native_mdss),
            native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus))
        if diagnostic_input is not None:
            for child in children.values():
                child["l3_icc_memory_input_verification" if l3_icc_memory_snapshot_inputs else
                      "l3_icc_diagnostic_input_verification"] = diagnostic_input
        json_fields(build, {"profile": PROFILE, "build_completed": True, "guest_started": False,
                            "kernel_rebuilt": False, "modules_rebuilt": False,
                            "tsens_reference_configuration": CONFIGURATION,
                            "icc_kernel_bundle": before["icc_kernel_bundle"]}, "Native input build")
        flags = {"guest_checks_completed", "guest_kernel_boot_observed", "guest_pid1_observed"}
        require(type(launch) is dict and type(run) is dict and "qemu_launch_attempted" not in launch and
                flags <= set(launch) and all(launch[key] is False for key in flags) and
                type(run.get("guest_checks_completed")) is bool, "Native original launch record differs")
        for key, value in launch.items():
            if key not in flags:
                require(key in run and same_json(run[key], value), "Native shared launch field changed: " + key)
        physical = {"present": "physical_hardware_tested" in run}
        if physical["present"]:
            physical["value"] = run["physical_hardware_tested"]
            require(physical["value"] is False, "Native consumer physical scope differs")
        for child in children.values():
            child["consumer_physical_hardware_tested"] = dict(physical)
        json_fields(run, {"qemu_launch_attempted": True, "qemu_binary_unchanged": True,
                          "qemu_exit_code": 0, "guest_kernel_boot_observed": True, "guest_pid1_observed": True,
                          "profile": PROFILE, "qemu": ELF_ID, "qemu_source_commit": QEMU_COMMIT,
                          "qemu_source_tree": QEMU_TREE, "host_hardware_forwarding": False,
                          "tsens_reference_configuration": CONFIGURATION,
                          "icc_kernel_bundle": before["icc_kernel_bundle"],
                          "artifacts": build["artifacts"], "dt_contract": build["dt_contract"]},
                    "Same-run native consumer")
        require(same_json(before.get("qemu"), ELF_ID), "Native prepared ELF identity differs")
        contract = read_json(out / "qemu-artifact-contract.json")
        require(same_json(run.get("qemu_artifact_contract"),
                          {**before["contract"], "contract": contract}), "Native artifact contract differs")
        for key, relative in (("model_only_guard", "tb371fc/scripts/model_only.py"),
                              ("qemu_board_source", "hw/arm/lenovo-tb371fc.c"),
                              ("tsens_model_source", "hw/misc/qcom-tsens24xx.c")):
            require(same_json(run.get(key), before["sources"]["qemu"]["files"][relative]),
                    "Native executed model/guard source differs")
        require(same_json(run.get("cpufreq_model_sources"), {
            path: before["sources"]["qemu"]["files"][path]
            for path in ("hw/misc/qcom-cpufreq-hw.c", "hw/misc/qcom-devfreq-fw.c")}),
            "Native inherited CPUFreq model source differs")
        retain(out / "qemu-artifact-contract.json", before["contract"])
        retain(out / "guest/executable/qemu", ELF_ID)
        names = {"Image", "initramfs.cpio.gz", "consumer.dtb", "round17-baseline.dtb"}
        require(type(build.get("artifacts")) is dict and set(build["artifacts"]) == names | {"init"} and
                type(run.get("launch_artifacts")) is dict and set(run["launch_artifacts"]) == names,
                "Native launch inventory differs")
        for name, wanted in build["artifacts"].items():
            retain(out / "inputs" / name, wanted)
        for name in names:
            require(same_json(run["launch_artifacts"][name], build["artifacts"][name]),
                    "Native launch input binding differs")
            retain(out / "guest/launch-artifacts" / name, build["artifacts"][name])
        stage("native-inputs")
        inputs = verify_native_inputs(module, out, before, build, launch, run, retain, native_mdss=native_mdss,
                                      native_qfprom_word_reference=native_qfprom_word_reference,
                                      l3_icc_diagnostic_inputs=l3_icc_diagnostic_inputs,
                                    l3_icc_memory_snapshot_inputs=l3_icc_memory_snapshot_inputs,
                                    l3_icc_memory_snapshot_extract=l3_icc_memory_snapshot_extract, native_videocc=native_videocc, **native_venus_options(native_venus, native_mdss=native_mdss),
            native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus))
        usb_input = verify_usb_model_inputs(module, out, build, launch, run, retain,
                                            native_qce_bwmon=True, native_mdss=native_mdss, **native_venus_options(native_venus, native_mdss=native_mdss))
        stage("guard-and-descriptors")
        verify_ufs_launch_binding(module, guard, out, run, usb_reference=True,
                                  usb_model_inputs=True, native_qce_bwmon=True, native_mdss=native_mdss,
                                  native_qfprom_word_reference=native_qfprom_word_reference, native_videocc=native_videocc)
        stage("serial")
        raw = regular_read(out / "guest/serial.log", 64 * 1024 * 1024)
        serial_id = observation(raw)
        snapshot = run.get("observation_snapshot_identities")
        require(type(snapshot) is dict and same_json(snapshot.get("serial"), serial_id),
                "Native serial is not the original consumer snapshot")
        serial = raw.decode("utf-8", errors="strict")
        require("Linux version " + BUNDLE_RELEASE + " " in serial and module.BOOT_BANNER in serial and
                module.MARKER + "step=pid1 actual=1 expected=1" in serial,
                "Native kernel/PID1 markers differ")
        if native_venus:
            venus = inputs["venus"]
            expected_configuration = venus["configurations"]["qbw"]
            for child in children.values():
                child["configuration"] = expected_configuration
            actual = module.validate_native_venus_qbw_log(
                raw, venus["record"], venus["root_plan"], inputs["manifest"]["sha256"], inputs["probe"],
                probe_parser_identity=inputs["sources"]["qce_native_hash_probe.py"])
        else:
            actual = module.validate_native_qbw_log(
                raw, inputs["plan"], inputs["usb_plan"], inputs["manifest"]["sha256"], inputs["probe"],
                probe_parser_identity=inputs["sources"]["qce_native_hash_probe.py"], native_mdss=native_mdss)
        require(all(actual.get(key) is False for key in (
            "dma_trace_observed", "irq_delivery_observed", "bwmon_traffic_accounted",
            "bwmon_governor_loop_qualified")), "Native observations promoted unobserved hardware behavior")
        producer_ok = {}
        for key, _, scope, predicate in definitions:
            require(type(actual.get(predicate)) is bool, "Native observed predicate is not boolean")
            child = children[key]
            child.update(serial=serial_id, observation=actual, module_plan=inputs["plan"],
                         usb_module_plan=inputs["usb_plan"], probe=inputs["probe"],
                         native_header=inputs["native_header"], sources=inputs["sources"],
                         native_dt_contract=inputs["dt"], usb_model_inputs=usb_input)
            expected = {"passed": actual[predicate], "scope": scope, "launch_inputs_verified": True,
                        "retained_inputs_verified": True, "retained_serial_verified": True,
                        "retained_bundle_verified": True, "serial": serial_id, "observation": actual,
                        "boot_and_pid1_observed": True, **{field: False for field in NATIVE_FALSE_FIELDS}}
            producer_ok[key] = same_json(run.get(key), expected)
            child["producer_child_matches_original"] = producer_ok[key]
            child["checks_passed"] = actual[predicate]
            if not producer_ok[key]:
                child["error"] = {"type": "ValueError", "message": "Original retained native child differs"}
        stage("retention")
        retain(out / "guest/serial.log", serial_id)
        for directory in ("icc-bundle", "inputs/icc-bundle"):
            require(same_json(bundle_snapshot(out / directory, native_qce_bwmon=True, native_mdss=native_mdss, **native_venus_options(native_venus, native_mdss=native_mdss)),
                              before["bundle_leaves"]), "Final native bundle inventory changed")
            for name, wanted in before["bundle_leaves"].items():
                retain(out / directory / name, wanted)
        receipt_names = ("prepare.json", "inputs/build.json", "guest/launch.json", "guest/run.json",
                         "qemu-artifact-contract.json")
        for name in receipt_names:
            retain(out / name, raw_identity(READ_SNAPSHOTS[str((out / name).absolute())]))
        for path, wanted in checked.items():
            require(identity(Path(path)) == wanted, "A final native retained original changed")
        require(same_json(source_snapshot(args), before["sources"]), "Final native source identity changed")
        require(identity(Path(__file__)) == report["orchestrator"] and
                git(Path(__file__).resolve().parents[2], "rev-parse", "HEAD") == report["workflow_commit"] and
                not git(Path(__file__).resolve().parents[2], "status", "--porcelain", "--untracked-files=no"),
                "Native orchestration source changed")
        require(same_json(verify_native_inputs(module, out, before, build, launch, run, retain, native_mdss=native_mdss,
                                      native_qfprom_word_reference=native_qfprom_word_reference,
                                      l3_icc_diagnostic_inputs=l3_icc_diagnostic_inputs,
                                    l3_icc_memory_snapshot_inputs=l3_icc_memory_snapshot_inputs,
                                    l3_icc_memory_snapshot_extract=l3_icc_memory_snapshot_extract, native_videocc=native_videocc, **native_venus_options(native_venus, native_mdss=native_mdss),
            native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus)), inputs),
                "Native input path inode/content changed during finish")
        require(same_json(verify_usb_model_inputs(module, out, build, launch, run, retain,
                                                 native_qce_bwmon=True, native_mdss=native_mdss, **native_venus_options(native_venus, native_mdss=native_mdss)), usb_input),
                "Native USB model-input paths or metadata changed during finish")
        require(same_json(verify_native_qfprom_word_reference(
            module, args, before, build, launch, run, retain, native_mdss=native_mdss,
            native_qfprom_word_reference=native_qfprom_word_reference), word_input),
            "QFPROM source paths or selection changed during native finish")
        require(same_json(verify_native_videocc(
            module, args, before, build, launch, run, retain, native_mdss=native_mdss,
            native_videocc=native_videocc), videocc_input),
            "VIDEOCC source paths or selection changed during native finish")
        require(same_json(verify_l3_icc_diagnostic_inputs(
            module, out, before, build, launch, run, native_mdss=native_mdss,
            l3_icc_diagnostic_inputs=l3_icc_diagnostic_inputs,
                                    l3_icc_memory_snapshot_inputs=l3_icc_memory_snapshot_inputs,
                                    l3_icc_memory_snapshot_extract=l3_icc_memory_snapshot_extract,
            native_qfprom_word_reference=native_qfprom_word_reference, native_videocc=native_videocc, **native_venus_options(native_venus, native_mdss=native_mdss),
            native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus)), diagnostic_input),
            "L3 diagnostic inputs changed during child finish")
        verify_json_snapshots()
        for key, _, _, predicate in definitions:
            child = children[key]
            child["retained_receipts"] = {
                name: raw_identity(READ_SNAPSHOTS[str((out / name).absolute())]) for name in receipt_names}
            child["retained_receipts"].update({
                "guest/serial.log": identity_pair(serial_id),
                "inputs/" + NATIVE_PROBE: inputs["probe"],
                "inputs/native-qce-bwmon-plan.h": inputs["native_header"],
                "inputs/usb-module-plan.h": inputs["usb_header"],
                **{name: USB_MODEL_INPUT_ID for name in USB_MODEL_INPUT_PATHS}})
            if word_input is not None:
                child["native_qfprom_word_reference_retention_verified"] = True
            if videocc_input is not None:
                child["native_videocc_retention_verified"] = True
            child.update(verification_completed=True, stage="completed",
                         source_and_artifacts_unchanged=True, launch_binding_verified=True,
                         retained_serial_verified=True, retained_bundle_verified=True,
                         retained_inputs_verified=True,
                         current_named_files_independently_reread=True,
                         passed=bool(producer_ok[key] and actual[predicate]))
            if not actual[predicate] and "error" not in child:
                child["error"] = {"type": "NativeCheckFailed", "message": "Native child predicate is false"}
    except Exception as error:
        for child in children.values():
            child["passed"] = False
            child["error"] = {"type": type(error).__name__, "message": str(error)[:240]}
    return children


def verify_mdss_inputs(module, out, before, build, launch, run, retain, *,
                       native_qfprom_word_reference=None, l3_icc_diagnostic_inputs=False,
                       l3_icc_memory_snapshot_inputs=False, l3_icc_memory_snapshot_extract=False, native_videocc=False, native_venus=False,
                       native_venus_firmware_inputs=False, native_venus_firmware_directory=None, l3_icc_trace_window=False):
    """Bind MSM28 plans, actual compiled headers and the unchanged full-DT parent chain."""
    inputs = verify_native_inputs(module, out, before, build, launch, run, retain,
                                  native_mdss=True,
                                  native_qfprom_word_reference=native_qfprom_word_reference,
                                  l3_icc_diagnostic_inputs=l3_icc_diagnostic_inputs,
                                    l3_icc_memory_snapshot_inputs=l3_icc_memory_snapshot_inputs,
                                    l3_icc_memory_snapshot_extract=l3_icc_memory_snapshot_extract, native_videocc=native_videocc, **native_venus_options(native_venus, native_mdss=True),
        native_venus_firmware_inputs=native_venus_firmware_inputs,
        native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus))
    if native_venus:
        venus = inputs["venus"]
        expected = venus["configurations"]["mdss"]
        plan = venus["binding"]["base_plans"]["mdss"]
        whole = venus["binding"]["msm_root_plan"]
    else:
        expected = module.native_mdss_configuration(True, PROFILE, native_qce_bwmon=True)
        require(same_json(expected, MDSS_CONFIGURATION) and
                same_json(before.get("native_mdss_configuration"), expected),
                "Reviewed MDSS preparation selector differs")
        plan = inputs["bundle"]["native_mdss_plan"]
        whole = inputs["bundle"]["msm_module_plan"]
        require(same_json(before.get("native_mdss_plan"), plan), "MDSS prepared dependency plan differs")
    raw = {name: regular_read(out / "inputs/icc-bundle" / name, 1024 * 1024)
           for name in ("config", "modules.builtin")}
    require(all(same_json(raw_identity(data), identity_pair(before["bundle_leaves"][name]))
                for name, data in raw.items()), "MDSS kernel bytes differ from the selected bundle")
    kernel = module.check_native_mdss_kernel(raw)
    require(same_json(before.get("native_mdss_kernel"), kernel),
            "MDSS prepared built-in configuration differs")
    if native_venus:
        header_raw = module.native_venus_compile_headers(
            venus["record"], venus["root_plan"], inputs["manifest"]["sha256"], inputs["probe"]
        )["headers"]["native-mdss-plan.h"]
    else:
        header_raw = module.native_mdss_header(
            plan, whole, inputs["usb_plan"], inputs["plan"], inputs["manifest"]["sha256"], inputs["probe"])
    header = raw_identity(header_raw)
    require(regular_read(out / "inputs/native-mdss-plan.h", 64 * 1024) == header_raw,
            "MDSS compiled header differs from the exact same-cohort plan")
    retain(out / "inputs/native-mdss-plan.h", header)
    dt = module.check_native_mdss_dtb(out / "inputs/consumer.dtb")
    json_fields(dt.get("dp_host"), {
        "connector_branch": "external-displayport", "model_profile": "DPH1",
        "source_declaration_only": True, "runtime_observed": False,
        "aux_transport_qualified": False, "native_display_qualified": False,
    }, "MDSS DP host source-declaration scope")
    for label, record in (("build", build), ("launch", launch), ("run", run)):
        json_fields(record, {"native_mdss_configuration": expected, "native_mdss_plan": plan,
                             "native_mdss_header": header, "native_mdss_kernel": kernel,
                             "native_mdss_dt": dt}, "MDSS " + label + " input association")
    model_sources = {path: before["sources"]["qemu"]["files"][path] for path in MDSS_MODEL_SOURCES}
    capture = module.native_mdss_capture(out / "inputs", build)
    require(type(capture) is dict and set(capture) == {str(out / "inputs/native-mdss-plan.h")},
            "MDSS current input capture differs")
    for record in (launch, run):
        json_fields(record, {"native_mdss_model_sources": model_sources}, "MDSS executed model source")
        claimed = record.get("native_mdss_input_capture")
        require(type(claimed) is dict and same_json(claimed, capture),
                "MDSS producer capture differs from the current named-file observation")
    for path, current in capture.items():
        require(type(current) is dict and set(current) == {"identity", "stat"} and
                type(current["stat"]) is dict and
                all(type(value) is int for value in current["stat"].values()),
                "MDSS current header capture shape differs")
        retain(Path(path), current["identity"])
    return {**inputs, "mdss_plan": plan, "msm_plan": whole, "mdss_header": header,
            "mdss_kernel": kernel, "mdss_dt": dt, "mdss_model_sources": model_sources,
            "mdss_capture": capture}


def finish_mdss_reference(args, report, before, build, launch, run, common_retained, *,
                           native_mdss=False, native_qfprom_word_reference=None, l3_icc_diagnostic_inputs=False,
                           l3_icc_memory_snapshot_inputs=False, l3_icc_memory_snapshot_extract=False, native_videocc=False, native_venus=False,
                           native_venus_firmware_inputs=False, native_venus_firmware_directory=None, l3_icc_trace_window=False):
    """Seal actual MDSS parent/PM observations before the independent CPU/L3 gate."""
    out = args.output
    cohort = selected_bundle_cohort(native_venus=native_venus,
                                    l3_icc_memory_snapshot_inputs=l3_icc_memory_snapshot_inputs)
    child = {
        "schema": "tb371fc-native-mdss-finish-v1", "phase": "finish", "passed": False,
        "verification_completed": False, "stage": "shared-inputs",
        "scope": "actual module loads, parent bindings and runtime-PM sysfs observations",
        "configuration": None if native_venus else MDSS_CONFIGURATION,
        "workflow_commit": report["workflow_commit"], "workflow_run_id": report["workflow_run_id"],
        "workflow_run_attempt": report["workflow_run_attempt"],
        "prepare_receipt_sha256": args.prepare_sha256, "qemu": ELF_ID,
        "qemu_source_commit": QEMU_COMMIT, "qemu_source_tree": QEMU_TREE,
        "linux_source_commit": LINUX_COMMIT, "linux_source_tree": LINUX_TREE,
        "bundle_source_run_id": cohort["run_id"], "bundle_source_artifact_id": cohort["artifact_id"],
        "bundle_actual_producer_commit": cohort["producer_commit"],
        "bundle_actual_producer_tree": cohort["producer_tree"],
        "cpu_frequency_qualified_by_this_child": False, "ufs_data_qualified_by_this_child": False,
        "runtime_resume_callback_observed": False, "runtime_fd_inode_independently_reverified": False,
        "runtime_pass_fds_independently_observed": False,
        "producer_same_inode_claim_independently_reverified": False,
        **{name: False for name in MDSS_FALSE_FIELDS},
    }
    checked = dict(common_retained)

    def retain(path, wanted):
        expected = identity_pair(wanted)
        require(identity(path) == expected, "MDSS retained original differs")
        checked[str(Path(path).absolute())] = expected

    try:
        require(native_mdss is True, "MDSS finish requires its explicit boolean selector")
        for name, record in (("prepare.json", before), ("inputs/build.json", build),
                             ("guest/launch.json", launch), ("guest/run.json", run)):
            original = read_json(out / name, args.prepare_sha256 if name == "prepare.json" else None)
            require(same_json(original, record), "MDSS argument differs from retained JSON: " + name)
        require(same_json(source_snapshot(args), before["sources"]), "MDSS source identity changed")
        module = import_pinned_module("cpufreq_mdss_finish_consumer",
                                     args.linux_repo / LINUX_PREFIX / "mm8013_ktz_consumer.py")
        guard = import_pinned_module("cpufreq_mdss_finish_guard",
                                    args.qemu_source / "tb371fc/scripts/model_only.py")
        word_input = verify_native_qfprom_word_reference(
            module, args, before, build, launch, run, retain, native_mdss=native_mdss,
            native_qfprom_word_reference=native_qfprom_word_reference)
        if word_input is not None:
            child["native_qfprom_word_reference_inputs"] = word_input
        videocc_input = verify_native_videocc(
            module, args, before, build, launch, run, retain, native_mdss=native_mdss,
            native_videocc=native_videocc)
        if videocc_input is not None:
            child["native_videocc_inputs"] = videocc_input
        diagnostic_input = verify_l3_icc_diagnostic_inputs(
            module, out, before, build, launch, run, native_mdss=native_mdss,
            l3_icc_diagnostic_inputs=l3_icc_diagnostic_inputs,
                                    l3_icc_memory_snapshot_inputs=l3_icc_memory_snapshot_inputs,
                                    l3_icc_memory_snapshot_extract=l3_icc_memory_snapshot_extract,
            native_qfprom_word_reference=native_qfprom_word_reference, native_videocc=native_videocc, **native_venus_options(native_venus, native_mdss=native_mdss),
            native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus))
        if diagnostic_input is not None:
            child["l3_icc_memory_input_verification" if l3_icc_memory_snapshot_inputs else
                      "l3_icc_diagnostic_input_verification"] = diagnostic_input
        json_fields(build, {"profile": PROFILE, "build_completed": True, "guest_started": False,
                            "kernel_rebuilt": False, "modules_rebuilt": False,
                            "tsens_reference_configuration": CONFIGURATION,
                            "icc_kernel_bundle": before["icc_kernel_bundle"]}, "MDSS input build")
        flags = {"guest_checks_completed", "guest_kernel_boot_observed", "guest_pid1_observed"}
        require(type(launch) is dict and type(run) is dict and "qemu_launch_attempted" not in launch and
                flags <= set(launch) and all(launch[key] is False for key in flags) and
                type(run.get("guest_checks_completed")) is bool, "MDSS original launch record differs")
        for key, value in launch.items():
            if key not in flags:
                require(key in run and same_json(run[key], value), "MDSS shared launch field changed: " + key)
        physical = {"present": "physical_hardware_tested" in run}
        child["consumer_physical_hardware_tested"] = physical
        if physical["present"]:
            physical["value"] = run["physical_hardware_tested"]
            require(physical["value"] is False, "MDSS consumer physical scope differs")
        json_fields(run, {"qemu_launch_attempted": True, "qemu_binary_unchanged": True,
                          "qemu_exit_code": 0, "guest_kernel_boot_observed": True, "guest_pid1_observed": True,
                          "profile": PROFILE, "qemu": ELF_ID, "qemu_source_commit": QEMU_COMMIT,
                          "qemu_source_tree": QEMU_TREE, "host_hardware_forwarding": False,
                          "tsens_reference_configuration": CONFIGURATION,
                          "icc_kernel_bundle": before["icc_kernel_bundle"],
                          "artifacts": build["artifacts"], "dt_contract": build["dt_contract"]},
                    "Same-run MDSS consumer")
        require(same_json(before.get("qemu"), ELF_ID), "MDSS prepared ELF identity differs")
        contract = read_json(out / "qemu-artifact-contract.json")
        require(same_json(run.get("qemu_artifact_contract"),
                          {**before["contract"], "contract": contract}), "MDSS artifact contract differs")
        for key, relative in (("model_only_guard", "tb371fc/scripts/model_only.py"),
                              ("qemu_board_source", "hw/arm/lenovo-tb371fc.c"),
                              ("tsens_model_source", "hw/misc/qcom-tsens24xx.c")):
            require(same_json(run.get(key), before["sources"]["qemu"]["files"][relative]),
                    "MDSS executed model/guard source differs")
        require(same_json(run.get("cpufreq_model_sources"), {
            path: before["sources"]["qemu"]["files"][path]
            for path in ("hw/misc/qcom-cpufreq-hw.c", "hw/misc/qcom-devfreq-fw.c")}),
            "MDSS inherited CPUFreq model source differs")
        retain(out / "qemu-artifact-contract.json", before["contract"])
        retain(out / "guest/executable/qemu", ELF_ID)
        names = {"Image", "initramfs.cpio.gz", "consumer.dtb", "round17-baseline.dtb"}
        require(type(build.get("artifacts")) is dict and set(build["artifacts"]) == names | {"init"} and
                type(run.get("launch_artifacts")) is dict and set(run["launch_artifacts"]) == names,
                "MDSS launch inventory differs")
        for name, wanted in build["artifacts"].items():
            retain(out / "inputs" / name, wanted)
        for name in names:
            require(same_json(run["launch_artifacts"][name], build["artifacts"][name]),
                    "MDSS launch input binding differs")
            retain(out / "guest/launch-artifacts" / name, build["artifacts"][name])
        child["stage"] = "mdss-inputs"
        inputs = verify_mdss_inputs(module, out, before, build, launch, run, retain,
                                    native_qfprom_word_reference=native_qfprom_word_reference,
                                    l3_icc_diagnostic_inputs=l3_icc_diagnostic_inputs,
                                    l3_icc_memory_snapshot_inputs=l3_icc_memory_snapshot_inputs,
                                    l3_icc_memory_snapshot_extract=l3_icc_memory_snapshot_extract, native_videocc=native_videocc, **native_venus_options(native_venus, native_mdss=native_mdss),
            native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus))
        usb_input = verify_usb_model_inputs(module, out, build, launch, run, retain,
                                            native_qce_bwmon=True, native_mdss=True, **native_venus_options(native_venus, native_mdss=native_mdss))
        child["stage"] = "guard-and-descriptors"
        verify_ufs_launch_binding(module, guard, out, run, usb_reference=True,
                                  usb_model_inputs=True, native_qce_bwmon=True, native_mdss=True,
                                  native_qfprom_word_reference=native_qfprom_word_reference, native_videocc=native_videocc)
        child["stage"] = "serial"
        raw = regular_read(out / "guest/serial.log", 64 * 1024 * 1024)
        serial_id = observation(raw)
        snapshot = run.get("observation_snapshot_identities")
        require(type(snapshot) is dict and same_json(snapshot.get("serial"), serial_id),
                "MDSS serial is not the original consumer snapshot")
        serial = raw.decode("utf-8", errors="strict")
        require("Linux version " + BUNDLE_RELEASE + " " in serial and module.BOOT_BANNER in serial and
                module.MARKER + "step=pid1 actual=1 expected=1" in serial,
                "MDSS kernel/PID1 markers differ")
        if native_venus:
            venus = inputs["venus"]
            child["configuration"] = venus["configurations"]["mdss"]
            actual = module.validate_native_venus_mdss_log(
                raw, venus["record"], venus["root_plan"], inputs["manifest"]["sha256"], inputs["probe"],
                probe_parser_identity=inputs["sources"]["qce_native_hash_probe.py"])
        else:
            actual = module.validate_native_mdss_log(
                raw, inputs["mdss_plan"], inputs["msm_plan"], inputs["usb_plan"], inputs["plan"],
                inputs["manifest"]["sha256"], inputs["probe"],
                probe_parser_identity=inputs["sources"]["qce_native_hash_probe.py"])
        json_fields(actual, {name: False for name in (
            "mmcx_hardware_state_observed", "ubwc_configuration_observed",
            "icc_convergence_observed", "irq_delivery_observed", "child_driver_success_inferred",
            "native_display_qualified", "native_gpu_qualified", "physical_handoff_measured",
            "physical_hardware_tested")}, "MDSS limited observations")
        json_fields(actual.get("power"), {"runtime_resume_callback_observed": False,
                                         "suspension_after_restore_inferred": False},
                    "MDSS sysfs observation scope")
        require(type(actual.get("checks_passed")) is bool and
                type(actual.get("record_count")) is int and
                actual["record_count"] == 23 + len(inputs["mdss_plan"]["modules"]),
                "MDSS observation predicate or count differs")
        expected_child = {
            "passed": actual["checks_passed"], "scope": child["scope"],
            "launch_inputs_verified": True, "retained_serial_verified": True,
            "retained_bundle_verified": True, "retained_inputs_verified": True,
            "serial": serial_id, "observation": actual, "boot_and_pid1_observed": True,
            **{name: False for name in MDSS_FALSE_FIELDS},
        }
        producer_matches = same_json(run.get("mdss_native"), expected_child)
        child.update(serial=serial_id, observation=actual, module_plan=inputs["mdss_plan"],
                     msm_module_plan=inputs["msm_plan"], module_header=inputs["mdss_header"],
                     kernel=inputs["mdss_kernel"], mdss_dt_contract=inputs["mdss_dt"],
                     model_sources=inputs["mdss_model_sources"], usb_model_inputs=usb_input,
                     checks_passed=actual["checks_passed"], producer_child_matches_original=producer_matches)
        child["stage"] = "retention"
        retain(out / "guest/serial.log", serial_id)
        for directory in ("icc-bundle", "inputs/icc-bundle"):
            require(same_json(bundle_snapshot(out / directory, native_qce_bwmon=True, native_mdss=True, **native_venus_options(native_venus, native_mdss=native_mdss)),
                              before["bundle_leaves"]), "Final MDSS bundle inventory changed")
            for name, wanted in before["bundle_leaves"].items():
                retain(out / directory / name, wanted)
        receipt_names = ("prepare.json", "inputs/build.json", "guest/launch.json", "guest/run.json",
                         "qemu-artifact-contract.json")
        for name in receipt_names:
            retain(out / name, raw_identity(READ_SNAPSHOTS[str((out / name).absolute())]))
        for path, wanted in checked.items():
            require(identity(Path(path)) == wanted, "A final MDSS retained original changed")
        require(same_json(source_snapshot(args), before["sources"]), "Final MDSS source identity changed")
        require(identity(Path(__file__)) == report["orchestrator"] and
                git(Path(__file__).resolve().parents[2], "rev-parse", "HEAD") == report["workflow_commit"] and
                not git(Path(__file__).resolve().parents[2], "status", "--porcelain", "--untracked-files=no"),
                "MDSS orchestration source changed")
        require(same_json(verify_mdss_inputs(module, out, before, build, launch, run, retain,
                                    native_qfprom_word_reference=native_qfprom_word_reference,
                                    l3_icc_diagnostic_inputs=l3_icc_diagnostic_inputs,
                                    l3_icc_memory_snapshot_inputs=l3_icc_memory_snapshot_inputs,
                                    l3_icc_memory_snapshot_extract=l3_icc_memory_snapshot_extract, native_videocc=native_videocc, **native_venus_options(native_venus, native_mdss=native_mdss),
            native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus)), inputs),
                "MDSS input path inode/content changed during finish")
        require(same_json(verify_usb_model_inputs(module, out, build, launch, run, retain,
                                                 native_qce_bwmon=True, native_mdss=True, **native_venus_options(native_venus, native_mdss=native_mdss)), usb_input),
                "MDSS USB model-input paths or metadata changed during finish")
        require(same_json(verify_native_qfprom_word_reference(
            module, args, before, build, launch, run, retain, native_mdss=native_mdss,
            native_qfprom_word_reference=native_qfprom_word_reference), word_input),
            "QFPROM source paths or selection changed during MDSS finish")
        require(same_json(verify_native_videocc(
            module, args, before, build, launch, run, retain, native_mdss=native_mdss,
            native_videocc=native_videocc), videocc_input),
            "VIDEOCC source paths or selection changed during MDSS finish")
        require(same_json(verify_l3_icc_diagnostic_inputs(
            module, out, before, build, launch, run, native_mdss=native_mdss,
            l3_icc_diagnostic_inputs=l3_icc_diagnostic_inputs,
                                    l3_icc_memory_snapshot_inputs=l3_icc_memory_snapshot_inputs,
                                    l3_icc_memory_snapshot_extract=l3_icc_memory_snapshot_extract,
            native_qfprom_word_reference=native_qfprom_word_reference, native_videocc=native_videocc, **native_venus_options(native_venus, native_mdss=native_mdss),
            native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus)), diagnostic_input),
            "L3 diagnostic inputs changed during child finish")
        verify_json_snapshots()
        child["retained_receipts"] = {
            name: raw_identity(READ_SNAPSHOTS[str((out / name).absolute())]) for name in receipt_names}
        child["retained_receipts"].update({
            "guest/serial.log": identity_pair(serial_id),
            "inputs/" + NATIVE_PROBE: inputs["probe"],
            "inputs/native-qce-bwmon-plan.h": inputs["native_header"],
            "inputs/native-mdss-plan.h": inputs["mdss_header"],
            "inputs/usb-module-plan.h": inputs["usb_header"],
            **{name: USB_MODEL_INPUT_ID for name in USB_MODEL_INPUT_PATHS}})
        if word_input is not None:
            child["native_qfprom_word_reference_retention_verified"] = True
        if videocc_input is not None:
            child["native_videocc_retention_verified"] = True
        child.update(verification_completed=True, stage="completed", source_and_artifacts_unchanged=True,
                     launch_binding_verified=True, retained_serial_verified=True,
                     retained_bundle_verified=True, retained_inputs_verified=True,
                     current_named_files_independently_reread=True,
                     passed=bool(producer_matches and actual["checks_passed"]))
        if not producer_matches:
            child["error"] = {"type": "ValueError", "message": "Original retained MDSS child differs"}
        elif not actual["checks_passed"]:
            child["error"] = {"type": "NativeCheckFailed", "message": "MDSS parent/PM predicate is false"}
    except Exception as error:
        child["passed"] = False
        child["error"] = {"type": type(error).__name__, "message": str(error)[:240]}
    return child


def finish_l3_icc_memory_extract(args, report, before, build, launch, run, common_retained, *,
                                  native_mdss=False, native_qfprom_word_reference=None,
                                  l3_icc_memory_snapshot_inputs=False,
                                  l3_icc_memory_snapshot_extract=False, native_videocc=False, native_venus=False,
                                  native_venus_firmware_inputs=False, native_venus_firmware_directory=None, l3_icc_trace_window=False):
    """Verify a retained post-complete transport independently of global CPU/L3."""
    out = args.output
    cohort = selected_bundle_cohort(native_venus=native_venus,
                                    l3_icc_memory_snapshot_inputs=l3_icc_memory_snapshot_inputs)
    child = {
        "schema": "tb371fc-l3-icc-memory-extract-finish-v1", "phase": "finish",
        "passed": False, "verification_completed": False, "diagnostic_available": False,
        "stage": "shared-inputs",
        "scope": "same original serial and fixed retained memory snapshot; no runtime qualification",
        "workflow_commit": report["workflow_commit"], "workflow_run_id": report["workflow_run_id"],
        "workflow_run_attempt": report["workflow_run_attempt"],
        "prepare_receipt_sha256": args.prepare_sha256, "qemu": ELF_ID,
        "qemu_source_commit": QEMU_COMMIT, "qemu_source_tree": QEMU_TREE,
        "linux_source_commit": LINUX_COMMIT, "linux_source_tree": LINUX_TREE,
        "bundle_source_run_id": cohort["run_id"], "bundle_source_artifact_id": cohort["artifact_id"],
        "bundle_actual_producer_commit": cohort["producer_commit"],
        "bundle_actual_producer_tree": cohort["producer_tree"],
        "input_review_scope": {name: False for name in L3_MEMORY_INPUT_SCOPE_FALSE_FIELDS},
        "runtime_fd_inode_independently_reverified": False,
        "runtime_pass_fds_independently_observed": False,
        "producer_same_inode_claim_independently_reverified": False,
        **{name: False for name in L3_MEMORY_RESULT_FALSE_FIELDS},
    }
    decoder = None
    checked = dict(common_retained)

    def retain(path, wanted):
        expected = identity_pair(wanted)
        require(identity(path) == expected, "L3 memory retained original differs")
        checked[str(Path(path).absolute())] = expected

    try:
        options = l3_icc_memory_extract_options(
            l3_icc_memory_snapshot_extract, memory_inputs=l3_icc_memory_snapshot_inputs,
            native_mdss=native_mdss)
        require(options and native_mdss is True, "L3 memory finish requires both explicit selectors")
        receipt_names = ("prepare.json", "inputs/build.json", "guest/launch.json", "guest/run.json",
                         "qemu-artifact-contract.json")
        for name, record in (("prepare.json", before), ("inputs/build.json", build),
                             ("guest/launch.json", launch), ("guest/run.json", run)):
            original = read_json(out / name, args.prepare_sha256 if name == "prepare.json" else None)
            require(same_json(original, record), "L3 memory argument differs from its retained JSON: " + name)
        require(same_json(source_snapshot(args), before["sources"]), "L3 memory source identity changed")
        module = import_pinned_module("cpufreq_memory_finish_consumer",
                                     args.linux_repo / LINUX_PREFIX / "mm8013_ktz_consumer.py")
        guard = import_pinned_module("cpufreq_memory_finish_guard",
                                    args.qemu_source / "tb371fc/scripts/model_only.py")
        input_check = verify_l3_icc_diagnostic_inputs(
            module, out, before, build, launch, run, native_mdss=True,
            l3_icc_memory_snapshot_inputs=True, l3_icc_memory_snapshot_extract=True,
            native_qfprom_word_reference=native_qfprom_word_reference, native_videocc=native_videocc, **native_venus_options(native_venus, native_mdss=native_mdss),
            native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus))
        word_input = verify_native_qfprom_word_reference(
            module, args, before, build, launch, run, retain, native_mdss=True,
            native_qfprom_word_reference=native_qfprom_word_reference)
        if word_input is not None:
            child["native_qfprom_word_reference_inputs"] = word_input
        videocc_input = verify_native_videocc(
            module, args, before, build, launch, run, retain, native_mdss=True,
            native_videocc=native_videocc)
        if videocc_input is not None:
            child["native_videocc_inputs"] = videocc_input
        json_fields(build, {"profile": PROFILE, "build_completed": True, "guest_started": False,
                            "kernel_rebuilt": False, "modules_rebuilt": False,
                            "tsens_reference_configuration": CONFIGURATION,
                            "icc_kernel_bundle": before["icc_kernel_bundle"]}, "L3 memory input build")
        flags = {"guest_checks_completed", "guest_kernel_boot_observed", "guest_pid1_observed"}
        require(type(launch) is dict and type(run) is dict and "qemu_launch_attempted" not in launch and
                flags <= set(launch) and all(launch[key] is False for key in flags) and
                type(run.get("guest_checks_completed")) is bool,
                "L3 memory original launch record differs")
        for key, value in launch.items():
            if key not in flags:
                require(key in run and same_json(run[key], value), "L3 memory shared launch field changed: " + key)
        if "physical_hardware_tested" in run:
            require(run["physical_hardware_tested"] is False, "L3 memory consumer physical scope differs")
        json_fields(run, {"qemu_launch_attempted": True, "qemu_binary_unchanged": True,
                          "qemu_exit_code": 0, "guest_kernel_boot_observed": True, "guest_pid1_observed": True,
                          "profile": PROFILE, "qemu": ELF_ID, "qemu_source_commit": QEMU_COMMIT,
                          "qemu_source_tree": QEMU_TREE, "host_hardware_forwarding": False,
                          "tsens_reference_configuration": CONFIGURATION,
                          "icc_kernel_bundle": before["icc_kernel_bundle"],
                          "artifacts": build["artifacts"], "dt_contract": build["dt_contract"]},
                    "Same-run L3 memory consumer")
        require(same_json(before.get("qemu"), ELF_ID), "L3 memory prepared ELF identity differs")
        contract = read_json(out / "qemu-artifact-contract.json")
        require(same_json(run.get("qemu_artifact_contract"),
                          {**before["contract"], "contract": contract}), "L3 memory artifact contract differs")
        for key, relative in (("model_only_guard", "tb371fc/scripts/model_only.py"),
                              ("qemu_board_source", "hw/arm/lenovo-tb371fc.c"),
                              ("tsens_model_source", "hw/misc/qcom-tsens24xx.c")):
            require(same_json(run.get(key), before["sources"]["qemu"]["files"][relative]),
                    "L3 memory executed model/guard source differs")
        require(same_json(run.get("cpufreq_model_sources"), {
            path: before["sources"]["qemu"]["files"][path]
            for path in ("hw/misc/qcom-cpufreq-hw.c", "hw/misc/qcom-devfreq-fw.c")}),
            "L3 memory inherited CPUFreq model source differs")
        retain(out / "qemu-artifact-contract.json", before["contract"])
        retain(out / "guest/executable/qemu", ELF_ID)
        names = {"Image", "initramfs.cpio.gz", "consumer.dtb", "round17-baseline.dtb"}
        require(type(build.get("artifacts")) is dict and set(build["artifacts"]) == names | {"init"} and
                type(run.get("launch_artifacts")) is dict and set(run["launch_artifacts"]) == names,
                "L3 memory launch inventory differs")
        for name, wanted in build["artifacts"].items():
            retain(out / "inputs" / name, wanted)
        for name in names:
            require(same_json(run["launch_artifacts"][name], build["artifacts"][name]),
                    "L3 memory launch input binding differs")
            retain(out / "guest/launch-artifacts" / name, build["artifacts"][name])
        inputs = verify_mdss_inputs(
            module, out, before, build, launch, run, retain,
            native_qfprom_word_reference=native_qfprom_word_reference,
            l3_icc_memory_snapshot_inputs=True, l3_icc_memory_snapshot_extract=True, native_videocc=native_videocc, **native_venus_options(native_venus, native_mdss=native_mdss),
            native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus))
        usb_input = verify_usb_model_inputs(module, out, build, launch, run, retain,
                                            native_qce_bwmon=True, native_mdss=True, **native_venus_options(native_venus, native_mdss=native_mdss))
        verify_ufs_launch_binding(module, guard, out, run, usb_reference=True,
                                  usb_model_inputs=True, native_qce_bwmon=True, native_mdss=True,
                                  native_qfprom_word_reference=native_qfprom_word_reference, native_videocc=native_videocc)

        child["stage"] = "original-serial-and-transport"
        raw = regular_read(out / "guest/serial.log", 64 * 1024 * 1024)
        serial_id = observation(raw)
        original = run.get("observation_snapshot_identities")
        require(type(original) is dict and same_json(original.get("serial"), serial_id),
                "L3 memory serial is not the original post-exit snapshot")
        # The consumer stores this map before its failure-only re-read. Its
        # timeout diagnostics cannot manufacture the missing original snapshot.
        serial = raw.decode("utf-8", errors="strict")
        require("Linux version " + BUNDLE_RELEASE + " " in serial and module.BOOT_BANNER in serial and
                module.MARKER + "step=pid1 actual=1 expected=1" in serial,
                "L3 memory kernel/PID1 markers differ")
        decoder_path = args.linux_repo / LINUX_PREFIX / "l3_icc_memory_transport.py"
        decoder_raw = regular_read(decoder_path, 1024 * 1024)
        require(same_json(raw_identity(decoder_raw), L3_MEMORY_EXTRACT_SOURCES["l3_icc_memory_transport.py"]),
                "L3 memory decoder differs from fixed reviewed source")
        decoder_capture = module.native_qbw_snapshot(
            decoder_path, L3_MEMORY_EXTRACT_SOURCES["l3_icc_memory_transport.py"])
        decoder = module.load_guard("cpufreq_memory_finish_decoder", decoder_raw, decoder_path)
        transport, decoded = decoder.decode_transport(raw)
        require(type(transport) is dict and
                transport.get("schema") == "tb371fc-l3-memory-hex-transport-v1" and
                transport.get("transport_complete") is True and
                transport.get("snapshot_format_valid") is True and
                all(transport.get(name) is False for name in L3_MEMORY_TRANSPORT_FALSE_FIELDS) and
                type(decoded) is bytes and 0 < len(decoded) <= 73823 and
                same_json(transport.get("snapshot_identity"), raw_identity(decoded)) and
                type(transport.get("serial_identity")) is dict and
                same_json(identity_pair(transport["serial_identity"]), identity_pair(serial_id)),
                "L3 memory decoded transport contract differs")
        snapshot_path = out / "guest" / L3_MEMORY_SNAPSHOT_NAME
        snapshot_raw = regular_read(snapshot_path, 73823)
        require(snapshot_raw == decoded, "L3 memory retained snapshot differs from the original serial transport")
        snapshot_id = raw_identity(snapshot_raw)
        snapshot_capture = module.native_qbw_snapshot(snapshot_path, snapshot_id)
        expected_result = {
            "schema": "tb371fc-l3-icc-memory-extract-result-v1",
            "diagnostic_available": True, "retained_inputs_verified": True,
            "retained_serial_verified": True, "retained_snapshot_verified": True,
            **{name: False for name in L3_MEMORY_RESULT_FALSE_FIELDS},
            "serial_identity": serial_id, "transport": transport,
            "snapshot": {"name": L3_MEMORY_SNAPSHOT_NAME, **snapshot_id},
        }
        require(same_json(run.get(L3_MEMORY_EXTRACT_FIELDS[3]), expected_result),
                "L3 memory producer result differs from independently decoded retained bytes")
        child.update(configuration=input_check["extraction_inputs"]["configuration"],
                     input_verification=input_check, init=input_check["extraction_inputs"]["init"],
                     serial=serial_id, snapshot={"name": L3_MEMORY_SNAPSHOT_NAME, **snapshot_id},
                     snapshot_capture=snapshot_capture,
                     transport=transport, producer_result_matches_original=True)
        child["stage"] = "retention"
        retain(out / "guest/serial.log", serial_id)
        retain(snapshot_path, snapshot_id)
        for directory in ("icc-bundle", "inputs/icc-bundle"):
            require(same_json(bundle_snapshot(out / directory, native_qce_bwmon=True, native_mdss=True, **native_venus_options(native_venus, native_mdss=native_mdss)),
                              before["bundle_leaves"]), "Final L3 memory bundle inventory changed")
            for name, wanted in before["bundle_leaves"].items():
                retain(out / directory / name, wanted)
        for name in receipt_names:
            retain(out / name, raw_identity(READ_SNAPSHOTS[str((out / name).absolute())]))
        require(same_json(verify_mdss_inputs(
            module, out, before, build, launch, run, retain,
            native_qfprom_word_reference=native_qfprom_word_reference,
            l3_icc_memory_snapshot_inputs=True, l3_icc_memory_snapshot_extract=True, native_videocc=native_videocc, **native_venus_options(native_venus, native_mdss=native_mdss),
            native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus)), inputs),
            "L3 memory compiled/header input inode or content changed")
        require(same_json(verify_usb_model_inputs(
            module, out, build, launch, run, retain, native_qce_bwmon=True, native_mdss=True, **native_venus_options(native_venus, native_mdss=native_mdss)), usb_input),
            "L3 memory USB model-input paths or metadata changed")
        require(same_json(verify_native_qfprom_word_reference(
            module, args, before, build, launch, run, retain, native_mdss=True,
            native_qfprom_word_reference=native_qfprom_word_reference), word_input),
            "L3 memory QFPROM source paths or selection changed")
        require(same_json(verify_native_videocc(
            module, args, before, build, launch, run, retain, native_mdss=True,
            native_videocc=native_videocc), videocc_input),
            "L3 memory VIDEOCC source paths or selection changed")
        require(same_json(verify_l3_icc_diagnostic_inputs(
            module, out, before, build, launch, run, native_mdss=True,
            l3_icc_memory_snapshot_inputs=True, l3_icc_memory_snapshot_extract=True,
            native_qfprom_word_reference=native_qfprom_word_reference, native_videocc=native_videocc, **native_venus_options(native_venus, native_mdss=native_mdss),
            native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus)), input_check),
            "L3 memory payload or extraction input capture changed")
        require(same_json(source_snapshot(args), before["sources"]), "Final L3 memory source identity changed")
        require(identity(Path(__file__)) == report["orchestrator"] and
                git(Path(__file__).resolve().parents[2], "rev-parse", "HEAD") == report["workflow_commit"] and
                not git(Path(__file__).resolve().parents[2], "status", "--porcelain", "--untracked-files=no"),
                "L3 memory orchestration source changed")
        require(regular_read(out / "guest/serial.log", 64 * 1024 * 1024) == raw and
                regular_read(snapshot_path, 73823) == decoded and
                regular_read(decoder_path, 1024 * 1024) == decoder_raw and
                same_json(module.native_qbw_snapshot(snapshot_path, snapshot_id), snapshot_capture) and
                same_json(module.native_qbw_snapshot(
                    decoder_path, L3_MEMORY_EXTRACT_SOURCES["l3_icc_memory_transport.py"]), decoder_capture),
                "Final L3 memory serial/snapshot/decoder retention differs")
        for path, wanted in checked.items():
            require(identity(Path(path)) == wanted, "A final L3 memory retained original changed")
        verify_json_snapshots()
        child["retained_receipts"] = {
            name: raw_identity(READ_SNAPSHOTS[str((out / name).absolute())]) for name in receipt_names}
        child["retained_receipts"].update({
            "guest/serial.log": identity_pair(serial_id),
            "guest/" + L3_MEMORY_SNAPSHOT_NAME: snapshot_id,
            "inputs/init": input_check["extraction_inputs"]["init"],
        })
        completed = dict(verification_completed=True, diagnostic_available=True, stage="completed",
                         source_and_artifacts_unchanged=True, launch_binding_verified=True,
                         retained_serial_verified=True, retained_snapshot_verified=True,
                         retained_inputs_verified=True, current_named_files_independently_reread=True)
        require(len(json.dumps({**child, **completed}, sort_keys=True, allow_nan=False).encode("utf-8")) <= 48 * 1024,
                "L3 memory independent result exceeds its finite budget")
        child.update(completed)
    except Exception as error:
        child["diagnostic_available"] = False
        child["error"] = {"type": type(error).__name__, "message": str(error)[:240]}
        if decoder is not None and type(error) is decoder.TransportError:
            # Only the fixed decoder's explicit extractor error has this shape.
            # Keep malformed diagnostic details from replacing the original error.
            try:
                details = error.details
                row = details.get("record_identity") if type(details) is dict else None
                if (type(details) is dict and
                        set(details) == {"code", "physical_lf", "record_identity", "stage", "rc"} and
                        type(details["code"]) is str and details["code"] == "extractor-reported-error" and
                        type(details["stage"]) is str and details["stage"] in ("mount", "read_all", "empty") and
                        type(details["rc"]) is int and -(1 << 63) <= details["rc"] < (1 << 63) and
                        type(details["physical_lf"]) is int and
                        1 <= details["physical_lf"] <= decoder.PHYSICAL_LINE_LIMIT and
                        type(row) is dict and set(row) == {"bytes", "sha256"} and
                        type(row["bytes"]) is int and 0 < row["bytes"] <= decoder.PHYSICAL_RECORD_LIMIT and
                        type(row["sha256"]) is str and re.fullmatch(r"[0-9a-f]{64}", row["sha256"])):
                    transport_error = {**details, "record_identity": dict(row)}
                    encoded = (json.dumps({"transport": transport_error}, indent=2, sort_keys=True,
                                          ensure_ascii=True, allow_nan=False) + "\n").encode("ascii")
                    if len(encoded) <= 1024:
                        child["error"]["transport"] = transport_error
            except Exception:
                pass
    return child


def finish_native_venus(args, report, before, build, launch, run, common_retained, *,
                        native_mdss=False, native_qfprom_word_reference=None,
                        l3_icc_memory_snapshot_inputs=False, l3_icc_memory_snapshot_extract=False,
                        native_videocc=False, native_venus=False,
                        native_venus_firmware_inputs=False, native_venus_firmware_directory=None, l3_icc_trace_window=False):
    """Retain the original normal-snapshot observation without granting probe success."""
    out = args.output
    cohort = selected_bundle_cohort(native_venus=native_venus,
                                    l3_icc_memory_snapshot_inputs=l3_icc_memory_snapshot_inputs)
    child = {
        "schema": "tb371fc-native-venus-finish-v1", "phase": "finish", "passed": False,
        "verification_completed": False, "diagnostic_available": False,
        "retained_inputs_verified": False, "retained_serial_verified": False,
        "stage": "shared-inputs",
        "scope": "actual declared module syscall receipts and finite sysfs observations; probe result unavailable",
        "workflow_commit": report["workflow_commit"], "workflow_run_id": report["workflow_run_id"],
        "workflow_run_attempt": report["workflow_run_attempt"],
        "prepare_receipt_sha256": args.prepare_sha256, "qemu": ELF_ID,
        "qemu_source_commit": QEMU_COMMIT, "qemu_source_tree": QEMU_TREE,
        "linux_source_commit": LINUX_COMMIT, "linux_source_tree": LINUX_TREE,
        "bundle_source_run_id": cohort["run_id"], "bundle_source_artifact_id": cohort["artifact_id"],
        "bundle_actual_producer_commit": cohort["producer_commit"],
        "bundle_actual_producer_tree": cohort["producer_tree"],
        "runtime_qualified": False, "probe_result_available": False, "probe_errno": None,
        "live_seq0_associated": False,
        "runtime_fd_inode_independently_reverified": False,
        "runtime_pass_fds_independently_observed": False,
        "producer_same_inode_claim_independently_reverified": False,
        **{name: False for name in NATIVE_VENUS_FALSE_FIELDS},
    }
    checked = dict(common_retained)

    def retain(path, wanted):
        expected = identity_pair(wanted)
        require(identity(path) == expected, "Native Venus retained original differs")
        checked[str(Path(path).absolute())] = expected

    try:
        require(native_venus is True and native_mdss is True and native_videocc is True and
                l3_icc_memory_snapshot_inputs is True and l3_icc_memory_snapshot_extract is True,
                "Native Venus finish requires its complete explicit selection")
        native_venus_options(native_venus, native_mdss=native_mdss)
        receipt_names = ("prepare.json", "inputs/build.json", "guest/launch.json", "guest/run.json",
                         "qemu-artifact-contract.json")
        for name, record in (("prepare.json", before), ("inputs/build.json", build),
                             ("guest/launch.json", launch), ("guest/run.json", run)):
            original = read_json(out / name, args.prepare_sha256 if name == "prepare.json" else None)
            require(same_json(original, record), "Native Venus argument differs from its retained JSON: " + name)
        require(same_json(source_snapshot(args), before["sources"]), "Native Venus source identity changed")
        module = import_pinned_module("cpufreq_venus_finish_consumer",
                                     args.linux_repo / LINUX_PREFIX / "mm8013_ktz_consumer.py")
        guard = import_pinned_module("cpufreq_venus_finish_guard",
                                    args.qemu_source / "tb371fc/scripts/model_only.py")
        input_check = verify_l3_icc_diagnostic_inputs(
            module, out, before, build, launch, run, native_mdss=True,
            l3_icc_memory_snapshot_inputs=True, l3_icc_memory_snapshot_extract=True,
            native_qfprom_word_reference=native_qfprom_word_reference, native_videocc=native_videocc, **native_venus_options(native_venus, native_mdss=native_mdss),
            native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus))
        word_input = verify_native_qfprom_word_reference(
            module, args, before, build, launch, run, retain, native_mdss=True,
            native_qfprom_word_reference=native_qfprom_word_reference)
        if word_input is not None:
            child["native_qfprom_word_reference_inputs"] = word_input
        videocc_input = verify_native_videocc(
            module, args, before, build, launch, run, retain, native_mdss=True,
            native_videocc=native_videocc)
        if videocc_input is not None:
            child["native_videocc_inputs"] = videocc_input
        json_fields(build, {"profile": PROFILE, "build_completed": True, "guest_started": False,
                            "kernel_rebuilt": False, "modules_rebuilt": False,
                            "tsens_reference_configuration": CONFIGURATION,
                            "icc_kernel_bundle": before["icc_kernel_bundle"]}, "Native Venus input build")
        flags = {"guest_checks_completed", "guest_kernel_boot_observed", "guest_pid1_observed"}
        require(type(launch) is dict and type(run) is dict and "qemu_launch_attempted" not in launch and
                flags <= set(launch) and all(launch[key] is False for key in flags) and
                type(run.get("guest_checks_completed")) is bool,
                "Native Venus original launch record differs")
        for key, value in launch.items():
            if key not in flags:
                require(key in run and same_json(run[key], value), "Native Venus shared launch field changed: " + key)
        if "physical_hardware_tested" in run:
            require(run["physical_hardware_tested"] is False, "Native Venus consumer physical scope differs")
        json_fields(run, {"qemu_launch_attempted": True, "qemu_binary_unchanged": True,
                          "qemu_exit_code": 0, "guest_kernel_boot_observed": True, "guest_pid1_observed": True,
                          "profile": PROFILE, "qemu": ELF_ID, "qemu_source_commit": QEMU_COMMIT,
                          "qemu_source_tree": QEMU_TREE, "host_hardware_forwarding": False,
                          "tsens_reference_configuration": CONFIGURATION,
                          "icc_kernel_bundle": before["icc_kernel_bundle"],
                          "artifacts": build["artifacts"], "dt_contract": build["dt_contract"]},
                    "Same-run Native Venus consumer")
        require(same_json(before.get("qemu"), ELF_ID), "Native Venus prepared ELF identity differs")
        contract = read_json(out / "qemu-artifact-contract.json")
        require(same_json(run.get("qemu_artifact_contract"),
                          {**before["contract"], "contract": contract}), "Native Venus artifact contract differs")
        for key, relative in (("model_only_guard", "tb371fc/scripts/model_only.py"),
                              ("qemu_board_source", "hw/arm/lenovo-tb371fc.c"),
                              ("tsens_model_source", "hw/misc/qcom-tsens24xx.c")):
            require(same_json(run.get(key), before["sources"]["qemu"]["files"][relative]),
                    "Native Venus executed model/guard source differs")
        require(same_json(run.get("cpufreq_model_sources"), {
            path: before["sources"]["qemu"]["files"][path]
            for path in ("hw/misc/qcom-cpufreq-hw.c", "hw/misc/qcom-devfreq-fw.c")}),
            "Native Venus inherited CPUFreq model source differs")
        retain(out / "qemu-artifact-contract.json", before["contract"])
        retain(out / "guest/executable/qemu", ELF_ID)
        names = {"Image", "initramfs.cpio.gz", "consumer.dtb", "round17-baseline.dtb"}
        require(type(build.get("artifacts")) is dict and set(build["artifacts"]) == names | {"init"} and
                type(run.get("launch_artifacts")) is dict and set(run["launch_artifacts"]) == names,
                "Native Venus launch inventory differs")
        for name, wanted in build["artifacts"].items():
            retain(out / "inputs" / name, wanted)
        for name in names:
            require(same_json(run["launch_artifacts"][name], build["artifacts"][name]),
                    "Native Venus launch input binding differs")
            retain(out / "guest/launch-artifacts" / name, build["artifacts"][name])
        inputs = verify_mdss_inputs(
            module, out, before, build, launch, run, retain,
            native_qfprom_word_reference=native_qfprom_word_reference,
            l3_icc_memory_snapshot_inputs=True, l3_icc_memory_snapshot_extract=True, native_videocc=native_videocc, **native_venus_options(native_venus, native_mdss=native_mdss),
            native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus))
        usb_input = verify_usb_model_inputs(module, out, build, launch, run, retain,
                                            native_qce_bwmon=True, native_mdss=True, **native_venus_options(native_venus, native_mdss=native_mdss))
        verify_ufs_launch_binding(module, guard, out, run, usb_reference=True,
                                  usb_model_inputs=True, native_qce_bwmon=True, native_mdss=True,
                                  native_qfprom_word_reference=native_qfprom_word_reference, native_videocc=native_videocc)


        venus = inputs["venus"]
        child["configuration"] = before["native_venus_configuration"]
        child["input_verification"] = venus["verification"]
        child["stage"] = "original-serial"
        raw = regular_read(out / "guest/serial.log", 64 * 1024 * 1024)
        serial_id = observation(raw)
        original = run.get("observation_snapshot_identities")
        require(type(original) is dict and same_json(original.get("serial"), serial_id),
                "Native Venus serial is not the original normal post-exit snapshot")
        # A timeout/failure-only re-read is not this normal snapshot. The exit,
        # input and original-snapshot gates above must succeed before parsing.
        serial = raw.decode("utf-8", errors="strict")
        require("Linux version " + BUNDLE_RELEASE + " " in serial and module.BOOT_BANNER in serial and
                module.MARKER + "step=pid1 actual=1 expected=1" in serial,
                "Native Venus kernel/PID1 markers differ")
        serial_capture = module.native_venus_observation_capture(out / "guest/serial.log", raw)
        bundle, payload = module.check_native_venus_payloads(
            out / "inputs", build, inputs["manifest"]["sha256"],
            native_qfprom_word_reference=native_qfprom_word_reference, native_videocc=native_videocc,
            native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus))
        require(same_json(bundle, inputs["bundle"]), "Native Venus current full bundle differs")
        expected_record = {}
        selected_receipts_zero = module.retain_native_venus(
            expected_record, (raw, serial_id), out / "guest", out / "inputs", build, payload,
            venus["capture"], inputs["capture"], inputs["mdss_capture"], serial_capture,
            native_qfprom_word_reference=native_qfprom_word_reference, native_videocc=native_videocc,
            native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus))
        expected = expected_record["native_venus_observation"]
        require(type(selected_receipts_zero) is bool and type(expected) is dict and
                expected.get("schema") == "tb371fc-native-venus-runtime-observation-v1" and
                all(type(expected.get(key)) is bool for key in (
                    "diagnostic_available", "verification_completed",
                    "retained_inputs_verified", "retained_serial_verified")) and
                expected.get("passed") is False and expected.get("runtime_qualified") is False and
                expected.get("probe_result_available") is False and expected.get("probe_errno") is None and
                expected.get("live_seq0_associated") is False and
                all(expected.get(key) is False for key in NATIVE_VENUS_FALSE_FIELDS
                    if key != "video_session_qualified"),
                "Native Venus producer result scope or typed observation differs")
        child.update(serial=serial_id, serial_capture=serial_capture,
                     diagnostic_available=expected["diagnostic_available"],
                     producer_result_matches_original=same_json(run.get("native_venus_observation"), expected))
        if "observation" in expected:
            actual = expected["observation"]
            require(type(actual) is dict and
                    all(actual.get(key) is False for key in NATIVE_VENUS_PARSER_FALSE_FIELDS) and
                    actual.get("probe_errno") is None and
                    type(actual.get("protocol_complete")) is bool and
                    type(actual.get("required_module_receipts_zero")) is bool and
                    selected_receipts_zero is bool(expected["verification_completed"] and
                                                   actual["required_module_receipts_zero"]),
                    "Native Venus finite parser scope differs")
            child["observation"] = actual
        else:
            require(selected_receipts_zero is False and expected["diagnostic_available"] is False and
                    expected["verification_completed"] is False,
                    "Native Venus missing observation was promoted")
        for name in ("error", "retention_error"):
            if name in expected:
                require(type(expected[name]) is str and len(expected[name]) <= 240,
                        "Native Venus producer error is not finite")
                child["producer_" + name] = expected[name]
        require(child["producer_result_matches_original"],
                "Original retained Native Venus observation differs")
        child["stage"] = "retention"
        retain(out / "guest/serial.log", serial_id)
        for directory in ("icc-bundle", "inputs/icc-bundle"):
            require(same_json(bundle_snapshot(out / directory, native_qce_bwmon=True, native_mdss=True,
                                              native_venus=True), before["bundle_leaves"]),
                    "Final Native Venus full bundle inventory changed")
            for name, wanted in before["bundle_leaves"].items():
                retain(out / directory / name, wanted)
        for name in receipt_names:
            retain(out / name, raw_identity(READ_SNAPSHOTS[str((out / name).absolute())]))
        require(same_json(verify_mdss_inputs(
            module, out, before, build, launch, run, retain,
            native_qfprom_word_reference=native_qfprom_word_reference,
            l3_icc_memory_snapshot_inputs=True, l3_icc_memory_snapshot_extract=True,
            native_videocc=native_videocc, native_venus=True,
            native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus)), inputs),
            "Native Venus compiled input inode/content changed")
        require(same_json(verify_usb_model_inputs(
            module, out, build, launch, run, retain, native_qce_bwmon=True,
            native_mdss=True, native_venus=True), usb_input),
            "Native Venus USB model input paths or metadata changed")
        require(same_json(verify_native_qfprom_word_reference(
            module, args, before, build, launch, run, retain, native_mdss=True,
            native_qfprom_word_reference=native_qfprom_word_reference), word_input),
            "Native Venus QFPROM source paths or selection changed")
        require(same_json(verify_native_videocc(
            module, args, before, build, launch, run, retain, native_mdss=True,
            native_videocc=native_videocc), videocc_input),
            "Native Venus VIDEOCC source paths or selection changed")
        require(same_json(verify_l3_icc_diagnostic_inputs(
            module, out, before, build, launch, run, native_mdss=True,
            l3_icc_memory_snapshot_inputs=True, l3_icc_memory_snapshot_extract=True,
            native_qfprom_word_reference=native_qfprom_word_reference,
            native_videocc=native_videocc, native_venus=True,
            native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus)), input_check),
            "Native Venus memory and complete payload inputs changed")
        require(same_json(source_snapshot(args), before["sources"]), "Final Native Venus source identity changed")
        require(identity(Path(__file__)) == report["orchestrator"] and
                git(Path(__file__).resolve().parents[2], "rev-parse", "HEAD") == report["workflow_commit"] and
                not git(Path(__file__).resolve().parents[2], "status", "--porcelain", "--untracked-files=no"),
                "Native Venus orchestration source changed")
        module.verify_native_venus_observation_capture(out / "guest/serial.log", raw, serial_capture)
        module.verify_native_venus_input_capture(venus["capture"], out / "inputs")
        for path, wanted in checked.items():
            require(identity(Path(path)) == wanted, "A final Native Venus retained original changed")
        verify_json_snapshots()
        child["retained_receipts"] = {
            name: raw_identity(READ_SNAPSHOTS[str((out / name).absolute())]) for name in receipt_names}
        child["retained_receipts"].update({
            "guest/serial.log": identity_pair(serial_id),
            "inputs/native-venus-plan.h": venus["binding"]["header_identities"]["native-venus-plan.h"],
            "inputs/init": venus["init"],
        })
        completed = dict(verification_completed=expected["verification_completed"],
                         diagnostic_available=expected["diagnostic_available"],
                         retained_inputs_verified=expected["retained_inputs_verified"],
                         retained_serial_verified=expected["retained_serial_verified"],
                         stage="completed" if expected["verification_completed"] else "observed-prefix",
                         source_and_artifacts_unchanged=True, launch_binding_verified=True,
                         current_named_files_independently_reread=True)
        require(len(json.dumps({**child, **completed}, sort_keys=True, allow_nan=False).encode("utf-8")) <=
                NATIVE_VENUS_REPORT_MAX, "Native Venus independent result exceeds its finite budget")
        child.update(completed)
    except Exception as error:
        child["verification_completed"] = False
        child["error"] = {"type": type(error).__name__, "message": str(error)[:240]}
    encoded = json.dumps(child, sort_keys=True, allow_nan=False).encode("utf-8")
    if len(encoded) > NATIVE_VENUS_REPORT_MAX:
        child = {
            "schema": "tb371fc-native-venus-finish-v1", "phase": "finish",
            "stage": "report-budget", "passed": False, "verification_completed": False,
            "diagnostic_available": False, "retained_inputs_verified": False,
            "retained_serial_verified": False, "runtime_qualified": False,
            "probe_result_available": False, "probe_errno": None, "live_seq0_associated": False,
            **{name: False for name in NATIVE_VENUS_FALSE_FIELDS},
            "omitted_report_identity": raw_identity(encoded),
            "error": {"type": "ValueError", "message": "Native Venus result exceeded its 128 KiB report budget"},
        }
    return child


def _l3_icc_trace_window_unavailable(stage, error=None):
    result = {
        "schema": "tb371fc-l3-icc-trace-window-finish-v1", "phase": "finish",
        "passed": False, "verification_completed": False, "diagnostic_available": False,
        "observation_complete": False, "retained_inputs_verified": False,
        "retained_serial_verified": False, "retained_outputs_verified": False,
        "stage": stage, "original_normal_serial_only": True,
        "runtime_fd_inode_independently_reverified": False,
        "runtime_pass_fds_independently_observed": False,
        "producer_same_inode_claim_independently_reverified": False,
        "physical_or_guest_qualification": False,
        **{name: False for name in L3_TRACE_WINDOW_FALSE_FIELDS},
    }
    if error is not None:
        result["error"] = {"type": type(error).__name__, "message": str(error)[:240]}
    return result


def _l3_icc_trace_window_final_child(child, completed_utc):
    """Bound the actual published child after the final timestamp is attached."""
    child["completed_utc"] = completed_utc
    try:
        _l3_icc_trace_window_report_bytes(child)
    except Exception as error:
        child = _l3_icc_trace_window_unavailable("report-budget", error)
        child["completed_utc"] = completed_utc
        _l3_icc_trace_window_report_bytes(child)
        return child, False
    return child, True


def verify_l3_icc_trace_window_retention(module, out, build, child):
    """A final named-file check only rejects change; it never creates a normal tuple."""
    require(type(child) is dict and child.get("retained_inputs_verified") is True and
            child.get("retained_serial_verified") is True and
            child.get("retained_outputs_verified") is True,
            "L3 ICC trace-window original retention did not complete")
    module.verify_l3_icc_trace_window_capture(
        child["input_verification"]["capture"], artifacts=out / "inputs", build_record=build)
    raw, current = module._l3_icc_trace_window_read(
        out / "guest/serial.log", 64 * 1024 * 1024, wanted=identity_pair(child["serial"]))
    _l3_icc_trace_window_capture_shape(current)
    require(same_json(observation(raw), child["serial"]) and
            same_json(current, child["serial_capture"]),
            "Final L3 ICC trace-window original normal serial inode, links or bytes changed")
    for name, cap in L3_TRACE_WINDOW_OUTPUTS.items():
        _, current = module._l3_icc_trace_window_read(
            out / "guest" / name, cap, wanted=child["outputs"][name])
        _l3_icc_trace_window_capture_shape(current)
        require(same_json(current, child["output_capture"][name]),
                "Final L3 ICC trace-window output inode, links or bytes changed")


def _consumer_run_diagnostic(run, retained_raw):
    """Project an already-read run record; this is not a failure revalidation."""
    unavailable = {"available": False, "reason": "projection-unavailable", "qualified": False}
    try:
        require(type(run) is dict and type(retained_raw) is bytes, "diagnostic record shape")
        result = {"available": True, "record_projection_only": True, "qualified": False,
                  "failure_cause_proven": False, "run_json_identity": raw_identity(retained_raw)}
        error = run.get("error")
        result["original_error"] = (
            {"text": error[:240], "identity": raw_identity(error.encode("utf-8")),
             "truncated": len(error) > 240} if type(error) is str else
            {"state": "absent" if "error" not in run else "invalid-type"})
        invalid = []
        for key in ("guest_checks_completed", "guest_kernel_boot_observed", "guest_pid1_observed"):
            result[key] = run.get(key) if type(run.get(key)) is bool else None
            if result[key] is None:
                invalid.append(key)
        value = run.get("qemu_exit_code")
        result["qemu_exit_code"] = value if type(value) is int and -(1 << 31) <= value < (1 << 31) else None
        if result["qemu_exit_code"] is None:
            invalid.append("qemu_exit_code")
        result["invalid_fields"] = invalid
        encoded = (json.dumps({"consumer_run_diagnostic": result}, indent=2, sort_keys=True,
                              ensure_ascii=True, allow_nan=False) + "\n").encode("ascii")
        require(len(encoded) <= 2048, "diagnostic record budget")
        return result
    except Exception:
        return unavailable


def _consumer_serial_failure_scan(module, raw):
    """One bounded scan; logical parsing follows splitlines, identities use physical LF lines."""
    require(type(raw) is bytes and len(raw) <= 64 * 1024 * 1024, "diagnostic serial budget")
    expected = module.expected_steps()
    known_steps = {name for name, _ in expected}
    cpu_steps = {
        "clock-monotonic", "cpu-mask", "dual-icc-domain-edges", "frequency-list",
        "frequency-list-extra", "icc-phandles", "numeric-attribute", "peer-feedback",
        "policy-cpu-link", "policy-deadline", "policy-directory", "policy-frequency-range",
        "policy-inventory", "policy-mask", "policy-wait", "provider-alias",
        "provider-directory", "provider-identity", "reference-identity", "reference-provenance",
        "sysfs-open", "sysfs-path", "sysfs-write", "text-attribute",
    }
    faults = {name: {"count": 0, "first": None}
              for name in ("Kernel panic", "Oops:", "BUG:", "Internal error:")}
    count, prefix, first, tail = 0, 0, None, []
    cpu_count, cpu_first, at, physical_lf = 0, None, 0, 0

    def signed(text):
        require(len(text) <= 20, "diagnostic integer length")
        value = int(text)
        require(-(1 << 63) <= value < (1 << 63), "diagnostic integer range")
        return value

    def wanted(index):
        return ({"step": expected[index][0], "value": expected[index][1]}
                if index < len(expected) else None)

    while at < len(raw):
        end = raw.find(b"\n", at)
        end = len(raw) if end < 0 else end + 1
        physical = raw[at:end]
        at, physical_lf = end, physical_lf + 1
        text = physical.decode("utf-8", errors="strict")
        line_identity = None
        def location():
            nonlocal line_identity
            if line_identity is None:
                line_identity = {"physical_lf": physical_lf, "line_identity": raw_identity(physical)}
            return dict(line_identity)
        for name, row in faults.items():
            occurrences = text.count(name)
            row["count"] += occurrences
            if occurrences and row["first"] is None:
                row["first"] = location()
        # Splitting inside LF lines also honors the old parser's CR/VT/Unicode
        # separators. Several logical rows can therefore share one physical identity.
        for line in text.splitlines():
            if module.MARKER in line:
                payload = line.split(module.MARKER, 1)[1]
                match = re.fullmatch(r"step=([a-z0-9-]+) actual=(-?\d+) expected=(-?\d+)", payload)
                observed = {"state": "malformed"}
                equal = False
                if match is not None:
                    name, actual, declared = match.groups()
                    actual, declared = signed(actual), signed(declared)
                    observed = ({"state": "parsed", "step": name, "actual": actual, "expected": declared}
                                if name in known_steps else {"state": "unknown-step"})
                    equal = (count < len(expected) and (name, actual) == expected[count] and
                             actual == declared)
                row = {"marker_index": count, **location()}
                tail = (tail + [row])[-4:]
                if first is None:
                    if equal:
                        prefix += 1
                    else:
                        first = {**row, "expected": wanted(count), "observed": observed}
                count += 1
            if module.CPUFREQ_MARKER in line:
                console, payload = line.split(module.CPUFREQ_MARKER, 1)
                if payload != "record=error" and not payload.startswith("record=error "):
                    continue
                cpu_count += 1
                if cpu_first is None:
                    cpu_first = {"state": "unparsed", **location()}
                    match = re.fullmatch(r"record=error step=([a-z0-9-]+) code=(-?(?:0|[1-9][0-9]{0,18}))",
                                         payload)
                    if (match is not None and match[1] in cpu_steps and
                            line.count(module.CPUFREQ_MARKER) == 1 and len(line.encode("utf-8")) <= 1024 and
                            re.fullmatch(r"(?:\[\s*\d+\.\d+\]\s+)?", console) is not None):
                        value = signed(match[2])
                        cpu_first.update(state="parsed", step=match[1], code=value)
    if first is None and count < len(expected):
        first = {"marker_index": count, "expected": wanted(count),
                 "observed": {"state": "not-observed"}}
    return {
        "available": True, "single_bounded_scan": True, "qualified": False,
        "failure_cause_proven": False, "unobserved_does_not_exclude_failure": True,
        "line_identity_preserves_original_terminators": True,
        "guest_markers": {"observed": count != 0, "expected_count": len(expected),
                          "observed_count": count, "matching_prefix_count": prefix,
                          "first_difference": first, "tail_identities": tail},
        "cpufreq_errors": {"observed_count": cpu_count, "first": cpu_first},
        "kernel_fault_patterns": faults,
    }


def _consumer_serial_diagnostic(module, raw, original, producer, initial_serial, current_serial,
                                run_diagnostic):
    """Explain the original compound rejection without supplying substitute observations."""
    serial_id = observation(raw)
    bindings = {
        "normal_snapshot_identity_matches_current":
            type(original) is dict and same_json(original.get("serial"), serial_id),
        "producer_serial_identity_matches_current":
            same_json(producer.get("serial_identity"), serial_id),
        "original_opened_fd_capture_matches_current": same_json(current_serial, initial_serial),
        "producer_serial_identity_present": "serial_identity" in producer,
    }
    result = {"available": True, "qualified": False, "failure_cause_proven": False,
              "bindings": bindings, "serial_identity": serial_id}
    try:
        error = producer.get("error")
        if (type(error) is dict and set(error) == {"code", "detail"} and
                error.get("code") == "trace-window-input-or-retention-rejected" and
                type(error.get("detail")) is str and len(error["detail"]) <= 240):
            result["producer_error"] = dict(error)
        elif error == {"code": "original-normal-runtime-serial-unavailable"}:
            result["producer_error"] = dict(error)
        else:
            result["producer_error"] = {"state": "absent" if error is None else "unrecognized-shape"}
        result["scan"] = {"available": False, "reason": "original-snapshot-or-capture-not-bound"}
        if (bindings["normal_snapshot_identity_matches_current"] and
                bindings["original_opened_fd_capture_matches_current"]):
            try:
                result["scan"] = _consumer_serial_failure_scan(module, raw)
            except Exception:
                result["scan"] = {"available": False, "reason": "projection-unavailable"}
        encoded = (json.dumps({"consumer_run_diagnostic": run_diagnostic,
                               "consumer_serial_diagnostic": result}, indent=2, sort_keys=True,
                              ensure_ascii=True, allow_nan=False) + "\n").encode("ascii")
        require(len(encoded) <= 8 * 1024, "consumer diagnostics combined budget")
        return result
    except Exception:
        return {"available": False, "reason": "projection-unavailable", "qualified": False,
                "bindings": bindings}


def _provider_census_diagnostic(module, linux_repo, raw, serial_id):
    """Decode only the already-bound normal bytes; never open a runtime input."""
    schema = "tb371fc-l3-icc-provider-census-diagnostic-v1"
    stage, decoder = "source", None
    try:
        relative = LINUX_PREFIX + "l3_icc_provider_census.py"
        path = linux_repo / relative
        source_raw = regular_read(path, 1024 * 1024)
        source_id = raw_identity(source_raw)
        require(source_id == {"bytes": 21990, "sha256": LINUX_FILES[relative]},
                "census decoder source differs")
        decoder = module.load_guard("cpufreq_provider_census_finish_decoder", source_raw, path)
        stage = "decode"
        observed = decoder.decode_census(raw)
        stage = "projection"
        require(same_json(observed["serial_identity"], {
            "bytes": serial_id["bytes"], "sha256": serial_id["sha256"],
            "physical_lines": serial_id["line_count"],
            "ends_with_newline": serial_id["ends_with_newline"]}),
            "census serial identity differs")
        require(observed["schema"] == "tb371fc-l3-icc-provider-census-observation-v1" and
                observed["protocol_complete"] is True and observed["observation_consistent"] is True and
                observed["qualified"] is False and
                tuple(node["index"] for node in observed["nodes"]) == tuple(range(14)) and
                len(observed["output_link_samples"]) <= 16 and
                set(observed["scope"]) == set(decoder.SCOPE_KEYS) and
                all(value is False for value in observed["scope"].values()),
                "census observation shape or scope differs")

        # Fixed columns avoid repeating long keys in the bounded pretty report.
        # Every node and every output sample is retained, including negative rc.
        comparison_keys = ("of_before_matches", "of_after_matches", "of_link_equal",
                           "driver_before_matches", "driver_after_matches", "driver_link_equal")
        path_keys = ("first_match", "of_before", "of_after", "driver_before", "driver_after")
        directory_keys = ("open_rc", "read_rc", "close_rc", "eof", "entries", "references", "errors")
        node_columns = (
            "index", "matches", "first_match_rc", *comparison_keys,
            "of_before_rc", "of_after_rc", "driver_before_rc", "driver_after_rc",
            "state_before_rc", "state_before_value", "state_before_interpretation",
            "state_after_rc", "state_after_value", "state_after_interpretation",
            "waiting_before_rc", "waiting_before_value", "waiting_before_interpretation",
            "waiting_after_rc", "waiting_after_value", "waiting_after_interpretation",
            "link_open_rc", "link_read_rc", "link_close_rc", "link_eof",
            "link_entries", "link_references", "link_errors",
            "first_match_identity", "of_before_identity", "of_after_identity",
            "driver_before_identity", "driver_after_identity",
            "node_physical_lf", "attributes_physical_lf")
        link_columns = (
            "index", "origin_supplier_mask", "origin_consumer_mask", "relation_errors",
            "status_rc", "status_value", "status_interpretation",
            "sync_only_rc", "sync_only_value", "sync_only_interpretation",
            "runtime_pm_rc", "runtime_pm_value", "runtime_pm_interpretation",
            "auto_remove_rc", "auto_remove_value", "auto_remove_interpretation",
            "devlink_identity", "supplier_rc", "supplier_same_path_node_indices", "supplier_identity",
            "consumer_rc", "consumer_same_path_node_indices", "consumer_identity", "physical_lf")

        def path_identity(value):
            if value["rc"] != 1:
                return None
            identity = raw_identity(value["value"].encode("ascii"))
            return [identity["bytes"], identity["sha256"]]

        def same_path_nodes(value):
            if value["rc"] != 1:
                return []
            return [node["index"] for node in observed["nodes"]
                    if node["producer_match_count"] == 1 and
                    node["paths"]["first_match"]["rc"] == 1 and
                    node["paths"]["first_match"]["value"] == value["value"]]

        nodes = []
        for node in observed["nodes"]:
            paths = node["paths"]
            attributes = (node["state_synced"]["before"], node["state_synced"]["after"],
                          node["waiting_for_supplier"]["before"], node["waiting_for_supplier"]["after"])
            row = [
                node["index"], node["producer_match_count"], paths["first_match"]["rc"],
                *(node["comparison_bits"][key] for key in comparison_keys),
                *(paths[key]["rc"] for key in path_keys[1:]),
                *(attribute[key] for attribute in attributes for key in ("rc", "value", "interpretation")),
                *(node["link_directory"][key] for key in directory_keys),
                *(path_identity(paths[key]) for key in path_keys),
                node["node_record"]["physical_lf"], node["attributes_record"]["physical_lf"]]
            require(len(row) == len(node_columns), "census node projection width differs")
            nodes.append(row)
        links = []
        for link in observed["output_link_samples"]:
            paths = link["paths"]
            attributes = link["attributes"]
            row = [
                link["index"], link["origin_supplier_mask"], link["origin_consumer_mask"],
                link["relation_errors"],
                *(attributes[name][key] for name in ("status", "sync_only", "runtime_pm", "auto_remove")
                  for key in ("rc", "value", "interpretation")),
                path_identity(paths["devlink"]),
                paths["supplier"]["rc"], same_path_nodes(paths["supplier"]), path_identity(paths["supplier"]),
                paths["consumer"]["rc"], same_path_nodes(paths["consumer"]), path_identity(paths["consumer"]),
                link["record"]["physical_lf"]]
            require(len(row) == len(link_columns), "census link projection width differs")
            links.append(row)
        require(len(links) == observed["sample_verification"]["sample_count"],
                "census projection lost a sample")
        compact = json.dumps(observed, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                             allow_nan=False).encode("ascii")
        projection = {
            "schema": schema, "available": True, "qualified": False,
            "decoder_identity": source_id, "decoded_report_identity": raw_identity(compact),
            "serial_identity": observed["serial_identity"],
            "protocol_complete": True, "observation_consistent": True,
            "records": observed["records"], "protocol_bytes": observed["protocol_bytes"],
            "post_extract_call_reported": observed["post_extract_call_reported"],
            "collection_finished_reported": observed["collection_finished_reported"],
            "platform_directory": observed["platform_directory"],
            "target_columns": ["index", "expected_of", "expected_driver"],
            "targets": [[node["index"], node["expected_of"], node["expected_driver"]]
                        for node in observed["nodes"]],
            "node_columns": list(node_columns), "nodes": nodes,
            "link_columns": list(link_columns), "links": links,
            "path_identity_columns": ["ascii_bytes", "sha256"],
            "path_identity_covers_terminator": False,
            "same_path_node_indices_are_binding_proof": False,
            "producer_link_summary": observed["producer_link_summary"],
            "sample_verification": observed["sample_verification"],
            "scope": observed["scope"],
            **{name: observed[name] for name in (
                "source_or_binary_identity_authenticated", "sysfs_reread",
                "driver_probe_succeeded_inferred", "nonactive_is_a_blocker_set", "raw_serial_in_report")},
            "report_bytes_limit": 40 * 1024,
        }
        require(all(projection[name] is False for name in (
                    "source_or_binary_identity_authenticated", "sysfs_reread",
                    "driver_probe_succeeded_inferred", "nonactive_is_a_blocker_set", "raw_serial_in_report")),
                "census projection scope differs")
        rendered = (json.dumps({"provider_census_diagnostic": projection}, indent=2, sort_keys=True,
                               ensure_ascii=True, allow_nan=False) + "\n").encode("ascii")
        require(len(rendered) <= 40 * 1024, "census-projection-budget")
        return projection
    except Exception as error:
        unavailable = {"schema": schema, "available": False, "qualified": False,
                       "stage": stage, "reason": "projection-unavailable"}
        if decoder is not None and type(error) is getattr(decoder, "CensusError", None):
            code = str(error)
            if re.fullmatch(r"census-[a-z0-9-]{1,64}", code):
                unavailable["code"] = code
        elif type(error) is ValueError and str(error) == "census-projection-budget":
            unavailable["reason"] = "projection-budget"
        return unavailable


def _with_provider_census_diagnostic(child, diagnostic):
    """Optional publication after original retention, with no verdict replacement."""
    if diagnostic is None:
        return child
    for value in (diagnostic, {
            "schema": "tb371fc-l3-icc-provider-census-diagnostic-v1",
            "available": False, "qualified": False, "reason": "child-budget"}):
        try:
            candidate = {**child, "provider_census_diagnostic": value}
            # This is admission headroom only. The unchanged final-child helper
            # still checks the actual UTC and the complete published object.
            _l3_icc_trace_window_report_bytes({
                **candidate, "completed_utc": "9999-12-31T23:59:59.999999+00:00"})
            return candidate
        except Exception:
            pass
    return child


# Reuse only the bounded public matcher from l3_memory_artifact_review.py at
# bc9f252cbef16e749e7fb5c3db699c8d11690d4c. No old-reader import or input read.
# The Linux format identities below are source references, not runtime captures.
VENUS_MESSAGE_SOURCE_COMMIT = "85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e"
VENUS_MESSAGE_SOURCES = {
    "drivers/base/dd.c": {"bytes": 38838, "sha256": "d7321d96a19b4dbf2fdea8bae5ac3cbd1956a775668c70f34845c6594cab6689"},
    "drivers/base/firmware_loader/main.c": {"bytes": 43901, "sha256": "3978495072e91a47c362f0af8f122860ce6f4ee3a980f7f3ccf32d6b443b5bea"},
    "drivers/media/platform/qcom/venus/pm_helpers.c": {"bytes": 25726, "sha256": "04e8647f7886696f892db754529c722341336f87a4959708a5a8d1278a0a410c"},
    "drivers/media/platform/qcom/venus/firmware.c": {"bytes": 8426, "sha256": "faf2f558e6a3c559f37783956c699a578580e2f8ee30a0bd45514bc4909bb8a6"},
    "drivers/soc/qcom/mdt_loader.c": {"bytes": 13187, "sha256": "135cca918b03f795d31cd12831aa84cab03a21ee39cda8665d09218d2cca5567"},
    "drivers/media/platform/qcom/venus/hfi_venus.c": {"bytes": 41698, "sha256": "89e0dbeac4cf94d200eb9ebfc6a7798079408935cb3f5bdc4109e0c73f634b43"},
}
VENUS_MESSAGE_LINE_LIMIT = 512  # Includes LF and an optional single preceding CR.
VENUS_MESSAGE_SCAN_LIMIT = 1_000_000
VENUS_MESSAGE_SAMPLE_LIMIT = 16
VENUS_MESSAGE_PREFIX = re.compile(
    rb"(?:<[0-7]>)?(?:\[[ ]*[0-9]{1,12}(?:\.[0-9]{1,9})?\][ ]+)?"
    rb"(?:(?P<driver>[A-Za-z0-9_.-]{1,64}) "
    rb"(?P<device>[A-Za-z0-9_.:@+-]{1,96}): )?(?P<message>[ -~]+)")
VENUS_MESSAGE_RC = rb"(?P<rc>0|-?[1-9][0-9]{0,9})"
VENUS_MESSAGE_TOKEN = rb"[!-~]{1,192}"  # Matched but never emitted, including paths.
VENUS_MESSAGE_FORMATS = (
    ("probe-error", rb"probe with driver qcom-venus failed with error " + VENUS_MESSAGE_RC),
    ("probe-defer", rb"Driver qcom-venus requests probe deferral"),
    ("probe-reject", rb"probe with driver qcom-venus rejects match " + VENUS_MESSAGE_RC),
    ("nonlegacy-binding", rb"non legacy binding"),
    ("opp-table-error", rb"invalid OPP table in device tree"),
    ("firmware-load-error", rb"fail to load video firmware"),
    ("firmware-direct-error", rb"Direct firmware load for " + VENUS_MESSAGE_TOKEN
     + rb" failed with error " + VENUS_MESSAGE_RC),
    ("firmware-memory-region-missing", rb"no memory-region specified"),
    ("firmware-memory-region-lookup-error", rb"failed to lookup reserved memory-region"),
    ("mdt-metadata-error", rb"error " + VENUS_MESSAGE_RC + rb" reading firmware "
     + VENUS_MESSAGE_TOKEN + rb" metadata"),
    ("mdt-init-error", rb"error " + VENUS_MESSAGE_RC + rb" initializing firmware " + VENUS_MESSAGE_TOKEN),
    ("mdt-setup-error", rb"error " + VENUS_MESSAGE_RC + rb" setting up firmware " + VENUS_MESSAGE_TOKEN),
    ("mdt-segment-load-error", rb"error " + VENUS_MESSAGE_RC + rb" loading " + VENUS_MESSAGE_TOKEN),
    ("mdt-segment-range-error", rb"segment outside memory range"),
    ("hfi-uc-region-error", rb"invalid setting for UC_REGION"),
    ("hfi-core-reset-error", rb"failed to reset venus core"),
    ("hfi-command-queue-error", rb"write to iface cmd queue failed \(" + VENUS_MESSAGE_RC + rb"\)"),
)

VENUS_MESSAGE_REPORT_LIMIT = 16 * 1024


def _venus_message_ends(rows, limit):
    return rows if len(rows) <= limit else rows[:limit // 2] + rows[-(limit // 2):]


def observe_venus_source_messages(raw):
    """Project listed formats in physical LF order; no probe/errno causality."""
    require(type(raw) is bytes and len(raw) <= 64 * 1024 * 1024,
            "venus-message-input-budget")
    cursor = lines = matched = other_device = unattributed = 0
    overlong = controls = rc_out_of_range = 0
    categories, samples, fragment = {}, [], None
    while cursor < len(raw) and lines < VENUS_MESSAGE_SCAN_LIMIT:
        end = raw.find(b"\n", cursor)
        if end < 0:
            fragment = {"physical_lf": lines + 1, "identity": raw_identity(raw[cursor:])}
            cursor = len(raw)
            break
        lines += 1
        wire = raw[cursor:end + 1]
        cursor = end + 1
        if len(wire) > VENUS_MESSAGE_LINE_LIMIT:
            overlong += 1
            continue
        body = wire[:-1]
        if body.endswith(b"\r"):
            body = body[:-1]
        if any(value < 32 or value > 126 for value in body):
            controls += 1
            continue
        prefix = VENUS_MESSAGE_PREFIX.fullmatch(body)
        if prefix is None:
            continue
        for category, pattern in VENUS_MESSAGE_FORMATS:
            message = re.fullmatch(pattern, prefix["message"])
            if message is None:
                continue
            rc = message.groupdict().get("rc")
            rc = None if rc is None else int(rc)
            if rc is not None and not -(2**31) <= rc <= 0:
                rc_out_of_range += 1
                break
            if prefix["driver"] is None:
                unattributed += 1
                break
            if prefix["driver"] != b"qcom-venus" or prefix["device"] != b"aa00000.video-codec":
                other_device += 1
                break
            matched += 1
            row = categories.setdefault(category, {"count": 0, "first_physical_lf": lines,
                                                   "last_physical_lf": lines})
            row["count"] += 1
            row["last_physical_lf"] = lines
            samples.append({"category": category, "physical_lf": lines, "message_errno": rc,
                            "target_driver_matched": True, "target_device_token_matched": True,
                            "line_identity": raw_identity(wire)})
            samples = _venus_message_ends(samples, VENUS_MESSAGE_SAMPLE_LIMIT)
            break
    return {
        "schema": "tb371fc-venus-source-message-observation-v1",
        "serial_identity": raw_identity(raw),
        "source_format_references": {"repository": "gregkh/linux",
                                     "commit": VENUS_MESSAGE_SOURCE_COMMIT,
                                     "files": VENUS_MESSAGE_SOURCES},
        "target": {"driver": "qcom-venus", "device": "aa00000.video-codec"},
        "line_identity_includes_lf_and_any_terminal_cr": True,
        "physical_lf_lines_scanned": lines, "physical_lf_limit": VENUS_MESSAGE_SCAN_LIMIT,
        "line_bytes_limit": VENUS_MESSAGE_LINE_LIMIT,
        "scan_reached_end": cursor == len(raw),
        "format_coverage_complete": cursor == len(raw) and fragment is None
                                    and overlong == controls == rc_out_of_range == 0,
        "unterminated_fragment": fragment,
        "overlong_line_count": overlong, "control_or_nonascii_line_count": controls,
        "out_of_range_errno_line_count": rc_out_of_range,
        "known_message_other_device_count": other_device,
        "known_message_without_device_prefix_count": unattributed,
        "target_message_count": matched,
        "observation_status": "observed" if matched else "not-observed",
        "categories": categories, "samples": samples,
        "sample_limit": VENUS_MESSAGE_SAMPLE_LIMIT, "emitted_sample_count": len(samples),
        "omitted_target_message_count": matched - len(samples),
        "sample_selection": "first eight and last eight target matches in the scanned LF prefix",
        "scope": {
            "physical_serial_order_only": True, "only_listed_formats_recognized": True,
            "other_device_messages_counted_as_target": False, "raw_lines_or_paths_emitted": False,
            "source_bytes_reobserved": False, "complete_capture_proven": False,
            "single_probe_attempt_associated": False, "probe_callback_entry_proven": False,
            "probe_success_proven": False, "message_errno_is_probe_errno": False,
            "firmware_or_hfi_success_proven": False, "failure_cause_inferred": False,
            "seq0_associated": False, "runtime_qualified": False, "physical_qualified": False,
        },
    }


def _venus_source_messages_diagnostic(raw, serial_id):
    """Project only retained normal bytes; source messages do not supply probe errno."""
    schema = "tb371fc-venus-source-messages-diagnostic-v1"
    try:
        observed = observe_venus_source_messages(raw)
        require(same_json(observed["serial_identity"], identity_pair(serial_id)) and
                same_json(observation(raw), serial_id),
                "venus-message-serial-binding")
        result = {
            "schema": schema, "available": True, "qualified": False,
            "original_normal_serial_only": True,
            "serial_identity_matches_bound_capture": True,
            "serial_identity": serial_id, "observation": observed,
            "report_bytes_limit": VENUS_MESSAGE_REPORT_LIMIT,
        }
        rendered = (json.dumps({"venus_source_messages_diagnostic": result},
                               indent=2, sort_keys=True, ensure_ascii=True,
                               allow_nan=False) + "\n").encode("ascii")
        require(len(rendered) <= VENUS_MESSAGE_REPORT_LIMIT,
                "venus-message-projection-budget")
        return result
    except Exception as error:
        reason = ("projection-budget" if type(error) is ValueError and
                  str(error) == "venus-message-projection-budget" else "projection-unavailable")
        return {"schema": schema, "available": False, "qualified": False, "reason": reason}


def _with_venus_source_messages_diagnostic(child, diagnostic):
    """Keep the existing child and census when optional source messages do not fit."""
    if diagnostic is None:
        return child
    for value in (diagnostic, {
            "schema": "tb371fc-venus-source-messages-diagnostic-v1",
            "available": False, "qualified": False, "reason": "child-budget"}):
        try:
            candidate = {**child, "venus_source_messages_diagnostic": value}
            _l3_icc_trace_window_report_bytes({
                **candidate, "completed_utc": "9999-12-31T23:59:59.999999+00:00"})
            return candidate
        except Exception:
            pass
    return child


def finish_l3_icc_trace_window(args, report, before, build, launch, run, common_retained, *,
                                native_mdss=False, native_qfprom_word_reference=None,
                                l3_icc_memory_snapshot_inputs=False,
                                l3_icc_memory_snapshot_extract=False,
                                native_videocc=False, native_venus=False,
                                native_venus_firmware_inputs=False,
                                native_venus_firmware_directory=None, l3_icc_trace_window=False):
    """Read the original normal capture and retained outputs without rewriting them."""
    out = args.output
    cohort = selected_bundle_cohort(native_venus=native_venus,
                                    l3_icc_memory_snapshot_inputs=l3_icc_memory_snapshot_inputs)
    child = _l3_icc_trace_window_unavailable("shared-inputs")
    serial_diagnostic = None
    census_diagnostic = None
    child.update(
        workflow_commit=report["workflow_commit"], workflow_run_id=report["workflow_run_id"],
        workflow_run_attempt=report["workflow_run_attempt"], prepare_receipt_sha256=args.prepare_sha256,
        qemu=ELF_ID, qemu_source_commit=QEMU_COMMIT, qemu_source_tree=QEMU_TREE,
        linux_source_commit=LINUX_COMMIT, linux_source_tree=LINUX_TREE,
        bundle_source_run_id=cohort["run_id"], bundle_source_artifact_id=cohort["artifact_id"])
    checked = dict(common_retained)

    def retain(path, wanted):
        expected = identity_pair(wanted)
        require(same_json(identity(path), expected), "L3 ICC trace-window retained original differs")
        checked[str(Path(path).absolute())] = expected

    try:
        require(native_venus is True and native_mdss is True and native_videocc is True and
                l3_icc_memory_snapshot_inputs is True and l3_icc_memory_snapshot_extract is True and
                l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus),
                "L3 ICC trace-window finish requires its complete explicit selection")
        receipt_names = ("prepare.json", "inputs/build.json", "guest/launch.json", "guest/run.json",
                         "qemu-artifact-contract.json")
        for name, record in (("prepare.json", before), ("inputs/build.json", build),
                             ("guest/launch.json", launch), ("guest/run.json", run)):
            original = read_json(out / name, args.prepare_sha256 if name == "prepare.json" else None)
            require(same_json(original, record), "L3 ICC trace-window argument differs from retained JSON: " + name)
        require(same_json(source_snapshot(args), before["sources"]),
                "L3 ICC trace-window fixed source selection changed")
        module = import_pinned_module("cpufreq_trace_window_finish_consumer",
                                     args.linux_repo / LINUX_PREFIX / "mm8013_ktz_consumer.py")
        guard = import_pinned_module("cpufreq_trace_window_finish_guard",
                                    args.qemu_source / "tb371fc/scripts/model_only.py")
        options = dict(native_mdss=True, native_videocc=True, native_venus=True,
                       l3_icc_memory_snapshot_inputs=True, l3_icc_memory_snapshot_extract=True,
                       native_qfprom_word_reference=native_qfprom_word_reference,
                       native_venus_firmware_inputs=native_venus_firmware_inputs,
                       native_venus_firmware_directory=native_venus_firmware_directory,
                       l3_icc_trace_window=True)
        input_check = verify_l3_icc_diagnostic_inputs(
            module, out, before, build, launch, run, **options, _trace_kernel_configuration=True)
        trace_input = input_check["trace_window_inputs"]
        kernel_configuration = input_check[L3_TRACE_KERNEL_CONFIG_FIELD]
        require(same_json(before.get(L3_TRACE_KERNEL_CONFIG_FIELD), kernel_configuration) and
                all(L3_TRACE_KERNEL_CONFIG_FIELD not in value for value in (build, launch, run)),
                "L3 ICC trace-window prepared kernel config projection differs or has a producer field")
        inputs = verify_mdss_inputs(module, out, before, build, launch, run, retain,
                                   **{name: value for name, value in options.items() if name != "native_mdss"})
        usb_input = verify_usb_model_inputs(module, out, build, launch, run, retain,
                                           native_qce_bwmon=True, native_mdss=True, native_venus=True)
        word = verify_native_qfprom_word_reference(
            module, args, before, build, launch, run, retain, native_mdss=True,
            native_qfprom_word_reference=native_qfprom_word_reference)
        videocc = verify_native_videocc(module, args, before, build, launch, run, retain,
                                       native_mdss=True, native_videocc=True)
        json_fields(build, {"profile": PROFILE, "build_completed": True, "guest_started": False,
                            "kernel_rebuilt": False, "modules_rebuilt": False,
                            "tsens_reference_configuration": CONFIGURATION,
                            "icc_kernel_bundle": before["icc_kernel_bundle"]}, "L3 ICC trace-window build")
        flags = {"guest_checks_completed", "guest_kernel_boot_observed", "guest_pid1_observed"}
        require(type(launch) is dict and "qemu_launch_attempted" not in launch and
                flags <= set(launch) and all(launch[key] is False for key in flags) and
                type(run.get("guest_checks_completed")) is bool,
                "L3 ICC trace-window original launch flags differ")
        for key, value in launch.items():
            if key not in flags:
                require(key in run and same_json(run[key], value),
                        "L3 ICC trace-window shared launch field differs: " + key)
        json_fields(run, {"qemu_launch_attempted": True, "qemu_binary_unchanged": True,
                          "qemu_exit_code": 0, "guest_kernel_boot_observed": True, "guest_pid1_observed": True,
                          "profile": PROFILE, "qemu": ELF_ID, "qemu_source_commit": QEMU_COMMIT,
                          "qemu_source_tree": QEMU_TREE, "host_hardware_forwarding": False,
                          "tsens_reference_configuration": CONFIGURATION,
                          "icc_kernel_bundle": before["icc_kernel_bundle"],
                          "artifacts": build["artifacts"], "dt_contract": build["dt_contract"]},
                    "L3 ICC trace-window normal-exit input")
        require(same_json(before.get("qemu"), ELF_ID), "L3 ICC trace-window prepared QEMU differs")
        contract = read_json(out / "qemu-artifact-contract.json")
        require(same_json(run.get("qemu_artifact_contract"), {**before["contract"], "contract": contract}),
                "L3 ICC trace-window artifact contract differs")
        for key, relative in (("model_only_guard", "tb371fc/scripts/model_only.py"),
                              ("qemu_board_source", "hw/arm/lenovo-tb371fc.c"),
                              ("tsens_model_source", "hw/misc/qcom-tsens24xx.c")):
            require(same_json(run.get(key), before["sources"]["qemu"]["files"][relative]),
                    "L3 ICC trace-window model or guard source differs")
        require(same_json(run.get("cpufreq_model_sources"), {
            name: before["sources"]["qemu"]["files"][name]
            for name in ("hw/misc/qcom-cpufreq-hw.c", "hw/misc/qcom-devfreq-fw.c")}),
            "L3 ICC trace-window CPUFreq model sources differ")
        names = {"Image", "initramfs.cpio.gz", "consumer.dtb", "round17-baseline.dtb"}
        require(set(build["artifacts"]) == names | {"init"} and
                type(run.get("launch_artifacts")) is dict and set(run["launch_artifacts"]) == names,
                "L3 ICC trace-window original artifact roles differ")
        for name, wanted in build["artifacts"].items():
            retain(out / "inputs" / name, wanted)
        for name in names:
            require(same_json(run["launch_artifacts"][name], build["artifacts"][name]),
                    "L3 ICC trace-window selected launch identity differs")
            retain(out / "guest/launch-artifacts" / name, build["artifacts"][name])
        retain(out / "qemu-artifact-contract.json", before["contract"])
        retain(out / "guest/executable/qemu", ELF_ID)
        verify_ufs_launch_binding(
            module, guard, out, run, usb_reference=True, usb_model_inputs=True,
            native_qce_bwmon=True, native_mdss=True,
            native_qfprom_word_reference=native_qfprom_word_reference, native_videocc=True)

        child["stage"] = "original-normal-serial"
        producer = run.get(L3_TRACE_WINDOW_FIELDS[3])
        require(type(producer) is dict, "L3 ICC trace-window original producer result is missing")
        producer_raw = (json.dumps({L3_TRACE_WINDOW_FIELDS[3]: producer}, indent=2, sort_keys=True,
                                  ensure_ascii=True, allow_nan=False) + "\n").encode("ascii")
        require(len(producer_raw) <= L3_TRACE_WINDOW_REPORT_MAX,
                "L3 ICC trace-window producer pretty report exceeds 128 KiB")
        initial_serial = producer.get("serial_capture")
        _l3_icc_trace_window_capture_shape(initial_serial)
        raw, current_serial = module._l3_icc_trace_window_read(out / "guest/serial.log", 64 * 1024 * 1024)
        serial_id = observation(raw)
        original = run.get("observation_snapshot_identities")
        try:
            serial_diagnostic = _consumer_serial_diagnostic(
                module, raw, original, producer, initial_serial, current_serial,
                report.get("consumer_run_diagnostic"))
        except Exception:
            serial_diagnostic = {"available": False, "reason": "projection-unavailable", "qualified": False}
        require(type(original) is dict and same_json(original.get("serial"), serial_id) and
                same_json(producer.get("serial_identity"), serial_id) and
                same_json(current_serial, initial_serial),
                "L3 ICC trace-window serial is not the original normal opened-FD capture")
        serial = raw.decode("utf-8", errors="strict")
        require("Linux version " + BUNDLE_RELEASE + " " in serial and module.BOOT_BANNER in serial and
                module.MARKER + "step=pid1 actual=1 expected=1" in serial,
                "L3 ICC trace-window kernel/PID1 markers differ")
        census_diagnostic = _provider_census_diagnostic(module, args.linux_repo, raw, serial_id)
        decoder_path = module.HERE / "l3_icc_trace_window.py"
        decoder_raw, decoder_capture = module._l3_icc_trace_window_read(
            decoder_path, 1024 * 1024, wanted=L3_TRACE_WINDOW_SOURCES[decoder_path.name])
        require(same_json(decoder_capture, trace_input["capture"][str(decoder_path)]),
                "L3 ICC trace-window decoder differs from its initial input capture")
        decoder = module.load_guard("cpufreq_trace_window_finish_decoder", decoder_raw, decoder_path)
        decoded = decoder.decode_l3_icc_trace_window(raw)
        require(type(decoded) is dict and set(decoded) == {"wire", "trace", "report"},
                "L3 ICC trace-window decoder result shape differs")
        observed = decoded["report"]
        wire, trace = decoded["wire"], decoded["trace"]
        require(type(wire) is bytes and 0 < len(wire) <= 128 * 1024 and
                type(trace) is bytes and len(trace) <= 16 * 1024 and type(observed) is dict and
                observed.get("schema") == "tb371fc-l3-icc-trace-window-result-v1" and
                observed.get("transport_complete") is True and observed.get("diagnostic_available") is True and
                type(observed.get("observation_complete")) is bool and
                same_json(observed.get("wire_identity"), raw_identity(wire)) and
                observed.get("manifest_sha256") == inputs["manifest"]["sha256"] and
                all(observed.get(key) is False for key in L3_TRACE_WINDOW_FALSE_FIELDS),
                "L3 ICC trace-window decoded transport, manifest or scope differs")
        output_bytes = dict(zip(L3_TRACE_WINDOW_OUTPUTS, (wire, trace)))
        output_ids, output_capture = {}, {}
        for name, cap in L3_TRACE_WINDOW_OUTPUTS.items():
            retained, captured = module._l3_icc_trace_window_read(out / "guest" / name, cap)
            _l3_icc_trace_window_capture_shape(captured)
            require(retained == output_bytes[name],
                    "L3 ICC trace-window retained output differs from its original serial")
            output_ids[name] = raw_identity(retained)
            output_capture[name] = captured
        expected_producer = {
            "schema": "tb371fc-l3-icc-trace-window-retention-v1",
            "diagnostic_available": True, "verification_completed": observed["observation_complete"],
            "retained_inputs_verified": True, "retained_serial_verified": True,
            "retained_outputs_verified": True, "original_normal_serial_only": True,
            "runtime_fd_inode_independently_reverified": False,
            "qualified": False, "icc_causality_proven": False, "strict_l3_qualified": False,
            "qemu_mmio_time_associated": False, "physical_or_guest_qualification": False,
            "serial_identity": serial_id, "serial_capture": initial_serial, "observation": observed,
            "outputs": output_ids, "output_capture": output_capture,
        }
        require(same_json(producer, expected_producer),
                "L3 ICC trace-window producer result differs from independently decoded originals")
        completed = {
            **child, "stage": "retention", "configuration": trace_input["configuration"],
            L3_TRACE_KERNEL_CONFIG_FIELD: kernel_configuration,
            "input_verification": trace_input, "serial": serial_id, "serial_capture": initial_serial,
            "observation": observed, "outputs": output_ids, "output_capture": output_capture,
            "producer_result_identity": raw_identity(producer_raw),
            "producer_result_matches_original": True, "diagnostic_available": True,
            "observation_complete": observed["observation_complete"],
            "verification_completed": observed["observation_complete"],
            "retained_inputs_verified": True, "retained_serial_verified": True,
            "retained_outputs_verified": True,
        }
        _l3_icc_trace_window_report_bytes(completed)
        for directory in ("icc-bundle", "inputs/icc-bundle"):
            require(same_json(bundle_snapshot(out / directory, native_qce_bwmon=True,
                                             native_mdss=True, native_venus=True), before["bundle_leaves"]),
                    "Final L3 ICC trace-window bundle inventory changed")
            for name, wanted in before["bundle_leaves"].items():
                retain(out / directory / name, wanted)
        for name in receipt_names:
            retain(out / name, raw_identity(READ_SNAPSHOTS[str((out / name).absolute())]))
        require(same_json(verify_mdss_inputs(
            module, out, before, build, launch, run, retain,
            **{name: value for name, value in options.items() if name != "native_mdss"}), inputs),
            "Final L3 ICC trace-window native input capture changed")
        require(same_json(verify_usb_model_inputs(
            module, out, build, launch, run, retain,
            native_qce_bwmon=True, native_mdss=True, native_venus=True), usb_input),
            "Final L3 ICC trace-window USB input changed")
        require(same_json(verify_native_qfprom_word_reference(
            module, args, before, build, launch, run, retain, native_mdss=True,
            native_qfprom_word_reference=native_qfprom_word_reference), word) and
            same_json(verify_native_videocc(
                module, args, before, build, launch, run, retain,
                native_mdss=True, native_videocc=True), videocc),
            "Final L3 ICC trace-window selected model inputs changed")
        require(same_json(verify_l3_icc_diagnostic_inputs(
            module, out, before, build, launch, run, **options, _trace_kernel_configuration=True), input_check),
            "Final L3 ICC trace-window payload, kernel config or five-role capture changed")
        require(same_json(source_snapshot(args), before["sources"]),
                "Final L3 ICC trace-window fixed sources changed")
        orchestration = Path(__file__).resolve().parents[2]
        require(identity(Path(__file__)) == report["orchestrator"] and
                git(orchestration, "rev-parse", "HEAD") == report["workflow_commit"] and
                not git(orchestration, "status", "--porcelain", "--untracked-files=no"),
                "L3 ICC trace-window orchestration source changed")
        for path, wanted in checked.items():
            require(same_json(identity(Path(path)), wanted), "A final L3 ICC trace-window original changed")
        verify_l3_icc_trace_window_retention(module, out, build, completed)
        verify_json_snapshots()
        completed.update(stage="completed" if observed["observation_complete"] else "observed-incomplete",
                         source_and_artifacts_unchanged=True, launch_binding_verified=True,
                         current_named_files_independently_reread=True,
                         retained_receipts={name: raw_identity(READ_SNAPSHOTS[str((out / name).absolute())])
                                            for name in receipt_names})
        _l3_icc_trace_window_report_bytes(completed)
        child = _with_provider_census_diagnostic(completed, census_diagnostic)
        try:
            child = _with_venus_source_messages_diagnostic(
                child, _venus_source_messages_diagnostic(raw, serial_id))
        except Exception:
            pass  # Optional messages cannot replace the retained child or census.
    except Exception as error:
        child.update(verification_completed=False,
                     error={"type": type(error).__name__, "message": str(error)[:240]})
    if serial_diagnostic is not None and "error" in child:
        try:
            candidate = {**child, "consumer_serial_diagnostic": serial_diagnostic}
            # Reserve the longest existing UTC representation; this value is never published.
            _l3_icc_trace_window_report_bytes({
                **candidate, "completed_utc": "9999-12-31T23:59:59.999999+00:00"})
            child = candidate
        except Exception:
            pass  # Optional diagnosis cannot replace the already recorded failure.
    try:
        _l3_icc_trace_window_report_bytes(child)
    except Exception as error:
        child = _l3_icc_trace_window_unavailable("report-budget", error)
    return child


def original_strict_l3_failure(run):
    """Recognize only the retained bounded failure emitted by the pinned consumer."""
    prefix = ("selected CPU transition lacks the derived L3 request; "
              "unresolved ICC sync floor is not a pass; diagnostic=")
    message = run.get("error")
    if (run.get("guest_checks_completed") is not False or type(message) is not str or
            not message.startswith(prefix)):
        return None
    require(message.isascii() and len(message.encode("ascii")) <= 4096,
            "Original strict L3 failure exceeds its fixed message boundary")
    diagnostic = json.loads(message[len(prefix):])
    require(type(diagnostic) is dict and
            prefix + json.dumps(diagnostic, sort_keys=True, separators=(",", ":"), allow_nan=False) == message,
            "Original strict L3 failure is not the canonical structured message")
    json_fields(diagnostic, {
        "schema": "tb371fc-cpufreq-l3-failed-window-v1", "diagnostic_message_max_bytes": 4096,
        "generic_writes_precede_callback_return": True, "sync_floor_cause_proven": False,
        "effective_l3_clock_verified": False, "qualified": False},
        "Original strict L3 failure scope")
    return {"schema": "tb371fc-original-strict-l3-failure-v1", "message": message,
            "message_identity": raw_identity(message.encode("ascii")), "diagnostic": diagnostic,
            "same_observation_failure_reproduced": False, "final_retention_verified": False,
            "independent_raw_domain_parsers_repeated": False,
            "passed": False, "qualified": False, "guest_checks_completed": False}


def finish(args, report):
    native_mdss = getattr(args, "native_mdss", False)
    native_venus = getattr(args, "native_venus", False)
    l3_icc_trace_window = getattr(args, "l3_icc_trace_window", False)
    l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus)
    native_venus_firmware_inputs = getattr(args, "native_venus_firmware_inputs", False)
    native_venus_firmware_directory = getattr(args, "native_venus_firmware_directory", None)
    firmware_selection = native_venus_firmware_selection(
        args.output, native_venus_firmware_inputs, native_venus_firmware_directory,
        native_venus=native_venus)
    native_venus_options(native_venus, native_mdss=native_mdss)
    require(type(native_mdss) is bool, "MDSS finish selector must be boolean")
    native_videocc = getattr(args, "native_videocc", False)
    native_videocc_options(native_videocc, native_mdss=native_mdss)
    diagnostic = getattr(args, "l3_icc_diagnostic_inputs", False)
    memory_inputs = getattr(args, "l3_icc_memory_snapshot_inputs", False)
    cohort = selected_bundle_cohort(native_venus=native_venus,
                                    l3_icc_memory_snapshot_inputs=memory_inputs)
    memory_extract = getattr(args, "l3_icc_memory_snapshot_extract", False)
    l3_icc_input_options(diagnostic, memory_inputs, native_mdss=native_mdss)
    l3_icc_memory_extract_options(memory_extract, memory_inputs=memory_inputs, native_mdss=native_mdss)
    require(not native_venus or (native_videocc is True and memory_inputs is True and
                                memory_extract is True and diagnostic is False),
            "Native Venus requires VIDEOCC and memory extraction without printk inputs")
    native_word = getattr(args, "native_qfprom_word_reference", None)
    native_qfprom_word_options(native_word, native_mdss=native_mdss)
    expected_profile = VENUS_MODULE_PROFILE if native_venus else MDSS_MODULE_PROFILE if native_mdss else NATIVE_MODULE_PROFILE
    expected_count = VENUS_MODULE_COUNT if native_venus else 28 if native_mdss else 23
    expected_configuration = None if native_venus else MDSS_NATIVE_CONFIGURATION if native_mdss else NATIVE_CONFIGURATION
    out = args.output
    require(type(args.prepare_sha256) is str and re.fullmatch(r"[0-9a-f]{64}", args.prepare_sha256),
            "finish requires the original prepare receipt digest")
    before = read_json(out / "prepare.json", args.prepare_sha256)
    if firmware_selection is None:
        require(NATIVE_VENUS_FIRMWARE_SELECTION not in before,
                "Native Venus firmware prepare selection requires its finish selector")
    else:
        require(same_json(before.get(NATIVE_VENUS_FIRMWARE_SELECTION), firmware_selection),
                "Native Venus firmware finish selection differs from preparation")
        report[NATIVE_VENUS_FIRMWARE_SELECTION] = firmware_selection
    if native_mdss:
        if not native_venus:
            require(same_json(before.get("native_mdss_configuration"), MDSS_CONFIGURATION),
                    "MDSS finish requires the same explicit prepared mode")
        require(same_json(before.get("mdss_component_verification"), {
            "checks": 3, "processes": 2, "stages_per_process": 7, "verdict": True,
            "component_execution_repeated": False, "native_kernel_probe_observed": False,
            "authored_handoff_only": True, "physical_hardware_tested": False, "qemu": ELF_ID}),
            "Prior MDSS source-bound component verification differs")
        report["mdss_component_verification"] = before["mdss_component_verification"]
    else:
        require(not any(key in before for key in (
            "native_mdss_configuration", "native_mdss_plan", "native_mdss_kernel",
            "mdss_component_verification")), "MDSS preparation requires the matching finish selector")
    report["prepare_receipt_sha256"] = args.prepare_sha256
    json_fields(before, {"schema": report["schema"], "phase": "prepare", "passed": True,
                         "component_execution_repeated": False, "guest_executed": False},
                "Successful artifact preparation")
    for name, _, count, _ in COMPONENTS:
        judged = before.get("component_verification", {}).get(name)
        json_fields(judged, {"check_count": count, "verdict": True}, "Prior selected component")
    json_fields(before.get("usb_component_verification"), {
        "check_count": 48, "verdict": True, "component_execution_repeated": False,
        "native_kernel_probe_observed": False, "physical_usb_attested": False},
        "Prior USB component qualification")
    report["usb_component_verification"] = before["usb_component_verification"]
    require(same_json(before.get("native_component_verification"), {
        "qce": {"policy": "QN01", "checks": 40, "children": 54, "migrations": 14,
                "exit0": 36, "exit1": 18, "verdict": True},
        "bwmon": {"profile_marker": 2, "checks": 11, "verdict": True, "traffic_accounted": False},
        "component_execution_repeated": False, "native_kernel_probe_observed": False,
        "physical_hardware_tested": False, "qemu": ELF_ID}),
        "Prior QN01/BWMON source-bound component verification differs")
    report["native_component_verification"] = before["native_component_verification"]
    for field in ("orchestrator", "workflow_commit", "workflow_run_id", "workflow_run_attempt",
                  "workflow_event", "workflow_ref", "workflow_repository"):
        require(same_json(before.get(field), report[field]), "Orchestration identity changed: " + field)
    report["sources"] = source_snapshot(args)
    require(same_json(report["sources"], before["sources"]), "Pinned source changed during the workflow")
    retained = {}

    def retain(path, expected):
        name = str(Path(path).absolute())
        wanted = identity_pair(expected)
        require(identity(path) == wanted, "A retained input or observation differs")
        retained[name] = wanted

    retain(before["archive"]["path"], ZIP_ID)
    retain(before["bundle_archive"]["path"], cohort["zip"])
    retain(out / "qemu-system-aarch64", ELF_ID)
    retain(out / "qemu-artifact-contract.json", before["contract"])
    for item in before["selected_members"]:
        retain(out / item["output"], item)
    require(same_json(bundle_snapshot(out / "icc-bundle", native_qce_bwmon=True, native_mdss=native_mdss, **native_venus_options(native_venus, native_mdss=native_mdss)), before["bundle_leaves"]) and
            same_json(bundle_snapshot(out / "inputs/icc-bundle", native_qce_bwmon=True, native_mdss=native_mdss, **native_venus_options(native_venus, native_mdss=native_mdss)), before["bundle_leaves"]),
            "Original or build-retained public ICC leaves changed")
    for directory in ("icc-bundle", "inputs/icc-bundle"):
        for name, expected in before["bundle_leaves"].items():
            retain(out / directory / name, expected)

    build, launch, run = (read_json(out / name) for name in
                          ("inputs/build.json", "guest/launch.json", "guest/run.json"))
    if type(run) is dict and "error" in run:
        try:
            report["consumer_run_diagnostic"] = _consumer_run_diagnostic(
                run, READ_SNAPSHOTS[str((out / "guest/run.json").absolute())])
        except Exception:
            report["consumer_run_diagnostic"] = {
                "available": False, "reason": "projection-unavailable", "qualified": False}
    json_fields(build, {"profile": PROFILE, "build_completed": True, "guest_started": False,
                       "kernel_rebuilt": False, "modules_rebuilt": False,
                       "tsens_reference_configuration": CONFIGURATION,
                       "icc_kernel_bundle": before["icc_kernel_bundle"]}, "New consumer input build")
    bundle = before["icc_kernel_bundle"]
    json_fields(bundle, {"producer_commit": cohort["producer_commit"], "producer_tree": cohort["producer_tree"],
                        "source_commit": cohort["source_commit"], "kernel_release": BUNDLE_RELEASE,
                        "new_signed_module_count": expected_count, "old_modules_reused": 0,
                        "module_profile": expected_profile,
                        "producer_signature_verification": True,
                        "consumer_cryptographic_reverification": False,
                        "physical_or_guest_qualification": False}, "ICC public bundle qualification")
    require(same_json(bundle["manifest"], before["bundle_leaves"]["bundle.json"]),
            "External ICC manifest digest was not retained")
    artifacts = build.get("artifacts")
    require(type(artifacts) is dict and set(artifacts) ==
            {"Image", "init", "initramfs.cpio.gz", "consumer.dtb", "round17-baseline.dtb"},
            "New consumer build artifact inventory differs")
    for name, expected in artifacts.items():
        retain(out / "inputs" / name, expected)
    require(identity_pair(artifacts["Image"]) == identity_pair(bundle["public_files"]["Image"]),
            "Ninth consumer did not use the new ICC Image")
    json_fields(build.get("inputs"), {"old_modules_reused": 0, "new_signed_modules": expected_count,
                                     "new_kernel": bundle["public_files"]["Image"]},
                "Ninth consumer signed module/new-kernel input")
    require(same_json(build["inputs"]["init_source"],
                      before["sources"]["linux"]["files"][LINUX_PREFIX + "mm8013_ktz_consumer_init.c"]),
            "New PID1 source differs from the reviewed source")
    require(type(build.get("cpufreq_dt_sources")) is dict and build["cpufreq_dt_sources"],
            "New CPUFreq fixed DT include identities are missing")

    report["ufs_reference"] = finish_ufs_reference(
        args, report, before, build, launch, run, retained, usb_model_inputs=True, native_qce_bwmon=True, native_mdss=native_mdss,
        native_qfprom_word_reference=native_word,
        l3_icc_diagnostic_inputs=diagnostic,
                                    l3_icc_memory_snapshot_inputs=memory_inputs,
                                    l3_icc_memory_snapshot_extract=memory_extract, native_videocc=native_videocc, **native_venus_options(native_venus, native_mdss=native_mdss),
        native_venus_firmware_inputs=native_venus_firmware_inputs,
        native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus))
    report["usb_reference"] = finish_usb_reference(
        args, report, before, build, launch, run, retained, usb_model_inputs=True, native_qce_bwmon=True, native_mdss=native_mdss,
        native_qfprom_word_reference=native_word,
        l3_icc_diagnostic_inputs=diagnostic,
                                    l3_icc_memory_snapshot_inputs=memory_inputs,
                                    l3_icc_memory_snapshot_extract=memory_extract, native_videocc=native_videocc, **native_venus_options(native_venus, native_mdss=native_mdss),
        native_venus_firmware_inputs=native_venus_firmware_inputs,
        native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus))
    report.update(finish_native_references(args, report, before, build, launch, run, retained,
                                           native_mdss=native_mdss, native_qfprom_word_reference=native_word,
                                           l3_icc_diagnostic_inputs=diagnostic,
                                    l3_icc_memory_snapshot_inputs=memory_inputs,
                                    l3_icc_memory_snapshot_extract=memory_extract, native_videocc=native_videocc, **native_venus_options(native_venus, native_mdss=native_mdss),
        native_venus_firmware_inputs=native_venus_firmware_inputs,
        native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus)))
    if native_mdss:
        report["mdss_native"] = finish_mdss_reference(
            args, report, before, build, launch, run, retained, native_mdss=True,
            native_qfprom_word_reference=native_word,
            l3_icc_diagnostic_inputs=diagnostic,
                                    l3_icc_memory_snapshot_inputs=memory_inputs,
                                    l3_icc_memory_snapshot_extract=memory_extract, native_videocc=native_videocc, **native_venus_options(native_venus, native_mdss=native_mdss),
            native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus))
    if memory_extract:
        report["l3_icc_memory_snapshot_extract"] = finish_l3_icc_memory_extract(
            args, report, before, build, launch, run, retained, native_mdss=native_mdss,
            native_qfprom_word_reference=native_word, l3_icc_memory_snapshot_inputs=memory_inputs,
            l3_icc_memory_snapshot_extract=memory_extract, native_videocc=native_videocc, **native_venus_options(native_venus, native_mdss=native_mdss),
            native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus))
    if native_venus:
        report["native_venus_observation"] = finish_native_venus(
            args, report, before, build, launch, run, retained, native_mdss=native_mdss,
            native_qfprom_word_reference=native_word, l3_icc_memory_snapshot_inputs=memory_inputs,
            l3_icc_memory_snapshot_extract=memory_extract, native_videocc=native_videocc, native_venus=True,
            native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus))
    if l3_icc_trace_window:
        report["l3_icc_trace_window"] = finish_l3_icc_trace_window(
            args, report, before, build, launch, run, retained, native_mdss=native_mdss,
            native_qfprom_word_reference=native_word, l3_icc_memory_snapshot_inputs=memory_inputs,
            l3_icc_memory_snapshot_extract=memory_extract, native_videocc=native_videocc,
            native_venus=native_venus, native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            l3_icc_trace_window=True)
    for relative in USB_MODEL_INPUT_PATHS:
        retain(out / relative, USB_MODEL_INPUT_ID)
    if native_venus:
        # The prepare phase has no actual probe or generated base headers.
        # Each child above rebuilds them from the retained full N manifest.
        for name, wanted in build["native_venus_compile_headers"]["header_identities"].items():
            retain(out / "inputs" / name, wanted)
    else:
        require(same_json(build.get("usb_module_header"), before["usb_module_header"]),
                "Build USB header differs from its authenticated bundle plan")
        retain(out / "inputs/usb-module-plan.h", before["usb_module_header"])

    if native_mdss:
        retain(out / "inputs/native-mdss-plan.h", build["native_mdss_header"])
    false_before = {"guest_checks_completed", "guest_kernel_boot_observed", "guest_pid1_observed"}
    require(type(launch) is dict and type(run) is dict and
            "qemu_launch_attempted" not in launch and false_before <= set(launch),
            "Launch record is not the original pre-launch record")
    original_failure = original_strict_l3_failure(run)
    if original_failure is not None:
        report["original_consumer_failure"] = original_failure
    for field in false_before:
        expected_after = not (original_failure is not None and field == "guest_checks_completed")
        require(launch[field] is False and run.get(field) is expected_after, "Pre/post-launch flags differ")
    for field, value in launch.items():
        if field not in false_before:
            require(field in run and same_json(run[field], value), "Shared launch field changed: " + field)
    if original_failure is None:
        json_fields(run, {"qemu_launch_attempted": True, "qemu_binary_unchanged": True,
                         "observation_artifacts_verified_unchanged": True, "qemu_exit_code": 0,
                         "profile": PROFILE, "qemu": ELF_ID, "qemu_source_commit": QEMU_COMMIT,
                         "qemu_source_tree": QEMU_TREE, "host_hardware_forwarding": False,
                         "physical_hardware_tested": False, "checks": 184, "observations": 159,
                         "metadata_request_checks": 25, "pdc_checks": 5, "llcc_checks": 5,
                         "pdc_ram_shim_retained": False, "mm8013_samples_injected": False,
                         "mm8013_power_supply_bound": False,
                         "tsens_reference_configuration": CONFIGURATION,
                         "icc_kernel_bundle": bundle, "artifacts": artifacts,
                         "dt_contract": build["dt_contract"]}, "Successful same-run consumer")
    else:
        json_fields(run, {"qemu_launch_attempted": True, "qemu_binary_unchanged": True,
                          "qemu_exit_code": 0, "profile": PROFILE, "qemu": ELF_ID,
                          "qemu_source_commit": QEMU_COMMIT, "qemu_source_tree": QEMU_TREE,
                          "host_hardware_forwarding": False, "tsens_reference_configuration": CONFIGURATION,
                          "icc_kernel_bundle": bundle, "artifacts": artifacts,
                          "dt_contract": build["dt_contract"]}, "Failed same-run consumer identity")
        require(not any(field in run for field in (
            "observation_artifacts_verified_unchanged", "checks", "observations",
            "metadata_request_checks", "pdc_mmio", "llcc_mmio", "adc5_multi_events",
            "adc5_multi_event_trace", "adc5_28_inventory", "adc5_28_probe_trace",
            "tsens_reference", "tsens_reference_trace", "cpufreq_reference", "cpufreq_reference_trace")),
            "Failed consumer contains uncommitted successful domain results")
    contract = read_json(out / "qemu-artifact-contract.json")
    require(same_json(run.get("qemu_artifact_contract"),
                      {**before["contract"], "contract": contract}), "Executed artifact contract differs")
    require(same_json(run.get("model_only_guard"),
                      before["sources"]["qemu"]["files"]["tb371fc/scripts/model_only.py"]) and
            same_json(run.get("qemu_board_source"),
                      before["sources"]["qemu"]["files"]["hw/arm/lenovo-tb371fc.c"]),
            "Executed board/guard source identity differs")
    for key, relative in (("tsens_model_source", "hw/misc/qcom-tsens24xx.c"),):
        require(same_json(run.get(key), before["sources"]["qemu"]["files"][relative]),
                "Executed TSENS model source identity differs")
    require(same_json(run.get("cpufreq_model_sources"), {
        relative: before["sources"]["qemu"]["files"][relative]
        for relative in ("hw/misc/qcom-cpufreq-hw.c", "hw/misc/qcom-devfreq-fw.c")}),
        "Executed CPUFreq/DF01 source identity differs")

    retain(out / "guest/executable/qemu", ELF_ID)
    names = {"Image", "initramfs.cpio.gz", "consumer.dtb", "round17-baseline.dtb"}
    require(type(run.get("launch_artifacts")) is dict and set(run["launch_artifacts"]) == names,
            "Retained launch inventory differs")
    for name in names:
        require(same_json(run["launch_artifacts"][name], artifacts[name]), "Launch input binding differs")
        retain(out / "guest/launch-artifacts" / name, artifacts[name])
    # Reconstruct only the original helper's pure command builder. Neither this
    # call nor the unchanged guard starts QEMU or compiles anything.
    module = import_pinned_module("cpufreq_finish_command",
                                 args.linux_repo / LINUX_PREFIX / "mm8013_ktz_consumer.py")
    guard = import_pinned_module("cpufreq_finish_guard", args.qemu_source / "tb371fc/scripts/model_only.py")
    word_input = verify_native_qfprom_word_reference(
        module, args, before, build, launch, run, retain, native_mdss=native_mdss,
        native_qfprom_word_reference=native_word)
    if word_input is not None:
        report["native_qfprom_word_reference_inputs"] = word_input
    videocc_input = verify_native_videocc(
        module, args, before, build, launch, run, retain, native_mdss=native_mdss,
        native_videocc=native_videocc)
    if videocc_input is not None:
        report["native_videocc_inputs"] = videocc_input
    diagnostic_input = verify_l3_icc_diagnostic_inputs(
        module, out, before, build, launch, run, native_mdss=native_mdss,
        l3_icc_diagnostic_inputs=diagnostic,
                                    l3_icc_memory_snapshot_inputs=memory_inputs,
                                    l3_icc_memory_snapshot_extract=memory_extract, native_qfprom_word_reference=native_word, native_videocc=native_videocc, **native_venus_options(native_venus, native_mdss=native_mdss),
        native_venus_firmware_inputs=native_venus_firmware_inputs,
        native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus))
    if diagnostic_input is not None:
        report["l3_icc_memory_input_verification" if memory_inputs else
               "l3_icc_diagnostic_input_verification"] = diagnostic_input
    verify_ufs_launch_binding(module, guard, out, run, usb_reference=True,
                              usb_model_inputs=True, native_qce_bwmon=True, native_mdss=native_mdss,
        native_qfprom_word_reference=native_word, native_videocc=native_videocc)

    if native_venus:
        configurations = reviewed_native_venus_base_configurations(module, build["native_venus_compile_headers"])
        expected_configuration = configurations["qbw"]
        report["native_venus_configuration"] = before["native_venus_configuration"]

    raw_serial = regular_read(out / "guest/serial.log", 64 * 1024 * 1024)
    raw_trace = regular_read(out / "guest/pdc-mmio.log", 64 * 1024 * 1024)
    serial_id, trace_id = observation(raw_serial), observation(raw_trace)
    if original_failure is None:
        require(same_json(run.get("serial"), serial_id) and
                same_json(run.get("pdc_trace_artifact"), trace_id) and
                same_json(run.get("observation_snapshot_identities"), {"serial": serial_id, "trace": trace_id}),
                "The original consumer did not retain these same whole observations")
    else:
        failure_aliases = {"serial": {"qualified": False, **serial_id},
                           "trace": {"qualified": False, **trace_id}}
        require(same_json(run.get("failure_observation_artifacts"), failure_aliases) and
                same_json(run.get("serial"), failure_aliases["serial"]) and
                same_json(run.get("pdc_trace_artifact"), failure_aliases["trace"]) and
                same_json(run.get("observation_snapshot_identities"), {"serial": serial_id, "trace": trace_id}),
                "Failed consumer aliases do not bind its original whole observations")
        original_failure["observations"] = {"serial": serial_id, "trace": trace_id}
    retain(out / "guest/serial.log", serial_id)
    retain(out / "guest/pdc-mmio.log", trace_id)
    if original_failure is None:
        for field in ("pdc_mmio", "llcc_mmio", "adc5_multi_event_trace", "adc5_28_probe_trace",
                      "tsens_reference_trace", "cpufreq_reference_trace"):
            value = run.get(field)
            require(type(value) is dict and same_json(value.get("trace"), trace_id),
                    "A domain selected a different whole-run trace: " + field)
        json_fields(run.get("tsens_reference"), {
            "configuration": CONFIGURATION, "zone_count": 25, "explicit_sysfs_read_operations": 25,
            "checks": 5, "records": 58, "physical_version": None,
            "one_to_one_getter_trace_attribution": False, "sample_freshness_qualified": False,
            "physical_temperature_accuracy_qualified": False, "irq_delivery_qualified": False},
            "Inherited TSENS result")
        json_fields(run.get("tsens_reference_trace"), {
            "configuration": CONFIGURATION, "channel_coverage": 25, "invalid_status_reads": 0,
            "all_observed_status_valid": True, "initialization_observed": True,
            "one_to_one_getter_trace_attribution": False, "sample_freshness_qualified": False,
            "physical_temperature_accuracy_qualified": False, "irq_delivery_qualified": False},
            "Inherited TSENS whole trace")
        json_fields(run.get("adc5_28_inventory"), {
            "metadata_records": 32, "channel_records": 28, "endpoint_records": 3,
            "added_input_getters_requested": 0, "selected_reference_getters": 6}, "Inherited ADC28 inventory")
        json_fields(run.get("adc5_multi_events"), {
            "checks": 30, "metadata_records": 30, "quiet_snapshot_count_each": 10,
            "quiet_minimum_interval_ns": 100000000, "physical_samples_obtained": False,
            "permanent_quiescence_proven": False}, "Inherited ADC5 result")
        exact_rows(run["adc5_multi_events"].get("conversions"), 6, "Inherited ADC5 conversions")
        json_fields(run.get("adc5_multi_event_trace"), {
            "selected_gic513_lifecycles": 6, "selected_eoimode": 1, "selected_status1_poll_transactions": 0,
            "polling_contract_scope": "six selected reference conversions", "polling_fallback_accepted": False,
            "physical_adc_accuracy_or_latency_verified": False}, "Inherited selected ADC5 trace")
        verify_cpu_result(run["cpufreq_reference"], run["cpufreq_reference_trace"], serial_id, trace_id)
        # The original helper already qualified all raw domains. This handoff does
        # not rerun those parsers or claim independent per-getter trace attribution.
        serial = raw_serial.decode("utf-8", errors="strict")
        require("Linux version " + BUNDLE_RELEASE + " " in serial, "New kernel release is absent")
        selected_serial = [line for line in serial.splitlines() if "TB371FC_CPUFREQ_REFERENCE_V1 " in line]
        require(len(selected_serial) == 55 and all(len(line.encode("utf-8")) <= 1024 for line in selected_serial),
                "CPUFreq retained record count differs")
        qualified_result = dict(
            guest_executed=True, component_execution_repeated=False, profile=PROFILE,
            configuration=CONFIGURATION, qemu=ELF_ID, icc_kernel_bundle=bundle,
            prior_components=before["prior_components"], component_verification=before["component_verification"],
            inherited_checks=run["checks"], inherited_observations=run["observations"],
            inherited_metadata_checks=run["metadata_request_checks"],
            tsens=run["tsens_reference"], tsens_trace=run["tsens_reference_trace"],
            cpufreq=run["cpufreq_reference"], cpufreq_trace=run["cpufreq_reference_trace"],
            cpufreq_serial_records=selected_serial,
            pdc=run["pdc_mmio"], llcc=run["llcc_mmio"],
            adc5_inventory=run["adc5_28_inventory"], adc5_probe=run["adc5_28_probe_trace"],
            adc5_events=run["adc5_multi_events"], adc5_trace=run["adc5_multi_event_trace"],
            new_build_artifacts=artifacts, kernel_rebuilt=False, modules_rebuilt=False,
            native_qce_bwmon_configuration=expected_configuration,
            qce_native_hash=report["qce_native_hash"], bwmon_native=report["bwmon_native"],
            kernel_and_modules_built_by_separate_qualified_producer=True,
            independent_raw_domain_parsers_repeated=False, identical_to_prior_private_build_claimed=False,
        )
    else:
        # Re-run the complete pinned validator against the original immutable
        # snapshots. A prior 184/domain rejection or a successful return cannot
        # substantiate this specific retained strict L3 failure.
        limit = integer(run.get("pdc_trace_file_limit_bytes"), 1, 64 * 1024 * 1024,
                        "Failed consumer original trace limit")
        json_fields(original_failure["diagnostic"], {"trace": trace_id, "trace_file_limit_bytes": limit},
                    "Original strict failure trace")
        try:
            module.validate_profile_run(
                raw_serial.decode("utf-8", errors="strict"), PROFILE, out / "guest/pdc-mmio.log", limit,
                trace_snapshot=raw_trace, tsens_configuration=run["tsens_reference_configuration"],
                tsens_dt_contract=run["dt_contract"].get("tsens_reference"),
                cpufreq_dt_contract=run["dt_contract"].get("cpufreq_reference"))
        except ValueError as error:
            require(str(error) == original_failure["message"],
                    "Retained complete validator failure differs from the original strict L3 failure")
        else:
            raise ValueError("Retained complete validator did not reproduce the original strict L3 failure")
        original_failure["independent_raw_domain_parsers_repeated"] = True
        original_failure["same_observation_failure_reproduced"] = True
        qualified_result = {}
    try:
        if native_mdss:
            qualified_result.update(native_mdss_configuration=configurations["mdss"] if native_venus else MDSS_CONFIGURATION,
                                    mdss_native=report["mdss_native"],
                                    mdss_component_verification=before["mdss_component_verification"])
        qualified_result["retained_receipts"] = {
            name: raw_identity(READ_SNAPSHOTS[str((out / name).absolute())])
            if str((out / name).absolute()) in READ_SNAPSHOTS else identity(out / name)
            for name in ("prepare.json", "inputs/build.json", "guest/launch.json", "guest/run.json",
                         "guest/serial.log", "guest/pdc-mmio.log", "qemu-artifact-contract.json",
                         *USB_MODEL_INPUT_PATHS)
        }
        for name, expected in retained.items():
            require(identity(Path(name)) == expected, "A final retained original changed")
        require(same_json(bundle_snapshot(out / "icc-bundle", native_qce_bwmon=True, native_mdss=native_mdss, **native_venus_options(native_venus, native_mdss=native_mdss)), before["bundle_leaves"]) and
                same_json(bundle_snapshot(out / "inputs/icc-bundle", native_qce_bwmon=True, native_mdss=native_mdss, **native_venus_options(native_venus, native_mdss=native_mdss)), before["bundle_leaves"]),
                "Final ICC inventory changed")
        require(same_json(source_snapshot(args), before["sources"]), "Final source identity changed")
        require(same_json(verify_native_qfprom_word_reference(
            module, args, before, build, launch, run, retain, native_mdss=native_mdss,
            native_qfprom_word_reference=native_word), word_input),
            "QFPROM source paths or selection changed during whole-profile finish")
        require(same_json(verify_native_videocc(
            module, args, before, build, launch, run, retain, native_mdss=native_mdss,
            native_videocc=native_videocc), videocc_input),
            "VIDEOCC source paths or selection changed during whole-profile finish")
        final_diagnostic_input = verify_l3_icc_diagnostic_inputs(
            module, out, before, build, launch, run, native_mdss=native_mdss,
            l3_icc_diagnostic_inputs=diagnostic,
                                        l3_icc_memory_snapshot_inputs=memory_inputs,
                                        l3_icc_memory_snapshot_extract=memory_extract, native_qfprom_word_reference=native_word, native_videocc=native_videocc, **native_venus_options(native_venus, native_mdss=native_mdss),
            native_venus_firmware_inputs=native_venus_firmware_inputs,
            native_venus_firmware_directory=native_venus_firmware_directory,
            **l3_icc_trace_window_options(l3_icc_trace_window, native_venus=native_venus),
            **({"_trace_kernel_configuration": True} if l3_icc_trace_window else {}))
        if l3_icc_trace_window:
            final_kernel_configuration = final_diagnostic_input.pop(L3_TRACE_KERNEL_CONFIG_FIELD)
            require(same_json(final_kernel_configuration, before.get(L3_TRACE_KERNEL_CONFIG_FIELD)) and
                    same_json(final_kernel_configuration, report["l3_icc_trace_window"].get(L3_TRACE_KERNEL_CONFIG_FIELD)),
                    "Final L3 ICC trace-window kernel config projection differs")
        require(same_json(final_diagnostic_input, diagnostic_input),
                "L3 diagnostic inputs changed during whole-profile finish")
        verify_json_snapshots()
        require(report["ufs_reference"].get("passed") is True, "Independent UFS qualification did not complete")
        require(report["usb_reference"].get("passed") is True, "Independent USB qualification did not complete")
        require(report["qce_native_hash"].get("passed") is True, "Independent native QCE qualification did not complete")
        require(report["bwmon_native"].get("passed") is True, "Independent native BWMON qualification did not complete")
        if native_mdss:
            require(report["mdss_native"].get("passed") is True, "Independent native MDSS qualification did not complete")
        if memory_extract:
            memory_child = report["l3_icc_memory_snapshot_extract"]
            require(memory_child.get("verification_completed") is True and
                    memory_child.get("diagnostic_available") is True,
                    "Selected independent L3 memory transport verification did not complete")
            snapshot_path = out / "guest" / L3_MEMORY_SNAPSHOT_NAME
            snapshot_id = identity_pair(memory_child["snapshot"])
            require(same_json(raw_identity(regular_read(snapshot_path, 73823)), snapshot_id) and
                    same_json(module.native_qbw_snapshot(snapshot_path, snapshot_id), memory_child["snapshot_capture"]),
                    "Final whole-profile L3 memory snapshot inode/content changed")
            qualified_result["l3_icc_memory_snapshot_extract"] = memory_child
        if native_venus:
            venus_child = report["native_venus_observation"]
            require(venus_child.get("verification_completed") is True and
                    type(venus_child.get("observation")) is dict and
                    venus_child["observation"].get("required_module_receipts_zero") is True,
                    "Selected native Venus required module receipts or retention did not complete")
            module.verify_native_venus_observation_capture(
                out / "guest/serial.log", raw_serial, venus_child["serial_capture"])
            qualified_result["native_venus_configuration"] = before["native_venus_configuration"]
            qualified_result["native_venus_observation"] = venus_child
        if l3_icc_trace_window:
            trace_child = report["l3_icc_trace_window"]
            verify_l3_icc_trace_window_retention(module, out, build, trace_child)
            if original_failure is None:
                require(trace_child.get("verification_completed") is True and
                        trace_child.get("observation_complete") is True,
                        "Selected L3 ICC trace-window observation is unavailable or incomplete")
            qualified_result["l3_icc_trace_window"] = trace_child
        if original_failure is not None:
            orchestration = Path(__file__).resolve().parents[2]
            require(identity(Path(__file__)) == report["orchestrator"] and
                    git(orchestration, "rev-parse", "HEAD") == report["workflow_commit"] and
                    not git(orchestration, "status", "--porcelain", "--untracked-files=no"),
                    "Orchestration source changed during its phase")
    except Exception as error:
        if original_failure is not None:
            original_failure["finish_verification_error"] = {
                "type": type(error).__name__, "message": str(error)[:240]}
            raise ValueError(original_failure["message"]) from error
        raise
    if original_failure is not None:
        original_failure["final_retention_verified"] = True
        original_failure["retained_receipts"] = qualified_result["retained_receipts"]
        report.update(guest_executed=True, bundle_originals_verified_unchanged=True,
                      source_and_artifacts_unchanged=True, passed=False)
        raise ValueError(original_failure["message"])
    qualified_result.update(bundle_originals_verified_unchanged=True,
                            source_and_artifacts_unchanged=True, passed=True)
    return qualified_result



NATIVE_VENUS_PUBLIC_DIRECTORY = "cpufreq-public"
NATIVE_VENUS_PUBLIC_TOTAL_MAX = 160 * 1024 * 1024
# On mode publishes only these bounded JSON or text observations. No archive,
# executable, module, firmware directory, arbitrary glob or binary is selected.
NATIVE_VENUS_PUBLIC_FILES = (
    ("prepare.json", "json", 2 * 1024 * 1024, True),
    ("result.json", "json", 2 * 1024 * 1024, True),
    ("ufs-result.json", "json", 2 * 1024 * 1024, False),
    ("usb-result.json", "json", 2 * 1024 * 1024, False),
    ("qce-result.json", "json", 2 * 1024 * 1024, False),
    ("bwmon-result.json", "json", 2 * 1024 * 1024, False),
    ("mdss-result.json", "json", 2 * 1024 * 1024, False),
    ("l3-memory-result.json", "json", 2 * 1024 * 1024, False),
    ("venus-result.json", "json", NATIVE_VENUS_REPORT_MAX, False),
    ("inputs/build.json", "json", 2 * 1024 * 1024, True),
    ("guest/launch.json", "json", 2 * 1024 * 1024, True),
    ("guest/run.json", "json", 2 * 1024 * 1024, True),
    ("guest/serial.log", "text", 64 * 1024 * 1024, False),
    ("guest/pdc-mmio.log", "text", 64 * 1024 * 1024, False),
    ("build.log", "text", 4 * 1024 * 1024, False),
    ("run.log", "text", 4 * 1024 * 1024, False),
)


def _native_venus_public_files(l3_icc_trace_window=False):
    require(type(l3_icc_trace_window) is bool, "Public staging trace selector must be boolean")
    extra = (
        ("l3-icc-trace-window-result.json", "json", L3_TRACE_WINDOW_REPORT_MAX, True),
        ("guest/l3-icc-trace-window.wire", "text", 128 * 1024, False),
        ("guest/l3-icc-trace-window.txt", "text", 16 * 1024, False),
    ) if l3_icc_trace_window else ()
    return (*NATIVE_VENUS_PUBLIC_FILES, *extra)


def _native_venus_public_read(path, cap):
    path = Path(path).absolute()
    require(path.resolve(strict=True) == path,
            "Public staging input must not contain a symlink alias")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(fd)
        require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and
                0 <= before.st_size <= cap, "Public staging input type, links or byte budget differs")
        with os.fdopen(os.dup(fd), "rb") as stream:
            raw = stream.read(cap + 1)
        require(len(raw) == before.st_size and stable_stat(before) ==
                stable_stat(os.fstat(fd)) == stable_stat(path.stat(follow_symlinks=False)) and
                path.resolve(strict=True) == path, "Public staging input changed while read")
        return raw
    finally:
        os.close(fd)


def _native_venus_public_text(raw, kind):
    value = raw.decode("utf-8", errors="strict")
    require(not any(ord(char) < 32 and char not in "\n\r\t" for char in value),
            "Public staging rejects binary or control bytes")
    if kind == "json":
        def unique(pairs):
            result = {}
            for key, item in pairs:
                require(key not in result, "Public staging JSON contains duplicate fields")
                result[key] = item
            return result
        def nonfinite(value):
            raise ValueError("Public staging JSON contains a non-finite value")
        require(type(json.loads(value, object_pairs_hook=unique,
                                parse_constant=nonfinite)) is dict,
                "Public staging JSON must be an object")
    else:
        require(kind == "text", "Public staging type is not allowed")



def _verify_native_venus_public_staging(out, staged, *, l3_icc_trace_window=False):
    """Recheck the complete fixed copy set; manifest flags are not evidence."""
    destination = out.parent / NATIVE_VENUS_PUBLIC_DIRECTORY
    fixed = {name: (kind, cap, required) for name, kind, cap, required in
             _native_venus_public_files(l3_icc_trace_window)}
    selected = staged["files"]
    require(type(selected) is dict and set(selected) <= set(fixed) and
            {name for name, (_, _, required) in fixed.items() if required} <= set(selected),
            "Public staging final file selection differs")
    require(set(staged["missing_optional"]) == set(fixed) - set(selected),
            "Public staging final omitted-file inventory differs")
    expected = set(selected) | {"staging-manifest.json"}
    directories = {str(parent) for name in expected for parent in PurePosixPath(name).parents
                   if str(parent) != "."}
    expected |= directories
    require(destination.resolve(strict=True) == destination and destination.is_dir(),
            "Public staging final directory is not direct")
    pending, observed, directory_stats = [destination], set(), {}
    while pending:
        directory = pending.pop()
        directory_stats[directory] = stable_stat(directory.stat(follow_symlinks=False))
        with os.scandir(directory) as entries:
            for entry in entries:
                path = directory / entry.name
                name = path.relative_to(destination).as_posix()
                require(name in expected and name not in observed,
                        "Public staging final tree contains an extra entry")
                observed.add(name)
                info = entry.stat(follow_symlinks=False)
                if name in directories:
                    require(stat.S_ISDIR(info.st_mode), "Public staging final subdirectory is not direct")
                    pending.append(path)
                else:
                    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1,
                            "Public staging final leaf type or links differ")
    require(observed == expected, "Public staging final tree is missing an entry")
    total = 0
    for name, row in selected.items():
        kind, cap, _ = fixed[name]
        require(row["kind"] == kind and type(row["cap"]) is int and row["cap"] == cap and
                same_json(row["identity"], identity_pair(row["identity"])),
                "Public staging final type, limit or identity differs")
        source = _native_venus_public_read(out / name, cap)
        copied = _native_venus_public_read(destination / name, cap)
        require(same_json(raw_identity(source), row["identity"]),
                "Public staging final source identity differs: " + name)
        require(same_json(raw_identity(copied), row["identity"]),
                "Public staging final copy identity differs: " + name)
        total += len(copied)
    require(type(staged["total_bytes"]) is int and total == staged["total_bytes"] and
            total <= NATIVE_VENUS_PUBLIC_TOTAL_MAX, "Public staging final total byte budget differs")
    for name in staged["missing_optional"]:
        try:
            (out / name).stat(follow_symlinks=False)
        except FileNotFoundError:
            continue
        raise ValueError("Public staging previously absent observation appeared: " + name)
    encoded = (json.dumps(staged, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("ascii")
    require(len(encoded) <= 128 * 1024 and
            _native_venus_public_read(destination / "staging-manifest.json", 128 * 1024) == encoded,
            "Public staging final manifest bytes differ")
    require(all(stable_stat(path.stat(follow_symlinks=False)) == captured
                for path, captured in directory_stats.items()),
            "Public staging directory changed during final verification")


def _stage_native_venus_public_files(out, verified, build, *, l3_icc_trace_window=False):
    """Private copy continuation after the real input/source verifier."""
    destination = out.parent / NATIVE_VENUS_PUBLIC_DIRECTORY
    require(out.is_absolute() and out.resolve(strict=True) == out and
            destination.parent.resolve(strict=True) == destination.parent,
            "Public staging roots must be direct absolute directories")
    denied = [verified["selected_gzip"], verified["selected_newc"],
              verified["baseline"]["gzip"], verified["baseline"]["newc"]]
    receipt = build["native_venus_firmware_inputs"]
    denied.extend(row["identity"] for row in receipt["input_capture"]["files"].values())
    denied.extend(identity_pair(row) for row in receipt["contract"]["files"])
    denied = {(value["bytes"], value["sha256"]) for value in denied}
    # No output exists until every selected input has passed its type, identity
    # and total budget gates. Unknown names are never enumerated or copied.
    selected, total, missing = {}, 0, []
    for name, kind, cap, required in _native_venus_public_files(l3_icc_trace_window):
        path = out / name
        try:
            raw = _native_venus_public_read(path, cap)
        except FileNotFoundError:
            require(not required, "Public staging lacks required observation: " + name)
            missing.append(name)
            continue
        observed = raw_identity(raw)
        require((observed["bytes"], observed["sha256"]) not in denied,
                "Public staging excludes firmware/archive byte copies: " + name)
        _native_venus_public_text(raw, kind)
        total += len(raw)
        require(total <= NATIVE_VENUS_PUBLIC_TOTAL_MAX,
                "Public staging exceeds its aggregate byte budget")
        selected[name] = {"kind": kind, "cap": cap, "identity": observed}
    destination.mkdir(exist_ok=False)
    for name, row in selected.items():
        raw = _native_venus_public_read(out / name, row["cap"])
        require(same_json(raw_identity(raw), row["identity"]),
                "Public staging source changed before copying")
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            require(stream.write(raw) == len(raw), "Public staging short write")
        target.chmod(0o644)
        require(same_json(raw_identity(_native_venus_public_read(target, row["cap"])), row["identity"]),
                "Public staging copy identity differs")
    result = {
        "schema": "tb371fc-native-venus-public-staging-v1", "verification_completed": True,
        "directory": str(destination), "files": selected, "missing_optional": missing,
        "total_bytes": total, "firmware_or_archive_bytes_published": False,
        "original_inputs_deleted_or_replaced": False, "guest_executed": False,
        "firmware_loading_qualified": False, "pas9_qualified": False,
        "hfi_initialization_qualified": False, "native_probe_qualified": False,
    }
    require(len((json.dumps(result, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("ascii")) <=
            128 * 1024, "Public staging manifest exceeds its finite budget")
    write_json(destination / "staging-manifest.json", result)
    _verify_native_venus_public_staging(out, result, l3_icc_trace_window=l3_icc_trace_window)
    return result


def stage_public(args, report):
    """On-only publication preparation, after finish; no fallback upload tree."""
    out = args.output
    require(getattr(args, "native_venus_firmware_inputs", False) is True,
            "Firmware public staging requires its explicit selector")
    source = source_snapshot(args)
    before = read_json(out / "prepare.json", args.prepare_sha256)
    require(same_json(source, before.get("sources")),
            "Public staging sources differ from the original preparation")
    build, launch, run = (read_json(out / name) for name in
                          ("inputs/build.json", "guest/launch.json", "guest/run.json"))
    # Requiring the ordinary finish report prevents premature publication while
    # still allowing the original strict CPU/L3 failure to remain a failure.
    finish_record = read_json(out / "result.json")
    json_fields(finish_record, {"schema": "tb371fc-cpufreq-artifact-runtime-ci-v1",
                               "phase": "finish"}, "Completed public staging finish phase")
    module = import_pinned_module("native_venus_firmware_public_staging",
                                 args.linux_repo / LINUX_PREFIX / "mm8013_ktz_consumer.py")
    options = dict(native_venus=args.native_venus,
                   native_venus_firmware_inputs=args.native_venus_firmware_inputs,
                   native_venus_firmware_directory=args.native_venus_firmware_directory,
                   native_qfprom_word_reference=args.native_qfprom_word_reference,
                   native_videocc=args.native_videocc,
                   **l3_icc_trace_window_options(getattr(args, "l3_icc_trace_window", False),
                                                 native_venus=args.native_venus))
    expected_sha = before["icc_kernel_bundle"]["manifest"]["sha256"]
    current = verify_native_venus_firmware_inputs(
        module, out, before, build, launch, run, expected_sha, **options)
    trace_selected = getattr(args, "l3_icc_trace_window", False)
    trace_inputs = verify_l3_icc_trace_window_inputs(
        module, out, before, build, launch, run,
        l3_icc_trace_window=trace_selected, native_venus=args.native_venus)
    staged = _stage_native_venus_public_files(
        out, current, build, l3_icc_trace_window=trace_selected)
    require(same_json(verify_native_venus_firmware_inputs(
        module, out, before, build, launch, run, expected_sha, **options), current) and
        same_json(source_snapshot(args), source), "Public staging final input/source retention differs")
    require(same_json(verify_l3_icc_trace_window_inputs(
        module, out, before, build, launch, run,
        l3_icc_trace_window=trace_selected, native_venus=args.native_venus), trace_inputs),
        "Public staging final trace-window input capture differs")
    verify_json_snapshots()
    _verify_native_venus_public_staging(out, staged, l3_icc_trace_window=trace_selected)
    return {"passed": True, "guest_executed": False, "public_staging": staged,
            "firmware_loading_qualified": False, "pas9_qualified": False,
            "hfi_initialization_qualified": False, "native_probe_qualified": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("prepare", "finish", "stage-public"))
    parser.add_argument("--qemu-source", type=Path, required=True)
    parser.add_argument("--linux-repo", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--prepare-sha256", help="digest captured by the successful prepare step")
    parser.add_argument("--native-mdss", action="store_true",
                        help="explicit MSM28/native-MDSS mode; must also match Linux build/run selectors")
    parser.add_argument("--native-videocc", action="store_true",
                        help="explicit VIDEOCC inputs; requires matching Linux build/run and native MDSS")
    parser.add_argument("--native-venus", action="store_true",
                        help="explicit full Venus cohort and finite module observation; requires MDSS, VIDEOCC and memory extraction")
    parser.add_argument("--native-venus-firmware-inputs", action="store_true",
                        help="explicit fixed eleven-file firmware inputs; requires the unchanged native Venus selection")
    parser.add_argument("--native-venus-firmware-directory", type=Path,
                        help="fixed sibling native-venus-firmware-inputs directory, only with its explicit selector")
    parser.add_argument("--l3-icc-diagnostic-inputs", action="store_true",
                        help="explicit #115 diagnostic provenance, only with --native-mdss; does not relax CPU/L3")
    parser.add_argument("--l3-icc-memory-snapshot-inputs", action="store_true",
                        help="explicit #122 memory input provenance; exclusive with printk inputs")
    parser.add_argument("--l3-icc-memory-snapshot-extract", action="store_true",
                        help="explicit post-complete transport; requires memory inputs and native MDSS")
    parser.add_argument("--l3-icc-trace-window", action="store_true",
                        help="explicit same-window trace diagnostic; requires the complete native Venus cohort")
    parser.add_argument("--native-qfprom-word-reference", choices=(NATIVE_QFPROM_WORD,),
                        help="explicit synthetic whole word, only with --native-mdss; never a measured fuse word")
    for flag in ("archive", "metadata", "run-metadata", "repository-metadata",
                 "bundle-archive", "bundle-metadata", "bundle-run-metadata", "bundle-repository-metadata"):
        parser.add_argument("--" + flag, type=Path)
    args = parser.parse_args()
    if not __debug__ or sys.version_info < (3, 11):
        parser.error("Use Python3.11+ without optimization")
    args.qemu_source = args.qemu_source.resolve()
    args.linux_repo = args.linux_repo.resolve()
    args.output = args.output.resolve()
    required_prepare = ("archive", "metadata", "run_metadata", "repository_metadata",
                        "bundle_archive", "bundle_metadata", "bundle_run_metadata", "bundle_repository_metadata")
    if args.phase == "prepare" and any(getattr(args, name) is None for name in required_prepare):
        parser.error("prepare requires both original archives and all six repository/run/artifact metadata files")
    cohort = selected_bundle_cohort(native_venus=args.native_venus,
                                    l3_icc_memory_snapshot_inputs=args.l3_icc_memory_snapshot_inputs)
    report = {
        "schema": "tb371fc-cpufreq-artifact-runtime-ci-v1", "phase": args.phase, "passed": False,
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "qemu_source_commit": QEMU_COMMIT, "qemu_source_tree": QEMU_TREE,
        "linux_source_commit": LINUX_COMMIT, "linux_source_tree": LINUX_TREE,
        "source_run_id": RUN_ID, "source_artifact_id": ARTIFACT_ID,
        "bundle_source_run_id": cohort["run_id"], "bundle_source_artifact_id": cohort["artifact_id"],
        "bundle_pr_head_commit": cohort["head_commit"],
        "bundle_actual_producer_commit": cohort["producer_commit"],
        "bundle_actual_producer_tree": cohort["producer_tree"],
        "bundle_kernel_source_commit": cohort["source_commit"],
        "workflow_commit": os.environ.get("GITHUB_SHA"),
        "workflow_run_id": os.environ.get("GITHUB_RUN_ID"),
        "workflow_run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
        "workflow_event": os.environ.get("GITHUB_EVENT_NAME"),
        "workflow_ref": os.environ.get("GITHUB_REF"),
        "workflow_repository": os.environ.get("GITHUB_REPOSITORY"),
        "physical_hardware_tested": False, "physical_temperature_accuracy_qualified": False,
        "sample_freshness_qualified": False, "thermal_irq_delivery_qualified": False,
        "watchdog_events_qualified": False, "macos_boot_qualified": False,
        "complete_board_qualified": False, "host_hardware_forwarding": False,
        "physical_dvfs_verified": False, "ddr_traffic_verified": False,
        "effective_l3_clock_verified": False, "reset_suspend_or_lmh_irq_verified": False,
        "kernel_build_executed_by_this_workflow": False,
        "qemu_build_executed_by_this_workflow": False,
    }
    status = 1
    try:
        pins_ready()
        report["orchestrator"] = identity(Path(__file__))
        require(report["workflow_repository"] == "cyjin-yl/qemu-tb371fc"
                and report["workflow_event"] == "push" and report["workflow_run_attempt"] == "1"
                and report["workflow_ref"] == BRANCH_REF
                and isinstance(report["workflow_run_id"], str)
                and re.fullmatch(r"[1-9][0-9]*", report["workflow_run_id"])
                and isinstance(report["workflow_commit"], str)
                and re.fullmatch(r"[0-9a-f]{40}", report["workflow_commit"]),
                "This receipt requires the selected first normal-push run")
        orchestration = Path(__file__).resolve().parents[2]
        require(git(orchestration, "rev-parse", "HEAD") == report["workflow_commit"]
                and not git(orchestration, "status", "--porcelain", "--untracked-files=no"),
                "Orchestration checkout differs from the actual workflow commit")
        qualified = {"prepare": prepare, "finish": finish, "stage-public": stage_public}[args.phase](args, report)
        require(identity(Path(__file__)) == report["orchestrator"] and
                git(orchestration, "rev-parse", "HEAD") == report["workflow_commit"] and
                not git(orchestration, "status", "--porcelain", "--untracked-files=no"),
                "Orchestration source changed during its phase")
        if qualified is not None:
            report.update(qualified)
        status = 0
    except Exception as error:
        report["passed"] = False
        report["error"] = {"type": type(error).__name__, "message": str(error)[:240]}
    finally:
        report["completed_utc"] = datetime.now(timezone.utc).isoformat()
        if args.phase == "finish":
            for key, schema, leaf, label in (
                    ("ufs_reference", "tb371fc-ufs-reference-v1", "ufs-result.json", "UFS"),
                    ("usb_reference", "tb371fc-usb-reference-v1", "usb-result.json", "USB"),
                    ("qce_native_hash", "tb371fc-native-qce-hash-finish-v1", "qce-result.json", "native QCE"),
                    ("bwmon_native", "tb371fc-native-bwmon-finish-v1", "bwmon-result.json", "native BWMON"),
                    *([("mdss_native", "tb371fc-native-mdss-finish-v1", "mdss-result.json", "native MDSS")]
                      if args.native_mdss else []),
                    *([("l3_icc_memory_snapshot_extract", "tb371fc-l3-icc-memory-extract-finish-v1",
                        "l3-memory-result.json", "L3 memory transport")]
                      if args.l3_icc_memory_snapshot_extract else []),
                    *([("native_venus_observation", "tb371fc-native-venus-finish-v1",
                        "venus-result.json", "native Venus observation")] if args.native_venus else []),
                    *([("l3_icc_trace_window", "tb371fc-l3-icc-trace-window-finish-v1",
                        "l3-icc-trace-window-result.json", "L3 ICC trace-window observation")]
                      if args.l3_icc_trace_window else [])):
                child = report.setdefault(key, {
                    "schema": schema, "phase": "finish", "passed": False,
                    "verification_completed": False, "stage": "not-reached",
                    "workflow_commit": report["workflow_commit"], "workflow_run_id": report["workflow_run_id"],
                    "workflow_run_attempt": report["workflow_run_attempt"],
                    "qemu_source_commit": QEMU_COMMIT, "linux_source_commit": LINUX_COMMIT,
                    "bundle_source_run_id": cohort["run_id"], "bundle_source_artifact_id": cohort["artifact_id"],
                    **({"diagnostic_available": False,
                        "input_review_scope": {name: False for name in L3_MEMORY_INPUT_SCOPE_FALSE_FIELDS},
                        **{name: False for name in L3_MEMORY_RESULT_FALSE_FIELDS}}
                       if key == "l3_icc_memory_snapshot_extract" else {}),
                    **({"diagnostic_available": False, "retained_inputs_verified": False,
                        "retained_serial_verified": False, "runtime_qualified": False,
                        "probe_result_available": False, "probe_errno": None, "live_seq0_associated": False,
                        **{name: False for name in NATIVE_VENUS_FALSE_FIELDS}}
                       if key == "native_venus_observation" else {}),
                    **(_l3_icc_trace_window_unavailable("not-reached")
                       if key == "l3_icc_trace_window" else {}),
                    "error": {"type": "Unavailable", "message": f"Independent {label} finish was not reached"}})
                child["completed_utc"] = report["completed_utc"]
                if key == "l3_icc_trace_window":
                    child, within_budget = _l3_icc_trace_window_final_child(child, report["completed_utc"])
                    report[key] = child
                    if not within_budget:
                        status = 1
                        report["passed"] = False
                try:
                    args.output.mkdir(parents=True, exist_ok=True)
                    write_json(args.output / leaf, child)
                except OSError as error:
                    status = 1
                    report["passed"] = False
                    child["passed"] = False
                    child["receipt_write_error"] = {"type": type(error).__name__, "errno": error.errno}
        try:
            args.output.mkdir(parents=True, exist_ok=True)
            write_json(args.output / {"prepare": "prepare.json", "finish": "result.json",
                                      "stage-public": "public-staging.json"}[args.phase], report)
        except OSError as error:
            status = 1
            report["passed"] = False
            report["report_write_error"] = {"type": type(error).__name__, "errno": error.errno}
        print(json.dumps(report, sort_keys=True))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
