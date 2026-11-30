# SM8250 programmed linear DPU video

This optional device connects programmed CTL, SSPP, layer mixers and video
interface timing to actual source DMA, a QEMU console and the existing MDSS
interrupt aggregator. The complete frame is composed from bytes read through
the **apps SMMU stream ID 0x820**, not from a host picture or the inherited
firmware framebuffer. A translation or pixel-format failure retains the last
complete frame and records an underrun.

Enable with `-global qcom-sm8250-dpu-linear.enabled-reference=on`. It requires
the existing enabled MDSS GDSC, DISPCC and MDSS UBWC/IRQ reference profiles.
All four DISPCC input clocks and both GDSC qualification signals are real
board connections. Default-off keeps its QOM object and supplier connections,
but maps no new MMIO windows, creates no console and emits no migration section.

## Exact scope and original-panel boundary

The actual R7 source is derived from Linux **6.12.114**. Its TB371FC panel
descriptor is a **2944 x 1840, dual-DSI, RGB888 video-burst panel with DSC 1.1**,
four lanes per DSI, 8 bits/component, 8 bits/pixel, and 736 x 20 DSC slices.
The mainline 6.12 display path represents the wide source as two parallel
SSPP rectangles and two layer mixers. These facts were checked against the
actual board DTB and matching panel source, not inferred from a different
Linux image or a synthetic component mode.

The model implements two genuine parallel rectangles and dual mixer clipping,
including a 2944-pixel-wide standalone source case. **DSC encoding and DSI
packet/PHY/panel responses are not implemented.** Command mode, DSC activation,
time-multiplexed rectangles, scaling, UBWC/YUV input, color processing and
merge3D activation fail explicitly. The original panel is therefore not
supported by this commit. The component's uncompressed video mode does not
change the original DT, clear DSC flags or manufacture a panel ACK.

Input evidence used for the scope decision:

| Input | SHA-256 |
| --- | --- |
| Actual R7 board DTB | `c0df167f539e3f68d7aed019a27ac323109c276c016cf5db6ba67326c0e11e49` |
| Matching `panel-novatek-nt36523.c` | `9bc1c7fb376af05823bc933bbd730f0dcdc45807da383dc47e266509f75ed149` |

These hashes identify the inputs read for configuration analysis. They do not
claim a new OS boot, panel execution or desktop. No captured kernel, ramdisk,
filesystem or protected image is required by either new acceptance command.

## Public register references

The fixed register and routing references are primary source:

- [Linux v6.12 SM8250 catalog](https://github.com/torvalds/linux/blob/v6.12/drivers/gpu/drm/msm/disp/dpu1/catalog/dpu_6_0_sm8250.h)
  defines DPU 6.0 CTL, SSPP, LM, pingpong and INTF blocks and interrupt indices.
- [Linux v6.12 SM8250 DT](https://github.com/torvalds/linux/blob/v6.12/arch/arm64/boot/dts/qcom/sm8250.dtsi)
  supplies the MDSS SMMU `0x820/0x402` stream tuple and parent GIC SPI 83.
- [CTL](https://github.com/torvalds/linux/blob/v6.12/drivers/gpu/drm/msm/disp/dpu1/dpu_hw_ctl.c),
  [SSPP](https://github.com/torvalds/linux/blob/v6.12/drivers/gpu/drm/msm/disp/dpu1/dpu_hw_sspp.c),
  [LM](https://github.com/torvalds/linux/blob/v6.12/drivers/gpu/drm/msm/disp/dpu1/dpu_hw_lm.c),
  [INTF](https://github.com/torvalds/linux/blob/v6.12/drivers/gpu/drm/msm/disp/dpu1/dpu_hw_intf.c),
  [interrupts](https://github.com/torvalds/linux/blob/v6.12/drivers/gpu/drm/msm/disp/dpu1/dpu_hw_interrupts.c)
  and [MDSS aggregation](https://github.com/torvalds/linux/blob/v6.12/drivers/gpu/drm/msm/msm_mdss.c)
  define the register fields and child interrupt routing.
- The existing SSPP core's native RGB format/unpack contract remains based on
  [TB371FC vendor SSPP](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/techpack/display/msm/sde/sde_hw_sspp.c)
  and the corresponding format definitions at the same fixed commit. Its
  original solo API and tests retain their previous behavior.

## Register and output path

Offsets in the core API are relative to **MDSS 0x0ae00000**. The upstream
catalog uses MDP-relative addresses, so its blocks need the additional 0x1000
MDP displacement. Existing MDSS interrupt/UBWC words at +0x10, +0x144, +0x150
and +0x154 retain their separate owner.

| Block | MDSS-relative base(s) | Implemented effect |
| --- | --- | --- |
| Revision | `0x0` | Immutable 6.0 revision `0x60000000` |
| MDP top | `0x1000` | Interrupt raw/mask/W1C and split-display control |
| CTL 0..5 | `0x2000..0x2a00`, stride `0x200` | Routes/stages, selected-block FLUSH, START, reset |
| VIG 0..3 | `0x5000..0xb000`, stride `0x2000` | Bounded native linear RGB source fetch |
| DMA 0..3 | `0x25000..0x2b000`, stride `0x2000` | Same fetch, actual rectangle 0 and rectangle 1 fields |
| LM 0..5 | `0x45000..0x4a000`, stride `0x1000` | Border, source stages, constant/per-pixel alpha, spatial clipping |
| INTF 1/2 | `0x6b800`, `0x6c000` | Programmed RGB888 video timing, counters and vsync/underrun |
| Pingpong / merge | Catalog sparse ranges | Explicit disable controls; unsupported activation rejects |

Sparse registers are checked for width/alignment and implementation. Holes
do not return fabricated readiness. The declared ranges are small containers
with strict leaves; they do not occupy the entire original MDSS aperture.

CTL FLUSH captures the selected shadow blocks. Later writes are kept in the
shadow bank until a later flush. At the programmed virtual video boundary the
queued bank becomes active. SSPP reads the source IOVA with its native stride,
crop, component order and supported source flips. Rectangle 1 uses the real
second address, high-half stride and REC1 registers. Same-stage source-split
members must not overlap; each mixer clips their global output coordinates.
Supported foreground/background blending uses the programmed alpha fields.

Both video interfaces can run together only with matched periods and heights,
two selected mixers, the right-mixer flag and programmed split-display enable.
The complete output is bounded to 4096 by 4096. The timer period comes from the
actual selected DISPCC pixel carrier and the programmed horizontal/vertical
totals. A physical supplier change aborts a partial phase and begins a full new
period when qualified; repeated publications of an unchanged power level do
not move the deadline. Counters and IRQs advance only at real timer boundaries.

INTF1/2 vsync uses MDP interrupt bits 27/29; underrun uses bits 26/28. The masked
level drives **MDSS child 0**, which reaches **GIC SPI 83** through the existing
aggregator. No second direct producer drives SPI 83. Source failure can still
raise a timing-boundary underrun, but cannot publish a partly fetched image or
increment the complete-frame diagnostic.

The console is the uncompressed DPU stream before DSC/DSI transmission. It has
qdev id `dpu-linear` and QOM path `/machine/dpu-linear`. To distinguish it from
the inherited RAM framebuffer, use:

```json
{"execute":"screendump","arguments":{"device":"dpu-linear","head":0,"format":"ppm","filename":"/tmp/dpu.ppm"}}
```

Read-only QOM diagnostics are `frames-rendered`, `underruns`,
`successful-dma-bytes`, `dma-faults`, `frame-width`, `frame-height`, `last-error`
and `has-complete-frame`. They describe observed execution; they are not input
controls, a substitute for pixel comparison, or evidence of an OS desktop.

## Migration boundary

Enabled DPU video currently refuses outgoing migration, savevm, incoming
migration and loadvm. The normal migration blocker and DPU VMState checks are
supplemented by a **local guard in existing MDSS GDSC pre-load**. Thus an older
stream without any DPU section cannot silently resume in an enabled DPU target.
No DPU frame, pending IRQ or partial timer phase is silently discarded.

The guard adds no provider wire bytes and does not change the default MDSS
identity or the independent RSC identity. The default-off DPU emits no section.
The optional legacy executable tests exercise a genuine old stream rejection
and a default-off current-to-old-to-current roundtrip without mutating streams.
They must use an actual pre-DPU binary; disabling the new profile in the current
binary does not substitute for that comparison.

## Acceptance commands and artifacts

Use the already-built board binary; neither command performs a second QEMU
configuration or complete build. The standalone command requires a C compiler
and its UBSan runtime. The QEMU command requires Python 3, `qemu-img` and the
existing `aarch64-linux-gnu-gcc` cross compiler. No Pillow, image codec or
external Python package is required. The QEMU build must include pixman and
`CONFIG_QCOM_DPU_LINEAR` selected through the board Kconfig.

```sh
python3 -B tb371fc/tests/test_dpu_linear_core.py --out result/dpu-linear-core
python3 -B tb371fc/tests/test_dpu_linear.py --qemu build/qemu-system-aarch64 --qemu-img build/qemu-img --out result/dpu-linear
```

Where a retained pre-DPU binary is available, append
`--legacy-qemu /path/to/qemu-system-aarch64-build08` to the second command.
Do not build another whole QEMU merely to run that optional local comparison.
The actual source/binary identity must be recorded with its resulting receipt.

The standalone command records **17 C case groups** with UBSan enabled. The
QEMU command has **18 current-candidate checks**, plus **2 separately counted
genuine-old-binary comparisons** when requested. Their results must be reported
separately; successful C-only cases are not QEMU or guest execution.

Retain both complete output directories. They contain `result.json`, actual
commands, SHA-256 bindings, complete stdout/stderr, QMP/QTest transcripts,
unmodified private migration streams, private snapshot media, the compiled
A64 probe, pixel PPMs and per-child cleanup evidence. Public artifact curation
may omit bulky private test media while retaining hashes and the commands.
All content is synthetic and local to the fixture; no user LUN is opened.

The TCG case starts with zero source RAM. Host fixtures supply only disconnected
MMCX, real DISPCC programming and nonidentity SMMU page tables. The A64 CPU
calculates every source pixel, writes the actual SSPP/CTL/LM/INTF registers,
waits for a real vsync and posts a mailbox. Acceptance compares every returned
RGB byte against independent arithmetic and checks the real MDSS/GIC route.
The palette is never placed into a QEMU device model or injected as an image.

Compilation and runtime results are recorded by the executing acceptance
receipts and PR evidence. This document states the contract and commands; it
does not turn an unexecuted new test into a pass.
