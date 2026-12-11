#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Run the public TB371FC acceptance gates sequentially and preserve receipts.

No production boot image or AOP input is used. Short, retained /tmp fixtures
avoid Linux AF_UNIX path limits even inside a long GitHub checkout directory.
"""
import argparse
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import traceback

from qce_bam_ci_contract import judge_qce_details
from spmi_debug_fuse_ci_contract import judge_spmi_debug_fuse_details
from geni_i2c_ci_contract import (
    NAME as GENI_I2C_NAME, EXPECTED_VALUES as GENI_I2C_EXPECTED_VALUES,
    EXPECTED_LENGTHS as GENI_I2C_EXPECTED_LENGTHS, judge_geni_i2c_details,
)

from npu_gdsc_pending_ci_contract import (
    NAME as NPU_PENDING_NAME, EXPECTED_VALUES as NPU_PENDING_EXPECTED_VALUES,
    EXPECTED_LENGTHS as NPU_PENDING_EXPECTED_LENGTHS, judge_npu_gdsc_pending_details,
)

from ras_zero_records_ci_contract import (
    NAME as RAS_ZERO_NAME, EXPECTED_VALUES as RAS_ZERO_EXPECTED_VALUES,
    EXPECTED_LENGTHS as RAS_ZERO_EXPECTED_LENGTHS, judge_ras_zero_records_details,
)

ROOT = Path(__file__).resolve().parents[2]


@dataclass
class Case:
    name: str
    command: list[str]
    fixture: Path
    result: str = "stdout"
    verdict: str = "passed"
    expected_count: int | None = None
    count_field: str = "checks"
    expected_values: dict = field(default_factory=dict)
    tap_count: int | None = None
    timeout: int = 180
    expected_lengths: dict = field(default_factory=dict)
    guest_errno: bool = False


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def utc():
    return datetime.now(timezone.utc).isoformat()


def plan(args, runtime):
    cases = []
    qemu = str(args.qemu.resolve())
    build = args.build_dir.resolve()
    tests, scripts = ROOT / "tb371fc/tests", ROOT / "tb371fc/scripts"
    legacy = "tb371fc,ufs-enabled=off,counter-exact=off"
    exact = "tb371fc,ufs-enabled=off"

    def add(name, script, flags=(), output=None, verdict="passed", count=None,
            result="stdout", expected=None, count_field="checks", timeout=180,
            expected_lengths=None, guest_errno=False):
        fixture = runtime / f"{len(cases):02d}"
        data = fixture / "data"
        argv = [sys.executable, str(script)]
        argv += [str(x).replace("@DATA@", str(data)) for x in flags]
        if output:
            argv += [output, str(data)]
        if result == "file":
            result = str(data / "result.json")
        cases.append(Case(name, argv, fixture, result, verdict, count,
                          count_field, expected or {}, timeout=timeout,
                          expected_lengths=expected_lengths or {},
                          guest_errno=guest_errno))
        return data

    def device(name, script, *flags, **kwargs):
        return add(name, tests / script, ("--qemu", qemu, *flags), **kwargs)

    if args.suite in ("all", "components"):
        for name, script in (
            ("ci-verdict-unit", scripts / "test_ci_device_tests.py"),
            ("smem-observer-unit", scripts / "test_observe_smem.py"),
            ("aop-observer-unit", scripts / "test_observe_aop.py"),
            ("board-profile-unit", scripts / "test_board_profile.py"),
            ("machine-validator-unit", scripts / "test_validate_machine.py"),
            ("dt-inventory-unit", scripts / "test_inventory_dtb.py"),
            ("hardware-sysfs-unit", scripts / "test_collect_hardware_sysfs.py"),
            ("guest-result-unit", tests / "test_guest_result.py"),
            ("console-boot-verdict-unit", tests / "test_boot_verdict.py"),
            ("tlmm-map-unit", tests / "test_tlmm_map.py"),
        ):
            add(name, script, result="exit")
        add("gcc-source-generation", scripts / "verify_gcc_generation.py",
            output="--out", result="file", count=2,
            expected={"source_pins_verified": True})
        add("camcc-source-generation", scripts / "verify_camcc_generation.py",
            output="--out", result="file", count=2,
            expected={"schema": "tb371fc-camcc-generation-v1",
                      "source_pins_verified": True},
            expected_lengths={"inputs": 8})
        add("dispcc-source-generation", scripts / "verify_dispcc_generation.py",
            output="--out", result="file", count=2,
            expected={"schema": "tb371fc-dispcc-generation-v1",
                      "source_pins_verified": True},
            expected_lengths={"inputs": 9})
        add("videocc-source-generation", scripts / "verify_videocc_generation.py",
            output="--out", result="file", count=2,
            expected={"schema": "tb371fc-videocc-generation-v1",
                      "source_pins_verified": True},
            expected_lengths={"inputs": 10})
        add("dsi-pll-source-generation", scripts / "verify_dsi_pll_generation.py",
            output="--out", result="file", count=2,
            expected={"schema": "tb371fc-dsi-pll-generation-v1",
                      "source_pins_verified": True},
            expected_lengths={"inputs": 13})
        add("dp-pll-source-generation", scripts / "verify_dp_pll_generation.py",
            output="--out", result="file", count=2,
            expected={"schema": "tb371fc-dp-pll-generation-v1",
                      "source_pins_verified": True},
            expected_lengths={"inputs": 17})
        add("llcc-source-generation", scripts / "verify_llcc_generation.py",
            output="--out", result="file", count=2,
            expected={"schema": "tb371fc-llcc-generation-v1",
                      "source_pins_verified": True},
            expected_lengths={"inputs": 8})
        add("spss-irq-mask-source-generation", scripts / "verify_spss_irq_mask_generation.py",
            output="--out", result="file", count=2,
            expected={"schema": "tb371fc-spss-irq-mask-generation-v1",
                      "source_pins_verified": True},
            expected_lengths={"inputs": 2})
        add("rpm-stats-offset-source-generation", scripts / "verify_rpm_stats_offset_generation.py",
            output="--out", result="file", count=2,
            expected={"schema": "tb371fc-rpm-stats-offset-generation-v1",
                      "source_pins_verified": True},
            expected_lengths={"inputs": 4})
        add("ddr-stats-offset-source-generation", scripts / "verify_ddr_stats_offset_generation.py",
            output="--out", result="file", count=2,
            expected={"schema": "tb371fc-ddr-stats-offset-generation-v1",
                      "source_pins_verified": True},
            expected_lengths={"inputs": 4})
        add("geni-hs-source-generation-unit", scripts / "test_geni_hs_sm8250_generation.py",
            result="exit")
        add("geni-hs-source-generation", scripts / "verify_geni_hs_sm8250_generation.py",
            output="--out", result="file", count=2,
            expected={'devices_ssh_qemu_or_native_used': False,
                      'generator_exit_code': 0,
                      'generator_stderr_bytes': 0,
                      'private_binary_review_publicly_reproduced': False,
                      'public_source_pins_verified': True,
                      'reference_input_pins_verified': True,
                      'schema': 'tb371fc-geni-hs-sm8250-source-generation-v1',
                      'generated_contract': {'clock_binding_count': 3,
                                             'constant_count': 12,
                                             'constants': {'GENI_HS_CFG_REVISION': 8,
                                                           'GENI_HS_DMA_RX_IRQ_MASK': 30719,
                                                           'GENI_HS_DMA_TX_IRQ_MASK': 16399,
                                                           'GENI_HS_FIFO_BYTES': 64,
                                                           'GENI_HS_MAIN_FW_REVISION': 513,
                                                           'GENI_HS_PROFILE_ID': 1195922225,
                                                           'GENI_HS_SECONDARY_FW_REVISION': 513,
                                                           'GENI_HS_SE_BASE': 10059776,
                                                           'GENI_HS_SE_WINDOW_BYTES': 16384,
                                                           'GENI_HS_WRAPPER_VERSION': 537198592,
                                                           'GENI_HS_WRAPPER_VERSION_ADDRESS': 10223620,
                                                           'GENI_HS_WRAPPER_WINDOW_BYTES': 4},
                                             'fifo_bytes': 64,
                                             'negative_check_count': 51,
                                             'output_count': 2,
                                             'reference_input_count': 2,
                                             'source_input_bytes': 810000,
                                             'source_input_count': 19,
                                             'window_count': 2},
                      'negative_counts': {'complete-input-identity': 19,
                                          'generated-output': 2,
                                          'parser-contract': 19,
                                          'reference-input-identity': 2,
                                          'reference-scope': 9}},
            expected_lengths={'checks': 2, 'inputs': 19, 'negative_checks': 51, 'reference_inputs': 2})
        add("live-machine-profile", scripts / "validate_machine.py",
            ("--qemu", qemu, "--output", "@DATA@/result.json",
             "--dtb-output", "@DATA@/generated.dtb"), result="file")
        device("geni-registers", "test_geni_uart.py",
               verdict="success", count=14)
        device("geni-migration", "test_geni_migration.py",
               verdict="success", count=6)
        device("geni-hs-sm8250-reference", "test_geni_hs_sm8250.py",
               output="--out", result="file", count=55, timeout=900,
               expected={'schema': 'tb371fc-geni-hs-sm8250-v1',
                         'suite': 'geni-hs-sm8250-reference',
                         'expected_checks': 55,
                         'expected_completed_migrations': 2,
                         'expected_rejected_migrations': 2,
                         'expected_corrupted_stream_rejections': 25,
                         'expected_structural_stream_rejections': 3,
                         'expected_unmodified_streams': 2,
                         'expected_stream_files': 30,
                         'vmstate_version': 1,
                         'vmstate_minimum_version': 1,
                         'vmstate_payload_bytes': 16608,
                         'profile_guard_bytes': 48,
                         'legacy_functional_payload_bytes': 16534,
                         'legacy_complete_payload_bytes': 16587,
                         'first_observation_qom_get_count': 49,
                         'repeated_observation_qom_get_count': 49,
                         'pure_dynamic_getters_per_engine': 17,
                         'pure_hs_identity_getters': 15,
                         'reference_identity': 1195922225,
                         'physical_base': 10059776,
                         'window_bytes': 16384,
                         'wrapper_address': 10223620,
                         'wrapper_window_bytes': 4,
                         'main_firmware_revision': 513,
                         'secondary_firmware_revision': 513,
                         'wrapper_version': 537198592,
                         'fifo_capacity_bytes': 64,
                         'fifo_width_bits': 32,
                         'fifo_depth_words': 16,
                         'cold_primary_irq_or_mask': 213909552,
                         'cold_secondary_irq_or_mask': 201326640,
                         'dma_tx_irq_valid_mask': 16399,
                         'dma_rx_irq_valid_mask': 30719,
                         'reference_enabled_by_default': False,
                         'default_off_mapped_bytes': 0,
                         'enabled_mapped_bytes': 16388,
                         'two_engine_backend_isolation_tested': True,
                         'migration_destination_ram_dirtied': True,
                         'migration_destination_device_state_dirtied': False,
                         'firmware_executed': False,
                         'physical_state_captured': False,
                         'dma_mask_modeled': True,
                         'dma_transfer_modeled': False,
                         'bluetooth_peer_modeled': False,
                         'guest_cpu_executed': False,
                         'native_kernel_probe_observed': False,
                         'android_boot_passed': False,
                         'full_migration_stream_hashes_verified': True,
                         'test_oracle_reads_device_implementation': False,
                         'process_cleanup_verified': True,
                         'qtest_intercept_replaces_gic_connection': True,
                         'gic_or_guest_interrupt_handling_verified': False,
                         'binary_unchanged': True},
               expected_lengths={'migrations': 2,
                                 'rejected_migrations': 2,
                                 'corrupted_stream_rejections': 25,
                                 'structural_stream_rejections': 3,
                                 'migration_sources': 2,
                                 'actual_stream_files': 30,
                                 'process_cleanup': 58})
        device("gcc-registers", "test_gcc_sm8250.py",
               output="--work-dir", verdict="success", count=19)
        device("gcc-migration", "test_gcc_sm8250.py", "--migration-only",
               output="--work-dir", verdict="success", count=5)
        device("gcc-cpuss-branch", "test_gcc_cpuss.py",
               output="--out", result="file", count=11,
               expected={"expected_checks": 11, "vmstate_version": 4,
                         "external_parent_inputs": 83,
                         "guest_cpu_executed": False,
                         "native_kernel_probe_observed": False},
               expected_lengths={"migrations": 2})
        device("gcc-usb-pipe-mux", "test_gcc_usb_mux.py",
               output="--out", result="file", count=15,
               expected={"expected_checks": 15, "vmstate_version": 4,
                         "external_parent_inputs": 83,
                         "expected_completed_migrations": 1,
                         "expected_rejected_migrations": 1,
                         "completed_migrations": 1,
                         "rejected_migration_attempts": 1,
                         "binary_unchanged": True,
                         "guest_cpu_executed": False,
                         "usb_phy_emulated": False,
                         "native_kernel_probe_observed": False},
               expected_lengths={"migrations": 1, "rejected_migrations": 1})
        device("geni-clock-reset", "test_geni_clock_reset.py",
               output="--work-dir", verdict="success", count=9)
        device("geni-clock-migration", "test_geni_clock_reset.py",
               "--migration-only", output="--work-dir", verdict="success", count=4)
        device("mpm2-sleep-counter", "test_mpm2_sleep_counter.py",
               output="--out", result="file", count=17,
               expected={"expected_checks": 17,
                         "expected_completed_migrations": 2,
                         "expected_corrupted_stream_rejections": 1,
                         "vmstate_version": 1,
                         "clock_frequency_hz": 32768,
                         "mmio_register_count": 1, "mmio_window_bytes": 4,
                         "guest_cpu_executed": False,
                         "native_kernel_probe_observed": False,
                         "android_boot_passed": False,
                         "binary_unchanged": True},
               expected_lengths={"migrations": 2,
                                 "corrupted_stream_rejections": 1})
        add("counter-arithmetic", tests / "test_counter_conversion.py",
            ("--build-config", str(build)), output="--out", result="file",
            expected={"cases": 1848, "errors": []})
        device("mmio-timer-exact", "test_mmio_timer.py",
               output="--out", result="file", count=10)
        device("mmio-timer-legacy", "test_mmio_timer.py",
               "--machine", legacy, "--counter-mode", "legacy",
               output="--out", result="file", count=10)
        device("cpu-counter-exact", "test_mmio_timer_cpu.py", "--icount-rate",
               output="--out", result="file",
               expected={"cpu_timer_probe_passed": True})
        device("cpu-counter-legacy", "test_mmio_timer_cpu.py", "--icount-rate",
               "--machine", legacy, "--counter-mode", "legacy",
               output="--out", result="file",
               expected={"cpu_timer_probe_passed": True})
        device("mmio-timer-migration", "test_mmio_timer_migration.py",
               output="--out", result="file", count=4)
        device("mmio-timer-legacy-migration", "test_mmio_timer_migration.py",
               "--machine", legacy, "--counter-mode", "legacy",
               output="--out", result="file", count=4)
        device("reject-exact-to-legacy", "test_mmio_timer_migration.py",
               "--target-machine", legacy, "--expect-mode-rejection",
               output="--out", result="file", count=2)
        device("reject-legacy-to-exact", "test_mmio_timer_migration.py",
               "--machine", legacy, "--counter-mode", "legacy",
               "--target-machine", exact, "--expect-mode-rejection",
               output="--out", result="file", count=2)
        migration = device("cpu-timer-migration", "test_cpu_timer_migration.py",
                           output="--out", result="file")
        device("cpu-timer-control", "test_cpu_timer_migration.py",
               "--without-migration", "--elf", str(migration / "probe.elf"),
               output="--out", result="file")
        device("cpu-irq-realtime", "test_cpu_timer_irq.py",
               output="--out", result="file")
        device("cpu-irq-exact-icount", "test_cpu_timer_irq.py", "--icount",
               output="--out", result="file")
        device("cpu-irq-legacy-icount", "test_cpu_timer_irq.py", "--icount",
               "--machine", legacy, output="--out", result="file")
        for name, binary, count in (
            ("smmuv2-c-qtest", "tb371fc-smmuv2-test", 23),
            ("tlmm-c-qtest", "tb371fc-tlmm-test", 25),
            ("pdc-c-qtest", "tb371fc-pdc-test", 18),
        ):
            fixture = runtime / f"{len(cases):02d}"
            cases.append(Case(name, [str(build / "tests/qtest" / binary), "--tap"],
                              fixture, result="tap", tap_count=count))
        device("tbu-reference-ecats", "test_tbu_sm8250.py",
               output="--out", result="file", verdict="all_passed", count=17,
               expected_lengths={"migrations": 1, "rejections": 6})
        device("rpmh-reference", "test_rpmh_sm8250.py",
               output="--work-dir", verdict="success", count=22)
        device("rpmh-reference-migration", "test_rpmh_sm8250.py",
               "--migration-only", output="--work-dir", verdict="success", count=5)
        device("rpmh-display", "test_rpmh_display.py",
               output="--work-dir", verdict="success", count=11)
        device("rpmh-display-migration", "test_rpmh_display.py",
               "--migration-only", output="--work-dir", verdict="success", count=6)
        device("rpmh-wait-mask-reference", "test_rpmh_wait_mask.py",
               output="--out", result="file", verdict="success", count=17,
               expected={'schema': 'tb371fc-rpmh-wait-mask-v1',
                         'success': True,
                         'expected_checks': 17,
                         'expected_completed_migrations': 1,
                         'expected_rejected_migrations': 2,
                         'expected_corrupted_stream_rejections': 2,
                         'vmstate_version': 3,
                         'vmstate_minimum_version': 2,
                         'subsection_version': 1,
                         'subsection_payload_bytes': 24,
                         'main_payload_bytes_with_default_clock': 19424,
                         'commands_per_tcs': 16,
                         'voter_count': 4,
                         'apps_tcs_per_drv': 8,
                         'display_tcs_count': 2,
                         'wait_command_mask': 65535,
                         'strict_and_wait_reference_main_v3_payload_identical': True,
                         'old_rpmh_tests_changed': False,
                         'old_rpmh_test_blobs_match': True,
                         'silicon_reserved_bit_semantics_proved': False,
                         'guest_cpu_executed': False,
                         'native_kernel_probe_observed': False,
                         'guest_image_patched': False,
                         'android_boot_passed': False,
                         'binary_unchanged': True,
                         'diagnostic_counters_are_model_observations': True,
                         'reference_policy_auto_enabled': False},
               expected_lengths={"migrations": 1, "rejected_migrations": 2,
                                 "corrupted_stream_rejections": 2, "source_streams": 3})
        device("qsee-notification", "test_qsee_irq.py",
               output="--work-dir", verdict="success", count=12)
        device("qsee-notification-migration", "test_qsee_irq.py",
               "--migration-only", output="--work-dir", verdict="success", count=6)
        device("tcsr-mutex", "test_tcsr_mutex.py",
               output="--out", result="file", count=24,
               expected={"all_passed": True, "expected_checks": 24,
                         "native_reset_observed": False,
                         "external_processor_emulated": False},
               expected_lengths={"migrations": 3})
        device("refgen-request", "test_refgen.py",
               output="--out", result="file", count=16,
               expected={"all_passed": True, "success": True,
                         "expected_checks": 16, "migration_expected_checks": 6,
                         "socket_directories_retained": True},
               expected_lengths={"migrations": 6})
        device("gpucc-sm8250", "test_gpucc_sm8250.py",
               output="--out", result="file", count=30,
               expected={"expected_checks": 30,
                         "expected_completed_migrations": 2,
                         "expected_rejected_migrations": 2,
                         "vmstate_version": 1, "register_count": 36,
                         "sparse_window_count": 7, "branch_count": 15,
                         "reset_count": 5, "input_clock_count": 15,
                         "guest_cpu_executed": False,
                         "native_kernel_probe_observed": False,
                         "gpu_execution_observed": False,
                         "android_boot_passed": False,
                         "binary_unchanged": True},
               expected_lengths={"migrations": 2, "rejected_migrations": 2})
        device("npucc-sm8250", "test_npucc_sm8250.py",
               output="--out", result="file", count=37,
               expected={"expected_checks": 37,
                         "expected_completed_migrations": 2,
                         "expected_rejected_migrations": 2,
                         "vmstate_version": 1, "register_count": 95,
                         "sparse_window_count": 26, "branch_count": 33,
                         "reset_count": 7, "input_clock_count": 12,
                         "pll_count": 3, "rcg_count": 6,
                         "output_clock_count": 45,
                         "guest_cpu_executed": False,
                         "native_kernel_probe_observed": False,
                         "npu_execution_observed": False,
                         "android_boot_passed": False,
                         "binary_unchanged": True},
               expected_lengths={"migrations": 2, "rejected_migrations": 2})
        device("camcc-sm8250-reference", "test_camcc_sm8250.py",
               output="--out", result="file", count=41, timeout=300,
               expected={"schema": "tb371fc-camcc-sm8250-v1",
                         "expected_checks": 41,
                         "expected_completed_migrations": 3,
                         "expected_rejected_migrations": 2,
                         "expected_corrupted_stream_rejections": 2,
                         "expected_unmodified_streams": 4,
                         "expected_stream_files": 6,
                         "vmstate_version": 1, "vmstate_minimum_version": 1,
                         "vmstate_payload_bytes": 2579,
                         "reference_identity": 0x43414d32,
                         "physical_base": 0x0ad00000, "resource_bytes": 65536,
                         "register_count": 236, "sparse_window_count": 74,
                         "mapped_bytes": 944, "output_clock_count": 111,
                         "input_clock_count": 5, "connected_input_clock_count": 2,
                         "unknown_external_input_count": 3,
                         "pll_count": 5, "lucid_pll_count": 4,
                         "zonda_pll_count": 1, "postdivider_count": 6,
                         "rcg_count": 33, "mnd_rcg_count": 10, "mnd_width": 8,
                         "branch_count": 66, "reset_count": 6,
                         "read_only_divider_count": 1, "modeled_timer_count": 1,
                         "camera_vmstate_version": 1,
                         "camera_vmstate_payload_bytes": 194,
                         "reference_enabled_by_default": False,
                         "remote_vote_gpio_assumed": False,
                         "postdivider_zero_assumed_divide_one": False,
                         "sbi_divider_rounds_up": True,
                         "guest_cpu_executed": False,
                         "native_kernel_probe_observed": False,
                         "camera_execution_observed": False,
                         "analog_pll_behavior_modeled": False,
                         "android_boot_passed": False,
                         "binary_unchanged": True},
               expected_lengths={"migrations": 3, "rejected_migrations": 2,
                                 "corrupted_stream_rejections": 2,
                                 "migration_sources": 4, "actual_stream_files": 6})
        device("dispcc-sm8250-reference", "test_dispcc_sm8250.py",
               output="--out", result="file", count=42, timeout=300,
               expected={"schema": "tb371fc-dispcc-sm8250-v1",
                         "expected_checks": 42,
                         "expected_completed_migrations": 3,
                         "expected_rejected_migrations": 2,
                         "expected_corrupted_stream_rejections": 3,
                         "expected_unmodified_streams": 4,
                         "expected_stream_files": 7,
                         "vmstate_version": 1, "vmstate_minimum_version": 1,
                         "vmstate_payload_bytes": 1676,
                         "reference_identity": 0x44495331,
                         "physical_base": 0x0af00000, "resource_bytes": 131072,
                         "register_count": 130, "sparse_window_count": 39,
                         "mapped_bytes": 520, "output_clock_count": 61,
                         "input_clock_count": 17, "connected_input_clock_count": 1,
                         "unknown_external_input_count": 16,
                         "pll_count": 2, "lucid_pll_count": 2,
                         "postdivider_count": 0, "rcg_count": 22,
                         "mnd_rcg_count": 6,
                         "mnd_width8_count": 2, "mnd_width16_count": 4,
                         "hw_control_rcg_count": 3,
                         "branch_count": 32, "divider_count": 5,
                         "writable_divider_count": 2, "read_only_divider_count": 3,
                         "reset_count": 2, "remote_vote_count": 2,
                         "misc_word_count": 1,
                         "modeled_timer_count": 1,
                         "mdss_vmstate_version": 1,
                         "mdss_vmstate_payload_bytes": 64,
                         "reference_enabled_by_default": False,
                         "pll1_even_alias_assumed": False,
                         "critical_xo_parent_assumed": False,
                         "generic_dividers_round_up": True,
                         "guest_cpu_executed": False,
                         "native_kernel_probe_observed": False,
                         "display_execution_observed": False,
                         "analog_pll_behavior_modeled": False,
                         "android_boot_passed": False,
                         "binary_unchanged": True},
               expected_lengths={"migrations": 3, "rejected_migrations": 2,
                                 "corrupted_stream_rejections": 3,
                                 "migration_sources": 4, "actual_stream_files": 7})
        device("videocc-sm8250-reference", "test_videocc_sm8250.py",
               output="--out", result="file", count=41, timeout=300,
               expected={"schema": "tb371fc-videocc-sm8250-v1",
                         "expected_checks": 41,
                         "expected_completed_migrations": 3,
                         "expected_rejected_migrations": 2,
                         "expected_corrupted_stream_rejections": 2,
                         "expected_unmodified_streams": 4,
                         "expected_stream_files": 6,
                         "vmstate_version": 1, "vmstate_minimum_version": 1,
                         "vmstate_payload_bytes": 474,
                         "reference_identity": 0x56494332,
                         "physical_base": 0x0abf0000, "resource_bytes": 65536,
                         "register_count": 55, "sparse_window_count": 26,
                         "mapped_bytes": 220, "output_clock_count": 19,
                         "input_clock_count": 4, "connected_input_clock_count": 2,
                         "unknown_external_input_count": 2,
                         "pll_count": 2, "lucid_pll_count": 2,
                         "postdivider_count": 0, "rcg_count": 5,
                         "mnd_rcg_count": 0, "hw_control_rcg_count": 3,
                         "branch_count": 8, "divider_count": 4,
                         "writable_divider_count": 0, "read_only_divider_count": 4,
                         "reset_count": 7, "remote_vote_count": 4,
                         "shared_branch_ares_word_count": 2,
                         "modeled_timer_count": 1,
                         "video_gdsc_vmstate_version": 1,
                         "video_gdsc_vmstate_payload_bytes": 142,
                         "video_gdsc_domain_count": 4,
                         "reference_enabled_by_default": False,
                         "pll1_v2_fixup_replayed": True,
                         "ares_implies_clock_gating_assumed": False,
                         "generic_dividers_round_up": True,
                         "actual_compatible": "qcom,videocc-kona-v2",
                         "guest_cpu_executed": False,
                         "native_kernel_probe_observed": False,
                         "video_execution_observed": False,
                         "analog_pll_behavior_modeled": False,
                         "android_boot_passed": False,
                         "binary_unchanged": True},
               expected_lengths={"migrations": 3, "rejected_migrations": 2,
                                 "corrupted_stream_rejections": 2,
                                 "migration_sources": 4, "actual_stream_files": 6})
        device("dsi-pll-7nm-reference", "test_dsi_pll_7nm.py",
               output="--out", result="file", count=36, timeout=300,
               expected={"schema": "tb371fc-dsi-pll-7nm-v1",
                         "expected_checks": 36,
                         "expected_completed_migrations": 3,
                         "expected_rejected_migrations": 2,
                         "expected_corrupted_stream_rejections": 4,
                         "expected_unmodified_streams": 4,
                         "expected_stream_files": 8,
                         "vmstate_version": 1, "vmstate_minimum_version": 1,
                         "vmstate_payload_bytes": 2926,
                         "reference_identity": 0x44534934,
                         "physical_base": 0x0ae94400, "bank_stride": 0x2000,
                         "bank_count": 2, "bank_container_bytes": 0x800,
                         "words_per_bank": 154, "register_count": 308,
                         "source_variant": 0x401, "physical_pll_count": 2,
                         "sparse_window_count": 16, "mapped_bytes": 1232,
                         "output_clock_count": 52, "input_clock_count": 1,
                         "connected_input_clock_count": 1,
                         "dispcc_carrier_connection_count": 4,
                         "required_programmed_words_per_bank": 128,
                         "status_zero_only_words_per_bank": 15,
                         "bias_settle_ns": 250, "lock_reference_cycles": 64,
                         "lock_reference_ns_ceiling": 3334,
                         "generic_dividers_round_up": True,
                         "fixed_factors_round_down": True,
                         "frequency_checks_use_exact_clock_period": True,
                         "runtime_xo_change_tested": True,
                         "first_observation_qom_get_count": 1163,
                         "stock_compiled_dsi_source_identity_claimed": False,
                         "mdss_vmstate_payload_bytes": 64,
                         "reference_enabled_by_default": False,
                         "guest_cpu_executed": False,
                         "native_kernel_probe_observed": False,
                         "analog_pll_behavior_modeled": False,
                         "android_boot_passed": False,
                         "binary_unchanged": True},
               expected_lengths={"migrations": 3, "rejected_migrations": 2,
                                 "corrupted_stream_rejections": 4,
                                 "migration_sources": 4, "actual_stream_files": 8})
        device("dp-pll-7nm-reference", "test_dp_pll_7nm.py",
               output="--out", result="file", count=36, timeout=300,
               expected={'schema': 'tb371fc-dp-pll-7nm-v1',
                         'suite': 'dp-pll-7nm-reference',
                         'expected_checks': 36,
                         'expected_completed_migrations': 4,
                         'expected_rejected_migrations': 2,
                         'expected_corrupted_stream_rejections': 4,
                         'expected_unmodified_streams': 5,
                         'expected_stream_files': 9,
                         'vmstate_version': 1,
                         'vmstate_minimum_version': 1,
                         'vmstate_payload_bytes': 791,
                         'reference_identity': 1146107697,
                         'source_variant': 'qcom,mdss_dp_pll_7nm',
                         'physical_base': 143564800,
                         'region_count': 4,
                         'resource_bytes_per_region': 512,
                         'register_count': 73,
                         'sparse_window_count': 42,
                         'mapped_bytes': 292,
                         'output_clock_count': 6,
                         'input_clock_count': 1,
                         'connected_input_clock_count': 1,
                         'dispcc_carrier_connection_count': 2,
                         'timer_count': 1,
                         'ccf_rate_scale': 1000,
                         'required_programmed_words': 58,
                         'readonly_status_words': 3,
                         'pll_reference_cycles': 64,
                         'phy_reference_cycles': 64,
                         'pll_reference_ns_ceiling': 3334,
                         'phy_reference_ns_ceiling': 3334,
                         'late_phy_wait_ns': 2000000,
                         'mdss_vmstate_payload_bytes': 64,
                         'mdss_vmstate_version': 1,
                         'first_observation_qom_get_count': 304,
                         'reference_enabled_by_default': False,
                         'frequency_checks_use_exact_clock_period': True,
                         'runtime_xo_change_tested': True,
                         'stock_compiled_dp_source_identity_claimed': False,
                         'guest_cpu_executed': False,
                         'native_kernel_probe_observed': False,
                         'analog_pll_behavior_modeled': False,
                         'aux_protocol_modeled': False,
                         'link_training_modeled': False,
                         'android_boot_passed': False,
                         'binary_unchanged': True},
               expected_lengths={'checks': 36,
                                 'migrations': 4,
                                 'rejected_migrations': 2,
                                 'corrupted_stream_rejections': 4,
                                 'migration_sources': 5,
                                 'actual_stream_files': 9})
        device("llcc-sm8250-reference", "test_llcc_sm8250.py",
               output="--out", result="file", count=32, timeout=300,
               expected={'schema': 'tb371fc-llcc-sm8250-v1',
                         'suite': 'llcc-sm8250-reference',
                         'expected_checks': 32,
                         'expected_completed_migrations': 4,
                         'expected_rejected_migrations': 2,
                         'expected_corrupted_stream_rejections': 4,
                         'expected_unmodified_streams': 5,
                         'expected_stream_files': 9,
                         'vmstate_version': 1,
                         'vmstate_minimum_version': 1,
                         'vmstate_payload_bytes': 783,
                         'reference_identity': 1280066354,
                         'physical_base': 153092096,
                         'broadcast_base': 157286400,
                         'region_count': 2,
                         'banks_resource_bytes': 1900544,
                         'broadcast_resource_bytes': 327680,
                         'bank_count': 4,
                         'bank_stride': 524288,
                         'bank_resource_bytes': 327680,
                         'slice_count': 16,
                         'register_count': 71,
                         'mapped_word_count': 349,
                         'sparse_window_count': 139,
                         'mapped_bytes': 1396,
                         'timer_count': 1,
                         'input_clock_count': 0,
                         'output_clock_count': 0,
                         'provider_count': 0,
                         'transition_delay_ns': 1000,
                         'first_observation_qom_get_count': 313,
                         'reference_enabled_by_default': False,
                         'bank_geometry_is_reference': True,
                         'physical_bank_count_measured': False,
                         'hardware_version_known': False,
                         'memory_controller_count_known': False,
                         'cache_data_modeled': False,
                         'cache_performance_modeled': False,
                         'ecc_error_injection_modeled': False,
                         'runtime_provider_revocation_tested': False,
                         'guest_cpu_executed': False,
                         'native_kernel_probe_observed': False,
                         'android_boot_passed': False,
                         'binary_unchanged': True},
               expected_lengths={'checks': 32,
                                 'migrations': 4,
                                 'rejected_migrations': 2,
                                 'corrupted_stream_rejections': 4,
                                 'migration_sources': 5,
                                 'actual_stream_files': 9})
        device("spss-irq-mask-sm8250-reference", "test_spss_irq_mask_sm8250.py",
               output="--out", result="file", count=21, timeout=240,
               expected={'schema': 'tb371fc-spss-irq-mask-sm8250-v1',
                          'suite': 'spss-irq-mask-sm8250-reference',
                          'expected_checks': 21,
                          'expected_completed_migrations': 3,
                          'expected_rejected_migrations': 2,
                          'expected_corrupted_stream_rejections': 6,
                          'expected_unmodified_streams': 4,
                          'expected_stream_files': 10,
                          'vmstate_version': 1,
                          'vmstate_minimum_version': 1,
                          'vmstate_payload_bytes': 25,
                          'reference_identity': 1397771569,
                          'physical_base': 25694248,
                          'register_count': 1,
                          'sparse_window_count': 1,
                          'mapped_bytes': 4,
                          'first_observation_qom_get_count': 18,
                          'irq_output_count': 0,
                          'input_clock_count': 0,
                          'output_clock_count': 0,
                          'timer_count': 0,
                          'reference_enabled_by_default': False,
                          'readback_supported': False,
                          'ready_modeled': False,
                          'firmware_modeled': False,
                          'pas_modeled': False,
                          'hardware_reset_value_known': False,
                          'programmed_zero_distinct_from_unknown': True,
                          'source_probe_mask': 4244635647,
                          'guest_cpu_executed': False,
                          'native_kernel_probe_observed': False,
                          'android_boot_passed': False,
                          'binary_unchanged': True},
               expected_lengths={'checks': 21,
                                  'migrations': 3,
                                  'rejected_migrations': 2,
                                  'corrupted_stream_rejections': 6,
                                  'migration_sources': 4,
                                  'actual_stream_files': 10})
        device("rpm-stats-offset-sm8250-reference", "test_rpm_stats_offset_sm8250.py",
               output="--out", result="file", count=20, timeout=240,
               expected={'schema': 'tb371fc-rpm-stats-offset-sm8250-v1',
                          'suite': 'rpm-stats-offset-sm8250-reference',
                          'expected_checks': 20,
                          'expected_completed_migrations': 2,
                          'expected_rejected_migrations': 2,
                          'expected_corrupted_stream_rejections': 6,
                          'expected_unmodified_streams': 2,
                          'expected_stream_files': 8,
                          'vmstate_version': 1,
                          'vmstate_minimum_version': 1,
                          'vmstate_payload_bytes': 24,
                          'reference_identity': 1381191473,
                          'physical_base': 205455364,
                          'register_count': 1,
                          'sparse_window_count': 1,
                          'mapped_bytes': 4,
                          'source_offset_value': 983112,
                          'first_observation_qom_get_count': 17,
                          'irq_output_count': 0,
                          'input_clock_count': 0,
                          'output_clock_count': 0,
                          'timer_count': 0,
                          'reference_enabled_by_default': False,
                          'readonly_offset_register': True,
                          'mutable_device_state': False,
                          'migration_destination_device_state_dirtied': False,
                          'migration_destination_ram_witness_dirtied': True,
                          'stats_payload_modeled': False,
                          'ddr_offset_modeled': False,
                          'firmware_modeled': False,
                          'ready_modeled': False,
                          'guest_cpu_executed': False,
                          'native_kernel_probe_observed': False,
                          'android_boot_passed': False,
                          'binary_unchanged': True},
               expected_lengths={'checks': 20,
                                 'migrations': 2,
                                 'rejected_migrations': 2,
                                 'corrupted_stream_rejections': 6,
                                 'migration_sources': 2,
                                 'actual_stream_files': 8})
        device("ddr-stats-offset-sm8250-reference", "test_ddr_stats_offset_sm8250.py",
               output="--out", result="file", count=20, timeout=240,
               expected={'schema': 'tb371fc-ddr-stats-offset-sm8250-v1',
                          'suite': 'ddr-stats-offset-sm8250-reference',
                          'expected_checks': 20,
                          'expected_completed_migrations': 2,
                          'expected_rejected_migrations': 2,
                          'expected_corrupted_stream_rejections': 6,
                          'expected_unmodified_streams': 2,
                          'expected_stream_files': 8,
                          'vmstate_version': 1,
                          'vmstate_minimum_version': 1,
                          'vmstate_payload_bytes': 24,
                          'reference_identity': 1146310449,
                          'physical_base': 205455388,
                          'register_count': 1,
                          'sparse_window_count': 1,
                          'mapped_bytes': 4,
                          'reference_window_mapped_only_when_enabled': True,
                          'default_off_mapped_bytes': 0,
                          'source_offset_value': 983224,
                          'first_observation_qom_get_count': 17,
                          'irq_output_count': 0,
                          'input_clock_count': 0,
                          'output_clock_count': 0,
                          'timer_count': 0,
                          'reference_enabled_by_default': False,
                          'readonly_offset_register': True,
                          'mutable_device_state': False,
                          'migration_destination_device_state_dirtied': False,
                          'migration_destination_ram_witness_dirtied': True,
                          'stats_payload_modeled': False,
                          'rpm_offset_modeled': False,
                          'firmware_modeled': False,
                          'ready_modeled': False,
                          'guest_cpu_executed': False,
                          'native_kernel_probe_observed': False,
                          'android_boot_passed': False,
                          'binary_unchanged': True},
               expected_lengths={'checks': 20,
                                 'migrations': 2,
                                 'rejected_migrations': 2,
                                 'corrupted_stream_rejections': 6,
                                 'migration_sources': 2,
                                 'actual_stream_files': 8})
        device("noc-qos", "test_noc_qos.py",
               output="--out", result="file", count=20,
               expected={"expected_checks": 20,
                         "expected_completed_migrations": 2,
                         "expected_rejected_migrations": 2,
                         "expected_corrupted_stream_rejections": 2,
                         "vmstate_version": 1, "port_count": 47,
                         "register_count": 188, "sparse_window_count": 188,
                         "mapped_bytes": 752,
                         "guest_cpu_executed": False,
                         "native_kernel_probe_observed": False,
                         "android_boot_passed": False,
                         "binary_unchanged": True},
               expected_lengths={"migrations": 2, "rejected_migrations": 2,
                                 "corrupted_stream_rejections": 2})
        device("noc-sbm-reference", "test_noc_sbm.py",
               output="--out", result="file", count=28,
               expected={"schema": "tb371fc-noc-sbm-v1",
                         "expected_checks": 28,
                         "expected_completed_migrations": 2,
                         "expected_rejected_migrations": 2,
                         "expected_corrupted_stream_rejections": 2,
                         "vmstate_version": 1,
                         "vmstate_payload_bytes_per_device": 152,
                         "device_count": 1, "port_count": 8,
                         "register_count": 3, "sparse_window_count": 3,
                         "mapped_bytes": 12,
                         "reference_latency_ns": 1000,
                         "supported_port_mask": 255,
                         "reference_boot_disconnected_mask": 0,
                         "reference_profile_is_default": False,
                         "default_profile_leaves_mmio_unmapped": True,
                         "diagnostic_counters_are_hardware": False,
                         "hardware_latency_measured": False,
                         "traffic_blocking_implemented": False,
                         "traffic_drain_observed": False,
                         "clock_control_implemented": False,
                         "irq_implemented": False,
                         "guest_cpu_executed": False,
                         "native_kernel_probe_observed": False,
                         "android_boot_passed": False,
                         "binary_unchanged": True},
               expected_lengths={"migrations": 2, "rejected_migrations": 2,
                                 "corrupted_stream_rejections": 2})
        device("smmuv500-reference", "test_smmuv500.py",
               output="--out", result="file", count=36,
               expected={"expected_checks": 36,
                         "expected_completed_migrations": 2,
                         "expected_rejected_migrations": 2,
                         "expected_corrupted_stream_rejections": 2,
                         "vmstate_version": 1,
                         "architectural_smmuv2_vmstate_version": 3,
                         "tcu_count": 1, "tbu_count": 10,
                         "register_count": 71, "sparse_window_count": 71,
                         "mapped_bytes": 484,
                         "guest_cpu_executed": False,
                         "native_kernel_probe_observed": False,
                         "android_boot_passed": False,
                         "binary_unchanged": True},
               expected_lengths={"migrations": 2, "rejected_migrations": 2,
                                 "corrupted_stream_rejections": 2})
        device("tsens24xx-reference", "test_tsens24xx.py",
               output="--out", result="file", count=42,
               expected={"schema": "tb371fc-tsens24xx-v2",
                         "expected_checks": 42,
                         "expected_completed_migrations": 2,
                         "expected_rejected_migrations": 2,
                         "expected_corrupted_stream_rejections": 2,
                         "expected_version_migrations": 2,
                         "expected_version_rejected_migrations": 4,
                         "vmstate_version": 2,
                         "vmstate_payload_bytes_per_controller": 383,
                         "vmstate_v1_payload_bytes_per_controller": 375,
                         "controller_count": 2, "sensor_count": 32,
                         "sensors_per_controller": 16,
                         "register_count": 116, "sparse_window_count": 8,
                         "mapped_bytes": 464, "irq_count": 4,
                         "reference_version_is_measured": False,
                         "sampling_period_ns": 1000000,
                         "guest_cpu_executed": False,
                         "native_kernel_probe_observed": False,
                         "android_boot_passed": False,
                         "binary_unchanged": True},
               expected_lengths={"migrations": 2, "rejected_migrations": 2,
                                 "corrupted_stream_rejections": 2,
                                 "version_migrations": 2,
                                 "version_rejected_migrations": 4})
        device("cpufreq-hw-reference", "test_cpufreq_hw.py",
               output="--out", result="file", count=46,
               expected={"schema": "tb371fc-cpufreq-hw-v3",
                         "expected_checks": 46,
                         "expected_completed_migrations": 2,
                         "expected_rejected_migrations": 2,
                         "expected_corrupted_stream_rejections": 2,
                         "expected_dcvs_migrations": 2,
                         "expected_dcvs_rejected_migrations": 3,
                         "expected_xo01_and_dcvs_checks": 38,
                         "expected_rom_migrations": 2,
                         "expected_rom_rejected_migrations": 3,
                         "mainline_opp_lut_identity": 0x534f3031,
                         "mainline_opp_lvals": [[21, 27, 32, 36],
                                                [37, 43, 49, 55],
                                                [44, 50, 56, 62]],
                         "mainline_opp_nominal_xo_hz": 19200000,
                         "mainline_opp_source_dts_sha256":
                             "e3d1dedd45c0c84b84ae11e5b46038f148199d2ec218808c676688a95158d3af",
                         "mainline_opp_matches_are_source_only": True,
                         "sealed_dtb_opp_rows_revalidated": False,
                         "mainline_opp_profile_is_default": False,
                         "domain_count": 3, "cpu_count": 8,
                         "per_cpu_counter_count": 8,
                         "register_count": 266, "sparse_window_count": 27,
                         "mapped_bytes": 1064,
                         "registers_per_domain": [90, 89, 87],
                         "windows_per_domain": 9, "lut_rows_per_domain": 40,
                         "lut_row_bytes": 4, "valid_perf_states_per_domain": 4,
                         "irq_count": 3, "input_clock_count": 6,
                         "output_clock_count": 3,
                         "vmstate_version": 2, "vmstate_minimum_version": 1,
                         "vmstate_payload_bytes_per_domain": 92,
                         "vmstate_v1_payload_bytes_per_domain": 84,
                         "dcvs_control_offset": 0xb0,
                         "dcvs_control_unknown_identity": 0xffffffffffffffff,
                         "supported_reference_dcvs_control": 0,
                         "shared_dcvs_is_default": False,
                         "per_core_dcvs_implemented": False,
                         "physical_dcvs_control_observed": False,
                         "old_binary_executed": False,
                         "reference_profile_is_default": False,
                         "reference_lut_is_synthetic": True,
                         "factory_lut_observed": False,
                         "counter_source_is_virtual_time": True,
                         "counter_measures_retired_cpu_cycles": False,
                         "cpu_execution_speed_controlled": False,
                         "analogue_voltage_control_implemented": False,
                         "hardware_thermal_throttling_observed": False,
                         "reference_lut_lvals": [16, 32, 64, 96],
                         "reference_lut_voltage_words": [750, 800, 900, 1000],
                         "reference_max_cores": [4, 4, 4],
                         "actual_domain_cpu_counts": [4, 3, 1],
                         "guest_cpu_executed": False,
                         "native_kernel_probe_observed": False,
                         "android_boot_passed": False,
                         "binary_unchanged": True},
               expected_lengths={"migrations": 2, "rejected_migrations": 2,
                                 "corrupted_stream_rejections": 2,
                                 "dcvs_migrations": 2,
                                 "dcvs_rejected_migrations": 3,
                                 "rom_migrations": 2,
                                 "rom_rejected_migrations": 3})
        device("devfreq-qcom-fw-reference", "test_devfreq_qcom_fw.py",
               output="--out", result="file", count=20,
               expected={"schema": "tb371fc-devfreq-qcom-fw-v1",
                         "expected_checks": 20,
                         "expected_completed_migrations": 2,
                         "expected_rejected_migrations": 2,
                         "expected_corrupted_stream_rejections": 2,
                         "vmstate_version": 1,
                         "vmstate_payload_bytes_per_device": 72,
                         "device_count": 1, "register_count": 42,
                         "sparse_window_count": 3, "mapped_bytes": 168,
                         "lut_rows": 40, "lut_row_bytes": 4,
                         "valid_perf_states": 4, "software_voter_count": 4,
                         "reference_nominal_xo_hz": 19200000,
                         "reference_profile_is_default": False,
                         "reference_lut_is_synthetic": True,
                         "factory_lut_observed": False,
                         "hardware_voter_slots_implemented": False,
                         "clock_control_implemented": False,
                         "actual_cache_frequency_measured": False,
                         "irq_implemented": False, "timer_implemented": False,
                         "counter_implemented": False,
                         "voltage_control_implemented": False,
                         "firmware_execution_observed": False,
                         "guest_cpu_executed": False,
                         "native_kernel_probe_observed": False,
                         "android_boot_passed": False,
                         "binary_unchanged": True},
               expected_lengths={"migrations": 2, "rejected_migrations": 2,
                                 "corrupted_stream_rejections": 2})
        device("gpu-gx-gdsc", "test_gpu_gx_gdsc.py",
               output="--out", result="file", count=37,
               expected={"all_passed": True, "success": True,
                         "expected_checks": 37, "migration_expected_checks": 12,
                         "expected_migration_attempts": 12,
                         "completed_migration_attempts": 8,
                         "rejected_migration_attempts": 4,
                         "passed_checks": 37},
               expected_lengths={"migrations": 12, "migration_attempts": 12})
        device("gpu-cx-gdsc", "test_gpu_cx_gdsc.py",
               output="--out", result="file", count=26,
               expected={"all_passed": True, "success": True,
                         "expected_checks": 26, "migration_expected_checks": 8,
                         "expected_migration_attempts": 9,
                         "completed_migration_attempts": 6,
                         "rejected_migration_attempts": 3,
                         "socket_directories_retained": True},
               expected_lengths={"migrations": 8, "migration_attempts": 9})
        device("camera-gdsc-reference", "test_camera_gdsc.py",
               output="--out", result="file", count=29,
               expected={'schema': 'tb371fc-camera-gdsc-v1',
                         'expected_checks': 29,
                         'expected_completed_migrations': 2,
                         'expected_rejected_migrations': 2,
                         'expected_corrupted_stream_rejections': 2,
                         'expected_unmodified_streams': 3,
                         'expected_stream_files': 5,
                         'vmstate_version': 1,
                         'vmstate_payload_bytes': 194,
                         'domain_count': 6,
                         'register_count': 12,
                         'sparse_window_count': 6,
                         'mapped_bytes': 48,
                         'gpio_output_count': 12,
                         'parent_resource_index': 3,
                         'reference_identity': 1128743985,
                         'hardware_mode_domain_mask': 3,
                         'modeled_timer_count': 0,
                         'modeled_clock_count': 0,
                         'gcc_vmstate_version': 4,
                         'gcc_camera_ahb_clock_id': 10,
                         'gcc_camera_ahb_write_mask': 28673,
                         'guest_cpu_executed': False,
                         'native_kernel_probe_observed': False,
                         'camera_execution_observed': False,
                         'analog_power_modeled': False,
                         'retention_effect_modeled': False,
                         'android_boot_passed': False,
                         'binary_unchanged': True},
               expected_lengths={'migrations': 2,
                                 'rejected_migrations': 2,
                                 'corrupted_stream_rejections': 2,
                                 'migration_sources': 3})
        device("mdss-gdsc-reference", "test_mdss_gdsc.py",
               output="--out", result="file", count=20,
               expected={"schema": "tb371fc-mdss-gdsc-v1",
                         "expected_checks": 20,
                         "expected_completed_migrations": 3,
                         "expected_rejected_migrations": 2,
                         "expected_corrupted_stream_rejections": 2,
                         "expected_unmodified_streams": 4,
                         "expected_stream_files": 6,
                         "vmstate_version": 1,
                         "vmstate_payload_bytes": 64,
                         "domain_count": 1,
                         "register_count": 1,
                         "sparse_window_count": 1,
                         "mapped_bytes": 4,
                         "gpio_output_count": 2,
                         "parent_resource_index": 3,
                         "reference_identity": 0x4d445331,
                         "camera_vmstate_version": 1,
                         "camera_vmstate_payload_bytes": 194,
                         "modeled_timer_count": 0,
                         "modeled_clock_count": 0,
                         "gcc_vmstate_version": 4,
                         "gcc_display_ahb_clock_id": 23,
                         "gcc_display_ahb_write_mask": 0x7001,
                         "guest_cpu_executed": False,
                         "native_kernel_probe_observed": False,
                         "display_execution_observed": False,
                         "analog_power_modeled": False,
                         "retention_effect_modeled": False,
                         "android_boot_passed": False,
                         "parent_output_intercepted": False,
                         "binary_unchanged": True},
               expected_lengths={"migrations": 3,
                                 "rejected_migrations": 2,
                                 "corrupted_stream_rejections": 2,
                                 "migration_sources": 4,
                                 "actual_stream_files": 6})
        device("npu-gdsc-reference", "test_npu_gdsc.py",
               output="--out", result="file", count=21,
               expected={"schema": "tb371fc-npu-gdsc-v1",
                         "expected_checks": 21,
                         "expected_completed_migrations": 3,
                         "expected_rejected_migrations": 2,
                         "expected_corrupted_stream_rejections": 2,
                         "expected_unmodified_streams": 4,
                         "expected_stream_files": 6,
                         "vmstate_version": 1,
                         "vmstate_payload_bytes": 64,
                         "domain_count": 1,
                         "register_count": 1,
                         "sparse_window_count": 1,
                         "mapped_bytes": 4,
                         "gpio_output_count": 2,
                         "parent_resource_index": 0xffffffff,
                         "parent_supply_declared": False,
                         "parent_power_connected": False,
                         "hardware_mode_domain_mask": 0,
                         "domain_dt_flags": 1,
                         "reference_identity": 0x4e504731,
                         "camera_vmstate_version": 1,
                         "camera_vmstate_payload_bytes": 194,
                         "mdss_vmstate_version": 1,
                         "mdss_vmstate_payload_bytes": 64,
                         "modeled_timer_count": 0,
                         "modeled_clock_count": 0,
                         "gcc_vmstate_version": 4,
                         "gcc_npu_cfg_ahb_clock_id": 42,
                         "gcc_npu_cfg_ahb_write_mask": 0x7003,
                         "gcc_npu_cfg_ahb_external_parent_index": 21,
                         "gcc_npu_cfg_ahb_status_mask": 0xf0000000,
                         "guest_cpu_executed": False,
                         "native_kernel_probe_observed": False,
                         "npu_execution_observed": False,
                         "analog_power_modeled": False,
                         "retention_effect_modeled": False,
                         "android_boot_passed": False,
                         "parent_output_intercepted": False,
                         "binary_unchanged": True},
               expected_lengths={"migrations": 3,
                                 "rejected_migrations": 2,
                                 "corrupted_stream_rejections": 2,
                                 "migration_sources": 4,
                                 "actual_stream_files": 6})
        device("video-gdsc-reference", "test_video_gdsc.py",
               output="--out", result="file", count=22,
               expected={"schema": "tb371fc-video-gdsc-v1",
                         "expected_checks": 22,
                         "expected_completed_migrations": 3,
                         "expected_rejected_migrations": 2,
                         "expected_corrupted_stream_rejections": 2,
                         "expected_unmodified_streams": 4,
                         "expected_stream_files": 6,
                         "vmstate_version": 1,
                         "vmstate_payload_bytes": 142,
                         "domain_count": 4,
                         "register_count": 4,
                         "sparse_window_count": 4,
                         "mapped_bytes": 16,
                         "gpio_output_count": 8,
                         "parent_resource_index": 3,
                         "parent_supply_declared": True,
                         "parent_power_connected": True,
                         "fanout_consumer_count": 3,
                         "npu_parent_power_connected": False,
                         "hardware_mode_domain_mask": 12,
                         "domain_dt_flags": [1, 1, 3, 3],
                         "reference_identity": 0x56444731,
                         "camera_vmstate_version": 1,
                         "camera_vmstate_payload_bytes": 194,
                         "mdss_vmstate_version": 1,
                         "mdss_vmstate_payload_bytes": 64,
                         "npu_vmstate_version": 1,
                         "npu_vmstate_payload_bytes": 64,
                         "modeled_timer_count": 0,
                         "modeled_clock_count": 0,
                         "gcc_vmstate_version": 4,
                         "gcc_video_ahb_clock_id": 196,
                         "gcc_video_ahb_write_mask": 0x7001,
                         "gcc_video_ahb_external_parent_index": 79,
                         "gcc_video_ahb_status_mask": 0,
                         "guest_cpu_executed": False,
                         "native_kernel_probe_observed": False,
                         "video_execution_observed": False,
                         "analog_power_modeled": False,
                         "retention_effect_modeled": False,
                         "android_boot_passed": False,
                         "parent_output_intercepted": False,
                         "binary_unchanged": True},
               expected_lengths={"migrations": 3,
                                 "rejected_migrations": 2,
                                 "corrupted_stream_rejections": 2,
                                 "migration_sources": 4,
                                 "actual_stream_files": 6})
        device("aop-reference-peer", "test_aop_reference.py",
               output="--out", result="file", count=30,
               expected={"all_passed": True, "expected_checks": 30,
                         "expected_completed_migrations": 6,
                         "expected_rejected_migrations": 2,
                         "completed_migrations": 6,
                         "rejected_migration_attempts": 2,
                         "guest_cpu_executed": False,
                         "ipcc_output_intercepted": False},
               expected_lengths={"migrations": 6, "rejected_migrations": 2})
        device("aop-msgram", "test_aop_msgram.py",
               output="--out", result="file", count=10,
               expected={"all_passed": True, "expected_checks": 10,
                         "output_interception_installed": False},
               expected_lengths={"migrations": 1})
        device("smem-reference-handoff", "test_smem_reference.py",
               output="--out", result="file", count=22,
               expected={"all_passed": True, "expected_checks": 22,
                         "guest_cpu_executed": False,
                         "native_sbl_captured": False,
                         "remote_firmware_emulated": False},
               expected_lengths={"migrations": 4})
        device("dcc-operations", "test_dcc_ops.py",
               output="--out", result="file", count=16)
        device("ufs-register-dma", "test_ufs_sm8250.py",
               output="--out", result="file", count=65)
        device("ufs-crypto-rejection", "test_ufs_crypto.py",
               output="--out", result="file", count=14,
               expected={"qemu_unchanged": True, "private_inputs_used": False})
        device("ufs-auto-hibern8", "test_ufs_autohibern8.py",
               output="--out", result="file", verdict="all_passed", count=18,
               expected_lengths={"migrations": 2, "rejections": 3})
        device("power-checkpoint", "test_power_checkpoint.py",
               output="--out", result="file", verdict="all_passed", count=7,
               expected={"expected_checks": 7, "qemu_unchanged": True})
        device("watchdog-registers", "test_watchdog_kpss.py",
               output="--out", result="file", count=16)
        device("watchdog-migration", "test_watchdog_kpss.py",
               "--migration-only", output="--out", result="file", count=1)
        device("boot-resources", "test_boot_resources.py",
               output="--out", result="file", count=7)
        device("ipcc-messages", "test_ipcc.py",
               output="--out", result="file", count=16)
        device("dcc-capture", "test_dcc.py",
               output="--out", result="file", count=17)
        device("spmi-pmic-arb", "test_spmi_pmic_arb.py",
               output="--out", result="file", count=26)
        device("spmi-pdc-gic-route", "test_spmi_pdc_route.py",
               output="--out", result="file", count=8,
               expected={"all_passed": True, "expected_checks": 8,
                         "output_interception_installed": False},
               expected_lengths={"migrations": 1})
        device("tlmm-migration", "test_tlmm_migration.py",
               output="--out", result="file", verdict="all_passed", count=15)
        device("pdc-migration", "test_pdc_migration.py",
               output="--out", result="file", verdict="all_passed", count=10)
        device("smmuv2-migration", "test_smmuv2_migration.py",
               output="--out", result="file", verdict="all_passed", count=18,
               expected={"schema_version": 1,
                         "kind": "tb371fc-smmuv2-process-migration",
                         "geometry_only": False},
               expected_lengths={"migrations": 4})
        device("smmuv2-granules", "test_smmuv2_granules.py",
               output="--out", result="file", verdict="all_passed", count=26,
               expected={"expected_checks": 26, "legacy_v2_transfer_tested": False},
               expected_lengths={"migrations": 3})

    if args.suite in ("all", "linux"):
        kernel = str(args.kernel.resolve()) if args.kernel else "@KERNEL@"
        add("linux-console-userspace", scripts / "boot_smoke.py",
            ("--qemu", qemu, "--kernel", kernel, "--timeout", "120"),
            output="--out", result="file", count=8,
            count_field="guest_checks",
            expected={"arch_counter_matches_native_frequency_and_progress": True,
                      "guest_shutdown_observed": True, "validation_errors": []})
        add("linux-console-empty-ufs", scripts / "boot_smoke.py",
            ("--qemu", qemu, "--kernel", kernel, "--timeout", "120",
             "--without-ufs-lu", "--debug-mmio"),
            output="--out", result="file", count=8,
            count_field="guest_checks",
            expected={"arch_counter_matches_native_frequency_and_progress": True,
                      "guest_shutdown_observed": True, "validation_errors": [],
                      "ufs_fixture": {"populated": False, "kind": "none", "bytes": 0}})
        add("linux-ufs-smmu", scripts / "boot_ufs.py",
            ("--qemu", qemu, "--kernel", kernel, "--timeout", "120"),
            output="--out", result="file", count=19,
            count_field="guest_checks",
            expected={"host_verified_disk_payload": True})
        add("linux-ufs-rpmh", scripts / "boot_ufs.py",
            ("--qemu", qemu, "--kernel", kernel, "--timeout", "120",
             "--machine", "tb371fc,rpmh-profile=reference", "--require-rpmh"),
            output="--out", result="file", count=23,
            count_field="guest_checks",
            expected={"host_verified_disk_payload": True, "require_rpmh": True,
                      "expected_guest_checks": 23})
        add("linux-ufs-runtime-pm", scripts / "boot_ufs_runtime_pm.py",
            ("--qemu", qemu, "--kernel", kernel, "--timeout", "120"),
            output="--out", result="file", count=40,
            count_field="guest_checks", guest_errno=True,
            expected={"inputs_unchanged": True, "qemu_exit_code": 0,
                      "kernel_failure_lines": [],
                      "guest_verdicts": [["PASS", "40", "0"]],
                      "host_sleep_checks": {
                          "vm_remains_running": True,
                          "ufs_link_hibern8": True,
                          "core_clock_gated": True,
                          "iface_clock_gated": True,
                          "unipro_clock_gated": True},
                      "system_suspend_tested": False,
                      "inflight_checkpoint_tested": False},
            expected_lengths={"host_observations": 3})
    # Append only: every existing component and Linux gate keeps its position,
    # command and strict acceptance contract. UNBOUND may pass the safety
    # gate, but the independent complete reference gate remains a hard failure.
    if args.suite in ("all", "components"):
        add("qce-bam-source-generation", scripts / "verify_qce_bam_sm8250_generation.py",
            output="--out", result="file", count=2,
            expected={"schema": "tb371fc-qce-bam-source-generation-v1",
                      "qemu_device_network_used": False,
                      "physical_identity_measured": False,
                      "automatic_test_retries": 0, "profile_bound": True,
                      "reference_profile_sha256": "f9809a8de0e6b91c57e7baf3d675dfd16c4ce1bc6e2797a0d866ec42bebf1c3b",
                      "reference_profile_file_sha256": "6bb5bff5a445a73fab54261376ef73a820c6b2ac050048e5fca45715755f76be",
                      "reference_scope": "cold-control-only",
                      "public_source_pins_verified": True,
                      "all_source_identities_verified_before_source_parse": True,
                      "production_pins_modified_by_tests": False,
                      "negative_count": 127,
                      "negative_category_counts": {
                          "profile-policy": 36, "profile-json": 3,
                          "complete-input-identity": 24, "complete-input-container": 3,
                          "parser-fixture": 42, "integer-expression": 12,
                          "derived-profile-comparison": 7},
                      "outputs": [
                          {"path": "hw/misc/qcom-sm8250-qce-bam-profile.inc", "bytes": 1115,
                           "sha256": "263aea301635e787eb3aa5c353f025756fd9227ba68523e969eae297bf774430",
                           "git_blob": "8b7dece5352eafb1c97697367b4437de79e2a2e3"},
                          {"path": "tb371fc/docs/qce-bam-sm8250-source-manifest.json", "bytes": 34389,
                           "sha256": "04494414fc9d4f7102a26f5f3e1d6b0df36177a7c1465a226e7012f01e03bcf9",
                           "git_blob": "0f8bda09f89ff62f8b546313bdf8af49fa8e4fe3"}]},
            expected_lengths={"inputs": 12, "outputs": 2, "negative_checks": 127,
                              "parser_positive_checks": 2})
        qce_expected = {"schema": "tb371fc-qce-bam-sm8250-v1",
                        "profile_bound": True,
                        "reference_profile_sha256": "f9809a8de0e6b91c57e7baf3d675dfd16c4ce1bc6e2797a0d866ec42bebf1c3b",
                        "reference_profile_file_sha256": "6bb5bff5a445a73fab54261376ef73a820c6b2ac050048e5fca45715755f76be",
                        "vmstate_version": 1, "vmstate_minimum_version": 1,
                        "vmstate_payload_bytes": 248, "profile_guard_bytes": 116,
                        "pure_observation_getters": 70, "readonly_properties": 69,
                        "guest_cpu_executed": False, "native_kernel_probe_observed": False,
                        "android_boot_passed": False, "dma_execution_modeled": False,
                        "crypto_execution_modeled": False, "secure_firmware_executed": False,
                        "physical_identity_measured": False, "gic_handling_verified": False,
                        "test_oracle_reads_device_implementation": False,
                        "qtest_ok_is_memtx_result": False, "automatic_test_retries": 0,
                        "process_cleanup_verified": True, "binary_unchanged": True}
        device("qce-bam-safety", "test_qce_bam_sm8250.py", "--mode", "safety",
               output="--out", result="file", count=4,
               expected={**qce_expected, "suite": "qce-bam-safety", "expected_checks": 4},
               expected_lengths={"migrations": 0, "rejected_migrations": 0,
                                 "corrupted_stream_rejections": 0,
                                 "structural_stream_rejections": 0,
                                 "actual_stream_files": 0, "process_cleanup": 4})
        device("qce-bam-reference", "test_qce_bam_sm8250.py", "--mode", "reference",
               output="--out", result="file", count=74, timeout=900,
               expected={**qce_expected, "suite": "qce-bam-reference", "expected_checks": 74},
               expected_lengths={"migrations": 4, "rejected_migrations": 2,
                                 "corrupted_stream_rejections": 58,
                                 "structural_stream_rejections": 3,
                                 "actual_stream_files": 65, "process_cleanup": 76})
    if args.suite in ("all", "components"):
        device("spmi-debug-fuse-reference", "test_spmi_debug_fuse.py",
               output="--out", result="file", count=22, timeout=360,
               expected={"schema": "tb371fc-spmi-debug-fuse-v1", "expected_checks": 22,
                         "scope": "immutable-availability-word-only",
                         "synthetic_words": ["0xa5c3124f", "0x6a24c591"],
                         "virtual_policy_fixture_word": "0x01000000",
                         "vmstate_version": 1, "vmstate_payload_bytes": 8,
                         "mutable_state_bytes": 0, "decode_guard_bytes": 16,
                         "readable_bytes": 4, "word_address": 0x007820a8,
                         "guest_cpu_executed": False, "native_kernel_executed": False,
                         "physical_fuse_measured": False, "debug_controller_modeled": False,
                         "normal_spmi_abi_changed": False, "automatic_test_retries": 0,
                         "qtest_ok_is_memtx_result": False,
                         "test_oracle_reads_device_implementation": False,
                         "process_cleanup_verified": True, "binary_unchanged": True},
               expected_lengths={"admission_rejections": 8, "access_rejections": 21,
                                 "migrations": 3, "rejected_migrations": 4,
                                 "corrupted_stream_rejections": 2,
                                 "actual_stream_files": 5, "process_cleanup": 22})
    if args.suite in ("all", "components"):
        device(GENI_I2C_NAME, "test_geni_i2c_sm8250.py",
               output="--out", result="file", count=76, timeout=600,
               expected=GENI_I2C_EXPECTED_VALUES,
               expected_lengths=GENI_I2C_EXPECTED_LENGTHS)
    if args.suite in ("all", "components"):
        device(NPU_PENDING_NAME, "test_npu_gdsc_pending.py",
               output="--out", result="file", count=26, timeout=360,
               expected=NPU_PENDING_EXPECTED_VALUES,
               expected_lengths=NPU_PENDING_EXPECTED_LENGTHS)
    if args.suite in ("all", "components"):
        device(RAS_ZERO_NAME, "test_ras_zero_records.py",
               output="--out", result="file", count=35, timeout=600,
               expected=RAS_ZERO_EXPECTED_VALUES,
               expected_lengths=RAS_ZERO_EXPECTED_LENGTHS)
    if args.suite in ("all", "components"):
        device("dsu-pmu-cycle-only", "test_dsu_pmu.py",
               output="--out", result="file", count=13, timeout=360,
               expected={"schema": "tb371fc-dsu-pmu-profiles-test-v2",
                         "cpu_count": 8, "profile_id": 0x44535501,
                         "programmable_counters": 0, "irq_intid": 82,
                         "cpu_cycles_profile_id": 0x44535502,
                         "cpu_cycles_event_counters": 6,
                         "output_interception_installed": False,
                         "original_android_executed": False},
               expected_lengths={"processes": 16, "migrations": 4,
                                 "rejected_migrations": 7,
                                 "configuration_rejections": 4})
    if args.suite in ("all", "components"):
        device("prng-virtual", "test_prng_virtual.py",
               output="--out", result="file", count=1, timeout=30,
               expected={"schema": "tb371fc-prng-virtual-rejected-v1",
                         "real_host_backend_observed": False,
                         "guest_cpu_executed": False,
                         "original_android_executed": False,
                         "physical_rng_verified": False,
                         "entropy_quality_verified": False},
               expected_lengths={"processes": 1})
    if args.suite in ("all", "components"):
        device("spmi-adc5-reference", "test_spmi_adc5_reference.py",
               output="--out", result="file", count=12, timeout=240,
               expected={"schema": "tb371fc-spmi-adc5-reference-v1",
                         "expected_checks": 12,
                         "profile_id": 0x41444335,
                         "vmstate_name": "qcom-spmi-adc5-reference",
                         "vmstate_version": 1,
                         "vmstate_payload_bytes": 1110,
                         "adc_delay_ns_default": 100000,
                         "synthetic_reference_only": True,
                         "physical_pmic_analog_measured": False,
                         "native_register_capture_claimed": False,
                         "output_interception_installed_on_route_checks": False,
                         "binary_unchanged": True},
               expected_lengths={"admission_rejections": 3,
                                 "negative_access_rejections": 24,
                                 "migrations": 2,
                                 "rejected_migrations": 4,
                                 "corrupted_stream_rejections": 6,
                                 "actual_stream_files": 8,
                                 "process_cleanup": 22})
    return cases


def preserve_fixture(source, destination):
    """Copy regular artifacts, never sockets, symlinks or outside targets."""
    destination.mkdir()
    for current, directories, files in os.walk(source, followlinks=False):
        current = Path(current)
        directories[:] = sorted(
            name for name in directories if not (current / name).is_symlink())
        relative = current.relative_to(source)
        target = destination / relative
        target.mkdir(parents=True, exist_ok=True)
        for name in sorted(files):
            item = current / name
            if item.is_file() and not item.is_symlink():
                shutil.copy2(item, target / name)


def expected_json_value(actual, expected):
    """Keep booleans distinct from integers, including inside fixture metadata."""
    if type(actual) is not type(expected):
        return False
    if isinstance(expected, dict):
        return (actual.keys() == expected.keys() and
                all(expected_json_value(actual[k], v)
                    for k, v in expected.items()))
    if isinstance(expected, list):
        return (len(actual) == len(expected) and
                all(expected_json_value(a, b)
                    for a, b in zip(actual, expected)))
    return actual == expected


def checked_verdict_fields(record, location):
    """A true aggregate cannot conceal a contradictory local verdict."""
    present = False
    for field in ("passed", "success", "all_passed"):
        if field in record:
            present = True
            if record[field] is not True:
                raise ValueError(f"Contradictory {location}.{field}")
    return present


def check_identity(check, location, guest=False, guest_errno=False):
    """Validate the three receipt formats produced by component/guest tests."""
    if guest and isinstance(check, str):
        match = re.fullmatch(r"TB371FC_CHECK PASS ([A-Za-z0-9_]+)", check)
        if match:
            return match[1]
        raise ValueError(f"Unsuccessful or malformed {location}")
    if guest and isinstance(check, list):
        # Only the runtime-PM fixture emits an explicit errno observation.
        # errno is diagnostic (a successful syscall need not clear it).
        valid_shape = (len(check) == 3 and isinstance(check[2], str) and
                       re.fullmatch(r"[0-9]+", check[2])) if guest_errno else len(check) == 2
        if (valid_shape and check[0] == "PASS" and
                isinstance(check[1], str) and
                re.fullmatch(r"[A-Za-z0-9_]+", check[1])):
            return check[1]
        raise ValueError(f"Unsuccessful or malformed {location}")
    if not isinstance(check, dict):
        raise ValueError(f"{location} is not an attested check object")
    verdict = checked_verdict_fields(check, location)
    if "status" in check:
        if (not isinstance(check["status"], str) or
                check["status"].lower() not in ("pass", "passed", "ok")):
            raise ValueError(f"Unsuccessful {location}.status")
        verdict = True
    if not verdict:
        raise ValueError(f"{location} has no positive check verdict")
    names = [check[field] for field in ("name", "test", "check") if field in check]
    if not names or any(not isinstance(name, str) or not name.strip()
                        for name in names):
        raise ValueError(f"{location} has no valid check identity")
    if len(set(names)) != 1:
        raise ValueError(f"{location} has conflicting check identities")
    return names[0]


def judge_geni_hs_details(case, data):
    """Reject contradictory detail rows in the new bounded GENI contracts."""
    if case.name not in ("geni-hs-source-generation", "geni-hs-sm8250-reference"):
        return
    if "error" in data or "traceback" in data:
        raise ValueError("GENI receipt contains a failure field")
    if case.name == "geni-hs-source-generation":
        seen, counts = set(), {}
        for row in data["negative_checks"]:
            if not isinstance(row, dict) or row.get("rejected") is not True:
                raise ValueError("GENI source negative was not rejected")
            identity = (row.get("category"), row.get("name"))
            if any(not isinstance(x, str) or not x for x in identity) or identity in seen:
                raise ValueError("GENI source negative identity is invalid or duplicated")
            if not isinstance(row.get("rejection_reason"), str) or not row["rejection_reason"]:
                raise ValueError("GENI source negative lacks a rejection reason")
            seen.add(identity)
            counts[identity[0]] = counts.get(identity[0], 0) + 1
        if not expected_json_value(counts, data["negative_counts"]):
            raise ValueError("GENI source negative category counts disagree")
        return
    cleanup_names, exit_counts = set(), {0: 0, 1: 0}
    for row in data["process_cleanup"]:
        if not isinstance(row, dict):
            raise ValueError("GENI cleanup is not an object")
        name, expected = row.get("fixture"), row.get("expected_exit_code")
        if (not isinstance(name, str) or not name or name in cleanup_names or
                type(expected) is not int or expected not in (0, 1) or
                not expected_json_value(row.get("exit_code"), expected) or
                row.get("forced_terminate") is not False or row.get("forced_kill") is not False or
                row.get("quit_acknowledged") is not (expected == 0)):
            raise ValueError("GENI cleanup did not finish normally with the required exit")
        cleanup_names.add(name)
        exit_counts[expected] += 1
    if exit_counts != {0: 28, 1: 30}:
        raise ValueError("GENI cleanup scenario exit counts disagree")
    for row in data["migrations"]:
        if not isinstance(row, dict) or row.get("passed") is not True:
            raise ValueError("GENI completed migration lacks a pass")
        if (row.get("source_status") != "completed" or row.get("target_status") != "completed" or
                row.get("continued_after_restore") is not True or
                not expected_json_value(row.get("complete_hs_wire_bytes_verified"), 16608) or
                not expected_json_value(row.get("complete_legacy_wire_bytes_verified"), 16587)):
            raise ValueError("GENI completed migration is incomplete")
        first = row.get("first_target_observation", {})
        if not isinstance(first, dict):
            raise ValueError("GENI first observation is not an object")
        for key, expected in {
                "first_qom_get_count": 49, "repeated_qom_get_count": 49,
                "device_mmio_delta_before_observations": 0,
                "any_memory_delta_before_observations": 0, "cont_delta_before_observations": 0,
                "first_world_includes_both_engines": True,
                "no_backend_consumption_or_output_observed": True,
                "ram_loaded_after_two_worlds_before_cont": True}.items():
            if not expected_json_value(first.get(key), expected):
                raise ValueError("GENI first observation boundary mismatch: " + key)
    for key in ("rejected_migrations", "corrupted_stream_rejections", "structural_stream_rejections"):
        for row in data[key]:
            if not isinstance(row, dict) or row.get("passed") is not True:
                raise ValueError("GENI rejection detail lacks a pass")
            for field in ("specific_failure_observed", "no_early_backend_output",
                          "no_destination_memory_commands", "no_cont_command"):
                if row.get(field) is not True:
                    raise ValueError("GENI rejection boundary mismatch: " + field)
            if row.get("accepted_after_state_repair") is not False:
                raise ValueError("GENI rejection accepted a repaired state")
            if key == "corrupted_stream_rejections" and (
                    not expected_json_value(row.get("changed_bits"), 1) or
                    row.get("original_stream_unchanged") is not True):
                raise ValueError("GENI corrupt stream is not a preserved one-bit negative")


# The reviewed 46 CPUFreq v3 check identities and their required order. A
# renamed, reordered or skipped gate can no longer pass on count and
# uniqueness alone. This table lives outside Case so historical plan
# fingerprints keep comparing exactly the fields they reviewed.
CPUFREQ_V3_CHECK_IDENTITIES = (
    # 17 ordinary component cases plus their per-case IRQ domain witness.
    "cold_reference_exposes_the_explicit_xo_table_with_a_zero_initial_counter",
    "all_forty_raw_rows_follow_the_explicit_profile_and_actual_dt_core_count",
    "production_lut_reading_stops_at_the_duplicate_row_and_preserves_units",
    "legal_perf_indices_change_real_clock_outputs_and_keep_domains_independent",
    "per_cpu_counters_keep_fraction_through_irregular_steps_and_repeated_reads",
    "perf_switches_settle_the_old_rate_and_preserve_the_fractional_cycle_phase",
    "changing_the_real_gcc_alternate_does_not_replace_the_selected_xo_source",
    "same_index_writes_do_not_reinitialize_count_or_discard_fraction",
    "raw_cycle_words_wrap_exactly_without_emulating_the_drivers_software_off_by_one",
    "stopped_virtual_time_ignores_wall_clock_and_mmio_read_traffic",
    "system_reset_restores_boot_selection_and_counter_epoch_with_an_external_witness",
    "invalid_perf_and_external_limit_values_fail_without_partial_state_changes",
    "read_only_registers_and_published_feedback_cannot_forge_lut_rate_or_cycles",
    "strict_narrow_and_unaligned_accesses_reject_each_chunk_and_wide_bus_accesses_split",
    "external_limits_use_raw_lvals_preserve_requested_rows_and_integrate_actual_rates",
    "limit_irq_latches_follow_literal_driver_poll_and_w1c_without_fake_rearming",
    "three_domains_keep_limit_state_requested_rows_and_irq_acknowledgments_independent",
    # 5 special component cases.
    "default_unknown_profile_rejects_every_modeled_word_and_host_limit_stimulus",
    "explicit_boot_selection_is_real_and_bad_profile_configuration_fails_realization",
    "paused_tcg_retains_normal_host_limit_inputs_without_executing_a_guest_cpu",
    "source_bounded_windows_preserve_unused_enable_aggregate_counter_and_legacy_holes",
    "all_three_domains_drive_the_actual_dt_gic_routes_without_irq_interception",
    # 8 migration/rejection/corruption checks inside the first 30.
    "v1_fractional_state_and_real_clock_restore_before_first_epss_mmio",
    "v1_exact_remaining_fraction_and_new_perf_selection_continue_at_new_epoch",
    "v1_latched_and_cleared_irqs_restore_with_actual_clock_before_first_epss_mmio",
    "v1_capped_fraction_irq_acknowledgment_and_new_limit_events_continue",
    "reference_to_unknown_profile_is_rejected",
    "unknown_to_reference_profile_is_rejected",
    "one_real_performance_index_field_corruption_is_rejected",
    "one_real_counter_fraction_field_corruption_is_rejected",
    # 3 ordinary DCVS checks plus 5 shared-DCVS migration/legacy checks.
    "unknown_dcvs_identity_refuses_mmio_and_qom_without_changing_reference_state",
    "explicit_shared_dcvs_word_is_read_only_reset_stable_and_sparse",
    "per_core_reserved_or_unenabled_dcvs_configuration_is_rejected",
    "v2_shared_dcvs_identity_restores_three_domains_without_changing_state",
    "derived_v1_unknown_dcvs_identity_restores_the_unchanged_prefix",
    "v2_shared_dcvs_to_unknown_is_rejected",
    "v2_unknown_dcvs_to_shared_is_rejected",
    "derived_v1_to_shared_dcvs_is_rejected",
    # 3 ordinary SO01 ROM checks plus 5 ROM migration/legacy checks.
    "explicit_mainline_opp_rom_has_three_four_row_tables_without_default_dcvs",
    "mainline_opp_rates_counters_limits_and_reset_follow_the_immutable_rom",
    "unsupported_or_unenabled_reference_rom_identity_fails_realization",
    "v2_so01_rom_identity_restores_rates_and_fractional_continuation",
    "derived_v1_so01_rom_identity_preserves_the_existing_identity_field",
    "v2_so01_to_xo01_rom_identity_is_rejected",
    "v2_xo01_to_so01_rom_identity_is_rejected",
    "derived_v1_so01_to_xo01_rom_identity_is_rejected",
)

# The three required DCVS identity rejections and both mismatch directions,
# as (name, vmstate_version, source_reference_dcvs_control,
# target_reference_dcvs_control) tuples.
DCVS_REJECTED_MIGRATIONS = (
    ("v2_shared_dcvs_to_unknown_is_rejected", 2, 0, 0xffffffffffffffff),
    ("v2_unknown_dcvs_to_shared_is_rejected", 2, 0xffffffffffffffff, 0),
    ("derived_v1_to_shared_dcvs_is_rejected", 1, 0xffffffffffffffff, 0),
)

# Cases whose check list is bound to an exact reviewed identity sequence.
BOUND_CHECK_IDENTITIES = {"cpufreq-hw-reference": CPUFREQ_V3_CHECK_IDENTITIES}


def judge_cpufreq_rom_details(case, data):
    """Check the producer's bounded ROM receipts, without reloading a stream."""
    if case.name != "cpufreq-hw-reference":
        return
    so01, xo01, unknown_dcvs = 0x534f3031, 0x584f3031, 0xffffffffffffffff
    device = "qcom-cpufreq-hw-epss"

    def fields(row, expected, location):
        if not isinstance(row, dict):
            raise ValueError(location + " must be an object")
        for key, value in expected.items():
            if not expected_json_value(row.get(key), value):
                raise ValueError(location + " has an invalid " + key)

    migrations = data.get("rom_migrations")
    if not isinstance(migrations, list) or len(migrations) != 2:
        raise ValueError("ROM receipts require v2 and derived-v1 migrations")
    for row, version, size, name in zip(migrations, (2, 1), (92, 84), (
            "v2_so01_rom_identity_restores_rates_and_fractional_continuation",
            "derived_v1_so01_rom_identity_preserves_the_existing_identity_field")):
        fields(row, {
            "name": name, "passed": True,
            "source_status": "completed", "target_status": "completed",
            "lut_identity": so01, "reference_dcvs_control": unknown_dcvs,
            "vmstate_version": version, "payload_bytes_per_domain": size,
            "domain_sections_verified": 3, "old_binary_executed": False,
            "same_rom_identity_observed": True, "continued_after_restore": True,
            "target_epss_mmio_before_first_observation": False,
            "stream_modified": version == 1,
        }, "ROM migration")
        sections = row.get("sections")
        if not isinstance(sections, list) or len(sections) != 3:
            raise ValueError("ROM migration requires all three domain sections")
        domains = set()
        for section in sections:
            if not isinstance(section, dict):
                raise ValueError("ROM section must be an object")
            domain = section.get("domain")
            if type(domain) is not int or domain not in (0, 1, 2) or domain in domains:
                raise ValueError("ROM section domain is invalid or duplicated")
            domains.add(domain)
            fields(section, {
                "instance_id": domain, "section_name": device,
                "section_version": version, "payload_bytes": size,
                "all_serialized_fields_verified": True,
                "runtime_matches_actual_source_qom": True,
                "input_clock_periods_match_actual_source_clock_objects": True,
            }, "ROM section")
            decoded = section.get("decoded_fields")
            fields(decoded, {"domain": domain, "lut_identity": so01},
                   "ROM decoded fields")
            if version == 2:
                fields(decoded, {"reference_dcvs_control": unknown_dcvs},
                       "ROM v2 decoded fields")
            elif "reference_dcvs_control" in decoded:
                raise ValueError("ROM v1 section still contains the DCVS identity")
        if version == 1:
            # This is the three removed payload tails, not the total file-size
            # delta: the derived stream also rewrites its VMDESC JSON.
            fields(row, {
                "derived_from_validated_v2_unknown_stream": True,
                "source_stream_modified": False,
                "section_versions_changed": 3, "vmdesc_devices_updated": 3,
                "other_descriptor_semantics_unchanged": True,
                "other_body_bytes_unchanged": True,
                "unknown_identity_tail_bytes_removed": 24,
            }, "ROM derived-v1 migration")

    rejected = data.get("rom_rejected_migrations")
    if not isinstance(rejected, list) or len(rejected) != 3:
        raise ValueError("ROM receipts require three ordered identity rejections")
    for row, (version, source, target, name) in zip(rejected, (
            (2, so01, xo01, "v2_so01_to_xo01_rom_identity_is_rejected"),
            (2, xo01, so01, "v2_xo01_to_so01_rom_identity_is_rejected"),
            (1, so01, xo01, "derived_v1_so01_to_xo01_rom_identity_is_rejected"))):
        fields(row, {
            "name": name, "passed": True, "vmstate_version": version,
            "source_lut_identity": source, "target_lut_identity": target,
            "reference_dcvs_control": unknown_dcvs,
            "source_status": "completed", "destination_exit": 1,
            "specific_load_failure_observed": True,
            "original_stream_unchanged": True, "old_binary_executed": False,
            "derived_compatibility_stream": version == 1,
            "request_sent": True, "device": device,
            "expected_diagnostic": f"{target:x} != {source:x}",
        }, "ROM identity rejection")

    # Every required mismatch direction must be present as its exact tuple;
    # identical rows with only distinct names cannot satisfy this gate.
    rejected_dcvs = data.get("dcvs_rejected_migrations")
    if not isinstance(rejected_dcvs, list):
        raise ValueError("DCVS receipts require three ordered identity rejections")
    observed = []
    for row in rejected_dcvs:
        if not isinstance(row, dict):
            raise ValueError("DCVS rejection must be an object")
        observed.append((
            row.get("name"), row.get("vmstate_version"),
            row.get("source_reference_dcvs_control"),
            row.get("target_reference_dcvs_control")))
    if observed != list(DCVS_REJECTED_MIGRATIONS):
        raise ValueError(
            "DCVS receipts require exactly the three reviewed ordered "
            "(name, vmstate_version, source_reference_dcvs_control, "
            "target_reference_dcvs_control) rejections")


def judge(case, stdout):
    if case.result == "exit":
        return {"verdict": "successful test process"}
    if case.result == "tap":
        text = stdout.read_text(errors="replace")
        passed = re.findall(r"^ok\s+[0-9]+\b.*$", text, re.MULTILINE)
        bad = re.search(r"^(not ok\b|Bail out!)", text, re.MULTILINE)
        skipped = any(re.search(r"#\s*(?:SKIP|TODO)\b", line, re.IGNORECASE)
                      for line in passed)
        identifiers = [int(re.match(r"ok\s+([0-9]+)", line)[1])
                       for line in passed]
        plans = re.findall(r"^1\.\.([0-9]+)(?:\s*#.*)?$", text, re.MULTILINE)
        valid_plan = (plans == [str(case.tap_count)] and
                      identifiers == list(range(1, case.tap_count + 1)))
        if bad or skipped or not valid_plan or len(passed) != case.tap_count:
            raise ValueError(
                f"TAP required plan 1..{case.tap_count} and unique ordered "
                f"passes with no skips/TODO; got {len(passed)}, "
                f"skipped={skipped}, failed={bool(bad)}, valid_plan={valid_plan}")
        return {"tap_passed": len(passed), "tap_skipped": False}
    path = stdout if case.result == "stdout" else Path(case.result)
    data = json.loads(path.read_text())
    if not isinstance(data, dict) or data.get(case.verdict) is not True:
        raise ValueError(f"Missing true JSON verdict {case.verdict!r}: {path}")
    checked_verdict_fields(data, "summary")
    details = {"verdict_field": case.verdict, "verdict": True}
    if case.expected_count is not None:
        checks = data.get(case.count_field)
        if not isinstance(checks, list) or len(checks) != case.expected_count:
            raise ValueError(
                f"{case.count_field} must contain {case.expected_count} entries")
        identities = [check_identity(check, f"{case.count_field}[{index}]",
                                     guest=case.count_field == "guest_checks",
                                     guest_errno=case.guest_errno)
                      for index, check in enumerate(checks)]
        if len(set(identities)) != len(identities):
            raise ValueError(f"Duplicate check identities in {case.count_field}")
        details["check_count"] = len(checks)
        bound = BOUND_CHECK_IDENTITIES.get(case.name)
        if bound is not None and identities != list(bound):
            raise ValueError(
                f"{case.count_field} must be exactly the reviewed "
                f"{len(bound)} check identities in order")
    for key, count in case.expected_lengths.items():
        value = data.get(key)
        if not isinstance(value, list) or len(value) != count:
            raise ValueError(f"{key} must contain {count} entries")
        details.setdefault("verified_lengths", {})[key] = len(value)
    for key, value in case.expected_values.items():
        if not expected_json_value(data.get(key), value):
            raise ValueError(f"Expected {key}={value!r}; got {data.get(key)!r}")
    judge_cpufreq_rom_details(case, data)
    judge_geni_hs_details(case, data)
    judge_qce_details(case, data)
    judge_spmi_debug_fuse_details(case, data)
    judge_geni_i2c_details(case, data)
    judge_npu_gdsc_pending_details(case, data)
    judge_ras_zero_records_details(case, data)
    return details


def run_case(case, destination, qemu):
    destination.mkdir()
    case.fixture.mkdir(parents=True)
    temporary = case.fixture / "tmp"
    temporary.mkdir()
    env = os.environ.copy()
    env.update(QTEST_QEMU_BINARY=str(qemu.resolve()), TMPDIR=str(temporary),
               PYTHONDONTWRITEBYTECODE="1",
               TB371FC_PUBLIC_SOURCE_CACHE=str(case.fixture.parent / "public-source-cache"))
    env.pop("PYTHONOPTIMIZE", None)
    stdout, stderr = destination / "stdout.log", destination / "stderr.log"
    report = {
        "name": case.name, "command": case.command, "started_utc": utc(),
        "timeout_seconds": case.timeout, "fixture": str(case.fixture),
        "environment": {key: env[key] for key in
                        ("QTEST_QEMU_BINARY", "TMPDIR", "PYTHONDONTWRITEBYTECODE",
                         "TB371FC_PUBLIC_SOURCE_CACHE")},
        "passed": False,
    }
    started = time.monotonic()
    proc = None
    try:
        with stdout.open("wb") as out, stderr.open("wb") as err:
            proc = subprocess.Popen(case.command, cwd=ROOT, env=env,
                                    stdout=out, stderr=err, start_new_session=True)
            try:
                proc.wait(timeout=case.timeout)
            except subprocess.TimeoutExpired:
                report["timed_out"] = True
                os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait(timeout=3)
            report["exit_code"] = proc.returncode
        if proc.returncode != 0 or report.get("timed_out"):
            raise RuntimeError(f"Gate exited {proc.returncode}")
        report["verified"] = judge(case, stdout)
        report["passed"] = True
    except Exception:
        report["error"] = traceback.format_exc()
    finally:
        if proc:
            # Terminate any descendants left behind by an interrupted runner.
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        try:
            preserve_fixture(case.fixture, destination / "fixtures")
        except Exception:
            report["passed"] = False
            report["artifact_error"] = traceback.format_exc()
    report["elapsed_seconds"] = round(time.monotonic() - started, 3)
    report["completed_utc"] = utc()
    report["log_sha256"] = {p.name: sha(p) for p in (stdout, stderr) if p.exists()}
    (destination / "case.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--build-dir", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--kernel", type=Path,
                        help="Public unpatched Image from build_smoke_kernel.sh")
    parser.add_argument("--suite", choices=("all", "components", "linux"),
                        default="all")
    parser.add_argument("--list", action="store_true",
                        help="Print the plan without executing gates")
    args = parser.parse_args()
    if not __debug__ or sys.version_info < (3, 11):
        parser.error("Use Python 3.11+ without -O")
    if args.list:
        for index, case in enumerate(plan(args, Path("/tmp/TB371FC-CI"))):
            print(f"{index:02d} {case.name}: " + " ".join(case.command))
        return 0
    if not args.qemu.is_file() or not args.build_dir.is_dir():
        parser.error("--qemu and --build-dir must identify an existing build")
    if args.suite in ("all", "linux") and (
            not args.kernel or not args.kernel.is_file()):
        parser.error("--kernel is required for the all/linux suite")
    kernel_receipt = None
    if args.suite in ("all", "linux"):
        receipt_path = args.kernel.parent / "build.json"
        try:
            kernel_receipt = json.loads(receipt_path.read_text())
            valid = (
                kernel_receipt["source_version"] == "6.12.114" and
                kernel_receipt["source_tar_sha256"] ==
                "7a8589912bd7a8adb07fed074283652cf482a35facef8954554654f0154b4af3" and
                kernel_receipt["patches_applied_by_script"] == [] and
                kernel_receipt["build_completed"] is True and
                kernel_receipt["image_sha256"] == sha(args.kernel))
        except (OSError, ValueError, KeyError):
            valid = False
        if not valid:
            parser.error("--kernel requires the matching public build_smoke_kernel.sh build.json")
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    runtime = Path(tempfile.mkdtemp(prefix="tbci-", dir="/tmp"))
    cases = plan(args, runtime)
    source = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    report = {
        "schema_version": 1, "suite": args.suite, "started_utc": utc(),
        "scope": "Public digital component and clean-Linux gates; no stock Android attestation",
        "private_inputs_used": False, "source_commit": source,
        "source_dirty": bool(subprocess.check_output(
            ["git", "status", "--porcelain"], cwd=ROOT, text=True)),
        "runner_sha256": sha(__file__), "qemu_sha256": sha(args.qemu),
        "qemu_version": subprocess.check_output(
            [str(args.qemu.resolve()), "--version"], text=True).strip(),
        "python": sys.version, "platform": platform.platform(),
        "runtime_fixtures_retained": str(runtime), "expected_gates": len(cases),
        "gates": [], "passed": False,
    }
    if args.kernel:
        report["kernel_sha256"] = sha(args.kernel)
        report["kernel_build_receipt"] = kernel_receipt
    report["c_test_binary_sha256"] = {
        Path(c.command[0]).name: sha(c.command[0])
        for c in cases if c.result == "tap" and Path(c.command[0]).is_file()
    }
    (out / "plan.json").write_text(json.dumps([
        {"name": c.name, "command": c.command, "result": c.result,
         "expected_count": c.expected_count, "tap_count": c.tap_count,
         "verdict": c.verdict, "count_field": c.count_field,
         "expected_values": c.expected_values,
         "expected_lengths": c.expected_lengths}
        for c in cases], indent=2) + "\n")
    started = time.monotonic()
    for index, case in enumerate(cases):
        print(f"[{index + 1}/{len(cases)}] {case.name}", flush=True)
        item = run_case(case, out / f"{index:02d}-{case.name}", args.qemu)
        report["gates"].append(item)
        print("PASS" if item["passed"] else "FAIL", case.name, flush=True)
        (out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    report["passed"] = (len(report["gates"]) == len(cases) and
                        all(g["passed"] for g in report["gates"]))
    report["passed_gates"] = sum(g["passed"] for g in report["gates"])
    report["completed_utc"] = utc()
    report["elapsed_seconds"] = round(time.monotonic() - started, 3)
    report["qemu_unchanged"] = sha(args.qemu) == report["qemu_sha256"]
    report["passed"] = report["passed"] and report["qemu_unchanged"]
    (out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    (out / "sha256.json").write_text(json.dumps({
        str(p.relative_to(out)): sha(p) for p in sorted(out.rglob("*"))
        if p.is_file() and p != out / "sha256.json"
    }, indent=2) + "\n")
    print(json.dumps({k: report[k] for k in
                      ("passed", "passed_gates", "expected_gates",
                       "elapsed_seconds", "qemu_unchanged")}, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
