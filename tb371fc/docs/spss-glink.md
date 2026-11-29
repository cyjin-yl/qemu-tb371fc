# SPSS GLINK descriptor registers

With `spcom-reference=on`, the board maps the GLINK descriptor address at
`0x01885008` (64 bits), descriptor length at `0x01885010` (32 bits), and the
outbound SPCS doorbell at `0x0188501c` (32 bits). The default board omits these
three regions.

The address and length retain exactly the guest's values and support readback
at their respective widths. A write does not validate, access, allocate, or
alter the referenced SMEM FIFO. Reset clears both latches. This reset value
and diagnostic readback describe the emulator's register storage; they are
not measurements of silicon reset contents.

Doorbell writes accumulate the requested notification bits. They remain
pending because there is no SP consumer. The pending word is inspectable as
the read-only QOM property `/machine/spss-glink/tx-pending`; the doorbell is
write-only over MMIO. No guest-write path signals the inbound QSEE IRQ banks,
advances FIFO pointers, negotiates GLINK, or completes a security operation.
Reset clears the pending word. VMState retains all three latches.

## Source and observed failure

The fixed original kernel source is
`tem423/android_kernel_lenovo_tb371fc@9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1`:

- [qcom_glink_spss.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/rpmsg/qcom_glink_spss.c),
  `glink_spss_advertise_cfg()` publishes `__le64 addr` and `__le32 size`.
- [qcom-apcs-ipc-mailbox.c](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/mailbox/qcom-apcs-ipc-mailbox.c),
  `qcom_apcs_ipc_send_data()` writes `BIT(channel)`; Kona SPCS has offset zero.
- [kona.dtsi](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/arch/arm64/boot/dts/vendor/qcom/kona.dtsi)
  supplies the three register addresses.

Stock Android `native-full030` on full18 reached SPSS PBL/INIT-DONE handling,
then aborted at `qcom_glink_spss_register+0x308`. QEMU rejected the 8-byte
write to `0x01885008`; the guest wrote address `0x80903468` and was about to
publish length `0x1018` (24-byte configuration plus two 2048-byte FIFOs).

`tb371fc/tests/test_spss_glink.py --qemu /path/to/qemu-system-aarch64` checks
those actual MMIO widths, preservation of upper address bits, reset, and
the absence of an invented inbound notification after an outbound write.
