#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Actual GCC MMIO/Clock/GPIO and migration tests against a compiled QEMU.

The machine must instantiate /machine/gcc at 0x100000, with 19.2 MHz xo
and 32 kHz sleep inputs. Tests without -kernel use cold GCC defaults.
Logs are retained. No tablet access, no mocked register implementation.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import traceback

from test_geni_uart import Rig, connect_unix
from test_geni_migration import wait_migration

if not __debug__:
    raise SystemExit('Run these checks without Python -O.')

LOCK, ACTIVE, ACK = 1 << 31, 1 << 30, 1 << 29
FSM, UPDATE, RESET_N, OUTCTRL = 1 << 20, 1 << 22, 4, 1
OFF, ROOT, BUSY = 1 << 31, 2, 1
UART_CMD, UART_CBCR, VOTE = 0x1e4d0, 0x1e4cc, 0x52010
UART_CFG = (6 << 8) | (2 << 12) | 1
PERIOD_UNIT = 1_000_000_000 << 32
RETAIN_FF = 1 << 11  # Pinned Kona gdsc-regulator.c GDSCR request field.
# (GCC-relative GDSCR, existing power GPIO index), independently pinned below.
RETAIN_FF_DOMAINS = ((0x6b004, 0), (0x8d004, 1), (0x6004, 2),
                     (0x77004, 4), (0xf004, 5), (0x10004, 6))


# Independently transcribed from pinned Kona branch declarations. HW_CTL
# aliases use bit 1 of the same word; they do not add another MMIO register.
UFS_CBCR_FLAGS = (1 << 12) | (1 << 13) | (1 << 14)
UFS_CBCRS = tuple(
    (base + offset, low_mask,
     ('gcc_aggre_ufs_' + kind + '_axi_clk') if suffix == 'aggre' else
     ('gcc_ufs_' + kind + '_' + suffix + '_clk'))
    for kind, base in (('card', 0x75000), ('phy', 0x77000))
    for offset, low_mask, suffix in (
        (0x10, 3, 'axi'), (0x18, 3, 'ahb'), (0x1c, 1, 'tx_symbol_0'),
        (0x20, 1, 'rx_symbol_0'), (0x5c, 3, 'unipro_core'),
        (0x64, 3, 'ice_core'), (0x9c, 3, 'phy_aux'),
        (0xb8, 1, 'rx_symbol_1'), (0xcc, 3, 'aggre'))
) + ((0x8c000, 1, 'gcc_ufs_1x_clkref_en'),)


# Fixed source-bound CBCR matrix: offset, existing low request mask, output,
# enable register/mask and existing status mask. The nine-input generation gate
# independently verifies every owner/ops callback; these tests exercise MMIO.
REGISTERED_CBCRS = (
    (0x6010, 0x0, 'gcc_pcie_2_slv_q2a_axi_clk', 0x52010, 0x400, 0xf0000000),
    (0x6014, 0x2, 'gcc_pcie_2_slv_axi_clk', 0x52010, 0x800, 0xf0000000),
    (0x601c, 0x0, 'gcc_pcie_2_mstr_axi_clk', 0x52010, 0x1000, 0xf0000000),
    (0x6024, 0x2, 'gcc_pcie_2_cfg_ahb_clk', 0x52010, 0x2000, 0xf0000000),
    (0x6028, 0x0, 'gcc_pcie_2_aux_clk', 0x52010, 0x4000, 0xf0000000),
    (0x602c, 0x0, 'gcc_pcie_2_pipe_clk', 0x52010, 0x8000, 0xf0000000),
    (0xb004, 0x1, 'gcc_video_ahb_clk', 0xb004, 0x1, 0x0),
    (0xb008, 0x1, 'gcc_camera_ahb_clk', 0xb008, 0x1, 0x0),
    (0xb00c, 0x1, 'gcc_disp_ahb_clk', 0xb00c, 0x1, 0x0),
    (0xb010, 0x3, 'gcc_qmip_video_cvp_ahb_clk', 0xb010, 0x1, 0xf0000000),
    (0xb014, 0x3, 'gcc_qmip_video_vcodec_ahb_clk', 0xb014, 0x1, 0xf0000000),
    (0xb018, 0x3, 'gcc_qmip_camera_nrt_ahb_clk', 0xb018, 0x1, 0xf0000000),
    (0xb01c, 0x3, 'gcc_qmip_camera_rt_ahb_clk', 0xb01c, 0x1, 0xf0000000),
    (0xb020, 0x3, 'gcc_qmip_disp_ahb_clk', 0xb020, 0x1, 0xf0000000),
    (0xb024, 0x5, 'gcc_video_axi0_clk', 0xb024, 0x1, 0xf0000000),
    (0xb028, 0x5, 'gcc_video_axi1_clk', 0xb028, 0x1, 0xf0000000),
    (0xb02c, 0x1, 'gcc_camera_hf_axi_clk', 0xb02c, 0x1, 0xf0000000),
    (0xb030, 0x1, 'gcc_camera_sf_axi_clk', 0xb030, 0x1, 0xf0000000),
    (0xb034, 0x1, 'gcc_disp_hf_axi_clk', 0xb034, 0x1, 0xf0000000),
    (0xb038, 0x1, 'gcc_disp_sf_axi_clk', 0xb038, 0x1, 0xf0000000),
    (0xb03c, 0x1, 'gcc_video_xo_clk', 0xb03c, 0x1, 0xf0000000),
    (0xb040, 0x1, 'gcc_camera_xo_clk', 0xb040, 0x1, 0xf0000000),
    (0xb044, 0x1, 'gcc_disp_xo_clk', 0xb044, 0x1, 0xf0000000),
    (0xf010, 0x1, 'gcc_usb30_prim_master_clk', 0xf010, 0x1, 0xf0000000),
    (0xf018, 0x1, 'gcc_usb30_prim_sleep_clk', 0xf018, 0x1, 0xf0000000),
    (0xf01c, 0x1, 'gcc_usb30_prim_mock_utmi_clk', 0xf01c, 0x1, 0xf0000000),
    (0xf054, 0x1, 'gcc_usb3_prim_phy_aux_clk', 0xf054, 0x1, 0xf0000000),
    (0xf058, 0x1, 'gcc_usb3_prim_phy_com_aux_clk', 0xf058, 0x1, 0xf0000000),
    (0xf05c, 0x1, 'gcc_usb3_prim_phy_pipe_clk', 0xf05c, 0x1, 0xf0000000),
    (0xf07c, 0x1, 'gcc_cfg_noc_usb3_prim_axi_clk', 0xf07c, 0x1, 0xf0000000),
    (0xf080, 0x1, 'gcc_aggre_usb3_prim_axi_clk', 0xf080, 0x1, 0xf0000000),
    (0x10010, 0x1, 'gcc_usb30_sec_master_clk', 0x10010, 0x1, 0xf0000000),
    (0x10018, 0x1, 'gcc_usb30_sec_sleep_clk', 0x10018, 0x1, 0xf0000000),
    (0x1001c, 0x1, 'gcc_usb30_sec_mock_utmi_clk', 0x1001c, 0x1, 0xf0000000),
    (0x10054, 0x1, 'gcc_usb3_sec_phy_aux_clk', 0x10054, 0x1, 0xf0000000),
    (0x10058, 0x1, 'gcc_usb3_sec_phy_com_aux_clk', 0x10058, 0x1, 0xf0000000),
    (0x1005c, 0x1, 'gcc_usb3_sec_phy_pipe_clk', 0x1005c, 0x1, 0xf0000000),
    (0x1007c, 0x1, 'gcc_cfg_noc_usb3_sec_axi_clk', 0x1007c, 0x1, 0xf0000000),
    (0x10080, 0x1, 'gcc_aggre_usb3_sec_axi_clk', 0x10080, 0x1, 0xf0000000),
    (0x14004, 0x1, 'gcc_sdcc2_apps_clk', 0x14004, 0x1, 0xf0000000),
    (0x14008, 0x1, 'gcc_sdcc2_ahb_clk', 0x14008, 0x1, 0xf0000000),
    (0x16004, 0x1, 'gcc_sdcc4_apps_clk', 0x16004, 0x1, 0xf0000000),
    (0x16008, 0x1, 'gcc_sdcc4_ahb_clk', 0x16008, 0x1, 0xf0000000),
    (0x17004, 0x0, 'gcc_qupv3_wrap_0_m_ahb_clk', 0x52008, 0x40, 0xf0000000),
    (0x17008, 0x2, 'gcc_qupv3_wrap_0_s_ahb_clk', 0x52008, 0x80, 0xf0000000),
    (0x1700c, 0x0, 'gcc_qupv3_wrap0_s0_clk', 0x52008, 0x400, 0xf0000000),
    (0x1713c, 0x0, 'gcc_qupv3_wrap0_s1_clk', 0x52008, 0x800, 0xf0000000),
    (0x1726c, 0x0, 'gcc_qupv3_wrap0_s2_clk', 0x52008, 0x1000, 0xf0000000),
    (0x1739c, 0x0, 'gcc_qupv3_wrap0_s3_clk', 0x52008, 0x2000, 0xf0000000),
    (0x174cc, 0x0, 'gcc_qupv3_wrap0_s4_clk', 0x52008, 0x4000, 0xf0000000),
    (0x175fc, 0x0, 'gcc_qupv3_wrap0_s5_clk', 0x52008, 0x8000, 0xf0000000),
    (0x1772c, 0x0, 'gcc_qupv3_wrap0_s6_clk', 0x52008, 0x10000, 0xf0000000),
    (0x1785c, 0x0, 'gcc_qupv3_wrap0_s7_clk', 0x52008, 0x20000, 0xf0000000),
    (0x18004, 0x0, 'gcc_qupv3_wrap_1_m_ahb_clk', 0x52008, 0x100000, 0xf0000000),
    (0x18008, 0x2, 'gcc_qupv3_wrap_1_s_ahb_clk', 0x52008, 0x200000, 0xf0000000),
    (0x1800c, 0x0, 'gcc_qupv3_wrap1_s0_clk', 0x52008, 0x400000, 0xf0000000),
    (0x1813c, 0x0, 'gcc_qupv3_wrap1_s1_clk', 0x52008, 0x800000, 0xf0000000),
    (0x1826c, 0x0, 'gcc_qupv3_wrap1_s2_clk', 0x52008, 0x1000000, 0xf0000000),
    (0x1839c, 0x0, 'gcc_qupv3_wrap1_s3_clk', 0x52008, 0x2000000, 0xf0000000),
    (0x184cc, 0x0, 'gcc_qupv3_wrap1_s4_clk', 0x52008, 0x4000000, 0xf0000000),
    (0x185fc, 0x0, 'gcc_qupv3_wrap1_s5_clk', 0x52008, 0x8000000, 0xf0000000),
    (0x1e004, 0x0, 'gcc_qupv3_wrap_2_m_ahb_clk', 0x52010, 0x4, 0xf0000000),
    (0x1e008, 0x2, 'gcc_qupv3_wrap_2_s_ahb_clk', 0x52010, 0x2, 0xf0000000),
    (0x1e00c, 0x0, 'gcc_qupv3_wrap2_s0_clk', 0x52010, 0x10, 0xf0000000),
    (0x1e13c, 0x0, 'gcc_qupv3_wrap2_s1_clk', 0x52010, 0x20, 0xf0000000),
    (0x1e26c, 0x0, 'gcc_qupv3_wrap2_s2_clk', 0x52010, 0x40, 0xf0000000),
    (0x1e39c, 0x0, 'gcc_qupv3_wrap2_s3_clk', 0x52010, 0x80, 0xf0000000),
    (0x1e4cc, 0x0, 'gcc_qupv3_wrap2_s4_clk', 0x52010, 0x100, 0xf0000000),
    (0x1e5fc, 0x0, 'gcc_qupv3_wrap2_s5_clk', 0x52010, 0x200, 0xf0000000),
    (0x23000, 0x0, 'gcc_qupv3_wrap0_core_clk', 0x52008, 0x100, 0xf0000000),
    (0x23008, 0x0, 'gcc_qupv3_wrap0_core_2x_clk', 0x52008, 0x200, 0xf0000000),
    (0x23138, 0x0, 'gcc_qupv3_wrap1_core_clk', 0x52008, 0x80000, 0xf0000000),
    (0x23140, 0x0, 'gcc_qupv3_wrap1_core_2x_clk', 0x52008, 0x40000, 0xf0000000),
    (0x23270, 0x0, 'gcc_qupv3_wrap2_core_clk', 0x52010, 0x1, 0xf0000000),
    (0x23278, 0x0, 'gcc_qupv3_wrap2_core_2x_clk', 0x52010, 0x8, 0xf0000000),
    (0x33004, 0x3, 'gcc_pdm_ahb_clk', 0x33004, 0x1, 0xf0000000),
    (0x33008, 0x1, 'gcc_pdm_xo4_clk', 0x33008, 0x1, 0xf0000000),
    (0x3300c, 0x1, 'gcc_pdm2_clk', 0x3300c, 0x1, 0xf0000000),
    (0x34004, 0x0, 'gcc_prng_ahb_clk', 0x52000, 0x2000, 0xf0000000),
    (0x36004, 0x1, 'gcc_tsif_ahb_clk', 0x36004, 0x1, 0xf0000000),
    (0x36008, 0x1, 'gcc_tsif_ref_clk', 0x36008, 0x1, 0xf0000000),
    (0x3600c, 0x1, 'gcc_tsif_inactivity_timers_clk', 0x3600c, 0x1, 0xf0000000),
    (0x38004, 0x2, 'gcc_boot_rom_ahb_clk', 0x52000, 0x400, 0xf0000000),
    (0x48000, 0x0, 'gcc_cpuss_ahb_clk', 0x52000, 0x200000, 0xf0000000),
    (0x48004, 0x1, 'gcc_cpuss_rbcpr_clk', 0x48004, 0x1, 0xf0000000),
    (0x4818c, 0x1, 'gcc_cpuss_dvm_bus_clk', 0x4818c, 0x1, 0x0),
    (0x48198, 0x0, 'gcc_sys_noc_cpuss_ahb_clk', 0x52000, 0x1, 0xf0000000),
    (0x4d004, 0x3, 'gcc_npu_cfg_ahb_clk', 0x4d004, 0x1, 0xf0000000),
    (0x4d008, 0x1, 'gcc_npu_axi_clk', 0x4d008, 0x1, 0xf0000000),
    (0x4d00c, 0x1, 'gcc_npu_dma_clk', 0x4d00c, 0x1, 0xf0000000),
    (0x64000, 0x1, 'gcc_gp1_clk', 0x64000, 0x1, 0xf0000000),
    (0x65000, 0x1, 'gcc_gp2_clk', 0x65000, 0x1, 0xf0000000),
    (0x66000, 0x1, 'gcc_gp3_clk', 0x66000, 0x1, 0xf0000000),
    (0x6b010, 0x0, 'gcc_pcie_0_slv_q2a_axi_clk', 0x52008, 0x20, 0xf0000000),
    (0x6b014, 0x2, 'gcc_pcie_0_slv_axi_clk', 0x52008, 0x1, 0xf0000000),
    (0x6b01c, 0x0, 'gcc_pcie_0_mstr_axi_clk', 0x52008, 0x2, 0xf0000000),
    (0x6b024, 0x2, 'gcc_pcie_0_cfg_ahb_clk', 0x52008, 0x4, 0xf0000000),
    (0x6b028, 0x0, 'gcc_pcie_0_aux_clk', 0x52008, 0x8, 0xf0000000),
    (0x6b02c, 0x0, 'gcc_pcie_0_pipe_clk', 0x52008, 0x10, 0xf0000000),
    (0x6f004, 0x1, 'gcc_pcie_phy_aux_clk', 0x6f004, 0x1, 0xf0000000),
    (0x6f02c, 0x1, 'gcc_pcie0_phy_refgen_clk', 0x6f02c, 0x1, 0xf0000000),
    (0x6f030, 0x1, 'gcc_pcie1_phy_refgen_clk', 0x6f030, 0x1, 0xf0000000),
    (0x6f034, 0x1, 'gcc_pcie2_phy_refgen_clk', 0x6f034, 0x1, 0xf0000000),
    (0x71004, 0x1, 'gcc_gpu_cfg_ahb_clk', 0x71004, 0x1, 0x0),
    (0x7100c, 0x1, 'gcc_gpu_memnoc_gfx_clk', 0x7100c, 0x1, 0xf0000000),
    (0x71018, 0x1, 'gcc_gpu_snoc_dvm_gfx_clk', 0x71018, 0x1, 0xf0000000),
    (0x71154, 0x1, 'gcc_ddrss_gpu_axi_clk', 0x71154, 0x1, 0xf0000000),
    (0x73004, 0x1, 'gcc_npu_bwmon_cfg_ahb_clk', 0x73004, 0x1, 0xf0000000),
    (0x73008, 0x1, 'gcc_npu_bwmon_axi_clk', 0x73008, 0x1, 0xf0000000),
    (0x75010, 0x3, 'gcc_ufs_card_axi_clk', 0x75010, 0x1, 0xf0000000),
    (0x75018, 0x3, 'gcc_ufs_card_ahb_clk', 0x75018, 0x1, 0xf0000000),
    (0x7501c, 0x1, 'gcc_ufs_card_tx_symbol_0_clk', 0x7501c, 0x1, 0xf0000000),
    (0x75020, 0x1, 'gcc_ufs_card_rx_symbol_0_clk', 0x75020, 0x1, 0xf0000000),
    (0x7505c, 0x3, 'gcc_ufs_card_unipro_core_clk', 0x7505c, 0x1, 0xf0000000),
    (0x75064, 0x3, 'gcc_ufs_card_ice_core_clk', 0x75064, 0x1, 0xf0000000),
    (0x7509c, 0x3, 'gcc_ufs_card_phy_aux_clk', 0x7509c, 0x1, 0xf0000000),
    (0x750b8, 0x1, 'gcc_ufs_card_rx_symbol_1_clk', 0x750b8, 0x1, 0xf0000000),
    (0x750cc, 0x3, 'gcc_aggre_ufs_card_axi_clk', 0x750cc, 0x1, 0xf0000000),
    (0x77010, 0x3, 'gcc_ufs_phy_axi_clk', 0x77010, 0x1, 0xf0000000),
    (0x77018, 0x3, 'gcc_ufs_phy_ahb_clk', 0x77018, 0x1, 0xf0000000),
    (0x7701c, 0x1, 'gcc_ufs_phy_tx_symbol_0_clk', 0x7701c, 0x1, 0xf0000000),
    (0x77020, 0x1, 'gcc_ufs_phy_rx_symbol_0_clk', 0x77020, 0x1, 0xf0000000),
    (0x7705c, 0x3, 'gcc_ufs_phy_unipro_core_clk', 0x7705c, 0x1, 0xf0000000),
    (0x77064, 0x3, 'gcc_ufs_phy_ice_core_clk', 0x77064, 0x1, 0xf0000000),
    (0x7709c, 0x3, 'gcc_ufs_phy_phy_aux_clk', 0x7709c, 0x1, 0xf0000000),
    (0x770b8, 0x1, 'gcc_ufs_phy_rx_symbol_1_clk', 0x770b8, 0x1, 0xf0000000),
    (0x770cc, 0x3, 'gcc_aggre_ufs_phy_axi_clk', 0x770cc, 0x1, 0xf0000000),
    (0x8c000, 0x1, 'gcc_ufs_1x_clkref_en', 0x8c000, 0x1, 0xf0000000),
    (0x8c004, 0x1, 'gcc_pcie_wifi_clkref_en', 0x8c004, 0x1, 0xf0000000),
    (0x8c008, 0x1, 'gcc_pcie_wigig_clkref_en', 0x8c008, 0x1, 0xf0000000),
    (0x8c00c, 0x1, 'gcc_pcie_mdm_clkref_en', 0x8c00c, 0x1, 0xf0000000),
    (0x8c010, 0x1, 'gcc_usb3_sec_clkref_en', 0x8c010, 0x1, 0xf0000000),
    (0x8c014, 0x1, 'gcc_gpu_iref_en', 0x8c014, 0x1, 0xf0000000),
    (0x8d010, 0x0, 'gcc_pcie_1_slv_q2a_axi_clk', 0x52000, 0x2000000, 0xf0000000),
    (0x8d014, 0x2, 'gcc_pcie_1_slv_axi_clk', 0x52000, 0x4000000, 0xf0000000),
    (0x8d01c, 0x0, 'gcc_pcie_1_mstr_axi_clk', 0x52000, 0x8000000, 0xf0000000),
    (0x8d024, 0x2, 'gcc_pcie_1_cfg_ahb_clk', 0x52000, 0x10000000, 0xf0000000),
    (0x8d028, 0x0, 'gcc_pcie_1_aux_clk', 0x52000, 0x20000000, 0xf0000000),
    (0x8d02c, 0x0, 'gcc_pcie_1_pipe_clk', 0x52000, 0x40000000, 0xf0000000),
    (0x8d058, 0x1, 'gcc_ddrss_pcie_sf_tbu_clk', 0x8d058, 0x1, 0xf0000000),
    (0x9000c, 0x1, 'gcc_aggre_noc_pcie_tbu_clk', 0x9000c, 0x1, 0xf0000000),
)


class GccRig(Rig):
    def __init__(self, args, directory, incoming=False, intercept='reset'):
        self.args = args
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.log_path = self.directory / 'qemu.stderr'
        self.log = self.log_path.open('wb')
        command = [args.qemu, '-machine', args.machine, '-accel', 'qtest',
                   '-m', '128M', '-display', 'none', '-monitor', 'none',
                   '-serial', 'null', '-S', '-d', 'unimp,guest_errors',
                   '-qtest', f'unix:{directory}/qtest,server=on,wait=off',
                   '-qtest-log', '/dev/null',
                   '-qmp', f'unix:{directory}/qmp,server=on,wait=off']
        if incoming:
            command.extend(['-incoming', 'defer'])
        self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                        stdout=subprocess.DEVNULL, stderr=self.log)
        self.connections = []
        try:
            self.qtest = connect_unix(self.directory / 'qtest', self.process)
            self.connections.append(self.qtest)
            self.qfile = self.qtest.makefile('rwb', buffering=0)
            self.qmp = connect_unix(self.directory / 'qmp', self.process)
            self.connections.append(self.qmp)
            self.qmpfile = self.qmp.makefile('rwb', buffering=0)
            self.events = []
            self.irq = {i: False for i in range(200)}
            greeting = json.loads(self.qmpfile.readline())
            assert 'QMP' in greeting, greeting
            self.monitor('qmp_capabilities')
            self.command(f'irq_intercept_out {args.qom_path} {intercept}')
            self.last_clock = 0
            # QTest CPUs execute no guest instructions, but virtual timers
            # need the VM event loop enabled. -S alone disables their dispatch.
            if not incoming:
                self.monitor('cont')
        except BaseException:
            self.close()
            raise

    def step(self, ns):
        self.last_clock = int(self.command(f'clock_step {ns}')[0], 0)
        return self.last_clock

    def period(self, name):
        return self.monitor('qom-get', {'path': self.args.qom_path + '/' + name,
                                       'property': 'qtest-clock-period'})

    def expect_hz(self, name, hz):
        expected = PERIOD_UNIT // hz if hz else 0
        actual = self.period(name)
        assert actual == expected, (name, hz, expected, actual)

    def gpio(self, name, number, level):
        self.command(f'set_irq_in {self.args.qom_path} {name} {number} {int(level)}')

    def expect_line(self, number, level):
        self.read(0x52018)  # Drain the QTest stream before checking async GPIOs.
        assert self.irq[number] == level, (number, self.irq, level)

    def reset(self):
        self.monitor('system_reset')
        self.wait_for(lambda: self.read(4) == 0 and self.read(0x52018) == 0,
                      'cold GCC reset')


def pll(r, base=0, vote=1, multiplier=31, alpha=0x4000, wait=True):
    r.write(base + 4, multiplier)
    r.write(base + 0x40, alpha)
    r.write(base + 0xc, 0x107)
    r.write(base, FSM | RESET_N)
    r.write(0x52018, r.read(0x52018) | vote)
    if wait:
        r.step(5000)
        assert r.read(base) & (LOCK | ACTIVE) == LOCK | ACTIVE


def uart_config(r, numerator=384, wait=True):
    r.write(UART_CMD + 4, UART_CFG)
    r.write(UART_CMD + 8, numerator)
    r.write(UART_CMD + 12, (~(15625 - numerator)) & 0xffff)
    r.write(UART_CMD + 16, (~15625) & 0xffff)
    r.write(UART_CMD, ROOT | BUSY)
    if wait:
        r.step(1000)
        assert not r.read(UART_CMD) & BUSY


def cold_defaults(r):
    assert r.read(0) == r.read(4) == r.read(0x52018) == 0
    assert r.read(UART_CBCR) & OFF
    for offset, _ in RETAIN_FF_DOMAINS:
        assert r.read(offset) == 1
    assert r.read(0x77000) == 0
    r.expect_hz('xo', 19_200_000)
    r.expect_hz('sleep', 32_000)
    r.expect_hz('gpll0', 0)
    r.expect_hz('gcc_qupv3_wrap2_s4_clk', 0)


def invalid_pll_does_not_lock(r):
    r.write(0, FSM | RESET_N | UPDATE)
    r.write(0x52018, 1)
    for multiplier in (0, 1, 0xffff):
        r.write(4, multiplier)
        r.step(20_000)
        assert not r.read(0) & (LOCK | ACTIVE | ACK)
        r.expect_hz('gpll0', 0)


def pll_vote_lock_and_stop(r):
    pll(r, wait=False)
    assert not r.read(0) & LOCK
    r.step(4999)
    assert not r.read(0) & LOCK
    r.step(1)
    assert r.read(0) & (LOCK | ACTIVE) == LOCK | ACTIVE
    r.expect_hz('gpll0', 600_000_000)
    r.expect_hz('gpll0_out_even', 300_000_000)
    assert r.read(0x38) == 1
    r.gpio('remote-vote', 0, True)
    r.write(0x52018, 0)
    assert r.read(0) & (LOCK | ACTIVE) == LOCK | ACTIVE
    r.expect_hz('gpll0', 600_000_000)
    r.gpio('remote-vote', 0, False)
    assert not r.read(0) & (LOCK | ACTIVE)
    r.expect_hz('gpll0', 0)


def pll_manual_output_gate(r):
    r.write(4, 31)
    r.write(0x40, 0x4000)
    r.write(0, RESET_N)
    r.write(0x38, 1)
    r.step(5000)
    assert r.read(0) & LOCK
    assert not r.read(0) & ACTIVE
    r.expect_hz('gpll0', 0)
    r.write(0xc, 7)
    r.write(0, RESET_N | OUTCTRL)
    r.expect_hz('gpll0', 600_000_000)
    r.write(0, RESET_N)
    r.expect_hz('gpll0', 0)
    assert r.read(0) & LOCK
    r.write(0x38, 0)
    assert not r.read(0) & LOCK


def pll_shadow_and_latch(r):
    pll(r)
    r.write(4, 32)
    r.expect_hz('gpll0', 600_000_000)
    r.write(0, FSM | RESET_N | UPDATE)
    r.step(999)
    assert not r.read(0) & ACK
    r.expect_hz('gpll0', 600_000_000)
    r.step(1)
    assert r.read(0) & ACK
    r.expect_hz('gpll0', 619_200_000)
    r.write(0, FSM | RESET_N)
    assert not r.read(0) & ACK
    r.write(4, 0)
    r.write(0, FSM | RESET_N | UPDATE)
    r.step(10_000)
    assert not r.read(0) & ACK
    r.expect_hz('gpll0', 619_200_000)


def pll_disabled_latch(r):
    r.write(4, 31)
    r.write(0x40, 0x4000)
    r.write(0, RESET_N | UPDATE)
    r.step(999)
    assert not r.read(0) & ACK
    r.step(1)
    assert r.read(0) & ACK
    assert not r.read(0) & LOCK
    r.expect_hz('gpll0', 0)
    r.write(0, RESET_N)
    assert not r.read(0) & ACK


def independent_pll_vote_bits(r):
    pll(r)
    pll(r, base=0x76000, vote=1 << 4, multiplier=40, alpha=0)
    pll(r, base=0x1c000, vote=1 << 9, multiplier=50, alpha=0)
    r.expect_hz('gpll0', 600_000_000)
    r.expect_hz('gpll4', 768_000_000)
    r.expect_hz('gpll9', 960_000_000)
    r.write(0x52018, (1 << 9) | 1)
    r.expect_hz('gpll4', 0)
    r.expect_hz('gpll9', 960_000_000)
    r.expect_hz('gpll0', 600_000_000)


def rcg_exact_fraction_and_shadow(r):
    pll(r)
    uart_config(r, wait=False)
    assert r.read(UART_CMD) & BUSY
    r.step(999)
    assert r.read(UART_CMD) & BUSY
    r.step(1)
    assert not r.read(UART_CMD) & (OFF | BUSY)
    r.expect_hz('gcc_qupv3_wrap2_s4_clk_src', 7_372_800)
    r.expect_hz('gcc_qupv3_wrap2_s4_clk', 0)
    r.write(VOTE, 1 << 8)
    assert not r.read(UART_CBCR) & OFF
    r.expect_hz('gcc_qupv3_wrap2_s4_clk', 7_372_800)
    r.write(UART_CMD + 8, 768)
    r.write(UART_CMD + 12, (~(15625 - 768)) & 0xffff)
    r.expect_hz('gcc_qupv3_wrap2_s4_clk', 7_372_800)
    assert r.read(UART_CMD) & ((1 << 5) | (1 << 6))
    r.write(UART_CMD, ROOT | BUSY)
    r.step(1000)
    r.expect_hz('gcc_qupv3_wrap2_s4_clk', 14_745_600)
    assert not r.read(UART_CMD) & 0xf1


def invalid_rcg_keeps_previous_active_config(r):
    pll(r)
    uart_config(r)
    r.write(VOTE, 1 << 8)
    r.write(UART_CMD + 4, (7 << 8) | 1)
    r.write(UART_CMD, ROOT | BUSY)
    r.step(10_000)
    assert r.read(UART_CMD) & BUSY
    r.expect_hz('gcc_qupv3_wrap2_s4_clk', 7_372_800)
    r.write(UART_CMD + 4, UART_CFG)
    r.step(1000)
    assert not r.read(UART_CMD) & BUSY


def invalid_fraction_does_not_ack(r):
    pll(r)
    uart_config(r)
    r.write(VOTE, 1 << 8)
    r.write(UART_CMD + 8, 0)
    r.write(UART_CMD, ROOT | BUSY)
    r.step(10_000)
    assert r.read(UART_CMD) & BUSY
    r.expect_hz('gcc_qupv3_wrap2_s4_clk', 7_372_800)
    r.write(UART_CMD + 8, 384)
    r.step(1000)
    assert not r.read(UART_CMD) & BUSY
    r.write(UART_CMD + 16, 0)
    r.write(UART_CMD, ROOT | BUSY)
    r.step(10_000)
    assert r.read(UART_CMD) & BUSY
    r.expect_hz('gcc_qupv3_wrap2_s4_clk', 7_372_800)
    r.write(UART_CMD + 16, (~15625) & 0xffff)
    r.step(1000)
    assert not r.read(UART_CMD) & BUSY


def stopped_parent_keeps_requested_branch_off(r):
    uart_config(r)
    r.write(VOTE, 1 << 8)
    assert r.read(UART_CMD) & OFF
    assert r.read(UART_CBCR) & OFF
    r.expect_hz('gcc_qupv3_wrap2_s4_clk', 0)
    pll(r)
    assert not r.read(UART_CBCR) & OFF
    r.expect_hz('gcc_qupv3_wrap2_s4_clk', 7_372_800)
    r.write(0x52018, 0)
    assert r.read(UART_CBCR) & OFF


def shared_votes_and_remote_voter(r):
    pll(r)
    uart_config(r)
    r.write(VOTE, 1 << 8)
    r.write(VOTE, r.read(VOTE) | (1 << 9))
    assert r.read(VOTE) == (1 << 8) | (1 << 9)
    r.write(VOTE, r.read(VOTE) & ~(1 << 8))
    r.expect_hz('gcc_qupv3_wrap2_s4_clk', 0)
    r.expect_hz('gcc_qupv3_wrap2_s5_clk', 19_200_000)
    r.gpio('remote-vote', 127, True)
    r.expect_hz('gcc_qupv3_wrap2_s4_clk', 7_372_800)
    assert r.read(VOTE) == 1 << 9
    r.gpio('remote-vote', 127, False)
    r.expect_hz('gcc_qupv3_wrap2_s4_clk', 0)


def hwcg_consumer_request(r):
    r.write(0x77010, 1)
    r.expect_hz('gcc_ufs_phy_axi_clk', 19_200_000)
    r.write(0x77010, 3)
    assert r.read(0x77010) & OFF
    r.gpio('hw-request', 162, True)
    assert not r.read(0x77010) & OFF
    r.expect_hz('gcc_ufs_phy_axi_clk', 19_200_000)
    r.gpio('hw-request', 162, False)
    r.expect_hz('gcc_ufs_phy_axi_clk', 0)


def absent_external_parent_is_not_success(r):
    name = 'gcc_ufs_phy_rx_symbol_0_clk'
    r.expect_hz(name + '_parent', 0)
    r.write(0x77020, 1)
    assert r.read(0x77020) & OFF
    r.expect_hz(name, 0)
    r.expect_line(168, False)


def gpu_fabric_gate_status_without_modeled_rate(r):
    clocks = ((37, 0x7100c, 'gcc_gpu_memnoc_gfx_clk'),
              (38, 0x71018, 'gcc_gpu_snoc_dvm_gfx_clk'))
    for number, offset, name in clocks:
        other = clocks[1 if number == 37 else 0][1]
        r.expect_hz(name + '_parent', 0)
        r.expect_hz(name, 0)
        assert r.read(offset) == OFF
        r.expect_line(number, False)
        r.write(offset, 1)
        assert r.read(offset) == 1
        r.expect_line(number, True)
        assert r.read(other) == OFF
        r.expect_hz(name, 0)
        r.write(offset, 0)
        assert r.read(offset) == OFF
        r.expect_line(number, False)

        # The existing remote vote affects gate state, not numeric rate.
        r.gpio('remote-vote', number, True)
        assert r.read(offset) == 0
        r.expect_line(number, True)
        r.write(offset, 1)
        assert r.read(offset) == 1
        r.expect_line(number, True)
        r.write(offset, 0)
        assert r.read(offset) == 0
        r.expect_line(number, True)
        r.expect_hz(name, 0)
        r.gpio('remote-vote', number, False)
        assert r.read(offset) == OFF
        r.expect_line(number, False)

        # Reset clears local programming; the remote provider still votes.
        r.write(offset, 1)
        r.gpio('remote-vote', number, True)
        r.reset()
        assert r.read(offset) == 0
        r.expect_line(number, True)
        assert r.read(other) == OFF
        r.expect_hz(name + '_parent', 0)
        r.expect_hz(name, 0)
        r.gpio('remote-vote', number, False)
        assert r.read(offset) == OFF
        r.expect_line(number, False)
        r.write(offset, 1)
        r.reset()
        assert r.read(offset) == OFF
        r.expect_line(number, False)


def external_parent_gate_contracts(r):
    absent_external_parent_is_not_success(r)
    gpu_fabric_gate_status_without_modeled_rate(r)
    # Non-branch outputs never claim gate state, even when a PLL/RCG runs.
    for number in (0, 1, 126, 189, 195):
        r.expect_line(number, False)
    uart_config(r)
    r.write(VOTE, 1 << 8)
    r.expect_line(127, False)
    pll(r)
    r.expect_line(127, True)
    r.expect_hz('gcc_qupv3_wrap2_s4_clk', 7_372_800)
    r.write(0x52018, 0)
    r.expect_line(127, False)
    r.gpio('remote-vote', 127, True)
    r.expect_line(127, False)  # A request cannot revive a stopped parent.
    pll(r)
    r.expect_line(127, True)
    r.write(VOTE, 0)
    r.expect_line(127, True)
    r.gpio('remote-vote', 127, False)
    r.expect_line(127, False)
    for number in (0, 1, 126, 189, 195):
        r.expect_line(number, False)

external_parent_gate_contracts.intercept = 'branch-open'


def sleep_parent_and_integer_divider(r):
    r.write(0x64008, (5 << 8) | 1)
    r.write(0x64004, ROOT | BUSY)
    r.step(1000)
    r.write(0x64000, 1)
    r.expect_hz('gcc_gp1_clk', 32_000)
    pll(r)
    r.write(0x64008, (1 << 8) | 11)  # GPLL0 / ((11+1)/2)
    r.write(0x64004, ROOT | BUSY)
    r.step(1000)
    r.expect_hz('gcc_gp1_clk', 100_000_000)



def ufs_cbcr_flag_requests(r):
    """All registered UFS CBCRs accept source-defined flag RMWs only."""
    assert len(UFS_CBCRS) == 19
    for offset, low_mask, name in UFS_CBCRS:
        # Requests alone never enable a stopped branch.
        r.write(offset, UFS_CBCR_FLAGS)
        assert r.read(offset) == OFF | UFS_CBCR_FLAGS, hex(offset)
        r.expect_hz(name, 0)
        r.write(offset, low_mask)
        baseline = r.read(offset)
        period = r.period(name)
        for bit in (12, 13, 14):
            before = r.read(offset)
            r.write(offset, before | (1 << bit))
            assert r.read(offset) == before | (1 << bit), hex(offset)
            assert r.read(offset) & low_mask == low_mask
            assert r.read(offset) & 0xf0000000 == baseline & 0xf0000000
            assert r.period(name) == period
        # Mixed valid/reserved writes reject atomically.
        before = r.read(offset)
        log_start = r.log_path.stat().st_size
        r.write(offset, before | (1 << 15))
        assert r.read(offset) == before, hex(offset)
        expected = (f'qcom-sm8250-gcc: unsupported write '
                    f'0x{before | (1 << 15):08x} at 0x{offset:x}\n').encode()
        assert r.log_path.read_bytes()[log_start:] == expected
        for bit in (14, 13, 12):
            before = r.read(offset)
            r.write(offset, before & ~(1 << bit))
            assert r.read(offset) == before & ~(1 << bit), hex(offset)
            assert r.read(offset) & low_mask == low_mask
            assert r.period(name) == period
        # Match ufs_qcom_force_mem_config after seeding all three requests.
        r.write(offset, r.read(offset) | UFS_CBCR_FLAGS)
        memory = (1 << 14) if 'ice_core' in name else 0
        r.write(offset, (r.read(offset) & ~UFS_CBCR_FLAGS) | memory)
        assert r.read(offset) & UFS_CBCR_FLAGS == memory
        assert r.read(offset) & low_mask == low_mask
        r.write(offset, r.read(offset) | UFS_CBCR_FLAGS)
    # The complete branch class still grants no flags to RCGs or reset words.
    for offset, flags in ((UART_CMD, UFS_CBCR_FLAGS), (0x77000, 1 << 12)):
        before = r.read(offset)
        log_start = r.log_path.stat().st_size
        r.write(offset, before | flags)
        assert r.read(offset) == before
        expected = (f'qcom-sm8250-gcc: unsupported write '
                    f'0x{before | flags:08x} at 0x{offset:x}\n').encode()
        assert r.log_path.read_bytes()[log_start:] == expected
    r.monitor('system_reset')
    r.wait_for(lambda: all(r.read(offset) & (UFS_CBCR_FLAGS | low_mask) == 0
                          for offset, low_mask, _ in UFS_CBCRS),
               'all UFS CBCR request and gate fields reset')
    for offset, _, name in UFS_CBCRS:
        assert r.read(offset) == OFF
        r.expect_hz(name, 0)


def registered_cbcr_flag_requests(r):
    """Every supported CBCR preserves existing gates/status/rates across flags."""
    assert len(REGISTERED_CBCRS) == 141
    assert len({row[0] for row in REGISTERED_CBCRS}) == 141
    r.reset()
    reset_values = {offset: r.read(offset)
                    for offset, *_ in REGISTERED_CBCRS}
    reset_periods = {name: r.period(name)
                     for _, _, name, *_ in REGISTERED_CBCRS}
    for offset, low_mask, name, enable, enable_mask, status_mask in REGISTERED_CBCRS:
        initial = reset_values[offset]
        r.write(offset, initial | UFS_CBCR_FLAGS)
        assert r.read(offset) == initial | UFS_CBCR_FLAGS, hex(offset)
        assert r.period(name) == reset_periods[name]
        # Exercise both direct gates and shared vote registers. HW_CTL and
        # shared reset bits already owned by this word must survive all RMWs.
        r.write(offset, (initial & ~UFS_CBCR_FLAGS) | low_mask)
        vote_before = r.read(enable)
        if enable != offset:
            r.write(enable, vote_before | enable_mask)
        baseline, period = r.read(offset), r.period(name)
        for bit in (12, 13, 14):
            before = r.read(offset)
            r.write(offset, before | (1 << bit))
            assert r.read(offset) == before | (1 << bit), hex(offset)
            assert r.read(offset) & low_mask == baseline & low_mask
            assert r.read(offset) & status_mask == baseline & status_mask
            assert r.period(name) == period
        before = r.read(offset)
        log_start = r.log_path.stat().st_size
        r.write(offset, before | (1 << 15))
        assert r.read(offset) == before, hex(offset)
        expected = (f'qcom-sm8250-gcc: unsupported write '
                    f'0x{before | (1 << 15):08x} at 0x{offset:x}\n').encode()
        assert r.log_path.read_bytes()[log_start:] == expected
        for bit in (14, 13, 12):
            before = r.read(offset)
            r.write(offset, before & ~(1 << bit))
            assert r.read(offset) == before & ~(1 << bit), hex(offset)
            assert r.read(offset) & low_mask == baseline & low_mask
            assert r.read(offset) & status_mask == baseline & status_mask
            assert r.period(name) == period
        if enable != offset:
            r.write(enable, vote_before)
        r.write(offset, initial)
    # Real USB suspend/resume uses these same two CBCRs and set/clear pairs.
    for offset in (0xf010, 0x10010):
        r.write(offset, 1)
        before, period = r.read(offset), r.period(
            'gcc_usb30_prim_master_clk' if offset == 0xf010 else
            'gcc_usb30_sec_master_clk')
        r.write(offset, r.read(offset) | (1 << 14))
        r.write(offset, r.read(offset) | (1 << 13))
        assert r.read(offset) == before | (3 << 13)
        r.write(offset, r.read(offset) & ~(1 << 14))
        r.write(offset, r.read(offset) & ~(1 << 13))
        assert r.read(offset) == before
        assert r.period('gcc_usb30_prim_master_clk' if offset == 0xf010 else
                        'gcc_usb30_sec_master_clk') == period
    for offset, *_ in REGISTERED_CBCRS:
        r.write(offset, r.read(offset) | UFS_CBCR_FLAGS)
    r.reset()
    assert {offset: r.read(offset) for offset, *_ in REGISTERED_CBCRS} == reset_values
    assert {name: r.period(name) for _, _, name, *_ in REGISTERED_CBCRS} == reset_periods


def reset_lines_and_shared_cbcr_bits(r):
    # Binding indices and offsets from upstream qcom,gcc-sm8250.h/reset map.
    pairs = [(24, 0x17000), (25, 0x18000), (26, 0x1e000),
             (32, 0x75000), (33, 0x77000), (34, 0xf000), (35, 0x10000)]
    for number, offset in pairs:
        r.write(offset, 1)
        assert r.read(offset) == 1
        r.expect_line(number, True)
        r.write(offset, 0)
        r.expect_line(number, False)
    r.write(0xb024, 1)
    r.write(0xb024, r.read(0xb024) | 4)
    assert r.read(0xb024) & 5 == 5
    r.expect_line(43, True)
    r.write(0xb024, r.read(0xb024) & ~4)
    assert r.read(0xb024) & 5 == 1
    r.expect_line(43, False)
    ufs_cbcr_flag_requests(r)
    registered_cbcr_flag_requests(r)


def software_power_transition(r):
    for offset, line in RETAIN_FF_DOMAINS:
        siblings = {other: r.read(other) for other, _ in RETAIN_FF_DOMAINS
                    if other != offset}
        assert r.read(offset) == 1
        r.write(offset, 0x282000)
        r.step(2999)
        assert not r.read(offset) & OFF
        r.step(1)
        assert r.read(offset) & OFF
        r.expect_line(line, True)
        r.write(offset, 0x282001)
        r.step(3000)
        assert not r.read(offset) & OFF
        r.expect_line(line, False)
        # Unsupported autonomous hardware-control mode is rejected, not faked.
        before = r.read(offset)
        r.write(offset, before | 2)
        assert r.read(offset) == before
        positive_log_start = r.log_path.stat().st_size

        # Retaining a control request while collapsed does not supply power.
        r.write(offset, RETAIN_FF | 1)
        r.step(3000)
        assert r.read(offset) == RETAIN_FF | 1
        r.expect_line(line, False)
        # The vendor cold enable writes zero, polls POWER_ON, then writes 0x800
        # from its pre-poll local value. The polling helper has its own variable.
        r.write(offset, 0)
        r.step(2999)
        assert r.read(offset) == 0
        r.step(1)
        assert r.read(offset) == OFF
        r.expect_line(line, True)
        r.write(offset, RETAIN_FF)
        assert r.read(offset) == OFF | RETAIN_FF
        r.expect_line(line, True)
        # Driver disable carries the read-only status and retains the request.
        r.write(offset, r.read(offset) | 1)
        r.step(2999)
        assert r.read(offset) == OFF | RETAIN_FF | 1
        r.step(1)
        assert r.read(offset) == RETAIN_FF | 1
        r.expect_line(line, False)
        r.write(offset, r.read(offset) & ~1)
        r.step(3000)
        assert r.read(offset) == OFF | RETAIN_FF
        # Guest clearing of the request is visible without changing power state.
        r.write(offset, r.read(offset) & ~RETAIN_FF)
        assert r.read(offset) == OFF
        r.expect_line(line, True)

        assert all(r.read(other) == value for other, value in siblings.items())
        assert r.log_path.read_bytes()[positive_log_start:] == b''

software_power_transition.intercept = 'power'


def reset_cancels_pending_transitions(r):
    pll(r, wait=False)
    uart_config(r, wait=False)
    for offset, _ in RETAIN_FF_DOMAINS:
        r.write(offset, 0)
        r.write(offset, r.read(offset) | RETAIN_FF)
        assert r.read(offset) == RETAIN_FF
    r.write(0x77000, 1)
    r.expect_line(33, True)
    r.reset()
    r.step(20_000)
    assert r.read(0) == r.read(4) == r.read(0x52018) == 0
    assert r.read(UART_CMD) == OFF
    for offset, _ in RETAIN_FF_DOMAINS:
        assert r.read(offset) == 1
    r.expect_line(33, False)
    r.expect_hz('gpll0', 0)


def unsupported_registers_are_diagnosed(r):
    assert r.read(UART_CMD + 0x14) == 0
    r.write(UART_CMD + 0x14, 1)  # DFS is deliberately not implemented.
    assert r.read(UART_CMD + 0x14) == 0
    r.write(0x18, 0x1234)  # Analog PLL tuning is not simulated.
    assert r.read(0x18) == 0
    r.write(0xdead0, 0x11223344)
    r.read(0xdead0)
    log = r.log_path.read_text(errors='replace')
    assert 'unsupported write 0x00000001 at 0x1e4e4' in log, log
    assert 'unsupported write 0x00001234 at 0x18' in log, log
    assert 'unsupported read at 0xdead0' in log, log
    # Fixed Kona DT declares retain-regs for six GCC domains. UFS card has no
    # node there, and the four TBU nodes do not request retention.
    for offset in (0x75004, 0x7d050, 0x7d058, 0x7d054, 0x7d06c):
        before = r.read(offset)
        log_start = r.log_path.stat().st_size
        r.write(offset, before | RETAIN_FF)
        assert r.read(offset) == before
        expected = (f'qcom-sm8250-gcc: unsupported write '
                    f'0x{before | RETAIN_FF:08x} at 0x{offset:x}\n').encode()
        assert r.log_path.read_bytes()[log_start:] == expected
    for offset, _ in RETAIN_FF_DOMAINS:
        # Mixed valid/unknown writes reject atomically, including retain.
        for bad in (1 << 10, 1 << 24):
            before = r.read(offset)
            log_start = r.log_path.stat().st_size
            value = before | RETAIN_FF | bad
            r.write(offset, value)
            assert r.read(offset) == before
            expected = (f'qcom-sm8250-gcc: unsupported write '
                        f'0x{value:08x} at 0x{offset:x}\n').encode()
            assert r.log_path.read_bytes()[log_start:] == expected
        # Adjacent holes are not turned into backing RAM.
        before = r.read(offset)
        log_start = r.log_path.stat().st_size
        r.write(offset + 4, RETAIN_FF)
        assert r.read(offset) == before
        expected = (f'qcom-sm8250-gcc: unsupported write '
                    f'0x00000800 at 0x{offset + 4:x}\n').encode()
        assert r.log_path.read_bytes()[log_start:] == expected


TESTS = [cold_defaults, invalid_pll_does_not_lock, pll_vote_lock_and_stop,
         pll_manual_output_gate, pll_shadow_and_latch, pll_disabled_latch,
         independent_pll_vote_bits,
         rcg_exact_fraction_and_shadow, invalid_rcg_keeps_previous_active_config,
         invalid_fraction_does_not_ack, stopped_parent_keeps_requested_branch_off, shared_votes_and_remote_voter,
         hwcg_consumer_request, external_parent_gate_contracts,
         sleep_parent_and_integer_divider, reset_lines_and_shared_cbcr_bits,
         software_power_transition, reset_cancels_pending_transitions,
         unsupported_registers_are_diagnosed]


def migration(args, directory):
    source = target = None
    checks = []
    try:
        source = GccRig(args, directory / 'source')
        target = GccRig(args, directory / 'target', incoming=True)
        pll(source)
        uart_config(source)
        source.gpio('remote-vote', 127, True)
        source.write(0x77000, 1)
        uart_config(source, numerator=768, wait=False)
        for offset, _ in RETAIN_FF_DOMAINS:
            source.write(offset, 0)
            source.write(offset, source.read(offset) | RETAIN_FF)
            assert source.read(offset) == RETAIN_FF
        ufs_periods = {}
        for i, (offset, low_mask, name) in enumerate(UFS_CBCRS):
            flags = ((i % 7) + 1) << 12
            source.write(offset, flags | (i & low_mask))
            assert source.read(offset) & UFS_CBCR_FLAGS == flags
            ufs_periods[name] = source.period(name)
        cbcr_periods = {}
        for i, (offset, _, name, *_rest) in enumerate(REGISTERED_CBCRS):
            flags = ((i % 7) + 1) << 12
            source.write(offset, (source.read(offset) & ~UFS_CBCR_FLAGS) | flags)
            assert source.read(offset) & UFS_CBCR_FLAGS == flags
            cbcr_periods[name] = source.period(name)
        source.expect_hz('gcc_qupv3_wrap2_s4_clk', 7_372_800)
        source.expect_line(33, True)
        regs = (0, 4, 0x40, 0x52018, UART_CMD, UART_CMD + 4,
                UART_CMD + 8, UART_CMD + 12, UART_CMD + 16,
                UART_CBCR, VOTE, 0x77000) + tuple(
                    offset for offset, _ in RETAIN_FF_DOMAINS) + tuple(
                    offset for offset, _, _ in UFS_CBCRS) + tuple(
                    offset for offset, *_ in REGISTERED_CBCRS)
        source.monitor('stop')
        before = {hex(reg): source.read(reg) for reg in regs}
        source.command('writel 0x80010000 0x47434331')
        # QTest owns each process's virtual clock. Align the test-controlled
        # timeline before migration; this is not a claim about physical time.
        now = source.last_clock
        target.command(f'clock_set {now}')
        checks.append({'check': 'active_clock_pending_update_power_and_reset', 'status': 'pass'})
        uri = f'unix:{directory}/migration.sock'
        target.monitor('migrate-incoming', {'uri': uri})
        source.monitor('migrate', {'uri': uri})
        state = {'source': wait_migration(source), 'target': wait_migration(target)}
        assert source.monitor('query-status')['status'] == 'postmigrate'
        assert not target.monitor('query-status')['running']
        checks.append({'check': 'actual_qmp_migration_completed', 'status': 'pass'})
        after = {hex(reg): target.read(reg) for reg in regs}
        assert before == after, {'before': before, 'after': after}
        assert all(after[hex(offset)] == RETAIN_FF
                   for offset, _ in RETAIN_FF_DOMAINS)
        for offset, _, name, *_rest in REGISTERED_CBCRS:
            assert target.period(name) == cbcr_periods[name]
            original = target.read(offset)
            target.write(offset, original & ~UFS_CBCR_FLAGS)
            assert target.read(offset) == original & ~UFS_CBCR_FLAGS
            target.write(offset, original)
            assert target.read(offset) == original
        for offset, low_mask, name in UFS_CBCRS:
            assert target.period(name) == ufs_periods[name]
            flags_before = target.read(offset)
            target.write(offset, flags_before & ~UFS_CBCR_FLAGS)
            assert target.read(offset) == flags_before & ~UFS_CBCR_FLAGS
            target.write(offset, flags_before)
            assert target.read(offset) == flags_before
        assert int(target.command('readl 0x80010000')[0], 0) == 0x47434331
        target.expect_hz('gcc_qupv3_wrap2_s4_clk', 7_372_800)
        target.expect_line(33, True)
        checks.append({'check': 'registers_clock_remote_vote_gpio_and_ram_preserved', 'status': 'pass'})
        target.monitor('cont')
        target.step(999)
        assert target.read(UART_CMD) & BUSY
        target.step(1)
        assert not target.read(UART_CMD) & BUSY
        target.expect_hz('gcc_qupv3_wrap2_s4_clk', 14_745_600)
        target.step(1999)
        assert all(not target.read(offset) & OFF
                   for offset, _ in RETAIN_FF_DOMAINS)
        target.step(1)
        assert all(target.read(offset) == OFF | RETAIN_FF
                   for offset, _ in RETAIN_FF_DOMAINS)
        checks.append({'check': 'pending_timers_resume_at_test_controlled_deadlines', 'status': 'pass'})
        target.gpio('remote-vote', 127, False)
        target.expect_hz('gcc_qupv3_wrap2_s4_clk', 0)
        target.write(0x77000, 0)
        target.expect_line(33, False)
        for offset, _ in RETAIN_FF_DOMAINS:
            target.write(offset, target.read(offset) | 1)
        target.step(3000)
        assert all(target.read(offset) == RETAIN_FF | 1
                   for offset, _ in RETAIN_FF_DOMAINS)
        for offset, _ in RETAIN_FF_DOMAINS:
            target.write(offset, target.read(offset) & ~1)
        target.step(3000)
        assert all(target.read(offset) == OFF | RETAIN_FF
                   for offset, _ in RETAIN_FF_DOMAINS)
        checks.append({'check': 'destination_clocks_votes_and_reset_continue', 'status': 'pass'})
        return {'success': True, 'checks': checks, 'migration': state,
                'qtest_virtual_ns_at_transfer': now}
    except Exception:
        return {'success': False, 'checks': checks, 'error': traceback.format_exc()}
    finally:
        if source:
            source.close()
        if target:
            target.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--qemu', required=True)
    ap.add_argument('--base', type=lambda s: int(s, 0), default=0x100000)
    ap.add_argument('--qom-path', default='/machine/gcc')
    ap.add_argument('--machine', default='tb371fc,gcc-boot-configured=off,ufs-enabled=off')
    ap.add_argument('--work-dir', type=Path)
    ap.add_argument('--migration-only', action='store_true')
    args = ap.parse_args()
    args.qemu = os.path.abspath(args.qemu)
    directory = args.work_dir or Path(tempfile.mkdtemp(prefix='tb371fc-gcc-'))
    directory.mkdir(parents=True, exist_ok=True)
    checks = []
    with open(args.qemu, 'rb') as binary:
        digest = hashlib.file_digest(binary, 'sha256').hexdigest()
    report = {'schema_version': 1, 'suite': 'SM8250 GCC actual QTest',
              'qemu': args.qemu, 'machine': args.machine, 'qemu_sha256': digest,
              'work_dir': str(directory), 'checks': checks, 'ram_per_process': '128 MiB',
              'scope': 'Clock register/gate state, software reset/power and controlled virtual-time transitions; no analog, silicon timing, voltage or full-SoC equivalence'}
    if args.migration_only:
        report.update(migration(args, directory))
        report['suite'] = 'SM8250 GCC actual process-to-process migration'
        report['expected_checks'] = 5
    else:
        for test in TESTS:
            started = time.monotonic()
            r = None
            try:
                r = GccRig(args, directory / test.__name__,
                           intercept=getattr(test, 'intercept', 'reset'))
                test(r)
                checks.append({'test': test.__name__, 'status': 'pass',
                               'seconds': round(time.monotonic() - started, 4)})
            except Exception:
                checks.append({'test': test.__name__, 'status': 'fail',
                               'error': traceback.format_exc()})
                break
            finally:
                if r:
                    r.close()
        report['expected_checks'] = len(TESTS)
        report['success'] = len(checks) == len(TESTS) and all(c['status'] == 'pass' for c in checks)
    print(json.dumps(report, indent=2))
    return 0 if report['success'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
