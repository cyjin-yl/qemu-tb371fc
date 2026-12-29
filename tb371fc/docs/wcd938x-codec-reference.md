# WCD938x 音频编解码器审计与枚举占位（`wcd938x-reference`）

## 结论

- 真实设备 DT（Android 4.19 vendor 树）里有音频编解码器：Qualcomm WCD938x。它是拆分式 SoundWire 从机，挂在 `bolero-cdc` 的 rx / tx 两个 SoundWire 主控下（GIC SPI 298 / 297）。
- 本仓库模型里没有 WCD938x，也没有它上游的任何一环（ADSP、GLINK、APR、q6afecc、LPASS macro、SoundWire 主控）。唯一与音频相关的模型是 `tfa9894-reference`（I2C15 上四个 TFA9894 功放端点）。
- "加一个最小 codec 模型让音频设备枚举"在来宾里不可达：枚举链的每一环都要 ADSP 固件和 GLINK/APR 传输，单独一个 codec 模型无法让任何音频设备绑定。
- 因此实现为默认关闭的枚举占位 `wcd938x-reference`：只按实机路径声明 DT 节点和 QOM 对象，不映射、不应答任何寄存器，访问显式中止。
- 这个占位不构成音频通路、音频枚举或硬件就绪的证明。

## 实机事实与出处

出处：

- `tb371fc/evidence/expansion-20261123/android-device-inventory.json`（sha256 `3797824168bc12cd65d8079ffe428c45a4126f54b2170460981ee8903d504263`），被动 DT 采集。
- `tb371fc/evidence/expansion-20261123/android-sysfs-hardware.json`，实机 sysfs 的绑定驱动。
- 主线 `tb371fc/sources/qce-bam-sm8250/primary-upstream/arch/arm64/boot/dts/qcom/sm8250.dtsi`。

实机 vendor DT 的音频节点（`…` 代表 `/soc/qcom,msm-audio-apr/qcom,q6core-audio`）：

| 节点 | compatible | 关键属性 | 实机绑定驱动 |
| --- | --- | --- | --- |
| `/soc/qcom,lpass@17300000` | `qcom,pil-tz-generic` | `reg = <0x17300000 0x100>` | `subsys-pil-tz` |
| `/soc/qcom,msm-audio-apr` | `qcom,msm-audio-apr` | 无 `reg` | `audio_apr` |
| `…/qcom,q6core-audio` | `qcom,q6core-audio` | — | `q6core_audio` |
| `…/sound` | `qcom,kona-asoc-snd` | `asoc-codec-names = "msm-stub-codec.1", "bolero_codec", "msm-ext-disp-audio-codec-rx"` | `kona-asoc-snd` |
| `…/bolero-cdc` | `qcom,bolero-codec` | — | `bolero-codec` |
| `…/bolero-cdc/rx-macro@3200000` | `qcom,rx-macro` | `reg = <0x3200000 0>` | `rx_macro` |
| `…/rx-macro@3200000/rx_swr_master` | `qcom,swr-mstr` | `interrupts = <0 298 4>`；`interrupt-names = "swr_master_irq"`；`#address-cells = <2>`；`#size-cells = <0>` | `swr-wcd` |
| `…/rx_swr_master/wcd938x-rx-slave` | `qcom,wcd938x-slave` | `reg = <13 0x01170224>` | SoundWire 从机 |
| `…/bolero-cdc/tx-macro@3220000` | `qcom,tx-macro` | `reg = <0x3220000 0>` | `tx_macro` |
| `…/tx-macro@3220000/tx_swr_master` | `qcom,swr-mstr` | `interrupts-extended = <1 0 297 4 117 109 4>`；`interrupt-names = "swr_master_irq", "swr_wake_irq"` | `swr-wcd` |
| `…/tx_swr_master/wcd938x-tx-slave` | `qcom,wcd938x-slave` | `reg = <13 0x01170223>` | SoundWire 从机 |
| `…/bolero-cdc/wcd938x-codec` | `qcom,wcd938x-codec` | 四个 supply：`cdc-vdd-buck`、`cdc-vdd-mic-bias`、`cdc-vdd-rxtx`、`cdc-vddio` | `wcd938x_codec` |

`interrupts-extended` 的两个 phandle：1 是 `/soc/interrupt-controller@17a00000`（`arm,gic-v3`），117 是 `/soc/interrupt-controller@b220000`（`qcom,kona-pdc`）。所以 `<0 297 4>` 是 GIC SPI 297，`<109 4>` 是 PDC 输入 109。

同在 `bolero-cdc` 下、本次没有建模的节点：`wsa-macro@3240000` 与 `wsa_swr_master`（SPI 202）及其四个 `qcom,wsa881x` 从机、`va-macro@3370000`、`bolero-clk-rsc-mngr`。此外还有 `lpi_pinctrl@33c0000`（`qcom-lpi-pinctrl`）和 `/soc/pinctrl@f000000/wcd938x_reset_active`、`wcd938x_reset_sleep`。

## 模型现状

- `hw/arm/lenovo-tb371fc.c` 在本次改动之前不含 WCD、SoundWire、LPASS、bolero 的任何实现；仓库没有 `hw/soundwire` 目录。
- 实机音频地址都没有映射：`0x17300000`、`0x03200000`–`0x03250000`、`0x03370000`、`0x033c0000` 在来宾访问时同步外部中止（qtest 实测，见"测试与实际结果"）。
- 唯一音频相关模型是 `tfa9894-reference`（见 `tb371fc/docs/tfa9894-reference.md`），对应 I2C15 上的 `tfa98xx@34..37`，与 WCD938x 无关。

## 完整枚举链缺口：真枚举还需要什么

主线 `sm8250.dtsi` 里的枚举链，以及每一环在 QEMU 侧还缺什么：

| 环节 | 主线节点（`sm8250.dtsi` 行号） | 来宾驱动需要什么 | QEMU 模型现状 |
| --- | --- | --- | --- |
| ADSP PAS | `adsp: remoteproc@17300000`，`qcom,sm8250-adsp-pas`（5958） | PIL 加载 ADSP 固件，PDC 与 smp2p 中断 | 无，`0x17300000` 未映射 |
| GLINK | `glink-edge`，`label = "lpass"`，IPCC mailbox | IPCC mailbox 与 GLINK 协议 | 无 |
| APR | `apr`，`qcom,apr-v2`（5997） | ADSP 固件内的 APR 服务应答 | 无 |
| q6afe / q6afecc | `service@4`，`qcom,q6afe`（6009）→ `clock-controller`，`qcom,q6afe-clocks`（6020） | AFE 时钟投票 | 无 |
| LPASS macro | `rxmacro@3200000`（2688）、`txmacro@3220000`（2734）、`vamacro@3370000`（2674）、`wsamacro@3240000`（2631），时钟来自 `&q6afecc` | macro 寄存器与 q6afecc 时钟 | 无 |
| SoundWire 主控 | `swr1: soundwire@3210000`，SPI 298（2708）；`swr2: soundwire@3230000`，SPI 297（2755）；`qcom,soundwire-v1.5.1`，时钟来自对应 macro | 主控寄存器、时钟、IRQ | 无 |
| SoundWire 总线枚举 | 无独立节点 | SoundWire 协议：总线复位、读 DP0/ID、分配设备号、端口与通道配置 | 无 |
| WCD938x 从机 | `sm8250.dtsi` 里没有 wcd938x 节点 | 从机寄存器（SDW regmap）、SDW ID 匹配、复位 GPIO、供电 | 无，本次只加 DT/QOM 占位 |
| ASoC 声卡 | 板级 `sound` 节点 | 声卡节点与 DAI 链接 | 无 |

结论：要让 WCD938x 真正枚举，至少需要 ADSP PAS、IPCC/GLINK、APR、q6afecc、四个 LPASS macro、SoundWire 主控和 SoundWire 从机协议栈；单独一个 codec 模型做不到。

仓库内的主线 dts 目录只有 `sm8250.dtsi`，其中 macro 和 SoundWire 主控都是 `status = "disabled"`，整个目录没有任何 wcd938x 节点。

## `wcd938x-reference=on` 的精确声明

机器属性：`-machine tb371fc,wcd938x-reference=on`。默认 `off`，机器创建后不可改。

DT 节点共 10 个。`on` 相对 `off` 的 FDT 差异恰为这 10 个节点，其余节点的属性逐字节不变。

| 节点 | 声明的属性 | 与实机的差异 |
| --- | --- | --- |
| `/soc/qcom,msm-audio-apr` | `compatible`；`qemu,wcd938x-reference-note` | 多一个 note 属性 |
| `…/qcom,q6core-audio` | `compatible` | 无 |
| `…/bolero-cdc` | `compatible` | 无 |
| `…/bolero-cdc/rx-macro@3200000` | `compatible`；`reg = <0 0x03200000 0 0>` | 实机 `reg = <0x3200000 0>`，按生成 FDT 的 `/soc` 两地址两尺寸单元展开 |
| `…/rx-macro@3200000/rx_swr_master` | `compatible`；`#address-cells = <2>`；`#size-cells = <0>`；`interrupts = <0 298 4>`；`interrupt-names = "swr_master_irq"` | 实机还有 `clocks`、`clock-names`、`phandle` |
| `…/rx_swr_master/wcd938x-rx-slave` | `compatible`；`reg = <13 0x01170224>` | 无 |
| `…/bolero-cdc/tx-macro@3220000` | `compatible`；`reg = <0 0x03220000 0 0>` | 同 rx macro |
| `…/tx-macro@3220000/tx_swr_master` | `compatible`；`#address-cells = <2>`；`#size-cells = <0>`；`interrupts = <0 297 4>`；`interrupt-names = "swr_master_irq"` | 实机是 `interrupts-extended`，这里只取 GICv3 元组；PDC 元组 `<117 109 4>` 和 `swr_wake_irq` 未声明 |
| `…/tx_swr_master/wcd938x-tx-slave` | `compatible`；`reg = <13 0x01170223>` | 无 |
| `…/bolero-cdc/wcd938x-codec` | `compatible` | 实机还有四个 supply 和 `phandle` |

不声明的项及原因：

- 任何 `status`：占位不宣称启用或禁用。
- 任何 `phandle`、`clocks`、`clock-names`、`pinctrl`、supply、复位 GPIO：它们引用其它未建模节点，或需要真实行为。
- TX 主控的 `swr_wake_irq`（PDC 输入 109）：生成 FDT 里没有 `qcom,kona-pdc` 节点（模型有 PDC 设备但不进 DT），无法表达 `interrupts-extended` 的第二个元组。
- `wsa-macro`、`wsa_swr_master`、四个 `wsa881x`、`va-macro`、`bolero-clk-rsc-mngr`、`lpi_pinctrl`、`sound` 声卡节点：超出本次范围。
- `qemu,wcd938x-reference-note` 是唯一不属于实机 DT 的属性，放在 APR 节点上，内容写明"仅枚举占位、地址不映射、访问中止"。

QOM 对象三个，类型 `tb371fc-wcd938x-reference`，属性只读：

| QOM 路径 | `role` | `swr-master-spi` | `device-number` | `slave-id` |
| --- | --- | --- | --- | --- |
| `/machine/wcd938x-rx-slave` | `rx-slave` | 298 | 13 | `0x01170224` |
| `/machine/wcd938x-tx-slave` | `tx-slave` | 297 | 13 | `0x01170223` |
| `/machine/wcd938x-codec` | `codec` | 0 | 0 | 0 |

每个对象另有 `dt-path` 和 `compatible`，取值与上表节点一致。

行为：

- 不创建 MemoryRegion，不映射 MMIO，不分配 IRQ，不连接 GIC。
- 上述音频地址的读写在 `on` 和 `off` 下都同步外部中止。
- 迁移：配置段 `tb371fc/wcd938x-reference-config`。`on`→`off` 的目标拒绝加载，`on`→`on` 可以迁移。

## 测试与实际结果

命令：

```
JOBS=4 BUILD_DIR=<build> tb371fc/scripts/build.sh
python3 tb371fc/tests/test_wcd938x_reference.py --qemu <build>/qemu-system-aarch64 --out <dir>
```

需要 `aarch64-linux-gnu-gcc`，与 `test_scm_mem_assign.py` 相同。

五个测试：

| 测试 | 验证内容 |
| --- | --- |
| `test_default_board_declares_nothing` | `off`：机器属性为 false，没有 QOM 子对象，10 个节点都不在 DTB 里 |
| `test_placeholder_declares_exactly_the_captured_nodes` | `on`−`off` 的节点集恰为 10 个；公共节点属性不变；逐属性对照实机采集；没有 `status` |
| `test_placeholder_qom_objects` | 三个 QOM 对象的六个属性对照实机采集 |
| `test_every_audio_address_aborts` | 9 个地址 × 读/写 × `on`/`off` 共 36 次访问全部同步外部中止（EC 0x25、DFSC 0x10、FAR 等于访问地址、WnR 与读写一致） |
| `test_migration_requires_the_same_placeholder` | `on`→`off` 目标进程非零退出；`on`→`on` 迁移完成 |

实际结果（2026-12-30，Crater CPU devbox，专用构建加 TCG）：构建成功，`hw/arm/lenovo-tb371fc.c` 无告警；五个测试全部通过（`Ran 5 tests — OK`）。运行主机与收据不留在仓库里。

预期值全部取自实机采集 JSON，不取自 C 常量。首次运行靠这一点查出 C 常量里的从机 ID 写错（`0x01170074` / `0x01170073`），已按采集值改为 `0x01170224` / `0x01170223`。

没有做的事：

- 没有注册进 `scripts/ci_device_tests.py` 的公共 CI 计划（与 `tlmm-reserved`、`scm-mem-assign` 相同），没有改 `.github/workflows/tb371fc.yml`。
- 没有在真实来宾内核里验证；本仓库范围内没有可启动的音频来宾。

## DT 保真审计结论

- 实机有、模型无：WCD938x 的 rx/tx 从机身份、`bolero-cdc` 路径、rx/tx macro 地址、SoundWire 主控 SPI 298/297。
- 本次提升：`wcd938x-reference=on` 时，上述路径和身份可以从生成 FDT 读出，与实机采集逐属性一致。
- 仍然缺：见"完整枚举链缺口"；以及 `wsa881x`、`va-macro`、`lpi_pinctrl`、复位 pinctrl、声卡节点。

## tb371fc-index 保真矩阵条目（建议文本，未提交到该仓库）

| 项 | 实机 | 模型（默认） | 模型（`wcd938x-reference=on`） | 状态 |
| --- | --- | --- | --- | --- |
| WCD938x rx SoundWire 从机 | `qcom,wcd938x-slave`，`reg = <13 0x01170224>`，主控 SPI 298 | 无 | DT 节点加 QOM 对象，不映射寄存器 | 枚举占位 |
| WCD938x tx SoundWire 从机 | `qcom,wcd938x-slave`，`reg = <13 0x01170223>`，主控 SPI 297 | 无 | 同上 | 枚举占位 |
| `qcom,wcd938x-codec` | 有，四个 supply | 无 | DT 节点，只有 `compatible` | 枚举占位 |
| ADSP / GLINK / APR / q6afecc / LPASS macro / SoundWire 主控 | 有 | 无 | 无 | 缺失 |
| 音频设备枚举与播放 | 有 | 无 | 无 | 不支持 |

## 未核实项

- 主线 wcd938x 驱动的 SDW ID 表与 vendor DT `reg` 第二单元（`0x01170224` / `0x01170223`）的对应关系：仓库的 `primary-upstream` 树里没有 `drivers/soundwire`，无法核对。
- PDC 输入 109 到 `swr_wake_irq` 的具体路由没有核对。
- `wsa881x`、`va-macro` 的实机绑定细节只核对了 sysfs 里的驱动名。

## 非声明

- 不存在音频通路、ADSP、SoundWire 传输、中断或模拟输出。
- DT 节点存在不等于设备枚举成功，也不等于硬件就绪。
