# TB371FC generated device tree versus stock Android

The default tree describes a bootable subset. **Memory ownership, power and
interrupt providers, and DMA translation** have the widest gaps. Address
these before enabling more consumers. A model may expose MMIO without a
generated node. Conversely, a node alone proves neither driver binding nor
hardware behavior.

## Comparison boundary

* Stock side — [allowlisted inventory](../evidence/expansion-20261123/android-device-inventory.json)
  of the running tablet's `/sys/firmware/fdt`, 973052 bytes, SHA-256
  `5114262a0dea5ef82b53db69b3d489ddbe57040e1a50b57365e87a28d2946207`.
  It retains node paths, 10747 properties and resolved dependencies. It
  withholds 11011 property values and flags seven unresolved dependencies.
  Treat withheld data, including `/chosen` and alias values, as unknown.
* QEMU side — static expansion of [the board generator](../../hw/arm/lenovo-tb371fc.c#L532-L1135)
  at `e12448851f833044e9f080cab76b2a2b35f71ed2`, including memory fixup,
  eight CPUs, 8 GiB aperture, UFS on, default nonsecure boot and optional
  profiles off. Counts precede loader changes. No external `-dtb` is
  included; a guarded runtime `dumpdtb` at the same revision reproduces
  these 39 paths and the 25/4251/14 split. The historical
  `tb371fc-generated.dts` still has A76 CPUs and fixed UART clocks.
* The capture has 4276 paths including `/`. The generator constructs 39.
  Exactly 25 paths coincide, leaving 4251 stock-only and 14 QEMU-only
  paths. This literal diff includes renamed nodes, containers, pin states
  and disabled entries. Of the stock paths, 4097 are marked available,
  176 unavailable and three have no availability verdict.

For a more useful count, select **direct children of `/soc` with a published
`compatible` and `availability.dt_available == true`**. Match each to one
guest function by role and decoded address, even if its parent, name or
binding changed. Compare phandle targets and arguments, since numeric
phandles are local to each tree. The 464 stock entries split as follows.

| Generated description | Stock entries | Entries with `reg` | Stock names under `/soc` |
|---|---:|---:|---|
| Default, including partial matches | 12 | 11 | `interrupt-controller@17a00000`, `timer`, `timer@17c20000`, `qcom,wdt@17c10000`, `qcom,gcc@100000`, `pinctrl@f000000`, `apps-smmu@15000000`, `kgsl-smmu@3da0000`, `qcom,qupv3_1_geni_se@ac0000`, `qcom,qup_uart@a90000`, `ufshc@1d84000`, `ufsphy_mem@1d87000` |
| Optional only | 5 | 3 | `rsc@18200000` with RPMh, `qcom,smem`, `hwlock` and `syscon@1f40000` with empty SMEM, `sdhci@8804000` with SDCC2 |
| No individual counterpart | 447 | 277 | Includes separate vendor providers, logical clients and debug nodes. For example, the KGSL client wrapper shares the GPU SMMU base but has its own context children. |

These counts describe DT representation. Multiple stock nodes can share an
address or collapse into one upstream binding. In particular, QEMU's optional
`ufs-crypto-reference=on` adds the ICE range and clock to `ufshc` without
creating the stock `/soc/ufsice@1d90000` node (`qcom,ice`, `0x8000` bytes).

## Fidelity matrix input

Rows follow the [tb371fc-index hardware blocks](https://github.com/cyjin-yl/tb371fc-index/blob/main/docs/hardware.md).
Paths without a leading slash are relative to `/soc`. IRQ numbers are GIC
SPIs unless marked otherwise. **P0** affects memory safety or shared providers,
**P1** affects boot media, power management or primary interaction, and
**P2** covers additional endpoints and diagnostics. Priorities describe
dependency order for extending the tree. Keep unsupported devices unavailable.

| Priority | Block | Stock description | Generated gap and consequence |
|---|---|---|---|
| P0 | RAM and firmware reservations | `/memory` has banks `0x80000000 + 0x3bb00000` and `0xc0000000 + 0x1c0000000`. `/reserved-memory` has 35 children, 23 with `reg`, 21 with `no-map`. | `/memory@80000000` (stock path `/memory`) matches both banks. The sole default reservation covers the gap `0xbbb00000..0xbfffffff`. It omits `hyp_region@80000000` (6 MiB), `xbl_aop_region@80700000`, `removed_region@80b00000` (83 MiB), PIL regions and shared pools. Guest allocators lack those exclusions. Resolve overlapping splash and dump reservations at `0x9c000000` before assigning ownership. |
| P0 | RPMh, GCC and interconnects | `rsc@18200000` has three DRVs, IRQs 3–5, 46 immediate `rpmh-regulator-*` children and `msm_bus_apps_rsc`. `qcom,gcc@100000` consumes CX, CX-AO and MM supplies. | Default GCC covers the same `0x1f0000` bytes with fixed clock inputs. `rpmh-profile=reference` or `file` adds the matching DRVs, TCS configuration, clock child and command DB at `0x80860000`. Neither adds the regulator graph, GCC supply edges, `ad-hoc-bus` or display `rsc@af20000` (IRQ 129). Rail and bandwidth votes cannot be inferred from clock presence. |
| P0 | PDC, SPMI and PMICs | `interrupt-controller@b220000` feeds the GIC. `qcom,spmi@c440000` has five regions, `interrupts-extended` targeting PDC `<1 4>` and ten PMIC slave nodes including PM8150, B and L pairs. | Both provider nodes and the PMIC hierarchy are absent even with an SPMI model profile. This removes the parent IRQ route and discovery of PON, RTC, GPIO, ADC, temperature, charger and USB-PD children. Describe the provider chain before its consumers. |
| P0 | TLMM and wake | `pinctrl@f000000` has one 16 MiB range, IRQ 208, wake and IRQ mapping properties, and 1071 available descendants. | `pinctrl@f100000` uses three 3 MiB banks at `0xf100000`, `0xf500000`, `0xf900000`, retaining IRQ 208. No consumer pin states or wake routing. Preserve the [GPIO 28–31 reservation](hardware-gap-2026-12-22.md) and dedicated UFS reset pad when reconciling bindings. |
| P0 | Apps and GPU IOMMUs | `apps-smmu@15000000` and `kgsl-smmu@3da0000` use `qcom,qsmmu-v500`, two argument cells, TCU regions at `0x15182000` and `0x3dc2000`, and 10 + 2 TBU children. | The [generic SMMUv2 nodes](smmuv2.md) keep primary apertures and 98 + 10 interrupts. They use one SID cell and `dma-coherent`, omit TCU/TBU nodes and omit `qcom,kgsl-iommu@3da0000` with user and secure contexts. Two-cell SID/mask specifiers cannot be copied into the one-cell binding. |
| P0 | SMEM, AOP and IPC | `qcom,smem` references `smem_region@80900000` (2 MiB). `qcom,ipcc@408000` uses IRQ 229. `qcom,qmp-aop@c300000`, `qcom,glink` and `qcom,smp2p-*` describe messaging. | `smem-profile=reference-empty` adds the reservation, SMEM, TCSR syscon and hwlock only. No IPCC, AOP mailbox or remote links. The empty handoff cannot supply firmware-owned data or peers. |
| P1 | UFS and ICE | `ufshc@1d84000` uses IRQ 265, two lanes, named HCI and ICE ranges, reset pin states and HBA, L17, L6 and S4 rails. `ufsphy_mem@1d87000` has `0xe00` bytes plus ICE. `ufsice@1d90000` covers `0x8000` bytes. | HCI, IRQ and lanes match. `phy@1d87000` gives `0x1000` bytes, lacks the shared ICE range and analog supplies. Host uses GPIO 180, GCC power domain 4 and SIDs `0xe0/0x4e0` instead of the captured supply and pin graph. The capture has no published HCI `iommus` property. Its clock list also includes `core_clk_ice` (9 names versus QEMU's 8), and the remaining GCC IDs differ (`core_clk` 167 vs 162, `iface_clk` 166 vs 161, `core_clk_unipro` 179 vs 171; QEMU lane clocks are 170/168/169 versus stock 178/176/177). `ufs-crypto-reference=on` adds the host ICE range and clock only. |
| P1 | microSD | `sdhci@8804000` has IRQs 204 and 222, interface and core clocks, active and sleep pins, card detect GPIO 14, power GPIO 75 and PM8150A L9/L6 supplies. | Off by default. `sdcc2-reference=on` emits only `compatible` and the 4 KiB range. Even the enabled node lacks both IRQs and all of these resource links. |
| P1 | CPU and power management | `/cpus/cpu-map` groups cores 4+3+1. CPUs use `qcom,kryo`, cache links, capacity and cooling data. `qcom,cpufreq-hw` has three EPSS windows starting at `0x18591000` and IRQs 30, 31, 19. | MPIDRs `0x000..0x700` step `0x100` and PSCI SMC match. [CPU bindings](../../target/arm/tcg/cpu64.c#L507-L595) are `qcom,kryo485` and `arm,cortex-a77`. No cluster map, caches, EPSS, `qcom,lpm-levels`, `cache-controller@9200000`, `tsens@c222000` or `tsens@c223000`. |
| P1 | Watchdog, sleep and restart | `qcom,wdt@17c10000` has bark and bite IRQs 0 and 1. `qcom,mpm2-sleep-counter@c221000` specifies 32768 Hz. `restart@c264000` and `qcom,msm-imem@146bf000` describe restart resources. | `watchdog@17c10000` advertises only IRQ 0 with compatible `qcom,kpss-wdt` (stock `qcom,msm-watchdog`) and a fixed clock. The sleep counter, PS_HOLD and IMEM lack nodes. The generated 32000 Hz GCC sleep input is a separate clock. |
| P1 | Serial buses, touch, keyboard and backlight | Three QUP wrappers, three GPI DMA controllers, nine available GENI I²C buses and `spi@880000/novatek@0`. HID is `i2c@a94000/mouse@60` with IRQ GPIO 110. KTZ8866 devices use `i2c@994000` and `i2c@a8c000`, both at `0x11`. | Only `geniqup@ac0000/serial@a90000` is emitted. Console base, size and IRQ 357 match. Wrapper size is `0x6000` versus stock `0x2000`, without the stock apps-IOMMU `<0x43 0>` or console pin states. No I²C or SPI discovery even when reference endpoints are instantiated. |
| P1 | GPU | `qcom,kgsl-3d0@3d00000` specifies chip ID `0x06050002`, IRQ 300, OPP and NVMEM links. `qcom,gmu@3d6a000` uses IRQs 304/305, mailbox and supplies. | Both nodes, `qcom,gpucc@3d90000`, the OPP and bandwidth graph and GPU contexts are absent. The GPU SMMU alone cannot enumerate Adreno or start GMU firmware. |
| P1 | Display | `qcom,mdss_mdp@ae00000` uses IRQ 83; its `qcom,smmu_sde_unsec_cb` and `qcom,smmu_sde_sec_cb` children carry apps-IOMMU pairs `<0x820 0x402>` and `<0x821 0x400>`. `qcom,dsi-display-primary` references controllers at `0xae94000/0xae96000`, both PHYs, and three `qcom,dsi-default-panel` phandles: the BOE and Tianma NT36532 nodes plus a `qcom,mdss_dsi_sharp_4k_dsc_video` node that repeats the BOE NT36532 timing (1472×1840, DSC slice width 736, height 20, 8 bpp, version 17). | No MDP, `qcom,dispcc@af00000`, DSI, PLL, PHY, panel or backlight graph. The framebuffer option does not describe a DPU or reserve the 35 MiB splash region. Keep the two Spinel NT36532 panel choices separate. |
| P1 | USB-C, charger and gauge | `ssusb@a600000` and `ssusb@a800000` contain DWC3 cores with IRQs 133 and 138. PM8150B supplies SMB5 and PD PHY. PS5169, FSA4480 and MM8013 are at `i2c@a84000/hq_redriver@28`, `i2c@894000/fsa4480@42` and `i2c@98c000/mitsumi,mm8013@55`. | No USB controllers, HS/SS PHYs, PMIC or I²C partners. USB reference profiles do not describe the connector or power path. |
| P2 | Wi-Fi and Bluetooth | `qcom,pcie@1c00000/pcie0_rp/cnss_pci` links to `cnss_wlan_region`. `qcom,pcie@1c08000` is available and `@1c10000` disabled. `qcom,qup_uart@998000` has IRQ 607 and GPIO 19. | Missing native PCIe/MSI, QCA6390 and HS UART descriptions. The optional QEMU GPEX/v2m fixture is unrelated to either physical root complex. |
| P2 | Audio, sensors and accessories | `qcom,lpass@17300000`, `qcom,msm-audio-apr` with WCD938x, `qcom,ssc@5c00000`, `qcom,msm_fastrpc`, TFA devices at `i2c@884000` addresses `0x34..0x37`, RTC6226 at `i2c@884000/nq@64` (`compatible = "rtc6226"`), `i2c@984000/ctn730@28`, `goodix_fp` and PM8150B `qcom,haptics@c000`. | Missing DSP, transport, codec and peripheral descriptions. I²C endpoints alone would not provide audio or sensor services. |
| P2 | Cameras, video, NPU and diagnostics | `qcom,cci@ac4f000`, `qcom,cci@ac50000`, `qcom,camcc@ad00000`, `qcom,vidc@aa00000`, `qcom,venus@aab0000`, `qcom,msm_npu@9800000`, `qcom,npucc@9980000`, `/cpu-pmu`, `dsu_pmu@0`, `dcc_v2@1023000` and CoreSight nodes. | No corresponding discovery graph. Distinguish clock-controller coverage from device execution and avoid inferring installed sensors from generic camera blocks. |

## Binding differences to preserve when comparing trees

* The stock root identifies `qcom,kona-qrd`, `qcom,kona`, `qcom,qrd`, MSM ID
  `<356 131073>` and board ID `<11 0>`, with model `Qualcomm Technologies,
  Inc. kona QRD`. QEMU identifies `qemu,tb371fc`, `lenovo,tb371fc`,
  `qcom,sm8250`, with model `QEMU experimental Lenovo TB371FC functional
  subset`, and lacks `/firmware/android/{fstab,vbmeta}`. Optional
  `/firmware/scm` describes a separate reference interface.
* Root cells are 2/2 in both trees. Stock `/soc` has 1/1 cells and an
  explicit identity range. QEMU uses 2/2 cells and empty `ranges`. Decode
  `reg` according to each parent and compare clock IDs within their binding.
  The console uses vendor GCC IDs 114/134/135 versus upstream 113/133/134.
* GICv3 distributor `0x17a00000`, redistributors `0x17a60000`, stride
  `0x20000` and maintenance PPI 9 agree; QEMU also emits `#address-cells =
  <0>`, which stock omits, and its raw `reg` cells differ only in padding
  from the `/soc` width. Stock `/soc/timer` becomes `/timer`
  with the same 19.2 MHz and default PPIs 13/14/11/12. Flags change from
  `0xff08` to `0x08` and QEMU adds `always-on`. [PPI 10](hyp-timer-routing.md)
  is an alternate configuration. The [MMIO timer](mmio-timer.md) retains
  frame 0 and its alias, IRQs 8 and 6, and all six disabled frames.
* `/psci` uses the same `smc` method; QEMU lists `arm,psci-1.0`,
  `arm,psci-0.2` and `arm,psci`, while stock lists only `arm,psci-1.0`.

To list all 447 unmatched direct children from the repository root, subtract
the two explicit sets above. Descendants such as PMIC functions and panel
timings are intentionally outside this count.

```sh
jq -r '
  [.nodes | to_entries[] | select(.key | test("^/soc/[^/]+$"))
   | select(.value.availability.dt_available and .value.properties.compatible)
   | .key] as $stock
  | ["interrupt-controller@17a00000", "timer", "timer@17c20000",
   "qcom,wdt@17c10000", "qcom,gcc@100000", "pinctrl@f000000",
   "apps-smmu@15000000", "kgsl-smmu@3da0000", "qcom,qupv3_1_geni_se@ac0000",
   "qcom,qup_uart@a90000", "ufshc@1d84000", "ufsphy_mem@1d87000",
   "rsc@18200000", "qcom,smem", "hwlock", "syscon@1f40000", "sdhci@8804000"]
  | map("/soc/" + .) as $mapped
  | ($stock - $mapped)[]' tb371fc/evidence/expansion-20261123/android-device-inventory.json
```
