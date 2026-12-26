# TB371FC Phase 2D & 2E Real-Silicon vs. QEMU Calibration Deltas

Captured via zero-flash `bootmenu.once` + `kexec` runs on physical Lenovo TB371FC (SM8250-AC) over the live USB1 HS DWC3 CDC-ACM console (strictly bounded by APSS watchdog; zero storage writes; no private device identifiers, serials, MACs, or Apple binaries).

## 1. QCA6390 Bluetooth on QUPv3 Wrapper 0 SE6 (`0x00998000`)

| Area | QEMU `tb371fc` Current Behavior | Real SM8250-AC / QCA6390 Silicon |
| --- | --- | --- |
| QUP0 Wrapper / SE6 UART6 | Opt-in `qcom-sm8250-geni-hs` (`-global qcom-sm8250-geni-hs.enabled-reference=on`); off by default (`0x00998000`/`0x009c0004` unmapped, so default probes pass `qemu-no-uart6=1`). When enabled, maps `0x00998000` + `0x009c0004` (`0x009c0000` intentionally unmapped), `HW_VER=0x20050000`, `FW_REV=0x00000201` | QUP0 `HW_VER=0x20050000`, SE6 `FW_REV=0x00000203` (protocol 2 = UART; calibration delta vs. QEMU `0x00000201`) |
| Post-`kexec` `GCC_QUPV3_WRAP0_S6_CMD_RCGR` (`0x17730`) | `CMD_RCGR` reads `0x80000000` (`RCG_ROOT_OFF` set when idle; `CFG_RCGR` `0x17734` resets to `0x00000000`) | Left at TCXO (`CMD=0x00000000`, `CFG=0x00100000`, `M/N=0`); programming RCG to 7.3728 MHz (`M=48`, `N=125`) with GENI `SER_M_CLK_CFG` divider `DIV=4` (`7.3728 MHz / (4 * 16)`) gives 0.00% error 115200 8N1 |
| `BT_EN` (GPIO21) → `SW_CTRL` (GPIO124) & `CTS` (GPIO16) | No attached BT peer | Pulsing `BT_EN` LOW 10 ms → HIGH 120 ms with `smpa4/5/6` + `smpc8` up flips `SW_CTRL` `0 -> 1` and asserts `CTS=0` |
| `QCA_EDL_GET_APPVER_CMD` (`01 00 fc 01 19`) | Not modeled | Returns 21-byte **HCI Command Complete (`0x0e`)**: `04 0e 12 01 00 fc 00 19 0c 10 00 00 00 2b 0d 00 02 00 02 0a 40` -> **`SOC_ID = 0x400a0200`** (QCA6390 rev 2.0; note `0x400a` prefix, not WCN6855 `0x400c`) |
| Standard `HCI_Reset` (`01 03 0c 00`) | Not modeled | Returns standard 7-byte Command Complete: `04 0e 04 01 03 0c 00` (status `0x00`) |

## 2. Adreno 650 GPU `GX` (`0x03d9100c`) & QFPROM (`0x00784198`)

| Area | QEMU `tb371fc` Current Behavior | Real SM8250-AC Silicon |
| --- | --- | --- |
| QFPROM GPU speed-bin (`0x00784198`, byte `0x19b` `[7:5]`) | Disabled unless `qfprom-gpu-enabled=on` with explicit `qfprom-gpu-speed-bin-word=0xhhhhhhhh` (or legacy `qfprom-gpu-speed-bin-byte` + `qfprom-gpu-isense-slope-word`) | `speed_bin = 2` |
| `GCC_DDRSS_GPU_AXI_CLK` | `0x71154` (matches upstream `gcc-sm8250.c`) | Confirmed `0x71154` (`0x71008` is unmapped) |
| `gfx.lvl` (`0x030050`) vote & `gpu_cc_gx_gmu_clk` (`0x1064`) | Synthetic `cmd-db` maps `gfx.lvl` at `0x3e040`; `qcom-gdsc` requires `enabled-reference=on`; `gx_gmu` clears `CLK_OFF` once GMU RCG runs | Real `cmd-db` maps `gfx.lvl` at `0x030050`; Apps RSC DRV2 vote `gfx.lvl=2` returns `rc=0`; `gpu_cc_gx_gmu_clk` reads `0x00000001` (`CLK_OFF=0`) |
| `GX_GDSCR` (`0x100c`), `GX_CFG_GDSCR` (`0x1010`), `GX_DOMAIN` (`0x1508`), `GMU_SPTPRAC_PWR_CLK_STATUS` (`0x14220`) without GMU firmware | `qcom-gdsc` toggles `PWR_ON` immediately when `SW_COLLAPSE=0` and `gfx.lvl` is on | Clearing `SW_COLLAPSE` transitions `0x100c: 0x00282001 -> 0x08282000`, `0x1010: 0x00088400 -> 0x01080400` (`POWER_DOWN_COMPLETE` clears, `PWR_ON` & `POWER_UP_COMPLETE` stay `0`), `0x1508 = 0x003c0001` (`CLAMP_IO=1`), `0x14220 = 0x000346e2`; confirms GMU/RSCC owns final GX power-up on real silicon (gating `0x03d00000` RBBM reads on `PWR_ON` avoids bus hangs) |

## 3. PCIe0 RC (`0x01c00000`) & QMP Gen3x1 PHY (`0x01c06000`)

| Area | QEMU `tb371fc` Current Behavior | Real SM8250-AC Silicon |
| --- | --- | --- |
| `PARF_SLV_ADDR_SPACE_SIZE` (`0x358`) & `PARF_DBI_BASE_ADDR` (`0x350`) | Strictly enforces `0x04000000` and `0x00000000` | Matches (`0x04000000` = 64 MiB `[0x60000000, 0x64000000)`, DBI offset `0x0`) |
| `GCC_PCIE_0_GDSCR` + core/aux/refgen clocks + `WAKE#` (GPIO81) | Passes when `GPLL0` or TCXO feeds `0x6f014` (`pcie_phy_refgen_clk_src`) | `gdsc=1`, all PCIe0 CBCRs and aux/refgen RCGs pass (`rcg=1/1`), `WAKE#=1` |
| `qphy.lvl` (`0x030090`) & QMP PHY `PCS_STATUS` (`0x814`) | `qphy.lvl` absent from QEMU `cmd-db`; PHY clears bit 6 after 1 ms virtual timer once all 99 registers are written | `qphy.lvl` AMC vote timed out (`rc=110`) after 6 back-to-back VRM votes; `PCS_STATUS` reads `0x0069` (PHY powered and responsive, bit 6 `PHYSTATUS` still asserted pending `qphy.lvl` + upstream SM8250 Gen3x1 `phy-qcom-qmp-pcie.c` reset/SerDes sequence) |

## 4. Phase 2E Userspace Boot & Tickless Idle DWC3 Streaming

- Real SM8250-AC silicon mounted an 80 MiB APFS `md0` RAM root, verified the static TrustCache (69 ordinary-pointer Sosetta-lowered Apple binaries), and booted Apple `dyld` + `launchd` (PID 1) at **1.91 s** from EL1 entry (`bsd_init` at 0.50 s), completing `/bin/bash`, `id`, `uname -a`, `sysctl`, `ls`, and `sleep` with `exit(0)` and bounded APSS watchdog reset (~25 s).
- On real silicon, once `launchd` jobs complete, XNU ARM64 enters tickless idle; polling DWC3 only on `\n` or infrequent timer IRQs stalls USB CDC-ACM bulk IN after 4 packets (2,048 B). Adding an atomic-guarded 4 ms / 128-packet burst drain in `dwc3_console_poll()` hooked into `boot_progress_irq()` achieved **58,269 bytes** lossless capture.
