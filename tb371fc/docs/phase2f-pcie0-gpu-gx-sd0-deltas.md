# TB371FC Phase 2F Calibration Deltas: SM8250 PCIe0 v2.7.0 / QMP PHY, GPU RSCC/PDC GX Boundary, and SDCC2 `rootdev=sd0`

Clean-room summary of QEMU `tb371fc` vs. upstream Linux 7.3.11 (`sm8250-lenovo-tb371fc.dts`, `phy-qcom-qmp-pcie.c`, `pcie-qcom.c`, `gcc-sm8250.c`, `a6xx_gmu.c`) and prior real-silicon Lenovo TB371FC observations captured during Phase 2F (zero private identifiers, serial numbers, Bluetooth MACs, or Apple binaries).

## 1. SM8250 PCIe0 RC (`0x01c00000`) & QMP Gen3x1 PHY (`0x01c06000`)

| Area | QEMU `tb371fc` Current Behavior | Upstream Linux 7.3.11 / Real SM8250-AC Silicon |
| --- | --- | --- |
| `PARF` `v2.7.0` DBI/ATU/SLV registers | `hw/pci-host/qcom-sm8250-pcie.c` models only `PARF_DBI_BASE_ADDR_V2 (0x350) = 0x00000000` and `PARF_SLV_ADDR_SPACE_SIZE_V2 (0x358) = 0x04000000`; omits `0x354`, `0x35c` (`SLV_ADDR_SPACE_SIZE_V2_HI`), `0x634` (`PARF_ATU_BASE_ADDR`), and `0x638` | `pcie-qcom.c` `qcom_pcie_init_2_7_0()` writes `0x350 = 0x60000000`, `0x354 = 0`, `0x634 = 0x60001000`, `0x638 = 0`, `0x358 = 0`, `0x35c = 0x80000000`, clears `PARF_SYS_CTRL[29]` & `PARF_PM_CTRL[5]`, sets `PARF_MHI_CLOCK_RESET_CTRL[4]` & `PARF_AXI_MSTR_WR_ADDR_HALT_V2[31]` |
| `QMP` Gen3x1 RC PHY table (`qcom-sm8250-pcie-phy.inc`) | Requires all 99 whitelisted register offsets to be written (including `0x574` `RX_MODE_00_HIGH`, plus `0x840=0x03`, `0x800=0x00`, `0x844=0x03`) before releasing `PHYSTATUS` bit 6 | Upstream Linux 7.3.11 `sm8250_qmp_pcie_*` + `sm8250_qmp_gen3x1_pcie_*` defines 95 register writes (omitting `0x574`) plus `QPHY_PCS_POWER_DOWN_CONTROL (0x840) = 0x03`, `QPHY_SW_RESET (0x800) = 0`, `QPHY_START_CTRL (0x844) = 0x03` |
| `GCC_PCIE_0_PIPE_CLK` enable ordering | Model allows voting `APCS_VOTE_1` bit 4 (`0x52008`) after `SW_RESET = 0` and `START_CTRL = 0x03` (`PCS_STATUS` `0x814` still holds `PHY_NOT_READY` until `QCOM_PCIE_PIPE` is voted ON) | Real silicon (`qmp_pcie_power_on()`) requires `GCC_PCIE_0_PIPE_CLK` (`BRANCH_HALT_SKIP`) voted ON **before** `SW_RESET = 0` and `START_CTRL = 0x03`, or `PHYSTATUS` stays asserted (`PCS_STATUS = 0x0069`) |
| `GCC_PCIE_0_AUX_CLK_SRC` (`0x6b038`) | Accepts either 1 MHz MND or 19.2 MHz TCXO | Upstream `gcc-sm8250.c` `ftbl_gcc_pcie_0_aux_clk_src` (`CMD_RCGR = 0x6b038`) supports 9.6 MHz and 19.2 MHz (`BI_TCXO / 1`, `CFG_RCGR = 0x1`, MND bypassed) |
| Auxiliary PCIe PHY GCC BCRs | `qcom-sm8250-gcc-data.inc` maps `0x6c028` (`GCC_PCIE_0_PHY_NOCSR_COM_PHY_BCR`), `0x6f000` (`GCC_PCIE_PHY_BCR`), `0x6f00c`, and `0x6f010`, but `hw/arm/lenovo-tb371fc.c` only wires `0x6b000` (`GCC_PCIE_0_BCR`) and `0x6c01c` (`GCC_PCIE_0_PHY_BCR`) to `/machine/pcie0` (the other 4 BCRs have no downstream consumer) | Mapped in SM8250 GCC; upstream `sm8250.dtsi` binds `0x6b000` (`GCC_PCIE_0_BCR`) to `pcie0` and `0x6c01c` (`GCC_PCIE_0_PHY_BCR`) to `pcie0_phy`, while `0x6c028` (`GCC_PCIE_0_PHY_NOCSR_COM_PHY_BCR`) and `0x6f000`/`0x6f00c`/`0x6f010` are auxiliary SM8250 GCC PHY resets |
| `qphy.lvl` ARC vote | Absent from QEMU synthetic `cmd-db` | `phy@1c06000` in `sm8250-lenovo-tb371fc.dts` uses only `ldoa5` (0.88 V) and `ldoa9` (1.2 V); voting `qphy.lvl` is unnecessary and timed out (`-110`) in Phase 2D |

## 2. Adreno 650 GPU GCC, RSCC (`0x03de0000`), PDC (`0x0b290000`), and `GX` Boundary

| Area | QEMU `tb371fc` Current Behavior | Upstream Linux 7.3.11 / Real SM8250-AC Silicon |
| --- | --- | --- |
| `GCC_GPU_IREF_EN` (`0x0018c014`) vs. nonexistent `0x00171010` | `0x8c014` (`gcc_gpu_iref_en`) is already mapped in `qcom-sm8250-gcc-data.inc`; `0x71010` is unmapped (logs `unimp`/guest error if probed) | Upstream `gcc-sm8250.c` maps `gcc_gpu_iref_en` at `0x8c014` (`0x0018c014`), not `0x71010` (which does not exist in SM8250 GCC); probes should not touch `0x71010` and should use `0x8c014` or stick to `0x71004`/`0x52000`/`0x71154`/`0x7100c` |
| `GX_GDSCR` (`0x03d9100c`) & `0x03d00000` without GMU FW | With `-global qcom-gdsc.enabled-reference=on` (default `false`), `qcom-gdsc` reports `PWR_ON = 1` immediately upon `SW_COLLAPSE = 0` when `gfx.lvl` is active | Real silicon leaves `GMU_SPTPRAC_PWR_CLK_STATUS[7:6] = 0xc0` (`GX_HM_GDSC_POWER_OFF \| GX_HM_CLK_OFF`) until GMU CM3 firmware (`a650_gmu.bin`) completes `RSCC (0x03de0000)` + `PDC (0x0b290000)` handshake, `GMU_CM3_FW_INIT_RESULT == 0xbabeface`, and HFI `GX_BW_PERF_VOTE` + `GMU_OOB_GPU_SET`. `0x03d00000` is not `RBBM_CHIP_ID` and must not be read while `GX` is off. |

## 3. SDCC2 (`0x08804000`) & End-to-End `rootdev=sd0` Verification

- Phase 2C real-silicon SDCC2 calibration fixes (tightened `STATUS` error mask `0xffff8000U`, `ACMD41` `0x50300000U` + 5 ms settle, `CMD2`/`CMD9` R2 `SW_RST_CMD` + `0x01U` fallback, and dynamic `cmd-db` + Apps RSC DRV2 `ldoc9`/`ldoc6` 2960 mV enable) pass both QEMU `tb371fc` SDCC2 QTest (69 `CMD17` reads, zero writes) and full end-to-end `rootdev=sd0` + `--first-light` + `dwc3-console=1` QEMU boot from a 4 GiB GPT microSD image (`sdcc2-reference=on,rpmh-profile=reference,spmi-profile=reference,usb-reference=on`):
  - `panic: None`, `refusable_accesses: 0`, `guest_error_lines: 0`.
  - Mounted `RouteALaunchd` APFS GPT partition (`disk0`, read-only verified via `VROOT01`) and booted Apple `dyld` + `launchd` PID 1 + `/bin/bash`, `id`, `uname`, `sysctl`, `ls`, and `[p2e-hb 1..7]` with `exit(0)`.
