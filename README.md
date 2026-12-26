# QEMU TB371FC

[![TB371FC public functional gates](https://github.com/cyjin-yl/qemu-tb371fc/actions/workflows/tb371fc.yml/badge.svg?branch=tb371fc)](https://github.com/cyjin-yl/qemu-tb371fc/actions/workflows/tb371fc.yml)

面向 **Lenovo TB371FC（联想小新 Pad Pro 12.7，2023；Qualcomm SM8250-AC / Kona）** 的实证驱动整机 QEMU 分支（基于 **QEMU 11.1.3**，默认分支 `tb371fc`，机器类型 `-M tb371fc`）。

- 跨仓库总览：[`cyjin-yl/tb371fc-index`](https://github.com/cyjin-yl/tb371fc-index)
- 跨仓库硬件契约：[`tb371fc/docs/cross-project-hardware-contract.md`](tb371fc/docs/cross-project-hardware-contract.md)
- 配套系统仓库：[`cyjin-yl/tb371fc-mainline`](https://github.com/cyjin-yl/tb371fc-mainline)（Linux 7.3.y & UEFI）、[`cyjin-yl/UniXNU-tb371fc`](https://github.com/cyjin-yl/UniXNU-tb371fc)（macOS 27 & NativeMetal）、[`cyjin-yl/sosetta`](https://github.com/cyjin-yl/sosetta)（纯 Rust 指令转译与加速）

---

## 核心原则

1. **真实硬件证据与公开源码背书**：每个建模的寄存器、时钟树、电源域、DMA 路径和固件契约都对应平板只读实证或公开驱动/硬件文档；绝不虚构硬件寄存器值。
2. **失败关闭（Fail-closed）**：未建模的 MMIO 窗口、未知控制位和不支持的协议默认拒绝并返回异常，不靠静默吞写蒙混过关。
3. **显式参考开关（Opt-in）**：实验性或参考级硬件子系统通过显式机器属性开启，保证旧基线与已冻结门禁零回归。
4. **禁止透传与私有内容**：Adreno 650 图形模型完全按真实硬件寄存器/PM4/IR3 行为建模，禁止宿主图形 API 透传；仓库不含任何私有固件、设备序列号或 Apple 二进制。

---

## 当前能力与进展（2026-12-26）

| 子系统 | 已建模并验证的能力 | 关键文档 / PR |
| --- | --- | --- |
| **CPU、中断与内存虚拟化** | 8 核 **Cortex-A77**（MIDR `0x411fd0d0`，匹配实机 CPU 4–7）+ Cortex-A55、GICv3、精确架构与 MMIO 计时器、EL1/EL2 启动入口、PSCI 唤醒/空闲、**SMMUv2 Stage 1**（含每线程 DMA TLB 与上下文故障综合症）。 | [ci.md](tb371fc/docs/ci.md), [psci-wakeup.md](tb371fc/docs/psci-wakeup.md) |
| **Adreno 650 GPU（3D / 2D / Compute 设备子集）** | 覆盖已独立验证的寄存器/MMIO、PM4/CP、3D/2D/Compute 管线子集（FP16/RGBA16F/R8/A8/UBWC、MRT、片元导数、各向异性采样、Wave Uniform、IR3 快速路径与 [#273](https://github.com/cyjin-yl/qemu-tb371fc/pull/273)/[#274](https://github.com/cyjin-yl/qemu-tb371fc/pull/274) 的 8 核并行 16 行光栅化条带与每线程 DMA TLB）。公开 CI 的 authored-AFUC 消费者门禁显式限定为受控设备子集（`oem_firmware_boot_tested=false`、`pm4_handler_tested=false`），**不**宣称本仓库 CI 已覆盖 OEM SQE 固件完整启动或端到端 macOS 桌面图形渲染。 | [adreno-a650-nativemetal-device.md](tb371fc/docs/adreno-a650-nativemetal-device.md), [adreno-a650-3d-g5.md](tb371fc/docs/adreno-a650-3d-g5.md), [native-adreno.md](tb371fc/docs/native-adreno.md) |
| **显示、MDSS / DPU / DSI / DisplayPort** | 双通道 DSI + NT36532 DSC、DPU 线性与 UBWC 扫描输出、MDSS/DISPCC/DSI 7nm PLL；Linux 7.3 的 [DP 主机参考模型](https://github.com/cyjin-yl/qemu-tb371fc/pull/272) 默认拒绝 AUX GO。开启 `qcom-sm8250-dp-host.aux-timeout-reference=on` 且 AUX 已启用并解除复位时，GO 置位 `DP_INTR_TIMEOUT`，可经 MDSS 送达 GIC SPI 83。模型不返回 DPCD/EDID 数据，也不置位 `AUX_XFER_DONE`。 | [dpu-linear-reference.md](tb371fc/docs/dpu-linear-reference.md), [dp-host-reference.md](tb371fc/docs/dp-host-reference.md), [dual-dsi-nt36532-dsc.md](tb371fc/docs/dual-dsi-nt36532-dsc.md) |
| **USB 与 Type-C 数字接口** | DWC3 xHCI（含 [#272](https://github.com/cyjin-yl/qemu-tb371fc/pull/272) hi-lo `ERSTBA` 修复）、USB QMP 组合 PHY、PM8150 `TYPEC_SM_STATUS_REG`。可选的 **PS5169** 参考模型通过 GENI SE9 I²C 读写路由（`0x40`）、AUX 极性与监控（`0x9f`、`0xa0`）及 HPD（`0xa1`）等配置字节。该模型不检测线缆，不模拟 SuperSpeed 或 DP 信号，也不支持 USB PD 协商或 DP Alt Mode 协商。 | [ps5169-reference.md](tb371fc/docs/ps5169-reference.md), [usb-dwc3-debug.md](tb371fc/docs/usb-dwc3-debug.md) |
| **存储（UFS & SDCC2 microSD）** | UFS 主机/PHY LUN0（服务 Linux、Android 及 UniXNU macOS 根文件系统）与 **SDCC2 microSD**（`sdcc2-reference=on`），通过纯源码 UEFI `SdhciMsmDxe` + Secure Boot 签名 GPT FAT32 启动全链路验证。 | [sdhci2-reference.md](tb371fc/docs/sdhci2-reference.md), [sdhci-sm8250.md](tb371fc/docs/sdhci-sm8250.md) |
| **时钟、电源域与总线外设** | RPMh / AOP / AOSS、GCC、CAMCC、DISPCC、VIDEOCC、GPUCC、NPUCC、LLCC、各子系统 GDSC、GENI UART/I2C/SPI、SPMI、PM8150/PM8150B（含充电看门狗与恢复测试）、ADC5、PON/RTC 与内存负荷死机复现开关（`scm-mem-assign-reference=on`，[#253](https://github.com/cyjin-yl/qemu-tb371fc/pull/253)）。 | [tb371fc/docs/](tb371fc/docs/) |

---

## 已验证的客户机目标

| 客户机系统 | 当前验证状态 |
| --- | --- |
| **Mainline Linux 7.3.y**（`tb371fc-mainline`） | 板级 DT 启动到用户态，验证 `msm.ko` 加载、`msm_dpu` 与 `msm-dp-display` 驱动绑定及 HDMI 音频编解码器注册。USB-C/DP 验证限于 PS5169 数字寄存器配置、`card0-DP-1` 枚举和 AUX 超时中断。连接器保持 `disconnected`，不支持链路训练或端到端 DP 音视频输出。另验证充电看门狗咬死与恢复，以及 `7.3.4–7.3.9` 内存死机复现与 `7.3.10` 修复验证。 |
| **纯源码 UEFI**（`tb371fc-mainline/uefi/`） | `-M tb371fc,sdcc2-reference=on` 下 EL2 与 EL1 均通过签名 GPT FAT32 内核启动至 `/init`（Secure Boot 生效，未签名/篡改/错密钥镜像均被拒绝）。 |
| **macOS 27 / UniXNU**（`UniXNU-tb371fc`） | 为外部 `UniXNU-tb371fc` 客户机提供已按组件门禁验证的 ARM64 平台、SMMUv2、UFS LUN0、DPU 线性扫描输出及 Adreno 650 设备模型子集（含 authored-AFUC 消费者回归）。端到端 macOS 桌面渲染（`WindowServer`/`loginwindow`）与 OEM SQE 固件完整执行不在本仓库公开 CI 验收门禁范围内，由独立端到端验收与 `UniXNU-tb371fc` 仓库另行跟踪。 |
| **Linux 6.12 & 原厂 Android 基线** | 8 核 Linux 6.12 用户态与 UFS/SMMU I/O 通过；未修改原厂生产内核在测试 initramfs 下完成板级探针与正常关机。完整原厂 Android 用户态与物理芯片级时序/功耗/射频仍不在宣称范围内。 |

---

## 构建与测试

推荐直接复用 GitHub Actions `tb371fc` 分支的 CI 预编译 `qemu-system-aarch64` 产物，或在 Linux 主机上用仓库专用的 TB371FC 构建脚本编译（会启用 `configs/devices/aarch64-softmmu/tb371fc.mak` 里的 `CONFIG_LENOVO_TB371FC=y` 及配套软件模型特性）：

```sh
tb371fc/scripts/build.sh
# 默认产出 build-tb371fc/qemu-system-aarch64（可用 BUILD_DIR=... JOBS=... 覆盖）

# 运行 components 门禁前需先编译配套 C QTest 可执行文件
ninja -C build-tb371fc \
  tests/qtest/tb371fc-smmuv2-test \
  tests/qtest/tb371fc-tlmm-test \
  tests/qtest/tb371fc-pdc-test
```

运行代表性设备与显示回归测试（完整门禁列表见 [`tb371fc/docs/ci.md`](tb371fc/docs/ci.md) 与 [`.github/workflows/tb371fc.yml`](.github/workflows/tb371fc.yml)）：

```sh
python3 tb371fc/scripts/ci_device_tests.py \
  --qemu build-tb371fc/qemu-system-aarch64 \
  --build-dir build-tb371fc \
  --out /tmp/tb371fc-ci-out \
  --suite components
python3 tb371fc/tests/test_dp_linux73_reference.py --qemu build-tb371fc/qemu-system-aarch64
python3 tb371fc/tests/test_dpu_linear_core.py --out /tmp/tb371fc-dpu-core
```

---

## 文档、证据与许可证

- **设备模型契约文档**：[`tb371fc/docs/`](tb371fc/docs/)
- **可复核历史运行证据**：[`tb371fc/evidence/`](tb371fc/evidence/)（保留 2026-11 起全部阶段性实证与原始前沿记录）
- **测试套件与夹具**：[`tb371fc/tests/`](tb371fc/tests/)
- **许可证**：遵循上游 QEMU 许可证（以各文件 SPDX 与根目录 [LICENSE](LICENSE) / [COPYING](COPYING) 为准）。
