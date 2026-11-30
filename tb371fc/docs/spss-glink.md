# SPSS GLINK descriptor registers

`-M tb371fc,spss-glink-reference=on` maps the three write-only resources
consumed by the fixed Lenovo SPSS GLINK registration path. The option defaults
to off and is independent of `spcom-reference`. A command that needs both
interfaces must select both options explicitly.

The registers have one owner, the existing `/machine/spss-irq-mask` device.
The earlier standalone `qcom-sm8250-spss-glink.c` and its header are retained
as historical source only; Meson does not build or register that device. Its
implicit activation by SPCOM, guest descriptor readback and accumulated
`/machine/spss-glink/tx-pending` observation are retired.

## Register and ownership contract

| Physical address | Bytes | Accepted access | Recorded value |
| --- | ---: | --- | --- |
| `0x01885008` | 8 | Aligned 64-bit write | Last complete guest descriptor address |
| `0x01885010` | 4 | Aligned 32-bit write | Last complete guest descriptor size |
| `0x0188501c` | 4 | Aligned 32-bit write | Last outbound channel-mask word |

All three leaves reject reads and contained wrong-width or unaligned accesses.
A store records the guest value without dereferencing or validating the
advertised address. The shared-memory descriptor and FIFOs remain guest RAM.
The model does not advance FIFO pointers, consume VERSION, manufacture a peer
response, or signal either incoming QSEE bank. Outbound writes retain the last
posted word, including zero; they do not describe hardware pending state or
remote acceptance. Accesses spanning MemoryRegion boundaries may be split by
the QEMU bus, so cross-leaf atomicity is not asserted.

The read-only diagnostic properties on `/machine/spss-irq-mask` include
`glink-descriptor-address`, `glink-descriptor-size`, `glink-last-send` and
`glink-written-fields`. These are host observations, not guest MMIO readback.
Reset clears the stored values and written flags. A known guest write of zero
is distinct from the unknown reference reset placeholder.

With GLINK alone, the device exposes the three leaves after its legacy mask
region. With SPCOM also enabled, they follow the nine mailbox regions. The
board asks `qcom_sm8250_spss_glink_region()` for the actual region index and
never creates a second overlapping register owner. Selecting SPCOM alone
keeps all three GLINK addresses unmapped.

The existing QSEE banks remain at `0x01886000` and `0x01888000`, with SPIs 348
and 349. SPCOM retains its own guest-driven latches and SPI 352. None of these
local interfaces supplies an SPU peer, QSEE secure service or firmware boot.

## Reset and migration

The selected provider preserves the legacy 25-byte main payload and the
12-byte SPCOM subsection. GLINK off emits no GLINK subsection. GLINK on adds
`qcom-sm8250-spss-irq-mask/glink`, version 1, with 21 bytes: immutable profile,
64-bit address, 32-bit size, 32-bit last-send and an 8-bit written mask. The
receiving configuration must match the profile and subsection presence.
Restore checks the written mask and zero placeholders for unwritten fields;
it does not read guest descriptor memory or repost notifications.

Checkpoints from the retired standalone GLINK device are not converted into
this format. Compatibility of an entire machine also depends on its other
devices and requires a corresponding runtime check.

## Fixed sources and observed failure

The [register manifest](spss-glink-registers.json) pins the original kernel
sources to `tem423/android_kernel_lenovo_tb371fc` commit
`9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1`:

- [qcom_glink_spss.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/rpmsg/qcom_glink_spss.c)
  publishes the little-endian 64-bit physical address and 32-bit length.
- [qcom-apcs-ipc-mailbox.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/mailbox/qcom-apcs-ipc-mailbox.c)
  writes `BIT(channel)`; Kona SPCS uses offset zero.
- [kona.dtsi](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/arch/arm64/boot/dts/vendor/qcom/kona.dtsi)
  supplies the three resources and the separate incoming interrupt.

The historical Android `native-full030` run on full18 aborted at
`qcom_glink_spss_register+0x308` while attempting the 8-byte address store to
`0x01885008`. Its guest address was `0x80903468`; the following instruction
would publish length `0x1018` for the 24-byte configuration and two 2048-byte
FIFOs. That observation identifies a missing local interface and does not
establish remote readiness.

## Verification

Run the compiled AArch64 consumer against the newly built candidate:

```sh
python3 -B tb371fc/tests/test_spss_glink.py \
  --qemu /path/to/qemu-system-aarch64 \
  --out /path/to/new/glink-result
```

The fixture contains nine checks and five guest processes: default-off,
SPCOM-only, GLINK-only, both interfaces, and an ordinary checkpoint receiver.
The SPCOM-only negative requires a working mailbox status register while CPU
reads and writes at every GLINK leaf take external aborts. It detects the old
implicit activation and prevents a successful mailbox test from concealing
an extra GLINK owner.

The other checks retain guest-authored descriptor/FIFO memory, exact access
directions and widths, no inbound IRQ, reset, and three untouched normal
checkpoint streams. The host writes only the fixture command mailbox, never
the peripheral or an IRQ. Read-only serialization observations establish the
write-only register state across restore; they do not claim remote acceptance.
Results must come from an execution of the selected candidate. Source import,
fixture compilation and historical results are not a fresh runtime pass.
