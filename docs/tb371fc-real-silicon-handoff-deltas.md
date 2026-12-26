# TB371FC Real-Silicon (`kexec` Handover) vs QEMU Model Deltas

Clean-room hardware observations captured directly from physical Lenovo TB371FC
(Snapdragon 870 / SM8250-AC) after zero-flash Linux 7.3.11 `tb-bootmenu` `kexec`
into Route A Phase 2A XNU, using strictly read-only peripheral probes streamed
live over the USB1 HS DWC3 CDC-ACM console (`1209:371f`).

No device serial numbers, OEM keys, or proprietary binaries are included.

## 1. Apps SMMU (`0x15000000`)

| Register / State | Real Silicon (`kexec` entry) | Current `qemu-tb371fc` Model |
|---|---|---|
| `IDR0` (`+0x20`) | `0x4c017e57` (**87 SMRs**, `NUMSMRG=0x57`) | `0x4a015e80` (128 SMRs) |
| `IDR1` (`+0x24`) | `0x6000004a` (**74 CBs**, `NUMCB=0x4a`) | `0x60000060` (96 CBs) |
| `IDR2` (`+0x28`) | `0x00005111` | `0x00001f55` |
| `IDR7` (`+0x3c`) | `0x00000024` | `0x00000000` |
| `sCR0` (`+0x00`) | Active (`CLIENTPD=0`, `USFCFG=1`, `FB=1`, `0x00200400`) | `0x00000101` |
| Live SMR count | **26 valid SMRs** preserved across Linux `kexec` | 0–1 valid SMRs by default |
| USB1 (`SID=0x0000`) | `SMR[27]`, exclusive `cb=12`, **`SCTLR=0x67`** (Stage-1 active) | Unmapped (`slot=0 cb=95 old_sctlr=0`) |
| MDSS (`SID=0x0820 mask=0x0402`) | `SMR[4]`, `cb=73`, `CBAR=0x00010000`, **`SCTLR=0x00000000`** (identity bypass keeping firmware FB alive) | Not pre-populated in `SMR[4]` |
| UFS (`SID=0x04e0`, `0x00e0`) | `SMR[2]` & `SMR[3]` **share `cb=6`** (`SCTLR=0x67`) | `ufs-smmu-handoff=on` uses `SMR[127]`, `cb=95`, disabled Stage-1 |
| SDCC2 (`SID=0x04a0`) | `SMR[0]`, `cb=8`, `SCTLR=0x67` | Not pre-populated |
| SPI14 (`SID=0x0063`) | `SMR[6]`, `cb=1`, `SCTLR=0x67` | Not pre-populated |

**Implication for QEMU**: An opt-in `kexec`-handoff SMMU profile (with USB1 `SID=0x0000` in an active Stage-1 CB and UFS `0x0e0`/`0x4e0` sharing a CB) would catch guest DMA drivers that forget surgical per-stream bypass (`CBA2R=1, CBAR=1<<16, SCTLR=0`).

## 2. SPMI PMIC Arbiter v5 & ADC5 (`0x0c400000` / `0x0c440000` / `0x0e600000`)

| Field | Real Silicon | Current `qemu-tb371fc` (`spmi-profile=reference,adc5-reference=on`) |
|---|---|---|
| `ARB_VER` (`0x0c440000`) | **`0x50010000`** (PMIC Arb v5.1) | `0x50000000` (v5.0) |
| `MAX_APIDS` | `512` | `512` |
| `PM8150_PON` (`ppid=0x008`) | `apid=13`, `owner=EE0`, `rev=0x00.0x11`, **`type=0x01`, `sub=0x04`**, `rt=0x04` | `apid=59`, `type=0x08`, `sub=0x04` |
| `PM8150_GPIO6` (`ppid=0x0c5`) | `apid=25`, `owner=EE0`, `rev=0x02.0x01`, `type=0x10`, `sub=0x11`, `rt=0x01`, `mode=0x00`, `en=0x80` | `apid=26`, `rev=0x00.0x00`, `type=0x10`, `sub=0x11`, `rt=0x01` |
| `PM8150_ADC5` (`ppid=0x031`) | `apid=15`, `owner=EE0`, `rev=0x01.0x02`, `type=0x08`, **`sub=0x30`** | `apid=18`, `type=0x08`, **`sub=0x09`** |
| `PM8150B_ADC5` (`ppid=0x231`) | `apid=44`, `owner=EE0`, `rev=0x00.0x01`, `type=0x08`, **`sub=0x28`** | `apid=16`, `type=0x08`, **`sub=0x09`** |
| `PM8150L_ADC5` (`ppid=0x431`) | `apid=76`, `owner=EE0`, `rev=0x01.0x02`, `type=0x08`, **`sub=0x30`** | `apid=19`, `type=0x08`, **`sub=0x09`** |
| Live EE0 ADC5 conversion | `DIE_TEMP(0x06)` `raw=0x251f` (9503), `VPH_PWR(0x83)` `raw=0x5018` (20504) | `DIE_TEMP` `raw=0x24bf` (9407), `VPH_PWR` `raw=0x4c44` (19524) |

**Implication for QEMU**: Guest drivers gated strictly on `type=0x08 && sub=0x09` pass in QEMU but miss real PM8150/B/L silicon (`sub=0x30`/`0x28`). Similarly `PM8150_PON` reports `type=0x01` on real silicon, not `0x08`.

## 3. QUPv3 Wrapper 2 / SPI14 Novatek Touch (`0x00880000` / `0x008c0000`)

| Field | Real Silicon (Tianma panel, `GPIO82=1`) | Current `qemu-tb371fc` (`nt36532-reference=on`) |
|---|---|---|
| `QUP2_VER` | `0x20050000` | `0x20050000` |
| `SE14 FW_REV` | `0x00000101` (`proto=1` SPI) | `0x00000100` |
| `IF_DIS` | `0x0000` (FIFO PIO enabled) | `0x0000` |
| `HW_P0` | `0x201029e4` | `0x20100000` |
| `M_CLK` at `kexec` | `0x00000011` (`CLK_EN=1, DIV=1`) | `0x00000000` |
| Novatek `TRIM(0x1fb104)` | `20 00 00 32 65 03` (`NT36532`) | `ff ff ff 32 65 03` |
| Novatek `ENB_CASC(0x1fb12c)` | **`0x02`** (dual-chip cascade) | **`0x01`** |

## 4. SDCC2 microSD (`0x08804000`)

- Real `CAP0 = 0x322dc8b2` (current QEMU `sdcc2-reference=on` reports `0x116834b4`).
- Real `GPIO14 = 1` (card present).
- After Linux 7.3.11 `sdhci_msm` shutdown during `kexec`, `PWR=0x00`, `GPIO75=0` (BH201 redriver power off), and RPMh LDO rails `vreg_l9c_2p7` / `vreg_l6c_2p9` are powered off (`PRESENT=0x020800f0`, `CMD`/`DAT[3:0]` all low, `CMD8` hits `CMD_TIMEOUT_ERR` `INT_STAT=0x00018000` even after asserting `GPIO75=HIGH` and `PWR=0x0d`).

## 5. UFS Host Controller (`0x01d84000`)

- At `kexec` entry: `GCC_UFS_PHY_GDSCR = 0xf8282000` (`PWR_ON=1`), while `GCC_UFS_PHY_AHB_CBCR = 0x80000000` and `GCC_UFS_PHY_AXI_CBCR = 0x80000220` (`CLK_OFF=1`).
- After ungating `GCC_UFS_PHY_{AHB,AXI,UNIPRO,AGGRE}`, all clocks come up cleanly (`AHB=0x00000001`, `AXI=0x00000221`, `UNIPRO=0x00000221`, `AGGRE=0x00000001`) and live UFS HC reports:
  - `VER = 0x00000300` (UFSHCI 3.0)
  - `CAP = 0x1587031f`
  - **`HCE = 0x0000`**, **`HCS = 0x00000008`** (`UCRDY=1`, link disabled by Linux `ufshcd_shutdown`).
- **Implication for QEMU**: `ufs-boot-handoff-reference=on` models an active `HCE=1, HCS=0xf` link, which differs from real Linux `kexec` handover (`HCE=0`, clocks gated). Modeling a cold-post-shutdown handover option helps verify full UFSHCI + QMP PHY bring-up.

## 6. Adreno 650 GPU (`0x03d00000` / `0x03d90000`)

- `QFPROM` (`0x00784198`) reports SM8250-AC speed bin 2 (`bits[7:5]` of byte `+0x19b`).
- `GCC_GPU_CFG_AHB_CBCR` (`0x71004`) is already `0x00000001` at `kexec`.
- `GPUCC`: `CX_GDSCR (0x106c) = 0x00282001` (`PWR_ON=0`, `SW_COLLAPSE=1`), `HLOS1_SMMU (0x5000) = 0x80000000`, `AHB_CLK (0x1078) = 0x80000000`, `CX_GMU_CBCR (0x1098) = 0x80004ff0` (`WAKE=0xf`, `SLEEP=0xf`, `NOC_HANDSHAKE_FSM_EN=1`, `CLK_OFF=1`).

## 7. QUPv3 Wrapper 0 / UART6 (QCA6390 Bluetooth) & PCIe0 (QCA6390 Wi-Fi)

- **Model gap in `qemu-tb371fc`**: `QUP0` (`0x009c0000`) and `SE6 UART6` (`0x00998000`) are not currently mapped on the `tb371fc` machine.
- On real silicon after `GCC_QUPV3_WRAP0_S6` vote (`S6_CBCR=0x00004220`):
  - `QUP0_VER = 0x20050000`
  - `UART6 FW_REV = 0x00000203` (`proto=2` UART)
  - `UART6 ST = 0x00000000`, `HW_P0 = 0x20102864`
- `PCIe0` (`0x01c00000`): at `kexec` entry, `GCC_PCIE_0_GDSCR = 0x00282001` (`PWR_ON=0`) and `CFG`/`AUX`/`MST`/`SLV`/`PIPE` CBCRs all report `CLK_OFF=1`.

## 8. Phase 2C Real-Silicon `cmd-db`, Apps RSC DRV2, KGSL SMMU & Cold Storage Deltas

### 8.1 `cmd-db` (`0x80860000`) & Apps RSC DRV2 (`0x18220000`)

| Field / Resource | Real Silicon (SM8250-AC) | Current `qemu-tb371fc` (`rpmh-profile=reference`) |
|---|---|---|
| `cmd-db` slave layout | 4 slave sections: `ARC` (`slv=3`, 22 entries + 10 `.mol` entries), `BCM` (`slv=5`, 37 entries), `VRM` (`slv=4`, 66 entries, `aux_len=4`) | `ARC` (8 entries), `VRM` (62 entries, `aux_len=0`), `BCM` |
| VRM address stride | **`0x100`** (`0x040000`, `0x040100`, ...) | **`0x10`** (`0x04e000`, `0x04e010`, ...) |
| `cx.lvl` (`ARC`) | `0x030000`, `lvls=[0,16,64,128,192,256,320,384,416]`, `cx.mol=64` | `0x03e010`, `lvls=[0,16,48,64,128,...,480]` |
| `mx.lvl` / `gfx.lvl` / `qphy.lvl` | `0x030010` (`mol=256`), `0x030050` (`mol=48`), `0x030090` (`[0,32]`, `mol=32`) | `0x03e020`, `0x03e040`, `qphy.lvl` absent |
| Key VRM addresses | `smpa4=0x040000`, `ldoa17=0x040c00`, `ldoc6=0x040f00`, `ldoc9=0x041100`, `ldoa5=0x041800`, `ldoa6=0x041a00`, `ldoa9=0x041b00` | `0x04e080`, `0x04e1f0`, `0x04e2e0`, `0x04e310`, `0x04e130`, `0x04e140`, `0x04e170` |
| `APPS-RSC-DRV2` `DRV_ID (+0x0)` | **`0x00020000`** (RSC v2.0) | `0x00020700` (2.7 ABI) |
| `APPS-RSC-DRV2` `CFG (+0xc)` / `IRQ_EN` | `CFG=0x800c8104`, `IRQ_EN=0x00000003` (TCS0..7 idle) | `CFG=0x80008208`, `IRQ_EN=0x00000000` |

### 8.2 Adreno 650 GPU CX Power-Up, KGSL SMMU (`0x03da0000`) & GMU (`0x03d6a000`)

- After voting `cx.lvl=3` (SVS=128) via Apps RSC DRV2 AMC and clearing `SW_COLLAPSE` on `GPUCC CX_GDSCR (0x106c)`:
  - `CX_GDSCR = 0xf8282000`, `CX_GDS_HW_CTRL (0x1540) = 0x80001fe0`.
  - After configuring `gpu_cc_gmu_clk_src (0x1120)` to GPLL0_DIV/1.5 (`GMU_RCG=0x00000002`), all CX clocks come up cleanly with `CLK_OFF=0`: `AHB=0x00000001`, `HLOS1_SMMU=0x00000001`, `CX_GMU=0x00004ff1`, `CXO=0x00000001`, `CXO_AON=0x00000000` (in QEMU, `HLOS1_SMMU` and `AHB` stay `CLK_OFF=1` under default clock parent constraints).
  - Real **KGSL SMMU (`0x03da0000`)**: `sCR0=0x00200400`, **`IDR0=0x4c017e06` (6 SMRs)**, **`IDR1=0x20000005` (5 CBs)**, `IDR2=0x00005511`, `IDR7=0x00000024`.
  - Real **Adreno 650 GMU (`0x03d6a000`)**: `GMU_CM3_SYSRESET (0x14000) = 0x00000001`, `FW_INIT (0x14070) = 0x00000000`, `ALWAYS_ON_COUNTER_L (0x14220)` ticks live at 19.2 MHz (`0x00007354`), `HFI_CTRL_STATUS (0x14600) = 0`, `AO_HOST_INTERRUPT_STATUS (0x24c14) = 0`.

### 8.3 Cold UFS 3.0 & RPMh-Powered SDCC2 Behavior

- **UFS 3.0**: With all 5 VRM rails (`ldoa5/9/6/17`, `smpa4`) + `qphy.lvl=1` enabled via Apps RSC DRV2 and `GCC_UFS_PHY_*` ungated, `QMP PHY` reports `PCS_RDY=0x000d` and `DME_LINK_STARTUP` succeeds on attempt 0 (`res=0x00`, `HCS=0x0000000f`). Read-only JEDEC Query Unit Descriptor (`idn=2, idx=0`) returns `len=45, en=1, blk_bytes=4096, blocks=30693376` (`245,547,008` 512 B sectors); Device Descriptor length is `0x59` (89 bytes, rejecting 64-byte requests with `0xf6 INVALID_LENGTH`). First SCSI `TUR` after cold link returns `CHECK CONDITION` with `SK=0x06 ASC=0x29 ASCQ=0x00` (Power-On/Reset Unit Attention).
- **SDCC2**: Enabling `ldoc9` & `ldoc6` (2960 mV, HPM=7) via Apps RSC DRV2 brings `PRESENT` from `0x020800f0` to `0x03f800f0`. Real 1 TB SDXC card initializes cleanly via 1-bit PIO (`CMD8=0x1aa`, `ACMD41` with `HCS|XPC` `0x50300000` -> `OCR=0xc0ff8000` in 15 iterations, `CSD` `1,999,749,120` 512 B sectors, `CMD17` LBA 0 `0x55aa` protective MBR GPT).
