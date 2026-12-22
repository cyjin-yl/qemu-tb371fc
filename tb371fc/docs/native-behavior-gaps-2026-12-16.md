# TB371FC 硬件模拟覆盖账本

审计基线：默认分支 tb371fc，d5eacb09e49486f9052d08cb736b35a2faa5aa01。时间：2026-12-16 20:55 UTC。与 [ROADMAP](../ROADMAP.md) 并用，按可观察行为拆分，避免较早路线图把已存在的有限 profile 列成全无。此文不是对完整芯片、驱动兼容性或 QEMU 速度的保证。

- **未实现**：当前板级能见路径中没有此行为；不代表上游 QEMU 没有类似设备。
- **部分**：已有数字子集、显式 reference/profile，或只实现控制面；列出没覆盖那一半。
- **未验收**：代码/独立组件检查存在，但未见该组合的真实 guest 或物理对照。不是“代码一定没实现”。
- 设备枚举、组件 qtest、真实 Linux guest、原厂 Android、Apple guest、真实板分别记录。任何 profile 都不得把未知响应伪造为成功；禁止宿主硬件透传或宿主 Vulkan 代理作为硬件模型证明。

## 第一批：直接卡住原生来宾的行为

| 范畴 | 已有与缺失 | 状态和具体门槛 |
|---|---|---|
| TLMM 受保护 GPIO | 板级 GPIO/IRQ、UFS_RESET 已有。真机 GPIO 28–31 由原生 DT 保留；生成 DT 未带此保留信息。 | **部分**。生成 DT 补 gpio-reserved-ranges，检查范围和相邻 GPIO。不要伪造真机挂起或安全态过滤。代码在 Draft [#246](https://github.com/cyjin-yl/qemu-tb371fc/pull/246)，b9d70b2，固定 hosted FDT/QMP 验收运行中；不改传入的原厂 DT。2026-12-22 起可用 [`tlmm-reserved-gpio-reference=on`](tlmm.md) 让访问这四个脚触发外部中止。 |
| 原生 PCIe0/1 | [控制器](pcie-sm8250.md) 和[空总线 reference](pcie-empty-reference.md) 已有时钟、PHY/复位、窗口、部分 IRQ。现有 reference 已覆盖 PERST 时禁止训练、断电清状态、恢复电源不伪造 link-up；缺真实原生端点路由和它的重训练/IRQ。 | **部分**。用受控真实总线端点验电源、PERST、链路状态、BAR、MSI 和恢复，设备断电/复位时不得枚举或产生假 IRQ。Apple 虚拟 ECAM lane 不能代替 Qualcomm RC0。 |
| QCA6390 WLAN | 真板已识别 17cb:1101、MHI/QMI/固件、phy0/wlan0 和被动扫描；[板级原生 RC 文档](../../docs/system/arm/lenovo-tb371fc.rst) 当前没有无线 endpoint。 | **未实现**。缺供电协同、QCA PCIe/BAR、MHI channel/event rings、QMI/校准、数据面、IRQ/DMA。先证实 link→DMA→MSI→MHI/QMI，最后用确定性 RF 环境验 scan/data，不要用假 PCI ID 报 WLAN 完成。 |
| WLAN DMA / SMMU | UFS 等已进入 SMMU，当前没有无线 requester 到 Stream ID 的实证。 | **未实现/未验收**（按具体连接）。需要源或抓取确认 RID→SID，测试允许/禁止区和 fault IRQ，不能以 bypass 获得正例。 |
| Boot：完整原厂 DT | [验收](guest-acceptance.md) 覆盖 stock Linux Image + 生成子集 DT + 测试 initramfs，另有原生 DT 故障推进记录。 | **未验收**。先固化同一个原厂 kernel/DT/boot asset 的真实 PID1 与关机；不得删除节点或替换 kernel 换绿。 |
| Android userspace | 可验证的早期 Linux/Android 入口和局部依赖不是 Android 完整运行。 | **未验收**。实际 fstab/LUN/first-stage mount、Android boot completed、显示输入和网络；Keymaster 等若缺依赖应明确记录。 |
| Apple/XNU admission | Boot_Video 位置规则有候选 [#240](https://github.com/cyjin-yl/qemu-tb371fc/pull/240)；UniXNU #166 的服务观测主要是宿主 fixture。 | **未验收**。真实 XNU identity/hash、原始串口及真实 QMP 先达标，再独立验 launchd / WindowServer / 画面。测试 overlay 或 Linux login 不能替代。 |
| 安全态启动和服务 | 真实非安全 PSCI 路径和可选 secure EL3 诊断入口存在；QSEE 有有限通道/中断寄存器。 | **部分**。可选的 [SCM 内存移交](scm-mem-assign.md)只跟踪页的归属。不是 OEM SCM、Keymaster/QSEE、AOP/TrustZone、OEM firmware。不能发送伪造的成功或把诊断 ELF 算作原厂固件。 |

## 计算、互联、时钟、电源和生命周期

| 范畴 | 已有与缺失 | 状态和下一门槛 |
|---|---|---|
| 大/中核与小核 | [CPU](cpu.md) 有 Cortex-A77 体系结构、ID/PMU 测试，小核有 Qualcomm ID 策略和参考模型。 | **部分**。小核专有行为、逐核 EL1/EL0/缓存几何、真实微架构/频率未等价；不声称 TCG 性能或核间异构全精确。 |
| CPU PMU / DSU | 通用 PMU、per-core 比较/IRQ 等有范围内验收，[DSU](dsu-pmu-cycle-only.md) 主要是 cycle-only reference。 | **部分**。真正事件、共享计数域、溢出/迁移、CPU/DSU 组合行为逐项验。 |
| PSCI cpuidle / system suspend | CPU_ON、关机、WFI/特定低功耗状态和部分 PPI 已有；[cpuidle](psci-cpuidle.md) 区分保留运行和真正掉电。 | **部分**。掉电丢上下文、系统级睡眠、唤醒、GIC/PDC/MPM/PSCI/设备联动；要完整入睡与恢复证明。 |
| GIC / PDC / watchdog | GIC、PDC 路由、计时器、有状态 watchdog 均有组件和部分迁移验证。 | **部分**。原厂安全路由和板级 reset / suspend 联合行为，以及关机后新一轮完整启动。 |
| GCC、各 CC / GDSC | GCC、GPUCC、NPUCC、MDSS/VIDEO/CAM 等有单独数字模型；只证明已有寄存器/供电请求合同。 | **部分**。未解析父钟、跨电源域、真实频率/电压切换、驱动完整采纳；一个 provider 注册不能证明下游 engine。 |
| RPMh / AOP / SMEM / cmd-db | RPMh 可选参考/文件、TCS、部分 QDSS/AOP/SMEM 服务。 | **部分**。真实 live cmd-db、完整 VRM/BCM、远端 owner 状态、AOP 固件与低功耗耦合；不能用默认自造 ACK 让启动虚假通过。 |
| NoC QoS / SBM / MMQoS | 有寄存器表、幂等清理和有限 voter/reference。 | **部分**。实际 camera/display/video DMA 下的 outstanding、容量、排空和错误/恢复，未等价于真实互连仲裁。 |
| SPMI / PMIC / PON / 充电 | SPMI 仲裁、PON/PS_HOLD、部分 ADC/充电参考模型和 PDC 接线。 | **部分**。完整 PMIC ID/路由、regulator/charger/battery 建模、reset/关机全链，未模拟模拟电源/物理电压。 |
| TSENS / 热管理 | 两控制器多通道 [路线图](../ROADMAP.md#2026-11-23-本次推进) 参考采样和旧 fatal 的回归。 | **部分**。真实校准、温区依赖频率/供电、限频和故障恢复，不能用定值温度作真实性。 |
| TS domain 与定时 | 已有精确 19.2 MHz 虚拟计数、部分 sleep counter 和 timer migration。 | **部分**。CK/低功耗域与原厂固件联动未归因，虚拟时钟不是晶振漂移或 cycle accuracy。 |
| 远端处理器 | 通知 latch、IPCC、SMP2P/若干 reference。 | **部分**或**未实现**：按 ADSP、CDSP 以及 GLINK/RPMsg、QRTR 服务逐项验 remoteproc 启停、异常和共享内存约定；模型存在通知线不等于固件运行。 |
| 相机 / NPU | 时钟/GDSC/provider 和有限 reference。 | **部分/未实现**：像素/CSI 数据、相机同步、ISP 路径和 NPU 真实命令模型未被注册成功证明。 |
| DCC | 地址表、单字读写、平坦 LOOP/RMW 的范围。 | **部分**。复杂 CRC/ATB/CTI、嵌套、多字操作及原厂完整列表，按固定源和回执补。 |

## 存储、显示与外设

| 范畴 | 已有与缺失 | 状态和下一门槛 |
|---|---|---|
| UFS 主路径 | [#242 CI](https://github.com/cyjin-yl/qemu-tb371fc/actions/runs/49605409172) 和 [#243 固定 job](https://github.com/cyjin-yl/qemu-tb371fc/actions/runs/49688349724/job/153055386289) 覆盖真 Linux、DMA、活跃/挂起迁移及最后八 sector 写/flush/重开。 | **部分**。完整 OEM UFS 初始化/模拟 PHY、内部 debug、任意未完成事务/队列和全板迁移；不要否认已验证路径。 |
| UFS 安全与持久化 | [inline crypto core](ufs-inline-crypto-core.md)、[RPMB](ufs-rpmb.md) 有数字测试、受约束的持久和拒绝语义。 | **部分**。原厂 ICE/包裹密钥、SCM/HW-backed anti-rollback、原生启动 LUN 不等于测试参考和软件文件。不要把无密钥输出包装为可信存储。 |
| IOMMU | [SMMUv2](smmuv2.md)、[粒度](smmuv2-granules.md)、[v500 reference](smmuv500-reference.md) 有真实 DMA 和部分变体/迁移。 | **部分**。全板 stream/context、安全/嵌套 stage、全部 TCU/TBU 与电源/流量耦合，不用 fault→bypass 隐藏缺口。 |
| microSD / SDHCI2 | [SDHCI](sdhci-sm8250.md) 包括 clock/复位绑定和有限模式，测试模拟卡。 | **部分**。真实调谐/电压/时序、HS/DDR、插拔和低功耗路径；不能设置寄存器就报调谐成功。 |
| DPU / 线性 scanout | [线性 profile](dpu-linear-reference.md) 有受控画面与 SMMU 校验。 | **部分**。原生 command mode、完整 plane/DSC/merge3D、continuous splash → KMS 接管、DSI 上屏；physical first-enable 一度需 blank/unblank，原因未确认，不要写死为应失败。 |
| DSI / PHY / DSC / panel | [dual DSI profile](dual-dsi-nt36532-dsc.md) 和 DSI host/PHY/PLL 有有限数字合同与可检像素引用。 | **部分**。真实 VESA DSC bitstream、双端链路、panel 回读/复位/背光、更新区域及 KMS end-to-end；不是物理显示等价。 |
| Adreno A650 / GMU / SQE | [native Adreno](native-adreno.md)、[GMU frontier](gmu-core-start-frontier.md) 有受控指令、GPU→SMMU、G1–G5 owned raster 部分。 | **部分**。原版 GMU 启动/ack、SQE 原始命令全套、完整 Mesa/Android/Apple 图形路径与 DPU 交接；单条 raster/QTest 不证明桌面。实机 FD650/764 是物理基线，不是 QEMU。 |
| USB / Type-C / DP | [DWC3 debug](usb-dwc3-debug.md)、相关 PHY/retimer reference 覆盖若干控制、时钟和 debug 字段，组件 USB 有实际测试。 | **部分**。物理 Type-C PD、角色切换、SuperSpeed/DP lane 训练、电源管理、OS gadget/MTP/ADB 与热插拔端到端，不应伪造 U0。 |
| Novatek 输入 | #241/#242 已有未读 tap 保留和无笔状态纠偏；现有参考端点覆盖部分 SPI。 | **部分**。真机竖屏方向、手指/笔触分离、拖动及压力/悬停、睡眠唤醒、OS 命中须分层验。 |
| 磁吸笔/键盘盖/I²C | CTN730 WLC、HID-over-I²C、多个 GENI endpoint 有有限数字模型和测试。 | **部分**。非完整充电射频、供电/真实 attach-detach、端到端触点/多事件。 |
| Audio / sensors / camera | 智能功放、FM 等控制 reference 与 camera GDSC 不能替代实际媒体链。 | **部分/未实现**：SoundWire/WCD938x/ASoC routing、真实 DSP 音频起止/错误、传感器坐标/采样、电源依赖、摄像头真实像素。 |
| 全板故障/迁移和长期使用 | 多个独立设备迁移、Linux UFS 恢复、组件 CI 绿。 | **未验收**。同时在途 SCSI/USB/GPU/网络、挂起唤醒、autonomous power sequencing、冷启动/多次重启；不能把组件分数相加当全板通过。 |

## 显示、输入和 USB：模型与真实来宾证据的边界

- `tb371fc_create_dsi_hosts()`（`hw/arm/lenovo-tb371fc.c`）有两个 DSI host。显式开启的 NT36532 面板同时接两路，GPIO69 的输出及使能控制低有效复位，GPIO66 接面板 TE。面板支持范围内的 DCS、BTA 和 PPS；DPU 的 DSC 参考只验证几何/时序后合成 RGBA，不产生真实压缩 bitstream。现有面板 QOM 的 `te-enabled` 是命令状态，不是波形证据：`hw/display/qcom-dsi-panel-nt36532.c` 仅在 reset hold 将 TE 输出拉低，没有定时、断电或跨迁移的脉冲合同。[板端原始资料 #67](https://github.com/cyjin-yl/TB371FC-6.12/pull/67) 固定了 Tianma 关屏命令 0x28 后等待 15 ms、睡眠 0x10 后等待 60 ms，以及 LAB/IBB、VDDIO 和双 KTZ 电源关系；不提供 TE 边沿相位/宽度，也不能替代当前 R34 的模式和驱动对照。不要将 [#240](https://github.com/cyjin-yl/qemu-tb371fc/pull/240) 的固件 RAM scanout 或物理板 FD650 桌面当成 QEMU DSI/KMS。
- 既有 KTZ8866 reference 挂在 GENI SE5/SE11，各为 I²C 0x11，共用 TLMM GPIO54 HWEN。[#160](https://github.com/cyjin-yl/qemu-tb371fc/pull/160) 复读真实未通过的 Linux 来宾：`wait-ktz-initial`，SE5 指针 0x05 后有 RX 0x10，而消费者预期 0x96；SE11 未看到该地址 RX。指针写的 trace 不证明 ACK，差值不能证明实体板 ID，也不应修成无条件返回 0x96。
- [#185](https://github.com/cyjin-yl/qemu-tb371fc/pull/185) 的 MSM28 全 DT 真实 Linux 来宾，MDSS 独立子项通过：29 条记录、6 模块加载、MDSS/DISPCC/RPMh 绑定；可见 runtime-PM `auto/suspended → on/active → auto/suspending`。未证明最终 suspend、底层 callback、MMCX/UBWC/ICC、GPU 或画面，整套 gate 未通过。[#170](https://github.com/cyjin-yl/qemu-tb371fc/pull/170) 的真实 Linux USB 子项 11 模块/8 providers/60 条记录、Type-C port 和 role-switch class 通过；总 gate 因 CPU/L3 仍未通过。未证明实际 USB gadget/ADB 的枚举或数据、PD/alt-mode、热插拔和睡眠恢复。
- Novatek 是板级 GENI SPI reference，已有 CS/IRQ/reset 接线及有限 tap 状态；物理 R34 五点驱动验证和 Weston 竖屏矩阵只作硬件对照，仍欠真实 QEMU guest 的触摸窗口命中、拖动、笔压/悬停、挂起唤醒。音频的功放/FM 控制面、TSENS 模型、MM8013 电池计和 ADC 都不是实际 PCM、运动/光传感器采样恢复或整机温控与充电联动，必须分别验收。

## 推进策略

1. 先并行可归因的小改动：生成 DT 的 TLMM 28–31 保留；RC 的有证据链路/复位负例；独立外设的可重复状态转换。每一条都有独立 Draft 和可失败的项目级检查，避免多工作线改同一文件。
2. 下层已证实后才加端点，这样 WLAN 不会把 PCIe 枚举标成 MHI/QMI，更不会把固件 handshake 标成 RF/联网。
3. 优先原厂/Apple 的第一条真实 guest 证据并保存实际日志回执；保留独立 Linux 基线作为对照。对只有真机瞬态、无因果证据的行为先补观测，而不是把一次现象硬写成模型。
4. #243 仍是 Draft 的真 Linux UFS 回归；#240 是未完成的 Boot_Video 迁移入口验证；#245 是共享实机事实的文档，不算新增模型。此 PR 只盘点，不替代这些独立工作。
