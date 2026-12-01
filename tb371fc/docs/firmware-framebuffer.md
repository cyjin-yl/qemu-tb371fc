# TB371FC firmware framebuffer output

The board now has an optional display for the framebuffer already described by
the TB371FC Linux device tree. Guest stores to that RAM produce a QEMU display
surface; normal display backends and QMP `screendump` can read the result.

Build with Pixman and enable the display explicitly:

```sh
mkdir -p build
cd build
../configure --target-list=aarch64-softmmu --with-devices-aarch64=tb371fc \
  --without-default-devices --without-default-features \
  --enable-system --enable-tcg --enable-fdt --enable-gcrypt --enable-pixman
ninja -j2 qemu-system-aarch64
```

Add `firmware-framebuffer=on` to the existing `-M tb371fc,...` settings and
provide at least 512 MiB of guest RAM. The normal headless test configuration
uses `-display none`; QMP `screendump` still captures the actual pixels. A build
with a graphical backend can display the same console in a window or over VNC.
The option defaults to off. Enabling it in a build without Pixman gives an
explicit startup error.

## Memory contract

The geometry comes from the public TB371FC Linux source,
`mainline-port/arch/arm64/boot/dts/qcom/sm8250-lenovo-tb371fc.dts`:

| Property | Value |
| --- | --- |
| Physical address | `0x9c000000` |
| Existing reserved region | `0x02300000` bytes |
| Visible dimensions | 2944 × 1840 |
| Row stride | 11776 bytes |
| Format | `a8r8g8b8`, little endian |

The model only reads the linked board RAM. It does not allocate guest memory,
alter the device tree, reserve additional memory, paint a boot logo, fabricate
display interrupts or complete a hardware transaction. The entire existing
reserved region must lie inside RAM. Pixel conversion explicitly handles the
little-endian guest representation and native host surface representation.
Dirty-page tracking limits copies to changed rows.

An operating-system image must already reserve and use this framebuffer. A
black image is the expected result until the guest writes pixels. Mainline
simplefb/simpledrm or fbcon can be inspected through this view once their own
clock and power suppliers have probed. This feature does not make a deferred
display probe succeed.

The output is a firmware-handoff framebuffer view. Native DPU composition,
MDSS/DSI scanout, panel commands, Adreno rendering, and Android SurfaceFlinger
remain separate implementation work. Switching a native display driver to a
different buffer does not automatically redirect this fixed-address view.

## Reset and migration

The display owns no guest-visible registers. A machine reset leaves guest
pixels unchanged. Guest RAM migrates through QEMU's normal RAM migration;
the destination surface starts invalidated and is rebuilt from that RAM.
The display surface and dirty-copy bookkeeping are disposable host state.

## Executable validation

```sh
python3 tb371fc/tests/test_firmware_framebuffer.py \
  --qemu /path/to/qemu-system-aarch64 --out /tmp/tb371fc-framebuffer
```

The test checks the disabled configuration, insufficient RAM, unchanged black
RAM, byte order, stride, last-pixel boundaries, dirty updates, reset, migration,
and a freestanding AArch64 program that actually writes four full-height color
bands. QMP captures all images from the running emulator. The color-band image
is a guest rendering test, not an Android or Linux desktop screenshot.

References:

- [TB371FC Linux framebuffer declaration](https://github.com/cyjin-yl/TB371FC-6.12/blob/main/mainline-port/arch/arm64/boot/dts/qcom/sm8250-lenovo-tb371fc.dts)
- [Linux simple-framebuffer binding](https://github.com/torvalds/linux/blob/v6.12/Documentation/devicetree/bindings/display/simple-framebuffer.yaml)
- QEMU `hw/display/framebuffer.c` and `include/ui/console.h` in the same tree.
