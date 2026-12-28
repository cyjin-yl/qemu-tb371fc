# TB371FC Calibration Deltas: SM8250 PCIe0 v2.7.0 / QMP PHY, GPU RSCC/PDC GX Boundary, and SDCC2 Interface

Clean-room register and interface comparison between QEMU `tb371fc` and upstream Linux 7.3.11 (`sm8250-lenovo-tb371fc.dts`, `phy-qcom-qmp-pcie.c`, `pcie-qcom.c`, `gcc-sm8250.c`, `a6xx_gmu.c`). Runtime verification logs and boot receipts are kept outside this repository per `AGENTS.md`.

## 1. SM8250 PCIe0 RC (`0x01c00000`) & QMP Gen3x1 PHY (`0x01c06000`)

| Area | QEMU `tb371fc` Current Behavior | Upstream Linux 7.3.11 Reference |
| --- | --- | --- |
| `PARF` `v2.7.0` DBI/ATU/SLV registers | `hw/pci-host/qcom-sm8250-pcie.c` models only `PARF_DBI_BASE_ADDR_V2 (0x350) = 0x00000000` and `PARF_SLV_ADDR_SPACE_SIZE_V2 (0x358) = 0x04000000`; omits `0x354`, `0x35c` (`SLV_ADDR_SPACE_SIZE_V2_HI`), `0x634` (`PARF_ATU_BASE_ADDR`), and `0x638` | `pcie-qcom.c` `qcom_pcie_init_2_7_0()` writes `0x350 = 0x60000000`, `0x354 = 0`, `0x634 = 0x60001000`, `0x638 = 0`, `0x358 = 0`, `0x35c = 0x80000000`, clears `PARF_SYS_CTRL[29]` & `PARF_PM_CTRL[5]`, sets `PARF_MHI_CLOCK_RESET_CTRL[4]` & `PARF_AXI_MSTR_WR_ADDR_HALT_V2[31]` |
| `QMP` Gen3x1 RC PHY table (`qcom-sm8250-pcie-phy.inc`) | Requires all 99 whitelisted register offsets to be written (including `0x574` `RX_MODE_00_HIGH`, plus `0x840=0x03`, `0x800=0x00`, `0x844=0x03`) before releasing `PHYSTATUS` bit 6 | Upstream Linux 7.3.11 `sm8250_qmp_pcie_*` + `sm8250_qmp_gen3x1_pcie_*` defines 95 register writes (omitting `0x574`) plus `QPHY_PCS_POWER_DOWN_CONTROL (0x840) = 0x03`, `QPHY_SW_RESET (0x800) = 0`, `QPHY_START_CTRL (0x844) = 0x03` |
| `GCC_PCIE_0_PIPE_CLK` enable ordering | Model allows voting `APCS_VOTE_1` bit 4 (`0x52008`) after `SW_RESET = 0` and `START_CTRL = 0x03` (`PCS_STATUS` `0x814` still holds `PHY_NOT_READY` until `QCOM_PCIE_PIPE` is voted ON) | Upstream `qmp_pcie_power_on()` votes `GCC_PCIE_0_PIPE_CLK` (`BRANCH_HALT_SKIP`) ON **before** clearing `SW_RESET = 0` and writing `START_CTRL = 0x03` so the PIPE clock is active prior to `PHYSTATUS` polling |
| `GCC_PCIE_0_AUX_CLK_SRC` (`0x6b038`) | Accepts either 1 MHz MND or 19.2 MHz TCXO | Upstream `gcc-sm8250.c` `ftbl_gcc_pcie_0_aux_clk_src` (`CMD_RCGR = 0x6b038`) supports 9.6 MHz and 19.2 MHz (`BI_TCXO / 1`, `CFG_RCGR = 0x1`, MND bypassed) |
| Auxiliary PCIe PHY GCC BCRs | `qcom-sm8250-gcc-data.inc` maps `0x6c028` (`GCC_PCIE_0_PHY_NOCSR_COM_PHY_BCR`), `0x6f000` (`GCC_PCIE_PHY_BCR`), `0x6f00c`, and `0x6f010`, but `hw/arm/lenovo-tb371fc.c` only wires `0x6b000` (`GCC_PCIE_0_BCR`) and `0x6c01c` (`GCC_PCIE_0_PHY_BCR`) to `/machine/pcie0` (the other 4 BCRs have no downstream consumer) | Mapped in SM8250 GCC; upstream `sm8250.dtsi` binds `0x6b000` (`GCC_PCIE_0_BCR`) to `pcie0` and `0x6c01c` (`GCC_PCIE_0_PHY_BCR`) to `pcie0_phy`, while `0x6c028` (`GCC_PCIE_0_PHY_NOCSR_COM_PHY_BCR`) and `0x6f000`/`0x6f00c`/`0x6f010` are auxiliary SM8250 GCC PHY resets |
| `qphy.lvl` ARC vote | Absent from QEMU synthetic `cmd-db` | `phy@1c06000` in `sm8250-lenovo-tb371fc.dts` uses only `vreg_l5a_0p88` (`ldoa5`) and `vreg_l9a_1p2` (`ldoa9`); no `qphy.lvl` ARC vote is defined for this PHY |

## 2. Adreno 650 GPU GCC, RSCC (`0x03de0000`), PDC (`0x0b290000`), and `GX` Boundary

| Area | QEMU `tb371fc` Current Behavior | Upstream Linux 7.3.11 Reference |
| --- | --- | --- |
| `GCC_GPU_IREF_EN` (`0x0018c014`) vs. nonexistent `0x00171010` | `0x8c014` (`gcc_gpu_iref_en`) is already mapped in `qcom-sm8250-gcc-data.inc`; `0x71010` is unmapped (logs `unimp`/guest error if probed) | Upstream `gcc-sm8250.c` maps `gcc_gpu_iref_en` at `0x8c014` (`0x0018c014`), not `0x71010` (which does not exist in SM8250 GCC); probes should not touch `0x71010` and should use `0x8c014` or stick to `0x71004`/`0x52000`/`0x71154`/`0x7100c` |
| `GX_GDSCR` (`0x03d9100c`) & `0x03d00000` without GMU FW | With `-global qcom-gdsc.enabled-reference=on` (default `false`), `qcom-gdsc` reports `PWR_ON = 1` immediately upon `SW_COLLAPSE = 0` when `gfx.lvl` is active. The GMU rejects reads of `GMU_SPTPRAC_PWR_CLK_STATUS`. | Linux checks bits 7 and 6 (`GX_HM_CLK_OFF` and `GX_HM_GDSC_POWER_OFF`) separately from CM3 firmware initialization, HFI and OOB acknowledgements. `0x03d00000` is `CFG_DBGBUS_SEL_A` and must not be read while `GX` is off. |

The [A6xx register map](https://github.com/torvalds/linux/blob/a79543c10b2022bbe6bc557a4c2f945f3b959e9e/drivers/gpu/drm/msm/registers/adreno/a6xx_gmu.xml) uses GPU-relative DWORD offsets. With the GMU aperture at `0x03d6a000`, `0x1f8d0` maps to GMU byte offset `0x14340` (`0x03d7e340`). Offset `0x14220` maps to the always-on counter (`0x1f888`).

The GMU exposes partial feedback through read-only QOM properties
`sptprac-known-mask` and `sptprac-value`. Interpret only indicated bits.
Bit 6 is the inverse of GX GDSC power while its state is known. A disabled
reference or a request with an unknown parent cannot supply it. The
[provider notes](../tests/results/gmu-lm-config-20261130/power-clock-frontier/README.md)
explain why the GX GMU branch cannot supply bit 7 and why neither CM3
reset nor the legacy SPTPRAC control sequence supplies bits 0–5.

For component tests only, `-global tb371fc-gmu.sptprac-diagnostic=on`
accepts explicit observations on GPIO `sptprac-input` lines 0–5 for the
corresponding low fields and line 6 for bit 7. These pins have no board
driver. Supply each level, including zero, after GX power becomes known.
A power change, lost validity or machine reset discards the observations.
This mode disallows migration and snapshots. An incomplete word still
faults. Writes always fault. A complete sample does not publish firmware
status, start HFI, acknowledge GPU_SET or release the clamp.

Run `python3 tb371fc/tests/test_gmu_gx_power.py --qemu /path/to/qemu-system-aarch64 --out /fresh/directory`
with the dedicated build. The test holds CM3 in reset, compares GX and
clock feedback with GPU_SET pending, and exercises missing providers and
synthetic observations. The Phase 2I board probe checks APPS DRV2 for
`0x00020000` before sampling GMU status. The [RPMh reference](rpmh-sm8250.md)
returns `0x00020700`, so the original image exits before that read.
Neither the component test nor this exit demonstrates firmware execution.

## 3. SDCC2 (`0x08804000`) Interface & Reproducible Test Procedure

- **Interface contract**: Read-only SDCC2 initialization uses `STATUS` error mask `0xffff8000U`, `ACMD41` `0x50300000U` with 5 ms settle, `CMD2`/`CMD9` R2 `SW_RST_CMD` + `0x01U` fallback, and dynamic `cmd-db` + Apps RSC DRV2 `ldoc9`/`ldoc6` (2960 mV) power-rail enable.
- **Reproducible board test configuration**: Exercise read-only GPT microSD guest images through `tb371fc/scripts/model_only.py` (or the guarded board boot scripts) with `-M tb371fc,sdcc2-reference=on,rpmh-profile=reference,spmi-profile=reference,usb-reference=on` and an attached read-only SD card image, confirming zero write commands and clean refusal of unsupported accesses.
