/* SPDX-License-Identifier: GPL-2.0-only */
/* Generated register facts from Linux v6.12.114 gcc-sm8250.c.
 * Source copyright (c) 2018-2020, The Linux Foundation. All rights reserved.
 * CPUSS, USB muxes, registered CBCR flags and GDSCR retain-FF use pinned Kona facts.
 * Regenerate with tb371fc/scripts/generate_gcc_sm8250.py; see manifest.
 */
static const GccClockDesc gcc_clocks[GCC_CLOCKS] = {
    /* upstream line 35 */
    [0] = { "gpll0", GCC_PLL,
        0x0, 0x52018, 0x1, -1,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 57 */
    [1] = { "gpll0_out_even", GCC_POSTDIV,
        0xc, 0x0, 0x0, 0,
        8, 4, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 74 */
    [2] = { "gpll4", GCC_PLL,
        0x76000, 0x52018, 0x10, -1,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 91 */
    [3] = { "gpll9", GCC_PLL,
        0x1c000, 0x52018, 0x200, -1,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 1058 */
    [4] = { "gcc_aggre_noc_pcie_tbu_clk", GCC_BRANCH,
        0x9000c, 0x9000c, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 0 },
    /* upstream line 1071 */
    [5] = { "gcc_aggre_ufs_card_axi_clk", GCC_BRANCH,
        0x750cc, 0x750cc, 0x1, 151,
        0, 0, 0x750cc, 0x2,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 1091 */
    [6] = { "gcc_aggre_ufs_phy_axi_clk", GCC_BRANCH,
        0x770cc, 0x770cc, 0x1, 163,
        0, 0, 0x770cc, 0x2,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 1111 */
    [7] = { "gcc_aggre_usb3_prim_axi_clk", GCC_BRANCH,
        0xf080, 0xf080, 0x1, 174,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 1129 */
    [8] = { "gcc_aggre_usb3_sec_axi_clk", GCC_BRANCH,
        0x10080, 0x10080, 0x1, 180,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 1147 */
    [9] = { "gcc_boot_rom_ahb_clk", GCC_BRANCH,
        0x38004, 0x52000, 0x400, -4,
        0, 0, 0x38004, 0x2,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 1 },
    /* upstream line 3648 */
    [10] = { "gcc_camera_ahb_clk", GCC_BRANCH,
        0xffffffff, 0xb008, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -127, -127, -127, -127, -127, -127, -127, -127 }, 2 },
    /* upstream line 1162 */
    [11] = { "gcc_camera_hf_axi_clk", GCC_BRANCH,
        0xb02c, 0xb02c, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 3 },
    /* upstream line 1175 */
    [12] = { "gcc_camera_sf_axi_clk", GCC_BRANCH,
        0xb030, 0xb030, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 4 },
    /* upstream line 1188 */
    [13] = { "gcc_camera_xo_clk", GCC_BRANCH,
        0xb040, 0xb040, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 5 },
    /* upstream line 1201 */
    [14] = { "gcc_cfg_noc_usb3_prim_axi_clk", GCC_BRANCH,
        0xf07c, 0xf07c, 0x1, 174,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 1219 */
    [15] = { "gcc_cfg_noc_usb3_sec_axi_clk", GCC_BRANCH,
        0x1007c, 0x1007c, 0x1, 180,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 1237 */
    [16] = { "gcc_cpuss_ahb_clk", GCC_BRANCH,
        0x48000, 0x52000, 0x200000, 18,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 193 */
    [17] = { "gcc_cpuss_ahb_clk_src", GCC_RCG,
        0x48010, 0x0, 0x0, -4,
        0, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 1013 */
    [18] = { "gcc_cpuss_ahb_postdiv_clk_src", GCC_DIV,
        0x48028, 0x0, 0x0, 17,
        0, 4, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 3650 */
    [19] = { "gcc_cpuss_dvm_bus_clk", GCC_BRANCH,
        0xffffffff, 0x4818c, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -127, -127, -127, -127, -127, -127, -127, -127 }, 6 },
    /* upstream line 1255 */
    [20] = { "gcc_cpuss_rbcpr_clk", GCC_BRANCH,
        0x48004, 0x48004, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 7 },
    /* upstream line 1268 */
    [21] = { "gcc_ddrss_gpu_axi_clk", GCC_BRANCH,
        0x71154, 0x71154, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 8 },
    /* upstream line 1281 */
    [22] = { "gcc_ddrss_pcie_sf_tbu_clk", GCC_BRANCH,
        0x8d058, 0x8d058, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 9 },
    /* upstream line 3649 */
    [23] = { "gcc_disp_ahb_clk", GCC_BRANCH,
        0xffffffff, 0xb00c, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -127, -127, -127, -127, -127, -127, -127, -127 }, 10 },
    /* upstream line 1294 */
    [24] = { "gcc_disp_hf_axi_clk", GCC_BRANCH,
        0xb034, 0xb034, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 11 },
    /* upstream line 1307 */
    [25] = { "gcc_disp_sf_axi_clk", GCC_BRANCH,
        0xb038, 0xb038, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 12 },
    /* upstream line 1320 */
    [26] = { "gcc_disp_xo_clk", GCC_BRANCH,
        0xb044, 0xb044, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 13 },
    /* upstream line 1333 */
    [27] = { "gcc_gp1_clk", GCC_BRANCH,
        0x64000, 0x64000, 0x1, 28,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 217 */
    [28] = { "gcc_gp1_clk_src", GCC_RCG,
        0x64004, 0x0, 0x0, -4,
        8, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -2, 1, -127 }, -1 },
    /* upstream line 1351 */
    [29] = { "gcc_gp2_clk", GCC_BRANCH,
        0x65000, 0x65000, 0x1, 30,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 231 */
    [30] = { "gcc_gp2_clk_src", GCC_RCG,
        0x65004, 0x0, 0x0, -4,
        8, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -2, 1, -127 }, -1 },
    /* upstream line 1369 */
    [31] = { "gcc_gp3_clk", GCC_BRANCH,
        0x66000, 0x66000, 0x1, 32,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 245 */
    [32] = { "gcc_gp3_clk_src", GCC_RCG,
        0x66004, 0x0, 0x0, -4,
        8, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -2, 1, -127 }, -1 },
    /* upstream line 3651 */
    [33] = { "gcc_gpu_cfg_ahb_clk", GCC_BRANCH,
        0xffffffff, 0x71004, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -127, -127, -127, -127, -127, -127, -127, -127 }, 14 },
    /* upstream line 1387 */
    [34] = { "gcc_gpu_gpll0_clk_src", GCC_BRANCH,
        0xffffffff, 0x52000, 0x8000, 0,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 1404 */
    [35] = { "gcc_gpu_gpll0_div_clk_src", GCC_BRANCH,
        0xffffffff, 0x52000, 0x10000, 1,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 1421 */
    [36] = { "gcc_gpu_iref_en", GCC_BRANCH,
        0x8c014, 0x8c014, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 15 },
    /* upstream line 1434 */
    [37] = { "gcc_gpu_memnoc_gfx_clk", GCC_BRANCH,
        0x7100c, 0x7100c, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 16 },
    /* upstream line 1447 */
    [38] = { "gcc_gpu_snoc_dvm_gfx_clk", GCC_BRANCH,
        0x71018, 0x71018, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 17 },
    /* upstream line 1460 */
    [39] = { "gcc_npu_axi_clk", GCC_BRANCH,
        0x4d008, 0x4d008, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 18 },
    /* upstream line 1473 */
    [40] = { "gcc_npu_bwmon_axi_clk", GCC_BRANCH,
        0x73008, 0x73008, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 19 },
    /* upstream line 1486 */
    [41] = { "gcc_npu_bwmon_cfg_ahb_clk", GCC_BRANCH,
        0x73004, 0x73004, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 20 },
    /* upstream line 1499 */
    [42] = { "gcc_npu_cfg_ahb_clk", GCC_BRANCH,
        0x4d004, 0x4d004, 0x1, -4,
        0, 0, 0x4d004, 0x2,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 21 },
    /* upstream line 1514 */
    [43] = { "gcc_npu_dma_clk", GCC_BRANCH,
        0x4d00c, 0x4d00c, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 22 },
    /* upstream line 1527 */
    [44] = { "gcc_npu_gpll0_clk_src", GCC_BRANCH,
        0xffffffff, 0x52000, 0x40000, 0,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 1544 */
    [45] = { "gcc_npu_gpll0_div_clk_src", GCC_BRANCH,
        0xffffffff, 0x52000, 0x80000, 1,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 1561 */
    [46] = { "gcc_pcie0_phy_refgen_clk", GCC_BRANCH,
        0x6f02c, 0x6f02c, 0x1, 72,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 1579 */
    [47] = { "gcc_pcie1_phy_refgen_clk", GCC_BRANCH,
        0x6f030, 0x6f030, 0x1, 72,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 1597 */
    [48] = { "gcc_pcie2_phy_refgen_clk", GCC_BRANCH,
        0x6f034, 0x6f034, 0x1, 72,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 1615 */
    [49] = { "gcc_pcie_0_aux_clk", GCC_BRANCH,
        0x6b028, 0x52008, 0x8, 50,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 265 */
    [50] = { "gcc_pcie_0_aux_clk_src", GCC_RCG,
        0x6b038, 0x0, 0x0, -4,
        16, 5, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -2, -127, -127 }, -1 },
    /* upstream line 1633 */
    [51] = { "gcc_pcie_0_cfg_ahb_clk", GCC_BRANCH,
        0x6b024, 0x52008, 0x4, -4,
        0, 0, 0x6b024, 0x2,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 23 },
    /* upstream line 1648 */
    [52] = { "gcc_pcie_0_mstr_axi_clk", GCC_BRANCH,
        0x6b01c, 0x52008, 0x2, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 24 },
    /* upstream line 1661 */
    [53] = { "gcc_pcie_0_pipe_clk", GCC_BRANCH,
        0x6b02c, 0x52008, 0x10, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 25 },
    /* upstream line 1674 */
    [54] = { "gcc_pcie_0_slv_axi_clk", GCC_BRANCH,
        0x6b014, 0x52008, 0x1, -4,
        0, 0, 0x6b014, 0x2,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 26 },
    /* upstream line 1689 */
    [55] = { "gcc_pcie_0_slv_q2a_axi_clk", GCC_BRANCH,
        0x6b010, 0x52008, 0x20, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 27 },
    /* upstream line 1702 */
    [56] = { "gcc_pcie_1_aux_clk", GCC_BRANCH,
        0x8d028, 0x52000, 0x20000000, 57,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 279 */
    [57] = { "gcc_pcie_1_aux_clk_src", GCC_RCG,
        0x8d038, 0x0, 0x0, -4,
        16, 5, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -2, -127, -127 }, -1 },
    /* upstream line 1720 */
    [58] = { "gcc_pcie_1_cfg_ahb_clk", GCC_BRANCH,
        0x8d024, 0x52000, 0x10000000, -4,
        0, 0, 0x8d024, 0x2,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 28 },
    /* upstream line 1735 */
    [59] = { "gcc_pcie_1_mstr_axi_clk", GCC_BRANCH,
        0x8d01c, 0x52000, 0x8000000, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 29 },
    /* upstream line 1748 */
    [60] = { "gcc_pcie_1_pipe_clk", GCC_BRANCH,
        0x8d02c, 0x52000, 0x40000000, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 30 },
    /* upstream line 1761 */
    [61] = { "gcc_pcie_1_slv_axi_clk", GCC_BRANCH,
        0x8d014, 0x52000, 0x4000000, -4,
        0, 0, 0x8d014, 0x2,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 31 },
    /* upstream line 1776 */
    [62] = { "gcc_pcie_1_slv_q2a_axi_clk", GCC_BRANCH,
        0x8d010, 0x52000, 0x2000000, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 32 },
    /* upstream line 1789 */
    [63] = { "gcc_pcie_2_aux_clk", GCC_BRANCH,
        0x6028, 0x52010, 0x4000, 64,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 293 */
    [64] = { "gcc_pcie_2_aux_clk_src", GCC_RCG,
        0x6038, 0x0, 0x0, -4,
        16, 5, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -2, -127, -127 }, -1 },
    /* upstream line 1807 */
    [65] = { "gcc_pcie_2_cfg_ahb_clk", GCC_BRANCH,
        0x6024, 0x52010, 0x2000, -4,
        0, 0, 0x6024, 0x2,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 33 },
    /* upstream line 1822 */
    [66] = { "gcc_pcie_2_mstr_axi_clk", GCC_BRANCH,
        0x601c, 0x52010, 0x1000, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 34 },
    /* upstream line 1835 */
    [67] = { "gcc_pcie_2_pipe_clk", GCC_BRANCH,
        0x602c, 0x52010, 0x8000, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 35 },
    /* upstream line 1848 */
    [68] = { "gcc_pcie_2_slv_axi_clk", GCC_BRANCH,
        0x6014, 0x52010, 0x800, -4,
        0, 0, 0x6014, 0x2,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 36 },
    /* upstream line 1863 */
    [69] = { "gcc_pcie_2_slv_q2a_axi_clk", GCC_BRANCH,
        0x6010, 0x52010, 0x400, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 37 },
    /* upstream line 1876 */
    [70] = { "gcc_pcie_mdm_clkref_en", GCC_BRANCH,
        0x8c00c, 0x8c00c, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 38 },
    /* upstream line 1889 */
    [71] = { "gcc_pcie_phy_aux_clk", GCC_BRANCH,
        0x6f004, 0x6f004, 0x1, 50,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 313 */
    [72] = { "gcc_pcie_phy_refgen_clk_src", GCC_RCG,
        0x6f014, 0x0, 0x0, -4,
        0, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 1907 */
    [73] = { "gcc_pcie_wifi_clkref_en", GCC_BRANCH,
        0x8c004, 0x8c004, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 39 },
    /* upstream line 1920 */
    [74] = { "gcc_pcie_wigig_clkref_en", GCC_BRANCH,
        0x8c008, 0x8c008, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 40 },
    /* upstream line 1933 */
    [75] = { "gcc_pdm2_clk", GCC_BRANCH,
        0x3300c, 0x3300c, 0x1, 76,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 334 */
    [76] = { "gcc_pdm2_clk_src", GCC_RCG,
        0x33010, 0x0, 0x0, -4,
        0, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 1951 */
    [77] = { "gcc_pdm_ahb_clk", GCC_BRANCH,
        0x33004, 0x33004, 0x1, -4,
        0, 0, 0x33004, 0x2,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 41 },
    /* upstream line 1966 */
    [78] = { "gcc_pdm_xo4_clk", GCC_BRANCH,
        0x33008, 0x33008, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 42 },
    /* upstream line 1979 */
    [79] = { "gcc_prng_ahb_clk", GCC_BRANCH,
        0x34004, 0x52000, 0x2000, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 43 },
    /* upstream line 1992 */
    [80] = { "gcc_qmip_camera_nrt_ahb_clk", GCC_BRANCH,
        0xb018, 0xb018, 0x1, -4,
        0, 0, 0xb018, 0x2,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 44 },
    /* upstream line 2007 */
    [81] = { "gcc_qmip_camera_rt_ahb_clk", GCC_BRANCH,
        0xb01c, 0xb01c, 0x1, -4,
        0, 0, 0xb01c, 0x2,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 45 },
    /* upstream line 2022 */
    [82] = { "gcc_qmip_disp_ahb_clk", GCC_BRANCH,
        0xb020, 0xb020, 0x1, -4,
        0, 0, 0xb020, 0x2,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 46 },
    /* upstream line 2037 */
    [83] = { "gcc_qmip_video_cvp_ahb_clk", GCC_BRANCH,
        0xb010, 0xb010, 0x1, -4,
        0, 0, 0xb010, 0x2,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 47 },
    /* upstream line 2052 */
    [84] = { "gcc_qmip_video_vcodec_ahb_clk", GCC_BRANCH,
        0xb014, 0xb014, 0x1, -4,
        0, 0, 0xb014, 0x2,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 48 },
    /* upstream line 2067 */
    [85] = { "gcc_qupv3_wrap0_core_2x_clk", GCC_BRANCH,
        0x23008, 0x52008, 0x200, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 49 },
    /* upstream line 2080 */
    [86] = { "gcc_qupv3_wrap0_core_clk", GCC_BRANCH,
        0x23000, 0x52008, 0x100, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 50 },
    /* upstream line 2093 */
    [87] = { "gcc_qupv3_wrap0_s0_clk", GCC_BRANCH,
        0x1700c, 0x52008, 0x400, 88,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 375 */
    [88] = { "gcc_qupv3_wrap0_s0_clk_src", GCC_RCG,
        0x17010, 0x0, 0x0, -4,
        16, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 2111 */
    [89] = { "gcc_qupv3_wrap0_s1_clk", GCC_BRANCH,
        0x1713c, 0x52008, 0x800, 90,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 391 */
    [90] = { "gcc_qupv3_wrap0_s1_clk_src", GCC_RCG,
        0x17140, 0x0, 0x0, -4,
        16, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 2129 */
    [91] = { "gcc_qupv3_wrap0_s2_clk", GCC_BRANCH,
        0x1726c, 0x52008, 0x1000, 92,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 423 */
    [92] = { "gcc_qupv3_wrap0_s2_clk_src", GCC_RCG,
        0x17270, 0x0, 0x0, -4,
        16, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 2147 */
    [93] = { "gcc_qupv3_wrap0_s3_clk", GCC_BRANCH,
        0x1739c, 0x52008, 0x2000, 94,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 439 */
    [94] = { "gcc_qupv3_wrap0_s3_clk_src", GCC_RCG,
        0x173a0, 0x0, 0x0, -4,
        16, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 2165 */
    [95] = { "gcc_qupv3_wrap0_s4_clk", GCC_BRANCH,
        0x174cc, 0x52008, 0x4000, 96,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 455 */
    [96] = { "gcc_qupv3_wrap0_s4_clk_src", GCC_RCG,
        0x174d0, 0x0, 0x0, -4,
        16, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 2183 */
    [97] = { "gcc_qupv3_wrap0_s5_clk", GCC_BRANCH,
        0x175fc, 0x52008, 0x8000, 98,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 471 */
    [98] = { "gcc_qupv3_wrap0_s5_clk_src", GCC_RCG,
        0x17600, 0x0, 0x0, -4,
        16, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 2201 */
    [99] = { "gcc_qupv3_wrap0_s6_clk", GCC_BRANCH,
        0x1772c, 0x52008, 0x10000, 100,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 487 */
    [100] = { "gcc_qupv3_wrap0_s6_clk_src", GCC_RCG,
        0x17730, 0x0, 0x0, -4,
        16, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 2219 */
    [101] = { "gcc_qupv3_wrap0_s7_clk", GCC_BRANCH,
        0x1785c, 0x52008, 0x20000, 102,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 503 */
    [102] = { "gcc_qupv3_wrap0_s7_clk_src", GCC_RCG,
        0x17860, 0x0, 0x0, -4,
        16, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 2237 */
    [103] = { "gcc_qupv3_wrap1_core_2x_clk", GCC_BRANCH,
        0x23140, 0x52008, 0x40000, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 51 },
    /* upstream line 2250 */
    [104] = { "gcc_qupv3_wrap1_core_clk", GCC_BRANCH,
        0x23138, 0x52008, 0x80000, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 52 },
    /* upstream line 2263 */
    [105] = { "gcc_qupv3_wrap1_s0_clk", GCC_BRANCH,
        0x1800c, 0x52008, 0x400000, 106,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 519 */
    [106] = { "gcc_qupv3_wrap1_s0_clk_src", GCC_RCG,
        0x18010, 0x0, 0x0, -4,
        16, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 2281 */
    [107] = { "gcc_qupv3_wrap1_s1_clk", GCC_BRANCH,
        0x1813c, 0x52008, 0x800000, 108,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 535 */
    [108] = { "gcc_qupv3_wrap1_s1_clk_src", GCC_RCG,
        0x18140, 0x0, 0x0, -4,
        16, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 2299 */
    [109] = { "gcc_qupv3_wrap1_s2_clk", GCC_BRANCH,
        0x1826c, 0x52008, 0x1000000, 110,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 551 */
    [110] = { "gcc_qupv3_wrap1_s2_clk_src", GCC_RCG,
        0x18270, 0x0, 0x0, -4,
        16, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 2317 */
    [111] = { "gcc_qupv3_wrap1_s3_clk", GCC_BRANCH,
        0x1839c, 0x52008, 0x2000000, 112,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 567 */
    [112] = { "gcc_qupv3_wrap1_s3_clk_src", GCC_RCG,
        0x183a0, 0x0, 0x0, -4,
        16, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 2335 */
    [113] = { "gcc_qupv3_wrap1_s4_clk", GCC_BRANCH,
        0x184cc, 0x52008, 0x4000000, 114,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 583 */
    [114] = { "gcc_qupv3_wrap1_s4_clk_src", GCC_RCG,
        0x184d0, 0x0, 0x0, -4,
        16, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 2353 */
    [115] = { "gcc_qupv3_wrap1_s5_clk", GCC_BRANCH,
        0x185fc, 0x52008, 0x8000000, 116,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 599 */
    [116] = { "gcc_qupv3_wrap1_s5_clk_src", GCC_RCG,
        0x18600, 0x0, 0x0, -4,
        16, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 2371 */
    [117] = { "gcc_qupv3_wrap2_core_2x_clk", GCC_BRANCH,
        0x23278, 0x52010, 0x8, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 53 },
    /* upstream line 2384 */
    [118] = { "gcc_qupv3_wrap2_core_clk", GCC_BRANCH,
        0x23270, 0x52010, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 54 },
    /* upstream line 2397 */
    [119] = { "gcc_qupv3_wrap2_s0_clk", GCC_BRANCH,
        0x1e00c, 0x52010, 0x10, 120,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 615 */
    [120] = { "gcc_qupv3_wrap2_s0_clk_src", GCC_RCG,
        0x1e010, 0x0, 0x0, -4,
        16, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 2415 */
    [121] = { "gcc_qupv3_wrap2_s1_clk", GCC_BRANCH,
        0x1e13c, 0x52010, 0x20, 122,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 631 */
    [122] = { "gcc_qupv3_wrap2_s1_clk_src", GCC_RCG,
        0x1e140, 0x0, 0x0, -4,
        16, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 2433 */
    [123] = { "gcc_qupv3_wrap2_s2_clk", GCC_BRANCH,
        0x1e26c, 0x52010, 0x40, 124,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 647 */
    [124] = { "gcc_qupv3_wrap2_s2_clk_src", GCC_RCG,
        0x1e270, 0x0, 0x0, -4,
        16, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 2451 */
    [125] = { "gcc_qupv3_wrap2_s3_clk", GCC_BRANCH,
        0x1e39c, 0x52010, 0x80, 126,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 663 */
    [126] = { "gcc_qupv3_wrap2_s3_clk_src", GCC_RCG,
        0x1e3a0, 0x0, 0x0, -4,
        16, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 2469 */
    [127] = { "gcc_qupv3_wrap2_s4_clk", GCC_BRANCH,
        0x1e4cc, 0x52010, 0x100, 128,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 679 */
    [128] = { "gcc_qupv3_wrap2_s4_clk_src", GCC_RCG,
        0x1e4d0, 0x0, 0x0, -4,
        16, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 2487 */
    [129] = { "gcc_qupv3_wrap2_s5_clk", GCC_BRANCH,
        0x1e5fc, 0x52010, 0x200, 130,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 695 */
    [130] = { "gcc_qupv3_wrap2_s5_clk_src", GCC_RCG,
        0x1e600, 0x0, 0x0, -4,
        16, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 2505 */
    [131] = { "gcc_qupv3_wrap_0_m_ahb_clk", GCC_BRANCH,
        0x17004, 0x52008, 0x40, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 55 },
    /* upstream line 2518 */
    [132] = { "gcc_qupv3_wrap_0_s_ahb_clk", GCC_BRANCH,
        0x17008, 0x52008, 0x80, -4,
        0, 0, 0x17008, 0x2,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 56 },
    /* upstream line 2533 */
    [133] = { "gcc_qupv3_wrap_1_m_ahb_clk", GCC_BRANCH,
        0x18004, 0x52008, 0x100000, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 57 },
    /* upstream line 2546 */
    [134] = { "gcc_qupv3_wrap_1_s_ahb_clk", GCC_BRANCH,
        0x18008, 0x52008, 0x200000, -4,
        0, 0, 0x18008, 0x2,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 58 },
    /* upstream line 2561 */
    [135] = { "gcc_qupv3_wrap_2_m_ahb_clk", GCC_BRANCH,
        0x1e004, 0x52010, 0x4, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 59 },
    /* upstream line 2574 */
    [136] = { "gcc_qupv3_wrap_2_s_ahb_clk", GCC_BRANCH,
        0x1e008, 0x52010, 0x2, -4,
        0, 0, 0x1e008, 0x2,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 60 },
    /* upstream line 2589 */
    [137] = { "gcc_sdcc2_ahb_clk", GCC_BRANCH,
        0x14008, 0x14008, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 61 },
    /* upstream line 2602 */
    [138] = { "gcc_sdcc2_apps_clk", GCC_BRANCH,
        0x14004, 0x14004, 0x1, 139,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 714 */
    [139] = { "gcc_sdcc2_apps_clk_src", GCC_RCG,
        0x1400c, 0x0, 0x0, -4,
        8, 5, 0x0, 0x0,
        { -1, 0, 3, -127, -127, 2, 1, -127 }, -1 },
    /* upstream line 2620 */
    [140] = { "gcc_sdcc4_ahb_clk", GCC_BRANCH,
        0x16008, 0x16008, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 62 },
    /* upstream line 2633 */
    [141] = { "gcc_sdcc4_apps_clk", GCC_BRANCH,
        0x16004, 0x16004, 0x1, 142,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 738 */
    [142] = { "gcc_sdcc4_apps_clk_src", GCC_RCG,
        0x1600c, 0x0, 0x0, -4,
        8, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* oneplus-kona line 3265; upstream probe line 3652 */
    [143] = { "gcc_sys_noc_cpuss_ahb_clk", GCC_BRANCH,
        0x48198, 0x52000, 0x1, 18,
        0, 0, 0x0, 0x0,
        { -127, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 2651 */
    [144] = { "gcc_tsif_ahb_clk", GCC_BRANCH,
        0x36004, 0x36004, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 63 },
    /* upstream line 2664 */
    [145] = { "gcc_tsif_inactivity_timers_clk", GCC_BRANCH,
        0x3600c, 0x3600c, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 64 },
    /* upstream line 2677 */
    [146] = { "gcc_tsif_ref_clk", GCC_BRANCH,
        0x36008, 0x36008, 0x1, 147,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 757 */
    [147] = { "gcc_tsif_ref_clk_src", GCC_RCG,
        0x36010, 0x0, 0x0, -4,
        8, 5, 0x0, 0x0,
        { -1, 0, -3, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 2695 */
    [148] = { "gcc_ufs_1x_clkref_en", GCC_BRANCH,
        0x8c000, 0x8c000, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 65 },
    /* upstream line 2708 */
    [149] = { "gcc_ufs_card_ahb_clk", GCC_BRANCH,
        0x75018, 0x75018, 0x1, -4,
        0, 0, 0x75018, 0x2,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 66 },
    /* upstream line 2723 */
    [150] = { "gcc_ufs_card_axi_clk", GCC_BRANCH,
        0x75010, 0x75010, 0x1, 151,
        0, 0, 0x75010, 0x2,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 779 */
    [151] = { "gcc_ufs_card_axi_clk_src", GCC_RCG,
        0x75024, 0x0, 0x0, -4,
        8, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 2743 */
    [152] = { "gcc_ufs_card_ice_core_clk", GCC_BRANCH,
        0x75064, 0x75064, 0x1, 153,
        0, 0, 0x75064, 0x2,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 801 */
    [153] = { "gcc_ufs_card_ice_core_clk_src", GCC_RCG,
        0x7506c, 0x0, 0x0, -4,
        0, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 2763 */
    [154] = { "gcc_ufs_card_phy_aux_clk", GCC_BRANCH,
        0x7509c, 0x7509c, 0x1, 155,
        0, 0, 0x7509c, 0x2,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 820 */
    [155] = { "gcc_ufs_card_phy_aux_clk_src", GCC_RCG,
        0x750a0, 0x0, 0x0, -4,
        0, 5, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 2783 */
    [156] = { "gcc_ufs_card_rx_symbol_0_clk", GCC_BRANCH,
        0x75020, 0x75020, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 67 },
    /* upstream line 2796 */
    [157] = { "gcc_ufs_card_rx_symbol_1_clk", GCC_BRANCH,
        0x750b8, 0x750b8, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 68 },
    /* upstream line 2809 */
    [158] = { "gcc_ufs_card_tx_symbol_0_clk", GCC_BRANCH,
        0x7501c, 0x7501c, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 69 },
    /* upstream line 2822 */
    [159] = { "gcc_ufs_card_unipro_core_clk", GCC_BRANCH,
        0x7505c, 0x7505c, 0x1, 160,
        0, 0, 0x7505c, 0x2,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 841 */
    [160] = { "gcc_ufs_card_unipro_core_clk_src", GCC_RCG,
        0x75084, 0x0, 0x0, -4,
        0, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 2842 */
    [161] = { "gcc_ufs_phy_ahb_clk", GCC_BRANCH,
        0x77018, 0x77018, 0x1, -4,
        0, 0, 0x77018, 0x2,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 70 },
    /* upstream line 2857 */
    [162] = { "gcc_ufs_phy_axi_clk", GCC_BRANCH,
        0x77010, 0x77010, 0x1, 163,
        0, 0, 0x77010, 0x2,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 864 */
    [163] = { "gcc_ufs_phy_axi_clk_src", GCC_RCG,
        0x77024, 0x0, 0x0, -4,
        8, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 2877 */
    [164] = { "gcc_ufs_phy_ice_core_clk", GCC_BRANCH,
        0x77064, 0x77064, 0x1, 165,
        0, 0, 0x77064, 0x2,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 878 */
    [165] = { "gcc_ufs_phy_ice_core_clk_src", GCC_RCG,
        0x7706c, 0x0, 0x0, -4,
        0, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 2897 */
    [166] = { "gcc_ufs_phy_phy_aux_clk", GCC_BRANCH,
        0x7709c, 0x7709c, 0x1, 167,
        0, 0, 0x7709c, 0x2,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 892 */
    [167] = { "gcc_ufs_phy_phy_aux_clk_src", GCC_RCG,
        0x770a0, 0x0, 0x0, -4,
        0, 5, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 2917 */
    [168] = { "gcc_ufs_phy_rx_symbol_0_clk", GCC_BRANCH,
        0x77020, 0x77020, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 71 },
    /* upstream line 2930 */
    [169] = { "gcc_ufs_phy_rx_symbol_1_clk", GCC_BRANCH,
        0x770b8, 0x770b8, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 72 },
    /* upstream line 2943 */
    [170] = { "gcc_ufs_phy_tx_symbol_0_clk", GCC_BRANCH,
        0x7701c, 0x7701c, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 73 },
    /* upstream line 2956 */
    [171] = { "gcc_ufs_phy_unipro_core_clk", GCC_BRANCH,
        0x7705c, 0x7705c, 0x1, 172,
        0, 0, 0x7705c, 0x2,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 906 */
    [172] = { "gcc_ufs_phy_unipro_core_clk_src", GCC_RCG,
        0x77084, 0x0, 0x0, -4,
        0, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 2976 */
    [173] = { "gcc_usb30_prim_master_clk", GCC_BRANCH,
        0xf010, 0xf010, 0x1, 174,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 929 */
    [174] = { "gcc_usb30_prim_master_clk_src", GCC_RCG,
        0xf020, 0x0, 0x0, -4,
        8, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 2994 */
    [175] = { "gcc_usb30_prim_mock_utmi_clk", GCC_BRANCH,
        0xf01c, 0xf01c, 0x1, 177,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 943 */
    [176] = { "gcc_usb30_prim_mock_utmi_clk_src", GCC_RCG,
        0xf038, 0x0, 0x0, -4,
        0, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 1028 */
    [177] = { "gcc_usb30_prim_mock_utmi_postdiv_clk_src", GCC_DIV,
        0xf050, 0x0, 0x0, 176,
        0, 2, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 3012 */
    [178] = { "gcc_usb30_prim_sleep_clk", GCC_BRANCH,
        0xf018, 0xf018, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 74 },
    /* upstream line 3025 */
    [179] = { "gcc_usb30_sec_master_clk", GCC_BRANCH,
        0x10010, 0x10010, 0x1, 180,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 957 */
    [180] = { "gcc_usb30_sec_master_clk_src", GCC_RCG,
        0x10020, 0x0, 0x0, -4,
        8, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 3043 */
    [181] = { "gcc_usb30_sec_mock_utmi_clk", GCC_BRANCH,
        0x1001c, 0x1001c, 0x1, 183,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 971 */
    [182] = { "gcc_usb30_sec_mock_utmi_clk_src", GCC_RCG,
        0x10038, 0x0, 0x0, -4,
        0, 5, 0x0, 0x0,
        { -1, 0, -127, -127, -127, -127, 1, -127 }, -1 },
    /* upstream line 1043 */
    [183] = { "gcc_usb30_sec_mock_utmi_postdiv_clk_src", GCC_DIV,
        0x10050, 0x0, 0x0, 182,
        0, 2, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 3061 */
    [184] = { "gcc_usb30_sec_sleep_clk", GCC_BRANCH,
        0x10018, 0x10018, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 75 },
    /* upstream line 3074 */
    [185] = { "gcc_usb3_prim_phy_aux_clk", GCC_BRANCH,
        0xf054, 0xf054, 0x1, 186,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 985 */
    [186] = { "gcc_usb3_prim_phy_aux_clk_src", GCC_RCG,
        0xf064, 0x0, 0x0, -4,
        0, 5, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -2, -127, -127 }, -1 },
    /* upstream line 3092 */
    [187] = { "gcc_usb3_prim_phy_com_aux_clk", GCC_BRANCH,
        0xf058, 0xf058, 0x1, 186,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* oneplus-kona line 3902; upstream line 3110 */
    [188] = { "gcc_usb3_prim_phy_pipe_clk", GCC_BRANCH,
        0xf05c, 0xf05c, 0x1, 189,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 76 },
    /* oneplus-kona line 1512 */
    [189] = { "gcc_usb3_prim_phy_pipe_clk_src", GCC_MUX,
        0xf060, 0x0, 0x0, -4,
        0, 2, 0x0, 0x0,
        { -4, -5, -1, -127, -127, -127, -127, -127 }, 76 },
    /* upstream line 3123 */
    [190] = { "gcc_usb3_sec_clkref_en", GCC_BRANCH,
        0x8c010, 0x8c010, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 77 },
    /* upstream line 3136 */
    [191] = { "gcc_usb3_sec_phy_aux_clk", GCC_BRANCH,
        0x10054, 0x10054, 0x1, 192,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* upstream line 999 */
    [192] = { "gcc_usb3_sec_phy_aux_clk_src", GCC_RCG,
        0x10064, 0x0, 0x0, -4,
        0, 5, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -2, -127, -127 }, -1 },
    /* upstream line 3154 */
    [193] = { "gcc_usb3_sec_phy_com_aux_clk", GCC_BRANCH,
        0x10058, 0x10058, 0x1, 192,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, -1 },
    /* oneplus-kona line 3969; upstream line 3172 */
    [194] = { "gcc_usb3_sec_phy_pipe_clk", GCC_BRANCH,
        0x1005c, 0x1005c, 0x1, 195,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 78 },
    /* oneplus-kona line 1544 */
    [195] = { "gcc_usb3_sec_phy_pipe_clk_src", GCC_MUX,
        0x10060, 0x0, 0x0, -4,
        0, 2, 0x0, 0x0,
        { -4, -5, -1, -127, -127, -127, -127, -127 }, 78 },
    /* upstream line 3647 */
    [196] = { "gcc_video_ahb_clk", GCC_BRANCH,
        0xffffffff, 0xb004, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -127, -127, -127, -127, -127, -127, -127, -127 }, 79 },
    /* upstream line 3185 */
    [197] = { "gcc_video_axi0_clk", GCC_BRANCH,
        0xb024, 0xb024, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 80 },
    /* upstream line 3198 */
    [198] = { "gcc_video_axi1_clk", GCC_BRANCH,
        0xb028, 0xb028, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 81 },
    /* upstream line 3211 */
    [199] = { "gcc_video_xo_clk", GCC_BRANCH,
        0xb03c, 0xb03c, 0x1, -4,
        0, 0, 0x0, 0x0,
        { -1, -127, -127, -127, -127, -127, -127, -127 }, 82 },
};
/* No CCF parent declared by the pinned Kona driver. */
static const bool gcc_parentless[GCC_CLOCKS] = {
    [4] = true, /* gcc_aggre_noc_pcie_tbu_clk; Kona line 1567 */
    [9] = true, /* gcc_boot_rom_ahb_clk; Kona line 1696 */
    [10] = true, /* gcc_camera_ahb_clk; Kona line 1711 */
    [11] = true, /* gcc_camera_hf_axi_clk; Kona line 1727 */
    [12] = true, /* gcc_camera_sf_axi_clk; Kona line 1740 */
    [13] = true, /* gcc_camera_xo_clk; Kona line 1753 */
    [19] = true, /* gcc_cpuss_dvm_bus_clk; Kona line 1821 */
    [20] = true, /* gcc_cpuss_rbcpr_clk; Kona line 1835 */
    [21] = true, /* gcc_ddrss_gpu_axi_clk; Kona line 1848 */
    [22] = true, /* gcc_ddrss_pcie_sf_tbu_clk; Kona line 1861 */
    [23] = true, /* gcc_disp_ahb_clk; Kona line 1874 */
    [24] = true, /* gcc_disp_hf_axi_clk; Kona line 1890 */
    [25] = true, /* gcc_disp_sf_axi_clk; Kona line 1903 */
    [26] = true, /* gcc_disp_xo_clk; Kona line 1916 */
    [33] = true, /* gcc_gpu_cfg_ahb_clk; Kona line 1984 */
    [36] = true, /* gcc_gpu_iref_en; Kona line 2034 */
    [37] = true, /* gcc_gpu_memnoc_gfx_clk; Kona line 2047 */
    [38] = true, /* gcc_gpu_snoc_dvm_gfx_clk; Kona line 2060 */
    [39] = true, /* gcc_npu_axi_clk; Kona line 2073 */
    [40] = true, /* gcc_npu_bwmon_axi_clk; Kona line 2086 */
    [41] = true, /* gcc_npu_bwmon_cfg_ahb_clk; Kona line 2099 */
    [42] = true, /* gcc_npu_cfg_ahb_clk; Kona line 2112 */
    [43] = true, /* gcc_npu_dma_clk; Kona line 2128 */
    [51] = true, /* gcc_pcie_0_cfg_ahb_clk; Kona line 2247 */
    [52] = true, /* gcc_pcie_0_mstr_axi_clk; Kona line 2262 */
    [53] = true, /* gcc_pcie_0_pipe_clk; Kona line 2275 */
    [54] = true, /* gcc_pcie_0_slv_axi_clk; Kona line 2288 */
    [55] = true, /* gcc_pcie_0_slv_q2a_axi_clk; Kona line 2303 */
    [58] = true, /* gcc_pcie_1_cfg_ahb_clk; Kona line 2334 */
    [59] = true, /* gcc_pcie_1_mstr_axi_clk; Kona line 2349 */
    [60] = true, /* gcc_pcie_1_pipe_clk; Kona line 2362 */
    [61] = true, /* gcc_pcie_1_slv_axi_clk; Kona line 2375 */
    [62] = true, /* gcc_pcie_1_slv_q2a_axi_clk; Kona line 2390 */
    [65] = true, /* gcc_pcie_2_cfg_ahb_clk; Kona line 2421 */
    [66] = true, /* gcc_pcie_2_mstr_axi_clk; Kona line 2436 */
    [67] = true, /* gcc_pcie_2_pipe_clk; Kona line 2449 */
    [68] = true, /* gcc_pcie_2_slv_axi_clk; Kona line 2462 */
    [69] = true, /* gcc_pcie_2_slv_q2a_axi_clk; Kona line 2477 */
    [70] = true, /* gcc_pcie_mdm_clkref_en; Kona line 2490 */
    [73] = true, /* gcc_pcie_wifi_clkref_en; Kona line 2521 */
    [74] = true, /* gcc_pcie_wigig_clkref_en; Kona line 2534 */
    [77] = true, /* gcc_pdm_ahb_clk; Kona line 2565 */
    [78] = true, /* gcc_pdm_xo4_clk; Kona line 2580 */
    [79] = true, /* gcc_prng_ahb_clk; Kona line 2593 */
    [80] = true, /* gcc_qmip_camera_nrt_ahb_clk; Kona line 2606 */
    [81] = true, /* gcc_qmip_camera_rt_ahb_clk; Kona line 2621 */
    [82] = true, /* gcc_qmip_disp_ahb_clk; Kona line 2636 */
    [83] = true, /* gcc_qmip_video_cvp_ahb_clk; Kona line 2651 */
    [84] = true, /* gcc_qmip_video_vcodec_ahb_clk; Kona line 2666 */
    [85] = true, /* gcc_qupv3_wrap0_core_2x_clk; Kona line 2681 */
    [86] = true, /* gcc_qupv3_wrap0_core_clk; Kona line 2694 */
    [103] = true, /* gcc_qupv3_wrap1_core_2x_clk; Kona line 2851 */
    [104] = true, /* gcc_qupv3_wrap1_core_clk; Kona line 2864 */
    [117] = true, /* gcc_qupv3_wrap2_core_2x_clk; Kona line 2985 */
    [118] = true, /* gcc_qupv3_wrap2_core_clk; Kona line 2998 */
    [131] = true, /* gcc_qupv3_wrap_0_m_ahb_clk; Kona line 3119 */
    [132] = true, /* gcc_qupv3_wrap_0_s_ahb_clk; Kona line 3132 */
    [133] = true, /* gcc_qupv3_wrap_1_m_ahb_clk; Kona line 3147 */
    [134] = true, /* gcc_qupv3_wrap_1_s_ahb_clk; Kona line 3160 */
    [135] = true, /* gcc_qupv3_wrap_2_m_ahb_clk; Kona line 3175 */
    [136] = true, /* gcc_qupv3_wrap_2_s_ahb_clk; Kona line 3188 */
    [137] = true, /* gcc_sdcc2_ahb_clk; Kona line 3203 */
    [140] = true, /* gcc_sdcc4_ahb_clk; Kona line 3234 */
    [144] = true, /* gcc_tsif_ahb_clk; Kona line 3283 */
    [145] = true, /* gcc_tsif_inactivity_timers_clk; Kona line 3296 */
    [148] = true, /* gcc_ufs_1x_clkref_en; Kona line 3327 */
    [149] = true, /* gcc_ufs_card_ahb_clk; Kona line 3340 */
    [156] = true, /* gcc_ufs_card_rx_symbol_0_clk; Kona line 3475 */
    [157] = true, /* gcc_ufs_card_rx_symbol_1_clk; Kona line 3488 */
    [158] = true, /* gcc_ufs_card_tx_symbol_0_clk; Kona line 3501 */
    [161] = true, /* gcc_ufs_phy_ahb_clk; Kona line 3554 */
    [168] = true, /* gcc_ufs_phy_rx_symbol_0_clk; Kona line 3689 */
    [169] = true, /* gcc_ufs_phy_rx_symbol_1_clk; Kona line 3702 */
    [170] = true, /* gcc_ufs_phy_tx_symbol_0_clk; Kona line 3715 */
    [178] = true, /* gcc_usb30_prim_sleep_clk; Kona line 3804 */
    [184] = true, /* gcc_usb30_sec_sleep_clk; Kona line 3853 */
    [190] = true, /* gcc_usb3_sec_clkref_en; Kona line 3920 */
    [196] = true, /* gcc_video_ahb_clk; Kona line 3987 */
    [197] = true, /* gcc_video_axi0_clk; Kona line 4003 */
    [198] = true, /* gcc_video_axi1_clk; Kona line 4016 */
    [199] = true, /* gcc_video_xo_clk; Kona line 4029 */
};
static const GccResetDesc gcc_resets[GCC_RESETS] = {
    [0] = { 0x71000, 0x1 }, /* GCC_GPU_BCR */
    [1] = { 0xb000, 0x1 }, /* GCC_MMSS_BCR */
    [2] = { 0x73000, 0x1 }, /* GCC_NPU_BWMON_BCR */
    [3] = { 0x4d000, 0x1 }, /* GCC_NPU_BCR */
    [4] = { 0x6b000, 0x1 }, /* GCC_PCIE_0_BCR */
    [5] = { 0x6c014, 0x1 }, /* GCC_PCIE_0_LINK_DOWN_BCR */
    [6] = { 0x6c020, 0x1 }, /* GCC_PCIE_0_NOCSR_COM_PHY_BCR */
    [7] = { 0x6c01c, 0x1 }, /* GCC_PCIE_0_PHY_BCR */
    [8] = { 0x6c028, 0x1 }, /* GCC_PCIE_0_PHY_NOCSR_COM_PHY_BCR */
    [9] = { 0x8d000, 0x1 }, /* GCC_PCIE_1_BCR */
    [10] = { 0x8e014, 0x1 }, /* GCC_PCIE_1_LINK_DOWN_BCR */
    [11] = { 0x8e020, 0x1 }, /* GCC_PCIE_1_NOCSR_COM_PHY_BCR */
    [12] = { 0x8e01c, 0x1 }, /* GCC_PCIE_1_PHY_BCR */
    [13] = { 0x8e000, 0x1 }, /* GCC_PCIE_1_PHY_NOCSR_COM_PHY_BCR */
    [14] = { 0x6000, 0x1 }, /* GCC_PCIE_2_BCR */
    [15] = { 0x1f014, 0x1 }, /* GCC_PCIE_2_LINK_DOWN_BCR */
    [16] = { 0x1f020, 0x1 }, /* GCC_PCIE_2_NOCSR_COM_PHY_BCR */
    [17] = { 0x1f01c, 0x1 }, /* GCC_PCIE_2_PHY_BCR */
    [18] = { 0x1f028, 0x1 }, /* GCC_PCIE_2_PHY_NOCSR_COM_PHY_BCR */
    [19] = { 0x6f000, 0x1 }, /* GCC_PCIE_PHY_BCR */
    [20] = { 0x6f00c, 0x1 }, /* GCC_PCIE_PHY_CFG_AHB_BCR */
    [21] = { 0x6f010, 0x1 }, /* GCC_PCIE_PHY_COM_BCR */
    [22] = { 0x33000, 0x1 }, /* GCC_PDM_BCR */
    [23] = { 0x34000, 0x1 }, /* GCC_PRNG_BCR */
    [24] = { 0x17000, 0x1 }, /* GCC_QUPV3_WRAPPER_0_BCR */
    [25] = { 0x18000, 0x1 }, /* GCC_QUPV3_WRAPPER_1_BCR */
    [26] = { 0x1e000, 0x1 }, /* GCC_QUPV3_WRAPPER_2_BCR */
    [27] = { 0x12000, 0x1 }, /* GCC_QUSB2PHY_PRIM_BCR */
    [28] = { 0x12004, 0x1 }, /* GCC_QUSB2PHY_SEC_BCR */
    [29] = { 0x14000, 0x1 }, /* GCC_SDCC2_BCR */
    [30] = { 0x16000, 0x1 }, /* GCC_SDCC4_BCR */
    [31] = { 0x36000, 0x1 }, /* GCC_TSIF_BCR */
    [32] = { 0x75000, 0x1 }, /* GCC_UFS_CARD_BCR */
    [33] = { 0x77000, 0x1 }, /* GCC_UFS_PHY_BCR */
    [34] = { 0xf000, 0x1 }, /* GCC_USB30_PRIM_BCR */
    [35] = { 0x10000, 0x1 }, /* GCC_USB30_SEC_BCR */
    [36] = { 0x50008, 0x1 }, /* GCC_USB3_DP_PHY_PRIM_BCR */
    [37] = { 0x50014, 0x1 }, /* GCC_USB3_DP_PHY_SEC_BCR */
    [38] = { 0x50000, 0x1 }, /* GCC_USB3_PHY_PRIM_BCR */
    [39] = { 0x5000c, 0x1 }, /* GCC_USB3_PHY_SEC_BCR */
    [40] = { 0x50004, 0x1 }, /* GCC_USB3PHY_PHY_PRIM_BCR */
    [41] = { 0x50010, 0x1 }, /* GCC_USB3PHY_PHY_SEC_BCR */
    [42] = { 0x6a000, 0x1 }, /* GCC_USB_PHY_CFG_AHB2PHY_BCR */
    [43] = { 0xb024, 0x4 }, /* GCC_VIDEO_AXI0_CLK_ARES */
    [44] = { 0xb028, 0x4 }, /* GCC_VIDEO_AXI1_CLK_ARES */
};
static const GccPowerDesc gcc_power[GCC_POWER_DOMAINS] = {
    [0] = { 0x6b004 }, /* pcie_0_gdsc */
    [1] = { 0x8d004 }, /* pcie_1_gdsc */
    [2] = { 0x6004 }, /* pcie_2_gdsc */
    [3] = { 0x75004 }, /* ufs_card_gdsc */
    [4] = { 0x77004 }, /* ufs_phy_gdsc */
    [5] = { 0xf004 }, /* usb30_prim_gdsc */
    [6] = { 0x10004 }, /* usb30_sec_gdsc */
    [7] = { 0x7d050 }, /* hlos1_vote_mmnoc_mmu_tbu_hf0_gdsc */
    [8] = { 0x7d058 }, /* hlos1_vote_mmnoc_mmu_tbu_hf1_gdsc */
    [9] = { 0x7d054 }, /* hlos1_vote_mmnoc_mmu_tbu_sf0_gdsc */
    [10] = { 0x7d06c }, /* hlos1_vote_mmnoc_mmu_tbu_sf1_gdsc */
};
static const GccRegisterDesc gcc_registers[] = {
    { 0x00000, 0x01ffff87, 0xf0000000 },
    { 0x00004, 0x0000ffff, 0x00000000 },
    { 0x00008, 0x0000ffff, 0x00000000 },
    { 0x0000c, 0x00000f07, 0x00000000 },
    { 0x00010, 0x00000000, 0x00000000 },
    { 0x00014, 0x00000000, 0x00000000 },
    { 0x00018, 0x00000000, 0x00000000 },
    { 0x0001c, 0x00000000, 0x00000000 },
    { 0x00020, 0x00000000, 0x00000000 },
    { 0x00024, 0x00000000, 0x00000000 },
    { 0x00028, 0x00000000, 0x00000000 },
    { 0x0002c, 0x00000000, 0x00000000 },
    { 0x00030, 0x00000000, 0x08000000 },
    { 0x00038, 0x00000001, 0x00000000 },
    { 0x00040, 0x0000ffff, 0x00000000 },
    { 0x06000, 0x00000001, 0x00000000 },
    { 0x06004, 0x00fff007, 0x80000000 },
    { 0x06010, 0x00007000, 0xf0000000 },
    { 0x06014, 0x00007002, 0xf0000000 },
    { 0x0601c, 0x00007000, 0xf0000000 },
    { 0x06024, 0x00007002, 0xf0000000 },
    { 0x06028, 0x00007000, 0xf0000000 },
    { 0x0602c, 0x00007000, 0xf0000000 },
    { 0x06038, 0x00000003, 0x800000f0 },
    { 0x0603c, 0x0010371f, 0x00000000 },
    { 0x06040, 0x0000ffff, 0x00000000 },
    { 0x06044, 0x0000ffff, 0x00000000 },
    { 0x06048, 0x0000ffff, 0x00000000 },
    { 0x0b000, 0x00000001, 0x00000000 },
    { 0x0b004, 0x00007001, 0x00000000 },
    { 0x0b008, 0x00007001, 0x00000000 },
    { 0x0b00c, 0x00007001, 0x00000000 },
    { 0x0b010, 0x00007003, 0xf0000000 },
    { 0x0b014, 0x00007003, 0xf0000000 },
    { 0x0b018, 0x00007003, 0xf0000000 },
    { 0x0b01c, 0x00007003, 0xf0000000 },
    { 0x0b020, 0x00007003, 0xf0000000 },
    { 0x0b024, 0x00007005, 0xf0000000 },
    { 0x0b028, 0x00007005, 0xf0000000 },
    { 0x0b02c, 0x00007001, 0xf0000000 },
    { 0x0b030, 0x00007001, 0xf0000000 },
    { 0x0b034, 0x00007001, 0xf0000000 },
    { 0x0b038, 0x00007001, 0xf0000000 },
    { 0x0b03c, 0x00007001, 0xf0000000 },
    { 0x0b040, 0x00007001, 0xf0000000 },
    { 0x0b044, 0x00007001, 0xf0000000 },
    { 0x0f000, 0x00000001, 0x00000000 },
    { 0x0f004, 0x00fff007, 0x80000000 },
    { 0x0f010, 0x00007001, 0xf0000000 },
    { 0x0f018, 0x00007001, 0xf0000000 },
    { 0x0f01c, 0x00007001, 0xf0000000 },
    { 0x0f020, 0x00000003, 0x800000f0 },
    { 0x0f024, 0x0010371f, 0x00000000 },
    { 0x0f028, 0x000000ff, 0x00000000 },
    { 0x0f02c, 0x000000ff, 0x00000000 },
    { 0x0f030, 0x000000ff, 0x00000000 },
    { 0x0f038, 0x00000003, 0x800000f0 },
    { 0x0f03c, 0x0010371f, 0x00000000 },
    { 0x0f050, 0x00000000, 0x00000003 },
    { 0x0f054, 0x00007001, 0xf0000000 },
    { 0x0f058, 0x00007001, 0xf0000000 },
    { 0x0f05c, 0x00007001, 0xf0000000 },
    { 0x0f060, 0x00000003, 0x00000000 },
    { 0x0f064, 0x00000003, 0x800000f0 },
    { 0x0f068, 0x0010371f, 0x00000000 },
    { 0x0f07c, 0x00007001, 0xf0000000 },
    { 0x0f080, 0x00007001, 0xf0000000 },
    { 0x10000, 0x00000001, 0x00000000 },
    { 0x10004, 0x00fff807, 0x80000000 },
    { 0x10010, 0x00007001, 0xf0000000 },
    { 0x10018, 0x00007001, 0xf0000000 },
    { 0x1001c, 0x00007001, 0xf0000000 },
    { 0x10020, 0x00000003, 0x800000f0 },
    { 0x10024, 0x0010371f, 0x00000000 },
    { 0x10028, 0x000000ff, 0x00000000 },
    { 0x1002c, 0x000000ff, 0x00000000 },
    { 0x10030, 0x000000ff, 0x00000000 },
    { 0x10038, 0x00000003, 0x800000f0 },
    { 0x1003c, 0x0010371f, 0x00000000 },
    { 0x10050, 0x00000000, 0x00000003 },
    { 0x10054, 0x00007001, 0xf0000000 },
    { 0x10058, 0x00007001, 0xf0000000 },
    { 0x1005c, 0x00007001, 0xf0000000 },
    { 0x10060, 0x00000003, 0x00000000 },
    { 0x10064, 0x00000003, 0x800000f0 },
    { 0x10068, 0x0010371f, 0x00000000 },
    { 0x1007c, 0x00007001, 0xf0000000 },
    { 0x10080, 0x00007001, 0xf0000000 },
    { 0x12000, 0x00000001, 0x00000000 },
    { 0x12004, 0x00000001, 0x00000000 },
    { 0x14000, 0x00000001, 0x00000000 },
    { 0x14004, 0x00007001, 0xf0000000 },
    { 0x14008, 0x00007001, 0xf0000000 },
    { 0x1400c, 0x00000003, 0x800000f0 },
    { 0x14010, 0x0010371f, 0x00000000 },
    { 0x14014, 0x000000ff, 0x00000000 },
    { 0x14018, 0x000000ff, 0x00000000 },
    { 0x1401c, 0x000000ff, 0x00000000 },
    { 0x16000, 0x00000001, 0x00000000 },
    { 0x16004, 0x00007001, 0xf0000000 },
    { 0x16008, 0x00007001, 0xf0000000 },
    { 0x1600c, 0x00000003, 0x800000f0 },
    { 0x16010, 0x0010371f, 0x00000000 },
    { 0x16014, 0x000000ff, 0x00000000 },
    { 0x16018, 0x000000ff, 0x00000000 },
    { 0x1601c, 0x000000ff, 0x00000000 },
    { 0x17000, 0x00000001, 0x00000000 },
    { 0x17004, 0x00007000, 0xf0000000 },
    { 0x17008, 0x00007002, 0xf0000000 },
    { 0x1700c, 0x00007000, 0xf0000000 },
    { 0x17010, 0x00000003, 0x800000f0 },
    { 0x17014, 0x0010371f, 0x00000000 },
    { 0x17018, 0x0000ffff, 0x00000000 },
    { 0x1701c, 0x0000ffff, 0x00000000 },
    { 0x17020, 0x0000ffff, 0x00000000 },
    { 0x17024, 0x00000000, 0x00000000 },
    { 0x1713c, 0x00007000, 0xf0000000 },
    { 0x17140, 0x00000003, 0x800000f0 },
    { 0x17144, 0x0010371f, 0x00000000 },
    { 0x17148, 0x0000ffff, 0x00000000 },
    { 0x1714c, 0x0000ffff, 0x00000000 },
    { 0x17150, 0x0000ffff, 0x00000000 },
    { 0x17154, 0x00000000, 0x00000000 },
    { 0x1726c, 0x00007000, 0xf0000000 },
    { 0x17270, 0x00000003, 0x800000f0 },
    { 0x17274, 0x0010371f, 0x00000000 },
    { 0x17278, 0x0000ffff, 0x00000000 },
    { 0x1727c, 0x0000ffff, 0x00000000 },
    { 0x17280, 0x0000ffff, 0x00000000 },
    { 0x17284, 0x00000000, 0x00000000 },
    { 0x1739c, 0x00007000, 0xf0000000 },
    { 0x173a0, 0x00000003, 0x800000f0 },
    { 0x173a4, 0x0010371f, 0x00000000 },
    { 0x173a8, 0x0000ffff, 0x00000000 },
    { 0x173ac, 0x0000ffff, 0x00000000 },
    { 0x173b0, 0x0000ffff, 0x00000000 },
    { 0x173b4, 0x00000000, 0x00000000 },
    { 0x174cc, 0x00007000, 0xf0000000 },
    { 0x174d0, 0x00000003, 0x800000f0 },
    { 0x174d4, 0x0010371f, 0x00000000 },
    { 0x174d8, 0x0000ffff, 0x00000000 },
    { 0x174dc, 0x0000ffff, 0x00000000 },
    { 0x174e0, 0x0000ffff, 0x00000000 },
    { 0x174e4, 0x00000000, 0x00000000 },
    { 0x175fc, 0x00007000, 0xf0000000 },
    { 0x17600, 0x00000003, 0x800000f0 },
    { 0x17604, 0x0010371f, 0x00000000 },
    { 0x17608, 0x0000ffff, 0x00000000 },
    { 0x1760c, 0x0000ffff, 0x00000000 },
    { 0x17610, 0x0000ffff, 0x00000000 },
    { 0x17614, 0x00000000, 0x00000000 },
    { 0x1772c, 0x00007000, 0xf0000000 },
    { 0x17730, 0x00000003, 0x800000f0 },
    { 0x17734, 0x0010371f, 0x00000000 },
    { 0x17738, 0x0000ffff, 0x00000000 },
    { 0x1773c, 0x0000ffff, 0x00000000 },
    { 0x17740, 0x0000ffff, 0x00000000 },
    { 0x17744, 0x00000000, 0x00000000 },
    { 0x1785c, 0x00007000, 0xf0000000 },
    { 0x17860, 0x00000003, 0x800000f0 },
    { 0x17864, 0x0010371f, 0x00000000 },
    { 0x17868, 0x0000ffff, 0x00000000 },
    { 0x1786c, 0x0000ffff, 0x00000000 },
    { 0x17870, 0x0000ffff, 0x00000000 },
    { 0x17874, 0x00000000, 0x00000000 },
    { 0x18000, 0x00000001, 0x00000000 },
    { 0x18004, 0x00007000, 0xf0000000 },
    { 0x18008, 0x00007002, 0xf0000000 },
    { 0x1800c, 0x00007000, 0xf0000000 },
    { 0x18010, 0x00000003, 0x800000f0 },
    { 0x18014, 0x0010371f, 0x00000000 },
    { 0x18018, 0x0000ffff, 0x00000000 },
    { 0x1801c, 0x0000ffff, 0x00000000 },
    { 0x18020, 0x0000ffff, 0x00000000 },
    { 0x18024, 0x00000000, 0x00000000 },
    { 0x1813c, 0x00007000, 0xf0000000 },
    { 0x18140, 0x00000003, 0x800000f0 },
    { 0x18144, 0x0010371f, 0x00000000 },
    { 0x18148, 0x0000ffff, 0x00000000 },
    { 0x1814c, 0x0000ffff, 0x00000000 },
    { 0x18150, 0x0000ffff, 0x00000000 },
    { 0x18154, 0x00000000, 0x00000000 },
    { 0x1826c, 0x00007000, 0xf0000000 },
    { 0x18270, 0x00000003, 0x800000f0 },
    { 0x18274, 0x0010371f, 0x00000000 },
    { 0x18278, 0x0000ffff, 0x00000000 },
    { 0x1827c, 0x0000ffff, 0x00000000 },
    { 0x18280, 0x0000ffff, 0x00000000 },
    { 0x18284, 0x00000000, 0x00000000 },
    { 0x1839c, 0x00007000, 0xf0000000 },
    { 0x183a0, 0x00000003, 0x800000f0 },
    { 0x183a4, 0x0010371f, 0x00000000 },
    { 0x183a8, 0x0000ffff, 0x00000000 },
    { 0x183ac, 0x0000ffff, 0x00000000 },
    { 0x183b0, 0x0000ffff, 0x00000000 },
    { 0x183b4, 0x00000000, 0x00000000 },
    { 0x184cc, 0x00007000, 0xf0000000 },
    { 0x184d0, 0x00000003, 0x800000f0 },
    { 0x184d4, 0x0010371f, 0x00000000 },
    { 0x184d8, 0x0000ffff, 0x00000000 },
    { 0x184dc, 0x0000ffff, 0x00000000 },
    { 0x184e0, 0x0000ffff, 0x00000000 },
    { 0x184e4, 0x00000000, 0x00000000 },
    { 0x185fc, 0x00007000, 0xf0000000 },
    { 0x18600, 0x00000003, 0x800000f0 },
    { 0x18604, 0x0010371f, 0x00000000 },
    { 0x18608, 0x0000ffff, 0x00000000 },
    { 0x1860c, 0x0000ffff, 0x00000000 },
    { 0x18610, 0x0000ffff, 0x00000000 },
    { 0x18614, 0x00000000, 0x00000000 },
    { 0x1c000, 0x01ffff87, 0xf0000000 },
    { 0x1c004, 0x0000ffff, 0x00000000 },
    { 0x1c008, 0x0000ffff, 0x00000000 },
    { 0x1c00c, 0x00000f07, 0x00000000 },
    { 0x1c010, 0x00000000, 0x00000000 },
    { 0x1c014, 0x00000000, 0x00000000 },
    { 0x1c018, 0x00000000, 0x00000000 },
    { 0x1c01c, 0x00000000, 0x00000000 },
    { 0x1c020, 0x00000000, 0x00000000 },
    { 0x1c024, 0x00000000, 0x00000000 },
    { 0x1c028, 0x00000000, 0x00000000 },
    { 0x1c02c, 0x00000000, 0x00000000 },
    { 0x1c030, 0x00000000, 0x08000000 },
    { 0x1c038, 0x00000001, 0x00000000 },
    { 0x1c040, 0x0000ffff, 0x00000000 },
    { 0x1e000, 0x00000001, 0x00000000 },
    { 0x1e004, 0x00007000, 0xf0000000 },
    { 0x1e008, 0x00007002, 0xf0000000 },
    { 0x1e00c, 0x00007000, 0xf0000000 },
    { 0x1e010, 0x00000003, 0x800000f0 },
    { 0x1e014, 0x0010371f, 0x00000000 },
    { 0x1e018, 0x0000ffff, 0x00000000 },
    { 0x1e01c, 0x0000ffff, 0x00000000 },
    { 0x1e020, 0x0000ffff, 0x00000000 },
    { 0x1e024, 0x00000000, 0x00000000 },
    { 0x1e13c, 0x00007000, 0xf0000000 },
    { 0x1e140, 0x00000003, 0x800000f0 },
    { 0x1e144, 0x0010371f, 0x00000000 },
    { 0x1e148, 0x0000ffff, 0x00000000 },
    { 0x1e14c, 0x0000ffff, 0x00000000 },
    { 0x1e150, 0x0000ffff, 0x00000000 },
    { 0x1e154, 0x00000000, 0x00000000 },
    { 0x1e26c, 0x00007000, 0xf0000000 },
    { 0x1e270, 0x00000003, 0x800000f0 },
    { 0x1e274, 0x0010371f, 0x00000000 },
    { 0x1e278, 0x0000ffff, 0x00000000 },
    { 0x1e27c, 0x0000ffff, 0x00000000 },
    { 0x1e280, 0x0000ffff, 0x00000000 },
    { 0x1e284, 0x00000000, 0x00000000 },
    { 0x1e39c, 0x00007000, 0xf0000000 },
    { 0x1e3a0, 0x00000003, 0x800000f0 },
    { 0x1e3a4, 0x0010371f, 0x00000000 },
    { 0x1e3a8, 0x0000ffff, 0x00000000 },
    { 0x1e3ac, 0x0000ffff, 0x00000000 },
    { 0x1e3b0, 0x0000ffff, 0x00000000 },
    { 0x1e3b4, 0x00000000, 0x00000000 },
    { 0x1e4cc, 0x00007000, 0xf0000000 },
    { 0x1e4d0, 0x00000003, 0x800000f0 },
    { 0x1e4d4, 0x0010371f, 0x00000000 },
    { 0x1e4d8, 0x0000ffff, 0x00000000 },
    { 0x1e4dc, 0x0000ffff, 0x00000000 },
    { 0x1e4e0, 0x0000ffff, 0x00000000 },
    { 0x1e4e4, 0x00000000, 0x00000000 },
    { 0x1e5fc, 0x00007000, 0xf0000000 },
    { 0x1e600, 0x00000003, 0x800000f0 },
    { 0x1e604, 0x0010371f, 0x00000000 },
    { 0x1e608, 0x0000ffff, 0x00000000 },
    { 0x1e60c, 0x0000ffff, 0x00000000 },
    { 0x1e610, 0x0000ffff, 0x00000000 },
    { 0x1e614, 0x00000000, 0x00000000 },
    { 0x1f014, 0x00000001, 0x00000000 },
    { 0x1f01c, 0x00000001, 0x00000000 },
    { 0x1f020, 0x00000001, 0x00000000 },
    { 0x1f028, 0x00000001, 0x00000000 },
    { 0x23000, 0x00007000, 0xf0000000 },
    { 0x23008, 0x00007000, 0xf0000000 },
    { 0x23138, 0x00007000, 0xf0000000 },
    { 0x23140, 0x00007000, 0xf0000000 },
    { 0x23270, 0x00007000, 0xf0000000 },
    { 0x23278, 0x00007000, 0xf0000000 },
    { 0x33000, 0x00000001, 0x00000000 },
    { 0x33004, 0x00007003, 0xf0000000 },
    { 0x33008, 0x00007001, 0xf0000000 },
    { 0x3300c, 0x00007001, 0xf0000000 },
    { 0x33010, 0x00000003, 0x800000f0 },
    { 0x33014, 0x0010371f, 0x00000000 },
    { 0x34000, 0x00000001, 0x00000000 },
    { 0x34004, 0x00007000, 0xf0000000 },
    { 0x36000, 0x00000001, 0x00000000 },
    { 0x36004, 0x00007001, 0xf0000000 },
    { 0x36008, 0x00007001, 0xf0000000 },
    { 0x3600c, 0x00007001, 0xf0000000 },
    { 0x36010, 0x00000003, 0x800000f0 },
    { 0x36014, 0x0010371f, 0x00000000 },
    { 0x36018, 0x000000ff, 0x00000000 },
    { 0x3601c, 0x000000ff, 0x00000000 },
    { 0x36020, 0x000000ff, 0x00000000 },
    { 0x38004, 0x00007002, 0xf0000000 },
    { 0x48000, 0x00007000, 0xf0000000 },
    { 0x48004, 0x00007001, 0xf0000000 },
    { 0x48010, 0x00000003, 0x800000f0 },
    { 0x48014, 0x0010371f, 0x00000000 },
    { 0x48028, 0x00000000, 0x0000000f },
    { 0x4818c, 0x00007001, 0x00000000 },
    { 0x48198, 0x00007000, 0xf0000000 },
    { 0x4d000, 0x00000001, 0x00000000 },
    { 0x4d004, 0x00007003, 0xf0000000 },
    { 0x4d008, 0x00007001, 0xf0000000 },
    { 0x4d00c, 0x00007001, 0xf0000000 },
    { 0x4d110, 0x00000003, 0x00000000 },
    { 0x50000, 0x00000001, 0x00000000 },
    { 0x50004, 0x00000001, 0x00000000 },
    { 0x50008, 0x00000001, 0x00000000 },
    { 0x5000c, 0x00000001, 0x00000000 },
    { 0x50010, 0x00000001, 0x00000000 },
    { 0x50014, 0x00000001, 0x00000000 },
    { 0x52000, 0x7e2da401, 0x00000000 },
    { 0x52008, 0x0fffffff, 0x00000000 },
    { 0x52010, 0x0000ffff, 0x00000000 },
    { 0x52018, 0x00000211, 0x00000000 },
    { 0x64000, 0x00007001, 0xf0000000 },
    { 0x64004, 0x00000003, 0x800000f0 },
    { 0x64008, 0x0010371f, 0x00000000 },
    { 0x6400c, 0x000000ff, 0x00000000 },
    { 0x64010, 0x000000ff, 0x00000000 },
    { 0x64014, 0x000000ff, 0x00000000 },
    { 0x65000, 0x00007001, 0xf0000000 },
    { 0x65004, 0x00000003, 0x800000f0 },
    { 0x65008, 0x0010371f, 0x00000000 },
    { 0x6500c, 0x000000ff, 0x00000000 },
    { 0x65010, 0x000000ff, 0x00000000 },
    { 0x65014, 0x000000ff, 0x00000000 },
    { 0x66000, 0x00007001, 0xf0000000 },
    { 0x66004, 0x00000003, 0x800000f0 },
    { 0x66008, 0x0010371f, 0x00000000 },
    { 0x6600c, 0x000000ff, 0x00000000 },
    { 0x66010, 0x000000ff, 0x00000000 },
    { 0x66014, 0x000000ff, 0x00000000 },
    { 0x6a000, 0x00000001, 0x00000000 },
    { 0x6b000, 0x00000001, 0x00000000 },
    { 0x6b004, 0x00fff807, 0x80000000 },
    { 0x6b010, 0x00007000, 0xf0000000 },
    { 0x6b014, 0x00007002, 0xf0000000 },
    { 0x6b01c, 0x00007000, 0xf0000000 },
    { 0x6b024, 0x00007002, 0xf0000000 },
    { 0x6b028, 0x00007000, 0xf0000000 },
    { 0x6b02c, 0x00007000, 0xf0000000 },
    { 0x6b038, 0x00000003, 0x800000f0 },
    { 0x6b03c, 0x0010371f, 0x00000000 },
    { 0x6b040, 0x0000ffff, 0x00000000 },
    { 0x6b044, 0x0000ffff, 0x00000000 },
    { 0x6b048, 0x0000ffff, 0x00000000 },
    { 0x6c014, 0x00000001, 0x00000000 },
    { 0x6c01c, 0x00000001, 0x00000000 },
    { 0x6c020, 0x00000001, 0x00000000 },
    { 0x6c028, 0x00000001, 0x00000000 },
    { 0x6f000, 0x00000001, 0x00000000 },
    { 0x6f004, 0x00007001, 0xf0000000 },
    { 0x6f00c, 0x00000001, 0x00000000 },
    { 0x6f010, 0x00000001, 0x00000000 },
    { 0x6f014, 0x00000003, 0x800000f0 },
    { 0x6f018, 0x0010371f, 0x00000000 },
    { 0x6f02c, 0x00007001, 0xf0000000 },
    { 0x6f030, 0x00007001, 0xf0000000 },
    { 0x6f034, 0x00007001, 0xf0000000 },
    { 0x71000, 0x00000001, 0x00000000 },
    { 0x71004, 0x00007001, 0x00000000 },
    { 0x7100c, 0x00007001, 0xf0000000 },
    { 0x71018, 0x00007001, 0xf0000000 },
    { 0x71028, 0x00000003, 0x00000000 },
    { 0x71154, 0x00007001, 0xf0000000 },
    { 0x73000, 0x00000001, 0x00000000 },
    { 0x73004, 0x00007001, 0xf0000000 },
    { 0x73008, 0x00007001, 0xf0000000 },
    { 0x75000, 0x00000001, 0x00000000 },
    { 0x75004, 0x00fff007, 0x80000000 },
    { 0x75010, 0x00007003, 0xf0000000 },
    { 0x75018, 0x00007003, 0xf0000000 },
    { 0x7501c, 0x00007001, 0xf0000000 },
    { 0x75020, 0x00007001, 0xf0000000 },
    { 0x75024, 0x00000003, 0x800000f0 },
    { 0x75028, 0x0010371f, 0x00000000 },
    { 0x7502c, 0x000000ff, 0x00000000 },
    { 0x75030, 0x000000ff, 0x00000000 },
    { 0x75034, 0x000000ff, 0x00000000 },
    { 0x7505c, 0x00007003, 0xf0000000 },
    { 0x75064, 0x00007003, 0xf0000000 },
    { 0x7506c, 0x00000003, 0x800000f0 },
    { 0x75070, 0x0010371f, 0x00000000 },
    { 0x75084, 0x00000003, 0x800000f0 },
    { 0x75088, 0x0010371f, 0x00000000 },
    { 0x7509c, 0x00007003, 0xf0000000 },
    { 0x750a0, 0x00000003, 0x800000f0 },
    { 0x750a4, 0x0010371f, 0x00000000 },
    { 0x750b8, 0x00007001, 0xf0000000 },
    { 0x750cc, 0x00007003, 0xf0000000 },
    { 0x76000, 0x01ffff87, 0xf0000000 },
    { 0x76004, 0x0000ffff, 0x00000000 },
    { 0x76008, 0x0000ffff, 0x00000000 },
    { 0x7600c, 0x00000f07, 0x00000000 },
    { 0x76010, 0x00000000, 0x00000000 },
    { 0x76014, 0x00000000, 0x00000000 },
    { 0x76018, 0x00000000, 0x00000000 },
    { 0x7601c, 0x00000000, 0x00000000 },
    { 0x76020, 0x00000000, 0x00000000 },
    { 0x76024, 0x00000000, 0x00000000 },
    { 0x76028, 0x00000000, 0x00000000 },
    { 0x7602c, 0x00000000, 0x00000000 },
    { 0x76030, 0x00000000, 0x08000000 },
    { 0x76038, 0x00000001, 0x00000000 },
    { 0x76040, 0x0000ffff, 0x00000000 },
    { 0x77000, 0x00000001, 0x00000000 },
    { 0x77004, 0x00fff807, 0x80000000 },
    { 0x77010, 0x00007003, 0xf0000000 },
    { 0x77018, 0x00007003, 0xf0000000 },
    { 0x7701c, 0x00007001, 0xf0000000 },
    { 0x77020, 0x00007001, 0xf0000000 },
    { 0x77024, 0x00000003, 0x800000f0 },
    { 0x77028, 0x0010371f, 0x00000000 },
    { 0x7702c, 0x000000ff, 0x00000000 },
    { 0x77030, 0x000000ff, 0x00000000 },
    { 0x77034, 0x000000ff, 0x00000000 },
    { 0x7705c, 0x00007003, 0xf0000000 },
    { 0x77064, 0x00007003, 0xf0000000 },
    { 0x7706c, 0x00000003, 0x800000f0 },
    { 0x77070, 0x0010371f, 0x00000000 },
    { 0x77084, 0x00000003, 0x800000f0 },
    { 0x77088, 0x0010371f, 0x00000000 },
    { 0x7709c, 0x00007003, 0xf0000000 },
    { 0x770a0, 0x00000003, 0x800000f0 },
    { 0x770a4, 0x0010371f, 0x00000000 },
    { 0x770b8, 0x00007001, 0xf0000000 },
    { 0x770cc, 0x00007003, 0xf0000000 },
    { 0x7d050, 0x00fff007, 0x80000000 },
    { 0x7d054, 0x00fff007, 0x80000000 },
    { 0x7d058, 0x00fff007, 0x80000000 },
    { 0x7d06c, 0x00fff007, 0x80000000 },
    { 0x8c000, 0x00007001, 0xf0000000 },
    { 0x8c004, 0x00007001, 0xf0000000 },
    { 0x8c008, 0x00007001, 0xf0000000 },
    { 0x8c00c, 0x00007001, 0xf0000000 },
    { 0x8c010, 0x00007001, 0xf0000000 },
    { 0x8c014, 0x00007001, 0xf0000000 },
    { 0x8d000, 0x00000001, 0x00000000 },
    { 0x8d004, 0x00fff007, 0x80000000 },
    { 0x8d010, 0x00007000, 0xf0000000 },
    { 0x8d014, 0x00007002, 0xf0000000 },
    { 0x8d01c, 0x00007000, 0xf0000000 },
    { 0x8d024, 0x00007002, 0xf0000000 },
    { 0x8d028, 0x00007000, 0xf0000000 },
    { 0x8d02c, 0x00007000, 0xf0000000 },
    { 0x8d038, 0x00000003, 0x800000f0 },
    { 0x8d03c, 0x0010371f, 0x00000000 },
    { 0x8d040, 0x0000ffff, 0x00000000 },
    { 0x8d044, 0x0000ffff, 0x00000000 },
    { 0x8d048, 0x0000ffff, 0x00000000 },
    { 0x8d058, 0x00007001, 0xf0000000 },
    { 0x8e000, 0x00000001, 0x00000000 },
    { 0x8e014, 0x00000001, 0x00000000 },
    { 0x8e01c, 0x00000001, 0x00000000 },
    { 0x8e020, 0x00000001, 0x00000000 },
    { 0x9000c, 0x00007001, 0xf0000000 },
};
