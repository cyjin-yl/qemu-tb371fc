# Dual-DSI Tianma NT36532 DSC 1.1 panel and SM8250 DPU DSC `<2 2 2>` reference

Two strictly default-off machine options extend the SM8250 display subsystem to
model the physical Lenovo TB371FC Dual-DSI 3K 144 Hz display path identified in
Round 7/8 (`TB371FC-6.12` PR #67/#68) while preserving every existing `dsi-host`
and `dpu-linear` (`DPV1`) negative check untouched:

```text
-machine tb371fc,dsi-host-reference=on,nt36532-panel-reference=on,dpu-dsc-reference=on
```

## 1. Dual-DSI Tianma NT36532 panel (`nt36532-panel-reference=on`)

- Requires `dsi-host-reference=on` (rejected otherwise).
- Child QOM path: `/machine/dsi-panel-nt36532` (`TYPE_QCOM_DSI_PANEL_NT36532`,
  identity `0x4e543533` `"NT53"`), bound to **both** `/machine/dsi-host0`
  (`0x0ae94000`) and `/machine/dsi-host1` (`0x0ae96000`).
- Wired to real **TLMM GPIO 69 active-low reset** (`0x0f545000`, South tile,
  matching `sm8250-lenovo-tb371fc.dts`) and TLMM GPIO 66 TE output (`0x0f942000`).
  While GPIO 69 is driven LOW, the panel suppresses reception and triggers a
  genuine DSI host BTA timeout.
- Implements MIPI DSI command parsing (`0x05`/`0x15`/`0x39`/`0x03`/`0x13`/`0x23`/`0x29`),
  Novatek `0xff` page table (`0x10`, `0x20..0x2c`, `0xf0`), DCS `0x01`/`0x10`/
  `0x11`/`0x28`/`0x29`/`0x34`/`0x35`/`0x51`/`0x53`/`0x55`, **refresh-rate
  switch DCS `0xb3`** (`0x00` = 144 Hz vs `0x40` = 30/60/120 Hz), `0x07`
  `COMPRESSION_MODE`, `0x37` `SET_MAX_RETURN_PACKET_SIZE`, and full 128-byte
  **VESA DSC 1.1 PPS (`0x0a`)** validation (`0x11`, 8 bpc, 8.0 bpp `0x080`,
  `1840 x 1472` per link or `1840 x 2944` full, `slice_height = 20`,
  `slice_width = 736`, `chunk_size = 736`, `block_pred_enable = 1`,
  `convert_rgb = 1`).
- Delivers MIPI-spec short (`0x21`/`0x22`) and long (`0x1c` + CRC16) BTA read
  responses with 6-bit MIPI header ECC into `DSIH_RDBK0..3` (`0x06c..0x078`) in
  the exact big-endian reverse-word order consumed by Linux 6.12
  `drivers/gpu/drm/msm/dsi/dsi_host.c` `dsi_cmd_dma_rx()`.

## 2. SM8250 DPU `DSC_0..DSC_3` `<2 2 2>` (`dpu-dsc-reference=on`)

- Enables `DPV2` (`0x44505632`) on `/machine/dpu-linear` (`enabled-reference=on`,
  `dsc-reference=on`). When off, `DPV1` (`0x44505631`) retains unmapped DSC
  holes and rejects all DSC register writes identically to before.
- Maps SM8250 DPU 6.0 DSC catalog blocks (`drivers/gpu/drm/msm/disp/dpu1/catalog/dpu_6_0_sm8250.h`
  and `dpu_hw_dsc.c`):
  - `DSC_0..DSC_3`: MDSS-relative `0x81000`, `0x81400`, `0x81800`, `0x81c00` (size `0x140`, regs `0x000..0x124`).
  - `DSC_CTL(0..3)`: MDSS-relative `0x82800..0x8280f` (pingpong mux `0..5` or `0xf` unbound).
- Enables `CTL_DSC_ACTIVE` (`0x0e8`), `CTL_DSC_FLUSH` (`0x104`), `CTL_FLUSH`
  bit 22 (`DSC_IDX`), `PP_DSC_MODE` (`0x0a0`), `PP_DCE_DATA_OUT_SWAP` (`0x0c8`
  bit 18), and `INTF_CONFIG2` (`0x060`) `DATABUS_WIDEN` / `DCE_DATA_COMPRESS`.
- Validates split-panel `<2 2 2>` DSC 1.1 geometry (`DSC_COMMON_MODE`,
  `DSC_ENC`, `DSC_PICTURE`, `DSC_SLICE`, `DSC_CHUNK_SIZE`) and compressed INTF
  horizontal active width (`491` pclks at 8 bpp = `ceil(2*736/3)`, or `246`
  pclks under `DATABUS_WIDEN`), then renders the full composite uncompressed
  RGBA frame (`2944 x H`) to the QEMU graphic console.

## Explicit non-claims

- `synthetic-reference-only = true`
- `physical-otp-captured = false` (`0xda=0x04, 0xdb=0x36, 0xdc=0x32` are synthetic IDs referencing `ro.boot.lcm_otp_info=04`)
- `optical-output-modeled = false`
- `dsc-bitstream-encoded = false` (DPU validates DSC 1.1 parameters and compressed timing while scanning out composite RGBA directly without VESA entropy coding)

## Validation

- Standalone C core suites:
  - `tb371fc/tests/fixtures/dsi-panel-nt36532-core-test.c` (6 checks)
  - `tb371fc/tests/fixtures/dpu-dsc-core-test.c` (5 checks)
- End-to-end QEMU integration test:
  - `python3 -B tb371fc/tests/test_dual_dsi_nt36532_dsc.py --qemu ... --out ...` (6 checks including `2944x20` composite PPM `screendump`).
