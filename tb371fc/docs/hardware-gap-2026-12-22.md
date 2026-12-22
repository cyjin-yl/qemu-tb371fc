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
| 2 | 不保留 GPIO 28–31 时，探测 TLMM 会让整机挂死；只保留这四个就够 | F `tlmm.reserved` | **部分**。生成的 DT 有保留声明，但寄存器照常读写，漏写保留的 DT 在 QEMU 里能启动 | **高**，改动小。建议下一步做：访问即外部中止 |
| 3 | 从 ABL 和 kexec 进入内核都在 EL1 | F `boot.abl-entry`、`boot.kexec-entry` | **不一致**。模型在 EL2 进入，内核会走 VHE/KVM 路径，与实机不同 | **高**。影响每次启动的代码路径，但会牵动现有的 HYP timer 测试 |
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
| 15 | 启动核 MIDR `0x51df805e`，40 位物理地址，无指针认证，计时器 19.2 MHz | F `cpu.boot-core-id` | **有** | 已生效 |

## 为什么先做第 1 项

- 它是唯一一条因果已在实机上确认、又曾花掉几天时间的事实。
- 价值不限于这个 bug：fastrpc、rmtfs、远端处理器（q6v5）和 ath10k 都用同一个调用。
- 它用公开的驱动接口就能实现，不需要猜固件内部。

第 2 项同样有实机证据，改动更小，适合接着做。第 3、4 项影响更广，但会改变每次启动，需要单独的 PR 和回归。
