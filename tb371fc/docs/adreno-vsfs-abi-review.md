# A650 原生 VS/FS ABI 独立审阅

本轮修正了两项会让手写测试“QEMU 通过、原生约束不成立”的问题：片元寄存器分配不足，以及全局读取前后的调度缺口。另从真机保存的 program.bin 以有界解析器提取了三份原生阶段、常量和原始描述符。真实 VS 的零 VFD 输入、常量读取与受限 XY 裁剪经过独立检查。这里没有把这些结果扩展为完整 VS/FS、平滑插值或完整 Android GPU 支持。

审阅基线是已发布提交 `167c7be88f28438ddd0c270bd2b5ac6c1c581cdb`；本地稀疏检查点为 `ab48a94f4df3c5017bd476704865030af859997f`。基线源码哈希在 [baseline-source-manifest.json](../evidence/adreno-vsfs-abi-20261130/baseline-source-manifest.json)。下文的 M1–M15 指向 [Mesa 25.1.9 来源清单](../evidence/adreno-vsfs-abi-20261130/mesa-abi-sources.json)，每项包含文件名和 SHA-256。审阅只修改了独立测试、解析器、证据和被明确授权的 fixture；生产实现由主线集成。

## 1. 两项已经证实的旧 fixture 风险

### FS 的资源声明越界

旧 `SP_FS_CTRL_REG0=0x81000280` 声明了 5 个完整 vec4 寄存器，即 r0–r4。FS 的 `ldg.a.f32 r4.y, ..., 4` 实际写入 r4.y、r4.z、r4.w、r5.x，所需资源为 6 个 vec4。字段是数量：HALFREGFOOTPRINT 为位 1–6，FULLREGFOOTPRINT 为位 7–12；Mesa 发出的是 `max_reg + 1`。[M1: 4675–4676; M2: 159–170]

独立反例在基线分别声明 full_count 为 5、6、0，三者都返回 complete，均写出 4 个像素。这直接证明基线没有使用资源声明约束寄存器访问。结果及编译来源保存在 [footprint/result.json](../evidence/adreno-vsfs-abi-20261130/footprint/result.json) 和相邻 receipt。主线已经把 fixture 的声明改成 `0x81000300`，并接入 IR3 容量校验。

### LDG.A 的延迟与完成同步

旧 FS 在三条 MOV 后立即执行 LDG.A，然后直接执行裸 END。Mesa 对 A650 的 ALU→内存依赖要求 6 个延迟槽；全局 load 的结果标记为需要 SY，END 在编译器 IR 中引用着色器输出，因此也需要等待该输出。[M4: 163–165; M5: 103–106; M13: 1232–1246; M6: 521–523, 656–660; M7: 5718–5722]

最小修正的指令序列是：

```text
mov.u32u32 r0.z, 0x30000
mov.u32u32 r0.w, 6
mov.u32u32 r4.y, 0
(rpt5)nop
ldg.a.f32 r4.y, g[r0.z+(r4.y<<2)], 4
(sy)end
```

新增 NOP 编码为 `0x0000050000000000`，修改后的 END 为 `0x1300000000000000`。Mesa 的 cat0 定义把 REPEAT 放在位 40–42、SY 放在位 60；官方 disassembler 已核对上述 exact words。[M9: 39–44; [反汇编](../evidence/adreno-vsfs-abi-20261130/schedule/fs-scheduled.asm)]

C 测试的 6 组检查通过，像素和目标缓冲哈希不变。基础绘制的“已执行编码指令数”从 26 变成 30，带额外 VS 指令的例子从 29 变成 33，访存失败 PC 从 3 变成 4；这不是硬件周期计数。`shader_global_bytes_read` 仍为 64，因为它统计 palette 读取。完整修正建议、派生脚本及日志在 [schedule](../evidence/adreno-vsfs-abi-20261130/schedule/receipt.json)。该目录的 patch 是历史审阅建议，不应覆盖主线已经继续修改的 C 测试。

VS 的普通 MOV→END 不要求同样的固定 ALU 延迟；Mesa 对 END 有明确例外，因此没有把这一例外误报成 VS 缺陷。[M5: 99–101]

以上修正符合已查明的 Mesa 分配和调度约束。它们没有替代真机上执行该手写程序的验证；QEMU 的 IR3 核心仍是同步功能模型，不是周期模型。

## 2. 真机 program.bin 的有界解析

输入来自既有 ES 3.00 highp MRT 捕获，压缩文件 SHA-256 为：

```text
e66fd7b261cb4468bd8ed1c4e6ccab038c62acb026118d2d17736428c90c2e1b
```

解析器验证 4 字节未压缩长度、精确 zlib 结束位置、版本、顶层与阶段描述符范围、记录数量、代码及常量的 stride。长度上限是 1 MiB；尾随数据、截断和越界均被拒绝。内层 shader_info、20 字节描述符、40 字节常量记录和 config 字段来自 Mesa pgmdump2；32 字节顶层表是对此捕获版本验证的扩展，未宣称能解码任意 Qualcomm 二进制。[M8: shader_info, shader_desc, shader_constant, shader_config]

| 阶段 | 原始代码大小 | 完整 vec4 | 半精度 vec4 | 可确定的语义 |
|---|---:|---:|---:|---|
| FS | 32 字节 / 4 槽 | 3 | 0 | c0 → r0、r0 → r1、r0 → r2 的 vec4 MOV，随后 END |
| VS | 512 字节 / 64 槽 | 1 | 1 | 前 8 条活跃指令消费 VertexID，索引常量并写 position |
| 第二份 VS | 512 字节 / 64 槽 | 1 | 1 | 与第一份代码和 8 个常量逐字相同 |

VS 的标量常量索引为 0–7，值依次为 `bf800000 40400000 bf800000 bf800000 bf800000 40400000 00000000 3f800000`。使用 0、1、2 作为输入索引时产生 (-1,-1,0,1)、(3,-1,0,1)、(-1,3,0,1)。这通过真实指令的数据流得出并经过 IR3 执行检查；不是替换 shader 输出。FS 的 c0 是动态 uniform，不属于提取出的 literal 常量，不能因为没有 literal 记录就补零。

原始 FS 只有 32 字节。额外提供的 128 字节 fetch 文件明确标注为追加零尾部，原始前缀不变；512 字节 VS 原始 payload 保持完整。全部数据位于 [captured-program](../evidence/adreno-ir3-vsfs-20261130/captured-program/metadata.json)，解析器为 [decode_adreno_a650_program.py](../tests/decode_adreno_a650_program.py)，SHA-256 为 `e20237c42bd339465786dd42263990f186c0f13e70025b9c73875039b9b0423d`。

8 个负向边界检查全部拒绝：截断 zlib、额外 zlib 流、超限声明长度、不支持的版本、顶层表越界、阶段表越界、代码 payload 越界、代码数量/stride 不匹配。另逐字比较了三份提取代码。证据在 [parser/validation.json](../evidence/adreno-vsfs-abi-20261130/parser/validation.json)。

### 哪些绑定仍未确定

IO 描述符能识别 gl_VertexID、gl_Position、bit_color、float_color、unorm_color，但 pgmdump2 没有给其余字段提供可靠的寄存器绑定定义。解析器保存 raw words，并明确写入 `binding_decoded=false`。VS 的输入/输出寄存器可以结合唯一输入和机器码使用关系推导；这不等于捕获到了 SP/VFD MMIO 状态。

当前捕获的三个 FS 输出具有相同数值。它不能区分三个 MRT 与 r0/r1/r2 的排列，也不能证明任意输出绑定。已计划用不同通道排列的新真机 probe 区分这些输出；本轮没有据此新增真机结果，也没有把猜测字段填成已知。

## 3. ABI 规则与实现边界

| 部分 | 有来源的约定 | 此轮实现/验证范围 |
|---|---|---|
| VFD 输入 | fetch/decode count 按非 sysval 输入计数；目标是标量 regid 与 component mask。[M2: 487–507] | 零 fetch 或一个 float4；其他格式、多个属性和 instancing 不在本轮范围 |
| VertexID | VFD_CONTROL_1 低字节为 VertexID regid，其余字节依次为 InstanceID、PrimitiveID、ViewID；252 表示未使用。[M1: 4558–4567; M2: 511–555] | 无属性原生 VS 可令 CONTROL0=0、CONTROL1=0xfcfcfc00，不伪造 vertex buffer |
| VS position | SP 输出 regid/compmask → VPC OUTLOC，POSITIONLOC 指明 position 的位置。[M2: 633–774] | 当前只有一个 position 输出；不能把这个子集泛化为 position 永远是输出 0 |
| 常量分配 | HLSQ CONSTLEN 字段带 shr=2；低 8 位代表四个 vec4 的倍数，即每单位 16 标量。[M1: 5533–5536; M12: 174–175] | VS/FS 独立存储，per-word valid；未初始化/超出 allocation 的读取明确失败 |
| 常量装载 | ST6_CONSTANTS=1、VS block=8、FS block=12；direct 的目的/长度单位是 vec4。Mesa indirect 要求目的与长度均按 4 vec4 对齐。[M11: 793–843; M10: 79–136] | 支持直接及受限间接装载；间接 first/count 的 16 标量对齐是明确的 Mesa 支持约束 |
| full/half | 非 merged 时 full scalar 容量=full_count×4，half=half_count×4；merged 时 half 以 full_count×8 覆盖。[M3: 83–106] | 核心按容量检查；真实 VS 使用的 half 转换与地址寄存器已执行。未声称所有半精度输出/运算都覆盖 |
| merged 开关 | VS 位20控制几何阶段；FS 位31独立控制。[M1: 4710–4715, 4969–4991] | fixture 显式配置；捕获的 config full1/half1 本身不能证明原厂 merged 位 |
| FS 输出 | 输出寄存器由 SP_FS_OUTPUT_REG 的实际绑定决定。[M2: emit_fs_outputs] | 全精度 MRT0 写回；不同 MRT 绑定、half 输出仍需额外证据 |
| gl_FragCoord | 硬件 XY 输入是 U32 的 1/16 像素定点值；编译器先 U32→F32，再乘 1/16。[M7: 2287–2312] | 尚未接入；单采样中心应预装 16x+8、16y+8，而不是 F32(x+0.5) |
| smooth varying | BARY.F 输入是 packed scalar inloc 与配置的 IJ 寄存器对。[M7: 137–169, 2186–2216, 4949–5055] | 尚未宣称支持；普通 shader 的 IJ 位置不是固定 r0.xy |
| XY 裁剪 | w=1 时对四个 ±w 面进行几何裁剪，之后 viewport 和精确网格检查 | 初始与生成顶点都须落在已支持网格；Z 仍要求在 clip volume 内；未实现通用透视/Z 裁剪 |

平滑插值接入时，Mesa 会先链接非 position varying，再把 position/point size 放到末尾；因此不能把 VPC 第一个输出固定当作 position。inloc 也按实际使用的分量重新压缩，不能使用 GLSL location×4 作为通用规则。最后一次输入读取的 EI 有释放 varying 存储的语义；legalizer 可能产生以 r63.x 为 null 目标的 BARY.F。A6xx 的 bary.f/flat.b 饱和位不能简单复用普通 ALU clamp。[M2: 662, 691–698; M7: pack_inlocs; M6: 739–769; M14: 603]

当前掌握的这些来源尚不足以确定实际 I/J 的几何权重排列和 varying coefficient 的硬件表示，故本轮没有凭猜测建立该接口。普通 GPR 的未定义初值、真实 pipeline latency、通用纹理/导数/深度/MSAA/UBWC 也没有被这些测试验证。

## 4. 主线实现的独立边界检查

同一套 C 检查在修正前为 7/8，修正后为 8/8。唯一前后差异是零 VFD 时仍被无条件要求 `VFD_DECODE_STEP_RATE=1`；主线已把该要求移到确实有 fetch 的分支。前后结果在 [before](../evidence/adreno-vsfs-abi-20261130/root-review/before-result.json) 和 [after](../evidence/adreno-vsfs-abi-20261130/root-review/after-result.json)。

| 检查 | 预期 | 修正后 |
|---|---|---|
| 原生 VS 全屏三角形 | 64 像素 | 通过 |
| 零 fetch，未使用 step-rate 槽为 0 | 64 像素 | 通过 |
| 反向顶点顺序 | 同样 64 像素 | 通过 |
| viewport 为 [2,6)²，scissor 仍 [0,8)² | 仅 16 像素 | 通过 |
| 完全在 clip volume 外 | complete，0 像素 | 通过 |
| 裁剪交点不在 1/256 网格 | unsupported-geometry，0 写入 | 通过 |
| c1.w 未初始化 | bad-constant，0 写入 | 通过 |
| CONSTLEN=0 但 shader 读取常量 | bad-constant，0 写入 | 通过 |

全部案例实际 vertex-buffer 读取次数为 0。此独立检查使用原始 VS payload 的前 128 字节，包含全部 8 条活跃原生指令，END 在前 64 字节内；FS 使用已经修正 schedule 的 palette 程序。它验证 VS/常量/裁剪边界，不是完整 512 字节 fetch、多 MRT 或同一原生 FS 的验证。完整 captured VS/FS 的集成证据由主线及 IR3 专项包提供。

曾提出“snapshot load 可能保留目标端常量”的假设，随后查证普通 `load_snapshot` 在反序列化之前调用 `qemu_system_reset(SHUTDOWN_CAUSE_SNAPSHOT_LOAD)`；设备 reset 已清除 valid/pending。因此该普通路径不构成已复现 bug，报告中撤回该项，不扩大迁移结论。来源哈希和位置见 [qemu-snapshot-reset-source.json](../evidence/adreno-vsfs-abi-20261130/qemu-snapshot-reset-source.json)。

## 5. 历史物理模板的严格升级

三个已有物理 manifest 都固定了旧模板哈希 `ec0a5f...370f12`。直接替换 canonical fixture 会让旧 26 例在准备阶段失败；修改原 manifest 哈希会破坏历史来源关系。因此保存原始 11158 字节为 [adreno-a650-triangle-167c7be.json](../tests/fixtures/adreno-a650-triangle-167c7be.json)，原 manifest 和所有物理像素保持原样。

[make_adreno_physical_fixtures.py](../tests/make_adreno_physical_fixtures.py) 的升级路径先验证历史文件完整哈希，再从它重新构造唯一批准的修改：FS footprint 5→6，新增 (rpt5)nop，END 增加 SY，以及直接由此得到的 FS bytes/hash、编码指令数和固定来源说明。派生的 canonical SHA 必须为 `4e09ed146aebcb59ac3c7a315410dc06e5b6975e17eb89cb50bd87e6de73701c`，待使用模板还须与派生 bytes 完全相同。这里没有“忽略 SHA”开关。

load_inputs 同时报告 original/current hashes 和明确的升级 ID。26 个案例按 6+17+3 全部成功 materialize；新旧 materialization 的 physical_reference、像素数组、完整目标缓冲 bytes/hash、fragment 数和数据读写量逐项相同，只有每个 fragment 多一条编码 NOP。11 项单测全部通过，包括去掉 NOP/SY 后同步改 FS hash、改变资源声明、vertex、viewport、oracle、来源说明或 JSON 空白等 8 类额外修改的拒绝，以及缺失/篡改历史文件和未知历史 hash 的拒绝。[template-upgrade/validation.json](../evidence/adreno-vsfs-abi-20261130/template-upgrade/validation.json)

这组单测检查准备流程与证据完整性，不代表新增 GPU 执行，也不更改已测物理数据。

## 6. 复现入口

已保存的工具绝对路径如下；必须使用 chipid 参数，不能把未经确认的 GPU 名称当作等价参数：

```sh
/work/adreno-native-cf805-20261129/afuc-tools/out/src/freedreno/isa/ir3-disasm \
  -c 0x06050002 shader.bin
```

在包含本次交付的仓库中，可重放 parser 边界检查：

```sh
python3 tb371fc/evidence/adreno-vsfs-abi-20261130/parser/validate_a650_program.py \
  --decoder tb371fc/tests/decode_adreno_a650_program.py \
  --capture tb371fc/evidence/adreno-ir3-vsfs-20261130/captured-program/program.bin \
  --payload-dir tb371fc/evidence/adreno-ir3-vsfs-20261130/captured-program
```

独立 C 边界检查提供了参数化重放器，使用明确传入的 checkout 和 output 目录；历史 footprint 反例须对 167c7be 基线运行：

```sh
python3 tb371fc/evidence/adreno-vsfs-abi-20261130/replay_review.py \
  --repo "$PWD" --out /tmp/a650-vsfs-boundary-review

python3 tb371fc/evidence/adreno-vsfs-abi-20261130/replay_review.py \
  --mode baseline-footprint --repo /path/to/167c7be-checkout \
  --out /tmp/a650-baseline-footprint-review

python3 tb371fc/tests/test_adreno_physical_runner.py -v
```

记录的源代码哈希和编译参数用于界定被验证版本。持续集成后的真实 SQE、DMA 和物理像素回归结果应引用主线最终二进制的独立记录，不应从这些功能单测推断。
