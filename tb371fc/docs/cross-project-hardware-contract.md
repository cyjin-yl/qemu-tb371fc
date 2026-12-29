# TB371FC：Linux、QEMU 与 XNU 共用的硬件契约

## 当前开发合同：完整硬件模型支撑三仓库（2026-12-11）

按所有者明确指示，三个仓库以逐渐对齐 TB371FC 真机的 QEMU 完整硬件模型为
共同验证基础，同时推进主线 Linux 与 macOS。本文维护可长期复用的开发合同；
具体分工、分支、依赖和接续结果记录在相关 PR 的讨论中，运行收据及原始 dump
保存在所有者私有记录。下方 2026-11-24 起的历史基线保留，不作为当前完成度。

### 软件设备模型必须说明真实行为

QEMU 使用 TCG，设备以软件实现板上硬件行为。A650 的着色器和命令处理在软件
模型中执行；不以宿主 Vulkan、virgl、reims、VFIO 或其他硬件/服务转发代替。
这个要求覆盖图形、存储、USB、网络和其他外设。普通镜像/固件输入、观察接口和
软件生成的显示输出可以使用，但其存在不能证明设备行为完整。

“完整”是逐步实现的目标。每个已支持范围都要覆盖可见寄存器、访问宽度/端序、
副作用、DMA/IOMMU、IRQ、clock/reset/power 依赖、固件协议、正常结束和错误恢复。
未实现的行为明确拒绝并记录来源缺口；不能用固定 ready、成功 ACK、零填充未知
寄存器、虚构 fence/IRQ 或跳过依赖制造启动成功。诊断夹具与精简启动配置必须
单独标识，不能作为物理板上存在相应设备的证明。

功能语义、事件顺序、可观察延迟和周期精度分别声明。先补使驱动状态机正确运行
所必需的因果关系，再用实机证据收紧时间约束；不能把“功能通过”写成“周期精确”。
复位、取消、超时、并发、休眠/恢复和迁移各有独立范围，不从冷启动自动继承通过。

开发、源码编译、构建、CI 和研发 QEMU 都在已授权云端执行。PVE/doesvm 及其
本地 VM/CT 保留薄层基础设施职责；真机采样和物理系统验收走独立流程。

### 从资料与二进制到行为合同

| 来源 | 适合确定什么 | 必须保留的范围 |
| --- | --- | --- |
| 同一 TB371FC 的 DT、sysfs、内核/模块/固件与运行观察 | 本板资源、实例、实际绑定、版本与观察到的行为 | 固定板型、系统 build、采集方法和相关文件 hash；静态字段不证明动态行为 |
| Lenovo 正式发布资料及对应源码 | 厂商配置、板级差异、实现来源 | 核对具体包、机型、版本和许可证；源码申请记录不等于已经取得源码 |
| 架构规范、公开 datasheet | 寄存器与协议的规范语义 | 标注版本、可选功能、implementation-defined 字段与适用芯片 |
| 同 SoC 上游/下游驱动 | 控制流程、clock/reset、DMA、IRQ、消息及错误处理 | 固定 commit 和配置；不能覆盖本板接线、固件差异与已有实机观察 |
| 近缘处理器、其他 Lenovo 产品、社区资料 | 定位线索、形成可检验假设 | 明确芯片/板卡差异；找到独立证据后再提升为本板事实 |

对内核、驱动、HAL 或固件做静态分析时，每条结论绑定文件大小/SHA256、格式、
架构/端序、符号或文件偏移、相关调用关系与推导过程。反汇编/反编译结果是分析
材料，函数名或常量命中本身不是功能验证。要区分 driver 期待的行为、二进制中
存在但未执行的分支，以及真机实际走过的路径；保留冲突和未决解释。

同名固件不代表同版本。公开 linux-firmware 与平板 dump 分开固定 hash、头部格式、
加载偏移和测试范围；GMU 文件相同也不能推导 SQE 相同。已有
[`inventory_dtb.py`](../scripts/inventory_dtb.py) 与
[`collect_hardware_sysfs.py`](../scripts/collect_hardware_sysfs.py) 是资料采集入口，
优先扩展明确缺失字段并复用其受限读取方式，避免平行维护重复采集器。

DT 对照须解析父节点的 address/size cells、ranges、phandle 和 binding 后再比较。
GIC 的 DT SPI 编号、硬件 INTID 与 Linux 动态 IRQ 分开记录；同一个数字不能在三层
直接复用。clock/reset、IOMMU、regulator 和 power-domain 的 phandle 也不能跨 DTB
直接比较；应比较解析后的 provider、参数、实例及状态含义。

原始设备镜像、OEM/Apple blob、私有日志、采样 JSON、运行收据和生成产物不新增到
源码仓库。代码仓库保存实现、接口说明、公开来源索引与可重放的合成测试。需要
外部输入的测试显式声明所需版本和摘要，缺失时报告未运行；保留复用代码的原许可。

### 一个切片的实现与验证顺序

1. 明确真实 blocker 或待证行为，找到已有模型和三仓库消费者；不因旧 artifact
   的缺失状态重复实现已经存在的模型。
2. 写下可核验合同：输入、前置状态、访问规则、预期副作用、输出、错误与恢复、
   来源和未知项。来源可确定参数时固定参数，不能以猜测的常量补未知状态。
3. 在 QEMU 加入设备状态机和有意义的正常、边界、错误、复位测试。测试预期不能
   仅从实现复制；至少用规范、独立真机观察或另一条可核对来源支持。
4. 固定同一个 QEMU artifact、板型/profile 和共用测试向量；分别固定并记录 Linux
   与 XNU 各自的 guest kernel/DT（或 ADT）、模块/provider、固件、rootfs 和启动
   参数的身份与摘要，再用该 QEMU artifact 分别运行两个消费者。两个系统的软件栈
   不要求相同，不能互相替代。多个 PR 分别通过不等于联合构建通过。
5. 对照 guest 可见的 MMIO、DMA 结果、IRQ 次序、超时和最终输出；用失败定位模型、
   OS 驱动、输入配置或未知硬件事实，不通过修改测试预期消除不一致。
6. 对物理设备另作相应功能和恢复验证。将结论绑定实际输入与范围后，再扩展到下一
   个状态转换或子系统；无需等待整机模拟完成才能并行补 Linux/XNU 接口。

| 状态 | 实际证明范围 |
| --- | --- |
| source-described / binary-inferred | 公开规范、源码或固定二进制支持的定义/推断 |
| android-observed | 当前 Android 真机在声明采集方法下的观察 |
| model-tested | 指定 QEMU artifact 上的组件行为 |
| linux-on-qemu / xnu-on-qemu | 对应 guest 实际驱动消费指定模型的结果 |
| physical-linux / physical-xnu | 对应系统在目标平板上的实际运行结果 |

状态不是相互替代的通过等级。Linux、QEMU 和测试同时使用同一个错误常量仍可能
全部通过；需要保留独立证据。模型中成功的 PCIe 诊断设备不授予物理 SM8250 PCIe、
A650 或 Metal 就绪资格；模块加载、设备枚举、提交完成、正确图像和系统桌面也
分别验收。

### 三仓库分工与接续

| 仓库 | 负责内容 | 共用模型的消费者门槛 |
| --- | --- | --- |
| qemu-tb371fc | 板级接线、寄存器/状态机、firmware 协议、DMA/IRQ 与错误恢复 | 同一 artifact 中满足声明合同，输出可供两个 OS 独立观察 |
| [TB371FC-6.12](https://github.com/cyjin-yl/TB371FC-6.12/blob/main/docs/DRIVER_ROADMAP.md) | 主线 DTS/binding/driver、固件和发行版整合 | 真实 guest probe/bind、读回、生命周期及独立物理验收 |
| [UniXNU-tb371fc](https://github.com/cyjin-yl/UniXNU-tb371fc/blob/main/docs/CROSS_PROJECT_HARDWARE.md) | XNU/IOKit provider、原生 DMA/IRQ、macOS 系统接口 | 实际驱动请求和结果；内核、用户态、图形与物理验收分别记录 |

开始前读取最新默认分支、相关 open PR 和现有 owner 的接续说明。在协调 PR 回复
`owner / branch / files / dependency / next acceptance`；跨 owner 的文件修改先
同步接口与顺序，不覆盖工作树或运行重复的同一实验。消息已发出、对方已确认和
实际完成是三个不同状态。可独立推进的资料核验、消费者整合与测试无需等待无关切片。

每次交付说明具体问题、来源、改动行为、实际验证、失败/跳过、后续依赖。合并或
发布不能把旧结果变成新运行证据；动态任务状态放 PR，长期接口约定放本文。

### 可持续核验的公开资料入口

- [Lenovo Open Source Portal](https://support.lenovo.com/us/en/solutions/ht511330)：按具体机型和包核对；门户存在不是对应源码已经取得的证据。
- [Linux v6.12 SM8250 DTS](https://github.com/torvalds/linux/blob/adc218676eef25575469234709c2d87185ca223a/arch/arm64/boot/dts/qcom/sm8250.dtsi)：SoC 资源与依赖参考，板级 override 另核对。
- [公开 Kona GPU 下游 DTS](https://android.googlesource.com/kernel/msm/+/89ed490f795f2fd875b227b9afafdf2a829baa26/arch/arm64/boot/dts/qcom/kona-gpu.dtsi)：KGSL/GMU/SMMU 与 clock/power 配置参考。
- [Linux A6xx GMU](https://github.com/torvalds/linux/blob/adc218676eef25575469234709c2d87185ca223a/drivers/gpu/drm/msm/adreno/a6xx_gmu.c)：启动、固件和消息状态机的公开实现。
- [Mesa Freedreno 文档](https://docs.mesa3d.org/drivers/freedreno.html)与[固定控制寄存器 XML](https://chromium.googlesource.com/external/gitlab.freedesktop.org/mesa/mesa/+/f6bdffbb8f936d4615ed981bf609e23d5a5c5332/src/freedreno/registers/adreno/adreno_control_regs.xml)：SQE/IR3/PM4 等资料入口，仍需保留未知项。
- [Arm SMMUv2 IHI 0062D.c](https://documentation-service.arm.com/static/5f900d34f86e16515cdc08fb)：架构语义参考；Qualcomm 扩展和本板集成另核对。

## 2026-12-16 实机共用事实（三仓库同一份）

2026-12-16 在一台已解锁的零售 TB371FC 上，由原厂 ABL 直接启动 Linux 6.12.114 取得了一批与内核无关的板级事实。
它们集中记录在 Linux 仓库的固定版本
[`docs/evidence/2026-12-16-direct-abl-hardware-facts.json`](https://github.com/cyjin-yl/TB371FC-6.12/blob/a45ed63f0772f17c51e3e78f7909137f8260cadf/docs/evidence/2026-12-16-direct-abl-hardware-facts.json)
（过程与原始日志见同一 commit 的 [`docs/research/direct-abl-boot-20261216.md`](https://github.com/cyjin-yl/TB371FC-6.12/blob/a45ed63f0772f17c51e3e78f7909137f8260cadf/docs/research/direct-abl-boot-20261216.md)）。
每条带 `observed` / `inferred` 状态，以及 Linux、QEMU、XNU 三个消费者各自应对齐的内容；`inferred` 条目是待验证假设，不能当作事实引用。
本节只建立引用关系，不表示本仓库的任何模型或驱动已按这些事实修改或通过验证。

| 事实 id | 内容摘要 | 对本仓库的含义 |
| --- | --- | --- |
| `boot.abl-entry / boot.kexec-entry` | ABL 只能从分区启动 boot image，无 `fastboot boot`；入口为 EL1。Linux kexec 可把 arm64 Image 形式载荷以 EL1、MMU 关闭、x0=FDT 送入任意 2 MiB 对齐地址 | 需要一种“EL1、MMU 关闭、x0=FDT、任意 2 MiB 对齐装载地址”的入口方式来复现实机交接；该路径不应向 guest 提供 EL2 |
| `cpu.boot-core-id` | 启动核无指针认证，支持 4K/16K/64K 页，PARange 40 位，CNTFRQ 19.2 MHz，原始 `ID_AA64*` 与 `MPIDR_EL1=0x81000000`（仅读了 CPU0） | 小核 CPU 模型的特性集合与 CPU0 原始 ID/MPIDR（MT=1）已对齐（无 PAC） |
| `cpu.firmware-interfaces` | PSCI 1.1（SMC）；GICv3，`GICD_CTRL.DS=0`、`SCR_EL3.FIQ=1`；进入后约 35 s 内不喂狗会被复位 | GIC 安全配置；可选的“引导程序留下已启动看门狗”行为 |
| `mem.ram-map` | Linux 可见的 System RAM 分段（首段自 0x80600000 开始）；0x80000000–0x80600000 缺口不是 System RAM，但其归属未被该证据确立；RAM 内容不跨复位保留 | 应提供与实机一致的 RAM 分段 profile，而不仅是连续 RAM；缺口归属另有两处来源，调整模型预留前先调和：本仓库 vendored 的上游主线 sm8250.dtsi 把它保留为 `hyp_mem`（0x80000000+0x600000，no-map），而 `evidence/tb371fc-generated.dts` 把同一 bank 记为连续可见 DRAM（0x80000000+0x3bb00000，无该保留区） |
| `display.bootloader-framebuffer` | 引导程序留下点亮的面板，扫描 0x9c000000（2944×1840，stride 11776，XRGB8888） | 交接时 0x9c000000 为帧缓冲 RAM，且 DPU 处于 continuous-splash 状态 |
| `display.panel-pipeline` | 原生 DPU→DSI(DSC)→NT36532 可出图；首次使能后黑屏，需第二次使能；双 KTZ8866 背光 | 面板／背光模型应接受两次使能序列 |
| `gpu.a650` | A650 6.5.0.2；固件组合与 120 fps 实际渲染结果 | A650 模型身份与固件预期 |
| `tlmm.reserved` | GPIO 28–31 必须保留，否则探测 TLMM 即挂死 | 非安全世界访问 GPIO 28–31 寄存器不应表现为普通引脚 |
| `storage.microsd / storage.ufs` | microSD 供电、卡检测极性；UFS 器件身份、原厂 HS-G4 Rate A，以及 6.12 下仅出现在启动最初几秒的链路错误 | SD 卡检测极性；UFS 器件身份与 gear/rate |
| `input.touch / input.keys` | NT36532 触摸走 SE14 SPI，上电需下载固件；音量上键在 PMIC GPIO | SPI 触摸模型与固件下载协议；PMIC GPIO 按键 |

更新规则：新的实机测量先写入 Linux 仓库的事实文件并提交，再在这里把固定 commit 前移；与本仓库现有假设冲突时保留两边并写明适用范围。

## 历史基线与既有合同


记录日期：2026-11-24（Asia/Shanghai）。初始文档核对的已发布 QEMU 基线为
`69ca28dec6add998d252fa6436dfcc9b9cab6e36`，Linux 研究基线为
`ec42c484`，UniXNU 基线为 `573ea14a917648f38fd3f2f920020aaf7a28f6ff`。
这些是初始文档的快照，不替代其他并行分支的新运行回执。

同日迁移进展补记：QEMU [PR #4](https://github.com/cyjin-yl/qemu-tb371fc/pull/4)
和 [PR #5](https://github.com/cyjin-yl/qemu-tb371fc/pull/5) 已合并。
下文 UFS 现状依据 [03cd8843 原始验收](ufs-migration.md#original-ufs-acceptance)
和 [839ae467 后续验收](ufs-migration.md#profile-and-qmp-drain-follow-up)，
各轮源码、二进制与输入范围保持独立；合并本身不构成新的运行回执。

本机后续输入见 [DT 入口证据与 Novatek 错误路径](native-entry-evidence-20261124.md)：
记录 Android 报告的 DTB/DTBO 索引、备份条目、内存保留区及 Linux 驱动修复的实际范围。
这些资料用于后续模型实现，不增加 QEMU 或本机原生 Linux 验收通过数。

## 决策与分工

主线 Linux 加主流发行版是 TB371FC 的长期通用系统方向。现有 Android/chroot
继续承担已验证的使用场景；源码查找、Linux 板级补齐、QEMU 模型和 UniXNU 路线 A
可并行。没有必要从零重写 SM8250 的所有驱动，也不能把某个系统的成功直接计入另一个系统。

| 仓库 | 负责的接口和证据 | 对应文档 |
| --- | --- | --- |
| TB371FC-6.12 | 本机硬件清单、upstream 支持核对、DTS/binding/driver、Linux 启动和整机验收 | [主线策略](https://github.com/cyjin-yl/TB371FC-6.12/blob/docs/mainline-strategy-20261124/docs/MAINLINE_STRATEGY.md)、[驱动路线](https://github.com/cyjin-yl/TB371FC-6.12/blob/docs/mainline-strategy-20261124/docs/DRIVER_ROADMAP.md) |
| qemu-tb371fc | 软件可见寄存器、DMA、IRQ、固件消息、状态机及可重复的错误/恢复测试 | 本文、[组件来源](../SOURCES.md)、[整机路线](../ROADMAP.md) |
| UniXNU-tb371fc | XNU/IOKit/provider 接入、普通 ARM64 路线 A、iPadOS 27 与独立 macOS 27 验收 | [共用硬件资料](https://github.com/cyjin-yl/UniXNU-tb371fc/blob/docs/mainline-hardware-contract-20261124/docs/CROSS_PROJECT_HARDWARE.md) |

共用的是硬件事实、协议定义、来源和测试向量。Linux DRM/ASoC/remoteproc 驱动
不会直接成为 XNU kext；QEMU 的成功响应也必须来自有定义的设备状态机。

## 新鲜实机基线与证据优先级

同日[Android 只读摘要](https://github.com/cyjin-yl/TB371FC-6.12/blob/docs/mainline-strategy-20261124/docs/evidence/2026-11-24-live-android-baseline.json)
确认本机为 TB371FC / spinel，Android 14 / ZUI 16.0.474，Linux 4.19.157-perf+。
采集仅读取属性、配置、cgroup、sysfs 和安装包数据库；未取原始输入事件或执行设备寄存器写入。

| 观察 | 工程上可以据此确定的内容 | 仍待证明 |
| --- | --- | --- |
| `spi0.0` 绑定 `NVT-ts`；触摸和笔各自有 input 设备 | Novatek SPI 路径和两个输入接口 | 精确固件/协议版本、多点、笔压/倾角、错误恢复与主线/XNU运行 |
| 键盘三类接口为 `0018:17ef:6175`；Precision Pen 3 蓝牙接口为 `0005:17ef:612b` | I2C 键盘和蓝牙笔附加事件应与屏幕笔通道分别建模 | attach/detach、供电、唤醒、报文和各操作系统 HID 行为 |
| `tfa98xx` 绑定 I2C `6-0034` 至 `6-0037` | 有四条实际 Android 功放驱动绑定 | 精确芯片变体、每路校准、DSP 配置及物理音频；不能用 DT 中的 WSA881x 候选替代实际绑定 |
| `ktz8866a/b` 绑定 `2-0011` / `4-0011`；`mm8013` 绑定 `1-0055` | 双背光和电量计的实际路径 | 亮度/电源时序、电量精度和休眠恢复 |
| QCA6390 的 `cnss2` / `bt_power`；FSA4480；SMB1396 子节点与 SMB1398 charger driver | 已知无线、Type-C 音频切换和充电链线索 | 固件/校准、射频、PD 合同、快充和热保护；`USB_PD` 类型名不是已协商合同 |
| `goodix_fp` 绑定、`qti-haptics` input | 新增待核对的平台线索 | 确切器件、是否实际配置可用，以及接口功能；不采集生物识别数据 |
| CPUinfo 未暴露 PAC/BTI 标志，implementer/part 包含 Qualcomm `0x51 / 0x805` 与 Arm `0x41 / 0xd0d` | 当前内核导出的用户态能力视图 | 完整 per-core ID/ISA 审计及 Apple ABI；不能用模型开启能力替代物理证明 |

历史逐核 MIDR/REVIDR 记录见 [cpu.md](cpu.md)；本轮 CPUinfo 摘要没有重新采集完整逐核 MIDR。

设备树声明、driver 绑定和功能测试分别记录。通用 `kona QRD` DT 名称、旧社区作者
的 BOM、相近型号或同一 SoC 都不优先于本机的实际观察；不同观察之间的冲突必须保留。

## 每个共用契约必须携带什么

新契约采用现有[来源](../SOURCES.md)与[证据](../evidence/README.md)规则。
至少记录以下字段，未知值保留为未知：

| 字段 | 最低内容 |
| --- | --- |
| 身份 | 板型/固件 build、器件或协议版本、实例和总线地址、DT路径；芯片型号的证据等级 |
| 来源 | 观察方法、读取范围、日期、固定源码 commit、原始或公开派生文件摘要、许可证 |
| 访问语义 | 寄存器宽度/端序、可读/可写位、W1C/clear-on-read、保留位、访问权限和错误返回 |
| 状态依赖 | 上电/复位、clock/reset/regulator、DMA/IOMMU、IRQ、firmware ownership、并发顺序 |
| 生命周期 | probe/start/stop、热插拔、取消/超时、reset、suspend/resume，以及仍未知的状态 |
| 测试输入 | 正常/边界/错误序列、期望输出的来源、不得被测试工具修改的观察对象 |
| 实现映射 | Linux driver/binding、QEMU model/test、XNU provider/driver 各自源码路径与版本 |
| 运行证据 | 实际被测二进制/内核/DT/固件摘要、命令、stdout/结果、失败及跳过项 |

记录类别应写清楚：`upstream-source`、`owner-android-observation`、
`community-device-report`、`synthetic-reference`、`qemu-execution`、
`owner-linux-execution` 或 `owner-xnu-execution`。
存在源码不等于运行；在 Android 枚举不等于新操作系统驱动通过。

不要读取仍在运行设备上的任意 MMIO 来补表。先用公开驱动、现有 DT/sysfs、
已有授权记录和可独立运行的合成输入确定契约；需要新的硬件观察时单独约定读取方法。
原厂固件、Apple 系统文件、整机私有镜像和个人数据继续留在仓库外。
代码复用保留各文件许可证与作者；可公开派生资料不冒充完整对应源码。

## 复用现有模型，补齐真实差距

下表是后续工作入口，不把待实现项记成通过：

| 领域 | 本仓库可复用的现有契约 | 下一段可交付工作 |
| --- | --- | --- |
| CPU/IRQ/timer | [CPU](cpu.md)、[timer](mmio-timer.md)、GIC/PSCI 启动 | 保留 A77 与小核证据差异；核对新 kernel 的中断、计数器、启动保留区和多核路径 |
| 时钟/电源/固件 | [GCC](gcc-sm8250.md)、[GDSC](gdsc.md)、[RPMh](rpmh-sm8250.md)、[SMEM](smem-reference.md) | 从实际失败路径补依赖和所有权；保持 native 事实与 reference 初始化独立 |
| DMA/UFS | [SMMUv2](smmuv2.md)、[UFS](ufs-sm8250.md)、[页粒度](smmuv2-granules.md)、[空队列检查点](ufs-migration.md) | 让 Linux/XNU 使用同一读写、越界、fault、撤销映射和 reset 向量；补未完成存储 I/O、MCQ 与整板迁移的剩余缺口 |
| 触摸/笔/键盘 | [GENI](geni-uart.md)、[TLMM](tlmm.md)提供部分基础 | GENI UART 不等于完整 SPI/I2C；先实现实际控制器，再加入 Novatek 与 I2C-HID 的正反例、热插拔和唤醒 |
| 显示/Adreno650 | [GDSC](gdsc.md)数字请求边界 | 分开补 DPU/双DSI/面板、背光、GMU/HFI、ring/fence、SMMU；用实际提交和图像验收 GPU |
| Wi-Fi/BT/音频/协处理器 | IRQ/DMA 与 [IPCC](ipcc.md)等通信基础 | 各自建立 PCIe/MHI、GLINK/RPMsg/QRTR、DSP/codec 的协议与生命周期，缺少远端服务时保留真实错误 |
| 电池/充电/温控/休眠 | [SPMI](spmi-pmic-arb.md)、[PDC](pdc.md)、[watchdog](watchdog.md) | MM8013/charger/PMIC/唤醒状态机；功能模拟单列，功率、温度和真实待机电流仍须物理设备测量 |

QEMU 不以固定成功 ACK、未标注的全零寄存器、跳过错误、其他 Adreno 世代的身份或
主机 GPU 转发替代 A650 完成证据。

迁移必须绑定实际参与的设备与队列状态。此前关闭 UFS 的组件迁移保留原配置与范围；
`qcom-sm8250-ufs` wrapper 的空 legacy 队列检查点已通过 21 组检查、3 次真实进程
迁移和 7 个拒绝场景，覆盖非恒等 SID `0xe0` DMA 与外部共享磁盘 I/O。
[839ae467 后续回执](../evidence/ufs-migration-20261123/verified-839ae467/ufs-migration-result.json)
另取 3 份真实 profile 流作拒绝依据，不计为迁移；6 个被拒 receiver 退出后均将
QMP 读至 EOF 再检查无 RESUME，该完整事件审计仅属于后续回执。
通用 `ufs` PCI 与 `ufs-sysbus` 仍不可迁移；未完成 SCSI/MCQ 存储请求未被序列化，
完整原生整板迁移仍待单独验收。

## 让启动与 systemd 验收各自准确

本仓库[生产内核用户态 gate](guest-acceptance.md)曾让未改动的原厂 Image
在**生成的功能子集 DT + 测试 initramfs**下通过八项 PID1 检查并真实关机。
它不证明完整原厂 DT、Android、主线桌面或物理平板的驱动完成。
完整 DT 的后续诊断在其他并行工作中持续推进，以具体回执与 binary hash 为准。

本机 live config 的 `PID_NS`、`USER_NS`、`CGROUP_PIDS`、
`FHANDLE`、`DEVTMPFS` 和 `KEXEC` 关闭；Android 持有主要 v1
控制器，观察到的 v2 root controllers 为空。已安装 Debian 的 systemd 版本是
`257.7-1`。这限制在 Android 宿主内启动完整容器管理器，但并不否定原厂内核
在 QEMU 里作为整台 guest 的 PID1 执行测试 initramfs；两条路径不是同一验收。

主线候选的独立启动应新增实际发行版 initramfs/rootfs、systemd PID1、统一 cgroup
v2、设备管理、登录/网络与关机的集成回执。systemd 管理生命周期，不实现缺失的
GPU、触控、充电或休眠驱动。宿主 Android 的 cgroup 不得为了制造容器成功被全局改绑。

## UniXNU / macOS 27 的复用边界

UniXNU 保持已选路线 A：离线 arm64e 转普通 arm64，CPU 原生执行。
当前通用 XNU 编译链接成功不等于设备 profile、完整 provider 闭包或 27 的启动成功。
Linux 的成熟驱动用于核对硬件行为，XNU 自行完成 IOKit、DMA、同步、电源与图形接口。

QEMU 可重放指定 ABI 和设备协议的测试；开启可配置 PAuth 或 16/64 KiB 翻译能力
不会给 TB371FC 物理 CPU/SMMU 增加能力。macOS 27 的输入、全包 ISA/指针协议、
内核 ABI、根卷、launchd、WindowServer/Metal 和整机性能分别验收。
具体版本和门槛见[UniXNU 共用资料](https://github.com/cyjin-yl/UniXNU-tb371fc/blob/docs/mainline-hardware-contract-20261124/docs/CROSS_PROJECT_HARDWARE.md)。

## 本次文档验证范围

本文及同日同步只维护跨仓库契约、入口与已归档验收范围；核对引用、路径、JSON 来源和 diff。
没有更改模型代码、运行新的整板启动或提升任何硬件通过状态。
[厂商源码研究及请求状态](https://github.com/cyjin-yl/TB371FC-6.12/blob/docs/mainline-strategy-20261124/docs/SOURCE_PROVENANCE.md)
与上述工程工作并行维护。
