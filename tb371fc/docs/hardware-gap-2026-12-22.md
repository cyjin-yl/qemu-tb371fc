# 实机测得的事实与模型的差距（2026-12-22）

本表只列有出处的实机事实，对照模型现状，并评估它对**在 QEMU 里抓内核 bug** 的价值。
整机覆盖情况见[覆盖账本](native-behavior-gaps-2026-12-16.md)。模型一栏对照的是默认分支 `649a33f9a6` 加上本次改动。

出处缩写（`路径:行号`）：

- **M**：[tb371fc-mainline@3a54396](https://github.com/cyjin-yl/tb371fc-mainline/tree/3a54396/docs) 的 `docs/`
- **F**：[2026-12-16-direct-abl-hardware-facts.json](https://github.com/cyjin-yl/TB371FC-6.12/blob/a45ed63f0772f17c51e3e78f7909137f8260cadf/docs/evidence/2026-12-16-direct-abl-hardware-facts.json) 的事实 id
- **P**：[tb371fc-index@19f22c0](https://github.com/cyjin-yl/tb371fc-index/blob/19f22c08247fba8d5a96c4b9f106c7b5f5ba99b8/docs/pitfalls.md) 的 `docs/pitfalls.md`

| # | 实机事实 | 出处 | 模型现状 | 抓 bug 的价值 |
|---|---|---|---|---|
| 1 | 用 SCM 把内存交给 ADSP 后，Linux 再碰这些页，CPU 就停住，没有任何报错。7.3.4–7.3.9 的死机由此而来：同一个坏内核，把堆改成 `no-map` 或禁用 fastrpc，各 4 次全部通过 | M `hang-testing.md:100-108`，`hang-handoff.md:180` | **本次补上**（可选）：[scm-mem-assign](scm-mem-assign.md)。之前该调用无人应答，bug 不可见 | **很高**。凡是调用 `qcom_scm_assign_mem()` 的驱动都受益 |
| 2 | 不保留 GPIO 28–31 时，探测 TLMM 会让整机挂死；只保留这四个就够 | F `tlmm.reserved` | **已补上**（可选）：[`tlmm-reserved-gpio-reference=on`](tlmm.md)。访问这四个脚即报 guest error 并触发外部中止。中止是有意替代实机的无声挂死。默认仍可照常读写 | **高**。漏写保留的 DT 现在会当场报错 |
| 3 | 从 ABL 和 kexec 进入内核都在 EL1 | F `boot.abl-entry`、`boot.kexec-entry` | **默认不一致**，`boot-el=1` 可改成一致。模型默认在 EL2 进入，内核会走 VHE/KVM 路径，与实机不同 | **高**。影响每次启动的代码路径 |
| 4 | GIC 开着安全态：`GICD_CTLR.DS=0`，`SCR_EL3.FIQ=1` | F `cpu.firmware-interfaces` | **不一致**。默认没有安全扩展（只有 `secure-el3` 才开） | **中高**。伪 NMI 的优先级处理与此有关，而死机调查正靠伪 NMI |
| 5 | 看门狗 bark 中断能到 Linux，但 bite 没有复位整机。另一组观察：直接启动后约 35 秒不喂狗会复位。两者的差别没有解释 | M `debugging.md:560-564`；F `cpu.firmware-interfaces` | **不一致**。bite 一定执行 QEMU 的看门狗动作；进入内核时看门狗未启动 | **中**。依赖 bite 恢复的方案在 QEMU 里会误判为可行。先查清差别，再改模型 |
| 6 | Linux 可见内存不连续：0x80000000–0x80600000 等多段不属于 System RAM | F `mem.ram-map` | **部分**。只排除 0xbbb00000–0xbfffffff | **中**。能抓出写死物理地址的代码，但各段归谁、访问后果如何没有测过 |
| 7 | 复位后内存内容不保留 | F `mem.ram-map` | **不一致**。QEMU 复位保留 RAM | **中低**。会让依赖 ramoops 的做法在 QEMU 里看似可行 |
| 8 | SD 卡过不了系统挂起：恢复时报 `-84`，卡被移除，根文件系统丢失 | M `debugging.md:231-235` | **没有**。控制器不模拟调谐结果 | **中**。原因未查明，现在写进模型就是写死现象 |
| 9 | UFS 在 6.12 启动约 3 秒内，hibern8 退出且时钟门控开启时出现一串链路错误 | F `storage.ufs` | **没有** | **中低**。根因未知，同上 |
| 10 | 引导程序留下点亮的面板，扫描 0x9c000000；DPU 接上 IOMMU 域时，SID 0x820/0xc20 报 context fault | F `display.bootloader-framebuffer` | **部分**。`firmware-framebuffer=on` 能显示这块内存，但没有正在取数的 DPU，所以不报 fault | **中**。能抓显示接管顺序的 bug |
| 11 | 驱动按错误的 PHY 版本写寄存器时（标志位撞车），背光亮、屏幕黑，日志无错 | P `:54` | **部分**。有可选的 DSI PHY 数字模型，没有核对它是否会因这组错值而拒绝出图 | **中**。寄存器写错但内核不报错，正是模型该抓的 |
| 12 | 首次点亮面板是黑的，关开一次后正常 | F `display.panel-pipeline`；P `:7` | **没有**，也不应写死 | **低**。原因只是推测 |
| 13 | PMIC RTC 从上次清零起计数，不是从 1970 年起 | M `debugging.md:883` | **有**（可选）。`rtc-epoch` 默认 0，见 [RTC](pm8150-rtc-time.md) | **中低**。可复现时钟倒退的问题 |
| 14 | 外部调试被熔丝关掉：`EDPRSR` 读出 `0x28b`/`0x281` | M `debugging.md:437` | **没有**这些寄存器 | **低** |
| 15 | 启动核 MIDR `0x51df805e`，40 位物理地址，无指针认证，计时器 19.2 MHz | F `cpu.boot-core-id` | **有**；CPU0 原始 ID 寄存器与 `MPIDR_EL1`（MT=1）已对齐 | 已生效 |

## 为什么先做第 1 项

- 它是唯一一条因果已在实机上确认、又曾花掉几天时间的事实。
- 价值不限于这个 bug：fastrpc、rmtfs、远端处理器（q6v5）和 ath10k 都用同一个调用。
- 它用公开的驱动接口就能实现，不需要猜固件内部。

第 2 项同样有实机证据，已接着做完。第 3、4 项影响更广，但会改变每次启动，需要单独的 PR 和回归。

## 与当前主线板级 DT 的对照

DT 取自 tb371fc-mainline 的补丁 0001–0018，用 Linux 7.3.10 在 TCG 里启动，再列出每个设备绑定的驱动。
“已绑定”只说明驱动在**模型**上探测成功，不是实机结论。

### I2C

| 总线 / 地址 | DT 中的器件 | 模型 | 7.3.10 在模型上的结果 |
|---|---|---|---|
| SE3 `0x55` | MM8013 电量计 | 有 | 已绑定，但要给电池 ID（见下） |
| SE5、SE11 `0x11` | KTZ8866 背光 | 有 | 已绑定 |
| SE9 `0x28` | PS5169 Type-C 转接驱动 | 有，地址正确 | 已绑定，但要开 `ps5169-stock-seq=on`：补丁 0018 让驱动写软复位寄存器 `0x9d`，不开就 NACK |
| SE13 `0x60` | 键盘（HID） | 有 | 已绑定 |
| SE15 `0x34`–`0x37` | TFA9894 功放 | 有 | 没有测：测试内核里没有它的驱动 |
| SE19 `0x42` | FSA4480 | 有，按 DIO4480 建模（ID `0xf1`） | fsa4480 驱动已绑定 |
| CCI | 摄像头 `0x10`、`0x20` | **没有** | 测试内核未启用 CCI |

- PS5169 的芯片 ID 是 `0x6987`，驱动和模型一致。`0x5169` 是型号，不是 ID。
- NB7VPQ904M（SE15 `0x1c`）不在这块板的 DT 里。模型只为 6.12 的旧 DT 保留它，默认关闭，不要用于当前 DT。
- SE19 上到底是 FSA4480 还是 DIO4480：DT 来自原厂，ID `0xf1` 来自早先移植时的观察，7.3 上没有在实机确认。
- CTN730（SE1）、SMB1396（SE16）、RTC6226（SE15）只来自原厂 DT，当前 DT 没有，模型里默认关闭。

### PMIC、DSP 与保留内存

| 部分 | 模型 | 缺什么 |
|---|---|---|
| PM8150 / PM8150B / PM8150L | GPIO、温度报警、ADC、电源键、充电、Type-C、VBUS 都已绑定 | ADC 没有给定样本，读数无效，温度读取失败。闪光灯（PM8150L `0xd300`）没有模型，探测报 `-19` |
| SPMI 从设备 `0xb` | **没有** | 身份寄存器不应答，pmic-spmi 不绑定 |
| ADSP、CDSP、SLPI | **没有**执行模型 | 三个 remoteproc 一直处于延迟探测；PAS 调用无人应答 |
| 保留内存 | 用 `-dtb` 时，保留区完全由 DT 决定 | 模型不拦截对这些区域的访问。只有经 SCM 移交的页才拦（第 1 行） |
| WCD938x、QCA6390 | **没有** | 音频编解码与 Wi-Fi/蓝牙芯片都没有模型 |

GPU、显示引擎、视频、PCIe、SD 和 UFS 不在这次对照内：测试内核没有编入或启用它们。
RTC 在这次测试里探测失败（`-95`），原因是测试内核关了 `CONFIG_NVMEM`，与模型无关。

### 7.3 需要而模型原先不应答的读取

这些读取以前会中止来宾，或让请求永远没有回应。现在都有选项，**默认关闭**。
数值从驱动和 DT 推出，**没有一个在实机上量过**。

| 选项（`-global`） | 作用 | 不开的后果 |
|---|---|---|
| `qcom-pdc.reference-irq-param=on` | PDC `0x100c` 返回引脚数 | PDC 探测时外部中止 |
| `qcom-sm8250-rpmh.reference-vote-read=on` | 读回稳压器的投票值；没人投过票就是 0 | 第一个稳压器读请求没有回应，启动停住 |
| `qcom-sm8250-geni-i2c.nack-length-reference=on` | I2C NACK 之后读 `0x910` | 任何一次 NACK 都让内核 panic |
| `mm8013-reference.raw-samples=00=0101` | 电池 ID，由使用者给定 | 默认是 0（未知），电量计驱动拒绝它；充电和 Type-C 驱动随之等待 |

电池 ID：上游驱动只接受 `0x101` 和 `0x102`。本机是哪一个没有核实。

### 启动当前 DT 所需的选项

```
-machine tb371fc,hyp-timer-ppi=10,psci-cpuidle-reference=on,geni-i2c-enabled=on,\
aop-profile=reference-qdss-vote,rpmh-profile=reference,\
spmi-profile=reference,smem-profile=reference-empty,\
usb-reference=on,pmic-io-reference=on,mm8013-reference=on,\
ps5169-reference=on,ps5169-stock-seq=on,dio4480-reference=on,\
ktz8866-reference=on,tfa9894-reference=on,kbd-hid-reference=on,\
tlmm-reserved-gpio-reference=on,ufs-enabled=off
-global qcom-pdc.reference-version=0x20000
-global qcom-refgen.boot-disabled-reference=on
-global qcom-sm8250-geni-hs.enabled-reference=on
-global qcom-tcsr-mutex.boot-unlocked-reference=on
-global ps5169-reference.handoff-file=<合成的交接文件>
-global ps5169-reference.firmware-powered=on
-global dio4480-reference.firmware-powered=on
```

再加上表中的四个选项。内核命令行用了 `cpuidle.off=1`（现在不再需要，见下）、`clk_ignore_unused`、`pd_ignore_unused` 和 `regulator_ignore_unused`。
GPUCC 和 DISPCC 默认关闭。7.3.10 的这两个驱动要用 [gpucc](gpucc-sm8250.md) 里列的七个选项才能探测并启动 PLL。没有运行 GPU 或显示驱动。

### cpuidle 变慢和 DWC3 复位超时的原因

**变慢来自测试内核的配置，不是模型少了什么。** 测试内核是 `HZ=250`、周期时钟（没开 `NO_HZ_IDLE`）。板级 DT 的 idle 状态带 `local-timer-stop`，每次进出 idle 都要拿 tick broadcast 和 CPU PM 的全局锁。八个 vCPU 每个 tick 都醒，就在这两把锁上空转。采样时大多数 vCPU 停在 `queued_spin_lock_slowpath`。

下表是运行 `/init` 前的内核时间，主机有 4 个核。

| 内核 | cpuidle | 主机空闲 | 主机另有两个满载进程 |
| --- | --- | --- | --- |
| 周期时钟 | 开 | 7.9–8.2 秒 | 12.9–15.6 秒 |
| 周期时钟 | 关 | 5.7 秒 | 5.8 秒 |
| `NO_HZ_IDLE` | 开 | 5.2–5.3 秒 | 5.6–6.1 秒 |

所以测试内核应该打开 `NO_HZ_IDLE`，不需要 `cpuidle.off=1`。

**DWC3 超时是模型的问题，已修。** 复位在来宾时间里早已到期，但模型要等 QEMU 的定时器回调才清 `DCTL.CSFTRST`。来宾一直读寄存器时，这个回调会来晚。失败的那次，内核读了 1000 次就放弃（约 1.6 毫秒），回调晚了 3.0 毫秒。现在读完成位时，模型会先处理已经到期的命令。

## 第 3 项：在 EL1 进入内核

机器选项 `boot-el=1` 让八个核都在 EL1 进入内核。默认仍是 `boot-el=2`，行为不变。

- 要配 `-kernel` 用，不能和 `secure-el3=on` 一起用。迁移两端的设置必须相同。
- CPU 仍然有 EL2，只是来宾进不去。PSCI 仍走 SMC，由模型应答。
- 模型里没有 hypervisor 代码，所以设了 `HCR_EL2.HCD`，来宾执行 `HVC` 会得到未定义指令异常。**这是假设**：实机的 hypervisor 可能会应答 `HVC`。`HCR_EL2`、`CNTHCTL_EL2` 等 EL2 寄存器在实机的 EL1 读不到。
- 7.3.10 在 EL1 用虚拟定时器，所以不需要 `hyp-timer-ppi=10`；八个核都上线，绑定的设备和 EL2 进入时相同。
